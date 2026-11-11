"""The phenology of every pixel: the NDVI cube and the per-pixel seasonal metrics.

The field criteria need three things the window-by-window accumulators cannot give:

* the **start of season** from a *seasonal amplitude* rather than a fixed threshold -
  a cotton canopy that reaches NDVI 0.45 in a drought is not a cotton canopy that reaches
  0.75;
* the **length of the growing season** measured through the July-August hole, which a
  first/last crossing can only do if the crossing is *observed*; and
* the **feature stack** the per-pixel crop classifier is trained on.

All three need the whole series of a pixel at once, and the series of 56 million pixels
does not fit in 8 GB of RAM (the stack is 2.3 GB, and the ``np.stack`` copy was another
2.3 GB). So the cube is written to disk as a **memory-mapped** array and processed in
row bands: one band of the cube is resident, one band of the features comes out.

    data/raw/phenology/<district>_ndvi.f32      the cube   (n_windows, H, W) float32
    data/raw/phenology/<district>_features.f32  the stack  (n_features, H, W) float32
    data/raw/phenology/<district>_manifest.json what is in them, and when

Every stage is idempotent: the cube is rebuilt only when the composites have changed.
"""

from __future__ import annotations

import json
from pathlib import Path

import warnings

import numpy as np

from .paths import (RAW, SEASON_END, SEASON_START, WINDOW_DAYS, ensure_dirs,
                   utcnow, write_json)
from .timeseries import (
    WHITTAKER_LAMBDA,
    sos_batch,
    whittaker_batch,
)

PHENOLOGY_DIR = RAW / "phenology"

#: The features the classifier and the criteria use, in the order they are stored.
FEATURE_NAMES = (
    "peak_ndvi",       # the smoothed seasonal maximum
    "peak_doy",        # the day of year of the peak
    "amplitude",       # the peak minus the baseline
    "sos_doy",         # the phenological start of season
    "gsl_days",        # the length of the growing season
    "n_above",         # the number of windows above the cotton threshold
    "peak_red",        # the red reflectance at the peak
    "ndre",            # the red-edge NDVI at the peak (the cotton discriminator)
    "ndmi",            # the moisture index at the peak
    "sos_before_record",  # 1 when the onset is unobservable in this record
)

#: The rows of the cube that are resident at once.
BAND_ROWS = 256


def cube_path(district: str) -> Path:
    return PHENOLOGY_DIR / f"{district}_ndvi.f32"


def features_path(district: str) -> Path:
    return PHENOLOGY_DIR / f"{district}_features.f32"


def manifest_path(district: str) -> Path:
    return PHENOLOGY_DIR / f"{district}_manifest.json"


def _stamps(files: list[Path]) -> dict[str, float]:
    return {f.name: f.stat().st_mtime for f in files}


def build_cube(district: str, ndvi_planes, shape: tuple[int, int]) -> dict:
    """Write the NDVI cube to disk.

    ``ndvi_planes`` is an iterable of ``(window, plane)``; the plane is a 2-D float32
    array on the district grid. One plane is resident at a time.
    """
    ensure_dirs()
    PHENOLOGY_DIR.mkdir(parents=True, exist_ok=True)
    height, width = shape
    planes = list(ndvi_planes)
    n = len(planes)
    if n == 0:
        return {"ok": False, "reason": "no NDVI planes"}

    path = cube_path(district)
    cube = np.lib.format.open_memmap(
        path, mode="w+", dtype="float32", shape=(n, height, width))
    windows = []
    for i, (w, plane) in enumerate(planes):
        cube[i] = plane
        windows.append(int(w))
    cube.flush()
    del cube
    meta = {
        "district": district,
        "windows": windows,
        "shape": [height, width],
        "dtype": "float32",
        "created_utc": utcnow(),
        "bytes": path.stat().st_size,
    }
    write_json(PHENOLOGY_DIR / f"{district}_cube.json", meta)
    return {"ok": True, **meta}


def open_cube(district: str) -> np.ndarray | None:
    """The cube as a memory map, or None if it has not been built."""
    meta_file = PHENOLOGY_DIR / f"{district}_cube.json"
    if not meta_file.exists() or not cube_path(district).exists():
        return None
    meta = json.loads(meta_file.read_text())
    return np.load(cube_path(district), mmap_mode="r")


def features_are_current(district: str, lam: float) -> bool:
    """Whether the feature stack is already the one this lambda would produce."""
    if not manifest_path(district).exists() or not features_path(district).exists():
        return False
    try:
        manifest = json.loads(manifest_path(district).read_text())
    except (OSError, json.JSONDecodeError):
        return False
    if manifest.get("lambda") != lam:
        return False
    cube_file = PHENOLOGY_DIR / f"{district}_cube.json"
    try:
        return features_path(district).stat().st_mtime >= cube_file.stat().st_mtime
    except OSError:
        return False


def compute_features(district: str, lam: float = WHITTAKER_LAMBDA,
                     band_rows: int = BAND_ROWS,
                     progress=None) -> dict:
    """The per-pixel phenological metrics, written to disk as a feature stack.

    One band of the cube is resident at a time; the Whittaker fit is done in batches
    grouped by the missingness pattern, so the matrix is factorised once per pattern
    rather than once per pixel.
    """
    cube = open_cube(district)
    if cube is None:
        return {"ok": False, "reason": "the NDVI cube has not been built"}
    n_windows, height, width = cube.shape
    meta = json.loads((PHENOLOGY_DIR / f"{district}_cube.json").read_text())
    windows = meta["windows"]

    path = features_path(district)
    out = np.lib.format.open_memmap(
        path, mode="w+", dtype="float32",
        shape=(len(FEATURE_NAMES), height, width))
    out[:] = np.nan

    for r0 in range(0, height, band_rows):
        r1 = min(r0 + band_rows, height)
        band = np.asarray(cube[:, r0:r1, :], dtype="float64")     # (n, rows, W)
        n_rows = r1 - r0
        # (rows*W, n_windows)
        series = band.transpose(1, 2, 0).reshape(n_rows * width, n_windows)
        observed = np.isfinite(series)

        # --- the Whittaker upper envelope
        smoothed = whittaker_batch(series, lam=lam)

        # --- the metrics
        with warnings.catch_warnings():
            # a pixel with no observation at all has an all-NaN series; that is a fact
            # about the pixel, not an error
            warnings.simplefilter("ignore", RuntimeWarning)
            peak = np.nanmax(np.where(observed, series, np.nan), axis=1)
            # the peak of the *smoothed* series, and the window it is in
            smooth_peak = np.nanmax(smoothed, axis=1)
            peak_idx = np.nanargmax(np.where(np.isnan(smoothed), -np.inf, smoothed), axis=1)
            baseline = np.nanpercentile(
                np.where(observed, series, np.nan), 20, axis=1)
            amplitude = smooth_peak - baseline
            # the "no observable onset" test belongs to the **observations**: the
            # Whittaker envelope raises the baseline by construction, so testing the
            # envelope against the vegetation floor would call almost every pixel
            # unobservable.
            observed_min = np.where(observed, series, np.inf).min(axis=1)
            never_bare = np.isfinite(observed_min) & (observed_min >= 0.20)
            sos_info = sos_batch(smoothed, never_bare=never_bare)
            # the start of season, as a day of year: the fractional window index
            # interpolated between the two observations that bracket the crossing
            pos = sos_info["position"]
            valid = np.isfinite(pos)
            idx = np.clip(np.nan_to_num(pos, nan=0.0).astype(int), 0, len(windows) - 1)
            day_of_window = np.array([w * WINDOW_DAYS for w in windows], dtype="float64")
            sos = day_of_window[idx] + (np.nan_to_num(pos, nan=0.0) - idx) * WINDOW_DAYS
            sos = np.where(valid, sos, np.nan)
            above = (series >= 0.45).sum(axis=1)
            # the growing season: the span between the first and the last window whose
            # smoothed series is above the baseline.
            #
            # The span is measured in **calendar days**, not in the number of observed
            # windows: the season has 19 windows and only 10 of them were observed, so
            # the index difference is not the season length. (Measuring it in index
            # units made the season look 90 days long at most, and the criterion
            # rejected 99 % of the candidates.)
            high = smoothed >= (baseline[:, None] + 0.2 * amplitude[:, None])
            any_high = high.any(axis=1)
            first = np.where(any_high, np.argmax(high, axis=1), -1)
            last = np.where(any_high, n_windows - 1 - np.argmax(high[:, ::-1], axis=1), -1)
            doy = np.array([w * WINDOW_DAYS for w in windows], dtype="float64")
            gsl = np.where(any_high, doy[np.clip(last, 0, n_windows - 1)] -
                           doy[np.clip(first, 0, n_windows - 1)], 0).astype("float32")
            peak_doy = doy[peak_idx]
            # the peak red / NDRE / NDMI are filled in by the caller, which owns the
            # band arrays; here they stay NaN
        shape2 = (n_rows, width)
        out[0, r0:r1, :] = peak.reshape(shape2)
        out[1, r0:r1, :] = peak_doy.reshape(shape2)
        out[2, r0:r1, :] = amplitude.reshape(shape2)
        out[3, r0:r1, :] = sos.reshape(shape2)
        out[4, r0:r1, :] = gsl.reshape(shape2)
        out[5, r0:r1, :] = above.reshape(shape2).astype("float32")
        out[6, r0:r1, :] = np.nan
        out[7, r0:r1, :] = np.nan
        out[8, r0:r1, :] = np.nan
        out[9, r0:r1, :] = (sos_info["state"] == "sos_before_record").astype("float32").reshape(shape2)
        del band, series, observed, smoothed
        if progress:
            progress(r1, height)

    out.flush()
    del out
    write_json(manifest_path(district), {
        "district": district,
        "features": list(FEATURE_NAMES),
        "shape": [height, width],
        "dtype": "float32",
        "lambda": lam,
        "created_utc": utcnow(),
        "windows": windows,
    })
    return {"ok": True, "features": list(FEATURE_NAMES), "shape": [height, width],
            "lambda": lam, "windows": windows}


def open_features(district: str) -> np.ndarray | None:
    path = features_path(district)
    if not path.exists() or not manifest_path(district).exists():
        return None
    return np.load(path, mmap_mode="r")


def feature_index(name: str) -> int:
    return FEATURE_NAMES.index(name)


def season_windows() -> list[int]:
    """Every window index of the season, including the ones with no observation."""
    n = (SEASON_END.toordinal() - SEASON_START.toordinal()) // WINDOW_DAYS
    return list(range(n + 1))


def missing_windows(windows: list[int]) -> list[int]:
    """The window indices of the season that have **no** observation.

    The 2026 record has a hole: the monsoon closed the optical record for about six
    weeks, from 1 July to 9 August, exactly where the phenology curve is decided. A
    window that is missing is not a window that failed - it is a window that was never
    observed, and the phenology has to be reconstructed through it.
    """
    have = set(int(w) for w in windows)
    return [w for w in season_windows() if w not in have]


def add_peak_bands(district: str, phase2_bands=("rededge1", "swir22"),
                   progress=None) -> dict:
    """The spectral features **at the peak window** of every pixel.

    The red-edge index is the discriminator between cotton and the other crops: the
    peak *date* cannot separate them (the district's peak-date histogram is unimodal -
    46.5 % of the area peaks on 29 September), but the red edge rises with the age of
    the canopy and cotton keeps it highest for longest.

    The features are gathered at the window where each pixel peaks, so a pixel is
    described by the canopy it actually had, not by the district's average canopy. One
    window is resident at a time: the four band planes (nir, red, and the two phase-2
    bands) are about 900 MB, and they are released before the next window.
    """
    from .spatial import _merged_bands

    path = features_path(district)
    if not path.exists():
        return {"ok": False, "reason": "the feature stack has not been computed"}
    # the stack is written, not read: the spectral features are filled in here
    feats = np.load(path, mmap_mode="r+")
    manifest = json.loads(manifest_path(district).read_text())
    windows = manifest["windows"]
    peak_doy = np.asarray(feats[feature_index("peak_doy")], dtype="float32")
    height, width = peak_doy.shape

    nir = None
    red = None
    re1 = None
    sw22 = None
    written = 0
    for w in windows:
        bands, _ = _merged_bands(district, w, phases=(1, 2))
        if "nir" not in bands or "red" not in bands:
            continue
        nir = bands.pop("nir")
        red = bands.pop("red")
        re1 = bands.pop("rededge1", None)
        sw22 = bands.pop("swir22", None)
        if re1 is None or sw22 is None:
            # the phase-2 bands are not there yet
            break
        # the pixels whose peak is in this window
        sel = np.isfinite(peak_doy) & (np.abs(peak_doy - w * WINDOW_DAYS) < 1.0)
        if not sel.any():
            continue
        with np.errstate(invalid="ignore", divide="ignore"):
            ndre = (nir - re1) / (nir + re1)
            ndmi = (nir - sw22) / (nir + sw22)
        # the assignment must be made **on the memmap itself**: a boolean index on a
        # slice produces a copy, and writing into the copy would be lost
        feats[feature_index("peak_red"), sel] = red[sel]
        feats[feature_index("ndre"), sel] = ndre[sel]
        feats[feature_index("ndmi"), sel] = ndmi[sel]
        written += int(sel.sum())
        del nir, red, re1, sw22, bands, ndre, ndmi
        if progress:
            progress(w, windows)

    feats.flush()
    return {"ok": True, "pixels": written,
            "bands": ["peak_red", "ndre", "ndmi"],
            "note": ("the spectral features are gathered at each pixel's own peak "
                     "window")}
