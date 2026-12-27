"""17 Dec 2026 14:00-14:06 (live recon, JioMart profiles 1 and 2, NOYMI cable, card 1111): JioMart's /cart/bag stayed on
grey placeholders (div.index__cartBox / div.index__sk) while the header badge counted the item and the product page
showed the '− 1 +' stepper. The app read the page text, pressed Add to Cart again (badge 1 -> 2) and the clean-up said
'verified empty' about a cart that never drew. Replicas of those pages on a local server (headless Chrome, no store)."""
import os, sys, threading, unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock
from urllib.parse import parse_qs, urlparse
sys.path.insert(0, str(Path(__file__).resolve().parent)); sys.path.insert(0, str(Path(__file__).resolve().parent / "automation"))
import tests_support  # noqa: F401,E402

TITLE = "NOYMI USB-A to Micro USB Charging Cable for Andriod Devices -6.6 FT & 3.3 FT(Pack of 2)"
OTHER = "Urbn 60 W Pro Cord USB Type C to Type C Power Cable, White"
STATE: dict = {}


def reset(**kw):
    STATE.clear()
    STATE.update({"cart": "items", "items": [], "pdp": "add", "badge": None, "hits": {}, "adds": 0, "minus": 0, "spa": False})
    STATE.update(kw)


def header(spa=False):
    badge = STATE["badge"] if STATE["badge"] is not None else sum(q for _, q in STATE["items"])
    click = (" onclick=\"event.preventDefault(); fetch('/cart-items').then(r => r.text()).then(h => {"
             " history.pushState({}, '', '/cart/bag'); document.getElementById('main').innerHTML = h; })\"") if spa else ""
    span = f"<span class='UtilitySection__cartBadge' style='display:inline-block;width:20px;height:20px'>{badge}</span>" if badge else ""
    return (f"<header style='height:60px'><a class='UtilitySection__utilityLink' href='/cart/bag' style='display:inline-block;"
            f"width:48px;height:40px'{click}>cart{span}</a></header>")


def cart_items_html():
    if not STATE["items"]:
        return "<div style='width:600px;height:80px'>Your cart is empty!</div>"
    rows = []
    for i, (title, qty) in enumerate(STATE["items"]):
        rows.append(f"<div class='cart-item__productCard' style='width:700px;height:90px'><div>{title}</div><div>₹149</div>"
                    f"<button class='cart-item__quantityBtnMinus' style='width:30px;height:30px' onclick=\"fetch('/minus?i={i}')"
                    f".then(() => location.reload())\">−</button><span class='cart-item__quantityDisplay'>{qty}</span>"
                    f"<button style='width:30px;height:30px'>+</button></div>")
    return "".join(rows) + "<button style='width:200px;height:40px'>Proceed to pay</button>"


SKELETON = ("<div class='index__cartBox' style='width:800px;height:400px'><div class='index__headerRow'>"
            "<div class='index__sk index__deliveryTime' style='width:300px;height:20px;background:#eee'></div></div>"
            "<div class='index__itemRow'><div class='index__sk index__itemImage' style='width:70px;height:70px;background:#eee'></div></div></div>")


def cart_page():
    hits = STATE["hits"].get("/cart/bag", 0)
    mode = STATE["cart"]
    if mode == "skeleton" or (mode == "reload" and hits <= 1):
        body = SKELETON
    else:
        body = cart_items_html()
    return header(STATE["spa"]) + f"<div id=main>{body}</div>"


def pdp_page():
    if STATE["pdp"] == "stepper":
        qty = next((q for t, q in STATE["items"] if t == TITLE), 1)
        buy = (f"<div class='qtyStepper' style='display:flex;width:300px;height:40px'><button style='width:40px'>−</button>"
               f"<span style='width:40px'>{qty}</span><button style='width:40px'>+</button></div>")
    elif STATE["pdp"] == "add":
        buy = ("<button class='addToCartButton' style='width:300px;height:40px' onclick=\"fetch('/add').then(() => {"
               "this.outerHTML = '<div style=\\'display:flex;width:300px;height:40px\\'><button style=\\'width:40px\\'>−</button>"
               "<span style=\\'width:40px\\'>1</span><button style=\\'width:40px\\'>+</button></div>'; })\">Add to Cart</button>")
    else:  # 'none': nothing to press (sold out)
        buy = "<div style='width:300px;height:40px'>Currently unavailable</div>"
    return header() + f"<h1>{TITLE}</h1><div>₹149</div>{buy}"


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_GET(self):  # noqa: N802
        u = urlparse(self.path)
        STATE["hits"][u.path] = STATE["hits"].get(u.path, 0) + 1
        if u.path == "/cart/bag":
            html = cart_page()
        elif u.path == "/cart-items":
            html = cart_items_html()
        elif u.path == "/":
            html = header(STATE["spa"]) + "<div id=main><h2>JioMart home</h2></div>"
        elif u.path == "/p/noymi":
            html = pdp_page()
        elif u.path == "/add":
            STATE["adds"] += 1
            for i, (t, q) in enumerate(STATE["items"]):
                if t == TITLE:
                    STATE["items"][i] = (t, q + 1)
                    break
            else:
                STATE["items"].append((TITLE, 1))
            html = "ok"
        elif u.path == "/minus":
            STATE["minus"] += 1
            i = int(parse_qs(u.query)["i"][0])
            t, q = STATE["items"][i]
            STATE["items"][i] = (t, q - 1)
            STATE["items"] = [x for x in STATE["items"] if x[1] > 0]
            html = "ok"
        else:
            self.send_response(404); self.end_headers(); return
        data = ("<meta charset=utf-8><body>" + html).encode("utf-8")
        self.send_response(200); self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(data))); self.end_headers(); self.wfile.write(data)


class Eng:
    brand = "JioMart"
    driver_account = 1
    final_approved = True

    def __init__(self):
        self.logs = []
        self.run_context = {"account": 1}
        self.state = {}
        self.lock = threading.Lock()

    def log(self, m, level="INFO"):
        self.logs.append((level, m))

    def raise_if_cancelled(self):
        pass


@unittest.skipIf(os.environ.get("SKIP_BROWSER_TESTS"), "browser tests disabled")
class JioMartCartHeal(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from selenium import webdriver
        cls.srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()
        cls.base = f"http://127.0.0.1:{cls.srv.server_address[1]}"
        o = webdriver.ChromeOptions(); o.add_argument("--headless=new"); o.add_argument("--window-size=1300,900")
        cls.d = webdriver.Chrome(options=o)
        import unified_automation as ua
        cls.ua = ua
        cls.patches = [mock.patch.object(ua, "JIOMART_CART_WAITS", (2.0, 2.0, 2.0)),
                       mock.patch.object(ua, "JIOMART_PDP_WAIT", 3.0),
                       mock.patch.object(ua, "JIOMART_HOME", cls.base + "/")]
        for p in cls.patches:
            p.start()

    @classmethod
    def tearDownClass(cls):
        for p in cls.patches:
            p.stop()
        cls.d.quit(); cls.srv.shutdown()

    def confirm(self, quantity=1):
        e = Eng()
        self.d.get(self.base + "/cart/bag")
        self.ua._jiomart_confirm_in_cart(self.d, e, TITLE, self.base + "/p/noymi", self.base + "/cart/bag", quantity)
        return e

    # --- the live failure: cart never draws ---
    def test_cart_that_never_draws_stops_honestly_and_never_adds_again(self):
        reset(cart="skeleton", items=[(TITLE, 1)], pdp="stepper")
        with self.assertRaises(RuntimeError) as ctx:
            self.confirm()
        msg = str(ctx.exception)
        self.assertIn("cart page did not finish loading", msg)  # bulk_fill.STORE_NOT_ANSWERING still matches
        self.assertIn("grey placeholders", msg)
        self.assertIn("reloaded it", msg)
        self.assertIn("header cart icon", msg)
        self.assertIn("quantity 1", msg)
        self.assertIn("JioMart's header counts 1 item", msg)
        self.assertIn("Nothing was ordered", msg)
        self.assertEqual(STATE["adds"], 0, "Add to Cart must not be pressed while the cart page is not drawing")
        self.assertGreaterEqual(STATE["hits"].get("/cart/bag", 0), 2, "the cart was reloaded")
        self.assertEqual(STATE["hits"].get("/", 0), 1, "the header cart icon route was tried from the home page")

    def test_slow_cart_heals_with_a_reload(self):
        reset(cart="reload", items=[(TITLE, 1)], pdp="stepper")
        e = self.confirm()
        self.assertTrue(any("reloading it" in m for _, m in e.logs), e.logs)
        self.assertTrue(any(lvl == "SUCCESS" and "is in the JioMart cart" in m and "quantity 1" in m for lvl, m in e.logs), e.logs)
        self.assertEqual(STATE["adds"], 0)

    def test_cart_reached_through_the_header_cart_icon(self):
        # the direct URL never draws, the store's own header link (single-page navigation) does
        reset(cart="skeleton", items=[(TITLE, 1)], pdp="stepper", spa=True)
        e = self.confirm()
        self.assertTrue(any("header cart icon" in m for _, m in e.logs), e.logs)
        self.assertTrue(any(lvl == "SUCCESS" and "is in the JioMart cart" in m for lvl, m in e.logs), e.logs)
        self.assertEqual(STATE["adds"], 0)

    # --- the cart draws ---
    def test_item_missing_is_added_once_from_an_enabled_add_button(self):
        reset(cart="items", items=[], pdp="add")
        e = self.confirm()
        self.assertEqual(STATE["adds"], 1)
        self.assertTrue(any(lvl == "SUCCESS" and "is in the JioMart cart" in m for lvl, m in e.logs), e.logs)

    def test_item_missing_but_stepper_on_product_page_is_not_added_again(self):
        reset(cart="items", items=[], pdp="stepper")
        with self.assertRaises(RuntimeError) as ctx:
            self.confirm()
        self.assertIn("although its product page shows it in the cart", str(ctx.exception))
        self.assertEqual(STATE["adds"], 0)

    def test_item_missing_and_nothing_to_press(self):
        reset(cart="items", items=[], pdp="none")
        with self.assertRaises(RuntimeError) as ctx:
            self.confirm()
        self.assertIn("no usable 'Add to Cart'", str(ctx.exception))
        self.assertEqual(STATE["adds"], 0)

    def test_double_added_unit_is_taken_off_for_a_single_order(self):
        reset(cart="items", items=[(TITLE, 2)], pdp="stepper")
        e = self.confirm()
        self.assertEqual(STATE["minus"], 1)
        self.assertEqual(STATE["items"], [(TITLE, 1)])
        self.assertTrue(any(lvl == "SUCCESS" and "quantity 1" in m for lvl, m in e.logs), e.logs)

    def test_bulk_quantity_is_left_to_the_quantity_step(self):
        reset(cart="items", items=[(TITLE, 2)], pdp="stepper")
        self.confirm(quantity=2)
        self.assertEqual(STATE["minus"], 0)

    def test_other_items_in_the_cart_stop_the_run(self):
        reset(cart="items", items=[(TITLE, 1), (OTHER, 1)], pdp="stepper")
        with self.assertRaises(RuntimeError) as ctx:
            self.confirm()
        self.assertIn("also holds 1 other item", str(ctx.exception))
        self.assertIn("Urbn", str(ctx.exception))

    def test_page_text_elsewhere_is_not_the_cart(self):
        # 'NOYMI ... Micro USB' only in a recommendation strip, not in an item card: not in the cart
        reset(cart="items", items=[(OTHER, 1)])
        self.d.get(self.base + "/cart/bag")
        self.d.execute_script("document.body.insertAdjacentHTML('beforeend', arguments[0])",
                              f"<div style='width:600px;height:40px'>You may also like: {TITLE}</div>")
        state = self.ua._jiomart_wait_cart(self.d, Eng(), 1)
        self.assertEqual(state["status"], "items")
        words = self.ua._jiomart_title_words(TITLE)
        self.assertFalse(any(self.ua._jiomart_item_matches(it["text"], words) for it in state["items"]))

    # --- the clean-up never calls an undrawn cart 'empty' ---
    def test_cleanup_check_refuses_an_undrawn_cart(self):
        reset(cart="skeleton", items=[(OTHER, 2)], badge=2)
        self.d.get(self.base + "/cart/bag")
        e = Eng()
        with self.assertRaises(RuntimeError) as ctx:
            self.ua._jiomart_require_cart(self.d, e, self.base + "/cart/bag", "after the clean-up")
        self.assertIn("cart page did not finish loading", str(ctx.exception))
        self.assertIn("counts 2 item", str(ctx.exception))

    def test_cleanup_check_accepts_an_empty_cart(self):
        reset(cart="items", items=[])
        self.d.get(self.base + "/cart/bag")
        state = self.ua._jiomart_require_cart(self.d, Eng(), self.base + "/cart/bag", "after the clean-up")
        self.assertEqual(state["status"], "empty")

    # --- product page reading (used before the first Add to Cart) ---
    def test_product_page_stepper_and_add_button(self):
        reset(items=[(TITLE, 1)], pdp="stepper")
        self.d.get(self.base + "/p/noymi")
        info = self.ua._jiomart_wait_product(self.d, 2)
        self.assertEqual(info.get("qty"), 1)
        reset(pdp="add")
        self.d.get(self.base + "/p/noymi")
        info = self.ua._jiomart_wait_product(self.d, 2)
        self.assertIsNone(info.get("qty"))
        self.assertTrue(info.get("addEnabled"))

    def test_product_page_before_hydration_is_not_ready(self):
        reset(pdp="add")
        self.d.get(self.base + "/p/noymi")
        self.d.execute_script("document.querySelector('header').remove()")  # header not drawn yet (14:05:21 screenshot)
        info = self.ua._jiomart_wait_product(self.d, 1)
        self.assertFalse(info.get("hydrated"))


if __name__ == "__main__":
    unittest.main()
