/* A DOM-free harness for the overview and the mechanism views.
 *
 * The page is plain scripts with no build step, so the modules are loaded in node with a
 * stubbed `window`/`document`. It checks that both views render: the overview's Warangal
 * risk shape and pesticide panel, and the mechanism chart's weekly grid, its one line per
 * pest and its legend.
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

/* A minimal element: enough for the SVG the views build.
 *
 * The views also build small fragments as strings (`innerHTML`) and then reach into them
 * with `querySelector` - the pesticide panel's acre input and its per-row totals. So the
 * stub keeps the markup it is given, as a flat list of child elements, and answers the
 * two selectors the views use (`.class` and `tag.class`).
 */
function parseFragment(html) {
  const out = [];
  const tagRe = /<([a-zA-Z][\w-]*)([^>]*)>/g;
  let tag;
  while ((tag = tagRe.exec(html))) {
    const node = makeElement(tag[1]);
    const attrRe = /([\w-]+)\s*=\s*"([^"]*)"/g;
    let attr;
    while ((attr = attrRe.exec(tag[2] || ""))) {
      if (attr[1] === "class") node.className = attr[2];
      else if (attr[1].indexOf("data-") === 0) node.dataset[attr[1].slice(5)] = attr[2];
      else if (attr[1] === "value") node.value = attr[2];
      else node.setAttribute(attr[1], attr[2]);
    }
    out.push(node);
  }
  return out;
}

function matchesSelector(node, selector) {
  const parts = selector.split(".");
  const tag = parts[0];
  const classes = parts.slice(1).filter(Boolean);
  if (tag && node.tagName !== tag) return false;
  const own = String(node.className || "").split(/\s+/).filter(Boolean);
  return classes.every(function (c) { return own.indexOf(c) >= 0; });
}

function descendants(node) {
  const out = [];
  const visit = function (n) {
    (n.children || []).forEach(function (c) { out.push(c); visit(c); });
  };
  visit(node);
  return out;
}

function makeElement(name) {
  const node = {
    tagName: name,
    attributes: {},
    children: [],
    style: {},
    dataset: {},
    textContent: "",
    className: "",
    hidden: false,
    value: "",
    setAttribute: function (k, v) { this.attributes[k] = v; },
    getAttribute: function (k) { return this.attributes[k]; },
    appendChild: function (child) { this.children.push(child); return child; },
    addEventListener: function () {},
    querySelector: function (sel) {
      return descendants(this).filter(function (c) { return matchesSelector(c, sel); })[0] || null;
    },
    querySelectorAll: function (sel) {
      return descendants(this).filter(function (c) { return matchesSelector(c, sel); });
    },
    focus: function () {}
  };
  Object.defineProperty(node, "innerHTML", {
    get: function () { return this._innerHTML || ""; },
    set: function (html) { this._innerHTML = html; this.children = parseFragment(html); }
  });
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

/* The overview: the Warangal risk shape, its panel, and the pesticide panel. */
const overview = hosts["overview"];
const walk = function (node, visit) {
  visit(node);
  (node.children || []).forEach(function (c) { walk(c, visit); });
};
const classOf = function (node) {
  return String((node.attributes && node.attributes.class) || node.className || "");
};
let riskPaths = 0, riskPanels = 0, pesticidePanels = 0;
walk(overview, function (node) {
  const cls = classOf(node);
  if (cls.indexOf("warangal-risk") >= 0 && node.tagName === "svg") riskPaths++;
  if (cls.indexOf("overview__risk") >= 0) riskPanels++;
  if (cls.indexOf("pesticide-panel") >= 0) pesticidePanels++;
});
if (!riskPaths) problems.push("the overview drew no Warangal risk shape");
if (!riskPanels) problems.push("the overview drew no risk panel");
if (!pesticidePanels) problems.push("the overview drew no pesticide panel");

/* The mechanism: the weekly grid, the pest lines and the legend. */
const mechanism = hosts["mechanism"];
let grid = 0, ticks = 0, pestLines = 0, legendItems = 0;
walk(mechanism, function (node) {
  const cls = classOf(node);
  const attrs = node.attributes || {};
  if (cls.indexOf("chart__grid") >= 0) grid++;
  if (cls.indexOf("chart__tick") >= 0) ticks++;
  if (attrs["data-pest"]) pestLines++;
  if (cls.indexOf("mechanism__legend-item") >= 0) legendItems++;
});
if (!grid) problems.push("the mechanism chart drew no weekly grid");
if (!ticks) problems.push("the mechanism chart drew no axis ticks");
if (!pestLines) problems.push("the mechanism chart drew no pest lines");
if (!legendItems) problems.push("the mechanism chart drew no legend");

if (problems.length) {
  console.error(JSON.stringify({ ok: false, problems: problems }, null, 2));
  process.exit(1);
}
console.log(JSON.stringify({
  ok: true,
  the_risk_shapes: riskPaths,
  the_risk_panels: riskPanels,
  the_pesticide_panels: pesticidePanels,
  the_grid_lines: grid,
  the_axis_ticks: ticks,
  the_pest_lines: pestLines,
  the_legend_items: legendItems
}, null, 2));
