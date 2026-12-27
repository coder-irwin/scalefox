"""Bug #78 (17 Dec 2026 10:37, live client order): Amazon's 'Need anything else?' page after Proceed to Buy."""
import os, sys, tempfile, unittest
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent)); sys.path.insert(0, str(Path(__file__).resolve().parent / "automation"))
import tests_support  # noqa: F401,E402


class Eng:
    def __init__(self): self.logs = []
    def log(self, m, level="INFO"): self.logs.append((level, m))


@unittest.skipIf(os.environ.get("SKIP_BROWSER_TESTS"), "browser tests disabled")
class NeedAnythingElse(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from selenium import webdriver
        o = webdriver.ChromeOptions(); o.add_argument("--headless=new"); cls.d = webdriver.Chrome(options=o)

    @classmethod
    def tearDownClass(cls):
        cls.d.quit()

    def _open(self, html):
        f = Path(tempfile.mkdtemp()) / "p.html"; f.write_text("<meta charset=utf-8><body>" + html, encoding="utf-8"); self.d.get(f.as_uri())

    def test_clicks_continue_to_checkout(self):
        import unified_automation as ua
        self._open("<h1>Need anything else?</h1><a href='#' id='c' onclick=\"document.title='went'\">Continue to checkout</a><a>Back to Cart</a>"
                   "<h2>Highly rated items delivered as fast as today</h2><button>Add to cart</button>")
        e = Eng(); self.assertTrue(ua._amazon_skip_need_anything_else(self.d, e, seconds=3))
        self.assertEqual(self.d.title, "went"); self.assertIn("Continue to checkout", e.logs[-1][1])

    def test_no_interstitial_is_quiet(self):
        import unified_automation as ua
        self._open("<h1>Select a delivery address</h1><button>Add to cart</button>")
        e = Eng(); self.assertFalse(ua._amazon_skip_need_anything_else(self.d, e, seconds=1)); self.assertEqual(e.logs, [])


if __name__ == "__main__":
    unittest.main()
