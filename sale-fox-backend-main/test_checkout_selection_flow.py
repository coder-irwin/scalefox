"""28 Dec 2026 (owner spec B): the store profile, delivery address and payment profile (saved card or UPI ID) chosen in
the order window are the ones the run uses, on every marketplace (Amazon, Flipkart, JioMart, Croma, Reliance Digital),
and a real order still waits for the person's Approve unless "Approve each order myself" was unticked for that run.

One chain per store, through the app's real code:
  the order window's Buy body (SamsungBulkBotModal.handleFillStart: every Buy goes through it)
  -> POST /api/automation/<store>/bulk/start -> the per-profile request (make_req -> validate_checkout_request)
  -> bulk_runner.run_one_order -> begin_run (run_context) -> the store's REAL pipeline function up to its first
     browser step (engine.launch_browser is stubbed: it records the profile and stops; no Chrome is opened)
  -> payment_systems.handle_platform_payment with the pipeline's own card_index / upi_id arguments (the store's
     processor.process_payment is stubbed: it records the card get_configured_card hands it)
  -> review_guard's final-step pause with this run's context (fake driver: page text / total from the test).
Nothing is opened, nothing is contacted, nothing is ordered. Published gateway test card numbers only; made-up
addresses; a temp settings.json / address book / accounts file."""
import inspect
import json
import os
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock
from unittest.mock import MagicMock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE / "automation"))
import tests_support  # noqa: F401,E402

_TMP = tempfile.mkdtemp(prefix="checkout_selection_")
TEST_LOG = Path(_TMP) / "orders.csv"
os.environ["AUTOMATION_ORDERS_LOG"] = str(TEST_LOG)

from app import app  # noqa: E402
import bulk_runner  # noqa: E402
import delivery_addresses as da  # noqa: E402
import payment_systems  # noqa: E402
import review_guard  # noqa: E402
import unified_automation as ua  # noqa: E402

FRONTEND = HERE.parent / "sale-fox-frontend-main" / "src" / "components" / "SamsungBulkBotModal.jsx"

HOME = {"name": "Testraj Singh", "mobile": "9000000001", "house": "Second Floor, AB-12C", "area": "Samplepur Road",
        "landmark": "", "city": "New Delhi", "state": "Delhi", "pincode": "110001", "type": "Home", "label": "Home"}
WORK = {**HOME, "house": "Plot 7, Test Park", "area": "Sector 9", "pincode": "122001", "city": "Gurugram",
        "state": "Haryana", "type": "Work", "label": "Work"}
# published gateway test numbers (never valid on a real store), without the test flag so the real-card rules apply
CARDS = [
    {"label": "Visa", "number": "4242424242424242", "expiry": "12/30", "cvv": "123", "last4": "4242", "name": "TEST"},
    {"label": "Master", "number": "5200828282828210", "expiry": "11/30", "cvv": "321", "last4": "8210", "name": "TEST"},
    {"label": "Discover", "number": "6011000990139424", "expiry": "10/30", "cvv": "1234", "last4": "9424", "name": "TEST"},
]
STORES = {
    "amazon": ("Amazon", "https://www.amazon.in/Test-Phone/dp/B0TEST0001"),
    "flipkart": ("Flipkart", "https://www.flipkart.com/test-phone/p/itm1?pid=MOBTEST1"),
    "jiomart": ("JioMart", "https://www.jiomart.com/p/electronics/test-phone/600000001"),
    "croma": ("Croma", "https://www.croma.com/test-phone/p/300001"),
    "reliance": ("Reliance Digital", "https://www.reliancedigital.in/product/test-phone-mtest1"),
}
UPI = "testbuyer@okaxis"


class StopAtBrowser(ua.AutomationCancelled):
    """Raised by the stubbed launch_browser: the pipeline got this far with these values; nothing was opened."""


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        tmp = Path(self.tmp.name)
        accounts = tmp / "accounts.json"
        accounts.write_text(json.dumps({s: [{"account": n, "email": f"p{n}@example.com"} for n in (1, 2, 3)]
                                        for s in STORES}), encoding="utf-8")
        # installed app (SCALEFOX_HOME set) with no saved "approve_each_order": the default for end users (ON)
        self.env = mock.patch.dict(os.environ, {"SALEFOX_ADDRESSES": str(tmp / "a.json"),
                                                "AUTOMATION_ACCOUNTS_FILE": str(accounts),
                                                "AUTOMATION_ORDERS_LOG": str(TEST_LOG),
                                                "SALEFOX_SETTINGS_FILE": str(tmp / "settings.json"),
                                                "SCALEFOX_HOME": str(tmp / "Scalefox"),
                                                "AUTOMATION_REQUIRE_FINAL_APPROVAL": "1"})
        self.env.start()
        tests_support.reset_order_store(TEST_LOG)
        self.home = da.save(HOME)["id"]
        self.work = da.save(WORK)["id"]
        self.saved = {}
        for store in STORES:
            engine = ua.ENGINES[store]
            self.saved[store] = engine.imported_cards
            engine.imported_cards = [dict(c) for c in CARDS]
            engine.bulk = None
            with engine.lock:
                engine.state["status"] = "idle"
        app.config.update(TESTING=True)
        self.client = tests_support.use_authed_client(app).test_client()

    def tearDown(self):
        for store, cards in self.saved.items():
            engine = ua.ENGINES[store]
            engine.imported_cards = cards
            engine.bulk = None
            engine.run_context = {}
            with engine.lock:
                engine.state["status"] = "idle"
        self.env.stop()
        self.tmp.cleanup()

    # ---- the order window's Buy body (handleFillStart), filled with this test's choices
    def buy_body(self, store, method, approve_each=True, **kw):
        cards = method == "cards"
        body = {
            "product_name": "Test Phone 5G (Blue, 128 GB)", "product_url": STORES[store][1],
            "fill_mode": True, "fallback_methods": False, "max_orders_per_profile": 1, "tries_per_profile": 2,
            "address_id": self.home, "auto_approve_cod": not approve_each, "auto_approve_pay": not approve_each,
            "expected_price": 19999, "payment_method": method, "upi_id": UPI if method == "upi" else "",
            "bank_name": "", "card_index": 1 if cards else 0, "card_last4": "8210" if cards else None,
            "card_form_check": False, "card_cvv": "", "gst_number": "", "gst_business_name": "",
            "total_units": 2, "units_per_order": 1, "accounts": [2, 3], "confirm_bulk": True,
            "confirm_total_units": "2", "rehearsal": False, "pause_seconds": 5,
        }
        if body["card_last4"] is None:
            body.pop("card_last4")
        body.update(kw)
        return body

    def start_buy(self, store, body):
        with mock.patch.object(ua.threading, "Thread") as thread:
            r = self.client.post(f"/api/automation/{store}/bulk/start", json=body)
        self.assertEqual(r.status_code, 202, (store, r.get_json()))
        args = thread.call_args.kwargs["args"]
        make_req = args[6]
        self.assertEqual(args[3], [2, 3], "the ticked profiles, in order")
        ua.ENGINES[store].bulk = None  # the batch thread was not started (the next Buy in this test may start)
        return make_req

    def run_to_browser(self, store, req):
        """bulk_runner.run_one_order with the real begin_run / pipeline_call / store pipeline; launch_browser stubbed."""
        engine = ua.ENGINES[store]
        seen = {}

        def launch(account, initial_url=None):
            seen.update(account=account, url=initial_url, context=dict(engine.run_context))
            raise StopAtBrowser("test stop before Chrome: nothing opened")

        fn, args = ua._pipeline_target(engine, store, req)
        bound = inspect.signature(fn).bind(*args).arguments
        with mock.patch.object(engine, "launch_browser", side_effect=launch):
            bulk_runner.run_one_order(engine, store, req, "test-batch")
        with engine.lock:
            engine.state["status"] = "idle"
        self.assertEqual(seen.get("account"), req["account"], f"{store}: the pipeline never reached the browser step")
        return seen, bound

    def pay(self, store, bound, context):
        """The pipeline's own payment arguments into handle_platform_payment; the processor records what it gets."""
        engine = ua.ENGINES[store]
        got = {}

        def process_payment(**kw):
            got.update(kw)
            if kw["payment_method"] in ("cards", "card", "credit_debit"):
                got["card"] = payment_systems.get_configured_card(kw["engine"], kw["card_index"], kw["custom_card"])
            return True

        processor = payment_systems.get_payment_system(store)
        engine.run_context = dict(context)
        with mock.patch.object(processor, "process_payment", side_effect=process_payment):
            payment_systems.handle_platform_payment(
                platform=STORES[store][0], driver=MagicMock(), engine=engine, product_name=bound["product_name"],
                payment_method=bound["payment_method"], upi_id=bound.get("upi_id", ""),
                card_index=bound["card_index"])
        return got


def final_page(address):
    return (f"Review your order\nDelivering to Testraj Singh\n{address['house']}, {address['area']}, {address['city']} "
            f"{address['pincode']}\nOrder total ₹19,999\nPlace Order")


def guard_engine(context, brand="Flipkart"):
    engine = MagicMock()
    engine.brand = brand
    engine.lock = threading.Lock()
    engine.state = {"status": "running"}
    engine.final_approved = False
    engine.cancel_event = threading.Event()
    engine.approval_event = threading.Event()
    engine.run_context = dict(context)
    return engine


def fake_original(page):
    def run(command, params):
        script = (params or {}).get("script", "")
        if script == review_guard._TOTAL_JS:
            return {"value": "₹19,999"}
        if "innerText" in script:
            return {"value": page}
        return {"value": "https://checkout.example.invalid/review"}
    return MagicMock(side_effect=run)


class ChosenValuesReachPaymentTests(Base):
    """Profile 2 uses the run's choices (Home, card 8210); profile 3 has its own plan row (Work, card 9424)."""

    def test_card_choices_reach_the_payment_step_on_every_marketplace(self):
        for store in STORES:
            with self.subTest(store=store):
                plan = [{"account": 3, "address_id": self.work, "card_index": 2, "card_last4": "9424"}]
                make_req = self.start_buy(store, self.buy_body(store, "cards", profile_choices=plan))
                for account, address, last4, cvv in ((2, self.home, "8210", "321"), (3, self.work, "9424", "1234")):
                    req = make_req(account, 1, account - 1)
                    seen, bound = self.run_to_browser(store, req)
                    ctx = seen["context"]
                    self.assertEqual((seen["account"], bound["account"], ctx["account"]), (account,) * 3)
                    self.assertEqual(seen["url"], STORES[store][1])
                    self.assertEqual(ctx["delivery_address"]["id"], address)
                    self.assertFalse(ctx["own_address"])
                    self.assertEqual((ctx["payment_method"], ctx["card_last4"]), ("cards", last4))
                    got = self.pay(store, bound, ctx)
                    self.assertEqual(got["payment_method"], "cards")
                    self.assertEqual(got["card"]["last4"], last4, f"{store} profile {account}: another card was used")
                    self.assertEqual(got["card"]["cvv"], cvv, "the card's own saved CVV, never another card's")

    def test_upi_id_reaches_the_payment_step_on_every_marketplace(self):
        for store in STORES:
            with self.subTest(store=store):
                make_req = self.start_buy(store, self.buy_body(store, "upi", address_id=self.work))
                req = make_req(3, 1, 1)
                seen, bound = self.run_to_browser(store, req)
                ctx = seen["context"]
                self.assertEqual((seen["account"], ctx["delivery_address"]["id"]), (3, self.work))
                self.assertEqual((bound["payment_method"], bound["upi_id"], ctx["upi_id"]), ("upi", UPI, UPI))
                self.assertEqual(ctx["card_last4"], "", "a UPI order carries no card")
                got = self.pay(store, bound, ctx)
                self.assertEqual((got["payment_method"], got["upi_id"]), ("upi", UPI))

    def test_card_moved_in_the_list_after_buy_is_still_the_chosen_card(self):
        make_req = self.start_buy("amazon", self.buy_body("amazon", "cards"))
        req = make_req(2, 1, 1)
        engine = ua.ENGINES["amazon"]
        engine.imported_cards = [dict(CARDS[1]), dict(CARDS[0]), dict(CARDS[2])]  # 8210 now at index 0
        self.assertEqual(bulk_runner._card_gone(engine, req), "")
        seen, bound = self.run_to_browser("amazon", req)
        self.assertEqual(self.pay("amazon", bound, seen["context"])["card"]["last4"], "8210")

    def test_own_saved_address_choice_reaches_the_run(self):
        make_req = self.start_buy("flipkart", self.buy_body("flipkart", "upi", address_id="", address_mode="own"))
        seen, _ = self.run_to_browser("flipkart", make_req(2, 1, 1))
        self.assertTrue(seen["context"]["own_address"])
        self.assertIsNone(seen["context"]["delivery_address"])


class ApprovalTests(Base):
    """Installed app, no saved setting: the box is ticked -> every order waits; unticked for the run -> it goes on."""

    def context_for(self, store, method, approve_each):
        make_req = self.start_buy(store, self.buy_body(store, method, approve_each=approve_each))
        seen, _ = self.run_to_browser(store, make_req(2, 1, 1))
        return seen["context"]

    def wait_for_pending(self, engine, seconds=5.0):
        end = time.time() + seconds
        while time.time() < end:
            if engine.state.get("final_pending"):
                return engine.state["final_pending"]
            time.sleep(0.02)
        return None

    def test_box_ticked_every_order_waits_for_approve(self):
        for store in STORES:
            for method in ("cards", "upi") + (("cod",) if store != "croma" else ()):
                with self.subTest(store=store, method=method):
                    ctx = self.context_for(store, method, approve_each=True)
                    self.assertEqual((ctx["auto_approve_cod"], ctx["auto_approve_pay"]), (False, False))
                    engine = guard_engine(ctx, STORES[store][0])
                    out = {}

                    def pause():
                        try:
                            review_guard._pause_for_approval(engine, MagicMock(), fake_original(final_page(HOME)),
                                                             "Place Order")
                            out["returned"] = True
                        except BaseException as exc:  # noqa: BLE001
                            out["error"] = exc
                    t = threading.Thread(target=pause, daemon=True)
                    t.start()
                    pending = self.wait_for_pending(engine)
                    self.assertIsNotNone(pending, f"{store}/{method}: the order did not wait for Approve")
                    self.assertEqual(engine.state["status"], "awaiting_confirmation")
                    self.assertFalse(engine.final_approved)
                    engine.cancel_event.set()  # the person presses Stop
                    t.join(5)
                    self.assertIsInstance(out.get("error"), ua.AutomationCancelled)
                    self.assertFalse(engine.final_approved, "nothing may be placed without the Approve")

    def test_person_approves_the_pause(self):
        ctx = self.context_for("flipkart", "upi", approve_each=True)
        engine = guard_engine(ctx)
        t = threading.Thread(target=review_guard._pause_for_approval,
                             args=(engine, MagicMock(), fake_original(final_page(HOME)), "Place Order"), daemon=True)
        t.start()
        self.assertIsNotNone(self.wait_for_pending(engine))
        engine.approval_event.set()
        t.join(5)
        self.assertTrue(engine.final_approved)

    def test_box_unticked_for_the_run_goes_on_by_itself(self):
        for store in STORES:
            for method in ("cards", "upi") + (("cod",) if store != "croma" else ()):
                with self.subTest(store=store, method=method):
                    ctx = self.context_for(store, method, approve_each=False)
                    engine = guard_engine(ctx, STORES[store][0])
                    review_guard._pause_for_approval(engine, MagicMock(), fake_original(final_page(HOME)), "Place Order")
                    self.assertTrue(engine.final_approved)
                    self.assertIsNone(engine.state.get("final_pending"))

    def test_untick_never_skips_the_wrong_address_or_price_jump_stop(self):
        ctx = self.context_for("amazon", "upi", approve_each=False)
        engine = guard_engine(ctx, "Amazon")
        with self.assertRaises(RuntimeError) as err:  # the page delivers to Work, the order chose Home
            review_guard._pause_for_approval(engine, MagicMock(), fake_original(final_page(WORK)), "Place Order")
        self.assertIn("not the chosen 'Home'", str(err.exception))
        self.assertFalse(engine.final_approved)

        jump = guard_engine({**ctx, "expected_price": 9999}, "Amazon")  # ₹19,999 total vs ₹9,999 searched
        t = threading.Thread(target=review_guard._pause_for_approval,
                             args=(jump, MagicMock(), fake_original(final_page(HOME)), "Place Order"), daemon=True)
        t.start()
        self.assertIsNotNone(self.wait_for_pending(jump), "a price jump must wait for a person")
        self.assertFalse(jump.final_approved)
        jump.cancel_event.set()
        t.join(5)

    def test_unknown_or_non_true_flags_still_wait(self):
        body = self.buy_body("jiomart", "upi")
        body.pop("auto_approve_cod")
        body["auto_approve_pay"] = "true"  # not the JSON true the window sends when unticked
        make_req = self.start_buy("jiomart", body)
        seen, _ = self.run_to_browser("jiomart", make_req(2, 1, 1))
        self.assertEqual((seen["context"]["auto_approve_cod"], seen["context"]["auto_approve_pay"]), (False, False))


class OrderWindowSourceTests(unittest.TestCase):
    """The body used above is the one the order window really sends (every Buy goes through handleFillStart)."""
    SRC = FRONTEND.read_text(encoding="utf-8")

    def test_every_buy_goes_through_the_fill_start(self):
        start = self.SRC[self.SRC.index("const handleStartBot"):]
        self.assertLess(start.index("handleFillStart();"), start.index("fetch("))

    def test_fill_start_sends_the_chosen_values(self):
        body = self.SRC[self.SRC.index("const handleFillStart"):]
        body = body[:body.index("JSON.stringify({") + 4000]
        for key in ("address_id: deliverTo || undefined", 'address_mode: deliverTo === "" ? "own" : undefined',
                    "profile_choices: profileChoices.length ? profileChoices : undefined",
                    'upi_id: paymentMethod === "upi" ? upiId.trim() : ""', "card_index: selectedCardIndex",
                    "card_last4: selectedCardLast4 || undefined", "accounts: order",
                    "auto_approve_cod: !bulkRehearsal && !approveEach", "auto_approve_pay: !bulkRehearsal && !approveEach"):
            self.assertIn(key, body)


if __name__ == "__main__":
    unittest.main()
