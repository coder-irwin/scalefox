"""28 Dec 2026 live (test install, H15 issue I): Test-only runs left the tested item in the owner's carts (Amazon 2 -> 3,
Flipkart 4 -> 5) and nothing said so. A Test-only run now reads the cart before the item is added and afterwards
removes ONLY the line it added, and only when that is provable; every other line is never touched, and when it cannot
be proven nothing is removed and the run says the item stays.

Replica carts served by a local stand-in server (synthetic items; no store is contacted, nothing is ordered)."""
import json
import os
import sys
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from unittest import mock
from urllib.parse import parse_qs, urlparse

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent / "automation"))
import tests_support  # noqa: F401,E402
import rehearsal_cart as rc  # noqa: E402

STATE = {"amazon": {}, "flipkart": {}}
NO_DIALOG = False  # Flipkart variant: 'Remove' removes at once and the page redraws
TITLES = {"B0OWNER001": "Owner sample kettle", "B0OWNER002": "Owner sample notebook", "B0TESTCBL1": "Sample braided cable",
          "itmowner1": "Owner sample headphones", "itmtestcbl": "Sample Type C cable Konnect",
          "itmtestcbA": "Sample Type C cable Konnect A"}


def amazon_page():
    rows = "".join(
        f'<div class="sc-list-item" data-asin="{k}" data-quantity="{q}"><span class="sc-product-title">{TITLES[k]}</span>'
        f'<span class="a-button"><input type="submit" value="Delete" name="submit.delete.{k}" '
        f'onclick="fetch(\'/del?s=amazon&k={k}\').then(()=>location.reload())"></span></div>'
        for k, q in STATE["amazon"].items())
    body = f'<div id="sc-active-cart"><h1>Shopping Cart</h1>{rows}</div>' if rows else "<h1>Your Amazon Cart is empty</h1>"
    return f'<html><body>{body}<div id="sc-saved-cart"><div data-asin="B0SAVED001">Saved for later item ' \
           '<input type="submit" value="Delete" name="submit.delete.B0SAVED001"></div></div></body></html>'


def flipkart_page():
    rows = "".join(
        f'<div class="row" style="padding:10px;border:1px solid #ccc"><div>Sample Deal</div><div>Qty: {q}</div>'
        f'<div>{TITLES[k]}</div><div>{TITLES[k]}, compatible with sample devices and more</div><div>₹179</div>'
        f'<div><div><div>Save for later</div></div><div onclick="'
        + (f"fetch('/del?s=flipkart&k={k}').then(()=>location.reload())" if NO_DIALOG else
           f"document.getElementById('dlg').dataset.k='{k}';document.getElementById('dlg').style.display='block'")
        + '"><div>Remove</div></div><div>Buy this now</div></div></div>'
        for k, q in STATE["flipkart"].items())
    head = "<div>Flipkart (%d)</div>" % len(STATE["flipkart"]) if rows else "<h2>Your cart is empty!</h2>"
    return ('<html><body>' + head + rows +
            '<div id="dlg" role="dialog" style="display:none;position:fixed;top:100px;left:100px;background:#fff">'
            '<div>Remove Item</div><div>Are you sure you want to remove this item?</div><div>Cancel</div>'
            '<div onclick="fetch(\'/del?s=flipkart&k=\'+this.parentElement.dataset.k).then(()=>location.reload())">Remove</div>'
            '</div></body></html>')


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_GET(self):
        u = urlparse(self.path)
        if u.path == "/del":
            q = parse_qs(u.query)
            STATE[q["s"][0]].pop(q["k"][0], None)
            body = b"{}"
        elif u.path == "/amazon-cart":
            body = amazon_page().encode()
        elif u.path == "/flipkart-cart":
            body = flipkart_page().encode()
        else:
            body = b"<html><body>other page</body></html>"
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.end_headers()
        self.wfile.write(body)


class _Engine:
    def __init__(self):
        self.logs = []

    def log(self, m, level="INFO"):
        self.logs.append((level, m))


@unittest.skipIf(os.environ.get("SKIP_BROWSER_TESTS"), "browser tests disabled")
class RehearsalCartRestoreReplica(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from selenium import webdriver
        cls.srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()
        base = f"http://127.0.0.1:{cls.srv.server_address[1]}"
        cls.patches = [mock.patch.object(rc, "AMAZON_CART", base + "/amazon-cart"),
                       mock.patch.object(rc, "FLIPKART_CART", base + "/flipkart-cart")]
        for p in cls.patches:
            p.start()
        o = webdriver.ChromeOptions()
        o.add_argument("--headless=new")
        o.add_argument("--window-size=1200,900")
        cls.d = webdriver.Chrome(options=o)

    @classmethod
    def tearDownClass(cls):
        cls.d.quit()
        for p in cls.patches:
            p.stop()
        cls.srv.shutdown()

    def nap(self, s):
        import time
        time.sleep(min(s, 0.3))

    AMZ = "https://www.amazon.in/Sample-Cable/dp/B0TESTCBL1/ref=sr_1_1"
    FK = "https://www.flipkart.com/sample-cable/p/itmtestcbl?pid=ACC1"
    FK_NAME = "Sample Type C cable Konnect"

    def test_amazon_removes_only_the_line_the_test_added(self):
        STATE["amazon"] = {"B0OWNER001": 1, "B0OWNER002": 2}
        before = rc.snapshot(self.d, "amazon", self.AMZ, sleep=self.nap)
        self.assertTrue(before["ok"])
        self.assertEqual(before["lines"], {"B0OWNER001": 1, "B0OWNER002": 2})
        STATE["amazon"]["B0TESTCBL1"] = 1  # Buy Now put it in the cart
        eng = _Engine()
        self.assertEqual(rc.restore(self.d, eng, "amazon", "Sample braided cable", 1, before, sleep=self.nap), "removed")
        self.assertEqual(STATE["amazon"], {"B0OWNER001": 1, "B0OWNER002": 2})
        self.assertTrue(any(l == "SUCCESS" and "nothing else in the cart was touched (2 other item(s) still there)" in m for l, m in eng.logs), eng.logs)

    def test_amazon_item_already_in_cart_is_never_removed(self):
        STATE["amazon"] = {"B0OWNER001": 1, "B0TESTCBL1": 1}
        before = rc.snapshot(self.d, "amazon", self.AMZ, sleep=self.nap)
        STATE["amazon"]["B0TESTCBL1"] = 2  # the test added one more to the owner's own line
        eng = _Engine()
        self.assertIn("already in your cart", rc.restore(self.d, eng, "amazon", "Sample braided cable", 1, before,
                                                         sleep=self.nap))
        self.assertEqual(STATE["amazon"], {"B0OWNER001": 1, "B0TESTCBL1": 2})
        self.assertTrue(any("stays in your Amazon cart" in m for _, m in eng.logs))

    def test_amazon_empty_cart_before_then_restored_to_empty(self):
        STATE["amazon"] = {}
        before = rc.snapshot(self.d, "amazon", self.AMZ, sleep=self.nap)
        self.assertEqual((before["ok"], before["lines"]), (True, {}))
        STATE["amazon"]["B0TESTCBL1"] = 1
        self.assertEqual(rc.restore(self.d, _Engine(), "amazon", "Sample braided cable", 1, before, sleep=self.nap), "removed")
        self.assertEqual(STATE["amazon"], {})

    def test_amazon_nothing_added_means_nothing_removed(self):
        STATE["amazon"] = {"B0OWNER001": 1}
        before = rc.snapshot(self.d, "amazon", self.AMZ, sleep=self.nap)
        self.assertEqual(rc.restore(self.d, _Engine(), "amazon", "x", 1, before, sleep=self.nap), "unchanged")
        self.assertEqual(STATE["amazon"], {"B0OWNER001": 1})

    def test_flipkart_removes_only_the_line_the_test_added(self):
        # 28 Dec 2026 live structure: plain divs, no product link; "Qty: N" + the title line; Remove opens a dialog
        STATE["flipkart"] = {"itmowner1": 1, "itmtestcbA": 1}
        before = rc.snapshot(self.d, "flipkart", self.FK, sleep=self.nap, product_name=self.FK_NAME)
        self.assertTrue(before["ok"])
        self.assertEqual(sorted(before["lines"].values()), [1, 1])
        self.assertNotIn("name:sample type c cable konnect", before["lines"])  # "... Konnect A" is another product
        STATE["flipkart"]["itmtestcbl"] = 1
        eng = _Engine()
        self.assertEqual(rc.restore(self.d, eng, "flipkart", self.FK_NAME, 1, before, sleep=self.nap), "removed")
        self.assertEqual(STATE["flipkart"], {"itmowner1": 1, "itmtestcbA": 1})

    def test_flipkart_remove_without_a_dialog_and_a_redrawn_cart(self):
        """28 Dec 2026 live: Flipkart removed the line at once and redrew the cart (the old row went stale)."""
        STATE["flipkart"] = {"itmowner1": 1}
        before = rc.snapshot(self.d, "flipkart", self.FK, sleep=self.nap, product_name=self.FK_NAME)
        STATE["flipkart"]["itmtestcbl"] = 1
        global NO_DIALOG
        NO_DIALOG = True
        try:
            self.assertEqual(rc.restore(self.d, _Engine(), "flipkart", self.FK_NAME, 1, before, sleep=self.nap), "removed")
        finally:
            NO_DIALOG = False
        self.assertEqual(STATE["flipkart"], {"itmowner1": 1})

    def test_unreadable_cart_before_keeps_the_item_and_says_so(self):
        eng = _Engine()
        out = rc.restore(self.d, eng, "flipkart", "Sample Type C cable", 1, {"ok": False, "key": "name:x", "lines": {}},
                         sleep=self.nap)
        self.assertTrue(out.startswith("kept"))
        self.assertTrue(any("could not be read before the test" in m for _, m in eng.logs))


class RestoreHookTests(unittest.TestCase):
    """The pipeline wrapper runs the registered restore after a Test-only run, never after an operator Stop."""

    def engine(self, rehearsal=True, reached=False, cancelled=False, passed=False):
        ev = threading.Event()
        if cancelled:
            ev.set()
        calls = []
        eng = SimpleNamespace(run_context={"rehearsal": rehearsal, **({"rehearsal_reached": {"label": "Pay"}} if reached else {})},
                              state={"notification": {"status": "Rehearsal passed"} if passed else None},
                              cancel_event=ev, logs=[], _rehearsal_restore=lambda: calls.append(1))
        eng.log = lambda m, level="INFO": eng.logs.append(m)
        return eng, calls

    def test_runs_after_a_rehearsal_that_reached_its_final_step(self):
        import unified_automation as ua
        for kw in ({"reached": True, "cancelled": True}, {"passed": True, "cancelled": True}, {}):
            eng, calls = self.engine(**kw)
            ua._run_rehearsal_restore(eng)
            self.assertEqual(calls, [1], kw)
            self.assertIsNone(eng._rehearsal_restore)

    def test_not_after_operator_stop_or_a_real_order(self):
        import unified_automation as ua
        eng, calls = self.engine(cancelled=True)
        ua._run_rehearsal_restore(eng)
        self.assertEqual(calls, [])
        self.assertTrue(any("stopped by you" in m for m in eng.logs))
        eng, calls = self.engine(rehearsal=False)
        ua._run_rehearsal_restore(eng)
        self.assertEqual(calls, [])

    def test_pipeline_call_wrapper_calls_it(self):
        import unified_automation as ua
        eng, calls = self.engine(passed=True)
        eng.final_approved = False

        def fake_pipeline(*a):
            eng._rehearsal_restore = lambda: calls.append("restored")
        with mock.patch.object(ua, "_pipeline_target", return_value=(fake_pipeline, ())):
            fn, args = ua.pipeline_call(eng, "amazon", {})
            fn(*args)
        self.assertEqual(calls, ["restored"])


class ProductKeyTests(unittest.TestCase):
    def test_keys(self):
        self.assertEqual(rc.product_key("amazon", "https://www.amazon.in/x/dp/b0testcbl1?th=1"), "B0TESTCBL1")
        self.assertEqual(rc.product_key("flipkart", "https://www.flipkart.com/x/p/ITMabc123?pid=Z", "Sample Cable 1 m B"),
                         "name:sample cable 1 m b")
        self.assertEqual(rc.product_key("croma", "https://www.croma.com/x/p/123"), "")


if __name__ == "__main__":
    unittest.main()


class CartNoteMatchesBehaviourTests(unittest.TestCase):
    """The order window's cart sentence (bulk/check cart_cleanup) must say what the run really does."""

    def note(self, store, total, per):
        import bulk_fill
        return bulk_fill.check_extras(store, {"total_units": total, "units_per_order": per}, [1])["cart_cleanup"]

    def test_one_unit_buy_now_stores_do_not_empty_the_cart(self):
        for store in ("amazon", "flipkart"):
            n = self.note(store, 1, 10)
            self.assertIn("not touched", n)
            self.assertNotIn("emptied", n)
            self.assertIn("Test only", n)

    def test_cart_orders_say_the_cart_is_cleaned(self):
        self.assertIn("emptied of other items", self.note("amazon", 4, 2))
        self.assertIn("Save for later", self.note("flipkart", 4, 2))
        self.assertIn("emptied of other items", self.note("jiomart", 1, 1))
        self.assertIn("Pressing Buy approves", self.note("croma", 2, 1))
