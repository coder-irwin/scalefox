"""17 Dec 2026 (self-awareness phase 1): the page model names the checkout page from what is on screen, and every
failure records where the app stopped. Page texts below are from the stores' real pages seen tonight."""
import json, os, sys, tempfile, unittest
from pathlib import Path
from unittest import mock
sys.path.insert(0, str(Path(__file__).resolve().parent)); sys.path.insert(0, str(Path(__file__).resolve().parent / "automation"))
import tests_support  # noqa: F401,E402
import page_model, run_journal  # noqa: E402


def snap(url, text="", dialogs=(), inputs=(), title=""):
    return {"url": url, "text": text, "dialogs": list(dialogs), "inputs": list(inputs), "title": title}


class PageModelTests(unittest.TestCase):
    def test_amazon_pages(self):
        self.assertEqual(page_model.classify("Amazon", snap("https://www.amazon.in/checkout/p/p-420-5234088-7054764/pay?pipelineType=Chewbacca",
                                                           "Payment method CREDIT & DEBIT CARDS"))["page"], "payment")
        # tonight 22:26: the 'not saved' sheet over the billing step
        r = page_model.classify("Amazon", snap("https://www.amazon.in/checkout/p/p-420-1/pay", "Select a billing address",
                                               dialogs=["Your card is not saved yet Save your card as per RBI guidelines Continue without saving"]))
        self.assertEqual(r["page"], "save_card_sheet")
        self.assertEqual(page_model.classify("Amazon", snap("https://www.amazon.in/ZEBRONICS-Wired/dp/B0B", "Buy Now Add to Cart"))["page"], "product")
        self.assertEqual(page_model.classify("Amazon", snap("https://www.amazon.in/gp/buy/thankyou/handlers", "Order placed, thank you!"))["page"], "paid")

    def test_bank_otp_off_store(self):
        r = page_model.classify("Flipkart", snap("https://secureacs.m2pfintech.com/acs/otp", "Enter the One Time Password (OTP) sent to",
                                                 inputs=["password:otp"]))
        self.assertEqual(r["page"], "bank_otp")

    def test_jiomart_and_reliance_return_pages(self):
        self.assertEqual(page_model.classify("JioMart", snap("https://www.jiomart.com/checkout/order-status?success=true&order_id=JM1"))["page"], "paid")
        self.assertEqual(page_model.classify("Reliance Digital", snap("https://www.reliancedigital.in/order-status?success=false"))["page"], "payment_failed")
        self.assertEqual(page_model.classify("JioMart", snap("https://payments.jio.com/JioOnePay/"))["page"], "payment")

    def test_flipkart_and_croma(self):
        self.assertEqual(page_model.classify("Flipkart", snap("https://www.flipkart.com/payments?token=x", "Credit / Debit / ATM Card Net Banking"))["page"], "payment")
        self.assertEqual(page_model.classify("Croma", snap("https://www.croma.com/checkout", "Shipping Address Proceed To Payment"))["page"], "address")
        self.assertEqual(page_model.classify("Croma", snap("https://www.croma.com/cart", "Checkout"))["page"], "cart")

    def test_jiomart_product_address_seen_live(self):
        self.assertEqual(page_model.classify("JioMart", snap("https://www.jiomart.com/product/kratos-kr-e02-thump-ear-wired-earphone/1234",
                                                             "Kratos KR E02 Add to Cart"))["page"], "product")

    def test_unknown_is_said(self):
        self.assertEqual(page_model.classify("Flipkart", snap("https://www.flipkart.com/some/new/page", "hello", title="New"))["page"], "unknown")

    def test_scripts_text_is_not_used(self):
        # visible text without the payment words and no payment URL: not 'payment' (page_source false positive)
        self.assertNotEqual(page_model.classify("Flipkart", snap("https://www.flipkart.com/checkout/init", "Order Summary"))["page"], "payment")


class _Engine:
    brand = "Amazon"
    def __init__(self):
        self.state = {"account": 2, "current_step": 5}; self.run_context = {}


class JournalTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.env = mock.patch.dict(os.environ, {"SALEFOX_JOURNAL_DIR": os.path.join(self.tmp.name, "j"),
                                                "SALEFOX_EVIDENCE_DIR": os.path.join(self.tmp.name, "e")}); self.env.start()

    def tearDown(self):
        self.env.stop(); self.tmp.cleanup()

    def test_failure_says_where_with_screenshot(self):
        e = _Engine()
        run_journal.record(e, "START", "Launching Amazon checkout for Account 2...")
        run_journal.record(e, "ACTION", "Confirming the Amazon billing address...")
        d = mock.MagicMock()
        d.execute_script.return_value = {"url": "https://www.amazon.in/checkout/p/p-420-1/pay", "text": "Select a billing address",
                                         "dialogs": ["Your card is not saved yet Continue without saving"], "inputs": [], "buttons": ["Use this address"]}
        info = run_journal.on_failure(e, d, "Amazon asked to confirm the billing address, but Use this address was not accepted.")
        self.assertEqual(info["page"], "save_card_sheet")
        self.assertIn("Stopped on the save card sheet page (amazon.in/checkout", info["where"])
        self.assertIn("after: Confirming the Amazon billing address", info["where"])
        d.save_screenshot.assert_called_once()
        rec = run_journal.recent()
        self.assertEqual(rec[0]["page"], "save_card_sheet")
        lines = Path(e._journal_path).read_text().splitlines()
        self.assertEqual([json.loads(l)["level"] for l in lines], ["START", "ACTION", "FAILURE"])

    def test_never_raises(self):
        e = _Engine(); d = mock.MagicMock(); d.execute_script.side_effect = RuntimeError("window gone")
        d.current_url = "https://www.amazon.in/x"
        info = run_journal.on_failure(e, d, "x")
        self.assertIn("where", info)


class MilestonePageTests(unittest.TestCase):
    """18 Dec 2026 (phase 2.4): milestones record the page the app really sees."""
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.env = mock.patch.dict(os.environ, {"SALEFOX_JOURNAL_DIR": os.path.join(self.tmp.name, "j")}); self.env.start()

    def tearDown(self):
        self.env.stop(); self.tmp.cleanup()

    def test_handoff_records_seen_page(self):
        e = _Engine(); e.driver = mock.MagicMock()
        e.driver.execute_script.return_value = {"url": "https://secureacs.m2pfintech.com/otp", "text": "Enter the OTP sent",
                                                "dialogs": [], "inputs": ["password:otp"]}
        run_journal.record(e, "START", "Launching")
        run_journal.record(e, "HANDOFF", "The bank's OTP page is open")
        run_journal.record(e, "ACTION", "Some other step")
        lines = [json.loads(l) for l in Path(e._journal_path).read_text().splitlines()]
        self.assertEqual(lines[1].get("seen_page"), "bank_otp")
        self.assertNotIn("seen_page", lines[2])


if __name__ == "__main__":
    unittest.main()
