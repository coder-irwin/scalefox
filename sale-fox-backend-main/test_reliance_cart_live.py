"""18 Dec 2026 09:49 live (client demo, Reliance profile 5): the cart showed '- 5 +' and 'My Cart (5 Items)' but the app
said 'no quantity control at 5'; and its 'Remove' / 'Empty Cart' buttons were not handled. Replicas in headless Chrome."""
import os, sys, unittest
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent)); sys.path.insert(0, str(Path(__file__).resolve().parent / "automation"))
import tests_support  # noqa: F401,E402
import bulk_quantity  # noqa: E402

CART = """<h2>My Cart <span>(5 Items)</span></h2><div class=item><div>Reconnect USB-C Braided Cable</div>
<div class=stepper><button aria-label="decrease">−</button><div class=val>5</div><button aria-label="increase">+</button></div>
<button>Move to Wishlist</button><button>Remove</button></div>"""


@unittest.skipIf(os.environ.get("SKIP_BROWSER_TESTS"), "browser tests disabled")
class RelianceCartLiveTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from selenium import webdriver
        o = webdriver.ChromeOptions(); o.add_argument("--headless=new"); o.add_argument("--window-size=1300,900")
        cls.d = webdriver.Chrome(options=o)

    @classmethod
    def tearDownClass(cls):
        cls.d.quit()

    def _load(self, html):
        import base64
        self.d.get("data:text/html;base64," + base64.b64encode(html.encode()).decode())

    def test_stepper_text_is_read(self):
        self._load(CART)
        self.assertEqual(bulk_quantity._reread_cart_quantity(self.d), 5)

    def test_header_alone_when_no_stepper(self):
        self._load("<h2>My Cart (3 Items)</h2><div>one product</div>")
        self.assertEqual(bulk_quantity._reread_cart_quantity(self.d), 3)

    def test_two_different_steppers_are_not_guessed(self):
        self._load(CART + CART.replace(">5<", ">2<"))
        self.assertIsNone(bulk_quantity._reread_cart_quantity(self.d))


if __name__ == "__main__":
    unittest.main()
