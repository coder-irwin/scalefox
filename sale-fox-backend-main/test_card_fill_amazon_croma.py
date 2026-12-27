"""16 Dec 2026: saved card filled into copies of Amazon's 'Add a new credit or debit card' popup (seen live today:
Card number, Nickname, Expiry date month/year dropdowns, Enter CVV) and Croma's Juspay card form (cc-number
'Enter card number here', cc-exp 'MM/YY', cc-csc 'CVV'). Synthetic test card; nothing is contacted."""
import os, sys, unittest
import tempfile
from pathlib import Path
from unittest import mock
sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent / "automation"))
import tests_support  # noqa: F401,E402

# screenshots go to TMPDIR (outside the repo) unless SALEFOX_E2E_SHOTS points elsewhere
SHOTS = Path(os.environ.get("SALEFOX_E2E_SHOTS") or Path(tempfile.gettempdir()) / "salefox_test_shots") / "card_fill_2026-12-16"
AMAZON = """<html><body style='font-family:sans-serif'><div id=pop style='border:1px solid #999;padding:12px;width:600px'>
<h4>Add a new credit or debit card</h4>
<table><tr><td><label>Card number</label></td><td><input name=addCreditCardNumber style='width:200px'></td></tr>
<tr><td><label>Nickname</label></td><td><input name=ppw-accountHolderName value='Testraj Samplewal'></td></tr>
<tr><td><label>Expiry date</label></td><td><select name=ppw-expirationDate_month style='width:60px;height:24px'>""" + "".join(
    f"<option>{m:02d}</option>" for m in range(1, 13)) + """</select> <select name=ppw-expirationDate_year style='width:80px;height:24px'>""" + "".join(
    f"<option>{y}</option>" for y in range(2026, 2046)) + """</select></td></tr>
<tr><td><label>Enter CVV</label></td><td><input name=addCreditCardVerificationNumber style='width:60px'></td></tr></table>
<button>Continue</button></div></body></html>"""
CROMA = """<html><body style='font-family:sans-serif'><h4>Enter Debit / Credit Card Details</h4>
<input name=cc-number autocomplete=cc-number type=tel placeholder='Enter card number here'><br>
<input name=cc-exp autocomplete=cc-exp type=tel placeholder='MM/YY'> <input name=cc-csc type=tel placeholder='CVV'><br>
<button>Place Order &amp; Pay</button></body></html>"""


@unittest.skipIf(os.environ.get("SKIP_BROWSER_TESTS"), "browser tests disabled")
class AmazonCromaCardFillTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from selenium import webdriver
        o = webdriver.ChromeOptions(); o.add_argument("--headless=new"); o.add_argument("--window-size=900,600")
        cls.d = webdriver.Chrome(options=o)
        SHOTS.mkdir(parents=True, exist_ok=True)

    @classmethod
    def tearDownClass(cls):
        cls.d.quit()

    def test_amazon_popup(self):
        from payment_systems.amazon_payment import AmazonPaymentSystem
        self.d.get("data:text/html;charset=utf-8," + AMAZON.replace("#", "%23"))
        engine = mock.MagicMock()
        with mock.patch("time.sleep"):
            AmazonPaymentSystem()._fill_add_card_popup(self.d, engine, "4111111111111111", "TEST USER", "12/30", "1111", "123")
        self.d.save_screenshot(str(SHOTS / "amazon_filled.png"))
        v = self.d.execute_script("return [...document.querySelectorAll('input,select')].map(i => i.value)")
        self.assertEqual(v[0].replace(" ", ""), "4111111111111111")
        self.assertEqual((v[2], v[3]), ("12", "2030"))
        self.assertEqual(v[4], "123")  # 'Enter CVV' (missed before 16 Dec)
        self.assertEqual(v[1], "Testraj Samplewal")  # Amazon's own nickname kept

    def test_croma_juspay_form(self):
        from payment_systems.croma_payment import CromaPaymentSystem
        self.d.get("data:text/html;charset=utf-8," + CROMA.replace("#", "%23"))
        p = CromaPaymentSystem()
        self.assertTrue(p._fill(self.d, r"card number", "4111111111111111"))
        self.assertTrue(p._fill(self.d, r"MM\s*/\s*YY", "12/30"))
        self.assertTrue(p._fill(self.d, r"CVV", "123"))
        self.d.save_screenshot(str(SHOTS / "croma_filled.png"))
        v = self.d.execute_script("return [...document.querySelectorAll('input')].map(i => i.value)")
        self.assertEqual(v, ["4111111111111111", "12/30", "123"])


if __name__ == "__main__":
    unittest.main()
