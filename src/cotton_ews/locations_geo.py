"""The advisory's locations, and where they are.

The advisory names 18 locations with pest observations; the model needs the weather at
each of them, and the weather needs a point. The point is the **area-weighted centroid of
the ERA5 0.25° cells over the district** (the math engine's §2.1), which is not the
geometric centroid - so the district's geometry is clipped to the ERA5 grid, the cells are
weighted by their overlap, and the centroid of those weights is taken.

The district's geometry comes from the geoBoundaries ADM2 file, matched to the advisory's
name through the same crosswalk the labels use. A location with no geometry is reported,
not guessed at.
"""

from __future__ import annotations

import json
import math
from pathlib import Path

from .locations import letters, match_location
from .paths import GEO, RAW

ADM2 = RAW / "geoBoundaries-IND-ADM2.geojson"

#: The ERA5 grid the weather point is computed on.
ERA5_DEG = 0.25


def _crosswalk() -> dict[str, str]:
    path = GEO / "name_crosswalk.csv"
    out: dict[str, str] = {}
    if path.exists():
        import csv

        with open(path, newline="", encoding="utf-8") as fh:
            for row in csv.DictReader(fh):
                out[row["source_name"].strip().lower()] = row["canonical_slug"].strip()
    from .kapas import read_kapas_csv

    for row in read_kapas_csv():
        out.setdefault(row["district_raw"].strip().lower(), row["district_slug"])
    return out


def _adm2_features() -> dict[str, dict]:
    """The ADM2 districts, by their name."""
    if not ADM2.exists():
        return {}
    data = json.loads(ADM2.read_text())
    out = {}
    for f in data.get("features", []):
        name = f.get("properties", {}).get("shapeName")
        if name:
            out[name] = f
    return out


def _rings(geom: dict):
    """The exterior rings of a geometry."""
    if not geom:
        return []
    if geom.get("type") == "Polygon":
        return [geom["coordinates"][0]]
    if geom.get("type") == "MultiPolygon":
        return [poly[0] for poly in geom["coordinates"]]
    return []


def area_weighted_centroid(geom: dict) -> tuple[float, float] | None:
    """The area-weighted centroid of a district, on the ERA5 grid.

    The district is clipped to the 0.25° grid, each cell is weighted by the area it
    shares with the district, and the centroid of those weights is the point.
    """
    rings = _rings(geom)
    if not rings:
        return None
    lons, lats = [], []
    for ring in rings:
        for pt in ring:
            lons.append(pt[0])
            lats.append(pt[1])
    lon0, lon1 = min(lons), max(lons)
    lat0, lat1 = min(lats), max(lats)
    # the ERA5 cells the district touches
    c0 = math.floor(lon0 / ERA5_DEG)
    c1 = math.floor(lon1 / ERA5_DEG)
    r0 = math.floor(lat0 / ERA5_DEG)
    r1 = math.floor(lat1 / ERA5_DEG)
    if (c1 - c0 + 1) * (r1 - r0 + 1) > 40000:
        return None

    weights = {}
    for ci in range(c0, c1 + 1):
        for ri in range(r0, r1 + 1):
            lon_a, lon_b = ci * ERA5_DEG, (ci + 1) * ERA5_DEG
            lat_a, lat_b = ri * ERA5_DEG, (ri + 1) * ERA5_DEG
            overlap = _cell_overlap(rings, lon_a, lon_b, lat_a, lat_b)
            if overlap > 0:
                weights[(ci, ri)] = overlap
    if not weights:
        return None
    total = sum(weights.values())
    lon = sum((k[0] + 0.5) * ERA5_DEG * w for k, w in weights.items()) / total
    lat = sum((k[1] + 0.5) * ERA5_DEG * w for k, w in weights.items()) / total
    return (lat, lon)


def _cell_overlap(rings, lon_a, lon_b, lat_a, lat_b, steps: int = 8):
    """The area of a cell that the district covers, by sampling."""
    hits = 0
    total = 0
    for i in range(steps):
        lat = lat_a + (lat_b - lat_a) * (i + 0.5) / steps
        for j in range(steps):
            lon = lon_a + (lon_b - lon_a) * (j + 0.5) / steps
            total += 1
            if _inside(rings, lon, lat):
                hits += 1
    return hits / total if total else 0.0


def _inside(rings, lon: float, lat: float) -> bool:
    """Whether a point is inside the district's rings (even-odd rule)."""
    inside = False
    for ring in rings:
        n = len(ring)
        for i in range(n - 1):
            x0, y0 = ring[i][0], ring[i][1]
            x1, y1 = ring[i + 1][0], ring[i + 1][1]
            if (y0 > lat) != (y1 > lat):
                x = x0 + (lat - y0) * (x1 - x0) / (y1 - y0)
                if x > lon:
                    inside = not inside
    return inside


def location_points(names: list[str]) -> tuple[dict[str, tuple[float, float]], list[dict]]:
    """The weather point of every named location.

    Returns ``(points, unresolved)`` where ``points`` maps the location's name to its
    ``(lat, lon)`` and ``unresolved`` lists the names with no geometry.
    """
    features = _adm2_features()
    # the crosswalk is **normalised** the same way the matcher normalises: the source
    # names carry spaces and brackets ("warangal (r)"), and the lookup must not.
    crosswalk = {letters(k): v for k, v in _crosswalk().items()}
    by_letters = {letters(name): name for name in features}
    # the ADM2 feature of each canonical slug: the advisory's "Warangal" is the ADM2's
    # "Warangal (R)", and only the crosswalk knows that
    by_slug = {}
    for candidate in features:
        slug = crosswalk.get(letters(candidate))
        if slug:
            by_slug.setdefault(slug, candidate)
    points: dict[str, tuple[float, float]] = {}
    unresolved: list[dict] = []
    for name in names:
        canonical = by_letters.get(letters(name))
        if canonical is None:
            slug, _ = match_location(name, crosswalk)
            canonical = by_slug.get(slug) if slug else None
        if canonical is None:
            unresolved.append({"name": name, "reason": "no ADM2 geometry for this name"})
            continue
        centre = area_weighted_centroid(features[canonical]["geometry"])
        if centre is None:
            unresolved.append({"name": name, "reason": "the geometry could not be reduced"})
            continue
        points[name] = centre
    return points, unresolved


if __name__ == "__main__":
    import json

    print(json.dumps(location_points(["Akola", "Nanded", "Warangal", "Adilabad"])[0], indent=2))
