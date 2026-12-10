import ast
import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SOURCE = ROOT / "index.html"
OUTPUT = Path(__file__).resolve().parent / "data" / "kcd_products.json"


def extract_object(source, marker):
    start = source.index("{", source.index(marker))
    depth = 0
    quote = None
    escaped = False
    line_comment = False
    block_comment = False
    for index in range(start, len(source)):
        char = source[index]
        following = source[index + 1] if index + 1 < len(source) else ""
        if line_comment:
            if char == "\n":
                line_comment = False
            continue
        if block_comment:
            if char == "*" and following == "/":
                block_comment = False
            continue
        if quote:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == quote:
                quote = None
            continue
        if char == "/" and following == "/":
            line_comment = True
            continue
        if char == "/" and following == "*":
            block_comment = True
            continue
        if char in "'\"`":
            quote = char
        elif char == "{":
            depth += 1
        elif char == "}":
            depth -= 1
            if depth == 0:
                return source[start:index + 1]
    raise ValueError(f"Unclosed object: {marker}")


def js_object_to_json(value):
    value = re.sub(r"/\*.*?\*/", "", value, flags=re.S)
    value = re.sub(r"([,{]\s*)([A-Za-z_$][\w$]*)\s*:", r'\1"\2":', value)

    def replace_single(match):
        return json.dumps(ast.literal_eval(match.group(0)), ensure_ascii=False)

    value = re.sub(r"'(?:\\.|[^'\\])*'", replace_single, value)
    value = re.sub(r",\s*([}\]])", r"\1", value)
    return json.loads(value)


def main():
    source = SOURCE.read_text(encoding="utf-8")
    category_text = source[source.index("const CATEGORIES"):]
    category_text = category_text[:category_text.index("const PRODUCT_GROUPS")]
    category_array = category_text[category_text.index("["):category_text.rindex("];") + 1]
    categories = js_object_to_json(category_array)
    raw_products = js_object_to_json(extract_object(source, "const PRODUCTS"))
    category_map = {item["id"]: item["name"] for item in categories}
    products = []
    for model, product in raw_products.items():
        products.append({
            "id": model,
            "category": product["cat"],
            "category_name": category_map[product["cat"]],
            "title": product["title"],
            "image": product["img"],
            "lead": product.get("lead", ""),
            "features": product.get("features", []),
            "columns": product["cols"],
            "rows": product["rows"],
        })
    payload = {
        "source": "KCD CATALOGUE-2026III / KCD website structured catalogue data",
        "categories": categories,
        "products": products,
    }
    OUTPUT.parent.mkdir(parents=True, exist_ok=True)
    OUTPUT.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    missing_images = [p["image"] for p in products if not (ROOT / p["image"]).is_file()]
    if missing_images:
        raise RuntimeError(f"Missing product images: {missing_images}")
    print(f"Extracted {len(products)} series, {sum(len(p['rows']) for p in products)} variants, {len(categories)} categories")
    print("Columns:", sorted({column for p in products for column in p["columns"]}))
    print(f"Saved: {OUTPUT}")


if __name__ == "__main__":
    main()
