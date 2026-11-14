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
    "f-pest", "f-week", "f-layer", "f-window", "f-search",
    "status", "kpis", "map", "map-desc", "legend", "detail",
    "tablewrap", "table-note", "overview", "mechanism", "validation",
    "provenance", "limits", "footer-meta", "spectral",
]

#: The routes the router knows about.
ROUTES = ["overview", "fields", "mechanism", "validation", "provenance",
          "limits"]

#: The phrases that mark the loading, empty and error states.
STATE_PHRASES = {
    "loading": ["drawing the field layer"],
    "empty": ["No field is selected", "No field matches this filter",
              "no satellite layer in this build"],
    "error": ["The payload is missing", "make publish"],
}


def fail(problems: list[str], message: str) -> None:
    problems.append(message)


#: The one documented exception to "no remote reference": the **optional** online
#: basemap (AM-017). It is opt-in - the reader asks for it - and it lives in the
#: payload, not in the site's own source, so nothing is requested until then.
ALLOWED_REMOTE = ("tile.openstreetmap.org",)

#: The vendored third-party library is not the site's own source: it ships in the
#: repository so that the page never fetches it, and its minified body carries the
#: upstream attribution string (``href="https://leafletjs.com"``). Scanning it would
#: report that string as a CDN reference when nothing is ever requested from it.
VENDORED = (SITE / "assets" / "leaflet",)


def check_no_cdn(problems: list[str]) -> None:
    """No remote reference in the site's **source**.

    The site must work with the network disconnected, so nothing in the page, the
    stylesheet or the scripts may point at a remote host. The payload may carry the
    optional basemap's tile template, and that is the only exception.
    """
    sources = [SITE / "index.html"] + sorted((SITE / "assets").rglob("*"))
    for path in sources:
        if path.is_dir() or path.suffix not in (".html", ".css", ".js"):
            continue
        if any(v in path.parents or path == v for v in VENDORED):
            continue
        text = path.read_text(errors="replace")
        for m in re.finditer(r"""(?:src|href)\s*=\s*["'](https?://[^"']+)""", text):
            fail(problems, f"{path.relative_to(ROOT)}: a remote reference: {m.group(1)}")
        for m in re.finditer(r"""url\(\s*["']?(https?://[^)"']+)""", text):
            fail(problems, f"{path.relative_to(ROOT)}: a remote reference: {m.group(1)}")
        for m in re.finditer(r"""@import\s+["'](https?://[^"']+)""", text):
            fail(problems, f"{path.relative_to(ROOT)}: a remote import: {m.group(1)}")


def check_basemap(problems: list[str]) -> dict:
    """The optional online basemap: opt-in, and the only remote reference."""
    geo = SITE / "data" / "geo.js"
    if not geo.exists():
        return {}
    text = geo.read_text(errors="replace")
    m = re.search(r"window\.GEO = (.*);\s*$", text, re.S)
    if not m:
        return {}
    payload = json.loads(m.group(1))
    bm = payload.get("basemap") or {}
    hosts = set(re.findall(r'https?://([^/\"\']+)', json.dumps(bm)))
    for host in hosts:
        if host not in ALLOWED_REMOTE:
            fail(problems, f"site/data/geo.js: the basemap points at an unexpected host: {host}")
    if hosts and "tile" not in bm.get("url", ""):
        fail(problems, "site/data/geo.js: the basemap has no tile template")
    # the toggle must exist and must be off by default
    html = (SITE / "index.html").read_text(errors="replace")
    if "data-action=\"basemap\"" not in html:
        fail(problems, "site/index.html: no basemap toggle")
    app = (SITE / "assets" / "app.js").read_text(errors="replace")
    if "basemap: false" not in app:
        fail(problems, "site/assets/app.js: the basemap must default to off")
    return {"hosts": sorted(hosts), "tiles": sum(
        len(v) for zooms in (bm.get("tiles") or {}).values() for v in zooms.values())}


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
            if crs not in ("EPSG:32644", "EPSG:4326"):
                fail(problems, f"site/data/geo.js: the working CRS is {crs!r}, "
                               "not a recognised CRS - one coordinate system is the rule")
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


def check_fonts(problems: list[str]) -> dict:
    """The three faces are vendored, and every @font-face points at a file that exists.

    The CSS names Fraunces, IBM Plex Sans and IBM Plex Mono; without the binaries a
    machine that does not have them gets a substitute, and the page stops looking like
    what it is.
    """
    css = (SITE / "assets" / "app.css").read_text(errors="replace")
    faces = re.findall(r"@font-face\s*\{.*?\}", css, re.S)
    if not faces:
        fail(problems, "site/assets/app.css: no @font-face rules - the faces are not vendored")
    families = set()
    for face in faces:
        family = re.search(r'font-family:\s*"([^"]+)"', face)
        if family:
            families.add(family.group(1))
        src = re.search(r'url\("([^"]+)"\)', face)
        if not src:
            fail(problems, "site/assets/app.css: an @font-face has no src")
            continue
        target = (SITE / "assets" / src.group(1)).resolve()
        if not target.exists():
            fail(problems, f"site/assets/app.css: the font file {src.group(1)} does not exist")
    for family in ("Fraunces", "IBM Plex Sans", "IBM Plex Mono"):
        if family not in families:
            fail(problems, f"site/assets/app.css: the face '{family}' is not declared")
    return {"families": sorted(families), "faces": len(faces)}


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


def check_keys(problems: list[str]) -> None:
    """Every key the scripts read must exist.

    Two registries, and both are silent when they fail:

    * **``App.<key>``** — the app's own public surface. A typo (``App.pets`` for
      ``App.pests``) is invisible to a reader and to the browser: the expression is
      ``undefined`` and the view throws on the next line. It happened once, and it cost
      an afternoon of bisecting a three-line function.
    * **``DATA.<key>``** — the published payload. A key that the pipeline does not
      publish is ``undefined`` in the browser, and the panel that reads it renders
      empty without saying so.

    The registries are read from the sources themselves, so a new key is checked the
    moment it is used.
    """
    scripts = sorted(SITE.glob("assets/*.js"))
    defined: set[str] = set()
    referenced: set[tuple[str, str]] = set()
    for path in scripts:
        text = path.read_text()
        # the keys the app declares: the object literal and the assignments
        literal = re.search(r"window\.App\s*=\s*\{(.*?)\n\s*\};", text, re.S)
        if literal:
            for m in re.finditer(r"^\s{4}([A-Za-z_][A-Za-z0-9_]*)\s*:", literal.group(1),
                                 re.M):
                defined.add(m.group(1))
        for m in re.finditer(r"(?:window\.)?App\.([A-Za-z_][A-Za-z0-9_]*)\s*=[^=]",
                             text):
            defined.add(m.group(1))
        for m in re.finditer(r"(?<![\w.])App\.([A-Za-z_][A-Za-z0-9_]*)", text):
            referenced.add((path.name, m.group(1)))
    for name, key in sorted(referenced):
        if key in defined:
            continue
        fail(problems, f"site/assets/{name}: the app's key 'App.{key}' is never defined")

    bundle = SITE / "data" / "bundle.js"
    if bundle.exists():
        text = bundle.read_text()
        payload = json.loads(text[text.index("=") + 1:text.rindex(";")].strip())
        for path in scripts:
            for m in re.finditer(r"(?<![\w.])DATA\.([A-Za-z_][A-Za-z0-9_]*)", path.read_text()):
                key = m.group(1)
                if key not in payload:
                    fail(problems,
                         f"site/assets/{path.name}: the payload has no key 'DATA.{key}'")


def main() -> int:
    problems: list[str] = []
    check_no_cdn(problems)
    payload = check_payload(problems)
    basemap = check_basemap(problems)
    fonts = check_fonts(problems)
    check_states(problems)
    check_contract(problems)
    check_keys(problems)

    report = {
        "ok": not problems,
        "payload_mb": payload.get("sizes_mb"),
        "budget_mb": {"geo.js": GEO_BUDGET_MB, "bundle.js": BUNDLE_BUDGET_MB},
        "crs_work": payload.get("crs_work"),
        "basemap": basemap,
        "fonts": fonts,
        "problems": problems,
    }
    print(json.dumps(report, indent=2))
    return 0 if not problems else 1


if __name__ == "__main__":
    raise SystemExit(main())
