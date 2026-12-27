"""17 Dec 2026 (JioMart agent, measured on a replica): the bank-wait nudge pressed JioOnePay's own 'Pay ₹149' with
store host 'jiomart' / 'reliancedigital'. JioOnePay is the store's own payment page."""
import sys, unittest
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent)); sys.path.insert(0, str(Path(__file__).resolve().parent / "automation"))
import tests_support  # noqa: F401,E402


class StoreHost(unittest.TestCase):
    def test_jio_pages_are_the_store_for_jiomart_and_reliance(self):
        from payment_systems.base_payment import _on_store
        for host in ("payments.jio.com", "jiopay.co.in", "www.jiomart.com"):
            self.assertTrue(_on_store("jiomart|jio", host), host)
        for host in ("payments.jio.com", "jiopay.co.in", "www.reliancedigital.in"):
            self.assertTrue(_on_store("reliancedigital|jio", host), host)

    def test_bank_and_other_gateways_are_not(self):
        from payment_systems.base_payment import _on_store
        for host in ("secureacs.m2pfintech.com", "api.payu.in", "ims.euronet3dsecure.com"):
            self.assertFalse(_on_store("reliancedigital|jio", host), host)
        self.assertTrue(_on_store("flipkart", "www.flipkart.com"))
        self.assertFalse(_on_store("flipkart", "api.payu.in"))

    def test_empty_host_rule_unchanged(self):
        from payment_systems.base_payment import _on_store
        self.assertTrue(_on_store("", "")); self.assertFalse(_on_store("flipkart", ""))


if __name__ == "__main__":
    unittest.main()
