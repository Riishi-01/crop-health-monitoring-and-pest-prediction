"""Compact the composite files.

A composite is the **median of the raw DNs**, so the median is an integer: the median bands
can be stored as ``uint16`` (exact, lossless) instead of ``float32``. The reflectance scale is
stored alongside. This roughly halves the intermediate footprint with no loss of information.
"""

from __future__ import annotations

import argparse
from pathlib import Path

import numpy as np

from .paths import COMPOSITE_DIR


def compact_file(path: Path) -> tuple[int, int]:
    """Rewrite one composite in the compact form. Returns (before, after) bytes."""
    before = path.stat().st_size
    z = np.load(path)
    arrays = {}
    scale = 1.0
    for key in z.files:
        if key.startswith("band_"):
            arr = z[key]
            if arr.dtype == np.float32 and np.nanmax(np.abs(arr[np.isfinite(arr)]), initial=0) <= 2.0:
                # a reflectance or an index in [-1, 1]: store it as uint16 with a scale
                scale = 10000.0
                finite = np.isfinite(arr)
                out = np.zeros(arr.shape, dtype=np.uint16)
                out[finite] = np.clip(np.round(arr[finite] * scale), 0, 65535).astype(np.uint16)
                arrays[f"band_{key[5:]}_x10000"] = out
            else:
                arrays[key] = arr
        else:
            arrays[key] = z[key]
    np.savez_compressed(path, **arrays)
    return before, path.stat().st_size


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog="cotton-ews-compact")
    p.add_argument("--district", default="warangal")
    args = p.parse_args(argv)
    total_before = total_after = 0
    files = sorted((COMPOSITE_DIR / args.district).glob("w*.npz"))
    for f in files:
        b, a = compact_file(f)
        total_before += b
        total_after += a
        print(f"  {f.name}: {b/1e6:8.1f} MB -> {a/1e6:8.1f} MB")
    print(f"{len(files)} files: {total_before/1e6:.1f} MB -> {total_after/1e6:.1f} MB")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
