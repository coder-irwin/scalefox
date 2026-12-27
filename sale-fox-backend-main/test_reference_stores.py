"""Audit bug #1 (S1): only the ordering stores may order. 19 Dec 2026 (Phase 2 brand-store checkout): Samsung and Apple
order too (brand pipeline); 23 Dec 2026: vivo too (signed-in profiles); OPPO is not ordering yet. The payment-systems list offers only the ordering stores and a
checkout start on any other store (or with a method the store cannot take) is refused before anything is launched.
Nothing is contacted."""
import unittest
import tests_support  # noqa: F401
from app import app


class ReferenceStoresTests(unittest.TestCase):
    def setUp(self):
        self.client = tests_support.use_authed_client(app).test_client()

    def test_payment_systems_lists_only_ordering_stores(self):
        ids = {s["id"] for s in self.client.get("/api/payment-systems").get_json()["stores"]}
        self.assertEqual(ids, {"amazon", "flipkart", "jiomart", "croma", "reliance", "samsung", "apple", "vivo", "xiaomi", "oppo"})  # 23 Dec: Mi ordering; 24 Dec: OPPO ordering

    def test_checkout_start_on_a_store_not_ordering_is_refused(self):
        # 24 Dec 2026: OPPO orders now (owner), so every engine is an ordering store; a store the app does not have
        # at all must still be refused before anything runs.
        r = self.client.post("/api/automation/nokia/start", json={
            "product_name": "Nokia G42", "payment_method": "upi",
            "quantity": 1, "account": 1})
        self.assertIn(r.status_code, (404, 405, 409), r.get_json() if r.is_json else r.status_code)

    def test_brand_store_refuses_a_method_it_cannot_take(self):
        for store in ("samsung", "apple", "vivo"):   # no Cash on Delivery on these stores (19 / 23 Dec 2026)
            r = self.client.post(f"/api/automation/{store}/start", json={
                "product_name": "Galaxy M06", "product_url": "https://shop.vivo.com/in/x" if store == "vivo" else f"https://www.{store}.com/x", "payment_method": "cod",
                "quantity": 1, "account": 1})
            self.assertEqual(r.status_code, 400, (store, r.get_json()))
            self.assertIn("not available", r.get_json().get("error", ""))


if __name__ == "__main__":
    unittest.main()
