"""Edge-case review fixes in automation/payment_systems/brand_payment.py and brand_checkout/{orders,service}.py.

FA-7 (R3 P0-5): Apple's card path reached the review page without Apple's review checks (item, quantity, total vs bag,
     GSTIN, delivery PIN) - replica pages tests_data/brand/apple, headless Chrome, ports 7050-7099; plus the saved CVV
     drawn as dots in Apple's text CVV box.
R4 F6:  a failure right after the order-creating press (OPPO's after_final click) now sets the unpaid signal.
R4 F11: the save-card untick inside a card form fails CLOSED when the form cannot be read.
R4 F12: Mi COD after the press: MiWAF / no confirmation = an order may exist unpaid (signal set).
R4 F13: the store payment page asking for another amount than the approved one stops before any card is typed.
FC:     a Test-only run tells the adapter (req['rehearsal']) so vivo / OPPO / Mi never save a new address on the store.
Fakes are used where only one branch is under test; nothing is paid anywhere."""
import http.server
import sys
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE)); sys.path.insert(0, str(HERE / "automation"))
sys.path.insert(0, str(HERE / "tests_data" / "marketplace_flows"))
import tests_support  # noqa: F401,E402
import replica_kit as kit  # noqa: E402
import review_guard  # noqa: E402
from brand_checkout import base, orders as brand_orders, service  # noqa: E402
from payment_systems import brand_payment as bp  # noqa: E402

BAND = (7050, 7100)
APPLE = HERE / "tests_data" / "brand" / "apple"


def engine(**ctx):
    logs = []
    return SimpleNamespace(run_context={"account": 1, "quantity": 1, **ctx}, state={}, lock=threading.Lock(),
                           brand="Store", logs=logs, log=lambda m, lvl="INFO": logs.append((lvl, m)),
                           raise_if_cancelled=lambda: None, final_approved=False)


# --- F6 ---------------------------------------------------------------------------------------------------------
class FailureAfterTheOrderCreatingPress(unittest.TestCase):
    def run_after_order(self, submit, after_final):
        system = bp.BrandPaymentSystem("oppo", "OPPO")
        e = engine(bank_name="HDFC Bank")
        adapter = SimpleNamespace(checkout=lambda: {"total": "₹1,000"}, select_payment=None)
        hooks = SimpleNamespace(select_on_checkout=False, after_final=after_final)
        driver = SimpleNamespace(current_url="https://www.oppo.com/in/store/checkout/onepage")
        with mock.patch.object(system, "_submit", side_effect=submit), \
                mock.patch.object(system, "_note_total", return_value="₹1,000"):
            with self.assertRaises(Exception) as ctx:
                system._pay_method_after_order(driver, e, adapter, hooks, "Phone", "netbanking")
        self.assertNotIsInstance(ctx.exception, AttributeError)
        return e, ctx.exception

    def test_error_in_after_final_sets_the_unpaid_signal(self):
        def pressed(driver, e, hooks, label):
            e.run_context["final_pressed"] = "Place order"   # what _press_final records
            return "Place order"

        def after_final(e):
            raise RuntimeError("element click intercepted")
        e, _exc = self.run_after_order(pressed, after_final)
        # old code: after_final ran outside the try -> plain failure, no unpaid signal (retried with approval off)
        self.assertEqual(e.run_context.get("unpaid_store_order"), {"order_id": "", "store": "oppo"})

    def test_failure_before_the_press_never_sets_it(self):
        def gate_refused(driver, e, hooks, label):
            raise RuntimeError("OPPO: the final button was not approved; nothing was pressed or ordered.")
        e, _exc = self.run_after_order(gate_refused, lambda e: None)
        self.assertNotIn("unpaid_store_order", e.run_context)


# --- F11 --------------------------------------------------------------------------------------------------------
class SaveCardUntickFailsClosed(unittest.TestCase):
    def test_scan_error_stops_the_pay(self):
        driver = mock.Mock()
        driver.execute_script.side_effect = RuntimeError("no such frame")
        with self.assertRaises(RuntimeError) as ctx:                   # old code: returned [] and Pay was pressed
            bp.untick_save_card_in_form(driver, None, "Mi")
        self.assertIn("never saves a card", str(ctx.exception))

    def test_read_back_error_stops_the_pay(self):
        box = mock.Mock()
        box.is_displayed.return_value = True
        driver = mock.Mock()
        driver.execute_script.side_effect = [[(box, "Save this card")], RuntimeError("stale element reference")]
        with mock.patch.object(bp.time, "sleep"), self.assertRaises(RuntimeError):   # old code: counted as unticked
            bp.untick_save_card_in_form(driver, None, "Mi")
        box.click.assert_called_once()


# --- F12 --------------------------------------------------------------------------------------------------------
class MiCodAfterThePress(unittest.TestCase):
    def run_cod(self, blocked="", confirmed=(False, None)):
        system = bp.BrandPaymentSystem("xiaomi", "Mi")
        e = engine()
        adapter = SimpleNamespace(select_payment=lambda m: base.StepResult("select_payment", base.OK, "COD chosen"))
        hooks = SimpleNamespace(blocked=lambda: blocked)
        with mock.patch.object(system, "_note_total", return_value="₹999"), \
                mock.patch.object(system, "_submit", return_value="Pay now"), \
                mock.patch.object(system, "watch_order_confirmation", return_value=confirmed):
            with self.assertRaises(RuntimeError) as ctx:
                system._pay_cod_on_page(SimpleNamespace(), e, adapter, hooks, "Phone")
        return e, str(ctx.exception)

    def test_miwaf_after_the_press_is_an_order_that_may_exist(self):
        e, msg = self.run_cod(blocked="Mi's security check (MiWAF) answered instead of its page")
        self.assertIn("MiWAF", msg)
        self.assertIn("an order may exist unpaid", msg)
        self.assertEqual(e.run_context.get("unpaid_store_order", {}).get("store"), "xiaomi")

    def test_no_confirmation_is_an_order_that_may_exist(self):
        e, msg = self.run_cod()
        self.assertIn("an order may exist unpaid", msg)
        self.assertNotIn("Nothing was ordered", msg)
        self.assertEqual(e.run_context.get("unpaid_store_order", {}).get("store"), "xiaomi")


# --- F13 --------------------------------------------------------------------------------------------------------
class PaymentPageAmountMustBeTheApprovedOne(unittest.TestCase):
    def run_card_page(self, page_amount, total="₹999", final_total=None):
        system = bp.BrandPaymentSystem("xiaomi", "Mi")
        e = engine(**({"final_total": final_total} if final_total else {}))
        page = mock.Mock()
        page.order_number.return_value = "MI123456"
        page.amount.return_value = page_amount
        page.card_form.side_effect = AssertionError("card form reached")
        card = {"number": "4111111111111111", "expiry": "12/30", "cvv": "123", "name": "TEST"}
        with self.assertRaises(Exception) as ctx:
            system._pay_card_on_page(SimpleNamespace(switch_to=mock.Mock()), e, SimpleNamespace(host="mi"), page, card,
                                     "1111", "Phone", "MI123456", total)
        return e, page, str(ctx.exception)

    def test_other_amount_stops_before_the_card_is_typed(self):
        e, page, msg = self.run_card_page("₹1,049")
        self.assertIn("asks for ₹1,049 but ₹999 was approved", msg)   # old code: went on to type the card
        page.card_form.assert_not_called()
        self.assertEqual(e.run_context["unpaid_store_order"]["order_id"], "MI123456")

    def test_the_approved_total_wins_over_the_checkout_reading(self):
        _e, page, msg = self.run_card_page("₹999", total="₹999", final_total=1049.0)
        self.assertIn("asks for ₹999 but ₹1,049 was approved", msg)
        page.card_form.assert_not_called()

    def test_same_amount_goes_on_to_the_card_form(self):
        _e, page, msg = self.run_card_page("₹999.00")
        page.card_form.assert_called_once()
        self.assertIn("card form reached", msg)


# --- FC: Test only never saves a new address on the store ----------------------------------------------------------
class TestOnlyTellsTheAdapter(unittest.TestCase):
    def test_order_pipeline_passes_rehearsal_to_the_adapter(self):
        seen = []

        class Recorder(base.BrandAdapter):
            key, name, guest_checkout = "vivo", "vivo", False

            def __init__(self, driver, log=None, request=None):
                seen.append(dict(request or {}))
                super().__init__(driver, log or (lambda *a: None), request or {})

        import unified_automation as ua
        for rehearsal in (True, False):
            e = ua.AutomationEngine("Vivo", "https://shop.vivo.com/in/", "vivo_profiles")
            e.launch_browser = lambda *a, **k: mock.Mock()
            e.run_context = {"account": 1}
            req = {"account": 1, "quantity": 1, "product_name": "Phone", "product_url": "https://shop.vivo.com/in/p/1",
                   "payment_method": "upi", "delivery_address": {"pincode": "110001", "house": "Flat 1"},
                   "rehearsal": rehearsal}
            with mock.patch.object(base, "adapter_for", return_value=Recorder), \
                    mock.patch.object(base, "run_checkout", return_value={"state": base.NEEDS_ACCOUNT, "steps": []}), \
                    mock.patch.object(e, "handle_pipeline_error"):
                brand_orders.run_order(e, "vivo", req)
            self.assertIs(seen[-1].get("rehearsal"), rehearsal)        # old code: no 'rehearsal' key at all

    def test_test_checkout_passes_rehearsal_unless_it_may_place_the_order(self):
        seen = []

        class Recorder(base.BrandAdapter):
            key, name, guest_checkout = "vivo", "vivo", False

            def __init__(self, driver, log=None, request=None):
                seen.append(dict(request or {}))
                super().__init__(driver, log or (lambda *a: None), request or {})
        done = threading.Event()
        with mock.patch.object(base, "adapter_for", return_value=Recorder), \
                mock.patch.object(base, "run_checkout", side_effect=lambda *a, **k: done.set() or
                                  {"state": base.NEEDS_ACCOUNT, "steps": []}), \
                mock.patch.object(service, "_record"):
            service.start_test("vivo", 1, "https://shop.vivo.com/in/p/1", launch=lambda *a: mock.Mock())
            self.assertTrue(done.wait(20))
        for _ in range(100):
            if (service._runs.get("vivo") or {}).get("state") != "running":
                break
            threading.Event().wait(0.05)
        self.assertIs(seen[-1].get("rehearsal"), True)


# --- FA-7: Apple card path runs the review-page checks --------------------------------------------------------------
# REPLICA: 'Review Your Order' on the card page opens the review page (the synthetic review_3 page's body); its final
# button only records a press (nothing after it exists here)
TO_REVIEW_JS = r"""document.querySelector('[data-autom=continue-button-review]').addEventListener('click', ev => {
  ev.preventDefault(); ev.stopPropagation();
  fetch('/review_3_netbanking_sbi.html').then(r => r.text()).then(h => {
    const doc = new DOMParser().parseFromString(h, 'text/html'); document.body.innerHTML = doc.body.innerHTML;
    const b = document.querySelector('[data-autom=continue-button-placeOrder]');
    b.addEventListener('click', () => { window.placed = (window.placed || 0) + 1; }); }); }, true);"""


class _Quiet(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *a):
        pass


@unittest.skipIf(kit.skip_browser(), "browser tests disabled")
class AppleCardReviewChecks(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.srv, cls.base = kit.start_server(APPLE, handler=_Quiet, band=BAND)
        cls.d = kit.chrome(band=BAND)
        review_guard.install(cls.d)

    @classmethod
    def tearDownClass(cls):
        cls.d.quit()
        cls.srv.shutdown()

    def submit(self, qty):
        from brand_checkout.apple import AppleAdapter
        import unified_automation as ua
        self.d.get(f"{self.base}/pay_5_card.html")
        self.d.execute_script(TO_REVIEW_JS)
        a = AppleAdapter(self.d, lambda *x: None)
        a.wait_s = a.step_wait_s = 4
        a._title, a._bag_total, a._ship_pin, a._qty = "Test Phone X 128GB White", "₹12999.00", "110001", qty
        e = ua.AutomationEngine("Apple", "https://www.apple.com/in/", "apple_profiles")
        e.run_context = {"account": 1, "quantity": qty, "rehearsal": True, "payment_method": "cards"}
        system = bp.BrandPaymentSystem("apple", "Apple")
        hooks = bp._AppleHooks(a)
        try:
            with review_guard.guarded(e):
                system._submit(self.d, e, hooks, "card ending 1111")
        except Exception as exc:  # noqa: BLE001
            return e, exc
        return e, None

    def test_quantity_mismatch_on_the_review_page_stops_before_the_gate(self):
        e, exc = self.submit(qty=2)                                # Apple's review page shows 1
        self.assertIsInstance(exc, RuntimeError, exc)              # old code: reached the gate (Test only: 'Rehearsed')
        self.assertIn("review page does not match", str(exc))
        self.assertIn("quantity", str(exc))
        self.assertIsNone(e.state.get("final_pending"))
        self.assertEqual(self.d.execute_script("return window.placed || 0"), 0)
        self.assertFalse(self.d.execute_script(
            "return document.querySelector('[data-autom=terms-and-conditions-geoSpecificTerms-checkbox]').checked"))

    def test_matching_review_page_reaches_the_gate_and_stops_there(self):
        e, exc = self.submit(qty=1)
        self.assertEqual(type(exc).__name__, "AutomationCancelled", exc)   # Test only: stopped at the gate
        self.assertEqual(self.d.execute_script("return window.placed || 0"), 0)

    def test_saved_cvv_in_apples_text_box_is_drawn_as_dots(self):
        from brand_checkout.apple import AppleAdapter
        import unified_automation as ua
        self.d.get(f"{self.base}/pay_5_card.html")
        a = AppleAdapter(self.d, lambda *x: None)
        e = ua.AutomationEngine("Apple", "https://www.apple.com/in/", "apple_profiles")
        e.run_context = {"account": 1}
        card = {"number": "4111111111111111", "expiry": "12/30", "cvv": "123", "name": "TEST CARD"}   # public test number
        bp.BrandPaymentSystem("apple", "Apple")._enter_card(self.d, e, a, card, "1111")
        cvv = "input[data-autom=security-code-input]"
        self.assertEqual(self.d.execute_script(f"return document.querySelector('{cvv}').value"), "123")
        self.assertEqual(self.d.execute_script(f"return document.querySelector('{cvv}').style.webkitTextSecurity"), "disc")


if __name__ == "__main__":
    unittest.main()
