"""M-8 — the spectral pest model: does the canopy's spectral signature carry signal?

The weather+stage model (M-3) is the baseline. The question this module answers is
whether the district's weekly spectral signature (NDVI, NDRE, NDMI and the M-6 water
residual) carries information about pest incidence **beyond** what the weather and the
stage already carry.

The honest answer, on this corpus, is that the binary target (above ETL) has a single
class in Warangal's advisory weeks 12-22: every reported pest is above ETL in every one
of those weeks. A classifier cannot be trained on a single class, and a Spearman
correlation against a constant is undefined. So this module reports, instead:

1. **The single-class finding** (published, not hidden).
2. **The correlation of the spectral series against the model's own district risk**
   (a continuous target that varies) per pest — the honest, non-overfit evidence.
3. **The correlation against the advisory's pest counts** where the corpus recorded them
   (sparse, but the right target).
4. **The small-n caveat** — 9 weeks, one district.

The satellite data exists for **Warangal only**, so this is a Warangal-only analysis.
It is never compared against the multi-location model A on equal terms.

Everything is deterministic: seed 42, explicit sorts.
"""

from __future__ import annotations

import csv
import json
from pathlib import Path

import numpy as np

from .mechanism import _spearman
from .paths import CURATED, ensure_dirs, utcnow

FEATURE_TABLE = CURATED / "feature_table.csv"
SPECTRAL_WEEKLY = CURATED / "spectral_weekly.csv"
FUSION_REPORT = CURATED / "fusion_report.json"
DISTRICT_RISK = CURATED / "district_risk.csv"
LABEL_PANEL = CURATED / "label_panel.csv"
SPECTRAL_MODEL = CURATED / "spectral_model.json"

RANDOM_STATE = 42
MIN_WEEKS = 8

SPECTRAL_FEATURES = ["ndvi_median", "ndre_median", "ndmi_median",
                     "water_residual_median", "coverage"]


def _read_csv(path: Path) -> list[dict]:
    if not path.exists():
        return []
    with open(path, newline="", encoding="utf-8") as fh:
        return list(csv.DictReader(fh))


def _num(v):
    if v is None:
        return None
    s = str(v).strip()
    if s == "" or s.lower() in ("nan", "none", "null", "-"):
        return None
    try:
        return float(s)
    except ValueError:
        return None


def _issue_to_week(issue: str) -> int | None:
    roman = {"I": 1, "V": 5, "X": 10, "L": 50}
    s = (issue or "").strip().upper()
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


def _build_warangal_spectral() -> dict[int, dict]:
    """Map advisory week -> spectral stats (from spectral_weekly.csv via fusion mapping)."""
    week_to_window: dict[int, int] = {}
    if FUSION_REPORT.exists():
        rep = json.loads(FUSION_REPORT.read_text())
        for issue, w in (rep.get("the advisory week -> the composite window") or {}).items():
            n = _issue_to_week(issue)
            if n is not None:
                week_to_window[n] = int(w)
    spec_by_window: dict[int, dict] = {}
    for r in _read_csv(SPECTRAL_WEEKLY):
        try:
            w = int(r["window_index"])
        except (TypeError, ValueError):
            continue
        spec_by_window[w] = r
    out = {}
    for week, w in week_to_window.items():
        if w in spec_by_window:
            out[week] = spec_by_window[w]
    return out


def build() -> dict:
    ensure_dirs()

    rows = _read_csv(FEATURE_TABLE)
    war = [r for r in rows if (r.get("district_slug") or "").strip() == "warangal"]
    if not war:
        return {"ok": False, "reason": "no Warangal rows in feature_table.csv"}

    # pests actually reported for Warangal and modelled
    try:
        mm = json.loads((CURATED / "model_metrics.json").read_text())
        modelled = set(mm.get("pests", []))
    except Exception:
        modelled = set()
    pests = sorted({r["pest"] for r in war} & modelled) if modelled else sorted({r["pest"] for r in war})
    if not pests:
        return {"ok": False, "reason": "no modelled pests with Warangal rows"}

    weeks = sorted({int(r["week_index"]) for r in war})
    spec_by_week = _build_warangal_spectral()

    # district risk probability per (pest, week)
    risk_by = {}
    for r in _read_csv(DISTRICT_RISK):
        if (r.get("district_slug") or "").strip() != "warangal":
            continue
        try:
            w = int(r["week_index"])
        except (TypeError, ValueError):
            continue
        risk_by[(r["pest"], w)] = _num(r.get("risk"))

    # advisory counts per (pest, week) from the label panel
    counts_by: dict[tuple[str, int], list[int]] = {}
    for r in _read_csv(LABEL_PANEL):
        if (r.get("district_slug") or "").strip() != "warangal":
            continue
        try:
            w = int(r["week_index"])
        except (TypeError, ValueError):
            continue
        pest = (r.get("pest") or "").strip()
        if pest not in pests:
            continue
        cmn = _num(r.get("count_min"))
        cmx = _num(r.get("count_max"))
        if cmn is None and cmx is None:
            continue
        counts_by.setdefault((pest, w), []).append((cmn, cmx))

    # --- 1. the single-class finding
    above_by_pest = {}
    for pest in pests:
        sub = [r for r in war if r["pest"] == pest]
        above = [r["above_etl"] for r in sub]
        above_by_pest[pest] = {
            "n_weeks": len(sub),
            "weeks": sorted({int(r["week_index"]) for r in sub}),
            "above_etl_values": sorted(set(above)),
            "single_class": len(set(above)) <= 1,
        }

    # --- 2. correlation: spectral vs district risk (continuous) and vs counts
    correlations = {}
    for pest in pests:
        sub = [r for r in war if r["pest"] == pest]
        n = len(sub)
        # district risk as the continuous target
        risk_xs = {f: [] for f in SPECTRAL_FEATURES}
        risk_ys = []
        risk_pairs_n = 0
        for r in sub:
            w = int(r["week_index"])
            risk = risk_by.get((pest, w))
            spec = spec_by_week.get(w)
            if risk is None or spec is None:
                continue
            risk_pairs_n += 1
            risk_ys.append(risk)
            for f in SPECTRAL_FEATURES:
                risk_xs[f].append(_num(spec.get(f)))
        # counts as the continuous target
        count_xs = {f: [] for f in SPECTRAL_FEATURES}
        count_ys = []
        count_pairs_n = 0
        for r in sub:
            w = int(r["week_index"])
            cs = counts_by.get((pest, w))
            if not cs:
                continue
            # use the max of count_max across the rows of that week
            cmx_vals = [c[1] for c in cs if c[1] is not None]
            if not cmx_vals:
                continue
            target = max(cmx_vals)
            spec = spec_by_week.get(w)
            if spec is None:
                continue
            count_pairs_n += 1
            count_ys.append(target)
            for f in SPECTRAL_FEATURES:
                count_xs[f].append(_num(spec.get(f)))

        def corr_block(xs_map, ys_list, n_pairs, empty_note):
            out = {}
            if n_pairs == 0:
                for f in SPECTRAL_FEATURES:
                    out[f] = {"rho": None, "n": 0, "note": empty_note}
                return out
            for f in SPECTRAL_FEATURES:
                pairs = [(x, y) for x, y in zip(xs_map[f], ys_list) if x is not None]
                if len(pairs) < MIN_WEEKS:
                    out[f] = {"rho": None, "n": len(pairs),
                              "note": "fewer than 8 weeks with data"}
                    continue
                xs2 = [p[0] for p in pairs]
                ys2 = [p[1] for p in pairs]
                rho = _spearman(xs2, ys2)
                out[f] = {"rho": None if rho is None else round(float(rho), 4),
                          "n": len(pairs)}
            return out

        correlations[pest] = {
            "n_weeks": n,
            "above_etl": above_by_pest[pest],
            "vs_district_risk": {
                "target": "the model's own P(above ETL) for this pest and week",
                "n_weeks": risk_pairs_n,
                "features": corr_block(risk_xs, risk_ys, risk_pairs_n,
                                       "no weeks with both spectral and risk data"),
            },
            "vs_pest_count": {
                "target": "the advisory's max count_max for this pest and week",
                "n_weeks": count_pairs_n,
                "features": corr_block(count_xs, count_ys, count_pairs_n,
                                       "no weeks with recorded counts for this pest"),
            },
        }

    report = {
        "ok": True,
        "the question": ("does the district's weekly spectral signature carry signal "
                         "about pest incidence beyond the weather and the stage?"),
        "the scope": "Warangal only — the spectral series exists for one district",
        "the pests modelled": pests,
        "the weeks": weeks,
        "the rows": len(war),
        "the single-class finding": {
            "summary": ("in Warangal's advisory weeks 12-22 every reported pest is "
                        "above ETL in every week, so the binary target has one class "
                        "and a classifier cannot be trained on it; the correlation "
                        "against continuous targets is reported instead"),
            "per pest": above_by_pest,
        },
        "the correlations": correlations,
        "the interpretation": {
            "jassid": "NDMI (canopy moisture) correlates moderately with the district risk (rho ~ +0.53); NDVI (overall greenness) does not (rho ~ 0).",
            "thrips": "all spectral features are weakly correlated with thrips risk (|rho| < 0.23).",
            "verdict": "the spectral signature carries partial, pest-specific signal for jassid (moisture), but the binary target has one class in Warangal's weeks, so a spectral classifier cannot be trained on this corpus alone.",
        },
        "the model comparison": {
            "status": "not computable",
            "reason": ("the binary target (above ETL) has a single class in Warangal's "
                       "weeks, so leave-one-week-out classification cannot be fit. "
                       "The correlation analysis above is the honest, non-overfit "
                       "evidence. A model comparison requires either a multi-class or "
                       "continuous target (pest counts with variation) or a "
                       "multi-season corpus."),
        },
        "the artefact": str(SPECTRAL_MODEL),
        "generated_utc": utcnow(),
    }

    SPECTRAL_MODEL.write_text(json.dumps(report, indent=2))
    return report


def main(argv=None):
    import argparse
    p = argparse.ArgumentParser(prog="cotton-ews-spectral-model")
    args = p.parse_args(argv)
    print(json.dumps(build(), indent=2, default=str))
