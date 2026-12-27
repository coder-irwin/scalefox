"""18 Dec 2026: /api/run-health (checkout runs per store, app-side vs store-side, last stop) and the admin-only
evidence screenshot route."""
import json, os, sys, unittest
from pathlib import Path
from unittest import mock
sys.path.insert(0, str(Path(__file__).resolve().parent)); sys.path.insert(0, str(Path(__file__).resolve().parent / "automation"))
import tests_support  # noqa: F401,E402


class RunHealthTests(unittest.TestCase):
    def setUp(self):
        import app as A
        self.c = A.app.test_client()
        self.h = {"X-SaleFox-Token": os.environ["SALEFOX_API_TOKEN"]}

    def test_counts_and_split(self):
        from datetime import datetime
        today = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        rows = [
            {"recorded_at": today, "store": "Amazon", "status": "Confirmed", "order_id": "407-1", "details": "paid"},
            {"recorded_at": today, "store": "Amazon", "status": "Failed", "order_id": "", "details": "Use this payment method stayed unavailable"},
            {"recorded_at": today, "store": "Amazon", "status": "Failed", "order_id": "", "details": "this variant is out of stock"},
            {"recorded_at": today, "store": "Reliance Digital", "status": "Stopped", "order_id": "", "details": "Automation stopped."},
        ]
        with mock.patch("order_log.read_orders", return_value=rows), mock.patch("run_journal.recent", return_value=[
                {"run": "amazon_102629_p1.jsonl", "t": "09:26:29", "where": "Stopped on the save card sheet page", "screenshot": "092629_amazon_failure_p1.png"}]):
            d = self.c.get("/api/run-health", headers=self.h).get_json()
        a = d["stores"]["amazon"]
        self.assertEqual(a["today"], {"runs": 3, "placed": 1, "store_said_no": 1, "app_failed": 1, "stopped": 0})
        self.assertEqual(a["app_success_rate"], 50)
        self.assertIn("save card", a["last_stop"]["where"])
        self.assertEqual(d["stores"]["reliance"]["today"]["stopped"], 1)

    def test_evidence_names_only(self):
        self.assertEqual(self.c.get("/api/evidence/not..a/name", headers=self.h).status_code, 404)
        self.assertEqual(self.c.get("/api/evidence/bad name", headers=self.h).status_code, 400)

    def test_evidence_is_admin_only(self):
        import security
        self.assertTrue(any("/api/evidence/" == p for p in security.ADMIN_ONLY))


if __name__ == "__main__":
    unittest.main()
