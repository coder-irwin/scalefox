import { useCallback, useEffect, useRef, useState } from "react";
import { UNIFIED_API_BASE } from "../services/scrapersConfig";
import LiveWindow from "./LiveWindow";

// 19 Dec 2026 (owner, remote client via tunnel): sign in store profiles and Rediff inboxes from Account Setup only.
// The window opens on the owner's computer; this page shows it live (<LiveWindow>) so the person can click and type.
// Backend: POST /api/setup/signin + /api/automation/<store>/status, live/click, live/type (same engine driver);
// POST /api/setup/mailbox + GET /api/setup/mailbox/live, POST .../live/click, .../live/type; GET /api/setup/mailboxes.

const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
// "2026-12-19 14:05:33" (the app computer's local time) -> "19 Dec 14:05"
export function fmtWhen(value) {
  const m = /^(\d{4})-(\d{2})-(\d{2})[ T](\d{2}):(\d{2})/.exec(String(value || ""));
  if (!m) return String(value || "");
  return `${Number(m[3])} ${MONTHS[Number(m[2]) - 1] || m[2]} ${m[4]}:${m[5]}`;
}

// One rule for every profile: green only when the last record says signed in and the keep-alive has not found it
// signed out since; red otherwise (never signed in, last check signed out, or listed in keep-signed-in warnings).
export function profileStatus(store, profile, warnings = []) {
  const s = profile?.signin || {};
  const warn = (warnings || []).find((w) => w.store === store && Number(w.account) === Number(profile?.account));
  if (s.watching) return { tone: "wait", text: "Signing in now…", why: "sign-in window is open", needs: true };
  if (warn) return { tone: "bad", text: "Needs sign-in", why: `signed out${warn.checked_at ? ` (found ${fmtWhen(warn.checked_at)})` : ""}`, needs: true };
  if (s.signed_in) return { tone: "ok", text: "Signed in", why: s.checked_at ? `checked ${fmtWhen(s.checked_at)}` : "", needs: false };
  if (s.checked_at) return { tone: "bad", text: "Needs sign-in", why: `signed out at last check, ${fmtWhen(s.checked_at)}`, needs: true };
  return { tone: "bad", text: "Needs sign-in", why: "never signed in", needs: true };
}

export function StatusBadge({ status }) {
  return (
    <span className={`badge ${status.tone}`} title={status.why} data-testid="signin-status">
      {status.tone === "ok" ? "✓ " : ""}{status.text}
      {status.why && <span className="status-why">{status.why}</span>}
    </span>
  );
}

async function getJson(path) {
  const res = await fetch(`${UNIFIED_API_BASE}${path}`, { signal: AbortSignal.timeout(30000) });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) {
    const err = new Error(data.error || data.message || `Server returned ${res.status}`);
    err.status = res.status;
    throw err;
  }
  return data;
}

// Every Rediff inbox: GET /api/setup/mailboxes; an older server (404) -> built from the profiles in the overview.
// One row per login; "used" lists the store profiles that use it.
export function useMailboxes(overview) {
  const [list, setList] = useState(null);
  const [source, setSource] = useState("");
  const overviewRef = useRef(overview);
  overviewRef.current = overview;
  const fromOverview = useCallback(() => {
    const out = [];
    Object.entries(overviewRef.current?.stores || {}).forEach(([store, s]) => (s?.profiles || []).forEach((p) => {
      if (p.mailbox?.needed) out.push({ store, account: Number(p.account), login: p.email || "", ready: !!p.mailbox.ready });
    }));
    return out;
  }, []);
  const load = useCallback(async () => {
    let raw;
    try {
      const d = await getJson("/setup/mailboxes");
      raw = Array.isArray(d) ? d : (d.mailboxes || d.items || []);
      setSource("server");
    } catch {
      raw = fromOverview();
      setSource("profiles");
    }
    const byLogin = new Map();
    raw.forEach((m) => {
      const login = String(m.login || "").toLowerCase();
      if (!login) return;
      const row = byLogin.get(login) || { login, store: m.store, account: Number(m.account), ready: !!m.ready, used: [] };
      row.ready = row.ready || !!m.ready;
      if (m.store) row.used.push({ store: m.store, account: Number(m.account) });
      byLogin.set(login, row);
    });
    setList([...byLogin.values()].sort((a, b) => Number(a.ready) - Number(b.ready) || a.login.localeCompare(b.login)));
  }, [fromOverview]);
  useEffect(() => {
    load();
  }, [load]);
  return { mailboxes: list, source, reloadMailboxes: load };
}

function PrivacyNote({ keepHours, inbox }) {
  return inbox ? (
    <p className="lw-privacy">
      Nothing you type here is saved or logged. You type the password yourself, straight into Rediffmail's own page.
      The inbox then stays signed in on this computer.
    </p>
  ) : (
    <p className="lw-privacy">
      Nothing you type here is saved or logged. You type passwords and OTPs yourself, straight into the store's own page.
      Once you are signed in, the store window closes by itself and the profile stays signed in
      {keepHours === 0 ? "." : `; the app re-checks it every ${keepHours || 12} hours and marks it red here if it ever signs out.`}
    </p>
  );
}

function useEscape(onClose) {
  const ref = useRef(onClose);
  ref.current = onClose;
  useEffect(() => {
    const onKey = (e) => { const t = e.target; const typing = t && (t.tagName === "INPUT" || t.tagName === "TEXTAREA" || t.isContentEditable); if (e.key === "Escape" && !typing) ref.current?.(); };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, []);
}

// Store profile sign-in. `signin` is the profile's live record from /setup/overview (the page refreshes it).
export function StoreSigninPanel({ store, storeName, account, label, mode = "signin", signin, baselineCheckedAt = "",
  staleFrame = "", keepHours, hasLogin = true, reload, onClose, onRetry }) {
  const [seenWatching, setSeenWatching] = useState(false);
  const closeRef = useRef(onClose);
  closeRef.current = onClose;
  const reloadRef = useRef(reload);
  reloadRef.current = reload;
  useEscape(onClose);
  useEffect(() => { if (signin?.watching) setSeenWatching(true); }, [signin?.watching]);
  const signing = mode === "signin";
  const done = signing && !!signin?.signed_in && (seenWatching || (signin?.checked_at || "") !== (baselineCheckedAt || ""));
  const stopped = signing && !done && seenWatching && !signin?.watching;
  // keep the record fresh while the window is open (the page itself also polls every 4 s while a window is watched)
  useEffect(() => {
    if (!signing || done || stopped) return undefined;
    const t = setInterval(() => reloadRef.current?.(), 3000);
    return () => clearInterval(t);
  }, [signing, done, stopped]);
  useEffect(() => {
    if (!done) return undefined;
    const t = setTimeout(() => closeRef.current?.(), 3500);
    return () => clearTimeout(t);
  }, [done]);
  const base = `${UNIFIED_API_BASE}/automation/${store}`;
  const name = `${storeName} profile ${account}${label ? ` (${label})` : ""}`;
  return (
    <div className="lw-overlay" role="dialog" aria-modal="true" aria-label={`Sign in ${name}`} data-testid="signin-panel">
      <div className="lw-panel">
        <header>
          <h3>{signing ? `Sign in ${name}` : `${storeName} saved cards · profile ${account}`}</h3>
          <button type="button" className="btn small" onClick={onClose}>Close</button>
        </header>
        {done ? (
          <div className="lw-done" role="status" data-testid="signin-done">Signed in ✓
            <small>{storeName} profile {account} is saved. The window has closed by itself; this panel closes in a moment.</small>
            {hasLogin
              ? <small>Ready for bulk orders: this profile is listed under "Profiles to rotate" in the {storeName} order window
                  (if that window is already open, close and open it again).</small>
              : <small>To use it for orders, enter its login (mobile or email) in the {storeName} list on this page and save.</small>}</div>
        ) : (
          <>
            {signing ? (
              <>
              <ol className="lw-steps">
                <li>The store's sign-in page opens in a <b>Chrome window on this computer</b> and is shown below. You can type
                  straight into that Chrome window, or use the picture below:</li>
                <li><b>Click the store's login box</b> in the picture (the box for the mobile number or email), <b>type the
                  number or email</b> in the box under the picture and press <b>Send</b>. For the <b>OTP or password</b>, tick
                  <b> Type secret</b> first, then type it and press Send.</li>
                <li><b>Wait for "Signed in ✓"</b> here. The store window closes by itself.</li>
              </ol>
              <p className="lw-privacy"><b>New account?</b> Click the store's "Create account" / "Sign up" / "New to {storeName}?"
                link inside the picture. It is the same window, and when the store shows you signed in it is saved the same way.</p>
              </>
            ) : (
              <p className="lw-steps">The store's saved-cards page, live. Click in the picture and type below, as on the store's own site.</p>
            )}
            {stopped && (
              <div className="setup-msg warn" role="status">
                The sign-in window has closed before a sign-in was seen (it waits 15 minutes).{" "}
                {onRetry && <button type="button" className="btn small primary" onClick={onRetry}>Open it again</button>}
              </div>
            )}
            {!stopped && (
              <LiveWindow
                title=""
                frameUrl={`${base}/status`}
                clickUrl={`${base}/live/click`}
                typeUrl={`${base}/live/type`}
                staleFrame={staleFrame}
                waitingText={`Opening ${storeName} in a Chrome window on this computer… the page appears here in a few seconds.`}
                notFoundText={`The live view for ${storeName} is not on this server.`}
              />
            )}
            {signing && !stopped && (
              <p className="lw-privacy"><span className={`badge ${signin?.watching ? "wait" : "none"}`}>
                {signin?.watching ? "Waiting for you to sign in…" : "Starting…"}</span>{" "}
                {signin?.prefill_note
                  ? <><b>Pre-filled:</b> {signin.prefill_note}. Tick <b>Type secret</b>, click the password box in the picture, paste the password and press Send.</>
                  : "The OTP goes to the phone of that number: type it with Type secret."}</p>
            )}
            <PrivacyNote keepHours={keepHours} />
          </>
        )}
      </div>
    </div>
  );
}

// 28 Dec 2026 (owner): a store profile's sign-in password can be saved, ENCRYPTED on this computer (Windows: for this
// Windows user only), for a later sign-in filler; the person still types every OTP. The server only ever says saved
// yes / no (profile.password_saved from /setup/overview): the password is never shown, returned or logged.
// PUT /api/setup/passwords/<store>/<account> {password}; DELETE the same path.
async function sendPassword(store, account, method, body) {
  const res = await fetch(`${UNIFIED_API_BASE}/setup/passwords/${encodeURIComponent(store)}/${encodeURIComponent(account)}`, {
    method,
    headers: { "Content-Type": "application/json" },
    body: body ? JSON.stringify(body) : undefined,
    signal: AbortSignal.timeout(30000),
  });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(data.error || data.message || `Server returned ${res.status}`);
  return data;
}

export function StorePasswordControl({ store, storeName, account, saved, disabled = false, onChanged }) {
  const [editing, setEditing] = useState(false);
  const [value, setValue] = useState("");
  const [busy, setBusy] = useState("");
  const [note, setNote] = useState(null); // {kind, text}
  const close = () => { setEditing(false); setValue(""); };
  const save = async (e) => {
    e?.preventDefault?.();
    if (!value.trim()) { setNote({ kind: "error", text: "Enter the password." }); return; }
    setBusy("save");
    setNote(null);
    try {
      await sendPassword(store, account, "PUT", { password: value });
      close();
      setNote(null);
      onChanged?.();
    } catch (err) {
      setValue("");
      setNote({ kind: "error", text: err.message });
    } finally {
      setBusy("");
    }
  };
  const remove = async () => {
    if (!window.confirm(`Remove the saved password of ${storeName} profile ${account}?`)) return;
    setBusy("remove");
    setNote(null);
    try {
      await sendPassword(store, account, "DELETE");
      setNote({ kind: "ok", text: "Saved password removed." });
      onChanged?.();
    } catch (err) {
      setNote({ kind: "error", text: err.message });
    } finally {
      setBusy("");
    }
  };
  return (
    <span className="password-control" data-testid={`password-${store}-${account}`}>
      <span className="password-label">Store password</span>
      {saved
        ? <span className="badge ok" title="Saved encrypted on this computer; never shown again">✓ Password saved</span>
        : <span className="badge none" title="Optional: the app can fill it into the store's sign-in page later">No password saved</span>}
      {editing ? (
        <form className="password-form" onSubmit={save}>
          <input type="password" autoComplete="new-password" aria-label={`${storeName} profile ${account} password`}
            maxLength={256} value={value} autoFocus placeholder="store password" onChange={(e) => setValue(e.target.value)} />
          <button type="submit" className="btn small primary" disabled={!!busy || disabled}>{busy === "save" ? "Saving…" : "Save"}</button>
          <button type="button" className="btn small" disabled={!!busy} onClick={close}>Cancel</button>
        </form>
      ) : (
        <>
          <button type="button" className="btn small" disabled={!!busy || disabled}
            onClick={() => { setNote(null); setEditing(true); }}>{saved ? "Change password" : "Save password"}</button>
          {saved && (
            <button type="button" className="btn small" disabled={!!busy || disabled} onClick={remove}>
              {busy === "remove" ? "Removing…" : "Remove"}</button>
          )}
        </>
      )}
      {note && <span className={`badge ${note.kind === "ok" ? "ok" : "bad"}`} role="status">{note.text}</span>}
      {!editing && !note && (
        <small className="password-hint">Optional. Kept encrypted on this computer and never shown again; you still type every OTP.</small>
      )}
    </span>
  );
}

// Rediff inbox sign-in. The inbox's own live endpoints answer {screenshot, url, login, signed_in, open}.
export function InboxPanel({ store, account, login, onSignedIn, onClose }) {
  const [state, setState] = useState({ signed_in: false, open: true, login: login || "" });
  const doneRef = useRef(false);
  const closeRef = useRef(onClose);
  closeRef.current = onClose;
  useEscape(onClose);
  const done = !!state.signed_in;
  useEffect(() => {
    if (!done || doneRef.current) return undefined;
    doneRef.current = true;
    onSignedIn?.();
    const t = setTimeout(() => closeRef.current?.(), 3500);
    return () => clearTimeout(t);
  }, [done]); // eslint-disable-line react-hooks/exhaustive-deps
  const onFrame = useCallback((d) => {
    setState((s) => ({ signed_in: !!d.signed_in, open: d.open !== false, login: d.login || s.login }));
  }, []);
  const q = `store=${encodeURIComponent(store)}&account=${encodeURIComponent(account)}`;
  const shown = state.login || login || `inbox of ${store} profile ${account}`;
  return (
    <div className="lw-overlay" role="dialog" aria-modal="true" aria-label={`Sign in inbox ${shown}`} data-testid="inbox-panel">
      <div className="lw-panel">
        <header>
          <h3>Sign in email inbox · {shown}</h3>
          <button type="button" className="btn small" onClick={onClose}>Close</button>
        </header>
        {done ? (
          <div className="lw-done" role="status" data-testid="inbox-done">Inbox signed in ✓
            <small>The app now reads OTPs for {shown} from this inbox by itself. This panel closes in a moment.</small></div>
        ) : (
          <>
            <ol className="lw-steps">
              <li><b>Click the Rediffmail username box</b> in the picture below.</li>
              <li><b>Type the email</b> and press <b>Send</b>. Then click the password box, tick <b>Type secret</b>,
                type the password and press Send.</li>
              <li><b>Wait for "Inbox signed in ✓"</b> here.</li>
            </ol>
            {!state.open && <div className="setup-msg warn" role="status">The inbox window is not open. Close this and press Sign in inbox again.</div>}
            <LiveWindow
              frameUrl={`${UNIFIED_API_BASE}/setup/mailbox/live?${q}`}
              onFrame={onFrame}
              clickUrl={`${UNIFIED_API_BASE}/setup/mailbox/live/click`}
              typeUrl={`${UNIFIED_API_BASE}/setup/mailbox/live/type`}
              extraBody={{ store, account: Number(account) }}
              waitingText="Opening the inbox in a Chrome window on this computer… it appears here in a few seconds."
              notFoundText="Signing in inboxes from here needs a newer version of Scalefox. The inbox window is open on this computer."
            />
            <PrivacyNote inbox />
          </>
        )}
      </div>
    </div>
  );
}
