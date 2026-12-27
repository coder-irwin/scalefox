"""H9 dashboard E2E finding F3 (27 Dec 2026): the order window's 'GST invoice: No GST invoice' must win over a GSTIN
saved on the profile. The window always sends gst_number ('' for 'No GST invoice'); a request that says nothing about
GST (API / scheduled callers) still uses the profile's saved GSTIN. No browser, no orders."""
import tests_support  # noqa: F401
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

TEST_DATA = Path(tempfile.mkdtemp(prefix="salefox_h9a_gst_"))
TEST_ACCOUNTS = TEST_DATA / "accounts.json"
TEST_LOG = TEST_DATA / "orders" / "orders.csv"
os.environ["AUTOMATION_ACCOUNTS_FILE"] = str(TEST_ACCOUNTS)
os.environ["AUTOMATION_ORDERS_LOG"] = str(TEST_LOG)

from app import app  # noqa: E402
from unified_automation import ENGINES  # noqa: E402

GST = "07AAACR0000K1ZY"


class NoGstInvoiceWins(unittest.TestCase):
    def setUp(self):
        os.environ["AUTOMATION_ACCOUNTS_FILE"] = str(TEST_ACCOUNTS)
        os.environ["AUTOMATION_ORDERS_LOG"] = str(TEST_LOG)
        app.config.update(TESTING=True)
        self.client = tests_support.use_authed_client(app).test_client()
        TEST_ACCOUNTS.parent.mkdir(parents=True, exist_ok=True)
        TEST_ACCOUNTS.write_text(json.dumps({"flipkart": [
            {"account": 2, "email": "two@rediffmail.com", "gst_number": GST, "gst_business_name": "Test Pvt Ltd"}]}),
            encoding="utf-8")
        for engine in ENGINES.values():
            with engine.lock:
                engine.state["status"] = "idle"

    def tearDown(self):
        TEST_ACCOUNTS.unlink(missing_ok=True)

    def start(self, **extra):
        payload = {"product_name": "Vivo T4 Lite", "payment_method": "cod", "quantity": 1, "account": 2, **extra}
        with patch("unified_automation.threading.Thread"):
            response = self.client.post("/api/automation/flipkart/start", json=payload)
        with ENGINES["flipkart"].lock:
            ENGINES["flipkart"].state["status"] = "idle"
        self.assertEqual(response.status_code, 202, response.get_json())
        return ENGINES["flipkart"].run_context

    def test_window_no_gst_invoice_overrides_profile_gstin(self):
        # SamsungBulkBotModal sends gst_number: "" when 'No GST invoice' is picked
        ctx = self.start(gst_number="", gst_business_name="")
        self.assertEqual(ctx["gst_number"], "")
        self.assertEqual(ctx.get("gst_business_name", ""), "")

    def test_explicit_gst_invoice_false_overrides_profile_gstin(self):
        self.assertEqual(self.start(gst_invoice=False)["gst_number"], "")
        self.assertEqual(self.start(gst_invoice=False, gst_number=GST)["gst_number"], "")

    def test_request_silent_on_gst_still_uses_profile_gstin(self):
        self.assertEqual(self.start()["gst_number"], GST)
        self.assertEqual(self.start(gst_invoice=True, gst_number="")["gst_number"], GST)

    def test_typed_gstin_still_wins(self):
        typed = "27AAACP0000F1Z9"
        self.assertEqual(self.start(gst_number=typed, gst_business_name="Typed Pvt Ltd")["gst_number"], typed)


if __name__ == "__main__":
    unittest.main()
