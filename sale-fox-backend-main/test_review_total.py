"""The checkout total the final-step guard reads (review_guard._TOTAL_JS), on page text seen live. Headless Chrome on
local data: pages; nothing is contacted."""
import os, sys, unittest
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent)); sys.path.insert(0, str(Path(__file__).resolve().parent / "automation"))
import tests_support  # noqa: F401,E402

PAGES = {
    # 16 Dec 2026 22:17, JioMart card page (JioOnePay): no total label, only the amount and the Pay button
    "jioonepay": ("<h1>₹199</h1><a>View breakup</a><h3>Add new card</h3><button>Pay ₹199</button>", "₹199"),
    # JioMart cart, 9 Dec: struck-through MRP total above the real total
    "jiomart_cart": ("<p>MRP Total ₹1,199</p><p>Total ₹199</p>", "₹199"),
    # Amazon, 16 Dec 22:13: the Pay button carries no amount; Order Total does
    "amazon_nb": ("<button>Pay with Net Banking</button><p>Total: ₹11,392.00</p><p>Order Total: ₹11,333.00</p>", "₹11,333.00"),
    # no amount anywhere: nothing is guessed
    "nothing": ("<button>Pay with Net Banking</button><p>Payment options</p>", ""),
}


@unittest.skipIf(os.environ.get("SKIP_BROWSER_TESTS"), "browser tests disabled")
class TotalReaderTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from selenium import webdriver
        o = webdriver.ChromeOptions(); o.add_argument("--headless=new"); cls.d = webdriver.Chrome(options=o)

    @classmethod
    def tearDownClass(cls):
        cls.d.quit()

    def test_pages(self):
        import review_guard
        import tempfile
        for name, (html, want) in PAGES.items():
            f = Path(tempfile.mkdtemp()) / f"{name}.html"; f.write_text(f"<meta charset=utf-8><body>{html}</body>", encoding="utf-8")
            self.d.get(f.as_uri())
            with self.subTest(page=name):
                self.assertEqual((self.d.execute_script(review_guard._TOTAL_JS) or "").strip(), want)


if __name__ == "__main__":
    unittest.main()
