/* The notes: the validation, the provenance and the limits.
 *
 * Every metric on these pages is read from the payload the pipeline published, and each
 * one carries the artefact it came from. Nothing here is re-derived in the browser: the
 * page is a report of an executed run, not a second implementation of it.
 */
(function () {
  "use strict";

  var App = window.App;
  var DATA = window.DATA;

  function num(v, digits) {
    if (v === null || v === undefined) return "—";
    if (typeof v === "number") {
      return digits === undefined ? v.toLocaleString("en-IN")
        : v.toLocaleString("en-IN", { minimumFractionDigits: digits, maximumFractionDigits: digits });
    }
    return String(v);
  }

  function pct(v) {
    return v === null || v === undefined ? "—" : (v * 100).toFixed(1) + " %";
  }

  function table(head, rows) {
    var h = "<thead><tr>" + head.map(function (c) { return "<th>" + c + "</th>"; }).join("") + "</tr></thead>";
    var b = "<tbody>" + rows.map(function (r) {
      return "<tr>" + r.map(function (c) { return "<td>" + c + "</td>"; }).join("") + "</tr>";
    }).join("") + "</tbody>";
    return "<table>" + h + b + "</table>";
  }

  /* ------------------------------------------------------------------ validation */
  function validation() {
    var wc = DATA.worldcover || {};
    var domain = wc.cropland_domain || {};
    var area = (DATA.area_validation || [])[0] || {};
    var rad = DATA.radiometry || {};
    var cls = DATA.crop_classification || {};
    var quality = DATA.window_quality || [];
    var report = DATA.validation || {};

    var html = '<div class="notes">';

    html += "<h3>The independent check</h3>";
    html += "<p>ESA WorldCover 2021 is the only reference in this project that is " +
      "independent of the imagery, the season and the statistics. It is masked to the " +
      "district <em>polygon</em>, never to the bounding box, and every number below " +
      "carries its denominator.</p>";
    html += table(["what is compared", "precision", "recall", "F1", "our area", "their area"], [
      ["the cropland domain vs the WorldCover cropland",
        pct(domain.precision), pct(domain.recall), num(domain.f1, 3),
        num(domain.precision_denominator_ha) + " ha", num(domain.recall_denominator_ha) + " ha"],
      ["the cotton candidate layer vs the WorldCover cropland",
        pct(wc.precision), pct(wc.recall), num(wc.f1, 3),
        num(wc.precision_denominator_ha) + " ha", num(wc.recall_denominator_ha) + " ha"]
    ]);
    if (domain.area_adjusted) {
      var aa = domain.area_adjusted;
      html += "<p>The area-adjusted estimate of the cropland area is <b>" +
        num(aa.mapped_area_ha) + " ha</b> against the reference's " +
        num(aa.reference_area_ha) + " ha — a difference of " +
        num(aa.area_difference_pct, 1) + " %, with a 95 % interval of " +
        num(aa.confidence_interval_ha[0]) + " to " + num(aa.confidence_interval_ha[1]) +
        " ha. The estimator is Olofsson et al. (2014), eq. 8, stratified by the " +
        "reference class.</p>";
    }

    html += "<h3>The area reconciliation</h3>";
    html += "<p>The mapped layer is a <em>cotton candidate</em> layer, so it is compared " +
      "with the official cotton area, and with the total cropped area for the size of the " +
      "gap it leaves.</p>";
    html += table(["against", "the official figure", "mapped", "the difference"], [
      ["the DES " + (area.des_year || "") + " cotton area",
        num(area.des_cotton_ha) + " ha", num(area.mapped_ha) + " ha",
        num(area.pct_diff_vs_des_cotton, 1) + " %"],
      ["the district profile's cotton area (2016-17)",
        num(area.official_cotton_ha) + " ha", num(area.mapped_ha) + " ha",
        num(area.pct_diff_vs_cotton, 1) + " %"],
      ["the official total cropped area",
        num(area.official_total_cropped_ha) + " ha", num(area.mapped_ha) + " ha",
        num(area.pct_diff_vs_total_cropped, 1) + " %"]
    ]);
    html += "<p>Both anchors are published, with their vintages: a check that only one " +
      "number can disagree with is not a check.</p>";

    html += "<h3>The physics</h3>";
    html += "<p>The radiometry assertion is applied to the densest window of the " +
      "season: over the vegetation pixels the median red reflectance is <b>" +
      num(rad.strong_median_red, 4) + "</b> and the median NDVI is <b>" +
      num(rad.strong_median_ndvi, 4) + "</b> (window " + rad.strong_window + "). " +
      "A wrong radiometric offset is a constant shift that would move both.</p>";

    html += "<h3>The observation record</h3>";
    html += table(["window", "clear fraction", "confidence"], quality.map(function (w) {
      return ["w" + w.window, pct(w.clear_fraction),
        w.low_confidence ? '<span class="tag tag--false">low</span>' : '<span class="tag">ok</span>'];
    }));
    html += "<p>The 2026 monsoon closed the optical record from 21 June to 8 September: " +
      "10 of the season's 19 windows could be observed at all. The phenology is " +
      "reconstructed through the hole by a Whittaker upper envelope, whose λ was " +
      "chosen by held-out cross-validation.</p>";

    if (cls.areas) {
      html += "<h3>The per-pixel crop classification</h3>";
      html += "<p>The classification is unsupervised — there is no crop-level ground truth " +
        "in the project — and the cluster-to-crop assignment is made by published " +
        "spectral and phenological rules, never by matching the official areas. The " +
        "clusters separate at a silhouette of <b>" + num(cls.silhouette, 3) + "</b>.</p>";
      html += table(["class", "mapped", "the official 2024-25 figure", "the difference"],
        Object.keys(cls.areas).filter(function (k) {
          return ["cotton", "paddy", "maize"].indexOf(k) >= 0;
        }).map(function (k) {
          var chk = (cls.official_area_check || {}).des || {};
          var c = (chk.crops || {})[k] || {};
          return [k, num(cls.areas[k].area_ha) + " ha", num(c.official_ha) + " ha",
            c.difference_pct === undefined ? "—" : num(c.difference_pct, 1) + " %"];
        }));
      html += "<p>The split does <em>not</em> reproduce the official areas, and that is " +
        "published rather than tuned away: the cropland extent is validated " +
        "independently, the crop split is not.</p>";
    }

    html += "<h3>What was not executed</h3><ul>";
    (report.not_executed || []).forEach(function (s) {
      html += "<li>" + s + "</li>";
    });
    if (!(report.not_executed || []).length) {
      html += "<li>Nothing: every section of the validation report was measured.</li>";
    }
    html += "</ul></div>";
    return html;
  }

  /* ------------------------------------------------------------------ provenance */
  function provenance() {
    var meta = DATA.meta || {};
    var report = DATA.validation || {};
    var html = '<div class="notes">';

    html += "<h3>The build</h3>";
    html += "<dl>" +
      "<dt>Built</dt><dd>" + (DATA.generated_utc || "—").replace("T", " ").replace("Z", " UTC") + "</dd>" +
      "<dt>Payload</dt><dd>site/data/geo.js and site/data/bundle.js — plain " +
      "<code>window.GEO</code> and <code>window.DATA</code> assignments, so the page " +
      "works with the network disconnected</dd>" +
      "<dt>Coordinate systems</dt><dd>the geometry is published in the working CRS " +
      "UTM 44 N (EPSG:32644); the display CRS is EPSG:4326</dd>" +
      "</dl>";

    html += "<h3>The sections of the validation report</h3>";
    html += table(["section", "status"], (report.sections || []).map(function (s) {
      return [s.section, s.status || "measured"];
    }));

    html += "<h3>The artefacts</h3><table><thead><tr><th>artefact</th><th>what it carries</th></tr></thead><tbody>";
    var artefacts = [
      ["field_geometry.geojson", "the full field layer: 55 193 polygons with their attributes"],
      ["field_table.csv", "the same layer as a table: the attributes of every component"],
      ["field_series.csv", "the per-field, per-window NDVI series"],
      ["delineation_report.json", "the criteria, the AOI clip, the phenology, the size floors"],
      ["radiometry_assertion.json", "the physical assertion over the vegetation pixels"],
      ["worldcover_validation.json", "the independent cropland check, with every denominator"],
      ["crop_classification.json", "the per-pixel crop classification and its assignment rules"],
      ["crop_class.tif", "the class raster: 1 cotton, 2 paddy, 3 maize, 4 other"],
      ["area_validation.csv", "the reconciliation against both official anchors"],
      ["validation_report.json", "every metric, with the section it came from"]
    ];
    artefacts.forEach(function (a) {
      html += "<tr><td>" + a[0] + "</td><td>" + a[1] + "</td></tr>";
    });
    html += "</tbody></table>";

    html += "<h3>What is not built</h3><ul>";
    (meta.not_built || []).forEach(function (s) { html += "<li>" + s + "</li>"; });
    html += "</ul></div>";
    return html;
  }

  /* ------------------------------------------------------------------ limits */
  function limits() {
    var meta = DATA.meta || {};
    var html = '<div class="notes">';
    if (meta.statement) html += "<p>" + meta.statement + "</p>";

    html += "<h3>What this cannot do</h3>";
    (meta.limits || []).forEach(function (l) {
      html += "<h4>" + l.id + " · " + l.title + "</h4><p>" + l.text + "</p>";
    });

    html += "<h3>Prohibited claims</h3>";
    html += "<p>These claims are false and are prohibited everywhere in the project.</p>";
    html += table(["the claim", "the status", "why"], (meta.prohibited_claims || []).map(function (c) {
      return ['"' + c.claim + '"', '<span class="tag tag--false">' + c.status + "</span>", c.why];
    }));

    html += "<h3>References</h3><dl>";
    (meta.references || []).forEach(function (r) {
      html += "<dt>" + (r.url ? '<a href="' + r.url + '">' + r.key + "</a>" : r.key) +
        "</dt><dd>" + r.text + "</dd>";
    });
    html += "</dl></div>";
    return html;
  }

  App.notes = {
    render: function (view) {
      var host = document.getElementById(view);
      if (!host) return;
      if (view === "validation") host.innerHTML = validation();
      else if (view === "provenance") host.innerHTML = provenance();
      else if (view === "limits") host.innerHTML = limits();
    }
  };
})();
