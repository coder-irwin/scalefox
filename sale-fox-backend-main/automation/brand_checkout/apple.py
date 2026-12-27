"""Apple India online store (https://www.apple.com/in/shop/) - brand checkout adapter.

Built from a GUEST walk-through on 18 Dec 2026 ~23:45 IST (evidence: analysis/brand_explore_2026-12-19/apple/,
snapshots: tests_data/brand/apple/, notes: docs/brand_stores/apple.md). What was SEEN:

- configurator /in/shop/buy-iphone/<slug>: radios in a fixed order, each group greyed out (disabled) until the one
  before it is chosen: model (name=dimensionScreensize, pre-checked when there is only one) -> colour
  (dimensionColor) -> storage (dimensionCapacity; absent on iPhone 16: "Storage comes with 128GB") -> trade-in
  (tradeupinline: data-autom choose-noTradeIn) -> AppleCare (applecare-options: data-autom noapplecare).
  The summary button reads "Continue" (data-autom continueButton, disabled) until storage is set, then
  "Add to Bag" (data-autom add-to-cart), enabled only after No AppleCare+ is chosen.
- delivery check: the "Delivers to <pincode>" button (data-autom deliveryDateChecker) opens "Delivery Options":
  PIN Code box (data-autom pinCode) + "View Options" (data-autom viewOptions) + an unticked
  "Save my location for future visits" box that this adapter never ticks.
- Add to Bag goes to ?product=<part>&step=attach (accessories upsell) with "Review Bag" (data-autom proceed).
  Once (the first try of the night) the press only reloaded the configurator with trade-in/AppleCare reset and
  nothing in the bag, so add_to_cart verifies and re-chooses + presses once more. 19 Dec 2026 00:45-01:08 every NEW
  profile got Apple's 'Page Not Found' instead (STORE_REFUSED with Apple's words, never retried / worked around).
- bag /in/shop/bag: line = <li> holding [data-autom=bag-item-name]; quantity <select data-autom=
  item-quantity-dropdown>; "Remove" (data-autom bag-item-remove-button). Choosing 2 on an iPhone line made TWO lines
  of 1 (Apple splits units). iPhone 16 lines list 1-2; iPhone 18 Pro Max lines list 1-9 and "10+". Three iPhone 16
  gave the red bag message "A maximum of 2 iPhone can be purchased per customer. Please adjust the total quantity of
  iPhone in your order before checking out." (data-autom bag-error-message); three 18 Pro Max gave no message.
- "Check Out" (data-autom checkout) -> secure*.store.apple.com/in/shop/signIn: "Sign in for faster checkout.",
  Apple Account box (idmsa iframe) and "Guest Checkout - Continue as Guest" (data-autom guest-checkout-btn).
  Continue as Guest (pressed once by hand, never by this adapter) -> /in/shop/checkout?_s=Fulfillment-init
  "How would you like to get your order?" (I'd like it delivered / I'll pick it up, "Continue to Shipping Address").
- no cookie banner; a passive chat avatar button (data-autom chat-with-a-specialist-icon) - never pressed.

- guest checkout (owner approved 19 Dec 2026 10:17-10:35): Continue as Guest -> order options (Standard Delivery) ->
  shipping form -> payment step 'How do you want to pay?' (Credit or Debit Card, Net Banking, UPI, Credit Card EMI,
  Debit EMI; Consumer / Business Invoice with GSTIN; 'Review Your Order'). Runs only with allow_guest + a contact.

Never: signs in, types anything except the delivery PIN and (guest runs) the person's contact + address, ticks
"Save my location" or "This is a business address", types card / UPI / bank data, presses 'Review Your Order',
Save for later / Pay / Place Order.
"""
from __future__ import annotations

import json
import re
import time
from typing import Any, Dict, List, Optional, Tuple

from .base import (BrandAdapter, StepResult, register, OK, FINAL_STEP, NEEDS_ACCOUNT, STORE_REFUSED, UNSUPPORTED,
                   PAGE_CHANGED, FAILED)

BOT_RX = re.compile(r"captcha|unusual (traffic|activity)|verify (that )?you are (a )?human|are you a robot|"
                    r"access denied|request (was )?blocked", re.I)
LIMIT_RX = re.compile(r"maximum of \d+ .{0,60}per customer", re.I)

# Sign-in detection, seen as a GUEST 19 Dec 2026 ~00:10 IST (docs/brand_stores/apple.md "Sign-in detection"):
# a guest opening ACCOUNT_URL lands on .../in/shop/signIn/account?ssi=... ("Sign in to Apple Store"), ORDERS_URL lands
# on .../in/shop/signIn/orders?ssi=... ("Find your order."). A bare /in/shop/signIn without ?ssi= gives
# /in/shop/sorry/illegal_arguments, so never open SIGN_IN_PATH directly. The signed-in side is NOT seen yet.
SIGN_IN_PATH = "/in/shop/signIn"
ACCOUNT_URL = "https://secure7.store.apple.com/in/shop/account/home"
ORDERS_URL = "https://secure7.store.apple.com/in/shop/order/list"

_JS_RADIOS = r"""
return [...document.querySelectorAll('input[type=radio]')].filter(e =>
    /^dimension/.test(e.name) || e.name === 'tradeupinline' || e.name === 'applecare-options').map(e => {
  let l = e.id ? document.querySelector('label[for="' + CSS.escape(e.id) + '"]') : null;
  if (!l && e.getAttribute('aria-labelledby')) l = document.getElementById(e.getAttribute('aria-labelledby'));
  let t = l ? (l.innerText || l.textContent || '') : '';
  if (!t.trim() && l) { const im = l.querySelector('img[title]'); if (im) t = im.title; }
  return {name: e.name, value: e.value, autom: e.getAttribute('data-autom') || '', checked: !!e.checked,
          disabled: !!e.disabled, label: t.replace(/\s+/g, ' ').trim()};
});"""

_JS_LINES = r"""
return [...document.querySelectorAll('[data-autom=bag-item-name]')].map(n => {
  const li = n.closest('li') || n.parentElement.parentElement;
  const s = li.querySelector('select[data-autom=item-quantity-dropdown]');
  const r = li.querySelector('[data-autom=bag-item-remove-button]');
  return {title: (n.innerText || n.textContent || '').replace(/\s+/g, ' ').trim(),
          quantity: s ? parseInt(s.value || '1', 10) : 1,
          options: s ? [...s.options].map(o => (o.text || '').trim()) : [],
          select_id: s ? s.id : '', remove_id: r ? r.id : ''};
});"""


# 28 Dec 2026 (H9 F14): "Your bag total is ₹79,900.00." - the amount without the sentence's full stop, and totals
# compared as numbers (₹79,900.00 == ₹79900.00 == ₹79,900).
BAG_TOTAL_RX = re.compile(r"Your bag total is\s*(₹\s?\d[\d,]*(?:\.\d+)?)")


def _amount(text: Any) -> Optional[float]:
    """'₹79,900.00.' -> 79900.0; None when there is no number."""
    m = re.search(r"\d[\d,]*(?:\.\d+)?", str(text or ""))
    if not m:
        return None
    try:
        return float(m.group(0).replace(",", ""))
    except ValueError:
        return None


def _norm(s: Any) -> str:
    s = str(s or "").lower().replace("apple ", " ")
    return re.sub(r"[^a-z0-9]", "", s)


def _model_name(label: str) -> str:
    """'iPhone 18 Pro Max 17.4 cm (6.9″) display ...' -> 'iPhone 18 Pro Max'."""
    m = re.match(r"\s*(.+?)\s+\d+(?:\.\d+)?\s*cm\b", label or "")
    if m:
        return m.group(1).strip()
    return re.split(r"\s+\d|\s+display", label or "", maxsplit=1)[0].strip()


def _storage_name(label: str) -> str:
    m = re.search(r"(\d+)\s*(GB|TB)", label or "", re.I)
    return f"{m.group(1)}{m.group(2).upper()}" if m else (label or "").split(" Footnote")[0].strip()


def parse_wanted(wanted: Dict[str, Any]) -> Dict[str, str]:
    """Accepts {'model','colour'|'color','storage'|'capacity'} and/or the search title the app stores,
    e.g. 'Apple iPhone 18 Pro Max (Silver, 512 GB)' (scrapers/official_stores.py scrape_apple)."""
    w = dict(wanted or {})
    out = {"model": str(w.get("model") or "").strip(),
           "colour": str(w.get("colour") or w.get("color") or "").strip(),
           "storage": str(w.get("storage") or w.get("capacity") or "").strip()}
    title = str(w.get("title") or "").strip()
    m = re.match(r"^\s*(?:Apple\s+)?(.+?)\s*\((.+)\)\s*$", title)
    if m:
        out["model"] = out["model"] or m.group(1).strip()
        for part in (p.strip() for p in m.group(2).split(",")):
            if re.fullmatch(r"\d+\s*(GB|TB)", part, re.I):
                out["storage"] = out["storage"] or part
            elif part:
                out["colour"] = out["colour"] or part
    elif title and not out["model"]:
        out["model"] = re.sub(r"^\s*Apple\s+", "", title)
    out["model"] = re.sub(r"^\s*Apple\s+", "", out["model"])
    return out


def pack_address_lines(line1: str, line2: str, landmark: str, caps=(35, 35, 20)):
    """Apple's boxes are short (19 Dec 2026: Address Line 1 35, Line 2 35, Landmark 20 letters). Keeps the person's
    text as given when it fits; otherwise splits it at its commas, in order, across Line 1, Line 2 and Landmark.
    Returns (line1, line2, landmark) or None when it cannot fit. Never drops or changes words."""
    given = (line1.strip(), line2.strip(), landmark.strip())
    if all(len(t) <= c for t, c in zip(given, caps)):
        return given
    parts = [x.strip() for t in given for x in t.split(",") if x.strip()]
    out, i = [], 0
    for cap in caps:
        cur = ""
        while i < len(parts) and len(cur + (", " if cur else "") + parts[i]) <= cap:
            cur += (", " if cur else "") + parts[i]
            i += 1
        out.append(cur)
    return tuple(out) if i == len(parts) else None


def apple_title(model: str, storage: str, colour: str) -> str:
    """Apple's own bag / summary title order: 'iPhone 16 128GB White'."""
    return " ".join(x for x in (model, _storage_name(storage) if storage else "", colour) if x)


@register
class AppleAdapter(BrandAdapter):
    key = "apple"
    name = "Apple"
    home = "https://www.apple.com/in/shop/"
    cart_url = "https://www.apple.com/in/shop/bag"
    guest_checkout = True          # "Continue as Guest" seen 18 Dec 2026 (never pressed by the adapter)
    gst_supported = True           # 'Business Invoice' (GSTIN) offered on the payment step (19 Dec 2026); its box not opened
    payment_methods_seen = ("Credit or Debit Card", "Net Banking", "UPI", "Credit Card EMI", "Debit EMI")  # 19 Dec 10:21
    wait_s = 15.0

    def __init__(self, driver, log=lambda m, lvl="INFO": None, request=None):
        super().__init__(driver, log, request)
        self._wanted: Dict[str, Any] = {}
        self._title = ""           # Apple's summary title of the chosen device ('iPhone 16 128GB White')
        self._part = ""
        self._kept_title = ""      # a bag line clean_cart kept (add_to_cart will not add it twice)
        self._contact: Dict[str, Any] = {}   # guest contact (continue_as_guest), typed on the shipping form
        self._gstin = ""           # the GSTIN set_gst typed, and the business name expected for it
        self._gst_name = ""
        self._gst_confirmed: Dict[str, Any] = {}  # Apple's GSTIN dialog when it was confirmed
        self._bag_total = ""       # Apple's bag total (open_cart), compared on the review page
        self._qty = 0              # quantity set_quantity reached
        self._pay_name = ""        # payment option chosen (select_payment) and Net Banking bank
        self._bank = ""
        self._ship_pin = ""        # delivery PIN typed on the shipping form

    # --- small helpers ------------------------------------------------------------------------------------------
    def _js(self, script, *args):
        return self.d.execute_script(script, *args)

    def _wait(self, cond, timeout: Optional[float] = None, every: float = 0.3):
        end = time.time() + (self.wait_s if timeout is None else timeout)
        while True:
            try:
                v = cond()
                if v:
                    return v
            except Exception:  # noqa: BLE001
                pass
            if time.time() >= end:
                return None
            time.sleep(every)

    # Apple's order / payment buttons (review page 19 Dec 2026: 'Continue to Net Banking Payment',
    # data-autom continue-button-placeOrder). This adapter never presses them: Test-only stops before.
    # ('Continue to Payment' on the shipping step is allowed; 'Continue to Net Banking Payment' is the order button)
    NEVER_PRESS_RX = re.compile(r"place\s+(your\s+)?order|continue to \S.{0,28}\s+payment|\bpay\s+(now|₹|rs)|"
                                r"^\s*pay\s*$|buy now", re.I)

    def _guard(self, el) -> None:
        words = " ".join(x for x in (self._safe(lambda: el.text, ""), self._safe(lambda: el.get_attribute("value"), ""),
                                     self._safe(lambda: el.get_attribute("aria-label"), "")) if x)
        autom = self._safe(lambda: el.get_attribute("data-autom"), "") or ""
        if autom == "continue-button-placeOrder" or self.NEVER_PRESS_RX.search(words or ""):
            raise RuntimeError(f"[Apple] refused to press an order / payment control: {words or autom!r}")

    def _press(self, el) -> None:
        self._guard(el)
        try:
            self._js("arguments[0].scrollIntoView({block:'center'})", el)
        except Exception:  # noqa: BLE001
            pass
        try:
            el.click()
        except Exception:  # noqa: BLE001  (Apple's radio inputs sometimes sit over their label and vice versa)
            self._js("arguments[0].click()", el)

    def _css(self, css: str, visible: bool = False):
        from selenium.webdriver.common.by import By
        els = self.d.find_elements(By.CSS_SELECTOR, css)
        if visible:
            els = [e for e in els if self._safe(lambda: e.is_displayed())]
        return els

    @staticmethod
    def _safe(fn, default=False):
        try:
            return fn()
        except Exception:  # noqa: BLE001
            return default

    def _bot(self, step: str) -> Optional[StepResult]:
        t = self.body_text()[:4000]
        m = BOT_RX.search(t)
        if m:
            return self.result(step, FAILED, "Apple showed a bot check / block page - stopped, nothing worked around.",
                               store_words=t[max(0, m.start() - 80): m.end() + 160].strip())
        return None

    def _close_overlays(self) -> None:
        for b in self._css("[data-core-overlay] button.rc-overlay-close, [data-core-overlay] button[aria-label=Close]",
                           visible=True):
            self._safe(lambda: b.click())

    # --- configurator reading -----------------------------------------------------------------------------------
    def radios(self) -> List[Dict[str, Any]]:
        return self._js(_JS_RADIOS) or []

    def button_state(self) -> Dict[str, Any]:
        """The summary button: 'Continue' (disabled) until storage is set, then 'Add to Bag'."""
        return self._js(r"""
            const b = document.querySelector('button[data-autom=add-to-cart]') ||
                      document.querySelector('button[data-autom=continueButton]');
            return b ? {text: (b.innerText || b.textContent || '').trim(), autom: b.getAttribute('data-autom'),
                        enabled: !b.disabled && b.getAttribute('aria-disabled') !== 'true'} : {};""") or {}

    def read_configurator(self) -> Dict[str, Any]:
        rs = self.radios()
        grp = lambda n: [r for r in rs if r["name"] == n]  # noqa: E731
        fixed = re.search(r"Storage comes with\s*(\d+\s*[GT]B)", self.body_text(), re.I)
        st = lambda a: next(({"checked": r["checked"], "enabled": not r["disabled"]} for r in rs if r["autom"] == a), {})  # noqa: E731
        return {
            "models": [_model_name(r["label"]) for r in grp("dimensionScreensize")],
            "colours": [r["label"] or r["value"] for r in grp("dimensionColor")],
            "storages": [_storage_name(r["label"]) for r in grp("dimensionCapacity")],
            "fixed_storage": fixed.group(1).replace(" ", "") if fixed else "",
            "other_groups": sorted({r["name"] for r in rs if r["name"].startswith("dimension")} -
                                   {"dimensionScreensize", "dimensionColor", "dimensionCapacity"}),
            "checked": [r["autom"] for r in rs if r["checked"]],
            "no_trade_in": st("choose-noTradeIn"),
            "no_applecare": st("noapplecare"),
            "button": self.button_state(),
            "title": self.summary_title(),
        }

    def summary_title(self) -> str:  # Apple writes 'iPhone\xa018 Pro\xa0Max 512GB Silver' (non-breaking spaces)
        return re.sub(r"\s+", " ", (self._js("const e=document.querySelector('[data-autom=summary-productName]');"
                                             "return e ? (e.innerText || e.textContent || '') : ''") or "")).strip()

    def _part_number(self) -> str:
        return (self._js("const b=document.querySelector('button[data-autom=add-to-cart]'); const f=b&&b.form;"
                         "const p=f&&[...f.querySelectorAll('input[name=product]')].find(i=>i.value);"
                         "return p ? p.value : ''") or "").strip()

    def _choose(self, step: str, autom: str, what: str) -> Optional[StepResult]:
        """Waits for the radio to be enabled (Apple greys a group until the previous one is chosen), presses it and
        verifies it is checked. Returns a StepResult only when it could not."""
        from selenium.webdriver.common.by import By
        r = self._wait(lambda: next((x for x in self.radios() if x["autom"] == autom and not x["disabled"]), None))
        if not r:
            here = next((x for x in self.radios() if x["autom"] == autom), None)
            if here is None:
                return self.result(step, PAGE_CHANGED, f"Apple's {what} option ({autom}) is not on the page.")
            return self.result(step, STORE_REFUSED, f"Apple keeps {what} '{here['label'] or here['value']}' greyed out.",
                               store_words=here["label"])
        if r["checked"]:
            return None
        # 19 Dec 2026 11:51: a press landing before Apple's page script is ready is undone -> press once more
        for attempt, wait in ((1, 5), (2, 8), (3, 12)):
            how = self._press_input(self.d.find_element(By.CSS_SELECTOR, f'input[data-autom="{autom}"]'))
            self.log(f"[Apple] {what}: pressed via {how}", "INFO")
            if self._wait(lambda: next((x["checked"] for x in self.radios() if x["autom"] == autom), False), wait):
                return None
            self.log(f"[Apple] {what} '{r['label'] or r['value']}' did not stay selected; pressing once more", "INFO")
        return self.result(step, FAILED, f"Pressed {what} '{r['label'] or r['value']}' three times but Apple did not "
                                         f"select it.")

    def _press_input(self, el) -> str:
        """A real press on a radio / checkbox input. Apple's input and its label overlap (either may take the click) and
        a sticky bar slides in while the page scrolls (19 Dec 2026 11:52), so: scroll, settle, input, label, mouse at
        the centre; a script click only as the very last resort. Returns how it was pressed."""
        self._guard(el)
        self._js("arguments[0].scrollIntoView({block:'center'})", el)
        time.sleep(0.6)
        why = []
        for name, target in (("input", el), *(("label", x) for x in self._css(f'label[for="{el.get_attribute("id")}"]'))):
            try:
                target.click()
                return name
            except Exception as exc:  # noqa: BLE001
                why.append(f"{name}: {str(exc).splitlines()[0][:100]}")
        try:
            from selenium.webdriver.common.action_chains import ActionChains
            ActionChains(self.d).move_to_element(el).click().perform()
            return "mouse (" + "; ".join(why) + ")"
        except Exception:  # noqa: BLE001
            self._js("arguments[0].click()", el)
            return "script (" + "; ".join(why) + ")"

    def _wait_page_script(self, timeout: float = 20.0) -> bool:
        """19 Dec 2026 11:51 / 13:1x: on a cold Chrome start the radios are drawn (server HTML) several seconds before
        Apple's page script takes them over; presses in between are lost. Waits until the script has attached to the
        first radio (React's own properties appear on it). Never fails the step on its own."""
        ok = self._wait(lambda: self._js("""const e = document.querySelector('input[type=radio][name^=dimension]');
            return !!e && Object.keys(e).some(k => k.startsWith('__react'));"""), timeout)
        if not ok:
            self.log("[Apple] the page script did not take over the choices within "
                     f"{timeout:.0f}s; going on", "INFO")
        return bool(ok)

    def _match(self, step, group, wanted: str, what: str, name_of) -> Tuple[Optional[dict], Optional[StepResult]]:
        if not group:
            return None, None
        names = [name_of(r) for r in group]
        if not wanted:
            checked = [r for r in group if r["checked"]]
            if checked:
                return checked[0], None
            if len(group) == 1:
                return group[0], None
            return None, self.result(step, FAILED, f"Say which {what}: Apple offers {', '.join(names)}.",
                                     options=names)
        hit = [r for r, n in zip(group, names) if _norm(n) == _norm(wanted) or _norm(r["value"]) == _norm(wanted)]
        if not hit:
            return None, self.result(step, FAILED, f"Apple does not offer {what} '{wanted}' here; it offers "
                                                   f"{', '.join(names)}.", options=names)
        return hit[0], None

    # --- steps --------------------------------------------------------------------------------------------------
    def open_product(self, url: str) -> StepResult:
        step = "open_product"
        self.d.get(url)
        ok = self._wait(lambda: self.radios() or self.button_state())
        bot = self._bot(step)
        if bot:
            return bot
        if not ok:
            return self.result(step, PAGE_CHANGED, "No Apple configurator (model/colour radios, Continue/Add to Bag) "
                                                   "on this page.", url=self.d.current_url)
        self._wait_page_script()
        cfg = self.read_configurator()
        return self.result(step, OK, f"Configurator open: models {cfg['models']}, colours {cfg['colours']}, "
                                     f"storage {cfg['storages'] or cfg['fixed_storage']}.", **cfg)

    def choose_variant(self, wanted: Dict[str, Any]) -> StepResult:
        step = "choose_variant"
        self._wanted = dict(wanted or {})
        w = parse_wanted(wanted)
        self._close_overlays()
        rs = self._wait(self.radios) or []  # a page that is still (re)loading has none yet
        if not rs:
            return self.result(step, PAGE_CHANGED, "No configurator radios on the page.", url=self.d.current_url[:160],
                               page_title=self.d.title)
        chosen: Dict[str, str] = {}

        # 1 model
        r, err = self._match(step, [x for x in rs if x["name"] == "dimensionScreensize"], w["model"], "model",
                             lambda x: _model_name(x["label"]))
        if err:
            return err
        if r:
            bad = self._choose(step, r["autom"], "model")
            if bad:
                return bad
            chosen["model"] = _model_name(r["label"])
        # 2 colour (enabled only after the model)
        self._wait(lambda: any(x["name"] == "dimensionColor" and not x["disabled"] for x in self.radios()), 8)
        r, err = self._match(step, [x for x in self.radios() if x["name"] == "dimensionColor"], w["colour"], "colour",
                             lambda x: x["label"] or x["value"])
        if err:
            return err
        if r:
            bad = self._choose(step, r["autom"], "colour")
            if bad:
                return bad
            chosen["colour"] = r["label"] or r["value"]
        # 3 storage (iPhone 16 has none: 'Storage comes with 128GB')
        self._wait(lambda: any(x["name"] == "dimensionCapacity" and not x["disabled"] for x in self.radios()), 5)
        caps = [x for x in self.radios() if x["name"] == "dimensionCapacity"]
        if caps:
            r, err = self._match(step, caps, w["storage"], "storage", lambda x: _storage_name(x["label"]))
            if err:
                return err
            bad = self._choose(step, r["autom"], "storage")
            if bad:
                return bad
            chosen["storage"] = _storage_name(r["label"])
        else:
            fixed = re.search(r"Storage comes with\s*(\d+\s*[GT]B)", self.body_text(), re.I)
            fixed_s = fixed.group(1).replace(" ", "").upper() if fixed else ""
            if w["storage"] and fixed_s and _norm(fixed_s) != _norm(w["storage"]):
                return self.result(step, FAILED, f"Apple sells this model only with {fixed_s}; '{w['storage']}' "
                                                 f"was asked.", store_words=fixed.group(0))
            chosen["storage"] = fixed_s
        # any other unchosen dimension group = a step this adapter has not seen
        other = sorted({x["name"] for x in self.radios() if x["name"].startswith("dimension")} -
                       {"dimensionScreensize", "dimensionColor", "dimensionCapacity"})
        if other and not all(any(x["checked"] for x in self.radios() if x["name"] == g) for g in other):
            return self.result(step, PAGE_CHANGED, f"Apple shows a configurator choice not seen before: {other}.")
        # 4 always No trade-in, 5 always No AppleCare+
        for autom, what in (("choose-noTradeIn", "'No trade-in'"), ("noapplecare", "'No AppleCare+ Coverage'")):
            bad = self._choose(step, autom, what)
            if bad:
                return bad
        b = self._wait(lambda: (lambda s: s if s.get("autom") == "add-to-cart" and s.get("enabled") else None)(
            self.button_state()))
        if not b:
            return self.result(step, FAILED, f"All choices made but Apple's button is {self.button_state() or 'missing'}.",
                               chosen=chosen)
        self._title = self.summary_title() or apple_title(chosen.get("model", ""), chosen.get("storage", ""),
                                                           chosen.get("colour", ""))
        self._part = self._part_number()
        return self.result(step, OK, f"Chosen {self._title} with No trade-in and No AppleCare+; Add to Bag is enabled.",
                           chosen=chosen, title=self._title, part_number=self._part)

    def set_pincode(self, pincode: str) -> StepResult:
        step = "set_pincode"
        from selenium.webdriver.common.by import By
        from selenium.webdriver.common.keys import Keys
        pin = re.sub(r"\D", "", str(pincode or ""))
        if len(pin) != 6:
            return self.result(step, FAILED, f"'{pincode}' is not a 6-digit PIN code.")
        btns = self._css("button[data-autom=deliveryDateChecker]", visible=True)
        if not btns:
            words = re.search(r"Delivery details for your area will be shown in Checkout\.?", self.body_text())
            return self.result(step, UNSUPPORTED, "Apple shows no 'Delivers to' check on this page (it appears once "
                                                  "every choice is made).", store_words=words.group(0) if words else "")
        self._press(btns[0])
        dlg = self._wait(lambda: next(iter(self._css("[data-autom=dudeOverlayContainer]", visible=True)), None), 10)
        if not dlg:
            return self.result(step, PAGE_CHANGED, "The 'Delivery Options' window did not open.")
        # 19 Dec 2026 10:0x: the window can open a moment before its PIN Code box is drawn
        inp = self._wait(lambda: next(iter(dlg.find_elements(By.CSS_SELECTOR, "input[data-autom=pinCode]")), None), 10)
        if not inp:
            return self.result(step, PAGE_CHANGED, "'Delivery Options' opened without a PIN Code box.")
        inp.click()
        time.sleep(0.3)
        inp.send_keys(Keys.END)
        inp.send_keys(Keys.BACKSPACE * 40)
        inp.send_keys(pin)
        if (inp.get_attribute("value") or "").strip() != pin:
            return self.result(step, FAILED, f"The PIN Code box shows '{inp.get_attribute('value')}', not {pin}.")
        before = dlg.text
        self._press(dlg.find_element(By.CSS_SELECTOR, "button[data-autom=viewOptions]"))
        self._wait(lambda: dlg.text != before, 8)
        time.sleep(1.5)
        rows = [re.sub(r"\s+", " ", e.text).strip() for e in
                dlg.find_elements(By.CSS_SELECTOR, "ul[aria-label='Available Options'] li") if e.text.strip()]
        err = " ".join(e.text.strip() for e in dlg.find_elements(
            By.CSS_SELECTOR, f"[id='{inp.get_attribute('id')}_error'], .rc-location-geo-errormessage") if e.text.strip())
        for c in dlg.find_elements(By.CSS_SELECTOR, "button.rc-overlay-close, button[aria-label=Close]"):
            if self._safe(lambda: c.is_displayed()):
                self._safe(lambda: c.click())
                break
        time.sleep(1)
        shown = " ".join(b.text for b in self._css("button[data-autom=deliveryDateChecker]", visible=True))
        if err:
            return self.result(step, STORE_REFUSED, f"Apple did not accept PIN {pin}.", store_words=err, options=rows)
        if rows and pin in shown:
            return self.result(step, OK, f"Delivers to {pin}: {'; '.join(rows)}.", options=rows)
        # TODO(verify with a non-serviceable PIN): only the serviceable case (110001 -> 'Standard Delivery ... Free')
        # was seen on 18 Dec 2026; Apple's wording for a PIN it cannot deliver to is not known yet.
        return self.result(step, FAILED, f"After View Options Apple listed {rows or 'no delivery options'} and the page "
                                         f"says 'Delivers to {shown.strip() or '?'}'.", options=rows)

    def bag_count(self) -> int:
        lab = self._js("const b=document.querySelector('[data-autom=gn_bag], #globalnav-menubutton-link-bag');"
                       "return b ? (b.getAttribute('aria-label') || '') + ' ' + (b.innerText || '') : ''") or ""
        m = re.search(r"item count\s*:\s*(\d+)", lab) or re.search(r"(\d+)", lab)
        return int(m.group(1)) if m else 0

    NOT_FOUND_RX = re.compile(r"page you.{0,3}re looking for can.{0,3}t\s*be\s*found|^Page Not Found", re.I)
    add_wait_s = 20.0
    step_wait_s = 30.0   # checkout page changes (guest, shipping -> payment)

    def _after_add(self) -> Optional[str]:
        """What Apple did with the Add to Bag press (all four seen live):
        'attach'    -> ?product=<part>&step=attach, accessories page with 'Review Bag' (normal, 18-19 Dec 2026);
        'bag'       -> /in/shop/bag;
        'not_found' -> Apple's 'Page Not Found' (19 Dec 2026 00:45-01:08, every new profile tried: the form went as a
                       plain GET .../<variant>?product=..&step=select&atbtoken=..; an older profile was not affected);
        'reset'     -> the configurator came back with the choices cleared (18 Dec 2026 23:47, visible window, once).
        None        -> nothing decided yet."""
        url = self.d.current_url or ""
        if "step=attach" in url or self._css("button[data-autom=proceed]"):
            return "attach"
        if "/shop/bag" in url or self._css("[data-autom=bag-item-name]"):
            return "bag"
        if self.NOT_FOUND_RX.search(self.d.title or "") or self.NOT_FOUND_RX.search(self.body_text()[:4000]):
            return "not_found"
        if BOT_RX.search(self.body_text()[:4000]):
            return "bot"
        if not self._js("return window.__sfAddPressed === 1") and self.radios():
            return "reset"  # a new document (the marker is gone) showing the configurator again
        return None

    def add_to_cart(self) -> StepResult:
        step = "add_to_cart"
        title = self._title or self.summary_title()
        if self._kept_title and title and _norm(self._kept_title) == _norm(title):
            return self.result(step, OK, f"{title} is already in the bag (kept by clean_cart); not added a second time.",
                               title=title, already_in_bag=True)
        outcome = None
        for attempt in (1, 2):
            st = self.button_state()
            if st.get("autom") != "add-to-cart" or not st.get("enabled"):
                return self.result(step, FAILED, f"Apple's button is '{st.get('text', 'missing')}' "
                                                 f"({'enabled' if st.get('enabled') else 'greyed out'}): choose model, "
                                                 f"colour, storage, No trade-in and No AppleCare+ first.")
            url0 = self.d.current_url
            self._js("window.__sfAddPressed = 1")  # gone once Apple loads another document
            self._press(self._css("button[data-autom=add-to-cart]")[0])
            outcome = self._wait(self._after_add, self.add_wait_s)
            self.log(f"[Apple] Add to Bag -> {outcome or 'no change'} ({self.d.current_url[:120]})", "INFO")
            if outcome == "bot":
                return self._bot(step) or self.result(step, FAILED, "Apple showed a bot check after Add to Bag.")
            if outcome == "not_found":
                h1 = re.sub(r"\s+", " ", self._js("const h=document.querySelector('h1');"
                                                   "return h ? (h.innerText || h.textContent || '') : ''") or "").strip()
                words = self.NOT_FOUND_RX.search(h1) or self.NOT_FOUND_RX.search(self.body_text()[:4000])
                # Not worked around (no hand-made URL, no retry): Apple answered this browser's Add to Bag with a 404.
                return self.result(
                    step, STORE_REFUSED,
                    "Apple answered Add to Bag with 'Page Not Found' (the add went as a plain page request). 19 Dec 2026: "
                    "every NEW browser profile got this (app headless and visible, plain Chrome, bag or PIN first); an "
                    "older profile that had browsed the store added fine. Apple's reason is not known (guess: it does not "
                    "trust new sessions from this connection). Not retried, not worked around.",
                    store_words=(h1 if words and words.string == h1 else (words.group(0) if words else "")) or (self.d.title or ""),
                    url=re.sub(r"atbtoken=[^&]+", "atbtoken=…", self.d.current_url)[:200])
            if outcome in ("attach", "bag"):
                break
            if outcome == "reset" and attempt == 1 and self._wanted:
                self.log("[Apple] Add to Bag brought the configurator back with the choices cleared; choosing again "
                         "and pressing once more", "WARNING")
                redo = self.choose_variant(self._wanted)
                if not redo.ok:
                    return self.result(step, redo.state, f"Retry after a reset page: {redo.detail}",
                                       store_words=redo.store_words)
                continue
            break  # no decision (or a second reset): the bag says whether it worked
        part = (re.search(r"product=([^&]+)", self.d.current_url) or [None, ""])[1]
        if outcome == "attach":
            proceed = self._css("button[data-autom=proceed]", visible=True)
            if proceed:  # 'Review Bag'
                self._press(proceed[0])
                self._wait(lambda: "/shop/bag" in self.d.current_url, self.add_wait_s)
        if "/shop/bag" not in self.d.current_url:
            self.d.get(self.cart_url)
        self._wait(lambda: self.lines() or re.search(r"Your bag is empty", self.body_text()), 15)
        lines = self.lines()
        mine = [x for x in lines if not title or _norm(x["title"]) == _norm(title)]
        if not mine:
            return self.result(step, FAILED, f"After Add to Bag ({outcome or 'no change'} on {url0[:100]}) Apple's bag "
                                             f"does not show {title or 'the item'}.", lines=lines, outcome=outcome)
        return self.result(step, OK, f"{mine[0]['title']} is in Apple's bag ({len(lines)} line(s)).",
                           title=mine[0]["title"], part_number=part.upper(), lines=lines, outcome=outcome)

    # --- bag ----------------------------------------------------------------------------------------------------
    def lines(self) -> List[Dict[str, Any]]:
        out = self._js(_JS_LINES) or []
        for x in out:
            nums = [int(o) for o in x["options"] if o.isdigit()]
            x["max"] = max(nums) if nums else None
            x["open_ended"] = any(o.endswith("+") for o in x["options"])
        return out

    def bag_alert(self) -> str:
        return (self._js("const e=document.querySelector('[data-autom=bag-error-message]');"
                         "return e ? (e.innerText || e.textContent || '').replace(/\\s+/g,' ').trim() : ''") or "").strip()

    def _bag_state(self) -> str:
        return json.dumps([[x["title"], x["quantity"]] for x in self.lines()] + [self.bag_alert()])

    def open_cart(self) -> StepResult:
        step = "open_cart"
        self.d.get(self.cart_url)
        seen = self._wait(lambda: self.lines() or re.search(r"Your bag is empty", self.body_text()))
        bot = self._bot(step)
        if bot:
            return bot
        if not seen:
            return self.result(step, PAGE_CHANGED, "Apple's bag shows neither items nor 'Your bag is empty'.")
        lines = self.lines()
        total = BAG_TOTAL_RX.search(self.body_text())
        alert = self.bag_alert()
        self._bag_total = total.group(1) if total else ""
        return self.result(step, OK, (f"Bag: {len(lines)} line(s)" + (f", total {total.group(1)}" if total else "")
                                      if lines else "Your bag is empty."),
                           store_words=alert, lines=lines, empty=not lines, total=total.group(1) if total else "",
                           alert=alert)

    def _is_keep(self, line_title: str, keep_title: str) -> bool:
        if not keep_title:
            return False
        if _norm(line_title) == _norm(keep_title):
            return True
        w = parse_wanted({"title": keep_title})
        return bool(w["model"]) and _norm(line_title) == _norm(apple_title(w["model"], w["storage"], w["colour"]))

    def clean_cart(self, keep_title: str) -> StepResult:
        step = "clean_cart"
        from selenium.webdriver.common.by import By
        if not self._css("[data-autom=bag-item-name]") and not re.search(r"Your bag is empty", self.body_text()):
            r = self.open_cart()
            if not r.ok:
                return r
        removed = []
        for _ in range(25):  # keeps ONE line of keep_title (Apple splits units into lines), removes everything else
            lines = self.lines()
            keep_i = next((i for i, x in enumerate(lines) if self._is_keep(x["title"], keep_title)), None)
            target = next((x for i, x in enumerate(lines) if i != keep_i), None)
            if target is None:
                break
            if not target["remove_id"]:
                return self.result(step, PAGE_CHANGED, f"No 'Remove' for {target['title']} in Apple's bag.")
            before = self._bag_state()
            self._press(self.d.find_element(By.ID, target["remove_id"]))
            if not self._wait(lambda: self._bag_state() != before):
                return self.result(step, FAILED, f"Pressed Remove on {target['title']} but the bag did not change.",
                                   removed=removed)
            removed.append(target["title"])
        left = self.lines()
        if len(left) > 1 or (left and not self._is_keep(left[0]["title"], keep_title)):
            return self.result(step, FAILED, f"Bag still holds {[x['title'] for x in left]}.", removed=removed)
        self._kept_title = left[0]["title"] if left else ""
        return self.result(step, OK, f"Removed {len(removed)} line(s); bag now "
                                     f"{'holds ' + left[0]['title'] if left else 'is empty'}.",
                           removed=removed, kept=self._kept_title)

    def set_quantity(self, quantity: int) -> StepResult:
        """Apple splits units into separate lines of 1 (seen: choosing 2 made two lines). Total = sum of the lines
        with this title. The line's list (1-2 for iPhone 16; 1-9 and '10+' for iPhone 18 Pro Max) is the limit."""
        step = "set_quantity"
        from selenium.webdriver.common.by import By
        from selenium.webdriver.support.ui import Select
        q = int(quantity or 0)
        if q < 1:
            return self.result(step, FAILED, f"Quantity {quantity} is not a number of phones.")
        lines = self.lines()
        if not lines:
            return self.result(step, FAILED, "Apple's bag is empty - nothing to set a quantity on.")
        title = self._title or self._kept_title or (lines[0]["title"] if len({x["title"] for x in lines}) == 1 else "")
        mine = [x for x in lines if title and _norm(x["title"]) == _norm(title)]
        if not mine:
            return self.result(step, FAILED, f"Cannot tell which bag line to change: {[x['title'] for x in lines]}.")
        mx, open_ended = mine[0]["max"], mine[0]["open_ended"]
        if mx and not open_ended and q > mx:
            return self.result(step, STORE_REFUSED, f"Apple's quantity list for {title} stops at {mx}; {q} wanted. "
                                                    f"(3 x iPhone 16 got 'A maximum of 2 iPhone can be purchased per "
                                                    f"customer' on 18 Dec 2026.)",
                               store_words=self.bag_alert() or f"Quantity for {title}: {' '.join(mine[0]['options'])}",
                               max=mx, options=mine[0]["options"])
        if open_ended and q > 9:
            # TODO(verify): '10+' was listed for iPhone 18 Pro Max but never chosen; what it shows (a typed box?) is
            # not known.
            return self.result(step, UNSUPPORTED, f"{q} needs Apple's '10+' choice, which has not been seen yet.",
                               max=mx, options=mine[0]["options"])
        for _ in range(q + 6):
            lines = self.lines()
            mine = [x for x in lines if _norm(x["title"]) == _norm(title)]
            total = sum(x["quantity"] for x in mine)
            alert = self.bag_alert()
            if alert and LIMIT_RX.search(alert):
                return self.result(step, STORE_REFUSED, f"Apple refused {q} x {title}.", store_words=alert,
                                   quantity=total, lines=len(mine))
            if total == q:
                self._qty = q
                tot = BAG_TOTAL_RX.search(self.body_text())
                self._bag_total = tot.group(1) if tot else self._bag_total
                return self.result(step, OK, f"{title}: {q} in the bag ({len(mine)} line(s)).", store_words=alert,
                                   quantity=total, lines=len(mine), max=mx, open_ended=open_ended)
            before = self._bag_state()
            if total < q:
                line = mine[0]
                new = min(line["quantity"] + (q - total), mx or 9)
                Select(self.d.find_element(By.ID, line["select_id"])).select_by_visible_text(str(new))
            else:
                over = total - q
                big = next((x for x in mine if x["quantity"] > 1), None)
                if big:
                    Select(self.d.find_element(By.ID, big["select_id"])).select_by_visible_text(
                        str(max(1, big["quantity"] - over)))
                else:
                    self._press(self.d.find_element(By.ID, mine[-1]["remove_id"]))
            if not self._wait(lambda: self._bag_state() != before):
                return self.result(step, FAILED, f"Changed the quantity of {title} but Apple's bag did not change.")
        return self.result(step, FAILED, f"Could not bring {title} to {q} (bag shows {total}).")

    def start_checkout(self) -> StepResult:
        step = "start_checkout"
        if not self._css("[data-autom=bag-item-name]"):
            r = self.open_cart()
            if not r.ok:
                return r
        if not self.lines():
            return self.result(step, FAILED, "Apple's bag is empty.")
        alert = self.bag_alert()
        if alert and LIMIT_RX.search(alert):
            return self.result(step, STORE_REFUSED, "Apple blocks checkout until the iPhone quantity is lowered.",
                               store_words=alert)
        btns = self._css("button[data-autom=checkout]", visible=True)
        if not btns:
            return self.result(step, PAGE_CHANGED, "No 'Check Out' button in Apple's bag.")
        url0 = self.d.current_url
        self._press(btns[0])
        self._wait(lambda: self.d.current_url != url0 or self._sign_in_page() or (
            self.bag_alert() and self.bag_alert() != alert), 25)
        bot = self._bot(step)
        if bot:
            return bot
        new_alert = self.bag_alert()
        if new_alert and new_alert != alert:
            return self.result(step, STORE_REFUSED, "Apple did not open checkout.", store_words=new_alert)
        if self._sign_in_page():
            return self.result(step, OK, "Apple opened its secure checkout sign-in page.", page="sign_in",
                               url=self.d.current_url.split("?")[0])
        if self._checkout_page():
            return self.result(step, OK, "Apple opened checkout directly (signed-in profile).", page="checkout",
                               url=self.d.current_url.split("?")[0])
        return self.result(step, PAGE_CHANGED, "After 'Check Out' Apple showed neither sign-in nor checkout.",
                           url=self.d.current_url.split("?")[0])

    def _sign_in_page(self) -> bool:
        return bool(SIGN_IN_PATH in (self.d.current_url or "") or self._css(
            "#aid-auth-widget-iFrame, [data-autom=signinheader], [data-autom=guest-checkout-btn]"))

    def _checkout_page(self) -> bool:
        return bool(("/shop/checkout" in (self.d.current_url or "") and not self._sign_in_page()) or
                    self._css("[data-autom=fulfillment-continue-button]"))

    def sign_in_check(self) -> StepResult:
        step = "sign_in_check"
        if self._sign_in_page():
            words = " ".join(t for t in (
                self._js("return [...document.querySelectorAll('[data-autom=signinheader], .rs-guest-checkout')]"
                         ".map(e=>(e.innerText||e.textContent||'').replace(/\\s+/g,' ').trim())") or []) if t)
            guest = bool(self._css("[data-autom=guest-checkout-btn]"))
            return self.result(step, NEEDS_ACCOUNT,
                               "Apple asks for an Apple Account. " + (
                                   "It also offers 'Continue as Guest' (used only when the run allows a guest "
                                   "checkout with the owner's contact details)." if guest else
                                   "No guest option on this page."),
                               store_words=words or "Sign in for faster checkout.", guest_checkout=guest,
                               guest_button="Continue as Guest" if guest else "")
        if self._checkout_page():
            # TODO(verify with an Apple ID): only the GUEST version of this page was seen ('How would you like to get
            # your order?'); confirm a signed-in profile lands here and not on the sign-in page.
            return self.result(step, OK, "Apple's checkout is open without a sign-in wall.",
                               store_words=(self._js("const h=document.querySelector('h1');return h?h.innerText:''")
                                            or "").strip())
        return self.result(step, PAGE_CHANGED, "Neither Apple's sign-in page nor its checkout is showing.")

    # --- guest checkout (owner approved 19 Dec 2026 ~10:00; walked live 10:17-) ---------------------------------
    STOP_RX = re.compile(r"verification code|enter the code|captcha|sign in with your apple (account|id)", re.I)

    def _stop_prompt(self) -> str:
        """An OTP / CAPTCHA / Apple ID prompt that appeared (elements, not page words: Apple's shipping page always says
        'The courier will send a One-Time Password (OTP)'). Returns its words or ''."""
        return (self._js(r"""
            const vis = e => !!(e && e.offsetParent);
            const otp = [...document.querySelectorAll('input[autocomplete="one-time-code"]')].find(vis);
            if (otp) return 'one-time code box';
            const fr = [...document.querySelectorAll('iframe')].find(f => vis(f) && /captcha|idmsa\.apple\.com/i.test(f.src || ''));
            if (fr) return (fr.title || fr.src || 'captcha / Apple ID frame').slice(0, 120);
            const dlg = [...document.querySelectorAll('[role=dialog],[aria-modal=true]')].find(d => vis(d) &&
                /verification code|enter the code|captcha|sign in with your apple/i.test(d.innerText || ''));
            return dlg ? (dlg.innerText || '').replace(/\s+/g, ' ').trim().slice(0, 200) : '';""") or "").strip()

    def _type(self, el, value: str) -> str:
        """Replaces a box's text (React keeps its own copy, so real key presses, not a value= write)."""
        from selenium.webdriver.common.keys import Keys
        self._js("arguments[0].scrollIntoView({block:'center'})", el)
        el.click()
        el.send_keys(Keys.END)
        el.send_keys(Keys.BACKSPACE * (len(el.get_attribute("value") or "") + 5))
        el.send_keys(value)
        return el.get_attribute("value") or ""

    def _field(self, name: str):
        if name in ("emailAddress", "mobilePhone"):  # the contact box, not 'Share shipping updates with someone else'
            own = self._css(f"input[id*='addressContact'][data-autom=form-field-{name}]", visible=True)
            if own:
                return own[0]
        els = self._css(f"input[data-autom=form-field-{name}], select[data-autom=form-field-{name}]", visible=True)
        return els[0] if els else None

    def _form_errors(self) -> str:
        return " ".join(t for t in (self._js(r"""
            return [...document.querySelectorAll('.form-message-error, .is-error .form-message, [role=alert], .rs-error-message, .form-alert.is-error')]
              .filter(e => e.offsetParent).map(e => (e.innerText || '').replace(/\s+/g, ' ').trim());""") or []) if t)

    def _on_shipping_form(self) -> bool:
        return bool(self._field("firstName")) and bool(self._css("[data-autom=shipping-continue-button]"))

    def _fulfillment_to_shipping(self, step: str) -> Optional[StepResult]:
        """'How would you like to get your order?': 'I'd like it delivered' + the Standard Delivery choice, then
        'Continue to Shipping Address'. Returns a StepResult only when it could not."""
        tabs = [b for b in self._css("button[role=radio]", visible=True) if "delivered" in (b.text or "").lower()]
        if tabs and "selected" not in (tabs[0].get_attribute("class") or ""):
            self._press(tabs[0])
            time.sleep(2)
        opts = self._css("input[type=radio][data-autom^=fulfillment-option-]")
        if opts and not any(self._safe(lambda o=o: o.is_selected()) for o in opts):
            std = [o for o in opts if "standard" in (self._js(
                "const l=document.querySelector('label[for=\"'+arguments[0].id+'\"]');return l?l.innerText:''", o) or "").lower()]
            self._press(std[0] if std else opts[0])
        btn = self._css("[data-autom=fulfillment-continue-button]", visible=True)
        if not btn:
            return self.result(step, PAGE_CHANGED, "No 'Continue to Shipping Address' on Apple's order-options page.")
        self._press(btn[0])
        if not self._wait(lambda: self._on_shipping_form() or self._form_errors(), self.step_wait_s):
            return self.result(step, PAGE_CHANGED, "Apple's shipping form did not open after 'Continue to Shipping "
                                                   "Address'.", url=self.d.current_url.split("?")[0])
        err = self._form_errors()
        if err and not self._on_shipping_form():
            return self.result(step, STORE_REFUSED, "Apple did not accept the delivery choice.", store_words=err)
        return None

    def continue_as_guest(self, contact: Dict[str, Any]) -> StepResult:
        """Presses 'Continue as Guest' (seen 18 Dec 23:50 and 19 Dec 10:17) and goes through 'How would you like to get
        your order?' (I'd like it delivered, Standard Delivery) to the shipping form. Apple asks for the contact (email,
        mobile) on that form, so it is kept here and typed by select_address."""
        step = "continue_as_guest"
        c = dict(contact or {})
        if not (c.get("name") or c.get("first_name")) or not c.get("email") or not c.get("mobile"):
            return self.result(step, FAILED, "Guest checkout needs contact name, email and mobile.")
        self._contact = c
        if not self._on_shipping_form():
            g = self._css("[data-autom=guest-checkout-btn]", visible=True)
            if g:
                self._press(g[0])
                # the sign-in page's own Apple ID frame stays until the page is left: only a prompt AFTER it counts
                self._wait(lambda: self._css("[data-autom=fulfillment-continue-button]") or self._on_shipping_form()
                           or (self._stop_prompt() and not self._sign_in_page()), self.step_wait_s)
            words = "" if self._sign_in_page() else self._stop_prompt()
            if self._sign_in_page() and not self._css("[data-autom=fulfillment-continue-button]"):
                return self.result(step, FAILED, "Pressed 'Continue as Guest' but Apple stayed on the sign-in page.")
            if words and not self._css("[data-autom=fulfillment-continue-button]") and not self._on_shipping_form():
                return self.result(step, NEEDS_ACCOUNT, "Apple asked for a code / sign-in after 'Continue as Guest' - "
                                                        "stopped.", store_words=words)
            if self._css("[data-autom=fulfillment-continue-button]"):
                bad = self._fulfillment_to_shipping(step)
                if bad:
                    return bad
        if not self._on_shipping_form():
            return self.result(step, PAGE_CHANGED, "Not on Apple's guest shipping form after 'Continue as Guest'.",
                               url=self.d.current_url.split("?")[0])
        head = re.search(r"Where should we send your order\?", self.body_text())
        return self.result(step, OK, "Continued as a guest: delivery chosen, Apple's shipping form is open.",
                           store_words=head.group(0) if head else "", page="shipping")

    def select_address(self, address: Dict[str, Any]) -> StepResult:
        """Guest shipping form ('Where should we send your order?', seen 19 Dec 2026 10:18): First Name, Last Name,
        Address Line 1, Address Line 2 (Optional), Landmark (Optional), PIN Code, City, State (a list Apple fills from the
        PIN), Country (India), 'This is a business address' (never ticked), Email Address, India Mobile Number;
        'Continue to Payment'. Signed-in (saved addresses) is not seen yet."""
        step = "select_address"
        from selenium.webdriver.support.ui import Select
        a, c = dict(address or {}), dict(getattr(self, "_contact", {}) or {})
        if not self._on_shipping_form() and self._css("[data-autom=fulfillment-continue-button]"):
            bad = self._fulfillment_to_shipping(step)
            if bad:
                return bad
        if not self._on_shipping_form():
            # TODO(verify with an Apple ID): the signed-in saved-address list has not been seen.
            return self.unsupported(step, "Apple: only the guest shipping form has been seen; this page is not it.")
        name = str(a.get("name") or c.get("name") or "").strip()
        first = str(a.get("first_name") or c.get("first_name") or (name.split()[0] if name else "")).strip()
        last = str(a.get("last_name") or c.get("last_name") or (" ".join(name.split()[1:]) if name else "")).strip()
        line1 = str(a.get("house") or a.get("line1") or a.get("address1") or "").strip()
        line2 = str(a.get("area") or a.get("line2") or a.get("address2") or "").strip()
        landmark = str(a.get("landmark") or "").strip()
        pin = re.sub(r"\D", "", str(a.get("pincode") or a.get("pin") or ""))
        email = str(a.get("email") or c.get("email") or "").strip()
        mobile = re.sub(r"\D", "", str(a.get("mobile") or a.get("phone") or c.get("mobile") or ""))[-10:]
        missing = [k for k, v in (("first name", first), ("last name", last), ("address line 1", line1), ("PIN", pin),
                                  ("email", email), ("mobile", mobile)) if not v]
        if missing:
            return self.result(step, FAILED, f"Missing for Apple's shipping form: {', '.join(missing)}.")
        caps = {f: int((self._field(f).get_attribute("maxlength") or 0) if self._field(f) else 0) or 999
                for f in ("firstName", "lastName", "street", "street2", "street3")}
        if len(first) > caps["firstName"] or len(last) > caps["lastName"]:
            return self.result(step, FAILED, f"Name too long for Apple's boxes (first {caps['firstName']}, last "
                                             f"{caps['lastName']} letters).")
        lines = pack_address_lines(line1, line2, landmark, (caps["street"], caps["street2"], caps["street3"]))
        if lines is None:
            return self.result(step, FAILED, f"The address does not fit Apple's boxes (Address Line 1 {caps['street']}, "
                                             f"Line 2 {caps['street2']}, Landmark {caps['street3']} letters).")
        line1, line2, landmark = lines
        typed = {}
        for fld, val in (("firstName", first), ("lastName", last), ("street", line1), ("street2", line2),
                         ("street3", landmark)):
            el = self._field(fld)
            if el is None:
                if fld in ("street2", "street3"):
                    continue
                return self.result(step, PAGE_CHANGED, f"Apple's shipping form has no '{fld}' box.")
            if val or (el.get_attribute("value") or ""):
                got = self._type(el, val)
                if got != val:
                    return self.result(step, FAILED, f"The {fld} box shows '{got}', not what was typed.")
            typed[fld] = val
        pin_el = self._field("postalCode")
        if pin_el is None:
            return self.result(step, PAGE_CHANGED, "Apple's shipping form has no PIN Code box.")
        if re.sub(r"\D", "", pin_el.get_attribute("value") or "") != pin:
            self._type(pin_el, pin)
            time.sleep(2.5)  # Apple refills the City, State list from the PIN
        sel = self._field("zipLookupCityState")
        city_state = ""
        if sel is not None:
            s_el = Select(sel)
            opts = [o.text.strip() for o in s_el.options if o.text.strip()]
            want_city, want_state = _norm(a.get("city")), _norm(a.get("state"))
            hit = next((o for o in opts if _norm(o.split(",")[0]) == want_city), None)
            if hit:
                s_el.select_by_visible_text(hit)
            elif want_state and not any(_norm(o.split(",")[-1]) == want_state for o in opts):
                return self.result(step, STORE_REFUSED, f"Apple's City, State list for PIN {pin} has no {a.get('state')}.",
                                   store_words=" | ".join(opts), options=opts)
            city_state = s_el.first_selected_option.text.strip()
        for fld, val in (("emailAddress", email), ("mobilePhone", mobile)):
            el = self._field(fld)
            if el is None:
                return self.result(step, PAGE_CHANGED, f"Apple's shipping form has no '{fld}' box.")
            got = self._type(el, val)
            if re.sub(r"\s", "", got) != val:
                return self.result(step, FAILED, f"The {fld} box shows '{got}', not what was typed.")
        biz = self._field("isBusinessAddress")
        if biz is not None and biz.is_selected():
            return self.result(step, FAILED, "'This is a business address' is ticked - this adapter never ticks it.")
        before_err = self._form_errors()
        self._press(self._css("[data-autom=shipping-continue-button]", visible=True)[0])
        self._wait(lambda: self._payment_page() or (self._form_errors() and self._form_errors() != before_err)
                   or self._stop_prompt(), self.step_wait_s)
        if self._payment_page():
            self._ship_pin = pin
            return self.result(step, OK, f"Guest shipping address entered (City, State: {city_state}); Apple opened "
                                         f"the payment step.", city_state=city_state, page="payment", lines=typed,
                               url=self.d.current_url.split("?")[0] + "?" + (self.d.current_url.split("?") + [""])[1][:30])
        err = self._form_errors()
        stop = self._stop_prompt()
        if stop and not err:
            return self.result(step, NEEDS_ACCOUNT, "Apple asked for a code / sign-in after the address - stopped.",
                               store_words=stop)
        return self.result(step, STORE_REFUSED if err else PAGE_CHANGED,
                           "Apple did not move on to payment after 'Continue to Payment'.", store_words=err,
                           city_state=city_state, url=self.d.current_url.split("?")[0])

    def _payment_page(self) -> bool:  # 'Payment Details — Secure Checkout', /in/shop/checkout?_s=Billing-init
        return "_s=Billing" in (self.d.current_url or "") or bool(self._css("input[data-autom^=checkout-billingOptions-]"))

    _JS_PAYMENT = r"""
      const lab = e => { const l = e.id ? document.querySelector('label[for="' + CSS.escape(e.id) + '"]') : null;
                         return ((l && (l.innerText || l.textContent)) || '').replace(/\s+/g, ' ').trim(); };
      const heads = [...document.querySelectorAll('h2, h3, h4')].filter(h => /^Pay (in full|over time)/i.test((h.innerText || h.textContent || '').trim()));
      const head = e => { let t = ''; for (const h of heads)  // 'Pay in full.' / 'Pay over time.': the last heading above
                            if (h.compareDocumentPosition(e) & Node.DOCUMENT_POSITION_FOLLOWING) t = (h.innerText || h.textContent).trim();
                          return t; };
      const pay = [...document.querySelectorAll('input[type=radio][data-autom^="checkout-billingOptions-"]')].map(e => ({
          code: e.getAttribute('data-autom').replace('checkout-billingOptions-', ''), label: lab(e),
          group: head(e), checked: !!e.checked, disabled: !!e.disabled}));
      const inv = [...document.querySelectorAll('input[type=radio][name="checkout.billing.invoiceSelector.selectedInvoice"]')]
          .map(e => ({autom: e.getAttribute('data-autom'), label: lab(e), checked: !!e.checked}));
      const btn = document.querySelector('[data-autom=continue-button-review]');
      const tot = document.querySelector('[data-autom=companionbar-button]');
      return {pay, inv, button: btn ? (btn.innerText || btn.textContent).replace(/\s+/g, ' ').trim() : '',
              total_text: tot ? (tot.innerText || tot.textContent).replace(/\s+/g, ' ').trim() : '',
              card_fields: document.querySelectorAll('input[name*="cardNumber" i], input[data-autom*="card-number" i], iframe[title*="card" i]').length};"""

    # payment methods as Apple labels them (seen 19 Dec 2026 10:21): code -> words a request may use
    PAYMENT_CODES = {"CREDIT": ("card", "cards", "credit card", "debit card", "credit or debit card", "credit/debit card"),
                     "NET_BANKING": ("net banking", "netbanking", "internet banking", "nb"),
                     "UPI": ("upi",),
                     "CREDIT_EMI": ("emi", "credit card emi", "credit emi", "card emi"),
                     "DEBIT_EMI": ("debit emi", "debit card emi")}
    COD_WORDS = ("cod", "cash on delivery", "pay on delivery", "cash")
    GSTIN_RX = re.compile(r"^\d{2}[A-Z]{5}\d{4}[A-Z][1-9A-Z]Z[0-9A-Z]$")
    _GST_BOX = "input[id$='invoiceSelector.enterpriseInvoice.corporateId']"

    def _payment_state(self, wait: bool = True) -> Dict[str, Any]:
        """The payment choices, invoice choices, button and total. Waits (step_wait_s) for the choices to be drawn: the
        URL says _s=Billing a moment before they are (19 Dec 2026 10:31)."""
        st = (self._wait(lambda: (lambda x: x if x.get("pay") else None)(self._js(self._JS_PAYMENT) or {}),
                         self.step_wait_s) if wait else None) or self._js(self._JS_PAYMENT) or {}
        for m in st.get("pay", []):
            m["name"] = re.split(r"\s*(?=Visa\b)", m["label"])[0].strip() or m["code"]
        for i in st.get("inv", []):
            i["name"] = re.split(r"\s*(?=Select and enter)", i["label"])[0].strip()
        m = re.search(r"₹\s?[\d,]+(?:\.\d+)?", st.get("total_text", ""))
        st["total"] = m.group(0) if m else ""
        return st

    def gst_state(self) -> Dict[str, Any]:
        """The GSTIN box (shown after 'Business Invoice'): value, whether Apple marks it invalid, Apple's words under it.
        Seen 19 Dec 2026 11:58: 'Shipping and billing address must be in the same state, which must match your
        GSTIN-registered state.' until a payment option (and with it the billing address) was chosen; then cleared."""
        return self._js("""const g = document.querySelector(arguments[0]); if (!g) return {};
            const words = (g.getAttribute('aria-describedby') || '').split(/\\s+/).filter(Boolean)
              .map(i => { const e = document.getElementById(i); return e ? (e.innerText || '').trim() : ''; }).filter(Boolean);
            const inv = [...document.querySelectorAll('input[name="checkout.billing.invoiceSelector.selectedInvoice"]')]
              .find(e => e.checked);
            return {value: g.value, invalid: g.getAttribute('aria-invalid') === 'true', words: words.join(' '),
                    invoice: inv ? inv.getAttribute('data-autom') : ''};""", self._GST_BOX) or {}

    def card_form(self) -> Dict[str, Any]:
        """Where Apple's card boxes are once 'Credit or Debit Card' is chosen (19 Dec 2026 12:00, guest): plain page
        inputs, no iframes - Card Number (data-autom card-number-input, cc-number, max 23), Expiration MM/YY
        (expiration-input, cc-exp), CVV (security-code-input, cc-csc, max 4); no cardholder-name box; no 'save card'
        option. Read-only: never types into them."""
        info = self._js("""const f = (sel) => { const e = document.querySelector(sel); if (!e) return null;
                const l = e.id ? document.querySelector('label[for="' + CSS.escape(e.id) + '"]') : null;
                return {id: e.id, data_autom: e.getAttribute('data-autom') || '', autocomplete: e.getAttribute('autocomplete') || '',
                        maxlength: e.getAttribute('maxlength') || '', label: l ? (l.innerText || l.textContent || '').trim() : '',
                        visible: !!e.offsetParent, empty: !e.value}; };
            const name = document.querySelector('input[autocomplete="cc-name"], input[id$="cardHolderName"], input[data-autom*="name-on-card"]');
            const save = [...document.querySelectorAll('label, span, p')].map(e => (e.innerText || '').trim())
                .find(t => /save (this |your )?card/i.test(t) && t.length < 120) || '';
            return {number: f('input[data-autom=card-number-input]'), expiry: f('input[data-autom=expiration-input]'),
                    cvv: f('input[data-autom=security-code-input]'), name: name ? {id: name.id} : null,
                    iframes: [...document.querySelectorAll('iframe')].filter(i => /card|payment|pci/i.test((i.title || '') + (i.src || '') + (i.name || ''))).map(i => i.title || i.src),
                    save_card_text: save};""") or {}
        info["found"] = bool(info.get("number") and info.get("expiry") and info.get("cvv"))
        return info

    def _shown_after_choice(self, code: str) -> Dict[str, Any]:
        """What a chosen payment option shows (seen 19 Dec 2026 11:58-12:00)."""
        out = self._js("""const t = s => (s || '').replace(/\\s+/g, ' ').trim();
            const ship = [...document.querySelectorAll('input[data-autom=shippingAddressCheckbox]')].find(e => e.offsetParent
                || (e.labels && [...e.labels].some(l => l.offsetParent)));
            const shown = e => !!(e && (e.offsetParent || (e.labels && [...e.labels].some(l => l.offsetParent))));
            const banks = [...document.querySelectorAll('input[name=netBankingSelector]')].filter(shown).map(e => e.getAttribute('data-autom') || '');
            const more = [...document.querySelectorAll('select[data-autom=additional-bank-options]')].find(shown);
            const body = t(document.body.innerText);
            const upi = (body.match(/After you place your order, you will be prompted to scan a QR code[^.]*\\.[^.]*\\./) || [''])[0];
            return {billing_uses_shipping: ship ? ship.checked : null, featured_banks: banks,
                    additional_banks: more ? [...more.options].map(o => t(o.text)).filter(x => x && !/^Additional Banks$/i.test(x)) : [],
                    upi_note: upi,
                    net_banking_note: (body.match(/Select a featured bank or choose from Additional Banks\\./) || [''])[0],
                    card_heading: (body.match(/Enter your card information:/) || [''])[0]};""") or {}
        # each option's details only for the option chosen: the others' sections stay in the page (hidden / closing)
        if code != "UPI":
            out["upi_note"] = ""
        if code != "NET_BANKING":
            out.update(featured_banks=[], additional_banks=[], net_banking_note="")
        if code != "CREDIT":
            out["card_heading"] = ""
        if code == "CREDIT":
            out["card_form"] = self.card_form()
        return out

    def read_payment_methods(self) -> StepResult:
        """Read-only. Apple's payment step (19 Dec 2026 10:21, guest): 'How do you want to pay?' - Pay in full.: Credit
        or Debit Card (Visa, Mastercard, AMEX, Discover, Diners Club, RuPay), Net Banking, UPI; Pay over time.: Credit
        Card EMI, Debit EMI. 'What kind of invoice do you want?': Consumer Invoice / Business Invoice ('Select and enter
        your GSTIN ...'). Button 'Review Your Order'. Nothing is pressed here."""
        step = "read_payment_methods"
        if not self._wait(self._payment_page, 10):
            return self.result(step, PAGE_CHANGED, "Not on Apple's payment step ('How do you want to pay?').")
        st = self._payment_state()
        if not st.get("pay"):
            return self.result(step, PAGE_CHANGED, "Apple's payment step lists no payment choices.")
        names = [m["name"] for m in st["pay"]]
        return self.result(step, OK, f"Apple lists: {', '.join(names)}; invoice: "
                                     f"{', '.join(i['name'] for i in st['inv']) or 'none'}; "
                                     f"button '{st['button']}'; total {st['total'] or '?'}.",
                           methods=names, method_details=st["pay"], invoice_options=st["inv"],
                           gst_option=any("gstin" in i["label"].lower() for i in st["inv"]),
                           button=st["button"], total=st["total"])

    def select_payment(self, method: str) -> StepResult:
        """Chooses ONE payment option on Apple's payment step and reports what it shows (live 19 Dec 2026 11:58-12:00):
        UPI -> the QR-code note + billing address; Net Banking -> 'Select a featured bank or choose from Additional
        Banks.' (State Bank of India, HDFC Bank - Retail, ICICI Bank, Axis Bank + an 'Additional Banks' list); Card ->
        'Enter your card information:' Card Number / Expiration MM/YY / CVV. Never types card / UPI / bank data, never
        picks a bank, never presses 'Review Your Order'. Apple India has no cash on delivery."""
        step = "select_payment"
        want = re.sub(r"\s+", " ", str(method or "").strip().lower())
        if want in self.COD_WORDS:
            offered = [m["name"] for m in self._payment_state().get("pay", [])] if self._payment_page() else list(
                self.payment_methods_seen)
            return self.result(step, STORE_REFUSED, "Apple India has no Cash on Delivery: its payment step lists only "
                                                    f"{', '.join(offered)}.", store_words="How do you want to pay? " +
                               ", ".join(offered), methods=offered)
        if not self._payment_page():
            return self.result(step, PAGE_CHANGED, "Not on Apple's payment step.")
        code = next((c for c, words in self.PAYMENT_CODES.items() if want == c.lower() or want in words), "")
        st = self._payment_state()
        offered = {m["code"]: m for m in st.get("pay", [])}
        if not code or code not in offered:
            return self.result(step, FAILED, f"Apple does not offer '{method}' here; it offers "
                                             f"{', '.join(m['name'] for m in offered.values())}.",
                               methods=[m["name"] for m in offered.values()])
        if offered[code]["disabled"]:
            return self.result(step, STORE_REFUSED, f"Apple greys out '{offered[code]['name']}'.",
                               store_words=offered[code]["label"])
        sel = f'input[data-autom="checkout-billingOptions-{code}"]'
        for attempt in (1, 2):
            how = self._press_input(self._css(sel)[0])
            if self._wait(lambda: any(m["checked"] for m in self._payment_state(wait=False).get("pay", [])
                                      if m["code"] == code), 6):
                break
            self.log(f"[Apple] payment option {code} not selected after a press via {how}; pressing once more", "INFO")
        else:
            return self.result(step, FAILED, f"Pressed '{offered[code]['name']}' twice but Apple did not select it.")
        # the option's own section (banks / card boxes / billing address) is drawn after the press, and only once it is
        # on screen (19 Dec 2026 12:05: the bank list was missing until scrolled to)
        expect = {"NET_BANKING": "input[name=netBankingSelector]", "CREDIT": "input[data-autom=card-number-input]",
                  "UPI": "input[data-autom=shippingAddressCheckbox]"}.get(code)
        self._js("arguments[0].scrollIntoView({block:'start'})", self._css(sel)[0])
        if expect and not self._wait(lambda: self._css(expect), 8):
            self._js("window.scrollBy(0, 300)")
            self._wait(lambda: self._css(expect), 4)
        shown = self._shown_after_choice(code)
        gst = self.gst_state()
        btn = self._payment_state(wait=False).get("button", "")
        if gst.get("invoice") == "fapiao-invoice-option-1-radio" and gst.get("invalid"):
            return self.result(step, STORE_REFUSED, "Apple does not accept the GSTIN with this billing address.",
                               store_words=gst.get("words", ""), method=offered[code]["name"], code=code, shown=shown)
        bank = ""
        if code == "NET_BANKING":
            want_bank = str(self.req.get("bank") or self.req.get("net_banking_bank") or
                            (method.split(":", 1)[1] if ":" in str(method) else "")).strip()
            if want_bank:
                bad = self._pick_bank(step, want_bank, shown)
                if isinstance(bad, StepResult):
                    return bad
                bank = bad
        self._pay_name, self._bank = offered[code]["name"], bank
        what = {"UPI": shown.get("upi_note") or "UPI chosen",
                "NET_BANKING": f"{shown.get('net_banking_note')} Featured: {', '.join(shown.get('featured_banks', []))}; "
                               f"{len(shown.get('additional_banks', []))} more in 'Additional Banks' "
                               f"({'bank picked: ' + bank if bank else 'no bank picked'})",
                "CREDIT": "card boxes shown: Card Number, Expiration MM/YY, CVV (nothing typed)"
                          if shown.get("card_form", {}).get("found") else "card boxes not found"}.get(code, "chosen")
        return self.result(step, OK, f"'{offered[code]['name']}' chosen on Apple's payment step: {what}. Button "
                                     f"'{btn}' (not pressed).", method=offered[code]["name"], code=code, shown=shown,
                           button=btn, gst=gst, bank=bank)

    BANK_ALIASES = {"sbi": "State Bank of India", "hdfc": "HDFC Bank - Retail", "icici": "ICICI Bank", "axis": "Axis Bank"}

    def _pick_bank(self, step: str, want: str, shown: Dict[str, Any]):
        """Net Banking bank: a featured radio (name=netBankingSelector, data-autom = the bank's name) or the 'Additional
        Banks' list. Returns the bank's name, or a StepResult when Apple does not list it."""
        from selenium.webdriver.support.ui import Select
        name = self.BANK_ALIASES.get(want.lower(), want)
        featured = shown.get("featured_banks", [])
        hit = next((b for b in featured if _norm(b) == _norm(name)), "")
        if hit:
            el = self._css(f'input[name=netBankingSelector][data-autom="{hit}"]')
            if el and not el[0].is_selected():
                self._press_input(el[0])
            if not self._wait(lambda: self._css(f'input[name=netBankingSelector][data-autom="{hit}"]')[0].is_selected(), 6):
                return self.result(step, FAILED, f"Pressed bank '{hit}' but Apple did not select it.")
            return hit
        more = shown.get("additional_banks", [])
        hit = next((b for b in more if _norm(b) == _norm(name)), "")
        if not hit:
            return self.result(step, FAILED, f"Apple's Net Banking list has no '{want}'. Featured: {', '.join(featured)}.",
                               featured_banks=featured, additional_banks=more)
        sel = [e for e in self._css("select[data-autom=additional-bank-options]") if self._safe(lambda e=e: e.is_displayed())]
        Select(sel[0]).select_by_visible_text(hit)  # TODO(verify live): the Additional Banks list was only read, not used
        return hit


    def _review_page(self) -> bool:  # 'Review Order — Secure Checkout', /in/shop/checkout?_s=Review (19 Dec 2026)
        return "_s=Review" in (self.d.current_url or "") or bool(self._css("[data-autom=continue-button-placeOrder]",
                                                                            visible=True))

    def read_review(self) -> Dict[str, Any]:
        """Apple's review page (live 19 Dec 2026 13:2x, guest, Net Banking - State Bank of India): 'Ready to place your
        order? Let's make sure everything's right.', delivery ('Delivers Tomorrow Express Delivery'), the item and
        quantity, Shipping Details, 'Pay with: Net Banking – State Bank of India', billing address, 'Your Total' (Bag
        Subtotal / Shipping / Total), a Terms & Conditions checkbox and the final button 'Continue to Net Banking
        Payment' (data-autom continue-button-placeOrder). Read only."""
        info = self._js(r"""const t = s => (s || '').replace(/\s+/g, ' ').trim();
            const body = t(document.body.innerText);
            const grab = (rx) => { const m = body.match(rx); return m ? t(m[1] || m[0]) : ''; };
            const btn = document.querySelector('[data-autom=continue-button-placeOrder]');
            const terms = document.querySelector('input[data-autom$="termsCheckbox"], input[id$="termsCheckbox"]');
            const tl = terms && terms.id ? document.querySelector('label[for="' + CSS.escape(terms.id) + '"]') : null;
            return {heading: grab(/Ready to place your order\?[^.]*\./), button: btn ? t(btn.innerText) : '',
                    button_disabled: btn ? !!btn.disabled : null,
                    delivery: grab(/(Delivers [A-Z][^]*?Delivery)(?= Change shipping method)/),
                    pay_with: grab(/Payment Details Change (?:Pay with: )?(.*?) (?:GSTIN:|Billing address:)/),
                    business_name: grab(/Business Name: (.*?) Billing address:/),
                    items: [...body.matchAll(/Quantity for (.+?) (\d+) (₹[\d,.]+)/g)].map(m => ({title: m[1], quantity: +m[2], price: m[3]})),
                    ship_to: grab(/Shipping Details Change (?:Delivers to: )?(.*?) (?:Contact information:|Payment Details)/),
                    boxes: [...document.querySelectorAll('input[type=checkbox]')].filter(e => e.offsetParent ||
                              (e.labels && [...e.labels].some(l => l.offsetParent))).map(e => {
                        const l = e.id ? document.querySelector('label[for="' + CSS.escape(e.id) + '"]') : null;
                        return {id: e.id, autom: e.getAttribute('data-autom') || '', checked: !!e.checked,
                                label: t(l ? (l.innerText || l.textContent) : (e.getAttribute('aria-label') || ''))}; }),
                    total_text: grab(/Your Total (.*?) Terms/), gstin: grab(/GSTIN:? ?([0-9A-Z]{15})/),
                    invoice: grab(/(Business Invoice|Consumer Invoice)/),
                    terms_label: tl ? t(tl.innerText) : '', terms_checked: terms ? !!terms.checked : null,
                    agree_note: grab(/By clicking [^.]*\./)};""") or {}
        m = re.search(r"Total\s*(₹[\d,]+(?:\.\d+)?)\s*$", info.get("total_text", "")) or re.search(
            r"Total\s*(₹[\d,]+(?:\.\d+)?)", info.get("total_text", "").split("Shipping")[-1])
        info["total"] = m.group(1) if m else ""
        info["heading"] = re.sub(r"\?(?=\S)", "? ", info.get("heading", ""))  # a line break in Apple's layout
        return info

    def _gst_dialog(self) -> Dict[str, Any]:
        """'Please verify your GSTIN details.' (19 Dec 2026, after 'Review Your Order' with Business Invoice): Apple shows
        the GSTIN and the Business Name it found for it, with 'Use these details for my invoice' / 'Go back and update my
        GSTIN'."""
        d = self._js(r"""const ok = document.querySelector('[id$="invoiceOverlay.continueWithSelectedInvoice"]');
            if (!ok || !ok.offsetParent) return null;
            let box = ok; for (let i = 0; i < 8 && box.parentElement; i++) { box = box.parentElement;
                if (/Please verify your GSTIN/.test(box.innerText || '')) break; }
            const back = [...box.querySelectorAll('button')].find(b => /Go back and update my GSTIN/i.test(b.innerText || ''));
            return {text: (box.innerText || '').replace(/[ \t]+/g, ' ').trim(), ok_id: ok.id, back_id: back ? back.id : '',
                    ok_text: (ok.innerText || '').trim(), back_text: back ? (back.innerText || '').trim() : ''};""")
        if not d:
            return {}
        g = re.search(r"GSTIN:\s*([0-9A-Z]{15})", d["text"])
        n = re.search(r"Business Name:\s*(.+?)\s*(?:\n|Use these details|$)", d["text"])
        h = re.search(r"Please verify your GSTIN details\.", d["text"])
        d.update(gstin=g.group(1) if g else "", business_name=n.group(1).strip() if n else "", heading=h.group(0) if h else "")
        return d

    @staticmethod
    def _name_key(s: str) -> str:
        s = re.sub(r"[^a-z0-9 ]", " ", str(s or "").lower())
        s = re.sub(r"\bpvt\b", "private", re.sub(r"\bltd\b", "limited", s))
        return re.sub(r"\s+", "", s)

    def _expected_gst_name(self, gstin: str) -> str:
        if self._gst_name:
            return self._gst_name
        try:  # the app's own registry (accounts.json "_gst_registry"), read only
            from accounts import gst_registry
            return gst_registry().get(gstin, "")
        except Exception:  # noqa: BLE001
            return ""

    def _handle_gst_dialog(self, step: str, dlg: Dict[str, Any]) -> Optional[StepResult]:
        """Presses 'Use these details for my invoice' ONLY when Apple's GSTIN equals the requested one and its Business
        Name matches the expected name (request / app registry; case, punctuation, Pvt/Ltd insensitive). Otherwise
        'Go back and update my GSTIN' and STORE_REFUSED with Apple's name. Returns None when confirmed."""
        from selenium.webdriver.common.by import By
        want_gstin = self._gstin or (self.gst_state().get("value") or "").upper()
        want_name = self._expected_gst_name(want_gstin)
        same = bool(want_gstin) and dlg.get("gstin") == want_gstin and bool(want_name) and \
            self._name_key(dlg.get("business_name")) == self._name_key(want_name)
        shown = {k: dlg.get(k, "") for k in ("heading", "gstin", "business_name", "ok_text", "back_text")}
        if same:
            self._press(self.d.find_element(By.ID, dlg["ok_id"]))
            self.log(f"[Apple] GSTIN {dlg['gstin']} confirmed as '{dlg['business_name']}'", "INFO")
            self._gst_confirmed = shown
            return None
        # 'Go back and update my GSTIN' has no id (19 Dec 2026 13:25): found by its words
        back = ([self.d.find_element(By.ID, dlg["back_id"])] if dlg.get("back_id") else
                [b for b in self.d.find_elements(By.XPATH, "//button[normalize-space()='Go back and update my GSTIN']")
                 if self._safe(lambda b=b: b.is_displayed())])
        if back:
            self._press(back[0])
        why = ("no expected business name to compare (request or app registry)" if not want_name else
               f"Apple's name '{dlg.get('business_name')}' does not match '{want_name}'" if dlg.get("gstin") == want_gstin
               else f"Apple shows GSTIN {dlg.get('gstin')}, not {want_gstin}")
        return self.result(step, STORE_REFUSED, f"GSTIN not confirmed: {why}; pressed 'Go back and update my GSTIN'.",
                           store_words=dlg.get("text", "")[:400], gst_dialog=shown, expected_name=want_name)

    def final_review(self) -> StepResult:
        """FINAL_STEP. With UPI or Net Banking chosen it presses 'Review Your Order' (owner approved 19 Dec 2026: it is
        not the order button), confirms Apple's GSTIN dialog when it matches, and stops on Apple's review page with the
        final button ('Continue to Net Banking Payment' / ...) NEVER pressed. With a card (needs card details) or
        nothing chosen it stops on the payment step. Test-only: the order is never placed."""
        step = "final_review"
        if self._review_page():
            return self._review_result(step)
        if not self._payment_page():
            return self.result(step, PAGE_CHANGED, "Not on Apple's payment step.")
        st = self._payment_state()
        if not st.get("button"):
            return self.result(step, PAGE_CHANGED, "No 'Review Your Order' button on Apple's payment step.")
        chosen = next((m for m in st.get("pay", []) if m["checked"]), None)
        gst = self.gst_state()
        invoice = next((i["name"] for i in st.get("inv", []) if i["checked"]), "")
        if gst.get("invoice") == "fapiao-invoice-option-1-radio" and gst.get("invalid"):
            return self.result(step, STORE_REFUSED, "Apple marks the GSTIN as not accepted.", store_words=gst.get("words", ""),
                               total=st["total"], button=st["button"], payment_chosen=chosen["name"] if chosen else "",
                               invoice=invoice)
        here = dict(total=st["total"], button=st["button"], payment_chosen=chosen["name"] if chosen else "",
                    invoice=invoice, gstin=gst.get("value", ""), page="payment")
        if not chosen or chosen["code"] not in ("UPI", "NET_BANKING"):
            return self.result(step, FINAL_STEP, f"Stopped on the payment step: total {st['total'] or '?'}; "
                                                 f"{'payment ' + repr(chosen['name']) + ' needs details, so ' if chosen else ''}"
                                                 f"'{st['button']}' not pressed.", **here)
        btn = self._css("[data-autom=continue-button-review]", visible=True)
        if not btn or not re.fullmatch(r"\s*Review Your Order\s*", btn[0].text or ""):
            return self.result(step, PAGE_CHANGED, "Apple's 'Review Your Order' button is not where it was.", **here)
        self._press(btn[0])
        dlg_seen: Dict[str, Any] = {}
        got = self._wait(lambda: ("review" if self._review_page() else "gst" if self._gst_dialog() else
                                  "error" if self._form_errors() else None), self.step_wait_s)
        if got == "gst":  # 'Please verify your GSTIN details.' (Business Invoice)
            dlg_seen = self._gst_dialog()
            bad = self._handle_gst_dialog(step, dlg_seen)
            if bad:
                return bad
            # 19 Dec 2026 13:3x: the window stays up while Apple works, then the review page opens - one press only
            self._wait(lambda: not self._gst_dialog(), self.step_wait_s)
            self._wait(lambda: self._review_page() or self._form_errors(), self.step_wait_s)
        if self._review_page():
            return self._review_result(step, gst_dialog=dlg_seen)
        err = self._form_errors()
        return self.result(step, STORE_REFUSED if err else PAGE_CHANGED,
                           "Apple did not open its review page after 'Review Your Order'.", store_words=err, **here)

    # checkbox kinds (owner rule 19 Dec 2026, all stores): tick ONLY the store's purchase Terms & Conditions of Sale box;
    # never tick (and untick if pre-ticked) save-card, marketing / newsletter, subscriptions, protection / AppleCare,
    # trade-in boxes
    TERMS_RX = re.compile(r"terms\s+(and|&)\s+conditions.{0,40}\bof\s+sale|conditions\s+of\s+sale", re.I)
    NEVER_TICK_RX = re.compile(r"save (this |my |your )?card|remember (this |my )?card|newsletter|marketing|promotion|"
                               r"offers|subscri|applecare|protection|insurance|trade.?in|send me|email me|sms|whatsapp",
                               re.I)

    def _review_checks(self, info: Dict[str, Any], check_payment: bool = True) -> List[str]:
        """What on Apple's review page differs from what this run asked for / saw (empty = all the same).
        check_payment=False (card path, 27 Dec 2026): Apple's card wording on the review page has not been seen, so
        the payment line is not compared; item, quantity, total, GSTIN, business name and delivery PIN still are."""
        bad: List[str] = []
        items = info.get("items") or []
        title = self._title
        mine = [i for i in items if not title or _norm(i["title"]) == _norm(title)]
        if title and not mine:
            bad.append(f"item: Apple shows {[i['title'] for i in items]}, expected {title}")
        if len(items) > len(mine):
            bad.append(f"other items on the order: {[i['title'] for i in items if i not in mine]}")
        want_qty = self._qty or int(self.req.get("quantity") or 1)
        got_qty = sum(i["quantity"] for i in mine)
        if mine and got_qty != want_qty:
            bad.append(f"quantity: Apple shows {got_qty}, expected {want_qty}")
        page_total, bag_total = _amount(info.get("total")), _amount(self._bag_total)
        if bag_total is not None and page_total is not None and abs(page_total - bag_total) > 0.005:
            bad.append(f"total: Apple shows {info['total']}, the bag said {self._bag_total}")
        want_max = self.req.get("max_total")
        if want_max and page_total is not None:
            if page_total > float(want_max):
                bad.append(f"total {info['total']} is above the allowed {want_max}")
        if (self._gstin or "") != (info.get("gstin") or ""):
            bad.append(f"GSTIN: Apple shows '{info.get('gstin') or 'none'}', expected '{self._gstin or 'none'}'")
        if self._gstin:
            want_name = self._expected_gst_name(self._gstin)
            if not want_name or self._name_key(want_name) != self._name_key(info.get("business_name")):
                bad.append(f"business name: Apple shows '{info.get('business_name')}', expected '{want_name or '?'}'")
        if check_payment and self._pay_name and _norm(self._pay_name) not in _norm(info.get("pay_with")):
            bad.append(f"payment: Apple shows '{info.get('pay_with')}', expected {self._pay_name}")
        if check_payment and self._bank and _norm(self._bank) not in _norm(info.get("pay_with")):
            bad.append(f"bank: Apple shows '{info.get('pay_with')}', expected {self._bank}")
        if self._ship_pin and self._ship_pin not in (info.get("ship_to") or ""):
            bad.append(f"delivery address: PIN {self._ship_pin} not in '{info.get('ship_to')}'")
        return bad

    def _set_review_boxes(self) -> Dict[str, Any]:
        """Ticks the Terms & Conditions of Sale box (only it); unticks pre-ticked boxes of the never-tick kinds; leaves
        unknown boxes alone and reports them."""
        from selenium.webdriver.common.by import By
        done = {"terms_ticked": False, "unticked": [], "left_alone": [], "terms_label": ""}
        for box in self.read_review().get("boxes", []):
            el = self.d.find_element(By.ID, box["id"]) if box["id"] else None
            if el is None:
                continue
            if self.TERMS_RX.search(box["label"]) and not self.NEVER_TICK_RX.search(box["label"]):
                done["terms_label"] = box["label"]
                if not el.is_selected():
                    self._press_input(el)
                done["terms_ticked"] = bool(self._wait(lambda: el.is_selected(), 6))
            elif self.NEVER_TICK_RX.search(box["label"]):
                if el.is_selected():
                    self._press_input(el)
                    done["unticked"].append(box["label"][:80])
            else:
                done["left_alone"].append({"label": box["label"][:80], "checked": box["checked"]})
        return done

    def _review_result(self, step: str, check_payment: bool = True, **extra) -> StepResult:
        info = self.read_review()
        if not info.get("button"):
            return self.result(step, PAGE_CHANGED, "Apple's review page has no final button.", review=info)
        bad = self._review_checks(info, check_payment=check_payment)
        if bad:  # nothing is ticked on a page that does not match the request
            return self.result(step, STORE_REFUSED, "Apple's review page does not match the request: " + "; ".join(bad),
                               store_words=info.get("heading", ""), page="review", mismatches=bad, review=info, **extra)
        boxes = self._set_review_boxes()
        if not boxes["terms_ticked"]:
            return self.result(step, PAGE_CHANGED, "Could not tick Apple's Terms & Conditions of Sale box.",
                               page="review", boxes=boxes, review=info, **extra)
        info = self.read_review()
        return self.result(step, FINAL_STEP, f"One click before ordering: {info.get('items')[0]['title'] if info.get('items') else ''}"
                                             f" x{sum(i['quantity'] for i in info.get('items') or [])}, total "
                                             f"{info.get('total') or '?'}, {info.get('pay_with') or 'payment ?'}"
                                             f"{', GSTIN ' + info['gstin'] if info.get('gstin') else ''}; Terms of Sale "
                                             f"ticked; final button '{info['button']}' (NOT pressed).",
                           store_words=info.get("heading", ""), page="review", button=info["button"],
                           total=info.get("total", ""), payment_chosen=info.get("pay_with", ""), boxes=boxes,
                           review=info, **extra)

    def set_gst(self, gst_number: str, business_name: str = "") -> StepResult:
        """Apple's payment step (live 19 Dec 2026 11:57): 'What kind of invoice do you want?' -> 'Business Invoice'
        shows ONE box, 'GSTIN' (max 15) and 'Important note: The state registered with your GSTIN must match with the
        state of both your delivery and billing addresses.' No company-name box was shown. Until a payment option is
        chosen (which brings the billing address) Apple writes under the box 'Shipping and billing address must be in the
        same state, which must match your GSTIN-registered state.'; select_payment / final_review re-check it."""
        step = "set_gst"
        gstin = re.sub(r"\s", "", str(gst_number or "")).upper()
        if not self.GSTIN_RX.match(gstin):
            return self.result(step, FAILED, f"'{gst_number}' is not a 15-character GSTIN.")
        if not self._payment_page():
            return self.result(step, PAGE_CHANGED, "Not on Apple's payment step (the invoice choice is there).")
        biz = self._css("input[data-autom=fapiao-invoice-option-1-radio]")
        if not biz:
            return self.result(step, PAGE_CHANGED, "No 'Business Invoice' choice on Apple's payment step.")
        if not biz[0].is_selected():
            self._press_input(biz[0])
        box = self._wait(lambda: next(iter(self._css(self._GST_BOX, visible=True)), None), 10)
        if not box:
            return self.result(step, PAGE_CHANGED, "'Business Invoice' chosen but no GSTIN box appeared.")
        from selenium.webdriver.common.keys import Keys
        self._gstin, self._gst_name = gstin, str(business_name or "").strip()
        got = self._type(box, gstin)
        if got.upper() != gstin:
            return self.result(step, FAILED, f"The GSTIN box shows '{got}', not {gstin}.")
        box.send_keys(Keys.TAB)
        time.sleep(2)
        company = self._css("input[id*='ompanyName' i], input[data-autom*='company' i]", visible=True)
        if company:
            # TODO(verify live): never seen on 19 Dec 2026; typed only when the request gives the business name.
            if not business_name:
                return self.result(step, FAILED, "Apple also asks for the company name, and none was given.")
            self._type(company[0], business_name)
        gst = self.gst_state()
        state_rule = "must be in the same state" in gst.get("words", "")
        chosen = any(m["checked"] for m in self._payment_state(wait=False).get("pay", []))
        if gst.get("invalid") and not (state_rule and not chosen):
            return self.result(step, STORE_REFUSED, f"Apple does not accept GSTIN {gstin}.", store_words=gst.get("words", ""))
        return self.result(step, OK, f"Business Invoice with GSTIN {gstin} entered" + (
            "; Apple checks its state against the billing address, which appears once a payment option is chosen"
            if gst.get("invalid") else "; Apple shows no error") + ".", store_words=gst.get("words", ""), gstin=gstin,
                           pending_state_check=bool(gst.get("invalid")), company_box=bool(company))
