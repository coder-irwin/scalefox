"""19 Dec 2026 01:10: two stores must never share a Chrome debug port (Mi re-attached to Apple's window), and the app
never drives a Chrome that answers on the port but does not hold the profile's folder."""
import collections, sys, unittest
from pathlib import Path
from unittest import mock
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE)); sys.path.insert(0, str(HERE / "automation"))
import tests_support  # noqa: F401,E402
import chrome_session  # noqa: E402

STORES = ["amazon", "flipkart", "jiomart", "croma", "reliance-digital", "apple", "samsung", "vivo", "oppo", "xiaomi", "mailbox"]


class PortTests(unittest.TestCase):
    def test_no_two_profiles_share_a_port(self):
        seen = collections.defaultdict(list)
        for s in STORES:
            for a in range(1, 41):  # MAX_ACCOUNTS = 40 (accounts.py); the port ranges are sized for 40
                seen[chrome_session.debug_port(s, a)].append(f"{s}:{a}")
        self.assertEqual({p: v for p, v in seen.items() if len(v) > 1}, {})

    def test_existing_stores_keep_their_ports(self):
        self.assertEqual(chrome_session.debug_port("amazon", 1), chrome_session.BASE_PORT + 25 * 10 + 1)
        self.assertEqual(chrome_session.debug_port("flipkart", 3), chrome_session.BASE_PORT + 9 * 10 + 3)
        self.assertEqual(chrome_session.debug_port("apple", 1), chrome_session.BASE_PORT + 38 * 10 + 1)

    def test_never_attaches_to_a_chrome_that_does_not_hold_the_profile(self):
        # 28 Dec 2026: a Chrome answering on the port that does not hold this profile is never attached (nor even asked
        # anything): the engine starts its own window on another, free port (test_chrome_ownership has the details)
        import unified_automation as ua
        engine = ua.AutomationEngine("Xiaomi", "https://www.mi.com/in/", "xiaomi_profiles")
        engine.start_screen_capture = mock.Mock()
        engine.ensure_usable_window = mock.Mock()
        preferred = chrome_session.debug_port("xiaomi", 1)
        with mock.patch.object(chrome_session, "devtools_alive", side_effect=AssertionError("no request")), \
             mock.patch.object(chrome_session, "profile_owner_pid", return_value=None), \
             mock.patch.object(chrome_session, "port_free", side_effect=lambda p: p != preferred), \
             mock.patch.object(chrome_session, "free_port", return_value=55004), \
             mock.patch.object(chrome_session, "harden_driver", return_value={"command_timeout": 60}), \
             mock.patch.object(ua.review_guard, "install"), \
             mock.patch.object(ua.webdriver, "Chrome", return_value=mock.MagicMock(window_handles=["w"])) as chrome:
            engine.launch_browser(1, "data:,")
        opts = chrome.call_args.kwargs["options"]
        self.assertFalse(opts.debugger_address)
        self.assertIn("--remote-debugging-port=55004", opts.arguments)


if __name__ == "__main__":
    unittest.main()
