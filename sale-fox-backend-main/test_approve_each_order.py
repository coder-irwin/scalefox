"""Approve each order (27 Dec 2026, owner decision for end users): settings.json "approve_each_order".

Installed app (SCALEFOX_HOME set, the light-mode "installed" signal): missing = ON, so every order (single Buy and bulk,
every store, Cash on Delivery and pay methods alike) stops at the store's final step and waits for the person's Approve,
unless the request itself sends auto_approve_cod / auto_approve_pay = true (the order window's box unticked for a run).
Developer / owner checkout: missing = OFF = the behaviour before (COD places directly, pay methods go to payment).
The final-step tests use a REAL headless Chrome on the local guard page (no store, no network)."""
import json
import os
import re
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE / "automation"))
import tests_support  # noqa: E402,F401
import light_mode as lm  # noqa: E402

FRONTEND = HERE.parent / "sale-fox-frontend-main" / "src" / "components"


class SettingsCase(unittest.TestCase):
    """A temp settings.json; SCALEFOX_HOME removed (developer) unless a test sets it."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="approve_each_"))
        self.settings = self.tmp / "settings.json"
        self.env = mock.patch.dict(os.environ, {"SALEFOX_SETTINGS_FILE": str(self.settings)})
        self.env.start()
        os.environ.pop("SCALEFOX_HOME", None)

    def tearDown(self):
        self.env.stop()

    def installed(self):
        return mock.patch.dict(os.environ, {"SCALEFOX_HOME": str(self.tmp / "Scalefox")})

    def write(self, **data):
        self.settings.write_text(json.dumps({"schema_version": 1, "port": 5077, **data}), encoding="utf-8")


class SettingTests(SettingsCase):
    def test_default_on_when_installed_off_for_a_developer_checkout(self):
        self.assertFalse(lm.approve_each_order())
        with self.installed():
            self.assertTrue(lm.approve_each_order())
            cfg = lm.config()
            self.assertTrue(cfg["approve_each_order"])
            self.assertTrue(cfg["default_approve_each_order"])
            self.assertFalse(cfg["approve_each_order_saved"])

    def test_saved_value_wins_both_ways(self):
        self.write(approve_each_order=True)
        self.assertTrue(lm.approve_each_order())
        with self.installed():
            self.write(approve_each_order=False, port=5078)  # different size: the cache notices the change
            self.assertFalse(lm.approve_each_order())

    def test_not_a_bool_falls_back_to_the_default(self):
        with self.installed():
            self.write(approve_each_order="no")
            self.assertTrue(lm.approve_each_order())
        self.write(approve_each_order=1, port=5079)
        self.assertFalse(lm.approve_each_order())

    def test_save_persists_and_keeps_other_keys(self):
        self.write(light_mode=True, store_health=False)
        out = lm.save({"approve_each_order": False})
        self.assertFalse(out["approve_each_order"])
        saved = json.loads(self.settings.read_text())
        self.assertIs(saved["approve_each_order"], False)
        self.assertIs(saved["light_mode"], True)
        self.assertIs(saved["store_health"], False)
        with self.assertRaises(ValueError):
            lm.save({"approve_each_order": "yes"})
        self.assertIs(json.loads(self.settings.read_text())["approve_each_order"], False)


class RouteTests(SettingsCase):
    def setUp(self):
        super().setUp()
        import app as appmod
        self.appmod = appmod
        self.client = tests_support.use_authed_client(appmod.app).test_client()

    def test_admin_saves_the_setting_through_the_api(self):
        with self.installed():
            self.assertTrue(self.client.get("/api/settings/light-mode").get_json()["approve_each_order"])
            r = self.client.put("/api/settings/light-mode", json={"approve_each_order": False})
            self.assertEqual(r.status_code, 200, r.get_json())
            self.assertFalse(r.get_json()["approve_each_order"])
            self.assertTrue(r.get_json()["approve_each_order_saved"])
            self.assertIs(json.loads(self.settings.read_text())["approve_each_order"], False)
            self.assertFalse(lm.approve_each_order())
            self.assertEqual(self.client.put("/api/settings/light-mode", json={"approve_each_order": 0}).status_code, 400)
            with mock.patch.object(self.appmod, "_is_admin", return_value=False):
                r = self.client.put("/api/settings/light-mode", json={"approve_each_order": True})
                self.assertEqual(r.status_code, 403)
            self.assertIs(json.loads(self.settings.read_text())["approve_each_order"], False)


BASES = {
    "cod": {"product_name": "x", "payment_method": "cod", "quantity": 1},
    "upi": {"product_name": "x", "payment_method": "upi", "quantity": 1, "upi_id": "name@okaxis"},
    "netbanking": {"product_name": "x", "payment_method": "netbanking", "quantity": 1, "bank_name": "HDFC Bank"},
}


class RequestTests(SettingsCase):
    """validate_checkout_request: the one place both single Buy (/start) and every bulk order (/bulk/start, fill mode,
    resume, queue, re-buy) get their auto_approve_* flags from."""

    def req(self, method, **extra):
        import unified_automation as ua
        return ua.validate_checkout_request(ua.ENGINES["flipkart"], "flipkart", {**BASES[method], **extra})

    def flags(self, method, **extra):
        r = self.req(method, **extra)
        return r["auto_approve_cod"], r["auto_approve_pay"]

    def test_installed_default_waits_for_every_method(self):
        with self.installed():
            for method in BASES:
                self.assertEqual(self.flags(method), (False, False), method)

    def test_installed_default_ignores_a_missing_or_non_true_flag(self):
        with self.installed():
            self.assertEqual(self.flags("cod", auto_approve_cod=None), (False, False))
            self.assertEqual(self.flags("cod", auto_approve_cod="true"), (False, False))
            self.assertEqual(self.flags("upi", auto_approve_pay=1), (False, False))

    def test_installed_explicit_untick_goes_on_by_itself(self):
        with self.installed():
            self.assertEqual(self.flags("cod", auto_approve_cod=True, auto_approve_pay=True), (True, False))
            self.assertEqual(self.flags("upi", auto_approve_cod=True, auto_approve_pay=True), (False, True))
            self.assertEqual(self.flags("netbanking", auto_approve_pay=True), (False, True))

    def test_developer_default_unchanged(self):
        self.assertEqual(self.flags("cod"), (True, False))
        self.assertEqual(self.flags("upi"), (False, True))
        self.assertEqual(self.flags("cod", auto_approve_cod=False), (False, False))
        self.assertEqual(self.flags("upi", auto_approve_pay=False), (False, False))

    def test_saved_setting_wins_over_the_default(self):
        with self.installed():
            self.write(approve_each_order=False)
            self.assertEqual(self.flags("cod"), (True, False))
            self.assertEqual(self.flags("upi"), (False, True))
        self.write(approve_each_order=True, port=5078)
        self.assertEqual(self.flags("cod"), (False, False))
        self.assertEqual(self.flags("upi"), (False, False))

    def test_bulk_start_orders_wait_too(self):
        """Every planned bulk order is built by validate_checkout_request from the bulk body: none is auto-approved."""
        import app as appmod
        import unified_automation as ua
        client = tests_support.use_authed_client(appmod.app).test_client()
        seen = []

        def fake_run_batch(engine, brand_key, batch, order_reqs, *a, **k):
            seen.extend(order_reqs)
            batch.update(status="completed")
            return batch

        body = {"product_name": "cable", "product_url": "https://www.flipkart.com/x/p/itm1?pid=P1", "payment_method": "cod",
                "total_units": 2, "units_per_order": 1, "accounts": [1, 2], "confirm_bulk": True,
                "confirm_total_units": "2", "pause_seconds": 0}
        with self.installed(), mock.patch("bulk_runner.run_batch", side_effect=fake_run_batch), \
                mock.patch.object(ua, "_bulk_rule_check", return_value={"errors": []}):
            r = client.post("/api/automation/flipkart/bulk/start", json=body)
            self.assertIn(r.status_code, (200, 202), r.get_json())
            for _ in range(100):
                if len(seen) >= 2:
                    break
                import time
                time.sleep(0.05)
        self.assertEqual(len(seen), 2, seen)
        self.assertTrue(all(o["auto_approve_cod"] is False and o["auto_approve_pay"] is False for o in seen), seen)


class OtherOrderPathsTests(unittest.TestCase):
    def test_rebuy_leaves_approval_to_the_setting(self):
        src = (HERE / "app.py").read_text()
        body = src[src.index('def rebuy_order_route'):src.index('def invoice_order_route')]
        self.assertNotIn('"auto_approve_cod": True', body)
        self.assertNotIn('"auto_approve_pay": True', body)

    def test_gst_check_never_auto_places(self):
        src = (HERE / "price_breakdown.py").read_text()
        body = src[src.index("def start_gst_check"):]
        self.assertIn('"auto_approve_cod": False, "auto_approve_pay": False', body[:body.index("def breakdown")])


class FrontendTests(unittest.TestCase):
    SRC = (FRONTEND / "SamsungBulkBotModal.jsx").read_text()
    PANEL = (FRONTEND / "UpdatePanel.jsx").read_text()

    def test_order_window_reads_the_setting_and_counts_unknown_as_ticked(self):
        self.assertIn('fetch("/api/settings/light-mode")', self.SRC)
        self.assertIn("d.approve_each_order", self.SRC)
        self.assertRegex(self.SRC, r"approveEachDefault === null \? true")

    def test_every_buy_path_sends_both_flags_from_the_box(self):
        self.assertEqual(self.SRC.count("auto_approve_pay: !bulkRehearsal && !approveEach"), 3)
        self.assertEqual(len(re.findall(r"auto_approve_cod: [^\n]*!approveEach", self.SRC)), 3)

    def test_sidebar_toggle_saves_the_setting(self):
        self.assertIn("approve_each_order: !light?.approve_each_order", self.PANEL)
        self.assertIn("Approve each order myself (default)", self.PANEL)


@unittest.skipIf(os.environ.get("SKIP_BROWSER_TESTS"), "browser tests disabled")
class FinalStepBrowserTests(SettingsCase):
    """The flags validate_checkout_request gives an installed app, through review_guard on a real headless Chrome."""

    @classmethod
    def setUpClass(cls):
        import test_review_guard as trg
        from selenium import webdriver
        import review_guard
        cls.trg = trg
        opts = webdriver.ChromeOptions()
        opts.add_argument("--headless=new")
        opts.add_argument("--window-size=1200,900")
        cls.driver = webdriver.Chrome(options=opts)
        review_guard.install(cls.driver)

    @classmethod
    def tearDownClass(cls):
        cls.driver.quit()

    def context(self, method, **extra):
        import unified_automation as ua
        req = ua.validate_checkout_request(ua.ENGINES["flipkart"], "flipkart", {**BASES[method], **extra})
        return {"payment_method": req["payment_method"], "auto_approve_cod": req["auto_approve_cod"],
                "auto_approve_pay": req["auto_approve_pay"], "auto_approve_max_total": req["auto_approve_max_total"],
                "expected_price": 1299, "quantity": 1}

    def place(self, ctx):
        from selenium.webdriver.common.by import By
        self.driver.get(self.trg.PAGE)
        self.engine = self.trg.FakeEngine()
        self.engine.run_context = ctx
        return self.trg.ReviewGuardBrowserTests.run_in_pipeline(self, lambda: self.driver.find_element(By.ID, "place").click())

    def pending(self):
        return self.trg.ReviewGuardBrowserTests.wait_pending(self)

    def log_text(self):
        return self.trg.ReviewGuardBrowserTests.clicked(self)

    def test_installed_default_waits_for_cod_and_pay_methods(self):
        for method in ("cod", "upi", "netbanking"):
            with self.installed():
                ctx = self.context(method)
            t, out = self.place(ctx)
            pending = self.pending()
            self.assertIsNotNone(pending, f"{method}: an installed app must wait for Approve")
            self.assertNotIn("PLACED", self.log_text(), method)
            self.assertFalse(any("AUTO-APPROVED" in m for _, m in self.engine.logs), method)
            self.engine.cancel_event.set()
            t.join(10)
            self.assertNotIn("PLACED", self.log_text(), method)

    def test_installed_untick_places_cod_and_goes_to_payment(self):
        for method in ("cod", "upi"):
            with self.installed():
                ctx = self.context(method, auto_approve_cod=True, auto_approve_pay=True)
            t, out = self.place(ctx)
            t.join(10)
            self.assertTrue(out.get("ok"), (method, out))
            self.assertIn("PLACED", self.log_text(), method)
            self.assertTrue(any("AUTO-APPROVED" in m for _, m in self.engine.logs), method)

    def test_untick_never_skips_the_price_jump_stop(self):
        with self.installed():
            ctx = self.context("cod", auto_approve_cod=True)
        ctx["expected_price"] = 800  # the page total is ₹1,299: wrong item?
        t, out = self.place(ctx)
        self.assertIsNotNone(self.pending(), "a price jump must wait for a person")
        self.assertNotIn("PLACED", self.log_text())
        self.engine.cancel_event.set()
        t.join(10)

    def test_developer_default_still_places_cod(self):
        ctx = self.context("cod")
        t, out = self.place(ctx)
        t.join(10)
        self.assertTrue(out.get("ok"), out)
        self.assertIn("PLACED", self.log_text())


if __name__ == "__main__":
    unittest.main()
