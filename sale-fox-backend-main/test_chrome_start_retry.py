"""1 Jan 2027: tests retry a headless Chrome that fails to START (tests_support._retrying_chrome), never a real error."""
import sys, unittest
from pathlib import Path
from unittest import mock
sys.path.insert(0, str(Path(__file__).resolve().parent))
import tests_support as ts  # noqa: E402
from selenium import webdriver  # noqa: E402
from selenium.common.exceptions import SessionNotCreatedException, WebDriverException  # noqa: E402


class ChromeStartRetry(unittest.TestCase):
    def test_start_flake_is_retried_then_works(self):
        base = webdriver.Chrome.__mro__[1]
        calls = []

        def init(self, *a, **k):
            calls.append(1)
            if len(calls) < 3:
                raise SessionNotCreatedException("session not created\nfrom disconnected: unable to connect to renderer")
        with mock.patch.object(base, "__init__", init), mock.patch("time.sleep") as sleep:
            webdriver.Chrome()
        self.assertEqual(len(calls), 3)
        self.assertEqual(sleep.call_count, 2)

    def test_other_errors_are_not_retried(self):
        base = webdriver.Chrome.__mro__[1]
        calls = []

        def init(self, *a, **k):
            calls.append(1)
            raise WebDriverException("unknown error: no chrome binary at /nowhere")
        with mock.patch.object(base, "__init__", init), mock.patch("time.sleep"):
            with self.assertRaises(WebDriverException):
                webdriver.Chrome()
        self.assertEqual(len(calls), 1)

    def test_gives_up_after_three_starts(self):
        base = webdriver.Chrome.__mro__[1]
        calls = []

        def init(self, *a, **k):
            calls.append(1)
            raise SessionNotCreatedException("chrome not reachable")
        with mock.patch.object(base, "__init__", init), mock.patch("time.sleep"):
            with self.assertRaises(SessionNotCreatedException):
                webdriver.Chrome()
        self.assertEqual(len(calls), 3)

    def test_still_looks_like_selenium_chrome(self):
        self.assertTrue(webdriver.Chrome._sfx_start_retry)
        self.assertEqual(webdriver.Chrome.__name__, "WebDriver")
        self.assertTrue(ts._chrome_start_flake(Exception("DevToolsActivePort file doesn't exist")))


if __name__ == "__main__":
    unittest.main()
