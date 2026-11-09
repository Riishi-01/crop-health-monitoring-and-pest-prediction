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
| **Spatial disaggregator** | Sentinel-2 field layer | Sentinel-2 L2A (Planetary Computer) + ESA WorldCover |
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
  │ Planetary Computer (S2)    │──►│ 3 features → feature table       │   │ Plotly charts  │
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

| Command | Does |
|---|---|
| `make acquire` | The only step that needs the network |
| `make labels` | Parse + extract + audit → `data/curated/label_*.parquet` |
| `make features` | Feature table + dictionary |
| `make model` | Train, cross-validate, threshold, calibrate |
| `make spatial` | Field layer, phenology, water residual, area reconciliation |
| `make plan` | Fusion + the UAV survey plan |
| `make publish` | `data/curated/` → `site/data/*.js` |
| `make test` | The full test suite |
| `make validate` | Schema-validate every artefact |

**Requirements:** Python ≥ 3.11, GNU Make, ~2 GB disk. **No Node.js** — there is no npm build.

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
| **Planetary Computer STAC + local `rasterio`** for the satellite layer | No account, no quota, no activation delay, no credentials in CI — and the index, phenology and water maths stay **in this repository**, unit-tested | Google Earth Engine: since 27 Apr 2026 every noncommercial project runs on a monthly EECU quota with a mandatory tier selection; it also needs a second language (JavaScript) and hides the maths server-side. GEE is retained as a documented optional fast path. |
| **Multi-tile, multi-orbit mosaic** with per-pixel validity masks | A single Sentinel-2 pass covers only ~64 % of the district AOI — the rest is genuine swath-edge nodata | A single-tile median composite is silently built on partial coverage and biases the phenology fit. |
| **Every scene warped onto one district grid** with Rasterio's `WarpedVRT` | Scenes from different MGRS tiles have different origins; a common 10 m EPSG:32644 grid makes the composite a straight `nanmedian` over the stack | Hand-written pixel-offset arithmetic between tiles — an off-by-one waiting to happen |
| **Self-hosted vector basemap** (geoBoundaries ADM1/ADM2) | Zero network requests at view time; no API key; the basemap geometry *is* the choropleth geometry | OSM/Mapbox tiles: break the offline requirement, and the commercial ones need a key in a public repo. |
| **No frontend framework, no build step** | `site/` is committed as-is and published verbatim; no npm supply chain; one code path for `file://` and Pages | React/Vue + Vite: a lockfile, a toolchain and a `dist/` for a seven-view static site. |
| **Makefile + a thin CLI** | Seven linear stages need no DAG engine | Airflow / Prefect / Dagster / dbt / Spark: heavyweight orchestration explicitly ruled out for this scope. |
| **A versioned file-based data contract** instead of an API | The "API" becomes a checked-in JSON Schema; drift is a CI failure, not a runtime surprise | A REST/GraphQL server: reintroduces hosting, billing, uptime and CORS. |
| **Commit the curated artefacts; detect drift in CI** | The science is visible in the repo and the published site provably matches it | Gitignoring the outputs: a reviewer sees no results and must trust an unrun pipeline. |

---

## Three findings that changed the design

These were established by probing the live services, not from memory, and each would have cost
real build time.

1. **The radiometric offset.** Planetary Computer serves *raw* ESA L2A (processing baseline
   05.13). The granule's own `product-metadata` gives `BOA_QUANTIFICATION_VALUE = 10000` and
   `BOA_ADD_OFFSET = -1000`, so `reflectance = (DN + 1000) / 10000` — which is *exactly
   equivalent* to Google Earth Engine's `S2_SR_HARMONIZED` collection. The rule is read from
   each granule's metadata at run time, not hardcoded. It is not cosmetic: on the same
   0 %-cloud scene over Wardha, median NDVI is **0.269** with the offset applied versus **0.362**
   without it.

2. **A single pass is not enough.** The Wardha AOI spans **four** MGRS tiles and **two**
   relative orbits, and one Sentinel-2 pass covers only ~64 % of it. The zeros are genuine
   swath-edge nodata, not a broken read. The composite therefore mosaics across tiles *and*
   orbits, carries a validity mask, and reports a coverage fraction per 16-day window.

3. **The fitted logistic understates the growing season.** A logistic curve is symmetric, so its
   threshold-crossing season length is `2/k · ln(a/θ − 1)` — for realistic cotton parameters
   (a = 0.75, k = 0.04, θ = 0.20) that is **≈ 51 days**, against a real season of **≈ 120
   days**. Because GSL ≥ 90 days is a *delineation criterion*, the fitted curve would silently
   remove real cotton fields. GSL is therefore taken from threshold crossings on the **observed**
   composite series; the fitted logistic supplies onset-of-greenness and peak.

4. **Library APIs, checked against current documentation.** Every library in the stack was
   re-verified against its live docs rather than recalled, and ten corrections followed — among
   them: the Plotly `basic` bundle carries only bar/pie/scatter, so the `cartesian` bundle is
   required for the validation panel's box plots and histograms; `curve_fit` with bounds uses
   the trust-region reflective method, not Levenberg–Marquardt; and
   `HistGradientBoostingClassifier` disables early stopping below 10,000 samples, which this
   dataset's ~1,800 rows falls under.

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

All open, all public, all unauthenticated. Verified live on 2026-11-09.

| Source | Used for | Licence |
|---|---|---|
| [ICAR-CICR weekly advisories](https://cicr.org.in/weekly-advisory/) | The label corpus (2026 season, EN + TE) | public |
| [CICR `TC_BL_11`](https://cicr.org.in/wp-content/uploads/2026/04/TC_BL_11.pdf) | Economic Threshold Levels | public |
| [NASA POWER](https://power.larc.nasa.gov/) | Daily meteorology | open |
| [Open-Meteo ERA5 archive](https://open-meteo.com/en/docs/historical-weather-api) | Secondary weather | CC BY 4.0 |
| [Planetary Computer `sentinel-2-l2a`](https://planetarycomputer.microsoft.com/dataset/sentinel-2-l2a) | Sentinel-2 L2A | Copernicus / ESA |
| [Planetary Computer `esa-worldcover`](https://planetarycomputer.microsoft.com/dataset/esa-worldcover) | Cropland mask (v200, 2021) | CC BY 4.0 |
| [geoBoundaries](https://www.geoboundaries.org/) | District and state geometry | CC BY 4.0 |

Attribution for each is rendered in the site footer and in the dashboard's provenance panel, and
every redistributed third-party file carries its licence alongside it.

---

## Licence

Code: **MIT**. Data: see the table above. Typefaces (Fraunces, IBM Plex Sans/Mono): SIL OFL 1.1,
vendored under `site/assets/fonts/`.
