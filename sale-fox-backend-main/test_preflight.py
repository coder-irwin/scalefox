"""18 Dec 2026 (owner): before Buy, which profiles can take an order: signed in + not on the 3-hour skip list."""
import json, os, sys, tempfile, time, unittest
from pathlib import Path
from unittest import mock
sys.path.insert(0, str(Path(__file__).resolve().parent)); sys.path.insert(0, str(Path(__file__).resolve().parent / "automation"))
import tests_support  # noqa: F401,E402


class PreflightTests(unittest.TestCase):
    def test_ready_skipped_signed_out(self):
        import app as A
        c = A.app.test_client(); h = {"X-SaleFox-Token": os.environ["SALEFOX_API_TOKEN"]}
        overview = {"stores": {"croma": {"profiles": [
            {"account": 3, "label": "p3", "signin": {"signed_in": True, "checked_at": "2026-12-09"}},
            {"account": 4, "label": "p4", "signin": {"signed_in": True}},
            {"account": 5, "label": "p5", "signin": {"signed_in": False, "checked_at": "2026-12-15"}}]}}}
        blocks = {"croma:3": {"reason": "Croma did not show its OTP screen", "at": "09:31", "until": time.time() + 3600}}
        with mock.patch("account_setup.overview", return_value=overview), mock.patch("bulk_fill._load_blocks", return_value=blocks):
            d = c.get("/api/automation/croma/preflight", headers=h).get_json()
        self.assertEqual((d["ready"], d["total"], d["skipped"], d["signed_out"]), (1, 3, [3], [5]))
        self.assertIn("OTP screen", d["profiles"][0]["skip_reason"])


if __name__ == "__main__":
    unittest.main()
