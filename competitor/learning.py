import json
import math
import re
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path
from urllib.parse import urlparse

HERE = Path(__file__).resolve().parent
SAMPLES_FILE = HERE / "data" / "training_samples.jsonl"
FEEDBACK_FILE = HERE / "data" / "feedback.jsonl"
MODEL_FILE = HERE / "data" / "category_model.json"
CATEGORIES = {"solar-flood", "work-light", "solar-street", "flood-light", "street-light", "garden-light", "high-bay", "other-lighting"}


def tokens(text):
    english = re.findall(r"[a-z]+|\d+(?:\.\d+)?", text.lower())
    chinese = re.findall(r"[\u4e00-\u9fff]+", text)
    terms = []
    for part in chinese:
        terms.extend(part)
        terms.extend(part[index:index + 2] for index in range(len(part) - 1))
    return english + terms


def read_jsonl(path):
    if not path.is_file():
        return []
    samples = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.strip():
            samples.append(json.loads(line))
    return samples


def train(samples):
    class_documents = Counter()
    class_tokens = defaultdict(Counter)
    totals = Counter()
    vocabulary = set()
    for sample in samples:
        category = sample.get("category")
        text = str(sample.get("text", "")).strip()
        if category not in CATEGORIES or not text:
            continue
        class_documents[category] += 1
        words = tokens(text)
        class_tokens[category].update(words)
        totals[category] += len(words)
        vocabulary.update(words)
    documents = sum(class_documents.values())
    if not documents:
        raise ValueError("没有有效训练样本")
    return {
        "classes": sorted(class_documents),
        "class_documents": dict(class_documents),
        "class_tokens": {key: dict(value) for key, value in class_tokens.items()},
        "totals": dict(totals),
        "vocabulary_size": len(vocabulary),
        "documents": documents,
    }


def predict(model, text):
    words = tokens(text)
    if not words or not model:
        return None
    classes = model["classes"]
    documents = model["documents"]
    vocabulary = model["vocabulary_size"]
    scores = {}
    for category in classes:
        prior = math.log(model["class_documents"][category] / documents)
        denominator = model["totals"][category] + vocabulary
        counts = model["class_tokens"].get(category, {})
        scores[category] = prior + sum(math.log((counts.get(word, 0) + 1) / denominator) for word in words)
    best = max(scores, key=scores.get)
    maximum = max(scores.values())
    probabilities = {key: math.exp(value - maximum) for key, value in scores.items()}
    total = sum(probabilities.values())
    ordered = sorted(probabilities.items(), key=lambda item: item[1], reverse=True)
    confidence = ordered[0][1] / total
    second = ordered[1][1] / total if len(ordered) > 1 else 0
    return {"category": best, "confidence": confidence, "margin": confidence - second}


def retrain():
    samples = read_jsonl(SAMPLES_FILE)
    feedback = read_jsonl(FEEDBACK_FILE)
    model = train(samples + feedback)
    MODEL_FILE.write_text(json.dumps(model, ensure_ascii=False), encoding="utf-8")
    return {"samples": model["documents"], "feedback": len(feedback), "classes": len(model["classes"])}


def learned_category(text):
    if not MODEL_FILE.is_file():
        return ""
    model = json.loads(MODEL_FILE.read_text(encoding="utf-8"))
    result = predict(model, text)
    if result and result["confidence"] >= 0.85 and result["margin"] >= 0.50:
        return result["category"]
    return ""


def save_feedback(payload):
    category = str(payload.get("category", ""))
    name = str(payload.get("name", "")).strip()[:180]
    source_url = str(payload.get("source_url", "")).strip()[:1000]
    if category not in CATEGORIES:
        raise ValueError("请选择有效产品品类")
    if not name or not source_url:
        raise ValueError("纠错样本缺少产品名称或来源")
    entry = {
        "text": name,
        "name": name,
        "source_url": source_url,
        "category": category,
        "solar_structure": str(payload.get("solar_structure", "")) if str(payload.get("solar_structure", "")) in ("integrated", "split", "not-solar", "") else "",
        "installation": [str(item) for item in payload.get("installation", []) if str(item) in ("adapter", "straight-arm", "pole", "bracket", "wall", "pendant", "portable", "surface", "ground")][:10],
        "mount_style": str(payload.get("mount_style", "")) if str(payload.get("mount_style", "")) in ("yoke", "") else "",
        "orientation": str(payload.get("orientation", "")) if str(payload.get("orientation", "")) in ("横版", "竖版", "方版", "") else "",
        "optical_type": str(payload.get("optical_type", "")) if str(payload.get("optical_type", "")) in ("glass", "lens", "hybrid", "optional", "") else "",
        "model": str(payload.get("model", "")).strip()[:120],
        "power_w": clean_numbers(payload.get("power_w")),
        "lumen_lm": clean_numbers(payload.get("lumen_lm")),
        "efficacy_lm_w": clean_numbers(payload.get("efficacy_lm_w")),
        "power_factor": clean_numbers(payload.get("power_factor")),
        "surge_kv": clean_numbers(payload.get("surge_kv")),
        "solar_panel_w": clean_numbers(payload.get("solar_panel_w")),
        "battery_v": clean_numbers(payload.get("battery_v")),
        "battery_ah": clean_numbers(payload.get("battery_ah")),
        "battery_wh": clean_numbers(payload.get("battery_wh")),
        "created_at": datetime.now().astimezone().isoformat(timespec="seconds"),
    }
    entry["data_source"] = "人工规格补充"
    FEEDBACK_FILE.parent.mkdir(parents=True, exist_ok=True)
    with FEEDBACK_FILE.open("a", encoding="utf-8") as output:
        output.write(json.dumps(entry, ensure_ascii=False) + "\n")
    stats = retrain()
    return {"ok": True, **stats}


def clean_numbers(value):
    if not isinstance(value, list):
        return []
    return [float(item) for item in value if isinstance(item, (int, float)) and item >= 0][:30]


def canonical_series(value):
    value = str(value or "").lower().replace("系列", "").strip()
    value = re.sub(r"\s+", "", value)
    value = re.sub(r"\((?:i|ii|iii|iv|v)\)$", "", value)
    return re.sub(r"[^a-z0-9\u4e00-\u9fff]", "", value)


def correction_for(product):
    feedback = read_jsonl(FEEDBACK_FILE)
    for entry in reversed(feedback):
        if entry.get("source_url") == product.get("source_url") and entry.get("name") == product.get("name"):
            return entry
    product_host = urlparse(product.get("source_url", "")).hostname
    product_series = canonical_series(product.get("model") or product.get("name"))
    for entry in reversed(feedback):
        if urlparse(entry.get("source_url", "")).hostname == product_host and canonical_series(entry.get("model") or entry.get("name")) == product_series:
            return entry
    return None


def leave_one_out_accuracy():
    samples = read_jsonl(SAMPLES_FILE)
    correct = 0
    evaluated = 0
    for index, sample in enumerate(samples):
        model = train(samples[:index] + samples[index + 1:])
        result = predict(model, sample["text"])
        evaluated += 1
        if result and result["category"] == sample["category"]:
            correct += 1
    return {"samples": evaluated, "correct": correct, "accuracy": round(correct / max(evaluated, 1), 4), "note": "仅为当前种子样本留一验证，不代表所有网站准确率"}


if __name__ == "__main__":
    print(json.dumps({"training": retrain(), "validation": leave_one_out_accuracy()}, ensure_ascii=False, indent=2))
