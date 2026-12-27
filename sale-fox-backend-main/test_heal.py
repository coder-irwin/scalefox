"""18 Dec 2026 (self-healing phase 2): heal.act / dismiss_overlays / recover on replica pages in headless Chrome.
Each page reproduces a failure seen live (6-17 Dec). No store is contacted and nothing is paid."""
import base64, os, sys, unittest
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent)); sys.path.insert(0, str(Path(__file__).resolve().parent / "automation"))
import tests_support  # noqa: F401,E402
import heal  # noqa: E402


class Eng:
    def __init__(self): self.logs = []
    def log(self, m, level="INFO"): self.logs.append((level, m))


def page(html):
    return "data:text/html;base64," + base64.b64encode(html.encode()).decode()


@unittest.skipIf(os.environ.get("SKIP_BROWSER_TESTS"), "browser tests disabled")
class HealReplicaTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from selenium import webdriver
        o = webdriver.ChromeOptions(); o.add_argument("--headless=new"); o.add_argument("--window-size=1200,900")
        cls.d = webdriver.Chrome(options=o)

    @classmethod
    def tearDownClass(cls):
        cls.d.quit()

    def js(self, s):
        return self.d.execute_script(s)

    def test_invisible_input_over_the_words(self):
        # Amazon 17 Dec 22:26: the words are a span; the clickable thing is a transparent input on top
        self.d.get(page("""<div id=s style="position:fixed;top:80px;left:80px;width:500px;background:#fff" role=dialog>
          <p>Your card is not saved yet</p>
          <span class=a-button style="position:relative;display:inline-block;width:190px;height:32px">
            <span class=a-button-text>Continue without saving</span>
            <input class=a-button-input type=submit value="" style="position:absolute;inset:0;opacity:0;width:100%;height:100%"
              onclick="document.getElementById('s').remove()"></span>
          <span class=a-button><span class=a-button-text onclick="window.saved=1">Save card &amp; continue</span></span></div>"""))
        closed = heal.dismiss_overlays(self.d, Eng())
        self.assertEqual(closed, ["save card"])
        self.assertFalse(self.js("return !!document.getElementById('s')"))
        self.assertFalse(self.js("return !!window.saved"))

    def test_notification_prompt_is_denied_never_allowed(self):
        self.d.get(page("""<div id=n role=dialog style="position:fixed;top:10px;left:10px;width:400px;height:120px;background:#eee">
          Flipkart wants to show desktop updates <button onclick="window.allowed=1">Allow</button>
          <button onclick="document.getElementById('n').remove()">Not now</button></div>"""))
        self.assertEqual(heal.dismiss_overlays(self.d, Eng()), ["notifications"])
        self.assertFalse(self.js("return !!window.allowed"))

    def test_other_wording_is_found_and_click_verified(self):
        # 'Could not find a JioMart checkout button' (49 failures): the label differed a little
        self.d.get(page("""<h1>Cart</h1><div><span>Total ₹149</span></div>
          <button onclick="document.body.innerHTML='<h1>Delivery address</h1>'">Proceed to Checkout</button>"""))
        r = heal.act(self.d, Eng(), "go to checkout", ["checkout", "proceed to checkout", "place order"])
        self.assertTrue(r["ok"], r)
        self.assertIn("Delivery address", self.js("return document.body.innerText"))

    def test_click_that_does_nothing_tries_the_next_way(self):
        # Flipkart 16 Dec: element.click() on 'Cancel' did nothing; a real mouse press worked
        self.d.get(page("""<div id=c style="display:inline-block;padding:10px;background:#ddd">Continue</div>
          <script>let n=0; const c=document.getElementById('c');
          c.addEventListener('click', ()=>{ if (++n >= 2) document.body.innerHTML='<h2>Next step</h2>'; });</script>"""))
        e = Eng()
        r = heal.act(self.d, e, "continue", ["continue"], expect=lambda d: "Next step" in d.execute_script("return document.body.innerText"))
        self.assertTrue(r["ok"], r)
        self.assertNotEqual(r["how"], "click")
        self.assertTrue(any("Healed 'continue'" in m for _, m in e.logs))

    def test_payment_action_is_refused(self):
        self.d.get(page("""<button onclick="window.paid=1">Place your order</button>"""))
        r = heal.act(self.d, Eng(), "next", ["place your order"])
        self.assertFalse(r["ok"]); self.assertFalse(self.js("return !!window.paid"))
        self.assertIn("payment action", " ".join(r["tries"]))

    def test_save_and_allow_never_pressed_even_if_asked(self):
        self.d.get(page("""<button onclick="window.saved=1">Save card</button>"""))
        r = heal.act(self.d, Eng(), "x", ["save card"])
        self.assertFalse(r["ok"]); self.assertFalse(self.js("return !!window.saved"))

    def test_popup_over_the_button_is_closed_first(self):
        self.d.get(page("""<button id=b onclick="document.body.innerHTML='<h2>Payment</h2>'">Proceed to Payment</button>
          <div id=o role=dialog style="position:fixed;inset:0;background:rgba(0,0,0,.5)">
            <div style="background:#fff;width:300px;margin:100px">Download the app for faster checkout
            <button onclick="document.getElementById('o').remove()">Not now</button></div></div>"""))
        r = heal.act(self.d, Eng(), "to payment", ["proceed to payment"])
        self.assertTrue(r["ok"], r)

    def test_recover_by_reload(self):
        self.d.execute_script("window.name=''")
        self.d.get(page("""<script>if(window.name!=='x'){window.name='x';document.write('<p>Something went wrong</p>')}
          else document.write('<p>Order Summary</p>')</script>"""))
        how = heal.recover(self.d, Eng(), "flipkart", lambda d: "Order Summary" in d.execute_script("return document.body.innerText"))
        self.assertIn(how, ("reload",))





@unittest.skipIf(os.environ.get("SKIP_BROWSER_TESTS"), "browser tests disabled")
class CartToCheckoutHealTests(unittest.TestCase):
    """'Could not find a JioMart / Amazon checkout button' (69 failures, 6-17 Dec): the step now verifies that the cart
    was left and heals (other wordings, other presses, pop-ups, reload) before stopping. Pages served over http
    (Chrome blocks a page from navigating to a data: address)."""
    @classmethod
    def setUpClass(cls):
        import functools, http.server, socketserver, tempfile, threading
        from selenium import webdriver
        cls.tmp = tempfile.TemporaryDirectory()
        root = Path(cls.tmp.name)
        (root / "checkout").mkdir()
        (root / "checkout" / "address.html").write_text("<h1>Select delivery address</h1>")
        (root / "cart1.html").write_text("""<h1>My Cart</h1><button id=b>Proceed to Checkout</button>
          <script>let n=0; document.getElementById('b').addEventListener('click', ()=>{ if (++n >= 2) location.href='/checkout/address.html'; });</script>""")
        (root / "cart2.html").write_text("""<h1>Shopping Cart</h1>
          <div id=o role=dialog style="position:fixed;inset:0;background:rgba(0,0,0,.6)"><div style="background:#fff;width:320px;margin:90px">
          Need anything else? <button onclick="document.getElementById('o').remove()">No thanks</button></div></div>
          <span id=s>Proceed to Buy</span>
          <script>document.getElementById('s').addEventListener('click', ()=>{ if (!document.getElementById('o')) location.href='/checkout/address.html'; });</script>""")
        (root / "cart3.html").write_text("<h1>Cart</h1><p>nothing here</p>")
        (root / "svc").mkdir(exist_ok=True)
        (root / "svc" / "select_address.json").write_text('{"status": true, "data": {"message": "No delivery available at your pincode."}}')
        (root / "jionodel.html").write_text("<h1>My Cart</h1><div id=c>Apple iPhone 17</div><button id=b>Proceed to Checkout</button>"
            "<script>document.getElementById('b').onclick=()=>{fetch('/svc/select_address.json').then(r=>r.json()).then(()=>{"
            "document.getElementById('c').innerText='Your cart is empty!';});};</script>")
        (root / "jiocartload.html").write_text("<h1>My Cart</h1><div>Apple iPhone 17</div><button id=b>Proceed to Checkout</button>"
            "<script>fetch('/svc/select_address.json').then(r=>r.json());"
            "document.getElementById('b').onclick=()=>{location.href='/jioempty.html';};</script>")
        (root / "jiolimit.html").write_text("<h1>My Cart</h1><div id=c>Apple iPhone 17</div><button id=b>Proceed to Checkout</button>"
            "<script>document.getElementById('b').onclick=()=>{const d=document.createElement('div');d.className='toast';"
            "d.innerText='Cart Updated. Max limit reached for 1 item';document.body.appendChild(d);"
            "setTimeout(()=>{d.remove();document.getElementById('c').innerText='Your cart is empty!';},800);};</script>")
        (root / "jioempty.html").write_text("<h1>Cart</h1><div>Your cart is empty!</div>")
        (root / "jionav.html").write_text("<h1>My Cart</h1><div>Apple iPhone 17</div><button id=b>Proceed to Checkout</button>"
            "<script>document.getElementById('b').onclick=()=>{location.href='/jiocheckout.html';};</script>")
        (root / "jiocheckout.html").write_text("<h1>Checkout</h1><script>fetch('/svc/select_address.json').then(r=>r.json())"
            ".then(()=>{location.href='/jioempty.html';});</script>")
        (root / "jio.html").write_text("<h1>My Cart</h1><button onclick=\"location.href='/checkout/address.html'\">Proceed to Checkout</button>")
        handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=str(root))
        handler.log_message = lambda *a, **k: None
        cls.srv = tests_support.ReplicaServer(("127.0.0.1", 0), handler)
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()
        cls.base = f"http://127.0.0.1:{cls.srv.server_address[1]}"
        o = webdriver.ChromeOptions(); o.add_argument("--headless=new"); o.add_argument("--window-size=1200,900")
        cls.d = webdriver.Chrome(options=o)

    @classmethod
    def tearDownClass(cls):
        cls.d.quit(); cls.srv.shutdown(); cls.srv.server_close(); cls.tmp.cleanup()

    def _engine(self):
        e = Eng(); e.raise_if_cancelled = lambda: None
        return e

    def test_first_press_ignored_then_healed(self):
        import unified_automation as ua
        self.d.get(self.base + "/cart1.html")
        e = self._engine()
        ua.continue_from_bulk_cart(self.d, e, "Reliance Digital")
        self.assertIn("Select delivery address", self.d.execute_script("return document.body.innerText"))
        self.assertTrue(any("cart to checkout" in m for _, m in e.logs))

    def test_popup_over_cart_closed_and_checkout_reached(self):
        import unified_automation as ua
        self.d.get(self.base + "/cart2.html")
        ua.continue_from_bulk_cart(self.d, self._engine(), "Amazon")
        self.assertIn("/checkout/", self.d.current_url)

    def test_no_button_still_stops_honestly(self):
        import unified_automation as ua
        self.d.get(self.base + "/cart3.html")
        with self.assertRaises(RuntimeError) as cm:
            ua.continue_from_bulk_cart(self.d, self._engine(), "Reliance Digital")
        self.assertIn("Checkout was stopped before payment", str(cm.exception))

    def test_jiomart_regreyed_cart_waits_without_reload(self):
        # 18 Dec 2026 12:55-13:04 live: the cart drew, went grey again, the self-heal reload blanked it once more
        import unified_automation as ua
        from unittest import mock
        self.d.get(self.base + "/jio.html")
        seq = iter([{"items": ["x"]}] + [{"items": []}] * 3)
        with mock.patch.object(ua, "_jiomart_cart_state", side_effect=lambda d: next(seq, {"items": ["x"]})), \
             mock.patch.object(self.d, "refresh", side_effect=AssertionError("JioMart cart must not be reloaded")):
            ua.continue_from_bulk_cart(self.d, self._engine(), "JioMart")
        self.assertIn("/checkout/", self.d.current_url)

    def test_jiomart_grey_cart_says_not_answering(self):
        import unified_automation as ua, bulk_fill
        from unittest import mock
        self.d.get(self.base + "/jio.html")
        seq = iter([{"items": ["x"]}])
        with mock.patch.object(ua, "_jiomart_cart_state", side_effect=lambda d: next(seq, {"items": []})), \
             mock.patch.object(ua, "JIOMART_CHECKOUT_WAIT", 2), \
             mock.patch.object(self.d, "refresh", side_effect=AssertionError("JioMart cart must not be reloaded")), \
             self.assertRaises(RuntimeError) as cm:
            ua.continue_from_bulk_cart(self.d, self._engine(), "JioMart")
        self.assertIn("not answering right now", str(cm.exception))
        self.assertTrue(bulk_fill.STORE_NOT_ANSWERING.search(str(cm.exception)))


    def test_jiomart_slow_move_to_checkout_is_waited_for(self):
        # 13:34 own test: after 'Proceed to checkout' JioMart showed grey placeholders > 8 s, then moved on
        import unified_automation as ua
        from unittest import mock
        (Path(self.tmp.name) / "jioslow.html").write_text("<h1>My Cart</h1><button onclick=\"setTimeout(()=>location.href='/checkout/address.html', 12000)\">Proceed to Checkout</button>")
        self.d.get(self.base + "/jioslow.html")
        state = {"n": 0}
        def cart_state(d):
            state["n"] += 1
            return {"items": ["x"]} if state["n"] <= 2 else {"items": []}  # grey after the press
        with mock.patch.object(ua, "_jiomart_cart_state", side_effect=cart_state), \
             mock.patch.object(self.d, "refresh", side_effect=AssertionError("JioMart cart must not be reloaded")):
            ua.continue_from_bulk_cart(self.d, self._engine(), "JioMart")
        self.assertIn("/checkout/", self.d.current_url)


    def test_jiomart_no_delivery_reason_is_reported(self):
        # 18 Dec 2026 18:37 network log: JioMart answered 'No delivery available at your pincode.' and removed the item
        import unified_automation as ua
        from unittest import mock
        self.d.get(self.base + "/jionodel.html")
        state = {"n": 0}
        def cart_state(d):
            state["n"] += 1
            return {"items": ["x"]} if state["n"] <= 2 else {"items": []}
        with mock.patch.object(ua, "_jiomart_cart_state", side_effect=cart_state), \
             mock.patch.object(ua, "JIOMART_CHECKOUT_WAIT", 5), \
             mock.patch.object(self.d, "refresh", side_effect=AssertionError("JioMart cart must not be reloaded")), \
             self.assertRaises(RuntimeError) as cm:
            ua.continue_from_bulk_cart(self.d, self._engine(), "JioMart")
        self.assertIn("No delivery available at your pincode", str(cm.exception))
        self.assertIn("not deliverable", str(cm.exception))


    def test_jiomart_no_delivery_reason_survives_page_loads(self):
        # 19:05 live: the press loads new pages (checkout runs the delivery check, then JioMart shows the empty cart)
        import unified_automation as ua
        from unittest import mock
        self.d.get(self.base + "/jionav.html")
        state = {"n": 0}
        def cart_state(d):
            state["n"] += 1
            return {"items": ["x"]} if state["n"] <= 2 else {"items": []}
        with mock.patch.object(ua, "_jiomart_cart_state", side_effect=cart_state), \
             mock.patch.object(ua, "JIOMART_CHECKOUT_WAIT", 5), \
             mock.patch.object(self.d, "refresh", side_effect=AssertionError("JioMart cart must not be reloaded")), \
             self.assertRaises(RuntimeError) as cm:
            ua.continue_from_bulk_cart(self.d, self._engine(), "JioMart")
        self.assertIn("No delivery available at your pincode", str(cm.exception))


    def test_jiomart_delivery_check_on_cart_load_is_caught(self):
        # 19:30 probe: JioMart checks delivery when the cart page LOADS, before 'Proceed to checkout' is pressed;
        # the watcher is installed when the window opens (as the launcher now does), so that answer is kept.
        import unified_automation as ua
        from unittest import mock
        self.d.get(self.base + "/jioempty.html")
        ua._jiomart_install_service_watch(self.d, fresh=True)       # launcher step, before the first cart load
        self.d.get(self.base + "/jiocartload.html")     # delivery check runs here, on load
        __import__("time").sleep(1)
        state = {"n": 0}
        def cart_state(d):
            state["n"] += 1
            return {"items": ["x"]} if state["n"] <= 2 else {"items": []}
        with mock.patch.object(ua, "_jiomart_cart_state", side_effect=cart_state), \
             mock.patch.object(ua, "JIOMART_CHECKOUT_WAIT", 5), \
             mock.patch.object(self.d, "refresh", side_effect=AssertionError("JioMart cart must not be reloaded")), \
             self.assertRaises(RuntimeError) as cm:
            ua.continue_from_bulk_cart(self.d, self._engine(), "JioMart")
        self.assertIn("No delivery available at your pincode", str(cm.exception))


    def test_jiomart_exchange_offer_answer_is_not_reported_as_delivery(self):
        # 19:55: 'No delivery available at your pincode.' from /ext/exchange-product/serviceability is about the
        # exchange (trade-in) offer; the item itself was deliverable. It must never become the reason.
        import unified_automation as ua
        (Path(self.tmp.name) / "ext").mkdir(exist_ok=True)
        (Path(self.tmp.name) / "ext" / "exchange-product-serviceability.json").write_text(
            '{"status": true, "data": {"message": "No delivery available at your pincode."}}')
        self.d.get(self.base + "/jioempty.html")
        ua._jiomart_install_service_watch(self.d, fresh=True)
        self.d.execute_script("return fetch('/ext/exchange-product-serviceability.json').then(r => r.json())")
        __import__("time").sleep(1)
        self.assertEqual(ua._jiomart_service_refusal(self.d), "")


    def test_jiomart_max_limit_popup_is_reported(self):
        # 19:59 live probe: JioMart's pop-up 'Cart Updated. Max limit reached for 1 item' (gone in seconds), then its
        # own script removed the only unit. The run names JioMart's purchase limit and suggests another profile.
        import unified_automation as ua
        from unittest import mock
        self.d.get(self.base + "/jioempty.html")
        ua._jiomart_install_service_watch(self.d, fresh=True)
        self.d.get(self.base + "/jiolimit.html")
        state = {"n": 0}
        def cart_state(d):
            state["n"] += 1
            return {"items": ["x"]} if state["n"] <= 2 else {"items": []}
        with mock.patch.object(ua, "_jiomart_cart_state", side_effect=cart_state), \
             mock.patch.object(ua, "JIOMART_CHECKOUT_WAIT", 5), \
             mock.patch.object(self.d, "refresh", side_effect=AssertionError("JioMart cart must not be reloaded")), \
             self.assertRaises(RuntimeError) as cm:
            ua.continue_from_bulk_cart(self.d, self._engine(), "JioMart")
        self.assertIn("Max limit reached for 1 item", str(cm.exception))
        self.assertIn("purchase limit", str(cm.exception))
        self.assertIn("another profile", str(cm.exception))


if __name__ == "__main__":
    unittest.main()
