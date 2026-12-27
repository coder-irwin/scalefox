"""18 Dec 2026 (by-eye QA): the Store Health page showed a chromedriver stack trace. Reasons are cut to plain words."""
import json, os, sys, tempfile, unittest
from pathlib import Path
from unittest import mock
sys.path.insert(0, str(Path(__file__).resolve().parent))
import tests_support  # noqa: F401,E402
import store_health  # noqa: E402

RAW = ("Search failed: Message: no such window: target window already closed\nfrom unknown error: web view not found\n"
       "  (Session info: chrome=159.0.8154.60)\nStacktrace:\n0   chromedriver 0x0000000104bd7704 chromedriver + 3012356")


class PlainReasonTests(unittest.TestCase):
    def test_plain_cuts_stack(self):
        self.assertEqual(store_health._plain(RAW), "Search failed: no such window: target window already closed")
        self.assertEqual(store_health._plain("Search returned 0 products"), "Search returned 0 products")
        self.assertLessEqual(len(store_health._plain("x" * 900)), 200)

    def test_latest_cleans_stored_alerts_and_stores(self):
        stored = {"alerts.json": [{"store": "amazon", "from": "ok", "to": "failing", "reasons": [RAW]}],
                  "latest.json": {"checked_at": "t", "stores": {"amazon": {"status": "failing", "reasons": [RAW]}}}}
        with mock.patch.object(store_health, "_read", side_effect=lambda name, default=None: stored.get(name, default)):
            out = store_health.latest()
        self.assertNotIn("Stacktrace", json.dumps(out))
        self.assertNotIn("chromedriver", json.dumps(out))
        self.assertEqual(out["alerts"][0]["reasons"][0], "Search failed: no such window: target window already closed")


if __name__ == "__main__":
    unittest.main()
