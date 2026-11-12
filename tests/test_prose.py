"""The crop-condition prose: the pest labels.

The advisory's prose is the only place the pest labels exist, and it is written for
agronomists, not for parsers. The test pins the extraction against the published
sentences of advisory XIX - the Telangana and the Punjab paragraphs - so that a
regression in the clause attribution fails loudly.

The two traps the test exists for:

* a count belongs to the **clause** it is in, not to every pest the sentence names
  ("Sucking pests were below ETL Green boll damage varied from 0-30 per cent" - the
  0-30 % is the boll damage, not the pests);
* a name that is only a conjunction owns no clause ("Thrips, aphids and jassids were
  notified above ETL" - all three are above ETL).
"""

from __future__ import annotations

from pathlib import Path

import pytest

from cotton_ews.labels import extract_crop_condition
from cotton_ews.paths import RAW

XIX = RAW / "advisories" / "XIX__Weekly_Advisory_for_Cotton_-15th-to-21st-Oct-2026.pdf"


@pytest.fixture(scope="module")
def paragraphs():
    if not XIX.exists():
        pytest.skip(f"the advisory is not on disk: {XIX}")
    return {p["location_raw"]: p for p in extract_crop_condition(XIX)}


def _verdicts(para) -> dict:
    out = {}
    for o in para["observations"]:
        out[o.pest] = o.verdict_state
    return out


def _counts(para) -> dict:
    out = {}
    for o in para["observations"]:
        out[o.pest] = (o.count_min, o.count_max, o.count_unit)
    return out


def test_the_telangana_paragraph_is_read_as_published(paragraphs) -> None:
    """"Thrips and jassid incidence were observed in most of the fields above ETL."""
    p = paragraphs["Adilabad"]
    assert p["das_min"] == 106 and p["das_max"] == 107
    assert "boll development" in (p["stage"] or "")
    v = _verdicts(p)
    assert v["jassid"] == "above"
    assert v["thrips"] == "above"
    # "around ETL" is neither, and it is not forced to be
    assert v["pink_bollworm"] == "around"


def test_a_group_term_stands_for_the_sucking_pests(paragraphs) -> None:
    """"Sucking pests were below ETL" is a statement about four pests at once."""
    p = paragraphs["Bathinda"]
    v = _verdicts(p)
    assert v["jassid"] == "below"
    assert v["whitefly"] == "below"
    assert v["thrips"] == "below"
    assert v["aphid"] == "below"


def test_a_name_that_is_only_a_conjunction_owns_no_clause(paragraphs) -> None:
    """"Thrips, aphids and jassids were notified above ETL" - all three."""
    p = paragraphs["Warangal"]
    v = _verdicts(p)
    assert v["jassid"] == "above"
    assert v["thrips"] == "above"
    assert v["aphid"] == "above"


def test_a_count_belongs_to_its_own_clause(paragraphs) -> None:
    """The pink bollworm's percentage is the pink bollworm's.

    The same paragraph also carries a *damage* figure ("Green boll damage varied from
    0-30 per cent"), which belongs to a different subject and must not be attributed
    to a pest.
    """
    p = paragraphs["Faridkot"]
    c = _counts(p)
    assert c["pink_bollworm"] == (10.0, 20.0, "percent")
    for pest, (lo, hi, unit) in c.items():
        assert not (lo == 0.0 and hi == 30.0), (
            "the green boll damage was attributed to a pest")


def test_the_spans_point_into_the_page_text(paragraphs) -> None:
    """The audit re-reads the span, so the span must be the sentence itself."""
    p = paragraphs["Adilabad"]
    for o in p["observations"]:
        span = p["page_text"][o.char_start:o.char_end]
        assert "ETL" in span, span
        assert o.pest.split("_")[0] in span.lower() or "sucking" in span.lower()


def test_the_disease_and_the_unmodelled_pests_are_not_labels(paragraphs) -> None:
    """"Dusky cotton bug was also observed" is not one of the eight ETL rows.

    FR-B08: the scope choice has to be visible as a choice, so the three out-of-scope
    rows are recorded and the rest is not silently invented.
    """
    p = paragraphs["Bathinda"]
    pests = {o.pest for o in p["observations"]}
    assert "dusky_cotton_bug" not in pests
    assert "boll_rot" not in pests
