"""STAGE 7 — publish the curated artefacts to the static site payload.

Two files, both committed, both zero-network at view time:

    site/data/geo.js      window.GEO   — the district outline and the field polygons
    site/data/bundle.js   window.DATA  — the field features, the ranking, the UAV plan,
                                         the window quality and the area reconciliation

They are plain ``window.X = {...}`` assignments: no fetch(), no bundler, no npm.
"""

from __future__ import annotations

import csv
import json
from pathlib import Path

from .paths import (
    CURATED,
    GEO,
    SITE_DATA,
    ensure_dirs,
    read_json,
    utcnow,
)

GEO_JS = SITE_DATA / "geo.js"
BUNDLE_JS = SITE_DATA / "bundle.js"


def _read_csv(path: Path) -> list[dict]:
    if not path.exists():
        return []
    with open(path, newline="", encoding="utf-8") as fh:
        return list(csv.DictReader(fh))


def _num(value, default=None):
    try:
        if value in ("", None):
            return default
        return float(value)
    except (TypeError, ValueError):
        return default


def _simplify_ring(ring: list, max_points: int = 8) -> list:
    """A coarse polygon: every ``n``-th vertex, closed."""
    if len(ring) <= max_points:
        return [list(p) for p in ring]
    step = max(1, len(ring) // max_points)
    out = [list(ring[i]) for i in range(0, len(ring), step)][:max_points]
    if out and out[0] != out[-1]:
        out.append(list(out[0]))
    return out


#: The published payload is capped so the site stays inside its size budget: the whole
#: contiguous cropland blocks (the geometry a reader actually looks at) plus the largest
#: individual fields. The cap and the rule are published with the payload.
MAX_PUBLISHED_FIELDS = 6000


def build_geo() -> dict:
    """The geometry payload: the district outline and the field polygons.

    The payload is capped: every contiguous cropland block (the geometry a reader looks at)
    and the largest individual fields, up to ``MAX_PUBLISHED_FIELDS``. The full layer stays
    in the repository as Parquet/GeoJSON.
    """
    aoi = read_json(GEO / "aoi.geojson", {"features": []})
    fields = []
    geometry = read_json(CURATED / "field_geometry.geojson", {"features": []})
    for ft in geometry.get("features", []):
        p = ft.get("properties", {})
        geom = ft.get("geometry") or {}
        coords = geom.get("coordinates") or [0.0, 0.0]
        fields.append({
            "id": p.get("field_id"),
            "district": p.get("field_id", "").split("-")[0],
            "area_ha": _num(p.get("area_ha")),
            "area_class": p.get("area_class", "field"),
            "centroid": coords,
            "peak_ndvi": _num(p.get("peak_ndvi")),
            "sos_doy": p.get("sos_doy"),
            "sos_source": p.get("sos_source"),
            "gsl_days": p.get("gsl_days"),
            "n_windows_above": p.get("n_windows_above"),
            "n_windows_used": p.get("n_windows_used"),
        })
    blocks = [f for f in fields if f.get("area_class") == "block"]
    small = sorted((f for f in fields if f.get("area_class") != "block"),
                   key=lambda f: -(f.get("area_ha") or 0))
    room = max(0, MAX_PUBLISHED_FIELDS - len(blocks))
    published = blocks + small[:room]
    return {
        "districts": [
            {"slug": f["properties"].get("slug"),
             "area_km2": f["properties"].get("area_km2"),
             "geometry": f.get("geometry")}
            for f in aoi.get("features", [])
        ],
        "fields": published,
        "published_cap": MAX_PUBLISHED_FIELDS,
        "published_rule": ("every contiguous cropland block, plus the largest individual fields "
                            "up to the cap; the full layer is in the repository"),
        "fields_total": len(fields),
        "fields_published": len(published),
    }


def build_bundle() -> dict:
    """The data payload: the features, the ranking, the plan, the quality, the reconciliation."""
    series = _read_csv(CURATED / "field_series.csv")
    # the series of every field would be 400k rows; the published set is the published geometry
    geo = build_geo()
    published_ids = {f["id"] for f in geo["fields"]}
    field_features = [
        {"field_id": r["field_id"], "window_index": int(r["window_index"]),
         "ndvi": _num(r["ndvi_median"]), "obs_count": _num(r["obs_count_median"])}
        for r in series if r["field_id"] in published_ids
    ]
    ranking = _read_csv(CURATED / "field_ranking.csv")
    field_ranking = [
        {"field_id": r.get("field_id"), "pest": r.get("pest"), "week": r.get("week"),
         "district_risk": _num(r.get("district_risk")), "residual": _num(r.get("residual")),
         "score": _num(r.get("score")), "rank": _num(r.get("rank"))}
        for r in ranking
    ]
    uav = _read_csv(CURATED / "uav_plan.csv")
    uav_plan = [
        {"field_id": r.get("field_id"), "area_ha": _num(r.get("area_ha")),
         "lines": _num(r.get("lines")), "line_length_m": _num(r.get("line_length_m")),
         "minutes": _num(r.get("minutes")), "sorties": _num(r.get("sorties"))}
        for r in uav
    ]
    quality = []
    delineation = read_json(CURATED / "delineation_report.json", {}) or {}
    for w, cf in (delineation.get("windows_clear_fraction") or {}).items():
        quality.append({"window": int(w), "clear_fraction": _num(cf),
                        "low_confidence": int(w) in (delineation.get("low_confidence_windows") or [])})
    area_validation = _read_csv(CURATED / "area_validation.csv")
    return {
        "generated_utc": utcnow(),
        "field_features": field_features,
        "field_ranking": field_ranking,
        "uav_plan": uav_plan,
        "window_quality": quality,
        "area_validation": [
            {"district": r.get("district"), "mapped_ha": _num(r.get("mapped_ha")),
             "official_cotton_ha": _num(r.get("official_cotton_ha")),
             "official_total_cropped_ha": _num(r.get("official_total_cropped_ha")),
             "pct_diff_vs_cotton": _num(r.get("pct_diff_vs_cotton")),
             "pct_diff_vs_total_cropped": _num(r.get("pct_diff_vs_total_cropped")),
             "des_year": r.get("des_year"),
             "des_cotton_ha": _num(r.get("des_cotton_ha")),
             "des_paddy_ha": _num(r.get("des_paddy_ha")),
             "des_maize_ha": _num(r.get("des_maize_ha")),
             "pct_diff_vs_des_cotton": _num(r.get("pct_diff_vs_des_cotton")),
             "data_limited": r.get("data_limited"),
             "note": r.get("note")}
            for r in area_validation
        ],
        "radiometry": read_json(CURATED / "radiometry_assertion.json", {}) or {},
        # the independent check, the per-pixel crop classification and the validation
        # report: every metric in them comes from an executed run
        "worldcover": read_json(CURATED / "worldcover_validation.json", {}) or {},
        "crop_classification": read_json(CURATED / "crop_classification.json", {}) or {},
        "crop_class_area": _read_csv(CURATED / "crop_class_area.csv"),
        "validation": read_json(CURATED / "validation_report.json", {}) or {},
    }


def publish() -> dict:
    ensure_dirs()
    geo = build_geo()
    bundle = build_bundle()
    GEO_JS.write_text(
        "// Generated by `make publish`. Do not edit by hand.\n"
        "window.GEO = " + json.dumps(geo, indent=1, sort_keys=True, default=str) + ";\n"
    )
    BUNDLE_JS.write_text(
        "// Generated by `make publish`. Do not edit by hand.\n"
        "window.DATA = " + json.dumps(bundle, indent=1, sort_keys=True, default=str) + ";\n"
    )
    return {
        "geo_js": {"path": str(GEO_JS), "bytes": GEO_JS.stat().st_size,
                   "fields": len(geo["fields"]), "districts": len(geo["districts"])},
        "bundle_js": {"path": str(BUNDLE_JS), "bytes": BUNDLE_JS.stat().st_size,
                      "field_features": len(bundle["field_features"]),
                      "field_ranking": len(bundle["field_ranking"]),
                      "uav_plan": len(bundle["uav_plan"]),
                      "window_quality": len(bundle["window_quality"])},
    }


if __name__ == "__main__":
    print(json.dumps(publish(), indent=2))
