"""27 Dec 2026 (owner, Phase B): per-order address / card while the Buy runs. Fake order functions only (the store
pipelines are patched to fail the test if called): bulk rows show the address + card (last 4) each order used, a card
removed after Buy stops only its order, a profile signed out mid-checkout says "sign in again" and the others go on,
an address missing on SOME profiles is added per profile, and an unpaid order left on vivo / OPPO / Mi is reported on
the Orders row and that profile is never tried again. The final-page check for "each profile's own saved address"."""
import os
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock
from unittest.mock import MagicMock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE / "automation"))
import tests_support  # noqa: F401,E402

_TMP = tempfile.mkdtemp(prefix="dyn_choice_runs_")
TEST_LOG = Path(_TMP) / "orders.csv"
os.environ["AUTOMATION_ORDERS_LOG"] = str(TEST_LOG)

import bulk_fill  # noqa: E402
import bulk_runner  # noqa: E402
import delivery_addresses as da  # noqa: E402
import order_log  # noqa: E402
import review_guard  # noqa: E402
import unified_automation as ua  # noqa: E402

NEVER = AssertionError("A REAL checkout pipeline was called in a test!")
REAL_PIPELINES = ("run_flipkart_pipeline", "run_croma_pipeline", "run_generic_store_pipeline", "run_brand_pipeline")
HOME = {"id": "A-home", "label": "Home", "pincode": "110001", "house": "Second Floor, AB-12C"}
WORK = {"id": "A-work", "label": "Work", "pincode": "122001", "house": "Plot 7"}
CARDS = [{"label": "Visa", "number": "4242424242424242", "expiry": "12/30", "cvv": "123", "last4": "4242"},
         {"label": "Master", "number": "5200828282828210", "expiry": "11/30", "cvv": "321", "last4": "8210"}]


class RunBase(unittest.TestCase):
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
        self.engine.run_context = {}
        with self.engine.lock:
            self.engine.state["status"] = "idle"

    def tearDown(self):
        for g in self.guards:
            g.stop()
        self.engine.imported_cards = self.saved_cards
        self.engine.run_context = {}
        self.engine.bulk = None
        with self.engine.lock:
            self.engine.state["status"] = "idle"
        tests_support.reset_order_store(TEST_LOG)
        self.env.stop()

    def req(self, account, index, address=None, card=0, own=False, method="cards", quantity=1):
        return {"account": account, "quantity": quantity, "product_name": "Test Phone", "payment_method": method,
                "card_index": card, "card_last4": CARDS[card]["last4"] if method == "cards" else "",
                "delivery_address": address, "own_address": own, "_index": index}

    def batch(self, n, method="cards"):
        return bulk_runner.new_batch(self.engine.brand, "Test Phone", n, 1, [1, 2, 3], method, 0, n)


def fake_store(outcomes):
    """run_order replacement: outcome per account: 'completed' or (status, reason[, run_context extras])."""
    calls = []

    def run_order(engine, brand_key, req, tag):
        calls.append(dict(req))
        got = outcomes.get(req["account"], "completed")
        status, reason, extra = (got, f"fake order -> {got}", {}) if isinstance(got, str) else (got + ({},))[:3]
        engine.run_context = {"account": req["account"], **extra}
        engine.state["status"] = status
        engine.state["notification"] = {"reason": reason}
        return status

    run_order.calls = calls
    return run_order


class BulkRowsTests(RunBase):
    def test_each_row_shows_its_address_and_card(self):
        batch = self.batch(3)
        reqs = [self.req(1, 1, HOME, 0), self.req(2, 2, WORK, 1), self.req(3, 3, None, 0, own=True)]
        run = fake_store({})
        bulk_runner.run_batch(self.engine, "flipkart", batch, reqs, run_order=run, sleep=lambda _s: None)
        self.assertEqual(batch["status"], "completed", batch["message"])
        view = bulk_runner.public_view(batch)
        rows = {it["idx"]: (it["address"], it["card_last4"]) for it in view["items"]}
        self.assertEqual(rows, {1: ("Home (110001)", "4242"), 2: ("Work (122001)", "8210"),
                                3: ("Profile's own saved address", "4242")})
        self.assertEqual([(r["address"], r["card_last4"]) for r in batch["results"]], list(rows.values()))
        self.assertNotIn("123", str(view["items"]).replace("4242", ""))  # never a CVV, never a full number
        self.assertNotIn("4242424242424242", str(view))

    def test_upi_rows_show_no_card(self):
        batch = self.batch(1, "upi")
        bulk_runner.run_batch(self.engine, "flipkart", batch, [self.req(1, 1, HOME, method="upi")],
                              run_order=fake_store({}), sleep=lambda _s: None)
        self.assertEqual(bulk_runner.public_view(batch)["items"][0]["card_last4"], "")

    def test_card_removed_after_buy_stops_only_that_order(self):
        batch = self.batch(3)
        reqs = [self.req(1, 1, HOME, 0), self.req(2, 2, HOME, 1), self.req(3, 3, HOME, 0)]
        self.engine.imported_cards = [dict(CARDS[0])]  # the Master card was removed from Account Setup meanwhile
        run = fake_store({})
        bulk_runner.run_batch(self.engine, "flipkart", batch, reqs, run_order=run, sleep=lambda _s: None)
        self.assertEqual([c["account"] for c in run.calls], [1, 3])  # profile 2 never opened the store
        items = {it["idx"]: it for it in bulk_runner.items(batch["id"])}
        self.assertEqual(items[2]["status"], "FAILED")
        self.assertIn("card ending in 8210 is not saved on this computer any more", items[2]["detail"])
        self.assertTrue(bulk_fill.CARD_NOT_SAVED.search(items[2]["detail"]))  # fill mode: next profile
        self.assertEqual((items[1]["status"], items[3]["status"]), ("CONFIRMED", "CONFIRMED"))

    def test_card_moved_in_the_list_is_still_the_same_card(self):
        batch = self.batch(1)
        self.engine.imported_cards = [dict(CARDS[1]), dict(CARDS[0])]  # order changed: 4242 is index 1 now
        run = fake_store({})
        bulk_runner.run_batch(self.engine, "flipkart", batch, [self.req(1, 1, HOME, 0)], run_order=run,
                              sleep=lambda _s: None)
        self.assertEqual(run.calls[0]["card_index"], 1)
        self.assertEqual(batch["results"][0]["card_last4"], "4242")


class FillTests(RunBase):
    def setUp(self):
        super().setUp()
        self.answers = tempfile.TemporaryDirectory()  # learned item limits never leak between tests
        self.answers_env = mock.patch.dict(os.environ, {"SALEFOX_STORE_ANSWERS": os.path.join(self.answers.name, "a.json")})
        self.answers_env.start()

    def tearDown(self):
        self.answers_env.stop()
        self.answers.cleanup()
        super().tearDown()

    def fill(self, outcomes, profiles, total, probe_max=1, store=None):
        batch = bulk_runner.new_batch(self.engine.brand, "Test Phone", total, probe_max, profiles, "cards", 0, total)
        run = fake_store(outcomes)
        reqs = {1: self.req(1, 0, HOME), 2: self.req(2, 0, WORK, 1), 3: self.req(3, 0, HOME)}

        def make_req(account, quantity, index, method=""):
            return {**reqs[account], "quantity": quantity}

        def run_batch(engine, brand_key, b, order_reqs):
            return bulk_runner.run_batch(engine, brand_key, b, order_reqs, run_order=run, sleep=lambda _s: None)
        engine = ua.ENGINES[store] if store else self.engine
        with mock.patch.object(engine, "imported_cards", [dict(c) for c in CARDS]), \
                mock.patch.object(bulk_runner, "_save_job"), mock.patch.object(bulk_runner, "_ensure_items"), \
                mock.patch.object(bulk_runner, "_set_item"), mock.patch.object(bulk_runner, "_item", return_value=None):
            out = bulk_fill.run_fill_batch(engine, store or "flipkart", batch, profiles, total, 1, make_req, 1,
                                           run_batch, methods=["cards"], start_by_method={"cards": 1},
                                           second_by_method={}, tries_per_profile=2, probe_max=probe_max)
        return out, run

    def test_signed_out_mid_checkout_stops_that_order_and_others_go_on(self):
        reason = ("Flipkart profile 2 is not signed in any more (the store asked to sign in during checkout). "
                  "Sign in again: Account Setup → Flipkart → profile 2, then run it again. Nothing was ordered on this profile.")
        out, run = self.fill({2: ("error", reason)}, [2, 1, 3], 2)
        self.assertEqual(out["status"], "completed", out["message"])
        self.assertEqual([c["account"] for c in run.calls], [2, 1, 3])
        self.assertIn("sign in again", out["results"][0]["detail"].lower())
        self.assertTrue(any("profile 2 is signed out" in line for line in out["fill"]["log"]), out["fill"]["log"])

    def test_older_signed_out_wording_also_says_sign_in_again(self):
        old = "Amazon account 2 is not signed in, and this run's browser is hidden. Nothing was ordered."
        out, run = self.fill({2: ("error", old)}, [2, 1], 1)
        self.assertIn("sign in again in Account Setup", out["results"][0]["detail"])
        self.assertTrue(bulk_fill.SIGNED_OUT.search(out["results"][0]["detail"]))
        self.assertEqual(out["status"], "completed", out["message"])

    def test_address_missing_on_some_profiles_is_added_per_profile(self):
        # profile 2's store account lacks the address: its pipeline adds it (fake) and orders; profile 3's store refuses
        # the new address: that order stops, profile 1 still orders
        refused = "Flipkart did not accept the new address: 'Enter a valid pincode'. The delivery address could not be set. Nothing was ordered."
        out, run = self.fill({3: ("error", refused)}, [2, 3, 1], 2)
        self.assertEqual(out["status"], "completed", out["message"])
        self.assertEqual([c["account"] for c in run.calls], [2, 3, 1])
        self.assertTrue(any("delivery address could not be set" in line for line in out["fill"]["log"]))
        self.assertEqual([r["address"] for r in out["results"]], ["Work (122001)", "Home (110001)", "Home (110001)"])

    def test_unpaid_store_order_never_retries_that_profile(self):
        for signal in ({"unpaid_store_order": {"order_id": "VV1234567", "store": "vivo"}}, {}):
            with self.subTest(signal=bool(signal)):
                reason = ("vivo's payment page did not finish: 'Something went wrong'. An unpaid order may exist "
                          "on vivo.")
                out, run = self.fill({1: ("error", reason, signal)}, [1, 2], 3, probe_max=3, store="vivo")
                tries_on_1 = [c for c in run.calls if c["account"] == 1]
                self.assertEqual(len(tries_on_1), 1)  # never "fewer units" again on the same account
                self.assertEqual(run.calls[1]["account"], 2)
                self.assertEqual(tries_on_1[0]["quantity"], 3)
                self.assertTrue(out["results"][0]["detail"].lower().startswith("unpaid order left on vivo"), out["results"][0])
                self.assertTrue(any("unpaid order left on vivo" in line.lower() and "not tried again" in line
                                    for line in out["fill"]["log"]), out["fill"]["log"])
                if signal:
                    self.assertEqual(out["results"][0]["unpaid_store_order"], {"order_id": "VV1234567", "store": "vivo"})

    def test_marketplace_quantity_refusal_still_steps_down(self):
        out, run = self.fill({}, [1], 1)  # sanity: the normal path is unchanged (one try, placed)
        self.assertEqual(out["status"], "completed")
        refused = "Flipkart kept the quantity at 2, not 3. Nothing was ordered."
        calls = []

        def run_order(engine, brand_key, req, tag):
            calls.append(req["quantity"])
            status = "error" if req["quantity"] > 2 else "completed"
            engine.run_context = {}
            engine.state["status"] = status
            engine.state["notification"] = {"reason": refused if status == "error" else "ok"}
            return status
        batch = bulk_runner.new_batch(self.engine.brand, "Test Phone", 3, 3, [1, 2], "cards", 0, 3)
        with mock.patch.object(bulk_runner, "_save_job"), mock.patch.object(bulk_runner, "_ensure_items"), \
                mock.patch.object(bulk_runner, "_set_item"), mock.patch.object(bulk_runner, "_item", return_value=None), \
                mock.patch.object(bulk_fill, "_save_named_limit"):
            bulk_fill.run_fill_batch(self.engine, "flipkart", batch, [1, 2], 3, 1,
                                     lambda a, q, i, method="": {**self.req(a, 0, HOME), "quantity": q}, 1,
                                     lambda e, k, b, r: bulk_runner.run_batch(e, k, b, r, run_order=run_order,
                                                                              sleep=lambda _s: None),
                                     methods=["cards"], start_by_method={"cards": 3}, second_by_method={},
                                     tries_per_profile=2, probe_max=3)
        self.assertEqual(calls[:2], [3, 2])  # refused 3 -> the same profile tries the named 2


class OrdersRowTests(RunBase):
    STORE = "vivo"

    def record(self, status, title, details, **ctx):
        self.engine.run_context = {"account": 2, "product_name": "vivo T4", "quantity": 1, "payment_method": "cards",
                                   "batch": "", "owner": "", **ctx}
        self.engine.record_order(status, title, details)
        return order_log.read_orders()[-1]

    def test_unpaid_store_order_signal_on_the_orders_row(self):
        row = self.record("error", "Payment failed", "The bank refused the card. Nothing was paid.",
                          unpaid_store_order={"order_id": "VV1234567", "store": "vivo"}, card_last4="8210")
        self.assertEqual(row["status"], "Unpaid on store")
        self.assertEqual(row["status_title"], "Unpaid order left on vivo; it closes by itself.")
        self.assertEqual(row["order_id"], "VV1234567")
        self.assertTrue(row["details"].startswith("Unpaid order left on vivo; it closes by itself."))
        self.assertEqual(row["card_last4"], "8210")

    def test_unpaid_store_order_text_fallback(self):
        row = self.record("error", "Payment failed", "vivo shows an error on its card form; an unpaid order may exist "
                                                     "on vivo (order 2512270001).")
        self.assertEqual(row["status"], "Unpaid on store")

    def test_a_paid_or_test_run_is_never_unpaid(self):
        row = self.record("completed", "Order placed", "Order 2512270002 placed.",
                          unpaid_store_order={"order_id": "x", "store": "vivo"})
        self.assertNotEqual(row["status"], "Unpaid on store")
        row = self.record("error", "Failed", "an unpaid order may exist", rehearsal=True)
        self.assertNotEqual(row["status"], "Unpaid on store")

    def test_marketplace_words_are_not_an_unpaid_brand_order(self):
        flip = ua.ENGINES["flipkart"]
        flip.run_context = {"payment_method": "cod"}
        self.assertIsNone(ua.unpaid_store_order(flip, "error", "an unpaid order may exist"))

    def test_own_address_row_and_card_last4(self):
        row = self.record("error", "Failed", "Stopped before Pay.", own_address=True, card_last4="4242")
        self.assertEqual(row["card_last4"], "4242")
        self.assertIn("own saved address", order_log.readable_address(row["delivery_address"]))


class OwnAddressFinalPageTests(unittest.TestCase):
    """The final page for "each profile's own saved address": one of the account's own PINs, else stop before Pay."""
    PAGE_OWN = "Delivering to Testraj Singh\nFlat 2, 14 Sample Lane, New Delhi 110002\nPlace your order"
    PAGE_OTHER = "Delivering to Testraj Singh\nPlot 7, Test Park, Gurugram 122001\nPlace your order"

    def final(self, page, pins, chosen=None, quantity=1):
        engine = MagicMock()
        engine.brand = "Amazon"
        engine.lock = threading.Lock()
        engine.state = {}
        engine.final_approved = False
        engine.cancel_event = threading.Event()
        engine.approval_event = threading.Event()
        engine.run_context = {"quantity": quantity, "payment_method": "cod", "auto_approve_cod": True, "auto_approve_pay": True,
                              "delivery_address": chosen, "own_address": chosen is None, "own_address_pins": pins, "account": 2}

        def run(command, params):
            script = (params or {}).get("script", "")
            if script == review_guard._TOTAL_JS:
                return {"value": "₹19,999"}
            if "innerText" in script:
                return {"value": page}
            return {"value": "https://www.amazon.in/checkout/p/x/spc"}
        return engine, MagicMock(side_effect=run)

    def test_own_pin_goes_on(self):
        engine, original = self.final(self.PAGE_OWN, ["110002", "110003"])
        review_guard._pause_for_approval(engine, MagicMock(), original, "Place your order")
        self.assertTrue(engine.final_approved)

    def test_another_pin_stops_before_pay(self):
        engine, original = self.final(self.PAGE_OTHER, ["110002"])
        with self.assertRaises(RuntimeError) as ctx:
            review_guard._pause_for_approval(engine, MagicMock(), original, "Place your order")
        self.assertIn("not one of this profile's own saved addresses", str(ctx.exception))
        self.assertIn("nothing was paid", str(ctx.exception))
        self.assertFalse(engine.final_approved)

    def test_unknown_pins_are_not_compared(self):
        engine, original = self.final(self.PAGE_OTHER, [])
        review_guard._pause_for_approval(engine, MagicMock(), original, "Place your order")
        self.assertTrue(engine.final_approved)

    def test_wrong_quantity_still_stops_first(self):
        engine, original = self.final(self.PAGE_OWN + "\nQty: 1", ["110002"], quantity=3)
        with mock.patch.object(review_guard, "quantity_mismatch", return_value="The final page shows 1, not 3."):
            with self.assertRaises(RuntimeError) as ctx:
                review_guard._pause_for_approval(engine, MagicMock(), original, "Place your order")
        self.assertIn("not 3", str(ctx.exception))

    def test_chosen_address_path_unchanged(self):
        engine, original = self.final(self.PAGE_OTHER, ["122001"],
                                      chosen={"label": "Home", "pincode": "110001", "house": "Second Floor, AB-12C"})
        with self.assertRaises(RuntimeError) as ctx:
            review_guard._pause_for_approval(engine, MagicMock(), original, "Place your order")
        self.assertIn("not the chosen 'Home'", str(ctx.exception))

    def test_helper(self):
        self.assertIsNone(da.own_address_mismatch(["Deliver to x 110002"], ["110002"]))
        self.assertIsNone(da.own_address_mismatch([], ["110002"]))
        self.assertIsNone(da.own_address_mismatch(["Deliver to x 110009"], []))
        self.assertIn("PIN 110002", da.own_address_mismatch(["Deliver to x 110009"], ["110002"]))
        self.assertEqual(da.choice_label(None, True), "Profile's own saved address")
        self.assertEqual(da.choice_label({"label": "Home 110001", "pincode": "110001"}), "Home 110001")


if __name__ == "__main__":
    unittest.main()
