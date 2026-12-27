"""Cash on Delivery auto-approve (14 Dec 2026, owner request): a COD order places by itself only when every detail
checks out at the final step; otherwise it waits. Real headless Chrome on the local guard page (total ₹1,299)."""
import os, sys, unittest
from pathlib import Path
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE / "automation"))
import review_guard  # noqa: E402
import test_review_guard as trg  # noqa: E402
PAGE, FakeEngine = trg.PAGE, trg.FakeEngine
from selenium.webdriver.common.by import By  # noqa: E402


class CodBlockersTests(unittest.TestCase):
    def test_all_details_present(self):
        self.assertEqual(review_guard.cod_auto_blockers({"payment_method": "cod", "expected_price": 1299}, 1299.0, None), [])

    def test_each_missing_detail_blocks(self):
        self.assertTrue(review_guard.cod_auto_blockers({"payment_method": "upi", "expected_price": 1299}, 1299.0, None))
        self.assertTrue(review_guard.cod_auto_blockers({"payment_method": "cod", "expected_price": 1299}, None, None))
        self.assertEqual(review_guard.cod_auto_blockers({"payment_method": "cod"}, 1299.0, None), [])  # 15 Dec: no searched price is fine
        self.assertTrue(review_guard.cod_auto_blockers({"payment_method": "cod", "expected_price": 800}, 1299.0, "PRICE CHECK"))


class CodRequestTests(unittest.TestCase):
    """These are the DEVELOPER defaults, so developer mode is pinned: no SCALEFOX_HOME (the installed-app signal;
    .github/workflows/support/run_tests.py sets it for every run, which turns approve_each_order ON) and an empty
    settings file of its own (a saved approve_each_order would win too)."""

    def setUp(self):
        import tempfile
        from unittest import mock
        tmp = Path(tempfile.mkdtemp(prefix="cod_auto_"))
        self.addCleanup(__import__("shutil").rmtree, tmp, True)
        env = mock.patch.dict(os.environ, {"SALEFOX_SETTINGS_FILE": str(tmp / "settings.json")})
        env.start()
        self.addCleanup(env.stop)
        os.environ.pop("SCALEFOX_HOME", None)  # restored by env.stop()
        import light_mode
        self.assertFalse(light_mode.approve_each_order(), "developer mode must be in effect for these tests")

    def test_flag_kept_only_for_cod(self):
        import unified_automation as ua
        engine = ua.ENGINES["flipkart"]
        req = ua.validate_checkout_request(engine, "flipkart", {"product_name": "x", "payment_method": "cod", "quantity": 1,
                                                                "auto_approve_cod": True})
        self.assertTrue(req["auto_approve_cod"])
        req = ua.validate_checkout_request(engine, "flipkart", {"product_name": "x", "payment_method": "upi", "quantity": 1,
                                                                "auto_approve_cod": True, "upi_id": "name@okaxis"})
        self.assertFalse(req["auto_approve_cod"])

    def test_other_methods_need_no_approval_by_default(self):
        import unified_automation as ua
        req = ua.validate_checkout_request(ua.ENGINES["flipkart"], "flipkart", {"product_name": "x", "payment_method": "upi",
                                                                                "quantity": 1})
        self.assertTrue(req["auto_approve_pay"])
        self.assertFalse(req["auto_approve_cod"])
        req = ua.validate_checkout_request(ua.ENGINES["flipkart"], "flipkart", {"product_name": "x", "payment_method": "upi",
                                                                                "quantity": 1, "auto_approve_pay": False})
        self.assertFalse(req["auto_approve_pay"])

    def test_cod_needs_no_approval_by_default(self):
        """15 Dec 2026 (owner): COD = direct order on every store; only an explicit false keeps the approval step."""
        import unified_automation as ua
        for store in ("flipkart", "amazon", "jiomart"):  # Croma and Reliance offer no COD at all
            engine = ua.ENGINES[store]
            try:
                req = ua.validate_checkout_request(engine, store, {"product_name": "x", "payment_method": "cod", "quantity": 1})
            except ua.CheckoutRequestError as exc:
                if "switched off" in str(exc):  # the test setup turns some stores' checkout off
                    continue
                raise
            self.assertTrue(req["auto_approve_cod"], store)
            req = ua.validate_checkout_request(engine, store, {"product_name": "x", "payment_method": "cod", "quantity": 1,
                                                               "auto_approve_cod": False})
            self.assertFalse(req["auto_approve_cod"], store)


@unittest.skipIf(os.environ.get("SKIP_BROWSER_TESTS"), "browser tests disabled")
class CodGuardBrowserTests(trg.ReviewGuardBrowserTests):
    def _place(self, ctx):
        self.engine = FakeEngine(); self.engine.run_context = ctx
        return self.run_in_pipeline(lambda: self.driver.find_element(By.ID, "place").click())

    def test_cod_places_when_everything_checks_out(self):
        t, out = self._place({"payment_method": "cod", "auto_approve_cod": True, "expected_price": 1299, "quantity": 1})
        t.join(10)
        self.assertTrue(out.get("ok"), out)
        self.assertIn("PLACED", self.clicked())
        self.assertTrue(any("AUTO-APPROVED (Cash on Delivery" in m for _, m in self.engine.logs))

    def test_cod_waits_on_price_jump(self):
        t, out = self._place({"payment_method": "cod", "auto_approve_cod": True, "expected_price": 800, "quantity": 1})
        self.assertIsNotNone(self.wait_pending(), "a price jump must wait for a person")
        self.assertNotIn("PLACED", self.clicked())
        self.engine.cancel_event.set(); t.join(10)

    def test_cod_places_without_searched_price(self):
        t, out = self._place({"payment_method": "cod", "auto_approve_cod": True, "quantity": 1})
        t.join(10)
        self.assertTrue(out.get("ok"), out)
        self.assertIn("PLACED", self.clicked())

    def test_upi_goes_straight_to_payment(self):
        """16 Dec 2026 (owner, showcase): UPI / net banking / cards need no approval either."""
        for method in ("upi", "netbanking", "cards"):
            self.driver.get(PAGE)
            t, out = self._place({"payment_method": method, "auto_approve_pay": True, "expected_price": 1299, "quantity": 1})
            t.join(10)
            self.assertTrue(out.get("ok"), (method, out))
            self.assertIn("PLACED", self.clicked(), method)
            self.assertTrue(any("straight to payment" in m for _, m in self.engine.logs), method)

    def test_price_jump_still_stops_upi(self):
        t, out = self._place({"payment_method": "upi", "auto_approve_pay": True, "expected_price": 800, "quantity": 1})
        self.assertIsNotNone(self.wait_pending(), "a price jump (wrong item?) must not go on by itself")
        self.assertNotIn("PLACED", self.clicked())
        self.engine.cancel_event.set(); t.join(10)

    def test_rehearsal_never_places(self):
        for ctx in ({"payment_method": "cod", "auto_approve_cod": True, "expected_price": 1299, "quantity": 1, "rehearsal": True},
                    {"auto_approve_max_total": 5000, "rehearsal": True}):
            self.driver.get(PAGE)
            t, out = self._place(ctx)
            t.join(15)
            self.assertNotIn("PLACED", self.clicked(), ctx)


for _name in dir(trg.ReviewGuardBrowserTests):  # run only the COD tests here (the base tests run in test_review_guard)
    if _name.startswith("test_") and _name not in CodGuardBrowserTests.__dict__:
        setattr(CodGuardBrowserTests, _name, None)


if __name__ == "__main__":
    unittest.main()
