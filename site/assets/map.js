/* The map: a Leaflet map of the district outline and the field polygons.

 * The geometry is published in WGS84 (EPSG:4326), so Leaflet places it directly.
 */
(function () {
  "use strict";

  var App = window.App;
  var map = null;
  var fieldLayer = null;
  var districtLayer = null;
  var rankMarkers = [];
  var state = App.state;

  function fieldsFor(district) {
    return (App.fields || []).filter(function (f) { return f.district === district; });
  }

  function seqColor(t) {
    if (t < 0) t = 0; if (t > 1) t = 1;
    var r = Math.round(240 - t * 120);
    var g = Math.round(230 - t * 130);
    var b = Math.round(210 - t * 110);
    return "rgb(" + r + "," + g + "," + b + ")";
  }

  function catColor(v) {
    var colors = ["#d9d9d9", "#a6cee3", "#1f78b4", "#b2df8a", "#33a02c", "#fb9a99", "#e31a1c", "#fdbf6f"];
    return colors[v] || "#d9d9d9";
  }

  function esc(s) { return String(s === null || s === undefined ? "" : s)
    .replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;"); }

  function fmt(v, d) {
    if (v === null || v === undefined || v === "") return "—";
    if (typeof v === "number") return d === undefined ? v.toLocaleString("en-IN")
      : v.toLocaleString("en-IN", { minimumFractionDigits: d, maximumFractionDigits: d });
    return String(v);
  }

  function layer() { return App.layer(); }

  function init() {
    if (map) return;
    var host = document.getElementById("map");
    if (!host) return;
    host.style.height = "480px";
    host.style.width = "100%";
    map = L.map(host, { zoomControl: false, attributionControl: false });
    L.control.zoom({ position: "topright" }).addTo(map);
  }

  function render() {
    var host = document.getElementById("map");
    if (!host || !map) return;
    var district = state.district;
    var fields = fieldsFor(district);
    var layerObj = layer();

    // remove previous field/district layers and markers
    if (fieldLayer) { map.removeLayer(fieldLayer); fieldLayer = null; }
    if (districtLayer) { map.removeLayer(districtLayer); districtLayer = null; }
    rankMarkers.forEach(function (m) { map.removeLayer(m); });
    rankMarkers = [];

    if (!fields.length) {
      // clear map view
      map.eachLayer(function (l) { if (l !== map) map.removeLayer(l); });
      return;
    }

    // district boundary
    var d = null;
    (App.districts || []).forEach(function (x) { if (x.slug === district) d = x; });
    if (d && d.geometry) {
      districtLayer = L.geoJSON(
        { type: "Feature", geometry: d.geometry, properties: { slug: d.slug } },
        { style: { color: "#444", weight: 2, fill: false, opacity: 0.8 } }
      ).addTo(map);
    }

    // field polygons
    var vals = fields.map(function (f) { return layerObj.get(f); })
      .filter(function (v) { return v !== null && v !== undefined; });
    var lo = 0, hi = 1;
    if (vals.length > 20) {
      vals.sort(function (a, b) { return a - b; });
      lo = vals[Math.floor(vals.length * 0.02)];
      hi = vals[Math.min(vals.length - 1, Math.floor(vals.length * 0.98))];
    } else if (vals.length) {
      lo = vals[0]; hi = vals[vals.length - 1];
    }
    if (hi === lo) hi = lo + 1;

    var visit = App.visitSet();
    var renderer = L.canvas({ padding: 0.5 });

    fieldLayer = L.geoJSON(
      fields.map(function (f) {
        return {
          type: "Feature",
          geometry: { type: "Polygon", coordinates: [f.geometry.map(function (p) {
            return [p[0], p[1]];
          })] },
          properties: f
        };
      }),
      {
        renderer: renderer,
        style: function (feature) {
          var f = feature.properties;
          var v = layerObj.get(f);
          var t = (v === null || v === undefined) ? 0 : (v - lo) / (hi - lo);
          if (t < 0) t = 0; if (t > 1) t = 1;
          var color = layerObj.ramp === "cat" ? catColor(v) : seqColor(t);
          var isVisit = !!visit[f.id];
          return {
            fillColor: color, fillOpacity: 0.75,
            color: isVisit ? "#c0392b" : "#fff",
            weight: isVisit ? 2 : 0.5
          };
        },
        onEachFeature: function (feature, f_layer) {
          var f = feature.properties;
          f_layer.on("mouseover", function (e) { showTip(e, f); });
          f_layer.on("mouseout", hideTip);
          f_layer.on("click", function () { App.set({ selected: f.id }); });
        }
      }
    ).addTo(map);

    // rank markers
    Object.keys(visit).forEach(function (fid) {
      if (fid === "__key") return;
      var f = null;
      fields.forEach(function (x) { if (x.id === fid) f = x; });
      if (!f || !f.centroid) return;
      var lon = f.centroid[0], lat = f.centroid[1];
      var marker = L.marker([lat, lon], {
        icon: L.divIcon({ className: "map__rank", html: String(visit[fid].rank),
          iconSize: [20, 20], iconAnchor: [10, 10] })
      }).addTo(map);
      rankMarkers.push(marker);
    });

    // fit bounds
    try { map.fitBounds(fieldLayer.getBounds(), { padding: [20, 20] }); } catch (e) {}

    // legend
    renderLegend(layerObj, { lo: lo, hi: hi });

    // desc
    var desc = document.getElementById("map-desc");
    if (desc) desc.textContent = fields.length.toLocaleString("en-IN") +
      " fields of " + district + ", coloured by " + layerObj.label.toLowerCase() + ".";
  }

  function showTip(e, f) {
    var tip = document.getElementById("map-tip");
    if (!tip) return;
    var layerObj = layer();
    var visit = App.visitSet();
    var v = layerObj.get(f);
    var txt = f.id + "\n" + f.area_ha + " ha · " + f.area_class + "\n" +
      layerObj.label + ": " + layerObj.fmt(v);
    if (visit[f.id]) txt += "\nvisit set: rank " + visit[f.id].rank +
      " · fused " + Number(visit[f.id].score).toFixed(3);
    tip.textContent = txt;
    tip.style.display = "block";
    tip.style.left = (e.originalEvent.clientX + 12) + "px";
    tip.style.top = (e.originalEvent.clientY + 12) + "px";
  }
  function hideTip() {
    var tip = document.getElementById("map-tip");
    if (tip) tip.style.display = "none";
  }

  function renderLegend(layerObj, domain) {
    var host = document.getElementById("legend");
    if (!host) return;
    if (layerObj.ramp === "cat") {
      host.innerHTML = "<span>crop class</span>";
      return;
    }
    var ramp = "";
    for (var i = 0; i <= 7; i++) {
      ramp += '<span class="legend__step" style="background:' + seqColor(i / 7) + '"></span>';
    }
    var note = layerObj.note ? '<span class="legend__note" title="' +
      esc(layerObj.note_full || layerObj.note) + '">' + layerObj.note + '</span>' : "";
    host.innerHTML = '<span>' + layerObj.label + "</span>" +
      '<span class="legend__ramp">' + ramp + "</span>" +
      '<span class="legend__scale"><span>' + layerObj.fmt(domain.lo) + "</span><span>" +
      layerObj.fmt(domain.hi) + "</span></span>" +
      (layerObj.unit ? "<span>in " + layerObj.unit + "</span>" : "") + note;
  }

  function applyZoom(delta) {
    if (!map) return;
    map.setZoom(map.getZoom() + delta);
  }

  App.map = {
    render: function () {
      if (!map) init();
      render();
      if (map) map.invalidateSize();
    },
    "zoom-in": function () { applyZoom(1); },
    "zoom-out": function () { applyZoom(-1); },
    fit: function () { if (map && fieldLayer) try { map.fitBounds(fieldLayer.getBounds(), { padding: [20, 20] }); } catch (e) {} },
    print: function () { window.print(); },
    basemap: function (on) {
      state.basemap = on;
      // handle basemap tile layer
      if (map) {
        if (window._basemapLayer) { map.removeLayer(window._basemapLayer); window._basemapLayer = null; }
        if (on) {
          var bm = App.GEO.basemap || {};
          window._basemapLayer = L.tileLayer(bm.url || "https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png",
            { attribution: bm.attribution || "" }).addTo(map);
          window._basemapLayer.bringToBack();
        }
      }
      render();
    }
  };
})();
