"""Common interface for the 5 brand-store checkouts (19 Dec 2026 foundation).

Rules every adapter keeps (same as the 5 marketplaces):
- never types passwords, OTPs, card numbers, CVV, UPI PINs; never presses Pay / Place order / Join / Save card / Agree;
- a run uses ONLY the signed-in Chrome profile it was given (account N); with no profile it runs as a guest and stops at
  the store's sign-in wall with NEEDS_ACCOUNT;
- every step returns a StepResult with the store's own words (store_words) when the store refused something;
- Test only: the run stops at the last step before payment (FINAL_STEP) and never submits.

Plug and play: address, GST and payment steps take the same request fields the marketplaces use (delivery_address dict,
gst_number, gst_business_name, payment_method, card_index...). An adapter that cannot do a step yet returns
UNSUPPORTED / NEEDS_ACCOUNT, never a guess.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional

# step result states
OK = "OK"                          # the step was done and verified on the page
FINAL_STEP = "FINAL_STEP"          # reached the last page before payment (Test only stops here)
NEEDS_ACCOUNT = "NEEDS_ACCOUNT"    # the store wants a sign-in (guest run / signed-out profile)
STORE_REFUSED = "STORE_REFUSED"    # the store said no (stock, limit, pincode...) - store_words says what
UNSUPPORTED = "UNSUPPORTED"        # this store / step is not built yet (or the store has no such feature)
PAGE_CHANGED = "PAGE_CHANGED"      # the expected control was not found: the page layout changed
FAILED = "FAILED"                  # anything else (detail says what)
# 19 Dec 2026 (Samsung UPI QR): the order was placed with the owner's explicit approval and the store now waits for the
# person to pay (e.g. scan the UPI QR). Not ok(): a run never goes past it on its own.
AWAITING_PAYMENT = "AWAITING_PAYMENT"

STATES = (OK, FINAL_STEP, NEEDS_ACCOUNT, STORE_REFUSED, UNSUPPORTED, PAGE_CHANGED, FAILED, AWAITING_PAYMENT)

# the steps, in order (the run journal and the dashboard show these names)
OPTIONAL_STEPS = ("set_pincode", "read_payment_methods")
# 19 Dec 2026 01:30 (dashboard re-run): a line left from an earlier run made vivo say "Maximum quantity reached" and Mi
# ignore Add to cart (both allow 1 per line). Before adding, the cart is emptied: clean_cart(EMPTY_CART) keeps no line
# (no product title contains this text).
EMPTY_CART = "\u2205 keep nothing (empty the cart first)"  # a store may simply not have this step

STEPS = ("open_product", "choose_variant", "set_pincode", "add_to_cart", "open_cart", "clean_cart", "set_quantity",
         "start_checkout", "sign_in_check", "select_address", "set_gst", "select_payment", "final_review")


@dataclass
class StepResult:
    step: str
    state: str
    detail: str = ""
    store_words: str = ""
    data: Dict[str, Any] = field(default_factory=dict)

    @property
    def ok(self) -> bool:
        return self.state in (OK, FINAL_STEP)

    def as_dict(self) -> Dict[str, Any]:
        return {"step": self.step, "state": self.state, "detail": self.detail, "store_words": self.store_words,
                "data": self.data}


class BrandAdapter:
    """Base class. Subclasses set the class attributes and implement the steps their store supports."""
    key = ""            # 'apple' | 'samsung' | 'vivo' | 'oppo' | 'xiaomi'
    name = ""           # 'Apple' ...
    home = ""           # store home URL
    cart_url = ""       # the store's cart page
    guest_checkout = False   # True when the store lets a guest reach checkout without signing in
    gst_supported: Optional[bool] = None   # None = not known yet (needs an account to see)
    payment_methods_seen: tuple = ()        # methods the store's payment page listed (filled from live evidence)

    def __init__(self, driver, log: Callable[[str, str], None] = lambda m, lvl="INFO": None,
                 request: Optional[Dict[str, Any]] = None):
        self.d = driver
        self.log = log
        self.req = dict(request or {})

    # --- helpers every adapter can use --------------------------------------------------------------------------
    def body_text(self) -> str:
        try:
            return self.d.execute_script("return document.body ? document.body.innerText : ''") or ""
        except Exception:  # noqa: BLE001
            return ""

    def result(self, step: str, state: str, detail: str = "", store_words: str = "", **data) -> StepResult:
        r = StepResult(step, state, detail, store_words, data)
        self.log(f"[{self.name}] {step}: {state}{' - ' + detail if detail else ''}",
                 "SUCCESS" if r.ok else ("WARNING" if state in (NEEDS_ACCOUNT, STORE_REFUSED) else "INFO"))
        return r

    def unsupported(self, step: str, why: str = "") -> StepResult:
        return self.result(step, UNSUPPORTED, why or f"{self.name}: '{step}' is not built yet (needs a signed-in account).")

    # --- the steps (override what the store supports) -----------------------------------------------------------
    def open_product(self, url: str) -> StepResult: return self.unsupported("open_product")
    def choose_variant(self, wanted: Dict[str, Any]) -> StepResult: return self.unsupported("choose_variant")
    def set_pincode(self, pincode: str) -> StepResult: return self.unsupported("set_pincode")
    def add_to_cart(self) -> StepResult: return self.unsupported("add_to_cart")
    def open_cart(self) -> StepResult: return self.unsupported("open_cart")
    def clean_cart(self, keep_title: str) -> StepResult: return self.unsupported("clean_cart")
    def set_quantity(self, quantity: int) -> StepResult: return self.unsupported("set_quantity")
    def start_checkout(self) -> StepResult: return self.unsupported("start_checkout")
    def sign_in_check(self) -> StepResult: return self.unsupported("sign_in_check")
    def select_address(self, address: Dict[str, Any]) -> StepResult: return self.unsupported("select_address")
    def set_gst(self, gst_number: str, business_name: str = "") -> StepResult: return self.unsupported("set_gst")
    def select_payment(self, method: str) -> StepResult: return self.unsupported("select_payment")
    def final_review(self) -> StepResult: return self.unsupported("final_review")
    # 19 Dec 2026 (owner): guest checkout where the store offers it (Apple "Continue as Guest", Samsung "Checkout as
    # Guest"). contact = {'name', 'email', 'mobile'} from the owner's own address book / contact email. After it, the
    # same select_address / set_gst / select_payment / final_review steps run as for a signed-in profile.
    def continue_as_guest(self, contact: Dict[str, Any]) -> StepResult: return self.unsupported("continue_as_guest")
    # read-only: the payment methods the store's payment page lists (labels as shown), never pressed here
    def read_payment_methods(self) -> StepResult: return self.unsupported("read_payment_methods")


ADAPTERS: Dict[str, type] = {}


def register(cls):
    ADAPTERS[cls.key] = cls
    return cls


def adapter_for(key: str):
    key = str(key or "").strip().lower()
    if key == "mi":
        key = "xiaomi"
    if key not in ADAPTERS:
        try:  # import lazily so one broken store never breaks the others
            __import__(f"brand_checkout.{key}")
        except Exception:  # noqa: BLE001
            pass
    return ADAPTERS.get(key)


def run_checkout(adapter: BrandAdapter, product_url: str, *, variant: Optional[Dict[str, Any]] = None,
                 pincode: str = "", quantity: int = 1, keep_title: str = "", signed_in: bool = False,
                 address: Optional[Dict[str, Any]] = None, gst_number: str = "", gst_business_name: str = "",
                 payment_method: str = "", stop: Optional[Callable[[], bool]] = None,
                 allow_guest: bool = False, contact: Optional[Dict[str, Any]] = None,
                 between: Optional[Callable[[StepResult], None]] = None) -> Dict[str, Any]:
    """Runs the steps in order and stops at the first one that is not OK. A guest run (signed_in=False) stops at the
    sign-in wall. Never pays: the last possible state is FINAL_STEP. Returns {'state', 'steps': [...], 'stopped_at'}."""
    steps: List[StepResult] = []
    # 19 Dec 2026: 'signed in' comes from the store itself (sign_in_check OK on this profile), so tomorrow's signed-in
    # profiles go on to address / GST / payment with no code change; signed_in=True forces it (tests)
    st = {"signed_in": bool(signed_in)}

    def go(res: StepResult) -> bool:
        steps.append(res)
        if res.step == "sign_in_check" and res.ok:
            st["signed_in"] = True
        if (res.step == "sign_in_check" and res.state == NEEDS_ACCOUNT and allow_guest and contact
                and ((res.data or {}).get("guest_checkout") or (res.data or {}).get("guest_checkout_offered"))):
            # 19 Dec 2026: the store offers guest checkout and this run allows it: continue as a guest
            g = adapter.continue_as_guest(contact)
            steps.append(g)
            if g.ok:
                st["signed_in"] = True  # the rest of the checkout runs the same as for a signed-in profile
                return True
            return False
        return res.ok

    plan = [
        lambda: adapter.open_product(product_url),
        lambda: adapter.choose_variant(variant or {}) if variant else None,
        lambda: adapter.set_pincode(pincode) if pincode else None,
        # 19 Dec 2026 (OPPO helper): the cart is opened before Add only to clean it; otherwise Add ran on the cart page
        lambda: adapter.open_cart() if keep_title else None,
        lambda: adapter.clean_cart(keep_title) if keep_title else None,
        lambda: adapter.open_product(product_url) if keep_title else None,
        lambda: adapter.choose_variant(variant or {}) if (variant and keep_title) else None,
        lambda: adapter.add_to_cart(),
        lambda: adapter.open_cart(),
        lambda: adapter.set_quantity(quantity) if quantity and quantity > 1 else None,
        lambda: adapter.start_checkout(),
        lambda: adapter.sign_in_check(),
        lambda: adapter.select_address(address or {}) if st["signed_in"] else None,
        lambda: adapter.read_payment_methods() if st["signed_in"] else None,
        lambda: adapter.set_gst(gst_number, gst_business_name) if (st["signed_in"] and gst_number) else None,
        lambda: adapter.select_payment(payment_method) if (st["signed_in"] and payment_method) else None,
        lambda: adapter.final_review() if st["signed_in"] else None,
    ]
    for make in plan:
        if stop and stop():
            steps.append(StepResult("stop", FAILED, "Stopped by the person."))
            break
        res = make()
        if res is None:
            continue
        if res.state == UNSUPPORTED and res.step in OPTIONAL_STEPS:
            steps.append(res)  # 19 Dec 2026 (Mi helper): a store with no pincode checker must not end the run here
            continue
        if not go(res):
            break
        if between is not None:
            # 19 Dec 2026 (owner): at every step boundary the caller tidies the page (decline-only pop-up closing,
            # save-card boxes unticked). Only a Stop gets through; a tidy that fails never ends the run.
            try:
                between(res)
            except Exception as exc:  # noqa: BLE001
                if type(exc).__name__ == "AutomationCancelled":
                    raise
    last = steps[-1] if steps else StepResult("none", FAILED, "nothing ran")
    return {"state": last.state, "stopped_at": last.step, "detail": last.detail, "store_words": last.store_words,
            "steps": [s.as_dict() for s in steps]}
