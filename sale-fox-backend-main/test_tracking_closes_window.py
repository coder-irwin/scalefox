"""17 Dec 2026 13:27 (owner): order tracking must close the store window it opened itself."""
import sys, threading, unittest
from pathlib import Path
from unittest import mock
sys.path.insert(0, str(Path(__file__).resolve().parent)); sys.path.insert(0, str(Path(__file__).resolve().parent / "automation"))
import tests_support  # noqa: F401,E402


class FakeEngine:
    def __init__(self, open_before):
        self.lock = threading.Lock(); self.state = {"status": "idle"}
        self.driver = mock.Mock(current_url="https://www.flipkart.com/account/orders") if open_before else None
        self.driver_account = 1 if open_before else None

    def driver_is_alive(self):
        return self.driver is not None

    def launch_browser(self, account, initial_url=None, background=False):
        if self.driver is None:
            self.driver = mock.Mock(current_url=initial_url); self.driver_account = account
        return self.driver


class TrackingWindow(unittest.TestCase):
    def _run(self, engine):
        import order_tracking
        with mock.patch("unified_automation.get_engine", return_value=engine), \
             mock.patch.object(order_tracking, "read_cards", return_value={"OD1": "Delivered"}):
            return order_tracking._default_cards("Flipkart", 1)

    def test_window_opened_by_tracking_is_closed(self):
        e = FakeEngine(open_before=False)
        self.assertEqual(self._run(e), {"OD1": "Delivered"})
        self.assertIsNone(e.driver)

    def test_window_that_was_already_open_is_left(self):
        e = FakeEngine(open_before=True); d = e.driver
        self._run(e)
        self.assertIs(e.driver, d); d.quit.assert_not_called()


if __name__ == "__main__":
    unittest.main()
