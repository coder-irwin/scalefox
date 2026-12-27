"""16 Dec 2026 (owner): a card saved in the app is filled into the store's own card form. Local copies of the real
forms (field attributes read on 16 Dec from Flipkart's and JioMart's live card forms, nothing typed there); a synthetic
test card (4111 1111 1111 1111). Nothing is contacted; screenshots in analysis/card_fill_2026-12-16/."""
import os, sys, unittest
import tempfile
from pathlib import Path
from unittest import mock
sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent / "automation"))
import tests_support  # noqa: F401,E402

# screenshots go to TMPDIR (outside the repo) unless SALEFOX_E2E_SHOTS points elsewhere
SHOTS = Path(os.environ.get("SALEFOX_E2E_SHOTS") or Path(tempfile.gettempdir()) / "salefox_test_shots") / "card_fill_2026-12-16"
FLIPKART = """<html><body style='font-family:sans-serif'><h3>Credit / Debit / ATM Card</h3>
<label for=cc-input>Card Number</label><br><input id=cc-input autocomplete=cc-number maxlength=19 placeholder='XXXX XXXX XXXX XXXX'
 oninput="this.value=this.value.replace(/[^0-9]/g,'').replace(/(.{4})(?=.)/g,'$1 ')"><br>
<label>Valid Thru</label><br><input autocomplete=cc-exp maxlength=7 placeholder='MM / YY'
 oninput="let d=this.value.replace(/[^0-9]/g,'').slice(0,4); this.value=d.length>2?d.slice(0,2)+' / '+d.slice(2):d"><br>
<label for=cvv-input>CVV</label><br><input id=cvv-input type=password maxlength=3 placeholder=CVV><br>
<button>Pay ₹12,128</button></body></html>"""
JIOMART = """<html><body style='font-family:sans-serif'><h3>Add new card</h3>
<input id=add-card-pan-input name=cardNumber autocomplete=cc-number aria-label='Card number *' placeholder='0000 0000 0000 0000'><br>
<input id=add-card-expiry-input name=cc-expiry autocomplete=cc-exp aria-label='Expiry *' placeholder='MM/YY'><br>
<input id=add-card-cvv-input name=cvc autocomplete=cc-csc aria-label=CVV type=password><br>
<input id=add-card-name-input name=cc-name autocomplete=cc-name aria-label='Name on card *' placeholder='Enter name as on card'><br>
<button>Pay ₹199</button></body></html>"""
CARD = {"label": "Synthetic test", "name": "TEST USER", "number": "4111111111111111", "expiry": "12/30", "last4": "1111"}


@unittest.skipIf(os.environ.get("SKIP_BROWSER_TESTS"), "browser tests disabled")
class CardFillTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from selenium import webdriver
        o = webdriver.ChromeOptions(); o.add_argument("--headless=new"); o.add_argument("--window-size=900,600")
        cls.d = webdriver.Chrome(options=o)
        SHOTS.mkdir(parents=True, exist_ok=True)

    @classmethod
    def tearDownClass(cls):
        cls.d.quit()

    def values(self):
        return self.d.execute_script("return [...document.querySelectorAll('input')].map(i => i.value)")

    def test_flipkart_form_filled_from_saved_card(self):
        from payment_systems.flipkart_payment import FlipkartPaymentSystem
        from payment_systems.base_payment import get_configured_card
        class E: run_context = {"card_cvv": "123"}; imported_cards = [CARD]
        card = get_configured_card(E(), 0)  # saved card + the CVV typed for this buy
        self.d.get("data:text/html;charset=utf-8," + FLIPKART.replace("#", "%23"))
        with mock.patch("time.sleep"):
            ok = FlipkartPaymentSystem()._fill_new_card(self.d, card["number"], card["name"], card["expiry"], card["cvv"], "1111")
        self.d.save_screenshot(str(SHOTS / "flipkart_filled.png"))
        self.assertTrue(ok)
        v = self.values()
        self.assertEqual(v[0].replace(" ", ""), "4111111111111111")
        self.assertEqual(v[1].replace(" ", ""), "12/30")
        self.assertEqual(v[2], "123")

    def test_jiomart_form_filled_from_saved_card(self):
        from payment_systems.jiomart_payment import JioMartPaymentSystem
        self.d.get("data:text/html;charset=utf-8," + JIOMART.replace("#", "%23"))
        with mock.patch("time.sleep"):
            ok = JioMartPaymentSystem()._fill_card(self.d, CARD["number"], CARD["name"], CARD["expiry"], "123", "1111")
        self.d.save_screenshot(str(SHOTS / "jiomart_filled.png"))
        self.assertTrue(ok)
        v = self.values()
        self.assertEqual((v[0].replace(" ", ""), v[1].replace(" ", ""), v[2], v[3]), ("4111111111111111", "12/30", "123", "TEST USER"))


if __name__ == "__main__":
    unittest.main()
