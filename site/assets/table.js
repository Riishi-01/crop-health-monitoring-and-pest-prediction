/* The field table: sortable, filterable, exportable.
 *
 * The table and the map are two views of one selection: clicking a row selects the
 * polygon, and clicking a polygon selects the row.
 */
(function () {
  "use strict";

  var App = window.App;
  var INITIAL = 5, STEP = 10;

  var COLUMNS = [
    { key: "id", label: "Field", align: "left", get: function (f) { return f.id; } },
    { key: "area_ha", label: "Area (ha)", align: "right", get: function (f) { return f.area_ha; } },
    { key: "area_class", label: "Class", align: "left", get: function (f) { return f.area_class; } },
    { key: "crop_class", label: "Crop", align: "left", get: function (f) {
        return f.crop_class ? (App.CROP_NAMES[f.crop_class] || "—") : "not cropland"; },
      /* the CSV carries the name, not the class code */
      csv: function (f) { return f.crop_class ? (App.CROP_NAMES[f.crop_class] || "") : "not cropland"; } },
    { key: "peak_ndvi", label: "Peak NDVI", align: "right", get: function (f) { return f.peak_ndvi; } },
    { key: "sos_doy", label: "SOS (day)", align: "right", get: function (f) { return f.sos_doy; } },
    { key: "gsl_days", label: "GSL (d)", align: "right", get: function (f) { return f.gsl_days; } },
    { key: "n_windows_above", label: "Windows above", align: "right", get: function (f) { return f.n_windows_above; } }
  ];

  function filtered() {
    var state = App.state;
    var q = state.q.trim().toLowerCase();
    var rows = App.fields.filter(function (f) {
      if (f.district !== state.district) return false;
      if (q && String(f.id).toLowerCase().indexOf(q) < 0) return false;
      if (state.facets.minarea && !(f.area_ha >= 0.5)) return false;
      if (state.facets.blocks && f.area_class !== "block") return false;
      if (state.facets.crops && !f.crop_class) return false;
      if (state.facets.cotton && f.crop_class !== 1) return false;
      return true;
    });
    var dir = state.dir === "asc" ? 1 : -1;
    var col = null;
    COLUMNS.forEach(function (c) { if (c.key === state.sort) col = c; });
    if (col) {
      rows.sort(function (a, b) {
        var va = col.get(a), vb = col.get(b);
        if (va === null || va === undefined) return 1;
        if (vb === null || vb === undefined) return -1;
        if (typeof va === "number" && typeof vb === "number") return (va - vb) * dir;
        return String(va).localeCompare(String(vb)) * dir;
      });
    }
    return rows;
  }

  function cell(f, col) {
    var v = col.get(f);
    if (v === null || v === undefined) return "—";
    if (col.key === "area_ha") return Number(v).toFixed(2);
    if (col.key === "peak_ndvi") return Number(v).toFixed(3);
    if (col.key === "crop_class") {
      return '<span class="swatch" style="background:' + cropColor(f.crop_class) + '"></span>' + v;
    }
    return String(v);
  }

  function cropColor(code) {
    var styles = getComputedStyle(document.documentElement);
    if (!code) return styles.getPropertyValue("--color-rule").trim();
    return styles.getPropertyValue("--color-cat-" + Math.min(4, Math.max(1, code))).trim();
  }

  function render() {
    var host = document.getElementById("tablewrap");
    var note = document.getElementById("table-note");
    if (!host) return;
    var state = App.state;
    var sig = state.district + "|" + state.pest + "|" + state.week + "|" + state.q + "|" +
      JSON.stringify(state.facets) + "|" + state.sort + "|" + state.dir;
    if (state._tableSig !== sig) { state.rowsVisible = INITIAL; state._tableSig = sig; }
    var rows = filtered();

    if (!rows.length) {
      host.innerHTML = '<p class="detail__empty" style="padding:24px">' +
        (state.q || state.facets.minarea || state.facets.blocks || state.facets.crops || state.facets.cotton
          ? "No field matches this filter. Clear the search or the facet chips."
          : "No fields are published for " + state.district + " in this build.") + "</p>";
      if (note) note.textContent = "";
      return;
    }

    var head = "<thead><tr>";
    COLUMNS.forEach(function (c) {
      var sorted = state.sort === c.key;
      var aria = sorted ? ' aria-sort="' + (state.dir === "asc" ? "ascending" : "descending") + '"' : "";
      head += "<th" + aria + '><button type="button" data-sort="' + c.key + '">' +
        c.label + (sorted ? (state.dir === "asc" ? " ↑" : " ↓") : "") + "</button></th>";
    });
    head += "</tr></thead>";

    if (state.rowsVisible === undefined) state.rowsVisible = INITIAL;
    var shown = rows.slice(0, state.rowsVisible || INITIAL);
    var body = "<tbody>";
    shown.forEach(function (f) {
      var sel = f.id === state.selected ? ' aria-selected="true"' : "";
      body += "<tr" + sel + ' data-id="' + f.id + '" tabindex="0">';
      COLUMNS.forEach(function (c) {
        body += '<td style="text-align:' + c.align + '">' + cell(f, c) + "</td>";
      });
      body += "</tr>";
    });
    body += "</tbody>";

    var moreBtn = "";
    if ((state.rowsVisible || INITIAL) < rows.length) {
      moreBtn = '<button type="button" class="button" data-action="more" style="margin-top:var(--space-3)">Load 10 more</button>';
    }
    host.innerHTML = "<table>" + head + body + "</table>" + moreBtn;
    var mb = host.querySelector("[data-action=more]");
    if (mb) mb.addEventListener("click", function () {
      App.set({ rowsVisible: (state.rowsVisible || INITIAL) + STEP });
    });

    host.querySelectorAll("[data-sort]").forEach(function (btn) {
      btn.addEventListener("click", function () {
        var key = btn.dataset.sort;
        var dir = state.sort === key && state.dir === "desc" ? "asc" : "desc";
        App.set({ sort: key, dir: dir });
      });
    });
    host.querySelectorAll("tr[data-id]").forEach(function (tr) {
      tr.addEventListener("click", function () { App.set({ selected: tr.dataset.id }); });
      tr.addEventListener("keydown", function (e) {
        if (e.key === "Enter" || e.key === " ") { e.preventDefault(); App.set({ selected: tr.dataset.id }); }
      });
    });

    if (note) {
      var parts = [];
      var parts = [];
      var shownN = state.rowsVisible || INITIAL;
      parts.push(shownN >= rows.length
        ? rows.length.toLocaleString("en-IN") + " fields"
        : "showing " + shownN + " of " + rows.length.toLocaleString("en-IN") +
          " matching fields");
      if (state.selected && !shown.some(function (f) { return f.id === state.selected; })) {
        parts.push("the selected field " + state.selected +
          " is outside this view — sort or filter to bring it into view");
      }
      note.innerHTML = parts.join(" · ");
    }
  }

  function exportCsv() {
    var rows = filtered();
    var head = COLUMNS.map(function (c) { return c.label; }).join(",");
    var body = rows.map(function (f) {
      return COLUMNS.map(function (c) {
        var v = c.csv ? c.csv(f) : c.get(f);
        if (v === null || v === undefined) return "";
        var s = String(v);
        return /[",\n]/.test(s) ? '"' + s.replace(/"/g, '""') + '"' : s;
      }).join(",");
    }).join("\n");
    var csv = head + "\n" + body + "\n";
    var blob = new Blob([csv], { type: "text/csv;charset=utf-8" });
    var url = URL.createObjectURL(blob);
    var a = document.createElement("a");
    a.href = url;
    a.download = "cotton-ews-" + App.state.district + "-fields.csv";
    document.body.appendChild(a);
    a.click();
    document.body.removeChild(a);
    setTimeout(function () { URL.revokeObjectURL(url); }, 2000);
  }

  App.table = { render: render, exportCsv: exportCsv, filtered: filtered };
})();
