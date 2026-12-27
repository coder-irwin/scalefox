"""27 Dec 2026 (edge-case review R4-F3): Mi's add-address form needs an Email Address. Account Setup saves a profile's
contact email under its store NAME ('Mi (Xiaomi)') in contact_emails.json and can link a person (people.json) whose
email is used instead. Before the fix the Mi adapter looked only under 'Mi' / 'Xiaomi' / 'xiaomi' / 'mi', so a saved
profile email was ignored (the run failed, or the one shared guest_contact.json email was typed for every profile).
No browser: only the adapter's email lookup over temp files (env overrides); nothing is contacted."""
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE)); sys.path.insert(0, str(HERE / "automation"))
import tests_support  # noqa: F401,E402
from brand_checkout.xiaomi import XiaomiAdapter  # noqa: E402


class MiContactEmailFromAccountSetup(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.files = {"SALEFOX_CONTACT_EMAILS": root / "contact_emails.json",
                      "SALEFOX_GUEST_CONTACT": root / "guest_contact.json",
                      "SALEFOX_PEOPLE_FILE": root / "people.json"}
        self.env = mock.patch.dict(os.environ, {k: str(v) for k, v in self.files.items()})
        self.env.start()

    def tearDown(self):
        self.env.stop()
        self.tmp.cleanup()

    def write(self, var, data):
        self.files[var].write_text(json.dumps(data), encoding="utf-8")

    def adapter(self, account=3):
        return XiaomiAdapter(None, lambda m, lvl="INFO": None, {"account": account})

    def test_profile_email_saved_by_account_setup_is_used(self):
        self.write("SALEFOX_CONTACT_EMAILS", {"Mi (Xiaomi)": {"3": "profile3@example.com"}})
        self.write("SALEFOX_GUEST_CONTACT", {"email": "shared@example.com"})
        self.assertEqual(self.adapter()._contact_email({}), "profile3@example.com")

    def test_linked_persons_email_is_used(self):
        self.write("SALEFOX_PEOPLE_FILE", {"people": [{"id": "P1", "email": "person@example.com",
                                                       "links": {"xiaomi": "3"}}]})
        self.write("SALEFOX_GUEST_CONTACT", {"email": "shared@example.com"})
        self.assertEqual(self.adapter()._contact_email({}), "person@example.com")

    def test_old_keys_and_guest_email_stay_fallbacks(self):
        self.write("SALEFOX_CONTACT_EMAILS", {"Xiaomi": {"3": "old-key@example.com"}})
        self.assertEqual(self.adapter()._contact_email({}), "old-key@example.com")
        self.files["SALEFOX_CONTACT_EMAILS"].unlink()
        self.write("SALEFOX_GUEST_CONTACT", {"email": "shared@example.com"})
        self.assertEqual(self.adapter()._contact_email({}), "shared@example.com")

    def test_address_and_request_email_still_come_first(self):
        self.write("SALEFOX_CONTACT_EMAILS", {"Mi (Xiaomi)": {"3": "profile3@example.com"}})
        self.assertEqual(self.adapter()._contact_email({"email": "addr@example.com"}), "addr@example.com")

    def test_another_profiles_email_is_never_used(self):
        self.write("SALEFOX_CONTACT_EMAILS", {"Mi (Xiaomi)": {"4": "profile4@example.com"}})
        self.assertEqual(self.adapter()._contact_email({}), "")


if __name__ == "__main__":
    unittest.main()
