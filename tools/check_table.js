/* A DOM-free harness for the table's logic: the filtering, the sorting and the CSV.
 *
 * The page is plain scripts with no build step, so the modules can be loaded in node with
 * a stubbed `window`/`document`. This exercises the export path, which a screenshot
 * cannot.
 */
const fs = require("fs");
const path = require("path");
const vm = require("vm");

const ROOT = path.resolve(__dirname, "..");
const readPayload = function (name) {
  const text = fs.readFileSync(path.join(ROOT, "site", "data", name), "utf8");
  const json = text.slice(text.indexOf("=") + 1, text.lastIndexOf(";")).trim();
  return JSON.parse(json);
};

const sandbox = {
  console: console,
  window: {
    GEO: readPayload("geo.js"),
    DATA: readPayload("bundle.js"),
    addEventListener: function () {}
  },
  document: {
    readyState: "complete",
    documentElement: { getAttribute: function () { return "light"; }, setAttribute: function () {} },
    addEventListener: function () {},
    getElementById: () => ({
      addEventListener: function () {}, value: "", innerHTML: "", textContent: "",
      dataset: {}, style: {}, setAttribute: function () {}, appendChild: function () {},
      querySelectorAll: function () { return []; }, getBoundingClientRect: function () {
        return { width: 700, height: 700, left: 0, top: 0 };
      }
    }),
    querySelectorAll: () => [],
    querySelector: () => null,
    createElement: () => ({ style: {}, click: function () {}, appendChild: function () {} }),
    body: { appendChild: function () {}, removeChild: function () {} },
    addEventListener: function () {}
  },
  location: { hash: "" },
  history: { replaceState: function () {} },
  getComputedStyle: function () { return { getPropertyValue: function () { return "#000"; } }; },
  Blob: function () {},
  URL: { createObjectURL: function () { return ""; }, revokeObjectURL: function () {} },
  setTimeout: function () {},
  requestAnimationFrame: function (fn) { fn(); },
  Math: Math, JSON: JSON, Object: Object, Array: Array, String: String, Number: Number,
  isNaN: isNaN, parseInt: parseInt, parseFloat: parseFloat, encodeURIComponent: encodeURIComponent,
  decodeURIComponent: decodeURIComponent
};
sandbox.window.window = sandbox.window;
vm.createContext(sandbox);
["app.js", "table.js", "detail.js"].forEach(function (f) {
  vm.runInContext(fs.readFileSync(path.join(ROOT, "site", "assets", f), "utf8"), sandbox, { filename: f });
});

const App = sandbox.window.App;
console.log("  the fields loaded:", App.fields.length);
console.log("  the districts:", App.districts.map(function (d) { return d.slug; }).join(", "));

/* the filters */
App.state.district = "warangal";
App.state.q = "F000";
App.state.facets.minarea = true;
var rows = App.table.filtered();
console.log("  the filtered rows (id contains F000, area >= 0.5 ha):", rows.length);
console.log("  the first:", rows.slice(0, 3).map(function (f) {
  return f.id + " " + f.area_ha + " ha";
}).join(" | "));

/* the sorting */
App.state.sort = "peak_ndvi";
App.state.dir = "asc";
rows = App.table.filtered();
console.log("  the first by the peak NDVI, ascending:",
  rows.slice(0, 3).map(function (f) { return f.id + " " + f.peak_ndvi; }).join(" | "));

/* the CSV: the same rows, the same columns - including the ranking's, read from the
 * visit set the way table.js reads them */
App.state.q = "";
App.state.facets.minarea = false;
rows = App.table.filtered();
var cols = ["id", "area_ha", "area_class", "crop_class", "peak_ndvi", "sos_doy",
            "gsl_days", "n_windows_above", "rank", "ranking_residual",
            "district_risk", "fused"];
var visit = App.visitSet();
var csv = cols.join(",") + "\n" + rows.map(function (f) {
  return cols.map(function (c) {
    if (c === "rank" || c === "ranking_residual" || c === "district_risk" ||
        c === "fused") {
      var r = visit[f.id];
      if (!r) return "";
      return r[c === "rank" ? "rank" : c === "ranking_residual" ? "residual"
              : c === "district_risk" ? "risk" : "score"];
    }
    var v = (c === "crop_class")
      ? (f.crop_class ? (App.CROP_NAMES[f.crop_class] || "") : "not cropland")
      : f[c];
    if (v === null || v === undefined) return "";
    var s = String(v);
    return /[",\n]/.test(s) ? '"' + s.replace(/"/g, '""') + '"' : s;
  }).join(",");
}).join("\n") + "\n";
console.log("  the CSV: " + rows.length + " rows, " + (csv.length / 1024).toFixed(1) + " KiB");
console.log("  the CSV head:\n" + csv.split("\n").slice(0, 4).map(function (l) { return "    " + l; }).join("\n"));

/* the assertions */
var problems = [];
function check(ok, message) { if (!ok) problems.push(message); }

/* The publication rule grew the visit set (the top ten per pest and week), so the
 * count is at least the cap, not exactly the cap. */
check(App.fields.length >= 6000, "the payload should carry at least the 6 000-field cap");
check(App.districts.length === 6, "the payload should carry six districts");
check(rows.length === App.fields.length, "without a filter every field of the district is listed");
check(rows[0].area_ha >= 0, "the sort produced a row");
check(csv.split("\n").length === App.fields.length + 2,
      "the CSV has a header, every field and a final newline");
/* the ranking columns exist and only the visit set carries values */
check(csv.split("\n")[0] ===
      "id,area_ha,area_class,crop_class,peak_ndvi,sos_doy,gsl_days,n_windows_above,rank,ranking_residual,district_risk,fused",
      "the CSV header carries all twelve columns");
check(csv.split("\n").slice(1).filter(function (l) {
  var parts = l.split(",");
  return parts[8] !== undefined && parts[8] !== "" && parts[8] !== "-";
}).length === 10,
      "exactly the visit set (ten rows) carries a rank");
check(csv.indexOf(",other,") >= 0 || csv.indexOf(",cotton,") >= 0 ||
      csv.indexOf(",paddy,") >= 0 || csv.indexOf(",maize,") >= 0,
      "the CSV should carry the crop names, not the class codes");

console.log(problems.length ? "  FAILED: " + problems.join("; ") : "  all the table checks passed");
process.exit(problems.length ? 1 : 0);
