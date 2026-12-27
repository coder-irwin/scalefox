"""16 Dec 2026 (owner): card flow end to end on LOCAL copies (no store, no bank is contacted):
saved card typed -> 'Add Address & Pay' -> billing form filled from the delivery address -> Pay -> bank OTP page (in an
iframe) -> OTP typed in OUR dashboard (/bank-otp) -> the bot enters it + Submit -> order-success page -> run 'paid'."""
import os, sys, threading, time, unittest
import tempfile
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import mock
sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent / "automation"))
import tests_support  # noqa: F401,E402

# screenshots go to TMPDIR (outside the repo) unless SALEFOX_E2E_SHOTS points elsewhere
SHOTS = Path(os.environ.get("SALEFOX_E2E_SHOTS") or Path(tempfile.gettempdir()) / "salefox_test_shots") / "card_fill_2026-12-16"
PAY = """<html><body style='font-family:sans-serif'><h3>Complete Payment</h3><div>Credit / Debit / ATM Card</div>
<label for=cc-input>Card Number</label><input id=cc-input autocomplete=cc-number maxlength=19 placeholder='XXXX XXXX XXXX XXXX'><br>
<label>Valid Thru</label><input autocomplete=cc-exp maxlength=7 placeholder='MM / YY'><br>
<label for=cvv-input>CVV</label><input id=cvv-input type=password maxlength=3 placeholder=CVV><br>
<button id=aap onclick="document.getElementById('bill').style.display='block'">Add Address &amp; Pay</button>
<div id=bill style='display:none;border:1px solid #999;padding:8px;margin-top:8px'><h4>Add Address</h4>
 <p>Looks like you have entered international card details, please fill the address details to proceed.</p>
 <div><div>Country</div><div id=cbox style='border:1px solid #999;width:200px;padding:4px' onclick="document.getElementById('clist').style.display='block'"><span id=cval>Select</span></div>
   <ul id=clist style='display:none'><li onclick="cval.innerText='Afghanistan';clist.style.display='none'">Afghanistan</li>
   <li onclick="cval.innerText='India';clist.style.display='none'">India</li><li onclick="cval.innerText='Indonesia';clist.style.display='none'">Indonesia</li></ul>
   <div id=cerr style='color:red'></div></div>
 <div><label for=bp>Zipcode</label> <input id=bp placeholder='Enter Zipcode'></div>
 <div><label for=bs>State</label> <input id=bs placeholder='Enter State'></div>
 <div><label for=bc>City</label> <input id=bc placeholder='Enter City'></div>
 <div><label for=ba>Billing address</label> <textarea id=ba placeholder='Enter Addresss'></textarea></div>
 <button onclick="if(cval.innerText!=='India'){cerr.innerText='This field is required';return;} if(ba.value&&bp.value&&bs.value&&bc.value){location.href='/bank.html'}">Pay ₹19,128</button></div>
</body></html>"""
BANK = """<html><body style='font-family:sans-serif'><h3>Secure payment</h3><iframe src='/acs.html' style='width:500px;height:220px'></iframe></body></html>"""
ACS = """<html><body style='font-family:sans-serif'><h4>Visa Secure</h4><p>Enter the One Time Password (OTP) sent to your mobile.</p>
<input id=otp name=otpValue maxlength=6> <button onclick="if(otp.value==='482913'){top.location.href='/orderresponse.html'}else{document.body.insertAdjacentHTML('beforeend','<p>Invalid OTP</p>')}">Submit</button></body></html>"""
DONE = """<html><body><h2>Your order has been placed.</h2><p>Order ID OD439999999999999100</p></body></html>"""


class Quiet(SimpleHTTPRequestHandler):
    def log_message(self, *a):
        pass


@unittest.skipIf(os.environ.get("SKIP_BROWSER_TESTS"), "browser tests disabled")
class CardOtpFlowTests(unittest.TestCase):
    def test_card_billing_otp_paid(self):
        from selenium import webdriver
        import upi_watch
        from payment_systems.flipkart_payment import FlipkartPaymentSystem
        with TemporaryDirectory() as root:
            for n, html in (("pay.html", PAY), ("bank.html", BANK), ("acs.html", ACS), ("orderresponse.html", DONE)):
                Path(root, n).write_text(html, encoding="utf-8")
            srv = ThreadingHTTPServer(("127.0.0.1", 0), partial(Quiet, directory=root))
            threading.Thread(target=srv.serve_forever, daemon=True).start()
            base = f"http://127.0.0.1:{srv.server_address[1]}"
            o = webdriver.ChromeOptions(); o.add_argument("--headless=new"); o.add_argument("--window-size=1200,900")
            d = webdriver.Chrome(options=o)
            try:
                d.get(base + "/pay.html")
                p = FlipkartPaymentSystem()
                engine = mock.MagicMock()
                engine.run_context = {"card_cvv": "123", "delivery_address": {"name": "Testraj Singh", "house": "Second Floor, AB-12C",
                                      "area": "Samplepur Road", "city": "New Delhi", "state": "Delhi", "pincode": "110001", "mobile": "9000000001"}}
                SHOTS.mkdir(parents=True, exist_ok=True)
                # 1) saved card typed (number, expiry, CVV for this buy)
                self.assertTrue(p._fill_new_card(d, "4111111111111111", "TEST USER", "12/30", "123", "1111"))
                # 2) no 'Pay ₹' button -> 'Add Address & Pay' -> billing form filled -> Pay
                self.assertFalse(p._click_pay(d))
                d.execute_script("document.getElementById('aap').click()"); time.sleep(0.3)
                d.execute_script("document.getElementById('bill').style.display='none'")
                self.assertTrue(p._click_add_address_and_pay(d, engine))
                time.sleep(1.5)
                self.assertIn("/bank.html", d.current_url)
                d.save_screenshot(str(SHOTS / "flow_2_bank_otp_page.png"))
                # 3) watcher on the bank page; OTP typed in the dashboard -> entered on the bank page -> paid
                eng = mock.MagicMock()
                eng.driver, eng.lock, eng.brand, eng.state = d, threading.Lock(), "Flipkart", {}
                eng.cancel_event = threading.Event(); eng.run_context = {}; eng.pending_bank_otp = ""
                with mock.patch.object(upi_watch, "POLL_SECONDS", 0.5):
                    t = upi_watch.start_watch(eng, kind="bank", seconds=60)
                    for _ in range(40):
                        if eng.state["upi"].get("otp_needed"):
                            break
                        time.sleep(0.25)
                    self.assertTrue(eng.state["upi"].get("otp_needed"), eng.state["upi"])  # dashboard shows the OTP box
                    self.assertEqual(upi_watch.submit_bank_otp(eng, "48 29 13"), "")
                    t.join(timeout=20)
                self.assertEqual(eng.state["upi"]["state"], "paid", eng.state["upi"])
                self.assertEqual(eng.state["upi"]["order_id"], "OD439999999999999100")
                d.save_screenshot(str(SHOTS / "flow_3_order_placed.png"))
                self.assertEqual(eng.pending_bank_otp, "")  # the OTP is not kept
            finally:
                d.quit(); srv.shutdown()

    def test_otp_refused_when_nothing_waits(self):
        import upi_watch
        eng = mock.MagicMock(); eng.state = {}; eng.lock = threading.Lock()
        self.assertIn("No bank payment", upi_watch.submit_bank_otp(eng, "123456"))
        eng.state = {"upi": {"kind": "bank", "state": "waiting"}}
        self.assertIn("4 to 8", upi_watch.submit_bank_otp(eng, "12"))


if __name__ == "__main__":
    unittest.main()
