"""Bug #62 (17 Dec 2026 04:40, by eye): after Pay with a card, Flipkart came back to its payment options with 'The
transaction is currently pending' and the app said 'Awaiting Bank OTP'. Local data: pages in headless Chrome."""
import os, sys, tempfile, unittest
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent)); sys.path.insert(0, str(Path(__file__).resolve().parent / "automation"))
import tests_support  # noqa: F401,E402


@unittest.skipIf(os.environ.get("SKIP_BROWSER_TESTS"), "browser tests disabled")
class BankOrBounce(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from selenium import webdriver
        o = webdriver.ChromeOptions(); o.add_argument("--headless=new"); cls.d = webdriver.Chrome(options=o)

    @classmethod
    def tearDownClass(cls):
        cls.d.quit()

    def page(self, html):
        f = Path(tempfile.mkdtemp()) / "p.html"; f.write_text(f"<meta charset=utf-8><body>{html}</body>", encoding="utf-8")
        self.d.get(f.as_uri())

    def test_payment_options_back_with_pending_note_is_a_bounce(self):
        from payment_systems.flipkart_payment import FlipkartPaymentSystem
        self.page("<p>The transaction is currently pending</p><div>UPI</div><div>Credit / Debit / ATM Card</div><div>Net Banking</div>"
                  "<div>Cash on Delivery</div><h2>Scan QR and Pay</h2>")
        self.assertEqual(FlipkartPaymentSystem()._bank_or_bounce(self.d, seconds=2), "bounced")

    def test_otp_box_is_the_bank_step(self):
        from payment_systems.flipkart_payment import FlipkartPaymentSystem
        self.page("<h3>HDFC Bank NetSafe</h3><p>Enter the OTP sent to your mobile</p><input placeholder='Enter OTP'>")
        self.assertEqual(FlipkartPaymentSystem()._bank_or_bounce(self.d, seconds=2), "bank")

    def test_indusind_id_check_page_is_the_bank_step(self):
        """Bug #77 (17 Dec 2026 10:26, live client order): IndusInd's 'ID Check' page after Pay."""
        from payment_systems.flipkart_payment import FlipkartPaymentSystem
        self.page("<h1>IndusInd Bank</h1><p>Enter OTP sent to your registered mobile number XXXXXXXX0001</p>"
                  "<input placeholder='Enter OTP' maxlength='6'><button>Resend OTP</button><button>Confirm & Pay</button>"
                  "<p>Amount to be paid INR 648.00</p><p>Page will expire in 9:49 mins</p>")
        self.assertEqual(FlipkartPaymentSystem()._bank_or_bounce(self.d, seconds=2), "bank")

    def test_quiet_page_is_unknown(self):
        from payment_systems.flipkart_payment import FlipkartPaymentSystem
        self.page("<p>Processing your payment…</p>")
        self.assertEqual(FlipkartPaymentSystem()._bank_or_bounce(self.d, seconds=1), "unknown")

    def test_bounce_message_stops_the_fill_run(self):
        import bulk_fill
        self.assertTrue(bulk_fill.CARD_NOT_SAVED.search("Flipkart did not open the bank page for the card ending in 1111: its payment page came back"))


if __name__ == "__main__":
    unittest.main()
