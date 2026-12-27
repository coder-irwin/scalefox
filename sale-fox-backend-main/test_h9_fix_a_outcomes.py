"""H9 dashboard E2E findings F4 + F12 (27 Dec 2026). No browser.
F4: outcomes' card_not_saved rule ('is not saved on this') also caught ADDRESS errors (vivo / Mi 'The chosen address is
    not saved on this vivo account'), so the row said 'card not saved' and offered card advice.
F12: raw Selenium text ('Message: element not interactable (Session info: chrome=...); For documentation ...') reached
    the bulk row and the window. Now a plain sentence; the raw text stays in the app log only."""
import sys
import threading
import unittest
from pathlib import Path
from unittest import mock

import tests_support  # noqa: F401

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE / "automation"))
import outcomes  # noqa: E402

RAW = ("Message: element not interactable\n  (Session info: chrome=159.0.8154.113); For documentation on this error, "
       "please visit: https://www.selenium.dev/documentation/webdriver/troubleshooting/errors#element-not-interactable-"
       "exception\nStacktrace:\n0   chromedriver 0x0000000102c3a1c8 cxxbridge1$str$ptr + 2891220")


class CardNotSavedIsOnlyForCards(unittest.TestCase):
    def test_address_not_saved_is_not_a_card_problem(self):
        for msg, store in (
                ("The chosen address is not saved on this vivo account and vivo's 'Add address' form did not open (no "
                 "'Please enter pincode' box): Home Delhi.", "vivo"),
                ("The order's address (Testraj Singh, PIN 110001) is not saved on this Mi account. Saved: none.", "Xiaomi")):
            with self.subTest(store=store):
                got = outcomes.classify(msg, store, payment_method="cards", card_last4="4242")
                self.assertNotEqual(got["error_code"], "card_not_saved")
                self.assertEqual(got["error_code"], "no_address")
                self.assertNotIn("card", got["next_action"].lower())

    def test_card_messages_still_card_not_saved(self):
        for msg in ("The card ending in 1111 is not saved on this Flipkart account (profile 2), and the app cannot type it in.",
                    "The card ending in 1000 is not saved on this computer any more (removed from Account Setup → Cards "
                    "after the Buy started). Nothing was ordered on profile 2; choose another card for it.",
                    "Flipkart: card ending in 1111 is not saved on this Flipkart account and cannot be typed. Nothing was paid."):
            with self.subTest(msg=msg[:40]):
                self.assertEqual(outcomes.classify(msg, "Flipkart", payment_method="cards")["error_code"], "card_not_saved")


class RawBrowserTextBecomesPlain(unittest.TestCase):
    def test_plain_browser_error(self):
        plain = outcomes.plain_browser_error(RAW, "Apple")
        for bad in ("Message:", "Session info", "selenium.dev", "Stacktrace", "chromedriver"):
            self.assertNotIn(bad, plain)
        self.assertIn("Apple", plain)
        self.assertIn("hidden or covered", plain)
        self.assertEqual(outcomes.plain_browser_error("Flipkart kept the quantity at 3.", "Flipkart"),
                         "Flipkart kept the quantity at 3.")   # store / app words are never touched
        self.assertTrue(outcomes.raw_browser_error(RAW))
        self.assertFalse(outcomes.raw_browser_error("Nothing was ordered."))

    def test_prefix_kept_and_other_kinds(self):
        wrapped = "Apple checkout stopped at 'pay': " + RAW
        plain = outcomes.plain_browser_error(wrapped, "Apple", nothing_ordered=False)
        self.assertTrue(plain.startswith("Apple checkout stopped at 'pay'"), plain)
        self.assertNotIn("Session info", plain)
        self.assertNotIn("Nothing was ordered", plain)
        nse = outcomes.plain_browser_error("Message: no such element: Unable to locate element: {\"method\":\"css "
                                           "selector\",\"selector\":\"#pay\"}\n  (Session info: chrome=1)", "vivo")
        self.assertNotIn("selector", nse)
        self.assertIn("vivo", nse)

    def test_plain_text_is_not_retried_as_a_glitch(self):
        import bulk_runner
        self.assertFalse(bulk_runner.is_recoverable(outcomes.plain_browser_error(RAW, "Apple")))

    def test_engine_failure_message_and_row_are_plain(self):
        import unified_automation as ua
        engine = ua.AutomationEngine.__new__(ua.AutomationEngine)
        engine.brand, engine.lock, engine.state = "Apple", threading.Lock(), {"logs": []}
        engine.cancel_event, engine.run_context, engine.driver, engine.driver_account = threading.Event(), {}, None, None
        from selenium.common.exceptions import ElementNotInteractableException
        err = ElementNotInteractableException("element not interactable\n  (Session info: chrome=159.0.8154.113); For "
                                              "documentation on this error, please visit: https://www.selenium.dev/x")
        with mock.patch.object(ua.AutomationEngine, "log"), \
                mock.patch.object(ua.AutomationEngine, "record_order") as record, \
                mock.patch("run_journal.on_failure", return_value=None):
            engine.handle_pipeline_error(err)
        msg = engine.state["error"]
        self.assertNotIn("Session info", msg)
        self.assertNotIn("Message:", msg)
        self.assertNotIn("selenium.dev", msg)
        self.assertIn("Apple", msg)
        self.assertIn("Nothing was ordered", msg)   # no final press in this run
        self.assertNotIn("Session info", record.call_args[0][2])


if __name__ == "__main__":
    unittest.main()
