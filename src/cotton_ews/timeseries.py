"""Temporal processing: Whittaker smoothing and the phenological metrics.

**Why smoothing.** The composite NDVI series of a single parcel is not the crop's signal;
it is the crop's signal plus the atmosphere's. Atmospheric perturbation is a *negative*
bias, so the Whittaker **upper-envelope** smoother (Atzberger & Eilers 2011a/b) is the
right tool: it fits a curve that passes through the observations and never below them, so
a cloud-contaminated observation pulls the fit down only where the fit is already lower
than the noise floor.

The effect on the delineation is large. Measured on the largest Warangal component, the
peak-window groups inside it were **spatially interleaved** - which is what a
noise-driven feature looks like:

| series | pieces in the largest block | largest coherent piece | coherent share (>= 1 ha) |
|---|---|---|---|
| raw composite | 24,503 | 598 ha | 61.7 % |
| Whittaker lambda = 30 | 21,802 | 954 ha | 58.5 % |
| **Whittaker lambda = 100** | **4,156** | **7,889 ha** | **88.1 %** |
| Whittaker lambda = 300 | 1,516 | 13,087 ha | 94.8 % |

**Why the solver is grouped by missingness pattern.** The Whittaker system is
``(W + lambda D'D) z = W y`` with ``W`` the diagonal of the observation mask. The
upper-envelope iteration *replaces* an observation that falls below the fit with the fit,
but it never changes *whether* the observation exists. So ``W`` is constant across the
iterations and depends only on the **missingness pattern**. With 13 windows there are at
most 8192 patterns, and in practice a handful. Solving once per pattern instead of once
per pixel turns a 56.7-million-pixel job into a few hundred matrix solves.
"""

from __future__ import annotations

import numpy as np

from .paths import (
    WHITTAKER_BATCH,
    WHITTAKER_ITERATIONS,
    WHITTAKER_LAMBDA,
    WHITTAKER_ORDER,
)


#: The ridge added to the diagonal of the Whittaker system.
#:
#: The second-difference penalty does not constrain the end points of the series, so a
#: series whose first or last observation is missing leaves the system singular. The
#: ridge is a condition number, not a prior: at 1e-8 it does not move the fit.
WHITTAKER_RIDGE = 1e-8


def _penalty(n_windows: int, order: int) -> np.ndarray:
    """The roughness penalty matrix ``D'D`` for the difference operator."""
    if order == 2:
        d = np.diff(np.eye(n_windows), n=2, axis=0)
    elif order == 1:
        d = np.diff(np.eye(n_windows), n=1, axis=0)
    else:
        raise ValueError(f"unsupported Whittaker order {order}")
    return d.T @ d


def _whittaker_core(y: np.ndarray, observed: np.ndarray, lam: float,
                    order: int, iterations: int) -> np.ndarray:
    """The Whittaker fit of one series, at **every** position.

    The missing positions get the value the smooth curve takes there, which is what the
    cross-validation needs (it predicts the held-out observation). The presentation
    wrapper masks them.
    """
    n = y.size
    pen = _penalty(n, order)
    w = observed.astype("float64")
    cur = np.where(observed, y, 0.0)
    # The ridge: the roughness penalty does not constrain the two end points, so a
    # series whose first or last observation is missing leaves the matrix singular.
    # The ridge is small enough not to move the fit (it is a condition number, not a
    # prior) and large enough to make the solve well posed.
    a = lam * pen + np.diag(w) + WHITTAKER_RIDGE * np.eye(n)
    z = np.linalg.solve(a, w * cur)
    for _ in range(max(0, iterations - 1)):
        # the upper envelope: an observation below the fit is replaced by the fit
        cur = np.where(observed, np.maximum(y, z), 0.0)
        z = np.linalg.solve(a, w * cur)
    return z


def whittaker_upper(y: np.ndarray, lam: float = WHITTAKER_LAMBDA,
                    order: int = WHITTAKER_ORDER,
                    iterations: int = WHITTAKER_ITERATIONS) -> np.ndarray:
    """The Whittaker upper envelope of a single series.

    ``y`` is a 1-D array with NaN for the missing observations. The result has the same
    shape; the missing positions are NaN.
    """
    y = np.asarray(y, dtype="float64")
    observed = np.isfinite(y)
    if not observed.any():
        return y.copy()
    z = _whittaker_core(y, observed, lam, order, iterations)
    z[~observed] = np.nan
    return z


def whittaker_batch(y: np.ndarray, lam: float = WHITTAKER_LAMBDA,
                    order: int = WHITTAKER_ORDER,
                    iterations: int = WHITTAKER_ITERATIONS,
                    batch: int = WHITTAKER_BATCH,
                    keep_missing: bool = False) -> np.ndarray:
    """The Whittaker upper envelope of a batch of series.

    ``y`` is ``(n_series, n_windows)`` with NaN for the missing observations. The series
    are grouped by their missingness pattern, so the matrix is factorised once per
    pattern rather than once per pixel.

    Returns an array of the same shape.
    """
    y = np.asarray(y, dtype="float64")
    if y.ndim != 2:
        raise ValueError(f"expected a 2-D array, got shape {y.shape}")
    n_series, n_windows = y.shape
    out = np.full_like(y, np.nan)
    if n_series == 0:
        return out

    observed = np.isfinite(y)
    # a unique key per missingness pattern
    weights = (1 << np.arange(n_windows)).astype("int64")
    keys = observed.astype("int64") @ weights
    order_idx = np.argsort(keys, kind="stable")
    keys_sorted = keys[order_idx]
    # the boundaries of each pattern group
    boundaries = np.nonzero(np.diff(keys_sorted))[0] + 1
    groups = np.split(order_idx, boundaries)

    pen = _penalty(n_windows, order)
    for group in groups:
        if group.size == 0:
            continue
        w = observed[group].astype("float64")
        cur = np.where(observed[group], y[group], 0.0)
        # the mask is the same for every pixel in the group, so build A once
        a = lam * pen + np.diag(w[0]) + WHITTAKER_RIDGE * np.eye(n_windows)
        z = np.linalg.solve(a, (w * cur).T).T
        for _ in range(max(0, iterations - 1)):
            cur = np.where(observed[group], np.maximum(y[group], z), 0.0)
            z = np.linalg.solve(a, (w * cur).T).T
        if not keep_missing:
            # the missing positions carry no information: the solve leaves them at zero
            z[~observed[group]] = np.nan
        out[group] = z
    return out


def select_lambda(y: np.ndarray,
                  candidates=(0.3, 1.0, 3.0, 10.0, 30.0, 100.0, 300.0, 1000.0),
                  hold_every: int = 3, order: int = WHITTAKER_ORDER,
                  iterations: int = WHITTAKER_ITERATIONS) -> dict:
    """Choose lambda by **held-out cross-validation**.

    Every ``hold_every``-th observation is held out, the series is fitted to the rest,
    and the error at the held-out points is measured. The lambda that predicts the
    unseen observations best wins.

    This matters. The lambda quoted in the source investigation (100) was measured on a
    *13-point* series with a raw second-difference penalty, and it turns the fit into a
    straight line - which raises any "spatial coherence" score trivially, because a
    constant peak date is perfectly coherent, while destroying the signal. **The
    coherence metric is not a valid criterion for lambda**; predicting held-out
    observations is. The candidate grid is therefore log-spaced and wide, because the
    usable range depends on the penalty normalisation and on the series length.
    """
    y = np.asarray(y, dtype="float64")
    finite = np.isfinite(y)
    n = y.size
    hold = np.zeros(n, dtype=bool)
    hold[::hold_every] = True
    hold &= finite
    if hold.sum() == 0 or finite.sum() - hold.sum() < 2:
        return {"lambda": WHITTAKER_LAMBDA, "cv_rmse": {}, "note": "not enough observations to cross-validate"}
    scores = {}
    hold_idx = np.nonzero(hold)[0]
    for lam in candidates:
        errs = []
        for i in hold_idx:
            masked = y.copy()
            masked[i] = np.nan
            observed = np.isfinite(masked)
            fitted = _whittaker_core(masked, observed, float(lam), order, iterations)
            errs.append(float(fitted[i] - y[i]))
        if errs:
            scores[float(lam)] = float(np.sqrt(np.mean(np.square(errs))))
    if not scores:
        return {"lambda": WHITTAKER_LAMBDA, "cv_rmse": {}, "note": "the fit produced no prediction"}
    best = min(scores, key=scores.get)
    return {"lambda": float(best), "cv_rmse": {str(k): round(v, 5) for k, v in scores.items()}}


# ------------------------------------------------------------------ the phenology
SOS_BEFORE_RECORD = "sos_before_record"
SOS_OBSERVED = "sos_observed"
SOS_MISSING = "sos_missing"


def season_amplitude(y: np.ndarray) -> np.ndarray:
    """The seasonal amplitude of a series: the peak minus the baseline.

    The baseline is the minimum observed value, which for a crop series is the dry-season
    or bare-soil level. Using the minimum rather than the first observation keeps the
    amplitude meaningful when the record starts mid-season.
    """
    y = np.asarray(y, dtype="float64")
    finite = np.isfinite(y)
    if not finite.any():
        return np.full(y.shape, np.nan)
    peak = np.max(y[finite])
    base = np.min(y[finite])
    return peak - base


#: A pixel that is vegetated at **every** observation has no observable onset: the record
#: simply does not contain the pre-crop baseline. This is the threshold that decides it.
VEGETATION_FLOOR = 0.20


def sos_from_series(y: np.ndarray, fractions=(0.20, 0.30),
                     vegetation_floor: float = VEGETATION_FLOOR) -> dict:
    """The start of season from a **seasonal amplitude**, not a fixed threshold.

    A fixed threshold (NDVI 0.20) is a date test in disguise: it rejects every pixel that
    was already green when the record began, which is exactly the population the
    observation record cannot describe. Measured against WorldCover cropland, the literal
    window deleted **140,099 ha** of real cropland, of which **120,177 ha** were already
    green (NDVI 0.24) at the record's start.

    So there are two cases, and they are distinguished **structurally**, not by a date:

    * a pixel that is vegetated at *every* observation never shows its pre-crop baseline,
      so its onset is unobservable in this record: :data:`SOS_BEFORE_RECORD`. That is a
      legitimate class, not a failure, and it is reported as such;
    * otherwise the threshold is relative to the pixel's own seasonal amplitude, and the
      crossing is **interpolated** between the two observations that bracket it, so the
      date does not jump by a whole revisit interval between neighbouring pixels.

    Returns a dict with one entry per amplitude fraction.
    """
    y = np.asarray(y, dtype="float64")
    finite = np.isfinite(y)
    out = {}
    amp = float(season_amplitude(y)) if finite.any() else float("nan")
    # the onset is unobservable if the pixel never dropped below the vegetation floor
    never_bare = bool(finite.any()) and float(np.min(y[finite])) >= vegetation_floor
    for frac in fractions:
        entry = {
            "fraction": frac,
            "state": SOS_MISSING,
            "index": -1,
            "position": float("nan"),   # the fractional position inside the window
            "value": float("nan"),
        }
        if not finite.any() or not np.isfinite(amp) or amp <= 0:
            out[round(frac, 4)] = entry
            continue
        if never_bare:
            entry["state"] = SOS_BEFORE_RECORD
            entry["index"] = 0
            entry["value"] = float(y[np.nonzero(finite)[0][0]])
            out[round(frac, 4)] = entry
            continue
        base = float(np.min(y[finite]))
        threshold = base + frac * amp
        idx = np.nonzero(finite & (y >= threshold))[0]
        if idx.size == 0:
            out[round(frac, 4)] = entry
            continue
        first = int(idx[0])
        # interpolate the crossing between the previous observation and this one
        prev = first - 1
        while prev >= 0 and not finite[prev]:
            prev -= 1
        if prev < 0:
            entry["state"] = SOS_BEFORE_RECORD
            entry["index"] = 0
            entry["value"] = float(y[first])
        else:
            y0, y1 = float(y[prev]), float(y[first])
            if y1 == y0:
                pos = float(first)
            else:
                pos = prev + (threshold - y0) / (y1 - y0)
            entry["state"] = SOS_OBSERVED
            entry["index"] = first
            entry["position"] = pos
            entry["value"] = float(y[first])
        out[round(frac, 4)] = entry
    return out


def season_metrics(y: np.ndarray) -> dict:
    """The per-pixel phenological metrics of one series.

    ``integral`` is the area under the curve above the baseline; ``integral_after_peak``
    separates an abrupt harvest (the curve collapses) from in-place senescence (the curve
    decays slowly) - a distinction that matters for the pest model, because a harvest is
    not a pest event.
    """
    y = np.asarray(y, dtype="float64")
    finite = np.isfinite(y)
    out = {
        "peak": float("nan"),
        "peak_index": -1,
        "integral": float("nan"),
        "integral_after_peak": float("nan"),
        "length": 0,
        "rate_up": float("nan"),
        "rate_down": float("nan"),
    }
    if not finite.any():
        return out
    base = float(np.min(y[finite]))
    peak_idx = int(np.argmax(np.where(finite, y, -np.inf)))
    out["peak"] = float(y[peak_idx])
    out["peak_index"] = peak_idx
    out["integral"] = float(np.nansum(np.where(finite, y - base, 0.0)))
    tail = np.where(finite, y - base, 0.0)[peak_idx:]
    out["integral_after_peak"] = float(np.nansum(tail))
    above = finite & (y >= base + 0.2 * (out["peak"] - base))
    out["length"] = int(above.sum())
    diffs = np.diff(y)
    diffs = diffs[np.isfinite(diffs)]
    if diffs.size:
        out["rate_up"] = float(np.nanmax(diffs))
        out["rate_down"] = float(np.nanmin(diffs))
    return out


def sos_batch(y: np.ndarray, fraction: float = 0.30,
              vegetation_floor: float = VEGETATION_FLOOR,
              never_bare: np.ndarray | None = None) -> dict:
    """The start of season of many series at once - the vectorised twin of
    :func:`sos_from_series`.

    ``y`` is ``(n_series, n_windows)`` with NaN for the missing observations. The rules
    are the same, and they matter:

    * a pixel that is vegetated at **every** observation has no observable onset, so its
      start of season is the start of the record (:data:`SOS_BEFORE_RECORD`);
    * the threshold is relative to the pixel's **own** seasonal amplitude, not a fixed
      NDVI, and the crossing is **interpolated** between the two observations that
      bracket it, so the date does not jump by a whole revisit interval between
      neighbouring pixels.

    Returns a dict of arrays: ``position`` (the fractional window index, NaN when there
    is no crossing), ``index``, ``state``, ``amplitude`` and ``base``.
    """
    y = np.asarray(y, dtype="float64")
    if y.ndim != 2:
        raise ValueError(f"expected a 2-D array, got shape {y.shape}")
    finite = np.isfinite(y)
    any_finite = finite.any(axis=1)
    rows = np.arange(y.shape[0])

    big = np.where(finite, y, -np.inf).max(axis=1)
    small = np.where(finite, y, np.inf).min(axis=1)
    small = np.where(any_finite, small, np.nan)
    amp = big - small
    if never_bare is None:
        never_bare = any_finite & (small >= vegetation_floor)
    else:
        # The caller can decide the "no observable onset" test on a **different** series.
        # That matters when the series being analysed is the Whittaker upper envelope:
        # the envelope raises the baseline by construction, so testing it against the
        # vegetation floor would call almost every pixel unobservable. The test belongs
        # to the *observations*.
        never_bare = np.asarray(never_bare, dtype=bool) & any_finite

    threshold = small + fraction * amp
    crossed = finite & (y >= threshold[:, None])
    has = crossed.any(axis=1)
    first = np.argmax(crossed, axis=1)

    idx = np.arange(y.shape[1])[None, :]
    prev = np.where(finite & (idx < first[:, None]), idx, -1).max(axis=1)
    safe_prev = np.clip(prev, 0, None)
    y0 = np.where(prev >= 0, y[rows, safe_prev], np.nan)
    y1 = y[rows, first]
    denom = y1 - y0
    with np.errstate(invalid="ignore", divide="ignore"):
        frac = np.where(denom != 0, (threshold - y0) / np.where(denom == 0, 1.0, denom), 0.0)
    position = prev + frac
    position = np.where(never_bare, 0.0, position)
    position = np.where(has, position, np.nan)
    position = np.where(np.isfinite(position), position, np.nan)

    state = np.where(never_bare, SOS_BEFORE_RECORD,
                     np.where(has, SOS_OBSERVED, SOS_MISSING))
    return {
        "position": position,
        "index": np.where(has, first, -1),
        "state": state,
        "amplitude": amp,
        "base": small,
    }


def select_lambda_batch(y: np.ndarray,
                        candidates=(0.3, 1.0, 3.0, 10.0, 30.0, 100.0, 300.0, 1000.0),
                        hold_every: int = 3, order: int = WHITTAKER_ORDER,
                        iterations: int = WHITTAKER_ITERATIONS) -> dict:
    """Choose lambda by held-out cross-validation, for many series at once.

    ``y`` is ``(n_series, n_windows)`` with NaN for the missing observations. Every
    ``hold_every``-th **observed** point of every series is held out, the series is
    fitted to the rest, and the error at the held-out points is measured.

    This is the same criterion as :func:`select_lambda` and the same argument applies:
    predicting the unseen observations is a valid criterion; the spatial coherence of the
    peak date is not.
    """
    y = np.asarray(y, dtype="float64")
    finite = np.isfinite(y)
    idx = np.arange(y.shape[1])[None, :]
    hold = finite & (idx % hold_every == 0)
    if hold.sum() == 0 or finite.sum() - hold.sum() < 2:
        return {"lambda": WHITTAKER_LAMBDA, "cv_rmse": {},
                "note": "not enough observations to cross-validate"}
    scores = {}
    for lam in candidates:
        masked = y.copy()
        masked[hold] = np.nan
        fitted = whittaker_batch(masked, lam=float(lam), order=order,
                                 iterations=iterations, keep_missing=True)
        err = fitted[hold] - y[hold]
        scores[float(lam)] = float(np.sqrt(np.mean(np.square(err))))
    best = min(scores, key=lambda k: scores[k])
    return {
        "lambda": float(best),
        "cv_rmse": {str(k): round(v, 6) for k, v in sorted(scores.items())},
        "hold_every": hold_every,
        "n_held_out": int(hold.sum()),
        "n_series": int(y.shape[0]),
        "note": ("the lambda that predicts the held-out observations best wins; the "
                 "peak-date coherence is not a valid criterion, because a straight-line "
                 "fit is perfectly coherent and useless"),
    }
