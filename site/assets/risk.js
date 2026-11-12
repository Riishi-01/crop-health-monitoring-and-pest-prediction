/* The priority view: which fields to visit first, and why.
 *
 * Every number is read from the payload the pipeline published. Nothing here is
 * re-derived in the browser: the page is a report of an executed run.
 *
 * The view says three things, in this order:
 *   1. what the model can actually do (the cross-validation scheme printed inline,
 *      the fold spread, and whether the model beats the prevalence baseline);
 *   2. the fields the fused ranking puts first, with the reason for each;
 *   3. the flight plan for those fields, against the blanket survey of the district.
 *
 * The labels are the advisory's own above-ETL statements. There is no crop-level
 * ground truth in this build, and the view says so at the top.
 */
(function () {
  "use strict";

  var App = window.App;
  var DATA = window.DATA;

  function num(v, digits) {
    if (v === null || v === undefined || v === "") return "—";
    if (typeof v === "number") {
      return digits === undefined ? v.toLocaleString("en-IN")
        : v.toLocaleString("en-IN", { minimumFractionDigits: digits, maximumFractionDigits: digits });
    }
    return String(v);
  }

  function pct(v, digits) {
    if (v === null || v === undefined) return "—";
    return (v * 100).toFixed(digits === undefined ? 1 : digits) + " %";
  }

  function table(head, rows) {
    var h = "<thead><tr>" + head.map(function (c) { return "<th>" + c + "</th>"; }).join("") + "</tr></thead>";
    var b = "<tbody>" + rows.map(function (r) {
      return "<tr>" + r.map(function (c) { return "<td>" + c + "</td>"; }).join("") + "</tr>";
    }).join("") + "</tbody>";
    return "<table>" + h + b + "</table>";
  }

  function esc(s) {
    return String(s === null || s === undefined ? "" : s)
      .replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;");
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

  /* ------------------------------------------------------------------ the model */
  function modelSection() {
    var m = DATA.model_metrics || {};
    var results = m.results || {};
    var meta = m.meta || {};
    if (!results || !Object.keys(results).length) {
      return "<h3>The model</h3><p>No model metrics were published in this build.</p>";
    }
    var html = "<h3>The model</h3>";
    html += "<p>The model is one binary classifier per pest, trained on " +
      num(meta.n_rows) + " location-week-pest rows from " + num(meta.locations) +
      " advisory locations and " + num(meta.weeks) + " advisory weeks. Every metric " +
      "below carries <b>the cross-validation scheme it was measured under</b>: " +
      "leave-one-location-out asks how the model does on a district it has never " +
      "seen, leave-one-week-out asks how it does on a week it has never seen. " +
      "The two are never pooled.</p>";
    html += "<p><b>The labels are weak supervision.</b> They are the advisory's own " +
      "above-ETL statements, with the ETL unit trap applied — there is no crop-level " +
      "ground truth in this build, and a metric measured against them is a measure of " +
      "the advisory's own consistency as much as of the weather.</p>";

    Object.keys(results).forEach(function (pest) {
      var res = results[pest];
      if (res.error) {
        html += "<h4>" + esc(pest) + "</h4><p><b>Not modelled.</b> " + esc(res.error) +
          ". It is recorded rather than dropped.</p>";
        return;
      }
      html += "<h4>" + esc(pest) + " <span class=\"muted\">· " + num(res.n_rows) +
        " rows · " + num(res.n_locations) + " locations · " +
        pct(res.prevalence, 1) + " above ETL</span></h4>";
      var rows = [];
      var byModel = res.results || {};
      Object.keys(byModel).forEach(function (model) {
        var schemes = byModel[model] || {};
        Object.keys(schemes).forEach(function (scheme) {
          var v = schemes[scheme];
          if (!v || v.error) return;
          rows.push([
            esc(MODEL[model] || model),
            "<b>" + esc(SCHEME[scheme] || scheme) + "</b>",
            v.pr_auc === null || v.pr_auc === undefined ? "—" : num(v.pr_auc, 3),
            num(v.precision_at_5, 2),
            num(v.precision_at_10, 2),
            num(v.folds),
            num(v.fold_mean, 3) + " ± " + num(v.fold_std, 3),
            num(v.threshold_median, 3)
          ]);
        });
      });
      html += table(["model", "cross-validation", "PR-AUC", "precision@5", "precision@10",
                     "folds", "the fold spread", "the threshold"], rows);
      var base = (byModel.baseline_prevalence || {}).leave_one_location_out;
      var best = (byModel.hist_gradient_boosting || {}).leave_one_location_out;
      if (base && best && base.pr_auc !== null && best.pr_auc !== null) {
        var better = best.pr_auc > base.pr_auc;
        html += "<p>" + (better
          ? "Under leave-one-location-out the model beats the prevalence baseline (" +
            num(best.pr_auc, 3) + " against " + num(base.pr_auc, 3) + " PR-AUC)."
          : "<b>Under leave-one-location-out the model does <em>not</em> beat the " +
            "prevalence baseline</b> (" + num(best.pr_auc, 3) + " against " +
            num(base.pr_auc, 3) + " PR-AUC). That is a finding about this corpus, not " +
            "a defect to be tuned away: the label panel is small and weakly " +
            "supervised, and for this pest the weather and the calendar do not " +
            "separate the above-ETL weeks from the others.") +
          "</p>";
      }
    });
    return html;
  }

  /* ------------------------------------------------------------------ the labels */
  function auditSection() {
    var a = DATA.label_audit || {};
    if (!a.rows) return "";
    var reasons = a["the quarantine reasons"] || {};
    var rows = Object.keys(reasons).map(function (k) { return [esc(k), num(reasons[k])]; });
    var html = "<h3>The label corpus</h3>";
    html += "<p>" + num(a.rows) + " label rows were read from the advisory's prose, " +
      "of which <b>" + num(a["the rows eligible for training"]) + "</b> are usable for " +
      "training and <b>" + num(a["the rows quarantined"]) + "</b> were held back. " +
      "Nothing was dropped silently: every held-back row carries its reason.</p>";
    if (rows.length) {
      html += table(["why a row was held back", "rows"], rows);
    }
    return html;
  }

  /* ------------------------------------------------------------------ the ranking */
  function rankingSection() {
    var rows = DATA.field_ranking || [];
    if (!rows.length) {
      return "<h3>The visit list</h3><p>No ranking was published in this build.</p>";
    }
    var week = rows.reduce(function (m, r) { return Math.max(m, r.week || 0); }, 0);
    var here = rows.filter(function (r) { return r.week === week; });
    here.sort(function (a, b) {
      if (a.pest !== b.pest) return a.pest < b.pest ? -1 : 1;
      return (a.rank || 0) - (b.rank || 0);
    });
    var html = "<h3>The visit list</h3>";
    html += "<p>The fused score is <b>w × the district's above-ETL probability + " +
      "(1 − w) × the field's within-district percentile of the candidate biotic " +
      "residual</b>, with w = 0.5. The residual is the field's NDVI in the composite " +
      "window minus the district's median NDVI in the same window — the field's own " +
      "condition against its neighbours'. It is a <em>candidate</em>: the system does " +
      "not detect pests from imagery, and every column of the ranking says so. The " +
      "ranking is computed within (district, pest, week) and is never mixed across " +
      "pests. It is a <b>heuristic</b>, not a model.</p>";
    html += "<p>The newest advisory week in the ranking is <b>week " + week + "</b>. " +
      "The composite window behind it is the last one that was <em>complete</em> " +
      "before the advisory's own end date; where the corpus has a cloud hole the most " +
      "recent available window is used and its age is published.</p>";
    var body = here.map(function (r) {
      return [
        "<b>" + esc(r.field_id) + "</b>",
        esc(r.pest),
        num(r.rank),
        num(r.risk, 3),
        num(r.pct, 3),
        num(r.residual, 4),
        "w" + num(r.window) + " (" + num(r.window_age_days) + " d old)",
        num(r.score, 4)
      ];
    });
    html += table(["field", "pest", "rank", "the district's risk",
                   "the residual's percentile", "the residual (NDVI)",
                   "the composite window", "the fused score"], body);
    return html;
  }

  /* ------------------------------------------------------------------ the plan */
  function planSection() {
    var plan = DATA.uav_plan || [];
    if (!plan.length) {
      return "<h3>The flight plan</h3><p>No flight plan was published in this build.</p>";
    }
    var report = DATA.uav_report || {};
    var geo = report["the flight geometry"] || {};
    var totals = plan.filter(function (r) { return r.row_type === "total"; });
    var floors = {};
    totals.forEach(function (r) {
      floors[r.floor_ha] = floors[r.floor_ha] || {};
      floors[r.floor_ha][r.plan_type] = r;
    });
    var html = "<h3>The flight plan</h3>";
    html += "<p>The plan is computed from the visit list against the flight geometry " +
      "of the math engine: " + num(geo.altitude_agl_m, 0) + " m above ground, a " +
      "ground sample distance of <b>" + num(geo.gsd_cm, 1) + " cm/px</b>, a swath of " +
      "<b>" + num(geo.swath_m, 1) + " m</b> and a flight-line spacing of <b>" +
      num(geo.line_spacing_m, 1) + " m</b>, at " + num(geo.flight_speed_m_s, 1) +
      " m/s. The turn and the sortie limit are <b>operating assumptions</b>, not " +
      "citations, and are named as such in the report.</p>";
    var rows = Object.keys(floors).sort().map(function (floor) {
      var f = floors[floor];
      var t = f.targeted, b = f.blanket, bb = f.blanket_block, tb = f.targeted_block;
      var saving = (t && b && b.minutes) ? (1 - t.minutes / b.minutes) * 100 : null;
      return [
        floor + " ha",
        num(t && t.area_ha, 1) + " ha / " + num(t && t.n_fields) + " fields",
        num(t && t.minutes, 1) + " min",
        num(t && t.sorties),
        num(b && b.minutes / 60, 0) + " h",
        num(bb && bb.minutes / 60, 0) + " h",
        num(tb && tb.minutes, 1) + " min",
        saving === null ? "—" : num(saving, 3) + " %"
      ];
    });
    html += table(["the retain floor", "the targeted survey", "the targeted minutes",
                   "the targeted sorties", "the blanket survey (per field)",
                   "the blanket survey (one block)", "the target as one block",
                   "the saving"], rows);
    html += "<p>The blanket survey is the identical computation over the district's " +
      "whole mapped cotton area. The <em>one block</em> column is what a drone would " +
      "actually fly: the per-field computation charges every field four flight lines " +
      "and three turns, whatever its size, so a district of small fields costs more " +
      "than its area needs. The <em>target as one block</em> column is the like-for-like " +
      "number for the targeted set: an operator would group the adjacent fields, and " +
      "for the small fields the per-field plan is the more expensive of the two.</p>";
    return html;
  }

  /* ------------------------------------------------------------------ the view */
  function render() {
    var host = document.getElementById("priority");
    if (!host) return;
    var html = '<div class="notes">';
    html += "<h3>What this is</h3>";
    html += "<p>This page ranks the fields to visit first, and shows the evidence for " +
      "each rank: the model's own cross-validated performance, the label corpus it " +
      "was trained on, the fused ranking, and the flight plan for the fields at the " +
      "top. <b>The satellite field layer exists for Warangal only</b>, so the ranking " +
      "and the plan cover Warangal; the model itself was trained on every advisory " +
      "location that carries labels.</p>";
    html += modelSection();
    html += auditSection();
    html += rankingSection();
    html += planSection();
    html += "</div>";
    host.innerHTML = html;
  }

  window.App = window.App || {};
  window.App.priority = { render: render };
  if (App && App.subscribe) App.subscribe(render);
})();
