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

  var SCHEME = {
    leave_one_location_out: "leave-one-location-out",
    leave_one_week_out: "leave-one-week-out"
  };

  var MODEL = {
    hist_gradient_boosting: "gradient boosting",
    logistic_regression: "logistic regression",
    baseline_prevalence: "baseline: prevalence",
    baseline_rainfall: "baseline: rainfall only",
    baseline_stage_calendar: "baseline: stage and calendar"
  };

  function esc(s) {
    return String(s === null || s === undefined ? "" : s)
      .replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;");
  }

  /* ------------------------------------------------------------------ validation */
  function validation() {
    var wc = DATA.worldcover || {};
    var domain = wc.cropland_domain || {};
    var area = (DATA.area_validation || [])[0] || {};
    var water = DATA.water || {};
    var wm = water["the model"] || {};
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
      ["the mapped cropland vs the WorldCover cropland",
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
    html += "<p>The mapped layer is cropland detected from imagery, so it is compared " +
      "with the official cotton area and with the total cropped area, to show the size " +
      "of the gap between what the imagery sees and what the official figures record.</p>";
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

    if (wm["the rows"] !== undefined) {
      html += "<h3>The water model (M-6)</h3>";
      html += "<p>A random forest predicts each field's NDVI anomaly from the " +
        "water-responsive bands; what is left over is the <b>candidate biotic " +
        "residual</b> the map offers as a layer. It is a removal step, and the " +
        "out-of-bag score says how much to trust it.</p>";
      var oob = wm["the out-of-bag score"];
      html += "<p><b>Explained variance in-sample:</b> " +
        num(wm["the explained variance fraction (R²)"], 3) +
        " · <b>out-of-bag:</b> " + (oob === null ? "—" : num(oob, 3)) +
        (oob !== null && Math.abs(oob) < 0.1
          ? " — <b>near zero</b>, so the in-sample fit is memorisation: the residual " +
            "is 'the anomaly minus what the water bands explain in-sample', not a " +
            "validated decomposition. The fused ranking therefore consumes the plain " +
            "anomaly, and the residual is published as a layer with this caveat."
          : "") + "</p>";
      var imps = wm["the feature importances"] || [];
      if (imps.length) {
        html += table(["the feature", "its importance"], imps.map(function (d) {
          return [d.feature, num(d.importance, 3)];
        }));
      }
      var cov = water["the coverage"] || {};
      if (cov.rows) {
        html += "<p><b>Coverage:</b> " + num(cov.with_residual) + " of " + num(cov.rows) +
          " published (field, window) rows carry a residual (" +
          pct(cov.with_residual / cov.rows, 0) + ") — the phase-2 red-edge and SWIR " +
          "bands have gaps, and a row without them is published without a residual " +
          "rather than with a filled one.</p>";
      }
      var missing = wm["the features the engine names that are NOT here"] || {};
      var missKeys = Object.keys(missing);
      if (missKeys.length) {
        html += "<p><b>The engine's features that are not computed:</b><ul>";
        missKeys.forEach(function (k) {
          html += "<li><b>" + esc(k) + "</b> — " + esc(missing[k]) + "</li>";
        });
        html += "</ul></p>";
      }
    }

    html += "</div>";
    return html;
  }

  /* ------------------------------------------------------------------ provenance */
  /* ------------------------------------------------------------------ the model */
  function modelDetail() {
    var metrics = DATA.model_metrics || {};
    var results = metrics.results || {};
    if (!Object.keys(results).length) return "";
    var html = "<h3>The pest model</h3>";
    html += "<p>One classifier per pest, on the location-week-pest rows of the feature " +
      "table. Every number below carries <b>the cross-validation scheme it was " +
      "measured under</b>: <b>leave-one-location-out</b> asks how the model does on a " +
      "district it has never seen, <b>leave-one-week-out</b> on a week it has never " +
      "seen. The two are never pooled — the second leaks the season into the test, " +
      "so its numbers are higher and are reported separately.</p>";
    html += "<p><b>The labels are the advisory's own above-ETL statements</b> — not " +
      "field measurements, so a metric measured against them measures the advisory's " +
      "own consistency as much as the weather.</p>";

    Object.keys(results).forEach(function (pest) {
      var res = results[pest];
      if (res.error) {
        html += "<h4>" + pest.replace(/_/g, " ") + "</h4><p><b>Not modelled.</b> " +
          res.error + ". It is recorded rather than dropped.</p>";
        return;
      }
      html += "<h4>" + pest.replace(/_/g, " ") + " <span class=\"muted\">· " +
        num(res.n_rows) + " rows · " + num(res.n_locations) + " locations · " +
        pct(res.prevalence, 1) + " above ETL</span></h4>";
      var rows = [];
      var byModel = res.results || {};
      Object.keys(byModel).forEach(function (model) {
        var schemes = byModel[model] || {};
        Object.keys(schemes).forEach(function (scheme) {
          var m = schemes[scheme];
          if (!m || m.error) return;
          var cm = m.confusion_matrix || {};
          rows.push([
            esc(MODEL[model] || model),
            "<b>" + esc(SCHEME[scheme] || scheme) + "</b>",
            num(m.pr_auc, 3),
            num(m.precision_at_3, 2) + " / " + num(m.precision_at_5, 2) + " / " + num(m.precision_at_10, 2),
            num(m.recall_at_threshold, 3),
            num(m.folds) + " · " + num(m.fold_mean, 3) + " ± " + num(m.fold_std, 3),
            cm.tp !== undefined ? (num(cm.tp) + " / " + num(cm.fp) + " / " +
              num(cm.fn) + " / " + num(cm.tn)) : "—"
          ]);
        });
      });
      html += table(["model", "cross-validation", "PR-AUC", "precision@3 / @5 / @10",
                     "recall at the threshold", "the folds and the spread",
                     "the confusion matrix (tp / fp / fn / tn)"], rows);

      var base = (byModel.baseline_prevalence || {}).leave_one_location_out;
      var hgb = (byModel.hist_gradient_boosting || {}).leave_one_location_out;
      var logit = (byModel.logistic_regression || {}).leave_one_location_out;
      var calendar = (byModel.baseline_stage_calendar || {}).leave_one_location_out;
      if (base && (hgb || logit)) {
        var best = hgb && logit
          ? ((hgb.pr_auc || 0) >= (logit.pr_auc || 0) ? hgb : logit)
          : (hgb || logit);
        var better = best.pr_auc > base.pr_auc;
        html += "<p>" + (better
          ? "Under leave-one-location-out the model reaches a PR-AUC of " +
            num(best.pr_auc, 3) + " against " + num(base.pr_auc, 3) + " for the " +
            "prevalence baseline"
          : "<b>Under leave-one-location-out the model does not beat the prevalence " +
            "baseline</b>: " + num(best.pr_auc, 3) + " against " + num(base.pr_auc, 3) +
            ". That is a finding about this corpus, not a defect to be tuned away — the " +
            "label panel is small and weakly supervised, and for this pest the weather " +
            "and the calendar do not separate the above-ETL weeks from the others") +
          (calendar
            ? (calendar.pr_auc >= (best.pr_auc || 0)
              ? ", and the <b>stage-and-calendar baseline matches the full model</b> " +
                "(" + num(calendar.pr_auc, 3) + ") — the season carries the signal, not " +
                "the weather"
              : ", while the stage-and-calendar baseline reaches " +
                num(calendar.pr_auc, 3))
            : "") + ".</p>";
      }
    });
    return html;
  }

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

    html += "<h3>What is not built</h3><ul>";
    (meta.not_built || []).forEach(function (s) { html += "<li>" + s + "</li>"; });
    html += "</ul>";

    html += "</div>";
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
    html += "<p>These claims are false and are prohibited everywhere in the project. " +
      "See the README's Honesty section for the full list.</p>";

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
