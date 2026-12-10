"""Extract optical type (lens/glass) and beam angle from the KCD catalogue PDF.

Output: data/optical_data.json, keyed by KCD series id.
The catalogue is treated as the authoritative source; values that the PDF does
not state explicitly are left empty rather than guessed.
"""
import json
import re
import sys
from pathlib import Path

import fitz

ROOT = Path(__file__).resolve().parent.parent
OUTPUT = Path(__file__).resolve().parent / "data" / "optical_data.json"

PDF_CANDIDATES = [
    ROOT / "KCD CATALOGUE-2026III.pdf",
    ROOT / "KCD CATALOGUE-2026III Copy.pdf",
    ROOT.parent / "KCD CATALOGUE-2026III.pdf",
    ROOT.parent / "KCD CATALOGUE-2026III Copy.pdf",
]


def resolve_pdf():
    if len(sys.argv) > 1:
        candidate = Path(sys.argv[1])
        if candidate.is_file():
            return candidate
        raise FileNotFoundError(candidate)
    for candidate in PDF_CANDIDATES:
        if candidate.is_file():
            return candidate
    raise FileNotFoundError("Catalogue PDF not found; pass its path as an argument.")


def id_pattern(series_id):
    # Allow an optional hyphen at letter/digit boundaries (TK13 vs TK-13).
    core = re.sub(
        r"(?<=[A-Za-z])(?=[0-9])|(?<=[0-9])(?=[A-Za-z])",
        "-?",
        re.escape(series_id),
    )
    return re.compile(r"(?<![A-Za-z0-9-])" + core + r"(?![A-Za-z0-9])")


def page_series(text, patterns):
    spans = []
    for series_id, pattern in patterns:
        for match in pattern.finditer(text):
            spans.append((match.start(), match.end(), series_id))
    spans.sort()
    used = []
    found = set()
    for start, end, series_id in spans:
        if any(start >= u_start and end <= u_end for u_start, u_end in used):
            continue  # contained in a longer match (sub-string duplicate)
        used.append((start, end))
        found.add(series_id)
    return found


def extract_angles(text):
    values = []
    # "Angle" followed by one or more degrees, possibly slash-separated.
    for match in re.finditer(r"Angle\s*\n?\s*((?:\d{2,3}\s*°\s*(?:/\s*)?)+)", text):
        values.extend(re.findall(r"(\d{2,3})\s*°", match.group(1)))
    # Slash list placed before the "Angle" label, e.g. 60°/90°/120°.
    for match in re.finditer(r"((?:\d{2,3}\s*°\s*/\s*)+\d{2,3}\s*°)", text):
        values.extend(re.findall(r"(\d{2,3})\s*°", match.group(1)))
    result = []
    for value in values:
        if value not in result:
            result.append(int(value))
    return result


def main():
    pdf_path = resolve_pdf()
    catalogue = json.loads(
        (Path(__file__).resolve().parent / "data" / "kcd_products.json").read_text(
            encoding="utf-8"
        )
    )
    series_ids = [product["id"] for product in catalogue["products"]]
    patterns = [
        (series_id, id_pattern(series_id))
        for series_id in sorted(series_ids, key=len, reverse=True)
    ]

    document = fitz.open(pdf_path)
    data = {}
    for page in document:
        text = page.get_text() or ""
        has_lens = re.search(r"\blens\b", text, re.IGNORECASE) is not None
        has_glass = re.search(r"\bglass\b", text, re.IGNORECASE) is not None
        angles = extract_angles(text)
        if not (angles or has_lens or has_glass):
            continue
        efficiency = re.search(
            r"luminous\s+efficiency\s+up\s+to\s+(\d+)\s*%", text, re.IGNORECASE
        )
        transmittance = re.search(
            r"Light\s+transmitance\s+up\s+to\s*(\d+)\s*%", text, re.IGNORECASE
        )
        for series_id in page_series(text, patterns):
            record = data.setdefault(
                series_id,
                {
                    "optical_type": "",
                    "beam_angle": None,
                    "beam_angles": [],
                    "efficiency": None,
                    "transmittance": None,
                    "source": "catalogue",
                },
            )
            if has_lens:
                record["optical_type"] = "lens"
            elif has_glass:
                record["optical_type"] = "glass"
            for angle in angles:
                if angle not in record["beam_angles"]:
                    record["beam_angles"].append(angle)
            if efficiency and record["efficiency"] is None:
                record["efficiency"] = int(efficiency.group(1))
            if transmittance and record["transmittance"] is None:
                record["transmittance"] = int(transmittance.group(1))

    missing = [series_id for series_id in series_ids if series_id not in data]
    if missing:
        raise RuntimeError(f"Series not found in PDF: {missing}")

    # Representative beam angle: smallest available = strongest focusing option.
    for record in data.values():
        if record["beam_angles"]:
            record["beam_angle"] = min(record["beam_angles"])

    payload = {
        "source": f"{pdf_path.name} (parsed optical data)",
        "note": "optical_type and beam_angle are catalogue values; empty optical_type means the catalogue does not state it.",
        "series": data,
    }
    OUTPUT.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

    lens = sum(1 for r in data.values() if r["optical_type"] == "lens")
    glass = sum(1 for r in data.values() if r["optical_type"] == "glass")
    unstated = sum(1 for r in data.values() if not r["optical_type"])
    print(f"Series: {len(data)} | lens: {lens} | glass: {glass} | unstated: {unstated}")
    print(f"Saved: {OUTPUT}")


if __name__ == "__main__":
    main()
