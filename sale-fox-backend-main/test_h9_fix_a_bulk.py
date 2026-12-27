"""H9 dashboard E2E findings F7, F8, F12 (bulk side), F13 (27 Dec 2026). Fake order functions only; nothing is opened.
F7:  a 3-hour profile skip recorded after an ADDRESS failure carried over to the next Buy with ANOTHER address; the end
     message did not name the skipped profiles.
F8:  a card removed after Buy (make_req refused profile 2) left no bulk row, and the end message said 'Sign in more
     profiles or choose another payment method'.
F12: raw Selenium text in a unit's detail reached the bulk row.
F13: after a failed card on vivo / Mi the window said 'may have been submitted but was not confirmed, and My Orders could
     not be read' while the row said 'Unpaid order left on vivo'."""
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

_TMP = tempfile.mkdtemp(prefix="h9a_bulk_")
TEST_LOG = Path(_TMP) / "orders.csv"
os.environ["AUTOMATION_ORDERS_LOG"] = str(TEST_LOG)

import bulk_fill  # noqa: E402
import bulk_runner  # noqa: E402
import unified_automation as ua  # noqa: E402

NEVER = AssertionError("A REAL checkout pipeline was called in a test!")
REAL_PIPELINES = ("run_flipkart_pipeline", "run_croma_pipeline", "run_generic_store_pipeline", "run_brand_pipeline")
HOME = {"id": "addr-home", "label": "Home Delhi", "name": "Testraj Singh", "pincode": "110001"}
OFFICE = {"id": "addr-office", "label": "Office Mumbai", "name": "Priya Testkar", "pincode": "400069"}
RAW = ("Message: element not interactable\n  (Session info: chrome=159.0.8154.113); For documentation on this error, "
       "please visit: https://www.selenium.dev/documentation/webdriver/troubleshooting/errors")


class Blocks(unittest.TestCase):
    """F7: the skip list."""

    def setUp(self):
        self.path = Path(tempfile.mkdtemp(prefix="h9a_blocks_")) / "profile_blocks.json"
        self.p = mock.patch.object(bulk_fill, "_blocks_path", lambda: self.path)
        self.e = mock.patch.dict(os.environ, {"SALEFOX_PROFILE_BLOCKS_OFF": ""})
        self.p.start(); self.e.start()

    def tearDown(self):
        self.p.stop(); self.e.stop()

    ADDR_FAIL = ("order 1: profile 1: the delivery address could not be set (Amazon's checkout does not show the chosen "
                 "address (Home Delhi) after choosing it. Nothing was ordered.); next profile.")

    def test_address_failure_skips_only_the_same_address(self):
        bulk_fill._record_blocks("amazon", [self.ADDR_FAIL], {1: bulk_fill.address_key({"delivery_address": HOME})},
                                 {1: "Home Delhi (110001)"})
        office = lambda p: bulk_fill.address_key({"delivery_address": OFFICE})  # noqa: E731
        home = lambda p: bulk_fill.address_key({"delivery_address": HOME})  # noqa: E731
        self.assertEqual(bulk_fill._skip_known_blocked("amazon", [1, 2], [], address_of=office), [1, 2])
        log = []
        self.assertEqual(bulk_fill._skip_known_blocked("amazon", [1, 2], log, address_of=home), [2])
        self.assertIn("profile 1 skipped", log[0])
        self.assertIn("Home Delhi", log[0])
        # the address the profile will use is unknown: it is tried (never skipped on a guess)
        self.assertEqual(bulk_fill._skip_known_blocked("amazon", [1, 2], []), [1, 2])

    def test_address_failure_without_a_known_address_is_not_recorded(self):
        bulk_fill._record_blocks("amazon", [self.ADDR_FAIL])
        self.assertEqual(bulk_fill._load_blocks(), {})

    def test_profile_wide_reasons_still_skip_every_address(self):
        bulk_fill._record_blocks("croma", ["order 1: profile 3 cannot take this order (Croma did not show its OTP "
                                           "screen after the login ID was entered); next profile."],
                                 {3: bulk_fill.address_key({"delivery_address": HOME})})
        office = lambda p: bulk_fill.address_key({"delivery_address": OFFICE})  # noqa: E731
        self.assertEqual(bulk_fill._skip_known_blocked("croma", [3, 4], [], address_of=office), [4])

    def run_buy(self, address, store_fails_home=True):
        """One one-box Buy on profiles 1-2 delivering to `address`; profile 1 cannot take Home Delhi."""
        tried, items = [], {}

        def rb(engine, k, batch, reqs):
            r = reqs[0]
            tried.append(r["account"])
            bad = store_fails_home and r["account"] == 1 and r["delivery_address"]["id"] == HOME["id"]
            st, d = (("FAILED", "Amazon's checkout does not show the chosen address (Home Delhi) after choosing it. "
                                "Nothing was ordered.") if bad else ("CONFIRMED", "ok"))
            items[r["_index"]] = {"status": st, "detail": d}
            batch["results"].append({"account": r["account"], "state": st, "detail": d})
            return batch
        batch = {"id": f"B-h9a-{len(str(address))}", "_stop": threading.Event(), "results": [], "orders_done": 0,
                 "units_done": 0}
        with mock.patch.object(bulk_runner, "_item", side_effect=lambda j, i: items.get(i)), \
                mock.patch.object(bulk_runner, "_save_job"):
            out = bulk_fill.run_fill_batch(mock.MagicMock(), "amazon", batch, [1, 2], 2, 1,
                                           lambda a, q, i, method="": {"account": a, "quantity": q,
                                                                       "delivery_address": address}, 1, rb,
                                           tries_per_profile=1, probe_max=1)
        return tried, out

    def test_next_buy_with_another_address_tries_the_profile_again(self):
        tried, _ = self.run_buy(HOME)
        self.assertEqual(tried[0], 1)
        tried, out = self.run_buy(OFFICE, store_fails_home=False)
        self.assertEqual(tried, [1, 2], "profile 1 was skipped for an address this Buy does not use")
        self.assertEqual(out["status"], "completed", out["message"])

    def test_same_address_next_buy_skips_and_names_the_profile(self):
        self.run_buy(HOME)
        tried, out = self.run_buy(HOME)
        self.assertNotIn(1, tried)
        self.assertIn("profile 1", out["message"])
        self.assertIn("skipped", out["message"].lower())


class Base(unittest.TestCase):
    STORE = "amazon"

    def setUp(self):
        self.env = mock.patch.dict(os.environ, {"AUTOMATION_ORDERS_LOG": str(TEST_LOG)})
        self.env.start()
        tests_support.reset_order_store(TEST_LOG)
        self.guards = [mock.patch.object(ua, n, side_effect=NEVER) for n in REAL_PIPELINES]
        for g in self.guards:
            g.start()
        self.engine = ua.ENGINES[self.STORE]
        self.saved_driver = self.engine.driver
        self.engine.run_context = {}
        self.engine.final_approved = False
        self.engine.state["upi"] = None
        with self.engine.lock:
            self.engine.state["status"] = "idle"

    def tearDown(self):
        for g in self.guards:
            g.stop()
        self.engine.driver = self.saved_driver
        self.engine.run_context = {}
        self.engine.final_approved = False
        self.engine.state["upi"] = None
        self.engine.bulk = None
        with self.engine.lock:
            self.engine.state["status"] = "idle"
        tests_support.reset_order_store(TEST_LOG)
        self.env.stop()

    def req(self, account, index, quantity=1, method="cod"):
        return {"account": account, "quantity": quantity, "product_name": "Test Phone 5G", "payment_method": method,
                "card_index": 0, "card_last4": "", "_index": index}


def fake_order(outcomes, approved=True):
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


class RemovedCardRow(Base):
    """F8: H9 amazon_card_removed - profile 2's card was removed from Account Setup after Buy."""
    GONE = ("Profile 2: The card ending in 1000 is not saved on this computer any more (it was removed from Account "
            "Setup → Cards after it was chosen). Choose the card again. Nothing was ordered.")

    def test_removed_card_leaves_a_failed_row_and_a_true_end_message(self):
        run = fake_order({})

        def make_req(a, q, i, method=""):
            if a == 2:
                raise ua.CheckoutRequestError(self.GONE)
            return self.req(a, i, q)
        batch = bulk_runner.new_batch(self.engine.brand, "Test Phone 5G", 2, 1, [1, 2], "cod", 0, 2)
        bulk_fill.run_fill_batch(self.engine, "amazon", batch, [1, 2], 2, 1, make_req, 1,
                                 lambda e, k, b, r: bulk_runner.run_batch(e, k, b, r, run_order=run,
                                                                          sleep=lambda _s: None),
                                 tries_per_profile=2, probe_max=1)
        self.assertEqual([c["account"] for c in run.calls], [1])     # profile 2 never opened
        rows = {it["account"]: it for it in bulk_runner.items(batch["id"])}
        self.assertEqual(rows[1]["status"], "CONFIRMED")
        self.assertIn(2, rows, "no bulk row for the profile whose card was removed")
        self.assertEqual(rows[2]["status"], "FAILED")
        self.assertIn("card ending in 1000", rows[2]["detail"])
        res = [r for r in batch["results"] if r.get("account") == 2]
        self.assertEqual(res[0]["state"], "FAILED")
        self.assertEqual(res[0]["error_code"], "card_not_saved")
        msg = batch["message"]
        self.assertEqual(batch["status"], "failed")
        self.assertNotIn("Sign in more profiles", msg)
        self.assertNotIn("every profile was tried", msg)
        self.assertIn("1 of 2 units placed", msg)
        self.assertIn("profile 2", msg)
        self.assertIn("card ending in 1000", msg)


class RawSeleniumDetail(Base):
    """F12 (bulk side): a raw Selenium detail never reaches the bulk row."""

    def test_raw_detail_is_plain_in_the_row(self):
        run = fake_order({1: ("error", RAW)}, approved=False)
        batch = bulk_runner.new_batch(self.engine.brand, "Test Phone 5G", 1, 1, [1], "cod", 0, 1)
        bulk_runner.run_batch(self.engine, "amazon", batch, [self.req(1, 1)], run_order=run, sleep=lambda _s: None)
        row = bulk_runner.items(batch["id"])[0]
        self.assertEqual(row["status"], "FAILED")
        for bad in ("Message:", "Session info", "selenium.dev"):
            self.assertNotIn(bad, row["detail"])
            self.assertNotIn(bad, batch["results"][-1]["detail"])
            self.assertNotIn(bad, batch["message"])


class UnpaidSentenceMatchesRow(Base):
    """F13: H9 vivo / Mi card refused after the store created the order (adapter said it in words only)."""
    STORE = "vivo"
    REASON = ("Vivo did not take the payment (card ending 4242): it says 'Payment failed'. The Vivo order number "
              "V261212884865 exists unpaid: pay it from Vivo's My Orders (To Pay) or in the live view. Nothing was paid.")

    def test_window_sentence_says_unpaid_order_left(self):
        run = fake_order({1: ("error", self.REASON)}, approved=True)
        batch = bulk_runner.new_batch(self.engine.brand, "Test Phone 5G", 1, 1, [1], "cards", 0, 1)
        with mock.patch.object(bulk_runner, "verify_unconfirmed", return_value=("unknown", "")) as verify:
            bulk_runner.run_batch(self.engine, "vivo", batch, [self.req(1, 1, method="cards")], run_order=run,
                                  sleep=lambda _s: None)
        row = bulk_runner.items(batch["id"])[0]
        self.assertIn("unpaid order left on vivo", row["detail"].lower())
        msg = batch["message"]
        self.assertNotIn("My Orders could not be read", msg)
        self.assertNotIn("may have been submitted", msg)
        self.assertIn("unpaid order left on vivo", msg.lower())
        self.assertIn("V261212884865", msg)
        verify.assert_not_called()   # the store already said the order exists unpaid: never read as 'confirmed'


if __name__ == "__main__":
    unittest.main()
