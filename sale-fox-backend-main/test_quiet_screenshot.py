"""17 Dec 2026 13:05 (owner): the live view must not bring the store window forward; it captures through DevTools."""
import base64, os, sys, unittest
from pathlib import Path
from unittest import mock
sys.path.insert(0, str(Path(__file__).resolve().parent)); sys.path.insert(0, str(Path(__file__).resolve().parent / "automation"))
import tests_support  # noqa: F401,E402


class QuietScreenshot(unittest.TestCase):
    def test_uses_devtools_capture_not_selenium(self):
        import unified_automation as ua
        d = mock.Mock()
        d.execute_cdp_cmd.return_value = {"data": "QUJD"}
        self.assertEqual(ua.quiet_screenshot_b64(d), "QUJD")
        d.get_screenshot_as_base64.assert_not_called()
        d.execute_cdp_cmd.assert_called_once()
        self.assertEqual(d.execute_cdp_cmd.call_args[0][0], "Page.captureScreenshot")

    def test_falls_back_when_devtools_fails(self):
        import unified_automation as ua
        d = mock.Mock()
        d.execute_cdp_cmd.side_effect = RuntimeError("no cdp")
        d.get_screenshot_as_base64.return_value = "WFla"
        self.assertEqual(ua.quiet_screenshot_b64(d), "WFla")

    @unittest.skipIf(os.environ.get("SKIP_BROWSER_TESTS"), "browser tests disabled")
    def test_real_png_from_chrome(self):
        import unified_automation as ua
        from selenium import webdriver
        o = webdriver.ChromeOptions(); o.add_argument("--headless=new"); d = webdriver.Chrome(options=o)
        try:
            d.get("data:text/html,<h1>OTP</h1>")
            png = base64.b64decode(ua.quiet_screenshot_b64(d))
            self.assertEqual(png[:4], b"\x89PNG")
        finally:
            d.quit()


if __name__ == "__main__":
    unittest.main()
