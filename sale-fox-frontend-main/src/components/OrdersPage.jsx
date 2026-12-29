import { Fragment, useCallback, useEffect, useMemo, useState } from "react";
import { UNIFIED_API_BASE } from "../services/scrapersConfig";
import "./OrdersPage.css";
import { canCancel, canInvoice, isFailed, isTestRun, isUnpaidOpen, moneyLabel, needsAction, personKey, personLabel,
  reasonLabel } from "../utils/orderUx";

const COLUMNS = [
  { key: "recorded_at", label: "Time" },
  { key: "store", label: "Platform" },
  { key: "_person", label: "Person / profile" },  // 18 Dec 2026 (owner): nickname / person across stores, not a bare number
  { key: "login_email", label: "Email ID" },
  { key: "gst_number", label: "GST" },
  { key: "delivery_address", label: "Address" },
  { key: "product_name", label: "Product" },
  { key: "quantity", label: "Qty" },
  { key: "unit_price", label: "Unit price" },
  { key: "total_amount", label: "Total" },
  { key: "payment_method", label: "Payment" },
  { key: "order_id", label: "Order ID" },
  { key: "status", label: "Status" },
  { key: "_reason", label: "Reason / next step" },  // 18 Dec 2026: error_code + store's words + next_action
  { key: "_tracking", label: "Tracking (live)" },
  { key: "details", label: "Details" },
  { key: "_manage", label: "Cancel / manage" },
  { key: "_invoice", label: "Invoice" },
];

// 28 Dec 2026 (H16 P2): 19 columns are ~2577 px wide in a ~1012 px box on a 1366x768 laptop, so Cancel order /
// Get invoice / Open orders sat off-screen to the right. The two action columns stay pinned to the right edge
// while the rest scrolls (OrdersPage.css .orders-sticky-*).
const STICKY_CLASS = { _manage: "orders-sticky-manage", _invoice: "orders-sticky-invoice" };

// The store's own "My Orders" page, where an order is cancelled (signed in with that row's ID / browser profile).
const INVOICE_STORES = ["Flipkart", "Amazon", "JioMart", "Croma", "Reliance Digital"];
const MANAGE_URLS = {
  Flipkart: "https://www.flipkart.com/account/orders",
  Amazon: "https://www.amazon.in/gp/css/order-history",
  JioMart: "https://www.jiomart.com/profile/orders",
  Croma: "https://www.croma.com/my-account/orders",
  "Reliance Digital": "https://www.reliancedigital.in/c/order/tracking",
};

// 17 Dec 2026 (client, live): green only for a confirmed / progressing order; amber while the payment is still open;
// red for failed / not placed. "Payment pending" (bank step not finished; tracking rechecks the store) was missing.
const STATUS_CLASS = {
  Confirmed: "ok",
  Placed: "ok",
  Shipped: "ok",
  "Out for delivery": "ok",
  Delivered: "ok",
  "Awaiting confirmation": "wait",
  "Awaiting UPI payment": "wait",
  "Awaiting bank login": "wait",
  "Payment pending": "wait",
  "Not placed": "bad",
  Stopped: "muted",
  Failed: "bad",
  "Payment failed": "bad",
  Cancelled: "muted",
  Returned: "muted",
  Refunded: "muted",
  "Cancellation requested": "wait",
  "Cancel not confirmed": "bad",
  "COD not available": "wait",
  "Card check passed": "ok",
  // 27 Dec 2026 (Phase B): vivo / OPPO / Mi created the order, the payment failed; the store closes it by itself
  "Unpaid on store": "wait",
};

const PAGE_SIZE = 50;
const money = (v) => (typeof v === "number" && v > 0 ? `₹${v.toLocaleString("en-IN", { maximumFractionDigits: 2 })}` : "—");

export default function OrdersPage() {
  const [orders, setOrders] = useState([]);
  const [confirmCancel, setConfirmCancel] = useState("");
  // 18 Dec 2026 (owner): cancel every confirmed order from today in one go, one at a time, each checked on the store
  const [todayCancel, setTodayCancel] = useState(null);   // {candidates, state, done, total, results} or null
  const [todayConfirm, setTodayConfirm] = useState(false);
  const loadTodayCancel = useCallback(async () => {
    try {
      const res = await fetch(`${UNIFIED_API_BASE}/orders/cancel-today`, { signal: AbortSignal.timeout(8000) });
      if (res.ok) setTodayCancel(await res.json());
    } catch {
      /* admin-only: a client simply does not see the button */
    }
  }, []);
  useEffect(() => {
    const first = setTimeout(loadTodayCancel, 0);
    const timer = setInterval(loadTodayCancel, 8000);
    return () => {
      clearTimeout(first);
      clearInterval(timer);
    };
  }, [loadTodayCancel]);
  const [confirmRebuy, setConfirmRebuy] = useState("");   // recorded_at waiting for Confirm re-buy  // order_id waiting for 'Confirm cancel'
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [loading, setLoading] = useState(true);
  const [onlyReal, setOnlyReal] = useState(false);  // hide test runs (stopped / failed / no Order ID)
  // 18 Dec 2026 (owner): test runs (rehearsals, card checks) are left out of the list and the counts unless shown
  const [showTests, setShowTests] = useState(false);
  const [view, setView] = useState("all");  // "all" | "needs" (Needs action)
  const [person, setPerson] = useState("all");
  const [reason, setReason] = useState("all");
  const [refreshing, setRefreshing] = useState(false);
  const [trackingBusy, setTrackingBusy] = useState(false);
  const [store, setStore] = useState("all");
  const [status, setStatus] = useState("all");
  const [text, setText] = useState("");
  const [from, setFrom] = useState("");
  const [to, setTo] = useState("");
  const [sort, setSort] = useState({ key: "recorded_at", dir: "desc" });
  const [page, setPage] = useState(0);
  const [reveal, setReveal] = useState(false);  // personal data shown in full (audited on the server)
  const [detail, setDetail] = useState(null);   // {row, events}
  const [timeline, setTimeline] = useState(null);  // 18 Dec 2026 Order timeline: {key, loading, events, error} or null

  const load = useCallback(async () => {
    try {
      const res = await fetch(`${UNIFIED_API_BASE}/orders${reveal ? "?reveal=1" : ""}`, { signal: AbortSignal.timeout(8000) });
      if (!res.ok) throw new Error(`Server returned ${res.status}`);
      const data = await res.json();
      setOrders(Array.isArray(data.orders) ? data.orders : []);
      setTrackingBusy(Boolean(data.tracking_running));
      setError("");
    } catch (err) {
      setError(`Could not load orders: ${err.message}`);
    } finally {
      setLoading(false);
    }
  }, [reveal]);

  useEffect(() => {
    const first = setTimeout(load, 0); // first load on the next tick, then every 10 s
    const timer = setInterval(load, 10000);
    return () => {
      clearTimeout(first);
      clearInterval(timer);
    };
  }, [load]);

  // rows counted and listed: test runs only when asked for
  const base = useMemo(() => (showTests ? orders : orders.filter((o) => !isTestRun(o))), [orders, showTests]);
  const testCount = useMemo(() => orders.filter(isTestRun).length, [orders]);
  const stores = useMemo(() => [...new Set(base.map((o) => o.store).filter(Boolean))].sort(), [base]);
  const statuses = useMemo(() => [...new Set(base.map((o) => o.status).filter(Boolean))].sort(), [base]);
  const persons = useMemo(() => [...new Set(base.filter((o) => store === "all" || o.store === store).map(personKey))]
    .sort((a, b) => a.localeCompare(b, undefined, { numeric: true })), [base, store]);
  const reasons = useMemo(() => [...new Set(base.map((o) => o.error_code).filter(Boolean))].sort(), [base]);

  const visible = useMemo(() => {
    const needle = text.trim().toLowerCase();
    const haystack = (o) => [...COLUMNS.map((c) => o[c.key]), personLabel(o), o.store_words, o.next_action, o.error_code,
      reasonLabel(o.error_code)].map((v) => String(v || "").toLowerCase());
    return base.filter(
      (o) =>
        (view !== "needs" || needsAction(o)) &&
        (!onlyReal || Boolean(o.order_id)) &&
        (store === "all" || o.store === store) &&
        (status === "all" || o.status === status) &&
        (person === "all" || personKey(o) === person) &&
        (reason === "all" || (reason === "none" ? !o.error_code : o.error_code === reason)) &&
        (!needle || haystack(o).some((v) => v.includes(needle))) &&
        (!from || (o.recorded_at || "").slice(0, 10) >= from) &&
        (!to || (o.recorded_at || "").slice(0, 10) <= to)
    ).sort((a, b) => {
      const x = sort.key === "_person" ? personLabel(a) : a[sort.key] ?? "";
      const y = sort.key === "_person" ? personLabel(b) : b[sort.key] ?? "";
      const cmp = typeof x === "number" && typeof y === "number" ? x - y : String(x).localeCompare(String(y), undefined, { numeric: true });
      return sort.dir === "asc" ? cmp : -cmp;
    });
  }, [base, view, store, status, person, reason, text, onlyReal, from, to, sort]);
  const pages = Math.max(1, Math.ceil(visible.length / PAGE_SIZE));
  const pageRows = visible.slice(page * PAGE_SIZE, (page + 1) * PAGE_SIZE);
  const sortBy = (key) => {
    if (key.startsWith("_") && key !== "_person") return;
    setSort((s) => ({ key, dir: s.key === key && s.dir === "desc" ? "asc" : "desc" }));
  };
  // 18 Dec 2026 (Order timeline): the row's recorded steps (created -> updates -> now) in a panel under the row
  const timelineKey = (o) => `${o.store}|${o.recorded_at}`;
  const toggleTimeline = async (o) => {
    const key = timelineKey(o);
    if (timeline?.key === key) { setTimeline(null); return; }
    setTimeline({ key, loading: true, events: [], error: "" });
    try {
      const qs = new URLSearchParams({ store: o.store || "", recorded_at: o.recorded_at || "" });
      const res = await fetch(`${UNIFIED_API_BASE}/orders/timeline?${qs}`, { signal: AbortSignal.timeout(8000) });
      const data = await res.json().catch(() => ({}));
      setTimeline((t) => (t?.key === key ? { key, loading: false, events: res.ok ? data.events || [] : [],
        error: res.ok ? "" : data.error || "Could not load the timeline." } : t));
    } catch {
      setTimeline((t) => (t?.key === key ? { key, loading: false, events: [], error: "Could not load the timeline." } : t));
    }
  };
  const openDetail = async (o) => {
    const ev = await fetch(`${UNIFIED_API_BASE}/orders/${o.row_id}/events`).then((r) => r.json()).catch(() => ({ events: [] }));
    setDetail({ row: o, events: ev.events || [] });
  };

  // 18 Dec 2026 (owner): counts over real runs only (test runs left out unless shown); Failed includes Not placed /
  // Payment failed / COD not available
  const confirmed = base.filter((o) => o.status === "Confirmed").length;
  const waiting = base.filter((o) => (o.status || "").startsWith("Awaiting") || o.status === "Payment pending").length;
  const failed = base.filter(isFailed).length;
  const needCount = base.filter(needsAction).length;
  const refresh = async () => {
    setRefreshing(true);
    try {
      await Promise.all([load(), loadTodayCancel()]);
    } finally {
      setRefreshing(false);
    }
  };
  const filterTo = (setter) => (e) => { setter(e.target.value); setPage(0); };

  return (
    <main className="main-content orders-page">
      <div className="orders-header">
        <div>
          <h2>Order Tracking</h2>
          <p>Every checkout run from this dashboard: confirmed, waiting, not placed, failed or stopped. Tracking is read from the store's own My Orders page every hour, and 3 and 30 minutes after each order (or with Refresh tracking).</p>
        </div>
        <div className="orders-actions">
          <button type="button" className="orders-btn" onClick={refresh} disabled={refreshing} aria-busy={refreshing}>
            {refreshing ? "Refreshing…" : "Refresh"}
          </button>
          {todayCancel && (todayCancel.state === "running" ? (
            <span className="orders-btn" aria-live="polite" data-run-active="true">Cancelling today's orders… {todayCancel.done || 0} / {todayCancel.total}</span>
          ) : todayConfirm ? (
            <span style={{ display: "inline-flex", gap: 6, alignItems: "center" }}>
              <span style={{ fontSize: 13 }}>
                Cancel {todayCancel.candidates?.length || 0} order(s) from today on the stores
                {todayCancel.candidates?.length ? ` (${todayCancel.candidates.map((c) => `${c.store} ${c.order_id}`).join(", ")})` : ""}?
              </span>
              <button type="button" className="orders-btn primary" disabled={!todayCancel.candidates?.length}
                onClick={async () => {
                  setTodayConfirm(false);
                  await fetch(`${UNIFIED_API_BASE}/orders/cancel-today`, {
                    method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ confirm: true }),
                  });
                  loadTodayCancel();
                }}>Confirm cancel all</button>
              <button type="button" className="orders-btn" onClick={() => setTodayConfirm(false)}>Keep them</button>
            </span>
          ) : (
            <button type="button" className="orders-btn" disabled={!todayCancel.candidates?.length}
              title="Cancel every order placed today that is still confirmed, one at a time, each checked on the store's page"
              onClick={() => setTodayConfirm(true)}>
              Cancel all of today's orders ({todayCancel.candidates?.length || 0})
            </button>
          ))}
          <button
            type="button"
            className="orders-btn"
            title="Read each order's current status from the store's My Orders page (uses that order's logged-in profile)"
            disabled={trackingBusy}
            aria-busy={trackingBusy}
            onClick={async () => {
              setTrackingBusy(true);
              await fetch(`${UNIFIED_API_BASE}/orders/tracking/refresh`, { method: "POST" }).catch(() => null);
              setTimeout(load, 20000);
            }}
          >
            {trackingBusy ? "Reading the stores…" : "Refresh tracking"}
          </button>
          <a className="orders-btn primary" href={`${UNIFIED_API_BASE}/orders/export.xlsx`} download>
            Download Excel (.xlsx)
          </a>
          {/* 29 Dec 2026 (owner): the placed orders in the client's own sheet (24 columns, client_sheet.py) */}
          <a className="orders-btn" data-testid="orders-export-client" href={`${UNIFIED_API_BASE}/orders/export-client.xlsx`} download
            title="Placed orders in the client's sheet format (SNO, MONTH, DATE, SHIP TO ... NAME)">
            Download in client format
          </a>
          <a className="orders-btn" href={`${UNIFIED_API_BASE}/orders/export.csv`} download>
            CSV
          </a>
        </div>
      </div>

      <div className="orders-stats">
        <div><strong>{base.length}</strong><span>{showTests ? "Runs (incl. tests)" : "Real runs"}</span></div>
        <div className="ok"><strong>{confirmed}</strong><span>Confirmed</span></div>
        <div className="wait"><strong>{waiting}</strong><span>Awaiting</span></div>
        <div className="bad"><strong>{failed}</strong><span>Failed / not placed</span></div>
        <button type="button" className={`needs ${view === "needs" ? "active" : ""}`} data-testid="needs-action-tile"
          title="Unpaid or pending orders open on a store, cancels the store did not confirm, refunds due, failed runs with a next step"
          onClick={() => { setView((v) => (v === "needs" ? "all" : "needs")); setPage(0); }}>
          <strong>{needCount}</strong><span>Needs action</span>
        </button>
      </div>

      <div className="orders-views" role="tablist" aria-label="Orders view">
        <button type="button" role="tab" aria-selected={view === "all"} className={`orders-btn ${view === "all" ? "primary" : ""}`}
          onClick={() => { setView("all"); setPage(0); }}>All orders</button>
        <button type="button" role="tab" aria-selected={view === "needs"} className={`orders-btn ${view === "needs" ? "primary" : ""}`}
          onClick={() => { setView("needs"); setPage(0); }} data-testid="needs-action-view">Needs action ({needCount})</button>
        <label className="orders-toggle" title="Rehearsals ('Test only') and card checks: nothing was ordered">
          <input type="checkbox" checked={showTests} onChange={(e) => { setShowTests(e.target.checked); setPage(0); }} /> Show test runs ({testCount})
        </label>
      </div>

      <div className="orders-filters">
        <label className="orders-toggle" title="Show only orders that were actually placed on a store (have an Order ID)">
          <input type="checkbox" checked={onlyReal} onChange={(e) => setOnlyReal(e.target.checked)} /> Placed orders only
        </label>
        <select value={person} onChange={filterTo(setPerson)} aria-label="Filter by person">
          <option value="all">All people / profiles</option>
          {persons.map((s) => <option key={s} value={s}>{s}</option>)}
        </select>
        <select value={store} onChange={filterTo(setStore)} aria-label="Filter by platform">
          <option value="all">All platforms</option>
          {stores.map((s) => <option key={s} value={s}>{s}</option>)}
        </select>
        <select value={status} onChange={filterTo(setStatus)} aria-label="Filter by status">
          <option value="all">All statuses</option>
          {statuses.map((s) => <option key={s} value={s}>{s}</option>)}
        </select>
        <select value={reason} onChange={filterTo(setReason)} aria-label="Filter by reason">
          <option value="all">All reasons</option>
          {reasons.map((r) => <option key={r} value={r}>{reasonLabel(r)}</option>)}
          {reasons.length > 0 && <option value="none">No reason recorded</option>}
        </select>
        <input
          type="search"
          placeholder="Search order ID, email, GST, product…"
          value={text}
          onChange={(e) => { setText(e.target.value); setPage(0); }}
          aria-label="Search orders"
        />
        <label className="orders-toggle">From <input type="date" value={from} onChange={(e) => { setFrom(e.target.value); setPage(0); }} aria-label="From date" /></label>
        <label className="orders-toggle">To <input type="date" value={to} onChange={(e) => { setTo(e.target.value); setPage(0); }} aria-label="To date" /></label>
        <label className="orders-toggle" title="Show login IDs and addresses in full (recorded in the audit log)">
          <input type="checkbox" checked={reveal} onChange={(e) => setReveal(e.target.checked)} /> Show personal data
        </label>
      </div>

      {detail && (
        <div className="orders-detail" role="dialog" aria-label="Order detail">
          <button type="button" className="orders-btn" style={{ float: "right" }} onClick={() => setDetail(null)}>Close</button>
          <h3>{detail.row.store} · {detail.row.order_id || "no Order ID"} · {detail.row.status}</h3>
          <p style={{ margin: "4px 0 8px" }}><strong>{personLabel(detail.row)}</strong>
            {detail.row.error_code ? ` · ${reasonLabel(detail.row.error_code)}` : ""}
            {moneyLabel(detail.row.money_state) ? ` · ${moneyLabel(detail.row.money_state)}` : ""}
            {detail.row.next_action ? <> · Next: <em>{detail.row.next_action}</em></> : null}</p>
          {detail.row.store_words ? <p style={{ margin: "0 0 8px" }}>{detail.row.store} said: “{detail.row.store_words}”</p> : null}
          <dl>
            {["recorded_at", "account", "login_email", "gst_number", "delivery_address", "product_name", "quantity", "unit_price",
              "total_amount", "payment_method", "batch", "status_title", "details"].map((k) => (
              <div key={k}><dt>{k.replace(/_/g, " ")}</dt><dd>{["unit_price", "total_amount"].includes(k) ? money(detail.row[k]) : detail.row[k] || "—"}</dd></div>
            ))}
          </dl>
          <h4>History</h4>
          <ol>{detail.events.map((e, i) => <li key={i}><code>{e.at}</code> {e.event} {e.detail ? `· ${e.detail}` : ""}</li>)}</ol>
        </div>
      )}

      {error && <div className="orders-error">{error}</div>}
      {notice && <div className="orders-notice" role="status" style={{ padding: "8px 12px", background: "#ecfdf5", color: "#065f46", borderRadius: 6, margin: "8px 0" }}>{notice}</div>}

      <div className="orders-table-wrap">
        <table className="orders-table">
          <thead>
            <tr>
              <th>#</th>
              {COLUMNS.map((c) => (
                <th key={c.key} className={STICKY_CLASS[c.key] || undefined} onClick={() => sortBy(c.key)} style={{ cursor: c.key.startsWith("_") && c.key !== "_person" ? "default" : "pointer" }}
                    title={c.key.startsWith("_") && c.key !== "_person" ? "" : "Sort"}>
                  {c.label}{sort.key === c.key ? (sort.dir === "asc" ? " ▲" : " ▼") : ""}
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {pageRows.map((o, i) => (
              <Fragment key={`${o.recorded_at}-${i}`}>
              <tr>
                <td>
                  <button type="button" className="orders-link" onClick={() => openDetail(o)} title="Order detail">{visible.length - page * PAGE_SIZE - i}</button>
                  <br />
                  <button type="button" className="orders-link orders-timeline-toggle" onClick={() => toggleTimeline(o)}
                    aria-expanded={timeline?.key === timelineKey(o)} title="What happened to this order, and when">
                    {timeline?.key === timelineKey(o) ? "Hide timeline" : "Timeline"}
                  </button>
                </td>
                {COLUMNS.map((c) => (
                  <td key={c.key} className={STICKY_CLASS[c.key] || (c.key === "details" || c.key === "delivery_address" ? "wrap" : "")}>
                    {c.key === "status" ? (
                      <span>
                        <span className={`order-status ${STATUS_CLASS[o.status] || "muted"}`}>{o.status || "—"}</span>
                        {o.status === "Unpaid on store" ? (
                          <><br /><small className="money-state" data-testid="unpaid-store-order">
                            Unpaid order left on {o.store}; it closes by itself.</small></>
                        ) : null}
                        {moneyLabel(o.money_state) && moneyLabel(o.money_state) !== o.status
                          ? <><br /><small className={`money-state money-${o.money_state}`}>{moneyLabel(o.money_state)}</small></> : null}
                        {isTestRun(o) ? <><br /><small className="money-state">test run</small></> : null}
                      </span>
                    ) : c.key === "_person" ? (
                      <span title={`${o.store} profile ${o.account}`}>{personLabel(o)}</span>
                    ) : c.key === "_reason" ? (
                      // 18 Dec 2026 (owner): the reason, the store's own words and the next step instead of a bare dash
                      o.error_code || o.store_words || o.next_action ? (
                        <span className="order-reason">
                          {o.error_code ? <strong>{reasonLabel(o.error_code)}</strong> : null}
                          {o.store_words ? <><br /><small>“{String(o.store_words).slice(0, 160)}”</small></> : null}
                          {o.next_action ? <><br /><small className="next-action">→ {o.next_action}</small></> : null}
                        </span>
                      ) : "—"
                    ) : c.key === "_tracking" ? (
                      o.tracking_stage ? (
                        <span title={`Checked ${o.tracking_checked_at}`}>
                          <strong>{o.tracking_stage}</strong>
                          {o.tracking_detail ? <><br /><small>{o.tracking_detail}</small></> : null}
                          {o.refund ? <><br /><small style={{ color: "#065f46" }}>{o.refund}</small></> : null}
                          <br /><small style={{ color: "#6b7280" }}>checked {o.tracking_checked_at}</small>
                        </span>
                      ) : o.order_id ? "Not checked yet" : <small style={{ color: "#6b7280" }}>no order on the store</small>
                    ) : c.key === "_invoice" ? (
                      // 16 Dec 2026 (client, PRD 20): the store issues the invoice once the order is shipped/delivered;
                      // the app reads it through the profile's own Chrome and keeps the PDF.
                      // 18 Dec 2026 (owner): offered only for confirmed / delivered orders (canInvoice)
                      !o.order_id || !INVOICE_STORES.includes(o.store) ? "—"
                      : o.invoice_saved ? (
                        <span>
                          <a className="orders-btn" href={`${UNIFIED_API_BASE}/orders/invoice/${encodeURIComponent(o.store)}/${encodeURIComponent(o.order_id)}`} download>Download PDF</a>
                          {(o.invoice_extras || []).map((x) => (
                            <div key={x.part} style={{ marginTop: 8 }}><a href={`${UNIFIED_API_BASE}/orders/invoice/${encodeURIComponent(o.store)}/${encodeURIComponent(o.order_id)}/${x.part}`} download>{x.label}</a></div>
                          ))}
                        </span>
                      ) : o.invoice_state?.state === "running" ? (
                        <small data-run-active="true">Reading from {o.store}…</small>
                      ) : !canInvoice(o) ? "—" : (
                        <span>
                          <button type="button" className="orders-btn" onClick={async () => {
                            const res = await fetch(`${UNIFIED_API_BASE}/orders/invoice`, {
                              method: "POST", headers: { "Content-Type": "application/json" },
                              body: JSON.stringify({ recorded_at: o.recorded_at, store: o.store }),
                            });
                            const data = await res.json();
                            if (!res.ok) setError(data.error || "Could not start the invoice download.");
                            load();
                          }}>Get invoice</button>
                          {o.invoice_state?.state === "error" ? <><br /><small style={{ color: "#b91c1c" }}>{o.invoice_state.message}</small></> : null}
                        </span>
                      )
                    ) : c.key === "_manage" ? (
                      o.cancel_state?.state === "running" ? (
                        <small data-run-active="true">Cancelling… {o.cancel_state.message}</small>
                      ) : canCancel(o) ? (
                        // 18 Dec 2026 (owner): also for unpaid 'Payment pending' / awaiting rows (the backend cancels any
                        // row with an Order ID that is not cancelled yet)
                        <span>
                          {confirmCancel === o.order_id ? (
                            <>
                              <button
                                type="button"
                                className="orders-btn"
                                style={{ background: "#b91c1c", color: "#fff" }}
                                onClick={async () => {
                                  setConfirmCancel("");
                                  const res = await fetch(`${UNIFIED_API_BASE}/orders/cancel`, {
                                    method: "POST",
                                    headers: { "Content-Type": "application/json" },
                                    body: JSON.stringify({ recorded_at: o.recorded_at, store: o.store, confirm: true }),
                                  });
                                  const data = await res.json();
                                  if (!res.ok) setError(data.error || "Could not start the cancellation.");
                                  load();
                                }}
                              >
                                Confirm cancel on {o.store}
                              </button>{" "}
                              <button type="button" className="orders-btn" onClick={() => setConfirmCancel("")}>Keep order</button>
                            </>
                          ) : (
                            <button type="button" className="orders-btn" onClick={() => setConfirmCancel(o.order_id)}>
                              {isUnpaidOpen(o) ? "Cancel unpaid order" : "Cancel order"}
                            </button>
                          )}
                          {o.cancel_state?.state === "error" ? <><br /><small style={{ color: "#b91c1c" }}>{o.cancel_state.message}</small></> : null}
                          <br />
                          <a href={MANAGE_URLS[o.store]} target="_blank" rel="noopener noreferrer">Open {o.store} orders ↗</a>
                        </span>
                      ) : o.order_id && o.status === "Cancelled" && INVOICE_STORES.includes(o.store) ? (
                        // 17 Dec 2026 (owner): seller cancelled -> re-buy the same order on the other signed-in profiles
                        <span>
                          {confirmRebuy === o.recorded_at ? (
                            <>
                              <button type="button" className="orders-btn" style={{ background: "#065f46", color: "#fff" }}
                                onClick={async () => {
                                  setConfirmRebuy("");
                                  const res = await fetch(`${UNIFIED_API_BASE}/orders/rebuy`, {
                                    method: "POST", headers: { "Content-Type": "application/json" },
                                    body: JSON.stringify({ recorded_at: o.recorded_at, store: o.store, confirm: true }),
                                  });
                                  const data = await res.json();
                                  if (!res.ok) setError(data.error || "Could not start the re-buy."); else setNotice(data.message || "Re-buy started.");
                                  load();
                                }}>Confirm re-buy</button>{" "}
                              <button type="button" className="orders-btn" onClick={() => setConfirmRebuy("")}>Keep</button>
                            </>
                          ) : (
                            <button type="button" className="orders-btn" title="Same product, quantity and payment method on the other signed-in profiles"
                              onClick={() => setConfirmRebuy(o.recorded_at)}>Re-buy on other profiles</button>
                          )}
                        </span>
                      ) : o.order_id && /\bdelivered\b/i.test(`${o.tracking_stage} ${o.status}`) && !/not delivered|undelivered/i.test(`${o.tracking_stage} ${o.status}`) ? (
                        <span>
                          <button
                            type="button"
                            className="orders-btn"
                            title={`Opens ${o.store} order ${o.order_id} in profile ${o.account}'s own Chrome window; choose item, reason and pickup there`}
                            onClick={async () => {
                              const res = await fetch(`${UNIFIED_API_BASE}/orders/return`, {
                                method: "POST",
                                headers: { "Content-Type": "application/json" },
                                body: JSON.stringify({ recorded_at: o.recorded_at, store: o.store }),
                              });
                              const data = await res.json().catch(() => ({}));
                              setError(res.ok ? "" : data.error || "Could not open the return page.");
                              if (res.ok) setNotice(`Return page for ${o.order_id} opened in a separate Chrome window: finish the return there.`);
                            }}
                          >
                            Return order
                          </button>
                        </span>
                      ) : MANAGE_URLS[o.store] && ["Confirmed", "Awaiting confirmation"].includes(o.status) ? (
                        <a href={MANAGE_URLS[o.store]} target="_blank" rel="noopener noreferrer"
                           title={`Open ${o.store} My Orders (profile ${o.account}) to cancel${o.order_id ? ` ${o.order_id}` : ""}`}>
                          Open {o.store} orders ↗
                        </a>
                      ) : o.next_action && !isTestRun(o) ? <small className="next-action">{o.next_action}</small> : "—"
                    ) : c.key === "unit_price" || c.key === "total_amount" ? (
                      money(o[c.key])
                    ) : c.key === "payment_method" ? (
                      // 27 Dec 2026 (Phase B): the card each order used (last 4 only)
                      <span>{o.payment_method || "—"}{/^\d{4}$/.test(String(o.card_last4 || ""))
                        ? <><br /><small data-testid="order-card">card •••• {o.card_last4}</small></> : null}</span>
                    ) : c.key === "product_name" && o.product_url ? (
                      <a href={o.product_url} target="_blank" rel="noopener noreferrer">{o.product_name}</a>
                    ) : (
                      o[c.key] || "—"
                    )}
                  </td>
                ))}
              </tr>
              {timeline?.key === timelineKey(o) && (
                <tr className="orders-timeline-row">
                  <td colSpan={COLUMNS.length + 1}>
                    <div className="orders-timeline" role="region" aria-label={`Timeline of ${o.store} order ${o.order_id || o.recorded_at}`}>
                      {timeline.loading ? <small>Loading timeline…</small>
                        : timeline.error ? <small className="orders-timeline-error">{timeline.error}</small>
                        : timeline.events.length === 0 ? <small>No steps recorded for this order.</small> : (
                          <ol>
                            {timeline.events.map((e, k) => (
                              <li key={k}>
                                <code>{e.at}</code>{" "}
                                <span className="orders-timeline-kind">{e.kind === "created" ? "Created" : e.kind === "updated" ? "Updated" : e.kind}</span>{" "}
                                {e.status ? <span className={`order-status ${STATUS_CLASS[e.status] || "muted"}`}>{e.status}</span> : null}
                                {e.title ? <> {e.title}</> : null}
                                {e.detail ? <small> · {e.detail}</small> : null}
                              </li>
                            ))}
                          </ol>
                        )}
                    </div>
                  </td>
                </tr>
              )}
              </Fragment>
            ))}
            {!loading && visible.length === 0 && (
              <tr>
                <td colSpan={COLUMNS.length + 1} className="orders-empty">
                  {orders.length === 0
                    ? "No checkout runs yet. Orders appear here as soon as a checkout finishes or stops."
                    : "No orders match these filters."}
                </td>
              </tr>
            )}
          </tbody>
        </table>
      </div>
      <div className="orders-pager">
        <button type="button" className="orders-btn" disabled={page === 0} onClick={() => setPage((p) => p - 1)}>‹ Prev</button>
        <span>Page {page + 1} of {pages} · {visible.length} rows</span>
        <button type="button" className="orders-btn" disabled={page >= pages - 1} onClick={() => setPage((p) => p + 1)}>Next ›</button>
      </div>
    </main>
  );
}
