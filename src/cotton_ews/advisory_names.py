"""Parsing the CICR advisory filename convention.

Real names, all of which must parse::

    XXII__Weekly_Advisory_for_Cotton_-5th-to-11th-Nov-2026.pdf
    First__Weekly_Advisory_for_Cotton_11th-to-17th-June-2026-1.pdf
    Marathi-17th__Weekly_Advisory_for_Cotton_-1st-to-7th-OCT-2026.pdf
    Tamil-1st-Weekly-Advisory-for-Cotton-11-17June-2026.pdf
    Punjabi-01st-Punjab-Cotton-Advisory-11-17-June-2026.pdf
    Odia_-1st-Advisory-11th-to-17th-June-2026.pdf
    2.-PDF-Hindi-2nd-Weekly-Advisory-for-Cotton-cultivation-from18th-to-24th-June-2026.pdf
    Third__Weekly_Advisory_for_Cotton_25th_June_to_1st_July__2026.pdf
    Odia_-13th-Advisory-3rd-Sept-to-9th-Sept-2026.pdf
    Twelfth-week-Advisory-Telugu-AP-telangana-29-8-26.pdf

The approach is to **normalise** the name first — every separator becomes a space, and a digit
adjacent to letters is split — and then match a small number of clean patterns. A name that does
not match is **not** skipped: it comes back with ``parse_status='unparsed'`` so the caller
records it. The season year comes from the filename, and only falls back to the upload path when
the filename carries no year.
"""

from __future__ import annotations

import re
from datetime import date

ROMAN = [
    "I", "II", "III", "IV", "V", "VI", "VII", "VIII", "IX", "X",
    "XI", "XII", "XIII", "XIV", "XV", "XVI", "XVII", "XVIII", "XIX", "XX",
    "XXI", "XXII", "XXIII", "XXIV", "XXV", "XXVI", "XXVII", "XXVIII",
]

MONTHS = {
    "jan": 1, "feb": 2, "mar": 3, "apr": 4, "may": 5, "jun": 6, "jul": 7,
    "aug": 8, "sep": 9, "oct": 10, "nov": 11, "dec": 12,
    "january": 1, "february": 2, "march": 3, "april": 4, "june": 6, "july": 7,
    "august": 8, "september": 9, "october": 10, "november": 11, "december": 12,
}

#: Language tokens that appear in the CICR filenames.
LANG_TOKENS = {
    "english": "en", "hindi": "hi", "marathi": "mr", "gujarati": "gu",
    "kannada": "kn", "tamil": "ta", "telugu": "te", "telangana": "te",
    "assamese": "as", "bengali": "bn", "punjabi": "pa", "odia": "or",
    "nepali": "ne", "mizo": "mi", "manipuri": "mr",
}

#: Ordinal words -> roman numerals, for filenames that spell the issue out.
ORDINAL_WORDS = {
    "first": "I", "second": "II", "third": "III", "fourth": "IV", "fifth": "V",
    "sixth": "VI", "seventh": "VII", "eighth": "VIII", "ninth": "IX", "tenth": "X",
    "eleventh": "XI", "twelfth": "XII", "thirteenth": "XIII", "fourteenth": "XIV",
    "fifteenth": "XV", "sixteenth": "XVI", "seventeenth": "XVII",
    "eighteenth": "XVIII", "nineteenth": "XIX", "twentieth": "XX",
    "twenty-first": "XXI", "twenty-second": "XXII",
}

_ORD = r"(?:st|nd|rd|th)?"
_MONTH_ALT = "|".join(sorted(MONTHS, key=len, reverse=True))
_MONTH_WORD = rf"(?:{_MONTH_ALT})[a-z]*"


def _month_of(fragment: str) -> int | None:
    frag = fragment.strip().lower()
    if frag[:3] in MONTHS:
        return MONTHS[frag[:3]]
    return MONTHS.get(frag)


def _iso(d: int, month: int | None, year: int | None) -> str | None:
    if not month or not d or not year:
        return None
    try:
        return date(int(year), int(month), int(d)).isoformat()
    except ValueError:
        return None


def _week_pair(d1: int, m1: int | None, d2: int, m2: int | None, year: int):
    """The start and the end of a week, with the month boundary handled.

    A week that spans a month boundary is printed with **one** month name - the end's
    ("31-to-5-August") - so the start is in the **previous** month. Read as one month,
    the week came out reversed: 31 August to 5 August, and every date derived from it
    was wrong.
    """
    if m1 and m2:
        return _iso(d1, m1, year), _iso(d2, m2, year)
    month = m1 or m2
    if not month:
        return None, None
    if d1 > d2:
        # the week wraps the month boundary: the start is in the previous month
        start_month = month - 1 if month > 1 else 12
        start_year = year if month > 1 else year - 1
        return _iso(d1, start_month, start_year), _iso(d2, month, year)
    return _iso(d1, month, year), _iso(d2, month, year)


def _normalise(stem: str) -> str:
    """Every separator becomes a space; digits and letters are split apart.

    The order matters: the digit/letter split runs **before** the ordinal rejoin, otherwise
    "11th" becomes "11 th" and the ordinal suffix no longer attaches to its day.
    """
    s = re.sub(r"[_\-,;()\[\]]+", " ", stem)
    s = re.sub(r"(?<=\d)(?=[A-Za-z])", " ", s)       # "17June"  -> "17 June"
    s = re.sub(r"(?<=\d)\s+(st|nd|rd|th)(?![a-z])", r"\1", s, flags=re.I)  # "11 th" -> "11th"
    s = re.sub(r"(?<=[A-Za-z])(?=\d{2,4}(?!\d))", " ", s)  # "Sep2026" -> "Sep 2026"
    s = re.sub(r"\s+", " ", s)
    return s


def parse_advisory_filename(name: str, url: str = "") -> dict:
    """Parse one advisory filename.

    Returns ``issue_no``, ``week_start``, ``week_end``, ``language``, ``season_year`` and
    ``parse_status``.
    """
    out = {
        "issue_no": None,
        "week_start": None,
        "week_end": None,
        "language": None,
        "season_year": None,
        "parse_status": "unparsed",
    }
    stem = name.rsplit("/", 1)[-1]
    for suf in (".pdf", ".PDF"):
        if stem.endswith(suf):
            stem = stem[: -len(suf)]
            break

    # --- language
    low = stem.lower()
    for token, code in LANG_TOKENS.items():
        if re.search(rf"(^|[_\-\s]){token}([_\-\s]|$)", low):
            out["language"] = code
            break

    # --- the season year: from the filename, else from the upload path
    years = [int(y) for y in re.findall(r"(20\d{2})", stem)]
    if years:
        out["season_year"] = max(years)
    else:
        m = re.search(r"/(20\d{2})/\d{2}/", url)
        if m:
            out["season_year"] = int(m.group(1))

    # --- the issue number
    m = re.search(r"(?:^|[_\-\s])([IVXL]{1,6})(?:[_\-\s]|\d)", stem)
    if m and m.group(1) in ROMAN:
        out["issue_no"] = m.group(1)
    else:
        low2 = stem.lower()
        # An ordinal *word* wins over a digit ordinal, and among words the one that appears
        # earliest in the name wins ("Third-Weekly-...-11th-to-17th-June").
        word_hits = []
        for word in ORDINAL_WORDS:
            wm = re.search(rf"(^|[_\-\s]){word}([_\-\s]|$)", low2)
            if wm:
                word_hits.append((wm.start(), ORDINAL_WORDS[word]))
        if word_hits:
            out["issue_no"] = min(word_hits)[1]
        else:
            # A digit ordinal. The boundary must allow "_" (a word character), so `(?<![0-9])`
            # / `(?![0-9])` are used instead of `\b`: otherwise "17th__Weekly" never matches
            # and the *week* ordinal "1st" is picked up instead.
            m2 = re.search(r"(?<![0-9])(\d{1,2})(?:st|nd|rd|th)(?![0-9])", stem, re.I)
            if m2:
                n = int(m2.group(1))
                if 1 <= n <= len(ROMAN):
                    out["issue_no"] = ROMAN[n - 1]
            else:
                # "18-week-Advisory" — the issue number without an ordinal suffix
                m3 = re.search(r"(?<![0-9])(\d{1,2})[-_\s]week(?![a-z])", stem, re.I)
                if m3:
                    n = int(m3.group(1))
                    if 1 <= n <= len(ROMAN):
                        out["issue_no"] = ROMAN[n - 1]

    # --- the week window
    #
    # One unified matcher, because the real filenames mix every style:
    #   "5th to 11th Nov 2026"          one month, two days
    #   "25th June to 1st July 2026"    two months, two days
    #   "25th June 1st July 2026"      two months, two days, no "to"
    #   "11 17 June 2026"              one month, two days, no ordinals
    #   "17June 2026"                  one day
    #   "29 8 26"                      day, month number, two-digit year
    norm = _normalise(stem)
    default_year = out["season_year"] or 2026

    span = re.search(
        rf"(\d{{1,2}}){_ORD}\s+(?:({_MONTH_WORD})\s+)?(?:to\s+)?"
        rf"(\d{{1,2}}){_ORD}\s+(?:({_MONTH_WORD})\s+)?(20\d{{2}})(?!\d)",
        norm, re.I,
    )
    single = re.search(
        rf"(\d{{1,2}}){_ORD}\s+({_MONTH_WORD})\s+(20\d{{2}})(?!\d)",
        norm, re.I,
    )
    numeric = re.search(r"(?<!\d)(\d{1,2})\s+(\d{1,2})\s+(\d{2})(?!\d)", norm)
    span_no_year = re.search(
        rf"(\d{{1,2}}){_ORD}\s+(?:({_MONTH_WORD})\s+)?(?:to\s+)?"
        rf"(\d{{1,2}}){_ORD}\s+(?:({_MONTH_WORD})(?![\w]))",
        norm, re.I,
    )

    if span:
        d1, m1, d2, m2, yr = (int(span.group(1)), span.group(2), int(span.group(3)),
                              span.group(4), int(span.group(5)))
        m1n = _month_of(m1) if m1 else None
        m2n = _month_of(m2) if m2 else None
        out["week_start"], out["week_end"] = _week_pair(d1, m1n, d2, m2n, yr)
    elif single:
        out["week_start"] = _iso(int(single.group(1)), _month_of(single.group(2)),
                                 int(single.group(3)))
    elif numeric:
        out["week_start"] = _iso(int(numeric.group(1)), int(numeric.group(2)),
                                 2000 + int(numeric.group(3)))
        if out["season_year"] is None:
            out["season_year"] = 2000 + int(numeric.group(3))
    elif span_no_year:
        d1, m1, d2, m2 = (int(span_no_year.group(1)), span_no_year.group(2),
                           int(span_no_year.group(3)), span_no_year.group(4))
        m1n = _month_of(m1) if m1 else None
        m2n = _month_of(m2) if m2 else None
        out["week_start"], out["week_end"] = _week_pair(d1, m1n, d2, m2n, default_year)


    if out["week_start"] and out["week_end"]:
        out["parse_status"] = "parsed"
    elif out["week_start"] or out["issue_no"]:
        out["parse_status"] = "partial"
    return out
