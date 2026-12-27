"""H9 dashboard E2E finding F1 (P1, 27 Dec 2026): the payment watcher searched its 'store success page' words in the FULL
URL, query string included. A bank OTP page whose address carried '?ret=...orderConfirmation...' (the store's return
address) was taken as paid ('Payment received · order placed', row 'Confirmed (Bank paid)') before any OTP was typed.
Now only the host + path count, only on a store's own host; a bank / gateway host is never 'paid'. No browser."""
import sys
import unittest
from pathlib import Path
from unittest import mock

import tests_support  # noqa: F401

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE / "automation"))
import upi_watch  # noqa: E402

START = "https://www.flipkart.com/checkout/payments?token=abc"
OTP_TEXT = "Example Bank secure page. Enter the One Time Password (OTP) sent to your registered mobile number. Submit"


class BankPageIsNeverPaid(unittest.TestCase):
    def test_bank_otp_page_with_store_return_address_in_query(self):
        urls = [
            # the H9 shape: the bank's OTP page carries the store's order-confirmation return address
            "https://acs.bank.example/apple/otp.html?ret=https://secure8.store.apple.com/in/shop/checkout/orderConfirmation&amt=1",
            "https://acs.bank.example/otp?ret=%2Fin%2ForderConfirmation%3BorderCode%3DIN261219-1",
            "https://secureacs.m2pfintech.com/acs/otp?returnUrl=https://www.flipkart.com/orderresponse?reference_id=x",
            "https://netsafe.hdfcbank.com/ACSWeb/otp?MD=1&TermUrl=https://www.amazon.in/gp/buy/thankyou/handlers",
            "https://acs.bank.example/otp?next=https://www.jiomart.com/cart/order-status?success=true&order_id=JM6B18543401ECF970C8",
            "https://api.razorpay.com/v1/payments/x/authenticate?callback=order-success&status=payment-success",
        ]
        for url in urls:
            with self.subTest(url=url):
                self.assertEqual(upi_watch.classify(url, OTP_TEXT, False, START), ("waiting", ""))
                self.assertFalse(upi_watch.paid_page(url))
                self.assertIsNone(upi_watch.PAID_URL_RE.search(url))  # croma_payment's own check reads this too

    def test_gateway_or_bank_path_that_looks_like_success_is_not_paid(self):
        # a bank / gateway host is never 'paid', whatever its path or words say
        for url in ("https://payments.jio.com/JioOnePay/order-status?success=true&order_id=JM6B18543401ECF970C8",
                    "https://acs.bank.example/thank-you", "https://pay.juspay.in/payment-success",
                    "https://flipkart.com.evil.example/orderresponse", "https://notflipkart.com/thankyou"):
            with self.subTest(url=url):
                self.assertNotEqual(upi_watch.classify(url, "Payment successful. Order ID OD339434997336328100", False,
                                                       START)[0], "paid")

    def test_bank_page_showing_merchant_order_number_is_not_paid(self):
        # the bank page names the merchant's order number while it asks for the OTP: still not paid
        url = "https://acs.bank.example/amazon/acs.html?oid=408-3822832-3735668&amt=12999"
        self.assertEqual(upi_watch.classify(url, "Merchant: Amazon · Order 408-3822832-3735668 · " + OTP_TEXT, False,
                                            START), ("waiting", ""))

    def test_order_id_is_never_read_from_a_bank_url(self):
        driver = mock.MagicMock()
        driver.current_url = "https://acs.bank.example/otp?ret=/cart/order-status?success=true&order_id=JM6B18543401ECF970C8"
        driver.execute_script.return_value = False
        engine = mock.MagicMock(brand="JioMart")
        with mock.patch.object(upi_watch, "page_text", return_value=""), \
                mock.patch.object(upi_watch, "_order_before_payment", return_value=""), \
                mock.patch.object(upi_watch, "_latest_from_my_orders", return_value=""), \
                mock.patch.object(upi_watch.time, "sleep"):
            self.assertEqual(upi_watch._paid_order_id(engine, driver), "")


class StoreSuccessPagesStillPaid(unittest.TestCase):
    def test_marketplace_success_pages(self):
        cases = {
            "https://www.flipkart.com/orderresponse?reference_id=x": "",
            "https://www.amazon.in/gp/buy/thankyou/handlers/display.html?purchaseId=404-1": "",
            "https://www.croma.com/checkout/order-confirmation?orderId=x": "",
            "https://www.jiomart.com/checkout/order-success": "",
            # JioMart / Reliance gateway return (the explicit store rule; the order id is in the URL)
            "https://www.jiomart.com/cart/order-status?success=true&status=complete&order_id=JM6B18543401ECF970C8":
                "JM6B18543401ECF970C8",
            "https://www.reliancedigital.in/cart/order-status?status=complete&success=true&order_id=RD6B18543401ECF970":
                "RD6B18543401ECF970",
        }
        for url, oid in cases.items():
            with self.subTest(url=url):
                self.assertEqual(upi_watch.classify(url, "", False, START), ("paid", oid))
                self.assertTrue(upi_watch.paid_page(url))

    def test_brand_store_success_pages(self):
        samsung = "https://shop.samsung.com/in/orderConfirmation;orderCode=IN261219-10000123_7?viewEnd=true"
        self.assertEqual(upi_watch.classify(samsung, "Thank you. Your order has been received", False, START),
                         ("paid", "IN261219-10000123"))
        for url in ("https://secure8.store.apple.com/in/shop/checkout/thankyou",
                    "https://shop.vivo.com/in/order/payment-success?orderNo=V261212884865",
                    "https://www.mi.com/in/order/thankyou?order_id=5261227001000007",
                    "https://www.oppo.com/in/store/order-success"):
            with self.subTest(url=url):
                self.assertEqual(upi_watch.classify(url, "", False, START)[0], "paid")

    def test_failed_and_awaiting_pages_unchanged(self):
        self.assertEqual(upi_watch.classify("https://www.reliancedigital.in/cart/order-status?success=false", "", False,
                                            START)[0], "failed")
        awaiting = "https://shop.samsung.com/in/orderConfirmation;orderCode=IN261219-10000123_7;isPaymentAwaiting=true"
        self.assertEqual(upi_watch.classify(awaiting, "Your payment confirmation is still awaited.", False, START)[0],
                         "unpaid_order")

    def test_success_words_on_store_page_after_leaving_checkout(self):
        self.assertEqual(upi_watch.classify("https://www.croma.com/x", "Thank you for your order\nOrder ID SOA122367184807",
                                            False, START), ("paid", "SOA122367184807"))

    def test_test_replica_on_localhost_counts_as_the_store(self):
        # backend replica tests (test_card_otp_flow) serve the store's success page from 127.0.0.1
        self.assertEqual(upi_watch.classify("http://127.0.0.1:54321/orderresponse.html", "", False, START)[0], "paid")

    def test_every_ordering_store_host_is_known(self):
        import unified_automation as ua
        for store, domains in ua.STORE_DOMAINS.items():
            for domain in domains:
                with self.subTest(store=store):
                    self.assertTrue(upi_watch.store_host(f"www.{domain}"), domain)
                    self.assertTrue(upi_watch.store_host(domain), domain)


if __name__ == "__main__":
    unittest.main()
