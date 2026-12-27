"""18 Dec 2026 safety fixes (docs/CLIENT_FLOWS_SEEN_2026-12-18.md). Mocks only: no store, no browser, no order.

#17 (P0): an order with no chosen delivery address is refused before anything starts; at the final step the page's
          delivering-to text must match the chosen address, else the run stops before Pay.
#12 (P1): Stop takes effect between start-up steps (browser launch, cart check, each cart removal, product page).
"""
import os
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock
from unittest.mock import MagicMock

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent / "automation"))
import tests_support  # noqa: F401,E402
import delivery_addresses as da  # noqa: E402
import review_guard  # noqa: E402
import unified_automation as ua  # noqa: E402

TESTAPURI = {"name": "Testraj Singh", "mobile": "9000000001", "house": "Second Floor, AB-12C, Village Samplepur",
             "area": "Samplepur Road, Testapuri", "landmark": "", "city": "New Delhi", "state": "Delhi",
             "pincode": "110001", "type": "Work", "label": "Testapuri office"}


class AddressBook(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.env = mock.patch.dict(os.environ, {"SALEFOX_ADDRESSES": str(Path(self.tmp.name) / "a.json")})
        self.env.start()

    def tearDown(self):
        self.env.stop()
        self.tmp.cleanup()


class NoAddressRefusedTests(AddressBook):
    BASE = {"product_name": "Apple iPhone 17", "payment_method": "cod", "quantity": 1, "account": 1}

    def test_refused_when_the_book_has_addresses_and_none_is_chosen(self):
        da.save(TESTAPURI)
        for store in ("flipkart", "amazon", "jiomart", "reliance"):
            with self.subTest(store=store), self.assertRaises(ua.CheckoutRequestError) as ctx:
                ua.validate_checkout_request(ua.ENGINES[store], store, {**self.BASE,
                                             "payment_method": "upi" if store == "reliance" else "cod"})
            self.assertEqual(str(ctx.exception), "Choose a delivery address in the order window; nothing was started.")
            self.assertEqual(ctx.exception.status, 400)

    def test_chosen_address_still_starts(self):
        aid = da.save(TESTAPURI)["id"]
        req = ua.validate_checkout_request(ua.ENGINES["flipkart"], "flipkart", {**self.BASE, "address_id": aid})
        self.assertEqual(req["delivery_address"]["pincode"], "110001")

    def test_empty_address_book_keeps_the_old_behaviour(self):
        req = ua.validate_checkout_request(ua.ENGINES["flipkart"], "flipkart", dict(self.BASE))
        self.assertIsNone(req["delivery_address"])

    def test_single_and_bulk_routes_refuse_without_starting(self):
        from app import app
        da.save(TESTAPURI)
        c = app.test_client()
        h = {"X-SaleFox-Token": os.environ["SALEFOX_API_TOKEN"]}
        engine = ua.ENGINES["flipkart"]
        with engine.lock:
            engine.state["status"] = "idle"
        engine.bulk = None
        with mock.patch.object(ua.threading, "Thread") as thread, mock.patch.object(ua, "begin_run") as begin:
            single = c.post("/api/automation/flipkart/start", json=dict(self.BASE), headers=h)
            bulk = c.post("/api/automation/flipkart/bulk/start", headers=h, json={
                "product_name": "Apple iPhone 17", "payment_method": "cod", "total_units": 2, "units_per_order": 1,
                "accounts": [1, 2], "confirm_bulk": True, "confirm_total_units": "2", "pause_seconds": 0,
                "fill_mode": True, "tries_per_profile": 2})
            thread.assert_not_called()
            begin.assert_not_called()
        for r in (single, bulk):
            self.assertEqual(r.status_code, 400, r.get_json())
            self.assertEqual(r.get_json()["error"], "Choose a delivery address in the order window; nothing was started.")
        self.assertIsNone(engine.bulk)


class FinalStepAddressTests(unittest.TestCase):
    def setUp(self):  # the final step records what the store accepted: keep it out of the shared test file
        patcher = mock.patch("store_answers.record")
        patcher.start()
        self.addCleanup(patcher.stop)

    DEFAULT_PAGE = ("Review your order\nDelivering to Testraj\nAB-34,35,36, Sample Garden, NEW DELHI, DELHI, 110002, India\n"
                    "Change\nPayment method\nCash on Delivery\nOrder Total: ₹89,900\nPlace your order")
    CHOSEN_PAGE = ("Review your order\nDelivering to Testraj Singh\nSecond Floor, AB-12C, Village Samplepur, Samplepur Road, "
                   "Testapuri, NEW DELHI, DELHI, 110001, India\nChange\nPayment method\nOrder Total: ₹89,900\nPlace your order")

    def test_matcher_reads_the_delivering_to_block(self):
        msg = review_guard.address_mismatch(self.DEFAULT_PAGE, TESTAPURI)
        self.assertTrue(msg.startswith("The final page delivers to 'Testraj AB-34,35,36, Sample Garden"), msg)
        self.assertTrue(msg.endswith(", not the chosen 'Testapuri office'; nothing was paid."), msg)
        self.assertIsNone(review_guard.address_mismatch(self.CHOSEN_PAGE, TESTAPURI))
        # Flipkart wording, same address written differently on the store (16 Dec, profile 9)
        self.assertIsNone(review_guard.address_mismatch(
            "Deliver to: Example WORK\nSecond floor Samplepur road testapuri AB-12C, New Delhi - 110001\nPay ₹89,900", TESTAPURI))
        # Same PIN, another house: stop
        self.assertIsNotNone(review_guard.address_mismatch(
            "Delivery address\nRahul, C-4/12 Testapuri, New Delhi 110001\nPay Now", TESTAPURI))

    def test_matcher_never_stops_without_evidence(self):
        self.assertIsNone(review_guard.address_mismatch(self.DEFAULT_PAGE, None))  # nothing chosen
        self.assertIsNone(review_guard.address_mismatch("JioOnePay\nPay ₹89,900", TESTAPURI))  # no address on the page
        self.assertIsNone(review_guard.address_mismatch("Deliver to 110001\nPay ₹89,900", TESTAPURI))  # PIN-only header

    def _final(self, page_text, method="cod"):
        engine = MagicMock()
        engine.brand = "Amazon"
        engine.lock = threading.Lock()
        engine.state = {}
        engine.final_approved = False
        engine.cancel_event = threading.Event()
        engine.approval_event = threading.Event()
        engine.run_context = {"quantity": 1, "payment_method": method, "auto_approve_cod": True, "auto_approve_pay": True,
                              "delivery_address": {**TESTAPURI, "id": "A-1"}, "account": 5}

        def run(command, params):
            script = (params or {}).get("script", "")
            if script == review_guard._TOTAL_JS:
                return {"value": "₹89,900"}
            if "innerText" in script:
                return {"value": page_text}
            return {"value": "https://www.amazon.in/checkout/p/x/spc"}
        return engine, MagicMock(side_effect=run)

    def test_final_step_stops_on_the_default_address_before_pay(self):
        for method in ("cod", "upi", "cards"):
            engine, original = self._final(self.DEFAULT_PAGE, method)
            with self.subTest(method=method), self.assertRaises(RuntimeError) as ctx:
                review_guard._pause_for_approval(engine, MagicMock(), original, "Place your order")
            self.assertIn("not the chosen 'Testapuri office'; nothing was paid", str(ctx.exception))
            self.assertFalse(engine.final_approved)  # the Pay / Place order click never goes ahead
            self.assertIsNone(engine.state.get("final_pending"))

    def test_final_step_goes_on_when_the_page_delivers_to_the_chosen_address(self):
        engine, original = self._final(self.CHOSEN_PAGE)
        review_guard._pause_for_approval(engine, MagicMock(), original, "Place your order")
        self.assertTrue(engine.final_approved)


class StopDuringStartupTests(unittest.TestCase):
    URL = "https://www.reliancedigital.in/product/apple-iphone-17-p1"

    def engine(self):
        engine = MagicMock()
        engine.brand = "Reliance Digital"
        engine.lock = threading.Lock()
        engine.state = {}
        engine.run_context = {}
        engine.driver = None
        engine.cancel_event = threading.Event()
        engine.raise_if_cancelled = lambda: ua.AutomationEngine.raise_if_cancelled(engine)
        return engine

    def driver(self):
        d = MagicMock()
        d.title = "Cart | Reliance Digital"
        d.find_element.return_value.text = "my cart"
        return d

    def stopped_with(self, engine):
        engine.handle_pipeline_error.assert_called_once()
        return engine.handle_pipeline_error.call_args[0][0]

    def test_stop_while_the_browser_opens_closes_it_and_checks_no_cart(self):
        engine, d = self.engine(), self.driver()

        def launch(account, initial_url=None):
            engine.cancel_event.set()  # Stop pressed while Chrome was starting (12:46:11 vs 12:46:18)
            engine.driver = d
            return d
        engine.launch_browser.side_effect = launch
        with mock.patch.object(ua.time, "sleep"):
            ua.run_generic_store_pipeline(engine, "Reliance Digital", 5, "iPhone 17", self.URL, payment_method="upi")
        self.assertIsInstance(self.stopped_with(engine), ua.AutomationCancelled)
        d.get.assert_not_called()  # no cart check, no product page
        d.quit.assert_called_once()
        self.assertIsNone(engine.driver)

    def test_stop_during_cart_cleanup_removes_no_further_item(self):
        engine, d = self.engine(), self.driver()
        engine.launch_browser.return_value = d
        button = MagicMock()
        button.text = "Remove"
        button.is_displayed.return_value = True
        button.click.side_effect = lambda: engine.cancel_event.set()  # Stop pressed during the first removal
        d.find_elements.return_value = [button]
        with mock.patch.object(ua.time, "sleep"):
            ua.run_generic_store_pipeline(engine, "Reliance Digital", 5, "iPhone 17", self.URL, payment_method="upi")
        self.assertIsInstance(self.stopped_with(engine), ua.AutomationCancelled)
        self.assertEqual(button.click.call_count, 1)
        self.assertEqual([c.args[0] for c in d.get.call_args_list], ["https://www.reliancedigital.in/cart"])  # no product page

    def test_stop_after_launch_never_opens_the_product_page(self):
        engine, d = self.engine(), self.driver()
        engine.launch_browser.return_value = d
        with mock.patch.object(ua.time, "sleep", side_effect=lambda _s: engine.cancel_event.set()):
            ua.run_generic_store_pipeline(engine, "Amazon", 1, "iPhone 17", "https://www.amazon.in/dp/B0TEST", payment_method="cod")
        self.assertIsInstance(self.stopped_with(engine), ua.AutomationCancelled)
        d.get.assert_not_called()

    def test_amazon_cart_cleanup_stops_between_removals(self):
        engine = self.engine()
        row = MagicMock()
        control = MagicMock()
        control.is_displayed.return_value = True
        control.click.side_effect = lambda: engine.cancel_event.set()
        row.find_elements.return_value = [control]
        with mock.patch.object(ua, "_amazon_active_cart_items", return_value=[row]), mock.patch.object(ua.time, "sleep"), \
                self.assertRaises(ua.AutomationCancelled):
            ua._amazon_empty_active_cart(MagicMock(), engine)
        self.assertEqual(control.click.call_count, 1)

    def test_flipkart_and_croma_stop_right_after_launch(self):
        for name, run in (("flipkart", lambda e: ua.run_flipkart_pipeline(e, 1, "x", "https://www.flipkart.com/p/itm1")),
                          ("croma", lambda e: ua.run_croma_pipeline(e, 1, "x", "https://www.croma.com/p/1", 0, "upi"))):
            engine, d = self.engine(), self.driver()

            def launch(account, initial_url=None, engine=engine, d=d):
                engine.cancel_event.set()
                return d
            engine.launch_browser.side_effect = launch
            with self.subTest(store=name), mock.patch.object(ua.time, "sleep"):
                run(engine)
                self.assertIsInstance(self.stopped_with(engine), ua.AutomationCancelled)
                d.get.assert_not_called()
                d.quit.assert_called_once()

    def test_pause_ends_within_a_second_of_stop(self):
        engine = self.engine()
        threading.Timer(0.2, engine.cancel_event.set).start()
        started = time.monotonic()
        with self.assertRaises(ua.AutomationCancelled):
            ua._pause(engine, 10)
        self.assertLess(time.monotonic() - started, 1.0)

    def test_pause_without_stop_waits_the_full_time(self):
        engine = self.engine()
        with mock.patch.object(ua.time, "sleep") as sleep:
            ua._pause(engine, 2.5)
        self.assertAlmostEqual(sum(c.args[0] for c in sleep.call_args_list), 2.5)
        ua._pause(MagicMock(), 0)  # engines without the flag (test stand-ins): no-op


if __name__ == "__main__":
    unittest.main()
