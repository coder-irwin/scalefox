"""30 Dec 2026 client report (Windows, JioMart, a phone on 2 profiles): the cart held ONLY JioMart's red '1 item is out
of stock' box (no item list, no price summary, no Proceed button) and the run said 'The JioMart cart page did not finish
loading ... for 94 s (waited, reloaded, opened it from the header)'; the clean-up could not remove the out-of-stock
line either. The real detection / removal code runs here in headless Chrome (temporary profile) against hand-written
SYNTHETIC replicas served from 127.0.0.1 (tests_data/checkout_states/jm_oos_cart.html,
tests_data/marketplace_flows/jiomart/pdp_oos.html; made-up names, prices and PIN). No store is contacted."""
import http.server, os, sys, tempfile, threading, time, unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent
sys.path[:0] = [str(ROOT), str(ROOT / "automation")]
import tests_support  # noqa: F401,E402
import unified_automation as ua  # noqa: E402
import page_model, checkout_states as cs, outcomes, bulk_fill, bulk_runner  # noqa: E402

ROUTES = {"/cart/bag": ROOT / "tests_data" / "checkout_states" / "jm_oos_cart.html",
          "/p/sample-phone-13": ROOT / "tests_data" / "marketplace_flows" / "jiomart" / "pdp_oos.html"}
PHONE = "Sample Phone 13 128 GB, Midnight (Black)"
OTHER = "Demo Battery Pack 10000 mAh"


class _Handler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):  # noqa: N802
        page = ROUTES.get(self.path.split("?", 1)[0])
        if not page:
            self.send_response(404); self.end_headers(); return
        body = page.read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *a, **k):
        pass


class Eng:
    run_context: dict = {}
    driver_account = 1

    def __init__(self):
        self.logs = []

    def log(self, m, level="INFO"):
        self.logs.append((level, m))

    def raise_if_cancelled(self):
        pass


def assert_out_of_stock_outcome(tc, msg):
    tc.assertIn("Out of stock on JioMart for this delivery address (pincode 110001)", msg)
    tc.assertIn("Nothing was ordered", msg)
    tc.assertNotIn("did not finish loading", msg)
    tc.assertEqual(outcomes.classify(msg, "JioMart")["error_code"], "store_refused_stock")
    tc.assertTrue(bulk_fill.OUT_OF_STOCK.search(msg) and bulk_fill.UNAVAILABLE.search(msg))
    tc.assertFalse(bulk_fill.STORE_NOT_ANSWERING.search(msg))
    tc.assertTrue(bulk_runner.DEFINITIVE.search(msg))  # never retried on the same profile


@unittest.skipIf(os.environ.get("SKIP_BROWSER_TESTS"), "browser tests disabled")
class JioMartOutOfStockCart(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from selenium import webdriver
        cls.srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()
        cls.base = f"http://127.0.0.1:{cls.srv.server_address[1]}"
        o = webdriver.ChromeOptions()
        o.add_argument("--headless=new"); o.add_argument("--window-size=1300,1000")
        o.add_argument(f"--user-data-dir={tempfile.mkdtemp(prefix='jm_oos_profile_')}")
        cls.d = webdriver.Chrome(options=o)

    @classmethod
    def tearDownClass(cls):
        cls.d.quit(); cls.srv.shutdown(); cls.srv.server_close()

    def setUp(self):
        self.eng = Eng()
        self.d.get(self.base + "/cart/bag")
        self.d.execute_script("sessionStorage.clear()")
        for p in (mock.patch.object(ua, "delivery_pin", lambda *a, **k: "110001"),
                  mock.patch.object(self.d, "refresh", side_effect=AssertionError("an out-of-stock cart is never reloaded")),
                  mock.patch.object(ua, "JIOMART_HOME", self.base + "/never-opened")):
            p.start(); self.addCleanup(p.stop)

    def cart(self, query=""):
        url = self.base + "/cart/bag" + (("?" + query) if query else "")
        self.d.get(url)
        return url

    def flag(self, name):
        return self.d.execute_script("return sessionStorage.getItem(arguments[0]);", name)

    # --- reading the cart -------------------------------------------------------------------------------------
    def test_out_of_stock_only_cart_is_read_in_seconds_without_reload_or_header_route(self):
        for query in ("", "v=plain"):
            with self.subTest(query=query or "class names"):
                url = self.cart(query)
                t = time.monotonic()
                st = ua._jiomart_load_cart(self.d, self.eng, url)
                took = time.monotonic() - t
                self.assertEqual(st["status"], "empty")
                self.assertTrue(st.get("out_of_stock_only"))
                self.assertIn(PHONE, st["outOfStock"])
                self.assertEqual(st["routes"], ["waited on the cart page"])
                self.assertLess(took, 6)

    def test_confirm_in_cart_stops_with_out_of_stock_outcome(self):
        for query in ("", "v=plain"):
            with self.subTest(query=query or "class names"):
                url = self.cart(query)
                t = time.monotonic()
                with self.assertRaises(RuntimeError) as cm:
                    ua._jiomart_confirm_in_cart(self.d, self.eng, PHONE, self.base + "/p/sample-phone-13?s=instock", url)
                self.assertLess(time.monotonic() - t, 8)
                assert_out_of_stock_outcome(self, str(cm.exception))
                self.assertIn(PHONE, str(cm.exception))
                self.assertIsNone(self.flag("added"))  # 'Add to Cart' was not pressed again

    def test_mixed_cart_in_stock_item_is_ours_goes_on(self):
        url = self.cart(f"mixed=1&ok={PHONE}&oos={OTHER}")
        ua._jiomart_confirm_in_cart(self.d, self.eng, PHONE, self.base + "/p/sample-phone-13?s=instock", url)
        self.assertTrue(any(lvl == "SUCCESS" and "read from the cart's item list" in m for lvl, m in self.eng.logs))

    def test_mixed_cart_our_item_out_of_stock_is_reported(self):
        url = self.cart(f"mixed=1&ok={OTHER}&oos={PHONE}")
        with self.assertRaises(RuntimeError) as cm:
            ua._jiomart_confirm_in_cart(self.d, self.eng, PHONE, self.base + "/p/sample-phone-13?s=instock", url)
        assert_out_of_stock_outcome(self, str(cm.exception))
        self.assertNotIn("other item", str(cm.exception))

    def test_item_cards_drawn_just_after_the_red_box_still_win(self):
        self.cart(f"mixed=1&late=700&ok={PHONE}&oos={OTHER}")
        st = ua._jiomart_wait_cart(self.d, self.eng, 5)
        self.assertEqual(st["status"], "items")
        self.assertFalse(st.get("out_of_stock_only"))

    def test_bulk_cart_step_stops_at_once_on_out_of_stock_only_cart(self):
        self.cart()
        t = time.monotonic()
        with self.assertRaises(ua.JioMartOutOfStock) as cm:
            ua.continue_from_bulk_cart(self.d, self.eng, "JioMart")
        self.assertLess(time.monotonic() - t, 8)
        assert_out_of_stock_outcome(self, str(cm.exception))
        self.assertIsNone(self.flag("checkout"))

    # --- page model / decision table ----------------------------------------------------------------------------
    def test_page_model_names_the_out_of_stock_cart_not_loading(self):
        with mock.patch.object(page_model, "on_store", lambda store, url: True):
            self.cart()
            time.sleep(0.3)
            info = page_model.classify("JioMart", page_model.snapshot(self.d))
            self.assertEqual(info["page"], "jiomart_cart_out_of_stock")
            move = cs.decide("JioMart", "reach_checkout", info)
            self.assertTrue(move.startswith("report:Out of stock on JioMart"), move)
            self.assertNotIn("did not finish loading", move)
            self.cart(f"mixed=1&ok={PHONE}&oos={OTHER}")
            time.sleep(0.3)
            self.assertNotEqual(page_model.classify("JioMart", page_model.snapshot(self.d))["page"],
                                "jiomart_cart_out_of_stock")

    # --- clean-up: removing the out-of-stock line ------------------------------------------------------------
    def test_clean_up_removes_the_out_of_stock_line(self):
        for query in ("", "v=plain", "confirm=1"):
            with self.subTest(query=query or "class names"):
                self.cart(query)
                self.d.execute_script("sessionStorage.clear()")
                removed = ua._jiomart_clear_out_of_stock(self.d, self.eng)
                self.assertEqual(removed, [PHONE])
                self.assertEqual(self.flag("oosRemoved"), "1")
                self.assertIsNone(self.flag("cancelled"))
                self.assertIsNone(self.flag("addaddr"))
                self.assertIsNone(self.flag("carousel"))
                self.assertEqual(ua._jiomart_wait_cart(self.d, self.eng, 3)["status"], "empty")
                self.assertFalse(ua._jiomart_cart_state(self.d)["outOfStock"])

    def test_clean_up_leaves_in_stock_lines_to_the_minus_stepper(self):
        self.cart(f"mixed=1&ok={OTHER}&oos={PHONE}")
        self.assertEqual(ua._jiomart_clear_out_of_stock(self.d, self.eng), [PHONE])
        self.assertEqual(len(ua._jiomart_cart_state(self.d)["items"]), 1)

    def test_refused_removal_says_so(self):
        self.cart("stuck=1")
        with mock.patch.object(ua, "JIOMART_OOS_REMOVE_WAIT", 1.5):
            with self.assertRaises(RuntimeError) as cm:
                ua._jiomart_clear_out_of_stock(self.d, self.eng)
        msg = str(cm.exception)
        self.assertIn(f"Could not remove the out-of-stock item '{PHONE}' from the JioMart cart", msg)
        self.assertNotIn("did not finish loading", msg)
        self.assertFalse(bulk_fill.STORE_NOT_ANSWERING.search(msg))
        self.assertEqual(self.flag("xPressed"), "2")

    # --- product page ---------------------------------------------------------------------------------------
    def test_product_page_out_of_stock_is_seen_without_the_15_s_wait(self):
        for s, said in (("notify", "Out of Stock"), ("notifyonly", "Notify Me")):
            with self.subTest(s=s):
                self.d.get(self.base + f"/p/sample-phone-13?s={s}&late=400")
                t = time.monotonic()
                info = ua._jiomart_wait_product(self.d, ua.JIOMART_PDP_WAIT)
                self.assertLess(time.monotonic() - t, 4)
                self.assertEqual(info.get("oos"), said)
                self.assertFalse(info.get("addEnabled"))
                assert_out_of_stock_outcome(self, ua._jiomart_oos_message(self.eng, [PHONE], info["oos"]))

    def test_product_page_in_stock_is_not_out_of_stock(self):
        self.d.get(self.base + "/p/sample-phone-13?s=instock")
        info = ua._jiomart_wait_product(self.d, 5)
        self.assertTrue(info.get("addEnabled"))
        self.assertFalse(info.get("oos"))


class OutOfStockMessage(unittest.TestCase):
    def test_message_without_pin(self):
        with mock.patch.object(ua, "delivery_pin", lambda *a, **k: ""):
            msg = ua._jiomart_oos_message(Eng(), [PHONE])
        self.assertTrue(msg.startswith(f"Out of stock on JioMart for this delivery address: {PHONE}."), msg)
        self.assertEqual(outcomes.classify(msg, "JioMart")["error_code"], "store_refused_stock")

    def test_old_cart_down_message_is_still_store_not_answering(self):
        msg = ua._jiomart_cart_down_message({"status": "blank", "waited": 94, "routes": ["waited on the cart page"]})
        self.assertTrue(bulk_fill.STORE_NOT_ANSWERING.search(msg))
        self.assertFalse(bulk_fill.OUT_OF_STOCK.search(msg))


if __name__ == "__main__":
    unittest.main()
