"""M-10 — weekly weather aggregates per advisory week (Warangal).

Aggregates the daily weather cache (NASA POWER / ERA5) into one row per advisory
week for the Warangal district, so the dashboard can show the temperature, humidity
and rainfall that the model actually read, beside the prediction they drove.

Deterministic, offline: reads the cached weather and the advisory week ranges.
"""

from __future__ import annotations

import csv
from datetime import date, timedelta
from pathlib import Path

from .labels import advisory_week_ranges
from .paths import CURATED, RAW, ensure_dirs, utcnow

WEATHER_CACHE = RAW / "weather_cache.csv"
WEATHER_WEEKLY = CURATED / "weather_weekly.csv"


def _read_csv(path: Path) -> list[dict]:
    if not path.exists():
        return []
    with open(path, newline="", encoding="utf-8") as fh:
        return list(csv.DictReader(fh))


def _f(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def build() -> dict:
    ensure_dirs()
    cache = _read_csv(WEATHER_CACHE)
    if not cache:
        return {"ok": False, "reason": "weather_cache.csv is missing"}

    war = [r for r in cache if (r.get("location_slug") or "").strip() == "warangal"]
    if not war:
        return {"ok": False, "reason": "no warangal rows in the weather cache"}

    by_date = {r["date"]: r for r in war}

    ranges = advisory_week_ranges()
    rows_out = []
    for issue, (start, end) in sorted(ranges.items()):
        vals = {"tmax": [], "tmin": [], "tmean": [], "rh": [], "prcp": []}
        d = start
        while d <= end:
            r = by_date.get(d.isoformat())
            if r:
                for k, col in (("tmax", "t2m_max"), ("tmin", "t2m_min"),
                               ("tmean", "t2m"), ("rh", "rh2m"), ("prcp", "prcp")):
                    v = _f(r.get(col))
                    if v is not None:
                        vals[k].append(v)
            d = d + timedelta(days=1)
        if not vals["tmean"]:
            continue
        def avg(k):
            return round(sum(vals[k]) / len(vals[k]), 2) if vals[k] else None
        def tot(k):
            return round(sum(vals[k]), 2) if vals[k] else None
        rows_out.append({
            "issue_id": issue,
            "week_start": start.isoformat(),
            "week_end": end.isoformat(),
            "n_days": len(vals["tmean"]),
            "tmax_c": avg("tmax"),
            "tmin_c": avg("tmin"),
            "tmean_c": avg("tmean"),
            "rh_pct": avg("rh"),
            "rainfall_mm": tot("prcp"),
        })

    fieldnames = ["issue_id", "week_start", "week_end", "n_days", "tmax_c", "tmin_c",
                  "tmean_c", "rh_pct", "rainfall_mm"]
    with open(WEATHER_WEEKLY, "w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=fieldnames)
        w.writeheader()
        for r in rows_out:
            w.writerow(r)

    return {
        "ok": True,
        "the weeks": len(rows_out),
        "the artefact": str(WEATHER_WEEKLY),
        "generated_utc": utcnow(),
    }