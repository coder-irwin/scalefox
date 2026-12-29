"""28 Dec 2026 (public app, step-15 fix): never attach to a Chrome that is not this app's own profile.

In the step-15 end-to-end test a copy of the app (its own data root) attached to the owner's LIVE Reliance Chrome on
DevTools port 9401 and ran searches in it, because every copy used the same fixed ports. Now:
  - the port base is derived from the data root (two installs / instances never share ports; env override kept),
  - a DevTools port is used only when the Chrome holding THIS profile folder was started with exactly that port
    (chrome_session.owns_port / attach_to_profile); anything else is refused and our own window takes a free port,
  - every session that ends quits its chromedriver (no leaked chromedriver processes).
Mocks only (this module is a smoke test: the updater's self-test runs it, so it must not start Chrome or touch the
network). The real check with a headless Chrome lives in test_chrome_ownership_real.py (normal suite, not smoke)."""
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE / "automation"))
sys.path.insert(0, str(HERE / "scrapers/brand_scrapers/reliance"))
import tests_support  # noqa: F401,E402
import chrome_session  # noqa: E402

SMOKE = True
LEGACY = [(9400, 9899), (12001, 14600)]  # the fixed ranges every older copy (and the owner's live app) uses
MAC = mock.patch.object(chrome_session.oscompat, "is_windows", return_value=False)
WIN = mock.patch.object(chrome_session.oscompat, "is_windows", return_value=True)


def chrome_cmdline(*args) -> str:
    """A Chrome command line as the process list shows it. Windows (Win32_Process.CommandLine) quotes every argument
    that has a space - a profile under C:\\Users\\First Last\\ is "--user-data-dir=C:\\Users\\First Last\\..." -
    macOS / Linux (ps, /proc) do not quote. 29 Dec: this test built an UNQUOTED Windows line, so on the client's laptop
    (user name with a space) the updater's self-test failed and refused every update (v1.0.3 -> v1.0.6)."""
    parts = ["Google Chrome", *[str(a) for a in args]]
    return subprocess.list2cmdline(parts) if chrome_session.oscompat.is_windows() else " ".join(parts)


def in_legacy(port: int) -> bool:
    return any(lo <= port <= hi for lo, hi in LEGACY)


class FakeService:
    def __init__(self):
        self.stopped = 0

    def stop(self):
        self.stopped += 1


class FakeDriver:
    def __init__(self, handles=("ours", "theirs"), quit_error=None):
        self.window_handles = list(handles)
        self.closed = 0
        self.quits = 0
        self.quit_error = quit_error
        self.service = FakeService()
        self.switch_to = mock.Mock()

    def close(self):
        self.closed += 1

    def quit(self):
        self.quits += 1
        if self.quit_error:
            raise self.quit_error


# ---------------------------------------------------------------- ports per data root
class PortBaseTests(unittest.TestCase):
    def test_two_data_roots_get_different_ports(self):
        a = chrome_session.port_base(env={}, root="/Users/someone/ScalefoxData")
        b = chrome_session.port_base(env={}, root="/Users/example/ScalefoxData")
        self.assertNotEqual(a, b)
        self.assertNotEqual(a, chrome_session.port_base(env={}, root="/tmp/scalefox-test-copy/data"))
        self.assertEqual(a, chrome_session.port_base(env={}, root="/Users/someone/ScalefoxData"))  # stable

    def test_env_override_wins(self):
        self.assertEqual(chrome_session.port_base(env={"AUTOMATION_DEVTOOLS_BASE_PORT": "9400"}, root="/x"), 9400)
        self.assertEqual(chrome_session.port_base(env={"AUTOMATION_DEVTOOLS_BASE_PORT": " "}, root="/x"),
                         chrome_session.port_base(env={}, root="/x"))

    def test_every_derived_port_stays_out_of_the_legacy_ranges_and_the_ephemeral_range(self):
        stores = ["amazon", "flipkart", "jiomart", "croma", "reliance-digital", "apple", "samsung", "vivo", "oppo",
                  "xiaomi"]
        for slot in range(chrome_session.PORT_BLOCK_COUNT):
            base = chrome_session.PORT_BLOCK_FIRST + slot * chrome_session.PORT_BLOCK_STEP
            with mock.patch.object(chrome_session, "BASE_PORT", base):
                ports = [chrome_session.debug_port(s, a) for s in stores for a in range(1, 41)]
                ports += [base + chrome_session.MAILBOX_PORT_OFFSET + n for n in range(100)]
            self.assertFalse([p for p in ports if in_legacy(p)], base)
            self.assertLess(max(ports), 32768)  # below Linux / macOS / Windows ephemeral ranges

    def test_this_process_uses_its_data_root_block(self):
        if os.environ.get("AUTOMATION_DEVTOOLS_BASE_PORT"):
            self.skipTest("override set")
        self.assertEqual(chrome_session.BASE_PORT, chrome_session.port_base())
        self.assertFalse(in_legacy(chrome_session.debug_port("reliance-digital", 1)))

    def test_mailbox_ports_follow_the_block(self):
        import otp_mailbox
        self.assertEqual(otp_mailbox.MAILBOX_BASE_PORT, chrome_session.BASE_PORT + chrome_session.MAILBOX_PORT_OFFSET)


# ---------------------------------------------------------------- ownership (command line of the profile's Chrome)
PROFILE = "/data/root one/chrome-profiles/reliance-digital/account_1"


class OwnershipTests(unittest.TestCase):
    def cmd(self, profile=PROFILE, port=15401):
        return (f"/Applications/Google Chrome.app/Contents/MacOS/Google Chrome --user-data-dir={profile} "
                f"--use-mock-keychain --password-store=basic --remote-debugging-port={port} --headless=new about:blank")

    def test_windows_user_folder_with_a_space(self):
        """29 Dec, client's laptop: Windows user name with a space. Chrome's command line there quotes the profile
        path; the app must still recognise its own Chrome and its port (and never account_10 for account_1)."""
        prof = r"C:\Users\First Last\AppData\Local\ScalefoxData\chrome-profiles\reliance-digital\account_1"
        with WIN, mock.patch.object(chrome_session, "_profile_keys", side_effect=lambda p: {str(p)}):
            cmd = chrome_cmdline(f"--user-data-dir={prof}", "--remote-debugging-port=15777", "about:blank")
            self.assertIn('"--user-data-dir=C:\\Users\\First Last\\', cmd)  # quoted, as Windows shows it
            self.assertTrue(chrome_session.cmdline_user_data_dir_is(cmd, prof))
            self.assertEqual(chrome_session.cmdline_devtools_port(cmd), 15777)
            self.assertFalse(chrome_session.cmdline_user_data_dir_is(cmd, prof + "0"))
            self.assertTrue(chrome_session.cmdline_user_data_dir_is(cmd, prof.upper()))  # Windows paths: any case

    def test_command_line_parsing(self):
        with MAC:
            self.assertTrue(chrome_session.cmdline_user_data_dir_is(self.cmd(), PROFILE))
            self.assertFalse(chrome_session.cmdline_user_data_dir_is(self.cmd(PROFILE + "0"), PROFILE))  # account_10
            self.assertFalse(chrome_session.cmdline_user_data_dir_is(self.cmd(), PROFILE + "0"))
            self.assertEqual(chrome_session.cmdline_devtools_port(self.cmd(port=15999)), 15999)
            self.assertIsNone(chrome_session.cmdline_devtools_port("chrome --user-data-dir=/x"))

    def owns(self, port, cmd, alive=True, pid=612):
        with MAC, mock.patch.object(chrome_session, "profile_owner_pid", return_value=pid), \
                mock.patch.object(chrome_session, "process_cmdline", return_value=cmd), \
                mock.patch.object(chrome_session, "devtools_alive", return_value=alive) as probe:
            return chrome_session.owns_port(port, PROFILE), probe

    def test_own_chrome_is_accepted(self):
        ok, probe = self.owns(15401, self.cmd())
        self.assertTrue(ok)
        probe.assert_called_once_with(15401)

    def test_foreign_chrome_on_the_port_is_refused_without_any_request_to_it(self):
        # our profile's Chrome is not running at all (the owner's live window answers on the port)
        ok, probe = self.owns(9401, "", pid=None)
        self.assertFalse(ok)
        probe.assert_not_called()
        # our profile's Chrome runs, but on another port: the Chrome on 9401 is someone else's
        ok, probe = self.owns(9401, self.cmd(port=15401))
        self.assertFalse(ok)
        probe.assert_not_called()
        # the lock holder was started on another folder
        ok, probe = self.owns(15401, self.cmd(profile="/Users/user/live/chrome-profiles/reliance-digital/account_1"))
        self.assertFalse(ok)
        probe.assert_not_called()

    def test_attach_refuses_a_foreign_chrome(self):
        with MAC, mock.patch.object(chrome_session, "profile_owner_pid", return_value=None), \
                mock.patch.object(chrome_session, "devtools_alive", side_effect=AssertionError("no request")), \
                mock.patch.object(chrome_session, "port_free", return_value=False), \
                mock.patch("selenium.webdriver.Chrome", side_effect=AssertionError("must not attach")) as chrome:
            with self.assertRaises(chrome_session.NotOurChrome) as cm:
                chrome_session.attach_to_profile(PROFILE, 9401)
        chrome.assert_not_called()
        self.assertIn("port 9401 is used by another Chrome; not ours", str(cm.exception))

    def test_attach_accepts_our_own_chrome(self):
        with MAC, mock.patch.object(chrome_session, "profile_owner_pid", return_value=612), \
                mock.patch.object(chrome_session, "process_cmdline", return_value=self.cmd()), \
                mock.patch.object(chrome_session, "devtools_alive", return_value=True), \
                mock.patch("selenium.webdriver.Chrome", return_value="driver") as chrome:
            self.assertEqual(chrome_session.attach_to_profile(PROFILE), "driver")
        self.assertEqual(chrome.call_args.kwargs["options"].debugger_address, "127.0.0.1:15401")

    def test_launch_port_never_reuses_a_busy_port(self):
        with mock.patch.object(chrome_session, "port_free", return_value=True):
            self.assertEqual(chrome_session.launch_port(15401), 15401)
        logged = []
        with mock.patch.object(chrome_session, "port_free", return_value=False), \
                mock.patch.object(chrome_session, "free_port", return_value=55001):
            self.assertEqual(chrome_session.launch_port(9401, log=logged.append), 55001)
        self.assertIn("9401", logged[0])


# ---------------------------------------------------------------- engine launch_browser (webdriver mocked)
class LaunchBrowserTests(unittest.TestCase):
    def setUp(self):
        import unified_automation as ua
        self.ua = ua
        # a space in the path, like a Windows user folder "C:\\Users\\First Last" (the client's laptop, 29 Dec)
        self.root = Path(tempfile.mkdtemp(prefix="salefox profiles_"))
        self.addCleanup(shutil.rmtree, self.root, True)
        env = mock.patch.dict(os.environ, {"AUTOMATION_PROFILE_ROOT": str(self.root),
                                           "AUTOMATION_BROWSER_MODE": "background", "AUTOMATION_WINDOW_POSITION": ""})
        env.start()
        self.addCleanup(env.stop)
        self.engine = ua.AutomationEngine("Reliance Digital", "https://www.reliancedigital.in/", "reliance_profiles")
        self.engine.start_screen_capture = mock.Mock()
        self.engine.ensure_usable_window = mock.Mock()

    def launch(self, **patches):
        driver = mock.MagicMock(window_handles=["w"])
        ctx = [mock.patch.object(chrome_session, k, **v) for k, v in patches.items()]
        ctx += [mock.patch.object(chrome_session, "harden_driver", return_value={"command_timeout": 60}),
                mock.patch.object(chrome_session, "launch_options_binary", return_value=None),
                mock.patch.object(self.ua.review_guard, "install"),
                mock.patch.object(self.ua.webdriver, "Chrome", return_value=driver)]
        for c in ctx:
            c.start()
        try:
            self.engine.launch_browser(1, "data:,")
            return self.ua.webdriver.Chrome.call_args_list
        finally:
            for c in reversed(ctx):
                c.stop()

    def test_foreign_chrome_on_the_profile_port_is_never_attached(self):
        preferred = chrome_session.debug_port("reliance-digital", 1)
        calls = self.launch(profile_owner_pid={"return_value": None},  # our profile is not open anywhere
                            devtools_alive={"side_effect": AssertionError("no request to a foreign port")},
                            port_free={"side_effect": lambda p: p != preferred},  # someone else listens there
                            free_port={"return_value": 55002})
        self.assertEqual(len(calls), 1)
        opts = calls[0].kwargs["options"]
        self.assertFalse(opts.debugger_address)  # a NEW Chrome of our own, not an attach
        self.assertIn("--remote-debugging-port=55002", opts.arguments)

    def test_our_own_window_is_re_attached(self):
        profile = (self.root / "reliance-digital" / "account_1")
        profile.mkdir(parents=True)
        cmd = chrome_cmdline(f"--user-data-dir={profile.resolve()}", "--remote-debugging-port=15777")
        calls = self.launch(profile_owner_pid={"return_value": 612}, process_cmdline={"return_value": cmd},
                            devtools_alive={"return_value": True}, has_pages={"return_value": True})
        self.assertEqual(calls[0].kwargs["options"].debugger_address, "127.0.0.1:15777")


# ---------------------------------------------------------------- every ended session quits its chromedriver
class DriverQuitTests(unittest.TestCase):
    def test_end_session_closes_our_tab_then_quits(self):
        d = FakeDriver()
        chrome_session.end_session(d, close_tab=True)
        self.assertEqual((d.closed, d.quits, d.service.stopped), (1, 1, 0))

    def test_end_session_keeps_the_last_tab_and_stops_the_service_when_quit_fails(self):
        d = FakeDriver(handles=["only"], quit_error=RuntimeError("chrome not reachable"))
        chrome_session.end_session(d, close_tab=True)
        self.assertEqual((d.closed, d.quits, d.service.stopped), (0, 1, 1))
        chrome_session.end_session(None)  # never raises

    def test_dead_engine_session_stops_its_chromedriver(self):
        import unified_automation as ua
        engine = ua.AutomationEngine("Croma", "https://www.croma.com/", "croma_profiles")
        class Dead:
            service = FakeService()

            @property
            def current_url(self):
                raise RuntimeError("invalid session id")
        dead = Dead()
        engine.driver = dead
        self.assertFalse(engine.driver_is_alive())
        self.assertEqual(dead.service.stopped, 1)
        self.assertIsNone(engine.driver)

    def test_price_breakdown_tab_quits_its_session(self):
        import price_breakdown
        d = FakeDriver()
        price_breakdown.close_profile_tab(d)
        self.assertEqual((d.closed, d.quits), (1, 1))
        d = FakeDriver(handles=["only"])
        d.get = mock.Mock()
        price_breakdown.close_profile_tab(d)
        d.get.assert_called_once_with("about:blank")
        self.assertEqual((d.closed, d.quits), (0, 1))

    def test_reliance_browser_post_quits_and_refuses_foreign(self):
        import reliance_scraper as rs
        s = rs.RelianceScraper()
        with mock.patch.object(chrome_session, "own_devtools_port", return_value=None), \
                mock.patch("selenium.webdriver.Chrome", side_effect=AssertionError("must not attach")):
            self.assertIsNone(s._browser_post_json("/api", {}))
        d = FakeDriver()
        d.set_page_load_timeout = d.set_script_timeout = d.get = lambda *_: None
        d.execute_async_script = lambda *a: {"ok": 1}
        with mock.patch.object(chrome_session, "own_devtools_port", return_value=15401), \
                mock.patch.object(chrome_session, "attach_to_profile", return_value=d):
            self.assertEqual(s._browser_post_json("/api", {}), {"ok": 1})
        self.assertEqual((d.closed, d.quits), (1, 1))

    def test_reliance_search_starts_its_own_chrome_when_the_port_is_foreign(self):
        import reliance_scraper as rs
        home = Path(tempfile.mkdtemp(prefix="salefox_home_"))
        self.addCleanup(shutil.rmtree, home, True)
        (home / "chrome-profiles" / "reliance-digital" / "account_1").mkdir(parents=True)
        preferred = chrome_session.debug_port("reliance-digital", 1)
        env = {k: v for k, v in os.environ.items() if k not in ("AUTOMATION_PROFILE_ROOT", "SCALEFOX_DATA_DIR")}
        with mock.patch.dict(os.environ, {**env, "SALEFOX_DATA_DIR": str(home)}, clear=True), \
                mock.patch.object(chrome_session, "profile_owner_pid", return_value=None), \
                mock.patch.object(chrome_session, "devtools_alive", side_effect=AssertionError("no foreign request")), \
                mock.patch.object(chrome_session, "port_free", side_effect=lambda p: p != preferred), \
                mock.patch.object(chrome_session, "free_port", return_value=55003), \
                mock.patch("subprocess.Popen") as popen, mock.patch.object(rs.time, "sleep"), \
                mock.patch("selenium.webdriver.Chrome", side_effect=AssertionError("must not attach")) as chrome:
            self.assertEqual(rs.RelianceScraper().scrape_via_checkout_browser("vivo"), [])
        self.assertIn("--remote-debugging-port=55003", popen.call_args.args[0])
        chrome.assert_not_called()  # our window never proved itself ours (mocked): nothing attached

    def test_mailbox_otp_read_quits_its_session(self):
        import otp_mailbox
        from datetime import datetime
        d = FakeDriver()
        with mock.patch.object(otp_mailbox, "_driver", return_value=d), \
                mock.patch.object(otp_mailbox, "_read_code", side_effect=RuntimeError("not logged in")):
            with self.assertRaises(RuntimeError):
                otp_mailbox.fetch_code("someone@rediffmail.com", datetime.now())
        self.assertEqual(d.quits, 1)

    def test_mailbox_attach_refuses_a_foreign_chrome(self):
        import otp_mailbox
        with mock.patch.object(chrome_session, "profile_owner_pid", return_value=None), \
                mock.patch.object(otp_mailbox, "page_targets", side_effect=AssertionError("no request")), \
                mock.patch("selenium.webdriver.Chrome", side_effect=AssertionError("must not attach")):
            self.assertIsNone(otp_mailbox.attach("someone@rediffmail.com"))


if __name__ == "__main__":
    unittest.main()
