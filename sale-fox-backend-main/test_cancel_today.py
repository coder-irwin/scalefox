"""18 Dec 2026 (owner, asked many times): 'cancel all the confirmed orders' -> one admin action that cancels today's
confirmed orders one at a time through the verified cancel flow."""
import os, sys, time, unittest
from pathlib import Path
from unittest import mock
sys.path.insert(0, str(Path(__file__).resolve().parent)); sys.path.insert(0, str(Path(__file__).resolve().parent / "automation"))
import tests_support  # noqa: F401,E402


class CancelTodayTests(unittest.TestCase):
    def setUp(self):
        import app as A
        self.A = A
        A._CANCEL_TODAY.clear(); A._CANCEL_TODAY["state"] = "idle"
        self.c = A.app.test_client()
        self.h = {"X-SaleFox-Token": os.environ["SALEFOX_API_TOKEN"]}
        from datetime import datetime
        t = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        self.rows = [{"recorded_at": t, "store": "Flipkart", "order_id": "OD1", "status": "Confirmed", "total_amount": 512},
                     {"recorded_at": t, "store": "Amazon", "order_id": "407-1", "status": "Cancel not confirmed"},
                     {"recorded_at": t, "store": "Amazon", "order_id": "407-2", "status": "Cancelled"},
                     {"recorded_at": "2026-01-01 10:00:00", "store": "Croma", "order_id": "EC1", "status": "Confirmed"}]

    def test_needs_confirm(self):
        self.assertEqual(self.c.post("/api/orders/cancel-today", json={}, headers=self.h).status_code, 400)

    def test_only_todays_open_orders_one_at_a_time(self):
        started, live = [], {}
        def start(row):
            self.assertFalse([o for o, st in live.items() if st == "running"], "two cancels at once")
            started.append(row["order_id"]); live[row["order_id"]] = "running"
            return {"status": "started"}
        def jobs():
            for o in list(live):
                live[o] = "done"
            return {o: {"state": st, "message": "Cancelled on the store"} for o, st in live.items()}
        with mock.patch.object(self.A, "read_orders", return_value=self.rows), mock.patch.object(self.A, "_owned", return_value=True), \
                mock.patch("order_cancel.start", side_effect=start), mock.patch("order_cancel.jobs", side_effect=jobs), \
                mock.patch.object(self.A.time, "sleep", lambda s: None):
            listed = self.c.get("/api/orders/cancel-today", headers=self.h).get_json()["candidates"]
            self.assertEqual([c["order_id"] for c in listed], ["OD1", "407-1"])
            r = self.c.post("/api/orders/cancel-today", json={"confirm": True}, headers=self.h)
            self.assertEqual(r.status_code, 202)
            for _ in range(50):
                if self.A._CANCEL_TODAY.get("state") == "finished":
                    break
                time.sleep(0.05)
        self.assertEqual(started, ["OD1", "407-1"])
        self.assertEqual(self.A._CANCEL_TODAY["done"], 2)

    def test_nothing_to_cancel(self):
        with mock.patch.object(self.A, "read_orders", return_value=self.rows[2:]), mock.patch.object(self.A, "_owned", return_value=True):
            self.assertEqual(self.c.post("/api/orders/cancel-today", json={"confirm": True}, headers=self.h).get_json()["status"], "nothing")

    def test_admin_only(self):
        import security
        self.assertIn("/api/orders/cancel-today", security.ADMIN_ONLY)


if __name__ == "__main__":
    unittest.main()
