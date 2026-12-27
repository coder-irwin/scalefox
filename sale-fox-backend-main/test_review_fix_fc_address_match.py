"""27 Dec 2026 (edge-case review R4-F2): vivo / OPPO / Mi must never take ANOTHER saved flat for the chosen address.

Before the fix the three adapters compared the house line as a substring of the store's text ('Test Building, Flat 1'
was found inside 'Test Building, Flat 12') and "the same address in other words" by house numbers alone, in any order
('Flat 12, Sector 5' was taken for 'Plot 5, Sector 12'). Now delivery_addresses.matches decides the house numbers (whole
tokens, in order, PIN / phone blanked) and the other words are compared as whole words (brand_checkout.saved_address).
Pure functions: no browser, no store, nothing is contacted. The positive cases the replica tests rely on ('1, T. Bldg,
Testpur', 'Flr 2, Blk T-1', 'Flat No 1, Test Bldg') must still match."""
import sys
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE)); sys.path.insert(0, str(HERE / "automation"))
import tests_support  # noqa: F401,E402
from brand_checkout.oppo import OppoAdapter  # noqa: E402
from brand_checkout.vivo import VivoAdapter  # noqa: E402
from brand_checkout.xiaomi import XiaomiAdapter  # noqa: E402

FLAT_1 = {"name": "Test Person", "mobile": "9000000051", "house": "Test Building, Flat 1", "area": "Test Road, Testpur",
          "pincode": "110001"}
FLAT_12_SECTOR_5 = {"name": "Test Person", "mobile": "9000000051", "house": "Flat 12, Sector 5", "area": "Testpur",
                    "pincode": "110001"}


def vivo_row(street, pin="110001"):
    return {"name": "Test Person", "street": street, "pincode": pin, "place": "Delhi Delhi"}


def oppo_item(location):
    return {"name": "Test Person", "tel": "+91 9000000051", "location": location, "active": False}


def mi_card(text):
    return {"name": "Test Person", "text": text}


class NearMissFlatIsNotTheChosenAddress(unittest.TestCase):
    """'Flat 1' must not pick the saved 'Flat 12' at the same PIN (substring match before the fix)."""

    def test_vivo(self):
        row = vivo_row("Test Building, Flat 12, Test Road, Testpur")
        self.assertFalse(VivoAdapter.address_matches(FLAT_1, row))
        self.assertFalse(VivoAdapter.same_place(FLAT_1, row))
        self.assertTrue(VivoAdapter.address_matches(FLAT_1, vivo_row("Test Building, Flat 1, Test Road, Testpur")))

    def test_oppo(self):
        item = oppo_item("Test Road, Testpur, Test Building, Flat 12, Central, Delhi, 110001")
        self.assertEqual(OppoAdapter.address_matches(item, FLAT_1), 0)
        self.assertFalse(OppoAdapter.same_place(item, FLAT_1))
        self.assertGreater(OppoAdapter.address_matches(
            oppo_item("Test Road, Testpur, Test Building, Flat 1, Central, Delhi, 110001"), FLAT_1), 0)

    def test_mi(self):
        card = mi_card("Test Building, Flat 12, Test Road, Testpur 110001 TESTPUR DELHI")
        self.assertFalse(XiaomiAdapter.address_matches(card, FLAT_1))
        self.assertFalse(XiaomiAdapter.same_place(card, FLAT_1))
        self.assertTrue(XiaomiAdapter.address_matches(mi_card("Test Building, Flat 1, Test Road, Testpur 110001 TESTPUR"),
                                                      FLAT_1))


class SameNumbersInAnotherPlaceAreNotTheChosenAddress(unittest.TestCase):
    """'Flat 12, Sector 5' must not pick the saved 'Plot 5, Sector 12' (numbers compared as a set before the fix)."""

    def test_vivo(self):
        self.assertFalse(VivoAdapter.same_place(FLAT_12_SECTOR_5, vivo_row("Plot 5, Sector 12, Testpur")))
        self.assertFalse(VivoAdapter.address_matches(FLAT_12_SECTOR_5, vivo_row("Plot 5, Sector 12, Testpur")))

    def test_oppo(self):
        item = oppo_item("Testpur, Plot 5, Sector 12, Central, Delhi, 110001")
        self.assertFalse(OppoAdapter.same_place(item, FLAT_12_SECTOR_5))
        self.assertEqual(OppoAdapter.address_matches(item, FLAT_12_SECTOR_5), 0)

    def test_mi(self):
        card = mi_card("Plot 5, Sector 12, Testpur 110001 TESTPUR DELHI")
        self.assertFalse(XiaomiAdapter.same_place(card, FLAT_12_SECTOR_5))
        self.assertFalse(XiaomiAdapter.address_matches(card, FLAT_12_SECTOR_5))


class HouseNumberInsideThePinOrPhoneIsNotAMatch(unittest.TestCase):
    """House '12' must not be 'found' in the PIN 122001 or the mobile 9000012000"""

    def test_all_three(self):
        a = {"name": "Test Person", "house": "12", "area": "Testpur", "pincode": "122001"}
        self.assertFalse(VivoAdapter.same_place(a, vivo_row("Testpur 9000012000", "122001")))
        self.assertFalse(OppoAdapter.same_place(oppo_item("Testpur, Gurugram, Haryana, 122001"), a))
        self.assertFalse(XiaomiAdapter.same_place(mi_card("Testpur 9000012000 122001 GURUGRAM HARYANA"), a))


class OtherWordsForTheSameAddressStillMatch(unittest.TestCase):
    """The 'already saved in other words' cases the add-address replicas use (no second copy is added)."""

    def test_vivo_short_form(self):
        a = {"name": "Test Person", "house": "Flat 1, Test Building", "area": "Test Road, Testpur", "pincode": "110001"}
        self.assertTrue(VivoAdapter.same_place(a, vivo_row("1, T. Bldg, Testpur")))

    def test_oppo_abbreviations(self):
        a = {"house": "Floor 2, Block T-1, Test Village", "area": "Testpur Road, Testnagar", "pincode": "110001"}
        self.assertTrue(OppoAdapter.same_place(oppo_item("Testpur Rd, Flr 2, Blk T-1, Central, Delhi, 110001"), a))
        self.assertGreater(OppoAdapter.address_matches(
            oppo_item("Testpur Road, Testnagar, Floor 2, Block T-1, Test Village, Delhi, 110001"), a), 0)

    def test_mi_flat_no(self):
        a = {"name": "Test Person", "house": "Flat 1, Test Building", "area": "Test Road", "pincode": "110001"}
        self.assertTrue(XiaomiAdapter.same_place(mi_card("Flat No 1, Test Bldg 110001 TESTPUR DELHI"), a))

    def test_compound_house_number_written_apart(self):
        a = {"name": "Test Person", "house": "Second Floor, AB-12C, Village Samplepur", "area": "Samplepur Road, Testapuri",
             "pincode": "110001"}
        self.assertTrue(VivoAdapter.address_matches(a, vivo_row("Second Floor, AB 12C, Village Samplepur, Samplepur Road, "
                                                                "Testapuri")))
        self.assertFalse(VivoAdapter.address_matches(a, vivo_row("Second Floor, AB-12, Village Samplepur, Samplepur Road, "
                                                                 "Testapuri")))


if __name__ == "__main__":
    unittest.main()
