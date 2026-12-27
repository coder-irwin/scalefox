"""Payment tests matrix (24 Dec 2026, owner spec 'Phase 5').

Platform x {UPI, Card, Net Banking} with a status that comes ONLY from runs the app has recorded:
- Orders rows (order_log: status / status_title / details / payment_method / error_code / money_state / store_words),
  plus the first status each row was recorded with (order_events 'recorded:<status>');
- the run journal of that run (run_journal: card entered, bank chosen, QR on screen, failure screenshot), matched by
  store + profile + time;
- the Test-only evidence screenshot of a bulk rehearsal (bulk_items.detail 'Evidence: <file>.png');
- the store engine's live state (status, run_context, state['upi'] = upi_watch: qr / kind / otp_state, final_pending).

Nothing is inferred from a click alone: e.g. a UPI hand-off is QR DETECTED only when a QR capture is recorded, a card
run is CARD DETAILS ACCEPTED only when the journal shows the card entered and the run then reached the final button
without the store showing an error. Card numbers, CVV, OTPs, PINs and passwords are masked in every text returned.

derive_matrix() is pure (fixture rows in, matrix out); build_report() gathers the recorded data and calls it.
"""
from __future__ import annotations

import json
import re
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional

# ------------------------------------------------------------------------------------------------ fixed vocabulary
PLATFORMS = [  # (key, label, group)
    ("samsung", "Samsung", "brand"), ("vivo", "vivo", "brand"), ("xiaomi", "Mi", "brand"), ("oppo", "OPPO", "brand"),
    ("apple", "Apple", "brand"),
    ("flipkart", "Flipkart", "marketplace"), ("amazon", "Amazon", "marketplace"), ("jiomart", "JioMart", "marketplace"),
    ("croma", "Croma", "marketplace"), ("reliance", "Reliance Digital", "marketplace"),
]
METHODS = [("upi", "UPI"), ("card", "Card"), ("netbanking", "Net Banking")]
# 24 Dec 2026 (owner): the UPI way of each store (payment_systems.UPI_MODES) as shown on the Payment tests page
UPI_MODE_LABELS = {"qr": "UPI: QR", "upi_id_required": "UPI: UPI ID required", "not_seen": "UPI: page not seen yet",
                   "not_offered": "UPI: not offered by the store"}

NOT_TESTED = "NOT TESTED"
INSPECTING = "INSPECTING"
CHECKOUT_READY = "CHECKOUT READY"
PAYMENT_PAGE_REACHED = "PAYMENT PAGE REACHED"
QR_DETECTED = "QR DETECTED"
CARD_FORM_REACHED = "CARD FORM REACHED"
CARD_DETAILS_ACCEPTED = "CARD DETAILS ACCEPTED"
BANK_SELECTION_REACHED = "BANK SELECTION REACHED"
BANK_LOGIN_PAGE_REACHED = "BANK LOGIN PAGE REACHED"
USER_AUTH_REQUIRED = "USER AUTHENTICATION REQUIRED"
BLOCKED = "BLOCKED"
FAILED = "FAILED"
VERIFIED = "VERIFIED"

# status -> (how far it got, the legend line). INSPECTING has no rank (a run in progress, not a result).
STATUSES: Dict[str, tuple] = {
    NOT_TESTED: (0, "No recorded run with this payment method (or the run stopped before any payment step)."),
    INSPECTING: (-1, "A run with this method is in progress now."),
    FAILED: (1, "The run failed; the store's / app's words are shown."),
    BLOCKED: (1, "The store refused, needs a signed-in account, or showed a security block."),
    CHECKOUT_READY: (2, "Reached the store's checkout / address step; no payment step yet."),
    CARD_FORM_REACHED: (3, "The store's card form was open (nothing accepted yet, or the store showed an error)."),
    BANK_SELECTION_REACHED: (3, "The store's Net Banking bank list was reached / a bank was chosen."),
    PAYMENT_PAGE_REACHED: (4, "The store's last page before the final button, with this method chosen (Test only "
                              "stops here: one click before ordering)."),
    CARD_DETAILS_ACCEPTED: (5, "The card was entered and the store showed no error; the run reached the final button."),
    QR_DETECTED: (6, "After the final button the store's UPI QR was captured (an order exists on the store)."),
    BANK_LOGIN_PAGE_REACHED: (6, "After the final button the bank's login page was reached (an order exists on the store)."),
    USER_AUTH_REQUIRED: (7, "The bank asks for the person's OTP / login (card OTP or Net Banking)."),
    VERIFIED: (8, "Paid and confirmed by the store (order ID recorded)."),
}

PENDING_STATUSES = ("Awaiting UPI payment", "Awaiting bank login", "Payment pending", "Awaiting confirmation")

# ------------------------------------------------------------------------------------------------ masking
_CARDLIKE_RE = re.compile(r"(?<![A-Za-z0-9])(?:\d[ -]?){11,18}\d(?![A-Za-z0-9])")
_AMAZON_ID_RE = re.compile(r"\d{3}-\d{7}-\d{7}")
_PHONE_RE = re.compile(r"(?<![A-Za-z0-9])(\d{2})\d{6}(\d{2})(?![A-Za-z0-9])")
_SECRET_NUM_RE = re.compile(r"\b(otp|cvv|cvc|upi pin|mpin|atm pin)\b([^0-9\n]{0,14}?)\d{3,8}\b", re.I)
_PASSWORD_RE = re.compile(r"\b(password|passcode|passwd)\b(\s*(?:is|was|:|=)\s*)\S+", re.I)


def _mask_number(m: "re.Match") -> str:
    raw = m.group(0)
    if _AMAZON_ID_RE.fullmatch(raw):
        return raw  # an Amazon order ID (3-7-7), not a card number
    digits = re.sub(r"\D", "", raw)
    return f"•••• {digits[-4:]}" if 12 <= len(digits) <= 19 else raw


def scrub(text: Any, limit: int = 0) -> str:
    """Text safe to show: 12-19 digit numbers -> '•••• 1234', phone numbers -> '98******10', the digits after OTP /
    CVV / PIN and anything after 'password:' -> '••••'."""
    out = "" if text is None else str(text)
    out = _CARDLIKE_RE.sub(_mask_number, out)
    out = _PHONE_RE.sub(r"\1******\2", out)
    out = _SECRET_NUM_RE.sub(r"\1\2••••", out)
    out = _PASSWORD_RE.sub(r"\1\2••••", out)
    if limit and len(out) > limit:
        out = out[: limit - 1] + "…"
    return out


def card_label(last4: Any) -> str:
    digits = re.sub(r"\D", "", str(last4 or ""))
    return f"•••• {digits[-4:]}" if len(digits) >= 4 else ""


# ------------------------------------------------------------------------------------------------ row helpers
def store_key(store: Any) -> str:
    key = str(store or "").strip().lower().replace(" digital", "").replace(" ", "")
    return {"mi": "xiaomi", "xiaomimi": "xiaomi", "mi.com": "xiaomi", "reliancedigital": "reliance"}.get(key, key)


def method_key(payment_method: Any) -> str:
    m = str(payment_method or "").strip().lower().replace("-", "_")
    if m == "upi":
        return "upi"
    if m in ("cards", "card", "credit_debit", "debit", "credit", "debit_card", "credit_card"):
        return "card"
    if m in ("netbanking", "net banking", "net_banking"):
        return "netbanking"
    return ""  # cod / emi / '' (a run without a chosen payment method)


def _text(row: Dict[str, Any]) -> str:
    return f"{row.get('status_title') or ''} {row.get('details') or ''}"


# "<store> says: '...'", "shows an error on its card form: '...'": the quoted words (a quote opens after a space / colon)
_SAYS_RE = re.compile(r"\b(?:says?|said|shows?|showed)\b[^'\"‘“\n]{0,40}?(?<=[\s:(])['\"‘“]([^'\"’”]{3,220})['\"’”]", re.I)
_REACHED_RE = re.compile(r"reached '([^']{1,120})'")
_SERVICE_RE = re.compile(r"Test checkout \(brand store\) stopped at '([a-z_]+)' with ([A-Z_]+)")
_WHERE_RE = re.compile(r"\|\s*(Stopped (?:on|\().*)$")

# 'the run is blocked' (store refused / needs an account / security block); checked after the bank's own refusals
_BLOCKED_RE = re.compile(r"NEEDS_ACCOUNT|STORE_REFUSED|needs a signed-in account|\brefused at '|device environment not "
                         r"secure|security (?:check|block|verification)|access denied|captcha|refuses logins|bot check|"
                         r"unusual (?:traffic|activity)|not signed in|signed out|is not logged in", re.I)
_BLOCKED_CODES = {"signed_out", "store_refused_stock", "not_deliverable", "quantity_limit", "upi_limit",
                  "gst_not_accepted", "cod_unavailable", "no_address", "no_email"}
_BANK_CODES = {"insufficient_balance", "bank_declined", "card_not_enabled_online", "otp_wrong", "otp_expired",
               "otp_not_received", "bank_down", "upi_pin"}
_CARD_FORM_ERROR_RE = re.compile(r"shows an error on its card form", re.I)
# a QR capture is recorded (never the title alone: 'UPI QR shown - awaiting payment' is written before the QR is found)
_QR_PROOF_RE = re.compile(r"QR shown, not paid|shows a UPI QR|\bscan the QR(?: to pay \S+)? with any UPI app|"
                          r"UPI QR is on screen", re.I)
_QR_MISSING_RE = re.compile(r"QR was not found|no QR was found|No UPI QR on the store's page", re.I)


def _words(row: Dict[str, Any]) -> str:
    """The store's / bank's own words for this run ('' when the row quotes none)."""
    said = str(row.get("store_words") or "").strip()
    if not said:
        found = _SAYS_RE.findall(str(row.get("details") or ""))
        said = found[-1].strip() if found else ""
    return scrub(said, 240)


def classify_run(row: Dict[str, Any], evidence: Optional[Dict[str, Any]] = None,
                 live_upi: Optional[Dict[str, Any]] = None) -> Dict[str, str]:
    """One recorded run -> {'status', 'last_step', 'note'}. `evidence` = journal facts of that run (card_entered,
    card_error, bank_chosen, qr_on_screen, checkout_reached, last_step); `live_upi` = the engine's state['upi'] when
    this row is the run the engine is still watching."""
    ev = evidence or {}
    method = method_key(row.get("payment_method"))
    status = str(row.get("status") or "").strip()
    first = str(row.get("first_status") or "").strip()
    text = _text(row)
    details = str(row.get("details") or "")
    code = str(row.get("error_code") or "")
    reached = _REACHED_RE.search(details)
    where = _WHERE_RE.search(details)
    service = _SERVICE_RE.search(details)
    last_step = (reached.group(1) if reached else "") or (where.group(1) if where else "") or \
                (f"stopped at '{service.group(1)}' ({service.group(2)})" if service else "") or str(ev.get("last_step") or "")

    def out(st: str, note: str = "") -> Dict[str, str]:
        return {"status": st, "last_step": scrub(last_step, 200), "note": note}

    # 1. paid and confirmed by the store
    if status == "Confirmed" and row.get("order_id") and method:
        return out(VERIFIED, "The store confirmed the order (order ID recorded).")
    if status in ("Cancelled", "Returned", "Refunded") and row.get("order_id") and method and (
            first == "Confirmed" or str(row.get("money_state") or "") in ("paid", "refund_due")):
        return out(VERIFIED, f"Paid and confirmed, later {status.lower()}.")

    # 2. Test only: the last page before the final button
    if status == "Rehearsed" or (service and service.group(2) == "FINAL_STEP"):
        if not method:
            return out(CHECKOUT_READY, "Test checkout reached the last page before payment; no payment method was chosen.")
        if method == "card" and ev.get("card_entered") and not ev.get("card_error") and not _CARD_FORM_ERROR_RE.search(text):
            return out(CARD_DETAILS_ACCEPTED, "Card entered, no error from the store; stopped one click before ordering.")
        return out(PAYMENT_PAGE_REACHED, "Test only: stopped one click before ordering; nothing was ordered.")
    if status == "Card check passed":
        return out(CARD_FORM_REACHED, "Card check: the store's card form opened; nothing was typed or ordered.")

    # 3. after the final button: the payment hand-off (still waiting, or ended unpaid afterwards)
    handed = status in PENDING_STATUSES or (first in PENDING_STATUSES and status in ("Not placed", "Failed",
                                                                                      "Cancelled", "Payment pending"))
    if handed and method:
        live = live_upi or {}
        if method == "upi":
            qr = bool(live.get("qr") or live.get("qr_at")) or bool(ev.get("qr_on_screen")) or (
                bool(_QR_PROOF_RE.search(details)) and not _QR_MISSING_RE.search(details))
            if qr:
                return out(QR_DETECTED, "The store's UPI QR was captured. Nobody pays it in a test.")
            return out(PAYMENT_PAGE_REACHED, "The final button was pressed and UPI handed over, but no QR capture is "
                                             "recorded for this run.")
        bank_otp = bool(live.get("otp_needed")) or str(live.get("otp_state") or "") in ("sending", "sent", "error")
        if method == "card":
            if bank_otp or re.search(r"awaiting card otp|type the bank otp", text, re.I) or status == "Awaiting bank login":
                return out(USER_AUTH_REQUIRED, "Card submitted; the bank asks for the card OTP (the person types it).")
            return out(CARD_DETAILS_ACCEPTED if ev.get("card_entered") else CARD_FORM_REACHED,
                       "Card step handed over; no bank page recorded.")
        if bank_otp:
            return out(USER_AUTH_REQUIRED, "The bank asks for the person's login / OTP.")
        if status == "Awaiting confirmation":
            return out(PAYMENT_PAGE_REACHED, "The final button was pressed; waiting for the store's confirmation.")
        return out(BANK_LOGIN_PAGE_REACHED, "Net Banking handed over to the bank's login page (the person logs in).")

    # 4. failures: the card form with the store's error, blocked, or failed
    if status in ("Failed", "Not placed", "Error", "COD not available") or status.startswith("Failed"):
        if method == "card" and (_CARD_FORM_ERROR_RE.search(text) or ev.get("card_error")):
            return out(CARD_FORM_REACHED, "The store's card form showed an error (its words are shown).")
        if code not in _BANK_CODES and (code in _BLOCKED_CODES or _BLOCKED_RE.search(text)):
            return out(BLOCKED, "The store refused / needs a signed-in account / blocked the run.")
        return out(FAILED, "")

    # 5. stopped by the person: only what the journal proves
    if status.startswith("Stopped"):
        if method == "card" and ev.get("card_entered"):
            return out(CARD_FORM_REACHED, "Stopped by the person after the card was entered.")
        if method == "netbanking" and ev.get("bank_chosen"):
            return out(BANK_SELECTION_REACHED, "Stopped by the person after the bank was chosen.")
        if ev.get("checkout_reached"):
            return out(CHECKOUT_READY, "Stopped by the person at checkout, before a payment step.")
        return out(NOT_TESTED, "Stopped by the person before any payment step.")
    return out(NOT_TESTED, f"Status '{status or '?'}' does not show a payment step.")


def _rank(status: str) -> int:
    return STATUSES.get(status, (0, ""))[0]


def _entry(row: Dict[str, Any], key: str, evidence: Dict[str, Any], live_upi: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    got = classify_run(row, evidence, live_upi)
    details = str(row.get("details") or "")
    return {
        "recorded_at": str(row.get("recorded_at") or "")[:19],
        "status": got["status"],
        "note": got["note"],
        "last_step": got["last_step"],
        "words": _words(row),                             # the store's / bank's own quoted words only
        "detail": scrub(details.split(" | ")[0], 240),    # the app's line for this run
        "profile": str(row.get("account") or ""),
        "payment_method": str(row.get("payment_method") or ""),
        "row_status": str(row.get("status") or ""),
        "status_title": scrub(row.get("status_title"), 120),
        "order_id": str(row.get("order_id") or ""),
        "error_code": str(row.get("error_code") or ""),
        "money_state": str(row.get("money_state") or ""),
        "card": card_label(row.get("card_last4")),
        "test_only": "test only" in _text(row).lower() or str(row.get("status") or "") == "Rehearsed",
        "live": bool(live_upi),
        "screenshot": str(evidence.get("screenshot") or ""),
        "log_tail": [scrub(x, 200) for x in (evidence.get("log_tail") or [])][-12:],
        "product_name": scrub(row.get("product_name"), 120),
        "product_url": str(row.get("product_url") or "") if str(row.get("product_url") or "").startswith("https://") else "",
        "row": {"store": str(row.get("store") or ""), "recorded_at": str(row.get("recorded_at") or ""),
                "row_id": row.get("row_id")},
    }


def _live_entry(key: str, live: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """A run in progress on this store (engine state), not recorded yet -> an INSPECTING entry for its method."""
    ctx = live.get("run_context") or {}
    if live.get("status") not in ("starting", "running", "awaiting_otp", "awaiting_confirmation") or ctx.get("recorded"):
        return None
    pending = live.get("final_pending") or {}
    step = (f"Waiting at the final button '{pending.get('label', '')}' (approval)" if pending
            else str(live.get("last_log") or ""))
    return {"recorded_at": str(live.get("started_at") or datetime.now().strftime("%Y-%m-%d %H:%M:%S"))[:19],
            "status": INSPECTING, "note": "Run in progress" + (" (Test only)" if ctx.get("rehearsal") else "") + ".",
            "last_step": scrub(step, 200), "words": "", "detail": "", "profile": str(ctx.get("account") or live.get("account") or ""),
            "payment_method": str(ctx.get("payment_method") or ""), "row_status": "", "status_title": "", "order_id": "",
            "error_code": "", "money_state": "", "card": "", "test_only": bool(ctx.get("rehearsal")), "live": True,
            "screenshot": "", "log_tail": [], "product_name": scrub(ctx.get("product_name"), 120),
            "product_url": "", "row": None}


def select_rows(rows: Iterable[Dict[str, Any]], n: int) -> Dict[tuple, List[Dict[str, Any]]]:
    """(platform, method) -> the newest n rows of that cell; method '' = runs with no payment method chosen."""
    keys = {k for k, _, _ in PLATFORMS}
    out: Dict[tuple, List[Dict[str, Any]]] = {}
    ordered = sorted(rows, key=lambda r: str(r.get("recorded_at") or ""), reverse=True)
    for r in ordered:
        k = store_key(r.get("store"))
        if k not in keys:
            continue
        m = method_key(r.get("payment_method"))
        if not m and str(r.get("payment_method") or "").strip():
            continue  # cod / emi: not one of the three payment tests
        bucket = out.setdefault((k, m), [])
        if len(bucket) < n:
            bucket.append(r)
    return out


def derive_matrix(rows: Iterable[Dict[str, Any]], *, n: int = 10, evidence: Optional[Dict[Any, Dict[str, Any]]] = None,
                  live: Optional[Dict[str, Dict[str, Any]]] = None, supported: Optional[Dict[str, List[str]]] = None,
                  generated_at: str = "", upi_modes: Optional[Dict[str, str]] = None) -> Dict[str, Any]:
    """Pure: the matrix from recorded rows. `evidence` is keyed by row_id (or recorded_at|store); `live` by platform key
    ({status, run_context, upi, final_pending, last_log, logs}); `supported` = the payment methods the app offers per
    platform (PAYMENT_METHODS_BY_PLATFORM); `upi_modes` = how each store's UPI step works (payment_systems.UPI_MODES:
    'qr' / 'upi_id_required' / 'not_seen'), shown per platform as 'UPI: QR' / 'UPI: UPI ID required'."""
    evidence = evidence or {}
    live = live or {}
    picked = select_rows(rows, max(1, int(n)))
    platforms = []
    for key, label, group in PLATFORMS:
        eng = live.get(key) or {}
        ctx = eng.get("run_context") or {}
        watching_row = str(ctx.get("recorded_at") or "") if ctx.get("recorded") else ""
        offered = [method_key(m) for m in (supported or {}).get(key, [])] if supported is not None else None

        def entries(m: str) -> List[Dict[str, Any]]:
            got = []
            for r in picked.get((key, m), []):
                ev = evidence.get(r.get("row_id")) or evidence.get(f"{r.get('recorded_at')}|{r.get('store')}") or {}
                upi = eng.get("upi") if (watching_row and str(r.get("recorded_at") or "") == watching_row) else None
                got.append(_entry(r, key, ev, upi))
            return got

        cells = {}
        last_product = None
        for m, m_label in METHODS + [("", "No method chosen")]:
            runs = entries(m)
            live_run = _live_entry(key, eng)
            if live_run and method_key(live_run["payment_method"]) == m:
                runs = [live_run] + runs[: max(0, int(n) - 1)]
            for r in runs:
                if r.get("product_url") and (last_product is None or r["recorded_at"] > last_product["at"]):
                    last_product = {"name": r["product_name"], "url": r["product_url"], "at": r["recorded_at"],
                                    "profile": r["profile"]}
            latest = runs[0] if runs else None
            best = max((r["status"] for r in runs if r["status"] != INSPECTING), key=_rank, default=NOT_TESTED)
            cells[m or "none"] = {
                "method": m or "none", "label": m_label,
                "offered": None if offered is None or not m else m in offered,
                "status": latest["status"] if latest else NOT_TESTED,
                "best_status": best,
                "last_run_at": latest["recorded_at"] if latest else "",
                "profile": latest["profile"] if latest else "",
                "words": latest["words"] if latest else "",
                "detail": latest["detail"] if latest else "",
                "last_step": latest["last_step"] if latest else "",
                "note": latest["note"] if latest else "",
                "row": latest["row"] if latest else None,
                "screenshot": next((r["screenshot"] for r in runs if r["screenshot"]), ""),
                "runs": runs,
            }
        platforms.append({
            "key": key, "label": label, "group": group, "cells": cells,
            "upi_mode": (upi_modes or {}).get(key, ""),
            "upi_mode_label": UPI_MODE_LABELS.get((upi_modes or {}).get(key, ""), ""),
            "last_product": {k: v for k, v in (last_product or {}).items() if k != "at"} or None,
            "engine": {"status": str(eng.get("status") or "idle"),
                       "logs": [scrub(x, 300) for x in (eng.get("logs") or [])][-40:]},
        })
    return {
        "generated_at": generated_at or datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "methods": [{"key": k, "label": v} for k, v in METHODS],
        "statuses": [{"status": s, "rank": r, "meaning": t} for s, (r, t) in STATUSES.items()],
        "history_per_cell": int(n),
        "platforms": platforms,
    }


# ------------------------------------------------------------------------------------------------ gathering
_CARD_ENTERED_RE = re.compile(r"Entered the (?:saved |selected )?card ending|Chose the (?:saved )?(?:[A-Za-z]+ )?card "
                              r"ending|Card ending in \d{4} filled|Entered the CVV for the card ending|CVV entered for the "
                              r"card ending|Chose the saved [A-Za-z]+ card ending", re.I)
_BANK_CHOSEN_RE = re.compile(r"Net Banking: .{1,80} (?:chosen|found)|Selected .{1,60} for Net Banking", re.I)
_CHECKOUT_RE = re.compile(r"reached the last page before payment|Arrived on .{0,40}(?:checkout|address|payment)|"
                          r"\bselect_address: OK|\bfinal_review: FINAL_STEP|payment step:", re.I)
_EVIDENCE_NAME_RE = re.compile(r"\d{6}_[a-z0-9-]+_[A-Za-z0-9_-]+\.png")


def _journal_root() -> Path:
    import run_journal
    return run_journal._root()


def _journal_index(days: Iterable[str]) -> Dict[tuple, List[tuple]]:
    """(day, store, profile) -> [(HHMMSS, path)] sorted, from data/journal/<day>/<store>_<HHMMSS>_p<N>.jsonl."""
    index: Dict[tuple, List[tuple]] = {}
    root = _journal_root()
    for day in set(days):
        folder = root / day
        if not folder.is_dir():
            continue
        for f in folder.glob("*.jsonl"):
            m = re.fullmatch(r"([a-z0-9]+)_(\d{6})_p([0-9?]+)\.jsonl", f.name)
            if m:
                index.setdefault((day, m.group(1), m.group(3)), []).append((m.group(2), f))
    for v in index.values():
        v.sort()
    return index


def journal_evidence(row: Dict[str, Any], index: Dict[tuple, List[tuple]], window_min: int = 45) -> Dict[str, Any]:
    """Facts from the journal of the run that wrote this row (the newest journal of the same store + profile that
    started before the row, at most `window_min` minutes earlier). {} when none matches."""
    stamp = str(row.get("recorded_at") or "")[:19]
    try:
        at = datetime.strptime(stamp, "%Y-%m-%d %H:%M:%S")
    except ValueError:
        return {}
    day, hms = stamp[:10], at.strftime("%H%M%S")
    earliest = (at - timedelta(minutes=window_min)).strftime("%H%M%S") if (at - timedelta(minutes=window_min)).date() == at.date() else "000000"
    files = [f for t, f in index.get((day, store_key(row.get("store")), str(row.get("account") or "")), [])
             if earliest <= t <= hms]
    if not files:
        return {}
    lines = []
    try:
        for raw in files[-1].read_text(encoding="utf-8").splitlines():
            try:
                e = json.loads(raw)
            except ValueError:
                continue
            if str(e.get("t") or "") <= at.strftime("%H:%M:%S"):
                lines.append(e)
    except OSError:
        return {}
    msgs = [str(e.get("msg") or "") for e in lines]
    fail = next((e for e in reversed(lines) if e.get("level") == "FAILURE"), None)
    shot = str((fail or {}).get("screenshot") or "")
    steps = [f"{e.get('t', '')} {e.get('level', '')}: {e.get('msg', '')}" for e in lines if e.get("level") != "FAILURE"]
    return {
        "journal": files[-1].name,
        "card_entered": any(_CARD_ENTERED_RE.search(m) for m in msgs),
        "card_error": any(_CARD_FORM_ERROR_RE.search(m) for m in msgs),
        "bank_chosen": any(_BANK_CHOSEN_RE.search(m) for m in msgs),
        "qr_on_screen": any(re.search(r"UPI QR is on screen", m) for m in msgs),
        "checkout_reached": any(_CHECKOUT_RE.search(m) for m in msgs),
        "last_step": next((m for m in reversed(msgs) if m), ""),
        "screenshot": shot if _EVIDENCE_NAME_RE.fullmatch(shot) else "",
        "log_tail": steps[-12:],
    }


def _first_statuses(conn, row_ids: List[int]) -> Dict[int, str]:
    out: Dict[int, str] = {}
    if not row_ids:
        return out
    marks = ",".join("?" * len(row_ids))
    for r in conn.execute(f"SELECT order_row, event FROM order_events WHERE event LIKE 'recorded:%' AND order_row IN "
                          f"({marks}) ORDER BY id", row_ids):
        out.setdefault(int(r["order_row"]), str(r["event"]).partition(":")[2])
    return out


def _rehearsal_shots(conn, batches: Dict[int, str]) -> Dict[int, str]:
    """row_id -> the Test-only evidence screenshot the bulk runner saved for that unit (bulk_items.detail)."""
    out: Dict[int, str] = {}
    for row_id, batch in batches.items():
        m = re.match(r"(B-[0-9a-f]+) (\d+)/\d+", batch or "")
        if not m:
            continue
        try:
            hit = conn.execute("SELECT detail FROM bulk_items WHERE job_id = ? AND idx = ?", (m.group(1), int(m.group(2)))).fetchone()
        except Exception:  # noqa: BLE001  (a database without the bulk tables)
            return out
        found = re.search(r"Evidence: (\S+\.png)", str(hit["detail"] or "") if hit is not None else "")
        if found and _EVIDENCE_NAME_RE.fullmatch(found.group(1)):
            out[row_id] = found.group(1)
    return out


def live_snapshot() -> Dict[str, Dict[str, Any]]:
    """The store engines' state right now (read under each engine's lock; nothing is changed)."""
    import unified_automation as ua
    out: Dict[str, Dict[str, Any]] = {}
    for key, _, _ in PLATFORMS:
        engine = ua.ENGINES.get(key)
        if engine is None:
            continue
        with engine.lock:
            st = engine.state
            ctx = dict(getattr(engine, "run_context", None) or {}) if isinstance(getattr(engine, "run_context", None), dict) else {}
            upi = dict(st.get("upi") or {}) if st.get("upi") else None
            logs = list(st.get("logs") or [])
            out[key] = {"status": st.get("status"), "account": st.get("account"),
                        "run_context": {k: ctx.get(k) for k in ("payment_method", "recorded", "recorded_at", "account",
                                                                 "rehearsal", "product_name")},
                        "upi": ({k: upi.get(k) for k in ("state", "kind", "qr_at", "otp_needed", "otp_state")}
                                | {"qr": bool(upi.get("qr"))}) if upi else None,
                        "final_pending": ({"label": (st.get("final_pending") or {}).get("label", "")}
                                          if st.get("final_pending") else None),
                        "last_log": logs[-1] if logs else "", "logs": logs[-40:]}
    return out


def build_report(n: int = 10) -> Dict[str, Any]:
    """Gather the recorded data (Orders rows, order events, run journals, bulk evidence, live engines) -> matrix."""
    import db
    from order_log import read_orders_full
    rows = read_orders_full()
    picked = [r for bucket in select_rows(rows, n).values() for r in bucket]
    ids = [int(r["row_id"]) for r in picked if r.get("row_id") is not None]
    with db.connection() as conn:
        first = _first_statuses(conn, ids)
        shots = _rehearsal_shots(conn, {int(r["row_id"]): str(r.get("batch") or "") for r in picked
                                        if r.get("row_id") is not None and r.get("batch")})
    index = _journal_index(str(r.get("recorded_at") or "")[:10] for r in picked)
    evidence: Dict[Any, Dict[str, Any]] = {}
    for r in picked:
        rid = r.get("row_id")
        if rid in first:
            r["first_status"] = first[rid]
        ev = journal_evidence(r, index)
        if rid in shots:
            ev["screenshot"] = shots[rid]
        evidence[rid] = ev
    try:
        from payment_systems import PAYMENT_METHODS_BY_PLATFORM
        supported = {k: list(v) for k, v in PAYMENT_METHODS_BY_PLATFORM.items()}
    except Exception:  # noqa: BLE001
        supported = None
    try:
        from payment_systems import UPI_MODES
        upi_modes = {k: UPI_MODES.get(k, "") for k, _, _ in PLATFORMS}
    except Exception:  # noqa: BLE001
        upi_modes = None
    try:
        live = live_snapshot()
    except Exception:  # noqa: BLE001
        live = {}
    return derive_matrix(picked, n=n, evidence=evidence, live=live, supported=supported, upi_modes=upi_modes)
