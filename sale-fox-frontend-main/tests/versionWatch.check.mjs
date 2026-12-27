// Checks for src/utils/versionWatch.js (no JS test runner in this project). Run: node tests/versionWatch.check.mjs
import assert from "node:assert/strict";
import {
  IDLE_MS, bundleName, findLoadedBundle, isNewVersion, isTextEntry, decideIdle,
  parseReloadRecord, reloadOutcome, canAutoReload, readScreenSignals,
} from "../src/utils/versionWatch.js";

let passed = 0;
const t = (name, fn) => { fn(); passed += 1; console.log(`ok - ${name}`); };

t("bundleName extracts the entry bundle", () => {
  assert.equal(bundleName("/assets/index-yv1vYi8e.js"), "index-yv1vYi8e.js");
  assert.equal(bundleName("http://127.0.0.1:5077/assets/index-A_b-9.js?v=1"), "index-A_b-9.js");
  assert.equal(bundleName("index-yv1vYi8e.js"), "index-yv1vYi8e.js");
  assert.equal(bundleName("index-yv1vYi8e.js|2026-12-18T10:59"), null); // the combined "version" field is not a bundle
  assert.equal(bundleName("/src/main.jsx"), null);
  assert.equal(bundleName("/assets/vendor-abc.js"), null);
  assert.equal(bundleName(""), null);
  assert.equal(bundleName(undefined), null);
});

t("findLoadedBundle reads <script src> tags", () => {
  const doc = (srcs) => ({ querySelectorAll: () => srcs.map((s) => ({ getAttribute: () => s })) });
  assert.equal(findLoadedBundle(doc(["/favicon.js", "/assets/index-yv1vYi8e.js"])), "index-yv1vYi8e.js");
  assert.equal(findLoadedBundle(doc(["/src/main.jsx"])), null); // dev server
  assert.equal(findLoadedBundle(null), null);
});

t("isNewVersion compares bundle names", () => {
  assert.equal(isNewVersion("index-old.js", "index-new.js"), true);
  assert.equal(isNewVersion("index-same.js", "index-same.js"), false);
  assert.equal(isNewVersion("index-same.js", "/assets/index-same.js"), false);
  assert.equal(isNewVersion(null, "index-new.js"), false); // unknown page bundle: never reload
  assert.equal(isNewVersion("index-old.js", ""), false); // server did not say: never reload
  assert.equal(isNewVersion("index-old.js", null), false);
  assert.equal(isNewVersion("index-old.js", "garbage"), false);
});

t("isTextEntry", () => {
  assert.equal(isTextEntry({ tagName: "INPUT", type: "text" }), true);
  assert.equal(isTextEntry({ tagName: "INPUT", type: "number" }), true);
  assert.equal(isTextEntry({ tagName: "INPUT", type: "" }), true);
  assert.equal(isTextEntry({ tagName: "TEXTAREA" }), true);
  assert.equal(isTextEntry({ tagName: "SELECT" }), true);
  assert.equal(isTextEntry({ tagName: "DIV", isContentEditable: true }), true);
  assert.equal(isTextEntry({ tagName: "INPUT", type: "checkbox" }), false);
  assert.equal(isTextEntry({ tagName: "INPUT", type: "button" }), false);
  assert.equal(isTextEntry({ tagName: "BUTTON" }), false);
  assert.equal(isTextEntry(null), false);
});

t("decideIdle: idle only when every signal is clear", () => {
  const quiet = { msSinceInput: IDLE_MS };
  assert.deepEqual(decideIdle(quiet), { idle: true, reasons: [] });
  assert.equal(decideIdle({ ...quiet, msSinceInput: IDLE_MS + 5000 }).idle, true);
  for (const [k, reason] of [
    ["modalOpen", "window open"], ["runActive", "run in progress"], ["bankOtp", "bank OTP waiting"],
    ["inputFocused", "typing"], ["typedText", "unsent text"], ["pageBusy", "page busy"],
  ]) {
    const r = decideIdle({ ...quiet, [k]: true });
    assert.equal(r.idle, false, k);
    assert.deepEqual(r.reasons, [reason], k);
  }
  assert.deepEqual(decideIdle({ msSinceInput: IDLE_MS - 1 }), { idle: false, reasons: ["recent input"] });
  assert.equal(decideIdle({ msSinceInput: NaN }).idle, false);
  assert.equal(decideIdle({}).idle, false); // default: just had input
  assert.equal(decideIdle().idle, false);
  assert.equal(decideIdle({ msSinceInput: 10, idleMs: 5 }).idle, true);
  assert.deepEqual(decideIdle({ modalOpen: true, runActive: true, msSinceInput: 0 }).reasons,
    ["window open", "run in progress", "recent input"]);
});

t("reload record parsing", () => {
  assert.equal(parseReloadRecord(null), null);
  assert.equal(parseReloadRecord("not json"), null);
  assert.equal(parseReloadRecord('{"from":1}'), null);
  assert.deepEqual(parseReloadRecord('{"from":"index-a.js","to":"index-b.js","at":1}'),
    { from: "index-a.js", to: "index-b.js", at: 1 });
});

t("reloadOutcome after page load", () => {
  const rec = { from: "index-old.js", to: "index-new.js" };
  assert.equal(reloadOutcome(null, "index-old.js"), "none");
  assert.equal(reloadOutcome(rec, "index-new.js"), "arrived");
  assert.equal(reloadOutcome(rec, "index-old.js"), "stuck"); // cache served the old bundle again
  assert.equal(reloadOutcome(rec, "index-other.js"), "stale");
});

t("canAutoReload: one automatic reload per target, never a loop", () => {
  const rec = { from: "index-old.js", to: "index-new.js" };
  assert.equal(canAutoReload(null, "index-old.js", "index-new.js"), true);
  assert.equal(canAutoReload(rec, "index-old.js", "index-new.js"), false); // already tried: stop, show the bar
  assert.equal(canAutoReload(rec, "index-old.js", "index-newer.js"), true); // a later deploy gets its own try
  assert.equal(canAutoReload(rec, "index-new.js", "index-newer.js"), true);
  assert.equal(canAutoReload(null, null, "index-new.js"), false);
  assert.equal(canAutoReload(null, "index-old.js", null), false);
});

t("simulated loop: second page load on the old bundle does not reload again", () => {
  const storage = new Map();
  const loaded = "index-old.js"; const target = "index-new.js";
  // first load: allowed, record written before reload
  assert.equal(canAutoReload(parseReloadRecord(storage.get("k")), loaded, target), true);
  storage.set("k", JSON.stringify({ from: loaded, to: target, at: 1 }));
  // second load: cache gave the old bundle again
  const rec = parseReloadRecord(storage.get("k"));
  assert.equal(reloadOutcome(rec, loaded), "stuck");
  assert.equal(canAutoReload(rec, loaded, target), false);
});

t("readScreenSignals on a fake DOM", () => {
  const el = (props = {}) => ({ isConnected: true, getClientRects: () => [1], ...props });
  const makeDoc = ({ modal = [], run = [], active = null } = {}) => {
    const body = {};
    return {
      body,
      activeElement: active || body,
      querySelectorAll: (sel) => (sel.includes("samsung-bulk-modal-overlay") ? modal : sel.includes("is-running") ? run : []),
    };
  };
  assert.deepEqual(readScreenSignals(makeDoc(), new Set()),
    { modalOpen: false, runActive: false, inputFocused: false, typedText: false });
  assert.equal(readScreenSignals(makeDoc({ modal: [el()] })).modalOpen, true);
  assert.equal(readScreenSignals(makeDoc({ modal: [el({ getClientRects: () => [] })] })).modalOpen, false); // hidden
  assert.equal(readScreenSignals(makeDoc({ run: [el()] })).runActive, true);
  assert.equal(readScreenSignals(makeDoc({ active: { tagName: "INPUT", type: "text" } })).inputFocused, true);
  assert.equal(readScreenSignals(makeDoc({ active: { tagName: "BUTTON" } })).inputFocused, false);
  const typedBox = el({ tagName: "INPUT", type: "text", value: "iphone 16" });
  const cleared = el({ tagName: "INPUT", type: "text", value: "" });
  const gone = el({ tagName: "INPUT", type: "text", value: "x", isConnected: false });
  const typed = new Set([typedBox, cleared, gone]);
  assert.equal(readScreenSignals(makeDoc(), typed).typedText, true);
  assert.equal(typed.has(cleared), false); // pruned
  assert.equal(typed.has(gone), false); // pruned
  typedBox.value = "";
  assert.equal(readScreenSignals(makeDoc(), typed).typedText, false);
});

console.log(`\n${passed} checks passed`);
