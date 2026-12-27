"""27 Dec 2026 (Phase B): card typing on the vivo / OPPO / Mi payment pages with the card's SAVED CVV, a PRE-TICKED
'save card' box inside the card form unticked before paying (owner rule: decline save-card), and the unpaid store order
signal for the Orders row when the payment fails after the store's final button created the order:
engine.run_context['unpaid_store_order'] = {'order_id': ..., 'store': 'vivo' | 'oppo' | 'xiaomi'}.

Proven ONLY on synthetic replicas (hand-written, made-up values; the card is the public Visa test number):
- tests_data/brand/oppo/save_card_payment_page.html: OPPO's payment page replica + a pre-ticked 'save card' checkbox under
  the card boxes (payment_replica.js REPLICA behaviour; 'card_declined' = the bank declines);
- tests_data/brand/xiaomi/save_card_juspay_frame.html: Mi's Juspay frame replica + a pre-ticked role=checkbox save switch
  ('save_stuck' = the switch ignores clicks);
- tests_data/brand/vivo/confirm_signed_in.html + global/cashier.html + paytm_card.html (existing vivo replicas).
The store's final button is pressed only on these replica pages (after the approval gate, auto-approved here); nothing
leaves 127.0.0.1 (Chrome blocks every other host). Headless Chrome on ports 6400-6449.

What each test proves:
- OPPO / Mi: number, expiry, (name) and the SAVED CVV typed (no CVV given for the buy), the pre-ticked save box is
  unticked before the pay button (its state at the press is recorded by the replica), then the bank OTP hand-off
  (awaiting_bank); no unpaid signal on that path;
- OPPO card declined at the bank: the run fails, the boxes are emptied, unpaid_store_order carries OPPO's order number;
- Mi save switch that cannot be unticked: the pay button is NEVER pressed, the run fails, unpaid_store_order is set;
- vivo: the saved CVV is typed into Paytm's boxes; a 'Place order' that opens no payment page sets unpaid_store_order
  with an empty order number; vivo's account-limit refusal (no order created) does NOT set it; Test only never sets it."""
import json
import os
import shutil
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE)); sys.path.insert(0, str(HERE / "automation"))
import tests_support  # noqa: F401,E402
import test_brand_orders as tbo  # noqa: E402
import test_brand_add_address_support as sup  # noqa: E402
import review_guard  # noqa: E402
import unified_automation as ua  # noqa: E402
from brand_checkout import orders as brand_orders  # noqa: E402
from brand_checkout.oppo import OppoAdapter  # noqa: E402
from brand_checkout.vivo import VivoAdapter  # noqa: E402
from payment_systems import brand_pay_pages as bpp  # noqa: E402
from payment_systems.brand_payment import BrandPaymentSystem  # noqa: E402

BRAND = HERE / "tests_data" / "brand"
CARD = {"label": "Owner Visa", "name": "TEST PERSON", "number": "4111111111111111", "expiry": "12/2030", "cvv": "321",
        "last4": "1111"}   # the public Visa test number; the CVV is SAVED with the card (Phase B), none given per buy


# the Orders row of a failed payment after the store created the order: 'Failed', or the order-window helper's
# 'Unpaid on store' once it reads run_context['unpaid_store_order'] (built in parallel, 27 Dec 2026)
UNPAID_ROW = ("Failed", "Unpaid on store")


def fake_checkout_for(case, url, steps_of, before=None):
    """base.run_checkout replaced by opening the replica checkout page; the signed-in adapter steps are real."""
    def fake(adapter, product_url, address=None, between=None, **kw):
        case.d.get(url)
        if before:
            case.d.execute_script(before)
        steps = []
        for make in steps_of(adapter, address or {}):
            r = make()
            steps.append(r.as_dict())
            if not r.ok:
                break
        last = steps[-1]
        return {"state": last["state"], "stopped_at": last["step"], "detail": last["detail"],
                "store_words": last["store_words"], "steps": steps}
    return fake


def run(case, store, brand, req_kw, fake):
    tbo.fresh_log()
    engine = tbo.new_engine(brand)
    engine.imported_cards = [dict(CARD)]
    engine.launch_browser = lambda account, url=None: case.d
    req = tbo.make_req(**req_kw)
    case.assertTrue(ua.begin_run(engine, req))
    with mock.patch.object(brand_orders.base, "run_checkout", side_effect=fake):
        fn, args = ua.pipeline_call(engine, store, req)
        t = threading.Thread(target=fn, args=args, daemon=True)
        t.start()
        t.join(150)
    return engine


class BrowserCase(unittest.TestCase):
    ROOT = None
    HANDLER = sup.QuietHandler

    @classmethod
    def setUpClass(cls):
        cls.srv, cls.base, cls.port = sup.serve(cls.HANDLER, cls.ROOT)
        cls.d, cls.ports = sup.chrome()
        review_guard.install(cls.d)

    @classmethod
    def tearDownClass(cls):
        cls.d.quit()
        cls.srv.shutdown()
        sup.release(cls.port, *cls.ports)

    def tearDown(self):
        self.d.switch_to.default_content()
        handles = self.d.window_handles
        for h in handles[1:]:
            self.d.switch_to.window(h)
            self.d.close()
        self.d.switch_to.window(handles[0])

    def ss(self, k):
        self.d.switch_to.default_content()
        return self.d.execute_script("return sessionStorage.getItem(arguments[0])", k)

    def typed(self):
        return json.loads(self.ss("typed") or "[]")


# ----------------------------------------------------------------------------------------------------------------------
# OPPO
# ----------------------------------------------------------------------------------------------------------------------
OPPO_ADDRESS = {"label": "Test office", "name": "Test Person", "mobile": "9000000010", "house": "Floor 2, Block T-1, Test Village",
                "area": "Testpur Road, Testnagar", "city": "New Delhi", "state": "Delhi", "pincode": "110001"}
OPPO_PLACE_ORDER_JS = r"""document.addEventListener('click', ev => {
  if (!ev.target.closest('.footer-bar button')) return;
  sessionStorage.setItem('placed', String(+(sessionStorage.getItem('placed') || 0) + 1));
  setTimeout(() => { location.href = '/in/payment?ref=replica'; }, 150);
}, true);"""


class OppoHandler(sup.QuietHandler):
    def translate_path(self, path):
        from urllib.parse import parse_qs, urlparse
        u = urlparse(path)
        if u.path.endswith("/store/checkout/onepage"):
            return str(BRAND / "oppo" / (parse_qs(u.query).get("f", ["missing"])[0] + ".html"))
        if u.path == "/in/payment":
            return str(BRAND / "oppo" / "save_card_payment_page.html")
        return super().translate_path(path)


@unittest.skipIf(os.environ.get("SKIP_BROWSER_TESTS"), "browser tests disabled")
class OppoCardOnPaymentPage(BrowserCase):
    ROOT = BRAND / "oppo"
    HANDLER = OppoHandler

    def setUp(self):
        self.d.get(self.base + "/in/store/checkout/onepage?f=checkout_signed_in")
        self.d.execute_script("sessionStorage.clear()")
        self.patches = [mock.patch.object(OppoAdapter, "wait_s", 3.0), mock.patch.object(bpp.PaymentPage, "wait_s", 6.0)]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in self.patches:
            p.stop()
        super().tearDown()

    def run_card(self, **kw):
        fake = fake_checkout_for(self, self.base + "/in/store/checkout/onepage?f=checkout_signed_in",
                                 lambda a, addr: (a.sign_in_check, lambda: a.select_address(addr), a.final_review),
                                 OPPO_PLACE_ORDER_JS)
        return run(self, "oppo", "Oppo", dict(product_name="Test Phone X Alpha Blue 6+256 GB",
                                               product_url="https://www.oppo.com/in/product/test-phone-x",
                                               delivery_address=OPPO_ADDRESS, payment_method="cards", **kw), fake)

    def test_saved_cvv_typed_and_pre_ticked_save_card_box_unticked_then_bank_otp(self):
        engine = self.run_card(auto_approve_pay=True)
        self.assertEqual(engine.state["status"], "awaiting_bank", engine.state["logs"][-8:])
        self.assertEqual((self.ss("placed"), self.ss("pay"), self.ss("untrusted")), ("1", "CARD", None))
        self.assertEqual(self.ss("save_card_at_pay"), "false")              # unticked BEFORE 'Pay now'
        typed = dict(self.typed())
        self.assertEqual(typed[" CVV/CVC (3-4 digits)"], "321")             # the card's saved CVV
        self.assertEqual(typed[" Card Number"].replace(" ", ""), "4111111111111111")
        logs = json.dumps(engine.state["logs"])
        self.assertIn("Unticked OPPO's pre-ticked 'Save card details for future payments (test)'", logs)
        self.assertIn("the card's saved CVV", logs)
        self.assertNotIn("4111111111111111", logs)
        self.assertNotRegex(logs, r"(?<!\d)321(?!\d)")
        self.assertNotIn("unpaid_store_order", engine.run_context)          # handed to the bank OTP, not failed

    def test_card_declined_sets_the_unpaid_store_order_with_oppos_order_number(self):
        self.d.execute_script("sessionStorage.setItem('card_declined', '1')")
        engine = self.run_card(auto_approve_pay=True)
        row = tbo.rows()[-1]
        self.assertIn(row["status"], UNPAID_ROW, row)
        self.assertIn("exists unpaid", row["details"])
        self.assertEqual(engine.run_context.get("unpaid_store_order"), {"order_id": "TEST000123", "store": "oppo"})

    def test_test_only_never_types_and_never_sets_the_signal(self):
        engine = self.run_card(rehearsal=True)
        self.assertIsNone(self.ss("placed"))
        self.assertEqual(self.typed(), [])
        self.assertEqual(tbo.rows()[-1]["status"], "Rehearsed")
        self.assertNotIn("unpaid_store_order", engine.run_context)


# ----------------------------------------------------------------------------------------------------------------------
# Mi (Juspay frame)
# ----------------------------------------------------------------------------------------------------------------------
MI_ADDRESS = {"label": "Test office", "name": "Test Person", "mobile": "9000000001", "house": "1 Test Street",
              "area": "Testpur", "city": "Testpur", "state": "Delhi", "pincode": "110001"}
MI_PAY_NOW_JS = r"""document.addEventListener('click', ev => {
  if (!ev.target.closest('button.checkout-footer__submit--pc')) return;
  sessionStorage.setItem('paid', String(+(sessionStorage.getItem('paid') || 0) + 1));
  setTimeout(() => { location.href = '/in/buy/payment.html?id=1234500000000001&bank=juspay_in'; }, 150);
}, true);"""


@unittest.skipIf(os.environ.get("SKIP_BROWSER_TESTS"), "browser tests disabled")
class MiCardInJuspayFrame(BrowserCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()        # under TMPDIR (outside the repository)
        root = Path(cls.tmp.name)
        (root / "in" / "buy").mkdir(parents=True)
        for src, dst in (("checkout_signed_in.html", "checkout_signed_in.html"), ("in/buy/payment.html", "in/buy/payment.html"),
                         ("save_card_juspay_frame.html", "juspay_frame.html"), ("bank_otp.html", "bank_otp.html")):
            shutil.copy(BRAND / "xiaomi" / src, root / dst)
        cls.ROOT = root
        super().setUpClass()

    @classmethod
    def tearDownClass(cls):
        super().tearDownClass()
        cls.tmp.cleanup()

    def setUp(self):
        self.d.get(self.base + "/checkout_signed_in.html")
        self.d.execute_script("sessionStorage.clear()")
        self.p = mock.patch.object(bpp.PaymentPage, "wait_s", 8.0)
        self.p.start()

    def tearDown(self):
        self.p.stop()
        super().tearDown()

    def run_card(self, **kw):
        def steps(a, addr):
            a.wait_s = 3.0
            return (a.sign_in_check, lambda: a.select_address(addr), a.read_payment_methods, a.final_review)
        fake = fake_checkout_for(self, self.base + "/checkout_signed_in.html", steps, MI_PAY_NOW_JS)
        return run(self, "xiaomi", "Xiaomi", dict(product_name="Test Phone X Alpha Blue 6 GB + 128 GB",
                                                   product_url="https://www.mi.com/in/product/test-phone-x/",
                                                   delivery_address=MI_ADDRESS, payment_method="cards",
                                                   _adapter_options={"wait_s": 3}, **kw), fake)

    def test_saved_cvv_typed_and_pre_ticked_save_switch_unticked_then_bank_otp(self):
        engine = self.run_card(auto_approve_pay=True)
        self.assertEqual(engine.state["status"], "awaiting_bank", engine.state["logs"][-8:])
        self.assertEqual((self.ss("paid"), self.ss("card_proceed"), self.ss("untrusted")), ("1", "1", None))
        self.assertEqual(self.ss("save_card_at_pay"), "false")
        typed = dict(self.typed())
        self.assertEqual(typed["CVV"], "321")
        self.assertIn("Save this card for faster checkout", json.dumps(engine.state["logs"]))
        self.assertNotIn("unpaid_store_order", engine.run_context)

    def test_save_switch_that_stays_ticked_stops_before_paying_and_flags_the_unpaid_order(self):
        self.d.execute_script("sessionStorage.setItem('save_stuck', '1')")
        engine = self.run_card(auto_approve_pay=True)
        row = tbo.rows()[-1]
        self.assertIn(row["status"], UNPAID_ROW, row)
        self.assertIsNone(self.ss("card_proceed"))                           # 'Proceed to Pay' never pressed
        self.assertIn("keeps its", row["details"])
        self.assertIn("exists unpaid", row["details"])
        self.assertEqual(engine.run_context.get("unpaid_store_order"), {"order_id": "1234500000000001", "store": "xiaomi"})
        self.assertNotIn("4111111111111111", json.dumps(engine.state["logs"]) + json.dumps(row))


# ----------------------------------------------------------------------------------------------------------------------
# vivo (Paytm window on vivo's cashier)
# ----------------------------------------------------------------------------------------------------------------------
VIVO_ADDRESS = {"label": "Test office", "name": "Test Person", "mobile": "9000000051", "house": "Flat 1, Test Building",
                "area": "Test Road, Testpur", "city": "New Delhi", "state": "Delhi", "pincode": "110001"}


@unittest.skipIf(os.environ.get("SKIP_BROWSER_TESTS"), "browser tests disabled")
class VivoCardAndUnpaidSignal(BrowserCase):
    ROOT = BRAND / "vivo"

    def setUp(self):
        self.d.get(self.base + "/confirm_signed_in.html")
        self.d.execute_script("sessionStorage.clear()")
        self.patches = [mock.patch.object(VivoAdapter, "confirm_path", "/confirm_signed_in.html"),
                        mock.patch.object(VivoAdapter, "wait_s", 2.0),
                        mock.patch.object(BrandPaymentSystem, "PAYMENT_PAGE_WAIT", 4)]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in self.patches:
            p.stop()
        super().tearDown()

    def run_vivo(self, extra_js="", **kw):
        fake = fake_checkout_for(self, self.base + "/confirm_signed_in.html",
                                 lambda a, addr: (lambda: a.select_address(addr), a.read_payment_methods, a.final_review),
                                 tbo.VIVO_PLACE_ORDER_JS + extra_js)
        return run(self, "vivo", "Vivo", dict(product_name="vivo Test Phone X 5G 4GB+64GB Alpha Blue",
                                               product_url="https://shop.vivo.com/in/product/10001",
                                               delivery_address=VIVO_ADDRESS, _adapter_options={"wait_s": 2}, **kw), fake)

    def test_saved_cvv_typed_into_paytms_boxes(self):
        engine = self.run_vivo(payment_method="cards", auto_approve_pay=True)
        self.assertEqual(engine.state["status"], "awaiting_bank", engine.state["logs"][-8:])
        typed = dict(self.typed())
        self.assertEqual(typed["cvv"], "321")
        self.assertEqual(self.ss("save_card_at_pay"), "false")
        self.assertNotIn("unpaid_store_order", engine.run_context)

    def test_place_order_without_a_payment_page_flags_the_unpaid_order(self):
        engine = self.run_vivo(extra_js="window.__stay = true;", auto_approve_pay=True)
        row = tbo.rows()[-1]
        self.assertIn(row["status"], UNPAID_ROW, row)
        self.assertIn("payment page did not open", row["details"])
        self.assertEqual(engine.run_context.get("unpaid_store_order"), {"order_id": "", "store": "vivo"})

    def test_account_limit_refusal_is_not_an_unpaid_order(self):
        limit_js = r"""window.__stay = true; document.addEventListener('click', ev => { if (!ev.target.closest('.btn-buy')) return;
          setTimeout(() => { const w = document.createElement('div'); w.className = 'el-dialog__wrapper';
          w.innerText = 'Test store: maximum order limit reached on this account.'; document.body.appendChild(w); }, 100); }, true);"""
        engine = self.run_vivo(extra_js=limit_js, auto_approve_pay=True)
        row = tbo.rows()[-1]
        self.assertIn("refused at 'place_order'", row["details"], row)
        self.assertNotIn("unpaid_store_order", engine.run_context)


if __name__ == "__main__":
    unittest.main()
