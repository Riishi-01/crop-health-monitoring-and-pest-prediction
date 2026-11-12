"""STAGE 1d — daily meteorology per location.

Primary: **NASA POWER** daily point API. Secondary: **Open-Meteo ERA5 archive**.

Both are free and unauthenticated. The cache is keyed by ``(location_slug, date)`` and every
row records **which provider supplied it**, because the model report must be able to state
that (SRS FR-A06).
"""

from __future__ import annotations

import json
import time
from datetime import date, timedelta
from pathlib import Path

import requests

from ..budget import Budget
from ..paths import (
    RAW,
    SEASON_END,
    SEASON_START,
    USER_AGENT,
    ensure_dirs,
    sha256_file,
    utcnow,
    write_json,
)

CACHE = RAW / "weather_cache.parquet"          # the curated path; a CSV mirror is written too
CACHE_CSV = RAW / "weather_cache.csv"
MANIFEST = RAW / "weather_manifest.json"

POWER_URL = "https://power.larc.nasa.gov/api/temporal/daily/point"
OPENMETEO_URL = "https://archive-api.open-meteo.com/v1/archive"

#: NASA's POWER daily API wants integer YYYYMMDD, and in the AG community the precipitation
#: parameter is PRECTOTCORR - PRCP is rejected with a 422.
POWER_PARAMS = ["T2M", "T2M_MAX", "T2M_MIN", "RH2M", "PRECTOTCORR"]
POWER_PARAM_MAP = {"T2M": "t2m", "T2M_MAX": "t2m_max", "T2M_MIN": "t2m_min",
                   "RH2M": "rh2m", "PRECTOTCORR": "prcp"}


def _get(url: str, params: dict, tries: int = 4, timeout: int = 120,
         budget: Budget | None = None, key: str | None = None) -> dict | None:
    """A GET with retries. The free endpoints occasionally time out; that is not a data error.

    Every request is **charged against the byte ledger**: the 12 GB cap covers every
    download the project makes, not only the imagery, and a request that would exceed it
    is refused before it starts.
    """
    last = None
    for attempt in range(tries):
        try:
            r = requests.get(url, params=params, headers={"User-Agent": USER_AGENT},
                             timeout=timeout, stream=True)
            if r.status_code == 200:
                body = r.content
                if budget is not None:
                    budget.commit(len(body), "auxiliary", key or url)
                try:
                    return r.json()
                except ValueError:
                    last = "the response was not JSON"
                    continue
            last = f"HTTP {r.status_code}"
        except Exception as exc:
            last = f"{type(exc).__name__}"
        time.sleep(2 * (attempt + 1))
    print(f"[weather] giving up on {url}: {last}")
    return None


def _dates() -> list[str]:
    out, d = [], SEASON_START
    while d <= SEASON_END:
        out.append(d.isoformat())
        d += timedelta(days=1)
    return out


def fetch_power(lat: float, lon: float, budget: Budget | None = None,
                key: str | None = None) -> list[dict]:
    """NASA POWER daily point. Returns one row per date, or [] on failure."""
    params = {
        "parameters": ",".join(POWER_PARAMS),
        "community": "AG",
        "longitude": lon,
        "latitude": lat,
        "start": SEASON_START.strftime("%Y%m%d"),
        "end": SEASON_END.strftime("%Y%m%d"),
        "format": "JSON",
    }
    payload = _get(POWER_URL, params, budget=budget, key=key or f"power:{lat:.3f},{lon:.3f}")
    if not payload:
        return []
    try:
        data = payload["properties"]["parameter"]
    except (KeyError, TypeError):
        return []
    dates = sorted(set(data.get("T2M", {}).keys()))
    rows = []
    for ds in dates:
        row = {"date": ds, "source": "nasa_power"}
        for src, dst in POWER_PARAM_MAP.items():
            v = data.get(src, {}).get(ds)
            row[dst] = None if v is None or v <= -900 else float(v)
        rows.append(row)
    return rows


def fetch_open_meteo(lat: float, lon: float, budget: Budget | None = None,
                     key: str | None = None) -> list[dict]:
    """Open-Meteo ERA5 archive. The fallback for a date POWER does not supply.

    The request is chunked by month: the archive rejects a range that runs past its last
    available day, and a chunk that is refused must not cost the whole season.
    """
    out: list[dict] = []
    y, m = SEASON_START.year, SEASON_START.month
    while (y, m) <= (SEASON_END.year, SEASON_END.month):
        last_day = 31 if m in (1, 3, 5, 7, 8, 10, 12) else (30 if m != 2 else 28)
        start = date(y, m, 1)
        end = date(y, m, last_day)
        if end > SEASON_END:
            end = SEASON_END
        if start < SEASON_START:
            start = SEASON_START
        params = {
            "latitude": lat,
            "longitude": lon,
            "start_date": start.isoformat(),
            "end_date": end.isoformat(),
            "daily": "temperature_2m_max,temperature_2m_min,temperature_2m_mean,"
                     "relative_humidity_2m_mean,precipitation_sum",
            "timezone": "auto",
        }
        payload = _get(OPENMETEO_URL, params, tries=2)
        daily = (payload or {}).get("daily", {})
        times = daily.get("time") or []
        for i, ds in enumerate(times):
            def pick(key):
                series = daily.get(key) or []
                v = series[i] if i < len(series) else None
                return None if v is None else float(v)
            out.append({
                "date": ds, "source": "open_meteo_era5",
                "t2m": pick("temperature_2m_mean"), "t2m_max": pick("temperature_2m_max"),
                "t2m_min": pick("temperature_2m_min"), "rh2m": pick("relative_humidity_2m_mean"),
                "prcp": pick("precipitation_sum"),
            })
        m += 1
        if m > 12:
            m, y = 1, y + 1
    return out


def _f(v):
    """A float, or None."""
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def iso_date(value: str) -> str:
    """The date in ISO form.

    NASA POWER writes its dates as "20260601" and Open-Meteo writes "2026-06-01".
    The cache carried **both** spellings, so a sort by the date string put the two
    halves of the season in the wrong order and the rolling windows were taken from
    the wrong days. Every date is written in one form.
    """
    s = (value or "").strip()
    if len(s) == 8 and s.isdigit():
        return f"{s[0:4]}-{s[4:6]}-{s[6:8]}"
    return s


def fetch_all(locations: dict[str, tuple[float, float]], budget: Budget) -> dict:
    """Fetch the weather for every location, merging the two providers.

    ``locations`` maps a slug to ``(lat, lon)``. A date missing from POWER is filled from
    Open-Meteo and its row records ``source='open_meteo_era5'``.
    """
    ensure_dirs()
    out: dict[str, dict[str, dict]] = {}
    gaps = 0
    t0 = time.time()
    # The cache is **merged**, not overwritten: fetching one more location must not wipe
    # the rows of the others.
    if CACHE_CSV.exists():
        import csv as _csv
        with open(CACHE_CSV, newline="", encoding="utf-8") as fh:
            for row in _csv.DictReader(fh):
                slug = row.get("location_slug")
                if not slug or slug in locations:
                    continue
                try:
                    out.setdefault(slug, {})[iso_date(row["date"])] = {
                        "date": row["date"], "source": row.get("source", ""),
                        "t2m": _f(row.get("t2m")), "t2m_max": _f(row.get("t2m_max")),
                        "t2m_min": _f(row.get("t2m_min")), "rh2m": _f(row.get("rh2m")),
                        "prcp": _f(row.get("prcp")),
                    }
                except (KeyError, ValueError):
                    continue
    for slug, (lat, lon) in locations.items():
        power = fetch_power(lat, lon, budget=budget, key=f"power:{slug}")
        have = {r["date"] for r in power}
        missing = [d for d in _dates() if d not in have]
        fallback: list[dict] = []
        if missing:
            fallback = fetch_open_meteo(lat, lon, budget=budget, key=f"open-meteo:{slug}")
        by_date: dict[str, dict] = {}
        for r in power:
            # POWER's most recent days come back with null values: they are gaps
            if r.get("t2m") is None and r.get("prcp") is None:
                gaps += 1
                continue
            by_date[r["date"]] = r
        for r in fallback:
            if r["date"] not in by_date:
                by_date[r["date"]] = r
                gaps += 1
        # every date in one spelling, and the cache sorted by the date
        out[slug] = {iso_date(d): by_date[d] for d in sorted(by_date)}

    # --- write the cache (a CSV mirror; the Parquet copy needs pyarrow)
    fields = ["location_slug", "date", "source", "t2m", "t2m_max", "t2m_min", "rh2m", "prcp"]
    import csv

    with open(CACHE_CSV, "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(fields)
        for slug, rows in out.items():
            for ds, r in rows.items():
                w.writerow([slug, ds, r.get("source", ""), r.get("t2m"), r.get("t2m_max"),
                            r.get("t2m_min"), r.get("rh2m"), r.get("prcp")])

    manifest = {
        "generated_utc": utcnow(),
        "locations": len(out),
        "dates_per_location": len(_dates()),
        "rows": sum(len(v) for v in out.values()),
        "rows_from_the_fallback": gaps,
        "cache": str(CACHE_CSV),
        "cache_sha256": sha256_file(CACHE_CSV),
        "seconds": round(time.time() - t0, 1),
        "sources": {"primary": "nasa_power", "secondary": "open_meteo_era5"},
    }
    write_json(MANIFEST, manifest)
    return manifest


def load_cache() -> list[dict]:
    """The cached rows, as a list of dicts."""
    import csv

    if not CACHE_CSV.exists():
        return []
    with open(CACHE_CSV, newline="", encoding="utf-8") as fh:
        return list(csv.DictReader(fh))


def district_centroids() -> dict[str, tuple[float, float]]:
    """The centroid of every resolved AOI, from the resolution report."""
    report_path = RAW / "aoi_resolution.json"
    if not report_path.exists():
        return {}
    try:
        report = json.loads(report_path.read_text())
    except Exception:
        return {}
    out = {}
    for slug, d in report.items():
        if not isinstance(d, dict) or "bbox" not in d:
            continue
        minx, miny, maxx, maxy = d["bbox"]
        out[slug] = ((miny + maxy) / 2.0, (minx + maxx) / 2.0)
    return out
