"""
Dedicated Amazon Autonomous Payment System
Handles:
- Pay on Delivery (Cash on Delivery / COD) auto-selection
- 'Use this payment method' / 'Continue' CTA progression
- 'Place your order' final button execution
- Real Amazon Order ID extraction (e.g. 402-1234567-1234567)
- UPI & Card injection
"""

import re
import time
from pathlib import Path

import captcha_guard
import logging
from typing import Dict, Any, Optional
from selenium.webdriver.common.by import By
from selenium.webdriver.common.keys import Keys
from selenium.webdriver.support.ui import Select

from .base_payment import (_COD_SELECTED_JS, BasePaymentSystem, note_final_press, card_has_full_details, card_last4, card_not_saved_error,
                           get_configured_card, stop_if_card_check, wait_for_person_cvv,
                           click_pay_button, decline_save_card_prompt, save_card_prompt_visible, settle_after_pay,
                           CARD_REFUSAL_RE, CARD_REFUSAL_SENTENCE_JS, select_all_key, split_expiry, untick_save_card_boxes)

# 28 Dec 2026 (end-to-end pass on a slow connection): Amazon's checkout fills its sections in after the page loads
# ("Loading your payment information..." / "Loading your address information..."). Reading a section while that
# spinner shows gave "Amazon did not show a Net Banking option" and "address list did not open"; wait it out first.
# 28 Dec 2026 23:34 (same pass): after "Use this payment method" Amazon shows "Setting your payment method..." while it
# applies the choice; the final button only appears afterwards.
AMAZON_LOADING_RE = re.compile(r"Loading your (?:payment|address|delivery|order|shipping) information"
                               r"|(?:Setting|Saving|Updating) your (?:payment|address|delivery|order|shipping)", re.I)
_BODY_TEXT_JS = "return (document.body && document.body.innerText) || ''"


def amazon_still_loading(driver) -> bool:
    try:
        return bool(AMAZON_LOADING_RE.search(driver.execute_script(_BODY_TEXT_JS) or ""))
    except Exception:  # noqa: BLE001
        return False


def wait_amazon_sections_loaded(driver, timeout: float = 45.0) -> bool:
    """Wait (real time, max `timeout` s) until no Amazon checkout section says 'Loading your ... information'."""
    end = time.monotonic() + timeout
    while amazon_still_loading(driver):
        if time.monotonic() >= end:
            return False
        time.sleep(0.5)
    return True


logger = logging.getLogger("AmazonPaymentSystem")


_PAY_WITH_CARD_RE = re.compile(r"pay with (?:debit |credit |debit/credit |credit/debit )?card\b")


class AmazonPaymentSystem(BasePaymentSystem):
    def __init__(self):
        super().__init__("Amazon")

    def process_payment(
        self,
        driver,
        engine,
        product_name: str,
        payment_method: str = "cod",
        upi_id: str = "",
        card_index: int = 0,
        custom_card: Optional[Dict[str, Any]] = None,
        customer_info: Optional[Dict[str, Any]] = None
    ) -> bool:
        """Executes Amazon final checkout and payment stage."""
        with engine.lock:
            engine.state["current_step"] = 5
            engine.state["progress"] = 90

        p_meth = (payment_method or "cards").lower()
        captcha_guard.wait_for_person(driver, engine, "the payment page")
        engine.log(f"Arrived on Amazon Payment Stage. Selected Method: {p_meth.upper()}", "ACTION")
        from order_log import note_store_address
        note_store_address(engine, driver)  # 17 Dec 2026: blank 'Delivery address' rows
        self._advance_to_payment(driver, engine)
        if not wait_amazon_sections_loaded(driver):
            engine.log("Amazon's payment section was still loading after 45 s; reading it anyway.", "WARNING")

        if "cod" in p_meth:
            return self._pay_cod(driver, engine, product_name)
        if "upi" in p_meth or "netbank" in p_meth:
            return self._pay_online_boundary(driver, engine, product_name, upi_id, is_upi="upi" in p_meth)
        return self._pay_card(driver, engine, product_name, card_index, custom_card)

    def _advance_to_payment(self, driver, engine, timeout: int = 30) -> None:
        engine.log("Continuing Amazon checkout to the payment page...", "ACTION")
        deadline = time.time() + timeout
        while time.time() < deadline:
            engine.raise_if_cancelled()
            if self._payment_ready(driver):
                engine.log("Amazon payment options are on screen.", "SUCCESS")
                return
            if self._click_label(driver, "deliver to this address") or self._click_label(driver, "use this address"):
                engine.log("Confirmed the Amazon delivery address.", "SUCCESS")
                time.sleep(1.5)
                continue
            time.sleep(1.0)
        if not self._payment_ready(driver):
            # 17 Dec 2026 (whole-flow review): say WHERE it was; the method step that follows stops honestly if its
            # option is really missing.
            engine.log(f"Amazon payment options were not seen within {timeout} s (page: {(driver.current_url or '')[:90]}). "
                       "Trying the payment controls anyway.", "WARNING")

    def _payment_ready(self, driver) -> bool:
        # visible text, not page_source: page_source includes script text, which matched these words on pages that
        # were not the payment page (the same false positive Flipkart had; 17 Dec 2026 whole-flow review)
        try:
            url = driver.current_url.lower()
            body = (driver.execute_script("return document.body ? document.body.innerText : ''") or "").lower()
        except Exception:
            return False
        on_checkout = "checkout" in url or "/gp/buy" in url
        has_method = any(token in body for token in (
            "credit or debit card",
            "pay on delivery",
            "cash on delivery",
            "place your order",
            "use this payment method",
        ))
        return has_method and (on_checkout or "payment method" in body)

    def _confirm_payment_choice(self, driver) -> bool:
        """Press Amazon's 'Use this payment method' (or 'Continue') once the payment section has settled. It only
        confirms the CHOICE of method; nothing is paid. 28 Dec 2026 (E2E 23:40): pressed while Amazon still showed
        'Setting your payment method...' it was greyed out and did nothing, so the final button never appeared."""
        wait_amazon_sections_loaded(driver)
        return self._click_label(driver, "use this payment method") or self._click_label(driver, "continue")

    def _choice_still_unconfirmed(self, driver) -> bool:
        """'Use this payment method' is still on screen (and no spinner): the choice has not been confirmed yet."""
        if amazon_still_loading(driver):
            return False
        return self._click_label(driver, "use this payment method")

    def _click_label(self, driver, label: str) -> bool:
        wanted = " ".join(label.split()).lower()
        xpath = (
            "//*[self::button or self::a or self::span or self::div or self::input or self::label]"
            "[translate(normalize-space(.), 'ABCDEFGHIJKLMNOPQRSTUVWXYZ', 'abcdefghijklmnopqrstuvwxyz')"
            f"='{wanted}' or translate(normalize-space(@value), 'ABCDEFGHIJKLMNOPQRSTUVWXYZ', 'abcdefghijklmnopqrstuvwxyz')"
            f"='{wanted}']"
        )

        def attempt(current) -> bool:
            try:
                elements = [el for el in current.find_elements(By.XPATH, xpath) if el.is_displayed()]
            except Exception:
                return False
            elements.sort(key=lambda el: 0 if el.tag_name.lower() in {"button", "input", "a"} else 1)
            for element in elements:
                width = (element.size or {}).get("width") or 0
                height = (element.size or {}).get("height") or 0
                if width < 30 or height < 16:
                    continue
                if self.click_element_hard(current, element):
                    return True
            return False

        try:
            driver.switch_to.default_content()
        except Exception:
            return False
        if attempt(driver):
            return True
        try:
            frames = driver.find_elements(By.CSS_SELECTOR, "iframe, frame")
        except Exception:
            return False
        for frame in frames:
            try:
                driver.switch_to.frame(frame)
                if attempt(driver):
                    driver.switch_to.default_content()
                    return True
            except Exception:
                pass
            try:
                driver.switch_to.default_content()
            except Exception:
                return False
        return False

    _PRIME_UPSELL_JS = r"""
const text = document.body ? document.body.innerText : '';
if (!/sign up for prime|prime lite|join prime/i.test(text) || !/\/offers/.test(location.pathname + location.search)
    && !/select "not right now"/i.test(text)) return null;
const vis = e => !!(e.offsetWidth || e.offsetHeight || e.getClientRects().length);
const byId = document.getElementById('noThanksCtaButtonId');
const DECLINE = /^(no thanks|not right now|not now|skip|skip for now|maybe later)$/i;
let candidates = [byId, ...document.querySelectorAll('a, button, span, input[type=submit], label, [role=button], [role=radio]')]
  .filter(e => e && vis(e) && DECLINE.test((e.innerText || e.value || '').trim()));
if (!candidates.length) {  // 15 Dec 2026 (Amazon 5, /offers): the decline is a choice whose text only CONTAINS "Not right now"
  candidates = [...document.querySelectorAll('a, button, span, label, div, [role=button], [role=radio], input[type=radio]')]
    .filter(e => vis(e)).map(e => [e, ((e.innerText || e.value || '') + ' ' + ((e.labels && e.labels[0] && e.labels[0].innerText) || '')).trim()])
    .filter(([e, t]) => /not right now|no thanks/i.test(t) && t.length < 60 && !/join|subscribe|start|sign up/i.test(t))
    .sort((a, b) => a[1].length - b[1].length).map(([e]) => e);
}
// 14 Dec 2026 (owner): no decline link -> close the offer with its own close (X) control. Never a join control.
const close = [...document.querySelectorAll('[aria-label], button, a, span, i')].filter(vis).find(e =>
  /^(close|dismiss|close dialog)$/i.test((e.getAttribute('aria-label') || '').trim()) ||
  /^(×|✕|✖|x)$/i.test((e.innerText || '').trim()) || /a-button-close|a-icon-close/.test(String(e.className || '')));
// 15 Dec 2026 (Amazon 5, fill-mode run): '/offers' showed the Prime sentence but NO Prime control, only checkout ones
// incl. "Review Order". With nothing Prime selected, Amazon's own continue button moves on without joining.
const primeChosen = [...document.querySelectorAll('input:checked')].some(i =>
  /prime|join/i.test(((i.labels && i.labels[0] && i.labels[0].innerText) || i.value || '') + ' ' + (i.closest('label,div') || {}).innerText));
const proceed = primeChosen ? null : [...document.querySelectorAll('a, button, input[type=submit], span.a-button-text')]
  .filter(vis).find(e => /^(review order|next step|continue|continue to checkout)$/i.test((e.innerText || e.value || '').trim()));
return candidates[0] || close || proceed || 'UPSELL_WITHOUT_DECLINE';
"""

    @staticmethod
    def _wait_settled(driver, quiet: float = 3.0, limit: float = 12.0) -> str:
        """Wait until the page address has not changed for `quiet` seconds (at most `limit`); returns the address."""
        start = time.time()
        last = driver.current_url or ""
        since = time.time()
        while time.time() - start < limit:
            time.sleep(0.5)
            now = driver.current_url or ""
            if now != last:
                last, since = now, time.time()
            elif time.time() - since >= quiet:
                break
        return last

    def _settle_and_clear_prime(self, driver, engine) -> None:
        """Let Amazon finish moving between checkout pages; if it ends on the Prime '/offers' step, decline it (never
        join) and let the next page settle too. Raises (nothing ordered) when Amazon stays on '/offers'."""
        url = self._wait_settled(driver)
        for _ in range(2):
            if "/offers" not in url:
                return
            engine.log("Amazon moved to its Prime offers page after the payment choice; declining it before the final step.",
                       "ACTION")
            self._decline_prime_upsell(driver, engine)
            time.sleep(2)
            url = self._wait_settled(driver)
        if "/offers" in url:
            raise RuntimeError("Amazon kept showing its Prime offers page after the payment choice, so the final step "
                               "was not reached. Nothing was ordered.")

    def _decline_prime_upsell(self, driver, engine) -> bool:
        """10 Dec 2026: on profile 2 Amazon inserts a Prime Lite sign-up step ('/offers': "Sign up for Prime or select
        'Not right now' to continue checking out", "Join Prime Lite" ₹799/year). Only its own decline control
        ("No Thanks" / "Not right now") is ever clicked; "Join" is never touched. True when it declined."""
        try:
            target = driver.execute_script(self._PRIME_UPSELL_JS)
            for _ in range(3):  # the offer's own controls can render a few seconds after its sentence (15 Dec 2026)
                if target != "UPSELL_WITHOUT_DECLINE":
                    break
                time.sleep(2)
                target = driver.execute_script(self._PRIME_UPSELL_JS)
        except Exception:
            return False
        if not target:
            return False
        if target == "UPSELL_WITHOUT_DECLINE":
            # 15 Dec 2026: Amazon 5 stopped here twice while its screenshots showed a normal checkout. Record the page and
            # the exact words that matched, so the next run says what Amazon showed (no guessing).
            try:
                seen = driver.execute_script(
                    "return [location.pathname, ((document.body.innerText || '').match(/.{0,70}(sign up for prime|prime lite|"
                    "join prime|not right now).{0,70}/i) || [''])[0] + ' | controls: ' + [...document.querySelectorAll("
                    "'a,button,input,label,[role=button],[role=radio]')].filter(e => e.offsetWidth || e.offsetHeight)"
                    ".map(e => (e.innerText || e.value || e.getAttribute('aria-label') || '').trim().slice(0, 25))"
                    ".filter(Boolean).slice(0, 15).join(' / ')]") or ["", ""]
            except Exception:
                seen = ["", ""]
            raise RuntimeError("Amazon shows a Prime sign-up step without a 'No Thanks' option. Nothing was ordered; "
                               "decline it once in the window (never join) and start again. "
                               f"(page {str(seen[0])[:60]}; Amazon's words: '{' '.join(str(seen[1]).split())[:400]}')")
        if isinstance(target, str):  # anything else the page answered is not a control to click
            return False
        label = (target.text or target.get_attribute("value") or "").strip()
        if re.search(r"join|subscribe|start", label, re.I):  # belt and braces: never a sign-up control
            raise RuntimeError("Amazon's Prime step could not be declined safely. Nothing was ordered.")
        context = getattr(engine, "run_context", None)
        if not isinstance(context, dict):
            context = {}
        tries = int(context.get("prime_declines") or 0) + 1
        context["prime_declines"] = tries
        if tries > 3:
            raise RuntimeError("Amazon kept showing its Prime sign-up step after 'No Thanks' and 'Next step'. Nothing was "
                               "ordered; continue once in the window (choose No Thanks, never Join) and start again.")
        from selenium.webdriver.common.action_chains import ActionChains

        def real_click(element) -> None:  # 10 Dec 2026: script clicks on these spans were ignored; mouse clicks work
            driver.execute_script("arguments[0].scrollIntoView({block: 'center'});", element)
            time.sleep(0.4)
            try:
                ActionChains(driver).move_to_element(element).click().perform()
            except Exception:
                driver.execute_script("arguments[0].click();", element)

        real_click(target)
        engine.log(f"Amazon offered Prime at checkout: pressed '{label or 'close (X)'}' (nothing joined).", "ACTION")
        time.sleep(2)
        # Declining only closes the offer; the page stays on '/offers' until its 'Next step' is pressed ("You'll still
        # have a chance to review and edit your order before it's final"). Pressed only when nothing Prime is ticked;
        # the final 'Place your order and pay' stays behind the approval pause.
        nxt = driver.execute_script(self._NEXT_STEP_JS)
        if nxt == "PRIME_SELECTED":
            raise RuntimeError("Amazon's checkout has a Prime option selected. Nothing was ordered; untick it in the window.")
        if nxt and not isinstance(nxt, str):
            real_click(nxt)
            engine.log("Pressed Amazon's 'Next step' to the order review (nothing is ordered here).", "ACTION")
            time.sleep(4)
        return True

    _NEXT_STEP_JS = r"""
if (!/\/offers/.test(location.pathname)) return false;
const vis = e => !!(e.offsetWidth || e.offsetHeight || e.getClientRects().length);
const primeTicked = [...document.querySelectorAll('input[type=radio], input[type=checkbox]')]
  .some(e => e.checked && /prime/i.test(((e.closest('label, div') || e).innerText || '').slice(0, 200)));
if (primeTicked) return 'PRIME_SELECTED';
const label = document.getElementById('checkout-secondary-continue-button-id-announce');
if (!label || !vis(label) || !/next step/i.test(label.innerText || '')) return false;
return label.closest('.a-button') || label;  // clicked with a real mouse click by the caller
"""

    _COD_UNAVAILABLE_JS = r"""
const t = (document.body ? document.body.innerText : '').replace(/\s+/g, ' ');
const i = t.search(/cash on delivery(\/pay on delivery)?|pay on delivery/i);  // 14 Dec 2026: label can be just 'Cash on Delivery'
return i >= 0 && /^.{0,160}unavailable/i.test(t.slice(i, i + 200));
"""

    _COD_LISTED_JS = r"""
const pat = /cash on delivery|pay on delivery/i;
const others = /\b(UPI|Credit|Debit|Card|Net ?Banking|EMI|Wallet|Pay Later|Amazon Pay)\b/i;
const vis = e => { const r = e.getBoundingClientRect(); return r.width > 0 && r.height > 0; };
return [...document.querySelectorAll('input[type=radio]')].some(i => {
  if (!vis(i) && !(i.parentElement && vis(i.parentElement))) return false;
  const lab = ((i.labels && i.labels[0]) || i.closest('label') || {}).innerText || '';
  let t = lab;
  for (let n = i.parentElement, k = 0; !pat.test(t) && n && k < 3; n = n.parentElement, k++) {
    if (n.querySelectorAll('input[type=radio]').length > 1) break;
    t = n.innerText || '';
  }
  return pat.test(t) && t.length < 240 && !others.test(t.replace(/cash on delivery|pay on delivery/gi, ' '));
});"""

    def _cod_state(self, driver, wait: float = 0.0) -> str:
        """'cod' (a checked, enabled Cash on Delivery radio: base_payment's read-back), 'unchecked' (Amazon's payment
        list still shows a COD radio but it is not the checked one) or 'gone' (no payment list on screen, e.g. the
        collapsed review page after 'Use this payment method')."""
        end = time.time() + max(0.0, wait)
        while True:
            try:
                driver.switch_to.default_content()
            except Exception:  # noqa: BLE001
                pass
            try:
                if driver.execute_script(_COD_SELECTED_JS):
                    return "cod"
                listed = bool(driver.execute_script(self._COD_LISTED_JS))
            except Exception:  # noqa: BLE001
                listed = False
            if time.time() >= end:
                return "unchecked" if listed else "gone"
            time.sleep(0.25)

    def _pay_cod(self, driver, engine, product_name: str) -> bool:
        engine.log("Selecting Amazon Cash on Delivery / Pay on Delivery...", "ACTION")
        self._decline_prime_upsell(driver, engine)
        try:
            cod_off = bool(driver.execute_script(self._COD_UNAVAILABLE_JS))
        except Exception:
            cod_off = False
        if cod_off:
            # 11 Dec 2026: show Amazon's own words (e.g. "Unavailable for this payment") + the order facts; no guessed
            # cause. Amazon gives no reason on the page (only a greyed option), so none is invented.
            import store_says
            words = store_says.option_unavailable(driver, r"cash on delivery|pay on delivery") or ["Unavailable for this payment"]
            raise RuntimeError(store_says.unavailable_message(engine, "Amazon", "Cash on Delivery", words,
                                                              store_says.page_total(driver)))
        selected = (
            self._click_label(driver, "cash on delivery/pay on delivery")
            or self._click_label(driver, "pay on delivery")
            or self._click_label(driver, "cash on delivery")
        )
        if not selected:
            raise RuntimeError("Amazon did not show a Cash on Delivery option.")
        # 27 Dec 2026 (edge-case review R1-5 / A2, P0): the click "lands" even on a greyed COD row worded other than
        # 'Unavailable' ("Not eligible for Pay on Delivery"), selects nothing, and 'Place your order' then submitted the
        # method Amazon had pre-selected (Amazon Pay balance: money moves without an OTP). COD must read back as the
        # checked option before anything else is pressed.
        if self._cod_state(driver, wait=3.0) != "cod":
            raise RuntimeError("Amazon did not select Cash on Delivery after it was clicked (another payment method may "
                               "still be selected), so Place your order was not pressed. Cash on Delivery was not "
                               "selected. Nothing was ordered.")
        engine.log("Cash on Delivery selected on Amazon.", "SUCCESS")
        time.sleep(1.2)
        self._confirm_payment_choice(driver)
        clicked = False
        for _ in range(12):  # the button can appear late (9 Dec 2026, profile 2): look for up to ~12 s
            time.sleep(1)
            try:
                self._decline_prime_upsell(driver, engine)
                if self._cod_state(driver, wait=0) == "unchecked":
                    # the payment list is still on screen and COD is no longer the checked option (Amazon re-drew it)
                    raise RuntimeError("Amazon no longer shows Cash on Delivery as the selected payment method, so Place "
                                       "your order was not pressed. Cash on Delivery was not selected. Nothing was ordered.")
                if self._click_label(driver, "place your order") or self._click_label(driver, "place order"):
                    note_final_press(engine, "Place your order")
                    clicked = True
                    break
            except Exception as exc:  # noqa: BLE001
                # 16 Dec 2026 (profile 5, Galaxy M06): Amazon redraws the page right after COD is chosen; the button
                # found a moment earlier went stale on 2 of 3 attempts. Look again instead of failing the order.
                if "stale element" not in str(exc).lower():
                    raise
                engine.log("Amazon redrew the checkout while clicking Place your order; looking for the button again.", "WARNING")
                continue
            # 9 Dec 2026 demo: on a repeat order of the same item on the same account Amazon dropped COD and switched
            # the checkout to the saved card ("Pay with credit card **0009"). Never pay that way; say why.
            card_button = driver.execute_script(
                "return [...document.querySelectorAll('input[type=submit],button,span.a-button-text')].filter(e => e.offsetParent)"
                ".map(e => (e.innerText || e.value || '').trim()).find(t => /^pay with .*card/i.test(t)) || ''")
            if card_button:
                raise RuntimeError(
                    f"Amazon switched this order from Cash on Delivery to the saved card ('{card_button}'): Amazon offers no "
                    "COD for a repeat order of this item on this account right now. Nothing was ordered or paid. Use another "
                    "profile, or put the units in one order (Units per order).")
        if not clicked:
            # 14 Dec 2026 (profile 8): the options loaded after the first check; the page then showed "Cash on Delivery
            # Unavailable for this payment" while the bot reported a missing button. Quote Amazon's own words instead.
            try:
                cod_off = bool(driver.execute_script(self._COD_UNAVAILABLE_JS))
            except Exception:
                cod_off = False
            if cod_off:
                import store_says
                words = store_says.option_unavailable(driver, r"cash on delivery|pay on delivery") or ["Unavailable for this payment"]
                raise RuntimeError(store_says.unavailable_message(engine, "Amazon", "Cash on Delivery", words,
                                                                  store_says.page_total(driver)))
            raise RuntimeError("Amazon's 'Place your order' button was not found. Nothing was ordered.")
        else:
            engine.log("Clicked Place your order for Amazon Cash on Delivery.", "SUCCESS")
        confirmed, order_id = self.watch_order_confirmation(
            driver,
            extra_keywords=["order placed, thank you", "thank you for your order"],
            timeout=15,
        )
        try:
            after_text = driver.find_element(By.TAG_NAME, "body").text
        except Exception:
            after_text = ""
        if re.search(r"already ordered|duplicate order|already placed (an|this) order|recently ordered", after_text, re.I):
            engine.log("Amazon shows a duplicate-order warning after 'Place your order' (same item ordered recently).", "WARNING")
        on_thank_you = "thankyou" in (driver.current_url or "").lower() or bool(
            re.search(r"order placed,? thank you|thank you, your order has been placed", after_text, re.I))
        if confirmed and not on_thank_you:
            # an order-number-shaped text on some other page (e.g. a warning naming an earlier order) is not proof
            engine.log("No Amazon thank-you page after 'Place your order': not treating this as a new order.", "WARNING")
            confirmed = False
        if confirmed:
            # The thank-you page holds other 3-7-7 numbers: take the ID from Your Orders (verified live 6 Dec).
            order_id = self._latest_order_id(driver, product_name) or None
        engine.finish_flow(
            success=confirmed,
            status_title="Order Confirmed (Cash on Delivery)" if confirmed else "Place Order clicked - confirmation not seen",
            reason=(
                f"Amazon order confirmed! Order ID: {order_id}."
                if confirmed
                else "Cash on Delivery was selected on Amazon. Check the Chrome window if Place your order is still visible."
            ),
            card_last4="COD",
            product_name=product_name,
            status=None if confirmed else "awaiting_confirmation",
        )
        return True

    def _pay_online_boundary(self, driver, engine, product_name: str, upi_id: str, is_upi: bool) -> bool:
        """UPI or Net Banking up to the payment boundary. 'Place your order and pay' is held by review_guard
        until a person approves this exact pause; the UPI PIN / bank login stays with the person."""
        label = "UPI" if is_upi else "Net Banking"
        engine.log(f"Selecting {label} on Amazon...", "ACTION")
        if is_upi:
            # 8 Dec 2026: Amazon lists UPI as "Scan and Pay with [UPI]" ("You will need to Scan the QR code on the payment
            # page"), radio value …paymentMethod=UnifiedPaymentsInterface…QrCode. Without a UPI ID that QR option is
            # used: after the approved "Place your order and pay" Amazon's payment page shows the QR (upi_watch shows it).
            qr_radio = None
            for _ in range(10):
                qr_radio = next((r for r in driver.find_elements(
                    By.CSS_SELECTOR, "input[type='radio'][value*='UnifiedPaymentsInterface']") if r.is_enabled()), None)
                if qr_radio is not None:
                    break
                time.sleep(1)
            picked = False
            if upi_id:
                picked = self._click_label(driver, "other upi apps") or self._click_label(driver, "upi")
            if not picked and qr_radio is not None:
                picked = bool(self.click_element_hard(driver, qr_radio))  # choosing the option pays nothing
                upi_id = ""  # the QR option has no UPI ID field
                if picked:
                    engine.log("Chose Amazon's 'Scan and Pay with UPI' (QR on Amazon's payment page).", "SUCCESS")
            if not picked:
                raise RuntimeError("UPI not offered: Amazon shows no UPI option for this order (only cards / Pay Later / "
                                   "Net Banking / EMI / COD). Nothing was paid.")
            time.sleep(1)
            if upi_id:
                for field in driver.find_elements(By.XPATH, "//input[contains(@placeholder, 'UPI ID') or contains(@placeholder, 'VPA') or contains(@name, 'upi')]"):
                    if field.is_displayed():
                        field.clear()
                        field.send_keys(upi_id)
                        engine.log("Entered the UPI ID chosen for this order.", "SUCCESS")
                        self._click_label(driver, "verify")
                        time.sleep(2)
                        break
        else:
            clicked, end = False, time.monotonic() + 15
            while not clicked:  # the option can appear a moment after the section stops loading
                wait_amazon_sections_loaded(driver)
                clicked = self._click_label(driver, "net banking")
                if clicked or time.monotonic() >= end:
                    break
                time.sleep(1)
            if not clicked:
                if amazon_still_loading(driver):
                    raise RuntimeError("Amazon's payment section was still loading after a minute, so Net Banking could "
                                       "not be chosen (slow connection?). Nothing was paid; try again.")
                raise RuntimeError("Amazon did not show a Net Banking option. Nothing was paid.")
            time.sleep(1)
            bank = str((getattr(engine, "run_context", None) or {}).get("bank_name") or "").strip()
            if not bank:
                raise RuntimeError("Choose the bank for Net Banking. Nothing was paid.")
            from selenium.webdriver.support.ui import Select
            picked = False
            for sel in driver.find_elements(By.TAG_NAME, "select"):
                try:
                    if sel.is_displayed():
                        opt = next((o for o in Select(sel).options if bank.lower() in (o.text or "").lower()), None)
                        if opt:
                            Select(sel).select_by_visible_text(opt.text)
                            picked = True
                            break
                except Exception:
                    continue
            if not (picked or self._click_label(driver, bank.lower())):
                raise RuntimeError(f"Amazon's Net Banking list has no '{bank}'. Nothing was paid.")
            engine.log(f"Selected {bank} for Net Banking.", "SUCCESS")
        time.sleep(1)
        self._confirm_payment_choice(driver)
        time.sleep(2)
        # 16 Dec 2026 (QA, Amazon profile 5): ~2 s after the final button was found on /spc (₹17,004.00), Amazon moved to
        # its Prime '/offers' page ("Next step", Order Total ₹17,133.00 with a ₹129 doorstep fee). Wait until the page
        # has settled and the Prime step is handled, so the approval shows the page and total that will really be paid.
        self._settle_and_clear_prime(driver, engine)
        # Held by the approval pause (approval_id); continues only after a person approves this order + total.
        # The button can appear a moment after "Use this payment method" (9 Dec 2026, profile 2): look for up to 12 s.
        clicked = False
        started = time.monotonic()
        deadline = started + 12
        while time.monotonic() < deadline:
            if amazon_still_loading(driver):  # 28 Dec 2026: 'Setting your payment method...': wait, up to 60 s in all
                deadline = max(deadline, min(started + 60, time.monotonic() + 2))
                time.sleep(1)
                continue
            try:
                if "/offers" in (driver.current_url or ""):
                    self._settle_and_clear_prime(driver, engine)
                self._decline_prime_upsell(driver, engine)
                if self._choice_still_unconfirmed(driver):
                    engine.log("Amazon still showed 'Use this payment method': pressed it again (this only confirms "
                               f"the {label} choice; nothing is paid).", "INFO")
                    time.sleep(2)
                    continue
                if (self._click_label(driver, "pay with net banking") or self._click_label(driver, "pay with upi")
                        or self._click_label(driver, "place your order and pay") or self._click_label(driver, "place your order")
                        or self._click_label(driver, "pay now")):
                    note_final_press(engine, f"Place your order ({label})")
                    clicked = True
                    break
            except Exception as exc:  # noqa: BLE001
                if "stale element" not in str(exc).lower():  # same redraw as the COD path (16 Dec 2026)
                    raise
                engine.log(f"Amazon redrew the checkout while clicking the {label} button; looking for it again.", "WARNING")
            time.sleep(1)
        if not clicked:
            raise RuntimeError(f"Amazon's 'Place your order and pay' button was not found for {label}. Nothing was paid.")
        time.sleep(4)
        # 17 Dec 2026 04:50 (by eye, bug #65): with an unpaid order of the same item pending, Amazon shows
        # 'This is a pending order … place the same order again?' instead of the bank/UPI step. The person asked
        # for this order, so confirm it once; if Amazon still does not move on, say so instead of 'awaiting bank'.
        if self._pending_order_page(driver):
            self._stop_on_pending_order(engine)
        with engine.lock:
            engine.state["status"] = "awaiting_upi_qr" if is_upi else "awaiting_bank"
            engine.state["upi_qr_active"] = is_upi
        engine.finish_flow(
            success=True,
            status_title="Awaiting UPI approval in your UPI app" if is_upi else "Awaiting your bank login",
            reason=("Amazon's UPI QR is on screen. Scan it and pay in your UPI app; " if is_upi else
                    "'Place your order and pay' was pressed on Amazon. Complete the payment on your bank page; ") +
                   "the order is confirmed only after the payment succeeds.",
            card_last4="UPI" if is_upi else "NETBANKING",
            product_name=product_name,
            status="awaiting_upi_qr" if is_upi else "awaiting_bank",
        )
        return True

    def _pay_card(self, driver, engine, product_name: str, card_index: int, custom_card) -> bool:
        card = get_configured_card(engine, card_index, custom_card)
        number = "".join(char for char in str(card.get("number", "")) if char.isdigit())
        last4 = card_last4(card)
        expiry = str(card.get("expiry", "")).strip()
        cvv = str(card.get("cvv", "")).strip()
        holder = str(card.get("name") or card.get("holder") or "").strip()
        check_mode = bool((getattr(engine, "run_context", None) or {}).get("card_form_check"))
        if len(last4) != 4:
            raise ValueError("The selected card has no last 4 digits.")

        self._pick_new_delivery_option(driver, engine)
        engine.log(f"Opening Amazon cards for the selected card ending in {last4}.", "ACTION")
        cvv_in_popup = False
        saved = not check_mode and self._select_saved_card(driver, last4)
        if saved:
            engine.log(f"Chose the saved Amazon card ending in {last4}.", "SUCCESS")
        elif not check_mode and not card_has_full_details(card):
            account = (getattr(engine, "run_context", None) or {}).get("account", "?")
            raise card_not_saved_error("Amazon", last4, account)
        else:
            self._click_label(driver, "credit or debit card")
            time.sleep(0.8)
            if not (
                self._click_phrase(driver, "add a new credit or debit card")
                or self._click_phrase(driver, "add a credit or debit card")
            ):
                raise RuntimeError("Amazon did not show Add a new credit or debit card.")
            engine.log("Opened Add a new credit or debit card.", "SUCCESS")
            if not self._open_add_card_popup_with_retries(driver, engine):
                self._evidence(driver, engine, "add_card_popup")
                raise RuntimeError("The add-card popup did not open (pressed 'Add a new credit or debit card' 3 times). "
                                   "Nothing was paid.")
            stop_if_card_check(driver, engine, "Amazon")
            cvv_in_popup = self._fill_add_card_popup(driver, engine, number, holder, expiry, last4, cvv)
            engine.log(f"Entered the selected card ending in {last4}" + (" (CVV typed in the popup)" if cvv_in_popup else "") + ".", "SUCCESS")
            if not self._confirm_add_card_popup(driver, engine):
                said = self._popup_error_text(driver)
                raise RuntimeError(
                    f"Amazon did not add the card ending in {last4}: the add-card popup stayed open after Continue"
                    + (f" and says '{said}'" if said else "") + ". Nothing was ordered or paid."
                )
            engine.log("Clicked Continue on the add-card popup.", "SUCCESS")
            time.sleep(1.0)
            # 17 Dec 2026 04:45 (by eye): the popup closed but the card was never listed, and the next step said
            # 'Could not enter the CVV'. Say what happened: the store did not add the card.
            if not self._select_saved_card(driver, last4):
                time.sleep(2.0)
                if not self._select_saved_card(driver, last4):
                    said = self._popup_error_text(driver)
                    raise RuntimeError(
                        f"Amazon did not add the card ending in {last4} (it is not in the payment list after Continue"
                        + (f"; the page says '{said}'" if said else "") + "). Nothing was ordered; check the card."
                    )

        if cvv and cvv_in_popup:
            # 17 Dec 2026 10:39 (live client order, real Mastercard): the popup took the CVV, the card was listed and
            # selected, and the list showed no second CVV box, so the old 'enter the CVV again' step failed 4 times
            # ('Could not enter the CVV'). Go straight to Use this payment method; ask for the CVV only if Amazon does.
            self._select_saved_card(driver, last4)
            time.sleep(0.7)
            if not self._click_use_payment_method(driver, engine):
                engine.log("Use this payment method is not available yet; Amazon seems to ask for the CVV again.", "INFO")
                self._confirm_card_cvv(driver, engine, last4, cvv)
            else:
                engine.log("Clicked Use this payment method.", "SUCCESS")
        elif cvv:
            self._confirm_card_cvv(driver, engine, last4, cvv)
        else:  # saved card, no CVV on the laptop: the person types it
            self._select_saved_card(driver, last4)
            wait_for_person_cvv(driver, engine, last4, "Amazon", length_fn=lambda d: self._cvv_field_length(d, last4))
            if not self._click_use_payment_method(driver, engine):
                self._evidence(driver, engine, 'use_payment_method')
                raise RuntimeError("Use this payment method stayed unavailable after the CVV was entered.")
            engine.log("Clicked Use this payment method.", "SUCCESS")
        self._confirm_billing_address(driver, engine)
        placed = False
        for _attempt in range(8):
            engine.raise_if_cancelled()
            if _attempt == 5:  # 18 Dec 2026 phase 1: before giving up, name the page (dead page / itemselect / Prime / unknown tick)
                import checkout_states
                if checkout_states.before_giving_up(driver, engine, "Amazon", "reach_final"):
                    if self._select_saved_card(driver, last4):  # a reopened checkout may need the card chosen again
                        self._click_use_payment_method(driver, engine)
                    continue
            try:  # 18 Dec 2026 (client, profile 8): 'Make updates to your items' / Prime pop-up instead of Pay
                import heal
                heal.amazon_checkout_interruptions(driver, engine)
            except RuntimeError:
                raise
            except Exception:  # noqa: BLE001
                pass
            if self._label_visible(driver, "select a billing address"):
                self._confirm_billing_address(driver, engine)
                continue
            # 27 Dec 2026 (edge-case review R1-1, P0): after ANY final press the loop ends. 'Pay with card **NNNN' used to
            # be pressed again when its text was still on the page 1.2 s later (normal while Amazon creates the order),
            # through click_pay_button in the same pass or _click_pay_with_card in the next one: a second order.
            if self._click_label(driver, "place your order") or self._click_label(driver, "pay now"):
                note_final_press(engine, "Place your order")
                engine.log("Clicked Place your order.", "SUCCESS")
                placed = True
                break
            if self._click_pay_with_card(driver, last4):
                note_final_press(engine, f"Pay with card **{last4}")
                engine.log(f"Clicked Pay with card **{last4}.", "SUCCESS")
                placed = True
                break
            # any other final wording ('Make payment', 'Proceed to pay', 'Confirm & Pay', 'Place your order and pay')
            if self._visit_documents(driver, lambda current: click_pay_button(
                    current, last4, clicker=self.click_element_hard, search_frames=False)):
                note_final_press(engine, "pay button")
                engine.log("Clicked Amazon's pay button.", "SUCCESS")
                placed = True
                break
            time.sleep(1.0)
        if not placed:
            raise RuntimeError(f"Amazon did not show Pay with card **{last4} after the address was confirmed.")
        engine.log(f"Submitted the selected card ending in {last4}. Complete any bank verification in the browser.", "SUCCESS")
        # 17 Dec 2026 (after the live client card order; not yet seen live past this click): the same 'This is a pending
        # order … place the same order again?' prompt the net-banking path meets (bug #65) can follow 'Place your order'
        # for a card too. Confirm it once; if Amazon still does not move on, say so instead of 'awaiting bank'.
        time.sleep(2)
        if self._pending_order_page(driver):
            self._stop_on_pending_order(engine)
        # Amazon declining the card ('Payment declined / There was a problem with your payment / Revise payment') on
        # its own page is not the bank step: say what the store says instead of waiting 15 min for an OTP.
        # 18 Dec 2026: the shared after-Pay classifier first (settle_after_pay, as Flipkart / JioMart / Croma / Reliance):
        # an OTP box (in-page panel or frame), bank login or ACS frame -> bank step; the store's payment options back
        # with a failed / pending note -> bounced. presses=0: never press 'Place your order' again on Amazon (a second
        # press can create a second order). 'unknown' falls back to Amazon's own decline-wording check.
        settled = settle_after_pay(driver, engine, "amazon.in", seconds=20, presses=0)
        if settled == "bank":
            where, said = "bank", ""
        elif settled == "bounced":
            where, said = "declined", self._bounced_words(driver)
        else:
            where, said = self._bank_or_decline(driver, seconds=8)
        if where == "declined":
            raise RuntimeError(
                f"Amazon did not open the bank page for the card ending in {last4}: "
                + (f"its page says '{said}'. " if said else "its payment page came back with a failed / pending note. ") +
                "Nothing was paid (an unpaid order, if Amazon created one, shows on My Orders as payment pending). "
                "Check the card, or pay by UPI / Net Banking."
            )
        if where == "bank":
            engine.log("The bank's verification page is open: the OTP goes in the dashboard's Bank OTP box.", "SUCCESS")
        confirmed, order_id = self.watch_order_confirmation(driver, timeout=12 if where != "bank" else 2)
        engine.finish_flow(
            success=confirmed,
            status_title="Amazon Order Confirmed" if confirmed else "Amazon Payment Awaiting Authorization",
            reason=(
                f"Amazon order confirmation detected{f' ({order_id})' if order_id else ''}."
                if confirmed
                else f"Card ending in {last4} was submitted. Type the bank OTP in the dashboard's Bank OTP box; the "
                     "order is confirmed here once the payment succeeds."
            ),
            card_last4=last4,
            product_name=product_name,
            status=None if confirmed else "awaiting_bank",
        )
        return True

    def _click_phrase(self, driver, phrase: str) -> bool:
        wanted = " ".join(phrase.lower().split())

        def attempt(current) -> bool:
            try:
                elements = current.find_elements(By.CSS_SELECTOR, "a, button, span, div, label, input")
            except Exception:
                return False
            matches = []
            for element in elements:
                try:
                    if not element.is_displayed():
                        continue
                    height = (element.size or {}).get("height") or 0
                    width = (element.size or {}).get("width") or 0
                    if width < 30 or height < 12 or height > 64:
                        continue
                    text = element.text or element.get_attribute("value") or ""
                    first_line = " ".join(text.replace(">", " ").split()).lower()
                    if first_line != wanted and not first_line.startswith(wanted + " "):
                        continue
                    if len(first_line) > len(wanted) + 12:
                        continue
                    matches.append(element)
                except Exception:
                    continue
            matches.sort(key=lambda el: 0 if el.tag_name.lower() in {"a", "button", "input"} else 1)
            for element in matches:
                if self.click_element_hard(current, element):
                    return True
            return False

        return self._visit_documents(driver, attempt)

    def _open_add_card_popup_with_retries(self, driver, engine, presses: int = 3) -> bool:
        """17 Dec 2026 22:24 live (client order, profile 1): 'Add a new credit or debit card' was pressed once, the page
        kept showing the link with 'Use this payment method' greyed and no popup for 25 s, and the run failed. Amazon's
        card widget was likely not ready for the first press (read-only probe log: probes/amazon_billing_probe_2222.log).
        Press it again (up to 3 presses in all) before giving up."""
        for press in range(presses):
            if press:
                engine.log(f"The add-card popup did not open; pressing 'Add a new credit or debit card' again ({press + 1} of {presses}).", "WARNING")
                if not (self._click_phrase(driver, "add a new credit or debit card")
                        or self._click_phrase(driver, "add a credit or debit card")):
                    self._click_label(driver, "credit or debit card")
                    time.sleep(1.0)
                    self._click_phrase(driver, "add a new credit or debit card")
            if self._wait_for_add_card_popup(driver, engine):
                return True
        return False

    def _wait_for_add_card_popup(self, driver, engine, timeout: int = 8) -> bool:
        deadline = time.time() + timeout
        while time.time() < deadline:
            engine.raise_if_cancelled()
            if self._add_card_popup_open(driver):
                return True
            time.sleep(0.4)
        return False

    def _add_card_popup_open(self, driver) -> bool:
        def check(current) -> bool:
            try:
                text = current.execute_script(
                    "return (document.body && document.body.innerText || '').toLowerCase();"
                )
            except Exception:
                return False
            return (
                "add a new credit or debit card" in text
                and "card number" in text
                and "expiry" in text
            )

        return self._visit_documents(driver, check)

    def _fill_add_card_popup(self, driver, engine, number: str, holder: str, expiry: str, last4: str, cvv: str = "") -> bool:
        """Returns True when the popup itself took the CVV (Amazon's popup has an 'Enter CVV' box since 16 Dec 2026)."""
        month, year = self._expiry_parts(expiry)
        entered = {"number": False, "expiry": False, "cvv": not cvv}

        def fill(current) -> bool:
            try:
                text = current.execute_script(
                    "return (document.body && document.body.innerText || '').toLowerCase();"
                )
            except Exception:
                text = ""
            in_popup = "card number" in text and "expiry" in text
            if not entered["number"]:
                field = self._card_number_input(current)
                if field is not None and (in_popup or self._is_secure_card_frame(current)):
                    if self._type_card_number(current, field, number, last4):
                        entered["number"] = True
            if not entered["expiry"] and self._set_expiry_dropdowns(current, month, year):
                entered["expiry"] = True
                engine.log(f"Set the expiry dropdowns to {month}/{year}.", "SUCCESS")
            if holder and in_popup:
                self._fill_nickname_if_empty(current, holder)
            # 16 Dec 2026 (seen live): Amazon's add-card popup now has an 'Enter CVV' box; the CVV typed in the order
            # window for this buy goes there (never saved).
            if not entered["cvv"] and (in_popup or self._is_secure_card_frame(current)):
                box = next((e for e in current.find_elements(By.XPATH,
                    "//input[contains(translate(@name,'ABCDEFGHIJKLMNOPQRSTUVWXYZ','abcdefghijklmnopqrstuvwxyz'),'verificationnumber') "
                    "or contains(translate(@name,'ABCDEFGHIJKLMNOPQRSTUVWXYZ','abcdefghijklmnopqrstuvwxyz'),'cvv') "
                    "or @autocomplete='cc-csc' "
                    "or preceding::*[self::label or self::span][1][contains(translate(normalize-space(.),'CV','cv'),'cvv')]]")
                    if e.is_displayed() and e.is_enabled()), None)
                if box is not None:
                    try:
                        box.click()
                        box.send_keys(cvv)
                        entered["cvv"] = len("".join(ch for ch in (box.get_attribute("value") or "") if ch.isdigit())) == len(cvv)
                    except Exception:  # noqa: BLE001
                        pass
            return False

        self._visit_documents(driver, fill)
        # 17 Dec 2026 05:55 (live experiment): the expiry was set BEFORE the card number was typed and Amazon's form
        # re-rendered afterwards, putting the year back to 2026 while the log said 12/2030. Set it again now that the
        # number is in, and believe only the read-back.
        if entered["number"]:
            time.sleep(1.0)
            if self._set_apx_expiry(driver, month, year):
                entered["expiry"] = True
                engine.log(f"Expiry confirmed on the popup: {month}/{year}.", "SUCCESS")
            else:
                entered["expiry"] = False
                engine.log(f"The popup does not show the expiry {month}/{year} after the card number was typed.", "WARNING")
        if not entered["number"] or not entered["expiry"]:
            missing = []
            if not entered["number"]:
                missing.append("card number")
            if not entered["expiry"]:
                missing.append("expiry date")
            raise RuntimeError(
                f"The add-card popup is open, but the {' and '.join(missing)} could not be entered."
            )
        return bool(cvv) and entered["cvv"]

    # 27 Dec 2026: the store's card refusal sentence first ('The card you entered has expired', 'This card type is not
    # accepted', 'The CVV you entered is incorrect'), so the stop quotes it
    _POPUP_ERROR_JS = r"""const t = (document.body ? document.body.innerText : '') || '';
      const m = t.match(/(__CARD__|please (check|enter) (your|a valid) card[^.\n]{0,80}|invalid card[^.\n]{0,60}|card number (is )?(invalid|incorrect)[^.\n]{0,40}|not (a )?valid[^.\n]{0,60}|unable to (add|verify)[^.\n]{0,60}|declined[^.\n]{0,60})/i);
      return m ? m[1].trim() : '';""".replace("__CARD__", CARD_REFUSAL_SENTENCE_JS)

    def _popup_error_text(self, driver) -> str:
        def attempt(current):
            try:
                return str(current.execute_script(self._POPUP_ERROR_JS) or "")
            except Exception:  # noqa: BLE001
                return ""
        found = []
        self._visit_documents(driver, lambda cur: (found.append(attempt(cur)) or False))
        try:
            driver.switch_to.default_content()
        except Exception:  # noqa: BLE001
            pass
        return next((f for f in found if f), "")

    @staticmethod
    def _stop_on_pending_order(engine) -> None:
        """27 Dec 2026 (edge-case review R1-1 / A7): Amazon answered the final press with 'This is a pending order …
        place the same order again?'. That prompt used to be confirmed with a SECOND final press (17 Dec, bug #65); the
        rule now is one final press per run, so the run stops and the person decides on Amazon."""
        engine.log("Amazon asks whether to place the same order again (an unpaid order of this item is pending). The "
                   "final button was pressed once and is not pressed again.", "WARNING")
        raise RuntimeError("Amazon answered with 'This is a pending order … place the same order again?' (an unpaid order "
                           "of this item is pending on this account). The final button was pressed once and is not "
                           "pressed again. Check Amazon's My Orders: pay or cancel the pending order there before "
                           "ordering again.")

    def _pending_order_page(self, driver) -> bool:
        try:
            if "duplicateOrder" in (driver.current_url or ""):
                return True
            return bool(driver.execute_script(
                "return /this is a pending order|place the same order again/i.test(document.body ? document.body.innerText : '')"))
        except Exception:  # noqa: BLE001
            return False

    # 17 Dec 2026: after 'Place your order' with a card. 'bank' = the 3-D Secure step is on screen (the window left
    # amazon.in, an OTP box is visible, or an ACS / 3ds / bank iframe is shown); 'declined' = Amazon's own wording that
    # the card was refused; 'unknown' = neither yet (the watcher keeps looking; nothing is clicked here).
    _BANK_OR_DECLINE_JS = r"""const t = (document.body ? document.body.innerText : '') || '';
      const declined = t.match(/__CARD__|payment (?:was )?(?:declined|failed|unsuccessful|not (?:successful|approved))|there was a problem with your payment|card (?:was )?declined|revise (?:your )?payment|payment revision needed|could not be processed|unable to (?:process|authori[sz]e) (?:your|the) payment|not accepted by your bank/i);
      const otp = [...document.querySelectorAll('input')].some(i => i.offsetParent && !/hidden|checkbox|radio|submit|button/.test(i.type) && /otp|one.?time|passcode|verification code|auth.?code|security code/i.test((i.placeholder||'') + ' ' + (i.name||'') + ' ' + (i.id||'') + ' ' + (i.getAttribute('aria-label')||'')));
      const acs = [...document.querySelectorAll('iframe')].some(f => f.offsetParent && /acs|3ds|secure|arcot|cardinal|netsafe|bank|otp|authenticat/i.test((f.src || '') + ' ' + (f.name || '') + ' ' + (f.id || '')));
      const asks = /\bOTP\b|one[- ]time password/i.test(t);
      return {declined: declined ? declined[0].trim() : '', otp: otp || (asks && /enter/i.test(t)), acs, host: location.hostname};""".replace(
        "__CARD__", CARD_REFUSAL_SENTENCE_JS)

    def _bank_or_decline(self, driver, seconds: float = 8) -> tuple:
        """Returns ('bank', '') | ('declined', store wording) | ('unknown', '')."""
        end = time.time() + seconds
        while True:
            try:
                driver.switch_to.default_content()
                info = driver.execute_script(self._BANK_OR_DECLINE_JS) or {}
            except Exception:  # noqa: BLE001
                info = {}
            host = str(info.get("host") or "").lower()
            if info.get("otp") or info.get("acs") or (host and "amazon" not in host and "amazonpay" not in host):
                return "bank", ""
            if info.get("declined"):
                return "declined", str(info["declined"])[:120]
            if time.time() >= end:
                return "unknown", ""
            time.sleep(1)

    # the store's own words when settle_after_pay said 'bounced' (its failed / pending wording or Amazon's decline wording)
    _BOUNCED_WORDS_JS = r"""const t = (document.body ? document.body.innerText : '') || '';
      const m = t.match(/__CARD__|transaction is currently pending|payment (?:was )?(?:declined|failed|unsuccessful|not (?:successful|approved))|there was a problem with your payment|card (?:was )?declined|revise (?:your )?payment|could not be processed|try another payment|unable to (?:process|authori[sz]e) (?:your|the) payment|not accepted by your bank/i);
      return m ? m[0].trim() : '';""".replace("__CARD__", CARD_REFUSAL_SENTENCE_JS)

    def _bounced_words(self, driver) -> str:
        try:
            driver.switch_to.default_content()
            return str(driver.execute_script(self._BOUNCED_WORDS_JS) or "")[:120]
        except Exception:  # noqa: BLE001
            return ""

    def _confirm_add_card_popup(self, driver, engine) -> bool:
        for _attempt in range(5):
            engine.raise_if_cancelled()
            if not self._add_card_popup_open(driver):
                return True
            # 27 Dec 2026 (owner rule): a pre-ticked 'Save this card' box in the popup is unticked (read back) first
            untick_save_card_boxes(driver, "Amazon", engine)
            self._click_popup_continue(driver)
            time.sleep(1.2)
            # the popup answered with the store's card refusal (expired / card type / CVV): Continue is not pressed again
            if self._add_card_popup_open(driver) and CARD_REFUSAL_RE.search(self._popup_error_text(driver)):
                return False
        return not self._add_card_popup_open(driver)

    def _click_popup_continue(self, driver) -> bool:
        def attempt(current) -> bool:
            try:
                elements = current.find_elements(By.CSS_SELECTOR, "button, span, input, a")
            except Exception:
                return False
            for element in elements:
                try:
                    if not element.is_displayed():
                        continue
                    text = " ".join(((element.text or element.get_attribute("value") or "").split())).lower()
                    if text != "continue":
                        continue
                    in_popup = current.execute_script(
                        """
                        let node = arguments[0];
                        for (let i = 0; i < 10 && node; i++) {
                          const text = (node.innerText || '').toLowerCase();
                          if (text.includes('card number') && text.includes('expiry')) return true;
                          node = node.parentElement;
                        }
                        return false;
                        """,
                        element,
                    )
                    if in_popup and self.click_element_hard(current, element):
                        return True
                except Exception:
                    continue
            return False

        return self._visit_documents(driver, attempt)

    def _card_number_input(self, driver):
        xpaths = [
            "//input[contains(translate(@name,'ABCDEFGHIJKLMNOPQRSTUVWXYZ','abcdefghijklmnopqrstuvwxyz'),'addcreditcardnumber')]",
            "//input[contains(translate(@name,'ABCDEFGHIJKLMNOPQRSTUVWXYZ','abcdefghijklmnopqrstuvwxyz'),'cardnumber') or contains(translate(@autocomplete,'ABCDEFGHIJKLMNOPQRSTUVWXYZ','abcdefghijklmnopqrstuvwxyz'),'cc-number')]",
            "//*[self::label or self::span or self::div][translate(normalize-space(.),'ABCDEFGHIJKLMNOPQRSTUVWXYZ','abcdefghijklmnopqrstuvwxyz')='card number']/following::input[not(@type='hidden') and not(@type='submit')][1]",
        ]
        for xpath in xpaths:
            for element in driver.find_elements(By.XPATH, xpath):
                try:
                    if element.is_displayed() and element.is_enabled():
                        return element
                except Exception:
                    continue
        if not self._is_secure_card_frame(driver):
            return None
        inputs = []
        for element in driver.find_elements(By.CSS_SELECTOR, "input"):
            try:
                field_type = (element.get_attribute("type") or "text").lower()
                if field_type in {"hidden", "submit", "button", "checkbox", "radio", "search"}:
                    continue
                if element.is_displayed() and element.is_enabled():
                    inputs.append(element)
            except Exception:
                continue
        if len(inputs) == 1:
            return inputs[0]
        return None

    def _is_secure_card_frame(self, driver) -> bool:
        try:
            src = driver.execute_script(
                "return ((window.frameElement && (window.frameElement.src || window.frameElement.id || window.frameElement.name)) || '').toLowerCase();"
            )
            text = driver.execute_script("return (document.body && document.body.innerText || '').toLowerCase();")
        except Exception:
            return False
        return any(token in src for token in ("card", "apx", "credit", "pmts")) or "card number" in text

    def _type_card_number(self, driver, field, number: str, last4: str) -> bool:
        self.click_element_hard(driver, field)
        try:
            field.send_keys(select_all_key(), "a")
            field.send_keys(Keys.BACKSPACE)
            field.send_keys(number)
        except Exception:
            return False
        typed = "".join(char for char in (field.get_attribute("value") or "") if char.isdigit())
        if typed.endswith(last4):
            return True
        try:
            field.send_keys(select_all_key(), "a")
            field.send_keys(Keys.BACKSPACE)
            for digit in number:
                field.send_keys(digit)
                time.sleep(0.02)
        except Exception:
            return False
        typed = "".join(char for char in (field.get_attribute("value") or "") if char.isdigit())
        return not typed or typed.endswith(last4)

    def _set_apx_expiry(self, driver, month: str, year: str) -> bool:
        """17 Dec 2026 05:37 (by eye, bug #64): Amazon's add-card popup (apx-security frame) uses native selects named
        ppw-expirationDate_month / _year; the generic path left the year at 2026 while logging 12/2030. Pick the
        options with Selenium in that frame and read the selects back before claiming success."""
        done = {"ok": False}

        def attempt(current) -> bool:
            try:
                sels = current.find_elements(By.CSS_SELECTOR, "select[name*='expirationDate'], select[id*='expirationDate']")
            except Exception:  # noqa: BLE001
                return False
            m = next((e for e in sels if "month" in ((e.get_attribute("name") or "") + (e.get_attribute("id") or "")).lower()), None)
            y = next((e for e in sels if "year" in ((e.get_attribute("name") or "") + (e.get_attribute("id") or "")).lower()), None)
            if m is None or y is None:
                return False
            for el, wanted in ((m, [month, str(int(month))]), (y, [year, year[-2:]])):
                picked = False
                for w in wanted:
                    for method in (Select(el).select_by_value, Select(el).select_by_visible_text):
                        try:
                            method(w); picked = True; break
                        except Exception:  # noqa: BLE001
                            continue
                    if picked:
                        break
                try:
                    current.execute_script("arguments[0].dispatchEvent(new Event('change', {bubbles: true}));", el)
                except Exception:  # noqa: BLE001
                    pass
            def shown_ok() -> bool:
                try:
                    a, b = Select(m).first_selected_option.text.strip(), Select(y).first_selected_option.text.strip()
                except Exception:  # noqa: BLE001
                    return False
                return self._choice_matches(a, [month, str(int(month))]) and self._choice_matches(b, [year, year[-2:]])

            # 05:50 (by eye): the page's own code can put the old year back a moment later; look again, and if so set
            # the value the way the browser does for a person (native setter + input/change events), then look again
            time.sleep(1.5)
            if not shown_ok():
                for el, wanted in ((m, month if len(month) == 2 else month.zfill(2)), (y, year)):
                    try:
                        current.execute_script(
                            "const el = arguments[0], v = arguments[1];"
                            "const opt = [...el.options].find(o => o.value === v || o.text.trim() === v || o.value === String(parseInt(v, 10)));"
                            "if (!opt) return false;"
                            "Object.getOwnPropertyDescriptor(HTMLSelectElement.prototype, 'value').set.call(el, opt.value);"
                            "el.dispatchEvent(new Event('input', {bubbles: true})); el.dispatchEvent(new Event('change', {bubbles: true})); return true;",
                            el, wanted)
                    except Exception:  # noqa: BLE001
                        pass
                time.sleep(1.5)
            done["ok"] = shown_ok()
            return done["ok"]

        self._visit_documents(driver, attempt)
        try:
            driver.switch_to.default_content()
        except Exception:  # noqa: BLE001
            pass
        return done["ok"]

    def _set_expiry_dropdowns(self, driver, month: str, year: str) -> bool:
        if self._set_apx_expiry(driver, month, year):
            return True
        month_choices = [month, str(int(month))]
        year_choices = [year, year[-2:]]
        try:
            widgets = driver.execute_script(
                """
                const norm = (value) => (value || '').replace(/\\s+/g, ' ').trim().toLowerCase();
                const visible = (el) => {
                  const rect = el.getBoundingClientRect();
                  const style = window.getComputedStyle(el);
                  return rect.width > 28 && rect.height > 16 && style.display !== 'none' && style.visibility !== 'hidden';
                };
                const labels = [...document.querySelectorAll('label, span, div, p, td')].filter((el) => {
                  const text = norm(el.innerText || el.textContent);
                  if (!['expiry date', 'expiration date', 'expiry'].includes(text)) return false;
                  const rect = el.getBoundingClientRect();
                  return rect.width > 20 && rect.height >= 8 && rect.height < 48;
                });
                if (!labels.length) return null;
                const label = labels[0];
                let node = label.parentElement;
                const isDropdownFace = (el) => {
                  const compact = (el.innerText || el.textContent || '').replace(/\\s+/g, '');
                  const digits = compact.replace(/\\D/g, '');
                  if (!digits || digits.length > 4 || compact.length > digits.length + 2 || !visible(el)) return false;
                  const rect = el.getBoundingClientRect();
                  return rect.width <= 180 && rect.height <= 64;
                };
                const distinct = (items) => {
                  const picked = [];
                  items.sort((a, b) => a.getBoundingClientRect().left - b.getBoundingClientRect().left);
                  for (const item of items) {
                    const left = item.getBoundingClientRect().left;
                    if (picked.every((other) => Math.abs(other.getBoundingClientRect().left - left) > 24)) picked.push(item);
                  }
                  return picked;
                };
                for (let depth = 0; depth < 6 && node; depth += 1) {
                  const faces = distinct([...node.querySelectorAll('button, select, span, div')].filter(isDropdownFace));
                  if (faces.length >= 2) {
                    const selectFor = (face) => {
                      const root = face.closest('.a-dropdown-container') || face.parentElement;
                      return face.tagName === 'SELECT' ? face : (root ? root.querySelector('select') : null);
                    };
                    return {
                      monthSelect: selectFor(faces[0]),
                      yearSelect: selectFor(faces[1]),
                      monthButton: faces[0],
                      yearButton: faces[1],
                    };
                  }
                  const labelRect = label.getBoundingClientRect();
                  const nearby = [...node.querySelectorAll('select')].filter((sel) => {
                    const box = (sel.closest('.a-dropdown-container') || sel.parentElement || sel).getBoundingClientRect();
                    return Math.abs(box.top - labelRect.top) < 80 && box.left + 8 >= labelRect.left;
                  });
                  const orderedSelects = distinct(nearby);
                  if (orderedSelects.length >= 2) {
                    return {
                      monthSelect: orderedSelects[0],
                      yearSelect: orderedSelects[1],
                      monthButton: orderedSelects[0],
                      yearButton: orderedSelects[1],
                    };
                  }
                  node = node.parentElement;
                }
                return null;
                """
            )
        except Exception:
            widgets = None
        if not widgets:
            return False
        month_ok = self._apply_expiry_dropdown(
            driver, widgets.get("monthSelect"), widgets.get("monthButton"), month_choices
        )
        year_ok = self._apply_expiry_dropdown(
            driver, widgets.get("yearSelect"), widgets.get("yearButton"), year_choices
        )
        return month_ok and year_ok

    def _visible_label_shows(self, select_box, button, choices) -> bool:
        """What the person sees: Amazon's dropdown prompt next to the (hidden) select, or the button text."""
        try:
            prompt = select_box.parent.execute_script(
                "const r = arguments[0].closest('.a-dropdown-container') || arguments[0].parentElement;"
                "const p = r && r.querySelector('.a-dropdown-prompt'); return p ? p.textContent.trim() : '';", select_box) if select_box is not None else ""
        except Exception:  # noqa: BLE001
            prompt = ""
        if prompt:
            return self._choice_matches(prompt, choices)
        return self._dropdown_shows(button, choices) if button is not None else self._dropdown_shows(select_box, choices)

    def _apply_expiry_dropdown(self, driver, select_box, button, choices) -> bool:
        # 17 Dec 2026 05:09 (bug #64, by eye): the hidden <select> took 2030 while the visible prompt kept 2026 and the
        # log said 'Set the expiry dropdowns to 12/2030'. The visible label decides; the button path is the fallback.
        if select_box is not None:
            self._choose_option(select_box, choices)
            time.sleep(0.3)
            if self._visible_label_shows(select_box, button, choices):
                return True
        if button is None:
            return self._dropdown_shows(select_box, choices) if select_box is not None else False
        self.click_element_hard(driver, button)
        time.sleep(0.4)
        if not self._click_dropdown_choice(driver, choices):
            return self._visible_label_shows(select_box, button, choices)
        time.sleep(0.3)
        return self._visible_label_shows(select_box, button, choices)

    def _dropdown_shows(self, element, choices) -> bool:
        if element is None:
            return False
        try:
            if element.tag_name.lower() == "select":
                selected = Select(element).first_selected_option
                texts = [selected.get_attribute("value") or "", selected.text or ""]
            else:
                texts = [element.text or "", element.get_attribute("value") or ""]
        except Exception:
            return False
        return any(self._choice_matches(text, choices) for text in texts)

    def _choice_matches(self, text, choices) -> bool:
        cleaned = " ".join((text or "").split())
        if not cleaned:
            return False
        digits = re.sub(r"\D", "", cleaned)
        for choice in choices:
            choice_digits = re.sub(r"\D", "", str(choice))
            if cleaned == str(choice) or (digits and digits == choice_digits):
                return True
            if digits and choice_digits and digits.lstrip("0") == choice_digits.lstrip("0") and abs(len(digits) - len(choice_digits)) <= 1:
                return True
        return False

    def _click_dropdown_choice(self, driver, choices) -> bool:
        matches = []
        try:
            elements = driver.find_elements(By.CSS_SELECTOR, "a, button, li, option, span, div")
        except Exception:
            return False
        for element in elements:
            try:
                if not element.is_displayed():
                    continue
                text = " ".join((element.text or "").split())
                if len(text) > 6 or not self._dropdown_shows(element, choices):
                    continue
                height = (element.size or {}).get("height") or 0
                width = (element.size or {}).get("width") or 0
                if height < 12 or height > 52 or width < 16:
                    continue
                matches.append(element)
            except Exception:
                continue
        matches.sort(key=lambda el: 0 if el.tag_name.lower() in {"a", "option", "li", "button"} else 1)
        for element in matches:
            if self.click_element_hard(driver, element):
                return True
        return False

    def _select_kind(self, element) -> str:
        values = []
        for option in element.find_elements(By.TAG_NAME, "option"):
            raw = f"{option.get_attribute('value') or ''} {option.text or ''}"
            digits = re.sub(r"\D", "", raw)
            if digits:
                values.append(digits)
        if any(len(value) == 4 and value.startswith("20") for value in values):
            return "year"
        numeric = [int(value) for value in values if value.isdigit() and len(value) <= 2]
        if numeric and all(1 <= value <= 12 for value in numeric):
            return "month"
        return ""

    def _choose_option(self, element, choices) -> bool:
        wanted = {str(choice).strip() for choice in choices if str(choice).strip()}
        try:
            selected = element.parent.execute_script(
                """
                const select = arguments[0];
                const wanted = new Set(arguments[1]);
                const option = [...select.options].find((item) => {
                  const value = (item.value || '').trim();
                  const text = (item.textContent || '').replace(/\\s+/g, ' ').trim();
                  return wanted.has(value) || wanted.has(text);
                });
                if (!option) return false;
                select.value = option.value;
                option.selected = true;
                const root = select.closest('.a-dropdown-container') || select.parentElement;
                const prompt = root && root.querySelector('.a-dropdown-prompt');
                if (prompt) prompt.textContent = (option.textContent || '').trim();
                select.dispatchEvent(new Event('input', {bubbles: true}));
                select.dispatchEvent(new Event('change', {bubbles: true}));
                return true;
                """,
                element,
                list(wanted),
            )
            if selected:
                return True
        except Exception:
            pass
        try:
            select = Select(element)
        except Exception:
            return False
        for choice in wanted:
            for method in (select.select_by_visible_text, select.select_by_value):
                try:
                    method(choice)
                    return True
                except Exception:
                    continue
        return False

    def _fill_nickname_if_empty(self, driver, holder: str) -> None:
        fields = driver.find_elements(
            By.XPATH,
            "//*[self::label or self::span][translate(normalize-space(.),'ABCDEFGHIJKLMNOPQRSTUVWXYZ','abcdefghijklmnopqrstuvwxyz')='nickname']/following::input[not(@type='hidden')][1]",
        )
        for field in fields:
            try:
                if field.is_displayed() and not (field.get_attribute("value") or "").strip():
                    field.send_keys(holder)
                    return
            except Exception:
                continue

    _SAVED_CARD_JS = r"""const phrase = arguments[0].toLowerCase(); const out = [];
      for (const e of document.querySelectorAll('label, span, div, a, input')) {
        if (!e.offsetWidth || !e.offsetHeight) continue;
        const t = ((e.innerText || e.value || '') + '').replace(/\s+/g, ' ').trim().toLowerCase();
        if (!t.includes(phrase) || t.includes('enter cvv') || t.length > 60) continue;
        const h = e.getBoundingClientRect().height; if (h < 10 || h > 56) continue;
        out.push(e);
      }
      const first = (e) => ['label', 'a', 'input'].includes(e.tagName.toLowerCase()) ? 0 : 1;
      out.sort((a, b) => first(a) - first(b) || ((a.innerText || '').length - (b.innerText || '').length));
      return out.slice(0, 5);"""

    def _select_saved_card(self, driver, last4: str) -> bool:
        """16 Dec 2026 19:41 (Flow 7): the old version asked Selenium about EVERY label/span/div on the checkout page
        (is_displayed / text / size per element = thousands of round trips) and sat for 7+ minutes. One page script
        now returns the few candidates; the clicks stay the same."""
        phrase = f"ending in {last4}"

        def attempt(current) -> bool:
            try:
                matches = current.execute_script(self._SAVED_CARD_JS, phrase) or []
            except Exception:
                return False
            for element in matches:
                self.click_element_hard(current, element)
                try:
                    current.execute_script(
                        """
                        let node = arguments[0];
                        for (let i = 0; i < 6 && node; i += 1) {
                          const radio = node.querySelector && node.querySelector('input[type="radio"]');
                          if (radio) { radio.click(); break; }
                          node = node.parentElement;
                        }
                        """,
                        element,
                    )
                except Exception:
                    pass
                return True
            return False

        return self._visit_documents(driver, attempt)

    _NEW_DELIVERY_OPTION_JS = r"""if (!/select a new delivery option|delivery options have changed/i.test(document.body.innerText || '')) return '';
      const radios = [...document.querySelectorAll('input[type=radio]')].filter(r => r.offsetWidth || r.offsetHeight || r.getClientRects().length);
      const pick = radios.find(r => !r.checked && /deliver|tomorrow|am|pm|day|standard|free/i.test(((r.closest('label') || r.parentElement || r).innerText || ''))) || radios.find(r => !r.checked);
      if (!pick) return 'prompt but no option';
      pick.click(); pick.dispatchEvent(new Event('change', {bubbles: true}));
      return ((pick.closest('label') || pick.parentElement || pick).innerText || 'option').replace(/\s+/g, ' ').trim().slice(0, 80);"""

    def _pick_new_delivery_option(self, driver, engine) -> bool:
        """16 Dec 2026 19:41 (Flow 7, by eye): after the payment list changed, Amazon showed 'Your delivery options have
        changed ... Please select a new delivery option' with the Pay button greyed. Pick the first option and go on."""
        try:
            picked = driver.execute_script(self._NEW_DELIVERY_OPTION_JS)
        except Exception:  # noqa: BLE001
            return False
        if not isinstance(picked, str) or not picked or picked == "prompt but no option":
            return False
        engine.log(f"Amazon asked for a new delivery option; chose '{picked}'.", "ACTION")
        time.sleep(1.5)
        return True

    def _confirm_card_cvv(self, driver, engine, last4: str, cvv: str) -> None:
        entered = False
        for _attempt in range(4):
            engine.raise_if_cancelled()
            self._select_saved_card(driver, last4)
            time.sleep(0.7)
            if self._enter_card_cvv(driver, last4, cvv):
                entered = True
                break
        if not entered:
            # 17 Dec 2026 13:54 (live, Visa 4242 saved on Amazon profile 1): the saved card was selected and Amazon showed
            # NO CVV box at all (it does not ask for every saved card), so 'Could not enter the CVV' stopped a run that
            # could go on. No CVV box anywhere = nothing to type: carry on to 'Use this payment method'.
            if self._cvv_field_length(driver, last4) == 0:
                engine.log(f"Amazon asks no CVV for the saved card ending in {last4}; going on.", "INFO")
                if not self._click_use_payment_method(driver, engine):
                    self._evidence(driver, engine, 'use_payment_method')
                    raise RuntimeError("Use this payment method stayed unavailable for the saved card.")
                engine.log("Clicked Use this payment method.", "SUCCESS")
                return
            raise RuntimeError(f"Could not enter the CVV for the card ending in {last4}.")
        engine.log(f"Entered the CVV for the card ending in {last4}.", "SUCCESS")
        if not self._click_use_payment_method(driver, engine):
            self._evidence(driver, engine, 'use_payment_method')
            raise RuntimeError("Use this payment method stayed unavailable after the CVV was entered.")
        engine.log("Clicked Use this payment method.", "SUCCESS")

    def _enter_card_cvv(self, driver, last4: str, cvv: str) -> bool:
        try:
            driver.switch_to.default_content()
        except Exception:
            return False
        iframe = self._cvv_iframe(driver, last4)
        if iframe is not None and self._type_cvv_in_frame(driver, iframe, cvv):
            return True

        def attempt(current) -> bool:
            field = self._cvv_input(current, last4)
            return field is not None and self._type_cvv(field, cvv)

        return self._visit_documents(driver, attempt)

    def _cvv_iframe(self, driver, last4: str):
        try:
            frames = [frame for frame in driver.find_elements(By.CSS_SELECTOR, "iframe") if frame.is_displayed()]
        except Exception:
            return None
        matches = []
        for frame in frames:
            marker = " ".join(
                frame.get_attribute(attr) or ""
                for attr in ("name", "id", "src", "class")
            ).lower()
            if not any(token in marker for token in ("verificationnumber", "cvv", "secure-field", "securefield")):
                continue
            matches.append(frame)
            try:
                owned = driver.execute_script(
                    """
                    const last4 = arguments[1];
                    const norm = (value) => (value || '').replace(/\\s+/g, ' ').trim().toLowerCase();
                    let node = arguments[0];
                    for (let i = 0; i < 12 && node; i += 1) {
                      const text = norm(node.innerText);
                      const endings = text.match(/ending in \\d{4}/g) || [];
                      if (endings.length === 1 && endings[0] === 'ending in ' + last4) return true;
                      node = node.parentElement;
                    }
                    return false;
                    """,
                    frame,
                    last4,
                )
            except Exception:
                owned = False
            if owned:
                return frame
        if len(matches) == 1:
            try:
                page = driver.execute_script("return (document.body && document.body.innerText || '').toLowerCase();")
            except Exception:
                page = ""
            if f"ending in {last4}" in page:
                return matches[0]
        return None

    def _type_cvv_in_frame(self, driver, iframe, cvv: str) -> bool:
        try:
            self.click_element_hard(driver, iframe)
            driver.switch_to.frame(iframe)
            field = self._first_cvv_input(driver)
            if field is None:
                nested = driver.find_elements(By.CSS_SELECTOR, "iframe")
                if nested:
                    driver.switch_to.frame(nested[0])
                    field = self._first_cvv_input(driver)
            if field is None:
                return False
            return self._type_cvv(field, cvv)
        except Exception:
            return False
        finally:
            try:
                driver.switch_to.default_content()
            except Exception:
                pass

    def _first_cvv_input(self, driver):
        for element in driver.find_elements(By.CSS_SELECTOR, "input"):
            try:
                field_type = (element.get_attribute("type") or "text").lower()
                if field_type in {"hidden", "submit", "button", "checkbox", "radio", "search"}:
                    continue
                if element.is_displayed() and element.is_enabled():
                    return element
            except Exception:
                continue
        return None

    def _cvv_field_length(self, driver, last4: str) -> int:
        """Characters in this card's CVV field (iframe or page); the value itself is never read."""
        length_js = "return (arguments[0].value || '').length;"
        try:
            driver.switch_to.default_content()
        except Exception:
            return 0
        iframe = self._cvv_iframe(driver, last4)
        if iframe is not None:
            try:
                driver.switch_to.frame(iframe)
                field = self._first_cvv_input(driver)
                if field is None:
                    nested = driver.find_elements(By.CSS_SELECTOR, "iframe")
                    if nested:
                        driver.switch_to.frame(nested[0])
                        field = self._first_cvv_input(driver)
                if field is not None:
                    return int(driver.execute_script(length_js, field) or 0)
            except Exception:
                pass
            finally:
                try:
                    driver.switch_to.default_content()
                except Exception:
                    pass
        found = [0]

        def visit(current) -> bool:
            field = self._cvv_input(current, last4)
            if field is None:
                return False
            found[0] = int(current.execute_script(length_js, field) or 0)
            return True

        self._visit_documents(driver, visit)
        return found[0]

    def _cvv_input(self, driver, last4: str):
        try:
            return driver.execute_script(
                """
                const last4 = arguments[0];
                const norm = (value) => (value || '').replace(/\\s+/g, ' ').trim().toLowerCase();
                const inputs = [...document.querySelectorAll('input')].filter((el) => {
                  const type = (el.getAttribute('type') || 'text').toLowerCase();
                  const rect = el.getBoundingClientRect();
                  return !['hidden', 'submit', 'button', 'checkbox', 'radio', 'search'].includes(type)
                    && rect.width > 24 && rect.height > 14;
                });
                return inputs.find((input) => {
                  let node = input.parentElement;
                  for (let i = 0; i < 8 && node; i += 1) {
                    const text = norm(node.innerText);
                    const endings = text.match(/ending in \\d{4}/g) || [];
                    if (text.includes('cvv') && endings.length === 1 && endings[0] === 'ending in ' + last4) return true;
                    node = node.parentElement;
                  }
                  return false;
                }) || null;
                """,
                last4,
            )
        except Exception:
            return None

    def _type_cvv(self, field, cvv: str) -> bool:
        try:
            field.click()
            field.send_keys(select_all_key(), "a")
            field.send_keys(Keys.BACKSPACE)
            for digit in cvv:
                field.send_keys(digit)
                time.sleep(0.05)
        except Exception:
            return False
        typed = "".join(char for char in (field.get_attribute("value") or "") if char.isdigit())
        return not typed or typed == cvv

    def _click_use_payment_method(self, driver, engine) -> bool:
        for _attempt in range(8):
            engine.raise_if_cancelled()
            # 17 Dec 2026 22:10-22:13 live (client order, Mastercard 1111 added on profile 1, twice): after 'Continue
            # without saving' Amazon showed 'Paying with Mastercard 1111' + 'Select a billing address' and the
            # 'not saved yet' sheet again on top; every pass went to the sheet branch and the run failed with 'Use this
            # payment method stayed unavailable'. The billing step on screen means the card step is done: hand over to
            # _confirm_billing_address, which also answers the sheet as often as Amazon shows it.
            if self._label_visible(driver, "select a billing address"):
                return True
            if self._card_save_dialog_visible(driver):
                # 'Continue without saving' (seen live) or any other decline wording of a save / secure / tokenise
                # prompt ('Not now', 'Skip', 'No thanks', 'Maybe later'; base_payment, 17 Dec 2026)
                if (self._click_enabled_label(driver, "continue without saving")
                        or self._decline_save_card_anywhere(driver)):
                    time.sleep(1.0)
                    if not self._card_save_dialog_visible(driver):
                        engine.log("Clicked Continue without saving.", "SUCCESS")
                continue
            if self._place_order_visible(driver):
                return True
            if self._label_visible(driver, "select a billing address"):
                return True
            if self._click_enabled_label(driver, "use this payment method"):
                time.sleep(1.2)
                if self._card_save_dialog_visible(driver):
                    continue
                if self._place_order_visible(driver) or not self._label_visible(driver, "enter cvv"):
                    return True
            time.sleep(0.6)
        return self._place_order_visible(driver) and not self._card_save_dialog_visible(driver)

    def _confirm_billing_address(self, driver, engine) -> None:
        if not self._label_visible(driver, "select a billing address"):
            return
        engine.log("Confirming the Amazon billing address...", "ACTION")
        declines = 0
        for _attempt in range(10):
            engine.raise_if_cancelled()
            if self._card_save_dialog_visible(driver):  # 17 Dec 2026 22:13 live: the sheet sits over the billing step
                # 17 Dec 2026 22:26-22:28 live (read-only probe, profiles 1 and 2): this is the SAME popover shown again;
                # the element on top at its 'Continue without saving' is Amazon's invisible INPUT.a-button-input, and
                # clicking the text (10 times) did nothing. Press what is really on top with pointer events; after two
                # tries close the sheet with its X (also never saves the card). Never 'Save card & continue'.
                declines += 1
                # 18 Dec 2026 09:26 live (client demo): ten SCRIPTED presses on the on-top input did nothing (Amazon
                # ignores untrusted events) and, because each 'went through', the X never got its turn. The owner's
                # own click worked on 17 Dec. A REAL mouse press first; then the others in turn while the sheet stays.
                step = (declines - 1) % 4
                how = ""
                if step == 0:
                    how = self._real_press_on_top(driver, "continue without saving")
                elif step == 1:
                    how = self._press_on_top(driver, "continue without saving")
                elif step == 2:
                    how = self._close_save_card_sheet(driver)
                else:
                    try:
                        from selenium.webdriver.common.action_chains import ActionChains
                        from selenium.webdriver.common.keys import Keys
                        ActionChains(driver).send_keys(Keys.ESCAPE).perform()
                        how = "Escape key"
                    except Exception:  # noqa: BLE001
                        how = ""
                engine.log(f"Amazon asked to save the card again; declined it ({how or 'no control found'}).", "ACTION")
                time.sleep(1.5)
                continue
            if not self._label_visible(driver, "select a billing address"):
                engine.log("Clicked Use this address.", "SUCCESS")
                return
            self._click_label(driver, "use this address")
            time.sleep(1.2)
        if self._label_visible(driver, "select a billing address") or self._card_save_dialog_visible(driver):
            self._evidence(driver, engine, "billing_step")
            raise RuntimeError("Amazon asked to confirm the billing address, but Use this address was not accepted.")
        engine.log("Clicked Use this address.", "SUCCESS")

    _PRESS_ON_TOP_JS = r"""const want = arguments[0];
      const els = [...document.querySelectorAll('span, button, input, a')].filter(el => {
        const t = (el.innerText || el.value || el.getAttribute('aria-label') || '').replace(/\s+/g, ' ').trim().toLowerCase();
        const r = el.getBoundingClientRect();
        return t === want && r.width > 0 && r.height > 0;
      });
      for (const el of els) {
        const r = el.getBoundingClientRect(); const x = r.x + r.width / 2, y = r.y + r.height / 2;
        const hit = document.elementFromPoint(x, y);
        if (!hit || !(hit === el || el.contains(hit) || hit.contains(el) || hit.closest('.a-button') === el.closest('.a-button'))) continue;
        const o = {bubbles: true, cancelable: true, view: window, clientX: x, clientY: y, button: 0};
        for (const type of ['pointerdown', 'mousedown', 'pointerup', 'mouseup', 'click'])
          hit.dispatchEvent(type.startsWith('pointer') ? new PointerEvent(type, o) : new MouseEvent(type, o));
        return hit.tagName + (hit.className ? '.' + String(hit.className).split(' ')[0] : '');
      }
      return '';"""

    _CLOSE_SHEET_JS = r"""const t = document.body.innerText || '';
      if (!/your card is not saved yet/i.test(t)) return '';
      const pops = [...document.querySelectorAll('.a-popover, [role=dialog]')].filter(p => /your card is not saved yet/i.test(p.innerText || '')
        && p.getBoundingClientRect().width > 0);
      for (const p of pops) {
        const x = p.querySelector('[data-action=a-popover-close], .a-button-close, button[aria-label=Close], [aria-label=Close]');
        if (x) { x.click(); return 'closed with X'; }
      }
      return '';"""

    _ON_TOP_POINT_JS = r"""const want = arguments[0];
      const els = [...document.querySelectorAll('span, button, input, a')].filter(el => {
        const t = (el.innerText || el.value || el.getAttribute('aria-label') || '').replace(/\s+/g, ' ').trim().toLowerCase();
        const r = el.getBoundingClientRect(); return t === want && r.width > 0 && r.height > 0; });
      for (const el of els) { el.scrollIntoView({block: 'center'}); const r = el.getBoundingClientRect();
        const x = r.x + r.width / 2, y = r.y + r.height / 2; const hit = document.elementFromPoint(x, y);
        if (hit && (hit === el || el.contains(hit) || hit.contains(el) || hit.closest('.a-button') === el.closest('.a-button')))
          return [Math.round(x), Math.round(y), hit.tagName + (hit.className ? '.' + String(hit.className).split(' ')[0] : '')]; }
      return null;"""

    def _real_press_on_top(self, driver, label: str) -> str:
        """A trusted mouse press (DevTools Input events) at the centre of the control that is really on top."""
        try:
            point = driver.execute_script(self._ON_TOP_POINT_JS, label)
            if not point:
                return ""
            x, y, what = point
            for kind in ("mouseMoved", "mousePressed", "mouseReleased"):
                driver.execute_cdp_cmd("Input.dispatchMouseEvent", {"type": kind, "x": x, "y": y, "button": "left", "clickCount": 1})
                time.sleep(0.05)
            return f"real mouse on {what}"
        except Exception:  # noqa: BLE001
            return ""

    def _press_on_top(self, driver, label: str) -> str:
        try:
            return str(driver.execute_script(self._PRESS_ON_TOP_JS, label) or "")
        except Exception:  # noqa: BLE001
            return ""

    def _close_save_card_sheet(self, driver) -> str:
        try:
            return str(driver.execute_script(self._CLOSE_SHEET_JS) or "")
        except Exception:  # noqa: BLE001
            return ""

    def _evidence(self, driver, engine, what: str) -> None:
        """Screenshot of what Amazon showed when a card step failed (<data root>/evidence/<date>/); never published."""
        try:
            import app_paths  # backend folder (on sys.path when the app runs)
            folder = app_paths.evidence_day_dir()
            folder.mkdir(parents=True, exist_ok=True)
            name = f"{time.strftime('%H%M%S')}_amazon_{what}.png"
            driver.save_screenshot(str(folder / name))
            engine.log(f"Evidence saved: {name}", "INFO")
        except Exception:  # noqa: BLE001
            pass

    def _card_save_dialog_visible(self, driver) -> bool:
        # Amazon's own 'Your card is not saved yet' sheet, or any save / secure / tokenise (RBI) prompt that offers a
        # decline control. Static 'save card as per RBI guidelines' small print with no decline is NOT a dialog.
        return self._label_visible(driver, "your card is not saved yet") or self._visit_documents(
            driver, lambda current: save_card_prompt_visible(current, search_frames=False))

    def _decline_save_card_anywhere(self, driver) -> bool:
        return self._visit_documents(
            driver, lambda current: decline_save_card_prompt(current, clicker=self.click_element_hard, search_frames=False))

    def _label_visible(self, driver, label: str) -> bool:
        wanted = " ".join(label.split()).lower()

        def check(current) -> bool:
            try:
                text = current.execute_script("return (document.body && document.body.innerText || '').toLowerCase();")
            except Exception:
                return False
            return wanted in text

        return self._visit_documents(driver, check)

    def _click_enabled_label(self, driver, label: str) -> bool:
        wanted = " ".join(label.split()).lower()

        def attempt(current) -> bool:
            try:
                elements = current.find_elements(By.CSS_SELECTOR, "button, span, input, a, div")
            except Exception:
                return False
            for element in elements:
                try:
                    if not element.is_displayed():
                        continue
                    text = " ".join(((element.text or element.get_attribute("value") or "").split())).lower()
                    if text != wanted:
                        continue
                    enabled = current.execute_script(
                        """
                        let node = arguments[0];
                        for (let i = 0; i < 6 && node; i += 1) {
                          const cls = (node.className || '').toString().toLowerCase();
                          if (cls.includes('disabled') || node.getAttribute('aria-disabled') === 'true') return false;
                          if (node.matches && node.matches('input[disabled], button[disabled]')) return false;
                          if (cls.includes('a-button') && node.querySelector('input[disabled], button[disabled]')) return false;
                          node = node.parentElement;
                        }
                        return true;
                        """,
                        element,
                    )
                    if enabled and self.click_element_hard(current, element):
                        return True
                except Exception:
                    continue
            return False

        return self._visit_documents(driver, attempt)

    def _click_pay_with_card(self, driver, last4: str) -> bool:
        def attempt(current) -> bool:
            try:
                elements = current.find_elements(By.CSS_SELECTOR, "button, input, a, span, div")
            except Exception:
                return False
            matches = []
            for element in elements:
                try:
                    if not element.is_displayed():
                        continue
                    text = " ".join(((element.text or element.get_attribute("value") or "").split())).lower()
                    # 17 Dec 2026 11:10 (live client order, by eye): the button reads 'Pay with debit card **1111'
                    # (also 'credit card'); the old 'pay with card' prefix never matched it.
                    if not _PAY_WITH_CARD_RE.match(text) or last4 not in text or len(text) > 48:
                        continue
                    width = (element.size or {}).get("width") or 0
                    height = (element.size or {}).get("height") or 0
                    if width < 80 or height < 24:
                        continue
                    matches.append(element)
                except Exception:
                    continue
            matches.sort(key=lambda el: 0 if el.tag_name.lower() in {"button", "input", "a"} else 1)
            for element in matches:
                if self.click_element_hard(current, element):
                    return True
            return False

        return self._visit_documents(driver, attempt)

    def _pay_with_card_visible(self, driver, last4: str) -> bool:
        def check(current) -> bool:
            try:
                text = current.execute_script("return (document.body && document.body.innerText || '').toLowerCase();")
            except Exception:
                return False
            return bool(_PAY_WITH_CARD_RE.search(text)) and last4 in text

        return self._visit_documents(driver, check)

    def _place_order_visible(self, driver) -> bool:
        def check(current) -> bool:
            try:
                text = current.execute_script("return (document.body && document.body.innerText || '').toLowerCase();")
            except Exception:
                return False
            return "place your order" in text

        return self._visit_documents(driver, check)

    def _expiry_parts(self, expiry: str):
        parts = split_expiry(expiry)  # 27 Dec 2026: '1/30' and '12-2030' too; (MM, YYYY) for Amazon's dropdowns
        if not parts:
            raise ValueError("The selected card expiry must include a month and a year.")
        return parts[0], "20" + parts[1]

    def _visit_documents(self, driver, visitor) -> bool:
        def run_here() -> bool:
            try:
                return bool(visitor(driver))
            except Exception:
                return False

        try:
            driver.switch_to.default_content()
        except Exception:
            return False
        if run_here():
            try:
                driver.switch_to.default_content()
            except Exception:
                pass
            return True
        try:
            frame_count = len(driver.find_elements(By.CSS_SELECTOR, "iframe, frame"))
        except Exception:
            frame_count = 0
        for index in range(frame_count):
            try:
                driver.switch_to.default_content()
                frames = driver.find_elements(By.CSS_SELECTOR, "iframe, frame")
                if index >= len(frames):
                    break
                driver.switch_to.frame(frames[index])
                if run_here():
                    driver.switch_to.default_content()
                    return True
                nested_count = len(driver.find_elements(By.CSS_SELECTOR, "iframe, frame"))
                for nested_index in range(nested_count):
                    driver.switch_to.default_content()
                    parent_frames = driver.find_elements(By.CSS_SELECTOR, "iframe, frame")
                    if index >= len(parent_frames):
                        break
                    driver.switch_to.frame(parent_frames[index])
                    nested_frames = driver.find_elements(By.CSS_SELECTOR, "iframe, frame")
                    if nested_index >= len(nested_frames):
                        break
                    driver.switch_to.frame(nested_frames[nested_index])
                    if run_here():
                        driver.switch_to.default_content()
                        return True
            except Exception:
                continue
        try:
            driver.switch_to.default_content()
        except Exception:
            pass
        return False

    def _latest_order_id(self, driver, product_name: str):
        import re as _re
        words = [w for w in _re.findall(r"[a-z0-9]+", (product_name or "").lower()) if len(w) > 2][:3]
        try:
            driver.get("https://www.amazon.in/gp/css/order-history")
            for _ in range(10):
                time.sleep(1)
                text = driver.find_element(By.TAG_NAME, "body").text
                for block in _re.split(r"(?i)order placed", text)[1:]:
                    match = _re.search(r"ORDER #\s*(\d{3}-\d{7}-\d{7})", block)
                    if match and all(w in block.lower() for w in words):
                        return match.group(1)
        except Exception:
            return None
        return None
