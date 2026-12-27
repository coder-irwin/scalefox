"""Public app step 11 (27 Dec 2026): guided first-run setup state, CVV removal + migration, field validation.

Everything runs on temporary files (settings.json, accounts.json, cards file, sign-in file); no store or browser is
opened. Run: python -m unittest test_first_run_setup
"""
import json
import logging
import os
import stat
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


# ------------------------------------------------------------------------------------------------- CVV never stored
class CvvRemovalTests(TempRoot):
    OLD = [{"label": "Biz Visa", "name": "TEST USER", "number": "4000123412341234", "expiry": "12/30", "cvv": "987",  # scan-secrets: allow (fake test value)
            "brand": "Visa"},
           {"label": "Old Amex", "last4": "1005", "cvc": "4321"},  # scan-secrets: allow (fake test value)
           {"label": "Dummy", "number": "4111111111111111", "expiry": "12/30", "cvv": "123", "test": True},
           {"label": "No CVV", "last4": "5678"}]

    def test_migration_drops_saved_cvvs_on_load_and_logs_no_value(self):
        self.cards.write_text(json.dumps(self.OLD), encoding="utf-8")
        self.cards.chmod(0o644)
        backup = self.cards.with_name(self.cards.name + ".bak-20261216-120000")
        backup.write_text(json.dumps(self.OLD), encoding="utf-8")
        with self.assertLogs("account-setup", level=logging.WARNING) as logs:
            shown = a.list_cards()                                   # load = migration
        raw = self.cards.read_text()
        for secret in ("987", "4321", '"cvv"', '"cvc"'):
            self.assertNotIn(secret, raw)
            self.assertNotIn(secret, backup.read_text())             # the old backup copy is cleaned too
        if sys.platform != "win32":  # Windows: icacls instead of mode bits (test_private_files)
            self.assertEqual(stat.S_IMODE(self.cards.stat().st_mode), 0o600)
        kept = json.loads(raw)
        self.assertEqual([c.get("label") for c in kept], ["Biz Visa", "Old Amex", "Dummy", "No CVV"])
        self.assertEqual(kept[0]["number"], "4000123412341234")      # the number stays: the app can still type the card
        self.assertEqual(kept[0]["expiry"], "12/30")
        said = "\n".join(logs.output)
        self.assertIn("Removed a saved CVV from 3 card(s)", said)
        for secret in ("987", "4321", "123"):
            self.assertNotIn(secret, said)                           # counts only, never a value
        self.assertTrue(all(c["cvv_saved"] is False and "cvv" not in c for c in shown))
        self.assertEqual(a.migrate_cards_file(), 0)                  # idempotent

    def test_migration_at_app_start(self):
        self.cards.write_text(json.dumps(self.OLD), encoding="utf-8")
        with patch.dict(os.environ, {"AUTOMATION_CARDS_FILE": ""}):
            os.environ.pop("AUTOMATION_CARDS_FILE")
            with self.assertLogs("account-setup", level=logging.WARNING) as logs:
                a.load_saved_settings()
        self.assertIn("Removed a saved CVV from 3 card(s)", "\n".join(logs.output))
        self.assertNotIn("cvv", self.cards.read_text())

    def test_migration_on_save_and_cvv_in_request_ignored(self):
        self.cards.write_text(json.dumps(self.OLD[:1]), encoding="utf-8")
        out = a.save_cards([{"label": "Biz Visa", "last4": "1234", "name": "TEST USER"},
                            {"label": "New", "name": "TEST USER", "number": "5555555555554444", "expiry": "11/29",
                             "cvv": "707"}])  # scan-secrets: allow (fake test value)
        self.assertEqual(out["notice"], a.CVV_NOT_SAVED_NOTICE)
        raw = self.cards.read_text()
        self.assertNotIn("707", raw)
        self.assertNotIn("987", raw)
        self.assertNotIn("cvv", raw)
        stored = {c["last4"]: c for c in json.loads(raw)}
        self.assertEqual(stored["1234"]["number"], "4000123412341234")  # number kept from the old file
        for b in self.cards.parent.glob(self.cards.name + ".bak-*"):    # the backup taken before the write is clean
            self.assertNotIn("987", b.read_text())
            if sys.platform != "win32":  # Windows: icacls instead of mode bits (test_private_files)
                self.assertEqual(stat.S_IMODE(b.stat().st_mode), 0o600)
        self.assertNotIn("notice", a.save_cards([{"label": "New", "last4": "4444", "name": "TEST USER"}]))

    def test_repository_dummy_cards_are_never_rewritten(self):
        dummy = self.root / "dummy_cards.json"
        dummy.write_text(json.dumps(self.OLD[2:3]), encoding="utf-8")
        with patch.object(a, "TEST_CARDS", dummy), patch.dict(os.environ, {"AUTOMATION_CARDS_FILE": str(dummy)}):
            a.migrate_cards_file()
        self.assertIn('"cvv": "123"', dummy.read_text())

    def test_bad_cards_file_is_left_alone(self):
        self.cards.write_text("{not json", encoding="utf-8")
        with self.assertLogs("account-setup", level=logging.WARNING):
            self.assertEqual(a.migrate_cards_file(), 0)
        self.assertEqual(self.cards.read_text(), "{not json")

    def test_checkout_gets_the_cvv_from_the_order_request_only(self):
        """The order window's CVV (run_context card_cvv) reaches the card; with none, the card is not 'full' and the
        payment code hands the CVV box to the person or says the card cannot be typed (base_payment)."""
        a.save_cards([{"label": "Biz", "name": "TEST USER", "number": "4000123412341234", "expiry": "12/30", "cvv": "999"}])
        from payment_systems.base_payment import card_has_full_details, get_configured_card, load_cards
        cards = load_cards()
        self.assertEqual([c["cvv"] for c in cards], [""])

        class Typed:
            run_context = {"card_cvv": "321"}
            imported_cards = []

        class Nothing:
            run_context = {}
            imported_cards = []
        typed = get_configured_card(Typed(), 0)
        self.assertEqual((typed["cvv"], typed["number"], card_has_full_details(typed)), ("321", "4000123412341234", True))
        self.assertFalse(card_has_full_details(get_configured_card(Nothing(), 0)))
        self.assertNotIn("321", self.cards.read_text())             # the per-order CVV is never written

    def test_request_without_cvv_is_refused_with_a_clear_message_by_the_order_window_rule(self):
        """The order window's start check (SamsungBulkBotModal handleFillStart) needs the CVV whenever cvv_saved is
        false; the setup API now always reports cvv_saved false for every card."""
        a.save_cards([{"label": "Biz", "name": "TEST USER", "number": "4000123412341234", "expiry": "12/30"}])
        import unified_automation as ua
        engine = ua.ENGINES["amazon"]
        with patch.object(engine, "imported_cards", []):
            cards = engine.get_config()["cards"]                 # what the order window reads
        self.assertEqual([(c["last4"], c["full_details"], c["cvv_saved"]) for c in cards], [("1234", True, False)])
        self.assertTrue(all(c["cvv_saved"] is False for c in a.list_cards()))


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
