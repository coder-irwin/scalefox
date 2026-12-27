"""H4 replica proof, 27 Dec 2026: checkout EDGE CASES on Amazon / Flipkart / JioMart / Reliance Digital (and Croma's
on-by-default / switch-off), driven through the app's REAL code paths on hand-written SYNTHETIC pages (tests_data/marketplace_flows/
edges/: made-up names, addresses, amounts; only the wording the code reads is copied). A local server on 127.0.0.1 and a
headless Chrome that resolves no other host (replica_kit): nothing is contacted, nothing is paid.

Covered (what the existing tests did not prove on a store-shaped page):
  1. price changed at the final step       -> review_guard holds the run for a person (no auto-approve), every store
  2. quantity limit                        -> Flipkart picker / Reliance stepper: clean stop in the store's words, and
                                              bulk_fill reads it (split / fewer units)
  3. out of stock                          -> product page: clean stop in the store's words, bulk_fill = out of stock
  4. COD not offered                       -> all four quote the store and press nothing (JioMart / Reliance fixed 27 Dec, H6)
  5. GST invoice + a NEWLY ADDED address   -> Flipkart / JioMart / Reliance: the GST step still finds its form after
                                              the add, in the app's order; Amazon refuses GST up front (bulk fill)
  6. signed out mid-checkout               -> headless stop "sign in again ... run it again"; per-step messages
  7. Croma ordering ON by default (27 Dec) -> /start and /bulk/start reach Croma's pipeline (stubbed); with
                                              AUTOMATION_CHECKOUT_DISABLED=croma: clear refusal, nothing started/queued
A test marked expectedFailure proves a bug; its docstring names the file/line and the fix. 27 Dec 2026: all 6 bugs
found here were fixed (H2: sign-in walls; H6: COD, Flipkart payment step) and their markers removed after they passed."""
import json
import os
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE)); sys.path.insert(0, str(HERE / "automation"))
sys.path.insert(0, str(HERE / "tests_data" / "marketplace_flows"))
import tests_support  # noqa: F401,E402
import replica_kit as kit  # noqa: E402

os.environ["AUTOMATION_ORDERS_LOG"] = str(Path(tempfile.mkdtemp(prefix="salefox_market_edges_")) / "orders.csv")

BAND = (6458, 6465)          # this module's own ports (server, chromedriver, devtools)
PAGES = kit.ROOT / "edges"
ADDR = {"label": "Testapuri office", "name": "Testraj Singh", "mobile": "9000000001", "house": "Second Floor, AB-12C",
        "area": "Samplepur Road, Testapuri", "landmark": "", "city": "New Delhi", "state": "Delhi", "pincode": "110001",
        "type": "Home"}
GSTIN, BUSINESS = "07AAACT0000A1ZH", "Example Tradenet Private Limited"
STORES = {"amazon": "Amazon", "flipkart": "Flipkart", "jiomart": "JioMart", "reliance": "Reliance Digital"}


class GuardEngine(kit.Engine):
    """kit.Engine + what review_guard / the payment modules read (lock, events, approval flags)."""

    def __init__(self, brand="Amazon", **ctx):
        super().__init__(brand, **ctx)
        self.lock = threading.RLock()
        self.state.update({"status": "running", "progress": 50})
        self.approval_event, self.cancel_event = threading.Event(), threading.Event()
        self.final_approved = False

    def raise_if_cancelled(self):
        if self.cancel_event.is_set():
            import unified_automation as ua
            raise ua.AutomationCancelled("stopped")

    def login_email(self):
        return ""


def in_pipeline(engine, fn):
    """Run fn like a checkout pipeline thread (inside review_guard.guarded); returns (thread, outcome dict)."""
    import review_guard
    out = {}

    def target():
        try:
            with review_guard.guarded(engine):
                out["value"] = fn()
            out["ok"] = True
        except BaseException as exc:  # noqa: BLE001
            out["error"] = exc
    t = threading.Thread(target=target, daemon=True)
    t.start()
    return t, out


def wait_until(cond, seconds=15.0):
    end = time.time() + seconds
    while time.time() < end:
        if cond():
            return True
        time.sleep(0.05)
    return False


@unittest.skipIf(kit.skip_browser(), "browser tests disabled")
class MarketplaceEdgeCases(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import page_model
        import review_guard
        cls.srv, cls.base = kit.start_server(PAGES, band=BAND)
        cls.d = kit.chrome(band=BAND)
        review_guard.install(cls.d)
        # the replicas are served from 127.0.0.1: treat it as the store's host (as test_checkout_states_replica does)
        cls.on_store = mock.patch.object(page_model, "on_store", lambda store, url: True)
        cls.on_store.start()

    @classmethod
    def tearDownClass(cls):
        cls.on_store.stop()
        cls.d.quit()
        cls.srv.shutdown()
        cls.srv.server_close()

    def setUp(self):
        import unified_automation as ua
        self.d.get(self.base + "/final_step.html")
        self.d.execute_script("sessionStorage.clear()")
        self.patches = [mock.patch.object(ua.time, "sleep", kit.fast_sleep),
                        mock.patch.object(ua, "_evidence_shot", lambda *a, **k: None)]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in self.patches:
            p.stop()

    def open(self, path):
        self.d.get(self.base + path)

    def js(self, script, *args):
        return self.d.execute_script(script, *args)

    def flag(self, name):
        return self.js(f"return sessionStorage.getItem('{name}')")

    def body(self):
        return self.js("return document.body.innerText")

    def press_final(self):
        from selenium.webdriver.common.by import By
        return self.d.find_element(By.ID, "final").click()

    # ------------------------------------------------------------------------------------------------------------
    # 1. price changed at the final step
    # ------------------------------------------------------------------------------------------------------------
    def test_price_jump_at_the_final_step_waits_for_a_person_on_every_store(self):
        for store, brand in STORES.items():
            with self.subTest(store=store):
                self.open(f"/final_step.html?store={store}&total=14999")
                self.js("sessionStorage.clear()")
                eng = GuardEngine(brand, payment_method="upi", auto_approve_pay=True, expected_price=9999, quantity=1,
                                  delivery_address=ADDR)
                t, out = in_pipeline(eng, self.press_final)
                self.assertTrue(wait_until(lambda: eng.state.get("final_pending")), (store, eng.logs[-4:], out))
                pending = eng.state["final_pending"]
                self.assertTrue(str(pending["price_warning"]).startswith("PRICE CHECK"), pending)
                self.assertIn("14,999", pending["total"])
                self.assertEqual(eng.state["status"], "awaiting_confirmation")
                self.assertTrue(eng.said("Not going on by itself: the total is well above the searched price"), eng.logs)
                self.assertIsNone(self.flag("pressed"))          # nothing pressed while it waits
                eng.cancel_event.set()
                t.join(10)
                self.assertIn("Nothing was submitted", str(out.get("error")))
                self.assertIsNone(self.flag("pressed"))

    def test_same_price_goes_straight_on_so_the_store_total_is_read_on_every_store(self):
        # control for the test above: the same pages at the searched price go on by themselves (the total is read
        # from each store's own wording; a wrong read would hold every order)
        for store, brand in STORES.items():
            with self.subTest(store=store):
                self.open(f"/final_step.html?store={store}&total=9999")
                self.js("sessionStorage.clear()")
                eng = GuardEngine(brand, payment_method="upi", auto_approve_pay=True, expected_price=9999, quantity=1,
                                  delivery_address=ADDR)
                t, out = in_pipeline(eng, self.press_final)
                t.join(10)
                self.assertTrue(out.get("ok"), (store, out, eng.logs[-3:]))
                self.assertEqual(self.flag("pressed"), "1")
                self.assertTrue(eng.said("AUTO-APPROVED (UPI, straight to payment"), eng.logs)
                self.assertEqual(eng.run_context.get("final_total"), 9999.0)

    def test_reliance_final_page_with_fewer_units_stops_before_pay_now(self):
        self.open("/final_step.html?store=reliance&total=9999&qty=1")
        eng = GuardEngine("Reliance Digital", payment_method="upi", auto_approve_pay=True, expected_price=9999, quantity=2,
                          delivery_address=ADDR)
        t, out = in_pipeline(eng, self.press_final)
        t.join(10)
        self.assertIn("QUANTITY CHECK: the store's checkout shows quantity 1, but this order is for 2", str(out.get("error")))
        self.assertIsNone(self.flag("pressed"))

    # ------------------------------------------------------------------------------------------------------------
    # 2. quantity limit (cart quantity control)
    # ------------------------------------------------------------------------------------------------------------
    def test_flipkart_quantity_limit_is_a_clean_stop_and_bulk_splits_by_it(self):
        import bulk_fill
        import bulk_quantity
        self.open("/cart_qty_limit.html?store=flipkart")
        with mock.patch.object(bulk_quantity.time, "sleep", kit.fast_sleep), \
                self.assertRaises(bulk_quantity.BulkQuantityError) as ctx:
            bulk_quantity.set_checkout_quantity(self.d, "Flipkart", 3, "Galaxy Example 5G")
        msg = str(ctx.exception)
        self.assertIn("Flipkart kept the quantity at 2, not 3", msg)
        self.assertIn("stopped before payment", msg)
        self.assertEqual(bulk_fill.named_item_limit(msg, 3), 2)          # the item's own limit, as the store applied it
        self.assertEqual(bulk_fill.split_units(5, 2), [2, 2, 1])
        self.assertIsNone(self.flag("pressed"))

    def test_reliance_quantity_limit_quotes_the_store_and_bulk_tries_fewer_units(self):
        import bulk_fill
        import bulk_quantity
        self.open("/cart_qty_limit.html?store=reliance")
        with mock.patch.object(bulk_quantity.time, "sleep", kit.fast_sleep), \
                self.assertRaises(bulk_quantity.BulkQuantityError) as ctx:
            bulk_quantity.set_checkout_quantity(self.d, "Reliance Digital", 3, "Galaxy Example 5G")
        msg = str(ctx.exception)
        self.assertIn("Maximum quantity allowed for the product has been exceeded", msg)
        self.assertIn("Checkout was stopped before payment", msg)
        self.assertEqual(bulk_fill.next_quantity(msg, 3), 2)

    # ------------------------------------------------------------------------------------------------------------
    # 3. out of stock (product page)
    # ------------------------------------------------------------------------------------------------------------
    def test_out_of_stock_product_page_stops_in_the_stores_words_on_every_store(self):
        import bulk_fill
        import unified_automation as ua
        said = {"amazon": "Currently unavailable", "flipkart": "Sold Out", "jiomart": "Out of Stock",
                "reliance": "Currently unavailable online. Visit nearest store"}
        for store, brand in STORES.items():
            with self.subTest(store=store):
                self.open(f"/product_unavailable.html?store={store}")
                eng = GuardEngine(brand)
                with self.assertRaises(RuntimeError) as ctx:
                    ua._click_purchase_button(self.d, eng, brand, 1)
                msg = str(ctx.exception)
                self.assertIn(f"{brand} says this item is '{said[store]}'", msg)
                self.assertIn("Nothing was ordered", msg)
                self.assertTrue(bulk_fill.OUT_OF_STOCK.search(msg) and bulk_fill.UNAVAILABLE.search(msg), msg)

    # ------------------------------------------------------------------------------------------------------------
    # 4. COD not offered
    # ------------------------------------------------------------------------------------------------------------
    def _cod(self, store):
        """The store's COD payment step on the greyed-COD replica, inside the approval guard with the app's default
        (COD places by itself when the total checks out). Returns (outcome, engine)."""
        from payment_systems import PAYMENT_SYSTEMS
        brand = STORES[store]
        self.open(f"/cod_unavailable.html?store={store}")
        self.js("sessionStorage.clear()")
        eng = GuardEngine(brand, payment_method="cod", auto_approve_cod=True, expected_price=9999, quantity=1)
        system = PAYMENT_SYSTEMS[store]
        import payment_systems.base_payment as bp
        with mock.patch.object(bp.time, "sleep", kit.fast_sleep), \
                mock.patch.object(type(system), "watch_order_confirmation", return_value=(False, None), create=True), \
                mock.patch.object(eng, "finish_flow", create=True), \
                mock.patch("order_log.note_store_address", lambda *a, **k: None):
            mods = [m for m in (sys.modules.get(f"payment_systems.{store}_payment"),) if m is not None]
            extra = [mock.patch.object(m.time, "sleep", kit.fast_sleep) for m in mods if hasattr(m, "time")]
            for p in extra:
                p.start()
            try:
                if store == "amazon":
                    fn = lambda: system._pay_cod(self.d, eng, "Galaxy Example 5G")  # noqa: E731
                else:
                    fn = lambda: system.process_payment(self.d, eng, "Galaxy Example 5G", payment_method="cod")  # noqa: E731
                t, out = in_pipeline(eng, fn)
                t.join(60)
            finally:
                for p in extra:
                    p.stop()
        return out, eng

    def test_amazon_cod_unavailable_is_a_clean_stop_in_amazons_words(self):
        out, eng = self._cod("amazon")
        msg = str(out.get("error"))
        self.assertIn("Cash on Delivery not available", msg)
        self.assertIn("Amazon says: “Unavailable for this payment.”", msg)
        self.assertIn("Nothing was ordered", msg)
        self.assertIsNone(self.flag("pressed"))

    def test_flipkart_cod_unavailable_is_a_clean_stop_in_flipkarts_words(self):
        out, eng = self._cod("flipkart")
        msg = str(out.get("error"))
        self.assertIn("Cash on Delivery not available", msg)
        self.assertIn("Flipkart says:", msg)
        self.assertIn("Cash on Delivery is not available for this order as the item is high value", msg)
        self.assertIsNone(self.flag("pressed"))

    def test_jiomart_cod_unavailable_stops_with_the_store_words_and_presses_nothing(self):
        """FIXED 27 Dec (H6, marker removed after it passed): was BUG (fail-open): payment_systems/jiomart_payment.py `_pay_cod` (~:139-150) clicks the greyed 'Cash on
        Delivery' row with `_click_label` (it never checks that COD became selected) and then presses 'Place order' with
        the PRE-SELECTED method (UPI here); the approval guard auto-approves it (COD, total readable). FIX (H2 routes
        it; file owned by nobody in Phase B - payment module): before `_click_label(driver, "cash on delivery")` call
        `store_says.option_unavailable(driver, r"cash on delivery")` and raise `store_says.unavailable_message(engine,
        "JioMart", "Cash on Delivery", words, store_says.page_total(driver))` when it returns words (same as
        flipkart_payment.py ~:110-113); and after the click verify a checked COD radio / COD-only 'Place order'
        before pressing it, else raise 'JioMart did not select Cash on Delivery ... Nothing was ordered.'"""
        out, eng = self._cod("jiomart")
        self.assertIsNone(self.flag("pressed"), "Place Order was pressed with method " + str(self.flag("method")))
        self.assertIn("Cash on delivery is not available for orders above", str(out.get("error")))

    def test_reliance_cod_unavailable_stops_with_the_store_words_and_presses_nothing(self):
        """FIXED 27 Dec (H6, marker removed after it passed): was BUG (fail-open): payment_systems/reliance_payment.py COD branch (~:96-127): the COD xpath matches the DISABLED
        COD radio / its label, `click_element_hard` returns True although nothing got selected, and 'CONFIRM ORDER'
        is then pressed with the pre-selected method (UPI here) - the comment there says exactly this must never
        happen. The approval guard auto-approves it (COD default). FIX: skip disabled controls (`r.is_enabled()` and
        `not r.get_attribute('disabled')`, and for a label its `for` target), call `store_says.option_unavailable(
        driver, r"cash on delivery|\\bcod\\b")` first and raise the store's words, and after the click require a
        checked COD radio (`//input[@type='radio' and contains(translate(@value,'cod','COD'),'COD')][@checked or
        ...]` read via `.is_selected()`) before 'CONFIRM ORDER'."""
        out, eng = self._cod("reliance")
        self.assertIsNone(self.flag("pressed"), "CONFIRM ORDER was pressed with method " + str(self.flag("method")))
        self.assertIn("COD is not available for this pincode", str(out.get("error")))

    # ------------------------------------------------------------------------------------------------------------
    # 5. GST invoice together with a NEWLY ADDED address (the app's own order of steps)
    # ------------------------------------------------------------------------------------------------------------
    def test_flipkart_new_address_then_gst_invoice_on_the_same_summary(self):
        import unified_automation as ua
        self.open("/flipkart_summary_add_gst.html")
        eng = GuardEngine("Flipkart", delivery_address=ADDR, gst_number=GSTIN)
        ua._flipkart_apply_chosen_address(self.d, eng, ADDR)           # UA: address first ...
        ua._flipkart_apply_gst(self.d, eng, GSTIN, BUSINESS)          # ... then GST (Flipkart order-summary step)
        self.assertEqual(self.js("return window.saved"),
                         {"house": "Second Floor, AB-12C", "name": "Testraj Singh", "mob": "9000000001"})
        body = self.body()
        self.assertIn(GSTIN, body)                                     # the pipeline's GST gate reads exactly this
        self.assertIn(BUSINESS.upper(), body)
        self.assertIn("AB-12C", self.js("return document.getElementById('cur').innerText"))
        self.assertTrue(eng.said("saved the new address"), eng.logs)

    def test_jiomart_new_address_then_cart_reload_then_gst_invoice(self):
        import unified_automation as ua
        cart = self.base + "/jiomart_cart_add_gst.html"
        self.d.get(cart)
        self.js("sessionStorage.clear()")
        self.d.get(cart)
        eng = GuardEngine("JioMart", delivery_address=ADDR, gst_number=GSTIN)
        ua._jiomart_apply_chosen_address(self.d, eng, ADDR)            # UA pipeline: address ...
        self.d.get(cart)                                               # ... the cart is opened again ...
        ua._jiomart_gst(self.d, eng, GSTIN)                            # ... then GST on the cart
        saved = json.loads(self.flag("saved"))
        self.assertEqual((saved["house"], saved["name"], saved["mobile"]), ("Second Floor, AB-12C", "Testraj Singh", "9000000001"))
        self.assertEqual(eng.run_context.get("gst_verified_in_cart"), GSTIN)   # the pipeline's GST gate is satisfied
        self.assertIn("AB-12C", self.js("return document.getElementById('cur').innerText"))
        self.assertIn("GST invoice is enabled for this order", self.body())

    def test_reliance_new_address_then_gst_invoice_on_order_review(self):
        import unified_automation as ua
        self.open("/reliance_review_add_gst.html")
        eng = GuardEngine("Reliance Digital", chosen=ADDR, gst_number=GSTIN)
        with mock.patch.object(ua, "delivery_pin", return_value="110001"):
            ua._reliance_use_delivery_pincode(self.d, eng)             # UA pipeline: order review address (adds it) ...
        ua._reliance_gst(self.d, eng, GSTIN)                           # ... then GST
        saved = self.js("return window.saved")
        self.assertEqual((saved["name"], saved["pincode"], saved["mobile"]), ("Testraj Singh", "110001", "9000000001"))
        self.assertEqual(eng.run_context.get("gst_verified_in_cart"), GSTIN)
        self.assertTrue(eng.said("added the chosen address"), eng.logs)

    # ------------------------------------------------------------------------------------------------------------
    # 6. signed out in the middle of checkout
    # ------------------------------------------------------------------------------------------------------------
    def test_sign_in_wall_is_seen_and_a_hidden_run_stops_at_once_saying_sign_in_again(self):
        import bulk_fill
        import unified_automation as ua
        walls = {"amazon": "/ap/signin/", "flipkart": "/checkout_signed_out.html?store=flipkart",
                 "jiomart": "/checkout_signed_out.html?store=jiomart", "reliance": "/checkout_signed_out.html?store=reliance"}
        for store, path in walls.items():
            brand = STORES[store]
            with self.subTest(store=store):
                self.open(path)
                self.js("sessionStorage.clear()")
                self.assertTrue(ua._store_needs_login(self.d, brand))
                eng = GuardEngine(brand)
                started = time.time()
                with mock.patch.dict(os.environ, {"AUTOMATION_BROWSER_MODE": "background"}), \
                        self.assertRaises(RuntimeError) as ctx:
                    ua._wait_for_store_login(self.d, eng, brand, 3)
                msg = str(ctx.exception)
                self.assertLess(time.time() - started, 5)              # no 15-minute wait in a hidden window
                self.assertIn(f"{brand} profile 3 is not signed in", msg.replace("account 3", "profile 3"))
                self.assertRegex(msg, r"(?i)sign in (again|to)")
                self.assertRegex(msg, r"run (it )?again")
                self.assertIn("Nothing was ordered", msg)
                self.assertTrue(bulk_fill.SIGNED_OUT.search(msg), msg)  # bulk: this profile is skipped, not retried
                self.assertIsNone(self.flag("pressed"))

    def test_amazon_address_step_meeting_the_sign_in_page_says_sign_in_again(self):
        import bulk_fill
        import heal
        import unified_automation as ua
        self.open("/ap/signin/")
        eng = GuardEngine("Amazon")
        with mock.patch.object(heal, "amazon_checkout_interruptions", lambda *a, **k: None), \
                self.assertRaises(RuntimeError) as ctx:
            ua._amazon_apply_chosen_address(self.d, eng, ADDR)
        msg = str(ctx.exception)
        self.assertIn("Amazon is not signed in on this profile", msg)
        self.assertIn("sign in once and try again", msg)
        self.assertTrue(bulk_fill.SIGNED_OUT.search(msg), msg)
        self.assertIsNone(self.flag("pressed"))

    def _step_on_wall(self, store, step):
        self.open(f"/checkout_signed_out.html?store={store}")
        eng = GuardEngine(STORES[store], chosen=ADDR)
        with self.assertRaises(Exception) as ctx:
            step(eng)
        self.assertIsNone(self.flag("pressed"))
        return str(ctx.exception)

    def test_flipkart_address_step_on_a_sign_in_wall_says_sign_in_again(self):
        """FIXED 27 Dec (H2, marker removed after it passed): was BUG (wrong message): automation/unified_automation.py `_flipkart_apply_chosen_address` (~:5049-5051 at the
        time of writing) raises "Flipkart showed no 'Change' for the delivery address ..." when the summary is a sign-in
        wall; the person is not told to sign in and bulk_fill.SIGNED_OUT does not match, so the profile is retried
        instead of skipped. FIX (H2): before that raise add `if _store_needs_login(driver, 'Flipkart'): raise
        RuntimeError(f"Flipkart is not signed in on this profile (its sign-in form is showing). Nothing was ordered;
        sign in once and try again.")` - or call `checkout_states.before_giving_up(driver, engine, 'Flipkart',
        'reach_checkout')` like the Amazon step does (page_model only names a 'login' page by its /login URL, so the
        `_store_needs_login` check is the one that catches an inline wall)."""
        import bulk_fill
        import unified_automation as ua
        msg = self._step_on_wall("flipkart", lambda eng: ua._flipkart_apply_chosen_address(self.d, eng, ADDR))
        self.assertTrue(bulk_fill.SIGNED_OUT.search(msg), msg)

    def test_flipkart_payment_step_on_a_sign_in_wall_stops_at_once_saying_sign_in_again(self):
        """FIXED 27 Dec (H6, marker removed after it passed): was BUG: payment_systems/flipkart_payment.py `ensure_checkout_payment_page` (~:57-59): while `_login_is_blocking`
        it just sleeps and loops for the whole 45 s, then raises "Flipkart did not reach the payment page after Buy
        Now." - in a hidden window nobody can sign in, and the message never says to. FIX: when `_login_is_blocking`
        is True and `AUTOMATION_BROWSER_MODE == 'background'` (no visible window), raise at once "Flipkart is not
        signed in on this profile (its sign-in form is showing). Nothing was ordered; sign in once and try again.";
        in a visible window keep waiting but use that same message at the timeout."""
        import bulk_fill
        from payment_systems.flipkart_payment import FlipkartPaymentSystem
        import payment_systems.flipkart_payment as fpm
        # the step's own default wait (45 s); robust under load: it must stop far sooner, and its waiting loop (the
        # 1.2 s sleeps it makes while a sign-in form blocks) must not run at all in a hidden window
        waits = []

        def sleep(seconds):
            waits.append(seconds)
            kit.fast_sleep(seconds)
        started = time.time()
        with mock.patch.object(fpm.time, "sleep", sleep), \
                mock.patch.dict(os.environ, {"AUTOMATION_BROWSER_MODE": "background"}):
            msg = self._step_on_wall("flipkart", lambda eng: FlipkartPaymentSystem().ensure_checkout_payment_page(self.d, eng))
        self.assertLess(time.time() - started, 15, "waited for a sign-in nobody can do")
        self.assertNotIn(1.2, waits, "the sign-in wait loop ran in a hidden window")
        self.assertTrue(bulk_fill.SIGNED_OUT.search(msg), msg)

    def test_jiomart_address_step_on_a_sign_in_wall_says_sign_in_again(self):
        """FIXED 27 Dec (H2, marker removed after it passed): was BUG (wrong message): automation/unified_automation.py `_jiomart_apply_chosen_address` (~:4703-4704) raises
        "JioMart's page shows no delivery-address chooser in the header" on a sign-in wall. FIX (H2): before that raise,
        `if _store_needs_login(driver, 'JioMart'): raise RuntimeError("JioMart is not signed in on this profile (its
        sign-in form is showing). Nothing was ordered; sign in once and try again.")`."""
        import bulk_fill
        import unified_automation as ua
        msg = self._step_on_wall("jiomart", lambda eng: ua._jiomart_apply_chosen_address(self.d, eng, ADDR))
        self.assertTrue(bulk_fill.SIGNED_OUT.search(msg), msg)

    def test_reliance_order_review_on_a_sign_in_wall_says_sign_in_again(self):
        """FIXED 27 Dec (H2, marker removed after it passed): was BUG (wrong message): automation/unified_automation.py `_reliance_review_ready` (~:1457-1472) treats a sign-in
        wall as a page that is still loading (reloads it, then raises "order review did not finish loading ... try
        again"). FIX (H2): at the top of `_reliance_review_ready` (and before its 'did not finish loading' raise) add
        `if _store_needs_login(driver, 'Reliance Digital'): raise RuntimeError("Reliance Digital is not signed in on
        this profile (its sign-in form is showing). Nothing was ordered; sign in once and try again.")`."""
        import bulk_fill
        import unified_automation as ua
        with mock.patch.object(ua, "delivery_pin", return_value="110001"):
            msg = self._step_on_wall("reliance", lambda eng: ua._reliance_use_delivery_pincode(self.d, eng))
        self.assertTrue(bulk_fill.SIGNED_OUT.search(msg), msg)


CROMA_BUY = {"product_name": "Galaxy Example 5G", "payment_method": "upi", "quantity": 1, "account": 1}
CROMA_BULK = {"product_name": "Galaxy Example 5G", "payment_method": "upi", "total_units": 1, "units_per_order": 1,
              "accounts": [1], "confirm_bulk": True, "confirm_total_units": "1", "pause_seconds": 0}


class _CromaSwitch(unittest.TestCase):
    """AUTOMATION_CHECKOUT_DISABLED as the subclass sets it (None = variable REMOVED, i.e. the real default).
    tests_support sets it to '' for the other tests, so the default is proven here with the variable gone."""
    SWITCH = None

    def setUp(self):
        import unified_automation as ua
        self.ua = ua
        self.engine = ua.ENGINES["croma"]
        self.env = mock.patch.dict(os.environ)
        self.env.start()
        os.environ.pop("AUTOMATION_CHECKOUT_DISABLED", None)
        if self.SWITCH is not None:
            os.environ["AUTOMATION_CHECKOUT_DISABLED"] = self.SWITCH
        with self.engine.lock:
            self.saved = (dict(self.engine.state), self.engine.bulk)
            self.engine.state["status"] = "idle"
            self.engine.bulk = None
        from app import app
        app.config.update(TESTING=True)
        self.app = app
        self.client = tests_support.use_authed_client(app).test_client()

    def tearDown(self):
        if self.engine.run_thread is not None:
            self.engine.run_thread.join(10)
        with self.engine.lock:
            self.engine.state.clear()
            self.engine.state.update(self.saved[0])
            self.engine.bulk = self.saved[1]
        self.env.stop()


class CromaOrdersByDefault(_CromaSwitch):
    """Decided 27 Dec 2026 (owner): the 5 marketplaces of the owner's app order in the public app too, Croma included:
    AUTOMATION_CHECKOUT_DISABLED defaults to '' (nothing switched off). Pipelines are stubbed: no store is contacted."""

    def test_default_accepts_a_croma_checkout(self):
        req = self.ua.validate_checkout_request(self.engine, "croma", dict(CROMA_BUY))
        self.assertEqual(req["payment_method"], "upi")
        self.assertEqual(req["product_name"], "Galaxy Example 5G")

    def test_start_reaches_the_croma_pipeline(self):
        reached = []

        def fake_pipeline(engine, *_a):
            reached.append(engine.brand)
            engine.state["status"] = "completed"

        with mock.patch.object(self.ua, "pipeline_call",
                               side_effect=lambda eng, key, req: (reached.append(key) or fake_pipeline, (eng,))):
            r = self.client.post("/api/automation/croma/start", json=dict(CROMA_BUY))
            self.assertEqual(r.status_code, 202, r.get_json())
            self.engine.run_thread.join(10)
        self.assertEqual(r.get_json()["status"], "started")
        self.assertEqual(reached, ["croma", "Croma"])               # pipeline_call chose Croma and its pipeline ran

    def test_real_pipeline_call_picks_the_croma_pipeline(self):
        req = self.ua.validate_checkout_request(self.engine, "croma", dict(CROMA_BUY))
        target, _args = self.ua.pipeline_call(self.engine, "croma", req)    # built, never called: no browser opens
        self.assertEqual(target.__name__, self.ua.run_croma_pipeline.__name__)

    def test_bulk_start_reaches_the_bulk_runner(self):
        import bulk_runner
        started = []
        with mock.patch.object(bulk_runner, "run_batch", side_effect=lambda *a, **k: started.append((a[1], a[3]))):
            r = self.client.post("/api/automation/croma/bulk/start", json=dict(CROMA_BULK))
            self.assertEqual(r.status_code, 202, r.get_json())
            for _ in range(100):
                if started:
                    break
                time.sleep(0.05)
        self.assertEqual(len(started), 1)
        store, reqs = started[0]
        self.assertEqual(store, "croma")
        self.assertEqual([(q["account"], q["quantity"]) for q in reqs], [(1, 1)])


class CromaSwitchedOffByEnv(_CromaSwitch):
    """The switch still works: AUTOMATION_CHECKOUT_DISABLED=croma refuses Croma ordering clearly (409), starts and
    queues nothing; Croma search / price comparison are not affected."""
    SWITCH = "croma"

    def test_switch_refuses_croma_checkout_clearly(self):
        with self.assertRaises(self.ua.CheckoutRequestError) as ctx:
            self.ua.validate_checkout_request(self.engine, "croma", dict(CROMA_BUY))
        self.assertEqual(ctx.exception.status, 409)
        self.assertIn("Croma checkout is switched off", str(ctx.exception))
        self.assertIn("AUTOMATION_CHECKOUT_DISABLED", str(ctx.exception))
        self.assertIn("search and price comparison", str(ctx.exception))
        self.assertIn("Nothing was started", str(ctx.exception))

    def test_switch_is_a_list_and_leaves_the_other_stores_on(self):
        os.environ["AUTOMATION_CHECKOUT_DISABLED"] = " Jiomart , croma "
        for store in ("croma", "jiomart"):
            with self.assertRaises(self.ua.CheckoutRequestError):
                self.ua.validate_checkout_request(self.ua.ENGINES[store], store, {**CROMA_BUY, "payment_method": "upi"})
        req = self.ua.validate_checkout_request(self.ua.ENGINES["flipkart"], "flipkart",
                                                {**CROMA_BUY, "payment_method": "cod"})
        self.assertEqual(req["payment_method"], "cod")

    def test_start_and_bulk_start_refuse_and_start_nothing(self):
        before = self.engine.state.get("status")
        with mock.patch.object(self.ua, "pipeline_call") as pipe:
            r = self.client.post("/api/automation/croma/start", json=dict(CROMA_BUY))
        self.assertEqual(r.status_code, 409, r.get_json())
        self.assertIn("Croma checkout is switched off", r.get_json()["error"])
        pipe.assert_not_called()
        import bulk_runner
        with mock.patch.object(bulk_runner, "run_batch") as run:
            r = self.client.post("/api/automation/croma/bulk/start", json=dict(CROMA_BULK))
        self.assertEqual(r.status_code, 409, r.get_json())
        self.assertIn("Croma checkout is switched off", r.get_json()["error"])
        run.assert_not_called()
        self.assertEqual(self.engine.state.get("status"), before)       # nothing started
        self.assertIsNone(self.engine.bulk)

    def test_busy_store_does_not_queue_a_switched_off_croma_buy(self):
        import run_queue
        os.environ["SALEFOX_MULTI_USER"] = "1"
        run_queue.clear()
        with self.engine.lock:
            self.engine.state["status"] = "running"                     # the store's one browser slot is busy
        r = self.client.post("/api/automation/croma/bulk/start", json=dict(CROMA_BULK))
        self.assertEqual(r.status_code, 409, r.get_json())
        self.assertIn("Croma checkout is switched off", r.get_json()["error"])
        self.assertNotIn("queued", r.get_json())
        self.assertEqual(run_queue.view("croma", None), [])

    def test_a_queued_croma_buy_is_refused_when_its_turn_comes(self):
        """Queued while Croma was on, switched off before its turn: the queue start refuses it with the same message."""
        import bulk_runner
        import run_queue
        os.environ["SALEFOX_MULTI_USER"] = "1"
        run_queue.clear()
        item = run_queue.enqueue("croma", {"username": "admin", "role": "admin"}, dict(CROMA_BULK))
        popped = run_queue.pop_next("croma")
        with mock.patch.object(bulk_runner, "run_batch") as run:
            code = self.app.config["SALEFOX_QUEUE_START"]["croma"](popped)
        self.assertEqual(code, 409)
        run.assert_not_called()
        hist = run_queue.history(item["id"])
        self.assertEqual(hist["state"], "failed")
        self.assertIn("Croma checkout is switched off", json.dumps(hist))
        run_queue.clear()


class AmazonGstWithFill(unittest.TestCase):
    """Amazon gives GST invoices only on Amazon Business: a bulk fill with a GSTIN is refused before anything starts
    (unified_automation bulk/start), so 'GST + newly added address' never reaches Amazon's address form."""

    def test_amazon_fill_with_gst_is_refused_up_front(self):
        from app import app
        app.config.update(TESTING=True)
        client = tests_support.use_authed_client(app).test_client()
        r = client.post("/api/automation/amazon/bulk/start", json={
            "product_name": "Galaxy Example 5G", "payment_method": "upi", "total_units": 1, "units_per_order": 1,
            "accounts": [1], "confirm_bulk": True, "confirm_total_units": "1", "pause_seconds": 0,
            "gst_number": GSTIN, "fill_mode": True, "tries_per_profile": 1})
        self.assertIn(r.status_code, (400, 409), r.get_json())
        self.assertIn("Amazon gives a GST invoice only on an Amazon Business account", r.get_json()["error"])
        self.assertIn("nothing was started", r.get_json()["error"])


if __name__ == "__main__":
    unittest.main()
