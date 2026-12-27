"""16 Dec 2026 (by eye): Flipkart and Amazon create the order at the QR step. When the QR expires, fails or Stop is
pressed, the watcher must read that order's ID from My Orders (second tab) and put it on the row as 'Payment pending',
so an unpaid order is never invisible. Croma creates no order at the QR, so nothing is read there. Nothing is contacted."""
import sys, threading, time, unittest
from pathlib import Path
from threading import Lock
from unittest import mock
sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent / "automation"))
import tests_support  # noqa: F401,E402
import upi_watch  # noqa: E402


class _Switch:
    def __init__(self, d): self.d = d
    def new_window(self, kind): self.d.tabs.append(kind)
    def window(self, h): self.d.switched.append(h)
    def default_content(self): pass


class _Driver:
    current_window_handle = "main"
    window_handles = ["main"]
    current_url = "https://www.amazon.in/pay"
    def __init__(self):
        self.tabs, self.switched, self.closed = [], [], 0
        self.switch_to = _Switch(self)
    def close(self): self.closed += 1


class _Engine:
    def __init__(self, brand):
        self.brand = brand; self.lock = Lock(); self.cancel_event = threading.Event(); self.logs = []
        self.run_context = {"recorded_at": "2026-12-16 16:59:00", "product_name": "vivo T4 Lite 5G"}
        self.state = {"upi": {"kind": "upi", "since": time.time() - 700, "state": "waiting"}}
    def log(self, msg, level="INFO"): self.logs.append((level, msg))


class _System:
    def __init__(self, oid): self.oid = oid
    def _latest_order_id(self, driver, product): return self.oid


class OrderBeforePaymentTests(unittest.TestCase):
    def test_expired_amazon_qr_records_the_unpaid_order(self):
        engine, driver = _Engine("Amazon"), _Driver()
        updates = []
        with mock.patch("payment_systems.get_payment_system", return_value=_System("404-8968455-1093915")), \
                mock.patch("order_log.update_order", side_effect=lambda r, s, c: updates.append((s, c))):
            upi_watch._watch(engine, driver, threading.Event(), deadline=time.time() - 1)
        self.assertEqual(driver.tabs, ["tab"]); self.assertEqual(driver.closed, 1); self.assertEqual(driver.switched, ["main"])
        self.assertEqual(engine.state["upi"]["order_id"], "404-8968455-1093915")
        store, changes = updates[-1]
        self.assertEqual(changes["order_id"], "404-8968455-1093915")
        self.assertEqual(changes["status"], "Payment pending")
        self.assertIn("unpaid", changes["details"])
        self.assertNotIn("No order was placed", changes["details"])

    def test_order_id_is_read_when_the_qr_first_shows_and_survives_a_closed_chrome_at_stop(self):
        # 17:38 live: Stop closes the Chrome before the end-of-watch read; the ID must already be on the row
        engine, driver = _Engine("Flipkart"), _Driver()
        driver.current_url = "https://www.flipkart.com/payments?token=PN1"  # the Flipkart QR page
        updates, reads = [], {"n": 0}

        class _Sys:
            def _latest_order_id(self, d, product):
                reads["n"] += 1
                if reads["n"] > 1:
                    raise RuntimeError("HTTPConnectionPool(host='localhost', port=58753): Max retries exceeded")
                return "OD339427549999999900"

        stop = threading.Event()
        seen = {"png": 0}

        def capture(d):
            seen["png"] += 1
            if seen["png"] == 2:
                engine.cancel_event.set()  # Stop pressed after the QR was shown once
            return b"qr-bytes"

        with mock.patch("payment_systems.get_payment_system", return_value=_Sys()), \
                mock.patch.object(upi_watch, "capture_qr", side_effect=capture), \
                mock.patch.object(upi_watch, "page_text", return_value="Scan QR and Pay"), \
                mock.patch.object(upi_watch, "POLL_SECONDS", 0), \
                mock.patch("order_log.update_order", side_effect=lambda r, s, c: updates.append((s, c))):
            upi_watch._watch(engine, driver, stop, deadline=time.time() + 600)
        self.assertEqual(updates[0][1], {"order_id": "OD339427549999999900"})  # written at QR time
        self.assertEqual(engine.state["upi"]["order_id"], "OD339427549999999900")
        self.assertEqual(updates[-1][1]["order_id"], "OD339427549999999900")  # still there at Stop
        self.assertIn("unpaid", updates[-1][1]["details"])
        self.assertTrue(any("created order OD339427549999999900" in m for _, m in engine.logs))

    def test_croma_reads_nothing_and_says_no_order(self):
        engine, driver = _Engine("Croma"), _Driver()
        updates = []
        with mock.patch("payment_systems.get_payment_system") as gps, \
                mock.patch("order_log.update_order", side_effect=lambda r, s, c: updates.append((s, c))):
            upi_watch._watch(engine, driver, threading.Event(), deadline=time.time() - 1)
        gps.assert_not_called(); self.assertEqual(driver.tabs, [])
        self.assertNotIn("order_id", updates[-1][1]); self.assertEqual(updates[-1][1]["status"], "Not placed")
        self.assertIn("No order was placed", updates[-1][1]["details"])


if __name__ == "__main__":
    unittest.main()


class BankGatewayHostTests(unittest.TestCase):
    def test_bank_gateway_page_still_allows_the_read(self):
        # 16 Dec 2026 19:11 (Flow 4): on net banking the window is already on HDFC's site when the watch starts
        d = _Driver(); d.current_url = "https://merchant.now.hdfc.bank.in/epi-ui/?uniqueKey=PAYUFLIPKART_x"
        with mock.patch("payment_systems.get_payment_system", return_value=_System("OD339428300000000100")), \
                mock.patch("order_log.read_orders", return_value=[]):
            self.assertEqual(upi_watch._order_before_payment(_Engine("Flipkart"), d), "OD339428300000000100")

    def test_an_order_id_another_row_already_has_is_not_this_runs(self):
        # 17 Dec 2026 04:50 (bug #66): the newest order on My Orders was the earlier unpaid UPI order
        d = _Driver(); d.current_url = "https://www.amazon.in/checkout/p/duplicateOrder"
        other = [{"recorded_at": "2026-12-17 04:37:48", "order_id": "407-7527275-6642741"}]
        with mock.patch("payment_systems.get_payment_system", return_value=_System("407-7527275-6642741")), \
                mock.patch("order_log.read_orders", return_value=other):
            self.assertEqual(upi_watch._order_before_payment(_Engine("Amazon"), d), "")
        mine = [{"recorded_at": "2026-12-16 16:59:00", "order_id": "407-7527275-6642741"}]  # my own row: fine
        with mock.patch("payment_systems.get_payment_system", return_value=_System("407-7527275-6642741")), \
                mock.patch("order_log.read_orders", return_value=mine):
            self.assertEqual(upi_watch._order_before_payment(_Engine("Amazon"), d), "407-7527275-6642741")

    def test_local_replica_is_never_read(self):
        for url in ("http://127.0.0.1:8765/bank.html", "http://localhost:5099/acs.html", ""):
            d = _Driver(); d.current_url = url
            with mock.patch("payment_systems.get_payment_system") as gps:
                self.assertEqual(upi_watch._order_before_payment(_Engine("Flipkart"), d), "")
            gps.assert_not_called()
