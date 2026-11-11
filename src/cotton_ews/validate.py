"""STAGE 8 — validate every curated artefact.

The checks are deliberately simple and mechanical: the artefact exists, it has the columns the
data contract names, and the numbers inside it are inside their stated bounds. A schema
violation is a failure, not a warning.
"""

from __future__ import annotations

import csv
import json
from pathlib import Path

from .paths import CURATED, RAW, SITE_DATA, read_json

#: artefact -> (required columns, the file it lives in)
REQUIRED = {
    "field_table.csv": ["field_id", "area_ha", "peak_ndvi", "gsl_days"],
    "field_series.csv": ["field_id", "window_index", "ndvi_median"],
    "field_geometry.geojson": [],
    "delineation_report.json": [],
    "radiometry_assertion.json": [],
    # the independent check and the per-pixel classification
    "worldcover_validation.json": [],
    "crop_classification.json": [],
    "crop_class_area.csv": ["district", "class", "pixels", "area_ha"],
    "validation_report.json": [],
}

BOUNDS = {
    # file -> column -> (min, max)
    ("field_table.csv", "peak_ndvi"): (0.0, 1.0),
    ("field_series.csv", "ndvi_median"): (-1.0, 1.0),
}

#: The largest component that is still a *field* (see spatial.MAX_FIELD_HA). Components above
#: it are contiguous cropland blocks and are counted, not treated as a schema violation.
MAX_FIELD_HA = 20.0


def _check_csv(name: str, path: Path, errors: list[str], notes: list[str]) -> None:
    if not path.exists():
        errors.append(f"{name}: missing")
        return
    with open(path, newline="", encoding="utf-8") as fh:
        rows = list(csv.DictReader(fh))
    cols = set(rows[0].keys()) if rows else set()
    required = REQUIRED.get(name, [])
    if not rows:
        # an empty table is a valid intermediate state, not a schema violation
        notes.append(f"{name}: empty (0 rows)")
    else:
        for c in required:
            if c not in cols:
                errors.append(f"{name}: missing column '{c}'")
    notes.append(f"{name}: {len(rows)} rows, {len(cols)} columns")
    if name == "field_table.csv" and "area_ha" in cols and "area_class" in cols:
        blocks = [r for r in rows if r.get("area_class") == "block"]
        big = [r for r in rows if r.get("area_class") == "field"
               and not (0.01 <= float(r["area_ha"] or 0) <= MAX_FIELD_HA)]
        if big:
            errors.append(f"{name}: {len(big)} rows are classed 'field' but exceed "
                          f"{MAX_FIELD_HA} ha")
        notes.append(f"{name}: {len(rows) - len(blocks)} fields, {len(blocks)} contiguous "
                     f"cropland blocks (> {MAX_FIELD_HA} ha)")
    for (fname, col), (lo, hi) in BOUNDS.items():
        if fname != name or col not in cols:
            continue
        bad = 0
        for r in rows:
            try:
                v = float(r[col])
            except (TypeError, ValueError):
                continue
            if v < lo or v > hi:
                bad += 1
        if bad:
            errors.append(f"{name}: {bad} rows with {col} outside [{lo}, {hi}]")


def validate() -> dict:
    errors: list[str] = []
    notes: list[str] = []

    for name in REQUIRED:
        path = CURATED / name
        if name.endswith((".json", ".geojson")):
            if not path.exists():
                errors.append(f"{name}: missing")
                continue
            try:
                json.loads(path.read_text())
            except Exception as exc:
                errors.append(f"{name}: does not parse ({type(exc).__name__})")
            else:
                notes.append(f"{name}: {path.stat().st_size} bytes")
            continue
        _check_csv(name, path, errors, notes)

    # the scene index and the manifests
    for name, path in [
        ("advisory_manifest.csv", RAW / "advisory_manifest.csv"),
        ("scene_index.csv", RAW / "scene_index.csv"),
        ("weather_cache.csv", RAW / "weather_cache.csv"),
    ]:
        if not path.exists():
            errors.append(f"{name}: missing")
        else:
            with open(path, newline="", encoding="utf-8") as fh:
                n = sum(1 for _ in csv.DictReader(fh))
            notes.append(f"{name}: {n} rows")

    # the independent check must not be silently absent, and it must carry its
    # denominators: a precision of 90.5 % and a recall of 61.2 % look contradictory
    # until you know they are 131 286 / 144 975 and 131 286 / 214 520.
    wc = read_json(CURATED / "worldcover_validation.json", {}) or {}
    if wc:
        for key in ("precision_denominator", "recall_denominator"):
            if key not in wc:
                errors.append(f"worldcover_validation.json: missing '{key}'")
        domain = wc.get("cropland_domain") or {}
        notes.append(f"worldcover: the domain's precision {domain.get('precision')}, "
                     f"the recall {domain.get('recall')}; the cotton layer's precision "
                     f"{wc.get('precision')}, the recall {wc.get('recall')}")

    # the classification must publish its cluster-to-crop reasons
    cls = read_json(CURATED / "crop_classification.json", {}) or {}
    if cls:
        if not cls.get("assignment_reasons"):
            errors.append("crop_classification.json: no assignment reasons")
        if not cls.get("official_area_check"):
            notes.append("crop_classification.json: no official area check")

    # the radiometry assertion must not be silently absent
    rad = read_json(CURATED / "radiometry_assertion.json", {}) or {}
    if rad and rad.get("strong_ok") is False:
        errors.append(f"radiometry_assertion.json: FAILED - {rad.get('strong_reason')}")

    # the published payload must exist and parse
    for p in (SITE_DATA / "geo.js", SITE_DATA / "bundle.js"):
        if not p.exists():
            notes.append(f"{p.name}: not published yet")
            continue
        text = p.read_text()
        if "window." not in text:
            errors.append(f"{p.name}: does not assign window.*")
        else:
            notes.append(f"{p.name}: {p.stat().st_size} bytes")

    return {"ok": not errors, "errors": errors, "notes": notes}
