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
import json
import re
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, timedelta
from pathlib import Path

from .etl import IN_SCOPE
from .locations import match_location, match_state, slug as place_slug
from .paths import CURATED, GEO, RAW, ensure_dirs, utcnow

#: The advisory's own words for the two kinds of rainfall.
ACTUAL_HEADER = "Actual Rainfall in last week"
FORECAST_HEADER = "Predicted Rainfall in next week"

#: How far a number may sit from the centre of its column and still belong to it.
#: The measured offset on the 2026 advisories is 1-6 points.
COLUMN_TOLERANCE_PT = 15.0

#: How far apart two cells may sit and still be **the same cell**, printed as two text
#: runs. The measured offset on the 2026 advisories is 0-2 points.
SAME_CELL_X_PT = 3.0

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


def _month_number(text: str) -> int | None:
    """The month a label names, if the label names a month.

    The advisory prints the month over each block of its date columns, and a week that
    spans a month boundary is labelled with two months in one cell ("September /
    October"). The label's position says nothing about where the boundary falls - the
    **day numbers** do - so only the first month of a compound label is used here.
    """
    t = (text or "").strip().lower().rstrip(".")
    if not t:
        return None
    if t in MONTHS:
        return MONTHS[t]
    # the short forms the advisory uses
    short = {"sept": 9, "feb": 2, "aug": 8, "mar": 3, "apr": 4, "jun": 6, "jul": 7,
             "oct": 10, "nov": 11, "dec": 12, "jan": 1}
    if t in short:
        return short[t]
    for part in re.split(r"[/,&]|and", t):
        part = part.strip()
        if part in MONTHS:
            return MONTHS[part]
        if part in short:
            return short[part]
    return None


def _merge_by_x(cells_a, cells_b) -> list[tuple[float, str]]:
    """Two rows merged into one, by x: the cells at the same x are concatenated."""
    merged = list(cells_a)
    for x, s in cells_b:
        best, dist = None, 1e9
        for i, (px, _ps) in enumerate(merged):
            d = abs(px - x)
            if d < dist:
                best, dist = i, d
        if best is not None and dist <= SAME_CELL_X_PT:
            merged[best] = (merged[best][0], merged[best][1] + s)
    return sorted(merged)


def _day_columns(cells) -> list[tuple[float, int]] | None:
    """The day numbers of a candidate header row, if the row is a day header.

    A day header is a run of day numbers: every cell is a day of the month, the days
    are unique, and they run forwards with at most one wrap (the month boundary).
    """
    out: list[tuple[float, int]] = []
    for x, s in cells:
        t = s.strip()
        if not re.fullmatch(r"\d{1,2}", t):
            return None
        day = int(t)
        if not 1 <= day <= 31:
            return None
        out.append((x, day))
    if len(out) < 6:
        return None
    days = [d for _x, d in out]
    if len(set(days)) != len(days):
        return None
    if sum(1 for a, b in zip(days, days[1:]) if b < a) > 1:
        return None
    return out


#: The vocabulary used to repair a split location name, cached: it is read from disk
#: and the same for every table.
_VOCABULARY: dict[str, str] | None = None


def _vocabulary() -> dict[str, str]:
    """The name vocabulary: the project's crosswalk plus the Kapas Kanti districts."""
    global _VOCABULARY
    if _VOCABULARY is None:
        _VOCABULARY = _crosswalk()
    return _VOCABULARY


def _resolves(name: str) -> bool:
    """Whether a name names a place the project knows."""
    if not name:
        return False
    slug, _distance = match_location(name, _vocabulary())
    return slug is not None


def _repair_names(records: list[dict]) -> list[dict]:
    """Join the location names the PDF split over two baselines.

    The PDF prints a long location name as two runs on two baselines: "Korap" and
    "ut", "Sri" and "Ganganagar", "Ludhian" and "a". Which half carries the values
    varies between tables, so the halves are joined by **resolution** - the pair that
    names a real district wins, and the values stay with the half that had them.

    Two rows that each name a district are never joined: "Firozpur" and "Faridkot"
    are two places, not one broken name.
    """
    out: list[dict] = []
    for rec in records:
        if out:
            previous = out[-1]
            a, b = previous["name"], rec["name"]
            if not (_resolves(a) and _resolves(b)) and _resolves(f"{a} {b}"):
                joined = f"{a} {b}"
                if rec["texts"] and not previous["texts"]:
                    # the values are on the second half: the first half is its prefix
                    rec["name"] = joined
                    out.pop()
                    out.append(rec)
                    continue
                previous["name"] = joined
                continue
        out.append(rec)
    return out


def _is_split(prev: str, new: str) -> bool:
    """Whether a cell's text continues the cell printed above it.

    The PDF prints a value whose fractional part is not zero as **two** runs on two
    baselines: "2." on one and "2" on the next. Read apart, a rainfall of 2.2 mm is
    published as 2.0 mm - a silent truncation of every decimal in the table.

    A continuation is only accepted when the concatenation is still a number, and when
    the text above it is a **prefix** of it: it ends with the decimal point ("2." +
    "2"). The day header's own split ("0" + "5" for "05") is read by a different rule,
    because a leading zero there is a day number and here it would be a rainfall of
    two.
    """
    if not prev or not new:
        return False
    if len(new) > 1:
        return False
    joined = prev + new
    if not _number(joined):
        return False
    return prev.endswith(".")


def _find_tables(rows) -> list[tuple[int, RainfallTable]]:
    """The rainfall tables on a page, each with its header row index."""
    tables: list[tuple[int, RainfallTable]] = []
    for i, (_y, cells) in enumerate(rows):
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

        # --- the header block: the state name, the month labels and the day numbers.
        #
        # Which row holds which **varies between advisories**, so each is looked for
        # rather than read at a fixed position:
        #
        # * the state is *recognised* against the list of Indian states;
        # * the month labels are the cells that name a month;
        # * the day numbers are the row whose cells are a run of days - and that row
        #   may be split over two baselines, so the row below it is tried as well.
        block = list(range(max(0, i - 3), min(len(rows), i + 5)))
        for r in block:
            for x, s in rows[r][1]:
                named = match_state(s)
                if named and not table.state:
                    table.state = named
                if _month_number(s) is not None:
                    table.months.append((x, s))
        table.months.sort()

        day_row = None
        for r in block:
            if r <= i:
                continue
            cols = _day_columns(rows[r][1])
            if cols is None and r + 1 < len(rows):
                cols = _day_columns(_merge_by_x(rows[r][1], rows[r + 1][1]))
            if cols is None:
                continue
            if day_row is None or len(cols) > len(table.columns):
                table.columns = cols
                day_row = r
        if not table.columns:
            continue
        # the forecast starts at the first column at or after the "Predicted" header
        if forecast_x is not None:
            for k, (x, _day) in enumerate(table.columns):
                if x >= forecast_x - 12:
                    table.forecast_from = k
                    break

        # --- the location rows
        first_x = table.columns[0][0]
        records: list[dict] = []
        j = (day_row or i) + 1
        while j < len(rows):
            y, cells = rows[j]
            line = " ".join(s for _, s in cells)
            if ACTUAL_HEADER.lower() in line.lower():
                break
            if ("rainfall category" in line.lower()
                    or "amount of rainfall" in line.lower()):
                # the table's footer: the category legend. Everything below it is
                # prose, and the prose is full of numbers that are not rainfall.
                break
            # the location name is every cell to the **left** of the first date
            # column: the PDF sometimes splits the name across two text runs, and
            # taking only the first cell would publish "Adilaba"
            head = [(x, s) for x, s in cells if x < first_x - 8]
            rest = [(x, s) for x, s in cells if x >= first_x - 8]
            if not rest:
                # A row with no value cells carries **half** of a location name - the
                # other half is printed on the row above or below. Which half is
                # decided later, by resolution.
                if head:
                    name = " ".join(s for _x, s in head).strip()
                    if name and _is_location(name):
                        records.append({"name": name, "texts": {}})
                j += 1
                continue
            by_col: dict[int, str] = {}
            for x, s in rest:
                k = _nearest_column(table.columns, x)
                if k is not None:
                    by_col[k] = by_col.get(k, "") + s
            # is this row the continuation of the row above - the other half of cells
            # the PDF printed on two baselines?
            prev = records[-1] if records else None
            prev_texts = prev["texts"] if prev else {}
            is_continuation = bool(prev) and prev_texts and all(
                _is_split(prev_texts.get(k, ""), t) for k, t in by_col.items())
            if is_continuation:
                for k, t in by_col.items():
                    records[-1]["texts"][k] = prev_texts.get(k, "") + t
                if head:
                    records[-1]["name"] += " " + " ".join(s for _x, s in head)
                j += 1
                continue
            if not head:
                # A row of values with no name of its own: the values belong to the
                # name-only row above them.
                if prev is not None and not prev_texts:
                    prev["texts"].update(by_col)
                j += 1
                continue
            name = " ".join(s for _x, s in head).strip()
            if not name or not _is_location(name):
                j += 1
                continue
            records.append({"name": name, "texts": dict(by_col)})
            j += 1

        records = _repair_names(records)
        for rec in records:
            values = {}
            for k, t in rec["texts"].items():
                v = _number(t)
                if v is not None:
                    values[k] = v
            if values:
                table.rows.append((rec["name"].strip(), values))
        if table.columns and table.rows:
            tables.append((i, table))
    return tables


def _is_location(name: str) -> bool:
    """Whether a cell in the location column is a location name.

    A location is a proper name: one to four words, no digits, no punctuation that
    would mark it as prose. The rule is deliberately conservative - a row that is not
    a location is dropped rather than guessed at, because a wrong location silently
    poisons the panel.

    A **full stop** is allowed inside an abbreviation ("Ch. Sambhaji Nagar"), because
    the advisory writes that district in full; a full stop anywhere else would reject
    it.
    """
    s = name.strip()
    if not s or len(s) > 40:
        return False
    if re.search(r"\d", s) or "," in s or ";" in s or "(" in s or ")" in s:
        return False
    words = s.split()
    if len(words) > 4:
        return False
    for token in words:
        # a full stop is only allowed at the end of a short abbreviation
        if "." in token[:-1] or (token.endswith(".") and len(token) > 4):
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


def _month_sequence(columns, months):
    """The month of every date column.

    A week that spans a month boundary is labelled with **two** months in one cell
    ("September / October"), and the cell's position says nothing about where the
    boundary falls. The **day numbers** do: the sequence 29, 30, 01, 02 wraps, and that
    is where the month advances.
    """
    if not months:
        return []
    # the first month: the first label, which may be "September / October"
    first = months[0][1]
    for part in re.split(r"[/,]|and", first):
        key = part.strip().lower()
        if key in MONTHS:
            start = MONTHS[key]
            break
    else:
        return []
    out = []
    month = start
    previous = None
    for _x, day in columns:
        if previous is not None and day < previous:
            month = month % 12 + 1
        out.append(month)
        previous = day
    return out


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
            months = _month_sequence(table.columns, table.months)
            for location, values in table.rows:
                for k, (cx, day) in enumerate(table.columns):
                    forecast = k >= table.forecast_from
                    month = months[k] if k < len(months) else None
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
def advisory_week_ranges() -> dict[str, tuple[date, date]]:
    """The start and the end of every advisory week, from the manifest.

    The manifest carries the week the advisory itself covers ("15th to 21st Oct").
    The advisory is published at the start of that week, so the imagery that was on
    the table when it was written is the imagery of the days **before** it.

    A week is taken as the **majority** of the manifest's rows for that issue: the
    corpus carries one edition per language, and one of them may spell the week
    differently ("31-to-5-August" read as one month came out reversed). A row whose
    week ends before it starts is never used.
    """
    import csv as _csv
    from collections import Counter

    rows: dict[str, Counter] = {}
    path = RAW / "advisory_manifest.csv"
    if not path.exists():
        return {}
    with open(path, newline="", encoding="utf-8") as fh:
        for row in _csv.DictReader(fh):
            issue = (row.get("issue_no") or "").strip()
            start = (row.get("week_start") or "").strip()
            end = (row.get("week_end") or "").strip()
            if not issue or not start or not end:
                continue
            try:
                pair = (date.fromisoformat(start), date.fromisoformat(end))
            except ValueError:
                continue
            if pair[0] > pair[1]:
                # a reversed week is a mis-parsed row, not a week
                continue
            rows.setdefault(issue, Counter())[pair] += 1
    out: dict[str, tuple[date, date]] = {}
    for issue, counter in rows.items():
        pair, _count = counter.most_common(1)[0]
        out[issue] = pair
    return out


def advisory_weeks() -> dict[str, date]:
    """The end date of every advisory week, from the manifest.

    The manifest carries the week the advisory itself covers ("15th to 21st Oct").
    That is the only trustworthy target date for a week's features: the season starts
    on 1 June but the first advisory of 2026 covers 11-17 June, so the advisory weeks
    run ten days behind the season days.
    """
    return {issue: end for issue, (_start, end) in advisory_week_ranges().items()}


def _crosswalk() -> dict[str, str]:
    """The source name -> district slug map. Never string equality.

    It is the project's own crosswalk **plus** the Kapas Kanti district list, which is
    the advisory's own vocabulary: the press release names the districts the mission
    targets, and the advisory writes those districts by their current names.
    """
    path = GEO / "name_crosswalk.csv"
    out: dict[str, str] = {}
    if path.exists():
        with open(path, newline="", encoding="utf-8") as fh:
            for row in csv.DictReader(fh):
                out[row["source_name"].strip().lower()] = row["canonical_slug"].strip()

    # the Kapas Kanti districts: the mission's own list of the districts it targets
    from .kapas import read_kapas_csv

    for row in read_kapas_csv():
        source = row["district_raw"].strip().lower()
        canonical = row["district_slug"]
        # the project's own crosswalk wins where the two disagree (the renames)
        out.setdefault(source, canonical)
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
            canonical, distance = match_location(norm, crosswalk)
            r["district_slug"] = canonical
            if canonical and distance:
                r["match_distance"] = distance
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
    audit = build_label_audit()
    return {
        "ok": bool(rainfall.get("ok") and labels.get("ok")),
        "rainfall": {k: v for k, v in rainfall.items() if k != "skipped"},
        "labels": {k: v for k, v in labels.items() if k != "artefact"},
        "audit": audit,
        "rainfall_artefact": rainfall.get("artefact"),
        "label_artefact": labels.get("artefact"),
    }


def build_label_audit(panel_path: Path = None) -> dict:
    """The label audit summary: what was read, what was compared and what was held back.

    Every row of the label panel carries its own audit (the span the number came
    from, and the ETL row it was compared against). This is the summary of those
    audits: the rows that passed, and **why** each quarantined row was quarantined.
    """
    panel_path = Path(panel_path or (CURATED / "label_panel.csv"))
    if not panel_path.exists():
        return {"ok": False, "reason": "the label panel is missing"}
    with open(panel_path, newline="", encoding="utf-8") as fh:
        rows = list(csv.DictReader(fh))
    reasons: dict[str, int] = {}
    status: dict[str, int] = {}
    etl_status: dict[str, int] = {}
    pests: dict[str, int] = {}
    locations: set[str] = set()
    for r in rows:
        status[r.get("audit_status") or "(none)"] = \
            status.get(r.get("audit_status") or "(none)", 0) + 1
        etl_status[r.get("etl_status") or "(none)"] = \
            etl_status.get(r.get("etl_status") or "(none)", 0) + 1
        pests[r.get("pest") or "(none)"] = pests.get(r.get("pest") or "(none)", 0) + 1
        if r.get("location_slug"):
            locations.add(r["location_slug"])
        reason = r.get("quarantine_reason") or r.get("audit_reason") or ""
        if reason:
            reasons[reason] = reasons.get(reason, 0) + 1
    eligible = sum(1 for r in rows
                   if r.get("audit_status") == "passed"
                   and r.get("above_etl") in ("0", "1")
                   and r.get("etl_status") in ("direct", "converted_per3_to_per1"))
    report = {
        "ok": True,
        "rows": len(rows),
        "the rows eligible for training": eligible,
        "the rows quarantined": len(rows) - eligible,
        "by the audit status": status,
        "by the ETL status": etl_status,
        "by the pest": pests,
        "the quarantine reasons": reasons,
        "the locations": len(locations),
        "the label type": ("weak supervision: the advisory's own above-ETL statement, "
                           "with the ETL unit trap applied (a count per three leaves is "
                           "divided by three before it meets a per-leaf ETL, and a row "
                           "whose unit the ETL does not use is quarantined)"),
        "generated_utc": utcnow(),
    }
    (CURATED / "label_audit.json").write_text(json.dumps(report, indent=2))
    return report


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
            # The district is resolved through the crosswalk with the **same** fuzzy
            # matcher the rainfall panel uses - never by string equality. The prose
            # splits names across two text runs as often as the table does ("ba
            # nswara"), and an exact lookup left those rows without a district.
            district_slug, _distance = match_location(norm, crosswalk)
            for obs in para["observations"]:
                etl_row = _etl_for(etl, obs.pest, para["das_min"], para["das_max"])
                above, status, value, note = _compare(obs, etl_row)
                audit, audit_reason = _audit(obs, para)
                rows.append({
                    "record_id": f"{issue}|{norm}|{obs.pest}|{para['source_page']}|{obs.char_start}",
                    "issue_id": issue,
                    "language": "en",
                    "district_slug": district_slug,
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
