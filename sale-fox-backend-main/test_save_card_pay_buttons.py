"""17 Dec 2026 (live client order, Flipkart card): save-card prompts and the final pay button on every store's card
path. A 'secure / save / tokenise your card (RBI guidelines)' prompt gets its decline control clicked ('Maybe later',
'Not now', 'Skip', 'Continue without saving', 'No thanks', "Don't save"); a lone 'Skip' with no such prompt is never
touched. The pay button is matched by 'Pay ₹…', 'Pay with (debit|credit )?card **1234', 'Pay now', 'Place your order',
'Make payment', 'Proceed to pay', 'Confirm & Pay' and never by a UPI / Pay Later / Resend control.
Local replica pages in headless Chrome; no store is contacted and nothing is paid."""
import os, sys, tempfile, unittest
from pathlib import Path
from unittest import mock
sys.path.insert(0, str(Path(__file__).resolve().parent)); sys.path.insert(0, str(Path(__file__).resolve().parent / "automation"))
import tests_support  # noqa: F401,E402
from payment_systems import base_payment  # noqa: E402

BTN = "style='display:inline-block;width:220px;height:44px;padding:8px'"
PROMPTS = [("Secure your card for faster payments", "Maybe later"),
           ("Save this card for a faster checkout next time", "Not now"),
           ("Tokenise your card as per RBI guidelines", "Skip"),
           ("Your card is not saved yet. Save card?", "Continue without saving"),
           ("Save card as per RBI guidelines", "No thanks"),
           ("Tokenize your card with the bank", "Don't save")]
PAY_LABELS = ["Pay ₹1,234", "Pay ₹648.00", "Pay with debit card **1234", "Pay with credit card **1234", "Pay with card **1234",
              "Pay now", "Place your order", "Place your order and pay", "Make payment", "Proceed to pay", "Confirm & Pay"]
DECOYS = (f"<button {BTN} onclick='window.clicked=this.innerText'>Pay by any UPI app</button>"
          f"<button {BTN} onclick='window.clicked=this.innerText'>Pay Later</button>"
          f"<button {BTN} onclick='window.clicked=this.innerText'>Resend OTP</button>"
          f"<div {BTN} onclick='window.clicked=this.innerText'>Pay with Net Banking</div>")


def prompt_page(prompt, decline, tag="button"):
    return (f"<h2>Card payment</h2><div class='modal' style='border:1px solid #999;padding:12px'><p>{prompt}</p>"
            f"<{tag} {BTN} onclick=\"window.clicked=this.innerText\">Save card</{tag}>"
            f"<{tag} {BTN} onclick=\"window.clicked=this.innerText; this.closest('.modal').style.display='none'\">{decline}</{tag}></div>")


@unittest.skipIf(os.environ.get("SKIP_BROWSER_TESTS"), "browser tests disabled")
class _Page(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from selenium import webdriver
        o = webdriver.ChromeOptions(); o.add_argument("--headless=new"); o.add_argument("--window-size=1200,900")
        cls.d = webdriver.Chrome(options=o)

    @classmethod
    def tearDownClass(cls):
        cls.d.quit()

    def page(self, html):
        f = Path(tempfile.mkdtemp()) / "p.html"; f.write_text(f"<meta charset=utf-8><body>{html}</body>", encoding="utf-8")
        self.d.get(f.as_uri())

    def clicked(self):
        self.d.switch_to.default_content()
        return self.d.execute_script("return window.clicked || (window.frames[0] && window.frames[0].clicked) || null")


class SaveCardPromptTests(_Page):
    def test_every_prompt_wording_gets_its_decline_clicked_never_save(self):
        for prompt, decline in PROMPTS:
            for tag in ("button", "span"):
                self.page(prompt_page(prompt, decline, tag))
                self.assertTrue(base_payment.save_card_prompt_visible(self.d), (prompt, decline, tag))
                self.assertTrue(base_payment.decline_save_card_prompt(self.d), (prompt, decline, tag))
                self.assertEqual(self.clicked(), decline, (prompt, tag))
                self.assertFalse(base_payment.save_card_prompt_visible(self.d))  # gone after the click

    def test_a_skip_without_a_save_card_prompt_is_never_clicked(self):
        self.page(f"<h2>Delivery options</h2><button {BTN} onclick='window.clicked=this.innerText'>Skip</button>"
                  f"<button {BTN} onclick='window.clicked=this.innerText'>Not now</button>")
        self.assertFalse(base_payment.save_card_prompt_visible(self.d))
        self.assertFalse(base_payment.decline_save_card_prompt(self.d))
        self.assertIsNone(self.clicked())

    def test_save_card_small_print_plus_an_unrelated_not_now_elsewhere_is_not_a_prompt(self):
        self.page("<section><h2>Add card</h2><p>Your card will be saved as per RBI guidelines</p>"
                  f"<button {BTN} onclick='window.clicked=this.innerText'>Pay ₹999</button></section>"
                  "<aside><h3>Join Prime today</h3>"
                  f"<button {BTN} onclick='window.clicked=this.innerText'>Not now</button></aside>")
        self.assertFalse(base_payment.save_card_prompt_visible(self.d))
        self.assertFalse(base_payment.decline_save_card_prompt(self.d))
        self.assertIsNone(self.clicked())

    def test_rbi_small_print_with_a_checkbox_is_not_a_prompt(self):
        self.page("<h2>Add card</h2><label><input type='checkbox' checked> Save card as per RBI guidelines</label>"
                  f"<button {BTN} onclick='window.clicked=this.innerText'>Pay ₹999</button>")
        self.assertFalse(base_payment.save_card_prompt_visible(self.d))
        self.assertFalse(base_payment.decline_save_card_prompt(self.d))
        self.assertIsNone(self.clicked())

    def test_prompt_inside_the_payment_iframe(self):
        inner = prompt_page("Secure your card", "Maybe later").replace("'", "&#39;").replace('"', "&quot;")
        self.page(f"<h1>Store</h1><iframe id='pay' style='width:700px;height:400px' srcdoc=\"{inner}\"></iframe>")
        self.assertTrue(base_payment.save_card_prompt_visible(self.d))
        self.assertTrue(base_payment.decline_save_card_prompt(self.d))
        self.assertEqual(self.clicked(), "Maybe later")


class PayButtonTests(_Page):
    def test_every_pay_wording_is_found_and_clicked_not_the_decoys(self):
        for label in PAY_LABELS:
            self.page(DECOYS + f"<button {BTN} onclick='window.clicked=this.innerText'>{label}</button>")
            btn = base_payment.find_pay_button(self.d, "1234")
            self.assertIsNotNone(btn, label)
            self.assertEqual(btn.text, label)
            self.assertTrue(base_payment.click_pay_button(self.d, "1234"), label)
            self.assertEqual(self.clicked(), label)

    def test_decoys_alone_give_nothing(self):
        self.page(DECOYS)
        self.assertIsNone(base_payment.find_pay_button(self.d))
        self.assertFalse(base_payment.click_pay_button(self.d))
        self.assertIsNone(self.clicked())

    def test_another_cards_pay_button_is_not_this_cards(self):
        self.page(f"<button {BTN} onclick='window.clicked=this.innerText'>Pay with debit card **9999</button>")
        self.assertIsNone(base_payment.find_pay_button(self.d, "1234"))
        self.assertIsNotNone(base_payment.find_pay_button(self.d))  # without a card to match it is a pay button

    def test_styled_div_button_and_submit_input(self):
        self.page(f"<div role='button' {BTN} onclick='window.clicked=this.innerText'>Make payment</div>")
        self.assertTrue(base_payment.click_pay_button(self.d)); self.assertEqual(self.clicked(), "Make payment")
        self.page(f"<input type='submit' {BTN} value='Proceed to pay' onclick='window.clicked=this.value; return false;'>")
        self.assertTrue(base_payment.click_pay_button(self.d)); self.assertEqual(self.clicked(), "Proceed to pay")

    def test_wordings_unknown_to_review_guard_go_through_its_approval_pause(self):
        # 27 Dec 2026 (edge-case review fix FA-3): 'Make payment' / 'Confirm & Pay' are now in review_guard.FINAL_RE, so
        # click_pay_button no longer needs confirm_final for them: the guarded CLICK itself pauses. This test used to
        # check only that confirm_final was called (mocked); it now proves the real pause for every wording: in a guarded
        # run the click waits for approval, nothing is clicked while it waits, and it goes through once approved.
        import threading
        import time
        import review_guard
        review_guard.install(self.d)
        for label in ("Make payment", "Confirm & Pay", "Pay now", "Pay ₹1,234"):
            self.assertTrue(review_guard.FINAL_RE.search(label), label)
            self.page(f"<button {BTN} onclick='window.clicked=this.innerText'>{label}</button>")
            engine = mock.MagicMock()
            engine.final_approved = False
            engine.state = {"status": "running"}
            engine.lock = threading.Lock()
            engine.approval_event, engine.cancel_event = threading.Event(), threading.Event()
            engine.run_context = {"account": 1, "quantity": 1}
            out = {}

            def run():
                with review_guard.guarded(engine):
                    out["ok"] = base_payment.click_pay_button(self.d)
            t = threading.Thread(target=run, daemon=True)
            t.start()
            end = time.time() + 10
            while time.time() < end and not engine.state.get("final_pending"):
                time.sleep(0.05)
            self.assertTrue(engine.state.get("final_pending"), label)          # paused at the click
            self.assertIn(label.split()[0], engine.state["final_pending"]["label"])
            self.assertIsNone(self.d.execute_script("return window.clicked || null"), label)   # nothing clicked yet
            engine.approval_event.set()
            t.join(10)
            self.assertTrue(out.get("ok"), label)
            self.assertEqual(self.clicked(), label)
            self.assertTrue(engine.run_context.get("final_pressed"), label)    # the press is recorded


class FlipkartTests(_Page):
    def test_popup_with_any_decline_wording_is_seen_and_dismissed(self):
        from payment_systems.flipkart_payment import FlipkartPaymentSystem
        ps = FlipkartPaymentSystem()
        self.page(prompt_page("Secure your card", "Maybe later"))  # seen live 17 Dec 2026
        self.assertTrue(ps._card_security_popup_visible(self.d))
        self.assertTrue(ps._dismiss_card_security_popup(self.d, mock.MagicMock(), timeout=4))
        self.assertEqual(self.clicked(), "Maybe later")
        self.page(prompt_page("Save this card as per RBI guidelines", "Not now"))
        self.assertTrue(ps._card_security_popup_visible(self.d))
        self.assertTrue(ps._dismiss_card_security_popup(self.d, mock.MagicMock(), timeout=4))
        self.assertEqual(self.clicked(), "Not now")
        self.assertFalse(ps._card_security_popup_visible(self.d))

    def test_click_pay_accepts_every_final_wording_not_upi(self):
        from payment_systems.flipkart_payment import FlipkartPaymentSystem
        ps = FlipkartPaymentSystem()
        for label in ("Pay ₹648", "Pay now", "Make payment", "Confirm & Pay", "Proceed to pay", "Pay with debit card **1234"):
            self.page(DECOYS + f"<button {BTN} onclick='window.clicked=this.innerText'>{label}</button>")
            self.assertTrue(ps._click_pay(self.d), label)
            self.assertEqual(self.clicked(), label)
        self.page(DECOYS)
        self.assertFalse(ps._click_pay(self.d))
        self.assertIsNone(self.clicked())


class AmazonTests(_Page):
    def test_save_dialog_is_amazons_own_or_any_prompt_with_a_decline(self):
        from payment_systems.amazon_payment import AmazonPaymentSystem
        ps = AmazonPaymentSystem()
        self.page(prompt_page("Your card is not saved yet", "Continue without saving"))
        self.assertTrue(ps._card_save_dialog_visible(self.d))
        self.assertTrue(ps._decline_save_card_anywhere(self.d))
        self.assertEqual(self.clicked(), "Continue without saving")
        self.page(prompt_page("Secure your card as per RBI guidelines", "Not now"))
        self.assertTrue(ps._card_save_dialog_visible(self.d))
        self.assertTrue(ps._decline_save_card_anywhere(self.d))
        self.assertEqual(self.clicked(), "Not now")
        self.page("<label><input type='checkbox'> Save card as per RBI guidelines</label>"
                  f"<button {BTN} onclick='window.clicked=this.innerText'>Use this payment method</button>")
        self.assertFalse(ps._card_save_dialog_visible(self.d))  # small print, not a dialog: the flow goes on

    def test_pay_with_card_wordings_still_click(self):
        from payment_systems.amazon_payment import AmazonPaymentSystem
        for label in ("Pay with debit card **1111", "Pay with credit card **1111", "Pay with card **1111"):
            self.page(f"<button {BTN} onclick='window.clicked=this.innerText'>{label}</button>")
            self.assertTrue(AmazonPaymentSystem()._click_pay_with_card(self.d, "1111"), label)
            self.assertEqual(self.clicked(), label)


class RelianceJioMartCromaTests(_Page):
    def test_reliance_pay_button_takes_every_final_wording(self):
        from payment_systems.reliance_payment import ReliancePaymentSystem
        for label in ("Pay Now", "Proceed to pay", "Make payment", "Place your order", "Pay ₹1,999", "Confirm & Pay"):
            self.page(f"<button {BTN}>Pay by UPI</button><button {BTN}>EMI</button><button {BTN}>{label}</button>")
            btn = ReliancePaymentSystem._pay_button(self.d)
            self.assertIsNotNone(btn, label)
            self.assertEqual(btn.text, label)

    def test_jiomart_and_croma_use_the_generic_pay_button_and_decline(self):
        from payment_systems.jiomart_payment import JioMartPaymentSystem
        from payment_systems.croma_payment import CromaPaymentSystem
        for ps in (JioMartPaymentSystem(), CromaPaymentSystem()):
            self.page(prompt_page("Save card as per RBI guidelines", "Skip")
                      + f"<button {BTN} onclick='window.paid=this.innerText'>Pay ₹1,999</button>")
            self.assertTrue(base_payment.decline_save_card_prompt(self.d, clicker=ps.click_element_hard), type(ps).__name__)
            self.assertEqual(self.clicked(), "Skip")
            self.assertTrue(base_payment.click_pay_button(self.d, "1234", clicker=ps.click_element_hard), type(ps).__name__)
            self.assertEqual(self.d.execute_script("return window.paid || null"), "Pay ₹1,999")


if __name__ == "__main__":
    unittest.main()
