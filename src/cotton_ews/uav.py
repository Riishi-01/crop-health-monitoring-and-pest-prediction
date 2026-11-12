"""The UAV survey plan (M-8).

The plan answers the operational question: *given one drone and a limited number of
field visits, what should be flown?* It is derived from the fused ranking - the
fields the advisory and the satellite say to look at - and it is compared against the
same computation for a blanket survey of the district's whole mapped cotton area, so
the saving is a number and not a claim.

**The flight geometry** is the worked default of `02-math-engine.md` §9.2, cited:

| Parameter | Value | Source |
|---|---|---|
| Altitude AGL | 30 m | SRS R15 (25-40 m by canopy height) |
| Sensor pixel pitch | 3.2 µm | SRS R15 |
| Focal length | 12 mm | SRS R15 |
| Image width | 5472 px | SRS R15 |
| Forward / side overlap | 75 % / 70 % | SRS R15 |
| Flight speed | 2.5 m/s | SRS R15 (the phenotyping mode's speed) |

which gives a ground sample distance of **8.0 mm/px**, a swath of **43.8 m** and a
flight-line spacing of **13.1 m**.

**The line count follows the geometry, not the letter of §9.3.** The lines are laid
*parallel* to a field's dominant axis, so the number of them is set by the extent
**across** the field, not along it: ``n = ceil(L_cross / d_line) + 1``. The locked
document writes ``ceil(L_axis / d_line) + 1``, which for an elongated field
overstates the lines by the axis ratio - a factor of four for a 1:4 field. Both
numbers are reported: the plan uses the geometric one, and the document's is carried
in the report so the difference is visible rather than buried.

The turn and the sortie limit are **operating assumptions**, not citations: they are
named as such in the plan and in the report.
"""

from __future__ import annotations

import csv
import json
import math
from pathlib import Path

from .paths import CURATED, ensure_dirs, utcnow

FIELD_GEOMETRY = CURATED / "field_geometry.geojson"
FIELD_TABLE = CURATED / "field_table.csv"
FIELD_RANKING = CURATED / "field_ranking.parquet"
UAV_PLAN = CURATED / "uav_plan.csv"
UAV_REPORT = CURATED / "uav_report.json"

# --- the cited sensor geometry (02-math-engine.md §9.2)
ALTITUDE_M = 30.0
PIXEL_PITCH_UM = 3.2
FOCAL_LENGTH_MM = 12.0
IMAGE_WIDTH_PX = 5472
FORWARD_OVERLAP = 0.75
SIDE_OVERLAP = 0.70

# --- the operating assumptions (named as such in every artefact)
FLIGHT_SPEED_MS = 2.5          # m/s, the phenotyping-mode speed of SRS R15
TURN_SECONDS = 20.0            # s per 180° turn
TURN_LENGTH_M = 43.8           # m, one swath across the field
SORTIE_MINUTES = 25.0          # min, the endurance of one battery

#: The area floors the plan is reported at: the retained layer's floor, and the two
#: operational floors of the earlier decision.
FLOORS_HA = (0.1, 0.5, 1.0)

#: How many fields per pest the plan covers (the ranking's "visit" set).
TOP_N = 10


def gsd_cm() -> float:
    """The ground sample distance, in centimetres."""
    gsd_mm = ALTITUDE_M * 1000.0 * (PIXEL_PITCH_UM / 1000.0) / FOCAL_LENGTH_MM
    return gsd_mm / 10.0


def swath_m() -> float:
    """The swath width on the ground, in metres."""
    return (gsd_cm() / 100.0) * IMAGE_WIDTH_PX


def line_spacing_m() -> float:
    """The flight-line spacing, in metres."""
    return swath_m() * (1.0 - SIDE_OVERLAP)


def _read_csv(path: Path) -> list[dict]:
    if not path.exists():
        return []
    with open(path, newline="", encoding="utf-8") as fh:
        return list(csv.DictReader(fh))


def field_axes(path: Path = None) -> dict[str, dict]:
    """Each field's dominant axis and its area, from the field layer.

    The **axis ratio** is the principal component of the boundary's point cloud: the
    larger eigenvalue is along the field's long axis, the smaller across it, and the
    ratio of their square roots is the axis ratio (the minor over the major, which is
    the convention the math engine's formulas use).

    The geometry is in the working CRS (EPSG:32644), so the ratio is planar and needs
    no reprojection.
    """
    import json as _json

    path = Path(path or FIELD_GEOMETRY)
    out: dict[str, dict] = {}
    if not path.exists():
        return out
    with open(path, encoding="utf-8") as fh:
        data = _json.load(fh)
    for feature in data.get("features", []):
        props = feature.get("properties") or {}
        fid = props.get("field_id")
        geom = feature.get("geometry") or {}
        points = []
        for ring in geom.get("coordinates", []):
            for pt in ring:
                if len(pt) >= 2:
                    points.append((float(pt[0]), float(pt[1])))
        if len(points) < 3:
            continue
        n = len(points)
        mx = sum(p[0] for p in points) / n
        my = sum(p[1] for p in points) / n
        sxx = sum((p[0] - mx) ** 2 for p in points) / n
        syy = sum((p[1] - my) ** 2 for p in points) / n
        sxy = sum((p[0] - mx) * (p[1] - my) for p in points) / n
        # the eigenvalues of the 2x2 covariance
        tr = sxx + syy
        det = sxx * syy - sxy * sxy
        disc = max(0.0, tr * tr / 4.0 - det)
        root = math.sqrt(disc)
        l1 = tr / 2.0 + root
        l2 = max(1e-9, tr / 2.0 - root)
        ratio = math.sqrt(l2 / l1) if l1 > 0 else 1.0
        angle = 0.5 * math.atan2(2.0 * sxy, sxx - syy)
        out[fid] = {
            "area_ha": float(props.get("area_ha") or 0.0),
            "area_class": props.get("area_class", ""),
            "axis_ratio": min(1.0, max(1e-3, ratio)),
            "axis_angle_deg": (math.degrees(angle) + 360.0) % 180.0,
            "perimeter_m": _perimeter(points),
        }
    return out


def _perimeter(points: list[tuple[float, float]]) -> float:
    total = 0.0
    for i in range(len(points)):
        x0, y0 = points[i]
        x1, y1 = points[(i + 1) % len(points)]
        total += math.hypot(x1 - x0, y1 - y0)
    return total


def plan_field(area_ha: float, axis_ratio: float) -> dict:
    """The flight plan for one field.

    The flight lines run **along** the field's dominant axis, so the number of lines
    is set by the extent across the field:

        L_axis  = sqrt(A / eta)      the long axis: the length of one flight line
        L_cross = sqrt(A * eta)      the short axis: the extent the lines cover
        n       = ceil(L_cross / d_line) + 1
        L_total = n * L_axis + (n - 1) * L_turn
        T       = L_total / v + (n - 1) * t_turn
    """
    d_line = line_spacing_m()
    area_m2 = max(0.0, area_ha) * 10000.0
    eta = min(1.0, max(1e-3, axis_ratio))
    l_axis = math.sqrt(area_m2 / eta)
    l_cross = math.sqrt(area_m2 * eta)
    n_lines = int(math.ceil(l_cross / d_line)) + 1
    l_turn = TURN_LENGTH_M
    l_total = n_lines * l_axis + (n_lines - 1) * l_turn
    minutes = l_total / FLIGHT_SPEED_MS / 60.0 + (n_lines - 1) * TURN_SECONDS / 60.0
    sorties = int(math.ceil(minutes / SORTIE_MINUTES)) if minutes > 0 else 0
    # the locked document's line count, carried for comparison
    n_lines_doc = int(math.ceil(l_axis / d_line)) + 1
    return {
        "n_lines": n_lines,
        "n_lines_the_locked_formula": n_lines_doc,
        "line_length_m": round(l_axis, 2),
        "cross_length_m": round(l_cross, 2),
        "total_length_m": round(l_total, 2),
        "flight_minutes": round(minutes, 3),
        "sorties": sorties,
    }


def _plan_rows(ranking_path: Path = None, plan_week: int = None) -> list[dict]:
    """The ranked fields of the plan week, per pest."""
    import pyarrow.parquet as pq

    path = Path(ranking_path or FIELD_RANKING)
    if not path.exists():
        return []
    table = pq.read_table(path)
    rows = table.to_pylist()
    if plan_week is None:
        weeks = [r["week_index"] for r in rows if r.get("district_slug")]
        plan_week = max(weeks) if weeks else None
    out = [r for r in rows
           if r.get("week_index") == plan_week and int(r.get("rank") or 0) <= TOP_N]
    return out


def build_plan(ranking_path: Path = None, out_path: Path = None) -> dict:
    """The UAV survey plan: the targeted survey against the blanket one."""
    ensure_dirs()
    axes = field_axes()
    if not axes:
        return {"ok": False, "reason": "the field geometry is missing"}
    ranked = _plan_rows(ranking_path)
    if not ranked:
        return {"ok": False, "reason": "the field ranking is missing"}

    districts = sorted({r["district_slug"] for r in ranked})
    plan_week = max(r["week_index"] for r in ranked)

    rows_out: list[dict] = []
    totals: list[dict] = []

    for district in districts:
        here = [r for r in ranked if r["district_slug"] == district]
        fields = {fid: axes[fid] for fid in axes
                  if fid.split("-")[0] == district and fid in axes}
        for floor in FLOORS_HA:
            # --- the targeted set: the top fields per pest, at this floor
            targets: dict[str, dict] = {}
            for r in here:
                info = axes.get(r["field_id"])
                if info is None or info["area_ha"] < floor:
                    continue
                current = targets.get(r["field_id"])
                if current is None or int(r["rank"]) < int(current["rank"]):
                    targets[r["field_id"]] = r
            targeted_minutes = 0.0
            targeted_length = 0.0
            targeted_sorties = 0
            targeted_lines = 0
            for fid, r in sorted(targets.items()):
                info = axes[fid]
                plan = plan_field(info["area_ha"], info["axis_ratio"])
                targeted_minutes += plan["flight_minutes"]
                targeted_length += plan["total_length_m"]
                targeted_sorties += plan["sorties"]
                targeted_lines += plan["n_lines"]
                rows_out.append({
                    "field_id": fid,
                    "district_slug": district,
                    "area_ha": round(info["area_ha"], 4),
                    "n_lines": plan["n_lines"],
                    "line_length_m": plan["line_length_m"],
                    "total_length_m": plan["total_length_m"],
                    "flight_minutes": plan["flight_minutes"],
                    "sorties": plan["sorties"],
                    "gsd_cm": round(gsd_cm(), 3),
                    "swath_m": round(swath_m(), 2),
                    "line_spacing_m": round(line_spacing_m(), 2),
                    "plan_type": "targeted",
                    "row_type": "field",
                    "week_index": plan_week,
                    "pest": r.get("pest"),
                    "rank": r.get("rank"),
                    "fused_score": r.get("fused_score"),
                    "axis_ratio": round(info["axis_ratio"], 4),
                    "axis_angle_deg": round(info["axis_angle_deg"], 1),
                    "floor_ha": floor,
                })
            # --- the blanket: the identical computation over the whole district
            blanket_minutes = 0.0
            blanket_length = 0.0
            blanket_sorties = 0
            blanket_lines = 0
            blanket_ha = 0.0
            n_fields = 0
            for info in fields.values():
                if info["area_ha"] < floor:
                    continue
                plan = plan_field(info["area_ha"], info["axis_ratio"])
                blanket_minutes += plan["flight_minutes"]
                blanket_length += plan["total_length_m"]
                blanket_sorties += plan["sorties"]
                blanket_lines += plan["n_lines"]
                blanket_ha += info["area_ha"]
                n_fields += 1
            # --- the blanket as one contiguous block: the physically flown number
            block = _block_plan(blanket_ha)
            targeted_ha = sum(axes[fid]["area_ha"] for fid in targets)
            for plan_type, minutes, length, sorties, lines, ha, count in (
                    ("targeted", targeted_minutes, targeted_length, targeted_sorties,
                     targeted_lines, targeted_ha, len(targets)),
                    ("blanket", blanket_minutes, blanket_length, blanket_sorties,
                     blanket_lines, blanket_ha, n_fields)):
                totals.append({
                    "field_id": "__district_total__",
                    "district_slug": district,
                    "area_ha": round(ha, 4),
                    "n_lines": lines,
                    "line_length_m": round(length / max(1, lines), 2),
                    "total_length_m": round(length, 2),
                    "flight_minutes": round(minutes, 3),
                    "sorties": sorties,
                    "gsd_cm": round(gsd_cm(), 3),
                    "swath_m": round(swath_m(), 2),
                    "line_spacing_m": round(line_spacing_m(), 2),
                    "plan_type": plan_type,
                    "row_type": "total",
                    "week_index": plan_week,
                    "pest": "",
                    "rank": "",
                    "fused_score": "",
                    "axis_ratio": "",
                    "axis_angle_deg": "",
                    "floor_ha": floor,
                    "n_fields": count,
                })
            totals.append({
                "field_id": "__district_block__",
                "district_slug": district,
                "area_ha": round(blanket_ha, 4),
                "n_lines": block["n_lines"],
                "line_length_m": "",
                "total_length_m": round(block["total_length_m"], 2),
                "flight_minutes": round(block["flight_minutes"], 3),
                "sorties": block["sorties"],
                "gsd_cm": round(gsd_cm(), 3),
                "swath_m": round(swath_m(), 2),
                "line_spacing_m": round(line_spacing_m(), 2),
                "plan_type": "blanket_block",
                "row_type": "total",
                "week_index": plan_week,
                "pest": "",
                "rank": "",
                "fused_score": "",
                "axis_ratio": "",
                "axis_angle_deg": "",
                "floor_ha": floor,
                "n_fields": n_fields,
            })
            # --- the targeted set flown as **one block**: the like-for-like number.
            # The per-field plan charges every field four lines and three turns, so
            # for small scattered fields it costs more than flying the same hectares
            # as one block - an operator would group the adjacent fields.
            tblock = _block_plan(targeted_ha)
            totals.append({
                "field_id": "__targeted_block__",
                "district_slug": district,
                "area_ha": round(targeted_ha, 4),
                "n_lines": tblock["n_lines"],
                "line_length_m": "",
                "total_length_m": round(tblock["total_length_m"], 2),
                "flight_minutes": round(tblock["flight_minutes"], 3),
                "sorties": tblock["sorties"],
                "gsd_cm": round(gsd_cm(), 3),
                "swath_m": round(swath_m(), 2),
                "line_spacing_m": round(line_spacing_m(), 2),
                "plan_type": "targeted_block",
                "row_type": "total",
                "week_index": plan_week,
                "pest": "",
                "rank": "",
                "fused_score": "",
                "axis_ratio": "",
                "axis_angle_deg": "",
                "floor_ha": floor,
                "n_fields": len(targets),
            })

    cols = ["field_id", "district_slug", "area_ha", "n_lines", "line_length_m",
            "total_length_m", "flight_minutes", "sorties", "gsd_cm", "swath_m",
            "line_spacing_m", "plan_type", "row_type", "week_index", "pest", "rank",
            "fused_score", "axis_ratio", "axis_angle_deg", "floor_ha", "n_fields"]
    out_path = Path(out_path or UAV_PLAN)
    with open(out_path, "w", newline="", encoding="utf-8") as fh:
        wri = csv.DictWriter(fh, fieldnames=cols)
        wri.writeheader()
        for r in rows_out + totals:
            wri.writerow({c: r.get(c, "") for c in cols})

    report = {
        "ok": True,
        "plan_week": plan_week,
        "districts": districts,
        "the fields targeted": len(rows_out),
        "the flight geometry": {
            "altitude_agl_m": ALTITUDE_M,
            "gsd_cm": round(gsd_cm(), 3),
            "swath_m": round(swath_m(), 2),
            "line_spacing_m": round(line_spacing_m(), 2),
            "forward_overlap": FORWARD_OVERLAP,
            "side_overlap": SIDE_OVERLAP,
            "flight_speed_m_s": FLIGHT_SPEED_MS,
            "turn_seconds": TURN_SECONDS,
            "turn_length_m": TURN_LENGTH_M,
            "sortie_minutes": SORTIE_MINUTES,
            "sources": {
                "geometry": "02-math-engine.md §9.2 (SRS R15)",
                "flight_speed": "SRS R15 (the phenotyping mode's speed)",
                "turn_and_sortie": "operating assumption, not a citation",
            },
        },
        "the totals": totals,
        "artefact": str(out_path),
        "generated_utc": utcnow(),
    }
    (CURATED / "uav_report.json").write_text(json.dumps(report, indent=2))
    return report


def _block_plan(area_ha: float) -> dict:
    """The blanket survey as **one contiguous block**: the physically flown number.

    The per-field computation charges every field four flight lines and three turns,
    whatever its size, so a district of 55,000 small fields costs more than the area
    needs. Flown as a block, the same area costs the area divided by the line spacing.
    Both numbers are reported; the block is what a drone would actually fly.
    """
    d_line = line_spacing_m()
    area_m2 = max(0.0, area_ha) * 10000.0
    total_length = area_m2 / d_line
    minutes = total_length / FLIGHT_SPEED_MS / 60.0
    # a square block of that area, for the line count
    side = math.sqrt(area_m2) if area_m2 > 0 else 0.0
    n_lines = int(math.ceil(side / d_line)) + 1 if side > 0 else 0
    return {
        "n_lines": n_lines,
        "total_length_m": total_length,
        "flight_minutes": minutes,
        "sorties": int(math.ceil(minutes / SORTIE_MINUTES)) if minutes > 0 else 0,
    }


if __name__ == "__main__":
    print(json.dumps(build_plan(), indent=2, default=str))
