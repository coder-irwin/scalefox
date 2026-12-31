"""31 Dec 2026 (owner): delivery to the search PIN, asked from each store's own check during the search (pin_check.py).
The answers below are the stores' real answers seen live on 31 Dec 2026 (110058 served; 194101 Leh / 744101 Port Blair
not served), trimmed to the fields the app reads. No store is contacted (requests and sessions are mocked)."""
import sys, time, types, unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent
sys.path[:0] = [str(ROOT), str(ROOT / "automation"), str(ROOT / "scrapers" / "brand_scrapers" / "croma")]
import tests_support  # noqa: F401,E402
import pin_check as P  # noqa: E402
import os  # noqa: E402

_ENV = mock.patch.dict(os.environ, {"SCALEFOX_SEARCH_PIN_CHECK": "1"})  # these tests mock every store call


def setUpModule():
    _ENV.start()


def tearDownModule():
    _ENV.stop()


class _R:
    def __init__(self, code, body):
        self.status_code, self._b = code, body

    def json(self):
        return self._b


def prods(n=1, **kw):
    return [dict({"title": f"Sample {i}", "in_stock": True, "price_num": 1000.0}, **kw) for i in range(n)]


class Apply(unittest.TestCase):
    def test_no_delivery_blocks_ordering_and_says_why(self):
        p = {"in_stock": True}
        P.apply(p, "flipkart", "194101", "no_delivery", "Not deliverable at your location")
        self.assertFalse(p["in_stock"])
        self.assertEqual(p["pin_check"]["status"], "no_delivery")
        self.assertIn("Doesn't deliver to 194101", p["delivery"])
        self.assertIn("Flipkart", p["delivery"])

    def test_unknown_changes_nothing_but_the_note(self):
        p = {"in_stock": True, "delivery": "In stock"}
        P.apply(p, "xiaomi", "110058", "unknown", "mi.com shows delivery only at checkout")
        self.assertTrue(p["in_stock"])
        self.assertEqual(p["delivery"], "In stock")
        self.assertEqual(p["pin_check"]["status"], "unknown")

    def test_pin_must_be_six_digits(self):
        self.assertEqual(P.valid_pin("110 058"), "110058")
        for bad in ("11005", "011005", "", None, "abcdef"):
            self.assertEqual(P.valid_pin(bad), "")
        self.assertEqual(P.annotate("croma", prods(), "123"), {"delivers": 0, "no_delivery": 0, "out_of_stock": 0, "unknown": 0})


class Stores(unittest.TestCase):
    def test_flipkart_serviceable_available_and_not(self):
        answer = {"RESPONSE": {
            "ACCGKZJG98KAYCZE": {"listingSummary": {"available": True, "serviceable": True,
                                                    "deliveryInfo": {"primaryOption": {"deliveryDate": "4 Jan, Monday"}}}},
            "MOBH4DQFKZDYZNWX": {"listingSummary": {"available": True, "serviceable": False}},
            "MOBG6VF5FKSP3VTP": {"listingSummary": {"available": False, "serviceable": False}}}}
        items = [{"product_id": "ACCGKZJG98KAYCZE", "in_stock": True}, {"product_id": "MOBH4DQFKZDYZNWX", "in_stock": True},
                 {"url": "https://www.flipkart.com/x/p/itm1?pid=MOBG6VF5FKSP3VTP", "in_stock": True}]
        with mock.patch.object(P.requests, "post", return_value=_R(200, answer)) as post:
            counts = P.annotate("flipkart", items, "110058")
        self.assertEqual(post.call_args.kwargs["json"]["locationContext"], {"pincode": "110058"})
        self.assertEqual([p["pin_check"]["status"] for p in items], ["delivers", "no_delivery", "out_of_stock"])
        self.assertIn("4 Jan, Monday", items[0]["delivery"])
        self.assertEqual(counts["no_delivery"], 1)

    def test_croma_promise_and_unavailable(self):
        ok = {"promise": {"suggestedOption": {"option": {"promiseLines": {"promiseLine": [
            {"assignments": {"assignment": [{"deliveryDate": "2027-01-02T07:45:32.183+00:00"}]}}]}}}}}
        no = {"promise": {"suggestedOption": {"unavailableLines": {"unavailableLine": [
            {"itemID": "322534", "unavailableReason": "SOURCING_RULE_NOT_DEFINED"}]}}}}
        for body, status in ((ok, "delivers"), (no, "no_delivery")):
            items = [{"sku": "322534", "in_stock": True}]
            with mock.patch.object(P.requests, "post", return_value=_R(200, body)) as post:
                P.annotate("croma", items, "110058")
            sent = post.call_args.kwargs
            self.assertEqual(sent["json"]["promise"]["promiseLines"]["promiseLine"][0]["itemID"], "322534")
            self.assertEqual([x["fulfillmentType"] for x in sent["json"]["promise"]["promiseLines"]["promiseLine"]], ["HDEL", "SDEL"])
            self.assertEqual(sent["json"]["promise"]["promiseLines"]["promiseLine"][0]["shipToAddress"]["zipCode"], "110058")
            self.assertIn("User-Agent", sent["headers"])  # the Croma search's own headers (a bare request gets 403)
            self.assertEqual(items[0]["pin_check"]["status"], status)

    def test_croma_express_only_counts_as_delivering(self):
        # seen live (iPhone 16 Teal, 110058): home delivery unavailable, express "within 3 hours" -> it delivers
        body = {"promise": {"suggestedOption": {
            "option": {"promiseLines": {"promiseLine": [{"fulfillmentType": "SDEL",
                                                         "assignments": {"assignment": [{"deliveryDate": "2026-12-31T21:00+05:30"}]}}]}},
            "unavailableLines": {"unavailableLine": [{"lineId": "1", "unavailableReason": "NOT_ENOUGH_PRODUCT_CHOICES"}]}}}}
        items = [{"sku": "324495", "in_stock": True}]
        with mock.patch.object(P.requests, "post", return_value=_R(200, body)):
            P.annotate("croma", items, "110058")
        self.assertEqual(items[0]["pin_check"]["status"], "delivers")
        self.assertIn("express delivery by 31 Dec", items[0]["pin_check"]["words"])
        self.assertTrue(items[0]["in_stock"])

    def test_samsung_code_without_country_suffix(self):
        items = [{"sku": "SM-S931BDBQINS", "in_stock": True}, {"sku": "SM-S938BZTBINS", "in_stock": False}]
        answers = {"SM-S931BDBQ": {"pdpDeliveryInfo": {"isServiceable": True}},
                   "SM-S938BZTB": {"pdpDeliveryInfo": {"isServiceable": False}}}
        with mock.patch.object(P.requests, "get", side_effect=lambda url, params, **k: _R(200, answers[params["sku"]])):
            P.annotate("samsung", items, "194101")
        self.assertEqual(items[0]["pin_check"]["status"], "delivers")
        # already listed out of stock by Samsung: shown as out of stock, not "doesn't deliver"
        self.assertEqual(items[1]["pin_check"]["status"], "out_of_stock")

    def test_vivo_the_clients_pin(self):
        refused = {"success": "0", "msg": "Sorry, this item can not be delivered to the current pincode", "data": None}
        served = {"success": "1", "data": {"deliveryStatus": 1, "estimatedArrivalTime": "2-3 Business Days"}}
        for body, status in ((refused, "no_delivery"), (served, "delivers")):
            items = [{"sku_id": "19676", "price_num": 52999.0, "in_stock": True}]
            with mock.patch.object(P.requests, "get", return_value=_R(200, body)) as get:
                P.annotate("vivo", items, "110085")
            self.assertEqual(get.call_args.kwargs["params"]["skuId"], "19676")
            self.assertEqual(items[0]["pin_check"]["status"], status)

    def test_oppo_no_products_for_an_unserved_pin(self):
        items = [{"sku_code": "5011110256", "in_stock": True}, {"sku_code": "5011110253", "in_stock": True}]
        with mock.patch.object(P.requests, "post", return_value=_R(200, {"success": True, "data": {"products": []}})):
            P.annotate("oppo", items, "194101")
        self.assertEqual({p["pin_check"]["status"] for p in items}, {"no_delivery"})
        items = [{"sku_code": "5011110256", "in_stock": True}]
        served = {"success": True, "data": {"products": [{"skuCode": "5011110256", "deliveryOnlineSupport": True,
                                                          "shippingList": [{"shippingTypeName": "Priority", "eta": 1798871110715}]}]}}
        with mock.patch.object(P.requests, "post", return_value=_R(200, served)):
            P.annotate("oppo", items, "110058")
        self.assertEqual(items[0]["pin_check"]["status"], "delivers")
        self.assertIn("Priority delivery", items[0]["pin_check"]["words"])

    def test_jiomart_sizes_then_price(self):
        session = mock.MagicMock()
        session.get.side_effect = lambda url, **k: _R(200, {"sellable": False, "sizes": []} if "phone-oos" in url else
                                                      {"sellable": True, "sizes": [{"value": "OS", "is_available": True}]})
        session.post.return_value = _R(200, {"items": [
            {"slug": "sample-ok", "is_serviceable": True, "delivery_promise": {"min": "2027-01-06T06:29:00Z"}},
            {"slug": "sample-far", "size": "OS", "error": "Product is not serviceable at given locality"}]})
        fake = types.SimpleNamespace(BASE_URL="https://www.jiomart.com")

        class S:
            def __init__(self, pincode):
                self.session = session

            def verify_live_stock(self):
                pass
        fake.S = S
        items = [{"slug": "sample-ok", "in_stock": True}, {"slug": "sample-far", "in_stock": True},
                 {"slug": "sample-phone-oos", "in_stock": True}]
        with mock.patch.object(P, "_store_module", return_value=fake):
            P.annotate("jiomart", items, "744101")
        self.assertEqual([p["pin_check"]["status"] for p in items], ["delivers", "no_delivery", "out_of_stock"])
        self.assertIn("6 Jan", items[0]["delivery"])

    def test_stores_without_a_check_say_so(self):
        for slug, words in (("xiaomi", "checkout"), ("apple", "checkout")):
            items = prods(2)
            P.annotate(slug, items, "110058")
            self.assertEqual({p["pin_check"]["status"] for p in items}, {"unknown"})
            self.assertIn(words, items[0]["pin_check"]["words"])
            self.assertTrue(all(p["in_stock"] for p in items))

    def test_reliance_verdict_from_the_scraper_is_kept(self):
        items = prods(2)
        P.apply(items[0], "reliance", "744101", "no_delivery", "Not available at your pincode")
        P.annotate("reliance", items, "744101")
        self.assertEqual(items[0]["pin_check"]["status"], "no_delivery")
        self.assertEqual(items[1]["pin_check"]["status"], "unknown")  # no answer from its browser tab

    def test_slow_store_stays_unknown_within_the_budget(self):
        def slow(*a, **k):
            time.sleep(3)
            return _R(200, {"pdpDeliveryInfo": {"isServiceable": True}})
        items = [{"sku": "SM-S931BDBQ", "in_stock": True}]
        with mock.patch.object(P.requests, "get", side_effect=slow):
            t = time.monotonic()
            P.annotate("samsung", items, "110058", budget_s=0.5)
            self.assertLess(time.monotonic() - t, 2.5)
        self.assertEqual(items[0]["pin_check"]["status"], "unknown")
        self.assertTrue(items[0]["in_stock"])


class RelianceVerdict(unittest.TestCase):
    def test_reliance_error_types(self):
        sys.path.insert(0, str(ROOT / "scrapers" / "brand_scrapers" / "reliance"))
        import reliance_scraper as R
        cls = [v for v in vars(R).values() if isinstance(v, type) and hasattr(v, "_inventory_verdict")][0]
        self.assertEqual(cls._inventory_verdict({"type": "", "words": "Delivery by 4th Jan"}), ("delivers", "Delivery by 4th Jan"))
        self.assertEqual(cls._inventory_verdict({"type": "PincodeNotServiceable", "message": "Not available at your pincode"})[0], "no_delivery")
        self.assertEqual(cls._inventory_verdict({"type": "OutOfStockError", "message": "Currently unavailable, please try again later"})[0], "out_of_stock")
        s = cls.__new__(cls)
        s._remember_inventory({"data": {"articles": [{"article_id": "492850901", "error": {"type": "PincodeNotServiceable",
                                                       "message": "Not available at your pincode"}}], "shipments": []}})
        self.assertEqual(s._inventory["492850901"]["type"], "PincodeNotServiceable")


class AmazonPage(unittest.TestCase):
    def setUp(self):
        sys.path.insert(0, str(ROOT / "scrapers" / "brand_scrapers" / "amazon"))
        import amazon_scraper as A
        self.A = A

    def page(self, body):
        return mock.patch.object(self.A, "_amz_curl", return_value=body)

    def test_page_for_the_pin(self):
        deliver = ('<span id="glow-ingress-line2">New Delhi 110058&zwnj;</span><div id="availability"><span>In stock</span></div>'
                   '<div id="mir-layout-DELIVERY_BLOCK"><span data-csa-c-delivery-time="as soon as Thursday, 7 January">x</span></div>'
                   '<input id="add-to-cart-button">')
        unavailable = ('<span id="glow-ingress-line2">Leh 194101&zwnj;</span><div id="outOfStock" class="a-box">'
                       'Currently unavailable. We don\'t know when or if this item will be back in stock.</div>')
        other_pin = '<span id="glow-ingress-line2">Gautam Bu... 201318</span><input id="add-to-cart-button">'
        with self.page(deliver):
            self.assertEqual(self.A.amazon_page_delivery("B0G8JYQ9GY", "110058"), ("delivers", "delivery as soon as Thursday, 7 January"))
        with self.page(unavailable):
            self.assertEqual(self.A.amazon_page_delivery("B0G8JYQ9GY", "194101"), ("out_of_stock", "Currently unavailable"))
        with self.page(other_pin):  # the location did not hold: nothing is claimed
            self.assertIsNone(self.A.amazon_page_delivery("B0G8JYQ9GY", "194101"))
        with self.page("<html>bm-verify</html>"):
            self.assertIsNone(self.A.amazon_page_delivery("B0G8JYQ9GY", "194101"))


if __name__ == "__main__":
    unittest.main()
