"""24 Dec 2026 (owner-approved build #1): after the store's final button, UPI and Net Banking continue on the store's
own payment page (automation/payment_systems/brand_pay_pages.py, brand_payment._pay_method_after_order). Offline only:
- OPPO: tests_data/brand/oppo/payment_page.html = a SYNTHETIC hand-written payment page (the structure OppoPaymentPage
  reads, made-up values) + payment_replica.js (what the page does when pressed, REPLICA); the checkout is the synthetic
  signed-in checkout page;
- vivo: tests_data/brand/vivo/global/cashier.html + paytm_nb.html + paytm_card.html, SYNTHETIC hand-written REPLICAS
  (only the structure VivoCashier reads, made-up values);
- every replica control reacts only to a REAL (trusted) click and records what was typed, so the tests prove the real
  clicks, that nothing but the UPI ID is typed, and that the final store button is pressed only after approval.
Served from a local http.server to headless Chrome with every outside address blocked: no store is contacted, nothing is
paid. The UPI IDs here are made up."""
import functools
import http.server
import json
import os
import sys
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE)); sys.path.insert(0, str(HERE / "automation"))
import tests_support  # noqa: F401,E402
import test_brand_orders as tbo  # noqa: E402  (order log, request, engine helpers; sets the test orders log)
import review_guard  # noqa: E402
import unified_automation as ua  # noqa: E402
from brand_checkout import orders as brand_orders  # noqa: E402
from brand_checkout.oppo import OppoAdapter  # noqa: E402
from payment_systems import brand_pay_pages as bpp  # noqa: E402

OPPO_PAGES = HERE / "tests_data" / "brand" / "oppo"
VIVO_PAGES = HERE / "tests_data" / "brand" / "vivo"
FAKE_UPI = "testbuyer.qa@okaxis"          # made up (never a real person's UPI ID)
ORDER_NO = "TEST000123"                   # the synthetic payment page's order number (made up)
OPPO_ADDRESS = {"label": "Test office", "name": "Test Person", "mobile": "9000000010", "house": "Floor 2, Block T-1, Test Village",
                "area": "Testpur Road, Testnagar", "city": "New Delhi", "state": "Delhi", "pincode": "110001"}
# REPLICA: OPPO's 'Place order' creates the order and opens payment.oppo.com/in/payment?... (seen live 24 Dec 2026)
OPPO_PLACE_ORDER_JS = r"""document.addEventListener('click', ev => {
  if (!ev.target.closest('.footer-bar button')) return;
  sessionStorage.setItem('placed', String(+(sessionStorage.getItem('placed') || 0) + 1));
  setTimeout(() => { location.href = '/in/payment?ref=replica'; }, 150);
}, true);"""


class OppoHandler(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def translate_path(self, path):
        from urllib.parse import parse_qs, urlparse
        u = urlparse(path)
        if u.path.endswith("/store/checkout/onepage"):
            return str(OPPO_PAGES / (parse_qs(u.query).get("f", ["missing"])[0] + ".html"))
        if u.path == "/in/payment":
            return str(OPPO_PAGES / "payment_page.html")
        return super().translate_path(path)


class FakeEngine:
    def __init__(self):
        self.logs = []

    def log(self, m, level="INFO"):
        self.logs.append((level, m))

    def raise_if_cancelled(self):
        pass


def chrome():
    from selenium import webdriver
    o = webdriver.ChromeOptions()
    for a in ("--headless=new", "--window-size=1400,1000", "--host-resolver-rules=MAP * ~NOTFOUND , EXCLUDE 127.0.0.1"):
        o.add_argument(a)
    d = webdriver.Chrome(options=o)
    d.set_page_load_timeout(30)
    return d


def serve(handler_cls, directory):
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(handler_cls, directory=str(directory)))
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, f"http://127.0.0.1:{srv.server_address[1]}"


class BrowserCase(unittest.TestCase):
    PAGES = OPPO_PAGES
    HANDLER = OppoHandler

    @classmethod
    def setUpClass(cls):
        cls.srv, cls.base = serve(cls.HANDLER, cls.PAGES)
        cls.d = chrome()
        review_guard.install(cls.d)

    @classmethod
    def tearDownClass(cls):
        cls.d.quit()
        cls.srv.shutdown()

    def tearDown(self):
        handles = self.d.window_handles
        for h in handles[1:]:
            self.d.switch_to.window(h)
            self.d.close()
        self.d.switch_to.window(handles[0])
        self.d.switch_to.default_content()

    def ss(self, key):
        return self.d.execute_script("return sessionStorage.getItem(arguments[0])", key)

    def typed(self):
        return json.loads(self.ss("typed") or "[]")


# ----------------------------------------------------------------------------------------------------------------------
# OPPO payment page (synthetic markup + replica behaviour)
# ----------------------------------------------------------------------------------------------------------------------
@unittest.skipIf(os.environ.get("SKIP_BROWSER_TESTS"), "browser tests disabled")
class OppoPaymentPageTests(BrowserCase):
    def setUp(self):
        self.d.get(self.base + "/in/payment?ref=replica")
        self.d.execute_script("sessionStorage.clear()")
        self.page = bpp.OppoPaymentPage(self.d, FakeEngine(), "OPPO")
        self.page.wait_s = 5.0

    def test_recognised_with_its_order_number_and_total(self):
        self.assertTrue(bpp.OppoPaymentPage.recognise(self.d))
        self.assertFalse(bpp.VivoCashier.recognise(self.d))
        self.assertEqual(self.page.order_number(), ORDER_NO)
        self.assertEqual(self.page.amount(), "₹14,499")
        self.d.get(self.base + "/in/store/checkout/onepage?f=checkout_signed_in")
        self.assertFalse(bpp.OppoPaymentPage.recognise(self.d))   # the checkout is not the payment page

    def test_upi_types_only_the_given_upi_id_and_real_clicks_pay_now(self):
        info = self.page.pay_upi(FAKE_UPI)
        self.assertEqual(self.ss("pay"), f"UPI {FAKE_UPI}")         # 'Pay now' got the typed ID, no suggestion
        self.assertIsNone(self.ss("suggestion"))
        self.assertIsNone(self.ss("untrusted"))                    # every press was a real click
        self.assertEqual({k for k, _ in self.typed()}, {"username@bank"})   # nothing typed anywhere else
        self.assertEqual(self.typed()[-1], ["username@bank", FAKE_UPI])
        self.assertFalse(info["qr"])
        self.assertIn(f"sends the payment request to {FAKE_UPI}", info["detail"])
        self.assertIn("/upi_wait.html", info["url"])

    def test_upi_without_a_upi_id_is_refused_and_nothing_is_pressed(self):
        for bad in ("", "   "):
            with self.assertRaises(bpp.PaymentPageError) as ctx:
                self.page.pay_upi(bad)
            self.assertEqual(str(ctx.exception), "OPPO has no UPI QR - enter your UPI ID; OPPO sends the payment "
                                                 "request to that UPI app.")
        with self.assertRaises(bpp.PaymentPageError):
            self.page.pay_upi("not-a-upi-id")
        self.assertIsNone(self.ss("paynow"))
        self.assertEqual(self.typed(), [])

    def test_upi_id_refused_by_oppo_is_reported_in_its_words(self):
        self.d.execute_script("sessionStorage.setItem('refuse_vpa', '1')")
        with self.assertRaises(bpp.PaymentPageError) as ctx:
            self.page.pay_upi(FAKE_UPI)
        self.assertIn("Please enter a valid VPA", str(ctx.exception))

    def test_netbanking_featured_tile_then_pay_now(self):
        info = self.page.pay_netbanking("State Bank of India")
        self.assertEqual(info["bank_label"], "SBI")
        self.assertEqual(self.ss("pay"), "NB SBI")
        self.assertIn("/bank_login.html?bank=SBI", info["url"])
        self.assertIsNone(self.ss("untrusted"))
        self.assertEqual(self.typed(), [])                          # nothing typed for Net Banking
        self.assertEqual(self.d.execute_script("return [uid.value, pwd.value]"), ["", ""])

    def test_netbanking_from_the_additional_bank_list(self):
        info = self.page.pay_netbanking("Kotak Mahindra Bank")
        self.assertEqual(info["bank_label"], "Kotak Mahindra Bank")
        self.assertEqual(self.ss("pay"), "NB Kotak Mahindra Bank")
        self.assertIsNone(self.ss("untrusted"))

    def test_netbanking_retail_login_not_the_corporate_one(self):
        info = self.page.pay_netbanking("Punjab National Bank")
        self.assertEqual(info["bank_label"], "Punjab National Bank - Retail Banking")

    def test_bank_not_offered_lists_oppos_banks_and_presses_nothing(self):
        with self.assertRaises(bpp.PaymentPageError) as ctx:
            self.page.pay_netbanking("HDFC Bank")
        words = str(ctx.exception)
        self.assertIn("OPPO does not offer 'HDFC Bank' for Net Banking", words)
        for bank in ("ICICI Bank", "AXIS bank", "SBI", "Bank Of India", "Canara Bank", "Union Bank of India"):
            self.assertIn(bank, words)
        self.assertIn("No other bank was chosen", words)
        self.assertIsNone(self.ss("paynow"))


# ----------------------------------------------------------------------------------------------------------------------
# vivo cashier + Paytm pop-ups (synthetic hand-written replicas, made-up values)
# ----------------------------------------------------------------------------------------------------------------------
@unittest.skipIf(os.environ.get("SKIP_BROWSER_TESTS"), "browser tests disabled")
class VivoCashierTests(BrowserCase):
    PAGES = VIVO_PAGES
    HANDLER = http.server.SimpleHTTPRequestHandler

    @classmethod
    def setUpClass(cls):
        cls.HANDLER = type("Quiet", (http.server.SimpleHTTPRequestHandler,), {"log_message": lambda *a: None})
        super().setUpClass()

    def setUp(self):
        self.d.get(self.base + "/global/cashier.html?orderNo=V261224000001")
        self.d.execute_script("sessionStorage.clear()")
        self.page = bpp.VivoCashier(self.d, FakeEngine(), "Vivo")
        self.page.wait_s = 6.0

    def test_recognised_and_amount_read(self):
        self.assertTrue(bpp.VivoCashier.recognise(self.d))
        self.assertFalse(bpp.OppoPaymentPage.recognise(self.d))
        self.assertEqual(self.page.amount(), "₹12,999.00")

    def test_upi_reaches_paytms_qr_and_the_qr_capture_finds_it(self):
        info = self.page.pay_upi()
        self.assertTrue(info["qr"])
        self.assertEqual((self.ss("tile"), self.ss("paynow"), self.ss("untrusted"), self.ss("typed")),
                         ("upi", "1", None, None))
        import upi_watch
        self.assertTrue(upi_watch.capture_qr(self.d))
        self.assertIn("Scan with any UPI App", upi_watch.page_text(self.d))

    def test_netbanking_featured_bank_and_real_click_on_pay_securely(self):
        info = self.page.pay_netbanking("State Bank of India")
        self.assertEqual(info["bank_label"], "SBI")
        self.assertIn("/bank_login.html?bank=SBI", info["url"])     # the bank's new tab (switched to)
        self.assertEqual(self.ss("paysecure"), "SBI")
        self.assertIsNone(self.ss("untrusted"))                     # 'Pay Securely' ignores script clicks
        self.assertIsNone(self.ss("typed"))
        self.assertEqual(self.d.execute_script("return [uid.value, pwd.value]"), ["", ""])

    def test_netbanking_pre_ticked_hdfc_stays_ticked(self):
        info = self.page.pay_netbanking("HDFC Bank")
        self.assertEqual((info["bank_label"], self.ss("paysecure")), ("HDFC", "HDFC"))

    def test_netbanking_bank_from_see_all(self):
        info = self.page.pay_netbanking("Yes Bank")
        self.assertEqual((info["bank_label"], self.ss("paysecure")), ("Yes Bank", "Yes Bank"))

    def test_bank_not_offered_lists_paytms_banks_and_presses_nothing(self):
        with self.assertRaises(bpp.PaymentPageError) as ctx:
            self.page.pay_netbanking("Bank of Maharashtra")
        words = str(ctx.exception)
        for bank in ("HDFC", "SBI", "ICICI", "AXIS", "Kotak", "Canara", "PNB", "Yes Bank", "IndusInd Bank"):
            self.assertIn(bank, words)
        self.assertIsNone(self.ss("paysecure"))
        self.assertEqual(len(self.d.window_handles), 1)

    def test_a_script_click_would_not_have_worked(self):
        # the replica's controls ignore script clicks (as 'Pay Securely' did live): a script click changes nothing
        self.d.execute_script("[...document.querySelectorAll('.tile')].find(t => /UPI/.test(t.innerText)).click()")
        self.assertEqual(self.ss("untrusted"), "1")
        self.assertIsNone(self.ss("tile"))


# ----------------------------------------------------------------------------------------------------------------------
# OPPO end to end: synthetic checkout -> approval gate -> 'Place order' -> payment page
# ----------------------------------------------------------------------------------------------------------------------
@unittest.skipIf(os.environ.get("SKIP_BROWSER_TESTS"), "browser tests disabled")
class OppoOrdersEndToEnd(BrowserCase):
    def setUp(self):
        tbo.fresh_log()
        self.d.get(self.base + "/in/store/checkout/onepage?f=checkout_signed_in")
        self.d.execute_script("sessionStorage.clear()")
        self.patches = [mock.patch.object(OppoAdapter, "wait_s", 3.0),
                        mock.patch.object(bpp.PaymentPage, "wait_s", 6.0),
                        mock.patch.object(brand_orders.base, "run_checkout", side_effect=self.fake_checkout)]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in self.patches:
            p.stop()
        super().tearDown()

    def fake_checkout(self, adapter, url, address=None, between=None, **kw):
        """Product -> cart -> 'Check out' replaced by opening the synthetic signed-in checkout; the checkout steps are real."""
        self.d.get(self.base + "/in/store/checkout/onepage?f=checkout_signed_in")
        self.d.execute_script(OPPO_PLACE_ORDER_JS)
        steps = []
        for make in (adapter.sign_in_check, lambda: adapter.select_address(address or {}), adapter.final_review):
            r = make()
            steps.append(r.as_dict())
            if not r.ok:
                break
        last = steps[-1]
        return {"state": last["state"], "stopped_at": last["step"], "detail": last["detail"],
                "store_words": last["store_words"], "steps": steps}

    def run_order(self, background=False, **kw):
        engine = tbo.new_engine("Oppo")
        engine.launch_browser = lambda account, url=None: self.d   # engine.driver stays None: no watcher thread
        req = tbo.make_req(product_name="Test Phone X Alpha Blue 6+256 GB", product_url="https://www.oppo.com/in/product/test-phone-x",
                           delivery_address=OPPO_ADDRESS, **kw)
        self.assertTrue(ua.begin_run(engine, req))
        fn, args = ua.pipeline_call(engine, "oppo", req)
        if background:
            t = threading.Thread(target=fn, args=args, daemon=True)
            t.start()
            return engine, t
        fn(*args)
        return engine, None

    def test_upi_is_refused_before_place_order(self):
        # 24 Dec 2026 16:28 live: OPPO's payment page hides its UPI option; a UPI run must never press 'Place order'
        engine, _ = self.run_order(auto_approve_pay=True, upi_id=FAKE_UPI)
        self.assertIsNone(self.ss("placed"))
        row = tbo.rows()[-1]
        self.assertEqual(row["status"], "Failed", row)
        self.assertIn("does not offer UPI on its website", row["details"])
        self.assertIn("Nothing was ordered", row["details"])

    def test_netbanking_picks_the_bank_and_ends_at_the_bank_login(self):
        engine, _ = self.run_order(payment_method="netbanking", bank_name="ICICI Bank", auto_approve_pay=True)
        self.assertEqual(self.ss("placed"), "1")
        self.assertEqual(engine.state["status"], "awaiting_bank", engine.state["logs"][-8:])
        row = tbo.rows()[-1]
        self.assertEqual((row["card_last4"], row["order_id"]), ("NETBANKING", ORDER_NO), row)
        self.assertIn("ICICI Bank", row["details"])
        self.assertEqual(self.ss("pay"), "NB ICICI Bank")
        self.assertIn("/bank_login.html?bank=ICICI", self.d.current_url)
        self.assertEqual(self.typed(), [])
        self.assertIn("Net Banking: 'ICICI Bank' chosen", json.dumps(engine.state["logs"]))

    def test_bank_not_offered_fails_with_oppos_list_after_the_order_exists(self):
        engine, _ = self.run_order(payment_method="netbanking", bank_name="HDFC Bank", auto_approve_pay=True)
        self.assertEqual(self.ss("placed"), "1")
        self.assertIsNone(self.ss("paynow"))                                # no bank was paid with
        row = tbo.rows()[-1]
        self.assertEqual(row["status"], "Unpaid on store", row)  # 27 Dec 2026 (Phase B contract): order exists unpaid
        for words in ("it closes by itself", "does not offer 'HDFC Bank'", "ICICI Bank", "Bank Of India", "Kotak Mahindra Bank", ORDER_NO,
                      "exists unpaid", "My Orders", "Nothing was paid"):
            self.assertIn(words, row["details"])
        import bulk_runner
        self.assertFalse(bulk_runner.is_recoverable(row["details"]), row["details"])   # never a second order

    # --- card (24 Dec 2026, owner): the run's saved card into OPPO's own boxes, after approval only ----------------
    # made-up card (the published Visa test number), not flagged 'test' here so the real-card path runs
    CARD = {"label": "Owner Visa", "name": "TEST PERSON", "number": "4111111111111111", "expiry": "12/2030", "cvv": "",
            "last4": "1111"}

    def run_card(self, background=False, **kw):
        engine = tbo.new_engine("Oppo")
        engine.imported_cards = [dict(self.CARD)]
        engine.launch_browser = lambda account, url=None: self.d
        req = tbo.make_req(product_name="Test Phone X Alpha Blue 6+256 GB", product_url="https://www.oppo.com/in/product/test-phone-x",
                           delivery_address=OPPO_ADDRESS, payment_method="cards", card_cvv="321", **kw)
        self.assertTrue(ua.begin_run(engine, req))
        fn, args = ua.pipeline_call(engine, "oppo", req)
        if background:
            t = threading.Thread(target=fn, args=args, daemon=True)
            t.start()
            return engine, t
        fn(*args)
        return engine, None

    def test_card_filled_from_the_run_only_after_approval_then_the_bank_otp(self):
        engine, t = self.run_card(background=True)
        self.assertTrue(tbo.wait_for(lambda: engine.state["status"] in ("awaiting_confirmation", "error"), 60),
                        engine.state["logs"][-6:])
        self.assertIn("card ending 1111", engine.state["final_pending"]["label"])
        time.sleep(0.5)
        self.assertIsNone(self.ss("placed"))
        self.assertEqual(self.typed(), [])                                  # nothing typed before the approval
        engine.approval_event.set()
        t.join(120)
        self.assertEqual(self.ss("placed"), "1")
        self.assertEqual(engine.state["status"], "awaiting_bank", engine.state["logs"][-8:])
        row = tbo.rows()[-1]
        self.assertEqual((row["card_last4"], row["order_id"]), ("1111", ORDER_NO), row)
        self.assertIn("bank OTP", row["details"])
        self.assertIn("/bank_otp.html", self.d.current_url)
        self.assertEqual((self.ss("pay"), self.ss("untrusted")), ("CARD", None))   # 'Pay now' was a real click
        typed = dict(self.typed())
        self.assertEqual(set(typed), {" Card Number", " Name on Card", " Expiry Date ( MM / YY )",
                                      " CVV/CVC (3-4 digits)"})               # only the card boxes were typed in
        self.assertEqual(typed[" Card Number"].replace(" ", ""), "4111111111111111")
        self.assertEqual((typed[" Name on Card"], typed[" CVV/CVC (3-4 digits)"]), ("TEST PERSON", "321"))
        self.assertEqual(typed[" Expiry Date ( MM / YY )"].replace("/", ""), "1230")
        said = json.dumps(engine.state["logs"]) + json.dumps(row)
        self.assertNotIn("4111111111111111", said)
        # the CVV is never logged; digit boundaries so a random local port such as :53214 in a logged URL cannot match
        self.assertNotRegex(said, r"(?<!\d)321(?!\d)")
        self.assertFalse(engine.typing_lock.locked())

    def test_card_declined_is_reported_and_the_boxes_are_not_left_filled(self):
        self.d.execute_script("sessionStorage.setItem('card_declined', '1')")
        engine, _ = self.run_card(auto_approve_pay=True)
        row = tbo.rows()[-1]
        self.assertEqual(row["status"], "Unpaid on store", row)  # 27 Dec 2026 (Phase B contract): order exists unpaid
        self.assertIn("it closes by itself", row["details"])
        self.assertIn("did not take the payment (card ending 1111)", row["details"])
        self.assertIn("Payment failed", row["details"])
        self.assertIn("exists unpaid", row["details"])
        self.assertNotIn("4111111111111111", json.dumps(engine.state["logs"]) + json.dumps(row))

    def test_card_test_only_never_fills(self):
        self.run_card(rehearsal=True)
        self.assertIsNone(self.ss("placed"))
        self.assertEqual(self.typed(), [])
        self.assertEqual(tbo.rows()[-1]["status"], "Rehearsed")

    def test_test_only_stops_at_place_order_and_never_presses_it(self):
        for method, extra in (("netbanking", {"bank_name": "ICICI Bank"}),):
            with self.subTest(method=method):
                tbo.fresh_log()
                self.run_order(rehearsal=True, payment_method=method, **extra)
                self.assertIsNone(self.ss("placed"))
                self.assertIsNone(self.ss("paynow"))
                row = tbo.rows()[-1]
                self.assertEqual(row["status"], "Rehearsed", row)
                self.assertIn("Place order", row["details"])


# ----------------------------------------------------------------------------------------------------------------------
# UPI mode per store (owner, 24 Dec 2026) and the OPPO cart wait
# ----------------------------------------------------------------------------------------------------------------------
class UpiModeTests(unittest.TestCase):
    def test_modes(self):
        from payment_systems import PAYMENT_METHODS_BY_PLATFORM, UPI_MODE_BY_PLATFORM
        self.assertEqual(UPI_MODE_BY_PLATFORM["oppo"], "not_offered")   # 24 Dec 2026 16:28 live: OPPO hides its UPI
        for store in ("samsung", "vivo", "xiaomi", "flipkart", "amazon", "jiomart", "reliance", "croma"):
            self.assertEqual(UPI_MODE_BY_PLATFORM[store], "qr", store)
        self.assertEqual(set(UPI_MODE_BY_PLATFORM), set(PAYMENT_METHODS_BY_PLATFORM))

    def test_config_says_the_upi_mode(self):
        self.assertEqual(ua.ENGINES["oppo"].get_config()["upi_mode"], "not_offered")
        self.assertEqual(ua.ENGINES["samsung"].get_config()["upi_mode"], "qr")
        self.assertEqual(ua.ENGINES["reliance"].get_config()["upi_mode"], "qr")

    def test_server_refuses_oppo_upi_with_or_without_an_id(self):
        # 24 Dec 2026 16:28 live: OPPO's payment page hides its UPI option, so UPI is refused before anything is ordered
        engine = ua.ENGINES["oppo"]
        base = {"product_name": "Test Phone X", "payment_method": "upi", "product_url": "https://www.oppo.com/in/product/x"}
        for extra in ({}, {"upi_id": FAKE_UPI}):
            with self.assertRaises(ua.CheckoutRequestError) as ctx:
                ua.validate_checkout_request(engine, "oppo", {**base, **extra})
            self.assertIn("does not offer UPI on its website: pay by card or Net Banking. Nothing was ordered.",
                          str(ctx.exception))
        # a QR store keeps the UPI ID optional
        try:
            ua.validate_checkout_request(ua.ENGINES["samsung"], "samsung", {**base, "product_url":
                                         "https://www.samsung.com/in/smartphones/galaxy-s25/buy/"})
        except ua.CheckoutRequestError as exc:
            self.assertNotIn("UPI", str(exc))

    def test_processor_refuses_too(self):
        from payment_systems import handle_platform_payment
        with self.assertRaises(ValueError) as ctx:
            handle_platform_payment("oppo", driver=None, engine=None, product_name="x", payment_method="upi", upi_id="")
        self.assertIn("OPPO does not offer UPI on its website", str(ctx.exception))

    def test_payment_tests_page_shows_the_mode(self):
        import payment_tests
        m = payment_tests.derive_matrix([], upi_modes={"oppo": "upi_id_required", "samsung": "qr"})
        by = {p["key"]: p for p in m["platforms"]}
        self.assertEqual((by["oppo"]["upi_mode"], by["oppo"]["upi_mode_label"]), ("upi_id_required", "UPI: UPI ID required"))
        self.assertEqual(by["samsung"]["upi_mode_label"], "UPI: QR")
        self.assertEqual(by["vivo"]["upi_mode_label"], "")


class OppoCartWaitTests(unittest.TestCase):
    """24 Dec 2026 live: OPPO's cart page outlasted the page-load limit (TimeoutException) on 2 of 3 runs and loaded on a
    retry: the load timeout is waited out (polled), and the page is loaded once more if no cart is drawn."""
    CART = {"heading": "Your Cart(1)", "items": [{"title": "Test Phone X", "variant": "Alpha Blue | 6+256 GB",
                                                  "quantity": 1}], "empty": False, "summary": []}

    def adapter(self, get_effects, carts):
        d = mock.MagicMock()
        d.get.side_effect = get_effects
        a = OppoAdapter(d)
        a.wait_s = 0.4
        seq = iter(carts)
        a.cart = lambda: next(seq, carts[-1])
        a.close_cookie_banner = lambda: False
        return a, d

    def test_load_timeout_then_the_cart_draws(self):
        from selenium.common.exceptions import TimeoutException
        a, d = self.adapter([TimeoutException("page load"), None], [{}, {}, self.CART])
        r = a.open_cart()
        self.assertTrue(r.ok, r.as_dict())
        self.assertEqual(d.get.call_count, 1)

    def test_no_cart_after_the_wait_loads_once_more(self):
        from selenium.common.exceptions import TimeoutException
        a, d = self.adapter([TimeoutException("page load"), None], [{}])
        a.cart = lambda: self.CART if d.get.call_count >= 2 else {}     # drawn only after the second load
        r = a.open_cart()
        self.assertEqual(d.get.call_count, 2)
        self.assertTrue(r.ok, r.as_dict())

    def test_never_drawn_is_page_changed_and_other_errors_fail_at_once(self):
        from selenium.common.exceptions import TimeoutException, WebDriverException
        a, d = self.adapter([TimeoutException("x"), TimeoutException("x")], [{}])
        a.body_text = lambda: ""
        a.wait_s = 0.1
        self.assertEqual(a.open_cart().state, "PAGE_CHANGED")
        a, d = self.adapter([WebDriverException("net::ERR")], [{}])
        r = a.open_cart()
        self.assertEqual(r.state, "FAILED")
        self.assertEqual(d.get.call_count, 1)


if __name__ == "__main__":
    unittest.main()


class PaymentPageWaitTests(unittest.TestCase):
    """24 Dec 2026 12:32 live (Mi): the payment page opened but a slow Chrome answered current_url only after ~45 s,
    after the old 35-s wait had already given up ('payment page did not open')."""

    def test_wait_outlasts_a_slow_chrome(self):
        from payment_systems.brand_payment import BrandPaymentSystem
        self.assertGreaterEqual(BrandPaymentSystem.PAYMENT_PAGE_WAIT, 90)

    def test_wait_keeps_going_through_chrome_timeouts(self):
        from payment_systems.brand_payment import BrandPaymentSystem
        calls = {"n": 0}

        def url():
            calls["n"] += 1
            if calls["n"] < 4:
                raise TimeoutError("timeout: Timed out receiving message from renderer: 45.000")
            return "https://www.mi.com/in/buy/payment?id=1&bank=juspay_in"
        got = BrandPaymentSystem._wait(object.__new__(BrandPaymentSystem), url, 5, every=0.01)
        self.assertEqual(got, "https://www.mi.com/in/buy/payment?id=1&bank=juspay_in")


class SlowChromeWaitTests(unittest.TestCase):
    def test_waits_after_a_press_allow_a_slow_chrome(self):
        self.assertGreaterEqual(bpp.SLOW_PAGE_WAIT, 90)
        src = Path(bpp.__file__).read_text()
        self.assertNotIn("before_handles), 35)", src)


class AdapterLateLookTests(unittest.TestCase):
    """24 Dec 2026 live: a check that hung past the deadline came back blank; the adapters now look once more."""

    def _run(self, adapter_cls, method):
        a = object.__new__(adapter_cls)
        a.wait_s = 0.2
        calls = {"n": 0}

        def cond():
            calls["n"] += 1
            if calls["n"] == 1:
                time.sleep(5.3)      # the hung call: blank answer, no error
                return None
            return "cart"
        return getattr(a, method)(cond, timeout=0.2), calls["n"]

    def test_vivo_oppo_mi_look_again_after_a_hung_check(self):
        from brand_checkout.vivo import VivoAdapter
        from brand_checkout.oppo import OppoAdapter
        from brand_checkout.xiaomi import XiaomiAdapter
        for cls, m in ((VivoAdapter, "_wait"), (OppoAdapter, "wait_for"), (XiaomiAdapter, "_wait")):
            with self.subTest(cls.__name__):
                got, n = self._run(cls, m)
                self.assertEqual((got, n), ("cart", 2))

    def test_fast_blank_checks_do_not_look_again(self):
        from brand_checkout.vivo import VivoAdapter
        a = object.__new__(VivoAdapter); calls = {"n": 0}
        def cond():
            calls["n"] += 1
            return None
        t0 = time.time(); self.assertIsNone(a._wait(cond, timeout=0.3, step=0.1)); self.assertLess(time.time() - t0, 2)


class FrameClickScrollTests(unittest.TestCase):
    """24 Dec 2026 14:05 live (measured): centring inside Juspay's frame scrolled Mi's page and the click hit the row
    below; with the page at the top the same click hit 'NetBanking'."""

    def test_clicks_inside_a_frame_do_not_centre_the_store_page(self):
        import inspect
        src = inspect.getsource(bpp.real_click)
        self.assertIn("inFrame ? 'nearest' : 'center'", src)

    def test_juspay_frame_is_put_at_the_top_before_working_in_it(self):
        import inspect
        self.assertIn("scrollIntoView({block: 'start'})", inspect.getsource(bpp.MiJuspayPage.frame))


class CoveredCheckScrollTests(unittest.TestCase):
    def test_covered_check_does_not_centre_inside_a_frame(self):
        self.assertIn("window !== window.top ? 'nearest' : 'center'", bpp._ON_TOP_JS)
