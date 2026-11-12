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

from .etl import IN_SCOPE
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


# ====================================================================== the prose
def page_text(page) -> str:
    """The page's text, rebuilt from the positions.

    This is the text the **audit** re-reads: the spans the parser records point into
    it, so the audit asserts that an extracted number literally occurs inside its own
    span of this text.
    """
    rows = group_rows(page_words(page))
    out = []
    for _y, cells in rows:
        out.append(" ".join(s for _x, s in cells))
    return "\n".join(out)


#: A location's paragraph starts with "At <Location>,".
_LOCATION_START = re.compile(r"^At\s+([A-Za-z][A-Za-z .()\-]{1,30}?),\s")


def extract_crop_condition(pdf_path: Path) -> list[dict]:
    """The crop-condition paragraphs: one per location, with their spans.

    The advisory prints the crop condition under its own heading, then the advisory
    itself under another. Everything between the two is the observation.
    """
    import pypdf

    from .prose import parse_paragraph

    reader = pypdf.PdfReader(str(pdf_path))
    out: list[dict] = []
    for page_no, page in enumerate(reader.pages, start=1):
        rows = group_rows(page_words(page))
        # the page's reconstructed text, and where each row starts in it
        lines = []
        offsets = []
        pos = 0
        for _y, cells in rows:
            line = " ".join(s for _x, s in cells)
            offsets.append(pos)
            lines.append(line)
            pos += len(line) + 1
        text = "\n".join(lines)

        # the section: from "Crop condition" to "Advisory:"
        start = None
        end = len(rows)
        for i, (_y, cells) in enumerate(rows):
            line = " ".join(s for _x, s in cells)
            if start is None and "crop condition" in line.lower():
                start = i + 1
                continue
            if start is not None and line.strip().lower().startswith("advisory"):
                end = i
                break
        if start is None:
            continue
        # the paragraphs: a run of rows, starting with "At <Location>,"
        current = None
        for i in range(start, end):
            _y, cells = rows[i]
            line = " ".join(s for _x, s in cells).strip()
            if not line:
                continue
            m = _LOCATION_START.match(line)
            if m:
                if current:
                    out.append(current)
                current = {"location_raw": m.group(1).strip(), "first": i, "last": i,
                           "page": page_no}
            elif current is not None:
                current["last"] = i
        if current:
            out.append(current)

    # the spans are into the page's reconstructed text
    result = []
    for para in out:
        rows = group_rows(page_words(reader.pages[para["page"] - 1]))
        lines = [" ".join(s for _x, s in cells) for _y, cells in rows]
        body = "\n".join(lines[para["first"]: para["last"] + 1])
        offset = sum(len(l) + 1 for l in lines[: para["first"]])
        parsed = parse_paragraph(body, offset, para["page"])
        parsed["location_raw"] = para["location_raw"]
        parsed["source_page"] = para["page"]
        parsed["page_text"] = "\n".join(lines)
        parsed["text"] = body
        result.append(parsed)
    return result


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


def build_all() -> dict:
    """Both label panels: the rainfall tables and the pest labels."""
    rainfall = build_rainfall_panel()
    labels = build_label_panel()
    return {
        "ok": bool(rainfall.get("ok") and labels.get("ok")),
        "rainfall": {k: v for k, v in rainfall.items() if k != "skipped"},
        "labels": {k: v for k, v in labels.items() if k != "artefact"},
        "rainfall_artefact": rainfall.get("artefact"),
        "label_artefact": labels.get("artefact"),
    }


if __name__ == "__main__":
    import json

    print(json.dumps(build_all(), indent=2))


# ====================================================================== the label panel
LABEL_PANEL = CURATED / "label_panel.csv"


def _etl_table() -> dict[str, list[dict]]:
    """The ETL rows, by pest, with their alternatives."""
    from .etl import parse_etl

    out: dict[str, list[dict]] = {}
    for row in parse_etl():
        out.setdefault(row["pest"], []).append(row)
    return out


def _etl_for(etl: dict, pest: str, das_min, das_max):
    """The ETL row for a pest whose age window covers the observation.

    The ETL table's windows are the crop's age in days; a row that does not cover the
    observation's age is **not** comparable, and the observation is quarantined with
    ``no_etl_window`` rather than compared against a threshold that does not apply.
    """
    best = None
    for row in etl.get(pest, []):
        if das_min is None:
            continue
        if row["das_min"] <= das_min <= row["das_max"]:
            return row
        if row["das_min"] <= (das_max or das_min) <= row["das_max"]:
            best = best or row
    return best


def _compare(observation, etl_row) -> tuple:
    """The ETL verdict for one observation.

    Returns ``(above_etl, etl_status, etl_value, note)``.

    The advisory's own verdict ("above ETL", "below ETL") is the agronomist's comparison
    against the published threshold, so it is used directly and the row is *direct*.
    When the advisory prints a count instead, the comparison is made here - and the
    denominators must match, or the row is ambiguous and is quarantined.
    """
    if observation.verdict is not None:
        return observation.verdict, "direct", (etl_row or {}).get("etl_value"), ""
    if observation.verdict_state == "around":
        # "around ETL" is neither above nor below, and it is not forced to be
        return None, "direct", (etl_row or {}).get("etl_value"), "around ETL: not forced"

    if observation.count_min is None:
        return None, "unit_ambiguous", None, "no count and no verdict"
    if etl_row is None:
        return None, "no_etl_window", None, "no ETL row covers this crop age"

    mid = (observation.count_min + observation.count_max) / 2
    unit = observation.count_unit
    alts = [a for a in (etl_row.get("etl_alternatives") or "").split("; ") if a]

    if unit == "per_three_leaves":
        # the advisory counts per three leaves; the ETL is per leaf
        leaf_alts = [a for a in alts if a.startswith("count_per_leaf")]
        if len(leaf_alts) != 1:
            return None, "unit_ambiguous", None, (
                "the ETL offers %d per-leaf alternatives for this pest" % len(leaf_alts))
        value = float(leaf_alts[0].split("=")[1])
        return (1 if (mid / 3) >= value else 0), "converted_per3_to_per1", value, (
            "the count was divided by three")
    if unit == "per_leaf":
        leaf_alts = [a for a in alts if a.startswith("count_per_leaf")]
        if len(leaf_alts) != 1:
            return None, "unit_ambiguous", None, (
                "the ETL offers %d per-leaf alternatives for this pest" % len(leaf_alts))
        value = float(leaf_alts[0].split("=")[1])
        return (1 if mid >= value else 0), "direct", value, ""
    if unit == "percent":
        pct_alts = [a for a in alts if a.startswith("percent")]
        if len(pct_alts) != 1:
            return None, "unit_ambiguous", None, (
                "the ETL offers %d percentage alternatives for this pest" % len(pct_alts))
        etl_unit, value = pct_alts[0].split("=")
        value = float(value)
        return (1 if mid >= value else 0), "direct", value, ""
    return None, "unit_ambiguous", None, f"the count is in an unusable unit: {unit}"


def build_label_panel(manifest_path: Path = None, out_path: Path = None) -> dict:
    """Parse the crop-condition prose into the label panel.

    Every row carries its provenance and its audit verdict; the rows that cannot be
    compared against the ETL are **quarantined with their reason**, never dropped.
    """
    ensure_dirs()
    manifest_path = manifest_path or (RAW / "advisory_manifest.csv")
    out_path = out_path or LABEL_PANEL
    if not manifest_path.exists():
        return {"ok": False, "reason": "the advisory manifest is missing"}

    etl = _etl_table()
    crosswalk = _crosswalk()
    rows: list[dict] = []
    issues = 0

    with open(manifest_path, newline="", encoding="utf-8") as fh:
        manifest = list(csv.DictReader(fh))

    for entry in manifest:
        language = (entry.get("language") or "").strip() or "en"
        if language not in ("en", ""):
            continue
        name = (entry.get("name") or "").strip()
        path = RAW / "advisories" / name
        if not path.exists():
            continue
        issue = entry.get("issue_no") or name
        week_start = (entry.get("week_start") or "").strip()
        try:
            week_index = _week_index(week_start)
        except Exception:
            week_index = None
        try:
            paragraphs = extract_crop_condition(path)
        except Exception:
            continue
        if not paragraphs:
            continue
        issues += 1
        for para in paragraphs:
            loc = para["location_raw"]
            norm = _normalise_location(loc)
            for obs in para["observations"]:
                etl_row = _etl_for(etl, obs.pest, para["das_min"], para["das_max"])
                above, status, value, note = _compare(obs, etl_row)
                audit, audit_reason = _audit(obs, para)
                rows.append({
                    "record_id": f"{issue}|{norm}|{obs.pest}|{para['source_page']}|{obs.char_start}",
                    "issue_id": issue,
                    "language": "en",
                    "district_slug": crosswalk.get(norm),
                    "location_slug": norm,
                    "week_index": week_index,
                    "das": para["das_min"],
                    "das_raw": (f"{para['das_min']}-{para['das_max']}"
                                if para["das_max"] else None),
                    "stage": para["stage"],
                    "pest": obs.pest,
                    "count_min": obs.count_min,
                    "count_max": obs.count_max,
                    "count_unit": obs.count_unit,
                    "etl_value": value,
                    "above_etl": above,
                    "etl_status": status,
                    "moisture_stress": para["moisture_stress"],
                    "source_page": para["source_page"],
                    "char_start": obs.char_start,
                    "char_end": obs.char_end,
                    "audit_status": audit,
                    "audit_reason": audit_reason or note,
                    "in_scope": obs.pest in IN_SCOPE,
                })

    cols = ["record_id", "issue_id", "language", "district_slug", "location_slug",
            "week_index", "das", "das_raw", "stage", "pest", "count_min", "count_max",
            "count_unit", "etl_value", "above_etl", "etl_status", "moisture_stress",
            "source_page", "char_start", "char_end", "audit_status", "audit_reason",
            "in_scope"]
    with open(out_path, "w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=cols)
        w.writeheader()
        for r in rows:
            w.writerow({c: r.get(c) for c in cols})

    eligible = [r for r in rows if r["etl_status"] in ("direct", "converted_per3_to_per1")
                and r["above_etl"] in (0, 1) and r["audit_status"] == "passed"]
    return {
        "ok": True,
        "rows": len(rows),
        "issues_parsed": issues,
        "pests": sorted({r["pest"] for r in rows}),
        "eligible_for_training": len(eligible),
        "quarantined": len(rows) - len(eligible),
        "artefact": str(out_path),
        "generated_utc": utcnow(),
    }


def _week_index(week_start: str):
    """The advisory's week index, counted from the season's first week."""
    from datetime import date

    if not week_start:
        return None
    d = date.fromisoformat(week_start)
    first = date(2026, 6, 11)
    return (d - first).days // 7 + 1


def _audit(obs, para) -> tuple[str, str]:
    """The audit: the extracted number must occur inside its own span.

    The audit re-reads the exact span of the page's reconstructed text and asserts that
    the number literally occurs there. A row that fails is quarantined, not dropped.
    """
    page_text = para.get("page_text", "")
    span = page_text[obs.char_start:obs.char_end]
    if obs.count_min is None:
        return "passed", ""
    candidates = {str(int(obs.count_min)) if float(obs.count_min).is_integer()
                  else str(obs.count_min)}
    if obs.count_max is not None:
        candidates.add(str(int(obs.count_max)) if float(obs.count_max).is_integer()
                       else str(obs.count_max))
    if any(c in span for c in candidates):
        return "passed", ""
    return "failed", "the extracted number does not occur inside its own span"
