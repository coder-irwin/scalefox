"""17 Dec 2026: (a) fill mode lets the runner retry once (bug #10); (b) /api/orders/rebuy re-buys a cancelled order on the
other signed-in profiles after a confirm, and refuses anything else. No store is contacted."""
import json, sys, unittest
from pathlib import Path
from unittest import mock
sys.path.insert(0, str(Path(__file__).resolve().parent)); sys.path.insert(0, str(Path(__file__).resolve().parent / "automation"))
import tests_support  # noqa: F401,E402


class RetryLayerTests(unittest.TestCase):
    def test_fill_mode_asks_the_runner_for_one_retry(self):
        src = Path(__file__).with_name("automation").joinpath("bulk_fill.py").read_text()
        self.assertEqual(src.count('batch["max_retries"] = 1; run_batch('), 2)
        import bulk_runner
        self.assertIn('batch.get("max_retries", MAX_RETRIES)', Path(bulk_runner.__file__).read_text())


class RebuyRouteTests(unittest.TestCase):
    def setUp(self):
        from app import app
        import order_log
        self.c = tests_support.use_authed_client(app).test_client()
        self.row = order_log.append_order({"store": "Flipkart", "account": 2, "order_id": "OD1", "status": "Cancelled",
                                           "product_name": "Vivo T4 Lite 5G", "product_url": "https://www.flipkart.com/x/p/itm1?pid=P1",
                                           "quantity": 1, "payment_method": "cod", "recorded_at": "2026-12-17 04:00:00"})

    def _signed(self, store, acc):
        return {"signed_in": acc in (1, 3)}

    def test_needs_confirm_and_a_cancelled_row(self):
        body = {"recorded_at": self.row["recorded_at"], "store": "Flipkart"}
        self.assertEqual(self.c.post("/api/orders/rebuy", json=body).status_code, 400)  # no confirm
        self.assertEqual(self.c.post("/api/orders/rebuy", json={"recorded_at": "nope", "store": "Flipkart", "confirm": True}).status_code, 404)

    def test_starts_on_the_other_signed_in_profiles(self):
        sent = {}
        class Resp:
            def __enter__(self): return self
            def __exit__(self, *a): pass
            def read(self): return json.dumps({"id": "B-rebuy"}).encode()
        def fake_open(req, timeout=30):
            sent["url"] = req.full_url; sent["body"] = json.loads(req.data); return Resp()
        with mock.patch("account_setup.signin_state", side_effect=self._signed), mock.patch("urllib.request.urlopen", side_effect=fake_open):
            r = self.c.post("/api/orders/rebuy", json={"recorded_at": self.row["recorded_at"], "store": "Flipkart", "confirm": True})
        self.assertEqual(r.status_code, 202, r.data)
        self.assertIn("/api/automation/flipkart/bulk/start", sent["url"])
        self.assertEqual(sent["body"]["accounts"], [1, 3])  # profile 2 (the cancelled one) is skipped
        self.assertEqual((sent["body"]["total_units"], sent["body"]["payment_method"], sent["body"]["confirm_bulk"]), (1, "cod", True))
        self.assertEqual(r.get_json()["batch"], "B-rebuy")

    def test_no_other_profile_is_an_honest_409(self):
        with mock.patch("account_setup.signin_state", return_value={"signed_in": False}):
            r = self.c.post("/api/orders/rebuy", json={"recorded_at": self.row["recorded_at"], "store": "Flipkart", "confirm": True})
        self.assertEqual(r.status_code, 409); self.assertIn("No other signed-in", r.get_json()["error"])


if __name__ == "__main__":
    unittest.main()
