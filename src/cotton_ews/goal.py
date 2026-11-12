"""The goal's state machine and its reporter.

`make goal` prints the whole picture in one screen: the budget, the task table, and the
artefacts that exist. The state lives in `data/state/run_state.json` so that a session can
pick up where the last one stopped.
"""

from __future__ import annotations

import json
from pathlib import Path

from .budget import Budget
from .paths import STATE, ensure_dirs, read_json, utcnow, write_json

RUN_STATE = STATE / "run_state.json"

#: The task table from the goal document. `done` is set by the stage that produces the
#: artefact. The artefact paths are the ones the pipeline **actually writes** — the
#: table looked for `.parquet` files while the pipeline writes `.csv`, so every stage
#: after the delineation reported itself as unfinished.
TASKS = [
    ("S1.1", "Repo scaffold: package, Makefile, pyproject, config/aoi.yaml", "pyproject.toml"),
    ("S1.2", "The byte ledger refuses a read that would exceed the cap", "src/cotton_ews/budget.py"),
    ("S1.3", "Advisory corpus: 216 PDFs, manifest with SHA-256 per file", "data/raw/advisory_manifest.csv"),
    ("S1.4", "AOIs resolved to EPSG:32644 and area-checked", "data/raw/aoi_resolution.json"),
    ("S1.5", "Satellite scene index + the budget-aware batch plan", "data/raw/batch_plan.json"),
    ("S1.6", "Composites written by resumable (window x tile) batches", "data/raw/composite"),
    ("S1.7", "Indices, delineation and field polygons", "data/curated/field_geometry.geojson"),
    ("S1.8", "The goal's state file is written", "data/state/run_state.json"),
    ("S2.1", "The rainfall parser reproduces advisory XIX cell-for-cell", "data/curated/rainfall_panel.csv"),
    ("S2.2", "Crop-condition prose -> structured records with source spans", "data/curated/label_panel.csv"),
    ("S2.3", "The label audit passes >= 95 %", "data/curated/label_audit.json"),
    ("S2.4", "The feature table", "data/curated/feature_table.csv"),
    ("S2.5", "The per-pest model with grouped CV", "data/curated/model_metrics.json"),
    ("S3.1", "Fusion and the weight sweep", "data/curated/field_ranking.parquet"),
    ("S3.2", "The UAV plan and the blanket comparison", "data/curated/uav_plan.csv"),
    ("S3.3", "The published bundle", "site/data/bundle.js"),
    ("S3.4", "The dashboard", "site/index.html"),
    ("S3.5", "The mechanism series: the advisory's rainfall and the model's verdict", "data/curated/mechanism.json"),
    ("S4.1", "A cotton/rice discriminator (red-edge phenology or SAR)", None),
    ("S4.2", "Field-boundary resolution (0.5-2 m imagery, or a published layer)", None),
    ("S4.3", "The remaining five districts composited", None),
]


def mark(task_id: str, status: str = "done", note: str = "", artefact: str | None = None) -> None:
    """Record a task's status."""
    ensure_dirs()
    state = read_json(RUN_STATE, {"goal": "G1", "tasks": {}, "sessions": []}) or {
        "goal": "G1", "tasks": {}, "sessions": []
    }
    state.setdefault("tasks", {})[task_id] = {
        "status": status,
        "note": note,
        "artefact": artefact,
        "updated_utc": utcnow(),
    }
    state["updated_utc"] = utcnow()
    write_json(RUN_STATE, state)


def session_note(session: str, outcome: str, budget_used_gib: float | None = None) -> None:
    ensure_dirs()
    state = read_json(RUN_STATE, {"goal": "G1", "tasks": {}, "sessions": []}) or {
        "goal": "G1", "tasks": {}, "sessions": []
    }
    state.setdefault("sessions", []).append({
        "session": session,
        "outcome": outcome,
        "budget_used_gib": budget_used_gib,
        "utc": utcnow(),
    })
    write_json(RUN_STATE, state)


def report(budget: Budget | None = None) -> str:
    """The `make goal` screen."""
    budget = budget or Budget(path=STATE / "budget.json")
    state = read_json(RUN_STATE, {"tasks": {}, "sessions": []}) or {"tasks": {}, "sessions": []}
    b = budget.report()

    lines = []
    lines.append("=" * 78)
    lines.append("GOAL G1 - Cotton Pest EWS pipeline to a publishable dashboard")
    lines.append("=" * 78)
    lines.append("")
    lines.append("BUDGET (hard cap, mechanically enforced)")
    lines.append(f"  total      {b['total_bytes']/1024**3:6.2f} GiB")
    lines.append(f"  used       {b['used_gib']:6.2f} GiB   (fetched {b['fetched_bytes']/1024**3:.2f} + reserved {b['reserved_bytes']/1024**2:.1f} MiB)")
    lines.append(f"  remaining  {b['remaining_gib']:6.2f} GiB")
    for name, v in b["categories"].items():
        limit = f" / {v['limit_gib']} GiB" if v["limit_gib"] else ""
        lines.append(f"    {name:12s} {v['gib']:6.3f} GiB{limit}   {v['files']} files")
    lines.append("")
    lines.append("TASKS")
    for tid, desc, artefact in TASKS:
        t = state.get("tasks", {}).get(tid, {})
        status = t.get("status", "todo")
        mark_ = {"done": "[x]", "in_progress": "[~]", "blocked": "[!]", "failed": "[X]"}.get(status, "[ ]")
        exists = " "
        if status != "done" and artefact:
            exists = "*" if Path(artefact).exists() else " "
        lines.append(f"  {mark_} {tid:6s} {desc}")
        if t.get("note"):
            lines.append(f"           -> {t['note']}")
    lines.append("")
    if state.get("sessions"):
        lines.append("SESSIONS")
        for s in state["sessions"]:
            lines.append(f"  {s.get('session')}  {s.get('outcome')}")
    lines.append("=" * 78)
    return "\n".join(lines)


if __name__ == "__main__":
    print(report())
