"""16 Dec 2026 (bug #47): results were one shared file per store, so two people searching different phones at the same
time overwrote each other. Now each query has its own result; the products route takes ?query=. Nothing is contacted."""
import threading, time, unittest
from unittest.mock import patch
import tests_support  # noqa: F401
import app as appmod
from app import app


class PerQueryResultsTests(unittest.TestCase):
    def setUp(self):
        self.client = tests_support.use_authed_client(app).test_client()

    def test_two_queries_keep_their_own_results(self):
        def fake(slug, payload, progress_callback=None):
            return [{"title": f"{payload['query']} phone", "price": 1, "price_num": 1, "url": f"https://x/{payload['query']}"}]
        with patch.object(appmod, "run_scraper", fake), patch.object(appmod, "SCRAPE_SLOT_WAIT_SECONDS", 5.0):
            for q in ("redmi note 15", "samsung galaxy m06"):
                self.assertEqual(self.client.post("/api/brands/croma/scrape", json={"query": q}).status_code, 202)
                for _ in range(40):
                    if appmod.jobs["croma"]["status"] != "running":
                        break
                    time.sleep(0.1)
        a = self.client.get("/api/brands/croma/products?query=redmi%20note%2015").get_json()
        b = self.client.get("/api/brands/croma/products?query=samsung%20galaxy%20m06").get_json()
        self.assertEqual([p["title"] for p in a["products"]], ["redmi note 15 phone"])  # not overwritten by the later search
        self.assertEqual([p["title"] for p in b["products"]], ["samsung galaxy m06 phone"])
        self.assertEqual(self.client.get("/api/brands/croma/products?query=never%20searched").get_json()["products"], [])


if __name__ == "__main__":
    unittest.main()
