"""27 Dec 2026 (owner, Phase B): any profile, any delivery address and any saved card for each order inside ONE Buy.

API level only: fake cards on the engine, a temp address book and accounts file; the run thread and every store
pipeline are patched, so nothing is opened and nothing is ordered. Published test card numbers only.
"""
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE / "automation"))
import tests_support  # noqa: F401,E402

_TMP = tempfile.mkdtemp(prefix="dyn_choice_api_")
TEST_LOG = Path(_TMP) / "orders.csv"
os.environ["AUTOMATION_ORDERS_LOG"] = str(TEST_LOG)

from app import app  # noqa: E402
import bulk_runner  # noqa: E402
import delivery_addresses as da  # noqa: E402
import unified_automation as ua  # noqa: E402

NEVER = AssertionError("A REAL checkout pipeline was called in a test!")
REAL_PIPELINES = ("run_flipkart_pipeline", "run_croma_pipeline", "run_generic_store_pipeline", "run_brand_pipeline")

HOME = {"name": "Testraj Singh", "mobile": "9000000001", "house": "Second Floor, AB-12C", "area": "Samplepur Road",
        "landmark": "", "city": "New Delhi", "state": "Delhi", "pincode": "110001", "type": "Home", "label": "Home"}
WORK = {**HOME, "house": "Plot 7, Test Park", "area": "Sector 9", "pincode": "122001", "city": "Gurugram",
        "state": "Haryana", "type": "Work", "label": "Work"}
# published gateway test numbers (never valid on a real store), kept as "real" cards here (no test flag) to exercise the real-card rules
CARDS = [
    {"label": "Visa", "number": "4242424242424242", "expiry": "12/30", "cvv": "123", "last4": "4242", "name": "TEST"},
    {"label": "Master", "number": "5200828282828210", "expiry": "11/30", "cvv": "", "last4": "8210", "name": "TEST"},
    {"label": "Discover", "number": "6011000990139424", "expiry": "10/30", "cvv": "1234", "last4": "9424", "name": "TEST"},
    {"label": "Saved on store", "number": "", "expiry": "", "cvv": "", "last4": "9999", "store_saved_only": True},
]


class Base(unittest.TestCase):
    STORE = "flipkart"

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        accounts = Path(self.tmp.name) / "accounts.json"
        accounts.write_text(json.dumps({s: [{"account": n, "email": f"p{n}@example.com"} for n in (1, 2, 3)]
                                        for s in ("flipkart", "amazon", "croma", "samsung", "vivo")}), encoding="utf-8")
        self.env = mock.patch.dict(os.environ, {"SALEFOX_ADDRESSES": str(Path(self.tmp.name) / "a.json"),
                                                "AUTOMATION_ACCOUNTS_FILE": str(accounts),
                                                "AUTOMATION_ORDERS_LOG": str(TEST_LOG)})
        self.env.start()
        tests_support.reset_order_store(TEST_LOG)
        self.home = da.save(HOME)["id"]
        self.work = da.save(WORK)["id"]
        self.engine = ua.ENGINES[self.STORE]
        self.saved_cards = self.engine.imported_cards
        self.engine.imported_cards = [dict(c) for c in CARDS]
        with self.engine.lock:
            self.engine.state["status"] = "idle"
        self.engine.bulk = None
        self.guards = [mock.patch.object(ua, n, side_effect=NEVER) for n in REAL_PIPELINES]
        for g in self.guards:
            g.start()
        app.config.update(TESTING=True)
        self.client = tests_support.use_authed_client(app).test_client()

    def tearDown(self):
        for g in self.guards:
            g.stop()
        self.engine.imported_cards = self.saved_cards
        self.engine.bulk = None
        with self.engine.lock:
            self.engine.state["status"] = "idle"
        self.env.stop()
        self.tmp.cleanup()

    def body(self, **kw):
        base = {"product_name": "Test Phone 5G", "product_url": "https://www.flipkart.com/test/p/itm1",
                "payment_method": "cards", "card_index": 0, "address_id": self.home, "total_units": 3,
                "units_per_order": 1, "accounts": [1, 2, 3], "confirm_bulk": True, "confirm_total_units": "3",
                "pause_seconds": 0, "fill_mode": True, "tries_per_profile": 2, "max_orders_per_profile": 1,
                "fallback_methods": False}
        base.update(kw)
        return base

    def start(self, **kw):
        with mock.patch.object(ua.threading, "Thread") as thread:
            r = self.client.post(f"/api/automation/{self.STORE}/bulk/start", json=self.body(**kw))
        return r, thread


class ProfilePlanTests(Base):
    def test_simple_buy_needs_no_plan(self):
        r, thread = self.start()
        self.assertEqual(r.status_code, 202, r.get_json())
        make_req = thread.call_args.kwargs["args"][6]
        req = make_req(2, 1, 1)
        self.assertEqual((req["delivery_address"]["id"], req["card_index"], req["card_last4"]), (self.home, 0, "4242"))

    def test_each_profile_gets_its_own_address_and_card(self):
        plan = [{"account": 2, "address_id": self.work, "card_index": 2, "card_last4": "9424"},
                {"account": 3, "address_id": "own"}]
        r, thread = self.start(profile_choices=plan, card_cvv="777")
        self.assertEqual(r.status_code, 202, r.get_json())
        make_req = thread.call_args.kwargs["args"][6]
        one, two, three = make_req(1, 1, 1), make_req(2, 1, 2), make_req(3, 1, 3)
        self.assertEqual((one["delivery_address"]["id"], one["card_index"], one["card_cvv"]), (self.home, 0, "777"))
        # another card never receives the CVV typed for the run's card; it uses its own saved CVV
        self.assertEqual((two["delivery_address"]["id"], two["card_index"], two["card_last4"], two["card_cvv"]),
                         (self.work, 2, "9424", ""))
        self.assertTrue(three["own_address"])
        self.assertIsNone(three["delivery_address"])
        self.assertEqual(three["card_index"], 0)

    def test_same_address_on_two_profiles_is_fine(self):
        plan = [{"account": 1, "address_id": self.work}, {"account": 2, "address_id": self.work}]
        r, thread = self.start(profile_choices=plan)
        self.assertEqual(r.status_code, 202, r.get_json())
        make_req = thread.call_args.kwargs["args"][6]
        self.assertEqual(make_req(1, 1, 1)["delivery_address"]["id"], make_req(2, 1, 2)["delivery_address"]["id"])

    def test_every_bad_choice_is_named_and_nothing_starts(self):
        da.delete(self.work)
        plan = [{"account": 1, "address_id": self.work},           # deleted address
                {"account": 2, "card_index": 7},                     # no such card
                {"account": 5, "address_id": self.home},             # not ticked
                {"account": 3, "card_index": 0}, {"account": 3}]     # twice
        r, thread = self.start(profile_choices=plan)
        self.assertEqual(r.status_code, 400)
        err = r.get_json()["error"]
        self.assertTrue(err.startswith("Nothing was started:"), err)
        for part in ("Profile 1: the chosen delivery address is not in the address book",
                     "Profile 2: the chosen card is not saved", "Profile 5 has its own choice but is not ticked",
                     "Profile 3 has two choices"):
            self.assertIn(part, err)
        thread.assert_not_called()
        self.assertIsNone(self.engine.bulk)

    def test_card_choice_must_fit_the_payment_method(self):
        r, thread = self.start(payment_method="upi", profile_choices=[{"account": 2, "card_index": 1}])
        self.assertEqual(r.status_code, 400)
        self.assertIn("Profile 2: a card was chosen, but this Buy pays by UPI", r.get_json()["error"])
        thread.assert_not_called()

    def test_profile_card_without_any_cvv_is_refused_up_front(self):
        r, thread = self.start(profile_choices=[{"account": 3, "card_index": 1}], card_cvv="777")
        self.assertEqual(r.status_code, 400)
        self.assertTrue(r.get_json()["error"].startswith("Profile 3:"), r.get_json())
        self.assertIn("8210", r.get_json()["error"])
        thread.assert_not_called()

    def test_store_saved_card_by_last4_is_allowed(self):
        r, _ = self.start(profile_choices=[{"account": 2, "card_index": 3}])
        self.assertEqual(r.status_code, 202, r.get_json())

    def test_card_removed_between_plan_and_run(self):
        plan = [{"account": 2, "card_index": 2, "card_last4": "9424"}]
        r, thread = self.start(profile_choices=plan)
        self.assertEqual(r.status_code, 202, r.get_json())
        make_req = thread.call_args.kwargs["args"][6]
        # the list changes after Buy: card 1 removed -> the Discover card moved from index 2 to 1 (same card, new place)
        self.engine.imported_cards = [dict(CARDS[0]), dict(CARDS[2]), dict(CARDS[3])]
        self.assertEqual(make_req(2, 1, 2)["card_index"], 1)
        # the Discover card itself removed -> that profile stops with a clear reason (bulk_fill skips it, others go on)
        self.engine.imported_cards = [dict(CARDS[0]), dict(CARDS[3])]
        with self.assertRaises(ua.CheckoutRequestError) as ctx:
            make_req(2, 1, 2)
        self.assertIn("card ending in 9424 is not saved on this computer any more", str(ctx.exception))
        self.assertEqual(make_req(1, 1, 1)["card_index"], 0)  # other profiles unaffected

    def test_single_start_uses_the_profile_choice(self):
        with mock.patch.object(ua.threading, "Thread"), mock.patch.object(ua, "begin_run", return_value=True) as begin:
            r = self.client.post("/api/automation/flipkart/start", json={
                "product_name": "Test Phone 5G", "payment_method": "cards", "card_index": 0, "account": 2,
                "address_id": self.home, "profile_choices": [{"account": 2, "address_id": self.work, "card_index": 2}]})
        self.assertEqual(r.status_code, 202, r.get_json())
        req = begin.call_args.args[1]
        self.assertEqual((req["delivery_address"]["id"], req["card_last4"]), (self.work, "9424"))

    def test_planned_bulk_uses_choices_per_order(self):
        r, thread = self.start(fill_mode=False, tries_per_profile=None,
                               profile_choices=[{"account": 2, "address_id": self.work}])
        self.assertEqual(r.status_code, 202, r.get_json())
        reqs = thread.call_args.kwargs["args"][3]
        self.assertEqual([q["delivery_address"]["label"] for q in reqs], ["Home", "Work", "Home"])


class OwnAddressTests(Base):
    def test_explicit_own_address_starts_with_a_full_address_book(self):
        r, thread = self.start(address_id="", address_mode="own")
        self.assertEqual(r.status_code, 202, r.get_json())
        req = thread.call_args.kwargs["args"][6](1, 1, 1)
        self.assertTrue(req["own_address"])
        self.assertIsNone(req["delivery_address"])

    def test_no_choice_at_all_is_still_refused(self):
        r, thread = self.start(address_id="")
        self.assertEqual(r.status_code, 400)
        self.assertEqual(r.get_json()["error"], ua.NO_ADDRESS_CHOSEN)
        thread.assert_not_called()

    def test_every_profile_with_its_own_address_needs_no_default(self):
        plan = [{"account": a, "address_id": self.work} for a in (1, 2, 3)]
        r, _ = self.start(address_id="", profile_choices=plan)
        self.assertEqual(r.status_code, 202, r.get_json())

    def test_run_context_carries_the_profiles_own_pins(self):
        req = ua.validate_checkout_request(self.engine, "flipkart", {"product_name": "P", "payment_method": "cod",
                                                                      "account": 2, "address_mode": "own"})
        with mock.patch("account_setup.signin_state", return_value={"address": {"pins": ["110002", "bad"]}}):
            self.assertTrue(ua.begin_run(self.engine, req))
        try:
            ctx = self.engine.run_context
            self.assertEqual((ctx["own_address"], ctx["own_address_pins"], ctx["delivery_address"]), (True, ["110002"], None))
        finally:
            with self.engine.lock:
                self.engine.state["status"] = "idle"


class PaymentMethodRefusalTests(Base):
    STORE = "croma"

    def test_cod_on_a_store_without_cod_is_refused_before_start(self):
        r, thread = self.start(product_url="https://www.croma.com/test/p/1", payment_method="cod")
        self.assertEqual(r.status_code, 400)
        err = r.get_json()["error"]
        self.assertIn("Cash on Delivery is not available on Croma: pay by card", err)
        self.assertIn("Nothing was started", err)
        thread.assert_not_called()


class CvvTests(Base):
    def test_saved_cvv_is_enough(self):
        req = ua.validate_checkout_request(self.engine, "flipkart", {"product_name": "P", "payment_method": "cards",
                                                                      "card_index": 2, "address_id": self.home})
        self.assertEqual((req["card_cvv"], req["card_last4"]), ("", "9424"))

    def test_no_saved_and_no_typed_cvv_is_refused(self):
        with self.assertRaises(ua.CheckoutRequestError) as ctx:
            ua.validate_checkout_request(self.engine, "flipkart", {"product_name": "P", "payment_method": "cards",
                                                                   "card_index": 1, "address_id": self.home})
        self.assertIn("8210", str(ctx.exception))
        req = ua.validate_checkout_request(self.engine, "flipkart", {"product_name": "P", "payment_method": "cards",
                                                                      "card_index": 1, "card_cvv": "321",
                                                                      "address_id": self.home})
        self.assertEqual(req["card_cvv"], "321")

    def test_a_bad_saved_cvv_does_not_count(self):
        self.engine.imported_cards[1]["cvv"] = "12"
        with self.assertRaises(ua.CheckoutRequestError):
            ua.validate_checkout_request(self.engine, "flipkart", {"product_name": "P", "payment_method": "cards",
                                                                   "card_index": 1, "address_id": self.home})

    def test_an_earlier_runs_cvv_never_counts_as_saved(self):
        self.engine.run_context = {"card_cvv": "999"}  # left over from an earlier run on this engine
        with self.assertRaises(ua.CheckoutRequestError):
            ua.validate_checkout_request(self.engine, "flipkart", {"product_name": "P", "payment_method": "cards",
                                                                   "card_index": 1, "address_id": self.home})

    def test_config_says_cvv_saved_truthfully_and_never_the_value(self):
        r = self.client.get("/api/automation/flipkart/config")
        self.assertEqual(r.status_code, 200)
        cards = r.get_json()["cards"]
        self.assertEqual([c["cvv_saved"] for c in cards], [True, False, True, False])
        text = r.get_data(as_text=True)
        self.assertNotIn('"123"', text)
        self.assertNotIn("1234", text)

    def test_bulk_job_database_never_holds_a_cvv(self):
        safe = bulk_runner._safe_request({"card_cvv": "777", "cvv": "1", "backup_cards": [{"card_index": 1, "card_cvv": "2"}],
                                          "profile_choices": [{"account": 2, "card_index": 1, "cvv": "3", "card_cvv": "4"}],
                                          "card_index": 0})
        self.assertEqual(safe, {"backup_cards": [{"card_index": 1}], "profile_choices": [{"account": 2, "card_index": 1}],
                                "card_index": 0})
        nested = bulk_runner._safe_request({"orders": [{"account": 1, "card": {"last4": "4242", "CVV": "1", "cvc": "2",
                                                                               "cvv2": "3", "csc": "4", "security_code": "5"}}]})
        self.assertEqual(nested, {"orders": [{"account": 1, "card": {"last4": "4242"}}]})
        r, _ = self.start(card_cvv="7351", profile_choices=[{"account": 2, "card_index": 2, "card_cvv": "8462"}])
        self.assertEqual(r.status_code, 202, r.get_json())
        bulk_runner._save_job(self.engine.bulk)
        job = bulk_runner.load_job(self.engine.bulk["id"])
        self.assertNotIn("7351", job["request_json"])
        self.assertNotIn("8462", job["request_json"])
        self.assertNotIn("cvv", job["request_json"].lower())

    def test_run_log_never_shows_the_cvv(self):
        req = ua.validate_checkout_request(self.engine, "flipkart", {"product_name": "P", "payment_method": "cards",
                                                                      "card_index": 0, "card_cvv": "7351",
                                                                      "address_id": self.home})
        self.assertTrue(ua.begin_run(self.engine, req))
        try:
            logs = json.dumps(self.engine.state["logs"])
            self.assertIn("card ending 4242", logs)
            self.assertNotIn("7351", logs)
            self.assertNotIn("123", logs.replace("4242", ""))
        finally:
            with self.engine.lock:
                self.engine.state["status"] = "idle"


class ApproveEachOrderTests(Base):
    def test_approve_each_order_default_still_applies_to_every_profile(self):
        with mock.patch("light_mode.approve_each_order", return_value=True):
            r, thread = self.start(payment_method="cod", profile_choices=[{"account": 2, "address_id": self.work}],
                                   auto_approve_cod=None, auto_approve_pay=None)
            self.assertEqual(r.status_code, 202, r.get_json())
            make_req = thread.call_args.kwargs["args"][6]
            for acc in (1, 2):
                req = make_req(acc, 1, acc)
                self.assertFalse(req["auto_approve_cod"])
                self.assertFalse(req["auto_approve_pay"])


if __name__ == "__main__":
    unittest.main()
