"""The advisory filename convention is the entry point to the whole label corpus.

Every real CICR filename must parse. A name that does not match must come back as
``unparsed`` rather than being skipped.
"""

from __future__ import annotations

import pytest

from cotton_ews.advisory_names import parse_advisory_filename as parse


@pytest.mark.parametrize(
    "name,issue,start,end",
    [
        ("XXII__Weekly_Advisory_for_Cotton_-5th-to-11th-Nov-2026.pdf", "XXII", "2026-11-05", "2026-11-11"),
        ("First__Weekly_Advisory_for_Cotton_11th-to-17th-June-2026-1.pdf", "I", "2026-06-11", "2026-06-17"),
        ("Marathi-17th__Weekly_Advisory_for_Cotton_-1st-to-7th-OCT-2026.pdf", "XVII", "2026-10-01", "2026-10-07"),
        ("Tamil-1st-Weekly-Advisory-for-Cotton-11-17June-2026.pdf", "I", "2026-06-11", "2026-06-17"),
        ("Punjabi-01st-Punjab-Cotton-Advisory-11-17-June-2026.pdf", "I", "2026-06-11", "2026-06-17"),
        ("Odia_-1st-Advisory-11th-to-17th-June-2026.pdf", "I", "2026-06-11", "2026-06-17"),
        ("2.-PDF-Hindi-2nd-Weekly-Advisory-for-Cotton-cultivation-from18th-to-24th-June-2026.pdf",
         "II", "2026-06-18", "2026-06-24"),
        ("Third__Weekly_Advisory_for_Cotton_25th_June_to_1st_July__2026.pdf", "III", "2026-06-25", "2026-07-01"),
        ("Tamil-3rd-Weekly-Advisory-for-Cotton-25th-June-1st-July-2026.pdf", "III", "2026-06-25", "2026-07-01"),
        ("Punjabi-03rd-Punjab-Cotton-Advisory-25-June-01-July-2026.pdf", "III", "2026-06-25", "2026-07-01"),
        ("Marathi-21st-Weekly-Advisory-for-Cotton-29-October-4th-November-2026.pdf", "XXI", "2026-10-29", "2026-11-04"),
        ("Marathi-10th-Weekly-Advisory-for-Cotton-13th-to-19th-Aug2026-1.pdf", "X", "2026-08-13", "2026-08-19"),
        ("Ninth__Weekly_Advisory_for_Cotton_6th_to_12th_Aug2026.pdf", "IX", "2026-08-06", "2026-08-12"),
    ],
)
def test_the_real_filenames_parse(name: str, issue: str, start: str, end: str) -> None:
    r = parse(name)
    assert r["issue_no"] == issue, r
    assert r["week_start"] == start, r
    assert r["week_end"] == end, r
    assert r["parse_status"] == "parsed", r


def test_a_two_digit_year_is_expanded() -> None:
    r = parse("Twelfth-week-Advisory-Telugu-AP-telangana-29-8-26.pdf")
    assert r["week_start"] == "2026-08-29"
    assert r["season_year"] == 2026


def test_a_name_with_no_date_is_partial_not_skipped() -> None:
    r = parse("Kannada_10th-Weekly-Advisory.pdf")
    assert r["parse_status"] == "partial"
    assert r["issue_no"] == "X"


def test_the_language_is_read() -> None:
    assert parse("Marathi-17th__Weekly_Advisory.pdf")["language"] == "mr"
    assert parse("Tamil-1st-Weekly.pdf")["language"] == "ta"
    assert parse("Punjabi-01st-Advisory.pdf")["language"] == "pa"
    assert parse("Odia_-1st-Advisory.pdf")["language"] == "or"
    assert parse("Gujarati_5th-Cotton-Advisory.pdf")["language"] == "gu"
    assert parse("Kannada_First-Weekly-Advisory.pdf")["language"] == "kn"


def test_the_issue_number_is_not_the_week_number() -> None:
    """Regression: "17th__Weekly" must yield XVII, not the week's "1st"."""
    r = parse("Marathi-17th__Weekly_Advisory_for_Cotton_-1st-to-7th-OCT-2026.pdf")
    assert r["issue_no"] == "XVII"


def test_a_digit_week_number_is_read_as_the_issue() -> None:
    assert parse("18-week-Advisory-Telugu.pdf")["issue_no"] == "XVIII"
    assert parse("21st-advisory.pdf")["issue_no"] == "XXI"


def test_the_season_year_falls_back_to_the_upload_path() -> None:
    r = parse("Marathi-Sixth-Weekly-Advisory-7-to-13-July.pdf",
              "https://cicr.org.in/wp-content/uploads/2026/07/Marathi-Sixth.pdf")
    assert r["season_year"] == 2026
    assert r["week_start"] == "2026-07-07"


def test_a_2025_file_is_marked_as_the_2025_season() -> None:
    r = parse("Hindi-1st-weekly-advisory-2-8-june-2025-1.pdf")
    assert r["season_year"] == 2025
    assert r["week_start"] == "2025-06-02"
