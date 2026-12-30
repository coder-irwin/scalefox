"""27 Dec 2026 (Phase B, replica proof): the chosen delivery address on the store, driven through the REAL address steps
of unified_automation on hand-written synthetic replica pages (tests_data/marketplace_flows/<store>/, made-up values):

  Amazon    _amazon_apply_chosen_address      checkout 'Delivering to ... Change' list + 'Add a new delivery address'
  Flipkart  _flipkart_apply_chosen_address    checkout 'Deliver to: ... Change' panel + '+ Add New' map flow
  JioMart   _jiomart_apply_chosen_address     cart header chooser + 'Add new address' map flow
  Reliance  _reliance_use_delivery_pincode    order review 'Delivering to ... Change' + 'Add New Address' form

For each store: chosen address already saved -> selected; not saved -> added then selected; saved with other formatting
-> selected, not added again; the store's form refuses (validation) -> clean stop with the store's words; PIN not
serviceable -> clean stop (and the store's words); address book full -> clean stop (and the store's words).
A failing proof of a real gap is marked expectedFailure with the fix it needs (see XFAIL below). Pages are served on
127.0.0.1 only and Chrome resolves no other host, so no store is contacted."""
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

BAND = (6450, 6458)
PAGES = {"amazon": "amazon/checkout.html", "flipkart": "flipkart/checkout.html", "jiomart": "jiomart/cart.html",
         "reliance": "reliance/order_review.html"}
BRAND = {"amazon": "Amazon", "flipkart": "Flipkart", "jiomart": "JioMart", "reliance": "Reliance Digital"}
CHOSEN = {"label": "Testapuri office", "name": "Testraj Singh", "mobile": "9000000001", "house": "Second Floor, AB-12C",
          "area": "Samplepur Road, Testapuri", "landmark": "Near Sample Park", "city": "New Delhi", "state": "Delhi",
          "pincode": "110001", "type": "Work"}
# the store's own words in each refusal scenario (the replica pages print exactly these)
STORE_WORDS = {
    ("amazon", "invalid"): "Please enter a valid 10 digit mobile number",
    ("amazon", "unserviceable"): "We are unable to deliver to this PIN code",
    ("amazon", "full"): "You have reached the maximum number of saved addresses",
    ("flipkart", "invalid"): "Please enter a valid 10 digit mobile number",
    ("flipkart", "unserviceable"): "Sorry, we do not deliver to this pincode yet",
    ("flipkart", "full"): "You can save at most 20 addresses",
    ("jiomart", "invalid"): "Please enter a valid 10 digit mobile number",
    ("jiomart", "unserviceable"): "Sorry, we do not deliver to this location yet",
    ("jiomart", "full"): "You can save up to 10 addresses",
    ("reliance", "invalid"): "Please enter a valid mobile number",
    ("reliance", "unserviceable"): "Sorry! We do not deliver to this pincode yet",
    ("reliance", "full"): "Maximum 10 addresses can be saved",
}
# Proven gaps: (store, test name) -> fix note. Each listed test is marked expectedFailure until its fix lands.
# 27 Dec 2026: every gap found here (store words on refusals, Reliance same-PIN choice, Windows select-all) was fixed in
# unified_automation and its marker removed after the test passed with MARKET_FLOWS_NO_XFAIL=1.
XFAIL = {}


def setUpModule():
    global SRV, BASE, D
    SRV, BASE = kit.start_server(kit.ROOT, band=BAND)
    D = kit.chrome(band=BAND)


def tearDownModule():
    D.quit()
    SRV.shutdown()


def run_step(store, scenario, address=None):
    """Open the store's replica in `scenario` and run the app's own address step. Returns (engine, error or None)."""
    import unified_automation as ua
    address = dict(address or CHOSEN)
    engine = kit.Engine(BRAND[store], account=1, chosen=address)
    D.get(f"{BASE}/{PAGES[store]}?s={scenario}")
    error = None
    with mock.patch.object(ua.time, "sleep", kit.fast_sleep), mock.patch.object(ua, "_evidence_shot", lambda *a, **k: None), \
            mock.patch.object(ua, "delivery_pin", return_value=address["pincode"]):
        try:
            if store == "amazon":
                ua._amazon_apply_chosen_address(D, engine, address)
            elif store == "flipkart":
                ua._flipkart_apply_chosen_address(D, engine, address)
            elif store == "jiomart":
                ua._jiomart_apply_chosen_address(D, engine, address)
            else:
                ua._reliance_use_delivery_pincode(D, engine)
        except RuntimeError as exc:
            error = exc
    return engine, error


def page(expr):
    return D.execute_script("return " + expr)


def delivering():
    """What the replica says the order delivers to now (each page keeps it in `current`)."""
    return page("typeof current === 'string' ? current : (current.name + ' ' + current.text)")


class _AddressProof:
    store = ""

    def _ok(self, scenario):
        engine, error = run_step(self.store, scenario)
        self.assertIsNone(error, f"{error} | logs: {engine.logs[-5:]}")
        import delivery_addresses as da
        self.assertTrue(da.matches(CHOSEN, delivering()), delivering())
        return engine

    def test_saved_address_is_selected(self):
        self._ok("saved")
        self.assertEqual(page("window.added"), [])            # nothing added on the store

    def test_missing_address_is_added_then_selected(self):
        engine = self._ok("missing")
        added = page("window.added")
        self.assertEqual(len(added), 1, added)
        self.check_added(added[0])
        self.assertEqual(page("window.book.length"), 2)

    def test_saved_with_other_formatting_is_selected_not_added_again(self):
        self._ok("formatted")
        self.assertEqual(page("window.added"), [])
        self.assertEqual(page("window.book.length"), 2)

    def _stops(self, scenario):
        engine, error = run_step(self.store, scenario)
        self.assertIsNotNone(error, f"no stop; delivering to {delivering()!r}; logs {engine.logs[-4:]}")
        self.assertIn("Nothing was ordered", str(error))
        self.assertEqual(page("window.added"), [])
        import delivery_addresses as da
        self.assertFalse(da.matches(CHOSEN, delivering()))
        return error

    def test_form_validation_error_stops_with_the_store_words(self):
        error = self._stops("invalid")
        self.assertIn(STORE_WORDS[(self.store, "invalid")], str(error))

    def test_pin_not_serviceable_stops_cleanly(self):
        self._stops("unserviceable")

    def test_pin_not_serviceable_stop_names_the_store_words(self):
        error = self._stops("unserviceable")
        self.assertIn(STORE_WORDS[(self.store, "unserviceable")], str(error))

    def test_address_book_full_stops_cleanly(self):
        self._stops("full")

    def test_address_book_full_stop_names_the_store_words(self):
        error = self._stops("full")
        self.assertIn(STORE_WORDS[(self.store, "full")], str(error))


class _WindowsKeys:
    """End users run Windows: 'select all' before typing into a store field must be Ctrl+A there, not Cmd+A."""

    def test_select_all_uses_the_windows_key_on_windows(self):
        from selenium.webdriver.common.keys import Keys
        from selenium.webdriver.remote.webelement import WebElement
        sent, original = [], WebElement.send_keys

        def record(element, *value):
            sent.append(value)
            return original(element, *value)
        with mock.patch.object(WebElement, "send_keys", record), mock.patch.object(sys, "platform", "win32"):
            run_step(self.store, "missing")
        modifiers = [v[0] for v in sent if len(v) == 2 and v[1] == "a"]
        self.assertTrue(modifiers, sent)
        self.assertNotIn(Keys.COMMAND, modifiers)


def _apply_xfail(cls):
    if os.environ.get("MARKET_FLOWS_NO_XFAIL"):  # set it to see the real failures (e.g. to check a fix)
        return cls
    for (store, name), note in XFAIL.items():
        if store == cls.store:
            fn = getattr(cls, name)
            wrapped = unittest.expectedFailure(lambda self, _fn=fn: _fn(self))
            wrapped.__doc__ = f"EXPECTED FAILURE (gap): {note}"
            setattr(cls, name, wrapped)
    return cls


@unittest.skipIf(kit.skip_browser(), "browser tests disabled")
class AmazonAddressProof(_AddressProof, _WindowsKeys, unittest.TestCase):
    store = "amazon"

    def check_added(self, a):
        self.assertEqual((a["name"], a["mobile"], a["pincode"], a["line1"], a["line2"], a["landmark"]),
                         ("Testraj Singh", "9000000001", "110001", "Second Floor, AB-12C", "Samplepur Road, Testapuri",
                          "Near Sample Park"))
        self.assertEqual((a["city"], a["state"], a["country"]), ("NEW DELHI", "DELHI", "IN"))  # store's city from the PIN kept
        self.assertEqual(page("window.useClicks"), 2)             # the store's suggested spelling was confirmed once more


@unittest.skipIf(kit.skip_browser(), "browser tests disabled")
class FlipkartAddressProof(_AddressProof, _WindowsKeys, unittest.TestCase):
    store = "flipkart"

    def check_added(self, a):
        self.assertEqual(a, {"house": "Second Floor, AB-12C, Near Sample Park", "name": "Testraj Singh", "mob": "9000000001",
                             "kind": "Work"})


@unittest.skipIf(kit.skip_browser(), "browser tests disabled")
class JioMartAddressProof(_AddressProof, _WindowsKeys, unittest.TestCase):
    store = "jiomart"

    def check_added(self, a):
        self.assertEqual(a, {"house": "Second Floor, AB-12C", "area": "Samplepur Road, Testapuri", "landmark": "Near Sample Park",
                             "name": "Testraj Singh", "phone": "9000000001", "kind": "Work"})

    # 28 Dec 2026 (client report, Windows: "jiomart mein address nhi le raha"): the account had no delivery address
    # selected, so JioMart's header read 'Location ⌄ MUMBAI, MAHARASHTRA, 400...' (no Home/Work label) and the cart showed
    # 'Add Address'. The step stopped with "shows no delivery-address chooser in the header" and never reached its own
    # 'Add new address' map flow.
    def test_location_header_without_saved_address_adds_the_chosen_one(self):
        self._ok("location_new")
        added = page("window.added")
        self.assertEqual(len(added), 1, added)
        self.check_added(added[0])

    def test_location_header_selects_the_saved_chosen_address(self):
        self._ok("location_saved")
        self.assertEqual(page("window.added"), [])

    def test_location_panel_with_only_its_search_box_adds_the_chosen_one(self):
        self._ok("location_search")
        self.assertEqual(len(page("window.added")), 1)

    # 30 Dec 2026 (live, JioMart test profile, log 13:04:09): JioMart's 'Do you want this order at your current
    # location?' modal stopped the step with "JioMart's address search box did not open".
    def _modal(self, scenario, answers, added):
        self._ok(scenario)
        self.assertEqual(page("window.modalAnswers"), answers)
        self.assertFalse(page("window.modalClosed"))  # its X is never pressed
        self.assertEqual(len(page("window.added")), added)

    def test_location_modal_after_add_new_address_answers_no_and_adds_the_chosen_one(self):
        self._modal("missing&m=add&mcur=other", ["no"], 1)
        self.check_added(page("window.added")[0])

    def test_location_modal_over_the_cart_answers_no_then_adds_the_chosen_one(self):
        self._modal("missing&m=load&mcur=other", ["no"], 1)

    def test_location_modal_over_the_cart_answers_no_then_selects_the_saved_one(self):
        self._modal("saved&m=load&mcur=other", ["no"], 0)

    def test_location_modal_showing_the_chosen_address_answers_yes(self):
        for where in ("add", "load"):
            with self.subTest(where=where):
                self._modal(f"missing&m={where}&mcur=chosen", ["yes"], 0)

    def test_location_modal_other_house_in_the_same_pin_answers_no(self):
        self._modal("missing&m=add&mcur=samepin", ["no"], 1)


@unittest.skipIf(kit.skip_browser(), "browser tests disabled")
class RelianceAddressProof(_AddressProof, unittest.TestCase):
    store = "reliance"

    def check_added(self, a):
        self.assertEqual((a["name"], a["mobile"], a["pincode"], a["house"], a["area"], a["landmark"], a["city"], a["state"]),
                         ("Testraj Singh", "9000000001", "110001", "Second Floor, AB-12C", "Samplepur Road, Testapuri",
                          "Near Sample Park", "New Delhi", "Delhi"))

    def test_other_address_with_the_same_pin_is_not_taken_for_the_chosen_one(self):
        """The account delivers to another house in the same PIN and also has the chosen address saved: the chosen one
        must be selected (the final-page guard would stop the run otherwise)."""
        self._ok_samepin()

    def _ok_samepin(self):
        engine, error = run_step("reliance", "samepin")
        self.assertIsNone(error, error)
        self.assertIn("AB-12C", delivering())
        self.assertEqual(page("window.added"), [])


for _cls in (AmazonAddressProof, FlipkartAddressProof, JioMartAddressProof, RelianceAddressProof):
    _apply_xfail(_cls)
del _cls


if __name__ == "__main__":
    unittest.main()
