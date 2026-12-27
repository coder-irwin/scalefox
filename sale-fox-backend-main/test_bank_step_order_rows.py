"""17 Dec 2026 10:26 (live client order, Flipkart card): the store lists a card order on My Orders before the bank OTP is
typed, and the dashboard said 'Confirmed' for an unpaid order. While a bank payment waits, the Orders row must say
'Payment pending' / 'Awaiting bank OTP' (never 'Confirmed'), and the hourly tracking must map the stores' unpaid-card
wording to the right status. No store is contacted: a fake run_order and fixed My Orders card texts."""
import os, sys, threading, time, unittest
import tempfile
from pathlib import Path
from unittest import mock

import tests_support

HERE = Path(__file__).resolve().parent
TEST_DATA = Path(tempfile.mkdtemp(prefix="salefox_bank_step_order_rows_"))  # scratch outside the repo (TMPDIR); data/ is git-ignored and missing in a fresh checkout
sys.path.insert(0, str(HERE)); sys.path.insert(0, str(HERE / "automation"))
import bulk_runner  # noqa: E402
import order_log  # noqa: E402
import order_tracking as ot  # noqa: E402
from unified_automation import ENGINES  # noqa: E402

TEST_LOG = TEST_DATA / "test_bank_step_orders.csv"


class BulkBankStepRowTests(unittest.TestCase):
    def setUp(self):
        os.environ["AUTOMATION_ORDERS_LOG"] = str(TEST_LOG)
        tests_support.reset_order_store(TEST_LOG)
        self.engine = ENGINES["flipkart"]
        self.engine.state["upi"] = None

    def tearDown(self):
        self.engine.state["upi"] = None
        self.engine.run_context = {}
        tests_support.reset_order_store(TEST_LOG)

    def runner(self, result, hold=0.3):
        """The order ends at the bank step (as finish_flow does: row 'Awaiting bank login', watcher kind 'bank');
        `hold` seconds later the 'watcher' reports the result."""
        def run(engine, brand_key, req, tag):
            row = order_log.append_order({"store": engine.brand, "status": "Awaiting bank login", "product_name": "Phone",
                                          "status_title": "Payment Gateway Awaiting Bank OTP", "batch": tag})
            engine.run_context = {"recorded_at": row["recorded_at"]}
            engine.final_approved = True
            engine.state["status"] = "awaiting_bank"
            engine.state["notification"] = {"reason": "Card submitted"}
            engine.state["upi"] = {"state": "waiting", "kind": "bank"}

            def later():
                time.sleep(hold)
                engine.state["upi"] = {"state": result, "kind": "bank", "order_id": "OD339341159126302177",
                                       "detail": "Payment received." if result == "paid" else "the bank page has timed out"}
                engine.state["status"] = "completed" if result == "paid" else "error"

            threading.Thread(target=later, daemon=True).start()
            return "awaiting_bank"
        return run

    def start(self, result, payment_method="cards", hold=0.3):
        plan = bulk_runner.plan_orders(1, 1, [1])
        batch = bulk_runner.new_batch("Flipkart", "Phone", 1, 1, [1], payment_method, 0, len(plan))
        reqs = [{"account": o["account"], "quantity": o["quantity"], "product_name": "Phone", "payment_method": payment_method,
                 "_index": o["index"]} for o in plan]
        t = threading.Thread(target=bulk_runner.run_batch, args=(self.engine, "flipkart", batch, reqs),
                             kwargs={"run_order": self.runner(result, hold), "sleep": lambda s: time.sleep(0.005)})
        t.start()
        return batch, t

    def wait_row(self, status, seconds=3.0):
        end = time.time() + seconds
        while time.time() < end:
            rows = order_log.read_orders()
            if rows and rows[-1]["status"] == status:
                return rows[-1]
            time.sleep(0.01)
        return order_log.read_orders()[-1] if order_log.read_orders() else {}

    def wait_waiting_texts(self, batch, seconds=3.0):
        """(batch message, unit detail) while the bank step waits."""
        end = time.time() + seconds
        while time.time() < end:
            if "bank" in (batch.get("message") or "") and bulk_runner.items(batch["id"]):
                item = bulk_runner.items(batch["id"])[0]
                if item.get("status") == "SUBMITTED":
                    return batch["message"], item.get("detail") or ""
            time.sleep(0.01)
        return batch.get("message") or "", ""

    def test_card_row_is_payment_pending_awaiting_otp_while_the_bank_step_waits(self):
        batch, t = self.start("paid", hold=0.6)
        message, detail = self.wait_waiting_texts(batch)
        self.assertIn("Bank OTP box", message)  # cards DO use the dashboard's bank OTP box
        self.assertIn("bank OTP", detail)
        row = self.wait_row("Payment pending")
        self.assertEqual(row["status"], "Payment pending")  # not 'Confirmed' before the watcher says paid
        self.assertEqual(row["status_title"], "Awaiting bank OTP")
        self.assertIn("Bank OTP box", row["details"])
        t.join(10)
        self.assertEqual(batch["status"], "completed")
        self.assertEqual(bulk_runner.items(batch["id"])[0]["status"], "CONFIRMED")

    def test_netbanking_row_says_awaiting_bank_login(self):
        batch, t = self.start("paid", payment_method="netbanking", hold=0.6)
        # 24 Dec 2026: net banking is a log-in at the bank in the live view; no text sends the person to an OTP box
        message, detail = self.wait_waiting_texts(batch)
        for text in (message, detail):
            self.assertIn("log in at your bank", text.lower())
            self.assertIn("the app never types bank details", text)
            self.assertNotIn("OTP", text)
        row = self.wait_row("Payment pending")
        self.assertEqual((row["status"], row["status_title"]), ("Payment pending", "Awaiting bank login"))
        self.assertIn("Log in at your bank in the live view (the app never types bank details).", row["details"])
        self.assertNotIn("OTP", row["details"])
        t.join(10)

    def test_unpaid_bank_step_pauses_the_batch_and_the_row_is_never_confirmed(self):
        batch, t = self.start("expired", hold=0.2)
        for _ in range(400):
            if batch["status"] == "paused":
                break
            time.sleep(0.01)
        self.assertEqual(batch["status"], "paused")
        self.assertNotEqual(order_log.read_orders()[-1]["status"], "Confirmed")
        batch["_stop"].set()
        t.join(5)
        self.assertEqual(bulk_runner.items(batch["id"])[0]["status"], "FAILED")

    def test_dead_watcher_is_held_for_review_after_its_deadline(self):
        """17 Dec 2026 (self-healing audit): if the watcher never answers, the batch must not wait forever."""
        def run(engine, brand_key, req, tag):
            row = order_log.append_order({"store": engine.brand, "status": "Awaiting bank login", "product_name": "Phone",
                                          "status_title": "x", "batch": tag})
            engine.run_context = {"recorded_at": row["recorded_at"]}
            engine.final_approved = True
            engine.state["status"] = "awaiting_bank"
            engine.state["notification"] = {"reason": "Card submitted"}
            engine.state["upi"] = {"state": "waiting", "kind": "bank", "since": time.time() - 2000, "deadline": time.time() - 100}
            return "awaiting_bank"
        plan = bulk_runner.plan_orders(1, 1, [1])
        batch = bulk_runner.new_batch("Flipkart", "Phone", 1, 1, [1], "cards", 0, len(plan))
        reqs = [{"account": 1, "quantity": 1, "product_name": "Phone", "payment_method": "cards", "_index": o["index"]} for o in plan]
        t = threading.Thread(target=bulk_runner.run_batch, args=(self.engine, "flipkart", batch, reqs),
                             kwargs={"run_order": run, "sleep": lambda s: time.sleep(0.005)})
        t.start()
        for _ in range(400):
            if batch["status"] == "paused":
                break
            time.sleep(0.01)
        self.assertEqual(batch["status"], "paused")
        self.assertEqual(bulk_runner.items(batch["id"])[0]["status"], "REQUIRES_REVIEW")
        self.assertIn("unknown", batch["message"])
        batch["_stop"].set()
        t.join(5)


class TrackingUnpaidCardWordingTests(unittest.TestCase):
    def test_store_wording_for_unpaid_card_orders(self):
        cases = {
            # Flipkart (seen 16-17 Dec 2026)
            "Payment not successful. Please contact your bank for any money deducted.": "Payment failed",
            "We are waiting for the payment confirmation. Please check again after 2 hours": "Payment pending",
            "Payment not yet confirmed from the bank": "Payment pending",
            "Order not confirmed yet. We will confirm once the bank confirms your payment": "Payment pending",
            "Order confirmation pending": "Payment pending",
            "Cancelled Today, Dec 17\nSorry, your order was cancelled as per seller policy": "Cancelled",
            # Amazon
            "Payment Failed - Revise your payment": "Payment failed",
            "Payment revision needed": "Payment failed",
            "Awaiting payment. Complete your payment to confirm the order": "Payment pending",
            "Payment pending": "Payment pending",
            "Order placed, Arriving tomorrow": "Placed",
        }
        for text, stage in cases.items():
            self.assertEqual(ot.parse_card(text)["stage"], stage, text)

    def test_refresh_maps_unpaid_rows_to_the_right_status(self):
        cards = {"OD1": "Phone\nPayment not successful. Please contact your bank",
                 "OD2": "Phone\nOrder not confirmed yet. Payment not yet confirmed from the bank",
                 "OD3": "Phone\nCancelled Today, Dec 17\nSorry, your order was cancelled as per seller policy",
                 "OD4": "Phone\nShipped\nDelivery expected by Sat Dec 20",
                 "OD5": "Phone\nDelivery expected by Sat Dec 20",
                 "OD6": "Phone\nPayment pending"}
        rows = [{"order_id": oid, "store": "Flipkart", "account": "1", "status": status, "recorded_at": f"r{oid}", "details": "d"}
                for oid, status in [("OD1", "Awaiting bank login"), ("OD2", "Awaiting bank login"), ("OD3", "Payment pending"),
                                    ("OD4", "Payment pending"), ("OD5", "Payment pending"), ("OD6", "Payment pending")]]
        updates = []
        with mock.patch.object(ot, "_path", return_value=Path(TEST_DATA / "test_bank_step_tracking.json")), \
                mock.patch.object(order_log, "update_order", side_effect=lambda r, s, c: updates.append((r, c))):
            ot.refresh(lambda store, account: cards, rows)
        got = {r: c for r, c in updates}
        self.assertEqual(got["rOD1"]["status"], "Not placed")            # bank refused: closed by the store
        self.assertEqual(got["rOD2"]["status"], "Payment pending")       # store's own words replace 'Awaiting bank login'
        self.assertIn("My Orders", got["rOD2"]["status_title"])
        self.assertEqual(got["rOD3"]["status"], "Cancelled")             # seller cancelled the unpaid order
        self.assertEqual(got["rOD4"]["status"], "Confirmed")             # shipped = paid outside the app's view
        self.assertNotIn("rOD5", got)                                    # a delivery date alone is not proof of payment
        self.assertNotIn("rOD6", got)                                    # already 'Payment pending': nothing to change
        Path(TEST_DATA / "test_bank_step_tracking.json").unlink(missing_ok=True)


if __name__ == "__main__":
    unittest.main()
