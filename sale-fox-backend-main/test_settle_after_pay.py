"""17 Dec 2026 12:26 / 11:47 (live client orders): after Pay, Flipkart's 'Secure your card as per RBI guidelines' prompt
and PayU's own 'Pay $1.74' page sat unpressed while the dashboard said 'awaiting bank'. Headless replicas only."""
import os, sys, tempfile, unittest
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent)); sys.path.insert(0, str(Path(__file__).resolve().parent / "automation"))
import tests_support  # noqa: F401,E402

FLIPKART_PROMPT = """<meta charset=utf-8><title>Flipkart Payments Page</title><body>
<div>Credit / Debit / ATM Card</div><div>UPI</div><div>Cash on Delivery</div><div>Net Banking</div>
<iframe src="about:blank#secure-card-vault" style="width:300px;height:40px"></iframe>
<button id=pay style="width:200px;height:40px" onclick="document.getElementById('dlg').style.display='block'">Pay ₹149</button>
<div id=dlg style="display:block"><h3>Secure your card as per RBI guidelines</h3><p>Transact faster without entering card details every time</p>
<button id=later style="width:150px;height:40px" onclick="this.parentElement.style.display='none'; window.later=(window.later||0)+1">Maybe later</button>
<button id=yes style="width:150px;height:40px" onclick="window.secured=1">Yes, secure my card</button></div>
<script>document.getElementById('pay').onclick=function(){ if(window.later){ location.hash='bank'; document.body.innerHTML='<h1>ID Check</h1><p>Enter OTP sent to your registered mobile number</p><input id=authValue type=password placeholder=\"Enter OTP\" maxlength=6 style=\"width:200px;height:30px\"><button style=\"width:200px;height:40px\">Confirm & Pay</button>'; } else { document.getElementById('dlg').style.display='block'; } };</script>"""

PAYU = """<meta charset=utf-8><body><p>Paying to Flipkart</p><p>Paying via card ****1111</p><p>Choose currency</p>
<label style="display:block;width:300px;height:40px"><input type=radio name=c checked> USD $1.74</label>
<label id=inr style="display:block;width:300px;height:40px" onclick="window.inr=1"><input type=radio name=c> INR ₹149</label>
<button id=pay style="width:300px;height:40px" onclick="window.paid=1; document.body.innerHTML='<p>Enter OTP</p><input placeholder=\\'Enter OTP\\' maxlength=6 style=\\'width:200px;height:30px\\'>'">Pay $1.74</button>"""


class Eng:
    final_approved = True
    def __init__(self): self.logs = []
    def log(self, m, level="INFO"): self.logs.append((level, m))
    def raise_if_cancelled(self): pass


@unittest.skipIf(os.environ.get("SKIP_BROWSER_TESTS"), "browser tests disabled")
class SettleAfterPay(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from selenium import webdriver
        o = webdriver.ChromeOptions(); o.add_argument("--headless=new"); cls.d = webdriver.Chrome(options=o)

    @classmethod
    def tearDownClass(cls):
        cls.d.quit()

    def _open(self, html, name="p.html"):
        f = Path(tempfile.mkdtemp()) / name; f.write_text(html, encoding="utf-8"); self.d.get(f.as_uri())

    def test_secure_card_prompt_is_declined_and_pay_pressed_again(self):
        from payment_systems.base_payment import settle_after_pay
        self._open(FLIPKART_PROMPT)
        e = Eng()
        # file:// has no host, so treat '' as the store; the prompt path does not depend on the host
        where = settle_after_pay(self.d, e, "", seconds=8)
        self.assertEqual(where, "bank")
        self.assertIsNone(self.d.execute_script("return window.secured || null"))
        self.assertTrue(any("Declined" in m for _, m in e.logs))

    def test_store_iframe_named_secure_is_not_the_bank(self):
        from payment_systems.flipkart_payment import FlipkartPaymentSystem
        self._open(FLIPKART_PROMPT.replace("display:block\"><h3>", "display:none\"><h3>"))
        self.assertNotEqual(FlipkartPaymentSystem()._bank_or_bounce(self.d, seconds=1), "bank")

    def test_payment_gateway_pay_button_is_pressed_rupees_first(self):
        from payment_systems.base_payment import settle_after_pay
        self._open(PAYU)
        e = Eng()
        where = settle_after_pay(self.d, e, "flipkart", seconds=8)
        self.assertEqual(where, "bank")
        self.assertTrue(any("Pressed the payment page" in m for _, m in e.logs), e.logs)

    def test_nudge_does_nothing_on_an_otp_page(self):
        from payment_systems.base_payment import nudge_bank_wait
        self._open("<meta charset=utf-8><body><p>Enter OTP</p><input placeholder='Enter OTP' maxlength=6 style='width:200px;height:30px'><button style='width:200px;height:40px' onclick='window.x=1'>Confirm & Pay</button>")
        self.assertEqual(nudge_bank_wait(self.d, Eng(), "flipkart"), "")
        self.assertIsNone(self.d.execute_script("return window.x || null"))

    def test_nudge_presses_gateway_pay(self):
        from payment_systems.base_payment import nudge_bank_wait
        self._open(PAYU)
        self.assertIn("pressed the payment page", nudge_bank_wait(self.d, Eng(), "flipkart"))
        self.assertTrue(self.d.execute_script("return window.paid === 1"))


if __name__ == "__main__":
    unittest.main()
