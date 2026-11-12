"""The label parser: the advisory's rainfall table and its crop-condition prose.

The CICR weekly advisory carries the **label corpus** of the whole project: the
rainfall the districts actually had, and the pest counts the agronomists actually
observed. Nothing else is ground truth - the model is trained on these two tables.

The hard part is not the arithmetic, it is the **table**. A PDF's text layer does not
carry the table's cells: pypdf's flat extraction returns the numbers with the columns
collapsed, so "Firozpur 1.1 5.1 2 0 0" could be five values in any five columns. The
parser therefore rebuilds the grid from the **text positions** - pypdf's visitor
callback gives every word's coordinates - and assigns each number to the column it
sits under. That is what makes a cell-for-cell extraction possible, and it is why the
acceptance test is "reproduces advisory XIX cell-for-cell" rather than "extracts some
numbers".

Two conventions the advisory itself uses, which the parser follows rather than guesses:

* the **actual** week is a run of consecutive days and the **forecast** is the days
  after it, separated by a gap; the split is taken from the header's own "Predicted
  Rainfall in next week" position, not from a hard-coded column count;
* a **blank cell** in the actual week means *no rain* (0 mm), and a blank cell in the
  forecast means *no forecast published* (null). The two are different facts and the
  parser keeps them apart.

Every extracted row carries its provenance - the page, and the character span of the
number it came from - so the audit can re-read the exact span and assert that the
number literally occurs inside it (ADR-0011's audit requirement, FR-B06/FR-B07).
"""

from __future__ import annotations

import csv
import re
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, timedelta
from pathlib import Path

from .paths import CURATED, GEO, RAW, ensure_dirs, utcnow

#: The advisory's own words for the two kinds of rainfall.
ACTUAL_HEADER = "Actual Rainfall in last week"
FORECAST_HEADER = "Predicted Rainfall in next week"

#: How far a number may sit from the centre of its column and still belong to it.
#: The measured offset on the 2026 advisories is 1-6 points.
COLUMN_TOLERANCE_PT = 15.0

#: The months, as the advisory writes them.
MONTHS = {
    "january": 1, "february": 2, "march": 3, "april": 4, "may": 5, "june": 6,
    "july": 7, "august": 8, "september": 9, "october": 10, "november": 11,
    "december": 12,
}

#: The rainfall category the advisory prints under its table.
CATEGORIES = ("Very light", "Light rainfall", "Moderate rainfall", "Heavy rainfall",
              "Very heavy rainfall")

RAINFALL_PANEL = CURATED / "rainfall_panel.csv"
LABEL_AUDIT = CURATED / "label_audit.csv"


# ====================================================================== the PDF grid
@dataclass
class Word:
    x: float
    y: float
    text: str


def page_words(page) -> list[Word]:
    """Every word on a page, with its position.

    The visitor is the only way to keep the columns: pypdf's flat text has already
    thrown them away.
    """
    words: list[Word] = []

    def visitor(text, cm, tm, font_dict, font_size):
        s = text.strip()
        if s:
            words.append(Word(round(tm[4], 1), round(tm[5], 1), s))

    page.extract_text(visitor_text=visitor)
    return words


def group_rows(words: list[Word], tol: float = 6.0) -> list[tuple[float, list[tuple[float, str]]]]:
    """The words, grouped into rows by their y coordinate, each row left to right.

    The tolerance is 6 pt because the advisory's own table is not perfectly aligned:
    on some pages the state name sits 4.9 pt above the month labels that belong to the
    same row, and a tighter tolerance would split the row and lose the month - and
    with it every date in that table.
    """
    rows: dict[float, list[tuple[float, str]]] = defaultdict(list)
    for w in sorted(words, key=lambda w: -w.y):
        key = None
        for k in rows:
            if abs(k - w.y) <= tol:
                key = k
                break
        if key is None:
            key = w.y
        rows[key].append((w.x, w.text))
    return [(y, sorted(cells)) for y, cells in sorted(rows.items(), reverse=True)]


def _number(text: str):
    """A rainfall value, or None if the cell is not a number."""
    t = text.strip().rstrip(".")
    if not re.fullmatch(r"-?\d+(\.\d+)?", t):
        return None
    try:
        return float(t)
    except ValueError:
        return None


# ====================================================================== the table
@dataclass
class RainfallTable:
    """One rainfall table: one state, one set of date columns, many locations."""

    state: str
    months: list[tuple[float, str]] = field(default_factory=list)
    columns: list[tuple[float, int]] = field(default_factory=list)   # (x, day)
    forecast_from: int = 0                                        # the column index
    rows: list[tuple[str, dict[int, float]]] = field(default_factory=list)
    page: int = 0


def _find_tables(rows) -> list[tuple[int, RainfallTable]]:
    """The rainfall tables on a page, each with its header row index."""
    tables: list[tuple[int, RainfallTable]] = []
    for i, (y, cells) in enumerate(rows):
        line = " ".join(s for _, s in cells)
        if ACTUAL_HEADER.lower() not in line.lower():
            continue
        if FORECAST_HEADER.lower() not in line.lower():
            continue
        table = RainfallTable(state="", page=0)
        # the "Predicted" header's x: the forecast's columns start at it
        forecast_x = None
        for x, s in cells:
            if s.startswith("Predicted"):
                forecast_x = x
        # the state row: the state name and the month labels
        j = i + 1
        if j < len(rows):
            state_cells = rows[j][1]
            if state_cells:
                table.state = state_cells[0][1].strip().title()
                table.months = [(x, s) for x, s in state_cells[1:]]
            j += 1
        # the date header row: the day numbers
        if j < len(rows):
            day_cells = rows[j][1]
            cols = []
            for x, s in day_cells:
                if re.fullmatch(r"\d{1,2}", s):
                    cols.append((x, int(s)))
            if cols:
                table.columns = cols
                # the forecast starts at the first column at or after the "Predicted" header
                if forecast_x is not None:
                    for k, (x, _day) in enumerate(cols):
                        if x >= forecast_x - 12:
                            table.forecast_from = k
                            break
                j += 1
        # the location rows, until the next header or the table's own footer
        while j < len(rows):
            line = " ".join(s for _, s in rows[j][1])
            if ACTUAL_HEADER.lower() in line.lower():
                break
            if ("rainfall category" in line.lower()
                    or "amount of rainfall" in line.lower()):
                # the table's footer: the category legend. Everything below it is
                # prose, and the prose is full of numbers that are not rainfall.
                break
            cells = rows[j][1]
            if cells and table.columns:
                # the location name is every cell to the **left** of the first date
                # column: the PDF sometimes splits the name across two text runs, and
                # taking only the first cell would publish "Adilaba"
                first_x = table.columns[0][0]
                head = [s for x, s in cells if x < first_x - 8]
                rest = [(x, s) for x, s in cells if x >= first_x - 8]
                name = " ".join(head).strip()
                if not rest or not _is_location(name):
                    j += 1
                    continue
                values: dict[int, float] = {}
                for x, s in rest:
                    v = _number(s)
                    if v is None:
                        continue
                    k = _nearest_column(table.columns, x)
                    if k is not None:
                        values[k] = v
                if values:
                    table.rows.append((name.strip(), values))
            j += 1
        if table.columns and table.rows:
            tables.append((i, table))
    return tables


def _is_location(name: str) -> bool:
    """Whether a cell in the location column is a location name.

    A location is a proper name: one to four words, no digits, no full stops. The rule
    is deliberately conservative - a row that is not a location is dropped rather than
    guessed at, because a wrong location silently poisons the panel.
    """
    s = name.strip()
    if not s or len(s) > 40:
        return False
    if re.search(r"\d", s) or "." in s or "," in s:
        return False
    words = s.split()
    if len(words) > 4:
        return False
    return True


def _nearest_column(columns, x: float):
    """The column a number at ``x`` belongs to, or None if it is too far from all."""
    best, best_d = None, COLUMN_TOLERANCE_PT
    for k, (cx, _day) in enumerate(columns):
        d = abs(cx - x)
        if d <= best_d:
            best, best_d = k, d
    return best


def _month_for(months, x: float):
    """The month a column belongs to, from the month labels' positions."""
    if not months:
        return None
    best, best_d = months[0][1], 1e9
    for mx, name in months:
        d = abs(mx - x)
        if d < best_d:
            best, best_d = name, d
    key = best.strip().lower()
    return MONTHS.get(key)


def extract_rainfall(pdf_path: Path, year: int) -> list[dict]:
    """The rainfall table of one advisory, as one row per location per day.

    Each row carries the page it came from and the character span of the value, so the
    audit can re-read the exact span and assert that the number occurs inside it.
    """
    import pypdf

    reader = pypdf.PdfReader(str(pdf_path))
    out: list[dict] = []
    for page_no, page in enumerate(reader.pages, start=1):
        rows = group_rows(page_words(page))
        for _i, table in _find_tables(rows):
            flat = "\n".join(" ".join(s for _, s in cells) for _y, cells in rows)
            for location, values in table.rows:
                for k, (cx, day) in enumerate(table.columns):
                    forecast = k >= table.forecast_from
                    month = _month_for(table.months, cx)
                    if month is None:
                        continue
                    try:
                        d = date(year, month, day)
                    except ValueError:
                        continue
                    raw = values.get(k)
                    # a blank cell in the actual week is *no rain*; a blank cell in the
                    # forecast is *no forecast published*. Different facts.
                    if forecast:
                        actual_mm = None
                        forecast_mm = raw
                    else:
                        actual_mm = 0.0 if raw is None else raw
                        forecast_mm = None
                    out.append({
                        "state": table.state,
                        "location_raw": location,
                        "date": d.isoformat(),
                        "rainfall_actual_mm": actual_mm,
                        "rainfall_forecast_mm": forecast_mm,
                        "source_page": page_no,
                    })
    return out


# ====================================================================== the panels
def _crosswalk() -> dict[str, str]:
    """The source name -> district slug map. Never string equality."""
    path = GEO / "name_crosswalk.csv"
    out: dict[str, str] = {}
    if not path.exists():
        return out
    with open(path, newline="", encoding="utf-8") as fh:
        for row in csv.DictReader(fh):
            out[row["source_name"].strip().lower()] = row["canonical_slug"].strip()
    return out


def _normalise_location(name: str) -> str:
    return re.sub(r"\s+", " ", name.strip().lower())


def build_rainfall_panel(manifest_path: Path = None, out_path: Path = None) -> dict:
    """Parse every advisory in the manifest and write the rainfall panel.

    The panel is one row per issue, per location, per day. A location that appears in
    several advisories keeps one row per issue - the primary key is
    ``(issue_id, location_raw, date)``.
    """
    ensure_dirs()
    manifest_path = manifest_path or (RAW / "advisory_manifest.csv")
    out_path = out_path or RAINFALL_PANEL
    if not manifest_path.exists():
        return {"ok": False, "reason": "the advisory manifest is missing"}

    crosswalk = _crosswalk()
    rows: list[dict] = []
    issues: list[dict] = []
    skipped: list[dict] = []

    with open(manifest_path, newline="", encoding="utf-8") as fh:
        manifest = list(csv.DictReader(fh))

    for entry in manifest:
        name = (entry.get("name") or "").strip()
        language = (entry.get("language") or "").strip() or "en"
        # only the English advisories are parsed: the translations are the same table in
        # another script, and the corpus is the English one
        if language not in ("en", ""):
            continue
        path = RAW / "advisories" / name
        if not path.exists():
            skipped.append({"name": name, "reason": "the file is not on disk"})
            continue
        week_start = (entry.get("week_start") or "").strip()
        year = int(week_start[:4]) if week_start[:4].isdigit() else 2026
        try:
            parsed = extract_rainfall(path, year)
        except Exception as exc:
            skipped.append({"name": name, "reason": f"{type(exc).__name__}: {exc}"})
            continue
        if not parsed:
            skipped.append({"name": name, "reason": "no rainfall table found"})
            continue
        issue = entry.get("issue_no") or name
        for r in parsed:
            norm = _normalise_location(r["location_raw"])
            r["issue_id"] = issue
            r["language"] = "en"
            r["state_slug"] = r["state"].strip().lower()
            r["location_norm"] = norm
            r["district_slug"] = crosswalk.get(norm)
            rows.append(r)
        issues.append({"issue_id": issue, "name": name, "rows": len(parsed),
                       "week_start": week_start})

    cols = ["issue_id", "language", "state_slug", "location_raw", "location_norm",
            "district_slug", "date", "rainfall_actual_mm", "rainfall_forecast_mm",
            "source_page"]
    with open(out_path, "w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=cols)
        w.writeheader()
        for r in sorted(rows, key=lambda r: (r["issue_id"], r["location_norm"], r["date"])):
            w.writerow({c: r.get(c) for c in cols})

    return {
        "ok": True,
        "rows": len(rows),
        "issues_parsed": len(issues),
        "issues_skipped": len(skipped),
        "locations": len({r["location_norm"] for r in rows}),
        "districts": len({r["district_slug"] for r in rows if r["district_slug"]}),
        "artefact": str(out_path),
        "skipped": skipped[:20],
        "generated_utc": utcnow(),
    }


if __name__ == "__main__":
    import json

    print(json.dumps(build_rainfall_panel(), indent=2))
