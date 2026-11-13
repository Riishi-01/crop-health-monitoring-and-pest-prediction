# Cotton Pest Early Warning & Precision Survey Planner

> Turn ICAR-CICR's free weekly cotton advisory into a per-pest, above-ETL early warning,
> disaggregate it to individual 10 m cotton fields using Sentinel-2, and publish it as an
> interactive dashboard with a UAV survey plan.

| | |
|---|---|
| **Live site** | *(deployed on the first push to `main` — GitHub Pages)* |
| **Stack** | Python pipeline + a static, offline-capable dashboard on GitHub Pages |
| **Data** | 100 % open and public — no API key, no account, no credentials anywhere, including CI |
| **Cost** | $0 |

---

## Why this project is different

Most "pest detection from satellite imagery" projects assert that low NDVI means stress, and
stress means pest. **That is anti-correlated for the pest that matters most.**

Heavy rain is lethal to *jassid* and inhibits *pink bollworm*, while *whitefly* follows a
different thermal envelope entirely. A single "low NDVI ⇒ pest" rule therefore points the
wrong way in exactly the dry weeks when jassid risk peaks. A jassid is about 2 mm; a Sentinel-2
pixel is 10 m. **The system deliberately does not try to detect pests from imagery.**

So the architecture separates the two jobs:

| Role | Component | Data |
|---|---|---|
| **Detector** | Supervised per-pest above-ETL model | CICR advisory text (historic labels) + ERA5/POWER weather |
| **Spatial disaggregator** | Sentinel-2 field layer | Sentinel-2 L2A (Element84 Earth Search, anonymous) + ESA WorldCover |
| **Combiner** | Fused field score | A + B |

The probability comes from weather and crop stage alone. The satellite layer contributes
geometry, canopy state, crop stage and heterogeneity context — and says so.

---

## What it does

1. **Parses** the CICR weekly advisory PDFs — rainfall tables and crop-condition prose — into a
   structured, audited label corpus, with every extracted number traceable to a character span in
   the source document.
2. **Trains** a per-pest above-ETL classifier on that corpus with grouped cross-validation
   (leave-one-location-out *and* leave-one-week-out), three baselines, nested threshold
   selection, and calibration.
3. **Delineates** 10 m cotton fields from Sentinel-2 composites, fits a phenology curve per
   field, removes water-explained variance, and reconciles the mapped area against the official
   district figure.
4. **Fuses** the district risk with the field residual into a per-field, per-pest ranking.
5. **Plans** a UAV survey from the ranking — hectares, flight lines, sorties and minutes —
   against a blanket survey of the same block.
6. **Publishes** all of it as a static dashboard that works on GitHub Pages *and* by
   double-clicking `site/index.html` with the network disconnected.

---

## Architecture at a glance

```
  SOURCES (open, unauthenticated)          PIPELINE (the "backend")              SITE
  ┌────────────────────────────┐   ┌──────────────────────────────────┐   ┌────────────────┐
  │ ICAR-CICR advisory PDFs    │──►│ 1 acquire  → raw + manifest      │   │ 7 views        │
  │ NASA POWER / Open-Meteo    │──►│ 2 labels   → panels + audit      │──►│ Leaflet map    │
  │ Earth Search (S2)         │──►│ 3 features → feature table       │   │ Plotly charts  │
  │ ESA WorldCover             │──►│ 4 model    → metrics + thresholds │   │ bespoke SVG    │
  │ geoBoundaries (ADM1/ADM2)  │──►│ 5 spatial  → fields + phenology  │   │ design tokens  │
  └────────────────────────────┘   │ 6 plan     → ranking + UAV plan  │   └────────────────┘
                                   │ 7 publish  → bundle.js + geo.js  │        │
                                   └──────────────────────────────────┘        ▼
                                                                    GitHub Pages (static)
```

The left column is the internet at **build** time. The right column is the internet at **view**
time. Nothing crosses that line at view time — the browser fetches only two same-origin files.

There is no server, no database, no API, no build step and no npm dependency anywhere in the
runtime path.

---

## Quick start

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"

make acquire     # network: advisories, weather, satellite scene index, geometry
make all         # everything else, offline against the cached raw layer
make serve       # http://localhost:8000
```

`make all` reproduces every committed artefact **bit-for-bit** — CI enforces this.

| Command | Does | Network |
|---|---|---|
| `make advisories` | Scrape the CICR index, download the PDFs, hash them | yes |
| `make geo` | Resolve the district AOIs into EPSG:32644 | once |
| `make index` | The Sentinel-2 scene index (Element84 Earth Search, anonymous) | yes |
| `make weather` | NASA POWER daily meteorology, with the ERA5 fallback | yes |
| `make plan` | The **budget-aware** batch plan | no |
| `make composite` | Read, mask and composite the planned windows | yes |
| `make spatial` | Indices, delineation, field polygons, the radiometry assertion | no |
| `make mechanism` | The advisory's rainfall and the model's verdict, week by week | no |
| `make water` | **M-6**: the water-variance removal — the per-field features, the forest and the candidate biotic residual | no |
| `make publish` | `data/curated/` → `site/data/*.js` | no |
| `make validate` | Schema-validate every artefact | no |
| `make goal` | The goal's state, the byte budget and the task table | no |
| `make budget` | The byte ledger | no |
| `make test` | The full test suite | no |

**The download budget is enforced, not hoped for.** Every network read is reserved against a
persistent ledger before it happens (`src/cotton_ews/budget.py`); a read that would exceed the cap
is **refused**, and the pipeline continues with what it has. `make budget` prints the ledger.

**Requirements:** Python ≥ 3.11, GNU Make, ~15 GB disk for the intermediate composites. **No
Node.js** — there is no npm build.

---

## Repository layout

```
src/cotton_ews/     the pipeline: sources → labels → features → models → ops → publish
site/               the dashboard: static HTML + CSS + ES modules, no build step
data/curated/       the scientific record (committed)
data/raw/           the reproducible raw layer (git-ignored, hash-tracked)
tests/              unit, integration, contract and acceptance tests
.github/workflows/  six CI gates, ending in the Pages deploy
```

---

## Key design decisions

Each was made against a stated constraint and confirmed by an observable check.

| Decision | Why | The alternative rejected |
|---|---|---|
| **Element84 Earth Search STAC + local `rasterio`** for the satellite layer | **No account, no key, no token, no quota, no credentials in CI** — an unsigned range read returns HTTP 200 — and the index, phenology and water maths stay **in this repository**, unit-tested | Google Earth Engine: since 27 Apr 2026 every noncommercial project runs on a monthly EECU quota with a mandatory tier selection; it also needs a second language (JavaScript) and hides the maths server-side. Planetary Computer: needs a SAS-signed read (unsigned → HTTP 409) for the same COGs. GEE is retained as a documented optional fast path. |
| **Multi-tile, multi-orbit mosaic** with per-pixel validity masks | A single Sentinel-2 pass covers only ~64 % of the district AOI — the rest is genuine swath-edge nodata | A single-tile median composite is silently built on partial coverage and biases the phenology fit. |
| **Per-pixel cloud masking on 10-day windows**, with a gap-tolerant delineation criterion | The 2026 monsoon closed the optical record for ~6 weeks in every target district, exactly where the phenology curve is decided | A scene-level `cloud ≤ 20 %` filter discards usable observations (a 90 %-cloud scene still contributes its clear pixels), and a contiguous GSL exceedance cannot be measured across a hole — it deletes real cotton fields silently. |
| **Source-derived radiometry with a physical assertion** | The two open catalogues serve the same Sentinel-2 product 1000 DN apart; the wrong rule is silent and depresses every index by ≈ 0.25 NDVI | A hardcoded offset is wrong for one catalogue or the other. Instead the rule is read per item and then asserted against the pixels (median red 0.03–0.12, median NDVI 0.45–0.90 over vegetation) — the stage aborts rather than shipping a plausible wrong layer. |
| **Every scene warped onto one district grid** with Rasterio's `WarpedVRT` | Scenes from different MGRS tiles have different origins; a common 10 m EPSG:32644 grid makes the composite a straight `nanmedian` over the stack | Hand-written pixel-offset arithmetic between tiles — an off-by-one waiting to happen |
| **Self-hosted vector basemap** (geoBoundaries ADM1/ADM2) | Zero network requests at view time; no API key; the basemap geometry *is* the choropleth geometry | OSM/Mapbox tiles: break the offline requirement, and the commercial ones need a key in a public repo. |
| **No frontend framework, no build step** | `site/` is committed as-is and published verbatim; no npm supply chain; one code path for `file://` and Pages | React/Vue + Vite: a lockfile, a toolchain and a `dist/` for a seven-view static site. |
| **Makefile + a thin CLI** | Seven linear stages need no DAG engine | Airflow / Prefect / Dagster / dbt / Spark: heavyweight orchestration explicitly ruled out for this scope. |
| **A versioned file-based data contract** instead of an API | The "API" becomes a checked-in JSON Schema; drift is a CI failure, not a runtime surprise | A REST/GraphQL server: reintroduces hosting, billing, uptime and CORS. |
| **Commit the curated artefacts; detect drift in CI** | The science is visible in the repo and the published site provably matches it | Gitignoring the outputs: a reviewer sees no results and must trust an unrun pipeline. |

---

## Five findings that changed the design

These were established by probing the live services, not from memory, and each would have cost
real build time.

1. **The radiometric offset — and it depends on the catalogue.** Since processing baseline 04.00
   ESA stores `DN = reflectance × 10000 − 1000`. Planetary Computer serves *raw* ESA L2A, so
   `reflectance = (DN + 1000) / 10000` — *exactly equivalent* to Google Earth Engine's
   `S2_SR_HARMONIZED`. Element84 Earth Search serves the **same COGs with the offset already
   removed**, so the rule there is `DN × 0.0001`. On one scene read from both catalogues, every
   pixel differs by exactly 1000 DN. Getting this wrong is **silent**: it depresses every index by
   ≈ 0.25 NDVI and makes every cotton field look drought-stressed. So the rule is derived from the
   item's own metadata and then **asserted against the pixels** — median red reflectance must land
   in 0.03–0.12 and median NDVI in 0.45–0.90 over vegetation — and the stage aborts if it does not.

2. **A single pass is not enough.** The Wardha AOI spans **six** MGRS tiles and **two** relative
   orbits, and it straddles the 78° E UTM zone boundary; one Sentinel-2 pass covers only ~64 % of
   it. The zeros are genuine swath-edge nodata, not a broken read. The composite therefore mosaics
   across tiles *and* orbits, carries a validity mask, and reports a clear fraction per window.

3. **The fitted logistic understates the growing season.** A logistic curve is symmetric, so its
   threshold-crossing season length is `2/k · ln(a/θ − 1)` — for realistic cotton parameters
   (a = 0.75, k = 0.04, θ = 0.20) that is **≈ 51 days**, against a real season of **≈ 120
   days**. Because GSL ≥ 90 days is a *delineation criterion*, the fitted curve would silently
   remove real cotton fields. GSL is therefore taken from threshold crossings on the **observed**
   composite series; the fitted logistic supplies onset-of-greenness and peak.

4. **The 2026 monsoon closed the optical record.** Measured per window on the live catalogue, every
   target district has a clear fraction of **0.00** through early July — a ~6-week hole exactly
   where the phenology curve is decided. A scene-level `cloud ≤ 20 %` filter throws away usable
   observations (a 90 %-cloud scene still contributes its clear pixels), and a *contiguous*
   exceedance cannot be measured across a hole at all. So the mask is **per pixel**, the windows
   are **10 days**, and the delineation criterion is **gap-tolerant**: two anchors at least 90 days
   apart instead of one unbroken run.

5. **Library APIs, checked against current documentation.** Every library in the stack was
   re-verified against its live docs rather than recalled, and ten corrections followed — among
   them: the Plotly `basic` bundle carries only bar/pie/scatter, so the `cartesian` bundle is
   required for the validation panel's box plots and histograms; `curve_fit` with bounds uses
   the trust-region reflective method, not Levenberg–Marquardt; and
   `HistGradientBoostingClassifier` disables early stopping below 10,000 samples, which this
   dataset's ~1,800 rows falls under.

---

## What the S1 repair cycle changed

The first full run of the Warangal pipeline produced a field layer that was wrong in ways
that no amount of parameter tuning could fix. The repair cycle found and fixed six source
defects, and — more usefully — **measured** what the pipeline was actually doing instead of
trusting its own bookkeeping.

| The defect | What it did | The fix |
|---|---|---|
| **The SCL was reflectance-scaled** | `scl == 4` (vegetation) never matched, so the vegetation filter silently fell back to every pixel and the radiometry assertion was applied to bare soil | the SCL is a class map: it is read unscaled, and the class codes are asserted to be integers in 0..12 |
| **The labelling was 8-connected** | two parcels that touch only at a corner became one component, while the vectoriser draws 4-connected polygons — the label and its polygon disagreed | the labelling is 4-connected, and the opening keeps its 3×3 element |
| **The 20 m bands and the SCL were read in the 10 m grid** | the red-edge and SWIR-2 rasters were read with 10 m window indices: the phase-2 composites were built from the wrong ground | the reader takes its geometry from the **file itself** — its transform, extent, block size and CRS |
| **The reader re-fetched every block on a seam** | the pieces were not aligned to the COG's block grid, so the blocks on the seams were fetched twice: one scene's window cost **126 MB** on the wire instead of **57 MB** | the pieces are block-aligned, and the handle is reused across a file's pieces |
| **The byte ledger measured the wrong thing** | `commit()` charged `min(spent, reserved)` where `spent` was an *uncompressed* model and `reserved` a *compressed* estimate: the two disagreed by 2.4× and the batch state's "bytes_read" meant neither | the transfer is now **measured** — libcurl's verbose log reports the `Content-Range` of every response, and the ledger is charged the reservation, an upper bound on the transfer |
| **The field layer was never clipped to the AOI polygon** | the analysis grid is the district's *bounding box*, so 46 % of the mask was outside Warangal; every area statistic was wrong at district scale | the mask is clipped to the polygon, and the AOI is a first-class input to the stage |

Two further findings changed the plan rather than the code:

* **The peak date cannot separate the crops.** The district's peak-date histogram is
  unimodal — 46.5 % of the area peaks on 29 September — so the phenological *timing*
  separates nothing. The **red edge** is the discriminator that does work, and the
  classification reads it at each pixel's own peak window.
* **The crop classification cannot be supervised.** There is no crop-level ground truth in
  the project, so the clusters are assigned to crops on **spectral and phenological
  grounds** and the official district crop areas are a *post-hoc check*. Assigning the
  clusters by area-matching to the official figures and then validating the area against
  the same figures would guarantee a pass by construction.

The full record — every measurement, every correction and every rejected alternative — is
in `docs/s1-repair-log.md`.

---

## The dashboard

`site/index.html` — a static, offline-capable report of the Warangal run. No framework,
no build step, no network request at view time; open the file and it works.

| | |
|---|---|
| the map | an **SVG** of the district and 6 000 field polygons, ramped by peak NDVI, area, growing season, start of season or crop class, with a scale bar, a legend, the keyboard path and an **opt-in** online basemap |
| the selectors | pest · advisory week · district · map layer · composite window — all in the URL hash, so every view is a shareable link |
| the table | the fields, sortable by any column, filterable by id and by facet, exportable as CSV; the table and the map are two views of one selection |
| the overview | the landing route: the six advisory districts shaded by the model's above-ETL probability for the selected pest and week, the model's own cross-validated performance against the baseline, and the season week by week |
| the mechanism | the bespoke SVG chart: the advisory's **own** rainfall (solid) and what it **forecast** (hatched), the above-ETL verdict for each pest as a filled or hollow marker, one shared x-axis, and a direction of association computed by the pipeline from the published numbers |
| the priority | the model's metrics with **the scheme printed inline**, the label corpus and what was held back from it, the fused visit list with the reason for each rank, and the flight plan against the blanket survey of the district |
| the notes | the validation, the provenance and the limits — every number with the artefact it came from |

The **pest** routes of the design of record are now built: the advisory parser, the
label audit, the feature table, the per-pest model, the fusion and the UAV plan. What is
still absent is stated rather than faked — the satellite layer exists for **Warangal
only**, so the ranking and the flight plan cover Warangal, and the four tiered
districts the English advisory does not write about have no prose and therefore no
labels. The three faces are **vendored** (220 KB, SIL OFL), so the page makes no
request to a font host either.

The full description — the routes, the payload, the contracts CI enforces — is in
[`docs/dashboard.md`](docs/dashboard.md).

---

## The Warangal result (executed 2026-11-11/12)

Every number below comes from an executed run. The artefacts are in `data/curated/` and
the full record is in `docs/s1-repair-log.md`.

**The imagery.** 10 of the season's 19 windows could be observed at all — the 2026
monsoon closed the record from 21 June to 8 September — and the plan took **10 windows
from 22 scenes** in phase 1 (red, nir, SCL) and the same 22 in phase 2 (red-edge, SWIR-2).
A scene above 60 % cloud is never used, and a window with no clean scene is **left
empty** rather than contaminated.

| | |
|---|---|
| the transfer that actually crossed the wire | **2.551 GiB** (measured from the `Content-Range` of every response) |
| the byte ledger | 20.55 GiB spent: 10.68 on Warangal, 9.60 on the five-district acquisition the author started and then stopped on 2026-11-13 (**the AOI is Warangal only**); the cap is 22 GiB and every step of its 12 → 26 → 56 → 22 GiB history is timestamped in the ledger's `cap_history` |
| the composite verification (an independent direct read) | **median abs-diff = 0.00000000** over 35 866 045 pixels |
| the delineation | 55 193 components, **80 707 ha**, every polygon inside the district polygon, no duplicates |
| the delineation stage | 604 s, a **peak resident set of 2.78 GiB** (measured with `/usr/bin/time -l`) |

**The area reconciliation**, against two official anchors of different vintages — the
IPASS district profile (2016-17) and the Directorate of Economics and Statistics'
"Area Under Crops in Each District" report (2024-25, fetched by
`tools/fetch_des_area.py`):

| against | the official figure | the difference |
|---|---|---|
| the DES 2024-25 cotton area (80 423 ha) | 80 707 ha | **+0.4 %** |
| the IPASS 2016-17 cotton area (74 115 ha) | 80 707 ha | +8.9 % |
| the official total cropped area (232 811 ha) | 80 707 ha | −65.3 % |

The layer is a **cotton candidate** layer, so the first two comparisons are the
meaningful ones; the third is the size of the other crops, and it is the gap the
classification has to fill.

**The independent check** — ESA WorldCover 2021, masked to the AOI polygon, with every
denominator published:

| what is compared | precision | recall | F1 |
|---|---|---|---|
| the **cropland domain** vs the WorldCover cropland | **81.8 %** (189 852 / 232 039 ha) | **88.5 %** (189 852 / 214 522 ha) | **85.0 %** |
| the **cotton candidate layer** vs the WorldCover cropland | 58.8 % (66 128 / 112 393 ha) | 30.8 % (66 128 / 214 522 ha) | 40.5 % |

The first row is the headline: the pipeline's own cropland extent agrees with an
independent map of the same ground at 82–89 %. The second row is not a failure — the
layer is a *cotton* candidate layer and WorldCover's class 40 is *all* cropland.

**The per-pixel crop classification** is unsupervised (there is no crop-level ground
truth in the project), with k = 4 by the silhouette and the cluster-to-crop assignment
made by published spectral and phenological rules — never by matching the official areas:

| class | mapped | the official 2024-25 figure | the difference |
|---|---|---|---|
| cotton | 23 592 ha | 80 423 ha | −70.7 % |
| paddy | 96 587 ha | 209 618 ha | −53.8 % |
| maize | 53 764 ha | 71 000 ha | −24.3 % |
| other | 56 442 ha | — | — |

**The split does not reproduce the official areas, and that is published rather than
tuned away.** The clusters are separated at a silhouette of 0.24 — weak — and the
official figures are 2016-17 vintage. The honest reading is that the cropland *extent*
is validated independently, the *crop split* is not.

### The pest model, the ranking and the flight plan (executed 2026-11-12)

**The label corpus** is the advisory's own above-ETL statements — weak supervision, not
crop-level ground truth, and the artefact says so. 816 label rows were read from 22
advisories across 19 locations; **267** are usable for training and **549** were held
back, each with its reason (475 "no count and no verdict", 45 "no ETL row covers this
crop age", 21 "around ETL: not forced", 8 "the ETL offers alternatives", 3 "the count
was divided by three").

**The model** is one classifier per pest, cross-validated two ways and never pooled:
leave-one-location-out (how it does on a district it has never seen) and
leave-one-week-out. The threshold is chosen inside the training folds.

| pest | the model (LOCO PR-AUC) | the prevalence baseline | the fold spread |
|---|---|---|---|
| jassid | **0.758** | 0.528 | 0.588 ± 0.451 |
| thrips | **0.808** (logistic) | 0.688 | 0.585 ± 0.447 |
| whitefly | 0.237 | **0.312** | 0.327 ± 0.429 |
| pink bollworm | 0.245 | **0.387** | 0.417 ± 0.425 |
| American bollworm | not modelled — the advisory never reports it | — | — |

**Two of the four modelled pests do not beat the prevalence baseline.** That is
published rather than tuned away: the corpus is small and weakly supervised, and for
those pests the weather and the calendar do not separate the above-ETL weeks from the
others. For jassid and thrips the **stage-and-calendar baseline matches the full
model** — the season carries the signal, not the weather.

**The ranking** is `w × the district's above-ETL probability + (1 − w) × the field's
within-district percentile of the candidate biotic residual`, computed within
(district, pest, week), with the composite window chosen as the last 10-day window
that ends before the advisory's own week began — no pixel after the observation. The
weight's sensitivity is degenerate **by construction** and is reported as such: the
district risk is constant across a district's fields, so within a district the order
is the residual percentile's. **The residual here is the plain anomaly** — the field's
NDVI minus the district's median — not M-6's water-removed residual: M-6's forest does
not generalise out of bag (OOB ≈ −0.02) and its residual covers only 13–65 % of the
fields per window, so a percentile over it would be a percentile of a biased subset
(`fusion_report.json` · "the residual the ranking consumes"). The M-6 residual is
published beside the ranking — a map layer and a validation page — and the fusion
switches to it only when M-6 is validated.

**The water model (M-6)** fits a random forest to each field's NDVI anomaly from the
water-responsive bands, and the leftover is the candidate biotic residual. Its own
report (`data/curated/water_model.json`) carries the number to read first: the
**out-of-bag score, −0.019** — the water bands do not predict the anomaly on fields
the forest did not see, so the in-sample fit (R² 0.547) is memorisation. The residual
is published with that caveat everywhere it appears.

**The flight plan**, from the ten fields the ranking puts first, at the 0.1 ha floor:

| | the targeted survey | the blanket survey |
|---|---|---|
| the area | **8.98 ha** (10 fields) | 80 707 ha (55 193 fields) |
| the flight time | **91 minutes** (11 sorties) | 6 828 hours (16 388 sorties) as one block |
| as the same area, one block | 46 minutes | — |

The per-field computation charges every field four flight lines and three turns,
whatever its size, so flying small fields one at a time costs more than flying the
same hectares as a block: the plan reports both, and an operator would group the
adjacent fields. At the 0.5 ha and 1.0 ha floors the targeted set falls to 5 and 2
fields (the floors were a decision, and they are reported at all three).

---

## Honesty

These claims are **false** and are prohibited everywhere in the repo and the UI (CI greps for
them):

| Claim | Status |
|---|---|
| "The system detects pests from satellite imagery." | **False.** Jassid is ~2 mm; a Sentinel-2 pixel is 10 m. |
| "Real-time monitoring." | **False.** Near-real-time with a weekly operational refresh, matching the advisory cadence. |
| "The system replaces CICR's advisory." | **False.** That advisory is produced by people standing in the field. |
| "The system is novel." | **False.** It assembles and operationalises existing components. |
| "Validated on ground truth." | **False.** Validated against CICR's published advisory labels — external, published, district-week resolution. |

The satellite residual is called **`candidate_biotic_residual`** in every column, every file and
every label. The limits panel in the dashboard says so, in the same view as the number.

The label corpus is another institute's published output, not this project's own field truth.
That is stated in the README and in the limits panel.

---

## Data sources

All open, all public, all unauthenticated. Verified live on 2026-11-09/10.

| Source | Used for | Licence |
|---|---|---|
| [ICAR-CICR weekly advisories](https://cicr.org.in/weekly-advisory/) | The label corpus (2026 season, EN + TE) | public |
| [CICR `TC_BL_11`](https://cicr.org.in/wp-content/uploads/2026/04/TC_BL_11.pdf) | Economic Threshold Levels | public |
| [NASA POWER](https://power.larc.nasa.gov/) | Daily meteorology | open |
| [Open-Meteo ERA5 archive](https://open-meteo.com/en/docs/historical-weather-api) | Secondary weather | CC BY 4.0 |
| [Element84 Earth Search `sentinel-2-l2a`](https://earth-search.aws.element84.com/v1) | Sentinel-2 L2A — **anonymous, no token** | Copernicus / ESA |
| [Planetary Computer `esa-worldcover`](https://planetarycomputer.microsoft.com/dataset/esa-worldcover) | Cropland mask (v200, 2021) | CC BY 4.0 |
| [Planetary Computer `sentinel-1-grd`](https://planetarycomputer.microsoft.com/dataset/sentinel-1-grd) | SAR fallback for a cloud gap | Copernicus / ESA |
| [geoBoundaries](https://www.geoboundaries.org/) | District and state geometry | CC BY 4.0 |

Attribution for each is rendered in the site footer and in the dashboard's provenance panel, and
every redistributed third-party file carries its licence alongside it.

---

## Licence

Code: **MIT**. Data: see the table above. Typefaces (Fraunces, IBM Plex Sans/Mono): SIL OFL 1.1,
vendored under `site/assets/fonts/`.
