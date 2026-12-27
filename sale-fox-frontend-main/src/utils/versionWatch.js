// 18 Dec 2026: "refresh everywhere" - after a deploy every open dashboard tab moves to the new build by itself,
// but only when the person is idle. This file holds the decisions as plain functions (no React, no imports) so they
// can be checked with node (tests/versionWatch.check.mjs); useBuildWatch.js wires them to the page.

export const POLL_MS = 60000; // ask /api/build-info this often
export const RECHECK_MS = 15000; // once a new version is known, re-check "is the person idle?" this often
export const IDLE_MS = 60000; // no keyboard/mouse/touch input for this long counts as idle
export const MIN_FETCH_GAP_MS = 5000; // focus + visibilitychange fire together; one fetch is enough

export const RELOAD_KEY = "salefox-version-reload"; // sessionStorage: {from, to, at} of the last version reload
export const VIEW_KEY = "salefox-version-view"; // sessionStorage: the tab/store on screen, restored after the reload

// Elements that mean "a window is open over the page": the order window and the other overlays in src/components.
export const MODAL_SELECTOR = [
  '[role="dialog"]',
  '[role="alertdialog"]',
  '[aria-modal="true"]',
  "dialog[open]",
  ".samsung-bulk-modal-overlay", // SamsungBulkBotModal (order / bulk window)
  ".offers-modal-overlay", // BankOffersAndComparisonModal
  ".ce-overlay", // CompareEverywhere
  ".orders-detail", // OrdersPage order detail
].join(",");

// Elements that mean "an automation run is in progress on screen".
export const RUN_SELECTOR = [
  ".samsung-bulk-modal-container.is-running",
  '[data-run-active="true"]',
  '[data-testid="bank-otp-banner"]',
].join(",");

const TEXT_INPUT_TYPES = new Set([
  "", "text", "search", "email", "number", "tel", "password", "url", "date", "datetime-local", "month", "time", "week",
]);

/** "index-AbC123.js" from a script src / path / bare name; null when it is not a Vite entry bundle. */
export function bundleName(src) {
  if (!src || typeof src !== "string") return null;
  const m = src.split("?")[0].split("#")[0].match(/(?:^|\/)(index-[\w-]+\.js)$/);
  return m ? m[1] : null;
}

/** The entry bundle this page was loaded with, from its <script src=".../assets/index-XXXX.js"> tags. */
export function findLoadedBundle(doc) {
  if (!doc?.querySelectorAll) return null;
  for (const s of doc.querySelectorAll("script[src]")) {
    const name = bundleName(s.getAttribute("src"));
    if (name) return name;
  }
  return null; // Vite dev server (/src/main.jsx): nothing to compare, the watcher stays off
}

/** True only when both names are known and the server now serves a different bundle. */
export function isNewVersion(loadedBundle, serverFrontend) {
  const server = bundleName(serverFrontend);
  return Boolean(loadedBundle && server && server !== loadedBundle);
}

/** Is this element a place where a person types text? (checkboxes, buttons, ranges are not) */
export function isTextEntry(el) {
  if (!el || typeof el !== "object") return false;
  if (el.isContentEditable) return true;
  const tag = String(el.tagName || "").toUpperCase();
  if (tag === "TEXTAREA" || tag === "SELECT") return true;
  if (tag !== "INPUT") return false;
  return TEXT_INPUT_TYPES.has(String(el.type || "").toLowerCase());
}

/**
 * The idle decision. Every signal must be clear:
 *   modalOpen   - an order window / dialog is open
 *   runActive   - an automation run is shown in progress (or this tab reported one)
 *   bankOtp     - the bank-OTP banner is up
 *   inputFocused- the cursor is in a text box
 *   typedText   - a text box the person typed into still holds text
 *   pageBusy    - the app says its screen would be lost (search results on screen, live search running)
 *   msSinceInput- ms since the last key / click / wheel / touch / mouse move
 */
export function decideIdle({
  modalOpen = false, runActive = false, bankOtp = false, inputFocused = false, typedText = false,
  pageBusy = false, msSinceInput = 0, idleMs = IDLE_MS,
} = {}) {
  const reasons = [];
  if (modalOpen) reasons.push("window open");
  if (runActive) reasons.push("run in progress");
  if (bankOtp) reasons.push("bank OTP waiting");
  if (inputFocused) reasons.push("typing");
  if (typedText) reasons.push("unsent text");
  if (pageBusy) reasons.push("page busy");
  if (!(Number.isFinite(msSinceInput) && msSinceInput >= idleMs)) reasons.push("recent input");
  return { idle: reasons.length === 0, reasons };
}

/** Parse the sessionStorage record; anything malformed counts as "none". */
export function parseReloadRecord(raw) {
  if (!raw) return null;
  try {
    const r = JSON.parse(raw);
    return r && typeof r.from === "string" && typeof r.to === "string" ? r : null;
  } catch {
    return null;
  }
}

/**
 * Right after page load: did the last version reload work?
 *   "none"    - no reload was recorded
 *   "arrived" - the page now runs the bundle we reloaded to (clear the record)
 *   "stuck"   - the page still runs the bundle we reloaded from (cache) - never auto-reload to that target again
 *   "stale"   - the record is about some other bundle pair (clear it)
 */
export function reloadOutcome(record, loadedBundle) {
  if (!record) return "none";
  if (record.to === loadedBundle) return "arrived";
  if (record.from === loadedBundle) return "stuck";
  return "stale";
}

/** One automatic reload per target bundle: refuse if we already reloaded from this bundle to this target. */
export function canAutoReload(record, loadedBundle, targetBundle) {
  if (!loadedBundle || !targetBundle) return false;
  return !(record && record.from === loadedBundle && record.to === targetBundle);
}

/** Read what is on screen right now (DOM only; `typed` = Set of elements the person typed into). */
export function readScreenSignals(doc, typed) {
  const visible = (el) => Boolean(el && el.isConnected !== false && el.getClientRects && el.getClientRects().length);
  const anyVisible = (selector) => [...doc.querySelectorAll(selector)].some(visible);
  const active = doc.activeElement;
  let typedText = false;
  if (typed) {
    for (const el of [...typed]) {
      if (!el.isConnected) { typed.delete(el); continue; } // field gone (page/tab changed)
      const value = el.isContentEditable ? el.textContent : el.value;
      if (String(value ?? "").trim() !== "" && visible(el)) typedText = true;
      else if (String(value ?? "").trim() === "") typed.delete(el); // cleared (sent or emptied)
    }
  }
  return {
    modalOpen: anyVisible(MODAL_SELECTOR),
    runActive: anyVisible(RUN_SELECTOR),
    inputFocused: Boolean(active && active !== doc.body && isTextEntry(active)),
    typedText,
  };
}
