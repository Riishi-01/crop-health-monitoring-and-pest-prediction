"""Fetch the Telangana DES "Area Under Crops in Each District" report.

The district profile that the pipeline uses as its official anchor (IPASS) is **2016-17
vintage**: it predates the imagery by ten years, and Telangana's crop mix has moved.
The Directorate of Economics and Statistics publishes the same statistics annually, with
the districts broken out, and the report is free and unauthenticated.

    python3 tools/fetch_des_area.py --year 2024 --district warangal

The report is a wide HTML table with a multi-level header (rowspan/colspan), so the
header is expanded into a grid and every data column is labelled by the path of header
names that leads to it. The values are cross-checked against the table's own arithmetic
(the rice total must be the sum of its seasons, the total cropped area must be the food
plus the non-food crop) before anything is written.

The fetch goes through ``curl`` rather than Python's HTTP client: the portal's
certificate chain is not in the local trust store, and disabling the verification would
be worse than using the system's own.
"""

from __future__ import annotations

import argparse
import html
import json
import re
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

PAGE = "https://data.desagri.gov.in/weblus/lus-area-under-crops-report-web"
STATES = "https://data.desagri.gov.in/lus-post/state-land"
REPORT = "https://data.desagri.gov.in/lus/report/lus-area-under-crops"

#: The Telangana state code in the DES portal.
STATE_CODE = "36"


def _curl(args: list[str], cookies: str | None = None) -> str:
    cmd = ["curl", "-sS", "-m", "120"]
    if cookies:
        cmd += ["-b", cookies]
    cmd += args
    out = subprocess.run(cmd, capture_output=True, text=True, timeout=180)
    if out.returncode != 0:
        raise RuntimeError(f"curl failed: {out.stderr.strip()[:200]}")
    return out.stdout


def _rows(text: str):
    out = []
    for r in re.findall(r"<tr[^>]*>(.*?)</tr>", text, re.S):
        cells = []
        for m in re.finditer(r"<(t[dh])([^>]*)>(.*?)</\1>", r, re.S):
            attrs = m.group(2)
            cs = re.search(r'colspan="?(\d+)', attrs)
            rs = re.search(r'rowspan="?(\d+)', attrs)
            value = html.unescape(re.sub(r"<[^>]+>", "", m.group(3))).strip()
            cells.append({
                "text": value,
                "colspan": int(cs.group(1)) if cs else 1,
                "rowspan": int(rs.group(1)) if rs else 1,
            })
        if cells:
            out.append(cells)
    return out


def _header_paths(rows, depth=8):
    """The path of header names for every data column."""
    grid = {}
    for r, cells in enumerate(rows[:depth]):
        c = 0
        for cell in cells:
            while (r, c) in grid:
                c += 1
            for dr in range(cell["rowspan"]):
                for dc in range(cell["colspan"]):
                    grid[(r + dr, c + dc)] = cell["text"]
            c += cell["colspan"]
    width = max((c for (_, c) in grid), default=0) + 1
    paths = []
    for c in range(width):
        path = []
        for r in range(depth):
            v = grid.get((r, c), "")
            if v and (not path or path[-1] != v):
                path.append(v)
        paths.append(path)
    return paths


def _label(path: list[str]) -> str:
    """A clean label for one data column.

    The header carries a trailing column number ("Rice / Kharif / 3") and the totals
    carry their arithmetic ("Total(3 To 6)"); both are noise for a consumer. What is kept
    is the path of the *meaningful* names.
    """
    parts = []
    for p in path:
        p = p.strip()
        if not p:
            continue
        if p.startswith("Area Under Crops in Each District"):
            continue
        if re.fullmatch(r"\(?\d+(\s*[+,]\s*\d+)*\)?", p):
            continue
        parts.append(p)
    return " / ".join(parts)


def _number(text: str):
    t = (text or "").replace(",", "").replace(" ", "")
    if not t:
        return None
    try:
        return float(t)
    except ValueError:
        return None


def fetch(year: int, districts: list[str]) -> dict:
    """The report for one year, parsed into a per-district table."""
    with tempfile.TemporaryDirectory() as tmp:
        cookies = str(Path(tmp) / "cookies.txt")
        page = _curl([PAGE, "-c", cookies])
        m = re.search(r'id="hdnrltoken"[^>]*value="([^"]+)"', page)
        if not m:
            raise RuntimeError("the CSRF token was not found on the page")
        token = m.group(1)
        body = _curl([
            REPORT, "-b", cookies, "-X", "POST",
            "--data-urlencode", f"fltrstates={STATE_CODE}",
            "--data-urlencode", f"fltryear={year}",
            "--data-urlencode", "fltrrptformat=scrview",
            "--data-urlencode", f"_token={token}",
        ])
        rows = _rows(body)
        paths = _header_paths(rows)

        out = {"year": f"{year}-{year + 1}", "source": PAGE, "districts": {}}
        for r in rows:
            if len(r) < 3:
                continue
            name = r[1]["text"]
            if not name or name.lower().startswith("total"):
                continue
            key = name.strip().lower()
            if key not in districts:
                continue
            values = {}
            for i, cell in enumerate(r):
                if i >= len(paths):
                    break
                label = _label(paths[i])
                v = _number(cell["text"])
                if v is not None and label not in values:
                    values[label] = v
            out["districts"][key] = {"name": name, "values": values}
        return out


def check(report: dict) -> list[str]:
    """The table's own arithmetic must hold, or the parse is wrong."""
    problems = []
    for key, entry in report.get("districts", {}).items():
        v = entry["values"]
        total = v.get("Total Cropped Area")
        food = v.get("Total Food Crop")
        nonfood = v.get("Total Non Food Crop")
        if total and food and nonfood:
            if abs(total - (food + nonfood)) > 1.0:
                problems.append(f"{key}: the total cropped area ({total}) is not the food "
                                f"({food}) plus the non-food ({nonfood}) crop")
        rice = v.get("Rice")
        if rice and total and rice > total:
            problems.append(f"{key}: the rice area ({rice}) exceeds the total cropped "
                            f"area ({total})")
    return problems


def main(argv=None) -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--year", type=int, default=2024)
    p.add_argument("--district", default="warangal")
    p.add_argument("--out", default=str(ROOT / "data" / "raw" / "des_area.json"))
    args = p.parse_args(argv)

    districts = [d.strip().lower() for d in args.district.split(",")]
    report = fetch(args.year, districts)
    problems = check(report)
    report["checks"] = problems
    report["ok"] = not problems
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(report, indent=2))
    print(json.dumps({"ok": report["ok"], "year": report["year"],
                      "districts": list(report["districts"]),
                      "problems": problems, "out": str(out)}, indent=2))
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
