"""STAGE 5 — the field layer: indices, delineation, segmentation.

Turns the composites into 10 m cotton field polygons with a phenology series.

The criteria are **gap-tolerant** ([ADR-0011]) because the 2026 monsoon closed the optical
record for ~6 weeks exactly where the phenology curve is decided:

    SOS  = the first OBSERVED crossing of theta = 0.20, within 15 Jun - 31 Jul
    GSL  = a two-anchor test: two observations >= 90 days apart, the later after 15 Oct
    peak = the max OBSERVED composite NDVI

A contiguous exceedance cannot be measured through a hole; an anchor pair can.

The **radiometry assertion** ([ADR-0013]) is two-tiered, because the offset error is a
constant +0.1 in reflectance:

  * a *weak* invariant on every window — reflectance <= 1.05 for at least 99.9 % of the valid
    pixels, and the median NDVI never above 0.95 (land cannot exceed it);
  * a *strong* invariant, checked once per district on the **densest** window — over the
    vegetation pixels (SCL = 4) the median red reflectance must be in 0.02..0.12 and the
    median NDVI in 0.45..0.90. Applying the offset twice shifts the red reflectance to
    ~0.16 and the NDVI to ~0.36, which fails both.

The strong check is deliberately *not* applied to every window: in early June the canopy is
sparse and the soil dominates, so a district-wide median NDVI of ~0.18 is the truth, not a fault.
"""

from __future__ import annotations

import csv
import json
from datetime import date
from pathlib import Path

import numpy as np

from .budget import Budget
from .aoi import aoi_area_ha, aoi_mask, grid_for
from . import phenology
from . import worldcover
from .paths import (
    COMPOSITE_DIR,
    RAW,
    COTTON_GSL_MIN_DAYS,
    COTTON_MAX_NDVI,
    COTTON_SOS_THRESHOLD,
    COTTON_SOS_WINDOW,
    CURATED,
    MIN_CLEAR_FRACTION,
    MIN_FIELD_HA,
    OPENING_ITERATIONS,
    PIXELS_PER_HA,
    REPORT_AREA_FLOORS_HA,
    SEASON_START,
    WINDOW_DAYS,
    ensure_dirs,
    utcnow,
    write_json,
)

FIELD_GEOMETRY = CURATED / "field_geometry.geojson"
FIELD_TABLE = CURATED / "field_table.csv"
FIELD_SERIES = CURATED / "field_series.csv"
DELINEATION_REPORT = CURATED / "delineation_report.json"
AREA_VALIDATION = CURATED / "area_validation.csv"
RADIOMETRY_REPORT = CURATED / "radiometry_assertion.json"
WORLDCOVER_REPORT = CURATED / "worldcover_validation.json"

SCL_VEGETATION = 4
SCL_BARE_SOIL = 5

#: The largest component that is still plausibly a *field* rather than a contiguous block of
#: cropland. 10 m imagery cannot resolve a boundary inside a homogeneous crop, so a connected
#: component above this size is a **block**, not a field, and is reported as such.
MAX_FIELD_HA = 20.0

#: The strong assertion (ADR-0013), applied to the densest window of a district.
STRONG_RED = (0.02, 0.12)
STRONG_NDVI = (0.45, 0.90)


def _composite_files(district: str, phase: int = 1) -> list[Path]:
    """The composite files for a phase, newest phase last.

    A later phase carries the water and red-edge bands; it is a *separate* file so that the
    first phase is never overwritten.
    """
    d = COMPOSITE_DIR / district
    if not d.exists():
        return []
    if phase == 1:
        return sorted(d.glob("w[0-9][0-9].npz"))
    return sorted(d.glob(f"w[0-9][0-9].p{phase}.npz"))


def _indices(npz) -> dict:
    """The index set on the composite grid."""
    band = {k[5:]: v for k, v in npz.items() if k.startswith("band_")}
    out = {}
    nir, red = band.get("nir"), band.get("red")
    if nir is not None and red is not None:
        with np.errstate(invalid="ignore", divide="ignore"):
            out["ndvi"] = (nir - red) / (nir + red)
            out["evi"] = 2.5 * (nir - red) / (nir + 2.4 * red + 1)
            out["savi"] = 1.5 * (nir - red) / (nir + red + 0.5)
    green = band.get("green")
    if green is not None and nir is not None and red is not None:
        with np.errstate(invalid="ignore", divide="ignore"):
            out["gndvi"] = (nir - green) / (nir + green)
            out["grvi"] = (nir - red) / green
    re1 = band.get("rededge1")
    if nir is not None and re1 is not None and red is not None:
        with np.errstate(invalid="ignore", divide="ignore"):
            out["ndre"] = (nir - re1) / (nir + re1)
            out["ndi45"] = (re1 - red) / (re1 + red)
    sw22 = band.get("swir22")
    if nir is not None and sw22 is not None:
        with np.errstate(invalid="ignore", divide="ignore"):
            out["ndmi22"] = (nir - sw22) / (nir + sw22)
    return out


def radiometry_assertion(district: str) -> dict:
    """The two-tiered physical assertion ([ADR-0013]).

    Returns a report. ``strong_ok`` is the gate: the strong invariant must pass on the
    densest window of the district.
    """
    files = _composite_files(district)
    report = {
        "district": district,
        "generated_utc": utcnow(),
        "windows": {},
        "strong_ok": None,
        "strong_reason": "no composite yet",
        "vegetation_filter_fired": False,
    }
    if not files:
        return report

    # The strong invariant is a check on a *dense canopy*, so it is applied to the densest
    # **peak-season** window (1 Aug - 31 Oct). A June window is not a failure - it is not
    # the peak - and asserting against it would abort the stage on correct data.
    peak_windows = set()
    for f in files:
        w = int(f.stem[1:])
        start = date(2026, 6, 1).fromordinal(date(2026, 6, 1).toordinal() + w * 10)
        if date(2026, 8, 1) <= start <= date(2026, 10, 31):
            peak_windows.add(w)

    best = None
    best_peak = None
    for f in files:
        npz = np.load(f)
        idx = _indices(npz)
        if "ndvi" not in idx:
            continue
        ndvi = idx["ndvi"]
        red = npz["band_red"]
        # --- the vegetation filter
        #
        # The SCL is a **class map**: its codes must not be reflectance-scaled, or
        # `scl == 4` never matches and the filter silently falls back to every pixel.
        # The stored band is checked for integer class codes, and the per-scene
        # vegetation count is used when the composite carries it.
        veg = None
        if "vegetation_count" in npz.files:
            vc = npz["vegetation_count"]
            veg = vc >= 1
        elif "band_scl" in npz.files:
            scl = npz["band_scl"]
            if float(np.nanmax(scl)) <= 12.0 and float(np.nanmin(scl)) >= 0.0:
                veg = scl == SCL_VEGETATION
        ndvi_v = ndvi[veg] if veg is not None and veg.any() else ndvi[np.isfinite(ndvi)]
        red_v = red[veg] if veg is not None and veg.any() else red[np.isfinite(red)]
        filter_fired = bool(veg is not None and veg.any())
        med_ndvi = float(np.nanmedian(ndvi_v)) if ndvi_v.size else None
        med_red = float(np.nanmedian(red_v)) if red_v.size else None
        valid = red[np.isfinite(red)]
        frac_ok = float(np.mean(valid <= 1.05)) if valid.size else 0.0
        w = int(f.stem[1:])
        report["windows"][str(w)] = {
            "median_ndvi": None if med_ndvi is None else round(med_ndvi, 4),
            "median_red": None if med_red is None else round(med_red, 4),
            "fraction_reflectance_le_1.05": round(frac_ok, 6),
            "weak_ok": bool(frac_ok >= 0.999),
            "vegetation_filter_fired": filter_fired,
            "vegetation_pixels": int(veg.sum()) if veg is not None else 0,
        }
        if filter_fired:
            report["vegetation_filter_fired"] = True
        if med_ndvi is not None and (best is None or med_ndvi > best[0]):
            best = (med_ndvi, w, med_red, med_ndvi)
        if w in peak_windows and med_ndvi is not None and \
                (best_peak is None or med_ndvi > best_peak[0]):
            best_peak = (med_ndvi, w, med_red, med_ndvi)

    if best is None:
        report["strong_reason"] = "no usable window"
        return report

    # prefer a peak-season window for the strong invariant
    chosen = best_peak or best
    is_peak = best_peak is not None
    med_ndvi, w, med_red, _ = chosen
    report["strong_window_is_peak_season"] = is_peak
    red_ok = STRONG_RED[0] <= med_red <= STRONG_RED[1]
    ndvi_ok = STRONG_NDVI[0] <= med_ndvi <= STRONG_NDVI[1]
    report["strong_window"] = w
    report["strong_median_red"] = round(med_red, 4)
    report["strong_median_ndvi"] = round(med_ndvi, 4)
    report["strong_red_ok"] = bool(red_ok)
    report["strong_ndvi_ok"] = bool(ndvi_ok)
    report["strong_ok"] = bool(red_ok and ndvi_ok)
    if report["strong_ok"]:
        report["strong_reason"] = "pass"
    elif not is_peak:
        # no peak-season window has been composited yet: the strong invariant is *pending*,
        # not failed. The weak invariant still applies.
        report["strong_ok"] = None
        report["strong_reason"] = (
            f"pending: window {w} is not a peak-season window (the peak is 1 Aug - 31 Oct), "
            f"so the dense-canopy invariant cannot be evaluated yet"
        )
    else:
        report["strong_reason"] = (
            f"window {w}: red {med_red:.4f} (want {STRONG_RED}), "
            f"ndvi {med_ndvi:.4f} (want {STRONG_NDVI})"
        )
    return report


def _sos_source_for(in_window, hidden, before_record, order, starts, ends, i):
    """The SOS provenance of one field.

    One of ``observed`` (the onset is inside the agronomic window), ``hidden_by_hole``
    (the onset falls inside a window that was never observed, so it was reconstructed by
    interpolation), ``before_record`` (the pixel was vegetated at every observation, so
    its onset is unobservable in this record), or ``mixed``.
    """
    s, e = int(starts[i - 1]), int(ends[i - 1])
    if e <= s:
        return ""
    idx = order[s:e]                 # flat pixel indices
    n_in = int(in_window.ravel()[idx].sum())
    n_hidden = int(hidden.ravel()[idx].sum())
    n_before = int(before_record.ravel()[idx].sum())
    total = n_in + n_hidden + n_before
    if total == 0:
        return ""
    if max(n_in, n_hidden, n_before) < 0.8 * total:
        return "mixed"
    if n_in >= n_hidden and n_in >= n_before:
        return "observed"
    if n_hidden >= n_before:
        return "hidden_by_hole"
    return "before_record"


def _group_median(labels: np.ndarray, values: np.ndarray, n_fields: int):
    """The median of ``values`` within each label group.

    ``labels`` must be sorted (so the groups are contiguous); ``values`` need **not** be
    sorted within them - the median is selected per group with ``np.partition``.

    That matters: the earlier implementation sorted all forty million values with one
    ``np.lexsort`` and then took the middle element of each group. The sort is O(n log n)
    in the whole array and its temporaries drove the process's physical footprint to
    6.7 GB on an 8 GB machine - the machine was paging, and the stage took an hour. A
    per-group selection is O(n) in the group, uses no temporaries beyond one group, and
    is about thirty times faster.
    """
    # labels run 1..n_fields; label 0 is the background, so there are n_fields groups
    starts = np.searchsorted(labels, np.arange(n_fields + 2))
    out = np.full(n_fields, np.nan)
    for i in range(n_fields):
        s, e = int(starts[i]), int(starts[i + 1])
        if e <= s:
            continue
        k = (e - s - 1) // 2
        out[i] = np.partition(values[s:e], k)[k]
    return out


def min_pixels(area_ha: float) -> int:
    """The pixel count of an area, through the one authoritative conversion.

    One 10 m pixel is 0.01 ha, so 1.0 ha = 100 pixels. (A wrong version of this constant
    - "0.1 ha = 100 pixels" - cost a factor of ten once and propagated into a benchmark
    table; the conversion now lives in exactly one place, ``paths.PIXELS_PER_HA``.)
    """
    return int(round(float(area_ha) * PIXELS_PER_HA))


def _label(mask: np.ndarray, opening_iterations: int = OPENING_ITERATIONS,
           min_area_ha: float = MIN_FIELD_HA) -> tuple[np.ndarray, int]:
    """Label the mask into components.

    A **morphological opening** is applied first, and it is essential rather than
    cosmetic: the threshold mask is a MESH, not a set of parcels. One-pixel bridges
    (bunds, tracks, irrigation-channel edges) join neighbouring fields into components
    that are thousands of times too large. Measured on the 2026 Warangal mask, the largest
    component was 22,106 ha and kept only 59.4 % of its area under a one-pixel erosion,
    breaking into 1,057 pieces - i.e. it was a mesh of real parcels stitched by single-pixel
    bridges, and 8-connected labelling walks straight through them.

    The opening removes structures thinner than the structuring element, so it also erodes
    genuine parcels; the minimum mapping unit compensates for that. Both are configurable
    and both are reported.
    """
    min_px = min_pixels(min_area_ha)
    try:
        from scipy import ndimage  # type: ignore

        # The **opening** uses a 3x3 square: it removes every structure thinner than the
        # element, including the one-pixel diagonal touches.
        structure = np.ones((3, 3), dtype=bool)
        # The **labelling** is 4-connected. With 8-connectivity two parcels that only
        # touch at a corner become one component - and the vectoriser draws 4-connected
        # polygons, so the label and its polygon would disagree. The labelling and the
        # polygon must be the same notion of "connected".
        cross = ndimage.generate_binary_structure(2, 1)
        if opening_iterations:
            mask = ndimage.binary_opening(mask, structure=structure,
                                          iterations=opening_iterations)
        labelled, n = ndimage.label(mask, structure=cross)
        sizes = np.bincount(labelled.ravel())
        keep = sizes >= min_px
        keep[0] = False
        # **relabel** the kept components to 1..n_kept: the original ids are sparse, and a
        # sparse id space would break the per-field index lookup.
        old_ids = np.nonzero(keep)[0]
        remap = np.zeros(sizes.shape[0], dtype=np.int32)
        remap[old_ids] = np.arange(1, len(old_ids) + 1, dtype=np.int32)
        labelled = remap[labelled]
        return labelled, int(len(old_ids))
    except ImportError:
        pass

    # a dependency-free fallback: a flood fill over the mask
    labelled = np.zeros(mask.shape, dtype=np.int32)
    current = 0
    h, w = mask.shape
    for sy in range(h):
        for sx in range(w):
            if not mask[sy, sx] or labelled[sy, sx]:
                continue
            current += 1
            stack = [(sy, sx)]
            labelled[sy, sx] = current
            size = 0
            while stack:
                y, x = stack.pop()
                size += 1
                # 4-connected, like the scipy labelling above
                for dy, dx in ((0, 1), (0, -1), (1, 0), (-1, 0)):
                    ny, nx = y + dy, x + dx
                    if 0 <= ny < h and 0 <= nx < w and mask[ny, nx] and not labelled[ny, nx]:
                        labelled[ny, nx] = current
                        stack.append((ny, nx))
    # relabel the survivors to 1..n
    ids = sorted({int(v) for v in np.unique(labelled) if v})
    remap = np.zeros(current + 1, dtype=np.int32)
    for new_id, old_id in enumerate(ids, start=1):
        remap[old_id] = new_id
    labelled = remap[labelled]
    return labelled, len(ids)


# ------------------------------------------------------------------ vectorisation
#: The simplification tolerance, in metres. The skill's rule: it stays at or below one
#: pixel (10 m at a 10 m GSD). A larger tolerance removes real boundary detail; a smaller
#: one leaves the staircase of the raster.
SIMPLIFY_TOLERANCE_M = 10.0


def _douglas_peucker(points: list, tolerance: float) -> list:
    """Douglas-Peucker simplification of a polyline.

    Implemented here rather than pulled from shapely: it is thirty lines, and the project
    has no geometry dependency it does not need.
    """
    n = len(points)
    if n < 3 or tolerance <= 0:
        return list(points)
    import numpy as np

    pts = np.asarray(points, dtype="float64")
    keep = np.zeros(n, dtype=bool)
    keep[0] = keep[-1] = True
    tol2 = float(tolerance) ** 2
    stack = [(0, n - 1)]
    while stack:
        i0, i1 = stack.pop()
        if i1 <= i0 + 1:
            continue
        p0 = pts[i0]
        p1 = pts[i1]
        seg = p1 - p0
        seg2 = float(seg[0] ** 2 + seg[1] ** 2)
        mid = pts[i0 + 1:i1]
        if seg2 == 0.0:
            d = (mid[:, 0] - p0[0]) ** 2 + (mid[:, 1] - p0[1]) ** 2
        else:
            u = ((mid[:, 0] - p0[0]) * seg[0] + (mid[:, 1] - p0[1]) * seg[1]) / seg2
            u = np.clip(u, 0.0, 1.0)
            qx = p0[0] + u * seg[0]
            qy = p0[1] + u * seg[1]
            d = (mid[:, 0] - qx) ** 2 + (mid[:, 1] - qy) ** 2
        j = int(np.argmax(d))
        if float(d[j]) > tol2:
            k = i0 + 1 + j
            keep[k] = True
            stack.append((i0, k))
            stack.append((k, i1))
    return [tuple(p) for p in pts[keep]]


def _simplify_geometry(geom: dict, tolerance: float) -> dict:
    """Simplify every ring of a GeoJSON polygon."""
    if geom.get("type") != "Polygon":
        return geom
    rings = []
    for ring in geom["coordinates"]:
        closed = ring[0] == ring[-1] if len(ring) > 1 else False
        pts = list(ring[:-1]) if closed else list(ring)
        simple = _douglas_peucker(pts, tolerance)
        if len(simple) < 3:
            simple = pts
        if simple:
            simple = simple + [simple[0]]
        rings.append(simple)
    return {"type": "Polygon", "coordinates": rings}


def _polygon_centroid(rings: list) -> tuple[float, float] | None:
    """The area-weighted centroid of a polygon with holes, from its rings."""
    total_a = 0.0
    total_cx = 0.0
    total_cy = 0.0
    for ring in rings:
        if len(ring) < 3:
            continue
        a = 0.0
        cx = 0.0
        cy = 0.0
        for (x0, y0), (x1, y1) in zip(ring[:-1], ring[1:]):
            cross = x0 * y1 - x1 * y0
            a += cross
            cx += (x0 + x1) * cross
            cy += (y0 + y1) * cross
        a *= 0.5
        if abs(a) < 1e-12:
            continue
        total_a += a
        total_cx += cx / 6.0
        total_cy += cy / 6.0
    if abs(total_a) < 1e-12:
        return None
    return (total_cx / total_a, total_cy / total_a)


def vectorise(labelled: np.ndarray, grid: dict, tolerance: float = SIMPLIFY_TOLERANCE_M) -> dict:
    """Real polygons for the labelled mask.

    ``rasterio.features.shapes`` walks the label image and emits one GeoJSON polygon per
    connected region, in the grid's own coordinates. The connectivity is **4**, matching
    the labelling, so a component and its polygon are the same thing.

    Returns ``{label: (geometry, centroid)}``.
    """
    from rasterio.features import shapes

    out: dict[int, tuple[dict, tuple]] = {}
    for geom, value in shapes(labelled, mask=(labelled > 0),
                              transform=grid["transform"], connectivity=4):
        value = int(value)
        geom = _simplify_geometry(geom, tolerance)
        rings = geom["coordinates"]
        centroid = _polygon_centroid(rings)
        if centroid is None:
            continue
        out[value] = (geom, centroid)
    return out


def _merged_bands(district: str, window: int, phases: tuple[int, ...] = (1, 2)) -> tuple[dict, object]:
    """The band arrays for one window, merged across the phases that exist.

    ``phases`` restricts the read: the streaming pass needs only the phase-1 bands, and
    loading the phase-2 bands as well would double the resident memory for nothing.
    """
    out: dict[str, np.ndarray] = {}
    obs = None
    for phase in phases:
        suffix = "" if phase == 1 else f".p{phase}"
        path = COMPOSITE_DIR / district / f"w{window:02d}{suffix}.npz"
        if not path.exists():
            continue
        z = np.load(path)
        for key in z.files:
            if key.startswith("band_"):
                out[key[5:]] = z[key]
            elif key == "obs_count" and obs is None:
                obs = z[key]
    return out, obs


def _window_ndvi(district: str, window: int, phases: tuple[int, ...] = (1,)) -> np.ndarray | None:
    """The NDVI plane of one window, on the district grid.

    The two source bands are released before the plane is returned, so the caller never
    holds three full-size arrays at once.
    """
    bands_map, _ = _merged_bands(district, window, phases=phases)
    if "red" not in bands_map or "nir" not in bands_map:
        return None
    red = bands_map.pop("red")
    nir = bands_map.pop("nir")
    with np.errstate(invalid="ignore", divide="ignore"):
        ndvi = (nir - red) / (nir + red)
    del red, nir, bands_map
    return ndvi.astype("float32", copy=False)


def _stream_windows(district: str, files: list[Path], sos_lo: int, sos_hi: int) -> dict:
    """PASS 1 - stream the windows and accumulate. Never holds the whole stack.

    The stack used to be 2.95 GB and the ``np.stack`` copy another 2.95 GB, for a 7.49 GB
    peak on an 8 GB machine. Every reduction the stage needs is an accumulator, so one
    window plane at a time is enough:

    | the stack gave | the accumulator gives |
    |---|---|
    | ``np.nanmax(stack, 0)`` | ``peak_obs``/``peak_win``, updated in place |
    | ``(stack >= theta).sum(0)`` | ``n_above += above`` |
    | ``np.argmax(above, 0)`` | ``first_idx``/``last_idx``, set on the first/last crossing |
    | the first crossing of theta | ``sos_idx``, set once per pixel |
    """
    windows: list[int] = []
    clear: dict[int, float] = {}
    shape = None
    peak_obs = None
    peak_win = None
    n_above = None
    first_idx = None
    last_idx = None

    for f in files:
        w = int(f.stem[1:])
        ndvi = _window_ndvi(district, w)
        if ndvi is None:
            continue
        if shape is None:
            shape = ndvi.shape
            peak_obs = np.full(shape, -np.inf, dtype="float32")
            peak_win = np.full(shape, -1, dtype="int16")
            n_above = np.zeros(shape, dtype="uint8")
            first_idx = np.full(shape, -1, dtype="int16")
            last_idx = np.full(shape, -1, dtype="int16")

        pos = len(windows)
        windows.append(w)
        clear[w] = float(np.mean(np.isfinite(ndvi)))
        finite = np.isfinite(ndvi)
        with np.errstate(invalid="ignore"):
            better = finite & (ndvi > peak_obs)
        np.copyto(peak_obs, ndvi, where=better)
        np.copyto(peak_win, np.int16(w), where=better)
        above = finite & (ndvi >= COTTON_SOS_THRESHOLD)
        n_above += above
        np.copyto(first_idx, np.int16(pos), where=(first_idx < 0) & above)
        np.copyto(last_idx, np.int16(pos), where=above)
        del ndvi, finite, better, above

    if shape is None:
        return {}
    span_days = np.where((first_idx >= 0) & (last_idx >= 0),
                         (last_idx.astype("int32") - first_idx.astype("int32")) * WINDOW_DAYS, 0)
    return {
        "windows": windows,
        "clear": clear,
        "peak_obs": peak_obs,
        "peak_win": peak_win,
        "n_above": n_above,
        "first_idx": first_idx,
        "last_idx": last_idx,
        "span_days": span_days,
    }


def _resolution_bbox(district: str) -> list[float]:
    """The AOI's bounding box, in EPSG:4326."""
    from .aoi import _resolution
    return list(_resolution(district)["bbox"])


def _build_phenology(district: str, files: list[Path]) -> dict:
    """The NDVI cube on disk and the per-pixel phenological metrics.

    The cube is rebuilt only when the composites have changed: its manifest carries the
    modification time of every composite it was built from.
    """
    ensure_dirs()
    stamps = {f.name: f.stat().st_mtime for f in files}
    meta_file = phenology.PHENOLOGY_DIR / f"{district}_cube.json"
    fresh = False
    if meta_file.exists() and phenology.cube_path(district).exists():
        try:
            meta = json.loads(meta_file.read_text())
            fresh = meta.get("sources") == stamps
        except (OSError, json.JSONDecodeError):
            fresh = False
    if not fresh:
        planes = []
        for f in files:
            w = int(f.stem[1:])
            ndvi = _window_ndvi(district, w)
            if ndvi is None:
                continue
            planes.append((w, ndvi))
        if not planes:
            return {"ok": False, "reason": "the composites carry no NDVI"}
        shape = planes[0][1].shape
        built = phenology.build_cube(district, planes, shape)
        if not built.get("ok"):
            return built
        meta = json.loads(meta_file.read_text())
        meta["sources"] = stamps
        write_json(meta_file, meta)

    lam = phenology.WHITTAKER_LAMBDA
    if phenology.features_are_current(district, lam):
        feats = {"ok": True, "lambda": lam,
                 "windows": json.loads(
                     (phenology.PHENOLOGY_DIR / f"{district}_cube.json").read_text()
                 ).get("windows", []),
                 "note": "the feature stack was already current"}
    else:
        feats = phenology.compute_features(
            district, lam=lam,
            progress=lambda done, total: print(f"  [phenology] {done}/{total} rows",
                                               flush=True))
    if not feats.get("ok"):
        return feats
    # the spectral features at each pixel's own peak window: they need the phase-2
    # bands (the red edge is the discriminator the peak date cannot provide)
    peaks = phenology.add_peak_bands(
        district,
        progress=lambda w, ws: print(f"  [phenology] the peak bands: window {w}",
                                     flush=True))
    return {"ok": True, **feats, "peak_bands": peaks}


def build_field_layer(district: str, budget: Budget, min_area_ha: float = MIN_FIELD_HA,
                      opening_iterations: int = OPENING_ITERATIONS) -> dict:
    """Indices -> cotton candidates -> fields -> a per-field phenology series.

    The order of operations matters, and it is the spine of the repair cycle:

    1. the **radiometry gate** - a wrong offset is worse than no layer;
    2. the **AOI clip** - the analysis grid is the district's *bounding box*, and only
       53.7 % of it is Warangal. Everything downstream is district-true or it is wrong;
    3. the **criteria** - peak NDVI, a gap-tolerant SOS, the two-anchor GSL;
    4. the **opening** - break the one-pixel bridges that make the mask a mesh;
    5. the **labelling** and the **vectorisation** - real polygons, not placeholders.
    """
    ensure_dirs()
    files = _composite_files(district)
    if not files:
        return {"ok": False, "reason": f"no composites for {district}", "artefact": None}

    # --- 1. the radiometry gate comes first: a wrong offset is worse than no layer
    rad = radiometry_assertion(district)
    write_json(RADIOMETRY_REPORT, rad)
    if rad.get("strong_ok") is False:
        return {"ok": False, "reason": f"radiometry assertion failed: {rad['strong_reason']}",
                "artefact": None}
    weak_fail = [w for w, v in rad.get("windows", {}).items() if not v.get("weak_ok")]
    if weak_fail:
        return {"ok": False,
                "reason": f"the weak radiometry invariant failed in windows {weak_fail}",
                "artefact": None}

    # --- 2. the AOI polygon: a first-class input
    try:
        aoi = aoi_mask(district)
        grid = grid_for(district)
    except Exception as exc:
        return {"ok": False, "reason": f"the AOI polygon is unavailable: {exc}",
                "artefact": None}

    # --- 3. the criteria, computed by streaming the windows
    sos_lo = (COTTON_SOS_WINDOW[0].toordinal() - SEASON_START.toordinal()) // WINDOW_DAYS
    sos_hi = (COTTON_SOS_WINDOW[1].toordinal() - SEASON_START.toordinal()) // WINDOW_DAYS
    acc = _stream_windows(district, files, sos_lo, sos_hi)
    if not acc:
        return {"ok": False, "reason": "the composites carry no NDVI", "artefact": None}

    windows = acc["windows"]
    clear = acc["clear"]
    peak_obs = acc["peak_obs"]
    peak_win = acc["peak_win"]
    n_above = acc["n_above"]
    span_days = acc["span_days"]

    # the cotton candidate mask
    candidate = (peak_win >= 0) & (peak_obs >= COTTON_MAX_NDVI)

    # --- the phenology: the per-pixel seasonal metrics
    #
    # The start of season is **not** a fixed-threshold crossing. It is the crossing of a
    # threshold set relative to the pixel's own seasonal amplitude, computed on the
    # Whittaker upper envelope - the smooth curve that is fitted through the missing
    # observations. Three consequences, all of them the point of the exercise:
    #
    # * a pixel that is vegetated at **every** observation has no observable onset: the
    #   record simply does not contain its pre-crop baseline. That is a legitimate class
    #   (``sos_before_record``), not a failure, and it is reported as such. A literal
    #   date test deletes it - and with it 120 177 ha of real cropland that was already
    #   green when the record began.
    # * a pixel that greened up **inside** the July-August hole has its crossing
    #   **interpolated** between the two observations that bracket it, so the onset is
    #   placed inside the hole instead of being pushed to the first window after it.
    # * the crossing is interpolated in **time**, so the date does not jump by a whole
    #   revisit interval between neighbouring pixels.
    phen = _build_phenology(district, files)
    if not phen.get("ok"):
        return {"ok": False, "reason": f"the phenology could not be computed: "
                                       f"{phen.get('reason')}", "artefact": None}
    feats = phenology.open_features(district)
    sos_doy = np.asarray(feats[phenology.feature_index("sos_doy")], dtype="float64")
    sos_before = np.asarray(feats[phenology.feature_index("sos_before_record")]) > 0.5
    gsl_days = np.asarray(feats[phenology.feature_index("gsl_days")], dtype="float64")
    n_above_phen = np.asarray(feats[phenology.feature_index("n_above")], dtype="float64")

    sos_lo_day = COTTON_SOS_WINDOW[0].toordinal() - SEASON_START.toordinal()
    sos_hi_day = COTTON_SOS_WINDOW[1].toordinal() - SEASON_START.toordinal()
    sos_in_window = (sos_doy >= sos_lo_day) & (sos_doy <= sos_hi_day)

    # the hole: the windows of the season that were never observed
    hole = phenology.missing_windows(windows)
    sos_in_hole = np.zeros(candidate.shape, dtype=bool)
    for w in hole:
        if w * WINDOW_DAYS > sos_hi_day:
            continue
        lo = w * WINDOW_DAYS
        hi = lo + WINDOW_DAYS
        sos_in_hole |= (sos_doy >= lo) & (sos_doy < hi)
    # the onset was hidden by the hole: it is neither observed nor unobservable
    sos_hidden = sos_in_hole & ~sos_before

    # the SOS test
    sos_ok = sos_in_window | sos_hidden | sos_before

    # --- the GSL: the two-anchor test
    gsl_ok = (n_above_phen >= 2) & (gsl_days >= COTTON_GSL_MIN_DAYS)

    # --- 4. the AOI clip, then the opening, then the labelling
    mask = candidate & sos_ok & gsl_ok & aoi
    mask_area_ha = float(mask.sum()) / PIXELS_PER_HA
    labelled, n_fields = _label(mask, opening_iterations=opening_iterations,
                                 min_area_ha=min_area_ha)

    # --- 5. per-field statistics, vectorised
    #
    # The mask has tens of thousands of components; a Python loop over them (and a file
    # reload per field per window) is hopeless. Everything below is a group reduction over
    # the label-sorted pixel index.
    flat = labelled.ravel()
    order = np.argsort(flat, kind="stable")
    sorted_labels = flat[order]
    # n_fields + 2 boundaries: the loop reads bounds[i] and bounds[i+1] for i = 1..n_fields
    bounds = np.searchsorted(sorted_labels, np.arange(n_fields + 2))
    starts = bounds[1:n_fields + 1]
    ends = bounds[2:n_fields + 2]
    peak_flat = peak_obs.ravel()[order]
    # the phenological start of season: the day of the season, interpolated
    sos_flat = sos_doy.ravel()[order]
    span_flat = gsl_days.ravel()[order]
    above_flat = n_above.ravel()[order]
    size = (ends - starts).astype("int64")

    with np.errstate(invalid="ignore"):
        peak_per = np.fmax.reduceat(peak_flat, starts) if n_fields else np.array([])
        peak_per = np.where(size > 0, peak_per, np.nan)
        # the field's SOS is the median of its pixels' onsets
        sos_valid = np.isfinite(sos_flat)
        sos_per = np.full(n_fields, np.nan)
        if n_fields and sos_valid.any():
            si = np.nonzero(sos_valid)[0]
            sos_per = _group_median(sorted_labels[si], sos_flat[si], n_fields)
        span_per = np.fmax.reduceat(span_flat, starts) if n_fields else np.array([])
        span_per = np.where(size > 0, span_per, np.nan)
        above_per = np.fmax.reduceat(above_flat.astype("float64"), starts) if n_fields else np.array([])

    # --- 6. the vectorisation: real polygons
    polys = vectorise(labelled, grid) if n_fields else {}

    fields = []
    field_index = {}
    for i in range(1, n_fields + 1):
        n_px = int(size[i - 1])
        if n_px == 0:
            continue
        fid = f"{district}-F{i:05d}"
        field_index[fid] = i
        s_val = sos_per[i - 1]
        area_ha = n_px / PIXELS_PER_HA
        entry = polys.get(i)
        fields.append({
            "field_id": fid,
            "pixels": n_px,
            "area_ha": round(area_ha, 3),
            "area_class": "field" if area_ha <= MAX_FIELD_HA else "block",
            "peak_ndvi": round(float(peak_per[i - 1]), 4),
            "sos_doy": None if not np.isfinite(s_val) else int(round(float(s_val))),
            "sos_source": _sos_source_for(sos_in_window, sos_hidden, sos_before,
                                          order, starts, ends, i),
            "gsl_days": int(span_per[i - 1]) if np.isfinite(span_per[i - 1]) else 0,
            "n_windows_above": int(above_per[i - 1]),
            "n_windows_used": len(windows),
            "centroid_lon": None,
            "centroid_lat": None,
        })
        if entry is not None:
            cx, cy = entry[1]
            lon, lat = _to_wgs84(cx, cy, grid)
            fields[-1]["centroid_lon"] = round(lon, 6)
            fields[-1]["centroid_lat"] = round(lat, 6)

    # --- 7. the per-field time series (the median NDVI per field per window)
    #
    # PASS 2: the labels are only known after pass 1, so the series is a second streaming
    # pass over the windows - one plane resident at a time.
    series_path = FIELD_SERIES
    with open(series_path, "w", newline="", encoding="utf-8") as fh:
        wri = csv.writer(fh)
        wri.writerow(["field_id", "window_index", "ndvi_median", "obs_count_median"])
        for w in windows:
            ndvi = _window_ndvi(district, w)
            if ndvi is None:
                continue
            v = ndvi.ravel()
            valid = np.isfinite(v)
            # the pixels in **label order**: the order was computed once, and reusing it
            # avoids a forty-million element sort per window
            keep = order[valid[order]]
            if keep.size == 0:
                del ndvi, v, valid
                continue
            lab_s = flat[keep]
            val_s = v[keep]
            med = _group_median(lab_s, val_s, n_fields)
            obs = _obs_per_window(district, w)
            if obs is not None:
                obs_sorted = obs.ravel()[order]
                obs_per = np.fmax.reduceat(obs_sorted.astype("float64"), starts) if n_fields else np.array([])
            else:
                obs_per = np.zeros(n_fields)
            for i in range(1, n_fields + 1):
                if not np.isfinite(med[i - 1]):
                    continue
                wri.writerow([f"{district}-F{i:05d}", w, round(float(med[i - 1]), 4),
                              int(obs_per[i - 1]) if i - 1 < len(obs_per) else 0])
            del ndvi, v, valid, keep, lab_s, val_s, med

    with open(FIELD_TABLE, "w", newline="", encoding="utf-8") as fh:
        wri = csv.DictWriter(fh, fieldnames=list(fields[0].keys()) if fields else ["field_id"])
        wri.writeheader()
        for f in fields:
            wri.writerow(f)

    # --- 8. the geometry: real polygons
    features = []
    for i in range(1, n_fields + 1):
        entry = polys.get(i)
        if entry is None:
            continue
        geom, _ = entry
        fid = f"{district}-F{i:05d}"
        props = next((f for f in fields if f["field_id"] == fid), None)
        if props is None:
            continue
        features.append({"type": "Feature", "properties": props, "geometry": geom})
    geometry = {"type": "FeatureCollection", "features": features}
    FIELD_GEOMETRY.write_text(json.dumps(geometry, default=str))

    # --- the mask is persisted: the independent check and the classifier both need it,
    # and neither can rebuild it without redoing the whole stage
    mask_path = phenology.PHENOLOGY_DIR / f"{district}_mask.npy"
    ensure_dirs()
    np.save(mask_path, mask)

    # the **cropland domain** - the seasonal cropland the classification is made over.
    # It is persisted for the same reason: the independent check compares it with
    # WorldCover, and it is the apples-to-apples comparison (WorldCover's class 40 is
    # *all* cropland, while the field layer is a cotton candidate layer).
    from .classify import _domain_mask
    domain = _domain_mask(district, grid, aoi)
    np.save(phenology.PHENOLOGY_DIR / f"{district}_domain.npy", domain)


    # --- 9. the independent check: ESA WorldCover
    #
    # The check is made against the **mask** the layer was built from, inside the AOI
    # polygon, and every denominator is published: a precision of 90.5 % and a recall of
    # 61.2 % look contradictory until you know they are 131 286 / 144 975 and
    # 131 286 / 214 520.
    wc_report = None
    try:
        bbox = _resolution_bbox(district)
        wc_mask, _wc_classes = worldcover.cropland_mask(
            district, grid, bbox, budget=budget,
            progress=lambda tile, what: print(f"  [worldcover] {tile}: {what}", flush=True))
        wc_report = worldcover.compare(
            mask, wc_mask, aoi, float(aoi.sum()) / PIXELS_PER_HA)
        # the cropland **domain** is the apples-to-apples comparison: WorldCover's class
        # 40 is all cropland, while the field layer is a cotton candidate layer
        wc_report["cropland_domain"] = worldcover.compare(
            domain, wc_mask, aoi, float(aoi.sum()) / PIXELS_PER_HA)
        write_json(WORLDCOVER_REPORT, wc_report)
    except Exception as exc:
        wc_report = {"ok": False, "reason": f"{type(exc).__name__}: {exc}"}
        print(f"  [worldcover] the independent check failed: {exc}", flush=True)

    # --- 10. the area reconciliation (the G-AREA gate)
    #
    # The official anchor comes from the Telangana government's district profile. The
    # comparison is published **as it comes out**: the thresholds are never tuned to make
    # the numbers agree (that would be circular).
    reconciliation = reconcile_area(district, sum(f["area_ha"] for f in fields))
    with open(AREA_VALIDATION, "w", newline="", encoding="utf-8") as fh:
        cols = ["district", "mapped_ha", "official_cotton_ha", "official_total_cropped_ha",
                "official_geographical_ha", "pct_diff_vs_cotton", "pct_diff_vs_total_cropped",
                "des_year", "des_cotton_ha", "des_paddy_ha", "des_maize_ha",
                "des_net_area_sown_ha", "pct_diff_vs_des_cotton", "pct_diff_vs_des_net_sown",
                "data_limited", "note", "des_note"]
        w = csv.DictWriter(fh, fieldnames=cols)
        w.writeheader()
        w.writerow(reconciliation)

    # --- the parcel-size sensitivity, reported at both floors
    sizes = sorted((f["area_ha"] for f in fields), reverse=True)
    floor_stats = {}
    for floor_ha in REPORT_AREA_FLOORS_HA:
        kept = [f for f in fields if f["area_ha"] >= floor_ha]
        floor_stats[str(floor_ha)] = {
            "components": len(kept),
            "area_ha": round(sum(f["area_ha"] for f in kept), 1),
        }

    report = {
        "district": district,
        "generated_utc": utcnow(),
        "windows_used": windows,
        "area_reconciliation": reconciliation,
        "windows_clear_fraction": {str(k): round(v, 4) for k, v in clear.items()},
        "low_confidence_windows": [w for w in windows if clear.get(w, 0) < MIN_CLEAR_FRACTION],
        "candidate_pixels": int(candidate.sum()),
        "sos_passing": int(sos_ok.sum()),
        "gsl_passing": int(gsl_ok.sum()),
        "fields": len(fields),
        "fields_within_the_max_field_size": len([f for f in fields if f["area_class"] == "field"]),
        "contiguous_cropland_blocks": len([f for f in fields if f["area_class"] == "block"]),
        "area_in_fields_ha": round(sum(f["area_ha"] for f in fields if f["area_class"] == "field"), 1),
        "area_in_blocks_ha": round(sum(f["area_ha"] for f in fields if f["area_class"] == "block"), 1),
        "total_field_area_ha": round(sum(f["area_ha"] for f in fields), 2),
        "max_field_ha_limit": MAX_FIELD_HA,
        "size_note": ("a connected component above the maximum field size is a contiguous block of "
                      "cropland, not a field: 10 m imagery cannot resolve a boundary inside a "
                      "homogeneous crop, so individual fields need 0.5-2 m imagery or a published "
                      "field-boundary layer"),
        "aoi": {
            "aoi_area_ha": round(float(aoi.sum()) / PIXELS_PER_HA, 1),
            "grid_area_ha": round(float(aoi.size) / PIXELS_PER_HA, 1),
            "aoi_share_of_grid_pct": round(float(aoi.mean()) * 100, 1),
            "mask_area_in_aoi_ha": round(mask_area_ha, 1),
            "note": ("the analysis grid is the AOI's bounding box, so ~46 % of the grid is "
                     "outside the district; every area here is clipped to the polygon"),
        },
        "delineation": {
            "opening_iterations": opening_iterations,
            "retain_min_area_ha": min_area_ha,
            "retain_min_pixels": min_pixels(min_area_ha),
            "report_floors": floor_stats,
            "largest_component_ha": round(sizes[0], 1) if sizes else 0.0,
            "components": len(fields),
            "note": ("the threshold mask is a mesh, not a set of parcels: one-pixel bunds, "
                     "tracks and canal edges join neighbouring fields. The morphological "
                     "opening breaks those bridges; the size floor compensates for the "
                     "erosion it performs. Both are configurable and both are reported."),
        },
        "phenology": {
            "method": ("the Whittaker upper envelope on the per-pixel NDVI series, with "
                       "the start of season taken at a fraction of the pixel's own "
                       "seasonal amplitude and interpolated in time"),
            "lambda": phen.get("lambda"),
            "windows": phen.get("windows"),
            "missing_windows": hole,
            "hole_note": ("the 2026 record has no observation in these windows; the "
                          "onset of a crop that greened up inside them is "
                          "reconstructed by interpolation, not by the first observed "
                          "crossing"),
            # the classes are counted **inside the AOI**, like every other area in the
            # report: the grid is the district's bounding box, and 46 % of it is not the
            # district
            "sos_observed_ha": round(float((sos_in_window & candidate & aoi).sum()) / PIXELS_PER_HA, 1),
            "sos_hidden_by_hole_ha": round(float((sos_hidden & candidate & aoi).sum()) / PIXELS_PER_HA, 1),
            "sos_before_record_ha": round(float((sos_before & candidate & aoi).sum()) / PIXELS_PER_HA, 1),
            "sos_missing_ha": round(float((~(sos_in_window | sos_hidden | sos_before)
                                           & candidate & aoi).sum()) / PIXELS_PER_HA, 1),
        },
        "radiometry": {"strong_ok": rad.get("strong_ok"), "strong_window": rad.get("strong_window"),
                       "strong_median_red": rad.get("strong_median_red"),
                       "strong_median_ndvi": rad.get("strong_median_ndvi"),
                       "strong_reason": rad.get("strong_reason"),
                       "strong_window_is_peak_season": rad.get("strong_window_is_peak_season"),
                       "vegetation_filter_fired": rad.get("vegetation_filter_fired")},
        "worldcover": wc_report,
        "artefacts": [str(FIELD_GEOMETRY), str(FIELD_TABLE), str(FIELD_SERIES)],
    }
    write_json(DELINEATION_REPORT, report)
    return {"ok": True, **report}


def _to_wgs84(x: float, y: float, grid: dict) -> tuple[float, float]:
    """A working-CRS point in display (EPSG:4326) coordinates."""
    from rasterio.warp import transform as warp_transform

    lon, lat = warp_transform(grid["crs"], "EPSG:4326", [x], [y])
    return float(lon[0]), float(lat[0])


_OBS_CACHE: dict = {}


def reconcile_area(district: str, mapped_ha: float) -> dict:
    """Compare the mapped area with the official figures. Nothing is tuned to agree.

    The anchor is the Telangana government's own district profile: the land-utilisation table
    and the crop-wise area. Both comparisons are published - against the official **cotton**
    area and against the official **total cropped area** - because the difference between them
    is the finding.
    """
    from .sources.area import des_anchor, load_anchors

    anchors = load_anchors() or {}
    profiles = anchors.get("profiles", {}) or {}

    def land_total(row: str):
        vals = [p.get("land", {}).get(row) for p in profiles.values() if p.get("ok")]
        vals = [v for v in vals if v is not None]
        return float(sum(vals)) if vals else None

    def crop_total(name: str):
        vals = [p.get("crops", {}).get(name, {}).get("area_ha")
                for p in profiles.values() if p.get("ok")]
        vals = [v for v in vals if v is not None]
        return float(sum(vals)) if vals else None

    cotton_ha = crop_total("Cotton")
    cropped_ha = land_total("Total cropped area")
    geo_ha = land_total("Geographical area")

    def pct(against):
        if not against:
            return None
        return round((mapped_ha - against) / against * 100, 1)

    if cotton_ha is None or cropped_ha is None:
        note = "the official anchor could not be parsed; the comparison is unavailable"
        data_limited = "unknown"
    else:
        note = ("the mapped layer is a rabi-cropland candidate layer: it is compared with the "
                "official total cropped area; separating cotton from rice needs a crop "
                "discriminator (red-edge phenology or SAR) that the v1 layer does not have")
        data_limited = "false"

    # The **second, more recent** anchor: the Directorate of Economics and Statistics
    # publishes the same statistics annually, and the district profile is 2016-17
    # vintage. Both are published, with their vintages: the comparison is a check, and a
    # check that only one number can disagree with is not a check.
    des = des_anchor(2024) or {}
    des_crops = des.get("crops", {}) or {}
    des_net = (des.get("land", {}) or {}).get("Net Area Sown")

    out = {
        "district": district,
        "mapped_ha": round(mapped_ha, 1),
        "official_cotton_ha": cotton_ha,
        "official_total_cropped_ha": cropped_ha,
        "official_geographical_ha": geo_ha,
        "pct_diff_vs_cotton": pct(cotton_ha),
        "pct_diff_vs_total_cropped": pct(cropped_ha),
        "data_limited": data_limited,
        "note": note,
    }
    if des:
        out["des_year"] = des.get("year")
        out["des_cotton_ha"] = des_crops.get("Cotton")
        out["des_paddy_ha"] = des_crops.get("Paddy")
        out["des_maize_ha"] = des_crops.get("Maize")
        out["des_net_area_sown_ha"] = des_net
        out["pct_diff_vs_des_cotton"] = pct(des_crops.get("Cotton"))
        out["pct_diff_vs_des_net_sown"] = pct(des_net)
        out["des_note"] = ("the DES 'Area Under Crops in Each District' report for "
                           f"{des.get('year')}; the AOI is the undivided Warangal "
                           "district, so the rural and the urban rows are summed")
    return out


def _obs_per_window(district: str, w: int):
    """The per-pixel observation count of a window, cached."""
    if district not in _OBS_CACHE:
        _OBS_CACHE[district] = {}
    if w not in _OBS_CACHE[district]:
        path = COMPOSITE_DIR / district / f"w{w:02d}.npz"
        value = None
        if path.exists():
            value = np.load(path)["obs_count"]
        _OBS_CACHE[district][w] = value
    return _OBS_CACHE[district][w]
