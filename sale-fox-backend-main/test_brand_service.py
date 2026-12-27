"""19 Dec 2026: brand-store Test checkout service + routes (no store contacted: a fake browser and adapter)."""
import os, sys, tempfile, time, unittest, json
from pathlib import Path
from unittest.mock import patch
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE)); sys.path.insert(0, str(HERE / "automation"))
import tests_support  # noqa: F401,E402
from brand_checkout import base, service  # noqa: E402


class FakeAdapter(base.BrandAdapter):
    key, name = "fake", "Fake"
    def open_product(self, url): return self.result("open_product", base.OK)
    def add_to_cart(self): return self.result("add_to_cart", base.OK)
    def open_cart(self): return self.result("open_cart", base.OK)
    def clean_cart(self, keep): return self.result("clean_cart", base.OK)
    def start_checkout(self): return self.result("start_checkout", base.OK)
    def sign_in_check(self): return self.result("sign_in_check", base.NEEDS_ACCOUNT, "store sign-in page", store_words="Sign in")


class SignedInAdapter(FakeAdapter):
    def sign_in_check(self): return self.result("sign_in_check", base.OK)
    def select_address(self, a): return self.result("select_address", base.OK, data={"pin": a.get("pincode")})
    def final_review(self): return self.result("final_review", base.FINAL_STEP, "Pay ₹1")


class RunnerTests(unittest.TestCase):
    def test_guest_stops_at_sign_in_and_never_reaches_address(self):
        out = base.run_checkout(FakeAdapter(None), "https://x/p", address={"pincode": "110001"})
        self.assertEqual((out["state"], out["stopped_at"]), (base.NEEDS_ACCOUNT, "sign_in_check"))
        self.assertNotIn("select_address", [s["step"] for s in out["steps"]])

    def test_signed_in_profile_goes_on_to_the_final_step(self):
        out = base.run_checkout(SignedInAdapter(None), "https://x/p", address={"pincode": "110001"})
        self.assertEqual(out["state"], base.FINAL_STEP)
        self.assertIn("select_address", [s["step"] for s in out["steps"]])

    def test_store_without_pincode_checker_does_not_stop(self):
        out = base.run_checkout(FakeAdapter(None), "https://x/p", pincode="110001")
        self.assertEqual(out["stopped_at"], "sign_in_check")

    def test_no_cart_opened_before_add_when_no_cleanup(self):
        out = base.run_checkout(FakeAdapter(None), "https://x/p")
        steps = [s["step"] for s in out["steps"]]
        self.assertLess(steps.index("add_to_cart"), steps.index("open_cart"))


class ServiceTests(unittest.TestCase):
    def test_runs_and_records_a_test_only_row(self):
        import unified_automation as ua
        engine = ua.get_engine("oppo")
        saved = []
        with patch.object(base, "adapter_for", return_value=FakeAdapter), \
             patch.object(type(engine), "record_order", lambda self, *a, **k: saved.append((a, self.run_context))):
            service.start_test("oppo", 1, "https://www.oppo.com/in/product/k14", launch=lambda acc, url: None)
            for _ in range(50):
                if service.status("oppo").get("state") == "done":
                    break
                time.sleep(0.05)
        st = service.status("oppo")
        self.assertEqual(st["result"]["state"], base.NEEDS_ACCOUNT)
        self.assertEqual(saved[0][0][1], "Needs a signed-in account")
        self.assertTrue(saved[0][1]["rehearsal"])

    def test_bad_requests(self):
        with self.assertRaises(ValueError):
            service.start_test("amazon", 1, "https://x")
        with self.assertRaises(ValueError):
            service.start_test("apple", 1, "not-a-link")

    def test_mi_alias(self):
        with patch.object(base, "adapter_for", return_value=FakeAdapter):
            service.start_test("mi", 1, "https://www.mi.com/in/product/x", launch=lambda acc, url: None)
            for _ in range(50):
                if service.status("xiaomi").get("state") == "done":
                    break
                time.sleep(0.05)
        self.assertEqual(service.status("xiaomi")["state"], "done")


class AllAdaptersRegisteredTests(unittest.TestCase):
    def test_five_adapters(self):
        for key in service.BRAND_STORES:
            self.assertIsNotNone(base.adapter_for(key), key)
        self.assertIs(base.adapter_for("mi"), base.adapter_for("xiaomi"))


class VariantFromTitleTests(unittest.TestCase):
    def test_titles_from_the_search(self):
        v = service.variant_from_title
        self.assertEqual(v("Apple iPhone 16 (White)")["colour"], "White")
        self.assertEqual((v("Galaxy S25 (Navy, 128 GB)")["colour"], v("Galaxy S25 (Navy, 128 GB)")["storage"]), ("Navy", "128 GB"))
        x = v("vivo T5 Lite 44W 5G 4GB+64GB Wave Blue")
        self.assertEqual((x["ram"], x["storage"], x["colour"]), ("4 GB", "64 GB", "Wave Blue"))
        y = v("OPPO K14 5G Icy Blue 6+256 GB")
        self.assertEqual((y["ram"], y["storage"]), ("6 GB", "256 GB"))
        self.assertEqual(y["title"], "OPPO K14 5G Icy Blue 6+256 GB")
        self.assertEqual(v(""), {})

    def test_each_store_gets_only_its_keys(self):
        v = service.variant_from_title("OPPO K14 5G Icy Blue 6+256 GB")
        self.assertEqual(service.for_store("oppo", v), {"title": "OPPO K14 5G Icy Blue 6+256 GB"})
        self.assertNotIn("title", service.for_store("vivo", v))


class EmptyCartFirstTests(unittest.TestCase):
    def test_service_empties_the_cart_before_adding(self):
        seen = []
        class A(FakeAdapter):
            def clean_cart(self, keep): seen.append(keep); return self.result("clean_cart", base.OK)
        out = base.run_checkout(A(None), "https://x/p", keep_title=base.EMPTY_CART)
        steps = [s["step"] for s in out["steps"]]
        self.assertEqual(seen, [base.EMPTY_CART])
        self.assertLess(steps.index("clean_cart"), steps.index("add_to_cart"))
        for word in ("iPhone", "Galaxy", "T5 Lite", "K14", "REDMI"):
            self.assertNotIn(word.lower(), base.EMPTY_CART.lower())


class GuestPathTests(unittest.TestCase):
    def test_guest_checkout_continues_to_the_final_step_when_allowed(self):
        class G(FakeAdapter):
            def clean_cart(self, keep): return self.result("clean_cart", base.OK)
            def sign_in_check(self): return self.result("sign_in_check", base.NEEDS_ACCOUNT, "sign-in page", guest_checkout=True)
            def continue_as_guest(self, contact): return self.result("continue_as_guest", base.OK, email=contact.get("email"))
            def select_address(self, a): return self.result("select_address", base.OK)
            def read_payment_methods(self): return self.result("read_payment_methods", base.OK, methods=["Card", "UPI"])
            def final_review(self): return self.result("final_review", base.FINAL_STEP, "Pay")
        contact = {"name": "N", "email": "e@x", "mobile": "9"}
        out = base.run_checkout(G(None), "https://x/p", address={"pincode": "110001"}, allow_guest=True, contact=contact)
        self.assertEqual(out["state"], base.FINAL_STEP)
        steps = [s["step"] for s in out["steps"]]
        self.assertLess(steps.index("continue_as_guest"), steps.index("select_address"))
        self.assertIn("read_payment_methods", steps)
        # not allowed -> stops at the sign-in page as before
        out2 = base.run_checkout(G(None), "https://x/p", address={"pincode": "110001"})
        self.assertEqual(out2["stopped_at"], "sign_in_check")


class GuestContactTests(unittest.TestCase):
    def test_contact_from_address_and_approved_email(self):
        # the guest email lives in the data root (a temp one here), never in a folder above the repository
        with tempfile.TemporaryDirectory(prefix="salefox_guest_") as root, patch.dict(os.environ, {"SALEFOX_DATA_DIR": root}):
            os.environ.pop("SALEFOX_GUEST_CONTACT", None)
            cfg = Path(root) / "accounts" / "guest_contact.json"
            self.assertIsNone(service.guest_contact({"name": "Test Person", "mobile": "9000000000"}))  # no file yet
            cfg.parent.mkdir(parents=True, exist_ok=True)
            cfg.write_text('{"email": "guest@example.com"}')
            c = service.guest_contact({"name": "Test Person", "mobile": "9000000000"})
            self.assertEqual(c, {"name": "Test Person", "email": "guest@example.com", "mobile": "9000000000"})
            self.assertIsNone(service.guest_contact({"name": "Test Person"}))
            cfg.write_text("{}")
            self.assertIsNone(service.guest_contact({"name": "Test Person", "mobile": "9000000000"}))


class PlaceUpiGateTests(unittest.TestCase):
    """19 Dec 2026: a real (unpaid UPI) order is placed only with UPI + a built adapter + the confirmed total."""
    class _Ad:
        name = "samsung"
        def __init__(self): self.pressed = 0
        def place_order_upi_qr(self, approved=False):
            self.pressed += 1
            return {"step": "place_order", "state": "AWAITING_PAYMENT", "detail": "QR shown", "store_words": "",
                    "data": {"qr_data_url": "data:image/png;base64,AAA", "order_id": "IN1"}}

    def _res(self):
        return {"state": "FINAL_STEP", "steps": [{"step": "final_review", "state": "FINAL_STEP", "detail": "",
                                                  "data": {"total": "₹74,999.00"}}]}

    def test_not_upi_never_presses(self):
        ad = self._Ad(); r = service._place_upi(ad, self._res(), "cards", "74999")
        self.assertEqual(ad.pressed, 0); self.assertEqual(r["state"], "FINAL_STEP")

    def test_total_mismatch_never_presses(self):
        ad = self._Ad(); r = service._place_upi(ad, self._res(), "upi", "70000")
        self.assertEqual(ad.pressed, 0); self.assertIn("does not match", r["detail"])
        ad2 = self._Ad(); service._place_upi(ad2, self._res(), "upi", ""); self.assertEqual(ad2.pressed, 0)

    def test_matching_total_places_once_and_returns_qr(self):
        ad = self._Ad(); r = service._place_upi(ad, self._res(), "upi", "₹74,999")
        self.assertEqual(ad.pressed, 1); self.assertEqual(r["state"], "AWAITING_PAYMENT")
        self.assertTrue(r["qr"].startswith("data:image")); self.assertEqual(r["order_id"], "IN1")

    def test_store_without_upi_end(self):
        class NoEnd: name = "vivo"
        r = service._place_upi(NoEnd(), self._res(), "upi", "74999")
        self.assertIn("not built", r["detail"])


if __name__ == "__main__":
    unittest.main()
