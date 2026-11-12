"""The site's contracts, checked in CI.

Five rules, all of them from the project's own design (`plan/docs/architecture/
03-frontend-and-map.md`), each of which has been broken once:

1. **No CDN reference.** The site works with the network disconnected, so nothing may
   point at a remote host - not a font, not a script, not a tile server.
2. **The payload budget.** `geo.js` under 6 MB and `bundle.js` under 3 MB. The published
   payload was 28 MB before it was measured and trimmed.
3. **One coordinate system.** The geometry is published in the working CRS, and the
   payload says so.
4. **The four component states.** Every panel must be able to say *loading*, *empty* and
   *error* - not only to show its happy path.
5. **The element contract.** Every element id the scripts reach for must exist in the
   HTML, and every route the router knows must have a view.

    python3 tools/check_site.py
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SITE = ROOT / "site"

GEO_BUDGET_MB = 6.0
BUNDLE_BUDGET_MB = 3.0

#: The ids the scripts reach for.
REQUIRED_IDS = [
    "f-district", "f-layer", "f-window", "f-search",
    "status", "kpis", "map", "map-desc", "legend", "detail",
    "tablewrap", "table-note", "validation", "provenance", "limits", "footer-meta",
]

#: The routes the router knows about.
ROUTES = ["fields", "validation", "provenance", "limits"]

#: The phrases that mark the loading, empty and error states.
STATE_PHRASES = {
    "loading": ["drawing the field layer"],
    "empty": ["No field is selected", "No field matches this filter",
              "no satellite layer in this build"],
    "error": ["The payload is missing", "make publish"],
}


def fail(problems: list[str], message: str) -> None:
    problems.append(message)


def check_no_cdn(problems: list[str]) -> None:
    """No remote reference of any kind: the site must work offline."""
    for path in sorted(SITE.rglob("*")):
        if path.is_dir() or path.suffix not in (".html", ".css", ".js"):
            continue
        text = path.read_text(errors="replace")
        for m in re.finditer(r"""(?:src|href)\s*=\s*["'](https?://[^"']+)""", text):
            fail(problems, f"{path.relative_to(ROOT)}: a remote reference: {m.group(1)}")
        for m in re.finditer(r"""url\(\s*["']?(https?://[^)"']+)""", text):
            fail(problems, f"{path.relative_to(ROOT)}: a remote reference: {m.group(1)}")
        for m in re.finditer(r"""@import\s+["'](https?://[^"']+)""", text):
            fail(problems, f"{path.relative_to(ROOT)}: a remote import: {m.group(1)}")


def check_payload(problems: list[str]) -> dict:
    """The payload's size budget, and the coordinate system it declares."""
    sizes = {}
    for name, budget in (("geo.js", GEO_BUDGET_MB), ("bundle.js", BUNDLE_BUDGET_MB)):
        path = SITE / "data" / name
        if not path.exists():
            fail(problems, f"site/data/{name}: missing - run `make publish`")
            continue
        mb = path.stat().st_size / 1e6
        sizes[name] = round(mb, 2)
        if mb > budget:
            fail(problems, f"site/data/{name}: {mb:.2f} MB is over the {budget} MB budget")

    geo = SITE / "data" / "geo.js"
    crs = None
    if geo.exists():
        text = geo.read_text(errors="replace")
        m = re.search(r"window\.GEO = (.*);\s*$", text, re.S)
        if not m:
            fail(problems, "site/data/geo.js: does not assign window.GEO")
        else:
            payload = json.loads(m.group(1))
            crs = payload.get("crs_work")
            if crs != "EPSG:32644":
                fail(problems, f"site/data/geo.js: the working CRS is {crs!r}, "
                               "not EPSG:32644 - one coordinate system is the rule")
            for field in payload.get("fields", [])[:50]:
                if "geometry" not in field or "centroid" not in field:
                    fail(problems, "site/data/geo.js: a field has no geometry/centroid")
                    break
    return {"sizes_mb": sizes, "crs_work": crs}


def check_states(problems: list[str]) -> None:
    """Every panel must be able to say loading, empty and error."""
    blob = ""
    for path in sorted((SITE / "assets").glob("*.js")):
        blob += path.read_text(errors="replace")
    for state, phrases in STATE_PHRASES.items():
        for phrase in phrases:
            if phrase not in blob:
                fail(problems, f"the {state} state is missing: no '{phrase}' in the scripts")


def check_contract(problems: list[str]) -> None:
    """Every id the scripts reach for exists, and every route has a view."""
    html = (SITE / "index.html").read_text(errors="replace")
    for element_id in REQUIRED_IDS:
        if f'id="{element_id}"' not in html:
            fail(problems, f"site/index.html: no element with the id '{element_id}'")
    for route in ROUTES:
        if f'data-view="{route}"' not in html:
            fail(problems, f"site/index.html: no view for the route '{route}'")
        if f'data-route="{route}"' not in html:
            fail(problems, f"site/index.html: no navigation link for '{route}'")
    scripts = re.findall(r'src="([^"]+\.js)"', html)
    for src in scripts:
        if not (SITE / src).exists():
            fail(problems, f"site/index.html: the script {src} does not exist")


def main() -> int:
    problems: list[str] = []
    check_no_cdn(problems)
    payload = check_payload(problems)
    check_states(problems)
    check_contract(problems)

    report = {
        "ok": not problems,
        "payload_mb": payload.get("sizes_mb"),
        "budget_mb": {"geo.js": GEO_BUDGET_MB, "bundle.js": BUNDLE_BUDGET_MB},
        "crs_work": payload.get("crs_work"),
        "problems": problems,
    }
    print(json.dumps(report, indent=2))
    return 0 if not problems else 1


if __name__ == "__main__":
    raise SystemExit(main())
