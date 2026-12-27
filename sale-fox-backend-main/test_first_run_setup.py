"""Public app step 11 (27 Dec 2026): guided first-run setup state and field validation (CVV rule: test_cvv_saved.py).

Everything runs on temporary files (settings.json, accounts.json, cards file, sign-in file); no store or browser is
opened. Run: python -m unittest test_first_run_setup
"""
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent / "automation"))

import tests_support  # noqa: E402,F401  (test token + throwaway data root)
import account_setup as a  # noqa: E402
from accounts import gst_check_char  # noqa: E402

GSTIN = "07ABCDE1234F1Z"
GSTIN += gst_check_char(GSTIN)
CLIENT = {"username": "clientone", "role": "client"}


class TempRoot(unittest.TestCase):
    """A fresh data root per test; every file the setup code touches points inside it."""

    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="s11_"))
        (self.root / "cards").mkdir()
        self.cards = self.root / "cards" / "cards.local.json"
        self.settings = self.root / "settings.json"
        self.env = patch.dict(os.environ, {
            "SALEFOX_DATA_DIR": str(self.root), "AUTOMATION_ACCOUNTS_FILE": str(self.root / "accounts.json"),
            "AUTOMATION_CARDS_FILE": str(self.cards), "SALEFOX_SETTINGS_FILE": str(self.settings),
            "SALEFOX_ADDRESSES": str(self.root / "addresses.json"), "SALEFOX_MAIL_ENV": str(self.root / "mail.env"),
            "SALEFOX_PEOPLE_FILE": str(self.root / "people.json"),
            "SALEFOX_CONTACT_EMAILS": str(self.root / "contact_emails.json")})
        self.env.start()
        self.patches = [patch.object(a, "CARDS_LOCAL", self.cards), patch.object(a, "SIGNIN_FILE", self.root / "signin.json"),
                        patch.object(a, "TEST_CARDS", self.root / "no_dummy_cards.json"),
                        patch.object(a, "single_user_mode", return_value=True)]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in self.patches:
            p.stop()
        self.env.stop()

    def write_accounts(self, data):
        (self.root / "accounts.json").write_text(json.dumps(data), encoding="utf-8")

    def client(self):
        from app import app
        app.config.update(TESTING=True)
        return tests_support.use_authed_client(app).test_client()


# ------------------------------------------------------------------------------------------------- CVV
# 27 Dec 2026 (owner, Phase B): the CVV is now SAVED with the card; the old "CVV never stored / migration" tests were
# replaced on purpose by test_cvv_saved.py (saved, loaded, validated, masked in logs, never in bundles or bulk rows).


# ------------------------------------------------------------------------------------------------- validation
class ValidationTests(TempRoot):
    def test_validate_field_rules(self):
        good = {"phone": ["9876543210", "+91 98765 43210", "919876543210"], "email": ["a.b@mail.example.in"],
                "pin": ["110001", "560 034"], "gstin": [GSTIN, GSTIN.lower()], "expiry": ["12/39", "12/2039"],
                "card_number": ["4111 1111 1111 1111", "378282246310005"]}
        bad = {"phone": ["98765", "1234567890", "98765432101"], "email": ["a@b", "nope", ""],
               "pin": ["011001", "11001", "1100011"], "gstin": [GSTIN[:-1] + ("A" if GSTIN[-1] != "A" else "B"), "07ABC"],
               "expiry": ["01/20", "13/30", "1"], "card_number": ["4111111111111112", "4111"]}
        for kind, values in good.items():
            for v in values:
                self.assertEqual(a.validate_field(kind, v), {"kind": kind, "ok": True, "message": ""}, (kind, v))
        for kind, values in bad.items():
            for v in values:
                r = a.validate_field(kind, v)
                self.assertFalse(r["ok"], (kind, v))
                self.assertTrue(r["message"] and r["message"][0].isupper(), r)
        self.assertIn("expired", a.validate_field("expiry", "01/20")["message"])
        self.assertIn("15 characters", a.validate_field("gstin", "07ABC")["message"])
        self.assertIn("starts with 6, 7, 8 or 9", a.validate_field("phone", "1234567890")["message"])
        with self.assertRaises(a.SetupError):
            a.validate_field("cvv", "123")

    def test_login_rules_per_store(self):
        self.assertTrue(a.validate_field("login", "a@example.com", "amazon")["ok"])
        self.assertTrue(a.validate_field("login", "9876543210", "croma")["ok"])
        r = a.validate_field("login", "a@example.com", "croma")
        self.assertFalse(r["ok"])
        self.assertIn("mobile number + OTP", r["message"])
        self.assertFalse(a.validate_field("login", "", "amazon")["ok"])
        # saving keeps older data (a warning, not an error) so an existing email login is never lost
        _, errors, warnings = a.validate_profiles("croma", [{"account": 1, "login": "a@example.com"}])
        self.assertEqual(errors, [])
        self.assertTrue(any("mobile number + OTP" in w for w in warnings))
        _, errors, _ = a.validate_profiles("amazon", [{"account": 1, "login": "12345"}])
        self.assertIn("10-digit mobile number (starting 6-9)", errors[0])

    def test_card_messages(self):
        _, errors = a.validate_cards([{"name": "T U", "number": "4111111111111111", "expiry": "01/20"}])
        self.assertIn("expired", errors[0])
        _, errors = a.validate_cards([{"name": "T U", "number": "4111 1111", "expiry": "12/30"}])
        self.assertIn("12-19 digits", errors[0])
        _, errors = a.validate_cards([{"name": "T U", "number": "4111111111111112", "expiry": "12/30"}])
        self.assertIn("not valid", errors[0])

    def test_validate_route(self):
        c = self.client()
        r = c.post("/api/setup/validate", json={"kind": "pin", "value": "01234"})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.get_json()["ok"], False)
        self.assertTrue(c.post("/api/setup/validate", json={"kind": "gstin", "value": GSTIN}).get_json()["ok"])
        self.assertFalse(c.post("/api/setup/validate", json={"kind": "login", "value": "x@y.com", "store": "Reliance Digital"}).get_json()["ok"])
        self.assertEqual(c.post("/api/setup/validate", json={"kind": "nope", "value": "1"}).status_code, 400)
        self.assertEqual(c.post("/api/setup/validate", data="x").status_code, 400)
        # the existing save routes give the same messages
        r = c.put("/api/setup/cards", json={"cards": [{"name": "T U", "number": "4111111111111111", "expiry": "01/20"}]})
        self.assertEqual(r.status_code, 400)
        self.assertIn("expired", r.get_json()["error"])
        r = c.post("/api/setup/addresses", json={"name": "Test Person", "mobile": "98765", "house": "Flat 1", "area": "Main Road",
                                                 "city": "Delhi", "state": "Delhi", "pincode": "0110"})
        self.assertEqual(r.status_code, 400)
        self.assertIn("6-digit PIN", r.get_json()["error"])
        self.assertIn("10-digit mobile", r.get_json()["error"])


# ------------------------------------------------------------------------------------------------- first-run wizard
class FirstRunTests(TempRoot):
    def test_empty_data_root_opens_the_wizard(self):
        s = a.first_run_state()
        self.assertTrue(s["first_run"] and s["show_wizard"])
        self.assertEqual(s["wizard"]["status"], "not_started")
        self.assertEqual(s["steps"], ["welcome", "stores", "profiles", "signin", "addresses", "cards", "gst", "done"])
        self.assertEqual(len(s["stores"]), 10)
        self.assertTrue(next(x for x in s["stores"] if x["key"] == "croma")["mobile_only"])
        self.assertFalse(s["advanced"])
        self.assertFalse(a.first_run_state(CLIENT)["show_wizard"])  # a client user never gets the owner's wizard

    def test_progress_is_saved_resumable_and_additive(self):
        self.settings.write_text(json.dumps({"schema_version": 1, "port": 5077, "host": "127.0.0.1", "created_at": "x"}))
        a.save_first_run({"step": "stores", "stores": ["amazon", "croma"]})
        self.write_accounts({"amazon": [{"account": 1, "email": "9876543210"}]})  # profiles exist now
        s = a.first_run_state()
        self.assertTrue(s["show_wizard"])                       # still in progress -> resumes where it was
        self.assertFalse(s["first_run"])
        self.assertEqual((s["wizard"]["status"], s["wizard"]["step"], s["wizard"]["stores"]),
                         ("in_progress", "stores", ["amazon", "croma"]))
        a.save_first_run({"step": "cards", "skipped": ["addresses"], "completed": ["welcome", "stores", "profiles", "signin"]})
        saved = json.loads(self.settings.read_text())
        self.assertEqual((saved["schema_version"], saved["port"], saved["host"], saved["created_at"]), (1, 5077, "127.0.0.1", "x"))
        self.assertEqual(saved["setup_wizard"]["skipped"], ["addresses"])
        a.save_first_run({"status": "done", "step": "done"})
        self.assertFalse(a.first_run_state()["show_wizard"])
        a.save_first_run({"restart": True})                     # "run the guided setup again" from Account Setup
        s = a.first_run_state()
        self.assertTrue(s["show_wizard"])
        self.assertEqual((s["wizard"]["step"], s["wizard"]["skipped"]), ("welcome", []))
        self.assertEqual(json.loads(self.settings.read_text())["port"], 5077)

    def test_dismissed_wizard_stays_closed_and_profiles_skip_it(self):
        a.save_first_run({"status": "dismissed"})
        self.assertFalse(a.first_run_state()["show_wizard"])
        self.settings.unlink()
        self.write_accounts({"flipkart": [{"account": 1, "email": "a@example.com"}]})
        self.assertFalse(a.first_run_state()["show_wizard"])    # an existing install with profiles is never interrupted

    def test_schema_version_added_when_missing_and_bad_input_refused(self):
        a.save_first_run({"advanced": True})
        saved = json.loads(self.settings.read_text())
        self.assertEqual((saved["schema_version"], saved["show_advanced_setup"]), (1, True))
        self.assertTrue(a.first_run_state()["advanced"])
        for bad in ({"step": "nope"}, {"status": "x"}, {"stores": ["myntra"]}, {"skipped": "cards"}, {"advanced": "yes"}):
            with self.assertRaises(a.SetupError, msg=bad):
                a.save_first_run(bad)
        with self.assertRaises(PermissionError):
            a.save_first_run({"step": "cards"}, CLIENT)
        self.settings.write_text("not json")
        self.assertEqual(a.first_run_state()["wizard"]["status"], "not_started")  # a broken file never blocks the app

    def test_advanced_defaults_on_when_client_users_exist(self):
        with patch.object(a, "single_user_mode", return_value=False):
            self.assertTrue(a.show_advanced())
            a.save_first_run({"advanced": False})
            self.assertFalse(a.show_advanced())                   # the toggle wins

    def test_routes(self):
        c = self.client()
        r = c.get("/api/setup/first-run")
        self.assertEqual(r.status_code, 200)
        self.assertTrue(r.get_json()["show_wizard"])
        r = c.put("/api/setup/first-run", json={"step": "profiles", "stores": ["amazon"]})
        self.assertEqual(r.status_code, 200, r.get_json())
        self.assertEqual(r.get_json()["wizard"]["step"], "profiles")
        self.assertEqual(c.put("/api/setup/first-run", json={"step": "bogus"}).status_code, 400)
        self.assertEqual(c.put("/api/setup/first-run", data="x").status_code, 400)
        import app as appmod
        with patch.object(appmod, "_user", return_value=CLIENT):
            self.assertEqual(c.put("/api/setup/first-run", json={"step": "cards"}).status_code, 403)
            self.assertFalse(c.get("/api/setup/first-run").get_json()["show_wizard"])
        o = c.get("/api/setup/overview").get_json()
        self.assertEqual(o["ui"], {"advanced": False, "single_user": True})

    def test_counts_follow_the_saved_setup(self):
        self.write_accounts({"amazon": [{"account": 1, "email": "9876543210"}], "croma": [{"account": 2, "email": "9876543211"}]})
        a._set_signin("amazon", 1, signed_in=True)
        a.save_cards([{"label": "Biz", "name": "TEST USER", "number": "4000123412341234", "expiry": "12/30"}])
        counts = a.first_run_state()["counts"]
        self.assertEqual((counts["profiles"], counts["signed_in"], counts["cards"]), (2, 1, 1))
        self.assertEqual(counts["by_store"]["croma"], 1)


if __name__ == "__main__":
    unittest.main()
