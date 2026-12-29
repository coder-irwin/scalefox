"""Spreadsheet import + Scalefox data file (data_import.py, data_bundle.py), 28 Dec 2026.

Made-up data only: example.com emails, 98765xxxxx phones, published test card numbers / Luhn-valid made-up numbers.
Every test runs on its own throwaway data root; no store, Chrome profile or real file is touched.
"""
import tests_support  # noqa: F401  (test token + throwaway data root)
import base64
import csv
import io
import json
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent / "automation"))

import account_setup  # noqa: E402
import data_bundle  # noqa: E402
import data_import  # noqa: E402
from accounts import gst_check_char  # noqa: E402

GSTIN = "07ABCDE1234F1Z"
GSTIN += gst_check_char(GSTIN)
CARD_A = "4000056655665556"  # Luhn-valid made-up number (not one of the networks' test-only numbers)
CARD_B = "5200828282828210"
AMEX = "371449635398431"     # a published test number (kept for test runs only)
PHONE = "9876543210"
PHONE2 = "9876543211"
SECRET_PW = "Made-up-Passw0rd!"
FAST = 100_000  # the lowest accepted PBKDF2 count keeps the tests quick

ENV_OVERRIDES = ("AUTOMATION_ACCOUNTS_FILE", "AUTOMATION_CARDS_FILE", "SALEFOX_DB", "AUTOMATION_ORDERS_LOG",
                 "SALEFOX_PEOPLE_FILE", "SALEFOX_CONTACT_EMAILS", "SALEFOX_SETTINGS_FILE", "SALEFOX_SIGNIN_FILE")


class FakeCredentials:
    """Stands in for credentials.py (built separately): same interface, kept in memory."""

    def __init__(self):
        self.saved = {}
        self.calls = []

    def set_password(self, store, account, password):
        self.calls.append((store, int(account)))
        self.saved[(store, int(account))] = password

    def has_password(self, store, account):
        return (store, int(account)) in self.saved

    def get_password(self, store, account):
        return self.saved.get((store, int(account)), "")

    def delete_password(self, store, account):
        self.saved.pop((store, int(account)), None)

    def list_saved(self):
        return sorted(self.saved)


class DataRoot:
    """A fresh data root (accounts.json, cards, addresses, people, database) for one 'computer'."""

    def __init__(self, base: Path, name: str):
        self.root = base / name
        self.root.mkdir(parents=True)
        self.creds = FakeCredentials()
        env = {"SALEFOX_DATA_DIR": str(self.root), "SALEFOX_ADDRESSES": str(self.root / "accounts" / "delivery_addresses.json")}
        self.env = patch.dict(os.environ, env)
        self.patches = [patch.object(account_setup, "CARDS_LOCAL", self.root / "cards" / "cards.local.json"),
                        patch.object(account_setup, "TEST_CARDS", self.root / "no-test-cards.json"),
                        patch.object(data_bundle, "_credentials", lambda: self.creds)]
        self.active = False

    def __enter__(self):
        self.env.start()
        for k in ENV_OVERRIDES:
            os.environ.pop(k, None)
        for p in self.patches:
            p.start()
        self.active = True
        return self

    def __exit__(self, *exc):
        for p in reversed(self.patches):
            p.stop()
        self.env.stop()
        self.active = False

    def accounts(self):
        path = self.root / "accounts.json"
        return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}

    def raw_cards(self):
        # 29 Dec 2026: the cards file is encrypted at rest since bf4c808 (after this test was written); read it the
        # way the app does (card_vault), and prove it is not plain text on disk
        import card_vault
        path = self.root / "cards" / "cards.local.json"
        if not path.exists():
            return []
        assert not card_vault.is_plaintext_file(path), "cards file is plain text on disk"
        return card_vault.read_cards(path, migrate=False)


def csv_bytes(rows, columns=None, delimiter=","):
    columns = columns or data_import.CSV_COLUMNS
    out = io.StringIO()
    w = csv.DictWriter(out, fieldnames=columns, extrasaction="ignore", delimiter=delimiter)
    w.writeheader()
    for r in rows:
        w.writerow(r)
    return out.getvalue().encode("utf-8")


PROFILE = {"type": "profile", "platform": "Amazon", "profile": "1", "label": "Shop A", "email": "buyer.one@example.com",
           "phone": PHONE, "password": SECRET_PW, "upi_id": "test.buyer@okaxis"}
CARD = {"type": "card", "card_label": "Office card", "card_number": CARD_A, "expiry": "08/30", "card_name": "Test Buyer",
        "cvv": "999", "bank": "Example Bank"}
ADDRESS = {"type": "address", "address_label": "Office", "name": "Test Buyer", "mobile": PHONE2, "house": "Flat 4B, Example Tower",
           "area": "Sample Road", "city": "New Delhi", "state": "Delhi", "pincode": "110001", "address_type": "Work"}


class Base(unittest.TestCase):
    def setUp(self):
        self.base = Path(tempfile.mkdtemp(prefix="data_import_"))
        self.addCleanup(shutil.rmtree, self.base, True)
        self.a = DataRoot(self.base, "computer_a").__enter__()
        self.addCleanup(lambda: self.a.active and self.a.__exit__())
        data_import._plans.clear()

    def preview(self, rows, name="import.csv", **kw):
        return data_import.preview_file(name, csv_bytes(rows, **kw))

    def assert_no_secrets(self, payload):
        text = json.dumps({k: v for k, v in payload.items() if k != "token"})  # the token is random text
        for secret in (CARD_A, CARD_B, "999", SECRET_PW, PHONE, PHONE2, "4000 0566"):
            self.assertNotIn(secret, text)


class ParsingTests(Base):
    def test_template_csv_and_xlsx_hold_only_example_rows(self):
        for name, data in (("t.csv", data_import.template_csv()), ("t.xlsx", data_import.template_xlsx())):
            rows, notes = data_import.parse_file(name, data)
            self.assertEqual((rows, notes), ([], []), name)
        out = data_import.preview_file("t.csv", data_import.template_csv())
        self.assertEqual(out["summary"]["rows"], 0)
        self.assertTrue(any("examples" in n for n in out["notes"]))
        header = data_import.template_csv().decode("utf-8-sig").splitlines()[0].split(",")
        self.assertEqual(header, data_import.CSV_COLUMNS)

    def test_template_example_rows_import_once_their_type_is_set(self):
        text = data_import.template_csv().decode("utf-8-sig").replace("# example ", "")
        out = data_import.preview_file("t.csv", text.encode())
        kinds = sorted(r["kind"] for r in out["rows"])
        self.assertEqual(kinds, ["address", "card", "payment", "profile", "profile"])
        self.assertEqual(out["summary"]["errors"], 0, out["rows"])

    def test_csv_semicolon_bom_and_column_aliases(self):
        data = csv_bytes([{"type": "profile", "store": "Reliance Digital", "account": "Profile 3", "phone": "+91 98765 43210"}],
                         columns=["type", "store", "account", "phone"], delimiter=";")
        out = data_import.preview_file("x.csv", b"\xef\xbb\xbf" + data)
        row = out["rows"][0]
        self.assertEqual((row["kind"], row["title"], row["action"]), ("profile", "Reliance Digital profile 3", "add"))

    def test_otp_and_pin_columns_are_never_read(self):
        data = csv_bytes([{**PROFILE, "otp": "123456", "upi_pin": "4321"}], columns=data_import.CSV_COLUMNS + ["otp", "upi_pin"])
        out = data_import.preview_file("x.csv", data)
        self.assertEqual(sum("never imported" in n for n in out["notes"]), 2)
        data = csv_bytes([{**ADDRESS, "PIN": "110001"}], columns=[c for c in data_import.CSV_COLUMNS if c != "pincode"] + ["PIN"])
        out = data_import.preview_file("x.csv", data)
        self.assertTrue(any("name the column pincode" in n for n in out["notes"]))
        self.assertEqual(out["rows"][0]["action"], "error")
        self.assertNotIn("123456", json.dumps(out))
        self.assertNotIn("4321", json.dumps(out))

    def test_unknown_column_is_noted_and_missing_type_column_refused(self):
        out = data_import.preview_file("x.csv", csv_bytes([{**PROFILE, "colour": "red"}], columns=data_import.CSV_COLUMNS + ["colour"]))
        self.assertTrue(any("'colour'" in n for n in out["notes"]))
        with self.assertRaises(data_import.ImportError_):
            data_import.preview_file("x.csv", csv_bytes([{"platform": "Amazon"}], columns=["platform", "profile"]))

    def test_wrong_file_kinds(self):
        for name, data in (("x.csv", b""), ("x.pdf", b"%PDF-1.4"), ("x.xlsx", b"PK\x03\x04broken")):
            with self.assertRaises(data_import.ImportError_, msg=name):
                data_import.parse_file(name, data)

    def xlsx(self, sheets):
        import openpyxl
        wb = openpyxl.Workbook()
        wb.remove(wb.active)
        for title, rows in sheets.items():
            ws = wb.create_sheet(title)
            for r in rows:
                ws.append(r)
        buf = io.BytesIO()
        wb.save(buf)
        return buf.getvalue()

    def test_xlsx_one_sheet_per_kind_and_examples_ignored(self):
        from datetime import datetime
        data = self.xlsx({
            "Read me": [["anything"]],
            "Profiles": [data_import.COLUMNS["profile"], ["Flipkart", 2, "Shop B", "b@example.com", int(PHONE)]],
            "Cards": [data_import.COLUMNS["card"], ["Card", CARD_A, None, datetime(2030, 8, 1), "Test Buyer", "321"]],
            "Addresses": [data_import.COLUMNS["address"], [None, "Test Buyer", PHONE2, "Flat 1", "Sample Road", None,
                                                           "Pune", "Maharashtra", 411001]],
            "Examples": [data_import.CSV_COLUMNS, ["profile", "Amazon", "1"]],
        })
        out = data_import.preview_file("x.xlsx", data)
        self.assertEqual([r["kind"] for r in out["rows"]], ["profile", "card", "address"])
        self.assertEqual(out["summary"]["errors"], 0, out["rows"])
        self.assertIn("expires 08/30", out["rows"][1]["details"])

    def test_xlsx_number_cells_that_excel_damages_are_explained(self):
        from datetime import datetime
        data = self.xlsx({"Cards": [data_import.COLUMNS["card"],
                                    ["A", int(CARD_A), None, "08/30", "Test Buyer"],
                                    ["B", CARD_B, None, datetime(2030, 8, 29), "Test Buyer"],
                                    ["C", CARD_B[:-1] + "8", None, "08/30", "Test Buyer", 21]]})
        rows = data_import.preview_file("x.xlsx", data)["rows"]
        self.assertIn("as Text", rows[0]["errors"][0])
        self.assertIn("turned the expiry into a date", rows[1]["errors"][0])
        self.assertIn("leading 0", " ".join(rows[2]["errors"]))

    def test_xlsx_with_too_many_rows_is_refused(self):
        rows = [data_import.COLUMNS["profile"]] + [["Amazon", 1]] * (data_import.MAX_ROWS + 2)
        with self.assertRaises(data_import.ImportError_):
            data_import.parse_file("x.xlsx", self.xlsx({"Profiles": rows}))

    def test_unknown_sheet_without_type_column_is_skipped(self):
        data = self.xlsx({"Notes": [["hello"], ["x"]], "Cards": [data_import.COLUMNS["card"], ["A", CARD_A, None, "08/30", "T Buyer"]]})
        out = data_import.preview_file("x.xlsx", data)
        self.assertTrue(any("'Notes' was skipped" in n for n in out["notes"]))
        self.assertEqual(len(out["rows"]), 1)


class ValidationTests(Base):
    def errors_of(self, row):
        out = self.preview([row])
        self.assertEqual(out["rows"][0]["action"], "error", out["rows"][0])
        return " ".join(out["rows"][0]["errors"])

    def test_profile_rules(self):
        self.assertIn("Unknown platform", self.errors_of({**PROFILE, "platform": "Myntra"}))
        self.assertIn("1 to 40", self.errors_of({**PROFILE, "profile": "0"}))
        self.assertIn("1 to 40", self.errors_of({**PROFILE, "profile": "41"}))
        self.assertIn("1 to 40", self.errors_of({**PROFILE, "profile": "two"}))
        self.assertIn("Email", self.errors_of({**PROFILE, "email": "not-an-email"}))
        self.assertIn("10-digit", self.errors_of({**PROFILE, "phone": "12345"}))
        self.assertIn("starts with 6, 7, 8 or 9", self.errors_of({**PROFILE, "phone": "5876500001"}))
        self.assertIn("name@bank", self.errors_of({**PROFILE, "upi_id": "nope"}))
        self.assertIn("GSTIN", self.errors_of({**PROFILE, "gstin": GSTIN[:-1] + ("A" if GSTIN[-1] != "A" else "B")}))
        self.assertIn("yes or no", self.errors_of({**PROFILE, "amazon_business": "maybe"}))
        self.assertIn("Enter the platform", self.errors_of({**PROFILE, "platform": ""}))

    def test_card_rules(self):
        self.assertIn("not valid", self.errors_of({**CARD, "card_number": CARD_A[:-1] + "7"}))
        self.assertIn("12-19 digits", self.errors_of({**CARD, "card_number": "4111"}))
        self.assertIn("expired", self.errors_of({**CARD, "expiry": "01/20"}))
        self.assertIn("01-12", self.errors_of({**CARD, "expiry": "13/30"}))
        self.assertIn("MM/YY", self.errors_of({**CARD, "expiry": ""}))
        self.assertIn("name as printed", self.errors_of({**CARD, "card_name": ""}))
        self.assertIn("3 digits", self.errors_of({**CARD, "cvv": "12"}))
        self.assertIn("4 digits", self.errors_of({**CARD, "card_number": "378282246310005", "cvv": "123"}))
        self.assertIn("card number", self.errors_of({**CARD, "card_number": ""}))

    def test_address_rules(self):
        self.assertIn("6-digit PIN", self.errors_of({**ADDRESS, "pincode": "012345"}))
        self.assertIn("6-digit PIN", self.errors_of({**ADDRESS, "pincode": "11001"}))
        self.assertIn("state", self.errors_of({**ADDRESS, "state": "Atlantis"}))
        self.assertIn("mobile", self.errors_of({**ADDRESS, "mobile": "12"}))
        self.assertIn("Home or Work", self.errors_of({**ADDRESS, "address_type": "Shop"}))

    def test_payment_and_unknown_type(self):
        self.assertIn("name@bank", self.errors_of({"type": "payment", "upi_id": "bad"}))
        self.assertIn("Unknown type", self.errors_of({"type": "wallet", "upi_id": "a@okaxis"}))

    def test_warnings_do_not_block(self):
        out = self.preview([{**PROFILE, "platform": "JioMart", "phone": PHONE},
                            {**CARD, "card_number": AMEX, "cvv": "1234", "card_label": ""},
                            {**CARD, "card_number": CARD_B, "cvv": ""}])
        jio, amex, nocvv = out["rows"]
        self.assertEqual(jio["action"], "add")
        self.assertTrue(any("OTP" in w for w in jio["warnings"]))
        self.assertEqual(amex["action"], "add")
        self.assertTrue(any("test runs only" in w for w in amex["warnings"]))
        self.assertTrue(any("No CVV" in w for w in nocvv["warnings"]))

    def test_same_item_twice_in_one_file(self):
        out = self.preview([PROFILE, {**PROFILE, "label": "Again"}, CARD, {**CARD, "card_label": "x"}, ADDRESS, ADDRESS])
        actions = [r["action"] for r in out["rows"]]
        self.assertEqual(actions, ["add", "error", "add", "error", "add", "error"])
        self.assertIn("Listed twice", out["rows"][1]["errors"][0])


class PreviewConfirmTests(Base):
    def test_preview_saves_nothing_and_confirm_saves_per_row(self):
        bad = {**PROFILE, "platform": "Flipkart", "phone": "123"}
        out = self.preview([PROFILE, bad, CARD, ADDRESS, {"type": "payment", "upi_id": "test.shop@okhdfcbank", "netbanking_bank": "HDFC Bank"}])
        self.assertEqual(out["summary"]["to_save"], 4)
        self.assertEqual(out["summary"]["errors"], 1)
        self.assertIn("signin_note", out)
        self.assertFalse((self.a.root / "accounts.json").exists())
        self.assertEqual(self.a.raw_cards(), [])
        self.assertEqual(self.a.creds.saved, {})
        res = data_import.confirm(out["token"])
        self.assertEqual([r["status"] for r in res["results"]], ["saved", "skipped", "saved", "saved", "updated"])
        acc = self.a.accounts()
        self.assertEqual([r["account"] for r in acc["amazon"]], [1])
        self.assertEqual((acc["amazon"][0]["email"], acc["amazon"][0]["upi_id"]), (PHONE, "test.buyer@okaxis"))
        self.assertNotIn("flipkart", acc)
        self.assertEqual(acc["_defaults"], {"netbanking_bank": "HDFC Bank", "upi_id": "test.shop@okhdfcbank"})
        self.assertEqual(account_setup.contact_email("amazon", 1), "buyer.one@example.com")
        self.assertEqual(self.a.creds.saved, {("amazon", 1): SECRET_PW})
        card = self.a.raw_cards()[0]
        self.assertEqual((card["number"], card["cvv"], card["expiry"], card["name"]), (CARD_A, "999", "08/30", "TEST BUYER"))
        import delivery_addresses
        self.assertEqual([a["pincode"] for a in delivery_addresses.list_all()], ["110001"])
        self.assert_no_secrets(out)
        self.assert_no_secrets(res)

    def test_token_is_single_use_expires_and_belongs_to_its_user(self):
        out = self.preview([PROFILE])
        with self.assertRaises(data_import.ImportError_):
            data_import.confirm(out["token"], {"username": "someone", "role": "admin"})
        out = self.preview([PROFILE])
        data_import.confirm(out["token"])
        with self.assertRaises(data_import.ImportError_):
            data_import.confirm(out["token"])
        out = self.preview([PROFILE])
        data_import._plans[out["token"]]["created"] -= data_import.PLAN_TTL_S + 1
        with self.assertRaises(data_import.ImportError_):
            data_import.confirm(out["token"])
        out = self.preview([PROFILE])
        self.assertEqual(data_import.cancel(out["token"]), {"cancelled": True})
        with self.assertRaises(data_import.ImportError_):
            data_import.confirm(out["token"])

    def test_login_and_contact_email_rules(self):
        out = self.preview([{"type": "profile", "platform": "Croma", "profile": "2", "email": "c@example.com"},
                            {"type": "profile", "platform": "Samsung", "profile": "1", "email": "s@example.com"},
                            {"type": "profile", "platform": "Mi", "profile": "1", "phone": PHONE, "email": "m@example.com"}])
        self.assertTrue(any("No sign-in ID" in w for w in out["rows"][0]["warnings"]))
        data_import.confirm(out["token"])
        acc = self.a.accounts()
        self.assertEqual(acc["croma"][0]["email"], "")
        self.assertEqual(account_setup.contact_email("croma", 2), "c@example.com")
        self.assertEqual(acc["samsung"][0]["email"], "s@example.com")
        self.assertEqual(acc["xiaomi"][0]["email"], PHONE)
        self.assertEqual(account_setup.contact_email("xiaomi", 1), "m@example.com")

    def test_passwords_unavailable_are_reported_not_saved(self):
        with patch.object(data_bundle, "_credentials", lambda: None):
            out = self.preview([PROFILE])
            row = out["rows"][0]
            self.assertEqual(row["action"], "add")
            self.assertTrue(any("not available" in w for w in row["warnings"]))
            res = data_import.confirm(out["token"])
        self.assertEqual(res["results"][0]["status"], "saved")
        self.assertEqual(self.a.creds.saved, {})

    def test_password_failure_is_partial_and_does_not_show_the_value(self):
        def boom(store, account, password):
            raise RuntimeError(f"vault said no to {password}")
        self.a.creds.set_password = boom
        res = data_import.confirm(self.preview([PROFILE])["token"])
        self.assertEqual(res["results"][0]["status"], "partly saved")
        self.assertIn("RuntimeError", res["results"][0]["message"])
        self.assertNotIn(SECRET_PW, json.dumps(res))

    def test_reimport_updates_instead_of_duplicating(self):
        data_import.confirm(self.preview([PROFILE, CARD, ADDRESS])["token"])
        again = self.preview([PROFILE, CARD, ADDRESS])
        self.assertEqual([r["action"] for r in again["rows"]], ["unchanged"] * 3)
        changed = self.preview([{**PROFILE, "label": "Shop A2", "password": "test-Passw0rd-2"},
                                {**CARD, "cvv": "000", "card_label": "Renamed"},
                                {**ADDRESS, "area": "Other Road", "address_label": ""}])
        self.assertEqual([r["action"] for r in changed["rows"]], ["update"] * 3)
        self.assertEqual(changed["rows"][0]["changes"], ["name", "password"])
        self.assertEqual(changed["rows"][1]["changes"], ["label", "CVV"])
        self.assertEqual(changed["rows"][2]["changes"], ["area"])
        self.assert_no_secrets(changed)
        self.assertNotIn('"000"', json.dumps({k: v for k, v in changed.items() if k != "token"}))
        res = data_import.confirm(changed["token"])
        self.assertEqual([r["status"] for r in res["results"]], ["updated"] * 3)
        self.assertEqual(len(self.a.accounts()["amazon"]), 1)
        self.assertEqual(self.a.accounts()["amazon"][0]["label"], "Shop A2")
        self.assertEqual([(c["label"], c["cvv"]) for c in self.a.raw_cards()], [("Renamed", "000")])
        import delivery_addresses
        rows = delivery_addresses.list_all()
        self.assertEqual([(a["label"], a["area"]) for a in rows], [("Office", "Other Road")])

    def test_empty_cells_keep_saved_values_and_other_profiles_stay(self):
        account_setup.save_profiles("amazon", [{"account": 2, "label": "Kept", "login": "k@example.com"}])
        data_import.confirm(self.preview([PROFILE])["token"])
        out = self.preview([{"type": "profile", "platform": "amazon", "profile": "1", "label": "Only label"}])
        self.assertEqual(out["rows"][0]["changes"], ["name"])
        data_import.confirm(out["token"])
        rows = {r["account"]: r for r in self.a.accounts()["amazon"]}
        self.assertEqual(sorted(rows), [1, 2])
        self.assertEqual((rows[1]["label"], rows[1]["email"], rows[1]["upi_id"]), ("Only label", PHONE, "test.buyer@okaxis"))
        self.assertEqual(rows[2]["label"], "Kept")

    def test_dashboard_save_keeps_the_imported_upi_id(self):
        data_import.confirm(self.preview([PROFILE])["token"])
        account_setup.save_profiles("amazon", [{"account": 1, "label": "Edited on Setup", "login": PHONE}])
        self.assertEqual(self.a.accounts()["amazon"][0]["upi_id"], "test.buyer@okaxis")
        account_setup.save_profiles("amazon", [{"account": 1, "label": "x", "login": PHONE, "upi_id": ""}])
        self.assertNotIn("upi_id", self.a.accounts()["amazon"][0])
        self.assertTrue(account_setup.validate_profiles("amazon", [{"account": 1, "upi_id": "bad"}])[1])

    def test_existing_cards_keep_their_numbers_and_cvv(self):
        account_setup.save_cards([{"label": "Old", "number": CARD_B, "expiry": "09/31", "name": "Old Buyer", "cvv": "111"}])
        data_import.confirm(self.preview([CARD])["token"])
        cards = {c["number"]: c for c in self.a.raw_cards()}
        self.assertEqual(sorted(cards), sorted([CARD_A, CARD_B]))
        self.assertEqual(cards[CARD_B]["cvv"], "111")

    def test_new_number_with_same_last4_drops_old_cvv_with_a_warning(self):
        data_import.confirm(self.preview([CARD])["token"])
        other = next(n for n in (f"40000000000{d}{CARD_A[-4:]}" for d in range(10)) if account_setup.luhn_ok(n))
        out = self.preview([{**CARD, "card_number": other, "cvv": ""}])
        self.assertEqual(out["rows"][0]["action"], "update")
        self.assertIn("card number", out["rows"][0]["changes"])
        self.assertTrue(any("CVV saved for the old card" in w for w in out["rows"][0]["warnings"]))
        data_import.confirm(out["token"])
        self.assertEqual([(c["number"], "cvv" in c) for c in self.a.raw_cards()], [(other, False)])


class BundleCryptoTests(unittest.TestCase):
    def setUp(self):
        self.blob = data_bundle.seal({"schema": 1, "x": "made-up"}, "correct horse battery", iterations=data_bundle.MIN_ITERATIONS)

    def test_round_trip_and_wrong_passphrase(self):
        self.assertEqual(data_bundle.open_sealed(self.blob, "correct horse battery"), {"schema": 1, "x": "made-up"})
        with self.assertRaises(data_bundle.WrongPassphrase):
            data_bundle.open_sealed(self.blob, "correct horse batterY")
        self.assertNotIn(b"made-up", self.blob)

    def test_short_passphrase_refused(self):
        with self.assertRaises(data_bundle.BundleError):
            data_bundle.seal({}, "short")

    def envelope(self):
        return json.loads(self.blob.decode())

    def assert_tampered(self, env):
        blob = json.dumps(env).encode()
        with self.assertRaises(data_bundle.BundleError) as ctx:
            data_bundle.open_sealed(blob, "correct horse battery")
        self.assertNotIsInstance(ctx.exception, data_bundle.WrongPassphrase)

    def test_any_changed_byte_is_refused(self):
        env = self.envelope()
        ct = bytearray(base64.b64decode(env["ciphertext"]))
        ct[len(ct) // 2] ^= 1
        self.assert_tampered({**env, "ciphertext": base64.b64encode(bytes(ct)).decode()})
        self.assert_tampered({**env, "ciphertext": base64.b64encode(base64.b64decode(env["ciphertext"])[:-1]).decode()})
        self.assert_tampered({**env, "created_at": "2020-01-01 00:00:00"})
        mac = bytearray(base64.b64decode(env["mac"]))
        mac[0] ^= 1
        self.assert_tampered({**env, "mac": base64.b64encode(bytes(mac)).decode()})
        self.assert_tampered({**env, "cipher": {**env["cipher"], "nonce": base64.b64encode(b"\0" * 16).decode()}})

    def test_weakened_or_foreign_files_refused(self):
        env = self.envelope()
        for bad in ({**env, "kdf": {**env["kdf"], "iterations": 1000}}, {**env, "version": 2},
                    {**env, "cipher": {**env["cipher"], "name": "none"}}, {**env, "format": "other"}):
            with self.assertRaises(data_bundle.BundleError):
                data_bundle.open_sealed(json.dumps(bad).encode(), "correct horse battery")
        for junk in (b"", b"not json", b"[1,2]", b"PK\x03\x04"):
            with self.assertRaises(data_bundle.BundleError):
                data_bundle.open_sealed(junk, "correct horse battery")


class BundleRoundTripTests(Base):
    def fill_computer_a(self):
        rows = [PROFILE, {**PROFILE, "platform": "Croma", "profile": "3", "password": "", "upi_id": "", "email": "c@example.com"},
                {"type": "profile", "platform": "Amazon", "profile": "2", "email": "biz@example.com", "gstin": GSTIN,
                 "business_name": "Example Traders", "amazon_business": "yes"},
                CARD, {**CARD, "card_number": CARD_B, "card_label": "Second", "cvv": ""}, ADDRESS,
                {"type": "payment", "upi_id": "test.shop@okhdfcbank", "netbanking_bank": "HDFC Bank"}]
        res = data_import.confirm(self.preview(rows)["token"])
        self.assertNotIn("skipped", [r["status"] for r in res["results"]], res)
        account_setup.save_person({"name": "Buyer One", "phone": PHONE, "email": "buyer.one@example.com",
                                   "links": {"amazon": 1, "croma": 3}})
        from order_log import append_order
        for i in range(3):
            append_order({"recorded_at": f"2026-12-2{i} 10:00:00", "store": "amazon", "account": "1", "product_name": f"Phone {i}",
                          "status": "completed", "order_id": f"40{i}-1234567-1234567", "card_last4": CARD_A[-4:],
                          "total_amount": 1000 + i})

    def test_export_then_import_on_a_fresh_computer(self):
        self.fill_computer_a()
        with patch.object(data_bundle, "PBKDF2_ITERATIONS", FAST):
            out = data_bundle.export_file("made-up passphrase 1")
        self.assertEqual(out["counts"], {"profiles": 3, "cards": 2, "addresses": 1, "people": 1, "orders": 3, "passwords": 1})
        blob = out["data"]
        for secret in (CARD_A.encode(), SECRET_PW.encode(), PHONE.encode(), b"buyer.one"):
            self.assertNotIn(secret, blob)
        self.a.__exit__()
        with DataRoot(self.base, "computer_b") as b:
            with self.assertRaises(data_bundle.WrongPassphrase):
                data_import.preview_bundle(blob, "made-up passphrase 2")
            pv = data_import.preview_bundle(blob, "made-up passphrase 1")
            self.assertEqual(pv["summary"]["errors"], 0, pv["rows"])
            self.assertIn("sign in", pv["signin_note"])
            self.assert_no_secrets(pv)
            self.assertFalse((b.root / "accounts.json").exists())
            res = data_import.confirm(pv["token"])
            self.assertTrue(all(r["status"] in ("saved", "updated") for r in res["results"]), res["results"])
            self.assert_no_secrets(res)
            acc = b.accounts()
            self.assertEqual({s: [r["account"] for r in acc[s]] for s in ("amazon", "croma")}, {"amazon": [1, 2], "croma": [3]})
            amz2 = acc["amazon"][1]
            self.assertEqual((amz2["gst_number"], amz2["gst_business_name"], amz2["amazon_business"]),
                             (GSTIN, "Example Traders", True))
            self.assertEqual(acc["_defaults"]["upi_id"], "test.shop@okhdfcbank")
            self.assertEqual(account_setup.contact_email("croma", 3), "c@example.com")
            self.assertEqual(b.creds.saved, {("amazon", 1): SECRET_PW})
            cards = {c["number"]: c for c in b.raw_cards()}
            self.assertEqual(sorted(cards), sorted([CARD_A, CARD_B]))
            self.assertEqual((cards[CARD_A]["cvv"], "cvv" in cards[CARD_B]), ("999", False))
            people = account_setup.load_people()
            self.assertEqual([(p["name"], p["links"]) for p in people], [("Buyer One", {"amazon": 1, "croma": 3})])
            from order_log import read_orders_full
            orders = read_orders_full()
            self.assertEqual(sorted(o["order_id"] for o in orders), [f"40{i}-1234567-1234567" for i in range(3)])
            self.assertEqual(sorted(o["total_amount"] for o in orders), [1000, 1001, 1002])
            again = data_import.preview_bundle(blob, "made-up passphrase 1")
            self.assertEqual({r["action"] for r in again["rows"]}, {"unchanged"}, again["rows"])
            self.assertIn("0 new", [r for r in again["rows"] if r["kind"] == "orders"][0]["details"])

    def test_tampered_bundle_never_reaches_the_preview(self):
        self.fill_computer_a()
        with patch.object(data_bundle, "PBKDF2_ITERATIONS", FAST):
            blob = data_bundle.export_file("made-up passphrase 1")["data"]
        env = json.loads(blob)
        ct = bytearray(base64.b64decode(env["ciphertext"]))
        ct[5] ^= 0x40
        env["ciphertext"] = base64.b64encode(bytes(ct)).decode()
        with self.assertRaises(data_bundle.BundleError):
            data_import.preview_bundle(json.dumps(env).encode(), "made-up passphrase 1")
        self.assertEqual(data_import._plans, {})


class RouteTests(Base):
    def setUp(self):
        super().setUp()
        from app import app
        app.config.update(TESTING=True)
        self.client = tests_support.use_authed_client(app).test_client()

    def post(self, path, body):
        return self.client.post(path, json=body)

    def test_template_preview_confirm_and_export_routes(self):
        r = self.client.get("/api/setup/import/template?format=csv")
        self.assertEqual((r.status_code, r.mimetype), (200, "text/csv"))
        r = self.client.get("/api/setup/import/template")
        self.assertEqual(r.status_code, 200)
        self.assertTrue(r.data.startswith(b"PK"))
        content = base64.b64encode(csv_bytes([PROFILE, CARD])).decode()
        r = self.post("/api/setup/import/preview", {"filename": "x.csv", "content_base64": content})
        self.assertEqual(r.status_code, 200, r.get_json())
        body = r.get_json()
        self.assert_no_secrets(body)
        self.assertFalse((self.a.root / "accounts.json").exists())
        r = self.post("/api/setup/import/confirm", {"token": body["token"]})
        self.assertEqual(r.status_code, 200)
        self.assertEqual([x["status"] for x in r.get_json()["results"]], ["saved", "saved"])
        self.assertEqual(self.post("/api/setup/import/confirm", {"token": body["token"]}).status_code, 400)
        self.assertEqual(self.post("/api/setup/import/preview", {"filename": "x.csv"}).status_code, 400)
        self.assertEqual(self.post("/api/setup/export", {"passphrase": "short"}).status_code, 400)
        with patch.object(data_bundle, "PBKDF2_ITERATIONS", FAST):
            r = self.post("/api/setup/export", {"passphrase": "made-up passphrase 1"})
        self.assertEqual(r.status_code, 200)
        self.assertIn("attachment", r.headers["Content-Disposition"])
        self.assertEqual(r.headers["Cache-Control"], "no-store")
        blob = base64.b64encode(r.data).decode()
        r = self.post("/api/setup/bundle/preview", {"filename": "d.scalefox", "content_base64": blob, "passphrase": "nope nope nope"})
        self.assertEqual((r.status_code, r.get_json().get("wrong_passphrase")), (400, True))
        r = self.post("/api/setup/bundle/preview", {"filename": "d.scalefox", "content_base64": blob,
                                                    "passphrase": "made-up passphrase 1"})
        self.assertEqual(r.status_code, 200)
        self.assertEqual({x["action"] for x in r.get_json()["rows"]}, {"unchanged"})

    def test_client_users_cannot_import_or_export(self):
        import security
        with patch.object(security, "current_user", return_value={"username": "clientone", "role": "client"}):
            for path in ("/api/setup/import/preview", "/api/setup/import/confirm", "/api/setup/bundle/preview",
                         "/api/setup/export"):
                self.assertEqual(self.post(path, {}).status_code, 403, path)
            self.assertEqual(self.client.get("/api/setup/import/template").status_code, 403)


if __name__ == "__main__":
    unittest.main()
