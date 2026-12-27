"""18 Dec 2026 scraper benchmark findings: units glued to numbers, misleading 'related' picks, accessories as related,
and Reliance without the wider retry."""
import sys, unittest
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
import tests_support  # noqa: F401,E402
from product_query import matches_query, related_score, same_model_series, is_add_on_listing, glue_units  # noqa: E402
import scraper_registry  # noqa: E402


class ScraperMatching1218(unittest.TestCase):
    def test_units(self):
        self.assertTrue(matches_query("power bank 10000mah", "boAt 10000 mAh 22.5 W Power Bank"))
        self.assertTrue(matches_query("vivo t4 lite 128gb", "Vivo T4 Lite 5G (Prism Blue, 4GB, 128 GB)"))
        self.assertEqual(glue_units("128 GB 6.7 inch"), "128gb 6.7inch")

    def test_related_same_series(self):
        self.assertFalse(same_model_series("samsung galaxy m06", "SAMSUNG Galaxy A57 5G (8GB RAM, 256GB)"))
        self.assertTrue(same_model_series("samsung galaxy m06", "Samsung Galaxy M16 5G"))
        self.assertTrue(same_model_series("vivo t4 lite", "Vivo T5 Lite 5G 128 GB"))
        self.assertTrue(same_model_series("iphone 16", "Apple iPhone 17"))   # no letter+number code: not restricted
        self.assertTrue(same_model_series("cables", "USB Cable"))

    def test_accessory_never_related(self):
        self.assertTrue(is_add_on_listing("redmi a5", "Tech4GSM Battery For Redmi A5 4G BP5E 5200mAh"))
        self.assertFalse(is_add_on_listing("redmi a5", "REDMI A5 (Jaisalmer Gold, 64 GB)"))

    def test_existing_rules_kept(self):
        self.assertFalse(matches_query("galaxy s24", "Samsung Galaxy S23"))
        self.assertTrue(matches_query("CABLES", "Portronics USB Cable"))
        self.assertGreaterEqual(related_score("vivo t4 lite", "Vivo T5 Lite 5G"), scraper_registry.MIN_RELATED_SCORE)

    def test_reliance_gets_the_wider_retry(self):
        self.assertIn("reliance", scraper_registry.WIDER_RETRY_STORES)


class NonPhonePlurals(unittest.TestCase):
    """18 Dec 2026 (live): 'usb cables' was a PHONE search: Flipkart's 40 grid cards were all dropped (0 read)."""
    def test_plurals_and_accessories_are_non_phone(self):
        from product_query import non_phone_category
        for q, cat in [("cables", "cable"), ("usb cables", "cable"), ("chargers", "charger"), ("tempered glass", "tempered glass"),
                       ("phone cases", "case")]:
            self.assertEqual(non_phone_category(q), cat, q)
        for q in ("vivo t4 lite", "iphone 16", "samsung galaxy m06", "ai+ pulse 2", "redmi a5"):
            self.assertIsNone(non_phone_category(q), q)


if __name__ == "__main__":
    unittest.main()
