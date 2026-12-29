"""18 Dec 2026 Phase 2 (owner decisions): cart clean-up is recorded per run; the order window's 'Approve each order
myself' switch turns off auto-approve for real runs."""
import re, sys, unittest
from pathlib import Path
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE)); sys.path.insert(0, str(HERE / "automation"))
import tests_support  # noqa: F401,E402


class CartCleanupRecordTests(unittest.TestCase):
    def test_removed_items_are_kept_for_the_run(self):
        import unified_automation as ua
        engine = ua.AutomationEngine("Croma", "https://www.croma.com/", "croma_profiles")
        engine.state["cart_removed"] = []
        engine.log("Removing from the Croma cart (not part of this order): Croma Type C Cable (Red)", "WARNING")
        engine.log("Flipkart cart: moving 'boAt Earphones' to Save for later (not part of this order).", "WARNING")
        engine.log("Croma cart checked: empty.", "SUCCESS")
        self.assertEqual(len(engine.state["cart_removed"]), 2)
        self.assertIn("Croma Type C Cable (Red)", engine.state["cart_removed"][0])

    def test_begin_run_starts_a_fresh_list(self):
        import unified_automation as ua
        engine = ua.AutomationEngine("Croma", "https://www.croma.com/", "croma_profiles")
        engine.state["cart_removed"] = ["old item"]
        req = {"account": 1, "product_name": "x", "product_url": "https://www.croma.com/p/1", "quantity": 1,
               "payment_method": "cod", "gst_number": "", "profile": {}}
        if ua.begin_run(engine, req):
            self.assertEqual(engine.state["cart_removed"], [])
            ua.end_run(engine) if hasattr(ua, "end_run") else None


class ApproveEachSwitchTests(unittest.TestCase):
    SRC = (HERE.parent / "sale-fox-frontend-main" / "src" / "components" / "SamsungBulkBotModal.jsx").read_text()

    def test_real_buy_sends_no_auto_approve_when_approving_each(self):
        self.assertIn("auto_approve_cod: !bulkRehearsal && !approveEach", self.SRC)
        self.assertIn("auto_approve_pay: !bulkRehearsal && !approveEach", self.SRC)
        self.assertEqual(len(re.findall(r'auto_approve_cod: paymentMethod === "cod" && autoCod && !approveEach', self.SRC)), 2)

    def test_switch_is_shown_next_to_test_only(self):
        self.assertIn('data-testid="approve-each-toggle"', self.SRC)
        self.assertIn("Approve each order myself", self.SRC)


class CartCleanupPrecheckTests(unittest.TestCase):
    def test_precheck_says_carts_are_cleaned(self):
        import bulk_fill
        out = bulk_fill.check_extras("croma", {"total_units": 2, "units_per_order": 1}, [4, 5])
        self.assertIn("4, 5", out["cart_cleanup"])
        self.assertIn("Pressing Buy approves", out["cart_cleanup"])
        self.assertIn('data-testid="cart-cleanup-note"', ApproveEachSwitchTests.SRC)


class FlipkartChosenAddressNeverSwitchedTests(unittest.TestCase):
    """18 Dec 2026 22:42 Phase 1: Flipkart wanted a map pin for the chosen 110001 address and the run moved the order to
    the account owner's other saved address (Noida 201301 / Hyderabad 500019). With a chosen address: map step only."""

    def test_chosen_address_uses_the_map_step_not_another_address(self):
        import unified_automation as ua
        from unittest import mock
        engine = ua.AutomationEngine("Flipkart", "https://www.flipkart.com/", "flipkart_profiles")
        engine.run_context = {"delivery_address": {"id": "a1", "label": "Testapuri office", "pincode": "110001"}}
        driver = mock.MagicMock()
        with mock.patch.object(ua, "_flipkart_confirm_map_pin", return_value=True) as pin:
            self.assertTrue(ua._flipkart_use_other_address(driver, engine))
        pin.assert_called_once()
        driver.execute_script.assert_not_called()  # the 'Change' / saved-address panel was never opened
        self.assertTrue(any("never moved to another address" in l for l in engine.state["logs"]))


class OwnOrdersOnlyTests(unittest.TestCase):
    """18 Dec 2026 Phase 2 security (docs review): the Excel export and invoice files were open to every signed-in user."""

    def test_xlsx_export_only_has_the_clients_orders(self):
        import app as appmod
        from unittest import mock
        rows = [{"order_id": "OD1", "store": "Flipkart", "owner": "client1"}, {"order_id": "OD2", "store": "Flipkart", "owner": "client2"}]
        seen = {}
        with appmod.app.test_request_context("/api/orders/export.xlsx"):
            from flask import g
            g.user = {"username": "client1", "role": "client"}
            # 29 Dec 2026: the route reads order_log.read_orders_full (with the totals)
            with mock.patch("order_log.read_orders_full", return_value=rows), \
                 mock.patch("order_log.export_xlsx_bytes", side_effect=lambda r=None: seen.setdefault("rows", r) and b"x"):
                appmod.export_orders_xlsx()
        self.assertEqual([r["order_id"] for r in seen["rows"]], ["OD1"])

    def test_invoice_of_another_users_order_is_not_served(self):
        import app as appmod
        from unittest import mock
        rows = [{"order_id": "OD9", "store": "Flipkart", "owner": "client2"}]
        with appmod.app.test_request_context("/api/orders/invoice/flipkart/OD9"):
            from flask import g
            g.user = {"username": "client1", "role": "client"}
            with mock.patch.object(appmod, "read_orders", return_value=rows), \
                 mock.patch("order_invoices.file_for", return_value=Path(__file__)) as ff:
                resp = appmod.invoice_file_route("flipkart", "OD9")
        self.assertEqual(resp[1], 404)
        ff.assert_not_called()


class RehearsalFailureIsATestRunTests(unittest.TestCase):
    def test_failed_test_only_run_is_marked(self):
        import unified_automation as ua
        from unittest import mock
        engine = ua.AutomationEngine("Flipkart", "https://www.flipkart.com/", "flipkart_profiles")
        engine.run_context = {"rehearsal": True, "account": 1, "product_name": "x", "quantity": 1}
        saved = {}
        with mock.patch.object(ua, "append_order", side_effect=lambda row: saved.update(row) or row):
            engine.record_order("error", "Failed", "Flipkart checkout did not open: not deliverable.")
        self.assertIn("(Test only)", saved["status_title"])
        self.assertTrue(saved["details"].startswith("Test only, nothing was ordered:"))

    def test_real_failure_is_not_marked(self):
        import unified_automation as ua
        from unittest import mock
        engine = ua.AutomationEngine("Flipkart", "https://www.flipkart.com/", "flipkart_profiles")
        engine.run_context = {"account": 1, "product_name": "x", "quantity": 1}
        saved = {}
        with mock.patch.object(ua, "append_order", side_effect=lambda row: saved.update(row) or row):
            engine.record_order("error", "Failed", "Flipkart checkout did not open: not deliverable.")
        self.assertNotIn("Test only", saved["status_title"] + saved["details"])


class BulkStartRateLimitTests(unittest.TestCase):
    def test_bulk_start_gets_its_own_stricter_limit(self):
        import os
        from unittest import mock
        import security
        security._hits.clear()
        with mock.patch.dict(os.environ, {"SALEFOX_RATE_LIMIT": "1"}):
            results = [security.rate_limited("/api/automation/flipkart/bulk/start", "1.2.3.4") for _ in range(11)]
        self.assertEqual(results[:10], [False] * 10)
        self.assertTrue(results[10])  # the 11th within a minute is refused (10/min), not the 21st (/start's 20/min)
        security._hits.clear()


if __name__ == "__main__":
    unittest.main()
