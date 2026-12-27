"""Final-step approval guard for checkout automation.

Every Selenium action (element.click(), JS clicks, CDP hardware mouse events, ActionChains, Enter key
on a button) goes through `driver.execute(command, params)`. While a checkout pipeline thread runs
inside `guarded(engine)`, this guard inspects each click-type command; if the target is a final
order/payment control ("Place Order", "Confirm Order", "Pay ₹…", "Verify and pay", ...), the
pipeline PAUSES with status `awaiting_confirmation` and the live view shows the final screen.

- POST /api/automation/<store>/approve-final  -> the click goes ahead and the run continues
  (COD confirm dialog, Order ID capture, order log) — every later final click in this run is allowed.
- POST /api/automation/<store>/stop           -> the run is cancelled; nothing is submitted.

Only the pipeline thread is guarded; the screen-capture thread and user-initiated requests are not.
Cart pages ("/cart", "/viewcart") are exempt: their "Place Order" button only opens checkout.
"""

from __future__ import annotations

import logging
import os
import re
import secrets
import threading
import time
from contextlib import contextmanager
from typing import Any, Optional

from selenium.webdriver.remote.command import Command

logger = logging.getLogger("ReviewGuard")

FINAL_RE = re.compile(
    r"\b(place\s+(your\s+)?order|confirm\s+(your\s+)?order|pay\s+now|pay\s*(₹|rs\.?|inr)\s*[\d,]|"
    r"complete\s+(your\s+)?(order|purchase|payment)|verify\s*(and|&)\s*pay|submit\s+order|proceed\s+to\s+pay\b|"
    r"buy\s+and\s+pay|show\s+qr\s+code|generate\s+qr\s+code|pay\s+with\s+(net\s*banking|upi|(credit\s+|debit\s+)?card)|"
    r"continue\s+to\s+(upi|net\s*banking|(credit\s+|debit\s+)?card)\s+payment|"  # 19 Dec: Apple review page's final button  # Amazon: "Pay with Net Banking"  # Flipkart desktop UPI: revealing the payment QR = the pay step
    # 27 Dec 2026 (edge-case review R2-2 / R1-2, P0): JioMart COD 'Make Payment', Flipkart 'Confirm & Pay', 'Pay 1,234'
    # (no currency sign), Flipkart's billing form 'Save & Pay' / 'Add Address & Pay', 'Place order and pay'
    r"make\s+(a\s+)?payment|confirm\s*(&|and)\s*pay|save\s*(&|and)\s*pay|add\s+address\s*(&|and)\s*pay|"
    r"place\s+order\s+(&|and)\s*pay|pay\s+\d[\d,]*(\.\d{1,2})?\b(?!\s*(emis?|months?|instal\w*|x)\b))",
    re.I,
)
# 27 Dec 2026 (edge-case review R2-2 / R1-2, P0): a store wording FINAL_RE does not know must not place an order with no
# approval. While the run is on a KNOWN payment page (URL below, or run_context["payment_phase"] set by a payment
# step), any click on a short control whose text holds pay / order / confirm (or 'continue / proceed to payment') is
# treated as final, unless it is an explicitly non-final control (choosing a method, 'Pay later', 'UPI', 'Change',
# 'Show Order Summary', 'Review Your Order', ...). Not used outside a payment page: 'Continue to payment' is Samsung's
# Delivery-step button and 'Proceed to payment' an address-step button on other stores; pausing there would mark the
# run approved before the real final press.
PAYMENT_PAGE_URL_RE = re.compile(
    r"/payments?(?:[/?#]|$)|/payselect|/checkout/p/[^/]+/pay(?:[/?#]|$)|payments\.jio\.com|jioonepay|juspay|"
    r"step=CHECKOUT_STEP_PAYMENT|[?&]_s=(?:Billing|Review)\b|/buy/payment|/order-review", re.I)
PHASE_FINAL_RE = re.compile(r"\b(?:continue|proceed)\s+to\s+pay(?:ment)?\b", re.I)
PHASE_TRIGGER_RE = re.compile(r"\b(?:pay|paying|order|confirm\w*)\b", re.I)
NONFINAL_RE = re.compile(
    r"pay\s*later|\bupi\b|\bqr\b|\bchange\b|\bedit\b|\bcancel|\bback\b|\bremove\b|\bapply\b|\bview\b|\bdetails?\b|"
    r"\bsummary\b|\breview\b|\bshow\b|\bhide\b|\bemis?\b|\bwallets?\b|net\s*banking|\bcards?\b|\bcod\b|"
    r"(?:cash|pay)\s+on\s+delivery|\boffers?\b|\bcoupons?\b|\bhelp\b|\bknow\s+more\b|\bterms\b|\bpolicy\b|"
    r"\btrack\b|\bmy\s+orders\b|\bgift|payment\s+(?:method|option|mode)s?\b", re.I)
PHASE_MAX_LABEL_CHARS = 60     # a longer text is a row / container, not one button
ELEMENT_KEY = "element-6066-11e4-a52e-4f735466cecf"  # W3C web element reference
# Only real cart pages are exempt (their "Place Order" just opens checkout): /cart, /viewcart, JioMart /cart/bag,
# Amazon /gp/cart/view.html. Deeper pages such as Reliance's /cart/order-review ("Pay Now") are final steps.
CART_URL_RE = re.compile(r"/(viewcart|cart)(/(bag|view\.html))?/?(\?|#|$)", re.I)
MAX_LABEL_CHARS = 150          # longer text = a container, not a button
APPROVAL_TIMEOUT_S = float(os.environ.get("AUTOMATION_APPROVAL_TIMEOUT_S", "900"))

_TEXT_JS = """
var el = arguments[0];
if (!el) return '';
var b = (el.closest && el.closest("button,a,[role='button'],input[type='submit'],input[type='button']")) || el;
var parts = [b.innerText || '', b.value || '', (b.getAttribute && b.getAttribute('aria-label')) || ''].map(function (x) { return x.trim(); });
var t = parts.filter(function (x, i) { return x && parts.indexOf(x) === i; }).join(' ');
if (!t.trim()) {
  // text-less overlay inputs (Amazon: <input class="a-button-input" aria-labelledby=…> over the visible label)
  var ids = (b.getAttribute && b.getAttribute('aria-labelledby')) || '';
  t = ids.split(/\\s+/).map(function (id) { var n = id && document.getElementById(id); return n ? n.innerText : ''; }).join(' ');
  var wrap = b.closest && b.closest('.a-button, .a-button-inner');
  if (!t.trim() && wrap) t = wrap.innerText || '';
}
return t.replace(/\\s+/g, ' ');
"""
_POINT_JS = "var e = document.elementFromPoint(arguments[0], arguments[1]); " + _TEXT_JS.replace(
    "var el = arguments[0];", "var el = e;")
_ACTIVE_JS = "var e = document.activeElement; " + _TEXT_JS.replace("var el = arguments[0];", "var el = e;")
_TOTAL_JS = r"""
var t = document.body ? document.body.innerText : '';
// the final amount first: Amazon shows "Total: ₹10,035" above "Order Total: ₹10,016" (free-shipping credit, 8 Dec 2026)
// 'to pay' before a bare 'total', and the bare 'total' only at the start of a line: JioMart lists "MRP Total ₹1,199"
// (struck-through price) above "Total ₹199" (9 Dec 2026)
// 16 Dec 2026 (JioMart card page, JioOnePay): only '₹199' and a 'Pay ₹199' button; the button is the amount charged,
// so a line that starts with 'Pay ₹…' is the last fallback
var labels = ['order total', 'grand total', 'total payable', 'amount payable', 'payable amount', 'to pay', 'total amount', '(?:^|\\n)\\s*total', '(?:^|\\n)\\s*pay(?= *(?:₹|rs))'];
for (var i = 0; i < labels.length; i++) {
  var m = t.match(new RegExp(labels[i] + '\\s*[:\\n\\s]*((₹|rs\\.?)\\s*[\\d,]+(\\.\\d+)?)', 'i'));
  if (m) return m[1];
}
return '';
"""

_local = threading.local()


def require_approval() -> bool:
    return os.environ.get("AUTOMATION_REQUIRE_FINAL_APPROVAL", "1").strip().lower() not in {"0", "false", "no", "off"}


@contextmanager
def guarded(engine):
    """Run a checkout pipeline with final-step approval (no-op when approval is switched off)."""
    previous = getattr(_local, "engine", None)
    previous_run = getattr(_local, "run_engine", None)
    _local.engine = engine if require_approval() else None
    _local.run_engine = engine   # also with approval off: final presses are still recorded (mark_final_press)
    engine.final_approved = False
    try:
        yield
    finally:
        _local.engine = previous
        _local.run_engine = previous_run


def install(driver) -> None:
    """Wrap driver.execute once. Safe to call on every launch/reuse."""
    if getattr(driver, "_review_guard_installed", False):
        return
    original = driver.execute

    def execute(command, params=None):
        engine = getattr(_local, "engine", None)
        run = getattr(_local, "run_engine", None)
        label = None
        if run is not None and not getattr(_local, "inspecting", False):
            must_pause = engine is not None and not engine.final_approved
            if must_pause or not _final_already_pressed(run):
                label = _final_label(driver, original, command, params or {}, run)
            if label and must_pause:
                _pause_for_approval(engine, driver, original, label)
        if not label:
            return original(command, params)
        try:
            return original(command, params)
        finally:
            mark_final_press(run, label)

    driver.execute = execute
    driver._review_guard_original = original
    driver._review_guard_installed = True


# 27 Dec 2026 (edge-case review R1-1 / C8, coordinator): every click on a final control in a guarded run is recorded in
# run_context["final_pressed"] (the base_payment.FINAL_PRESSED_KEY contract), also when the approval pause is switched
# off (AUTOMATION_REQUIRE_FINAL_APPROVAL=0, where final_approved stays False): after it no error says "Nothing was
# ordered" and bulk never retries the unit. Presses made by the payment systems record it too (note_final_press).
def _final_already_pressed(engine) -> bool:
    context = getattr(engine, "run_context", None)
    return isinstance(context, dict) and bool(context.get("final_pressed"))


def mark_final_press(engine, label: str = "") -> None:
    context = getattr(engine, "run_context", None)
    if isinstance(context, dict) and not context.get("final_pressed"):
        context["final_pressed"] = str(label or "final button")[:80] or True


def confirm_final(driver, label: str) -> None:
    """Pause for approval BEFORE a click that pays although its element carries no 'pay' wording. Seen 8 Dec 2026:
    Croma's net-banking bank tile ('HDFC') goes straight to the bank's login page and Croma records a
    'Payment Pending' order. No-op when approval is off or this run is already approved."""
    engine = getattr(_local, "engine", None)
    if engine is None or engine.final_approved:
        return
    _pause_for_approval(engine, driver, getattr(driver, "_review_guard_original", None) or driver.execute, label)


def _script(original, script: str, args: list) -> Any:
    _local.inspecting = True
    try:
        return original(Command.W3C_EXECUTE_SCRIPT, {"script": script, "args": args}).get("value")
    except Exception:
        return None
    finally:
        _local.inspecting = False


def _is_final(text: Any) -> Optional[str]:
    return _is_final_wording(text)


def _is_final_wording(text: Any) -> Optional[str]:
    text = str(text or "").strip()
    if not text or len(text) > MAX_LABEL_CHARS:
        return None
    match = FINAL_RE.search(text)
    return text if match else None


def _phase_final(text: Any, in_payment_phase) -> Optional[str]:
    """The payment-phase rule (see PAYMENT_PAGE_URL_RE): the label when it counts as final there, else None.
    in_payment_phase is only called when the wording could be final (it reads the page address)."""
    text = str(text or "").strip()
    if not text or len(text) > PHASE_MAX_LABEL_CHARS:
        return None
    if PHASE_FINAL_RE.search(text):
        pass
    elif not PHASE_TRIGGER_RE.search(text) or NONFINAL_RE.search(text):
        return None
    return text if in_payment_phase() else None


def _current_url(original) -> str:
    _local.inspecting = True
    try:
        return original(Command.GET_CURRENT_URL, {}).get("value") or ""
    except Exception:
        return ""
    finally:
        _local.inspecting = False


def in_payment_phase(engine, original) -> bool:
    """The run is on a known payment page, or a payment step said so (run_context['payment_phase'])."""
    context = getattr(engine, "run_context", None) or {}
    if isinstance(context, dict) and context.get("payment_phase"):
        return True
    return bool(PAYMENT_PAGE_URL_RE.search(_current_url(original)))


def enter_payment_phase(engine) -> None:
    """A payment step marks the run as on its payment page (stores whose payment URL is not in PAYMENT_PAGE_URL_RE)."""
    context = getattr(engine, "run_context", None)
    if isinstance(context, dict):
        context["payment_phase"] = True


def _on_cart_page(original) -> bool:
    _local.inspecting = True
    try:
        url = original(Command.GET_CURRENT_URL, {}).get("value") or ""
    except Exception:
        url = ""
    finally:
        _local.inspecting = False
    return bool(CART_URL_RE.search(url))


def _final_label(driver, original, command: str, params: dict, engine=None) -> Optional[str]:
    from selenium.webdriver.remote.webelement import WebElement

    phase = {}

    def payment_phase() -> bool:
        if "on" not in phase:
            phase["on"] = engine is not None and in_payment_phase(engine, original)
        return phase["on"]

    def _is_final(text):   # noqa: F811  (FINAL_RE wording, else the payment-phase rule)
        return _is_final_wording(text) or _phase_final(text, payment_phase)

    label = None
    if command == Command.CLICK_ELEMENT and params.get("id"):
        label = _is_final(_script(original, _TEXT_JS, [WebElement(driver, params["id"])]))
    elif command in (Command.W3C_EXECUTE_SCRIPT, Command.W3C_EXECUTE_SCRIPT_ASYNC, "executeScript", "executeAsyncScript"):
        script = str(params.get("script") or "")
        # 19 Dec 2026: a CALL that clicks / submits, not the bare word - Apple's read-only review reader carries the page
        # words 'By clicking ...' and 'Ready to place your order?' and was taken for a final click (paused / approved)
        if re.search(r"\.click\s*\(|\.submit\s*\(|requestSubmit\s*\(|dispatchEvent\s*\(", script, re.I):
            for arg in params.get("args") or []:
                if isinstance(arg, WebElement):
                    label = _is_final(_script(original, _TEXT_JS, [arg]))
                    if label:
                        break
            if not label and FINAL_RE.search(script):
                label = FINAL_RE.search(script).group(0)
    elif command == "executeCdpCommand":
        cmd, cdp = params.get("cmd"), params.get("params") or {}
        if cmd == "Input.dispatchMouseEvent" and cdp.get("type") == "mousePressed":
            label = _is_final(_script(original, _POINT_JS, [cdp.get("x", 0), cdp.get("y", 0)]))
        elif cmd == "Input.dispatchKeyEvent" and cdp.get("key") in ("Enter", " ") and cdp.get("type") in ("keyDown", "rawKeyDown"):
            label = _is_final(_script(original, _ACTIVE_JS, []))
    elif command == Command.W3C_ACTIONS:
        for source in params.get("actions") or []:
            steps = source.get("actions") or []
            if not any(step.get("type") == "pointerDown" for step in steps):
                continue
            for step in steps:
                origin = step.get("origin")
                if isinstance(origin, dict) and ELEMENT_KEY in origin:   # already-encoded element reference
                    origin = WebElement(driver, origin[ELEMENT_KEY])
                if isinstance(origin, WebElement):
                    label = _is_final(_script(original, _TEXT_JS, [origin]))
                elif step.get("type") == "pointerMove" and origin in (None, "viewport"):
                    label = _is_final(_script(original, _POINT_JS, [step.get("x", 0), step.get("y", 0)]))
                if label:
                    break
            if label:
                break
    elif command == Command.SEND_KEYS_TO_ELEMENT and params.get("id"):
        keys = "".join(params.get("value") or params.get("text") or "")
        if "" in keys or "" in keys:  # Enter / Return
            label = _is_final(_script(original, _TEXT_JS, [WebElement(driver, params["id"])]))
    if label and _on_cart_page(original):
        return None
    return label


def _rupees(text: str):
    digits = re.sub(r"[^\d.]", "", str(text or ""))
    try:
        return float(digits) if digits else None
    except ValueError:
        return None


def price_jump(expected_unit, quantity, total):
    """Warning text when the store's final total is far above the price seen in search
    (allowance: +15% and ₹150 for COD/platform/delivery fees). None when fine or unknown."""
    try:
        expected = float(expected_unit or 0) * max(1, int(quantity or 1))
    except (TypeError, ValueError):
        return None
    if not expected or total is None:
        return None
    if total > expected * 1.15 + 150:
        return (f"PRICE CHECK: the checkout total ₹{total:,.0f} is ₹{total - expected:,.0f} above the searched price "
                f"₹{expected:,.0f} (+{(total / expected - 1) * 100:.0f}%). The store's price at checkout differs from its listing.")
    # 10 Dec 2026: a Reliance order of 2 reached checkout as Qty 1 (₹339, not ₹678); a total far BELOW the plan is
    # just as wrong as one above it.
    if int(quantity or 1) > 1 and total < expected * 0.65:
        return (f"QUANTITY CHECK: the checkout total ₹{total:,.0f} is well below {int(quantity)} × ₹{float(expected_unit):,.0f} "
                f"(₹{expected:,.0f}); the store may have dropped units. Check the quantity before approving.")
    return None


_QTY_PATTERNS = (r"\bQty\s*:?\s*(\d{1,3})\b", r"\bQuantity\s*(?:is|:)\s*(\d{1,3})\b")


def checkout_quantities(text: str) -> set:
    """Quantities the checkout page states ("Qty: 1" Reliance, "Quantity is 1" Amazon). Pack sizes ("1 Unit") ignored."""
    found = set()
    for pattern in _QTY_PATTERNS:
        found.update(int(n) for n in re.findall(pattern, text or "", re.I))
    return found


def quantity_mismatch(text: str, quantity) -> Optional[str]:
    """Error text when the page states one quantity and it is not the one this order is for."""
    try:
        wanted = int(quantity or 1)
    except (TypeError, ValueError):
        return None
    found = checkout_quantities(text)
    if len(found) == 1 and wanted not in found:
        return (f"QUANTITY CHECK: the store's checkout shows quantity {found.pop()}, but this order is for {wanted}. "
                "Stopped before the final step; nothing was ordered.")
    return None


# 18 Dec 2026 (client flows #17, P0): the delivering-to block of a final page (Amazon "Delivering to …", Flipkart
# "Deliver to: …", Reliance "Delivering to …", Croma / JioMart "Delivery address …", older "Shipping address / Ship to").
# 27 Dec 2026 (edge-case review R3-2, P0): Apple's review page says "Delivers to:" and Samsung's payment step shows the
# address under "1. Contact Details" (up to its "Edit" / "2. Delivery Options"); neither matched, so the final-page
# address check never ran on Apple or Samsung.
_DELIVER_LABEL_RE = re.compile(r"(deliver(?:s|ing|y)?\s+(?:to|address|details)|shipping\s+(?:to|address)|ship\s+to|"
                               r"\b1\.\s*contact\s+details)\b\s*:?", re.I)
_NEXT_SECTION_RE = re.compile(r"^\s*(billing|payment|order\s+summary|price\s+details|items?\s+and\s+delivery|"
                              r"review\s+items|bill\s+to|pay\b|place\s+(?:your\s+)?order|(?:order\s+|grand\s+)?total\b|"
                              r"\d\.\s*delivery\s+options|contact\s+information|edit\s*$|change\s*$)",
                              re.I)
_NOT_HOUSE_RE = re.compile(r"(?:₹|\brs\.?|\binr)\s*[\d,]+(?:\.\d+)?|\b(?:\+?91[\s-]?)?[6-9]\d{9}\b", re.I)  # prices, phones
_PIN_RE = re.compile(r"\b[1-9]\d{5}\b")


def delivering_to_texts(text: str) -> list:
    """Each delivering-to block on the page (label + up to 6 lines / 260 characters after it) that carries a PIN."""
    text = str(text or "")
    out = []
    for m in _DELIVER_LABEL_RE.finditer(text):
        lines = []
        for i, line in enumerate(text[m.end():m.end() + 400].split("\n")):
            if i and not line.strip():
                continue   # 27 Dec 2026: Apple's review page puts an empty line between its address lines
            if i and _NEXT_SECTION_RE.search(line):
                break
            lines.append(line.strip())
            if len(lines) >= 6:
                break
        block = " ".join(" ".join(lines).split())[:260]
        if _PIN_RE.search(block):
            out.append(block)
    return out


def address_mismatch(text: str, chosen) -> Optional[str]:
    """Stop text when the final page delivers somewhere other than the address chosen for this order; None when it
    matches, nothing was chosen, or the page shows no readable delivering-to block (the store steps checked it before).
    A block with the chosen PIN but no house number (e.g. a header 'Deliver to 110001') proves nothing either way."""
    if not isinstance(chosen, dict) or not str(chosen.get("pincode") or "").strip():
        return None
    try:
        import delivery_addresses as da
    except ImportError:  # pragma: no cover - backend root not on the path
        return None
    blocks = delivering_to_texts(text)
    if not blocks or any(da.matches(chosen, b) for b in blocks):
        return None
    pin = str(chosen["pincode"]).strip()

    def conclusive(block: str) -> bool:
        if pin not in _PIN_RE.findall(block):
            return True  # another PIN: another address
        rest = _PIN_RE.sub(" ", _NOT_HOUSE_RE.sub(" ", block))
        return any(re.search(r"\d", w) for w in re.findall(r"[A-Za-z0-9/-]+", rest))  # a house number: a real address

    wrong = next((b for b in blocks if conclusive(b)), None)
    if wrong is None:
        return None
    label = str(chosen.get("label") or pin)
    return f"The final page delivers to '{wrong[:120]}', not the chosen '{label}'; nothing was paid."


METHOD_WORDS = {"upi": "UPI", "netbanking": "Net Banking", "cards": "Card", "card": "Card", "credit_debit": "Card"}


def auto_blockers(total_value, price_warning) -> list:
    """Why an order may NOT go on by itself (any payment method); empty = it goes on."""
    missing = []
    if total_value is None:
        missing.append("the final total could not be read")
    if price_warning:
        missing.append("the total is well above the searched price")
    return missing


def cod_auto_blockers(context: dict, total_value, price_warning) -> list:
    """Why a Cash on Delivery order may NOT place by itself (empty list = every detail checks out)."""
    missing = []
    if str(context.get("payment_method") or "").lower() != "cod":
        missing.append("the payment method is not Cash on Delivery")
    if total_value is None:
        missing.append("the final total could not be read")
    # 15 Dec 2026 (owner): no searched price (a single order typed by hand) no longer holds a COD order.
    if price_warning:
        missing.append("the total is well above the searched price")
    return missing


def _note_signed_in(engine) -> None:
    """15 Dec 2026: Flipkart 6/7/8 showed 'not signed in' (a check from 14 Dec) although they reached the final step on
    15 Dec, and the bulk screen refused them. Reaching a store's final step proves the profile is signed in."""
    try:
        import account_setup
        import unified_automation as ua
        key = next((k for k, v in ua.ENGINES.items() if v is engine), None)
        context = getattr(engine, "run_context", None) or {}
        if context.get("guest_checkout"):
            return   # 27 Dec 2026 (R3 P1-2): a guest checkout proves nothing about the profile's own sign-in
        account = context.get("account")
        if key and account and account_setup.signin_state(key, int(account)).get("signed_in") is not True:
            account_setup._set_signin(key, int(account), signed_in=True, checked_at=time.strftime("%Y-%m-%d %H:%M:%S"),
                                      detail="checkout reached the store's final step")
    except Exception:  # noqa: BLE001  (bookkeeping only; never affects the order)
        pass


def _pause_for_approval(engine, driver, original, label: str) -> None:
    # The payment step's own reading of the amount to pay wins (Croma "Payable amount" incl. delivery; JioOnePay
    # "Pay ₹…"): on 8 Dec 2026 the page scan picked Croma's "Amount Payable ₹94,990" (before the ₹89 delivery).
    total = str((getattr(engine, "run_context", None) or {}).get("checkout_total_text") or "") \
        or _script(original, _TOTAL_JS, []) or ""
    _local.inspecting = True
    try:
        url = original(Command.GET_CURRENT_URL, {}).get("value") or ""
    except Exception:
        url = ""
    finally:
        _local.inspecting = False
    engine.approval_event.clear()
    context = getattr(engine, "run_context", None) or {}
    page_text = str(_script(original, "return document.body ? document.body.innerText.slice(0, 30000) : ''", []) or "")
    mismatch = quantity_mismatch(page_text, context.get("quantity") or 1)
    if mismatch:
        engine.log(mismatch, "ERROR")
        raise RuntimeError(mismatch)
    # 18 Dec 2026 (client flows #17, P0): before auto-approve presses Pay (or a person is asked), the final page must
    # deliver to the address chosen for this order.
    wrong_address = address_mismatch(page_text, context.get("delivery_address"))
    if not wrong_address and not isinstance(context.get("delivery_address"), dict) and context.get("own_address_pins"):
        # 27 Dec 2026 (owner): "each profile's own saved address" chosen: the page must show one of the account's own
        import delivery_addresses as _da
        wrong_address = _da.own_address_mismatch(delivering_to_texts(page_text), context["own_address_pins"])
    if wrong_address:
        engine.log(wrong_address, "ERROR")
        raise RuntimeError(wrong_address)
    cap = context.get("auto_approve_max_total")
    total_value = _rupees(total)
    price_warning = price_jump(context.get("expected_price"), context.get("quantity") or 1, total_value)
    if total_value:
        context["final_total"] = total_value  # recorded with the order (unit price / total columns)
    try:  # 11 Dec 2026: the store accepted this method at this total (smart plan / instant checks learn from it)
        import store_answers
        method = str(context.get("payment_method") or "").lower()
        method = "cards" if method in ("card", "credit_debit") else method
        store_answers.record(str(getattr(engine, "brand", "")).lower().replace(" digital", "").replace(" ", ""),
                             context.get("account", ""), method, context.get("quantity") or 1, total_value, True, [],
                             bool(context.get("rehearsal")),
                             store_answers.product_key(context.get("product_url"), context.get("product_name")))
    except Exception:
        pass
    if price_warning:
        engine.log(price_warning, "WARNING")
    rehearsal = bool(context.get("rehearsal"))
    method_now = str(context.get("payment_method") or "").lower()
    # 16 Dec 2026 (owner, client showcase): no approval for ANY payment method. COD places the order; UPI shows the
    # store's QR at once; net banking / cards go straight to the bank's page (the person pays there). Only the bot-error
    # checks stop it: unreadable total, a total far above the searched price (wrong item?), wrong quantity (above).
    auto = context.get("auto_approve_cod") if method_now == "cod" else context.get("auto_approve_pay")
    if auto and not rehearsal:
        missing = auto_blockers(total_value, price_warning)
        if not missing:
            engine.final_approved = True
            searched = (f"searched price ₹{float(context['expected_price']):,.0f} each" if context.get("expected_price")
                        else "no searched price to compare")
            what = "Cash on Delivery" if method_now == "cod" else f"{METHOD_WORDS.get(method_now, method_now)}, straight to payment"
            engine.log(f"AUTO-APPROVED ({what}, no approval needed): '{label[:40]}' total {total} for "
                       f"{context.get('quantity') or 1} unit(s), {searched}.", "ACTION")
            return
        engine.log("Not going on by itself: " + "; ".join(missing) + ". Waiting for a person.", "WARNING")
    if cap and rehearsal:
        cap = None  # a rehearsal never places an order, whatever the cap
    if cap and price_warning:
        engine.log("Not auto-approving: the checkout price is well above the searched price. Waiting for a person.", "WARNING")
    elif cap and total_value is not None and total_value <= float(cap):
        engine.final_approved = True
        engine.log(f"AUTO-APPROVED by the user's price cap: '{label[:40]}' total {total} <= cap ₹{float(cap):,.0f}.", "ACTION")
        return
    if cap and not price_warning:
        engine.log(f"Price cap ₹{float(cap):,.0f} set, but the page total is {total or 'unreadable'}: waiting for manual approval.", "WARNING")
    with engine.lock:
        previous_status = engine.state.get("status")
        engine.state.update({
            "status": "awaiting_confirmation",
            # approval_id: one-time value the approver must echo back (stale / replayed approvals are refused)
            "final_pending": {"label": label[:80], "total": total, "url": url, "approval_id": secrets.token_hex(8),
                              "since": time.strftime("%H:%M:%S"), "price_warning": price_warning},
            "progress": max(engine.state.get("progress", 0), 90),
        })
    engine.log(
        f"FINAL STEP REACHED: '{label[:60]}'{' · total ' + total if total else ''}. Nothing has been submitted. "
        "Check the live view, then press 'Approve & place order' (or Stop).",
        "HANDOFF",
    )
    _note_signed_in(engine)
    if context.get("rehearsal") and not context.get("batch"):
        # 10 Dec 2026 (B11): a single order sent as a rehearsal used to wait for approval like a real one. It now stops
        # here by itself, like bulk rehearsals (whose own watcher stops them; that path is unchanged).
        time.sleep(2)  # the "Final step reached" bar is visible for a moment
        with engine.lock:
            engine.state["final_pending"] = None
            engine.state["notification"] = {"brand": engine.brand, "status": "Rehearsal passed",
                                            "reason": f"Reached '{label[:40]}'{' · ' + total if total else ''}; stopped there, "
                                                      "nothing was ordered.", "time": time.strftime("%H:%M:%S")}
        engine.log(f"Rehearsal: reached '{label[:40]}'{' (' + total + ')' if total else ''}; stopped there, nothing was "
                   "submitted.", "ACTION")
        from unified_automation import AutomationCancelled  # late import (avoid a cycle)
        engine.cancel_event.set()
        raise AutomationCancelled("Rehearsal finished at the final step. Nothing was submitted.")
    deadline = time.time() + APPROVAL_TIMEOUT_S
    while time.time() < deadline:
        if engine.cancel_event.is_set():
            break
        if engine.approval_event.wait(0.5):
            break
    with engine.lock:
        engine.state["final_pending"] = None
    if engine.approval_event.is_set() and not engine.cancel_event.is_set():
        engine.final_approved = True
        with engine.lock:
            engine.state["status"] = previous_status if previous_status not in (None, "awaiting_confirmation") else "running"
        engine.log("Final step approved by the user. Placing the order.", "ACTION")
        return
    from unified_automation import AutomationCancelled  # late import (avoid a cycle)

    engine.cancel_event.set()
    reason = "Stopped by the user" if time.time() < deadline else f"No approval within {int(APPROVAL_TIMEOUT_S // 60)} min"
    raise AutomationCancelled(f"{reason} at the final step ('{label[:40]}'). Nothing was submitted.")
