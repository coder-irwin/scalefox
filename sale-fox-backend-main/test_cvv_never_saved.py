"""The CVV is never saved (27 Dec 2026, step 11 follow-ups): load_cards ignores a CVV in the file for real cards, a
missing CVV says exactly what to do, /start refuses a full real card without the CVV typed for this buy, and the order
window is told cvv_saved: false for every card. No store or browser is involved."""
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent / "automation"))
import tests_support  # noqa: E402,F401
from payment_systems import base_payment as bp  # noqa: E402
import unified_automation as ua  # noqa: E402

MSG = "Type the CVV for the card ending 1111 in the order window (the CVV is never saved). Nothing was ordered."


class CardsFile(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix="cvv_"))
        self.file = self.dir / "cards.json"
        self.env = patch.dict(os.environ, {"AUTOMATION_CARDS_FILE": str(self.file)})
        self.env.start()

    def tearDown(self):
        self.env.stop()

    def write(self, cards):
        self.file.write_text(json.dumps(cards), encoding="utf-8")


class LoadCardsTests(CardsFile):
    def test_a_cvv_in_the_file_is_ignored_for_real_cards(self):
        self.write([{"label": "Old", "number": "4000 1234 1234 1111", "expiry": "12/30", "cvv": "999", "cvc": "999"}])
        card = bp.load_cards()[0]
        self.assertEqual(card["cvv"], "")
        self.assertNotIn("cvc", card)
        self.assertFalse(bp.card_has_full_details(card))  # needs the CVV typed for this buy

    def test_published_test_cards_keep_theirs_for_the_local_form(self):
        self.write([{"label": "Dummy", "number": "4111111111111111", "expiry": "12/30", "cvv": "123", "test": True}])
        self.assertEqual(bp.load_cards()[0]["cvv"], "123")

    def test_the_cvv_typed_for_this_buy_still_reaches_the_card(self):
        self.write([{"label": "Mine", "number": "4000123412341111", "expiry": "12/30"}])

        class E:
            run_context = {"card_cvv": "456"}
            imported_cards = []
        card = bp.get_configured_card(E(), 0)
        self.assertEqual(card["cvv"], "456")
        self.assertTrue(bp.card_has_full_details(card))


class MessageTests(CardsFile):
    def test_number_and_expiry_saved_only_the_cvv_missing(self):
        self.write([{"label": "Mine", "number": "4000123412341111", "expiry": "12/30"}])
        self.assertEqual(str(bp.card_not_saved_error("Flipkart", "1111", 2)), MSG)

    def test_last4_only_card_keeps_the_old_message(self):
        self.write([{"label": "Store saved", "last4": "1111"}])
        msg = str(bp.card_not_saved_error("Amazon", "1111", 2))
        self.assertIn("not saved on this Amazon account (profile 2)", msg)
        self.assertIn("Nothing was ordered", msg)

    def test_an_explicit_card_wins_and_no_file_is_fine(self):
        os.environ.pop("AUTOMATION_CARDS_FILE")
        self.assertIn("not saved on this", str(bp.card_not_saved_error("Croma", "1111", 1)))
        card = {"number": "4000123412341111", "expiry": "12/30", "last4": "1111"}
        self.assertEqual(str(bp.card_not_saved_error("Croma", "1111", 1, card=card)), MSG)

    def test_fill_cvv_docstring_says_never_saved(self):
        self.assertIn("never saved", bp.fill_cvv_anywhere.__doc__)
        self.assertNotIn("local cards file into", bp.fill_cvv_anywhere.__doc__)


class StartRefusalTests(CardsFile):
    BASE = {"product_name": "Phone", "payment_method": "cards", "card_index": 0, "account": 1, "quantity": 1}

    def setUp(self):
        super().setUp()
        self.engine = ua.ENGINES["flipkart"]
        self.engine.imported_cards = []
        self.patches = [patch.object(ua, "account_for", return_value={}),
                        patch.object(ua, "require_chosen_address", return_value=None)]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in self.patches:
            p.stop()
        super().tearDown()

    def check(self, **extra):
        return ua.validate_checkout_request(self.engine, "flipkart", {**self.BASE, **extra})

    def test_full_real_card_without_cvv_is_refused_up_front(self):
        self.write([{"label": "Mine", "number": "4000123412341111", "expiry": "12/30", "cvv": "999"}])
        with self.assertRaises(ua.CheckoutRequestError) as ctx:
            self.check()
        self.assertEqual(str(ctx.exception), MSG)  # the 999 in the file does not count
        self.assertEqual(self.check(card_cvv="123")["card_cvv"], "123")

    def test_exceptions_last4_only_rehearsal_card_check(self):
        self.write([{"label": "Store saved", "last4": "1111"}])
        self.assertEqual(self.check()["card_cvv"], "")  # the store's saved card: the store asks the person
        self.write([{"label": "Mine", "number": "4000123412341111", "expiry": "12/30"}])
        self.assertTrue(self.check(rehearsal=True)["rehearsal"])  # stops before paying
        self.assertTrue(self.check(card_form_check=True)["card_form_check"])  # never types the card
        req = ua.validate_checkout_request(self.engine, "flipkart", {**self.BASE, "payment_method": "cod"})
        self.assertEqual(req["payment_method"], "cod")

    def test_config_never_says_cvv_saved(self):
        self.write([{"label": "Mine", "number": "4000123412341111", "expiry": "12/30", "cvv": "999"},
                    {"label": "Dummy", "number": "4111111111111111", "expiry": "12/30", "cvv": "123", "test": True}])
        cards = self.engine.get_config()["cards"]
        self.assertEqual([c["cvv_saved"] for c in cards], [False, False])
        self.assertNotIn("999", json.dumps(self.engine.get_config()))


if __name__ == "__main__":
    unittest.main()
