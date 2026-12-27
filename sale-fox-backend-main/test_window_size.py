"""16 Dec 2026: a store window that Chrome reopens tiny (500x375, its saved placement) is resized to 1440x900 before
the store page is used (Flipkart hides 'Buy now' in tiny windows). Local headless browser; nothing is contacted."""
import os, sys, unittest
from pathlib import Path
from unittest import mock
sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent / "automation"))
import tests_support  # noqa: F401,E402


@unittest.skipIf(os.environ.get("SKIP_BROWSER_TESTS"), "browser tests disabled")
class WindowSizeTests(unittest.TestCase):
    def test_tiny_window_is_resized_and_big_one_left_alone(self):
        from selenium import webdriver
        import unified_automation as ua
        o = webdriver.ChromeOptions(); o.add_argument("--headless=new"); o.add_argument("--window-size=500,375")
        d = webdriver.Chrome(options=o)
        try:
            engine = mock.MagicMock()
            ua.AutomationEngine.ensure_usable_window(engine, d)
            r = d.get_window_rect()
            self.assertGreaterEqual(r["width"], 1200); self.assertGreaterEqual(r["height"], 700)
            self.assertTrue(any("resized to 1440x900" in str(c) for c in engine.log.call_args_list))
            engine.reset_mock()
            ua.AutomationEngine.ensure_usable_window(engine, d)
            engine.log.assert_not_called()  # already big: untouched
        finally:
            d.quit()


if __name__ == "__main__":
    unittest.main()
