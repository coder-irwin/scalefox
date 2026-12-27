"""27 Dec 2026 (edge-case review R4-F4 and the watch half of R4-F1): vivo / OPPO / Mi create the order when their final
button is pressed, and the UPI / bank watch only starts after that press. Before the fix, a watch that ended unpaid with
no order number read said "Not placed ... No order was placed." although the store held an unpaid order, never set
run_context['unpaid_store_order'], and the bank-wait-expired sentence in upi.detail (which bulk stores and reads) carried
no unpaid words, so bulk_fill could retry the SAME profile ("timed out" is recoverable) and place a second order.

Now: the row says 'Unpaid on store', the detail and upi.detail say "An unpaid order may exist on <store>; check ... My
Orders" (the agreed unpaid wording bulk_fill.UNPAID_LEFT / bulk_runner.BRAND_FINAL recognise), the run context carries
unpaid_store_order, and vivo's cashier address order number (orderNo=...) is read. Fake engine / driver: nothing is
contacted, no Chrome."""
import sys
import threading
import time
import unittest
from pathlib import Path
from threading import Lock
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE)); sys.path.insert(0, str(HERE / "automation"))
import tests_support  # noqa: F401,E402
import upi_watch  # noqa: E402
import bulk_fill  # noqa: E402
import bulk_runner  # noqa: E402


class _Driver:
    current_window_handle = "main"
    window_handles = ["main"]

    def __init__(self, url="http://127.0.0.1/bank/otp.html"):
        self.current_url = url
        self.tabs = []


class _Engine:
    def __init__(self, brand, kind="bank"):
        self.brand = brand
        self.lock = Lock()
        self.cancel_event = threading.Event()
        self.logs = []
        self.run_context = {"recorded_at": "2026-12-27 10:00:00", "product_name": "Test Phone"}
        self.state = {"upi": {"kind": kind, "since": time.time() - 700, "state": "waiting", "order_id": ""}}

    def log(self, msg, level="INFO"):
        self.logs.append((level, msg))


def run_expired(engine, driver, start_url=""):
    updates = []
    with mock.patch("order_log.update_order", side_effect=lambda r, s, c: updates.append((s, c))), \
            mock.patch("payment_systems.get_payment_system") as gps:
        upi_watch._watch(engine, driver, threading.Event(), deadline=time.time() - 1, start_url=start_url)
    gps.assert_not_called()          # no My Orders tab is opened for these stores
    return updates


class BrandWatchEndsUnpaid(unittest.TestCase):
    def test_vivo_bank_wait_expired_without_order_number_is_an_unpaid_store_order(self):
        engine, driver = _Engine("Vivo"), _Driver()
        updates = run_expired(engine, driver)
        store, changes = updates[-1]
        self.assertEqual(changes["status"], "Unpaid on store", changes)
        self.assertNotIn("No order was placed", changes["details"])
        self.assertIn("An unpaid order may exist on Vivo; check Vivo's My Orders", changes["details"])
        self.assertEqual(engine.run_context["unpaid_store_order"], {"order_id": "", "store": "vivo"})
        detail = engine.state["upi"]["detail"]          # what bulk_runner stores as the item's FAILED detail
        self.assertIn("the bank page has timed out", detail)
        self.assertIn("An unpaid order may exist on Vivo", detail)
        self.assertTrue(bulk_fill.UNPAID_LEFT.search(detail))      # bulk never retries this profile
        self.assertTrue(bulk_runner.brand_final(detail))
        self.assertNotIn("No order was placed", engine.state["notification"]["reason"])
        self.assertEqual(engine.state["notification"]["unpaid_store_order"]["store"], "vivo")

    def test_vivo_cashier_order_number_is_read_from_the_handed_over_address(self):
        engine = _Engine("Vivo", kind="upi")
        driver = _Driver("https://securegw.paytm.in/theia/processTransaction")
        with mock.patch.object(upi_watch, "_note_order_at_qr"):
            updates = run_expired(engine, driver, start_url="https://shop.vivo.com/in/global/cashier.html?orderNo=V261227000042")
        self.assertEqual(engine.state["upi"]["order_id"], "V261227000042")
        self.assertEqual(updates[-1][1]["order_id"], "V261227000042")
        self.assertEqual(updates[-1][1]["status"], "Unpaid on store")
        self.assertEqual(engine.run_context["unpaid_store_order"], {"order_id": "V261227000042", "store": "vivo"})

    def test_vivo_order_number_in_the_current_address_at_the_end(self):
        engine = _Engine("Vivo")
        updates = run_expired(engine, _Driver("https://shop.vivo.com/in/global/cashier.html?x=1&orderNo=V261227000043"))
        self.assertEqual(updates[-1][1]["order_id"], "V261227000043")

    def test_oppo_failed_with_order_number_says_unpaid_on_store(self):
        engine = _Engine("OPPO")
        engine.state["upi"]["order_id"] = "OPPO1234567"
        updates = []
        with mock.patch("order_log.update_order", side_effect=lambda r, s, c: updates.append((s, c))):
            upi_watch._finish(engine, "failed", "", "Payment not completed: the bank says 'Transaction declined'. Nothing "
                                                    "was paid.")
        changes = updates[-1][1]
        self.assertEqual(changes["status"], "Unpaid on store")
        self.assertEqual(changes["order_id"], "OPPO1234567")
        self.assertIn("an unpaid order may exist on OPPO", changes["details"])
        self.assertEqual(engine.run_context["unpaid_store_order"], {"order_id": "OPPO1234567", "store": "oppo"})
        self.assertTrue(bulk_fill.UNPAID_LEFT.search(engine.state["upi"]["detail"]))

    def test_mi_stop_keeps_awaiting_but_never_says_no_order(self):
        engine = _Engine("Xiaomi", kind="upi")
        updates = []
        with mock.patch("order_log.update_order", side_effect=lambda r, s, c: updates.append((s, c))):
            upi_watch._finish(engine, "stopped", "", "Stopped watching the UPI payment.")
        self.assertEqual(len(updates), 1)
        self.assertNotIn("status", updates[0][1])                # the row keeps 'Awaiting'
        self.assertIn("An unpaid order may exist on Xiaomi", updates[0][1]["details"])
        self.assertEqual(engine.run_context["unpaid_store_order"]["store"], "xiaomi")

    def test_paid_is_unchanged(self):
        engine = _Engine("Vivo")
        updates = []
        with mock.patch("order_log.update_order", side_effect=lambda r, s, c: updates.append((s, c))):
            upi_watch._finish(engine, "paid", "V261227000044", "Payment received.")
        self.assertEqual(updates[-1][1]["status"], "Confirmed")
        self.assertNotIn("unpaid_store_order", engine.run_context)

    def test_marketplace_without_order_is_unchanged(self):
        engine = _Engine("Croma", kind="upi")
        updates = run_expired(engine, _Driver("https://www.croma.com/pay"))
        self.assertEqual(updates[-1][1]["status"], "Not placed")
        self.assertIn("No order was placed", updates[-1][1]["details"])
        self.assertNotIn("unpaid_store_order", engine.run_context)


if __name__ == "__main__":
    unittest.main()
