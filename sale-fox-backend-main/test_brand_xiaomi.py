"""19 Dec 2026: Xiaomi / Mi India adapter (automation/brand_checkout/xiaomi.py) on SYNTHETIC test pages
(tests_data/brand/xiaomi/: small hand-written pages holding only the structure the adapter reads; every product, price,
person and number in them is made up). Pages are served from a local http.server in headless Chrome; no store is
contacted, nothing is typed, nothing is paid.
Where a step needs the page to react (pick a variant, Add to cart, cart stepper, Delete, Checkout), the test adds a few
lines of JavaScript that do what the store's page does (seen 18 Dec)."""
import json, os, shutil, sys, time, unittest
from pathlib import Path
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE)); sys.path.insert(0, str(HERE / "automation"))
import tests_support  # noqa: F401,E402
from brand_checkout import adapter_for  # noqa: E402
from brand_checkout.base import OK, NEEDS_ACCOUNT, STORE_REFUSED, UNSUPPORTED, FAILED, PAGE_CHANGED  # noqa: E402

SNAP = HERE / "tests_data" / "brand" / "xiaomi"

IN_STOCK = "buy_in_stock.html"
ALL_SOLD = "buy_all_sold_out.html"
ONE_SOLD = "buy_one_colour_sold_out.html"
PRODUCT = "product_page.html"
CART_PHONE = "cart_guest_with_item.html"
CART_ACC = "cart_guest_accessory_qty1.html"
CART_EMPTY = "cart_guest_empty.html"
LOGIN = "login_wall.html"
# 24 Dec 2026 live (signed-in profile, cart and 'Pay now'): mi.com's firewall page, served as text (Chrome showed its
# JSON viewer 'Pretty-print'); the page's words as seen, with a made-up reqID
MIWAF_TEXT = ("您的请求可能对网站造成安全威胁，请求已被阻断，如有疑问，请小米办公联系“MiWAF用户支持话题群”"
              "reqID: 0a1b2c3d4e5f60718293a4b5c6d7e8f9.1.10000001")
MIWAF = "miwaf_block.json"

# what the live buy page did: a radio click selects it inside its group
RADIO_SHIM = """
document.querySelectorAll('button[role=radio]').forEach(b => b.addEventListener('click', () => {
  b.closest('[role=radiogroup]').querySelectorAll('[role=radio]').forEach(x => x.setAttribute('aria-checked', 'false'));
  b.setAttribute('aria-checked', 'true'); window.radioClicks = (window.radioClicks || 0) + 1; }));
document.querySelectorAll('button.button-action__submit').forEach(b => b.addEventListener('click', () => {
  window.pressed = (window.pressed || []).concat([b.getAttribute('aria-label')]);
  if (b.getAttribute('aria-label') === 'Add to cart') location.href = arguments[0]; }));
"""

# what the live cart did: stepper +/- (limit 2, no message), Delete -> confirm dialog -> row removed, Checkout -> login
CART_SHIM = """
const loginUrl = arguments[0];
document.querySelectorAll('article.cart-item').forEach(row => {
  const q = row.querySelector('input.quantity-section__value');
  const inc = row.querySelector('button[aria-label="Increase Quantity"]');
  const dec = row.querySelector('button[aria-label="Decrease Quantity"]');
  const paint = () => { const v = +q.value;
    inc && inc.setAttribute('aria-disabled', v >= 2 ? 'true' : 'false');
    inc && inc.classList.toggle('quantity-section__button--disabled', v >= 2);
    dec && dec.setAttribute('aria-disabled', v <= 1 ? 'true' : 'false');
    dec && dec.classList.toggle('quantity-section__button--disabled', v <= 1); };
  inc && inc.addEventListener('click', () => { if (+q.value < 2) { q.value = +q.value + 1; q.setAttribute('value', q.value); } paint(); });
  dec && dec.addEventListener('click', () => { if (+q.value > 1) { q.value = +q.value - 1; q.setAttribute('value', q.value); } paint(); });
  const del = row.querySelector('.action-section button[aria-label=Delete]');
  del && del.addEventListener('click', () => {
    const m = document.createElement('div'); m.className = 'mi-modal mi-modal--dialog'; m.setAttribute('role', 'dialog');
    m.innerHTML = '<p>Are you sure to remove this product from shopping cart?</p><button>Cancel</button><button>Confirm</button>';
    m.querySelectorAll('button')[1].addEventListener('click', () => { row.remove(); m.remove(); });
    m.querySelectorAll('button')[0].addEventListener('click', () => m.remove());
    document.body.appendChild(m); });
});
const co = document.querySelector('button.cart-footer__submit');
co && co.addEventListener('click', () => { location.href = loginUrl; });
"""

# 19 Dec 2026 00:50 (dashboard run, background mode): right after Buy Now the action buttons read "Please select a
# product" until the SKU data arrives; this redraws them as the placeholder and restores them after arguments[0] ms
PLACEHOLDER_SHIM = """
const bs = [...document.querySelectorAll('button.button-action__submit')];
bs.forEach(b => { b.dataset.label = b.getAttribute('aria-label'); b.setAttribute('aria-label', 'Please select a product');
                  b.textContent = 'Please select a product'; });
setTimeout(() => bs.forEach(b => { b.setAttribute('aria-label', b.dataset.label); b.textContent = b.dataset.label; }),
           arguments[0]);
"""

# what the store's buy page does when one colour is sold out (seen 18 Dec; synthetic page: colour Green is sold out in
# every storage; any other colour is in stock). Choosing updates the sold-out marks, the action buttons and the summary
# line.
A7_SHIM = """
const sum = document.querySelector('p.order-list-section__title');
const paint = () => {
  const ck = [...document.querySelectorAll('button[role=radio][aria-checked=true]')].map(b => b.getAttribute('aria-label'));
  const sold = ck.includes('Green');
  document.querySelectorAll('button[role=radio]').forEach(b => {
    const storage = /GB/.test(b.getAttribute('aria-label'));
    b.classList.toggle('sku-select__button--sold-out', b.getAttribute('aria-label') === 'Green' || (storage && sold)); });
  document.querySelectorAll('button.button-action__submit').forEach(b => {
    const l = sold ? 'Notify Me' : 'Add to cart'; b.setAttribute('aria-label', l); b.textContent = l; });
  const colour = ck.find(x => !/GB/.test(x)), storage = ck.find(x => /GB/.test(x));
  sum.textContent = 'Test Phone X Lite ' + colour + ' ' + storage; };
document.querySelectorAll('button[role=radio]').forEach(b => b.addEventListener('click', () => {
  b.closest('[role=radiogroup]').querySelectorAll('[role=radio]').forEach(x => x.setAttribute('aria-checked', 'false'));
  b.setAttribute('aria-checked', 'true'); setTimeout(paint, 300); }));
document.querySelectorAll('button.button-action__submit').forEach(b => b.addEventListener('click', () => {
  window.pressed = (window.pressed || []).concat([b.getAttribute('aria-label')]); }));
"""


@unittest.skipIf(os.environ.get("SKIP_BROWSER_TESTS"), "browser tests disabled")
class XiaomiSnapshotTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import functools, http.server, socketserver, tempfile, threading
        from selenium import webdriver
        cls.tmp = tempfile.TemporaryDirectory()
        root = Path(cls.tmp.name)
        for f in SNAP.glob("*.html"):
            shutil.copy(f, root / f.name)
        (root / MIWAF).write_text(MIWAF_TEXT, encoding="utf-8")
        class Quiet(http.server.SimpleHTTPRequestHandler):
            def log_message(self, *a, **k):
                pass
        handler = functools.partial(Quiet, directory=str(root))
        cls.srv = tests_support.ReplicaServer(("127.0.0.1", 0), handler)
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()
        cls.base = f"http://127.0.0.1:{cls.srv.server_address[1]}"
        o = webdriver.ChromeOptions(); o.add_argument("--headless=new"); o.add_argument("--window-size=1400,950")
        cls.d = webdriver.Chrome(options=o)
        cls.d.set_page_load_timeout(30)

    @classmethod
    def tearDownClass(cls):
        cls.d.quit(); cls.srv.shutdown(); cls.srv.server_close(); cls.tmp.cleanup()

    def adapter(self, page=None, **req):
        if page:
            self.d.get(f"{self.base}/{page}")
        a = adapter_for("xiaomi")(self.d, request=req)
        a.wait_s = 2.5
        a.after_press_wait_s = 2.5  # live: 90 s for a slow Chrome (24 Dec 2026); replica pages answer at once
        return a

    def js(self, s, *a):
        return self.d.execute_script(s, *a)

    def url(self, page):
        return f"{self.base}/{page}"

    # --- registry / class facts --------------------------------------------------------------------------------
    def test_registry_and_alias(self):
        cls = adapter_for("mi")
        self.assertIs(cls, adapter_for("xiaomi"))
        self.assertEqual(cls.cart_url, "https://www.mi.com/in/cart/")
        self.assertFalse(cls.guest_checkout)

    # --- page kinds ----------------------------------------------------------------------------------------------
    def test_page_kinds(self):
        for page, kind in ((PRODUCT, "product"), (IN_STOCK, "buy"), (ALL_SOLD, "buy"), (CART_PHONE, "cart"),
                           (CART_EMPTY, "cart"), (LOGIN, "login")):
            with self.subTest(page=page):
                self.assertEqual(self.adapter(page).page_kind(), kind)

    def test_product_page_has_buy_now(self):
        a = self.adapter(PRODUCT)
        link = a.buy_now_link()
        self.assertIsNotNone(link)
        self.assertEqual(link.text.strip(), "Buy Now")
        self.assertEqual(a.read_variants(), [])

    # --- variants / stock ----------------------------------------------------------------------------------------
    def test_reads_variants_in_stock(self):
        a = self.adapter(IN_STOCK)
        v = a.read_variants()
        colours = [o["label"] for o in v if o["group"] == "Colour"]
        storage = [o["label"] for o in v if o["group"] == "Storage"]
        self.assertEqual(colours, ["Silver", "Alpha Blue", "Black"])
        self.assertEqual(storage, ["6 GB + 128 GB", "8 GB + 128 GB"])
        self.assertEqual(sorted(o["label"] for o in v if o["checked"]), ["8 GB + 128 GB", "Black"])
        self.assertFalse(any(o["sold_out"] for o in v))
        self.assertEqual(a.stock_state(), "in_stock")
        self.assertEqual(a.summary_title(), "Test Phone X Black 8 GB + 128 GB")
        self.assertTrue(all(x["label"] == "Add to cart" for x in a.read_actions()))

    def test_open_product_on_buy_page(self):
        a = self.adapter()
        r = a.open_product(self.url(IN_STOCK))
        self.assertEqual(r.state, OK, r)
        self.assertEqual(r.data["stock"], "in_stock")
        self.assertEqual(r.data["title"], "Test Phone X Black 8 GB + 128 GB")

    def test_all_sold_out_is_notify_me(self):
        a = self.adapter(ALL_SOLD)
        self.assertEqual(a.stock_state(), "sold_out")
        self.assertTrue(all(o["sold_out"] for o in a.read_variants()))
        self.js(RADIO_SHIM, self.url(CART_PHONE))
        r = a.add_to_cart()
        self.assertEqual(r.state, STORE_REFUSED, r)
        self.assertIn("NOTIFY ME", r.store_words.upper())
        self.assertIsNone(self.js("return window.pressed || null"))  # Notify Me never pressed

    def test_choose_variant_clicks_and_verifies(self):
        a = self.adapter(IN_STOCK)
        self.js(RADIO_SHIM, self.url(CART_PHONE))
        r = a.choose_variant({"colour": "alpha blue", "ram": "6GB", "storage": "128GB"})
        self.assertEqual(r.state, OK, r)
        self.assertEqual(sorted(r.data["chosen"]), ["6 GB + 128 GB", "Alpha Blue"])
        self.assertEqual(self.js("return window.radioClicks"), 2)

    def test_choose_variant_not_offered(self):
        a = self.adapter(IN_STOCK)
        r = a.choose_variant({"colour": "Gold"})
        self.assertEqual(r.state, FAILED, r)
        self.assertIn("Black", r.detail)

    def test_chosen_variant_sold_out_is_refused(self):
        a = self.adapter(ONE_SOLD)
        r = a.choose_variant({"colour": "Green", "storage": "4 GB + 64 GB"})
        self.assertEqual(r.state, STORE_REFUSED, r)
        self.assertEqual(r.store_words, "Looking to purchase this product? Click 'NOTIFY ME'")

    # --- add to cart / cart --------------------------------------------------------------------------------------
    def test_add_to_cart_lands_in_cart_with_the_item(self):
        a = self.adapter(IN_STOCK)
        a.chosen_title = a.summary_title()
        self.js(RADIO_SHIM, self.url(CART_PHONE))
        r = a.add_to_cart()
        self.assertEqual(r.state, OK, r)
        self.assertEqual(r.data["cart"], ["Test Phone X Black 8 GB + 128 GB"])

    def test_add_to_cart_when_the_cart_never_opens_by_itself_checks_the_cart(self):
        # 24 Dec 2026 15:40 live: the press worked but mi.com showed the cart only after 113 s; the app now opens the
        # cart itself and looks for the phone (Add to cart is pressed once only)
        a = self.adapter(IN_STOCK)
        a.chosen_title = a.summary_title()
        a.after_press_wait_s = 1.0
        a.cart_url = self.url(CART_PHONE)
        self.js(RADIO_SHIM.replace("location.href = arguments[0];", "window.silentAdd = true;"), "")
        r = a.add_to_cart()
        self.assertEqual(r.state, OK, r)
        self.assertEqual(r.data["cart"], ["Test Phone X Black 8 GB + 128 GB"])

    def test_add_to_cart_that_really_did_nothing_still_fails(self):
        a = self.adapter(IN_STOCK)
        a.chosen_title = a.summary_title()
        a.after_press_wait_s = 1.0
        a.cart_url = self.url(CART_EMPTY) if "CART_EMPTY" in globals() else self.url("cart_guest_empty.html")
        self.js(RADIO_SHIM.replace("location.href = arguments[0];", "window.silentAdd = true;"), "")
        r = a.add_to_cart()
        self.assertEqual(r.state, FAILED, r)
        self.assertIn("neither opened the cart", r.detail)

    def test_open_cart_reads_phone_line_with_max_1(self):
        a = self.adapter()
        a.cart_url = self.url(CART_PHONE)
        r = a.open_cart()
        self.assertEqual(r.state, OK, r)
        self.assertEqual(len(r.data["items"]), 1)
        line = r.data["items"][0]
        self.assertEqual(line["title"], "Test Phone X Black 8 GB + 128 GB")
        self.assertIsNone(line["qty"])
        self.assertEqual(line["notice"], "Max 1")
        q = a.set_quantity(2)
        self.assertEqual(q.state, STORE_REFUSED, q)
        self.assertEqual(q.store_words, "Max 1")
        self.assertEqual(a.set_quantity(1).state, OK)

    def test_accessory_stepper_and_limit(self):
        a = self.adapter(CART_ACC)
        self.js(CART_SHIM, self.url(LOGIN))
        r = a.set_quantity(2)
        self.assertEqual(r.state, OK, r)
        self.assertEqual(a.cart_rows()[0]["qty"], 2)
        r = a.set_quantity(3)
        self.assertEqual(r.state, STORE_REFUSED, r)
        self.assertEqual(r.data["quantity"], 2)
        self.assertEqual(a.set_quantity(1).state, OK)

    def test_clean_cart_confirms_removal(self):
        a = self.adapter(CART_PHONE)
        self.js(CART_SHIM, self.url(LOGIN))
        r = a.clean_cart("")
        self.assertEqual(r.state, OK, r)
        self.assertEqual(r.data["removed"], ["Test Phone X Black 8 GB + 128 GB"])
        self.assertEqual(a.cart_rows(), [])

    def test_clean_cart_keeps_wanted_line(self):
        a = self.adapter(CART_PHONE)
        self.js(CART_SHIM, self.url(LOGIN))
        r = a.clean_cart("Test Phone X Black")
        self.assertEqual(r.state, OK, r)
        self.assertEqual(r.data["removed"], [])

    def test_empty_guest_cart(self):
        a = self.adapter()
        a.cart_url = self.url(CART_EMPTY)
        r = a.open_cart()
        self.assertEqual(r.state, OK, r)
        self.assertEqual(r.data["items"], [])
        self.assertIn("Your shopping cart is empty", r.store_words)
        s = a.sign_in_check()
        self.assertEqual(s.state, NEEDS_ACCOUNT, s)
        self.assertIn("Login to view your shopping cart", s.store_words)

    # --- login wall ---------------------------------------------------------------------------------------------
    def test_checkout_goes_to_login_wall(self):
        a = self.adapter(CART_PHONE)
        self.js(CART_SHIM, self.url(LOGIN) + "?followup=/in/checkout")
        r = a.start_checkout()
        self.assertEqual(r.state, OK, r)
        s = a.sign_in_check()
        self.assertEqual(s.state, NEEDS_ACCOUNT, s)
        self.assertIn("Sign in", s.store_words)
        self.assertEqual(self.js("return document.querySelector('input[name=password]').value"), "")
        self.assertEqual(self.js("return document.querySelector('input[name=account]').value"), "")
        for step in (a.select_address({}), a.set_gst("29ABCDE1234F1Z5"), a.select_payment("upi"), a.final_review()):
            self.assertEqual(step.state, NEEDS_ACCOUNT, step)

    def test_buy_page_banner_means_signed_out(self):
        s = self.adapter(IN_STOCK).sign_in_check()
        self.assertEqual(s.state, NEEDS_ACCOUNT, s)
        self.assertEqual(s.store_words, "To facilitate your purchase, please Login sooner the better!")

    def test_guest_account_page_means_signed_out(self):
        s = self.adapter("account_page_guest.html").sign_in_check()
        self.assertEqual(s.state, NEEDS_ACCOUNT, s)
        self.assertEqual(s.store_words, "Sign in / Sign up")

    def test_buy_url_goes_straight_to_the_buy_page(self):
        a = self.adapter()
        self.assertEqual(a._buy_url("https://www.mi.com/in/product/test-phone-x/"),
                         "https://www.mi.com/in/product/test-phone-x/buy/")
        self.assertEqual(a._buy_url("https://www.mi.com/in/product/test-phone-x/buy/?gid=1000000001"),
                         "https://www.mi.com/in/product/test-phone-x/buy/?gid=1000000001")
        self.assertEqual(a._buy_url("https://www.mi.com/in/product/bundle/1000000002"),
                         "https://www.mi.com/in/product/bundle/1000000002")

    def test_add_waits_for_the_placeholder_button(self):
        # the dashboard run stopped here: 'No Add to cart button (stock reads unknown)'
        a = self.adapter(IN_STOCK)
        a.chosen_title = a.summary_title()
        self.js(RADIO_SHIM, self.url(CART_PHONE))
        self.js(PLACEHOLDER_SHIM, 1500)
        self.assertEqual(a.stock_state(), "unknown")
        r = a.add_to_cart()
        self.assertEqual(r.state, OK, r)
        self.assertEqual(r.data["cart"], ["Test Phone X Black 8 GB + 128 GB"])

    def test_open_product_waits_for_real_stock(self):
        a = self.adapter()
        self.d.get(self.url(IN_STOCK))
        self.js(PLACEHOLDER_SHIM, 1500)
        r = a.open_product(self.url(IN_STOCK) + "#again")   # same page, still the placeholder for 1.5 s
        self.assertEqual(r.state, OK, r)
        self.assertEqual(r.data["stock"], "in_stock")

    def test_sold_out_default_picks_an_in_stock_variant(self):
        a = self.adapter(ONE_SOLD)
        self.js(A7_SHIM)
        self.assertEqual(a.stock_state(), "sold_out")
        r = a.choose_variant({})
        self.assertEqual(r.state, OK, r)
        self.assertTrue(r.data.get("auto_picked"))
        self.assertEqual(a.stock_state(), "in_stock")
        self.assertNotIn("Green", r.data["title"])
        self.assertIsNone(self.js("return window.pressed || null"))  # Notify Me never pressed

    def test_asked_sold_out_variant_is_not_swapped(self):
        a = self.adapter(ONE_SOLD)
        self.js(A7_SHIM)
        r = a.choose_variant({"colour": "Green"})
        self.assertEqual(r.state, STORE_REFUSED, r)
        self.assertEqual(a.add_to_cart().state, STORE_REFUSED)
        self.assertIsNone(self.js("return window.pressed || null"))

    def test_invisible_recaptcha_frame_is_not_a_bot_check(self):
        # 19 Dec 2026 background run: open_cart stopped on 'captcha frame' although the cart showed no challenge
        a = self.adapter(CART_PHONE)
        self.js("""const f = document.createElement('iframe');
                   f.src = '/recaptcha/api2/anchor?k=x&size=invisible'; f.width = 256; f.height = 60;
                   document.body.appendChild(f);""")
        self.assertEqual(a._bot_check(), "")
        self.js("""const f = document.createElement('iframe');
                   f.src = '/recaptcha/api2/bframe?k=x'; f.width = 400; f.height = 580; document.body.appendChild(f);""")
        self.assertEqual(a._bot_check(), "captcha frame")

    def test_miwaf_block_page_is_mis_refusal_with_the_reqid(self):
        from brand_checkout.xiaomi import miwaf_block, MIWAF_DETAIL
        w = miwaf_block("Pretty-print\n" + MIWAF_TEXT)
        self.assertEqual(w["req_id"], "0a1b2c3d4e5f60718293a4b5c6d7e8f9.1.10000001")
        self.assertIn(MIWAF_DETAIL, w["detail"])
        self.assertIn("请求已被阻断", w["words"])
        self.assertIsNone(miwaf_block("Your shopping cart is empty."))
        for step in ("open_cart", "open_product"):
            with self.subTest(step=step):
                a = self.adapter()
                a.cart_url = self.url(MIWAF)
                t0 = time.time()
                r = a.open_cart() if step == "open_cart" else a.open_product(self.url(MIWAF))
                self.assertLess(time.time() - t0, 2.0)              # no waiting out the timeout on the block page
                self.assertEqual(r.state, STORE_REFUSED, r)
                self.assertIn("Mi's firewall blocked the request (MiWAF)", r.detail)
                self.assertIn("0a1b2c3d4e5f60718293a4b5c6d7e8f9.1.10000001", r.detail)
                self.assertIn("MiWAF", r.store_words)
                self.assertEqual(r.data["blocked_by"], "MiWAF")
        # any later step on the block page says the same, whatever it was looking for
        a = self.adapter(MIWAF)
        for r in (a.clean_cart(""), a.start_checkout(), a.final_review()):
            self.assertEqual(r.state, STORE_REFUSED, r)
            self.assertIn("MiWAF", r.detail)

    def test_miwaf_row_is_final_never_retried(self):
        import bulk_runner
        from brand_checkout import orders as brand_orders
        a = self.adapter()
        a.cart_url = self.url(MIWAF)
        r = a.open_cart()
        msg = str(brand_orders.step_error("Xiaomi", {"state": r.state, "stopped_at": r.step, "detail": r.detail,
                                                     "store_words": r.store_words}))
        self.assertIn("refused at 'open_cart'", msg)
        self.assertNotIn("page changed", msg)
        self.assertTrue(bulk_runner.brand_final(msg), msg)
        self.assertFalse(bulk_runner.is_recoverable(msg), msg)
        # the payment-step wording (after 'Pay now') is final too
        self.assertFalse(bulk_runner.is_recoverable("'Pay now' was pressed on Xiaomi but its payment page did not "
                                                    "open. It says: 'Mi's firewall blocked the request (MiWAF)'. "
                                                    "Nothing was paid."))

    def test_no_pincode_checker_and_account_steps_unsupported(self):
        a = self.adapter(IN_STOCK)
        self.assertEqual(a.set_pincode("110001").state, UNSUPPORTED)
        # 23 Dec 2026: the payment step is built (signed in); off the checkout page it says the page is not there
        self.assertEqual(a.select_payment("upi").state, PAGE_CHANGED)


# ------------------------------------------------------------------------------------------------------------------
# 23 Dec 2026: SIGNED-IN pages, SYNTHETIC (hand-written with the structure seen signed in; all values made up):
#   checkout_signed_in.html     /in/checkout (Delivery address card, GSTIN box, Standard Delivery, Online payment /
#                               Cash On Delivery radios, Total ₹14,399 with "Points - ₹100", final button "Pay now")
#   cart_signed_in.html         /in/cart with one ticked line ("Coupon View more", no sign-in line)
#   account_page_signed_in.html /in/user/ ("Good Evening, <account ID>")
# ------------------------------------------------------------------------------------------------------------------
CHECKOUT = "checkout_signed_in.html"
TEST_ADDRESS = {"label": "Test office", "name": "Test Person", "mobile": "9000000001", "house": "1 Test Street",
                "area": "Testpur", "city": "Testpur", "state": "Delhi", "pincode": "110001"}

# what the store's checkout does (seen 23 Dec): a payment radio click moves aria-checked inside 'Payment method'; an address
# card's radio selects that card. REPLICA: 'Pay now' only records the press here (never pressed live).
CHECKOUT_SHIM = r"""
document.addEventListener('click', ev => {
  const r = ev.target.closest('section.checkout-pay [role=radio]');
  if (r) { document.querySelectorAll('section.checkout-pay [role=radio]').forEach(x => x.setAttribute('aria-checked', 'false'));
           r.setAttribute('aria-checked', 'true'); }
  const a = ev.target.closest('section.checkout-address .user-address__card--checkout [role=radio]');
  if (a) { document.querySelectorAll('section.checkout-address .user-address__card--checkout').forEach(c => {
             c.classList.remove('user-address__card--selected');
             c.querySelector('[role=radio]').setAttribute('aria-checked', 'false'); });
           const c = a.closest('.user-address__card--checkout'); c.classList.add('user-address__card--selected');
           a.setAttribute('aria-checked', 'true'); }
  if (ev.target.closest('button.checkout-footer__submit--pc')) window.paid = (window.paid || 0) + 1;
}, true);
"""

# a second saved address (another PIN), not selected - as a second card would look
SECOND_CARD_JS = r"""
const c = document.querySelector('section.checkout-address .user-address__card--checkout');
const n = c.cloneNode(true);
n.classList.remove('user-address__card--selected');
n.querySelector('[role=radio]').setAttribute('aria-checked', 'false');
n.querySelector('.user-address__card-title').textContent = 'Other Person';
n.querySelector('.user-address__card-content--wrapper').textContent = 'House 9, Other Lane, Otherpur  110075 OTHERPUR DELHI';
c.parentElement.insertBefore(n, c);
"""


@unittest.skipIf(os.environ.get("SKIP_BROWSER_TESTS"), "browser tests disabled")
class XiaomiSignedInSnapshotTests(XiaomiSnapshotTests):
    """Same local server / headless Chrome as the guest tests (the class is reused; only these tests run here)."""

    def checkout(self):
        a = self.adapter(CHECKOUT)
        self.js(CHECKOUT_SHIM)
        return a

    def test_signed_in_pages_are_not_taken_for_a_guest(self):
        s = self.adapter("account_page_signed_in.html").sign_in_check()
        self.assertEqual(s.state, OK, s)
        self.assertEqual(s.store_words, "Good Evening, 9000000011")
        c = self.adapter("cart_signed_in.html")
        self.assertEqual(c.page_kind(), "cart")
        self.assertNotEqual(c.sign_in_check().state, NEEDS_ACCOUNT)
        self.assertEqual([r["ticked"] for r in c.cart_rows()], [True])

    def test_checkout_page_is_signed_in(self):
        a = self.checkout()
        self.assertEqual(a.page_kind(), "checkout")
        s = a.sign_in_check()
        self.assertEqual(s.state, OK, s)

    def test_reads_the_saved_address_card(self):
        cards = self.checkout().read_addresses()
        self.assertEqual(len(cards), 1)
        self.assertEqual(cards[0]["name"], "Test Person")
        self.assertEqual(cards[0]["tel"], "900****001")
        self.assertEqual(cards[0]["text"], "1 Test Street, Testpur 110001 TESTPUR DELHI")
        self.assertTrue(cards[0]["selected"])

    def test_select_address_matches_pin_and_text(self):
        a = self.checkout()
        r = a.select_address(TEST_ADDRESS)
        self.assertEqual(r.state, OK, r)
        self.assertEqual(r.data["address"]["name"], "Test Person")
        self.assertIn("Standard Delivery", r.data["delivery"])

    def test_select_address_clicks_the_matching_card_among_two(self):
        a = self.checkout()
        self.js(SECOND_CARD_JS)
        self.js("document.querySelectorAll('section.checkout-address .user-address__card--checkout [role=radio]')[0].click()")
        self.assertEqual([c["selected"] for c in a.read_addresses()], [True, False])
        r = a.select_address(TEST_ADDRESS)
        self.assertEqual(r.state, OK, r)
        self.assertEqual([c["selected"] for c in a.read_addresses()], [False, True])

    def test_an_address_not_saved_is_never_added(self):
        a = self.checkout()
        r = a.select_address({**TEST_ADDRESS, "house": "House 9, Other Lane", "area": "Otherpur", "pincode": "110075"})
        self.assertEqual(r.state, FAILED, r)
        self.assertIn("not saved on this Mi account", r.detail)
        self.assertIn("Nothing was added", r.detail)
        self.assertFalse(self.js("return !!document.querySelector('.user-address__edit-modal')"))

    def test_no_address_asked_keeps_mi_selection(self):
        r = self.checkout().select_address({})
        self.assertEqual(r.state, OK, r)
        self.assertIn("Kept mi.com's selected address", r.detail)

    def test_reads_the_payment_methods(self):
        r = self.checkout().read_payment_methods()
        self.assertEqual(r.state, OK, r)
        self.assertEqual(r.data["methods"], ["Online payment", "Cash On Delivery"])
        self.assertEqual(r.data["online_options"], ["Credit or Debit card", "UPI", "Net Banking", "EMI / BNPL", "Wallet"])
        self.assertEqual([o["checked"] for o in r.data["options"]], [True, False])

    def test_select_payment_switches_the_radio_and_back(self):
        a = self.checkout()
        r = a.select_payment("cod")
        self.assertEqual(r.state, OK, r)
        self.assertEqual(r.data["method"], "Cash On Delivery")
        self.assertEqual([o["checked"] for o in a.payment_options()], [False, True])
        for method in ("upi", "cards", "netbanking"):
            r = a.select_payment(method)
            self.assertEqual(r.state, OK, r)
            self.assertEqual(r.data["method"], "Online payment")
            self.assertIn("not seen yet", r.detail)
        self.assertEqual([o["checked"] for o in a.payment_options()], [True, False])
        self.assertEqual(a.select_payment("bitcoin").state, UNSUPPORTED)
        self.assertIsNone(self.js("return window.paid || null"))

    def test_cod_missing_is_refused_in_mi_words(self):
        a = self.checkout()
        self.js("document.querySelector('section.checkout-pay input[value=cod]').parentElement.remove()")
        r = a.select_payment("cod")
        self.assertEqual(r.state, STORE_REFUSED, r)
        self.assertEqual(r.store_words, "Online payment")

    def test_final_review_stops_before_pay_now(self):
        a = self.checkout()
        r = a.final_review()
        self.assertEqual(r.state, "FINAL_STEP", r)
        self.assertEqual(r.data["total"], "₹14,399")
        self.assertEqual(r.data["subtotal"], "₹14,499")
        self.assertEqual(r.data["points"], "- ₹100")
        self.assertEqual(r.data["final_button"], "Pay now")
        self.assertEqual(r.data["payment"], "Online payment")
        self.assertEqual(r.data["items"], ["Test Phone X Alpha Blue 6 GB + 128 GB"])
        self.assertIn("By placing an order", r.data["terms"])
        self.assertIsNone(self.js("return window.paid || null"))

    def test_the_adapter_refuses_to_press_pay_now(self):
        a = self.checkout()
        btn = a.final_button()
        self.assertEqual(btn.text.strip(), "Pay now")
        with self.assertRaises(RuntimeError):
            a._press(btn, "Pay now")
        self.assertIsNone(self.js("return window.paid || null"))

    # 31 Dec 2026: set_gst is built (walked live on a Mi test profile). After the tick mi.com shows the saved billing
    # address and 'GSTIN Code*' with the state code it takes from that address ('07' for Delhi, a 13-character box), and
    # checks the number at once (a made-up one: "No tax is required for this GSTIN code"). The saved page has no
    # scripts, so this shim draws what mi.com drew live.
    GST_SHIM = r"""
    const icon = document.querySelector('.checkout-invoice [role=checkbox]');
    icon.addEventListener('click', () => {
      icon.setAttribute('aria-checked', 'true');
      const w = document.createElement('div');
      w.innerHTML = '<div class="checkout-invoice__title">Billing address*</div>'
        + '<div class="user-address__card checkout-invoice__address">Sample Person, Sample Street 110058 NEW DELHI DELHI</div>'
        + '<section class="gstin-wrap"><div class="gstin-wrap__title">GSTIN Code*</div><div class="gstin-wrap__code gstin-code">'
        + '<span class="gstin-code__prefix">07</span><div class="mi-input gstin-code__input"><input type="text" maxlength="13"></div></div></section>';
      document.querySelector('.checkout-invoice').appendChild(w);
      const inp = w.querySelector('input');
      inp.addEventListener('change', () => {
        if (inp.value === 'AAAAA0000A1Z4') { const e = document.createElement('div'); e.className = 'gstin-code__error';
          e.textContent = 'No tax is required for this GSTIN code'; w.querySelector('.gstin-wrap').appendChild(e); }
      });
    });"""

    def gst_checkout(self):
        a = self.checkout()
        self.js(self.GST_SHIM)
        a.wait_s = 2
        return a

    def test_gstin_refused_in_mi_words(self):
        a = self.gst_checkout()
        self.assertTrue(a.gst_supported)
        r = a.set_gst("07AAAAA0000A1Z4")
        self.assertEqual(r.state, STORE_REFUSED, r)
        self.assertEqual(r.store_words, "No tax is required for this GSTIN code")
        # the box got the 13 characters after mi.com's own '07'
        self.assertEqual(self.js("return document.querySelector('.gstin-code input').value"), "AAAAA0000A1Z4")

    def test_gstin_accepted_is_typed_after_the_state_code(self):
        a = self.gst_checkout()
        r = a.set_gst("07ABCDE1234F1Z5")
        self.assertEqual(r.state, OK, r)
        self.assertEqual(self.js("return document.querySelector('.gstin-code input').value"), "ABCDE1234F1Z5")

    def test_gstin_of_another_state_is_not_typed(self):
        a = self.gst_checkout()
        r = a.set_gst("27ABCDE1234F1Z5")
        self.assertEqual(r.state, STORE_REFUSED, r)
        self.assertIn("state code", r.store_words)
        self.assertEqual(self.js("return document.querySelector('.gstin-code input').value"), "")

    def test_store_message_on_checkout_stops_final_review(self):
        a = self.checkout()
        self.js("""const t = document.createElement('div'); t.className = 'mi-toast';
                   t.textContent = 'This address is not deliverable for the product'; document.body.appendChild(t);""")
        r = a.final_review()
        self.assertEqual(r.state, STORE_REFUSED, r)
        self.assertIn("not deliverable", r.store_words)

    def test_steps_on_the_login_wall_still_need_an_account(self):
        a = self.adapter(LOGIN)
        for step in (a.select_address(TEST_ADDRESS), a.read_payment_methods(), a.select_payment("cod"), a.final_review()):
            self.assertEqual(step.state, NEEDS_ACCOUNT, step)


# the guest tests are not run twice through the subclass
for _name in [n for n in dir(XiaomiSnapshotTests) if n.startswith("test_")]:
    if _name not in XiaomiSignedInSnapshotTests.__dict__:
        setattr(XiaomiSignedInSnapshotTests, _name, None)


class XiaomiOrderingWiringTests(unittest.TestCase):
    def test_mi_is_an_ordering_store_with_the_methods_seen(self):
        from payment_systems import NOT_ORDERING_YET, ORDERING_STORES, PAYMENT_METHODS_BY_PLATFORM, PAYMENT_SYSTEMS
        from payment_systems.brand_payment import HOOKS, BrandPaymentSystem
        import unified_automation as ua
        self.assertIn("xiaomi", ORDERING_STORES)
        self.assertNotIn("xiaomi", NOT_ORDERING_YET)
        self.assertEqual(PAYMENT_METHODS_BY_PLATFORM["xiaomi"], ["cod", "upi", "cards", "netbanking"])
        self.assertIsInstance(PAYMENT_SYSTEMS["xiaomi"], BrandPaymentSystem)
        self.assertEqual(PAYMENT_SYSTEMS["xiaomi"].store_key, "xiaomi")
        self.assertTrue(HOOKS["xiaomi"].method_after_order and HOOKS["xiaomi"].cod_on_page)
        self.assertIn("xiaomi", ua.BRAND_ORDER_STORES)
        self.assertIn("xiaomi", ua.ADDRESS_READY)

    def test_the_order_routes_exist(self):
        os.environ.setdefault("SALEFOX_NO_QUEUE_THREAD", "1")
        import app as appmod
        rules = {r.rule for r in appmod.app.url_map.iter_rules()}
        for r in ("/api/automation/xiaomi/start", "/api/automation/xiaomi/status", "/api/automation/xiaomi/config"):
            self.assertIn(r, rules)

    def test_payment_words_map_to_mi_radios(self):
        cls = adapter_for("xiaomi")
        for m, v in (("cod", "cod"), ("Cash on Delivery", "cod"), ("upi", "hybridpay"), ("cards", "hybridpay"),
                     ("netbanking", "hybridpay"), ("emi", "hybridpay"), ("bitcoin", "")):
            self.assertEqual(cls.payment_value(m), v, m)



# REPLICA: what follows 'Pay now' - for online methods Mi's payment page www.mi.com/in/buy/payment?id=..&bank=juspay_in
# with Juspay's window (seen live 24 Dec 2026 09:35; SYNTHETIC replicas tests_data/brand/xiaomi/in/buy/payment.html +
# juspay_frame.html, made-up values), an order-placed page for COD (not seen). window.__unknown: a page the app does not
# know.
MI_PAY_NOW_JS = r"""document.addEventListener('click', ev => {
  if (!ev.target.closest('button.checkout-footer__submit--pc')) return;
  sessionStorage.setItem('paid', String(+(sessionStorage.getItem('paid') || 0) + 1));
  if (window.__stay) return;
  const cod = document.querySelector('section.checkout-pay input[value=cod]').parentElement
                .querySelector('[role=radio]').getAttribute('aria-checked') === 'true';
  setTimeout(() => { location.href = window.__waf ? '/miwaf_block.json' : cod ? '/mi_cod_done.html'
                                     : window.__unknown ? '/mi_pay.html?order_id=5261223000123'
                                     : '/in/buy/payment.html?id=1234500000000001&bank=juspay_in'; }, 150);
}, true);"""


@unittest.skipIf(os.environ.get("SKIP_BROWSER_TESTS"), "browser tests disabled")
class XiaomiOrdersOnSavedCheckoutPage(unittest.TestCase):
    """The order pipeline + payment processor on the synthetic signed-in checkout page (product / cart steps are covered
    above). No store is contacted; 'Pay now' only goes through the approval gate."""

    @classmethod
    def setUpClass(cls):
        import functools, http.server, tempfile, threading
        from selenium import webdriver
        import test_brand_orders as tbo   # its helpers (order log, request, engine)
        cls.tbo = tbo
        cls.tmp = tempfile.TemporaryDirectory()
        root = Path(cls.tmp.name)
        shutil.copy(SNAP / CHECKOUT, root / CHECKOUT)
        (root / "mi_pay.html").write_text("<html><body><h1>Payment</h1><p>REPLICA payment page</p></body></html>")
        (root / "in" / "buy").mkdir(parents=True)
        for name in ("in/buy/payment.html", "juspay_frame.html", "bank_login.html"):
            shutil.copy(SNAP / name, root / name)
        (root / MIWAF).write_text(MIWAF_TEXT, encoding="utf-8")
        (root / "mi_cod_done.html").write_text("<html><body><h1>Order placed</h1><p>Your order has been placed. "
                                               "Order ID: 5261223000999</p></body></html>")
        handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=str(root))
        handler.log_message = lambda *a, **k: None
        cls.srv = tests_support.ReplicaServer(("127.0.0.1", 0), handler)
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()
        cls.base = f"http://127.0.0.1:{cls.srv.server_address[1]}"
        o = webdriver.ChromeOptions()
        for a in ("--headless=new", "--window-size=1400,1000", "--host-resolver-rules=MAP * ~NOTFOUND , EXCLUDE 127.0.0.1"):
            o.add_argument(a)
        cls.d = webdriver.Chrome(options=o)
        import review_guard
        review_guard.install(cls.d)

    @classmethod
    def tearDownClass(cls):
        cls.d.quit(); cls.srv.shutdown(); cls.tmp.cleanup()

    def setUp(self):
        from unittest import mock
        from brand_checkout import orders as brand_orders
        self.tbo.fresh_log()
        self.d.get(self.base + "/" + CHECKOUT)
        self.d.execute_script("sessionStorage.clear()")
        self.stay = False
        self.waf = False
        self.unknown = False
        self.p = mock.patch.object(brand_orders.base, "run_checkout", side_effect=self.fake_checkout)
        self.p.start()

    def fake_checkout(self, adapter, url, address=None, between=None, **kw):
        """Product -> cart -> Checkout replaced by opening the synthetic checkout page; the signed-in steps are real."""
        self.d.get(self.base + "/" + CHECKOUT)
        self.d.execute_script(CHECKOUT_SHIM + MI_PAY_NOW_JS + ("window.__stay = true;" if self.stay else "")
                              + ("window.__waf = true;" if self.waf else "")
                              + ("window.__unknown = true;" if self.unknown else ""))
        adapter.wait_s = 2.0
        steps = []
        for make in (adapter.sign_in_check, lambda: adapter.select_address(address or {}), adapter.read_payment_methods,
                     adapter.final_review):
            r = make()
            steps.append(r.as_dict())
            if not r.ok:
                break
        last = steps[-1]
        return {"state": last["state"], "stopped_at": last["step"], "detail": last["detail"],
                "store_words": last["store_words"], "steps": steps}

    def run_order(self, background=False, cards=None, address=None, **kw):
        import threading
        import unified_automation as ua
        engine = self.tbo.new_engine("Xiaomi")
        engine.imported_cards = cards or []
        engine.launch_browser = lambda account, url=None: self.d
        req = self.tbo.make_req(product_name="Test Phone X Alpha Blue 6 GB + 128 GB",
                                product_url="https://www.mi.com/in/product/test-phone-x/",
                                delivery_address=address or TEST_ADDRESS, _adapter_options={"wait_s": 2}, **kw)
        self.assertTrue(ua.begin_run(engine, req))
        fn, args = ua.pipeline_call(engine, "xiaomi", req)
        if background:
            t = threading.Thread(target=fn, args=args, daemon=True)
            t.start()
            return engine, t
        fn(*args)
        return engine, None

    def paid(self):
        return self.d.execute_script("return sessionStorage.getItem('paid')")

    def tearDown(self):
        self.p.stop()
        self.d.switch_to.default_content()

    def ss(self, key):
        self.d.switch_to.default_content()
        return self.d.execute_script("return sessionStorage.getItem(arguments[0])", key)

    def test_upi_pay_now_only_after_approval_then_juspays_qr(self):
        engine, t = self.run_order(background=True)
        self.assertTrue(self.tbo.wait_for(lambda: engine.state["status"] in ("awaiting_confirmation", "error"), 60),
                        engine.state["logs"][-6:])
        self.assertEqual(engine.state["status"], "awaiting_confirmation", engine.state["logs"][-6:])
        self.assertIn("Pay now", engine.state["final_pending"]["label"])
        time.sleep(0.5)
        self.assertIsNone(self.paid())                                   # nothing pressed while waiting
        engine.approval_event.set()
        t.join(90)
        self.assertEqual(self.paid(), "1")                               # pressed exactly once
        self.assertEqual(engine.state["status"], "awaiting_upi_qr", engine.state["logs"][-8:])
        row = self.tbo.rows()[-1]
        self.assertEqual((row["card_last4"], row["order_id"]), ("UPI", "1234500000000001"), row)   # Mi's order number (?id=), not Juspay's Reference (+"01")
        self.assertIn("Scan QR and Pay", row["details"])
        self.assertEqual((self.ss("generate_qr"), self.ss("untrusted"), self.ss("typed")), ("1", None, None))
        import upi_watch
        self.assertTrue(upi_watch.capture_qr(self.d))                    # the dashboard's QR capture finds it
        self.assertIn("Approve payment within: 09:39", upi_watch.page_text(self.d))
        self.assertEqual(upi_watch.expiry_text(upi_watch.page_text(self.d)), "09:39")

    def test_netbanking_picks_the_bank_in_juspays_list_and_proceeds_to_it(self):
        engine, _ = self.run_order(payment_method="netbanking", bank_name="Yes Bank", auto_approve_pay=True)
        self.assertEqual(self.paid(), "1", engine.state["logs"][-8:])
        self.assertEqual(engine.state["status"], "awaiting_bank", engine.state["logs"][-8:])
        row = self.tbo.rows()[-1]
        self.assertEqual((row["card_last4"], row["order_id"]), ("NETBANKING", "1234500000000001"), row)
        self.assertIn("Yes Bank", row["details"])
        self.assertIn("/bank_login.html?bank=Yes%20Bank", self.d.current_url)   # the last row: scrolled to, real click
        self.assertEqual((self.ss("proceed"), self.ss("untrusted"), self.ss("typed")), ("Yes Bank", None, None))
        self.assertEqual(self.d.execute_script("return [uid.value, pwd.value]"), ["", ""])

    def test_netbanking_press_that_lands_on_wallets_is_corrected(self):
        # 24 Dec 2026 13:39 live: 'Wallets' opened instead of 'NetBanking'; the app presses NetBanking once more
        self.d.execute_script("sessionStorage.setItem('misclick', 'NetBanking')")
        engine, _ = self.run_order(payment_method="netbanking", bank_name="Yes Bank", auto_approve_pay=True)
        self.assertEqual(self.ss("misclicked"), "1", engine.state["logs"][-8:])
        self.assertEqual(engine.state["status"], "awaiting_bank", engine.state["logs"][-8:])
        self.assertIn("/bank_login.html?bank=Yes%20Bank", self.d.current_url)
        self.assertTrue(any("'Wallets' opened instead of 'NetBanking'" in str(l) for l in engine.state["logs"]))

    def test_bank_not_in_juspays_list_fails_with_mis_banks(self):
        engine, _ = self.run_order(payment_method="netbanking", bank_name="Kotak Mahindra Bank", auto_approve_pay=True)
        self.assertEqual(self.paid(), "1")
        self.assertIsNone(self.ss("proceed"))
        row = self.tbo.rows()[-1]
        # 27 Dec 2026 (Phase B contract): 'Pay now' was pressed (paid == 1) and Mi's payment page showed its order number:
        # the order exists unpaid -> the Orders row says so and the run carries the signal
        self.assertEqual(row["status"], "Unpaid on store", row)
        self.assertEqual(engine.run_context.get("unpaid_store_order"), {"order_id": "1234500000000001", "store": "xiaomi"})
        for words in ("does not offer 'Kotak Mahindra Bank'", "State Bank of India", "HDFC Bank", "ICICI Netbanking",
                      "Yes Bank", "1234500000000001", "exists unpaid"):
            self.assertIn(words, row["details"])
        import bulk_runner
        self.assertFalse(bulk_runner.is_recoverable(row["details"]), row["details"])

    def test_upi_pay_now_then_an_unknown_mi_payment_page_stops_clearly(self):
        self.unknown = True
        engine, t = self.run_order(background=True)
        self.assertTrue(self.tbo.wait_for(lambda: engine.state["status"] in ("awaiting_confirmation", "error"), 60),
                        engine.state["logs"][-6:])
        self.assertEqual(engine.state["status"], "awaiting_confirmation", engine.state["logs"][-6:])
        label = engine.state["final_pending"]["label"]
        self.assertIn("Pay now", label)
        self.assertIn("₹14,399", label)
        time.sleep(0.5)
        self.assertIsNone(self.paid())                                   # nothing pressed while waiting
        engine.approval_event.set()
        t.join(60)
        self.assertEqual(self.paid(), "1")                               # pressed exactly once
        # 24 Dec 2026: Mi's payment page has never been seen, so the app does not guess it: it stops with the page's
        # address / title, says the order may exist unpaid, and is never retried in bulk
        self.assertNotIn(engine.state["status"], ("awaiting_upi_qr", "awaiting_bank"), engine.state["logs"][-6:])
        row = self.tbo.rows()[-1]
        # 27 Dec 2026 (Phase B contract): pressed once, then an unknown page carrying an order id: it may exist unpaid
        self.assertEqual(row["status"], "Unpaid on store", row)
        self.assertEqual(engine.run_context.get("unpaid_store_order"), {"order_id": "5261223000123", "store": "xiaomi"})
        self.assertIn("/mi_pay.html?order_id=5261223000123", row["details"])
        self.assertIn("not a payment page the app knows", row["details"])
        self.assertIn("My Orders", row["details"])
        import bulk_runner
        self.assertFalse(bulk_runner.is_recoverable(row["details"]), row["details"])

    def test_pay_now_answered_by_the_miwaf_page_is_an_error_not_a_payment_page(self):
        # 24 Dec 2026 live: 'Pay now' led to Mi's firewall page (analysis/payment_nav_1224/mi_after_paynow.png)
        self.waf = True
        engine, _ = self.run_order(auto_approve_pay=True)
        self.assertEqual(self.paid(), "1", engine.state["logs"][-8:])
        self.assertNotIn(engine.state["status"], ("awaiting_upi_qr", "awaiting_bank"), engine.state["logs"][-8:])
        row = self.tbo.rows()[-1]
        # 27 Dec 2026 (Phase B contract): 'Pay now' WAS pressed (paid == 1) before Mi's firewall page answered, so an order
        # may exist (no order number was shown) -> 'Unpaid on store' with an empty order id
        self.assertEqual(row["status"], "Unpaid on store", row)
        self.assertEqual(engine.run_context.get("unpaid_store_order"), {"order_id": "", "store": "xiaomi"})
        self.assertIn("MiWAF", row["details"])
        self.assertIn("0a1b2c3d4e5f60718293a4b5c6d7e8f9.1.10000001", row["details"])
        self.assertIn("My Orders", row["details"])
        import bulk_runner
        self.assertFalse(bulk_runner.is_recoverable(row["details"]), row["details"])

    def test_test_only_stops_at_pay_now_and_never_presses_it(self):
        for method in ("upi", "cod"):
            with self.subTest(method=method):
                self.tbo.fresh_log()
                self.run_order(rehearsal=True, payment_method=method)
                self.assertIsNone(self.paid())
                row = self.tbo.rows()[-1]
                self.assertEqual(row["status"], "Rehearsed", row)
                self.assertIn("Pay now", row["details"])

    def test_cod_is_chosen_on_the_checkout_page_and_confirmed_only_by_the_store(self):
        engine, _ = self.run_order(payment_method="cod", auto_approve_cod=True, auto_approve_pay=True)
        self.assertEqual(self.paid(), "1", engine.state["logs"][-8:])
        row = self.tbo.rows()[-1]
        self.assertEqual(row["card_last4"], "COD", row)
        self.assertIn("Order confirmation detected", row["details"])   # the REPLICA page said "Your order has been placed"

    def test_cod_without_a_confirmation_points_to_my_orders(self):
        self.stay = True
        engine, _ = self.run_order(payment_method="cod", auto_approve_cod=True, auto_approve_pay=True)
        self.assertEqual(self.paid(), "1")
        row = self.tbo.rows()[-1]
        # 27 Dec 2026 (review R4 F12): Place order WAS pressed and no confirmation came -> an order may exist on Mi:
        # "Unpaid on store" (bulk never retries that profile), not a plain "Failed"
        self.assertEqual(row["status"], "Unpaid on store", row)
        self.assertIn("My Orders", row["details"])

    def test_card_from_the_run_goes_into_juspays_boxes_then_the_bank_otp(self):
        # 24 Dec 2026 (owner): Mi's card on Juspay's 'Cards' (made-up card; the CVV is the one typed for this buy)
        card = {"label": "Owner Visa", "name": "TEST PERSON", "number": "4000123412341234", "expiry": "12/2030",
                "cvv": "", "last4": "1234"}
        engine, _ = self.run_order(payment_method="cards", cards=[card], auto_approve_pay=True, card_cvv="987")
        self.assertEqual(self.paid(), "1")
        self.assertEqual(engine.state["status"], "awaiting_bank", engine.state["logs"][-8:])
        row = self.tbo.rows()[-1]
        self.assertEqual((row["card_last4"], row["order_id"]), ("1234", "1234500000000001"), row)
        self.assertIn("/bank_otp.html", self.d.current_url)
        self.assertEqual((self.ss("card_proceed"), self.ss("untrusted"), self.ss("grey_press")), ("1", None, None))
        typed = json.loads(self.ss("typed") or "[]")
        self.assertEqual({k for k, _ in typed}, {"Enter Card Number", "MM/YY", "CVV"})   # nothing else typed
        self.assertEqual(dict(typed)["Enter Card Number"].replace(" ", ""), "4000123412341234")
        self.assertEqual(dict(typed)["CVV"], "987")
        said = json.dumps(engine.state["logs"]) + json.dumps(row)
        self.assertNotIn("4000123412341234", said)
        self.assertNotIn("987", tests_support.without_local_origins(said))  # the CVV is never logged (ports aside)
        self.assertFalse(engine.typing_lock.locked())                    # the live view takes pictures again

    def test_test_only_never_fills_the_card(self):
        card = {"label": "Owner Visa", "name": "TEST PERSON", "number": "4000123412341234", "expiry": "12/2030",
                "cvv": "", "last4": "1234"}
        self.run_order(rehearsal=True, payment_method="cards", cards=[card], card_cvv="987")
        self.assertIsNone(self.paid())
        self.assertIsNone(self.ss("typed"))
        self.assertEqual(self.tbo.rows()[-1]["status"], "Rehearsed")

    def test_an_address_not_saved_on_the_mi_account_stops_before_payment(self):
        self.run_order(address={**TEST_ADDRESS, "house": "House 9, Other Lane", "area": "Otherpur", "pincode": "110075"})
        self.assertIsNone(self.paid())
        row = self.tbo.rows()[-1]
        self.assertEqual(row["status"], "Failed", row)
        self.assertIn("select_address", row["details"])


if __name__ == "__main__":
    unittest.main()



class SlowChromeAddToCartTests(unittest.TestCase):
    """24 Dec 2026 13:07 live: the cart opened on all 3 profiles but the 15-s wait after 'Add to cart' gave up."""

    def test_after_press_wait_allows_a_slow_chrome(self):
        from brand_checkout.xiaomi import XiaomiAdapter
        self.assertGreaterEqual(XiaomiAdapter.after_press_wait_s, 90)

    def test_one_more_look_after_the_deadline(self):
        src = Path(__file__).resolve().parent.joinpath("automation", "brand_checkout", "xiaomi.py").read_text()
        self.assertIn("how = landed()  # one more look", src)
