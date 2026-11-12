# The dashboard

The interactive report for the Warangal AOI. Static, offline-capable, no framework and
no build step ([ADR-0006](../plan/docs/adr/0006-no-frontend-framework-or-build-step.md)).

```
site/index.html        the shell and the four routes
site/assets/app.css    the token layer: colour, space, type, the grid
site/assets/app.js     the state, the router, the filters, the chrome
site/assets/map.js     the SVG map: the outline, the polygons, the legend, the scale bar
site/assets/table.js   the sortable, filterable, exportable table
site/assets/detail.js  the side panel: the selected field, its season, its provenance
site/assets/notes.js   the validation, the provenance and the limits pages
site/data/geo.js       the geometry payload   (window.GEO)
site/data/bundle.js    the data payload       (window.DATA)
```

Open `site/index.html` from the file system — there is no server and no network request.
`make serve` serves it over HTTP if you prefer.

## The routes

| route | what it answers | the data behind it |
|---|---|---|
| `#/fields` | which fields, and what state are they in? | the field layer, the per-window NDVI series |
| `#/validation` | can I trust these numbers? | the WorldCover check, the area reconciliation, the radiometry assertion, the classification |
| `#/provenance` | where did every number come from? | the validation report's sections, the artefact list, what is not built |
| `#/limits` | what can this not do? | the stated limits, the prohibited claims, the references |

The **pest** routes of the design of record (`#/overview`, `#/mechanism`, `#/plan`) are
**absent**, not faked: the advisory parser, the label audit, the feature table, the
per-pest model, the fusion and the UAV plan are not built. The masthead says so, and
`#/provenance` lists what is missing.

## The filters

Three, and they drive every panel at once: **district** (six), **map layer** (the ramp:
peak NDVI, area, growing season, start of season, crop class) and **composite window**
(the ten observed windows of the season, each with its clear fraction). The state lives
in the URL hash, so every view is a shareable link.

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

## The contracts, checked in CI

`python3 tools/check_site.py` asserts five rules, each of which has been broken once:

1. **no remote reference** — the site works with the network disconnected;
2. **the payload budget** — 6 MB and 3 MB;
3. **one coordinate system** — the geometry is in the working CRS, and the payload says so;
4. **the four component states** — loading, empty and error are all reachable;
5. **the element contract** — every id the scripts reach for exists, and every route has
   a view and a link.

## What is published, and what is not

The payload caps the field layer at 6 000 geometries — every contiguous cropland block
(the geometry a reader looks at) and the largest individual fields. The full layer of
55 193 components stays in the repository as `data/curated/field_geometry.geojson` and
`field_table.csv`.
