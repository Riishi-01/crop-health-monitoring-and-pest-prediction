"""STAGE 1e — the official area anchor.

The area reconciliation (the `G-AREA` gate) needs the **official** cultivated and cotton area
for the district. The source is the Telangana government's own district profile published by
IPASS (`ipass.telangana.gov.in`), which carries the land-utilisation table and the crop-wise
area and production.

The extraction is **record-and-flag**, never silent: if a number cannot be found, the field is
written as null with a `parse_status` note, and the reconciliation reports the gap as
*unavailable* rather than substituting a guess.
"""

from __future__ import annotations

import io
import re
from pathlib import Path

import requests

from ..budget import Budget
from ..paths import RAW, USER_AGENT, ensure_dirs, utcnow, write_json

#: The government district profiles, by district slug.
PROFILES = {
    "warangal": "https://ipass.telangana.gov.in/Industries/Library/DistrictNew/WARANGAL%20RURAL.pdf",
    "warangal_urban": "https://ipass.telangana.gov.in/Industries/Library/DistrictNew/WARANGAL%20URBAN.pdf",
}

#: The land-utilisation rows we need, and the crops we reconcile against.
LAND_ROWS = ["Geographical area", "Total cropped area", "Net cropped area",
             "Gross irrigated area", "Forest area"]
CROP_ROWS = ["Cotton", "Paddy", "Maize", "Groundnut", "Red Gram", "Bengal Gram",
             "Black Gram", "Chilli", "Turmeric", "Soybean"]


def _fetch_pdf(url: str, budget: Budget, timeout: int = 120) -> bytes | None:
    key = f"profile:{url}"
    try:
        resp = requests.get(url, headers={"User-Agent": USER_AGENT}, timeout=timeout)
        resp.raise_for_status()
        data = resp.content
    except Exception as exc:
        print(f"[area] could not fetch {url}: {type(exc).__name__}")
        return None
    budget.commit(len(data), "auxiliary", key)
    return data


def _text(data: bytes) -> str:
    try:
        from pypdf import PdfReader
    except ImportError:
        return ""
    reader = PdfReader(io.BytesIO(data))
    return "\n".join((page.extract_text() or "") for page in reader.pages)


def _number_after(text: str, label: str) -> float | None:
    """The first number that follows ``label`` in the text."""
    i = text.find(label)
    if i < 0:
        return None
    tail = text[i + len(label): i + len(label) + 120]
    m = re.search(r"([\d,]{3,})", tail)
    if not m:
        return None
    try:
        return float(m.group(1).replace(",", ""))
    except ValueError:
        return None


def parse_profile(text: str) -> dict:
    """Extract the land-utilisation and crop-wise areas from the profile text."""
    out: dict = {"land": {}, "crops": {}, "parse_notes": []}
    flat = re.sub(r"\s+", " ", text)

    for row in LAND_ROWS:
        v = _number_after(flat, row)
        out["land"][row] = v
        if v is None:
            out["parse_notes"].append(f"land row not found: {row}")

    for crop in CROP_ROWS:
        # the crop tables read "<name> <area> <production>"
        m = re.search(re.escape(crop) + r"\s+([\d,]{3,})\s+([\d,]{3,})", flat)
        if m:
            try:
                out["crops"][crop] = {
                    "area_ha": float(m.group(1).replace(",", "")),
                    "production": float(m.group(2).replace(",", "")),
                }
            except ValueError:
                out["parse_notes"].append(f"crop row unparsed: {crop}")
        else:
            out["parse_notes"].append(f"crop row not found: {crop}")
    return out


def fetch_anchors(budget: Budget, district: str = "warangal") -> dict:
    """Fetch and parse the official profile for a district."""
    ensure_dirs()
    results = {}
    for slug, url in PROFILES.items():
        if district not in slug:
            continue
        data = _fetch_pdf(url, budget)
        if data is None:
            results[slug] = {"url": url, "ok": False, "reason": "fetch failed"}
            continue
        (RAW / f"profile_{slug}.pdf").write_bytes(data)
        text = _text(data)
        (RAW / f"profile_{slug}.txt").write_text(text)
        parsed = parse_profile(text)
        parsed["url"] = url
        parsed["ok"] = True
        parsed["bytes"] = len(data)
        results[slug] = parsed

    payload = {
        "generated_utc": utcnow(),
        "district": district,
        "source": "Telangana government district profile, IPASS (ipass.telangana.gov.in)",
        "profiles": results,
    }
    write_json(RAW / "official_area.json", payload)
    return payload


def load_anchors() -> dict:
    from ..paths import read_json

    return read_json(RAW / "official_area.json", {}) or {}


if __name__ == "__main__":
    import json

    from ..budget import default_budget

    print(json.dumps(fetch_anchors(default_budget(".")), indent=2))
