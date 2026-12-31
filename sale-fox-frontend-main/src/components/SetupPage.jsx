import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { UNIFIED_API_BASE } from "../services/scrapersConfig";
import "./SetupPage.css";
import { AddressBookStep } from "./AddressBook";
import PeopleStep, { KeepAliveBanner } from "./PeopleStep";
import DataTransferStep from "./DataTransferStep";
import { InboxPanel, StatusBadge, StorePasswordControl, StoreSigninPanel, profileStatus, useMailboxes } from "./SetupSignin";
import { cardNetwork, cardNumberProblem, cvvProblem, emailProblem, expiryProblem, gstinProblem, isValidGstin, loginProblem } from "../utils/setupValidation";
import { CHECK_CEILING_MS, STILL_CHECKING_TEXT, waitForSigninCheck } from "../utils/signinCheck";

export { isValidGstin };

// Phase 0: set up every store account from the dashboard (9 Dec 2026). Backend: account_setup.py, /api/setup/*.
// 19 Dec 2026: the 5 brand stores get profiles + sign-in too (their checkout: Test checkout until accounts exist)
const CHECKOUT_STORES = ["amazon", "flipkart", "jiomart", "croma", "reliance"];
const BRAND_STORES = ["apple", "samsung", "vivo", "oppo", "xiaomi"];
const STORES = [...CHECKOUT_STORES, ...BRAND_STORES].filter(Boolean);
const MAX_PROFILES = 40; // 12 Dec 2026: was 10 (matches MAX_ACCOUNTS in accounts.py)
const PROFILE_NUMBERS = Array.from({ length: MAX_PROFILES }, (_, i) => i + 1);
const BANKS = ["HDFC Bank", "ICICI Bank", "State Bank of India", "Axis Bank", "Kotak Mahindra Bank", "Punjab National Bank",
  "Bank of Baroda", "Yes Bank", "IDFC FIRST Bank", "IndusInd Bank"];
const STEPS = [
  { id: "accounts", label: "Store accounts" },
  { id: "people", label: "People" },  // 18 Dec 2026: one person across stores + ready grid
  { id: "addresses", label: "Delivery addresses" },
  { id: "cards", label: "Cards" },
  { id: "payments", label: "Payment defaults" },
  { id: "email", label: "Email alerts", advanced: true },  // 27 Dec 2026: owner-style SMTP alerts, behind the toggle
  { id: "transfer", label: "Import / move data" },  // 28 Dec 2026: spreadsheet import + data file (admin only)
  { id: "review", label: "Review" },
];

const NICKNAME_MAX = 80; // account_setup.LABEL_MAX (18 Dec 2026)
const isEmail = (v) => !v || /^[^@\s]+@[^@\s]+\.[^@\s]+$/.test(v);
// 18 Dec 2026: contact email per profile (POST /setup/profile). An older server sends no contact_email key at all.
const contactEmailSupported = (overview) => {
  const all = STORES.flatMap((k) => overview?.stores?.[k]?.profiles || []);
  return !all.length || all.some((p) => Object.prototype.hasOwnProperty.call(p, "contact_email"));
};
const isLogin = (v) => !v || /^[^@\s]+@[^@\s]+\.[^@\s]+$/.test(v) || /^(\+?91)?[6-9]\d{9}$/.test(String(v).replace(/[\s-]/g, ""));
// 27 Dec 2026: the reason a profile row is red, in words (shown under the table and as the box's tooltip)
const rowProblems = (r, store, emailOk) => [
  !String(r.label || "").trim() ? "enter a nickname" : "",
  r.login && !isLogin(r.login) ? loginProblem(r.login, store) : "",
  r.gstin && !isValidGstin(r.gstin) ? gstinProblem(r.gstin) : "",
  emailOk && r.contact_email && !isEmail(r.contact_email) ? `contact email: ${emailProblem(r.contact_email)}` : "",
].filter(Boolean);

export async function api(path, options = {}) {
  const res = await fetch(`${UNIFIED_API_BASE}${path}`, {
    headers: { "Content-Type": "application/json" },
    signal: AbortSignal.timeout(options.timeout || 60000),
    ...options,
  });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(data.error || data.message || `Server returned ${res.status}`);
  return data;
}

// 19 Dec 2026 (owner): one status rule for every profile (SetupSignin.profileStatus): green "Signed in" with when it
// was last checked, red "Needs sign-in" (never signed in / last check signed out / signed out by the keep-alive).
function SigninBadge({ status, signin }) {
  const a = signin?.address;
  return (
    <>
      <StatusBadge status={status} />
      {status.tone === "ok" && a && (a.count && a.default !== false
        ? <span className="badge ok" title={a.first || ""}>{a.count} address{a.count > 1 ? "es" : ""}</span>
        : <span className="badge bad" title={a.first || ""}>{a.count ? "No default address" : "No address"}</span>)}
    </>
  );
}

function storeSummary(key, store, warnings) {
  const profiles = store?.profiles || [];
  const signed = profiles.filter((p) => !profileStatus(key, p, warnings).needs).length;
  return { total: profiles.length, signed, cls: profiles.length && signed === profiles.length ? "ok" : profiles.length ? "part" : "" };
}

const toRow = (p) => ({
  account: p.account, label: p.name || p.label || "", login: p.email || "", gstin: p.gst_number || "",
  business_name: p.gst_business_name || "", amazon_business: !!p.amazon_business, contact_email: p.contact_email || "",
});
const EMPTY_DRAFT = { label: "", login: "", contact_email: "" };

function AccountsStep({ overview, reload, active, setActive, warnings = [], keepHours }) {
  const store = overview.stores[active];
  const advanced = !!overview.ui?.advanced;  // 27 Dec 2026: owner / multi-user extras only with the toggle
  const remote = advanced ? overview.remote_view_url || "" : "";
  const [rows, setRows] = useState([]);
  const [msg, setMsg] = useState(null);
  const [busy, setBusy] = useState("");
  // 19 Dec 2026: the live sign-in panel ({kind: "store" | "inbox", ...}), the needs-sign-in filter and the add form
  const [panel, setPanel] = useState(null);
  const [needsOnly, setNeedsOnly] = useState(false);
  const [draft, setDraft] = useState(EMPTY_DRAFT);
  const [added, setAdded] = useState(null); // {store, account, note}
  const { mailboxes, source: mailboxSource, reloadMailboxes } = useMailboxes(overview);

  // rows follow the saved profiles (store switch or after a save); a message is cleared only on a store switch
  // 19 Dec 2026: keyed on the saved values too, so after a save the table shows what the server kept (trimmed etc.)
  const savedKey = JSON.stringify((store?.profiles || []).map(toRow));
  useEffect(() => {
    setRows((store?.profiles || []).map(toRow));
  }, [active, savedKey]); // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => {
    setMsg(null);
    setDraft(EMPTY_DRAFT);
  }, [active]);

  const nameOf = (key) => overview.stores[key]?.name || key;
  const profileOf = (key, n) => (overview.stores[key]?.profiles || []).find((p) => Number(p.account) === Number(n)) || null;
  const personOf = (n) => profileOf(active, n)?.person?.name || "";
  const signinFor = (n) => profileOf(active, n)?.signin || {};
  const mailboxFor = (n) => profileOf(active, n)?.mailbox || {};
  const update = (i, key, value) => setRows((r) => r.map((row, j) => (j === i ? { ...row, [key]: value } : row)));
  const used = new Set(rows.map((r) => Number(r.account)));
  const emailOk = contactEmailSupported(overview);
  const invalid = rows.some((r) => !isLogin(r.login) || (r.gstin && !isValidGstin(r.gstin)) || !isEmail(r.contact_email)
    || !String(r.label || "").trim());
  const savedEmail = (n) => profileOf(active, n)?.contact_email || "";
  // the table differs from what is saved (edited, removed): the add form then asks to save first, so adding a
  // profile never saves (or drops) half-finished edits by surprise
  const dirty = JSON.stringify(rows) !== savedKey;

  const save = async () => {
    setBusy("save");
    setMsg(null);
    try {
      const res = await api(`/setup/profiles/${active}`, { method: "PUT", body: JSON.stringify({ profiles: rows.map(({ contact_email: _contact, ...r }) => r) }) });
      // 18 Dec 2026: contact emails go one profile at a time to POST /setup/profile (only the changed ones)
      const problems = [];
      if (emailOk) {
        for (const r of rows.filter((x) => (x.contact_email || "") !== savedEmail(x.account))) {
          try {
            await api("/setup/profile", { method: "POST", body: JSON.stringify({ store: active, account: Number(r.account), email: r.contact_email || "" }) });
          } catch (err) {
            problems.push(`Profile ${r.account} email: ${err.message}`);
          }
        }
      }
      const notes = [...(res.warnings || []), ...problems];
      setMsg({ kind: notes.length ? "warn" : "ok", text: notes.length ? `Saved. ${notes.join(" ")}` : `Saved ${res.saved} profile(s) for ${store.name}.` });
      reload();
    } catch (err) {
      setMsg({ kind: "error", text: err.message });
    } finally {
      setBusy("");
    }
  };

  // 19 Dec 2026: Add account = the same save (PUT /setup/profiles/<store>) with one new row at the next free number,
  // then the contact email (POST /setup/profile); afterwards "Sign in now" opens the live panel for it.
  const nextFree = PROFILE_NUMBERS.find((n) => !used.has(n));
  const draftOk = !!String(draft.label).trim() && !!draft.login && isLogin(draft.login) && isEmail(draft.contact_email);
  const addAccount = async () => {
    if (!nextFree || !draftOk || dirty) return;
    const account = nextFree;
    setBusy("add");
    setMsg(null);
    setAdded(null);
    try {
      const newRow = { account, label: draft.label.trim().slice(0, NICKNAME_MAX), login: draft.login, gstin: "", business_name: "", amazon_business: false };
      await api(`/setup/profiles/${active}`, { method: "PUT", body: JSON.stringify({ profiles: [...rows.map(({ contact_email: _c, ...r }) => r), newRow] }) });
      let note = "";
      if (emailOk && draft.contact_email) {
        try {
          await api("/setup/profile", { method: "POST", body: JSON.stringify({ store: active, account, email: draft.contact_email }) });
        } catch (err) {
          note = ` The contact email was not saved: ${err.message}`;
        }
      }
      setDraft(EMPTY_DRAFT);
      setAdded({ store: active, account, note });
      await reload();
    } catch (err) {
      setMsg({ kind: "error", text: err.message });
    } finally {
      setBusy("");
    }
  };

  // Open the profile's store window on this computer, then show it live here too (StoreSigninPanel). The frame the store's
  // live view had before is remembered, so an old picture is not shown as this window.
  const signin = async (key, account, page = "") => {
    setBusy(`signin-${key}-${account}`);
    setMsg(null);
    const before = profileOf(key, account)?.signin || {};
    let stale = "";
    try {
      const r = await fetch(`${UNIFIED_API_BASE}/automation/${key}/status`, { signal: AbortSignal.timeout(15000) });
      if (r.ok) stale = (await r.json()).screenshot || "";
    } catch {
      /* no earlier picture: nothing to skip */
    }
    try {
      await api("/setup/signin", { method: "POST", body: JSON.stringify({ store: key, account, page }) });
      await reload();
      setPanel({ kind: "store", store: key, account: Number(account), mode: page === "cards" ? "look" : "signin",
        baseline: before.checked_at || "", stale });
    } catch (err) {
      setMsg({ kind: "error", text: `${nameOf(key)} profile ${account}: ${err.message}` });
    } finally {
      setBusy("");
    }
  };
  const openInbox = async (key, account, login) => {
    setBusy(`inbox-${key}-${account}`);
    setMsg(null);
    try {
      await api("/setup/mailbox", { method: "POST", body: JSON.stringify({ store: key, account }) });
      setPanel({ kind: "inbox", store: key, account: Number(account), login: login || "" });
    } catch (err) {
      setMsg({ kind: "error", text: `Inbox ${login || `of ${nameOf(key)} profile ${account}`}: ${err.message}` });
    } finally {
      setBusy("");
    }
  };
  // 28 Dec 2026 (live test G): no fixed 90 s timeout; a slow first check shows "Still checking…" and the result is also
  // read from the profile's sign-in record (utils/signinCheck.js), up to a 4 min ceiling.
  const check = async (account) => {
    const key = active;
    const name = store.name;
    setBusy(`check-${account}`);
    setMsg(null);
    try {
      const res = await waitForSigninCheck({
        baseline: profileOf(key, account)?.signin?.checked_at || "",
        request: () => api("/setup/signin/check", { method: "POST", body: JSON.stringify({ store: key, account }), timeout: CHECK_CEILING_MS }),
        readSignin: async () => {
          const ov = await api("/setup/overview", { timeout: 15000 });
          return (ov?.stores?.[key]?.profiles || []).find((p) => Number(p.account) === Number(account))?.signin || {};
        },
        onSlow: () => setMsg({ kind: "info", text: `${name} profile ${account}: ${STILL_CHECKING_TEXT}.` }),
      });
      setMsg({ kind: res.signed_in ? "ok" : "warn", text: res.signed_in ? `${name} profile ${account} is signed in.` : `${name} profile ${account} is not signed in: press Sign in.` });
      reload();
    } catch (err) {
      setMsg({ kind: "error", text: `${name} profile ${account}: ${err.message}` });
    } finally {
      setBusy("");
    }
  };
  const saved = (store?.profiles || []).map((p) => p.account);

  // summary across all stores
  const everyProfile = STORES.flatMap((k) => (overview.stores[k]?.profiles || []).map((p) => ({ store: k, p, status: profileStatus(k, p, warnings) })));
  const needing = everyProfile.filter((x) => x.status.needs);
  const inboxesNeeding = (mailboxes || []).filter((m) => !m.ready);
  const shownInboxes = (mailboxes || []).filter((m) => !needsOnly || !m.ready);
  const panelProfile = panel?.kind === "store" ? profileOf(panel.store, panel.account) : null;

  return (
    <>
      <div className="setup-card">
        <h3>Store accounts</h3>
        <p>Add each account you will order from (up to {MAX_PROFILES} per store), then sign it in once from this page.</p>
        <div className="how-signin" data-testid="how-signin">
          <strong>How signing in works.</strong> Press <b>Sign in</b> next to a profile: the store's own sign-in page opens in a
          Chrome window on this computer and is also shown here, live. Type your number or email, then the OTP or password, in
          that window (or click the login box in the picture here and type in the box under it; use <b>Type secret</b> for an
          OTP or password). The profile turns green by itself. Scalefox never saves or logs what you type.
        </div>
        <div className="signin-summary" data-testid="signin-summary">
          <div>
            {needing.length
              ? <span className="badge bad">{needing.length} of {everyProfile.length} profile{everyProfile.length === 1 ? "" : "s"} need sign-in</span>
              : everyProfile.length ? <span className="badge ok">✓ All {everyProfile.length} profiles signed in</span>
                : <span className="badge none">No profiles yet</span>}{" "}
            {mailboxes && mailboxes.length > 0 && (inboxesNeeding.length
              ? <span className="badge bad">{inboxesNeeding.length} of {mailboxes.length} OTP email inbox{mailboxes.length === 1 ? "" : "es"} need sign-in</span>
              : <span className="badge ok">✓ All {mailboxes.length} OTP email inbox{mailboxes.length === 1 ? "" : "es"} set up</span>)}
          </div>
          <button type="button" className={`btn small ${needsOnly ? "" : "primary"}`} data-testid="needs-only"
            onClick={() => setNeedsOnly((v) => !v)} disabled={!needsOnly && !needing.length && !inboxesNeeding.length}>
            {needsOnly ? "Show all stores" : "Show only the ones that need sign-in"}
          </button>
        </div>
        {remote && (
          <p style={{ marginTop: 10 }}><a className="btn small" href={remote} target="_blank" rel="noopener noreferrer">Open the server's screen ↗</a>{" "}
            <small>Advanced: the whole screen of the computer that runs Scalefox (only when Scalefox runs on a server).</small></p>
        )}
        {msg && <div className={`setup-msg ${msg.kind}`} role="status">{msg.text}</div>}
      </div>

      {needsOnly ? (
        <div className="setup-card" data-testid="needs-list">
          <h3>Profiles that need sign-in</h3>
          {!needing.length && <p className="setup-msg ok">Every store profile is signed in.</p>}
          {STORES.filter((k) => needing.some((x) => x.store === k)).map((k) => (
            <div className="needs-group" key={k}>
              <h4>{nameOf(k)} · {needing.filter((x) => x.store === k).length} need sign-in</h4>
              {needing.filter((x) => x.store === k).map(({ p, status }) => (
                <div className="needs-row" key={`${k}-${p.account}`}>
                  <span><strong>Profile {p.account}</strong>{(p.name || p.label) ? ` · ${p.name || p.label}` : ""}
                    {p.email ? <small> · {p.email}</small> : null}</span>
                  <span className="profile-actions">
                    <StatusBadge status={status} />
                    <button type="button" className="btn small primary" disabled={!!busy} onClick={() => signin(k, Number(p.account))}>
                      {busy === `signin-${k}-${p.account}` ? "Opening…" : "Sign in"}
                    </button>
                  </span>
                </div>
              ))}
            </div>
          ))}
        </div>
      ) : (
        <div className="setup-card">
          <div className="store-tabs" role="tablist">
            {STORES.filter((key) => overview.stores[key]).map((key) => {
              const s = storeSummary(key, overview.stores[key], warnings);
              return (
                <button key={key} type="button" role="tab" aria-selected={active === key}
                  className={`store-tab ${active === key ? "active" : ""}`} onClick={() => setActive(key)}>
                  <strong><span className={`dot ${s.cls}`} />{overview.stores[key].name}</strong>
                  <small>{s.total ? `${s.signed}/${s.total} signed in` : "not set up"}</small>
                </button>
              );
            })}
          </div>

          <div className="guide">
            <div><b>Sign-in</b>{store.guide.login}</div>
            <div><b>GST invoice</b>{store.guide.gst}</div>
            <div><b>Cards</b>{store.guide.cards}</div>
            <div><b>Cash on delivery</b>{store.guide.cod}</div>
            {store.guide.tips?.length ? <div><b>Tips</b>{store.guide.tips.join(" ")}</div> : null}
          </div>

          <div className="profile-row head">
            <span>Profile</span><span>Nickname</span><span>Login ({store.guide.login_id})</span><span>Contact email</span><span>GSTIN (optional)</span><span>Business name</span><span />
          </div>
          {rows.map((r, i) => {
            const isSaved = saved.includes(Number(r.account));
            const n = Number(r.account);
            const prof = profileOf(active, n);
            return (
              <div className="profile-row" key={`${active}-${i}`}>
                <select aria-label="Profile number" value={r.account} onChange={(e) => update(i, "account", Number(e.target.value))}>
                  {PROFILE_NUMBERS.map((x) => <option key={x} value={x} disabled={x !== r.account && used.has(x)}>{x}</option>)}
                </select>
                <input aria-label="Nickname" maxLength={NICKNAME_MAX} value={r.label} className={String(r.label || "").trim() ? "" : "bad"}
                  placeholder="e.g. Profile 1 - My shop" title={`Shown in the order window and on Orders (up to ${NICKNAME_MAX} characters)`}
                  onChange={(e) => update(i, "label", e.target.value.slice(0, NICKNAME_MAX))} />
                <input aria-label="Login ID" className={isLogin(r.login) ? "" : "bad"} value={r.login}
                  placeholder={store.guide.login_id === "mobile" ? "10-digit mobile" : "email or mobile"} onChange={(e) => update(i, "login", e.target.value.trim())} />
                <input aria-label="Contact email" type="email" disabled={!emailOk} className={isEmail(r.contact_email) ? "" : "bad"}
                  value={r.contact_email || ""} placeholder={emailOk ? (active === "reliance" ? "needed by Reliance" : "optional") : "coming in next build"}
                  title={emailOk ? "Used where the store's address form asks for an email (Reliance)" : "Contact emails can be edited here in the next build"}
                  onChange={(e) => update(i, "contact_email", e.target.value.trim())} />
                <input aria-label="GSTIN" className={!r.gstin || isValidGstin(r.gstin) ? "" : "bad"} value={r.gstin}
                  placeholder="15 characters" onChange={(e) => update(i, "gstin", e.target.value.toUpperCase().replace(/\s+/g, ""))} />
                <input aria-label="Business name" value={r.business_name} placeholder="as registered for the GSTIN"
                  onChange={(e) => update(i, "business_name", e.target.value)} />
                <div className="profile-actions">
                  {isSaved && prof ? (
                    <>
                      <SigninBadge status={profileStatus(active, prof, warnings)} signin={signinFor(n)} />
                      <button type="button" className="btn small primary" disabled={!!busy} onClick={() => signin(active, n)}>
                        {busy === `signin-${active}-${n}` ? "Opening…" : "Sign in"}
                      </button>
                      <button type="button" className="btn small" disabled={!!busy} onClick={() => check(n)}>
                        {busy === `check-${n}` ? "Checking…" : "Check"}
                      </button>
                      {mailboxFor(n).needed && (
                        <>
                          <span className={`badge ${mailboxFor(n).ready ? "ok" : "bad"}`}
                            title="The app reads Flipkart OTPs from this inbox once it is signed in">
                            {mailboxFor(n).ready ? "✓ Inbox set up" : "Inbox needs sign-in"}</span>
                          <button type="button" className="btn small" disabled={!!busy} onClick={() => openInbox(active, n, r.login)}>
                            {busy === `inbox-${active}-${n}` ? "Opening…" : mailboxFor(n).ready ? "Open inbox" : "Sign in inbox"}</button>
                        </>
                      )}
                    </>
                  ) : <span className="badge none">Save first</span>}
                  <button type="button" className="btn link" title="Remove this profile (press Save to confirm)" onClick={() => setRows((x) => x.filter((_, j) => j !== i))}>Remove</button>
                </div>
                {isSaved && prof && (
                  <div className="profile-extra">
                    <StorePasswordControl store={active} storeName={store.name} account={n}
                      saved={!!prof.password_saved} disabled={!!busy} onChanged={reload} />
                  </div>
                )}
                {(active === "amazon" || personOf(r.account)) && (
                  <div className="profile-extra">
                    {active === "amazon" && (
                      <label><input type="checkbox" checked={r.amazon_business} onChange={(e) => update(i, "amazon_business", e.target.checked)} /> Amazon Business account (GST invoices)</label>
                    )}
                    {personOf(r.account) && <span className="badge ok" title="Linked on the People tab">Person: {personOf(r.account)}</span>}
                  </div>
                )}
              </div>
            );
          })}
          {!rows.length && <p className="setup-msg warn">No {store.name} accounts yet. Add the first one below.</p>}
          {rows.some((r) => rowProblems(r, active, emailOk).length) && (
            <div className="setup-msg error" role="alert" data-testid="row-problems">
              Fix the red boxes before saving:
              <ul style={{ margin: "4px 0 0 18px", padding: 0 }}>
                {rows.map((r) => ({ r, list: rowProblems(r, active, emailOk) })).filter((x) => x.list.length).map(({ r, list }) => (
                  <li key={`${active}-p-${r.account}`}>Profile {r.account}: {list.join("; ")}</li>
                ))}
              </ul>
            </div>
          )}
          {rows.length > 0 && (
            <div className="setup-bar">
              <div style={{ display: "flex", gap: 8, flexWrap: "wrap" }}>
                {store.guide.cards_url && saved.length ? (
                  <button type="button" className="btn" disabled={!!busy} onClick={() => signin(active, saved[0], "cards")}>
                    Open {store.name} saved cards (profile {saved[0]})
                  </button>
                ) : null}
              </div>
              <button type="button" className="btn primary" onClick={save} disabled={busy === "save" || invalid || !dirty}>
                {busy === "save" ? "Saving…" : dirty ? `Save changes to ${store.name} accounts` : "All changes saved"}
              </button>
            </div>
          )}

          <div className="add-account" data-testid="add-account">
            <h4>Add a {store.name} account</h4>
            {nextFree
              ? <p>It is saved as <strong>Profile {nextFree}</strong>. Then press <b>Sign in now</b> to sign it in from this page.
                  No {store.name} account yet? Sign in creates it: use the store's "Create account" / "Sign up" link in the sign-in window.</p>
              : <p>All {MAX_PROFILES} {store.name} profiles are used.</p>}
            <div className="setup-grid">
              <div className="setup-field"><label htmlFor="add-label">Nickname</label>
                <input id="add-label" maxLength={NICKNAME_MAX} value={draft.label} placeholder="e.g. Profile 1 - My shop"
                  onChange={(e) => setDraft({ ...draft, label: e.target.value.slice(0, NICKNAME_MAX) })} /></div>
              <div className="setup-field"><label htmlFor="add-login">Login ({store.guide.login_id === "mobile" ? "10-digit mobile" : "mobile or email"})</label>
                <input id="add-login" className={isLogin(draft.login) ? "" : "bad"} value={draft.login}
                  placeholder={store.guide.login_id === "mobile" ? "10-digit mobile" : "email or mobile"}
                  onChange={(e) => setDraft({ ...draft, login: e.target.value.trim() })} />
                {draft.login && !isLogin(draft.login) && <small className="bad-text" data-testid="add-login-problem">{loginProblem(draft.login, active)}</small>}</div>
              {emailOk && (
                <div className="setup-field"><label htmlFor="add-email">Contact email {active === "reliance" ? "(needed by Reliance)" : "(optional)"}</label>
                  <input id="add-email" type="email" className={isEmail(draft.contact_email) ? "" : "bad"} value={draft.contact_email}
                    onChange={(e) => setDraft({ ...draft, contact_email: e.target.value.trim() })} />
                  {!isEmail(draft.contact_email) && <small className="bad-text">{emailProblem(draft.contact_email)}</small>}</div>
              )}
            </div>
            {dirty && <small className="bad-text">You changed the list above: press "Save changes" first, then add the new account.</small>}
            <div className="setup-bar">
              <span />
              <button type="button" className="btn primary" data-testid="add-account-save" onClick={addAccount}
                disabled={!nextFree || !draftOk || dirty || !!busy}>
                {busy === "add" ? "Saving…" : nextFree ? `Save as Profile ${nextFree}` : "No free profile"}
              </button>
            </div>
            {added && added.store === active && (
              <div className="setup-msg ok" role="status" data-testid="added-account">
                {store.name} profile {added.account} is saved.{added.note}{" "}
                <button type="button" className="btn small primary" disabled={!!busy}
                  onClick={() => { const n = added.account; setAdded(null); signin(active, n); }}>Sign in now</button>
              </div>
            )}
          </div>
        </div>
      )}

      {(advanced || (mailboxes && mailboxes.length > 0)) && (
      <div className="setup-card" data-testid="inbox-list">
        <h3>Email inboxes for sign-in codes</h3>
        <p>If a profile signs in with a Rediffmail address, Scalefox can read the store's sign-in codes (OTPs) from that
          inbox by itself. Sign each inbox in once; it stays signed in on this computer.</p>
        {mailboxes === null && <p>Loading…</p>}
        {mailboxes && !shownInboxes.length && (
          <p className={`setup-msg ${mailboxes.length ? "ok" : "warn"}`}>
            {mailboxes.length ? "Every inbox is signed in." : "No profile signs in with a Rediffmail address."}</p>
        )}
        {shownInboxes.map((m) => (
          <div className={`needs-row ${m.ready ? "ok" : ""}`} key={m.login}>
            <span><strong>{m.login}</strong>
              {m.used.length ? <small> · used by {m.used.map((u) => `${nameOf(u.store)} profile ${u.account}`).join(", ")}</small> : null}</span>
            <span className="profile-actions">
              <span className={`badge ${m.ready ? "ok" : "bad"}`}>{m.ready ? "✓ Inbox set up" : "Needs sign-in"}</span>
              <button type="button" className={`btn small ${m.ready ? "" : "primary"}`} disabled={!!busy || !m.store}
                onClick={() => openInbox(m.store, m.account, m.login)}>
                {busy === `inbox-${m.store}-${m.account}` ? "Opening…" : m.ready ? "Open inbox" : "Sign in inbox"}
              </button>
            </span>
          </div>
        ))}
        {mailboxSource === "profiles" && mailboxes?.length > 0 && <small style={{ color: "#64748b" }}>Listed from the saved store profiles.</small>}
      </div>
      )}

      {panel?.kind === "store" && (
        <StoreSigninPanel key={`${panel.store}-${panel.account}-${panel.stale.length}`} store={panel.store} storeName={nameOf(panel.store)}
          account={panel.account} label={panelProfile?.name || panelProfile?.label || ""} mode={panel.mode}
          signin={panelProfile?.signin || {}} baselineCheckedAt={panel.baseline} staleFrame={panel.stale} keepHours={keepHours}
          hasLogin={!!panelProfile?.email}
          reload={reload} onClose={() => setPanel(null)}
          onRetry={() => { const { store: k, account: n } = panel; setPanel(null); signin(k, n); }} />
      )}
      {panel?.kind === "inbox" && (
        <InboxPanel store={panel.store} account={panel.account} login={panel.login}
          onSignedIn={() => { reloadMailboxes(); reload(); }} onClose={() => { setPanel(null); reloadMailboxes(); reload(); }} />
      )}
    </>
  );
}

// 16 Dec 2026 (owner): save a card ONCE (name on card, number, expiry). At Buy the person picks it; the bot uses the
// store's own saved card with the same last 4 digits, else types this card into the store's form.
// The dashboard never receives the card number back (only the last 4).
// 27 Dec 2026 (owner, Phase B): the CVV is saved with the card on this laptop and filled in at payment; only the bank OTP
// is typed by the person. The dashboard never gets the CVV back either (only cvv_saved: "CVV saved ✓").
const CVV_SAVED_HINT = "Saved on this laptop only; filled automatically at payment.";
// 16 Dec 2026: card image (brand colour + masked number), shown in Cards and the order window.
export const CARD_COLORS = { Visa: "linear-gradient(135deg,#1a1f71,#2e3fb8)", Mastercard: "linear-gradient(135deg,#1b1b1b,#eb001b 70%,#f79e1b)",
  Amex: "linear-gradient(135deg,#016fd0,#5aa9e6)", RuPay: "linear-gradient(135deg,#0b6e4f,#f47b20)", Diners: "linear-gradient(135deg,#304cb2,#7a8ad8)" };
export function CardImage({ card, small }) {
  const brand = card.network || card.brand || "Card";
  return (
    <div data-testid="card-image" style={{ background: CARD_COLORS[brand] || "linear-gradient(135deg,#334155,#64748b)", color: "#fff",
      borderRadius: 12, padding: small ? "10px 12px" : "14px 16px", width: small ? 220 : 280, minHeight: small ? 120 : 160,
      display: "flex", flexDirection: "column", justifyContent: "space-between", boxShadow: "0 4px 14px rgba(0,0,0,.25)", fontFamily: "monospace" }}>
      <div style={{ display: "flex", justifyContent: "space-between", fontFamily: "sans-serif" }}>
        <span style={{ width: 34, height: 24, borderRadius: 4, background: "linear-gradient(135deg,#d4af37,#f5e08a)" }} />
        <strong style={{ fontStyle: "italic", letterSpacing: 1 }}>{brand.toUpperCase()}</strong>
      </div>
      <div style={{ fontSize: small ? 15 : 18, letterSpacing: 2 }}>•••• •••• •••• {card.last4}</div>
      <div style={{ display: "flex", justifyContent: "space-between", fontSize: 11, fontFamily: "sans-serif", opacity: .9 }}>
        <span>{(card.name || card.label || "").slice(0, 22)}</span><span>{card.expiry ? `exp ${card.expiry}` : ""}</span>
      </div>
    </div>
  );
}

export function NewCardForm({ onAdd, onCancel }) {
  const [c, setC] = useState({ label: "", name: "", number: "", expiry: "", cvv: "", main_card: "", fund: "", kind: "" });
  const [touched, setTouched] = useState(false);
  const digits = c.number.replace(/\D/g, "");
  const network = cardNetwork(digits);
  const problems = {
    name: c.name.trim().length < 2 ? "Enter the name as printed on the card." : "",
    number: cardNumberProblem(digits),
    expiry: expiryProblem(c.expiry),
    cvv: cvvProblem(c.cvv, network),
  };
  const ok = !problems.name && !problems.number && !problems.expiry && !problems.cvv;
  const fmt = (v) => v.replace(/\D/g, "").slice(0, 19).replace(/(\d{4})(?=\d)/g, "$1 ");
  const fmtExp = (v) => { const d = v.replace(/\D/g, "").slice(0, 4); return d.length > 2 ? `${d.slice(0, 2)}/${d.slice(2)}` : d; };
  return (
    <div className="card-item" data-testid="new-card-form">
      <div className="setup-grid">
        <div className="setup-field"><label htmlFor="nc-name">Name on card</label>
          <input id="nc-name" autoComplete="off" className={touched && problems.name ? "bad" : ""} value={c.name}
            onChange={(e) => setC({ ...c, name: e.target.value.toUpperCase() })} placeholder="e.g. TESTRAJ SINGH" />
          {touched && problems.name && <small className="bad-text">{problems.name}</small>}</div>
        <div className="setup-field"><label htmlFor="nc-number">Card number</label>
          <input id="nc-number" autoComplete="off" inputMode="numeric" className={touched && problems.number ? "bad" : ""}
            value={c.number} onChange={(e) => setC({ ...c, number: fmt(e.target.value) })} placeholder="16 digits" />
          {touched && problems.number && <small className="bad-text">{problems.number}</small>}</div>
        <div className="setup-field"><label htmlFor="nc-expiry">Expiry</label>
          <input id="nc-expiry" autoComplete="off" inputMode="numeric" className={touched && problems.expiry ? "bad" : ""}
            value={c.expiry} onChange={(e) => setC({ ...c, expiry: fmtExp(e.target.value) })} placeholder="MM/YY" maxLength={5} />
          {touched && problems.expiry && <small className="bad-text">{problems.expiry}</small>}</div>
        <div className="setup-field"><label htmlFor="nc-cvv">CVV</label>
          <input id="nc-cvv" type="password" autoComplete="off" inputMode="numeric" className={touched && problems.cvv ? "bad" : ""}
            value={c.cvv} onChange={(e) => setC({ ...c, cvv: e.target.value.replace(/\D/g, "").slice(0, 4) })}
            placeholder={network === "Amex" ? "4 digits (front of card)" : "3 digits (back of card)"} maxLength={4} />
          {touched && problems.cvv ? <small className="bad-text">{problems.cvv}</small>
            : <small data-testid="cvv-hint">{CVV_SAVED_HINT}</small>}</div>
        {/* 31 Dec 2026 (PRD: Debit Card / Credit Card): Samsung and vivo pay credit and debit cards in separate panels */}
        <div className="setup-field"><label htmlFor="nc-kind">Card type</label>
          <select id="nc-kind" data-testid="card-kind" value={c.kind} onChange={(e) => setC({ ...c, kind: e.target.value })}>
            <option value="">Not said</option>
            <option value="credit">Credit card</option>
            <option value="debit">Debit card</option>
          </select>
          <small>Samsung and vivo take credit and debit cards in separate sections</small></div>
        <div className="setup-field"><label htmlFor="nc-label">Short name (optional)</label>
          <input id="nc-label" value={c.label} onChange={(e) => setC({ ...c, label: e.target.value })} placeholder="e.g. Company IndusInd" /></div>
        <SheetLabelFields prefix="nc" value={c} onChange={(v) => setC({ ...c, ...v })} />
      </div>
      <div className="setup-bar">
        {onCancel ? <button type="button" className="btn" onClick={onCancel}>Cancel</button> : <span />}
        <button type="button" className="btn primary" onClick={() => { setTouched(true); if (ok) onAdd({ ...c, number: digits }); }}>Save card</button>
      </div>
    </div>
  );
}

// 29 Dec 2026 (owner): two optional labels per card for the client-format order sheet (Orders -> Download in client
// format): MAIN CARDS (usually the main card's 4 digits) and Fund (e.g. ACME FUND). Not secret; saved with the card.
function SheetLabelFields({ prefix, value, onChange }) {
  return (
    <>
      <div className="setup-field"><label htmlFor={`${prefix}-main-card`}>Main card (optional)</label>
        <input id={`${prefix}-main-card`} data-testid="card-main-card" autoComplete="off" maxLength={40} value={value.main_card || ""}
          onChange={(e) => onChange({ main_card: e.target.value })} placeholder="e.g. 1111" />
        <small>MAIN CARDS column of the client-format order sheet</small></div>
      <div className="setup-field"><label htmlFor={`${prefix}-fund`}>Fund (optional)</label>
        <input id={`${prefix}-fund`} data-testid="card-fund" autoComplete="off" maxLength={40} value={value.fund || ""}
          onChange={(e) => onChange({ fund: e.target.value })} placeholder="e.g. ACME FUND" />
        <small>Fund column of the client-format order sheet</small></div>
    </>
  );
}

function SheetLabelsEditor({ card, busy, onSave, onCancel }) {
  const [v, setV] = useState({ main_card: card.main_card || "", fund: card.fund || "" });
  return (
    <div data-testid="sheet-labels-editor" style={{ marginTop: 6 }}>
      <div className="setup-grid"><SheetLabelFields prefix={`sl-${card.last4}`} value={v} onChange={(x) => setV({ ...v, ...x })} /></div>
      <div style={{ display: "flex", gap: 8 }}>
        <button type="button" className="btn primary" disabled={busy} onClick={() => onSave({ main_card: v.main_card.trim(), fund: v.fund.trim() })}>Save labels</button>
        <button type="button" className="btn" onClick={onCancel}>Cancel</button>
      </div>
    </div>
  );
}

// Add / change the CVV of a card already saved (the dashboard never has the old value, so it is typed again).
function CvvEditor({ card, busy, onSave, onCancel }) {
  const [cvv, setCvv] = useState("");
  const [touched, setTouched] = useState(false);
  const problem = cvvProblem(cvv, card.network || "");
  return (
    <div className="setup-field" data-testid="cvv-editor" style={{ marginTop: 6 }}>
      <label htmlFor={`cvv-${card.last4}`}>CVV for the card ending {card.last4}</label>
      <div style={{ display: "flex", gap: 8, alignItems: "center" }}>
        <input id={`cvv-${card.last4}`} type="password" autoComplete="off" inputMode="numeric" maxLength={4} style={{ width: 110 }}
          className={touched && problem ? "bad" : ""} value={cvv} onChange={(e) => setCvv(e.target.value.replace(/\D/g, "").slice(0, 4))}
          placeholder={card.network === "Amex" ? "4 digits" : "3 digits"} />
        <button type="button" className="btn primary" disabled={busy} onClick={() => { setTouched(true); if (!problem) onSave(cvv); }}>Save CVV</button>
        <button type="button" className="btn" onClick={onCancel}>Cancel</button>
      </div>
      {touched && problem ? <small className="bad-text">{problem}</small> : <small>{CVV_SAVED_HINT}</small>}
    </div>
  );
}

export function CardsStep({ overview, reload }) {
  const [cards, setCards] = useState(() => overview.cards.map((c) => ({ ...c })));
  const [adding, setAdding] = useState(!overview.cards.length);
  const [editCvv, setEditCvv] = useState(null);
  const [editLabels, setEditLabels] = useState(null);
  const [msg, setMsg] = useState(null);
  const [busy, setBusy] = useState(false);
  const put = async (list, okText) => {
    setBusy(true);
    setMsg(null);
    try {
      // a card sent without "cvv" keeps the CVV already saved for it (server side); the CVV is never sent back to us
      // 29 Dec 2026: main_card / fund are always sent (an empty one clears it)
      const body = list.map(({ label, last4, name, bank, network, emi, number, expiry, cvv, main_card, fund, kind }) => {
        const labels = { main_card: main_card || "", fund: fund || "", kind: kind || "" };
        const row = number ? { label, name, number, expiry, bank, emi, ...labels } : { label, last4, name, bank, network, emi, ...labels };
        return cvv ? { ...row, cvv } : row;
      });
      const res = await api("/setup/cards", { method: "PUT", body: JSON.stringify({ cards: body }) });
      setCards(res.cards || []);
      setMsg({ kind: "ok", text: `${okText || `Saved ${res.saved} card(s).`}${res.notice ? ` ${res.notice}` : ""}` });
      reload();
      return true;
    } catch (err) {
      setMsg({ kind: "error", text: err.message });
      return false;
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="setup-card" data-testid="cards-step">
      <h3>Cards</h3>
      <p>Save a card once with its <strong>CVV</strong>. When you buy, choose it in the order window: Scalefox uses the
        store's saved card with the same last 4 digits, or fills the number, expiry, name and CVV into the store's card form
        by itself. You only type the bank's OTP. The card number, expiry and CVV are saved on this laptop only, never sent
        anywhere else; only the last 4 digits are shown here.</p>
      <ul className="address-list">
        {cards.map((c, i) => (
          <li key={`${c.last4}-${i}`} data-testid="saved-card" style={{ alignItems: "center", gap: 14 }}>
            <CardImage card={c} small />
            <div style={{ flex: 1 }}><strong>{c.label || `Card ${c.last4}`}</strong> <span className="tag">{c.network || "Card"}</span>
              {c.kind && <span className="tag" data-testid="card-kind-tag">{c.kind === "debit" ? "Debit" : "Credit"}</span>}<br />
              <small>•••• {c.last4}{c.name ? ` · ${c.name}` : ""}{c.expiry ? ` · exp ${c.expiry}` : ""}
                {c.test_only ? " · test runs only" : c.full_details ? " · filled in by the app" : " · only last 4 digits: works only where the store already has this card saved"}</small><br />
              {/* 28 Dec 2026 (H9 F6): a published test number is never offered in the order window: say so here */}
              {c.test_only && <><small data-testid="card-test-only" role="note" style={{ color: "#b45309", fontWeight: 600 }}>{c.test_notice}</small><br /></>}
              {(c.main_card || c.fund) && <><small data-testid="card-sheet-labels">Order sheet: main card {c.main_card || "-"} · fund {c.fund || "-"}</small><br /></>}
              {c.needs_reentry && <><small data-testid="card-reenter" role="note" style={{ color: "#b91c1c", fontWeight: 600 }}>
                Saved on another computer or Windows user: it cannot be read here. Remove it and add the card again (number, expiry, CVV).</small><br /></>}
              {c.cvv_saved ? <small data-testid="cvv-saved" style={{ color: "#15803d", fontWeight: 600 }}>CVV saved ✓</small>
                : <small data-testid="cvv-missing" style={{ color: "#b45309", fontWeight: 600 }}>No CVV saved{c.full_details ? ": the store's page will wait for you to type it" : ""}</small>}
              {editCvv === i && (
                <CvvEditor card={c} busy={busy} onCancel={() => setEditCvv(null)}
                  onSave={async (cvv) => { if (await put(cards.map((x, j) => (j === i ? { ...x, cvv } : x)), "CVV saved.")) setEditCvv(null); }} />
              )}
              {editLabels === i && (
                <SheetLabelsEditor card={c} busy={busy} onCancel={() => setEditLabels(null)}
                  onSave={async (labels) => { if (await put(cards.map((x, j) => (j === i ? { ...x, ...labels } : x)), "Labels saved.")) setEditLabels(null); }} />
              )}</div>
            <div className="row-actions">
              <select aria-label={`Card type of the card ending ${c.last4}`} data-testid="card-kind-change" disabled={busy}
                value={c.kind || ""} onChange={(e) => put(cards.map((x, j) => (j === i ? { ...x, kind: e.target.value } : x)), "Card type saved.")}>
                <option value="">Type: not said</option>
                <option value="credit">Credit card</option>
                <option value="debit">Debit card</option>
              </select>
              {editCvv !== i && (
                <button type="button" className="btn" disabled={busy} data-testid="cvv-edit"
                  onClick={() => setEditCvv(i)}>{c.cvv_saved ? "Change CVV" : "Add CVV"}</button>
              )}
              {editLabels !== i && (
                <button type="button" className="btn" disabled={busy} data-testid="sheet-labels-edit"
                  title="MAIN CARDS and Fund columns of the client-format order sheet"
                  onClick={() => { setEditCvv(null); setEditLabels(i); }}>{c.main_card || c.fund ? "Edit sheet labels" : "Add sheet labels"}</button>
              )}
              <button type="button" className="btn" disabled={busy}
                onClick={() => { setEditCvv(null); setEditLabels(null); put(cards.filter((_, j) => j !== i), "Card removed."); }}>Remove</button>
            </div>
          </li>
        ))}
      </ul>
      {adding ? (
        <NewCardForm onAdd={async (card) => { if (await put([...cards, card], "Card saved.")) setAdding(false); }}
          onCancel={cards.length ? () => setAdding(false) : undefined} />
      ) : (
        <button type="button" className="btn primary" onClick={() => setAdding(true)}>+ Add card</button>
      )}
      {msg && <div className={`setup-msg ${msg.kind}`} role="status">{msg.text}</div>}
    </div>
  );
}

function PaymentsStep({ overview, reload }) {
  const [bank, setBank] = useState(overview.defaults?.netbanking_bank || "");
  const [upi, setUpi] = useState(overview.defaults?.upi_id || "");
  const [msg, setMsg] = useState(null);
  const upiOk = !upi || /^[\w.-]{2,64}@[A-Za-z]\w{1,32}$/.test(upi);
  const save = async () => {
    setMsg(null);
    try {
      await api("/setup/defaults", { method: "PUT", body: JSON.stringify({ netbanking_bank: bank, upi_id: upi }) });
      setMsg({ kind: "ok", text: "Saved. New orders start with these choices (still changeable per order)." });
      reload();
    } catch (err) {
      setMsg({ kind: "error", text: err.message });
    }
  };
  return (
    <div className="setup-card">
      <h3>Payment defaults</h3>
      <p>Prefilled in every order window. UPI without an ID shows the store's QR code to scan; net banking opens your bank's
        own page, where you log in yourself.</p>
      <div className="setup-grid">
        <div className="setup-field"><label>Net-banking bank</label>
          <select value={bank} onChange={(e) => setBank(e.target.value)}>
            <option value="">Choose…</option>{[...new Set([...BANKS, bank].filter(Boolean))].map((b) => <option key={b}>{b}</option>)}
          </select></div>
        <div className="setup-field"><label>UPI ID (optional)</label>
          <input className={upiOk ? "" : "bad"} value={upi} onChange={(e) => setUpi(e.target.value.trim())} placeholder="name@bank — or leave empty for QR" />
          <small>Leave empty to pay by scanning the QR.</small></div>
      </div>
      {msg && <div className={`setup-msg ${msg.kind}`} role="status">{msg.text}</div>}
      <div className="setup-bar"><span /><button type="button" className="btn primary" disabled={!upiOk} onClick={save}>Save payment defaults</button></div>
    </div>
  );
}

function EmailStep({ overview, reload }) {
  const e0 = overview.email || {};
  const [form, setForm] = useState({ notify_to: e0.notify_to || "", smtp_host: e0.smtp_host || "smtp.gmail.com",
    smtp_port: e0.smtp_port || "587", smtp_user: e0.smtp_user || "", smtp_app_password: "" });
  const [msg, setMsg] = useState(null);
  const [busy, setBusy] = useState("");
  const set = (k) => (e) => setForm((f) => ({ ...f, [k]: e.target.value }));
  const save = async () => {
    setBusy("save");
    setMsg(null);
    try {
      await api("/setup/email", { method: "PUT", body: JSON.stringify(form) });
      setForm((f) => ({ ...f, smtp_app_password: "" }));
      setMsg({ kind: "ok", text: "Saved. Send a test email to check it." });
      reload();
    } catch (err) {
      setMsg({ kind: "error", text: err.message });
    } finally {
      setBusy("");
    }
  };
  const test = async () => {
    setBusy("test");
    try {
      const res = await api("/notifications/test", { method: "POST" });
      setMsg({ kind: res.sent ? "ok" : "error", text: res.message });
    } catch (err) {
      setMsg({ kind: "error", text: err.message });
    } finally {
      setBusy("");
    }
  };
  return (
    <div className="setup-card">
      <h3>Email alerts (optional)</h3>
      <p>Get an email when an order is placed, fails, ships, is delivered or cancelled, and on price drops. You need an
        email account that can send mail (SMTP). For Gmail use an <strong>app password</strong> (Google Account → Security →
        App passwords), not your normal password. The app already shows all of this on the dashboard without email.</p>
      <div className="setup-grid">
        <div className="setup-field"><label>Send alerts to</label><input value={form.notify_to} onChange={set("notify_to")} placeholder="ops@company.com" /></div>
        <div className="setup-field"><label>SMTP server</label><input value={form.smtp_host} onChange={set("smtp_host")} /></div>
        <div className="setup-field"><label>Port</label><input value={form.smtp_port} onChange={set("smtp_port")} inputMode="numeric" /></div>
        <div className="setup-field"><label>Sending account</label><input value={form.smtp_user} onChange={set("smtp_user")} placeholder="sender@gmail.com" /></div>
        <div className="setup-field"><label>App password</label>
          <input type="password" autoComplete="new-password" value={form.smtp_app_password} onChange={set("smtp_app_password")}
            placeholder={e0.has_password ? "saved — type to replace" : "16 letters"} /></div>
      </div>
      {msg && <div className={`setup-msg ${msg.kind}`} role="status">{msg.text}</div>}
      <div className="setup-bar">
        <button type="button" className="btn" onClick={test} disabled={!!busy || !overview.email?.configured}>{busy === "test" ? "Sending…" : "Send test email"}</button>
        <button type="button" className="btn primary" onClick={save} disabled={!!busy}>{busy === "save" ? "Saving…" : "Save email settings"}</button>
      </div>
    </div>
  );
}

function ReviewStep({ overview, goTo, onDone }) {
  const p = overview.progress || {};
  const advanced = !!overview.ui?.advanced;
  const items = [
    { ok: (p.accounts || 0) >= CHECKOUT_STORES.length, text: `Accounts on ${p.accounts || 0} of ${STORES.length} stores (${CHECKOUT_STORES.length} needed for ordering)`, step: "accounts" },
    { ok: p.profiles > 0 && p.signed_in === p.profiles, text: `${p.signed_in || 0} of ${p.profiles || 0} accounts signed in`, step: "accounts" },
    { ok: p.cards > 0, text: p.cards ? `${p.cards} card(s) added` : "No cards yet (optional: UPI and COD work without)", step: "cards" },
    { ok: !!p.defaults, text: p.defaults ? `Net banking: ${overview.defaults.netbanking_bank}` : "No default net-banking bank (optional)", step: "payments" },
    ...(advanced ? [{ ok: !!p.email, text: p.email ? "Email alerts on" : "Email alerts off (optional)", step: "email" }] : []),
  ];
  return (
    <div className="setup-card">
      <h3>Review</h3>
      <p>Green means ready. You can change everything later on this page.</p>
      <ul className="review-list">
        {items.filter((it) => overview.role !== "client" || it.step === "accounts").map((it) => (
          <li key={it.text}>
            <span className={`tick ${it.ok ? "ok" : ""}`}>{it.ok ? "✓" : "•"}</span>
            <span style={{ flex: 1 }}>{it.text}</span>
            {!it.ok && <button type="button" className="btn small" onClick={() => goTo(it.step)}>Fix</button>}
          </li>
        ))}
      </ul>
      <div className="setup-bar"><span /><button type="button" className="btn primary" onClick={onDone}>Start ordering</button></div>
    </div>
  );
}

export default function SetupPage({ onDone, onRestartWizard }) {
  const [overview, setOverview] = useState(null);
  const [error, setError] = useState("");
  const [step, setStep] = useState("accounts");
  const [activeStore, setActiveStore] = useState("amazon");
  const timer = useRef(null);

  // 19 Dec 2026: keep-alive warnings (profiles found signed out) mark those profiles red on the Store accounts tab
  const [keepAlive, setKeepAlive] = useState(null);
  const load = useCallback(async () => {
    const ka = api("/setup/keep-signed-in", { timeout: 20000 }).catch(() => null); // older server: no such route
    try {
      setOverview(await api("/setup/overview"));
      setError("");
    } catch (err) {
      setError(err.message);
    }
    setKeepAlive(await ka);
  }, []);
  const warnings = Array.isArray(keepAlive?.warnings) ? keepAlive.warnings : [];
  // hours between automatic sign-in re-checks: undefined = unknown (copy says 12, the default), 0 = switched off
  const keepHours = keepAlive ? (keepAlive.hours > 0 ? keepAlive.hours : keepAlive.scheduler_running ? 12 : 0) : undefined;
  useEffect(() => {
    load();
  }, [load]);
  // While a sign-in window is open, refresh so the badge turns green by itself.
  const watching = useMemo(() => overview && STORES.some((s) => (overview.stores[s]?.profiles || []).some((p) => p.signin?.watching)), [overview]);
  useEffect(() => {
    if (!watching) return undefined;
    timer.current = setInterval(load, 4000);
    return () => clearInterval(timer.current);
  }, [watching, load]);

  const advanced = !!overview?.ui?.advanced;
  const isAdmin = overview?.role !== "client";
  const visibleSteps = STEPS.filter((s) => (isAdmin || ["accounts", "people", "addresses", "cards", "review"].includes(s.id))
    && (!s.advanced || advanced));
  const p = overview?.progress || {};
  const done = {
    accounts: p.profiles > 0 && p.signed_in === p.profiles,
    cards: p.cards > 0,
    payments: !!p.defaults,
    ...(advanced ? { email: !!p.email } : {}),
  };
  const pct = Math.round((Object.values(done).filter(Boolean).length / Object.keys(done).length) * 100);
  useEffect(() => {  // the advanced toggle was switched off while on a hidden step
    if (overview && !visibleSteps.some((s) => s.id === step)) setStep("accounts");
  }, [overview, advanced]); // eslint-disable-line react-hooks/exhaustive-deps
  const [prefMsg, setPrefMsg] = useState("");
  const setAdvanced = async (value) => {
    setPrefMsg("");
    try {
      await api("/setup/first-run", { method: "PUT", body: JSON.stringify({ advanced: value }) });
      // the sidebar (useAdvanced) re-reads the setting on this event: its admin items show / hide without a reload
      window.dispatchEvent(new CustomEvent("scalefox:advanced-changed", { detail: { advanced: value } }));
      await load();
    } catch (err) {
      setPrefMsg(err.message);
    }
  };
  const restartWizard = async () => {
    setPrefMsg("");
    try {
      await api("/setup/first-run", { method: "PUT", body: JSON.stringify({ restart: true }) });
      onRestartWizard?.();
    } catch (err) {
      setPrefMsg(err.message);
    }
  };

  return (
    <main className="main-content setup-page" data-testid="setup-page">
      <div className="setup-hero">
        <div>
          <h2>Set up your store accounts</h2>
          <p>Before ordering: add the store accounts you order from, sign in to each one once, add your delivery addresses
            and choose how you pay. You type store passwords and OTPs yourself, in the store's own page; Scalefox never saves
            them. Everything you enter here is kept on this computer only.</p>
        </div>
        <div className="setup-progress" aria-label={`Setup ${pct}% complete`}>
          <div className="setup-progress-bar"><span style={{ width: `${pct}%` }} /></div>
          <small>{pct}% complete{p.profiles ? ` · ${p.signed_in}/${p.profiles} accounts signed in` : ""}</small>
        </div>
      </div>
      <nav className="setup-steps">
        {visibleSteps.map((s, i) => (
          <button key={s.id} type="button" className={`setup-step ${step === s.id ? "active" : ""} ${done[s.id] ? "done" : ""}`} onClick={() => setStep(s.id)}>
            <span className="num">{done[s.id] ? "✓" : i + 1}</span>{s.label}
          </button>
        ))}
      </nav>
      {overview && isAdmin && (
        <div className="setup-prefs" data-testid="setup-prefs">
          {onRestartWizard && (
            <button type="button" className="btn small" onClick={restartWizard} data-testid="restart-wizard">Run the guided setup again</button>
          )}
          <label title="Email alerts, OTP email inboxes and server options. Not needed when you use Scalefox on your own computer.">
            <input type="checkbox" checked={advanced} onChange={(e) => setAdvanced(e.target.checked)} data-testid="advanced-toggle" />
            {" "}Show advanced options
          </label>
          {prefMsg && <small className="bad-text">{prefMsg}</small>}
        </div>
      )}
      {error && <div className="setup-msg error" role="alert">{error}</div>}
      {!overview && !error && <p>Loading…</p>}
      {overview && <KeepAliveBanner isAdmin={overview.role !== "client"} />}
      {overview && step === "accounts" && <AccountsStep overview={overview} reload={load} active={activeStore} setActive={setActiveStore} warnings={warnings} keepHours={keepHours} />}
      {overview && step === "people" && <PeopleStep overview={overview} reload={load} />}
      {overview && step === "addresses" && <AddressBookStep />}
      {overview && step === "cards" && <CardsStep overview={overview} reload={load} />}
      {overview && step === "payments" && <PaymentsStep overview={overview} reload={load} />}
      {overview && step === "email" && <EmailStep overview={overview} reload={load} />}
      {overview && step === "transfer" && <DataTransferStep reload={load} />}
      {overview && step === "review" && <ReviewStep overview={overview} goTo={setStep} onDone={onDone} />}
      {overview?.role === "client" && step === "review" && (
        <p className="setup-msg warn">Payment defaults and email alerts are managed by the admin.</p>
      )}
      {overview && step !== "review" && (
        <div className="setup-bar">
          <button type="button" className="btn" disabled={step === visibleSteps[0].id}
            onClick={() => setStep(visibleSteps[visibleSteps.findIndex((s) => s.id === step) - 1].id)}>← Back</button>
          <button type="button" className="btn primary" onClick={() => setStep(visibleSteps[visibleSteps.findIndex((s) => s.id === step) + 1].id)}>Next →</button>
        </div>
      )}
    </main>
  );
}
