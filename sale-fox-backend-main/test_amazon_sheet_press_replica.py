"""17 Dec 2026 22:26-22:29 live (client Amazon order): the 'Your card is not saved yet' sheet came back over 'Select a
billing address'; the element on top at 'Continue without saving' is Amazon's invisible INPUT.a-button-input (read-only
probe). Clicking the text did nothing (10 times on profile 1, 6 on profile 2 until the owner clicked by hand).
Replica in headless Chrome; no store is contacted and nothing is paid."""
import os, sys, unittest
from pathlib import Path
from unittest import mock
sys.path.insert(0, str(Path(__file__).resolve().parent)); sys.path.insert(0, str(Path(__file__).resolve().parent / "automation"))
import tests_support  # noqa: F401,E402

PAGE = """<html><body><h2>Select a billing address</h2><button id=use>Use this address</button>
<div class="a-popover" role=dialog id=sheet style="position:fixed;top:100px;left:100px;width:600px;background:#fff">
 <h4>Your card is not saved yet</h4><p>Save your card as per RBI guidelines</p>
 <button data-action="a-popover-close" aria-label="Close" id=x onclick="window.closedBy='x';sheet.style.display='none'">x</button>
 <span class="a-button" id=cws style="position:relative;display:inline-block;width:180px;height:30px">
   <span class="a-button-inner"><span class="a-button-text">Continue without saving</span></span>
   <input class="a-button-input" type=submit value="" style="position:absolute;inset:0;opacity:0;width:100%;height:100%"
     onclick="window.closedBy='input';sheet.style.display='none'">
 </span>
 <span class="a-button"><span class="a-button-text" onclick="window.saved=true">Save card &amp; continue</span></span>
</div></body></html>"""


@unittest.skipIf(os.environ.get("SKIP_BROWSER_TESTS"), "browser tests disabled")
class SheetPressReplica(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from selenium import webdriver
        o = webdriver.ChromeOptions(); o.add_argument("--headless=new"); o.add_argument("--window-size=1200,900")
        cls.d = webdriver.Chrome(options=o)

    @classmethod
    def tearDownClass(cls):
        cls.d.quit()

    def setUp(self):
        import base64
        self.d.get("data:text/html;base64," + base64.b64encode(PAGE.encode()).decode())
        from payment_systems.amazon_payment import AmazonPaymentSystem
        self.ps = AmazonPaymentSystem()

    def _open(self):
        return self.d.execute_script("return getComputedStyle(document.getElementById('sheet')).display !== 'none'")

    def test_text_click_does_not_close_it_like_live(self):
        self.d.execute_script("[...document.querySelectorAll('.a-button-text')].find(e=>e.innerText.includes('Continue without')).click()")
        self.assertTrue(self._open())

    def test_press_on_top_hits_the_invisible_input_and_closes_it(self):
        how = self.ps._press_on_top(self.d, "continue without saving")
        self.assertIn("INPUT", how)
        self.assertFalse(self._open())
        self.assertEqual(self.d.execute_script("return window.closedBy"), "input")
        self.assertFalse(self.d.execute_script("return !!window.saved"))

    def test_x_close_fallback_never_saves(self):
        self.assertEqual(self.ps._close_save_card_sheet(self.d), "closed with X")
        self.assertFalse(self._open())
        self.assertFalse(self.d.execute_script("return !!window.saved"))


TRUSTED_ONLY = PAGE.replace("onclick=\"window.closedBy='input';sheet.style.display='none'\"",
                            "onclick=\"if(!event.isTrusted)return;window.closedBy='input';sheet.style.display='none'\"")


@unittest.skipIf(os.environ.get("SKIP_BROWSER_TESTS"), "browser tests disabled")
class TrustedOnlySheetReplica(unittest.TestCase):
    """18 Dec 2026 09:26 live (client demo): Amazon ignored ten scripted presses; only a real press closes the sheet."""
    @classmethod
    def setUpClass(cls):
        from selenium import webdriver
        o = webdriver.ChromeOptions(); o.add_argument("--headless=new"); o.add_argument("--window-size=1200,900")
        cls.d = webdriver.Chrome(options=o)

    @classmethod
    def tearDownClass(cls):
        cls.d.quit()

    def setUp(self):
        import base64
        assert "isTrusted" in TRUSTED_ONLY
        self.d.get("data:text/html;base64," + base64.b64encode(TRUSTED_ONLY.encode()).decode())
        from payment_systems.amazon_payment import AmazonPaymentSystem
        self.ps = AmazonPaymentSystem()

    def _open(self):
        return self.d.execute_script("return getComputedStyle(document.getElementById('sheet')).display !== 'none'")

    def test_scripted_press_is_ignored_like_live(self):
        self.ps._press_on_top(self.d, "continue without saving")
        self.assertTrue(self._open())

    def test_real_press_closes_it_and_never_saves(self):
        how = self.ps._real_press_on_top(self.d, "continue without saving")
        self.assertIn("real mouse", how)
        self.assertFalse(self._open())
        self.assertFalse(self.d.execute_script("return !!window.saved"))


if __name__ == "__main__":
    unittest.main()
