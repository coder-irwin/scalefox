"""31 Dec 2026 (PRD: Debit Card and Credit Card as payment methods): a saved card can say whether it is a credit or a
debit card. Samsung and vivo take them in separate panels (Samsung answered "Please use the Debit Card Section" for a
debit card typed in its credit panel, 19 Dec 2026); brand_payment reads card["kind"]. Made-up / published test numbers
only; the cards file is a temporary one."""
import os, sys, tempfile, unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent
sys.path[:0] = [str(ROOT), str(ROOT / "automation")]
import tests_support  # noqa: F401,E402
import account_setup as a  # noqa: E402


class CardKind(unittest.TestCase):
    def test_words(self):
        for given, want in (("Credit", "credit"), ("credit card", "credit"), ("CC", "credit"), ("Debit", "debit"),
                            ("debit card", "debit"), ("ATM card", "debit"), ("", ""), (None, "")):
            with self.subTest(given=given):
                self.assertEqual(a.card_kind(given), want)
        self.assertIsNone(a.card_kind("prepaid wallet"))

    def test_validate_keeps_the_type_and_refuses_nonsense(self):
        clean, errors = a.validate_cards([{"last4": "1234", "kind": "Debit"}])
        self.assertEqual(errors, [])
        self.assertEqual(clean[0]["kind"], "debit")
        clean, errors = a.validate_cards([{"last4": "1234"}])
        self.assertNotIn("kind", clean[0])  # not sent = the saved one is kept (save_cards)
        _clean, errors = a.validate_cards([{"last4": "1234", "card_type": "gift"}])
        self.assertTrue(errors and "Credit or Debit" in errors[0])

    def test_saved_type_is_kept_when_not_sent_and_listed(self):
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.dict(os.environ, {"AUTOMATION_CARDS_FILE": str(Path(tmp) / "cards.local.json")}):
            a.save_cards([{"last4": "4321", "label": "Sample", "kind": "credit"}])
            self.assertEqual(a.list_cards()[0]["kind"], "credit")
            a.save_cards([{"last4": "4321", "label": "Sample renamed"}])  # an older dashboard: no type sent
            self.assertEqual(a.list_cards()[0]["kind"], "credit")
            a.save_cards([{"last4": "4321", "label": "Sample renamed", "kind": ""}])  # cleared on purpose
            self.assertEqual(a.list_cards()[0]["kind"], "")

    def test_csv_import_column(self):
        import data_import
        self.assertIn("card_type", data_import.COLUMNS["card"])
        card = data_import._card_input({"card_last4": "4321", "card_type": "Debit", "card_label": "Sample"}, {}, {})
        self.assertEqual(card.get("card_type"), "Debit")
        clean, errors = a.validate_cards([card])
        self.assertEqual((errors, clean[0]["kind"]), ([], "debit"))
        self.assertNotIn("card_type", data_import._card_input({"card_last4": "4321", "card_type": ""}, {}, {}))

if __name__ == "__main__":
    unittest.main()
