"""17 Dec 2026 22:24 live (client order): 'Add a new credit or debit card' pressed once, no popup, run failed."""
import sys, unittest
from pathlib import Path
from unittest import mock
sys.path.insert(0, str(Path(__file__).resolve().parent)); sys.path.insert(0, str(Path(__file__).resolve().parent / "automation"))
import tests_support  # noqa: F401,E402


class Eng:
    def __init__(self): self.logs = []
    def log(self, m, level="INFO"): self.logs.append((level, m))
    def raise_if_cancelled(self): pass


class AddCardRetryTests(unittest.TestCase):
    def _ps(self, opens_on_press):
        from payment_systems.amazon_payment import AmazonPaymentSystem
        ps = AmazonPaymentSystem(); state = {"presses": 1}  # the caller already pressed once
        def click_phrase(d, phrase):
            if "add a new credit or debit card" in phrase:
                state["presses"] += 1
                return True
            return False
        ps._click_phrase = click_phrase
        ps._click_label = lambda d, l: True
        ps._wait_for_add_card_popup = lambda d, e: state["presses"] >= opens_on_press
        return ps, state

    def test_second_press_opens_the_popup(self):
        ps, state = self._ps(2); e = Eng()
        with mock.patch("time.sleep"):
            self.assertTrue(ps._open_add_card_popup_with_retries(mock.Mock(), e))
        self.assertEqual(state["presses"], 2)
        self.assertTrue(any("pressing 'Add a new credit or debit card' again" in m for _, m in e.logs))

    def test_gives_up_after_three_presses(self):
        ps, state = self._ps(99)
        with mock.patch("time.sleep"):
            self.assertFalse(ps._open_add_card_popup_with_retries(mock.Mock(), Eng()))
        self.assertEqual(state["presses"], 3)

    def test_popup_open_at_once_needs_no_extra_press(self):
        ps, state = self._ps(1)
        with mock.patch("time.sleep"):
            self.assertTrue(ps._open_add_card_popup_with_retries(mock.Mock(), Eng()))
        self.assertEqual(state["presses"], 1)


if __name__ == "__main__":
    unittest.main()
