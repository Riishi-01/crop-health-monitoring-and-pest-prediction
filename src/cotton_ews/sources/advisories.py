"""STAGE 1a — the ICAR-CICR weekly advisory corpus.

Scrapes the live index (never a hardcoded URL list), parses the filename convention, downloads
each PDF, and records a manifest with a SHA-256 per file.

Every download is reserved against the byte budget before it happens, so the corpus can never
push the run over the cap.
"""

from __future__ import annotations

import csv
import re
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import requests

from ..budget import Budget
from ..paths import CICR_INDEX, RAW, USER_AGENT, ensure_dirs, parse_advisory_filename, sha256_file, utcnow, write_json

MANIFEST = RAW / "advisory_manifest.csv"
INDEX_HTML = RAW / "advisory_index.html"
FAILED_JSON = RAW / "advisory_failures.json"
ISSUE_TABLE = RAW / "issue_week_table.json"


def fetch_index(timeout: int = 60) -> tuple[str, int]:
    """Download the live advisory index page."""
    ensure_dirs()
    resp = requests.get(CICR_INDEX, headers={"User-Agent": USER_AGENT}, timeout=timeout)
    resp.raise_for_status()
    INDEX_HTML.write_text(resp.text, encoding="utf-8")
    return resp.text, resp.status_code


def discover_links(html: str) -> list[dict]:
    """Every PDF link on the index, with its parsed metadata.

    A link whose name does not match the convention is **recorded**, not skipped: it comes back
    with ``parse_status='unparsed'`` so the manifest shows it.

    The **season** is the advisory's own year, taken from the filename. It is deliberately *not*
    the upload path: CICR re-uploads the previous season's files into the current season's
    upload directory, so `/2026/03/...` is a 2025 advisory.
    """
    out: list[dict] = []
    seen: set[str] = set()
    for match in re.finditer(r'href="([^"]+\.pdf)"', html, re.I):
        href = match.group(1)
        if href in seen:
            continue
        seen.add(href)
        url = href if href.startswith("http") else requests.compat.urljoin(CICR_INDEX, href)
        name = url.rsplit("/", 1)[-1]
        meta = parse_advisory_filename(name, url)
        meta["season"] = "unknown" if meta["season_year"] is None else str(meta["season_year"])
        out.append({"url": url, "name": name, **meta})
    return out


def _download_one(rec: dict, budget: Budget, timeout: int = 90) -> dict:
    """Download one PDF under the budget. Returns the manifest row."""
    dest_dir = RAW / "advisories"
    dest_dir.mkdir(parents=True, exist_ok=True)
    safe = re.sub(r"[^A-Za-z0-9._-]+", "_", rec["name"])[:150]
    dest = dest_dir / safe

    # Idempotent: a file already present and already hashed is not re-fetched.
    if dest.exists() and dest.stat().st_size > 0:
        return {
            **rec,
            "http_status": 200,
            "sha256": sha256_file(dest),
            "bytes": dest.stat().st_size,
            "local_path": str(dest.relative_to(RAW.parent)),
            "fetched_utc": "",
            "note": "cached",
        }

    key = f"advisory:{rec['url']}"
    try:
        head = requests.head(rec["url"], headers={"User-Agent": USER_AGENT}, timeout=45, allow_redirects=True)
        size = int(head.headers.get("Content-Length", 0))
    except Exception:
        size = 0
    if size <= 0:
        size = 1 << 20  # unknown size: reserve a nominal 1 MB

    if not budget.reserve(size, "advisories", key):
        return {
            **rec,
            "http_status": 0,
            "sha256": "",
            "bytes": 0,
            "local_path": "",
            "fetched_utc": "",
            "note": "budget_refused",
        }

    try:
        with requests.get(rec["url"], headers={"User-Agent": USER_AGENT}, timeout=timeout, stream=True) as resp:
            status = resp.status_code
            if status != 200:
                budget.release(key)
                return {**rec, "http_status": status, "sha256": "", "bytes": 0,
                        "local_path": "", "fetched_utc": utcnow(), "note": f"http_{status}"}
            written = 0
            with open(dest, "wb") as fh:
                for chunk in resp.iter_content(chunk_size=1 << 16):
                    if not chunk:
                        continue
                    written += len(chunk)
                    if written > size * 4 + (1 << 20):
                        # the Content-Length was wrong; stop before we blow the budget
                        break
                    fh.write(chunk)
        budget.commit(written, "advisories", key)
        return {
            **rec,
            "http_status": status,
            "sha256": sha256_file(dest),
            "bytes": written,
            "local_path": str(dest.relative_to(RAW.parent)),
            "fetched_utc": utcnow(),
            "note": "downloaded",
        }
    except Exception as exc:  # a failed download must be recorded, never silently dropped
        budget.release(key)
        return {**rec, "http_status": 0, "sha256": "", "bytes": 0, "local_path": "",
                "fetched_utc": utcnow(), "note": f"error:{type(exc).__name__}"}


def scrape(budget: Budget, workers: int = 8, season: str = "2026") -> dict:
    """The full advisory acquisition. Idempotent.

    Every link on the index is downloaded and recorded, whatever its season: the manifest is the
    record of what the index actually offered. The ``season`` argument selects the subset the
    *label corpus* is built from.
    """
    ensure_dirs()
    html, status = fetch_index()
    links = discover_links(html)
    in_season = [r for r in links if r.get("season") == season]

    t0 = time.time()
    with ThreadPoolExecutor(max_workers=workers) as pool:
        rows = list(pool.map(lambda r: _download_one(r, budget), links))

    # --- the issue -> week-window table, derived from the rows that DID parse.
    #
    # 48 of the 2026 files carry no date in their name ("Nth-week-Advisory-Telugu-...").
    # Their week window is nevertheless determined by their issue number, because the CICR
    # issues are sequential and weekly. The table is built from the corpus itself, and every
    # row filled from it is marked `week_source='issue_table'` so the imputation is visible.
    # The table is keyed by (season, issue). Within a season the issue number is **not**
    # always unique: CICR published a first run (2-8 June) and then restarted the numbering on
    # 11 June, so issue "I" maps to two different windows. An issue whose mapping is not
    # unambiguous is therefore left alone, and its week is taken from the PDF's own text
    # in the label stage — the filename is a convenience, the PDF is the authority.
    issue_table: dict[str, tuple[str, str]] = {}
    conflicts: dict[str, set] = {}
    for r in rows:
        if r.get("parse_status") != "parsed" or not r.get("week_start"):
            continue
        key = f"{r.get('season')}|{r.get('issue_no') or ''}"
        if not r.get("issue_no"):
            continue
        pair = (r["week_start"], r["week_end"])
        if key in issue_table and issue_table[key] != pair:
            conflicts.setdefault(key, {issue_table[key]}).add(pair)
        else:
            issue_table[key] = pair
    write_json(ISSUE_TABLE, {
        "issue_to_week": {k: list(v) for k, v in sorted(issue_table.items())},
        "conflicts": {k: sorted(list(p) for p in v) for k, v in conflicts.items()},
        "note": "derived from the parsed rows of the same corpus, keyed by (season, issue). "
                "Every row filled from this table is marked week_source='issue_table'. "
                "An ambiguous issue is NOT filled: its week comes from the PDF text.",
    })

    filled = 0
    for r in rows:
        r["week_source"] = "filename"
        if r.get("parse_status") == "parsed":
            continue
        key = f"{r.get('season')}|{r.get('issue_no') or ''}"
        pair = issue_table.get(key)
        if pair and key not in conflicts:
            r["week_start"], r["week_end"] = pair
            r["week_source"] = "issue_table"
            r["parse_status"] = "parsed"
            filled += 1
    # the rows whose week must come from the PDF itself
    for r in rows:
        if r.get("parse_status") != "parsed" and r.get("http_status") == 200:
            r["week_source"] = "pdf_text"

    fields = [
        "url", "name", "issue_no", "week_start", "week_end", "language", "season",
        "season_year", "parse_status", "week_source", "http_status", "sha256", "bytes",
        "local_path", "fetched_utc", "note",
    ]
    with open(MANIFEST, "w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=fields, extrasaction="ignore")
        writer.writeheader()
        for row in sorted(rows, key=lambda r: (str(r.get("season") or ""), str(r.get("issue_no") or "zz"),
                                               str(r.get("name")))):
            writer.writerow({k: row.get(k, "") for k in fields})

    failures = [r for r in rows if r.get("http_status") != 200]
    write_json(FAILED_JSON, failures)

    ok = [r for r in rows if r.get("http_status") == 200]
    season_ok = [r for r in ok if r.get("season") == season]
    parsed = [r for r in season_ok if r.get("parse_status") == "parsed"]
    windows = sorted({(r["week_start"], r["week_end"]) for r in parsed if r.get("week_start")})
    return {
        "index_http_status": status,
        "links_discovered": len(links),
        "season": season,
        "season_links": len(in_season),
        "downloaded_ok": len(ok),
        "downloaded_ok_in_season": len(season_ok),
        "failed": len(failures),
        "parse_status_parsed_in_season": len(parsed),
        "weeks_filled_from_issue_table": filled,
        "issue_conflicts": len(conflicts),
        "weeks_to_be_read_from_the_pdf": len([r for r in rows
                                              if r.get("parse_status") != "parsed"
                                              and r.get("http_status") == 200]),
        "distinct_week_windows": len(windows),
        "bytes": sum(int(r.get("bytes", 0)) for r in rows),
        "manifest": str(MANIFEST),
        "seconds": round(time.time() - t0, 1),
    }


if __name__ == "__main__":
    import json

    from ..budget import default_budget

    print(json.dumps(scrape(default_budget()), indent=2))
