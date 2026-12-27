"""18 Dec 2026: store_health EXPECTATIONS - known-good queries must keep returning at least N products, so a store
change raises an alert instead of a silent 'not sold'. Fake search only (no network); temp folder outside the repo (TMPDIR)."""
import os
import tempfile
import shutil
import unittest
from pathlib import Path
from unittest.mock import patch

import tests_support  # noqa: F401
import store_health as sh

TMP = Path(tempfile.mkdtemp(prefix="salefox_store_health_expect_"))  # scratch outside the repo (TMPDIR); data/ is git-ignored and missing in a fresh checkout


def items(n):
    return [{"title": f"Item {i}", "price_num": 199.0 + i, "url": f"https://www.x.com/p/{i}"} for i in range(n)]


def search_by_query(counts, default=50, calls=None):
    def search(store, query):
        if calls is not None:
            calls.append((store, query))
        value = counts.get((store, query), default)
        if isinstance(value, Exception):
            raise value
        return items(value)
    return search


def no_fields_needed(_store, _url):
    return {"fields": {"delivery": 1, "bank_offers": [1], "seller": "S", "max_quantity": 5, "colour": "Blue"}, "error": None}


class ExpectationTests(unittest.TestCase):
    def setUp(self):
        shutil.rmtree(TMP, ignore_errors=True)
        self.env = patch.dict(os.environ, {"STORE_HEALTH_DIR": str(TMP), "AUTOMATION_NOTIFICATION_EMAIL": ""})
        self.env.start()

    def tearDown(self):
        self.env.stop()
        shutil.rmtree(TMP, ignore_errors=True)

    def test_table_has_the_agreed_minimums(self):
        flat = {(s, e["query"]): e["min"] for s, rules in sh.EXPECTATIONS.items() for e in rules}
        self.assertEqual(flat, {("flipkart", "vivo t4 lite"): 3, ("flipkart", "usb cables"): 10,
                                ("amazon", "wired earphones"): 10, ("jiomart", "wired earphones"): 3,
                                ("croma", "wired earphones"): 5, ("reliance", "wired earphones"): 2})
        self.assertTrue(set(sh.EXPECTATIONS) <= set(sh.STORES))

    def test_all_expectations_met_is_ok(self):
        out = sh.run_checks(search_by_query({}), no_fields_needed, expectations=sh.EXPECTATIONS)
        self.assertEqual({s: r["status"] for s, r in out["stores"].items()}, {s: "ok" for s in sh.STORES})
        self.assertTrue(all(e["ok"] for e in out["stores"]["flipkart"]["expectations"]))

    def test_fewer_than_expected_is_degraded_with_reason(self):
        r = sh.check_store("amazon", search_by_query({("amazon", "wired earphones"): 4}), no_fields_needed, sh.EXPECTATIONS)
        self.assertEqual(r["status"], "degraded")
        self.assertIn("expected >= 10 results for 'wired earphones', got 4", r["reasons"])
        self.assertEqual(r["expectations"], [{"query": "wired earphones", "min": 10, "got": 4, "ok": False}])

    def test_zero_is_failing(self):
        r = sh.check_store("croma", search_by_query({("croma", "wired earphones"): 0}), no_fields_needed, sh.EXPECTATIONS)
        self.assertEqual(r["status"], "failing")
        self.assertIn("expected >= 5 results for 'wired earphones', got 0", r["reasons"])

    def test_search_error_on_expectation_is_failing(self):
        r = sh.check_store("reliance", search_by_query({("reliance", "wired earphones"): RuntimeError("HTTP 403")}),
                           no_fields_needed, sh.EXPECTATIONS)
        self.assertEqual(r["status"], "failing")
        self.assertTrue(any(x.startswith("expected >= 2 results for 'wired earphones', got 0") and "HTTP 403" in x
                            for x in r["reasons"]))

    def test_canary_query_is_not_searched_twice(self):
        calls = []
        r = sh.check_store("flipkart", search_by_query({("flipkart", sh.CANARY_QUERY): 2}, calls=calls),
                           no_fields_needed, sh.EXPECTATIONS)
        self.assertEqual(calls.count(("flipkart", sh.CANARY_QUERY)), 1)
        self.assertIn(("flipkart", "usb cables"), calls)
        self.assertEqual(r["status"], "degraded")
        self.assertIn(f"expected >= 3 results for '{sh.CANARY_QUERY}', got 2", r["reasons"])

    def test_degraded_never_hides_failing(self):
        r = sh.check_store("jiomart", search_by_query({("jiomart", sh.CANARY_QUERY): RuntimeError("blocked"),
                                                       ("jiomart", "wired earphones"): 1}), no_fields_needed, sh.EXPECTATIONS)
        self.assertEqual(r["status"], "failing")
        self.assertIn("expected >= 3 results for 'wired earphones', got 1", r["reasons"])

    def test_shrinking_results_raise_an_alert(self):
        sh.run_checks(search_by_query({}), no_fields_needed, expectations=sh.EXPECTATIONS)
        out = sh.run_checks(search_by_query({("amazon", "wired earphones"): 3}), no_fields_needed, expectations=sh.EXPECTATIONS)
        self.assertEqual([(a["store"], a["from"], a["to"]) for a in out["alerts"]], [("amazon", "ok", "degraded")])
        self.assertIn("expected >= 10 results for 'wired earphones', got 3", out["alerts"][0]["reasons"])
        self.assertEqual(out["alerts"][0]["notified"], "email not configured")
        self.assertEqual(sh.latest()["stores"]["amazon"]["status"], "degraded")

    def test_default_search_uses_the_table_and_injected_search_does_not(self):
        self.assertIs(sh._expectations_for(sh._default_search, None), sh.EXPECTATIONS)
        self.assertEqual(sh._expectations_for(search_by_query({}), None), {})
        r = sh.check_store("amazon", search_by_query({("amazon", "wired earphones"): 1}), no_fields_needed)
        self.assertEqual(r["status"], "ok")
        self.assertNotIn("expectations", r)

    def test_default_search_path_checks_expectations_without_network(self):
        calls = []
        fake = search_by_query({("croma", "wired earphones"): 3}, calls=calls)
        with patch.object(sh, "_default_search", fake):
            # stands in for the real store search: the table applies because it is the module's _default_search
            r = sh.check_store("croma", sh._default_search, no_fields_needed)
        self.assertEqual(r["status"], "degraded")
        self.assertIn(("croma", "wired earphones"), calls)


if __name__ == "__main__":
    unittest.main()
