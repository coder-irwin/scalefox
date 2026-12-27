"""17 Dec 2026 13:54 (live): Amazon selected the saved Visa 4242 and showed no CVV box; the run must go on."""
import sys, unittest
from pathlib import Path
from unittest import mock
sys.path.insert(0, str(Path(__file__).resolve().parent)); sys.path.insert(0, str(Path(__file__).resolve().parent / "automation"))
import tests_support  # noqa: F401,E402


class Eng:
    def __init__(self): self.logs = []
    def log(self, m, level="INFO"): self.logs.append((level, m))
    def raise_if_cancelled(self): pass


class SavedCardNoCvv(unittest.TestCase):
    def _ps(self, cvv_len, use_ok=True):
        from payment_systems.amazon_payment import AmazonPaymentSystem
        ps = AmazonPaymentSystem()
        ps._select_saved_card = mock.Mock(return_value=True)
        ps._enter_card_cvv = mock.Mock(return_value=False)
        ps._cvv_field_length = mock.Mock(return_value=cvv_len)
        ps._click_use_payment_method = mock.Mock(return_value=use_ok)
        return ps

    def test_no_cvv_box_goes_on(self):
        ps = self._ps(0); e = Eng()
        with mock.patch("time.sleep"):
            ps._confirm_card_cvv(mock.Mock(), e, "4242", "123")
        ps._click_use_payment_method.assert_called()
        self.assertTrue(any("asks no CVV" in m for _, m in e.logs))

    def test_cvv_box_present_but_not_typed_still_fails(self):
        ps = self._ps(1)
        with mock.patch("time.sleep"), self.assertRaises(RuntimeError):
            ps._confirm_card_cvv(mock.Mock(), Eng(), "4242", "123")


if __name__ == "__main__":
    unittest.main()
