"""
Dedicated Flipkart Autonomous Payment System
Handles:
- Cash on Delivery (COD) auto-selection
- Hardware click 'Place Order' / 'Confirm Order' via CDP
- 3-character Captcha loop with real-time UI modal alert
- Real Order ID extraction (OD...) & orders.csv record
- UPI & Card injection
"""

import re
import time

import captcha_guard
import logging
from typing import Dict, Any, Optional
from selenium.webdriver.common.by import By
from selenium.webdriver.common.keys import Keys

from .base_payment import (cod_is_selected, note_final_press, card_form_visible, BasePaymentSystem, card_has_full_details, card_last4, card_not_saved_error,
                           cvv_length_anywhere, get_configured_card, stop_if_card_check, wait_for_person_cvv,
                           PAY_BUTTON_RE, PAY_BUTTON_SKIP_RE, decline_save_card_prompt, save_card_prompt_visible,
                           CARD_REFUSAL_PATTERN, CARD_REFUSAL_RE, CARD_REFUSAL_SENTENCE_JS, card_form_message,
                           select_all_key, split_expiry, untick_save_card_boxes, bank_names)

logger = logging.getLogger("FlipkartPaymentSystem")


class FlipkartPaymentSystem(BasePaymentSystem):
    def __init__(self):
        super().__init__("Flipkart")

    _SUMMARY_BLOCKER_JS = r"""const t = (document.body ? document.body.innerText : '') || '';
      // checkout page only (live 01:20: the step labels are not in innerText; the URL is /viewcheckout)
      if (!/viewcheckout|checkout/i.test(location.pathname) && !/order summary|price details/i.test(t)) return '';
      const m = t.match(/\b(out of stock|sold out|currently unavailable|not deliverable[^\n]{0,40}|cannot be delivered[^\n]{0,40})/i);
      return m ? m[1] : '';"""

    def _summary_blocker(self, driver) -> str:
        try:
            return str(driver.execute_script(self._SUMMARY_BLOCKER_JS) or "").strip()
        except Exception:  # noqa: BLE001
            return ""

    # 27 Dec 2026 (H4 replica proof): the sign-in wall on the way to the payment page. bulk_fill.SIGNED_OUT reads
    # 'not signed in' (the profile is skipped, not retried).
    SIGNED_OUT_MESSAGE = ("Flipkart is not signed in on this profile (its sign-in form is showing). Nothing was ordered; "
                          "sign in once and try again.")

    @staticmethod
    def _hidden_window(engine) -> bool:
        import os
        return (os.environ.get("AUTOMATION_BROWSER_MODE", "").lower() == "background"
                and not getattr(engine, "show_browser", False))

    def ensure_checkout_payment_page(self, driver, engine, timeout: int = 45) -> None:
        """Move from the post-Buy-Now checkout screens onto Flipkart payment options."""
        engine.log("Continuing Flipkart checkout to the payment page...", "ACTION")
        deadline = time.time() + timeout
        last_action = ""
        login_seen = False
        while time.time() < deadline:
            engine.raise_if_cancelled()
            try:
                driver.switch_to.default_content()
            except Exception:
                pass
            if self._payment_page_ready(driver):
                engine.log("Flipkart payment options are on screen.", "SUCCESS")
                return
            if self._login_is_blocking(driver):
                # a hidden window: nobody can sign in, so waiting 45 s helped no one; a visible one: the person may
                # sign in now, and the timeout below then says why it stopped
                if self._hidden_window(engine):
                    raise RuntimeError(self.SIGNED_OUT_MESSAGE)
                login_seen = True
                time.sleep(1.2)
                continue
            # 17 Dec 2026 01:13 (bug #39, profile 3, Vivo T4 Lite): the order summary marked the item 'Out Of Stock' for
            # this delivery address (total ₹0, Continue greyed) and the run waited 45 s, then said 'did not reach the
            # payment page'. Say what the store says, at once (other profiles/addresses may still have it).
            blocked = self._summary_blocker(driver)
            if blocked:
                raise RuntimeError(f"Flipkart order summary: this item is {blocked} for this profile's delivery address. "
                                   "Nothing was ordered.")
            action = self._click_exact(driver, ["deliver here", "deliver to this address"])
            if not action:
                action = self._click_exact(driver, ["accept & continue"])
            if not action and self._ready_for_order_continue(driver):
                action = self._click_exact(driver, ["continue"])
            if action and action != last_action:
                engine.log(f"Advanced Flipkart checkout with '{action}'.", "ACTION")
                last_action = action
            time.sleep(1.2)
        if login_seen and self._login_is_blocking(driver):
            raise RuntimeError(self.SIGNED_OUT_MESSAGE)
        raise RuntimeError("Flipkart did not reach the payment page after Buy Now.")

    def process_payment(
        self,
        driver,
        engine,
        product_name: str,
        payment_method: str = "cod",
        upi_id: str = "",
        card_index: int = 0,
        custom_card: Optional[Dict[str, Any]] = None,
        quantity: int = 1,
        customer_info: Optional[Dict[str, Any]] = None
    ) -> bool:
        """Executes Flipkart final payment step according to selected payment method."""
        p_meth = (payment_method or "cod").lower()
        captcha_guard.wait_for_person(driver, engine, "the payment page")
        engine.log(f"Arrived on Flipkart Payment Stage. Selected Option: {p_meth.upper()}", "ACTION")
        from order_log import note_store_address
        note_store_address(engine, driver)  # 17 Dec 2026: blank 'Delivery address' rows

        with engine.lock:
            engine.state["current_step"] = 5
            engine.state["progress"] = 90

        self.ensure_checkout_payment_page(driver, engine)

        # ---------------- 1. CASH ON DELIVERY (COD) ----------------
        if "cod" in p_meth:
            engine.log("Selecting Cash on Delivery on Flipkart...", "ACTION")
            # Flipkart greys COD out per order and explains why in its (?) bubble (11 Dec 2026: "Cash on Delivery(CoD) is
            # not available for this order. It may not be supported for the product or selected area, or because of
            # recent account activity."). Show those words; stop instead of pretending.
            import store_says
            words = store_says.option_unavailable(driver, r"cash on delivery")
            if words:
                raise RuntimeError(store_says.unavailable_message(engine, "Flipkart", "Cash on Delivery", words,
                                                                  store_says.page_total(driver)))
            if not self._select_cash_on_delivery(driver):
                # 11 Dec 2026, profile 1: Flipkart offers COD only with an online advance ("Pay ₹250 advance").
                # Paying it is a real online payment: never done automatically; say what Flipkart asks for.
                advance = store_says.advance_words(driver)
                if advance:
                    raise RuntimeError(store_says.unavailable_message(
                        engine, "Flipkart", "Cash on Delivery", advance, store_says.page_total(driver),
                        headline="Cash on Delivery needs an online advance on this profile"))
                raise RuntimeError("Flipkart did not show a usable Cash on Delivery option (no Place Order button "
                                   "after selecting it). Nothing was ordered.")
            # 27 Dec 2026 (edge-case review R1-5 / B13, P0): 'Place Order' on screen proved nothing by itself: a gift card
            # / SuperCoins covering the total also shows 'Place Order', and a COD click that missed then submitted that
            # other method. COD must read back as the chosen option (a checked COD radio, or the Place Order button
            # inside the Cash on Delivery row itself) before Place Order is pressed.
            if not self._cod_chosen(driver):
                raise RuntimeError("Flipkart did not select Cash on Delivery after it was clicked (the Place Order button "
                                   "on screen is not in the Cash on Delivery row), so Place Order was not pressed. Cash "
                                   "on Delivery was not selected. Nothing was ordered.")
            engine.log("Cash on Delivery selected. Waiting for the COD payment action...", "SUCCESS")
            time.sleep(1.5)

            # 27 Dec 2026 (coordinator decision on review R1-B7): Place Order is pressed again ONLY when the first press
            # provably changed nothing (same address, same button, the same page text, no confirm dialog / captcha /
            # thanks / prompt / OTP); a press that led anywhere is never repeated. At most 2 presses in all.
            place_order_clicked = False
            place_clicks = 0
            last_click = 0.0
            last_press = None  # (page state before the press, the button pressed)
            for _attempt in range(10):
                engine.raise_if_cancelled()
                if place_clicks >= 2:
                    break
                if place_clicks == 1 and not self._did_not_move(driver, *last_press):
                    break
                before = (self._page_state(driver), self._top_place_order(driver))
                if self._click_cod_confirm(driver):
                    note_final_press(engine, "Place Order")
                    place_clicks += 1
                    last_click = time.time()
                    last_press = before
                    engine.log(f"Clicked the yellow Place Order button (click {place_clicks} of max 2).", "SUCCESS")
                    place_order_clicked = True
                    # Give Flipkart time to react (COD confirm dialog, captcha or success page) before any retry.
                    for _ in range(10):
                        time.sleep(0.5)
                        if (not self._place_order_visible(driver) or self._cod_confirm_dialog_visible(driver)
                                or "thanks for shopping with us" in driver.page_source.lower()):
                            break
                    if not self._place_order_visible(driver) or self._cod_confirm_dialog_visible(driver):
                        break
                    if not self._did_not_move(driver, *last_press):
                        engine.log("Place Order is still on screen, but the page changed after the press: it is not "
                                   "pressed again.", "INFO")
                        break
                    engine.log("Place Order is still on screen and nothing on the page changed after 5 s: pressing it "
                               "once more.", "ACTION")
                time.sleep(0.8)
            if not place_order_clicked:
                raise RuntimeError("Cash on Delivery is open, but the Place Order button was not clicked.")

            engine.log("Monitoring order confirmation and captcha verification...", "ACTION")
            order_confirmed = False
            confirmed_id = None
            deadline = time.time() + 45
            dialog_clicks, last_dialog, captcha_confirms = 0, None, 0
            while time.time() < deadline:
                engine.raise_if_cancelled()
                time.sleep(1.0)
                if self._cod_confirm_dialog_visible(driver):
                    # the dialog's 'Confirm order' places the order: once, again only if that press changed nothing
                    if dialog_clicks == 0 or (dialog_clicks == 1 and self._did_not_move(driver, *last_dialog)):
                        before = (self._page_state(driver), self._labeled_button(driver, "confirm order"))
                        if self._click_visible_label(driver, "confirm order"):
                            note_final_press(engine, "Confirm order")
                            dialog_clicks += 1
                            last_dialog = before
                            engine.log("Clicked Confirm order on the Cash on Delivery dialog.", "SUCCESS")
                    continue
                if (self._place_order_visible(driver) and place_clicks == 1 and time.time() - last_click > 6
                        and last_press and self._did_not_move(driver, *last_press)):
                    if self._click_cod_confirm(driver):
                        place_clicks += 1
                        last_click = time.time()
                        engine.log(f"Clicked the yellow Place Order button again (click {place_clicks} of max 2): "
                                   "nothing had changed after the first press.", "SUCCESS")
                    continue
                # Check if Flipkart requires 3-digit Captcha
                captcha_inputs = driver.find_elements(By.XPATH, "//input[@id='captcha' or contains(@placeholder, 'characters') or contains(@class, '_16q7du') or contains(@class, 'captcha')]")
                if any(ci.is_displayed() for ci in captcha_inputs):
                    engine.log("[ACTION REQUIRED] Flipkart displayed a 3-character Captcha. Please enter it in Chrome to confirm your order!", "ALERT")
                    with engine.lock:
                        engine.state["status"] = "awaiting_otp"
                        engine.state["otp_required"] = True
                        engine.state["otp_target"] = "3-Digit Captcha"
                    while any(ci.is_displayed() for ci in driver.find_elements(By.XPATH, "//input[@id='captcha' or contains(@placeholder, 'characters') or contains(@class, '_16q7du') or contains(@class, 'captcha')]")) and time.time() < deadline:
                        time.sleep(1.0)
                    # Click Confirm Order after captcha
                    # (once per run: a second captcha means the first press was answered; the person confirms that one)
                    for cb in driver.find_elements(By.XPATH, "//button[contains(., 'CONFIRM ORDER') or contains(., 'Confirm Order') or contains(., 'SUBMIT')]"):
                        if cb.is_displayed() and captcha_confirms == 0:
                            self.click_element_hard(driver, cb)
                            note_final_press(engine, "Confirm order (captcha)")
                            captcha_confirms += 1
                            time.sleep(2)
                            break

                cur_body = driver.page_source
                cur_url = driver.current_url.lower()
                matches = self.watch_order_confirmation(driver, ["thanks for shopping with us"], timeout=1)
                if matches[0]:
                    confirmed_id = matches[1]
                    order_confirmed = True
                    break

            if order_confirmed and not confirmed_id:
                confirmed_id = self._latest_order_id(driver, product_name)
            if order_confirmed:
                engine.log(
                    f"FLIPKART ORDER CONFIRMED!{f' Order ID: {confirmed_id}' if confirmed_id else ''}",
                    "SUCCESS",
                )
                # (The order is recorded by finish_flow -> order_log, the single order store. A second legacy CSV
                #  in a home-folder orders.csv was written here until 6 Dec 2026; removed: duplicate data outside the project.)

                engine.finish_flow(
                    success=True,
                    status_title="Order Confirmed (Cash on Delivery)",
                    reason=(
                        f"Order successfully placed on Flipkart! Order ID: {confirmed_id}."
                        if confirmed_id
                        else "Flipkart order confirmation detected. Verify the order details in the browser."
                    ),
                    card_last4="COD",
                    product_name=product_name
                )
                return True
            else:
                engine.log("Notice: Order pending final confirmation or captcha in Chrome.", "ALERT")
                engine.finish_flow(
                    success=True,
                    status_title="Order Pending Final Confirmation",
                    reason=f"Checkout reached payment step. Please verify and confirm it in the live view.",
                    card_last4="COD",
                    product_name=product_name,
                    status="awaiting_confirmation",
                )
                return True

        # ---------------- 2. UPI / NET BANKING (stop at the payment boundary) ----------------
        # The bot selects the method (+ UPI ID / bank), then clicks "Pay ₹X". That click is held by review_guard
        # until a person approves this exact pause (approval_id). After it, the UPI PIN or the bank login is
        # done by the person in their UPI app / bank page; the bot never handles either.
        elif "upi" in p_meth or "netbank" in p_meth:
            is_upi = "upi" in p_meth
            label = "UPI" if is_upi else "Net Banking"
            engine.log(f"Selecting {label} on Flipkart...", "ACTION")
            # Flipkart greys out methods it does not allow for an order ("UPI  Unavailable" on a ₹5.98 lakh order,
            # 8 Dec 2026). Clicking it changed nothing and the card form's Pay button was taken instead: stop here.
            import store_says
            words = store_says.option_unavailable(driver, "UPI" if is_upi else "Net ?Banking")
            if words:  # 11 Dec 2026, ₹1,06,280 order: "UPI cannot be used for payments over ₹1,00,000."
                raise RuntimeError(store_says.unavailable_message(engine, "Flipkart", label, words,
                                                                  store_says.page_total(driver)))
            option = self._click_contains(driver, ["upi"] if is_upi else ["net banking", "netbanking"])
            if not option:
                raise RuntimeError(f"Flipkart offers no {label} for this order (it lists payment methods per order; "
                                   f"9 Dec 2026 a ₹159 cable had none). Nothing was paid; choose another method.")
            time.sleep(1.5)
            opened = lambda: bool(driver.execute_script("""return [...document.querySelectorAll('button,[role=button],input')]
                .some(e => e.offsetParent && (/^(show qr code|pay\\b)/i.test((e.innerText || '').trim()) || /upi id|vpa/i.test(e.placeholder || '')));"""))
            if not opened():
                # 8 Dec 2026: the click hit the label, which does not react; the whole tile opens the panel ("Show QR code")
                tile = driver.execute_script("""const want = arguments[0];
                  const leaf = [...document.querySelectorAll('*')].find(e => e.offsetParent && e.childElementCount === 0 &&
                    new RegExp('^' + want + '$', 'i').test((e.innerText || '').trim()));
                  let n = leaf; for (let i = 0; i < 6 && n; i++) { const r = n.getBoundingClientRect();
                    if (r.width > 400 && r.height > 40) return n; n = n.parentElement; }
                  return leaf || null;""", "UPI" if is_upi else "Net Banking")
                if tile is not None:
                    from selenium.webdriver.common.action_chains import ActionChains
                    ActionChains(driver).move_to_element(tile).click().perform()
                    time.sleep(2)
            if is_upi and upi_id:
                for u_inp in driver.find_elements(By.XPATH, "//input[contains(@placeholder, 'UPI ID') or contains(@placeholder, 'VPA') or contains(@name, 'upi')]"):
                    if u_inp.is_displayed():
                        u_inp.clear()
                        u_inp.send_keys(upi_id)
                        driver.execute_script("arguments[0].dispatchEvent(new Event('input', {bubbles: true}));", u_inp)
                        engine.log("Entered the UPI ID chosen for this order.", "SUCCESS")
                        for v_btn in driver.find_elements(By.XPATH, "//button[normalize-space()='Verify' or normalize-space()='VERIFY']"):
                            if v_btn.is_displayed():
                                self.click_element_hard(driver, v_btn)
                                time.sleep(2)
                                break
                        break
            if not is_upi:
                bank = str((getattr(engine, "run_context", None) or {}).get("bank_name") or "").strip()
                if not bank:
                    raise RuntimeError("Choose the bank for Net Banking. Nothing was paid.")
                self._choose_net_banking_bank(driver, engine, bank)
                engine.log(f"Selected {bank} for Net Banking.", "SUCCESS")
                time.sleep(1)
            if is_upi and [f for f in driver.find_elements(By.XPATH, "//input[contains(@placeholder, 'XXXX XXXX')]") if f.is_displayed()]:
                raise RuntimeError("Flipkart is still showing the card form, not UPI. Nothing was paid.")
            pay = [b for b in driver.find_elements(By.XPATH, "//button[starts-with(normalize-space(.), 'Pay') or starts-with(normalize-space(.), 'PAY')]") if b.is_displayed()]
            if not pay and is_upi:  # desktop UPI = "Scan QR and Pay": the QR is revealed only after approval
                pay = [b for b in driver.find_elements(By.XPATH, "//*[normalize-space()='Show QR code']") if b.is_displayed()]
            if not pay:
                raise RuntimeError(f"Flipkart showed no 'Pay' button for {label}. Nothing was paid.")
            self.click_element_hard(driver, pay[0])  # held by the approval pause; continues only after approval
            note_final_press(engine, f"Pay ({label})")
            time.sleep(4)
            with engine.lock:
                engine.state["status"] = "awaiting_upi_qr" if is_upi else "awaiting_bank"
                engine.state["upi_qr_active"] = is_upi
            engine.finish_flow(
                success=True,
                status_title="Awaiting UPI approval in your UPI app" if is_upi else "Awaiting your bank login",
                reason=((f"Flipkart's UPI QR is on screen. Scan it and pay in your UPI app; " if is_upi else
                        f"Pay was pressed on Flipkart. Complete the payment on your bank page; ") +  # 17 Dec 2026: no 'approved and clicked' for a QR
                        
                        "the order is confirmed only after the payment succeeds (check My Orders / tracking)."),
                card_last4="UPI" if is_upi else "NETBANKING",
                product_name=product_name,
                status="awaiting_upi_qr" if is_upi else "awaiting_bank",
            )
            return True

        # ---------------- 3. CREDIT / DEBIT CARDS ----------------
        else:
            return self._pay_with_selected_card(
                driver,
                engine,
                product_name,
                card_index,
                custom_card,
            )

    @staticmethod
    def _card_panel_open(driver) -> bool:
        try:
            return bool(driver.execute_script("""const vis = e => { const r = e.getBoundingClientRect(); return r.width > 0 && r.height > 0; };
              return [...document.querySelectorAll('input')].some(i => vis(i) && /card number|cardnumber|cc-number/i.test(
                       (i.placeholder || '') + ' ' + (i.name || '') + ' ' + (i.autocomplete || '') + ' ' + (i.getAttribute('aria-label') || '')))
                || [...document.querySelectorAll('div,span,button')].some(e => vis(e) && e.childElementCount === 0
                       && /^(add new card|add a new card|saved cards)$/i.test((e.innerText || '').trim()));"""))
        except Exception:
            return False

    def _pay_with_selected_card(self, driver, engine, product_name, card_index, custom_card) -> bool:
        """Use only the card chosen in the local checkout, then click Pay."""
        card = get_configured_card(engine, card_index, custom_card)
        number = re.sub(r"\D", "", str(card.get("number", "")))
        expiry = str(card.get("expiry", "")).strip()
        cvv = str(card.get("cvv", "")).strip()
        holder = str(card.get("name") or card.get("holder") or "").strip()
        last4 = card_last4(card)
        if len(last4) != 4:
            raise ValueError("The selected card has no last 4 digits.")
        brand = card.get("brand") or "card"

        engine.log(
            f"Opening Flipkart cards for the selected {brand} ending in {last4}.",
            "ACTION",
        )
        driver.switch_to.default_content()
        card_labels = ["credit / debit / atm card", "credit / debit card", "debit / credit card"]
        opened = self._click_contains(driver, card_labels)
        if not opened:
            opened = self._attempt_in_frames(
                driver, lambda current: bool(self._click_contains(current, card_labels))
            )
        if not opened:
            fallback_labels = ["credit card", "debit card", "atm card"]
            driver.switch_to.default_content()
            opened = self._click_contains(driver, fallback_labels) or self._attempt_in_frames(
                driver, lambda current: bool(self._click_contains(current, fallback_labels))
            )
        if not opened:
            try:
                seen = [" ".join((e.text or "").split())[:60] for e in driver.find_elements(By.XPATH, "//*[contains(translate(., 'CARD', 'card'), 'card')][not(*)]") if e.is_displayed()][:12]
                engine.log(f"Card option not matched; visible card texts: {seen}", "INFO")
            except Exception:
                pass
            raise RuntimeError("Flipkart did not show a credit or debit card payment option.")
        time.sleep(1.2)
        # 11 Dec 2026 (10 units, UPI/COD unavailable): the card row is the first, pre-selected row and one click
        # toggled it CLOSED (no card panel). If no card panel shows, open the row again with a real click.
        for _ in range(8):
            if card_form_visible(driver) or self._card_panel_open(driver):
                break
            time.sleep(0.5)
        else:
            rows = [e for e in driver.find_elements(By.XPATH, "//*[normalize-space()='Credit / Debit / ATM Card']") if e.is_displayed()]
            if rows:
                engine.log("Flipkart's card row did not open; opening it again.", "INFO")
                try:
                    rows[-1].click()
                except Exception:
                    self.click_element_hard(driver, rows[-1])
                time.sleep(1.5)
        if (getattr(engine, "run_context", None) or {}).get("card_form_check"):
            new_card_labels = ["add a new card", "add new card", "enter card details", "new card"]
            self._click_contains(driver, new_card_labels)
            stop_if_card_check(driver, engine, "Flipkart")

        used_saved_card = False
        if self._select_saved_card(driver, last4):
            used_saved_card = True
            engine.log(f"Chose the saved Flipkart card ending in {last4}.", "SUCCESS")
            if cvv:
                cvv_entered = False
                for _ in range(6):
                    if self._fill_cvv(driver, cvv, required=False):
                        cvv_entered = True
                        break
                    time.sleep(0.4)
                if not cvv_entered:
                    engine.log("Flipkart did not ask for a CVV after the saved card was selected.", "INFO")
            else:  # no CVV on the laptop: the person types it when Flipkart asks for one
                asks = False
                for _ in range(3):  # give Flipkart a moment to show the CVV box
                    time.sleep(0.8)
                    if cvv_length_anywhere(driver) >= 0:
                        asks = True
                        break
                if asks:
                    wait_for_person_cvv(driver, engine, last4, "Flipkart")
                else:
                    engine.log("Flipkart did not ask for a CVV after the saved card was selected.", "INFO")
        elif not card_has_full_details(card):
            account = (getattr(engine, "run_context", None) or {}).get("account", "?")
            raise card_not_saved_error("Flipkart", last4, account)
        else:
            engine.log(
                f"No saved Flipkart card ends in {last4}. Entering that card.",
                "ACTION",
            )
            new_card_labels = ["add a new card", "add new card", "enter card details", "new card"]
            driver.switch_to.default_content()
            self._click_contains(driver, new_card_labels)
            self._attempt_in_frames(
                driver, lambda current: bool(self._click_contains(current, new_card_labels))
            )
            entered = False
            for _ in range(6):
                if self._fill_new_card(driver, number, holder, expiry, cvv, last4):
                    entered = True
                    break
                time.sleep(0.5)
            if not entered:
                raise RuntimeError(
                    f"Could not apply the selected card ending in {last4}. "
                    "Payment was not submitted."
                )
            engine.log(f"Entered the selected card ending in {last4}.", "SUCCESS")

        self._fill_card_pin_if_present(driver, card)
        driver.switch_to.default_content()
        self._require_selected_card(driver, last4, used_saved_card)
        if not self._dismiss_card_security_popup(driver, engine):
            raise RuntimeError(
                "Flipkart is still showing 'Secure your card'. Maybe later was not clicked, so Pay was not submitted."
            )
        # 27 Dec 2026 (owner rule): a pre-ticked 'save this card' box inside the form is unticked (read back) before Pay
        untick_save_card_boxes(driver, "Flipkart", engine)
        first_pay = self._click_pay(driver)
        if first_pay:
            note_final_press(engine, "Pay")
            if self._card_security_popup_visible(driver):
                # 27 Dec 2026 (coordinator decision on review R1): 'Secure your card' after our Pay IS Flipkart's answer
                # to it (17 Dec live: 'Maybe later' itself went on to the bank). It is declined, and Pay is never pressed
                # a second time: the page did move on, so a second press could submit the payment twice.
                self._dismiss_card_security_popup(driver, engine)
        if not first_pay:
            # nothing was pressed yet (no Pay button found): this is the first press, not a repeat
            self._dismiss_card_security_popup(driver, engine)
            untick_save_card_boxes(driver, "Flipkart", engine)
            again = (not self._card_security_popup_visible(driver)) and (
                self._click_pay(driver) or self._click_add_address_and_pay(driver, engine))
            if again:
                note_final_press(engine, "Pay")
            if not again:
                # 17 Dec 2026 10:26 (live client order, real card): 'Maybe later' on Flipkart's 'Secure your card'
                # prompt itself went on to the bank (IndusInd 'ID Check' OTP page), so there was no Pay button left
                # to click and this said 'did not accept Pay' while the bank was already asking for the OTP.
                # The bank page being open IS the Pay going through.
                if self._bank_or_bounce(driver, seconds=8) == "bank":
                    engine.log("Pay went through: the bank's page is open.", "SUCCESS")
                else:
                    raise RuntimeError(
                        f"The selected card ending in {last4} was applied, but Flipkart did not accept Pay."
                    )
        engine.log(
            f"Submitted the selected card ending in {last4}. Complete any bank verification in the browser.",
            "SUCCESS",
        )
        # 17 Dec 2026 04:40 (by eye): the dashboard said 'Awaiting Bank OTP' while Flipkart had bounced the card back
        # to its payment options ('The transaction is currently pending', UPI tab). Say what the store shows.
        from payment_systems.base_payment import settle_after_pay
        where = settle_after_pay(driver, engine, "flipkart", seconds=35, repress_on_store=False)
        if where == "unknown":
            where = self._bank_or_bounce(driver, seconds=4)
        if where == "bounced":
            refusal = getattr(engine, "_store_refusal", "") or ""
            try:
                engine._store_refusal = ""
            except Exception:  # noqa: BLE001
                pass
            if refusal:  # 18 Dec 2026: Flipkart refused the items at Pay (stock / delivery / too many units)
                raise RuntimeError(
                    f"Flipkart refused the order at payment: '{refusal}'. Nothing was paid. The item may be out of stock "
                    "or limited per order: try fewer units, another profile or another address."
                )
            # 27 Dec 2026: quote what the page says (it was always 'The transaction is currently pending')
            said = self._bounce_words(driver)
            if CARD_REFUSAL_RE.search(said):
                raise RuntimeError(
                    f"Flipkart refused the card ending in {last4}: '{said}'. Pay was not pressed again and no bank page "
                    "opened. Nothing was paid. Use another card (check its expiry and CVV in Account Setup -> Cards), "
                    "or pay by UPI / Net Banking."
                )
            raise RuntimeError(
                f"Flipkart did not open the bank page for the card ending in {last4}: its payment page came back "
                + (f"with '{said}'. " if said else "with a failed / pending note. ")
                + "Nothing was paid (the order stays unpaid and lapses). Check the card, or pay by UPI / Net Banking."
            )
        if where == "unknown" and card_form_visible(driver):
            # still the card form after 39 s, with the store's error line under it: say it instead of 'awaiting bank'
            said = card_form_message(driver)
            if said:
                raise RuntimeError(
                    f"Flipkart kept its card form for the card ending in {last4} and says '{said}'. No bank page opened. "
                    "Nothing was paid. Check the card, or pay by UPI / Net Banking."
                )

        confirmed, order_id = self.watch_order_confirmation(driver, timeout=8)
        engine.finish_flow(
            success=True,
            status_title="Flipkart Order Confirmed" if confirmed else "Payment Gateway Awaiting Bank OTP",
            reason=(
                f"Order confirmation detected{f' ({order_id})' if order_id else ''}."
                if confirmed
                else f"Card ending in {last4} submitted. Type the bank OTP in the dashboard's Bank OTP box; the "
                     "order is confirmed here once the payment succeeds."
            ),
            card_last4=last4,
            product_name=product_name,
            status=None if confirmed else "awaiting_bank",
        )
        return True

    @staticmethod
    def bank_step_bounced(url: str, text: str) -> str:
        """For the bank watcher (upi_watch), only AFTER the bank step began (18 Dec 2026 12:27 live, client, 2 x iPhone
        17): after the OTP Flipkart went back to 'Complete Payment' with 'The transaction is currently pending' and an
        empty card form, while the dashboard kept saying 'awaiting bank' and a second OTP went nowhere. Returns the
        honest reason ('' = not that page)."""
        from urllib.parse import urlparse
        parsed = urlparse(url or "")
        host = (parsed.hostname or "").lower()
        if not host.endswith("flipkart.com") or "/payments" not in (parsed.path or "").lower():
            return ""
        flat = " ".join(str(text or "").split())
        # 12:33 live: 'You have insufficient balance to complete this payment. Please try a different payment method.'
        said = re.search(r"you have insufficient balance[^.]*|insufficient (?:balance|funds)[^.]*|transaction is currently "
                         r"pending|payment (?:was )?(?:failed|declined|unsuccessful)|could not be processed|"
                         r"try (?:another|a different) payment", flat, re.I)
        if not said:
            return ""
        return (f"the bank did not approve it; Flipkart's payment page is back saying '{said.group(0).strip()[:140]}'. "
                "Start the order again (a fresh OTP) or use another card")

    _BOUNCE_JS = r"""const t = (document.body ? document.body.innerText : '') || '';
      const card = /__CARD_REFUSAL__/i.test(t);   // 27 Dec 2026: the card itself refused (expired / CVV / card type)
      const bounced = card || /transaction is currently pending|payment (was )?(failed|declined|unsuccessful)|could not be processed|try another payment/i.test(t);
      const options = /cash on delivery|net banking/i.test(t) && /upi/i.test(t);
      const otp = [...document.querySelectorAll('input')].some(i => i.offsetParent && /otp|one.?time|password/i.test((i.placeholder||'') + ' ' + (i.name||'') + ' ' + (i.id||'') + ' ' + (i.getAttribute('aria-label')||'')));
      return {bounced: bounced && (options || card), otp, host: location.hostname};""".replace("__CARD_REFUSAL__", CARD_REFUSAL_PATTERN)
    # the store's own words for a bounce: its card refusal sentence first, else its failed / pending sentence
    _BOUNCE_WORDS_JS = (r"""const t = (document.body ? document.body.innerText : '') || '';
      const m = t.match(/""" + CARD_REFUSAL_SENTENCE_JS + r"""|[^\n.]*(?:transaction is currently pending|insufficient (?:balance|funds)|payment (?:was )?(?:failed|declined|unsuccessful)|could not be processed|try (?:another|a different) payment)[^\n.]*/i);
      return m ? m[0].replace(/\s+/g, ' ').trim().slice(0, 160) : '';""")

    def _bounce_words(self, driver) -> str:
        try:
            driver.switch_to.default_content()
            return str(driver.execute_script(self._BOUNCE_WORDS_JS) or "").strip()
        except Exception:  # noqa: BLE001
            return ""

    def _bank_or_bounce(self, driver, seconds: float = 12) -> str:
        """After Pay: 'bank' when the bank/3-D Secure step is on screen (other host, or an OTP box), 'bounced' when
        Flipkart's own payment options are back with a pending/failed note, else 'unknown'."""
        end = time.time() + seconds
        while time.time() < end:
            try:
                driver.switch_to.default_content()
                info = driver.execute_script(self._BOUNCE_JS) or {}
            except Exception:  # noqa: BLE001
                info = {}
            host = str(info.get("host") or "")
            if info.get("otp") or (host and "flipkart" not in host):
                return "bank"
            if info.get("bounced"):
                return "bounced"
            try:  # a bank page inside an iframe (ACS) counts as the bank step
                # 17 Dec 12:26: 'secure'/'bank' matched Flipkart's own card iframe -> false 'bank page open'
                if driver.execute_script("return [...document.querySelectorAll('iframe')].some(f => f.offsetParent && /acs|3ds|threeds|authenticat|otp/i.test(f.src || ''))"):
                    return "bank"
            except Exception:  # noqa: BLE001
                pass
            time.sleep(1)
        return "unknown"

    def _payment_page_ready(self, driver) -> bool:
        # Visible text only: page_source always mentions "upi"/"cash on delivery" in scripts, and the order
        # summary URL (/viewcheckout) contains "checkout" - both gave a false "payment options on screen".
        try:
            url = driver.current_url.lower()
            body = (driver.execute_script("return document.body.innerText") or "").lower()
        except Exception:
            return False
        on_checkout = "/payments" in url or "payment" in url.split("?")[0]
        heading = "payment option" in body or "select payment" in body or "complete payment" in body
        method_hits = sum(
            1 for token in ("credit / debit", "cash on delivery", "net banking", "upi")
            if token in body
        )
        return method_hits >= 2 and (on_checkout or heading)

    def _login_is_blocking(self, driver) -> bool:
        try:
            # visible text only (27 Dec 2026): page_source also holds scripts and comments, where 'payment option'
            # made a sign-in wall look like the checkout and the run waited 45 s
            body = (driver.execute_script("return document.body ? document.body.innerText : ''") or "").lower()
            if "deliver here" in body or "order summary" in body or "payment option" in body:
                return False
            inputs = driver.find_elements(
                By.XPATH,
                "//input[contains(translate(@placeholder, 'ABCDEFGHIJKLMNOPQRSTUVWXYZ', 'abcdefghijklmnopqrstuvwxyz'), 'email') "
                "or contains(translate(@placeholder, 'ABCDEFGHIJKLMNOPQRSTUVWXYZ', 'abcdefghijklmnopqrstuvwxyz'), 'phone') "
                "or contains(translate(@placeholder, 'ABCDEFGHIJKLMNOPQRSTUVWXYZ', 'abcdefghijklmnopqrstuvwxyz'), 'mobile') "
                "or contains(translate(@placeholder, 'ABCDEFGHIJKLMNOPQRSTUVWXYZ', 'abcdefghijklmnopqrstuvwxyz'), 'otp')]",
            )
            return any(element.is_displayed() for element in inputs)
        except Exception:
            return False

    def _ready_for_order_continue(self, driver) -> bool:
        try:
            body = driver.page_source.lower()
        except Exception:
            return False
        return "order summary" in body or "delivery address" in body or "deliver here" in body

    def _select_cash_on_delivery(self, driver) -> bool:
        """Click the Cash on Delivery row, not the card form or the UPI row."""
        script = """
            const nodes = Array.from(document.querySelectorAll('div, span, label, button, p, li, a'));
            const label = nodes.find((el) => {
                const text = (el.innerText || el.textContent || '').replace(/\\s+/g, ' ').trim().toLowerCase();
                if (text !== 'cash on delivery') return false;
                const rect = el.getBoundingClientRect();
                return rect.width > 20 && rect.height > 8 && rect.height < 90;
            });
            if (!label) return false;
            label.scrollIntoView({block: 'center'});
            const row = label.closest('label, li, button, [role="button"]') || label.parentElement || label;
            row.click();
            label.click();
            return true;
        """

        def attempt(current) -> bool:
            try:
                return bool(current.execute_script(script))
            except Exception:
                return False

        try:
            driver.switch_to.default_content()
        except Exception:
            pass
        # A real (WebDriver) click on the innermost 'Cash on Delivery' text; Flipkart ignores JS clicks here.
        labels = [e for e in driver.find_elements(By.XPATH, "//*[normalize-space()='Cash on Delivery']") if e.is_displayed()]
        if labels:
            try:
                labels[-1].click()
            except Exception:
                attempt(driver)
        else:
            attempt(driver) or self._attempt_in_frames(driver, attempt)
        # Verified: COD is only 'selected' once its Place Order button (or COD fee note) is on screen.
        for _ in range(16):
            time.sleep(0.25)
            if self._place_order_visible(driver):
                return True
        return False

    _PLACE_IN_COD_ROW_JS = r"""
const pat = /cash on delivery/i;
const others = /\b(UPI|Credit|Debit|Card|Net ?Banking|EMI|Wallet|Gift ?Card|SuperCoins?|Pay Later|Wallets?)\b/i;
const vis = e => { const r = e.getBoundingClientRect(); return r.width > 0 && r.height > 0; };
const norm = t => String(t || '').replace(/\s+/g, ' ').trim();
const btns = [...document.querySelectorAll('button, a, div, span')].filter(e => vis(e)
  && /^(place order|confirm order)$/i.test(norm(e.innerText)) && ![...e.children].some(c => /^(place order|confirm order)$/i.test(norm(c.innerText))));
if (!btns.length) return false;
return btns.every(b => {   // the first ancestor naming Cash on Delivery must be the COD row alone (no other method in it)
  // 28 Dec 2026 (client, Windows, revamped desktop payment page '?isRevampedDesktopView=true'): the chosen method opens
  // in a separate right-hand panel (section#right-section); with the COD handling fee ("a nominal fee of ₹82 ...") that
  // panel has no 'Cash on Delivery' title, only Flipkart's own COD button <button id="cod-place-order">. That id is
  // Flipkart naming the button as the Cash on Delivery Place Order, so it counts as chosen COD.
  if (b.closest('#cod-place-order')) return true;
  for (let n = b.parentElement, k = 0; n && k < 8; n = n.parentElement, k++) {
    const t = norm(n.innerText);
    if (pat.test(t)) return !others.test(t.replace(/cash on delivery/gi, ' '));
  }
  return false;
});"""

    _PAGE_STATE_JS = "return [location.href, (document.body ? document.body.innerText : '').replace(/\\s+/g, ' ').slice(0, 20000)];"

    def _page_state(self, driver):
        """(URL, visible page text) of the top page, or None when it cannot be read."""
        try:
            driver.switch_to.default_content()
            got = driver.execute_script(self._PAGE_STATE_JS)
            return tuple(got) if isinstance(got, list) and len(got) == 2 else None
        except Exception:  # noqa: BLE001
            return None

    def _top_place_order(self, driver):
        try:
            driver.switch_to.default_content()
        except Exception:  # noqa: BLE001
            pass
        return self._place_order_button(driver)

    def _did_not_move(self, driver, before, button) -> bool:
        """True only when a press provably changed nothing: the same URL and the same page text as before it, the same
        button still on screen, and no confirm dialog, captcha, thanks page, save-card prompt or OTP box."""
        if before is None or button is None:
            return False
        if self._page_state(driver) != before:
            return False
        try:
            if not button.is_displayed():
                return False
        except Exception:  # noqa: BLE001  (gone / redrawn: the page moved)
            return False
        try:
            if (self._cod_confirm_dialog_visible(driver) or self._card_security_popup_visible(driver)
                    or "thanks for shopping with us" in str((self._page_state(driver) or ("", ""))[1]).lower()):
                return False
            if any(ci.is_displayed() for ci in driver.find_elements(
                    By.XPATH, "//input[@id='captcha' or contains(@placeholder, 'characters') or contains(@class, 'captcha')]")):
                return False
            from upi_watch import find_otp_box
            box = find_otp_box(driver)
            driver.switch_to.default_content()
            if box is not None:
                return False
        except Exception:  # noqa: BLE001
            return False
        return True

    def _cod_chosen(self, driver) -> bool:
        """Cash on Delivery reads back as the chosen method: a checked, enabled COD radio (base_payment.cod_is_selected),
        or every visible Place Order button sits inside the Cash on Delivery row (Flipkart opens the chosen option's row
        with its own Place Order) or is Flipkart's own COD button (id cod-place-order, revamped payment page)."""
        try:
            driver.switch_to.default_content()
        except Exception:  # noqa: BLE001
            pass
        if cod_is_selected(driver, wait=0):
            return True

        def attempt(current) -> bool:
            try:
                return bool(current.execute_script(self._PLACE_IN_COD_ROW_JS))
            except Exception:  # noqa: BLE001
                return False
        found = attempt(driver) or self._attempt_in_frames(driver, attempt)
        try:
            driver.switch_to.default_content()
        except Exception:  # noqa: BLE001
            pass
        return bool(found)

    def _latest_order_id(self, driver, product_name: str) -> Optional[str]:

        """Flipkart's 'Thanks for shopping with us' page has no Order ID: read it from My Orders (newest card

        whose text matches the product)."""

        words = [w for w in re.findall(r"[a-z0-9]+", (product_name or "").lower()) if len(w) > 2][:3]

        try:

            driver.get("https://www.flipkart.com/account/orders")

            for _ in range(10):

                time.sleep(1)

                cards = driver.execute_script(

                    "return [...document.querySelectorAll(\"a[href*='order_details']\")].map(a => [a.href, a.innerText.toLowerCase()])"

                ) or []

                for href, text in cards:

                    if all(w in text for w in words):

                        match = re.search(r"order_id=(OD\d+)", href)

                        if match:

                            return match.group(1)

        except Exception:

            return None

        return None



    def _place_order_button(self, driver):
        xpath = (
            "//*[self::button or self::a or self::div or self::span]"
            "[translate(normalize-space(.), 'abcdefghijklmnopqrstuvwxyz', 'ABCDEFGHIJKLMNOPQRSTUVWXYZ')='PLACE ORDER'"
            " or translate(normalize-space(.), 'abcdefghijklmnopqrstuvwxyz', 'ABCDEFGHIJKLMNOPQRSTUVWXYZ')='CONFIRM ORDER']"
        )
        best = None
        try:
            elements = driver.find_elements(By.XPATH, xpath)
        except Exception:
            return None
        for element in elements:
            try:
                if not element.is_displayed():
                    continue
                width = element.size.get("width") or 0
                height = element.size.get("height") or 0
                if width < 80 or height < 28:
                    continue
                text = " ".join((element.text or "").split()).lower()
                if text not in {"place order", "confirm order"}:
                    continue
                rank = (0 if element.tag_name.lower() == "button" else 1, -(width * height))
                if best is None or rank < best[0]:
                    best = (rank, element)
            except Exception:
                continue
        return best[1] if best else None

    def _place_order_visible(self, driver) -> bool:
        def attempt(current) -> bool:
            return self._place_order_button(current) is not None

        try:
            driver.switch_to.default_content()
        except Exception:
            pass
        return attempt(driver) or self._attempt_in_frames(driver, attempt)

    def _click_cod_confirm(self, driver) -> bool:
        """Click the yellow Place Order button with a real mouse event."""
        def attempt(current) -> bool:
            element = self._place_order_button(current)
            if element is None:
                return False
            if self.click_element_hard(current, element):
                return True
            try:
                current.execute_script("arguments[0].click();", element)
                return True
            except Exception:
                return False

        try:
            driver.switch_to.default_content()
        except Exception:
            pass
        return attempt(driver) or self._attempt_in_frames(driver, attempt)

    def _labeled_button(self, driver, label: str):
        wanted = " ".join(label.split()).lower()
        xpath = (
            "//*[self::button or self::a or self::div or self::span]"
            "[translate(normalize-space(.), 'ABCDEFGHIJKLMNOPQRSTUVWXYZ', 'abcdefghijklmnopqrstuvwxyz')"
            f"='{wanted}']"
        )
        best = None
        try:
            elements = driver.find_elements(By.XPATH, xpath)
        except Exception:
            return None
        for element in elements:
            try:
                if not element.is_displayed():
                    continue
                text = " ".join((element.text or "").split()).lower()
                if text != wanted:
                    continue
                width = element.size.get("width") or 0
                height = element.size.get("height") or 0
                if width < 40 or height < 20:
                    continue
                rank = (0 if element.tag_name.lower() == "button" else 1, -(width * height))
                if best is None or rank < best[0]:
                    best = (rank, element)
            except Exception:
                continue
        return best[1] if best else None

    def _click_visible_label(self, driver, label: str) -> bool:
        def attempt(current) -> bool:
            element = self._labeled_button(current, label)
            if element is None:
                return False
            return bool(self.click_element_hard(current, element))

        try:
            driver.switch_to.default_content()
        except Exception:
            pass
        return attempt(driver) or self._attempt_in_frames(driver, attempt)

    def _cod_confirm_dialog_visible(self, driver) -> bool:
        script = """
            const text = (document.body && document.body.innerText || '').toLowerCase();
            return text.includes('confirm cash on delivery order');
        """

        def attempt(current) -> bool:
            try:
                return bool(current.execute_script(script))
            except Exception:
                return False

        try:
            driver.switch_to.default_content()
        except Exception:
            pass
        return attempt(driver) or self._attempt_in_frames(driver, attempt)

    def _card_security_popup_visible(self, driver) -> bool:
        # 17 Dec 2026 (live client order): 'Secure your card' + 'Maybe later' seen live; the same check now takes any
        # save / secure / tokenise (RBI) wording with any decline wording (base_payment.SAVE_CARD_*_RE).
        def attempt(current) -> bool:
            return save_card_prompt_visible(current, search_frames=False)

        try:
            driver.switch_to.default_content()
        except Exception:
            pass
        return attempt(driver) or self._attempt_in_frames(driver, attempt)

    def _dismiss_card_security_popup(self, driver, engine, timeout: int = 8) -> bool:
        """Click Maybe later (or any other decline wording) inside the payment frame, including Flipkart's card iframe."""
        deadline = time.time() + timeout
        appeared = time.time() + 3
        while time.time() < appeared:
            engine.raise_if_cancelled()
            if self._card_security_popup_visible(driver):
                break
            time.sleep(0.3)
        while time.time() < deadline:
            engine.raise_if_cancelled()
            if not self._card_security_popup_visible(driver):
                return True
            try:
                driver.switch_to.default_content()
            except Exception:
                pass
            clicked = self._click_visible_label(driver, "maybe later")
            if not clicked:
                try:
                    driver.switch_to.default_content()
                except Exception:
                    pass
                clicked = decline_save_card_prompt(driver, clicker=self.click_element_hard)
            if clicked:
                time.sleep(0.7)
                if not self._card_security_popup_visible(driver):
                    engine.log("Clicked Maybe later on the Flipkart card-security prompt.", "SUCCESS")
                    return True
            time.sleep(0.4)
        return not self._card_security_popup_visible(driver)

    def _click_exact(self, driver, labels) -> Optional[str]:
        try:
            driver.switch_to.default_content()
        except Exception:
            pass
        for label in labels:
            wanted = label.upper()
            xpath = (
                "//*[self::button or self::a or self::div or self::span or self::label]"
                "[normalize-space(translate(., 'abcdefghijklmnopqrstuvwxyz', 'ABCDEFGHIJKLMNOPQRSTUVWXYZ'))="
                f"'{wanted}']"
            )
            try:
                elements = [el for el in driver.find_elements(By.XPATH, xpath) if el.is_displayed()]
            except Exception:
                elements = []
            elements.sort(key=lambda el: 0 if el.tag_name.lower() in {"button", "a"} else 1)
            for element in elements:
                if self.click_element_hard(driver, element):
                    return label
        return None

    # 28 Dec 2026 (client 11:58 "Net Banking list has no 'Punjab National Bank'"; reproduced in a Test-only run on the
    # test install, read-only DOM watch 14:26): the revamped payment page ('?isRevampedDesktopView=true') lists 8 banks
    # as radios (<input type=radio id/aria-label "netbank_<Bank>_<n>">: State Bank of India, HDFC, ICICI, Kotak, Axis,
    # Federal, Indian Overseas, Indian Bank) with the FIRST one already checked and 'Pay ₹X' inside its row, plus a
    # 'Show all banks' link. Every other bank (PNB too) is not on the page at all until that link is opened.
    _MORE_BANKS = ["show all banks", "view all banks", "all banks", "other banks", "more banks"]
    _NETBANK_CHECKED_JS = r"""const rs = [...document.querySelectorAll('input[type=radio]')].filter(i =>
        /^netbank_/i.test(i.id || '') || /^netbank_/i.test(i.getAttribute('aria-label') || ''));
      if (!rs.length) return null;
      const on = rs.find(i => i.checked || i.getAttribute('aria-checked') === 'true');
      return on ? (on.getAttribute('aria-label') || on.id).replace(/^netbank_/i, '').replace(/_\d+$/, '') : '';"""

    # the shortest visible text holding the bank's name (one JS pass: the old Selenium walk over every element took 44 s
    # for 'HDFC Bank' on the client's laptop, 11:59:27 -> 12:00:11); never an offer line
    _NETBANK_FIND_JS = r"""const want = arguments[0].toLowerCase().replace(/\s+/g, ' ').trim();
      const vis = e => { const r = e.getBoundingClientRect(); const st = getComputedStyle(e);
        return r.width > 0 && r.height > 0 && st.visibility !== 'hidden' && st.display !== 'none'; };
      // 28 Dec 2026 review: the row must START with the bank's name ('Bank of India' never matches 'State Bank of India');
      // exact name first, then a Retail variant ('Punjab National Bank - Retail Banking' before '- Corporate Banking')
      const low = e => (e.innerText || '').replace(/\s+/g, ' ').trim().toLowerCase();
      const hits = [...document.querySelectorAll('label, li, span, div, p, button, a')].filter(e => {
        const t = low(e);
        return t && t.length <= 90 && (t === want || t.startsWith(want + ' ')) && !/%|discount|cashback|offer/i.test(t) && vis(e); });
      const rank = e => [low(e) === want ? 0 : 1, /retail/.test(low(e)) ? 0 : 1, low(e).length];
      hits.sort((a, b) => { const x = rank(a), y = rank(b); return x[0] - y[0] || x[1] - y[1] || x[2] - y[2]; });
      return hits[0] || null;"""

    def _choose_net_banking_bank(self, driver, engine, bank: str) -> None:
        """Choose `bank` in Flipkart's Net Banking list (opening 'Show all banks' when it is not among the first ones)
        and make sure it is the bank Flipkart now has selected; else stop before any Pay press."""
        names = bank_names(bank)  # 'Punjab National Bank' -> ['Punjab National Bank', 'PNB']

        def pick() -> bool:
            for name in names:
                try:
                    row = driver.execute_script(self._NETBANK_FIND_JS, name)
                except Exception:  # noqa: BLE001
                    row = None
                if (row is not None and self.click_element_hard(driver, row)) or self._select_bank_dropdown(driver, name):
                    return True
            return False

        found, more = pick(), None
        if not found:
            more = self._click_exact(driver, self._MORE_BANKS)
            if more:
                engine.log(f"{bank} is not among Flipkart's first banks; opened '{more}'.", "INFO")
                time.sleep(1.5)
                found = pick()
        if not found:
            raise RuntimeError(f"Flipkart's Net Banking list has no '{bank}'"
                               + (f" (also not under '{more}')" if more else "") + ". Nothing was paid.")
        time.sleep(1)
        try:
            chosen = driver.execute_script(self._NETBANK_CHECKED_JS)
        except Exception:  # noqa: BLE001
            chosen = None
        if chosen is None:
            return  # no bank radios on this page (older layouts): the click above is all there is to check
        norm = lambda t: " ".join(re.findall(r"[a-z0-9]+", str(t or "").lower()))
        have = norm(chosen)
        # exact name, or the name followed by more words ('punjab national bank retail banking'); never a name that only
        # CONTAINS the chosen one ('state bank of india' is not 'bank of india')
        if not have or not any(norm(n) and (have == norm(n) or have.startswith(norm(n) + " ")) for n in names):
            # the page opens with its first bank already checked: Pay would pay with THAT bank
            raise RuntimeError(f"Flipkart kept '{chosen or 'no bank'}' selected for Net Banking, not '{bank}'. "
                               "Nothing was paid.")

    def _select_bank_dropdown(self, driver, bank: str) -> bool:
        from selenium.webdriver.support.ui import Select
        for sel in driver.find_elements(By.TAG_NAME, "select"):
            try:
                if not sel.is_displayed():
                    continue
                for opt in Select(sel).options:
                    if bank.lower() in (opt.text or "").lower():
                        Select(sel).select_by_visible_text(opt.text)
                        return True
            except Exception:
                continue
        return False

    def _click_contains(self, driver, phrases) -> Optional[str]:
        wanted = [phrase.upper() for phrase in phrases]
        best = None
        try:
            elements = driver.find_elements(By.XPATH, "//button|//a|//label|//li|//span|//div|//p")
        except Exception:
            return None
        for element in elements:
            try:
                if not element.is_displayed():
                    continue
                text = " ".join((element.text or "").split())
                if not text or len(text) > 90:
                    continue
                upper = text.upper()
                if any(token in upper for token in ("%", "DISCOUNT", "CASHBACK", "OFFER")):
                    continue
                if any(phrase in upper for phrase in wanted):
                    if best is None or len(text) < len(best[0]):
                        best = (text, element)
            except Exception:
                continue
        if best and self.click_element_hard(driver, best[1]):
            return best[0]
        return None

    def _select_saved_card(self, driver, last4: str) -> bool:
        def attempt(current):
            element = self._best_saved_card(current, last4)
            return bool(element and self.click_element_hard(current, element))

        try:
            driver.switch_to.default_content()
        except Exception:
            pass
        if attempt(driver):
            time.sleep(0.6)
            return True
        if self._attempt_in_frames(driver, attempt):
            time.sleep(0.6)
            return True
        return False

    def _best_saved_card(self, driver, last4: str):
        best = None
        try:
            elements = driver.find_elements(By.XPATH, f"//*[contains(., '{last4}')]")
        except Exception:
            return None
        for element in elements:
            try:
                if not element.is_displayed() or element.tag_name.lower() in {"script", "style", "html", "body", "input", "textarea"}:
                    continue
                text = " ".join(
                    part for part in (
                        element.text,
                        element.get_attribute("aria-label"),
                        element.get_attribute("title"),
                    ) if part
                )
                text = " ".join(text.split())
                if not text or len(text) > 140:
                    continue
                groups = re.findall(r"\d{4}", re.sub(r"\D", "", text))
                if last4 not in groups:
                    continue
                if any(group != last4 and not self._looks_like_expiry(group) for group in groups):
                    continue
                if best is None or len(text) < len(best[0]):
                    best = (text, element)
            except Exception:
                continue
        return best[1] if best else None

    def _fill_new_card(self, driver, number: str, holder: str, expiry: str, cvv: str, last4: str) -> bool:
        def attempt(current) -> bool:
            field = self._first_input(current, [
                "//input[contains(translate(@placeholder, 'ABCDEFGHIJKLMNOPQRSTUVWXYZ', 'abcdefghijklmnopqrstuvwxyz'), 'card number')]",
                "//input[contains(translate(@name, 'ABCDEFGHIJKLMNOPQRSTUVWXYZ', 'abcdefghijklmnopqrstuvwxyz'), 'cardnumber') or contains(translate(@name, 'ABCDEFGHIJKLMNOPQRSTUVWXYZ', 'abcdefghijklmnopqrstuvwxyz'), 'card_number')]",
                "//input[contains(translate(@id, 'ABCDEFGHIJKLMNOPQRSTUVWXYZ', 'abcdefghijklmnopqrstuvwxyz'), 'cardnumber')]",
                "//input[contains(translate(@autocomplete, 'ABCDEFGHIJKLMNOPQRSTUVWXYZ', 'abcdefghijklmnopqrstuvwxyz'), 'cc-number')]",
            ])
            if field is None:
                return False
            typed = re.sub(r"\D", "", self._type_into(current, field, number))
            if not typed.endswith(last4):
                return False
            if holder:
                name_field = self._first_input(current, [
                    "//input[contains(translate(@autocomplete, 'ABCDEFGHIJKLMNOPQRSTUVWXYZ', 'abcdefghijklmnopqrstuvwxyz'), 'cc-name')]",
                    "//input[contains(translate(@placeholder, 'ABCDEFGHIJKLMNOPQRSTUVWXYZ', 'abcdefghijklmnopqrstuvwxyz'), 'name on card') or contains(translate(@placeholder, 'ABCDEFGHIJKLMNOPQRSTUVWXYZ', 'abcdefghijklmnopqrstuvwxyz'), 'cardholder')]",
                    "//input[contains(translate(@name, 'ABCDEFGHIJKLMNOPQRSTUVWXYZ', 'abcdefghijklmnopqrstuvwxyz'), 'cardholder') or contains(translate(@name, 'ABCDEFGHIJKLMNOPQRSTUVWXYZ', 'abcdefghijklmnopqrstuvwxyz'), 'nameoncard')]",
                ])
                if name_field is not None:
                    self._type_into(current, name_field, holder)
            if not self._fill_expiry(current, expiry):
                return False
            if self._first_input(current, self._cvv_xpaths()) is not None and not self._type_cvv(current, cvv):
                return False
            return True

        try:
            driver.switch_to.default_content()
        except Exception:
            pass
        entered = attempt(driver) or self._attempt_in_frames(driver, attempt)
        if not entered:
            return False
        return self._fill_cvv(driver, cvv, required=False)

    def _fill_expiry(self, driver, expiry: str) -> bool:
        # 27 Dec 2026: parsed, not cut by position ('12/2030' became month 12, year 20)
        parts = split_expiry(expiry)
        if not parts:
            return False
        month, year = parts
        month_field = self._first_input(driver, [
            "//input[contains(translate(@autocomplete, 'ABCDEFGHIJKLMNOPQRSTUVWXYZ', 'abcdefghijklmnopqrstuvwxyz'), 'cc-exp-month')]",
            "//input[@maxlength='2' and contains(translate(@placeholder, 'ABCDEFGHIJKLMNOPQRSTUVWXYZ', 'abcdefghijklmnopqrstuvwxyz'), 'mm')]",
        ])
        year_field = self._first_input(driver, [
            "//input[contains(translate(@autocomplete, 'ABCDEFGHIJKLMNOPQRSTUVWXYZ', 'abcdefghijklmnopqrstuvwxyz'), 'cc-exp-year')]",
            "//input[@maxlength='2' and contains(translate(@placeholder, 'ABCDEFGHIJKLMNOPQRSTUVWXYZ', 'abcdefghijklmnopqrstuvwxyz'), 'yy')]",
        ])
        if month_field is not None and year_field is not None and month_field.id != year_field.id:
            self._type_into(driver, month_field, month)
            self._type_into(driver, year_field, year)
            return True
        field = self._first_input(driver, [
            "//input[contains(translate(@autocomplete, 'ABCDEFGHIJKLMNOPQRSTUVWXYZ', 'abcdefghijklmnopqrstuvwxyz'), 'cc-exp')]",
            "//input[contains(translate(@placeholder, 'ABCDEFGHIJKLMNOPQRSTUVWXYZ', 'abcdefghijklmnopqrstuvwxyz'), 'mm')]",
            "//input[contains(translate(@placeholder, 'ABCDEFGHIJKLMNOPQRSTUVWXYZ', 'abcdefghijklmnopqrstuvwxyz'), 'valid')]",
            "//input[contains(translate(@name, 'ABCDEFGHIJKLMNOPQRSTUVWXYZ', 'abcdefghijklmnopqrstuvwxyz'), 'expiry') or contains(translate(@name, 'ABCDEFGHIJKLMNOPQRSTUVWXYZ', 'abcdefghijklmnopqrstuvwxyz'), 'expir')]",
        ])
        if field is None:
            return False
        # MM/YY first (Flipkart's 'MM / YY' box); a box that wants the full year gets MM/20YY; the read-back must be
        # exactly that month and year
        for candidate, want in ((f"{month}/{year}", month + year), (f"{month}{year}", month + year),
                                (f"{month}/20{year}", f"{month}20{year}")):
            typed = re.sub(r"\D", "", self._type_into(driver, field, candidate))
            if typed == want:
                return True
        return False

    def _cvv_xpaths(self):
        return [
            "//input[contains(translate(@autocomplete, 'ABCDEFGHIJKLMNOPQRSTUVWXYZ', 'abcdefghijklmnopqrstuvwxyz'), 'cc-csc')]",
            "//input[contains(translate(@placeholder, 'ABCDEFGHIJKLMNOPQRSTUVWXYZ', 'abcdefghijklmnopqrstuvwxyz'), 'cvv')]",
            "//input[contains(translate(@name, 'ABCDEFGHIJKLMNOPQRSTUVWXYZ', 'abcdefghijklmnopqrstuvwxyz'), 'cvv') or contains(translate(@name, 'ABCDEFGHIJKLMNOPQRSTUVWXYZ', 'abcdefghijklmnopqrstuvwxyz'), 'cvc')]",
            "//input[contains(translate(@id, 'ABCDEFGHIJKLMNOPQRSTUVWXYZ', 'abcdefghijklmnopqrstuvwxyz'), 'cvv')]",
        ]

    def _type_cvv(self, driver, cvv: str) -> bool:
        field = self._first_input(driver, self._cvv_xpaths())
        if field is None:
            return False
        typed = re.sub(r"\D", "", self._type_into(driver, field, cvv))
        if typed == cvv:
            return True
        return (field.get_attribute("type") or "").lower() == "password" and not typed

    def _fill_cvv(self, driver, cvv: str, required: bool) -> bool:
        saw_field = False

        def attempt(current) -> bool:
            nonlocal saw_field
            if self._first_input(current, self._cvv_xpaths()) is None:
                return False
            saw_field = True
            return self._type_cvv(current, cvv)

        try:
            driver.switch_to.default_content()
        except Exception:
            pass
        if attempt(driver) or self._attempt_in_frames(driver, attempt):
            return True
        if saw_field:
            raise RuntimeError("Could not enter the CVV for the selected card.")
        if required:
            raise RuntimeError("Flipkart did not show a CVV field for the selected card.")
        return False

    def _fill_card_pin_if_present(self, driver, card: Dict[str, Any]) -> None:
        # 9 Dec 2026: card PINs / passwords are never typed by the app (the person types them in the window).
        secret = ""
        if not secret:
            return
        try:
            if "flipkart.com" not in driver.current_url.lower():
                return
        except Exception:
            return
        field = self._first_input(driver, [
            "//input[@type='password' and (contains(translate(@placeholder, 'ABCDEFGHIJKLMNOPQRSTUVWXYZ', 'abcdefghijklmnopqrstuvwxyz'), 'pin') "
            "or contains(translate(@placeholder, 'ABCDEFGHIJKLMNOPQRSTUVWXYZ', 'abcdefghijklmnopqrstuvwxyz'), 'password') "
            "or contains(translate(@name, 'ABCDEFGHIJKLMNOPQRSTUVWXYZ', 'abcdefghijklmnopqrstuvwxyz'), 'pin'))]",
        ])
        if field is not None:
            self._type_into(driver, field, secret)

    def _card_number_xpaths(self):
        return [
            "//input[contains(translate(@placeholder, 'ABCDEFGHIJKLMNOPQRSTUVWXYZ', 'abcdefghijklmnopqrstuvwxyz'), 'card number')]",
            "//input[contains(translate(@name, 'ABCDEFGHIJKLMNOPQRSTUVWXYZ', 'abcdefghijklmnopqrstuvwxyz'), 'cardnumber') or contains(translate(@name, 'ABCDEFGHIJKLMNOPQRSTUVWXYZ', 'abcdefghijklmnopqrstuvwxyz'), 'card_number')]",
            "//input[contains(translate(@id, 'ABCDEFGHIJKLMNOPQRSTUVWXYZ', 'abcdefghijklmnopqrstuvwxyz'), 'cardnumber')]",
            "//input[contains(translate(@autocomplete, 'ABCDEFGHIJKLMNOPQRSTUVWXYZ', 'abcdefghijklmnopqrstuvwxyz'), 'cc-number')]",
        ]

    def _visible_card_numbers(self, driver) -> list:
        numbers = []

        def attempt(current) -> bool:
            for xpath in self._card_number_xpaths():
                try:
                    elements = current.find_elements(By.XPATH, xpath)
                except Exception:
                    continue
                for element in elements:
                    try:
                        if not element.is_displayed():
                            continue
                        digits = re.sub(r"\D", "", element.get_attribute("value") or "")
                        if digits:
                            numbers.append(digits)
                    except Exception:
                        continue
            return False

        try:
            driver.switch_to.default_content()
        except Exception:
            pass
        attempt(driver)
        self._attempt_in_frames(driver, attempt)
        return numbers

    def _different_saved_card_selected(self, driver, last4: str) -> bool:
        def attempt(current) -> bool:
            try:
                radios = current.find_elements(By.CSS_SELECTOR, "input[type='radio']")
            except Exception:
                return False
            for radio in radios:
                try:
                    if not radio.is_selected():
                        continue
                    text = current.execute_script(
                        "const el = arguments[0]; const root = el.closest('label, li, div') || el; return root.innerText || '';",
                        radio,
                    )
                    groups = [
                        group for group in re.findall(r"\d{4}", re.sub(r"\D", "", text or ""))
                        if not self._looks_like_expiry(group)
                    ]
                    if groups and last4 not in groups:
                        return True
                except Exception:
                    continue
            return False

        try:
            driver.switch_to.default_content()
        except Exception:
            pass
        return attempt(driver) or self._attempt_in_frames(driver, attempt)

    def _require_selected_card(self, driver, last4: str, used_saved_card: bool) -> None:
        if self._different_saved_card_selected(driver, last4):
            raise RuntimeError(
                f"Flipkart still has a different card selected. The card ending in {last4} was not submitted."
            )
        numbers = self._visible_card_numbers(driver)
        if any(not value.endswith(last4) for value in numbers):
            raise RuntimeError(
                f"Flipkart is not using the selected card ending in {last4}. Payment was not submitted."
            )
        if not used_saved_card and not numbers:
            return

    _BILLING_FIELDS_JS = r"""
    const vis = e => { const r = e.getBoundingClientRect(); return r.width > 30 && r.height > 12; };
    const labelOf = i => [i.name, i.id, i.placeholder, i.getAttribute('aria-label'), i.autocomplete,
      (i.labels && i.labels[0] && i.labels[0].innerText) || '',
      (i.closest('div') && i.closest('div').innerText || '').slice(0, 60)].join(' ').toLowerCase();
    return [...document.querySelectorAll('input, select, textarea')].filter(i => vis(i) && !/hidden|checkbox|radio|submit|button/.test(i.type)
      && !/cc-number|cc-exp|cc-csc|card number|cvv|valid thru/.test(labelOf(i))).map(i => [i, labelOf(i)]);
    """

    def _fill_billing_address(self, driver, engine) -> bool:
        """16 Dec 2026: with some cards (e.g. cards Flipkart reads as foreign) Pay reads 'Add Address & Pay' and asks for
        a billing address. Filled from this order's delivery address (or the profile's), by each field's label; any
        field we cannot match is left for the store to validate. Returns True when at least the address lines were set."""
        ctx = getattr(engine, "run_context", None) or {}
        a = ctx.get("delivery_address") or {}
        if not a:  # no address chosen for this order: the first saved address in Account Setup -> Delivery addresses
            try:
                import delivery_addresses
                a = (delivery_addresses.list_all() or [{}])[0]
            except Exception:  # noqa: BLE001
                a = {}
        try:
            from unified_automation import CUSTOMER
        except Exception:  # noqa: BLE001
            CUSTOMER = {}
        name = a.get("name") or CUSTOMER.get("name") or ""
        values = [
            (r"pin ?code|pincode|postal|zip", a.get("pincode") or CUSTOMER.get("pincode", "")),
            (r"mobile|phone", a.get("mobile") or CUSTOMER.get("phone", "")),
            (r"city|town|district", a.get("city") or CUSTOMER.get("city", "")),
            (r"\bstate\b|province|region", a.get("state") or CUSTOMER.get("state", "")),
            (r"locality|area|street|address line 2|line ?2", a.get("area") or ""),
            (r"address|house|flat|building|line ?1", a.get("house") or CUSTOMER.get("address", "")),
            (r"first name", (name.split(" ")[0] if name else "")),
            (r"last name", (" ".join(name.split(" ")[1:]) if name else "")),
            (r"name", name),
        ]
        filled = 0
        if self._choose_country(driver, engine, "India"):
            filled += 1
        for el, label in driver.execute_script(self._BILLING_FIELDS_JS) or []:
            value = next((v for pat, v in values if v and re.search(pat, label)), "")
            if not value:
                continue
            try:
                if el.tag_name.lower() == "select":
                    driver.execute_script("""const s = arguments[0], want = arguments[1].toLowerCase();
                      const o = [...s.options].find(o => o.text.trim().toLowerCase() === want) || [...s.options].find(o => o.text.toLowerCase().includes(want));
                      if (o) { s.value = o.value; s.dispatchEvent(new Event('change', {bubbles: true})); }""", el, value)
                elif not (el.get_attribute("value") or "").strip():
                    el.click()
                    el.send_keys(value)
                filled += 1
            except Exception:  # noqa: BLE001
                continue
        engine.log(f"Billing address asked by Flipkart: filled {filled} field(s) from the delivery address.", "INFO")
        return filled >= 2

    def _choose_country(self, driver, engine, country: str) -> bool:
        """16 Dec 2026 (live, Flipkart 'Add Address' for an international card): Country is a required 'Select'
        dropdown (left empty -> 'This field is required' and Pay does nothing). Native <select> or a custom list."""
        from selenium.webdriver.common.action_chains import ActionChains
        box = driver.execute_script(r"""
          const lab = [...document.querySelectorAll('label, div, span, p')].find(e => e.offsetWidth && e.childElementCount === 0
            && /^country\s*\*?$/i.test((e.innerText || '').trim()));
          if (!lab) return null;
          let n = lab;
          for (let i = 0; i < 4 && n; i++, n = n.parentElement) {
            const s = n.querySelector('select, [role=combobox], [aria-haspopup], input');
            if (s && s.offsetWidth) return s;
            const sel = [...n.querySelectorAll('div, span, button')].find(e => e.offsetWidth && e.childElementCount <= 2
              && /^select$/i.test((e.innerText || '').trim()));
            if (sel) return sel;
          }
          return null;""")
        if box is None:
            return False
        if box.tag_name.lower() == "select":
            ok = driver.execute_script("""const s = arguments[0], want = arguments[1].toLowerCase();
              const o = [...s.options].find(o => o.text.trim().toLowerCase() === want);
              if (!o) return false; s.value = o.value; s.dispatchEvent(new Event('change', {bubbles: true})); return true;""", box, country)
            engine.log(f"Billing address: Country set to {country}." if ok else "Billing address: no 'India' in the Country list.", "INFO")
            return bool(ok)
        driver.execute_script("arguments[0].scrollIntoView({block: 'center'});", box)
        try:
            ActionChains(driver).move_to_element(box).click().perform()
        except Exception:  # noqa: BLE001
            driver.execute_script("arguments[0].click();", box)
        time.sleep(0.8)
        if box.tag_name.lower() == "input":
            try:
                box.send_keys(country)
                time.sleep(0.8)
            except Exception:  # noqa: BLE001
                pass
        for _ in range(8):
            option = driver.execute_script("""const want = arguments[0].toLowerCase();
              return [...document.querySelectorAll('li, [role=option], div, span, button')].filter(e => e.offsetWidth && e.offsetHeight
                && e.childElementCount === 0 && (e.innerText || '').trim().toLowerCase() === want).pop() || null;""", country)
            if option is not None:
                try:
                    ActionChains(driver).move_to_element(option).click().perform()
                except Exception:  # noqa: BLE001
                    driver.execute_script("arguments[0].click();", option)
                time.sleep(0.6)
                shown = driver.execute_script("""const b = arguments[0];
                  return ((b.value || '') + ' ' + (b.innerText || '') + ' ' + ((b.parentElement && b.parentElement.innerText) || '')).toLowerCase();""", box)
                engine.log(f"Billing address: Country set to {country}.", "INFO")
                return country.lower() in (shown or "")
            time.sleep(0.4)
        engine.log("Billing address: the Country list did not show 'India'.", "WARNING")
        return False

    def _click_add_address_and_pay(self, driver, engine) -> bool:
        """'Add Address & Pay' -> billing form -> fill -> the form's Pay / Save / Continue."""
        btn = driver.execute_script(r"""return [...document.querySelectorAll('button, div, span, [role=button]')]
          .filter(e => e.offsetWidth && e.childElementCount === 0 && /^add address\s*&\s*pay/i.test((e.innerText || '').trim()))[0] || null;""")
        if btn is None:
            return False
        engine.log("Flipkart asks for a billing address for this card ('Add Address & Pay').", "ACTION")
        self.click_element_hard(driver, btn)
        time.sleep(2.5)
        if not self._fill_billing_address(driver, engine):
            raise RuntimeError("Flipkart asked for a billing address for this card, but its form could not be filled. "
                               "Nothing was paid.")
        time.sleep(0.6)
        go = driver.execute_script("""return [...document.querySelectorAll('button, div, span, [role=button], input[type=submit]')]
          .filter(e => e.offsetWidth && (e.childElementCount === 0 || e.tagName === 'BUTTON')
            && /^(pay(?![a-z])|save and pay|save & pay|add address & pay|proceed|continue|save)/i.test(((e.innerText || e.value || '') + '').trim())).pop() || null;""")
        if go is None:
            raise RuntimeError("Billing address filled, but Flipkart showed no Pay / Continue button. Nothing was paid.")
        start = driver.current_url or ""
        self.click_element_hard(driver, go)
        for _ in range(30):
            time.sleep(0.5)
            try:
                url = driver.current_url or ""
                still_open = driver.execute_script("""return [...document.querySelectorAll('div, span, h1, h2, h3')].some(e =>
                  e.offsetWidth && e.childElementCount === 0 && /^add address$/i.test((e.innerText || '').trim()));""")
            except Exception:  # noqa: BLE001
                return True  # the page navigated away (gateway / bank)
            if url != start or not still_open:
                engine.log("Billing address accepted; Flipkart moved on to the payment gateway.", "SUCCESS")
                return True
        errors = driver.execute_script("""return [...document.querySelectorAll('div, span, p')].filter(e => e.offsetWidth
          && e.childElementCount === 0 && /required|invalid|enter a valid|please/i.test(e.innerText || '')).map(e => e.innerText.trim()).slice(0, 3);""")
        raise RuntimeError("Flipkart did not accept the billing address" + (f" ({'; '.join(errors)})" if errors else "")
                           + ". Nothing was paid.")

    def _click_pay(self, driver) -> bool:
        """Click the card Pay amount button, not the UPI row labeled 'Pay by any UPI app'."""
        def attempt(current) -> bool:
            try:
                elements = current.find_elements(
                    By.XPATH,
                    "//button|//input[@type='submit' or @type='button']|//*[@role='button']|//div|//span",
                )
            except Exception:
                return False
            candidates = []
            for element in elements:
                try:
                    if not element.is_displayed():
                        continue
                    text = " ".join((element.text or element.get_attribute("value") or "").split())
                    if not text or len(text) > 32:
                        continue
                    lowered = text.lower()
                    if any(token in lowered for token in ("upi", "qr", "pay by", "pay later", "phonepe", "gpay", "net banking")):
                        continue
                    # 'Pay ₹1,234' (seen live) or any other final pay wording: 'Pay now', 'Place your order',
                    # 'Make payment', 'Proceed to pay', 'Confirm & Pay', 'Pay with debit card **1234' (17 Dec 2026)
                    if not (re.match(r"^pay\s*(₹|rs\.?|inr)?\s*[\d,]+", lowered)
                            or (PAY_BUTTON_RE.match(text) and not PAY_BUTTON_SKIP_RE.search(text))):
                        continue
                    candidates.append((0 if element.tag_name.lower() == "button" else 1, len(text), element))
                except Exception:
                    continue
            candidates.sort(key=lambda item: (item[0], item[1]))
            for _, _, element in candidates:
                if self.click_element_hard(current, element):
                    return True
            return False

        try:
            driver.switch_to.default_content()
        except Exception:
            pass
        return attempt(driver) or self._attempt_in_frames(driver, attempt)

    def _attempt_in_frames(self, driver, attempt) -> bool:
        def walk(depth: int) -> bool:
            try:
                frames = driver.find_elements(By.CSS_SELECTOR, "iframe, frame")
            except Exception:
                return False
            for frame in frames:
                try:
                    driver.switch_to.frame(frame)
                except Exception:
                    continue
                try:
                    if attempt(driver):
                        return True
                    if depth < 2 and walk(depth + 1):
                        return True
                finally:
                    try:
                        driver.switch_to.parent_frame()
                    except Exception:
                        pass
            return False

        try:
            driver.switch_to.default_content()
        except Exception:
            pass
        found = walk(0)
        try:
            driver.switch_to.default_content()
        except Exception:
            pass
        return found

    def _first_input(self, driver, xpaths):
        for xpath in xpaths:
            try:
                elements = driver.find_elements(By.XPATH, xpath)
            except Exception:
                continue
            for element in elements:
                try:
                    if not element.is_displayed() or not element.is_enabled():
                        continue
                    field_type = (element.get_attribute("type") or "").lower()
                    if field_type in {"hidden", "radio", "checkbox", "submit", "button"}:
                        continue
                    return element
                except Exception:
                    continue
        return None

    def _type_into(self, driver, element, value: str) -> str:
        try:
            self.click_element_hard(driver, element)
        except Exception:
            pass
        try:
            element.send_keys(select_all_key(), "a")   # COMMAND on macOS, CONTROL on Windows (27 Dec 2026)
            element.send_keys(Keys.DELETE)
        except Exception:
            try:
                element.clear()
            except Exception:
                pass
        try:
            element.send_keys(value)
        except Exception:
            pass
        typed = element.get_attribute("value") or ""
        expected = re.sub(r"\D", "", value)
        if expected and expected not in re.sub(r"\D", "", typed):
            driver.execute_script(
                """
                const el = arguments[0];
                const proto = Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, 'value');
                proto.set.call(el, arguments[1]);
                el.dispatchEvent(new Event('input', {bubbles: true}));
                el.dispatchEvent(new Event('change', {bubbles: true}));
                """,
                element,
                value,
            )
            typed = element.get_attribute("value") or ""
        else:
            driver.execute_script(
                """
                arguments[0].dispatchEvent(new Event('input', {bubbles: true}));
                arguments[0].dispatchEvent(new Event('change', {bubbles: true}));
                """,
                element,
            )
        return typed

    @staticmethod
    def _looks_like_expiry(group: str) -> bool:
        if len(group) != 4 or not group.isdigit():
            return False
        month = int(group[:2])
        return 1 <= month <= 12

