"""16 Dec 2026 (Reliance, 4 phones at PIN 110002 and 110001, by eye): the product page said "Currently unavailable
online. Visit nearest store." with a Notify Me button, and the bot answered "Buy Now not found" and retried 3x per
profile. The store's own words must be reported, and fill mode must treat them as out of stock (no retries)."""
import os, sys, unittest
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent / "automation"))
import tests_support  # noqa: F401,E402


class ClassificationTests(unittest.TestCase):
    def test_unavailable_online_is_out_of_stock_not_recoverable(self):
        import bulk_fill, bulk_runner
        msg = ("Reliance Digital says this item is 'Currently unavailable online. Visit nearest store' for this account's "
               "delivery PIN (Notify Me shown). Nothing was ordered; pick another product or change the account's delivery PIN on the store.")
        self.assertTrue(bulk_fill.UNAVAILABLE.search(msg))
        self.assertTrue(bulk_fill.OUT_OF_STOCK.search(msg))
        self.assertFalse(bulk_runner.RECOVERABLE.search(msg))

    def test_generic_button_not_found_is_still_reported_when_no_stock_words(self):
        import unified_automation

        class Driver:
            def execute_script(self, js):
                return ""

        self.assertEqual(unified_automation._store_unavailable_words(Driver()), "")


@unittest.skipIf(os.environ.get("SKIP_BROWSER_TESTS"), "browser tests disabled")
class PageWordsTests(unittest.TestCase):
    def test_reads_the_stores_own_words(self):
        import unified_automation
        from selenium import webdriver
        o = webdriver.ChromeOptions(); o.add_argument("--headless=new"); d = webdriver.Chrome(options=o)
        try:
            d.get("data:text/html,<div>Currently unavailable online. Visit nearest store.</div><button>Notify Me</button>")
            self.assertEqual(unified_automation._store_unavailable_words(d), "Currently unavailable online. Visit nearest store")
            d.get("data:text/html,<h1>Galaxy A07</h1><button>Notify Me</button>")
            self.assertEqual(unified_automation._store_unavailable_words(d), "Currently unavailable (Notify Me)")
            # 16 Dec 2026 17:36 (Amazon profile 5, by eye): an unpaid QR order for the same phone hid Buy Now with this line
            d.get("data:text/html,<h1>vivo T4 Lite</h1><div>Quantity limit met for this seller.</div><a>Deliver to Testraj</a>")
            self.assertEqual(unified_automation._store_unavailable_words(d), "Quantity limit met for this seller")
            d.get("data:text/html,<h1>Galaxy A07</h1><button>Buy Now</button><button>Add to Cart</button>")
            self.assertEqual(unified_automation._store_unavailable_words(d), "")
        finally:
            d.quit()


if __name__ == "__main__":
    unittest.main()
