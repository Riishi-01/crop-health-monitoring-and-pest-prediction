"""Shared paths, constants and small helpers."""

from __future__ import annotations

import json
import re
from datetime import date, datetime
from pathlib import Path

from .advisory_names import parse_advisory_filename

ROOT = Path(__file__).resolve().parents[2]

DATA = ROOT / "data"
RAW = DATA / "raw"
COMPOSITE_DIR = RAW / "composite"
AOI_MASK_DIR = RAW / "mask"
CURATED = DATA / "curated"
GEO = DATA / "geo"
STATE = DATA / "state"
SITE = ROOT / "site"
SITE_DATA = SITE / "data"

CONFIG = ROOT / "config"

#: The working CRS for every computation. UTM 44 N covers both Telangana and Maharashtra.
WORKING_EPSG = 32644
DISPLAY_EPSG = 4326

#: The season.
SEASON_YEAR = 2026
SEASON_START = date(2026, 6, 1)
SEASON_END = date(2026, 11, 30)

#: Composite cadence (ADR-0011).
WINDOW_DAYS = 10

#: The analysis resolution, in metres.
ANALYSIS_RES = 10.0

#: **The one and only pixel-to-hectare conversion.**
#:
#: One 10 m pixel is 100 m^2 = 0.01 ha, so 1.0 ha = 100 pixels and 0.1 ha = 10 pixels.
#:
#: A wrong version of this constant cost a factor of ten once already (a comment in
#: ``spatial.py`` said "0.1 ha at 10 m = 100 pixels" while the code did the right thing),
#: and the error propagated into a benchmark table. **Every area in the codebase must be
#: derived from this constant**; never write a pixel count next to a hectare label.
PIXELS_PER_HA = 100

#: A composite window below this clear fraction is `low_confidence`.
MIN_CLEAR_FRACTION = 0.30

#: The physical reflectance assertion (ADR-0013). Over vegetation, `SCL = 4`.
REFLECTANCE_BOUNDS = {"red": (0.03, 0.12)}
NDVI_BOUNDS = (0.45, 0.90)

#: The cotton delineation thresholds. Set from the agronomy, never tuned to the official area.
COTTON_MAX_NDVI = 0.45
COTTON_SOS_WINDOW = (date(2026, 6, 15), date(2026, 7, 31))
COTTON_GSL_MIN_DAYS = 90
COTTON_ANCHOR_AFTER = date(2026, 10, 15)
COTTON_SOS_THRESHOLD = 0.20

#: The **retain** floor: a component smaller than this is dropped from the curated layer.
MIN_FIELD_HA = 0.1

#: The **report** floor: the minimum parcel area used for parcel-level statistics.
#:
#: 68.65 % of Telangana's holdings are under 1 ha, so a hard 1 ha floor would discard most
#: real farms. Below 1 ha the components are dominated by the artefacts the morphological
#: opening leaves behind. So both are published: the layer retains everything >= MIN_FIELD_HA
#: and the statistics are reported at MIN_PARCEL_AREA_HA.
MIN_PARCEL_AREA_HA = 1.0
#: The report floors published side by side, so the reader sees the sensitivity.
REPORT_AREA_FLOORS_HA = (0.5, 1.0)

#: The morphological opening that breaks the one-pixel bridges between real parcels.
#:
#: The threshold mask is a MESH, not a set of parcels: one-pixel bunds, tracks and canal
#: edges join neighbouring fields into blocks that are thousands of times too large.
#: Measured on the 2026 Warangal mask, the largest component was 22,106 ha and kept only
#: 59.4 % of its area under a one-pixel erosion, breaking into 1,057 pieces.
OPENING_ITERATIONS = 1

#: The windows excluded from phenology feature generation, and why.
#:
#: Keyed by window index; the value is the reason, which is published with the report.
EXCLUDED_WINDOWS = {
    2: "clear fraction 0.215, below the 0.30 gate (single scene at 68.2 % cloud)",
    8: "clear fraction 0.264, below the 0.30 gate (single scene at 56.1 % cloud)",
    15: "haze-biased 2026-11-05 scene at 69.2 % cloud; the median of two scenes still "
        "carries half of its +33 % red bias",
}

#: The Whittaker upper-envelope smoother (Atzberger & Eilers 2011a/b).
#:
#: The lambda is **chosen by held-out cross-validation on the real 2026 series**, not
#: assumed: every k-th observation is held out, the series is fitted to the rest, and the
#: error at the unseen points is measured. On a 3 000-pixel sample of the Warangal
#: record (3 000 series, 9 629 held-out points):
#:
#: | held out | 0.03 | 0.1 | 0.3 | 1.0 | 3.0 | 10 | 100 |
#: |---|---|---|---|---|---|---|---|
#: | every 2nd | 0.229 | 0.227 | 0.223 | 0.219 | **0.219** | 0.225 | 0.236 |
#: | every 3rd | 0.270 | 0.242 | **0.223** | 0.241 | 0.276 | 0.306 | 0.326 |
#: | every 4th | 0.260 | 0.216 | **0.171** | 0.176 | 0.210 | 0.245 | 0.271 |
#:
#: (the numbers are the RMSE of the predicted NDVI at the held-out points). The
#: previously assumed value of 100 is the **worst** of the grid on every hold-out: it
#: turns the fit into a straight line, which raises any "spatial coherence" score
#: trivially while destroying the signal. The peak-date coherence is not a valid
#: criterion for lambda; predicting the unseen observations is.
WHITTAKER_LAMBDA = 0.3
WHITTAKER_ORDER = 2
WHITTAKER_ITERATIONS = 3
#: The pixel batch size of the Whittaker solver.
WHITTAKER_BATCH = 200_000
#: The rows per band of the grid-banded pass.
WHITTAKER_BAND_ROWS = 512

#: The seasonal-amplitude thresholds for the phenological SOS, reported side by side.
SOS_AMPLITUDE_FRACTIONS = (0.20, 0.30)

#: The imagery catalogue (ADR-0012) and the auxiliary catalogue.
EARTH_SEARCH = "https://earth-search.aws.element84.com/v1"
PLANETARY_COMPUTER = "https://planetarycomputer.microsoft.com/api/stac/v1"
CICR_INDEX = "https://cicr.org.in/weekly-advisory/"
GEOBOUNDARIES_ADM2 = (
    "https://github.com/wmgeolab/geoBoundaries/raw/9469f09/releaseData/gbOpen/IND/ADM2/"
    "geoBoundaries-IND-ADM2.geojson"
)

USER_AGENT = "cotton-ews-planner/0.1 (portfolio project; contact via the repository)"

ROMAN = [
    "I", "II", "III", "IV", "V", "VI", "VII", "VIII", "IX", "X",
    "XI", "XII", "XIII", "XIV", "XV", "XVI", "XVII", "XVIII", "XIX", "XX",
    "XXI", "XXII", "XXIII", "XXIV", "XXV", "XXVI", "XXVII", "XXVIII",
]


def ensure_dirs() -> None:
    for d in (DATA, RAW, COMPOSITE_DIR, AOI_MASK_DIR, CURATED, GEO, STATE, SITE_DATA):
        d.mkdir(parents=True, exist_ok=True)


def read_json(path: Path, default=None):
    try:
        return json.loads(Path(path).read_text())
    except (OSError, json.JSONDecodeError):
        return default


def write_json(path: Path, obj) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj, indent=2, sort_keys=True, default=str) + "\n")


def sha256_file(path: Path, chunk: int = 1 << 20) -> str:
    import hashlib

    h = hashlib.sha256()
    with open(path, "rb") as fh:
        while True:
            block = fh.read(chunk)
            if not block:
                break
            h.update(block)
    return h.hexdigest()


def window_index(d: date) -> int:
    """The 10-day composite window index of a date within the season."""
    return (d - SEASON_START).days // WINDOW_DAYS


def window_bounds(index: int) -> tuple[date, date]:
    start = SEASON_START.fromordinal(SEASON_START.toordinal() + index * WINDOW_DAYS)
    end = date.fromordinal(start.toordinal() + WINDOW_DAYS - 1)
    return start, min(end, SEASON_END)


def utcnow() -> str:
    return datetime.utcnow().isoformat(timespec="seconds") + "Z"
