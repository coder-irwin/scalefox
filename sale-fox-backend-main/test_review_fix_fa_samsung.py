"""Edge-case review fixes FA-2 / FA-5 / FA-6 / FA-8 on Samsung (and Apple's own-address refusal), on the synthetic
Samsung replica pages (tests_data/brand/samsung + tests_data/marketplace_flows/samsung, served locally) with a headless
Chrome that resolves no other host; ports 7000-7049. Nothing is paid; all values are made up.

FA-2 (R3-1 / R3-3): a saved address is picked by WHOLE house-number tokens read before the PIN (B-12 != B-125, digits
     inside the mobile never count) and 'AB-12 Floor 3' is the 3rd floor with line 1 'AB-12' (was 12th floor / 'AB- 3').
FA-5 (R3-4): once 'Place Order' was pressed, a lost window / redrawn page never becomes "Nothing was ordered": the run
     waits on the QR (awaiting) and sets run_context['unpaid_store_order'] so bulk never retries the profile.
FA-6 (decision 27 Dec): a profile Account Setup lists as signed in never silently continues as a guest; a guest order
     never marks the profile signed in.
FA-8 (R3 P1-1): "each profile's own saved address" keeps the account's selected saved address on Samsung; Apple refuses
     it before any browser opens."""
import os
import sys
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE)); sys.path.insert(0, str(HERE / "automation"))
sys.path.insert(0, str(HERE / "tests_data" / "marketplace_flows"))
import tests_support  # noqa: F401,E402
import replica_kit as kit  # noqa: E402

try:
    import test_market_flows_samsung as mfs   # its page server and order runner (module object only: no tests collected)
except Exception:  # noqa: BLE001
    mfs = None

import review_guard  # noqa: E402
import unified_automation as ua  # noqa: E402
from brand_checkout import orders as brand_orders  # noqa: E402
from brand_checkout.base import OK  # noqa: E402
from brand_checkout.samsung import SamsungAdapter  # noqa: E402
from selenium.common.exceptions import NoSuchWindowException  # noqa: E402

BAND = (7000, 7050)
PERSON = dict(mfs.PERSON) if mfs else {}


class SamsungAddressRules(unittest.TestCase):
    """Pure functions (old code: every negative here was True / every floor here was wrong)."""

    def test_saved_address_whole_tokens_before_the_pin(self):
        m = SamsungAdapter.saved_address_matches
        b12 = {"house": "B-12", "area": "Sector 21", "pincode": "122001"}
        self.assertFalse(m("X, 1st Floor, B-125, Sector 21, Gurgaon - 122001 x@example.invalid, 9000045012", b12))
        self.assertFalse(m("X, House 21, Sector 12, Gurgaon - 122001",
                           {"house": "House 12", "area": "Sector 21", "pincode": "122001"}))
        self.assertFalse(m("X, Flat 7, Tower A, Gurgaon - 122001 x@example.invalid, 9000045012",
                           {"house": "Flat 45", "area": "Tower A", "pincode": "122001"}))
        self.assertTrue(m("X, 1st Floor, B 12, Sector 21, Gurgaon - 122001 x@example.invalid, 9000045012", b12))
        self.assertTrue(m("X, B12, Sector 21, Gurgaon - 122001", b12))

    def test_floor_parsing_never_takes_the_house_number(self):
        a = SamsungAdapter(None)
        self.assertEqual(a._floor_from({"house": "B-12 Floor 3, Sector 5"}), ("3rd Floor", "Floor 3"))
        self.assertEqual(a._floor_from({"house": "House 45 floor 2"}), ("2nd Floor", "floor 2"))
        self.assertEqual(a._floor_from({"house": "H.No. 7 Flr 1"}), ("1st Floor", "Flr 1"))
        self.assertEqual(a._floor_from({"house": "12 floor, Sector 5"}), (None, ""))      # unclear: asks for the floor
        self.assertEqual(a._floor_from({"house": "Second Floor, AB-12C"}), ("2nd Floor", "Second Floor"))
        self.assertEqual(a._floor_from({"house": "AB-12C", "floor": "3"}), ("3rd Floor", ""))
        self.assertEqual(SamsungAdapter.address_tokens({"house": "B-12 Floor 3", "area": "Sector 5"}), ["b-12", "sector"])


@unittest.skipIf(kit.skip_browser() or mfs is None or mfs.tbs is None, "browser tests disabled")
class SamsungOnReplica(mfs._Browser if mfs else unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.srv, cls.base = kit.start_server(mfs.tbs.PAGES, handler=mfs.FlowsHandler, band=BAND)
        cls.d = kit.chrome(band=BAND)
        review_guard.install(cls.d)

    def setUp(self):
        mfs.fresh_log()
        self.logs = []
        self.a = SamsungAdapter(self.d, log=lambda m, lvl="INFO": self.logs.append((lvl, m)),
                                request={"wait_s": 2, "allow_any_host": True})
        self.patches = [mock.patch.object(SamsungAdapter, "cart_url", self.base + "/cart_one_item.html")]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in self.patches:
            p.stop()

    run_order = mfs.SamsungOrderPipelineOnReplica.run_order if mfs else None

    def signed(self, kind, flags=None):
        self.start_clean(flags)
        self.d.get(f"{self.base}/in/checkout/one?step=CHECKOUT_STEP_CONTACT_INFO&signed={kind}")
        r = self.a.sign_in_check()
        self.assertEqual(r.state, OK, r)

    # --- FA-2 ---------------------------------------------------------------------------------------------------
    def test_a_saved_address_with_a_longer_house_number_is_not_picked(self):
        # the account has 'AB-125' at the same PIN; the chosen address is 'AB-12' (old code picked AB-125)
        self.signed("saved", {"sf_saved_text": "SAMPLE PERSON, 2nd Floor, AB-125, Village Samplepur, Samplepur Road, "
                                               "Testapuri New Delhi, Delhi - 110001 buyer@example.invalid, 9000000003"})
        r = self.a.select_address(dict(PERSON, house="Second Floor, AB-12, Village Samplepur"))
        self.assertEqual(r.state, OK, r)
        self.assertTrue(r.data["new_address"], r)
        self.assertIsNone(self.ss("sf_used_saved"))
        self.assertEqual(self.ss("sf_new_address_pressed"), "1")

    def test_floor_after_the_house_number_types_the_house_number_unchanged(self):
        self.start_clean()
        self.d.get(f"{self.base}/in/checkout/one?step=CHECKOUT_STEP_CONTACT_INFO")
        self.assertEqual(self.a.continue_as_guest(mfs.CONTACT).state, OK)
        r = self.a.select_address(dict(PERSON, house="AB-12 Floor 3, Village Samplepur"))
        self.assertEqual(r.state, OK, r)                    # old code: 'Floor option 12th Floor not offered'
        t = mfs.json.loads(self.ss("typed") or "{}")
        self.assertEqual((t["line1"], t["floor"]), ("AB-12, Village Samplepur", "3rd Floor"))

    # --- FA-5 ---------------------------------------------------------------------------------------------------
    def _lose_window_after_place_order(self):
        real = SamsungAdapter.body_text

        def body_text(adapter, *a, **k):
            if adapter.d.execute_script("return window.__placed || 0"):
                raise NoSuchWindowException("no such window: target window already closed")
            return real(adapter, *a, **k)
        return mock.patch.object(SamsungAdapter, "body_text", body_text)

    def test_lost_window_after_place_order_keeps_the_order_as_unpaid_never_nothing_ordered(self):
        with self._lose_window_after_place_order():
            engine, t = self.run_order(signed=None, background=True)
            self.assertTrue(mfs.wait_for(lambda: engine.state["status"] in ("awaiting_confirmation", "error"), 90),
                            engine.state["logs"][-6:])
            self.assertEqual(engine.state["status"], "awaiting_confirmation", engine.state["logs"][-6:])
            engine.approval_event.set()
            t.join(60)
        self.assertEqual(self.js("return window.__placed"), 1)                     # pressed once
        self.assertEqual(engine.run_context.get("unpaid_store_order", {}).get("store"), "samsung", engine.state["logs"][-6:])
        self.assertEqual(engine.state["status"], "awaiting_upi_qr", engine.state["logs"][-6:])
        row = mfs.rows()[-1]
        self.assertNotIn("Nothing was ordered", row["details"])
        self.assertNotEqual(row["status"], "Failed", row)
        self.assertIn("unpaid order may exist", row["details"])

    def test_with_approval_switched_off_the_lost_window_never_says_nothing_was_ordered(self):
        with self._lose_window_after_place_order(), mock.patch.dict(os.environ, {"AUTOMATION_REQUIRE_FINAL_APPROVAL": "0"}):
            engine, _ = self.run_order(signed=None, auto_approve_pay=True)
        self.assertEqual(self.js("return window.__placed"), 1)
        details = " ".join(str(r.get("details") or "") for r in mfs.rows()[-1:])
        self.assertNotIn("Nothing was ordered", details)
        self.assertTrue(ua.unpaid_store_order(engine, "error") or engine.run_context.get("unpaid_store_order"))
        from payment_systems.base_payment import final_pressed
        self.assertTrue(final_pressed(engine))                # bulk_runner: never retried automatically

    # --- FA-6 ---------------------------------------------------------------------------------------------------
    def test_signed_in_profile_never_falls_back_to_guest(self):
        listed = {"signed_in": True, "checked_at": "2026-12-27 10:00:00"}
        with mock.patch("account_setup.signin_state", side_effect=lambda s, a: listed if s == "samsung" else {}), \
                mock.patch("account_setup._set_signin") as mark:
            engine, _ = self.run_order(signed=None, rehearsal=True)       # the cart leads to the sign-in / guest page
        row = mfs.rows()[-1]
        self.assertEqual(row["status"], "Failed", row)
        self.assertIn("Samsung signed this profile out. Sign in again in Account Setup. Nothing was ordered.", row["details"])
        self.assertFalse(any("Guest checkout: contact details typed" in line for line in engine.state["logs"]))
        self.assertTrue(any(c.kwargs.get("signed_in") is False for c in mark.call_args_list))

    def test_explicit_guest_order_may_still_continue_as_a_guest(self):
        listed = {"signed_in": True}
        with mock.patch("account_setup.signin_state", side_effect=lambda s, a: listed if s == "samsung" else {}), \
                mock.patch("account_setup._set_signin"):
            engine, _ = self.run_order(signed=None, rehearsal=True, guest_checkout=True)
        self.assertEqual(mfs.rows()[-1]["status"], "Rehearsed", engine.state["logs"][-6:])

    def test_a_guest_order_never_marks_the_profile_signed_in(self):
        with mock.patch("account_setup.signin_state", return_value={}), \
                mock.patch("account_setup._set_signin") as mark:
            engine, _ = self.run_order(signed=None, rehearsal=True)
        self.assertEqual(mfs.rows()[-1]["status"], "Rehearsed", engine.state["logs"][-6:])
        self.assertIs((engine.run_context or {}).get("guest_checkout"), True)
        self.assertFalse(any(c.kwargs.get("signed_in") is True for c in mark.call_args_list), mark.call_args_list)

    # --- FA-8 ---------------------------------------------------------------------------------------------------
    def test_own_saved_address_keeps_the_accounts_selected_saved_address(self):
        engine, _ = self.run_order(signed="saved", address=None, own_address=True, rehearsal=True)
        row = mfs.rows()[-1]
        self.assertEqual(row["status"], "Rehearsed", (row, engine.state["logs"][-6:]))   # old: 'needs pincode, house'
        self.assertEqual(self.ss("sf_used_saved"), "1001")
        self.assertIsNone(self.ss("sf_new_address_pressed"))

    def test_own_saved_address_on_an_account_with_none_stops_clearly(self):
        engine, _ = self.run_order(signed="new", address=None, own_address=True, rehearsal=True)
        row = mfs.rows()[-1]
        self.assertEqual(row["status"], "Failed", row)
        self.assertIn("no saved address", row["details"])
        self.assertIsNone(self.ss("sf_new_address_pressed"))


class AppleOwnAddressRefused(unittest.TestCase):
    def test_apple_refuses_own_saved_address_before_opening_anything(self):
        engine = ua.AutomationEngine("Apple", "https://www.apple.com/in/", "apple_profiles")
        opened = []
        engine.launch_browser = lambda *a, **k: opened.append(a) or None
        req = {"account": 1, "quantity": 1, "product_name": "Test Phone X", "product_url": "https://www.apple.com/in/x",
               "payment_method": "upi", "delivery_address": None, "own_address": True, "rehearsal": True}
        engine.run_context = {"account": 1}
        with mock.patch.object(engine, "handle_pipeline_error") as failed:
            brand_orders.run_order(engine, "apple", req)
        self.assertEqual(opened, [])                          # old code: the profile's Chrome was opened
        err = str(failed.call_args.args[0])
        self.assertIn("cannot use the profile's own saved address", err)
        self.assertIn("Nothing was ordered", err)


if __name__ == "__main__":
    unittest.main()
