"""Live product details: extractors tested on SYNTHETIC pages (tests_data/: hand-written, only the structure each
extractor reads, all values made up). No network. Every expected value below is the made-up value in the page."""

import tests_support  # noqa: F401  (API token for the Flask test client)
import json
import unittest
from pathlib import Path
from unittest.mock import patch

import product_details as pd

DATA = Path(__file__).resolve().parent / "tests_data"


class AmazonTests(unittest.TestCase):
    def setUp(self):
        self.out = pd.extract_amazon((DATA / "amazon_pdp.html").read_text(encoding="utf-8"))

    def test_offers_are_the_pages_offer_cards(self):
        types = [o["type"] for o in self.out["bank_offers"]]
        self.assertEqual(types, ["Cashback", "No Cost EMI", "Bank Offer"])
        self.assertIn("₹500.00 cashback", self.out["bank_offers"][0]["text"])
        self.assertEqual(self.out["other_offers"][0]["type"], "More Offers")

    def test_delivery_colour_seller_specs(self):
        self.assertEqual(self.out["delivery"], {"standard": "Friday, 1 January", "fastest": "Today 7 am - 9 am"})
        self.assertEqual(self.out["colour"], "Black")
        self.assertEqual(self.out["seller"], "Test Seller")
        self.assertIn("Brand: Test", self.out["specs"])

    def test_no_quantity_dropdown_means_not_available(self):
        self.assertIsNone(self.out["max_quantity"])  # page only has a hidden quantity=1


class FlipkartTests(unittest.TestCase):
    def setUp(self):
        self.out = pd.extract_flipkart((DATA / "flipkart_pdp.html").read_text(encoding="utf-8"))

    def test_bank_offers_from_bank_offer_grid(self):
        first = self.out["bank_offers"][0]
        self.assertEqual((first["bank"], first["card"], first["discount"]),
                         ("Test Bank", "Credit Card • Includes cashback", "₹1,500 off"))
        self.assertIn("₹500 cashback + ₹1,000 instant discount", first["text"])
        keys = [(o["bank"], o["card"], o["discount"]) for o in self.out["bank_offers"]]
        self.assertEqual(len(keys), len(set(keys)))  # duplicates removed

    def test_delivery_seller_colour_model(self):
        self.assertEqual(self.out["delivery"]["standard"], "Friday, 1 Jan")
        self.assertEqual(self.out["seller"], "Test Seller")
        self.assertEqual(self.out["colour"], "Alpha Blue")
        self.assertEqual(self.out["model"], "Test Phone X 5G TP0001")
        self.assertIn("SIM Type: Dual Sim", self.out["specs"])
        self.assertIsNone(self.out["max_quantity"])


class JioMartTests(unittest.TestCase):
    def test_product_api_fields(self):
        out = pd.extract_jiomart(json.loads((DATA / "jiomart_product.json").read_text(encoding="utf-8")))
        self.assertEqual(out["colour"], "Blue")
        self.assertEqual(out["max_quantity"], 5)
        self.assertTrue(out["in_stock"])
        self.assertEqual(len(out["specs"]), len(set(out["specs"])))
        self.assertIsNone(out["delivery"])
        self.assertIsNone(out["bank_offers"])


class ApiTests(unittest.TestCase):
    def setUp(self):
        from app import app
        app.config.update(TESTING=True)
        self.client = tests_support.use_authed_client(app).test_client()
        pd._cache.clear()

    def test_rejects_link_from_another_site(self):
        r = self.client.get("/api/product-details", query_string={"store": "amazon", "url": "https://evil.example/dp/X"})
        self.assertEqual(r.status_code, 400)

    def test_returns_real_fields_and_missing_list(self):
        html = (DATA / "flipkart_pdp.html").read_text(encoding="utf-8")
        with patch.object(pd, "_fetch_flipkart", return_value=html):
            r = self.client.get("/api/product-details", query_string={
                "store": "flipkart", "url": "https://www.flipkart.com/test-phone-x/p/itm0000000000000?pid=MOBTEST000000000"})
        body = r.get_json()
        self.assertEqual(r.status_code, 200)
        self.assertEqual(body["fields"]["seller"], "Test Seller")
        self.assertIn("max_quantity", body["missing"])
        self.assertEqual(body["source"], "live product page")

    def test_fetch_failure_is_reported_not_hidden(self):
        with patch.object(pd, "_fetch_amazon", side_effect=RuntimeError("timeout")):
            body = self.client.get("/api/product-details", query_string={
                "store": "amazon", "url": "https://www.amazon.in/dp/B0TEST0000"}).get_json()
        self.assertIn("timeout", body["error"])
        self.assertTrue(all(v is None for v in body["fields"].values()))

    def test_croma_says_not_available(self):
        body = self.client.get("/api/product-details", query_string={
            "store": "croma", "url": "https://www.croma.com/x/p/100001"}).get_json()
        self.assertIn("JavaScript", body["note"])


if __name__ == "__main__":
    unittest.main()
