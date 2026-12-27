"""Official-store scrapers (vivo, OPPO, Mi, Apple) on SYNTHETIC store responses (tests_data/official_stores: hand-written
pages / JSON holding only the keys each scraper reads, all products and prices made up).

These are parser tests, not proof that the stores are reachable today. The live check
runs only with SALEFOX_LIVE_TESTS=1 (it hits the real stores).
"""
import json
import os
import re
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

import tests_support  # noqa: F401

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE / "scrapers"))
import official_stores as os_  # noqa: E402

FIX = HERE / "tests_data" / "official_stores"


def fixture(name):
    return (FIX / name).read_text(encoding="utf-8")


class FakeResponse:
    def __init__(self, text, status=200):
        self.text, self.status_code = text, status

    def json(self):
        return json.loads(self.text)


def fake_get(self, url, **kw):
    if "shop.vivo.com" in url:
        return FakeResponse(fixture("vivo_phone.html"))
    if "oppo.com/in/smartphones" in url:
        return FakeResponse(fixture("oppo_smartphones.html"))
    if "buy.mi.com" in url:
        return FakeResponse(fixture("mi_search.json"))
    m = re.search(r"buy-iphone/(iphone-[a-z0-9-]+)", url)
    if m:
        return FakeResponse(fixture(f"apple_{m.group(1)}.html"))
    if url.rstrip("/").endswith("/in/shop/buy-iphone"):
        return FakeResponse(fixture("apple_buy_iphone.html"))
    raise AssertionError(f"unexpected URL {url}")


def fake_post(self, url, **kw):
    assert "list/price" in url
    return FakeResponse(fixture("oppo_price.json"))


@patch("requests.Session.get", fake_get)
@patch("requests.Session.post", fake_post)
class RecordedStoreTests(unittest.TestCase):
    def check_products(self, products, brand):
        self.assertTrue(products)
        for p in products:
            self.assertGreater(p["price_num"], 1000)
            self.assertEqual(p["source_type"], "live_store_data")
            self.assertTrue(p["url"].startswith("https://"))
            self.assertTrue(p["scraped_at"])
            self.assertNotIn("rating", p)  # no invented ratings
            self.assertEqual(p["brand"], brand)

    def test_vivo_sells_x9_not_z1_lite(self):
        self.check_products(os_.scrape_vivo("vivo test x9"), "vivo")
        self.assertEqual(os_.scrape_vivo("vivo test z1 lite"), [])  # not on vivo's own store: NO_MATCH, not a fake price

    def test_vivo_x9_pro_max_price(self):
        titles = {p["title"]: p["price_num"] for p in os_.scrape_vivo("vivo test x9")}
        self.assertEqual(titles.get("vivo Test X9 Pro Max 12GB+256GB Black"), 14499.0)

    def test_oppo_skus_with_now_price(self):
        products = os_.scrape_oppo("oppo test phone x7")
        self.check_products(products, "OPPO")
        blue = [p for p in products if p["title"] == "Test Phone X7 5G Alpha Blue 8+256 GB"]
        self.assertEqual(blue[0]["price_num"], 14499.0)  # nowPrice, not the ₹16,999 MRP
        self.assertEqual(blue[0]["mrp_num"], 16999.0)

    def test_mi_test_phone_x(self):
        products = os_.scrape_mi("test phone x")
        self.check_products(products, "Xiaomi")
        self.assertIn(("Test Phone X 5G", 12999.0), [(p["title"], p["price_num"]) for p in products])

    def test_apple_live_prices_only(self):
        products = os_.scrape_apple("iphone 91")
        self.check_products(products, "Apple")
        self.assertTrue(all(p["price_num"] == 12999.0 for p in products if p["title"].startswith("Apple iPhone 91 (")))
        self.assertTrue(all(p["in_stock"] is None for p in products))  # stock unknown on this page: not assumed
        self.assertFalse(any("iPhone 93" in p["title"] for p in products))

    def test_apple_storage_in_titles(self):
        titles = [p["title"] for p in os_.scrape_apple("iphone 93 pro max")]
        self.assertIn("Apple iPhone 93 Pro Max (Silver, 256 GB)", titles)


class StatusModelTests(unittest.TestCase):
    def test_classification(self):
        from scraper_registry import classify_error, result_status
        self.assertEqual(classify_error(os_.StoreError("BLOCKED_BY_STORE", "x")), "BLOCKED_BY_STORE")
        self.assertEqual(classify_error(RuntimeError("Reliance Digital blocked automated access (HTTP 403 'Access Denied')")), "BLOCKED_BY_STORE")
        self.assertEqual(classify_error(RuntimeError("Read timed out")), "STORE_NOT_REACHABLE")
        self.assertEqual(classify_error(RuntimeError("HTTP 429")), "RATE_LIMITED")
        self.assertEqual(classify_error(ValueError("JSONDecodeError")), "PARSE_ERROR")
        self.assertEqual(result_status([]), "NO_MATCH")
        self.assertEqual(result_status([{"_match": "related"}]), "RELATED_ONLY")
        self.assertEqual(result_status([{"_match": "exact"}]), "SUCCESS")

    def test_http_errors_map_to_status(self):
        for code, status in ((403, "BLOCKED_BY_STORE"), (429, "RATE_LIMITED"), (503, "TEMPORARY_ERROR")):
            with self.assertRaises(os_.StoreError) as ctx:
                os_._check(FakeResponse("", code))
            self.assertEqual(ctx.exception.status, status)


@unittest.skipUnless(os.environ.get("SALEFOX_LIVE_TESTS") == "1", "live store test (set SALEFOX_LIVE_TESTS=1)")
class LiveStoreTests(unittest.TestCase):
    def test_live_each_store_returns_priced_products(self):
        for fn, q in ((os_.scrape_vivo, "vivo x500"), (os_.scrape_oppo, "oppo reno16"), (os_.scrape_mi, "redmi note 15"),
                      (os_.scrape_apple, "iphone 17")):
            with self.subTest(store=fn.__name__):
                self.assertTrue(fn(q))


if __name__ == "__main__":
    unittest.main()
