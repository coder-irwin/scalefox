"""18 Dec 2026 (Phase 0 'reason codes', report A/D): outcomes.classify on real run messages, the outcome columns on the
Orders rows (+ the one-off reclassify), the status fixes (Rehearsed, units awaiting payment, the bank OTP hand-off line,
stale 'Payment pending') and the bulk rule 'a card the bank refused is never tried again in the batch'.
No store, browser or real database is touched: fake order runs and a test database under data/."""
import os
import tempfile
import sqlite3
import sys
import threading
import time
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock

import tests_support

HERE = Path(__file__).resolve().parent
TEST_DATA = Path(tempfile.mkdtemp(prefix="salefox_outcomes_"))  # scratch outside the repo (TMPDIR); data/ is git-ignored and missing in a fresh checkout
TEST_LOG = TEST_DATA / "_test_outcomes.csv"
os.environ["AUTOMATION_ORDERS_LOG"] = str(TEST_LOG)
sys.path.insert(0, str(HERE)); sys.path.insert(0, str(HERE / "automation"))
import bulk_fill  # noqa: E402
import bulk_runner  # noqa: E402
import db  # noqa: E402
import order_log  # noqa: E402
import outcomes  # noqa: E402
from unified_automation import ENGINES, AutomationCancelled  # noqa: E402

FAKE_CARDS = [{"label": "Card A", "last4": "1111"}, {"label": "Card B", "last4": "4242"}, {"label": "Card C", "last4": "1234"}]

# Real messages: data/journal/2026-12-18/*.jsonl (live copy, read-only), the dev Orders table and the code's own texts.
SAMPLES = [
    # bank / payment
    ("Payment not completed: the bank did not approve it; Flipkart's payment page is back saying 'You have insufficient "
     "balance to complete this payment'. Start the order again (a fresh OTP) or use another card. Nothing was paid.",
     "insufficient_balance", "not_paid"),
    ("Payment not completed: the store says 'payment failed'. Nothing was paid.", "bank_declined", "not_paid"),
    ("Payment not completed: the bank did not approve it; Croma's payment page is back saying 'Payment declined'",
     "bank_declined", "not_paid"),
    ("Your card is not enabled for online transactions. Please contact your bank.", "card_not_enabled_online", "not_paid"),
    ("The bank refused the OTP: 'Invalid otp attempt .. attempts left: 2'.", "otp_wrong", "not_paid"),
    ("The bank says: 'OTP has expired'. Request a new OTP.", "otp_expired", "not_paid"),
    ("Payment not completed within 15 min (the bank page has timed out). Nothing was paid.", "otp_not_received", "not_paid"),
    ("Payment not completed within 12 min (the store's QR has expired). Nothing was paid.", "upi_expired", "not_paid"),
    ("UPI payment failed: incorrect UPI PIN entered.", "upi_pin", "not_paid"),
    ("UPI not offered: Amazon shows no UPI option for this order", "upi_limit", "not_paid"),
    ("Flipkart says: 'UPI cannot be used for payments over ₹1,00,000'. Nothing was ordered.", "upi_limit", "not_paid"),
    ("The bank server is down right now (bank_technical_error).", "bank_down", "unknown"),
    ("Flipkart did not open the bank page for the card ending in 1111: its payment page came back with 'The transaction "
     "is currently pending'. Nothing was paid (the order stays unpaid and lapses).", "payment_pending", "not_paid"),
    ("Card ending in 1111 submitted. Type the bank OTP in the dashboard's Bank OTP box; the order is confirmed here once "
     "the payment succeeds.", "payment_pending", "pending"),
    # store refused
    ("JioMart says this item is 'Currently unavailable' for SECOND FLOOR, AB-12C, VILLAGE SAMPLEPUR, Village Samplepur, "
     "s delivery location. Nothing was ordered.", "store_refused_stock", "not_paid"),
    ("Flipkart refused the order at payment: 'Some of the item(s) you are trying to checkout are either out of stock or "
     "not deliverable to your address'. Nothing was paid.", "store_refused_stock", "not_paid"),
    ("Flipkart: 'boAt Type C 3 A 1.5 m Type-c A320' is not deliverable to this account's address. Nothing was ordered; "
     "pick another variant or account.", "not_deliverable", "not_paid"),
    ("Flipkart switched this item to quick delivery (Flipkart Minutes) and asks for an exact map location ('Set "
     "Location') before payment.", "not_deliverable", "not_paid"),
    ("Flipkart kept the quantity at 2, not 3. Nothing was ordered.", "quantity_limit", "not_paid"),
    ("JioMart did not expose a quantity control that could be set and verified at 5. Checkout was stopped before payment.",
     "quantity_limit", "not_paid"),
    ("COD not available: JioMart offers no Cash on Delivery for this item right now (online payment only). Nothing was "
     "ordered.", "cod_unavailable", "not_paid"),
    ("Reliance Digital did not show a Cash on Delivery option. Nothing was submitted.", "cod_unavailable", "not_paid"),
    ("COD not available: Amazon says: 'Unavailable for this payment.'", "cod_unavailable", "not_paid"),
    ("Flipkart shows no 'Use GST Invoice' option for this order (the item may not be GST-invoice eligible). Stopped "
     "before payment; nothing was ordered.", "gst_not_accepted", "not_paid"),
    # account
    ("Croma did not show its OTP screen after the login ID was entered. Nothing was ordered; log in once in the window "
     "(Launch Browser Profile) and start again.", "signed_out", "not_paid"),
    ("Croma's login box was not found. Nothing was ordered; log in once with Launch Browser Profile.", "signed_out", "not_paid"),
    ("Reliance Digital's add-address form asks for an email and none is set for this order or account. Nothing was "
     "ordered; add the email in Account Setup.", "no_email", "not_paid"),
    ("Amazon's checkout does not show the chosen address (Testapuri office) after choosing it. Nothing was ordered.",
     "no_address", "not_paid"),
    ("Flipkart: card ending in 1111 is not saved on this Flipkart account and cannot be typed. Nothing was paid.",
     "card_not_saved", "not_paid"),
    ("Amazon asked to confirm the billing address, but Use this address was not accepted.", "card_not_saved", "not_paid"),
    # store not answering / our side
    ("JioMart's cart page did not finish loading (grey placeholders): JioMart is not answering right now. Nothing was "
     "ordered; start again in a few minutes.", "store_not_answering", "not_paid"),
    ("Network problem while opening JioMart (the site could not be reached for a moment). Nothing was ordered; start again.",
     "store_not_answering", "not_paid"),
    ("Could not find a JioMart checkout button after verifying cart quantity. Checkout was stopped before payment.",
     "page_changed", "not_paid"),
    ("The Amazon page changed while the bot was clicking (the page redrew). Nothing was ordered; start again.",
     "page_changed", "not_paid"),
    ("The checkout Chrome window was closed or lost during the run. Nothing was ordered. Start again and keep that window "
     "open.", "page_changed", "not_paid"),
    ("Amazon's checkout shows no 'Change' for the delivery address. Nothing was ordered.", "page_changed", "not_paid"),
    ("Could not empty the Reliance Digital cart (1 item(s) still in it). Nothing was ordered; remove them in the store's "
     "cart and try again.", "page_changed", "not_paid"),
    ("Automation stopped. HTTPConnectionPool(host='localhost', port=61696): Max retries exceeded with url: /session/x",
     "page_changed", "unknown"),
    # stop / test
    ("Automation stopped.", "user_stopped", "not_paid"),
    ("Rehearsal: profile 2 reached 'Place Order' (₹1,19,995.00); stopped there, nothing was ordered.", "rehearsed", "not_paid"),
    ("CARD CHECK PASSED: Amazon's card-entry form is on screen. Stopped here: no card number, expiry or CVV was typed and "
     "nothing was ordered.", "rehearsed", "not_paid"),
]


class ClassifyTests(unittest.TestCase):
    def test_real_messages(self):
        self.assertGreaterEqual(len(SAMPLES), 30)
        for message, code, money in SAMPLES:
            got = outcomes.classify(message, "Flipkart", account=3, payment_method="cards", card_last4="1111")
            self.assertEqual((got["error_code"], got["money_state"]), (code, money), message)
            self.assertIn(got["error_code"], outcomes.CODES)
            self.assertIn(got["money_state"], outcomes.MONEY_STATES)
            self.assertTrue(got["next_action"], message)

    def test_codes_cover_the_requested_list(self):
        wanted = {"insufficient_balance", "bank_declined", "otp_wrong", "otp_expired", "otp_not_received",
                  "card_not_enabled_online", "bank_down", "upi_expired", "upi_pin", "upi_limit", "payment_pending",
                  "store_refused_stock", "not_deliverable", "quantity_limit", "cod_unavailable", "signed_out", "no_address",
                  "no_email", "store_not_answering", "page_changed", "user_stopped", "rehearsed", "confirmed", "unknown"}
        self.assertEqual(wanted - set(outcomes.CODES), set())

    def test_status_decides_for_placed_cancelled_and_rehearsed_rows(self):
        got = outcomes.classify("Order ID: OD339341159126302100", status="Confirmed", payment_method="cod")
        self.assertEqual((got["error_code"], got["money_state"], got["next_action"]),
                         ("confirmed", "not_paid", "Nothing to do: pay cash on delivery"))
        got = outcomes.classify("Order ID 407-1838504-1023531", status="Confirmed", payment_method="cards")
        self.assertEqual((got["error_code"], got["money_state"]), ("confirmed", "paid"))
        got = outcomes.classify("Placed, cancelled from the dashboard", status="Cancelled", payment_method="cards")
        self.assertEqual((got["error_code"], got["money_state"]), ("order_cancelled", "refund_due"))
        got = outcomes.classify("Automation stopped.", status="Rehearsed")
        self.assertEqual(got["error_code"], "rehearsed")
        got = outcomes.classify("Stopped watching the payment (Stop pressed).", status="Awaiting bank login")
        self.assertEqual((got["error_code"], got["money_state"]), ("payment_pending", "pending"))

    def test_store_words_and_next_action(self):
        got = outcomes.classify(SAMPLES[0][0], "Flipkart", payment_method="cards", card_last4="1111")
        self.assertEqual(got["store_words"], "You have insufficient balance to complete this payment")
        self.assertEqual(got["next_action"], "Use another card (not ••1111)")
        got = outcomes.classify(SAMPLES[24][0], "Croma", account=3)
        self.assertEqual(got["next_action"], "Sign in profile 3 on Croma")
        got = outcomes.classify("JioMart is not answering right now.", "JioMart")
        self.assertEqual(got["next_action"], "Start again in a few minutes")
        self.assertEqual(outcomes.classify("", "")["error_code"], "unknown")
        self.assertEqual(outcomes.classify(None)["error_code"], "unknown")  # never raises

    def test_card_refusal_only_for_card_payments(self):
        self.assertEqual(outcomes.card_refusal(SAMPLES[0][0], "cards")["error_code"], "insufficient_balance")
        self.assertIsNone(outcomes.card_refusal(SAMPLES[0][0], "upi"))
        self.assertIsNone(outcomes.card_refusal("Could not find a JioMart checkout button.", "cards"))
        self.assertFalse(bulk_runner.is_recoverable("Payment not completed: the store says 'payment failed', session timed out."))
        self.assertTrue(bulk_runner.is_recoverable("The checkout Chrome window was closed or lost during the run."))


class DbTests(unittest.TestCase):
    def setUp(self):
        os.environ["AUTOMATION_ORDERS_LOG"] = str(TEST_LOG)
        tests_support.reset_order_store(TEST_LOG)

    def tearDown(self):
        tests_support.reset_order_store(TEST_LOG)

    def columns(self):
        with db.connection() as conn:
            return {r[1] for r in conn.execute("PRAGMA table_info(orders)")}

    def test_columns_added_to_an_old_database_and_rows_carry_the_outcome(self):
        self.assertNotIn("error_code", self.columns())  # migrations alone: the old schema
        row = order_log.append_order({"store": "Flipkart", "account": "1", "status": "Failed", "status_title": "Failed",
                                      "payment_method": "cards", "card_last4": "1111", "details": SAMPLES[0][0]})
        self.assertTrue({"error_code", "money_state", "store_words", "next_action"} <= self.columns())
        self.assertEqual((row["error_code"], row["money_state"]), ("insufficient_balance", "not_paid"))
        read = order_log.read_orders()[0]
        self.assertEqual(read["store_words"], "You have insufficient balance to complete this payment")
        full = order_log.read_orders_full()[0]
        self.assertEqual(full["next_action"], "Use another card (not ••1111)")
        self.assertIn("error_code", order_log.masked(full))
        self.assertIn("error_code", order_log.export_csv_text().splitlines()[0])

    def test_update_reclassifies_and_an_explicit_code_wins(self):
        row = order_log.append_order({"store": "Flipkart", "status": "Payment pending", "payment_method": "cards",
                                      "status_title": "Awaiting bank OTP", "details": "Card submitted; type the bank OTP."})
        self.assertEqual(row["error_code"], "payment_pending")
        got = order_log.update_order(row["recorded_at"], "Flipkart", {"status": "Not placed", "details": SAMPLES[1][0]})
        self.assertEqual((got["error_code"], got["money_state"]), ("bank_declined", "not_paid"))
        got = order_log.update_order(row["recorded_at"], "Flipkart", {"error_code": "otp_wrong", "details": "x"})
        self.assertEqual(got["error_code"], "otp_wrong")

    def test_stale_payment_pending_after_two_hours(self):
        old = (datetime.now() - timedelta(hours=3)).strftime("%Y-%m-%d %H:%M:%S")
        new = (datetime.now() - timedelta(minutes=30)).strftime("%Y-%m-%d %H:%M:%S")
        order_log.append_order({"recorded_at": old, "store": "Amazon", "status": "Payment pending", "payment_method": "cards",
                                "order_id": "407-1838504-1023531", "details": "Card submitted; type the bank OTP."})
        order_log.append_order({"recorded_at": new, "store": "Amazon", "status": "Payment pending", "payment_method": "cards",
                                "details": "Card submitted; type the bank OTP."})
        rows = {r["recorded_at"]: r for r in order_log.read_orders()}
        self.assertEqual((rows[old]["money_state"], rows[old]["next_action"]),
                         ("not_paid", "Unpaid on the store: cancel or let it lapse"))
        self.assertEqual(rows[new]["money_state"], "pending")

    def test_reclassify_old_rows_and_rehearsed_stops(self):
        with db.transaction() as conn:  # old rows, written before the outcome columns existed
            conn.execute("INSERT INTO bulk_jobs (id, store, request_json, total_units, units_per_order, accounts_json, "
                         "status, created_at, updated_at) VALUES ('B-aaaaaa','Amazon','{}',2,1,'[1]','rehearsed','t','t')")
            conn.execute("INSERT INTO bulk_items (job_id, idx, account, quantity, status, idempotency_key, updated_at) "
                         "VALUES ('B-aaaaaa', 1, 1, 1, 'REHEARSED', 'B-aaaaaa:1', 't')")
            rows = [("2026-12-18 10:00:00", "Stopped", "Automation stopped.", "B-aaaaaa 1/2"),
                    ("2026-12-18 10:01:00", "Stopped", "Automation stopped.", "B-aaaaaa 2/2"),
                    ("2026-12-18 10:02:00", "Stopped", "Automation stopped.", ""),
                    ("2026-12-18 10:03:00", "Failed", SAMPLES[24][0], ""),
                    ("2026-12-18 10:04:00", "Failed", SAMPLES[20][0], "")]
            for at, status, details, batch in rows:
                conn.execute("INSERT INTO orders (recorded_at, store, status, status_title, details, batch) VALUES (?,?,?,?,?,?)",
                             (at, "Amazon", status, status, details, batch))
        dry = order_log.reclassify(dry_run=True)
        self.assertEqual((dry["rows_seen"], dry["rows_changed"], dry["stopped_to_rehearsed"]), (5, 0, 2))
        counts = order_log.reclassify()
        self.assertEqual((counts["rows_changed"], counts["stopped_to_rehearsed"]), (5, 2))
        self.assertEqual(counts["by_code"], {"rehearsed": 2, "user_stopped": 1, "signed_out": 1, "cod_unavailable": 1})
        got = {r["recorded_at"]: r for r in order_log.read_orders()}
        self.assertEqual((got["2026-12-18 10:00:00"]["status"], got["2026-12-18 10:00:00"]["error_code"]), ("Rehearsed", "rehearsed"))
        self.assertEqual(got["2026-12-18 10:02:00"]["status"], "Stopped")
        self.assertEqual(order_log.reclassify()["rows_seen"], 0)  # one-off: nothing left without a code


class StatusFixTests(unittest.TestCase):
    def setUp(self):
        os.environ["AUTOMATION_ORDERS_LOG"] = str(TEST_LOG)
        tests_support.reset_order_store(TEST_LOG)
        self.engine = ENGINES["flipkart"]
        self.engine.cancel_event.clear()

    def tearDown(self):
        self.engine.run_context = {}
        self.engine.cancel_event.clear()
        self.engine.state["notification"] = None
        self.engine.state["upi"] = None
        tests_support.reset_order_store(TEST_LOG)

    def test_finished_rehearsal_is_recorded_as_rehearsed_not_stopped(self):
        self.engine.run_context = {"rehearsal": True, "account": 2, "batch": "B-x 1/1",
                                   "rehearsal_reached": {"label": "Place Order", "total": "₹100"}}
        self.engine.cancel_event.set()
        self.engine.handle_pipeline_error(AutomationCancelled("Automation was stopped."))
        row = order_log.read_orders()[0]
        self.assertEqual((row["status"], row["error_code"], row["money_state"]), ("Rehearsed", "rehearsed", "not_paid"))
        self.assertIn("Place Order", row["details"])

    def test_single_rehearsal_and_a_real_stop(self):
        self.engine.run_context = {"rehearsal": True, "account": 1}
        self.engine.handle_pipeline_error(AutomationCancelled("Rehearsal finished at the final step. Nothing was submitted."))
        self.assertEqual(order_log.read_orders()[0]["status"], "Rehearsed")
        tests_support.reset_order_store(TEST_LOG)
        self.engine.run_context = {"rehearsal": False, "account": 1}
        self.engine.handle_pipeline_error(AutomationCancelled("Automation was stopped."))
        row = order_log.read_orders()[0]
        self.assertEqual((row["status"], row["error_code"]), ("Stopped", "user_stopped"))

    def test_bank_otp_handoff_is_not_flow_completed(self):
        self.engine.run_context = {"payment_method": "cards", "account": 1}
        lines = []
        with mock.patch.object(self.engine, "log", side_effect=lambda m, level="INFO": lines.append(m)), \
                mock.patch("upi_watch.start_watch"):
            self.engine.finish_flow(True, "Payment Gateway Awaiting Bank OTP", "Card ending in 1111 submitted.", "1111",
                                    "Phone", status="awaiting_bank")
        self.assertIn("Handed over to the bank OTP step: not paid yet.", lines)
        self.assertNotIn("Automation flow completed.", lines)
        self.assertEqual(order_log.read_orders()[0]["error_code"], "payment_pending")

    def test_watcher_marks_the_rehearsal_reached(self):
        engine = mock.MagicMock()
        engine.lock = threading.Lock()
        engine.final_approved = False
        engine.driver = None
        engine.run_context = {"rehearsal": True}
        engine.state = {"final_pending": {"label": "Place Order", "total": "₹100"}, "account": 1}
        engine.cancel_event = threading.Event()
        done, rehearse = threading.Event(), {}
        with mock.patch.object(bulk_runner, "_set_item"):
            t = threading.Thread(target=bulk_runner._watch_approval, args=(engine, "B-x", 1, done, rehearse))
            t.start()
            t.join(5)
        done.set()
        self.assertTrue(engine.cancel_event.is_set())
        self.assertEqual(engine.run_context["rehearsal_reached"], {"label": "Place Order", "total": "₹100"})

    def test_units_done_counts_only_paid_units(self):
        plan = bulk_runner.plan_orders(2, 1, [1])
        batch = bulk_runner.new_batch("Flipkart", "Phone", 2, 1, [1], "upi", 0, len(plan))
        reqs = [{"account": 1, "quantity": 1, "product_name": "Phone", "payment_method": "upi", "_index": o["index"]}
                for o in plan]

        def run(engine, brand_key, req, tag):  # the QR is on screen: submitted, not paid
            engine.final_approved = True
            engine.state["status"] = "awaiting_upi_qr"
            engine.state["notification"] = {"reason": "UPI QR is on screen"}
            engine.state["upi"] = None
            return "awaiting_upi_qr"
        t = threading.Thread(target=bulk_runner.run_batch, args=(self.engine, "flipkart", batch, reqs),
                             kwargs={"run_order": run, "sleep": lambda s: time.sleep(0.005)})
        t.start()
        for _ in range(400):
            if batch["status"] == "paused":
                break
            time.sleep(0.01)
        self.assertEqual((batch["units_done"], batch["units_awaiting_payment"]), (0, 1))
        batch["_stop"].set()
        t.join(5)
        self.assertEqual(batch["results"][0]["error_code"], "payment_pending")

    def test_fill_messages_say_awaiting_payment(self):
        items = {}

        def run_batch(engine, brand_key, batch, reqs):
            req = reqs[0]
            items[req["_index"]] = {"status": "SUBMITTED", "detail": "Card submitted: waiting for the bank OTP."}
            batch["results"].append({"index": req["_index"], "account": req["account"], "quantity": req["quantity"],
                                     "state": "SUBMITTED", "detail": "x"})
            return batch
        batch = {"id": "B-await", "_stop": threading.Event(), "results": [], "orders_done": 0, "units_done": 0}
        with mock.patch.object(bulk_runner, "_item", side_effect=lambda j, i: items.get(i)), \
                mock.patch.object(bulk_runner, "_save_job"):
            out = bulk_fill.run_fill_batch(mock.MagicMock(), "flipkart", batch, [1, 2], 2, 1,
                                           lambda a, q, i: {"account": a, "quantity": q, "payment_method": "cards"}, 1,
                                           run_batch, tries_per_profile=2, probe_max=1)
        self.assertEqual((out["units_done"], out["units_awaiting_payment"]), (0, 2))
        self.assertIn("awaiting payment", out["message"])
        self.assertNotIn("units done", out["message"])
        self.assertTrue(any("submitted, awaiting payment" in line for line in out["fill"]["log"]))


class DeclinedCardTests(unittest.TestCase):
    INSUFFICIENT = SAMPLES[0][0]

    def setUp(self):
        os.environ["AUTOMATION_ORDERS_LOG"] = str(TEST_LOG)
        tests_support.reset_order_store(TEST_LOG)
        self.engine = ENGINES["flipkart"]
        self.engine.state["upi"] = None
        self.cards = mock.patch.object(self.engine, "available_cards", return_value=FAKE_CARDS)
        self.cards.start()

    def tearDown(self):
        self.cards.stop()
        self.engine.state["upi"] = None
        tests_support.reset_order_store(TEST_LOG)

    def make(self, total, backup=None):
        plan = bulk_runner.plan_orders(total, 1, [1, 2])
        request = {"card_index": 0, **({"backup_cards": backup} if backup is not None else {})}
        batch = bulk_runner.new_batch("Flipkart", "Phone", total, 1, [1, 2], "cards", 0, len(plan), request=request)
        reqs = [{"account": o["account"], "quantity": 1, "product_name": "Phone", "payment_method": "cards",
                 "card_index": 0, "card_cvv": "111", "_index": o["index"]} for o in plan]
        return batch, reqs

    def runner(self, refuse_cards):
        """Pay fails with 'insufficient balance' on the cards in refuse_cards (before the final click), else confirmed."""
        calls = []

        def run(engine, brand_key, req, tag):
            calls.append((req.get("card_index"), req.get("card_cvv")))
            refused = req.get("card_index") in refuse_cards
            engine.final_approved = not refused
            engine.state["status"] = "error" if refused else "completed"
            engine.state["error"] = self.INSUFFICIENT if refused else None
            engine.state["notification"] = {"reason": self.INSUFFICIENT if refused else "Order confirmed."}
            if not refused:
                order_log.append_order({"store": "Flipkart", "status": "Confirmed", "batch": tag,
                                        "order_id": f"OD3393411591263021{len(calls):02d}"})
            return engine.state["status"]
        return run, calls

    def test_refused_card_moves_to_the_next_card(self):
        batch, reqs = self.make(3, backup=[{"card_index": 1, "card_cvv": "222"}])
        run, calls = self.runner({0})
        bulk_runner.run_batch(self.engine, "flipkart", batch, reqs, run_order=run, sleep=lambda s: None)
        self.assertEqual(calls, [(0, "111"), (1, "222"), (1, "222"), (1, "222")])  # card 0 never tried again
        self.assertEqual((batch["status"], batch["units_done"]), ("completed", 3))
        self.assertEqual([(c["card_index"], c["last4"], c["error_code"]) for c in batch["refused_cards"]],
                         [(0, "1111", "insufficient_balance")])
        stored = bulk_runner._safe_request(batch["_request"])
        self.assertNotIn("card_cvv", stored["backup_cards"][0])

    def test_no_other_card_stops_the_batch_with_a_clear_message(self):
        batch, reqs = self.make(3)
        run, calls = self.runner({0})
        bulk_runner.run_batch(self.engine, "flipkart", batch, reqs, run_order=run, sleep=lambda s: None)
        self.assertEqual(len(calls), 1)  # not retried, no further orders
        self.assertEqual(batch["status"], "failed")
        self.assertIn("refused card ••1111", batch["message"])
        self.assertIn("no other card is set", batch["message"])
        self.assertEqual([i["status"] for i in bulk_runner.items(batch["id"])], ["FAILED", "PENDING", "PENDING"])
        self.assertEqual(batch["results"][0]["error_code"], "insufficient_balance")

    def test_every_backup_refused_stops_too(self):
        batch, reqs = self.make(2, backup=[1, 2])
        run, calls = self.runner({0, 1, 2})
        bulk_runner.run_batch(self.engine, "flipkart", batch, reqs, run_order=run, sleep=lambda s: None)
        self.assertEqual([c[0] for c in calls], [0, 1, 2])
        self.assertEqual(batch["status"], "failed")
        self.assertEqual(len(batch["refused_cards"]), 3)

    def test_refusal_after_the_bank_otp_moves_to_the_next_card(self):
        batch, reqs = self.make(1, backup=[{"card_index": 1, "card_cvv": "222"}])
        calls = []

        def run(engine, brand_key, req, tag):
            calls.append(req.get("card_index"))
            row = order_log.append_order({"store": engine.brand, "status": "Payment pending", "product_name": "Phone",
                                          "status_title": "Awaiting bank OTP", "batch": tag})
            engine.run_context = {"recorded_at": row["recorded_at"]}
            engine.final_approved = True
            engine.state["status"] = "awaiting_bank"
            engine.state["notification"] = {"reason": "Card submitted"}
            engine.state["upi"] = {"state": "waiting", "kind": "bank"}
            first = len(calls) == 1

            def later():
                time.sleep(0.1)
                engine.state["upi"] = {"state": "failed" if first else "paid", "kind": "bank",
                                       "detail": self.INSUFFICIENT if first else "Payment received."}
            threading.Thread(target=later, daemon=True).start()
            return "awaiting_bank"
        bulk_runner.run_batch(self.engine, "flipkart", batch, reqs, run_order=run, sleep=lambda s: time.sleep(0.005))
        self.assertEqual(calls, [0, 1])
        self.assertEqual((batch["status"], batch["units_done"]), ("completed", 1))
        self.assertEqual(bulk_runner.items(batch["id"])[0]["status"], "CONFIRMED")

    def test_fill_mode_stops_on_a_refused_card_without_rotating_profiles(self):
        items = {}
        seen = []

        def run_batch(engine, brand_key, batch, reqs):
            req = reqs[0]
            seen.append((req["account"], req.get("card_index")))
            items[req["_index"]] = {"status": "FAILED", "detail": self.INSUFFICIENT}
            batch["results"].append({"index": req["_index"], "account": req["account"], "quantity": req["quantity"],
                                     "state": "FAILED", "detail": self.INSUFFICIENT})
            return batch
        batch = {"id": "B-card", "_stop": threading.Event(), "results": [], "orders_done": 0, "units_done": 0,
                 "payment_method": "cards", "_request": {"card_index": 0}}
        engine = mock.MagicMock()
        engine.available_cards.return_value = FAKE_CARDS
        with mock.patch.object(bulk_runner, "_item", side_effect=lambda j, i: items.get(i)), \
                mock.patch.object(bulk_runner, "_save_job"):
            out = bulk_fill.run_fill_batch(engine, "flipkart", batch, [1, 2, 3], 3, 1,
                                           lambda a, q, i: {"account": a, "quantity": q, "payment_method": "cards",
                                                            "card_index": 0}, 1, run_batch,
                                           tries_per_profile=2, probe_max=1)
        self.assertEqual(seen, [(1, 0)])  # profiles 2 and 3 were not tried with the refused card
        self.assertEqual(out["status"], "failed")
        self.assertIn("no other card is set", out["message"])

    def test_fill_mode_switches_to_the_backup_card(self):
        items = {}
        seen = []

        def run_batch(engine, brand_key, batch, reqs):
            req = reqs[0]
            seen.append((req["account"], req.get("card_index")))
            ok = req.get("card_index") == 1
            items[req["_index"]] = {"status": "CONFIRMED" if ok else "FAILED", "detail": "ok" if ok else self.INSUFFICIENT}
            batch["results"].append({"index": req["_index"], "account": req["account"], "quantity": req["quantity"],
                                     "state": items[req["_index"]]["status"], "detail": "x"})
            return batch
        batch = {"id": "B-card2", "_stop": threading.Event(), "results": [], "orders_done": 0, "units_done": 0,
                 "payment_method": "cards", "_request": {"card_index": 0, "backup_cards": [1]}}
        engine = mock.MagicMock()
        engine.available_cards.return_value = FAKE_CARDS
        with mock.patch.object(bulk_runner, "_item", side_effect=lambda j, i: items.get(i)), \
                mock.patch.object(bulk_runner, "_save_job"):
            out = bulk_fill.run_fill_batch(engine, "flipkart", batch, [1, 2], 2, 1,
                                           lambda a, q, i: {"account": a, "quantity": q, "payment_method": "cards",
                                                            "card_index": 0}, 1, run_batch,
                                           tries_per_profile=2, probe_max=1)
        self.assertEqual(seen, [(1, 0), (1, 1), (2, 1)])
        self.assertEqual((out["status"], out["units_done"]), ("completed", 2))


if __name__ == "__main__":
    unittest.main()
