"""
Dedicated Reliance Digital Autonomous Payment System
Handles:
- Cash on Delivery (COD) auto-selection
- Order placement execution
- Real Reliance Order ID extraction
- UPI & Card injection
"""

import re
import time

import captcha_guard
import logging
from typing import Dict, Any, Optional, Tuple
from selenium.webdriver.common.by import By

from .base_payment import (_CVV_IN_ROW_JS, chosen_card_row, note_final_press, final_pressed, COD_LABEL_RE, cod_is_selected, control_disabled, BasePaymentSystem, get_configured_card, PAY_BUTTON_RE, PAY_BUTTON_SKIP_RE, card_has_full_details,
                           card_last4, card_not_saved_error, click_pay_button, cvv_length_anywhere,
                           decline_save_card_prompt, fill_cvv_anywhere, save_card_prompt_visible,
                           select_saved_card_generic, settle_after_pay, stop_if_card_check, wait_for_person_cvv,
                           CARD_REFUSAL_PATTERN, CARD_REFUSAL_RE, card_form_message, card_refusal_words,
                           untick_save_card_boxes)

logger = logging.getLogger("ReliancePaymentSystem")

# 17 Dec 2026 (live, profile 6, card 1111): Reliance 'Pay Now' -> jioonepay.extensions.jioretailer.com (pgloader) ->
# payments.jio.com/JioOnePay (card typed, 'Pay ₹…' pressed HERE) -> jiopay.co.in/pg/api/v2/authRedirect -> the bank's
# ACS (IndusInd: secureacs.m2pfintech.com). JioOnePay is the page our Pay was pressed on, so it is the 'store' side for
# settle_after_pay: a failure note there is a bounce; a Pay button there is never pressed by the settle step itself.
JIOONEPAY_HOST = "payments.jio.com"
# Reliance Digital and JioMart run on the same platform and gateway. JioMart's paid return page (seen live 9 Dec 2026):
# /cart/order-status?success=true&status=complete&order_id=JM6B18543401ECF970C8. Reliance's is expected on the same
# path (not seen live yet: no Reliance order has been paid). success=false is the gateway's failed return.
ORDER_STATUS_RE = re.compile(r"/order-status\b[^#]*?[?&]success=(true|false)\b", re.I)
URL_ORDER_ID_RE = re.compile(r"[?&]order_?id=([A-Za-z0-9-]{8,30})", re.I)
GATEWAY_FAILED_RE = re.compile(
    r"(payment (?:has )?(?:failed|declined|unsuccessful|was declined|could not be (?:processed|completed))|"
    r"transaction (?:has )?(?:failed|declined|was declined|could not be (?:processed|completed))|"
    r"(?:card|bank) (?:has )?declined[^.\n]{0,60}|could not be processed|"
    # 27 Dec 2026: the gateway refusing the card itself (expired / wrong CVV / card type not accepted)
    + CARD_REFUSAL_PATTERN + r")",
    re.I)


def order_status_from_url(url: str) -> Tuple[str, str]:
    """('paid' | 'failed' | '', order id or '') from Reliance's / JioMart's order-status return URL."""
    m = ORDER_STATUS_RE.search(url or "")
    if not m:
        return "", ""
    oid = URL_ORDER_ID_RE.search(url or "")
    return ("paid" if m.group(1).lower() == "true" else "failed"), (oid.group(1) if oid else "")


class _SettleLog:
    """Engine stand-in for settle_after_pay: forwards log / cancel, and notes when it declined a save-card prompt."""

    def __init__(self, engine):
        self.engine, self.declined = engine, False

    def log(self, message, level="INFO"):
        if "Declined" in str(message):
            self.declined = True
        self.engine.log(message, level)

    def raise_if_cancelled(self):
        if hasattr(self.engine, "raise_if_cancelled"):
            self.engine.raise_if_cancelled()


class ReliancePaymentSystem(BasePaymentSystem):
    def __init__(self):
        super().__init__("Reliance Digital")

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
        """Executes Reliance Digital checkout and payment."""
        with engine.lock:
            engine.state["current_step"] = 5
            engine.state["progress"] = 90

        p_meth = (payment_method or "cards").lower()
        captcha_guard.wait_for_person(driver, engine, "the payment page")
        engine.log(f"Arrived on Reliance Digital Payment Stage. Selected Option: {p_meth.upper()}", "ACTION")
        from order_log import note_store_address
        note_store_address(engine, driver)  # 17 Dec 2026: blank 'Delivery address' rows

        # ---------------- 1. CASH ON DELIVERY (COD) ----------------
        if "cod" in p_meth:
            engine.log("Selecting Cash on Delivery on Reliance Digital...", "ACTION")
            # Only a COD control may be clicked: never "any radio" and never a label that merely
            # contains the letters "COD" (e.g. "Apply coupon CODE"). 27 Dec 2026 (review R2-3): the old XPath's
            # translate() matched radios whose value / id merely CONTAIN c-o-d ('Code10', 'pincode-110001'), so an
            # address or coupon radio was clicked, read back as 'selected' and CONFIRM ORDER went out with UPI.
            # Now see _COD_CONTROLS_JS: whole-token 'cod' value / id AND the radio's own label / row says Cash / Pay
            # on Delivery, or a label whose whole text is exactly that wording.
            try:
                # 27 Dec 2026 (H4 replica proof, fail-open): the xpath matched the DISABLED COD radio / its label, the
                # click 'succeeded' without selecting anything and CONFIRM ORDER went out with the pre-selected UPI.
                # Now: the store's 'not available' words stop the run; disabled controls are skipped; CONFIRM ORDER
                # only once a COD radio reads back as selected.
                import store_says
                words = store_says.option_unavailable(driver, COD_LABEL_RE)
                if words:
                    raise RuntimeError(store_says.unavailable_message(engine, "Reliance Digital", "Cash on Delivery", words,
                                                                      store_says.page_total(driver)))
                cod_selected = False
                offered = False
                for r in self._cod_controls(driver):
                    if not r.is_displayed() or not self._cod_control_enabled(driver, r):
                        continue
                    offered = True
                    if self.click_element_hard(driver, r):
                        if self._cod_reads_selected(driver, r):
                            cod_selected = True
                            engine.log("Selected Cash on Delivery on Reliance Digital.", "SUCCESS")
                            break
                if not cod_selected:
                    # Do NOT go on to "Confirm Order": that would submit whatever method is selected.
                    raise RuntimeError(
                        ("Reliance Digital did not select Cash on Delivery after it was clicked (no COD option reads as "
                         "selected), so CONFIRM ORDER was not pressed. Nothing was submitted.") if offered else
                        "Reliance Digital did not show a Cash on Delivery option. Nothing was submitted."
                    )

                time.sleep(1.5)
                placed = False
                for b in driver.find_elements(By.XPATH, "//button[contains(., 'CONFIRM ORDER') or contains(., 'Place Order') or contains(., 'Proceed To Pay')]"):
                    if b.is_displayed():
                        self.click_element_hard(driver, b)
                        note_final_press(engine, "CONFIRM ORDER")
                        engine.log("Clicked Confirm Order for Reliance COD!", "SUCCESS")
                        placed = True
                        break
                if not placed:
                    raise RuntimeError("Reliance Digital's COD Confirm Order button was not found. Nothing was ordered.")
            except Exception as e:
                engine.log(f"Reliance COD step failed: {e}", "ERROR")
                raise

            confirmed, order_id = self.watch_order_confirmation(driver, timeout=12)
            engine.finish_flow(
                success=confirmed,
                status_title="Order Confirmed (Cash on Delivery)" if confirmed else "Place Order clicked - confirmation not seen",
                reason=f"Reliance Digital order confirmed! Order ID: {order_id}." if confirmed else "COD selected on Reliance Digital. Verify in Chrome.",
                card_last4="COD",
                product_name=product_name,
                status=None if confirmed else "awaiting_confirmation",
            )
            # The outcome (confirmed or awaiting confirmation) is already recorded by finish_flow.
            # Returning False here made the caller raise and mark the run as an error.
            return True

        # ---------------- 2. UPI ----------------
        # Observed 7 Dec 2026: Reliance shows "Pay Now" on /cart/order-review; the payment methods appear only
        # after it, on the JioOnePay gateway (payments.jio.com), where UPI is "Pay via QR Code". "Pay Now" is a
        # guarded final step (review_guard pauses for approval). After approval: open the gateway, pick
        # "Pay via QR Code" and stop before "Generate QR code" - the person scans and pays in their UPI app.
        elif "upi" in p_meth:
            engine.log("Handling Reliance UPI payment (JioOnePay gateway).", "ACTION")
            self._open_jioonepay(driver, engine)
            from payment_systems.jiomart_payment import JioMartPaymentSystem
            gateway = JioMartPaymentSystem()
            selected = False
            for _ in range(25):
                if any(gateway._click_label(driver, label) for label in ("pay via qr code", "upi", "pay via upi")):
                    selected = True
                    break
                time.sleep(1)
            if not selected:
                raise RuntimeError("The JioOnePay page did not show a UPI / QR option. Nothing was paid.")
            engine.log("Selected 'Pay via QR Code' on JioOnePay.", "SUCCESS")
            time.sleep(1.5)
            if gateway.generate_qr(driver, engine):  # already approved at "Pay Now": no second pause
                with engine.lock:
                    engine.state["status"] = "awaiting_upi_qr"
                    engine.state["upi_qr_active"] = True
                engine.finish_flow(success=True, status_title="Awaiting UPI payment",
                                   reason="Reliance Digital: UPI QR is on screen (live view). Scan and pay it in a UPI app.",
                                   card_last4="UPI", product_name=product_name, status="awaiting_upi_qr")
                return True
            with engine.lock:
                engine.state["status"] = "awaiting_upi_qr"
                engine.state["upi_qr_active"] = True
            engine.finish_flow(
                success=True,
                status_title="Awaiting UPI payment",
                reason="Reliance Digital: JioOnePay is open with 'Pay via QR Code' selected; scan and pay in a UPI app.",
                card_last4="UPI",
                product_name=product_name,
                status="awaiting_upi_qr",
            )
            return True

        # ---------------- 3. CARDS / NET BANKING (JioOnePay, after Pay Now) ----------------
        # Observed 8 Dec 2026: card and bank choices exist only on JioOnePay, after Reliance's "Pay Now" (guarded final
        # step: Reliance records the order there). The old code typed into any input with 'card' in its id on the
        # order-review page; now: Pay Now (approval) -> JioOnePay -> the same card / bank steps as JioMart.
        else:
            from payment_systems.jiomart_payment import JioMartPaymentSystem
            self._open_jioonepay(driver, engine)
            gateway = JioMartPaymentSystem()
            if "netbank" in p_meth:
                return gateway.pay_netbanking(driver, engine, product_name, store="Reliance Digital")
            # 17 Dec 2026: Reliance's own card step (same JioOnePay form as JioMart) with the Flipkart/Amazon ending:
            # save-card prompt declined, settle_after_pay, honest bounce, 'awaiting_bank' for the dashboard OTP step.
            return self._pay_card(driver, engine, product_name, card_index, custom_card, gateway)

    @staticmethod
    def _cod_target(driver, control):
        """The radio a COD control stands for: itself, its label's `for` target or the radio inside the label. Reads
        every attribute defensively (a control that cannot say what it is counts as the radio itself)."""
        tag = str(getattr(control, "tag_name", "") or "").lower()
        if tag in ("", "input"):
            return control
        get_attribute = getattr(control, "get_attribute", None)
        try:
            target = get_attribute("for") if get_attribute else None
            if target:
                found = driver.find_elements(By.ID, target)
                if found:
                    return found[0]
            find = getattr(control, "find_elements", None)
            inside = find(By.XPATH, ".//input[@type='radio']") if find else []
            return inside[0] if inside else None
        except Exception:  # noqa: BLE001
            return None

    def _cod_control_enabled(self, driver, control) -> bool:
        """False for a greyed COD radio (disabled / aria-disabled, or inside an aria-disabled row / disabled fieldset)
        or a label whose radio is disabled."""
        if control_disabled(driver, control):
            return False
        radio = self._cod_target(driver, control)
        for el in (control, radio):
            if el is None:
                continue
            try:
                is_enabled = getattr(el, "is_enabled", None)
                if is_enabled is not None and not is_enabled():
                    return False
                get_attribute = getattr(el, "get_attribute", None)
                if get_attribute is not None and (get_attribute("disabled") is not None
                                                  or str(get_attribute("aria-disabled") or "").lower() == "true"):
                    return False
            except Exception:  # noqa: BLE001  (stale / gone: not a control we may click)
                return False
        return True

    @staticmethod
    def _reads_selected(el):
        """True / False from el.is_selected(); None when the object has no such method (a non-Selenium stand-in).
        A Selenium element that fails to answer (stale) reads as not selected."""
        is_selected = getattr(el, "is_selected", None)
        if is_selected is None:
            return None
        try:
            return bool(is_selected())
        except Exception:  # noqa: BLE001
            return False

    @staticmethod
    def _token_xpath(attr: str) -> str:
        """XPath test: @attr holds 'cod' as a whole token ('cod', 'COD', 'cod-option', 'pay_cod'), never 'code',
        'promoCode', 'pinCode' or 'barcode'."""
        t = f"translate(@{attr}, 'ABCDEFGHIJKLMNOPQRSTUVWXYZ', 'abcdefghijklmnopqrstuvwxyz')"
        ends = " or ".join(f"substring({t}, string-length({t}) - 3) = '{sep}cod'" for sep in "-_ ")
        mids = " or ".join(f"contains({t}, '{a}cod{b}')" for a in "-_ " for b in "-_ ")
        starts = " or ".join(f"starts-with({t}, 'cod{sep}')" for sep in "-_ ")
        return f"({t} = 'cod' or {starts} or {mids} or {ends})"

    @classmethod
    def cod_xpath(cls) -> str:
        """The XPath of the page's COD controls: whole-token 'cod' radios and exact COD labels (see _cod_controls)."""
        lower = "translate(normalize-space(.), 'ABCDEFGHIJKLMNOPQRSTUVWXYZ', 'abcdefghijklmnopqrstuvwxyz')"
        return (f"//input[@type='radio' and ({cls._token_xpath('value')} or {cls._token_xpath('id')})]"
                f" | //label[{lower}='cash on delivery' or {lower}='pay on delivery' or {lower}='cod'"
                # (the words as written on the page; kept for stand-ins that look the label up by them)
                " or normalize-space(.)='Cash on Delivery']")

    _COD_ROW_JS = r"""
const r = arguments[0], pat = /cash on delivery|pay on delivery/i;
const norm = t => String(t || '').replace(/\s+/g, ' ').trim();
if (r.tagName === 'LABEL') return pat.test(norm(r.innerText)) || /^cod$/i.test(norm(r.innerText));
const labs = [...(r.labels || [])].map(l => norm(l.innerText)).join(' ') || norm((r.closest('label') || {}).innerText);
if (pat.test(labs)) return true;
for (let n = r.parentElement, k = 0; n && k < 3; n = n.parentElement, k++) {
  if (n.querySelectorAll('input[type=radio]').length > 1) break;   // past this option's own row
  if (pat.test(norm(n.innerText).slice(0, 200))) return true;
}
return false;"""

    def _cod_controls(self, driver) -> list:
        """The page's COD controls: radios whose value / id holds 'cod' as a whole token AND whose own label / row says
        Cash / Pay on Delivery, and labels whose whole text is exactly 'Cash on Delivery' / 'Pay on Delivery' / 'COD'.
        27 Dec 2026 (review R2-3): replaces an XPath whose translate() matched any value / id CONTAINING c-o-d."""
        try:
            found = driver.find_elements(By.XPATH, self.cod_xpath())
        except Exception:  # noqa: BLE001
            return []
        out = []
        for el in found:
            try:
                says_cod = driver.execute_script(self._COD_ROW_JS, el)
            except AttributeError:
                says_cod = True   # a stand-in driver that cannot run scripts (unit tests): the XPath alone decides
            except Exception:  # noqa: BLE001  (stale / gone)
                says_cod = False
            if says_cod:
                out.append(el)
        return out

    def _cod_radio_selected(self, driver, control) -> bool:
        """The clicked COD control's OWN radio reads back as selected. 27 Dec 2026 (review R2-3): no page-wide fallback
        any more (it counted any selected radio whose id merely contained 'cod', e.g. 'pincode'); a label without a
        radio of its own counts only when the page shows a checked, enabled COD radio (cod_is_selected). Only an object
        without is_selected() (a non-Selenium stand-in) keeps the old trust in the click."""
        radio = self._cod_target(driver, control)
        if radio is not None:
            return self._reads_selected(radio) is not False  # True, or None = cannot be asked (see above)
        return cod_is_selected(driver, wait=0)

    def _cod_reads_selected(self, driver, control) -> bool:
        """After the click: a COD control reads back as selected within ~1.5 s (the store's script may take a moment).
        Either H6's radio read-back (_cod_radio_selected) or the release guard's page check (cod_is_selected: a checked,
        ENABLED COD radio / checkbox / aria-checked option) counts."""
        for _ in range(3):
            time.sleep(0.5)
            if self._cod_radio_selected(driver, control):
                return True
        return False

    # ---------------- JioOnePay card (payments.jio.com), after Reliance's Pay Now ----------------
    GATEWAY_HOST = JIOONEPAY_HOST  # tests point this at a local replica ('' = file:// page)

    def _on_gateway(self, driver) -> bool:
        try:
            url = driver.current_url or ""
        except Exception:  # noqa: BLE001
            return False
        return (self.GATEWAY_HOST in url) if self.GATEWAY_HOST else url.startswith("file:")

    def _pay_card(self, driver, engine, product_name: str, card_index: int, custom_card, gateway) -> bool:
        card = get_configured_card(engine, card_index, custom_card)
        number = "".join(ch for ch in str(card.get("number", "")) if ch.isdigit())
        last4 = card_last4(card)
        expiry = str(card.get("expiry", "")).strip()
        cvv = str(card.get("cvv", "")).strip()
        holder = str(card.get("name") or card.get("holder") or "").strip()
        check_mode = bool((getattr(engine, "run_context", None) or {}).get("card_form_check"))
        if len(last4) != 4:
            raise ValueError("The selected card has no last 4 digits.")
        store = "Reliance Digital"

        engine.log(f"Opening {store} cards (JioOnePay) for the selected card ending in {last4}.", "ACTION")
        if not check_mode and select_saved_card_generic(driver, last4):
            engine.log(f"Chose the saved JioOnePay card ending in {last4}.", "SUCCESS")
            time.sleep(1.0)
            if cvv_length_anywhere(driver) >= 0:  # the saved card asks for its CVV
                if not (cvv and fill_cvv_anywhere(driver, cvv, last4)):  # that card's own CVV box (R2-4)
                    wait_for_person_cvv(driver, engine, last4, store)
                else:
                    engine.log(f"Entered the CVV for the card ending in {last4} (from the local cards file).", "SUCCESS")
        elif not check_mode and not card_has_full_details(card):
            account = (getattr(engine, "run_context", None) or {}).get("account", "?")
            raise card_not_saved_error(store, last4, account)
        else:
            opened = (gateway.open_new_card_form(driver, engine)
                      or gateway._click_label(driver, "credit / debit card")
                      or gateway._click_label(driver, "credit/debit card")
                      or gateway._click_label(driver, "debit / credit card")
                      or gateway._click_label(driver, "add a new card"))
            if not opened:
                engine.log("JioOnePay's card option label was not found. Looking for the card form directly.", "WARNING")
            time.sleep(1.0)
            stop_if_card_check(driver, engine, store)  # card check mode ends here: nothing typed
            if not gateway._fill_card(driver, number, holder, expiry, cvv, last4):
                raise RuntimeError(f"Could not enter the selected card ending in {last4} on JioOnePay. Payment was not submitted.")
            engine.log(f"Entered the selected card ending in {last4}.", "SUCCESS")

        if decline_save_card_prompt(driver, clicker=self.click_element_hard):
            engine.log("Declined JioOnePay's save-card prompt (the card is not stored).", "INFO")
            time.sleep(0.8)
        # 27 Dec 2026 (owner rule): a pre-ticked 'save this card' box inside the form is unticked (read back) before Pay
        untick_save_card_boxes(driver, "JioOnePay", engine)
        if not self._press_card_pay(driver, gateway, last4):
            raise RuntimeError(f"JioOnePay did not show a Pay button after the card ending in {last4} was entered. Nothing was paid.")
        note_final_press(engine, "JioOnePay Pay")
        # 17 Dec 2026 14:53 live: Pay was 'pressed' but JioOnePay kept the filled card form; make sure it was taken.
        # 27 Dec 2026: a card refusal under the form (expired / wrong CVV / card type) IS the answer: never press again.
        if not self._form_left(driver, 8.0):
            refusal = self._form_refusal(driver)
            if refusal:
                raise self._card_refused(last4, refusal)
            untick_save_card_boxes(driver, "JioOnePay", engine)
            if self._pay_untaken(driver) and self._press_card_pay(driver, gateway, last4):
                engine.log("JioOnePay still showed the card form after Pay; pressed its Pay once more.", "WARNING")
            if not self._form_left(driver, 15.0):
                refusal = self._form_refusal(driver)
                if refusal:
                    raise self._card_refused(last4, refusal)
                raise RuntimeError(f"JioOnePay did not take the Pay press for the card ending in {last4}: its card form "
                                   "is still on screen. Nothing was paid. Start again, or pay by UPI / Net Banking.")
        refusal = self._form_refusal(driver)
        if refusal:
            raise self._card_refused(last4, refusal)
        engine.log(f"Submitted the card ending in {last4} on JioOnePay. The bank's OTP page follows.", "SUCCESS")

        where, said = self._settle_card(driver, engine, gateway, last4)
        if where not in ("bank", "paid", "failed", "bounced") and self._on_gateway(driver) and self._card_form_open(driver):
            raise RuntimeError(f"JioOnePay came back to its card form for the card ending in {last4} and no bank page "
                               "opened. Nothing was paid. Start again, or pay by UPI / Net Banking.")
        status, order_id = order_status_from_url(self._url(driver))
        if status == "paid":
            engine.finish_flow(success=True, status_title=f"{store} Order Confirmed",
                               reason=f"Reliance Digital confirmed the paid order{f' (Order ID {order_id})' if order_id else ''}.",
                               card_last4=last4, product_name=product_name, status=None)
            return True
        if status == "failed":
            raise RuntimeError(f"Reliance Digital returned 'payment not successful' for the card ending in {last4} "
                               "(order-status success=false). Nothing was paid; the unpaid Reliance order lapses. "
                               "Check the card, or pay by UPI / Net Banking.")
        if where == "bounced" and CARD_REFUSAL_RE.search(said or ""):
            raise self._card_refused(last4, said)
        if where == "bounced":
            raise RuntimeError(f"JioOnePay did not open the bank page for the card ending in {last4}: it came back with "
                               f"'{said or 'payment failed'}'. Nothing was paid (the unpaid Reliance order lapses). "
                               "Check the card, or pay by UPI / Net Banking.")
        engine.finish_flow(
            success=True,
            status_title="Payment Gateway Awaiting Bank OTP",
            reason=(f"Card ending in {last4} submitted on JioOnePay. Type the bank OTP in the dashboard's Bank OTP box; "
                    "the order is confirmed here once the payment succeeds."),
            card_last4=last4,
            product_name=product_name,
            status="awaiting_bank",
        )
        return True

    # only a card number the person can SEE counts (16:01 live: JioOnePay's OTP panel covered the filled form)
    _CARD_FORM_JS = r"""return [...document.querySelectorAll('input')].some(i => { const r = i.getBoundingClientRect();
      if (!(r.width > 8 && r.height > 8 && /^\d{13,19}$/.test((i.value || '').replace(/[\s-]/g, '')))) return false;
      if (r.bottom < 0 || r.top > innerHeight) return true;
      const e = document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2); return !!e && (e === i || i.contains(e) || e.contains(i)); });"""

    def _card_form_open(self, driver) -> bool:
        """JioOnePay's card form with our card number still typed in it is on screen."""
        try:
            driver.switch_to.default_content()
            return bool(driver.execute_script(self._CARD_FORM_JS))
        except Exception:  # noqa: BLE001
            return False

    def _pay_untaken(self, driver) -> bool:
        """JioOnePay still shows the filled card form with nothing else happening: no save-card prompt, no failure
        note (those are answers to our Pay and are handled by _settle_card)."""
        if not (self._on_gateway(driver) and self._card_form_open(driver)):
            return False
        try:
            if save_card_prompt_visible(driver):
                return False
            from upi_watch import find_otp_box
            box = find_otp_box(driver)
            driver.switch_to.default_content()
            if box is not None:  # JioOnePay's own 'OTP Verification' panel (or a bank box) answered our Pay
                return False
        except Exception:  # noqa: BLE001
            pass
        return not (self._gateway_failure(driver) or card_form_message(driver))

    def _form_refusal(self, driver) -> str:
        """On JioOnePay with the card form still there: its words refusing the card, else the error line under the
        filled form, else ''."""
        if not self._on_gateway(driver):
            return ""
        said = self._gateway_failure(driver)
        if said and CARD_REFUSAL_RE.search(said):
            return said
        return card_form_message(driver) if self._card_form_open(driver) else ""

    @staticmethod
    def _card_refused(last4: str, said: str) -> RuntimeError:
        return RuntimeError(f"JioOnePay (Reliance Digital's payment page) refused the card ending in {last4}: '{said}'. "
                            "Pay was not pressed again and no bank page opened. Nothing was paid (the unpaid Reliance "
                            "order lapses). Use another card (check its expiry and CVV in Account Setup -> Cards), or pay "
                            "by UPI / Net Banking.")

    def _form_left(self, driver, seconds: float) -> bool:
        """True once Pay got an answer (form gone, prompt or failure note shown) within `seconds`."""
        end = time.time() + seconds
        while time.time() < end:
            if not self._pay_untaken(driver):
                return True
            time.sleep(0.5)
        return not self._pay_untaken(driver)

    @staticmethod
    def _url(driver) -> str:
        try:
            driver.switch_to.default_content()
        except Exception:  # noqa: BLE001
            pass
        try:
            return driver.current_url or ""
        except Exception:  # noqa: BLE001
            return ""

    # The element the card's own 'Pay ₹…' follows on JioOnePay: the new-card number box, else the chosen saved card's
    # CVV box, else the saved card's row (masked number ending in last4). Net-banking rows carry their own 'Pay ₹…', so a
    # pay button is never taken from the whole page when there are several.
    _CARD_ANCHOR_JS = r"""const last4 = arguments[0];
      const vis = e => { const r = e.getBoundingClientRect(); return r.width > 4 && r.height > 4 && getComputedStyle(e).visibility !== 'hidden'; };
      const ins = [...document.querySelectorAll('input')].filter(vis);
      const num = ins.find(i => /cardnumber|cc-number/i.test((i.name || '') + ' ' + (i.autocomplete || '') + ' ' + (i.id || '')));
      if (num) return num;
      const cvv = ins.find(i => /cvv|cvc|cc-csc|security code/i.test([i.name, i.id, i.placeholder, i.autocomplete, i.getAttribute('aria-label')].join(' ')));
      if (cvv) return cvv;
      if (!/^\d{4}$/.test(last4 || '')) return null;
      const re = new RegExp('(?:[*xX\u2022\u25cf\u00b7]\\s*){2,}[\\s-]*' + last4 + '\\b');
      const rows = [...document.querySelectorAll('div, li, label, span, p')].filter(e => vis(e) && re.test(e.innerText || ''));
      rows.sort((a, b) => (a.innerText || '').length - (b.innerText || '').length);
      return rows[0] || null;"""
    _PAY_COUNT_JS = r"""const want = new RegExp(arguments[0], 'i'), skip = new RegExp(arguments[1], 'i');
      return [...document.querySelectorAll('button, input[type=submit], [role=button]')].filter(e => e.offsetParent
        && !e.disabled && want.test(((e.innerText || e.value || '') + '').replace(/\s+/g, ' ').trim())
        && !skip.test(((e.innerText || e.value || '') + ''))).length;"""

    def _press_card_pay(self, driver, gateway, last4: str) -> bool:
        """JioOnePay's 'Pay ₹…' that belongs to the card (the next one after its anchor), else 'Pay now' / 'Make
        payment', else the generic final-pay matcher only when the page has a single pay button."""
        try:
            driver.switch_to.default_content()
        except Exception:  # noqa: BLE001
            pass
        anchor = None
        row = chosen_card_row(driver)
        if row is not None:  # a saved card was chosen: its own CVV box (else its row) is the anchor (review R2-4)
            try:
                anchor = driver.execute_script(_CVV_IN_ROW_JS, row) or row
            except Exception:  # noqa: BLE001
                anchor = None
        if anchor is None:
            try:
                anchor = driver.execute_script(self._CARD_ANCHOR_JS, last4)
            except Exception:  # noqa: BLE001
                anchor = None
        if anchor is not None and gateway._click_pay_after(driver, anchor):
            return True
        if gateway._click_label(driver, "pay now") or gateway._click_label(driver, "make payment"):
            return True
        try:
            many = int(driver.execute_script(self._PAY_COUNT_JS, PAY_BUTTON_RE.pattern, PAY_BUTTON_SKIP_RE.pattern) or 0)
        except Exception:  # noqa: BLE001
            many = 0
        if many > 1:
            logger.warning("JioOnePay shows %s pay buttons and none follows the card: not guessing.", many)
            return False
        return click_pay_button(driver, last4, clicker=self.click_element_hard)

    def _gateway_failure(self, driver) -> str:
        """The failure wording JioOnePay shows on its own page, or ''."""
        try:
            text = driver.execute_script("return document.body ? document.body.innerText : ''") or ""
        except Exception:  # noqa: BLE001
            return ""
        card = card_refusal_words(text)  # the store's whole sentence ('The card you entered has expired')
        if card:
            return card
        m = GATEWAY_FAILED_RE.search(" ".join(text.split()))
        return m.group(1).strip()[:100] if m else ""

    def _settle_card(self, driver, engine, gateway, last4: str, rounds: int = 7, step: float = 5.0) -> Tuple[str, str]:
        """After the card's Pay on JioOnePay: ('bank' | 'bounced' | 'paid' | 'failed' | 'unknown', JioOnePay's words).
        settle_after_pay runs with presses=0: it declines save-card prompts and reports bank / bounce but never presses
        a Pay button itself (on JioOnePay a second 'Pay ₹…' could be another bank's net-banking row or a second card
        submit; on Reliance's own page 'Pay Now' would start a new payment). Our card Pay is pressed again at most
        once, and only on JioOnePay right after its save-card prompt was declined."""
        repressed = False
        where = "unknown"
        tap = _SettleLog(engine)  # settle_after_pay may decline a prompt itself; our Pay is then pressed once more here
        for _ in range(rounds):
            if hasattr(engine, "raise_if_cancelled"):
                engine.raise_if_cancelled()
            if (not repressed and self._on_gateway(driver) and save_card_prompt_visible(driver)
                    and decline_save_card_prompt(driver, clicker=self.click_element_hard)):
                engine.log("Declined JioOnePay's save-card prompt after Pay.", "ACTION")
                tap.declined = True
                time.sleep(1.2)
            if (tap.declined and not repressed and self._on_gateway(driver) and not save_card_prompt_visible(driver)
                    and self._press_card_pay(driver, gateway, last4)):
                repressed = True
                engine.log("Pressed JioOnePay's Pay again after the card prompt.", "ACTION")
                time.sleep(2.0)
            where = settle_after_pay(driver, tap, self.GATEWAY_HOST, seconds=step, presses=0)
            status, _oid = order_status_from_url(self._url(driver))
            if status:
                return status, ""
            if where == "bank":
                return "bank", ""
            if where == "bounced" or (self._on_gateway(driver) and self._gateway_failure(driver)):
                # a static line is not a bounce: the failure must still be there a moment later, still on JioOnePay,
                # with no bank step opened meanwhile
                time.sleep(2.5)
                said = self._gateway_failure(driver) if self._on_gateway(driver) else ""
                if said and settle_after_pay(driver, tap, self.GATEWAY_HOST, seconds=1, presses=0) != "bank":
                    return "bounced", said
        return where, ""

    @staticmethod
    def _pay_button(driver):
        """Pay Now, ignoring buttons Reliance redraws while we look (stale element, 9 Dec 2026)."""
        for _ in range(10):
            for b in driver.find_elements(By.CSS_SELECTOR, "button"):
                try:
                    text = " ".join((b.text or "").split())
                    # 'Pay Now' (seen live) or any other final wording ('Make payment', 'Place your order',
                    # 'Pay ₹…', 'Confirm & Pay'; base_payment.PAY_BUTTON_RE, 17 Dec 2026); never a UPI / EMI row
                    if b.is_displayed() and (text.lower() in ("pay now", "proceed to pay", "proceed to payment")
                                             or (PAY_BUTTON_RE.match(text) and not PAY_BUTTON_SKIP_RE.search(text))):
                        return b
                except Exception:
                    continue
            time.sleep(0.5)
        return None

    @staticmethod
    def _wait_settled(driver, limit: float = 12.0) -> None:
        """16 Dec 2026 (QA by eye, profiles 5 and 6): a loading spinner was still over 'My Bag' when the final step was
        reached (Reliance recalculates its offer). Wait until no loader is visible and the page text has not changed
        for 2 s (at most `limit` s), so the total read and the Pay Now click are on the finished page."""
        js = ("const vis = e => e.offsetWidth || e.offsetHeight; return JSON.stringify({t: (document.body ? document.body.innerText : '').length,"
              " busy: [...document.querySelectorAll('[class*=loader i],[class*=spinner i],[class*=loading i],[role=progressbar]')].some(vis)});")
        start, last, stable = time.time(), None, 0.0
        while time.time() - start < limit:
            try:
                now = driver.execute_script(js)
            except Exception:
                return
            busy = '"busy":true' in (now or "")
            if now == last and not busy:
                stable += 0.5
                if stable >= 2.0:
                    return
            else:
                stable = 0.0
            last = now
            time.sleep(0.5)

    def _open_jioonepay(self, driver, engine) -> None:
        """Reliance 'Pay Now' -> the JioOnePay payment page. The approval pause comes FIRST and the button is looked up
        afterwards: 9 Dec 2026 Reliance redrew order review during the pause (address switch) and the click on the
        button found before it did nothing. Normal element click (the CDP click misses this React button headless)."""
        import review_guard
        if self._pay_button(driver) is None:
            raise RuntimeError("Reliance Digital's Pay Now button was not found. Nothing was paid.")
        self._wait_settled(driver)
        review_guard.confirm_final(driver, "Pay Now")
        # 27 Dec 2026 (edge-case review R2 #8, P1): Pay Now is pressed ONCE. Reliance records the order at this press; the
        # old second press "if the page did not react" also fired while order review still showed its spinner (> 15 s),
        # which can record a second order. A slow page now ends with "check My Orders", never a second press.
        pay = self._pay_button(driver)
        if pay is None:
            raise RuntimeError("Reliance Digital's Pay Now button disappeared. Nothing was paid.")
        driver.execute_script("arguments[0].scrollIntoView({block: 'center'});", pay)
        time.sleep(0.5)
        try:
            pay.click()
        except Exception:
            driver.execute_script("arguments[0].click();", pay)
        note_final_press(engine, "Pay Now")
        for _ in range(30):
            if "payments.jio.com" in (driver.current_url or ""):
                return
            body = (driver.execute_script("return document.body ? document.body.innerText : ''") or "").lower()
            if "currently unavailable for the selected pin code" in body:
                # 9 Dec 2026: Reliance checks delivery only at Pay Now ("The product is currently unavailable for
                # the selected PIN Code. Please add another PIN Code."); nothing is recorded or paid.
                # 17 Dec 2026: the PIN was hard-coded as 110001 here; say the PIN the order review delivers to
                pins = re.findall(r"\b[1-9]\d{5}\b", driver.execute_script(
                    "const h = [...document.querySelectorAll('*')].find(e => e.childElementCount < 3 && /^Delivering to/i"
                    ".test((e.innerText||'').trim())); let b = h; for (let i = 0; b && i < 4 && (b.innerText||'').length < 60; i++)"
                    " b = b.parentElement; return b ? b.innerText : '';") or "")
                where = f"PIN code {pins[-1]}" if pins else "selected PIN code"
                refusal = RuntimeError(f"Reliance Digital does not deliver this product to the {where} "
                                       "right now (Reliance said so after Pay Now). Nothing was ordered or paid.")
                refusal.nothing_ordered = True  # the store's own refusal at Pay Now (seen live 9 Dec): no order exists
                raise refusal
            time.sleep(1)
        raise RuntimeError("Reliance Digital did not open its payment page (JioOnePay) within 30 s after Pay Now. Pay Now "
                           "was pressed once and is not pressed again: Reliance may have recorded the order. Check "
                           "Reliance Digital's My Orders before ordering again.")
