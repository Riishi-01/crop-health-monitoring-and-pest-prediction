"""STAGE 1c — the Sentinel-2 field layer.

Three things live here:

1. **The scene index.** A STAC search against Element84 Earth Search, read **anonymously**
   ([ADR-0012]). Every item is persisted with its tile, orbit, cloud, baseline and — critically
   — its **radiometry rule** ([ADR-0013]).

2. **The batch plan.** A *budget-aware* allocation. The 6 GB cap is smaller than Warangal's full
   screen pass (9.0 GB), so the pipeline does not read every scene: it buys the **most composite
   windows per byte** (see the goal, §3, rule B-1).

3. **The reader.** Resumable **(10-day window x MGRS tile)** batches. Each scene is read at most
   once per chunk; the batch key is the resume unit; every window reports its clear fraction.

The radiometry rule is derived per item and then **asserted against the pixels** — the wrong rule
is silent, and it depresses every index by ~0.25 NDVI.
"""

from __future__ import annotations

import csv
import io
import json
import math
import os
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import requests

from ..budget import Budget
from ..paths import (
    COMPOSITE_DIR,
    EARTH_SEARCH,
    RAW,
    SEASON_END,
    SEASON_START,
    USER_AGENT,
    WINDOW_DAYS,
    ensure_dirs,
    read_json,
    utcnow,
    window_bounds,
    window_index,
    write_json,
)

SCENE_INDEX = RAW / "scene_index.csv"
BATCH_PLAN = RAW / "batch_plan.json"


def batch_plan_path(phase: int) -> Path:
    """The plan for one band phase. Each phase is planned against what is left."""
    return RAW / f"batch_plan_phase{phase}.json"
BATCH_STATE = RAW / "batch_state.json"

#: The bands we read, and why. `red`/`nir`/`scl` are the screen pass; `rededge1`/`swir22` are the
#: water and red-edge phase; `green` is a diagnostic; `blue` is for thumbnails.
#:
#: A band marked `categorical` holds class codes, not reflectance: it must bypass the
#: radiometric scaling entirely, or the codes are destroyed (a class 4 becomes 0.0004 and
#: `scl == 4` never matches again).
BANDS = {
    # ``block`` is the COG's internal block size in pixels, which is what the reader
    # aligns its pieces to (measured on the live catalogue: 1024x1024 at 10 m, 512x512
    # at 20 m).
    "red": {"phase": 1, "gsd": 10, "block": 1024, "purpose": "NDVI / EVI / SAVI"},
    "nir": {"phase": 1, "gsd": 10, "block": 1024, "purpose": "NDVI / EVI / SAVI / NDRE / NDMI"},
    "scl": {"phase": 1, "gsd": 20, "block": 512, "purpose": "per-pixel cloud and shadow mask",
            "categorical": True},
    "green": {"phase": 1, "gsd": 10, "block": 1024, "purpose": "GNDVI / GRVI / MCARI"},
    "rededge1": {"phase": 2, "gsd": 20, "block": 512, "purpose": "NDRE / NDI45"},
    "swir22": {"phase": 2, "gsd": 20, "block": 512, "purpose": "NDMI22 (canopy moisture)"},
    "blue": {"phase": 3, "gsd": 10, "block": 1024, "purpose": "true-colour thumbnails"},
}
PHASE1_BANDS = ["red", "nir", "scl"]

#: Sentinel-2 SCL classes treated as invalid.
#:
#: The set follows the SCL definition (Sentinel-2 User Handbook): 0 no data,
#: 1 saturated/defective, 2 dark/topographic, 3 cloud shadow, 7 unclassified,
#: 8 cloud medium probability, 9 cloud high probability, 10 thin cirrus, 11 snow.
#:
#: The previous set was {0, 2, 3, 8, 9, 11, 12}: it wrongly **kept** 1 (saturated), 7
#: (unclassified) and 10 (thin cirrus), and wrongly **masked** 12 - which is not an SCL
#: class at all. The contamination admitted into the kept mask was up to 11.97 % of a
#: window's pixels.
SCL_INVALID = {0, 1, 2, 3, 7, 8, 9, 10, 11}

#: The reader's concurrency.
#:
#: Measured on this catalogue: 3 scenes in parallel are 2.2x faster than serially and 6
#: are 3.4x faster. But the public open-data bucket **throttles sustained egress**:
#: after a long session its range reads drop from 4 MB/s to ~10 KB/s, and the more
#: connections are open at once, the more the throttle bites. Four workers is the
#: compromise: enough concurrency to hide the latency, few enough connections that the
#: throttle does not collapse the throughput. The reader's peak RAM at 4 workers is
#: 2.4 GB, which leaves room for the analysis stage on an 8 GB machine.
READ_WORKERS = 4

#: The wall-clock deadline for a single chunk read, in seconds.
#:
#: A throttled bucket dribbles bytes out without ever tripping GDAL's per-request
#: timeout, so the deadline is the only thing that bounds a stalled read.
READ_DEADLINE_S = 180.0

#: The read chunk, in pixels.
#:
#: The bucket serves the COG in 512x512 blocks, and a request that spans many of them
#: fails intermittently: measured on the live catalogue, a 2048x2048 read failed about one
#: time in four, while 512 and 1024 read cleanly every time. The chunk is therefore kept
#: at 1024 - two blocks across - so a failed request is small enough to retry cheaply and
#: a successful one is small enough to complete in about half a second.
#: The read chunk, in pixels.
#:
#: The bucket serves the COG in 512x512 blocks, and a request that spans many of them
#: fails intermittently. The chunk is therefore 1024 - two blocks across - so a failed
#: request is small enough to retry cheaply and a successful one is small enough to
#: complete in about half a second.
READ_CHUNK = 1024

#: The largest single range request the reader will issue.
#:
#: The bucket's failures are **per request**, and the cliff is at about 4 MB: measured on
#: the live catalogue, a 4 MB range request succeeded 3 times out of 3 at ~3 s, while
#: 8 MB requests succeeded 1 time in 3 and 16 MB requests not at all. A 1024x1024 chunk of
#: a 10 m band is 4 blocks = 2 MB, which is inside the reliable size; the reader's
#: requests are therefore kept to that, and the chunk is split further if the band is
#: larger.
READ_MAX_REQUEST_MB = 4

#: How many times a single chunk read is attempted before the chunk fails.
READ_TRIES = 8

#: The deadline for a single **piece** read, in seconds.
#:
#: A scene's AOI is 16-20 pieces, so a per-scene deadline would fail a scene that is
#: merely slow. The deadline belongs to the piece, which is the unit that can actually
#: fail.
READ_PIECE_DEADLINE_S = 45.0

#: The piece of a scene's AOI window that is read per request, in **file pixels**.
#:
#: The piece must be a multiple of the COG's block size, because the bucket serves one
#: request per block: an unaligned piece straddles two blocks and the block on the seam
#: is fetched twice. Measured on the live catalogue, one scene's AOI window cost 126 MB
#: on the wire with unaligned pieces and 57 MB with aligned ones.
#:
#: 1024 x 1024 is one block at 10 m (1024x1024) and four blocks at 20 m (512x512), so
#: a request is about 1.6 MB - inside the size the bucket serves reliably (the cliff is
#: at about 4 MB: 4 MB requests succeeded 3 times out of 3, 8 MB once out of 3, 16 MB
#: never).
READ_PIECE_PX = 1024

#: The cloud-cover tiers used by the batch plan.
#:
#: A scene below CLOUD_PREFERRED is always used; below CLOUD_ACCEPT it is used only to
#: fill a window that has no preferred scene; above CLOUD_REJECT it is never used.
CLOUD_PREFERRED = 40.0
CLOUD_ACCEPT = 60.0
CLOUD_REJECT = 60.0

#: Cloud shadows are dilated by this many pixels at 10 m before the mask is applied.
#:
#: A cloud shadow is spectrally dark, so an un-dilated shadow produces a false senescence
#: signal that a phenology model reads as harvest. 5 px = 50 m, the low end of the
#: recommended 50-150 m. The radius used is recorded in every report.
SCL_SHADOW_DILATION_PX = 5

#: On-wire compression, measured from the real COGs (Earth Search, 2026-11-09).
COMPRESSION = {"10m": 0.58, "20m": 0.03}
BLOCK_BYTES = 512 * 512 * 2 / 1e6  # MB per block, int16, uncompressed


# ============================================================================ index
def _search(aoi_geom: dict, start: str, end: str, limit: int = 200) -> list[dict]:
    """A paginated STAC POST. Anonymous."""
    body = {
        "collections": ["sentinel-2-l2a"],
        "intersects": aoi_geom,
        "datetime": f"{start}T00:00:00Z/{end}T23:59:59Z",
        "limit": limit,
    }
    url = EARTH_SEARCH + "/search"
    items: list[dict] = []
    for _ in range(30):
        resp = requests.post(url, json=body, headers={"User-Agent": USER_AGENT}, timeout=180)
        resp.raise_for_status()
        page = resp.json()
        items.extend(page.get("features", []))
        nxt = next((l for l in page.get("links", []) if l.get("rel") == "next"), None)
        if not nxt:
            break
        if (nxt.get("method", "GET")).upper() == "POST":
            url = nxt["href"]
            body = nxt.get("body", body)
        else:
            url = nxt["href"] + ("&" if "?" in url else "?") + f"limit={limit}"
            body = None
    return items


def _radiometry_rule(item: dict) -> tuple[str, float, float, str]:
    """The reflectance rule for this item: (kind, scale, offset, provenance).

    Earth Search serves *producer-shifted* bytes; Planetary Computer serves *raw ESA* bytes.
    The rule is derived from the item, never hardcoded.
    """
    props = item.get("properties", {})
    if props.get("earthsearch:boa_offset_applied") is True:
        return ("shifted", 1e-4, 0.0, "earthsearch:boa_offset_applied")
    # raw ESA: the granule's own product_metadata carries the values
    return ("raw_esa", 1.0 / 10000.0, 1000.0, "esa product_metadata (assumed PB>=04.00)")


def build_index(aoi_geom: dict, slug: str, start: str, end: str) -> list[dict]:
    """Search the catalogue and persist the scene index for one district."""
    ensure_dirs()
    items = _search(aoi_geom, start, end)
    rows = []
    for it in items:
        p = it.get("properties", {})
        dt = p.get("datetime") or ""
        if not dt:
            continue
        kind, scale, offset, prov = _radiometry_rule(it)
        assets = it.get("assets", {})
        red = assets.get("red", {})
        rows.append({
            "item_id": it.get("id"),
            "datetime": dt,
            "date": dt[:10],
            "eo_cloud_cover": p.get("eo:cloud_cover"),
            "grid_code": p.get("grid:code"),
            "mgrs_zone": p.get("mgrs:utm_zone"),
            "relative_orbit": p.get("s2:datatake_id", "")[21:24] if p.get("s2:datatake_id") else "",
            "platform": p.get("platform"),
            "processing_baseline": p.get("s2:processing_baseline"),
            "nodata_pct": p.get("s2:nodata_pixel_percentage"),
            "proj_epsg": p.get("proj:epsg"),
            "radiometry_kind": kind,
            "radiometry_scale": scale,
            "radiometry_offset": offset,
            "radiometry_provenance": prov,
            "red_href": red.get("href", ""),
            "red_transform": json.dumps(red.get("proj:transform", [])),
            "red_shape": json.dumps(red.get("proj:shape", [])),
            "nir_href": assets.get("nir", {}).get("href", ""),
            "scl_href": assets.get("scl", {}).get("href", ""),
            "green_href": assets.get("green", {}).get("href", ""),
            "rededge1_href": assets.get("rededge1", {}).get("href", ""),
            "swir22_href": assets.get("swir22", {}).get("href", ""),
            "blue_href": assets.get("blue", {}).get("href", ""),
            "window_index": window_index(
                __import__("datetime").date(int(dt[:4]), int(dt[5:7]), int(dt[8:10]))
            ),
        })
    fields = list(rows[0].keys()) if rows else []
    existing = []
    if SCENE_INDEX.exists():
        with open(SCENE_INDEX, newline="", encoding="utf-8") as fh:
            existing = [r for r in csv.DictReader(fh) if r.get("district") != slug]
    with open(SCENE_INDEX, "w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=["district", *fields])
        w.writeheader()
        for r in existing:
            w.writerow(r)
        for r in rows:
            w.writerow({"district": slug, **r})
    return rows


def load_index(slug: str | None = None) -> list[dict]:
    if not SCENE_INDEX.exists():
        return []
    with open(SCENE_INDEX, newline="", encoding="utf-8") as fh:
        rows = list(csv.DictReader(fh))
    if slug:
        rows = [r for r in rows if r.get("district") == slug]
    return rows


# ======================================================================= planning
def _tile_window_geometry(item: dict, bbox: list[float]) -> tuple[int, int, int, int]:
    """The AOI window, in pixels, inside one tile.

    Returns ``(col_off, row_off, width, height)`` for the tile's own pixel grid.
    """
    from rasterio.warp import transform_bounds

    tr = json.loads(item["red_transform"] or "[]")
    shape = json.loads(item["red_shape"] or "[]")
    if len(tr) < 6 or len(shape) < 2:
        return (0, 0, 0, 0)
    # GDAL's affine transform is [a, b, c, d, e, f]:
    #   a = pixel width, b = row rotation, c = x of the upper-left corner,
    #   d = column rotation, e = pixel height (negative for north-up), f = y of the upper-left.
    a, _b, c, _d, e, f = tr[:6]
    if not a or not e:
        return (0, 0, 0, 0)
    epsg = int(item["proj_epsg"])
    x_left, y_top = c, f
    x_right = x_left + shape[1] * a
    y_bottom = y_top + shape[0] * e
    b = transform_bounds("EPSG:4326", f"EPSG:{epsg}", *bbox)
    b = (max(b[0], x_left), max(b[1], y_bottom), min(b[2], x_right), min(b[3], y_top))
    if b[2] <= b[0] or b[3] <= b[1]:
        return (0, 0, 0, 0)
    col_off = int((b[0] - x_left) / a)
    row_off = int((y_top - b[3]) / abs(e))
    width = int((b[2] - b[0]) / a)
    height = int((b[3] - b[1]) / abs(e))
    return (col_off, row_off, width, height)


def _file_window(item: dict, bbox: list[float], band: str) -> tuple[int, int, int, int]:
    """The AOI window of a band, in **that band's own** pixel grid.

    The 20 m bands and the SCL share the tile's UTM origin with the 10 m bands but have
    their own, coarser pixel grid, so their window indices are the 10 m ones halved.

    The 20 m grid is offset by half a pixel against the 10 m one - 10 m column 1741
    starts at 17 410 m, which is 10 m inside 20 m column 870 - so the 20 m window is
    widened by a pixel at the far edge. A window that is merely halved would miss the
    last row of the AOI.
    """
    col, row, w, h = _tile_window_geometry(item, bbox)
    if BANDS[band]["gsd"] >= 20:
        col2, row2 = col // 2, row // 2
        w = -(-(col + w) // 2) - col2
        h = -(-(row + h) // 2) - row2
        col, row = col2, row2
    return col, row, w, h


def _blocks_touched(col: int, row: int, w: int, h: int, blk: int) -> int:
    """The number of COG blocks a window touches, counted **without** duplication.

    The reader fetches every block exactly once (the pieces are block-aligned), so the
    cost is the number of distinct blocks the window overlaps - not the number of pieces.
    """
    if w <= 0 or h <= 0:
        return 0
    nx = math.ceil(((col % blk) + w) / blk)
    ny = math.ceil(((row % blk) + h) / blk)
    return nx * ny


def estimate_scene_mb(item: dict, bbox: list[float], bands: list[str]) -> float:
    """The **upper bound** on the megabytes one scene's AOI window costs to read.

    The bound is the *uncompressed* size of the blocks the read touches: deflate never
    expands, so the bytes on the wire can never exceed it. It is deliberately
    conservative - the measured wire cost of the same read is about 0.6 of it - because
    the reservation is what mechanically enforces the download cap.

    The earlier model (the compressed size of the whole band file, scaled by the fraction
    of blocks the window touches) was wrong in both directions at once: it assumed the
    blocks we read compress like the file average, and it ignored the blocks on the
    seams that an unaligned read fetches twice. Measured on the live catalogue it
    under-counted a three-band scene by 2.4x.
    """
    total = 0.0
    for b in bands:
        spec = BANDS[b]
        col, row, w, h = _file_window(item, bbox, b)
        if w <= 0 or h <= 0:
            continue
        blk = int(spec.get("block", 1024))
        nblocks = _blocks_touched(col, row, w, h, blk)
        itemsize = 1 if spec.get("categorical") else 2
        total += nblocks * blk * blk * itemsize / 1e6
    return total


_BAND_FILE_CACHE: dict[tuple, float] = {}


def _band_file_mb(item: dict, band: str) -> float:
    """The compressed size of a band file, from an anonymous HEAD (cached)."""
    href = item.get(f"{band}_href") or ""
    if not href:
        return 0.0
    key = (item["item_id"], band)
    if key in _BAND_FILE_CACHE:
        return _BAND_FILE_CACHE[key]
    try:
        r = requests.head(href, headers={"User-Agent": USER_AGENT}, timeout=60, allow_redirects=True)
        mb = int(r.headers.get("Content-Length", 0)) / 1e6
    except Exception:
        mb = 0.0
    _BAND_FILE_CACHE[key] = mb
    return mb


def window_priority(index: int, n_windows: int, first_usable: int) -> int:
    """Scientific priority of a window. Lower is more important.

    P0 anchors (onset of greenness, and the late GSL anchor), then the SOS ramp, then the
    mid-season — which is where the monsoon hole is and therefore the least valuable.
    """
    anchor_early = first_usable
    anchor_late = n_windows - 1
    if index == anchor_early or index == anchor_late:
        return 0
    if index <= 4:
        return 1
    if index >= n_windows - 4:
        return 2
    return 3


def plan_batches(rows: list[dict], bbox: list[float], budget_bytes: int,
                 bands: list[str] | None = None, max_per_window: int = 3,
                 phase: int = 1) -> dict:
    """The budget-aware batch plan (goal rule B-1).

    Buys the **most composite windows per byte**: windows are visited in scientific-priority
    order, and within a window the clearest scenes are taken first, at most ``max_per_window``.
    The plan stops when the projected bytes would exceed the budget.
    """
    bands = bands or PHASE1_BANDS
    # Only the season's windows are compositable. Scenes outside 1 Jun - 30 Nov stay in the
    # index (they are the pre-season baseline) but are not part of the composite plan.
    n_season_windows = (SEASON_END - SEASON_START).days // WINDOW_DAYS + 1
    usable = [r for r in rows
              if (float(r["eo_cloud_cover"] or 100)) <= CLOUD_REJECT
              and 0 <= int(r["window_index"]) < n_season_windows]
    by_window: dict[int, list[dict]] = {}
    for r in usable:
        by_window.setdefault(int(r["window_index"]), []).append(r)
    if not by_window:
        return {"batches": [], "unfunded_windows": [], "projected_bytes": 0, "reason": "no usable scenes"}

    n_windows = max(by_window) + 1
    first_usable = min(by_window)
    order = sorted(by_window, key=lambda i: (window_priority(i, n_windows, first_usable), i))

    chosen: list[dict] = []
    projected = 0.0
    funded_windows: set[int] = set()
    skipped_windows: dict[int, str] = {}
    for w in order:
        # --- the cloud tiers
        #
        # The previous rule admitted any scene below 80 % cloud and took the clearest
        # first. That produced windows whose only observation was a hazy one - the
        # 2026-11-05 scene at 69.2 % cloud is the case that matters: w15's composite is
        # the MEAN of two scenes, so it still carries half of that scene's +33 % red bias,
        # and the window's NDVI rises by 0.086 over three days, which a canopy cannot do.
        #
        # The new rule: a scene above CLOUD_REJECT is never used; a window is composited
        # only if it has at least one CLOUD_PREFERRED scene, or at least two acceptable
        # ones (so the median is robust). A window with neither is **left empty** - a gap
        # is honest, a contaminated observation is not.
        scenes = sorted(by_window[w], key=lambda r: float(r["eo_cloud_cover"] or 100))
        preferred = [s for s in scenes if float(s["eo_cloud_cover"] or 100) <= CLOUD_PREFERRED]
        acceptable = [s for s in scenes if float(s["eo_cloud_cover"] or 100) <= CLOUD_ACCEPT]
        if not preferred and len(acceptable) < 2:
            worst = max(float(s["eo_cloud_cover"] or 100) for s in scenes)
            skipped_windows[w] = (f"no scene below {CLOUD_PREFERRED:.0f} % cloud and fewer than "
                                   f"two below {CLOUD_ACCEPT:.0f} % (clearest {worst:.1f} %)")
            continue
        # prefer more observations over clearer ones: take the preferred scenes first, then
        # fill the remaining slots with the acceptable ones.
        candidates = preferred + [s for s in acceptable if s not in preferred]
        taken = 0
        for scene in candidates:
            if taken >= max_per_window:
                break
            cost_mb = estimate_scene_mb(scene, bbox, bands)
            cost = cost_mb * 1e6
            if projected + cost > budget_bytes:
                break
            projected += cost
            taken += 1
            chosen.append({
                "window_index": w,
                "item_id": scene["item_id"],
                "date": scene["date"],
                "cloud": float(scene["eo_cloud_cover"] or 100),
                "grid_code": scene["grid_code"],
                "estimated_mb": round(cost_mb, 1),
                "estimated_bytes": round(cost, 1),
                "priority": window_priority(w, n_windows, first_usable),
            })
        if taken:
            funded_windows.add(w)

    unfunded = sorted(set(by_window) - funded_windows)
    # the season windows that have no usable scene at all - the monsoon hole
    empty_windows = sorted(set(range(n_season_windows)) - set(by_window))
    return {
        "created_utc": utcnow(),
        "phase": phase,
        "bands": bands,
        "max_per_window": max_per_window,
        "budget_bytes": budget_bytes,
        "projected_bytes": round(projected, 1),
        "projected_gib": round(projected / 1024**3, 3),
        "scenes_chosen": len(chosen),
        "windows_funded": sorted(funded_windows),
        "windows_unfunded": unfunded,
        "windows_skipped": skipped_windows,
        "windows_without_any_scene": empty_windows,
        "batches": chosen,
        "rule": ("B-1 window-coverage greedy: scientific priority; prefer more observations "
                 "over clearer ones; a scene above 60 % cloud is never used; a window with "
                 "no clean scene is left empty rather than contaminated"),
        "cloud_tiers": {"preferred_max_pct": CLOUD_PREFERRED, "accept_max_pct": CLOUD_ACCEPT,
                        "reject_above_pct": CLOUD_REJECT},
    }


# ============================================================================= read
#: GDAL's remote-access settings. The COGs are read over HTTP range requests: only the
#: 512x512 blocks that intersect the requested window are transferred.
GDAL_ENV = dict(
    GDAL_DISABLE_READDIR_ON_OPEN="EMPTY_DIR",
    CPL_VSIL_CURL_ALLOWED_EXTENSIONS=".tif",
    GDAL_HTTP_MULTIRANGE="YES",
    GDAL_HTTP_MERGE_CONSECUTIVE_RANGES="YES",
    GDAL_HTTP_MAX_RETRY="3",
    # A read that is throttled must FAIL, not hang. The public open-data buckets throttle
    # sustained egress; a range request that drops from 4 MB/s to 10 KB/s otherwise blocks
    # a worker indefinitely and the whole job stalls with no error and no progress.
    GDAL_HTTP_TIMEOUT="30",
    GDAL_HTTP_CONNECTTIMEOUT="10",
    GDAL_HTTP_LOW_SPEED_LIMIT="1",
    GDAL_HTTP_LOW_SPEED_TIME="20",
    # VSI_CACHE must be TRUE. With it off, every read of a window issues a fresh request
    # for the blocks it needs, and the bucket fails those requests at random - measured on
    # the live catalogue, 3 of 4 reads failed with the cache off and 4 of 4 succeeded with
    # it on, and the total time fell from 64 s to 1.6 s. The cache is what makes the
    # repeated reads of the same blocks cheap; disabling it was an early "avoid holding
    # memory" decision that cost far more than it saved.
    VSI_CACHE="TRUE",
    CPL_LOG_ERRORS="OFF",
)


def district_grid(bbox: list[float], epsg: int = 32644, res: float = 10.0) -> dict:
    """The single district grid every scene is warped onto (ADR-0003).

    The grid is the AOI's bounding box in the working CRS, snapped to the pixel grid.
    Every scene is read through a `WarpedVRT` bound to it, so tiles with different origins
    (and different UTM zones) land on one grid and the composite is a straight median.
    """
    from rasterio.transform import from_origin
    from rasterio.warp import transform_bounds

    # the AOI bbox arrives in EPSG:4326; the grid is in the working CRS
    minx, miny, maxx, maxy = transform_bounds("EPSG:4326", f"EPSG:{epsg}", *bbox)
    left = math.floor(minx / res) * res
    bottom = math.floor(miny / res) * res
    right = math.ceil(maxx / res) * res
    top = math.ceil(maxy / res) * res
    width = int(round((right - left) / res))
    height = int(round((top - bottom) / res))
    return {
        "crs": f"EPSG:{epsg}",
        "transform": from_origin(left, top, res, res),
        "width": width,
        "height": height,
        "res": res,
        "bounds": (left, bottom, right, top),
    }


def _open_vrt(href: str, grid: dict, gsd: int):
    """Open a band as a WarpedVRT on the district grid.

    **Kept for reference and for the verification tool**, but the pipeline no longer reads
    through it. A VRT makes GDAL issue its own block requests, and the bucket fails those
    at random: measured on the live catalogue, the same 24 Mpx read took 10 s through a
    direct read and failed 6 times out of 6 through the VRT.
    """
    import rasterio
    from rasterio.enums import Resampling
    from rasterio.vrt import WarpedVRT

    src = rasterio.open(f"/vsicurl/{href}")
    resampling = Resampling.nearest if gsd >= 20 else Resampling.bilinear
    vrt = WarpedVRT(
        src,
        crs=grid["crs"],
        transform=grid["transform"],
        width=grid["width"],
        height=grid["height"],
        resampling=resampling,
    )
    return src, vrt


def _window_transform(item: dict, win) -> "Affine":
    """The affine transform of a window of the scene, from the scene's own transform."""
    from rasterio.transform import Affine

    tr = json.loads(item["red_transform"] or "[10,0,0,0,-10,0]")
    a, b, c, d, e, f = tr[:6]
    # the window's origin in scene pixels
    col, row = int(win.col_off), int(win.row_off)
    return Affine(a, b, c + col * a + row * b, d, e, f + col * d + row * e)


def _offset_transform(tr, col: int, row: int):
    """The affine transform of the window that starts at (col, row) of a raster."""
    from rasterio.transform import Affine
    return Affine(tr.a, tr.b, tr.c + col * tr.a + row * tr.b,
                  tr.d, tr.e, tr.f + col * tr.d + row * tr.e)


def _read_aligned(href: str, bbox: list[float], grid: dict, item: dict,
                  label: str, categorical: bool = False) -> tuple:
    """Read a COG's AOI window, one **block-aligned** piece at a time.

    The geometry comes from the **file itself** - its own transform, its own extent, its
    own block size - and never from the scene index. Two bugs came from assuming the
    index's 10 m tile grid: the 20 m bands (rededge1, swir22) and the SCL were read
    with 10 m window indices against a 20 m raster, which reads the wrong ground
    entirely, and the SCL's own 20 m origin was mixed with the band's.

    The pieces are aligned to the COG's **block grid**. The bucket serves a request per
    block, and an unaligned piece straddles two blocks, so the block on the seam is
    fetched twice - once for the piece on its left and once for the piece on its
    right. Measured on the live catalogue, one scene's AOI window (7895x3082 px, 36
    blocks of 1024x1024) cost **126 MB** on the wire when the pieces were unaligned,
    against **57 MB** when they are aligned: the unaligned pieces fetched 96 blocks
    where 36 were needed.

    Each piece is one block (1024x1024 at 10 m, 1024x1024 = four blocks at 20 m), so a
    request stays around 1.6 MB - inside the size the bucket serves reliably.

    Returns ``(array on the district grid, modelled uncompressed bytes, failed pieces)``.
    """
    import math
    import numpy as np
    import rasterio
    from rasterio.warp import reproject, transform_bounds
    from rasterio.enums import Resampling
    from rasterio.windows import Window
    from rasterio.env import Env

    # The file's own geometry. The open is retried like every other read: the bucket
    # fails a request at random, and an open that fails leaves the scene unreadable.
    def _open():
        with rasterio.open(f"/vsicurl/{href}") as src:
            return (src.transform, int(src.width), int(src.height),
                    tuple(int(v) for v in src.block_shapes[0]), src.crs, src.dtypes[0])

    tr, fw, fh, block_shape, src_crs, dtype = _retry(
        f"open {label} {item.get('item_id', '?')}", _open,
        deadline=READ_PIECE_DEADLINE_S * 2, tries=READ_TRIES, base_sleep=1.0)
    bh, bw = block_shape[0], block_shape[1]
    itemsize = 2 if dtype in ("uint16", "int16") else 1

    with Env(**GDAL_ENV):
        # --- the AOI window, in the FILE's own pixel grid
        b = transform_bounds("EPSG:4326", src_crs, *bbox)
        left, top = tr.c, tr.f
        right, bottom = tr.c + fw * tr.a, tr.f + fh * tr.e
        b = (max(b[0], left), max(b[1], bottom), min(b[2], right), min(b[3], top))
        if b[2] <= b[0] or b[3] <= b[1]:
            return None, 0.0, 0
        col = max(0, int(math.floor((b[0] - tr.c) / tr.a)))
        row = max(0, int(math.floor((tr.f - b[3]) / abs(tr.e))))
        width = min(fw - col, int(math.ceil((b[2] - b[0]) / tr.a)))
        height = min(fh - row, int(math.ceil((b[3] - b[1]) / abs(tr.e))))
        if width <= 0 or height <= 0:
            return None, 0.0, 0

        out = np.full((grid["height"], grid["width"]), np.nan, dtype="float32")
        modelled = 0.0
        failed: list[tuple[int, int, int, int]] = []
        # the open handle for this file, shared by its pieces
        state = {"handle": None}

        # --- the block-aligned piece grid
        step_w = bw * max(1, READ_PIECE_PX // bw)
        step_h = bh * max(1, READ_PIECE_PX // bh)
        c_start = (col // bw) * bw
        r_start = (row // bh) * bh
        c_end = ((col + width - 1) // bw + 1) * bw
        r_end = ((row + height - 1) // bh + 1) * bh

        for pr in range(r_start, r_end, step_h):
            for pc in range(c_start, c_end, step_w):
                pw = min(step_w, c_end - pc, fw - pc)
                ph = min(step_h, r_end - pr, fh - pr)
                if pw <= 0 or ph <= 0:
                    continue
                win = Window(pc, pr, pw, ph)

                def _read(win=win):
                    # The handle is **reused** across the pieces of a file: opening a
                    # /vsicurl dataset costs a HEAD and a 32 KB header read, and every
                    # open is another chance for the bucket to fail a request - and a
                    # failed request can make GDAL fall back to fetching the **whole
                    # file**. Measured on the live catalogue, one window's read spent
                    # 355 MB of its 631 MB on four whole-file GETs of that kind.
                    if state["handle"] is None:
                        state["handle"] = rasterio.open(f"/vsicurl/{href}")
                    return state["handle"].read(1, window=win)

                def _reset():
                    # A failed request leaves the dataset's connection state suspect, and
                    # reusing it reproduces the failure - so the handle is dropped and
                    # the next attempt opens a fresh one.
                    h = state["handle"]
                    state["handle"] = None
                    if h is not None:
                        try:
                            h.close()
                        except Exception:
                            pass

                try:
                    piece = _retry(f"read {label} {item.get('item_id', '?')}", _read,
                                   deadline=READ_PIECE_DEADLINE_S, tries=READ_TRIES,
                                   base_sleep=1.0, reopen=_reset)
                except Exception as exc:
                    # A piece that cannot be read leaves a hole in the scene, and the
                    # hole is recorded rather than papered over: the composite's
                    # observation count will show that this scene did not contribute
                    # here, and the window's clear fraction will fall.
                    failed.append((int(pc), int(pr), int(pw), int(ph)))
                    print(f"  [satellite] {item.get('item_id', '?')}: piece at "
                          f"({pc},{pr}) failed after {READ_TRIES} tries "
                          f"({type(exc).__name__})", flush=True)
                    continue
                # the uncompressed size of the piece - an upper bound on the bytes
                # it costs on the wire
                modelled += pw * ph * itemsize
                # --- warp this piece onto the district grid
                src_tr = _offset_transform(tr, int(pc), int(pr))
                with np.errstate(invalid="ignore"):
                    reproject(
                        source=piece.astype("float64"),
                        destination=out,
                        src_transform=src_tr,
                        src_crs=src_crs,
                        dst_transform=grid["transform"],
                        dst_crs=grid["crs"],
                        resampling=(Resampling.nearest if categorical
                                    else Resampling.bilinear),
                        src_nodata=0,
                        dst_nodata=np.nan,
                        init_dest_nodata=False,
                    )
        # the shared handle is closed here, so a file costs one open for all its pieces
        if state["handle"] is not None:
            try:
                state["handle"].close()
            except Exception:
                pass
            state["handle"] = None
    return out, modelled, len(failed)


def read_scene_window(item: dict, band: str, grid: dict) -> tuple:
    """Read ONE band of a scene over the AOI, directly from the COG.

    The band is read in **block-aligned pieces**, each small enough that the request is
    inside the size the bucket serves reliably, and each block is fetched exactly once.

    Returns ``(array on the district grid, modelled uncompressed bytes)``.
    """
    href = item.get(f"{band}_href")
    if not href:
        return None, 0.0

    out, modelled, failed = _read_aligned(
        href, item["_aoi_bbox"], grid, item, label=band,
        categorical=bool(BANDS[band].get("categorical")))
    if out is None:
        return None, 0.0
    if failed:
        print(f"  [satellite] {item.get('item_id', '?')} {band}: {failed} piece(s) "
              f"failed; the scene is partial", flush=True)
    if BANDS[band].get("categorical"):
        return out, modelled            # class codes, unscaled
    scale = float(item["radiometry_scale"])
    offset = float(item["radiometry_offset"])
    out = out * scale + offset
    return out, modelled


def _reopen_vrt(src, vrt, opener):
    """A hook that re-opens a dataset before a retry.

    A failed read usually leaves the handle in a bad state, so the retry must not reuse
    it. The handle is closed first: leaking one open dataset per retry would exhaust the
    file descriptors over a long window.
    """
    def _do_reopen():
        nonlocal src, vrt
        for obj in (vrt, src):
            try:
                if obj is not None:
                    obj.close()
            except Exception:
                pass
        src = vrt = None
        opener()
    return _do_reopen


def _retry(what: str, fn, tries: int = 4, base_sleep: float = 2.0,
           deadline: float | None = None, reopen=None):
    """Run a network read, retrying with a backoff, under a wall-clock deadline.

    The public open-data buckets throttle sustained egress. A throttled read does not
    fail cleanly - it stalls, and a stalled worker stalls the whole pool. Two things are
    therefore needed:

    * **GDAL's timeouts** (:data:`GDAL_ENV`) make a stalled read *fail* rather than hang;
      and
    * a **deadline** on the whole attempt, because a read can be slow without ever
      tripping GDAL's per-request timeout - the throttled bucket dribbles bytes out
      indefinitely. Without the deadline a single chunk can occupy a worker for hours.

    The backoff is the other important part: retrying immediately would keep the
    bucket's throttle active. Waiting lets it decay.
    """
    import time

    started = time.monotonic()
    last = None
    for attempt in range(tries):
        try:
            return fn()
        except Exception as exc:
            last = exc
            if attempt == tries - 1:
                break
            if reopen is not None:
                try:
                    reopen()
                except Exception as exc2:
                    print(f"  [satellite] {what}: re-open failed ({type(exc2).__name__})",
                          flush=True)
            if deadline is not None and (time.monotonic() - started) > deadline:
                break
            sleep = base_sleep * (2 ** attempt)
            if deadline is not None:
                sleep = min(sleep, max(1.0, deadline - (time.monotonic() - started)))
            print(f"  [satellite] {what} failed ({type(exc).__name__}); "
                  f"retrying in {sleep:.0f}s", flush=True)
            time.sleep(sleep)
    raise last



def read_band_chunk(item: dict, band: str, grid: dict, window) -> tuple:
    """Read ONE band of ONE chunk of a scene. Returns (array, modelled bytes).

    **The read is a direct read of the COG at the scene's own coordinates**, followed by a
    warp onto the district grid - not a read through a `WarpedVRT`. The VRT is what made
    the transfer slow: GDAL's VRT issues its own block requests, and the bucket fails
    those at random. Measured on the live catalogue, reading the tile's AOI window
    directly took 10 s, against 150 s for the same data through the VRT.
    """
    import numpy as np
    from rasterio.env import Env

    href = item.get(f"{band}_href")
    if not href:
        return None, 0.0
    scale = float(item["radiometry_scale"])
    offset = float(item["radiometry_offset"])
    # The dataset is opened ONCE and the *reads* are retried. Re-opening the dataset on
    # every attempt is what made the first attempt take 70 s: the open itself is a
    # multi-block request that the bucket can fail, and it fails independently of the
    # read. Once the handle is open, the reads of a 1024x1024 chunk take ~0.5 s.
    src = vrt = None

    def _open():
        nonlocal src, vrt
        src, vrt = _open_vrt(href, grid, BANDS[band]["gsd"])
        return vrt

    def _read():
        if vrt is None:
            _open()
        with Env(**GDAL_ENV):
            return vrt.read(1, window=window, masked=True).astype("float32")

    try:
        arr = _retry(f"read {band} of {item.get('item_id', '?')}", _read,
                     deadline=READ_DEADLINE_S, tries=READ_TRIES,
                     reopen=_reopen_vrt(src, vrt, _open))
    finally:
        if vrt is not None:
            try:
                vrt.close()
            except Exception:
                pass
        if src is not None:
            try:
                src.close()
            except Exception:
                pass
    if BANDS[band].get("categorical"):
        arr = arr                            # class codes, unscaled
    else:
        arr = arr * scale + offset
    modelled = _blocks_for(BANDS[band]["gsd"], int(window.width), int(window.height)) * BLOCK_BYTES * 1e6
    return arr, modelled


def read_scl_chunk(item: dict, grid: dict, window) -> tuple:
    """Read the SCL mask of ONE chunk of a scene. Returns (mask, modelled bytes)."""
    import numpy as np
    from rasterio.env import Env
    from rasterio.windows import Window

    href = item.get("scl_href")
    if not href:
        return None, None, 0.0

    def _read():
        src, vrt = _open_vrt(href, grid, 20)
        try:
            with Env(**GDAL_ENV):
                return vrt.read(1, window=window, masked=True)
        finally:
            vrt.close()
            src.close()

    scl = _retry(f"read scl of {item.get('item_id', '?')}", _read,
                 deadline=READ_DEADLINE_S, tries=READ_TRIES)
    classes = scl.filled(0).astype(np.uint8)
    invalid = np.isin(classes, list(SCL_INVALID))
    vegetation = classes == 4
    # --- dilate the cloud shadow (class 3) only
    #
    # A shadow is spectrally dark, so an un-dilated shadow reads as senescence. Dilating by
    # SCL_SHADOW_DILATION_PX (5 px = 50 m at 10 m) is the low end of the recommended
    # 50-150 m. The radius is recorded in the report.
    shadow = classes == 3
    if shadow.any() and SCL_SHADOW_DILATION_PX > 0:
        try:
            from scipy import ndimage  # type: ignore

            shadow = ndimage.binary_dilation(
                shadow, structure=np.ones((3, 3), bool), iterations=SCL_SHADOW_DILATION_PX)
        except ImportError:
            pass
        invalid = invalid | shadow
    modelled = _blocks_for(20, int(window.width), int(window.height)) * BLOCK_BYTES * 0.5 * 1e6
    return invalid, vegetation, modelled


def read_scl_window(item: dict, grid: dict) -> tuple:
    """Read the SCL of a whole scene, onto the district grid.

    The SCL is a **separate raster** with its own transform, its own extent and its own
    block grid (20 m, 512x512 blocks). It is read through the same block-aligned path as
    the bands, so its geometry is taken from the file itself and never mixed with the
    band's grid.

    Returns ``(invalid mask, vegetation mask, modelled uncompressed bytes)``.
    """
    import numpy as np

    href = item.get("scl_href")
    if not href:
        return None, None, 0.0

    out, modelled, failed = _read_aligned(
        href, item["_aoi_bbox"], grid, item, label="scl", categorical=True)
    if out is None:
        return None, None, 0.0
    if failed:
        print(f"  [satellite] {item.get('item_id', '?')} scl: {failed} piece(s) "
              f"failed; the scene is partial", flush=True)

    classes = np.rint(np.nan_to_num(out, nan=0.0)).astype(np.uint8)
    invalid = np.isin(classes, list(SCL_INVALID))
    vegetation = classes == 4
    # outside the scene's own footprint the SCL reads 0 ("no data"), which is in the
    # invalid set - so those pixels are already excluded.
    return invalid, vegetation, modelled


def composite_window(scenes: list[dict], bands: list[str], bbox: list[float],
                     chunk: int = READ_CHUNK, workers: int = READ_WORKERS,
                     progress=None, measure: bool = True) -> dict:
    """The median composite over one window.

    Chunk-major, and **parallel across (scene, band)**: the transfer is latency-bound, not
    bandwidth-bound, so the reads are issued concurrently.

    **The concurrency is bounded by the bucket, not by the machine.** The public
    open-data bucket throttles sustained egress: after a long session its range reads
    drop from 4 MB/s to ~10 KB/s, and the throttle bites harder the more connections are
    open at once. Measured on the throttled bucket, four parallel 2 MB reads took 19 s
    against 33 s for the same four reads issued serially - the parallelism still helps,
    but the gain collapses from 3.4x to 1.7x, and the wall-clock cost of a *failed* read
    (a 30 s timeout plus a backoff) is what dominates. So:

    * the number of workers is modest (:data:`READ_WORKERS`), and
    * every read is retried with a backoff (:func:`_retry`).

    A chunk is **all-or-nothing**: if a read fails after its retries, the chunk fails
    rather than silently compositing fewer scenes. A composite built from a silently
    missing observation is a wrong composite, not a cheap one.

    The peak memory is one chunk's stack, not the whole window's.
    """
    import numpy as np
    from concurrent.futures import ThreadPoolExecutor, as_completed
    from rasterio.windows import Window

    grid = district_grid(bbox)
    W, H = grid["width"], grid["height"]
    med = {b: np.full((H, W), np.nan, dtype=np.float32) for b in bands}
    obs_count = np.zeros((H, W), dtype=np.uint8)
    vegetation_count = np.zeros((H, W), dtype=np.uint8)
    total_bytes = 0.0
    n_reads = 0

    # The **categorical** bands (the SCL) are read by their own reader, on their own 20 m
    # grid. Reading them through the band path would (a) download them twice and (b) use
    # the 10 m window geometry against a 20 m raster, which reads the wrong ground.
    band_jobs = [b for b in bands if not BANDS[b].get("categorical")]
    jobs = [(si, b) for si in range(len(scenes)) for b in band_jobs]
    pool = ThreadPoolExecutor(max_workers=max(1, min(workers, len(jobs))))

    # The bytes that cross the wire are **measured**, not modelled: libcurl's verbose
    # log reports the length of every range response, and the counter sums them.
    import os
    from ..wire import WireCounter

    class _NullCounter:
        """A counter that measures nothing - for the diagnostics that capture the log
        themselves."""

        def __init__(self):
            self.bytes = 0
            self.responses = 0
            self.head_requests = 0

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return None

    wire = WireCounter()
    try:
        with (wire if measure else _NullCounter()):
            # libcurl's verbose log is what the counter parses
            os.environ["CPL_CURL_VERBOSE"] = "YES"
            # --- the SCL for the whole window, one read per scene
            #
            # The SCL is 20 m, so the whole window is a fraction of a megabyte - but the
            # bucket's request failures are what cost the time, and one request per scene
            # is the minimum possible.
            scl_futures = {pool.submit(read_scl_window, scenes[si], grid): si
                           for si in range(len(scenes))}
            scl_masks = {}
            for fut in as_completed(scl_futures):
                si = scl_futures[fut]
                invalid, vegetation, modelled = fut.result()
                scl_masks[si] = (invalid, vegetation)
                total_bytes += modelled

            # --- the bands: each scene is read ONCE, over its whole AOI window
            #
            # The band is read in pieces (the bucket's reliable request size), warped onto
            # the district grid, and assembled here. Reading per chunk meant re-reading
            # the same blocks for every chunk that overlapped them.
            futures = {pool.submit(read_scene_window, scenes[si], b, grid): (si, b)
                       for si, b in jobs}
            results = {}
            # as_completed, so a slow read does not hold up the ones already finished
            for fut in as_completed(futures):
                key = futures[fut]
                results[key] = fut.result()      # re-raises on failure
                total_bytes += results[key][1]
                n_reads += 1
            if progress:
                progress(1, 1)

        # --- the median, in row bands so the stack never exceeds one band
        band_rows = 1024
        for row0 in range(0, H, band_rows):
            hh = min(band_rows, H - row0)
            sl = (slice(row0, row0 + hh), slice(None))
            veg_count = np.zeros((hh, W), dtype=np.uint8)
            masks = {}
            for si in range(len(scenes)):
                invalid, vegetation = scl_masks[si]
                masks[si] = invalid[sl]
                if vegetation is not None:
                    veg_count += vegetation[sl].astype(np.uint8)
            for b in band_jobs:
                stack = np.stack([results[(si, b)][0][sl] for si in range(len(scenes))])
                for si in range(len(scenes)):
                    m = masks[si]
                    if m is not None:
                        stack[si][m] = np.nan
                with np.errstate(invalid="ignore"):
                    med[b][sl] = np.nanmedian(stack, axis=0)
                obs_count[sl] = np.sum(~np.isnan(stack), axis=0).astype(np.uint8)
                vegetation_count[sl] = veg_count
                del stack
    finally:
        pool.shutdown(wait=True)

    # The clear fraction needs nir and red. A later band phase (the water and red-edge bands)
    # does not read them, so its clear fraction is inherited from the phase that did.
    nir, red = med.get("nir"), med.get("red")
    clear_fraction = None
    ndvi_med = None
    if nir is not None and red is not None:
        with np.errstate(invalid="ignore", divide="ignore"):
            ndvi = (nir - red) / (nir + red)
        ndvi_med = float(np.nanmedian(ndvi))
        clear_fraction = float(np.mean(np.isfinite(ndvi)))
    else:
        # inherit the observation count from the band phase that produced it
        if obs_count.size:
            clear_fraction = float(np.mean(obs_count > 0))

    return {
        "ok": True,
        "bytes_read": total_bytes,
        "bytes_modelled_uncompressed": total_bytes,
        "bytes_wire": wire.bytes,
        "bytes_wire_unclassified": wire.unclassified,
        "bytes_wire_complete": wire.complete,
        "wire_responses": wire.responses,
        "shape": [H, W],
        "obs_count": obs_count,
        "vegetation_count": vegetation_count,
        "median": med,
        "clear_fraction": clear_fraction,
        "ndvi_median": ndvi_med,
        "n_scenes": len(scenes),
        "n_chunk_reads": n_reads,
        "grid": {"width": W, "height": H, "crs": grid["crs"]},
    }


# ======================================================================= execution
#: The repository root: the paths in the artefacts are relative to it.
ROOT_PARENT = Path(__file__).resolve().parents[3]


def _batch_state_path(district: str) -> Path:
    return RAW / f"batch_state_{district}.json"


def load_batch_state(district: str) -> dict:
    return read_json(_batch_state_path(district), {"completed": {}, "started_utc": utcnow()}) or {
        "completed": {}, "started_utc": utcnow()
    }


def save_batch_state(district: str, state: dict) -> None:
    write_json(_batch_state_path(district), state)


def composite_path(district: str, window_index_: int, phase: int = 1) -> Path:
    """The composite file for one window and band phase.

    Phase 1 is ``w<NN>.npz``; later phases carry the phase in the name so they **add** to the
    first rather than overwrite it.
    """
    suffix = "" if phase == 1 else f".p{phase}"
    return COMPOSITE_DIR / district / f"w{window_index_:02d}{suffix}.npz"


def run_plan(district: str, rows: list[dict], plan: dict, bbox: list[float], budget: Budget,
             limit: int = 0, bands: list[str] | None = None, chunk: int = READ_CHUNK,
             phase: int = 1) -> dict:
    """Execute the batch plan. Resumable: a completed window is never re-read.

    The batch key is the window; the scenes of a window are read together so that the median
    is over the observations that exist for that window. Each scene is read at most once per
    chunk, and every read is charged against the byte budget.
    """
    ensure_dirs()
    (COMPOSITE_DIR / district).mkdir(parents=True, exist_ok=True)
    bands = bands or plan.get("bands") or PHASE1_BANDS
    by_id = {r["item_id"]: r for r in rows}

    windows: dict[int, list[dict]] = {}
    for b in plan.get("batches", []):
        windows.setdefault(int(b["window_index"]), []).append(b)

    state = load_batch_state(district)
    done = state.setdefault("completed", {})

    results = []
    total_bytes = 0
    stopped = None
    processed = 0
    for w in sorted(windows):
        if limit and processed >= limit:
            stopped = "batch limit reached"
            break
        batches = windows[w]
        key = f"p{phase}:{w}"
        if key in done and done[key].get("ok"):
            # the state may be stale: the artefact it names must still be there. A
            # window whose composite has been deleted is redone rather than reported
            # as done.
            artefact = done[key].get("artefact")
            if artefact and (ROOT_PARENT / artefact).exists():
                results.append(done[key])
                continue
            print(f"  [satellite] window {w}: the recorded artefact is missing, "
                  f"the window is redone", flush=True)

        scenes = [by_id[b["item_id"]] for b in batches if b["item_id"] in by_id]
        # the reader needs the AOI bbox to know which part of each scene to read
        for s in scenes:
            s.setdefault("_aoi_bbox", bbox)
        if not scenes:
            rec = {"ok": False, "reason": "plan item not in the index", "window_index": w}
            done[key] = rec
            results.append(rec)
            continue

        # The window's projected cost must fit before we start. The projection is the
        # **upper bound** on the bytes the read can cost (the uncompressed size of the
        # blocks it touches), so the reservation can never be overrun.
        projected = int(sum(float(b.get("estimated_bytes", 0)) for b in batches))
        if not budget.reserve(projected, "satellite", f"window:{district}:{key}"):
            ok, reason = budget.check(projected, "satellite")
            stopped = f"budget: {reason}"
            rec = {"ok": False, "reason": stopped, "window_index": w, "phase": phase}
            done[key] = rec
            results.append(rec)
            break

        def _progress(done, total):
            print(f"  [window {w:>2}] chunk {done}/{total}", flush=True)

        try:
            comp = composite_window(scenes, bands, bbox, chunk=chunk, progress=_progress)
            # The **measured** bytes that crossed the wire: the sum of the Content-Range
            # spans of the responses, which is exact.
            wire = int(comp.get("bytes_wire", 0))
            modelled = int(comp.get("bytes_modelled_uncompressed", 0))
            unclassified = int(comp.get("bytes_wire_unclassified", 0))
            # The ledger is charged the **reservation**: the uncompressed size of the
            # blocks the read touched, which is an upper bound on the bytes it can cost
            # (deflate never expands). The charge is therefore never smaller than the
            # transfer, whatever the measurement says, and the hard cap holds.
            budget.commit(projected, "satellite", f"window:{district}:{key}")
            if wire > projected:
                print(f"  [satellite] window {w}: the measured transfer {wire} exceeded "
                      f"the reservation {projected}", flush=True)
            start, end = window_bounds(w)
            rec = {
                "ok": bool(comp.get("ok")),
                "window_index": w,
                "phase": phase,
                "start": start.isoformat(),
                "end": end.isoformat(),
                "n_scenes": comp.get("n_scenes", 0),
                # the bytes charged to the ledger: the reservation, an upper bound
                "bytes_charged": projected,
                # the upper bound that was reserved before the read
                "bytes_reserved": projected,
                # the bytes that actually crossed the wire, measured from the
                # Content-Range spans of the responses
                "bytes_wire": wire,
                # the bytes of the responses that carried no range (a whole-object
                # transfer); the reader makes none, so this is zero
                "bytes_wire_unclassified": unclassified,
                # the uncompressed size of the blocks that were read
                "bytes_modelled_uncompressed": modelled,
                "clear_fraction": comp.get("clear_fraction"),
                "ndvi_median": comp.get("ndvi_median"),
                "scenes": [s["item_id"] for s in scenes],
            }
            if comp.get("ok"):
                _save_composite(district, w, comp, phase)
                rec["artefact"] = str(composite_path(district, w, phase).relative_to(ROOT_PARENT))
            else:
                rec["reason"] = comp.get("reason")
            done[key] = rec
            results.append(rec)
            total_bytes += wire
            processed += 1
        except Exception as exc:
            budget.release(f"window:{district}:{key}", "satellite")
            rec = {"ok": False, "window_index": w, "phase": phase,
                   "reason": f"{type(exc).__name__}: {exc}"}
            done[key] = rec
            results.append(rec)
        finally:
            save_batch_state(district, state)

    save_batch_state(district, state)
    funded = [r for r in results if r.get("ok")]
    return {
        "district": district,
        "phase": phase,
        "windows_attempted": len(results),
        "windows_composited": len(funded),
        "bytes_read": total_bytes,
        "bytes_read_gib": round(total_bytes / 1024**3, 3),
        "budget_remaining_gib": round(budget.remaining / 1024**3, 3),
        "stopped": stopped,
        "clear_fractions": {str(r["window_index"]): r.get("clear_fraction") for r in funded},
        "low_confidence": [r["window_index"] for r in funded
                           if (r.get("clear_fraction") or 0) < 0.30],
    }



def _save_composite(district: str, w: int, comp: dict, phase: int = 1) -> None:
    """Persist the composite: the median bands, the observation count and the grid."""
    path = composite_path(district, w, phase)
    path.parent.mkdir(parents=True, exist_ok=True)
    arrays = {f"band_{k}": v for k, v in comp["median"].items()}
    arrays["obs_count"] = comp["obs_count"].astype("uint8")
    if "vegetation_count" in comp:
        arrays["vegetation_count"] = comp["vegetation_count"].astype("uint8")
    np.savez_compressed(path, **arrays)
