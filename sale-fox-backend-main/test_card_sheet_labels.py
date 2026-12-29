"""Two optional sheet labels per saved card (29 Dec 2026, owner): MAIN CARDS and Fund for the client's order sheet.

Set once in Account Setup -> Cards; stored with the card in the encrypted cards file (card_vault); shown to the
dashboard (they are not secret); in the CSV / Excel import template as optional columns; carried by Export my data /
import. Made-up data only (Luhn-valid made-up numbers); every test runs on its own throwaway data root.
"""
import tests_support  # noqa: F401  (test token + throwaway data root)
import io
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent / "automation"))

import account_setup  # noqa: E402
import data_bundle  # noqa: E402
import data_import  # noqa: E402
from test_data_import import CARD, CARD_A, CARD_B, FAST, Base, DataRoot  # noqa: E402


class SaveAndListTests(Base):
    def full(self, number=CARD_A, **extra):
        return {"label": "Biz", "name": "Test Buyer", "number": number, "expiry": "08/30", **extra}

    def test_labels_are_saved_encrypted_with_the_card_and_listed(self):
        out = account_setup.save_cards([self.full(main_card=" 1111 ", fund="Acme Fund")])
        shown = out["cards"][0]
        self.assertEqual((shown["main_card"], shown["fund"]), ("1111", "Acme Fund"))
        stored = self.a.raw_cards()[0]  # read through card_vault; raw_cards also proves the file is not plain text
        self.assertEqual((stored["main_card"], stored["fund"]), ("1111", "Acme Fund"))
        raw = (self.a.root / "cards" / "cards.local.json").read_bytes()
        self.assertNotIn(CARD_A.encode(), raw)

    def test_dashboard_save_without_the_labels_keeps_them_and_empty_clears(self):
        account_setup.save_cards([self.full(main_card="1111", fund="Acme Fund")])
        listed = account_setup.list_cards()[0]
        back = {k: listed[k] for k in ("label", "last4", "name", "bank", "network", "emi")}  # an older dashboard
        account_setup.save_cards([back])
        self.assertEqual((account_setup.list_cards()[0]["main_card"], account_setup.list_cards()[0]["fund"]),
                         ("1111", "Acme Fund"))
        account_setup.save_cards([{**back, "main_card": "", "fund": "Other Fund"}])
        self.assertEqual((account_setup.list_cards()[0]["main_card"], account_setup.list_cards()[0]["fund"]),
                         ("", "Other Fund"))

    def test_labels_are_short_plain_text(self):
        clean, errors = account_setup.validate_cards([self.full(main_card="x" * 80, fund="  Next   Ran ")])
        self.assertEqual(errors, [])
        self.assertEqual((len(clean[0]["main_card"]), clean[0]["fund"]), (40, "Next Ran"))


class ImportTemplateTests(Base):
    def test_template_and_csv_have_the_optional_columns(self):
        self.assertIn("main_card", data_import.CSV_COLUMNS)
        self.assertIn("fund", data_import.CSV_COLUMNS)
        import openpyxl
        wb = openpyxl.load_workbook(io.BytesIO(data_import.template_xlsx()))
        self.assertIn("main_card", [c.value for c in wb["Cards"][1]])
        self.assertIn("fund", [c.value for c in wb["Cards"][1]])

    def test_import_saves_the_labels_and_reimport_shows_the_change(self):
        out = self.preview([{**CARD, "main_card": "1111", "fund": "Acme Fund"}])
        self.assertEqual(out["summary"]["errors"], 0, out["rows"])
        data_import.confirm(out["token"])
        card = self.a.raw_cards()[0]
        self.assertEqual((card["number"], card["main_card"], card["fund"]), (CARD_A, "1111", "Acme Fund"))
        again = self.preview([{**CARD, "card_number": "", "card_last4": CARD_A[-4:], "fund": "Other"}])
        row = again["rows"][0]
        self.assertEqual(row["action"], "update", row)
        self.assertIn("fund", row["changes"])
        data_import.confirm(again["token"])
        card = self.a.raw_cards()[0]
        self.assertEqual((card["main_card"], card["fund"], card["cvv"]), ("1111", "Other", "999"))  # empty cell keeps

    def test_import_without_the_columns_keeps_saved_labels(self):
        account_setup.save_cards([{"label": "Biz", "name": "Test Buyer", "number": CARD_A, "expiry": "08/30",
                                   "main_card": "1111", "fund": "Acme Fund"}])
        out = self.preview([{**CARD, "card_number": CARD_B, "card_label": "Second"}])
        data_import.confirm(out["token"])
        cards = {c["number"]: c for c in self.a.raw_cards()}
        self.assertEqual((cards[CARD_A]["main_card"], cards[CARD_A]["fund"]), ("1111", "Acme Fund"))
        self.assertNotIn("fund", cards[CARD_B])


class BundleTests(Base):
    def test_export_my_data_carries_the_labels_to_another_computer(self):
        account_setup.save_cards([{"label": "Biz", "name": "Test Buyer", "number": CARD_A, "expiry": "08/30",
                                   "main_card": "1111", "fund": "Acme Fund"}])
        with patch.object(data_bundle, "PBKDF2_ITERATIONS", FAST):
            blob = data_bundle.export_file("made-up passphrase 1")["data"]
        self.a.__exit__()
        with DataRoot(self.base, "computer_b") as b:
            pv = data_import.preview_bundle(blob, "made-up passphrase 1")
            self.assertEqual(pv["summary"]["errors"], 0, pv["rows"])
            data_import.confirm(pv["token"])
            card = b.raw_cards()[0]
            self.assertEqual((card["number"], card["main_card"], card["fund"]), (CARD_A, "1111", "Acme Fund"))


if __name__ == "__main__":
    unittest.main()
