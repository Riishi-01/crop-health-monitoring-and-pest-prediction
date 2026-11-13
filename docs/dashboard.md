# The dashboard

The interactive report for the Warangal AOI. Static, offline-capable, no framework and
no build step ([ADR-0006](../plan/docs/adr/0006-no-frontend-framework-or-build-step.md)).

```
site/index.html        the shell and the seven routes
site/assets/app.css    the token layer: colour, space, type, the grid
site/assets/app.js     the state, the router, the filters, the chrome
site/assets/map.js     the SVG map: the outline, the polygons, the legend, the scale bar
site/assets/table.js   the sortable, filterable, exportable table
site/assets/detail.js  the side panel: the selected field, its season, its provenance
site/assets/overview.js  the landing page: the choropleth, the validation strip, the timeline
site/assets/mechanism.js the bespoke SVG mechanism chart
site/assets/risk.js    the priority page: the model, the labels, the visit list, the plan
site/assets/notes.js   the validation, the provenance and the limits pages
site/data/geo.js       the geometry payload   (window.GEO)
site/data/bundle.js    the data payload       (window.DATA)
```

Open `site/index.html` from the file system — there is no server and no network request.
`make serve` serves it over HTTP if you prefer.

## The routes

| route | what it answers | the data behind it |
|---|---|---|
| `#/overview` | where is the risk this week? | the district choropleth ramped by the model's probability, the validation strip, the season timeline |
| `#/fields` | which fields, and what state are they in? | the field layer, the per-window NDVI series |
| `#/priority` | which fields first, and why? | the model's cross-validated metrics with the scheme inline, the label audit, the fused visit list, the flight plan against the blanket survey |
| `#/mechanism` | why does the weather move one pest and not another? | the advisory's own rainfall and its forecast, the above-ETL verdict per pest, the model's probability, and the Spearman direction of association |
| `#/validation` | can I trust these numbers? | the WorldCover check, the area reconciliation, the radiometry assertion, the classification, and every stage of the pest pipeline |
| `#/provenance` | where did every number come from? | the advisory corpus with its hashes, the extraction audit, the artefact manifest, the validation report, what is not built |
| `#/limits` | what can this not do? | the stated limits, the prohibited claims, the references |

The **three global filters** — pest, advisory week and district — are in the sticky bar,
they are in the URL hash, and they drive every panel at once. The *composite window* is a
fourth control and a different thing: it is the satellite's 10-day window, not the
advisory's week.

The **pest** routes of the design of record are now built: the advisory parser, the
label audit, the feature table, the per-pest model, the fusion and the UAV plan are in
`#/priority`. What is still missing is stated rather than faked — the satellite layer
exists for **Warangal only**, so the ranking and the flight plan cover Warangal, and
the four tiered districts the English advisory does not write about have no prose and
therefore no labels. `#/provenance` lists what is missing.

## The filters

**Three, and they drive every panel at once**: **pest** (the four with metrics),
**advisory week** (the 22 issues, with their dates) and **district** (six). A fourth
control, the **composite window**, selects the satellite's 10-day window — a different
thing from the advisory's week, and labelled as such. The map layer picks the ramp. The
state lives in the URL hash, so every view is a shareable link.

## The map

An **SVG**, not a tile map. The payload's geometry is published in the working CRS
(UTM 44 N, EPSG:32644) — a planar grid in metres — so the SVG `viewBox` *is* the
projection: no tile server, no API key, no vendored mapping library, and it prints.

* the wheel zooms about the cursor, a double click zooms in, and the scale bar follows
  the zoom;
* the arrow keys walk the fields in the table's order, so the selection is reachable
  without a pointer;
* the ramp's domain is **robust** (the 2nd and 98th percentile), because a handful of
  pixels with a near-zero red reflectance would otherwise flatten the scale.

## The payload

| file | what it carries | budget |
|---|---|---|
| `site/data/geo.js` | the district outlines and 6 000 field polygons | 4.06 MB of 6 MB |
| `site/data/bundle.js` | the field series, the validation, the classification, the limits | 0.87 MB of 3 MB |

The payload was **28 MB** before it was measured and trimmed. Three things did it: the
coordinates are integers (the grid is 10 m aligned, so nothing is lost), the JSON is
compact (it is a machine file, not a document), and the map's rings are simplified again
at 30 m — the layer's own 10 m rings are right for measurement and wrong for a map.

## The optional online basemap (AM-017)

A toggle in the map's tool row, **off by default**. The map is complete without it, and
the site makes no request to a tile host until the reader asks — the only remote
reference in the whole page.

The tiles are OSM raster tiles, and the tile grid is a Web Mercator grid while the
map's coordinates are UTM metres, so the two do not mix. The publisher projects each
tile's corners into the working CRS and writes the tile's own affine into the payload;
the browser then places the tiles with a matrix and needs **no projection code at
all**. 1 143 tiles are published (two zooms per district, a third for the district that
carries the field layer).

`tools/check_site.py` asserts that the basemap is the *only* remote host in the payload,
that the toggle exists, and that it defaults to off.

## The faces

Three families, vendored: **Fraunces** (display), **IBM Plex Sans** (UI) and
**IBM Plex Mono** (the numbers). 220 KB in total, subset to `latin` and `latin-ext`,
each a variable file that serves both the 400 and the 600 instance. All three are under
the SIL Open Font License 1.1; see `site/assets/fonts/README.md`.

The point of vendoring them is not the licence but the **network**: a Google Fonts
request would break the offline rule, and a machine without the faces installed would
silently get a substitute.

## The contracts, checked in CI

`python3 tools/check_site.py` asserts seven rules, each of which has been broken once:

1. **no remote reference in the site's source** — the site works with the network
   disconnected. The one documented exception is the optional basemap's tile template,
   which lives in the payload and is opt-in;
2. **the payload budget** — 6 MB and 3 MB;
3. **one coordinate system** — the geometry is in the working CRS, and the payload says so;
4. **the four component states** — loading, empty and error are all reachable;
5. **the element contract** — every id the scripts reach for exists, and every route has
   a view and a link;
6. **the basemap is opt-in** — the toggle exists, it defaults to off, and the only remote
   host in the payload is the tile server;
7. **the faces are vendored** — the three families are declared and every `@font-face`
   points at a file that exists.

`node tools/check_table.js` exercises what a screenshot cannot: the filter, the sort and
the CSV export, against the published payload.

## What is published, and what is not

The payload caps the field layer at 6 000 geometries — every contiguous cropland block
(the geometry a reader looks at) and the largest individual fields — **plus the visit
set**: the union of the top ten per (pest, week) is always published, whatever the cap
would have kept, because a dashboard that names a field the map cannot draw is not
answering its own question (this build publishes 6 044). The full layer of 55 193
components stays in the repository as `data/curated/field_geometry.geojson` and
`field_table.csv`.

### The map's layers

| layer | what it ramps by | the caveat printed in the legend |
|---|---|---|
| Peak NDVI, Area, Growing season, Start of season | the field's own phenology | — |
| Crop class | the per-pixel WorldCover class | — |
| **Biotic residual (M-6)** | − the per-window water residual, so *darker = worse than the water model expects* | the forest's out-of-bag score is ≈ 0, so this is a removal step, not a validated decomposition |
| **NDRE (window)** | the red-edge NDVI of the selected composite window | per window; empty where the phase-2 bands had no data |
| **NDMI22 (window)** | the canopy-moisture index of the selected composite window | per window; empty where the phase-2 bands had no data |

The three windowed layers read the composite window the filter bar selects, and a
window the field was not observed in is drawn empty rather than filled.

### The water model (M-6)

A random forest predicts each field's NDVI anomaly from the water-responsive bands
(NDI45, NDMI₂₂, the red-edge ratio, NDRE, and the raw red / NIR / SWIR₂₂ — §7.2 of the
math engine, with `swir22` for the unmeasured `swir16`, and **GRVI not computed**
because the green band was never read). What is left over is the *candidate biotic
residual*. The numbers that must be read first are on the validation page:

- **in-sample R² 0.547, out-of-bag −0.019** — near zero, so the in-sample fit is
  memorisation, and the residual is "the anomaly minus what the water bands explain
  in-sample", not a validated decomposition;
- **coverage 26.7 %** of published (field, window) rows carry a residual (12 690 of
  47 609) — the phase-2 bands have gaps, and a row without them is published without a
  residual rather than with a filled one;
- the **fused ranking consumes the plain anomaly**, not this residual — the reason is
  recorded in `fusion_report.json` ("the residual the ranking consumes").

`make water` rebuilds the model; the weak label is the advisory's moisture-stress flag
per district-week (Warangal carries none in this corpus, so the stressed/other
comparison is legitimately empty and is stated as such).
