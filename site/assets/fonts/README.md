# The vendored faces

Three families, subset to `latin` and `latin-ext`, 220 KB in total.

| family | role | file |
|---|---|---|
| **Fraunces** | the display face — the masthead, the panel titles | `fraunces-latin.woff2`, `fraunces-latin-ext.woff2` |
| **IBM Plex Sans** | the UI face — the body, the labels, the table cells | `plex-sans-latin.woff2`, `plex-sans-latin-ext.woff2` |
| **IBM Plex Mono** | the numeric face — every metric, coordinate, hash and timestamp | `plex-mono-latin.woff2`, `plex-mono-latin-ext.woff2` |

All three are under the **SIL Open Font License 1.1** (Copyright the respective
authors; the licence text is at <https://openfontlicense.org>). The binaries were taken
from the Google Fonts CSS API, which serves the subsetted `woff2` files; the site
itself makes **no runtime request to a font host**, because the page must work with the
network disconnected.

Each file is a **variable** font with a `wght` axis. The two static instances (400 and
600) are declared from the same file in `app.css` — the browser sets the axis to the
declared weight — so one binary serves both weights and the payload stays at 220 KB
rather than 440 KB.

The unicode ranges are Google's own `latin` and `latin-ext` subsets. The page's text is
Latin; the Telugu advisory prose is not rendered in the dashboard, and the symbols the
interface uses (— · × ↑ ↓ ≥) are inside the ranges.
