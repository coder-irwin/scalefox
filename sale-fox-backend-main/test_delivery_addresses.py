"""Delivery address book (16 Dec 2026): validation, save / update / delete, API, matching a store's address text."""
import os, sys, tempfile, unittest
from pathlib import Path
from unittest import mock
sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent / "automation"))
import tests_support  # noqa: F401,E402
import delivery_addresses as da  # noqa: E402

GOOD = {"name": "Testraj Singh", "mobile": "+91 90000 00001", "house": "Second Floor, AB-12C, Village Samplepur",
        "area": "Samplepur Road, Testapuri", "landmark": "near Samplepur Market", "city": "New Delhi", "state": "delhi",
        "pincode": "110001", "type": "work"}


class AddressBookTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.patch = mock.patch.dict(os.environ, {"SALEFOX_ADDRESSES": str(Path(self.tmp.name) / "a.json")})
        self.patch.start()

    def tearDown(self):
        self.patch.stop()
        self.tmp.cleanup()

    def test_validate_normalises(self):
        a, errors = da.validate(GOOD)
        self.assertEqual(errors, [])
        self.assertEqual((a["mobile"], a["state"], a["type"], a["pincode"]), ("9000000001", "Delhi", "Work", "110001"))
        self.assertEqual(a["label"], "Testraj - Samplepur Road, Testapuri 110001")  # whole words, no cut

    def test_validate_refuses_bad_fields(self):
        _, errors = da.validate({**GOOD, "mobile": "12345", "pincode": "011005", "state": "Atlantis", "house": ""})
        self.assertEqual(len(errors), 4, errors)

    def test_save_update_delete(self):
        row = da.save(GOOD)
        self.assertTrue(row["id"].startswith("A-"))
        self.assertEqual(da.get(row["id"])["city"], "New Delhi")
        da.save({**GOOD, "id": row["id"], "landmark": "opposite school"})
        self.assertEqual(da.get(row["id"])["landmark"], "opposite school")
        self.assertEqual(len(da.list_all()), 1)
        self.assertTrue(da.delete(row["id"]))
        self.assertIsNone(da.get(row["id"]))
        with self.assertRaises(da.AddressError):
            da.save({**GOOD, "pincode": "12"})

    def test_chosen_address_pin_drives_the_availability_check(self):
        # 17 Dec 2026 05:13 (Croma, by eye): the product-page stock check used profile 3's own PIN, not the order's
        import unified_automation as ua
        eng = ua.ENGINES["croma"]
        saved = eng.run_context
        try:
            eng.run_context = {"account": 3, "delivery_address": {"pincode": "110001", "label": "Testapuri office"}}
            self.assertEqual(ua.delivery_pin("croma", 3), "110001")
            eng.run_context = {"account": 3}
            # no chosen address: the user's own default PIN (first saved address); never a built-in locality
            with mock.patch.dict(ua.CUSTOMER, {"pincode": ""}), \
                    mock.patch("delivery_addresses.default_pincode", return_value="400001"), \
                    mock.patch("account_setup.signin_state", return_value={}), \
                    mock.patch.object(ua, "_pins_of_same_number", return_value=[]):
                self.assertEqual(ua.delivery_pin("croma", 3), "400001")
            with mock.patch.dict(ua.CUSTOMER, {"pincode": ""}), \
                    mock.patch("delivery_addresses.default_pincode", return_value=""), \
                    mock.patch("account_setup.signin_state", return_value={"address": {"pins": ["560001"]}}):
                self.assertEqual(ua.delivery_pin("croma", 3), "560001")  # the profile's own saved address
        finally:
            eng.run_context = saved

    def test_matches_store_text(self):
        a, _ = da.validate(GOOD)
        flipkart = "Example Tradenet | SECOND FLOOR, AB-12C, VILLAGE SAMPLEPUR, Testapuri, New Delhi, Delhi, 110001"
        self.assertTrue(da.matches(a, flipkart))
        self.assertFalse(da.matches(a, "Other Person, G-1, Gali No. 01, Testpuri, New Delhi 110003"))
        self.assertFalse(da.matches(a, "Somebody, House 9, other street, New Delhi 110001"))  # same PIN, other house
        # live 16 Dec (Flipkart profile 9): the same address written differently on the store
        self.assertTrue(da.matches(a, "Example WORK Second floor Samplepur road testapuri AB-12C, testapuri, MJ 280, New Delhi 110001"))

    def test_api_and_checkout_request(self):
        from app import app
        import unified_automation as ua
        c = app.test_client()
        h = {"X-SaleFox-Token": os.environ["SALEFOX_API_TOKEN"]}
        r = c.post("/api/setup/addresses", json=GOOD, headers=h)
        self.assertEqual(r.status_code, 200, r.get_json())
        aid = r.get_json()["address"]["id"]
        self.assertEqual(c.get("/api/setup/addresses", headers=h).get_json()["addresses"][0]["id"], aid)
        self.assertEqual(c.post("/api/setup/addresses", json={**GOOD, "mobile": "1"}, headers=h).status_code, 400)
        with mock.patch.object(ua, "ADDRESS_READY", {"flipkart"}):
            req = ua.validate_checkout_request(ua.ENGINES["flipkart"], "flipkart",
                                               {"product_name": "x", "payment_method": "cod", "quantity": 1, "address_id": aid})
        self.assertEqual(req["delivery_address"]["pincode"], "110001")
        with mock.patch.object(ua, "ADDRESS_READY", {"flipkart"}), self.assertRaises(ua.CheckoutRequestError):
            ua.validate_checkout_request(ua.ENGINES["flipkart"], "flipkart",
                                         {"product_name": "x", "payment_method": "cod", "quantity": 1, "address_id": "A-none"})
        with mock.patch.object(ua, "ADDRESS_READY", {"flipkart"}), self.assertRaises(ua.CheckoutRequestError) as ctx:
            ua.validate_checkout_request(ua.ENGINES["reliance"], "reliance",  # a store not switched on: refused, nothing started
                                         {"product_name": "x", "payment_method": "upi", "quantity": 1, "address_id": aid})
        self.assertIn("not switched on for Reliance", str(ctx.exception))  # all 5 ordering stores are on since 16 Dec 21:00
        self.assertEqual(c.delete(f"/api/setup/addresses/{aid}", headers=h).status_code, 200)
        self.assertEqual(c.delete(f"/api/setup/addresses/{aid}", headers=h).status_code, 404)


if __name__ == "__main__":
    unittest.main()
