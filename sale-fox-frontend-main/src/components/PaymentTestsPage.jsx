import { useCallback, useEffect, useState } from "react";
import { UNIFIED_API_BASE } from "../services/scrapersConfig";
import "./OrdersPage.css";

// 24 Dec 2026 (owner spec Phase 5): Platform x {UPI, Card, Net Banking}. Every status comes from runs the app recorded
// (GET /api/payment-tests: Orders rows, run journals, bulk evidence, the engines' live state); nothing is guessed here.
const CLASS = {
  "VERIFIED": "ok", "USER AUTHENTICATION REQUIRED": "ok", "BANK LOGIN PAGE REACHED": "ok", "QR DETECTED": "ok",
  "CARD DETAILS ACCEPTED": "ok", "PAYMENT PAGE REACHED": "ok",
  "CHECKOUT READY": "wait", "CARD FORM REACHED": "wait", "BANK SELECTION REACHED": "wait",
  "FAILED": "bad", "BLOCKED": "bad", "NOT TESTED": "muted", "INSPECTING": "live",
};
const LIVE_STYLE = { background: "#dbeafe", color: "#1d4ed8" };
// the request value the order window uses for each matrix column
const METHOD_VALUE = { upi: "upi", card: "cards", netbanking: "netbanking" };

function Badge({ status }) {
  const cls = CLASS[status] || "muted";
  return (
    <span className={`order-status ${cls === "live" ? "" : cls}`} style={cls === "live" ? LIVE_STYLE : undefined}
      data-testid="payment-test-status">{status}</span>
  );
}

const evidenceUrl = (name) => `${UNIFIED_API_BASE}/evidence/${String(name).replace(/\.png$/, "")}`;

export default function PaymentTestsPage({ onRunTest }) {
  const [data, setData] = useState(null);
  const [error, setError] = useState("");
  const [showMarkets, setShowMarkets] = useState(false);
  const [open, setOpen] = useState(null);       // {platform, method}: the cell whose history is shown
  const [logFor, setLogFor] = useState(null);   // {platform, run?}: the log panel
  const [timeline, setTimeline] = useState(null);

  const load = useCallback(async () => {
    try {
      const res = await fetch(`${UNIFIED_API_BASE}/payment-tests?n=10`, { signal: AbortSignal.timeout(10000) });
      const body = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(body.error || `Server returned ${res.status}`);
      setData(body);
      setError("");
    } catch (err) {
      setError(`Could not load the payment tests: ${err.message}`);
    }
  }, []);
  useEffect(() => {
    const first = setTimeout(load, 0);
    const timer = setInterval(load, 10000);
    return () => { clearTimeout(first); clearInterval(timer); };
  }, [load]);

  const showTimeline = async (row) => {
    if (!row) return;
    const key = `${row.store}|${row.recorded_at}`;
    if (timeline?.key === key) { setTimeline(null); return; }
    setTimeline({ key, loading: true, events: [] });
    try {
      const qs = new URLSearchParams({ store: row.store, recorded_at: row.recorded_at });
      const res = await fetch(`${UNIFIED_API_BASE}/orders/timeline?${qs}`, { signal: AbortSignal.timeout(8000) });
      const body = await res.json().catch(() => ({}));
      setTimeline({ key, loading: false, events: body.events || [], error: res.ok ? "" : body.error || "Could not load." });
    } catch {
      setTimeline({ key, loading: false, events: [], error: "Could not load the order row." });
    }
  };

  const platforms = (data?.platforms || []).filter((p) => p.group === "brand" || showMarkets);
  const methods = data?.methods || [];
  const openPlatform = open && (data?.platforms || []).find((p) => p.key === open.platform);
  const openCell = openPlatform?.cells?.[open.method];
  const logPlatform = logFor && (data?.platforms || []).find((p) => p.key === logFor.platform);

  const runTest = (p, method) => {
    if (!p.last_product?.url) return;
    onRunTest?.({ store: p.key, method: METHOD_VALUE[method] || method, name: p.last_product.name, url: p.last_product.url });
  };

  return (
    <main className="main-content orders-page" data-testid="payment-tests-page">
      <div className="orders-header">
        <div>
          <h2>Payment tests</h2>
          <p>
            What each store's payment step did in the runs the app recorded (Orders rows, run logs, the live window).
            A status is shown only when a run proves it; nothing is assumed from a click.
          </p>
        </div>
        <div className="orders-actions">
          <label className="orders-toggle">
            <input type="checkbox" checked={showMarkets} onChange={(e) => setShowMarkets(e.target.checked)} />
            Show the 5 marketplaces too
          </label>
          <button type="button" className="orders-btn" onClick={load}>Refresh</button>
        </div>
      </div>

      <div className="orders-error" role="note" style={{ background: "#fffbeb", color: "#92400e", borderColor: "#fde68a", marginTop: 14 }}>
        <strong>Test only stops one click before ordering.</strong> The payment screens after the final button (UPI QR,
        card OTP, bank login) only appear once the store has created an order, so they are tested only with the owner's
        explicit approval. "Run Test" opens the usual order window with <em>Test only</em> ticked; it never places an order.
        Card numbers, CVV, OTPs and passwords are never shown here (numbers are cut to the last 4 digits).
      </div>
      {error && <div className="orders-error">{error}</div>}
      <p style={{ color: "#4b5563", fontSize: 13 }}>Updated: {data?.generated_at || "loading…"} · last {data?.history_per_cell || 10} runs per cell</p>

      <div className="orders-table-wrap" style={{ marginBottom: 16 }}>
        <table className="orders-table" data-testid="payment-tests-matrix">
          <thead>
            <tr>
              <th>Platform</th>
              {methods.map((m) => <th key={m.key}>{m.label}</th>)}
            </tr>
          </thead>
          <tbody>
            {platforms.map((p) => (
              <tr key={p.key}>
                <td className="wrap" style={{ minWidth: 160 }}>
                  <strong>{p.label}</strong>{p.group === "marketplace" ? <small style={{ color: "#6b7280" }}> · marketplace</small> : null}
                  {/* 24 Dec 2026 (owner): how the store's UPI step works (QR / UPI ID required), from the backend */}
                  {p.upi_mode_label && (
                    <div data-testid={`upi-mode-${p.key}`} style={{ fontSize: 12, marginTop: 4,
                      color: p.upi_mode === "upi_id_required" ? "#b45309" : "#4b5563" }}>
                      {p.upi_mode_label}
                    </div>
                  )}
                  <div style={{ fontSize: 12, color: "#4b5563", marginTop: 4 }}>
                    Window: {p.engine?.status || "idle"}
                    {" · "}<button type="button" className="orders-link" onClick={() => setLogFor({ platform: p.key })}>View log</button>
                  </div>
                  {p.cells?.none?.runs?.length > 0 && (
                    <div style={{ fontSize: 12, color: "#4b5563", marginTop: 4 }}>
                      No method chosen: <Badge status={p.cells.none.status} /> {p.cells.none.last_run_at}
                      {" · "}<button type="button" className="orders-link" onClick={() => setOpen({ platform: p.key, method: "none" })}>runs</button>
                    </div>
                  )}
                  {!p.last_product?.url && <div style={{ fontSize: 12, color: "#6b7280", marginTop: 4 }}>No earlier product to test with: start one from search.</div>}
                </td>
                {methods.map((m) => {
                  const c = p.cells?.[m.key] || {};
                  const failed = c.status === "FAILED" || c.status === "BLOCKED";
                  return (
                    <td key={m.key} className="wrap" style={{ minWidth: 230 }} data-testid={`cell-${p.key}-${m.key}`}>
                      <Badge status={c.status || "NOT TESTED"} />
                      {c.best_status && c.best_status !== c.status && c.best_status !== "NOT TESTED" && (
                        <div style={{ fontSize: 11, color: "#6b7280", marginTop: 3 }}>Furthest so far: {c.best_status}</div>
                      )}
                      {c.offered === false && <div style={{ fontSize: 11, color: "#6b7280", marginTop: 3 }}>Not offered by the app on this store.</div>}
                      {c.last_run_at && (
                        <div style={{ fontSize: 12, marginTop: 4 }}>{c.last_run_at} · profile {c.profile || "?"}</div>
                      )}
                      {(c.last_step || c.words || c.detail) && (
                        <div style={{ fontSize: 12, color: "#374151", marginTop: 2 }} title={c.detail}>
                          {c.last_step ? <>Last step: {c.last_step}<br /></> : null}
                          {c.words ? <>Store says: “{c.words.length > 140 ? `${c.words.slice(0, 139)}…` : c.words}”</>
                            : c.detail ? <>Detail: {c.detail.length > 140 ? `${c.detail.slice(0, 139)}…` : c.detail}</> : null}
                        </div>
                      )}
                      <div style={{ display: "flex", flexWrap: "wrap", gap: 8, marginTop: 6, fontSize: 12 }}>
                        <button type="button" className="orders-link" disabled={!p.last_product?.url || c.offered === false}
                          title={p.last_product?.url ? `Opens the order window for ${p.last_product.name} with Test only ticked` : "No earlier product on this store"}
                          onClick={() => runTest(p, m.key)}>Run Test (to last click)</button>
                        {failed && p.last_product?.url && (
                          <button type="button" className="orders-link" onClick={() => runTest(p, m.key)}>Retry failed</button>
                        )}
                        {c.runs?.length > 0 && (
                          <button type="button" className="orders-link" onClick={() => setOpen({ platform: p.key, method: m.key })}>
                            History ({c.runs.length})
                          </button>
                        )}
                        {c.screenshot && <a className="orders-link" href={evidenceUrl(c.screenshot)} target="_blank" rel="noreferrer">View screenshot</a>}
                      </div>
                    </td>
                  );
                })}
              </tr>
            ))}
            {!platforms.length && <tr><td colSpan={4} className="orders-empty">{data ? "No platforms." : "Loading…"}</td></tr>}
          </tbody>
        </table>
      </div>

      {openCell && (
        <div className="orders-detail" data-testid="payment-tests-history">
          <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center" }}>
            <h3>{openPlatform.label} · {openCell.label}: last {openCell.runs.length} runs</h3>
            <button type="button" className="orders-btn" onClick={() => setOpen(null)}>Close</button>
          </div>
          <table className="orders-table">
            <thead><tr><th>Time</th><th>Status</th><th>Profile</th><th>Store's words / last step</th><th>Order row</th><th>Evidence</th></tr></thead>
            <tbody>
              {openCell.runs.map((r, i) => (
                <tr key={`${r.recorded_at}-${i}`}>
                  <td>{r.recorded_at}{r.live ? " (live)" : ""}{r.test_only ? <div style={{ fontSize: 11, color: "#6b7280" }}>Test only</div> : null}</td>
                  <td className="wrap" style={{ minWidth: 160 }}><Badge status={r.status} />{r.note ? <div style={{ fontSize: 11, color: "#6b7280", marginTop: 3 }}>{r.note}</div> : null}</td>
                  <td>{r.profile}{r.card ? <div style={{ fontSize: 11 }}>{r.card}</div> : null}</td>
                  <td className="wrap">
                    {r.last_step ? <div>Last step: {r.last_step}</div> : null}
                    {r.words ? <div>Store says: “{r.words}”</div> : null}
                    {r.detail && r.detail !== r.words ? <div style={{ color: "#4b5563" }}>{r.detail}</div> : null}
                    {r.row_status ? <small style={{ color: "#6b7280" }}>Row: {r.row_status}{r.status_title && r.status_title !== r.row_status ? ` · ${r.status_title}` : ""}{r.order_id ? ` · ${r.order_id}` : ""}</small> : null}
                  </td>
                  <td>
                    {r.row ? (
                      <button type="button" className="orders-link" onClick={() => showTimeline(r.row)}>
                        {timeline?.key === `${r.row.store}|${r.row.recorded_at}` ? "Hide" : "Order row"}
                      </button>
                    ) : "—"}
                  </td>
                  <td>
                    {r.screenshot ? <a className="orders-link" href={evidenceUrl(r.screenshot)} target="_blank" rel="noreferrer">Screenshot</a> : null}
                    {r.log_tail?.length ? <> {r.screenshot ? " · " : ""}<button type="button" className="orders-link" onClick={() => setLogFor({ platform: openPlatform.key, run: r })}>Run log</button></> : null}
                    {!r.screenshot && !r.log_tail?.length ? "—" : null}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
          {timeline && (
            <div className="orders-timeline" style={{ marginTop: 10 }}>
              {timeline.loading ? <small>Loading the order row…</small>
                : timeline.error ? <small className="orders-timeline-error">{timeline.error}</small>
                : (
                  <ol>
                    {timeline.events.map((e, k) => (
                      <li key={k}><code>{e.at}</code> <span className="orders-timeline-kind">{e.status}</span>
                        {e.title ? ` · ${e.title}` : ""}{e.detail ? ` · ${e.detail}` : ""}</li>
                    ))}
                  </ol>
                )}
              <button type="button" className="orders-link" style={{ marginTop: 6 }}
                onClick={() => window.dispatchEvent(new CustomEvent("salefox:open-tab", { detail: { tab: "Orders" }, cancelable: true }))}>
                Open the Orders page
              </button>
            </div>
          )}
        </div>
      )}

      {logPlatform && (
        <div className="orders-detail" data-testid="payment-tests-log">
          <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center" }}>
            <h3>{logPlatform.label}: {logFor.run ? `run log of ${logFor.run.recorded_at}` : "latest store window log"}</h3>
            <button type="button" className="orders-btn" onClick={() => setLogFor(null)}>Close</button>
          </div>
          <pre style={{ whiteSpace: "pre-wrap", fontSize: 12, maxHeight: 360, overflow: "auto", background: "#f9fafb", padding: 10, borderRadius: 6 }}>
            {(logFor.run ? logFor.run.log_tail : logPlatform.engine?.logs || []).join("\n") || "No log lines recorded."}
          </pre>
        </div>
      )}

      <h3 style={{ margin: "16px 0 8px" }}>Legend</h3>
      <div className="orders-table-wrap">
        <table className="orders-table" data-testid="payment-tests-legend">
          <tbody>
            {(data?.statuses || []).map((s) => (
              <tr key={s.status}><td><Badge status={s.status} /></td><td className="wrap">{s.meaning}</td></tr>
            ))}
          </tbody>
        </table>
      </div>
    </main>
  );
}
