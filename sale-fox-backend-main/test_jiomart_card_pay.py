"""17 Dec 2026: JioMart's card path (JioOnePay, payments.jio.com; Reliance Digital's card path uses the same code) follows
the Flipkart / Amazon pattern: decline a save-card prompt, press the card's own Pay, settle_after_pay(..., 'jio'), an
honest error on a bounce, and finish_flow(success=True, status='awaiting_bank') so the bank watcher starts.
Replicas on a local server reached as payments.jio.localhost (headless Chrome; dummy test card, no store)."""
import os, sys, threading, unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse
sys.path.insert(0, str(Path(__file__).resolve().parent)); sys.path.insert(0, str(Path(__file__).resolve().parent / "automation"))
import tests_support  # noqa: F401,E402

BTN = "style='display:block;width:220px;height:40px'"
CARD = {"number": "4111 1111 1111 1111", "expiry": "12/30", "cvv": "123", "name": "Test Card", "label": "test"}
NETBANKING = (f"<h3>Net Banking</h3><div><span>HDFC Bank</span><button {BTN} onclick=\"window.paid='bank-row'\">Pay ₹149</button></div>"
              f"<div><span>ICICI Bank</span><button {BTN} onclick=\"window.paid='bank-row'\">Pay ₹149</button></div>")
BANK_OTP = ("<h1>Mastercard ID Check</h1><p>Enter the OTP sent to your mobile</p>"
            "<input id=otp placeholder='Enter OTP' maxlength=6 style='width:200px;height:30px'>"
            f"<button {BTN} onclick='window.submitted=1'>Submit</button>")


def new_card_page(after: str) -> str:
    return f"""<h2>JioOnePay</h2><p>Amount payable ₹149</p><h3>Credit/Debit/ATM Card</h3>
<button {BTN} onclick="document.getElementById('proc').style.display='block'">Add new card</button>
<button id=proc style='display:none;width:220px;height:40px' onclick="document.getElementById('form').style.display='block'">Proceed</button>
<div id=form style='display:none'>
 <input name=cardNumber autocomplete=cc-number placeholder='Card Number' style='width:200px;height:30px'>
 <input name=expiry autocomplete=cc-exp placeholder='MM/YY' style='width:80px;height:30px'>
 <input name=cvv autocomplete=cc-csc placeholder='CVV' style='width:60px;height:30px'>
 <input name=cardName autocomplete=cc-name placeholder='Name on card' style='width:200px;height:30px'>
 <button id=cardpay {BTN} onclick="payCard()">Pay ₹149</button>
</div>
{NETBANKING}
<div id=dlg style='display:none'><h3>Save card as per RBI guidelines</h3><p>Pay faster next time</p>
 <button {BTN} onclick="window.declined=1; document.getElementById('dlg').style.display='none'">Skip</button>
 <button {BTN} onclick="window.saved=1">Save card</button></div>
<script>
window.payClicks = 0;
function toBank() {{ location.href = '{{BANK}}'; }}
function payCard() {{
  window.payClicks++; window.paid = 'card'; navigator.sendBeacon('/clicked', 'x');
  const after = '{after}';
  if (after === 'bank') return toBank();
  if (after === 'prompt') {{ if (!window.declined) {{ document.getElementById('dlg').style.display = 'block'; return; }} return toBank(); }}
  if (after === 'slow') {{ setTimeout(toBank, 3000); return; }}
  if (after === 'bounce') {{ document.body.innerHTML = '<h2>JioOnePay</h2><p>Payment failed. Please try another payment method.</p>'
      + '<div>UPI</div><div>Net Banking</div><button style="width:220px;height:40px">Pay ₹149</button>'; }}
}}
</script>"""


def saved_card_page(with_cvv: bool) -> str:
    cvv = "<input name=cvv placeholder='CVV' maxlength=3 style='width:60px;height:30px'>" if with_cvv else ""
    return (f"<h2>JioOnePay</h2><h3>Saved cards</h3><div class=saved><span>Mastercard</span><span>XXXX XXXX XXXX 1111</span>{cvv}"
            f"<button {BTN} onclick=\"window.paid='saved'\">Pay ₹149</button></div>"
            f"<div class=saved><span>Visa</span><span>XXXX XXXX XXXX 9999</span></div>{NETBANKING}")


class Handler(BaseHTTPRequestHandler):
    bank_url = ""
    clicks = 0

    def log_message(self, *a):
        pass

    def do_POST(self):  # noqa: N802
        if self.path == "/clicked":
            Handler.clicks += 1
        self.send_response(204); self.end_headers()

    def do_GET(self):  # noqa: N802
        u = urlparse(self.path)
        q = parse_qs(u.query)
        if u.path == "/pay":
            html = new_card_page(q.get("after", ["bank"])[0]).replace("{BANK}", self.bank_url)
        elif u.path == "/saved":
            html = saved_card_page(q.get("cvv", ["1"])[0] == "1")
        elif u.path == "/only-banks":
            html = "<h2>JioOnePay</h2>" + NETBANKING
        elif u.path == "/bank":
            html = BANK_OTP
        else:
            self.send_response(404); self.end_headers(); return
        data = ("<meta charset=utf-8><body>" + html).encode("utf-8")
        self.send_response(200); self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(data))); self.end_headers(); self.wfile.write(data)


class Eng:
    brand = "JioMart"
    final_approved = True

    def __init__(self, **ctx):
        self.logs = []
        self.finished = []
        self.run_context = {"account": 1, **ctx}
        self.state = {}
        self.lock = threading.Lock()

    def log(self, m, level="INFO"):
        self.logs.append((level, m))

    def raise_if_cancelled(self):
        pass

    def finish_flow(self, **kw):
        self.finished.append(kw)


@unittest.skipIf(os.environ.get("SKIP_BROWSER_TESTS"), "browser tests disabled")
class JioMartCardPay(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from selenium import webdriver
        cls.srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()
        port = cls.srv.server_address[1]
        cls.jio = f"http://payments.jio.localhost:{port}"  # the gateway host contains 'jio' like payments.jio.com
        Handler.bank_url = f"http://127.0.0.1:{port}/bank"  # the bank's own host
        o = webdriver.ChromeOptions(); o.add_argument("--headless=new"); o.add_argument("--window-size=1300,1000")
        cls.d = webdriver.Chrome(options=o)

    @classmethod
    def tearDownClass(cls):
        cls.d.quit(); cls.srv.shutdown()

    def pay(self, after: str, store: str = "JioMart"):
        from payment_systems.jiomart_payment import JioMartPaymentSystem
        self.d.get(f"{self.jio}/pay?after={after}")
        e = Eng()
        JioMartPaymentSystem()._pay_card(self.d, e, "NOYMI cable", 0, dict(CARD), store=store)
        return e

    def test_replica_host_is_the_jio_gateway(self):
        self.d.get(f"{self.jio}/pay")
        self.assertIn("jio", self.d.execute_script("return location.hostname"))

    def test_card_pay_reaches_the_bank_and_ends_awaiting_bank(self):
        e = self.pay("bank")
        self.assertEqual(self.d.execute_script("return location.pathname"), "/bank")
        self.assertEqual(len(e.finished), 1)
        f = e.finished[0]
        self.assertTrue(f["success"])
        self.assertEqual(f["status"], "awaiting_bank")  # upi_watch starts the bank watcher on this status
        self.assertEqual(f["card_last4"], "1111")
        self.assertIsNone(self.d.execute_script("return window.submitted || null"), "the OTP page is left to the person")

    def test_save_card_prompt_is_declined_and_pay_pressed_again(self):
        e = self.pay("prompt")
        self.assertEqual(self.d.execute_script("return location.pathname"), "/bank")
        self.assertEqual(e.finished[0]["status"], "awaiting_bank")
        self.assertTrue(any("Declined" in m for _, m in e.logs), e.logs)
        self.assertTrue(any("Pressed Pay again" in m for _, m in e.logs), e.logs)

    def test_slow_bank_redirect_does_not_press_jioonepay_pay_twice(self):
        # JioOnePay is the store's own payment page (host 'jio'): its Pay is never pressed again as a 'gateway' Pay
        self.d.get(f"{self.jio}/pay?after=slow")
        from payment_systems.jiomart_payment import JioMartPaymentSystem
        e = Eng()
        Handler.clicks = 0
        JioMartPaymentSystem()._pay_card(self.d, e, "NOYMI cable", 0, dict(CARD))
        self.assertEqual(self.d.execute_script("return location.pathname"), "/bank")
        self.assertEqual(e.finished[0]["status"], "awaiting_bank")
        self.assertEqual(Handler.clicks, 1, "JioOnePay's Pay was pressed once")
        self.assertFalse(any("Pressed the payment page" in m for _, m in e.logs), e.logs)

    def test_bounce_raises_an_honest_error_and_does_not_finish(self):
        from payment_systems.jiomart_payment import JioMartPaymentSystem
        self.d.get(f"{self.jio}/pay?after=bounce")
        e = Eng()
        with self.assertRaises(RuntimeError) as ctx:
            JioMartPaymentSystem()._pay_card(self.d, e, "NOYMI cable", 0, dict(CARD))
        msg = str(ctx.exception)
        self.assertIn("Payment failed", msg)
        self.assertIn("no OTP step was reached", msg)
        self.assertEqual(e.finished, [])

    def test_bank_row_pay_is_never_pressed_for_a_card(self):
        e = self.pay("bank")
        self.assertNotEqual(self.d.execute_script("return window.paid || null"), "bank-row")
        del e

    def test_saved_card_pay_follows_the_card(self):
        from payment_systems.jiomart_payment import JioMartPaymentSystem
        for cvv in ("1", "0"):
            self.d.get(f"{self.jio}/saved?cvv={cvv}")
            self.assertTrue(JioMartPaymentSystem()._press_card_pay(self.d, "1111"), cvv)
            self.assertEqual(self.d.execute_script("return window.paid || null"), "saved", cvv)

    def test_several_pay_buttons_and_no_card_means_no_guess(self):
        from payment_systems.jiomart_payment import JioMartPaymentSystem
        self.d.get(f"{self.jio}/only-banks")
        self.assertFalse(JioMartPaymentSystem()._press_card_pay(self.d, "1111"))
        self.assertIsNone(self.d.execute_script("return window.paid || null"))

    def test_disabled_pay_copies_after_the_card_are_skipped(self):
        """17 Dec 2026 15:53 live: six disabled 'Pay ₹149' copies (hidden panes) came before the live one."""
        import tempfile
        from pathlib import Path as P
        from payment_systems.jiomart_payment import JioMartPaymentSystem
        html = ("<meta charset=utf-8><input name='cardNumber' value='5256 0000 0005 1111'>"
                + "".join("<button type=submit disabled onclick=\"window.paid='dis'\">Pay ₹149</button>" for _ in range(6))
                + "<button type=submit onclick=\"window.paid='live'\">Pay ₹149</button>")
        f = P(tempfile.mkdtemp()) / "jop.html"; f.write_text(html, encoding="utf-8")
        self.d.get(f.as_uri())
        anchor = self.d.find_element("name", "cardNumber")
        self.assertTrue(JioMartPaymentSystem()._click_pay_after(self.d, anchor))
        self.assertEqual(self.d.execute_script("return window.paid || null"), "live")

    def test_reliance_card_path_ends_the_same_way(self):
        e = self.pay("bank", store="Reliance Digital")
        self.assertEqual(e.finished[0]["status"], "awaiting_bank")
        self.assertTrue(e.finished[0]["success"])


class JioMartNetBankingWording(unittest.TestCase):
    """24 Dec 2026: net banking ends at the bank's LOGIN page in the live view; the dashboard's Bank OTP box is for cards
    only, so the net-banking reason must not send the person to an OTP box. No browser: the page calls are faked."""
    def test_netbanking_reason_says_log_in_at_the_bank_not_otp(self):
        from unittest import mock
        from payment_systems.jiomart_payment import JioMartPaymentSystem
        row = object()
        driver = mock.MagicMock()
        driver.execute_script.side_effect = lambda script, *a: "Pay ₹149" if script.startswith("const b") else row
        for store in ("JioMart", "Reliance Digital"):
            e = Eng(bank_name="HDFC Bank")
            gateway = JioMartPaymentSystem()
            with mock.patch.object(gateway, "_click_pay_after", return_value=True), \
                    mock.patch.object(gateway, "_left_gateway", return_value=True), \
                    mock.patch("payment_systems.jiomart_payment.time.sleep"):
                self.assertTrue(gateway.pay_netbanking(driver, e, "NOYMI cable", store=store))
            done = e.finished[-1]
            self.assertEqual((done["status"], done["card_last4"]), ("awaiting_bank", "NETBANKING"))
            self.assertIn("log in at your bank in the live view", done["reason"])
            self.assertIn("the app never types bank details", done["reason"])
            self.assertNotIn("OTP", done["reason"])
            self.assertTrue(done["reason"].startswith(f"{store}: Net Banking with HDFC Bank approved"))


if __name__ == "__main__":
    unittest.main()
