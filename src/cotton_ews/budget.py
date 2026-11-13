"""Byte budget — the mechanical enforcement of G1's 6 GB cap.

Every network read in this project is reserved against this ledger *before* it happens.
A read that would exceed the cap is refused, not truncated and not silently allowed.

The ledger is persistent (`data/state/budget.json`) so that an interrupted run knows what it
has already spent, and so that a reader can audit the split between categories.
"""

from __future__ import annotations

import json
import os
import threading
from dataclasses import dataclass, field
from pathlib import Path

GIB = 1024**3
MIB = 1024**2

#: The hard cap for the whole goal, in bytes. Overridable with ``COTTON_BUDGET_BYTES``.
#:
#: **Raised on 2026-11-13 (the author's decision, option C1)** from the original
#: 12 GiB. Warangal consumed 10.28 GiB of imagery (both phases); the five remaining
#: tiered districts cost about 2.7 GiB each at the same two-phase acquisition, so 12
#: GiB could not hold them (10.68 used + 13.5 needed > 12). The new cap is 26 GiB —
#: 24.2 GiB of need plus headroom for the re-requests a resumed run makes. Nothing
#: was deleted: the ledger records what was spent, and the spent bytes stay spent.
#:
#: **Raised again the same day, 26 -> 56 GiB, on the measured plans.** The 2.7 GiB
#: per district above was the stale estimate; the batch plans built from the live
#: scene indexes measure the true reservations (the ledger charges the reservation,
#: the uncompressed upper bound): karimnagar 3.84, mahabubnagar 6.44, adilabad 7.92,
#: khammam 8.83, wardha 13.36 = **40.39 GiB**, on top of the 10.28 GiB Warangal
#: already charged - 50.67 GiB of satellite, plus the 0.8 GiB the advisory and
#: auxiliary categories are allocated and headroom for re-reads a resumed run makes.
#: The cap history in ``data/state/budget.json`` records both raises.
DEFAULT_TOTAL_BYTES = 56 * GIB

#: Per-category ceilings. The satellite imagery category is the interesting one: the
#: allocation there is deliberately smaller than the budget so that the advisory corpus
#: and the auxiliary layers always fit, and so that a little headroom remains.
#:
#: The imagery ceiling tracks the cap: the cap minus the 0.5 + 0.3 GiB the other two
#: categories are allocated. When the cap was 12 GiB this was 11.7 GiB; the raises took
#: it to 25.2 and then 55.2 GiB. The **global cap is still enforced mechanically** —
#: only its value changed.
DEFAULT_CATEGORY_LIMITS = {
    "advisories": 0.5 * GIB,
    "satellite": 55.2 * GIB,
    "auxiliary": 0.3 * GIB,
}


def _env_total_bytes() -> int:
    """The cap may be overridden by the environment (and is recorded in the ledger)."""
    raw = os.environ.get("COTTON_BUDGET_BYTES")
    if raw:
        try:
            return int(raw)
        except ValueError:
            pass
    return DEFAULT_TOTAL_BYTES


def _utcnow() -> str:
    from .paths import utcnow
    return utcnow()


@dataclass
class Budget:
    """A persistent byte ledger.

    Parameters
    ----------
    path:
        Where the ledger lives. Created on first use.
    total_bytes:
        The hard cap across all categories.
    category_limits:
        Per-category ceilings. A category with no entry is unbounded (but still bounded by
        the global total).
    """

    path: Path
    total_bytes: int = DEFAULT_TOTAL_BYTES
    category_limits: dict[str, int] = field(default_factory=lambda: dict(DEFAULT_CATEGORY_LIMITS))
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    def __post_init__(self) -> None:
        self.path = Path(self.path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        if not self.path.exists():
            self._state = {"total_bytes": self.total_bytes, "categories": {}, "reserved": {}}
            self._save()
        else:
            self._state = self._read()
            self._state.setdefault("categories", {})
            self._state.setdefault("reserved", {})
            # the cap may have been raised between runs; always honour the current one,
            # and record the change in the ledger so the raise is auditable, not silent
            previous = int(self._state.get("total_bytes") or 0)
            if previous and previous != self.total_bytes:
                history = self._state.setdefault("cap_history", [])
                history.append({"from_bytes": previous, "to_bytes": self.total_bytes,
                                "when": _utcnow()})
            self._state["total_bytes"] = self.total_bytes
            self._save()

    # ------------------------------------------------------------------ persistence
    def _read(self) -> dict:
        try:
            return json.loads(self.path.read_text())
        except (OSError, json.JSONDecodeError):
            return {"total_bytes": self.total_bytes, "categories": {}, "reserved": {}}

    def _write(self, state: dict) -> None:
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(state, indent=2, sort_keys=True))
        tmp.replace(self.path)

    def _save(self) -> None:
        self._write(self._state)

    # ------------------------------------------------------------------ queries
    @property
    def fetched(self) -> int:
        """Bytes actually received and committed."""
        return int(sum(int(v.get("bytes", 0)) for v in self._state["categories"].values()))

    @property
    def reserved(self) -> int:
        """Bytes promised to in-flight reads."""
        total = 0
        for per_category in self._state["reserved"].values():
            total += int(sum(int(v) for v in per_category.values()))
        return total

    @property
    def used(self) -> int:
        return self.fetched + self.reserved

    @property
    def remaining(self) -> int:
        return max(0, self.total_bytes - self.used)

    def category_used(self, category: str) -> int:
        """Committed **plus** reserved bytes in a category."""
        committed = int(self._state["categories"].get(category, {}).get("bytes", 0))
        reserved = int(sum(int(v) for v in self._state["reserved"].get(category, {}).values()))
        return committed + reserved

    def category_remaining(self, category: str) -> int:
        limit = self.category_limits.get(category)
        if limit is None:
            return max(0, self.total_bytes - self.used)
        return max(0, limit - self.category_used(category))

    # ------------------------------------------------------------------ the gate
    def check(self, nbytes: int, category: str) -> tuple[bool, str]:
        """Would a read of ``nbytes`` fit?

        Returns ``(ok, reason)``. ``reason`` is empty when the read fits, and otherwise
        explains precisely which limit stopped it. **Reserved bytes count against the
        category limit**, so two concurrent reads cannot jointly overrun it.
        """
        if nbytes < 0:
            return False, "negative size"
        if self.remaining < nbytes:
            return False, (
                f"global budget: need {nbytes} B, {self.remaining} B remain "
                f"of {self.total_bytes} B"
            )
        limit = self.category_limits.get(category)
        if limit is not None and self.category_used(category) + nbytes > limit:
            return False, (
                f"category '{category}' budget: need {nbytes} B, "
                f"{self.category_remaining(category)} B remain of {limit} B"
            )
        return True, ""

    def reserve(self, nbytes: int, category: str, key: str) -> bool:
        """Reserve ``nbytes`` for an in-flight read. Returns False if it does not fit."""
        with self._lock:
            ok, _ = self.check(nbytes, category)
            if not ok:
                return False
            slot = self._state["reserved"].setdefault(category, {})
            slot[key] = int(slot.get(key, 0)) + int(nbytes)
            self._save()
            return True

    def commit(self, nbytes: int, category: str, key: str | None = None) -> None:
        """Record bytes actually received, releasing the reservation."""
        with self._lock:
            reserved = 0
            if key is not None:
                reserved = int(self._state["reserved"].get(category, {}).pop(key, 0))
            # never charge more than was reserved; never charge less than zero
            charged = max(0, min(int(nbytes), reserved)) if reserved else max(0, int(nbytes))
            entry = self._state["categories"].setdefault(category, {"bytes": 0, "files": 0})
            entry["bytes"] = int(entry["bytes"]) + charged
            entry["files"] = int(entry["files"]) + 1
            self._save()

    def release(self, key: str, category: str | None = None) -> None:
        """Release a reservation without charging it (a failed or skipped read)."""
        with self._lock:
            if category is not None:
                self._state["reserved"].get(category, {}).pop(key, None)
            else:
                for per_category in self._state["reserved"].values():
                    per_category.pop(key, None)
            self._save()

    # ------------------------------------------------------------------ reporting
    def report(self) -> dict:
        return {
            "total_bytes": self.total_bytes,
            "used_bytes": self.used,
            "fetched_bytes": self.fetched,
            "reserved_bytes": self.reserved,
            "remaining_bytes": self.remaining,
            "used_gib": round(self.used / GIB, 3),
            "remaining_gib": round(self.remaining / GIB, 3),
            "categories": {
                name: {
                    "bytes": int(entry.get("bytes", 0)),
                    "gib": round(int(entry.get("bytes", 0)) / GIB, 3),
                    "files": int(entry.get("files", 0)),
                    "limit_gib": (
                        round(self.category_limits[name] / GIB, 3) if name in self.category_limits else None
                    ),
                }
                for name, entry in sorted(self._state["categories"].items())
            },
        }


def default_budget(root: Path | str = ".") -> Budget:
    """The budget for this repository, at the path the Makefile expects."""
    return Budget(path=Path(root) / "data" / "state" / "budget.json",
                  total_bytes=_env_total_bytes())


if __name__ == "__main__":  # pragma: no cover - a tiny CLI for manual inspection
    import json as _json
    import sys

    root = sys.argv[1] if len(sys.argv) > 1 else "."
    print(_json.dumps(default_budget(root).report(), indent=2))
