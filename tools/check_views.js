/* A DOM-free harness for the overview and the mechanism views.
 *
 * The page is plain scripts with no build step, so the modules are loaded in node with a
 * stubbed `window`/`document`. It checks that both views render, that the choropleth
 * carries one path per district, and that the mechanism chart carries the rainfall
 * bars and the above-ETL markers.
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

const GEO = readPayload("geo.js");
const DATA = readPayload("bundle.js");

/* A minimal element: enough for the SVG the views build. */
function makeElement(name) {
  const node = {
    tagName: name,
    attributes: {},
    children: [],
    style: {},
    dataset: {},
    innerHTML: "",
    textContent: "",
    className: "",
    hidden: false,
    setAttribute: function (k, v) { this.attributes[k] = v; },
    getAttribute: function (k) { return this.attributes[k]; },
    appendChild: function (child) { this.children.push(child); return child; },
    addEventListener: function () {},
    querySelector: function () { return null; },
    querySelectorAll: function () { return []; },
    focus: function () {}
  };
  Object.defineProperty(node, "firstChild", { get: function () { return this.children[0]; } });
  return node;
}

const hosts = {};
const sandbox = {
  console: console,
  window: { GEO: GEO, DATA: DATA, addEventListener: function () {} },
  document: {
    readyState: "complete",
    documentElement: { getAttribute: function () { return "light"; }, setAttribute: function () {} },
    addEventListener: function () {},
    getElementById: function (id) {
      if (!hosts[id]) hosts[id] = makeElement("div");
      return hosts[id];
    },
    querySelector: function () { return null; },
    querySelectorAll: function () { return []; },
    createElement: makeElement,
    createElementNS: function (_ns, name) { return makeElement(name); },
    body: { innerHTML: "" }
  },
  getComputedStyle: function () {
    return { getPropertyValue: function () { return "#8d5f2e"; } };
  },
  location: { hash: "" },
  history: { replaceState: function () {} },
  Math: Math, Date: Date, JSON: JSON, Object: Object, Array: Array, String: String,
  Number: Number, Boolean: Boolean, isNaN: isNaN, parseInt: parseInt, parseFloat: parseFloat
};
sandbox.window.document = sandbox.document;
sandbox.globalThis = sandbox;

/* The app's own state, as the views see it. */
sandbox.window.App = {
  state: { district: "warangal", pest: "jassid", week: 19, layer: "ndvi", window: 12 },
  districts: (GEO.districts || []).map(function (d) {
    return { slug: d.slug, area_km2: d.area_km2, geometry: d.geometry };
  }),
  fields: GEO.fields || [],
  windows: [],
  pests: (DATA.meta && DATA.meta.pests) || [],
  weeks: [],
  subscribe: function () {},
  set: function () {},
  risk: function (district, pest, week) {
    const rows = DATA.district_risk || [];
    for (const r of rows) {
      if (r.district === district && r.pest === pest && r.week === week) return r;
    }
    return null;
  }
};
sandbox.window.App.week = function () { return null; };

const problems = [];
const run = function (file) {
  const code = fs.readFileSync(path.join(ROOT, "site", "assets", file), "utf8");
  vm.createContext(sandbox);
  try {
    vm.runInContext(code, sandbox);
  } catch (err) {
    problems.push(file + " threw on load: " + err.message);
  }
};

run("overview.js");
run("mechanism.js");

try {
  sandbox.window.App.overview.render();
} catch (err) {
  problems.push("the overview threw: " + err.message + "\n" + err.stack);
}
try {
  sandbox.window.App.mechanism.render();
} catch (err) {
  problems.push("the mechanism threw: " + err.message + "\n" + err.stack);
}

/* The overview: the choropleth must carry one path per district. */
const overview = hosts["overview"];
const walk = function (node, visit) {
  visit(node);
  (node.children || []).forEach(function (c) { walk(c, visit); });
};
let paths = 0, labels = 0;
walk(overview, function (node) {
  if (node.tagName === "path") paths++;
  if (node.tagName === "text") labels++;
});
if (!paths) problems.push("the choropleth drew no district");
if (paths < (sandbox.window.App.districts || []).length) {
  problems.push("the choropleth drew " + paths + " districts of " +
    sandbox.window.App.districts.length);
}
if (!labels) problems.push("the choropleth drew no labels");

/* The mechanism: the bars and the markers. */
const mechanism = hosts["mechanism"];
let bars = 0, markers = 0, notes = 0;
walk(mechanism, function (node) {
  const cls = node.attributes && node.attributes.class ? node.attributes.class : "";
  if (cls.indexOf("chart__bar") >= 0) bars++;
  if (cls.indexOf("chart__marker") >= 0) markers++;
  if (cls.indexOf("chart__note") >= 0) notes++;
});
if (!bars) problems.push("the mechanism chart drew no rainfall bars");
if (!markers) problems.push("the mechanism chart drew no above-ETL markers");
if (!notes) problems.push("the mechanism chart drew no direction annotations");

if (problems.length) {
  console.error(JSON.stringify({ ok: false, problems: problems }, null, 2));
  process.exit(1);
}
console.log(JSON.stringify({
  ok: true,
  the_districts_drawn: paths,
  the_labels_drawn: labels,
  the_rainfall_bars: bars,
  the_above_etl_markers: markers,
  the_annotations: notes
}, null, 2));
