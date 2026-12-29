"""19 Dec 2026 multi-user step 3 (docs/MULTI_USER_DESIGN.md): per-store run queue, only with SALEFOX_MULTI_USER=1.
FIFO; a user sees / cancels only their own queued runs; the admin all; the runner starts a queued Buy as its user."""
import json, os, sys, tempfile, unittest
from pathlib import Path
from unittest.mock import patch
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE)); sys.path.insert(0, str(HERE / "automation"))
import tests_support  # noqa: F401,E402

ADMIN = {"username": "admin", "role": "admin"}
A = {"username": "asha", "role": "client"}
B = {"username": "bilal", "role": "client"}


class QueueModuleTests(unittest.TestCase):
    def setUp(self):
        import run_queue
        self.q = run_queue
        run_queue.clear()

    def test_off_by_default(self):
        with patch.dict(os.environ, {"SALEFOX_MULTI_USER": "0"}):
            self.assertFalse(self.q.enabled())
        with patch.dict(os.environ, {"SALEFOX_MULTI_USER": "1"}):
            self.assertTrue(self.q.enabled())

    def test_fifo_positions_and_own_view(self):
        a = self.q.enqueue("flipkart", A, {"product_name": "Phone A", "total_units": 2})
        b = self.q.enqueue("flipkart", B, {"product_name": "Phone B", "total_units": 1})
        self.assertEqual((a["position"], b["position"]), (1, 2))
        self.assertEqual([x["id"] for x in self.q.view("flipkart", A)], [a["id"]])
        self.assertEqual([x["position"] for x in self.q.view("flipkart", B)], [2])
        self.assertEqual(len(self.q.view("flipkart", ADMIN)), 2)
        self.assertEqual(self.q.pop_next("flipkart")["id"], a["id"])
        self.assertEqual(self.q.view("flipkart", B)[0]["position"], 1)

    def test_cancel_only_own_or_admin(self):
        b = self.q.enqueue("amazon", B, {})
        self.assertFalse(self.q.cancel("amazon", b["id"], A))
        self.assertTrue(self.q.cancel("amazon", b["id"], B))
        c = self.q.enqueue("amazon", B, {})
        self.assertTrue(self.q.cancel("amazon", c["id"], ADMIN))
        self.assertEqual(self.q.history(c["id"])["state"], "cancelled")

    def test_queued_data_never_carries_the_user_password(self):
        item = self.q.enqueue("croma", {**A, "password": "x"}, {"product_name": "p"})
        self.assertNotIn("password", json.dumps(self.q.view("croma", ADMIN)))
        self.assertNotIn("user", item)


class QueueRoutesTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = Path(tempfile.mkdtemp(prefix="salefox_queue_"))
        cls.env = patch.dict(os.environ, {"SALEFOX_DB": str(tmp / "q.sqlite3"), "AUTOMATION_ACCOUNTS_FILE": str(tmp / "accounts.json"),
                                          "SALEFOX_RATE_LIMIT": "0", "SALEFOX_MULTI_USER": "1"})
        cls.env.start()
        (tmp / "accounts.json").write_text(json.dumps({"flipkart": [{"account": 1, "email": "9876543210"}]}))
        import db
        with db.connection() as conn:
            db.migrate(conn)
        import users
        for name in ("qasha", "qbilal"):
            try:
                users.create(name, name + "-pass-1")
            except Exception:  # noqa: BLE001
                pass
        from app import app
        app.config.update(TESTING=True)
        cls.app = app

    @classmethod
    def tearDownClass(cls):
        cls.env.stop()

    def login(self, username):
        from flask.testing import FlaskClient
        self.app.test_client_class = FlaskClient
        c = self.app.test_client()
        c.post("/login", base_url="http://127.0.0.1:5077", data={"username": username, "password": username + "-pass-1"})
        return c

    def setUp(self):
        # 29 Dec 2026 (v1.0.4 flake): a real queue runner left running by an earlier test of this process pops the
        # Buy these tests queue. Say so plainly instead of failing now and then with `[] != ['Q-...']`.
        import threading
        leaked = [t.name for t in threading.enumerate() if t.name.startswith("queue-") and t.is_alive()]
        self.assertEqual(leaked, [], "an earlier test left a background queue runner running (stop it in that test)")

    def test_view_and_cancel_routes_are_own_only(self):
        import run_queue
        run_queue.clear()
        mine = run_queue.enqueue("flipkart", {"username": "qasha", "role": "client"}, {"product_name": "x"})
        theirs = run_queue.enqueue("flipkart", {"username": "qbilal", "role": "client"}, {"product_name": "y"})
        c = self.login("qasha")
        r = c.get("/api/automation/flipkart/bulk/queue", base_url="http://127.0.0.1:5077")
        self.assertEqual(r.status_code, 200)
        self.assertEqual([x["id"] for x in r.get_json()["queue"]], [mine["id"]])
        r = c.post("/api/automation/flipkart/bulk/queue/cancel", base_url="http://127.0.0.1:5077", json={"id": theirs["id"]})
        self.assertEqual(r.status_code, 404)
        r = c.post("/api/automation/flipkart/bulk/queue/cancel", base_url="http://127.0.0.1:5077", json={"id": mine["id"]})
        self.assertEqual(r.status_code, 200)

    def test_runner_starts_a_queued_buy_as_its_user(self):
        import run_queue
        run_queue.clear()
        item = run_queue.enqueue("flipkart", {"username": "qasha", "role": "client"}, {"product_name": ""})
        popped = run_queue.pop_next("flipkart")
        start = self.app.config["SALEFOX_QUEUE_START"]["flipkart"]
        code = start(popped)   # invalid request -> the normal validation refuses it; the queue records why
        self.assertNotIn(code, (200, 202))
        self.assertEqual(run_queue.history(item["id"])["state"], "failed")


if __name__ == "__main__":
    unittest.main()
