"""RAM headroom: refuse to start a stage that would thrash swap.

**Why this exists.** The analysis stage allocated 7.49 GB on an 8 GB machine - two copies
of the 2.95 GB temporal stack plus 1.61 GB of accumulators - while the OS, the browser
and the agent's own server were already resident. The kernel paged it out: 6.2 GB of swap
in use and 33 million swapouts. The result was not "slow progress"; it was the machine
thrashing, and it was invisible because nobody measured the peak before starting a
five-minute job.

The rule this module enforces is simple: **a stage declares its projected peak, and the
stage does not start if the machine cannot hold it.** A refused stage is a clear error
message; a thrashing stage is a mystery.

The projected peaks are declared in :data:`PROJECTED_PEAK` and are asserted by the test
suite, so re-introducing the full ``np.stack`` copy fails the tests rather than the
machine.
"""

from __future__ import annotations

import os
import re
import subprocess
import sys

GIB = 1024 ** 3

#: The projected resident set of each stage, in bytes.
#:
#: * ``composite`` - 9 reader workers, each holding a chunk per band, plus the median
#:   stack of one chunk. Measured: 3.15 GB at 9 workers.
#: * ``spatial`` - one window plane (227 MB) plus the accumulators (~1.1 GB) and the
#:   phenology band (the Whittaker fit of 256 rows of the cube, in float64). **Measured
#:   on the repaired pipeline: 2.39 GB** (`/usr/bin/time -l` on the 2026-11-12 run), so
#:   the declaration is raised from 2.0 GB to the measured value - a declaration that is
#:   lower than the measurement is not a declaration.
#: * ``publish`` - the geometry payload in memory.
PROJECTED_PEAK = {
    "composite": int(3.4 * GIB),
    "spatial": int(2.4 * GIB),
    "publish": int(0.6 * GIB),
}

#: The safety factor applied to the projected peak before comparing it with the free RAM.
SAFETY = 1.15


def total_bytes() -> int:
    """The machine's physical memory."""
    try:
        if sys.platform == "darwin":
            out = subprocess.run(["sysctl", "-n", "hw.memsize"], capture_output=True,
                                 text=True, timeout=10).stdout.strip()
            return int(out)
        return os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES")
    except Exception:
        return 0


def swap_used_bytes() -> int:
    """The swap currently in use - a sign that the machine is already under pressure."""
    try:
        if sys.platform == "darwin":
            # "vm.swapusage: total = 7168.00M  used = 6131.50M  free = 1036.50M  (encrypted)"
            out = subprocess.run(["sysctl", "vm.swapusage"], capture_output=True,
                                 text=True, timeout=10).stdout
            m = re.search(r"used\s*=\s*([\d.]+)M", out)
            return int(float(m.group(1)) * 1024 * 1024) if m else 0
        total = free = 0
        with open("/proc/meminfo") as fh:
            for line in fh:
                if line.startswith("SwapTotal:"):
                    total = int(line.split()[1]) * 1024
                elif line.startswith("SwapFree:"):
                    free = int(line.split()[1]) * 1024
        return max(0, total - free)
    except Exception:
        return 0


def available_bytes() -> int:
    """The RAM actually available to this process.

    On macOS the useful number is not the free-page count: the compressor holds most of
    the reclaimable memory, and ``vm_stat`` reports only a few thousand genuinely free
    pages. The OS's own answer - ``memory_pressure -Q``'s "system-wide memory free
    percentage" - is the number to use, with a ``vm_stat`` fallback.
    """
    total = total_bytes()
    if total <= 0:
        return 0
    if sys.platform == "darwin":
        try:
            out = subprocess.run(["memory_pressure", "-Q"], capture_output=True,
                                 text=True, timeout=15).stdout
            m = re.search(r"memory free percentage:\s*(\d+)%", out)
            if m:
                return int(total * int(m.group(1)) / 100)
        except Exception:
            pass
        try:
            out = subprocess.run(["vm_stat"], capture_output=True, text=True,
                                 timeout=10).stdout
            page = 16384
            m = re.search(r"page size of (\d+) bytes", out)
            if m:
                page = int(m.group(1))
            free = speculative = purgeable = 0
            for line in out.splitlines():
                if line.startswith("Pages free"):
                    free = int(line.split(":")[1].strip().rstrip("."))
                elif line.startswith("Pages speculative"):
                    speculative = int(line.split(":")[1].strip().rstrip("."))
                elif line.startswith("Pages purgeable"):
                    purgeable = int(line.split(":")[1].strip().rstrip("."))
            return (free + speculative + purgeable) * page
        except Exception:
            pass
    try:
        with open("/proc/meminfo") as fh:
            for line in fh:
                if line.startswith("MemAvailable:"):
                    return int(line.split()[1]) * 1024
    except Exception:
        pass
    return total


def projected_peak_bytes(stage: str) -> int:
    """The worst-case resident set of a stage, from its declared working set."""
    return PROJECTED_PEAK.get(stage, int(1.0 * GIB))


def describe(stage: str) -> str:
    """A one-line description of a stage's memory situation."""
    need = projected_peak_bytes(stage) * SAFETY
    have = available_bytes()
    swap = swap_used_bytes()
    return (f"{stage}: projected peak {projected_peak_bytes(stage)/GIB:.2f} GiB "
            f"(need {need/GIB:.2f} GiB with the safety factor), "
            f"available {have/GIB:.2f} GiB, swap in use {swap/GIB:.2f} GiB")


def require_headroom(stage: str, safety: float = SAFETY, force: bool = False) -> None:
    """Refuse to start a stage that would thrash swap.

    Raises :class:`SystemExit` with an actionable message. ``force=True`` overrides the
    check - it exists so that an operator can run a stage on a machine they know is
    adequate, and it is never set by the pipeline itself.
    """
    if force:
        return
    need = projected_peak_bytes(stage) * safety
    have = available_bytes()
    if have <= 0:
        # the machine would not tell us; do not block the run on a missing number
        return
    if need > have:
        raise SystemExit(
            f"refusing to start '{stage}': it needs about {need/GIB:.1f} GB but only "
            f"{have/GIB:.1f} GB is available.\n"
            f"Exceeding RAM causes swap thrash, not slow progress. "
            f"Free some memory, lower the stage's projected peak, or re-run with "
            f"--force-memory to override."
        )
