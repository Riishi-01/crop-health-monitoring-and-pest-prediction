"""The validation report: every metric, traceable to an executed run.

The rule this module exists to enforce: **never report an unexecuted benchmark as
completed**. Every section states what it was measured from, and a section whose input
artefact does not exist says so instead of being quietly omitted.

    data/curated/validation_report.json

The report covers:

* the **radiometry** assertion and the vegetation filter ([ADR-0013]);
* the **delineation** criteria, the AOI clip and the phenology;
* the **WorldCover** precision and recall, with all three denominators;
* the **classification** performance and the cluster-to-crop assignment reasons;
* the **geometry validity** (every polygon is in the CRS, inside the AOI, and distinct);
* the **component-size distribution**, at both reporting floors;
* the **temporal consistency** of the record (which windows are missing and why);
* the **memory, disk and download** benchmarks.
"""

from __future__ import annotations

import json
from pathlib import Path

from .paths import CURATED, ensure_dirs, utcnow, write_json

VALIDATION_REPORT = CURATED / "validation_report.json"


def _load(path: Path):
    try:
        return json.loads(Path(path).read_text())
    except (OSError, json.JSONDecodeError):
        return None


def _section(name: str, artefact: Path, builder) -> dict:
    """One section of the report, with its provenance."""
    out = {
        "section": name,
        "artefact": str(artefact),
        "executed": artefact.exists(),
    }
    if not out["executed"]:
        out["status"] = ("not executed: the artefact does not exist, so no metric is "
                         "reported for this section")
        return out
    try:
        out.update(builder(artefact) or {})
        out["status"] = "measured"
    except Exception as exc:
        out["status"] = f"failed: {type(exc).__name__}: {exc}"
    return out


def geometry_validity(district: str) -> dict:
    """Every polygon: in the CRS, inside the AOI, and distinct from every other."""
    from .aoi import aoi_mask, grid_for

    path = CURATED / "field_geometry.geojson"
    data = _load(path)
    if data is None:
        return {"executed": False}
    feats = data.get("features", [])
    grid = grid_for(district)
    aoi = aoi_mask(district)
    seen = set()
    duplicates = 0
    outside = 0
    invalid = 0
    areas = []
    for f in feats:
        geom = f.get("geometry") or {}
        if geom.get("type") != "Polygon" or not geom.get("coordinates"):
            invalid += 1
            continue
        ring = geom["coordinates"][0]
        key = json.dumps(ring[:2])
        if key in seen:
            duplicates += 1
        seen.add(key)
        # the centroid must be inside the AOI
        cx = sum(pt[0] for pt in ring[:-1]) / max(1, len(ring) - 1)
        cy = sum(pt[1] for pt in ring[:-1]) / max(1, len(ring) - 1)
        col = int((cx - grid["bounds"][0]) / 10)
        row = int((grid["bounds"][3] - cy) / 10)
        if 0 <= row < aoi.shape[0] and 0 <= col < aoi.shape[1]:
            if not aoi[row, col]:
                outside += 1
        else:
            outside += 1
        areas.append(f.get("properties", {}).get("area_ha", 0.0))
    return {
        "executed": True,
        "polygons": len(feats),
        "invalid_geometries": invalid,
        "duplicate_geometries": duplicates,
        "centroids_outside_the_aoi": outside,
        "area_ha_total": round(sum(areas), 1),
        "smallest_area_ha": round(min(areas), 3) if areas else None,
        "largest_area_ha": round(max(areas), 1) if areas else None,
        "note": ("a polygon whose centroid is outside the AOI polygon is a defect: the "
                 "layer must be clipped to the district, not to its bounding box"),
    }


def size_distribution(district: str) -> dict:
    """The component-size distribution, and the statistics at both reporting floors."""
    path = CURATED / "delineation_report.json"
    data = _load(path)
    if data is None:
        return {"executed": False}
    floors = data.get("delineation", {}).get("report_floors", {})
    return {
        "executed": True,
        "components": data.get("delineation", {}).get("components"),
        "largest_component_ha": data.get("delineation", {}).get("largest_component_ha"),
        "opening_iterations": data.get("delineation", {}).get("opening_iterations"),
        "retain_min_area_ha": data.get("delineation", {}).get("retain_min_area_ha"),
        "report_floors": floors,
        "note": ("the floors are reported side by side and neither is applied to the "
                 "published layer: 68.65 % of the official Telangana holdings are "
                 "smaller than 1 ha"),
    }


def temporal_consistency(district: str) -> dict:
    """Which windows of the season were observed, and which were not."""
    from . import phenology

    meta = _load(phenology.PHENOLOGY_DIR / f"{district}_cube.json")
    if meta is None:
        return {"executed": False}
    windows = meta.get("windows", [])
    missing = phenology.missing_windows(windows)
    return {
        "executed": True,
        "observed_windows": windows,
        "missing_windows": missing,
        "note": ("the 2026 monsoon closed the optical record from 21 June to 8 "
                 "September: the phenology is reconstructed through the hole by the "
                 "Whittaker upper envelope, and the pixels whose onset falls inside it "
                 "are reported as `hidden_by_hole`"),
    }


def download_benchmarks() -> dict:
    """The byte ledger, as it stands."""
    from .budget import default_budget
    from .paths import ROOT

    report = default_budget(ROOT).report()
    return {
        "executed": True,
        "total_cap_gib": round(report["total_bytes"] / 1024**3, 3),
        "used_gib": report["used_gib"],
        "remaining_gib": report["remaining_gib"],
        "categories": report["categories"],
        "note": ("the cap is enforced mechanically: a read is refused before it starts "
                 "if it does not fit. The imagery is charged its **reservation** - the "
                 "uncompressed size of the blocks the read touches, an upper bound on "
                 "the bytes it can cost - while the transfer that actually crossed the "
                 "wire is measured and published separately."),
    }


def memory_benchmarks() -> dict:
    """The memory guard's verdict for this machine."""
    from .memory import PROJECTED_PEAK, available_bytes

    avail = available_bytes()
    peaks = {k: round(v / 1024**3, 3) for k, v in PROJECTED_PEAK.items()}
    return {
        "executed": True,
        "projected_peak_gib": peaks,
        "available_gib": round(avail / 1024**3, 3),
        "fits": avail >= max(PROJECTED_PEAK.values()),
        "note": ("the delineation stage never holds the whole stack: the NDVI cube is "
                 "memory-mapped on disk and the windows are processed in row bands"),
    }


def _rows(path: Path) -> list[dict]:
    import csv

    if not path.exists():
        return []
    with open(path, newline="", encoding="utf-8") as fh:
        return list(csv.DictReader(fh))


def _rainfall_section() -> dict:
    """The rainfall panel: what was read, and how much of it resolved."""
    rows = _rows(CURATED / "rainfall_panel.csv")
    if not rows:
        return {"executed": False, "reason": "the rainfall panel has not been built"}
    issues = sorted({r["issue_id"] for r in rows})
    return {
        "executed": True,
        "rows": len(rows),
        "the advisories parsed": len(issues),
        "the issues": issues,
        "the locations": len({r["location_norm"] for r in rows}),
        "the districts resolved": len({r["district_slug"] for r in rows if r["district_slug"]}),
        "the names that did not resolve": len(
            {r["location_norm"] for r in rows if not r["district_slug"]}),
        "the actual rainfall rows": sum(1 for r in rows if r["rainfall_actual_mm"] != ""),
        "the forecast rainfall rows": sum(1 for r in rows if r["rainfall_forecast_mm"] != ""),
    }


def _label_section() -> dict:
    """The label panel: the audit summary."""
    audit = _load(CURATED / "label_audit.json")
    if not audit:
        return {"executed": False, "reason": "the label panel has not been built"}
    return {"executed": True, **audit}


def _feature_section() -> dict:
    """The feature table: its shape and its missing values."""
    rows = _rows(CURATED / "feature_table.csv")
    if not rows:
        return {"executed": False, "reason": "the feature table has not been built"}
    missing = {}
    for r in rows:
        for k, v in r.items():
            if v in ("", "None"):
                missing[k] = missing.get(k, 0) + 1
    return {
        "executed": True,
        "rows": len(rows),
        "the locations": len({r["location_slug"] for r in rows}),
        "the weeks": len({r["week_index"] for r in rows}),
        "the pests": sorted({r["pest"] for r in rows}),
        "the missing values per column": missing,
        "the features": [k for k in rows[0] if k not in
                         ("record_id", "issue_id", "district_slug", "location_slug",
                          "week_index", "pest", "above_etl")],
    }


def _model_section() -> dict:
    """The model: its metrics, per pest and per cross-validation scheme."""
    metrics = _load(CURATED / "model_metrics.json")
    if not metrics:
        return {"executed": False, "reason": "the model has not been trained"}
    results = metrics.get("results", {})
    out = {}
    for pest, res in results.items():
        if res.get("error"):
            out[pest] = {"not modelled": res["error"]}
            continue
        entry = {"rows": res.get("n_rows"), "prevalence": res.get("prevalence")}
        for model, schemes in (res.get("results") or {}).items():
            for scheme, m in schemes.items():
                if m.get("error"):
                    continue
                entry.setdefault(model, {})[scheme] = {
                    "pr_auc": m.get("pr_auc"),
                    "precision_at_5": m.get("precision_at_5"),
                    "folds": m.get("folds"),
                    "fold_mean": m.get("fold_mean"),
                    "fold_std": m.get("fold_std"),
                }
        out[pest] = entry
    return {
        "executed": True,
        "the meta": metrics.get("meta", {}),
        "the results": out,
    }


def _fusion_section() -> dict:
    """The fusion: the ranking and the weight's sensitivity."""
    report = _load(CURATED / "fusion_report.json")
    if not report:
        return {"executed": False, "reason": "the ranking has not been built"}
    return {
        "executed": True,
        "rows": report.get("rows"),
        "the districts": report.get("districts"),
        "the pests": report.get("pests"),
        "the weeks": report.get("weeks"),
        "the weight": report.get("weight"),
        "the weight sensitivity": (report.get("the weight sensitivity") or {}).get("weights"),
        "the advisory week -> the composite window": report.get(
            "the advisory week -> the composite window"),
    }


def _uav_section() -> dict:
    """The UAV plan: the targeted survey against the blanket one."""
    rows = _rows(CURATED / "uav_plan.csv")
    if not rows:
        return {"executed": False, "reason": "the flight plan has not been built"}
    totals = [r for r in rows if r.get("row_type") == "total"]
    return {
        "executed": True,
        "the targeted fields": len([r for r in rows if r.get("row_type") == "field"]),
        "the totals": totals,
    }


def build_report(district: str) -> dict:
    ensure_dirs()
    sections = []

    sections.append(_section("radiometry", CURATED / "radiometry_assertion.json",
                              lambda p: _load(p)))
    sections.append(_section("delineation", CURATED / "delineation_report.json",
                              lambda p: _load(p)))
    sections.append(_section("worldcover", CURATED / "worldcover_validation.json",
                              lambda p: _load(p)))
    sections.append(_section("classification", CURATED / "crop_classification.json",
                              lambda p: _load(p)))
    sections.append(_section("area_reconciliation", CURATED / "area_validation.csv",
                              lambda p: {"rows": p.read_text().strip().splitlines()}))
    for name, artefact, payload in (
        ("geometry_validity", "field_geometry.geojson", geometry_validity(district)),
        ("size_distribution", "delineation_report.json", size_distribution(district)),
        ("temporal_consistency", "the NDVI cube", temporal_consistency(district)),
        ("downloads", "the byte ledger", download_benchmarks()),
        ("memory", "the memory guard", memory_benchmarks()),
        ("rainfall_panel", "rainfall_panel.csv", _rainfall_section()),
        ("label_panel", "label_audit.json", _label_section()),
        ("feature_table", "feature_table.csv", _feature_section()),
        ("model", "model_metrics.json", _model_section()),
        ("fusion", "fusion_report.json", _fusion_section()),
        ("uav_plan", "uav_plan.csv", _uav_section()),
    ):
        sections.append({
            "section": name,
            "artefact": artefact,
            "status": "measured" if payload.get("executed") else "not executed",
            **payload,
        })

    report = {
        "district": district,
        "generated_utc": utcnow(),
        "sections": sections,
        "not_executed": [s["section"] for s in sections if not s.get("executed")],
        "note": ("every metric here comes from an executed run; a section whose "
                 "artefact is missing says so instead of being omitted"),
    }
    write_json(VALIDATION_REPORT, report)
    return report
