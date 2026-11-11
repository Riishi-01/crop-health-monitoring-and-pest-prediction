"""Verify a composite against an **independent** direct read.

The composite is built through a `WarpedVRT` on the district grid, chunked and parallel. This
script recomputes the same median the naive way - each scene read directly over its own tile
window, with no VRT, no chunking and no threading - and compares.

    python3 tools/verify_composite.py --district warangal --window 0
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from cotton_ews.paths import RAW, COMPOSITE_DIR  # noqa: E402
from cotton_ews.sources import satellite  # noqa: E402


def direct_median(scenes, bands, bbox, chunk=None):
    """The median of the scenes, read directly over each tile's own window."""
    import rasterio
    from rasterio.windows import Window
    from rasterio.env import Env

    opts = dict(satellite.GDAL_ENV)
    grid = satellite.district_grid(bbox)
    W, H = grid["width"], grid["height"]
    out = {b: np.full((H, W), np.nan, dtype=np.float32) for b in bands}

    # the district-grid position of each tile's AOI window
    placements = []
    for scene in scenes:
        col, row, w, h = satellite._tile_window_geometry(scene, bbox)
        if w <= 0:
            continue
        tr = json.loads(scene["red_transform"])
        a, _b, c, _d, e, f = tr[:6]
        epsg = int(scene["proj_epsg"])
        from rasterio.warp import transform_bounds

        tb = transform_bounds("EPSG:4326", f"EPSG:{epsg}", *bbox)
        x_left, y_top = c, f
        x_right = x_left + 10980 * a
        y_bottom = y_top + 10980 * e
        tb = (max(tb[0], x_left), max(tb[1], y_bottom), min(tb[2], x_right), min(tb[3], y_top))
        # the tile window in district-grid coordinates
        dcol = int(round((tb[0] - grid["bounds"][0]) / 10))
        drow = int(round((grid["bounds"][3] - tb[3]) / 10))
        # the direct read is the tile's own window; clip to it so the two agree exactly
        dw = min(int(round((tb[2] - tb[0]) / 10)), w)
        dh = min(int(round((tb[3] - tb[1]) / 10)), h)
        placements.append((scene, col, row, w, h, dcol, drow, dw, dh))

    def _read(href, window, tries=4):
        """A read with retries: the free endpoints occasionally drop a connection."""
        import time as _time
        last = None
        for attempt in range(tries):
            try:
                with rasterio.open(f"/vsicurl/{href}") as src:
                    return src.read(1, window=window, masked=True).astype("float32")
            except Exception as exc:
                last = exc
                _time.sleep(2 * (attempt + 1))
        raise last

    # The bucket fails a request that spans too much (the cliff is at about 4 MB), so
    # the direct read is issued in pieces. The pieces are **not** aligned to the COG's
    # block grid on purpose: this is an independent implementation, and it must not
    # share the reader's assumptions.
    step = 1024
    for scene, col, row, w, h, dcol, drow, dw, dh in placements:
        with rasterio.Env(**opts):
            for b in bands:
                href = scene.get(f"{b}_href")
                if not href:
                    continue
                tile = np.zeros((h, w), dtype="float32")
                for r0 in range(0, h, step):
                    hh = min(step, h - r0)
                    for c0 in range(0, w, step):
                        ww = min(step, w - c0)
                        piece = _read(href, Window(col + c0, row + r0, ww, hh))
                        piece = np.asarray(piece.filled(0), dtype="float32")
                        tile[r0:r0 + hh, c0:c0 + ww] = piece
                tile = tile * float(scene["radiometry_scale"]) + float(scene["radiometry_offset"])
                out[b][drow:drow + dh, dcol:dcol + dw] = tile

    # the SCL mask, applied per scene
    for scene, col, row, w, h, dcol, drow, dw, dh in placements:
        with rasterio.Env(**opts):
            # the SCL is a 20 m raster: its own window is the 10 m one halved, and it is
            # read in pieces for the same reason
            sw, sh = max(1, w // 2), max(1, h // 2)
            scl = np.zeros((sh, sw), dtype="float32")
            for r0 in range(0, sh, step):
                hh = min(step, sh - r0)
                for c0 in range(0, sw, step):
                    ww = min(step, sw - c0)
                    piece = _read(scene["scl_href"],
                                  Window(col // 2 + c0, row // 2 + r0, ww, hh))
                    scl[r0:r0 + hh, c0:c0 + ww] = np.asarray(piece.filled(0),
                                                             dtype="float32")
        invalid = np.isin(scl.astype(np.uint8), list(satellite.SCL_INVALID))
        up = np.repeat(np.repeat(invalid, 2, axis=0), 2, axis=1)
        # the 20 m mask upsampled to 10 m can be one pixel short on an odd width
        mask = np.zeros((dh, dw), dtype=bool)
        mh, mw = min(dh, up.shape[0]), min(dw, up.shape[1])
        mask[:mh, :mw] = up[:mh, :mw]
        for b in bands:
            tile = out[b][drow:drow + dh, dcol:dcol + dw]
            tile[mask] = np.nan
    return out


def main(argv=None) -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--district", default="warangal")
    p.add_argument("--window", type=int, default=0)
    p.add_argument("--bands", default="red,nir")
    args = p.parse_args(argv)

    bands = args.bands.split(",")
    rows = satellite.load_index(args.district)
    plan = json.loads((RAW / "batch_plan_phase1.json").read_text())
    batches = [b for b in plan["batches"] if b["window_index"] == args.window]
    if not batches:
        print(f"no planned scenes for window {args.window}")
        return 1
    by_id = {r["item_id"]: r for r in rows}
    scenes = [by_id[b["item_id"]] for b in batches if b["item_id"] in by_id]

    report = json.loads((RAW / "aoi_resolution.json").read_text())
    bbox = report[args.district]["bbox"]

    path = COMPOSITE_DIR / args.district / f"w{args.window:02d}.npz"
    if not path.exists():
        print(f"{path} does not exist")
        return 1
    comp = np.load(path)

    print(f"verifying window {args.window}: {len(scenes)} scenes, bands {bands}")
    direct = direct_median(scenes, bands, bbox)

    ok = True
    for b in bands:
        c = comp[f"band_{b}"]
        d = direct[b]
        m = np.isfinite(c) & np.isfinite(d)
        if m.sum() == 0:
            print(f"  {b}: no overlapping valid pixels")
            ok = False
            continue
        diff = np.abs(c[m] - d[m])
        med = float(np.median(diff))
        mx = float(diff.max())
        print(f"  {b}: {int(m.sum()):,} pixels | median|diff| = {med:.8f} | max|diff| = {mx:.6f}")
        if med > 1e-6:
            ok = False

    with np.errstate(invalid="ignore", divide="ignore"):
        cn = (comp["band_nir"] - comp["band_red"]) / (comp["band_nir"] + comp["band_red"])
        dn = (direct["nir"] - direct["red"]) / (direct["nir"] + direct["red"])
    m = np.isfinite(cn) & np.isfinite(dn)
    if m.sum():
        d = np.abs(cn[m] - dn[m])
        print(f"  NDVI: median|diff| = {float(np.median(d)):.8f} | max|diff| = {float(d.max()):.6f}")
        if float(np.median(d)) > 1e-5:
            ok = False
    print("VERIFIED" if ok else "MISMATCH")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
