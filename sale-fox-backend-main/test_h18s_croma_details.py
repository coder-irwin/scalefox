"""28 Dec 2026 (live session issue D + H16 public-page check). Synthetic pages only (made-up product, same structure).

1. Croma product details came back empty: product_details never read a Croma page (fixed note "Croma loads offers,
   delivery and quantity with JavaScript; not available yet"). The product page carries the product in its
   server-rendered window.__INITIAL_DATA__ (a JS object literal with bare `undefined`); croma_details reads model,
   colour, specifications, price and MRP from it (HTML or a browser tab) and leaves offers / delivery / stock None.
2. Croma's raw-HTML search fallback reported 'no product cards' for the JavaScript-built search page (its HTML only has
   header data); now it says the page is built by JavaScript, and the error carries what the fallback found."""
import json, sys, tempfile, unittest
from pathlib import Path
from unittest import mock
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE)); sys.path.insert(0, str(HERE / "scrapers/brand_scrapers/croma"))
import tests_support  # noqa: F401,E402
import scraper_registry  # noqa: E402
import croma_scraper as cs  # noqa: E402
import croma_details as cd  # noqa: E402

PDP_STATE = (
    '{"pdpReducer":{"pdpData":{"code":"900001","name":"Zentra Volt USB-C Cable 1.5m (Graphite)",'
    '"approvalStatus":"approved","errorHint":undefined,"note":"keeps the word undefined inside a string",'
    '"keyFeature1":"Length: 1.5 m","keyFeature2":"Output: 60W","keyFeature3":"USP: Braided jacket",'
    '"quickviewdesc":"<ul><li>Length: 1.5 m</li></ul>",'
    '"variantInfo":[{"name":"Brand Color","value":"Graphite","sequence":2},{"name":"RAM","value":"Not Available"}],'
    '"classifications":[{"name":"Manufacturer Details","features":['
    '{"name":"Brand","featureValues":[{"value":"Zentra"}]},'
    '{"name":"Model Series","featureValues":[{"value":"Volt"}]},'
    '{"name":"Model Number","featureValues":[{"value":"ZV-150"}]}]},'
    '{"name":"Aesthetics","features":[{"name":"Color","featureValues":[{"value":"GREY"}]}]}]},'
    '"isFetching":false,"errorMessage":undefined,"ssrData":true},'
    '"pdpPriceReducer":{"pdpPriceData":{"sellingPrice":{"value":"349.00"},"mrp":{"value":"899.00"}},"ssrPdpPriceData":true},'
    '"headerReducer":{"headerData":{"menu":[]},"source":undefined}}'
)
PDP_HTML = ("<html><head><title>Buy Zentra Volt - Croma</title></head><body><div id='root'></div>"
            f"<script>window.__INITIAL_DATA__= {PDP_STATE}</script><script src='/static/app.js'></script></body></html>")
SEARCH_SHELL_HTML = ("<html><head><title>Search cable | Croma</title></head><body><div id='root'></div><script>"
                     'window.__INITIAL_DATA__= {"staticPageReducer":{"staticPageData":null,"errorMessage":undefined,'
                     '"ssrData":false},"headerReducer":{"headerData":{"menu":[]},"homePage":false}}</script></body></html>')


class CromaDetailsExtractTests(unittest.TestCase):
    def test_fields_from_page_state(self):
        f = cd.extract_croma(PDP_HTML)
        self.assertEqual(f["model"], "Volt ZV-150")
        self.assertEqual(f["colour"], "Graphite")  # the colour shown to the buyer (variant), not the internal 'GREY'
        self.assertEqual(f["specs"], ["Length: 1.5 m", "Output: 60W", "Braided jacket"])
        self.assertEqual((f["price"], f["mrp"]), ("₹349", "₹899"))
        # not in the page data: never guessed
        for field in ("bank_offers", "other_offers", "delivery", "max_quantity", "in_stock", "seller"):
            self.assertIsNone(f[field], field)
        self.assertEqual(set(f), set(cd.FIELDS))

    def test_undefined_inside_strings_is_kept(self):
        state = cd.initial_data(PDP_HTML)
        self.assertEqual(state["pdpReducer"]["pdpData"]["note"], "keeps the word undefined inside a string")
        self.assertIsNone(state["pdpReducer"]["errorMessage"])

    def test_quickview_bullets_when_no_key_features(self):
        state = json.loads(cd._js_literal_to_json(PDP_STATE))
        for k in ("keyFeature1", "keyFeature2", "keyFeature3"):
            del state["pdpReducer"]["pdpData"][k]
        self.assertEqual(cd.extract_croma_state(state)["specs"], ["Length: 1.5 m"])

    def test_page_without_product_is_an_error_not_empty_fields(self):
        with self.assertRaises(cd.CromaPageError):
            cd.extract_croma(SEARCH_SHELL_HTML)  # state present, no pdpReducer
        with self.assertRaises(cd.CromaPageError) as cm:
            cd.extract_croma("<html><title>Access Denied</title>You don't have permission</html>")
        self.assertIn("check page", str(cm.exception))

    def test_read_state_in_browser(self):
        state_json = json.dumps(json.loads(cd._js_literal_to_json(PDP_STATE)))
        driver = mock.Mock()
        driver.execute_script.side_effect = [None, state_json]  # state appears on the second poll
        state = cd.read_state_in_browser(driver, "https://www.croma.com/x/p/900001", sleep=lambda _s: None)
        driver.get.assert_called_once_with("https://www.croma.com/x/p/900001")
        self.assertEqual(cd.extract_croma_state(state)["price"], "₹349")

    def test_browser_check_page_is_reported(self):
        driver = mock.Mock()
        driver.execute_script.side_effect = lambda js: ("Access Denied" if "innerText" in js else None)
        with self.assertRaises(cd.CromaPageError) as cm:
            cd.read_state_in_browser(driver, "https://www.croma.com/x/p/1", wait_s=1, sleep=lambda _s: None)
        self.assertIn("check page", str(cm.exception))


class Resp:
    def __init__(self, status=200, data=None, text=""):
        self.status_code, self._data, self.text = status, data, text

    def json(self):
        if self._data is None:
            raise ValueError("Expecting value: line 1 column 1 (char 0)")
        return self._data


class CromaSearchFallbackHonestyTests(unittest.TestCase):
    def run_search(self, api, html):
        def get(url, headers=None, impersonate=None, timeout=None):
            if "getgeocode" in url:
                return Resp(404)
            if "searchservices" in url:
                if isinstance(api, BaseException):
                    raise api
                return api
            return html
        s = cs.CromaScraper(data_dir=tempfile.mkdtemp(prefix="h18s_croma_"))
        s._save_results = lambda _p: None
        with mock.patch.object(cs, "HAS_CURL_CFFI", True), mock.patch.object(cs, "cffi_requests", mock.Mock(get=get), create=True), \
                mock.patch.object(cs.time, "sleep"):
            return s.scrape(query="usb type c cable", pages=1)

    def test_js_built_search_page_is_named_in_the_error(self):
        err = Exception("Failed to perform, curl: (28) Operation timed out after 20001 milliseconds")
        with self.assertRaises(RuntimeError) as cm:
            self.run_search(err, Resp(200, None, SEARCH_SHELL_HTML))
        self.assertEqual(scraper_registry.classify_error(cm.exception), "STORE_NOT_REACHABLE", str(cm.exception))
        self.assertIn("JavaScript-built page", str(cm.exception))

    def test_parse_error_keeps_its_status_with_the_fallback_note(self):
        with self.assertRaises(RuntimeError) as cm:
            self.run_search(Resp(200, {"results": []}), Resp(200, None, SEARCH_SHELL_HTML))
        self.assertEqual(scraper_registry.classify_error(cm.exception), "PARSE_ERROR", str(cm.exception))
        self.assertIn("JavaScript-built page", str(cm.exception))


if __name__ == "__main__":
    unittest.main()
