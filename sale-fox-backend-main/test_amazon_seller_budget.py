"""16 Dec 2026 (bug #46): Amazon search took ~2.5 min because up to 30 seller pages were fetched with no time limit.
Enrichment now fills what comes back within the budget and the search goes on. Nothing is contacted."""
import sys, time, unittest
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
import tests_support  # noqa: F401,E402


class SellerBudgetTests(unittest.TestCase):
    def test_slow_seller_pages_do_not_hold_the_search(self):
        from scrapers.brand_scrapers.amazon import amazon_scraper as az
        def fetch(asin):
            if asin.endswith("slow"):
                time.sleep(3)
            return f"Seller of {asin}"
        results = [{"asin": "A1", "seller": ""}, {"asin": "A2slow", "seller": "Amazon Verified"}, {"asin": "A3", "seller": "Known Ltd"}]
        t0 = time.time()
        filled = az.enrich_sellers(results, budget=1.0, fetch=fetch)
        self.assertLess(time.time() - t0, 2.5)
        self.assertEqual(filled, 1)
        self.assertEqual(results[0]["seller"], "Seller of A1")
        self.assertEqual(results[1]["seller"], "Amazon Verified")  # not back in time: unchanged, search not held
        self.assertEqual(results[2]["seller"], "Known Ltd")

    def test_only_the_first_items_are_enriched(self):
        from scrapers.brand_scrapers.amazon import amazon_scraper as az
        results = [{"asin": f"A{i}", "seller": ""} for i in range(40)]
        filled = az.enrich_sellers(results, budget=5.0, max_items=5, fetch=lambda a: "S")
        self.assertEqual(filled, 5)


if __name__ == "__main__":
    unittest.main()
