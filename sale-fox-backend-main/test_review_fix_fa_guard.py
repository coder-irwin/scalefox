"""Edge-case review fixes FA-3 / FA-4 (R2-2 / R1-2 / R3-2, P0) in automation/review_guard.py, on local pages with a
real headless Chrome (no store, no network; ports 7050-7099).

FA-3: final wordings FINAL_RE did not know ('Make Payment', 'Confirm & Pay', 'Pay 1,234', 'Save & Pay', 'Add Address &
Pay') were clicked with no approval pause; and on a KNOWN payment page any short pay / order / confirm control is now
final unless it is explicitly non-final (Pay later, UPI, Change, Show Order Summary, Review Your Order, ...). Off a
payment page ('Continue to payment' on Samsung's Delivery step) nothing new pauses.
FA-4: Apple's review page ('Delivers to:') and Samsung's payment step ('1. Contact Details') were never read by the
final-page address check; an order to another address now stops there (replica pages tests_data/brand/{apple,samsung})."""
import http.server
import os
import sys
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE)); sys.path.insert(0, str(HERE / "automation"))
sys.path.insert(0, str(HERE / "tests_data" / "marketplace_flows"))
import tests_support  # noqa: F401,E402
import replica_kit as kit  # noqa: E402
import review_guard  # noqa: E402
from selenium.webdriver.common.by import By  # noqa: E402

BAND = (7050, 7100)
BRAND = HERE / "tests_data" / "brand"

BUTTONS = ["Make Payment", "Confirm & Pay", "Pay 1,299", "Save and Pay", "Add Address & Pay", "Pay securely",
           "Confirm", "Continue to payment", "Pay later", "Pay using UPI", "Change", "Show Order Summary: ₹1,299",
           "Review Your Order", "Use this payment method", "Cash on Delivery"]


def page_html(title):
    buttons = "".join(f'<button id="b{i}" onclick="document.getElementById(\'log\').textContent += \'{i};\'">{t}</button>'
                      for i, t in enumerate(BUTTONS))
    return (f"<html><body><h1>{title}</h1><p>Order Total: ₹1,299</p>{buttons}<div id=log></div></body></html>").encode()


PAGES = {"/checkout/payments/": page_html("Payment (replica)"),            # a known payment page address
         "/checkout/address/": page_html("Address (replica)"),             # not a payment page
         "/in/checkout/one": None}                                         # Samsung, filled per test from the replicas


class Handler(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_GET(self):
        path, _, query = self.path.partition("?")
        if path == "/in/checkout/one":
            body = (BRAND / "samsung" / "checkout_payment.html").read_bytes()
        elif path == "/in/shop/checkout":
            body = (BRAND / "apple" / "review_3_netbanking_sbi.html").read_bytes()
        else:
            body = PAGES.get(path)
        if body is None:
            self.send_error(404)
            return
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


class FakeEngine:
    def __init__(self, **ctx):
        self.lock = threading.Lock()
        self.state = {"status": "running", "progress": 50}
        self.approval_event, self.cancel_event = threading.Event(), threading.Event()
        self.final_approved = False
        self.logs = []
        self.brand = "Replica"
        self.run_context = {"account": 1, "quantity": 1, **ctx}

    def log(self, m, level="INFO"):
        self.logs.append((level, m))


class FinalWordings(unittest.TestCase):
    """FINAL_RE itself (old code: every one of the first list was NOT final)."""

    def test_new_final_wordings(self):
        for label in ("Make Payment", "Make a payment", "Confirm & Pay", "Confirm and pay", "Pay 1,234", "Pay 12,999.00",
                      "Save & Pay", "Save and Pay", "Add Address & Pay", "Place order and pay"):
            self.assertTrue(review_guard._is_final(label), label)

    def test_still_not_final_by_wording(self):
        for label in ("Pay later", "Pay in 3 EMIs", "Pay 3 months later", "Continue", "Proceed to payment",
                      "Continue to payment", "Use this payment method", "Payment options", "Change"):
            self.assertIsNone(review_guard._is_final(label), label)

    def test_payment_phase_rule_wording(self):
        on = lambda: True  # noqa: E731
        for label in ("Pay securely", "Confirm", "Order now", "Continue to payment", "Proceed to payment"):
            self.assertTrue(review_guard._phase_final(label, on), label)
        for label in ("Pay later", "Pay using UPI", "Change payment method", "Show Order Summary: ₹1,299",
                      "Review Your Order", "Cash on Delivery", "Pay on Delivery", "Pay in 3 EMIs", "Scan QR and Pay",
                      "Use this payment method", "Edit"):
            self.assertIsNone(review_guard._phase_final(label, on), label)
        self.assertIsNone(review_guard._phase_final("Pay securely", lambda: False))
        self.assertTrue(review_guard.PAYMENT_PAGE_URL_RE.search("https://www.flipkart.com/checkout/payments?x=1"))
        self.assertTrue(review_guard.PAYMENT_PAGE_URL_RE.search("https://shop.samsung.com/in/checkout/one?step=CHECKOUT_STEP_PAYMENT"))
        self.assertTrue(review_guard.PAYMENT_PAGE_URL_RE.search("https://www.apple.com/in/shop/checkout?_s=Review"))
        self.assertFalse(review_guard.PAYMENT_PAGE_URL_RE.search("https://shop.samsung.com/in/checkout/one?step=CHECKOUT_STEP_DELIVERY"))
        self.assertFalse(review_guard.PAYMENT_PAGE_URL_RE.search("https://www.amazon.in/gp/cart/view.html"))


class _Browser(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.srv, cls.base = kit.start_server(HERE, handler=Handler, band=BAND)
        cls.d = kit.chrome(band=BAND)
        review_guard.install(cls.d)

    @classmethod
    def tearDownClass(cls):
        cls.d.quit()
        cls.srv.shutdown()

    def guarded_click(self, engine, fn, wait=6.0):
        """fn inside guarded() on a pipeline thread; returns ('paused', label) / ('done', None) / ('error', exc)."""
        out = {}

        def target():
            try:
                with review_guard.guarded(engine):
                    fn()
                out["done"] = True
            except Exception as exc:  # noqa: BLE001
                out["error"] = exc
        t = threading.Thread(target=target, daemon=True)
        t.start()
        end = time.time() + wait
        while time.time() < end and t.is_alive():
            pending = engine.state.get("final_pending")
            if pending:
                label = pending["label"]
                engine.cancel_event.set()             # never let a paused click through in these tests
                t.join(5)
                return "paused", label
            time.sleep(0.05)
        t.join(5)
        if "error" in out:
            return "error", out["error"]
        return "done", None


@unittest.skipIf(kit.skip_browser(), "browser tests disabled")
class PaymentPageClicks(_Browser):
    def click(self, path, text):
        self.d.get(self.base + path)
        engine = FakeEngine()
        i = BUTTONS.index(text)
        got = self.guarded_click(engine, lambda: self.d.find_element(By.ID, f"b{i}").click())
        clicked = self.d.find_element(By.ID, "log").text if got[0] != "paused" else ""
        return got, clicked

    def test_new_final_wordings_pause_on_any_page(self):
        # old code: clicked with no approval pause
        for text in ("Make Payment", "Confirm & Pay", "Pay 1,299", "Save and Pay", "Add Address & Pay"):
            (what, label), _ = self.click("/checkout/address/", text)
            self.assertEqual(what, "paused", text)
            self.assertIn(text.split()[0], label)

    def test_unknown_pay_wording_on_a_payment_page_pauses(self):
        # old code: 'Pay securely' / 'Confirm' / 'Continue to payment' on the payment page were pressed unapproved
        for text in ("Pay securely", "Confirm", "Continue to payment"):
            (what, _label), _ = self.click("/checkout/payments/", text)
            self.assertEqual(what, "paused", text)

    def test_non_final_controls_on_a_payment_page_do_not_pause(self):
        for text in ("Pay later", "Pay using UPI", "Change", "Show Order Summary: ₹1,299", "Review Your Order",
                     "Use this payment method", "Cash on Delivery"):
            (what, _label), clicked = self.click("/checkout/payments/", text)
            self.assertEqual(what, "done", text)
            self.assertEqual(clicked, f"{BUTTONS.index(text)};", text)

    def test_continue_to_payment_off_the_payment_page_does_not_pause(self):
        # Samsung's Delivery-step 'Continue to payment' must not take the approval (the real final press would then
        # go through unpaused)
        for text in ("Continue to payment", "Pay securely", "Confirm"):
            (what, _label), clicked = self.click("/checkout/address/", text)
            self.assertEqual(what, "done", text)
            self.assertEqual(clicked, f"{BUTTONS.index(text)};", text)

    def test_payment_phase_flag_covers_an_unknown_payment_address(self):
        self.d.get(self.base + "/checkout/address/")
        engine = FakeEngine(payment_phase=True)
        got = self.guarded_click(engine, lambda: self.d.find_element(By.ID, f"b{BUTTONS.index('Pay securely')}").click())
        self.assertEqual(got[0], "paused")


@unittest.skipIf(kit.skip_browser(), "browser tests disabled")
class EveryFinalPressIsRecorded(_Browser):
    """Coordinator follow-up (R1-1 / C8): any click on a final control in a guarded run sets run_context['final_pressed']
    - also with the approval pause switched off - so bulk never retries that unit and no error says 'Nothing was
    ordered'. A non-final click, or a pause that was refused, records nothing."""

    def press(self, path, text, approval="1", approve=False):
        self.d.get(self.base + path)
        engine = FakeEngine()
        i = BUTTONS.index(text)
        out = {}

        def target():
            try:
                with mock.patch.dict(os.environ, {"AUTOMATION_REQUIRE_FINAL_APPROVAL": approval}), \
                        review_guard.guarded(engine):
                    self.d.find_element(By.ID, f"b{i}").click()
            except Exception as exc:  # noqa: BLE001
                out["error"] = exc
        t = threading.Thread(target=target, daemon=True)
        t.start()
        end = time.time() + 6
        while t.is_alive() and time.time() < end:
            if engine.state.get("final_pending"):
                (engine.approval_event if approve else engine.cancel_event).set()
                break
            time.sleep(0.05)
        t.join(8)
        return engine, self.d.find_element(By.ID, "log").text

    def test_final_press_with_approval_switched_off_is_recorded(self):
        engine, clicked = self.press("/checkout/address/", "Make Payment", approval="0")
        self.assertEqual(clicked, f"{BUTTONS.index('Make Payment')};")          # no pause: approval is off
        self.assertTrue(engine.run_context.get("final_pressed"))                # old code: nothing recorded
        engine, clicked = self.press("/checkout/payments/", "Pay securely", approval="0")
        self.assertTrue(engine.run_context.get("final_pressed"))

    def test_approved_final_press_is_recorded(self):
        engine, clicked = self.press("/checkout/address/", "Confirm & Pay", approve=True)
        self.assertEqual(clicked, f"{BUTTONS.index('Confirm & Pay')};")
        self.assertTrue(engine.run_context.get("final_pressed"))

    def test_non_final_click_or_a_refused_pause_records_nothing(self):
        engine, clicked = self.press("/checkout/address/", "Pay later", approval="0")
        self.assertEqual(clicked, f"{BUTTONS.index('Pay later')};")
        self.assertNotIn("final_pressed", engine.run_context)
        engine, clicked = self.press("/checkout/address/", "Make Payment", approve=False)    # stopped at the pause
        self.assertEqual(clicked, "")
        self.assertNotIn("final_pressed", engine.run_context)


# --- FA-4: the final-page address check on Apple and Samsung --------------------------------------------------------
TEST_STREET = {"label": "Test Street", "name": "Test Person", "house": "1 Test Street", "area": "Testpur West",
               "pincode": "110001"}
OTHER_FLAT = {"label": "Other flat", "name": "Test Person", "house": "Flat 9, Other Road", "area": "Testpur West",
              "pincode": "110001"}
OTHER_PIN = dict(TEST_STREET, label="Other PIN", pincode="110059")


@unittest.skipIf(kit.skip_browser(), "browser tests disabled")
class BrandFinalPageAddress(_Browser):
    def body(self, path):
        self.d.get(self.base + path)
        return self.d.execute_script("return document.body.innerText")

    def test_blocks_are_read_on_apple_and_samsung(self):
        # old code: no block at all on either page (Apple 'Delivers to:', Samsung '1. Contact Details')
        apple = review_guard.delivering_to_texts(self.body("/in/shop/checkout?_s=Review"))
        self.assertEqual(len(apple), 1, apple)
        self.assertIn("1 Test Street", apple[0])
        self.assertNotIn("Contact information", apple[0])
        samsung = review_guard.delivering_to_texts(self.body("/in/checkout/one?step=CHECKOUT_STEP_PAYMENT"))
        self.assertEqual(len(samsung), 1, samsung)
        self.assertIn("1 Test Street", samsung[0])
        self.assertNotIn("Delivery Options", samsung[0])

    def check(self, path, final_button_js):
        for chosen, stops in ((OTHER_FLAT, True), (OTHER_PIN, True), (TEST_STREET, False)):
            self.d.get(self.base + path)
            self.d.execute_script(final_button_js)
            engine = FakeEngine(delivery_address=chosen)
            what, info = self.guarded_click(engine, lambda: self.d.find_element(By.ID, "fx").click())
            if stops:
                self.assertEqual(what, "error", (chosen["label"], what, info))
                self.assertIn("The final page delivers to", str(info))
                self.assertIn(chosen["label"], str(info))
                self.assertEqual(self.d.execute_script("return window.placed || 0"), 0)
            else:
                self.assertEqual(what, "paused", (chosen["label"], what, info))   # the right address: approval asked

    def test_apple_review_page_to_another_address_stops(self):
        self.check("/in/shop/checkout?_s=Review",
                   "const b = document.createElement('button'); b.id = 'fx'; b.textContent = 'Continue to Net Banking "
                   "Payment'; b.onclick = () => { window.placed = 1; }; document.body.appendChild(b);")

    def test_samsung_payment_step_to_another_address_stops(self):
        self.check("/in/checkout/one?step=CHECKOUT_STEP_PAYMENT",
                   "const b = document.createElement('button'); b.id = 'fx'; b.textContent = 'Place Order'; "
                   "b.onclick = () => { window.placed = 1; }; document.body.appendChild(b);")


if __name__ == "__main__":
    unittest.main()
