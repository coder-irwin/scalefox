"""17 Dec 2026 22:10-22:13 live (client order, Mastercard 1111 added on Amazon profile 1): after 'Continue without
saving' Amazon showed 'Select a billing address' with the 'Your card is not saved yet' sheet on top again; the run
failed with 'Use this payment method stayed unavailable'. The billing step means the card step is done."""
import sys, unittest
from pathlib import Path
from unittest import mock
sys.path.insert(0, str(Path(__file__).resolve().parent)); sys.path.insert(0, str(Path(__file__).resolve().parent / "automation"))
import tests_support  # noqa: F401,E402


class Eng:
    def __init__(self): self.logs = []
    def log(self, m, level="INFO"): self.logs.append((level, m))
    def raise_if_cancelled(self): pass


class Page:
    """Billing step with the sheet shown again `sheet_times` times; 'Use this address' finishes the step."""
    def __init__(self, sheet_times):
        self.sheet = True; self.left = sheet_times; self.billing = True; self.clicks = []


def _ps(page):
    from payment_systems.amazon_payment import AmazonPaymentSystem
    ps = AmazonPaymentSystem()
    ps._label_visible = lambda d, label: {"select a billing address": page.billing}.get(label, False)
    ps._card_save_dialog_visible = lambda d: page.sheet
    def click_enabled(d, label):
        page.clicks.append(label)
        if label == "continue without saving" and page.sheet:
            page.left -= 1; page.sheet = False
            return True
        return False
    def click_label(d, label):
        page.clicks.append(label)
        if label == "use this address":
            if page.left > 0:  # Amazon shows the sheet again instead of accepting
                page.sheet = True
            else:
                page.billing = False
        return True
    ps._click_enabled_label = click_enabled
    ps._press_on_top = lambda d, label: "INPUT.a-button-input" if click_enabled(d, label) else ""
    ps._real_press_on_top = lambda d, label: "real mouse on INPUT" if click_enabled(d, label) else ""
    ps._close_save_card_sheet = lambda d: ""
    ps._click_label = click_label
    ps._decline_save_card_anywhere = lambda d: False
    ps._place_order_visible = lambda d: False
    ps._evidence = mock.Mock()
    return ps


class BillingSheetTests(unittest.TestCase):
    def test_billing_step_counts_as_card_step_done_even_with_the_sheet_on_top(self):
        page = Page(2); ps = _ps(page)
        ps._click_enabled_label = lambda d, label: page.clicks.append(label) or True  # the sheet stays up (as live)
        with mock.patch("time.sleep"):
            self.assertTrue(ps._click_use_payment_method(mock.Mock(), Eng()))
        self.assertNotIn("use this payment method", page.clicks)

    def test_sheet_answered_each_time_then_billing_address_accepted(self):
        page = Page(3); ps = _ps(page); e = Eng()
        with mock.patch("time.sleep"):
            ps._confirm_billing_address(mock.Mock(), e)
        self.assertFalse(page.billing)
        self.assertEqual(page.clicks.count("continue without saving"), 3)
        self.assertNotIn("save card & continue", page.clicks)  # never saves the card

    def test_step_that_never_clears_fails_honestly_with_a_screenshot(self):
        page = Page(99); ps = _ps(page)
        with mock.patch("time.sleep"), self.assertRaises(RuntimeError):
            ps._confirm_billing_address(mock.Mock(), Eng())
        ps._evidence.assert_called()


if __name__ == "__main__":
    unittest.main()
