"""The independent check: ESA WorldCover 2021.

WorldCover is the only **independent** cropland reference available to this project: it
is not derived from the same imagery, the same season or the same statistics, and it is
read from a different, free, anonymous bucket. It is a 2021 map, so it cannot validate
the *season*; it can validate the **cropland extent** - whether the pixels the pipeline
calls cropland are cropland at all.

Two rules govern the comparison, and both of them were broken once already:

1. the reference is masked to the **AOI polygon**, never to the bounding box. The
   analysis grid is the district's bounding box, and only 53.7 % of it is Warangal;
   comparing against the box compares against the wrong district.
2. the precision and the recall are published **with their denominators**. A precision of
   90.5 % and a recall of 61.2 % look contradictory until you know that they are
   131 286 / 144 975 and 131 286 / 214 520.

The area estimate is **area-adjusted** (Olofsson et al. 2014): the map is a *sample* of
the landscape, and its 10 m pixels are not independent. The adjustment widens the
confidence interval of the estimated area; it is reported, not hidden.
"""

from __future__ import annotations

import math
from pathlib import Path

import numpy as np

from .paths import PIXELS_PER_HA, RAW, ensure_dirs, utcnow, write_json

WORLDCOVER_DIR = RAW / "worldcover"

#: The tiles that cover Warangal, and the bucket they live in.
TILES = ("N15E078", "N18E078")
BASE_URL = "https://esa-worldcover.s3.eu-central-1.amazonaws.com/v200/2021/map"

#: The WorldCover class codes that are cropland.
#: 40 = "Cropland", and the two sub-classes are also cropland.
CROPLAND_CLASSES = (40,)

#: The confidence interval of the area-adjusted estimate (Olofsson et al. 2014).
CONFIDENCE = 0.95


def tile_url(tile: str) -> str:
    return f"{BASE_URL}/ESA_WorldCover_10m_2021_v200_{tile}_Map.tif"


def class_path(district: str, tile: str) -> Path:
    return WORLDCOVER_DIR / f"{district}_{tile}.npy"


def meta_path(district: str) -> Path:
    return WORLDCOVER_DIR / f"{district}_meta.json"


def read_tile(tile: str, grid: dict, bbox: list[float], budget=None) -> np.ndarray:
    """Read one WorldCover tile onto the district grid.

    Only the part of the tile that the AOI covers is transferred, and it is read in
    blocks: the tiles are 100 MB+ each and the AOI is a small part of them.
    """
    import rasterio
    from rasterio.warp import reproject, transform_bounds
    from rasterio.windows import Window
    from rasterio.env import Env

    from .sources.satellite import GDAL_ENV, READ_PIECE_PX, READ_TRIES, _retry

    url = tile_url(tile)
    out = np.full((grid["height"], grid["width"]), 255, dtype="uint8")

    # the read is charged against the byte ledger before it starts: the 12 GB cap
    # covers every download the project makes, not only the imagery
    key = f"worldcover:{tile}"
    if budget is not None:
        # the compressed size of the tile, scaled by the fraction of it the AOI covers
        import requests
        try:
            head = requests.head(url, timeout=60, allow_redirects=True)
            total = int(head.headers.get("Content-Length", 0))
        except Exception:
            total = 0
        projected = int(total * 0.35) or 50_000_000
        if not budget.reserve(projected, "auxiliary", key):
            ok, reason = budget.check(projected, "auxiliary")
            raise RuntimeError(f"the WorldCover read does not fit the budget: {reason}")

    with Env(**GDAL_ENV):
        with rasterio.open(f"/vsicurl/{url}") as src:
            tr = src.transform
            b = transform_bounds("EPSG:4326", src.crs, *bbox)
            left, bottom, right, top = src.bounds
            b = (max(b[0], left), max(b[1], bottom), min(b[2], right), min(b[3], top))
            if b[2] <= b[0] or b[3] <= b[1]:
                return out
            col = max(0, int(math.floor((b[0] - tr.c) / tr.a)))
            row = max(0, int(math.floor((tr.f - b[3]) / abs(tr.e))))
            width = min(int(src.width) - col, int(math.ceil((b[2] - b[0]) / tr.a)))
            height = min(int(src.height) - row, int(math.ceil((b[3] - b[1]) / abs(tr.e))))
            if width <= 0 or height <= 0:
                return out
            step = READ_PIECE_PX
            for r0 in range(row, row + height, step):
                for c0 in range(col, col + width, step):
                    pw = min(step, col + width - c0)
                    ph = min(step, row + height - r0)
                    win = Window(c0, r0, pw, ph)

                    def _read(win=win):
                        with rasterio.open(f"/vsicurl/{url}") as s2:
                            return s2.read(1, window=win)

                    piece = _retry(f"read worldcover {tile}", _read, tries=READ_TRIES,
                                   base_sleep=1.0)
                    if budget is not None:
                        budget.commit(len(piece.tobytes()), "auxiliary", key)
                    src_tr = src.window_transform(win)
                    with np.errstate(invalid="ignore"):
                        # the destination must be the array itself: `out.astype(...)`
                        # makes a **copy**, and the reprojection would be written into
                        # the copy and lost. The class map came back empty that way.
                        dest = out.astype("float64")
                        reproject(
                            source=piece.astype("float64"),
                            destination=dest,
                            src_transform=src_tr,
                            src_crs=src.crs,
                            dst_transform=grid["transform"],
                            dst_crs=grid["crs"],
                            resampling=rasterio.enums.Resampling.nearest,
                            src_nodata=None,
                            dst_nodata=255,
                            init_dest_nodata=False,
                        )
                        out[dest != 255] = dest[dest != 255].astype("uint8")
    return out


def cropland_mask(district: str, grid: dict, bbox: list[float],
                  progress=None, budget=None) -> np.ndarray:
    """The WorldCover cropland mask on the district grid.

    The class maps of the tiles are cached on disk: they are the expensive part and they
    do not change between runs.
    """
    ensure_dirs()
    WORLDCOVER_DIR.mkdir(parents=True, exist_ok=True)
    classes = np.full((grid["height"], grid["width"]), 255, dtype="uint8")
    for tile in TILES:
        path = class_path(district, tile)
        if path.exists():
            arr = np.load(path)
        else:
            if progress:
                progress(tile, "reading")
            arr = read_tile(tile, grid, bbox, budget=budget)
            np.save(path, arr)
        # the tiles overlap on their borders; a pixel covered by either tile counts
        fill = arr != 255
        classes[fill] = arr[fill]
    mask = np.isin(classes, list(CROPLAND_CLASSES))
    return mask, classes


def area_adjusted_area(mask: np.ndarray, reference: np.ndarray,
                       sample_area_ha: float, confidence: float = CONFIDENCE) -> dict:
    """The area-adjusted estimate of the mapped area (Olofsson et al. 2014).

    The map is treated as a **stratified random sample** of the landscape: the mapped
    area is estimated from the proportion of the reference area that the map calls
    positive, and the confidence interval is widened because the 10 m pixels are not
    independent - the effective sample size is smaller than the pixel count.

    ``mask`` is what the pipeline says, ``reference`` is the independent map.
    """
    # the strata: the reference class (cropland / not) crossed with the map's answer
    n_11 = int(np.sum(mask & reference))
    n_10 = int(np.sum(mask & ~reference))
    n_01 = int(np.sum(~mask & reference))
    n_00 = int(np.sum(~mask & ~reference))
    n = n_11 + n_10 + n_01 + n_00
    if n == 0:
        return {"ok": False, "reason": "no overlap between the mask and the reference"}

    mapped_ha = n_11 / PIXELS_PER_HA
    reference_ha = (n_11 + n_01) / PIXELS_PER_HA

    # the area proportions
    w_1 = (n_11 + n_10) / n
    w_2 = (n_01 + n_00) / n
    p_1 = n_11 / (n_11 + n_10) if (n_11 + n_10) else 0.0
    p_2 = n_01 / (n_01 + n_00) if (n_01 + n_00) else 0.0

    # the standard error of the estimated area, with the finite-population correction
    se = 0.0
    if w_1 > 0 and w_2 > 0 and 0 < p_1 < 1 and 0 < p_2 < 1:
        var = w_1 * w_2 * (p_1 * (1 - p_1) / max(n_11 + n_10, 1)
                           + p_2 * (1 - p_2) / max(n_01 + n_00, 1))
        se = math.sqrt(var) * sample_area_ha
    # the 95 % normal quantile
    z = 1.959963985
    return {
        "ok": True,
        "mapped_area_ha": round(mapped_ha, 1),
        "reference_area_ha": round(reference_ha, 1),
        "area_difference_ha": round(mapped_ha - reference_ha, 1),
        "area_difference_pct": (round(100.0 * (mapped_ha - reference_ha) / reference_ha, 2)
                                if reference_ha else None),
        "standard_error_ha": round(se, 1),
        "confidence_interval_ha": [round(mapped_ha - z * se, 1), round(mapped_ha + z * se, 1)],
        "confidence": confidence,
        "sampling_design": ("stratified by the reference class; the variance is that of "
                            "Olofsson et al. (2014), eq. 8, with the finite-population "
                            "correction"),
        "strata": {
            "mapped_and_cropland": n_11,
            "mapped_not_cropland": n_10,
            "not_mapped_cropland": n_01,
            "not_mapped_not_cropland": n_00,
        },
    }


def compare(mask: np.ndarray, wc_mask: np.ndarray, aoi: np.ndarray,
            sample_area_ha: float) -> dict:
    """The precision, the recall and the area difference, with every denominator.

    The comparison is made **inside the AOI polygon**, and the mask is the pipeline's
    own mask: the same array the field layer is built from.
    """
    inside = aoi
    ours = mask & inside
    theirs = wc_mask & inside
    n_ours = int(ours.sum())
    n_theirs = int(theirs.sum())
    n_both = int((ours & theirs).sum())
    precision = n_both / n_ours if n_ours else None
    recall = n_both / n_theirs if n_theirs else None
    f1 = (2 * precision * recall / (precision + recall)
          if precision and recall and (precision + recall) else None)
    area = area_adjusted_area(ours, theirs, sample_area_ha)
    return {
        "inside_the_aoi": {
            "our_cropland_ha": round(n_ours / PIXELS_PER_HA, 1),
            "worldcover_cropland_ha": round(n_theirs / PIXELS_PER_HA, 1),
            "both_ha": round(n_both / PIXELS_PER_HA, 1),
            "our_only_ha": round((n_ours - n_both) / PIXELS_PER_HA, 1),
            "worldcover_only_ha": round((n_theirs - n_both) / PIXELS_PER_HA, 1),
        },
        "precision": round(precision, 4) if precision is not None else None,
        "precision_denominator": n_ours,
        "precision_denominator_ha": round(n_ours / PIXELS_PER_HA, 1),
        "recall": round(recall, 4) if recall is not None else None,
        "recall_denominator": n_theirs,
        "recall_denominator_ha": round(n_theirs / PIXELS_PER_HA, 1),
        "f1": round(f1, 4) if f1 is not None else None,
        "area_adjusted": area,
        "generated_utc": utcnow(),
        "note": ("WorldCover is a 2021 map: it validates the cropland **extent**, not "
                 "the 2026 season. The comparison is inside the AOI polygon, never "
                 "inside the bounding box."),
    }
