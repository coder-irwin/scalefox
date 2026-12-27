"""18 Dec 2026 (logs 7-17 Dec): Flipkart timeouts / 429 / DNS / changed layout all became 'Flipkart does not sell this'.
Now each says what happened, and the registry maps it to a clear status."""
import sys, unittest
from pathlib import Path
from unittest import mock
sys.path.insert(0, str(Path(__file__).resolve().parent))
import tests_support  # noqa: F401,E402
import scraper_registry  # noqa: E402


def _scraper():
    import importlib.util
    spec = importlib.util.spec_from_file_location("fk", Path(__file__).resolve().parent / "scrapers/brand_scrapers/flipkart/flipkart_scraper.py")
    m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m)
    cls = [getattr(m, n) for n in dir(m) if n.endswith("Scraper") and isinstance(getattr(m, n), type)][0]
    return cls()


class FlipkartSilentZeroTests(unittest.TestCase):
    def _run(self, html, err=""):
        s = _scraper()
        def fetch(q, page_no=1):
            s._last_fetch_error = err
            return html
        s.fetch_search_page = fetch
        return s.scrape_catalog(query="usb cable", pages=1)

    def test_unreachable_is_said(self):
        with self.assertRaises(RuntimeError) as cm:
            self._run("", "The read operation timed out")
        self.assertEqual(scraper_registry.classify_error(cm.exception), "STORE_NOT_REACHABLE")

    def test_rate_limited_is_said(self):
        with self.assertRaises(RuntimeError) as cm:
            self._run("", "HTTP Error 429: Too Many Requests")
        self.assertEqual(scraper_registry.classify_error(cm.exception), "RATE_LIMITED")

    def test_changed_layout_is_said(self):
        with self.assertRaises(RuntimeError) as cm:
            self._run("<html><body><div class='newgrid'>USB cable ₹199</div></body></html>")
        self.assertEqual(scraper_registry.classify_error(cm.exception), "PARSE_ERROR")

    def test_check_page_is_blocked(self):
        with self.assertRaises(RuntimeError) as cm:
            self._run("<html><body>Are you a human? Please verify</body></html>")
        self.assertEqual(scraper_registry.classify_error(cm.exception), "BLOCKED_BY_STORE")

    def test_real_no_results_is_still_empty(self):
        self.assertEqual(self._run("<html><body>Sorry, no results found!</body></html>"), [])


if __name__ == "__main__":
    unittest.main()
