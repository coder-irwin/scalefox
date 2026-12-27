"""18 Dec 2026 Order timeline (My Orders): every append / update of an order row leaves a step in order_events, and
GET /api/orders/timeline returns them oldest first, only to the row's owner (or the admin). Temporary database under
data/ (SALEFOX_DB); the real data/salefox.sqlite3 is never opened. No browser, no store."""

import tests_support  # noqa: F401  (API token for the Flask test client)
import os
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app import app  # noqa: E402
import app as appmod  # noqa: E402
import order_log  # noqa: E402

DATA = Path(__file__).resolve().parent / "data"
CLIENT1 = {"username": "client1", "role": "client"}
CLIENT2 = {"username": "client2", "role": "client"}
ADMIN = {"username": "admin", "role": "admin"}


class OrderTimelineTests(unittest.TestCase):
    def setUp(self):
        DATA.mkdir(exist_ok=True)  # data/ is git-ignored: missing in a fresh checkout (CI)
        self.tmp = tempfile.mkdtemp(prefix="_test_timeline_", dir=str(DATA))
        self.env = patch.dict(os.environ, {"SALEFOX_DB": os.path.join(self.tmp, "timeline.sqlite3"),
                                           "AUTOMATION_ORDERS_LOG": os.path.join(self.tmp, "orders.csv")})
        self.env.start()
        app.config.update(TESTING=True)
        self.client = tests_support.use_authed_client(app).test_client()

    def tearDown(self):
        self.env.stop()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _timeline(self, row, user=ADMIN):
        with patch.object(appmod, "_user", return_value=user):
            return self.client.get("/api/orders/timeline", query_string={"store": row["store"],
                                                                         "recorded_at": row["recorded_at"]})

    def _raw_events(self):
        import db
        with db.connection() as conn:
            return [dict(r) for r in conn.execute("SELECT order_row, at, event, detail FROM order_events ORDER BY id")]

    def test_append_and_update_write_events(self):
        self.assertTrue(str(order_log._db().db_path()).startswith(self.tmp))  # never the real database
        row = order_log.append_order({"store": "Amazon", "status": "Awaiting confirmation",
                                      "status_title": "Waiting for the store", "owner": "client1"})
        events = self._raw_events()
        self.assertEqual([e["event"] for e in events], ["recorded:Awaiting confirmation"])
        self.assertEqual(events[0]["at"], row["recorded_at"])
        order_log.update_order(row["recorded_at"], "Amazon", {"status": "Confirmed", "status_title": "Order placed",
                                                              "order_id": "407-9914912-0230741"})
        order_log.update_order(row["recorded_at"], "Amazon", {"details": "Seller cancelled, refund 9876543210 done"})
        events = self._raw_events()
        self.assertEqual([e["event"] for e in events], ["recorded:Awaiting confirmation", "updated", "updated"])
        self.assertIn("status=Confirmed", events[1]["detail"])
        self.assertEqual(len({e["order_row"] for e in events}), 1)

    def test_event_write_failure_never_loses_the_order(self):
        import db
        with db.transaction() as conn:
            conn.execute("DROP TABLE order_events")
        row = order_log.append_order({"store": "Croma", "status": "Failed"})
        order_log.update_order(row["recorded_at"], "Croma", {"status": "Not placed"})
        self.assertEqual([r["status"] for r in order_log.read_orders()], ["Not placed"])

    def test_route_returns_steps_oldest_first(self):
        row = order_log.append_order({"store": "Flipkart", "recorded_at": "2026-12-18 10:00:00", "status": "Awaiting UPI payment",
                                      "status_title": "Scan the QR", "owner": "client1"})
        with patch("order_log.datetime") as fake:
            fake.now.return_value.strftime.return_value = "2026-12-18 10:05:00"
            order_log.update_order(row["recorded_at"], "Flipkart", {"status": "Confirmed", "status_title": "Paid",
                                                                    "order_id": "OD123456789012345678"})
        with patch("order_log.datetime") as fake:
            fake.now.return_value.strftime.return_value = "2026-12-18 10:02:00"  # written later, happened earlier
            order_log.update_order(row["recorded_at"], "Flipkart", {"details": "QR shown, phone 9876543210"})
        resp = self._timeline(row)
        self.assertEqual(resp.status_code, 200)
        events = resp.get_json()["events"]
        self.assertEqual([e["at"] for e in events], ["2026-12-18 10:00:00", "2026-12-18 10:02:00", "2026-12-18 10:05:00"])
        self.assertEqual([e["kind"] for e in events], ["created", "updated", "updated"])
        self.assertEqual([e["status"] for e in events], ["Awaiting UPI payment", "Awaiting UPI payment", "Confirmed"])
        self.assertEqual(events[0]["title"], "Scan the QR")
        self.assertEqual(events[2]["title"], "Paid")
        self.assertIn("OD123456789012345678", events[2]["detail"])
        self.assertIn("98******10", events[1]["detail"])  # phone numbers masked as in the orders summary
        self.assertNotIn("9876543210", events[1]["detail"])

    def test_row_without_logged_steps_gets_one_created_step(self):
        row = order_log.append_order({"store": "JioMart", "status": "Confirmed", "owner": "client1"})
        import db
        with db.transaction() as conn:
            conn.execute("DELETE FROM order_events")
        events = self._timeline(row).get_json()["events"]
        self.assertEqual([(e["kind"], e["status"]) for e in events], [("created", "Confirmed")])

    def test_client_cannot_read_another_users_timeline(self):
        mine = order_log.append_order({"store": "Amazon", "status": "Confirmed", "owner": "client1"})
        theirs = order_log.append_order({"store": "Croma", "status": "Confirmed", "owner": "client2"})
        self.assertEqual(self._timeline(mine, CLIENT1).status_code, 200)
        resp = self._timeline(theirs, CLIENT1)
        self.assertEqual(resp.status_code, 404)
        self.assertNotIn("events", resp.get_json())
        self.assertEqual(self._timeline(theirs, CLIENT2).status_code, 200)
        admin_row = order_log.append_order({"store": "Flipkart", "status": "Confirmed"})  # owner '' = admin's own run
        self.assertEqual(self._timeline(admin_row, CLIENT1).status_code, 404)

    def test_admin_reads_every_timeline(self):
        theirs = order_log.append_order({"store": "Croma", "status": "Confirmed", "owner": "client2"})
        resp = self._timeline(theirs, ADMIN)
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.get_json()["events"][0]["status"], "Confirmed")

    def test_unknown_row_is_404(self):
        resp = self._timeline({"store": "Amazon", "recorded_at": "1999-01-01 00:00:00"})
        self.assertEqual(resp.status_code, 404)


if __name__ == "__main__":
    unittest.main()
