"""18 Dec 2026 (logs 7-17 Dec): Reliance searches that failed everywhere (HTTP API + listing page 403 / timeouts, a
renamed window.__INITIAL_STATE__ path in the store's browser) read as 'Reliance lists no X'. Now an empty result is
only returned when some source really answered; otherwise the error says why and the registry maps it to a clear
status. No network and no browser: the HTTP session, chrome_session and the Selenium driver are mocked."""
import sys, unittest
from pathlib import Path
from unittest import mock
import requests
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE)); sys.path.insert(0, str(HERE / "scrapers/brand_scrapers/reliance"))
import tests_support  # noqa: F401,E402
import scraper_registry  # noqa: E402
import reliance_scraper as rs  # noqa: E402

PHONE = {"slug": "vivo-t4-lite-5g-x", "name": "vivo T4 Lite 5G (4GB RAM, 128GB, Prism Blue)", "brand": {"name": "vivo"},
         "item_code": "494423", "attributes": {"cellular_technology": "5G"},
         "price": {"effective": {"min": 10999}, "marked": {"min": 12999}}}


class Resp:
    def __init__(self, status=200, data=None, text=""):
        self.status_code, self._data, self.text = status, data, text

    def json(self):
        if self._data is None:
            raise ValueError("Expecting value: line 1 column 1 (char 0)")
        return self._data


def listing_page(state):
    import json
    return f"<html><body><div>Reliance Digital</div><script>window.__INITIAL_STATE__={json.dumps(state)}</script></body></html>"


DENIED = Resp(403, text="<html><title>Access Denied</title>You don't have permission to access this server.</html>")


def browser(outcome, items=()):
    """Stand-in for scrape_via_checkout_browser: records what the store browser saw."""
    def run(self, query, pages=1):
        self.browser_outcome = outcome
        if items:
            self.browser_search_ok = True
        return list(items)
    return run


def stealth(outcome):
    def run(self, query, pages=1):
        self.stealth_outcome = outcome
        return []
    return run


class RelianceSilentZeroTests(unittest.TestCase):
    def search(self, api, ssr, browser_run=browser("unavailable"), stealth_run=stealth("unavailable"), query="vivo t4 lite"):
        """api / ssr: Resp or exception for the catalog API and the /products listing page."""
        s = rs.RelianceScraper()
        s.save_results = lambda _p: None

        def get(url, params=None, timeout=None):
            r = api if "/api/service/" in url else ssr
            if isinstance(r, BaseException):
                raise r
            return r
        s.session = mock.Mock(); s.session.get.side_effect = get
        with mock.patch.object(s, "validate_pincode"), mock.patch.object(s, "verify_live_inventory"), \
                mock.patch.object(s, "refresh_app_credentials", return_value=False), \
                mock.patch.object(rs.RelianceScraper, "scrape_via_checkout_browser", browser_run), \
                mock.patch.object(rs.RelianceScraper, "scrape_stealth_fallback", stealth_run), \
                mock.patch.object(rs.time, "sleep"):
            return s.scrape_catalog(query, pages=1)

    def assert_status(self, status, *args, **kw):
        with self.assertRaises(RuntimeError) as cm:
            self.search(*args, **kw)
        self.assertEqual(scraper_registry.classify_error(cm.exception), status, str(cm.exception))
        return str(cm.exception)

    # -- every source failed: say why
    def test_all_403_and_no_store_browser_is_blocked(self):  # what was measured on 18 Dec 2026 without the profile
        msg = self.assert_status("BLOCKED_BY_STORE", DENIED, DENIED)
        self.assertIn("does NOT mean", msg)

    def test_timeouts_everywhere_are_not_reachable(self):  # was a silent [] (no 403 counted)
        t = requests.exceptions.ReadTimeout("Read timed out. (read timeout=8)")
        self.assert_status("STORE_NOT_REACHABLE", t, t)

    def test_connection_error_is_not_reachable(self):
        e = requests.exceptions.ConnectionError("Max retries exceeded (NameResolutionError)")
        self.assert_status("STORE_NOT_REACHABLE", e, e)

    def test_429_is_rate_limited(self):
        self.assert_status("RATE_LIMITED", Resp(429), Resp(429))

    def test_renamed_state_path_in_store_browser_is_parse_error(self):
        # API + listing page 403 (as measured), the store's own browser loads the page but the product list moved
        self.assert_status("PARSE_ERROR", DENIED, DENIED, browser_run=browser("layout"))

    def test_renamed_items_key_in_api_is_parse_error(self):
        renamed = Resp(200, {"products": [PHONE], "page": {}})
        self.assert_status("PARSE_ERROR", renamed, DENIED)

    def test_listing_page_without_state_is_parse_error(self):
        page = Resp(200, None, "<html><body><div id='app'>Reliance Digital - new look - vivo T4 Lite</div></body></html>")
        self.assert_status("PARSE_ERROR", requests.exceptions.ReadTimeout("timed out"), page)

    def test_check_page_in_browser_is_blocked(self):
        t = requests.exceptions.ReadTimeout("timed out")
        self.assert_status("BLOCKED_BY_STORE", t, t, browser_run=browser("blocked"))

    # -- a real answer: unchanged
    def test_real_no_results_in_store_browser_is_empty(self):
        self.assertEqual(self.search(DENIED, DENIED, browser_run=browser("empty")), [])

    def test_real_no_results_on_listing_page_is_empty(self):
        page = Resp(200, None, listing_page({"productListingPage": {"productlists": {"items": []}}}))
        self.assertEqual(self.search(DENIED, page), [])

    def test_real_no_results_in_api_is_empty(self):
        self.assertEqual(self.search(Resp(200, {"items": [], "page": {}}), DENIED), [])

    def test_results_from_listing_page_unchanged(self):
        page = Resp(200, None, listing_page({"productListingPage": {"productlists": {"items": [PHONE]}}}))
        out = self.search(DENIED, page)
        self.assertEqual([p["slug"] for p in out], ["vivo-t4-lite-5g-x"])

    def test_results_from_store_browser_unchanged(self):
        out = self.search(DENIED, DENIED, browser_run=browser("items", [PHONE]))
        self.assertEqual([p["slug"] for p in out], ["vivo-t4-lite-5g-x"])


class FakeDriver:
    """Selenium driver stand-in: execute_script returns what the store browser's page would show."""
    seen = {}

    def __init__(self, *a, **kw):
        self.switch_to = mock.Mock()

    def set_page_load_timeout(self, _):
        pass

    def get(self, _url):
        pass

    def execute_script(self, _js):
        return FakeDriver.seen

    def close(self):
        pass


class RelianceStoreBrowserReadTests(unittest.TestCase):
    """The real scrape_via_checkout_browser polling code with a fake driver (no Chrome is started)."""

    def read(self, seen):
        FakeDriver.seen = seen
        # 28 Dec 2026: the scraper attaches only through chrome_session (own_devtools_port / attach_to_profile) and
        # always ends the session (end_session: tab + chromedriver)
        chrome_session = mock.Mock(debug_port=lambda *_: 9999, own_devtools_port=lambda _p: 9999,
                                   attach_to_profile=lambda *a, **k: FakeDriver())
        s = rs.RelianceScraper()
        with mock.patch.dict(sys.modules, {"chrome_session": chrome_session}), \
                mock.patch("selenium.webdriver.Chrome", FakeDriver), mock.patch.object(rs.time, "sleep"):
            items = s.scrape_via_checkout_browser("vivo t4 lite")
        chrome_session.end_session.assert_called_once()
        return items, s.browser_outcome

    def test_items_read(self):
        self.assertEqual(self.read({"state": {"productListingPage": {"productlists": {"items": [PHONE]}}}, "text": "x" * 40}),
                         ([PHONE], "items"))

    def test_renamed_path_is_layout(self):  # was '[]' -> 'Reliance lists no X'
        self.assertEqual(self.read({"state": None, "text": "Reliance Digital vivo t4 lite Filters Sort by Relevance"}), ([], "layout"))

    def test_empty_list_is_a_real_answer(self):
        self.assertEqual(self.read({"state": {"productListingPage": {"productlists": {"items": []}}}, "text": "x" * 40}),
                         ([], "empty"))

    def test_no_results_text_is_a_real_answer(self):
        self.assertEqual(self.read({"state": None, "text": "Sorry, no results found for 'zzqx'. Try another search"}), ([], "empty"))

    def test_access_denied_is_blocked(self):
        self.assertEqual(self.read({"state": None, "text": "Access Denied You don't have permission to access"}), ([], "blocked"))

    def test_page_not_loaded_is_unreachable(self):
        self.assertEqual(self.read({"state": None, "text": ""}), ([], "unreachable"))


if __name__ == "__main__":
    unittest.main()
