/* The map: an SVG of the district outline and the field polygons.
 *
 * The coordinates are already in the working CRS (UTM 44 N, EPSG:32644) - a planar grid
 * in metres - so the map needs no projection: the SVG viewBox *is* the projection. That
 * is why there is no tile server, no key and no vendored mapping library: the whole map
 * is 6 000 polygons and one path element per district.
 */
(function () {
  "use strict";

  var App = window.App;
  var SVGNS = "http://www.w3.org/2000/svg";
  function escAttr(s) { return String(s === null || s === undefined ? "" : s)
    .replace(/&/g, "&amp;").replace(/"/g, "&quot;"); }

  var view = { x0: 0, y0: 0, x1: 1, y1: 1 };
  var base = null;             /* the fitted viewBox */
  var zoom = 1;

  function el(name, attrs) {
    var node = document.createElementNS(SVGNS, name);
    for (var k in attrs) if (Object.prototype.hasOwnProperty.call(attrs, k)) node.setAttribute(k, attrs[k]);
    return node;
  }

  function fmt(v) { return v === null || v === undefined ? "—" : v; }

  /* ------------------------------------------------------------------ the ramp */
  function seqColor(t) {
    /* a light-to-dark ramp of one hue, read from the token layer so the map and the
     * legend can never disagree */
    var styles = getComputedStyle(document.documentElement);
    var i = Math.max(0, Math.min(7, Math.round(t * 7)));
    return styles.getPropertyValue("--color-seq-" + i).trim() || "#ccc";
  }

  function catColor(code) {
    var styles = getComputedStyle(document.documentElement);
    if (!code) return styles.getPropertyValue("--color-rule").trim();
    var n = Math.max(1, Math.min(4, code));
    return styles.getPropertyValue("--color-cat-" + n).trim();
  }

  /* ------------------------------------------------------------------ the bounds */
  /* The view is fitted to the **selected district** and its fields.
   *
   * Fitting to every configured district would zoom out to the whole of Telangana -
   * Adilabad is at 19.9 N and Mahabubnagar at 16.4 N - and the fields would be a
   * speck in the middle of an empty state.
   */
  function fitBounds(fields, slug) {
    var x0 = Infinity, y0 = Infinity, x1 = -Infinity, y1 = -Infinity;
    fields.forEach(function (f) {
      f.geometry.forEach(function (p) {
        if (p[0] < x0) x0 = p[0];
        if (p[0] > x1) x1 = p[0];
        if (p[1] < y0) y0 = p[1];
        if (p[1] > y1) y1 = p[1];
      });
    });
    App.districts.forEach(function (d) {
      if (!d.geometry || d.slug !== slug) return;
      walk(d.geometry.coordinates, function (p) {
        if (p[0] < x0) x0 = p[0];
        if (p[0] > x1) x1 = p[0];
        if (p[1] < y0) y0 = p[1];
        if (p[1] > y1) y1 = p[1];
      });
    });
    if (!isFinite(x0)) return null;
    var pad = Math.max(x1 - x0, y1 - y0) * 0.04;
    return { x0: x0 - pad, y0: y0 - pad, x1: x1 + pad, y1: y1 + pad };
  }

  function walk(coords, fn) {
    if (!coords) return;
    if (typeof coords[0] === "number") { fn(coords); return; }
    for (var i = 0; i < coords.length; i++) walk(coords[i], fn);
  }

  /* The bounds of one district alone - used by the empty state, where there are no
   * fields to bound the view. */
  function districtBounds(slug) {
    var x0 = Infinity, y0 = Infinity, x1 = -Infinity, y1 = -Infinity;
    App.districts.forEach(function (d) {
      if (d.slug !== slug || !d.geometry) return;
      walk(d.geometry.coordinates, function (p) {
        if (p[0] < x0) x0 = p[0];
        if (p[0] > x1) x1 = p[0];
        if (p[1] < y0) y0 = p[1];
        if (p[1] > y1) y1 = p[1];
      });
    });
    if (!isFinite(x0)) return { x0: 0, y0: 0, x1: 1, y1: 1 };
    var pad = Math.max(x1 - x0, y1 - y0) * 0.04;
    return { x0: x0 - pad, y0: y0 - pad, x1: x1 + pad, y1: y1 + pad };
  }

  function pathOf(geometry) {
    var d = "";
    walk(geometry.coordinates, function (p) {
      d += (d ? "L" : "M") + p[0].toFixed(0) + " " + p[1].toFixed(0);
    });
    return d ? d + "Z" : "";
  }

  /* ------------------------------------------------------------------ the render */
  function render() {
    var host = document.getElementById("map");
    if (!host) return;
    var state = App.state;
    var layer = App.layer();
    var fields = App.fields.filter(function (f) { return f.district === state.district; });

    host.innerHTML = "";
    var desc = document.getElementById("map-desc");

    if (!fields.length) {
      /* the empty state is an explicit notice, never a blank rectangle */
      host.innerHTML = '<p class="detail__empty" style="padding:24px">' +
        "No satellite layer in this build for <b>" + state.district + "</b>. " +
        "The satellite stage has run for Warangal only; the district outline below is " +
        "the resolved boundary.</p>";
      var b = districtBounds(state.district);
      var emptySvg = el("svg", {
        viewBox: b.x0 + " " + (-b.y1) + " " + (b.x1 - b.x0) + " " + (b.y1 - b.y0),
        preserveAspectRatio: "xMidYMid meet"
      });
      var world = el("g", { transform: "scale(1,-1)" });
      emptySvg.appendChild(world);
      App.districts.forEach(function (d) {
        if (d.slug !== state.district) return;
        world.appendChild(el("path", { class: "map__district", d: pathOf(d.geometry) }));
      });
      if (state.basemap) {
        basemapImages(b, state.district).forEach(function (img) {
          var m = img.m;
          world.appendChild(el("image", {
            href: img.href, x: 0, y: 0, width: 256, height: 256,
            transform: "matrix(" + m[0] + "," + m[1] + "," + m[2] + "," + m[3] + "," +
              m[4] + "," + m[5] + ")", opacity: 0.9
          }));
        });
      }
      host.appendChild(emptySvg);
      if (desc) desc.textContent = "The outline of " + state.district + ", with no fields.";
      renderLegend(null, []);
      return;
    }

    if (!base || base.slug !== state.district) {
      base = fitBounds(fields, state.district);
      base.slug = state.district;
    }
    view = { x0: base.x0, y0: base.y0, x1: base.x1, y1: base.y1 };

    /* A selection made in the table may be off-screen: the view follows it, at the
     * current zoom, so the reader never selects something they cannot see. */
    if (state.selected) {
      var sel = null;
      fields.forEach(function (f) { if (f.id === state.selected) sel = f; });
      if (sel) {
        var cx = sel.centroid[0], cy = sel.centroid[1];
        var w = view.x1 - view.x0, h = view.y1 - view.y0;
        if (cx < view.x0 || cx > view.x1 || cy < view.y0 || cy > view.y1) {
          view = { x0: cx - w / 2, y0: cy - h / 2, x1: cx + w / 2, y1: cy + h / 2 };
        }
      }
    }

    var svg = el("svg", {
      viewBox: view.x0 + " " + (-view.y1) + " " + (view.x1 - view.x0) + " " + (view.y1 - view.y0),
      preserveAspectRatio: "xMidYMid meet"
    });

    /* The SVG's y axis grows **down** and UTM's grows **north**, so the content is
     * flipped: without this the district is mirrored and the map has no north. */
    var world = el("g", { transform: "scale(1,-1)" });
    svg.appendChild(world);

    /* the districts first, as hairlines under the fields */
    App.districts.forEach(function (d) {
      world.appendChild(el("path", { class: "map__district", d: pathOf(d.geometry) }));
    });

    /* the optional online basemap, behind everything */
    if (state.basemap) {
      basemapImages(view, state.district).forEach(function (img) {
        var m = img.m;
        world.appendChild(el("image", {
          href: img.href, x: 0, y: 0, width: 256, height: 256,
          transform: "matrix(" + m[0] + "," + m[1] + "," + m[2] + "," + m[3] + "," +
            m[4] + "," + m[5] + ")",
          "clip-path": "none", opacity: 0.9
        }));
      });
    }

    /* the ramp's domain */
    var values = fields.map(layer.get).filter(function (v) {
      return v !== null && v !== undefined && !isNaN(v);
    }).sort(function (a, b) { return a - b; });
    /* The domain is **robust**: the 2nd and the 98th percentile. A handful of pixels
     * with a near-zero red reflectance push the peak NDVI to 0.9996, and a domain
     * fitted to the extremes would flatten the whole ramp. */
    var lo, hi;
    if (layer.ramp === "cat") {
      lo = 0; hi = 4;
    } else if (values.length > 20) {
      lo = values[Math.floor(values.length * 0.02)];
      hi = values[Math.min(values.length - 1, Math.floor(values.length * 0.98))];
    } else {
      lo = values.length ? values[0] : 0;
      hi = values.length ? values[values.length - 1] : 1;
    }
    if (hi === lo) hi = lo + 1;

    var sel = state.selected;
    var visit = App.visitSet();
    var byId = {};
    fields.forEach(function (f) { byId[f.id] = f; });
    fields.forEach(function (f) {
      var v = layer.get(f);
      var t = (v === null || v === undefined) ? 0 : (v - lo) / (hi - lo);
      if (t < 0) t = 0;
      if (t > 1) t = 1;
      var color = layer.ramp === "cat" ? catColor(v) : seqColor(t);
      var d = "";
      for (var i = 0; i < f.geometry.length; i++) {
        d += (i ? "L" : "M") + f.geometry[i][0] + " " + f.geometry[i][1];
      }
      d += "Z";
      var cls = "map__field" + (f.id === sel ? " map__field--selected" : "") +
        (visit[f.id] ? " map__field--top" : "");
      var path = el("path", { class: cls, d: d, fill: color, "data-id": f.id });
      path.addEventListener("mouseenter", function (e) { showTip(e, f); });
      path.addEventListener("mousemove", function (e) { moveTip(e); });
      path.addEventListener("mouseleave", hideTip);
      path.addEventListener("click", function () { App.set({ selected: f.id }); });
      world.appendChild(path);
    });

    /* the visit set: the top-ten fields of the selected (pest, week) are outlined and
     * carry their rank, so the map answers "which fields first" without the table */
    Object.keys(visit).forEach(function (fid) {
      var f = byId[fid];
      if (!f || !f.centroid) return;
      var label = el("text", {
        x: f.centroid[0].toFixed(0), y: (-f.centroid[1]).toFixed(0),
        class: "map__rank", "text-anchor": "middle", "dominant-baseline": "middle"
      });
      label.textContent = String(visit[fid].rank);
      world.appendChild(label);
    });

    host.appendChild(svg);
    host.appendChild(scaleBar());

    var tip = document.createElement("div");
    tip.className = "tooltip";
    tip.id = "map-tip";
    host.appendChild(tip);
    wireZoom(host);

    if (desc) {
      desc.textContent = fields.length.toLocaleString("en-IN") +
        " fields of " + state.district + ", coloured by " + layer.label.toLowerCase() +
        ". The coordinates are UTM 44 N metres; the outline is the resolved district boundary.";
    }
    renderLegend(layer, { lo: lo, hi: hi });
    wireKeyboard();
  }

  /* ------------------------------------------------------------------ the basemap
   * The optional online basemap (AM-017). It is **opt-in**: the site makes no request
   * to a tile host until the reader asks for one, and the map is complete without it.
   * The tiles come with their own affine, computed at publish time, so the browser
   * places them without any projection code.
   */
  function basemapImages(view, slug) {
    var bm = App.GEO.basemap || {};
    var sets = (bm.tiles || {})[slug];
    if (!sets || !bm.url) return [];
    var span = view.x1 - view.x0;
    var best = null;
    Object.keys(sets).forEach(function (z) {
      var tiles = sets[z];
      if (!tiles.length) return;
      var size = Math.abs(tiles[0].m[0] * 256);
      var score = Math.abs(size - span / 6);
      if (!best || score < best.score) best = { z: z, tiles: tiles, score: score };
    });
    if (!best) return [];
    var out = [];
    best.tiles.forEach(function (tile) {
      var m = tile.m;
      var xs = [m[4], m[4] + m[0] * 256, m[4] + m[2] * 256, m[4] + (m[0] + m[2]) * 256];
      var ys = [m[5], m[5] + m[1] * 256, m[5] + m[3] * 256, m[5] + (m[1] + m[3]) * 256];
      if (Math.max.apply(null, xs) < view.x0 || Math.min.apply(null, xs) > view.x1) return;
      if (Math.max.apply(null, ys) < view.y0 || Math.min.apply(null, ys) > view.y1) return;
      out.push({
        href: bm.url.replace("{z}", best.z).replace("{x}", tile.x).replace("{y}", tile.y),
        m: m
      });
    });
    return out;
  }

  /* ------------------------------------------------------------------ the scale bar
   * A map without a scale is a picture, not a map. The bar is computed from the
   * current viewBox, so it follows the zoom.
   */
  function scaleBar() {
    var span = view.x1 - view.x0;              /* the view's width, in metres */
    var host = document.getElementById("map");
    var px = host ? host.getBoundingClientRect().width : 700;
    var nice = [100, 250, 500, 1000, 2000, 5000, 10000, 20000, 50000, 100000];
    var metres = nice[0];
    for (var i = 0; i < nice.length; i++) if (nice[i] <= span * 0.24) metres = nice[i];
    var widthPx = Math.max(30, Math.round((metres / span) * px));
    var bar = document.createElement("div");
    bar.className = "scalebar";
    bar.style.width = widthPx + "px";
    var label = document.createElement("span");
    label.textContent = metres >= 1000 ? (metres / 1000) + " km" : metres + " m";
    bar.appendChild(label);
    return bar;
  }

  /* The pointer zoom: the wheel zooms about the cursor, and a click on the empty
   * ground zooms in. Without it, a one-hectare field in a 78 km district is a single
   * pixel and cannot be picked. */
  function wireZoom(host) {
    if (host.dataset.zoomWired) return;
    host.dataset.zoomWired = "1";
    host.addEventListener("wheel", function (e) {
      e.preventDefault();
      var box = host.getBoundingClientRect();
      var rect = host.querySelector("svg").getBoundingClientRect();
      var span = view.x1 - view.x0;
      var fx = (e.clientX - rect.left) / rect.width;
      var fy = (e.clientY - rect.top) / rect.height;
      var mx = view.x0 + fx * span;
      var my = view.y0 + fy * (view.y1 - view.y0);
      applyZoom(e.deltaY > 0 ? 1.25 : 0.8, mx, my);
      render();
    }, { passive: false });
    host.addEventListener("dblclick", function (e) {
      var rect = host.querySelector("svg").getBoundingClientRect();
      var span = view.x1 - view.x0;
      var mx = view.x0 + ((e.clientX - rect.left) / rect.width) * span;
      var my = view.y0 + ((e.clientY - rect.top) / rect.height) * (view.y1 - view.y0);
      applyZoom(0.5, mx, my);
      render();
    });
  }

  /* ------------------------------------------------------------------ the tooltip */
  function showTip(e, f) {
    var tip = document.getElementById("map-tip");
    if (!tip) return;
    var layer = App.layer();
    var visit = App.visitSet();
    tip.textContent = f.id + "\n" +
      f.area_ha + " ha · " + f.area_class + "\n" +
      layer.label + (layer.windowed ? " · window " + App.state.window : "") + ": " +
      layer.fmt(layer.get(f)) + "\n" +
      "peak NDVI " + fmt(f.peak_ndvi) + " · GSL " + fmt(f.gsl_days) + " d" +
      (visit[f.id] ? "\nvisit set: rank " + visit[f.id].rank + " · fused " +
        (visit[f.id].score === null || visit[f.id].score === undefined ? "—" :
          Number(visit[f.id].score).toFixed(3)) : "");
    tip.dataset.show = "1";
    moveTip(e);
  }
  function moveTip(e) {
    var tip = document.getElementById("map-tip");
    if (!tip) return;
    var host = document.getElementById("map");
    var box = host.getBoundingClientRect();
    var x = e.clientX - box.left + 12;
    var y = e.clientY - box.top + 12;
    if (x + 220 > box.width) x = Math.max(4, e.clientX - box.left - 220);
    tip.style.left = x + "px";
    tip.style.top = y + "px";
  }
  function hideTip() {
    var tip = document.getElementById("map-tip");
    if (tip) tip.dataset.show = "0";
  }

  /* ------------------------------------------------------------------ the legend */
  function renderLegend(layer, domain) {
    var host = document.getElementById("legend");
    if (!host) return;
    if (!layer) { host.innerHTML = ""; return; }
    if (layer.ramp === "cat") {
      var cats = "";
      Object.keys(App.CROP_NAMES).forEach(function (code) {
        cats += '<span class="legend__scale">' +
          '<span class="swatch" style="background:' + catColor(Number(code)) + '"></span>' +
          App.CROP_NAMES[code] + "</span>";
      });
      host.innerHTML = '<span>crop class</span>' + cats +
        '<span>the class of the crop pixel under the field</span>';
      return;
    }
    var ramp = "";
    for (var i = 0; i <= 7; i++) {
      ramp += '<span class="legend__step" style="background:' + seqColor(i / 7) + '"></span>';
    }
    host.innerHTML = '<span>' + layer.label +
      (layer.windowed ? " · window " + App.state.window : "") + "</span>" +
      '<span class="legend__ramp">' + ramp + "</span>" +
      '<span class="legend__scale"><span>' + layer.fmt(domain.lo) + "</span><span>" +
      layer.fmt(domain.hi) + "</span></span>" +
      (layer.unit ? "<span>in " + layer.unit + "</span>" : "") +
      (layer.note ? '<span class="legend__note" title="' + escAttr(layer.note_full || layer.note) +
        '">' + layer.note + '</span>' : "");
  }

  /* ------------------------------------------------------------------ the controls */
  function applyZoom(factor, cx, cy) {
    if (!base) return;
    var w = (view.x1 - view.x0) * factor;
    var h = (view.y1 - view.y0) * factor;
    var mx = cx === undefined ? (view.x0 + view.x1) / 2 : cx;
    var my = cy === undefined ? (view.y0 + view.y1) / 2 : cy;
    view = { x0: mx - w / 2, y0: my - h / 2, x1: mx + w / 2, y1: my + h / 2 };
    var svg = document.querySelector("#map svg");
    if (svg) svg.setAttribute("viewBox",
      view.x0 + " " + (-view.y1) + " " + (view.x1 - view.x0) + " " + (view.y1 - view.y0));
  }

  /* ------------------------------------------------------------------ the keyboard
   * The map is focusable and the arrow keys walk the fields in the table's order, so
   * the whole selection is reachable without a pointer.
   */
  function move(step) {
    var state = App.state;
    var fields = App.fields.filter(function (f) { return f.district === state.district; });
    if (!fields.length) return;
    var order = App.table ? App.table.filtered() : fields;
    if (!order.length) order = fields;
    var idx = -1;
    for (var i = 0; i < order.length; i++) if (order[i].id === state.selected) { idx = i; break; }
    var next = idx < 0 ? 0 : Math.min(order.length - 1, Math.max(0, idx + step));
    App.set({ selected: order[next].id });
  }

  function wireKeyboard() {
    var host = document.getElementById("map");
    if (!host || host.dataset.wired) return;
    host.dataset.wired = "1";
    host.addEventListener("keydown", function (e) {
      if (e.key === "ArrowRight" || e.key === "ArrowDown") { e.preventDefault(); move(1); }
      else if (e.key === "ArrowLeft" || e.key === "ArrowUp") { e.preventDefault(); move(-1); }
      else if (e.key === "Home") { e.preventDefault(); move(-1e6); }
      else if (e.key === "End") { e.preventDefault(); move(1e6); }
    });
  }

  App.map = {
    render: render,
    "zoom-in": function () { applyZoom(0.6); },
    "zoom-out": function () { applyZoom(1.6); },
    fit: function () { render(); },
    print: function () { window.print(); },
    /* the optional online basemap (AM-017) */
    basemap: function (on) {
      state.basemap = on;
      render();
    }
  };
})();
