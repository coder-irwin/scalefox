"""31 Dec 2026 (live, test profiles Croma 2 / Reliance 2): 'Check sign-in' answered 'Internal error.' because the
store's first page took longer than Chrome's 45 s page-load limit inside launch_browser (TimeoutException), and the
hidden Chrome was left running. Now the check goes on with the open window, a slow page is read as far as it got, and
anything else is said in plain words. No browser: the engine and driver are mocked."""
import sys, threading, unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent
sys.path[:0] = [str(ROOT), str(ROOT / "automation")]
import tests_support  # noqa: F401,E402
import account_setup as a  # noqa: E402
from selenium.common.exceptions import TimeoutException, WebDriverException  # noqa: E402

SLOW = TimeoutException("timeout: Timed out receiving message from renderer: 39.681")


class Eng:
    def __init__(self, launch):
        self.lock = threading.Lock()
        self.driver = None
        self.driver_account = None
        self._launch = launch

    def launch_browser(self, account, background=False):
        return self._launch(self, account)


def signed_in_page(*_a, **_k):
    return ("https://www.croma.com/my-account/orders", "My Orders", False, True)


class SlowCheck(unittest.TestCase):
    def patches(self, eng):
        for p in (mock.patch.object(a, "_engine_free", return_value=eng),
                  mock.patch.object(a, "_read_page", side_effect=signed_in_page),
                  mock.patch.object(a, "page_signed_in", return_value=True),
                  mock.patch.object(a, "read_addresses", return_value={}),
                  mock.patch.object(a, "_set_signin"), mock.patch.object(a.time, "sleep")):
            p.start(); self.addCleanup(p.stop)

    def test_slow_first_page_in_launch_goes_on_with_the_open_window(self):
        d = mock.MagicMock()

        def launch(eng, account):
            eng.driver, eng.driver_account = d, account  # launch_browser sets these before its first page load
            raise SLOW
        eng = Eng(launch)
        self.patches(eng)
        out = a.check_signin("croma", 2)
        self.assertTrue(out["signed_in"])
        d.quit.assert_called()  # the hidden window is closed after the check
        self.assertIsNone(eng.driver)

    def test_slow_account_page_is_stopped_and_read(self):
        d = mock.MagicMock()
        d.get.side_effect = SLOW
        eng = Eng(lambda eng, account: d)
        self.patches(eng)
        out = a.check_signin("croma", 2)
        self.assertTrue(out["signed_in"])
        d.execute_script.assert_any_call("window.stop();")

    def test_launch_failure_is_said_in_plain_words(self):
        def launch(eng, account):
            raise WebDriverException("session not created")
        eng = Eng(launch)
        self.patches(eng)
        with self.assertRaises(a.SetupError) as cm:
            a.check_signin("croma", 2)
        self.assertIn("Could not open Croma profile 2", str(cm.exception))

    def test_window_lost_during_the_check_is_a_setup_error(self):
        d = mock.MagicMock()
        eng = Eng(lambda eng, account: d)
        self.patches(eng)
        with mock.patch.object(a, "_read_page", side_effect=WebDriverException("no such window: target window already closed")):
            with self.assertRaises(a.SetupError) as cm:
                a.check_signin("croma", 2)
        self.assertIn("could not be checked", str(cm.exception))


if __name__ == "__main__":
    unittest.main()
