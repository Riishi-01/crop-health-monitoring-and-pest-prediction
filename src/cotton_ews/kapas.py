"""The Kapas Kanti district list: PIB PRID 2200815.

The Ministry of Textiles' "Mission for Cotton Productivity" (Kapas Kanti) named the
districts it targets, in four classes, from the press release of 9 December 2025:

    (i)   Large area - Low productivity      (37 districts)
    (ii)  Less area - low productivity      (40 districts)
    (i)   Large Area - High Productivity    (25 districts; benchmark 586 kg lint/ha)
    (ii)  Less Area - High Productivity      (41 districts; benchmark 576 kg lint/ha)

The list is what makes an advisory location **in scope**: the SRS's eighteen advisory
locations are the CICR districts that are also Kapas Kanti targets. It is also the
crosswalk's vocabulary - the advisory writes the districts by their current names, and
the class decides which of them the model is about.

Source: https://pib.gov.in/PressReleasePage.aspx?PRID=2200815
"""

from __future__ import annotations

import html
import re
from pathlib import Path

from .paths import RAW, ensure_dirs, utcnow

PIB_URL = "https://pib.gov.in/PressReleasePage.aspx?PRID=2200815"
PIB_HTML = RAW / "kapas" / "pib_2200815.html"
KAPAS_CSV = RAW / "kapas" / "kapas_kanti.csv"

#: The four classes, in the order the press release prints them.
CLASSES = (
    ("large area", "low productivity"),
    ("less area", "low productivity"),
    ("large area", "high productivity"),
    ("less area", "high productivity"),
)

#: The benchmark yield that goes with the high-productivity classes.
BENCHMARK_KG_HA = {"high productivity": 586.0, "low productivity": None}

#: The Indian states and union territories, for the table's state column.
STATES = (
    "Andhra Pradesh", "Arunachal Pradesh", "Assam", "Bihar", "Chhattisgarh", "Delhi",
    "Goa", "Gujarat", "Haryana", "Himachal Pradesh", "Jammu and Kashmir", "Jharkhand",
    "Karnataka", "Kerala", "Madhya Pradesh", "Maharashtra", "Manipur", "Meghalaya",
    "Mizoram", "Nagaland", "Odisha", "Punjab", "Rajasthan", "Sikkim", "Tamil Nadu",
    "Telangana", "Tripura", "Uttar Pradesh", "Uttarakhand", "West Bengal",
)


def _clean(text: str) -> str:
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", text))).strip()


def parse_kapas(html_path: Path = None) -> list[dict]:
    """The Kapas Kanti districts with their class and their state.

    The press release prints the annex as a two-column table (State | District) inside
    each class, so the table is read from the HTML rather than from the flattened text:
    the flattened text runs the state names into the district lists ("Maharashtra Akola,
    Amravati, ... Yavatmal Telangana Jangoan, ...") and the boundary between them is a
    guess.
    """
    html_path = Path(html_path or PIB_HTML)
    if not html_path.exists():
        return []
    raw = html_path.read_text(errors="replace")

    out: list[dict] = []
    # The class headings and the tables, **in document order**: each table belongs to
    # the last heading before it. The press release names the classes in the summary and
    # prints them again as the annex's headings, so chunking by heading position would
    # put a table in the wrong class.
    events = []
    for m in re.finditer(r"\((i{1,3})\)\s*([^:]{10,120}):", raw):
        label = _clean(m.group(2)).lower()
        for area, productivity in CLASSES:
            if area in label and productivity in label:
                events.append((m.start(), "class", (area, productivity)))
                break
    for m in re.finditer(r"<tr[^>]*>(.*?)</tr>", raw, re.S):
        events.append((m.start(), "row", m.group(1)))
    if not any(e[1] == "class" for e in events):
        return []

    current = None
    for pos, kind, payload in events:
        if kind == "class":
            current = payload
            continue
        if current is None:
            continue
        area, productivity = current
        cells = [_clean(c) for c in
                 re.findall(r"<t[dh][^>]*>(.*?)</t[dh]>", payload, re.S)]
        cells = [c for c in cells if c]
        if len(cells) < 2:
            continue
        state = next((s for s in STATES if s.lower() == cells[0].strip().lower()), None)
        if state is None:
            continue
        for district in re.split(r",", cells[1]):
            name = district.strip()
            if not name:
                continue
            out.append({
                "district_raw": name,
                "district_slug": _slug(name),
                "state": state,
                "class_area": area,
                "class_productivity": productivity,
                "class_label": f"{area}, {productivity}",
                "benchmark_kg_lint_ha": BENCHMARK_KG_HA.get(productivity),
                "source": PIB_URL,
            })
    # one row per district per class
    unique: dict[tuple[str, str], dict] = {}
    for r in out:
        unique.setdefault((r["district_slug"], r["class_label"]), r)
    return list(unique.values())


def read_kapas_csv(path: Path = None) -> list[dict]:
    """The Kapas Kanti table, as written to disk."""
    import csv

    path = Path(path or KAPAS_CSV)
    if not path.exists():
        return []
    with open(path, newline="", encoding="utf-8") as fh:
        return list(csv.DictReader(fh))


def _slug(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", name.strip().lower()).strip("_")


def build_kapas_table(html_path: Path = None, out_path: Path = None) -> dict:
    """Parse the Kapas Kanti list and write it."""
    import csv

    ensure_dirs()
    rows = parse_kapas(html_path)
    if not rows:
        return {"ok": False, "reason": "the Kapas Kanti list could not be parsed"}
    out_path = Path(out_path or KAPAS_CSV)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    cols = ["district_raw", "district_slug", "state", "class_area", "class_productivity",
            "class_label", "benchmark_kg_lint_ha", "source"]
    with open(out_path, "w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=cols)
        w.writeheader()
        for r in sorted(rows, key=lambda r: (r["state"], r["district_raw"])):
            w.writerow(r)
    states = sorted({r["state"] for r in rows})
    return {
        "ok": True,
        "rows": len(rows),
        "districts": len({r["district_slug"] for r in rows}),
        "states": len(states),
        "telangana": sorted(r["district_slug"] for r in rows if r["state"] == "Telangana"),
        "maharashtra": sorted(r["district_slug"] for r in rows if r["state"] == "Maharashtra"),
        "artefact": str(out_path),
        "source": PIB_URL,
        "generated_utc": utcnow(),
    }


if __name__ == "__main__":
    import json

    print(json.dumps(build_kapas_table(), indent=2))
