"""The per-pixel crop classification.

The deliverable is a **per-pixel crop class**, not a list of field polygons: every pixel
of the cropland domain is assigned to a crop class, and the classes come with their
areas.

Two rules govern the whole module, and both of them exist because the obvious alternative
is circular:

**The cluster-to-crop assignment is made on spectral and phenological grounds.** The
official district crop areas (cotton 74 115 ha, paddy 56 665 ha, maize 39 031 ha) are
a **post-hoc check**, never the assignment mechanism. Assigning the clusters by
area-matching to the official figures and then "validating" the area against those same
figures guarantees a pass by construction, and the number it produces means nothing.

**The headline metric is the WorldCover agreement**, because WorldCover is independent of
the imagery, the season and the statistics. The official comparison is reported
separately and labelled *weakly supervised*, because there is no crop-level ground truth
in the project: the classifier is unsupervised, and only its **cropland domain** is
checked against anything.

The discriminators are the ones the agronomy gives us, not the ones that separate the
classes most easily:

* **paddy** is transplanted in June and peaks early - August - and is irrigated, so it
  carries the highest moisture index and the earliest peak;
* **maize** is sown in June, peaks in August and is harvested in September, so it has
  the **earliest senescence** and the shortest growing season;
* **cotton** is sown in June, grows through the monsoon and peaks in September or
  October, and it is the crop whose **red-edge** signal (NDRE) rises highest as the
  canopy ages - the red edge is the discriminator that the peak date cannot provide,
  because the peak-date histogram of the district is unimodal (46.5 % of the area peaks
  on 29 September).

So the assignment rules are: the earliest peak and the wettest canopy is paddy; the
latest peak and the highest red-edge is cotton; the earliest senescence is maize; the
rest is other.
"""

from __future__ import annotations

import csv
import json
from pathlib import Path

import numpy as np

from . import phenology
from .paths import CURATED, PIXELS_PER_HA, ensure_dirs, utcnow, write_json

CLASSIFICATION_DIR = CURATED
CLASS_RASTER = CURATED / "crop_class.tif"
CLASS_AREA_CSV = CURATED / "crop_class_area.csv"
CLASS_REPORT = CURATED / "crop_classification.json"

#: The crop classes.
CLASSES = ("cotton", "paddy", "maize", "other")

#: The class codes in the raster.
COTTON, PADDY, MAIZE, OTHER = 1, 2, 3, 4

#: The number of pixels sampled to fit the clustering.
SAMPLE_PIXELS = 400_000

#: The rows of the raster that are classified at once.
BAND_ROWS = 512


#: The domain's thresholds. They are **agronomic**, not fitted to the reference map:
#: a crop field reaches a full canopy (peak NDVI >= 0.30) and it is **seasonal** - the
#: canopy is absent at some point in the record (the amplitude, the peak minus the
#: baseline, is at least 0.25), which is what separates a crop from a plantation or a
#: scrub that never goes bare.
DOMAIN_MIN_PEAK_NDVI = 0.30
DOMAIN_MIN_AMPLITUDE = 0.25


def _domain_mask(district: str, grid: dict, aoi: np.ndarray) -> np.ndarray:
    """The **cropland domain**: the pixels the classification is made over.

    It is the seasonal cropland of the AOI - not the cotton candidates. The cotton
    candidates are an *output* of the classification, not its input: classifying only
    the pixels that already look like cotton would make the result circular.
    """
    feats = phenology.open_features(district)
    if feats is None:
        return np.zeros(aoi.shape, dtype=bool)
    peak = np.asarray(feats[phenology.feature_index("peak_ndvi")], dtype="float32")
    amplitude = np.asarray(feats[phenology.feature_index("amplitude")], dtype="float32")
    domain = (np.isfinite(peak) & np.isfinite(amplitude)
              & (peak >= DOMAIN_MIN_PEAK_NDVI)
              & (amplitude >= DOMAIN_MIN_AMPLITUDE)
              & aoi)
    return domain


def sample_features(district: str, domain: np.ndarray, seed: int = 20261111) -> tuple:
    """A random sample of the domain's pixels, with their features.

    Returns ``(X, y_index)`` where ``y_index`` is the flat pixel index of each sample.
    """
    feats = phenology.open_features(district)
    names = list(phenology.FEATURE_NAMES)
    idx = np.flatnonzero(domain.ravel())
    if idx.size == 0:
        return np.zeros((0, len(names))), idx
    rng = np.random.default_rng(seed)
    take = min(SAMPLE_PIXELS, idx.size)
    pick = rng.choice(idx, size=take, replace=False)
    pick.sort()
    rows = pick // domain.shape[1]
    cols = pick % domain.shape[1]
    columns = []
    for name in names:
        plane = np.asarray(feats[phenology.feature_index(name)], dtype="float32")
        columns.append(plane[rows, cols])
    X = np.stack(columns, axis=1)
    # the features that are missing for a pixel (no observation at all) are dropped
    good = np.isfinite(X).all(axis=1)
    return X[good], pick[good]


def fit_clusters(X: np.ndarray, k: int = 4, seed: int = 20261111) -> dict:
    """The clustering, with the evidence for the number of clusters.

    The features are **standardised** first: they are in different units (a day of the
    season, a reflectance, a number of windows) and a distance-based method must not
    give the largest unit the largest weight.

    The silhouette score is reported for every candidate ``k``, so the choice is visible
    rather than asserted. The silhouette measures the separation of the clusters, not
    their correctness.
    """
    from sklearn.cluster import KMeans
    from sklearn.metrics import silhouette_score
    from sklearn.preprocessing import StandardScaler

    scaler = StandardScaler()
    Xs = scaler.fit_transform(X)
    rng = np.random.default_rng(seed)

    # the silhouette is O(n^2) in the sample size, so it is computed on a **subsample**.
    # The clustering itself uses the whole sample.
    sub_n = min(20_000, Xs.shape[0])
    sub = Xs if sub_n >= Xs.shape[0] else Xs[rng.choice(Xs.shape[0], size=sub_n,
                                                       replace=False)]

    scores = {}
    best = None
    # The number of clusters is at least three: the district grows three crops (paddy,
    # cotton, maize), and a clustering that cannot separate them is not useful. Above
    # that, the silhouette decides.
    for kk in range(3, min(k + 3, max(4, X.shape[0] // 100)) + 1):
        km = KMeans(n_clusters=kk, n_init=10, random_state=seed)
        labels = km.fit_predict(Xs)
        if len(set(labels.tolist())) < 2:
            continue
        sub_labels = km.predict(sub)
        if len(set(sub_labels.tolist())) < 2:
            continue
        score = float(silhouette_score(sub, sub_labels))
        scores[kk] = round(score, 4)
        if best is None or score > best[1]:
            best = (kk, score, km, labels)
    if best is None:
        return {"ok": False, "reason": "the sample is too small to cluster"}
    kk, score, km, labels = best
    return {
        "ok": True,
        "k": kk,
        "silhouette": round(score, 4),
        "silhouette_by_k": scores,
        "silhouette_sample": int(sub_n),
        "model": km,
        "scaler": scaler,
        "labels": labels,
        "note": ("the silhouette score measures the separation of the clusters, not "
                 "their correctness: the crop names are assigned by the rules below, "
                 "never by the areas"),
    }


def assign_clusters(labels: np.ndarray, X: np.ndarray, names: list[str]) -> dict:
    """The cluster-to-crop assignment, from the spectral and phenological rules.

    The rules, in the order they are applied:

    * the cluster with the **highest red-edge index** (NDRE) is **cotton**. The red edge
      is the discriminator the peak date cannot provide: the district's peak-date
      histogram is unimodal (46.5 % of the area peaks on 29 September), so the *timing*
      separates nothing, while the red edge rises with the age of the canopy and cotton
      keeps it highest for longest;
    * among the rest, the cluster with the **wettest canopy** (the highest NDMI) is
      **paddy** - it is irrigated, and it is the only crop of the three that is;
    * among the rest, the cluster with the **earliest peak** and the **shortest growing
      season** is **maize** - it is sown in June and harvested in September, while the
      other crops stand;
    * whatever is left is **other**.

    Each rule is applied to the *cluster's median* feature value, so the assignment is a
    property of the cluster and not of the noise in it. The rule that fired, and the
    evidence it fired on, are published with the result.
    """
    idx_peak_doy = names.index("peak_doy")
    idx_gsl = names.index("gsl_days")
    idx_ndmi = names.index("ndmi")
    idx_ndre = names.index("ndre")
    idx_ndvi = names.index("peak_ndvi")
    idx_red = names.index("peak_red")

    stats = {}
    for c in np.unique(labels):
        m = labels == c
        stats[int(c)] = {
            "n": int(m.sum()),
            "peak_doy": float(np.nanmedian(X[m, idx_peak_doy])),
            "gsl_days": float(np.nanmedian(X[m, idx_gsl])),
            "ndmi": float(np.nanmedian(X[m, idx_ndmi])),
            "ndre": float(np.nanmedian(X[m, idx_ndre])),
            "peak_ndvi": float(np.nanmedian(X[m, idx_ndvi])),
            "peak_red": float(np.nanmedian(X[m, idx_red])),
        }

    available = {k: v for k, v in stats.items() if np.isfinite(v["peak_doy"])}
    assignment = {}
    reasons = {}
    if not available:
        return {"assignment": {}, "reasons": {}, "stats": stats}

    # --- other: the weakest canopy
    #
    # The cluster with the lowest peak NDVI and the lowest red-edge index is not a crop:
    # its canopy never closes (a high red reflectance) and it never reaches a full
    # canopy. It is a degraded or fallow field, or scrub.
    by_weak = sorted(available, key=lambda c: (available[c]["peak_ndvi"],
                                                available[c]["ndre"]))
    weak = by_weak[0]
    assignment[weak] = OTHER
    reasons[weak] = ("the weakest canopy: the peak NDVI is only {peak_ndvi:.3f} and the "
                     "red-edge index is {ndre:.3f}, with a red reflectance of "
                     "{peak_red:.3f} - the canopy never closes, so it is a degraded or "
                     "fallow field, not a crop").format(**available[weak])

    # --- cotton: the highest red-edge index
    by_ndre = sorted([c for c in available if c != weak],
                     key=lambda c: -available[c]["ndre"])
    cotton = by_ndre[0]
    assignment[cotton] = COTTON
    reasons[cotton] = ("the highest red-edge index ({ndre:.3f}, against {ndre_other:.3f} "
                       "for the next cluster): the red edge rises with the age of the "
                       "canopy, and the peak date cannot separate the crops - the "
                       "district's peak-date histogram is unimodal"
                       ).format(**available[cotton],
                                ndre_other=available[by_ndre[1]]["ndre"]
                                if len(by_ndre) > 1 else float("nan"))
    rest = [c for c in available if c not in (cotton, weak)]

    # --- paddy: the wettest canopy among the rest
    if rest:
        by_ndmi = sorted(rest, key=lambda c: -available[c]["ndmi"])
        paddy = by_ndmi[0]
        assignment[paddy] = PADDY
        reasons[paddy] = ("the highest moisture index ({ndmi:.3f}) among the remaining "
                          "clusters: it is irrigated, and it is the only one of the "
                          "three that is").format(**available[paddy])
        rest = [c for c in rest if c != paddy]

    # --- maize: the earliest peak and the shortest season among the rest
    if rest:
        by_peak = sorted(rest, key=lambda c: (available[c]["peak_doy"],
                                               available[c]["gsl_days"]))
        maize = by_peak[0]
        assignment[maize] = MAIZE
        reasons[maize] = ("the earliest peak (day {peak_doy:.0f}) and the shortest "
                          "growing season ({gsl_days:.0f} days): sown in June and "
                          "harvested in September, while the other crops stand"
                          ).format(**available[maize])
        rest = [c for c in rest if c != maize]

    for c in rest:
        assignment[c] = OTHER
        reasons[c] = "no rule matched: the crop is not one of the three"

    return {"assignment": assignment, "reasons": reasons, "stats": stats}


def classify(district: str, grid: dict, aoi: np.ndarray, k: int = 4) -> dict:
    """The whole classification: the domain, the clusters, the assignment, the areas."""
    from sklearn.cluster import KMeans

    ensure_dirs()
    domain = _domain_mask(district, grid, aoi)
    domain_px = int(domain.sum())
    X, idx = sample_features(district, domain)
    if X.shape[0] < 100:
        return {"ok": False, "reason": "the cropland domain is too small to classify"}

    fitted = fit_clusters(X, k=k)
    if not fitted.get("ok"):
        return fitted
    km = fitted["model"]
    scaler = fitted["scaler"]
    labels = fitted["labels"]
    names = list(phenology.FEATURE_NAMES)

    # the assignment, computed on the **sample**'s cluster medians
    assign = assign_clusters(labels, X, names)
    assignment = assign["assignment"]

    # --- apply the assignment to every pixel of the domain, in row bands
    feats = phenology.open_features(district)
    out = np.zeros(domain.shape, dtype="uint8")
    width = domain.shape[1]
    for r0 in range(0, domain.shape[0], BAND_ROWS):
        r1 = min(r0 + BAND_ROWS, domain.shape[0])
        block = domain[r0:r1]
        rows_idx, cols_idx = np.nonzero(block)
        if rows_idx.size == 0:
            continue
        cols = []
        for name in names:
            plane = np.asarray(feats[phenology.feature_index(name)], dtype="float32")
            cols.append(plane[r0 + rows_idx, cols_idx])
        Xb = np.stack(cols, axis=1)
        good = np.isfinite(Xb).all(axis=1)
        if not good.any():
            continue
        pred = km.predict(scaler.transform(Xb[good]))
        codes = np.array([assignment.get(int(c), OTHER) for c in pred], dtype="uint8")
        out[r0 + rows_idx[good], cols_idx[good]] = codes

    # --- the areas
    areas = {}
    for code, name in ((COTTON, "cotton"), (PADDY, "paddy"), (MAIZE, "maize"),
                       (OTHER, "other")):
        areas[name] = {
            "pixels": int((out == code).sum()),
            "area_ha": round(float((out == code).sum()) / PIXELS_PER_HA, 1),
        }
    areas["unclassified"] = {
        "pixels": int(domain_px - sum(v["pixels"] for k, v in areas.items()
                                      if k in CLASSES)),
        "area_ha": round((domain_px - sum(v["pixels"] for k, v in areas.items()
                                          if k in CLASSES)) / PIXELS_PER_HA, 1),
    }
    areas["domain"] = {
        "pixels": domain_px,
        "area_ha": round(domain_px / PIXELS_PER_HA, 1),
    }

    # --- the official figures, as a **post-hoc check**
    #
    # This is a check, never the assignment mechanism: the clusters were named by the
    # rules above, from the pixels. If the split does not reproduce the official areas,
    # that is a finding to publish, not a threshold to tune.
    official = _official_check(areas)

    report = {
        "district": district,
        "generated_utc": utcnow(),
        "method": ("unsupervised clustering of the per-pixel phenological and "
                   "spectral features; the cluster-to-crop assignment is made by "
                   "published spectral and phenological rules, never by matching the "
                   "official areas"),
        "k": fitted["k"],
        "silhouette": fitted["silhouette"],
        "silhouette_by_k": fitted["silhouette_by_k"],
        "sample_pixels": int(X.shape[0]),
        "features": names,
        "cluster_statistics": assign["stats"],
        "assignment": {str(k): v for k, v in assignment.items()},
        "assignment_reasons": {str(k): v for k, v in assign["reasons"].items()},
        "areas": areas,
        "official_area_check": official,
        "raster": str(CLASS_RASTER),
        "note": ("the classification is unsupervised: there is no crop-level ground "
                 "truth in the project, so the official crop areas are a post-hoc check "
                 "and the headline metric is the WorldCover agreement of the cropland "
                 "domain"),
    }
    write_json(CLASS_REPORT, report)

    # the raster
    _write_raster(out, grid, district)

    with open(CLASS_AREA_CSV, "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(["district", "class", "pixels", "area_ha"])
        for name in CLASSES:
            w.writerow([district, name, areas[name]["pixels"], areas[name]["area_ha"]])
        w.writerow([district, "domain", areas["domain"]["pixels"],
                    areas["domain"]["area_ha"]])
    return {"ok": True, **report}


def _official_check(areas: dict) -> dict:
    """The post-hoc comparison with the official district crop areas.

    The official figures come from the Telangana government's district profile
    (IPASS), for **2016-17**. They are a check on the result, never an input to it: the
    clusters were named by the spectral and phenological rules, and this comparison is
    published whatever it says.
    """
    from .sources.area import des_anchor, load_anchors

    anchors = load_anchors() or {}
    profiles = anchors.get("profiles", {}) or {}

    def crop_total(name):
        vals = [p.get("crops", {}).get(name, {}).get("area_ha")
                for p in profiles.values() if p.get("ok")]
        vals = [v for v in vals if v is not None]
        return float(sum(vals)) if vals else None

    out = {"source": anchors.get("source"),
           "year": "2016-17 (the district profile's own vintage)",
           "caveat": ("a post-hoc check: the crop names were assigned from the pixels, "
                      "never from these areas"),
           "crops": {}}
    for name in ("cotton", "paddy", "maize"):
        official_ha = crop_total(name.capitalize())
        mapped = areas.get(name, {}).get("area_ha")
        if official_ha and mapped is not None:
            out["crops"][name] = {
                "mapped_ha": mapped,
                "official_ha": official_ha,
                "difference_ha": round(mapped - official_ha, 1),
                "difference_pct": round(100.0 * (mapped - official_ha) / official_ha, 1),
            }

    # the **second, more recent** anchor: the DES's annual report. The district profile
    # is 2016-17 vintage; this is 2024-25, and it is the more relevant comparison for a
    # 2026 layer.
    des = des_anchor(2024) or {}
    des_crops = des.get("crops", {}) or {}
    if des_crops:
        out["des"] = {
            "year": des.get("year"),
            "source": des.get("source"),
            "crops": {},
        }
        for name in ("cotton", "paddy", "maize"):
            official_ha = des_crops.get(name.capitalize())
            mapped = areas.get(name, {}).get("area_ha")
            if official_ha and mapped is not None:
                out["des"]["crops"][name] = {
                    "mapped_ha": mapped,
                    "official_ha": official_ha,
                    "difference_ha": round(mapped - official_ha, 1),
                    "difference_pct": round(100.0 * (mapped - official_ha) / official_ha, 1),
                }
    return out


def _write_raster(out: np.ndarray, grid: dict, district: str) -> None:
    """The class raster, as a GeoTIFF on the district grid."""
    import rasterio

    with rasterio.open(
        CLASS_RASTER, "w", driver="GTiff", height=out.shape[0], width=out.shape[1],
        count=1, dtype="uint8", crs=grid["crs"], transform=grid["transform"],
        compress="deflate", tiled=True, blockxsize=512, blockysize=512,
    ) as dst:
        dst.write(out, 1)
        dst.update_tags(
            district=district,
            classes="1=cotton,2=paddy,3=maize,4=other,0=not cropland",
            generated=utcnow(),
        )


def class_statistics(district: str, grid: dict, aoi: np.ndarray) -> dict:
    """The class areas, read back from the raster."""
    import rasterio

    if not CLASS_RASTER.exists():
        return {"ok": False, "reason": "the class raster has not been written"}
    with rasterio.open(CLASS_RASTER) as src:
        arr = src.read(1)
    out = {}
    for code, name in ((COTTON, "cotton"), (PADDY, "paddy"), (MAIZE, "maize"),
                       (OTHER, "other")):
        m = (arr == code) & aoi
        out[name] = {"pixels": int(m.sum()),
                     "area_ha": round(float(m.sum()) / PIXELS_PER_HA, 1)}
    out["not_cropland_ha"] = round(
        float((aoi & (arr == 0)).sum()) / PIXELS_PER_HA, 1)
    return {"ok": True, **out}
