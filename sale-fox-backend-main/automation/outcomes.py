"""One outcome per order run (18 Dec 2026, Phase 0 'reason codes'; research D (b), A).

Every Orders row and every bulk result carries four fields, worked out from the run's own message (the text the app
already writes: `details` / the bulk unit's detail) and the row's status:

- error_code   one of CODES below ('confirmed', 'insufficient_balance', 'signed_out', ...)
- money_state  not_paid | paid | pending | refund_due | unknown
- store_words  the store's / bank's own words quoted in the message ('' when the message quotes none)
- next_action  one short line for the person ('Use another card', 'Sign in profile 3 on Croma', ...)

classify() is a fixed, ordered regex table (no guessing beyond the message's own words). Patterns come from the real
messages in the run journals of 18 Dec 2026 and the messages the code writes (upi_watch, payment_systems,
unified_automation.handle_pipeline_error, bulk_fill). The first matching rule wins.
"""
from __future__ import annotations

import re
from datetime import datetime
from typing import Any, Dict, Optional

# code -> (category, plain label). category: done | test | user | bank | store | account | our_side | unknown
CODES: Dict[str, tuple] = {
    "confirmed": ("done", "Order placed"),
    "order_cancelled": ("done", "Placed, then cancelled"),
    "rehearsed": ("test", "Test only: reached the last step, nothing ordered"),
    "user_stopped": ("user", "Stopped by the person"),
    "payment_pending": ("bank", "Payment pending at the bank / store"),
    "insufficient_balance": ("bank", "Bank refused: insufficient balance"),
    "bank_declined": ("bank", "Bank declined the payment"),
    "card_not_enabled_online": ("bank", "Card not enabled for online payments"),
    "otp_wrong": ("bank", "Bank OTP was wrong"),
    "otp_expired": ("bank", "Bank OTP expired"),
    "otp_not_received": ("bank", "No OTP typed in time"),
    "bank_down": ("bank", "Bank not responding"),
    "upi_expired": ("bank", "UPI request / QR expired"),
    "upi_pin": ("bank", "Wrong UPI PIN"),
    "upi_limit": ("store", "Over the UPI limit (₹1,00,000)"),
    "store_refused_stock": ("store", "Out of stock / unavailable"),
    "not_deliverable": ("store", "Not deliverable to this address"),
    "quantity_limit": ("store", "Store's quantity limit per order"),
    "cod_unavailable": ("store", "Cash on Delivery not offered"),
    "gst_not_accepted": ("store", "GST invoice not possible here"),
    "signed_out": ("account", "Profile signed out"),
    "no_address": ("account", "Delivery address missing on the profile"),
    "no_email": ("account", "Email missing on the profile"),
    "card_not_saved": ("account", "Card not saved / not accepted on the store"),
    "store_not_answering": ("store", "Store not answering"),
    "page_changed": ("our_side", "App-side: the store page changed or a step failed"),
    "unknown": ("unknown", "Not known"),
}

MONEY_STATES = ("not_paid", "paid", "pending", "refund_due", "unknown")
OUTCOME_FIELDS = ("error_code", "money_state", "store_words", "next_action")

# outcomes after which the CARD is the problem: bulk stops using that card for the rest of the batch
CARD_STOP_CODES = frozenset({"insufficient_balance", "bank_declined", "card_not_enabled_online"})
CARD_METHODS = frozenset({"cards", "card", "credit_debit", "emi", "debit", "credit"})
PREPAID_METHODS = CARD_METHODS | {"upi", "netbanking", "net banking", "net_banking"}

STALE_PENDING_HOURS = 2.0
STALE_PENDING_ACTION = "Unpaid on the store: cancel or let it lapse"
PENDING_STATUSES = ("Payment pending", "Awaiting bank login", "Awaiting UPI payment", "Awaiting confirmation")

_STORE_NAMES = {"amazon": "Amazon", "flipkart": "Flipkart", "jiomart": "JioMart", "croma": "Croma",
                "reliance": "Reliance Digital", "reliancedigital": "Reliance Digital", "reliance digital": "Reliance Digital"}

_I = re.I

# (code, pattern) in priority order. Text = status_title + details (the part before ' | ', where the app appends 'Where
# it stopped').
RULES = [
    # tests that reached their final step (bulk/single rehearsal, card-form check)
    ("rehearsed", re.compile(r"rehearsal (?:finished|passed|done)|^rehearsal:|rehearsal: profile \d+ reached|"
                             r"card check passed|card check: profile", _I)),
    # bank's own refusals (after Pay / OTP)
    ("insufficient_balance", re.compile(r"insufficient (?:balance|funds)|not enough (?:balance|funds)|low balance|"
                                        r"\bnsf\b", _I)),
    ("card_not_enabled_online", re.compile(r"not enabled for (?:online|e-?commerce|internet)|(?:online|e-?commerce|internet) "
                                           r"(?:transactions?|usage|payments?) (?:is |are )?(?:not enabled|disabled|blocked)|"
                                           r"card_disabled_for_online", _I)),
    ("upi_pin", re.compile(r"(?:incorrect|wrong|invalid) (?:upi )?pin\b|upi pin (?:is )?(?:incorrect|wrong|invalid)|"
                           r"pin tries exceeded", _I)),
    ("otp_expired", re.compile(r"(?:otp|one[- ]time password)(?:\s+\w+){0,3}?\s+(?:has |is |was )?expired|"
                               r"expired (?:otp|one[- ]time password)", _I)),
    ("otp_wrong", re.compile(r"(?:invalid|incorrect|wrong|mismatch(?:ed)?)\s*(?:otp|one[- ]time password)|"
                             r"(?:otp|one[- ]time password)(?:\s+\w+){0,3}?\s+(?:is |was )?(?:invalid|incorrect|wrong|not valid)|"
                             r"bank refused the otp|attempts?\s*(?:left|remaining)\s*:?\s*\d", _I)),
    ("upi_limit", re.compile(r"upi cannot be used for payments over|1,00,000|₹\s?1 lakh|no upi option for this order|"
                             r"upi not offered|upi (?:transaction |daily )?limit", _I)),
    ("upi_expired", re.compile(r"qr(?: code)? (?:has )?expired|collect request (?:has )?expired|"
                               r"upi payment not completed within|store's qr has expired", _I)),
    ("bank_down", re.compile(r"bank (?:server|site|page) (?:is )?(?:down|unavailable|not responding)|bank is down|"
                             r"bank_technical_error|technical (?:error|issue) at (?:the|your) bank|"
                             r"bank page (?:stopped|is not) responding|issuer (?:is )?unavailable", _I)),
    ("otp_not_received", re.compile(r"otp (?:was )?not received|did not (?:get|receive) (?:the |an )?otp|"
                                    r"not completed within \d+ min \(the bank page has timed out\)|no otp (?:was )?typed", _I)),
    ("payment_pending", re.compile(r"transaction is currently pending|payment (?:is )?pending|awaiting (?:bank|upi|card) "
                                   r"(?:otp|login|payment|approval)|awaiting your bank login|awaiting payment|"
                                   r"bank step (?:is )?not finished|waiting for the payment confirmation|awaiting authori[sz]ation|"
                                   r"type the bank otp", _I)),
    ("bank_declined", re.compile(r"bank did not approve|card (?:was )?declined|payment (?:was )?declined|transaction "
                                 r"(?:was )?declined|declined by (?:the |your )?bank|not accepted by your bank|"
                                 r"do not hono(?:u)?r|limit (?:has been )?exceeded|exceeds? (?:the |your )?(?:card |daily )?limit|"
                                 r"payment (?:has )?(?:failed|unsuccessful|not successful|not approved)|transaction failed|"
                                 r"there was a problem with your payment|unable to (?:process|authori[sz]e) (?:your|the) payment|"
                                 r"(?:upi|bank) payment not completed", _I)),
    # the store refused the item / address / quantity / method
    ("store_refused_stock", re.compile(r"out of stock|sold out|currently unavailable|notify me|refused the order at payment|"
                                       r"cancelled as per seller|seller policy|no longer available|"
                                       r"could not find the buy now / add to cart button", _I)),
    ("not_deliverable", re.compile(r"not deliverable|not serviceable|does not deliver|cannot be delivered|"
                                   r"unavailable for the selected pin|exact map location|set location|flipkart minutes", _I)),
    ("quantity_limit", re.compile(r"(?:kept|stopped) the quantity at|quantity limit|maximum (?:quantity|allowable)|"
                                  r"allows? (?:at most|only|up to) \d+|purchase limit|"
                                  r"quantity control that could be set and verified|units? per order|per customer", _I)),
    ("cod_unavailable", re.compile(r"cod not available|cash on delivery(?:\(cod\))? (?:is )?(?:not available|unavailable|"
                                   r"not offered)|no cash on delivery|did not (?:show|offer) (?:a )?cash on delivery|"
                                   r"unavailable for this payment|online payment only|needs an online advance|"
                                   r"advance (?:payment|online)", _I)),
    ("gst_not_accepted", re.compile(r"\bGST(?:IN)?\b[^.]{0,80}(?:not|no |did not|refused|needs|rejected|eligible)|"
                                    r"(?:no|not|did not accept|refused)[^.]{0,40}\bGST(?:IN)?\b|gst invoice form", _I)),
    # 27 Dec 2026 (H9 F4): 'is not saved on this' alone also caught ADDRESS errors (vivo / Mi 'The chosen address is not
    # saved on this vivo account'); anchored to the card like bulk_fill.CARD_NOT_SAVED
    ("card_not_saved", re.compile(r"card ending (?:in )?\d{4} is not saved on this|could not enter the cvv|did not add the card|"
                                  r"did not open the bank page for the card ending|use this payment method stayed unavailable|"
                                  r"add-card popup|billing address, but use this address was not accepted", _I)),
    # the profile itself is not ready
    ("signed_out", re.compile(r"did not show its otp screen|is not logged in|not signed in|signed out|log in once|"
                              r"sign-in did not complete|login box was not found|login field did not accept|"
                              r"login not done|asks? to (?:log|sign) in", _I)),
    ("no_email", re.compile(r"asks for an email|needs an email|no (?:contact )?email|set this profile's email|"
                            r"email (?:is )?(?:missing|not set)", _I)),
    ("no_address", re.compile(r"does not show the chosen address|no saved (?:delivery )?address|no default address|"
                              r"\baddress\b[^.]{0,80}?\bis not saved on this|"
                              r"delivery address could not be set|add-address form|address (?:is )?(?:missing|not set)|"
                              r"could not be switched to|order review does not show the chosen address", _I)),
    ("store_not_answering", re.compile(r"not answering|grey placeholders|cart page did not finish loading|"
                                       r"network problem|could not be reached|stopped responding|err_name_not_resolved", _I)),
    # Stop (a Chrome that died mid-run was once saved as 'Automation stopped. HTTPConnectionPool...': app side)
    ("page_changed", re.compile(r"httpconnectionpool|max retries exceeded|window was closed or lost|chrome not reachable", _I)),
    ("user_stopped", re.compile(r"automation stopped|stopped by (?:the )?user|stop pressed|stopped watching the payment|"
                                r"cancelled by user|was not approved, so the run stopped|nothing was submitted\.$", _I)),
    ("page_changed", re.compile(r"page changed|redrew|stale element|not found|could not (?:find|empty|complete|enter|set|"
                                r"open|click|be found)|did not (?:open|show|expose|accept|lead|reach|take|load)|"
                                r"was not clicked|javascript error|no '?[\w /]+'? (?:button|option|control)|"
                                r"shows no|not on the page|failed to|unexpected", _I)),
]

_NOTHING_PAID_RE = re.compile(r"nothing (?:was |is )?(?:ordered|paid|submitted|placed|charged)|no order was placed|"
                              r"stopped before payment|before payment|checkout was stopped", _I)
_CONDITIONAL_DEBIT_RE = re.compile(r"\bif (?:any )?(?:money|amount|the amount)\b[^.]{0,30}\b(?:is |was |gets )?"
                                   r"(?:debited|deducted)", _I)
_REFUND_RE = re.compile(r"refund|revers(?:ed|al)|money (?:was |may be )?(?:debited|deducted)", _I)
# the store's / bank's own words: "says 'x'", "saying 'x'", "says: 'x'", "shows 'x'"
_WORDS_RE = re.compile(r"\b(?:says?|saying|said|showed|shows|answered|reads?)\s*:?\s*(?:[a-z ]{0,24}?\s)?['\"‘“]"
                       r"([^'\"’”]{3,220})['\"’”]", _I)

_PRE_PAY_CODES = {"store_refused_stock", "not_deliverable", "quantity_limit", "cod_unavailable", "gst_not_accepted",
                  "signed_out", "no_address", "no_email", "card_not_saved", "store_not_answering", "rehearsed",
                  "user_stopped", "upi_limit"}
_BANK_REFUSED_CODES = {"insufficient_balance", "bank_declined", "card_not_enabled_online", "otp_wrong", "otp_expired",
                       "otp_not_received", "upi_expired", "upi_pin"}


# 27 Dec 2026 (H9 F12): raw Selenium text ("Message: element not interactable\n  (Session info: chrome=...); For
# documentation on this error, please visit: https://www.selenium.dev/...") reached bulk rows and the order window.
# The person gets a plain sentence; the raw text stays in the app log only (logger.exception in the engine).
_RAW_BROWSER_RE = re.compile(r"\(Session info:|selenium\.dev/documentation|selenium\.common\.exceptions|"
                             r"^\s*Message:\s|\bStacktrace:\s*$", re.I | re.M)
_RAW_START_RE = re.compile(r"(?:selenium\.common\.exceptions\.\w+:\s*)?Message:\s|\(Session info:|Stacktrace:", re.I)


def raw_browser_error(text: Any) -> bool:
    """The text is (or carries) a raw Selenium / chromedriver error."""
    return bool(_RAW_BROWSER_RE.search(str(text or "")))


def plain_browser_error(text: Any, store: Any = "", nothing_ordered: bool = True) -> str:
    """A plain sentence for a raw Selenium error (other text is returned unchanged). `nothing_ordered`: add 'Nothing was
    ordered; start again.' (only where the caller knows no final button was pressed; the engine's after-press rule
    removes it again when one was)."""
    raw = str(text or "")
    if not raw_browser_error(raw):
        return raw
    lowered = raw.lower()
    name = store_name(store)
    if any(k in lowered for k in ("not interactable", "click intercepted", "not clickable", "element is not attached")):
        what = "a button or box on the page could not be used (it was hidden or covered by something else)"
    elif "no such element" in lowered or "unable to locate element" in lowered:
        what = "a button or box the app expected was missing from the page"
    elif "invalid element state" in lowered:
        what = "a box on the page would not accept typing"
    elif "javascript error" in lowered:
        what = "the page's own script answered with an error"
    else:
        what = "the browser reported an unexpected problem on the page"
    m = _RAW_START_RE.search(raw)
    prefix = raw[:m.start()].strip().rstrip(":;,- ") if m else ""
    page = f"The {name} page" if name != "the store" else "The store's page"
    plain = f"{prefix}: {what}." if prefix and not raw_browser_error(prefix) else f"{page} did not respond as expected: {what}."
    if nothing_ordered and "nothing was ordered" not in plain.lower():
        plain += " Nothing was ordered; start again."
    return plain


def store_name(store: Any) -> str:
    text = str(store or "").strip()
    return _STORE_NAMES.get(text.lower(), text) or "the store"


def store_words(message: str) -> str:
    """The store's / bank's words quoted in the message ('' when none are quoted)."""
    found = [m.group(1).strip() for m in _WORDS_RE.finditer(str(message or ""))]
    return found[-1][:200] if found else ""


def _profile(account: Any) -> str:
    text = str(account or "").strip()
    return f"profile {text}" if text and text not in ("0", "None") else "the profile"


def _card(last4: Any) -> str:
    digits = re.sub(r"\D", "", str(last4 or ""))[-4:]
    return f" (not ••{digits})" if len(digits) == 4 else ""


def _next_action(code: str, money: str, store: str, account: Any, method: str, last4: Any, order_id: str) -> str:
    shop, who = store_name(store), _profile(account)
    if code == "confirmed":
        if method == "cod":
            return "Nothing to do: pay cash on delivery"
        return "Nothing to do"
    if code == "order_cancelled":
        return "Check the refund arrives" if money == "refund_due" else "Nothing to do"
    if code == "rehearsed":
        return "Nothing to do: test only, nothing ordered"
    if code == "user_stopped":
        return "Check the store's My Orders, then start again if needed" if money == "pending" else "Start again when ready"
    if code == "payment_pending":
        if money == "not_paid":
            return STALE_PENDING_ACTION if order_id else "Nothing was paid: start again if still needed"
        return "Do not pay again: wait for the store's answer"
    if code in ("insufficient_balance", "bank_declined"):
        if method in ("upi",):
            return "Pay again from the UPI app, or use a card"
        if method in ("netbanking", "net banking", "net_banking"):
            return "Use another bank or a card"
        return "Use another card" + _card(last4)
    if code == "card_not_enabled_online":
        return "Turn on online use in the bank app, or use another card"
    if code == "otp_wrong":
        return "Start again and type the new OTP exactly"
    if code == "otp_expired":
        return "Start again: a fresh OTP is needed"
    if code == "otp_not_received":
        return "Check the card owner's phone for the OTP, then start again"
    if code in ("bank_down", "store_not_answering"):
        return "Start again in a few minutes"
    if code == "upi_expired":
        return "Start again for a fresh QR"
    if code == "upi_pin":
        return "Pay again with the right UPI PIN"
    if code == "upi_limit":
        return "Pay by card, or split into orders under ₹1,00,000"
    if code == "store_refused_stock":
        return "Pick an in-stock product or colour"
    if code == "not_deliverable":
        return "Use another delivery address or profile"
    if code == "quantity_limit":
        return "Order fewer units per order"
    if code == "cod_unavailable":
        return "Pay by card or UPI instead"
    if code == "gst_not_accepted":
        return "Use a profile that takes the GST invoice, or order without GST"
    if code == "card_not_saved":
        return f"Save the card on {who} on {shop}, or use another card"
    if code == "signed_out":
        return f"Sign in {who} on {shop}"
    if code == "no_address":
        return f"Check the delivery address on {who} on {shop}"
    if code == "no_email":
        return f"Add an email for {who} in Account Setup"
    if code == "page_changed":
        return "Start again; report it if it repeats"
    return "Start again when ready" if money == "not_paid" else "Check the store's My Orders"


def _money(code: str, text: str, status: str, method: str) -> str:
    prepaid = method in PREPAID_METHODS
    if code == "confirmed":
        if method == "cod" or re.search(r"\bcod\b|cash on delivery", text, _I):
            return "not_paid"
        return "paid" if prepaid or re.search(r"\bpaid\b|payment received", text, _I) else "unknown"
    if code == "order_cancelled":
        if method == "cod" or re.search(r"\bcod\b|nothing was paid|no refund is due", text, _I):
            return "not_paid"
        return "refund_due" if prepaid or _REFUND_RE.search(text) else "unknown"
    # 24 Dec 2026 (Samsung): "Your payment has failed! ... If any money is deducted, it will be refunded within 7-10
    # business days" is the store's standard note, not a debit: a conditional 'if any money is deducted' is not a refund
    if (_REFUND_RE.search(text) and re.search(r"debited|deducted", text, _I)
            and not _CONDITIONAL_DEBIT_RE.search(text)):
        return "refund_due"
    if code in ("payment_pending", "user_stopped") and status in PENDING_STATUSES:
        return "not_paid" if _NOTHING_PAID_RE.search(text) and code == "payment_pending" else "pending"
    if _NOTHING_PAID_RE.search(text) or status == "Not placed":
        return "not_paid"
    if code == "payment_pending":
        return "pending"
    if code in _PRE_PAY_CODES or code in _BANK_REFUSED_CODES or code == "rehearsed":
        return "not_paid"
    return "unknown"


def classify(message: Any, store: Any = "", *, status: str = "", status_title: str = "", account: Any = "",
             payment_method: str = "", card_last4: Any = "", order_id: str = "") -> Dict[str, str]:
    """{error_code, money_state, store_words, next_action} (+ category, label) for one run outcome. Never raises."""
    try:
        details = str(message or "")
        head = details.split(" | ")[0]  # the app appends ' | Where it stopped: ...' (page / URL text)
        status = str(status or "").strip()
        title = str(status_title or "").strip()
        method = str(payment_method or "").strip().lower()
        text = f"{title}. {head}" if title and title.lower() not in head.lower() else head
        code = ""
        if status == "Confirmed":
            code = "confirmed"
        elif status == "Cancelled":
            code = "order_cancelled"
        elif status in ("Rehearsed", "Card check passed"):
            code = "rehearsed"
        # the run's own message first; the title only when the message says nothing known (a title such as 'Awaiting
        # bank OTP' can be left over from an earlier step of the same row)
        for part in ((head, title) if not code else ()):
            for rule_code, pattern in RULES:
                if part and pattern.search(part):
                    code = rule_code
                    break
            if code:
                break
        if not code:
            if status == "Stopped":
                code = "user_stopped"
            elif status in PENDING_STATUSES:
                code = "payment_pending"
            elif status == "COD not available":
                code = "cod_unavailable"
            else:
                code = "unknown"
        if code == "user_stopped" and status in PENDING_STATUSES:
            code = "payment_pending"  # Stop at the bank step: the row still waits for the store's answer
        money = _money(code, text, status, method)
        category, label = CODES.get(code, CODES["unknown"])
        return {"error_code": code, "money_state": money, "store_words": store_words(head),
                "next_action": _next_action(code, money, store, account, method, card_last4, str(order_id or "")),
                "category": category, "label": label}
    except Exception:  # noqa: BLE001  (a reason code must never break recording the order)
        return {"error_code": "unknown", "money_state": "unknown", "store_words": "", "next_action": "Check the store's My Orders",
                "category": "unknown", "label": CODES["unknown"][1]}


def classify_row(row: Dict[str, Any]) -> Dict[str, str]:
    """classify() for an Orders row (dict with status / status_title / details / store / account / ...)."""
    return classify(row.get("details"), row.get("store"), status=str(row.get("status") or ""),
                    status_title=str(row.get("status_title") or ""), account=row.get("account"),
                    payment_method=str(row.get("payment_method") or ""), card_last4=row.get("card_last4"),
                    order_id=str(row.get("order_id") or ""))


def _parse_time(value: Any) -> Optional[datetime]:
    text = str(value or "").strip()[:19]
    try:
        return datetime.strptime(text, "%Y-%m-%d %H:%M:%S")
    except ValueError:
        return None


def stale_pending(row: Dict[str, Any], now: Optional[datetime] = None, hours: float = STALE_PENDING_HOURS) -> bool:
    """A 'Payment pending' / 'Awaiting ...' row with no confirmation for more than `hours` (default 2 h)."""
    if str(row.get("status") or "") not in PENDING_STATUSES:
        return False
    at = _parse_time(row.get("updated_at") or row.get("recorded_at"))
    if at is None:
        return False
    return ((now or datetime.now()) - at).total_seconds() > hours * 3600


def view(row: Dict[str, Any], now: Optional[datetime] = None) -> Dict[str, str]:
    """The four outcome fields to show for a row: the stored ones (classified now when empty), with the 2-hour rule for
    stale pending payments applied at read time (time passes after the row was written)."""
    out = {k: str(row.get(k) or "") for k in OUTCOME_FIELDS}
    if not out["error_code"]:
        got = classify_row(row)
        out = {k: got[k] for k in OUTCOME_FIELDS}
    if out["money_state"] == "pending" and stale_pending(row, now):
        out["money_state"] = "not_paid"
        out["next_action"] = (STALE_PENDING_ACTION if row.get("order_id")
                              else "Not paid after 2 h and no order seen on the store: start again if still needed")
    return out


def card_refusal(detail: Any, payment_method: str = "cards") -> Optional[Dict[str, str]]:
    """The outcome when the CARD was refused (insufficient balance / declined / not enabled online), else None."""
    if str(payment_method or "cards").lower() not in CARD_METHODS:
        return None
    got = classify(detail, payment_method=str(payment_method or "cards"))
    return got if got["error_code"] in CARD_STOP_CODES else None
