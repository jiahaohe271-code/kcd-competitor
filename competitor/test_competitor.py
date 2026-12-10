import json
import tempfile
import threading
import unittest
from unittest.mock import patch
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.error import URLError
from urllib.request import ProxyHandler, Request, build_opener

DIRECT_OPENER = build_opener(ProxyHandler({}))


def urlopen(request, *args, **kwargs):
    return DIRECT_OPENER.open(request, *args, **kwargs)

from competitor import learning
from competitor.appearance import compare_features, image_features
from competitor.core import (
    DEMO_HTML,
    compare_variant,
    analyze_html,
    analyze_website,
    demo_report,
    dedupe_products,
    detect_category,
    detect_installations,
    detect_optical_type,
    detect_beam_angle,
    depth_class,
    finalise_confidence,
    load_catalogue,
    match_products,
    match_score,
    normalise_input_url,
    orientation_from_size,
    size_thickness,
    surface_form,
    parse_page,
)
from competitor.server import Handler

ROOT = Path(__file__).resolve().parent.parent
GRID_HTML = """<!doctype html><html><head><title>BF-100 Flood Light | Demo Lighting</title></head><body>
<nav><a href='/solar-street'>Solar Street Light</a></nav><h1>BF-100 Flood Light</h1>
<table><tr><th>Power</th><td>100W</td></tr><tr><th>Luminous efficacy</th><td>180lm/W</td></tr><tr><th>Power factor</th><td>0.95</td></tr></table></body></html>"""
ACCORDION_HTML = """<!doctype html><html><body>
<a href='/led-flood-light/'>LED Flood Light</a><a href='/led-track-light/'>LED Track Light</a>
<div class='elementor-accordion'>
<div class='elementor-accordion-item'><div class='elementor-tab-title'><a class='elementor-accordion-title'>LED Flood Light</a></div><div class='elementor-tab-content'><img src='/flood.png'><h5>DESCRIPTION:</h5><ul><li>Model : CBLFLR54 / CBLFL-FTM</li><li>Total Watt : 50W/100W/150W</li><li>Luminous Flux : 110lm/w / 140lm/w</li><li>Power Factor : >0.98</li></ul></div></div>
<div class='elementor-accordion-item'><div class='elementor-tab-title'><a class='elementor-accordion-title'>LED Tube Light</a></div><div class='elementor-tab-content'><img src='/tube.png'><h5>DESCRIPTION:</h5><ul><li>Model : CBLTL-RFT</li><li>Total Watt : 50W/100W</li><li>Luminous Flux : 120lm/w</li></ul></div></div>
<div class='elementor-accordion-item'><div class='elementor-tab-title'><a class='elementor-accordion-title'>LED Track Light</a></div><div class='elementor-tab-content'><img src='/track.png'><h5>DESCRIPTION:</h5><ul><li>Model : CBLTL-RFT</li><li>Total Watt : 50W/100W</li><li>Luminous Flux : 120lm/w</li></ul></div></div>
</div></body></html>"""
ZQ_DETAIL_HTML = """<!doctype html><html><head><title>ZQ-RYTJ_广东中千新能源科技有限公司</title></head><body>
<h1>中山市中千智享电器科技有限公司</h1><nav>太阳能泛光灯 太阳能路灯 便携式工作灯</nav><h2>产品系列</h2><h2>ZQ-RYTJ系列</h2><p>IP65</p>
<img src='img/logo.jpg'><img src='Upload/PicFiles/product.jpg'><h2>技术参数</h2>
<table><tr><th>Model NO</th><th>Lumen</th><th>Solar Panel</th><th>Battery</th></tr><tr><td>ZQ-RYTJ-025W</td><td>210lm</td><td>3W/5V</td><td>1.5AH 3.2V</td></tr><tr><td>ZQ-RYTJ-100W</td><td>1100lm</td><td>10W/5V</td><td>8AH 3.2V</td></tr></table></body></html>"""


class CatalogueTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.catalogue = load_catalogue()

    def test_catalogue_is_complete_and_images_exist(self):
        self.assertEqual(len(self.catalogue["categories"]), 7)
        self.assertEqual(len(self.catalogue["products"]), 94)
        self.assertEqual(sum(len(product["variants"]) for product in self.catalogue["products"]), 437)
        for product in self.catalogue["products"]:
            self.assertTrue((ROOT / product["image"]).is_file(), product["image"])
        by_id = {product["id"]: product for product in self.catalogue["products"]}
        self.assertEqual(by_id["BK06"]["knowledge"]["orientation"], "横版")
        self.assertEqual(by_id["IK06-EC"]["knowledge"]["orientation"], "竖版")
        self.assertIn("走量", by_id["TK-T1"]["knowledge"]["positioning"])
        self.assertTrue(by_id["HB-H02"]["knowledge"]["status"].startswith("已下线"))
        self.assertTrue(by_id["RC02"]["knowledge"]["meeting_notes"])
        self.assertIn("0-10V", self.catalogue["strategy"]["configuration_cautions"][0])
        self.assertIn("Type-C", by_id["TR-ES-H"]["knowledge"]["handwritten_notes"])
        self.assertIn("大面积发光面", by_id["IK03-EC"]["knowledge"]["handwritten_notes"])
        self.assertTrue(self.catalogue["strategy"]["category_notes"]["garden-light"])
        self.assertEqual(by_id["TR-R1"]["solar_structure"], "integrated")
        self.assertEqual(by_id["TR-K3"]["solar_structure"], "split")
        self.assertEqual(by_id["TK-T1"]["solar_structure"], "split")
        self.assertIn("adapter", by_id["RC02"]["installation"])
        self.assertEqual(by_id["TR-TS03"]["solar_structure"], "integrated")
        self.assertEqual(by_id["TR-TS03"]["knowledge"]["mount_style"], "yoke")
        self.assertEqual(by_id["EK05"]["optical_type"], "glass")
        self.assertEqual(by_id["BK06"]["optical_type"], "lens")
        self.assertEqual(by_id["GK-P"]["optical_type"], "hybrid")
        self.assertEqual(by_id["TR-K1"]["optical_type"], "lens")  # 目录PDF明确为PC透镜
        self.assertEqual(by_id["TR-K1"]["optical_source"], "目录PDF")
        self.assertEqual(by_id["TK-T1"]["beam_angle"], 120)
        self.assertEqual(by_id["TK-C3"]["beam_angle"], 90)
        self.assertEqual(by_id["TK-C3"]["optical_source"], "目录PDF")
        self.assertEqual(detect_optical_type("玻璃+透镜"), "hybrid")
        self.assertEqual(detect_optical_type("玻璃/透镜"), "optional")
        self.assertEqual(orientation_from_size("104*131*21"), "竖版")
        self.assertEqual(orientation_from_size("267*217*24"), "横版")
        self.assertEqual(by_id["IK06-EC"]["variants"][0]["orientation"], "竖版")
        self.assertEqual(by_id["TK09-H"]["variants"][0]["orientation"], "竖版")
        self.assertEqual(by_id["TK-C3"]["variants"][0]["orientation"], "横版")
        self.assertEqual(size_thickness("104*131*21"), 21)
        self.assertEqual(depth_class("104*131*21"), "浅壳")
        self.assertEqual(by_id["TK09-H"]["variants"][0]["depth_class"], "中厚壳")
        self.assertEqual(surface_form("179*151*44"), "近方发光面")

    def test_category_detection_prioritises_solar_and_product_type(self):
        self.assertEqual(detect_category("100W Solar Flood Light"), "solar-flood")
        self.assertEqual(detect_category("All-in-one Solar Street Light"), "solar-street")
        self.assertEqual(detect_category("UFO High Bay Light"), "high-bay")
        self.assertEqual(detect_category("LED Flood Light"), "flood-light")
        self.assertEqual(detect_category("便携式工作灯"), "work-light")
        self.assertEqual(detect_category("ZQ-DD系列"), "")
        self.assertEqual(detect_category("ZQ-RY-GZD系列"), "")
        self.assertNotIn("portable", detect_installations("便携式工作灯 支架", "solar-flood"))
        self.assertIn("bracket", detect_installations("便携式工作灯 支架", "solar-flood"))

    def test_product_title_overrides_navigation_category(self):
        _, products = parse_page(GRID_HTML, "https://example.com/products/bf-100")
        self.assertEqual(len(products), 1)
        self.assertEqual(products[0]["category"], "flood-light")
        self.assertEqual(products[0]["specs"]["power_w"], [100.0])
        self.assertEqual(products[0]["specs"]["efficacy_lm_w"], [180.0])

    def test_demo_separates_light_power_battery_and_panel(self):
        _, products = parse_page(DEMO_HTML, "https://example.com/products/sf-100")
        specs = products[0]["specs"]
        self.assertEqual(specs["power_w"], [100.0])
        self.assertEqual(specs["solar_panel_w"], [10.0])
        self.assertEqual(specs["battery_v"], [3.2])
        self.assertEqual(specs["battery_ah"], [8.0])
        self.assertEqual(specs["battery_wh"], [25.6])

    def test_demo_matches_same_power_and_quantifies_advantage(self):
        report = demo_report(self.catalogue)
        self.assertEqual(report["mode"], "demo")
        self.assertEqual(len(report["products"]), 1)
        matches = report["products"][0]["matches"]
        self.assertEqual(len(matches), 3)
        self.assertIn(100.0, matches[0]["variant"]["power_w"])
        advantages = matches[0]["comparison"]["advantages"]
        self.assertTrue(any(item["key"] == "lumens" and item["verdict"] == "kcd" for item in advantages))
        self.assertTrue(any("相差 400lm" in item["note"] for item in advantages))

    def test_missing_competitor_value_is_not_an_advantage(self):
        report = demo_report(self.catalogue)
        comparison = report["products"][0]["matches"][0]["comparison"]
        efficacy = next(item for item in comparison["metrics"] if item["key"] == "efficacy")
        self.assertEqual(efficacy["competitor_display"], "未披露")
        self.assertNotEqual(efficacy["verdict"], "kcd")

    def test_competitor_advantage_is_reported_honestly(self):
        report = analyze_html(GRID_HTML, "https://example.com/products/bf-100", self.catalogue)
        matches = report["products"][0]["matches"]
        self.assertTrue(matches)
        self.assertTrue(any(match["comparison"]["competitor_advantages"] for match in matches))

    def test_elementor_accordion_keeps_only_catalogue_category(self):
        _, products = parse_page(ACCORDION_HTML, "https://example.com/")
        self.assertEqual(len(products), 1)
        flood = products[0]
        self.assertEqual(flood["category"], "flood-light")
        self.assertEqual(flood["model"], "CBLFLR54 / CBLFL-FTM")
        self.assertEqual(flood["specs"]["power_w"], [50.0, 100.0, 150.0])
        self.assertEqual(flood["specs"]["efficacy_lm_w"], [110.0, 140.0])
        self.assertTrue(flood["image"].endswith("/flood.png"))
        report = analyze_html(ACCORDION_HTML, "https://example.com/", self.catalogue)
        self.assertEqual(len(report["products"]), 1)
        self.assertTrue(report["products"][0]["matches"])

    def test_chinese_detail_page_uses_series_table_and_product_image(self):
        _, products = parse_page(ZQ_DETAIL_HTML, "http://www.zqtyn.com/productshow-1-1.html", category_hint="solar-flood")
        self.assertEqual(len(products), 1)
        product = products[0]
        self.assertEqual(product["name"], "ZQ-RYTJ系列")
        self.assertEqual(product["model"], "ZQ-RYTJ")
        self.assertEqual(product["category"], "solar-flood")
        self.assertEqual(product["specs"]["power_w"], [25.0, 100.0])
        self.assertEqual(product["specs"]["lumen_lm"], [210.0, 1100.0])
        self.assertEqual(product["specs"]["solar_panel_w"], [3.0, 10.0])
        self.assertEqual(product["specs"]["battery_wh"], [4.800000000000001, 25.6])
        self.assertTrue(product["image"].endswith("Upload/PicFiles/product.jpg"))
        matches = match_products(product, self.catalogue["products"])
        comparison = matches[0]["comparison"]
        lumens = next(item for item in comparison["metrics"] if item["key"] == "lumens")
        self.assertEqual(comparison["competitor_benchmark"], "ZQ-RYTJ-100W")
        self.assertEqual(lumens["competitor_display"], "1100lm")
        self.assertEqual(lumens["verdict"], "kcd")

    def test_lumen_fallback_selects_matching_competitor_row(self):
        _, products = parse_page(ZQ_DETAIL_HTML, "http://www.zqtyn.com/productshow-1-1.html", category_hint="solar-flood")
        series = next(item for item in self.catalogue["products"] if item["id"] == "TR-TS03")
        comparison = compare_variant(products[0], series, series["variants"][2])
        self.assertEqual(comparison["competitor_benchmark"], "ZQ-RYTJ-100W")
        metrics = {item["key"]: item for item in comparison["metrics"]}
        self.assertEqual(metrics["lumens"]["competitor_display"], "1100lm")
        self.assertEqual(metrics["panel"]["competitor_display"], "10W")
        self.assertEqual(metrics["battery"]["competitor_display"], "25.6Wh")

    def test_appearance_same_image_is_100_percent(self):
        features = image_features((ROOT / "assets/products/TK-T1.png").read_bytes())
        result = compare_features(features, features)
        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["score"], 100)
        self.assertEqual(result["orientation_competitor"], "官网未注明")
        verified = compare_features(features, features, competitor_orientation="竖版")
        self.assertEqual(verified["orientation_competitor"], "竖版")
        self.assertEqual(verified["orientation_source"], "人工核验")
        street = compare_features(features, features, classify_orientation=False)
        self.assertIsNone(street["orientation_match"])
        self.assertEqual(street["orientation_kcd"], "不按横竖版分类")

    def test_duplicate_model_urls_are_merged(self):
        products = [
            {"name": "BK06 Flood Light", "model": "BK06", "category": "flood-light", "source_url": "https://example.com/products/1"},
            {"name": "BK06 Flood Light", "model": "BK06", "category": "flood-light", "source_url": "https://example.com/products/2"},
        ]
        merged = dedupe_products(products)
        self.assertEqual(len(merged), 1)
        self.assertEqual(merged[0]["alternate_sources"], ["https://example.com/products/2"])

    def test_image_only_detail_uses_listing_name_without_inventing_specs(self):
        html = "<html><body><img src='/images/logo.png'><img src='/uploads/File/CpImage/flood.png'></body></html>"
        _, products = parse_page(html, "https://example.com/product/detail?id=10", category_hint="flood-light", fallback_name="投光灯", allow_sparse=True)
        self.assertEqual(len(products), 1)
        self.assertEqual(products[0]["name"], "投光灯")
        self.assertEqual(products[0]["category"], "flood-light")
        self.assertTrue(products[0]["image"].endswith("flood.png"))
        self.assertEqual(products[0]["specs"]["power_w"], [])
        self.assertIn("仅提供产品图片", products[0]["data_warnings"][0])
        comparison = match_products(products[0], self.catalogue["products"])[0]["comparison"]
        self.assertIn("未提供可量化参数", comparison["summary"])
        _, ignored = parse_page(html, "https://example.com/honor/2", fallback_name="企业资质", allow_sparse=False)
        self.assertEqual(ignored, [])

    def test_orientation_from_product_system_prioritises_same_style(self):
        _, products = parse_page(GRID_HTML, "https://example.com/products/bf-100")
        def fake_appearance(url, path, orientation="", competitor_orientation="", classify_orientation=True):
            own = orientation or "横版"
            return {"status": "ok", "score": 60, "orientation_competitor": "竖版", "orientation_kcd": own, "orientation_match": own == "竖版", "summary": "版式测试"}
        with patch("competitor.core.compare_appearance", side_effect=fake_appearance):
            matches = match_products(products[0], self.catalogue["products"], include_appearance=True)
        products[0]["orientation"] = "竖版"
        with patch("competitor.core.compare_appearance", side_effect=fake_appearance):
            matches = match_products(products[0], self.catalogue["products"], include_appearance=True)
        self.assertTrue(matches[0]["appearance"]["orientation_match"])
        self.assertEqual(matches[0]["appearance"]["orientation_kcd"], "竖版")
        self.assertTrue(any("同版式" in reason for reason in matches[0]["reasons"]))

    def test_mismatched_orientation_is_not_recommended(self):
        _, products = parse_page(GRID_HTML, "https://example.com/products/bf-100")
        products[0]["orientation"] = "竖版"
        def fake_appearance(url, path, orientation="", competitor_orientation="", classify_orientation=True):
            return {"status": "ok", "score": 60, "orientation_competitor": "竖版", "orientation_kcd": "横版", "orientation_match": False, "summary": "跨版式"}
        with patch("competitor.core.compare_appearance", side_effect=fake_appearance):
            matches = match_products(products[0], self.catalogue["products"], include_appearance=True)
        self.assertEqual(matches, [])

    def test_official_orientation_text_is_used(self):
        _, products = parse_page("<h1>IK06 竖版投光灯 100W</h1>", "https://example.com/products/vertical")
        self.assertEqual(products[0]["orientation"], "竖版")
        self.assertEqual(products[0]["orientation_source"], "官网文字")

    def test_solar_structure_changes_match_priority(self):
        _, integrated_page = parse_page("<h1>TR-X100 All-in-one Solar Street Light 100W</h1><p>Pole mount</p>", "https://example.com/products/integrated")
        by_id = {product["id"]: product for product in self.catalogue["products"]}
        r1_score = match_score(integrated_page[0], by_id["TR-R1"]["variants"][0], by_id["TR-R1"])[0]
        k3_score = match_score(integrated_page[0], by_id["TR-K3"]["variants"][0], by_id["TR-K3"])[0]
        self.assertGreater(r1_score, k3_score)
        _, split_page = parse_page("<h1>TR-X100 Split Solar Street Light 100W</h1><p>Separate solar panel, Pole mount</p>", "https://example.com/products/split")
        r1_split_score = match_score(split_page[0], by_id["TR-R1"]["variants"][0], by_id["TR-R1"])[0]
        k3_split_score = match_score(split_page[0], by_id["TR-K3"]["variants"][0], by_id["TR-K3"])[0]
        self.assertGreater(k3_split_score, r1_split_score)
        self.assertTrue(any("安装方式相近" in reason for reason in match_score(split_page[0], by_id["TR-K3"]["variants"][0], by_id["TR-K3"])[1]))
        integrated_page[0]["mount_style"] = "yoke"
        integrated_page[0]["installation"] = ["pole", "adapter"]
        ts03_score = match_score(integrated_page[0], by_id["TR-TS03"]["variants"][2], by_id["TR-TS03"])[0]
        tr_es_score = match_score(integrated_page[0], by_id["TR-ES"]["variants"][0], by_id["TR-ES"])[0]
        self.assertGreater(ts03_score, tr_es_score)
        strict_integrated = match_products(integrated_page[0], self.catalogue["products"])
        self.assertTrue(all(match["series"]["solar_structure"] == "integrated" for match in strict_integrated))
        strict_split = match_products(split_page[0], self.catalogue["products"])
        self.assertTrue(all(match["series"]["solar_structure"] == "split" for match in strict_split))

    def test_optical_type_prefers_lens_over_glass(self):
        _, products = parse_page(GRID_HTML, "https://example.com/products/bf-100")
        products[0]["optical_type"] = "lens"
        by_id = {product["id"]: product for product in self.catalogue["products"]}
        lens_score = match_score(products[0], by_id["BK06"]["variants"][0], by_id["BK06"])[0]
        glass_score = match_score(products[0], by_id["EK05"]["variants"][0], by_id["EK05"])[0]
        self.assertGreater(lens_score, glass_score)

    def test_detect_beam_angle_reads_common_formats(self):
        self.assertEqual(detect_beam_angle("Beam Angle: 120°"), 120)
        self.assertEqual(detect_beam_angle("beam angle 90 degree"), 90)
        self.assertEqual(detect_beam_angle("发光角度：60°"), 60)
        self.assertIsNone(detect_beam_angle("no angle here"))
        self.assertIsNone(detect_beam_angle("Beam Angle: 999°"))

    def test_competitor_beam_angle_is_extracted(self):
        html = GRID_HTML.replace("</body>", "<p>Beam Angle: 90°</p></body>")
        _, products = parse_page(html, "https://example.com/products/bf-100")
        self.assertEqual(products[0]["beam_angle"], 90)

    def test_compare_variant_includes_beam_angle_metric(self):
        by_id = {product["id"]: product for product in self.catalogue["products"]}
        series = by_id["TK-C3"]
        empty_specs = {
            key: [] for key in (
                "power_w", "lumen_lm", "efficacy_lm_w", "solar_panel_w",
                "battery_v", "battery_ah", "battery_wh", "power_factor",
                "surge_kv", "ip",
            )
        }
        competitor = {"specs": empty_specs, "variants": []}
        comparison = compare_variant(competitor, series, series["variants"][0])
        metric = next(item for item in comparison["metrics"] if item["key"] == "beam_angle")
        self.assertEqual(metric["own_display"], "90°")
        self.assertIn("光束角", comparison["structure_note"])

    def test_dimension_orientation_finds_vertical_solar_flood_candidates(self):
        _, products = parse_page(DEMO_HTML, "https://example.com/products/sf-100")
        products[0]["orientation"] = "竖版"
        def fake_appearance(url, path, orientation="", competitor_orientation="", classify_orientation=True):
            own = orientation or "横版"
            return {"status": "ok", "score": 60, "orientation_competitor": "竖版", "orientation_kcd": own, "orientation_match": own == "竖版", "summary": "尺寸测试"}
        with patch("competitor.core.compare_appearance", side_effect=fake_appearance):
            matches = match_products(products[0], self.catalogue["products"], include_appearance=True)
        self.assertTrue(matches)
        self.assertTrue(all(match["appearance"]["orientation_kcd"] == "竖版" for match in matches))
        self.assertTrue(all(0 <= match["score"] <= 100 for match in matches))
        self.assertTrue(any(match["series"]["id"] in ("TK09-H", "TK01-H") for match in matches))

    def test_series_correction_inherits_to_mark_ii_variant(self):
        with tempfile.TemporaryDirectory() as directory:
            feedback = learning.Path(directory) / "feedback.jsonl"
            feedback.write_text('{"name":"ZQ-RYTJ系列","source_url":"http://www.zqtyn.com/productshow-1-1.html","category":"solar-flood","orientation":"竖版"}\n', encoding="utf-8")
            with patch.object(learning, "FEEDBACK_FILE", feedback):
                correction = learning.correction_for({"name":"ZQ-RYTJ(II)系列","model":"ZQ-RYTJ","source_url":"http://www.zqtyn.com/productshow-2-1.html"})
                self.assertEqual(correction["orientation"], "竖版")

    def test_unknown_solar_structure_blocks_recommendations(self):
        _, products = parse_page("<h1>TR-X100 Solar Street Light 100W</h1>", "https://example.com/products/unknown")
        self.assertEqual(match_products(products[0], self.catalogue["products"], strict_structure=True), [])

    def test_unknown_fields_cap_confidence_at_review(self):
        match = {"score": 95}
        finalise_confidence({"category":"solar-street", "solar_structure":"", "installation":[], "optical_type":"", "orientation":""}, match)
        self.assertEqual(match["confidence"], "待确认")
        self.assertTrue(match["requires_review"])
        optional = {"score": 80}
        finalise_confidence({"category":"solar-street", "solar_structure":"integrated", "installation":[], "optical_type":"", "orientation":""}, optional)
        self.assertFalse(optional["requires_review"])
        self.assertEqual(optional["confidence"], "高度匹配")

    def test_optical_type_is_not_read_from_other_products_navigation(self):
        _, products = parse_page("<nav>玻璃 透镜</nav>" + ZQ_DETAIL_HTML, "http://www.zqtyn.com/productshow-1-1.html", category_hint="solar-flood")
        self.assertEqual(products[0]["optical_type"], "")

    def test_variant_options_cover_the_whole_kcd_series(self):
        _, products = parse_page(DEMO_HTML, "https://example.com/products/sf-100")
        match = match_products(products[0], self.catalogue["products"])[0]
        self.assertGreater(len(match["variant_options"]), 1)
        self.assertNotEqual(match["variant_options"][0]["variant"]["model"], match["variant_options"][-1]["variant"]["model"])

    def test_surface_and_depth_similarity_affects_score(self):
        _, products = parse_page(GRID_HTML, "https://example.com/products/bf-100")
        products[0]["dimensions"] = [104, 131]
        products[0]["depth_class"] = "浅壳"
        products[0]["surface_form"] = "窄长发光面"
        products[0]["specs"]["power_w"] = [10]
        by_id = {product["id"]: product for product in self.catalogue["products"]}
        ik_score = match_score(products[0], by_id["IK06-EC"]["variants"][0], by_id["IK06-EC"])[0]
        bk_score = match_score(products[0], by_id["BK10"]["variants"][0], by_id["BK10"])[0]
        self.assertGreater(ik_score, bk_score)

    def test_active_navigation_sets_current_product_category(self):
        html = "<li class='al'><a href='Product-1-1.html'>太阳能泛光灯</a></li><li><a href='Product-2-1.html'>太阳能路灯</a></li><h1>ZQ-JLJX系列</h1><table><tr><th>Model NO</th><th>Lumen</th></tr><tr><td>ZQ-JLJX-100W</td><td>1100lm</td></tr></table>"
        _, products = parse_page(html, "http://www.zqtyn.com/productshow-12-1.html")
        self.assertEqual(products[0]["category"], "solar-flood")

    def test_empty_html_returns_actionable_warning(self):
        report = analyze_html("<html><body>About our company</body></html>", "https://example.com/about", self.catalogue)
        self.assertEqual(report["products"], [])
        self.assertTrue(report["warnings"])

    def test_url_normalisation(self):
        self.assertEqual(normalise_input_url("example.com/products"), "https://example.com/products")


class LearningTests(unittest.TestCase):
    def test_feedback_retrains_and_applies_exact_correction(self):
        with tempfile.TemporaryDirectory() as directory:
            feedback = learning.Path(directory) / "feedback.jsonl"
            model = learning.Path(directory) / "model.json"
            with patch.object(learning, "FEEDBACK_FILE", feedback), patch.object(learning, "MODEL_FILE", model):
                result = learning.save_feedback({"name": "Unknown Solar Lamp", "source_url": "https://example.com/p/1", "category": "solar-flood", "model": "X-100", "power_w": [100], "lumen_lm": [1200], "efficacy_lm_w": [130], "battery_v": [3.2], "battery_ah": [8]})
                self.assertEqual(result["feedback"], 1)
                self.assertTrue(model.is_file())
                correction = learning.correction_for({"name": "Unknown Solar Lamp", "source_url": "https://example.com/p/1"})
                self.assertEqual(correction["category"], "solar-flood")
                self.assertEqual(correction["power_w"], [100.0])
                self.assertEqual(correction["efficacy_lm_w"], [130.0])
                self.assertEqual(correction["battery_ah"], [8.0])
                self.assertIsNone(learning.correction_for({"name": "Other", "source_url": "https://example.com/p/1"}))

    def test_seed_model_has_all_categories_and_reports_honest_validation(self):
        stats = learning.retrain()
        validation = learning.leave_one_out_accuracy()
        self.assertEqual(stats["classes"], 8)
        self.assertEqual(validation["samples"], 40)
        self.assertIn("不代表所有网站", validation["note"])


class CompetitorFixtureHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path == "/sitemap.xml":
            raw = b"<?xml version='1.0' encoding='UTF-8'?><urlset><url><loc>http://127.0.0.1/page/15</loc></url></urlset>"
            self.send_response(200)
            self.send_header("Content-Type", "application/xml")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)
            return
        pages = {
            "/": "<html><body><h1>Products</h1><a href='/products/sf-100'>SF-100 Solar Flood Light 100W</a><a href='/products/bf-100'>BF-100 Flood Light 100W</a><a href='/contact'>Contact</a></body></html>",
            "/full": "<html><body><a href='/page/1'>Flood Light</a></body></html>",
            "/products/sf-100": DEMO_HTML,
            "/products/bf-100": GRID_HTML,
            "/accordion": ACCORDION_HTML,
        }
        for index in range(1, 16):
            following = f"<a href='/page/{index + 1}'>Next Flood Light</a>" if index < 15 else ""
            pages[f"/page/{index}"] = f"<html><body><h1>BF-{index} Flood Light</h1><p>Power: 100W</p>{following}</body></html>"
        if self.path not in pages:
            return self.send_error(404)
        raw = pages[self.path].encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def log_message(self, *args):
        pass


class CrawlTests(unittest.TestCase):
    def setUp(self):
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), CompetitorFixtureHandler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.url = f"http://127.0.0.1:{self.server.server_port}/"

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join()

    def test_real_http_crawl_discovers_and_compares_products(self):
        report = analyze_website(self.url, max_pages=3, allow_private=True)
        self.assertEqual(report["pages_fetched"], 3)
        self.assertEqual(len(report["products"]), 2)
        self.assertEqual({item["competitor"]["category"] for item in report["products"]}, {"solar-flood", "flood-light"})
        self.assertTrue(all(item["matches"] for item in report["products"]))

    def test_multiple_inline_products_skip_broken_category_links(self):
        report = analyze_website(self.url + "accordion", max_pages=8, allow_private=True)
        self.assertEqual(report["pages_fetched"], 2)
        self.assertEqual(len(report["products"]), 1)
        self.assertEqual(report["products"][0]["competitor"]["category"], "flood-light")
        self.assertTrue(any("跳过无法读取" in warning for warning in report["warnings"]))

    def test_full_site_crawls_beyond_quick_limits(self):
        report = analyze_website(self.url + "full", max_pages=30, full_site=True, allow_private=True)
        self.assertEqual(report["pages_fetched"], 16)
        self.assertEqual(len(report["products"]), 15)
        self.assertTrue(all(item["competitor"]["category"] == "flood-light" for item in report["products"]))

    def test_private_addresses_are_blocked_by_default(self):
        with self.assertRaisesRegex(RuntimeError, "无法读取"):
            analyze_website(self.url, allow_private=False)


class ApiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        cls.base = f"http://127.0.0.1:{cls.server.server_port}"

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join()

    def test_health_static_page_and_product_image(self):
        with urlopen(self.base + "/api/health") as response:
            health = json.load(response)
        self.assertEqual(health, {"ok": True, "series": 94, "variants": 437})
        with urlopen(self.base + "/competitor/") as response:
            page = response.read().decode("utf-8")
            self.assertIn("Content-Security-Policy", response.headers)
        self.assertIn("KCD 同行竞品对比器", page)
        with urlopen(self.base + "/assets/products/TK-T1.png") as response:
            self.assertEqual(response.headers.get_content_type(), "image/png")

    def test_demo_and_html_api_return_complete_report(self):
        with urlopen(self.base + "/api/demo") as response:
            demo = json.load(response)
        self.assertEqual(demo["mode"], "demo")
        self.assertTrue(demo["products"][0]["matches"])
        body = json.dumps({"html": GRID_HTML, "url": "https://example.com/products/bf-100"}).encode("utf-8")
        request = Request(self.base + "/api/analyze-html", data=body, headers={"Content-Type": "application/json"})
        with urlopen(request) as response:
            report = json.load(response)
        self.assertEqual(report["products"][0]["competitor"]["category"], "flood-light")

    def test_image_proxy_returns_validated_image_bytes(self):
        with patch("competitor.server.fetch_image", return_value=(b"fake-image", "image/png")) as mocked:
            with urlopen(self.base + "/api/image?url=https%3A%2F%2Fexample.com%2Fproduct.png") as response:
                self.assertEqual(response.headers.get_content_type(), "image/png")
                self.assertEqual(response.read(), b"fake-image")
            mocked.assert_called_once()

    def test_invalid_post_returns_chinese_error(self):
        request = Request(self.base + "/api/analyze", data=b'{"url":""}', headers={"Content-Type": "application/json"})
        with self.assertRaises(URLError) as caught:
            urlopen(request)
        self.assertEqual(caught.exception.code, 422)
        payload = json.loads(caught.exception.read().decode("utf-8"))
        caught.exception.close()
        self.assertIn("请输入", payload["error"])


if __name__ == "__main__":
    unittest.main()
