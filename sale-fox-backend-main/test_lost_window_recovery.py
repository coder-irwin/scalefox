"""29 Dec 2026 (client's Windows logs, 28 Dec 20:22 and 21:22): the hourly order tracking opened an Amazon profile and
every command failed with "no such window: target window already closed ... web view not found" (window-size check:
"'NoneType' object has no attribute 'get'"). Chrome is started with --restore-last-session: the restored tabs can
replace the tab chromedriver was steering, so the session points at a closed tab while another tab of the window is
open. The app now moves to an open tab (or opens one) before it uses the window."""
import os
import sys
import tempfile
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [HERE, os.path.join(HERE, "automation")]
import tests_support  # noqa: F401,E402
import unified_automation as ua  # noqa: E402
from selenium.common.exceptions import NoSuchWindowException  # noqa: E402


class FakeSwitch:
    def __init__(self, drv):
        self.drv = drv

    def window(self, handle):
        if handle not in self.drv.window_handles:
            raise NoSuchWindowException("no such window")
        self.drv.current = handle

    def new_window(self, kind="tab"):
        self.drv.window_handles.append("new")
        self.drv.current = "new"


class FakeDriver:
    """current tab closed ('gone'); `handles` are the tabs still open."""

    def __init__(self, handles):
        self.window_handles = list(handles)
        self.current = "gone"
        self.switch_to = FakeSwitch(self)

    @property
    def current_window_handle(self):
        if self.current not in self.window_handles:
            raise NoSuchWindowException("no such window: target window already closed")
        return self.current

    def execute_script(self, script, *args):
        self.current_window_handle  # noqa: B018 - raises on a closed tab, like chromedriver
        return 1


class LostWindowUnitTests(unittest.TestCase):
    def test_moves_to_the_open_restored_tab(self):
        d, logs = FakeDriver(["restored"]), []
        self.assertTrue(ua.recover_lost_window(d, log=lambda m, lvl="INFO": logs.append(m)))
        self.assertEqual(d.current, "restored")
        self.assertTrue(any("closed" in m for m in logs))

    def test_opens_a_tab_when_none_is_left(self):
        d = FakeDriver([])
        self.assertTrue(ua.recover_lost_window(d))
        self.assertEqual(d.current, "new")

    def test_live_tab_is_left_alone(self):
        d = FakeDriver(["a", "b"])
        d.current = "a"
        self.assertFalse(ua.recover_lost_window(d))
        self.assertEqual(d.current, "a")

    def test_window_size_check_survives_an_empty_answer(self):
        eng = ua.AutomationEngine("Amazon", "https://www.amazon.in/", "amazon_profiles")
        logs = []
        eng.log = lambda m, lvl="INFO": logs.append((lvl, m))
        drv = mock.MagicMock()
        drv.get_window_rect.return_value = None  # what the client's chromedriver answered
        eng.ensure_usable_window(drv)
        self.assertFalse([m for lvl, m in logs if "NoneType" in m], logs)


class LostWindowRealChromeTests(unittest.TestCase):
    """Real headless Chrome: close the steered tab while another tab is open (what session restore does)."""

    def test_real_chrome_recovers(self):
        try:
            from selenium import webdriver
            o = webdriver.ChromeOptions()
            o.add_argument("--headless=new")
            o.add_argument("--no-first-run")
            o.add_argument(f"--user-data-dir={tempfile.mkdtemp(prefix='salefox lost window_')}")
            d = webdriver.Chrome(options=o)
        except Exception as exc:  # noqa: BLE001
            self.skipTest(f"no Chrome here: {exc}")
        try:
            d.execute_cdp_cmd("Target.createTarget", {"url": "data:text/html,<title>restored</title>restored"})
            tid = d.execute_cdp_cmd("Target.getTargetInfo", {})["targetInfo"]["targetId"]
            d.execute_cdp_cmd("Target.closeTarget", {"targetId": tid})
            with self.assertRaises(NoSuchWindowException):
                d.get("data:text/html,<title>x</title>x")  # the client's error
            self.assertTrue(ua.recover_lost_window(d))
            d.get("data:text/html,<title>after</title>after")
            self.assertEqual(d.title, "after")
        finally:
            d.quit()


if __name__ == "__main__":
    unittest.main()
