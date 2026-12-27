"""18 Dec 2026 (logs 7-17 Dec): JioMart searches whose catalog call failed on a later page, came back as a check page
or with the 'items' key renamed read as 'JioMart does not sell this'. Now each says what happened and the registry maps
it to a clear status; a real empty answer (measured 18 Dec: {"filters": [], "items": [], "page": {...}}) is still [].
No network: the HTTP session is mocked."""
import sys, unittest
from pathlib import Path
from unittest import mock
import requests
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE)); sys.path.insert(0, str(HERE / "scrapers/brand_scrapers/jiomart"))
import tests_support  # noqa: F401,E402
import scraper_registry  # noqa: E402
import jiomart_scraper as js  # noqa: E402


def phone(i):
    return {"slug": f"vivo-t4-lite-{i}", "name": f"vivo T4 Lite 5G (4GB RAM, 128GB, Colour {i})", "brand": {"name": "vivo"},
            "price": {"effective": {"min": 10999}, "marked": {"min": 12999}}}


def cover(i):
    return {"slug": f"cover-{i}", "name": f"Back Cover for vivo T4 Lite {i}", "brand": {"name": "Generic"},
            "price": {"effective": {"min": 199}}}


class Resp:
    def __init__(self, status=200, data=None, text=""):
        self.status_code, self._data, self.text = status, data, text

    def json(self):
        if self._data is None:
            raise ValueError("Expecting value: line 1 column 1 (char 0)")
        return self._data


def ok(items):
    return Resp(200, {"filters": [], "items": items, "page": {"item_total": len(items)}})


class JioMartSilentZeroTests(unittest.TestCase):
    def search(self, route, query="vivo t4 lite", pages=1):
        """route(params) -> Resp or exception, for every catalog call."""
        s = js.JioMartScraper()
        s.save_results = lambda _p: None
        s.refresh_app_credentials = lambda: False

        def get(url, params=None, timeout=None):
            r = route(params or {})
            if isinstance(r, BaseException):
                raise r
            return r
        s.session = mock.Mock(); s.session.get.side_effect = get
        with mock.patch.object(js.time, "sleep"):
            return s.scrape_catalog(query, pages=pages)

    def assert_status(self, status, route, **kw):
        with self.assertRaises(RuntimeError) as cm:
            self.search(route, **kw)
        self.assertEqual(scraper_registry.classify_error(cm.exception), status, str(cm.exception))
        return str(cm.exception)

    def test_timeout_is_not_reachable(self):
        self.assert_status("STORE_NOT_REACHABLE", lambda p: requests.exceptions.ReadTimeout("Read timed out. (read timeout=8)"))

    def test_403_is_blocked(self):
        self.assert_status("BLOCKED_BY_STORE", lambda p: Resp(403, text="Access Denied"))

    def test_429_is_rate_limited(self):
        self.assert_status("RATE_LIMITED", lambda p: Resp(429))

    def test_check_page_instead_of_json_is_blocked(self):
        self.assert_status("BLOCKED_BY_STORE", lambda p: Resp(200, None, "<html>Are you a human? captcha</html>"))

    def test_renamed_items_key_is_parse_error(self):
        msg = self.assert_status("PARSE_ERROR", lambda p: Resp(200, {"products": [phone(1)], "page": {}}))
        self.assertIn("layout changed", msg)

    def test_renamed_items_key_on_non_phone_search_is_parse_error(self):
        self.assert_status("PARSE_ERROR", lambda p: Resp(200, {"products": [], "page": {}}), query="usb type c cable")

    def test_failed_later_page_is_not_not_sold(self):
        # page 1: 12 covers (no handset), page 2 times out twice, brand fallback answers empty -> must not be 'not sold'
        def route(p):
            if p.get("page_no") == 2:
                return requests.exceptions.ReadTimeout("Read timed out.")
            if p.get("q") == "vivo phone":
                return ok([])
            return ok([cover(i) for i in range(12)])
        msg = self.assert_status("STORE_NOT_REACHABLE", route, pages=2)
        self.assertIn("page 2", msg)

    def test_failed_later_page_keeps_page_one_results(self):
        def route(p):
            if p.get("page_no") == 2:
                return Resp(503)
            return ok([phone(i) for i in range(12)])
        out = self.search(route, pages=2)
        self.assertEqual(len(out), 12)

    def test_real_no_results_is_still_empty(self):
        self.assertEqual(self.search(lambda p: ok([])), [])
        self.assertEqual(self.search(lambda p: ok([]), query="usb type c cable"), [])

    def test_results_unchanged(self):
        out = self.search(lambda p: ok([phone(1), cover(2)]))
        self.assertEqual([p["slug"] for p in out], ["vivo-t4-lite-1"])
        self.assertEqual(out[0]["price_num"], 10999.0)


if __name__ == "__main__":
    unittest.main()
