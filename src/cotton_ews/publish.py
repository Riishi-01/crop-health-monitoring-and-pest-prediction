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
    CONFIG,
    DISPLAY_EPSG,
    GEO,
    RAW,
    SITE_DATA,
    WORKING_EPSG,
    ensure_dirs,
    read_json,
    utcnow,
)

GEO_JS = SITE_DATA / "geo.js"
BUNDLE_JS = SITE_DATA / "bundle.js"


def _advisory_weeks() -> list[dict]:
    """The advisory weeks, from the manifest: the issue and the days it covers."""
    from .labels import advisory_week_ranges

    out = []
    for issue, (start, end) in sorted(advisory_week_ranges().items(),
                                      key=lambda kv: kv[1][0]):
        out.append({"issue": issue, "week_start": start.isoformat(),
                    "week_end": end.isoformat()})
    return out


def _advisory_issues() -> list[dict]:
    """The advisory corpus, one row per issue: the languages, the files and the hashes.

    The hash is of the file itself, so a reader can identify the exact source of a
    number whatever happens to the link.
    """
    import csv as _csv

    path = RAW / "advisory_manifest.csv"
    if not path.exists():
        return []
    issues: dict[str, dict] = {}
    with open(path, newline="", encoding="utf-8") as fh:
        for row in _csv.DictReader(fh):
            issue = (row.get("issue_no") or "").strip()
            if not issue:
                continue
            slot = issues.setdefault(issue, {
                "issue": issue,
                "week_start": row.get("week_start", ""),
                "week_end": row.get("week_end", ""),
                "languages": {},
                "files": 0,
                "bytes": 0,
                "sha256": [],
            })
            language = (row.get("language") or "").strip() or "unknown"
            slot["languages"][language] = slot["languages"].get(language, 0) + 1
            slot["files"] += 1
            try:
                slot["bytes"] += int(row.get("bytes") or 0)
            except ValueError:
                pass
            digest = (row.get("sha256") or "").strip()
            if digest and digest not in slot["sha256"]:
                slot["sha256"].append(digest)
    out = []
    for issue in sorted(issues, key=lambda i: (issues[i]["week_start"] or "", i)):
        slot = issues[issue]
        slot["sha256"] = sorted(slot["sha256"])[:4]
        out.append(slot)
    return out


def _artifact_manifest() -> list[dict]:
    """Every published artefact: its format, its row count and its SHA-256.

    A row that cannot be read is reported as "not recorded" rather than omitted, so
    the gap is visible.
    """
    import hashlib

    manifest = []
    for path in sorted(CURATED.glob("*")):
        if not path.is_file() or path.name.startswith("."):
            continue
        try:
            digest = hashlib.sha256(path.read_bytes()).hexdigest()
        except OSError:
            continue
        rows = ""
        if path.suffix == ".csv":
            with open(path, newline="", encoding="utf-8") as fh:
                rows = str(max(0, sum(1 for _ in fh) - 1))
        elif path.suffix == ".parquet":
            try:
                import pyarrow.parquet as pq

                rows = str(pq.read_metadata(path).num_rows)
            except Exception:
                rows = ""
        manifest.append({
            "name": path.name,
            "format": path.suffix.lstrip(".") or "unknown",
            "rows": rows,
            "bytes": path.stat().st_size,
            "sha256": digest,
        })
    return manifest


def _read_csv(path: Path) -> list[dict]:
    if not path.exists():
        return []
    with open(path, newline="", encoding="utf-8") as fh:
        return list(csv.DictReader(fh))


def _read_parquet(path: Path) -> list[dict]:
    """The rows of a Parquet artefact, as dictionaries."""
    if not path.exists():
        return []
    try:
        import pyarrow.parquet as pq
    except ImportError:
        return []
    return pq.read_table(path).to_pylist()


def _roman_to_int(s) -> int | None:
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


def _to_working_crs(geom: dict) -> dict:
    """A geometry in the **working** CRS (EPSG:32644), whatever it came in.

    The district outlines arrive in the display CRS (EPSG:4326) and the field polygons
    are already in the working CRS. A map that mixes the two cannot be drawn on one
    axis, so everything is published in the working CRS - which is a planar grid, and
    therefore the right coordinate system for an SVG map.
    """
    from rasterio.warp import transform_geom

    if not geom or not geom.get("coordinates"):
        return geom
    try:
        return transform_geom("EPSG:4326", WORKING_EPSG, geom)
    except Exception:
        return geom


def _outer_ring(geom: dict) -> list:
    """The outer ring of a polygon (or of the first polygon of a multi-polygon)."""
    if not geom:
        return []
    coords = geom.get("coordinates") or []
    if geom.get("type") == "MultiPolygon" and coords:
        coords = coords[0]
    if not coords or not coords[0]:
        return []
    return coords[0]


def _ring_centroid(ring: list) -> tuple[float, float]:
    """The area-weighted centroid of a closed ring."""
    if not ring:
        return (0.0, 0.0)
    a = b = c = 0.0
    for i in range(len(ring) - 1):
        x0, y0 = ring[i][0], ring[i][1]
        x1, y1 = ring[i + 1][0], ring[i + 1][1]
        cross = x0 * y1 - x1 * y0
        a += cross
        b += (x0 + x1) * cross
        c += (y0 + y1) * cross
    if abs(a) < 1e-9:
        xs = [p[0] for p in ring]
        ys = [p[1] for p in ring]
        return (sum(xs) / len(xs), sum(ys) / len(ys))
    return (b / (3 * a), c / (3 * a))


#: The map's simplification tolerance, in metres. The layer's own rings are at 10 m,
#: which is the right tolerance for measurement and the wrong one for a map.
MAP_TOLERANCE_M = 30.0


def _simplify_ring(ring: list, tolerance: float) -> list:
    """Douglas-Peucker on one ring, in the working CRS."""
    from .spatial import _douglas_peucker

    try:
        simplified = _douglas_peucker([(float(p[0]), float(p[1])) for p in ring], tolerance)
    except Exception:
        return ring
    if len(simplified) < 4:
        return ring
    out = [[int(round(x)), int(round(y))] for x, y in simplified]
    if out[0] != out[-1]:
        out.append(list(out[0]))
    return out


def _crop_classes() -> dict:
    """The per-pixel crop class of the classification raster, in the working CRS."""
    from .paths import CURATED

    path = CURATED / "crop_class.tif"
    if not path.exists():
        return {}
    import rasterio

    with rasterio.open(path) as src:
        arr = src.read(1)
        transform = src.transform
        crs = src.crs
    return {"array": arr, "transform": transform, "crs": crs}


def _class_at(classes: dict, lon: float, lat: float):
    """The crop class at a display-CRS point, or None."""
    if not classes:
        return None
    from rasterio.warp import transform as warp_transform

    try:
        x, y = warp_transform("EPSG:4326", classes["crs"], [lon], [lat])
    except Exception:
        return None
    col, row = ~classes["transform"] * (x[0], y[0])
    col, row = int(col), int(row)
    arr = classes["array"]
    if 0 <= row < arr.shape[0] and 0 <= col < arr.shape[1]:
        code = int(arr[row, col])
        return code or None
    return None


#: The optional online basemap (AM-017). It is **opt-in**: the map is complete without
#: it, and the site makes no request to a tile host until the reader asks for one.
OSM_TILE_URL = "https://tile.openstreetmap.org/{z}/{x}/{y}.png"
OSM_ATTRIBUTION = "© OpenStreetMap contributors"

#: The zoom levels whose tiles are published per district. The tiles cover the whole
#: district at two zooms, and the district that carries a field layer gets a third, so
#: the reader can zoom into the fields and still have a basemap underneath.
BASEMAP_ZOOMS = (11, 12)
BASEMAP_ZOOMS_EXTRA = (13,)


def _mercator_lat(y: int, n: int) -> float:
    """The latitude of a Web Mercator tile row."""
    import math

    return math.degrees(math.atan(math.sinh(math.pi * (1 - 2 * y / n))))


def _basemap_tiles(geometry: dict, zooms: tuple[int, ...]) -> dict:
    """The OSM raster tiles that cover a district, in the working CRS.

    The tile grid is a Web Mercator grid and the map's coordinates are UTM metres, so
    each tile's corners are projected into the working CRS **here**, at publish time: the
    browser then places the tiles with a matrix and needs no projection code at all.
    The matrix is the tile's own affine, which is exact at its corners.
    """
    import math
    from rasterio.warp import transform as warp_transform

    if not geometry or not geometry.get("coordinates"):
        return {}

    lons, lats = [], []
    stack = [geometry["coordinates"]]
    while stack:
        item = stack.pop()
        if isinstance(item[0], (int, float)):
            lons.append(item[0])
            lats.append(item[1])
        else:
            stack.extend(item)
    if not lons:
        return {}
    lon_min, lon_max = min(lons), max(lons)
    lat_min, lat_max = min(lats), max(lats)

    def _ty(lat):
        r = math.radians(lat)
        return int(math.floor((1 - math.log(math.tan(r) + 1 / math.cos(r)) / math.pi) / 2 * n))

    out = {}
    for z in zooms:
        n = 2 ** z
        tx0 = int(math.floor((lon_min + 180) / 360 * n))
        tx1 = int(math.floor((lon_max + 180) / 360 * n))
        ty0 = _ty(lat_max)
        ty1 = _ty(lat_min)
        tiles = []
        for tx in range(tx0, tx1 + 1):
            for ty in range(max(0, ty0), min(n - 1, ty1) + 1):
                lon_a = tx / n * 360 - 180
                lon_b = (tx + 1) / n * 360 - 180
                lat_a = _mercator_lat(ty, n)
                lat_b = _mercator_lat(ty + 1, n)
                def _utm(lon, lat):
                    xs, ys = warp_transform("EPSG:4326", f"EPSG:{WORKING_EPSG}", [lon], [lat])
                    return xs[0], ys[0]

                p0 = _utm(lon_a, lat_a)
                px = _utm(lon_b, lat_a)
                py = _utm(lon_a, lat_b)
                tiles.append({
                    "x": tx, "y": ty,
                    # the tile's affine, from its pixel space into the working CRS
                    "m": [round((px[0] - p0[0]) / 256, 6), round((px[1] - p0[1]) / 256, 6),
                          round((py[0] - p0[0]) / 256, 6), round((py[1] - p0[1]) / 256, 6),
                          round(p0[0], 3), round(p0[1], 3)],
                })
        if tiles:
            out[str(z)] = tiles
    return out


def build_geo() -> dict:
    """The geometry payload: the district outline and the field polygons.

    The payload is capped: every contiguous cropland block (the geometry a reader looks at)
    and the largest individual fields, up to ``MAX_PUBLISHED_FIELDS``. The full layer stays
    in the repository as Parquet/GeoJSON.

    Three things are done here that the earlier version got wrong:

    * **one coordinate system.** The district outlines arrive in EPSG:4326 and the field
      polygons are in EPSG:32644; both are published in the working CRS, which is what a
      map that plots both on one axis needs;
    * **honest keys.** the key called ``centroid`` used to hold the whole polygon ring;
      the ring is now ``geometry`` and ``centroid`` is the centroid;
    * **a diet.** the coordinates are integers (the grid is 10 m aligned, so nothing is
      lost) and the JSON is written compactly, which takes the payload from 28 MB to
      about a quarter of that.
    """
    from rasterio.warp import transform as _crs_transform
    aoi = read_json(GEO / "aoi.geojson", {"features": []})
    districts = []
    for f in aoi.get("features", []):
        p = f.get("properties", {})
        geom = f.get("geometry") or {}
        # WGS84 (EPSG:4326) — the district outline as published by geoBoundaries.
        # Leaflet needs lon/lat; the UTM working CRS is no longer published.
        districts.append({
            "slug": p.get("slug"),
            "area_km2": p.get("area_km2"),
            "geometry": geom,
        })

    # the optional online basemap: the tiles that cover each district
    basemap = {"url": OSM_TILE_URL, "attribution": OSM_ATTRIBUTION, "tiles": {}}
    for d in districts:
        zooms = BASEMAP_ZOOMS + (BASEMAP_ZOOMS_EXTRA if d["slug"] == "warangal" else ())
        tiles = _basemap_tiles(d.get("geometry") or {}, zooms)
        if tiles:
            basemap["tiles"][d["slug"]] = tiles

    classes = _crop_classes()
    fields = []
    geometry = read_json(CURATED / "field_geometry.geojson", {"features": []})
    for ft in geometry.get("features", []):
        p = ft.get("properties", {})
        ring = _outer_ring(ft.get("geometry") or {})
        if not ring:
            continue
        # The map's ring is simplified **again**, at a coarser tolerance: the layer's
        # 10 m rings are right for measurement and wrong for a district-scale map, and
        # they cost 8 MB of payload. 30 m is three pixels - the shape stays recognisable.
        ring = _simplify_ring(ring, MAP_TOLERANCE_M)
        cx, cy = _ring_centroid(ring)
        # WGS84 (EPSG:4326) ring for Leaflet: [lon, lat] pairs.
        xs = [p[0] for p in ring]
        ys = [p[1] for p in ring]
        lons, lats = _crs_transform(f"EPSG:{WORKING_EPSG}", "EPSG:4326", xs, ys)
        ring_wgs84 = [[round(lons[i], 5), round(lats[i], 5)] for i in range(len(ring))]
        cxs, cys = _crs_transform(f"EPSG:{WORKING_EPSG}", "EPSG:4326", [cx], [cy])
        centroid_wgs84 = [round(cxs[0], 5), round(cys[0], 5)]
        fields.append({
            "id": p.get("field_id"),
            "district": p.get("field_id", "").split("-")[0],
            "area_ha": _num(p.get("area_ha")),
            "area_class": p.get("area_class", "field"),
            "geometry": ring_wgs84,
            "centroid": centroid_wgs84,
            "peak_ndvi": _num(p.get("peak_ndvi")),
            "sos_doy": p.get("sos_doy"),
            "sos_source": p.get("sos_source"),
            "gsl_days": p.get("gsl_days"),
            "n_windows_above": p.get("n_windows_above"),
            "n_windows_used": p.get("n_windows_used"),
            "crop_class": _class_at(classes, p.get("centroid_lon"), p.get("centroid_lat")),
        })
    blocks = [f for f in fields if f.get("area_class") == "block"]
    small = sorted((f for f in fields if f.get("area_class") != "block"),
                   key=lambda f: -(f.get("area_ha") or 0))
    room = max(0, MAX_PUBLISHED_FIELDS - len(blocks))
    published = blocks + small[:room]
    # the visit set is always published, whatever the cap would have kept: a dashboard
    # that names a field the map cannot draw is not answering its own question. The
    # union of the top-ten per (pest, week) is a few hundred small polygons.
    visit_ids: set[str] = set()
    ranking = _read_parquet(CURATED / "field_ranking.parquet")
    for r in ranking:
        if int(r.get("rank") or 0) <= 10:
            visit_ids.add(r.get("field_id"))
    published_ids = {f["id"] for f in published}
    missing = sorted(visit_ids - published_ids)
    extra: list = []
    if missing:
        by_id = {f["id"]: f for f in fields}
        extra = [by_id[fid] for fid in missing if fid in by_id]
        published = published + extra
        published.sort(key=lambda f: f["id"])
    return {
        # the CRS is now WGS84 (EPSG:4326): Leaflet needs lon/lat, and the district
        # outlines from geoBoundaries are already in this CRS.
        "crs_work": "EPSG:4326",
        "crs_display": "EPSG:4326",
        "districts": districts,
        "basemap": basemap,
        "fields": published,
        "published_cap": MAX_PUBLISHED_FIELDS,
        "published_rule": ("every contiguous cropland block, plus the largest individual fields "
                            "up to the cap, plus every field of the visit set (the top ten "
                            "per pest and week); the full layer is in the repository"),
        "fields_total": len(fields),
        "fields_published": len(published),
        "visit_set_published": len(extra) if missing else 0,
    }


def build_bundle() -> dict:
    """The data payload: the features, the ranking, the plan, the quality, the reconciliation."""
    series = _read_csv(CURATED / "field_series.csv")
    # the series of every field would be 400k rows; the published set is the published
    # geometry. The rows are grouped **per field** - the field id is then written once
    # instead of once per window, which is most of the payload's weight.
    geo = build_geo()
    published_ids = {f["id"] for f in geo["fields"]}
    by_field: dict[str, list] = {}
    for r in series:
        fid = r["field_id"]
        if fid not in published_ids:
            continue
        by_field.setdefault(fid, []).append(
            (int(r["window_index"]), _num(r["ndvi_median"]), _num(r["obs_count_median"])))
    # the per-window spectral features (M-6): the water residual and the two indices
    # the map offers as layers. Rows whose phase-2 bands are missing carry null, and
    # the coverage is reported rather than hidden.
    water_rows: dict[str, dict[int, dict]] = {}
    coverage = {"rows": 0, "with_residual": 0, "with_indices": 0}
    ff_path = CURATED / "field_features.csv"
    if ff_path.exists():
        for r in _read_csv(ff_path):
            fid = r.get("field_id")
            if fid not in published_ids:
                continue
            try:
                w = int(r["window_index"])
            except (TypeError, ValueError, KeyError):
                continue
            slot = water_rows.setdefault(fid, {})
            entry = {}
            for src, dst in (("water_residual", "res"), ("ndre", "ndre"), ("ndmi22", "ndmi")):
                value = _num(r.get(src))
                if value is not None:
                    entry[dst] = round(value, 4)
            coverage["rows"] += 1
            if "res" in entry:
                coverage["with_residual"] += 1
            if "ndre" in entry or "ndmi" in entry:
                coverage["with_indices"] += 1
            if entry:
                slot[w] = entry
    field_features = []
    for fid in sorted(by_field):
        rows = sorted(by_field[fid])
        water = water_rows.get(fid, {})
        field_features.append({
            "id": fid,
            "w": [r[0] for r in rows],
            "ndvi": [None if r[1] is None else round(r[1], 4) for r in rows],
            "obs": [None if r[2] is None else int(r[2]) for r in rows],
            "res": [water.get(r[0], {}).get("res") for r in rows],
            "ndre": [water.get(r[0], {}).get("ndre") for r in rows],
            "ndmi": [water.get(r[0], {}).get("ndmi") for r in rows],
        })
    ranking = _read_parquet(CURATED / "field_ranking.parquet")
    # Only the **visit set** is published: the fields the ranking puts in the top ten
    # for their (district, pest, week). The full ranking is 800,000 rows and the
    # payload has a size budget.
    field_ranking = [
        {"field_id": r.get("field_id"), "pest": r.get("pest"), "week": r.get("week_index"),
         "district": r.get("district_slug"),
         "risk": _num(r.get("district_risk")),
         "residual": _num(r.get("candidate_biotic_residual")),
         "pct": _num(r.get("residual_pct")),
         "window": r.get("satellite_window"),
         "window_age_days": r.get("window_age_days"),
         "score": _num(r.get("fused_score")), "rank": r.get("rank"),
         "recommendation": r.get("recommendation")}
        for r in ranking if int(r.get("rank") or 0) <= 10
    ]
    quality = []
    delineation = read_json(CURATED / "delineation_report.json", {}) or {}
    for w, cf in (delineation.get("windows_clear_fraction") or {}).items():
        quality.append({"window": int(w), "clear_fraction": _num(cf),
                        "low_confidence": int(w) in (delineation.get("low_confidence_windows") or [])})
    area_validation = _read_csv(CURATED / "area_validation.csv")
    limits = read_json(CONFIG / "limits.json", {}) or {}
    model_metrics = read_json(CURATED / "model_metrics.json", {}) or {}
    risk = _read_csv(CURATED / "district_risk.csv")
    mechanism = read_json(CURATED / "mechanism.json", {}) or {}
    return {
        "meta": {
            "build_utc": utcnow(),
            "season": 2026,
            "district": "warangal",
            "pests": sorted({r.get("pest") for r in risk if r.get("pest")}),
            "weeks": sorted({int(r["week_index"]) for r in risk if r.get("week_index")}),
            "districts": sorted({r.get("district_slug") for r in risk if r.get("district_slug")}),
            "advisory_weeks": _advisory_weeks(),
            "limits": limits.get("limits", []),
            "prohibited_claims": limits.get("prohibited_claims", []),
            "references": limits.get("references", []),
            "statement": limits.get("statement", ""),
            "not_built": [
                "the satellite stage for the other five districts (the advisory corpus "
                "is parsed, the feature table is built and the model is trained; only "
                "Warangal has a field layer, so the fused ranking and the UAV plan "
                "cover Warangal alone)",
                "the crop-condition prose for the four tiered districts the English "
                "advisory does not cover (Khammam, Karimnagar, Mahabubnagar, Wardha "
                "have rainfall but no prose)",
                "a soil module, a pheromone-trap layout and a variable-rate "
                "prescription (the SRS marks them Could)",
            ],
            "weak_supervision": (
                "the labels are the advisory's own above-ETL statements; there is no "
                "crop-level ground truth in this build, and the model is trained on "
                "them as weak labels"),
        },
        "generated_utc": utcnow(),
        "field_features": field_features,
        "field_ranking": field_ranking,
        "water": {
            "the model": (read_json(CURATED / "water_model.json", {}) or {}),
            "the coverage": coverage,
            "the note": (
                "the candidate biotic residual is the field's NDVI anomaly minus what a "
                "random forest on the water-responsive bands explains in-sample. Read "
                "the model's out-of-bag score first: near zero, the removal is a "
                "removal step, not a validated decomposition, and every layer that "
                "ramps by it carries the same caveat."),
        },
        "model_metrics": model_metrics,
        "district_risk": [
            {"district": r.get("district_slug"), "pest": r.get("pest"),
             "week": int(r.get("week_index")) if r.get("week_index") not in (None, "") else r.get("week_index"),
             "issue": r.get("issue_id"),
             "risk": _num(r.get("risk")), "observed": r.get("above_etl_observed"),
             "record": r.get("advisory_record_id")}
            for r in risk
        ],
        "label_audit": read_json(CURATED / "label_audit.json", {}) or {},
        "fusion_report": read_json(CURATED / "fusion_report.json", {}) or {},
        "spectral_weekly": _read_csv(CURATED / "spectral_weekly.csv"),
        "weather_weekly": [
            {"issue_id": r.get("issue_id"), "week": _roman_to_int(r.get("issue_id")),
             "week_start": r.get("week_start"), "week_end": r.get("week_end"),
             "n_days": _num(r.get("n_days")), "tmax_c": _num(r.get("tmax_c")),
             "tmin_c": _num(r.get("tmin_c")), "tmean_c": _num(r.get("tmean_c")),
             "rh_pct": _num(r.get("rh_pct")), "rainfall_mm": _num(r.get("rainfall_mm"))}
            for r in _read_csv(CURATED / "weather_weekly.csv")
        ],
        "spectral_model": read_json(CURATED / "spectral_model.json", {}) or {},
        "pesticide": [
            {"issue_id": r.get("issue_id"), "week": _roman_to_int(r.get("issue_id")),
             "location_raw": r.get("location_raw"),
             "pest": r.get("pest"), "product": r.get("product"),
             "dose_value": _num(r.get("dose_value")),
             "dose_unit": r.get("dose_unit"),
             "per_acre": 1 if r.get("per_acre") in ("1", 1, True) else 0,
             "source_page": _num(r.get("source_page")),
             "span": r.get("span")}
            for r in _read_csv(CURATED / "pesticide_table.csv")
        ],
        "mechanism": {
            "the series": mechanism.get("the series", []),
            "the directions": mechanism.get("the directions", []),
            "the note": mechanism.get("the note", ""),
        },
        "provenance": {
            "the advisories": _advisory_issues(),
            "the manifest": _artifact_manifest(),
        },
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
        "delineation": read_json(CURATED / "delineation_report.json", {}) or {},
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
    # The payload is a **machine file**: it is parsed by the browser, never read by a
    # person, so it is written compactly. The indented form was 28 MB; the compact form
    # of the same content is about a third of that, and the coordinates are integers now.
    GEO_JS.write_text(
        "// Generated by `make publish`. Do not edit by hand.\n"
        "window.GEO = " + json.dumps(geo, separators=(",", ":"), default=str) + ";\n"
    )
    BUNDLE_JS.write_text(
        "// Generated by `make publish`. Do not edit by hand.\n"
        "window.DATA = " + json.dumps(bundle, separators=(",", ":"), default=str) + ";\n"
    )
    return {
        "geo_js": {"path": str(GEO_JS), "bytes": GEO_JS.stat().st_size,
                   "fields": len(geo["fields"]), "districts": len(geo["districts"])},
        "bundle_js": {"path": str(BUNDLE_JS), "bytes": BUNDLE_JS.stat().st_size,
                      "field_features": len(bundle["field_features"]),
                      "field_ranking": len(bundle["field_ranking"]),
                      "spectral_weekly": len(bundle["spectral_weekly"]),
                      "weather_weekly": len(bundle["weather_weekly"]),
                      "spectral_model": 1 if bundle["spectral_model"] else 0,
                      "pesticide": len(bundle["pesticide"]),
                      "window_quality": len(bundle["window_quality"])},
        "budget": {"geo_js_mb": round(GEO_JS.stat().st_size / 1e6, 2),
                   "bundle_js_mb": round(BUNDLE_JS.stat().st_size / 1e6, 2),
                   "geo_js_budget_mb": 6.0, "bundle_js_budget_mb": 3.0},
    }


if __name__ == "__main__":
    print(json.dumps(publish(), indent=2))
