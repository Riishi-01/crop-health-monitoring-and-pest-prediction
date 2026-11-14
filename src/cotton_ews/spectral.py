"""M-7 — the district spectral weekly table.

The pest model (M-3) is a weather + stage model: the satellite never enters it. The
question the spectral model (M-8) asks is whether the **spectral signature of the
cotton canopy** carries signal about pest incidence beyond what the weather and the
stage already carry. Answering it needs one number per composite window, per district:
the district's median NDVI, NDRE and NDMI, and the coverage behind it.

This module aggregates ``field_features.csv`` (per field, per window) to the district
level, maps each composite window onto the advisory weeks that were scored against it
(the fusion's own mapping, so the two never disagree), and writes
``spectral_weekly.csv`` (AD-024).

Deterministic, offline, resumable: it reads the curated artefacts that already exist
and writes one CSV. Nothing here downloads anything.
"""

from __future__ import annotations

import csv
import json
from collections import defaultdict
from datetime import date, timedelta
from statistics import median

from .paths import CURATED, ensure_dirs, utcnow


FIELD_FEATURES = CURATED / "field_features.csv"
FUSION_REPORT = CURATED / "fusion_report.json"
SPECTRAL_WEEKLY = CURATED / "spectral_weekly.csv"


def _roman_to_int(s: str) -> int | None:
    roman = {"I": 1, "V": 5, "X": 10, "L": 50}
    s = (s or "").strip().upper()
    if not s or any(c not in roman for c in s):
        return None
    total, prev = 0, 0
    for c in reversed(s):
        v = roman[c]
        if v < prev:
            total -= v
        else:
            total += v
        prev = v
    return total


def _percentile(values: list[float], q: float) -> float | None:
    if not values:
        return None
    s = sorted(values)
    if len(s) == 1:
        return s[0]
    pos = (len(s) - 1) * q
    lo = int(pos)
    hi = min(lo + 1, len(s) - 1)
    frac = pos - lo
    return s[lo] * (1 - frac) + s[hi] * frac


def spectral_weekly(district: str = "warangal") -> dict:
    """Aggregate the per-field spectral features to the district level per window.

    Returns a small report (counts, windows, advisory weeks covered). The artefact
    is written to ``data/curated/spectral_weekly.csv``.
    """
    ensure_dirs()

    if not FIELD_FEATURES.exists():
        return {"ok": False, "reason": "field_features.csv is missing; run `make water`"}

    # --- the per-window, per-field values for this district
    per_window: dict[int, dict[str, list[float]]] = defaultdict(
        lambda: {"ndvi": [], "ndre": [], "ndmi": [], "res": []}
    )
    n_fields_per_window: dict[int, int] = defaultdict(int)
    for r in _read_csv(FIELD_FEATURES):
        fid = (r.get("field_id") or "").strip()
        if not fid.startswith(district + "-"):
            continue
        try:
            w = int(r["window_index"])
        except (TypeError, ValueError, KeyError):
            continue
        n_fields_per_window[w] += 1
        for src, dst in (("ndvi_median", "ndvi"), ("ndre", "ndre"),
                         ("ndmi22", "ndmi"), ("water_residual", "res")):
            v = _num(r.get(src))
            if v is not None:
                per_window[w][dst].append(v)

    # --- the fusion's mapping: advisory issue -> composite window
    mapping: dict[str, int] = {}
    if FUSION_REPORT.exists():
        rep = json.loads(FUSION_REPORT.read_text())
        mapping = rep.get("the advisory week -> the composite window", {}) or {}

    # invert: window -> list of advisory issues -> list of numeric weeks
    window_to_weeks: dict[int, list[int]] = defaultdict(list)
    for issue, w in mapping.items():
        n = _roman_to_int(issue)
        if n is not None:
            window_to_weeks[int(w)].append(n)

    # --- write the artefact
    rows_out = []
    for w in sorted(per_window):
        vals = per_window[w]
        ndvi = vals["ndvi"]
        ndre = vals["ndre"]
        ndmi = vals["ndmi"]
        res = vals["res"]
        n_fields = n_fields_per_window[w]
        coverage = (len(res) / n_fields) if n_fields else 0.0
        weeks = sorted(window_to_weeks.get(w, []))
        start = date(2026, 6, 1) + timedelta(days=w * 10)
        end = start + timedelta(days=9)
        rows_out.append({
            "window_index": w,
            "window_start": start.isoformat(),
            "window_end": end.isoformat(),
            "advisory_weeks": ",".join(str(x) for x in weeks) if weeks else "",
            "n_fields": n_fields,
            "n_with_ndvi": len(ndvi),
            "n_with_ndre": len(ndre),
            "n_with_ndmi": len(ndmi),
            "n_with_residual": len(res),
            "coverage": round(coverage, 4),
            "ndvi_median": _round(median(ndvi), 5) if ndvi else "",
            "ndvi_p25": _round(_percentile(ndvi, 0.25), 5) if ndvi else "",
            "ndvi_p75": _round(_percentile(ndvi, 0.75), 5) if ndvi else "",
            "ndre_median": _round(median(ndre), 5) if ndre else "",
            "ndmi_median": _round(median(ndmi), 5) if ndmi else "",
            "water_residual_median": _round(median(res), 5) if res else "",
        })

    with open(SPECTRAL_WEEKLY, "w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=list(rows_out[0].keys()) if rows_out
                                else ["window_index"])
        writer.writeheader()
        for r in rows_out:
            writer.writerow(r)

    return {
        "ok": True,
        "district": district,
        "the windows": len(rows_out),
        "the advisory weeks covered": sorted(
            {int(w) for r in rows_out for w in (r["advisory_weeks"].split(",")
                                                if r["advisory_weeks"] else [])}),
        "the artefact": str(SPECTRAL_WEEKLY),
        "generated_utc": utcnow(),
    }


def _read_csv(path: Path) -> list[dict]:
    if not path.exists():
        return []
    with open(path, newline="", encoding="utf-8") as fh:
        return list(csv.DictReader(fh))


def _num(v) -> float | None:
    if v is None:
        return None
    s = str(v).strip()
    if s == "" or s.lower() in ("nan", "none", "null"):
        return None
    try:
        return float(s)
    except ValueError:
        return None


def _round(v, n):
    return round(v, n) if v is not None else None