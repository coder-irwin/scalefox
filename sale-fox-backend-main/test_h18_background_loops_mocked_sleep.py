"""28 Dec 2026 (release check run 6, Windows backend shard 6 ran out of memory 4 runs in a row): tests replace
time.sleep with a Mock (`mock.patch.object(ua.time, "sleep")` patches the one shared time module). The per-store queue
runner threads and the activity-log maintenance thread paused with time.sleep, so during such a test they looped
without pause and the Mock recorded every call: the test process reached 13.5 GB in about 2 minutes on the Windows
runner (faulthandler dump: many `queue-<store>` threads in mock.__call__). Both loops now pause on a threading.Event, so a
mocked time.sleep never reaches them. Local only: a throwaway Flask app, nothing contacted."""
import os, sys, threading, unittest
from pathlib import Path
from unittest import mock
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE)); sys.path.insert(0, str(HERE / "automation"))
import tests_support  # noqa: F401,E402


def _sleep_spy():
    """A Mock for time.sleep that records which thread called it."""
    callers = []

    def record(*_a, **_k):
        callers.append(threading.current_thread().name)
    return mock.Mock(side_effect=record), callers


def _stop_queue_runner(thread: threading.Thread, timeout: float = 10.0) -> None:
    """End a real queue runner thread this test started. 29 Dec 2026 (v1.0.4 release run, Linux unit shard 1:
    test_multi_user_queue `[] != ['Q-...']`): the runner loops forever (daemon), so it outlived this test and, once a
    later test in the same process set SALEFOX_MULTI_USER=1, popped and started that test's queued Buy between its
    enqueue and its GET (reproduced: the leaked runner emptied a queue within one 3 s pause). Which tests share a
    process depends on the size-balanced shard split, so the failure came and went. The runner asks
    run_queue.enabled() after every pause; raising SystemExit there, in that thread only, ends it (the loop catches
    Exception, not SystemExit)."""
    import run_queue
    real = run_queue.enabled

    def enabled_or_stop():
        if threading.current_thread() is thread:
            raise SystemExit
        return real()
    with mock.patch.object(run_queue, "enabled", enabled_or_stop):
        thread.join(timeout)
    if thread.is_alive():
        raise AssertionError(f"queue runner thread {thread.name} did not stop within {timeout}s")


class QueueRunnerIgnoresMockedSleepTests(unittest.TestCase):
    def test_queue_runner_thread_never_calls_time_sleep(self):
        import flask
        import unified_automation as ua
        app = flask.Flask("h18_queue_loop")
        env = {k: v for k, v in os.environ.items() if k != "SALEFOX_NO_QUEUE_THREAD"}
        before = {t.ident for t in threading.enumerate()}
        with mock.patch.dict(os.environ, env, clear=True):
            ua.attach_flask_automation_routes(app, "flipkart")
        started = [t for t in threading.enumerate() if t.ident not in before and t.name == "queue-flipkart"]
        self.assertEqual(len(started), 1, "the store's queue runner thread should start")
        self.addCleanup(_stop_queue_runner, started[0])  # never leak it into later tests of this process
        spy, callers = _sleep_spy()
        with mock.patch.object(ua.time, "sleep", spy):
            threading.Event().wait(1.0)  # real wall-clock wait while time.sleep is the Mock
        self.assertNotIn("queue-flipkart", callers,
                         f"queue runner called the mocked time.sleep {callers.count('queue-flipkart')} times in 1 s")
        self.assertTrue(started[0].is_alive())


class ActivityMaintenanceIgnoresMockedSleepTests(unittest.TestCase):
    def test_maintenance_loop_pauses_on_an_event(self):
        import activity_log as al
        ticks = []

        def watch_once():
            ticks.append(1)
            if len(ticks) >= 3:
                raise SystemExit  # ends this test's loop thread quietly
        spy, callers = _sleep_spy()
        with mock.patch.object(al, "_state", {**al._state, "maint_started": False}), \
                mock.patch.object(al, "cleanup"), mock.patch.object(al, "watch_signin_once", watch_once), \
                mock.patch.object(al.time, "sleep", spy):
            self.assertTrue(al.start_maintenance(signin_every_s=0.05))
            for _ in range(100):
                if len(ticks) >= 3:
                    break
                threading.Event().wait(0.05)
        self.assertGreaterEqual(len(ticks), 3, "the sign-in watch should still run every signin_every_s")
        self.assertNotIn("activity-log-maintenance", callers)


if __name__ == "__main__":
    unittest.main()
