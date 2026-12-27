"""
Dedicated JioMart Autonomous Payment System
Handles:
- Cash on Delivery (COD) auto-selection
- Order placement progression
- Real JioMart Order ID extraction
- UPI & Card injection
"""

import re
import time

import captcha_guard
import logging
from typing import Dict, Any, Optional
from selenium.webdriver.common.by import By

from .base_payment import (_CVV_IN_ROW_JS, chosen_card_row, note_final_press, final_pressed, save_card_prompt_visible, BasePaymentSystem, bank_names, card_has_full_details, card_last4, card_not_saved_error,
                           cvv_length_anywhere, fill_cvv_anywhere, get_configured_card, select_saved_card_generic,
                           stop_if_card_check, wait_for_person_cvv, click_pay_button, decline_save_card_prompt,
                           settle_after_pay, PAY_BUTTON_RE, PAY_BUTTON_SKIP_RE, CARD_REFUSAL_RE,
                           CARD_REFUSAL_SENTENCE_JS, card_form_message, page_card_refusal, split_expiry,
                           untick_save_card_boxes)

logger = logging.getLogger("JioMartPaymentSystem")


class JioMartPaymentSystem(BasePaymentSystem):
    def __init__(self):
        super().__init__("JioMart")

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
        """Executes JioMart checkout and payment."""
        with engine.lock:
            engine.state["current_step"] = 5
            engine.state["progress"] = 90

        p_meth = (payment_method or "cards").lower()
        captcha_guard.wait_for_person(driver, engine, "the payment page")
        engine.log(f"Arrived on JioMart Payment Stage. Selected Option: {p_meth.upper()}", "ACTION")
        from order_log import note_store_address
        note_store_address(engine, driver)  # 17 Dec 2026: blank 'Delivery address' rows
        self._advance_to_payment(driver, engine)

        if "cod" in p_meth:
            return self._pay_cod(driver, engine, product_name)
        if "upi" in p_meth:
            return self._pay_upi(driver, engine, product_name, upi_id)
        if "netbank" in p_meth:
            return self.pay_netbanking(driver, engine, product_name)
        return self._pay_card(driver, engine, product_name, card_index, custom_card)

    def _advance_to_payment(self, driver, engine, timeout: int = 30) -> None:
        """27 Dec 2026 (edge-case review R2 #5, P0): the old loop pressed the FIRST visible 'Deliver here' (one per
        saved address: not the chosen one) and any bare 'Continue' (on JioOnePay: next to a pre-selected instrument)
        for up to 30 s. Now 'Deliver here' is pressed only on the row of the address chosen for this order (or the only
        row there is when no address was chosen), and 'Continue' only off the payment gateway and only when the page's
        delivering-to block (if it shows one) is the chosen address."""
        engine.log("Continuing JioMart checkout to the payment page...", "ACTION")
        deadline = time.time() + timeout
        while time.time() < deadline:
            engine.raise_if_cancelled()
            if self._payment_ready(driver):
                engine.log("JioMart payment options are on screen.", "SUCCESS")
                return
            if self._click_label(driver, "proceed to checkout"):
                engine.log("Advanced the JioMart checkout step.", "SUCCESS")
                time.sleep(1.5)
                continue
            if "payments.jio.com" not in (driver.current_url or ""):
                if self._deliver_here_for_chosen(driver, engine) or (
                        self._address_step_ok(driver, engine) and self._click_label(driver, "continue")):
                    engine.log("Advanced the JioMart checkout step.", "SUCCESS")
                    time.sleep(1.5)
                    continue
            time.sleep(1.0)
        if not self._payment_ready(driver):
            engine.log(f"JioMart payment options were not seen within {timeout} s (page: {(driver.current_url or '')[:90]}). "
                       "Trying the payment controls anyway.", "WARNING")

    # every visible 'Deliver here' control with the text of its own address row (the largest ancestor holding exactly
    # one 'Deliver here')
    _DELIVER_ROWS_JS = r"""
const vis = e => !!(e.offsetWidth || e.offsetHeight || e.getClientRects().length);
const norm = t => String(t || '').replace(/\s+/g, ' ').trim();
const isBtn = e => /^deliver here$/i.test(norm(e.innerText || e.value));
const btns = [...document.querySelectorAll('button, a, input[type=button], input[type=submit], [role=button], span, div')]
  .filter(e => vis(e) && isBtn(e) && ![...e.children].some(isBtn));
const count = n => [...n.querySelectorAll('button, a, input, [role=button], span, div')].filter(x => vis(x) && isBtn(x) && ![...x.children].some(isBtn)).length;
return btns.map(b => { let row = b, n = b; while (n.parentElement && n.parentElement !== document.body && count(n.parentElement) <= 1) { n = n.parentElement; row = n; }
  return [b, (row.innerText || '').slice(0, 600)]; });"""

    def _deliver_here_for_chosen(self, driver, engine) -> bool:
        """Press 'Deliver here' on the chosen address's own row. False when the page shows no 'Deliver here'. Raises
        (nothing pressed) when none of the rows is the chosen address, or several rows are offered and no address was
        chosen for this order."""
        try:
            driver.switch_to.default_content()
            rows = driver.execute_script(self._DELIVER_ROWS_JS) or []
        except Exception:  # noqa: BLE001
            return False
        if not rows:
            return False
        chosen = (getattr(engine, "run_context", None) or {}).get("delivery_address")
        if isinstance(chosen, dict) and chosen.get("pincode"):
            import delivery_addresses
            pick = next((b for b, text in rows if delivery_addresses.matches(chosen, text or "")), None)
            if pick is None:
                raise RuntimeError(f"JioMart lists {len(rows)} saved address(es) with 'Deliver here', but none is the chosen "
                                   f"address ({chosen.get('label') or ''} {chosen.get('pincode')}). Nothing was pressed. "
                                   "Nothing was ordered.")
        elif len(rows) == 1:
            pick = rows[0][0]
        else:
            raise RuntimeError(f"JioMart asks which of {len(rows)} saved addresses to deliver to, and no address was chosen "
                               "for this order, so none was pressed. Nothing was ordered; choose a delivery address.")
        if not self.click_element_hard(driver, pick):
            return False
        engine.log("Pressed 'Deliver here' on the chosen address's own row.", "ACTION")
        return True

    def _address_step_ok(self, driver, engine) -> bool:
        """The page's delivering-to block (when it shows one) is the address chosen for this order. A wrong one stops."""
        ctx = getattr(engine, "run_context", None) or {}
        try:
            text = driver.execute_script("return document.body ? document.body.innerText.slice(0, 30000) : ''") or ""
        except Exception:  # noqa: BLE001
            return False
        import review_guard
        wrong = review_guard.address_mismatch(text, ctx.get("delivery_address"))
        if not wrong and not isinstance(ctx.get("delivery_address"), dict) and ctx.get("own_address_pins"):
            import delivery_addresses
            wrong = delivery_addresses.own_address_mismatch(review_guard.delivering_to_texts(text), ctx["own_address_pins"])
        if wrong:
            raise RuntimeError(f"{wrong} (JioMart, before 'Continue'; nothing was pressed). Nothing was ordered.")
        return True

    def _payment_ready(self, driver) -> bool:
        try:  # visible text, not page_source (script text gave false 'payment page' reads; 17 Dec 2026 review)
            body = (driver.execute_script("return document.body ? document.body.innerText : ''") or "").lower()
        except Exception:
            return False
        return "cash on delivery" in body and any(
            token in body for token in ("credit", "debit", "upi", "place order", "make payment")
        )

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

    # 27 Dec 2026 (H4 replica proof, fail-open): the old step clicked a GREYED 'Cash on Delivery' row and then pressed
    # 'Place order' with the method JioMart had pre-selected (UPI). Now: the store's 'not available' words stop the run
    # (as on Flipkart), and Place order is pressed only when Cash on Delivery is really the selected method.
    _COD_SELECTED_JS = r"""
const pat = /cash on delivery|pay on delivery|\bcod\b/i;
const vis = e => !!e && !!(e.offsetWidth || e.offsetHeight || e.getClientRects().length);
const othersRe = /\b(UPI|Credit|Debit|Card|Net ?Banking|EMI|Wallet|Pay Later|QR)\b/i;
// 27 Dec 2026 (review R2 #14): JioMart's own COD wording names UPI ("Place order now and pay via cash/UPI upon
// receiving"); that description is part of the COD row, not another method, so it no longer makes every real COD
// read 'unknown' (still fail-closed: anything else naming UPI / Card stops the climb).
const codNote = /(pay\s+(via|by|using|with)\s+)?cash\s*(\/|or|&)\s*upi(\s+(upon|on|at)\s+(receiving|delivery)[^.\n]*)?/gi;
const others = { test: t => othersRe.test(String(t || '').replace(codNote, ' ')) };
const labelOf = r => {
  const parts = [r.value || '', r.id || '', r.getAttribute('aria-label') || ''];
  if (r.labels) for (const l of r.labels) parts.push(l.innerText || '');
  let n = r.parentElement;
  for (let i = 0; n && i < 3; i++, n = n.parentElement) {
    if (n.querySelectorAll('input[type=radio], [role=radio]').length > 1) break;
    // 27 Dec 2026 (release guard, v1.1.0 merge): with ONE radio on the page (UPI pre-selected, COD a plain greyed row)
    // the climb reached the whole section and its 'Cash on Delivery' text made UPI read as COD. A container that is
    // long or also names another method is past this option's own row.
    const t = n.innerText || '';
    if (t.length >= 200 || others.test(t.replace(/cash on delivery|pay on delivery|\bcod\b/gi, ' '))) break;
    parts.push(t.slice(0, 120));
  }
  return parts.join(' ');
};
const radios = [...document.querySelectorAll('input[type=radio], [role=radio]')].filter(r => vis(r) || vis(r.parentElement));
const greyed = e => { try { const cs = getComputedStyle(e); return parseFloat(cs.opacity) < 0.6 || cs.pointerEvents === 'none'; } catch (x) { return false; } };
const off = e => !!(e.disabled || e.getAttribute('aria-disabled') === 'true' || e.closest('[aria-disabled=true], fieldset:disabled'));
// rows only (a native radio is often styled invisible on purpose): a faded / non-clickable COD row is never 'chosen'
const rowOff = e => off(e) || greyed(e);
const on = r => !off(r) && (r.matches('input') ? r.checked : r.getAttribute('aria-checked') === 'true');
const checked = radios.filter(on);
// a class token that SAYS chosen ('selected', 'is-active', 'option--checked'), never 'not-selected' / 'unselected' / 'inactive'
const stateClass = n => (typeof n.className === 'string' ? n.className : '').split(/\s+/).some(c =>
  /(^|[-_])(selected|active|checked)$/i.test(c) && !/(^|[-_])(not|un|non|in)[-_]?(selected|active|checked)$/i.test(c));
if (checked.some(r => pat.test(labelOf(r)))) return 'cod';
if (checked.length) return 'other';
// no radio: a COD row the store marks as chosen (aria-checked / aria-selected / a 'selected' / 'active' class)
const rows = [...document.querySelectorAll('div, li, label, span, button')].filter(e => vis(e)
  && pat.test((e.innerText || '').trim().slice(0, 40)) && (e.innerText || '').length < 160);
for (const row of rows) {
  let n = row;
  for (let i = 0; n && i < 4; i++, n = n.parentElement) {
    if (others.test(n.innerText || '')) break;   // climbed past the COD row (a whole 'active' panel is no proof)
    if (rowOff(n)) break;                         // a greyed (aria-disabled / faded) COD row is never 'chosen'
    if (n.getAttribute('aria-checked') === 'true' || n.getAttribute('aria-selected') === 'true'
        || stateClass(n)) return 'cod';
  }
}
return 'unknown';"""

    def _cod_selection(self, driver) -> str:
        """'cod' (Cash on Delivery is the chosen method), 'other' (another method is chosen) or 'unknown'."""
        try:
            driver.switch_to.default_content()
            return str(driver.execute_script(self._COD_SELECTED_JS) or "unknown")
        except Exception:  # noqa: BLE001
            return "unknown"

    def _pay_cod(self, driver, engine, product_name: str) -> bool:
        engine.log("Selecting Cash on Delivery on JioMart...", "ACTION")
        import store_says
        words = store_says.option_unavailable(driver, r"cash on delivery|pay on delivery")
        if words:
            raise RuntimeError(store_says.unavailable_message(engine, "JioMart", "Cash on Delivery", words,
                                                              store_says.page_total(driver)))
        if not self._click_label(driver, "cash on delivery"):
            raise RuntimeError("JioMart did not show a Cash on Delivery option. Nothing was ordered.")
        time.sleep(1.2)
        chosen = self._cod_selection(driver)
        for _ in range(4):   # release fix 27 Dec 2026: give the store's own script up to ~3 s to select it
            if chosen == "cod":
                break
            time.sleep(0.5)
            chosen = self._cod_selection(driver)
        if chosen != "cod":
            raise RuntimeError("JioMart did not select Cash on Delivery after it was clicked"
                               + (" (another payment method is still selected)" if chosen == "other" else "")
                               + ", so Place Order was not pressed. Nothing was ordered.")
        engine.log("Cash on Delivery selected on JioMart.", "SUCCESS")
        if not (
            self._click_label(driver, "place order")
            or self._click_label(driver, "confirm order")
            or self._click_label(driver, "make payment")
        ):
            raise RuntimeError("JioMart's COD Place Order button was not found. Nothing was ordered.")
        else:
            note_final_press(engine, "Place Order")
            engine.log("Clicked Place Order for JioMart Cash on Delivery.", "SUCCESS")
        confirmed, order_id = self.watch_order_confirmation(driver, timeout=12)
        engine.finish_flow(
            success=confirmed,
            status_title="Order Confirmed (Cash on Delivery)" if confirmed else "Place Order clicked - confirmation not seen",
            reason=(
                f"JioMart order confirmed! Order ID: {order_id}."
                if confirmed
                else "Cash on Delivery was selected on JioMart. Check the Chrome window if Place Order is still visible."
            ),
            card_last4="COD",
            product_name=product_name,
            status=None if confirmed else "awaiting_confirmation",
        )
        return True

    def generate_qr(self, driver, engine) -> bool:
        """JioOnePay (JioMart and Reliance): after 'Pay via QR Code' a 'Generate QR code' button shows the payable
        QR. It is the final step: review_guard pauses on this click until a person approves (with the amount read
        here), then the QR stays in the live view to be scanned. False when the button is not there."""
        import re as _re
        body = ""
        for _ in range(20):  # the button appears a moment after 'Pay via QR Code' is selected (missed at 1.5 s, 8 Dec)
            body = driver.execute_script("return document.body ? document.body.innerText : ''") or ""
            if "generate qr code" in body.lower():
                break
            time.sleep(0.5)
        else:
            return False
        amount = _re.search(r"₹\s*[\d,]+(?:\.\d+)?", body)
        if amount and isinstance(getattr(engine, "run_context", None), dict):
            engine.run_context["checkout_total_text"] = amount.group(0).replace(" ", "")
        engine.log(f"JioOnePay: 'Generate QR code' is the final step{' (' + amount.group(0) + ')' if amount else ''}; the QR goes to the dashboard.", "ACTION")
        if not self._click_label(driver, "generate qr code"):
            raise RuntimeError("JioOnePay's 'Generate QR code' button could not be clicked. Nothing was paid.")
        note_final_press(engine, "Generate QR code")
        for _ in range(20):
            time.sleep(1)
            shown = driver.execute_script(
                "return [...document.querySelectorAll('img,canvas,svg')].some(e => { const r = e.getBoundingClientRect();"
                " return r.width >= 120 && r.height >= 120 && Math.abs(r.width - r.height) < 30; })")
            if shown:
                engine.log("UPI QR is on screen: scan it in the live view and pay in a UPI app.", "HANDOFF")
                return True
        engine.log("Generate QR code was clicked; the QR did not show within 20 s. Check the live view.", "WARNING")
        return True

    def _pay_upi(self, driver, engine, product_name: str, upi_id: str) -> bool:
        engine.log("Handling JioMart UPI payment.", "ACTION")
        # JioOnePay (payments.jio.com, Dec 2026) lists UPI as "Pay via QR Code"; older pages say "UPI" / "Pay by any UPI app".
        # The gateway is sometimes slow or times out: wait for the options, refresh once, and say so if it never loads.
        labels = ("pay via qr code", "upi", "pay by any upi app", "pay via upi", "upi id")
        page = (driver.execute_script("return document.body ? document.body.innerText : ''") or "").lower()
        if "max limit reached" in page or ("your cart is empty" in page and "/cart" in (driver.current_url or "")):
            # Observed 8 Dec 2026: "Cart Updated. Max limit reached for 1 item" after 'Proceed to pay', and JioMart
            # removed the item: this account has used its purchase limit for this product.
            raise RuntimeError(f"JioMart: 'Max limit reached' for '{product_name}' on this account. JioMart removed it "
                               "from the cart (per-customer purchase limit). Nothing was ordered; use another account "
                               "or product.")
        refreshed = False
        for _ in range(25):
            if any(self._click_label(driver, label) for label in labels):
                break
            body = (driver.execute_script("return document.body ? document.body.innerText : ''") or "").lower()
            if ("can’t be reached" in body or "can't be reached" in body or "err_" in body) and not refreshed:
                engine.log("JioMart's payment page did not load; refreshing it once.", "WARNING")
                driver.refresh()
                refreshed = True
            time.sleep(1)
        else:
            body = (driver.execute_script("return document.body ? document.body.innerText : ''") or "").lower()
            if "can’t be reached" in body or "can't be reached" in body or "err_" in body:
                raise RuntimeError("JioMart's payment page (payments.jio.com) did not load. Nothing was ordered; try again.")
            raise RuntimeError("JioMart did not show a UPI option.")
        time.sleep(1.5)
        if self.generate_qr(driver, engine):
            engine.finish_flow(
                success=True,
                status_title="Awaiting UPI payment",
                reason="JioMart: UPI QR is on screen (live view). Scan and pay it in a UPI app.",
                card_last4="UPI",
                product_name=product_name,
                status="awaiting_upi_qr",
            )
            return True
        entered = False
        for field in driver.find_elements(By.XPATH, "//input[contains(@placeholder, 'UPI ID') or contains(@placeholder, 'VPA') or contains(@name, 'upi')]"):
            if field.is_displayed():
                field.clear()
                field.send_keys(upi_id)
                entered = True
                engine.log("Entered the configured JioMart UPI ID.", "SUCCESS")
                break
        if not entered:
            engine.log("JioMart UPI was selected. Enter the UPI ID in the browser if the field is not visible yet.", "ALERT")
        self._click_label(driver, "verify") or self._click_label(driver, "continue") or self._click_label(driver, "pay now")
        with engine.lock:
            engine.state["status"] = "awaiting_upi_qr"
            engine.state["upi_qr_active"] = True
        engine.finish_flow(
            success=True,
            status_title="UPI Gateway Active",
            reason="JioMart UPI payment request is active.",
            card_last4="UPI",
            product_name=product_name,
            status="awaiting_upi_qr",
        )
        return True

    # ---------------- JioOnePay (payments.jio.com; JioMart and Reliance Digital), observed 8 Dec 2026 ----------------
    # Cards: "Credit/Debit/ATM Card" section -> "Add new card" -> its "Proceed" -> form (cardNumber, cc-expiry MM/YY,
    # cvc, cc-name). Net banking: one row per bank (Axis, HDFC, ICICI, SBI, Kotak, PNB; "View all" for more), each
    # with its own "Pay ₹<total>" button. Every "Pay ₹…" click is a final step for review_guard.
    _NEW_CARD_JS = """const bs=[...document.querySelectorAll('button')].filter(b=>b.offsetParent);
      const i=bs.findIndex(b=>/^add new card/i.test((b.innerText||'').trim())); if(i<0) return 'none';
      bs[i].click(); return 'clicked';"""
    _PROCEED_JS = """const bs=[...document.querySelectorAll('button')].filter(b=>b.offsetParent);
      const i=bs.findIndex(b=>/^add new card/i.test((b.innerText||'').trim()));
      const p=i<0?null:bs.slice(i+1).find(b=>/^proceed$/i.test((b.innerText||'').trim()));
      if(!p) return false; p.scrollIntoView({block:'center'}); p.click(); return true;"""
    # 17 Dec 2026 15:53 live (JioMart): JioOnePay holds 7 'Pay ₹…' buttons, 6 of them DISABLED copies in hidden panes;
    # the first one after the card was a disabled copy, so both presses did nothing. Only an enabled one counts.
    _PAY_AFTER_JS = """const a=arguments[0];
      return [...document.querySelectorAll('button')].find(b => b.offsetParent && !b.disabled
        && b.getAttribute('aria-disabled') !== 'true' && /^pay\\s*(₹|rs)/i.test((b.innerText||'').trim())
        && (a.compareDocumentPosition(b) & Node.DOCUMENT_POSITION_FOLLOWING)) || null;"""

    def open_new_card_form(self, driver, engine) -> bool:
        for _ in range(15):
            if driver.execute_script(self._NEW_CARD_JS) == "clicked":
                time.sleep(1.2)
                if driver.execute_script(self._PROCEED_JS):
                    time.sleep(2)
                    return True
            time.sleep(1)
        return False

    def _click_pay_after(self, driver, anchor) -> bool:
        """The ENABLED 'Pay ₹…' button that belongs to `anchor` (the next one after it on the page); guarded final step.
        Waits up to 5 s for JioOnePay to enable it after its own check of the card fields."""
        button = None
        for _ in range(10):
            button = driver.execute_script(self._PAY_AFTER_JS, anchor)
            if button is not None:
                break
            time.sleep(0.5)
        if button is None:
            return False
        driver.execute_script("arguments[0].scrollIntoView({block: 'center'});", button)
        return bool(self.click_element_hard(driver, button))

    def _left_gateway(self, driver, seconds: int = 25) -> bool:
        for _ in range(seconds):
            if "payments.jio.com" not in (driver.current_url or "") or len(driver.window_handles) > 1:
                return True
            time.sleep(1)
        return False

    def pay_netbanking(self, driver, engine, product_name: str, store: str = "JioMart") -> bool:
        bank = str((getattr(engine, "run_context", None) or {}).get("bank_name") or "").strip()
        if not bank:
            raise RuntimeError("Choose the bank for Net Banking. Nothing was paid.")
        find = """const names=arguments[0].map(n=>n.toLowerCase());
          return [...document.querySelectorAll('button,li,[role=button],label')].find(b => b.offsetParent &&
            names.includes((b.innerText||'').trim().split('\\n')[0].toLowerCase())) || null;"""
        row = None
        for _ in range(20):
            row = driver.execute_script(find, bank_names(bank))
            if row is not None:
                break
            if not getattr(self, "_viewed_all", False) and self._click_label(driver, "view all"):
                self._viewed_all = True
                time.sleep(2)
                continue
            time.sleep(1)
        self._viewed_all = False
        if row is None:
            raise RuntimeError(f"{store}'s payment page (JioOnePay) lists no '{bank}' for Net Banking. Nothing was paid.")
        driver.execute_script("arguments[0].scrollIntoView({block: 'center'});", row)
        driver.execute_script("arguments[0].click();", row)  # choosing the bank row is not a payment
        time.sleep(1)
        engine.log(f"Net Banking: {bank} chosen on JioOnePay. Its 'Pay' button is the final step.", "ACTION")
        pay_text = driver.execute_script("const b = arguments[0]; return b ? b.innerText : '';",
                                         driver.execute_script(self._PAY_AFTER_JS, row)) or ""
        amount = re.search(r"₹\s*[\d,]+(?:\.\d+)?", pay_text)
        if amount and isinstance(getattr(engine, "run_context", None), dict):
            engine.run_context["checkout_total_text"] = amount.group(0).replace(" ", "")  # shown at the approval pause
        if not self._click_pay_after(driver, row):
            raise RuntimeError(f"JioOnePay showed no 'Pay' button for {bank}. Nothing was paid.")
        note_final_press(engine, f"Pay ({bank})")
        left = self._left_gateway(driver)
        if not left:
            # 17 Dec 2026 (whole-flow review): this only warned and then said 'log in on the bank's page' although the
            # window still showed JioOnePay. Say what is on screen; the bank watcher keeps looking.
            engine.log(f"The bank page did not open within 25 s; the window still shows {(driver.current_url or '')[:80]}.", "WARNING")
        engine.finish_flow(
            success=True, status_title="Awaiting your bank login" if left else "Waiting for the bank page",
            # 24 Dec 2026: net banking has no dashboard OTP box (cards only); the person logs in at the bank in the live view
            reason=(f"{store}: Net Banking with {bank} approved; log in at your bank in the live view on your dashboard and "
                    "confirm the payment there (the app never types bank details). The order is confirmed here once the "
                    "payment succeeds.") if left else
                   (f"{store}: Pay was pressed for Net Banking with {bank}, but the bank's page has not opened yet (the window "
                    "still shows JioOnePay). Nothing is paid until you log in at the bank; if no bank page appears, press Stop."),
            card_last4="NETBANKING", product_name=product_name, status="awaiting_bank")
        return True

    def _pay_card(self, driver, engine, product_name: str, card_index: int, custom_card, store: str = "JioMart") -> bool:
        card = get_configured_card(engine, card_index, custom_card)
        number = "".join(char for char in str(card.get("number", "")) if char.isdigit())
        last4 = card_last4(card)
        expiry = str(card.get("expiry", "")).strip()
        cvv = str(card.get("cvv", "")).strip()
        holder = str(card.get("name") or card.get("holder") or "").strip()
        check_mode = bool((getattr(engine, "run_context", None) or {}).get("card_form_check"))
        if len(last4) != 4:
            raise ValueError("The selected card has no last 4 digits.")

        engine.log(f"Opening {store} cards for the selected card ending in {last4}.", "ACTION")
        if not check_mode and select_saved_card_generic(driver, last4):
            engine.log(f"Chose the saved {store} card ending in {last4}.", "SUCCESS")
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
            opened = (
                self.open_new_card_form(driver, engine)
                or self._click_label(driver, "credit / debit card")
                or self._click_label(driver, "credit/debit card")
                or self._click_label(driver, "debit / credit card")
                or self._click_label(driver, "add a new card")
            )
            if not opened:
                engine.log("Card option label was not found. Looking for the card form directly.", "WARNING")
            time.sleep(1.0)
            stop_if_card_check(driver, engine, store)  # card check mode ends here: nothing typed
            if not self._fill_card(driver, number, holder, expiry, cvv, last4):
                raise RuntimeError(
                    f"Could not enter the selected card ending in {last4}. Payment was not submitted."
                )
            engine.log(f"Entered the selected card ending in {last4}.", "SUCCESS")

        # 17 Dec 2026: a 'save / secure your card (RBI guidelines)' prompt with a decline control is declined first
        # (nothing is saved); the pay button is then matched by any of the final wordings (base_payment).
        if decline_save_card_prompt(driver, clicker=self.click_element_hard):
            engine.log(f"Declined {store}'s save-card prompt (the card is not stored).", "INFO")
            time.sleep(0.8)
        # 27 Dec 2026 (owner rule): a pre-ticked 'save this card' box inside the form is unticked (read back) before Pay
        untick_save_card_boxes(driver, store, engine)
        if not self._press_card_pay(driver, last4):
            raise RuntimeError(f"{store} did not show a Pay button after the selected card was applied.")
        note_final_press(engine, "card Pay")
        # 17 Dec 2026 15:11 (Reliance) and 15:45 (JioMart) live: JioOnePay ignored the first Pay press and kept the
        # filled card form. Pay must get an answer (form gone, prompt, failure note); one more press, else stop honestly.
        # 27 Dec 2026: a card refusal under the form (expired / wrong CVV / card type) IS the answer: never press again.
        if not self._pay_answered(driver, 8.0):
            refusal = self._form_refusal(driver)
            if refusal:
                raise self._card_refused(store, last4, refusal)
            untick_save_card_boxes(driver, store, engine)
            if self._pay_untaken(driver) and self._press_card_pay(driver, last4):
                engine.log("JioOnePay still showed the card form after Pay; pressed its Pay once more.", "WARNING")
            if not self._pay_answered(driver, 15.0):
                refusal = self._form_refusal(driver)
                if refusal:
                    raise self._card_refused(store, last4, refusal)
                raise RuntimeError(f"{store}'s payment page (JioOnePay) did not take the Pay press for the card ending in "
                                   f"{last4}: its card form is still on screen. Nothing was paid. Start again, or pay by "
                                   "UPI / Net Banking.")
        refusal = self._form_refusal(driver)
        if refusal:
            raise self._card_refused(store, last4, refusal)
        engine.log(f"Submitted the card ending in {last4}; waiting for the bank's OTP page.", "SUCCESS")
        # 17 Dec 2026 (Flipkart / Amazon pattern): after Pay, decline a save-card prompt and press Pay again, press a
        # further gateway's own Pay (INR first), and tell the bank step from a bounce. JioOnePay (payments.jio.com) is
        # the store's own payment page, so the host is 'jio': its 'Pay ₹…' is never pressed a second time as if it
        # were a third-party gateway (with 'jiomart' it would be, and Reliance's card path uses this code too).
        where = settle_after_pay(driver, engine, "jio", seconds=35)
        if where == "bounced":
            said = self._bounce_words(driver)
            if CARD_REFUSAL_RE.search(said or ""):
                raise self._card_refused(store, last4, said)
            raise RuntimeError(
                f"{store}'s payment page (JioOnePay) came back{' with ' + repr(said) if said else ' with a failed / pending note'} "
                f"instead of opening the bank page for the card ending in {last4}; no OTP step was reached. Check the "
                "store's orders before trying again; try the card again later, or pay by UPI / Net Banking."
            )
        if where != "bank" and self._card_form_filled(driver):
            raise RuntimeError(f"{store}'s payment page (JioOnePay) came back to its card form for the card ending in "
                               f"{last4} and no bank page opened. Nothing was paid. Start again, or pay by UPI / Net Banking.")
        if where == "bank":
            confirmed, order_id = False, None  # the person's OTP step is on screen: nothing can be confirmed yet
        else:
            confirmed, order_id = self.watch_order_confirmation(driver, timeout=8)
        engine.finish_flow(
            success=True,
            status_title=f"{store} Order Confirmed" if confirmed else "Payment Gateway Awaiting Bank OTP",
            reason=(
                f"Order confirmation detected{f' ({order_id})' if order_id else ''}."
                if confirmed
                else f"Card ending in {last4} was submitted. Type the bank OTP in the dashboard's Bank OTP box; "
                     "the order is confirmed here once the payment succeeds."
            ),
            card_last4=last4,
            product_name=product_name,
            status=None if confirmed else "awaiting_bank",
        )
        return True

    # The element the card's own 'Pay ₹…' follows on JioOnePay: the new-card number field, else the CVV box of the
    # chosen saved card, else the saved card's row (masked number ending in last4). Net Banking rows below carry their
    # own 'Pay ₹…' buttons, so a pay button is never taken blindly from the whole page when there are several.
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

    def _press_card_pay(self, driver, last4: str) -> bool:
        """Press the card's own Pay: the 'Pay ₹…' that follows the card (anchor), else 'Pay now' / 'Place order' /
        'Make payment', else the generic final-pay matcher (base_payment.PAY_BUTTON_RE) - the last only when the page
        has a single pay button, so a Net Banking row's 'Pay ₹…' is never pressed for a card."""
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
        if anchor is not None and self._click_pay_after(driver, anchor):
            return True
        if self._click_label(driver, "pay now") or self._click_label(driver, "place order") or self._click_label(driver, "make payment"):
            return True
        try:
            many = int(driver.execute_script(self._PAY_COUNT_JS, PAY_BUTTON_RE.pattern, PAY_BUTTON_SKIP_RE.pattern) or 0)
        except Exception:  # noqa: BLE001
            many = 0
        if many > 1:
            logger.warning("JioOnePay shows %s pay buttons and none follows the card: not guessing.", many)
            return False
        return click_pay_button(driver, last4, clicker=self.click_element_hard)

    # only a card number the person can SEE counts (16:01 live: JioOnePay's OTP panel covered the filled form)
    _CARD_FILLED_JS = r"""return [...document.querySelectorAll('input')].some(i => { const r = i.getBoundingClientRect();
      if (!(r.width > 8 && r.height > 8 && /^\d{13,19}$/.test((i.value || '').replace(/[\s-]/g, '')))) return false;
      if (r.bottom < 0 || r.top > innerHeight) return true;
      const e = document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2); return !!e && (e === i || i.contains(e) || e.contains(i)); });"""

    def _card_form_filled(self, driver) -> bool:
        """JioOnePay's card form with our card number still typed in it is on screen."""
        try:
            driver.switch_to.default_content()
            return "payments.jio.com" in (driver.current_url or "") and bool(driver.execute_script(self._CARD_FILLED_JS))
        except Exception:  # noqa: BLE001
            return False

    def _pay_untaken(self, driver) -> bool:
        """The filled card form is still there with no answer to Pay (no save-card prompt, no failure note)."""
        if not self._card_form_filled(driver):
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
        return not (self._bounce_words(driver) or card_form_message(driver))

    def _form_refusal(self, driver) -> str:
        """The store's words refusing the card while its card form is still there ('The card you entered has expired'),
        else the error line under the filled form, else ''."""
        try:
            driver.switch_to.default_content()
        except Exception:  # noqa: BLE001
            pass
        said = page_card_refusal(driver)
        if said:
            return said
        return card_form_message(driver) if self._card_form_filled(driver) else ""

    @staticmethod
    def _card_refused(store: str, last4: str, said: str) -> RuntimeError:
        return RuntimeError(f"{store}'s payment page (JioOnePay) refused the card ending in {last4}: '{said}'. Pay was not "
                            "pressed again and no bank page opened. Nothing was paid. Use another card (check its expiry "
                            "and CVV in Account Setup -> Cards), or pay by UPI / Net Banking.")

    def _pay_answered(self, driver, seconds: float) -> bool:
        end = time.time() + seconds
        while time.time() < end:
            if not self._pay_untaken(driver):
                return True
            time.sleep(0.5)
        return not self._pay_untaken(driver)

    _BOUNCE_WORDS_JS = (r"""const t = (document.body ? document.body.innerText : '') || '';
      const m = t.match(/""" + CARD_REFUSAL_SENTENCE_JS + r"""|[^\n.]*(?:transaction is currently pending|payment (?:was )?(?:failed|declined|unsuccessful)|could not be processed|try another payment)[^\n.]*/i);
      return m ? m[0].trim().slice(0, 140) : '';""")

    def _bounce_words(self, driver) -> str:
        try:
            driver.switch_to.default_content()
            return str(driver.execute_script(self._BOUNCE_WORDS_JS) or "")
        except Exception:  # noqa: BLE001
            return ""

    def _fill_card(self, driver, number: str, holder: str, expiry: str, cvv: str, last4: str) -> bool:
        def first(xpaths):
            for xpath in xpaths:
                for element in driver.find_elements(By.XPATH, xpath):
                    try:
                        if element.is_displayed() and element.is_enabled():
                            return element
                    except Exception:
                        continue
            return None

        number_field = first([
            "//input[contains(@placeholder, 'Card Number') or contains(@placeholder, 'Card number') or contains(@name, 'cardNumber') or contains(@autocomplete, 'cc-number')]",
        ])
        if number_field is None:
            return False
        number_field.clear()
        number_field.send_keys(number)
        typed = "".join(char for char in (number_field.get_attribute("value") or "") if char.isdigit())
        if typed and not typed.endswith(last4):
            return False
        if holder:
            name_field = first([
                "//input[contains(@placeholder, 'Name on card') or contains(@name, 'cardName') or contains(@autocomplete, 'cc-name')]",
            ])
            if name_field is not None:
                name_field.clear()
                name_field.send_keys(holder)
        # 27 Dec 2026: parsed, not cut by position ('12/2030' was typed as '12/20')
        parts = split_expiry(expiry)
        expiry_field = first([
            "//input[contains(@placeholder, 'MM') or contains(@name, 'expiry') or contains(@autocomplete, 'cc-exp')]",
        ])
        if expiry_field is not None and parts:
            expiry_field.clear()
            expiry_field.send_keys(f"{parts[0]}/{parts[1]}")
        cvv_field = first([
            "//input[contains(@placeholder, 'CVV') or contains(@name, 'cvv') or contains(@autocomplete, 'cc-csc')]",
        ])
        if cvv_field is None:
            return False
        cvv_field.clear()
        cvv_field.send_keys(cvv)
        return True
