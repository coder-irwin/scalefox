"""31 Dec 2026 (client v1.0.9, Croma): Account Setup's sign-in window was started by chromedriver, so the store page
read navigator.webdriver = true; Croma's sign-in answered 'Something went wrong please try again after sometime'. The
sign-in window is now a plain Chrome on the profile (the person signs in by hand) with a read-only attach. A real
headless Chrome runs here against a local page (no store contacted, temporary profile folder)."""
import http.server, os, sys, tempfile, threading, time, unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent
sys.path[:0] = [str(ROOT), str(ROOT / "automation")]
import tests_support  # noqa: F401,E402
import account_setup as a  # noqa: E402
import chrome_session  # noqa: E402

PAGE = b"<!doctype html><html><body><h1>Login</h1><input placeholder='Enter your Email ID or phone number'></body></html>"


class _Handler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):  # noqa: N802
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.send_header("Content-Length", str(len(PAGE)))
        self.end_headers()
        self.wfile.write(PAGE)

    def log_message(self, *a, **k):
        pass


class Eng:
    brand = "Croma"

    def __init__(self):
        self.lock = threading.Lock()
        self.driver = None
        self.driver_account = None
        self.captured = 0

    def start_screen_capture(self):
        self.captured += 1


class Switch(unittest.TestCase):
    def test_on_unless_turned_off(self):
        with mock.patch.dict(os.environ, {"SCALEFOX_PLAIN_SIGNIN": "1"}):
            self.assertTrue(a.plain_signin_on())
        for off in ("0", "false", "off", "no"):
            with mock.patch.dict(os.environ, {"SCALEFOX_PLAIN_SIGNIN": off}):
                self.assertFalse(a.plain_signin_on())
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("SCALEFOX_PLAIN_SIGNIN", None)
            self.assertTrue(a.plain_signin_on())

    def test_open_signin_uses_the_plain_window_and_falls_back(self):
        eng = mock.MagicMock()
        eng.driver = None
        plain = mock.MagicMock(name="plain")
        with mock.patch.dict(os.environ, {"SCALEFOX_PLAIN_SIGNIN": "1"}), \
                mock.patch.object(a, "_engine_free", return_value=eng), \
                mock.patch.object(a, "_set_signin"), mock.patch.object(a.threading, "Thread"):
            with mock.patch.object(a, "_open_plain_signin_window", return_value=plain) as op:
                a.open_signin("croma", 1)
                op.assert_called_once()
                eng.launch_browser.assert_not_called()
            with mock.patch.object(a, "_open_plain_signin_window", side_effect=RuntimeError("no chrome")):
                a.open_signin("croma", 1)
                eng.launch_browser.assert_called_once()  # never worse than before
        eng.launch_browser.reset_mock()
        with mock.patch.dict(os.environ, {"SCALEFOX_PLAIN_SIGNIN": "1"}), \
                mock.patch.object(a, "_engine_free", return_value=eng), \
                mock.patch.object(a, "_set_signin"), mock.patch.object(a.threading, "Thread"), \
                mock.patch.object(a, "_open_plain_signin_window") as op:
            a.open_signin("croma", 1, url="https://www.croma.com/my-account/cards")  # a page opened only to look
            op.assert_not_called()
            eng.launch_browser.assert_called_once()


class LiveTab(unittest.TestCase):
    def test_follows_the_tab_chrome_put_in_place_of_the_first(self):
        # seen on GitHub's Windows runner: the tab chromedriver attached to was replaced while the page opened
        from selenium.common.exceptions import NoSuchWindowException
        d = mock.MagicMock()
        state = {"tab": "first"}
        d.window_handles = ["second"]
        d.switch_to.window.side_effect = lambda h: state.update(tab=h)

        def run(js, *a):
            if state["tab"] == "first":
                raise NoSuchWindowException("no such window: target window already closed")
            return "Login page" if "innerText" in js else 1
        d.execute_script.side_effect = run
        d.current_url = "https://www.croma.com/login"
        with mock.patch.object(a.time, "sleep"):
            self.assertTrue(a._live_tab(d, wait_s=1))
        self.assertEqual(state["tab"], "second")
        state["tab"] = "first"
        with mock.patch.object(a.time, "sleep"):
            self.assertEqual(a._read_page(d)[1], "Login page")


@unittest.skipIf(os.environ.get("SKIP_BROWSER_TESTS"), "browser tests disabled")
class PlainWindowReal(unittest.TestCase):
    def test_plain_window_is_not_an_automated_browser_and_quit_closes_it(self):
        srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        root = Path(tempfile.mkdtemp(prefix="plain_signin_profiles_"))
        real_cmd = chrome_session.launch_profile_cmd
        eng = Eng()
        with mock.patch.object(a.app_paths, "profile_root", return_value=root), \
                mock.patch.object(chrome_session, "launch_profile_cmd",
                                  lambda p, port, headless=False, extra=(): real_cmd(p, port, headless=True, extra=extra)):
            d = a._open_plain_signin_window(eng, "croma", 7, f"http://127.0.0.1:{srv.server_address[1]}/login")
            try:
                self.assertIs(eng.driver, d)
                self.assertEqual(eng.driver_account, 7)
                self.assertTrue(getattr(d, "scalefox_plain_signin", False))
                for _ in range(20):
                    # through the app's own reader: it follows the live tab when Chrome replaced the first one (seen on
                    # GitHub's Windows runner: "no such window: target window already closed")
                    if "Login" in a._read_page(d)[1]:
                        break
                    time.sleep(0.25)
                self.assertTrue(a._live_tab(d))
                self.assertFalse(d.execute_script("return navigator.webdriver"))
                profile = root / "croma" / "account_7"
                pid = chrome_session.profile_owner_pid(profile)
                self.assertTrue(pid)
                self.assertNotIn("--enable-automation", chrome_session._ps(pid, "command") or "")
            finally:
                d.quit()
            for _ in range(40):
                if chrome_session.profile_owner_pid(profile) is None:
                    break
                time.sleep(0.25)
            self.assertIsNone(chrome_session.profile_owner_pid(profile))


if __name__ == "__main__":
    unittest.main()
