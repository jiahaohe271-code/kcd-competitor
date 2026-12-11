import gzip
import html as html_lib
import ipaddress
import json
import math
import os
import re
import shutil
import socket
import ssl
import subprocess
import tempfile
import time
import unicodedata
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from html.parser import HTMLParser
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import unquote, urljoin, urlparse, urlunparse
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

try:
    from . import appearance
    from .appearance import compare_appearance, download_image
except ImportError:
    import appearance
    from appearance import compare_appearance, download_image
try:
    from .learning import correction_for
except ImportError:
    from learning import correction_for

DATA_FILE = Path(__file__).resolve().parent / "data" / "kcd_products.json"
KNOWLEDGE_FILE = Path(__file__).resolve().parent / "data" / "product_knowledge.json"
STRATEGY_FILE = Path(__file__).resolve().parent / "data" / "market_strategy.json"
HANDWRITTEN_FILE = Path(__file__).resolve().parent / "data" / "handwritten_notes.json"
OPTICAL_FILE = Path(__file__).resolve().parent / "data" / "optical_data.json"

# Real-browser headers: some sites' WAF blocks bot-style/unknown agents or
# requests missing Accept-Language (e.g. omid.az returns 403 without them).
BROWSER_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
)
BROWSER_HEADERS = {
    "User-Agent": BROWSER_USER_AGENT,
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
    "Accept-Encoding": "identity",
    "Upgrade-Insecure-Requests": "1",
}
KCD_ROOT = DATA_FILE.parent.parent.parent
MAX_HTML_BYTES = 4 * 1024 * 1024
DEFAULT_MAX_PRODUCTS = 24
FULL_SITE_MAX_PRODUCTS = 500
FULL_SITE_MAX_PAGES = 200
FETCH_WORKERS = 3
CATEGORY_ZH = {
    "solar-flood": "太阳能投光灯",
    "work-light": "便携工作灯",
    "solar-street": "太阳能路灯",
    "flood-light": "市电投光灯",
    "street-light": "市电路灯",
    "garden-light": "庭院灯",
    "high-bay": "工矿灯 / 高棚灯",
    "other-lighting": "其他照明（暂无 KCD 同类）",
}
# KCD 目录书实际收录的品类白名单：竞品分析只保留这几类，其他照明与非照明产品一律不纳入
CATALOGUE_CATEGORIES = {
    "solar-street", "solar-flood", "high-bay", "work-light",
    "garden-light", "flood-light", "street-light",
}
CATEGORY_PATTERNS = [
    ("solar-street", [r"solar\s+(?:street|road)\s*light", r"all[- ]in[- ]one\s+solar", r"太阳能路灯",
                      r"(?:solar|gunes)[\w\s-]*kuc", r"kuc[\w\s-]*(?:solar|gunes)"]),
    ("solar-flood", [r"solar\s+(?:flood|security)\s*light", r"solar\s+floodlight", r"太阳能投光灯", r"太阳能泛光灯",
                     r"(?:solar|gunes)[\w\s-]*projektor", r"projektor[\w\s-]*(?:solar|gunes)"]),
    ("high-bay", [r"high[\s-]*bay\s*light", r"\bufo\s+high[\s-]*bay\b", r"工矿[灯燈]", r"高棚[灯燈]", r"高天井[灯燈]"]),
    ("work-light", [r"\bwork\s*light\b", r"portable\s+(?:rechargeable\s+)?flood\s*light", r"工作灯", r"检修灯"]),
    ("garden-light", [r"(?:garden|pathway|lawn|bollard|pillar)\s*light", r"庭院灯", r"草坪灯", r"花园灯", r"柱灯",
                      r"矮[燈灯]", r"花叢[燈灯]", r"庭[園园][燈灯]",
                      r"qazon[\w\s-]*isigi", r"bag[\w\s-]*isigi",
                      r"(?:tokme|plastik)[\w\s-]*fener"]),
    ("flood-light", [r"\bflood[\s-]*light\b", r"\bfloodlight\b", r"投光[燈灯]", r"泛光[燈灯]", r"projektor"]),
    ("street-light", [r"\b(?:street|road)\s*light\b", r"路[燈灯]", r"kuc[\w\s-]*isigi"]),
]
PRODUCT_URL_RE = re.compile(r"product|produit|produkt|producto|prodotto|produto|item|shop|light|lamp|solar|flood|street|bay|产品", re.I)
EXCLUDED_URL_RE = re.compile(r"login|signin|account|cart|checkout|contact|about|privacy|terms|news|blog|article|category|tag|search|faq|support|download|\.(?:pdf|jpe?g|png|webp|gif|svg|zip)$", re.I)
FULL_EXCLUDED_URL_RE = re.compile(r"login|signin|account|cart|checkout|contact|about|privacy|terms|news|blog|article|search|faq|support|download|\.(?:pdf|jpe?g|png|webp|gif|svg|zip)$", re.I)
RESOURCE_URL_RE = re.compile(r"/uploads?/|/cpimage/|/files?/", re.I)
# 语言切换按钮常用的纯相对链接（如 href="en"），需在拼接前跳过，避免误拼成 detail/en
LANGUAGE_SWITCH_CODES = {
    "en", "tw", "zh", "cn", "jp", "ja", "de", "fr", "es", "ru", "ar", "tr",
    "az", "vi", "th", "ko", "pt", "it", "nl", "pl", "id", "ms", "hk",
}
MODEL_RE = re.compile(r"(?<![A-Z0-9])(?!LED\b|IP\d|CCT\b|AC\b|DC\b)([A-Z]{1,6}(?:-[A-Z0-9]{1,8}){1,4}|[A-Z]{1,5}\d[A-Z0-9-]{1,15})(?![A-Z0-9])")


def numbers(value):
    if value is None:
        return []
    return [float(item.replace(",", "")) for item in re.findall(r"(?<![\w.])\d+(?:,\d{3})*(?:\.\d+)?|(?<![\w.])\.\d+", str(value))]


def numbers_from_patterns(value, patterns):
    if not value:
        return []
    found = []
    for pattern in patterns:
        found.extend(float(match.group(1)) for match in re.finditer(pattern, str(value), re.I))
    return found


def watts(value):
    return numbers_from_patterns(value, [r"(\d+(?:\.\d+)?)\s*(?:w|watt|watts)\b"])


def size_dimensions(value):
    match = re.search(r"(\d+(?:\.\d+)?)\s*[xX×*]\s*(\d+(?:\.\d+)?)", str(value or ""))
    return [float(match.group(1)), float(match.group(2))] if match else []


def orientation_from_size(value):
    dimensions = size_dimensions(value)
    if not dimensions:
        return ""
    ratio = dimensions[0] / max(dimensions[1], 0.001)
    if ratio > 1.1:
        return "横版"
    if ratio < 0.9:
        return "竖版"
    return "方版"


def size_thickness(value):
    match = re.search(r"\d+(?:\.\d+)?\s*[xX×*]\s*\d+(?:\.\d+)?\s*[xX×*]\s*(\d+(?:\.\d+)?)", str(value or ""))
    return float(match.group(1)) if match else 0


def depth_class(value):
    thickness = size_thickness(value)
    if not thickness:
        return ""
    if thickness < 30:
        return "浅壳"
    if thickness <= 50:
        return "中厚壳"
    return "深壳/厚壳"


def surface_form(value):
    dimensions = size_dimensions(value)
    if not dimensions:
        return ""
    ratio = dimensions[0] / max(dimensions[1], 0.001)
    if ratio >= 1.3:
        return "长条发光面"
    if ratio <= 0.77:
        return "窄长发光面"
    return "近方发光面"


def lumens(value):
    if not value:
        return []
    found = []
    for match in re.finditer(r"(\d+(?:\.\d+)?)\s*(?:lm|lumen|lumens)\b(?!\s*/\s*w)", str(value), re.I):
        found.append(float(match.group(1)))
    return found


def efficacy(value):
    if not value:
        return []
    found = []
    for match in re.finditer(r"([\d.,\s/–—-]+?)\s*(?:lm|lumen|lumens)\s*/\s*w\b", str(value), re.I):
        found.extend(numbers(match.group(1)))
    return found


def values_for_unit(value, unit):
    if not value:
        return []
    return [float(match.group(1)) for match in re.finditer(r"(\d+(?:\.\d+)?)\s*" + unit, str(value), re.I)]


def ip_ratings(value):
    return [f"IP{match.group(1)}" for match in re.finditer(r"\bIP\s*([0-9]{2})\b", str(value or ""), re.I)]


LATIN_ASCII_MAP = str.maketrans({
    "ə": "e", "ç": "c", "ş": "s", "ğ": "g", "ı": "i", "ö": "o", "ü": "u",
    "á": "a", "é": "e", "í": "i", "ó": "o", "ú": "u", "â": "a", "î": "i", "û": "u",
})


def normalize_latin(text):
    """解码URL百分号编码并把阿塞拜疆/土耳其等特殊拉丁字母归一化为ASCII，便于小语种品类匹配。"""
    decoded = unquote(str(text or ""))
    # 先小写再归一化，确保大写特殊字母（如 Ə U+018F）也能被同一套小写映射覆盖
    lowered = unicodedata.normalize("NFKC", decoded).lower()
    # NFD分解后丢弃组合标记（如 İ 小写后残留的 U+0307 组合点），避免打断词根匹配
    decomposed = unicodedata.normalize("NFD", lowered)
    flattened = "".join(ch for ch in decomposed if unicodedata.category(ch) != "Mn")
    return flattened.translate(LATIN_ASCII_MAP)


def detect_category(text):
    lowered = normalize_latin(text)
    for category, patterns in CATEGORY_PATTERNS:
        if any(re.search(pattern, lowered, re.I) for pattern in patterns):
            return category
    return ""


# 灯具信号：只有标题含灯类词时，才允许用集合级 hint 兜底，避免把花园水管、秋千等非灯具纳入
LIGHTING_SIGNAL_RE = re.compile(
    r"light|lamp|lantern|led\b|spot|flood|\bbay\b|bollard|isigi|isik|fener|projektor|lampa|ciraq|灯|照明")
SOLAR_CATEGORIES = {"solar-flood", "solar-street"}
STRUCTURE_ZH = {"integrated": "一体式", "split": "分体式", "not-solar": "非太阳能", "": "结构待确认"}
INSTALLATION_ZH = {"adapter": "转接柄/转接头", "straight-arm": "直柄/直臂", "pole": "灯杆安装", "bracket": "支架安装", "wall": "壁装", "pendant": "吊装/悬挂", "portable": "便携手持", "surface": "吸顶/表面安装", "ground": "地插/地埋"}
INSTALLATION_PATTERNS = [
    ("adapter", r"转接柄|转接头|\badapter\b|adapter\s+arm"),
    ("straight-arm", r"直柄|直臂|fixed\s+arm"),
    ("pole", r"灯杆|杆装|pole(?:\s+mount)?|post[\s-]*top"),
    ("bracket", r"支架|\bbracket\b|\byoke\b"),
    ("wall", r"壁装|挂墙|wall[\s-]*mount"),
    ("pendant", r"吊装|吊钩|悬挂|pendant|hook|suspension"),
    ("portable", r"便携|手持|handheld|portable"),
    ("surface", r"吸顶|表面安装|surface[\s-]*mount"),
    ("ground", r"地插|地埋|ground[\s-]*spike"),
]


def detect_solar_structure(text, category):
    value = str(text or "").lower()
    if category not in SOLAR_CATEGORIES:
        return "" if re.search(r"太阳能|\bsolar\b", value, re.I) else "not-solar"
    if re.search(r"分体式|分体太阳能|独立太阳能板|外置太阳能板|\bsplit\s+solar\b|\bseparate\s+(?:solar\s+)?panel\b|\bexternal\s+(?:solar\s+)?panel\b", value, re.I):
        return "split"
    if re.search(r"一体式|一体化|all[\s-]*in[\s-]*one|\bintegrated\s+solar\b", value, re.I):
        return "integrated"
    return ""


def detect_installations(text, category=""):
    value = str(text or "").lower()
    return [key for key, pattern in INSTALLATION_PATTERNS if re.search(pattern, value, re.I) and (key != "portable" or category == "work-light")]


OPTICAL_ZH = {"glass": "玻璃", "lens": "透镜", "hybrid": "玻璃+透镜", "optional": "玻璃/透镜可选", "": "光学结构待确认"}


def detect_optical_type(text):
    value = str(text or "").lower()
    if re.search(r"玻璃\s*[/或、]\s*透镜|玻璃/压片与透镜|glass\s*/\s*lens", value, re.I):
        return "optional"
    has_glass = bool(re.search(r"玻璃|\bglass\b", value, re.I))
    has_lens = bool(re.search(r"透镜|\blens\b", value, re.I))
    if has_glass and has_lens:
        return "hybrid"
    if has_glass:
        return "glass"
    if has_lens:
        return "lens"
    return ""


def detect_beam_angle(text):
    value = str(text or "")
    patterns = [
        r"beam\s*angle\s*[:：]?\s*(\d{2,3})\s*(?:°|deg|degree)?",
        r"发光角度\s*[:：]?\s*(\d{2,3})\s*°?",
        r"光束角(?:\s*[:：])?\s*(\d{2,3})\s*°?",
    ]
    for pattern in patterns:
        match = re.search(pattern, value, re.IGNORECASE)
        if match:
            angle = int(match.group(1))
            if 10 <= angle <= 180:
                return angle
    return None


def kcd_optical_type(series):
    if series.get("knowledge", {}).get("optical_type"):
        return series["knowledge"]["optical_type"]
    family = series.get("knowledge", {}).get("family", "")
    features = " ".join(item.get("h", "") + " " + item.get("p", "") for item in series.get("features", []))
    notes = " ".join(series.get("knowledge", {}).get("selling_points", []) + series.get("knowledge", {}).get("meeting_notes", []) + series.get("knowledge", {}).get("handwritten_notes", []))
    return detect_optical_type(family + " " + series.get("lead", "") + " " + features + " " + notes)


def detect_official_orientation(text):
    value = str(text or "").lower()
    if re.search(r"竖版|竖款|\bvertical\b", value, re.I):
        return "竖版"
    if re.search(r"横版|横款|\bhorizontal\b", value, re.I):
        return "横版"
    if re.search(r"方版|方形|\bsquare\b", value, re.I):
        return "方版"
    return ""


def detect_mount_style(text):
    return "yoke" if re.search(r"U型支架|U形支架|U-bracket|yoke", str(text or ""), re.I) else ""


def kcd_structure_and_installation(series):
    category = series["category"]
    knowledge = series.get("knowledge", {})
    family = knowledge.get("family", "")
    notes = " ".join(knowledge.get("selling_points", []) + knowledge.get("meeting_notes", []) + knowledge.get("handwritten_notes", []))
    structure = knowledge.get("solar_structure") or detect_solar_structure(family + " " + notes, category)
    if category == "solar-flood":
        structure = "split"
    installation = knowledge.get("installation") or detect_installations(family + " " + notes, category)
    if category in ("solar-street", "street-light"):
        installation.append("pole")
    elif category in ("flood-light", "solar-flood"):
        installation.append("bracket")
    elif category == "high-bay":
        installation.append("pendant")
    elif category == "work-light":
        installation.append("portable")
    elif category == "garden-light":
        installation.extend(["pole", "wall"])
    return structure, unique(installation)


def best_number(values, default=None):
    return max(values) if values else default


def load_catalogue():
    payload = json.loads(DATA_FILE.read_text(encoding="utf-8"))
    knowledge = json.loads(KNOWLEDGE_FILE.read_text(encoding="utf-8"))
    payload["strategy"] = json.loads(STRATEGY_FILE.read_text(encoding="utf-8"))
    handwritten = json.loads(HANDWRITTEN_FILE.read_text(encoding="utf-8"))
    optical_data = json.loads(OPTICAL_FILE.read_text(encoding="utf-8")).get("series", {})
    payload["strategy"]["category_notes"] = handwritten["category_notes"]
    payload["strategy"]["handwritten_note"] = handwritten["version_note"]
    payload["source"] = "KCD CATALOGUE-2026III + KCD产品体系_全品类多级逻辑图 + KCD热销产品知识手册_v1.4 + 市场策略会议总结 + 手写产品笔记"
    for series in payload["products"]:
        series["variants"] = [normalise_kcd_variant(series, row) for row in series["rows"]]
        series["knowledge"] = knowledge.get(series["id"], {})
        meeting = payload["strategy"]["series_notes"].get(series["id"], {})
        if meeting:
            series["knowledge"]["meeting_notes"] = meeting["meeting_notes"]
            series["knowledge"].setdefault("sources", []).append("市场策略会议总结")
        if series["id"] in handwritten["series_notes"]:
            series["knowledge"]["handwritten_notes"] = handwritten["series_notes"][series["id"]]
            series["knowledge"].setdefault("sources", []).append("手写产品笔记")
        series["solar_structure"], series["installation"] = kcd_structure_and_installation(series)
        series["mount_style"] = series["knowledge"].get("mount_style", "")
        optical_record = optical_data.get(series["id"], {})
        catalogue_type = optical_record.get("optical_type") or ""
        series["optical_type"] = catalogue_type or kcd_optical_type(series)
        series["optical_source"] = (
            "目录PDF" if catalogue_type
            else ("规格文字" if series["optical_type"] else "未注明")
        )
        series["beam_angle"] = optical_record.get("beam_angle")
        series["beam_angles"] = optical_record.get("beam_angles", [])
        series["optical_efficiency"] = optical_record.get("efficiency")
        series["optical_transmittance"] = optical_record.get("transmittance")
    return payload


def normalise_kcd_variant(series, row):
    raw = dict(zip(series["columns"], row))
    model = row[0]
    luminous = raw.get("Luminous", "")
    battery = raw.get("Battery", "")
    panel = raw.get("Solar Panel", "")
    voltage = values_for_unit(battery, r"v\b")
    capacity = values_for_unit(battery, r"ah\b")
    return {
        "model": model,
        "series_id": series["id"],
        "category": series["category"],
        "raw": raw,
        "power_w": watts(model),
        "ph_lm": lumens(raw.get("PH", "")),
        "mh_lm": lumens(raw.get("MH", "")),
        "lumen_lm": lumens(raw.get("Lumen", "")),
        "efficacy_lm_w": efficacy(luminous),
        "power_factor": numbers(raw.get("Power factor", "")),
        "surge_kv": values_for_unit(raw.get("SPD", ""), r"kv\b"),
        "battery_v": voltage,
        "battery_ah": capacity,
        "battery_wh": [voltage[0] * capacity[0]] if voltage and len(capacity) == 1 else [],
        "solar_panel_w": watts(panel),
        "ip": ip_ratings(" ".join(feature.get("p", "") + " " + feature.get("h", "") for feature in series.get("features", []))),
        "size": raw.get("Size", ""),
        "dimensions": size_dimensions(raw.get("Size", "")),
        "thickness_mm": size_thickness(raw.get("Size", "")),
        "depth_class": depth_class(raw.get("Size", "")),
        "surface_form": surface_form(raw.get("Size", "")),
        "orientation": orientation_from_size(raw.get("Size", "")),
    }


class PageParser(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.text = []
        self.title_parts = []
        self.headings = []
        self.links = []
        self.images = []
        self.meta = {}
        self.json_scripts = []
        self.tables = []
        self._table = None
        self._row = None
        self._cell = None
        self._title = False
        self._heading = None
        self._heading_parts = []
        self._link = None
        self._json = False
        self._json_parts = []
        self._skip = 0

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag in ("script", "style", "noscript", "svg"):
            self._skip += 1
        if tag == "script" and "ld+json" in attrs.get("type", "").lower():
            self._json = True
            self._json_parts = []
        if tag == "title":
            self._title = True
        if tag in ("h1", "h2"):
            self._heading = tag
            self._heading_parts = []
        if tag == "a" and attrs.get("href"):
            self._link = {"href": attrs["href"], "text": []}
        if tag == "img":
            self.images.append({"src": attrs.get("src") or attrs.get("data-src") or "", "alt": attrs.get("alt", "")})
        if tag == "meta":
            key = (attrs.get("property") or attrs.get("name") or "").lower()
            if key and attrs.get("content"):
                self.meta[key] = attrs["content"]
        if tag == "table":
            self._table = []
        elif tag == "tr" and self._table is not None:
            self._row = []
        elif tag in ("td", "th") and self._row is not None:
            self._cell = []
        if tag in ("p", "div", "section", "article", "li", "tr", "br", "h1", "h2", "h3", "h4"):
            self.text.append("\n")

    def handle_endtag(self, tag):
        if tag in ("td", "th") and self._cell is not None:
            self._row.append(clean_text(" ".join(self._cell)))
            self._cell = None
        elif tag == "tr" and self._row is not None:
            if any(self._row):
                self._table.append(self._row)
            self._row = None
        elif tag == "table" and self._table is not None:
            if self._table:
                self.tables.append(self._table)
            self._table = None
            self._row = None
            self._cell = None
        if tag == "title":
            self._title = False
        if tag in ("h1", "h2") and self._heading:
            value = clean_text(" ".join(self._heading_parts))
            if value:
                self.headings.append(value)
            self._heading = None
        if tag == "a" and self._link:
            self._link["text"] = clean_text(" ".join(self._link["text"]))
            self.links.append(self._link)
            self._link = None
        if tag == "script" and self._json:
            self.json_scripts.append("".join(self._json_parts))
            self._json = False
        if tag in ("script", "style", "noscript", "svg"):
            self._skip = max(0, self._skip - 1)
        if tag in ("p", "div", "section", "article", "li", "tr", "h1", "h2", "h3", "h4"):
            self.text.append("\n")

    def handle_data(self, data):
        if self._json:
            self._json_parts.append(data)
        if self._skip:
            return
        value = data.strip()
        if not value:
            return
        self.text.append(value)
        if self._cell is not None:
            self._cell.append(value)
        if self._title:
            self.title_parts.append(value)
        if self._heading:
            self._heading_parts.append(value)
        if self._link is not None:
            self._link["text"].append(value)


class AccordionParser(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.sections = []
        self.current = None
        self.depth = 0
        self.title_tag = ""

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        classes = set(attrs.get("class", "").split())
        if tag == "div" and "elementor-accordion-item" in classes:
            if self.current is not None:
                self.finish_section()
            self.current = {"title": [], "text": [], "images": []}
            self.depth = 0
            return
        if self.current is None:
            return
        if tag == "div":
            self.depth += 1
        if "elementor-accordion-title" in classes:
            self.title_tag = tag
        if tag == "img":
            self.current["images"].append({"src": attrs.get("src") or attrs.get("data-src") or "", "alt": attrs.get("alt", "")})

    def handle_endtag(self, tag):
        if self.current is None:
            return
        if self.title_tag == tag:
            self.title_tag = ""
        if tag == "div":
            if self.depth == 0:
                self.finish_section()
            else:
                self.depth -= 1

    def handle_data(self, data):
        if self.current is None or not data.strip():
            return
        self.current["text"].append(data.strip())
        if self.title_tag:
            self.current["title"].append(data.strip())

    def finish_section(self):
        if self.current is not None:
            self.current["title"] = clean_text(" ".join(self.current["title"]))
            self.sections.append(self.current)
            self.current = None
            self.title_tag = ""

    def close(self):
        super().close()
        self.finish_section()


def clean_text(value):
    return re.sub(r"\s+", " ", html_lib.unescape(str(value or ""))).strip()


def product_nodes(value):
    found = []
    if isinstance(value, list):
        for item in value:
            found.extend(product_nodes(item))
    elif isinstance(value, dict):
        kind = value.get("@type", "")
        kinds = kind if isinstance(kind, list) else [kind]
        if any(str(item).lower() == "product" for item in kinds):
            found.append(value)
        for key, item in value.items():
            if key in ("mainEntity", "itemListElement", "item", "@graph", "hasPart"):
                found.extend(product_nodes(item))
    return found


def schema_text(node):
    if not node:
        return ""
    keys = ("name", "sku", "mpn", "model", "category", "description", "additionalProperty", "offers")
    selected = {key: node.get(key) for key in keys if node.get(key) is not None}
    return json.dumps(selected, ensure_ascii=False)


def first_image(value):
    if isinstance(value, str):
        return value
    if isinstance(value, list):
        return first_image(value[0]) if value else ""
    if isinstance(value, dict):
        return value.get("url") or value.get("contentUrl") or ""
    return ""


def model_from(name, schema):
    for key in ("mpn", "sku", "model"):
        value = schema.get(key) if schema else None
        if isinstance(value, str) and value.strip():
            return value.strip()[:80]
        if isinstance(value, dict) and value.get("value"):
            return str(value["value"])[:80]
    match = MODEL_RE.search(name or "")
    return match.group(1) if match else ""


def product_heading(page):
    for heading in page.headings:
        if len(heading) <= 120 and MODEL_RE.search(heading):
            return heading
    return page.headings[0] if page.headings else ""


def choose_page_image(page, title):
    for image in page.images:
        alt = image.get("alt", "")
        if alt and (alt.lower() in title.lower() or title.lower() in alt.lower()):
            return image["src"]
    for image in page.images:
        if re.search(r"upload|picfile", image["src"], re.I):
            return image["src"]
    for image in page.images:
        if not re.search(r"logo|icon|ico[./_]|footer|foot_|top_|banner|fhome|fpro|fabo|ftel", image["src"], re.I):
            return image["src"]
    return ""


def table_specifications(tables):
    result = {key: [] for key in ("power_w", "lumen_lm", "efficacy_lm_w", "power_factor", "surge_kv", "battery_v", "battery_ah", "battery_wh", "solar_panel_w", "size")}
    variants = []
    for table in tables:
        if len(table) < 2:
            continue
        header = table[0]
        def column(pattern):
            return next((index for index, value in enumerate(header) if re.search(pattern, value, re.I)), None)
        model_col = column(r"\bModel\b|型号")
        if model_col is None:
            continue
        columns = {
            "lumen_lm": column(r"\bLumen\b|Luminous\s+Flux|光通量"),
            "efficacy_lm_w": column(r"Efficacy|光效"),
            "power_factor": column(r"Power\s+Factor|功率因数"),
            "surge_kv": column(r"Surge|浪涌"),
            "solar_panel_w": column(r"Solar\s+Panel|太阳能板"),
            "battery_v": column(r"Battery|电池"),
            "power_w": column(r"Total\s+Watt|Rated\s+Power|\bPower\b|功率"),
            "size": column(r"\bSize\b|尺寸|Dimensions?"),
        }
        columns["battery_ah"] = columns["battery_v"]
        for row in table[1:]:
            def cell(index):
                return row[index] if index is not None and index < len(row) else ""
            model = cell(model_col)
            if not model or not re.search(r"\d", model):
                continue
            starts = {key: len(value) for key, value in result.items()}
            result["power_w"].extend(watts(cell(columns["power_w"])) if columns["power_w"] is not None else watts(model))
            for key in ("lumen_lm", "efficacy_lm_w", "power_factor", "surge_kv", "solar_panel_w"):
                value = cell(columns[key])
                if key == "lumen_lm":
                    result[key].extend(lumens(value))
                elif key == "efficacy_lm_w":
                    result[key].extend(efficacy(value))
                elif key == "power_factor":
                    result[key].extend(numbers(value))
                elif key == "surge_kv":
                    result[key].extend(values_for_unit(value, r"kv\b"))
                else:
                    result[key].extend(watts(value))
            size_value = cell(columns["size"])
            if size_value:
                result["size"].append(size_value)
            battery = cell(columns["battery_v"])
            voltage = values_for_unit(battery, r"v\b")
            capacity = values_for_unit(battery, r"ah\b")
            result["battery_v"].extend(voltage)
            result["battery_ah"].extend(capacity)
            if voltage and capacity:
                result["battery_wh"].append(voltage[0] * capacity[0])
            row_spec = {key: result[key][starts[key]:] for key in result}
            row_spec["model"] = model
            variants.append(row_spec)
    data = {key: unique(value) for key, value in result.items() if value}
    if variants:
        data["_variants"] = variants
    return data


def product_from_page(page, base_url, schema=None, fallback_name="", fallback_url="", category_hint=""):
    schema = schema or {}
    title = clean_text(schema.get("name") or fallback_name or product_heading(page) or page.meta.get("og:title") or "".join(page.title_parts))
    title = re.sub(r"\s+[|–—-]\s+[^|–—-]{2,60}$", "", title).strip() if len(title) > 20 else title
    visible = clean_text(" ".join(page.text))
    combined = clean_text(title + " " + visible + " " + schema_text(schema))
    # 品类只采信产品自身标题/schema 与链接级 hint；不在整页 visible 上检测，避免页脚全站导航菜单污染
    title_signal = normalize_latin(clean_text(schema.get("category", "")) + " " + title)
    category = detect_category(title_signal)
    source_url = fallback_url or base_url
    og_image = page.meta.get("og:image", "")
    if og_image and re.search(r"default", og_image, re.I):
        og_image = ""
    image = first_image(schema.get("image")) or og_image or choose_page_image(page, title)
    title_watts = watts(title)
    specs = {
        "power_w": unique(title_watts or power_values(combined)),
        "lumen_lm": lumens(combined),
        "efficacy_lm_w": efficacy(combined),
        "power_factor": numbers_from_label(combined, "power factor", r">?\s*0?\.\d+"),
        "surge_kv": numbers_after_label(combined, "surge", r"kv\b") + values_for_unit(combined, r"kv\b"),
        "battery_v": numbers_after_label(combined, "battery", r"v\b"),
        "battery_ah": numbers_after_label(combined, "battery", r"ah\b"),
        "solar_panel_w": numbers_after_label(combined, r"solar\s+panel", r"w\b"),
        "cct_k": values_for_unit(combined, r"k\b"),
        "ip": ip_ratings(combined),
    }
    specs["battery_wh"] = [specs["battery_v"][0] * specs["battery_ah"][0]] if specs["battery_v"] and specs["battery_ah"] else []
    # 标题未明确品类时，仅在确有灯具证据（标题灯词或功率/流明/电池等硬规格）下采信集合 hint，排除水管、秋千等非灯具
    if not category and category_hint and (
        LIGHTING_SIGNAL_RE.search(title_signal)
        or any(specs.get(key) for key in ("power_w", "lumen_lm", "efficacy_lm_w", "battery_ah", "battery_v", "battery_wh", "solar_panel_w"))
    ):
        category = category_hint
    table_data = table_specifications(page.tables)
    competitor_variants = table_data.pop("_variants", [])
    for key, value in table_data.items():
        specs[key] = value
    model = model_from(title, schema)
    if not model:
        model_match = re.search(r"\bModel\s*[:：]\s*(.+?)(?=\b(?:Total\s+Watt|LED\s+Type|Voltage|Luminous\s+Flux|Power\s*[:：])\b|$)", visible, re.I)
        if model_match:
            model = clean_text(model_match.group(1))[:120]
    description = clean_text(schema.get("description") or page.meta.get("description") or "")[:700]
    solar_structure = detect_solar_structure(title, category) or detect_solar_structure(description, category) or detect_solar_structure(visible[:12000], category)
    installation = detect_installations(title + " " + description + " " + visible[:12000], category)
    dimension_orientation = orientation_from_size(" ".join(specs.get("size", [])))
    official_orientation = detect_official_orientation(title + " " + description) or detect_official_orientation(visible[:12000]) or dimension_orientation
    table_text = " ".join(" ".join(row) for table in page.tables for row in table)
    optical_evidence = title + " " + description + " " + table_text
    if not page.tables and fallback_name:
        optical_evidence += " " + visible[:4000]
    optical_type = detect_optical_type(optical_evidence)
    beam_angle = detect_beam_angle(combined) or detect_beam_angle(table_text)
    size_text = " ".join(specs.get("size", []))
    return {
        "id": re.sub(r"[^A-Za-z0-9]+", "-", model or title)[:60].strip("-").lower() or "product",
        "model": model,
        "name": title[:180] or "Unnamed product",
        "category": category,
        "category_name": CATEGORY_ZH.get(category, "未识别品类"),
        "solar_structure": solar_structure,
        "structure_name": STRUCTURE_ZH[solar_structure],
        "orientation": official_orientation,
        "orientation_source": "官网文字" if detect_official_orientation(title + " " + description) or detect_official_orientation(visible[:12000]) else ("官网尺寸" if dimension_orientation else ""),
        "optical_type": optical_type,
        "optical_name": OPTICAL_ZH[optical_type],
        "optical_source": "当前产品规格文字" if optical_type else "未注明",
        "beam_angle": beam_angle,
        "dimensions": size_dimensions(size_text),
        "thickness_mm": size_thickness(size_text),
        "depth_class": depth_class(size_text),
        "surface_form": surface_form(size_text),
        "installation": installation,
        "installation_names": [INSTALLATION_ZH[item] for item in installation],
        "mount_style": detect_mount_style(title + " " + description + " " + visible[:12000]),
        "description": description,
        "image": resolve_url(source_url, image) if image else "",
        "source_url": source_url,
        "specs": specs,
        "variants": competitor_variants,
        "evidence": combined[:16000],
    }


def numbers_from_label(text, label, value_pattern):
    found = []
    for match in re.finditer(label + r".{0,90}?" + value_pattern, text, re.I):
        values = numbers(match.group(0))
        if values:
            found.append(values[-1])
    return found


def numbers_after_label(text, label, unit):
    found = []
    pattern = label + r"[^,;!?]{0,60}?(\d+(?:\.\d+)?)\s*" + unit
    for match in re.finditer(pattern, text, re.I):
        found.append(float(match.group(1)))
    return found


def power_values(text):
    labels = r"(?:Total\s+Watt|Rated\s+Power|Power|Wattage|電力瓦[數数]|功[率]|瓦[數数]|光[源緣])"
    following_labels = r"(?:LED\s+Type|Voltage|Luminous\s+Flux|Luminous\s+Efficacy|Lumen|Battery|Solar\s+Panel|Rating|IP\s+Rating|Service\s+Life|Color\s+Temperature|Power\s+Factor|CCT|CRI|Lumen\s+Maintenance|Driver|Housing|Body\s+Color|Beam\s+Angle|Working\s+Temperature|Storage\s+Temperature|Surge\s+Protection|Model|Description|Application)"
    found = []
    for match in re.finditer(labels + r"\s*[:：]?\s*(.{0,400}?)(?=\b" + following_labels + r"\b|$)", text, re.I):
        found.extend(watts(match.group(1)))
    # 中文等无英文结束标签、且标签距结尾超过窗口的场景：直接取中文标签后短窗口内的功率
    chinese_labels = r"(?:電力瓦[數数]|功[率]|瓦[數数]|光[源緣])"
    for match in re.finditer(chinese_labels + r"\s*[:：]?\s*(.{0,60})", text, re.I):
        found.extend(watts(match.group(1)))
    return unique(found)


def accordion_products(html, base_url):
    parser = AccordionParser()
    parser.feed(html)
    parser.close()
    products = []
    for section in parser.sections:
        title = section["title"]
        text = clean_text(" ".join(section["text"]))
        if not title or not re.search(r"Model\s*[:：]|Total\s+Watt\s*[:：]|Luminous\s+Flux\s*[:：]", text, re.I):
            continue
        category = detect_category(title)
        if category not in CATALOGUE_CATEGORIES:
            continue
        page = PageParser()
        page.text = section["text"]
        page.headings = [title]
        page.images = section["images"]
        fragment = re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")
        product = product_from_page(page, base_url, fallback_name=title, fallback_url=base_url.split("#")[0] + "#product-" + fragment)
        product["category"] = category
        product["category_name"] = CATEGORY_ZH[category]
        product["data_warnings"] = []
        products.append(product)
    duplicate_groups = {}
    for product in products:
        specs = product["specs"]
        signature = (product["model"], tuple(unique(specs["power_w"])), tuple(unique(specs["lumen_lm"])), tuple(unique(specs["efficacy_lm_w"])))
        if product["model"] and any(signature[1:]):
            duplicate_groups.setdefault(signature, []).append(product)
    for group in duplicate_groups.values():
        if len(group) < 2:
            continue
        for product in group:
            product["data_warnings"].append("该区块的型号及参数与其他产品区块完全重复，可能是网站复用占位内容；对比仅供初筛，需索取对应规格书。")
    return products


def active_nav_category(html, base_url):
    current = urlparse(base_url).path.rstrip("/").lower()
    pattern = r"<li[^>]*class=['\"]([^'\"]*(?:al|active|current|cur|on)['\"])[^>]*>\s*<a[^>]*href=['\"]([^'\"]+)['\"][^>]*>(.*?)</a>"
    for match in re.finditer(pattern, html, re.I | re.S):
        href = match.group(2)
        if urlparse(href).path.rstrip("/").lower() == current or "productshow" in current or "detail" in current:
            text = clean_text(re.sub(r"<[^>]+>", " ", match.group(3)))
            detected = detect_category(text)
            return detected if detected in CATALOGUE_CATEGORIES else ""
    return ""


def breadcrumb_category(html):
    """从面包屑导航提取当前产品品类。

    面包屑以“首頁/首页/Home”为起点，末级通常是产品型号，倒数第二级是品类；
    取起点后窗口内的锚点文本，倒序找到第一个可识别的品类。
    """
    anchor = re.search(r"(?is)<a[^>]*>\s*(?:首頁|首页|home)\s*</a>", html)
    if not anchor:
        return ""
    window = html[anchor.start(): anchor.start() + 2500]
    labels = re.findall(r"(?is)<a[^>]*>(.*?)</a>", window)
    for raw in reversed(labels):
        label = clean_text(re.sub(r"(?s)<[^>]+>", " ", raw))
        detected = detect_category(label)
        if detected in CATALOGUE_CATEGORIES:
            return detected
    return ""


def parse_page(html, base_url, category_hint="", fallback_name="", allow_sparse=False):
    parser = PageParser()
    parser.feed(html)
    category_hint = category_hint or active_nav_category(html, base_url) or breadcrumb_category(html)
    schemas = []
    for raw in parser.json_scripts:
        try:
            schemas.extend(product_nodes(json.loads(raw)))
        except (json.JSONDecodeError, TypeError):
            continue
    products = [product_from_page(parser, base_url, node) for node in schemas]
    if not products:
        products = accordion_products(html, base_url)
    if not products:
        effective_fallback = fallback_name if fallback_name and not product_heading(parser) else ""
        candidate = product_from_page(parser, base_url, fallback_name=effective_fallback, category_hint=category_hint)
        path = urlparse(base_url).path
        product_signal = bool(candidate["category"] and (candidate["model"] or candidate["specs"]["power_w"] or candidate["specs"]["lumen_lm"]))
        generic_titles = {"solar flood light", "solar street light", "flood light", "street light", "high bay light", "work light", "garden light"}
        detail_pattern = r"productshow|product[-_/]?detail|/products?/(?!info|list|category|index|page)[A-Za-z0-9_]+"
        current_is_detail = bool(re.search(detail_pattern, path, re.I))
        # 当前页不是详情页、却又包含大量详情链接时，判定为集合页，避免把集合页本身当成产品
        has_detail_links = not current_is_detail and any(
            re.search(detail_pattern, link["href"], re.I) for link in parser.links)
        sparse_signal = bool(allow_sparse and fallback_name and candidate["category"] and candidate["image"])
        if (product_signal or sparse_signal) and path.strip("/") and (candidate["name"].lower() not in generic_titles or sparse_signal) and not has_detail_links:
            if sparse_signal and not any(candidate["specs"].get(key) for key in ("power_w", "lumen_lm", "efficacy_lm_w", "solar_panel_w", "battery_wh", "power_factor", "surge_kv")):
                candidate["data_warnings"] = ["该竞品详情页仅提供产品图片，未提供可提取的参数；目前只能进行外观匹配，请通过规格书或“数据纠错并训练”补充参数。"]
            products = [candidate]
    return parser, products


def safe_url(url, allow_private=False):
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.hostname or parsed.username or parsed.password:
        raise ValueError("只支持有效的 http/https 网址")
    if not allow_private:
        addresses = socket.getaddrinfo(parsed.hostname, parsed.port or (443 if parsed.scheme == "https" else 80), type=socket.SOCK_STREAM)
        for address in addresses:
            ip = ipaddress.ip_address(address[4][0])
            if not ip.is_global:
                raise ValueError("出于安全原因，不能抓取内网或本机地址")
    return url


class SafeRedirect(HTTPRedirectHandler):
    def __init__(self, allow_private):
        self.allow_private = allow_private

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        safe_url(newurl, self.allow_private)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _fetch_html(url, timeout=15, allow_private=False):
    safe_url(url, allow_private)
    request = Request(url, headers=dict(BROWSER_HEADERS))
    opener = build_opener(ProxyHandler({}), SafeRedirect(allow_private))
    with opener.open(request, timeout=timeout) as response:
        content_type = response.headers.get_content_type()
        if content_type not in ("text/html", "application/xhtml+xml"):
            raise ValueError(f"该地址返回的是 {content_type}，不是网页")
        raw = response.read(MAX_HTML_BYTES + 1)
        if len(raw) > MAX_HTML_BYTES:
            raise ValueError("网页超过 4 MB，已停止读取")
        if response.headers.get("Content-Encoding", "").lower() == "gzip":
            raw = gzip.decompress(raw)
        charset = response.headers.get_content_charset()
        if not charset:
            match = re.search(br"<meta[^>]+charset=[\"']?([A-Za-z0-9_-]+)", raw[:5000], re.I)
            charset = match.group(1).decode("ascii", "ignore") if match else "utf-8"
        try:
            return raw.decode(charset, errors="replace"), response.geturl()
        except LookupError:
            return raw.decode("utf-8", errors="replace"), response.geturl()


def fetch_html(url, timeout=15, allow_private=False):
    try:
        return _fetch_html(url, timeout, allow_private)
    except (URLError, ssl.SSLError) as error:
        if isinstance(error, HTTPError):
            raise
        if url.lower().startswith("https://"):
            fallback = "http://" + url[len("https://"):]
            return _fetch_html(fallback, timeout, allow_private)
        raise


def fetch_image(url, allow_private=False, timeout=15):
    safe_url(url, allow_private)
    request = Request(url, headers={
        "User-Agent": BROWSER_USER_AGENT,
        "Accept": "image/avif,image/webp,image/png,image/*,*/*;q=0.8",
        "Accept-Language": "en-US,en;q=0.9",
        "Accept-Encoding": "identity",
    })
    opener = build_opener(ProxyHandler({}), SafeRedirect(allow_private))
    with opener.open(request, timeout=timeout) as response:
        content_type = response.headers.get_content_type()
        if not content_type.startswith("image/"):
            raise ValueError("该地址不是图片")
        raw = response.read(12 * 1024 * 1024 + 1)
        if len(raw) > 12 * 1024 * 1024:
            raise ValueError("图片超过 12 MB")
        return raw, content_type


def chrome_executable():
    candidates = [
        os.environ.get("KCD_CHROME", ""),
        shutil.which("chrome") or "",
        shutil.which("google-chrome") or "",
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
    ]
    return next((path for path in candidates if path and Path(path).is_file()), "")


def render_html_with_chrome(url, allow_private=False, timeout=45):
    executable = chrome_executable()
    if not executable:
        raise RuntimeError("未找到 Chrome 或 Edge，无法使用浏览器渲染模式")
    safe_url(url, allow_private)
    with tempfile.TemporaryDirectory(prefix="kcd-competitor-chrome-") as profile:
        command = [
            executable, "--headless=new", "--disable-gpu", "--no-proxy-server", "--no-first-run", "--no-default-browser-check",
            "--disable-extensions", "--disable-dev-shm-usage", "--window-size=1440,1000",
            "--virtual-time-budget=8000", f"--user-data-dir={profile}", "--dump-dom", url,
        ]
        result = subprocess.run(command, capture_output=True, timeout=timeout)
    html = result.stdout.decode("utf-8", errors="replace")
    if len(html.encode("utf-8")) > MAX_HTML_BYTES:
        raise RuntimeError("浏览器渲染后的网页超过 4 MB")
    if len(html.strip()) < 100:
        error = result.stderr.decode("utf-8", errors="replace")[-400:]
        raise RuntimeError("浏览器未能取得网页内容" + ("：" + error if error else ""))
    return html, url


def normalise_input_url(value):
    value = str(value or "").strip()
    if not re.match(r"^https?://", value, re.I):
        value = "https://" + value
    parsed = urlparse(value)
    return urlunparse((parsed.scheme, parsed.netloc, parsed.path or "/", parsed.params, parsed.query, ""))


COLLECTION_PRODUCT_RE = re.compile(r"/collections/[^/]+/products/([^/]+)")


def resolve_url(base_url, href):
    """解析页面链接。

    部分站点把“相对于站点根”的链接写成无前置斜杠的相对路径（如 tw/product/detail/x），
    标准 urljoin 在深层页面会以当前文档目录为基准，拼出重复路径（.../tw/product/info/tw/product/...）导致全部 404。
    检测到该情况时改用站点根作为基准重新解析。
    """
    if not href:
        return base_url
    href = href.strip()
    joined = urljoin(base_url, href)
    if href.startswith(("http://", "https://", "//", "/", "#", "javascript:", "mailto:", "tel:", "data:")):
        return joined
    base_segments = [segment for segment in urlparse(base_url).path.split("/") if segment]
    first = href.split("/", 1)[0].lower()
    joined_segments = [segment for segment in urlparse(joined).path.split("/") if segment]
    starts_with_site_root = bool(base_segments) and first == base_segments[0].lower()
    has_repeated_segment = len(joined_segments) != len(set(joined_segments))
    if starts_with_site_root or has_repeated_segment:
        parsed = urlparse(base_url)
        joined = urljoin(f"{parsed.scheme}://{parsed.netloc}/", href)
    return joined


def canonicalize_product_url(absolute):
    """Shopify 同一产品有 /collections/<集合>/products/<产品> 与 /products/<产品> 两个URL，归一化到后者以避免重复抓取。"""
    return COLLECTION_PRODUCT_RE.sub(r"/products/\1", absolute)


def link_candidates(parser, base_url, full_site=False):
    origin = urlparse(base_url)
    found = {}
    excluded = FULL_EXCLUDED_URL_RE if full_site else EXCLUDED_URL_RE
    for link in parser.links:
        if link["href"].strip().lower() in LANGUAGE_SWITCH_CODES:
            continue
        absolute = canonicalize_product_url(resolve_url(base_url, link["href"]).split("#")[0])
        parsed = urlparse(absolute)
        if parsed.scheme not in ("http", "https") or parsed.netloc != origin.netloc or excluded.search(absolute) or RESOURCE_URL_RE.search(parsed.path):
            continue
        context = absolute + " " + link["text"]
        detail = bool(re.search(r"productshow|product[-_]?detail|/products?/[^/]+", absolute, re.I))
        product_area = bool(re.search(r"/product(?:/|$)", parsed.path, re.I))
        category = detect_category(context)
        if category not in CATALOGUE_CATEGORIES:
            category = ""
        score = (16 if detail else 0) + (10 if product_area else 0) + (8 if re.search(r"/products?/", absolute, re.I) else 0) + (4 if category else 0) + (2 if PRODUCT_URL_RE.search(context) else 0)
        if full_site:
            score = max(score, 1)
        if score < (1 if full_site else 4):
            continue
        entry = found.setdefault(absolute, {"url": absolute, "score": 0, "category": "", "name": "", "detail": detail})
        entry["score"] = max(score, entry["score"])
        if category:
            entry["category"] = category
        if clean_text(link["text"]):
            entry["name"] = clean_text(link["text"])
    return interleave_candidates(list(found.values()))


def interleave_candidates(candidates):
    ordered = sorted(candidates, key=lambda item: (-item["score"], item["url"]))
    groups = {}
    for entry in ordered:
        groups.setdefault(entry["category"] or "other", []).append(entry)
    result = []
    while any(groups.values()):
        for category in sorted(groups):
            if groups[category]:
                result.append(groups[category].pop(0))
    return result


def sitemap_candidates(base_url, allow_private=False):
    parsed = urlparse(base_url)
    sitemap_url = f"{parsed.scheme}://{parsed.netloc}/sitemap.xml"
    try:
        safe_url(sitemap_url, allow_private)
        request = Request(sitemap_url, headers={"User-Agent": "Mozilla/5.0 (compatible; KCD-Competitor-Comparison/1.1)", "Accept-Encoding": "identity"})
        opener = build_opener(ProxyHandler({}), SafeRedirect(allow_private))
        with opener.open(request, timeout=10) as response:
            raw = response.read(4 * 1024 * 1024 + 1)
        if len(raw) > 4 * 1024 * 1024:
            return []
        root = ET.fromstring(raw)
        candidates = []
        for element in root.iter():
            if element.tag.split("}")[-1] != "loc" or not element.text:
                continue
            url = element.text.strip().split("#")[0]
            location = urlparse(url)
            if location.scheme not in ("http", "https") or location.netloc != parsed.netloc or FULL_EXCLUDED_URL_RE.search(url):
                continue
            detail = bool(re.search(r"productshow|product[-_]?detail|/products?/[^/]+", url, re.I))
            product_area = bool(re.search(r"/product(?:/|$)", location.path, re.I))
            candidates.append({"url": url, "score": (16 if detail else 1) + (10 if product_area else 0), "category": detect_category(url), "name": "", "detail": detail})
        return candidates[:1000]
    except (HTTPError, URLError, ValueError, OSError, ET.ParseError):
        return []


def listing_products(parser, base_url):
    results = []
    for link in parser.links:
        name = clean_text(link["text"])
        if detect_category(name) not in CATALOGUE_CATEGORIES or not (watts(name) or MODEL_RE.search(name)):
            continue
        url = resolve_url(base_url, link["href"]).split("#")[0]
        results.append(product_from_page(parser, url, fallback_name=name, fallback_url=url))
    return results


def dedupe_products(products, limit=DEFAULT_MAX_PRODUCTS):
    unique = {}
    for product in products:
        if not product["name"] or product["category"] not in CATALOGUE_CATEGORIES:
            continue
        identity = re.sub(r"\W", "", (product.get("model") or product["name"]).lower())
        key = (identity, re.sub(r"\W", "", product["name"].lower()))
        if key not in unique:
            product["id"] = f"product-{len(unique) + 1}"
            product["alternate_sources"] = []
            unique[key] = product
        else:
            existing = unique[key]
            if product["source_url"] != existing["source_url"]:
                existing.setdefault("alternate_sources", []).append(product["source_url"])
            warnings = existing.setdefault("data_warnings", [])
            for warning in product.get("data_warnings", []):
                if warning not in warnings:
                    warnings.append(warning)
    return list(unique.values())[:limit]


def build_report(products, catalogue, source_url, warnings, pages_fetched, mode="website", max_products=DEFAULT_MAX_PRODUCTS, on_progress=None):
    comparisons = []
    unique_products = dedupe_products(products, max_products)
    appearance_enabled = mode in ("website", "html") and urlparse(source_url).hostname != "example.com"
    if appearance_enabled:
        if on_progress:
            on_progress({"stage": "appearance", "pages_fetched": pages_fetched, "total_pages": pages_fetched,
                         "products": len(unique_products), "message": "正在计算产品外观相似度"})
        # 全局并发预取所有竞品图并填充缓存，避免按产品串行下载拖慢外观分析
        image_urls = list(dict.fromkeys(product["image"] for product in unique_products if product.get("image")))

        def prefetch_image(image_url):
            try:
                download_image(image_url)
            except Exception:
                return

        with ThreadPoolExecutor(max_workers=FETCH_WORKERS) as executor:
            list(executor.map(prefetch_image, image_urls))
    total_unique = len(unique_products)
    for index, product in enumerate(unique_products):
        correction = correction_for(product)
        if correction:
            product["category"] = correction["category"]
            product["category_name"] = CATEGORY_ZH[correction["category"]]
            if correction.get("solar_structure"):
                product["solar_structure"] = correction["solar_structure"]
                product["structure_name"] = STRUCTURE_ZH[correction["solar_structure"]]
            if correction.get("installation"):
                product["installation"] = correction["installation"]
                product["installation_names"] = [INSTALLATION_ZH[item] for item in correction["installation"]]
            if correction.get("mount_style"):
                product["mount_style"] = correction["mount_style"]
            if correction.get("orientation"):
                product["orientation"] = correction["orientation"]
                product["orientation_source"] = "人工核验"
            if correction.get("optical_type"):
                product["optical_type"] = correction["optical_type"]
                product["optical_name"] = OPTICAL_ZH[correction["optical_type"]]
            if correction.get("model"):
                product["model"] = correction["model"]
            for key in ("power_w", "lumen_lm", "efficacy_lm_w", "power_factor", "surge_kv", "solar_panel_w", "battery_v", "battery_ah", "battery_wh"):
                if correction.get(key):
                    product["specs"][key] = correction[key]
            if not correction.get("battery_wh") and correction.get("battery_v") and correction.get("battery_ah"):
                product["specs"]["battery_wh"] = [correction["battery_v"][0] * correction["battery_ah"][0]]
            product.setdefault("data_warnings", []).append("已应用本机人工纠错或规格补充；请保留来源规格书作为复核依据。")
        matches = match_products(product, catalogue["products"], include_appearance=appearance_enabled, strict_structure=False)
        comparisons.append({"competitor": product, "matches": matches})
        if on_progress:
            on_progress({"stage": "matching", "pages_fetched": pages_fetched, "total_pages": pages_fetched,
                         "products": total_unique, "analyzed": index + 1, "total_products": total_unique,
                         "message": "正在逐个分析产品并匹配 KCD 型号"})
    duplicated = [product for product in unique_products if product.get("data_warnings")]
    if duplicated:
        warnings.append(f"网站有 {len(duplicated)} 个产品区块重复使用相同型号和参数，已在对应产品中标记，报价前需索取规格书。")
    return {
        "created_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "source_url": source_url,
        "mode": mode,
        "pages_fetched": pages_fetched,
        "warnings": warnings,
        "catalogue": {"series": len(catalogue["products"]), "categories": len(catalogue["categories"]), "source": catalogue["source"], "strategy": catalogue["strategy"]},
        "products": comparisons,
    }


def release_image_caches():
    """分析结束后释放外观图像缓存并强制回收，避免在 512MB 小内存容器内多次请求累积导致 OOM。"""
    import gc
    for cached in (appearance.download_image, appearance.file_image, appearance.image_features):
        try:
            cached.cache_clear()
        except Exception:
            pass
    gc.collect()


def analyze_website(url, catalogue=None, max_pages=8, allow_private=False, full_site=False, on_progress=None):
    catalogue = catalogue or load_catalogue()
    full_site = bool(full_site or int(max_pages) > 12)
    max_pages = max(1, min(int(max_pages), FULL_SITE_MAX_PAGES if full_site else 12))
    max_products = FULL_SITE_MAX_PRODUCTS if full_site else DEFAULT_MAX_PRODUCTS
    start_url = normalise_input_url(url)
    warnings = []
    products = []
    fetched = 0

    def emit(stage, message=""):
        if not on_progress:
            return
        try:
            on_progress({
                "stage": stage,
                "pages_fetched": fetched,
                "total_pages": max_pages,
                "products": sum(1 for item in products if item["category"] in CATALOGUE_CATEGORIES),
                "message": message,
            })
        except Exception:
            pass
    try:
        first_html, final_url = fetch_html(start_url, allow_private=allow_private)
    except (HTTPError, URLError, TimeoutError, ValueError, OSError) as error:
        try:
            first_html, final_url = render_html_with_chrome(start_url, allow_private=allow_private)
            warnings.append("直接读取失败，已使用本机浏览器渲染获取网页。")
        except (RuntimeError, OSError, subprocess.SubprocessError, ValueError) as browser_error:
            reason = getattr(error, "reason", error)
            raise RuntimeError(f"无法读取该网站：{reason}。浏览器渲染也未能完成（{browser_error}）。如网站需要登录或验证码，请改用“粘贴 HTML”模式。") from error
    fetched += 1
    parser, page_products = parse_page(first_html, final_url)
    products.extend(page_products)
    emit("crawl", "已读取首页，正在分析产品链接")
    seen = {final_url}
    queued = set()
    frontier = []
    known_categories = {}

    def enqueue(candidates):
        new_items = []
        for item in candidates:
            target = item["url"]
            if target in seen or target in queued:
                continue
            if not item["category"]:
                item["category"] = known_categories.get(target.lower(), "")
            if item["category"]:
                known_categories[target.lower()] = item["category"]
            queued.add(target)
            new_items.append(item)
        if new_items:
            frontier.extend(new_items)
            frontier[:] = interleave_candidates(frontier)

    def take_batch(size):
        # 优先抓取产品详情页，集合页仅用于发现链接，避免在有限页数里浪费在不含参数的列表页
        detail_positions = [i for i, item in enumerate(frontier) if item["detail"]]
        picked = detail_positions[:size]
        if len(picked) < size:
            chosen = set(picked)
            picked += [i for i in range(len(frontier)) if i not in chosen][:size - len(picked)]
        batch = [frontier[i] for i in picked]
        for i in sorted(picked, reverse=True):
            del frontier[i]
        return batch

    def crawl_one(candidate):
        link = candidate["url"]
        try:
            page_html, resolved = fetch_html(link, allow_private=allow_private)
            page_parser, found = parse_page(page_html, resolved, category_hint=candidate["category"],
                                            fallback_name=candidate.get("name", ""),
                                            allow_sparse=bool(candidate.get("name") and candidate.get("detail")))
            more = link_candidates(page_parser, resolved, full_site=full_site)
            return found, more, ""
        except (HTTPError, URLError, TimeoutError, ValueError, OSError) as error:
            return [], [], f"跳过无法读取的页面：{link}（{getattr(error, 'reason', error)}）"

    sitemap_pool = sitemap_candidates(final_url, allow_private=allow_private) if full_site and len(page_products) < 2 else []
    if len(page_products) < 2:
        enqueue(link_candidates(parser, final_url, full_site=full_site))
    while (frontier or sitemap_pool) and fetched < max_pages:
        if not frontier:
            pool, sitemap_pool = sitemap_pool, []
            enqueue(pool)
            if not frontier:
                continue
        size = min(FETCH_WORKERS, max_pages - fetched, len(frontier))
        batch = take_batch(size)
        for item in batch:
            target = item["url"]
            queued.discard(target)
            seen.add(target)
        with ThreadPoolExecutor(max_workers=size) as executor:
            results = list(executor.map(crawl_one, batch))
        fetched += len(batch)
        discovered = []
        for found, more, error_message in results:
            products.extend(found)
            if error_message:
                warnings.append(error_message)
            discovered.extend(more)
        if discovered:
            enqueue(discovered)
        emit("crawl", "正在读取竞品网页")
    if not products:
        try:
            rendered_html, rendered_url = render_html_with_chrome(final_url, allow_private=allow_private)
            parser, rendered_products = parse_page(rendered_html, rendered_url)
            products.extend(rendered_products)
            if rendered_products:
                warnings.append("静态 HTML 未识别到产品，已使用本机浏览器渲染补充。")
        except (RuntimeError, OSError, subprocess.SubprocessError, ValueError) as browser_error:
            warnings.append(f"浏览器渲染补充失败：{browser_error}")
    if not products:
        products.extend(listing_products(parser, final_url))
    if not products:
        warnings.append("未识别到带品类或规格的产品。可尝试输入具体产品详情页，或改用“粘贴 HTML”模式。")
    elif len(products) > max_products:
        warnings.append(f"结果较多，仅展示前 {max_products} 个已识别产品。")
    emit("appearance", "正在生成对比报告")
    final_report = build_report(products, catalogue, final_url, warnings, fetched, max_products=max_products, on_progress=on_progress)
    release_image_caches()
    return final_report


def analyze_html(html, url, catalogue=None):
    catalogue = catalogue or load_catalogue()
    source_url = normalise_input_url(url or "https://example.com/")
    parser, products = parse_page(html, source_url)
    if not products:
        products = listing_products(parser, source_url)
    warnings = [] if products else ["这段 HTML 中未识别到产品，请确认复制的是包含产品名称和规格的页面。"]
    html_report = build_report(products, catalogue, source_url, warnings, 1, mode="html")
    release_image_caches()
    return html_report


def finalise_confidence(competitor, match):
    review = []
    if competitor["category"] in SOLAR_CATEGORIES and not competitor.get("solar_structure"):
        review.append("一体式/分体式待确认")
    if not competitor.get("installation"):
        review.append("安装方式待确认")
    if not competitor.get("optical_type"):
        review.append("光学结构待确认")
    if competitor["category"] in ("solar-flood", "flood-light") and not competitor.get("orientation"):
        review.append("横竖版式待确认")
    match["review_reasons"] = review
    critical_review = (competitor["category"] in SOLAR_CATEGORIES and not competitor.get("solar_structure")) or (competitor["category"] in ("solar-flood", "flood-light") and not competitor.get("orientation"))
    match["requires_review"] = bool(critical_review)
    if critical_review:
        match["confidence"] = "待确认"
    elif match["score"] >= 70:
        match["confidence"] = "高度匹配"
    elif match["score"] >= 45:
        match["confidence"] = "相近匹配"
    else:
        match["confidence"] = "初步匹配"
    match["evidence"] = {
        "category": competitor.get("orientation_source") or "官网标题与分类",
        "structure": "官网结构描述" if competitor.get("solar_structure") else "未注明",
        "orientation": competitor.get("orientation_source") or "未注明",
        "optical": "官网规格文字" if competitor.get("optical_type") else "未注明",
        "installation": "官网规格文字" if competitor.get("installation") else "未注明",
        "parameters": "官网规格表" if competitor.get("variants") else "官网文字",
        "appearance": "图像特征估计（未校准）",
    }


def match_products(competitor, kcd_products, include_appearance=False, strict_structure=False):
    if not competitor["category"]:
        return []
    required_structure = competitor.get("solar_structure", "")
    if strict_structure and competitor["category"] in SOLAR_CATEGORIES and required_structure not in ("integrated", "split"):
        return []
    if required_structure in ("integrated", "split"):
        kcd_products = [series for series in kcd_products if series.get("solar_structure") == required_structure]
        if not kcd_products:
            return []
    matches = []
    for series in kcd_products:
        if series["category"] != competitor["category"]:
            continue
        best = None
        for variant in series["variants"]:
            score, reasons, confidence = match_score(competitor, variant, series)
            if best is None or score > best[0]:
                best = (score, variant, reasons, confidence)
        score, variant, reasons, confidence = best
        if series.get("knowledge", {}).get("status", "").startswith("已下线"):
            score -= 40
            reasons.append("已下线，不作为首推型号")
        comparison = compare_variant(competitor, series, variant)
        variant_options = [{"variant": option, "comparison": compare_variant(competitor, series, option)} for option in series["variants"]]
        matches.append({
            "score": round(score, 1),
            "confidence": confidence,
            "reasons": reasons,
            "series": {key: series[key] for key in ("id", "title", "category", "category_name", "image", "lead", "features", "knowledge", "solar_structure", "installation", "mount_style", "optical_type", "optical_source", "beam_angle", "beam_angles")},
            "variant": variant,
            "variant_options": variant_options,
            "comparison": comparison,
        })
    required_optical = competitor.get("optical_type", "")
    if required_optical:
        optical_matches = [match for match in matches if match["series"]["optical_type"] == required_optical or (match["series"]["optical_type"] == "optional" and required_optical in ("glass", "lens"))]
        if optical_matches:
            matches = optical_matches
    matches.sort(key=lambda item: (-item["score"], item["series"]["id"]))
    required_orientation = competitor.get("orientation", "")
    if required_orientation and competitor["category"] not in ("solar-street", "street-light"):
        focused = [match for match in matches if match["series"].get("knowledge", {}).get("orientation", "") in (required_orientation, "")]
        if focused:
            matches = focused
    candidates = matches if required_orientation else matches[:5]
    if include_appearance and candidates:
        def add_appearance(match):
            orientation = match["variant"].get("orientation") or match["series"].get("knowledge", {}).get("orientation", "")
            classify_orientation = match["series"]["category"] not in ("solar-street", "street-light")
            match["appearance"] = compare_appearance(competitor.get("image", ""), KCD_ROOT / match["series"]["image"], orientation, competitor.get("orientation", ""), classify_orientation)
            if orientation:
                match["appearance"]["kcd_orientation_source"] = "目录尺寸" if match["variant"].get("orientation") else "产品体系"
            if match["appearance"]["status"] == "ok":
                if competitor.get("orientation_source"):
                    match["appearance"]["orientation_source"] = competitor["orientation_source"]
                match["parameter_score"] = match["score"]
                match["score"] = round(match["score"] * 0.8 + match["appearance"]["score"] * 0.2, 1)
                match["reasons"].append(f"外观图像相似度：{match['appearance']['score']}/100")
                if match["appearance"]["orientation_match"] is True:
                    match["score"] = round(match["score"] + 4, 1)
                    match["reasons"].append(f"同版式：{match['appearance']['orientation_kcd']}")
                elif match["appearance"]["orientation_match"] is False:
                    match["score"] = round(match["score"] - 12, 1)
                    match["reasons"].append(f"版式不同：竞品{match['appearance']['orientation_competitor']} ↔ KCD{match['appearance']['orientation_kcd']}")
            match["score"] = round(max(0, min(100, match["score"])), 1)
            return match
        with ThreadPoolExecutor(max_workers=2) as executor:
            candidates = list(executor.map(add_appearance, candidates))
        candidates.sort(key=lambda item: (-item["score"], item["series"]["id"]))
        for match in candidates:
            finalise_confidence(competitor, match)
        same_orientation = [match for match in candidates if match["appearance"].get("orientation_match") is True]
        if same_orientation:
            candidates = same_orientation
        elif required_orientation:
            return []
    return candidates[:3]


def match_score(competitor, variant, series):
    score = 20
    reasons = [f"同品类：{CATEGORY_ZH[variant['category']]}"]
    confidence = "初步匹配"
    category = variant["category"]
    if category in SOLAR_CATEGORIES:
        competitor_structure = competitor.get("solar_structure", "")
        own_structure = series.get("solar_structure", "")
        if competitor_structure and own_structure:
            if competitor_structure == own_structure:
                score += 18
                reasons.append(f"太阳能结构一致：{STRUCTURE_ZH[own_structure]}")
            else:
                score -= 60
                reasons.append(f"太阳能结构不同：竞品{STRUCTURE_ZH[competitor_structure]} ↔ KCD{STRUCTURE_ZH[own_structure]}")
        else:
            reasons.append("一体式/分体式结构待确认")
    competitor_installation = set(competitor.get("installation", []))
    own_installation = set(series.get("installation", []))
    overlap = competitor_installation & own_installation
    if overlap:
        score += 12
        reasons.append("安装方式相近：" + "、".join(INSTALLATION_ZH[item] for item in sorted(overlap)))
    elif competitor_installation and own_installation:
        pole_related = {"pole", "adapter", "straight-arm"}
        if competitor_installation & pole_related and own_installation & pole_related:
            score += 5
            reasons.append("安装方式部分相近：均涉及灯杆/柄类安装")
        else:
            score -= 12
            reasons.append("安装方式不同：" + "、".join(INSTALLATION_ZH[item] for item in sorted(competitor_installation)) + " ↔ " + "、".join(INSTALLATION_ZH[item] for item in sorted(own_installation)))
    else:
        reasons.append("安装方式待确认")
    competitor_mount = competitor.get("mount_style", "")
    own_mount = series.get("knowledge", {}).get("mount_style", "")
    if competitor_mount:
        if own_mount == competitor_mount:
            score += 18
            reasons.append("安装结构相近：U型支架/转接结构")
        else:
            score -= 10
            reasons.append("安装结构不同：竞品为U型支架/转接结构")
    competitor_optical = competitor.get("optical_type", "")
    own_optical = series.get("optical_type", "")
    if competitor_optical and own_optical:
        if competitor_optical == own_optical:
            score += 18
            reasons.append(f"光学结构一致：{OPTICAL_ZH[own_optical]}")
        elif own_optical == "optional" and competitor_optical in ("glass", "lens"):
            score += 12
            reasons.append(f"光学结构可选匹配：竞品{OPTICAL_ZH[competitor_optical]}")
        else:
            score -= 18
            reasons.append(f"光学结构不同：竞品{OPTICAL_ZH[competitor_optical]} ↔ KCD{OPTICAL_ZH[own_optical]}")
    elif competitor_optical:
        score -= 5
        reasons.append("KCD 光学结构待确认")
    competitor_dimensions = competitor.get("dimensions", [])
    own_dimensions = variant.get("dimensions", [])
    if competitor_dimensions and own_dimensions:
        competitor_ratio = competitor_dimensions[0] / max(competitor_dimensions[1], 0.001)
        own_ratio = own_dimensions[0] / max(own_dimensions[1], 0.001)
        ratio_difference = abs(competitor_ratio - own_ratio) / max(competitor_ratio, own_ratio)
        if ratio_difference <= 0.15:
            score += 8
            reasons.append(f"灯珠面形态相近：{competitor.get('surface_form') or '长宽接近'}")
        else:
            score -= 3
            reasons.append("灯珠面长宽比例不同")
    competitor_beam = competitor.get("beam_angle")
    own_beam = series.get("beam_angle")
    if competitor_beam and own_beam:
        beam_difference = abs(competitor_beam - own_beam) / max(competitor_beam, own_beam)
        if beam_difference <= 0.12:
            score += 10
            reasons.append(f"光束角一致：{own_beam}°（聚光/泛光档位接近）")
        elif beam_difference <= 0.3:
            score += 3
            reasons.append(f"光束角接近：竞品{competitor_beam}° ↔ KCD{own_beam}°")
        else:
            score -= 8
            reasons.append(f"光束角差异明显：竞品{competitor_beam}° ↔ KCD{own_beam}°（聚光取向不同）")
    competitor_depth = competitor.get("depth_class", "")
    own_depth = variant.get("depth_class", "")
    if competitor_depth and own_depth:
        if competitor_depth == own_depth:
            score += 7
            reasons.append(f"壳体厚度档位一致：{own_depth}")
        else:
            score -= 4
            reasons.append(f"壳体厚度档位不同：竞品{competitor_depth} ↔ KCD{own_depth}")
    comp_watts = competitor["specs"]["power_w"]
    own_watts = variant["power_w"]
    if comp_watts and own_watts:
        pairs = [(a, b) for a in comp_watts for b in own_watts]
        comp, own = min(pairs, key=lambda pair: abs(pair[0] - pair[1]) / max(pair[0], 1))
        difference = abs(comp - own) / max(comp, 1)
        score += max(0, 58 * (1 - difference))
        reasons.append(f"功率相近：竞品 {comp:g}W ↔ KCD {own:g}W")
        confidence = "高度匹配" if difference <= 0.02 else "相近匹配"
    comp_specs = competitor["specs"]
    for key, own_key, label, unit in (("solar_panel_w", "solar_panel_w", "太阳能板", "W"), ("battery_wh", "battery_wh", "电池能量", "Wh")):
        comp_values = comp_specs[key]
        own_values = variant[own_key]
        if comp_values and own_values:
            pairs = [(a, b) for a in comp_values for b in own_values]
            comp, own = min(pairs, key=lambda pair: abs(pair[0] - pair[1]) / max(pair[0], 1))
            difference = abs(comp - own) / max(comp, 1)
            score += max(0, 10 * (1 - difference))
            reasons.append(f"{label}相近：{comp:g}{unit} ↔ {own:g}{unit}")
    comp_efficacy = comp_specs["efficacy_lm_w"]
    own_efficacy = variant["efficacy_lm_w"]
    if comp_efficacy and own_efficacy:
        pairs = [(a, b) for a in comp_efficacy for b in own_efficacy]
        comp, own = min(pairs, key=lambda pair: abs(pair[0] - pair[1]) / max(pair[0], 1))
        difference = abs(comp - own) / max(comp, 1)
        score += max(0, 18 * (1 - difference))
        reasons.append(f"光效档位相近：{comp:g}lm/W ↔ {own:g}lm/W")
        if confidence == "初步匹配" and difference <= 0.2:
            confidence = "相近匹配"
    comp_lumens = comp_specs["lumen_lm"]
    own_lumens = variant["ph_lm"] or variant["lumen_lm"] or variant["mh_lm"]
    if comp_lumens and own_lumens and not (comp_watts and own_watts):
        pairs = [(a, b) for a in comp_lumens for b in own_lumens]
        comp, own = min(pairs, key=lambda pair: abs(pair[0] - pair[1]) / max(pair[0], 1))
        difference = abs(comp - own) / max(comp, 1)
        score += max(0, 35 * (1 - difference))
        reasons.append(f"亮度相近：{comp:g}lm ↔ {own:g}lm")
        if confidence == "初步匹配" and difference <= 0.25:
            confidence = "相近匹配"
    if len(reasons) == 1:
        reasons.append("竞品页缺少可对应功率，建议人工确认具体档位")
    return score, reasons, confidence


def compare_variant(competitor, series, variant):
    specs = competitor["specs"]
    own_lumens = variant["ph_lm"] or variant["lumen_lm"] or variant["mh_lm"]
    competitor_benchmark = ""
    candidates = competitor.get("variants", [])
    selected = None
    if candidates and variant["power_w"]:
        own_power = variant["power_w"][0]
        powered = [item for item in candidates if item.get("power_w")]
        if powered:
            selected = min(powered, key=lambda item: abs(item["power_w"][0] - own_power) / max(own_power, 1))
            if abs(selected["power_w"][0] - own_power) / max(own_power, 1) > 0.02:
                selected = None
    if not selected and candidates and own_lumens:
        own_lumen = max(own_lumens)
        with_lumens = [item for item in candidates if item.get("lumen_lm")]
        if with_lumens:
            selected = min(with_lumens, key=lambda item: abs(max(item["lumen_lm"]) - own_lumen) / max(own_lumen, 1))
    if selected:
        specs = dict(specs)
        for key, value in selected.items():
            if key != "model" and value:
                specs[key] = value
        competitor_benchmark = selected["model"]
    if selected:
        selected_size_text = " ".join(selected.get("size", []))
        competitor_dimensions = size_dimensions(selected_size_text)
        competitor_thickness = size_thickness(selected_size_text)
    else:
        competitor_dimensions = competitor.get("dimensions", [])
        competitor_thickness = competitor.get("thickness_mm", 0)
    metrics = [
        metric_row("power", "功率", variant["power_w"], specs["power_w"], "W", higher_is_better=None),
        dimension_metric_row(variant.get("dimensions", []), competitor_dimensions),
        metric_row("thickness", "壳体厚度（非杯深实测）", [variant.get("thickness_mm", 0)] if variant.get("thickness_mm") else [], [competitor_thickness] if competitor_thickness else [], "mm", higher_is_better=None),
        metric_row("beam_angle", "光束角（聚光/泛光）", [series.get("beam_angle")] if series.get("beam_angle") else [], [competitor.get("beam_angle")] if competitor.get("beam_angle") else [], "°", higher_is_better=None),
        metric_row("lumens", "光通量 / 高亮档位", own_lumens, specs["lumen_lm"], "lm"),
        metric_row("efficacy", "光效", variant["efficacy_lm_w"], specs["efficacy_lm_w"], "lm/W"),
        metric_row("panel", "太阳能板功率", variant["solar_panel_w"], specs["solar_panel_w"], "W", higher_is_better=None),
        metric_row("battery_v", "电池电压", variant["battery_v"], specs["battery_v"], "V", higher_is_better=None),
        metric_row("battery_ah", "电池容量", variant["battery_ah"], specs["battery_ah"], "Ah", higher_is_better=None),
        metric_row("battery", "标称电池能量（V×Ah）", variant["battery_wh"], specs["battery_wh"], "Wh", higher_is_better=None),
        metric_row("pf", "功率因数", variant["power_factor"], specs["power_factor"], ""),
        metric_row("surge", "浪涌保护", variant["surge_kv"], specs["surge_kv"], "kV"),
    ]
    advantages = [item for item in metrics if item["verdict"] == "kcd"]
    competitor_advantages = [item for item in metrics if item["verdict"] == "competitor"]
    gaps = []
    for item in metrics:
        if item["own_values"] and not item["competitor_values"]:
            gaps.append(f"KCD 目录标明{item['label']}为 {item['own_display']}；竞品页未披露，需向对方确认，不能直接视为竞品不具备。")
    if not variant["ip"] and specs["ip"]:
        ip_note = f"竞品页标示 {', '.join(unique(specs['ip']))}；KCD 此结构化规格表未提取到 IP 等级，请按目录原页确认。"
    elif variant["ip"] and specs["ip"]:
        ip_note = f"防护等级：KCD {', '.join(unique(variant['ip']))}；竞品 {', '.join(unique(specs['ip']))}。等级不同不自动等同于整体质量优劣。"
    else:
        ip_note = "双方防护等级信息不足，暂不作强弱判定。"
    has_competitor_data = any(specs.get(key) for key in ("power_w", "lumen_lm", "efficacy_lm_w", "solar_panel_w", "battery_wh", "power_factor", "surge_kv"))
    if not has_competitor_data:
        summary = "竞品详情页未提供可量化参数，目前只能进行品类与外观匹配；需补充规格书后再判断双方参数优势。"
    elif advantages:
        summary = f"在当前网页可核实的同类参数中，{series['id']} {variant['model']} 有 {len(advantages)} 项 KCD 量化优势。"
    else:
        summary = "当前公开参数未形成可核实的 KCD 量化优势；请结合价格、认证、交期及竞品完整规格书进一步判断。"
    energy_note = "Wh 为标称电压×容量的计算值，不包含放电深度、系统效率、重量和成本；容量或太阳能板更大只代表配置不同。"
    if variant["battery_wh"] and specs["battery_wh"]:
        energy_note += f" 当前档位 KCD {variant['battery_wh'][0]:g}Wh（{variant['battery_v'][0]:g}V×{variant['battery_ah'][0]:g}Ah），竞品 {specs['battery_wh'][0]:g}Wh（{specs['battery_v'][0]:g}V×{specs['battery_ah'][0]:g}Ah）。"
    elif variant["battery_ah"] and not variant["battery_wh"]:
        energy_note += " KCD 此型号目录未提供电压，因此未计算 Wh。"
    structure_note = "灯体长宽仅用于灯珠面形态比较，不等同实际发光面积；第三维壳体厚度仅作结构参考，不等同反光杯深度或散热能力。光束角反映透镜/反光杯的聚光取向，是光学结构深度的间接指标，并非反光杯实测深度。"
    return {
        "summary": summary,
        "competitor_benchmark": competitor_benchmark,
        "energy_note": energy_note,
        "structure_note": structure_note,
        "metrics": metrics,
        "advantages": advantages,
        "competitor_advantages": competitor_advantages,
        "information_gaps": gaps,
        "ip_note": ip_note,
        "kcd_features": [feature["h"] for feature in series.get("features", [])],
        "caveat": "竞品数据仅来自所抓取网页；未披露不等于不具备。太阳能产品的标称功率口径可能不同，报价前应核对实际光通量、电池能量与测试条件。",
    }


def dimension_metric_row(own, competitor):
    verdict = "unknown"
    note = "双方尺寸不足，无法比较灯珠面形态"
    if own and competitor:
        own_ratio = own[0] / max(own[1], 0.001)
        competitor_ratio = competitor[0] / max(competitor[1], 0.001)
        difference = abs(own_ratio - competitor_ratio) / max(own_ratio, competitor_ratio)
        verdict = "same" if difference <= 0.15 else "different"
        note = f"长宽比例相差 {difference * 100:.1f}%，用于比较灯珠面形态，不代表实际发光面积"
    return {
        "key": "size",
        "label": "灯体长宽（形态参考）",
        "own_values": own,
        "competitor_values": competitor,
        "own_display": "×".join(f"{value:g}" for value in own) + "mm" if own else "未披露",
        "competitor_display": "×".join(f"{value:g}" for value in competitor) + "mm" if competitor else "未披露",
        "verdict": verdict,
        "note": note,
    }


def metric_row(key, label, own, competitor, unit, higher_is_better=True):
    own = unique(own)
    competitor = unique(competitor)
    verdict = "unknown"
    note = "双方数据不足，无法比较"
    if own and competitor:
        own_value = max(own)
        competitor_value = max(competitor)
        if math.isclose(own_value, competitor_value, rel_tol=0.005, abs_tol=0.001):
            verdict = "same"
            note = "标称值相同或接近"
        elif higher_is_better is None:
            verdict = "different"
            note = "功率是匹配条件，不代表数值越大或越小越有优势" if key == "power" else f"{label}属于配置差异，不能单独据此判断整体优劣"
        elif (own_value > competitor_value) == higher_is_better:
            verdict = "kcd"
            note = advantage_note(label, own_value, competitor_value, unit, True)
        else:
            verdict = "competitor"
            note = advantage_note(label, own_value, competitor_value, unit, False)
    elif own:
        note = "竞品页未披露，暂列待确认"
    elif competitor:
        note = "KCD 该规格行无对应数据"
    return {
        "key": key,
        "label": label,
        "own_values": own,
        "competitor_values": competitor,
        "own_display": display_values(own, unit),
        "competitor_display": display_values(competitor, unit),
        "verdict": verdict,
        "note": note,
    }


def advantage_note(label, own, competitor, unit, kcd_wins):
    leader = "KCD" if kcd_wins else "竞品"
    difference = abs(own - competitor)
    percent = difference / max(abs(competitor if kcd_wins else own), 1e-9) * 100
    return f"{leader}标称最高值更高：相差 {difference:g}{unit}（约 {percent:.1f}%）；仅比较网页标称值"


def display_values(values, unit):
    if not values:
        return "未披露"
    return " / ".join(f"{value:g}{unit}" for value in values)


def unique(values):
    result = []
    for value in values or []:
        if value not in result:
            result.append(value)
    return result


DEMO_HTML = """
<!doctype html><html><head><title>SF-100 Solar Flood Light | Demo Lighting</title>
<script type="application/ld+json">{"@context":"https://schema.org","@type":"Product","name":"SF-100 Solar Flood Light","sku":"SF-100","description":"100W split solar flood light with separate solar panel, 1200lm, 3.2V 8Ah LiFePO4 battery, 6V 10W solar panel, IP65","additionalProperty":[{"name":"Power","value":"100W"},{"name":"Luminous flux","value":"1200lm"}]}</script></head>
<body><h1>SF-100 Solar Flood Light</h1><table><tr><th>Power</th><td>100W</td></tr><tr><th>Lumen</th><td>1200lm</td></tr><tr><th>Battery</th><td>3.2V 8Ah</td></tr><tr><th>Solar Panel</th><td>6V 10W</td></tr><tr><th>Rating</th><td>IP65</td></tr></table></body></html>
"""


def demo_report(catalogue=None):
    report = analyze_html(DEMO_HTML, "https://example.com/products/sf-100", catalogue)
    report["mode"] = "demo"
    report["warnings"] = ["这是用于验证功能的虚构竞品示例，不代表任何真实厂家或真实产品。"]
    return report
