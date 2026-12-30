"""31 Dec 2026: JioMart search results are checked with JioMart's own product-page stock answer
(catalog/v2.0/products/<slug>/sizes; seen live: iPhone 13 -> sellable false, no sizes; an in-stock battery -> sellable
true, is_available true). A 'not sellable' result is shown out of stock (the dashboard offers no Buy); an unanswered
check changes nothing. Made-up slugs; the store is never contacted (session mocked)."""
import sys, time, unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent
sys.path[:0] = [str(ROOT), str(ROOT / "automation"), str(ROOT / "scrapers" / "brand_scrapers" / "jiomart")]
import tests_support  # noqa: F401,E402
import jiomart_scraper as J  # noqa: E402

Scraper = [v for v in vars(J).values() if isinstance(v, type) and hasattr(v, "verify_live_stock")][0]

ANSWERS = {
    "sample-phone-13-oos": (200, {"sellable": False, "sizes": []}),
    "sample-battery-ok": (200, {"sellable": True, "sizes": [{"value": "OS", "is_available": True, "quantity": 2}]}),
    "sample-sizes-gone": (200, {"sellable": True, "sizes": [{"value": "OS", "is_available": False, "quantity": 0}]}),
    "sample-error": (500, {}),
    "sample-odd": (200, {"items": []}),
}


class _Resp:
    def __init__(self, code, body):
        self.status_code, self._body = code, body

    def json(self):
        return self._body


def fake_get(url, timeout=None, **_):
    slug = url.split("/products/")[1].split("/sizes")[0]
    if slug == "sample-slow":
        time.sleep(3)
        return _Resp(200, {"sellable": False, "sizes": []})
    return _Resp(*ANSWERS[slug])


def prods(*slugs):
    return [{"slug": s, "title": s, "in_stock": True, "availability": "In Stock"} for s in slugs]


class LiveStock(unittest.TestCase):
    def setUp(self):
        self.s = Scraper.__new__(Scraper)
        self.s.session = mock.MagicMock()
        self.s.session.get.side_effect = fake_get
        self.s.log = lambda *a, **k: None

    def test_not_sellable_is_out_of_stock_and_sellable_stays(self):
        out = self.s.verify_live_stock(prods("sample-phone-13-oos", "sample-battery-ok", "sample-sizes-gone"))
        by = {p["slug"]: p for p in out}
        self.assertFalse(by["sample-phone-13-oos"]["in_stock"])
        self.assertEqual(by["sample-phone-13-oos"]["availability"], "Out of Stock")
        self.assertRegex(by["sample-phone-13-oos"]["delivery"], "(?i)currently unavailable")  # the card offers no Buy
        self.assertFalse(by["sample-sizes-gone"]["in_stock"])
        self.assertTrue(by["sample-battery-ok"]["in_stock"])
        self.assertNotIn("delivery", by["sample-battery-ok"])
        self.assertEqual(by["sample-battery-ok"]["stock_checked"], "live")

    def test_unanswered_check_changes_nothing(self):
        out = self.s.verify_live_stock(prods("sample-error", "sample-odd"))
        self.assertTrue(all(p["in_stock"] for p in out))
        self.assertFalse(any("stock_checked" in p for p in out))

    def test_slow_answers_are_left_alone_within_the_budget(self):
        with mock.patch.object(Scraper, "LIVE_STOCK_BUDGET_S", 0.5):
            t = time.monotonic()
            out = self.s.verify_live_stock(prods("sample-slow", "sample-battery-ok"))
            self.assertLess(time.monotonic() - t, 2.5)
        self.assertTrue(out[0]["in_stock"])  # not answered in time: no claim
        self.assertEqual(out[1]["stock_checked"], "live")

    def test_already_out_of_stock_or_no_slug_is_not_asked(self):
        p = prods("sample-phone-13-oos")
        p[0]["in_stock"] = False
        p.append({"title": "no slug", "in_stock": True})
        self.s.verify_live_stock(p)
        self.s.session.get.assert_not_called()


if __name__ == "__main__":
    unittest.main()
