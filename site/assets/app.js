/* The state, the router and the chrome.
 *
 * There is no framework and no build step (ADR-0006): the page is committed as it is,
 * and the state lives in the URL hash, so every view is a shareable link.
 */
(function () {
  "use strict";

  var GEO = window.GEO || {};
  var DATA = window.DATA || {};

  /* ------------------------------------------------------------------ the layers */
  var CROP_NAMES = { 1: "cotton", 2: "paddy", 3: "maize", 4: "other" };

  var LAYERS = [
    { id: "ndvi", label: "Peak NDVI", ramp: "seq", unit: "",
      get: function (f) { return f.peak_ndvi; },
      fmt: function (v) { return v === null || v === undefined ? "—" : v.toFixed(3); } },
    { id: "area", label: "Area", ramp: "seq", unit: "ha",
      get: function (f) { return f.area_ha; },
      fmt: function (v) { return v === null || v === undefined ? "—" : v.toFixed(2) + " ha"; } },
    { id: "gsl", label: "Growing season", ramp: "seq", unit: "days",
      get: function (f) { return f.gsl_days; },
      fmt: function (v) { return v === null || v === undefined ? "—" : v + " days"; } },
    { id: "sos", label: "Start of season", ramp: "seq", unit: "day of the season",
      get: function (f) { return f.sos_doy; },
      fmt: function (v) { return v === null || v === undefined ? "—" : "day " + v; } },
    { id: "crop", label: "Crop class (per pixel)", ramp: "cat", unit: "",
      get: function (f) { return f.crop_class; },
      fmt: function (v) { return v ? (CROP_NAMES[v] || "not cropland") : "not cropland"; } },
    /* the M-6 layers: per field, per **composite window** — they read the window the
     * filter bar selects, and are empty where the phase-2 bands had no data. The
     * residual is ramped as its negative, so *darker* means the field looks worse
     * than the water model explains — the operationally interesting tail. */
    { id: "residual", label: "Biotic residual (M-6)", ramp: "seq", unit: "NDVI units",
      windowed: true,
      note: "OOB ≈ 0 — a removal step, not a decomposition ⓘ",
      note_full: "the field's NDVI anomaly minus what the water-responsive bands explain in-sample; darker = the field looks worse than the water model expects. The forest's out-of-bag score is ≈ 0, so this is a removal step, not a validated decomposition.",
      get: function (f) { var v = App.at(f, "res"); return v === null ? null : -v; },
      fmt: function (v) { return v === null || v === undefined ? "—" : (-v).toFixed(3); } },
    { id: "ndre", label: "NDRE (window)", ramp: "seq", unit: "",
      windowed: true,
      note: "the red-edge NDVI of the selected composite window (the 20 m red-edge band).",
      get: function (f) { return App.at(f, "ndre"); },
      fmt: function (v) { return v === null || v === undefined ? "—" : v.toFixed(3); } },
    { id: "ndmi", label: "NDMI22 (window)", ramp: "seq", unit: "",
      windowed: true,
      note: "the canopy-moisture index of the selected composite window (the SWIR 22 band).",
      get: function (f) { return App.at(f, "ndmi"); },
      fmt: function (v) { return v === null || v === undefined ? "—" : v.toFixed(3); } },
    { id: "ndvi", label: "NDVI (window)", ramp: "seq", unit: "",
      windowed: true,
      note: "the NDVI of the selected composite window, before the district median is removed.",
      get: function (f) { return App.at(f, "ndvi"); },
      fmt: function (v) { return v === null || v === undefined ? "—" : v.toFixed(3); } }
  ];

  /* ------------------------------------------------------------------ the state */
  var state = {
    view: "overview",
    district: "warangal",
    layer: "ndvi",
    window: 12,
    /* the three global filters of the design: pest, advisory week, district */
    pest: "jassid",
    week: 19,
    q: "",
    facets: { minarea: false, blocks: false, crops: false, cotton: true },
    sort: "area_ha",
    dir: "desc",
    selected: null,
    /* the optional online basemap (AM-017) */
    basemap: false
  };

  var App = window.App = {
    state: state,
    /* the optional online basemap (AM-017): off until the reader asks for it */
    basemapOn: false,
    GEO: GEO,
    DATA: DATA,
    LAYERS: LAYERS,
    CROP_NAMES: CROP_NAMES,
    fields: [],
    series: {},
    windows: [],
    districts: [],
    pests: [],
    weeks: [],
    onChange: [],
    layer: function () {
      for (var i = 0; i < LAYERS.length; i++) if (LAYERS[i].id === state.layer) return LAYERS[i];
      return LAYERS[0];
    },
    /* The advisory week: its dates, its issue and the label the filter bar shows. */
    week: function (n) {
      n = n === undefined ? state.week : n;
      for (var i = 0; i < App.weeks.length; i++) {
        if (App.weeks[i].week === n) return App.weeks[i];
      }
      return null;
    },
    /* The model's probability for a district, a pest and a week. */
    risk: function (district, pest, week) {
      var rows = DATA.district_risk || [];
      for (var i = 0; i < rows.length; i++) {
        var r = rows[i];
        if (r.district === district && r.pest === pest &&
            (r.week === week || Number(r.week) === Number(week))) return r;
      }
      return null;
    },
    /* The published field-feature entry of a field, at the selected composite window:
     * the per-window layers read through this, and a window the field was not
     * observed in returns null rather than zero. */
    at: function (f, key) {
      var row = App.series && App.series[f.id];
      if (!row || !row.w) return null;
      var i = row.w.indexOf(state.window);
      if (i < 0) return null;
      var values = row[key];
      return values && values[i] !== undefined ? values[i] : null;
    },
    /* The visit set: the top-ten fields for the selected (district, pest, week),
     * keyed by field id. Only these fields carry a rank, a district score and a
     * fused score, because only the visit set is published. */
    visitSet: function () {
      var out = App._visit;
      var key = state.district + "|" + state.pest + "|" + state.week;
      if (out && out.__key === key) return out;
      out = { __key: key };
      (DATA.field_ranking || []).forEach(function (r) {
        if (r.district === state.district && r.pest === state.pest && r.week === state.week) {
          out[r.field_id] = r;
        }
      });
      App._visit = out;
      return out;
    },
    subscribe: function (fn) { App.onChange.push(fn); },
    notify: function () { for (var i = 0; i < App.onChange.length; i++) App.onChange[i](); },
    set: function (patch) {
      for (var k in patch) if (Object.prototype.hasOwnProperty.call(patch, k)) state[k] = patch[k];
      writeHash();
      render();
    }
  };

  /* ------------------------------------------------------------------ the URL */
  function parseHash() {
    var raw = location.hash.replace(/^#\/?/, "");
    var q = raw.indexOf("?");
    var path = q < 0 ? raw : raw.slice(0, q);
    var query = q < 0 ? "" : raw.slice(q + 1);
    var params = {};
    query.split("&").forEach(function (pair) {
      if (!pair) return;
      var kv = pair.split("=");
      params[decodeURIComponent(kv[0])] = decodeURIComponent(kv[1] || "");
    });
    var view = path || "overview";
    if (["overview", "fields", "mechanism", "validation", "provenance",
         "limits"].indexOf(view) < 0) view = "overview";
    state.view = view;
    if (params.layer) state.layer = params.layer;
    if (params.window !== undefined && params.window !== "") state.window = parseInt(params.window, 10);
    if (params.pest) state.pest = params.pest;
    if (params.week !== undefined && params.week !== "") state.week = parseInt(params.week, 10);
    if (params.q !== undefined) state.q = params.q;
    if (params.sort) state.sort = params.sort;
    if (params.dir) state.dir = params.dir;
    if (params.sel) state.selected = params.sel;
    if (params.basemap !== undefined) state.basemap = params.basemap === "1";
    if (params.facets) {
      params.facets.split(",").forEach(function (f) { if (f) state.facets[f] = true; });
    }
  }

  function writeHash() {
    var facets = Object.keys(state.facets).filter(function (f) { return state.facets[f]; });
    var parts = [
      "pest=" + encodeURIComponent(state.pest),
      "week=" + encodeURIComponent(state.week),
      "layer=" + encodeURIComponent(state.layer),
      "window=" + encodeURIComponent(state.window),
      "q=" + encodeURIComponent(state.q),
      "facets=" + encodeURIComponent(facets.join(",")),
      "sort=" + encodeURIComponent(state.sort),
      "dir=" + encodeURIComponent(state.dir),
      "basemap=" + (state.basemap ? "1" : "0")
    ];
    if (state.selected) parts.push("sel=" + encodeURIComponent(state.selected));
    var next = "#/" + state.view + "?" + parts.join("&");
    if (location.hash !== next) history.replaceState(null, "", next);
  }

  /* ------------------------------------------------------------------ the data */
  function load() {
    App.districts = (GEO.districts || []).map(function (d) {
      return { slug: d.slug, area_km2: d.area_km2, geometry: d.geometry };
    });
    App.fields = (GEO.fields || []).slice();
    App.series = {};
    (DATA.field_features || []).forEach(function (row) {
      App.series[row.id] = row;
    });
    App.windows = (DATA.window_quality || []).slice().sort(function (a, b) {
      return a.window - b.window;
    });
    /* the pests and the advisory weeks: the two filters the model panel drives */
    App.pests = (DATA.meta && DATA.meta.pests) || [];
    var weeks = (DATA.meta && DATA.meta.advisory_weeks) || [];
    App.weeks = weeks.map(function (w) {
      return { week: w.issue ? issueNumber(w.issue) : 0, issue: w.issue,
               start: w.week_start, end: w.week_end };
    }).filter(function (w) { return w.week > 0; })
      .sort(function (a, b) { return a.week - b.week; });
    if (App.pests.indexOf(state.pest) < 0 && App.pests.length) state.pest = App.pests[0];
    if (!App.week(state.week) && App.weeks.length) state.week = App.weeks[App.weeks.length - 1].week;
  }

  /* The issue's number: the corpus writes the advisories in roman numerals. */
  var ROMAN = { I: 1, II: 2, III: 3, IV: 4, V: 5, VI: 6, VII: 7, VIII: 8, IX: 9,
                X: 10, XI: 11, XII: 12, XIII: 13, XIV: 14, XV: 15, XVI: 16,
                XVII: 17, XVIII: 18, XIX: 19, XX: 20, XXI: 21, XXII: 22 };

  function issueNumber(issue) {
    return ROMAN[String(issue || "").toUpperCase()] || 0;
  }

  function fieldsFor(district) {
    return App.fields.filter(function (f) { return f.district === district; });
  }

  /* ------------------------------------------------------------------ the filters */
  function fillSelect(id, options, value) {
    var el = document.getElementById(id);
    if (!el) return;
    el.innerHTML = "";
    options.forEach(function (opt) {
      var o = document.createElement("option");
      o.value = opt.value;
      o.textContent = opt.label;
      if (String(opt.value) === String(value)) o.selected = true;
      el.appendChild(o);
    });
  }

  function renderBasemapControl() {
    var btn = document.querySelector('[data-action="basemap"]');
    if (btn) {
      btn.setAttribute("aria-pressed", state.basemap ? "true" : "false");
      btn.textContent = state.basemap ? "Basemap on" : "Basemap";
    }
    var att = document.getElementById("map-attribution");
    if (att) {
      att.hidden = !state.basemap;
      var bm = GEO.basemap || {};
      att.innerHTML = state.basemap
        ? "The online basemap is opt-in and is the only thing on this page that reaches " +
          "the network. " + (bm.attribution || "")
        : "";
    }
  }

  function renderFilters() {
    fillSelect("f-pest", App.pests.map(function (p) {
      return { value: p, label: p.replace(/_/g, " ") };
    }), state.pest);

    fillSelect("f-week", App.weeks.map(function (w) {
      return { value: w.week, label: "week " + w.week + " · " + weekDates(w) };
    }), state.week);

    fillSelect("f-layer", LAYERS.map(function (l) {
      return { value: l.id, label: l.label };
    }), state.layer);

    var windowOptions = App.windows.map(function (w) {
      return { value: w.window, label: "w" + w.window + " · " + windowLabel(w.window) +
        " · " + (w.clear_fraction * 100).toFixed(0) + "% clear" +
        (w.low_confidence ? " · low confidence" : "") };
    });
    fillSelect("f-window", windowOptions, state.window);

    var search = document.getElementById("f-search");
    if (search && search.value !== state.q) search.value = state.q;
    Array.prototype.forEach.call(document.querySelectorAll("[data-facet]"), function (btn) {
      btn.setAttribute("aria-pressed", state.facets[btn.dataset.facet] ? "true" : "false");
    });
  }

  /* The advisory week's dates, as the filter bar shows them. */
  function weekDates(w) {
    if (!w || !w.start || !w.end) return "—";
    var months = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
    var a = new Date(w.start + "T00:00:00Z");
    var b = new Date(w.end + "T00:00:00Z");
    var fmt = function (d) { return d.getUTCDate() + " " + months[d.getUTCMonth()]; };
    return fmt(a) + "–" + fmt(b);
  }

  /* The window's date span: the season starts on 1 June 2026, ten days per window. */
  function windowLabel(w) {
    var start = new Date(Date.UTC(2026, 5, 1) + w * 10 * 86400000);
    var end = new Date(start.getTime() + 9 * 86400000);
    var fmt = function (d) { return String(d.getUTCDate()).padStart(2, "0"); };
    var months = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
    return fmt(start) + " " + months[start.getUTCMonth()] + " – " + fmt(end) + " " + months[end.getUTCMonth()];
  }

  /* ------------------------------------------------------------------ the KPIs */
  function kpi(value, label, source) {
    return '<div class="kpi"><span class="kpi__value">' + value + "</span>" +
      '<span class="kpi__label">' + label + "</span>" +
      '<span class="kpi__source">' + source + "</span></div>";
  }

  function renderKpis() {
    var host = document.getElementById("kpis");
    if (!host) return;
    var del = DATA.delineation || {};
    var wc = DATA.worldcover || {};
    var domain = wc.cropland_domain || {};
    var area = (DATA.area_validation || [])[0] || {};
    var district = state.district;

    /* The strip belongs to the **selected district**. The satellite stage has run for
     * Warangal only, so for the other five the field-layer metrics are simply absent -
     * showing Warangal's numbers under another district's name would be a lie. */
    var hasLayer = fieldsFor(district).length > 0;
    if (!hasLayer) {
      var d = null;
      App.districts.forEach(function (x) { if (x.slug === district) d = x; });
      host.innerHTML =
        kpi(d && d.area_km2 ? d.area_km2.toLocaleString("en-IN") + " km²" : "—",
            "the district", "the resolved boundary, from geoBoundaries ADM2") +
        kpi("—", "mapped cropland",
            "No satellite layer for this district.") +
        kpi("—", "precision / recall vs ESA WorldCover",
            "no field layer, so no independent check") +
        kpi("—", "components published", "no field layer in this build");
      return;
    }

    var mapped = area.mapped_ha !== undefined ? area.mapped_ha : null;
    var official = area.des_cotton_ha !== undefined ? area.des_cotton_ha : null;
    var diff = area.pct_diff_vs_des_cotton;

    host.innerHTML =
      kpi(mapped === null ? "—" : mapped.toLocaleString("en-IN") + " ha",
          "mapped cropland",
          "the delineation stage, inside the district polygon") +
      kpi(diff === undefined || diff === null ? "—" : (diff > 0 ? "+" : "") + diff + " %",
          "against the official cotton area",
          area.des_year ? "DES " + area.des_year + ": " +
            (official === null ? "—" : official.toLocaleString("en-IN") + " ha") : "the district profile") +
      kpi(domain.precision === undefined ? "—" :
          (domain.precision * 100).toFixed(1) + " % / " + (domain.recall * 100).toFixed(1) + " %",
          "precision / recall vs ESA WorldCover",
          domain.precision_denominator_ha ?
            (domain.precision_denominator_ha.toLocaleString("en-IN") + " ha of ours vs " +
             domain.recall_denominator_ha.toLocaleString("en-IN") + " ha of theirs") : "the independent check") +
      kpi(del.fields === undefined ? "—" : del.fields.toLocaleString("en-IN"),
          "components published",
          (del.delineation && del.delineation.largest_component_ha ?
            "the largest is " + del.delineation.largest_component_ha + " ha" : "the delineation stage"));
  }

  /* ------------------------------------------------------------------ the status */
  function renderStatus() {
    var el = document.getElementById("status");
    if (!el) return;
    var layer = App.layer();
    var district = state.district;
    var fields = fieldsFor(district);
    var w = null;
    App.windows.forEach(function (x) { if (x.window === state.window) w = x; });
    var parts = [];
    parts.push("<b>" + state.pest.replace(/_/g, " ") + "</b>");
    var week = App.week();
    parts.push("week <b>" + state.week + "</b> (" + weekDates(week) + ")");
    parts.push("<b>" + district + "</b>");
    if (w) {
      parts.push("window <b>" + w.window + "</b> (" + windowLabel(w.window) + ")");
      parts.push((w.clear_fraction * 100).toFixed(1) + " % clear");
      if (w.low_confidence) parts.push('<span class="warn">low confidence — below the 0.30 clear gate</span>');
    } else {
      parts.push("window <b>" + state.window + "</b> (not observed)");
    }
    parts.push(fields.length ? fields.length.toLocaleString("en-IN") + " fields published" :
      "no satellite layer in this build");
    el.innerHTML = parts.join("  ·  ");
  }

  /* ------------------------------------------------------------------ the router */
  function renderView() {
    try {
      // SPA mode: render every section, not just the active one.
      renderKpis();
      if (App.overview) App.overview.render();
      if (App.map) App.map.render();
      if (App.spectral) App.spectral.render();
      if (App.table) App.table.render();
      if (App.detail) App.detail.render();
      if (App.mechanism) App.mechanism.render();
      if (App.notes) { App.notes.render("validation"); App.notes.render("provenance"); App.notes.render("limits"); }
    } catch (err) {
      /* A view that throws must not take the page with it (AM-016): the error is
       * shown in place, and the chrome keeps working. */
      var host = document.querySelector('[data-view="' + state.view + '"]');
      if (host) {
        var box = host.querySelector(".view__error");
        if (!box) {
          box = document.createElement("p");
          box.className = "view__error";
          host.appendChild(box);
        }
        box.innerHTML = "<b>This view could not be drawn.</b> " +
          String(err && err.message ? err.message : err) +
          " STACK:" + String(err && err.stack ? err.stack : "") +
          " — the rest of the dashboard still works.";
      }
      if (window.console && console.error) console.error(err);
    }
  }

  function render() {
    var prevView = state.view;
    renderFilters();
    renderBasemapControl();
    renderStatus();
    document.querySelectorAll("[data-view]").forEach(function (section) {
      section.hidden = false;
    });
    // force reflow so Leaflet sees the container's height
    void document.body.offsetHeight;
    renderView();
    document.querySelectorAll("[data-view]").forEach(function (section) {
      section.classList.remove("motion-enter");
      void section.offsetWidth;
      section.classList.add("motion-enter");
    });
    document.querySelectorAll("[data-route]").forEach(function (a) {
      if (a.dataset.route === state.view) a.setAttribute("aria-current", "page");
      else a.removeAttribute("aria-current");
    });
    if (!window._initialRender || prevView !== state.view) {
      window._initialRender = true;
      var sec = document.getElementById("sec-" + state.view);
      if (sec && typeof sec.scrollIntoView === "function") sec.scrollIntoView({ behavior: "smooth", block: "start" });
    }
    writeHash();
  }

  /* ------------------------------------------------------------------ the wiring */
  function wire() {
    window.addEventListener("hashchange", function () { parseHash(); render(); });

    /* scroll-spy: highlight the nav item of the section most in view */
    if (window.IntersectionObserver) {
      var spy = new IntersectionObserver(function (entries) {
        if (window._scrolling) return;
        entries.forEach(function (e) {
          if (e.isIntersecting) {
            var view = e.target.dataset.view;
            document.querySelectorAll("[data-route]").forEach(function (a) {
              if (a.dataset.route === view) a.setAttribute("aria-current", "page");
              else a.removeAttribute("aria-current");
            });
            if (state.view !== view) {
              state.view = view;
              writeHash();
            }
          }
        });
      }, { rootMargin: "-10% 0px -80% 0px", threshold: 0 });
      document.querySelectorAll("[data-view]").forEach(function (s) { spy.observe(s); });
    }

    /* nav clicks: smooth scroll, prevent default hash jump */
    document.querySelectorAll("[data-route]").forEach(function (a) {
      a.addEventListener("click", function (e) {
        e.preventDefault();
        var view = a.dataset.route;
        state.view = view;
        window._scrolling = true;
        var sec = document.getElementById("sec-" + view);
        if (sec && typeof sec.scrollIntoView === "function") sec.scrollIntoView({ behavior: "smooth", block: "start" });
        writeHash();
        setTimeout(function () { window._scrolling = false; }, 800);
      });
    });

    document.getElementById("f-pest").addEventListener("change", function (e) {
      App.set({ pest: e.target.value });
    });
    document.getElementById("f-week").addEventListener("change", function (e) {
      App.set({ week: parseInt(e.target.value, 10) });
    });
    document.getElementById("f-layer").addEventListener("change", function (e) {
      App.set({ layer: e.target.value });
    });
    document.getElementById("f-window").addEventListener("change", function (e) {
      App.set({ window: parseInt(e.target.value, 10) });
    });
    document.getElementById("f-search").addEventListener("input", function (e) {
      state.q = e.target.value;
      writeHash();
      if (App.table) App.table.render();
    });
    document.querySelectorAll("[data-facet]").forEach(function (btn) {
      btn.addEventListener("click", function () {
        var key = btn.dataset.facet;
        state.facets[key] = !state.facets[key];
        writeHash();
        render();
      });
    });
    document.querySelectorAll("[data-action]").forEach(function (btn) {
      btn.addEventListener("click", function () {
        var action = btn.dataset.action;
        if (action === "reset") {
          state.q = "";
          state.facets = { minarea: false, blocks: false, crops: false, cotton: true };
          state.sort = "area_ha";
          state.dir = "desc";
          state.selected = null;
          if (App.pests.length) state.pest = App.pests[0];
          if (App.weeks.length) state.week = App.weeks[App.weeks.length - 1].week;
          writeHash(); render();
        } else if (action === "basemap" && App.map) {
          App.set({ basemap: !state.basemap });
        } else if (action === "csv" && App.table) {
          App.table.exportCsv();
        } else if (App.map && App.map[action]) {
          App.map[action]();
        }
      });
    });
  }

  /* ------------------------------------------------------------------ the footer */
  function renderFooter() {
    var el = document.getElementById("footer-meta");
    if (!el) return;
    var meta = DATA.meta || {};
    var built = (DATA.generated_utc || "").replace("T", " ").replace("Z", " UTC");
    var notBuilt = (meta.not_built || []).length;
    el.innerHTML = "Built <b>" + (built || "—") + "</b> · the 2026 season · " +
      "Warangal district, Telangana · " +
      (notBuilt ? "partly built: " + notBuilt + " parts are not — see Limits" :
        "everything on this page comes from an executed run");
  }

  /* ------------------------------------------------------------------ the skeleton */
  function skeleton() {
    var map = document.getElementById("map");
    if (map) {
      map.innerHTML = '<div class="skeleton skeleton--map" aria-hidden="true"></div>' +
        '<p class="detail__empty">drawing the field layer…</p>';
    }
    var table = document.getElementById("tablewrap");
    if (table) {
      var rows = "";
      for (var i = 0; i < 8; i++) rows += '<div class="skeleton skeleton--row"></div>';
      table.innerHTML = '<div class="skeletontable">' + rows + "</div>";
    }
  }

  /* ------------------------------------------------------------------ the boot */
  function boot() {
    if (!window.GEO || !window.DATA) {
      document.body.innerHTML = '<div class="notes" style="padding:64px">' +
        "<h2>The payload is missing</h2><p>This page reads <code>site/data/geo.js</code> " +
        "and <code>site/data/bundle.js</code>. Run <code>make publish</code> to produce them.</p></div>";
      return;
    }
    load();
    parseHash();
    wire();
    renderFooter();
    /* The first paint is the shell: the map and the table show a skeleton matched to
     * their final layout, so nothing jumps when the 6 000 polygons arrive. */
    skeleton();
    render();
    requestAnimationFrame(function () {
      requestAnimationFrame(function () {
        if (App.map) App.map.render();
        if (App.table) App.table.render();
        if (App.detail) App.detail.render();
      });
    });
    /* the theme is light only; nothing to initialise */
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", boot);
  } else {
    boot();
  }
})();
