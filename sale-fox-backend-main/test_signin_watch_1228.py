"""28 Dec 2026 (client report "kuch login hi nhi ho rahe"): the Account Setup sign-in watcher (account_setup.open_signin).

Client log, Croma profile 1: three sign-in windows (11:09:42, 11:21:36, 11:31:38), never "is signed in"; Croma twice
answered its own LOGIN_SERVER_ERROR text "Something went wrong please try again after sometime"; at 11:44:46, 13 minutes
into a 15-minute watch, light mode closed the Croma window as idle, i.e. the watch was no longer registered.
These tests pin the watcher behaviour (no store is opened; drivers are mocks):
1. a slow page / renderer timeout (Croma's page took 33 s to load in a read-only probe) does not end the watch,
2. a watch that ends without a sign-in (window closed, or time up) says so, and a dead window is not left on the engine,
3. a superseded watcher (the person pressed Sign in again) never unregisters the new watcher or clears its flag,
4. the store's sign-in server error comes with a clear next step (try again in the same window).
"""
import sys
import threading
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parent / "automation"))

from selenium.common.exceptions import NoSuchWindowException, TimeoutException  # noqa: E402

import account_setup as a  # noqa: E402
from test_account_setup import TempFiles  # noqa: E402

ORDERS = "https://www.croma.com/my-account/orders"
# Croma's signed-out orders page (read-only probe, 28 Dec 2026): the login panel over "My AccountMy Orders".
SIGNED_OUT = (ORDERS, "My AccountMy Orders No order history available Login OR Create Account "
                      "Please enter your Email ID or Phone number Keep me signed in", True, False)
SIGNED_IN = (ORDERS, "My AccountMy Orders No order history available", False, False)
SERVER_ERROR = (ORDERS, "Login OR Create Account\nSomething went wrong please try again after sometime\nContinue",
                True, False)


class WatchTests(TempFiles):
    def setUp(self):
        super().setUp()
        a._watchers.clear()

    def tearDown(self):
        a._watchers.clear()
        super().tearDown()

    def engine(self):
        e = MagicMock()
        e.state = {"status": "idle"}
        e.driver = None
        e.bulk = None

        def launch(account, initial_url=None):
            d = MagicMock(name=f"driver{e.launch_browser.call_count}")
            e.driver, e.driver_account = d, account
            return d

        e.launch_browser.side_effect = launch
        return e

    def run_watch(self, engine, pages, store="croma", **kw):
        """open_signin with _read_page answering from `pages` (an exception item is raised); waits for the watcher."""
        it = iter(pages)

        def read(driver):
            item = next(it, NoSuchWindowException("no such window: target window already closed"))
            if isinstance(item, BaseException):
                raise item
            return item

        with patch("unified_automation.get_engine", return_value=engine), patch.object(a.time, "sleep"), \
                patch.object(a, "_read_page", side_effect=read), patch.object(a, "read_addresses", return_value={}):
            a.open_signin(store, 1, **kw)
            t = a._watchers.get(f"{store}:1")
            t and t.join(5)
            self.assertFalse(t and t.is_alive(), "watcher did not finish")

    def logged(self, engine):
        return [str(c.args[0]) for c in engine.log.call_args_list]

    # 1 ---------------------------------------------------------------------------------------------------------
    def test_renderer_timeout_while_reading_does_not_end_the_watch(self):
        engine = self.engine()
        self.run_watch(engine, [SIGNED_OUT, TimeoutException("timeout: Timed out receiving message from renderer: 44.9"),
                                SIGNED_IN])
        self.assertTrue(a.signin_state("croma", 1).get("signed_in"), self.logged(engine))
        self.assertTrue(any("is signed in; the session is saved" in m for m in self.logged(engine)))

    def test_hung_command_read_timeout_does_not_end_the_watch(self):
        engine = self.engine()
        self.run_watch(engine, [SIGNED_OUT, RuntimeError("HTTPConnectionPool(host='localhost', port=50123): Max retries "
                                                         "exceeded (Caused by ReadTimeoutError: Read timed out. (read timeout=60))"),
                                SIGNED_IN])
        self.assertTrue(a.signin_state("croma", 1).get("signed_in"), self.logged(engine))

    def test_slow_account_page_reload_does_not_end_the_watch(self):
        engine = self.engine()
        home = ("https://www.croma.com/", "Top deals", False, False)  # after the sign-in Croma may land on its home page
        loads = iter([TimeoutException("timeout: Timed out receiving message from renderer: 45.0")])

        def get(url):
            item = next(loads, None)
            if item is not None:
                raise item

        engine.launch_browser.side_effect = None
        driver = MagicMock()
        driver.get.side_effect = get
        engine.launch_browser.return_value = driver
        self.run_watch(engine, [home, SIGNED_IN])
        self.assertTrue(a.signin_state("croma", 1).get("signed_in"), self.logged(engine))

    # 2 ---------------------------------------------------------------------------------------------------------
    def test_closed_window_is_reported_and_released(self):
        engine = self.engine()
        self.run_watch(engine, [SIGNED_OUT, NoSuchWindowException("no such window: target window already closed")])
        state = a.signin_state("croma", 1)
        self.assertFalse(state.get("signed_in"))
        self.assertFalse(state.get("watching"))
        said = [m for m in self.logged(engine) if "closed before" in m]
        self.assertEqual(len(said), 1, self.logged(engine))
        self.assertIn("Croma profile 1", said[0])
        self.assertIn("not saved", said[0])
        self.assertIsNone(engine.driver)  # light mode must not count (or later 'close') a window that is gone
        self.assertNotIn("croma:1", a._watchers)

    def test_time_up_is_reported(self):
        engine = self.engine()
        self.run_watch(engine, [SIGNED_OUT, SIGNED_OUT], watch_minutes=0)
        said = [m for m in self.logged(engine) if "stopped watching" in m]
        self.assertEqual(len(said), 1, self.logged(engine))
        self.assertIn("not seen", said[0])
        self.assertFalse(a.signin_state("croma", 1).get("watching"))

    # 3 ---------------------------------------------------------------------------------------------------------
    def test_superseded_watcher_keeps_the_new_watch_registered(self):
        engine = self.engine()
        release_old, stop_new = threading.Event(), threading.Event()
        drivers = []

        def launch(account, initial_url=None):
            d = MagicMock(name=f"driver{len(drivers) + 1}")
            drivers.append(d)
            engine.driver, engine.driver_account = d, account
            return d

        engine.launch_browser.side_effect = launch

        def read(driver):
            if driver is drivers[0]:
                release_old.wait(5)  # the old watcher is still polling its (quit) window when the new one starts
                raise RuntimeError("HTTPConnectionPool(host='localhost', port=1): Max retries exceeded "
                                   "(Caused by NewConnectionError: [WinError 10061] connection refused)")
            if stop_new.is_set():
                raise NoSuchWindowException("no such window")
            stop_new.wait(0.01)
            return SIGNED_OUT

        with patch("unified_automation.get_engine", return_value=engine), \
                patch.object(a.time, "sleep", side_effect=lambda s: None), \
                patch.object(a, "_read_page", side_effect=read):
            a.open_signin("croma", 1)
            old = a._watchers["croma:1"]
            a.open_signin("croma", 1)  # the person pressed Sign in again
            new = a._watchers["croma:1"]
            self.assertIsNot(old, new)
            release_old.set()
            old.join(5)
            self.assertFalse(old.is_alive())
            self.assertIs(a._watchers.get("croma:1"), new, "the old watcher unregistered the new watch")
            self.assertTrue(a.signin_state("croma", 1).get("watching"), "the old watcher cleared the new watch's flag")
            self.assertFalse(any("closed before" in m for m in self.logged(engine)),
                             "a replaced window is not 'closed by the person'")
            self.assertIs(engine.driver, drivers[1])  # the new window stays on the engine
            stop_new.set()
            new.join(5)
        self.assertNotIn("croma:1", a._watchers)
        self.assertFalse(a.signin_state("croma", 1).get("watching"))

    # 4 ---------------------------------------------------------------------------------------------------------
    def test_store_sign_in_server_error_gets_a_next_step(self):
        engine = self.engine()
        self.run_watch(engine, [SERVER_ERROR, SERVER_ERROR, SIGNED_IN])
        said = [m for m in self.logged(engine) if "Croma says" in m]
        self.assertEqual(len(said), 1, self.logged(engine))
        self.assertIn("Something went wrong please try again after sometime", said[0])
        self.assertIn("same window", said[0])  # the person reopened the window twice; that does not help
        self.assertTrue(a.signin_state("croma", 1).get("signed_in"))

    def test_wrong_otp_wording_is_unchanged(self):
        engine = self.engine()
        self.run_watch(engine, [(ORDERS, "Enter OTP\nOTP entered is incorrect\nResend", True, False), SIGNED_IN])
        said = [m for m in self.logged(engine) if "Croma says" in m]
        self.assertEqual(said, ["Setup: Croma profile 1: Croma says: 'OTP entered is incorrect'"])

    def test_window_gone_classifier(self):
        for gone in (NoSuchWindowException("no such window: target window already closed"),
                     RuntimeError("invalid session id"), RuntimeError("chrome not reachable"),
                     RuntimeError("disconnected: not connected to DevTools"),
                     RuntimeError("HTTPConnectionPool(host='localhost', port=1): Max retries exceeded (Caused by "
                                  "NewConnectionError: Failed to establish a new connection: [Errno 61] Connection refused)")):
            self.assertTrue(a.window_gone(gone), gone)
        for transient in (TimeoutException("timeout: Timed out receiving message from renderer: 44.9"),
                          RuntimeError("HTTPConnectionPool(host='localhost', port=1): Max retries exceeded (Caused by "
                                       "ReadTimeoutError: Read timed out. (read timeout=60))"),
                          RuntimeError("unknown error: cannot determine loading status")):
            self.assertFalse(a.window_gone(transient), transient)


if __name__ == "__main__":
    unittest.main()
