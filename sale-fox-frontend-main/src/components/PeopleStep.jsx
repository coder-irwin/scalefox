import { useCallback, useEffect, useState } from "react";
import { UNIFIED_API_BASE } from "../services/scrapersConfig";
import { keepAliveBanner, readySummaryText } from "../utils/orderUx";

// 18 Dec 2026 (owner, Phase 0): one person across the 5 stores. Backend: /api/setup/people, /api/setup/ready,
// /api/setup/keep-signed-in (account_setup.py, keep_signed_in.py). Every field is read defensively.
const STORES = ["amazon", "flipkart", "jiomart", "croma", "reliance", "apple", "samsung", "vivo", "oppo", "xiaomi"];
const STORE_TITLES = { amazon: "Amazon", flipkart: "Flipkart", jiomart: "JioMart", croma: "Croma", reliance: "Reliance",
  apple: "Apple", samsung: "Samsung", vivo: "vivo", oppo: "OPPO", xiaomi: "Mi" };

async function api(path, options = {}) {
  const res = await fetch(`${UNIFIED_API_BASE}${path}`, {
    headers: { "Content-Type": "application/json" },
    signal: AbortSignal.timeout(options.timeout || 30000),
    ...options,
  });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) {
    const err = new Error(data.error || data.reason || data.message || `Server returned ${res.status}`);
    err.status = res.status;
    err.data = data;
    throw err;
  }
  return data;
}

// Keep-alive banner + "Check all sign-ins now" (admin). Shown at the top of Account Setup on every tab.
export function KeepAliveBanner({ isAdmin }) {
  const [ka, setKa] = useState(null);
  const [msg, setMsg] = useState("");
  const [busy, setBusy] = useState(false);
  const load = useCallback(async () => {
    try {
      setKa(await api("/setup/keep-signed-in"));
    } catch {
      setKa(null); // route absent on an older server: no banner
    }
  }, []);
  useEffect(() => {
    load();
  }, [load]);
  const running = Boolean(ka?.manual?.running || ka?.checking?.store);  // checking is {} when idle (18 Dec)
  useEffect(() => {
    if (!running) return undefined;
    const t = setInterval(load, 5000);
    return () => clearInterval(t);
  }, [running, load]);
  const banner = keepAliveBanner(ka);
  if (!banner) return null;
  const runNow = async () => {
    setBusy(true);
    setMsg("");
    try {
      await api("/setup/keep-signed-in/run", { method: "POST", body: "{}" });
      setMsg("Started: each signed-in profile is opened hidden, read and closed, one at a time.");
    } catch (err) {
      setMsg(err.status === 409 ? (err.data?.reason || "A store is busy; try again when every store is idle.") : err.message);
    } finally {
      setBusy(false);
      load();
    }
  };
  return (
    <div className={`setup-msg keepalive ${banner.tone === "bad" ? "error" : banner.tone === "ok" ? "ok" : "warn"}`}
      role="status" data-testid="keepalive-banner">
      <span>{banner.text}</span>
      {isAdmin && (
        <button type="button" className="btn small" onClick={runNow} disabled={busy || running} data-testid="check-all-signins">
          {running ? "Checking…" : busy ? "Starting…" : "Check all sign-ins now"}
        </button>
      )}
      {msg && <small style={{ display: "block", marginTop: 4 }}>{msg}</small>}
    </div>
  );
}

function ReadyCell({ cell }) {
  if (!cell) return <span className="ready-cell none">—</span>;
  const st = cell.signin?.status || "never_checked";
  const cls = cell.ready ? "ok" : st === "signed_out" || cell.skip?.skipped ? "bad" : "wait";
  const tip = [cell.label, ...(cell.problems || [])].filter(Boolean).join(" · ");
  return (
    <span className={`ready-cell ${cls}`} title={tip}>
      <strong>#{cell.account}</strong> {cell.ready ? "✓" : "✕"} <small>{cell.signin?.text || st.replace(/_/g, " ")}</small>
      {!cell.ready && (cell.problems || []).filter((p) => p !== cell.signin?.text).slice(0, 2).map((p) => <small key={p} className="ready-problem">{p}</small>)}
    </span>
  );
}

export default function PeopleStep({ overview, reload }) {
  const [people, setPeople] = useState(null); // {people, suggestions}
  const [ready, setReady] = useState(null);
  const [error, setError] = useState("");
  const [msg, setMsg] = useState(null);
  const [busy, setBusy] = useState("");
  const [edit, setEdit] = useState(null); // {id?, name, phone, email, links}

  const load = useCallback(async () => {
    try {
      const [p, r] = await Promise.all([api("/setup/people"), api("/setup/ready")]);
      setPeople(p);
      setReady(r);
      setError("");
    } catch (err) {
      setError(err.status === 404 ? "People and the ready grid come with the next build of the server." : err.message);
    }
  }, []);
  useEffect(() => {
    load();
  }, [load]);

  const act = async (key, body, okText) => {
    setBusy(key);
    setMsg(null);
    try {
      const res = await api("/setup/people", { method: "POST", body: JSON.stringify(body) });
      const errs = res.errors || [];
      setMsg({ kind: errs.length ? "warn" : "ok", text: errs.length ? `${okText} ${errs.join(" ")}` : okText });
      setEdit(null);
      await load();
      reload?.();
    } catch (err) {
      setMsg({ kind: "error", text: err.message });
    } finally {
      setBusy("");
    }
  };

  const profilesOf = (s) => (overview?.stores?.[s]?.profiles || []).map((p) => ({ account: Number(p.account), label: p.name || p.label || "" }));
  const suggestions = people?.suggestions || [];
  const list = people?.people || [];

  return (
    <div className="setup-card" data-testid="people-step">
      <h3>People</h3>
      <p>One person can have a profile on each store (often the same mobile number). Link them once here: the
        person's name is then shown in the order window and on the Orders page instead of a profile number.</p>
      {error && <div className="setup-msg warn" role="status">{error}</div>}

      {ready && (
        <>
          <h4 style={{ margin: "14px 0 6px" }}>Ready check</h4>
          <p className="ready-summary" data-testid="ready-summary">{readySummaryText(ready.summary)}
            {ready.generated_at ? <small> · from the saved records, {String(ready.generated_at).slice(11, 16)}</small> : null}</p>
          <div className="ready-grid-wrap">
            <table className="ready-grid" data-testid="ready-grid">
              <thead>
                <tr><th>Person</th>{STORES.map((s) => <th key={s}>{STORE_TITLES[s]}</th>)}<th>Ready</th></tr>
              </thead>
              <tbody>
                {(ready.people || []).map((row) => (
                  <tr key={row.person?.id}>
                    <td><strong>{row.person?.name || "—"}</strong>{row.person?.phone_last4 ? <small> ☎ ••{row.person.phone_last4}</small> : null}</td>
                    {STORES.map((s) => <td key={s}><ReadyCell cell={row.stores?.[s]} /></td>)}
                    <td>{row.ready ?? 0}/{row.total ?? 0}</td>
                  </tr>
                ))}
                {(ready.unlinked || []).length > 0 && (
                  <tr>
                    <td><strong>Not linked to a person</strong></td>
                    {STORES.map((s) => (
                      <td key={s}>
                        {(ready.unlinked || []).filter((c) => c.store === s).map((c) => <div key={c.account}><ReadyCell cell={c} /></div>)}
                      </td>
                    ))}
                    <td>{(ready.unlinked || []).filter((c) => c.ready).length}/{(ready.unlinked || []).length}</td>
                  </tr>
                )}
              </tbody>
            </table>
          </div>
        </>
      )}

      {suggestions.length > 0 && (
        <div className="people-suggestions" data-testid="people-suggestions">
          <h4 style={{ margin: "14px 0 6px" }}>Suggested: same login on several stores</h4>
          <ul className="address-list">
            {suggestions.map((g) => (
              <li key={g.key}>
                <div>
                  <strong>{g.name || (g.phone_last4 ? `Phone ••${g.phone_last4}` : "Person")}</strong>
                  {g.phone_last4 ? <small> ☎ ••{g.phone_last4}</small> : null}<br />
                  <small>{(g.profiles || []).map((p) => `${p.store_name || STORE_TITLES[p.store] || p.store} #${p.account}${p.label ? ` (${p.label})` : ""}`).join(" · ")}</small>
                  {(g.duplicates || []).length > 0 && (
                    <><br /><small>Also on: {g.duplicates.map((d) => `${STORE_TITLES[d.store] || d.store} #${d.account}`).join(", ")} (not linked)</small></>
                  )}
                </div>
                <div className="row-actions">
                  <button type="button" className="btn small primary" disabled={!!busy}
                    onClick={() => act(`s-${g.key}`, { action: "accept_suggestions", keys: [g.key] }, "Linked as one person.")}>
                    {busy === `s-${g.key}` ? "Linking…" : "Link as one person"}
                  </button>
                </div>
              </li>
            ))}
          </ul>
          <button type="button" className="btn" disabled={!!busy}
            onClick={() => act("s-all", { action: "accept_suggestions", keys: "all" }, `Linked ${suggestions.length} suggestion(s).`)}>
            {busy === "s-all" ? "Linking…" : `Accept all ${suggestions.length} suggestions`}
          </button>
        </div>
      )}

      <h4 style={{ margin: "14px 0 6px" }}>People ({list.length})</h4>
      <ul className="address-list" data-testid="people-list">
        {list.map((p) => (
          <li key={p.id}>
            <div>
              <strong>{p.name}</strong>{p.phone_last4 ? <small> ☎ ••{p.phone_last4}</small> : null}{p.email ? <small> · {p.email}</small> : null}<br />
              <small>{(p.profiles || []).map((x) => `${x.store_name || STORE_TITLES[x.store] || x.store} #${x.account}${x.missing ? " (not set up)" : ""}`).join(" · ") || "No store profile linked"}</small>
            </div>
            <div className="row-actions">
              <button type="button" className="btn small" disabled={!!busy}
                onClick={() => setEdit({ id: p.id, name: p.name || "", email: p.email || "", links: { ...(p.links || {}) } })}>Edit</button>
              <button type="button" className="btn small" disabled={!!busy}
                onClick={() => act(`d-${p.id}`, { action: "delete", id: p.id }, `Removed ${p.name} (the store profiles stay).`)}>Remove</button>
            </div>
          </li>
        ))}
      </ul>
      {!list.length && !suggestions.length && people && <p className="setup-msg warn">No people yet. Add the first one.</p>}

      {edit ? (
        <div className="address-form" data-testid="person-form">
          <div className="setup-grid">
            <div className="setup-field"><label htmlFor="person-name">Name or nickname</label>
              <input id="person-name" maxLength={40} value={edit.name} placeholder="e.g. Your name or business"
                onChange={(e) => setEdit({ ...edit, name: e.target.value })} /></div>
            {!edit.id && (
              <div className="setup-field"><label htmlFor="person-phone">Mobile (optional)</label>
                <input id="person-phone" inputMode="numeric" maxLength={10} value={edit.phone || ""}
                  onChange={(e) => setEdit({ ...edit, phone: e.target.value.replace(/\D/g, "").slice(0, 10) })} /></div>
            )}
            <div className="setup-field"><label htmlFor="person-email">Email (optional, used as contact email)</label>
              <input id="person-email" type="email" value={edit.email} onChange={(e) => setEdit({ ...edit, email: e.target.value.trim() })} /></div>
            {STORES.map((s) => (
              <div className="setup-field" key={s}><label htmlFor={`person-${s}`}>{STORE_TITLES[s]} profile</label>
                <select id={`person-${s}`} value={edit.links?.[s] || ""}
                  onChange={(e) => setEdit({ ...edit, links: { ...edit.links, [s]: e.target.value ? Number(e.target.value) : "" } })}>
                  <option value="">Not on {STORE_TITLES[s]}</option>
                  {profilesOf(s).map((p) => <option key={p.account} value={p.account}>#{p.account}{p.label ? ` · ${p.label}` : ""}</option>)}
                </select></div>
            ))}
          </div>
          <div className="setup-bar">
            <button type="button" className="btn" onClick={() => setEdit(null)}>Cancel</button>
            <button type="button" className="btn primary" disabled={!!busy || !edit.name.trim()}
              onClick={() => {
                const body = { action: "save", name: edit.name.trim(), email: edit.email, links: edit.links };
                if (edit.id) body.id = edit.id;
                else if (edit.phone) body.phone = edit.phone;
                act("save", body, `Saved ${edit.name.trim()}.`);
              }}>
              {busy === "save" ? "Saving…" : "Save person"}
            </button>
          </div>
        </div>
      ) : (
        <button type="button" className="btn primary" onClick={() => setEdit({ name: "", phone: "", email: "", links: {} })}>+ Add person</button>
      )}
      {msg && <div className={`setup-msg ${msg.kind}`} role="status">{msg.text}</div>}
    </div>
  );
}
