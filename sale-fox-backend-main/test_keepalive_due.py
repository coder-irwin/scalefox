"""18 Dec 2026 19:50: deploys restarted the keep-alive's 30-min first wait each time, so no pass ever ran.
The next due time is saved on disk and survives restarts."""
import os, sys, tempfile, unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock
sys.path.insert(0, str(Path(__file__).resolve().parent / "automation"))
import keep_signed_in as k


class KeepAliveDueTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.env = mock.patch.dict(os.environ, {"SALEFOX_KEEPALIVE_DIR": self.dir})
        self.env.start()
        self.now = datetime(2026, 12, 18, 19, 0, 0)

    def tearDown(self):
        self.env.stop()

    def test_first_start_waits_30_min_and_saves_it(self):
        self.assertEqual(k.initial_delay_s(12, now=self.now), 30 * 60)
        self.assertEqual(k._saved_due(), self.now + timedelta(minutes=30))

    def test_restart_keeps_the_saved_due_time(self):
        k.initial_delay_s(12, now=self.now)                                     # 19:00 start -> due 19:30
        delay = k.initial_delay_s(12, now=self.now + timedelta(minutes=17))     # restart 19:17
        self.assertEqual(delay, 13 * 60)                                       # still 19:30, not 19:47
        self.assertEqual(k._saved_due(), self.now + timedelta(minutes=30))

    def test_due_passed_during_restart_runs_5_min_after_start(self):
        k.initial_delay_s(12, now=self.now)
        delay = k.initial_delay_s(12, now=self.now + timedelta(hours=2))
        self.assertEqual(delay, k.MIN_AFTER_START_S)

    def test_after_a_finished_pass_the_next_is_hours_later(self):
        with mock.patch.object(k, "last_run", return_value={"finished_at": "2026-12-18T18:00:00"}):
            self.assertEqual(k.initial_delay_s(12, now=self.now), 11 * 3600)

    def test_never_waits_longer_than_the_interval(self):
        k._save_due(self.now + timedelta(days=5))
        self.assertEqual(k.initial_delay_s(12, now=self.now), 12 * 3600)

    def test_loop_saves_the_next_due_after_a_pass(self):
        import threading
        stop = threading.Event()
        with mock.patch.object(k, "run_once", side_effect=lambda deps: (stop.set(), {"status": "done"})[1]):
            k._loop(stop, 12, 0, lambda: None)          # one pass, then the wait returns at once (stop is set)
        self.assertGreater(k._saved_due(), datetime.now() + timedelta(hours=11, minutes=59))

if __name__ == "__main__":
    unittest.main()
