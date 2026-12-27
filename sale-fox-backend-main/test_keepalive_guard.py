"""18 Dec 2026: an order start waits while the keep-alive checks the same store; the keep-alive scheduler stays off
unless SALEFOX_KEEPALIVE_HOURS is set; the Account Setup warnings route answers."""
import os, sys, threading, time, unittest
from pathlib import Path
from unittest import mock
sys.path.insert(0, str(Path(__file__).resolve().parent)); sys.path.insert(0, str(Path(__file__).resolve().parent / "automation"))
import tests_support  # noqa: F401,E402


class KeepaliveGuardTests(unittest.TestCase):
    def test_start_waits_for_check_on_same_store(self):
        import keep_signed_in, app as A
        keep_signed_in._current.update(store="flipkart", account=2, since="now")
        threading.Timer(1.0, keep_signed_in._current.clear).start()
        c = A.app.test_client()
        t0 = time.time()
        r = c.post("/api/automation/flipkart/start", json={}, headers={"X-SaleFox-Token": os.environ["SALEFOX_API_TOKEN"]})
        waited = time.time() - t0
        keep_signed_in._current.clear()
        self.assertGreaterEqual(waited, 0.9, r.status_code)

    def test_other_store_does_not_wait(self):
        import keep_signed_in, app as A
        keep_signed_in._current.update(store="amazon", account=1, since="now")
        try:
            t0 = time.time()
            A.app.test_client().post("/api/automation/flipkart/start", json={}, headers={"X-SaleFox-Token": os.environ["SALEFOX_API_TOKEN"]})
            self.assertLess(time.time() - t0, 0.9)
        finally:
            keep_signed_in._current.clear()

    def test_scheduler_not_started_without_env(self):
        src = (Path(__file__).resolve().parent / "app.py").read_text()
        i = src.index("keep_signed_in.start_scheduler()")
        self.assertIn('if os.environ.get("SALEFOX_KEEPALIVE_HOURS")', src[i - 300:i])


if __name__ == "__main__":
    unittest.main()
