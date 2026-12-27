"""Flight recorder for every checkout run (17 Dec 2026, self-awareness phase 1).

Every engine log line of a run is also written, structured, to data/journal/<date>/<store>_<time>_p<profile>.jsonl.
When a run fails, `on_failure` adds what the app SAW: the page (page_model), its address, the buttons on screen, a
screenshot (<data root>/evidence/<date>/) and the last steps, and returns one plain line: "Stopped on <page> (<host/path>)
after: <last step>". Before this, 1 in 5 attempts failed on an app step and no failure said which page it was on.

Nothing here may break a run: every function swallows its own errors.
"""

from __future__ import annotations

import json
import os
import re
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional
from urllib.parse import urlparse

BACKEND_ROOT = Path(__file__).resolve().parent.parent

try:
    import app_paths  # backend folder (on sys.path when the app or the tests run)
except ImportError:  # automation/ imported on its own: app_paths lives one folder up, inside the repository
    import sys as _sys
    _sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    import app_paths
_lock = threading.Lock()
_STEP_LEVELS = {"START", "ACTION", "SUCCESS", "WARNING", "ERROR", "HANDOFF", "ALERT", "STOP"}


def _redact(text: Any) -> str:
    """27 Dec 2026 (Phase B: the CVV is saved with the card): journal text passes activity_log.redact before it is
    written (no card number, CVV, OTP, password; phones/emails masked). Never the raw text if redaction fails."""
    try:
        import activity_log
        return activity_log.redact(str(text))
    except Exception:  # noqa: BLE001
        return "[redaction failed; line dropped]"


# 27 Dec 2026 (Phase B): a failure screenshot taken on a payment / card / bank / OTP / UPI screen can show the card
# number or CVV the app just filled. It is still kept on this laptop (Account Setup evidence), but named
# "<time>_<store>_failure-payment_p<profile>.png" and recorded with "payment_step": true, and log_bundle never packs it.
PAYMENT_PAGES = {"payment", "payment_failed", "bank_otp", "upi_qr", "save_card_sheet", "off_store", "store_otp",
                 "flipkart_pay_refusal", "flipkart_payment_retry"}
PAYMENT_SHOT_MARK = "failure-payment"
_PAYMENT_WORDS = re.compile(r"(?i)\b(cards?|cvv|cvc|csc|security code|expiry|payments?|pay|paying|bank|net ?banking|otp|"
                            r"one[- ]time|upi|qr|3-?d ?secure|juspay|razorpay|payu|billdesk|emi)\b")
_PAYMENT_URL = re.compile(r"(?i)pay|juspay|razorpay|billdesk|ccavenue|3ds|acs|otp|secure|bank|upi|/emi")


def payment_step(page: str = "", url: str = "", *texts: Any) -> bool:
    """True when the screen is (or may be) a payment / card / bank / OTP / UPI step. Leans to True when unsure."""
    if str(page or "") in PAYMENT_PAGES:
        return True
    if url and _PAYMENT_URL.search(str(url)):
        return True
    return any(_PAYMENT_WORDS.search(str(t or "")) for t in texts)


def _root() -> Path:
    return app_paths.env_path("SALEFOX_JOURNAL_DIR", "logs", "journal")


def _evidence_dir() -> Path:
    return app_paths.evidence_day_dir()


def _store(engine) -> str:
    return str(getattr(engine, "brand", "") or "store").lower().replace(" digital", "").replace(" ", "")


def begin(engine) -> None:
    """A new run: its own journal file."""
    try:
        acc = (getattr(engine, "state", {}) or {}).get("account") or (getattr(engine, "run_context", {}) or {}).get("account") or "?"
        day = _root() / time.strftime("%Y-%m-%d")
        day.mkdir(parents=True, exist_ok=True)
        engine._journal_path = str(day / f"{_store(engine)}_{time.strftime('%H%M%S')}_p{acc}.jsonl")
        engine._journal_steps = []
    except Exception:  # noqa: BLE001
        engine._journal_path = None


def _write(engine, entry: Dict[str, Any]) -> None:
    path = getattr(engine, "_journal_path", None)
    if not path:
        return
    try:
        with _lock, open(path, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(entry, ensure_ascii=False) + "\n")
    except Exception:  # noqa: BLE001
        pass


def record(engine, level: str, message: str) -> None:
    """Called from engine.log for every line."""
    try:
        if level == "START" or not getattr(engine, "_journal_path", None):
            begin(engine)
        if level not in _STEP_LEVELS and not str(message).startswith(("Healed", "Where it stopped")):
            return  # 18 Dec 2026: self-heal lines are logged at INFO and were never journaled (daily report saw 0)
        entry = {"t": datetime.now().strftime("%H:%M:%S"), "level": level, "msg": _redact(message)[:400],
                 "step": (getattr(engine, "state", {}) or {}).get("current_step")}
        # 18 Dec 2026 (phase 2.4): at the checkout's milestones, also record which page the app really sees, so the
        # health analytics can compare 'expected' (the step's words) with 'seen' (the page model).
        if level == "HANDOFF" or str(message).startswith(("Arrived on", "Advanced from", "Clicked 'Buy Now'", "Submitted the")):
            try:
                driver = getattr(engine, "driver", None)
                if driver is not None:
                    import page_model
                    seen = page_model.classify(getattr(engine, "brand", ""), page_model.snapshot(driver))
                    entry["seen_page"] = seen.get("page")
                    entry["seen_url"] = str(seen.get("url") or "")[:120]
            except Exception:  # noqa: BLE001
                pass
        steps = getattr(engine, "_journal_steps", None)
        if isinstance(steps, list):
            steps.append(entry)
            del steps[:-30]
        _write(engine, entry)
    except Exception:  # noqa: BLE001
        pass


def last_step(engine) -> str:
    for entry in reversed(getattr(engine, "_journal_steps", None) or []):
        if entry.get("level") in ("ACTION", "SUCCESS", "HANDOFF"):
            return entry.get("msg", "")
    return ""


def _short(url: str) -> str:
    try:
        u = urlparse(url)
        path = re.sub(r"/[A-Za-z0-9_-]{25,}", "/…", u.path or "/")
        return f"{(u.hostname or '').replace('www.', '')}{path[:60]}"
    except Exception:  # noqa: BLE001
        return url[:70]


def on_failure(engine, driver, message: str) -> Dict[str, Any]:
    """What the app saw when it failed. Returns {page, url, where, last_step, screenshot, buttons}."""
    info: Dict[str, Any] = {"page": "unknown", "url": "", "where": "", "last_step": last_step(engine), "screenshot": ""}
    try:
        if driver is not None:
            import page_model
            seen = page_model.where_am_i(driver, getattr(engine, "brand", ""))
            info.update(page=seen.get("page", "unknown"), url=seen.get("url", ""), reason=seen.get("reason", ""),
                        overlay=seen.get("overlay", ""), buttons=seen.get("buttons", [])[:15])
            info["payment_step"] = payment_step(info["page"], info["url"], message, info["last_step"],
                                                (getattr(engine, "state", {}) or {}).get("current_step"))
            try:
                folder = _evidence_dir()
                folder.mkdir(parents=True, exist_ok=True)
                acc = (getattr(engine, "state", {}) or {}).get("account") or "?"
                kind = PAYMENT_SHOT_MARK if info["payment_step"] else "failure"
                name = f"{time.strftime('%H%M%S')}_{_store(engine)}_{kind}_p{acc}.png"
                driver.save_screenshot(str(folder / name))
                info["screenshot"] = name
            except Exception:  # noqa: BLE001
                pass
        page = str(info["page"]).replace("_", " ")
        info["where"] = (f"Stopped on the {page} page ({_short(info['url'])})" if info["url"] else f"Stopped ({page})") + \
                        (f" with a pop-up: '{info['overlay'][:60]}'" if info.get("overlay") else "") + \
                        (f" after: {info['last_step'][:120]}" if info["last_step"] else "")
        _write(engine, {"t": datetime.now().strftime("%H:%M:%S"), "level": "FAILURE", "msg": _redact(message)[:400], **{
            k: (_redact(v) if k in ("where", "last_step", "overlay", "reason") and isinstance(v, str) else v)
            for k, v in info.items() if k != "buttons"}, "buttons": info.get("buttons", [])})
    except Exception:  # noqa: BLE001
        pass
    return info


def recent(store: Optional[str] = None, days: int = 1, limit: int = 50) -> List[Dict[str, Any]]:
    """Failure records of the last `days` days (newest first), for the dashboard / daily report."""
    out: List[Dict[str, Any]] = []
    try:
        root = _root()
        for day in sorted(root.glob("*"), reverse=True)[:days]:
            for f in sorted(day.glob("*.jsonl"), reverse=True):
                if store and not f.name.startswith(store):
                    continue
                for line in f.read_text(encoding="utf-8").splitlines():
                    try:
                        e = json.loads(line)
                    except ValueError:
                        continue
                    if e.get("level") == "FAILURE":
                        out.append({"run": f.name, **e})
                if len(out) >= limit:
                    return out[:limit]
    except Exception:  # noqa: BLE001
        pass
    return out[:limit]
