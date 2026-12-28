"""28 Dec 2026 (end-to-end pass on a slow connection): Amazon fills its checkout sections in after the page loads
("Loading your payment information..." / "Loading your address information..."). Reading a section while the spinner
showed gave "Amazon did not show a Net Banking option" and "Amazon's address list did not open after 'Change'".
Fake drivers only (the spinner shows for a few real seconds); nothing is contacted."""
import sys, time, unittest
from pathlib import Path
from unittest import mock
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE)); sys.path.insert(0, str(HERE / "automation"))
import tests_support  # noqa: F401,E402
from payment_systems import amazon_payment as ap  # noqa: E402

SPINNER_S = 2.5


class SlowAmazonPage:
    """body text says 'Loading your payment information...' for SPINNER_S real seconds, then the section is there."""

    def __init__(self, text_after="Net Banking\nCredit or debit card"):
        self.t0 = time.monotonic()
        self.after = text_after

    def loading(self):
        return time.monotonic() - self.t0 < SPINNER_S

    def execute_script(self, js, *a):
        if js == ap._BODY_TEXT_JS:
            return "Payment method\nLoading your payment information..." if self.loading() else self.after
        return None

    def find_elements(self, *a, **k):
        return []


class Eng:
    def __init__(self):
        import threading
        self.run_context = {"bank_name": "HDFC Bank"}
        self.logs = []
        self.lock = threading.Lock()
        self.state = {"current_step": 0, "progress": 0}

    def log(self, msg, level="INFO"):
        self.logs.append((level, msg))

    def raise_if_cancelled(self):
        return None


class HelperTests(unittest.TestCase):
    def test_waits_until_the_spinner_is_gone(self):
        page = SlowAmazonPage()
        self.assertTrue(ap.amazon_still_loading(page))
        t = time.monotonic()
        self.assertTrue(ap.wait_amazon_sections_loaded(page, timeout=10))
        self.assertGreaterEqual(time.monotonic() - t, SPINNER_S - 0.6)
        self.assertFalse(ap.amazon_still_loading(page))

    def test_gives_up_after_the_timeout(self):
        page = SlowAmazonPage()
        self.assertFalse(ap.wait_amazon_sections_loaded(page, timeout=0.5))

    def test_other_text_is_not_a_spinner(self):
        self.assertFalse(ap.AMAZON_LOADING_RE.search("Delivering to Test Person ... Order Total ₹134.00"))
        self.assertTrue(ap.AMAZON_LOADING_RE.search("Select a delivery address\\nLoading your address information..."))
        self.assertTrue(ap.AMAZON_LOADING_RE.search("Payment method\\nSetting your payment method..."))  # 23:34 live


class NetBankingWaitsForTheSectionTests(unittest.TestCase):
    def test_net_banking_chosen_after_the_spinner_not_reported_missing(self):
        page = SlowAmazonPage()
        ps = ap.AmazonPaymentSystem()
        labels = []

        def click_label(driver, label):
            labels.append((label, page.loading()))
            return label == "net banking" and not page.loading()  # the option exists only once the section is drawn
        with mock.patch("captcha_guard.wait_for_person", lambda *a, **k: None), \
                mock.patch("order_log.note_store_address", lambda *a, **k: None), \
                mock.patch.object(ps, "_advance_to_payment"), mock.patch.object(ps, "_click_label", side_effect=click_label):
            with self.assertRaises(Exception) as ctx:  # it then looks for the bank in a list the fake page lacks
                ps.process_payment(page, Eng(), "Example cable", payment_method="netbanking")
        self.assertNotIn("did not show a Net Banking option", str(ctx.exception))
        self.assertIn(("net banking", False), labels)  # chosen once the section had loaded
        self.assertNotIn(("net banking", True), labels)  # never looked for while the spinner showed


if __name__ == "__main__":
    unittest.main()
