"""27 Dec 2026 (Phase B): Mi adds a missing delivery address through mi.com's 'Add new address' form on the checkout,
then selects it and checks the checkout shows it (PIN + name) - proven ONLY on the synthetic replica
tests_data/brand/xiaomi/add_address_checkout.html (hand-written; made-up values and messages; its script is a REPLICA of
the form's behaviour). Headless Chrome on ports 6400-6449, every outside address blocked; 'Pay now' is never pressed.

What each test proves:
- add_then_select: Name / Phone number / Pin-code typed, the PIN suggestion picked (Town/City + State from mi.com),
  Address (house + area), Landmark and Email Address typed, Save adds the card, the card is selected and shown;
- the Email Address mi.com requires comes from the address / request / contact files; with none the run stops before
  the form is even opened;
- validation error / PIN not served / address book full: mi.com's own words, the form closed with its X, nothing saved,
  STORE_REFUSED;
- a name over Mi's 30-character limit is refused before typing;
- the same address in other words is SELECTED, the form is never opened;
- the order pipeline (Test only) fills the form but never saves it (27 Dec 2026, review R4-F14)."""
import json
import os
import sys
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
from brand_checkout.base import FAILED, FINAL_STEP, OK, STORE_REFUSED  # noqa: E402
from brand_checkout.xiaomi import XiaomiAdapter  # noqa: E402

PAGES = HERE / "tests_data" / "brand" / "xiaomi"
PAGE = "/add_address_checkout.html"
ADDRESS = {"label": "Test office", "name": "Test Person", "mobile": "9000000001", "house": "Flat 1, Test Building",
           "area": "Test Road", "landmark": "Near Test Park", "city": "Testpur", "state": "Delhi", "pincode": "110001",
           "email": "buyer01@example.com"}
PAY_NOW_JS = r"""document.addEventListener('click', ev => {
  if (!ev.target.closest('button.checkout-footer__submit--pc')) return;
  sessionStorage.setItem('paid', String(+(sessionStorage.getItem('paid') || 0) + 1));
}, true);"""


@unittest.skipIf(os.environ.get("SKIP_BROWSER_TESTS"), "browser tests disabled")
class XiaomiAddAddressReplica(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.srv, cls.base, cls.port = sup.serve(sup.QuietHandler, PAGES)
        cls.d, cls.ports = sup.chrome()
        review_guard.install(cls.d)

    @classmethod
    def tearDownClass(cls):
        cls.d.quit()
        cls.srv.shutdown()
        sup.release(cls.port, *cls.ports)

    def setUp(self):
        self.d.get(self.base + PAGE)
        self.d.execute_script("sessionStorage.clear()")

    def adapter(self, **switches):
        for k, v in switches.items():
            self.d.execute_script("sessionStorage.setItem(arguments[0], arguments[1])", k, v)
        self.d.get(self.base + PAGE)
        self.d.execute_script(PAY_NOW_JS)
        a = XiaomiAdapter(self.d, lambda m, lvl="INFO": None, {"account": 1})
        a.wait_s = 3.0
        return a

    def ss(self, k):
        return self.d.execute_script("return sessionStorage.getItem(arguments[0])", k)

    def cards(self, a):
        return [(c["name"], c["text"], c["selected"]) for c in a.read_addresses()]

    def test_missing_address_is_added_then_selected_and_shown(self):
        a = self.adapter()
        r = a.select_address(ADDRESS)
        self.assertEqual(r.state, OK, r.as_dict())
        self.assertTrue(r.data["added"])
        self.assertEqual(self.cards(a), [("Other Person", "House 9, Other Lane, Otherpur 110075 OTHERPUR DELHI", False),
                                         ("Test Person", "Flat 1, Test Building, Test Road 110001 TESTPUR DELHI", True)])
        self.assertEqual((self.ss("modal_opened"), self.ss("pin_picked"), self.ss("saved")), ("1", "1", "1"))
        f = a.final_review()
        self.assertEqual(f.state, FINAL_STEP, f.as_dict())
        self.assertEqual(f.data["address"]["name"], "Test Person")
        self.assertIsNone(self.ss("paid"))                       # 'Pay now' never pressed

    def test_store_selects_the_new_card_itself(self):
        a = self.adapter(new_selected="1")
        r = a.select_address(ADDRESS)
        self.assertEqual(r.state, OK, r.as_dict())
        self.assertEqual([c[2] for c in self.cards(a)], [False, True])

    def test_no_email_stops_before_opening_the_form(self):
        a = self.adapter()
        r = a.select_address({k: v for k, v in ADDRESS.items() if k != "email"})
        self.assertEqual(r.state, FAILED, r.as_dict())
        self.assertIn("needs an Email Address", r.detail)
        self.assertIn("not saved on this Mi account", r.detail)
        self.assertIsNone(self.ss("modal_opened"))

    def test_email_from_the_request_is_used(self):
        a = self.adapter()
        a.req["contact_email"] = "buyer02@example.com"
        r = a.select_address({k: v for k, v in ADDRESS.items() if k != "email"})
        self.assertEqual(r.state, OK, r.as_dict())

    def test_validation_error_shows_mis_words_and_stops(self):
        a = self.adapter()
        r = a.select_address({**ADDRESS, "mobile": "5000000001"})
        self.assertEqual(r.state, STORE_REFUSED, r.as_dict())
        self.assertIn("Test store: enter a 10-digit number", r.store_words)
        self.assertEqual((self.ss("saved"), self.ss("closed")), (None, "1"))
        self.assertEqual(len(self.cards(a)), 1)

    def test_pin_not_served_is_reported(self):
        a = self.adapter()
        r = a.select_address({**ADDRESS, "pincode": "999999"})
        self.assertEqual(r.state, STORE_REFUSED, r.as_dict())
        self.assertIn("does not deliver to this PIN", r.detail)
        self.assertIn("999999", r.detail)
        self.assertEqual((self.ss("saved"), self.ss("closed")), (None, "1"))

    def test_address_book_full_is_a_clear_message(self):
        a = self.adapter(book_full="1")
        r = a.select_address(ADDRESS)
        self.assertEqual(r.state, STORE_REFUSED, r.as_dict())
        self.assertIn("address book is full", r.detail)
        self.assertIn("at most 10 addresses", r.store_words)
        self.assertIsNone(self.ss("saved"))

    def test_name_over_mis_limit_is_refused_before_typing(self):
        a = self.adapter()
        r = a.select_address({**ADDRESS, "name": "Testperson Withaverylongname Formtest"})
        self.assertEqual(r.state, FAILED, r.as_dict())
        self.assertIn("at most 30", r.detail)
        self.assertIsNone(self.ss("modal_opened"))

    def test_same_address_in_other_words_is_selected_not_added(self):
        a = self.adapter()
        self.d.execute_script(r"""const c = document.querySelector('.user-address__card--checkout');
            c.querySelector('.user-address__card-title').textContent = 'Test Person';
            c.querySelector('.user-address__card-content--wrapper').textContent = 'Flat No 1, Test Bldg 110001 TESTPUR DELHI';
            c.classList.remove('user-address__card--selected'); c.querySelector('[role=radio]').setAttribute('aria-checked', 'false');""")
        r = a.select_address(ADDRESS)
        self.assertEqual(r.state, OK, r.as_dict())
        self.assertFalse(r.data["added"])
        self.assertIsNone(self.ss("modal_opened"))
        self.assertEqual([c[2] for c in self.cards(a)], [True])

    def test_pipeline_test_only_never_adds_the_address_and_says_so(self):
        # 27 Dec 2026 (review R4-F14, fixer FC): this test used to assert the OLD behaviour - a Test-only run SAVED the
        # new address on the real store account (saved == "1", row 'Rehearsed'). A Test-only run must never change the
        # store account: the form is filled, closed without 'Save', and the 'Rehearsed (Test only)' row says so.
        tbo.fresh_log()
        engine = tbo.new_engine("Xiaomi")
        engine.launch_browser = lambda account, url=None: self.d

        def fake_checkout(adapter, url, address=None, between=None, **kw):
            self.d.get(self.base + PAGE)
            self.d.execute_script(PAY_NOW_JS)
            adapter.wait_s = 3.0
            steps = []
            for make in (adapter.sign_in_check, lambda: adapter.select_address(address or {}),
                         adapter.read_payment_methods, adapter.final_review):
                r = make()
                steps.append(r.as_dict())
                if not r.ok:
                    break
            last = steps[-1]
            return {"state": last["state"], "stopped_at": last["step"], "detail": last["detail"],
                    "store_words": last["store_words"], "steps": steps}
        req = tbo.make_req(product_name="Test Phone X Alpha Blue 6 GB + 128 GB", product_url="https://www.mi.com/in/product/test-phone-x/",
                           delivery_address=ADDRESS, rehearsal=True, _adapter_options={"wait_s": 3})
        self.assertTrue(ua.begin_run(engine, req))
        with mock.patch.object(brand_orders.base, "run_checkout", side_effect=fake_checkout):
            fn, args = ua.pipeline_call(engine, "xiaomi", req)
            t = threading.Thread(target=fn, args=args, daemon=True)
            t.start()
            t.join(120)
        row = tbo.rows()[-1]
        # an expected stop of the test (coordinator, 27 Dec 2026): the row says Rehearsed (Test only), never Failed
        self.assertEqual((row["status"], row["status_title"]), ("Rehearsed", "Rehearsed (Test only)"),
                         (row, engine.state["logs"][-6:]))
        self.assertIn("Test only (rehearsal finished before saving)", row["details"])
        self.assertIn("nothing was added to the store account", row["details"])
        self.assertEqual((self.ss("modal_opened"), self.ss("saved")), ("1", None))
        self.assertIsNone(self.ss("paid"))
        self.assertNotIn("added on the account now", json.dumps(engine.state["logs"]))


if __name__ == "__main__":
    unittest.main()
