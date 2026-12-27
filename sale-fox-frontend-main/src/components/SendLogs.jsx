import { useEffect, useState } from "react";
import { UNIFIED_API_BASE } from "../services/scrapersConfig";
import "./SendLogs.css";

// 27 Dec 2026 (public app step 10): "Send logs to developer". The dialog shows what the zip contains (GET
// /api/logs/summary), that secrets are removed, then builds + hands it to the configured sender (POST /api/logs/send:
// saved to Downloads by default, an upload only when the owner configured one). Admin (the local user) only.

const DAY_CHOICES = [1, 3, 7, 14, 30];

function size(bytes) {
  if (!bytes) return "0 KB";
  if (bytes < 1024 * 1024) return `${Math.max(1, Math.round(bytes / 1024))} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
}

export default function SendLogs({ user = null }) {
  const [open, setOpen] = useState(false);
  const [days, setDays] = useState(7);
  const [shots, setShots] = useState(true);
  const [summary, setSummary] = useState(null);
  const [busy, setBusy] = useState(false);
  const [result, setResult] = useState(null);
  const [error, setError] = useState("");

  useEffect(() => {
    if (!open) return undefined;
    const ctrl = new AbortController();
    fetch(`${UNIFIED_API_BASE}/logs/summary?days=${days}&screenshots=${shots ? 1 : 0}`, { signal: ctrl.signal })
      .then(async (r) => {
        const d = await r.json().catch(() => ({}));
        if (!r.ok) throw new Error(d.error || `HTTP ${r.status}`);
        setSummary(d);
        setError("");
      })
      .catch((e) => { if (e.name !== "AbortError") setError(`Could not read what is included: ${e.message}`); });
    return () => ctrl.abort();
  }, [open, days, shots]);

  if (user && user.role !== "admin") return null;

  const send = async () => {
    setBusy(true);
    setError("");
    setResult(null);
    try {
      const r = await fetch(`${UNIFIED_API_BASE}/logs/send`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ days, screenshots: shots }),
      });
      const d = await r.json().catch(() => ({}));
      if (!r.ok && !d.result) throw new Error(d.error || `HTTP ${r.status}`);
      setResult(d);
    } catch (e) {
      setError(`Could not prepare the logs: ${e.message}`);
    } finally {
      setBusy(false);
    }
  };

  const close = () => { setOpen(false); setResult(null); setError(""); };
  const res = result?.result;
  const saved = res?.ok ? res : res?.fallback?.ok ? res.fallback : null;
  const upload = summary?.destination?.method === "upload";

  return (
    <>
      <div className="sendlogs-entry">
        <button type="button" className="sidebar-link" data-testid="send-logs-button" onClick={() => setOpen(true)}>
          <span className="sidebar-icon">
            <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
              <path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z" />
              <polyline points="14 2 14 8 20 8" />
              <line x1="12" y1="18" x2="12" y2="12" />
              <polyline points="9 15 12 12 15 15" />
            </svg>
          </span>
          <span className="sidebar-label">Send logs to developer</span>
        </button>
      </div>
      {open && (
        <div className="sendlogs-overlay" role="dialog" aria-modal="true" aria-labelledby="sendlogs-title" onClick={close}>
          <div className="sendlogs" data-testid="send-logs-dialog" onClick={(e) => e.stopPropagation()}>
            <div className="sendlogs-head">
              <h3 id="sendlogs-title">Send logs to developer</h3>
              <button type="button" className="sendlogs-x" aria-label="Close" data-testid="send-logs-close" onClick={close}>✕</button>
            </div>
            <p className="sendlogs-lead">
              Packs a zip of the app's recent logs so the developer can see what went wrong.
              {upload ? " It is uploaded to the developer." : " It is saved on this computer; you send the file yourself."}
            </p>
            <div className="sendlogs-row">
              <label htmlFor="sendlogs-days">Days to include</label>
              <select id="sendlogs-days" data-testid="send-logs-days" value={days} onChange={(e) => setDays(Number(e.target.value))}>
                {DAY_CHOICES.map((d) => <option key={d} value={d}>{d === 1 ? "Today only" : `Last ${d} days`}</option>)}
              </select>
            </div>
            <label className="sendlogs-check">
              <input type="checkbox" data-testid="send-logs-screenshots" checked={shots} onChange={(e) => setShots(e.target.checked)} />
              Include screenshots of failed pages <small>(pictures cannot be cleaned: they may show the store page as it was, e.g. a delivery address. Screenshots of payment, card, bank or OTP steps are never included.)</small>
            </label>
            <div className="sendlogs-box" data-testid="send-logs-included">
              <strong>What is included</strong>
              <ul>
                {(summary?.always || []).map((t) => <li key={t}>{t}</li>)}
                {(summary?.groups || []).map((g) => (
                  <li key={g.id}>{g.label} <span className="sendlogs-dim">· {g.files} file{g.files === 1 ? "" : "s"}, {size(g.bytes)}</span></li>
                ))}
                {summary && !summary.groups?.length && <li className="sendlogs-dim">No log files for these days yet</li>}
                {!summary && !error && <li className="sendlogs-dim">Checking…</li>}
              </ul>
            </div>
            <div className="sendlogs-box sendlogs-safe">
              <strong>Secrets are removed before anything is packed</strong>
              <div>Removed: {(summary?.removed || ["passwords", "OTPs", "card numbers", "CVV", "UPI PIN", "tokens"]).join(", ")}.</div>
              <div>Masked: {(summary?.masked || ["phone numbers", "emails", "street lines"]).join(", ")}.</div>
            </div>
            {error && <div className="sendlogs-msg bad" role="alert">{error}</div>}
            {res && (
              <div className={`sendlogs-msg ${saved || res.ok ? "good" : "bad"}`} data-testid="send-logs-result" role="status">
                {res.ok && res.method === "upload" && <div>Sent to the developer.</div>}
                {!res.ok && <div>{res.error}</div>}
                {saved && (
                  <div>
                    Saved: <code className="sendlogs-path">{saved.path}</code>
                    <div className="sendlogs-dim">Send this file to the developer (email or chat).</div>
                  </div>
                )}
                {result?.bundle && (
                  <div className="sendlogs-dim">{result.bundle.files} files, {size(result.bundle.bytes)} zipped; {result.bundle.redacted_lines} line(s) cleaned again while packing.</div>
                )}
              </div>
            )}
            <div className="sendlogs-actions">
              <a className="sendlogs-link" data-testid="send-logs-download"
                href={`${UNIFIED_API_BASE}/logs/bundle?days=${days}&screenshots=${shots ? 1 : 0}`} download>
                Download zip instead
              </a>
              <button type="button" className="sendlogs-btn ghost" onClick={close}>Close</button>
              <button type="button" className="sendlogs-btn" data-testid="send-logs-send" disabled={busy} onClick={send}>
                {busy ? "Preparing…" : upload ? "Send logs" : "Save logs"}
              </button>
            </div>
          </div>
        </div>
      )}
    </>
  );
}
