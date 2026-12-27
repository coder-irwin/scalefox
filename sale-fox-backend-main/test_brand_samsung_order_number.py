"""24 Dec 2026: Samsung's order number for a run stopped at the payment hand-off (UPI QR / card bank page / net banking).

Evidence (saved, not guessed):
- Samsung's 'Scan QR & Pay' pop-up, the card bank page and the HDFC net-banking login show no Samsung order number
  (analysis/flows_2026-12-16/shots/pn_samsung_upi_11_qr_panel.png, pn_samsung_nb_13_qr_panel.png,
  analysis/payment_nav_1224/samsung_card/2_payment_interface.png); the address stays .../checkout/one?step=...PAYMENT.
- the payment-step pages saved 19 Dec 11:52-11:55 (analysis/brand_explore_2026-12-19/samsung/raw/p_upi.html ...) carry the
  checkout's code in the page's ad-pixel image addresses: conversion_id "IN261219-10000123";
- the order placed from that checkout showed "Order number: IN261219-10000123" on Samsung's order page at 12:54
  (analysis/dashboard_all_2026-12-19/samsung_6_after_qr_expiry.png), address
  /in/orderConfirmation;orderCode=IN261219-10000123_7;isPaymentAwaiting=true?viewEnd=true.
Offline only: a fake driver, and headless Chrome on the synthetic Samsung pages (tests_data/brand/samsung, made-up values)
served locally with the replica scripts of test_brand_samsung / test_brand_orders. No store is contacted, nothing is paid.
The order numbers, pixel ids and bank key below are made up in the shapes that were seen."""
import functools
import http.server
import os
import sys
import threading
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE)); sys.path.insert(0, str(HERE / "automation"))
import tests_support  # noqa: F401,E402
from brand_checkout.samsung import SamsungAdapter  # noqa: E402

# the shape of the pixel address seen on 19 Dec 11:55 (<img src="https://t.co/1/i/adsct?...">), its 'event' JSON
# URL-encoded once; 'contents' shortened to one model code; every id in it made up
PIXEL = ("https://t.co/1/i/adsct?bci=2&eci=4&event=%7B%22value%22%3Anull%2C%22currency%22%3A%22INR%22%2C%22contents%22"
         "%3A%5B%5B%7B%22modelCode%22%3A%22SM-TX128N%22%7D%5D%5D%2C%22conversion_id%22%3A%22{code}%22%7D"
         "&event_id=00000000-0000-4000-8000-000000000000&integration=advertiser"
         "&tw_document_href=https%3A%2F%2Fshop.samsung.com%2Fin%2Fcheckout%2Fone%3Fstep%3DCHECKOUT_STEP_PAYMENT"
         "&txn_id=tw-test0-0000&type=javascript")
CODE = "IN261219-10000123"
ORDER_PAGE = "https://shop.samsung.com/in/orderConfirmation;orderCode=IN261219-10000123_7;isPaymentAwaiting=true?viewEnd=true"
ORDER_PAGE_TEXT = ("Thank you.\nYour order has been received\nYour payment confirmation is still awaited. Your order will "
                   "be processed post realization of the payment.\nWe'll send confirmation and shipping updates to:\n"
                   "guest@example.invalid\nOrder number: IN261219-10000123\nNeed help with your order?")
PAYMENT_URL = "https://shop.samsung.com/in/checkout/one?step=CHECKOUT_STEP_PAYMENT"
HDFC_NB_URL = "https://merchant.now.hdfc.bank.in/epi-ui/?uniqueKey=PAYUSAMSUNG_testkey000000000_1000000000000"


class FakeDriver:
    def __init__(self, url=PAYMENT_URL, srcs=(), text=""):
        self.current_url, self.srcs, self.text = url, list(srcs), text

    def execute_script(self, script, *args):
        if "conversion_id" in script:
            return list(self.srcs)
        if "innerText" in script:
            return self.text
        return None


class SamsungOrderNumberReads(unittest.TestCase):
    def adapter(self, **kw):
        self.logs = []
        return SamsungAdapter(FakeDriver(**kw), log=lambda m, lvl="INFO": self.logs.append((lvl, m)))

    def test_the_checkout_code_is_read_from_the_pages_pixel_address(self):
        a = self.adapter(srcs=[PIXEL.format(code=CODE), PIXEL.format(code=CODE).replace("t.co/", "analytics.twitter.com/")])
        self.assertEqual(a.checkout_code(), CODE)

    def test_a_pixel_encoded_twice_is_read_too(self):
        from urllib.parse import quote
        self.assertEqual(self.adapter(srcs=[quote(PIXEL.format(code=CODE))]).checkout_code(), CODE)

    def test_no_pixel_or_another_shape_gives_no_code(self):
        self.assertEqual(self.adapter(srcs=[]).checkout_code(), "")
        self.assertEqual(self.adapter(srcs=[PIXEL.format(code="12345678")]).checkout_code(), "")

    def test_two_different_codes_on_one_page_give_none_and_say_so(self):
        a = self.adapter(srcs=[PIXEL.format(code="IN261219-10000456"), PIXEL.format(code=CODE)])
        self.assertEqual(a.checkout_code(), "")
        self.assertTrue(any("2 checkout codes" in m for _, m in self.logs), self.logs)

    def test_samsungs_order_page_address_and_words(self):
        self.assertEqual(SamsungAdapter._order_id_from(ORDER_PAGE, ""), CODE)            # ';orderCode=', no '_7'
        self.assertEqual(SamsungAdapter._order_id_from("", ORDER_PAGE_TEXT), CODE)
        self.assertEqual(SamsungAdapter._order_id_from(ORDER_PAGE, ORDER_PAGE_TEXT), CODE)

    def test_the_hand_off_pages_name_no_order(self):
        self.assertEqual(SamsungAdapter._order_id_from(PAYMENT_URL, "Scan QR & Pay\nThis QR code will expire 01 : 58"), "")
        self.assertEqual(SamsungAdapter._order_id_from(HDFC_NB_URL, ""), "")            # PayU's key is not the order

    def test_order_number_prefers_samsungs_page_then_the_code_and_never_a_bank_reference(self):
        a = self.adapter(url=ORDER_PAGE, text=ORDER_PAGE_TEXT)
        a.order_code = "IN261219-00000000"
        self.assertEqual(a.order_number(), CODE)                                         # Samsung's page wins
        bank = self.adapter(url=HDFC_NB_URL, text="Merchant Order No: 98765432101")
        bank.order_code = CODE
        self.assertEqual(bank.order_number(), CODE)
        self.assertEqual(self.adapter(url=HDFC_NB_URL, text="Order No: 98765432101").order_number(), "")


# --------------------------------------------------------------------------------------------------------------------
# headless Chrome on the synthetic pages
# --------------------------------------------------------------------------------------------------------------------
try:
    import test_brand_orders as tbo
    import test_brand_samsung as tbs
except Exception:  # noqa: BLE001
    tbo = tbs = None

# 24 Dec 2026 00:03 live: after 'Place Order' Samsung's pop-up shows the QR, its timer and logos - no order number - and
# the address stays on the payment step. The replica's order number in the address is switched off for that.
REPLICA_ORDER_CODE = "history.replaceState(null, '', location.pathname + location.search + '&orderCode=IN2612190001234');"
LIVE_QR_TEXT = "<p>Scan QR &amp; Pay</p><p>This QR code will expire 01 : 58</p><p>Samsung Pay  PhonePe  BHIM UPI</p>"
PIXEL_SHIM = """
(() => { if (!/checkout\\/one/.test(location.pathname) || !sessionStorage.getItem('pixel_code')) return;
  const i = new Image(1, 1); i.src = %r.replace('{code}', sessionStorage.getItem('pixel_code'));
  i.style.display = 'none'; document.body.append(i); })();
""" % PIXEL

if tbo is not None:
    class PixelHandler(tbo.OrderHandler):
        def do_GET(self):
            if self.path.partition("?")[0] == "/__shim.js":
                assert REPLICA_ORDER_CODE in tbs.SHIM
                shim = tbs.SHIM.replace(REPLICA_ORDER_CODE, "if (!sessionStorage.getItem('live_qr')) " + REPLICA_ORDER_CODE)
                body = (shim + tbo.EXTRA_SHIM + PIXEL_SHIM).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/javascript")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            super().do_GET()


@unittest.skipIf(os.environ.get("SKIP_BROWSER_TESTS") or tbo is None, "browser tests disabled")
class SamsungOrderNumberOnSavedPages(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(PixelHandler, directory=str(tbs.PAGES)))
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()
        cls.base = f"http://127.0.0.1:{cls.srv.server_address[1]}"
        from selenium import webdriver
        o = webdriver.ChromeOptions()
        for arg in ("--headless=new", "--window-size=1400,1000", "--host-resolver-rules=MAP * ~NOTFOUND , EXCLUDE 127.0.0.1"):
            o.add_argument(arg)
        cls.d = webdriver.Chrome(options=o)
        tbo.review_guard.install(cls.d)

    @classmethod
    def tearDownClass(cls):
        cls.d.quit()
        cls.srv.shutdown()

    setUp = tbo.SamsungOrdersOnSavedPages.__dict__["setUp"] if tbo else None
    tearDown = tbo.SamsungOrdersOnSavedPages.__dict__["tearDown"] if tbo else None
    run_order = tbo.SamsungOrdersOnSavedPages.__dict__["run_order"] if tbo else None
    ADDRESS = tbo.SamsungOrdersOnSavedPages.ADDRESS if tbo else None

    def js(self, s):
        return self.d.execute_script(s)

    def live_like(self, code=CODE):
        self.d.get(self.base + "/cart_one_item.html")
        self.js(f"sessionStorage.setItem('live_qr', '1'); sessionStorage.setItem('qr_text', '{LIVE_QR_TEXT}');"
                + (f"sessionStorage.setItem('pixel_code', '{code}');" if code else ""))

    def adapter(self):
        return SamsungAdapter(self.d, log=lambda m, lvl="INFO": None, request={"wait_s": 2, "allow_any_host": True})

    def test_upi_qr_without_an_order_number_records_the_checkout_code_on_the_row(self):
        # the 24 Dec 00:03 run: QR on screen, no order number anywhere on it, then Stop -> the row had no order_id
        self.live_like()
        engine, _ = self.run_order(auto_approve_pay=True)
        self.assertEqual(self.js("return window.__placed"), 1, engine.state["logs"][-6:])
        self.assertIn("CHECKOUT_STEP_PAYMENT", self.d.current_url)
        self.assertNotIn("orderCode", self.d.current_url)                    # as live: the address names no order
        self.assertEqual(engine.state["status"], "awaiting_upi_qr", engine.state["logs"][-6:])
        self.assertEqual(engine.state["upi"]["order_id"], CODE)
        row = tbo.rows()[-1]
        self.assertEqual((row["status"], row["order_id"]), ("Awaiting UPI payment", CODE), row)
        self.assertTrue(any("checkout's code " + CODE in line for line in engine.state["logs"]), engine.state["logs"][-8:])

    def test_upi_without_the_pixel_records_no_number_rather_than_a_guess(self):
        self.live_like(code="")
        engine, _ = self.run_order(auto_approve_pay=True)
        self.assertEqual(self.js("return window.__placed"), 1, engine.state["logs"][-6:])
        self.assertEqual(engine.state["status"], "awaiting_upi_qr", engine.state["logs"][-6:])
        self.assertEqual(engine.state["upi"].get("order_id") or "", "")
        self.assertEqual(tbo.rows()[-1]["order_id"], "")

    def test_card_and_net_banking_payment_step_keeps_the_code_for_the_hand_off(self):
        # Samsung's final_review (read for the total on every method) keeps the code; on the bank's page order_number()
        # still answers it (the bank's own references are never read as Samsung's order)
        for panel in ("cards", "netbanking"):
            self.live_like()
            self.d.get(self.base + "/in/checkout/one?step=CHECKOUT_STEP_PAYMENT")
            a = self.adapter()
            self.assertTrue(a.select_payment(panel).ok, panel)
            r = a.final_review()
            self.assertEqual((r.data["order_code"], a.order_code), (CODE, CODE), panel)
            self.d.get(self.base + "/bank_otp.html")
            self.assertEqual(a.order_number(), CODE, panel)
            self.assertIsNone(self.js("return window.__placed || null"))          # reading pressed nothing


if __name__ == "__main__":
    unittest.main()
