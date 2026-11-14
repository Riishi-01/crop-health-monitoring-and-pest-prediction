"""The CLI. One entry point for every stage.

    python -m cotton_ews <command> [options]

Commands mirror the Makefile targets.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import numpy as np

from .budget import default_budget
from .goal import report as goal_report
from .paths import CONFIG, CURATED, ROOT, ensure_dirs


def _budget(args):
    return default_budget(ROOT)


def cmd_budget(args):
    print(json.dumps(_budget(args).report(), indent=2))


def cmd_goal(args):
    print(goal_report(_budget(args)))


def cmd_advisories(args):
    from .sources import advisories

    ensure_dirs()
    result = advisories.scrape(_budget(args))
    print(json.dumps(result, indent=2))
    return result


def cmd_geo(args):
    from .sources import geo

    ensure_dirs()
    result = geo.acquire(_budget(args))
    print(json.dumps(result, indent=2))
    return result


def cmd_index(args):
    from .sources import satellite
    from .sources import geo

    ensure_dirs()
    report = geo.resolve_aoi(geo.load_config())
    slug = args.district
    aoi = geo.load_aoi(report, slug)
    if aoi is None:
        print(json.dumps({"error": f"AOI for {slug} did not resolve", "districts": report["districts"]}, indent=2))
        return {"error": "aoi"}
    rows = satellite.build_index(aoi["geometry"], slug, args.start, args.end)
    print(json.dumps({
        "district": slug,
        "scenes": len(rows),
        "tiles": sorted({r["grid_code"] for r in rows}),
        "le80": len([r for r in rows if float(r["eo_cloud_cover"] or 100) <= 80]),
        "le60": len([r for r in rows if float(r["eo_cloud_cover"] or 100) <= 60]),
        "radiometry": sorted({r["radiometry_kind"] for r in rows}),
    }, indent=2))
    return {"scenes": len(rows)}


def cmd_plan(args):
    from .sources import satellite
    from .sources import geo

    ensure_dirs()
    report = geo.resolve_aoi(geo.load_config())
    aoi = geo.load_aoi(report, args.district)
    rows = [r for r in satellite.load_index(args.district) if r.get("district") == args.district]
    if not rows:
        print(json.dumps({"error": "no scene index for this district; run `index` first"}, indent=2))
        return {"error": "no index"}
    remaining = _budget(args).category_remaining("satellite")
    plan = satellite.plan_batches(rows, aoi["bbox"], remaining,
                                  bands=args.bands.split(",") if args.bands else None,
                                  max_per_window=args.max_per_window, phase=args.phase)
    satellite.write_json(satellite.batch_plan_path(args.phase), plan)
    print(json.dumps({k: v for k, v in plan.items() if k != "batches"}, indent=2))
    print(f"  first 5 batches:")
    for b in plan["batches"][:5]:
        print(f"    w{b['window_index']:>2} {b['date']} cloud={b['cloud']:5.1f} "
              f"{b['grid_code']} {b.get('estimated_mb', 0):7.1f} MB")
    return plan


def cmd_composite(args):
    from .sources import satellite
    from .sources import geo

    ensure_dirs()
    report = geo.resolve_aoi(geo.load_config())
    aoi = geo.load_aoi(report, args.district)
    rows = [r for r in satellite.load_index(args.district) if r.get("district") == args.district]
    plan = satellite.read_json(satellite.batch_plan_path(args.phase))
    if not plan:
        print(json.dumps({"error": "no batch plan; run `plan` first"}, indent=2))
        return {"error": "no plan"}
    result = satellite.run_plan(args.district, rows, plan, aoi["bbox"], _budget(args),
                                 limit=args.limit, bands=args.bands.split(",") if args.bands else None,
                                 phase=args.phase)
    print(json.dumps(result, indent=2))
    return result


def cmd_weather(args):
    from .sources import weather

    ensure_dirs()
    locs = weather.district_centroids()
    if args.district and args.district != "all":
        locs = {k: v for k, v in locs.items() if k == args.district}
    result = weather.fetch_all(locs, _budget(args))
    print(json.dumps(result, indent=2))
    return result


def cmd_publish(args):
    from .publish import publish

    ensure_dirs()
    result = publish()
    print(json.dumps(result, indent=2))
    return result


def cmd_validate(args):
    from .validate import validate

    result = validate()
    print(json.dumps(result, indent=2))
    if not result["ok"]:
        raise SystemExit(1)
    return result


def cmd_all(args):
    """Everything offline against the cached raw layer."""
    for fn in (cmd_spatial, cmd_publish, cmd_validate):
        fn(args)
    return {"ok": True}


def cmd_area(args):
    from .sources import area

    ensure_dirs()
    result = area.fetch_anchors(_budget(args), args.district)
    print(json.dumps(result, indent=2))
    return result


def _guard(stage: str, args) -> None:
    """Refuse to start a stage that would thrash swap."""
    from .memory import describe, require_headroom

    force = bool(getattr(args, "force_memory", False))
    if not force:
        print(f"  [memory] {describe(stage)}")
    require_headroom(stage, force=force)


def cmd_spatial(args):
    from .spatial import build_field_layer

    ensure_dirs()
    _guard("spatial", args)
    result = build_field_layer(args.district, _budget(args),
                               min_area_ha=getattr(args, "min_area_ha", None) or 0.1)
    print(json.dumps(result, indent=2, default=str))
    return result


def cmd_classify(args):
    """The per-pixel crop classification."""
    from .aoi import aoi_mask, grid_for
    from .classify import classify

    ensure_dirs()
    district = args.district
    grid = grid_for(district)
    aoi = aoi_mask(district)
    result = classify(district, grid, aoi)
    print(json.dumps(result, indent=2, default=str))
    return result


def cmd_worldcover(args):
    """The independent check: ESA WorldCover, against the saved mask."""
    from .aoi import aoi_mask, grid_for
    from .paths import RAW
    from . import phenology
    from . import worldcover
    from .spatial import WORLDCOVER_REPORT, _resolution_bbox
    from .paths import write_json, PIXELS_PER_HA

    ensure_dirs()
    district = args.district
    mask_file = phenology.PHENOLOGY_DIR / f"{district}_mask.npy"
    if not mask_file.exists():
        print(json.dumps({"error": f"{mask_file} does not exist; run `spatial` first"},
                         indent=2))
        return {"error": "no mask"}
    grid = grid_for(district)
    aoi = aoi_mask(district)
    mask = np.load(mask_file)
    bbox = _resolution_bbox(district)
    wc_mask, _classes = worldcover.cropland_mask(
        district, grid, bbox, budget=_budget(args),
        progress=lambda tile, what: print(f"  [worldcover] {tile}: {what}", flush=True))
    report = worldcover.compare(mask, wc_mask, aoi, float(aoi.sum()) / PIXELS_PER_HA)
    # the cropland **domain** is the apples-to-apples comparison: WorldCover's class 40
    # is all cropland, while the field layer is a cotton candidate layer
    domain_file = phenology.PHENOLOGY_DIR / f"{district}_domain.npy"
    if domain_file.exists():
        domain = np.load(domain_file)
        report["cropland_domain"] = worldcover.compare(
            domain, wc_mask, aoi, float(aoi.sum()) / PIXELS_PER_HA)
    write_json(WORLDCOVER_REPORT, report)
    print(json.dumps(report, indent=2, default=str))
    return report


def cmd_labels(args):
    """Parse the advisory corpus: the rainfall tables and the pest labels."""
    from .labels import build_all

    ensure_dirs()
    result = build_all()
    print(json.dumps(result, indent=2))
    return result


def cmd_features(args):
    """The feature table: the label joined to the weather."""
    from .features import build_features

    ensure_dirs()
    result = build_features()
    print(json.dumps(result, indent=2))
    return result


def cmd_model(args):
    """The per-pest above-ETL model: both CV schemes, the baselines, the risk panel."""
    from .model import predict_risk, train_all

    ensure_dirs()
    result = train_all()
    risk = predict_risk()
    print(json.dumps({
        "meta": result["meta"],
        "the pests": {p: ("error: " + r["error"]) if "error" in r
                      else {m: {s: {"pr_auc": v.get("pr_auc"),
                                   "precision_at_5": v.get("precision_at_5"),
                                   "folds": v.get("folds"),
                                   "fold_mean": v.get("fold_mean"),
                                   "fold_std": v.get("fold_std")}
                              for s, v in schemes.items()}
                      for m, schemes in r["results"].items()}
                      for p, r in result["results"].items()},
        "the risk panel": risk,
    }, indent=2, default=str))
    return result


def cmd_fusion(args):
    """The fused ranking: the district risk and the field's own condition."""
    from .fusion import FieldSeries, build_ranking, weight_sensitivity

    ensure_dirs()
    series = FieldSeries.load()
    result = build_ranking(series=series)
    sensitivity = weight_sensitivity(series)
    print(json.dumps({"the ranking": result, "the weight sensitivity": sensitivity},
                     indent=2, default=str))
    return result


def cmd_uav(args):
    """The UAV survey plan: the targeted survey against the blanket one."""
    from .uav import build_plan

    ensure_dirs()
    result = build_plan()
    print(json.dumps(result, indent=2, default=str))
    return result


def cmd_mechanism(args):
    """The mechanism series: the advisory's rainfall and the model's verdict, week by week."""
    from .mechanism import build_mechanism

    ensure_dirs()
    result = build_mechanism()
    print(json.dumps({k: v for k, v in result.items() if k != "the series"},
                     indent=2, default=str))
    return result


def cmd_water(args):
    """M-6: the water-variance removal — the features, the forest, the residual."""
    from .water import build

    district = getattr(args, "district", None) or "warangal"
    ensure_dirs()
    result = build(district)
    print(json.dumps(result, indent=2, default=str))
    return result


def cmd_spectral(args):
    """M-7: the district spectral weekly table (NDVI/NDRE/NDMI per composite window)."""
    from .spectral import spectral_weekly

    district = getattr(args, "district", None) or "warangal"
    ensure_dirs()
    result = spectral_weekly(district)
    print(json.dumps(result, indent=2, default=str))
    return result


def cmd_spectral_model(args):
    """M-8: the spectral pest model — does the canopy signature add signal?"""
    from .spectral_model import build

    ensure_dirs()
    result = build()
    print(json.dumps(result, indent=2, default=str))
    return result


def cmd_pesticide(args):
    """M-9: the pesticide recommendation table with per-acre doses (from the advisory prose)."""
    from .pesticide import build

    ensure_dirs()
    result = build()
    print(json.dumps(result, indent=2, default=str))
    return result


def cmd_weather_weekly(args):
    """M-10: weekly weather aggregates per advisory week (Warangal)."""
    from .weather_weekly import build

    ensure_dirs()
    result = build()
    print(json.dumps(result, indent=2, default=str))
    return result


def cmd_report(args):
    """The validation report: every metric, traceable to an executed run."""
    from .report import build_report

    ensure_dirs()
    result = build_report(args.district)
    print(json.dumps({
        "district": result["district"],
        "generated_utc": result["generated_utc"],
        "not_executed": result["not_executed"],
        "sections": [{"section": s["section"], "status": s.get("status")}
                     for s in result["sections"]],
        "artefact": str(CURATED / "validation_report.json"),
    }, indent=2))
    return result


def main(argv=None):
    p = argparse.ArgumentParser(prog="cotton_ews", description=__doc__)
    sub = p.add_subparsers(dest="command", required=True)

    sub.add_parser("budget", help="print the byte ledger").set_defaults(func=cmd_budget)
    sub.add_parser("goal", help="print the goal state").set_defaults(func=cmd_goal)
    sub.add_parser("advisories", help="scrape the CICR advisory corpus").set_defaults(func=cmd_advisories)
    sub.add_parser("geo", help="resolve the district AOIs").set_defaults(func=cmd_geo)

    q = sub.add_parser("index", help="build the satellite scene index")
    q.add_argument("--district", default="warangal")
    q.add_argument("--start", default="2026-05-15")
    q.add_argument("--end", default="2026-12-05")
    q.set_defaults(func=cmd_index)

    q = sub.add_parser("plan", help="build the budget-aware batch plan")
    q.add_argument("--district", default="warangal")
    q.add_argument("--max-per-window", type=int, default=3)
    q.add_argument("--phase", type=int, default=1)
    q.add_argument("--bands", default=None)
    q.set_defaults(func=cmd_plan)

    q = sub.add_parser("composite", help="run the batch plan: read, mask, composite")
    q.add_argument("--district", default="warangal")
    q.add_argument("--limit", type=int, default=0, help="0 = all batches in the plan")
    q.add_argument("--bands", default=None)
    q.add_argument("--phase", type=int, default=1)
    q.set_defaults(func=cmd_composite)

    sub.add_parser("publish", help="curated artefacts -> site/data/*.js").set_defaults(func=cmd_publish)
    sub.add_parser("validate", help="schema-validate every artefact").set_defaults(func=cmd_validate)
    sub.add_parser("all", help="everything offline against the cached raw layer").set_defaults(func=cmd_all)

    q = sub.add_parser("area", help="fetch the official area anchor")
    q.add_argument("--district", default="warangal")
    q.set_defaults(func=cmd_area)

    q = sub.add_parser("weather", help="fetch the daily meteorology")
    q.add_argument("--district", default="all")
    q.set_defaults(func=cmd_weather)

    q = sub.add_parser("spatial", help="indices, delineation, field polygons")
    q.add_argument("--min-area-ha", type=float, default=None,
                   help="the retain floor, in hectares (default: paths.MIN_FIELD_HA)")
    q.add_argument("--force-memory", action="store_true",
                   help="run even if the projected peak exceeds the available RAM")
    q.add_argument("--district", default="warangal")
    q.set_defaults(func=cmd_spatial)

    q = sub.add_parser("labels", help="parse the advisory corpus")
    q.set_defaults(func=cmd_labels)

    q = sub.add_parser("features", help="build the feature table")
    q.set_defaults(func=cmd_features)

    q = sub.add_parser("model", help="train the per-pest above-ETL model")
    q.set_defaults(func=cmd_model)

    q = sub.add_parser("fusion", help="build the fused field ranking")
    q.set_defaults(func=cmd_fusion)

    q = sub.add_parser("uav", help="build the UAV survey plan")
    q.set_defaults(func=cmd_uav)

    q = sub.add_parser("mechanism", help="build the mechanism series (the advisory's rainfall "
                                         "and the model's verdict, week by week)")
    q.set_defaults(func=cmd_mechanism)

    q = sub.add_parser("water", help="M-6: the water-variance removal (the features, the "
                                     "forest, the candidate biotic residual)")
    q.add_argument("--district", default="warangal")
    q.set_defaults(func=cmd_water)

    q = sub.add_parser("spectral", help="M-7: the district spectral weekly table "
                                       "(NDVI/NDRE/NDMI per composite window)")
    q.add_argument("--district", default="warangal")
    q.set_defaults(func=cmd_spectral)

    q = sub.add_parser("spectral-model", help="M-8: the spectral pest model "
                                             "(does the canopy signature add signal?)")
    q.set_defaults(func=cmd_spectral_model)

    q = sub.add_parser("pesticide", help="M-9: the pesticide recommendation table "
                                        "with per-acre doses (from the advisory prose)")
    q.set_defaults(func=cmd_pesticide)

    q = sub.add_parser("weather-weekly", help="M-10: weekly weather aggregates per "
                                              "advisory week (Warangal)")
    q.set_defaults(func=cmd_weather_weekly)

    q = sub.add_parser("worldcover", help="the independent ESA WorldCover check")
    q.add_argument("--district", default="warangal")
    q.set_defaults(func=cmd_worldcover)

    q = sub.add_parser("report", help="the validation report")
    q.add_argument("--district", default="warangal")
    q.set_defaults(func=cmd_report)

    q = sub.add_parser("classify", help="the per-pixel crop classification")
    q.add_argument("--district", default="warangal")
    q.set_defaults(func=cmd_classify)

    args = p.parse_args(argv)
    args.func(args)


if __name__ == "__main__":
    sys.exit(main() or 0)
