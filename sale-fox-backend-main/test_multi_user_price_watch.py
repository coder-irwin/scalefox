"""19 Dec 2026 multi-user step 1: price watches and their alerts are owned; a client sees / changes / removes only
their own; the admin all; existing watches (owner '') are the admin's."""
import os, sys, tempfile, unittest
from pathlib import Path
from unittest import mock
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE)); sys.path.insert(0, str(HERE / "automation"))
import tests_support  # noqa: F401,E402

ADMIN = {"username": "admin", "role": "admin"}
A = {"username": "asha", "role": "client"}
B = {"username": "bilal", "role": "client"}
URL = "https://www.flipkart.com/vivo-t4-lite/p/itm123?pid=MOB1"


class PriceWatchOwnershipTests(unittest.TestCase):
    def setUp(self):
        self.env = mock.patch.dict(os.environ, {"PRICE_WATCH_DIR": tempfile.mkdtemp()})
        self.env.start()
        import price_watch
        self.pw = price_watch

    def tearDown(self):
        self.env.stop()

    def test_two_users_follow_the_same_product_watch(self):
        a = self.pw.add_watch("flipkart", URL, "Vivo T4 Lite", 16999, user=A)
        b = self.pw.add_watch("flipkart", URL, "Vivo T4 Lite", 16999, user=B)
        self.assertEqual(a["id"], b["id"])  # one watch per product (DB rule), two followers
        self.assertEqual(len(self.pw.list_watches(A)), 1)
        self.assertEqual(len(self.pw.list_watches(B)), 1)
        other = self.pw.add_watch("flipkart", URL + "2", "Other phone", 9999, user=B)
        self.assertEqual([w["id"] for w in self.pw.list_watches(A)], [a["id"]])
        self.assertIn(other["id"], [w["id"] for w in self.pw.list_watches(ADMIN)])
        # A stops following: B still has it; then B stops: the watch is gone
        self.assertTrue(self.pw.remove_watch(a["id"], A))
        self.assertEqual(self.pw.list_watches(A), [])
        self.assertEqual(len(self.pw.list_watches(B)), 2)
        self.assertTrue(self.pw.remove_watch(a["id"], B))
        self.assertNotIn(a["id"], [w["id"] for w in self.pw.list_watches(ADMIN)])
        # shared thresholds: a follower cannot change them while someone else follows
        self.pw.add_watch("flipkart", URL + "2", "Other phone", 9999, user=A)
        with self.assertRaises(ValueError):
            self.pw.update_watch(other["id"], target_price=9000, user=A)

    def test_client_cannot_change_or_remove_anothers_watch(self):
        b = self.pw.add_watch("flipkart", URL, "Vivo T4 Lite", 16999, user=B)
        with self.assertRaises(KeyError):
            self.pw.update_watch(b["id"], target_price=15000, user=A)
        self.assertFalse(self.pw.remove_watch(b["id"], A))
        self.assertTrue(self.pw.remove_watch(b["id"], B))

    def test_admin_watch_is_not_shown_to_clients(self):
        self.pw.add_watch("flipkart", URL, "Vivo T4 Lite", 16999)  # no user = admin, as before
        self.assertEqual(self.pw.list_watches(A), [])
        self.assertEqual(len(self.pw.list_watches()), 1)

    def test_alerts_follow_the_watch_owner(self):
        a = self.pw.add_watch("flipkart", URL, "Vivo T4 Lite", 16999, user=A)
        db = self.pw._db()
        with db.transaction(self.pw._dbpath()) as conn:
            conn.execute("INSERT INTO notifications (id, kind, watch_id, title, message, old_price, new_price, channel, created_at)"
                         " VALUES ('n1', 'price_drop', ?, 'Vivo T4 Lite', 'drop', 16999, 15999, 'app', '2026-12-19 00:30:00')",
                         (a["id"],))
        self.assertEqual(len(self.pw.list_alerts(A)), 1)
        self.assertEqual(self.pw.list_alerts(B), [])
        self.assertEqual(self.pw.mark_alerts_read(B), 0)
        self.assertEqual(self.pw.mark_alerts_read(A), 1)


if __name__ == "__main__":
    unittest.main()
