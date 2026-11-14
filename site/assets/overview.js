/* The overview: where is the risk this week?
 *
 * The landing route of the design of record (FP-3). Three panels, one question:
 *
 *   1. the district choropleth — the six advisory districts, ramped by the model's
 *      above-ETL probability for the selected pest and advisory week, each labelled
 *      with its Kapas Kanti class;
 *   2. the validation strip — the model's PR-AUC per pest against the best baseline,
 *      with the cross-validation scheme printed inline;
 *   3. the season timeline — the selected location's weekly risk, with the advisory
 *      weeks marked and the rainfall behind it.
 *
 * The choropleth is drawn in the working CRS (EPSG:32644), the same as the field map,
 * so the two are one coordinate system and the districts line up with the fields.
 */
(function () {
  "use strict";

  var App = window.App;
  var DATA = window.DATA;
  var SVGNS = "http://www.w3.org/2000/svg";

  function el(name, attrs) {
    var node = document.createElementNS(SVGNS, name);
    for (var k in attrs) if (Object.prototype.hasOwnProperty.call(attrs, k)) {
      node.setAttribute(k, attrs[k]);
    }
    return node;
  }

  function num(v, digits) {
    if (v === null || v === undefined || v === "") return "—";
    if (typeof v === "number") {
      return digits === undefined ? v.toLocaleString("en-IN")
        : v.toLocaleString("en-IN", { minimumFractionDigits: digits, maximumFractionDigits: digits });
    }
    return String(v);
  }

  function seqColor(t) {
    var styles = getComputedStyle(document.documentElement);
    var i = Math.max(0, Math.min(7, Math.round(t * 7)));
    return styles.getPropertyValue("--color-seq-" + i).trim() || "#ccc";
  }

  function esc(s) {
    return String(s === null || s === undefined ? "" : s)
      .replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;");
  }

  function walk(coords, visit) {
    if (!coords) return;
    if (typeof coords[0] === "number") { visit(coords); return; }
    for (var i = 0; i < coords.length; i++) walk(coords[i], visit);
  }

  /* ------------------------------------------------------------------ the warangal risk panel (Warangal only) */
  function warangalRisk(host) {
    var risk = App.risk("warangal", App.state.pest, App.state.week);
    var t = risk && risk.risk !== null ? Math.max(0, Math.min(1, risk.risk)) : 0;
    var color = seqColor(t);
    host.innerHTML = "";
    var wrap = document.createElement("div");
    wrap.className = "warangal-risk";
    var svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
    svg.setAttribute("viewBox", "0 0 200 200");
    svg.setAttribute("class", "warangal-risk__svg");
    var path = document.createElementNS("http://www.w3.org/2000/svg", "path");
    var d = null;
    (App.districts || []).forEach(function (x) { if (x.slug === "warangal") d = x; });
    if (d && d.geometry && d.geometry.coordinates) {
      var ring = [];
      function walk(c) { if (typeof c[0] === "number") { ring.push(c); } else { c.forEach(walk); } }
      walk(d.geometry.coordinates);
      if (ring.length) {
        var xs = ring.map(function (p) { return p[0]; });
        var ys = ring.map(function (p) { return p[1]; });
        var x0 = Math.min.apply(null, xs), x1 = Math.max.apply(null, xs);
        var y0 = Math.min.apply(null, ys), y1 = Math.max.apply(null, ys);
        var pad = Math.max(x1 - x0, y1 - y0) * 0.05;
        var sc = 180 / Math.max(x1 - x0 + 2 * pad, y1 - y0 + 2 * pad);
        var mx = (200 - (x1 - x0 + 2 * pad) * sc) / 2;
        var my = (200 - (y1 - y0 + 2 * pad) * sc) / 2;
        var pathD = ring.map(function (p, i) {
          return (i ? "L" : "M") + ((p[0] - x0 + pad) * sc + mx).toFixed(1) + "," +
            ((y1 + pad - p[1]) * sc + my).toFixed(1);
        }).join(" ") + " Z";
        path.setAttribute("d", pathD);
      }
    }
    path.setAttribute("fill", risk ? color : "var(--color-map-bg)");
    path.setAttribute("stroke", "var(--color-ink)");
    path.setAttribute("stroke-width", "1.5");
    svg.appendChild(path);
    var val = document.createElementNS("http://www.w3.org/2000/svg", "text");
    val.setAttribute("x", "100"); val.setAttribute("y", "100");
    val.setAttribute("text-anchor", "middle"); val.setAttribute("dominant-baseline", "middle");
    val.setAttribute("font-family", "var(--font-mono)"); val.setAttribute("font-size", "20");
    val.setAttribute("font-weight", "600");
    val.textContent = risk ? num(risk.risk, 3) : "—";
    svg.appendChild(val);
    wrap.appendChild(svg);

    var note = document.createElement("p");
    note.className = "panel__note";
    note.textContent = (risk && risk.observed === "1" ? "Above ETL this week" : "Below ETL this week") +
      " · " + App.state.pest.replace(/_/g, " ") + " · probability " + (risk ? num(risk.risk, 3) : "—");
    wrap.appendChild(note);

    host.appendChild(wrap);
  }

  /* ------------------------------------------------------------------ the why panel */
  function whyPanel(pest, week) {
    var panel = document.createElement("section");
    panel.className = "panel panel--detail overview__why";
    panel.innerHTML = "<div class=\"panel__head\"><h2 class=\"panel__title\">Why " +
      esc(pest.replace(/_/g, " ")) + " is " + (function () {
        var r = App.risk("warangal", pest, week);
        return r ? num(r.risk, 3) : "—";
      })() + "?</h2></div>";

    var risk = App.risk("warangal", pest, week);
    var weather = (DATA.weather_weekly || []).filter(function (w) {
      return (w.week === week || Number(w.week) === Number(week));
    })[0];

    // composite window for this week
    var uw = (DATA.fusion_report || {})["the advisory week -> the composite window"] || {};
    // map week number -> roman issue
    var weekToIssue = {};
    (DATA.mechanism && DATA.mechanism["the series"] || []).forEach(function (loc) {
      if (loc.district !== "warangal") return;
      (loc.weeks || []).forEach(function (w) { weekToIssue[w.week] = w.issue; });
    });
    var issue = weekToIssue[week];
    var windowIdx = issue ? uw[issue] : null;
    var spectral = (DATA.spectral_weekly || []).filter(function (s) {
      return Number(s.window_index) === Number(windowIdx);
    })[0];

    // stage/das from mechanism
    var mechWeek = null;
    (DATA.mechanism && DATA.mechanism["the series"] || []).forEach(function (loc) {
      if (loc.district !== "warangal") return;
      (loc.weeks || []).forEach(function (w) {
        if (w.week === week || Number(w.week) === Number(week)) mechWeek = w;
      });
    });

    var dl = document.createElement("dl");
    var rows = [];
    if (weather) {
      rows.push(["Avg temperature (7d)", num(weather.tmean_c, 1) + " °C (max " + num(weather.tmax_c, 1) + ")"]);
      rows.push(["Relative humidity (7d)", num(weather.rh_pct, 0) + " %"]);
      rows.push(["Rainfall (7d)", num(weather.rainfall_mm, 1) + " mm"]);
    }
    if (spectral) {
      rows.push(["NDVI (composite)", num(parseFloat(spectral.ndvi_median), 3)]);
      rows.push(["NDRE (red-edge)", num(parseFloat(spectral.ndre_median), 3)]);
      rows.push(["NDMI (moisture)", num(parseFloat(spectral.ndmi_median), 3)]);
    }
    if (mechWeek) {
      var pest = (mechWeek.pests || {})[pest] || {};
      rows.push(["Growth stage", pest.stage || "—"]);
      rows.push(["DAS", pest.das || "—"]);
    }
    rows.push(["Model output", (risk ? num(risk.risk, 3) : "—") + " (" + (risk && risk.observed === "1" ? "above" : "below") + " ETL)"]);

    rows.forEach(function (r) {
      var dt = document.createElement("dt");
      dt.textContent = r[0];
      var dd = document.createElement("dd");
      dd.textContent = r[1];
      dl.appendChild(dt);
      dl.appendChild(dd);
    });
    panel.appendChild(dl);

    var note = document.createElement("p");
    note.className = "panel__note";
    note.textContent = "Inputs the model read. NDVI/NDRE/NDMI are district medians of the composite window.";
    panel.appendChild(note);

    return panel;
  }
  /* ------------------------------------------------------------------ the choropleth (legacy, unused) */
  function choropleth(host) {
    var districts = App.districts;
    if (!districts.length) {
      host.innerHTML = '<p class="detail__empty">No district geometry in this build.</p>';
      return;
    }
    var x0 = Infinity, y0 = Infinity, x1 = -Infinity, y1 = -Infinity;
    districts.forEach(function (d) {
      walk(d.geometry && d.geometry.coordinates, function (p) {
        if (p[0] < x0) x0 = p[0];
        if (p[0] > x1) x1 = p[0];
        if (p[1] < y0) y0 = p[1];
        if (p[1] > y1) y1 = p[1];
      });
    });
    if (!isFinite(x0)) {
      host.innerHTML = '<p class="detail__empty">No district geometry in this build.</p>';
      return;
    }
    var pad = Math.max(x1 - x0, y1 - y0) * 0.03;
    var width = 1000, height = 760;
    /* one scale for both axes, so the districts keep their shape */
    var s = Math.min(width / (x1 - x0 + 2 * pad), height / (y1 - y0 + 2 * pad));
    var marginX = (width - (x1 - x0 + 2 * pad) * s) / 2;
    var marginY = (height - (y1 - y0 + 2 * pad) * s) / 2;
    /* the working CRS is metres, northing up: the screen's y is the other way */
    var tx = function (x) { return (x - (x0 - pad)) * s + marginX; };
    var ty = function (y) { return (y1 + pad - y) * s + marginY; };

    var svg = el("svg", { viewBox: "0 0 " + width + " " + height, role: "img",
      "aria-label": "The advisory districts, shaded by the model's above-ETL probability" });

    districts.forEach(function (d) {
      var path = "";
      walk(d.geometry && d.geometry.coordinates, function (p) {
        path += (path ? " " : "") + tx(p[0]).toFixed(1) + "," + ty(p[1]).toFixed(1);
      });
      var risk = App.risk(d.slug, App.state.pest, App.state.week);
      var t = risk && risk.risk !== null ? Math.max(0, Math.min(1, risk.risk)) : 0;
      var shape = el("path", {
        d: "M" + path + "Z",
        class: "choropleth__district" + (d.slug === App.state.district ? " choropleth__district--selected" : ""),
        fill: risk ? seqColor(t) : "var(--color-map-bg)",
        tabindex: "0",
        role: "button",
        "aria-label": d.slug + ": " + (risk ? num(risk.risk, 3) + " above-ETL probability" : "no risk for this pest and week")
      });
      shape.addEventListener("click", function () {
        App.set({ district: d.slug });
      });
      shape.addEventListener("keydown", function (e) {
        if (e.key === "Enter" || e.key === " ") { e.preventDefault(); App.set({ district: d.slug }); }
      });
      svg.appendChild(shape);
      /* the label: the district's name and its risk */
      var cx = 0, cy = 0, n = 0;
      walk(d.geometry && d.geometry.coordinates, function (p) { cx += p[0]; cy += p[1]; n++; });
      var label = el("text", {
        x: tx(cx / n).toFixed(1), y: ty(cy / n).toFixed(1),
        class: "choropleth__label", "text-anchor": "middle"
      });
      label.textContent = d.slug;
      svg.appendChild(label);
      var value = el("text", {
        x: tx(cx / n).toFixed(1), y: (ty(cy / n) + 16).toFixed(1),
        class: "choropleth__value", "text-anchor": "middle"
      });
      value.textContent = risk ? num(risk.risk, 2) : "—";
      svg.appendChild(value);
    });

    var wrap = document.createElement("div");
    wrap.className = "choropleth";
    wrap.appendChild(svg);
    host.appendChild(wrap);

    /* the legend: a ramp with its ends, and the classes */
    var legend = document.createElement("div");
    legend.className = "legend";
    var ramp = document.createElement("div");
    ramp.className = "legend__ramp";
    for (var i = 0; i < 8; i++) {
      var step = document.createElement("span");
      step.className = "legend__step";
      step.style.background = seqColor(i / 7);
      ramp.appendChild(step);
    }
    var scale = document.createElement("div");
    scale.className = "legend__scale";
    scale.innerHTML = "<span>0</span><span title=\"the model's P(above ETL) per district, from the advisory's own above-ETL labels (weak supervision)\">above-ETL probability ⓘ</span><span>1</span>";
    legend.appendChild(ramp);
    legend.appendChild(scale);
    host.appendChild(legend);
  }

  /* ------------------------------------------------------------------ the season timeline */
  function timeline(host) {
    var series = (DATA.mechanism || {})["the series"] || [];
    var location = null;
    for (var i = 0; i < series.length; i++) {
      if (series[i].district === App.state.district) { location = series[i]; break; }
    }
    if (!location) {
      host.innerHTML = '<p class="detail__empty">No advisory series for this district in this build.</p>';
      return;
    }
    var pest = App.state.pest;
    var weeks = location.weeks;
    if (!weeks.length) {
      host.innerHTML = '<p class="detail__empty">No advisory weeks for ' + location.location + '.</p>';
      return;
    }
    var width = 1000, height = 250;
    var padL = 46, padR = 20, padT = 26, padB = 44;
    var innerW = width - padL - padR;
    var innerH = height - padT - padB;
    /* Two bands on one axis: the rainfall below, the model's probability above. They
     * are different quantities on different scales, and drawing the probability on the
     * millimetre scale would make it look like a rainfall reading. */
    var rainH = innerH * 0.62;
    var probH = innerH * 0.38;
    var maxRain = 10;
    weeks.forEach(function (w) {
      maxRain = Math.max(maxRain, w.rain_actual_mm || 0, w.rain_forecast_mm || 0);
    });
    var step = innerW / Math.max(1, weeks.length);
    var barW = Math.max(3, step * 0.5);
    var svg = el("svg", { viewBox: "0 0 " + width + " " + height, role: "img",
      "aria-label": location.location + ": the weekly rainfall and the model's risk for " + pest });

    /* the rainfall axis */
    for (var g = 0; g <= 4; g++) {
      var value = maxRain * g / 4;
      var y = padT + rainH - (value / maxRain) * rainH;
      svg.appendChild(el("line", { x1: padL, x2: width - padR, y1: y, y2: y, class: "chart__grid" }));
      var tick = el("text", { x: padL - 8, y: y + 4, class: "chart__tick", "text-anchor": "end" });
      tick.textContent = Math.round(value);
      svg.appendChild(tick);
    }
    var axis = el("text", { x: padL - 8, y: padT - 10, class: "chart__axis", "text-anchor": "end" });
    axis.textContent = "mm";
    svg.appendChild(axis);

    weeks.forEach(function (w, i) {
      var cx = padL + step * i + step / 2;
      var barH = ((w.rain_actual_mm || 0) / maxRain) * rainH;
      svg.appendChild(el("rect", {
        x: (cx - barW).toFixed(1), y: (padT + rainH - barH).toFixed(1),
        width: barW.toFixed(1), height: Math.max(0, barH).toFixed(1), class: "chart__bar"
      }));
      /* the forecast: hatched, lighter - never confused with what actually fell */
      var fcH = ((w.rain_forecast_mm || 0) / maxRain) * rainH;
      svg.appendChild(el("rect", {
        x: (cx - barW).toFixed(1), y: (padT + rainH - fcH).toFixed(1),
        width: barW.toFixed(1), height: Math.max(0, fcH).toFixed(1),
        class: "chart__bar chart__bar--forecast"
      }));
      /* the model's probability: its own band, 0 at the bottom and 1 at the top */
      var probability = (w.pests[pest] || {}).probability;
      if (probability !== null && probability !== undefined) {
        var py = padT + probH - probability * probH;
        svg.appendChild(el("circle", {
          cx: cx.toFixed(1), cy: py.toFixed(1), r: 4,
          class: "chart__dot" + (w.pests[pest].above_etl === "1" ? " chart__dot--above" : "")
        }));
      }
      var label = el("text", { x: cx.toFixed(1), y: height - padB + 18, class: "chart__tick",
        "text-anchor": "middle" });
      label.textContent = w.week;
      svg.appendChild(label);
      /* the selected week is marked */
      if (w.week === App.state.week) {
        svg.appendChild(el("rect", {
          x: (cx - step / 2).toFixed(1), y: padT - 14, width: step.toFixed(1),
          height: (rainH + 22).toFixed(1), class: "chart__selected"
        }));
      }
    });
    /* the probability band's own scale, on the right so it cannot collide with the
     * millimetre axis on the left */
    svg.appendChild(el("line", { x1: padL, x2: width - padR, y1: padT, y2: padT, class: "chart__grid" }));
    var one = el("text", { x: width - padR + 6, y: padT + 4, class: "chart__tick", "text-anchor": "start" });
    one.textContent = "1";
    svg.appendChild(one);
    var zero = el("text", { x: width - padR + 6, y: padT + probH + 4, class: "chart__tick", "text-anchor": "start" });
    zero.textContent = "0";
    svg.appendChild(zero);
    var probLabel = el("text", { x: width - padR, y: padT - 10, class: "chart__axis", "text-anchor": "end" });
    probLabel.textContent = "the model's probability";
    svg.appendChild(probLabel);

    var foot = el("text", { x: padL, y: height - 8, class: "chart__axis" });
    foot.textContent = "the advisory's weeks · the bars are the advisory's own rainfall " +
      "(the hatched part is what it forecast) · the dots are the model's probability";
    svg.appendChild(foot);


    var wrap = document.createElement("div");
    wrap.className = "chart";
    wrap.appendChild(svg);
    host.appendChild(wrap);
  }

  /* ------------------------------------------------------------------ the kpi row */
  function fmtDate(iso) {
    if (!iso) return "";
    var m = ["Jan","Feb","Mar","Apr","May","Jun","Jul","Aug","Sep","Oct","Nov","Dec"];
    var p = String(iso).split("-");
    if (p.length !== 3) return iso;
    return (parseInt(p[2], 10) + " " + m[parseInt(p[1], 10) - 1] + " " + p[0]);
  }


  /* ------------------------------------------------------------------ the pesticide panel */
  function fmtAcres(ha) {
    if (ha === null || ha === undefined) return "";
    return (ha * 2.47105).toFixed(2);
  }

  function pesticidePanel() {
    var state = App.state;
    var rows = (DATA.pesticide || []).filter(function (r) {
      return r.pest === state.pest && (r.week === state.week || Number(r.week) === Number(state.week));
    });
    var panel = document.createElement("section");
    panel.className = "panel pesticide-panel";
    var head = document.createElement("div");
    head.className = "panel__head";
    head.innerHTML = "<h2 class=\"panel__title\">Pesticide suggestion</h2>";
    panel.appendChild(head);

    if (!rows.length) {
      var empty = document.createElement("p");
      empty.className = "panel__note";
      empty.textContent = "No pesticide recommendation was published for " +
        state.pest.replace(/_/g, " ") + " in advisory week " + state.week + ".";
      panel.appendChild(empty);
      return panel;
    }

    // deduplicate by product (same product from multiple locations)
    var seen = {};
    var uniq = [];
    rows.forEach(function (r) {
      if (seen[r.product]) return;
      seen[r.product] = true;
      uniq.push(r);
    });

    var note = document.createElement("p");
    note.className = "panel__note";
    var issue = uniq[0].issue_id;
    note.innerHTML = "From the CICR advisory, issue <b>" + esc(issue) + "</b> (" +
      state.pest.replace(/_/g, " ") + "). The dose is the advisory's own number, " +
      "re-published with its source — not a prescription from this model.";
    panel.appendChild(note);

    var perAcre = uniq.filter(function (r) { return r.per_acre === 1; });
    var perLitre = uniq.filter(function (r) { return r.per_acre !== 1; });

    if (perAcre.length) {
      var acreRow = document.createElement("div");
      acreRow.className = "pesticide__acres";
      acreRow.innerHTML = '<label class="field"><span class="field__label">Field size (acres)</span>' +
        '<input type="number" class="input pesticide__acres-input" value="1" min="0.1" step="0.1" ' +
        'aria-label="Field size in acres"></label>';
      panel.appendChild(acreRow);

      var table = document.createElement("table");
      table.className = "pesticide__table";
      var thead = document.createElement("thead");
      thead.innerHTML = "<tr><th>product</th><th>dose / acre</th><th class=\"pesticide__total\">total for field</th></tr>";
      table.appendChild(thead);
      var tbody = document.createElement("tbody");
      perAcre.forEach(function (r) {
        var tr = document.createElement("tr");
        tr.innerHTML = "<td>" + esc(r.product) + "</td>" +
          "<td>" + num(r.dose_value, r.dose_value % 1 === 0 ? 0 : 1) + " " + esc(r.dose_unit) + "</td>" +
          "<td class=\"pesticide__total\" data-dose=\"" + r.dose_value + "\" data-unit=\"" + esc(r.dose_unit) + "\">" +
          num(r.dose_value, r.dose_value % 1 === 0 ? 0 : 1) + " " + esc(r.dose_unit) + "</td>";
        tbody.appendChild(tr);
      });
      table.appendChild(tbody);
      panel.appendChild(table);

      var input = acreRow.querySelector(".pesticide__acres-input");
      function recompute() {
        var acres = parseFloat(input.value);
        if (isNaN(acres) || acres <= 0) acres = 0;
        tbody.querySelectorAll(".pesticide__total").forEach(function (td) {
          var dose = parseFloat(td.dataset.dose);
          var unit = td.dataset.unit;
          var total = dose * acres;
          td.textContent = (total % 1 === 0 ? total.toFixed(0) : total.toFixed(1)) + " " + unit;
        });
      }
      input.addEventListener("input", recompute);
      recompute();
    }

    if (perLitre.length) {
      var mix = document.createElement("p");
      mix.className = "panel__note";
      mix.innerHTML = "<b>Tank mix (per litre of water):</b> " +
        perLitre.map(function (r) {
          return esc(r.product) + " @ " + num(r.dose_value, r.dose_value % 1 === 0 ? 0 : 1) + " " + esc(r.dose_unit);
        }).join(" · ");
      panel.appendChild(mix);
    }

    var src = document.createElement("p");
    src.className = "panel__note panel__note--attribution";
    src.textContent = "Source: CICR advisory issue " + issue + " (span provenance on every row).";
    panel.appendChild(src);

    return panel;
  }

  /* ------------------------------------------------------------------ the view */
  function render() {
    var host = document.getElementById("overview");
    if (!host) return;
    host.innerHTML = "";

    var risk = App.risk("warangal", App.state.pest, App.state.week);

    var head = document.createElement("p");
    head.className = "panel__note";
    head.innerHTML = "Growth of " + App.state.pest.replace(/_/g, " ") + " in Warangal this week: " +
      (risk && risk.observed === "1" ? "above ETL" : "below ETL") + " · probability " +
      (risk ? num(risk.risk, 3) : "—") + ".";
    host.appendChild(head);

    host.appendChild(pesticidePanel());

    var grid = document.createElement("div");
    grid.className = "grid overview__grid";
    host.appendChild(grid);

    var riskPanel = document.createElement("section");
    riskPanel.className = "panel panel--detail overview__risk";
    riskPanel.innerHTML = "<div class=\"panel__head\"><h2 class=\"panel__title\">Warangal risk</h2></div>";
    grid.appendChild(riskPanel);
    var riskHost = document.createElement("div");
    riskPanel.appendChild(riskHost);
    warangalRisk(riskHost);

    var stripPanel = document.createElement("section");
    stripPanel.className = "panel panel--detail overview__strip";
    stripPanel.innerHTML = "<div class=\"panel__head\"><h2 class=\"panel__title\">Why " +
      App.state.pest.replace(/_/g, " ") + " is " + (risk ? num(risk.risk, 3) : "—") + "?</h2></div>";
    grid.appendChild(stripPanel);
    var stripHost = document.createElement("div");
    stripPanel.appendChild(stripHost);
    stripHost.appendChild(whyPanel(App.state.pest, App.state.week));

    var timePanel = document.createElement("section");
    timePanel.className = "panel panel--table";
    timePanel.innerHTML = "<div class=\"panel__head\"><h2 class=\"panel__title\">The season, week by week</h2></div>";
    host.appendChild(timePanel);
    var timeHost = document.createElement("div");
    timePanel.appendChild(timeHost);
    timeline(timeHost);
  }

  window.App = window.App || {};
  window.App.overview = { render: render };
  if (App && App.subscribe) App.subscribe(render);
})();
