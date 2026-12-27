"""Reliance Digital dashboard cancel (built 17 Dec 2026 without a live order): replica of the likely page shape (My
Orders with Recent/Past tabs -> order page -> 'Cancel Order' -> reason -> 'Yes, Cancel' -> 'Cancelled'), plus the honest
failures when a step is missing. Local HTTP replica in headless Chrome; nothing is contacted."""
import http.server, os, socketserver, sys, threading, unittest
from pathlib import Path
from unittest import mock
sys.path.insert(0, str(Path(__file__).resolve().parent)); sys.path.insert(0, str(Path(__file__).resolve().parent / "automation"))
import tests_support  # noqa: F401,E402
import order_cancel  # noqa: E402

OID = "RD123456789"
STATE = {"cancelled": False, "has_cancel": True, "has_confirm": True, "in_past": False}


def orders_page():
    card = f"<div class=card><a href='/order/{OID}'>Order {OID}</a><p>Arriving Thu</p></div>"
    if STATE["cancelled"]:
        card = f"<div class=card><a href='/order/{OID}'>Order {OID}</a><p>Cancelled on 17 Dec</p></div>"
    recent = "" if STATE["in_past"] else card
    past = card if STATE["in_past"] else ""
    return f"""<h1>My Orders</h1><div id=tabs><span id=t1 onclick="show('recent')">Recent Orders</span><span id=t2 onclick="show('past')">Past Orders</span></div>
      <div id=recent>{recent or '<p>There are no current orders</p>'}</div><div id=past style="display:none">{past}</div>
      <script>function show(k){{document.getElementById('recent').style.display=k==='recent'?'':'none';document.getElementById('past').style.display=k==='past'?'':'none';}}</script>"""


def order_page():
    cancel = "<button id=c onclick=\"document.getElementById('dlg').style.display='block'\">Cancel Order</button>" if STATE["has_cancel"] else ""
    confirm = "<button onclick=\"fetch('/do-cancel').then(()=>location.href='/orders')\">Yes, Cancel</button>" if STATE["has_confirm"] else ""
    return f"""<h1>Order {OID}</h1><p>Arriving Thu</p>{cancel}
      <div id=dlg style="display:none"><p>Why?</p><label><input type=radio name=r value=1> Changed my mind</label>{confirm}</div>"""


class H(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path.startswith("/do-cancel"):
            STATE["cancelled"] = True; body = "ok"
        elif self.path.startswith("/order/"):
            body = order_page()
        else:
            body = orders_page()
        data = ("<meta charset=utf-8><body>" + body + "</body>").encode()
        self.send_response(200); self.send_header("Content-Type", "text/html; charset=utf-8"); self.send_header("Content-Length", str(len(data))); self.end_headers(); self.wfile.write(data)
    def log_message(self, *a): pass


@unittest.skipIf(os.environ.get("SKIP_BROWSER_TESTS"), "browser tests disabled")
class RelianceCancelTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.srv = tests_support.ReplicaServer(("127.0.0.1", 0), H); threading.Thread(target=cls.srv.serve_forever, daemon=True).start()
        cls.base = f"http://127.0.0.1:{cls.srv.server_address[1]}"
        from selenium import webdriver
        o = webdriver.ChromeOptions(); o.add_argument("--headless=new"); cls.d = webdriver.Chrome(options=o)

    @classmethod
    def tearDownClass(cls):
        cls.d.quit(); cls.srv.shutdown()

    def setUp(self):
        STATE.update(cancelled=False, has_cancel=True, has_confirm=True, in_past=False)
        self.p = mock.patch.object(order_cancel, "RELIANCE_ORDERS", self.base + "/orders"); self.p.start(); self.addCleanup(self.p.stop)
        self.s = mock.patch.object(order_cancel.time, "sleep"); self.s.start(); self.addCleanup(self.s.stop)

    def test_cancels_and_verifies_on_my_orders(self):
        self.assertEqual(order_cancel._cancel_reliance(self.d, OID), "Cancelled")
        self.assertTrue(STATE["cancelled"])

    def test_order_under_past_orders_tab_is_found(self):
        STATE["in_past"] = True
        self.assertEqual(order_cancel._cancel_reliance(self.d, OID), "Cancelled")

    def test_already_cancelled_is_reported_without_clicking(self):
        STATE["cancelled"] = True
        self.assertEqual(order_cancel._cancel_reliance(self.d, OID), "Cancelled")

    def test_missing_cancel_button_is_an_honest_error(self):
        STATE["has_cancel"] = False
        with self.assertRaises(RuntimeError) as cm:
            order_cancel._cancel_reliance(self.d, OID)
        self.assertIn("shows no 'Cancel Order'", str(cm.exception)); self.assertFalse(STATE["cancelled"])

    def test_unknown_order_is_an_honest_error(self):
        with self.assertRaises(RuntimeError) as cm:
            order_cancel._cancel_reliance(self.d, "RD000")
        self.assertIn("was not found", str(cm.exception))

    def test_engine_key_for_reliance(self):
        self.assertEqual(order_cancel.ENGINE_KEYS.get("Reliance Digital"), "reliance")
        self.assertIn("Reliance Digital", order_cancel.SUPPORTED)


if __name__ == "__main__":
    unittest.main()
