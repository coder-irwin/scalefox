import React, { useCallback, useEffect, useRef, useState } from "react";
import { isRunActive, isBankOtpVisible, subscribeRunActivity } from "../runActivity";

// 27 Dec 2026 (public app step 12 + 13): in-app update and light mode, shown at the bottom of the sidebar.
// - "Update available vX.Y.Z" + Update button (admin only). Disabled while any checkout / bulk / payment runs: the
//   server's busy list (every store) and this tab's own run flags (runActivity, same as the auto-reload guard).
// - While updating: progress from /api/update/progress (the updater's log). The app restarts by itself; this panel keeps
//   polling through the restart and then shows the result: a short headline ("Updated to vX", "Update to vX failed -
//   your data was kept") with the updater's raw reason folded under "Details" (28 Dec 2026: no traceback in the headline).
// - Light mode: one switch (settings.json light_mode; ON by default for an installed app).
// - "Check stores every 6 hours" (28 Dec 2026): settings.json store_health; OFF by default for an installed app.
// - "Approve each order myself (default)" (27 Dec 2026, owner): settings.json approve_each_order; ON by default for an
//   installed app. It is the order window's starting tick; the box can still be unticked there for one window's runs.
const API = "/api/update";
const IDLE_POLL_MS = 5 * 60 * 1000;
const UPDATE_POLL_MS = 2500;
const SEEN_KEY = "scalefox.update.resultSeen";

async function getJson(url, opts) {
  const res = await fetch(url, { ...opts, signal: AbortSignal.timeout(15000) });
  let data = {};
  try { data = await res.json(); } catch { /* restart in progress: not JSON */ }
  if (!res.ok) throw new Error(data.error || `Server returned ${res.status}`);
  return data;
}

export default function UpdatePanel({ user = null }) {
  const [st, setSt] = useState(null);
  const [prog, setProg] = useState(null);
  const [updating, setUpdating] = useState(false);   // pressed Update in this tab (survives the app restart)
  const [offline, setOffline] = useState(false);
  const [error, setError] = useState("");
  const [localBusy, setLocalBusy] = useState(() => isRunActive() || isBankOtpVisible());
  const [light, setLight] = useState(null);
  const [lightMsg, setLightMsg] = useState("");
  const [seen, setSeen] = useState(() => { try { return localStorage.getItem(SEEN_KEY) || ""; } catch { return ""; } });
  const startedAt = useRef(0);
  const sawRunning = useRef(false);  // 29 Dec 2026: the updater was seen running after our press
  const isAdmin = !user || user.role === "admin";

  const refresh = useCallback(async (force = false) => {
    try {
      const data = await getJson(`${API}/status${force ? "?refresh=1" : ""}`);
      setSt(data);
      setOffline(false);
      return data;
    } catch {
      setOffline(true);  // the app is restarting (or stopped)
      return null;
    }
  }, []);

  useEffect(() => {
    refresh();
    getJson("/api/settings/light-mode").then(setLight).catch(() => {});
    const unsub = subscribeRunActivity(() => setLocalBusy(isRunActive() || isBankOtpVisible()));
    return () => unsub();
  }, [refresh]);

  const running = updating || Boolean(st?.update_running);
  useEffect(() => {
    const t = setInterval(async () => {
      if (!running) { refresh(); return; }
      try {
        setProg(await getJson(`${API}/progress`));
        setOffline(false);
      } catch { setOffline(true); }
      const data = await refresh();
      if (data?.update_running) sawRunning.current = true;
      if (!updating || !data || data.update_running) return;
      // finished: the updater is no longer running and wrote a result after our press (its clock = this computer's)
      const done = Date.parse(String(data.result?.finished_at || "").replace(" ", "T"));
      if (Number.isFinite(done) && done >= startedAt.current - 2000) {
        setUpdating(false);
      } else if (!sawRunning.current && Date.now() - startedAt.current > 90000) {
        // never seen running in 90 s: it did not start
        setUpdating(false);
        setError("The update did not start (nothing was changed). Details: logs/update-run.log in the data folder.");
      } else if (sawRunning.current && Date.now() - startedAt.current > 15 * 60000) {
        // 29 Dec 2026: it ran (slow PCs wait up to 4 min for the new version) but wrote no result in 15 min
        setUpdating(false);
        setError("The update is taking much longer than expected. Scalefox finishes or undoes it by itself at the "
          + "next start; then press \"Send logs to developer\". Details: logs/update.log in the data folder.");
      }
    }, running ? UPDATE_POLL_MS : IDLE_POLL_MS);
    return () => clearInterval(t);
  }, [running, updating, refresh]);

  const busyList = st?.busy || [];
  const blocked = localBusy || busyList.length > 0;
  const startUpdate = async () => {
    setError("");
    if (blocked) return;
    try {
      await getJson(`${API}/apply`, { method: "POST", headers: { "Content-Type": "application/json" }, body: "{}" });
      startedAt.current = Date.now();
      sawRunning.current = false;
      setUpdating(true);
      setProg({ message: "Starting the update…", log: [] });
    } catch (err) { setError(err.message); }
  };

  const saveLight = async (changes) => {
    setLightMsg("");
    try {
      setLight(await getJson("/api/settings/light-mode", { method: "PUT", headers: { "Content-Type": "application/json" },
        body: JSON.stringify(changes) }));
    } catch (err) { setLightMsg(err.message); }
  };
  const toggleLight = () => saveLight({ light_mode: !light?.light_mode });
  // 28 Dec 2026: background store check (a test search on every store); off by default in an installed app
  const toggleStoreHealth = () => saveLight({ store_health: !light?.store_health });
  const toggleApproveEach = () => saveLight({ approve_each_order: !light?.approve_each_order });

  if (!st && !light) return null;
  const result = st?.result;
  const showResult = result && !running && result.finished_at && result.finished_at !== seen
    && (result.changed || result.rolled_back || result.state !== "ok");
  const box = { margin: "8px 12px", padding: "10px 12px", borderRadius: 8, fontSize: 12.5, lineHeight: 1.4 };
  const lastLines = (prog?.log || []).slice(-3);
  // 28 Dec 2026 (H16 P2): the server says "Up to date (vX)" also when the release feed has no release at all
  // (latest: null); only a found release that is not newer is "up to date".
  const idleOk = Boolean(st && st.installed && !st.update_available && !running && !st.check_error);
  const noRelease = idleOk && (st.latest === null || st.latest === undefined || st.latest === "");

  return (
    <div data-testid="update-panel" style={{ borderTop: "1px solid #e5e7eb", paddingBottom: 4 }}>
      {st && st.update_available && !running && (
        <div data-testid="update-banner" style={{ ...box, background: "#eff6ff", border: "1px solid #93c5fd", color: "#1e3a8a" }}>
          <strong>Update available {st.latest}</strong>
          <div style={{ color: "#475569" }}>You have {st.current}. Your data is backed up first; a failed update rolls back by itself.</div>
          {isAdmin ? (
            <button type="button" data-testid="update-button" onClick={startUpdate} disabled={blocked}
              title={blocked ? "Finish or stop the running checkout first" : `Install ${st.latest}`}
              style={{ marginTop: 6, padding: "5px 12px", borderRadius: 6, border: "none", fontSize: 12.5,
                background: blocked ? "#cbd5e1" : "#2563eb", color: "#fff", cursor: blocked ? "not-allowed" : "pointer" }}>
              Update
            </button>
          ) : <div style={{ marginTop: 4 }}>Ask the admin to update.</div>}
          {blocked && (
            <div data-testid="update-blocked" style={{ marginTop: 4, color: "#b45309" }}>
              Waits until no checkout runs{busyList.length ? ` (${busyList.join("; ")})` : ""}.
            </div>
          )}
          {error && <div data-testid="update-error" style={{ marginTop: 4, color: "#b91c1c" }}>{error}</div>}
        </div>
      )}
      {running && (
        <div data-testid="update-progress" style={{ ...box, background: "#f8fafc", border: "1px solid #cbd5e1", color: "#0f172a" }}>
          <strong>Updating{st?.latest ? ` to ${st.latest}` : ""}…</strong>
          {typeof (prog?.percent ?? st?.progress?.percent) === "number" && (
            <div style={{ height: 6, background: "#e2e8f0", borderRadius: 3, margin: "6px 0" }}>
              <div style={{ width: `${prog?.percent ?? st?.progress?.percent}%`, height: 6, background: "#2563eb", borderRadius: 3 }} />
            </div>
          )}
          <div>{offline ? "Scalefox is restarting… this page reconnects by itself." : (prog?.message || st?.progress?.message || "Working…")}</div>
          {lastLines.length > 0 && (
            <pre style={{ margin: "6px 0 0", whiteSpace: "pre-wrap", fontSize: 10.5, color: "#64748b", maxHeight: 70, overflow: "hidden" }}>
              {lastLines.map((l) => l.replace(/^\S+ \S+ \w+ /, "")).join("\n")}
            </pre>
          )}
        </div>
      )}
      {error && !(st && st.update_available && !running) && (
        <div data-testid="update-error" style={{ ...box, background: "#fef2f2", border: "1px solid #fca5a5", color: "#7f1d1d" }}>{error}</div>
      )}
      {showResult && (
        <div data-testid="update-result" style={{ ...box, overflowWrap: "anywhere", minWidth: 0,
          background: result.state === "ok" ? "#f0fdf4" : "#fef2f2",
          border: `1px solid ${result.state === "ok" ? "#86efac" : "#fca5a5"}`,
          color: result.state === "ok" ? "#14532d" : "#7f1d1d" }}>
          {/* 28 Dec 2026: capped height, scrolls inside (one scroll area), so a long Details text never squeezes the
              menu above; the OK button stays visible below it. */}
          <div data-testid="update-result-body" style={{ maxHeight: "max(96px, 22vh)", overflowY: "auto", overflowX: "hidden" }}>
            <strong data-testid="update-result-headline" style={{ display: "block", overflowWrap: "anywhere" }}>{result.headline}</strong>
            {result.subline && <div>{result.subline}</div>}
            {result.state !== "ok" && <div>Running {st.current}.</div>}
            {result.advice && (
              <div data-testid="update-result-advice" style={{ marginTop: 4, whiteSpace: "pre-wrap", overflowWrap: "anywhere" }}>
                {result.advice}
              </div>
            )}
            {result.details && (
              <details data-testid="update-result-details" style={{ marginTop: 4 }}>
                <summary style={{ cursor: "pointer", fontSize: 11.5 }}>Details</summary>
                <pre style={{ margin: "4px 0 0", whiteSpace: "pre-wrap", overflowWrap: "anywhere", wordBreak: "break-word",
                  fontSize: 10.5, color: "#475569", background: "#fff", padding: 6, borderRadius: 4 }}>
                  {result.details}
                </pre>
              </details>
            )}
          </div>
          <button type="button" onClick={() => { try { localStorage.setItem(SEEN_KEY, result.finished_at); } catch { /* ignore */ } setSeen(result.finished_at); }}
            style={{ display: "block", marginTop: 4, background: "none", border: "none", color: "#2563eb", cursor: "pointer", padding: 0, fontSize: 12 }}>
            OK
          </button>
        </div>
      )}
      <div style={{ padding: "6px 18px 2px", fontSize: 11.5, color: "#64748b", display: "flex", justifyContent: "space-between", gap: 6, alignItems: "center" }}>
        <span data-testid="update-version" title={st?.installed ? (st.check_error || (noRelease ? "No published release found yet" : st.message)) : st?.message}>
          Scalefox {st?.current || ""}{st && !st.installed ? " · developer copy" : idleOk ? (noRelease ? " · no published release found yet" : " · up to date") : ""}
        </span>
        {light && isAdmin && (
          <button type="button" data-testid="light-mode-toggle" onClick={toggleLight}
            title={light.light_mode
              ? `Light mode: at most ${light.max_chrome_windows} store windows at once, live view every ${light.live_view_interval_s} s, idle windows closed after ${light.idle_close_minutes} min. Click to turn off.`
              : "Light mode is off: no window limit, fast live view. Click to turn on (recommended on a laptop)."}
            style={{ background: light.light_mode ? "#ecfdf5" : "#f1f5f9", border: `1px solid ${light.light_mode ? "#6ee7b7" : "#cbd5e1"}`,
              color: light.light_mode ? "#065f46" : "#475569", borderRadius: 10, padding: "1px 8px", fontSize: 11, cursor: "pointer",
              whiteSpace: "nowrap", flexShrink: 0 }}>
            Light mode {light.light_mode ? "on" : "off"}
          </button>
        )}
      </div>
      {light && isAdmin && light.store_health_interval_hours > 0 && (
        <label data-testid="store-health-toggle" title="A test search on every store in the background, to spot a store that changed or blocks searches. Off: no searches run unless you start one."
          style={{ padding: "2px 18px 2px", fontSize: 11.5, color: "#64748b", display: "flex", gap: 6, alignItems: "center", cursor: "pointer" }}>
          <input type="checkbox" data-testid="store-health-checkbox" checked={Boolean(light.store_health)} onChange={toggleStoreHealth}
            style={{ margin: 0 }} />
          Check stores every {light.store_health_interval_hours} hours
        </label>
      )}
      {light && isAdmin && typeof light.approve_each_order === "boolean" && (
        <label data-testid="approve-each-default-toggle" title="On: every order (single Buy and bulk, Cash on Delivery too) stops at the store's final step and waits for you to press Approve. The order window starts with 'Approve each order myself' ticked; untick it there for one run. Off: Cash on Delivery is placed directly and card / UPI / net banking go straight to the payment page."
          style={{ padding: "2px 18px 2px", fontSize: 11.5, color: "#64748b", display: "flex", gap: 6, alignItems: "center", cursor: "pointer" }}>
          <input type="checkbox" data-testid="approve-each-default-checkbox" checked={light.approve_each_order} onChange={toggleApproveEach}
            style={{ margin: 0 }} />
          Approve each order myself (default)
        </label>
      )}
      {lightMsg && <div style={{ padding: "0 18px", fontSize: 11.5, color: "#b91c1c" }}>{lightMsg}</div>}
    </div>
  );
}
