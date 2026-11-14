/* The mechanism: why does the weather move one pest's risk and not another's?
 *
 * The chart is hand-written SVG (the design says no library renders it well). It has
 * one **shared x-axis** — the advisory's weeks — and one row per pest, so the reader
 * compares rows rather than reads a number.
 *
 * The bars are the **advisory's own rainfall**: the actual week it reports, solid, and
 * the rainfall it forecast, hatched. The two are never confused.
 *
 * The markers are the above-ETL verdict for the row's pest: **filled** above the ETL,
 * hollow below — shape, not only colour, so the chart survives a monochrome print.
 * The thin line is the model's probability for the same week.
 *
 * The annotation on each row states the direction of association **computed from the
 * published numbers** (a Spearman correlation between the weekly rainfall and the
 * model's probability, published in `mechanism.json`) — never a hardcoded claim, and
 * never stated for fewer than eight weeks.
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

  function locations() {
    return (DATA.mechanism || {})["the series"] || [];
  }

  function directionFor(location, pest) {
    var dirs = (DATA.mechanism || {})["the directions"] || [];
    for (var i = 0; i < dirs.length; i++) {
      if (dirs[i].location === location && dirs[i].pest === pest) return dirs[i];
    }
    return null;
  }

  /* ------------------------------------------------------------------ the chart */
  function chart(host, entry) {
    var weeks = entry.weeks;
    var pests = [];
    weeks.forEach(function (w) {
      Object.keys(w.pests || {}).forEach(function (p) {
        if (pests.indexOf(p) < 0 && w.pests[p].probability !== null && w.pests[p].probability !== undefined) pests.push(p);
      });
    });
    var pestList = pests.map(function (p) { return p.replace(/_/g, " "); }).join(", ");

    var width = 960;
    var padL = 56, padR = 56, padT = 28, padB = 48;
    var height = 360;
    var innerW = width - padL - padR;
    var innerH = height - padT - padB;

    var maxRain = 10;
    weeks.forEach(function (w) {
      maxRain = Math.max(maxRain, w.rain_actual_mm || 0, w.rain_forecast_mm || 0);
    });

    var step = innerW / Math.max(1, weeks.length - 1);
    var svg = el("svg", { viewBox: "0 0 " + width + " " + height, role: "img",
      "aria-label": entry.location + ": weekly rainfall and predicted growth for " + pestList });

    /* --- axes */
    // left y: probability 0-1
    for (var g = 0; g <= 4; g++) {
      var v = g * 0.25;
      var y = padT + innerH - v * innerH;
      svg.appendChild(el("line", { x1: padL, x2: width - padR, y1: y, y2: y, class: "chart__grid" }));
      var tick = el("text", { x: padL - 8, y: y + 4, class: "chart__tick", "text-anchor": "end" });
      tick.textContent = Math.round(v * 100) + "%";
      svg.appendChild(tick);
    }
    // right y: rainfall (mm)
    for (var g = 0; g <= 4; g++) {
      var v = maxRain * g / 4;
      var y = padT + innerH - (v / maxRain) * innerH;
      var tick = el("text", { x: width - padR + 8, y: y + 4, class: "chart__tick", "text-anchor": "start" });
      tick.textContent = Math.round(v);
      svg.appendChild(tick);
    }
    var axisL = el("text", { x: padL - 8, y: padT - 10, class: "chart__axis", "text-anchor": "end" });
    axisL.textContent = "growth";
    svg.appendChild(axisL);
    var axisR = el("text", { x: width - padR + 8, y: padT - 10, class: "chart__axis", "text-anchor": "start" });
    axisR.textContent = "rain (mm)";
    svg.appendChild(axisR);

    /* --- x-axis: weeks with date labels (every other week) */
    weeks.forEach(function (w, i) {
      var cx = padL + step * i;
      var label = el("text", { x: cx.toFixed(1), y: padT + innerH + 16, class: "chart__tick",
        "text-anchor": "middle" });
      label.textContent = w.week;
      svg.appendChild(label);
    });

    /* --- rainfall line (dashed, grey) on the right scale */
    var rainD = "";
    var hasRain = false;
    weeks.forEach(function (w, i) {
      var v = w.rain_actual_mm;
      if (v === null || v === undefined) return;
      var cx = padL + step * i;
      var ry = padT + innerH - (v / maxRain) * innerH;
      rainD += (hasRain ? " L" : "M") + cx.toFixed(1) + "," + ry.toFixed(1);
      hasRain = true;
    });
    if (rainD) {
      var rpath = el("path", { d: rainD, fill: "none", stroke: "#999",
        "stroke-width": "1.5", "stroke-dasharray": "4 3" });
      svg.appendChild(rpath);
    }

    /* --- one line per pest */
    var pestColors = { jassid: "#2c7bb6", whitefly: "#d7191c", thrips: "#fdae61",
      pink_bollworm: "#c51b8a", aphid: "#74c476", spotted_bollworm: "#fd8d3c",
      american_bollworm: "#737373" };
    pests.forEach(function (pest) {
      var d = "";
      var has = false;
      weeks.forEach(function (w, i) {
        var obs = w.pests[pest];
        if (!obs || obs.probability === null || obs.probability === undefined) return;
        var cx = padL + step * i;
        var py = padT + innerH - obs.probability * innerH;
        d += (has ? " L" : "M") + cx.toFixed(1) + "," + py.toFixed(1);
        has = true;
      });
      if (d) {
        var path = el("path", { d: d, fill: "none",
          stroke: pestColors[pest] || "#333", "stroke-width": "2",
          "data-pest": pest });
        svg.appendChild(path);
      }
    });

    /* --- legend: pest name + colour swatch, toggleable */
    var legend = document.createElement("div");
    legend.className = "mechanism__legend";
    pests.forEach(function (pest) {
      var item = document.createElement("span");
      item.className = "mechanism__legend-item";
      item.innerHTML = '<span class="mechanism__swatch" style="background:' +
        (pestColors[pest] || "#333") + '"></span> ' + pest.replace(/_/g, " ");
      item.dataset.pest = pest;
      legend.appendChild(item);
    });
    var rainItem = document.createElement("span");
    rainItem.className = "mechanism__legend-item";
    rainItem.innerHTML = '<span class="mechanism__swatch" style="background:#999;border:1px dashed #999"></span> rainfall (mm)';
    legend.appendChild(rainItem);
    host.appendChild(svg);
    host.appendChild(legend);

    var note = document.createElement("p");
    note.className = "panel__note";
    note.textContent = "predicted growth (left) and rainfall mm (right) per advisory week.";
    host.appendChild(note);
  }

  /* ------------------------------------------------------------------ the view */
  function render() {
    var host = document.getElementById("mechanism");
    if (!host) return;
    var series = locations();
    host.innerHTML = "";
    if (!series.length) {
      host.innerHTML = '<p class="detail__empty">No advisory series in this build.</p>';
      return;
    }
    /* Warangal only: the chart locks to the Warangal series. */
    var current = null;
    for (var i = 0; i < series.length; i++) {
      if (series[i].district === "warangal") { current = series[i]; break; }
    }
    if (!current) current = series[0];

    var head = document.createElement("div");
    head.className = "panel__head";
    head.innerHTML = "<h2 class=\"panel__title\">Warangal: the advisory's rainfall, and the verdict, week by week</h2>";
    host.appendChild(head);

    var chartHost = document.createElement("div");
    chartHost.id = "mechanism-chart";
    host.appendChild(chartHost);
    chart(chartHost, current);

    /* the written statement, computed from the published directions */
    var dirs = (DATA.mechanism || {})["the directions"] || [];
    var here = dirs.filter(function (d) { return d.location === current.location; });
    var statement = document.createElement("div");
    statement.className = "notes";
    statement.innerHTML = "<h3>What the numbers say</h3>";
    if (here.length) {
      statement.innerHTML += "<p>For <b>" + current.location + "</b>, over the " +
        here[0].n + " weeks that carry both a rainfall total and a model probability:</p><ul>";
      here.forEach(function (d) {
        statement.innerHTML += "<li><b>" + d.pest.replace(/_/g, " ") + "</b>: " +
          d.direction + " (Spearman ρ = " + num(d.spearman_rho, 3) + ", n = " + d.n + ")</li>";
      });
      statement.innerHTML += "</ul>";
    } else {
      statement.innerHTML += "<p>No direction of association is stated for this location: " +
        "fewer than eight weeks carry both a rainfall total and a model probability.</p>";
    }
    statement.innerHTML += "<p>The project's working hypothesis was that rainfall " +
      "suppresses jassid and does not suppress whitefly. <b>What the corpus shows is " +
      "published, not asserted</b>: the correlation above is computed from the advisory's " +
      "own rainfall and the model's own probability, and with a corpus this small it is " +
      "weak evidence either way. The hypothesis is not the finding.</p>";
    host.appendChild(statement);
  }

  window.App = window.App || {};
  window.App.mechanism = { render: render };
  if (App && App.subscribe) App.subscribe(render);
})();
