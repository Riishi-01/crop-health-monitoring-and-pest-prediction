"""The mechanism series: what the advisory said, week by week, and what the model said.

For every location that carries labels, and every advisory week, this records:

* the advisory's **own** rainfall for the week it reports (the actual week) and the
  rainfall it **forecast** for the days after it;
* per pest: the advisory's above-ETL verdict and the model's probability for the same
  week;
* and, per location and pest, the **direction of association** between the weekly
  rainfall and the model's probability - a Spearman correlation computed here, from the
  published numbers, rather than asserted.

The direction is the project's central scientific claim in a checkable form: the
advisory's rainfall suppresses jassid and does not suppress whitefly, and the numbers
say so per location and per pest. A correlation over fewer than eight weeks is not
stated at all - it would be noise.
"""

from __future__ import annotations

import csv
import json
from pathlib import Path

from .paths import CURATED, ensure_dirs, utcnow

RAINFALL_PANEL = CURATED / "rainfall_panel.csv"
LABEL_PANEL = CURATED / "label_panel.csv"
RISK_PANEL = CURATED / "district_risk.csv"
MECHANISM = CURATED / "mechanism.json"

#: The minimum number of weeks before a direction of association is stated.
MIN_WEEKS = 8

#: The pests the series carries.
PESTS = ("aphid", "jassid", "pink_bollworm", "spotted_bollworm", "thrips", "whitefly")


def _read_csv(path: Path) -> list[dict]:
    if not path.exists():
        return []
    with open(path, newline="", encoding="utf-8") as fh:
        return list(csv.DictReader(fh))


def _f(value):
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def build_mechanism(out_path: Path = None) -> dict:
    """The mechanism series, written to ``data/curated/mechanism.json``."""
    ensure_dirs()
    rainfall = _read_csv(RAINFALL_PANEL)
    labels = _read_csv(LABEL_PANEL)
    risk = _read_csv(RISK_PANEL)
    if not labels or not rainfall:
        return {"ok": False, "reason": "the label or rainfall panel is missing"}

    # --- the advisory's rainfall, per issue and district
    rain: dict[tuple[str, str], dict] = {}
    for row in rainfall:
        district = row.get("district_slug") or ""
        if not district:
            continue
        slot = rain.setdefault((row["issue_id"], district),
                                {"actual": 0.0, "actual_days": 0,
                                 "forecast": 0.0, "forecast_days": 0})
        value = _f(row.get("rainfall_actual_mm"))
        if value is not None:
            slot["actual"] += value
            slot["actual_days"] += 1
        value = _f(row.get("rainfall_forecast_mm"))
        if value is not None:
            slot["forecast"] += value
            slot["forecast_days"] += 1

    # --- the model's probability, per (district, pest, week)
    model: dict[tuple[str, str, int], float] = {}
    for row in risk:
        try:
            key = (row["district_slug"], row["pest"], int(row["week_index"]))
        except (KeyError, ValueError):
            continue
        value = _f(row.get("risk"))
        if value is not None:
            model[key] = value

    # --- the advisory's verdict, per (location, week, pest)
    verdict: dict[tuple[str, int, str], dict] = {}
    locations: dict[str, dict] = {}
    for row in labels:
        slug = row.get("location_slug") or ""
        if not slug:
            continue
        try:
            week = int(row.get("week_index") or 0)
        except ValueError:
            continue
        district = row.get("district_slug") or slug
        issue = row.get("issue_id") or ""
        info = locations.setdefault(slug, {"district": district, "weeks": {}})
        slot = info["weeks"].setdefault(week, {"issue": issue, "pests": {}})
        slot["pests"][row.get("pest") or ""] = {
            "above_etl": row.get("above_etl"),
            "count_min": _f(row.get("count_min")),
            "count_max": _f(row.get("count_max")),
            "count_unit": row.get("count_unit"),
            "stage": row.get("stage"),
            "das": row.get("das"),
        }

    # --- the series
    series = []
    for slug in sorted(locations):
        info = locations[slug]
        district = info["district"]
        weeks = []
        for week in sorted(info["weeks"]):
            slot = info["weeks"][week]
            issue = slot["issue"]
            rainfall_row = rain.get((issue, district), {})
            pests = {}
            for pest, observation in sorted(slot["pests"].items()):
                probability = model.get((district, pest, week))
                pests[pest] = {
                    "above_etl": observation["above_etl"],
                    "probability": None if probability is None else round(probability, 6),
                    "count_min": observation["count_min"],
                    "count_max": observation["count_max"],
                    "count_unit": observation["count_unit"],
                    "stage": observation["stage"],
                    "das": observation["das"],
                }
            weeks.append({
                "week": week,
                "issue": issue,
                "rain_actual_mm": round(rainfall_row.get("actual", 0.0), 3),
                "rain_actual_days": rainfall_row.get("actual_days", 0),
                "rain_forecast_mm": round(rainfall_row.get("forecast", 0.0), 3),
                "rain_forecast_days": rainfall_row.get("forecast_days", 0),
                "pests": pests,
            })
        series.append({
            "location": slug,
            "district": district,
            "weeks": weeks,
        })

    # --- the direction of association, per location and pest
    directions = []
    for entry in series:
        for pest in PESTS:
            xs, ys = [], []
            for week in entry["weeks"]:
                probability = (week["pests"].get(pest) or {}).get("probability")
                if probability is None:
                    continue
                if week["rain_actual_days"] == 0:
                    continue
                xs.append(week["rain_actual_mm"])
                ys.append(probability)
            if len(xs) < MIN_WEEKS:
                continue
            rho = _spearman(xs, ys)
            if rho is None:
                continue
            directions.append({
                "location": entry["location"],
                "district": entry["district"],
                "pest": pest,
                "n": len(xs),
                "spearman_rho": round(rho, 4),
                "direction": ("rain raises the risk" if rho > 0.15 else
                              "rain lowers the risk" if rho < -0.15 else
                              "no clear direction"),
            })

    report = {
        "ok": True,
        "locations": len(series),
        "weeks": max((len(s["weeks"]) for s in series), default=0),
        "pests": list(PESTS),
        "the series": series,
        "the directions": directions,
        "the note": (
            "the direction is a Spearman correlation between the advisory's weekly "
            "rainfall and the model's probability for the same location and week, "
            "computed from the published numbers. It is not stated for fewer than "
            f"{MIN_WEEKS} weeks, because it would be noise."),
        "artefact": str(Path(out_path or MECHANISM)),
        "generated_utc": utcnow(),
    }
    Path(out_path or MECHANISM).write_text(json.dumps(report, indent=2))
    return report


def _spearman(xs: list[float], ys: list[float]) -> float | None:
    """The Spearman rank correlation of two series."""
    if len(xs) < 3 or len(xs) != len(ys):
        return None
    rx = _ranks(xs)
    ry = _ranks(ys)
    n = len(rx)
    mx = sum(rx) / n
    my = sum(ry) / n
    num = sum((a - mx) * (b - my) for a, b in zip(rx, ry))
    dx = sum((a - mx) ** 2 for a in rx) ** 0.5
    dy = sum((b - my) ** 2 for b in ry) ** 0.5
    if dx == 0 or dy == 0:
        return None
    return num / (dx * dy)


def _ranks(values: list[float]) -> list[float]:
    """The average ranks of the values (the ties share a rank)."""
    order = sorted(range(len(values)), key=lambda i: values[i])
    ranks = [0.0] * len(values)
    i = 0
    while i < len(order):
        j = i
        while j + 1 < len(order) and values[order[j + 1]] == values[order[i]]:
            j += 1
        average = (i + j) / 2.0 + 1.0
        for k in range(i, j + 1):
            ranks[order[k]] = average
        i = j + 1
    return ranks


if __name__ == "__main__":
    print(json.dumps(build_mechanism(), indent=2, default=str))
