"""Fetch the weather for the advisory's locations.

The label corpus covers 18 locations; the weather was fetched for the six tiered
districts only. The model needs the weather at **every** location it has a label for,
because the cross-validation groups by location.

Each point is the area-weighted centroid of the ERA5 cells over the district
(`locations_geo.area_weighted_centroid`), not the geometric centroid: a point sample at
the centroid can sit in a different grid cell than the district's centre, and the
district-level means would then be biased.

Every request is charged against the byte ledger.
"""

from __future__ import annotations

import csv
import json
from pathlib import Path

from .budget import default_budget
from .locations_geo import location_points
from .paths import RAW, ensure_dirs, utcnow
from .sources import weather

LABEL_PANEL = RAW.parent / "curated" / "label_panel.csv"


def label_locations(panel: Path = None) -> list[str]:
    """The locations that carry pest labels."""
    panel = Path(panel or LABEL_PANEL)
    if not panel.exists():
        return []
    out: set[str] = set()
    with open(panel, newline="", encoding="utf-8") as fh:
        for row in csv.DictReader(fh):
            name = (row.get("location_slug") or "").strip()
            if name:
                out.add(name)
    return sorted(out)


def main(argv=None) -> dict:
    import argparse

    p = argparse.ArgumentParser(prog="cotton-ews-weather")
    p.add_argument("--dry-run", action="store_true",
                   help="resolve the points and report the cost without fetching")
    args = p.parse_args(argv)

    ensure_dirs()
    names = label_locations()
    points, unresolved = location_points(names)
    budget = default_budget(".")

    # the locations the cache already has
    have = set()
    if weather.CACHE_CSV.exists():
        with open(weather.CACHE_CSV, newline="", encoding="utf-8") as fh:
            for row in csv.DictReader(fh):
                have.add(row["location_slug"])
    todo = {n: pt for n, pt in points.items() if n not in have}

    report = {
        "locations_with_labels": len(names),
        "the points resolved": len(points),
        "unresolved": unresolved,
        "already_cached": sorted(have & set(points)),
        "to_fetch": sorted(todo),
        "budget_remaining_gib": round(budget.remaining / 1024**3, 3),
        "generated_utc": utcnow(),
    }
    if args.dry_run:
        report["ok"] = True
        report["fetched"] = []
        print(json.dumps(report, indent=2))
        return report

    result = weather.fetch_all(todo, budget)
    report["ok"] = True
    report["fetched"] = sorted(todo)
    report["weather_result"] = {k: v for k, v in result.items() if k != "locations"}
    print(json.dumps(report, indent=2))
    return report


if __name__ == "__main__":
    main()
