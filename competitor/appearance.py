from functools import lru_cache
from io import BytesIO
from pathlib import Path
import re
from urllib.error import HTTPError
from urllib.request import ProxyHandler, Request, build_opener

DIRECT_OPENER = build_opener(ProxyHandler({}))

try:
    from PIL import Image, ImageChops
except ImportError:
    Image = None
    ImageChops = None

MAX_IMAGE_BYTES = 12 * 1024 * 1024
SHOPIFY_SIZE_RE = re.compile(r"_(?:grande|large|medium|original|1024x1024|2048x2048)(?=\.(?:jpe?g|png|webp))")


def compact_shopify_url(url):
    """外观特征只需要160px缩略图，Shopify CDN 改用 compact 尺寸，减少大图的连接与传输开销。"""
    if "cdn.shopify.com" in url:
        return SHOPIFY_SIZE_RE.sub("_compact", url)
    return url


@lru_cache(maxsize=24)
def download_image(url):
    url = compact_shopify_url(url)
    request = Request(url, headers={
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
        "Accept": "image/avif,image/webp,image/png,image/*,*/*;q=0.8",
        "Accept-Language": "en-US,en;q=0.9",
        "Accept-Encoding": "identity",
    })
    try:
        with DIRECT_OPENER.open(request, timeout=12) as response:
            content_type = response.headers.get_content_type()
            if not content_type.startswith("image/"):
                raise ValueError(f"Not an image: {content_type}")
            raw = response.read(MAX_IMAGE_BYTES + 1)
            if len(raw) > MAX_IMAGE_BYTES:
                raise ValueError("Image exceeds 12 MB")
            return raw
    except HTTPError as error:
        error.close()
        raise


@lru_cache(maxsize=24)
def file_image(path):
    return Path(path).read_bytes()


def shape_label(ratio):
    if ratio > 1.1:
        return "横版"
    if ratio < 0.9:
        return "竖版"
    return "方版"


@lru_cache(maxsize=64)
def image_features(raw):
    if Image is None:
        raise RuntimeError("当前 Python 未安装 Pillow，外观分析不可用")
    with Image.open(BytesIO(raw)) as opened:
        # 先在原模式下缩小，再转换色彩模式，避免对全尺寸 RGBA 解码造成内存峰值
        opened.thumbnail((160, 160), Image.Resampling.LANCZOS)
        image = opened.convert("RGBA")
        rgb = image.convert("RGB")
        alpha = image.getchannel("A")
        difference = ImageChops.difference(rgb, Image.new("RGB", rgb.size, "white")).convert("L")
        mask = difference.point(lambda value: 255 if value > 20 else 0)
        mask = ImageChops.darker(mask, alpha)
        bbox = mask.getbbox()
        pixels = list(mask.getdata())
        coverage = sum(value > 0 for value in pixels) / max(len(pixels), 1)
        cropped = rgb.crop(bbox) if bbox and coverage > 0.02 else rgb
        gray = cropped.convert("L")
        small = gray.resize((16, 16), Image.Resampling.LANCZOS)
        values = list(small.getdata())
        average = sum(values) / len(values)
        ahash = sum((1 << index) for index, value in enumerate(values) if value >= average)
        wide = gray.resize((17, 16), Image.Resampling.LANCZOS)
        wide_values = list(wide.getdata())
        dhash = 0
        for y in range(16):
            for x in range(16):
                index = y * 17 + x
                dhash |= (wide_values[index] > wide_values[index + 1]) << (y * 16 + x)
        histogram = [0] * 64
        mask_values = list(mask.getdata())
        for index, (red, green, blue) in enumerate(rgb.getdata()):
            if mask_values[index]:
                histogram[(red // 64) * 16 + (green // 64) * 4 + blue // 64] += 1
        total = sum(histogram)
        if not total:
            histogram = [0] * 64
            for red, green, blue in rgb.getdata():
                histogram[(red // 64) * 16 + (green // 64) * 4 + blue // 64] += 1
            total = sum(histogram)
        histogram = [value / max(total, 1) for value in histogram]
        ratio = cropped.width / max(cropped.height, 1)
        dominant = sorted(range(64), key=lambda index: histogram[index], reverse=True)[:3]
        colors = [f"#{(index // 16) * 64 + 32:02x}{((index % 16) // 4) * 64 + 32:02x}{(index % 4) * 64 + 32:02x}" for index in dominant if histogram[index] > 0]
        return {"ahash": ahash, "dhash": dhash, "histogram": histogram, "ratio": ratio, "shape": shape_label(ratio), "colors": colors, "scene_background": coverage > 0.88}


def hash_similarity(first, second):
    return 1 - ((first ^ second).bit_count() / 256)


def histogram_similarity(first, second):
    return sum(min(a, b) for a, b in zip(first, second))


def compare_features(competitor, kcd, kcd_orientation="", competitor_orientation="", classify_orientation=True, allow_image_orientation=False):
    ahash = hash_similarity(competitor["ahash"], kcd["ahash"])
    dhash = hash_similarity(competitor["dhash"], kcd["dhash"])
    color = histogram_similarity(competitor["histogram"], kcd["histogram"])
    ratio = min(competitor["ratio"], kcd["ratio"]) / max(competitor["ratio"], kcd["ratio"])
    score = round(100 * (0.35 * ahash + 0.25 * dhash + 0.25 * color + 0.15 * ratio))
    if classify_orientation:
        competitor_orientation = competitor_orientation or (competitor["shape"] if allow_image_orientation else "官网未注明")
        own_orientation = kcd_orientation or kcd["shape"]
        orientation_match = competitor_orientation == own_orientation if competitor_orientation != "官网未注明" else None
    else:
        competitor_orientation = own_orientation = "不按横竖版分类"
        orientation_match = None
    color_close = color >= 0.45
    low_confidence = competitor["scene_background"] or kcd["scene_background"]
    orientation_text = "" if orientation_match is None else (f"同为{own_orientation}" if orientation_match else f"版式不同：竞品{competitor_orientation}，KCD{own_orientation}")
    color_text = "主色调较接近" if color_close else "主色调存在差异"
    confidence = "单灯体版式经人工核验" if competitor_orientation else ("含场景背景，结果仅供参考" if low_confidence else "基于白底/产品图估计")
    detail_text = f"{orientation_text}，" if orientation_text else ""
    return {
        "status": "ok",
        "score": score,
        "shape": f"{competitor_orientation} ↔ {own_orientation}",
        "orientation_competitor": competitor_orientation,
        "orientation_kcd": own_orientation,
        "orientation_match": orientation_match,
        "orientation_source": "人工核验" if competitor_orientation and classify_orientation else ("品类规则" if not classify_orientation else "图像估计"),
        "color_match": color_close,
        "colors_competitor": competitor["colors"],
        "colors_kcd": kcd["colors"],
        "summary": f"图像估计相似度 {score}/100；{detail_text}{color_text}。{confidence}，不用于判定材质、工艺或美观优劣。",
    }


def compare_appearance(competitor_url, kcd_path, kcd_orientation="", competitor_orientation="", classify_orientation=True, allow_image_orientation=False):
    if not competitor_url or not kcd_path:
        return {"status": "no_image", "score": None, "summary": "缺少双方产品图，外观未参与匹配。"}
    try:
        competitor = image_features(download_image(competitor_url))
        kcd = image_features(file_image(str(kcd_path)))
        return compare_features(competitor, kcd, kcd_orientation, competitor_orientation, classify_orientation, allow_image_orientation)
    except Exception as error:
        return {"status": "unavailable", "score": None, "summary": f"外观图片分析不可用：{error}。已仅按品类和参数匹配。"}
