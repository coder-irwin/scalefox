"""Phase B H6 (27 Dec 2026): marketplace payment fixes, unit level (fakes, no browser).

Covers: expiry parsed by month / year (12/2030 is 12/30, never 12/20); 'select all' key per computer (Windows =
CONTROL); the card-refusal wordings and their negatives; which checkbox labels count as 'save card' (never the purchase
T&C box); Flipkart's sign-in wall (hidden window: stop at once; visible window: the same message at the timeout); the
JioMart / Reliance Cash on Delivery steps never press the order button unless COD is really selected."""
import os
import sys
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE)); sys.path.insert(0, str(HERE / "automation"))
import tests_support  # noqa: F401,E402

from payment_systems import base_payment as bp  # noqa: E402


class Eng:
    def __init__(self, brand="JioMart", **ctx):
        import threading
        self.brand = brand
        self.lock = threading.Lock()
        self.state = {}
        self.logs = []
        self.finished = []
        self.run_context = {"account": 2, "quantity": 1, **ctx}

    def log(self, message, level="INFO"):
        self.logs.append((level, str(message)))

    def raise_if_cancelled(self):
        pass

    def finish_flow(self, **kw):
        self.finished.append(kw)


class ExpirySplit(unittest.TestCase):
    def test_month_and_year_by_meaning_not_position(self):
        cases = {"12/30": ("12", "30"), "12/2030": ("12", "30"), "1/30": ("01", "30"), "01 / 2031": ("01", "31"),
                 "12-2030": ("12", "30"), "1230": ("12", "30"), "122030": ("12", "30"), " 11/29 ": ("11", "29")}
        for raw, want in cases.items():
            with self.subTest(raw=raw):
                self.assertEqual(bp.split_expiry(raw), want)

    def test_not_an_expiry(self):
        for raw in ("", "13/30", "00/30", "12", "12/3", "12/2130", "abc", "12/30/2030"):
            with self.subTest(raw=raw):
                self.assertIsNone(bp.split_expiry(raw))

    def test_amazon_dropdowns_get_the_full_year(self):
        from payment_systems.amazon_payment import AmazonPaymentSystem
        parts = AmazonPaymentSystem()._expiry_parts
        self.assertEqual(parts("12/2030"), ("12", "2030"))
        self.assertEqual(parts("1/31"), ("01", "2031"))
        with self.assertRaises(ValueError):
            parts("2030")


class SelectAllKey(unittest.TestCase):
    def test_command_on_macos_control_elsewhere(self):
        from selenium.webdriver.common.keys import Keys
        with mock.patch.object(sys, "platform", "darwin"):
            self.assertEqual(bp.select_all_key(), Keys.COMMAND)
        for plat in ("win32", "linux"):
            with mock.patch.object(sys, "platform", plat):
                self.assertEqual(bp.select_all_key(), Keys.CONTROL)

    def test_flipkart_type_into_clears_with_the_windows_key_on_windows(self):
        from selenium.webdriver.common.keys import Keys
        from payment_systems.flipkart_payment import FlipkartPaymentSystem
        sent = []

        class Field:
            value = "old"

            def send_keys(self, *keys):
                sent.append(keys)
                if keys == ("4111",):
                    self.value = "4111"

            def get_attribute(self, name):
                return self.value

        class Driver:
            def execute_script(self, *a):
                return None
        fk = FlipkartPaymentSystem()
        with mock.patch.object(fk, "click_element_hard", return_value=True):
            for plat, key in (("win32", Keys.CONTROL), ("darwin", Keys.COMMAND)):
                sent.clear()
                with mock.patch.object(sys, "platform", plat):
                    fk._type_into(Driver(), Field(), "4111")
                self.assertEqual(sent[0], (key, "a"), plat)

    def test_amazon_has_no_hard_coded_select_all_key(self):
        for name in ("amazon_payment.py", "flipkart_payment.py"):
            src = (HERE / "automation" / "payment_systems" / name).read_text(encoding="utf-8")
            self.assertNotIn('Keys.CONTROL, "a"', src, name)
            self.assertNotIn('Keys.COMMAND, "a"', src, name)


class CardRefusalWords(unittest.TestCase):
    def test_the_store_sentences(self):
        page = ("Pay securely\nAmount payable ₹1,499\nThe card you entered has expired. Use a different card.\n"
                "Net Banking")
        self.assertEqual(bp.card_refusal_words(page), "The card you entered has expired")
        for line in ("This card type is not accepted here. Use a different card.",
                     "The CVV you entered is incorrect. Check it and try again.",
                     "Invalid CVV", "Your card has expired", "Security code is wrong", "Card type not supported",
                     "Your card is not supported for this payment"):
            with self.subTest(line=line):
                self.assertTrue(bp.CARD_REFUSAL_RE.search(line), line)
                self.assertTrue(bp.card_refusal_words(line))

    def test_static_small_print_is_not_a_refusal(self):
        for line in ("Enter CVV", "Amex cards are not accepted", "Cards that have expired cannot be saved",
                     "CVV is the 3-digit number on the back", "Expiry date (MM/YY)", "Save this card for faster checkout"):
            with self.subTest(line=line):
                self.assertIsNone(bp.CARD_REFUSAL_RE.search(line), line)

    def test_every_store_check_knows_the_card_wordings(self):
        import re
        from payment_systems.amazon_payment import AmazonPaymentSystem as A
        from payment_systems.flipkart_payment import FlipkartPaymentSystem as F
        from payment_systems.jiomart_payment import JioMartPaymentSystem as J
        from payment_systems import reliance_payment as R
        scripts = {"amazon popup": A._POPUP_ERROR_JS, "amazon declined": A._BANK_OR_DECLINE_JS,
                   "amazon bounced": A._BOUNCED_WORDS_JS, "settle": bp._SETTLE_JS, "flipkart bounce": F._BOUNCE_JS,
                   "flipkart words": F._BOUNCE_WORDS_JS, "jiomart words": J._BOUNCE_WORDS_JS}
        for name, js in scripts.items():
            with self.subTest(name=name):
                self.assertIn(bp.CARD_REFUSAL_PATTERN, js)
                self.assertNotIn("__CARD", js)
        self.assertTrue(R.GATEWAY_FAILED_RE.search("The CVV you entered is incorrect"))
        self.assertTrue(re.search(R.GATEWAY_FAILED_RE, "Payment failed"))  # the old wordings still count


class SaveCardBoxLabels(unittest.TestCase):
    def test_save_card_boxes(self):
        for label in ("Save this card for faster checkout", "Securely save this card for future payments",
                      "Remember this card", "Save card details as per RBI guidelines",
                      "I agree to save my card as per RBI guidelines", "Save card and agree to the Terms"):
            with self.subTest(label=label):
                self.assertTrue(bp._save_card_box_label(label))

    def test_never_the_purchase_terms_box(self):
        for label in ("I agree to the Terms and Conditions", "I accept the T&C and the return policy",
                      "I agree to the terms of sale for this card offer", "Notify me on WhatsApp", ""):
            with self.subTest(label=label):
                self.assertFalse(bp._save_card_box_label(label))


class FlipkartSignInWall(unittest.TestCase):
    """ensure_checkout_payment_page on a sign-in wall (fake page: a visible mobile-number box, no checkout words)."""

    class Wall:
        current_url = "https://www.flipkart.example/checkout/init"

        class _Switch:
            def default_content(self):
                pass
        switch_to = _Switch()

        def execute_script(self, script, *a):
            return "Login or Signup\nEnter Email/Mobile number\nCONTINUE"

        def find_elements(self, by, xpath):
            class Box:
                def is_displayed(self):
                    return True
            return [Box()] if "mobile" in xpath else []

    def _run(self, mode, **eng):
        import bulk_fill
        from payment_systems import flipkart_payment as fpm
        clock = {"t": 0.0}
        fake_time = mock.Mock(time=lambda: clock["t"], sleep=lambda s: clock.__setitem__("t", clock["t"] + s))
        engine = Eng("Flipkart", **eng)
        for k, v in eng.items():
            setattr(engine, k, v)
        with mock.patch.dict(os.environ, {"AUTOMATION_BROWSER_MODE": mode}), mock.patch.object(fpm, "time", fake_time), \
                self.assertRaises(RuntimeError) as ctx:
            fpm.FlipkartPaymentSystem().ensure_checkout_payment_page(self.Wall(), engine, timeout=45)
        msg = str(ctx.exception)
        self.assertIn("Flipkart is not signed in on this profile", msg)
        self.assertIn("Nothing was ordered", msg)
        self.assertTrue(bulk_fill.SIGNED_OUT.search(msg), msg)
        return clock["t"]

    def test_hidden_window_stops_at_once(self):
        self.assertEqual(self._run("background"), 0.0)

    def test_visible_window_waits_then_says_sign_in(self):
        self.assertGreaterEqual(self._run("visible"), 45)

    def test_hidden_mode_with_the_window_shown_waits_like_a_visible_one(self):
        self.assertGreaterEqual(self._run("background", show_browser=True), 45)


class _CodPage:
    """Fake JioMart / Reliance payment page for the COD step (records every click)."""

    def __init__(self, unavailable=None, selection="cod"):
        self.unavailable = unavailable
        self.selection = selection
        self.clicked = []

        class _Switch:
            def default_content(self_inner):
                pass
        self.switch_to = _Switch()
        self.current_url = "https://www.store.example/checkout/payment"


class JioMartCod(unittest.TestCase):
    def _run(self, page):
        from payment_systems.jiomart_payment import JioMartPaymentSystem
        import store_says
        jm = JioMartPaymentSystem()
        labels = []
        with mock.patch.object(store_says, "option_unavailable", return_value=page.unavailable), \
                mock.patch.object(store_says, "page_total", return_value=9999.0), \
                mock.patch.object(jm, "_click_label", side_effect=lambda d, label: labels.append(label) or True), \
                mock.patch.object(jm, "_cod_selection", return_value=page.selection), \
                mock.patch.object(jm, "watch_order_confirmation", return_value=(False, None)), \
                mock.patch("payment_systems.jiomart_payment.time.sleep"):
            engine = Eng("JioMart")
            try:
                jm._pay_cod(page, engine, "Synthetic item")
                return labels, engine, None
            except RuntimeError as exc:
                return labels, engine, exc

    def test_greyed_cod_stops_with_the_store_words_and_clicks_nothing(self):
        labels, engine, exc = self._run(_CodPage(unavailable=["Cash on delivery is not available for orders above ₹5,000"]))
        self.assertEqual(labels, [])
        self.assertIn("JioMart says: “Cash on delivery is not available for orders above ₹5,000.”", str(exc))
        self.assertIn("Nothing was ordered", str(exc))
        self.assertIn("order total ₹9,999", str(exc))

    def test_cod_not_selected_after_the_click_presses_no_place_order(self):
        for selection in ("other", "unknown"):
            with self.subTest(selection=selection):
                labels, engine, exc = self._run(_CodPage(selection=selection))
                self.assertEqual(labels, ["cash on delivery"])
                self.assertIn("did not select Cash on Delivery", str(exc))
                self.assertIn("Nothing was ordered", str(exc))

    def test_cod_selected_then_place_order(self):
        labels, engine, exc = self._run(_CodPage(selection="cod"))
        self.assertIsNone(exc)
        self.assertEqual(labels, ["cash on delivery", "place order"])
        self.assertEqual(engine.finished[-1]["card_last4"], "COD")


class RelianceCod(unittest.TestCase):
    """Reliance COD branch with fake elements: a disabled COD radio is skipped; CONFIRM ORDER only after a COD radio
    reads back as selected."""

    class El:
        def __init__(self, page, name, tag="input", disabled=False, for_id=None, cod=True):
            self.page, self.name, self.tag_name, self.disabled, self.for_id, self.cod = page, name, tag, disabled, for_id, cod
            self.selected = False

        def is_displayed(self):
            return True

        def is_enabled(self):
            return not self.disabled

        def is_selected(self):
            return self.selected

        def get_attribute(self, name):
            if name == "disabled":
                return "true" if self.disabled else None
            if name == "for":
                return self.for_id
            return None

        def find_elements(self, by, xpath):
            return []

    class Page:
        def __init__(self, radio_disabled=False, selects=True):
            self.clicked = []
            self.radio = RelianceCod.El(self, "cod-radio", disabled=radio_disabled)
            self.label = RelianceCod.El(self, "cod-label", tag="label", for_id="cod-option")
            self.confirm = RelianceCod.El(self, "confirm-order", tag="button")
            self.selects = selects

        def find_elements(self, by, value):
            if by == "id":
                return [self.radio] if value == "cod-option" else []
            if "CONFIRM ORDER" in value:
                return [self.confirm]
            if "Cash on Delivery" in value:
                return [self.radio, self.label]
            if "@type='radio'" in value:
                return [self.radio]
            return []

    def _run(self, page, unavailable=None):
        from payment_systems.reliance_payment import ReliancePaymentSystem
        import store_says
        system = ReliancePaymentSystem()

        def click(_d, el):
            page.clicked.append(el.name)
            if el.name in ("cod-radio", "cod-label") and page.selects and not page.radio.disabled:
                page.radio.selected = True
            return True
        with mock.patch.object(store_says, "option_unavailable", return_value=unavailable), \
                mock.patch.object(store_says, "page_total", return_value=None), \
                mock.patch.object(system, "click_element_hard", side_effect=click), \
                mock.patch.object(system, "watch_order_confirmation", return_value=(False, None)), \
                mock.patch("payment_systems.reliance_payment.time.sleep"), \
                mock.patch("order_log.note_store_address", lambda *a, **k: None), \
                mock.patch("captcha_guard.wait_for_person", lambda *a, **k: None):
            try:
                system.process_payment(page, Eng("Reliance Digital"), "Synthetic item", payment_method="cod")
                return None
            except RuntimeError as exc:
                return exc

    def test_store_words_stop_before_any_click(self):
        page = self.Page()
        exc = self._run(page, unavailable=["COD is not available for this pincode"])
        self.assertEqual(page.clicked, [])
        self.assertIn("Reliance Digital says: “COD is not available for this pincode.”", str(exc))

    def test_disabled_radio_and_its_label_are_skipped_and_nothing_is_confirmed(self):
        page = self.Page(radio_disabled=True)
        exc = self._run(page)
        self.assertEqual(page.clicked, [])
        self.assertIn("Nothing was submitted", str(exc))

    def test_click_that_selects_nothing_never_confirms(self):
        page = self.Page(selects=False)
        exc = self._run(page)
        self.assertNotIn("confirm-order", page.clicked)
        self.assertIn("did not select Cash on Delivery", str(exc))

    def test_selected_cod_is_confirmed_once(self):
        page = self.Page()
        self.assertIsNone(self._run(page))
        self.assertEqual(page.clicked, ["cod-radio", "confirm-order"])


if __name__ == "__main__":
    unittest.main()
