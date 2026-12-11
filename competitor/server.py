import argparse
import json
import mimetypes
import os
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse

try:
    from .core import analyze_html, analyze_website, demo_report, fetch_image, load_catalogue
    from .learning import leave_one_out_accuracy, save_feedback
except ImportError:
    from core import analyze_html, analyze_website, demo_report, fetch_image, load_catalogue
    from learning import leave_one_out_accuracy, save_feedback

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
MAX_BODY = 5 * 1024 * 1024
IMAGE_CACHE = {}

# 异步分析任务存储：把可能耗时数分钟的分析放到后台线程，前端用短轮询查询，
# 规避 Cloudflare/代理对单个请求的读取超时（524）及长连接被断开的问题。
TASKS = {}
TASKS_LOCK = threading.Lock()
TASK_TTL = 30 * 60
MAX_TASKS = 20


def _prune_tasks():
    now = time.time()
    for task_id in [tid for tid, task in TASKS.items() if now - task["updated_at"] > TASK_TTL]:
        TASKS.pop(task_id, None)
    if len(TASKS) > MAX_TASKS:
        finished = sorted((task for task in TASKS.values() if task["status"] != "running"),
                          key=lambda task: task["updated_at"])
        for task in finished[: len(TASKS) - MAX_TASKS]:
            TASKS.pop(task["id"], None)


def start_analysis_task(url, max_pages, full_site, allow_private):
    task_id = uuid.uuid4().hex
    task = {
        "id": task_id,
        "status": "running",
        "progress": None,
        "report": None,
        "error": None,
        "created_at": time.time(),
        "updated_at": time.time(),
    }
    with TASKS_LOCK:
        _prune_tasks()
        TASKS[task_id] = task

    def run():
        try:
            def on_progress(progress):
                with TASKS_LOCK:
                    task["progress"] = progress
                    task["updated_at"] = time.time()

            report = analyze_website(
                url, max_pages=max_pages, allow_private=allow_private,
                full_site=full_site, on_progress=on_progress)
            with TASKS_LOCK:
                task["status"] = "done"
                task["report"] = report
                task["updated_at"] = time.time()
        except Exception as error:
            with TASKS_LOCK:
                task["status"] = "error"
                task["error"] = str(error)
                task["updated_at"] = time.time()

    threading.Thread(target=run, daemon=True).start()
    return task_id


def get_task(task_id):
    with TASKS_LOCK:
        task = TASKS.get(task_id)
        if not task:
            return None
        return {
            "id": task["id"],
            "status": task["status"],
            "progress": task["progress"],
            "report": task["report"],
            "error": task["error"],
        }


class Handler(BaseHTTPRequestHandler):
    server_version = "KCDCompetitor/1.0"

    def do_GET(self):
        path = urlparse(self.path).path
        if path == "/":
            self.send_response(302)
            self.send_header("Location", "/competitor/")
            self.end_headers()
            return
        if path == "/api/image":
            url = parse_qs(urlparse(self.path).query).get("url", [""])[0]
            try:
                if url not in IMAGE_CACHE:
                    if len(IMAGE_CACHE) >= 64:
                        IMAGE_CACHE.clear()
                    IMAGE_CACHE[url] = fetch_image(url, allow_private=os.environ.get("KCD_ALLOW_PRIVATE") == "1")
                raw, content_type = IMAGE_CACHE[url]
                return self.send_bytes(raw, content_type, cache="public, max-age=86400")
            except Exception as error:
                return self.send_json({"error": f"图片读取失败：{error}"}, status=502)
        if path == "/api/health":
            catalogue = load_catalogue()
            return self.send_json({"ok": True, "series": len(catalogue["products"]), "variants": sum(len(p["variants"]) for p in catalogue["products"])})
        if path == "/api/demo":
            return self.send_json(demo_report())
        if path == "/api/learning-status":
            return self.send_json(leave_one_out_accuracy())
        if path.startswith("/api/task/"):
            task_id = unquote(path[len("/api/task/"):]).strip("/")
            task = get_task(task_id)
            if not task:
                return self.send_json({"error": "任务不存在或已过期，请重新分析。"}, status=404)
            return self.send_json(task)
        if path == "/competitor" or path == "/competitor/":
            return self.send_file(HERE / "index.html")
        if path.startswith("/competitor/"):
            relative = unquote(path[len("/competitor/"):])
            return self.send_file(self.safe_path(HERE, relative))
        if path.startswith("/assets/"):
            return self.send_file(self.safe_path(ROOT, unquote(path.lstrip("/"))))
        self.send_error(404)

    def do_POST(self):
        path = urlparse(self.path).path
        try:
            payload = self.read_json()
            if path == "/api/analyze":
                url = str(payload.get("url", "")).strip()
                if not url:
                    raise ValueError("请输入竞品网站或产品页网址")
                max_pages = int(payload.get("max_pages", 8))
                full_site = bool(payload.get("full_site", False))
                allow_private = os.environ.get("KCD_ALLOW_PRIVATE") == "1"
                report = analyze_website(url, max_pages=max_pages, allow_private=allow_private, full_site=full_site)
                return self.send_json(report)
            if path == "/api/analyze-async":
                url = str(payload.get("url", "")).strip()
                if not url:
                    raise ValueError("请输入竞品网站或产品页网址")
                max_pages = int(payload.get("max_pages", 8))
                full_site = bool(payload.get("full_site", False))
                allow_private = os.environ.get("KCD_ALLOW_PRIVATE") == "1"
                task_id = start_analysis_task(url, max_pages, full_site, allow_private)
                return self.send_json({"task_id": task_id})
            if path == "/api/analyze-stream":
                url = str(payload.get("url", "")).strip()
                if not url:
                    raise ValueError("请输入竞品网站或产品页网址")
                max_pages = int(payload.get("max_pages", 8))
                full_site = bool(payload.get("full_site", False))
                allow_private = os.environ.get("KCD_ALLOW_PRIVATE") == "1"
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream; charset=utf-8")
                self.send_header("Cache-Control", "no-store")
                self.send_header("Connection", "close")
                self.send_header("X-Accel-Buffering", "no")
                self.end_headers()

                write_lock = threading.Lock()

                def locked_sse(event, payload):
                    with write_lock:
                        self.send_sse(event, payload)

                # 每 8 秒发送 SSE 注释心跳，防止长分析期间被代理层按空闲超时断开
                stop_heartbeat = threading.Event()

                def heartbeat():
                    while not stop_heartbeat.wait(8):
                        try:
                            with write_lock:
                                self.wfile.write(b": keepalive\n\n")
                                self.wfile.flush()
                        except Exception:
                            break

                beat_thread = threading.Thread(target=heartbeat, daemon=True)
                beat_thread.start()
                try:
                    report = analyze_website(
                        url, max_pages=max_pages, allow_private=allow_private,
                        full_site=full_site, on_progress=lambda progress: locked_sse("progress", progress))
                    with write_lock:
                        self.send_sse("result", report)
                except Exception as error:
                    try:
                        locked_sse("error", {"error": str(error)})
                    except Exception:
                        pass
                finally:
                    stop_heartbeat.set()
                self.close_connection = True
                return
            if path == "/api/analyze-html":
                html = str(payload.get("html", ""))
                if len(html) < 30:
                    raise ValueError("请粘贴完整的产品网页 HTML")
                report = analyze_html(html, str(payload.get("url", "")))
                return self.send_json(report)
            if path == "/api/feedback":
                return self.send_json(save_feedback(payload))
            self.send_error(404)
        except (ValueError, RuntimeError, json.JSONDecodeError) as error:
            self.send_json({"error": str(error)}, status=422)
        except Exception as error:
            print(f"Request failed: {error}")
            self.send_json({"error": "处理失败，请检查网址或改用粘贴 HTML 模式。", "detail": str(error)}, status=500)

    def read_json(self):
        length = int(self.headers.get("Content-Length", "0"))
        if length <= 0 or length > MAX_BODY:
            raise ValueError("请求内容为空或超过 5 MB")
        return json.loads(self.rfile.read(length).decode("utf-8"))

    @staticmethod
    def safe_path(base, relative):
        candidate = (base / relative).resolve()
        if candidate != base and base not in candidate.parents:
            raise PermissionError("Invalid path")
        return candidate

    def send_file(self, path):
        if not path.is_file():
            return self.send_error(404)
        content_type = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
        if content_type.startswith("text/") or content_type in ("application/javascript", "application/json"):
            content_type += "; charset=utf-8"
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(path.stat().st_size))
        self.send_header("Cache-Control", "no-cache")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "strict-origin-when-cross-origin")
        self.send_header("Content-Security-Policy", "default-src 'self'; img-src 'self' data: http: https:; style-src 'self' 'unsafe-inline'; script-src 'self'; connect-src 'self'; frame-ancestors 'none'")
        self.end_headers()
        with path.open("rb") as source:
            while chunk := source.read(1024 * 1024):
                self.wfile.write(chunk)

    def send_bytes(self, raw, content_type, cache="no-store"):
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", cache)
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(raw)

    def send_json(self, payload, status=200):
        raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(raw)

    def send_sse(self, event, payload):
        data = json.dumps(payload, ensure_ascii=False)
        self.wfile.write(f"event: {event}\ndata: {data}\n\n".encode("utf-8"))
        self.wfile.flush()

    def log_message(self, format, *args):
        print(f"{self.address_string()} - {format % args}")


def main():
    parser = argparse.ArgumentParser(description="KCD competitor comparison tool")
    # 容器/公网部署默认监听所有网卡；端口优先读平台下发的 PORT 环境变量
    parser.add_argument("--host", default=os.environ.get("HOST", "0.0.0.0"))
    parser.add_argument("--port", type=int, default=int(os.environ.get("PORT", "8100")))
    args = parser.parse_args()
    server = ThreadingHTTPServer((args.host, args.port), Handler)
    print(f"KCD 同行竞品对比器：http://{args.host}:{args.port}/competitor/")
    print("按 Ctrl+C 停止服务")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
