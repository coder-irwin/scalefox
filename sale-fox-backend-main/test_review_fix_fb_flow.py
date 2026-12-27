"""27 Dec 2026 (edge-case review fixes, fixer FB): checkout-flow messages and requests.

- R1-C4 / R2 #23: once a final button was pressed (approved, or noted with the approval pause off), an error never
  says "Nothing was ordered" / "start again": the order may exist, check My Orders. A store refusal known to leave no
  order keeps its words. After a final press a lost window keeps the browser (FA: Samsung's QR after Place Order).
- R5-F2 / R2 #6: Re-buy carries the original order's card (by last 4 -> today's index; refused when gone) and address
  (address book id / own) - proven with a REAL HTTP request to the app's own server (the route calls /bulk/start).
- R5-F1: Flipkart's product-page address check (_same_house) uses delivery_addresses.same_house and needs the PIN
  where the text shows one.
- R1-B11: a signed-out Flipkart profile in a hidden window stops at once ("sign in again"); no OTP is requested.
- FA: validate_checkout_request carries guest_checkout (explicit only) and refuses Apple with "own saved address".
Fake drivers / engines; the app runs on 127.0.0.1 at a port of this module's band (7150-7199). Nothing is ordered."""
import json
import os
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE / "automation"))
import tests_support  # noqa: F401,E402

_TMP = tempfile.mkdtemp(prefix="fb_flow_")
TEST_LOG = Path(_TMP) / "orders.csv"
os.environ["AUTOMATION_ORDERS_LOG"] = str(TEST_LOG)

import bulk_fill  # noqa: E402
import delivery_addresses as da  # noqa: E402
import order_log  # noqa: E402
import unified_automation as ua  # noqa: E402

NEVER = AssertionError("A REAL checkout pipeline was called in a test!")
REAL_PIPELINES = ("run_flipkart_pipeline", "run_croma_pipeline", "run_generic_store_pipeline", "run_brand_pipeline")
PORT_BAND = (7150, 7200)
HOME = {"name": "Testraj Singh", "mobile": "9000000001", "house": "Second Floor, AB-12C", "area": "Samplepur Road",
        "landmark": "", "city": "New Delhi", "state": "Delhi", "pincode": "110001", "type": "Home", "label": "Home"}
# published gateway test numbers (never valid on a real store), no test flag: they exercise the real-card rules
CARDS = [
    {"label": "Visa", "number": "4242424242424242", "expiry": "12/30", "cvv": "123", "last4": "4242", "name": "TEST"},
    {"label": "Master", "number": "5200828282828210", "expiry": "11/30", "cvv": "321", "last4": "8210", "name": "TEST"},
    {"label": "Discover", "number": "6011000990139424", "expiry": "10/30", "cvv": "1234", "last4": "9424", "name": "TEST"},
]


def bare_engine(brand="Amazon", **attrs):
    engine = ua.AutomationEngine.__new__(ua.AutomationEngine)
    engine.brand = brand
    engine.lock = threading.Lock()
    engine.state = {"logs": []}
    engine.cancel_event = threading.Event()
    engine.run_context = {}
    engine.driver = None
    engine.driver_account = None
    for k, v in attrs.items():
        setattr(engine, k, v)
    return engine


class AfterFinalPressMessages(unittest.TestCase):
    RAW = {
        "renderer": "Message: timeout: Timed out receiving message from renderer: 44.986\n  (Session info)",
        "stale": "Message: stale element reference: stale element not found",
        "window": "Message: no such window: target window already closed",
        "net": "Message: unknown error: net::ERR_NAME_NOT_RESOLVED",
        "store": "Amazon did not open the bank page for the card ending in 1111: its page says 'Payment declined'. "
                 "Nothing was ordered or paid. Check the card.",
    }

    def run_error(self, engine, error):
        with mock.patch.object(ua.AutomationEngine, "log"), mock.patch.object(ua.AutomationEngine, "record_order"), \
                mock.patch.object(ua.chrome_session, "stop_service") as stop, \
                mock.patch("run_journal.on_failure", return_value=None):
            engine.handle_pipeline_error(error)
        return engine.state["error"], stop

    def test_after_an_approved_press_no_error_says_nothing_was_ordered(self):
        for name, raw in self.RAW.items():
            with self.subTest(name=name):
                msg, _ = self.run_error(bare_engine(final_approved=True), RuntimeError(raw))
                self.assertNotRegex(msg, r"(?i)nothing (new )?was ordered|start again")
                self.assertIn("may exist", msg)
                self.assertIn("My Orders", msg)

    def test_a_press_noted_with_approval_off_counts_too(self):
        engine = bare_engine(final_approved=False)
        engine.run_context = {"final_pressed": "Place Order"}
        msg, _ = self.run_error(engine, RuntimeError(self.RAW["renderer"]))
        self.assertNotIn("Nothing was ordered", msg)
        self.assertIn("may exist", msg)

    def test_before_any_final_press_the_words_are_unchanged(self):
        msg, _ = self.run_error(bare_engine(), RuntimeError(self.RAW["renderer"]))
        self.assertIn("Nothing was ordered", msg)

    def test_a_store_refusal_known_to_leave_no_order_keeps_its_words(self):
        err = RuntimeError("Reliance Digital does not deliver this product to the PIN code 110001 right now (Reliance "
                           "said so after Pay Now). Nothing was ordered or paid.")
        err.nothing_ordered = True
        msg, _ = self.run_error(bare_engine("Reliance Digital", final_approved=True), err)
        self.assertIn("Nothing was ordered or paid", msg)

    def test_brand_store_says_unpaid_and_keeps_the_browser_after_the_final_press(self):
        class Driver:  # the Place Order tab is gone; the store's payment (QR) window is still open
            window_handles = ["qr-window"]
            def __init__(self): self.switched = []; self.switch_to = self
            def window(self, h): self.switched.append(h)
            @property
            def current_url(self): raise RuntimeError("no such window")
        driver = Driver()
        engine = bare_engine("Samsung", final_approved=True, driver=driver)
        msg, stop = self.run_error(engine, RuntimeError(self.RAW["window"]))
        self.assertIn("an order may exist unpaid on Samsung", msg)
        self.assertIs(engine.driver, driver)
        self.assertEqual(driver.switched, ["qr-window"])
        stop.assert_not_called()
        # before a final press a lost window is still let go
        engine = bare_engine("Samsung", driver=Driver())
        self.run_error(engine, RuntimeError(self.RAW["window"]))
        self.assertIsNone(engine.driver)


class TestOnlyAddressStopIsRehearsed(unittest.TestCase):
    """FC: a vivo / OPPO / Mi Test-only run fills the add-address form and closes it WITHOUT saving; that expected stop
    is recorded as 'Rehearsed' with the store step's note, not 'Failed'."""
    NOTE = ("Test only (rehearsal finished before saving): vivo's add-address form was filled and closed without "
            "saving; nothing was added to the store account. Nothing was ordered.")

    def run_error(self, engine):
        with mock.patch.object(ua.AutomationEngine, "log"), \
                mock.patch.object(ua.AutomationEngine, "record_order") as record, \
                mock.patch("run_journal.on_failure", return_value=None):
            engine.handle_pipeline_error(RuntimeError(self.NOTE))
        return record

    def test_rehearsal_stop_before_saving_is_rehearsed(self):
        engine = bare_engine("Vivo")
        engine.run_context = {"rehearsal": True}
        record = self.run_error(engine)
        record.assert_called_once_with("rehearsed", "Rehearsed (Test only)", self.NOTE)
        self.assertEqual(engine.state["status"], "cancelled")
        self.assertIsNone(engine.state["error"])
        self.assertEqual(engine.state["notification"]["status"], "Rehearsal passed")

    def test_the_same_words_on_a_real_order_stay_a_failure(self):
        engine = bare_engine("Vivo")
        record = self.run_error(engine)
        self.assertEqual(record.call_args[0][0], "error")


class FlipkartPdpSameHouse(unittest.TestCase):
    CHOSEN = {"house": "Flat 12, Green Towers", "pincode": "560034", "label": "Home"}

    def test_digits_inside_a_phone_or_another_pin_are_not_the_house(self):
        self.assertFalse(ua._same_house(self.CHOSEN, "Ravi K, Flat 21, Blue Heights, Koramangala, Bengaluru 560034 "
                                                     "Phone number: 9876543212"))
        self.assertFalse(ua._same_house(self.CHOSEN, "Flat 12, Green Towers, Pune 411012"))   # another city's PIN
        self.assertFalse(ua._same_house(self.CHOSEN, "Flat 125, Green Towers, Bengaluru"))

    def test_the_chosen_house_still_matches_with_or_without_a_pin(self):
        self.assertTrue(ua._same_house(self.CHOSEN, "Testraj, Flat 12, Green Towers, Bengaluru"))
        self.assertTrue(ua._same_house(self.CHOSEN, "Testraj, Flat 12, Green Towers, Bengaluru 560034"))


class FlipkartSignedOutInAHiddenWindow(unittest.TestCase):
    def engine(self):
        e = mock.MagicMock()
        e.run_context = {"account": 3}
        e.show_browser = False
        e.login_email.return_value = "p3@example.com"
        e.lock = threading.Lock()
        e.state = {}
        e.submitted_otp = ""
        e.otp_event.is_set.return_value = False
        return e

    def test_hidden_window_stops_at_once_and_requests_no_otp(self):
        with mock.patch.dict(os.environ, {"AUTOMATION_BROWSER_MODE": "background"}), \
                mock.patch.object(ua, "_flipkart_request_otp") as otp, mock.patch.object(ua, "_start_mailbox_otp") as mail:
            with self.assertRaises(RuntimeError) as ctx:
                ua._flipkart_otp_sign_in(object(), self.engine(), lambda: False)
        otp.assert_not_called()
        mail.assert_not_called()
        msg = str(ctx.exception)
        self.assertIn("Flipkart profile 3 is not signed in", msg)
        self.assertIn("Sign in again", msg)
        self.assertTrue(bulk_fill.SIGNED_OUT.search(msg), msg)

    def test_visible_window_timeout_is_worded_so_bulk_skips_the_profile(self):
        with mock.patch.dict(os.environ, {"AUTOMATION_BROWSER_MODE": "visible", "AUTOMATION_OTP_WAIT_S": "0"}), \
                mock.patch.object(ua, "_flipkart_request_otp"), mock.patch.object(ua, "_start_mailbox_otp"):
            with self.assertRaises(RuntimeError) as ctx:
                ua._flipkart_otp_sign_in(object(), self.engine(), lambda: False)
        self.assertTrue(bulk_fill.SIGNED_OUT.search(str(ctx.exception)), str(ctx.exception))


class AppBase(unittest.TestCase):
    STORE = "flipkart"

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        accounts = Path(self.tmp.name) / "accounts.json"
        self.hosts = mock.patch("security.allowed_hosts", return_value={"127.0.0.1", "localhost"}
                                | {f"127.0.0.1:{p}" for p in range(*PORT_BAND)})
        self.hosts.start()
        accounts.write_text(json.dumps({s: [{"account": n, "email": f"p{n}@example.com"} for n in (1, 2, 3)]
                                        for s in ("flipkart", "amazon", "apple", "samsung")}), encoding="utf-8")
        self.env = mock.patch.dict(os.environ, {"SALEFOX_ADDRESSES": str(Path(self.tmp.name) / "a.json"),
                                                "AUTOMATION_ACCOUNTS_FILE": str(accounts),
                                                "AUTOMATION_ORDERS_LOG": str(TEST_LOG)})
        self.env.start()
        tests_support.reset_order_store(TEST_LOG)
        self.home = da.save(HOME)["id"]
        self.engine = ua.ENGINES[self.STORE]
        self.saved_cards = self.engine.imported_cards
        self.engine.imported_cards = [dict(c) for c in CARDS]
        with self.engine.lock:
            self.engine.state["status"] = "idle"
        self.engine.bulk = None
        self.guards = [mock.patch.object(ua, n, side_effect=NEVER) for n in REAL_PIPELINES]
        for g in self.guards:
            g.start()

    def tearDown(self):
        for g in self.guards:
            g.stop()
        self.engine.imported_cards = self.saved_cards
        self.engine.bulk = None
        with self.engine.lock:
            self.engine.state["status"] = "idle"
        tests_support.reset_order_store(TEST_LOG)
        self.env.stop()
        self.hosts.stop()
        self.tmp.cleanup()


class RebuyThroughTheRealRoute(AppBase):
    """POST /api/orders/rebuy over HTTP to the app on 127.0.0.1; the route itself POSTs /bulk/start to the same server,
    which validates the request for real. Only the fill thread's target is replaced (it records the validated orders)."""

    @classmethod
    def setUpClass(cls):
        from werkzeug.serving import make_server
        from app import app
        app.config.update(TESTING=True)
        last = None
        for port in range(*PORT_BAND):
            try:
                cls.server = make_server("127.0.0.1", port, app, threaded=True)
                break
            except OSError as exc:
                last = exc
        else:
            raise last
        cls.port = cls.server.server_port
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def order_row(self, **kw):
        row = {"store": "Flipkart", "account": 2, "order_id": "OD200000000000000001", "status": "Cancelled",
               "product_name": "Test Phone 5G", "product_url": "https://www.flipkart.com/test/p/itm1?pid=P1",
               "quantity": 1, "payment_method": "cards", "card_last4": "9424",
               "delivery_address": da.get(self.home), "recorded_at": "2026-12-27 10:00:00"}
        row.update(kw)
        return order_log.append_order(row)

    def rebuy(self, row):
        seen = {}

        def fill(engine, brand_key, batch, profiles, total, start_q, make_req, *a, **k):
            seen["profiles"] = profiles
            seen["reqs"] = [make_req(p, 1, i + 1) for i, p in enumerate(profiles)]
            batch.update(status="completed", message="recorded by the test")
            return batch
        signed = lambda store, acc: {"signed_in": acc in (1, 3)}  # noqa: E731
        req = urllib.request.Request(f"http://127.0.0.1:{self.port}/api/orders/rebuy", method="POST",
                                     data=json.dumps({"recorded_at": row["recorded_at"], "store": "Flipkart",
                                                      "confirm": True}).encode(),
                                     headers={"Content-Type": "application/json",
                                              "X-SaleFox-Token": os.environ["SALEFOX_API_TOKEN"]})
        with mock.patch("account_setup.signin_state", side_effect=signed), \
                mock.patch.object(bulk_fill, "run_fill_batch", side_effect=fill):
            try:
                with urllib.request.urlopen(req, timeout=30) as resp:
                    code, body = resp.status, json.loads(resp.read() or b"{}")
            except urllib.error.HTTPError as exc:
                code, body = exc.code, json.loads(exc.read() or b"{}")
            for _ in range(100):  # the fill thread records the validated orders
                if "reqs" in seen or code != 202:
                    break
                threading.Event().wait(0.05)
        return code, body, seen

    def test_rebuy_uses_the_original_card_and_address(self):
        code, body, seen = self.rebuy(self.order_row())
        self.assertEqual(code, 202, body)
        self.assertEqual(seen["profiles"], [1, 3])
        for r in seen["reqs"]:
            self.assertEqual((r["card_index"], r["card_last4"]), (2, "9424"))  # not index 0 (card 4242)
            self.assertEqual(r["delivery_address"]["id"], self.home)

    def test_card_no_longer_saved_refuses_and_starts_nothing(self):
        self.engine.imported_cards = [dict(CARDS[0]), dict(CARDS[1])]   # the 9424 card was removed
        code, body, seen = self.rebuy(self.order_row(recorded_at="2026-12-27 10:00:01"))
        self.assertEqual(code, 409, body)
        self.assertIn("card ending 9424", body["error"])
        self.assertNotIn("reqs", seen)

    def test_own_address_order_is_re_bought_with_each_profiles_own_address(self):
        code, body, seen = self.rebuy(self.order_row(recorded_at="2026-12-27 10:00:02", payment_method="cod",
                                                     card_last4="COD",
                                                     delivery_address="Profile's own saved address on the store"))
        self.assertEqual(code, 202, body)
        self.assertTrue(all(r["own_address"] and r["delivery_address"] is None for r in seen["reqs"]), seen["reqs"])


class ValidateGuestAndApple(AppBase):
    BODY = {"product_name": "Test Phone 5G", "product_url": "https://www.flipkart.com/test/p/itm1", "account": 1,
            "quantity": 1, "payment_method": "upi", "confirm_auto_place": True}

    def test_guest_checkout_is_carried_only_when_asked_for(self):
        got = ua.validate_checkout_request(self.engine, "flipkart", {**self.BODY, "address_id": self.home})
        self.assertIs(got["guest_checkout"], False)
        got = ua.validate_checkout_request(self.engine, "flipkart", {**self.BODY, "address_id": self.home,
                                                                     "guest_checkout": True})
        self.assertIs(got["guest_checkout"], True)
        got = ua.validate_checkout_request(self.engine, "flipkart", {**self.BODY, "address_id": self.home,
                                                                     "guest_checkout": "yes"})
        self.assertIs(got["guest_checkout"], False)   # only an explicit true

    def test_apple_refuses_the_profiles_own_saved_address(self):
        with self.assertRaises(ua.CheckoutRequestError) as ctx:
            ua.validate_checkout_request(ua.ENGINES["apple"], "apple",
                                         {**self.BODY, "product_url": "https://www.apple.com/in/shop/buy-iphone/x",
                                          "address_mode": "own"})
        self.assertIn("Apple cannot use the profile's own saved address", str(ctx.exception))
        self.assertIn("Nothing was ordered", str(ctx.exception))


class RebuyNetBankingBank(RebuyThroughTheRealRoute):
    """(b) coordinator decision 27 Dec: the re-buy's net-banking bank is the one saved in Account Setup -> Payment
    defaults (or the order's own, when recorded), never a hard-coded 'HDFC Bank'; none known -> refused."""

    # (only the net-banking cases here; the card / address cases run in the parent class)
    test_rebuy_uses_the_original_card_and_address = None
    test_card_no_longer_saved_refuses_and_starts_nothing = None
    test_own_address_order_is_re_bought_with_each_profiles_own_address = None

    def setUp(self):
        super().setUp()
        da.delete(self.home, None)  # empty address book: the bank alone decides (as with the old route)

    def defaults(self, bank):
        path = Path(os.environ["AUTOMATION_ACCOUNTS_FILE"])
        data = json.loads(path.read_text(encoding="utf-8"))
        data["_defaults"] = {"netbanking_bank": bank, "upi_id": ""}
        path.write_text(json.dumps(data), encoding="utf-8")

    def test_the_bank_from_payment_defaults_is_used(self):
        self.defaults("ICICI Bank")
        code, body, seen = self.rebuy(self.order_row(recorded_at="2026-12-27 11:00:00", payment_method="netbanking",
                                                     card_last4="NETBANKING", delivery_address=""))
        self.assertEqual(code, 202, body)
        self.assertEqual({r["bank_name"] for r in seen["reqs"]}, {"ICICI Bank"})

    def test_no_known_bank_refuses_and_starts_nothing(self):
        self.defaults("")
        code, body, seen = self.rebuy(self.order_row(recorded_at="2026-12-27 11:00:01", payment_method="netbanking",
                                                     card_last4="NETBANKING", delivery_address=""))
        self.assertEqual(code, 409, body)
        self.assertIn("Payment defaults", body["error"])
        self.assertNotIn("reqs", seen)


if __name__ == "__main__":
    unittest.main()
