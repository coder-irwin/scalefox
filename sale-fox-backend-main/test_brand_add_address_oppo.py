"""27 Dec 2026 (Phase B): OPPO adds a missing delivery address through its own address form on the checkout (the inline
'Add new address' form when the account has none, or the form '+ New address' opens), then chooses it and checks the
checkout shows it (PIN + name) - proven ONLY on the synthetic replicas tests_data/brand/oppo/add_address_checkout_saved.html
and add_address_checkout_empty.html (hand-written; made-up values and messages) with add_address_replica.js (REPLICA
behaviour). Headless Chrome on ports 6400-6449, every outside address blocked; 'Place order' is never pressed.

What each test proves:
- '+ New address' panel: name / mobile / line 1 (house) / line 2 (area + landmark) / PIN typed, City / State left to OPPO's
  PIN lookup, 'Set as default' never ticked, Save adds the card, the card is chosen and the checkout shows it;
- inline form on an account with no address: the same, the saved list replaces the form;
- validation error / PIN not served / address book full: OPPO's own words, the panel closed, nothing saved,
  STORE_REFUSED (the run stops cleanly before payment);
- the same address in other words is CHOSEN, the form is never opened;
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
from brand_checkout.base import FINAL_STEP, OK, STORE_REFUSED  # noqa: E402
from brand_checkout.oppo import OppoAdapter  # noqa: E402

PAGES = HERE / "tests_data" / "brand" / "oppo"
ADDRESS = {"label": "Test office", "name": "Test Person", "mobile": "9000000010", "house": "Floor 2, Block T-1, Test Village",
           "area": "Testpur Road, Testnagar", "landmark": "Near Test Gate", "city": "New Delhi", "state": "Delhi",
           "pincode": "110001"}
PLACE_ORDER_JS = r"""document.addEventListener('click', ev => {
  if (!ev.target.closest('.footer-bar button')) return;
  sessionStorage.setItem('placed', String(+(sessionStorage.getItem('placed') || 0) + 1));
}, true);"""


class Handler(sup.QuietHandler):
    def translate_path(self, path):
        from urllib.parse import parse_qs, urlparse
        u = urlparse(path)
        if u.path.endswith("/store/checkout/onepage"):
            return str(PAGES / (parse_qs(u.query).get("f", ["missing"])[0] + ".html"))
        return super().translate_path(path)


@unittest.skipIf(os.environ.get("SKIP_BROWSER_TESTS"), "browser tests disabled")
class OppoAddAddressReplica(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.srv, cls.base, cls.port = sup.serve(Handler, PAGES)
        cls.d, cls.ports = sup.chrome()
        review_guard.install(cls.d)

    @classmethod
    def tearDownClass(cls):
        cls.d.quit()
        cls.srv.shutdown()
        sup.release(cls.port, *cls.ports)

    def setUp(self):
        self.p = mock.patch.object(OppoAdapter, "wait_s", 3.0)
        self.p.start()
        self.d.get(self.base + "/in/store/checkout/onepage?f=add_address_checkout_saved")
        self.d.execute_script("sessionStorage.clear()")

    def tearDown(self):
        self.p.stop()

    def url(self, page):
        return f"{self.base}/in/store/checkout/onepage?f={page}"

    def adapter(self, page="add_address_checkout_saved", **switches):
        for k, v in switches.items():
            self.d.execute_script("sessionStorage.setItem(arguments[0], arguments[1])", k, v)
        self.d.get(self.url(page))
        self.d.execute_script(PLACE_ORDER_JS)
        return OppoAdapter(self.d, lambda m, lvl="INFO": None, {"account": 1, "quantity": 1})

    def ss(self, k):
        return self.d.execute_script("return sessionStorage.getItem(arguments[0])", k)

    def cards(self, a):
        return [(i["name"], i["location"], i["active"]) for i in a.checkout().get("addresses") or []]

    NEW = ("Test Person", "Testpur Road, Testnagar, Near Test Gate, Floor 2, Block T-1, Test Village, Central, Delhi, 110001")

    def test_new_address_panel_adds_chooses_and_shows_it(self):
        a = self.adapter()
        r = a.select_address(ADDRESS)
        self.assertEqual(r.state, OK, r.as_dict())
        self.assertTrue(r.data["added"])
        self.assertEqual(self.cards(a), [("Other Person", "Other Lane, House 9, Otherpur, Delhi, 110075", False),
                                         self.NEW + (True,)])
        self.assertEqual((self.ss("panel_opened"), self.ss("saved"), self.ss("default_ticked")), ("1", "1", None))
        f = a.final_review()
        self.assertEqual(f.state, FINAL_STEP, f.as_dict())
        self.assertTrue(f.data["address"].endswith("110001"))
        self.assertIsNone(self.ss("placed"))

    def test_inline_form_on_an_account_with_no_address(self):
        a = self.adapter("add_address_checkout_empty")
        self.assertEqual(a.sign_in_check().state, OK)
        r = a.select_address(ADDRESS)
        self.assertEqual(r.state, OK, r.as_dict())
        self.assertEqual(self.cards(a), [self.NEW + (True,)])
        self.assertEqual((self.ss("panel_opened"), self.ss("saved")), (None, "1"))
        self.assertEqual(a.final_review().state, FINAL_STEP)

    def test_validation_error_shows_oppos_words_and_stops(self):
        a = self.adapter()
        r = a.select_address({**ADDRESS, "mobile": "5000000010"})
        self.assertEqual(r.state, STORE_REFUSED, r.as_dict())
        self.assertIn("Test store: enter a valid phone number", r.store_words)
        self.assertEqual((self.ss("saved"), self.ss("closed")), (None, "1"))
        self.assertEqual(len(self.cards(a)), 1)

    def test_pin_not_served_is_reported(self):
        a = self.adapter()
        r = a.select_address({**ADDRESS, "pincode": "999999"})
        self.assertEqual(r.state, STORE_REFUSED, r.as_dict())
        self.assertIn("does not deliver to this PIN", r.detail)
        self.assertIn("this PIN code is not served", r.store_words)
        self.assertEqual((self.ss("saved"), self.ss("closed")), (None, "1"))

    def test_address_book_full_is_a_clear_message(self):
        a = self.adapter(book_full="1")
        r = a.select_address(ADDRESS)
        self.assertEqual(r.state, STORE_REFUSED, r.as_dict())
        self.assertIn("address book is full", r.detail)
        self.assertIn("at most 10 addresses", r.store_words)
        self.assertIsNone(self.ss("saved"))

    def test_same_address_in_other_words_is_chosen_not_added(self):
        a = self.adapter()
        self.d.execute_script(r"""const i = document.querySelector('.address-list-item');
            i.querySelector('.name').textContent = 'Test Person';
            i.querySelector('.location').textContent = 'Testpur Rd, Flr 2, Blk T-1, Central, Delhi, 110001';""")
        r = a.select_address(ADDRESS)
        self.assertEqual(r.state, OK, r.as_dict())
        self.assertFalse(r.data["added"])
        self.assertIsNone(self.ss("panel_opened"))

    def test_pipeline_test_only_never_adds_the_address_and_says_so(self):
        # 27 Dec 2026 (review R4-F14, fixer FC): this test used to assert the OLD behaviour - a Test-only run SAVED the
        # new address on the real store account (saved == "1", row 'Rehearsed'). A Test-only run must never change the
        # store account: the form is filled, closed without 'Save', and the 'Rehearsed (Test only)' row says so.
        tbo.fresh_log()
        engine = tbo.new_engine("Oppo")
        engine.launch_browser = lambda account, url=None: self.d

        def fake_checkout(adapter, url, address=None, between=None, **kw):
            self.d.get(self.url("add_address_checkout_empty"))
            self.d.execute_script(PLACE_ORDER_JS)
            steps = []
            for make in (adapter.sign_in_check, lambda: adapter.select_address(address or {}), adapter.final_review):
                r = make()
                steps.append(r.as_dict())
                if not r.ok:
                    break
            last = steps[-1]
            return {"state": last["state"], "stopped_at": last["step"], "detail": last["detail"],
                    "store_words": last["store_words"], "steps": steps}
        req = tbo.make_req(product_name="Test Phone X Alpha Blue 6+256 GB", product_url="https://www.oppo.com/in/product/test-phone-x",
                           delivery_address=ADDRESS, payment_method="netbanking", bank_name="ICICI Bank", rehearsal=True)
        self.assertTrue(ua.begin_run(engine, req))
        with mock.patch.object(brand_orders.base, "run_checkout", side_effect=fake_checkout):
            fn, args = ua.pipeline_call(engine, "oppo", req)
            t = threading.Thread(target=fn, args=args, daemon=True)
            t.start()
            t.join(120)
        row = tbo.rows()[-1]
        # an expected stop of the test (coordinator, 27 Dec 2026): the row says Rehearsed (Test only), never Failed
        self.assertEqual((row["status"], row["status_title"]), ("Rehearsed", "Rehearsed (Test only)"),
                         (row, engine.state["logs"][-6:]))
        self.assertIn("Test only (rehearsal finished before saving)", row["details"])
        self.assertIn("nothing was added to the store account", row["details"])
        self.assertIsNone(self.ss("saved"))
        self.assertIsNone(self.ss("placed"))
        self.assertNotIn("added and chosen", json.dumps(engine.state["logs"]))


if __name__ == "__main__":
    unittest.main()
