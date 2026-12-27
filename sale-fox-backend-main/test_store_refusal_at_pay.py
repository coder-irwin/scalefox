"""18 Dec 2026 12:24 live: Flipkart refused 3 x iPhone 17 at Pay ('Some of the item(s) you are trying to checkout are
either out of stock or not deliverable to your address' + 'Retry payment'); the app said 'Awaiting Bank OTP'."""
import os, sys, unittest
from pathlib import Path
from unittest import mock
sys.path.insert(0, str(Path(__file__).resolve().parent)); sys.path.insert(0, str(Path(__file__).resolve().parent / "automation"))
import tests_support  # noqa: F401,E402
from payment_systems import base_payment as bp  # noqa: E402

MODAL = ("Some of the item(s) you are trying to checkout are either out of stock or not deliverable to your address. "
         "Please review and try again")
PAGE = ("<html><body><div>Credit / Debit / ATM Card</div><div>Net Banking</div><div>UPI Unavailable</div>"
        "<input value='4111 1111 1111 1111' name='cardNumber'><div class=modal><div><p>" + MODAL + "</p>"
        "<button>Retry payment</button></div></div></body></html>")


class StoreRefusalJsTests(unittest.TestCase):
    @unittest.skipIf(os.environ.get("SKIP_BROWSER_TESTS"), "browser tests disabled")
    def test_settle_js_reads_the_refusal(self):
        from selenium import webdriver
        o = webdriver.ChromeOptions(); o.add_argument("--headless=new")
        d = webdriver.Chrome(options=o)
        try:
            d.get("data:text/html;charset=utf-8," + PAGE)
            info = d.execute_script(bp._SETTLE_JS)
            self.assertIn("out of stock or not deliverable", info["refused"])
            self.assertFalse(info["otp"])
            d.get("data:text/html;charset=utf-8,<html><body><div>Credit card</div><input name=cardNumber></body></html>")
            self.assertEqual(d.execute_script(bp._SETTLE_JS)["refused"], "")
        finally:
            d.quit()


class StoreRefusalFlowTests(unittest.TestCase):
    def test_settle_returns_bounced_and_keeps_words(self):
        driver = mock.MagicMock()
        driver.execute_script.return_value = {"host": "www.flipkart.com", "refused": MODAL}
        engine = mock.MagicMock(spec=["log", "raise_if_cancelled"])
        with mock.patch.object(bp.time, "sleep"), mock.patch("upi_watch.find_otp_box", return_value=None):
            where = bp.settle_after_pay(driver, engine, "flipkart", seconds=5)
        self.assertEqual(where, "bounced")
        self.assertIn("out of stock", engine._store_refusal)
        self.assertTrue(any("refused the order at payment" in str(c) for c in engine.log.call_args_list))

    def test_bulk_reads_it_as_unavailable(self):
        import bulk_fill
        msg = (f"Flipkart refused the order at payment: '{MODAL}'. Nothing was paid. The item may be out of stock "
               "or limited per order: try fewer units, another profile or another address.")
        self.assertTrue(bulk_fill.UNAVAILABLE.search(msg))


class FlipkartBankBounceTests(unittest.TestCase):
    def test_pending_page_after_bank_step_is_a_failed_payment(self):
        from payment_systems.flipkart_payment import FlipkartPaymentSystem as F
        url = "https://pay.flipkart.com/payments?isRevampedDesktopView=true&token=PN2612"
        text = "Complete Payment The transaction is currently pending Credit / Debit / ATM Card Card Number Pay ₹1,78,798"
        why = F.bank_step_bounced(url, text)
        self.assertIn("transaction is currently pending", why)
        self.assertEqual(F.bank_step_bounced("https://secureacs.m2pfintech.com/otp", text), "")
        self.assertEqual(F.bank_step_bounced(url, "Complete Payment Credit / Debit / ATM Card"), "")

    def test_watcher_uses_the_flipkart_hook(self):
        import upi_watch
        engine = mock.MagicMock(); engine.brand = "Flipkart"
        why = upi_watch._store_bounce(engine, "https://pay.flipkart.com/payments?x=1", "The transaction is currently pending")
        self.assertIn("did not approve", why)


class InsufficientBalanceTests(unittest.TestCase):
    def test_insufficient_balance_after_otp(self):
        from payment_systems.flipkart_payment import FlipkartPaymentSystem as F
        why = F.bank_step_bounced("https://pay.flipkart.com/payments?x=1", "Complete Payment You have insufficient balance "
                                  "to complete this payment. Please try a different payment method. UPI Scan QR and Pay")
        self.assertIn("insufficient balance", why)


if __name__ == "__main__":
    unittest.main()
