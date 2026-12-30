"""31 Dec 2026, client report on v1.0.9 (Windows, JioMart, 2 profiles): 'Could not remove the out-of-stock item ...
(JioMart shows no remove control on it)'. Seen live the same night: JioMart's red '1 item is out of stock' box has ONE
control, the header button <button class="cart__removeAllButton" aria-label="Remove all"> OUTSIDE the item rows (the
v1.0.9 code only looked inside the rows). The real detection / removal code runs here in headless Chrome against a
replica of the live markup (tests_data/checkout_states/jm_oos_cart_live.html; made-up names). No store is contacted."""
import http.server, os, sys, tempfile, threading, time, unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent
sys.path[:0] = [str(ROOT), str(ROOT / "automation")]
import tests_support  # noqa: F401,E402
import unified_automation as ua  # noqa: E402
import bulk_fill  # noqa: E402

PAGE = ROOT / "tests_data" / "checkout_states" / "jm_oos_cart_live.html"
PHONE = "Sample Phone 13 128 GB, Midnight (Black)"
KETTLE = "Sample Kettle 1.5 L"


class _Handler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):  # noqa: N802
        if self.path.split("?", 1)[0] != "/cart/bag":
            self.send_response(404); self.end_headers(); return
        body = PAGE.read_bytes()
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


@unittest.skipIf(os.environ.get("SKIP_BROWSER_TESTS"), "browser tests disabled")
class JioMartRemoveAll(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from selenium import webdriver
        cls.srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()
        cls.base = f"http://127.0.0.1:{cls.srv.server_address[1]}"
        o = webdriver.ChromeOptions()
        o.add_argument("--headless=new"); o.add_argument("--window-size=1300,1000")
        o.add_argument(f"--user-data-dir={tempfile.mkdtemp(prefix='jm_removeall_profile_')}")
        cls.d = webdriver.Chrome(options=o)

    @classmethod
    def tearDownClass(cls):
        cls.d.quit(); cls.srv.shutdown(); cls.srv.server_close()

    def setUp(self):
        self.eng = Eng()
        self.d.get(self.base + "/cart/bag")
        self.d.execute_script("sessionStorage.clear()")
        p = mock.patch.object(ua, "delivery_pin", lambda *a, **k: "110001")
        p.start(); self.addCleanup(p.stop)

    def cart(self, query=""):
        self.d.get(self.base + "/cart/bag" + (("?" + query) if query else ""))
        time.sleep(0.2)

    def flag(self, name):
        return self.d.execute_script("return sessionStorage.getItem(arguments[0]);", name)

    def test_remove_all_is_found_although_it_is_outside_the_rows(self):
        self.cart()
        info = ua._jiomart_oos_rows(self.d)
        self.assertEqual(info["count"], 1)
        self.assertEqual(info["names"], [PHONE])
        self.assertTrue(info.get("all"))
        self.assertIsNotNone(info.get("control"))

    def test_clean_up_presses_remove_all_and_waits_for_jiomart(self):
        for query in ("", "busy=4000", "mixed=1"):
            with self.subTest(query=query or "plain"):
                self.cart(query)
                self.d.execute_script("sessionStorage.clear()")
                removed = ua._jiomart_clear_out_of_stock(self.d, self.eng)
                self.assertEqual(removed, [PHONE])
                self.assertEqual(self.flag("removeAllPressed"), "1")  # pressed once, not again while busy
                self.assertEqual(self.flag("oosRemoved"), PHONE)
                self.assertEqual(ua._jiomart_oos_rows(self.d)["count"], 0)
                self.assertTrue(any("'Remove all'" in m for _, m in self.eng.logs))

    def test_two_lines_go_with_one_press(self):
        self.cart("two=1")
        self.assertEqual(ua._jiomart_clear_out_of_stock(self.d, self.eng), [PHONE, KETTLE])
        self.assertEqual(self.flag("removeAllPressed"), "1")

    def test_in_stock_line_is_kept(self):
        self.cart("mixed=1")
        ua._jiomart_clear_out_of_stock(self.d, self.eng)
        self.assertEqual(len(ua._jiomart_cart_state(self.d)["items"]), 1)

    def test_refused_remove_all_says_so_after_two_presses(self):
        self.cart("stuck=1")
        with mock.patch.object(ua, "JIOMART_OOS_REMOVE_WAIT", 1.5):
            with self.assertRaises(RuntimeError) as cm:
                ua._jiomart_clear_out_of_stock(self.d, self.eng)
        msg = str(cm.exception)
        self.assertIn(f"Could not remove the out-of-stock item '{PHONE}' from the JioMart cart", msg)
        self.assertIn("Nothing was ordered", msg)
        self.assertNotIn("no remove control", msg)
        self.assertFalse(bulk_fill.STORE_NOT_ANSWERING.search(msg))
        self.assertEqual(self.flag("removeAllPressed"), "2")

    def test_cart_reader_sees_the_live_box_as_out_of_stock_only(self):
        self.cart()
        st = ua._jiomart_cart_state(self.d)
        self.assertIn(PHONE, st["outOfStock"])
        self.assertFalse(st["items"])


if __name__ == "__main__":
    unittest.main()
