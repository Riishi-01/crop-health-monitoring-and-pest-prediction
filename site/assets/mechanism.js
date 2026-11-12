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
        if (pests.indexOf(p) < 0) pests.push(p);
      });
    });
    /* the pests with the most weeks first, so the readable rows are on top */
    pests.sort(function (a, b) {
      var ca = weeks.filter(function (w) { return w.pests[a]; }).length;
      var cb = weeks.filter(function (w) { return w.pests[b]; }).length;
      return cb - ca;
    });

    var width = 1180;
    var padL = 132, padR = 330, padT = 30, padB = 40;
    var barH = 86;                 /* the rainfall band */
    var rowH = 42;
    var rowsTop = padT + barH + 30;
    var height = rowsTop + pests.length * rowH + padB;
    var innerW = width - padL - padR;

    var maxRain = 10;
    weeks.forEach(function (w) {
      maxRain = Math.max(maxRain, w.rain_actual_mm || 0, w.rain_forecast_mm || 0);
    });
    var step = innerW / Math.max(1, weeks.length);
    var barW = Math.max(3, step * 0.46);

    var svg = el("svg", { viewBox: "0 0 " + width + " " + height, role: "img",
      "aria-label": entry.location + ": the advisory's weekly rainfall and the above-ETL " +
        "verdict for each pest" });

    /* --- the rainfall band, with its axis */
    for (var g = 0; g <= 4; g++) {
      var value = maxRain * g / 4;
      var y = padT + barH - (value / maxRain) * barH;
      svg.appendChild(el("line", { x1: padL, x2: width - padR, y1: y, y2: y, class: "chart__grid" }));
      var tick = el("text", { x: padL - 8, y: y + 4, class: "chart__tick", "text-anchor": "end" });
      tick.textContent = Math.round(value);
      svg.appendChild(tick);
    }
    var axis = el("text", { x: padL - 8, y: padT - 12, class: "chart__axis", "text-anchor": "end" });
    axis.textContent = "rainfall (mm)";
    svg.appendChild(axis);

    weeks.forEach(function (w, i) {
      var cx = padL + step * i + step / 2;
      var h = ((w.rain_actual_mm || 0) / maxRain) * barH;
      svg.appendChild(el("rect", { x: (cx - barW).toFixed(1),
        y: (padT + barH - h).toFixed(1), width: barW.toFixed(1),
        height: Math.max(0, h).toFixed(1), class: "chart__bar" }));
      var fh = ((w.rain_forecast_mm || 0) / maxRain) * barH;
      svg.appendChild(el("rect", { x: (cx - barW).toFixed(1),
        y: (padT + barH - fh).toFixed(1), width: barW.toFixed(1),
        height: Math.max(0, fh).toFixed(1), class: "chart__bar chart__bar--forecast" }));
    });

    /* --- one row per pest, sharing the rainfall band's x-axis */
    pests.forEach(function (pest, row) {
      var y = rowsTop + row * rowH;
      svg.appendChild(el("line", { x1: padL, x2: width - padR, y1: (y - 18).toFixed(1),
        y2: (y - 18).toFixed(1), class: "chart__rowrule" }));
      var name = el("text", { x: padL - 12, y: (y + 6).toFixed(1), class: "chart__rowname",
        "text-anchor": "end" });
      name.textContent = pest.replace(/_/g, " ");
      svg.appendChild(name);

      /* the probability: a thin line of dots on the row's own scale, 0 to 1 */
      var points = [];
      weeks.forEach(function (w, i) {
        var observation = w.pests[pest];
        if (!observation) return;
        var cx = padL + step * i + step / 2;
        var probability = observation.probability;
        if (probability === null || probability === undefined) return;
        var py = y - 16 - probability * 12;
        points.push(cx.toFixed(1) + "," + py.toFixed(1));
        svg.appendChild(el("circle", { cx: cx.toFixed(1), cy: py.toFixed(1), r: 1.8,
          class: "chart__prob" }));
      });
      if (points.length > 1) {
        svg.appendChild(el("polyline", { points: points.join(" "), class: "chart__problines" }));
      }

      /* the above-ETL markers: filled above, hollow below - shape, not only colour */
      weeks.forEach(function (w, i) {
        var observation = w.pests[pest];
        if (!observation) return;
        if (observation.above_etl === null || observation.above_etl === undefined) return;
        var cx = padL + step * i + step / 2;
        var above = String(observation.above_etl) === "1";
        svg.appendChild(el("circle", { cx: cx.toFixed(1), cy: (y + 6).toFixed(1), r: 4.2,
          class: "chart__marker" + (above ? " chart__marker--above" : "") }));
      });

      /* the annotation: the direction, computed from the published numbers */
      var direction = directionFor(entry.location, pest);
      var note = el("text", { x: width - padR + 14, y: (y + 6).toFixed(1), class: "chart__note" });
      if (direction) {
        var arrow = direction.spearman_rho > 0.15 ? "↗" : (direction.spearman_rho < -0.15 ? "↘" : "→");
        note.textContent = "rain " + arrow + " " + pest.replace(/_/g, " ") + " risk · ρ = " +
          num(direction.spearman_rho, 2) + " (n = " + direction.n + ")";
      } else {
        note.textContent = "no direction stated — too few weeks";
      }
      svg.appendChild(note);
    });

    /* --- the shared x-axis, under the last row */
    var axisY = rowsTop + pests.length * rowH + 2;
    weeks.forEach(function (w, i) {
      var cx = padL + step * i + step / 2;
      if (i % 2 !== 0) return;
      var label = el("text", { x: cx.toFixed(1), y: axisY + 14, class: "chart__tick",
        "text-anchor": "middle" });
      label.textContent = w.week;
      svg.appendChild(label);
    });
    var foot = el("text", { x: padL, y: axisY + 32, class: "chart__axis" });
    foot.textContent = "the advisory's weeks · the bars are what fell, the hatched bars " +
      "are what the advisory forecast";
    svg.appendChild(foot);

    var wrap = document.createElement("div");
    wrap.className = "chart chart--mechanism";
    wrap.appendChild(svg);
    host.appendChild(wrap);

    var key = document.createElement("p");
    key.className = "panel__note";
    key.innerHTML = "<b>Filled</b> marker: above the ETL. <b>Hollow</b>: below it. " +
      "The thin line is the model's probability for the same week (0 to 1, on the row's " +
      "own scale). The annotation is a Spearman correlation between the advisory's " +
      "weekly rainfall and the model's probability, computed by the pipeline and " +
      "published — not a claim written into the page.";
    host.appendChild(key);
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
    var current = series[0];
    for (var i = 0; i < series.length; i++) {
      if (series[i].district === App.state.district) { current = series[i]; break; }
    }

    var head = document.createElement("div");
    head.className = "panel__head";
    head.innerHTML = "<h2 class=\"panel__title\">The advisory's rainfall, and the verdict, week by week</h2>";
    host.appendChild(head);

    var picker = document.createElement("label");
    picker.className = "field";
    var caption = document.createElement("span");
    caption.className = "field__label";
    caption.textContent = "The advisory location";
    var select = document.createElement("select");
    select.className = "field__control";
    select.id = "m-location";
    picker.appendChild(caption);
    picker.appendChild(select);
    host.appendChild(picker);
    series.forEach(function (s) {
      var option = document.createElement("option");
      option.value = s.location;
      option.textContent = s.location + " · " + s.weeks.length + " weeks";
      if (s.location === current.location) option.selected = true;
      select.appendChild(option);
    });
    select.addEventListener("change", function () {
      /* the location is a view-local choice: the chart redraws with it */
      var chosen = series.filter(function (s) { return s.location === select.value; })[0];
      if (!chosen) return;
      var chartHost = document.getElementById("mechanism-chart");
      if (chartHost) {
        chartHost.innerHTML = "";
        chart(chartHost, chosen);
      }
    });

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
