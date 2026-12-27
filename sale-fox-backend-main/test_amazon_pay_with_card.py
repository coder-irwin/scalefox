"""Bug #80 (17 Dec 2026 11:10, live client order): Amazon's review page button reads 'Pay with debit card **1111'."""
import os, sys, tempfile, unittest
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent)); sys.path.insert(0, str(Path(__file__).resolve().parent / "automation"))
import tests_support  # noqa: F401,E402


@unittest.skipIf(os.environ.get("SKIP_BROWSER_TESTS"), "browser tests disabled")
class PayWithCard(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from selenium import webdriver
        o = webdriver.ChromeOptions(); o.add_argument("--headless=new"); cls.d = webdriver.Chrome(options=o)

    @classmethod
    def tearDownClass(cls):
        cls.d.quit()

    def _open(self, html):
        f = Path(tempfile.mkdtemp()) / "p.html"; f.write_text("<meta charset=utf-8><body>" + html, encoding="utf-8"); self.d.get(f.as_uri())

    def test_debit_card_wording_is_clicked(self):
        from payment_systems.amazon_payment import AmazonPaymentSystem
        self._open("<h2>Paying with Mastercard 1111</h2><button style='width:300px;height:40px' onclick=\"document.title='placed'\">Pay with debit card **1111</button>")
        ps = AmazonPaymentSystem()
        self.assertTrue(ps._pay_with_card_visible(self.d, "1111"))
        self.assertTrue(ps._click_pay_with_card(self.d, "1111")); self.assertEqual(self.d.title, "placed")

    def test_plain_and_credit_wordings(self):
        from payment_systems.amazon_payment import AmazonPaymentSystem
        for label in ("Pay with card **1111", "Pay with credit card **1111"):
            self._open(f"<button style='width:300px;height:40px' onclick=\"document.title='placed'\">{label}</button>")
            self.assertTrue(AmazonPaymentSystem()._click_pay_with_card(self.d, "1111"), label); self.assertEqual(self.d.title, "placed")

    def test_other_card_is_not_clicked(self):
        from payment_systems.amazon_payment import AmazonPaymentSystem
        self._open("<button style='width:300px;height:40px' onclick=\"document.title='placed'\">Pay with debit card **9999</button>")
        self.assertFalse(AmazonPaymentSystem()._click_pay_with_card(self.d, "1111")); self.assertNotEqual(self.d.title, "placed")


if __name__ == "__main__":
    unittest.main()
