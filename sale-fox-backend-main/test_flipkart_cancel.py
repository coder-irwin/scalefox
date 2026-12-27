"""Flipkart cancel (16 Dec 2026, owner's test checked by eye): every phone (unit) of the order is cancelled on its own
page and checked there - never 'cancelled' read from the My Orders list (another order's 'Cancelled on Dec 09' made
the old check report success). Local copy of Flipkart's pages on 127.0.0.1; nothing is contacted."""
import http.server, os, socketserver, sys, threading, unittest
from pathlib import Path
from unittest import mock
sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent / "automation"))
import tests_support  # noqa: F401,E402

STATE = {}
LIST = """<html><body><a href="/order_details?order_id=OD1&item_id=1&unit_id=10">Galaxy M06 | Arriving tomorrow | Your Order has been placed.</a>
<a href="/order_details?order_id=OD1&item_id=1&unit_id=11">Galaxy M06 | %s</a>
<a href="/order_details?order_id=OD1&item_id=1&unit_id=12">Galaxy M06 | Cancelled Today, Dec 16 | cancelled as per your request</a>
<a href="/order_details?order_id=OD9&item_id=9&unit_id=90">Galaxy F07 | Cancelled on Dec 09 | Sorry, your order was cancelled</a></body></html>"""
UNIT = """<html><body><div>Samsung Galaxy M06</div><div>%s</div>
<button onclick="document.getElementById('c').style.display='block'">Cancel</button>
<div id=c style=display:none><div>The price of the product has gone up by 587. Do you still want to cancel?</div>
 <button>Don't cancel</button><button onclick="document.getElementById('r').style.display='block';this.parentNode.style.display='none'">Cancel Order</button></div>
<div id=r style=display:none><div>EASY CANCELLATION</div>
 <select style="opacity:0;width:0;height:0"><option>Select Reason</option><option>My reasons are not listed here</option></select><textarea></textarea>
 <button onclick="if(document.querySelector('select').selectedIndex>0&&document.querySelector('textarea').value)document.getElementById('q').style.display='block'">CONTINUE</button></div>
<div id=q style=display:none><button onclick="fetch('/do_cancel'+location.search)">REQUEST CANCELLATION</button></div>
<footer>Cancellation &amp; Returns policy</footer></body></html>"""


class H(http.server.BaseHTTPRequestHandler):
    def log_message(self, *a): pass
    def do_GET(self):
        q = self.path.split("?", 1)[1] if "?" in self.path else ""
        unit = dict(x.split("=") for x in q.split("&") if "=" in x).get("unit_id", "")
        if self.path.startswith("/account/orders"):
            body = LIST % ("Cancelled Today, Dec 16" if STATE.get("11") else "Arriving tomorrow | Your Order has been placed.")
        elif self.path.startswith("/do_cancel"):
            STATE[unit] = True; body = "ok"
        else:
            body = UNIT % ("Cancelled Today, Dec 16" if STATE.get(unit) or unit == "12" else "Arriving tomorrow by 11 pm")
        self.send_response(200); self.send_header("Content-Type", "text/html"); self.end_headers(); self.wfile.write(body.encode())


@unittest.skipIf(os.environ.get("SKIP_BROWSER_TESTS"), "browser tests disabled")
class FlipkartCancelTests(unittest.TestCase):
    def test_cancels_every_placed_phone_and_checks_its_own_page(self):
        import order_cancel
        srv = tests_support.ReplicaServer(("127.0.0.1", 0), H)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        from selenium import webdriver
        o = webdriver.ChromeOptions(); o.add_argument("--headless=new"); d = webdriver.Chrome(options=o)
        try:
            with mock.patch.object(order_cancel, "FK_BASE", f"http://127.0.0.1:{srv.server_address[1]}"), \
                    mock.patch.object(order_cancel.time, "sleep"):
                self.assertEqual(order_cancel._cancel_flipkart(d, "OD1"), "Cancelled")
            self.assertEqual(STATE, {"10": True, "11": True})  # the two placed phones; the cancelled one untouched
        finally:
            d.quit(); srv.shutdown()

    def test_unit_status_ignores_footer_and_other_text(self):
        import order_cancel
        from selenium import webdriver
        o = webdriver.ChromeOptions(); o.add_argument("--headless=new"); d = webdriver.Chrome(options=o)
        try:
            d.get("data:text/html,<div>Arriving tomorrow</div><footer>Cancellation %26 Returns</footer>")
            self.assertEqual(d.execute_script(order_cancel._FK_UNIT_STATUS_JS), "")
            d.get("data:text/html,<div>Cancelled Today, Dec 16</div>")
            self.assertEqual(d.execute_script(order_cancel._FK_UNIT_STATUS_JS), "Cancelled")
            # 16 Dec 2026 (3 Vivo phones, by eye): the seller cancelled before the dashboard did
            d.get("data:text/html,<div>Cancelled Today, Dec 16</div><p>Sorry, your order was cancelled as per seller "
                  "policy restrictions applicable to this brand.</p>")
            self.assertEqual(d.execute_script(order_cancel._FK_UNIT_STATUS_JS), order_cancel.SELLER)
        finally:
            d.quit()

    def test_lost_chrome_is_recognised_so_the_retry_opens_a_fresh_window(self):
        import order_cancel
        gone = "HTTPConnectionPool(host='localhost', port=55050): Max retries exceeded with url: /session/c8/execute/sync"
        self.assertTrue(order_cancel._driver_gone(RuntimeError(gone)))
        self.assertTrue(order_cancel._driver_gone(RuntimeError("chrome not reachable")))
        self.assertFalse(order_cancel._driver_gone(RuntimeError("Flipkart's REQUEST CANCELLATION button was not found.")))


if __name__ == "__main__":
    unittest.main()
