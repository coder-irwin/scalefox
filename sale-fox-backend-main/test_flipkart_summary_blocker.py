"""Bug #39 (17 Dec 2026 01:13): Flipkart's order summary said 'Out Of Stock' for the profile's address; the bot waited
45 s and blamed the payment page. Local data: pages in headless Chrome; nothing is contacted."""
import os, sys, tempfile, unittest
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent)); sys.path.insert(0, str(Path(__file__).resolve().parent / "automation"))
import tests_support  # noqa: F401,E402


@unittest.skipIf(os.environ.get("SKIP_BROWSER_TESTS"), "browser tests disabled")
class SummaryBlocker(unittest.TestCase):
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

    def test_out_of_stock_on_the_summary_is_read(self):
        from payment_systems.flipkart_payment import FlipkartPaymentSystem
        # live 01:20: no 'Order Summary' text, but 'Price Details' and the checkout page
        self.page("<p>Deliver to:</p><p>Vivo T4 Lite 5G</p><p>Out Of Stock</p>"
                  "<div>Price Details</div><div>Total Amount ₹0</div><button disabled>Continue</button>")
        self.assertEqual(FlipkartPaymentSystem()._summary_blocker(self.d), "Out Of Stock")

    def test_normal_summary_is_not_blocked(self):
        from payment_systems.flipkart_payment import FlipkartPaymentSystem
        self.page("<div>Order Summary</div><p>Ai+ Pulse 2</p><p>Only few left</p><div>Total Amount ₹12,197</div><button>Continue</button>")
        self.assertEqual(FlipkartPaymentSystem()._summary_blocker(self.d), "")

    def test_product_page_words_do_not_count(self):
        from payment_systems.flipkart_payment import FlipkartPaymentSystem
        self.page("<p>Similar products</p><p>Redmi 13C</p><p>Out of stock</p>")  # no order summary on screen
        self.assertEqual(FlipkartPaymentSystem()._summary_blocker(self.d), "")


if __name__ == "__main__":
    unittest.main()
