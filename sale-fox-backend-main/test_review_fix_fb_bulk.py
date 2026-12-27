"""27 Dec 2026 (edge-case review fixes, fixer FB): bulk outcomes after a final press.

- R1-4 / C1: My Orders unreadable, empty or late after an approved press is 'unknown' (held for review), never
  'not placed' (fill mode then ordered again).
- R2 #7 / C8: with the approval pause switched off, a final press still counts (run_context['final_pressed']): an
  error after it is held for review, never retried.
- R4-F5: an approved press that left an unpaid order on vivo / OPPO / Mi fails the unit with "unpaid order left on"
  and the fill moves to the NEXT profile (it used to halt the whole Buy); the same profile is never tried again.
- R4-F1 a/b: after the payment step on vivo / OPPO / Mi (the order exists), a card refused after the bank OTP never
  re-queues the same profile with the next card, and an expired bank wait is never glitch-retried on it.
- R5-F5: /bulk/resume never replays a one-box Buy's failed tries, and never a profile that left an unpaid order.
Fake order functions and fake drivers only; the real store pipelines are patched to fail the test if called."""
import json
import os
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE / "automation"))
import tests_support  # noqa: F401,E402

_TMP = tempfile.mkdtemp(prefix="fb_bulk_")
TEST_LOG = Path(_TMP) / "orders.csv"
os.environ["AUTOMATION_ORDERS_LOG"] = str(TEST_LOG)

import bulk_fill  # noqa: E402
import bulk_runner  # noqa: E402
import unified_automation as ua  # noqa: E402

NEVER = AssertionError("A REAL checkout pipeline was called in a test!")
REAL_PIPELINES = ("run_flipkart_pipeline", "run_croma_pipeline", "run_generic_store_pipeline", "run_brand_pipeline")
CARDS = [{"label": "Visa", "number": "4242424242424242", "expiry": "12/30", "cvv": "123", "last4": "4242"},
         {"label": "Master", "number": "5200828282828210", "expiry": "11/30", "cvv": "321", "last4": "8210"}]
INSUFFICIENT = ("Payment not completed: the bank did not approve it; the store's payment page is back saying 'You have "
                "insufficient balance to complete this payment'. Nothing was paid.")


# ---- fake My Orders reader (verify_unconfirmed) --------------------------------------------------------------------
class _Switch:
    def __init__(self, d): self.d = d
    def new_window(self, kind): self.d.tabs.append(kind)
    def window(self, h): pass


class _Driver:
    current_window_handle = "main"
    def __init__(self): self.tabs = []; self.switch_to = _Switch(self)
    def close(self): pass


class _Reader:
    def __init__(self, oid): self.oid = oid
    def _latest_order_id(self, driver, product): return self.oid


class Base(unittest.TestCase):
    STORE = "flipkart"

    def setUp(self):
        self.env = mock.patch.dict(os.environ, {"AUTOMATION_ORDERS_LOG": str(TEST_LOG)})
        self.env.start()
        tests_support.reset_order_store(TEST_LOG)
        self.guards = [mock.patch.object(ua, n, side_effect=NEVER) for n in REAL_PIPELINES]
        for g in self.guards:
            g.start()
        self.engine = ua.ENGINES[self.STORE]
        self.saved_cards = self.engine.imported_cards
        self.engine.imported_cards = [dict(c) for c in CARDS]
        self.saved_driver = self.engine.driver
        self.engine.run_context = {}
        self.engine.final_approved = False
        self.engine.state["upi"] = None
        with self.engine.lock:
            self.engine.state["status"] = "idle"

    def tearDown(self):
        for g in self.guards:
            g.stop()
        self.engine.imported_cards = self.saved_cards
        self.engine.driver = self.saved_driver
        self.engine.run_context = {}
        self.engine.final_approved = False
        self.engine.state["upi"] = None
        self.engine.bulk = None
        with self.engine.lock:
            self.engine.state["status"] = "idle"
        tests_support.reset_order_store(TEST_LOG)
        self.env.stop()

    def req(self, account, index, quantity=1, method="cards"):
        return {"account": account, "quantity": quantity, "product_name": "Test Phone 5G", "payment_method": method,
                "card_index": 0, "card_last4": "4242" if method == "cards" else "", "_index": index}


def fake_order(outcomes, approved=True):
    """run_order stand-in: outcome per account = 'completed' or (status, reason, run_context extras)."""
    calls = []

    def run_order(engine, brand_key, req, tag):
        calls.append(dict(req))
        got = outcomes.get(req["account"], "completed")
        status, reason, extra = (got, "ok", {}) if isinstance(got, str) else (got + ({},))[:3]
        engine.run_context = {"account": req["account"], **extra}
        engine.final_approved = bool(approved and status != "completed")
        engine.state["status"] = status
        engine.state["notification"] = {"reason": reason}
        engine.state["error"] = reason if status == "error" else None
        return status

    run_order.calls = calls
    return run_order


class VerifyUnconfirmedNeverSaysNotPlaced(Base):
    """R1-4: the readers return None both when My Orders cannot be read and when the new order is not listed yet."""

    def verdict(self, oid):
        self.engine.driver = _Driver()
        with mock.patch("payment_systems.get_payment_system", return_value=_Reader(oid)), \
                mock.patch("order_log.read_orders", return_value=[{"order_id": "OD100000000000000001"}]):
            return bulk_runner.verify_unconfirmed(self.engine, {"product_name": "Test Phone 5G"})

    def test_unreadable_or_late_my_orders_is_unknown(self):
        self.assertEqual(self.verdict(None), ("unknown", ""))     # reader swallowed an error / list not loaded
        self.assertEqual(self.verdict(""), ("unknown", ""))       # empty id
        self.assertEqual(self.verdict("OD100000000000000001"), ("unknown", ""))  # newest match = the earlier order

    def test_a_new_order_is_still_confirmed(self):
        self.assertEqual(self.verdict("OD100000000000000002"), ("confirmed", "OD100000000000000002"))

    def test_fill_never_orders_again_after_an_approved_unconfirmed_press(self):
        """Profile 1's approved Place Order ends without a confirmation and My Orders shows nothing new yet: the run
        must stop for a person; before the fix the unit became 'Not placed' and profile 2 ordered the same units."""
        self.engine.driver = _Driver()
        run = fake_order({1: ("awaiting_confirmation", "Place Order clicked - confirmation not seen")})
        batch = bulk_runner.new_batch(self.engine.brand, "Test Phone 5G", 1, 1, [1, 2], "cod", 0, 1)
        with mock.patch("payment_systems.get_payment_system", return_value=_Reader(None)), \
                mock.patch("order_log.read_orders", return_value=[]):
            bulk_fill.run_fill_batch(self.engine, "flipkart", batch, [1, 2], 1, 1,
                                     lambda a, q, i, method="": self.req(a, i, q, "cod"), 1,
                                     lambda e, k, b, r: bulk_runner.run_batch(e, k, b, r, run_order=run,
                                                                              sleep=lambda _s: None),
                                     tries_per_profile=2, probe_max=1)
        self.assertEqual([c["account"] for c in run.calls], [1], "a second profile ordered again")
        self.assertEqual(batch["status"], "requires_review", batch["message"])
        self.assertEqual(bulk_runner.items(batch["id"])[0]["status"], "REQUIRES_REVIEW")


class ApprovalOffFinalPress(Base):
    """R2 #7 / C8: AUTOMATION_REQUIRE_FINAL_APPROVAL=0 leaves engine.final_approved False; the payment systems note the
    press in run_context['final_pressed'] and the error after it must not be retried."""

    def test_error_after_an_unapproved_final_press_is_held_not_retried(self):
        reason = ("The Flipkart page stopped responding (the browser timed out). The final button was already pressed, "
                  "so the order may exist on Flipkart: check Flipkart's My Orders before ordering again.")
        run = fake_order({1: ("error", reason, {"final_pressed": "Place Order"})}, approved=False)
        batch = bulk_runner.new_batch(self.engine.brand, "Test Phone 5G", 1, 1, [1], "cod", 0, 1)
        bulk_runner.run_batch(self.engine, "flipkart", batch, [self.req(1, 1, method="cod")], run_order=run,
                              sleep=lambda _s: None)
        self.assertEqual(len(run.calls), 1, "retried after a final press")
        self.assertEqual(bulk_runner.items(batch["id"])[0]["status"], "REQUIRES_REVIEW")
        self.assertEqual(batch["status"], "requires_review", batch["message"])

    def test_classify_reads_the_marker(self):
        self.engine.final_approved = False
        self.engine.run_context = {"final_pressed": "Pay Now"}
        self.assertEqual(bulk_runner._classify(self.engine, "error", False, False), "REQUIRES_REVIEW")
        self.engine.run_context = {}
        self.assertEqual(bulk_runner._classify(self.engine, "error", False, False), "FAILED")


class VivoUnpaidOrders(Base):
    STORE = "vivo"
    UNPAID = {"unpaid_store_order": {"order_id": "VV2612270001", "store": "vivo"}}

    def fill(self, run, profiles, total=1, sleep=None):
        batch = bulk_runner.new_batch(self.engine.brand, "Test Phone 5G", total, 1, profiles, "cards", 0, total,
                                      request={"card_index": 0, "backup_cards": [{"card_index": 1, "card_cvv": ""}]})
        bulk_fill.run_fill_batch(self.engine, "vivo", batch, profiles, total, 1,
                                 lambda a, q, i, method="": self.req(a, i, q), 1,
                                 lambda e, k, b, r: bulk_runner.run_batch(e, k, b, r, run_order=run,
                                                                          sleep=sleep or (lambda _s: None)),
                                 tries_per_profile=2, probe_max=1)
        return batch

    def test_approved_press_with_unpaid_order_moves_to_the_next_profile(self):
        """R4-F5: before, an approved press was always REQUIRES_REVIEW, so the whole Buy halted."""
        reason = "vivo's payment page did not finish: 'Something went wrong'. An unpaid order may exist on vivo."
        run = fake_order({1: ("error", reason, self.UNPAID)}, approved=True)
        batch = self.fill(run, [1, 2])
        self.assertEqual([c["account"] for c in run.calls], [1, 2])
        self.assertEqual(batch["status"], "completed", batch["message"])
        first = bulk_runner.items(batch["id"])[0]
        self.assertEqual(first["status"], "FAILED")
        self.assertTrue(first["detail"].lower().startswith("unpaid order left on vivo"), first["detail"])

    def test_refusal_after_the_bank_otp_never_requeues_the_same_profile(self):
        """R4-F1 a: a card refused after the OTP re-queued the SAME profile with the backup card (a second vivo order)."""
        calls = []

        def run(engine, brand_key, req, tag):
            calls.append((req["account"], req.get("card_index")))
            engine.run_context = {"account": req["account"]}
            engine.final_approved = True
            engine.state["status"] = "awaiting_bank"
            engine.state["notification"] = {"reason": "Card submitted"}
            engine.state["upi"] = {"state": "waiting", "kind": "bank"}
            first = len(calls) == 1

            def later():
                time.sleep(0.6)  # after run_batch has seen the 'waiting' payment step
                engine.state["upi"] = {"state": "failed" if first else "paid", "kind": "bank",
                                       "detail": INSUFFICIENT if first else "Payment received."}
            threading.Thread(target=later, daemon=True).start()
            return "awaiting_bank"
        plan = [self.req(1, 1), self.req(2, 2)]
        batch = bulk_runner.new_batch(self.engine.brand, "Test Phone 5G", 2, 1, [1, 2], "cards", 0, 2,
                                      request={"card_index": 0, "backup_cards": [{"card_index": 1, "card_cvv": ""}]})
        bulk_runner.run_batch(self.engine, "vivo", batch, plan, run_order=run, sleep=lambda s: time.sleep(0.005))
        self.assertEqual([a for a, _ in calls], [1, 2], f"profile 1 was tried again: {calls}")
        self.assertEqual(calls[1][1], 1)  # the next card serves the NEXT profile
        items = {it["idx"]: it for it in bulk_runner.items(batch["id"])}
        self.assertEqual(items[1]["status"], "FAILED")
        self.assertIn("unpaid order left on vivo", items[1]["detail"].lower())

    def test_expired_bank_wait_is_never_glitch_retried_on_that_profile(self):
        """R4-F1 b: '... the bank page has timed out. Nothing was paid.' matched the glitch-retry rule ('timed out')."""
        calls = []
        expired = "Payment not completed within 15 min (the bank page has timed out). Nothing was paid."

        def run(engine, brand_key, req, tag):
            calls.append(req["account"])
            engine.run_context = {"account": req["account"]}
            engine.final_approved = True
            first = len(calls) == 1
            engine.state["status"] = "awaiting_bank" if first else "completed"
            engine.state["notification"] = {"reason": "Card submitted" if first else "ok"}
            engine.state["upi"] = {"state": "waiting", "kind": "bank"} if first else None
            if first:
                def later():
                    time.sleep(0.6)  # after run_batch has seen the 'waiting' payment step
                    engine.state["upi"] = {"state": "failed", "kind": "bank", "detail": expired}
                threading.Thread(target=later, daemon=True).start()
            return engine.state["status"]
        holder = {}

        def sleep(_s):  # the batch pauses after an unpaid payment step; a person presses Resume
            time.sleep(0.005)
            b = holder.get("batch")
            if b is not None and b["_pause"].is_set():
                b["_pause"].clear()
        batch = bulk_runner.new_batch(self.engine.brand, "Test Phone 5G", 1, 1, [1, 2], "cards", 0, 1,
                                      request={"card_index": 0})
        holder["batch"] = batch
        bulk_fill.run_fill_batch(self.engine, "vivo", batch, [1, 2], 1, 1,
                                 lambda a, q, i, method="": self.req(a, i, q), 1,
                                 lambda e, k, b, r: bulk_runner.run_batch(e, k, b, r, run_order=run, sleep=sleep),
                                 tries_per_profile=2, probe_max=1)
        self.assertEqual(calls, [1, 2], f"profile 1 was tried again after its bank wait expired: {calls}")
        self.assertIn("unpaid order left on vivo", bulk_runner.items(batch["id"])[0]["detail"].lower())


class TestOnlyAddressStopInBulk(Base):
    STORE = "vivo"

    def test_rehearsal_that_stopped_before_saving_is_counted_rehearsed(self):
        note = ("Test only (rehearsal finished before saving): the add-address form was closed without saving; "
                "nothing was added to the store account.")

        def run(engine, brand_key, req, tag):
            engine.run_context = {"account": req["account"], "rehearsal": True}
            engine.final_approved = False
            engine.state["status"] = "cancelled"
            engine.state["notification"] = {"status": "Rehearsal passed", "reason": note}
            engine.state["error"] = None
            return "cancelled"
        batch = bulk_runner.new_batch(self.engine.brand, "Test Phone 5G", 2, 1, [1, 2], "cod", 0, 2)
        batch["rehearsal"] = True
        bulk_runner.run_batch(self.engine, "vivo", batch, [self.req(1, 1, method="cod"), self.req(2, 2, method="cod")],
                              run_order=run, sleep=lambda _s: None)
        self.assertEqual([it["status"] for it in bulk_runner.items(batch["id"])], ["REHEARSED", "REHEARSED"])
        self.assertEqual(batch["status"], "rehearsed", batch["message"])


class ResumeNeverReplays(Base):
    def setUp(self):
        super().setUp()
        from app import app
        app.config.update(TESTING=True)
        self.client = tests_support.use_authed_client(app).test_client()
        self.engine.bulk = None

    def job(self, request, units):
        batch = bulk_runner.new_batch(self.engine.brand, "Test Phone 5G", 4, 4, [1, 2], "cards", 0, len(units),
                                      request=request, product_url="https://www.flipkart.com/test/p/itm1")
        batch["status"] = "stopped"
        bulk_runner._save_job(batch)
        bulk_runner._ensure_items(batch, [{"_index": i + 1, "account": a, "quantity": q} for i, (a, q, _s, _d) in enumerate(units)])
        for i, (_a, _q, status, detail) in enumerate(units):
            bulk_runner._set_item(batch["id"], i + 1, status=status, detail=detail)
        return batch["id"]

    def resume(self, job_id):
        started = []
        with mock.patch.object(ua, "validate_checkout_request", side_effect=lambda e, k, d: {**d}), \
                mock.patch.object(ua, "profile_choices", return_value={}), \
                mock.patch.object(bulk_runner, "run_batch", side_effect=lambda *a, **k: started.append(a[3])), \
                mock.patch.object(ua.threading, "Thread") as thread:
            thread.side_effect = lambda target, args=(), kwargs=None, daemon=None: mock.Mock(
                start=lambda: target(*args, **(kwargs or {})))
            r = self.client.post("/api/automation/flipkart/bulk/resume", json={"job_id": job_id})
        return r, started

    def test_fill_job_is_never_replayed(self):
        """R5-F5: 4 units asked; profile 1 refused 4 (FAILED) then took 2; profile 2 was stopped (CANCELLED)."""
        jid = self.job({"fill_mode": True, "card_index": 0},
                       [(1, 4, "FAILED", "max 2 per order"), (1, 2, "CONFIRMED", "ok"), (2, 2, "CANCELLED", "stopped")])
        r, started = self.resume(jid)
        self.assertEqual(r.status_code, 409, r.get_json())
        self.assertEqual(started, [])
        self.assertIn("remaining 2 unit(s)", r.get_json()["error"])

    def test_plan_job_skips_a_profile_that_left_an_unpaid_order(self):
        jid = self.job({"card_index": 0},
                       [(1, 1, "FAILED", "Unpaid order left on Flipkart; it closes by itself. Bank refused."),
                        (1, 1, "PENDING", ""), (2, 1, "PENDING", "")])
        r, started = self.resume(jid)
        self.assertEqual(r.status_code, 202, r.get_json())
        self.assertEqual([(q["account"], q["_index"]) for q in started[0]], [(2, 3)])
        self.assertIn("left an unpaid order", r.get_json()["message"])


class MarketplaceExpiredPaymentStep(Base):
    """(a) coordinator decision 27 Dec: a marketplace UPI QR / bank wait that expired after the final press may still
    leave a pending order on the store (Amazon / Flipkart create one at that press): 'unknown, check My Orders', and the
    run moves to the NEXT profile - never a glitch retry on the same one, and the profile is not used again in the batch."""
    EXPIRED = "UPI payment not completed within 10 min (the QR timed out). Nothing was paid."

    def runner(self):
        calls = []

        def run(engine, brand_key, req, tag):
            calls.append(req["account"])
            engine.run_context = {"account": req["account"]}
            engine.final_approved = True
            first = len(calls) == 1
            engine.state["status"] = "awaiting_upi_qr" if first else "completed"
            engine.state["notification"] = {"reason": "QR on screen" if first else "ok"}
            engine.state["upi"] = {"state": "waiting", "kind": "upi"} if first else None
            if first:
                def later():
                    time.sleep(0.6)  # after run_batch has seen the 'waiting' payment step
                    engine.state["upi"] = {"state": "failed", "kind": "upi", "detail": self.EXPIRED}
                threading.Thread(target=later, daemon=True).start()
            return engine.state["status"]
        return run, calls

    def sleeper(self, holder):
        def sleep(_s):  # the batch pauses after an unpaid payment step; a person presses Resume
            time.sleep(0.005)
            b = holder.get("batch")
            if b is not None and b["_pause"].is_set():
                b["_pause"].clear()
        return sleep

    def test_fill_moves_to_the_next_profile_never_the_same(self):
        run, calls = self.runner()
        holder = {}
        batch = bulk_runner.new_batch(self.engine.brand, "Test Phone 5G", 1, 1, [1, 2], "upi", 0, 1)
        holder["batch"] = batch
        bulk_fill.run_fill_batch(self.engine, "flipkart", batch, [1, 2], 1, 1,
                                 lambda a, q, i, method="": self.req(a, i, q, "upi"), 1,
                                 lambda e, k, b, r: bulk_runner.run_batch(e, k, b, r, run_order=run,
                                                                          sleep=self.sleeper(holder)),
                                 tries_per_profile=2, probe_max=1)
        self.assertEqual(calls, [1, 2], f"profile 1 was tried again after its payment step expired: {calls}")
        first = bulk_runner.items(batch["id"])[0]
        self.assertEqual(first["status"], "FAILED")
        self.assertIn("may exist on Flipkart", first["detail"])
        self.assertIn("My Orders", first["detail"])

    def test_plan_never_uses_that_profile_again_in_the_batch(self):
        run, calls = self.runner()
        holder = {}
        batch = bulk_runner.new_batch(self.engine.brand, "Test Phone 5G", 3, 1, [1, 2], "upi", 0, 3)
        holder["batch"] = batch
        reqs = [self.req(1, 1, method="upi"), self.req(2, 2, method="upi"), self.req(1, 3, method="upi")]
        bulk_runner.run_batch(self.engine, "flipkart", batch, reqs, run_order=run, sleep=self.sleeper(holder))
        self.assertEqual(calls, [1, 2])
        third = bulk_runner.items(batch["id"])[2]
        self.assertEqual(third["status"], "FAILED")
        self.assertIn("not used again", third["detail"])


if __name__ == "__main__":
    unittest.main()
