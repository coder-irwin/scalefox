"""
Croma payment step.

Observed on croma.com on 7 Dec 2026 (iPhone 17, Testapuri 110001 address, account 1):
  /checkout  -> "Proceed To Payment" (a div.btn-payment-checkout or a button)
  /payment   -> an "Additional Offers" pop-up (bank offers) covers the page; its X is
                button.paymentOffer-closeButton-hotfix
             -> the payment methods load inside a Juspay iframe (payments.juspay.in/payment-page/client/croma),
                0 x 0 until the pop-up is closed, then ~735 x 600 within about 3 s:
                "Credit / Debit Cards | EMI on Cards | UPI | Netbanking" (no Cash on Delivery)
             -> UPI tab: "Pay by any UPI app ... Generate QR Code"
             -> Cards tab: "Enter card number here", "MM/YY", "CVV", "Place Order & Pay"
             -> the main page shows "Payable amount: ₹95,079.00" (price + delivery)
Clicks inside the frame use element-based pointer actions: coordinate clicks (CDP) are page-relative and miss
inside an iframe. "Generate QR Code" and "Place Order & Pay" are final steps: review_guard pauses for approval.

17 Dec 2026 (live recon, profile 4, Mastercard 1111, 14:08): after 'Place Order & Pay' (₹218) Juspay showed
'Secure your card with Mastercard ... Secure & Pay / Opt out for now' inside its frame and nothing declined it; the
run was set to 'awaiting bank' while the window never left croma.com/payment (Croma's page itself says 'Instant
discount ... applied on the bank verification (OTP) page', which the generic OTP finders read as a bank page), and
at 14:08:49 the page showed the empty card form again. Now: the prompt is declined ('Opt out for now'), the run waits
for the window to really leave Croma (or a new window / bank frame), and Croma's own answer (failure wording, or the
card form back empty) ends the run honestly with 'Nothing was paid'.
"""

import re
import time

import captcha_guard
import logging
from typing import Dict, Any, Optional, Tuple
from urllib.parse import urlparse
from selenium.webdriver.common.by import By
from selenium.webdriver.common.action_chains import ActionChains

from .base_payment import (_CVV_LEN_JS, _SAVED_CARD_JS, _SAVE_CARD_DECLINE_JS, BasePaymentSystem, SAVE_CARD_DECLINE_RE,
                           SAVE_CARD_KEEP_RE, SAVE_CARD_PROMPT_RE, bank_names, card_has_full_details, card_last4,
                           card_not_saved_error, get_configured_card, stop_if_card_check, wait_for_person_cvv,
                           click_pay_button)

logger = logging.getLogger("CromaPaymentSystem")

CROMA_HOST = "croma"
JUSPAY_SRC = "juspay"
TAB_LABELS = {
    "upi": "UPI",
    "cards": "Credit / Debit Cards",
    "emi": "EMI on Cards",
    "netbanking": "Netbanking",
}
# 17 Dec 2026: the tabs, the QR control and the pay button are matched by wording, not by exact text, so 'Credit/Debit
# Card', 'Net Banking' or 'Place Order and Pay' still match (Juspay re-skins the payment page per merchant).
TAB_PATTERNS = {
    "upi": r"^upi$",
    "cards": r"^(?:credit\s*/\s*debit|debit\s*/\s*credit|credit\s*(?:or|&|and)\s*debit)\s*cards?$",
    "emi": r"^emi(?:\s+on\s+(?:credit\s+|debit\s+)?cards?)?$",
    "netbanking": r"^net\s*-?\s*banking$",
}
QR_PATTERN = r"^generate\s+(?:the\s+)?qr(?:\s+code)?$"
PAY_PATTERN = r"^place\s+order\s*(?:&|and)\s*pay(?:\s*(?:₹|rs\.?)\s*[\d,]+(?:\.\d+)?)?$"
CARD_FORM_PATTERN = r"enter\s+(?:debit|credit)\s*/\s*(?:credit|debit)\s+card\s+details"
# 17 Dec 2026 14:08:32 (live, Mastercard 1111, croma_140832_step.png): after 'Place Order & Pay' Juspay showed a modal
# 'Secure your card with Mastercard · As per RBI guidelines ... · Secure & Pay / Opt out for now' INSIDE its frame.
# 'Opt out for now' is not in the shared decline list, so nothing declined it. It is the decline here ('Secure & Pay'
# is never pressed: SAVE_CARD_KEEP_RE vetoes 'secure ... card' / 'save card' wording).
CROMA_DECLINE_RE = re.compile(SAVE_CARD_DECLINE_RE.pattern + r"|opt[\s-]*out(?:\s+for\s+now)?", re.I)
# Words a bank / Juspay / Croma use when a card payment did not go through (shown back on Croma's payment page).
BOUNCE_RE = re.compile(
    r"(?:payment (?:has )?(?:failed|declined|unsuccessful|was declined|was not successful|could not be (?:completed|processed))"
    r"|transaction (?:has )?(?:failed|declined|cancell?ed|was declined|was not successful|could not be (?:completed|processed))"
    r"|authentication (?:failed|unsuccessful|was not successful)|declined by (?:your |the )?(?:bank|issuer)"
    r"|insufficient (?:funds|balance)|could not be processed|please try (?:again|another payment (?:method|option)))[^\n]{0,120}",
    re.I)
# A bank / 3-D Secure page opened INSIDE the store page (rare on Juspay; top-level redirects are the usual shape).
_ACS_FRAME_JS = r"""
const vis = e => { const r = e.getBoundingClientRect(); const st = getComputedStyle(e);
  return r.width >= 200 && r.height >= 150 && st.visibility !== 'hidden' && st.display !== 'none'; };
const skip = arguments[0];  // Croma's own Juspay payment frame is never the bank
return [...document.querySelectorAll('iframe')].some(f => f !== skip && vis(f) && /acs|3ds|threeds|authenticat|otp|\/txns/i.test(f.src || '')
  && !/payment-page|recaptcha|google/i.test(f.src || ''));
"""
# The first visible element whose own (short) text matches the pattern, deepest first (the label, not its row).
_TEXT_LEAF_JS = r"""
const re = new RegExp(arguments[0], 'i');
const vis = e => { const r = e.getBoundingClientRect(); const st = getComputedStyle(e);
  return r.width > 4 && r.height > 4 && st.visibility !== 'hidden' && st.display !== 'none' && Number(st.opacity) !== 0; };
const norm = e => (e.innerText || e.value || '').replace(/\s+/g, ' ').trim();
const all = [...document.querySelectorAll('body *')].filter(e => { const t = norm(e); return t && t.length <= 60 && re.test(t) && vis(e); });
const leaf = all.filter(e => !all.some(o => o !== e && e.contains(o)));
return leaf[0] || null;
"""
# Card inputs by placeholder / name / id / aria-label / autocomplete (live 16 Dec: cc-number 'Enter card number here',
# cc-exp 'MM/YY', cc-csc 'CVV'). Lengths only: card values are never read back.
_FIELD_JS = r"""
const re = new RegExp(arguments[0], 'i');
const vis = e => { const r = e.getBoundingClientRect(); const st = getComputedStyle(e);
  return r.width > 4 && r.height > 4 && st.visibility !== 'hidden' && st.display !== 'none'; };
return [...document.querySelectorAll('input')].find(i => vis(i) && !i.disabled && !/hidden|checkbox|radio/.test(i.type)
  && re.test([i.placeholder, i.name, i.id, i.getAttribute('aria-label'), i.autocomplete].join(' '))) || null;
"""
FIELD_NUMBER = r"card\s*number|cc-number|cardnum"
FIELD_EXPIRY = r"mm\s*/\s*yy|expir|cc-exp"
FIELD_CVV = r"cvv|cvc|cc-csc|security\s*code"
_FIELD_LENGTHS_JS = r"""
const vis = e => { const r = e.getBoundingClientRect(); const st = getComputedStyle(e);
  return r.width > 4 && r.height > 4 && st.visibility !== 'hidden' && st.display !== 'none'; };
const find = re => [...document.querySelectorAll('input')].find(i => vis(i) && re.test([i.placeholder, i.name, i.id,
  i.getAttribute('aria-label'), i.autocomplete].join(' ')));
const n = find(new RegExp(arguments[0], 'i')), c = find(new RegExp(arguments[1], 'i'));
return {number: n ? (n.value || '').replace(/\s/g, '').length : -1, cvv: c ? (c.value || '').length : -1};
"""
_PAY_ENABLED_JS = r"""
const el = arguments[0]; if (!el) return false;
const b = el.closest('button, [role=button], input[type=submit]') || el;
return !b.disabled && b.getAttribute('aria-disabled') !== 'true';
"""
# The offers pop-up's close control when its class name changes ('paymentOffer-closeButton-hotfix' is a hotfix class).
# 29 Dec 2026 (live): seconds to wait for Croma's Juspay payment frame (its page can stay blank ~30 s, then an offers
# pop-up covers it); the pop-up is closed whenever it shows during this wait.
CROMA_JUSPAY_WAIT = 75.0

_OFFERS_CLOSE_JS = r"""
const vis = e => { const r = e.getBoundingClientRect(); const st = getComputedStyle(e);
  return r.width > 4 && r.height > 4 && st.visibility !== 'hidden' && st.display !== 'none'; };
const boxes = [...document.querySelectorAll('[role=dialog], [class*=modal i], [class*=popup i], [class*=offer i]')]
  .filter(b => vis(b) && /offers?/i.test(b.innerText || ''));
for (const b of boxes) {
  const c = [...b.querySelectorAll('button, [role=button], span, div, img, svg')].find(e => vis(e)
    && (/close/i.test([e.getAttribute('aria-label'), typeof e.className === 'string' ? e.className : '', e.getAttribute('alt')].join(' '))
        || /^[×✕x]$/i.test((e.innerText || '').trim())));
  if (c) return c;
}
return null;
"""


# 17 Dec 2026: last automatic way to press Juspay's PrestoDOM 'Opt out for now' (pointer, mouse and touch events).
_PRESS_EVENTS_JS = r"""const el = arguments[0]; const r = el.getBoundingClientRect();
const o = {bubbles: true, cancelable: true, composed: true, clientX: r.left + r.width / 2, clientY: r.top + r.height / 2, button: 0};
for (const t of ['pointerover', 'pointerenter', 'mouseover', 'pointerdown', 'mousedown']) el.dispatchEvent(new (t.startsWith('pointer') ? PointerEvent : MouseEvent)(t, o));
for (const t of ['pointerup', 'mouseup']) el.dispatchEvent(new (t.startsWith('pointer') ? PointerEvent : MouseEvent)(t, o));
el.dispatchEvent(new MouseEvent('click', o));
try { const tp = new Touch({identifier: 1, target: el, clientX: o.clientX, clientY: o.clientY});
  el.dispatchEvent(new TouchEvent('touchstart', {bubbles: true, cancelable: true, touches: [tp], changedTouches: [tp]}));
  el.dispatchEvent(new TouchEvent('touchend', {bubbles: true, cancelable: true, touches: [], changedTouches: [tp]})); } catch (e) {}
return true;"""


class CromaPaymentSystem(BasePaymentSystem):
    store_host = CROMA_HOST  # the window is 'on Croma' while its host contains this (replica tests use 127.0.0.1)

    def __init__(self):
        super().__init__("Croma")

    # ----------------------------------------------------------------- helpers
    @staticmethod
    def _visible_leaf(driver, text: str):
        for el in driver.find_elements(By.XPATH, f"//*[normalize-space(.)='{text}']"):
            try:
                if el.is_displayed() and not el.find_elements(By.XPATH, f".//*[normalize-space(.)='{text}']"):
                    return el
            except Exception:
                continue
        return None

    @staticmethod
    def _find_text(driver, pattern: str):
        """Visible element whose own short text matches pattern (deepest match) in the CURRENT document, or None."""
        try:
            return driver.execute_script(_TEXT_LEAF_JS, pattern)
        except Exception:  # noqa: BLE001
            return None

    @staticmethod
    def _click(driver, el) -> None:
        driver.execute_script("arguments[0].scrollIntoView({block: 'center'});", el)
        time.sleep(0.2)
        try:
            ActionChains(driver).move_to_element(el).click().perform()
        except Exception:
            el.click()

    def _frame_click(self, driver, el) -> bool:
        """Click inside the Juspay frame. click_element_hard's CDP click uses frame-relative coordinates as if they
        were page coordinates and misses inside an iframe (see the module note), so an element-based click is used."""
        try:
            self._click(driver, el)
            return True
        except Exception as exc:  # noqa: BLE001
            if type(exc).__name__ == "AutomationCancelled":
                raise
            try:
                driver.execute_script("arguments[0].click();", el)
                return True
            except Exception as exc2:  # noqa: BLE001
                if type(exc2).__name__ == "AutomationCancelled":
                    raise
                return False

    def _reach_payment_page(self, driver, engine) -> None:
        for attempt in range(25):
            url = (driver.current_url or "").lower()
            if "/payment" in url:
                return
            if "/cart" in url and attempt in (6, 16):
                # 8 Dec 2026: once, Croma sent the shipping step back to the cart. Go through Checkout again - unless a
                # GSTIN was set on that shipping step (it would be lost silently).
                if (getattr(engine, "run_context", None) or {}).get("gst_verified_in_cart"):
                    raise RuntimeError("Croma went back to the cart after the shipping step, so the GST number set there "
                                       "is gone. Nothing was ordered; start again.")
                engine.log("Croma went back to the cart; pressing Checkout again.", "WARNING")
                for el in driver.find_elements(By.XPATH, "//button[normalize-space(.)='Checkout']"):
                    if el.is_displayed():
                        self._click(driver, el)
                        break
            if "/checkout" in url and attempt in (5, 10, 15, 20):  # still on shipping: press "Proceed To Payment" again
                for el in driver.find_elements(By.CSS_SELECTOR, "div.btn-payment-checkout, button"):
                    try:
                        if el.is_displayed() and re.search(r"proceed\s*to\s*payment", el.text or "", re.I):
                            self._click(driver, el)
                            break
                    except Exception:
                        continue
            time.sleep(1)
        raise RuntimeError(f"Croma did not open its payment page (still on {driver.current_url}). Nothing was ordered.")

    def _payable_amount(self, driver) -> str:
        text = driver.execute_script("return document.body ? document.body.innerText : ''") or ""
        m = re.search(r"payable\s*amount\s*:?\s*(₹\s*[\d,]+(?:\.\d+)?)", text, re.I)
        return m.group(1).replace(" ", "") if m else ""

    def _close_offers(self, driver) -> bool:
        closers = [b for b in driver.find_elements(By.CSS_SELECTOR, "button.paymentOffer-closeButton-hotfix") if b.is_displayed()]
        if not closers:
            try:
                el = driver.execute_script(_OFFERS_CLOSE_JS)
            except Exception:  # noqa: BLE001
                el = None
            closers = [el] if el is not None else []
        if closers:
            self._click(driver, closers[0])
            return True
        return False

    def _open_juspay(self, driver, engine):
        """Close the offers pop-up, wait for the Juspay payment frame and switch into it.

        29 Dec 2026 (live, profile 4): Croma's payment page stayed blank ~30 s, THEN drew the 'Applied Offers' pop-up
        (button.paymentOffer-closeButton-hotfix) over the Juspay frame. The old code looked for the pop-up only in the
        first 10 s, so the frame wait ran out behind it. Now the pop-up is closed whenever it shows during the wait,
        and the wait (real time) is longer."""
        frame = None
        closed = 0
        deadline = time.monotonic() + CROMA_JUSPAY_WAIT
        while True:
            frame = self._juspay_frame(driver)
            if frame:
                break
            if closed < 5 and self._close_offers(driver):
                closed += 1
                engine.log("Closed Croma's 'Additional Offers' pop-up.", "INFO")
                time.sleep(1.5)
                continue
            if time.monotonic() >= deadline:
                break
            time.sleep(1)
        if not frame:
            raise RuntimeError("Croma's payment options (Juspay) did not load. Nothing was ordered.")
        payable = self._payable_amount(driver)
        if payable:
            context = getattr(engine, "run_context", None)
            if isinstance(context, dict):
                context["checkout_total_text"] = payable  # the approval pause shows it (frame has no total)
            engine.log(f"Croma payable amount: {payable}.", "INFO")
        driver.switch_to.frame(frame)
        for _ in range(20):
            if self._find_text(driver, TAB_PATTERNS["upi"]) or self._find_text(driver, TAB_PATTERNS["cards"]):
                return payable
            time.sleep(1)
        driver.switch_to.default_content()
        raise RuntimeError("Croma's payment frame opened but showed no payment methods. Nothing was ordered.")

    @staticmethod
    def _juspay_frame(driver):
        for f in driver.find_elements(By.TAG_NAME, "iframe"):
            try:
                if JUSPAY_SRC in (f.get_attribute("src") or "") and f.rect.get("height", 0) > 100:
                    return f
            except Exception:
                continue
        return None

    def _select_tab(self, driver, key: str) -> None:
        tab = self._find_text(driver, TAB_PATTERNS[key]) or self._visible_leaf(driver, TAB_LABELS[key])
        if not tab:
            raise RuntimeError(f"Croma's payment page has no '{TAB_LABELS[key]}' option. Nothing was ordered.")
        self._click(driver, tab)
        time.sleep(2)

    def _bank_tile(self, driver, bank: str):
        """Exact bank name first ('HDFC'), then a list entry starting with it ('Kotak' -> 'Kotak Bank')."""
        names = bank_names(bank)
        for name in names:
            tile = self._visible_leaf(driver, name)
            if tile is not None:
                return tile
        for name in names:
            for el in driver.find_elements(By.XPATH, "//*[self::button or self::div or self::span or self::li]"):
                try:
                    text = (el.text or "").strip()
                    if text.lower().startswith(name.lower()) and len(text) < 40 and el.is_displayed() \
                            and not el.find_elements(By.XPATH, "./*[string-length(normalize-space(.)) > 0]"):
                        return el
                except Exception:
                    continue
        return None

    def _fill(self, driver, placeholder_re: str, value: str) -> bool:
        """Type into the visible input whose placeholder / name / id / aria-label / autocomplete matches."""
        try:
            el = driver.execute_script(_FIELD_JS, placeholder_re)
        except Exception:  # noqa: BLE001
            el = None
        if el is None:
            return False
        try:
            el.clear()
            el.send_keys(value)
            return True
        except Exception:  # noqa: BLE001
            return False

    # ----------------------------------------------------------------- after Pay
    def _page_texts(self, driver) -> str:
        """Visible text of Croma's page and of the Juspay frame. Leaves the driver in the top document."""
        parts = []
        try:
            driver.switch_to.default_content()
            parts.append(driver.execute_script("return document.body ? document.body.innerText : ''") or "")
            frame = self._juspay_frame(driver)
            if frame is not None:
                driver.switch_to.frame(frame)
                parts.append(driver.execute_script("return document.body ? document.body.innerText : ''") or "")
        except Exception:  # noqa: BLE001
            pass
        finally:
            try:
                driver.switch_to.default_content()
            except Exception:  # noqa: BLE001
                pass
        return "\n".join(parts)

    # 17 Dec 2026 14:55 live (croma profile 4): Juspay's 'Opt out for now' is a PrestoDOM div (role=button) and 20
    # element clicks in a row left the pop-up open (screens identical for 40 s). Each further try uses another way to
    # press it; the one that closes the pop-up is logged. After all of them the person is asked (live view).
    DECLINE_METHODS = ("element", "mouse", "keyboard", "events")

    def _press_decline(self, driver, el, method: str, frame_xy=(0.0, 0.0)) -> bool:
        """Press the decline control in the CURRENT (Juspay) document with one method; True when it was sent."""
        try:
            target = driver.execute_script("return arguments[0].closest('[role=button],button') || arguments[0];", el) or el
        except Exception:  # noqa: BLE001
            target = el
        if method == "element":
            return self._frame_click(driver, target)
        try:
            if method == "mouse":
                r = driver.execute_script("const r = arguments[0].getBoundingClientRect(); return [r.left, r.top, r.width, r.height];", target)
                x = int(frame_xy[0] + r[0] + r[2] / 2)
                y = int(frame_xy[1] + r[1] + r[3] / 2)
                for kind in ("mouseMoved", "mousePressed", "mouseReleased"):
                    params = {"type": kind, "x": x, "y": y}
                    if kind != "mouseMoved":
                        params.update(button="left", clickCount=1)
                    driver.execute_cdp_cmd("Input.dispatchMouseEvent", params)
                    time.sleep(0.06)
                return True
            if method == "keyboard":
                driver.execute_script("arguments[0].focus();", target)
                for key, code, vk, text in (("Enter", "Enter", 13, "\r"), (" ", "Space", 32, " ")):
                    driver.execute_cdp_cmd("Input.dispatchKeyEvent", {"type": "keyDown", "key": key, "code": code,
                                                                     "windowsVirtualKeyCode": vk, "text": text})
                    driver.execute_cdp_cmd("Input.dispatchKeyEvent", {"type": "keyUp", "key": key, "code": code,
                                                                     "windowsVirtualKeyCode": vk})
                    time.sleep(0.3)
                return True
            if method == "events":
                driver.execute_script(_PRESS_EVENTS_JS, target)
                return True
        except Exception as exc:  # noqa: BLE001
            if type(exc).__name__ == "AutomationCancelled":
                raise
        return False

    def _decline_save_prompt(self, driver, method: str = "element", frame_xy=(0.0, 0.0)) -> str:
        """Decline a 'save / secure your card' prompt in the CURRENT document ('Opt out for now' on Croma); returns the
        label clicked, '' when there is no such prompt. 'Secure & Pay' / 'Save card' are never clicked."""
        try:
            el = driver.execute_script(_SAVE_CARD_DECLINE_JS, SAVE_CARD_PROMPT_RE.pattern, CROMA_DECLINE_RE.pattern,
                                       SAVE_CARD_KEEP_RE.pattern)
        except Exception:  # noqa: BLE001
            el = None
        if el is None:
            return ""
        try:
            label = " ".join(str(driver.execute_script("return arguments[0].innerText || arguments[0].value || ''", el)).split())
        except Exception:  # noqa: BLE001
            label = ""
        return (label or "decline") if self._press_decline(driver, el, method, frame_xy) else ""

    def _after_pay(self, driver, engine, handles_before, baseline: str, had_card: bool = True,
                   store_host: str = CROMA_HOST, seconds: float = 45.0, presses: int = 1) -> Tuple[str, str]:
        """From 'Place Order & Pay' (or a bank tile) to the person's step. Returns (where, words):
          'bank'    - the bank / gateway page is open (top window left Croma, a new window, or a bank frame on Croma)
          'paid'    - an order-confirmation page
          'bounced' - Croma's payment page shows failure wording that was not there before, or the card form we
                      filled came back empty for 6 s (14:08:49 live: the empty 'Enter Debit / Credit Card Details' form)
          'stuck'   - still on Croma's payment page after `seconds` with neither of the above
        A 'save / secure your card' prompt is declined on the way and Pay is pressed again (at most `presses` times)
        only while the form still holds the card. Croma's own page is never read for an OTP box: it says 'Instant
        discount ... applied on the bank verification (OTP) page', which the generic OTP finders take for a bank."""
        from upi_watch import PAID_URL_RE
        end = time.time() + seconds
        pressed, declined_at, empty_since, prompt = 0, 0.0, 0.0, False
        declines, handed_off, closed_logged = 0, False, False
        before = set(handles_before or [])
        while time.time() < end:
            if hasattr(engine, "raise_if_cancelled"):
                engine.raise_if_cancelled()
            try:
                driver.switch_to.default_content()
                handles = list(driver.window_handles)
            except Exception:  # noqa: BLE001
                handles = []
            fresh = [h for h in handles if h not in before]
            if fresh and before:
                driver.switch_to.window(fresh[-1])  # the watcher only follows windows that appear AFTER it started
                engine.log("Croma opened the payment in a new window (bank page).", "INFO")
                return "bank", ""
            try:
                url = driver.current_url or ""
            except Exception:  # noqa: BLE001
                url = ""
            host = (urlparse(url).hostname or "").lower()
            on_store = (store_host in host) if host else True
            if not on_store:
                if PAID_URL_RE.search(url):
                    return "paid", ""
                # Off Croma: Juspay's redirect / the bank's 3-D Secure page. The shared settle step presses a
                # gateway's own Pay and stops at the OTP box / bank login; if the window comes back to Croma within
                # the time, the loop goes on and reads Croma's answer.
                from .base_payment import settle_after_pay
                where = settle_after_pay(driver, engine, store_host, seconds=min(6.0, max(1.0, end - time.time())))
                try:
                    driver.switch_to.default_content()
                    host_now = (urlparse(driver.current_url or "").hostname or "").lower()
                except Exception:  # noqa: BLE001
                    host_now = host
                if host_now and store_host in host_now:
                    continue
                if where == "bank" or time.time() >= end - 0.5:
                    return "bank", ""
                continue
            if PAID_URL_RE.search(url):
                return "paid", ""
            try:
                if driver.execute_script(_ACS_FRAME_JS, self._juspay_frame(driver)):
                    return "bank", ""
            except Exception:  # noqa: BLE001
                pass
            text = self._page_texts(driver)
            new_words = [m.group(0).strip() for m in BOUNCE_RE.finditer(text) if m.group(0).strip() not in (baseline or "")]
            if new_words:
                return "bounced", new_words[0][:160]
            frame = self._juspay_frame(driver)
            prompt = False
            lengths: Dict[str, int] = {}
            if frame is not None:
                try:
                    frame_xy = tuple(driver.execute_script(
                        "const r = arguments[0].getBoundingClientRect(); return [r.left + arguments[0].clientLeft, r.top + arguments[0].clientTop];",
                        frame) or (0.0, 0.0))
                except Exception:  # noqa: BLE001
                    frame_xy = (0.0, 0.0)
                try:
                    driver.switch_to.frame(frame)
                    try:
                        if driver.execute_script(_ACS_FRAME_JS, None):
                            return "bank", ""
                    except Exception:  # noqa: BLE001
                        pass
                    if declines and not closed_logged:
                        try:
                            still = driver.execute_script(_SAVE_CARD_DECLINE_JS, SAVE_CARD_PROMPT_RE.pattern,
                                                          CROMA_DECLINE_RE.pattern, SAVE_CARD_KEEP_RE.pattern) is not None
                        except Exception:  # noqa: BLE001
                            still = True
                        if not still:
                            closed_logged = True
                            engine.log(f"Croma's 'Secure your card' prompt closed (pressed by {self.DECLINE_METHODS[min(declines, len(self.DECLINE_METHODS)) - 1]}).", "INFO")
                    if not handed_off and declines >= len(self.DECLINE_METHODS):
                        try:
                            still = driver.execute_script(_SAVE_CARD_DECLINE_JS, SAVE_CARD_PROMPT_RE.pattern,
                                                          CROMA_DECLINE_RE.pattern, SAVE_CARD_KEEP_RE.pattern) is not None
                        except Exception:  # noqa: BLE001
                            still = False
                        if still:
                            handed_off = True
                            end = max(end, time.time() + 180.0)
                            engine.log("Croma's 'Secure your card' pop-up did not close for the app. Please click 'Opt out "
                                       "for now' in the live view (or the Croma window); the app takes over again at the "
                                       "bank page.", "HANDOFF")
                    label = "" if handed_off else self._decline_save_prompt(
                        driver, self.DECLINE_METHODS[min(declines, len(self.DECLINE_METHODS) - 1)], frame_xy)
                    if label:
                        method = self.DECLINE_METHODS[min(declines, len(self.DECLINE_METHODS) - 1)]
                        declines += 1
                        closed_logged = False
                        engine.log(f"Declined Croma's 'Secure your card' prompt ('{label}', {method}); the card is not saved.", "ACTION")
                        declined_at = time.time()
                        time.sleep(2.0)
                        continue
                    try:
                        prompt = driver.execute_script(_SAVE_CARD_DECLINE_JS, SAVE_CARD_PROMPT_RE.pattern,
                                                       CROMA_DECLINE_RE.pattern, SAVE_CARD_KEEP_RE.pattern) is not None
                        lengths = driver.execute_script(_FIELD_LENGTHS_JS, FIELD_NUMBER, FIELD_CVV) or {}
                    except Exception:  # noqa: BLE001
                        lengths = {}
                    if had_card and not prompt and lengths:
                        number_len, cvv_len = int(lengths.get("number", -1)), int(lengths.get("cvv", -1))
                        emptied = number_len == 0 or (number_len < 0 and cvv_len == 0)
                        if emptied:
                            empty_since = empty_since or time.time()
                            if time.time() - empty_since >= 6.0:
                                return "bounced", ""
                        else:
                            empty_since = 0.0
                            # the prompt was declined but Juspay stayed on the filled form: press Pay once more
                            if declined_at and time.time() - declined_at >= 3.0 and pressed < presses:
                                pay = self._find_text(driver, PAY_PATTERN)
                                if pay is not None and driver.execute_script(_PAY_ENABLED_JS, pay) and self._frame_click(driver, pay):
                                    pressed += 1
                                    declined_at = 0.0
                                    engine.log("Pressed 'Place Order & Pay' again after the card prompt.", "ACTION")
                                    time.sleep(2.0)
                                    continue
                finally:
                    try:
                        driver.switch_to.default_content()
                    except Exception:  # noqa: BLE001
                        pass
            time.sleep(1.0)
        return "stuck", ("Croma's 'Secure your card' prompt is still open" if prompt else "")

    @staticmethod
    def bank_step_bounced(url: str, text: str, store_host: str = CROMA_HOST) -> str:
        """For the bank watcher (upi_watch), only AFTER the bank step began: Croma's payment page with its card form
        back = the payment did not go through (17 Dec 2026 14:08:49, croma_140849_bank_answer.png). Returns the honest
        reason ('' = not that page), quoting the bank's / Croma's words when the page carries any."""
        parsed = urlparse(url or "")
        host = (parsed.hostname or "").lower()
        if not host or store_host not in host or not (parsed.path or "").lower().startswith("/payment"):
            return ""
        flat = " ".join(str(text or "").split())
        if not re.search(CARD_FORM_PATTERN + r"|place\s+order\s*(?:&|and)\s*pay|credit\s*/\s*debit\s+cards?", flat, re.I):
            return ""
        said = BOUNCE_RE.search(flat)
        if said:
            return f"the bank did not approve it; Croma's payment page is back saying '{said.group(0).strip()[:140]}'"
        return "the bank did not approve it; Croma's payment page came back with its card form after the bank step"

    # ----------------------------------------------------------------- main
    def process_payment(
        self,
        driver,
        engine,
        product_name: str,
        payment_method: str = "cards",
        upi_id: str = "",
        card_index: int = 0,
        custom_card: Optional[Dict[str, Any]] = None,
        gst_number: str = "",
        customer_info: Optional[Dict[str, Any]] = None
    ) -> bool:
        with engine.lock:
            engine.state["current_step"] = 5
            engine.state["progress"] = 90

        p_meth = (payment_method or "cards").lower()
        if p_meth in {"cod", "cash", "cash_on_delivery"}:
            raise RuntimeError("Croma does not offer Cash on Delivery here (its payment page lists Cards, EMI, UPI and "
                               "Netbanking only). Nothing was ordered.")

        self._reach_payment_page(driver, engine)
        captcha_guard.wait_for_person(driver, engine, "the payment page")
        engine.log(f"Arrived on Croma payment page ({driver.current_url}). Payment option: '{p_meth.upper()}'.", "ACTION")
        from order_log import note_store_address
        note_store_address(engine, driver)  # 17 Dec 2026: blank 'Delivery address' rows
        payable = self._open_juspay(driver, engine)
        try:
            # ---------------- UPI: Generate QR Code (guarded final step) ----------------
            if "upi" in p_meth:
                self._select_tab(driver, "upi")
                qr = self._find_text(driver, QR_PATTERN) or self._visible_leaf(driver, "Generate QR Code")
                if not qr:
                    raise RuntimeError("Croma's UPI option did not show 'Generate QR Code'. Nothing was ordered.")
                engine.log("Croma UPI selected. 'Generate QR Code' is the final step; the QR goes to the dashboard.", "ACTION")
                driver.switch_to.default_content()
                baseline = self._page_texts(driver)
                driver.switch_to.frame(self._juspay_frame(driver))
                qr = self._find_text(driver, QR_PATTERN) or qr
                self._click(driver, qr)  # review_guard pauses here until the person approves
                driver.switch_to.default_content()
                # 17 Dec 2026: same end-state convention as the card path: say what Croma shows, never a QR that is not there
                import upi_watch
                shown = False
                for _ in range(10):
                    if upi_watch.capture_qr(driver):
                        shown = True
                        break
                    said = [m.group(0).strip() for m in BOUNCE_RE.finditer(self._page_texts(driver))
                            if m.group(0).strip() not in baseline]
                    if said:
                        raise RuntimeError(f"Croma did not show a UPI QR: it says '{said[0][:140]}'. Nothing was paid.")
                    time.sleep(1)
                if not shown:
                    engine.log("Croma's UPI QR is not on screen yet; the watcher keeps looking for it.", "WARNING")
                with engine.lock:
                    engine.state["status"] = "awaiting_upi_qr"
                    engine.state["upi_qr_active"] = True
                engine.finish_flow(
                    success=True,
                    status_title="Awaiting UPI payment",
                    reason=f"Croma: UPI QR generated{f' for {payable}' if payable else ''}. Scan and pay in a UPI app.",
                    card_last4="UPI",
                    product_name=product_name,
                    status="awaiting_upi_qr",
                )
                return True

            # ---------------- Cards / EMI ----------------
            if p_meth in {"cards", "card", "credit_debit"} or "card" in p_meth or "emi" in p_meth:
                card = get_configured_card(engine, card_index, custom_card)
                number = str(card.get("number", "")).replace(" ", "")
                last4 = card_last4(card)
                if "emi" in p_meth:
                    self._select_tab(driver, "emi")
                    engine.log("Croma EMI on Cards opened: choose the bank and plan in the live view.", "HANDOFF")
                    engine.finish_flow(success=True, status_title="Choose EMI plan",
                                       reason="Croma EMI options are open; pick the bank / tenure and approve in the live view.",
                                       card_last4=last4, product_name=product_name, status="awaiting_confirmation")
                    return True
                self._select_tab(driver, "cards")
                stop_if_card_check(driver, engine, "Croma")  # card check mode ends here: nothing typed
                time.sleep(1.0)
                saved = driver.execute_script(_SAVED_CARD_JS, last4)  # inside the Juspay frame we are already in
                if saved is not None:
                    driver.execute_script("arguments[0].scrollIntoView({block: 'center'}); arguments[0].click();", saved)
                    engine.log(f"Chose the saved Croma card ending in {last4}.", "SUCCESS")
                    time.sleep(1.0)
                    if card.get("cvv"):
                        self._fill(driver, FIELD_CVV, str(card["cvv"]))
                        engine.log(f"Entered the CVV for the card ending in {last4} (from the local cards file).", "SUCCESS")
                    else:
                        wait_for_person_cvv(driver, engine, last4, "Croma",
                                            length_fn=lambda d: int(d.execute_script(_CVV_LEN_JS) or 0))
                elif not card_has_full_details(card):
                    raise card_not_saved_error("Croma", last4, (getattr(engine, "run_context", None) or {}).get("account", "?"))
                else:
                    if not self._fill(driver, FIELD_NUMBER, number):
                        raise RuntimeError("Croma's card number field was not found. Nothing was ordered.")
                    if not self._fill(driver, FIELD_EXPIRY, card["expiry"]) or not self._fill(driver, FIELD_CVV, card["cvv"]):
                        raise RuntimeError("Croma's card expiry / CVV field was not found. Nothing was ordered.")
                    engine.log(f"Card ending in {last4} filled on Croma.", "SUCCESS")
                # what the page says BEFORE Pay (failure wording that is already there is not an answer to this Pay)
                driver.switch_to.default_content()
                baseline = self._page_texts(driver)
                handles_before = list(driver.window_handles)
                driver.switch_to.frame(self._juspay_frame(driver))
                # 17 Dec 2026: a 'save / secure your card' prompt is declined first ('Opt out for now' on Croma; nothing
                # is saved). 'Place Order & Pay' is Croma's wording (any 'Place Order and Pay ₹…' too); any other final
                # wording ('Pay ₹…', 'Pay now', 'Make payment') is the fallback (base_payment), searched in this frame.
                label = self._decline_save_prompt(driver)
                if label:
                    engine.log(f"Declined Croma's 'Secure your card' prompt ('{label}'); the card is not saved.", "INFO")
                    time.sleep(0.8)
                pay = self._find_text(driver, PAY_PATTERN)
                if pay is not None:
                    self._click(driver, pay)  # guarded final step
                elif not click_pay_button(driver, last4, clicker=self._frame_click):
                    raise RuntimeError("Croma's 'Place Order & Pay' control was not found. Nothing was ordered.")
                driver.switch_to.default_content()
                engine.log(f"Pressed 'Place Order & Pay' for the card ending in {last4}; waiting for the bank's page.", "ACTION")
                where, words = self._after_pay(driver, engine, handles_before, baseline, had_card=True,
                                               store_host=self.store_host)
                advice = ("Nothing was paid. Croma may list this as a 'Payment Pending' order that lapses unpaid. "
                          "Check the card, or pay by UPI / Net Banking.")
                if where == "bounced":
                    raise RuntimeError(f"Croma did not take the card ending in {last4}: "
                                       + (f"it says '{words}'. " if words else
                                          "its payment page came back with an empty card form and no bank page. ")
                                       + advice)
                if where == "stuck":
                    raise RuntimeError(f"After 'Place Order & Pay' Croma stayed on its payment page for 45 s and no bank "
                                       f"page appeared for the card ending in {last4}"
                                       + (f" ({words})" if words else "") + ". " + advice)
                if where == "paid":
                    confirmed, order_id = self.watch_order_confirmation(driver, timeout=10)
                    if confirmed:
                        engine.finish_flow(success=True, status_title="Croma Order Confirmed",
                                           reason=f"Order placed. ID: {order_id}", card_last4=last4,
                                           product_name=product_name, status=None)
                        return True
                try:
                    host = urlparse(driver.current_url or "").hostname or "the bank"
                except Exception:  # noqa: BLE001
                    host = "the bank"
                engine.log(f"The bank's page is open ({host}).", "SUCCESS")
                engine.finish_flow(
                    success=True,
                    status_title="Awaiting card OTP",
                    reason=(f"Card ending in {last4} submitted; type the bank OTP in the dashboard's Bank OTP box (the app "
                            "enters it on the bank page). The order is confirmed here once the payment succeeds."),
                    card_last4=last4,
                    product_name=product_name,
                    status="awaiting_bank",
                )
                return True

            # ---------------- Netbanking ----------------
            # Juspay "Netbanking": Popular Banks tiles (Axis, HDFC, ICICI, SBI) + a "More Banks" list + Search.
            # Clicking a bank IS the payment step (8 Dec 2026: the HDFC tile went straight to HDFC's login page and
            # Croma recorded a 'Payment Pending' order), so the approval pause comes before that click.
            bank = str((getattr(engine, "run_context", None) or {}).get("bank_name") or "").strip()
            if not bank:
                raise RuntimeError("Choose the bank for Net Banking. Nothing was ordered.")
            self._select_tab(driver, "netbanking")
            tile = self._bank_tile(driver, bank)
            if tile is None:
                raise RuntimeError(f"Croma's Net Banking list has no '{bank}'. Nothing was ordered.")
            import review_guard
            engine.log(f"Net Banking: {bank} found on Croma. Choosing it opens the bank's payment page (final step).", "ACTION")
            driver.switch_to.default_content()
            review_guard.confirm_final(driver, f"Pay with Net Banking · {bank}")
            baseline = self._page_texts(driver)
            handles_before = list(driver.window_handles)
            driver.switch_to.frame(self._juspay_frame(driver))
            tile = self._bank_tile(driver, bank)
            if tile is None:
                raise RuntimeError(f"Croma's '{bank}' option disappeared before it could be chosen. Nothing was paid.")
            self._click(driver, tile)
            driver.switch_to.default_content()
            # 17 Dec 2026: same end-state rules as the card path (bank page open / Croma's refusal / nothing happened)
            where, words = self._after_pay(driver, engine, handles_before, baseline, had_card=False, seconds=30,
                                           store_host=self.store_host)
            if where == "bounced":
                raise RuntimeError(f"Croma did not open {bank}'s page: it says '{words}'. Nothing was paid.")
            if where == "stuck":
                raise RuntimeError(f"Croma stayed on its payment page for 30 s after {bank} was chosen and no bank page "
                                   "appeared. Nothing was paid; Croma may list a 'Payment Pending' order that lapses unpaid.")
            engine.finish_flow(success=True, status_title="Awaiting your bank login",
                               # 24 Dec 2026: no dashboard OTP box for net banking (cards only)
                               reason=f"Croma: Net Banking with {bank} approved; log in at your bank in the live view on the "
                                      "dashboard and confirm the payment there (the app never types bank details). The "
                                      "order is confirmed here once it is paid.",
                               card_last4="NETBANKING", product_name=product_name, status="awaiting_bank")
            return True
        finally:
            try:
                driver.switch_to.default_content()
            except Exception:
                pass
