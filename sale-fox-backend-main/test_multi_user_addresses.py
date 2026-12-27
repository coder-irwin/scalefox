"""19 Dec 2026 multi-user step 1 (docs/MULTI_USER_DESIGN.md): delivery addresses are owned; a client sees, changes,
deletes and orders with only their own; the admin all; old rows (no owner) are the admin's."""
import json, os, sys, tempfile, unittest
from pathlib import Path
from unittest import mock
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE)); sys.path.insert(0, str(HERE / "automation"))
import tests_support  # noqa: F401,E402

ADMIN = {"username": "admin", "role": "admin"}
A = {"username": "asha", "role": "client"}
B = {"username": "bilal", "role": "client"}
ADDR = {"label": "Office", "name": "Test Person", "mobile": "9000000000", "house": "AB-12C", "area": "Samplepur", "city": "New Delhi",
        "state": "Delhi", "pincode": "110001"}


class AddressOwnershipTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.file = Path(self.tmp) / "addresses.json"
        import delivery_addresses as da
        self.da = da
        self.patch = mock.patch.object(da, "path", return_value=self.file)
        self.patch.start()

    def tearDown(self):
        self.patch.stop()

    def _save(self, user, **over):
        try:
            return self.da.save({**ADDR, **over}, user)
        except self.da.AddressError as exc:  # the validator may want other field names: show them
            self.fail(f"address not accepted: {exc}")

    def test_owner_set_and_lists_are_separate(self):
        a = self._save(A)
        b = self._save(B, label="Home")
        self.assertEqual(a["owner"], "asha")
        self.assertEqual([x["id"] for x in self.da.list_for(A)], [a["id"]])
        self.assertEqual([x["id"] for x in self.da.list_for(B)], [b["id"]])
        self.assertEqual(len(self.da.list_for(ADMIN)), 2)

    def test_client_cannot_use_change_or_delete_anothers_address(self):
        b = self._save(B)
        self.assertIsNone(self.da.get_for(b["id"], A))
        with self.assertRaises(self.da.AddressError):
            self.da.save({**ADDR, "id": b["id"], "label": "hijack"}, A)
        self.assertFalse(self.da.delete(b["id"], A))
        self.assertTrue(self.da.delete(b["id"], B))

    def test_old_rows_without_owner_belong_to_admin(self):
        self.file.write_text(json.dumps([{**ADDR, "id": "A-old"}]))
        self.assertEqual(self.da.list_for(A), [])
        self.assertEqual([x["id"] for x in self.da.list_for(ADMIN)], ["A-old"])
        self.assertIsNotNone(self.da.get_for("A-old", ADMIN))

    def test_admin_edit_keeps_the_owner(self):
        a = self._save(A)
        out = self.da.save({**ADDR, "id": a["id"], "label": "Office 2"}, ADMIN)
        self.assertEqual(out["owner"], "asha")


if __name__ == "__main__":
    unittest.main()
