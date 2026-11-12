"""Parse the DES 'Area Under Crops in Each District' report into a table.

The report is a wide HTML table with a multi-level header (rowspan/colspan), so the
header is expanded into a grid and every data column is labelled by the path of header
names that leads to it.
"""
from __future__ import annotations

import html
import re
import sys
from pathlib import Path


def _rows(html_text: str):
    out = []
    for r in re.findall(r"<tr[^>]*>(.*?)</tr>", html_text, re.S):
        cells = []
        for m in re.finditer(r"<(t[dh])([^>]*)>(.*?)</\1>", r, re.S):
            attrs = m.group(2)
            cs = re.search(r'colspan="?(\d+)', attrs)
            rs = re.search(r'rowspan="?(\d+)', attrs)
            text = html.unescape(re.sub(r"<[^>]+>", "", m.group(3))).strip()
            cells.append({
                "text": text,
                "colspan": int(cs.group(1)) if cs else 1,
                "rowspan": int(rs.group(1)) if rs else 1,
            })
        if cells:
            out.append(cells)
    return out


def header_paths(rows):
    """The path of header names for every data column."""
    grid = {}
    for r, cells in enumerate(rows[:8]):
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
        for r in range(8):
            v = grid.get((r, c), "")
            if v and (not path or path[-1] != v):
                path.append(v)
        paths.append(path)
    return paths


def main(argv=None) -> int:
    argv = argv or sys.argv[1:]
    path = Path(argv[0])
    text = path.read_text(errors="replace")
    rows = _rows(text)
    paths = header_paths(rows)
    wanted = [i for i, p in enumerate(paths)
              if any(k in " ".join(p).lower() for k in ("rice", "maize", "cotton", "total cropped"))]
    print(f"  the file: {path.name}")
    for i in wanted:
        print(f"   column {i}: {' / '.join(paths[i])}")
    for r in rows[8:]:
        if not r:
            continue
        name = r[1]["text"] if len(r) > 1 else ""
        if "warangal" not in name.lower():
            continue
        print(f"  --- {name} ---")
        for i in wanted:
            if i < len(r):
                v = r[i]["text"]
                print(f"    {' / '.join(paths[i]):60s} {v}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
