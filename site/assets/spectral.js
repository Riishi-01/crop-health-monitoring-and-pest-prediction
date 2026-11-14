/* The spectral analysis: district-level index time series + per-field overlay.
 *
 * One SVG chart, hand-written. The district median (and IQR band) is the default;
 * clicking a field on the map overlays that field's own series.
 */
(function () {
  "use strict";

  var App = window.App;
  var DATA = window.DATA;

  var W = 960, H = 280, PAD = 48;

  function render() {
    var host = document.getElementById("spectral");
    if (!host) return;
    host.innerHTML = "";

    var sw = DATA.spectral_weekly || [];
    if (!sw.length) {
      host.innerHTML = '<p class="detail__empty">No spectral data in this build.</p>';
      return;
    }

    var state = App.state;
    var key = state.layer === "ndre" ? "ndre_median" :
              state.layer === "ndmi" ? "ndmi_median" : "ndvi_median";
    var p25Key = "ndvi_p25", p75Key = "ndvi_p75";
    if (state.layer === "ndre" || state.layer === "ndmi") {
      p25Key = null; p75Key = null; // IQR only for NDVI
    }

    // available windows sorted
    var windows = sw.slice().sort(function (a, b) { return Number(a.window_index) - Number(b.window_index); });

    function x(i) { return PAD + (i / (windows.length - 1)) * (W - 2 * PAD); }
    function y(v) { return H - PAD - v * (H - 2 * PAD); }

    var svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
    svg.setAttribute("viewBox", "0 0 " + W + " " + H);
    svg.setAttribute("class", "spectral__chart");

    // axes
    var axis = document.createElementNS("http://www.w3.org/2000/svg", "line");
    axis.setAttribute("x1", PAD); axis.setAttribute("y1", H - PAD);
    axis.setAttribute("x2", W - PAD); axis.setAttribute("y2", H - PAD);
    axis.setAttribute("stroke", "var(--color-rule)"); axis.setAttribute("stroke-width", "1");
    svg.appendChild(axis);
    var yAxis = document.createElementNS("http://www.w3.org/2000/svg", "line");
    yAxis.setAttribute("x1", PAD); yAxis.setAttribute("y1", PAD);
    yAxis.setAttribute("x2", PAD); yAxis.setAttribute("y2", H - PAD);
    yAxis.setAttribute("stroke", "var(--color-rule)"); yAxis.setAttribute("stroke-width", "1");
    svg.appendChild(yAxis);

    // y-axis labels
    for (var yi = 0; yi <= 4; yi++) {
      var val = yi * 0.25;
      var t = document.createElementNS("http://www.w3.org/2000/svg", "text");
      t.setAttribute("x", PAD - 8); t.setAttribute("y", y(val) + 4);
      t.setAttribute("text-anchor", "end"); t.setAttribute("class", "chart__axis");
      t.textContent = val.toFixed(2);
      svg.appendChild(t);
    }

    // IQR band (NDVI only)
    if (p25Key && p75Key) {
      var band = "M";
      var hasBand = false;
      windows.forEach(function (w, i) {
        var lo = parseFloat(w[p25Key]), hi = parseFloat(w[p75Key]);
        if (isNaN(lo) || isNaN(hi)) return;
        band += (i === 0 || !hasBand ? "" : " ") + x(i).toFixed(1) + "," + y(hi).toFixed(1);
        hasBand = true;
      });
      // close the band
      var bandPts = [];
      windows.forEach(function (w, i) {
        var lo = parseFloat(w[p25Key]);
        if (isNaN(lo)) return;
        bandPts.push(x(i).toFixed(1) + "," + y(lo).toFixed(1));
      });
      if (hasBand && bandPts.length) {
        var d = band + " L" + bandPts.reverse().join(" L") + " Z";
        var path = document.createElementNS("http://www.w3.org/2000/svg", "path");
        path.setAttribute("d", d);
        path.setAttribute("fill", "var(--color-accent-soft)");
        path.setAttribute("opacity", "0.4");
        path.setAttribute("stroke", "none");
        svg.appendChild(path);
      }
    }

    var lineColor = state.layer === "ndre" ? "#74a9cf" : state.layer === "ndmi" ? "#6baed6" : "#31a354";
    // median line
    var lineD = "";
    var hasLine = false;
    windows.forEach(function (w, i) {
      var v = parseFloat(w[key]);
      if (isNaN(v)) { hasLine = false; return; }
      lineD += (hasLine ? " L" : "M") + x(i).toFixed(1) + "," + y(v).toFixed(1);
      hasLine = true;
    });
    if (lineD) {
      var path = document.createElementNS("http://www.w3.org/2000/svg", "path");
      path.setAttribute("d", lineD);
      path.setAttribute("fill", "none");
      path.setAttribute("stroke", lineColor);
      path.setAttribute("stroke-width", "2");
      svg.appendChild(path);
    }

    // points on the median line
    windows.forEach(function (w, i) {
      var v = parseFloat(w[key]);
      if (isNaN(v)) return;
      var c = document.createElementNS("http://www.w3.org/2000/svg", "circle");
      c.setAttribute("cx", x(i).toFixed(1));
      c.setAttribute("cy", y(v).toFixed(1));
      c.setAttribute("r", "3");
      c.setAttribute("fill", "var(--color-accent)");
      c.setAttribute("title", w.window_start + " – " + w.window_end + ": " + v.toFixed(3));
      svg.appendChild(c);
    });

    // per-field overlay (if a field is selected)
    var sel = state.selected;
    if (sel && App.series && App.series[sel]) {
      var row = App.series[sel];
      var fieldD = "";
      var hasField = false;
      (row.w || []).forEach(function (wi, idx) {
        // find the window index in our windows array
        var wi2 = windows.findIndex(function (w) { return Number(w.window_index) === wi; });
        if (wi2 < 0) return;
        var vals = row[key.replace("_median", "")] || row[key.replace("_median", "")];
        // the field_features arrays use 'ndvi', 'ndre', 'ndmi' (not _median)
        var fieldKey = key === "ndvi_median" ? "ndvi" : key === "ndre_median" ? "ndre" : "ndmi";
        var v = (row[fieldKey] || [])[idx];
        if (v === null || v === undefined) return;
        fieldD += (hasField ? " L" : "M") + x(wi2).toFixed(1) + "," + y(v).toFixed(1);
        hasField = true;
      });
      if (fieldD) {
        var fpath = document.createElementNS("http://www.w3.org/2000/svg", "path");
        fpath.setAttribute("d", fieldD);
        fpath.setAttribute("fill", "none");
        fpath.setAttribute("stroke", "var(--color-ink)");
        fpath.setAttribute("stroke-width", "1.5");
        fpath.setAttribute("stroke-dasharray", "4 3");
        svg.appendChild(fpath);
      }
    }

    // x-axis labels (window index)
    windows.forEach(function (w, i) {
      var t = document.createElementNS("http://www.w3.org/2000/svg", "text");
      t.setAttribute("x", x(i).toFixed(1));
      t.setAttribute("y", H - PAD + 16);
      t.setAttribute("text-anchor", "middle");
      t.setAttribute("class", "chart__axis");
      t.textContent = "w" + w.window_index;
      svg.appendChild(t);
    });

    // title line
    var title = document.createElementNS("http://www.w3.org/2000/svg", "text");
    title.setAttribute("x", PAD);
    title.setAttribute("y", PAD - 12);
    title.setAttribute("class", "chart__title");
    title.textContent = (state.layer === "ndre" ? "NDRE" : state.layer === "ndmi" ? "NDMI22" : "NDVI") +
      " · district median · IQR band" + (sel ? " · " + sel + " overlaid" : "");
    svg.appendChild(title);

    host.appendChild(svg);

    var note = document.createElement("p");
    note.className = "panel__note";
    note.textContent = "district median · IQR band · click a field to overlay its series · gaps are missing windows";
    host.appendChild(note);
  }

  window.App = window.App || {};
  window.App.spectral = { render: render };
  if (App && App.subscribe) App.subscribe(render);
})();
