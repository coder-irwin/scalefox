import { useCallback, useEffect, useMemo, useState } from "react";
import { UNIFIED_API_BASE } from "../services/scrapersConfig";
import "./SetupPage.css";
import "./FirstRunWizard.css";
import { AddressBookStep } from "./AddressBook";
import { CardsStep, api } from "./SetupPage";
import { StatusBadge, StoreSigninPanel, profileStatus } from "./SetupSignin";
import { gstinProblem, loginProblem } from "../utils/setupValidation";

// 27 Dec 2026 (public app step 11): guided first-run setup. Opens by itself when the data root has no store profile
// yet (GET /api/setup/first-run -> show_wizard). Every step can be skipped and the wizard resumes where it was left:
// progress is saved in <data root>/settings.json "setup_wizard" (PUT /api/setup/first-run). It only uses the routes
// Account Setup already uses (profiles, sign-in window + live view, addresses, cards); nothing new is stored here.

const STEP_LABELS = {
  welcome: "Welcome", stores: "Stores", profiles: "Profiles", signin: "Sign in", addresses: "Addresses",
  cards: "Cards", gst: "GST", done: "Done",
};
const OPTIONAL = new Set(["stores", "profiles", "signin", "addresses", "cards", "gst"]);
const NICKNAME_MAX = 80;

// A saved profile (overview) -> the row PUT /setup/profiles/<store> expects (contact email is saved elsewhere).
const toRow = (p) => ({
  account: Number(p.account), label: p.name || p.label || "", login: p.email || "", gstin: p.gst_number || "",
  business_name: p.gst_business_name || "", amazon_business: !!p.amazon_business,
});

function loginHint(store) {
  return store.mobile_only ? "10-digit mobile number" : "mobile number or email";
}

// ------------------------------------------------------------------------------------------------- steps
function WelcomeStep() {
  return (
    <div className="setup-card frw-welcome" data-testid="frw-step-welcome">
      <h3>Welcome to Scalefox</h3>
      <p>This takes about 10 minutes. You can skip any step and come back to it later.</p>
      <ol className="frw-list">
        <li><b>Pick your stores</b>: the shops you order from (Amazon, Flipkart, JioMart and others).</li>
        <li><b>Add your store accounts</b>: a short name and the mobile number or email you sign in with.</li>
        <li><b>Sign in to each account once</b>: the store's own sign-in page opens and you type your password or OTP
          there. Scalefox shows <b>Signed in</b> when it is done.</li>
        <li><b>Add delivery addresses and cards</b>, and your <b>GST</b> details if you need GST invoices.</li>
      </ol>
      <div className="setup-msg ok frw-privacy">
        Everything stays on this computer. Scalefox never saves your store passwords or OTPs. A card's number, expiry
        and CVV are saved on this laptop only and filled in automatically at payment; you only type the bank's OTP.
      </div>
    </div>
  );
}

function StoresStep({ fr, chosen, setChosen, counts }) {
  const toggle = (key) => setChosen((c) => (c.includes(key) ? c.filter((k) => k !== key) : [...c, key]));
  const groups = [
    { title: "Marketplaces", items: fr.stores.filter((s) => s.checkout) },
    { title: "Brand stores", items: fr.stores.filter((s) => !s.checkout) },
  ];
  return (
    <div className="setup-card" data-testid="frw-step-stores">
      <h3>Which stores do you order from?</h3>
      <p>Tick every store you have (or want) an account on. You can add more stores later.</p>
      {groups.map((g) => (
        <div key={g.title} className="frw-store-group">
          <h4>{g.title}</h4>
          <div className="frw-store-grid">
            {g.items.map((s) => (
              <label key={s.key} className={`frw-store ${chosen.includes(s.key) ? "on" : ""}`} data-testid={`frw-store-${s.key}`}>
                <input type="checkbox" checked={chosen.includes(s.key)} onChange={() => toggle(s.key)} />
                <span><strong>{s.name}</strong><small>Sign-in: {loginHint(s)}
                  {counts?.by_store?.[s.key] ? ` · ${counts.by_store[s.key]} profile(s) saved` : ""}</small></span>
              </label>
            ))}
          </div>
        </div>
      ))}
      {!chosen.length && <p className="setup-msg warn">Tick at least one store, or press "Skip this step".</p>}
    </div>
  );
}

function AddProfileForm({ store, rows, reload }) {
  const used = new Set(rows.map((r) => r.account));
  const next = Array.from({ length: 40 }, (_, i) => i + 1).find((n) => !used.has(n));
  const [label, setLabel] = useState("");
  const [login, setLogin] = useState("");
  const [touched, setTouched] = useState(false);
  const [msg, setMsg] = useState(null);
  const [busy, setBusy] = useState(false);
  const problems = { label: label.trim() ? "" : "Enter a short name for this account.", login: loginProblem(login, store.key) };
  const add = async () => {
    setTouched(true);
    setMsg(null);
    if (problems.label || problems.login || !next) return;
    setBusy(true);
    try {
      const res = await api(`/setup/profiles/${store.key}`, { method: "PUT",
        body: JSON.stringify({ profiles: [...rows, { account: next, label: label.trim().slice(0, NICKNAME_MAX), login: login.trim(),
          gstin: "", business_name: "", amazon_business: false }] }) });
      setLabel("");
      setLogin("");
      setTouched(false);
      setMsg({ kind: res.warnings?.length ? "warn" : "ok", text: res.warnings?.length ? `Saved. ${res.warnings.join(" ")}` : `Saved as ${store.name} profile ${next}.` });
      await reload();
    } catch (err) {
      setMsg({ kind: "error", text: err.message });
    } finally {
      setBusy(false);
    }
  };
  if (!next) return <p className="setup-msg warn">All 40 {store.name} profiles are used.</p>;
  return (
    <div className="frw-add" data-testid={`frw-add-form-${store.key}`}>
      <div className="setup-grid">
        <div className="setup-field"><label htmlFor={`frw-label-${store.key}`}>Short name</label>
          <input id={`frw-label-${store.key}`} maxLength={NICKNAME_MAX} value={label} className={touched && problems.label ? "bad" : ""}
            placeholder={`e.g. ${store.name} - My shop`} onChange={(e) => setLabel(e.target.value)} />
          {touched && problems.label && <small className="bad-text">{problems.label}</small>}</div>
        <div className="setup-field"><label htmlFor={`frw-login-${store.key}`}>Sign-in ({loginHint(store)})</label>
          <input id={`frw-login-${store.key}`} value={login} className={(touched || login.length > 9) && problems.login ? "bad" : ""}
            placeholder={store.mobile_only ? "10-digit mobile" : "mobile or email"} onChange={(e) => setLogin(e.target.value.trim())} />
          {(touched || login.length > 9) && problems.login && <small className="bad-text" data-testid={`frw-login-problem-${store.key}`}>{problems.login}</small>}</div>
      </div>
      <div className="setup-bar">
        <small style={{ color: "#64748b" }}>No {store.name} account yet? Add it here anyway: the sign-in step opens the store's
          page, where you can create one.</small>
        <button type="button" className="btn primary" onClick={add} disabled={busy} data-testid={`frw-add-${store.key}`}>
          {busy ? "Saving…" : `Add ${store.name} profile`}</button>
      </div>
      {msg && <div className={`setup-msg ${msg.kind}`} role="status">{msg.text}</div>}
    </div>
  );
}

function ProfilesStep({ fr, chosen, overview, reload }) {
  const [msg, setMsg] = useState(null);
  const remove = async (store, account) => {
    setMsg(null);
    const rows = (overview.stores[store.key]?.profiles || []).map(toRow).filter((r) => r.account !== account);
    try {
      await api(`/setup/profiles/${store.key}`, { method: "PUT", body: JSON.stringify({ profiles: rows }) });
      await reload();
    } catch (err) {
      setMsg({ kind: "error", text: err.message });
    }
  };
  const stores = fr.stores.filter((s) => chosen.includes(s.key));
  return (
    <div data-testid="frw-step-profiles">
      <div className="setup-card">
        <h3>Add your store accounts</h3>
        <p>For each store, add every account you will order from: a short name you will recognise, and the mobile number or
          email you sign in to that store with. Each account is saved as a numbered profile.</p>
        {msg && <div className={`setup-msg ${msg.kind}`} role="alert">{msg.text}</div>}
        {!stores.length && <p className="setup-msg warn">No store picked. Go back to "Stores" to pick some.</p>}
      </div>
      {stores.map((s) => {
        const saved = overview.stores[s.key]?.profiles || [];
        return (
          <div className="setup-card" key={s.key}>
            <h3>{s.name}</h3>
            {saved.length ? (
              <ul className="address-list" data-testid={`frw-profiles-${s.key}`}>
                {saved.map((p) => (
                  <li key={p.account}>
                    <div><strong>Profile {p.account}</strong> · {p.name || p.label}<br /><small>Sign-in: {p.email || "not set"}</small></div>
                    <div className="row-actions"><button type="button" className="btn" onClick={() => remove(s, Number(p.account))}>Remove</button></div>
                  </li>
                ))}
              </ul>
            ) : <p className="setup-msg warn">No {s.name} account yet.</p>}
            <AddProfileForm store={s} rows={saved.map(toRow)} reload={reload} />
          </div>
        );
      })}
    </div>
  );
}

function SigninStep({ fr, chosen, overview, reload }) {
  const [panel, setPanel] = useState(null);
  const [busy, setBusy] = useState("");
  const [msg, setMsg] = useState(null);
  const names = Object.fromEntries(fr.stores.map((s) => [s.key, s.name]));
  const all = chosen.flatMap((k) => (overview.stores[k]?.profiles || []).map((p) => ({ store: k, p, status: profileStatus(k, p) })));
  const signedCount = all.filter((x) => !x.status.needs).length;
  const signin = async (store, account) => {
    setBusy(`${store}-${account}`);
    setMsg(null);
    const before = (overview.stores[store]?.profiles || []).find((p) => Number(p.account) === account)?.signin || {};
    let stale = "";
    try {  // the live view's earlier picture is remembered so an old frame is never shown as this window
      const r = await fetch(`${UNIFIED_API_BASE}/automation/${store}/status`, { signal: AbortSignal.timeout(15000) });
      if (r.ok) stale = (await r.json()).screenshot || "";
    } catch {
      /* no earlier picture */
    }
    try {
      await api("/setup/signin", { method: "POST", body: JSON.stringify({ store, account }) });
      await reload();
      setPanel({ store, account, baseline: before.checked_at || "", stale });
    } catch (err) {
      setMsg({ kind: "error", text: `${names[store]} profile ${account}: ${err.message}` });
    } finally {
      setBusy("");
    }
  };
  const panelProfile = panel ? (overview.stores[panel.store]?.profiles || []).find((p) => Number(p.account) === panel.account) : null;
  return (
    <div className="setup-card" data-testid="frw-step-signin">
      <h3>Sign in to each account</h3>
      <p>Press <b>Sign in</b> for one account at a time. The store's own sign-in page opens in a Chrome window on this computer
        and is also shown here. Type your password or the OTP the store sends you; Scalefox never saves or logs it. When the
        store shows you signed in, this page says <b>Signed in</b> and the store window closes by itself.</p>
      <p>
        {all.length
          ? <span className={`badge ${signedCount === all.length ? "ok" : "bad"}`} data-testid="frw-signin-count">{signedCount} of {all.length} signed in</span>
          : <span className="badge none">No accounts added yet: go back to "Profiles", or skip this step.</span>}
      </p>
      {msg && <div className={`setup-msg ${msg.kind}`} role="alert">{msg.text}</div>}
      <ul className="address-list">
        {all.map(({ store, p, status }) => (
          <li key={`${store}-${p.account}`} data-testid={`frw-signin-row-${store}-${p.account}`}>
            <div><strong>{names[store]}</strong> · Profile {p.account} · {p.name || p.label}<br /><small>{p.email}</small></div>
            <div className="row-actions">
              <StatusBadge status={status} />
              <button type="button" className={`btn ${status.needs ? "primary" : ""}`} disabled={!!busy || !!panel}
                onClick={() => signin(store, Number(p.account))} data-testid={`frw-signin-${store}-${p.account}`}>
                {busy === `${store}-${p.account}` ? "Opening…" : status.needs ? "Sign in" : "Sign in again"}
              </button>
            </div>
          </li>
        ))}
      </ul>
      {panel && (
        <StoreSigninPanel key={`${panel.store}-${panel.account}`} store={panel.store} storeName={names[panel.store]}
          account={panel.account} label={panelProfile?.name || panelProfile?.label || ""} mode="signin"
          signin={panelProfile?.signin || {}} baselineCheckedAt={panel.baseline} staleFrame={panel.stale}
          hasLogin={!!panelProfile?.email} reload={reload} onClose={() => { setPanel(null); reload(); }}
          onRetry={() => { const { store, account } = panel; setPanel(null); signin(store, account); }} />
      )}
    </div>
  );
}

function GstStep({ fr, chosen, overview, reload }) {
  const profiles = chosen.flatMap((k) => (overview.stores[k]?.profiles || []).map((p) => ({ store: k, p })));
  const existing = profiles.find((x) => x.p.gst_number);
  const [gstin, setGstin] = useState(existing?.p.gst_number || "");
  const [business, setBusiness] = useState(existing?.p.gst_business_name || "");
  const [picked, setPicked] = useState(() => new Set(profiles.filter((x) => x.p.gst_number).map((x) => `${x.store}:${x.p.account}`)));
  const [amazonBusiness, setAmazonBusiness] = useState(() => profiles.some((x) => x.store === "amazon" && x.p.amazon_business));
  const [touched, setTouched] = useState(false);
  const [msg, setMsg] = useState(null);
  const [busy, setBusy] = useState(false);
  const names = Object.fromEntries(fr.stores.map((s) => [s.key, s.name]));
  const problems = { gstin: gstinProblem(gstin), business: business.trim() ? "" : "Enter the business name as registered for this GSTIN." };
  const toggle = (key) => setPicked((s) => { const n = new Set(s); if (n.has(key)) n.delete(key); else n.add(key); return n; });
  const save = async () => {
    setTouched(true);
    setMsg(null);
    if (problems.gstin || problems.business) return;
    if (!picked.size) { setMsg({ kind: "error", text: "Tick the accounts that should get GST invoices." }); return; }
    setBusy(true);
    const warnings = [];
    try {
      for (const store of chosen) {
        const rows = (overview.stores[store]?.profiles || []).map(toRow);
        if (!rows.some((r) => picked.has(`${store}:${r.account}`))) continue;
        const updated = rows.map((r) => (picked.has(`${store}:${r.account}`)
          ? { ...r, gstin: gstin.replace(/\s+/g, "").toUpperCase(), business_name: business.trim(),
            amazon_business: store === "amazon" ? amazonBusiness : r.amazon_business }
          : r));
        const res = await api(`/setup/profiles/${store}`, { method: "PUT", body: JSON.stringify({ profiles: updated }) });
        warnings.push(...(res.warnings || []));
      }
      setMsg({ kind: warnings.length ? "warn" : "ok", text: `GST details saved on ${picked.size} account(s).${warnings.length ? ` ${warnings.join(" ")}` : ""}` });
      await reload();
    } catch (err) {
      setMsg({ kind: "error", text: err.message });
    } finally {
      setBusy(false);
    }
  };
  return (
    <div className="setup-card" data-testid="frw-step-gst">
      <h3>GST invoices (optional)</h3>
      <p>Only if your business needs GST invoices. Skip this step if not. The GSTIN is checked as you type (15 characters,
        with a check character at the end). Amazon gives GST invoices only on an Amazon Business account.</p>
      <div className="setup-grid">
        <div className="setup-field"><label htmlFor="frw-gstin">GSTIN</label>
          <input id="frw-gstin" value={gstin} maxLength={15} className={(touched || gstin.length >= 15) && problems.gstin ? "bad" : ""}
            placeholder="e.g. 07ABCDE1234F1Z5" onChange={(e) => setGstin(e.target.value.toUpperCase().replace(/\s+/g, ""))} />
          {(touched || gstin.length >= 15) && problems.gstin && <small className="bad-text" data-testid="frw-gstin-problem">{problems.gstin}</small>}</div>
        <div className="setup-field"><label htmlFor="frw-business">Business name</label>
          <input id="frw-business" value={business} className={touched && problems.business ? "bad" : ""}
            placeholder="as registered for the GSTIN" onChange={(e) => setBusiness(e.target.value)} />
          {touched && problems.business && <small className="bad-text">{problems.business}</small>}</div>
      </div>
      <h4 style={{ margin: "14px 0 6px" }}>Use it on these accounts</h4>
      {!profiles.length && <p className="setup-msg warn">No accounts added yet.</p>}
      <div className="frw-checks">
        {profiles.map(({ store, p }) => (
          <label key={`${store}:${p.account}`} data-testid={`frw-gst-${store}-${p.account}`}>
            <input type="checkbox" checked={picked.has(`${store}:${p.account}`)} onChange={() => toggle(`${store}:${p.account}`)} />
            {" "}{names[store]} · Profile {p.account} · {p.name || p.label}{p.gst_number ? ` (GST ${p.gst_number})` : ""}
          </label>
        ))}
        {profiles.some((x) => x.store === "amazon") && (
          <label className="frw-amazon-business">
            <input type="checkbox" checked={amazonBusiness} onChange={(e) => setAmazonBusiness(e.target.checked)} />
            {" "}The ticked Amazon accounts are Amazon Business accounts
          </label>
        )}
      </div>
      {msg && <div className={`setup-msg ${msg.kind}`} role="status">{msg.text}</div>}
      <div className="setup-bar"><span />
        <button type="button" className="btn primary" onClick={save} disabled={busy || !profiles.length} data-testid="frw-gst-save">
          {busy ? "Saving…" : "Save GST details"}</button>
      </div>
    </div>
  );
}

function DoneStep({ fr, chosen, overview, skipped, goTo }) {
  const names = Object.fromEntries(fr.stores.map((s) => [s.key, s.name]));
  const profiles = chosen.flatMap((k) => (overview.stores[k]?.profiles || []).map((p) => ({ store: k, p })));
  const signed = profiles.filter((x) => !profileStatus(x.store, x.p).needs).length;
  const gst = profiles.filter((x) => x.p.gst_number).length;
  const c = fr.counts || {};
  const rows = [
    { ok: chosen.length > 0, text: chosen.length ? `Stores: ${chosen.map((k) => names[k]).join(", ")}` : "No store picked", step: "stores" },
    { ok: profiles.length > 0, text: `${profiles.length} store account(s) added`, step: "profiles" },
    { ok: profiles.length > 0 && signed === profiles.length, text: `${signed} of ${profiles.length} signed in`, step: "signin" },
    { ok: (c.addresses || 0) > 0, text: `${c.addresses || 0} delivery address(es)`, step: "addresses" },
    { ok: (c.cards || 0) > 0, text: c.cards ? `${c.cards} card(s) saved (filled in automatically at payment)` : "No card (optional: UPI and cash on delivery work without one)", step: "cards" },
    { ok: gst > 0, text: gst ? `GST on ${gst} account(s)` : "No GST (optional)", step: "gst" },
  ];
  return (
    <div className="setup-card" data-testid="frw-step-done">
      <h3>You're set up</h3>
      <p>Here is what is ready. Anything not green can be done now or later.</p>
      <ul className="review-list" data-testid="frw-summary">
        {rows.map((r) => (
          <li key={r.step}>
            <span className={`tick ${r.ok ? "ok" : ""}`}>{r.ok ? "✓" : "•"}</span>
            <span style={{ flex: 1 }}>{r.text}{skipped.includes(r.step) ? " · skipped" : ""}</span>
            {!r.ok && <button type="button" className="btn small" onClick={() => goTo(r.step)}>Do it now</button>}
          </li>
        ))}
      </ul>
      <p className="setup-msg ok" data-testid="frw-change-later">You can change this any time in <b>Account Setup</b> (in the menu
        on the left), where you can also run this guided setup again.</p>
    </div>
  );
}

// ------------------------------------------------------------------------------------------------- the wizard
export default function FirstRunWizard({ onClose }) {
  const [fr, setFr] = useState(null);
  const [overview, setOverview] = useState(null);
  const [error, setError] = useState("");
  const [step, setStep] = useState("welcome");
  const [chosen, setChosen] = useState([]);
  const [skipped, setSkipped] = useState([]);
  const [completed, setCompleted] = useState([]);

  const loadOverview = useCallback(async () => {
    try {
      setOverview(await api("/setup/overview"));
      setError("");
    } catch (err) {
      setError(err.message);
    }
  }, []);
  const reload = useCallback(async () => {
    await loadOverview();
    try {
      setFr(await api("/setup/first-run"));
    } catch { /* counts only */ }
  }, [loadOverview]);

  useEffect(() => {  // resume where the person left off
    (async () => {
      try {
        const state = await api("/setup/first-run");
        setFr(state);
        const w = state.wizard || {};
        setStep(w.status === "in_progress" ? w.step : "welcome");
        const withProfiles = Object.entries(state.counts?.by_store || {}).filter(([, n]) => n > 0).map(([k]) => k);
        setChosen(w.stores?.length ? w.stores : withProfiles);
        setSkipped(w.skipped || []);
        setCompleted(w.completed || []);
      } catch (err) {
        setError(err.message);
      }
    })();
    loadOverview();
  }, [loadOverview]);

  // while a sign-in window is open, refresh so the profile turns green by itself
  const watching = useMemo(() => !!overview && Object.values(overview.stores || {}).some((s) => (s.profiles || []).some((p) => p.signin?.watching)), [overview]);
  useEffect(() => {
    if (!watching) return undefined;
    const t = setInterval(loadOverview, 3000);
    return () => clearInterval(t);
  }, [watching, loadOverview]);

  const save = useCallback(async (patch) => {
    try {
      setFr(await api("/setup/first-run", { method: "PUT", body: JSON.stringify(patch) }));
      return true;
    } catch (err) {
      setError(err.message);
      return false;
    }
  }, []);

  const steps = fr?.steps || Object.keys(STEP_LABELS);
  const index = steps.indexOf(step);
  const goTo = async (next, mark = null) => {
    const nextSkipped = mark === "skip" ? [...new Set([...skipped, step])] : skipped.filter((s) => s !== step || mark !== "done");
    const nextCompleted = mark === "done" ? [...new Set([...completed, step])] : completed;
    setSkipped(nextSkipped);
    setCompleted(nextCompleted);
    setStep(next);
    await save({ step: next, stores: chosen, skipped: nextSkipped, completed: nextCompleted, status: "in_progress" });
    window.scrollTo?.(0, 0);
  };
  const next = () => goTo(steps[Math.min(index + 1, steps.length - 1)], "done");
  const skip = () => goTo(steps[Math.min(index + 1, steps.length - 1)], "skip");
  const back = () => goTo(steps[Math.max(index - 1, 0)]);
  const finish = async (dest) => {
    if (await save({ status: "done", step: "done", stores: chosen, skipped, completed: [...new Set([...completed, "done"])] })) onClose?.(dest);
  };
  const later = async () => {
    if (await save({ status: "dismissed", stores: chosen, skipped, completed })) onClose?.("dashboard");
  };

  const props = { fr, chosen, overview, reload };
  const nextLabel = step === "welcome" ? "Start setup" : "Next";
  return (
    <div className="frw-overlay" data-testid="first-run-wizard">
      <div className="frw">
        <header className="frw-head">
          <div>
            <h2>Set up Scalefox</h2>
            <small>Step {index + 1} of {steps.length}: {STEP_LABELS[step]}</small>
          </div>
          <button type="button" className="btn link" onClick={later} data-testid="frw-later"
            title="You can start it again from Account Setup">Skip setup for now</button>
        </header>
        <nav className="setup-steps frw-steps" aria-label="Setup steps">
          {steps.map((s, i) => (
            <span key={s} className={`setup-step ${s === step ? "active" : ""} ${completed.includes(s) ? "done" : ""} ${skipped.includes(s) ? "skipped" : ""}`}
              aria-current={s === step ? "step" : undefined}>
              <span className="num">{completed.includes(s) && s !== step ? "✓" : i + 1}</span>{STEP_LABELS[s]}
            </span>
          ))}
        </nav>
        {error && <div className="setup-msg error" role="alert">{error}</div>}
        {(!fr || !overview) && !error && <p>Loading…</p>}
        {fr && overview && (
          <>
            {step === "welcome" && <WelcomeStep />}
            {step === "stores" && <StoresStep fr={fr} chosen={chosen} setChosen={setChosen} counts={fr.counts} />}
            {step === "profiles" && <ProfilesStep {...props} />}
            {step === "signin" && <SigninStep {...props} />}
            {step === "addresses" && (
              <div data-testid="frw-step-addresses">
                <p className="frw-note">Add the addresses your orders go to. You choose one of them in the order window for every order.</p>
                <AddressBookStep />
              </div>
            )}
            {step === "cards" && (
              <div data-testid="frw-step-cards">
                <p className="frw-note">Optional: UPI and cash on delivery work without a card. A saved card (number, expiry, name
                  and CVV) is filled in at checkout by Scalefox; you only type the bank's OTP. Saved on this laptop only.</p>
                <CardsStep overview={overview} reload={reload} />
              </div>
            )}
            {step === "gst" && <GstStep {...props} />}
            {step === "done" && <DoneStep fr={fr} chosen={chosen} overview={overview} skipped={skipped} goTo={(s) => goTo(s)} />}
          </>
        )}
        <footer className="setup-bar frw-foot">
          <button type="button" className="btn" onClick={back} disabled={index <= 0} data-testid="frw-back">← Back</button>
          <div style={{ display: "flex", gap: 8 }}>
            {OPTIONAL.has(step) && <button type="button" className="btn" onClick={skip} data-testid="frw-skip">Skip this step</button>}
            {step !== "done" ? (
              <button type="button" className="btn primary" onClick={next} data-testid="frw-next"
                disabled={!fr || (step === "stores" && !chosen.length)}>{nextLabel} →</button>
            ) : (
              <>
                <button type="button" className="btn" onClick={() => finish("setup")} data-testid="frw-open-setup">Open Account Setup</button>
                <button type="button" className="btn primary" onClick={() => finish("dashboard")} data-testid="frw-finish">Go to the dashboard</button>
              </>
            )}
          </div>
        </footer>
      </div>
    </div>
  );
}
