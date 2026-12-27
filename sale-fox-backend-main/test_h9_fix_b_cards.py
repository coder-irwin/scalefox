"""H9 fix F6 (28 Dec 2026): a published network test card number (4111 1111 1111 1111, 5555 5555 5555 4444, ...) was
accepted in Account Setup and shown "filled in by the app · CVV saved ✓", while the order window silently left it out.
Account Setup now says so on the card itself and in the save message; the order-window rule stays as it is.
Public test numbers only; temp cards file; no store or browser."""
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent / "automation"))
import tests_support  # noqa: E402,F401
import account_setup as a  # noqa: E402

NOTICE = "This is a published test card number: it is kept for test runs only and is not offered for real orders."
TEST_VISA = "4111111111111111"      # network test number (hidden by the order window)
TEST_MC = "5555555555554444"
STRIPE_VISA = "4242424242424242"    # gateway test number, not in the network list: offered like a real card


class TestNumberNotice(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="h9b_cards_"))
        self.cards = self.root / "cards" / "cards.local.json"
        self.cards.parent.mkdir(parents=True)
        self.old_local = a.CARDS_LOCAL
        a.CARDS_LOCAL = self.cards
        self.env = patch.dict(os.environ, {"AUTOMATION_CARDS_FILE": str(self.cards),
                                           "SALEFOX_DATA_DIR": str(self.root / "data")})
        self.env.start()

    def tearDown(self):
        a.CARDS_LOCAL = self.old_local
        self.env.stop()

    @staticmethod
    def card(number, label="My card", cvv="123"):
        return {"label": label, "name": "test user", "number": number, "expiry": "12/30", "cvv": cvv}

    def test_published_test_number_is_flagged_on_the_card_and_in_the_save_message(self):
        out = a.save_cards([self.card(TEST_VISA), self.card(STRIPE_VISA, "Biz Visa")])
        shown = {c["last4"]: c for c in out["cards"]}
        self.assertTrue(shown["1111"]["test_only"])
        self.assertEqual(shown["1111"]["test_notice"], NOTICE)
        self.assertFalse(shown["4242"]["test_only"])
        self.assertEqual(shown["4242"]["test_notice"], "")
        self.assertIn("Card ending 1111: " + NOTICE, out["notice"])
        self.assertNotIn("4242", out["notice"])
        self.assertEqual(json.loads(json.dumps(a.list_cards())), out["cards"])  # the listing says the same

    def test_every_network_test_number_and_test_label(self):
        for number in (TEST_VISA, TEST_MC, "378282246310005", "6011111111111117"):
            self.assertEqual(a.card_test_notice({"number": number}), NOTICE, number)
        self.assertIn("test card", a.card_test_notice({"number": STRIPE_VISA, "label": "Dummy card (test card)"}))
        self.assertEqual(a.card_test_notice({"number": STRIPE_VISA, "label": "Biz Visa"}), "")

    def test_same_rule_as_the_order_window(self):
        import unified_automation as ua
        self.assertEqual(set(a.NETWORK_TEST_NUMBERS), set(ua._NETWORK_TEST_NUMBERS))
        for c in ({"number": TEST_VISA}, {"number": STRIPE_VISA}, {"number": STRIPE_VISA, "label": "SYNTHETIC test number"},
                  {"number": STRIPE_VISA, "label": "Office card"}):
            self.assertEqual(bool(a.card_test_notice(c)), ua._is_test_card(c), c)

    def test_no_cvv_nag_for_a_test_number(self):
        out = a.save_cards([self.card(TEST_VISA, cvv="")])
        self.assertNotIn("No CVV saved", out.get("notice", ""))
        self.assertIn(NOTICE, out["notice"])


if __name__ == "__main__":
    unittest.main()
