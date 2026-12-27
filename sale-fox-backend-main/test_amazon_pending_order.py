"""Bug #65 (17 Dec 2026 04:50, by eye): Amazon's 'This is a pending order … place the same order again?' page after
Pay. Local data: pages in headless Chrome."""
import os, sys, tempfile, unittest
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent)); sys.path.insert(0, str(Path(__file__).resolve().parent / "automation"))
import tests_support  # noqa: F401,E402


@unittest.skipIf(os.environ.get("SKIP_BROWSER_TESTS"), "browser tests disabled")
class PendingOrderPage(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from selenium import webdriver
        o = webdriver.ChromeOptions(); o.add_argument("--headless=new"); cls.d = webdriver.Chrome(options=o)

    @classmethod
    def tearDownClass(cls):
        cls.d.quit()

    def page(self, html):
        f = Path(tempfile.mkdtemp()) / "p.html"; f.write_text(f"<meta charset=utf-8><body>{html}</body>", encoding="utf-8")
        self.d.get(f.as_uri())

    def test_pending_order_page_is_recognised(self):
        from payment_systems.amazon_payment import AmazonPaymentSystem
        self.page("<h1>This is a pending order</h1><p>You placed an order for these items recently. Do you want to place the same order again?</p>"
                  "<button>Pay with Net Banking</button><button>Cancel this pending order</button>")
        self.assertTrue(AmazonPaymentSystem()._pending_order_page(self.d))

    def test_normal_checkout_is_not(self):
        from payment_systems.amazon_payment import AmazonPaymentSystem
        self.page("<h1>Secure checkout</h1><button>Pay with Net Banking</button><p>Order Total: ₹10,223.00</p>")
        self.assertFalse(AmazonPaymentSystem()._pending_order_page(self.d))


if __name__ == "__main__":
    unittest.main()
