"""The rainfall parser must reproduce advisory XIX cell for cell.

The acceptance test is not "extracts some numbers": it is that every cell of the
hand-checked tables comes out **in its own column**. The values below were read by eye
from the PDF's text positions (the `words` grid), cell by cell, and are pinned here so
that a regression in the column assignment fails loudly.

A parser that collapses the columns would still return the right *set* of numbers and
the wrong *table*, and the panel would be silently wrong: the rainfall of one day
attributed to another.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from cotton_ews.labels import extract_rainfall, group_rows, page_words
from cotton_ews.paths import RAW

XIX = RAW / "advisories" / "XIX__Weekly_Advisory_for_Cotton_-15th-to-21st-Oct-2026.pdf"

#: location -> {day: value} for the **actual** week (October 2026).
ADILABAD_ACTUAL = {6: 0.0, 7: 0.0, 8: 0.0, 9: 0.0, 10: 0.0, 11: 0.0, 12: 0.0}
ADILABAD_FORECAST = {14: 0.1, 15: 0.1, 16: 0.0, 17: 0.0, 18: 4.3}
BHATINDA_ACTUAL = {6: 0.0, 7: 0.0, 8: 0.0, 9: 0.0, 10: 0.0, 11: 4.6, 12: 2.0}
BHATINDA_FORECAST = {14: 0.0, 15: 4.1, 16: 3.2, 17: 0.0, 18: 0.0}
FARIDKOT_ACTUAL = {6: 0.0, 7: 0.0, 8: 0.0, 9: 0.0, 10: 0.0, 11: 0.0, 12: 0.0}
FARIDKOT_FORECAST = {14: 5.1, 15: 2.0, 16: 0.0, 17: 0.0, 18: 0.0}
FIROZPUR_ACTUAL = {6: 0.0, 7: 0.0, 8: 0.0, 9: 0.0, 10: 0.0, 11: 0.0, 12: 0.0}
FIROZPUR_FORECAST = {14: 1.1, 15: 5.1, 16: 2.0, 17: 0.0, 18: 0.0}
LUDHIANA_ACTUAL = {6: 0.0, 7: 0.0, 8: 0.0, 9: 0.0, 10: 0.0, 11: 0.0, 12: 20.2}
LUDHIANA_FORECAST = {14: 0.1, 15: 2.6, 16: 6.4, 17: 0.2, 18: 0.0}


@pytest.fixture(scope="module")
def xix():
    if not XIX.exists():
        pytest.skip(f"the advisory is not on disk: {XIX}")
    return extract_rainfall(XIX, 2026)


def _by_day(rows, location, actual=True):
    out = {}
    for r in rows:
        if r["location_raw"] != location:
            continue
        day = int(r["date"][-2:])
        if actual and r["rainfall_actual_mm"] is not None:
            out[day] = r["rainfall_actual_mm"]
        if not actual and r["rainfall_forecast_mm"] is not None:
            out[day] = r["rainfall_forecast_mm"]
    return out


def test_advisory_xix_reproduces_the_punjab_table_cell_for_cell(xix) -> None:
    """Punjab: the four hand-checked locations, the actual week and the forecast."""
    assert _by_day(xix, "Firozpur") == FIROZPUR_ACTUAL
    assert _by_day(xix, "Firozpur", actual=False) == FIROZPUR_FORECAST
    assert _by_day(xix, "Faridkot") == FARIDKOT_ACTUAL
    assert _by_day(xix, "Faridkot", actual=False) == FARIDKOT_FORECAST
    assert _by_day(xix, "Bhatinda") == BHATINDA_ACTUAL
    assert _by_day(xix, "Bhatinda", actual=False) == BHATINDA_FORECAST
    assert _by_day(xix, "Ludhiana") == LUDHIANA_ACTUAL
    assert _by_day(xix, "Ludhiana", actual=False) == LUDHIANA_FORECAST


def test_advisory_xix_reproduces_the_telangana_table_cell_for_cell(xix) -> None:
    """Telangana: Adilabad, the five districts the advisory reports."""
    assert _by_day(xix, "Adilabad") == ADILABAD_ACTUAL
    assert _by_day(xix, "Adilabad", actual=False) == ADILABAD_FORECAST
    locations = {r["location_raw"] for r in xix if r["state"] == "Telangana"}
    assert locations == {"Adilabad", "Karimnagar", "Khammam", "Mahabubnagar", "Warangal"}


def test_a_blank_cell_in_the_actual_week_is_no_rain_and_in_the_forecast_is_no_forecast(xix) -> None:
    """The two blanks are different facts, and the parser keeps them apart.

    Firozpur's actual week is blank in the PDF - there was no rain - while its forecast
    carries numbers. A parser that treated a blank as "no data" would drop a real
    zero; a parser that treated a forecast blank as 0 would publish a forecast that was
    never made.
    """
    firozpur_actual = _by_day(xix, "Firozpur")
    assert len(firozpur_actual) == 7
    assert set(firozpur_actual.values()) == {0.0}
    # every forecast day of a location that has a forecast is present
    forecasts = _by_day(xix, "Ludhiana", actual=False)
    assert len(forecasts) == 5


def test_the_prose_below_the_table_is_not_rainfall(xix) -> None:
    """The advisory's spray recommendations are full of numbers.

    They sit below the table's category legend, and they must not be read as rainfall:
    a row that is not a location is dropped, not guessed at.
    """
    for r in xix:
        assert "@" not in r["location_raw"]
        assert "spray" not in r["location_raw"].lower()
        assert len(r["location_raw"]) <= 40


def test_the_grid_is_rebuilt_from_the_positions_not_the_flat_text() -> None:
    """The flat text loses the columns; the positions keep them.

    This is the property the whole parser rests on, so it is asserted directly: the flat
    extraction of the Punjab table is ambiguous, and the positioned one is not.
    """
    if not XIX.exists():
        pytest.skip(f"the advisory is not on disk: {XIX}")
    import pypdf

    reader = pypdf.PdfReader(str(XIX))
    flat = reader.pages[1].extract_text()
    assert "Firozpur" in flat
    # in the flat text the five values follow the name with no column information
    line = [ln for ln in flat.split("\n") if "Firozpur" in ln][0]
    assert len(line.split()) < 9, "the flat text has already collapsed the columns"

    rows = group_rows(page_words(reader.pages[1]))
    header = [cells for y, cells in rows if any(s == "06" for _x, s in cells)]
    assert header, "the date header row was not found"
    days = [int(s) for _x, s in header[0] if s.isdigit()]
    assert days == [6, 7, 8, 9, 10, 11, 12, 14, 15, 16, 17, 18]


def test_every_row_carries_its_page(xix) -> None:
    """The provenance: the page the row came from."""
    assert all(r["source_page"] >= 1 for r in xix)
    assert len({r["source_page"] for r in xix}) > 1
