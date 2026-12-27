"""17 Dec 2026 (live Croma recon, profile 4, Mastercard 1111, ₹218): after 'Place Order & Pay' Juspay showed
'Secure your card with Mastercard · Secure & Pay / Opt out for now' inside its frame; nothing declined it, the run was
set to 'awaiting bank' while the window never left croma.com/payment, and at 14:08:49 the empty card form was back.
Earlier (14:02) a 'Not Available for your pincode' item went through a whole cart round-trip before stopping.

Replicas of those screens (served from a folder inside this project on 127.0.0.1 = 'Croma' and localhost = 'the
bank'), headless Chrome, synthetic test card; no store or bank is contacted and nothing real is typed."""
import functools, http.server, os, shutil, sys, threading, time, unittest
from pathlib import Path
from unittest import mock
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE)); sys.path.insert(0, str(HERE / "automation"))
import tests_support  # noqa: F401,E402

REPLICA = HERE / "tests_data" / "_croma_replica"
TEST_CARD = {"number": "4111111111111111", "expiry": "12/30", "cvv": "123", "test": True}

PAYMENT = """<meta charset=utf-8><body style="font-family:sans-serif">
<div>Cart · Shipping · Payment</div>
<p>Payable amount: ₹218.00 <button style="width:120px;height:40px" onclick="location.href='/giftpay.html'">Pay Now</button></p>
<p>Instant discount on select brands will be applied on the bank verification (OTP) page.</p>
<input id=pin type=tel maxlength=6 placeholder="Enter Pincode" style="width:140px;height:30px">
<iframe id=jp src="/juspay_frame.html" style="position:absolute;left:320px;top:220px;width:760px;height:620px;border:0"></iframe>
<script>document.getElementById('jp').src = '/juspay_frame.html' + location.search;</script>"""

# Juspay's frame: tabs, the card form (cc-number / cc-exp / cc-csc), the static 'Secure your card ... RBI guidelines'
# checkbox line, 'Place Order & Pay', and the Mastercard modal that opens after Pay.
FRAME = """<meta charset=utf-8><body style="font-family:sans-serif;margin:0">
<div style="display:flex"><div style="width:220px">
<div class=tab id=t_cards style="height:40px">Credit / Debit Cards</div><div class=tab style="height:40px">EMI on Cards</div>
<div class=tab id=t_upi style="height:40px">UPI</div><div class=tab id=t_nb style="height:40px">Netbanking</div></div>
<div style="width:500px">
<div id=cards><h4>Enter Debit / Credit Card Details</h4>
<input name=cc-number autocomplete=cc-number type=tel placeholder='Enter card number here' style="width:300px;height:30px"><br>
<input name=cc-exp autocomplete=cc-exp type=tel placeholder='MM/YY' style="width:100px;height:30px">
<input name=cc-csc autocomplete=cc-csc type=password placeholder='CVV' style="width:100px;height:30px"><br>
<label><input type=checkbox> Secure your card with Mastercard as per <a href="#">RBI guidelines</a></label><br>
<button id=pay style="width:300px;height:40px">Place Order &amp; Pay</button><div id=msg></div></div>
<div id=upi style="display:none"><p>Pay by any UPI app</p><button id=qr style="width:200px;height:40px">Generate QR Code</button><div id=qrbox></div></div>
<div id=nb style="display:none"><p>Popular Banks</p><div id=hdfc style="width:80px;height:40px">HDFC</div><div style="width:80px;height:40px">SBI</div></div>
</div></div>
<div id=modal style="display:none;position:fixed;left:40px;top:40px;width:600px;height:420px;background:#fff;border:1px solid #999">
<h3>Secure your card with Mastercard</h3><p>As per RBI guidelines, an additional layer of security is required to save your card</p>
<button id=secure style="width:400px;height:40px">Secure &amp; Pay</button><br>
<button id=optout style="width:400px;height:40px">Opt out for now</button></div>
<script>
const mode = new URLSearchParams(location.search).get('mode') || 'optout_bank';
const bank = 'http://localhost:' + location.port + '/bank.html';
const show = id => { for (const s of ['cards', 'upi', 'nb']) document.getElementById(s).style.display = s === id ? 'block' : 'none'; };
document.getElementById('t_cards').onclick = () => show('cards');
document.getElementById('t_upi').onclick = () => show('upi');
document.getElementById('t_nb').onclick = () => show('nb');
let presses = 0;
document.getElementById('pay').onclick = () => {
  presses++; fetch('/press_' + presses);
  if (mode === 'nothing') return;
  if (mode === 'optout_stay' && presses > 1) { top.location = bank; return; }
  if (mode === 'popup') { window.open(bank, '_blank'); return; }
  document.getElementById('modal').style.display = 'block';
};
document.getElementById('secure').onclick = () => { top.location = '/secured.html'; };
document.getElementById('optout').onclick = () => {
  document.getElementById('modal').style.display = 'none';
  if (mode === 'optout_bank') top.location = bank;
  if (mode === 'reset' || mode === 'failed') setTimeout(() => {
    for (const i of document.querySelectorAll('#cards input[name]')) i.value = '';
    document.getElementById('pay').disabled = true;
    if (mode === 'failed') document.getElementById('msg').innerText = 'Payment failed. The transaction was declined by your bank.';
  }, 800);
};
document.getElementById('qr').onclick = () => {
  const b = document.getElementById('qrbox');
  if (mode === 'upi_fail') { b.innerText = 'Payment failed, please try again'; return; }
  b.innerHTML = '<p>Scan the QR using any UPI app</p><canvas id=c class=qr-code width=220 height=220 style="width:220px;height:220px"></canvas>';
  const x = document.getElementById('c').getContext('2d'); x.fillStyle = '#000'; x.fillRect(10, 10, 200, 200);
};
document.getElementById('hdfc').onclick = () => { top.location = 'http://localhost:' + location.port + '/bank_login.html'; };
</script>"""

BANK = """<meta charset=utf-8><body><h1>ID Check</h1><p>Enter OTP sent to your registered mobile number XXXXXX7010</p>
<input id=authValue type=password placeholder="Enter OTP" maxlength=6 style="width:200px;height:30px">
<button style="width:200px;height:40px">Confirm &amp; Pay</button>"""
BANK_LOGIN = """<meta charset=utf-8><body><h1>HDFC Bank Net Banking Login</h1><p>Customer ID / User ID</p>
<input name=userid style="width:200px;height:30px"><input type=password name=pwd style="width:200px;height:30px">"""
PRODUCT = """<meta charset=utf-8><body><h1>Croma Type A to Type C, Micro USB 3.9 Feet (1.2M) 2-in-1 Cable</h1>
<div class="pdp-delivery-card"><div class="pdp-delivery-card-title">Delivery options for <button class="pdp-delivery-card-pin">110001</button></div>
<div id="msg">MSG</div></div>
<button class="pdp-add-to-cart" style="width:200px;height:40px" onclick="location.href='/cart'">Add to Cart</button>"""


class _Quiet(http.server.SimpleHTTPRequestHandler):
    seen = []

    def log_message(self, *a):  # noqa: D401
        pass

    def do_GET(self):  # noqa: N802
        _Quiet.seen.append(self.path)
        if self.path.startswith("/press_"):
            self.send_response(204); self.end_headers(); return
        return super().do_GET()

    def end_headers(self):
        self.send_header("Cache-Control", "no-store")
        super().end_headers()


class Eng:
    brand = "Croma"
    final_approved = True
    show_browser = True

    def __init__(self):
        self.lock = threading.Lock(); self.state = {}; self.logs = []; self.run_context = {}
        self.finished = None; self.error = None; self.driver = None

    def log(self, m, level="INFO"): self.logs.append((level, m))
    def raise_if_cancelled(self): pass
    def finish_flow(self, **kw): self.finished = kw
    def handle_pipeline_error(self, e): self.error = e


@unittest.skipIf(os.environ.get("SKIP_BROWSER_TESTS"), "browser tests disabled")
class CromaCheckoutReplica(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        shutil.rmtree(REPLICA, ignore_errors=True); REPLICA.mkdir(parents=True)
        for name, html in {"payment.html": PAYMENT, "juspay_frame.html": FRAME, "bank.html": BANK,
                           "bank_login.html": BANK_LOGIN, "secured.html": "<p>secured</p>", "giftpay.html": "<p>gift</p>",
                           "cart": "<p>cart</p>"}.items():
            (REPLICA / name).write_text(html, encoding="utf-8")
        handler = functools.partial(_Quiet, directory=str(REPLICA))
        cls.srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
        cls.srv.handle_error = lambda *a: None  # Chrome drops connections on navigation: no BrokenPipe noise
        cls.port = cls.srv.server_address[1]
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()
        from selenium import webdriver
        o = webdriver.ChromeOptions(); o.add_argument("--headless=new"); o.add_argument("--window-size=1300,1000")
        cls.d = webdriver.Chrome(options=o)

    @classmethod
    def tearDownClass(cls):
        cls.d.quit(); cls.srv.shutdown(); shutil.rmtree(REPLICA, ignore_errors=True)

    def setUp(self):
        _Quiet.seen.clear()
        for h in self.d.window_handles[1:]:
            self.d.switch_to.window(h); self.d.close()
        self.d.switch_to.window(self.d.window_handles[0])

    def ps(self):
        from payment_systems.croma_payment import CromaPaymentSystem
        p = CromaPaymentSystem(); p.store_host = "127.0.0.1"
        return p

    def open_payment(self, mode):
        self.d.get(f"http://127.0.0.1:{self.port}/payment.html?mode={mode}")
        time.sleep(0.8)

    def pay(self, mode, method="cards", engine=None):
        e = engine or Eng()
        self.open_payment(mode)
        return e, self.ps().process_payment(self.d, e, "Croma Type C to Type C cable", payment_method=method,
                                            custom_card=dict(TEST_CARD))

    # ---- task 3: card path ------------------------------------------------------------------------------------
    def test_store_frame_is_never_the_bank(self):
        # the Juspay frame's own address may hold words like 'bank' / 'otp' / 'txns' in its query: it is skipped
        p = self.ps(); e = Eng()
        self.d.get(f"http://127.0.0.1:{self.port}/payment.html?mode=nothing&next=otp_txns_bank")
        time.sleep(0.8)
        where, _ = p._after_pay(self.d, e, list(self.d.window_handles), "", had_card=False, store_host="127.0.0.1", seconds=3)
        self.assertEqual(where, "stuck")

    def test_mastercard_prompt_is_opted_out_and_the_bank_page_is_awaited(self):
        e, ok = self.pay("optout_bank")
        self.assertTrue(ok)
        self.assertEqual(e.finished["status"], "awaiting_bank", e.logs)
        self.assertIn("localhost", self.d.current_url)
        self.assertNotIn("/secured.html", _Quiet.seen)  # 'Secure & Pay' never pressed
        self.assertNotIn("/giftpay.html", _Quiet.seen)  # Croma's own 'Pay Now' (gift card / NeuCoins) never pressed
        self.assertTrue(any("Opt out for now" in m for _, m in e.logs), e.logs)

    def test_pay_is_pressed_again_when_the_opt_out_leaves_the_form_filled(self):
        e, ok = self.pay("optout_stay")
        self.assertEqual(e.finished["status"], "awaiting_bank", e.logs)
        self.assertIn("/press_2", _Quiet.seen)
        self.assertNotIn("/press_3", _Quiet.seen)
        self.assertTrue(any("again after the card prompt" in m for _, m in e.logs), e.logs)

    def test_empty_card_form_after_pay_is_an_honest_bounce(self):
        e = Eng()
        self.open_payment("reset")
        with self.assertRaises(RuntimeError) as cm:
            self.ps().process_payment(self.d, e, "cable", payment_method="cards", custom_card=dict(TEST_CARD))
        self.assertIn("empty card form", str(cm.exception))
        self.assertIn("Nothing was paid", str(cm.exception))
        self.assertIsNone(e.finished)  # never 'awaiting bank'

    def test_failure_words_are_quoted(self):
        e = Eng()
        self.open_payment("failed")
        with self.assertRaises(RuntimeError) as cm:
            self.ps().process_payment(self.d, e, "cable", payment_method="cards", custom_card=dict(TEST_CARD))
        self.assertIn("declined by your bank", str(cm.exception))
        self.assertIsNone(e.finished)

    def test_new_window_bank_page_is_followed(self):
        e, ok = self.pay("popup")
        self.assertEqual(e.finished["status"], "awaiting_bank")
        self.assertIn("/bank.html", self.d.current_url)  # the watcher starts on the bank's window

    def test_nothing_happening_is_stuck_not_awaiting_bank(self):
        p = self.ps(); e = Eng()
        self.open_payment("nothing")
        handles = list(self.d.window_handles)
        self.d.switch_to.frame(p._juspay_frame(self.d))
        p._fill(self.d, "cc-number", TEST_CARD["number"])
        p._click(self.d, p._find_text(self.d, r"^place\s+order\s*(?:&|and)\s*pay$"))
        self.d.switch_to.default_content()
        where, _ = p._after_pay(self.d, e, handles, "", store_host="127.0.0.1", seconds=4)
        self.assertEqual(where, "stuck")

    def test_store_page_otp_wording_is_not_a_bank_page(self):
        # Croma's page says '(OTP) page' and has a short tel input; the Croma step must not call that the bank
        p = self.ps(); e = Eng()
        self.open_payment("nothing")
        where, _ = p._after_pay(self.d, e, list(self.d.window_handles), "", had_card=False, store_host="127.0.0.1", seconds=3)
        self.assertEqual(where, "stuck")

    # ---- task 4: UPI and net banking end states ------------------------------------------------------------------
    def test_upi_qr_ends_awaiting_upi_qr(self):
        e, ok = self.pay("upi_ok", method="upi")
        self.assertEqual(e.finished["status"], "awaiting_upi_qr")

    def test_upi_refusal_is_quoted(self):
        e = Eng()
        self.open_payment("upi_fail")
        with self.assertRaises(RuntimeError) as cm:
            self.ps().process_payment(self.d, e, "cable", payment_method="upi")
        self.assertIn("Payment failed", str(cm.exception))
        self.assertIsNone(e.finished)

    def test_netbanking_waits_for_the_bank_login(self):
        e = Eng(); e.run_context["bank_name"] = "HDFC"
        self.open_payment("nb")
        self.ps().process_payment(self.d, e, "cable", payment_method="netbanking")
        self.assertEqual(e.finished["status"], "awaiting_bank")
        self.assertIn("bank_login", self.d.current_url)
        # 24 Dec 2026: net banking is a log-in at the bank in the live view; the Bank OTP box is for cards only
        self.assertIn("log in at your bank in the live view", e.finished["reason"])
        self.assertIn("the app never types bank details", e.finished["reason"])
        self.assertNotIn("OTP", e.finished["reason"])

    # ---- task 1: generic matchers ----------------------------------------------------------------------------------
    def test_generic_wording_matchers(self):
        from payment_systems.croma_payment import CromaPaymentSystem as C, TAB_PATTERNS, PAY_PATTERN
        cases = [(TAB_PATTERNS["cards"], "Credit/Debit Card"), (TAB_PATTERNS["cards"], "Credit / Debit Cards"),
                 (TAB_PATTERNS["netbanking"], "Net Banking"), (TAB_PATTERNS["netbanking"], "Netbanking"),
                 (TAB_PATTERNS["emi"], "EMI on Cards"), (PAY_PATTERN, "Place Order and Pay"),
                 (PAY_PATTERN, "Place Order & Pay ₹218.00")]
        for pattern, label in cases:
            self.d.get("data:text/html;charset=utf-8,<body><div><span style='display:inline-block;width:200px'>"
                       + label.replace("&", "%26").replace("#", "%23") + "</span></div>")
            el = C._find_text(self.d, pattern)
            self.assertIsNotNone(el, label)
            self.assertEqual(el.tag_name, "span")
        self.d.get("data:text/html;charset=utf-8,<body><button style='width:200px'>Pay by UPI</button>")
        self.assertIsNone(C._find_text(self.d, PAY_PATTERN))

    def test_offers_popup_closes_without_the_hotfix_class(self):
        p = self.ps()
        self.d.get("data:text/html;charset=utf-8,<body><div role=dialog id=o style='width:400px;height:200px'><h3>Additional Offers</h3>"
                   "<button aria-label=Close style='width:30px;height:30px' onclick=\"document.getElementById('o').remove()\">x</button></div>")
        self.assertTrue(p._close_offers(self.d))
        self.assertEqual(self.d.execute_script("return document.querySelectorAll('[role=dialog]').length"), 0)

    def test_static_rbi_line_and_secure_and_pay_are_never_clicked(self):
        p = self.ps()
        self.d.get("data:text/html;charset=utf-8,<body><label><input type=checkbox> Secure your card with Mastercard as per RBI guidelines</label>"
                   "<button style='width:200px;height:40px' onclick='window.s=1'>Secure %26 Pay</button>")
        self.assertEqual(p._decline_save_prompt(self.d), "")
        self.assertIsNone(self.d.execute_script("return window.s || null"))

    # ---- task 2: stop at the product page ---------------------------------------------------------------------------
    def _product(self, msg):
        (REPLICA / "product.html").write_text(PRODUCT.replace("MSG", msg), encoding="utf-8")
        return f"http://127.0.0.1:{self.port}/product.html"

    def test_not_available_for_pincode_reads_the_card(self):
        import unified_automation as ua
        self.d.get(self._product("Not Available for your pincode"))
        self.assertEqual(ua._croma_delivery_refusal(self.d), {"pin": "110001", "said": "Not Available for your pincode"})
        self.d.get(self._product("Standard Delivery by 21 December 2026"))
        self.assertEqual(ua._croma_delivery_refusal(self.d), {})

    def test_pipeline_stops_at_the_product_page_without_touching_the_cart(self):
        import unified_automation as ua
        url = self._product("Not Available for your pincode")
        e = Eng()
        e.launch_browser = lambda account, initial_url=None: self.d
        with mock.patch.object(ua, "delivery_pin", return_value="110001"), mock.patch.object(ua, "_run_account", return_value=4):
            ua.run_croma_pipeline(e, 4, "Croma Type A to Type C cable", url)
        self.assertIsNotNone(e.error)
        self.assertIn("not available for delivery to PIN 110001", str(e.error))
        self.assertIn("'Not Available for your pincode'", str(e.error))
        self.assertFalse([p for p in _Quiet.seen if p.startswith("/cart")], _Quiet.seen)
        import bulk_runner
        self.assertFalse(bulk_runner.is_recoverable(str(e.error)))  # a store refusal is never retried


class CromaBankWatchSignal(unittest.TestCase):
    """The signal proposed for upi_watch: Croma's payment page back with its card form AFTER the bank step."""

    def test_card_form_back_is_a_refusal(self):
        from payment_systems.croma_payment import CromaPaymentSystem as C
        text = "Payment\nCredit / Debit Cards\nEMI on Cards\nUPI\nNetbanking\nEnter Debit / Credit Card Details\nPlace Order & Pay"
        self.assertIn("card form", C.bank_step_bounced("https://www.croma.com/payment", text))
        said = C.bank_step_bounced("https://www.croma.com/payment?status=failed", text + "\nTransaction declined by your bank")
        self.assertIn("'Transaction declined by your bank'", said)

    def test_other_pages_are_not(self):
        from payment_systems.croma_payment import CromaPaymentSystem as C
        text = "Enter Debit / Credit Card Details Place Order & Pay"
        self.assertEqual(C.bank_step_bounced("https://acs.indusind.com/otp", "Enter OTP " + text), "")
        self.assertEqual(C.bank_step_bounced("https://www.croma.com/order-confirmation/123", "Thank you"), "")
        self.assertEqual(C.bank_step_bounced("https://www.croma.com/payment", "Processing your payment..."), "")

    def test_registry_exposes_the_hook(self):
        from payment_systems import get_payment_system
        self.assertTrue(callable(getattr(get_payment_system("Croma"), "bank_step_bounced", None)))


# Proposed shared fixes, checked against the module code patched in memory only (files untouched). When the diff is
# applied the 'already applied' branch tests the real module.
OTP_OLD = ("const ins = [...document.querySelectorAll('input')].filter(i => vis(i) && "
           "!/hidden|checkbox|radio|submit|button|image|file|email|search|url/.test(i.type));")
OTP_NEW = ("const notOtp = /cc-(?:number|exp|csc)|card.?number|cvv|cvc|expir|mm.?\\/.?yy|pin.?code|pincode|postal|zip|coupon|voucher|gift/i;\n"
           "const ins = [...document.querySelectorAll('input')].filter(i => vis(i) && "
           "!/hidden|checkbox|radio|submit|button|image|file|email|search|url/.test(i.type)\n"
           "  && !notOtp.test([i.name, i.id, i.placeholder, i.getAttribute('aria-label'), i.autocomplete].join(' ')));")
TEXT_OLD = "const text = (document.body && document.body.innerText || '');"
TEXT_NEW = ("// a sentence about a LATER 'OTP page' (Croma: '... applied on the bank verification (OTP) page') is not an ask\n"
            "const text = (document.body && document.body.innerText || '').replace(/[^\\n.]*\\botp\\)?\\s+page\\b[^\\n.]*/gi, '');")


@unittest.skipIf(os.environ.get("SKIP_BROWSER_TESTS"), "browser tests disabled")
class ProposedSharedFixes(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from selenium import webdriver
        o = webdriver.ChromeOptions(); o.add_argument("--headless=new"); cls.d = webdriver.Chrome(options=o)

    @classmethod
    def tearDownClass(cls):
        cls.d.quit()

    def page(self, html):
        self.d.get("data:text/html;charset=utf-8," + html.replace("#", "%23").replace("&", "%26"))

    def patched_otp_js(self):
        import upi_watch
        js = upi_watch._FIND_OTP_JS
        if "notOtp" in js:
            return js
        if OTP_OLD not in js or TEXT_OLD not in js:
            self.skipTest("upi_watch._FIND_OTP_JS changed shape; proposal needs a re-check")
        return js.replace(OTP_OLD, OTP_NEW).replace(TEXT_OLD, TEXT_NEW)

    def test_otp_finder_skips_croma_store_inputs_but_keeps_bank_boxes(self):
        import upi_watch
        js = self.patched_otp_js()
        store = ("<p>Instant discount on select brands will be applied on the bank verification (OTP) page.</p>"
                 "<input type=tel maxlength=6 placeholder='Enter Pincode' style='width:140px;height:30px'>"
                 "<input type=tel name=cc-csc autocomplete=cc-csc placeholder=CVV maxlength=4 style='width:80px;height:30px'>")
        with mock.patch.object(upi_watch, "_FIND_OTP_JS", js):
            self.page(store)
            self.assertIsNone(upi_watch.find_otp_box(self.d))
            self.page(BANK)
            self.assertIsNotNone(upi_watch.find_otp_box(self.d))
            self.page("<p>Enter the One Time Password sent to your mobile</p><input type=text style='width:200px;height:30px'>")
            self.assertIsNotNone(upi_watch.find_otp_box(self.d))

    def test_shared_decline_list_with_opt_out(self):
        import re
        from payment_systems import base_payment
        pattern = base_payment.SAVE_CARD_DECLINE_RE.pattern
        if "opt" not in pattern:
            pattern += r"|opt[\s-]*out(?:\s+for\s+now)?"
        self.page("<div><h3>Secure your card with Mastercard</h3><p>As per RBI guidelines, an additional layer of security"
                  "</p><button style='width:300px;height:40px' onclick='window.s=1'>Secure & Pay</button>"
                  "<button style='width:300px;height:40px' onclick='window.o=1'>Opt out for now</button></div>")
        with mock.patch.object(base_payment, "SAVE_CARD_DECLINE_RE", re.compile(pattern, re.I)):
            self.assertTrue(base_payment.decline_save_card_prompt(self.d))
        self.assertEqual(self.d.execute_script("return [window.s || 0, window.o || 0]"), [0, 1])


if __name__ == "__main__":
    unittest.main()
