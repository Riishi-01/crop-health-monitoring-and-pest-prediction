"""The ETL table: the thresholds, and the unit trap they hide.

The table is small and static, but it is the thing that makes "above ETL" a label
rather than an opinion - and it is where the three incompatible counting units live. The
test pins the parse against the published table, because a silently mis-parsed ETL would
make every label in the corpus wrong in a way no downstream test would catch.
"""

from __future__ import annotations

import pytest

from cotton_ews.etl import build_etl_table, normalise_pest, parse_etl
from cotton_ews.paths import RAW

ETL_PDF = RAW / "etl" / "TC_BL_11.pdf"

#: The published table, read from the PDF by eye: pest, the crop's age window, the ETL.
PUBLISHED = {
    "jassid": (1, 50, "1-2 nymphs/leaf"),
    "aphid": (1, 50, "15-20% infested plants"),
    "whitefly": (35, 110, "8-10 adults or 20 nymphs/ leaf"),
    "thrips": (1, 30, "10 thrips / leaf or 15-20%"),
    "spotted_bollworm": (35, 110, "10% or more of attacked"),
    "american_bollworm": (65, 110, "1 egg/plant or 1 larva / plant or"),
    "pink_bollworm": (65, 110, "10% or more of attacked bolls"),
    "stem_weevil": (25, 60, "10% or more plants with galls."),
}


@pytest.fixture(scope="module")
def etl():
    if not ETL_PDF.exists():
        pytest.skip(f"the ETL bulletin is not on disk: {ETL_PDF}")
    rows = parse_etl(ETL_PDF)
    return {r["pest"]: r for r in rows}


def test_the_table_has_all_eight_pests(etl) -> None:
    """Eight rows: the five in scope and the three recorded but out of scope."""
    assert set(etl) == set(PUBLISHED)
    in_scope = {p for p, r in etl.items() if r["in_scope"]}
    assert in_scope == {"jassid", "whitefly", "thrips", "pink_bollworm", "american_bollworm"}


def test_the_age_windows_are_the_published_ones(etl) -> None:
    for pest, (lo, hi, _text) in PUBLISHED.items():
        assert etl[pest]["das_min"] == lo, pest
        assert etl[pest]["das_max"] == hi, pest


def test_the_wrapped_cells_are_reassembled(etl) -> None:
    """Two rows wrap onto a second line, and the threshold is only complete with it.

    Without the continuation, the American bollworm's ETL reads "1 egg/plant or
    1 larva / plant or" - which has no comparable number in it at all.
    """
    assert "5-10% damaged fruiting structures" in etl["american_bollworm"]["etl_text"]
    assert "infested plant" in etl["thrips"]["etl_text"]
    assert etl["american_bollworm"]["etl_value"] == 7.5


def test_the_unit_types_are_the_ones_the_table_actually_uses(etl) -> None:
    """The unit trap: three incompatible ways of counting the same thing.

    A jassid count and a pink bollworm percentage are not comparable, and the
    comparison across them is meaningless.
    """
    assert etl["jassid"]["etl_unit_type"] == "count_per_leaf"
    assert etl["jassid"]["etl_value"] == 1.5
    assert etl["pink_bollworm"]["etl_unit_type"] == "percent_structures"
    assert etl["pink_bollworm"]["etl_value"] == 10.0
    assert etl["aphid"]["etl_unit_type"] == "percent_plants"
    assert etl["aphid"]["etl_value"] == 17.5


def test_a_cell_with_two_thresholds_keeps_both(etl) -> None:
    """The whitefly cell holds two counts - 8-10 adults *or* 20 nymphs.

    They are different quantities, not a range, so an observation of a whitefly count
    cannot be matched to one of them: the row is ambiguous, and the label it produces
    must be quarantined rather than compared.
    """
    alts = etl["whitefly"]["etl_alternatives"].split("; ")
    assert len(alts) == 2
    assert "count_per_leaf=9.0" in alts
    assert "count_per_leaf=20.0" in alts


def test_the_pest_names_normalise_to_the_fixed_vocabulary() -> None:
    assert normalise_pest("Jassids") == "jassid"
    assert normalise_pest("Whiteflies") == "whitefly"
    assert normalise_pest("Pink bollworm") == "pink_bollworm"
    assert normalise_pest("Spotted & spiny bollworm") == "spotted_bollworm"
    assert normalise_pest("something else") is None


def test_the_panel_is_written(tmp_path) -> None:
    if not ETL_PDF.exists():
        pytest.skip("the ETL bulletin is not on disk")
    out = tmp_path / "etl.csv"
    result = build_etl_table(ETL_PDF, out)
    assert result["ok"]
    assert result["rows"] == 8
    assert out.exists()
    text = out.read_text()
    assert "jassid" in text
    assert "https://cicr.org.in" in text
