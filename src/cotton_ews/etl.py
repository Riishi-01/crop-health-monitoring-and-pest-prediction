"""The ETL table: ICAR-CICR's economic threshold levels.

The threshold is what makes "above ETL" a *label* rather than an opinion, and the table
is where the **unit trap** lives. The same pest is counted in three incompatible ways:

| the ETL's unit type | the example | the denominator |
|---|---|---|
| count per leaf | jassid: 1-2 nymphs/leaf | per leaf |
| percent of plants infested | aphids: 15-20 % of the plants | per plant |
| percent of attacked structures | pink bollworm: 10 % or more of the attacked bolls | per attacked structure |

and the **advisory** counts every sucking pest *per three leaves* ("07-23/3leaves"). So a
jassid count and a pink bollworm percentage are not comparable, and a comparison across
them is meaningless.

This module parses the table and classifies each row's unit type, so that the label
builder can convert the advisory's counts to the ETL's denominator - or, when it cannot,
mark the row ``unit_ambiguous`` and **quarantine it rather than compare it**.

Source: ICAR-CICR, *Cotton IPM and Its Current Status*, Table 3
(https://cicr.org.in/wp-content/uploads/2026/04/TC_BL_11.pdf), the reference the SRS
names as [R9].
"""

from __future__ import annotations

import re
from pathlib import Path

from .paths import RAW, ensure_dirs, utcnow

ETL_PDF = RAW / "etl" / "TC_BL_11.pdf"
ETL_PANEL = RAW / "etl" / "etl_table.csv"

#: The URL the SRS names as the reference [R9].
ETL_URL = "https://cicr.org.in/wp-content/uploads/2026/04/TC_BL_11.pdf"

#: The five pests the model is scoped to, and the three that are recorded but out of
#: scope (FR-B08: the scope choice must be visible as a choice).
IN_SCOPE = ("jassid", "whitefly", "thrips", "pink_bollworm", "american_bollworm")
OUT_OF_SCOPE = ("aphid", "spotted_bollworm", "stem_weevil")

#: The pest names as the advisory writes them, and as the table writes them.
PEST_ALIASES = {
    "jassid": "jassid", "jassids": "jassid", "leafhopper": "jassid",
    "whitefly": "whitefly", "whiteflies": "whitefly",
    "thrips": "thrips",
    "pink bollworm": "pink_bollworm", "pink bollworm": "pink_bollworm",
    "pbw": "pink_bollworm",
    "american bollworm": "american_bollworm", "helicoverpa": "american_bollworm",
    "aphid": "aphid", "aphids": "aphid",
    "spotted & spiny bollworm": "spotted_bollworm",
    "spotted bollworm": "spotted_bollworm", "spiny bollworm": "spotted_bollworm",
    "stem weevil": "stem_weevil", "weevil": "stem_weevil",
}


def normalise_pest(name: str) -> str | None:
    """The pest's canonical name, or None if it is not one of the eight."""
    key = re.sub(r"\s+", " ", name.strip().lower())
    return PEST_ALIASES.get(key)


def _row_cells(text: str) -> tuple[str, str, str]:
    """Split one table row into (pest, the age window, the ETL).

    The table's rows are sometimes a single text run ("Jassids 1-50 1-2 nymphs/leaf")
    and sometimes three positioned cells. Either way the age window is the token that
    looks like a day range, and the ETL is what follows it.
    """
    m = re.search(r"(\d+\s*-\s*\d+)", text)
    if not m:
        return "", "", ""
    pest = text[: m.start()].strip()
    age = re.sub(r"\s+", "", m.group(1))
    etl = text[m.end():].strip()
    return pest, age, etl


#: The unit types, and what they are counted against.
UNIT_TYPES = {
    "count_per_leaf": "a count per leaf",
    "count_per_plant": "a count per plant",
    "percent_plants": "a percentage of the plants",
    "percent_structures": "a percentage of the attacked structures",
}


def _alternatives(etl_text: str) -> list[dict]:
    """Every comparable alternative in one ETL cell.

    A cell can hold more than one threshold ("10 thrips/leaf **or** 15-20 % infested
    plant"), and they are **different quantities** - the second is not a restatement of
    the first. The label builder matches the *observation's* unit against these, and
    marks the row ambiguous when it cannot pick exactly one.
    """
    t = etl_text.lower()
    out: list[dict] = []

    # a percentage: the range or the single value
    m = re.search(r"(\d+)\s*(?:-|to)\s*(\d+)\s*%", t)
    if m:
        value = (float(m.group(1)) + float(m.group(2))) / 2
    else:
        m = re.search(r"(\d+)\s*%", t)
        value = float(m.group(1)) if m else None
    if value is not None:
        if "infested plants" in t or "plants with galls" in t:
            out.append({"unit_type": "percent_plants", "value": value})
        elif "attacked" in t or "damaged fruiting" in t or "structures" in t \
                or "shoots" in t or "bolls" in t:
            out.append({"unit_type": "percent_structures", "value": value})
        else:
            out.append({"unit_type": "percent_plants", "value": value})

    # a count per leaf - a cell may hold **two** counts ("8-10 adults or 20
    # nymphs/leaf"), and they are different quantities, not a range
    if "per leaf" in t or "/ leaf" in t or "/leaf" in t:
        rest = t
        m = re.search(r"(\d+)\s*-\s*(\d+)\s*(?:nymphs|adults)", t)
        if m:
            out.append({"unit_type": "count_per_leaf",
                        "value": (float(m.group(1)) + float(m.group(2))) / 2})
            # the range is consumed: its ends must not be read as separate counts
            rest = t[:m.start()] + " " + t[m.end():]
        for m in re.finditer(r"(\d+)\s*(?:thrips|adults|nymphs)", rest):
            out.append({"unit_type": "count_per_leaf", "value": float(m.group(1))})
    # a count per plant
    if "per plant" in t or "/ plant" in t or "/plant" in t:
        m = re.search(r"(\d+)\s*(?:egg|larva)", t)
        if m:
            out.append({"unit_type": "count_per_plant", "value": float(m.group(1))})
    return out


def _mid(text: str) -> float | None:
    """The mid-point of the first percentage range in the text."""
    m = re.search(r"(\d+)\s*(?:-|to)\s*(\d+)\s*%", text)
    if m:
        return (float(m.group(1)) + float(m.group(2))) / 2
    m = re.search(r"(\d+)\s*%", text)
    if m:
        return float(m.group(1))
    return None


def parse_etl(pdf_path: Path = None) -> list[dict]:
    """The ETL table, one row per pest."""
    import pypdf

    from .labels import group_rows, page_words

    pdf_path = Path(pdf_path or ETL_PDF)
    if not pdf_path.exists():
        return []
    reader = pypdf.PdfReader(str(pdf_path))
    rows: list[dict] = []
    for page_no, page in enumerate(reader.pages, start=1):
        grid = group_rows(page_words(page))
        for i, (y, cells) in enumerate(grid):
            text = " ".join(s for _x, s in cells)
            if "Insect pest" not in text or "Age of the crop" not in text:
                continue
            # the rows of the table, until the note below it
            for y2, cells2 in grid[i + 1:]:
                line = " ".join(s for _x, s in cells2)
                if line.startswith("No action threshold"):
                    break
                pest, age, etl = _row_cells(line)
                if not pest or not age:
                    # a **continuation** of the row above: the cell's text wraps onto a
                    # second line, and the threshold is only complete with it
                    if rows and line and not line.startswith("No action"):
                        rows[-1]["etl_text"] = (rows[-1]["etl_text"] + " " + line).strip()
                    continue
                name = normalise_pest(pest)
                if name is None:
                    continue
                das_min, das_max = (int(x) for x in age.split("-"))
                rows.append({
                    "pest": name,
                    "pest_raw": pest.strip(),
                    "das_min": das_min,
                    "das_max": das_max,
                    "etl_text": etl.strip(),
                    "etl_unit_type": "",
                    "etl_value": "",
                    "etl_alternatives": "",
                    "in_scope": name in IN_SCOPE,
                    "source_page": page_no,
                    "source_url": ETL_URL,
                })
    # the alternatives are computed from the **final** text, after the wrapped
    # continuation lines have been appended
    for r in rows:
        alts = _alternatives(r["etl_text"])
        r["etl_unit_type"] = alts[0]["unit_type"] if alts else "ambiguous"
        r["etl_value"] = alts[0]["value"] if alts else None
        r["etl_alternatives"] = "; ".join(f"{a['unit_type']}={a['value']}" for a in alts)
    # one row per pest: the first occurrence wins (the table is printed once)
    out: dict[str, dict] = {}
    for r in rows:
        out.setdefault(r["pest"], r)
    return list(out.values())


def build_etl_table(pdf_path: Path = None, out_path: Path = None) -> dict:
    """Parse the ETL table and write it."""
    import csv

    ensure_dirs()
    out_path = Path(out_path or ETL_PANEL)
    rows = parse_etl(pdf_path)
    if not rows:
        return {"ok": False, "reason": "the ETL table could not be parsed"}
    cols = ["pest", "pest_raw", "das_min", "das_max", "etl_text", "etl_unit_type",
            "etl_value", "etl_alternatives", "in_scope", "source_page", "source_url"]
    with open(out_path, "w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=cols)
        w.writeheader()
        for r in sorted(rows, key=lambda r: r["pest"]):
            w.writerow({c: r.get(c) for c in cols})
    return {
        "ok": True,
        "rows": len(rows),
        "pests": sorted(r["pest"] for r in rows),
        "in_scope": sorted(r["pest"] for r in rows if r["in_scope"]),
        "out_of_scope": sorted(r["pest"] for r in rows if not r["in_scope"]),
        "artefact": str(out_path),
        "source": ETL_URL,
        "generated_utc": utcnow(),
    }


if __name__ == "__main__":
    import json

    print(json.dumps(build_etl_table(), indent=2))
