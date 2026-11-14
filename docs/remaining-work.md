# The remaining work

A single list of what is left, in the order it should be done, with the reason each
item is on the list and what "done" means for it. Every item is either a piece of the
design of record that is not built, a defect that is known, or a decision that is still
open. Nothing here is "nice to have": each item is either promised in the SRS, listed
in the data contract, or needed to make the dashboard answer the question the project
exists for.

The plan (as of 2026-11-12):

| | |
|---|---|
| **now** | nothing is open in the build: the AOI is **Warangal only**, the dashboard, the model and the M-6 residual are done, and the five-district acquisition was taken and then stopped by the author (see C) |
| **next** | the practical tool: WP5 (prediction → pesticide join + acreage calculator) and WP6 (dashboard reframe) from section F |
| **open** | the districts the advisory does not write about (D2); the artefacts the contract lists but the build does not produce (D4); WP3 (thermal windows, deferred) |

---

## A · The dashboard

| # | what | why it is on the list | done when | state |
|---|---|---|---|---|
| **A1** | The payload carries the pests, the advisory weeks, the mechanism series, the advisory issues and the artefact manifest | the design's bundle contract (`03-frontend-and-map.md` §7) names `meta.pests`, `meta.weeks`, `mechanism` and `provenance`; none of them were published | `window.DATA` carries them and the checks assert it | **done** (`mechanism.py`, AD-022) |
| **A2** | The **pest** selector (AM-001) | pest, week and district are the three global filters that drive every panel (FP-4) | the filter bar carries it, the URL carries it, and every panel follows it | **done** |
| **A3** | The **advisory week** selector (AM-002) | as above — the site had the *composite window*, which is a different thing | as above | **done** |
| **A4** | `#/overview` — the landing route | the design's landing route: the district choropleth ramped by the above-ETL probability, the mechanism strip, the validation summary strip, the season timeline | the route exists, is the landing route, and answers "where is the risk this week?" | **done** |
| **A5** | `#/mechanism` — the bespoke SVG chart | the centrepiece of the scientific argument | the chart renders with the rainfall bars (actual solid, forecast hatched), the above-ETL markers (shape, not only colour), one shared x-axis across the pest rows, and a Spearman-derived direction annotation per row | **done** |
| **A6** | `#/validation` — the per-pest model detail | the model beside the three baselines, the precision@k, the recall at the threshold, the confusion matrix, the fold spread, and a plain-language sentence per pest | the validation page carries it, with **the CV scheme printed on the panel** | **done** |
| **A7** | `#/provenance` — the corpus, the audit, the manifest | AM-013, AM-014 | the route carries the issue list with the SHA-256s, the audit summary and the artefact manifest | **done** (the raw text with the highlighted spans is **not** — it needs the raw prose published) |
| **A8** | The map and the table carry the risk | the design's layer set is fused score · NDVI · NDRE · NDMI₂₂ · NDI45 · candidate biotic residual; the site has NDVI, area, GSL, SOS and crop class | the map ramps by the selected pest's score, the top-N fields are outlined and labelled, and the table carries the rank, the residual, the district score and the fused score | **done, with two stated caveats** — the residual and the NDRE/NDMI₂₂ layers ramp **per composite window** (the filter bar selects it), not by a single season aggregate; and the ranking itself consumes the **plain anomaly**, not the M-6 residual, because the forest does not generalise out of bag (OOB ≈ −0.02) and the residual covers only 13–65 % of fields per window (`fusion_report.json` · "the residual the ranking consumes"). The map's fused-score layer is the design's fused score only for the visit set — the top ten — because the rest of the fields' scores are not published; the visit-set fields are outlined and carry their rank on the map, and the table's rank · residual · district risk · fused score columns carry the visit set and show an em dash everywhere else. The publish cap now **forces the visit set into the geometry** (6 044 published of the 6 000 cap), because a dashboard that names a field the map cannot draw is not answering its own question |
| **A9** | The CI checks for the new routes | the site has element-contract, budget and state checks | `make check-site` fails when a route, an element or a payload key goes missing | **done** — and the key check (`App.<key>`, `DATA.<key>`) catches the one-character typos that no reader sees |

**A8 depends on B1**: the residual per field does not exist yet (see below).

---

## B · The rest of Warangal (the satellite half)

| # | what | why | done when | state |
|---|---|---|---|---|
| **B1** | **M-6, the water-variance removal** — the random forest on the red-edge bands, per field | the candidate biotic residual is *the* field-level signal the whole ranking rests on; today the residual is the field's NDVI minus the district median, with no water variance removed | the residual is per field per window, published, and the map ramps by it | **done, published with its caveat** — `water.py` computes the per-field per-window features (433 630 rows, 55 193 fields, peak 2.66 GiB), fits the forest (in-sample R² 0.547, **OOB −0.019 — near zero, so the in-sample fit is memorisation**), and writes the residual back to `field_features.csv` (122 190 rows carry one; 13–65 % coverage per window, the phase-2 bands have gaps). The report (`water_model.json`, AD-023) carries the reading, and the validation page prints it. **The ranking does not consume the residual** — see A8; the fusion consumes it only when M-6 is validated. GRVI is not computed (the green band was never read); `swir22` stands in for the unmeasured `swir16`, both stated in the report |
| **B2** | The field features per field per composite (NDRE, NDMI₂₂, NDI45, GRVI, the water residual) | the design's `field_index` payload; without it the map cannot offer NDRE / NDMI / NDI45 | `data/curated/field_features.*` exists and the bundle carries it | **done** — `field_features.csv` (AD-013) carries per field per window: ndi45, ndmi22, red_edge_ratio, ndre, nir, red, swir22, the anomaly and the water residual; the bundle carries `res`/`ndre`/`ndmi` arrays for the 6 044 published fields (null where the phase-2 bands had no data). GRVI is not computed — the green band was never read |
| **B3** | The composite windows the cloud hole closed | 21 Jun – 8 Sep was never observable; nothing can be done about it | **closed — nothing to do**; the record says so | closed |
| **B4** | The area reconciliation at the 0.5 ha and 1.0 ha floors | the retain floor is 0.1 ha; the decision was to report at all three | the reconciliation table carries the three floors | **open** — the UAV plan already reports at all three; the area table does not |

---

## C · The other five districts — and the budget

**Resolved on 2026-11-13, then reversed the same day: the AOI is Warangal only.**

The author first took option C1 — raise the cap and acquire the five districts. The
scene indexes were built (1 445 scenes) and the batch plans measured the true ledger
charge: karimnagar 3.84, mahabubnagar 6.44, adilabad 7.92, khammam 8.83, wardha 13.36
— **40.39 GiB** together. The cap went 12 → 26 (a stale estimate) → 56 GiB (the
measured need), and the acquisition ran: **karimnagar completed both phases,
mahabubnagar completed phase 1 and part of phase 2, charging 9.60 GiB**, before the
author stopped it — **the AOI is Warangal only**.

The standing state:

- the cap is **22 GiB** — the 20.55 GiB actually spent plus the ~1.4 GiB of incidental
  headroom the original cap carried — so the mechanical enforcement itself refuses any
  further other-district read;
- the **charges stand**: the downloads really happened, the spent bytes stay spent, and
  the ledger's `cap_history` records every step with its timestamp;
- the partial composites (`data/raw/composite/karimnagar`, `…/mahabubnagar`) and the
  five districts' scene indexes **stay on disk, untracked and unpublished** — nothing
  was deleted, but nothing outside Warangal enters the curated layer, the model or the
  dashboard;
- the five districts remain in the "no satellite layer in this build" state the
  dashboard already shows, honestly.

---

## D · The science that is not finished

| # | what | why | done when |
|---|---|---|---|
| **D1** | **whitefly and pink bollworm do not beat the prevalence baseline** (0.237 vs 0.312; 0.245 vs 0.387) | published, not tuned away; the corpus is small and weakly supervised | more labels would fix it — which means the other districts (C) or the other-language editions (D2) |
| **D2** | The four tiered districts the English advisory does not write about — Khammam, Karimnagar, Mahabubnagar, Wardha | they have rainfall but **no prose**, so no labels; the English advisory simply does not cover them | the Telugu / Hindi editions are parsed and translated, or the gap is stated as permanent |
| **D3** | The **American bollworm** is never reported by the advisory | it is in the ETL table and in the five in-scope pests, but the corpus never mentions it | it stays "not modelled" until an advisory reports it; the row must stay in the metrics |
| **D4** | The fitted model artefact (AD-011), the advisory flags (AD-012) and the feature dictionary (AD-009) | the data contract lists them; they are not produced | the artefacts exist, or the contract says they are not produced in this build |

---

## F · The spectral pest model and the pesticide suggestion (the corrected framing)

| # | what | why | done when | state |
|---|---|---|---|---|
| **F1** | WP1 — the district spectral weekly table | the enabler for the spectral model and the inputs panel | `spectral_weekly.csv` exists (AD-024) | **done** (`spectral.py`, 10 windows) |
| **F2** | WP2 — the spectral pest model (two-model comparison) | the research thesis: does the spectral signature add signal beyond weather + stage? | `spectral_model.json` exists (AD-025) | **done** — the single-class finding is published: above-ETL has one class in Warangal's weeks, so the model comparison is not computable; the correlation (NDMI ρ = +0.53 for jassid, NDVI ρ ≈ 0) is the honest evidence |
| **F3** | WP3 — pest-specific thermal windows | the literature says the temperature effect is pest-specific and non-linear | the main model retrains with thermal-window features and reports A vs A′ | **deferred** — only worth the churn if WP2 justifies it; the weather model already beats the baselines for jassid and thrips |
| **F4** | WP4 — the pesticide table with per-acre doses | the per-acre suggestion is extraction, not modelling; the data is in the corpus | `pesticide_table.csv` exists (AD-026) with span provenance | **done** (`pesticide.py`, 424 rows, 195 per-acre, 58 products) |
| **F5** | WP5 — the prediction → suggestion join + the acreage calculator | the practical deliverable: dose × acres, client-side | the overview shows the advisory's pesticide with per-acre dose and a quantity calculator | **open** |
| **F6** | WP6 — the dashboard as the practical tool | the corrected framing: stage + temp + humidity + spectral → predicted pest → pesticide with dose | the overview states the §3 sentence; the ML Model page carries the inputs panel; the visit-set framing is demoted | **open** |

| # | what | why | state |
|---|---|---|---|
| **E1** | The goal state's task table is **stale** | `make goal` marks S2.1–S3.2 as unfinished because it looks for `.parquet` artefacts while the pipeline writes `.csv` | **done** — the table names the artefacts the pipeline writes, and the stages carry their measured results |
| **E2** | The data contract's remaining mismatches | AD-009, AD-012, AD-013, AD-016 and AD-018 have drifted from the implementation | **open** — AD-016 and AD-018 are updated; AD-013 is rewritten as the implemented `field_features.csv` and AD-023 (`water_model.json`) is added; AD-009 (the feature dictionary) and AD-012 (the advisory flags) are still not produced |
| **E3** | The SRS schedule | Fri 13 Nov: the dashboard v1, the offline export, the tier gate at 12:00 | **open** — the dashboard v1 is built; the tier gate and the other districts are not |
| **E4** | The remaining districts' advisories | the corpus has 374 files across 10 languages; only the English editions are parsed | **open** — the Telugu and Hindi editions carry the four districts the English one does not (D2) |

---

## What is *not* on the list

- **The UAV plan's interactive parameter panel** (AM-011) and the flight-line overlay —
  deferred at the author's instruction. The plan itself is computed and published; the
  dashboard shows the numbers.
- **A soil module, a pheromone-trap layout and a variable-rate prescription** — the SRS
  marks them *Could*, and the soil one is barred from being a pest-model input in v1.
- **A plotly dependency** — the site is dependency-free by ADR-0006 as built; the charts
  are hand-written SVG, which is also what the mechanism chart wants.
