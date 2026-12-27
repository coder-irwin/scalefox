import { useEffect, useRef, useState } from "react";
import "./LiveWindow.css";

// 19 Dec 2026 (owner, remote client via tunnel): a live picture of a window on the owner's computer that the person can
// click in and type into. Same maths and endpoints as the order window's live view (SamsungBulkBotModal.jsx, 17 Dec);
// used by Account Setup for store sign-in windows and Rediff inboxes. Nothing typed is logged or kept: "Type secret"
// uses an uncontrolled password box that is emptied before the request is sent.
//
// Props:
//   title         heading above the picture
//   frameUrl      GET url answering {screenshot (data URL), current_url | url, ...}; or
//   fetchFrame    async (signal) => same object
//   onFrame       called with every frame answer (e.g. to watch signed_in)
//   clickUrl      POST {...extraBody, x, y, w, h}; or onClickAt(payload) => Promise<answer>
//   typeUrl       POST {...extraBody, text, enter}; or onType(payload) => Promise<answer>
//   extraBody     merged into the click / type bodies (e.g. {store, account})
//   intervalMs    pause between frames (default 800 ms; the next request starts only after the last one answered)
//   staleFrame    a screenshot known to be from before this window opened: ignored for the first few seconds
//   notFoundText  shown when the frame url answers 404 (route not on this server yet)
//   waitingText   shown until the first frame arrives

async function readJson(res) {
  const data = await res.json().catch(() => ({}));
  if (!res.ok) {
    const err = new Error(data.error || data.message || data.reason || `Server returned ${res.status}`);
    err.status = res.status;
    throw err;
  }
  return data;
}

async function postJson(url, body) {
  const res = await fetch(url, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
    signal: AbortSignal.timeout(30000),
  });
  return readJson(res);
}

function readable(err, notFoundText) {
  if (err?.status === 404) return notFoundText || "This live view is not available on this server yet.";
  if (err?.name === "TimeoutError") return "Scalefox did not answer in time; trying again…";
  return err?.message || "Could not reach Scalefox on this computer.";
}

const STALE_GRACE_MS = 6000;

export default function LiveWindow({
  title, frameUrl, fetchFrame, onFrame, clickUrl, onClickAt, typeUrl, onType, extraBody,
  intervalMs = 800, staleFrame = "", notFoundText = "", waitingText = "", className = "",
}) {
  const [shot, setShot] = useState("");
  const [pageUrl, setPageUrl] = useState("");
  const [frameError, setFrameError] = useState("");
  const [busy, setBusy] = useState(false);
  const [note, setNote] = useState("");
  const [mark, setMark] = useState(null);
  const [secret, setSecret] = useState(false);
  const [text, setText] = useState("");          // plain mode only
  const [secretFilled, setSecretFilled] = useState(false); // secret mode: only "is the box empty", never the text
  const [enter, setEnter] = useState(true);
  const secretRef = useRef(null);
  const onFrameRef = useRef(onFrame);
  const fetchFrameRef = useRef(fetchFrame);
  onFrameRef.current = onFrame;
  fetchFrameRef.current = fetchFrame;
  const bodyRef = useRef(extraBody);
  bodyRef.current = extraBody;

  // Poll frames while mounted. One request at a time (a frame is a large PNG; the tunnel may be slow).
  useEffect(() => {
    let alive = true;
    let timer = null;
    const ctrl = new AbortController();
    const mountedAt = Date.now();
    const tick = async () => {
      if (!alive) return;
      if (typeof document !== "undefined" && document.hidden) {
        timer = setTimeout(tick, intervalMs);
        return;
      }
      try {
        const data = fetchFrameRef.current
          ? await fetchFrameRef.current(ctrl.signal)
          : await readJson(await fetch(frameUrl, { signal: ctrl.signal }));
        if (!alive) return;
        onFrameRef.current?.(data || {});
        if (data?.other_user) {
          setFrameError(data.message || "This store is busy with another user's run; try again in a few minutes.");
        } else {
          const s = data?.screenshot || "";
          if (s && !(staleFrame && s === staleFrame && Date.now() - mountedAt < STALE_GRACE_MS)) setShot(s);
          const u = data?.current_url || data?.url || "";
          if (u) setPageUrl(u);
          setFrameError("");
        }
      } catch (err) {
        if (!alive || err?.name === "AbortError") return;
        setFrameError(readable(err, notFoundText));
      }
      if (alive) timer = setTimeout(tick, intervalMs);
    };
    tick();
    return () => {
      alive = false;
      clearTimeout(timer);
      ctrl.abort();
    };
  }, [frameUrl, intervalMs, staleFrame, notFoundText]);

  // A click on the picture is replayed in the window. The picture is drawn with object-fit: contain, so work out the
  // drawn box inside the <img> and send the click relative to it (same as the order window's live view).
  const handleClick = async (e) => {
    const img = e.currentTarget;
    if (busy || !img.naturalWidth || !img.naturalHeight) return;
    const rect = img.getBoundingClientRect();
    const scale = Math.min(rect.width / img.naturalWidth, rect.height / img.naturalHeight);
    const drawnW = img.naturalWidth * scale;
    const drawnH = img.naturalHeight * scale;
    const offX = (rect.width - drawnW) / 2;
    const offY = (rect.height - drawnH) / 2;
    const x = e.clientX - rect.left - offX;
    const y = e.clientY - rect.top - offY;
    if (x < 0 || y < 0 || x > drawnW || y > drawnH) return;
    setMark({ left: ((x + offX) / rect.width) * 100, top: ((y + offY) / rect.height) * 100, at: Date.now() });
    setBusy(true);
    setNote("Clicking…");
    const payload = { ...(bodyRef.current || {}), x: Math.round(x), y: Math.round(y), w: Math.round(drawnW), h: Math.round(drawnH) };
    try {
      const data = onClickAt ? await onClickAt(payload) : await postJson(clickUrl, payload);
      setNote(`Clicked${data?.target ? ` ${data.target}` : ""}. If a box is now selected, type below.`);
    } catch (err) {
      setNote(readable(err, notFoundText));
    } finally {
      setBusy(false);
    }
  };

  const canSend = !busy && ((secret ? secretFilled : !!text) || enter);
  const handleType = async () => {
    if (busy) return;
    let value = "";
    if (secret) {
      value = secretRef.current?.value || "";
      if (secretRef.current) secretRef.current.value = ""; // gone from the page before it is sent
      setSecretFilled(false);
    } else {
      value = text;
    }
    if (!value && !enter) return;
    const count = value.length;
    setBusy(true);
    setNote("Typing…");
    try {
      const payload = { ...(bodyRef.current || {}), text: value, enter };
      if (onType) await onType(payload);
      else await postJson(typeUrl, payload);
      if (!secret) setText("");
      const what = count ? `${count} ${secret ? "hidden " : ""}character${count === 1 ? "" : "s"}` : "";
      setNote(what ? `Typed ${what}${enter ? " and pressed Enter" : ""}.` : "Pressed Enter.");
    } catch (err) {
      setNote(readable(err, notFoundText) + (secret ? " Type it again." : ""));
    } finally {
      setBusy(false);
    }
  };

  const switchSecret = (on) => {
    setSecret(on);
    setText("");
    setSecretFilled(false);
    if (secretRef.current) secretRef.current.value = "";
  };

  const inputId = useRef(`lw-${Math.random().toString(36).slice(2, 8)}`).current;

  return (
    <div className={`lw ${className}`} data-testid="live-window">
      {title && <div className="lw-title">{title}</div>}
      <div className="lw-bar" title={pageUrl}>
        <span className="lw-dot" aria-hidden="true" />
        <span className="lw-url">{pageUrl || "…"}</span>
        <span className="lw-tag">{shot ? "Live · click in it" : "Connecting…"}</span>
      </div>
      <div className="lw-screen">
        {shot ? (
          <div className="lw-img-wrap">
            <img src={shot} alt="Live window; click to click the same spot there" draggable={false}
              className={`lw-img${busy ? " is-busy" : ""}`} onClick={handleClick} />
            {mark && <span key={mark.at} className="lw-mark" style={{ left: `${mark.left}%`, top: `${mark.top}%` }} aria-hidden="true" />}
          </div>
        ) : (
          <div className="lw-wait">{waitingText || "Waiting for the window to appear…"}</div>
        )}
      </div>
      {frameError && <div className="lw-error" role="status">{frameError}</div>}
      <div className="lw-type">
        <label className="lw-type-label" htmlFor={inputId}>
          {secret ? "Type a password or OTP (hidden, never saved)" : "Type into the selected box"}
        </label>
        <div className="lw-type-controls">
          {secret ? (
            <input id={inputId} key="secret" ref={secretRef} type="password" autoComplete="new-password" spellCheck={false}
              placeholder="Click the box in the picture first, then type here" disabled={busy}
              onChange={(e) => setSecretFilled(!!e.target.value)}
              onKeyDown={(e) => { if (e.key === "Enter") { e.preventDefault(); handleType(); } }} />
          ) : (
            <input id={inputId} key="plain" type="text" autoComplete="off" spellCheck={false} value={text}
              placeholder="Click the box in the picture first, then type here" disabled={busy}
              onChange={(e) => setText(e.target.value.slice(0, 500))}
              onKeyDown={(e) => { if (e.key === "Enter") { e.preventDefault(); handleType(); } }} />
          )}
          <label className="lw-check" title="Press Enter in the window after typing">
            <input type="checkbox" checked={enter} onChange={(e) => setEnter(e.target.checked)} /> Enter
          </label>
          <button type="button" className="btn primary lw-send" onClick={handleType} disabled={!canSend}>
            {busy ? "Sending…" : "Send"}
          </button>
        </div>
        <div className="lw-type-foot">
          <label className="lw-check">
            <input type="checkbox" checked={secret} onChange={(e) => switchSecret(e.target.checked)} data-testid="live-secret" /> Type secret
            <small> (password / OTP: hidden while typing)</small>
          </label>
          {note && <span className="lw-note">{note}</span>}
        </div>
      </div>
    </div>
  );
}
