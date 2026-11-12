"""STAGE 1b — district geometry and the AOI.

geoBoundaries ADM2 -> the union of a district's *named features* -> EPSG:32644.

The AOI is a **list** of features, not one feature per district slug: the boundary file's names
do not match the current district names one-for-one (``Warangal (R)`` + ``Warangal (U)`` is the
undivided Warangal district; ``Adilabad`` is the current Komaram Bheem Asifabad). The resolved
area is printed and checked **before any pixel is read** — a wrong AOI is caught here, not
silently at the reconciliation step.
"""

from __future__ import annotations

import csv
import math
from pathlib import Path

import requests

from ..budget import Budget
from ..paths import GEO, GEOBOUNDARIES_ADM2, RAW, USER_AGENT, WORKING_EPSG, ensure_dirs, sha256_file, write_json

ADM2_LOCAL = RAW / "geoBoundaries-IND-ADM2.geojson"
AOI_GEOJSON = GEO / "aoi.geojson"
CROSSWALK_CSV = GEO / "name_crosswalk.csv"
AOI_REPORT = RAW / "aoi_resolution.json"

#: Every legacy name that appears in any source, mapped to a canonical district slug.
#: The AOI never resolves by string equality; it resolves through this table.
NAME_CROSSWALK = {
    # PIB PRID 2200815 (Kapas Kanti)
    "rajanna": "rajanna_sircilla",
    "rajanna sircilla": "rajanna_sircilla",
    "ranga reddy": "rangareddy",
    "rangareddy": "rangareddy",
    "yadadri": "yadadri_bhuvanagiri",
    "yadadri bhongiri": "yadadri_bhuvanagiri",
    "jogulamba": "jogulamba_gadwal",
    "komaram bheem asifabad": "adilabad",
    "warangal urban": "warangal",
    "warangal (r)": "warangal",
    "warangal (u)": "warangal",
    "ch. sambhaji nagar": "chhatrapati_sambhajinagar",
    "ahilyanagar": "ahilyanagar",
    "mahbubnagar": "mahabubnagar",
    "nirmal": "nirmal",
    "siddipet": "siddipet",
    "kamareddy": "kamareddy",
    "bhupalpally": "jaya shankar bhupalpally",
    "jagtal": "jagtial",
    # the advisory's own spelling of the six tiered districts: the rainfall table and the
    # crop-condition prose name the districts as the advisory writes them, which is not
    # always the ADM2's spelling
    "adilabad": "adilabad",
    "warangal": "warangal",
    "khammam": "khammam",
    "karimnagar": "karimnagar",
    "mahabubnagar": "mahabubnagar",
    "wardha": "wardha",
    # the advisory writes the districts by their current names; Nandyal was Mandya until
    # the 2023 reorganisation, and the boundary file still says Mandya
    "nandyal": "mandya",
    "mandya": "mandya",
    # --- the districts the advisory reports that are **not** Kapas Kanti targets.
    # The mission's list (PIB PRID 2200815) is the vocabulary for the *tiered*
    # districts; the advisory also reports its neighbours, and those names have to
    # resolve too - otherwise their rainfall never joins their labels.
    "faridkot": "faridkot",
    "rahuri": "rahuri",
    "khandwa": "khandwa",
    # the boundary file still carries Khandwa's old name
    "khandwa (east nimar)": "khandwa",
    "surat": "surat",
    # the advisory's spellings of the districts the boundary file spells differently
    "bhatinda": "bathinda",
    "mysore": "mysuru",
    "trichy": "tiruchirappalli",
    "virudhunagar": "virudhunagar",
    "sri ganganagar": "ganganagar",
    "sriganganagar": "ganganagar",
    "ganganagar": "ganganagar",
    "hanumangarh": "hanumangarh",
    "banas": "banas_kantha",
    "sabarkantha": "sabar_kantha",
    "surendranagar": "surendranagar",
    "baroda": "vadodara",
    "mehesana": "mahesana",
    "ahmedabad": "ahmedabad",
    "ahmednagar": "ahmednagar",
    "chhatrapati sambhajinagar": "chhatrapati_sambhajinagar",
    "bhupalpally": "jaya_shankar_bhupalpally",
    "jaya shankar bhupalpally": "jaya_shankar_bhupalpally",
    # --- the districts the advisory reports that the mission does not target and the
    # boundary file spells differently. The Kapas list is the vocabulary for the
    # *tiered* districts; these are the neighbours the advisory also reports, and
    # their names have to resolve or their rainfall never joins their labels.
    "firozpur": "firozpur",
    "sangrur": "sangrur",
    "ludhiana": "ludhiana",
    "jodhpur": "jodhpur",
    "bhavnagar": "bhavnagar",
    "balangir": "balangir",
    "koraput": "koraput",
    "kalahandi": "kalahandi",
    "jind": "jind",
    "muktsar": "muktsar",
    "mansa": "mansa",
    "fazilka": "fazilka",
    "banas kantha": "banas_kantha",
    "mehsana": "mahesana",
}


def _ensure_adm2(budget: Budget) -> Path:
    """Download the boundary file once, under the budget."""
    if ADM2_LOCAL.exists() and ADM2_LOCAL.stat().st_size > 0:
        return ADM2_LOCAL
    key = "geo:adm2"
    size = 48 * 1024 * 1024
    if not budget.reserve(size, "auxiliary", key):
        raise RuntimeError("budget refused the boundary download")
    with requests.get(GEOBOUNDARIES_ADM2, headers={"User-Agent": USER_AGENT}, timeout=300, stream=True) as r:
        r.raise_for_status()
        RAW.mkdir(parents=True, exist_ok=True)
        written = 0
        with open(ADM2_LOCAL, "wb") as fh:
            for chunk in r.iter_content(chunk_size=1 << 20):
                if not chunk:
                    continue
                written += len(chunk)
                fh.write(chunk)
    budget.commit(written, "auxiliary", key)
    return ADM2_LOCAL


# --------------------------------------------------------------------- geometry
def spherical_area_m2(rings) -> float:
    """Chamberlain-Duquette spherical excess area of a polygon, in m^2."""
    R = 6371007.2

    def tri(a, b, c):
        ax, ay = math.radians(a[0]), math.radians(a[1])
        bx, by = math.radians(b[0]), math.radians(b[1])
        cx, cy = math.radians(c[0]), math.radians(c[1])
        return (bx - ax) * (cy - ay) - (cx - ax) * (by - ay)

    total = 0.0
    for poly in rings:
        outer = poly[0]
        for i in range(len(outer) - 1):
            total += tri(outer[0], outer[i], outer[i + 1])
        for hole in poly[1:]:
            for i in range(len(hole) - 1):
                total += tri(hole[0], hole[i], hole[i + 1])
    return abs(total) * R * R / 2.0


def polygon_rings(geom) -> list:
    """The polygons of a GeoJSON geometry.

    Always a list of polygons, each polygon a list of rings - so ``poly[0]`` is the outer
    ring and ``poly[1:]`` are the holes. The same shape for both geometry types.
    """
    if geom["type"] == "Polygon":
        return [geom["coordinates"]]
    if geom["type"] == "MultiPolygon":
        return list(geom["coordinates"])
    return []


def bbox_of(geom) -> tuple[float, float, float, float]:
    xs, ys = [], []
    for poly in (geom["coordinates"] if geom["type"] == "MultiPolygon" else [geom["coordinates"]]):
        for ring in poly:
            for x, y in ring:
                xs.append(x)
                ys.append(y)
    return min(xs), min(ys), max(xs), max(ys)


def resolve_aoi(config: dict) -> dict:
    """Resolve every configured district to a geometry, an area and a bbox.

    Returns a report. ``config`` is the parsed ``config/aoi.yaml``.
    """
    import json

    path = ADM2_LOCAL
    features = json.loads(path.read_text())["features"]
    by_name = {f["properties"].get("shapeName"): f for f in features}

    report = {"districts": {}, "boundary_sha256": sha256_file(path)}

    for entry in config["districts"]:
        slug = entry["slug"]
        names = entry.get("features", [])
        missing = [n for n in names if n not in by_name]
        if missing:
            report["districts"][slug] = {"ok": False, "error": f"features not in the boundary file: {missing}"}
            continue

        polys, parts = [], []
        for n in names:
            geom = by_name[n]["geometry"]
            if geom["type"] == "Polygon":
                polys.append(geom["coordinates"])
            else:
                polys.extend(geom["coordinates"])
            parts.append({"feature": n, "area_km2": round(spherical_area_m2(polygon_rings(geom)) / 1e6, 1)})

        merged = {"type": "MultiPolygon", "coordinates": polys}
        area = spherical_area_m2(polygon_rings(merged)) / 1e6
        expected = entry.get("expected_area_km2")
        dev = ((area - expected) / expected * 100) if expected else None
        ok = (dev is None) or (abs(dev) <= entry.get("area_tolerance_pct", 2.0))

        report["districts"][slug] = {
            "ok": ok,
            "features": names,
            "parts": parts,
            "area_km2": round(area, 1),
            "expected_area_km2": expected,
            "deviation_pct": round(dev, 2) if dev is not None else None,
            "bbox": [round(v, 5) for v in bbox_of(merged)],
            "crs_working": f"EPSG:{WORKING_EPSG}",
            "geometry": merged,
        }
    return report


def write_outputs(report: dict) -> None:
    """Write the AOI GeoJSON, the crosswalk and the resolution report."""
    ensure_dirs()
    a = {
        "type": "FeatureCollection",
        "features": [
            {
                "type": "Feature",
                "properties": {
                    "slug": slug,
                    "features": d["features"],
                    "area_km2": d["area_km2"],
                    "crs_work": f"EPSG:{WORKING_EPSG}",
                    "display_crs": "EPSG:4326",
                },
                "geometry": d["geometry"],
            }
            for slug, d in sorted(report["districts"].items())
            if d.get("ok")
        ],
    }
    import json

    AOI_GEOJSON.write_text(json.dumps(a, indent=1))
    with open(CROSSWALK_CSV, "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(["source_name", "canonical_slug"])
        for src, slug in sorted(NAME_CROSSWALK.items()):
            w.writerow([src, slug])
    slim = {k: {kk: vv for kk, vv in v.items() if kk != "geometry"} for k, v in report["districts"].items()}
    write_json(AOI_REPORT, slim)


def load_aoi(report: dict, slug: str) -> dict | None:
    d = report["districts"].get(slug)
    return d if d and d.get("ok") else None


def load_config() -> dict:
    import yaml

    from ..paths import CONFIG

    return yaml.safe_load((CONFIG / "aoi.yaml").read_text())


def acquire(budget: Budget) -> dict:
    """Fetch the boundary file and resolve every AOI."""
    ensure_dirs()
    _ensure_adm2(budget)
    config = load_config()
    report = resolve_aoi(config)
    write_outputs(report)
    ok = [s for s, d in report["districts"].items() if d.get("ok")]
    bad = {s: d.get("error") or f"area deviation {d.get('deviation_pct')}% (outside tolerance)"
           for s, d in report["districts"].items() if not d.get("ok")}
    return {"resolved": ok, "rejected": bad,
            "areas_km2": {s: report["districts"][s]["area_km2"] for s in ok}}


if __name__ == "__main__":
    import json

    from ..budget import default_budget

    print(json.dumps(acquire(default_budget()), indent=2))
