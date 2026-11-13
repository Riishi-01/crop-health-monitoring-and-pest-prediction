"""M-6 — the water-variance removal.

The greenness anomaly of a field is a mixture of two things: the plant's condition and
the water in the soil. A dry week lowers the NDVI of a perfectly healthy crop for
reasons that have nothing to do with pests, so a "candidate" residual that mixes the two
cannot rank fields.

So the anomaly is **split**. A random forest, fitted **per district**, predicts the
anomaly from the water-responsive spectral features, and what is left over is the
candidate biotic residual:

.. code-block:: text

    A(f, t) = NDVI(f, t) − median over the district's fields of NDVI(·, t)
    Â(f, t) = RF[ NDI45, NDMI22, the red-edge ratio, NDRE, nir, red, swir22 ](f, t)
    R(f, t) = A(f, t) − Â(f, t)

The features are the ones the math engine (§7.2) draws from the **measured** band set:
NDI45 and NDRE from rededge1, NDMI22 from swir22, the red-edge ratio, and nir, red and
swir22 as raw bands (a forest can use their absolute magnitude even where a normalised
difference is uninformative). **GRVI is in the engine's list and is not here**: the
green band was never read — phase 1b was not bought — so it is omitted, and the
omission is named in the output rather than hidden.

Everything is streamed **one window at a time**: a composite band is 227 MB and the
delineation's own measured peak (2.78 GiB) is the budget.

The label type is named in the output: the advisory's own **moisture-stress flag** is a
weak label, and the rows it flags are reported separately — the residual on a field the
advisory said was water-stressed is a different fact from the residual on a field it did
not.
"""

from __future__ import annotations

import csv
import json
import math
from pathlib import Path

import numpy as np

from . import phenology
from .aoi import aoi_mask
from .paths import (
    COTTON_GSL_MIN_DAYS,
    COTTON_MAX_NDVI,
    COTTON_SOS_WINDOW,
    CURATED,
    RAW,
    SEASON_START,
    WINDOW_DAYS,
    ensure_dirs,
    utcnow,
    write_json,
)

FIELD_FEATURES = CURATED / "field_features.csv"
WATER_REPORT = CURATED / "water_model.json"

#: The random forest's settings. The forest is deterministic: the seed is fixed and the
#: features are the ones the engine names.
FOREST_SEED = 42
FOREST_TREES = 200

#: The features the forest sees, in the order it sees them.
FEATURES = (
    "ndi45",       # (rededge1 − red) / (rededge1 + red)
    "ndmi22",      # (nir − swir22) / (nir + swir22)
    "red_edge_ratio",   # rededge1 / red
    "ndre",        # (rededge1 − nir) / (rededge1 + nir)
    "nir",         # the raw band
    "red",         # the raw band
    "swir22",      # the raw band
)


def _read_csv(path: Path) -> list[dict]:
    if not path.exists():
        return []
    with open(path, newline="", encoding="utf-8") as fh:
        return list(csv.DictReader(fh))


def _labels_path(district: str) -> Path:
    return phenology.PHENOLOGY_DIR / f"{district}_labels.npy"


def field_labels(district: str) -> tuple[np.ndarray, int]:
    """The field labels, rebuilt from the persisted layer and cached.

    The delineation computed them in memory and did not keep them; the water model
    needs them again, one window at a time, so they are rebuilt here from the same
    inputs (the phenology cube, the phenology features and the AOI polygon) and cached
    under ``data/raw/phenology/``.
    """
    import numpy as np

    path = _labels_path(district)
    if path.exists():
        labelled = np.load(path, mmap_mode="r")
        return labelled, int(labelled.max())

    from .spatial import _label

    cube = phenology.open_cube(district)
    feats = phenology.open_features(district)
    if cube is None or feats is None:
        raise RuntimeError("the phenology cube and features must exist for the water model")
    meta = json.loads((phenology.PHENOLOGY_DIR / f"{district}_cube.json").read_text())
    windows = meta["windows"]

    # --- the cotton candidate mask, from the cube (one plane at a time)
    peak_obs = np.full(cube.shape[1:], -np.inf, dtype="float32")
    peak_win = np.full(cube.shape[1:], -1, dtype="int16")
    for i in range(cube.shape[0]):
        plane = np.asarray(cube[i])
        finite = np.isfinite(plane)
        better = finite & (plane > peak_obs)
        np.copyto(peak_obs, plane, where=better)
        np.copyto(peak_win, np.int16(windows[i]), where=better)
        del plane, finite, better
    candidate = (peak_win >= 0) & (peak_obs >= COTTON_MAX_NDVI)
    del peak_obs, peak_win

    # --- the phenological gates
    sos_doy = np.asarray(feats[phenology.feature_index("sos_doy")], dtype="float64")
    sos_before = np.asarray(feats[phenology.feature_index("sos_before_record")]) > 0.5
    gsl_days = np.asarray(feats[phenology.feature_index("gsl_days")], dtype="float64")
    n_above = np.asarray(feats[phenology.feature_index("n_above")], dtype="float64")

    sos_lo_day = COTTON_SOS_WINDOW[0].toordinal() - SEASON_START.toordinal()
    sos_hi_day = COTTON_SOS_WINDOW[1].toordinal() - SEASON_START.toordinal()
    sos_in_window = (sos_doy >= sos_lo_day) & (sos_doy <= sos_hi_day)
    hole = phenology.missing_windows(windows)
    sos_in_hole = np.zeros(candidate.shape, dtype=bool)
    for w in hole:
        if w * WINDOW_DAYS > sos_hi_day:
            continue
        lo = w * WINDOW_DAYS
        hi = lo + WINDOW_DAYS
        sos_in_hole |= (sos_doy >= lo) & (sos_doy < hi)
    sos_hidden = sos_in_hole & ~sos_before
    sos_ok = sos_in_window | sos_hidden | sos_before
    gsl_ok = (n_above >= 2) & (gsl_days >= COTTON_GSL_MIN_DAYS)

    aoi = aoi_mask(district)
    mask = candidate & sos_ok & gsl_ok & aoi
    labelled, n_fields = _label(mask)
    del candidate, sos_doy, sos_before, gsl_days, n_above, mask
    phenology.PHENOLOGY_DIR.mkdir(parents=True, exist_ok=True)
    np.save(path, labelled)
    return labelled, n_fields


def _group_median(labels: np.ndarray, values: np.ndarray, n_fields: int):
    """The median of ``values`` within each label group (see ``spatial._group_median``)."""
    from .spatial import _group_median as _median

    return _median(labels, values, n_fields)


def _index(a: np.ndarray, b: np.ndarray) -> np.ndarray:
    """The normalised difference index of two planes, with the divisions guarded."""
    with np.errstate(invalid="ignore", divide="ignore"):
        out = (a - b) / (a + b)
    return out.astype("float32", copy=False)


def field_features(district: str, out_path: Path = None) -> dict:
    """The per-field, per-window spectral features and the anomaly.

    One window at a time: the composites are read band by band, each index is reduced
    to the field level immediately, and the plane is released before the next one is
    read. The peak resident set is one band plus one derived plane.
    """
    ensure_dirs()
    from .spatial import COMPOSITE_DIR

    labelled, n_fields = field_labels(district)
    flat = np.asarray(labelled).ravel()
    order = np.argsort(flat, kind="stable")
    sorted_labels = flat[order]

    windows = sorted(int(p.stem[1:]) for p in COMPOSITE_DIR.joinpath(district).glob("w[0-9][0-9].npz")
                     if not p.stem.endswith(".p2"))
    if not windows:
        return {"ok": False, "reason": f"no composites for {district}"}

    # the NDVI series is already published: the anomaly is the field's NDVI minus the
    # district's median at the same window
    series = _read_csv(CURATED / "field_series.csv")
    ndvi_by_field: dict[str, dict[int, float]] = {}
    for row in series:
        if not row["field_id"].startswith(district + "-"):
            continue
        try:
            ndvi_by_field.setdefault(row["field_id"], {})[int(row["window_index"])] = \
                float(row["ndvi_median"])
        except (TypeError, ValueError):
            continue

    out_path = Path(out_path or FIELD_FEATURES)
    cols = ["field_id", "window_index", "ndvi_median", "anomaly"] + list(FEATURES) + \
        ["water_residual", "moisture_stress"]
    written = 0
    with open(out_path, "w", newline="", encoding="utf-8") as fh:
        wri = csv.writer(fh)
        wri.writerow(cols)
        for w in windows:
            p1 = COMPOSITE_DIR / district / f"w{w:02d}.npz"
            p2 = COMPOSITE_DIR / district / f"w{w:02d}.p2.npz"
            if not p1.exists():
                continue
            z1 = np.load(p1)
            z2 = np.load(p2) if p2.exists() else None
            if z2 is None or "band_rededge1" not in z2.files:
                continue
            red = z1["band_red"]
            nir = z1["band_nir"]
            rededge1 = z2["band_rededge1"]
            swir22 = z2["band_swir22"]
            del z1, z2

            per: dict[str, np.ndarray] = {}
            for name, plane in (
                    ("ndi45", _index(rededge1, red)),
                    ("ndmi22", _index(nir, swir22)),
                    ("ndre", _index(rededge1, nir)),
                    ("red_edge_ratio", np.divide(rededge1, red, out=np.full_like(rededge1, np.nan),
                                                  where=red != 0)),
                    ("nir", nir),
                    ("red", red),
                    ("swir22", swir22)):
                v = plane.ravel()
                valid = np.isfinite(v)
                if not valid.any():
                    per[name] = np.full(n_fields, np.nan)
                    continue
                keep = order[valid[order]]
                per[name] = _group_median(sorted_labels[keep], v[keep], n_fields)
                del v, valid, keep
                del plane

            # the anomaly: the field's NDVI minus the district's median at this window
            values = [ndvi_by_field.get(f"{district}-F{i:05d}", {}).get(w)
                     for i in range(1, n_fields + 1)]
            finite = [v for v in values if v is not None and math.isfinite(v)]
            median = float(np.median(finite)) if finite else float("nan")
            for i in range(1, n_fields + 1):
                fid = f"{district}-F{i:05d}"
                ndvi = ndvi_by_field.get(fid, {}).get(w)
                if ndvi is None or not math.isfinite(ndvi):
                    continue
                row = [fid, w, round(ndvi, 4), round(ndvi - median, 5)]
                for name in FEATURES:
                    value = per[name][i - 1]
                    row.append("" if not np.isfinite(value) else round(float(value), 5))
                row.append("")            # the water residual: filled by the model
                row.append("")            # the advisory's moisture-stress flag
                wri.writerow(row)
                written += 1
            del red, nir, rededge1, swir22, per, values

    return {"ok": True, "rows": written, "fields": n_fields, "windows": len(windows),
            "artefact": str(out_path), "generated_utc": utcnow()}


def fit_water_model(district: str, features_path: Path = None,
                    out_path: Path = None) -> dict:
    """The water model: the forest that predicts the anomaly, and the residual.

    The forest is fitted on the **field level**, per district, over every
    (field, window) row that carries both an anomaly and the features. It is reported
    with its explained variance fraction, its out-of-bag score and its feature
    importances — the numbers the math engine asks for.
    """
    from sklearn.ensemble import RandomForestRegressor

    ensure_dirs()
    features_path = Path(features_path or FIELD_FEATURES)
    rows = _read_csv(features_path)
    if not rows:
        return {"ok": False, "reason": "the field features have not been built"}

    # the advisory's moisture-stress flag: the weak label the engine names. It is
    # recorded per **advisory district and week** — the corpus does not geocode the
    # villages it names — so the join is (district, week) and the flag applies to
    # every field of that district in that week.
    stress: dict[tuple[str, int], int] = {}
    stressed_weeks: set[tuple[str, int]] = set()
    for row in _read_csv(CURATED / "label_panel.csv"):
        if row.get("moisture_stress") in ("1", "True", "true"):
            try:
                week = int(row.get("week_index") or 0)
            except ValueError:
                continue
            key = (row.get("district_slug") or "", week)
            stress[key] = 1
            stressed_weeks.add(key)

    X, y, keys = [], [], []
    for row in rows:
        try:
            anomaly = float(row["anomaly"])
        except (TypeError, ValueError):
            continue
        if not math.isfinite(anomaly):
            continue
        values = []
        for name in FEATURES:
            try:
                v = float(row[name])
            except (TypeError, ValueError):
                v = float("nan")
            if not math.isfinite(v):
                break
            values.append(v)
        else:
            X.append(values)
            y.append(anomaly)
            keys.append((row["field_id"], int(row["window_index"])))
    if len(X) < 50:
        return {"ok": False, "reason": f"only {len(X)} usable rows for the water model"}

    Xa = np.asarray(X, dtype="float64")
    ya = np.asarray(y, dtype="float64")
    forest = RandomForestRegressor(
        n_estimators=FOREST_TREES, random_state=FOREST_SEED, n_jobs=-1,
        oob_score=True, min_samples_leaf=5)
    forest.fit(Xa, ya)
    predicted = forest.predict(Xa)

    # the explained variance fraction: 1 − var(residual) / var(anomaly)
    residual = ya - predicted
    var_y = float(np.var(ya))
    r2 = float(1.0 - np.var(residual) / var_y) if var_y > 0 else float("nan")
    oob = getattr(forest, "oob_score_", None)
    importances = sorted(
        [{"feature": name, "importance": round(float(value), 5)}
         for name, value in zip(FEATURES, forest.feature_importances_)],
        key=lambda d: -d["importance"])

    # the residual, written back into the feature table
    by_key = {k: float(r) for k, r in zip(keys, residual)}
    out_path = Path(out_path or features_path)
    rows_out = _read_csv(out_path)
    cols = list(rows_out[0].keys()) if rows_out else []
    if not cols:
        return {"ok": False, "reason": "the field features have no columns"}
    # written to a temporary file and moved into place: a crash must not leave a
    # truncated artefact behind
    tmp = out_path.with_suffix(".csv.tmp")
    with open(tmp, "w", newline="", encoding="utf-8") as fh:
        wri = csv.DictWriter(fh, fieldnames=cols)
        wri.writeheader()
        for row in rows_out:
            key = (district, int(row["window_index"]))
            value = by_key.get((row["field_id"], int(row["window_index"])))
            row["water_residual"] = "" if value is None else round(value, 5)
            row["moisture_stress"] = "1" if key in stress else ""
            wri.writerow(row)
    tmp.replace(out_path)

    # the weak label's own report: the residual on the fields of a district-week the
    # advisory flagged water-stressed, against the rest. For this build the flag's
    # granularity is the advisory district and week — the corpus does not geocode the
    # villages it names — so the comparison is between district-weeks, not fields.
    stressed, plain = [], []
    for (fid, week), value in by_key.items():
        if (district, week) in stress:
            stressed.append(value)
        else:
            plain.append(value)

    report = {
        "ok": True,
        "district": district,
        "the rows": len(X),
        "the fields": len({k[0] for k in keys}),
        "the windows": len({k[1] for k in keys}),
        "the explained variance fraction (R²)": round(r2, 5),
        "the out-of-bag score": None if oob is None else round(float(oob), 5),
        "the feature importances": importances,
        "the features": list(FEATURES),
        "the features the engine names that are NOT here": {
            "grvi": ("the green band was never read (phase 1b was not bought), so GRVI "
                     "cannot be computed"),
            "swir16": ("swir16 was not bought; the engine's raw-band slot carries the "
                       "measured swir22 instead"),
        },
        "the label type": ("weak supervision: the advisory's moisture-stress flag, "
                           "recorded per advisory district and week (the corpus does not "
                           "geocode the villages it names), so the flag applies to every "
                           "field of that district in that week."),
        "the moisture-stressed fields": {
            "the rows": len(stressed),
            "the mean residual": round(float(np.mean(stressed)), 5) if stressed else None,
            "the absolute mean residual": round(float(np.mean(np.abs(stressed))), 5)
            if stressed else None,
            "the weeks the advisory flagged for this district":
                sorted(w for d, w in stressed_weeks if d == district),
        },
        "the other fields": {
            "the rows": len(plain),
            "the mean residual": round(float(np.mean(plain)), 5) if plain else None,
            "the absolute mean residual": round(float(np.mean(np.abs(plain))), 5)
            if plain else None,
        },
        "the residual is named": "candidate_biotic_residual",
        "the reading": (
            "The out-of-bag score is the number to read first. When it is near zero, "
            "the water bands do not predict the anomaly on fields the forest did not "
            "see, so the in-sample explained-variance fraction is memorisation and the "
            "residual should be read as 'the anomaly minus what the water bands explain "
            "in-sample' — a removal step, not a validated decomposition. The residual "
            "is published with this number beside it, and the ranking that consumes it "
            "carries the same caveat."),
        "the artefact": str(out_path),
        "generated_utc": utcnow(),
    }
    write_json(WATER_REPORT, report)
    return report


def build(district: str = "warangal") -> dict:
    """The whole stage: the features, then the model, then the residual."""
    features = field_features(district)
    if not features.get("ok"):
        return features
    model = fit_water_model(district)
    return {"ok": bool(model.get("ok")), "the features": features, "the model": model}


if __name__ == "__main__":
    print(json.dumps(build(), indent=2, default=str))
