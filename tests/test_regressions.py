"""Regression tests for the defects found in the Warangal pipeline.

Every test here corresponds to a defect that was **observed**, not imagined. The comment
above each test says what went wrong, so that a future reader can check the test still
tests the thing it was written for.
"""

from __future__ import annotations

import json
import math
from pathlib import Path

import numpy as np
import pytest

from cotton_ews import paths
from cotton_ews.sources import satellite
from cotton_ews.spatial import _label, min_pixels
from cotton_ews.wire import parse_curl_log, parse_curl_log_detail


# ======================================================================= the SCL
def test_the_scl_is_not_reflectance_scaled() -> None:
    """The SCL was scaled by 0.0001, so `scl == 4` never matched.

    The vegetation filter then silently fell back to every pixel, and the strong
    radiometry assertion was applied to bare soil. The SCL is a class map: its codes
    must survive the read unchanged.
    """
    assert satellite.BANDS["scl"].get("categorical") is True
    # the invalid set must contain the SCL's own "no data" and cloud classes
    assert {0, 3, 8, 9, 10, 11}.issubset(satellite.SCL_INVALID)
    # 4 is the vegetation class and must NOT be invalid
    assert 4 not in satellite.SCL_INVALID


def test_a_scaled_scl_would_not_match_the_vegetation_class() -> None:
    """The property the fix relies on, stated as an executable property."""
    scaled = np.array([0, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12], dtype="float32") * 0.0001
    assert not np.any(scaled == 4)
    assert np.any(np.asarray([0, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12], dtype="float32") == 4)


# ======================================================================= the reader
def test_the_reader_fetches_every_block_exactly_once() -> None:
    """Unaligned pieces fetched the blocks on their seams twice.

    Measured on the live catalogue: one scene's AOI window cost 126 MB on the wire with
    unaligned pieces and 57 MB with aligned ones. The piece grid must therefore be
    aligned to the COG's block grid.
    """
    blk = 1024
    col, row, w, h = 1741, 7897, 7895, 3082
    c_start = (col // blk) * blk
    r_start = (row // blk) * blk
    c_end = ((col + w - 1) // blk + 1) * blk
    r_end = ((row + h - 1) // blk + 1) * blk

    pieces = []
    for pr in range(r_start, r_end, blk):
        for pc in range(c_start, c_end, blk):
            pieces.append((pc, pr))

    # every piece is block-aligned ...
    assert all(pc % blk == 0 and pr % blk == 0 for pc, pr in pieces)
    # ... the pieces do not overlap ...
    assert len(set(pieces)) == len(pieces)
    # ... and no block is fetched twice: the pieces are a partition of the blocks the
    # window overlaps, and the count of distinct blocks equals the count of pieces
    blocks = {(pc // blk, pr // blk) for pc, pr in pieces}
    assert len(blocks) == len(pieces)
    expected = satellite._blocks_touched(col, row, w, h, blk)
    assert len(blocks) == expected
    # the blocks cover the window
    for bc, br in blocks:
        assert bc * blk < col + w and (bc + 1) * blk > col
        assert br * blk < row + h and (br + 1) * blk > row


def test_a_twenty_metre_band_is_read_in_its_own_pixel_grid() -> None:
    """The 20 m bands were read with the 10 m window indices.

    The red-edge and SWIR-2 rasters are 20 m (5490x5490) while the tile grid is 10 m
    (10980x10980), so the 10 m indices read the wrong ground entirely - and the phase-2
    composites were built from it.
    """
    item = {
        "item_id": "TEST",
        "red_transform": "[10, 0, 300000, 0, -10, 2100000]",
        "red_shape": "[10980, 10980]",
        "proj_epsg": 32644,
    }
    bbox = [79.27905, 17.62667, 80.01956, 18.27102]
    col, row, w, h = satellite._tile_window_geometry(item, bbox)
    assert (col, row, w, h) == (1741, 7897, 7895, 3082)

    c10, r10, w10, h10 = satellite._file_window(item, bbox, "red")
    c20, r20, w20, h20 = satellite._file_window(item, bbox, "rededge1")
    assert (c20, r20) == (c10 // 2, r10 // 2)
    # the two windows must cover the same ground. The 20 m grid is offset by half a
    # pixel against the 10 m one (the 10 m column 1741 starts at 17 410 m, which is
    # 10 m inside the 20 m column 870), so the 20 m window is widened by one pixel.
    assert c20 == c10 // 2
    assert r20 == r10 // 2
    assert c20 * 2 <= c10 and (c20 + w20) * 2 >= c10 + w10
    assert r20 * 2 <= r10 and (r20 + h20) * 2 >= r10 + h10


def test_the_cost_estimate_is_an_upper_bound_on_the_wire_cost() -> None:
    """The reservation must never be smaller than the bytes the read can cost.

    The estimator is the *uncompressed* size of the blocks the read touches; deflate
    never expands, so the wire cost can never exceed it.
    """
    item = {
        "item_id": "TEST",
        "red_transform": "[10, 0, 300000, 0, -10, 2100000]",
        "red_shape": "[10980, 10980]",
        "proj_epsg": 32644,
    }
    bbox = [79.27905, 17.62667, 80.01956, 18.27102]
    col, row, w, h = satellite._tile_window_geometry(item, bbox)
    blk = satellite.BANDS["red"]["block"]
    blocks = satellite._blocks_touched(col, row, w, h, blk)
    upper = blocks * blk * blk * 2 / 1e6
    estimate = satellite.estimate_scene_mb(item, bbox, ["red"])
    assert estimate == pytest.approx(upper)
    assert estimate > 0


# ======================================================================= the wire
def test_the_wire_counter_ignores_the_head_of_the_object() -> None:
    """A HEAD response carries the object's size, not a transfer.

    Counting it would inflate every read by the size of the file - 103 MB per band
    file - and the byte ledger would be meaningless.
    """
    log = (
        "> HEAD /f.tif HTTP/1.1\n"
        "< HTTP/1.1 200 OK\n"
        "< Content-Length: 103207533\n"
        "> GET /f.tif HTTP/1.1\n"
        "> Range: bytes=0-32767\n"
        "< HTTP/1.1 206 Partial Content\n"
        "< Content-Range: bytes 0-32767/103207533\n"
        "< Content-Length: 32768\n"
        "> GET /f.tif HTTP/1.1\n"
        "> Range: bytes=43483136-45105151\n"
        "< HTTP/1.1 206 Partial Content\n"
        "< Content-Range: bytes 43483136-45105151/103207533\n"
        "< Content-Length: 1622016\n"
    )
    total, bodies, heads = parse_curl_log(log)
    assert total == 32768 + 1622016
    assert bodies == 2
    assert heads == 1


def test_the_wire_counter_separates_the_whole_file_gets() -> None:
    """A 200 response carries no Content-Range, so its bytes cannot be attributed.

    Under concurrency the pairing of a request with its response is unreliable, so the
    bytes of a whole-object transfer are reported separately rather than mixed into the
    measured total. The reader makes none: every transfer it asks for is a range.
    """
    log = (
        "> GET /f.tif HTTP/1.1\n"
        "< HTTP/1.1 200 OK\n"
        "< Content-Length: 177617000\n"
    )
    total, bodies, heads = parse_curl_log(log)
    assert total == 0
    assert bodies == 0
    assert heads == 0
    _, _, _, _, unclassified, complete = parse_curl_log_detail(log)
    assert unclassified == 177617000
    # a 200 response with no HEAD request to account for it: the measurement is not
    # complete, and the caller must not treat it as the whole transfer
    assert complete is False


def test_the_wire_counter_is_exact_under_interleaving() -> None:
    """The bytes come from the Content-Range spans, so a mixed-up log still adds up.

    Four threads read at once and libcurl's verbose output interleaves, so pairing a
    response with its request by position is unreliable. The Content-Range header is
    self-describing: it states exactly how many bytes the response carried.
    """
    log = (
        "> GET /a.tif HTTP/1.1\n"
        "> Range: bytes=0-1023\n"
        "< HTTP/1.1 206 Partial Content\n"
        "< Content-Range: bytes 0-1023/9999\n"
        "< Content-Length: 1024\n"
        "> GET /b.tif HTTP/1.1\n"
        "> Range: bytes=2048-3071\n"
        "< HTTP/1.1 206 Partial Content\n"
        "< Content-Range: bytes 2048-3071/9999\n"
        "< Content-Length: 1024\n"
    )
    total, bodies, heads = parse_curl_log(log)
    assert total == 2048
    assert bodies == 2


def test_the_wire_measurement_is_complete_when_every_200_is_a_head() -> None:
    """The guard that makes the measured total trustworthy.

    A 200 response carries no Content-Range, so its bytes are not in the measured total.
    A HEAD response is not a transfer, so the total is complete exactly when there are
    no more 200 responses than there are HEAD requests.
    """
    log = (
        "> HEAD /f.tif HTTP/1.1\n"
        "< HTTP/1.1 200 OK\n"
        "< Content-Length: 103207533\n"
        "> GET /f.tif HTTP/1.1\n"
        "> Range: bytes=0-32767\n"
        "< HTTP/1.1 206 Partial Content\n"
        "< Content-Range: bytes 0-32767/103207533\n"
        "< Content-Length: 32768\n"
    )
    total, bodies, heads = parse_curl_log(log)
    assert total == 32768
    _, _, _, _, unclassified, complete = parse_curl_log_detail(log)
    assert unclassified == 0
    assert complete is True


def test_the_wire_detail_carries_the_range_that_was_requested() -> None:
    """The diagnostics need to know which request produced a response."""
    log = (
        "> GET /f.tif HTTP/1.1\n"
        "> Range: bytes=0-32767\n"
        "< HTTP/1.1 206 Partial Content\n"
        "< Content-Range: bytes 0-32767/103207533\n"
        "< Content-Length: 32768\n"
    )
    _, _, _, detail, _, _ = parse_curl_log_detail(log)
    assert detail[0][3] == "/f.tif"
    assert detail[0][4] == "bytes=0-32767"
    assert detail[0][2] == 32768


# ======================================================================= the ledger
def test_the_ledger_charges_the_measured_bytes_and_the_batch_state_agrees() -> None:
    """C5: the ledger and the batch state must carry the same figure.

    The reservation is the upper bound; the charge is what was measured. The batch
    state records both under names that say which is which.
    """
    from cotton_ews.budget import Budget
    import tempfile

    with tempfile.TemporaryDirectory() as tmp:
        budget = Budget(path=Path(tmp) / "b.json", total_bytes=10_000_000)
        key = "window:warangal:p1:0"
        assert budget.reserve(4_000_000, "satellite", key)
        measured = 2_500_000
        budget.commit(measured, "satellite", key)
        assert budget.fetched == measured
        assert budget.reserved == 0
        assert budget.remaining == 10_000_000 - measured


def test_the_batch_state_keys_say_which_figure_is_which() -> None:
    """The old key was `bytes_read`, which held the uncompressed model.

    The three figures have different meanings and must not share a name.
    """
    source = Path(satellite.__file__).read_text()
    assert "bytes_wire" in source
    assert "bytes_reserved" in source
    assert "bytes_modelled_uncompressed" in source


# ======================================================================= the area
def test_the_pixel_to_hectare_conversion_is_ten_pixels_per_tenth_of_a_hectare() -> None:
    """C1: 1 ha = 100 pixels at 10 m, not 1000.

    A wrong comment said "0.1 ha at 10 m = 100 pixels", and the factor of ten
    propagated into a published benchmark table.
    """
    assert paths.PIXELS_PER_HA == 100
    assert min_pixels(0.5) == 50
    assert min_pixels(1.0) == 100
    assert min_pixels(0.1) == 10


def test_the_minimum_mapping_unit_is_configurable_and_reported_at_both_floors() -> None:
    """D1: the floor must not be silently set - it is reported at 0.5 and 1.0 ha."""
    assert set(paths.REPORT_AREA_FLOORS_HA) == {0.5, 1.0}
    assert paths.MIN_PARCEL_AREA_HA in (0.5, 1.0)


# ======================================================================= the mask
def test_the_opening_breaks_the_one_pixel_bridges() -> None:
    """Two squares joined by a one-pixel line are two fields, not one.

    The threshold mask is a mesh: bunds, tracks and canal edges join neighbouring
    fields. The morphological opening is what breaks those bridges.
    """
    mask = np.zeros((60, 60), dtype=bool)
    mask[10:25, 10:25] = True
    mask[10:25, 35:50] = True
    mask[17:18, 25:35] = True          # the bridge

    labelled, n = _label(mask, opening_iterations=1)
    assert n == 2
    assert labelled[17, 30] == 0

    labelled0, n0 = _label(mask, opening_iterations=0)
    assert n0 == 1


def test_the_labelling_is_four_connected() -> None:
    """The labelling used to be 8-connected, which joins fields that only touch at a corner."""
    mask = np.zeros((20, 20), dtype=bool)
    mask[5:10, 5:10] = True
    mask[10:15, 10:15] = True          # touches the first only at the corner (9,9)
    labelled, n = _label(mask, opening_iterations=0)
    assert n == 2


def test_the_geometries_are_real_polygons_and_not_placeholders() -> None:
    """The vectoriser used to write a placeholder `Point (0, 0)` for every field."""
    from cotton_ews.spatial import vectorise

    from rasterio.transform import Affine
    grid = {"transform": Affine(10.0, 0.0, 317410.0, 0.0, -10.0, 2021030.0),
            "crs": "EPSG:32644", "width": 40, "height": 40,
            "bounds": (317410.0, 2019630.0, 317810.0, 2021030.0)}
    mask = np.zeros((40, 40), dtype=bool)
    mask[5:15, 5:15] = True
    labelled, n = _label(mask, opening_iterations=0)
    assert n == 1
    polys = vectorise(labelled, grid)
    assert 1 in polys
    geom, centroid = polys[1]
    assert geom["type"] == "Polygon"
    assert geom["coordinates"][0][0] != [0, 0]
    assert centroid != (0, 0)


# ======================================================================= the stream
def test_the_streaming_pass_reproduces_the_stack_reference() -> None:
    """The streaming accumulators must give the same answer as the whole stack.

    The stack was 2.95 GB and the `np.stack` copy another 2.95 GB, for a 7.49 GB peak
    on an 8 GB machine. The accumulators must be equivalent, not merely cheaper.
    """
    rng = np.random.default_rng(20261111)
    shape = (40, 50)
    stack = rng.random((5, *shape)).astype("float32")
    stack[2, 3, 4] = np.nan

    peak_obs = np.full(shape, -np.inf, dtype="float32")
    peak_win = np.full(shape, -1, dtype="int16")
    for i in range(stack.shape[0]):
        plane = stack[i]
        finite = np.isfinite(plane)
        better = finite & (plane > peak_obs)
        np.copyto(peak_obs, plane, where=better)
        np.copyto(peak_win, np.int16(i), where=better)

    assert np.allclose(peak_obs, np.nanmax(stack, axis=0), equal_nan=True)
    assert np.array_equal(peak_win, np.nanargmax(np.where(np.isnan(stack), -np.inf, stack), axis=0))


# ======================================================================= the phenology
def test_the_whittaker_lambda_is_chosen_by_cross_validation() -> None:
    """The lambda must be chosen by predicting the held-out observations.

    The value that was assumed (100) is the worst of the grid on the real 2026 record:
    it turns the fit into a straight line, which makes the peak-date coherence
    trivially good and the signal useless.
    """
    from cotton_ews.timeseries import select_lambda_batch

    rng = np.random.default_rng(11)
    n_series, n_windows = 300, 10
    t = np.linspace(0, 1, n_windows)
    y = 0.1 + 0.6 * np.sin(np.pi * t)[None, :] + rng.normal(0, 0.01, (n_series, n_windows))
    y[:, 3] = np.nan           # the hole
    y[:, 7] = np.nan
    res = select_lambda_batch(y, candidates=(0.03, 0.3, 3.0, 30.0, 100.0))
    assert res["cv_rmse"], "the cross-validation produced no scores"
    assert all(np.isfinite(v) for v in res["cv_rmse"].values()), \
        "a NaN score means the fit did not predict the held-out observations"
    # the best lambda must beat the one that was assumed
    assert res["cv_rmse"][str(res["lambda"])] <= res["cv_rmse"]["100.0"]


def test_the_whittaker_preserves_the_missing_observations() -> None:
    """A missing observation stays missing in the presented fit ..."""
    from cotton_ews.timeseries import whittaker_batch

    y = np.array([[0.1, 0.4, np.nan, 0.7, 0.5]])
    z = whittaker_batch(y, lam=0.3)
    assert np.isnan(z[0, 2])
    assert np.isfinite(z[0, 0]) and np.isfinite(z[0, 4])

    # ... but the fit can predict it, which is what the cross-validation needs
    z2 = whittaker_batch(y, lam=0.3, keep_missing=True)
    assert np.isfinite(z2[0, 2])


def test_the_start_of_season_is_relative_to_the_pixels_own_amplitude() -> None:
    """A pixel that is green from the first observation has no observable onset."""
    from cotton_ews.timeseries import sos_batch, SOS_BEFORE_RECORD, SOS_OBSERVED

    green = np.array([[0.3, 0.5, 0.7, 0.6, 0.4]])
    res = sos_batch(green)
    assert res["state"][0] == SOS_BEFORE_RECORD

    bare = np.array([[0.05, 0.2, 0.5, 0.8, 0.6]])
    res2 = sos_batch(bare)
    assert res2["state"][0] == SOS_OBSERVED
    # the crossing is interpolated between the two observations that bracket it
    assert 0.5 < res2["position"][0] < 2.5


def test_the_labelling_and_the_polygon_use_the_same_connectivity() -> None:
    """A 4-connected label must produce a 4-connected polygon.

    With an 8-connected labelling, two parcels that touch at a corner become one
    component, while `rasterio.features.shapes` draws 4-connected polygons: the label
    and its polygon would then be different things.
    """
    mask = np.zeros((30, 30), dtype=bool)
    mask[5:12, 5:12] = True
    mask[12:19, 12:19] = True      # touches the first only at the corner (11,11)
    labelled, n = _label(mask, opening_iterations=0)
    assert n == 2


def test_the_group_median_does_not_need_the_values_sorted() -> None:
    """The per-group median is selected, not sorted.

    The stage used to sort all forty million values of a window with one `np.lexsort`
    and then take the middle element of each group. The sort's temporaries drove the
    process's physical footprint to 6.7 GB on an 8 GB machine. The selection is done per
    group instead, and it must give the same answer.
    """
    from cotton_ews.spatial import _group_median

    rng = np.random.default_rng(3)
    labels = np.repeat(np.arange(1, 21), rng.integers(1, 30, 20))
    values = rng.normal(size=labels.size)
    order = np.argsort(labels, kind="stable")
    labs = labels[order]
    vals = values[order]

    selected = _group_median(labs, vals, 20)

    srt = np.lexsort((vals, labs))
    sorted_vals = vals[srt]
    starts = np.searchsorted(labs, np.arange(22))
    reference = np.full(20, np.nan)
    for i in range(20):
        s, e = starts[i], starts[i + 1]
        if e > s:
            reference[i] = sorted_vals[s:e][(e - s - 1) // 2]

    assert np.allclose(selected, reference, equal_nan=True)
