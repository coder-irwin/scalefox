"""17 Dec 2026 21:46 live: the client's 'CABLES' / 'USB CABLES' searches kept 0 cable listings on Flipkart, Croma and
Reliance because the search word had to appear exactly ('cables' never matched a title saying 'Cable')."""
import sys, unittest
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
from product_query import matches_query, related_score


class PluralSearchTests(unittest.TestCase):
    def test_plural_search_finds_singular_titles(self):
        self.assertTrue(matches_query("CABLES", "Portronics Konnect B Micro USB Cable 3.0 A 1 m"))
        self.assertTrue(matches_query("USB CABLES", "Ambrane USB Type C Cable 1.5 m"))
        self.assertTrue(matches_query("batteries", "Duracell Battery AA"))
        self.assertEqual(related_score("usb cables", "Boat USB Cable"), 1.0)

    def test_singular_search_finds_plural_titles(self):
        self.assertTrue(matches_query("cable", "Pack of 2 Cables USB"))

    def test_models_and_other_products_stay_exact(self):
        self.assertFalse(matches_query("galaxy s24", "Samsung Galaxy S23"))
        self.assertFalse(matches_query("cables", "Portronics Charger 20W"))
        self.assertFalse(matches_query("iphone 17", "Apple iPhone 16"))


if __name__ == "__main__":
    unittest.main()
