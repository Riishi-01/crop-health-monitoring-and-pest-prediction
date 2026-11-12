# The S1 repair log — what was measured, what was fixed, what the run produced

This is the **evidence** half of the repair cycle: the defects that were found, the
measurements that found them, and the numbers the repaired pipeline produced. The design
apparatus (the action map, the ADRs, the per-row specs) stays in `plan/`, which is
deliberately not published; this file is the part a reviewer needs to check the claims
in the README.

Every number here comes from an executed run.

---

## 10. Execution log — what the implementation found (2026-11-11, afternoon)

The reader was rebuilt to measure the transfer instead of modelling it. Four findings
changed the plan; all four are **measured**, not inferred.

**10.1 The reader re-fetched every block on a seam.** The pieces were 2048×1024 px and
the COG's blocks are 1024×1024, so a piece straddles two blocks and the block on the
seam was fetched **twice**. One scene's AOI window (7895×3082 px, 36 blocks) cost
**126 MB** on the wire with unaligned pieces and **57 MB** with aligned ones: the
unaligned pieces fetched 96 blocks where 36 were needed. *Fixed:* the pieces are now
aligned to the COG's block grid (`READ_PIECE_PX = 1024`).

**10.2 The 20 m bands and the SCL were read in the wrong grid.** `read_scene_window`
derived the window from the index's **10 m** tile grid and applied it to the 20 m
rasters (rededge1, swir22) and to the SCL — so the phase-2 composites were built from
the wrong ground. The reader now takes its geometry from the **file itself** (its own
transform, extent, block size, CRS) and the SCL is read through the same path.

**10.3 The SCL was downloaded twice.** The plan's band list contains `scl`, and the
composite read it through the band path *as well as* through the SCL reader. The band
path is now excluded for categorical bands.

**10.4 The byte ledger was measuring the wrong thing.** `commit()` charged
`min(spent, reserved)` where `spent` was the *uncompressed* block size and `reserved`
was the planner's compressed estimate, so the two figures disagreed by ~2.4× and the
batch state's "bytes_read" meant neither. *Fixed:* the transfer is now **measured** —
libcurl's verbose log reports the `Content-Range` of every response, and the sum of
those spans is exact (and, unlike a request/response pairing, correct even when four
threads interleave). The ledger is charged the **reservation**, which is the
*uncompressed* size of the blocks the read touches: deflate never expands, so the
charge is never below the transfer and the 12 GB cap holds. The batch state publishes
all three figures under distinct names (`bytes_charged`, `bytes_reserved`,
`bytes_wire`, `bytes_modelled_uncompressed`).

**Measured cost of the rebuild** (window 0, three scenes, `red`+`nir`+`scl`):

| figure | value |
|---|---|
| the transfer that crossed the wire | **291 MB** |
| the reservation charged to the ledger | 521 MB |
| the uncompressed model | 499 MB |
| the old reader (unaligned, per scene) | 126 MB per scene-band |

**10.5 The labelling was still 8-connected.** The defect list named it, but the fix was
not in the code: `ndimage.label(mask, structure=np.ones((3,3)))`. The opening keeps its
3×3 square element; the labelling is now **4-connected**, which is also the
connectivity of the polygons `rasterio.features.shapes` draws — the label and its
polygon must be the same notion of "connected".

**10.6 The Whittaker lambda was chosen by cross-validation, not assumed.** The value
carried in the source investigation (100) is the **worst** of the grid on the real 2026
record. Held-out cross-validation on a 3 000-pixel sample (9 629 held-out points):

| held out | λ=0.03 | 0.1 | **0.3** | 1.0 | 3.0 | 10 | 100 |
|---|---|---|---|---|---|---|---|
| every 2nd | 0.229 | 0.227 | 0.223 | 0.219 | **0.219** | 0.225 | 0.236 |
| every 3rd | 0.270 | 0.242 | **0.223** | 0.241 | 0.276 | 0.306 | 0.326 |
| every 4th | 0.260 | 0.216 | **0.171** | 0.176 | 0.210 | 0.245 | 0.271 |

(the RMSE of the predicted NDVI at the held-out points). **λ = 0.3** is the value in
`paths.py` now. A straight-line fit is perfectly *coherent* — every pixel peaks on the
same day — so the "spatial coherence" score that the investigation used to choose λ is
not a valid criterion: it rewards destroying the signal.

**10.7 The imagery ceiling within the ledger was re-allocated, the cap was not.** The
12 GiB total cap is unchanged and still enforced mechanically. The *internal* split was
corrected: the advisory and auxiliary corpora cost 0.27 GiB, not the 0.8 GiB they were
allocated, so the imagery category's ceiling moved from 11.0 to 11.7 GiB. The imagery is
charged its **reservation** (the uncompressed size of the blocks the read touches, an
upper bound on the transfer), so the charge is never below the bytes that actually
crossed the wire.

---

## 11. The executed result (2026-11-12)

Everything below comes from an executed run; nothing is projected.

**11.1 The rebuild.** Phase 1: **10/10 windows** (the plan's tiered cloud rule: a scene above
60 % cloud is never used, a window with no clean scene is left empty rather than
contaminated). Phase 2 (rededge1 + swir22): **10/10 windows**.

| | |
|---|---|
| the transfer that actually crossed the wire (phase 1, measured) | **2.551 GiB** |
| the ledger's charge for phase 1 (the reservation, an upper bound) | 3.698 GiB |
| the clear fraction per window | 0.148 … 0.997; two windows (10, 15) below the 0.30 gate and reported as low confidence |
| the composite verification (an independent direct read, `tools/verify_composite.py`) | **median \|diff\| = 0.00000000** over 35 866 045 pixels, for red, nir and NDVI |

**11.2 The byte ledger.** 10.68 GiB of the 12 GiB cap used; the imagery 10.28 GiB of its
11.7 GiB ceiling; 1.32 GiB left. The cap was never raised.

**11.3 The delineation.** 55 193 components, **80 707 ha** in total.

| against | the official figure | the difference |
|---|---|---|
| the official **cotton** area (74 115 ha, 2016-17) | 80 707 ha | **+8.9 %** |
| the official **total cropped** area (232 811 ha) | 80 707 ha | −65.3 % |

The layer is a **cotton candidate** layer, so the first comparison is the meaningful one;
the second is the size of the other crops, and it is the gap the classification has to fill.

**11.4 The independent check (ESA WorldCover 2021, inside the AOI polygon).**

| what is compared | the precision | the recall | the F1 | the area difference |
|---|---|---|---|---|
| the **cropland domain** (the seasonal cropland) vs the WorldCover cropland | **81.8 %** (189 852 / 232 039 ha) | **88.5 %** (189 852 / 214 522 ha) | **85.0 %** | −11.5 % (area-adjusted, 95 % CI 189 825 … 189 879 ha) |
| the **cotton candidate layer** vs the WorldCover cropland | 58.8 % (66 128 / 112 393 ha) | 30.8 % (66 128 / 214 522 ha) | 40.5 % | −69.2 % |

The target in §3 (F1) was **recall ≥ 85 % with precision ≥ 85 %**: the recall is met
(88.5 %), the precision is 81.8 %. The second row is not a failure of the layer — the
layer is a *cotton* candidate layer and WorldCover's class 40 is *all* cropland; the
first row is the apples-to-apples comparison, and it is the headline.

**11.5 The per-pixel crop classification.** Unsupervised (there is no crop-level ground
truth in the project), k = 4 by the silhouette among k ≥ 3, the cluster-to-crop
assignment by the published spectral and phenological rules. The rules, the evidence
each rule fired on, the cluster statistics and the **post-hoc** comparison with the
official crop areas are all in `data/curated/crop_classification.json`.

**10.8 The official anchor was ten years out of date, and there is a free replacement.**
The IPASS district profile that the reconciliation used is **2016-17** vintage - it
predates the imagery by ten years, and Telangana's crop mix has moved. The Directorate of
Economics and Statistics publishes the same statistics annually, with the districts
broken out and no account required:

    https://data.desagri.gov.in/weblus/lus-area-under-crops-report-web

`tools/fetch_des_area.py` fetches it and parses it. The report is a wide HTML table with
a multi-level header, and the header expansion puts the rice's *season* labels two
columns out of place - so the tool keys on the **totals** (the rice total, the maize
column, the cotton column, the total cropped area) and checks the table's own arithmetic
before it writes anything: the total cropped area must be the food plus the non-food
crop, and no crop may exceed the total.

The AOI is the union of the Warangal (R) and Warangal (U) ADM2 units - the undivided
district - and the DES reports the two separately, so they are summed:

| the DES 2024-25 report | Warangal (R) | Warangal (U) | the AOI |
|---|---|---|---|
| cotton | 48 794 ha | 31 629 ha | **80 423 ha** |
| paddy (rice) | 97 843 ha | 111 775 ha | **209 618 ha** |
| maize | 42 831 ha | 28 169 ha | **71 000 ha** |
| the net area sown | 121 375 ha | 109 567 ha | **230 942 ha** |

Both anchors are published, with their vintages: a check that only one number can
disagree with is not a check. (The IPASS profile's "total cropped area" and the DES's
"net area sown" are the same quantity under different names - 232 811 ha against
230 942 ha.)

**10.9 The per-field series was a forty-million element sort, and it cost an hour.**
The stage computed each field's per-window NDVI median by sorting **all** the valid
pixels of the window with one `np.lexsort` and then taking the middle element of each
group. The sort is O(n log n) in the whole array and its temporaries drove the process's
physical footprint to **6.7 GB** on an 8 GB machine (the peak was 8.0 GB) - the machine
was paging, and the stage took an hour.

The median is now **selected** per group with `np.partition`, which is O(n) in the group
and allocates nothing beyond one group. The stage now takes **604 s** with a peak
resident set of **2.78 GiB** (measured with `/usr/bin/time -l`), and the per-group
medians are unchanged - the regression test asserts that they agree with the sorted
version.

The memory guard's declaration was raised from 2.0 GB to the measured 2.4 GB: a
declaration that is lower than the measurement is not a declaration.

---

## The three decisions, taken (2026-11-12)

| # | Decision | Taken |
|---|---|---|
| **D1** | the minimum parcel area | **Report at both floors, retain at 0.1 ha.** The published layer keeps every component >= 0.1 ha (55 193 components, 80 707 ha) and the statistics are published at 0.5 ha (18 323 components, 72 228 ha) and at 1.0 ha (9 947 components, 66 402 ha) side by side. A hard 1 ha floor would discard most real farms: 68.65 % of the official Telangana holdings are smaller than 1 ha |
| **D2** | the download cap | **Keep the 12 GiB cap.** The ledger stands at 10.68 GiB used and 1.32 GiB remaining; the cap was never raised, and the imagery's internal ceiling was re-allocated (11.0 -> 11.7 GiB) inside it, because the advisory and auxiliary corpora cost 0.27 GiB rather than the 0.8 GiB they had been allocated |
| **D3** | Sentinel-1 | **Deferred.** Access is verified (53 GRD scenes, descending orbit, VV+VH), but the GRD->sigma0 chain is a separate workstream with its own budget, and the optical pipeline is only now repaired and independently validated |

---

## What is still open

| | |
|---|---|
| the crop split | the classification separates the crops at a silhouette of 0.24 and does **not** reproduce the official areas. The cropland *extent* is validated independently; the split is not. Sentinel-1 is the discriminator the optical bands cannot provide |
| the official anchor's vintage | both anchors are published (the IPASS profile 2016-17 and the DES 2024-25 report). The 2024-25 figures are the more relevant comparison for a 2026 layer |
| nine advisories | nine of the CICR advisories live on a host that no longer answers (`cicr.ankhub.in`); they are recorded as failures rather than guessed |
| the meteorology | Open-Meteo's archive refuses the November chunk (it is past the archive's end); the POWER series covers to 10 November |
| ground truth | there is **none** in the project: no crop-level labels exist, so the classification is unsupervised and every accuracy claim is against an independent *extent* map, not against field truth |
