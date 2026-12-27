"""JioMart search: a failed catalog call is retried once and, if it fails again, reported as a failure instead of
'not sold' (16 Dec 2026 22:28: the same query gave 2 results at 22:15 and 0 at 22:28). No network: session mocked."""
import sys, unittest
from pathlib import Path
from unittest import mock
sys.path.insert(0, str(Path(__file__).resolve().parent)); sys.path.insert(0, str(Path(__file__).resolve().parent / "scrapers/brand_scrapers/jiomart"))
import tests_support  # noqa: F401,E402
import jiomart_scraper as js  # noqa: E402

ITEM = {"slug": "urbn-cable", "name": "Urbn 60 W Pro Cord USB Type C to Type C Power Cable", "price": {"effective": {"min": 199}}}


def resp(code, items=None):
    r = mock.Mock(); r.status_code = code; r.json.return_value = {"items": items or []}; r.text = "x"
    return r


class JioMartFetchErrors(unittest.TestCase):
    def scraper(self, responses):
        s = js.JioMartScraper()
        s.session = mock.Mock(); s.session.get.side_effect = list(responses) + [resp(200)] * 10
        return s

    def test_one_failure_is_retried(self):
        s = self.scraper([resp(503), resp(200, [ITEM])])
        with mock.patch.object(js.time, "sleep"):
            items = s.fetch_page_api("urbn cable", smartphones_only=False)
            self.assertEqual(items, [])
            self.assertEqual(s.last_fetch_error, "HTTP 503")
            items = s.fetch_page_api("urbn cable", smartphones_only=False)
        self.assertEqual(len(items), 1); self.assertIsNone(s.last_fetch_error)

    def test_two_failures_raise_an_honest_error(self):
        s = js.JioMartScraper(); s.session = mock.Mock(); s.session.get.return_value = resp(503)
        with mock.patch.object(js.time, "sleep"), self.assertRaises(RuntimeError) as cm:
            s.scrape_catalog("urbn 60w type c to type c cable", pages=1)
        self.assertIn("did not answer", str(cm.exception))

    def test_a_real_empty_answer_is_still_not_sold(self):
        s = js.JioMartScraper(); s.session = mock.Mock(); s.session.get.return_value = resp(200, [])
        with mock.patch.object(js.time, "sleep"):
            self.assertEqual(s.scrape_catalog("urbn 60w type c to type c cable", pages=1), [])


if __name__ == "__main__":
    unittest.main()
