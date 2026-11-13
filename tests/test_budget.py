"""The byte ledger is the goal's hard constraint, so it gets a test that proves it refuses."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from cotton_ews.budget import DEFAULT_TOTAL_BYTES, Budget


@pytest.fixture()
def budget(tmp_path: Path) -> Budget:
    return Budget(path=tmp_path / "budget.json", total_bytes=1000,
                  category_limits={"satellite": 600, "advisories": 300})


def test_a_read_that_fits_is_allowed(budget: Budget) -> None:
    ok, reason = budget.check(500, "satellite")
    assert ok and reason == ""


def test_the_global_cap_is_enforced(budget: Budget) -> None:
    ok, reason = budget.check(1001, "satellite")
    assert not ok
    assert "global budget" in reason


def test_the_category_cap_is_enforced(budget: Budget) -> None:
    ok, reason = budget.check(601, "satellite")
    assert not ok
    assert "category 'satellite'" in reason


def test_reserved_bytes_count_against_the_category_cap(budget: Budget) -> None:
    """The bug this guards: two concurrent reads must not jointly overrun a category."""
    assert budget.reserve(500, "satellite", "k1")
    ok, reason = budget.check(200, "satellite")
    assert not ok, "a reservation must count against the category limit"
    assert "satellite" in reason


def test_reserved_bytes_count_against_the_global_cap(budget: Budget) -> None:
    assert budget.reserve(500, "satellite", "k1")
    ok, reason = budget.check(600, "advisories")
    assert not ok
    assert "global budget" in reason


def test_a_refused_read_costs_nothing(budget: Budget) -> None:
    before = budget.used
    assert not budget.reserve(5000, "satellite", "big")
    assert budget.used == before


def test_commit_moves_the_reservation_into_the_spent_total(budget: Budget) -> None:
    assert budget.reserve(500, "satellite", "k1")
    assert budget.reserved == 500
    budget.commit(500, "satellite", "k1")
    assert budget.reserved == 0
    assert budget.fetched == 500
    assert budget.used == 500


def test_commit_never_charges_more_than_was_reserved(budget: Budget) -> None:
    """A server that sends more than advertised must not blow the cap."""
    assert budget.reserve(500, "satellite", "k1")
    budget.commit(9000, "satellite", "k1")
    assert budget.fetched == 500


def test_release_returns_the_reservation(budget: Budget) -> None:
    assert budget.reserve(500, "satellite", "k1")
    budget.release("k1", "satellite")
    assert budget.reserved == 0
    assert budget.fetched == 0


def test_the_ledger_is_persistent_across_instances(tmp_path: Path) -> None:
    path = tmp_path / "budget.json"
    first = Budget(path=path, total_bytes=1000, category_limits={"satellite": 600})
    assert first.reserve(400, "satellite", "k1")
    first.commit(400, "satellite", "k1")
    second = Budget(path=path, total_bytes=1000, category_limits={"satellite": 600})
    assert second.fetched == 400
    assert second.remaining == 600


def test_the_default_cap_is_twenty_two_gib() -> None:
    """The cap's 2026-11-13 history: 12 -> 26 -> 56 -> 22 GiB, all in one day.

    The author first took option C1 (raise the cap, acquire the five remaining
    districts): 26 GiB on a stale estimate, 56 GiB once the measured batch plans put
    the need at 40.39 GiB. The acquisition charged 9.60 GiB (karimnagar complete,
    mahabubnagar phase 1 complete and part of phase 2) before the author stopped it —
    **the AOI is Warangal only**. The cap is now 22 GiB: the 20.55 GiB actually spent
    plus the ~1.4 GiB of incidental headroom the original cap carried, so the
    mechanical enforcement itself refuses any further other-district read. The spent
    bytes stay spent — the downloads really happened. This test exists so every value
    the cap has held is deliberate and recorded.
    """
    assert DEFAULT_TOTAL_BYTES == 22 * 1024**3


def test_the_real_ledger_reports_its_categories(tmp_path: Path) -> None:
    b = Budget(path=tmp_path / "budget.json")
    report = b.report()
    assert report["total_bytes"] == 22 * 1024**3
    assert "satellite" in report["categories"] or report["categories"] == {}
    assert json.dumps(report)  # serialisable


def test_a_raised_cap_is_recorded_in_the_ledger(tmp_path: Path) -> None:
    """Raising the cap between runs is a decision, not a silent change.

    The ledger is the audit trail of what was spent; a cap change that leaves no
    trace in it could not be distinguished from an accident.
    """
    path = tmp_path / "budget.json"
    first = Budget(path=path, total_bytes=1000)
    first.commit(400, "satellite", "k1")
    second = Budget(path=path, total_bytes=2000)
    history = second._state.get("cap_history") or []
    assert len(history) == 1, "the cap raise left no trace in the ledger"
    assert history[0]["from_bytes"] == 1000 and history[0]["to_bytes"] == 2000
    assert history[0]["when"]
    # the spent bytes survive the raise — nothing is deleted or rebased
    assert second.fetched == 400
    # and a second load records no further change
    third = Budget(path=path, total_bytes=2000)
    assert len(third._state.get("cap_history") or []) == 1
