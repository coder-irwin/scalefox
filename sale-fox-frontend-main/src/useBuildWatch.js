// 17 Dec 2026, reworked 18 Dec 2026 ("refresh everywhere"): every open dashboard tab moves to a newly deployed
// build by itself, without disturbing the person using it.
//  - Polls /api/build-info every 60 s and on window focus / tab becoming visible. Network errors are ignored
//    (the backend restarts for ~4 s during a deploy).
//  - New version = build-info "frontend" differs from the index-XXXX.js this page was loaded with.
//  - Reloads only when idle (see decideIdle in utils/versionWatch.js): no window/dialog open, no run in progress,
//    no bank-OTP wait, no text box focused or holding typed text, App's isBusy() false, no input for 60 s.
//    Otherwise App shows a small bar
//    with "Load now" and this re-checks every 15 s.
//  - At most one automatic reload per target bundle (sessionStorage); if the page comes back on the old bundle
//    (cache) it stops and shows the bar instead.
//  - The tab/store on screen is saved before the reload and restored after it (takeRestoredView).
import { useCallback, useEffect, useRef, useState } from "react";
import { UNIFIED_API_BASE } from "./services/scrapersConfig";
import { isBankOtpVisible, isRunActive, subscribeRunActivity } from "./runActivity";
import {
  IDLE_MS, MIN_FETCH_GAP_MS, POLL_MS, RECHECK_MS, RELOAD_KEY, VIEW_KEY,
  canAutoReload, decideIdle, findLoadedBundle, isNewVersion, isTextEntry, bundleName,
  parseReloadRecord, readScreenSignals, reloadOutcome,
} from "./utils/versionWatch";

const session = {
  get: (k) => { try { return window.sessionStorage.getItem(k); } catch { return null; } },
  set: (k, v) => { try { window.sessionStorage.setItem(k, v); } catch { /* storage off: no loop guard possible */ } },
  del: (k) => { try { window.sessionStorage.removeItem(k); } catch { /* ignore */ } },
};

// Read once per page load (StrictMode runs state initialisers twice, so cache it here).
let restoredView;
export function takeRestoredView() {
  if (restoredView === undefined) {
    restoredView = null;
    const raw = session.get(VIEW_KEY);
    session.del(VIEW_KEY);
    try { restoredView = raw ? JSON.parse(raw) : null; } catch { restoredView = null; }
  }
  return restoredView;
}

/**
 * @param {() => object} [getView] returns the view to restore after a version reload (e.g. {activeTab}).
 * @param {() => boolean} [isBusy] true while the screen holds something a reload would lose.
 * @returns {{ show: boolean, stuck: boolean, loadNow: () => void }}
 */
export default function useBuildWatch(getView, isBusy) {
  const [bar, setBar] = useState({ show: false, stuck: false });
  const getViewRef = useRef(getView);
  const isBusyRef = useRef(isBusy);
  useEffect(() => { // keep the latest callbacks without restarting the watcher
    getViewRef.current = getView;
    isBusyRef.current = isBusy;
  });
  const reloadRef = useRef(() => {});

  useEffect(() => {
    const loaded = findLoadedBundle(document);
    if (!loaded) return undefined; // dev server: no built bundle to compare against

    // Did the previous version reload land on the new bundle?
    const outcome = reloadOutcome(parseReloadRecord(session.get(RELOAD_KEY)), loaded);
    if (outcome === "arrived" || outcome === "stale") session.del(RELOAD_KEY);

    let target = null;
    let stopped = false;
    let recheckTimer = null;
    let lastFetchAt = 0;
    let lastInputAt = Date.now(); // a freshly loaded page is never reloaded within its first minute
    const typed = new Set();

    const doReload = () => {
      if (stopped) return;
      stopped = true;
      if (target) session.set(RELOAD_KEY, JSON.stringify({ from: loaded, to: target, at: Date.now() }));
      try {
        const view = getViewRef.current?.();
        if (view) session.set(VIEW_KEY, JSON.stringify(view));
      } catch { /* the view is a nicety */ }
      window.location.reload(); // keeps location.href (path + search + hash)
    };
    reloadRef.current = doReload;

    const stopRecheck = () => {
      if (recheckTimer) clearInterval(recheckTimer);
      recheckTimer = null;
    };

    const reloadIfIdle = () => {
      if (stopped || !target) return;
      const allowed = canAutoReload(parseReloadRecord(session.get(RELOAD_KEY)), loaded, target);
      if (allowed) {
        const screen = readScreenSignals(document, typed);
        let pageBusy = false;
        try { pageBusy = Boolean(isBusyRef.current?.()); } catch { pageBusy = true; }
        const { idle } = decideIdle({
          ...screen,
          runActive: screen.runActive || isRunActive(),
          bankOtp: isBankOtpVisible(),
          pageBusy,
          msSinceInput: Date.now() - lastInputAt,
          idleMs: IDLE_MS,
        });
        if (idle) { doReload(); return; }
        if (!recheckTimer) recheckTimer = setInterval(reloadIfIdle, RECHECK_MS);
      } else {
        stopRecheck(); // already reloaded once to this bundle and still got the old one: leave it to the person
      }
      setBar((b) => (b.show && b.stuck === !allowed ? b : { show: true, stuck: !allowed }));
    };

    const check = async () => {
      if (stopped || Date.now() - lastFetchAt < MIN_FETCH_GAP_MS) return;
      lastFetchAt = Date.now();
      try {
        const r = await fetch(`${UNIFIED_API_BASE}/build-info`, { cache: "no-store", signal: AbortSignal.timeout(8000) });
        if (!r.ok || stopped) return;
        const data = await r.json();
        if (stopped) return;
        if (isNewVersion(loaded, data?.frontend)) {
          target = bundleName(data.frontend);
          reloadIfIdle();
        } else if (bundleName(data?.frontend) === loaded && target) {
          target = null; // server is back on our bundle (rollback): nothing to load
          stopRecheck();
          setBar({ show: false, stuck: false });
        }
      } catch {
        // backend restarting (~4 s during a deploy) or offline: try again next round
      }
    };

    const onActivity = (e) => {
      lastInputAt = Date.now();
      if (e.type === "input" && isTextEntry(e.target)) typed.add(e.target);
    };
    const onSubmit = (e) => {
      for (const el of e.target?.elements || []) typed.delete(el); // sent: no longer "unsent text"
    };
    const onVisible = () => { if (document.visibilityState === "visible") check(); };
    const activityEvents = ["keydown", "pointerdown", "mousemove", "wheel", "touchstart", "input"];
    activityEvents.forEach((t) => window.addEventListener(t, onActivity, { capture: true, passive: true }));
    window.addEventListener("submit", onSubmit, true);
    window.addEventListener("focus", check);
    document.addEventListener("visibilitychange", onVisible);
    const unsubscribe = subscribeRunActivity(reloadIfIdle);
    const pollTimer = setInterval(check, POLL_MS);
    check();

    return () => {
      stopped = true;
      clearInterval(pollTimer);
      stopRecheck();
      unsubscribe();
      activityEvents.forEach((t) => window.removeEventListener(t, onActivity, { capture: true }));
      window.removeEventListener("submit", onSubmit, true);
      window.removeEventListener("focus", check);
      document.removeEventListener("visibilitychange", onVisible);
      reloadRef.current = () => {};
    };
  }, []);

  const loadNow = useCallback(() => reloadRef.current(), []);
  return { ...bar, loadNow };
}
