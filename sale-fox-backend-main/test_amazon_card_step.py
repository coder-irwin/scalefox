"""16 Dec 2026 19:41 (Flow 7): the Amazon card step sat 7+ minutes scanning every element with Selenium calls, on a page
that said 'Please select a new delivery option'. Headless replica pages; nothing is contacted."""
import os, sys, time, unittest
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent)); sys.path.insert(0, str(Path(__file__).resolve().parent / "automation"))
import tests_support  # noqa: F401,E402


class _Engine:
    def __init__(self): self.logs = []
    def log(self, m, level="INFO"): self.logs.append(m)
    def raise_if_cancelled(self): pass


@unittest.skipIf(os.environ.get("SKIP_BROWSER_TESTS"), "browser tests disabled")
class AmazonCardStepTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from selenium import webdriver
        o = webdriver.ChromeOptions(); o.add_argument("--headless=new"); cls.d = webdriver.Chrome(options=o)

    @classmethod
    def tearDownClass(cls):
        cls.d.quit()

    def test_saved_card_is_found_fast_on_a_big_page(self):
        from payment_systems.amazon_payment import AmazonPaymentSystem
        filler = "".join(f"<div><span>row {i}</span><div>text {i}</div></div>" for i in range(3000))
        self.d.get("data:text/html," + filler + "<label><input type=radio name=pm value=a> Amazon Pay ICICI ending in 0009</label>"
                   "<label><input type=radio name=pm value=b> Visa ending in 1111</label>")
        t0 = time.time()
        self.assertTrue(AmazonPaymentSystem()._select_saved_card(self.d, "1111"))
        self.assertLess(time.time() - t0, 5.0)  # was minutes
        self.assertTrue(self.d.execute_script("return document.querySelector('input[value=b]').checked"))

    def test_new_delivery_option_prompt_is_answered(self):
        from payment_systems.amazon_payment import AmazonPaymentSystem
        self.d.get("data:text/html,<div>Your delivery options have changed due to your updated purchase options. Please select a new delivery option to proceed.</div>"
                   "<label><input type=radio name=d value=t> Tomorrow, 8 AM - 12 PM FREE Rush Delivery</label>")
        eng = _Engine()
        self.assertTrue(AmazonPaymentSystem()._pick_new_delivery_option(self.d, eng))
        self.assertTrue(self.d.execute_script("return document.querySelector('input[value=t]').checked"))
        self.assertTrue(any("new delivery option" in m for m in eng.logs))
        self.d.get("data:text/html,<div>Paying with card</div>")
        self.assertFalse(AmazonPaymentSystem()._pick_new_delivery_option(self.d, eng))  # no prompt: nothing clicked


if __name__ == "__main__":
    unittest.main()
