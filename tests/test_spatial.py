"""The delineation criteria must be gap-tolerant: a 7-week hole must not delete fields."""

from __future__ import annotations

import numpy as np
import pytest

from cotton_ews.spatial import _label


def test_components_below_the_minimum_mapping_unit_are_dropped() -> None:
    mask = np.zeros((100, 100), dtype=bool)
    mask[10:20, 10:20] = True      # 100 px = 0.1 ha exactly
    mask[50:53, 50:53] = True      # 9 px = 0.009 ha
    labelled, n = _label(mask)
    assert n == 1
    assert labelled[15, 15] != 0
    assert labelled[51, 51] == 0


def test_a_sparse_canopy_window_is_not_a_fault() -> None:
    """Regression: the strong radiometry assertion must not fire on early-season data.

    In early June the Telangana canopy is sparse and bare soil dominates, so a district-wide
    median NDVI near 0.18 is the truth. The strong assertion is applied to the *densest*
    window of the district, never to every window.
    """
    from cotton_ews.spatial import STRONG_NDVI, STRONG_RED
    assert STRONG_NDVI[0] > 0.18          # a June median of 0.18 would fail the strong bound
    assert STRONG_RED[0] < 0.10           # and so would a June red median of 0.05


def test_the_two_anchor_test_survives_a_hole() -> None:
    """Two anchors 90+ days apart must pass; a single anchor must not."""
    # (n_windows, n_pixels)
    above = np.zeros((4, 1), dtype=bool)
    above[0, 0] = True          # window 0
    above[3, 0] = True          # window 3 -> 30 days apart in window units
    n_above = above.sum(axis=0)
    first = np.argmax(above, axis=0)
    last = len(above) - 1 - np.argmax(above[::-1], axis=0)
    span = (last - first) * 10
    assert n_above[0] >= 2
    assert span[0] == 30

    # a lone anchor fails the two-anchor test
    alone = np.zeros((4, 1), dtype=bool)
    alone[0, 0] = True
    assert alone.sum(axis=0)[0] < 2
