"""29 Dec 2026 live finding (JioMart profile 3): after 'Proceed to pay' JioMart showed 'Remove 1 unavailable item / Try
alternatives or remove the unavailable items from cart to place the order. [Remove]' and the run waited 45 s, then
said only 'Could not find a JioMart checkout button'. The box is now read (real Chrome, headless) and quoted."""
import os, sys, unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [HERE, os.path.join(HERE, "automation")]
import tests_support  # noqa: F401,E402
import unified_automation as ua  # noqa: E402

BOX = """<html><body><div class="cart"><button>Proceed to pay</button></div>
<div class="j-modal__container" role="dialog"><h3>Remove 1 unavailable item</h3>
<p>Try alternatives or remove the unavailable items from cart to place the order.</p>
<button onclick="window.__removed=1;this.closest('[role=dialog]').remove()">Remove</button></div>
<div class="cart__outOfStockItem"><div class="cart__outOfStockItemName">Apple iPhone 13 128 GB, Blue</div></div></body></html>"""
NO_BOX = """<html><body><div class="cart"><button>Proceed to pay</button></div>
<div class="j-modal__container" role="dialog"><h3>Apply coupon</h3></div></body></html>"""


class UnavailablePromptTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from selenium import webdriver
        o = webdriver.ChromeOptions()
        for a in ("--headless=new", "--window-size=1200,900"):
            o.add_argument(a)
        cls.d = webdriver.Chrome(options=o)

    @classmethod
    def tearDownClass(cls):
        cls.d.quit()

    def load(self, html):
        self.d.get("data:text/html;charset=utf-8," + html.replace("#", "%23"))

    def test_box_is_read_with_jiomart_words(self):
        self.load(BOX)
        words = ua._jiomart_unavailable_prompt(self.d)
        self.assertTrue(words.lower().startswith("remove 1 unavailable item"), words)
        self.assertIn("place the order", words)

    def test_other_dialogs_are_not_taken_for_it(self):
        self.load(NO_BOX)
        self.assertEqual(ua._jiomart_unavailable_prompt(self.d), "")

    def test_remove_presses_jiomart_own_button_once(self):
        self.load(BOX)
        names = ua._jiomart_remove_unavailable(self.d)
        self.assertEqual(names, ["Apple iPhone 13 128 GB, Blue"])
        self.assertEqual(self.d.execute_script("return window.__removed"), 1)
        self.assertEqual(ua._jiomart_unavailable_prompt(self.d), "")

    def test_remove_presses_nothing_without_the_box(self):
        self.load(NO_BOX)
        self.assertIsNone(ua._jiomart_remove_unavailable(self.d))

    def test_broken_page_reads_as_nothing(self):
        drv = mock.MagicMock()
        drv.execute_script.side_effect = RuntimeError("page between loads")
        self.assertEqual(ua._jiomart_unavailable_prompt(drv), "")


if __name__ == "__main__":
    unittest.main()
