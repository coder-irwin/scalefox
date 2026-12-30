"""30 Dec 2026 (client, Windows 11, v1.0.3): "the Amazon window automatically pops in front of me when I am not using it".

Client logs (28 Dec): an Amazon profile window was opened at 20:22:05 and again at 21:22:25 with no run active (the
activity log's run id is an 'x...' id = lines before any START; light mode closed each window 10 minutes later). Those
are the hourly order-tracking reads (order_tracking._default_cards -> engine.launch_browser). The installed app has no
AUTOMATION_BROWSER_MODE, so every launch was a VISIBLE, maximised window, and on Windows Chrome's window Show() calls
Activate() (SetWindowPos HWND_TOP + SetForegroundWindow). chromedriver's Switch To Window sends Target.activateTarget,
which does the same to an open window (and restores a minimised one).

Now a background read (launch_browser(background=True): order tracking, sign-in check, price read) starts headless
and, on a window that is already open, only navigates: no switch, no new tab, no stale-tab clean-up, no resize.
Person-started runs keep their visible window. No real store is opened: drivers are mocks; the one real Chrome is
headless, on a temp profile, on data: URLs."""
import os
import shutil
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE / "automation")]
import tests_support  # noqa: F401,E402
import chrome_session  # noqa: E402
import unified_automation as ua  # noqa: E402
from selenium.common.exceptions import NoSuchWindowException  # noqa: E402

TMP_PARENT = os.environ.get("SCALEFOX_TEST_TMP") or None


def _tmpdir(prefix):
    if TMP_PARENT:
        os.makedirs(TMP_PARENT, exist_ok=True)
    return Path(tempfile.mkdtemp(prefix=prefix, dir=TMP_PARENT))


def _driver(handles=("w1",), lost=False):
    """A chromedriver stand-in; with lost=True its current tab is closed (what --restore-last-session can do)."""
    d = mock.MagicMock()
    d.window_handles = list(handles)
    d.current_url = "data:,"
    if lost:
        type(d).current_window_handle = mock.PropertyMock(side_effect=NoSuchWindowException("no such window"))
    return d


def _activations(d):
    """Every driver call that raises / restores / resizes a window on Windows."""
    calls = []
    calls += [("switch_to.window", c) for c in d.switch_to.window.call_args_list]
    calls += [("switch_to.new_window", c) for c in d.switch_to.new_window.call_args_list]
    calls += [("maximize_window", c) for c in d.maximize_window.call_args_list]
    calls += [("set_window_rect", c) for c in d.set_window_rect.call_args_list]
    calls += [("set_window_position", c) for c in d.set_window_position.call_args_list]
    calls += [("execute_cdp_cmd", c) for c in d.execute_cdp_cmd.call_args_list
              if c.args and c.args[0] in ("Page.bringToFront", "Target.activateTarget", "Browser.setWindowBounds")]
    return calls


class LaunchOptionsTests(unittest.TestCase):
    """Fresh launches: which Chrome command line each kind of launch gets (webdriver.Chrome is a mock)."""

    def setUp(self):
        self.root = _tmpdir("salefox_focus_")
        self.addCleanup(shutil.rmtree, self.root, True)
        env = mock.patch.dict(os.environ, {"AUTOMATION_PROFILE_ROOT": str(self.root), "AUTOMATION_WINDOW_POSITION": ""})
        env.start()
        self.addCleanup(env.stop)
        os.environ.pop("AUTOMATION_BROWSER_MODE", None)  # the installed app: not set = visible windows
        self.engine = ua.AutomationEngine("Amazon", "https://www.amazon.in/", "amazon_profiles")
        self.engine.start_screen_capture = mock.Mock()
        self.engine.ensure_usable_window = mock.Mock()
        self.engine.log = lambda m, lvl="INFO": None

    def _launch(self, background, driver=None, **patches):
        driver = driver or _driver()
        defaults = dict(own_devtools_port=None, profile_owner_pid=None, port_free=True, launch_options_binary=None)
        defaults.update(patches)
        ctx = [mock.patch.object(chrome_session, k, side_effect=v) if callable(v)
               else mock.patch.object(chrome_session, k, return_value=v) for k, v in defaults.items()]
        ctx += [mock.patch.object(chrome_session, "harden_driver", return_value={"command_timeout": 60}),
                mock.patch.object(ua.review_guard, "install"),
                mock.patch.object(ua.light_mode, "wait_for_window_slot"),
                mock.patch.object(ua.webdriver, "Chrome", return_value=driver)]
        for c in ctx:
            c.start()
        try:
            self.engine.launch_browser(1, "data:,", background=background)
            return ua.webdriver.Chrome.call_args, driver
        finally:
            for c in reversed(ctx):
                c.stop()

    def test_background_read_starts_headless_in_the_default_visible_mode(self):
        call, driver = self._launch(background=True)
        args = call.kwargs["options"].arguments
        self.assertIn("--headless=new", args)
        self.assertNotIn("--start-maximized", args)
        self.assertTrue(any(a.startswith("--user-data-dir=") for a in args))  # the store profile (sign-in kept)
        self.engine.ensure_usable_window.assert_not_called()
        self.assertEqual(_activations(driver), [])
        self.assertTrue(self.engine.open_window_headless())
        driver.get.assert_called_once_with("data:,")

    def test_left_over_show_browser_does_not_make_a_background_read_visible(self):
        # show_browser stays True after a net-banking / card run ended (begin_run sets it, nothing clears it)
        self.engine.show_browser = True
        call, _ = self._launch(background=True)
        self.assertIn("--headless=new", call.kwargs["options"].arguments)

    def test_person_started_run_keeps_its_visible_window(self):
        call, _ = self._launch(background=False)
        args = call.kwargs["options"].arguments
        self.assertNotIn("--headless=new", args)
        self.assertIn("--start-maximized", args)
        self.engine.ensure_usable_window.assert_called_once()
        self.assertFalse(self.engine.open_window_headless())

    def test_owner_background_mode_still_headless_for_runs(self):
        with mock.patch.dict(os.environ, {"AUTOMATION_BROWSER_MODE": "background"}):
            call, _ = self._launch(background=False)
        self.assertIn("--headless=new", call.kwargs["options"].arguments)

    def test_visible_run_replaces_a_headless_background_copy(self):
        self._launch(background=True)
        hidden = self.engine.driver
        hidden.current_url = "https://www.amazon.in/gp/css/order-history"
        call, visible = self._launch(background=False)
        hidden.quit.assert_called_once()
        self.assertIs(self.engine.driver, visible)
        self.assertNotIn("--headless=new", call.kwargs["options"].arguments)

    def test_visible_run_closes_a_headless_profile_chrome_left_from_an_earlier_server(self):
        with mock.patch.object(chrome_session, "profile_is_headless", return_value=True), \
             mock.patch.object(chrome_session, "close_profile_window", return_value=True) as close, \
             mock.patch.object(ua.time, "sleep"):
            own = iter([9651, None])  # the headless copy, then (closed) none
            call, _ = self._launch(background=False, own_devtools_port=lambda p: next(own), profile_owner_pid=4242,
                                   has_pages=False)
        close.assert_called_once()
        self.assertNotIn("--headless=new", call.kwargs["options"].arguments)


class ReuseOpenWindowTests(unittest.TestCase):
    """A window of the profile is already open (the person's earlier checkout window): background reads only navigate."""

    def setUp(self):
        self.engine = ua.AutomationEngine("Amazon", "https://www.amazon.in/", "amazon_profiles")
        self.engine.start_screen_capture = mock.Mock()
        self.engine.log = lambda m, lvl="INFO": None
        p = mock.patch.object(ua.review_guard, "install")
        p.start()
        self.addCleanup(p.stop)

    def _open(self, driver, headless):
        self.engine.driver, self.engine.driver_account = driver, 1
        self.engine.driver_headless, self.engine._headless_of = headless, driver

    def test_visible_window_is_only_navigated(self):
        d = _driver(handles=("w1", "w2", "w3"))
        d.get_window_rect.return_value = {"x": -32000, "y": -32000, "width": 160, "height": 28}  # minimised (Win)
        self._open(d, headless=False)
        self.assertIs(self.engine.launch_browser(1, "https://www.amazon.in/gp/css/order-history", background=True), d)
        self.assertEqual(_activations(d), [])
        d.get.assert_called_once_with("https://www.amazon.in/gp/css/order-history")

    def test_visible_window_with_a_lost_tab_is_left_alone(self):
        d = _driver(handles=("restored",), lost=True)
        self._open(d, headless=False)
        with self.assertRaises(RuntimeError):
            self.engine.launch_browser(1, "data:,", background=True)
        self.assertEqual(_activations(d), [])
        d.get.assert_not_called()

    def test_headless_window_with_a_lost_tab_is_recovered(self):
        d = _driver(handles=("restored",), lost=True)
        self._open(d, headless=True)
        self.engine.launch_browser(1, "data:,", background=True)
        d.switch_to.window.assert_called_once_with("restored")  # no window on screen: switching is harmless

    def test_person_started_run_reuses_as_before(self):
        d = _driver()
        d.get_window_rect.return_value = {"x": 0, "y": 0, "width": 1440, "height": 900}
        self._open(d, headless=False)
        self.engine.close_stale_tabs = mock.Mock()
        self.engine.launch_browser(1, "data:,")
        self.engine.close_stale_tabs.assert_called_once_with(d)
        d.get.assert_called_once_with("data:,")


class ReattachTests(unittest.TestCase):
    """The profile's Chrome is open from an earlier server run (re-attach over its DevTools port)."""

    def setUp(self):
        self.root = _tmpdir("salefox_focus_attach_")
        self.addCleanup(shutil.rmtree, self.root, True)
        env = mock.patch.dict(os.environ, {"AUTOMATION_PROFILE_ROOT": str(self.root), "AUTOMATION_WINDOW_POSITION": ""})
        env.start()
        self.addCleanup(env.stop)
        os.environ.pop("AUTOMATION_BROWSER_MODE", None)
        self.engine = ua.AutomationEngine("Amazon", "https://www.amazon.in/", "amazon_profiles")
        self.engine.start_screen_capture = mock.Mock()
        self.engine.ensure_usable_window = mock.Mock()
        self.engine.close_stale_tabs = mock.Mock()
        self.engine.log = lambda m, lvl="INFO": None

    def _attach(self, background, driver):
        patches = [mock.patch.object(chrome_session, "own_devtools_port", return_value=9651),
                   mock.patch.object(chrome_session, "has_pages", return_value=True),
                   mock.patch.object(chrome_session, "owns_port", return_value=True),
                   mock.patch.object(chrome_session, "profile_is_headless", return_value=False),
                   mock.patch.object(chrome_session, "launch_options_binary", return_value=None),
                   mock.patch.object(chrome_session, "harden_driver", return_value={"command_timeout": 60}),
                   mock.patch.object(chrome_session, "stop_service"),
                   mock.patch.object(ua.review_guard, "install"),
                   mock.patch.object(ua.light_mode, "wait_for_window_slot"),
                   mock.patch.object(ua.webdriver, "Chrome", return_value=driver)]
        for p in patches:
            p.start()
        try:
            return self.engine.launch_browser(1, "data:,", background=background), ua.webdriver.Chrome.call_count
        finally:
            for p in reversed(patches):
                p.stop()

    def test_background_read_attaches_without_raising_the_window(self):
        d = _driver(handles=("a", "b"))
        got, chromes = self._attach(True, d)
        self.assertIs(got, d)
        self.assertEqual(chromes, 1)  # attached, no second Chrome started
        self.assertEqual(_activations(d), [])
        self.engine.close_stale_tabs.assert_not_called()
        self.engine.ensure_usable_window.assert_not_called()
        self.assertFalse(self.engine.open_window_headless())

    def test_background_read_on_a_visible_window_with_a_lost_tab_stops_without_closing_it(self):
        d = _driver(handles=("restored",), lost=True)
        with self.assertRaises(RuntimeError):
            self._attach(True, d)
        self.assertEqual(_activations(d), [])
        d.quit.assert_not_called()  # the person's window stays open
        self.assertIsNone(self.engine.driver)

    def test_person_started_run_attaches_as_before(self):
        d = _driver(handles=("a", "b"))
        self._attach(False, d)
        d.switch_to.window.assert_called_once_with("b")
        self.engine.close_stale_tabs.assert_called_once_with(d)


class RecoverQuietTests(unittest.TestCase):
    def test_quiet_never_switches(self):
        d = _driver(handles=("restored",), lost=True)
        with self.assertRaises(RuntimeError):
            ua.recover_lost_window(d, quiet=True)
        d.switch_to.window.assert_not_called()
        d.switch_to.new_window.assert_not_called()

    def test_quiet_on_a_live_tab_is_a_no_op(self):
        d = _driver()
        d.execute_script.return_value = 1
        self.assertFalse(ua.recover_lost_window(d, quiet=True))


class ProfileIsHeadlessTests(unittest.TestCase):
    def test_reads_the_profiles_own_command_line(self):
        prof = Path("/x/chrome-profiles/amazon/account_1")
        cmd = f"chrome --user-data-dir={prof} --headless=new --remote-debugging-port=9651"
        with mock.patch.object(chrome_session, "profile_owner_pid", return_value=77), \
             mock.patch.object(chrome_session, "process_cmdline", return_value=cmd), \
             mock.patch.object(chrome_session, "cmdline_user_data_dir_is", return_value=True):
            self.assertTrue(chrome_session.profile_is_headless(prof))
        with mock.patch.object(chrome_session, "profile_owner_pid", return_value=77), \
             mock.patch.object(chrome_session, "process_cmdline", return_value=cmd.replace(" --headless=new", "")), \
             mock.patch.object(chrome_session, "cmdline_user_data_dir_is", return_value=True):
            self.assertFalse(chrome_session.profile_is_headless(prof))
        with mock.patch.object(chrome_session, "profile_owner_pid", return_value=None):
            self.assertIsNone(chrome_session.profile_is_headless(prof))


class BackgroundCallersTests(unittest.TestCase):
    """The unattended reads ask for background=True."""

    def _engine(self):
        import threading
        e = mock.MagicMock()
        e.lock = threading.Lock()
        e.state = {"status": "idle"}
        e.driver, e.driver_account, e.bulk = None, None, None
        e.driver_is_alive.return_value = False
        return e

    def test_order_tracking_reads_in_the_background(self):
        import order_tracking
        e = self._engine()
        e.launch_browser.return_value = _driver()
        with mock.patch("unified_automation.get_engine", return_value=e), \
             mock.patch.object(order_tracking, "read_cards", return_value={"OD200000000000000001": "Delivered"}):
            order_tracking._default_cards("Amazon", 1)
        self.assertTrue(e.launch_browser.call_args.kwargs.get("background"))

    def test_tracking_closes_the_window_when_the_launch_itself_failed(self):
        # 28 Dec 20:22: the window opened, the first page load failed "no such window", and the window stayed open
        # until light mode closed it at 20:32
        import order_tracking
        e = self._engine()
        opened = _driver()

        def launch(account, initial_url=None, background=False):
            e.driver, e.driver_account = opened, account
            raise NoSuchWindowException("no such window: target window already closed")

        e.launch_browser.side_effect = launch
        with mock.patch("unified_automation.get_engine", return_value=e):
            with self.assertRaises(NoSuchWindowException):
                order_tracking._default_cards("Amazon", 1)
        opened.quit.assert_called_once()
        self.assertIsNone(e.driver)

    def test_signin_check_is_hidden(self):
        import account_setup
        e = self._engine()
        d = e.launch_browser.return_value
        d.current_url = "https://www.flipkart.com/account/orders"
        d.execute_script.side_effect = lambda js, *x: "My Account ORDER STATUS" if "innerText" in js else False
        with mock.patch("unified_automation.get_engine", return_value=e), mock.patch.object(account_setup.time, "sleep"), \
             mock.patch.object(account_setup, "_set_signin"):
            account_setup.check_signin("flipkart", 2)
        self.assertTrue(e.launch_browser.call_args.kwargs.get("background"))

    def test_price_read_does_not_switch_the_whole_app_to_headless(self):
        import price_breakdown
        e = self._engine()
        e.launch_browser = mock.Mock()
        before = os.environ.get("AUTOMATION_BROWSER_MODE")
        with mock.patch("unified_automation.get_engine", return_value=e), \
             mock.patch.object(chrome_session, "own_devtools_port", return_value=None), \
             mock.patch.object(chrome_session, "attach_to_profile", return_value=_driver()):
            price_breakdown.profile_tab("amazon", "amazon", 1)
        self.assertEqual(os.environ.get("AUTOMATION_BROWSER_MODE"), before)
        self.assertTrue(e.launch_browser.call_args.kwargs.get("background"))


@unittest.skipUnless(Path(chrome_session.CHROME_BINARY).is_file(), "Google Chrome not installed")
class RealChromeBackgroundLaunchTests(unittest.TestCase):
    """launch_browser(background=True) with a real chromedriver + Chrome on a temp profile (data: URLs only): the
    Chrome it starts is headless (no window that could take the foreground)."""

    def test_background_launch_is_headless(self):
        root = _tmpdir("salefox_focus_real_")
        self.addCleanup(shutil.rmtree, root, True)
        engine = ua.AutomationEngine("Amazon", "data:text/html,<title>home</title>home", "amazon_profiles")
        engine.start_screen_capture = mock.Mock()
        engine.log = lambda m, lvl="INFO": None
        port = chrome_session.free_port()
        env = {"AUTOMATION_PROFILE_ROOT": str(root), "AUTOMATION_WINDOW_POSITION": ""}
        with mock.patch.dict(os.environ, env), mock.patch.object(chrome_session, "debug_port", return_value=port):
            os.environ.pop("AUTOMATION_BROWSER_MODE", None)
            try:
                driver = engine.launch_browser(1, "data:text/html,<title>orders</title>orders", background=True)
            except Exception as exc:  # noqa: BLE001
                self.skipTest(f"Chrome could not start here: {exc}")
            try:
                self.assertEqual(driver.title, "orders")
                profile = root / "amazon" / "account_1"
                deadline = time.time() + 10
                state = None
                while time.time() < deadline and state is None:
                    state = chrome_session.profile_is_headless(profile)
                    time.sleep(0.3)
                self.assertIs(state, True)
                self.assertTrue(engine.open_window_headless())
            finally:
                driver.quit()


if __name__ == "__main__":
    unittest.main()
