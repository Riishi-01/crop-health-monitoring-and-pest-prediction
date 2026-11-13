/* The priority view: which fields to visit first, and why.
 *
 * Every number is read from the payload the pipeline published. Nothing here is
 * re-derived in the browser: the page is a report of an executed run.
 *
 * The view says three things, in this order:
 *   1. the fields the fused ranking puts first — the visit set — with the reason
 *      for each rank, following the pest · week · district filters;
 *   2. what the model can actually do (the cross-validation scheme printed inline,
 *      the fold spread, and whether the model beats the prevalence baseline);
 *   3. the label corpus those numbers stand on.
 *
 * The UAV flight plan is OUT OF SCOPE (dropped by the author's decision): the
 * computed artefact stays in the repository, but nothing is published here.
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
      return "<h3>The visit set</h3><p>No ranking was published in this build.</p>";
    }
    var state = App.state;
    var week = state.week;
    var scope = rows.filter(function (r) {
      return r.week === week && r.pest === state.pest && r.district === state.district;
    });
    var html = "<h3>The visit set</h3>";
    if (!scope.length) {
      /* the selected (pest, week, district) has no rows: the newest week this pest
       * was ranked in is shown instead, and the substitution is stated */
      week = rows.reduce(function (m, r) { return Math.max(m, r.week || 0); }, 0);
      scope = rows.filter(function (r) {
        return r.week === week && r.pest === state.pest && r.district === state.district;
      });
      html += "<p class=\"muted\">week " + week + " is the newest the ranking carries " +
        "for " + esc(state.pest) + " in " + esc(state.district) + ".</p>";
    }
    if (!scope.length) {
      html += "<p>No fields are ranked for this pest and district in this build.</p>";
      return html;
    }
    scope.sort(function (a, b) { return (a.rank || 0) - (b.rank || 0); });
    /* one line of method, then the list. The long form lives on #/limits. */
    html += "<p class=\"muted\">fused = w × the district's above-ETL probability + " +
      "(1 − w) × the field's within-district percentile of the candidate biotic " +
      "residual, w = 0.5 — a heuristic, not a model. ⓘ</p>";
    var list = scope.map(function (r) {
      return '<li class="visit__row" data-field="' + esc(r.field_id) + '" tabindex="0" role="button">' +
        "<b>" + num(r.rank) + "</b> " + esc(r.field_id) +
        " <b>fused " + num(r.score, 3) + "</b>" +
        " = risk " + num(r.risk, 3) + " + residual pct " + num(r.pct, 2) +
        ' <span class="muted">· residual ' + num(r.residual, 3) +
        " · w" + num(r.window) + " (" + num(r.window_age_days) + " d old)</span></li>";
    });
    html += '<ol class="visit">' + list.join("") + "</ol>";
    html += "<p class=\"muted\">click or press Enter to see a field on the map.</p>";
    return html;
  }

  /* ------------------------------------------------------------------ the view */
  function render() {
    var host = document.getElementById("priority");
    if (!host) return;
    var html = '<div class="notes">';
    html += "<h3>What this is</h3>";
    html += "<p>This page ranks the fields to visit first, and shows the evidence for " +
      "each rank: the fused ranking, the model's own cross-validated performance, " +
      "and the label corpus it was trained on. <b>The satellite field layer exists " +
      "for Warangal only</b>, so the ranking covers Warangal; the model itself was " +
      "trained on every advisory location that carries labels. The UAV flight plan " +
      "is out of scope in this build.</p>";
    html += rankingSection();
    html += modelSection();
    html += auditSection();
    html += "</div>";
    host.innerHTML = html;
    host.querySelectorAll("[data-field]").forEach(function (li) {
      function go() { App.set({ selected: li.dataset.field }); window.location.hash = "#/fields"; }
      li.addEventListener("click", go);
      li.addEventListener("keydown", function (e) {
        if (e.key === "Enter" || e.key === " ") { e.preventDefault(); go(); }
      });
    });
  }

  window.App = window.App || {};
  window.App.priority = { render: render };
  if (App && App.subscribe) App.subscribe(render);
})();
