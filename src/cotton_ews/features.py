"""The feature table: the label joined to the weather.

One row per location x week x pest, with the 19 model features and the target. The
features are the derivations of `plan/docs/architecture/02-math-engine.md` §2.2-2.6, and
each of them has a rule that matters:

* **VPD is computed, never fetched.** The vapour pressure deficit is not a POWER
  variable: the saturation vapour pressure comes from the mean temperature (Tetens) and the
  actual vapour pressure from the relative humidity, and the deficit is their difference.
* **The rolling windows are truncated at the season start**, and the truncated ones are
  emitted with ``window_complete = 0`` rather than dropped - the model can use them or
  not, but it must be able to *see* that they are short.
* **Days since the last substantial rain** uses the advisory's **own** 2.5 mm floor (its
  "light rainfall" category), not a threshold invented here.
* **The forecast rainfall** is the advisory's own forward columns - the rainfall that was
  published *before* the prediction date. A reconstructed historical forecast would be
  inadmissible and is never used.
* **The GDD** is accumulated above 12 °C from the sowing date.

The rows are the label panel's **training-eligible** rows: a row whose unit cannot be
compared with the ETL is not in the feature table, and never was.
"""

from __future__ import annotations

import csv
import math
from datetime import date, timedelta
from pathlib import Path

from .paths import CURATED, RAW, ensure_dirs, utcnow

FEATURE_TABLE = CURATED / "feature_table.csv"

#: The season's first day (the math engine's day index 1).
SEASON_START = date(2026, 6, 1)

#: The base temperature for the growing degree days, in °C.
GDD_BASE_C = 12.0

#: The advisory's own "light rainfall" floor: 2.5 mm.
SUBSTANTIAL_MM = 2.5

#: The stage names, in order, and their ordinal.
STAGE_ORDINALS = (
    "sowing", "emergence", "vegetative", "squaring", "flowering",
    "boll development", "boll opening", "boll maturity", "picking", "spinning",
)

#: The rolling windows, in days.
WINDOWS = (1, 7, 14, 30)


def es_kpa(t_c: float) -> float:
    """The saturation vapour pressure at ``t_c`` °C (Tetens), in kPa."""
    return 0.6108 * math.exp(17.27 * t_c / (t_c + 237.3))


def vpd_kpa(t_c: float, rh_pct: float) -> float:
    """The vapour pressure deficit at ``t_c`` °C and ``rh_pct`` %, in kPa."""
    if t_c is None or rh_pct is None:
        return float("nan")
    return es_kpa(t_c) - (rh_pct / 100.0) * es_kpa(t_c)


def _iso_date(value: str) -> str:
    """The date in ISO form.

    The cache was written by two providers: NASA POWER spells its dates "20260601"
    and Open-Meteo spells them "2026-06-01". A sort by the date string put the two
    halves of the season in the wrong order, and the rolling windows were then taken
    from the wrong days.
    """
    s = (value or "").strip()
    if len(s) == 8 and s.isdigit():
        return f"{s[0:4]}-{s[4:6]}-{s[6:8]}"
    return s


def _read_weather() -> dict[str, list[dict]]:
    """The weather cache, by location, in date order."""
    path = RAW / "weather_cache.csv"
    out: dict[str, list[dict]] = {}
    if not path.exists():
        return out
    with open(path, newline="", encoding="utf-8") as fh:
        for row in csv.DictReader(fh):
            def num(v):
                try:
                    return float(v)
                except (TypeError, ValueError):
                    return None
            out.setdefault(row["location_slug"], []).append({
                "date": _iso_date(row["date"]),
                "t2m": num(row.get("t2m")),
                "t2m_max": num(row.get("t2m_max")),
                "t2m_min": num(row.get("t2m_min")),
                "rh2m": num(row.get("rh2m")),
                "prcp": num(row.get("prcp")),
            })
    for slug in out:
        out[slug].sort(key=lambda r: r["date"])
    return out


def _day_index(d: str) -> int:
    """The day index within the season (1 = 1 Jun 2026)."""
    return (date.fromisoformat(d[:10]) - SEASON_START).days + 1


def _window_mean(values, complete: bool):
    """The mean of a window, and whether the window was complete."""
    vals = [v for v in values if v is not None]
    if not vals:
        return (float("nan"), complete)
    return (sum(vals) / len(vals), complete)


def build_features(label_path: Path = None, out_path: Path = None) -> dict:
    """The feature table, from the label panel and the weather cache."""
    ensure_dirs()
    label_path = Path(label_path or (CURATED / "label_panel.csv"))
    out_path = Path(out_path or FEATURE_TABLE)
    if not label_path.exists():
        return {"ok": False, "reason": "the label panel is missing"}

    weather = _read_weather()
    rows: list[dict] = []
    weeks = _advisory_weeks()
    forecasts = _forecast_totals()

    with open(label_path, newline="", encoding="utf-8") as fh:
        labels = list(csv.DictReader(fh))

    for lab in labels:
        if lab["etl_status"] not in ("direct", "converted_per3_to_per1"):
            continue
        if lab["above_etl"] not in ("0", "1"):
            continue
        if lab["audit_status"] != "passed":
            continue
        slug = lab["location_slug"]
        days = weather.get(slug) or []
        if not days:
            continue
        week = lab.get("week_index")
        if week in (None, "", "None"):
            continue
        issue = lab.get("issue_id")
        # The week's target day is the **advisory's own end date**, from the manifest.
        # The season does not start with the first advisory: the first issue of 2026
        # covers 11-17 June, so the advisory weeks run ten days behind the season
        # days. Reading the target off the season start put every weather window
        # ten days early.
        target = weeks.get(issue)
        if target is None:
            target = SEASON_START + timedelta(days=int(week) * 7 + 9)
        feats = _features_for(days, target, lab, slug, int(week), forecasts)
        if feats is None:
            continue
        row = {
            "record_id": lab["record_id"],
            "issue_id": issue,
            "district_slug": lab["district_slug"] or slug,
            "location_slug": slug,
            "week_index": int(week),
            "pest": lab["pest"],
            "above_etl": int(lab["above_etl"]),
        }
        row.update(feats)
        rows.append(row)

    cols = ["record_id", "issue_id", "district_slug", "location_slug", "week_index",
            "pest", "above_etl",
            "rain_1d", "rain_7d", "rain_14d", "rain_30d", "rain_fc_7d", "rain_fc_14d",
            "dslr_2p5mm", "tmax_7d", "tmin_7d", "tmean_7d", "rh_7d", "vpd_7d", "das",
            "stage_ordinal", "gdd_base12", "day_of_season", "window_complete"]
    with open(out_path, "w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=cols)
        w.writeheader()
        for r in sorted(rows, key=lambda r: (r["location_slug"], r["week_index"], r["pest"])):
            w.writerow({c: r.get(c) for c in cols})

    return {
        "ok": True,
        "rows": len(rows),
        "locations": len({r["location_slug"] for r in rows}),
        "pests": sorted({r["pest"] for r in rows}),
        "weeks": len({r["week_index"] for r in rows}),
        "artefact": str(out_path),
        "generated_utc": utcnow(),
    }


_FORECAST_CACHE: dict | None = None


def _advisory_weeks() -> dict[str, date]:
    """The end date of every advisory week, from the manifest.

    The manifest carries the week the advisory itself covers ("15th to 21st Oct").
    That is the only trustworthy target date: the season starts on 1 June but the
    first advisory of 2026 covers 11-17 June, so the advisory weeks run ten days
    behind the season days. Reading the target off the season start put every
    weather window ten days early.
    """
    from .labels import advisory_weeks

    return advisory_weeks()


def _forecast_totals() -> dict:
    """The advisory's forward rainfall, by location and by the issue that published it.

    The rainfall panel holds one row per issue, location and day, with the actual and
    the forecast days in separate columns. The forecast columns of an issue are the
    days **after** its actual week - the rainfall the advisory published for the days
    it was talking about - so the sum of an issue's forecast columns is the forward
    rainfall that was on the table when the advisory was published.

    Two keys are kept per issue and location: the location slug and the district
    slug, because the two panels spell the same place differently when the PDF
    splits a name across two baselines.
    """
    global _FORECAST_CACHE
    if _FORECAST_CACHE is not None:
        return _FORECAST_CACHE
    path = CURATED / "rainfall_panel.csv"
    out: dict = {}
    if path.exists():
        with open(path, newline="", encoding="utf-8") as fh:
            for row in csv.DictReader(fh):
                value = row.get("rainfall_forecast_mm")
                if value in (None, ""):
                    continue
                try:
                    mm = float(value)
                except ValueError:
                    continue
                for key in _forecast_keys(row):
                    slot = out.setdefault(key, {"fc": 0.0, "days": 0})
                    slot["fc"] += mm
                    slot["days"] += 1
    _FORECAST_CACHE = out
    return out


def _forecast_keys(row: dict) -> list[tuple]:
    """The keys a rainfall row can be looked up under."""
    keys = []
    issue = row.get("issue_id", "")
    loc = row.get("location_norm", "")
    dist = row.get("district_slug", "")
    if loc:
        keys.append((issue, "loc", loc))
    if dist:
        keys.append((issue, "dist", dist))
    return keys


def _features_for(days: list[dict], target: date, lab: dict, slug: str, week: int,
                   forecasts: dict):
    """The weather features of one location at one target day."""
    by_date = {d["date"]: d for d in days}
    upto = [d for d in days if date.fromisoformat(d["date"][:10]) <= target]
    if not upto:
        return None
    last = upto[-1]
    day_index = _day_index(last["date"])

    out: dict = {}
    # --- the rolling windows, truncated at the season start
    for w in WINDOWS:
        seg = upto[-w:]
        prcp = [d["prcp"] for d in seg]
        total = sum(v for v in prcp if v is not None)
        out[f"rain_{w}d"] = round(total, 3) if prcp and any(v is not None for v in prcp) else None
        if w == 7:
            for key, field in (("tmax_7d", "t2m_max"), ("tmin_7d", "t2m_min"),
                               ("tmean_7d", "t2m"), ("rh_7d", "rh2m")):
                mean, _ = _window_mean([d[field] for d in seg], True)
                out[key] = round(mean, 4) if mean == mean else None
            # --- the VPD: computed, never fetched
            vpds = []
            for d in seg:
                if d["t2m"] is None or d["rh2m"] is None:
                    continue
                vpds.append(vpd_kpa(d["t2m"], d["rh2m"]))
            out["vpd_7d"] = round(sum(vpds) / len(vpds), 5) if vpds else None

    # --- the window completeness: a window that reaches before the season is truncated
    complete = 1 if len(upto) >= 30 else 0
    out["window_complete"] = complete

    # --- the days since the last substantial rain (the advisory's own 2.5 mm floor)
    dslr = 0
    for d in reversed(upto):
        v = d["prcp"]
        if v is not None and v >= SUBSTANTIAL_MM:
            break
        dslr += 1
        if dslr >= 30:
            break
    out["dslr_2p5mm"] = dslr

    # --- the forecast rainfall: the advisory's own forward columns, as published
    #
    # The advisory publishes the rainfall it forecasts for the days after its own
    # actual week. That forecast is **on the table** when the advisory is published,
    # so it is admissible at the target date; a reconstructed historical forecast
    # would not be, and is never used.
    #
    # * ``rain_fc_7d`` is the forecast published by **this** advisory.
    # * ``rain_fc_14d`` is the forecast published by this advisory **plus** the one
    #   published by the previous advisory - the two most recent publications, which
    #   together cover about a fortnight of forward rainfall.
    issue = lab.get("issue_id", "")
    district = lab.get("district_slug") or ""
    here = forecasts.get((issue, "loc", slug)) or forecasts.get((issue, "dist", district))
    previous = forecasts.get((_previous_issue(issue), "loc", slug)) or \
        forecasts.get((_previous_issue(issue), "dist", district))
    out["rain_fc_7d"] = round(here["fc"], 3) if here else None
    if here and previous:
        out["rain_fc_14d"] = round(here["fc"] + previous["fc"], 3)
    else:
        out["rain_fc_14d"] = round(here["fc"], 3) if here else None

    # --- the crop's age and stage
    das = lab.get("das")
    das_value = int(das) if das not in (None, "", "None") else None
    out["das"] = das_value
    stage = (lab.get("stage") or "").lower()
    ordinal = None
    for i, s in enumerate(STAGE_ORDINALS):
        if s in stage:
            ordinal = i
            break
    out["stage_ordinal"] = ordinal

    # --- the GDD, accumulated above the base from the **sowing date**
    #
    # The sowing date is the advisory's own: the crop was ``das`` days old at the
    # advisory's date, so it was sown ``das`` days before. A sowing date before the
    # season's first day is clamped to it.
    start = target - timedelta(days=das_value) if das_value else SEASON_START
    if start < SEASON_START:
        start = SEASON_START
    gdd = 0.0
    for d in days:
        d_date = date.fromisoformat(d["date"][:10])
        if d_date < start or d_date > target:
            continue
        if d["t2m_max"] is None or d["t2m_min"] is None:
            continue
        gdd += max(0.0, (d["t2m_max"] + d["t2m_min"]) / 2.0 - GDD_BASE_C)
    out["gdd_base12"] = round(gdd, 2)
    out["day_of_season"] = day_index
    return out


#: The advisory issue numbers, as the corpus writes them.
_ROMAN = {
    "I": 1, "II": 2, "III": 3, "IV": 4, "V": 5, "VI": 6, "VII": 7, "VIII": 8,
    "IX": 9, "X": 10, "XI": 11, "XII": 12, "XIII": 13, "XIV": 14, "XV": 15,
    "XVI": 16, "XVII": 17, "XVIII": 18, "XIX": 19, "XX": 20, "XXI": 21, "XXII": 22,
}
_ROMAN_BY_NUMBER = {v: k for k, v in _ROMAN.items()}


def _previous_issue(issue: str) -> str:
    """The advisory issue before ``issue``.

    The corpus numbers the advisories in roman numerals, and the *previous* advisory is
    the one that published the forecast before this one did.
    """
    if not issue:
        return ""
    number = _ROMAN.get(str(issue).strip().upper())
    if number is None:
        try:
            number = int(str(issue))
        except ValueError:
            return ""
    if number <= 1:
        return ""
    return _ROMAN_BY_NUMBER.get(number, str(number - 1))


if __name__ == "__main__":
    import json

    print(json.dumps(build_features(), indent=2))
