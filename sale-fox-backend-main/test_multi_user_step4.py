"""19 Dec 2026 multi-user step 4: activity log (who / what / when / result; never the body) + per-user daily spending
limit set by the admin and checked before a Buy starts."""
import json, os, sys, tempfile, unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import patch
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE)); sys.path.insert(0, str(HERE / "automation"))
import tests_support  # noqa: F401,E402
BASE = "http://127.0.0.1:5077"


class Step4Tests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = Path(tempfile.mkdtemp(prefix="salefox_step4_"))
        cls.env = patch.dict(os.environ, {"SALEFOX_DB": str(tmp / "s4.sqlite3"), "AUTOMATION_ACCOUNTS_FILE": str(tmp / "accounts.json"),
                                          "SALEFOX_RATE_LIMIT": "0", "AUTOMATION_ORDERS_LOG": str(tmp / "orders.csv")})
        cls.env.start()
        (tmp / "accounts.json").write_text(json.dumps({"flipkart": [{"account": 2, "email": "9876543211", "owner": "limited"}]}))
        import db
        with db.connection() as conn:
            db.migrate(conn)
        import users
        users.create("limited", "limited-pass-1")
        from app import app
        app.config.update(TESTING=True)
        cls.app = app

    @classmethod
    def tearDownClass(cls):
        cls.env.stop()

    def client(self, username=None):
        from flask.testing import FlaskClient
        self.app.test_client_class = FlaskClient
        c = self.app.test_client()
        if username:
            c.post("/login", base_url=BASE, data={"username": username, "password": username + "-pass-1"})
        else:
            c.post("/login", base_url=BASE, data={"token": os.environ["SALEFOX_API_TOKEN"]})
        return c

    def test_admin_sets_and_clears_a_daily_limit(self):
        admin = self.client()
        r = admin.post("/api/admin/users/limited", base_url=BASE, json={"daily_limit": 20000})
        self.assertEqual(r.status_code, 200, r.get_json())
        import users
        self.assertEqual(users.get("limited")["daily_limit"], 20000.0)
        admin.post("/api/admin/users/limited", base_url=BASE, json={"clear_limit": True})
        self.assertIsNone(users.get("limited")["daily_limit"])

    def test_limit_blocks_a_buy_over_it_but_not_test_only(self):
        import users, unified_automation as ua
        users.update("limited", daily_limit=20000)
        from order_log import append_order
        append_order({"store": "Flipkart", "account": "2", "product_name": "p", "status": "Awaiting UPI payment",
                      "unit_price": 15000.0, "total_amount": 15000.0, "quantity": "1", "owner": "limited",
                      "recorded_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S")})
        user = {"username": "limited", "role": "client"}
        with self.assertRaises(ua.CheckoutRequestError) as cm:
            ua._check_spending_limit(user, {"expected_price": 6000, "quantity": 1})
        self.assertIn("daily spending limit is ₹20,000", str(cm.exception))
        ua._check_spending_limit(user, {"expected_price": 4000, "quantity": 1})          # 19,000: allowed
        ua._check_spending_limit(user, {"expected_price": 60000, "rehearsal": True})      # Test only: never limited
        ua._check_spending_limit({"username": "admin", "role": "admin"}, {"expected_price": 10 ** 7})
        users.update("limited", clear_limit=True)

    def test_changes_are_logged_without_the_body(self):
        admin = self.client()
        admin.post("/api/admin/users/limited", base_url=BASE, json={"password": "secret-new-pass-9"})
        rows = admin.get("/api/admin/audit?limit=20", base_url=BASE).get_json()["entries"]
        mine = [r for r in rows if r["action"] == "POST /api/admin/users/limited"]
        self.assertTrue(mine)
        self.assertNotIn("secret-new-pass-9", json.dumps(rows))
        self.assertTrue(mine[0]["detail"].startswith("HTTP "))

    def test_clients_cannot_read_the_activity_log(self):
        import users
        users.update("limited", password="limited-pass-1")
        c = self.client("limited")
        self.assertEqual(c.get("/api/admin/audit", base_url=BASE).status_code, 403)


if __name__ == "__main__":
    unittest.main()
