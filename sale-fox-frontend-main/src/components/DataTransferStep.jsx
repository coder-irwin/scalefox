import { useState } from "react";
import { UNIFIED_API_BASE } from "../services/scrapersConfig";

// 28 Dec 2026: import profiles / cards / addresses / payment defaults from a spreadsheet, and move everything to another
// computer with a passphrase-protected data file. Backend: data_import.py, data_bundle.py, /api/setup/import|bundle|export.
// Nothing is saved before "Confirm import"; the server never sends back passwords, CVVs or card numbers.

const ACTION_BADGE = { add: ["ok", "New"], update: ["wait", "Update"], unchanged: ["none", "No change"], error: ["bad", "Error"] };
const STATUS_BADGE = { saved: "ok", updated: "ok", unchanged: "none", "partly saved": "wait", failed: "bad", skipped: "bad" };
const PASSPHRASE_MIN = 8; // data_bundle.PASSPHRASE_MIN

async function postJson(path, body, timeout = 120000) {
  const res = await fetch(`${UNIFIED_API_BASE}${path}`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
    signal: AbortSignal.timeout(timeout),
  });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) {
    const err = new Error(data.error || `Server returned ${res.status}`);
    err.wrongPassphrase = !!data.wrong_passphrase;
    throw err;
  }
  return data;
}

// The file is sent as base64 inside JSON: the server parses it in memory and never stores it.
function readBase64(file) {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(String(reader.result || "").split(",").pop());
    reader.onerror = () => reject(new Error("The file could not be read; choose it again."));
    reader.readAsDataURL(file);
  });
}

function Preview({ preview, busy, onConfirm, onCancel }) {
  const s = preview.summary || {};
  const errors = (preview.rows || []).filter((r) => r.action === "error");
  return (
    <div className="setup-card" data-testid="import-preview">
      <h3>Check before saving</h3>
      <p>
        {s.add || 0} new · {s.update || 0} to update · {s.unchanged || 0} unchanged · <span className={s.errors ? "bad-text" : ""}>{s.errors || 0} with errors</span>.
        Nothing is saved until you press <strong>Confirm import</strong>; rows with errors are left out.
        {preview.exported_at ? ` Data file exported ${preview.exported_at}${preview.from_version ? ` from Scalefox ${preview.from_version}` : ""}.` : ""}
      </p>
      {preview.signin_note && <div className="setup-msg warn" role="note">{preview.signin_note}</div>}
      {(preview.notes || []).map((n) => <div key={n} className="setup-msg info">{n}</div>)}
      <div className="ready-grid-wrap">
        <table className="admin-table" style={{ width: "100%", borderCollapse: "collapse" }}>
          <thead><tr><th>Row</th><th>Item</th><th>Result</th><th>Details</th><th>Problems / notes</th></tr></thead>
          <tbody>
            {(preview.rows || []).map((r, i) => {
              const [cls, text] = ACTION_BADGE[r.action] || ["none", r.action];
              return (
                <tr key={`${r.ref}-${i}`} data-testid="import-row">
                  <td>{r.ref}</td>
                  <td>{r.title}</td>
                  <td><span className={`badge ${cls}`}>{text}</span>
                    {r.changes?.length ? <div><small>changes: {r.changes.join(", ")}</small></div> : null}</td>
                  <td>{r.details}</td>
                  <td>
                    {(r.errors || []).map((e) => <div key={e} className="bad-text">{e}</div>)}
                    {(r.warnings || []).map((w) => <div key={w}><small>{w}</small></div>)}
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>
      {errors.length > 0 && <p className="bad-text">Fix the {errors.length} row(s) with errors in your file and upload it again, or import the others now.</p>}
      <div className="setup-bar">
        <button type="button" className="btn" onClick={onCancel} disabled={busy}>Cancel</button>
        <button type="button" className="btn primary" onClick={onConfirm} disabled={busy || !s.to_save} data-testid="import-confirm">
          {busy ? "Saving…" : s.to_save ? `Confirm import (${s.to_save} row${s.to_save === 1 ? "" : "s"})` : "Nothing to save"}
        </button>
      </div>
    </div>
  );
}

function Results({ result, onClose }) {
  return (
    <div className="setup-card" data-testid="import-results">
      <h3>Import finished</h3>
      <p>{Object.entries(result.counts || {}).map(([k, v]) => `${v} ${k}`).join(" · ")}</p>
      {result.signin_note && <div className="setup-msg warn" role="note">{result.signin_note}</div>}
      <div className="ready-grid-wrap">
        <table className="admin-table" style={{ width: "100%", borderCollapse: "collapse" }}>
          <thead><tr><th>Row</th><th>Item</th><th>Result</th><th>Message</th></tr></thead>
          <tbody>
            {(result.results || []).map((r, i) => (
              <tr key={`${r.ref}-${i}`}>
                <td>{r.ref}</td><td>{r.title}</td>
                <td><span className={`badge ${STATUS_BADGE[r.status] || "none"}`}>{r.status}</span></td>
                <td>{r.message}{r.changes?.length ? <small> (changed: {r.changes.join(", ")})</small> : null}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <div className="setup-bar"><span /><button type="button" className="btn primary" onClick={onClose}>Done</button></div>
    </div>
  );
}

export default function DataTransferStep({ reload }) {
  const [preview, setPreview] = useState(null);
  const [result, setResult] = useState(null);
  const [busy, setBusy] = useState("");
  const [msg, setMsg] = useState(null);
  const [exportPass, setExportPass] = useState({ a: "", b: "" });
  const [bundle, setBundle] = useState({ file: null, pass: "" });

  const start = (what) => { setBusy(what); setMsg(null); setResult(null); };
  const uploadSheet = async (e) => {
    const file = e.target.files?.[0];
    e.target.value = "";
    if (!file) return;
    start("sheet");
    setPreview(null);
    try {
      setPreview(await postJson("/setup/import/preview", { filename: file.name, content_base64: await readBase64(file) }));
    } catch (err) {
      setMsg({ kind: "error", text: err.message });
    } finally {
      setBusy("");
    }
  };
  const openBundle = async () => {
    if (!bundle.file) return;
    start("bundle");
    setPreview(null);
    try {
      setPreview(await postJson("/setup/bundle/preview", { filename: bundle.file.name, passphrase: bundle.pass,
        content_base64: await readBase64(bundle.file) }, 300000));
      setBundle((b) => ({ ...b, pass: "" }));
    } catch (err) {
      setMsg({ kind: "error", text: err.message });
    } finally {
      setBusy("");
    }
  };
  const confirm = async () => {
    start("confirm");
    try {
      const res = await postJson("/setup/import/confirm", { token: preview.token }, 300000);
      setPreview(null);
      setResult(res);
      reload?.();
    } catch (err) {
      setMsg({ kind: "error", text: err.message });
    } finally {
      setBusy("");
    }
  };
  const cancel = async () => {
    const token = preview?.token;
    setPreview(null);
    if (token) await postJson("/setup/import/cancel", { token }).catch(() => null);
  };
  const exportData = async () => {
    start("export");
    try {
      const res = await fetch(`${UNIFIED_API_BASE}/setup/export`, {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ passphrase: exportPass.a }), signal: AbortSignal.timeout(300000),
      });
      if (!res.ok) {
        const data = await res.json().catch(() => ({}));
        throw new Error(data.error || `Server returned ${res.status}`);
      }
      const name = (res.headers.get("Content-Disposition") || "").match(/filename="?([^";]+)"?/)?.[1] || "scalefox-data.scalefox";
      let counts = {};
      try { counts = JSON.parse(res.headers.get("X-Scalefox-Counts") || "{}"); } catch { counts = {}; }
      const url = URL.createObjectURL(await res.blob());
      const a = document.createElement("a");
      a.href = url;
      a.download = name;
      document.body.appendChild(a);
      a.click();
      a.remove();
      setTimeout(() => URL.revokeObjectURL(url), 10000);
      setExportPass({ a: "", b: "" });
      const parts = Object.entries(counts).map(([k, v]) => `${v} ${k}`).join(", ");
      setMsg({ kind: "ok", text: `Saved ${name}${parts ? ` (${parts})` : ""}. Copy it to the other computer and open it there with Import a data file. It holds card numbers and passwords: delete it once imported.` });
    } catch (err) {
      setMsg({ kind: "error", text: err.message });
    } finally {
      setBusy("");
    }
  };

  const passShort = exportPass.a.trim().length < PASSPHRASE_MIN;
  const passMismatch = exportPass.b !== "" && exportPass.a !== exportPass.b;
  const template = (fmt) => `${UNIFIED_API_BASE}/setup/import/template?format=${fmt}`;

  return (
    <div data-testid="data-transfer">
      {msg && <div className={`setup-msg ${msg.kind}`} role="status">{msg.text}</div>}
      {preview && <Preview preview={preview} busy={busy === "confirm"} onConfirm={confirm} onCancel={cancel} />}
      {result && <Results result={result} onClose={() => setResult(null)} />}

      <div className="setup-card">
        <h3>Import from a spreadsheet</h3>
        <p>Add many store profiles, cards, delivery addresses and payment defaults at once from an Excel (.xlsx) or CSV file.
          You see every row checked before anything is saved. Importing the same profile again updates it; an empty cell keeps
          what is saved. Never put OTPs or PINs in the file. Store sign-ins are not imported: sign in to each profile here
          afterwards.</p>
        <div className="setup-bar" style={{ justifyContent: "flex-start" }}>
          <a className="btn" href={template("xlsx")} download data-testid="template-xlsx">Download template (Excel)</a>
          <a className="btn" href={template("csv")} download data-testid="template-csv">Download template (CSV)</a>
          <label className="btn primary" style={{ cursor: busy ? "wait" : "pointer" }}>
            {busy === "sheet" ? "Checking…" : "Choose file to import…"}
            <input type="file" accept=".csv,.xlsx" onChange={uploadSheet} disabled={!!busy} hidden data-testid="import-file" />
          </label>
        </div>
      </div>

      <div className="setup-card">
        <h3>Move to another computer</h3>
        <p>Export everything (store profiles, saved passwords, cards with CVV, addresses, people, order history and payment
          defaults) into one file locked with a passphrase you choose, then import that file on the other computer.
          Store sign-ins cannot move: on the new computer you sign in to each store profile once.</p>
        <div className="setup-grid">
          <div className="setup-field"><label>Passphrase for the file</label>
            <input type="password" autoComplete="new-password" value={exportPass.a}
              onChange={(e) => setExportPass((p) => ({ ...p, a: e.target.value }))} placeholder={`at least ${PASSPHRASE_MIN} characters`} />
            <small>Write it down: without it the file cannot be opened.</small></div>
          <div className="setup-field"><label>Type it again</label>
            <input type="password" autoComplete="new-password" className={passMismatch ? "bad" : ""} value={exportPass.b}
              onChange={(e) => setExportPass((p) => ({ ...p, b: e.target.value }))} />
            {passMismatch && <small className="bad-text">The two passphrases differ.</small>}</div>
        </div>
        <div className="setup-bar"><span />
          <button type="button" className="btn primary" onClick={exportData} data-testid="export-data"
            disabled={!!busy || passShort || exportPass.a !== exportPass.b}>{busy === "export" ? "Exporting…" : "Export my data"}</button>
        </div>
        <hr style={{ border: "none", borderTop: "1px solid #e2e8f0", margin: "16px 0" }} />
        <div className="setup-grid">
          <div className="setup-field"><label>Data file (.scalefox)</label>
            <input type="file" accept=".scalefox" onChange={(e) => setBundle((b) => ({ ...b, file: e.target.files?.[0] || null }))}
              data-testid="bundle-file" /></div>
          <div className="setup-field"><label>Its passphrase</label>
            <input type="password" autoComplete="off" value={bundle.pass} onChange={(e) => setBundle((b) => ({ ...b, pass: e.target.value }))} /></div>
        </div>
        <div className="setup-bar"><span />
          <button type="button" className="btn primary" onClick={openBundle} data-testid="bundle-open"
            disabled={!!busy || !bundle.file || !bundle.pass}>{busy === "bundle" ? "Opening…" : "Import a data file"}</button>
        </div>
      </div>
    </div>
  );
}
