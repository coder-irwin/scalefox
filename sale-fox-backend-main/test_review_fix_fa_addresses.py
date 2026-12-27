"""Edge-case review fix FA-1 (R1-3 / R2-1 / R5-F1, P0): delivery_addresses.matches must not read the house number out
of the PIN, the phone number or a price, and must compare house numbers as WHOLE tokens.

Each negative case below returned True on the old code (a different flat with the same PIN was taken for the chosen
address by the store pickers and by review_guard's final-page check); the positive cases are the existing true
positives and the separator-insensitive forms (AB-12C == AB 12C == AB12C)."""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "automation"))

import delivery_addresses as da  # noqa: E402


def addr(house, pin):
    return {"house": house, "pincode": pin, "label": f"Chosen ({pin})"}


class WrongAddressIsNotTakenForTheChosenOne(unittest.TestCase):
    """Old code: every one of these was True."""

    def test_house_number_inside_the_pin(self):
        self.assertFalse(da.matches(addr("House 100, MG Road", "110001"),
                                    "Someone Else, Flat 7, Other Lane, New Delhi 110001"))
        self.assertFalse(da.matches(addr("Flat 40", "400001"), "X, Flat 7, Fort, Mumbai 400001"))
        self.assertFalse(da.matches(addr("12", "122001"), "House 45, Gurgaon 122001"))

    def test_house_number_inside_the_phone(self):
        self.assertFalse(da.matches(addr("Flat 12, Green Towers", "560034"),
                                    "Ravi K, Flat 21, Blue Heights, Koramangala, Bengaluru 560034 "
                                    "Phone number: 9000012000"))
        self.assertFalse(da.matches(addr("12, Sector 5", "201301"), "House 45, Sector 9, Noida 201301, +91 90000 12000"))
        self.assertFalse(da.matches(addr("Flat 11, Sunrise Apts", "110011"),
                                    "Flat 45, Sunrise Apts, 110011, Mobile 98xxxxxx11"))

    def test_house_number_inside_a_price(self):
        self.assertFalse(da.matches(addr("12, Sector 5", "201301"), "House 45, Noida 201301, Order total ₹1,12,999"))

    def test_house_number_is_a_whole_token(self):
        self.assertFalse(da.matches(addr("12, Sector 21", "122001"), "B-125, Sector 21, Gurgaon 122001"))
        self.assertFalse(da.matches(addr("12, Sector 21", "122001"), "B-12, Sector 21, Gurgaon 122001"))
        self.assertFalse(da.matches(addr("Flat 40", "400001"), "X, Flat 4, Fort, Mumbai 400001"))
        self.assertFalse(da.matches(addr("Flat 4", "400001"), "X, Flat 40, Fort, Mumbai 400001"))
        self.assertFalse(da.matches(addr("Rose Villa", "110001"), "Primrose Villa, Delhi 110001"))

    def test_house_numbers_keep_their_order(self):
        self.assertFalse(da.matches(addr("House 12, Sector 21", "110001"), "House 21, Sector 12, Delhi 110001"))


class SameAddressStillMatches(unittest.TestCase):
    def test_separators_inside_a_token_do_not_matter(self):
        for chosen in ("AB-12C", "AB 12C", "AB12C"):
            for shown in ("Flat AB-12C, Delhi 110001", "Flat AB 12C, Delhi 110001", "Flat AB12C, Delhi 110001"):
                self.assertTrue(da.matches(addr(chosen, "110001"), shown), (chosen, shown))

    def test_existing_true_positives(self):
        a = addr("Second Floor, AB-12C, Village Samplepur", "110001")
        self.assertTrue(da.matches(a, "Example Tradenet | SECOND FLOOR, AB-12C, VILLAGE SAMPLEPUR, Testapuri, "
                                      "New Delhi, Delhi, 110001"))
        self.assertTrue(da.matches(a, "Example WORK Second floor Samplepur road testapuri AB-12C, testapuri, MJ 280, "
                                      "New Delhi 110001"))
        self.assertTrue(da.matches(addr("2nd Floor, AB-12C", "110001"),
                                   "Second floor Samplepur road testapuri AB-12C, New Delhi 110001 9000000001"))
        self.assertTrue(da.matches(addr("C-4/12", "110001"), "C-4/12, Delhi 110001"))
        self.assertTrue(da.matches(addr("Flat 40", "400001"), "X, Flat 40, Fort, Mumbai 400001, 9000012000"))
        self.assertTrue(da.matches(addr("H.No. 12", "110001"), "H.No.12, Delhi 110001"))
        self.assertTrue(da.matches(addr("B-12 Floor 3", "110001"), "B-12, 3rd Floor, Delhi 110001"))
        self.assertTrue(da.matches(addr("Rose Villa", "110001"), "Rose Villa, Delhi 110001"))

    def test_other_pin_never_matches(self):
        self.assertFalse(da.matches(addr("AB-12C", "110001"), "AB-12C, Delhi 110003"))


class PinlessHouseCheck(unittest.TestCase):
    """same_house is the PIN-less half (Flipkart's product-page chooser shows no PIN)."""

    def test_whole_token(self):
        self.assertTrue(da.same_house(addr("AB-12C", ""), "Testraj, AB 12C, Samplepur Road"))
        self.assertFalse(da.same_house(addr("12", ""), "Other, B-125, Samplepur Road"))
        self.assertFalse(da.same_house(addr("Flat 12", ""), "Other, Flat 7, 9000012000"))


class FinalPageGuardUsesTheFixedMatch(unittest.TestCase):
    """review_guard.address_mismatch is the last safety net; it used to pass these."""

    def test_final_page_with_another_flat_in_the_same_pin_stops(self):
        import review_guard
        page = "Delivering to Ravi K\nFlat 21, Blue Heights, Koramangala, Bengaluru 560034\nPhone: 9000012000\nPayment"
        self.assertIsNotNone(review_guard.address_mismatch(page, addr("Flat 12, Green Towers", "560034")))
        page = "Delivering to X\nFlat 7, Fort, Mumbai 400001\nPayment"
        self.assertIsNotNone(review_guard.address_mismatch(page, addr("Flat 40", "400001")))
        page = "Delivering to X\nFlat 40, Fort, Mumbai 400001\nPayment"
        self.assertIsNone(review_guard.address_mismatch(page, addr("Flat 40", "400001")))


if __name__ == "__main__":
    unittest.main()
