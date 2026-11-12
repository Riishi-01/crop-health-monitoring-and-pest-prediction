"""Compact the composite files.

A composite used to be the **median of the raw DNs**, so the median was an integer and the
bands could be stored as ``uint16`` (exact, lossless) instead of ``float32``.

That is no longer true: the reader now applies the catalogue's radiometric rule itself
([ADR-0013]), so the composites hold the **scaled reflectance** as float32. The
quantisation to uint16 would then be lossy at the 1e-4 level, and it would rename the
arrays in a way the readers do not understand.

So the compaction now **refuses** to touch a file it cannot compact losslessly, and says
so. The disk is not the binding constraint - the repaired pipeline's raw layer is 12 GB
against 48 GB free - so the honest answer is that the compaction is not needed, not that
it was quietly made to work.
"""

from __future__ import annotations

import argparse
from pathlib import Path

import numpy as np

from .paths import COMPOSITE_DIR


def compact_file(path: Path) -> tuple[int, int, str]:
    """Rewrite one composite in the compact form.

    Returns ``(before, after, note)``. The note is empty when the file was compacted and
    says why when it was not.
    """
    before = path.stat().st_size
    z = np.load(path)
    arrays = {}
    for key in z.files:
        if key.startswith("band_"):
            arr = z[key]
            finite = arr[np.isfinite(arr)]
            integral = bool(finite.size) and bool(np.all(np.mod(finite, 1.0) == 0))
            if arr.dtype == np.float32 and integral:
                # the raw DNs: the median is an integer, so uint16 is exact
                out = np.zeros(arr.shape, dtype=np.uint16)
                out[np.isfinite(arr)] = np.clip(arr[np.isfinite(arr)], 0, 65535).astype(np.uint16)
                arrays[key] = out
            else:
                # the scaled reflectance: the quantisation would be lossy
                return before, before, ("the bands are not raw DNs - they hold the "
                                        "scaled reflectance, so the uint16 form would "
                                        "be lossy and the file was left alone")
        else:
            arrays[key] = z[key]
    np.savez_compressed(path, **arrays)
    return before, path.stat().st_size, ""


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog="cotton-ews-compact")
    p.add_argument("--district", default="warangal")
    args = p.parse_args(argv)
    total_before = total_after = 0
    skipped = 0
    files = sorted((COMPOSITE_DIR / args.district).glob("w*.npz"))
    for f in files:
        b, a, note = compact_file(f)
        total_before += b
        total_after += a
        if note:
            skipped += 1
            print(f"  {f.name}: {b/1e6:8.1f} MB - not compacted: {note}")
        else:
            print(f"  {f.name}: {b/1e6:8.1f} MB -> {a/1e6:8.1f} MB")
    print(f"{len(files)} files: {total_before/1e6:.1f} MB -> {total_after/1e6:.1f} MB"
          + (f" ({skipped} left alone)" if skipped else ""))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
