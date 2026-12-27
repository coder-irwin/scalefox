"""16 Dec 2026 18:10 (Flow 1, Flipkart Prism Blue variant): an out-of-stock refusal was retried 3 times because its
message also said "did not open ... Nothing was ordered". Store refusals are final; only transient errors retry."""
import sys, unittest
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent)); sys.path.insert(0, str(Path(__file__).resolve().parent / "automation"))
import tests_support  # noqa: F401,E402
import bulk_runner  # noqa: E402


class RetryRuleTests(unittest.TestCase):
    def test_store_refusals_are_not_retried(self):
        for msg in (
            "Flipkart checkout did not open: this variant is out of stock. Nothing was ordered. Pick a deliverable product/colour or change the account's address.",
            "Reliance Digital says this item is 'Currently unavailable online. Visit nearest store' for this account's delivery PIN (Notify Me shown). Nothing was ordered; pick another product.",
            "Amazon says this item is 'Quantity limit met for this seller' for this account's delivery PIN (Notify Me shown). Nothing was ordered; pick another product.",
            "Cash on Delivery not available (profile 2, 1 unit). Amazon says: “Unavailable for this payment.” Nothing was ordered; try fewer units per order.",
        ):
            self.assertFalse(bulk_runner.is_recoverable(msg), msg)

    def test_transient_errors_still_retry(self):
        for msg in (
            "The Amazon page changed while the bot was clicking (the page redrew). Nothing was ordered; start again (a bulk run retries this once by itself).",
            "Amazon's 'Place your order' button was not found. Nothing was ordered.",
            "The checkout Chrome window was closed or lost during the run. Nothing was ordered.",
        ):
            self.assertTrue(bulk_runner.is_recoverable(msg), msg)


class BrandRefusalsAreFinal(unittest.TestCase):
    """19 Dec 2026 16:28 live (Apple UPI, Test only): Apple's own refusal was retried 4 times as 'a temporary page
    problem'. The brand pipeline's refusal / sign-in / not-built / store-error wordings are final; marketplaces unchanged."""
    APPLE = ("Apple refused at 'add_to_cart': Apple showed its 'Page Not Found' page after Add to Bag. Apple says: "
             "'Page Not Found'. Nothing was ordered.")

    def test_brand_refusals_are_not_recoverable(self):
        for msg in (
            self.APPLE,
            "Samsung needs a signed-in account at 'sign_in_check': Samsung asks for a sign-in. Nothing was ordered.",
            "Samsung: the 'set_gst' step is not built yet (not found on the page). Nothing was ordered.",
            "Samsung shows an error on its card form: 'Please enter a valid card number' (card ending 9876). Nothing was "
            "pressed or ordered.",
        ):
            self.assertFalse(bulk_runner.is_recoverable(msg), msg)
            self.assertTrue(bulk_runner.brand_final(msg), msg)
        # a brand page that changed (no refusal words) still gets its one retry, like a marketplace glitch
        self.assertTrue(bulk_runner.is_recoverable("The Samsung page changed while the bot was clicking (the page "
                                                   "redrew). Nothing was ordered; start again."))

    def test_marketplace_retry_words_are_unchanged(self):
        for msg in ("Amazon's 'Place your order' button was not found. Nothing was ordered.",
                    "Flipkart's payment page did not open. Nothing was ordered."):
            self.assertTrue(bulk_runner.is_recoverable(msg), msg)
            self.assertFalse(bulk_runner.brand_final(msg), msg)


if __name__ == "__main__":
    unittest.main()


class StoreRefusedAccountAtFinalTests(unittest.TestCase):
    """24 Dec 2026 17:21 live (vivo): the store refused the ACCOUNT right after 'Place order' (order limit); the batch
    must move to the next profile instead of stopping for review."""

    def _engine(self, error):
        class E:  # noqa: D401
            final_approved = True
            state = {"error": error}
        return E()

    def test_account_limit_after_place_order_is_failed_not_review(self):
        import bulk_runner
        e = self._engine("Vivo refused at 'place_order': this account reached Vivo's order limit. Vivo says: 'Maximum "
                         "order limit reached on this account. Please use another account. Confirm'. Nothing was paid.")
        self.assertEqual(bulk_runner._classify(e, "error", False, False), "FAILED")

    def test_other_errors_after_approval_still_need_review(self):
        import bulk_runner
        e = self._engine("'Place order' was pressed on Vivo but its payment page did not open. Check Vivo's My Orders "
                         "(To Pay) before trying again: an unpaid order may exist. Nothing was paid.")
        self.assertEqual(bulk_runner._classify(e, "error", False, False), "REQUIRES_REVIEW")
