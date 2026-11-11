"""The AOI polygon as a raster mask on the analysis grid.

**Why this module exists.** The analysis grid is the AOI's *bounding box* in the working
CRS: for Warangal that is 78,960 x 71,880 m = **567,564 ha**, while the district polygon
is **321,450 ha** and fills only 56.6 % of its own box (the district is elongated). A mask
computed over the grid therefore contains a large area of the neighbouring districts.

Measured on the 2026 Warangal composites:

* the delineated mask covers 266,899 ha of the grid;
* only **144,975 ha** of it lies inside the district.

Two independently derived numbers agree on that: the polygon occupies 304,729/567,564 =
**53.7 %** of the grid, and 144,975/266,899 = **54.3 %** of the mask falls inside it.

This matters because the district's official crop areas are *district* figures. Comparing
an unclipped mask against them is a category error: it made the reconciliation read
"+260 % vs official cotton" when the clipped, correct figure is "+95.6 % vs cotton" and
**"-37.7 % vs total cropped area"** - i.e. the layer *under*-maps the district's cropland.

So the polygon is a **first-class input**: every area statistic, every component and every
published geometry is clipped to it.

The mask is cached under ``data/raw/mask/`` and invalidated by a hash of the grid and the
AOI geometry, so a changed grid or a changed polygon cannot silently reuse a stale mask.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import numpy as np

from .paths import (
    AOI_MASK_DIR,
    GEO,
    RAW,
    WORKING_EPSG,
    ensure_dirs,
    read_json,
)

#: The AOI resolution report written by the ``geo`` stage.
AOI_RESOLUTION = RAW / "aoi_resolution.json"
#: The AOI geometry, one feature per district.
AOI_GEOJSON = GEO / "aoi.geojson"


class AoiUnavailable(RuntimeError):
    """The AOI polygon could not be resolved, so nothing can be clipped to it."""


def _resolution(district: str) -> dict:
    report = read_json(AOI_RESOLUTION, {}) or {}
    entry = report.get(district)
    if not entry or not entry.get("bbox"):
        raise AoiUnavailable(
            f"no AOI resolution for '{district}' - run `make geo` first "
            f"({AOI_RESOLUTION} is missing or has no bbox)"
        )
    return entry


def grid_for(district: str) -> dict:
    """The analysis grid for a district - the same grid the composites are written on.

    This delegates to the satellite module so that there is exactly **one** definition of
    the grid in the codebase; a second copy would eventually drift.
    """
    from .sources.satellite import district_grid

    entry = _resolution(district)
    return district_grid(entry["bbox"], epsg=WORKING_EPSG)


def _district_geometries(district: str) -> list[dict]:
    """The district's AOI geometry, in the working CRS."""
    from rasterio.warp import transform_geom

    collection = read_json(AOI_GEOJSON, {}) or {}
    features = [
        f for f in collection.get("features", [])
        if (f.get("properties") or {}).get("slug") == district
    ]
    if not features:
        raise AoiUnavailable(f"no AOI feature for '{district}' in {AOI_GEOJSON}")
    out = []
    for f in features:
        geom = f.get("geometry") or {}
        if not geom.get("coordinates"):
            continue
        out.append(transform_geom("EPSG:4326", f"EPSG:{WORKING_EPSG}", geom))
    if not out:
        raise AoiUnavailable(f"the AOI feature for '{district}' has no geometry")
    return out


def _fingerprint(district: str, grid: dict) -> str:
    """A hash of everything the cached mask depends on."""
    h = hashlib.sha256()
    h.update(district.encode())
    h.update(f"{grid['width']}x{grid['height']}".encode())
    h.update(repr([round(v, 3) for v in grid["bounds"]]).encode())
    collection = read_json(AOI_GEOJSON, {}) or {}
    for f in collection.get("features", []):
        if (f.get("properties") or {}).get("slug") == district:
            h.update(json.dumps(f.get("geometry"), sort_keys=True).encode())
    return h.hexdigest()[:16]


def mask_path(district: str) -> Path:
    return AOI_MASK_DIR / f"aoi_{district}.npz"


def aoi_mask(district: str, rebuild: bool = False) -> np.ndarray:
    """The AOI polygon as a boolean mask on the district's analysis grid.

    Cached in ``data/raw/mask/aoi_<district>.npz`` and invalidated by a fingerprint of the
    grid and the geometry.
    """
    from rasterio.features import rasterize

    ensure_dirs()
    grid = grid_for(district)
    fingerprint = _fingerprint(district, grid)
    path = mask_path(district)

    if not rebuild and path.exists():
        try:
            z = np.load(path)
            if str(z["fingerprint"]) == fingerprint:
                return z["mask"].astype(bool)
        except Exception:
            pass

    geoms = _district_geometries(district)
    raster = rasterize(
        [(g, 1) for g in geoms],
        out_shape=(grid["height"], grid["width"]),
        transform=grid["transform"],
        fill=0,
        dtype="uint8",
        all_touched=False,
    )
    mask = raster.astype(bool)
    np.savez_compressed(path, mask=mask, fingerprint=fingerprint)
    return mask


def aoi_area_ha(district: str) -> float:
    """The AOI polygon's area on the analysis grid, in hectares."""
    from .paths import PIXELS_PER_HA

    return float(aoi_mask(district).sum()) / float(PIXELS_PER_HA)


def aoi_geometry(district: str) -> dict:
    """The AOI geometry in display CRS, for publishing alongside the layer."""
    return {"type": "GeometryCollection",
            "geometries": _district_geometries(district)}
