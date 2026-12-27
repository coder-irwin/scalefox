"""17 Dec 2026 (live client order, Amazon, real card): the popup took the card and 'Use this payment method' now goes
straight on. The step after 'Place your order' was not seen live yet: it must tell the bank's 3-D Secure page (OTP box /
ACS iframe / left amazon.in -> 'awaiting bank', watcher kind 'bank') from Amazon's own 'payment declined' page and
from the 'This is a pending order' prompt. Headless replica pages; nothing is contacted, nothing real is typed."""
import os, sys, tempfile, unittest
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent)); sys.path.insert(0, str(Path(__file__).resolve().parent / "automation"))
import tests_support  # noqa: F401,E402


@unittest.skipIf(os.environ.get("SKIP_BROWSER_TESTS"), "browser tests disabled")
class AmazonBankOrDeclineTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from selenium import webdriver
        from payment_systems.amazon_payment import AmazonPaymentSystem
        o = webdriver.ChromeOptions(); o.add_argument("--headless=new"); cls.d = webdriver.Chrome(options=o)
        cls.sys = AmazonPaymentSystem()

    @classmethod
    def tearDownClass(cls):
        cls.d.quit()

    def page(self, html):
        f = Path(tempfile.mkdtemp()) / "p.html"; f.write_text(f"<meta charset=utf-8><body>{html}</body>", encoding="utf-8")
        self.d.get(f.as_uri())

    def test_bank_otp_page_is_the_bank_step(self):
        self.page("<h1>IndusInd Bank</h1><p>Enter OTP sent to your registered mobile number XXXXXXXX0001</p>"
                  "<input placeholder='Enter OTP' maxlength='6'><button>Resend OTP</button><button>Confirm &amp; Pay</button>")
        self.assertEqual(self.sys._bank_or_decline(self.d, seconds=1), ("bank", ""))

    def test_acs_iframe_on_amazons_page_is_the_bank_step(self):
        self.page("<h1>Amazon.in</h1><p>Your bank needs to verify this payment</p>"
                  "<iframe name='acs-frame' style='width:500px;height:400px' srcdoc='<p>loading</p>'></iframe>")
        self.assertEqual(self.sys._bank_or_decline(self.d, seconds=1), ("bank", ""))

    def test_amazon_decline_wording_is_reported_in_its_words(self):
        self.page("<h2>There was a problem with your payment</h2><p>Your card was declined. Revise your payment method.</p>"
                  "<button>Change payment method</button>")
        where, said = self.sys._bank_or_decline(self.d, seconds=1)
        self.assertEqual(where, "declined")
        self.assertIn("problem with your payment", said.lower())

    def test_quiet_page_is_unknown_and_the_watcher_takes_over(self):
        self.page("<p>Processing your order…</p>")
        self.assertEqual(self.sys._bank_or_decline(self.d, seconds=1), ("unknown", ""))

    def test_checkout_small_print_is_not_a_decline(self):
        # the Amazon checkout footer (still on /spc) mentions payment in passing: not the store refusing the card
        self.page("<p>Pay with card ending in 1111</p><p>We'll send a confirmation once your order is placed. "
                  "If a payment issue arises we will let you know.</p><button>Place your order</button>")
        self.assertEqual(self.sys._bank_or_decline(self.d, seconds=1), ("unknown", ""))

    def test_pending_order_prompt_is_recognised(self):
        self.page("<h2>This is a pending order</h2><p>You already have an order for this item awaiting payment. "
                  "Would you like to place the same order again?</p><button>Place your order</button>")
        self.assertTrue(self.sys._pending_order_page(self.d))
        self.page("<p>Enter OTP</p><input placeholder='Enter OTP'>")
        self.assertFalse(self.sys._pending_order_page(self.d))


class AmazonCardPathShapeTests(unittest.TestCase):
    """The card path ends in finish_flow(status='awaiting_bank') unless the store confirmed the order: finish_flow is
    what starts upi_watch with kind='bank' (unified_automation), so the dashboard's Bank OTP box is live."""
    def test_card_path_source_reports_awaiting_bank_and_checks_the_bank_step(self):
        import inspect
        from payment_systems.amazon_payment import AmazonPaymentSystem
        src = inspect.getsource(AmazonPaymentSystem._pay_card)
        self.assertIn('status=None if confirmed else "awaiting_bank"', src)
        self.assertIn("_bank_or_decline(driver", src)
        self.assertIn("_pending_order_page(driver)", src)
        self.assertLess(src.index("_bank_or_decline(driver"), src.index("watch_order_confirmation("))

    def test_finish_flow_starts_the_bank_watcher_for_awaiting_bank(self):
        import inspect
        from unified_automation import AutomationEngine
        src = inspect.getsource(AutomationEngine.finish_flow)
        self.assertIn('kind = "upi" if final_status == "awaiting_upi_qr" else "bank"', src)
        self.assertIn("upi_watch.start_watch(self", src)


if __name__ == "__main__":
    unittest.main()
