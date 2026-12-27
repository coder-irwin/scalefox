"""17 Dec 2026 13:57: the 3 / 30-min checks after an order must survive an app restart."""
import os, sys, tempfile, time, unittest
from pathlib import Path
from unittest import mock
sys.path.insert(0, str(Path(__file__).resolve().parent)); sys.path.insert(0, str(Path(__file__).resolve().parent / "automation"))
import tests_support  # noqa: F401,E402


class PendingResume(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.env = mock.patch.dict(os.environ, {"ORDER_TRACKING_FILE": str(Path(self.dir) / "tracking.json"),
                                                "ORDER_TRACKING_AFTER_ORDER": "1"})
        self.env.start()

    def tearDown(self):
        self.env.stop()

    def test_checks_are_written_and_cleared_after_running(self):
        import order_tracking as ot
        with mock.patch.object(ot, "refresh", return_value={"status": "done"}) as rf, \
             mock.patch("order_log.read_orders", return_value=[{"order_id": "OD1", "store": "Flipkart"}]), \
             mock.patch("unified_automation.get_engine", side_effect=KeyError("no engine in this test")):
            # 24 Dec 2026: no real engine here, so a Flipkart engine left 'running' by an earlier test cannot make the
            # check wait 60 s for the store to be free
            t = ot.check_later(["OD1"], delays=(0, 3600))
            end = time.time() + 20  # 18 Dec 2026: 0.6 s, then 5 s, failed under 4-way parallel test load (20:31); wait for the 0-s check
            while time.time() < end and (len(ot._pending_load()) != 1 or not rf.called):
                time.sleep(0.1)
            left = ot._pending_load()
        self.assertEqual(len(left), 1)  # the 0-s check ran and was removed; the 1-hour one is still pending
        self.assertEqual(left[0]["ids"], ["OD1"])
        rf.assert_called_once()

    def test_resume_reschedules_and_runs_overdue_now(self):
        import order_tracking as ot
        ot._pending_save([{"ids": ["407-1"], "due": time.time() - 30}, {"ids": ["OD2"], "due": time.time() + 900}])
        with mock.patch.object(ot, "check_later") as cl:
            self.assertEqual(ot.resume_pending(), 2)
        delays = sorted(c.kwargs["delays"][0] for c in cl.call_args_list)
        self.assertEqual(delays[0], 0)
        self.assertTrue(880 <= delays[1] <= 900)


if __name__ == "__main__":
    unittest.main()
