"""18 Dec 2026 (UI-change resilience phase 1): before_giving_up on replica pages of that day's 10 incidents, in one
headless Chrome against a local http.server (pages in tests_data/checkout_states/: SYNTHETIC, hand-written with made-up
names, addresses, products and amounts; only the functional words and controls of each incident page are kept).
No store is contacted, nothing is paid. Every 'must not press' control on a page writes a
sessionStorage flag when pressed, and each test asserts the flag stayed empty."""
import http.server, os, sys, threading, unittest
from pathlib import Path
from unittest import mock
ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT)); sys.path.insert(0, str(ROOT / "automation"))
import tests_support  # noqa: F401,E402
import page_model, heal, checkout_states as cs  # noqa: E402

PAGES = ROOT / "tests_data" / "checkout_states"
ROUTES = {  # address on the local server -> replica page (addresses mimic the stores' real paths)
    "/checkout/p/p-limit/itemselect": "amz_itemselect_limit.html",
    "/checkout/p/p-addon/itemselect": "amz_itemselect_addon.html",
    "/checkout/p/p-addon/pay": "amz_pay.html",
    "/checkout/p/p-dead/pay": "amz_pay.html",
    "/checkout/p/p-dead/billing": "amz_dead.html",
    "/checkout/p/p-prime/spc": "amz_prime.html",
    "/checkout/p/p-addr/address": "amz_chooser.html",
    "/checkout/p/p-final/spc": "amz_final_tick.html",
    "/fk/location": "fk_location.html",
    "/payments/refusal": "fk_refusal.html",
    "/payments/retry": "fk_retry.html",
    "/checkout/cart/grey": "jm_grey.html",
    "/checkout/cart/empty": "jm_empty.html",
}


class _Handler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):  # noqa: N802
        name = ROUTES.get(self.path.split("?", 1)[0])
        if not name:
            self.send_response(404); self.end_headers(); return
        body = (PAGES / name).read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *a, **k):
        pass


class Eng:
    def __init__(self): self.logs = []
    def log(self, m, level="INFO"): self.logs.append((level, m))
    def raise_if_cancelled(self): pass


@unittest.skipIf(os.environ.get("SKIP_BROWSER_TESTS"), "browser tests disabled")
class CheckoutStatesReplicaTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from selenium import webdriver
        cls.srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()
        cls.base = f"http://127.0.0.1:{cls.srv.server_address[1]}"
        o = webdriver.ChromeOptions(); o.add_argument("--headless=new"); o.add_argument("--window-size=1300,900")
        cls.d = webdriver.Chrome(options=o)
        # the replicas are served from 127.0.0.1: treat it as the store's host (page names come from the paths + words)
        cls.on_store = mock.patch.object(page_model, "on_store", lambda store, url: True)
        cls.on_store.start()

    @classmethod
    def tearDownClass(cls):
        cls.on_store.stop()
        cls.d.quit(); cls.srv.shutdown(); cls.srv.server_close()

    def setUp(self):
        self.d.get(self.base + "/fk/location")
        self.d.execute_script("sessionStorage.clear()")
        self.eng = Eng()
        # a reload is never a move of this module (JioMart: it re-blanks the cart)
        self.no_reload = mock.patch.object(self.d, "refresh", side_effect=AssertionError("must not reload"))
        self.no_reload.start()
        self.short = mock.patch.object(cs, "_sleep", lambda s: __import__("time").sleep(min(s, 0.6)))
        self.short.start()

    def tearDown(self):
        self.no_reload.stop(); self.short.stop()

    def open(self, path):
        self.d.get(self.base + path)

    def flag(self, name):
        return self.d.execute_script(f"return sessionStorage.getItem('{name}')")

    # I1 / CLIENT_FLOWS #7 (123500_amazon_failure_p1_s.png)
    def test_itemselect_purchase_limit_is_reported_with_the_limit(self):
        self.open("/checkout/p/p-limit/itemselect")
        with self.assertRaises(RuntimeError) as cm:
            cs.before_giving_up(self.d, self.eng, "Amazon", "reach_payment")
        self.assertIn("purchase limit", str(cm.exception))
        self.assertIn("Amazon allows at most 1 per order", str(cm.exception))  # read from the '- 1 +' stepper
        for f in ("cont", "del", "plus", "removed"):
            self.assertIsNone(self.flag(f), f)

    # I1 / CLIENT_FLOWS #11 (1243_amz_p8_s.png): no note -> Amazon's Continue, once
    def test_itemselect_without_note_presses_continue_once(self):
        self.open("/checkout/p/p-addon/itemselect")
        self.assertTrue(cs.before_giving_up(self.d, self.eng, "Amazon", "reach_payment"))
        self.assertTrue(self.d.current_url.endswith("/checkout/p/p-addon/pay"))
        self.assertEqual(self.flag("cont"), "1"); self.assertIsNone(self.flag("removed"))

    # I3 / CLIENT_FLOWS #10 (124108_amazon_failure_p7.png): back to the checkout, nothing pressed
    def test_dead_page_reopens_the_checkout_once(self):
        self.open("/checkout/p/p-dead/pay"); self.open("/checkout/p/p-dead/billing")
        self.assertEqual(page_model.where_am_i(self.d, "Amazon")["page"], "amazon_dead_page")
        self.assertTrue(cs.before_giving_up(self.d, self.eng, "Amazon", "reach_final"))
        self.assertTrue(self.d.current_url.endswith("/checkout/p/p-dead/pay"))
        self.assertIsNone(self.flag("home"))
        self.open("/checkout/p/p-dead/billing")  # a second dead page in the same run: report, no second reopen
        with self.assertRaises(RuntimeError) as cm:
            cs.before_giving_up(self.d, self.eng, "Amazon", "reach_final")
        self.assertIn("not a functioning page' again", str(cm.exception))

    # I2 / CLIENT_FLOWS #9 (123846_amazon_failure_p5.png)
    def test_prime_upsell_declined_never_joined(self):
        self.open("/checkout/p/p-prime/spc")
        self.assertTrue(cs.before_giving_up(self.d, self.eng, "Amazon", "reach_payment"))
        self.assertEqual(self.flag("declined"), "1")
        self.assertIsNone(self.flag("joined")); self.assertIsNone(self.flag("paid"))

    # I5 / CLIENT_FLOWS #2 (1226_flipkart_screen_p1_small.png)
    def test_flipkart_refusal_reported_retry_never_pressed(self):
        self.open("/payments/refusal")
        with self.assertRaises(RuntimeError) as cm:
            cs.before_giving_up(self.d, self.eng, "Flipkart", "after_pay")
        self.assertIn("Flipkart refused the order at payment", str(cm.exception))
        self.assertIn("out of stock or not deliverable to your address", str(cm.exception))
        self.assertIsNone(self.flag("retry"))

    # I6 / CLIENT_FLOWS #1 (1233_fk_after_otp_s.png)
    def test_flipkart_payment_retry_reports_the_bank_words(self):
        self.open("/payments/retry")
        with self.assertRaises(RuntimeError) as cm:
            cs.before_giving_up(self.d, self.eng, "Flipkart", "after_pay")
        self.assertIn("Payment not completed", str(cm.exception))
        self.assertIn("You have insufficient balance to complete this payment.", str(cm.exception))
        self.assertIsNone(self.flag("paid")); self.assertIsNone(self.flag("qr"))

    # I7 / CLIENT_FLOWS #14-15 (125558_jiomart_failure_p1.png): wait, never reload
    def test_jiomart_grey_cart_is_waited_for_without_reload(self):
        self.open("/checkout/cart/grey?ms=2500")
        self.assertEqual(page_model.where_am_i(self.d, "JioMart")["page"], "jiomart_cart_loading")
        with mock.patch.object(cs, "JIOMART_GREY_WAIT", 12):
            self.assertTrue(cs.before_giving_up(self.d, self.eng, "JioMart", "reach_checkout"))
        self.assertEqual(page_model.where_am_i(self.d, "JioMart")["page"], "cart")
        self.assertIsNone(self.flag("checkout"))  # the wait itself presses nothing

    # I8 / CLIENT_FLOWS #16 (134445_jiomart_failure_p1.png)
    def test_jiomart_emptied_cart_is_reported(self):
        self.open("/checkout/cart/empty")
        with self.assertRaises(RuntimeError) as cm:
            cs.before_giving_up(self.d, self.eng, "JioMart", "reach_checkout")
        self.assertIn("JioMart emptied the cart after 'Proceed to checkout'", str(cm.exception))
        self.assertIsNone(self.flag("shop")); self.assertIsNone(self.flag("deal"))

    # I9: the 13:19 regression (Amazon's address chooser closed as a 'location' pop-up) cannot recur
    def test_address_chooser_is_never_closed(self):
        self.open("/checkout/p/p-addr/address")
        for store in ("amazon", "Flipkart", ""):
            self.assertEqual(heal.dismiss_overlays(self.d, self.eng, store), [], store)
        self.assertEqual(heal.amazon_checkout_interruptions(self.d, self.eng), "")
        self.assertFalse(cs.before_giving_up(self.d, self.eng, "Amazon", "reach_payment"))
        self.assertTrue(self.d.execute_script("return !!document.getElementById('ch')"))
        for f in ("loc", "notnow", "closed", "deliver"):
            self.assertIsNone(self.flag(f), f)
        self.open("/fk/location")  # control: a real location pop-up on Flipkart is still declined (never allowed)
        self.assertEqual(heal.dismiss_overlays(self.d, self.eng, "Flipkart"), ["location"])
        self.assertEqual(self.flag("fkdeclined"), "1"); self.assertIsNone(self.flag("fkallowed"))

    # I10 / CLIENT_FLOWS #20 (1326_amz_final_s.png): unknown unticked box next to Pay -> stop, never tick
    def test_unknown_checkbox_next_to_pay_stops(self):
        self.open("/checkout/p/p-final/spc")
        with self.assertRaises(RuntimeError) as cm:
            cs.before_giving_up(self.d, self.eng, "Amazon", "reach_final")
        self.assertIn("Important message", str(cm.exception)); self.assertIn("never ticks", str(cm.exception))
        self.assertFalse(self.d.execute_script("return document.getElementById('imp').checked"))
        self.assertIsNone(self.flag("paid"))


if __name__ == "__main__":
    unittest.main()
