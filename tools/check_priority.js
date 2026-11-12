/* A DOM-free harness for the priority view: the model table, the visit list and the
 * flight plan are rendered from the published payload.
 *
 * The page is plain scripts with no build step, so the module is loaded in node with a
 * stubbed `window`/`document`. It checks that the three sections render, that the
 * cross-validation scheme is printed inline, and that no section is empty.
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

let host = "";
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
    getElementById: function (id) {
      return {
        addEventListener: function () {}, value: "", textContent: "", hidden: false,
        set innerHTML(v) { if (id === "priority") host = v; },
        get innerHTML() { return host; },
        appendChild: function () {}, querySelector: function () { return null; },
        querySelectorAll: function () { return []; }, dataset: {}, style: {}
      };
    },
    querySelector: function () { return null; },
    querySelectorAll: function () { return []; },
    createElement: function () { return { style: {}, dataset: {}, appendChild: function () {} }; },
    body: { innerHTML: "" }
  },
  location: { hash: "" },
  history: { replaceState: function () {} },
  Math: Math, Date: Date, JSON: JSON, Object: Object, Array: Array, String: String,
  Number: Number, Boolean: Boolean, isNaN: isNaN, parseInt: parseInt, parseFloat: parseFloat
};
sandbox.window.document = sandbox.document;
sandbox.globalThis = sandbox;

const code = fs.readFileSync(path.join(ROOT, "site", "assets", "risk.js"), "utf8");
vm.createContext(sandbox);
vm.runInContext(code, sandbox);
sandbox.window.App.priority.render();

const problems = [];
if (!host) problems.push("the priority view rendered nothing");
["The model", "The label corpus", "The visit list", "The flight plan"].forEach(function (h) {
  if (host.indexOf(h) < 0) problems.push("the section is missing: " + h);
});
/* the cross-validation scheme must be printed inline, not in a footnote */
if (host.indexOf("leave-one-location-out") < 0) {
  problems.push("the cross-validation scheme is not printed inline");
}
if (host.indexOf("leave-one-week-out") < 0) {
  problems.push("the second cross-validation scheme is not printed inline");
}
/* the weak supervision must be stated */
if (host.indexOf("weak supervision") < 0) {
  problems.push("the weak supervision is not stated");
}
/* the CV scheme must not be pooled */
if (host.indexOf("never pooled") < 0) {
  problems.push("the pooling of the two schemes is not refused");
}
if (host.indexOf("candidate") < 0) {
  problems.push("the residual is not named as a candidate");
}

if (problems.length) {
  console.error(JSON.stringify({ ok: false, problems: problems }, null, 2));
  process.exit(1);
}
console.log(JSON.stringify({ ok: true, bytes: host.length }, null, 2));
