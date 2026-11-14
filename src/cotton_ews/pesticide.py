"""M-9 — the pesticide recommendation table with per-acre doses.

The CICR weekly advisory carries, in its location-specific advisory paragraphs, the
management recommendation for each pest: the product, its formulation and the
quantity per acre, with alternatives ("or ..."). This module extracts those
recommendations, with the span provenance the label audit demands, and writes
``pesticide_table.csv`` (AD-026).

It is **extraction, not modelling**: the dose is the advisory's own number, re-published
with its source. The dashboard joins (pest, week) → recommendation; it never invents one.

Deterministic, offline: it reads the PDFs on disk and writes one CSV.
"""

from __future__ import annotations

import csv
import re
from pathlib import Path

from pypdf import PdfReader

from .labels import advisory_week_ranges, page_text
from .paths import CURATED, RAW, ensure_dirs, utcnow

PESTICIDE_TABLE = CURATED / "pesticide_table.csv"
ADVISORY_MANIFEST = RAW / "advisory_manifest.csv"

_PEST_NORMALISE = {
    "jassid": "jassid", "jassids": "jassid", "leafhopper": "jassid",
    "whitefly": "whitefly", "whiteflies": "whitefly",
    "thrips": "thrips",
    "aphid": "aphid", "aphids": "aphid",
    "bollworm": "pink_bollworm", "bollworms": "pink_bollworm",
    "pbw": "pink_bollworm", "pink bollworm": "pink_bollworm",
    "american bollworm": "american_bollworm",
}

_DOSE_RE = re.compile(r"@\s*(\d+(?:\.\d+)?)\s*(ml|g|kg|litre|l)\b", re.I)
_PER_AREA_RE = re.compile(r"@\s*\d+(?:\.\d+)?\s*(?:ml|g|kg|litre|l)\s*(?:/|per\s*)?(?:acre|ha)\b", re.I)
_UNIT_NORMALISE = {"l": "litre", "ml": "ml", "g": "g", "kg": "kg", "litre": "litre"}

_PEST_WORDS_RE = re.compile(
    r"(jassid|jassids|leafhopper|whitefly|whiteflies|thrips|aphid|aphids|"
    r"bollworms?|pbw|pink bollworm|american bollworm)", re.I)

_LOCATION_RE = re.compile(r"At\s+([A-Za-z][A-Za-z .()\-]{1,40}?),\s", re.M)

_LEAD_JUNK = re.compile(
    r"^(?:to\s+control\s+\w+(?:\s+\w+){0,2}?\s+population above etl,?\s*|"
    r"if\s+the\s+\w+(?:\s+\w+){0,2}?\s+(?:adult\s+)?population is above etl\.?\s*|"
    r"in case of\s+\w+(?:\s+\w+){0,2}?\s+population\s+(?:recorded\s+)?above etl,?\s*(?:then,?)?\s*|"
    r"if\s+\w+(?:\s+\w+){0,2}?\s+and\s+\w+(?:\s+\w+){0,2}?\s+population recorded above etl,?\s*(?:then,?)?\s*|"
    r"manage the\s+\w+s?\s+with recommended doses of (?:insecticides?\s*)?|"
    r".*?spray\s+(?:the crop with\s+)?|"
    r".*?give\s+a\s+spray\s+of\s+)", re.I | re.S)

_TRAIL_JUNK = re.compile(
    r"\s+(?:using|with|if|install|remove|destroy|monitor|manage|apply|"
    r"field|and|or)\b.*$", re.I)


def _normalise_pest(name: str) -> str | None:
    n = (name or "").strip().lower()
    for k in sorted(_PEST_NORMALISE, key=len, reverse=True):
        if k in n:
            return _PEST_NORMALISE[k]
    return None


def _pests_near(flat: str, pos: int, window: int = 160) -> list[str]:
    lo = max(0, pos - window)
    hi = min(len(flat), pos + window)
    back = flat[lo:pos]
    back_hits = list(_PEST_WORDS_RE.finditer(back))
    if back_hits:
        slugs = {_normalise_pest(back_hits[-1].group(0))}
        m2 = re.search(r"(\w+(?:\s+\w+)?)\s+and\s+(\w+(?:\s+\w+)?)\s+population", back)
        if m2:
            for nm in m2.groups():
                s = _normalise_pest(nm)
                if s:
                    slugs.add(s)
        return [s for s in slugs if s]
    fwd = flat[pos:hi]
    fwd_hits = list(_PEST_WORDS_RE.finditer(fwd))
    if fwd_hits:
        slugs = {_normalise_pest(fwd_hits[0].group(0))}
        m2 = re.search(r"(\w+(?:\s+\w+)?)\s+and\s+(\w+(?:\s+\w+)?)\s+population", fwd)
        if m2:
            for nm in m2.groups():
                s = _normalise_pest(nm)
                if s:
                    slugs.add(s)
        return [s for s in slugs if s]
    return []


def _split_location_advisories(text: str) -> list[tuple[str, str]]:
    matches = list(_LOCATION_RE.finditer(text))
    out = []
    for i, m in enumerate(matches):
        loc = m.group(1).strip()
        start = m.start()
        end = matches[i + 1].start() if i + 1 < len(matches) else len(text)
        out.append((loc, text[start:end]))
    return out


def _clean_product(before: str) -> str:
    s = before
    s = _LEAD_JUNK.sub("", s, count=1)
    s = s.strip(" ,;.")
    s = re.sub(r"^(?:the crop with|of |with |at \w[\w ]*advised to [^@]*?|"
               r"surrounding area|thrips incidence|tsv incidence)\s*", "", s, flags=re.I)
    s = s.strip(" ,;.")
    s = _TRAIL_JUNK.sub("", s)
    s = s.strip(" ,;.")
    s = re.sub(r"\s*-\s*", "-", s)
    s = re.sub(r"\s+", " ", s)
    for a, b in (("Azoxystro bin", "Azoxystrobin"), ("L ambda", "Lambda"),
                 ("A zadirachtin", "Azadirachtin"), ("D ia fenthiuron", "Diafenthiuron")):
        s = s.replace(a, b)
    low = s.lower()
    single_junk = ("incidence", "weeding", "surrounding", "tsv", "area", "record",
                   "population", "moths", "intervals", "days", "trichoderma", "neem",
                   "cotton", "stalks", "soil", "shredder", "wettable", "powder",
                   "formulation", "foliar", "sprays", "rot", "carbendazim", "mancozeb",
                   "underneath", "leaves", "plant", "irrigation", "weeds", "infested",
                   "monitored", "managed", "fields", "mixing", "page")
    multi_junk = ("on time", "the crop", "whitefly while", "per ", "ha ", "water",
                  "acre", "litre", "of ", "from ", "in ", "with ", "at ", "by ",
                  "and ", "or ", "the ", "a ", "an ", "to ", "s ")
    if (len(s) < 3 or len(s) > 55 or ":" in s
            or any(re.search(r"\b" + re.escape(w) + r"\b", low) for w in single_junk)
            or any(w in low for w in multi_junk)
            or s.lower().startswith("of ") or s.lower().startswith("the crop")
            or s.lower().startswith("whitefly while")
            or s.lower() in ("of", "s", "the", "or", "and", "whitefly")):
        return ""
    return s
    return s
    return s
    return s


def extract_pesticides(pdf_path: Path, issue: str) -> list[dict]:
    reader = PdfReader(str(pdf_path))
    # build full text + page boundaries
    page_texts = [(i + 1, (pg.extract_text() or "")) for i, pg in enumerate(reader.pages)]
    full = ""
    boundaries = []
    pos = 0
    for pg_no, t in page_texts:
        boundaries.append((pos, pos + len(t), pg_no))
        full += t + "\n"
        pos = len(full)

    def page_for(p: int) -> int:
        for s, e, n in boundaries:
            if s <= p < e:
                return n
        return boundaries[-1][2] if boundaries else 1

    rows_out = []
    for loc, adv in _split_location_advisories(full):
        flat = re.sub(r"\s+", " ", adv)
        loc_start = full.find(adv[:30]) if adv else 0
        dose_matches = list(_DOSE_RE.finditer(flat))
        for idx, m in enumerate(dose_matches):
            pos_flat = m.start()
            dose = float(m.group(1))
            unit = _UNIT_NORMALISE.get(m.group(2).lower(), m.group(2).lower())
            prev_pos = dose_matches[idx - 1].end() if idx > 0 else 0
            candidates = [prev_pos]
            for sep in (" or ", " and ", " spray "):
                i = flat.rfind(sep, 0, pos_flat)
                if i >= 0:
                    candidates.append(i + len(sep))
            seg_start = max(candidates)
            before = flat[seg_start:pos_flat]
            product = _clean_product(before)
            if not product:
                continue
            slugs = _pests_near(flat, pos_flat)
            if not slugs:
                continue
            per_acre = 1 if _PER_AREA_RE.search(flat[max(0, pos_flat - 3):pos_flat + 40]) else 0
            span = flat[max(0, pos_flat - 60):min(len(flat), pos_flat + 60)]
            src_page = page_for(loc_start if loc_start >= 0 else 0)
            for slug in slugs:
                rows_out.append({
                    "issue_id": issue,
                    "location_raw": loc.strip(),
                    "pest": slug,
                    "product": product,
                    "dose_value": dose,
                    "dose_unit": unit,
                    "per_acre": per_acre,
                    "source_page": src_page,
                    "span": span,
                })
    return rows_out


def build() -> dict:
    ensure_dirs()

    if not ADVISORY_MANIFEST.exists():
        return {"ok": False, "reason": "advisory_manifest.csv is missing"}

    rows_out: list[dict] = []
    n_pdfs = 0
    for entry in _read_manifest():
        if (entry.get("language") or "").strip() != "en":
            continue
        if (entry.get("parse_status") or "").strip() not in ("parsed", "partial"):
            continue
        path = RAW.parent / (entry.get("local_path") or "")
        if not path.exists():
            continue
        issue = (entry.get("issue_no") or "").strip()
        n_pdfs += 1
        for r in extract_pesticides(path, issue):
            rows_out.append(r)

    # de-duplicate exact duplicates
    seen = set()
    unique = []
    for r in rows_out:
        key = (r["issue_id"], r["location_raw"], r["pest"], r["product"],
               r["dose_value"], r["dose_unit"])
        if key in seen:
            continue
        seen.add(key)
        unique.append(r)
    rows_out = unique

    fieldnames = ["issue_id", "location_raw", "pest", "product", "dose_value",
                  "dose_unit", "per_acre", "source_page", "span"]
    with open(PESTICIDE_TABLE, "w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=fieldnames)
        w.writeheader()
        for r in rows_out:
            w.writerow({k: r[k] for k in fieldnames})

    from collections import Counter
    by_pest = Counter(r["pest"] for r in rows_out)
    by_product = Counter(r["product"] for r in rows_out)
    n_per_acre = sum(1 for r in rows_out if r["per_acre"] == 1)
    return {
        "ok": True,
        "the advisories read": n_pdfs,
        "the recommendations extracted": len(rows_out),
        "per-acre rows": n_per_acre,
        "by pest": dict(by_pest),
        "the top products": dict(by_product.most_common(10)),
        "the artefact": str(PESTICIDE_TABLE),
        "generated_utc": utcnow(),
    }


def _read_manifest() -> list[dict]:
    if not ADVISORY_MANIFEST.exists():
        return []
    with open(ADVISORY_MANIFEST, newline="", encoding="utf-8") as fh:
        return list(csv.DictReader(fh))
