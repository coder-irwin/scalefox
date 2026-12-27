"""17 Dec 2026: after a run places orders, their store status is read by itself 3 and 30 minutes later; a store with a
checkout running is skipped and tried a minute later. No store is contacted (refresh/sleep mocked)."""
import sys, threading, unittest
from pathlib import Path
from unittest import mock
sys.path.insert(0, str(Path(__file__).resolve().parent)); sys.path.insert(0, str(Path(__file__).resolve().parent / "automation"))
import tests_support  # noqa: F401,E402
import os
os.environ["ORDER_TRACKING_AFTER_ORDER"] = "1"  # this file tests the feature itself (refresh is mocked)
import order_tracking as ot  # noqa: E402

ROWS = [{"store": "Flipkart", "account": 2, "order_id": "OD1"}, {"store": "Amazon", "account": 5, "order_id": "AZ1"}]


class CheckLaterTests(unittest.TestCase):
    def setUp(self):
        # 18 Dec 2026: isolate from other test modules in the same process: they can leave a store engine 'running'
        # (check_later then waits for it) or switch the feature off through the environment
        import unified_automation
        self._env = mock.patch.dict(os.environ, {"ORDER_TRACKING_AFTER_ORDER": "1"}); self._env.start()
        self._eng = mock.patch.object(unified_automation, "get_engine", side_effect=KeyError("isolated")); self._eng.start()

    def tearDown(self):
        self._eng.stop(); self._env.stop()

    def test_checks_only_those_orders_at_each_delay(self):
        calls, sleeps = [], []
        with mock.patch.object(ot.time, "sleep", side_effect=lambda s: sleeps.append(s)), \
                mock.patch("order_log.read_orders", return_value=ROWS + [{"store": "Croma", "order_id": "EC9"}]), \
                mock.patch.object(ot, "refresh", side_effect=lambda orders=None: calls.append([r["order_id"] for r in orders]) or {"checked": len(orders)}):
            t = ot.check_later(["OD1", "AZ1"], delays=(3, 5))
            t.join(20)  # 18 Dec 2026: under parallel test load the worker starts late; 5 s was not enough
        # 18 Dec 2026: time.sleep is patched process-wide; sleeps from other threads (parallel test parts) land here
        # too, so only this check's own delays are compared
        self.assertEqual([s for s in sleeps if s in (3, 5)], [3, 5])
        self.assertEqual(calls, [["OD1", "AZ1"], ["OD1", "AZ1"]])  # the Croma row is not touched

    def test_busy_store_is_retried_a_minute_later(self):
        class Eng:
            lock = threading.Lock(); state = {"status": "running"}
        calls, sleeps = [], []
        eng = Eng()
        def busy_then_free(s):
            sleeps.append(s)
            if s == 60:
                eng.state["status"] = "idle"
        with mock.patch.object(ot.time, "sleep", side_effect=busy_then_free), \
                mock.patch("order_log.read_orders", return_value=ROWS[:1]), \
                mock.patch("unified_automation.get_engine", return_value=eng), \
                mock.patch("unified_automation.ACTIVE_RUN_STATUSES", {"running"}), \
                mock.patch.object(ot, "refresh", side_effect=lambda orders=None: calls.append(1) or {}):
            t = ot.check_later(["OD1"], delays=(1,)); t.join(5)
        self.assertEqual(sleeps, [1, 60]); self.assertEqual(calls, [1])

    def test_nothing_to_check_starts_no_thread(self):
        self.assertIsNone(ot.check_later([]))


if __name__ == "__main__":
    unittest.main()
