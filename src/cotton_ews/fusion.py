"""The fusion: the district risk and the field's own condition, ranked together.

    score(f, p, w) = w * r(d, p, w) + (1 - w) * Pct_d(R(f, w))

The two terms are on different scales - the district's probability is on [0, 1] and the
residual is in NDVI units - so the residual is transformed into its **within-district
percentile** before the two are added. Without that the sum is dimensionally
meaningless.

The residual is the field's **observed** minus its **expected** vegetation condition:
the field's NDVI in the composite window minus the district's median NDVI in the same
window. A field that looks worse than the district's typical field at the same time is
a *candidate* - the system does not detect pests from imagery, and every column says
``candidate_biotic_residual``.

**The window is chosen, not assumed.** The advisory's week is mapped to the last
10-day composite window that is *complete* before the advisory's own end date, so no
pixel after the observation is ever used. Where that window was never composited (the
corpus has a cloud hole) the most recent available window is used and its **age** is
published with the row.

The ranking is computed **within (district, pest, week)** and is never mixed across
pests. The combination is a **heuristic** and is labelled as one; the weight's
sensitivity is reported, because a ranking that is an artefact of the weight is not an
operational result.
"""

from __future__ import annotations

import csv
import json
from datetime import date
from pathlib import Path

import numpy as np

from .paths import CURATED, SEASON_START, ensure_dirs, utcnow

FIELD_SERIES = CURATED / "field_series.csv"
RISK_PANEL = CURATED / "district_risk.csv"
FIELD_RANKING = CURATED / "field_ranking.parquet"
FUSION_REPORT = CURATED / "fusion_report.json"

#: The fusion weight on the district risk.
FUSION_WEIGHT = 0.5

#: The weights the sensitivity is reported over.
WEIGHT_SWEEP = (0.3, 0.4, 0.5, 0.6, 0.7)

#: The composite window length, in days (the satellite stage's 10-day windows).
WINDOW_DAYS = 10

#: The ranking's columns, in the contract's order.
COLUMNS = ["field_id", "district_slug", "pest", "week_index", "issue_id",
           "satellite_window", "window_age_days", "district_risk",
           "candidate_biotic_residual", "residual_pct", "fusion_weight", "fused_score",
           "rank", "flagged", "advisory_record_id", "recommendation"]


def _read_csv(path: Path) -> list[dict]:
    if not path.exists():
        return []
    with open(path, newline="", encoding="utf-8") as fh:
        return list(csv.DictReader(fh))


def _percentile(values: np.ndarray) -> np.ndarray:
    """The percentile rank of each value (0 = the lowest)."""
    n = len(values)
    if n == 0:
        return values
    if n == 1:
        return np.zeros(1)
    order = np.argsort(values, kind="stable")
    ranks = np.empty(n, dtype="float64")
    ranks[order] = np.arange(n, dtype="float64")
    return ranks / (n - 1)


class FieldSeries:
    """The per-field NDVI series, as a matrix: the fields by the composite windows.

    The matrix is ``(n_fields, n_windows)`` with NaN for the windows a field was not
    observed in. The whole series is a few megabytes, so it is held whole; the
    delineation's own peak (2.78 GiB) is never approached.
    """

    def __init__(self) -> None:
        self.fields: list[str] = []
        self.index: dict[str, int] = {}
        self.district: list[str] = []
        self.windows: list[int] = []
        self.values = np.zeros((0, 0), dtype="float64")

    @classmethod
    def load(cls, path: Path = None) -> "FieldSeries":
        self = cls()
        rows = _read_csv(Path(path or FIELD_SERIES))
        if not rows:
            return self
        windows = sorted({int(r["window_index"]) for r in rows})
        windex = {w: i for i, w in enumerate(windows)}
        index: dict[str, int] = {}
        district: list[str] = []
        for r in rows:
            fid = r["field_id"]
            if fid not in index:
                index[fid] = len(index)
                district.append(fid.split("-")[0])
        values = np.full((len(index), len(windows)), np.nan, dtype="float64")
        for r in rows:
            i = index[r["field_id"]]
            j = windex[int(r["window_index"])]
            try:
                values[i, j] = float(r["ndvi_median"])
            except (TypeError, ValueError):
                continue
        fields: list[str] = [""] * len(index)
        for fid, i in index.items():
            fields[i] = fid
        self.fields = fields
        self.index = index
        self.district = district
        self.windows = windows
        self.values = values
        return self

    def district_rows(self, district: str) -> np.ndarray:
        """The rows of one district."""
        return np.array([i for i, d in enumerate(self.district) if d == district],
                        dtype="int64")


def window_before(target: date) -> int:
    """The last composite window that is complete before ``target``.

    The window ``k`` covers the season days ``10k .. 10k+9`` (0-based from the season
    start). A window is complete before the target when its **last** day is before it,
    so the window is ``(offset - 9) // 10``.
    """
    offset = (target - SEASON_START).days
    return max(0, (offset - (WINDOW_DAYS - 1)) // WINDOW_DAYS)


def window_end(index: int) -> date:
    """The last day of a composite window."""
    return SEASON_START.fromordinal(SEASON_START.toordinal() + index * WINDOW_DAYS
                                    + WINDOW_DAYS - 1)


def _target_dates() -> dict[str, date]:
    """The **week start** of every advisory, from the manifest.

    The advisory is published at the start of the week it covers, so the imagery that
    was on the table when it was written is the imagery of the days **before** that
    week. The composite window must therefore end before the week starts: a window
    that runs into the advisory's own week would use days the advisory had not seen.
    """
    from .labels import advisory_week_ranges

    return {issue: start for issue, (start, _end) in advisory_week_ranges().items()}


def advisory_week_ranges() -> dict[str, tuple[date, date]]:
    """The start and the end of every advisory week, from the manifest."""
    from .labels import advisory_week_ranges as _ranges

    return _ranges()


def prepare(series: FieldSeries) -> dict:
    """The parts of the ranking that do not depend on the fusion weight.

    The district's median NDVI, the residual and its within-district percentile are
    computed **once**: the sensitivity sweep then re-ranks the same arrays instead of
    recomputing them.
    """
    # --- the district's median NDVI per window: the "expected" condition
    district_rows = {d: series.district_rows(d) for d in sorted(set(series.district))}
    medians: dict[tuple[str, int], float] = {}
    for d, rows in district_rows.items():
        if len(rows) == 0:
            continue
        block = series.values[rows]
        with np.errstate(invalid="ignore"):
            med = np.nanmedian(block, axis=0)
        for wi, w in enumerate(series.windows):
            if np.isfinite(med[wi]):
                medians[(d, w)] = float(med[wi])

    # --- the residual and its within-district percentile, per (district, window)
    residual: dict[tuple[str, int], np.ndarray] = {}
    percentiles: dict[tuple[str, int], np.ndarray] = {}
    field_rows: dict[tuple[str, int], np.ndarray] = {}
    for (d, w), base in medians.items():
        rows = district_rows[d]
        wi = series.windows.index(w)
        block = series.values[rows, wi]
        valid = np.isfinite(block)
        if not valid.any():
            continue
        keep = rows[valid]
        diffs = block[valid] - base
        residual[(d, w)] = diffs
        percentiles[(d, w)] = _percentile(diffs)
        field_rows[(d, w)] = keep

    # --- the window each advisory week is scored against
    ranges = advisory_week_ranges()
    used_windows: dict[str, int] = {}
    window_age: dict[str, int] = {}
    available = set(series.windows)
    for issue, (start, end) in sorted(ranges.items()):
        want = window_before(start)
        if want in available:
            chosen = want
        else:
            earlier = [w for w in available if w < want]
            if not earlier:
                continue
            chosen = max(earlier)
        used_windows[issue] = chosen
        # the age of the imagery at the advisory's own end date
        window_age[issue] = (end - window_end(chosen)).days

    return {
        "residual": residual,
        "percentiles": percentiles,
        "field_rows": field_rows,
        "used_windows": used_windows,
        "window_age": window_age,
    }


def compute(weight: float, series: FieldSeries, prepared: dict = None) -> dict:
    """The ranking, in memory: one entry per (district, pest, week).

    Each scope holds the field indices in rank order and the scores, so the
    sensitivity can compare the orderings without writing a file.
    """
    risk = _read_csv(RISK_PANEL)
    if series.values.size == 0:
        return {"ok": False, "reason": "the field series is missing"}
    if not risk:
        return {"ok": False, "reason": "the district risk panel is missing"}

    if prepared is None:
        prepared = prepare(series)
    residual = prepared["residual"]
    percentiles = prepared["percentiles"]
    field_rows = prepared["field_rows"]
    used_windows = prepared["used_windows"]
    window_age = prepared["window_age"]

    # --- the ranking
    scopes: dict[tuple, dict] = {}
    for row in risk:
        district = row.get("district_slug") or ""
        issue = row.get("issue_id") or ""
        try:
            week = int(row.get("week_index") or 0)
        except ValueError:
            continue
        w = used_windows.get(issue)
        if w is None:
            continue
        key = (district, w)
        pcts = percentiles.get(key)
        if pcts is None:
            continue
        res = residual.get(key)
        keep = field_rows.get(key)
        try:
            risk_value = float(row.get("risk"))
        except (TypeError, ValueError):
            continue
        scores = weight * risk_value + (1.0 - weight) * pcts
        order = np.argsort(-scores, kind="stable")
        scopes[(district, row.get("pest"), week)] = {
            "issue_id": issue,
            "window": w,
            "age": window_age.get(issue, 0),
            "risk": risk_value,
            "indices": keep[order],
            "scores": scores[order],
            "residual": res[order],
            "percentile": pcts[order],
            "advisory_record_id": row.get("advisory_record_id", ""),
        }

    return {
        "ok": True,
        "weight": weight,
        "scopes": scopes,
        "used_windows": used_windows,
        "window_age": window_age,
    }


def write_ranking(result: dict, series: FieldSeries, out_path: Path = None) -> int:
    """Write the ranking as Parquet (the contract's artefact) and return the rows."""
    import pyarrow as pa
    import pyarrow.parquet as pq

    scopes = result["scopes"]
    columns: dict[str, list] = {c: [] for c in COLUMNS}
    for key in sorted(scopes, key=lambda k: (k[0], k[1] or "", k[2])):
        district, pest, week = key
        s = scopes[key]
        n = len(s["indices"])
        ranks = np.arange(1, n + 1)
        columns["field_id"].extend(series.fields[i] for i in s["indices"])
        columns["district_slug"].extend([district] * n)
        columns["pest"].extend([pest] * n)
        columns["week_index"].extend([week] * n)
        columns["issue_id"].extend([s["issue_id"]] * n)
        columns["satellite_window"].extend([s["window"]] * n)
        columns["window_age_days"].extend([s["age"]] * n)
        columns["district_risk"].extend([round(s["risk"], 6)] * n)
        columns["candidate_biotic_residual"].extend(
            [round(float(v), 5) for v in s["residual"]])
        columns["residual_pct"].extend([round(float(v), 5) for v in s["percentile"]])
        columns["fusion_weight"].extend([result["weight"]] * n)
        columns["fused_score"].extend([round(float(v), 6) for v in s["scores"]])
        columns["rank"].extend(int(r) for r in ranks)
        columns["flagged"].extend(int(s["risk"] >= 0.5) for _ in range(n))
        columns["advisory_record_id"].extend([s["advisory_record_id"]] * n)
        columns["recommendation"].extend("visit" if r <= 10 else "" for r in ranks)

    table = pa.table({c: columns[c] for c in COLUMNS})
    out_path = Path(out_path or FIELD_RANKING)
    pq.write_table(table, out_path, compression="zstd")
    return table.num_rows


def build_ranking(weight: float = FUSION_WEIGHT, series: FieldSeries = None,
                  out_path: Path = None, report_path: Path = None) -> dict:
    """The fused ranking: per field, per pest, per week."""
    ensure_dirs()
    if series is None:
        series = FieldSeries.load()
    result = compute(weight, series)
    if not result.get("ok"):
        return result
    out_path = Path(out_path or FIELD_RANKING)
    rows = write_ranking(result, series, out_path)
    scopes = result["scopes"]
    summary = {
        "ok": True,
        "rows": rows,
        "weight": weight,
        "fields_ranked": len(series.fields),
        "districts": sorted({k[0] for k in scopes}),
        "pests": sorted({k[1] for k in scopes}),
        "weeks": sorted({k[2] for k in scopes}),
        "the advisory week -> the composite window": result["used_windows"],
        "the window's age in days": result["window_age"],
        "artefact": str(out_path),
        "generated_utc": utcnow(),
    }
    report = dict(summary)
    report["the weight sensitivity"] = weight_sensitivity(series)
    report["the method"] = (
        "score = w * the district's above-ETL probability + (1 - w) * the field's "
        "within-district percentile of the candidate biotic residual. The residual is "
        "the field's NDVI in the composite window minus the district's median NDVI in "
        "the same window. The combination is a HEURISTIC: it is a ranking rule, not a "
        "model, and it is labelled as one wherever it is published.")
    report["the label type"] = (
        "the district risk is the per-pest model's probability, and the model's labels "
        "are the advisory's own above-ETL statements - weak supervision, not "
        "crop-level ground truth")
    report["the residual the ranking consumes"] = (
        "the PLAIN anomaly (the field's NDVI minus the district's median), not M-6's "
        "water-removed residual. Two measured reasons: M-6's forest does not "
        "generalise out of bag (the water_model.json report carries the out-of-bag "
        "score - read it first), and the water residual covers only 13-65 % of the "
        "fields per composite window (the phase-2 bands have gaps), so a "
        "within-district percentile over it would be a percentile of a biased subset. "
        "The water residual is published beside the ranking - as a map layer and a "
        "table column - and the fusion switches to it only when M-6 is validated.")
    (Path(report_path or FUSION_REPORT)).write_text(json.dumps(report, indent=2))
    return summary


def weight_sensitivity(series: FieldSeries = None) -> dict:
    """How stable is the ranking across the fusion weight?

    For each weight: the Spearman correlation of the field ordering against the
    w = 0.5 ordering, and the overlap of the top decile. A ranking that is an
    artefact of the weight is not presented as an operational result.
    """
    from scipy.stats import spearmanr

    if series is None:
        series = FieldSeries.load()
    prepared = prepare(series)
    reference = compute(FUSION_WEIGHT, series, prepared)
    if not reference.get("ok"):
        return reference
    ref_scopes = reference["scopes"]

    out = {}
    for w in WEIGHT_SWEEP:
        current = compute(w, series, prepared)
        if not current.get("ok"):
            continue
        rhos, overlaps = [], []
        for scope, ref in ref_scopes.items():
            cur = current["scopes"].get(scope)
            if cur is None or len(cur["indices"]) != len(ref["indices"]):
                continue
            if len(ref["indices"]) < 3:
                continue
            # the position of every field in the reference ordering
            position = {int(i): pos for pos, i in enumerate(ref["indices"])}
            a = [position[int(i)] for i in cur["indices"]]
            rho = spearmanr(a, list(range(len(a)))).statistic
            if rho == rho:
                rhos.append(float(rho))
            n = max(1, len(a) // 10)
            top_a = set(int(i) for i in ref["indices"][:n])
            top_b = set(int(i) for i in cur["indices"][:n])
            overlaps.append(len(top_a & top_b) / n)
        out[str(w)] = {
            "weight": w,
            "spearman_rho_vs_w0.5": round(float(np.mean(rhos)), 4) if rhos else None,
            "top_decile_overlap_vs_w0.5": round(float(np.mean(overlaps)), 4) if overlaps else None,
        }
    return {
        "ok": True,
        "weights": out,
        "note": ("the ordering is compared within (district, pest, week); the reference "
                 "is the w = 0.5 ordering. The district risk is a **district** quantity, "
                 "so it is constant across a district's fields and the weight cannot "
                 "change the ordering within a district: the field order is the "
                 "residual percentile's. The weight would matter only for a "
                 "cross-district comparison, which the ranking deliberately never does."),
    }


if __name__ == "__main__":
    print(json.dumps(build_ranking(), indent=2))
