import { useCallback, useEffect, useState } from "react";
import { UNIFIED_API_BASE } from "../services/scrapersConfig";
import { pickDefaultAddress, readLast } from "../utils/orderUx";

// 16 Dec 2026 (owner): the person chooses where each order goes. Backend: delivery_addresses.py, /api/setup/addresses.
// The bot selects this address on the store account at checkout, or adds it through the store's own form when the
// account does not have it, and checks it again on the final page.

const EMPTY = { label: "", name: "", mobile: "", house: "", floor: "", area: "", landmark: "", city: "", state: "", pincode: "", type: "Home" };
// 28 Dec 2026 (H9 F10): optional floor (Samsung's form requires one); same rule as delivery_addresses.FLOOR_RX
const FLOOR_RX = /^\s*(?:(?:floor|flr)\.?\s*(?:no\.?\s*)?)?(\d{1,3}|ground|first|second|third|fourth|fifth|sixth|seventh|eighth|ninth|tenth)(?:st|nd|rd|th)?\s*(?:floor|flr)?\.?\s*$/i;

async function api(path, options = {}) {
  const res = await fetch(`${UNIFIED_API_BASE}${path}`, {
    headers: { "Content-Type": "application/json" },
    signal: AbortSignal.timeout(30000),
    ...options,
  });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(data.error || `Server returned ${res.status}`);
  return data;
}

// Same rules as delivery_addresses.validate(), so mistakes show while typing.
export function addressProblems(a) {
  const out = {};
  const mobile = String(a.mobile || "").replace(/\D/g, "").replace(/^91(?=\d{10}$)/, "");
  if ((a.name || "").trim().length < 3) out.name = "Full name of the receiver";
  if (!/^[6-9]\d{9}$/.test(mobile)) out.mobile = "10-digit mobile, starting 6-9";
  if ((a.house || "").trim().length < 3) out.house = "Flat / house no. / building";
  if ((a.area || "").trim().length < 3) out.area = "Area / street / sector";
  if ((a.city || "").trim().length < 2) out.city = "City";
  if (!a.state) out.state = "Choose the state";
  if (!/^[1-9]\d{5}$/.test(String(a.pincode || "").replace(/\D/g, ""))) out.pincode = "6-digit PIN code";
  const floor = String(a.floor || "").trim();
  const fm = floor ? FLOOR_RX.exec(floor) : null;
  if (floor && (!fm || (/^\d+$/.test(fm[1]) && Number(fm[1]) > 100))) out.floor = "A number from 0 to 100 (e.g. 2 or 2nd) or Ground, or leave it empty";
  return out;
}

export function oneLine(a) {
  return [a.name, a.house, a.area, a.landmark, a.city, a.state, a.pincode].filter(Boolean).join(", ");
}

export function useAddresses() {
  const [data, setData] = useState({ addresses: [], states: [], types: ["Home", "Work"] });
  const [error, setError] = useState("");
  const [loaded, setLoaded] = useState(false);
  const reload = useCallback(async () => {
    try {
      const out = await api("/setup/addresses");
      setData({ ...out, addresses: Array.isArray(out.addresses) ? out.addresses : [] });
      setError("");
    } catch (err) {
      setError(err.message);
    } finally {
      setLoaded(true);
    }
  }, []);
  useEffect(() => {
    reload();
  }, [reload]);
  return { ...data, error, reload, loaded };
}

export function AddressForm({ initial, states, onSaved, onCancel }) {
  const [a, setA] = useState({ ...EMPTY, ...(initial || {}) });
  const [touched, setTouched] = useState(false);
  const [msg, setMsg] = useState("");
  const problems = addressProblems(a);
  const bad = (k) => (touched && problems[k] ? "bad" : "");
  const field = (k, label, props = {}) => (
    <div className="setup-field">
      <label htmlFor={`addr-${k}`}>{label}</label>
      <input id={`addr-${k}`} aria-label={label} className={bad(k)} value={a[k]} {...props}
        onChange={(e) => setA({ ...a, [k]: e.target.value })} />
      {touched && problems[k] && <small className="bad-text">{problems[k]}</small>}
    </div>
  );
  const save = async () => {
    setTouched(true);
    setMsg("");
    if (Object.keys(problems).length) return;
    try {
      const out = await api("/setup/addresses", { method: "POST", body: JSON.stringify(a) });
      onSaved?.(out.address);
    } catch (err) {
      setMsg(err.message);
    }
  };
  return (
    <div className="address-form" data-testid="address-form">
      <div className="setup-grid">
        {field("name", "Receiver's full name")}
        {field("mobile", "Mobile number", { inputMode: "numeric", placeholder: "10 digits" })}
        {field("house", "Flat / house no. / building", { placeholder: "e.g. Flat 4B, Green Towers" })}
        {field("floor", "Floor (optional)", { placeholder: "e.g. 2nd or Ground (Samsung asks for it)", maxLength: 20 })}
        {field("area", "Area / street / sector", { placeholder: "e.g. Park Street, Sector 5" })}
        {field("landmark", "Landmark (optional)")}
        {field("city", "City")}
        <div className="setup-field">
          <label htmlFor="addr-state">State</label>
          <select id="addr-state" aria-label="State" className={bad("state")} value={a.state}
            onChange={(e) => setA({ ...a, state: e.target.value })}>
            <option value="">Choose…</option>
            {(states || []).map((s) => <option key={s}>{s}</option>)}
          </select>
          {touched && problems.state && <small className="bad-text">{problems.state}</small>}
        </div>
        {field("pincode", "PIN code", { inputMode: "numeric", maxLength: 6 })}
        <div className="setup-field">
          <label htmlFor="addr-type">Type</label>
          <select id="addr-type" aria-label="Address type" value={a.type} onChange={(e) => setA({ ...a, type: e.target.value })}>
            <option>Home</option><option>Work</option>
          </select>
        </div>
        {field("label", "Short name (optional)", { placeholder: "e.g. Home or Office" })}
      </div>
      {msg && <div className="setup-msg error" role="alert">{msg}</div>}
      <div className="setup-bar">
        {onCancel ? <button type="button" className="btn" onClick={onCancel}>Cancel</button> : <span />}
        <button type="button" className="btn primary" onClick={save}>Save address</button>
      </div>
    </div>
  );
}

export function AddressBookStep() {
  const { addresses, states, error, reload } = useAddresses();
  const [editing, setEditing] = useState(null); // null | "new" | address
  const [msg, setMsg] = useState("");
  const remove = async (a) => {
    setMsg("");
    try {
      await api(`/setup/addresses/${a.id}`, { method: "DELETE" });
      reload();
    } catch (err) {
      setMsg(err.message);
    }
  };
  return (
    <div className="setup-card" data-testid="address-book">
      <h3>Delivery addresses</h3>
      <p>Choose one of these in the order window for every order. At checkout Scalefox selects it on the store account;
        if the account does not have it yet, Scalefox adds it with the store's own "Add new address" form, and checks it
        again on the final page before ordering.</p>
      {error && <div className="setup-msg error" role="alert">{error}</div>}
      {msg && <div className="setup-msg error" role="alert">{msg}</div>}
      {!addresses.length && !editing && <p className="setup-msg warn">No address yet. Add the first one.</p>}
      <ul className="address-list">
        {addresses.map((a) => (
          <li key={a.id}>
            <div><strong>{a.label}</strong> <span className="tag">{a.type}</span><br /><small>{oneLine(a)} · {a.mobile}</small></div>
            <div className="row-actions">
              <button type="button" className="btn" onClick={() => setEditing(a)}>Edit</button>
              <button type="button" className="btn" onClick={() => remove(a)}>Delete</button>
            </div>
          </li>
        ))}
      </ul>
      {editing ? (
        <AddressForm key={editing === "new" ? "new" : editing.id} initial={editing === "new" ? null : editing}
          states={states} onCancel={() => setEditing(null)} onSaved={() => { setEditing(null); reload(); }} />
      ) : (
        <button type="button" className="btn primary" onClick={() => setEditing("new")}>+ Add address</button>
      )}
    </div>
  );
}

// Order window: pick where this order goes (or add a new address right here).
export const ADDRESS_READY = ["flipkart", "amazon", "jiomart", "croma", "reliance", "samsung", "apple", "vivo", "xiaomi", "oppo"]; // 19 Dec 2026: + Samsung / Apple; 23 Dec: + vivo / Mi / OPPO (signed-in: the chosen address is picked from the account's saved addresses) // 16 Dec 2026: owner authorised the live Flipkart test // same as ADDRESS_READY in unified_automation.py

// 18 Dec 2026 (owner: pre-select the address): value null = not chosen yet -> the picker fills in the address used
// last on this store (localStorage), else the first saved one. "" = each profile's own saved address (advanced,
// last in the list). The parent stores the id it finally used with writeLast("address", store, id).
export function DeliverToPicker({ value, onChange, disabled, store }) {
  const ready = !store || ADDRESS_READY.includes(store);
  const { addresses, states, error, reload, loaded } = useAddresses();
  const [adding, setAdding] = useState(false);
  const chosen = addresses.find((a) => a.id === value);
  useEffect(() => {
    if (!ready || !loaded || disabled) return;
    // nothing chosen yet, or the chosen address was deleted in Account Setup meanwhile
    if (value === null || value === undefined || (value && !chosen)) {
      const pick = pickDefaultAddress(addresses, readLast("address", store));
      if (pick || value) onChange(pick || null);
    }
  }, [ready, loaded, disabled, value, chosen, addresses, store, onChange]);
  const own = value === "" || !ready || (loaded && !addresses.length);
  return (
    <div className="deliver-to" data-testid="deliver-to">
      <div style={{ display: "flex", alignItems: "center", gap: "8px", flexWrap: "wrap" }}>
        <label htmlFor="deliver-to-pick"><strong>Deliver to:</strong></label>
        <select id="deliver-to-pick" aria-label="Deliver to" value={chosen ? value : own ? "__own" : ""} disabled={disabled || !ready}
          onChange={(e) => {
            if (e.target.value === "__add") setAdding(true);
            else onChange(e.target.value === "__own" ? "" : e.target.value);
          }}>
          {!chosen && !own && <option value="">{loaded ? "Choose an address…" : "Loading addresses…"}</option>}
          {addresses.map((a) => (
            <option key={a.id} value={a.id}>{String(a.label || "").includes(a.pincode) ? a.label : `${a.label} (${a.pincode})`}</option>
          ))}
          <option value="__add">+ Add new address…</option>
          <option value="__own">Each profile's own saved address (advanced)</option>
        </select>
      </div>
      {!ready && (
        <p className="address-lines">Choosing the address is not available for this store yet; it delivers to each profile's own saved address.</p>
      )}
      {ready && chosen && <p className="address-lines">{oneLine(chosen)} · {chosen.mobile}</p>}
      {ready && own && !adding && (
        <p className="address-lines">
          Each profile delivers to the address it already has saved on {store ? "the store" : "its store"}.
          {addresses.length ? " While the address book has addresses, every order needs a choice before it starts: one of these addresses, or \"this profile's own saved address\" on the store (safety rule since 18 Dec)." : ""}
        </p>
      )}
      {error && <p style={{ color: "#f87171", fontSize: "12px" }}>{error}</p>}
      {adding && (
        <AddressForm states={states} onCancel={() => setAdding(false)}
          onSaved={async (a) => { setAdding(false); await reload(); onChange(a.id); }} />
      )}
    </div>
  );
}
