"""H9 fix F10 (28 Dec 2026): Samsung's guest address form requires a Floor (dropdown 'Ground Floor' ... '100th Floor')
but the address book had no Floor field, and the refusal told the user to "give address['floor']".

Samsung's form has no neutral choice (every option is a real floor), so the app does not guess one: the address book
gets an optional "Floor (optional)" field (validated so Samsung can always read it), Samsung keeps reading a floor
written in the house line, and when neither is there the message says in plain words where to add it.
No browser: a fake driver stands in for the checkout page (the floor check runs before anything is typed)."""
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE)); sys.path.insert(0, str(HERE / "automation"))
import tests_support  # noqa: F401,E402
import delivery_addresses as da  # noqa: E402
from brand_checkout.base import FAILED  # noqa: E402
from brand_checkout.samsung import SamsungAdapter  # noqa: E402

GOOD = {"name": "Testraj Singh", "mobile": "9000000001", "house": "AB-12C, Village Samplepur",
        "area": "Samplepur Road, Testapuri", "city": "New Delhi", "state": "Delhi", "pincode": "110001", "type": "Home"}
OK_FLOORS = ("2", "2nd", "Ground", "ground floor", "Floor 3", "3rd Floor", "0", "100", "Second", "12th floor", "flr 4")
BAD_FLOORS = ("Basement", "top", "101", "2-3", "B-12")


class FakeDriver:
    current_url = "https://shop.example/in/checkout/one?step=CHECKOUT_STEP_CONTACT_INFO"

    def execute_script(self, *a, **k):
        return None


class FloorField(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.env = mock.patch.dict(os.environ, {"SALEFOX_ADDRESSES": str(Path(self.tmp.name) / "a.json")})
        self.env.start()

    def tearDown(self):
        self.env.stop()
        self.tmp.cleanup()

    def test_floor_is_optional_and_kept(self):
        a, errors = da.validate(GOOD)
        self.assertEqual((errors, a["floor"]), ([], ""))
        saved = da.save({**GOOD, "floor": " 2nd  Floor "})
        self.assertEqual(saved["floor"], "2nd Floor")
        self.assertEqual(da.get(saved["id"])["floor"], "2nd Floor")

    def test_every_accepted_floor_is_one_samsung_can_choose(self):
        adapter = SamsungAdapter(FakeDriver())
        for floor in OK_FLOORS:
            a, errors = da.validate({**GOOD, "floor": floor})
            self.assertEqual(errors, [], floor)
            label, _ = adapter._floor_from(a)
            self.assertTrue(label and label.endswith("Floor"), (floor, label))

    def test_unreadable_floor_is_refused_in_plain_words(self):
        for floor in BAD_FLOORS:
            _, errors = da.validate({**GOOD, "floor": floor})
            self.assertEqual(len(errors), 1, (floor, errors))
            self.assertIn("floor", errors[0].lower())
            self.assertNotIn("[", errors[0])


class SamsungMessage(unittest.TestCase):
    def select(self, **address):
        a = SamsungAdapter(FakeDriver())
        with mock.patch.object(SamsungAdapter, "_address_form_settled", return_value={}):
            return a.select_address({**GOOD, **address})

    def test_no_floor_message_is_plain(self):
        r = self.select()
        self.assertEqual(r.state, FAILED)
        self.assertIn("Samsung needs the floor: add it to this address in Account Setup", r.detail)
        for internal in ("address[", "['floor']", "address's floor"):
            self.assertNotIn(internal, r.detail)

    def test_unclear_floor_message_is_plain(self):
        r = self.select(house="12 floor, Village Samplepur")
        self.assertEqual(r.state, FAILED)
        self.assertIn("Account Setup", r.detail)
        self.assertIn("'12 floor'", r.detail)
        self.assertNotIn("address[", r.detail)

    def test_floor_field_is_used(self):
        a = SamsungAdapter(FakeDriver())
        self.assertEqual(a._floor_from({**GOOD, "floor": "Ground"}), ("Ground Floor", ""))
        self.assertEqual(a._floor_from({**GOOD, "house": "Second Floor, AB-12C"}), ("2nd Floor", "Second Floor"))


if __name__ == "__main__":
    unittest.main()
