"""27 Dec 2026 (edge-case review R4: F8, F10, F12, F14): vivo / OPPO / Mi fixes proven on the synthetic replicas under
tests_data/brand/ (hand-written pages, made-up values). Headless Chrome and the replica server on the add-address test
ports (test_brand_add_address_support), every outside address blocked: no store is contacted, nothing is ordered.

- F8  OPPO "each profile's own saved address" ({} as the address): OPPO's chosen saved address is used; no saved / no
      chosen address = a clear stop (before: always FAILED "no 6-digit pincode", every profile).
- F10 vivo's data-consent tick: only on the data-processing declaration read by its words; a marketing wording or a
      second tick box = nothing ticked, nothing saved (before: the first icon in '.privacy-box' was clicked blindly).
- F12 Mi Cash On Delivery is refused BEFORE any press: Mi's own 'not available' note under COD, or COD no longer
      selected / greyed when the payment step checks the page before the approval gate.
- F14 a Test-only run never adds an address on the store account: the form is filled, closed without 'Save', and the run
      says so; Mi's PIN lookup that does not answer in time is not reported as "Mi does not deliver to this PIN"."""
import os
import sys
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE)); sys.path.insert(0, str(HERE / "automation"))
import tests_support  # noqa: F401,E402
import test_brand_add_address_support as sup  # noqa: E402
import review_guard  # noqa: E402
from brand_checkout.base import FAILED, OK, STORE_REFUSED  # noqa: E402
from brand_checkout.oppo import OppoAdapter  # noqa: E402
from brand_checkout.vivo import VivoAdapter  # noqa: E402
from brand_checkout.xiaomi import XiaomiAdapter  # noqa: E402

BRAND = HERE / "tests_data" / "brand"
VIVO_ADDRESS = {"name": "Test Person", "mobile": "9000000051", "house": "Flat 1, Test Building", "area": "Test Road, Testpur",
                "landmark": "Near Test Park", "city": "New Delhi", "state": "Delhi", "pincode": "110001"}
OPPO_ADDRESS = {"name": "Test Person", "mobile": "9000000010", "house": "Floor 2, Block T-1, Test Village",
                "area": "Testpur Road, Testnagar", "landmark": "Near Test Gate", "city": "New Delhi", "state": "Delhi",
                "pincode": "110001"}
MI_ADDRESS = {"name": "Test Person", "mobile": "9000000001", "house": "Flat 1, Test Building", "area": "Test Road",
              "landmark": "Near Test Park", "city": "Testpur", "state": "Delhi", "pincode": "110001",
              "email": "buyer01@example.com"}
# CHECKOUT_SHIM of test_brand_xiaomi: a payment radio click moves aria-checked (what mi.com's checkout does)
MI_PAY_SHIM = r"""
document.addEventListener('click', ev => {
  const r = ev.target.closest('section.checkout-pay [role=radio]');
  if (r) { document.querySelectorAll('section.checkout-pay [role=radio]').forEach(x => x.setAttribute('aria-checked', 'false'));
           r.setAttribute('aria-checked', 'true'); }
  if (ev.target.closest('button.checkout-footer__submit--pc')) window.paid = (window.paid || 0) + 1;
}, true);"""


class OppoHandler(sup.QuietHandler):
    def translate_path(self, path):
        from urllib.parse import parse_qs, urlparse
        u = urlparse(path)
        if u.path.endswith("/store/checkout/onepage"):
            return str(BRAND / "oppo" / (parse_qs(u.query).get("f", ["missing"])[0] + ".html"))
        return super().translate_path(path)


class _Replica(unittest.TestCase):
    DIR = None
    HANDLER = sup.QuietHandler

    @classmethod
    def setUpClass(cls):
        cls.srv, cls.base, cls.port = sup.serve(cls.HANDLER, cls.DIR)
        cls.d, cls.ports = sup.chrome()
        review_guard.install(cls.d)

    @classmethod
    def tearDownClass(cls):
        cls.d.quit()
        cls.srv.shutdown()
        sup.release(cls.port, *cls.ports)

    def ss(self, k):
        return self.d.execute_script("return sessionStorage.getItem(arguments[0])", k)

    def open(self, url):
        self.d.get(url)
        self.d.execute_script("sessionStorage.clear()")
        self.d.get(url)


@unittest.skipIf(os.environ.get("SKIP_BROWSER_TESTS"), "browser tests disabled")
class VivoConsentAndTestOnly(_Replica):
    DIR = BRAND / "vivo"
    PAGE = "/add_address_confirm.html"

    def setUp(self):
        self.patches = [mock.patch.object(VivoAdapter, "confirm_path", self.PAGE),
                        mock.patch.object(VivoAdapter, "wait_s", 3.0)]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in self.patches:
            p.stop()

    def adapter(self, **req):
        self.open(self.base + self.PAGE)
        return VivoAdapter(self.d, lambda m, lvl="INFO": None, {"account": 1, **req})

    def test_F10_marketing_wording_is_never_ticked(self):
        a = self.adapter()
        self.d.execute_script("document.querySelector('.privacy-box .tip').textContent = "
                              "'Send me offers, news and promotions by SMS and WhatsApp.'")
        r = a.select_address(VIVO_ADDRESS)
        self.assertEqual(r.state, FAILED, r.as_dict())
        self.assertIn("not vivo's data-processing declaration", r.detail)
        self.assertEqual((self.ss("privacy_ticked"), self.ss("saved"), self.ss("cancelled")), (None, None, "1"))

    def test_F10_a_second_tick_box_in_the_declaration_area_stops(self):
        a = self.adapter()
        self.d.execute_script("const p = document.querySelector('.privacy-box');"
                              "p.appendChild(p.querySelector('svg').cloneNode(true));")
        r = a.select_address(VIVO_ADDRESS)
        self.assertEqual(r.state, FAILED, r.as_dict())
        self.assertIn("2 tick boxes", r.detail)
        self.assertEqual((self.ss("privacy_ticked"), self.ss("saved")), (None, None))

    def test_F10_the_data_processing_declaration_is_still_ticked(self):
        r = self.adapter().select_address(VIVO_ADDRESS)
        self.assertEqual(r.state, OK, r.as_dict())
        self.assertEqual((self.ss("privacy_ticked"), self.ss("saved")), ("1", "1"))

    def test_F14_test_only_fills_the_form_but_never_saves(self):
        r = self.adapter(rehearsal=True).select_address(VIVO_ADDRESS)
        self.assertEqual(r.state, FAILED, r.as_dict())
        self.assertIn("Test only", r.detail)
        self.assertIn("nothing was added to the store account", r.detail)
        self.assertEqual((self.ss("form_opened"), self.ss("saved"), self.ss("privacy_ticked"), self.ss("cancelled")),
                         ("1", None, None, "1"))


@unittest.skipIf(os.environ.get("SKIP_BROWSER_TESTS"), "browser tests disabled")
class OppoOwnAddressAndTestOnly(_Replica):
    DIR = BRAND / "oppo"
    HANDLER = OppoHandler

    def setUp(self):
        self.p = mock.patch.object(OppoAdapter, "wait_s", 3.0)
        self.p.start()

    def tearDown(self):
        self.p.stop()

    def adapter(self, page, **req):
        self.open(f"{self.base}/in/store/checkout/onepage?f={page}")
        return OppoAdapter(self.d, lambda m, lvl="INFO": None, {"account": 1, "quantity": 1, **req})

    def test_F8_own_saved_address_uses_the_chosen_one(self):
        r = self.adapter("checkout_signed_in").select_address({})
        self.assertEqual(r.state, OK, r.as_dict())
        self.assertTrue(r.data["own"])
        self.assertTrue(r.data["address"].endswith("110001"))
        self.assertFalse(r.data["added"])

    def test_F8_own_address_with_two_saved_keeps_the_active_one(self):
        a = self.adapter("checkout_two_addresses")
        r = a.select_address({})
        self.assertEqual(r.state, OK, r.as_dict())
        self.assertTrue(r.data["address"].endswith("110001"))
        self.d.execute_script("document.querySelectorAll('.shipping-address .address-list-item')"
                              ".forEach(c => { c.classList.remove('active');"
                              "c.querySelector('.select-action').setAttribute('aria-pressed', 'false'); });")
        r = a.select_address({})
        self.assertEqual(r.state, FAILED, r.as_dict())
        self.assertIn("none of its 2 saved address(es) chosen", r.detail)

    def test_F8_own_address_with_none_saved_is_a_clear_stop(self):
        r = self.adapter("checkout_no_address").select_address({})
        self.assertEqual(r.state, FAILED, r.as_dict())
        self.assertIn("own saved OPPO address", r.detail)
        self.assertIn("shows no saved address", r.detail)

    def test_F8_an_address_without_a_pin_is_still_refused(self):
        r = self.adapter("checkout_signed_in").select_address({**OPPO_ADDRESS, "pincode": ""})
        self.assertEqual(r.state, FAILED, r.as_dict())
        self.assertIn("6-digit pincode", r.detail)

    def test_F14_test_only_never_saves_the_new_address(self):
        r = self.adapter("add_address_checkout_saved", rehearsal=True).select_address(OPPO_ADDRESS)
        self.assertEqual(r.state, FAILED, r.as_dict())
        self.assertIn("Test only", r.detail)
        self.assertNotIn("address book first", r.detail)
        self.assertEqual((self.ss("panel_opened"), self.ss("saved")), ("1", None))


@unittest.skipIf(os.environ.get("SKIP_BROWSER_TESTS"), "browser tests disabled")
class MiCodAndTestOnly(_Replica):
    DIR = BRAND / "xiaomi"

    def adapter(self, page, **req):
        self.open(f"{self.base}/{page}")
        a = XiaomiAdapter(self.d, lambda m, lvl="INFO": None, {"account": 1, **req})
        a.wait_s = 3.0
        return a

    def checkout(self):
        a = self.adapter("checkout_signed_in.html")
        self.d.execute_script(MI_PAY_SHIM)
        return a

    def cod_checked(self):
        return self.d.execute_script("const i = document.querySelector('section.checkout-pay input[value=cod]');"
                                     "let b = i.parentElement; while (b && !b.querySelector('[role=radio]')) b = b.parentElement;"
                                     "return b.querySelector('[role=radio]').getAttribute('aria-checked') === 'true';")

    def test_F12_mi_note_that_cod_is_not_available_refuses_before_any_press(self):
        a = self.checkout()
        self.d.execute_script("document.querySelectorAll('section.checkout-pay .pay-item__tips')[1].textContent = "
                              "'Cash on delivery is not available for orders above ₹50,000.'")
        r = a.select_payment("cod")
        self.assertEqual(r.state, STORE_REFUSED, r.as_dict())
        self.assertIn("not available", r.store_words)
        self.assertFalse(self.cod_checked())
        self.assertIsNone(self.d.execute_script("return window.paid || null"))

    def test_F12_cod_no_longer_selected_stops_before_the_gate(self):
        from payment_systems.brand_payment import BrandPaymentSystem, _XiaomiHooks
        a = self.checkout()
        r = a.select_payment("cod")
        self.assertEqual(r.state, OK, r.as_dict())
        hooks = _XiaomiHooks(a)
        self.assertEqual(hooks.page_errors(), [])
        # the page drops COD (the store / a pop-up moved the radio) before the final press
        self.d.execute_script("document.querySelectorAll('section.checkout-pay [role=radio]')[0].click()")
        self.assertTrue(any("Cash On Delivery is no longer selected" in e for e in hooks.page_errors()), hooks.page_errors())
        with self.assertRaises(RuntimeError) as cm:
            BrandPaymentSystem("xiaomi", "Xiaomi")._no_store_errors(hooks, "before the final step")
        self.assertIn("Nothing was pressed or ordered", str(cm.exception))
        self.assertIsNone(self.d.execute_script("return window.paid || null"))

    def test_F14_test_only_never_saves_the_new_address(self):
        r = self.adapter("add_address_checkout.html", rehearsal=True).select_address(MI_ADDRESS)
        self.assertEqual(r.state, FAILED, r.as_dict())
        self.assertIn("Test only", r.detail)
        self.assertEqual((self.ss("modal_opened"), self.ss("saved"), self.ss("closed")), ("1", None, "1"))

    def test_F14_pin_lookup_that_does_not_answer_is_not_a_store_refusal(self):
        a = self.adapter("add_address_checkout.html")
        a.pin_wait_s = 1.0
        # the PIN box loses the replica's lookup: no suggestion, no State, no message (a page too slow to answer)
        self.d.execute_script("const i = document.querySelector('input[aria-labelledby=\"lab-pin\"]');"
                              "i.replaceWith(i.cloneNode(true));")
        r = a.select_address(MI_ADDRESS)
        self.assertEqual(r.state, FAILED, r.as_dict())
        self.assertIn("not a refusal by Mi", r.detail)
        self.assertNotIn("does not deliver", r.detail)
        self.assertIsNone(self.ss("saved"))

    def test_F14_mi_pin_refusal_with_words_is_still_a_store_refusal(self):
        r = self.adapter("add_address_checkout.html").select_address({**MI_ADDRESS, "pincode": "999999"})
        self.assertEqual(r.state, STORE_REFUSED, r.as_dict())
        self.assertIn("does not deliver to this PIN", r.detail)


if __name__ == "__main__":
    unittest.main()
