"""27 Dec 2026 (Phase B): vivo adds a missing delivery address through its own 'Add address' form on the order confirm
page, then selects it and checks the page shows it (PIN + name) - proven ONLY on the synthetic replica
tests_data/brand/vivo/add_address_confirm.html (hand-written; made-up values and messages; its script is a REPLICA of the
form's behaviour). Headless Chrome on ports 6400-6449, every outside address blocked: no store is contacted, 'Place
order' is never pressed except on the replica (and only in the pipeline tests' Test-only runs it is never pressed at all).

What each test proves:
- add_then_select: a missing address is typed (name, one full-address line = house + area, landmark, PIN, phone),
  State / City are left to vivo's PIN lookup, the data-consent tick is pressed only because Save stays greyed,
  'Use as default' is never touched, Save adds the row, the row is pressed and the page shows it selected;
- new row already selected by the store: no extra press needed, still verified;
- validation error / PIN not served / address book full: the store's own words, form closed with its Cancel,
  nothing saved, STORE_REFUSED (the run stops cleanly before payment);
- the same address in other words is SELECTED, the form is never opened;
- the order pipeline (Test only) fills the form but never saves it (27 Dec 2026, review R4-F14); a refused
  add ends the order as Failed with vivo's words before any payment."""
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
import test_brand_orders as tbo  # noqa: E402  (order log, request, engine helpers)
import test_brand_add_address_support as sup  # noqa: E402
import review_guard  # noqa: E402
import unified_automation as ua  # noqa: E402
from brand_checkout import orders as brand_orders  # noqa: E402
from brand_checkout.base import FAILED, FINAL_STEP, OK, STORE_REFUSED  # noqa: E402
from brand_checkout.vivo import VivoAdapter  # noqa: E402

PAGES = HERE / "tests_data" / "brand" / "vivo"
PAGE = "/add_address_confirm.html"
ADDRESS = {"label": "Test office", "name": "Test Person", "mobile": "9000000051", "house": "Flat 1, Test Building",
           "area": "Test Road, Testpur", "landmark": "Near Test Park", "city": "New Delhi", "state": "Delhi",
           "pincode": "110001"}
PLACE_ORDER_JS = r"""document.addEventListener('click', ev => {
  if (!ev.target.closest('.btn-buy')) return;
  sessionStorage.setItem('placed', String(+(sessionStorage.getItem('placed') || 0) + 1));
}, true);"""


@unittest.skipIf(os.environ.get("SKIP_BROWSER_TESTS"), "browser tests disabled")
class VivoAddAddressReplica(unittest.TestCase):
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
        self.patches = [mock.patch.object(VivoAdapter, "confirm_path", PAGE),
                        mock.patch.object(VivoAdapter, "wait_s", 3.0)]
        for p in self.patches:
            p.start()
        self.logs = []

    def tearDown(self):
        for p in self.patches:
            p.stop()

    def adapter(self, **switches):
        self.d.get(self.base + PAGE)
        for k, v in switches.items():
            self.d.execute_script("sessionStorage.setItem(arguments[0], arguments[1])", k, v)
        self.d.get(self.base + PAGE)
        self.d.execute_script(PLACE_ORDER_JS)
        return VivoAdapter(self.d, lambda m, lvl="INFO": self.logs.append((lvl, m)), {"account": 1})

    def ss(self, k):
        return self.d.execute_script("return sessionStorage.getItem(arguments[0])", k)

    def rows(self, a):
        return [(x["name"], x["street"], x["pincode"], x["checked"]) for x in a.read_confirm()["addresses"]]

    def test_missing_address_is_added_then_selected_and_shown(self):
        a = self.adapter()
        r = a.select_address(ADDRESS)
        self.assertEqual(r.state, OK, r.as_dict())
        self.assertTrue(r.data["added"])
        self.assertEqual((r.data["address"]["name"], r.data["address"]["pincode"]), ("Test Person", "110001"))
        self.assertEqual(self.rows(a), [("Test Person", "Flat 1, Test Building, Test Road, Testpur", "110001", True),
                                        ("Other Person", "House 9, Other Lane, Otherpur", "110075", False)])
        # the consent tick only because Save stayed greyed; 'Use as default' never touched; one Save
        self.assertEqual((self.ss("form_opened"), self.ss("saved"), self.ss("privacy_ticked"), self.ss("default_touched"),
                          self.ss("grey_save")), ("1", "1", "1", None, None))
        f = a.final_review()
        self.assertEqual(f.state, FINAL_STEP, f.as_dict())
        self.assertEqual((f.data["address"]["name"], f.data["address"]["pincode"]), ("Test Person", "110001"))
        self.assertIsNone(self.ss("placed"))                      # 'Place order' never pressed
        self.assertTrue(any("data-consent" in m for _, m in self.logs), self.logs[-5:])

    def test_store_selects_the_new_row_itself(self):
        a = self.adapter(new_selected="1")
        r = a.select_address(ADDRESS)
        self.assertEqual(r.state, OK, r.as_dict())
        self.assertEqual([x[3] for x in self.rows(a)], [True, False])

    def test_validation_error_shows_vivos_words_and_stops(self):
        a = self.adapter()
        r = a.select_address({**ADDRESS, "mobile": "5000000051"})   # the replica refuses a number not starting 6-9
        self.assertEqual(r.state, STORE_REFUSED, r.as_dict())
        self.assertIn("Test store: check the phone number", r.store_words)
        self.assertIn("did not accept the new address", r.detail)
        self.assertEqual((self.ss("saved"), self.ss("cancelled")), (None, "1"))
        self.assertEqual(len(self.rows(a)), 1)

    def test_pin_not_served_is_reported(self):
        a = self.adapter()
        r = a.select_address({**ADDRESS, "pincode": "999999"})
        self.assertEqual(r.state, STORE_REFUSED, r.as_dict())
        self.assertIn("does not deliver to this PIN", r.detail)
        self.assertIn("999999", r.detail)
        self.assertIn("no delivery to this pincode", r.store_words)
        self.assertEqual((self.ss("saved"), self.ss("cancelled")), (None, "1"))

    def test_address_book_full_is_a_clear_message(self):
        a = self.adapter(book_full="1")
        r = a.select_address(ADDRESS)
        self.assertEqual(r.state, STORE_REFUSED, r.as_dict())
        self.assertIn("address book is full", r.detail)
        self.assertIn("at most 5 addresses", r.store_words)
        self.assertEqual((self.ss("saved"), self.ss("cancelled")), (None, "1"))

    def test_same_address_in_other_words_is_selected_not_added(self):
        a = self.adapter()
        self.d.execute_script(r"""const w = document.querySelector('.address-item-wrapper');
            w.querySelector('.name').textContent = 'Test Person';
            w.querySelector('.content .address').textContent = '1, T. Bldg, Testpur';
            w.querySelector('.info span').textContent = '110001';
            w.querySelector('[role=radio]').setAttribute('aria-checked', 'false');""")
        r = a.select_address(ADDRESS)
        self.assertEqual(r.state, OK, r.as_dict())
        self.assertFalse(r.data["added"])
        self.assertIsNone(self.ss("form_opened"))
        self.assertEqual(self.rows(a), [("Test Person", "1, T. Bldg, Testpur", "110001", True)])

    def test_address_without_a_mobile_is_not_added(self):
        a = self.adapter()
        r = a.select_address({**ADDRESS, "mobile": ""})
        self.assertEqual(r.state, FAILED, r.as_dict())
        self.assertIn("address book first", r.detail)
        self.assertIsNone(self.ss("form_opened"))

    # --- the order pipeline (Test only: stops at the approval gate before 'Place order') ------------------------------
    def fake_checkout(self, adapter, url, address=None, between=None, **kw):
        """Product -> cart -> 'Check out' replaced by opening the replica confirm page; the signed-in steps are real."""
        self.d.get(self.base + PAGE)
        self.d.execute_script(PLACE_ORDER_JS)
        steps = []
        for make in (lambda: adapter.select_address(address or {}), adapter.read_payment_methods, adapter.final_review):
            r = make()
            steps.append(r.as_dict())
            if not r.ok:
                break
        last = steps[-1]
        return {"state": last["state"], "stopped_at": last["step"], "detail": last["detail"],
                "store_words": last["store_words"], "steps": steps}

    def run_order(self, address=None, **kw):
        tbo.fresh_log()
        engine = tbo.new_engine("Vivo")
        engine.launch_browser = lambda account, url=None: self.d
        req = tbo.make_req(product_name="vivo Test Phone X 5G 4GB+64GB Alpha Blue",
                           product_url="https://shop.vivo.com/in/product/10001", delivery_address=address or ADDRESS,
                           _adapter_options={"wait_s": 3}, **kw)
        self.assertTrue(ua.begin_run(engine, req))
        with mock.patch.object(brand_orders.base, "run_checkout", side_effect=self.fake_checkout):
            fn, args = ua.pipeline_call(engine, "vivo", req)
            t = threading.Thread(target=fn, args=args, daemon=True)
            t.start()
            t.join(120)
        return engine

    def test_pipeline_test_only_never_adds_the_address_and_says_so(self):
        # 27 Dec 2026 (review R4-F14, fixer FC): this test used to assert the OLD behaviour - a Test-only run SAVED the
        # new address on the real store account (saved == "1", row 'Rehearsed'). A Test-only run must never change the
        # store account: the form is filled, closed without 'Save', and the 'Rehearsed (Test only)' row says so.
        engine = self.run_order(rehearsal=True)
        row = tbo.rows()[-1]
        # an expected stop of the test (coordinator, 27 Dec 2026): the row says Rehearsed (Test only), never Failed
        self.assertEqual((row["status"], row["status_title"]), ("Rehearsed", "Rehearsed (Test only)"),
                         (row, engine.state["logs"][-6:]))
        self.assertIn("Test only (rehearsal finished before saving)", row["details"])
        self.assertIn("nothing was added to the store account", row["details"])
        self.assertEqual((self.ss("form_opened"), self.ss("saved"), self.ss("privacy_ticked")), ("1", None, None))
        self.assertIsNone(self.ss("placed"))
        self.assertNotIn("Added and selected", json.dumps(engine.state["logs"]))

    def test_pipeline_refused_add_fails_before_payment_with_vivos_words(self):
        engine = self.run_order(address={**ADDRESS, "pincode": "999999"}, auto_approve_pay=True)
        row = tbo.rows()[-1]
        self.assertEqual(row["status"], "Failed", row)
        self.assertIn("select_address", row["details"])
        self.assertIn("no delivery to this pincode", row["details"])
        self.assertIn("Nothing was ordered", row["details"])
        self.assertIsNone(self.ss("placed"))
        self.assertNotIn("unpaid_store_order", engine.run_context)    # no store order exists


if __name__ == "__main__":
    unittest.main()
