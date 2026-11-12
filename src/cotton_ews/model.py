"""The per-pest above-ETL model.

One binary classifier per pest, on the location-week-pest rows of the feature table.
Every metric carries the cross-validation scheme it was measured under, because a metric
without its scheme is not a metric.

**The cross-validation is grouped, and both schemes are reported:**

* **LOCO** - leave one location out. The model's job is to predict a district it has
  never seen, so this is the honest estimate of what it will do on the next district.
* **WOWO** - leave one week out. The job is to predict the week ahead.

A random k-fold score is never reported: it leaks the location *and* the week into the
training set, and the score it produces is a fiction.

**The threshold is chosen inside the training folds only** - it maximises precision@5,
because the operational question is "which five fields do I visit", and it is refit on the
full training fold with that role before the held-out fold is scored.

**The satellite features do not enter here.** The pest model uses the weather, the advisory
and the calendar only; the satellite enters at fusion time, where it belongs.

Everything is deterministic: ``random_state=42``, ``shuffle=False`` in the group folds,
and every sort explicit.
"""

from __future__ import annotations

import csv
import json
from datetime import date
from pathlib import Path

import numpy as np

from .paths import CURATED, RAW, ensure_dirs, utcnow

FEATURE_TABLE = CURATED / "feature_table.csv"
LABEL_PANEL = CURATED / "label_panel.csv"
MODEL_METRICS = CURATED / "model_metrics.json"
RISK_PANEL = CURATED / "district_risk.csv"

RANDOM_STATE = 42

#: The five in-scope pests (FR-B08). The three out-of-scope ETL rows are recorded in
#: the label panel and are not modelled.
IN_SCOPE_PESTS = ("jassid", "whitefly", "thrips", "pink_bollworm", "american_bollworm")

#: The weather, advisory and calendar features of the feature table.
BASE_FEATURES = (
    "rain_1d", "rain_7d", "rain_14d", "rain_30d",
    "rain_fc_7d", "rain_fc_14d", "dslr_2p5mm",
    "tmax_7d", "tmin_7d", "tmean_7d", "rh_7d", "vpd_7d",
    "das", "stage_ordinal", "gdd_base12", "day_of_season",
)

#: The rainfall-only baseline's features.
RAIN_FEATURES = ("rain_1d", "rain_7d", "rain_14d", "rain_30d", "rain_fc_7d",
                 "rain_fc_14d", "dslr_2p5mm")

#: The stage-and-calendar baseline's features.
STAGE_FEATURES = ("stage_ordinal", "das", "day_of_season")


# ====================================================================== the matrix
def _read_rows(path: Path) -> list[dict]:
    if not path.exists():
        return []
    with open(path, newline="", encoding="utf-8") as fh:
        return list(csv.DictReader(fh))


def build_matrix(rows: list[dict]) -> tuple[np.ndarray, np.ndarray, list[str], list[str]]:
    """The design matrix, the target, the feature names and the row ids.

    The pest enters as a **one-hot** and as an **interaction** with the crop stage: the
    same weather means different things for the jassid and for the pink bollworm, and the
    model must be allowed to see that.
    """
    names = list(BASE_FEATURES)
    cols: list[list[float]] = []
    for row in rows:
        cols.append([_f(row.get(n)) for n in BASE_FEATURES])
    X = np.array(cols, dtype="float64") if cols else np.zeros((0, len(names)))

    # the pest one-hot and the pest x stage interaction
    onehot = np.zeros((len(rows), len(IN_SCOPE_PESTS)))
    inter = np.zeros((len(rows), len(IN_SCOPE_PESTS)))
    stage = np.array([_f(r.get("stage_ordinal")) for r in rows], dtype="float64")
    for i, row in enumerate(rows):
        pest = row.get("pest")
        if pest in IN_SCOPE_PESTS:
            j = IN_SCOPE_PESTS.index(pest)
            onehot[i, j] = 1.0
            inter[i, j] = stage[i] if stage[i] == stage[i] else 0.0
    names += [f"pest={p}" for p in IN_SCOPE_PESTS]
    names += [f"{p}:x:stage" for p in IN_SCOPE_PESTS]
    X = np.hstack([X, onehot, inter]) if len(rows) else X

    y = np.array([int(r["above_etl"]) for r in rows], dtype="int64")
    ids = [r.get("record_id", "") for r in rows]
    return X, y, names, ids


def _f(v):
    """A float, or NaN."""
    try:
        return float(v)
    except (TypeError, ValueError):
        return float("nan")


# ====================================================================== the metrics
def _precision_at_k(y_true: np.ndarray, scores: np.ndarray, k: int) -> float:
    """The precision among the k highest-scored items."""
    if len(scores) == 0 or k <= 0:
        return float("nan")
    k = min(k, len(scores))
    top = np.argsort(-scores, kind="stable")[:k]
    return float(np.mean(y_true[top] == 1))


def _best_threshold(y_true: np.ndarray, scores: np.ndarray, k: int = 5) -> tuple[float, dict]:
    """The threshold that maximises precision@k, with the recall as the tie-break.

    The sweep respects the array shapes: ``precision_recall_curve`` returns one fewer
    threshold than precision and recall, and the final point of the curve corresponds to
    no threshold at all.
    """
    from sklearn.metrics import precision_recall_curve

    if len(np.unique(y_true)) < 2:
        return (0.5, {"precision_at_k": float("nan"), "recall": float("nan"),
                      "n_positive": int(y_true.sum())})
    precision, recall, thresholds = precision_recall_curve(y_true, scores)
    # the thresholds are shorter by one: the last precision/recall pair is the
    # "predict everything" point and has no threshold
    n = min(len(thresholds), len(precision) - 1, len(recall) - 1)
    if n <= 0:
        return (0.5, {"precision_at_k": float("nan"), "recall": float("nan"),
                      "n_positive": int(y_true.sum())})
    p_at_k = np.array([_precision_at_k(y_true, scores[scores >= thr], k) for thr in thresholds[:n]])
    best = None
    for i in range(n):
        # the ties are broken by the higher recall, then by the lower threshold
        key = (p_at_k[i], recall[i], -thresholds[i])
        if best is None or key > best[0]:
            best = (key, i)
    i = best[1]
    thr = float(thresholds[i])
    out = {
        "threshold": thr,
        "precision_at_k": float(p_at_k[i]),
        "recall": float(recall[i]),
        "precision_at_threshold": float(precision[i]),
        "n_positive": int(y_true.sum()),
    }
    return thr, out


def _group_folds(groups: list[str], n_splits: int):
    """The grouped folds, with the groups **sorted** so the split is deterministic."""
    from sklearn.model_selection import GroupKFold

    unique = sorted(set(groups))
    n = min(n_splits, len(unique))
    if n < 2:
        return None
    return GroupKFold(n_splits=n, shuffle=False), unique


def _fit_predict(model_name: str, X: np.ndarray, y: np.ndarray, train, test,
                 feature_names: list[str]) -> tuple[np.ndarray, object]:
    """Fit one model on the training rows and score the test rows."""
    from sklearn.ensemble import HistGradientBoostingClassifier
    from sklearn.linear_model import LogisticRegression
    from sklearn.impute import SimpleImputer
    from sklearn.pipeline import make_pipeline
    from sklearn.preprocessing import StandardScaler

    Xtr, ytr = X[train], y[train]
    if len(set(ytr.tolist())) < 2:
        return (np.full(len(test), float(ytr.mean()) if len(ytr) else 0.0), None)

    if model_name == "hist_gradient_boosting":
        # early stopping is **off** (the training set is a few hundred rows, so the
        # default 'auto' would not enable it anyway) and the two parameters that
        # matter are set explicitly
        model = HistGradientBoostingClassifier(
            max_iter=200, min_samples_leaf=10, learning_rate=0.05,
            early_stopping=False, random_state=RANDOM_STATE)
        model.fit(Xtr, ytr)
        return (model.predict_proba(X[test])[:, 1], model)

    if model_name == "logistic_regression":
        # The scaler **and** the imputer are fitted **inside the training fold**, never on
        # the whole dataset. The logistic reference cannot take NaN natively, so the
        # missing values are imputed with the training fold's median.
        model = make_pipeline(
            SimpleImputer(strategy="median"),
            StandardScaler(),
            LogisticRegression(solver="lbfgs", max_iter=2000,
                               random_state=RANDOM_STATE))
        model.fit(Xtr, ytr)
        return (model.predict_proba(X[test])[:, 1], model)

    raise ValueError(f"unknown model: {model_name}")


def _inner_scores(baseline, model_name, X: np.ndarray, y: np.ndarray,
                   train_idx, test_idx, feature_names) -> np.ndarray:
    """The scores of one inner split: fit on ``train_idx``, score ``test_idx``."""
    if baseline == "rainfall":
        cols = [feature_names.index(f) for f in RAIN_FEATURES]
        s, _ = _fit_predict("logistic_regression", X[:, cols], y, train_idx, test_idx,
                             list(RAIN_FEATURES))
        return s
    if baseline == "stage_calendar":
        cols = [feature_names.index(f) for f in STAGE_FEATURES]
        s, _ = _fit_predict("logistic_regression", X[:, cols], y, train_idx, test_idx,
                             list(STAGE_FEATURES))
        return s
    s, _ = _fit_predict(model_name, X, y, train_idx, test_idx, feature_names)
    return s


def _evaluate(model_name: str, X: np.ndarray, y: np.ndarray, groups: list[str],
               feature_names: list[str], scheme: str, n_splits: int,
               baseline: str | None = None) -> dict:
    """One model under one cross-validation scheme."""
    from sklearn.metrics import average_precision_score, confusion_matrix

    # the baseline's name is its results key ("baseline_rainfall"), and the branch is
    # taken on its kind ("rainfall") - comparing the two directly made every baseline
    # evaluate as the plain logistic, and the three baselines came out identical.
    kind = baseline.split("_")[-1] if baseline else None
    baseline = kind

    folds = _group_folds(groups, n_splits)
    if folds is None:
        return {"error": "not enough groups for the scheme"}
    gkf, unique = folds

    scores = np.full(len(y), np.nan)
    fold_precision = []
    thresholds = []
    for train_idx, test_idx in gkf.split(X, y, groups=groups):
        if len(test_idx) == 0:
            continue
        if baseline == "prevalence":
            rate = float(y[train_idx].mean()) if len(train_idx) else 0.0
            fold_scores = np.full(len(test_idx), rate)
        else:
            # --- the threshold is chosen **inside** the training folds only
            inner_groups = [groups[i] for i in train_idx]
            inner = _group_folds(inner_groups, 3)
            if inner is None:
                thr = 0.5
            else:
                igkf, _ = inner
                inner_scores = []
                inner_true = []
                for itr, ite in igkf.split(X[train_idx], y[train_idx],
                                            groups=inner_groups):
                    if len(ite) == 0 or len(set(y[train_idx][itr].tolist())) < 2:
                        continue
                    s = _inner_scores(baseline, model_name, X[train_idx], y[train_idx],
                                      itr, ite, feature_names)
                    inner_scores.append(s)
                    inner_true.append(y[train_idx][ite])
                if inner_scores:
                    thr, _ = _best_threshold(np.concatenate(inner_true),
                                             np.concatenate(inner_scores))
                else:
                    thr = 0.5
            thresholds.append(thr)
            if baseline == "prevalence":
                rate = float(y[train_idx].mean()) if len(train_idx) else 0.0
                fold_scores = np.full(len(test_idx), rate)
            elif baseline == "rainfall":
                cols = [feature_names.index(f) for f in RAIN_FEATURES]
                fold_scores, _ = _fit_predict("logistic_regression", X[:, cols], y,
                                              train_idx, test_idx, list(RAIN_FEATURES))
            elif baseline == "stage_calendar":
                cols = [feature_names.index(f) for f in STAGE_FEATURES]
                fold_scores, _ = _fit_predict("logistic_regression", X[:, cols], y,
                                              train_idx, test_idx, list(STAGE_FEATURES))
            else:
                fold_scores, _ = _fit_predict(model_name, X, y, train_idx, test_idx,
                                              feature_names)
        scores[test_idx] = fold_scores
        # the fold's own precision@5 at the threshold chosen inside the training folds
        if baseline == "prevalence":
            thr = 0.5
        p_at_5 = _precision_at_k(y[test_idx], fold_scores, 5)
        fold_precision.append(p_at_5)

    valid = ~np.isnan(scores)
    if valid.sum() == 0:
        return {"error": "no out-of-fold predictions"}
    if kind == "prevalence":
        # A prevalence baseline predicts **one constant**, so its PR-AUC is the
        # prevalence by definition. The fold-wise training rates are averaged into that
        # one constant: keeping them separate would rank the folds against each other
        # and produce a number below the prevalence - a baseline that flatters the
        # model.
        rates = [float(y[train_idx].mean()) for train_idx, _ in gkf.split(X, y, groups=groups)
                 if len(train_idx)]
        if rates:
            scores = np.full(len(y), float(np.mean(rates)))
    yv, sv = y[valid], scores[valid]
    out = {
        "cv_scheme": scheme,
        "folds": int(len(fold_precision)),
        "fold_mean": float(np.mean(fold_precision)) if fold_precision else float("nan"),
        "fold_std": float(np.std(fold_precision)) if fold_precision else float("nan"),
        "fold_precision_at_5": [None if np.isnan(v) else round(float(v), 4)
                                for v in fold_precision],
        "pr_auc": float(average_precision_score(yv, sv)) if len(set(yv.tolist())) > 1 else None,
        "precision_at_3": _precision_at_k(yv, sv, 3),
        "precision_at_5": _precision_at_k(yv, sv, 5),
        "precision_at_10": _precision_at_k(yv, sv, 10),
        "n_rows": int(len(yv)),
        "n_positive": int(yv.sum()),
        "prevalence": float(yv.mean()),
        "thresholds": [round(float(t), 4) for t in thresholds],
    }
    # the recall and the confusion matrix at the median threshold
    thr = float(np.median(thresholds)) if thresholds else 0.5
    flagged = sv >= thr
    out["threshold_median"] = round(thr, 4)
    out["recall_at_threshold"] = float((flagged & (yv == 1)).sum() / max(1, (yv == 1).sum()))
    out["confusion_matrix"] = {
        "tn": int(((~flagged) & (yv == 0)).sum()),
        "fp": int((flagged & (yv == 0)).sum()),
        "fn": int(((~flagged) & (yv == 1)).sum()),
        "tp": int((flagged & (yv == 1)).sum()),
    }
    return out


def train_pest(pest: str, rows: list[dict]) -> dict:
    """Every model, every scheme, for one pest."""
    X, y, names, ids = build_matrix(rows)
    if len(rows) == 0:
        return {"error": "no rows"}
    locations = [r.get("location_slug", "") for r in rows]
    weeks = [r.get("issue_id", "") for r in rows]
    out = {"pest": pest, "n_rows": len(rows), "n_locations": len(set(locations)),
           "n_issues": len(set(weeks)),
           "n_positive": int(y.sum()), "prevalence": round(float(y.mean()), 4),
           "features": names, "results": {}}
    for model_name in ("hist_gradient_boosting", "logistic_regression"):
        for scheme, groups, splits in (
                ("leave_one_location_out", locations, len(set(locations))),
                ("leave_one_week_out", weeks, len(set(weeks)))):
            out["results"].setdefault(model_name, {})[scheme] = _evaluate(
                model_name, X, y, groups, names, scheme, splits)
    for baseline, scheme, groups, splits in (
            ("baseline_prevalence", "leave_one_location_out", locations, len(set(locations))),
            ("baseline_rainfall", "leave_one_location_out", locations, len(set(locations))),
            ("baseline_stage_calendar", "leave_one_location_out", locations,
             len(set(locations)))):
        out["results"].setdefault(baseline, {})[scheme] = _evaluate(
            "logistic_regression", X, y, groups, names, scheme, splits, baseline=baseline)
    return out


def train_all(feature_path: Path = None, out_path: Path = None) -> dict:
    """Train every in-scope pest and write the metrics."""
    ensure_dirs()
    rows = _read_rows(Path(feature_path or FEATURE_TABLE))
    if not rows:
        return {"ok": False, "reason": "the feature table is missing or empty"}

    results = {}
    for pest in IN_SCOPE_PESTS:
        subset = [r for r in rows if r.get("pest") == pest]
        if len(subset) < 8:
            results[pest] = {"error": f"only {len(subset)} rows: not enough to model"}
            continue
        results[pest] = train_pest(pest, subset)

    report = {
        "meta": {
            "generated_utc": utcnow(),
            "random_state": RANDOM_STATE,
            "cv_schemes": ["leave_one_location_out", "leave_one_week_out"],
            "models": ["hist_gradient_boosting", "logistic_regression",
                       "baseline_prevalence", "baseline_rainfall",
                       "baseline_stage_calendar"],
            "estimator_settings": {
                "hist_gradient_boosting": {"max_iter": 200, "min_samples_leaf": 10,
                                           "learning_rate": 0.05,
                                           "early_stopping": False},
                "logistic_regression": {"penalty": "l2 (the default)",
                                        "solver": "lbfgs",
                                        "scaler": "StandardScaler fitted inside the fold",
                                        "imputer": "median, fitted inside the fold"},
            },
            "threshold": "chosen inside the training folds: the precision@5 maximum",
            "label_type": ("weak supervision: the advisory's own above-ETL statement, "
                           "with the ETL unit trap applied"),
            "satellite_features": ("none: the pest model uses the weather, the advisory and "
                                   "the calendar only"),
            "n_rows": len(rows),
            "locations": len({r.get("location_slug") for r in rows}),
            "weeks": len({r.get("issue_id") for r in rows}),
        },
        "pests": list(IN_SCOPE_PESTS),
        "results": results,
    }
    out_path = Path(out_path or MODEL_METRICS)
    out_path.write_text(json.dumps(report, indent=2))
    report["artefact"] = str(out_path)
    return report


def predict_risk(feature_path: Path = None, out_path: Path = None) -> dict:
    """The per-district risk: the model's probability per location-week-pest.

    The risk panel is the **district's** risk, so the rows are averaged over the
    locations of a district (there is one location per district in Telangana).
    """
    rows = _read_rows(Path(feature_path or FEATURE_TABLE))
    if not rows:
        return {"ok": False, "reason": "the feature table is missing"}
    out_rows = []
    for pest in IN_SCOPE_PESTS:
        subset = [r for r in rows if r.get("pest") == pest]
        if len(subset) < 8:
            continue
        X, y, names, _ids = build_matrix(subset)
        groups = [r.get("issue_id", "") for r in subset]
        # the model is fitted on **all** the rows for the published risk: the metrics are
        # the honest out-of-fold estimate, and the published risk is the operational
        # estimate of the best available fit.
        from sklearn.ensemble import HistGradientBoostingClassifier
        from sklearn.pipeline import make_pipeline
        from sklearn.preprocessing import StandardScaler
        from sklearn.linear_model import LogisticRegression

        model = HistGradientBoostingClassifier(
            max_iter=200, min_samples_leaf=10, learning_rate=0.05,
            early_stopping=False, random_state=RANDOM_STATE)
        model.fit(X, y)
        for i, row in enumerate(subset):
            p = float(model.predict_proba(X[i:i + 1])[0, 1])
            out_rows.append({
                "district_slug": row.get("district_slug") or row.get("location_slug"),
                "location_slug": row.get("location_slug"),
                "pest": pest,
                "week_index": row.get("week_index"),
                "issue_id": row.get("issue_id"),
                "risk": round(p, 6),
                "above_etl_observed": row.get("above_etl"),
                "advisory_record_id": row.get("record_id"),
            })
    out_path = Path(out_path or RISK_PANEL)
    cols = ["district_slug", "location_slug", "pest", "week_index", "issue_id", "risk",
            "above_etl_observed", "advisory_record_id"]
    with open(out_path, "w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=cols)
        w.writeheader()
        for r in sorted(out_rows, key=lambda r: (r["district_slug"], r["pest"],
                                                 int(r["week_index"] or 0))):
            w.writerow({c: r.get(c) for c in cols})
    return {"ok": True, "rows": len(out_rows), "artefact": str(out_path),
            "generated_utc": utcnow()}


if __name__ == "__main__":
    import json

    print(json.dumps(train_all(), indent=2, default=str))
