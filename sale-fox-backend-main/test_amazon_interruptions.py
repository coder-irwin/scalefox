"""18 Dec 2026 (client session): Amazon's Prime Shopping Edition pop-up, and the 'Make updates to your items' page,
are skipped like a person would (No Thanks / Continue); a named purchase limit is reported in Amazon's words."""
import os, sys, unittest
from pathlib import Path
from unittest import mock
sys.path.insert(0, str(Path(__file__).resolve().parent)); sys.path.insert(0, str(Path(__file__).resolve().parent / "automation"))
import tests_support  # noqa: F401,E402
import heal  # noqa: E402

PRIME = """<html><body><div>Delivering to Testraj Singh, Second Floor, Testapuri 110001</div>
<div role=dialog aria-modal=true id=pm style="position:fixed;top:40px;left:100px;width:800px;height:500px;background:#fff">
 <div>amazon prime</div><div>Get super savings with Prime Shopping Edition at ₹99 for 3 months</div><div>Prime Video not included</div>
 <button onclick="window.joined=1">Join Prime Shopping Edition</button>
 <button onclick="document.getElementById('pm').remove(); window.declined=1">No Thanks</button></div></body></html>"""
ITEMS = """<html><head><title>x</title></head><body><h2>Make updates to your items</h2>
<div>There was a problem with some of the items in your order (see below for more information):</div>
<div>Apple iPhone 17 512 GB</div><div>Quantity: 1</div>%s
<span class=a-button-text onclick="window.cont=(window.cont||0)+1">Continue</span></body></html>"""


@unittest.skipIf(os.environ.get("SKIP_BROWSER_TESTS"), "browser tests disabled")
class AmazonInterruptionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from selenium import webdriver
        o = webdriver.ChromeOptions(); o.add_argument("--headless=new"); o.add_argument("--window-size=1300,900")
        cls.d = webdriver.Chrome(options=o)

    @classmethod
    def tearDownClass(cls):
        cls.d.quit()

    def test_prime_popup_declined_never_joined(self):
        self.d.get("data:text/html;charset=utf-8," + PRIME.replace("#", "%23"))
        with mock.patch("time.sleep"):
            heal.amazon_checkout_interruptions(self.d, mock.MagicMock())
        self.assertEqual(self.d.execute_script("return window.declined || 0"), 1)
        self.assertEqual(self.d.execute_script("return window.joined || 0"), 0)

    def test_itemselect_without_note_presses_continue(self):
        self.d.get("data:text/html;charset=utf-8," + (ITEMS % ""))
        with mock.patch("time.sleep"):
            heal.amazon_checkout_interruptions(self.d, mock.MagicMock())
        self.assertEqual(self.d.execute_script("return window.cont || 0"), 1)

    def test_itemselect_purchase_limit_is_reported(self):
        note = "<div>Sorry, you've reached the purchase limit for this item. We have changed the quantity to the maximum allowable.</div>"
        self.d.get("data:text/html;charset=utf-8," + (ITEMS % note))
        with mock.patch("time.sleep"), self.assertRaises(RuntimeError) as ctx:
            heal.amazon_checkout_interruptions(self.d, mock.MagicMock())
        self.assertIn("purchase limit", str(ctx.exception))
        self.assertIn("at most 1 per order", str(ctx.exception))
        self.assertEqual(self.d.execute_script("return window.cont || 0"), 0)

    def test_normal_page_untouched(self):
        self.d.get("data:text/html;charset=utf-8,<html><body><div>Delivering to X</div><button>Place your order</button></body></html>")
        self.assertEqual(heal.amazon_checkout_interruptions(self.d, mock.MagicMock()), "")


    def test_address_chooser_is_never_closed(self):
        # 13:19 live regression: the chooser has 'Use my current location' and was closed as a 'location' pop-up
        page = ("<html><body><div role=dialog aria-modal=true id=ch style='position:fixed;top:40px;left:100px;width:700px;height:500px;background:white'>"
                "<h3>Select a delivery address</h3><a>Use my current location</a><label><input type=radio> Testraj Singh, Testapuri 110001</label>"
                "<button class=close aria-label=Close onclick=\"document.getElementById('ch').remove()\">x</button>"
                "<button>Deliver to this address</button></div></body></html>")
        self.d.get("data:text/html;charset=utf-8," + page)
        with mock.patch("time.sleep"):
            self.assertEqual(heal.amazon_checkout_interruptions(self.d, mock.MagicMock()), "")
        self.assertTrue(self.d.execute_script("return !!document.getElementById('ch')"))


if __name__ == "__main__":
    unittest.main()
