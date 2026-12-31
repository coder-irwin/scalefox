"""31 Dec 2026 (owner: PRD 3.1 bank offers on every store). The answers below are the stores' own answers seen live on
31 Dec 2026, trimmed to the fields the app reads. No store is contacted (requests / sessions are mocked)."""
import sys, unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent
sys.path[:0] = [str(ROOT), str(ROOT / "automation")]
import tests_support  # noqa: F401,E402
import price_breakdown as PB  # noqa: E402
import brand_offers as BO  # noqa: E402


class _R:
    def __init__(self, code, body):
        self.status_code, self._b = code, body

    def json(self):
        return self._b


class ParseOffer(unittest.TestCase):
    def test_croma_cart_value_minimum(self):
        o = PB.parse_offer({"type": "Bank offer", "bank": "IDFC Bank", "card": "Credit Card (EMI)", "discount": "₹750",
                            "text": "Instant discount of Rs.750 on IDFC Bank Credit Card EMI transaction for cart value above Rs.1,00,000."},
                           14999.0)
        self.assertEqual(o["min_order"], 100000.0)
        self.assertFalse(o["applicable"])  # a ₹14,999 phone never gets it

    def test_flat_rs_offer_is_not_its_minimum_order(self):
        # seen live (JioMart Galaxy S25, ₹76,999): read as a ₹50,000 saving before
        o = {"type": "Bank offer", "bank": "AUBL", "card": "Credit Card", "discount": "",
             "text": "Flat Rs. 3000 Instant Discount with AU Bank Credit Card Full Swipe (on orders of ₹50,000 or more)"}
        p = PB.parse_offer(o, 76999.0)
        self.assertEqual((p["saving"], p["min_order"], p["applicable"]), (3000.0, 50000.0, True))
        self.assertFalse(PB.parse_offer(o, 40000.0)["applicable"])

    def test_uncapped_percentage_is_listed_not_counted(self):
        o = PB.parse_offer({"type": "Bank offer", "bank": "SBI Bank Credit", "discount": "10%",
                            "text": "10% Instant Discount on SBI Bank Credit Card Txns (up to; cap in store T&C)"}, 32999.0)
        self.assertIsNone(o["saving"])
        self.assertFalse(o["applicable"])
        self.assertIn("not counted", o["note"])

    def test_store_terms_offer_is_listed_not_counted(self):
        o = PB.parse_offer({"type": "Store offer", "discount": "", "text": "Get up to ₹2000 off on your first purchase",
                            "no_saving": True, "why": "first purchase on Samsung.com only: not counted"}, 111499.0)
        self.assertIsNone(o["saving"])
        self.assertIn("first purchase", o["note"])


class JioMart(unittest.TestCase):
    def test_offers_from_jiomarts_own_call(self):
        session = mock.MagicMock()

        def get(url, params=None, **_k):
            if "/sizes" in url:
                return _R(200, {"sellable": True, "sizes": [{"value": "OS", "is_available": True, "seller_identifiers": ["494423029"]}]})
            if "get-plans" in url:
                self.assertEqual((params["cat_id"], params["brand_id"], params["sku"]), (12530, 69155, "494423029"))
                return _R(200, {"jioonepay_offers": [
                    {"bankCode": "IDBI", "paymentMethod": "CC", "discountType": "Instant Discount", "offerPercentage": 15,
                     "offerCapping": 150, "minCartAmount": 599,
                     "offerDesc": "IDBI Credit Card Offer: Flat 15% upto Rs 150 on Minimum Order Value of Rs 599."},
                    {"bankCode": "SBI", "paymentMethod": "CC", "discountType": "Cashback", "offerPercentage": 5,
                     "offerCapping": 250, "minCartAmount": 1,
                     "offerDesc": "Reliance SBI Card offer: 5% Cashback up to Rs. 250 On Reliance SBI Card.T&C Apply"}]})
            return _R(200, {"brand": {"uid": 69155}, "categories": [{"uid": 12530}],
                            "attributes": {"vertical-code": "ELECTRONICS"}})
        session.get.side_effect = get
        session.post.return_value = _R(200, {"items": [{"price": {"effective": 79900.0}}]})

        class S:
            def __init__(self, pincode=None):
                self.session = session

            def verify_live_stock(self):
                pass
        fake = mock.MagicMock(BASE_URL="https://www.jiomart.com")
        fake.__dict__["S"] = S
        with mock.patch.dict(sys.modules, {"jiomart_scraper": fake}), \
                mock.patch("delivery_addresses.search_pincode", return_value="110058"):
            offers, price = PB._jiomart_api_offers("https://www.jiomart.com/product/sample-phone-mhxt4s-1", 79900)
        self.assertEqual(price, 79900.0)
        self.assertEqual([(o["bank"], o["card"]) for o in offers], [("IDBI", "Credit Card"), ("SBI", "Credit Card")])
        parsed = [PB.parse_offer(o, 79900.0) for o in offers]
        self.assertEqual(parsed[0]["saving"], 150.0)  # 15% capped at ₹150
        self.assertEqual(parsed[1]["kind"], "cashback")


class Croma(unittest.TestCase):
    def test_all_eight_titles(self):
        titles = [
            "Instant discount of 5% up to Rs.750 on YES Bank Credit Card transaction for cart value above Rs.10,000. Discounted price",
            "Instant discount of 5% up to Rs.750 on AU Bank Credit Card transaction for cart value above Rs.10,000. Discounted price",
            "Get up to 5% NeuCoins on select products with the Tata Neu HDFC & Tata Neu SBI Bank Credit Card (5% on Infinity)",
            "Buy & Get Rs.3500 off (Discount auto applied in cart)",
            "Instant discount of Rs.750 on IDFC Bank Credit Card EMI transaction for cart value above Rs.1,00,000. Discount",
            "Instant discount of 7.5% upto Rs 750 on IDFC Bank Credit Card EMI for cart value above Rs 10,000. Discounted p",
            "Instant discount of 7.5% upto Rs 750 on AU & YES Bank Credit Card EMI for cart value above Rs 10,000. Discount",
            "Buy & Get 2% off (Discount auto applied in cart)"]
        offers = PB._croma_offers_from_titles(titles)
        self.assertEqual(len(offers), 8)
        self.assertEqual(offers[0]["bank"], "YES Bank")
        self.assertEqual(offers[0]["discount"], "5% up to ₹750")
        self.assertEqual(offers[3]["type"], "Store offer")
        parsed = [PB.parse_offer(o, 14999.0) for o in offers]
        self.assertTrue(parsed[0]["applicable"])            # 5% up to ₹750, cart above ₹10,000
        self.assertFalse(parsed[4]["applicable"])           # cart above ₹1,00,000
        self.assertEqual(parsed[3]["saving"], 3500.0)       # Croma's own cart discount


class Brands(unittest.TestCase):
    def test_samsung(self):
        body = {"benefits": [
            {"title": "Instant Bank Discount", "description": "<h3>Instant Bank Discount</h3><p>₹17000 instant discount on all "
             "leading banks' Credit Cards Full Payment</p>"},
            {"title": "₹2000 First Purchase Benefit", "offerText": "Get up to ₹2000 off when you shop for first-time on Samsung.com"},
            {"title": "Samsung Axis Bank Credit Card - Extra 10%* cashback on EMI and full swipe",
             "offerText": "<p>Extra 10%* cashback on EMI and full swipe</p><p>*10% cashback on select products as per card limits</p>"},
            {"title": "Save 18% With GST Invoice", "offerText": "Get GST invoice and save 18% on business purchases"},
            {"type": "INSTALLMENT", "title": None}]}
        with mock.patch.object(BO.requests, "get", return_value=_R(200, body)) as get:
            offers, note = BO.samsung_offers("https://www.samsung.com/in/smartphones/galaxy-s/galaxy-s25-navy-512gb-sm-s931bdbqins/")
        self.assertIn("/products/SM-S931BDBQ/offers", get.call_args.args[0])  # without the country suffix
        self.assertEqual([o["type"] for o in offers], ["Bank offer", "Store offer", "Cashback"])
        p = [PB.parse_offer(o, 111499.0) for o in offers]
        self.assertEqual(p[0]["saving"], 17000.0)
        self.assertIsNone(p[1]["saving"])
        self.assertIsNone(p[2]["saving"])

    def test_samsung_code_from_listing(self):
        self.assertEqual(BO.samsung_code("https://www.samsung.com/in/smartphones/galaxy-s25-ultra/", {"sku": "SM-S938BZTBINS"}),
                         "SM-S938BZTB")

    def test_oppo(self):
        body = {"data": {"prices": {"5011110256": {"discountBankList": [
            {"bankName": "HDFC Bank", "offerDiscounts": [{"discount": 5400.0, "type": "INSTANT", "minTxnAmount": 8000.0,
                                                          "supportMethods": ["03/06/09/12 CC EMI", "CC,DC"]}]},
            {"bankName": "IDFC First Bank", "offerDiscounts": [{"discount": 5400.0, "type": "INSTANT", "minTxnAmount": 8000.0,
                                                                "supportMethods": ["CC"]}]}]}}}}
        with mock.patch.object(BO.requests, "post", return_value=_R(200, body)) as post:
            offers, _ = BO.oppo_offers("https://www.oppo.com/in/product/a6-5g.P.P1110124", {"sku_code": "5011110256"})
        self.assertEqual(post.call_args.kwargs["json"]["productCode"], "P1110124")
        self.assertEqual([o["bank"] for o in offers], ["HDFC Bank", "IDFC First Bank"])
        p = PB.parse_offer(offers[0], 36999.0)
        self.assertEqual((p["saving"], p["min_order"], p["applicable"]), (5400.0, 8000.0, True))
        self.assertFalse(PB.parse_offer(offers[0], 6000.0)["applicable"])

    def test_vivo_reads_the_pages_own_answer(self):
        raw = ('{"success":"1","data":[{"type":1,"bankList":[{"bankName":"HDFC Bank","payMethodInfoList":[{"paymentMethod":"Banks EMI",'
               '"discountAmount":null}]}]},{"type":0,"bankList":[{"bankName":"HDFC Bank","payMethodInfoList":[{"paymentMethod":'
               '"Credit Card","discountAmount":5300},{"paymentMethod":"Banks EMI","discountAmount":5300}]}]}]}')
        driver = mock.MagicMock()
        driver.execute_script.side_effect = lambda js, *a: True if "Instant Discount" in js else raw
        import contextlib
        with mock.patch("store_reader.profile_tab", lambda *a, **k: contextlib.nullcontext(driver)), \
                mock.patch.object(BO.time, "sleep"):
            offers, note = BO.vivo_offers("https://shop.vivo.com/in/product/10395")
        self.assertEqual(len(offers), 1)  # type 1 (No Cost EMI) is no price cut
        self.assertEqual((offers[0]["bank"], offers[0]["discount"]), ("HDFC Bank", "₹5,300"))
        self.assertIn("final discount amount", offers[0]["text"])

    def test_xiaomi_and_apple_say_none(self):
        for store in ("xiaomi", "apple"):
            offers, note, _ = BO.read(store, "https://example.invalid/")
            self.assertEqual(offers, [])
            self.assertIn("no bank offer", note)


if __name__ == "__main__":
    unittest.main()
