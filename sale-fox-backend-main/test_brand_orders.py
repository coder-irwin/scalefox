"""19 Dec 2026 (Phase 2): brand-store REAL orders through the marketplaces' machinery (brand_checkout/orders.py +
payment_systems/brand_payment.py). Offline only:
- fake adapter + fake driver for the run logic (approval gate, Test only, error rows, COD, Apple UPI, routing);
- headless Chrome on the saved Samsung / Apple guest pages (tests_data/brand/...) served by a local server, with replica
  scripts for what the stores do after a press (marked REPLICA below). No store is contacted, nothing is paid."""
import functools
import http.server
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
import tests_support  # noqa: F401,E402

TEST_LOG = Path(tempfile.mkdtemp(prefix="salefox_brand_orders_")) / "orders.csv"
os.environ["AUTOMATION_ORDERS_LOG"] = str(TEST_LOG)

import order_log  # noqa: E402
import review_guard  # noqa: E402
import unified_automation as ua  # noqa: E402
import upi_watch  # noqa: E402
from brand_checkout import base, orders as brand_orders, service  # noqa: E402
from brand_checkout.base import (AWAITING_PAYMENT, FINAL_STEP, NEEDS_ACCOUNT, OK, STORE_REFUSED,  # noqa: E402
                                 BrandAdapter, StepResult)
from payment_systems import ORDERING_STORES, PAYMENT_METHODS_BY_PLATFORM, PAYMENT_SYSTEMS  # noqa: E402
from payment_systems.brand_payment import BrandPaymentSystem, bank_match  # noqa: E402
from selenium.webdriver.remote.command import Command  # noqa: E402

QR = "data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNkYPhfDwAChwGA60e6kgAAAABJRU5ErkJggg=="
CONTACT = {"name": "Testraj Singh", "email": "buyer01@example.com", "mobile": "9000000001"}


def fresh_log():
    """Each test writes to this file's own order log (another test module may point the env elsewhere at import)."""
    os.environ["AUTOMATION_ORDERS_LOG"] = str(TEST_LOG)
    tests_support.reset_order_store(TEST_LOG)


def rows():
    return order_log.read_orders()


def make_req(**kw):
    req = {"account": 1, "quantity": 1, "card_index": 0, "card_cvv": "", "product_name": "Samsung Galaxy S25 (Navy, 128 GB)",
           "product_url": "https://www.samsung.com/in/smartphones/galaxy-s25/buy/", "payment_method": "upi", "upi_id": "",
           "gst_number": "", "gst_business_name": "", "profile": {}, "delivery_address": None, "owner": "",
           "auto_approve_max_total": None, "auto_approve_cod": False, "auto_approve_pay": False, "expected_price": None,
           "card_form_check": False, "bank_name": "", "rehearsal": False}
    req.update(kw)
    return req


def new_engine(brand="Samsung"):
    return ua.AutomationEngine(brand, f"https://www.{brand.lower()}.com/in/", f"{brand.lower()}_profiles")


def wait_for(cond, seconds=30.0):
    end = time.time() + seconds
    while time.time() < end:
        if cond():
            return True
        time.sleep(0.1)
    return False


# --------------------------------------------------------------------------------------------------------------------
# fake driver + adapter (no browser)
# --------------------------------------------------------------------------------------------------------------------
class FakeDriver:
    """Every command answers {'value': ''}; execute_script goes through execute (so review_guard can wrap it)."""
    current_url = "https://shop.samsung.com/in/checkout/one?step=CHECKOUT_STEP_PAYMENT"

    def __init__(self):
        self.commands = []

    def execute(self, command, params=None):
        self.commands.append(command)
        return {"value": ""}

    def execute_script(self, script, *args):
        return self.execute(Command.W3C_EXECUTE_SCRIPT, {"script": script, "args": list(args)}).get("value")

    def set_page_load_timeout(self, s):
        pass


class FakeAdapter(BrandAdapter):
    key, name, guest_checkout = "samsung", "Samsung", True
    refuse = {}          # step -> (state, detail, store_words)
    log_calls = None

    def __init__(self, driver, log=lambda m, lvl="INFO": None, request=None):
        super().__init__(driver, log, request)
        self.calls = FakeAdapter.log_calls if FakeAdapter.log_calls is not None else []
        self.placed = 0

    def _step(self, step, **data):
        self.calls.append(step)
        if step in self.refuse:
            state, detail, words = self.refuse[step]
            return StepResult(step, state, detail, words)
        return StepResult(step, OK, "done", "", data)

    def open_product(self, url): return self._step("open_product")
    def choose_variant(self, wanted): return self._step("choose_variant")
    def set_pincode(self, pin): return self._step("set_pincode")
    def open_cart(self): return self._step("open_cart")
    def clean_cart(self, keep): return self._step("clean_cart")
    def add_to_cart(self): return self._step("add_to_cart")
    def start_checkout(self): return self._step("start_checkout")
    def sign_in_check(self): return self._step("sign_in_check")
    def select_address(self, a): return self._step("select_address")
    def read_payment_methods(self): return self._step("read_payment_methods")

    def select_payment(self, method):
        self.calls.append(f"select_payment:{method}")
        if method == "cod":
            return StepResult("select_payment", STORE_REFUSED, "Samsung does not offer Cash on Delivery here.",
                              "Cash on delivery is not available for this location.")
        return StepResult("select_payment", OK, "open")

    def final_review(self):
        self.calls.append("final_review")
        return StepResult("final_review", FINAL_STEP, "last page", "", {"total": "₹74,999"})

    def place_order_upi_qr(self, approved=False):
        self.calls.append(f"place_order:{approved}")
        if approved is not True:
            return StepResult("place_order", "UNSUPPORTED", "Not approved")
        self.placed += 1
        return StepResult("place_order", AWAITING_PAYMENT, "QR shown", "",
                          {"qr_data_url": QR, "order_id": "IN261219-10000123", "amount": "₹74,999", "timer_text": "04:59"})


class FakeAppleAdapter(FakeAdapter):
    key, name = "apple", "Apple"
    place_order_upi_qr = None   # Apple has no UPI end of flow


class BrandRunLogic(unittest.TestCase):
    def setUp(self):
        fresh_log()
        FakeAdapter.refuse = {}
        FakeAdapter.log_calls = []
        self.driver = FakeDriver()
        review_guard.install(self.driver)
        self.patches = [mock.patch.object(brand_orders.base, "adapter_for", side_effect=self._adapter_for),
                        mock.patch.object(brand_orders.service, "guest_contact", return_value=CONTACT),
                        # the fake page has no UPI panel to choose 'Scan QR and Pay' in (covered on the saved pages)
                        mock.patch("payment_systems.brand_payment._SamsungHooks.choose_upi_qr")]
        for p in self.patches:
            p.start()
        self.adapter_cls = FakeAdapter

    def tearDown(self):
        for p in self.patches:
            p.stop()

    def _adapter_for(self, key):
        return self.adapter_cls

    def run_pipeline(self, store="samsung", engine=None, background=False, **kw):
        engine = engine or new_engine("Apple" if store == "apple" else "Samsung")
        engine.launch_browser = lambda account, url=None: self.driver
        req = make_req(**kw)
        self.assertTrue(ua.begin_run(engine, req))
        fn, args = ua.pipeline_call(engine, store, req)
        if background:
            t = threading.Thread(target=fn, args=args, daemon=True)
            t.start()
            return engine, t
        fn(*args)
        return engine, None

    def calls(self):
        return FakeAdapter.log_calls

    def test_brand_stores_route_to_the_brand_pipeline_and_marketplaces_do_not(self):
        e = new_engine()
        req = make_req()
        self.assertIs(ua._pipeline_target(e, "samsung", req)[0], ua.run_brand_pipeline)
        self.assertIs(ua._pipeline_target(e, "apple", req)[0], ua.run_brand_pipeline)
        self.assertIs(ua._pipeline_target(e, "flipkart", req)[0], ua.run_flipkart_pipeline)
        self.assertIs(ua._pipeline_target(e, "croma", req)[0], ua.run_croma_pipeline)
        for store in ("amazon", "jiomart", "reliance"):
            self.assertIs(ua._pipeline_target(e, store, req)[0], ua.run_generic_store_pipeline, store)
        self.assertEqual(ORDERING_STORES, ("amazon", "flipkart", "jiomart", "croma", "reliance", "samsung", "apple", "vivo",
                                           "xiaomi", "oppo"))
        self.assertIs(ua._pipeline_target(e, "oppo", req)[0], ua.run_brand_pipeline)
        self.assertEqual(PAYMENT_METHODS_BY_PLATFORM["oppo"], ["netbanking", "cards"])   # 24 Dec 2026: no UPI on OPPO's site
        self.assertIs(ua._pipeline_target(e, "vivo", req)[0], ua.run_brand_pipeline)
        self.assertEqual(PAYMENT_METHODS_BY_PLATFORM["vivo"], ["upi", "cards", "netbanking"])   # no COD (23 Dec 2026)
        self.assertEqual(PAYMENT_METHODS_BY_PLATFORM["samsung"], ["upi", "cards", "netbanking"])
        self.assertEqual(PAYMENT_METHODS_BY_PLATFORM["apple"], ["upi", "cards", "netbanking"])
        self.assertEqual(PAYMENT_METHODS_BY_PLATFORM["flipkart"], ["cod", "upi", "cards", "netbanking"])
        for store in ("samsung", "apple", "vivo", "oppo"):
            self.assertIsInstance(PAYMENT_SYSTEMS[store], BrandPaymentSystem)

    def test_real_upi_run_places_only_after_approval_and_ends_awaiting_the_qr(self):
        engine, t = self.run_pipeline(background=True)
        self.assertTrue(wait_for(lambda: engine.state["status"] == "awaiting_confirmation"), engine.state["logs"][-5:])
        self.assertIn("Place Order (UPI QR)", engine.state["final_pending"]["label"])
        time.sleep(0.5)
        self.assertNotIn("place_order:True", self.calls())            # nothing pressed while waiting
        engine.approval_event.set()
        t.join(20)
        self.assertEqual(self.calls().count("place_order:True"), 1, self.calls())
        self.assertEqual(engine.state["status"], "awaiting_upi_qr", engine.state["logs"][-5:])
        self.assertEqual(engine.state["upi"]["qr"], QR)
        self.assertEqual(engine.state["upi"]["order_id"], "IN261219-10000123")
        row = rows()[-1]
        self.assertEqual((row["status"], row["order_id"], row["card_last4"]),
                         ("Awaiting UPI payment", "IN261219-10000123", "UPI"))

    def test_stop_at_the_gate_places_nothing(self):
        engine, t = self.run_pipeline(background=True)
        self.assertTrue(wait_for(lambda: engine.state["status"] == "awaiting_confirmation"))
        engine.stop()
        t.join(20)
        self.assertNotIn("place_order:True", self.calls())
        self.assertEqual(rows()[-1]["status"], "Stopped")

    def test_test_only_run_never_presses_place_order(self):
        engine, _ = self.run_pipeline(rehearsal=True)
        self.assertNotIn("place_order:True", self.calls())
        self.assertIn("select_payment:upi", self.calls())                 # it went right up to the gate
        row = rows()[-1]
        self.assertEqual(row["status"], "Rehearsed", row)
        self.assertIn("Place Order (UPI QR)", row["details"])

    def test_test_only_is_stopped_even_with_approval_switched_off(self):
        with mock.patch.dict(os.environ, {"AUTOMATION_REQUIRE_FINAL_APPROVAL": "0"}):
            self.run_pipeline(rehearsal=True)
        self.assertNotIn("place_order:True", self.calls())
        self.assertEqual(rows()[-1]["status"], "Rehearsed")

    def test_cod_is_a_cod_unavailable_row_with_the_stores_words(self):
        engine, _ = self.run_pipeline(payment_method="cod")
        row = rows()[-1]
        self.assertEqual(row["status"], "COD not available", row)
        self.assertIn("Cash on delivery is not available for this location.", row["details"])
        self.assertEqual(engine.state["status"], "error")

    def test_needs_account_is_said_plainly(self):
        FakeAdapter.refuse = {"sign_in_check": (NEEDS_ACCOUNT, "Samsung asks for a sign-in", "Login via Samsung account")}
        with mock.patch.object(brand_orders.service, "guest_contact", return_value=None):
            self.run_pipeline()
        row = rows()[-1]
        self.assertEqual(row["status"], "Failed")
        self.assertIn("needs a signed-in account", row["details"])
        self.assertIn("Login via Samsung account", row["details"])
        self.assertIn("guest_contact.json", row["details"])

    def test_store_refusal_keeps_the_store_words(self):
        FakeAdapter.refuse = {"add_to_cart": (STORE_REFUSED, "Get stock alert shown", "Get stock alert")}
        self.run_pipeline()
        row = rows()[-1]
        self.assertIn("Samsung refused at 'add_to_cart'", row["details"])
        self.assertIn("Samsung says: 'Get stock alert'", row["details"])
        self.assertNotIn("select_payment:upi", self.calls())

    def test_a_store_without_a_upi_end_of_flow_is_refused_clearly(self):
        self.adapter_cls = FakeAppleAdapter
        with mock.patch.dict("payment_systems.brand_payment.READY_METHODS", {"apple": ("cards", "netbanking")}):
            self.run_pipeline(store="apple")
        row = rows()[-1]
        self.assertEqual(row["status"], "Failed")
        self.assertIn("UPI ordering is not built for Apple yet", row["details"])

    def test_oppo_orders_and_refuses_upi(self):
        # 24 Dec 2026 16:28 live: OPPO orders (payment page built) but its website hides UPI: card / Net Banking only
        with self.assertRaises(ua.CheckoutRequestError) as ctx:
            ua.validate_checkout_request(ua.ENGINES["oppo"], "oppo", {"product_name": "OPPO K14", "payment_method": "upi",
                                                                      "upi_id": "test.user@okaxis",
                                                                      "product_url": "https://www.oppo.com/in/product/x"})
        self.assertIn("OPPO does not offer UPI on its website", str(ctx.exception).replace("Oppo", "OPPO"))
        self.assertNotIn("not ordering yet", str(ctx.exception))

    def test_vivo_offers_no_cod_and_needs_its_product_link(self):
        engine = ua.ENGINES["vivo"]
        with self.assertRaises(ua.CheckoutRequestError) as ctx:
            ua.validate_checkout_request(engine, "vivo", {"product_name": "vivo T5 Lite", "payment_method": "cod",
                                                          "product_url": "https://shop.vivo.com/in/product/10361"})
        self.assertIn("not available", str(ctx.exception))
        with self.assertRaises(ua.CheckoutRequestError) as ctx:
            ua.validate_checkout_request(engine, "vivo", {"product_name": "vivo T5 Lite", "payment_method": "upi"})
        self.assertIn("product link", str(ctx.exception))
        self.assertIn("vivo", ua.ADDRESS_READY)

    def test_samsung_request_is_validated_like_a_marketplace(self):
        engine = ua.ENGINES["samsung"]
        with self.assertRaises(ua.CheckoutRequestError) as ctx:   # no product link: nothing starts
            ua.validate_checkout_request(engine, "samsung", {"product_name": "Galaxy S25", "payment_method": "upi"})
        self.assertIn("product link", str(ctx.exception))
        req = ua.validate_checkout_request(engine, "samsung", {
            "product_name": "Galaxy S25", "payment_method": "netbanking", "bank_name": "HDFC Bank",
            "product_url": "https://www.samsung.com/in/smartphones/galaxy-s25/buy/", "gst_number": "07AAACT0000A1ZH",
            "gst_business_name": "Example Tradenet Private Limited"})
        self.assertEqual((req["payment_method"], req["bank_name"], req["gst_number"]),
                         ("netbanking", "HDFC Bank", "07AAACT0000A1ZH"))
        self.assertIn("samsung", ua.ADDRESS_READY)

    def test_brand_promo_popups_are_declined_only_where_safe(self):
        import heal
        for words in ("Got questions? Chat with us", "Samsung Week: exclusive offers on Galaxy phones! Subscribe No thanks",
                      "Amazing Additions Galaxy Buds Add Continue"):
            self.assertEqual(heal.overlay_kind("Samsung", words)[0], "promo", words)
        self.assertEqual(heal.overlay_kind("Apple", "Special offer: save with eligible cards. Close")[0], "promo")
        self.assertEqual(heal.overlay_kind("Flipkart", "Got questions? Chat with us")[0], "")          # brand stores only
        # never Samsung's QR modal, a bank OTP page or the payment list, whatever promo words they carry
        for words in ("Scan QR & Pay This QR code will expire 04M : 59S special offer",
                      "Enter the OTP sent to your mobile. Exclusive offers inside",
                      "How would you like to pay? Credit Card Net Banking UPI Special offers"):
            self.assertEqual(heal.overlay_kind("Samsung", words)[0], "", words)
        self.assertRegex("Subscribe", heal.NEVER_RE)                                               # never pressed

    def test_final_press_needs_the_approval(self):
        engine = new_engine()
        engine.run_context = {"rehearsal": False}
        system, el = PAYMENT_SYSTEMS["samsung"], object()
        with mock.patch.object(system, "_press") as press:
            engine.final_approved = False
            with self.assertRaises(RuntimeError):
                system._press_final(self.driver, engine, el)
            engine.run_context = {"rehearsal": True}
            engine.final_approved = True
            with self.assertRaises(ua.AutomationCancelled):
                system._press_final(self.driver, engine, el)
            press.assert_not_called()
            engine.run_context = {"rehearsal": False}
            system._press_final(self.driver, engine, el)
            press.assert_called_once()

    def test_card_numbers_are_masked_in_store_words(self):
        from payment_systems.brand_payment import _mask_cards
        self.assertEqual(_mask_cards("card 4000 1234 1234 1234 is invalid; expiry 12/30"), "card ••••1234 is invalid; expiry 12/30")

    def test_bank_names_match_the_stores_lists(self):
        apple = ["State Bank of India", "HDFC Bank - Retail", "ICICI Bank", "Axis Bank", "Yes Bank Ltd"]
        samsung = ["PunjabNationalBank", "PunjabNationalBankCorporateBanking", "StateBankOfIndiaCorporate", "YesBank"]
        self.assertEqual(bank_match("HDFC Bank", apple), "HDFC Bank - Retail")
        self.assertEqual(bank_match("SBI", apple), "State Bank of India")
        self.assertEqual(bank_match("Yes Bank", apple), "Yes Bank Ltd")
        self.assertEqual(bank_match("Punjab National Bank", samsung), "PunjabNationalBank")
        self.assertIsNone(bank_match("State Bank of India", samsung))     # corporate log-in only when asked for
        self.assertIsNone(bank_match("Federal Bank", apple))


class SamsungAwaitingPaymentPage(unittest.TestCase):
    """19 Dec 2026 12:51-12:56 live (owner-approved Samsung UPI order, unpaid; described by the coordinator, REPLICA of
    the words and URL only): after the QR expired Samsung opened an order-confirmation page that still waits for the
    payment. It must never count as paid, and its order number goes on the row. (Order number made up, same shape.)"""
    URL = "https://shop.samsung.com/in/orderConfirmation;orderCode=IN261219-10000123_7;isPaymentAwaiting=true?viewEnd=true"
    TEXT = ("Thank you. Your order has been received\nYour payment confirmation is still awaited. Your order will be "
            "processed post realization of the payment.\nOrder number: IN261219-10000123")
    START = "https://shop.samsung.com/in/checkout/one?step=CHECKOUT_STEP_PAYMENT"

    def test_awaiting_page_is_not_paid(self):
        state, words = upi_watch.classify(self.URL, self.TEXT, False, self.START)
        self.assertEqual(state, "unpaid_order")
        self.assertIn("still awaited", words)
        self.assertEqual(upi_watch.awaiting_order(self.URL, self.TEXT)[0], "IN261219-10000123")
        self.assertEqual(upi_watch.awaiting_order(self.URL, "")[0], "IN261219-10000123")   # from orderCode, no '_7'

    def test_paid_confirmation_reads_the_order_code(self):
        url = "https://shop.samsung.com/in/orderConfirmation;orderCode=IN261219-10000123_7?viewEnd=true"
        self.assertEqual(upi_watch.classify(url, "Thank you. Your order has been received", False, self.START),
                         ("paid", "IN261219-10000123"))

    def test_qr_timer_in_minutes_and_seconds(self):
        self.assertEqual(upi_watch.expiry_text("Scan QR & Pay\nThis QR code will expire 04M : 59S"), "04:59")
        self.assertEqual(upi_watch.expiry_text("QR expires in 04:59"), "04:59")

    def test_watch_ends_unpaid_with_the_order_number_on_the_row(self):
        fresh_log()
        engine = new_engine()
        engine.run_context = {"account": 1, "product_name": "Test Phone X", "payment_method": "upi", "recorded": False}
        engine.record_order("awaiting_upi_qr", "Awaiting UPI payment", "QR shown", "UPI")

        class Page:
            window_handles = ["w"]
            current_window_handle = "w"
            current_url = self.URL

            class switch_to:  # noqa: N801
                @staticmethod
                def default_content():
                    pass

                @staticmethod
                def window(h):
                    pass

            def execute_script(self, *a):
                return None

            def find_element(self, *a):
                return type("B", (), {"text": SamsungAwaitingPaymentPage.TEXT})()

            def find_elements(self, *a):
                return []

        engine.driver = Page()
        with mock.patch.object(upi_watch, "capture_qr", return_value=None):
            engine.state["upi"] = {"state": "waiting", "kind": "upi", "since": time.time(), "order_id": ""}
            upi_watch._watch(engine, engine.driver, threading.Event(), time.time() + 30, self.START)
        self.assertEqual(engine.state["upi"]["state"], "expired")
        row = rows()[-1]
        self.assertEqual((row["order_id"], row["status"]), ("IN261219-10000123", "Payment pending"), row)
        self.assertIn("still awaited", row["details"])


# --------------------------------------------------------------------------------------------------------------------
# headless Chrome on the synthetic Samsung guest pages (tests_data/brand/samsung, made-up values)
# --------------------------------------------------------------------------------------------------------------------
try:
    import test_brand_samsung as tbs
except Exception:  # noqa: BLE001
    tbs = None

BANK_PAGE = (b"<html><body><h2>Secure bank page (REPLICA)</h2><p>Enter the One Time Password (OTP) sent to your mobile</p>"
             b"<input name='otp' autocomplete='one-time-code' maxlength='6'><button>Submit</button></body></html>")
# REPLICA of what Samsung's page code does once details are entered (not in the synthetic pages, which carry no scripts):
# the card / net-banking button enables when the panel is filled; 'Find your bank*' draws its list when clicked; the
# enabled button sends the page to the bank. Each press of an enabled pay button is counted (sessionStorage 'pressed').
EXTRA_SHIM = r"""
(function(){
  const txt = e => (e ? (e.innerText || e.textContent || '') : '').replace(/\s+/g, ' ').trim();
  const open = () => [...document.querySelectorAll('mat-expansion-panel[data-index]')].find(p =>
      (p.querySelector('mat-expansion-panel-header') || {getAttribute: () => ''}).getAttribute('aria-expanded') === 'true');
  const payBtn = p => [...p.querySelectorAll('.mat-expansion-panel-body button')].find(b => /confirm order and pay/i.test(txt(b)));
  const refresh = () => { const p = open(); if (!p) return; const b = payBtn(p); if (!b) return;
    const v = n => (p.querySelector('input[formcontrolname=' + n + ']') || {}).value || '';
    let ok = false;
    if (p.querySelector('input[formcontrolname=cardNumber]')) ok = ['cardNumber', 'cardName', 'cardExpiry', 'cardCvv'].every(n => v(n));
    else ok = [...p.querySelectorAll('input[type=radio]')].some(r => r.checked) ||
              !!txt(p.querySelector('mat-select[formcontrolname=bank]'));
    b.disabled = !ok; b.classList.toggle('disabled', !ok); };
  // REPLICA pop-ups (owner, 19 Dec): a 'Samsung Week' offer dialog on the payment step and a chat bubble on every page,
  // and a PRE-TICKED 'Save this card' box in the card panel next to the (ticked) terms box
  const addPopups = () => {
    if (!document.body) return;
    if (/CHECKOUT_STEP_PAYMENT/.test(location.search) && !sessionStorage.getItem('promo_closed') && !document.querySelector('.sw-promo')) {
      const d = document.createElement('div'); d.className = 'sw-promo'; d.setAttribute('role', 'dialog');
      d.style.cssText = 'position:fixed;top:10px;right:10px;width:420px;height:150px;background:#fff;border:1px solid #000;z-index:9999';
      d.innerHTML = '<p>Samsung Week: exclusive offers on Galaxy phones!</p><button class="sw-sub">Subscribe</button> <button class="sw-no">No thanks</button>';
      document.body.appendChild(d); }
    // REPLICA of Samsung's Sprinklr chat prompt (structure from the saved pages: div.spr-chat__proactive-box with the
    // 'Proactive Prompt' iframe, and the 'Open chat' trigger button; the words / × inside the frame as seen live 15:53)
    if (!sessionStorage.getItem('bubble_closed') && !document.querySelector('.spr-chat__proactive-box')) {
      const app = document.createElement('div'); app.id = 'spr-live-chat-app';
      app.innerHTML = '<div class="spr-chat__proactive-box spr-live-chat-frame" style="position:fixed;bottom:80px;right:10px;' +
        'width:320px;height:110px;z-index:9999"><iframe name="spr-chat__proactive-frame" title="Proactive Prompt" ' +
        'style="width:320px;height:110px;border:0"></iframe></div>' +
        '<div class="spr-chat__trigger-box"><button id="spr-chat__trigger-button" aria-label="Open chat " ' +
        'style="position:fixed;bottom:10px;right:10px;width:60px;height:60px"></button></div>';
      document.body.appendChild(app);
      app.querySelector('iframe').srcdoc = '<p>Got questions? Chat with our experts for Samsung Week!</p>' +
        '<button class="chat-now">Chat now</button><button aria-label="Close" class="x">\u00d7</button>' +
        '<script>document.querySelector(".x").onclick = () => { parent.sessionStorage.setItem("bubble_closed", "1");' +
        ' parent.document.querySelector(".spr-chat__proactive-box").remove(); };' +
        ' document.querySelector(".chat-now").onclick = () => parent.sessionStorage.setItem("chat_opened", "1");<\/script>';
      document.getElementById('spr-chat__trigger-button').onclick = () => sessionStorage.setItem('chat_opened', '1'); }
    const p = open();
    if (p && p.querySelector('input[formcontrolname=cardNumber]') && !p.querySelector('#save-card')) {
      const t = p.querySelector('app-payment-modes-terms-and-conditions') || p.querySelector('.mat-expansion-panel-body');
      const w = document.createElement('mat-checkbox');
      w.innerHTML = '<input type="checkbox" id="save-card" checked><label for="save-card">Save this card for faster checkout</label>';
      t.parentNode.insertBefore(w, t); }
  };
  setInterval(addPopups, 150);
  document.addEventListener('click', ev => {
    const box = ev.target.closest('input[type=checkbox]');
    if (box && box.id !== 'save-card') sessionStorage.setItem('terms_touched', '1');
    if (ev.target.closest('.sw-sub')) { sessionStorage.setItem('subscribed', '1'); return; }
    if (ev.target.closest('.sw-no')) { sessionStorage.setItem('promo_closed', '1'); ev.target.closest('.sw-promo').remove(); return; }
  }, true);
  document.addEventListener('change', ev => {   // how often 'Scan QR and Pay' is chosen (once: before the gate)
    const b = ev.target.closest('mat-radio-button');
    if (b && /scan qr and pay/i.test(b.textContent || '') && ev.target.checked)
      sessionStorage.setItem('qr_chosen', String(+(sessionStorage.getItem('qr_chosen') || 0) + 1));
  }, true);
  // REPLICA of Samsung's card check (seen live 19 Dec 16:2x): a DEBIT card (numbers starting 4000 here) typed into the
  // 'Credit Card' panel -> page banner + 'Please enter a valid card number'; a number Samsung rejects (starting 5100
  // here) -> the field error in any panel
  const cardCheck = () => {
    document.querySelectorAll('.test-banner').forEach(b => b.remove());
    document.querySelectorAll('mat-error.test-err').forEach(e => e.remove());
    const p = open(); if (!p) return; const n = p.querySelector('input[formcontrolname=cardNumber]'); if (!n) return;
    const v = (n.value || '').replace(/\D/g, ''); if (v.length < 16) return;
    const err = () => { const e = document.createElement('mat-error'); e.className = 'test-err';
      e.textContent = 'Please enter a valid card number'; (n.closest('mat-form-field') || n.parentNode).appendChild(e); };
    if (v.startsWith('4000') && txt(p.querySelector('.payment-title')) === 'Credit Card') {
      const b = document.createElement('div'); b.className = 'test-banner alert';
      b.style.cssText = 'position:fixed;top:0;left:0;width:600px;height:60px;background:#fdd;z-index:9998';
      b.innerHTML = '<b>Oops! Something went wrong</b> Please use the Debit Card Section for payment as the entered card is a Debit Card.';
      document.body.appendChild(b); err(); }
    if (v.startsWith('5100')) err(); };
  document.addEventListener('input', () => setTimeout(cardCheck, 0), true);
  document.addEventListener('input', () => setTimeout(refresh, 0), true);
  document.addEventListener('change', () => setTimeout(refresh, 0), true);
  document.addEventListener('click', ev => {
    const sel = ev.target.closest('mat-select[formcontrolname=bank]');
    if (sel) { document.querySelectorAll('.nb-list').forEach(o => o.remove());
      const ov = document.createElement('div'); ov.className = 'nb-list cdk-overlay-container';
      ov.innerHTML = ['BankofBaroda', 'PunjabNationalBank', 'PunjabNationalBankCorporateBanking', 'YesBank']
        .map(x => '<mat-option role="option"><span>' + x + '</span></mat-option>').join('');
      ov.__sel = sel; document.body.appendChild(ov); return; }
    const opt = ev.target.closest('.nb-list mat-option');
    if (opt) { const ov = opt.closest('.nb-list'); ov.__sel.innerHTML = '<span>' + txt(opt) + '</span>'; ov.remove();
               setTimeout(refresh, 0); return; }
    const b = ev.target.closest('button');
    if (b && /confirm order and pay/i.test(txt(b)) && !b.disabled) {
      const p = open(); const v = n => (p.querySelector('input[formcontrolname=' + n + ']') || {}).value || '';
      const radio = [...p.querySelectorAll('input[type=radio]')].find(r => r.checked);
      sessionStorage.setItem('pressed', String(+(sessionStorage.getItem('pressed') || 0) + 1));
      sessionStorage.setItem('paid', JSON.stringify({panel: txt(p.querySelector('.payment-title')),
        number: v('cardNumber'), name: v('cardName'), expiry: v('cardExpiry'), cvv_len: v('cardCvv').length,
        bank_code: radio ? radio.value : '', bank_list: txt(p.querySelector('mat-select[formcontrolname=bank]')),
        save_card: !!(p.querySelector('#save-card') || {}).checked,
        terms: [...p.querySelectorAll('input[type=checkbox]')].filter(c => c.id !== 'save-card').map(c => c.checked)}));
      // 24 Dec 2026 live REPLICA: Samsung answered the card Pay on its own payment page (&paymenterror=601)
      if (sessionStorage.getItem('pay_fails')) { setTimeout(() => {
        history.replaceState(null, '', location.pathname + location.search + '&paymenterror=601');
        const m = document.createElement('div'); m.className = 'payment-error-banner';
        m.innerText = 'Your payment has failed! Please click here to see the possible reasons of payment failure. ' +
                      'If any money is deducted, it will be refunded within 7-10 business days';
        document.body.prepend(m); }, 200); return; }
      setTimeout(() => { location.href = '/bank_otp.html'; }, 200); }
  }, true);
})();
"""


if tbs is not None:
    class OrderHandler(tbs.Handler):
        def do_GET(self):
            path = self.path.partition("?")[0]
            if path in ("/bank_otp.html", "/__shim.js"):
                body = BANK_PAGE if path == "/bank_otp.html" else (tbs.SHIM + EXTRA_SHIM).encode()
                self.send_response(200)
                self.send_header("Content-Type", "text/html" if path.endswith(".html") else "application/javascript")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            super().do_GET()


@unittest.skipIf(os.environ.get("SKIP_BROWSER_TESTS") or tbs is None, "browser tests disabled")
class SamsungOrdersOnSavedPages(unittest.TestCase):
    """The whole brand pipeline (product page -> guest checkout -> payment) on the synthetic Samsung pages."""
    ADDRESS = {"label": "Testapuri office", "name": "Testraj Singh", "mobile": "9000000001",
               "house": "Second Floor, AB-12C, Village Samplepur", "area": "Samplepur Road, Testapuri",
               "city": "New Delhi", "state": "Delhi", "pincode": "110001"}

    @classmethod
    def setUpClass(cls):
        cls.srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(OrderHandler, directory=str(tbs.PAGES)))
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()
        cls.base = f"http://127.0.0.1:{cls.srv.server_address[1]}"
        from selenium import webdriver
        o = webdriver.ChromeOptions()
        for a in ("--headless=new", "--window-size=1400,1000", "--host-resolver-rules=MAP * ~NOTFOUND , EXCLUDE 127.0.0.1"):
            o.add_argument(a)
        cls.d = webdriver.Chrome(options=o)
        review_guard.install(cls.d)

    @classmethod
    def tearDownClass(cls):
        cls.d.quit()
        cls.srv.shutdown()

    def setUp(self):
        fresh_log()
        self.d.get(self.base + "/cart_one_item.html")
        self.d.execute_script("sessionStorage.clear()")
        from brand_checkout.samsung import SamsungAdapter
        self.patches = [mock.patch.object(SamsungAdapter, "cart_url", self.base + "/cart_one_item.html"),
                        mock.patch.object(brand_orders.service, "guest_contact", return_value=CONTACT)]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in self.patches:
            p.stop()

    def run_order(self, background=False, cards=None, **kw):
        engine = new_engine()
        engine.imported_cards = cards or []

        def launch(account, url=None):
            if url:
                self.d.get(url)
            return self.d   # engine.driver stays None: no live-view capture / payment watcher thread in tests
        engine.launch_browser = launch
        req = make_req(product_url=self.base + "/product_s25_buy_untouched.html", delivery_address=self.ADDRESS,
                       _adapter_options={"wait_s": 2, "allow_any_host": True}, **kw)
        self.assertTrue(ua.begin_run(engine, req))
        fn, args = ua.pipeline_call(engine, "samsung", req)
        if background:
            t = threading.Thread(target=fn, args=args, daemon=True)
            t.start()
            return engine, t
        fn(*args)
        return engine, None

    def js(self, s):
        return self.d.execute_script(s)

    def open_card_values(self):
        return self.js(r"""const p = [...document.querySelectorAll('mat-expansion-panel[data-index]')].find(x =>
            x.querySelector('mat-expansion-panel-header').getAttribute('aria-expanded') === 'true');
            const v = n => (p.querySelector('input[formcontrolname=' + n + ']') || {}).value || '';
            return [p.querySelector('.payment-title').textContent.trim(), v('cardNumber').replace(/ /g, ''), v('cardName'),
                    v('cardExpiry'), v('cardCvv').length];""")

    def test_upi_real_run_presses_place_order_once_after_approval_and_shows_the_qr(self):
        engine, t = self.run_order(background=True)
        self.assertTrue(wait_for(lambda: engine.state["status"] in ("awaiting_confirmation", "error"), 90),
                        engine.state["logs"][-6:])
        self.assertEqual(engine.state["status"], "awaiting_confirmation", engine.state["logs"][-6:])
        self.assertIn("CHECKOUT_STEP_PAYMENT", self.d.current_url)
        self.assertIsNone(self.js("return window.__placed || null"))          # nothing pressed before the approval
        # one click at the gate: 'Scan QR and Pay' already chosen, 'Place Order' enabled, 'Pay with UPI ID' untouched
        at_gate = self.js(r"""const p = [...document.querySelectorAll('mat-expansion-panel[data-index]')]
            .find(x => /UPI/.test((x.querySelector('.payment-title') || {}).textContent || ''));
            const chosen = [...p.querySelectorAll('mat-radio-button')].filter(b => b.querySelector('input').checked).map(b => b.textContent.trim());
            const b = [...p.querySelectorAll('button')].find(x => /place order/i.test(x.textContent));
            return [chosen, !b.disabled];""")
        self.assertEqual(at_gate, [["Scan QR and Pay"], True])
        engine.approval_event.set()
        t.join(60)
        self.assertEqual(self.js("return window.__placed"), 1)
        self.assertEqual(self.js("return sessionStorage.getItem('qr_chosen')"), "1")   # not re-chosen after approval
        self.assertEqual(engine.state["status"], "awaiting_upi_qr", engine.state["logs"][-6:])
        self.assertTrue(engine.state["upi"]["qr"].startswith("data:image/png;base64,"))
        row = rows()[-1]
        self.assertEqual((row["status"], row["card_last4"]), ("Awaiting UPI payment", "UPI"), row)
        self.assertIn("Testraj Singh", order_log.readable_address(row["delivery_address"]))   # the row carries the address

    def test_upi_test_only_run_stops_at_the_gate(self):
        engine, _ = self.run_order(rehearsal=True)
        self.assertIsNone(self.js("return window.__placed || null"))
        row = rows()[-1]
        self.assertEqual(row["status"], "Rehearsed", (row, engine.state["logs"][-6:]))
        self.assertNotIn("Place Order", self.js("return window.__clicks || []"))

    def test_card_from_the_saved_card_into_samsungs_boxes_then_awaiting_bank(self):
        card = {"label": "Owner Visa", "name": "TESTRAJ SINGH", "number": "4000123412341234", "expiry": "12/2030",
                "cvv": "", "last4": "1234"}
        engine, t = self.run_order(background=True, payment_method="cards", card_cvv="123", cards=[card])
        self.assertTrue(wait_for(lambda: engine.state["status"] in ("awaiting_confirmation", "error"), 90),
                        engine.state["logs"][-6:])
        self.assertEqual(engine.state["status"], "awaiting_confirmation", engine.state["logs"][-6:])
        self.assertIn("Confirm order and pay", engine.state["final_pending"]["label"])
        # Samsung said the card is a DEBIT card: the Credit boxes were cleared and the card entered in 'Debit Card'
        self.assertEqual(self.open_card_values(), ["Debit Card", "4000123412341234", "TESTRAJ SINGH", "12/30", 3])
        self.assertTrue(any("Debit Card section" in line for line in engine.state["logs"]), engine.state["logs"][-8:])
        self.assertIsNone(self.js("return sessionStorage.getItem('pressed')"))  # not pressed before approval
        engine.approval_event.set()
        t.join(90)
        self.assertEqual(engine.state["status"], "awaiting_bank", engine.state["logs"][-6:])
        self.assertEqual(self.js("return sessionStorage.getItem('pressed')"), "1")
        paid = json.loads(self.js("return sessionStorage.getItem('paid')"))
        self.assertEqual((paid["panel"], paid["cvv_len"]), ("Debit Card", 3))
        # owner, 19 Dec: the pre-ticked save-card box was unticked, the terms box left as Samsung ticked it, the offer
        # pop-up and the chat bubble closed by their decline / X, the offer never accepted
        # (the synthetic page draws Samsung's pre-ticked terms box by its CSS class only; it must simply never be clicked)
        self.assertFalse(paid["save_card"])
        self.assertEqual([self.js(f"return sessionStorage.getItem('{k}')")
                          for k in ("promo_closed", "bubble_closed", "subscribed", "terms_touched", "chat_opened")],
                         ["1", "1", None, None, None])
        self.assertTrue(any("Samsung chat prompt" in line and "Got questions?" in line for line in engine.state["logs"]))
        row = rows()[-1]
        self.assertEqual((row["status"], row["card_last4"]), ("Awaiting bank login", "1234"), row)
        self.assertNotIn("4000123412341234", json.dumps(engine.state["logs"]))   # the number is never logged

    def test_card_payment_samsung_says_failed_is_a_failed_row_not_awaiting_otp(self):
        # 24 Dec 2026 live: '...&paymenterror=601' + "Your payment has failed!" was reported as "Awaiting card OTP"
        card = {"label": "Owner Visa", "name": "TESTRAJ SINGH", "number": "4000123412341234", "expiry": "12/2030",
                "cvv": "", "last4": "1234"}
        self.d.get(self.base + "/cart_one_item.html")
        self.js("sessionStorage.setItem('pay_fails', '1')")
        engine, _ = self.run_order(payment_method="cards", card_cvv="123", cards=[card], auto_approve_pay=True)
        self.assertEqual(self.js("return sessionStorage.getItem('pressed')"), "1", engine.state["logs"][-8:])
        self.assertEqual(engine.state["status"], "error", engine.state["logs"][-8:])
        row = rows()[-1]
        self.assertEqual(row["status"], "Failed", row)
        self.assertNotIn("Awaiting", row.get("status_title", "") + row["status"])
        self.assertIn("Your payment has failed!", row["details"])
        self.assertIn("Samsung payment error 601", row["details"])
        self.assertEqual(row.get("money_state"), "not_paid", row)
        self.assertNotIn("4000123412341234", json.dumps(engine.state["logs"]) + json.dumps(row))

    def test_card_test_only_fills_the_card_like_the_marketplaces_and_stops_at_the_gate(self):
        card = {"label": "Owner Visa", "name": "TESTRAJ SINGH", "number": "4000123412341234", "expiry": "12/2030",
                "cvv": "", "last4": "1234"}
        engine, _ = self.run_order(payment_method="cards", card_cvv="123", cards=[card], rehearsal=True)
        self.assertEqual(self.open_card_values(), ["Debit Card", "4000123412341234", "TESTRAJ SINGH", "12/30", 3])
        self.assertEqual(self.js("return [...document.querySelectorAll('#save-card')].filter(c => c.checked).length"), 0)
        self.assertIsNone(self.js("return sessionStorage.getItem('pressed')"))
        row = rows()[-1]
        self.assertEqual(row["status"], "Rehearsed", (row, engine.state["logs"][-6:]))
        self.assertIn("Confirm order and pay", row["details"])

    def test_a_store_error_left_on_the_card_form_fails_and_is_never_rehearsed(self):
        card = {"label": "Owner Mastercard", "name": "TESTRAJ SINGH", "number": "5100123412349876", "expiry": "12/2030",
                "cvv": "", "last4": "9876"}
        engine, _ = self.run_order(payment_method="cards", card_cvv="123", cards=[card], rehearsal=True)
        row = rows()[-1]
        self.assertNotEqual(row["status"], "Rehearsed", row)
        self.assertIn("error on its card form: 'Please enter a valid card number' (card ending 9876)", row["details"])
        self.assertIn("Nothing was pressed or ordered", row["details"])
        self.assertIsNone(self.js("return sessionStorage.getItem('pressed')"))
        self.assertEqual(self.open_card_values()[1:4], ["", "", ""])          # the boxes were emptied before failing
        everything = json.dumps(engine.state["logs"]) + json.dumps(row)
        self.assertNotIn("5100123412349876", everything)
        self.assertNotIn("5100 1234 1234 9876", everything)

    def test_netbanking_picks_the_featured_bank_asked_for(self):
        engine, _ = self.run_order(payment_method="netbanking", bank_name="ICICI Bank", auto_approve_pay=True)
        self.assertEqual(engine.state["status"], "awaiting_bank", engine.state["logs"][-8:])
        paid = json.loads(self.js("return sessionStorage.getItem('paid')"))
        self.assertEqual((paid["panel"], paid["bank_code"]), ("Net Banking", "ICIB"))
        self.assertTrue(any("AUTO-APPROVED" in line for line in engine.state["logs"]))   # through the same gate
        self.assertEqual(rows()[-1]["card_last4"], "NETBANKING")

    def test_netbanking_picks_a_bank_from_find_your_bank(self):
        engine, _ = self.run_order(payment_method="netbanking", bank_name="Punjab National Bank", auto_approve_pay=True)
        self.assertEqual(engine.state["status"], "awaiting_bank", engine.state["logs"][-8:])
        paid = json.loads(self.js("return sessionStorage.getItem('paid')"))
        self.assertEqual((paid["bank_code"], paid["bank_list"]), ("", "PunjabNationalBank"))


# --------------------------------------------------------------------------------------------------------------------
# Apple: the payment step on the SYNTHETIC payment pages (tests_data/brand/apple: hand-written, made-up values; Apple's
# review page after 'Review Your Order' is NOT seen live; the replica below only gives it a final button so the gate /
# bank hand-over can be exercised)
# --------------------------------------------------------------------------------------------------------------------
APPLE_DATA = HERE / "tests_data" / "brand" / "apple"
# REPLICA of Apple's review page from the owner-pasted description (19 Dec 2026 ~13:35; no snapshot yet): 'Ready to place
# your order?', 'Your Total', a Terms & Conditions of Sale box (unticked; the final button waits for it), plus a
# pre-ticked marketing box to prove it is unticked; final button 'Continue to UPI Payment' / 'Continue to Net Banking
# Payment' (data-autom continue-button-placeOrder). What Apple shows after that press is NOT known: /upi_qr.html and
# /bank_otp.html stand in for it.
APPLE_REVIEW_REPLICA = """document.querySelector('[data-autom=continue-button-review]').addEventListener('click', ev => {
  ev.preventDefault(); sessionStorage.setItem('reviewed', '1');
  const code = (document.querySelector('input[data-autom^="checkout-billingOptions-"]:checked') || {getAttribute: () => ''})
                 .getAttribute('data-autom').replace('checkout-billingOptions-', '');
  const words = code === 'UPI' ? 'Continue to UPI Payment' : code === 'NET_BANKING' ? 'Continue to Net Banking Payment' : 'Place Your Order';
  document.body.innerHTML = '<h1>Ready to place your order? Let&#39;s make sure everything&#39;s right.</h1>' +
    '<p>Payment Details</p><p>Change</p><p>Pay with: ' + (code === 'UPI' ? 'UPI' : 'Net Banking – HDFC Bank - Retail') +
    '</p><p>Billing address: Test Person, Testpur 110001</p>' +
    '<p>Your Total</p><p>Total ₹12,999.00</p><p>Terms</p>' +
    '<input type=checkbox id="checkout.review.termsCheckbox" data-autom="review-termsCheckbox">' +
    '<label for="checkout.review.termsCheckbox">I agree to the Terms and Conditions of Sale</label><br>' +
    '<input type=checkbox id=news checked><label for=news>Send me news, offers and updates by email</label><br>' +
    '<button data-autom="continue-button-placeOrder" disabled>' + words + '</button>';
  const t = document.getElementById('checkout.review.termsCheckbox'), b = document.querySelector('[data-autom=continue-button-placeOrder]');
  t.addEventListener('change', () => { b.disabled = !t.checked; });
  b.addEventListener('click', () => { sessionStorage.setItem('placed', '1');
    sessionStorage.setItem('boxes', JSON.stringify([t.checked, document.getElementById('news').checked]));
    location.href = code === 'UPI' ? '/upi_qr.html' : '/bank_otp.html'; }); }, true);"""
UPI_QR_PAGE = ("<html><body><h2>Scan the QR code with any UPI app (REPLICA: Apple's page is not seen yet)</h2>"
               "<img alt='UPI QR code' width='240' height='240' src='" + QR + "'><p>QR expires in 04:59</p></body></html>").encode()


class AppleHandler(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_GET(self):
        page = {"/bank_otp.html": BANK_PAGE, "/upi_qr.html": UPI_QR_PAGE}.get(self.path.partition("?")[0])
        if page is not None:
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.send_header("Content-Length", str(len(page)))
            self.end_headers()
            self.wfile.write(page)
            return
        super().do_GET()


@unittest.skipIf(os.environ.get("SKIP_BROWSER_TESTS"), "browser tests disabled")
class ApplePaymentOnSavedPages(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(AppleHandler, directory=str(APPLE_DATA)))
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()
        cls.base = f"http://127.0.0.1:{cls.srv.server_address[1]}"
        from selenium import webdriver
        o = webdriver.ChromeOptions()
        for a in ("--headless=new", "--window-size=1400,950", "--host-resolver-rules=MAP * ~NOTFOUND , EXCLUDE 127.0.0.1"):
            o.add_argument(a)
        cls.d = webdriver.Chrome(options=o)
        review_guard.install(cls.d)

    @classmethod
    def tearDownClass(cls):
        cls.d.quit()
        cls.srv.shutdown()

    def pay(self, page, method, rehearsal=False, engine=None, **ctx):
        from brand_checkout.apple import AppleAdapter
        fresh_log()
        self.d.get(f"{self.base}/{page}")
        self.d.execute_script("sessionStorage.clear()")
        self.d.execute_script(APPLE_REVIEW_REPLICA)
        engine = engine or new_engine("Apple")
        ctx.setdefault("auto_approve_pay", True)
        req = make_req(product_name="Test Phone X", payment_method=method, rehearsal=rehearsal, **ctx)
        self.assertTrue(ua.begin_run(engine, req))
        a = AppleAdapter(self.d, engine.log)
        a.wait_s = a.step_wait_s = 3
        engine.brand_adapter = a
        system = PAYMENT_SYSTEMS["apple"]
        try:
            with review_guard.guarded(engine):
                system.process_payment(self.d, engine, "Test Phone X", payment_method=method)
        except Exception as exc:  # noqa: BLE001
            engine.handle_pipeline_error(exc)
        return engine

    def ss(self, key):
        return self.d.execute_script(f"return sessionStorage.getItem('{key}')")

    def test_netbanking_bank_then_review_page_then_the_gated_final_press(self):
        engine = self.pay("pay_4_netbanking.html", "netbanking", bank_name="HDFC Bank")
        self.assertEqual(engine.state["status"], "awaiting_bank", engine.state["logs"][-8:])
        self.assertEqual((self.ss("reviewed"), self.ss("placed")), ("1", "1"))
        self.assertEqual(json.loads(self.ss("boxes")), [True, False])   # T&C of Sale ticked, marketing box unticked
        logs = engine.state["logs"]
        self.assertTrue(any("'HDFC Bank - Retail' chosen" in line for line in logs), logs[-8:])
        self.assertTrue(any("AUTO-APPROVED" in line and "Continue to Net Banking Payment" in line for line in logs))
        self.assertEqual(rows()[-1]["card_last4"], "NETBANKING")

    def test_test_only_stops_one_click_before_ordering(self):
        engine = self.pay("pay_4_netbanking.html", "netbanking", rehearsal=True, bank_name="HDFC Bank")
        self.assertEqual(self.ss("reviewed"), "1")          # 'Review Your Order' is not the order button (owner approved)
        self.assertIsNone(self.ss("placed"))
        self.assertTrue(self.d.execute_script("return document.getElementById('checkout.review.termsCheckbox').checked"))
        self.assertFalse(self.d.execute_script("return document.getElementById('news').checked"))
        row = rows()[-1]
        self.assertEqual(row["status"], "Rehearsed", (row, engine.state["logs"][-6:]))
        self.assertIn("Continue to Net Banking Payment", row["details"])

    def test_upi_goes_through_the_review_page_and_waits_for_the_qr(self):
        engine = new_engine("Apple")
        t = threading.Thread(target=self.pay, args=("pay_3_upi.html", "upi"),
                             kwargs={"engine": engine, "auto_approve_pay": False}, daemon=True)
        t.start()
        self.assertTrue(wait_for(lambda: engine.state.get("status") in ("awaiting_confirmation", "error"), 60),
                        engine.state["logs"][-6:])
        self.assertEqual(engine.state["status"], "awaiting_confirmation", engine.state["logs"][-6:])
        self.assertIn("Continue to UPI Payment", engine.state["final_pending"]["label"])
        self.assertIsNone(self.ss("placed"))                  # nothing pressed before the approval
        engine.approval_event.set()
        t.join(60)
        self.assertEqual(engine.state["status"], "awaiting_upi_qr", engine.state["logs"][-6:])
        self.assertEqual(self.ss("placed"), "1")
        self.assertEqual(json.loads(self.ss("boxes")), [True, False])
        self.assertIn("not been seen live", rows()[-1]["details"])

# --------------------------------------------------------------------------------------------------------------------
# vivo (23 Dec 2026): a SYNTHETIC signed-in confirm page (tests_data/brand/vivo/confirm_signed_in.html: only the
# structure the adapter reads, made-up values). The product / cart steps are covered in test_brand_vivo.py; here the
# run starts on the confirm page and goes through the real adapter steps, the order pipeline and the payment processor.
# --------------------------------------------------------------------------------------------------------------------
VIVO_PAGES = HERE / "tests_data" / "brand" / "vivo"
# REPLICA: vivo's 'Place order' opens its payment page (24 Dec 2026 live: pay.vivo.com/global/cashier; the synthetic
# cashier + Paytm pop-ups are tests_data/brand/vivo/global/cashier.html, paytm_nb.html and paytm_card.html)
VIVO_PLACE_ORDER_JS = r"""document.addEventListener('click', ev => {
  const b = ev.target.closest('.btn-buy');
  if (!b) return;
  sessionStorage.setItem('placed', String(+(sessionStorage.getItem('placed') || 0) + 1));
  if (!window.__stay) setTimeout(() => { location.href = '/global/cashier.html?orderNo=V261223000123'; }, 150);
}, true);"""


@unittest.skipIf(os.environ.get("SKIP_BROWSER_TESTS"), "browser tests disabled")
class VivoOrdersOnSavedConfirmPage(unittest.TestCase):
    ADDRESS = {"label": "Test office", "name": "Test Person", "mobile": "9000000051", "house": "Flat 1, Test Building",
               "area": "Test Road, Testpur", "city": "New Delhi", "state": "Delhi", "pincode": "110001"}

    @classmethod
    def setUpClass(cls):
        handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=str(VIVO_PAGES))
        handler.log_message = lambda *a, **k: None
        cls.srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()
        cls.base = f"http://127.0.0.1:{cls.srv.server_address[1]}"
        from selenium import webdriver
        o = webdriver.ChromeOptions()
        for a in ("--headless=new", "--window-size=1400,1000", "--host-resolver-rules=MAP * ~NOTFOUND , EXCLUDE 127.0.0.1"):
            o.add_argument(a)
        cls.d = webdriver.Chrome(options=o)
        review_guard.install(cls.d)

    @classmethod
    def tearDownClass(cls):
        cls.d.quit()
        cls.srv.shutdown()

    def setUp(self):
        fresh_log()
        self.d.get(self.base + "/confirm_signed_in.html")
        self.d.execute_script("sessionStorage.clear()")
        from brand_checkout.vivo import VivoAdapter
        self.patches = [mock.patch.object(VivoAdapter, "confirm_path", "/confirm_signed_in.html"),
                        mock.patch.object(VivoAdapter, "wait_s", 2.0),
                        mock.patch.object(brand_orders.base, "run_checkout", side_effect=self.fake_checkout)]
        for p in self.patches:
            p.start()
        self.stay = False

    def tearDown(self):
        for p in self.patches:
            p.stop()
        handles = self.d.window_handles            # the bank's tab a Net Banking run opened
        for h in handles[1:]:
            self.d.switch_to.window(h)
            self.d.close()
        self.d.switch_to.window(handles[0])

    def fake_checkout(self, adapter, url, address=None, between=None, **kw):
        """Product -> cart -> 'Check out' replaced by opening the saved confirm page; the signed-in steps are real."""
        self.d.get(self.base + "/confirm_signed_in.html")
        self.d.execute_script(VIVO_PLACE_ORDER_JS + ("window.__stay = true;" if self.stay else ""))
        steps = []
        for make in (lambda: adapter.select_address(address or {}), adapter.read_payment_methods, adapter.final_review):
            r = make()
            steps.append(r.as_dict())
            if not r.ok:
                break
        last = steps[-1]
        return {"state": last["state"], "stopped_at": last["step"], "detail": last["detail"],
                "store_words": last["store_words"], "steps": steps}

    def run_order(self, background=False, cards=None, address=None, **kw):
        engine = new_engine("Vivo")
        engine.imported_cards = cards or []
        engine.launch_browser = lambda account, url=None: self.d   # engine.driver stays None: no watcher thread
        req = make_req(product_name="vivo Test Phone X 5G 4GB+64GB Alpha Blue",
                       product_url="https://shop.vivo.com/in/product/10001", delivery_address=address or self.ADDRESS,
                       _adapter_options={"wait_s": 2}, **kw)
        self.assertTrue(ua.begin_run(engine, req))
        fn, args = ua.pipeline_call(engine, "vivo", req)
        if background:
            t = threading.Thread(target=fn, args=args, daemon=True)
            t.start()
            return engine, t
        fn(*args)
        return engine, None

    def placed(self):
        return self.d.execute_script("return sessionStorage.getItem('placed')")

    def test_upi_place_order_only_after_approval_then_paytms_qr_on_vivos_page(self):
        engine, t = self.run_order(background=True)
        self.assertTrue(wait_for(lambda: engine.state["status"] in ("awaiting_confirmation", "error"), 60),
                        engine.state["logs"][-6:])
        self.assertEqual(engine.state["status"], "awaiting_confirmation", engine.state["logs"][-6:])
        label = engine.state["final_pending"]["label"]
        self.assertIn("Place order", label)
        self.assertIn("UPI on Vivo's payment page", label)
        self.assertIn("₹12,999.00", label)
        time.sleep(0.5)
        self.assertIsNone(self.placed())                                  # nothing pressed while waiting
        engine.approval_event.set()
        t.join(60)
        self.assertEqual(self.placed(), "1")                              # pressed exactly once
        self.assertEqual(engine.state["status"], "awaiting_upi_qr", engine.state["logs"][-6:])
        row = rows()[-1]
        self.assertEqual((row["status"], row["card_last4"]), ("Awaiting UPI payment", "UPI"), row)
        self.assertIn("V261223000123", row["details"])
        self.assertIn("Scan with any UPI App", row["details"])            # 24 Dec 2026: Paytm's QR reached
        ss = lambda k: self.d.execute_script("return sessionStorage.getItem(arguments[0])", k)
        self.assertEqual((ss("tile"), ss("paynow"), ss("untrusted"), ss("typed")), ("upi", "1", None, None))
        import upi_watch
        self.assertTrue(upi_watch.capture_qr(self.d))                     # the dashboard's QR capture finds it

    def test_account_order_limit_after_place_order_is_a_refusal_for_this_profile(self):
        # 24 Dec 2026 16:38 live (vivo profile 1): 'Maximum order limit reached on this account. Please use another
        # account.' after 'Place order'; the run must say vivo refused this account (bulk moves to the next profile)
        self.stay = True
        limit_js = r"""document.addEventListener('click', ev => { if (!ev.target.closest('.btn-buy')) return;
          setTimeout(() => { const w = document.createElement('div'); w.className = 'el-dialog__wrapper';
          w.innerText = 'Maximum order limit reached on this account. Please use another account. Confirm';
          document.body.appendChild(w); }, 100); }, true);"""
        orig = self.fake_checkout
        def fake(adapter, url, **kw):
            res = orig(adapter, url, **kw)
            self.d.execute_script(limit_js)
            return res
        brand_orders.base.run_checkout.side_effect = fake
        from payment_systems.brand_payment import BrandPaymentSystem
        with mock.patch.object(BrandPaymentSystem, "PAYMENT_PAGE_WAIT", 3):
            engine, _ = self.run_order(auto_approve_pay=True)
        self.assertEqual(self.placed(), "1")
        row = rows()[-1]
        self.assertIn("refused at 'place_order'", row["details"], row)
        self.assertIn("Maximum order limit reached on this account", row["details"])
        self.assertNotIn("unpaid order may exist", row["details"])
        import bulk_runner
        self.assertTrue(bulk_runner.brand_final(row["details"]))          # a store refusal: never retried on this profile

    def test_test_only_stops_at_place_order_and_never_presses_it(self):
        engine, _ = self.run_order(rehearsal=True)
        self.assertIsNone(self.placed())
        row = rows()[-1]
        self.assertEqual(row["status"], "Rehearsed", (row, engine.state["logs"][-6:]))
        self.assertIn("Place order", row["details"])

    def test_cod_is_refused_in_vivos_words(self):
        engine, _ = self.run_order(payment_method="cod")
        self.assertIsNone(self.placed())
        row = rows()[-1]
        self.assertEqual(row["status"], "COD not available", row)
        self.assertIn("Online payments", row["details"])

    def test_netbanking_picks_the_bank_on_paytm_and_real_clicks_pay_securely(self):
        engine, _ = self.run_order(payment_method="netbanking", bank_name="ICICI Bank", auto_approve_pay=True)
        self.assertEqual(self.placed(), "1")
        self.assertEqual(engine.state["status"], "awaiting_bank", engine.state["logs"][-8:])
        row = rows()[-1]
        self.assertEqual(row["card_last4"], "NETBANKING")
        self.assertIn("ICICI", row["details"])
        self.assertIn("/bank_login.html?bank=ICICI", self.d.current_url)    # the bank's tab, opened by a real click
        ss = lambda k: self.d.execute_script("return sessionStorage.getItem(arguments[0])", k)
        self.assertEqual((ss("paysecure"), ss("untrusted"), ss("typed")), ("ICICI", None, None))
        self.assertEqual(self.d.execute_script("return [uid.value, pwd.value]"), ["", ""])   # nothing typed at the bank

    # 24 Dec 2026 (owner): the run's saved card into Paytm's card boxes on vivo's cashier (made-up card numbers)
    CARD = {"label": "Owner Visa", "name": "TEST PERSON", "number": "4000123412341234", "expiry": "12/2030",
            "cvv": "", "last4": "1234"}

    def typed(self):
        return json.loads(self.d.execute_script("return sessionStorage.getItem('typed')") or "[]")

    def test_card_from_the_run_into_paytms_boxes_then_the_bank_otp(self):
        engine, _ = self.run_order(payment_method="cards", cards=[dict(self.CARD)], auto_approve_pay=True,
                                   card_cvv="456")
        self.assertEqual(self.placed(), "1")
        self.assertEqual(engine.state["status"], "awaiting_bank", engine.state["logs"][-8:])
        row = rows()[-1]
        self.assertEqual(row["card_last4"], "1234")
        self.assertIn("Card ending in 1234", row["details"])
        ss = lambda k: self.d.execute_script("return sessionStorage.getItem(arguments[0])", k)
        self.assertIn("/bank_otp.html", self.d.current_url)
        # the cashier's default tile (the card record has no debit / credit type), real clicks only, offers untouched,
        # 'Save this card' left unticked
        self.assertEqual((ss("paysecure_card"), ss("untrusted"), ss("apply_offer"), ss("save_card_at_pay")),
                         ("debit", None, None, "false"))
        typed = dict(self.typed())
        self.assertEqual(set(typed), {"cardNumber", "cardExpirationMonth", "cardExpirationYear", "cvv"})
        self.assertEqual((typed["cardNumber"].replace(" ", ""), typed["cardExpirationMonth"],
                          typed["cardExpirationYear"], typed["cvv"]), ("4000123412341234", "12", "30", "456"))
        said = json.dumps(engine.state["logs"]) + json.dumps(row)
        self.assertNotIn("4000123412341234", said)
        self.assertNotIn("456", tests_support.without_local_origins(said))  # the CVV is never logged (ports aside)
        self.assertFalse(engine.typing_lock.locked())

    def test_card_under_the_wrong_type_is_entered_once_more_under_the_other(self):
        self.d.execute_script("sessionStorage.setItem('card_is', 'credit')")   # REPLICA: Paytm says it is a credit card
        engine, _ = self.run_order(payment_method="cards", cards=[dict(self.CARD)], auto_approve_pay=True,
                                   card_cvv="456")
        self.assertEqual(engine.state["status"], "awaiting_bank", engine.state["logs"][-10:])
        ss = lambda k: self.d.execute_script("return sessionStorage.getItem(arguments[0])", k)
        self.assertEqual((ss("popup_closed"), ss("paysecure_card")), ("1", "credit"))
        logs = json.dumps(engine.state["logs"])
        self.assertIn("This is a credit card. Please use the Credit Card option.", logs)   # Paytm's words shown
        self.assertNotIn("4000123412341234", logs)

    def test_a_ticked_save_card_box_is_unticked_before_paying(self):
        self.d.execute_script("sessionStorage.setItem('store_card_ticked', '1')")
        engine, _ = self.run_order(payment_method="cards", cards=[dict(self.CARD)], auto_approve_pay=True,
                                   card_cvv="456")
        self.assertEqual(engine.state["status"], "awaiting_bank", engine.state["logs"][-8:])
        self.assertEqual(self.d.execute_script("return sessionStorage.getItem('save_card_at_pay')"), "false")

    def test_card_test_only_never_fills(self):
        self.run_order(rehearsal=True, payment_method="cards", cards=[dict(self.CARD)], card_cvv="456")
        self.assertIsNone(self.placed())
        self.assertEqual(self.typed(), [])
        self.assertEqual(rows()[-1]["status"], "Rehearsed")

    def test_place_order_that_does_not_open_the_payment_page_is_an_error_pointing_to_my_orders(self):
        self.stay = True
        engine, _ = self.run_order(auto_approve_pay=True)
        self.assertEqual(self.placed(), "1")
        row = rows()[-1]
        # 27 Dec 2026 (Phase B contract): the order may exist unpaid on vivo -> the Orders row says so
        self.assertEqual(row["status"], "Unpaid on store", row)
        self.assertIn("it closes by itself", row["details"])
        self.assertIn("payment page did not open", row["details"])
        self.assertIn("My Orders", row["details"])

    def test_an_address_not_saved_on_the_vivo_account_stops_before_payment(self):
        engine, _ = self.run_order(address={**self.ADDRESS, "house": "House 9, Other Lane", "area": "Dwarka",
                                            "pincode": "110075"})
        self.assertIsNone(self.placed())
        row = rows()[-1]
        self.assertEqual(row["status"], "Failed", row)
        self.assertIn("select_address", row["details"])


class StoreDomainsCoverOrderingStoresTests(unittest.TestCase):
    """24 Dec 2026 (live): every ordering store needs its web address in STORE_DOMAINS (Mi crashed with KeyError)."""
    def test_every_ordering_store_has_domains(self):
        import unified_automation as ua
        from payment_systems import ORDERING_STORES
        for store in ORDERING_STORES:
            self.assertIn(store, ua.STORE_DOMAINS, store)
        self.assertIn("mi.com", ua.STORE_DOMAINS["xiaomi"])


if __name__ == "__main__":
    unittest.main()
