/* The side panel: the selected field, its season, and where it came from. */
(function () {
  "use strict";

  var App = window.App;

  function esc(s) {
    return String(s === null || s === undefined ? "" : s)
      .replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;");
  }

  function row(k, v) {
    return "<dt>" + k + "</dt><dd>" + esc(v) + "</dd>";
  }

  function render() {
    var host = document.getElementById("detail");
    if (!host) return;
    var state = App.state;
    var f = null;
    App.fields.forEach(function (x) { if (x.id === state.selected) f = x; });

    if (!f) {
      host.innerHTML = '<p class="detail__empty">No field is selected. Click a polygon on ' +
        "the map or a row in the table; the table and the map are two views of one " +
        "selection.</p>";
      return;
    }

    var series = App.series[f.id];

    host.innerHTML =
      '<p class="detail__id">' + esc(f.id) + "</p>" +
      '<dl class="detail__grid">' +
      row("Area", f.area_ha + " ha") +
      row("Class", f.area_class) +
      row("Crop class", f.crop_class ? (App.CROP_NAMES[f.crop_class] || f.crop_class) : "not cropland") +
      row("Peak NDVI", f.peak_ndvi === null ? "—" : Number(f.peak_ndvi).toFixed(3)) +
      row("Start of season", f.sos_doy === null || f.sos_doy === undefined ? "—" : "day " + f.sos_doy + " (" + (f.sos_source || "") + ")") +
      row("Growing season", f.gsl_days === null ? "—" : f.gsl_days + " days") +
      row("Windows above 0.45", f.n_windows_above === null ? "—" : f.n_windows_above + " of " + f.n_windows_used) +
      "</dl>";

    host.innerHTML += '<p class="detail__section">The season</p>';
    if (series && series.ndvi && series.ndvi.length) {
      host.innerHTML += sparkline(series) +
        '<p class="detail__empty">NDVI by composite window. The windows are the ten-day ' +
        "composites of the 2026 season; the record has a six-week hole in the middle of " +
        "the monsoon, so the curve is not continuous.</p>";
    } else {
      host.innerHTML += '<p class="detail__empty">No season series for this field — it ' +
        "is one of the published blocks, whose per-pixel series is not carried in the " +
        "payload.</p>";
    }

    host.innerHTML += '<p class="detail__section">Where it came from</p>' +
      '<dl class="detail__grid">' +
      row("Layer", "Sentinel-2 L2A, 10 m, Element84 Earth Search") +
      row("Grid", "UTM 44 N (EPSG:32644)") +
      row("Criterion", "peak NDVI ≥ 0.45 · a start of season inside the agronomic window or unobservable · a growing season of at least 90 days") +
      row("Clip", "inside the district polygon, not its bounding box") +
      row("Opening", "one morphological iteration, to break the one-pixel bridges") +
      "</dl>";
  }

  function sparkline(series) {
    var vals = series.ndvi.map(function (v) { return v === null ? NaN : v; });
    var w = 320, h = 74, pad = 6;
    var xs = series.w;
    var n = vals.length;
    if (!n) return "";
    var x = function (i) { return pad + (n === 1 ? 0 : i * (w - 2 * pad) / (n - 1)); };
    var y = function (v) { return h - pad - v * (h - 2 * pad); };

    var d = "", started = false;
    vals.forEach(function (v, i) {
      if (isNaN(v)) { started = false; return; }
      d += (started ? "L" : "M") + x(i).toFixed(1) + " " + y(v).toFixed(1);
      started = true;
    });

    var dots = "", missing = "";
    vals.forEach(function (v, i) {
      if (isNaN(v)) {
        missing += '<text x="' + x(i).toFixed(1) + '" y="' + (h / 2) + '" text-anchor="middle" ' +
          'font-size="10" fill="var(--color-ink-faint)" font-family="var(--font-mono)">·</text>';
        return;
      }
      dots += '<circle cx="' + x(i).toFixed(1) + '" cy="' + y(v).toFixed(1) + '" r="2.4" ' +
        'fill="var(--color-accent)"></circle>';
      dots += '<text x="' + x(i).toFixed(1) + '" y="' + (h - 1) + '" text-anchor="middle" ' +
        'font-size="8" fill="var(--color-ink-faint)" font-family="var(--font-mono)">w' +
        xs[i] + "</text>";
    });

    return '<svg class="detail__spark" viewBox="0 0 ' + w + " " + h +
      '" role="img" aria-label="NDVI by composite window">' +
      '<line x1="' + pad + '" y1="' + (h - pad) + '" x2="' + (w - pad) + '" y2="' + (h - pad) +
      '" stroke="var(--color-rule)"></line>' +
      '<path d="' + d + '" fill="none" stroke="var(--color-accent)" stroke-width="1.6"></path>' +
      dots + missing + "</svg>";
  }

  App.detail = { render: render };
})();
