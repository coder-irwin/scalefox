"""28 Dec 2026 (public app): the real-Chrome half of test_chrome_ownership (split off so it is NOT a smoke test).

A headless Chrome this test starts itself, on a temp profile and a port it picks (never one of the legacy ranges
9400-9899 / 12001-14600). Runs in the normal suite (CI); the updater's self-test only runs smoke modules, so an
update never launches Chrome or makes Google traffic. Do not add a smoke marker to this module."""
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE / "automation"))
import tests_support  # noqa: F401,E402
import chrome_session  # noqa: E402

LEGACY = [(9400, 9899), (12001, 14600)]  # the fixed ranges every older copy (and the owner's live app) uses


def in_legacy(port: int) -> bool:
    return any(lo <= port <= hi for lo, hi in LEGACY)


# ---------------------------------------------------------------- real headless Chrome started by this test
@unittest.skipUnless(Path(chrome_session.CHROME_BINARY).is_file(), "Google Chrome not installed")
class RealChromeOwnershipTests(unittest.TestCase):
    """A headless Chrome on a temp profile and a port this test picked (checked against the legacy ranges)."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp(prefix="salefox_own_"))
        cls.profile = cls.tmp / "chrome-profiles" / "reliance-digital" / "account_1"
        cls.other = cls.tmp / "chrome-profiles" / "reliance-digital" / "account_2"
        cls.profile.mkdir(parents=True)
        cls.other.mkdir(parents=True)
        cls.port = chrome_session.free_port()
        assert not in_legacy(cls.port), cls.port
        cls.proc = subprocess.Popen(chrome_session.launch_profile_cmd(cls.profile, cls.port, headless=True,
                                                                      extra=("about:blank",)),
                                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        deadline = time.time() + 30
        while time.time() < deadline and chrome_session.profile_devtools_port(cls.profile) != cls.port:
            time.sleep(0.3)
        while time.time() < deadline and not chrome_session.devtools_alive(cls.port):
            time.sleep(0.3)

    @classmethod
    def tearDownClass(cls):
        cls.proc.terminate()
        try:
            cls.proc.wait(15)
        except subprocess.TimeoutExpired:
            cls.proc.kill()
        shutil.rmtree(cls.tmp, True)

    def test_our_chrome_is_ours_and_the_other_profile_is_refused(self):
        self.assertEqual(chrome_session.profile_devtools_port(self.profile), self.port)
        self.assertTrue(chrome_session.owns_port(self.port, self.profile))
        self.assertEqual(chrome_session.own_devtools_port(self.profile), self.port)
        # for the other profile this Chrome is foreign: refused, and a new window would take another port
        self.assertFalse(chrome_session.owns_port(self.port, self.other))
        self.assertIsNone(chrome_session.own_devtools_port(self.other))
        with mock.patch("selenium.webdriver.Chrome", side_effect=AssertionError("must not attach")):
            with self.assertRaises(chrome_session.NotOurChrome):
                chrome_session.attach_to_profile(self.other, self.port)
        self.assertFalse(chrome_session.port_free(self.port))
        self.assertNotEqual(chrome_session.launch_port(self.port), self.port)

    def test_engine_never_attaches_to_a_foreign_chrome_on_its_port(self):
        import unified_automation as ua
        engine = ua.AutomationEngine("Reliance Digital", "https://www.reliancedigital.in/", "reliance_profiles")
        engine.start_screen_capture = mock.Mock()
        engine.ensure_usable_window = mock.Mock()
        other_root = self.tmp / "other-install"
        # this engine's profile is account_1 of ANOTHER data root; its preferred port is the one our Chrome holds
        with mock.patch.dict(os.environ, {"AUTOMATION_PROFILE_ROOT": str(other_root),
                                          "AUTOMATION_BROWSER_MODE": "background"}), \
                mock.patch.object(chrome_session, "BASE_PORT", self.port - chrome_session.debug_port("reliance-digital", 1)
                                  + chrome_session.BASE_PORT), \
                mock.patch.object(chrome_session, "harden_driver", return_value={"command_timeout": 60}), \
                mock.patch.object(ua.review_guard, "install"), \
                mock.patch.object(ua.webdriver, "Chrome", return_value=mock.MagicMock(window_handles=["w"])) as chrome:
            self.assertEqual(chrome_session.debug_port("reliance-digital", 1), self.port)
            engine.launch_browser(1, "data:,")
        opts = chrome.call_args.kwargs["options"]
        self.assertFalse(opts.debugger_address)
        self.assertNotIn(f"--remote-debugging-port={self.port}", opts.arguments)
        self.assertIsNone(self.proc.poll())  # the foreign Chrome was left alone

    def test_attached_session_quit_stops_chromedriver_and_keeps_chrome(self):
        try:
            driver = chrome_session.attach_to_profile(self.profile, self.port)
        except chrome_session.NotOurChrome:
            raise
        except Exception as exc:  # noqa: BLE001 - no chromedriver available offline
            self.skipTest(f"chromedriver unavailable: {exc}")
        service_proc = driver.service.process
        self.assertIsNone(service_proc.poll())
        driver.switch_to.new_window("tab")
        chrome_session.end_session(driver, close_tab=True)
        for _ in range(50):
            if service_proc.poll() is not None:
                break
            time.sleep(0.1)
        self.assertIsNotNone(service_proc.poll(), "chromedriver must stop")
        self.assertIsNone(self.proc.poll(), "the attached Chrome keeps running")
        self.assertTrue(chrome_session.devtools_alive(self.port))


if __name__ == "__main__":
    unittest.main()
