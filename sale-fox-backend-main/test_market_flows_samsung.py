"""27 Dec 2026 (Phase B, H4): replica proof of the EXISTING Samsung checkout code for addresses, card typing and edge
cases, signed in and as a guest.

Pages: the synthetic Samsung pages (tests_data/brand/samsung) with their shared test script (test_brand_samsung.SHIM +
test_brand_orders.EXTRA_SHIM), plus this file's own synthetic additions in tests_data/marketplace_flows/samsung/
(flows_shim.js switches each replica behaviour on through a sessionStorage key; signed_in_new_with_gst.html; bank_otp.html).
All values are made up; store wordings that were never seen live are marked REPLICA in flows_shim.js. A local server on
127.0.0.1 and a headless Chrome that resolves no other host (ports 6480-6499); no store is contacted, nothing is paid.

The address tests drive brand_checkout.samsung.SamsungAdapter directly (sign_in_check / continue_as_guest /
select_address); the card and edge tests drive the whole order pipeline (unified_automation.pipeline_call ->
brand_checkout.orders.run_order -> payment_systems.brand_payment) with the real approval guard installed."""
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
sys.path.insert(0, str(HERE)); sys.path.insert(0, str(HERE / "automation"))
sys.path.insert(0, str(HERE / "tests_data" / "marketplace_flows"))
import tests_support  # noqa: F401,E402
import replica_kit as kit  # noqa: E402

BAND = (6480, 6500)
FLOWS = HERE / "tests_data" / "marketplace_flows" / "samsung"
TEST_LOG = Path(tempfile.mkdtemp(prefix="salefox_market_samsung_")) / "orders.csv"

try:   # the shared Samsung page script and server (their own modules; nothing there is changed)
    import test_brand_samsung as tbs
    import test_brand_orders as tbo
except Exception:  # noqa: BLE001
    tbs = tbo = None
os.environ["AUTOMATION_ORDERS_LOG"] = str(TEST_LOG)   # after test_brand_orders, which points it at its own file

import order_log  # noqa: E402
import review_guard  # noqa: E402
import unified_automation as ua  # noqa: E402
from brand_checkout import orders as brand_orders  # noqa: E402
from brand_checkout.base import FAILED, NEEDS_ACCOUNT, OK, STORE_REFUSED  # noqa: E402
from brand_checkout.samsung import SamsungAdapter  # noqa: E402

CONTACT = {"name": "Testraj Singh", "email": "guest@example.invalid", "mobile": "9000000001"}
PERSON = {"label": "Testapuri office", "name": "Sample Person", "mobile": "9000000003", "email": "buyer@example.invalid",
          "house": "Second Floor, AB-12C, Village Samplepur", "area": "Samplepur Road, Testapuri", "city": "New Delhi",
          "state": "Delhi", "pincode": "110001", "type": "Work"}
OTHER = dict(PERSON, label="Block C flat", house="Second Floor, A-1, Block C", area="Testapuri")
GST, BIZ = "07AAACT0000A1ZH", "Example Tradenet Private Limited"
DUMMY_CARDS = json.loads((HERE / "dummy_cards.json").read_text(encoding="utf-8"))


def saved_card(i=0, **over):
    """A public test number from dummy_cards.json saved like an owner's card (CVV saved, 27 Dec owner rule): the 'test'
    flag is dropped so the brand payment code treats it as a real saved card on the replica pages."""
    c = {k: v for k, v in DUMMY_CARDS[i].items() if k != "test"}
    c["label"] = "Saved card (public test number)"
    c.update(over)
    return c


def fresh_log():
    os.environ["AUTOMATION_ORDERS_LOG"] = str(TEST_LOG)
    tests_support.reset_order_store(TEST_LOG)


def rows():
    return order_log.read_orders()


def wait_for(cond, seconds=60.0):
    end = time.time() + seconds
    while time.time() < end:
        if cond():
            return True
        time.sleep(0.1)
    return False


if tbs is not None:
    class FlowsHandler(tbs.Handler):
        """test_brand_samsung's page server plus this file's replica script and pages."""

        def do_GET(self):
            path, _, query = self.path.partition("?")
            if path == "/__shim.js":
                body = (tbs.SHIM + tbo.EXTRA_SHIM + (FLOWS / "flows_shim.js").read_text(encoding="utf-8")).encode()
                ctype = "application/javascript"
            elif path == "/bank_otp.html":
                body, ctype = (FLOWS / "bank_otp.html").read_bytes(), "text/html; charset=utf-8"
            elif path.startswith("/in/checkout/one") and "signed=newgst" in query and "CHECKOUT_STEP_CONTACT_INFO" in query:
                body = (FLOWS / "signed_in_new_with_gst.html").read_bytes().replace(
                    b"</body>", b'<script src="/__shim.js"></script></body>', 1)
                ctype = "text/html; charset=utf-8"
            else:
                return super().do_GET()
            self.send_response(200)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)


class _Browser(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.srv, cls.base = kit.start_server(tbs.PAGES, handler=FlowsHandler, band=BAND)
        cls.d = kit.chrome(band=BAND)

    @classmethod
    def tearDownClass(cls):
        cls.d.quit()
        cls.srv.shutdown()

    def js(self, s, *a):
        return self.d.execute_script(s, *a)

    def ss(self, key):
        return self.js("return sessionStorage.getItem(arguments[0])", key)

    def start_clean(self, flags=None, page="cart_empty.html"):
        """A same-origin page first (a data: page has no sessionStorage), then the replica switches for this test."""
        self.d.get(f"{self.base}/{page}")
        self.js("sessionStorage.clear()")
        for k, v in (flags or {}).items():
            self.js("sessionStorage.setItem(arguments[0], arguments[1])", k, v)


# --------------------------------------------------------------------------------------------------------------------
# 1. the address on the store (adapter level)
# --------------------------------------------------------------------------------------------------------------------
@unittest.skipIf(kit.skip_browser() or tbs is None, "browser tests disabled")
class SamsungAddressOnReplica(_Browser):
    def setUp(self):
        self.logs = []
        self.a = SamsungAdapter(self.d, log=lambda m, lvl="INFO": self.logs.append((lvl, m)),
                                request={"wait_s": 2, "allow_any_host": True})

    def signed(self, kind, flags=None):
        self.start_clean(flags)
        self.d.get(f"{self.base}/in/checkout/one?step=CHECKOUT_STEP_CONTACT_INFO&signed={kind}")
        r = self.a.sign_in_check()
        self.assertEqual(r.state, OK, r)
        return r

    def guest(self, flags=None):
        self.start_clean(flags)
        self.d.get(f"{self.base}/in/checkout/one?step=CHECKOUT_STEP_CONTACT_INFO")
        self.assertEqual(self.a.sign_in_check().state, NEEDS_ACCOUNT)     # the guest page is never taken as signed in
        self.assertEqual(self.a.continue_as_guest(CONTACT).state, OK)

    def typed(self):
        return json.loads(self.ss("typed") or "{}")

    # --- signed in ---------------------------------------------------------------------------------------------
    def test_signed_in_chosen_address_already_saved_is_selected(self):
        self.signed("saved")
        r = self.a.select_address(PERSON)
        self.assertEqual(r.state, OK, r)
        self.assertIn("CHECKOUT_STEP_PAYMENT", self.d.current_url)
        self.assertFalse(r.data["new_address"])
        self.assertEqual((self.ss("sf_used_saved"), self.ss("sf_new_address_pressed")), ("1001", None))
        self.assertNotEqual(self.ss("addressOption"), "NEW_ADDRESS")

    def test_signed_in_missing_address_is_added_and_samsungs_save_box_stays_ticked(self):
        self.signed("saved")                                   # the account has one saved address, not this one
        r = self.a.select_address(OTHER)
        self.assertEqual(r.state, OK, r)
        self.assertTrue(r.data["new_address"])
        self.assertEqual(self.ss("addressOption"), "NEW_ADDRESS")
        self.assertTrue(r.data["save_in_address_book"])        # read, left as Samsung preset it (decided 27 Dec)
        self.assertEqual(self.ss("sf_save_address"), "true")   # still ticked when 'Continue' was pressed
        t = self.typed()
        self.assertEqual((t["line1"], t["line2"], t["postalCode"], t["floor"]), ("A-1, Block C", "Testapuri", "110001", "2nd Floor"))
        self.assertEqual((t["firstName"], t["lastName"], t["phone"]), ("Sample", "Person", "9000000003"))

    def test_signed_in_account_with_no_saved_address_adds_it_with_the_save_box_ticked(self):
        self.signed("new")
        r = self.a.select_address(PERSON)
        self.assertEqual(r.state, OK, r)
        self.assertTrue(r.data["new_address"])
        self.assertEqual(self.ss("sf_save_address"), "true")
        self.assertEqual(self.typed()["email"], "buyer@example.invalid")

    def test_signed_in_saved_address_written_differently_is_selected_not_added_again(self):
        # same address, other case / punctuation / word order, as a person may have typed it on Samsung's own page
        self.signed("saved", {"sf_saved_text": "sample person ; 2ND FLOOR - ab-12c  VILLAGE samplepur, TESTAPURI "
                                               "samplepur road, NEW DELHI (DELHI) 110001 buyer@example.invalid 9000000003"})
        r = self.a.select_address(PERSON)
        self.assertEqual(r.state, OK, r)
        self.assertFalse(r.data["new_address"])
        self.assertEqual((self.ss("sf_used_saved"), self.ss("sf_new_address_pressed")), ("1001", None))

    def test_signed_in_house_number_written_without_its_hyphen_is_not_added_again(self):
        # FIXED 27 Dec (H3, marker removed after it passed): was BUG (H4, 27 Dec): automation/brand_checkout/samsung.py saved_address_matches (~1024-1030) needs every token of
        # the house / area line as a WHOLE word of the saved text; address_tokens keeps 'ab-12c', so a saved 'AB 12C'
        # (or 'AB12C') does not match and a duplicate address is added on the account. delivery_addresses.matches
        # compares house numbers with punctuation removed ('ab12c'). Fix: in saved_address_matches, also accept a
        # token whose letters+digits (re.sub('[^a-z0-9]', '', tok)) appear in the saved text with all non-alphanumerics
        # removed - at least for tokens that contain a digit (the house number).
        self.signed("saved", {"sf_saved_text": "SAMPLE PERSON, 2nd Floor, AB 12C, Village Samplepur, Samplepur Road, "
                                               "Testapuri New Delhi, Delhi - 110001 buyer@example.invalid, 9000000003"})
        r = self.a.select_address(PERSON)
        self.assertEqual(r.state, OK, r)
        self.assertFalse(r.data["new_address"])
        self.assertIsNone(self.ss("sf_new_address_pressed"))

    def test_signed_in_store_form_refusal_stops_with_samsungs_words(self):
        words = "Please enter a valid Street/Locality"
        self.signed("saved", {"sf_reject_street": words})
        r = self.a.select_address(OTHER)
        self.assertEqual(r.state, STORE_REFUSED, r)
        self.assertIn("did not accept the address", r.detail)
        self.assertIn(words, r.store_words)
        self.assertIn("CHECKOUT_STEP_CONTACT_INFO", self.d.current_url)   # never went on to payment

    def test_signed_in_pin_not_serviceable_stops_cleanly(self):
        self.signed("saved", {"sf_pin_refused": "110099"})
        r = self.a.select_address(dict(OTHER, pincode="110099"))
        self.assertEqual(r.state, STORE_REFUSED, r)
        self.assertIn("PIN 110099", r.detail)
        self.assertIn("do not deliver to this pincode", r.store_words)
        self.assertIsNone(self.ss("sf_new_address_pressed"))              # 'Continue' never pressed

    def test_signed_in_address_book_full_is_reported_with_samsungs_words(self):
        # FIXED 27 Dec (H3, marker removed after it passed): was BUG (H4, 27 Dec): when Samsung answers 'Continue to delivery options' with a message outside a form field
        # (a toast / role=alert, as an address-book-full answer would be - REPLICA, never seen live), select_address
        # -> _continue_to_payment (automation/brand_checkout/samsung.py ~1228-1230) returns FAILED "Still on the address
        # step ..." with store_words = _stop_words() or _words(200): the first 200 characters of the page (headings and
        # labels), so the store's reason is lost. Fix: in that branch (and in the STORE_REFUSED branch at ~1231-1233)
        # also read visible [role=alert], .toast / [class*=toast i], .alert texts (as brand_payment._SamsungHooks.
        # _ERRORS_JS does) and put them first in store_words; no change to the stop itself.
        words = "You can keep up to 10 saved addresses. Delete one to add a new address."
        self.signed("saved", {"sf_book_full": words})
        r = self.a.select_address(OTHER)
        self.assertNotEqual(r.state, OK, r)
        self.assertIn("CHECKOUT_STEP_CONTACT_INFO", self.d.current_url)
        self.assertIn(words, r.store_words + " " + r.detail)

    def test_signed_in_address_book_full_still_stops_before_payment(self):
        # the part of the book-full case that works today: nothing goes on, the step says it is still on the address step
        self.signed("saved", {"sf_book_full": "You can keep up to 10 saved addresses. Delete one to add a new address."})
        r = self.a.select_address(OTHER)
        self.assertEqual(r.state, FAILED, r)
        self.assertIn("Still on the address step", r.detail)
        self.assertIn("CHECKOUT_STEP_CONTACT_INFO", self.d.current_url)

    # --- guest ---------------------------------------------------------------------------------------------------
    def test_guest_address_is_typed_and_there_is_no_save_box_to_touch(self):
        self.guest()
        r = self.a.select_address(PERSON)
        self.assertEqual(r.state, OK, r)
        self.assertIsNone(r.data["save_in_address_book"])
        t = self.typed()
        self.assertEqual((t["line1"], t["line2"], t["postalCode"], t["type"]),
                         ("AB-12C, Village Samplepur", "Samplepur Road, Testapuri", "110001", "in_work"))
        self.assertEqual((t["firstName"], t["lastName"], t["phone"]), ("Testraj", "Singh", "9000000001"))

    def test_guest_store_form_refusal_stops_with_samsungs_words(self):
        words = "Please enter a valid Street/Locality"
        self.guest({"sf_reject_street": words})
        r = self.a.select_address(PERSON)
        self.assertEqual(r.state, STORE_REFUSED, r)
        self.assertIn(words, r.store_words)

    def test_guest_pin_not_serviceable_stops_cleanly(self):
        self.guest({"sf_pin_refused": "110099"})
        r = self.a.select_address(dict(PERSON, pincode="110099"))
        self.assertEqual(r.state, STORE_REFUSED, r)
        self.assertIn("do not deliver to this pincode", r.store_words)

    @unittest.skip("not possible as a guest: Samsung's guest checkout has no saved address book (already saved / "
                   "written differently / book full do not exist); the guest form is typed on every order")
    def test_guest_saved_address_cases(self):
        pass


# --------------------------------------------------------------------------------------------------------------------
# 2. card typing, 3. edge cases, 4. (Croma is covered by the marketplace module) - the whole order pipeline
# --------------------------------------------------------------------------------------------------------------------
@unittest.skipIf(kit.skip_browser() or tbs is None, "browser tests disabled")
class SamsungOrderPipelineOnReplica(_Browser):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        review_guard.install(cls.d)

    def setUp(self):
        fresh_log()
        self.patches = [mock.patch.object(SamsungAdapter, "cart_url", self.base + "/cart_one_item.html")]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in self.patches:
            p.stop()

    def run_order(self, signed=None, flags=None, contact=CONTACT, background=False, cards=None, address=PERSON, **kw):
        f = dict(flags or {})
        if signed:
            f["signedIn"] = signed
        self.start_clean(f, page="cart_one_item.html")
        engine = ua.AutomationEngine("Samsung", "https://www.samsung.com/in/", "samsung_profiles")
        engine.imported_cards = cards or []

        def launch(account, url=None):
            if url:
                self.d.get(url)
            return self.d
        engine.launch_browser = launch
        req = {"account": 1, "quantity": 1, "card_index": 0, "card_cvv": "", "product_name": "Samsung Galaxy S25 (Navy, 128 GB)",
               "product_url": self.base + "/product_s25_buy_untouched.html", "payment_method": "upi", "upi_id": "",
               "gst_number": "", "gst_business_name": "", "profile": {}, "delivery_address": address, "owner": "",
               "auto_approve_max_total": None, "auto_approve_cod": False, "auto_approve_pay": False, "expected_price": None,
               "card_form_check": False, "bank_name": "", "rehearsal": False,
               "_adapter_options": {"wait_s": 2, "allow_any_host": True}}
        req.update(kw)
        self.assertTrue(ua.begin_run(engine, req))
        patch = mock.patch.object(brand_orders.service, "guest_contact", return_value=contact)
        patch.start()
        self.addCleanup(patch.stop)          # kept until the test ends (a background run reads it later)
        fn, args = ua.pipeline_call(engine, "samsung", req)
        if background:
            t = threading.Thread(target=fn, args=args, daemon=True)
            t.start()
            return engine, t
        fn(*args)
        return engine, None

    def paid(self):
        return json.loads(self.ss("paid") or "null")

    def card_boxes(self):
        return self.js(r"""return [...document.querySelectorAll('input[formcontrolname^=card]')].map(i => i.value)""")

    def logs(self, engine):
        return json.dumps(engine.state["logs"])

    # --- 2. cards ------------------------------------------------------------------------------------------------
    def test_saved_card_with_saved_cvv_typed_save_box_unticked_then_bank_otp(self):
        card = saved_card(0)                                   # 4111 1111 1111 1111, 12/30, CVV saved in the card
        engine, _ = self.run_order(signed="saved", payment_method="cards", card_cvv="", cards=[card],
                                   auto_approve_pay=True)
        self.assertEqual(engine.state["status"], "awaiting_bank", engine.state["logs"][-8:])
        paid = self.paid()
        self.assertEqual((paid["panel"], paid["number"].replace(" ", ""), paid["name"], paid["expiry"], paid["cvv_len"]),
                         ("Credit Card", "4111111111111111", "TEST CARDHOLDER", "12/30", 3))
        self.assertFalse(paid["save_card"])                    # the pre-ticked 'Save this card' ended unticked
        self.assertEqual(self.ss("pressed"), "1")
        self.assertIn("Secure bank page", self.js("return document.body.innerText"))   # the person types the OTP there
        row = rows()[-1]
        self.assertEqual((row["status"], row["card_last4"]), ("Awaiting bank login", "1111"), row)
        self.assertNotIn("4111111111111111", self.logs(engine) + json.dumps(row))
        self.assertNotIn("awaiting_cvv", self.logs(engine))    # the saved CVV was typed, no hand-over for it

    def test_card_test_only_fills_the_saved_cvv_and_unticks_the_save_box_before_the_gate(self):
        engine, _ = self.run_order(signed="saved", payment_method="cards", cards=[saved_card(1)], rehearsal=True)
        self.assertEqual(rows()[-1]["status"], "Rehearsed", engine.state["logs"][-6:])
        vals = self.card_boxes()
        self.assertEqual((vals[0].replace(" ", ""), vals[2], len(vals[3])), ("5555555555554444", "11/29", 3))
        self.assertEqual(self.js("return [...document.querySelectorAll('#save-card')].filter(c => c.checked).length"), 0)
        self.assertIsNone(self.ss("pressed"))

    def test_a_dummy_test_card_is_refused_on_the_store_before_typing(self):
        card = dict(DUMMY_CARDS[0])                             # still marked test: only for the local test page
        engine, _ = self.run_order(payment_method="cards", cards=[card], auto_approve_pay=True)
        row = rows()[-1]
        self.assertIn("dummy test card", row["details"])
        self.assertIsNone(self.ss("pressed"))
        self.assertEqual([v for v in self.card_boxes() if v], [])

    def test_expired_card_message_from_samsung_stops_cleanly(self):
        engine, _ = self.run_order(payment_method="cards", cards=[saved_card(0, expiry="01/24")], auto_approve_pay=True)
        row = rows()[-1]
        self.assertEqual(row["status"], "Failed", row)
        self.assertIn("Card has expired. Please check the expiry date.", row["details"])
        self.assertIn("Nothing was pressed or ordered", row["details"])
        self.assertIsNone(self.ss("pressed"))
        self.assertEqual([v for v in self.card_boxes() if v], [])      # the boxes were emptied before stopping

    def test_card_type_not_accepted_message_stops_cleanly(self):
        amex = saved_card(0, number="378282246310005", cvv="1234", label="Saved Amex (public test number)")
        engine, _ = self.run_order(payment_method="cards", cards=[amex], auto_approve_pay=True)
        row = rows()[-1]
        self.assertEqual(row["status"], "Failed", row)
        self.assertIn("This card type is not supported", row["details"])
        self.assertIsNone(self.ss("pressed"))
        self.assertNotIn("378282246310005", self.logs(engine) + json.dumps(row))

    def test_wrong_cvv_answer_after_pay_is_a_failed_row_with_the_stores_words(self):
        engine, _ = self.run_order(payment_method="cards", cards=[saved_card(0, cvv="999")], auto_approve_pay=True,
                                   flags={"sf_cvv_wrong": "1"})
        self.assertEqual(self.ss("pressed"), "1", engine.state["logs"][-8:])
        self.assertEqual(engine.state["status"], "error", engine.state["logs"][-8:])
        row = rows()[-1]
        self.assertEqual(row["status"], "Failed", row)
        self.assertIn("The CVV entered is incorrect", row["details"])
        self.assertEqual(row.get("money_state"), "not_paid", row)

    # --- 3. edge cases -------------------------------------------------------------------------------------------
    def test_price_changed_at_the_final_step_is_not_auto_approved(self):
        engine, t = self.run_order(background=True, flags={"sf_price": "₹15999.00"}, expected_price=12999,
                                   auto_approve_pay=True)
        try:
            self.assertTrue(wait_for(lambda: engine.state["status"] in ("awaiting_confirmation", "error"), 90),
                            engine.state["logs"][-6:])
            self.assertEqual(engine.state["status"], "awaiting_confirmation", engine.state["logs"][-6:])
            pending = engine.state["final_pending"]
            self.assertIn("PRICE CHECK", pending["price_warning"])
            self.assertIn("15,999", pending["price_warning"])
            self.assertIsNone(self.js("return window.__placed || null"))         # nothing placed by itself
            self.assertFalse(any("AUTO-APPROVED" in m for m in engine.state["logs"]))
        finally:
            engine.cancel_event.set()
            t.join(30)

    def test_cod_is_refused_in_samsungs_words(self):
        engine, _ = self.run_order(payment_method="cod")
        row = rows()[-1]
        self.assertEqual(row["status"], "COD not available", row)
        self.assertIn("Cash on delivery is not available", row["details"])
        self.assertEqual(engine.state["status"], "error")

    def test_gst_invoice_with_a_newly_added_signed_in_address(self):
        engine, _ = self.run_order(signed="newgst", gst_number=GST, gst_business_name=BIZ, rehearsal=True)
        row = rows()[-1]
        self.assertEqual(row["status"], "Rehearsed", (row, engine.state["logs"][-8:]))
        typed = json.loads(self.ss("typed"))
        self.assertEqual((typed["line1"], typed["postalCode"], typed["firstName"]), ("AB-12C, Village Samplepur", "110001", "Sample"))
        gst = json.loads(self.ss("gst"))
        self.assertEqual((gst["gst"], gst["name"]), (GST, "EXAMPLE TRADENET PRIVATE LIMITED"))
        self.assertEqual(self.ss("sf_save_address"), "true")    # the new address is kept on the account
        self.assertIn("Billing GSTIN: " + GST, self.js("return document.body.innerText"))

    def test_signed_out_at_checkout_without_guest_details_stops_naming_sign_in(self):
        engine, _ = self.run_order(signed=None, contact=None, rehearsal=True)     # the cart leads to the sign-in page
        row = rows()[-1]
        self.assertEqual(row["status"], "Failed", row)
        self.assertIn("needs a signed-in account", row["details"])
        self.assertIn("Sign the profile in on Account Setup", row["details"])

    def test_signed_out_mid_checkout_stops_with_sign_in_again(self):
        # FIXED 27 Dec (H3, marker removed after it passed): was BUG (H4, 27 Dec): a signed-in run whose session ends between Delivery Options and Payment (Samsung shows its
        # 'Login via Samsung account / Guest checkout' page) is reported as "Samsung checkout stopped at
        # 'select_address': Still on Delivery Options after 'Continue to payment'", with the page's first words as
        # store words: the person is not told to sign the profile in again. Fix: automation/brand_checkout/samsung.py
        # _continue_to_payment (~1228-1250): when a wait ends and the page is Samsung's sign-in wall (URL guestlogin /
        # account.samsung.com, or 'Login via Samsung account' in the page, i.e. what sign_in_check detects), return
        # NEEDS_ACCOUNT "Samsung signed this profile out during checkout" (orders.step_error then says "Sign the profile
        # in on Account Setup ... Nothing was ordered"); never continue as a guest at that point.
        engine, _ = self.run_order(signed="saved", flags={"sf_signed_out": "payment"}, rehearsal=True)
        row = rows()[-1]
        self.assertNotEqual(row["status"], "Rehearsed", row)
        self.assertIn("Sign the profile in", row["details"])

    def test_signed_out_mid_checkout_never_reaches_payment(self):
        # the part that works today: the run stops before any payment panel and says nothing was ordered
        engine, _ = self.run_order(signed="saved", flags={"sf_signed_out": "payment"}, rehearsal=True)
        row = rows()[-1]
        self.assertEqual(row["status"], "Failed", row)
        self.assertIn("Nothing was ordered", row["details"])
        self.assertIn("guestlogin", self.d.current_url)
        self.assertIsNone(self.ss("pressed"))


if __name__ == "__main__":
    unittest.main()
