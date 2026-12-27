"""18 Dec 2026 (logs 7-17 Dec): a Croma search that failed (3x HTTP 403/429, curl timeout, changed answer) ended as
'complete, 0' and the app said 'Croma does not sell this'. Now it says what happened and the registry maps it to a
clear status; a real 'no results' answer is still []. No network: the HTTP client is mocked."""
import sys, unittest
from pathlib import Path
import tempfile
from unittest import mock
HERE = Path(__file__).resolve().parent
TEST_DATA = Path(tempfile.mkdtemp(prefix="salefox_scraper_silent_zero_croma_"))  # scratch outside the repo (TMPDIR); data/ is git-ignored and missing in a fresh checkout
sys.path.insert(0, str(HERE)); sys.path.insert(0, str(HERE / "scrapers/brand_scrapers/croma"))
import tests_support  # noqa: F401,E402
import scraper_registry  # noqa: E402
import croma_scraper as cs  # noqa: E402

PRODUCT = {"code": "300652", "name": "Apple iPhone 15 (128GB, Black)", "price": {"value": 69900, "formattedValue": "₹69,900"},
           "mrp": {"value": 79900}, "url": "/apple-iphone-15-128gb-black-/p/300652", "stock": {"stockLevelStatus": "inStock"}}
CARD_HTML = ("<html><body><div class='cp-product'><h3 class='product-title'>Apple iPhone 15 (128GB, Black)</h3>"
             "<a href='/apple-iphone-15/p/300652'>x</a><span class='amount'>₹69,900</span></div></body></html>")
SHELL_HTML = "<html><head><title>Croma</title></head><body><div id='root'></div><script src='/app.js'></script></body></html>"


class Resp:
    def __init__(self, status=200, data=None, text=""):
        self.status_code, self._data, self.text = status, data, text

    def json(self):
        if self._data is None:
            raise ValueError("Expecting value: line 1 column 1 (char 0)")
        return self._data


def answer(x):
    if isinstance(x, BaseException):
        raise x
    return x


class CromaSilentZeroTests(unittest.TestCase):
    def run_search(self, api, html, query="iPhone 15"):
        """api / html: a Resp (or exception) for the search API and the HTML fallback page."""
        def get(url, headers=None, impersonate=None, timeout=None):
            if "getgeocode" in url:
                return Resp(404)
            if "searchservices" in url:
                return answer(api)
            if "/searchB" in url:
                return answer(html)
            raise AssertionError(f"unexpected URL {url}")
        s = cs.CromaScraper(data_dir=str(TEST_DATA / "croma"))
        s._save_results = lambda _p: None
        with mock.patch.object(cs, "HAS_CURL_CFFI", True), mock.patch.object(cs, "cffi_requests", mock.Mock(get=get), create=True), \
                mock.patch.object(cs.time, "sleep"):
            return s.scrape(query=query, pages=1)

    def assert_status(self, status, api, html):
        with self.assertRaises(RuntimeError) as cm:
            self.run_search(api, html)
        self.assertEqual(scraper_registry.classify_error(cm.exception), status, str(cm.exception))

    def test_timeout_is_not_reachable(self):
        err = Exception("Failed to perform, curl: (28) Operation timed out after 20001 milliseconds with 0 bytes received")
        self.assert_status("STORE_NOT_REACHABLE", err, err)

    def test_403_after_backoff_is_blocked(self):
        self.assert_status("BLOCKED_BY_STORE", Resp(403, text="Access Denied"), Resp(403, text="Access Denied"))

    def test_429_after_backoff_is_rate_limited(self):
        self.assert_status("RATE_LIMITED", Resp(429), Resp(429))

    def test_check_page_instead_of_json_is_blocked(self):
        page = Resp(200, None, "<html><title>Access Denied</title>You don't have permission</html>")
        self.assert_status("BLOCKED_BY_STORE", page, Resp(200, None, SHELL_HTML))

    def test_renamed_products_key_is_parse_error(self):
        self.assert_status("PARSE_ERROR", Resp(200, {"results": [PRODUCT], "paging": {}}), Resp(200, None, SHELL_HTML))

    def test_api_answer_not_json_is_parse_error(self):
        self.assert_status("PARSE_ERROR", Resp(200, None, "<html>new site</html>"), Resp(200, None, SHELL_HTML))

    def test_real_no_results_is_still_empty(self):
        empty = Resp(200, {"products": [], "pagination": {"totalResults": 0, "totalPages": 0}})
        self.assertEqual(self.run_search(empty, Resp(200, None, SHELL_HTML)), [])

    def test_api_down_but_html_says_no_results_is_empty(self):
        page = Resp(200, None, "<html><body>Sorry, no results found for 'zzz'</body></html>")
        self.assertEqual(self.run_search(Resp(503), page), [])

    def test_results_unchanged(self):
        ok = Resp(200, {"products": [PRODUCT], "pagination": {"totalResults": 1, "totalPages": 1}})
        out = self.run_search(ok, AssertionError("HTML fallback must not run when the API has results"))
        self.assertEqual([p["sku"] for p in out], ["300652"])
        self.assertEqual(out[0]["price_num"], 69900.0)

    def test_html_fallback_still_used_when_api_blocked(self):
        out = self.run_search(Resp(403), Resp(200, None, CARD_HTML))
        self.assertEqual([p["sku"] for p in out], ["300652"])


if __name__ == "__main__":
    unittest.main()
