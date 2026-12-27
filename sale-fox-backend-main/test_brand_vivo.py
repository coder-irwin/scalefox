"""19 Dec 2026: vivo e-store adapter (automation/brand_checkout/vivo.py) on SYNTHETIC hand-written pages
(tests_data/brand/vivo/: only the DOM the adapter reads, all values made up). Pages are served from a local http.server in headless Chrome;
no store is contacted, nothing is typed except a pincode into a local page, nothing is paid.
Where a step needs the page to react (tick a cart row, choose a variant, Add to cart), the test adds a few lines of
JavaScript that does what the store page does (seen 18 Dec)."""
import os, shutil, sys, unittest
from pathlib import Path
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE)); sys.path.insert(0, str(HERE / "automation"))
import tests_support  # noqa: F401,E402
from brand_checkout import adapter_for  # noqa: E402
from brand_checkout.base import OK, NEEDS_ACCOUNT, STORE_REFUSED, FAILED  # noqa: E402

SNAP = HERE / "tests_data" / "brand" / "vivo"


@unittest.skipIf(os.environ.get("SKIP_BROWSER_TESTS"), "browser tests disabled")
class VivoSnapshotTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import functools, http.server, socketserver, tempfile, threading
        from selenium import webdriver
        cls.tmp = tempfile.TemporaryDirectory()
        root = Path(cls.tmp.name)
        for f in SNAP.glob("*.html"):
            shutil.copy(f, root / f.name)
        handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=str(root))
        handler.log_message = lambda *a, **k: None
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
        a = adapter_for("vivo")(self.d, request=req)
        a.wait_s = 2.5
        return a

    def js(self, s, *a):
        return self.d.execute_script(s, *a)

    # --- registry / class facts --------------------------------------------------------------------------------
    def test_registered_with_real_cart_url_and_no_guest_checkout(self):
        cls = adapter_for("vivo")
        self.assertEqual(cls.cart_url, "https://shop.vivo.com/in/cart/list")   # /in/cart is a 404 (seen 18 Dec)
        self.assertFalse(cls.guest_checkout)

    # --- product page -------------------------------------------------------------------------------------------
    def test_open_product_reads_title_price_and_buttons(self):
        a = self.adapter()
        r = a.open_product(f"{self.base}/product.html")
        self.assertEqual(r.state, OK, r.as_dict())
        self.assertEqual(r.data["title"], "Test Phone X 5G 4GB+64GB Alpha Blue")
        self.assertEqual(r.data["price"], "12,999.00")
        self.assertTrue(r.data["add_to_cart"]); self.assertTrue(r.data["buy_now"]); self.assertFalse(r.data["out_of_stock"])

    def test_variants_read_with_out_of_stock_and_selection(self):
        v = self.adapter("product.html").read_variants()
        spec = {x["name"]: x for x in v if x["group"] == "spec"}
        col = {x["name"]: x for x in v if x["group"] == "colour"}
        self.assertEqual(set(spec), {"4GB+128GB 5G", "6GB+128GB 5G", "6GB+256GB 5G", "4GB+64GB 5G"})
        self.assertTrue(spec["4GB+64GB 5G"]["checked"]); self.assertFalse(spec["4GB+64GB 5G"]["out_of_stock"])
        self.assertTrue(spec["4GB+128GB 5G"]["out_of_stock"]); self.assertTrue(spec["6GB+256GB 5G"]["out_of_stock"])
        self.assertTrue(col["Alpha Blue"]["checked"]); self.assertTrue(col["Gamma Black"]["out_of_stock"])

    def test_choose_variant_already_selected_is_ok_without_pressing(self):
        a = self.adapter("product.html")
        r = a.choose_variant({"ram": "4GB", "storage": "64GB", "colour": "Alpha Blue"})
        self.assertEqual(r.state, OK, r.as_dict())
        self.assertEqual(r.data["chosen"], {"spec": "4GB+64GB 5G", "colour": "Alpha Blue"})

    def test_choose_variant_out_of_stock_is_refused_with_store_words(self):
        a = self.adapter("product.html")
        r = a.choose_variant({"spec": "4GB+128GB"})
        self.assertEqual(r.state, STORE_REFUSED)
        self.assertIn("Out of stock", r.store_words)
        r = a.choose_variant({"colour": "Gamma Black"})
        self.assertEqual(r.state, STORE_REFUSED)
        self.assertIn("Gamma Black Out of stock", r.store_words)

    def test_choose_variant_unknown_storage_is_refused(self):
        r = self.adapter("product.html").choose_variant({"spec": "12GB+512GB"})
        self.assertEqual(r.state, STORE_REFUSED)
        self.assertIn("4GB+64GB", r.store_words)

    def test_choose_variant_presses_and_verifies_title(self):
        a = self.adapter("product.html")
        # what the store page does (seen 18 Dec): the radio becomes aria-checked, the h1 and URL change to the new sku
        self.js("""document.querySelectorAll('[aria-label=Specification] [role=radio]').forEach(r => r.addEventListener('click', () => {
            document.querySelectorAll('[aria-label=Specification] [role=radio]').forEach(x => x.setAttribute('aria-checked', 'false'));
            r.setAttribute('aria-checked', 'true');
            const h = document.querySelector('h1.title'); h.innerText = h.innerText.replace(/\\d+GB\\+\\d+GB/, r.innerText.trim().split(/\\s/)[0]);
            history.replaceState(null, '', '?skuId=10002'); }));""")
        r = a.choose_variant({"ram": "6GB", "storage": "128GB"})
        self.assertEqual(r.state, OK, r.as_dict())
        self.assertEqual(r.data["title"], "Test Phone X 5G 6GB+128GB Alpha Blue")
        self.assertEqual(r.data["sku"], "10002")

    def test_choose_variant_that_does_not_react_is_not_reported_ok(self):
        r = self.adapter("product.html").choose_variant({"spec": "6GB+128GB"})   # static page: the click changes nothing
        self.assertEqual(r.state, FAILED)

    def test_pincode_already_checked_reads_delivery_words(self):
        a = self.adapter("product.html")
        dv = a.read_delivery()
        self.assertEqual((dv["pincode"], dv["city"], dv["has_input"], dv["change"]), ("110001", "Delhi", False, True))
        r = a.set_pincode("110001")
        self.assertEqual(r.state, OK, r.as_dict())
        self.assertIn("Estimated delivery", r.store_words)
        self.assertIn("Free Delivery", r.store_words)

    def test_pincode_refusal_is_store_refused(self):
        a = self.adapter("product.html")
        # seen 18 Dec: 'Change' opens 'Choose your address' (body below is a hand-written replica); 999999 gave the
        # words below. The synthetic page keeps only the dialog's header (the store renders the body when it opens).
        self.js("""const w = [...document.querySelectorAll('.add-address-popup .el-dialog__wrapper')]
                     .find(x => /Choose your address/.test(x.innerHTML));
            w.querySelector('.el-dialog').insertAdjacentHTML('beforeend', `<div class="el-dialog__body"><div class="empty">
              No addresses available <div role="button" class="login-btn">Sign in to view addresses</div></div>
              <div class="footer"><div class="pincode-box"><div class="pincode-container"><div class="pincode-input-box">
              <div class="input-box"><input type="text" placeholder="Please enter your pincode" maxlength="6" class="p-input">
              <span class="check active">Check</span></div></div></div></div></div></div>`);
            [...document.querySelectorAll('.delivery [role=button]')].find(b => /Change/.test(b.innerText))
              .addEventListener('click', () => { w.style.display = ''; });
            w.querySelector('span.check').addEventListener('click', () => {
              const e = document.createElement('div'); e.className = 'error-info';
              e.innerText = 'Sorry, this item can not be delivered to the current pincode';
              w.querySelector('.pincode-input-box').appendChild(e); });""")
        r = a.set_pincode("999999")
        self.assertEqual(r.state, STORE_REFUSED, r.as_dict())
        self.assertEqual(r.store_words, "Sorry, this item can not be delivered to the current pincode")

    def test_add_to_cart_control_and_added_dialog(self):
        a = self.adapter("product.html")
        btn = a.add_to_cart_control()
        self.assertIsNotNone(btn)
        self.assertEqual(btn.get_attribute("aria-label"), "Add to cart")
        self.assertFalse(a.added_dialog_shown())
        self.assertTrue(self.adapter("product_added_dialog.html").added_dialog_shown())

    def test_add_to_cart_waits_for_added_dialog_and_closes_it_with_confirm(self):
        self.d.get(f"{self.base}/product_added_dialog.html")
        dialog = self.js("""return [...document.querySelectorAll('.v-dialog-wrapper')]
                              .find(w => /Added to cart/.test(w.innerText)).outerHTML""")
        a = self.adapter("product.html")
        self.js("""const html = arguments[0];
            document.querySelector('[role=button][aria-label="Add to cart"]').addEventListener('click', () => {
              const t = document.createElement('div'); t.innerHTML = html; document.body.appendChild(t);
              t.querySelector('[aria-label=Confirm]').addEventListener('click', () => {
                t.querySelector('.el-dialog__wrapper').style.display = 'none'; window.confirmed = 1; });
              t.querySelector('[aria-label="Check out"]').addEventListener('click', () => { window.checkout = 1; }); });""",
                dialog)
        r = a.add_to_cart()
        self.assertEqual(r.state, OK, r.as_dict())
        self.assertEqual(r.store_words, "Added to cart")
        self.assertTrue(self.js("return !!window.confirmed")); self.assertFalse(self.js("return !!window.checkout"))

    # --- cart -----------------------------------------------------------------------------------------------------
    def test_cart_one_item_reads_row_quantity_and_unticked_state(self):
        c = self.adapter("cart_one_item.html").read_cart()
        self.assertEqual(len(c["rows"]), 1)
        row = c["rows"][0]
        self.assertEqual(row["name"], "Test Phone X 5G,4GB+64GB,Alpha Blue")
        self.assertEqual((row["quantity"], row["checked"], row["plus_disabled"], row["minus_disabled"]), (1, False, True, True))
        self.assertEqual(row["total"], "₹12,999.00")
        self.assertEqual(c["footer"], "0 Items selected,total:₹0.00")
        self.assertFalse(c["empty"])

    def test_empty_cart(self):
        c = self.adapter("cart_empty.html").read_cart()
        self.assertEqual(c["rows"], []); self.assertTrue(c["empty"])

    def test_clean_cart_picks_only_the_other_variant(self):
        a = self.adapter("cart_two_items.html")
        rows = a.read_cart()["rows"]
        self.assertEqual([r["name"] for r in rows], ["Test Phone X 5G,6GB+128GB,Alpha Blue", "Test Phone X 5G,4GB+64GB,Alpha Blue"])
        extra = a.rows_to_remove("vivo Test Phone X 5G 4GB+64GB Alpha Blue", rows)
        self.assertEqual([r["name"] for r in extra], ["Test Phone X 5G,6GB+128GB,Alpha Blue"])
        self.assertEqual(extra[0]["delete_label"], "Test Phone X 5G,6GB+128GB,Alpha Blue delete")

    def test_delete_confirmation_words(self):
        self.assertIn("Are you sure to delete this item from your cart?",
                      self.adapter("cart_remove_confirm.html")._visible_dialog_text())

    def test_quantity_above_one_is_refused_when_plus_is_disabled(self):
        a = self.adapter("cart_one_item.html")
        self.assertEqual(a.set_quantity(1).state, OK)
        r = a.set_quantity(2)
        self.assertEqual(r.state, STORE_REFUSED, r.as_dict())
        self.assertIn("maximum of one orders per month", r.store_words)

    def test_start_checkout_ticks_the_row_then_sign_in_wall_is_needs_account(self):
        a = self.adapter("cart_one_item.html", keep_title="vivo Test Phone X 5G 4GB+64GB Alpha Blue")
        # seen 18 Dec: ticking the row makes the footer '1 Items selected,total:<price>'; Check out goes to sign-in
        self.js("""const cb = document.querySelector('[role=row].shop-item [role=checkbox]');
            cb.addEventListener('click', () => { const on = cb.getAttribute('aria-checked') !== 'true';
              cb.setAttribute('aria-checked', on ? 'true' : 'false');
              document.querySelector('.tip-box').innerText = on ? '1 Items selected,total:₹12,999.00' : '0 Items selected,total:₹0.00'; });
            document.querySelector('.checkout-btn').addEventListener('click', () => {
              if (cb.getAttribute('aria-checked') === 'true') location.href = '/after_checkout.html'; });""")
        r = a.start_checkout()
        self.assertEqual(r.state, OK, r.as_dict())
        self.assertIn("1 Items selected", r.store_words)
        s = a.sign_in_check()
        self.assertEqual(s.state, NEEDS_ACCOUNT, s.as_dict())
        self.assertIn("Password sign-in", s.store_words)
        self.assertIn("Sign in with email verification code", s.store_words)

    def test_start_checkout_refuses_to_guess_between_two_items(self):
        r = self.adapter("cart_two_items.html").start_checkout()
        self.assertEqual(r.state, FAILED)

    def test_sign_in_wall_snapshot_is_needs_account(self):
        r = self.adapter("after_checkout.html").sign_in_check()
        self.assertEqual(r.state, NEEDS_ACCOUNT)
        self.assertIn("Account sign-in", r.store_words)

    def test_account_steps_off_the_confirm_page_are_page_changed_not_guessed(self):
        a = self.adapter("after_checkout.html")
        for r in (a.select_address({}), a.set_gst("07ABCDE1234F1Z5"), a.select_payment("upi"), a.final_review(),
                  a.read_payment_methods()):
            self.assertEqual(r.state, "PAGE_CHANGED", r.as_dict())

    # --- signed in (23 Dec 2026): synthetic /in/order/confirm page (structure only, values made up) ---------------------
    ADDRESS = {"name": "Test Person", "mobile": "9000000001", "house": "Flat 1, Test Building",
               "area": "Test Road, Testpur", "city": "New Delhi", "state": "Delhi", "pincode": "110001"}

    def confirm(self):
        a = self.adapter("confirm_signed_in.html")
        a.confirm_path = "/confirm_signed_in.html"
        return a

    def test_signed_in_class_facts(self):
        cls = adapter_for("vivo")
        self.assertTrue(cls.gst_supported)
        self.assertEqual(cls.payment_methods_seen, ("Online payments",))

    def test_confirm_page_is_read_as_seen(self):
        c = self.confirm().read_confirm()
        self.assertEqual([(x["name"], x["pincode"], x["checked"]) for x in c["addresses"]], [("Test Person", "110001", True)])
        self.assertEqual(c["payment_options"], ["Online payments"])
        self.assertEqual((c["payable"], c["button_text"], c["button_enabled"]), ("₹12,999.00", "Place order", True))
        self.assertTrue(c["billing_same"]); self.assertFalse(c["gst_ticked"])
        self.assertEqual(c["items"][0]["name"], "Test Phone X 5G 4GB+64GB Alpha Blue")

    def test_select_address_picks_the_saved_address_by_pin_and_street(self):
        r = self.confirm().select_address(self.ADDRESS)
        self.assertEqual(r.state, OK, r.as_dict())
        self.assertEqual(r.data["address"]["street"], "Flat 1, Test Building, Test Road, Testpur")
        self.assertEqual(r.data["notes"], [])

    def test_select_address_presses_the_matching_row_when_another_is_selected(self):
        a = self.confirm()
        # REPLICA of a second saved address (seen: one per account); rows are role=radio, pressing selects that row only
        self.js(r"""const w = document.querySelector('.address-item-wrapper').parentElement;
            const c = w.cloneNode(true); c.id = '1000002';
            c.querySelector('.address').textContent = 'House 9, Other Lane, Dwarka';
            c.querySelector('.info span').textContent = '110075';
            w.parentElement.insertBefore(c, w);
            const radios = () => [...document.querySelectorAll('.address-item-wrapper [role=radio]')];
            radios().forEach((r, i) => r.setAttribute('aria-checked', i === 0 ? 'true' : 'false'));
            radios().forEach(r => r.addEventListener('click', () => radios().forEach(x =>
                x.setAttribute('aria-checked', x === r ? 'true' : 'false'))));""")
        r = a.select_address(self.ADDRESS)
        self.assertEqual(r.state, OK, r.as_dict())
        self.assertEqual(r.data["address"]["pincode"], "110001")
        self.assertEqual([x["checked"] for x in a.read_confirm()["addresses"]], [False, True])

    def test_select_address_never_guesses_an_address_that_is_not_saved(self):
        r = self.confirm().select_address({**self.ADDRESS, "house": "House 9, Other Lane", "area": "Dwarka",
                                           "pincode": "110075"})
        self.assertEqual(r.state, FAILED)
        self.assertIn("add it to the account's vivo address book", r.detail)
        self.assertIn("Flat 1, Test Building", r.store_words)
        same_pin_other_street = self.confirm().select_address({**self.ADDRESS, "house": "B-12, Some Other Road",
                                                               "area": "Uttam Nagar"})
        self.assertEqual(same_pin_other_street.state, FAILED)

    def test_select_address_with_no_saved_address_says_so(self):
        a = self.confirm()
        self.js("document.querySelectorAll('.address-item-wrapper').forEach(e => e.parentElement.remove())")
        r = a.select_address(self.ADDRESS)
        self.assertEqual(r.state, FAILED)
        self.assertIn("no saved delivery address", r.detail)

    def test_payment_methods_online_only_no_cod(self):
        a = self.confirm()
        r = a.read_payment_methods()
        self.assertEqual(r.state, OK, r.as_dict())
        self.assertEqual((r.data["methods"], r.data["cod_offered"]), (["Online payments"], False))
        self.assertIn("UPI", r.data["payment_page_methods_per_faq"])
        cod = a.select_payment("cod")
        self.assertEqual(cod.state, STORE_REFUSED)
        self.assertIn("Online payments", cod.store_words)
        self.assertIn("No, Cash on delivery facility", cod.store_words)
        for method, label in (("upi", "UPI"), ("netbanking", "Net Banking"), ("cards", "Credit / Debit Card")):
            r = a.select_payment(method)
            self.assertEqual((r.state, r.data["method"], r.data["wanted"]), (OK, "Online payments", label), r.as_dict())
            self.assertEqual(r.data["button_text"], "Place order")
        self.assertEqual(a.select_payment("emi").state, "UNSUPPORTED")
        self.assertIsNone(self.js("return sessionStorage.getItem('placed')"))

    def test_final_review_is_the_last_step_and_never_presses_place_order(self):
        a = self.confirm()
        self.js("document.querySelector('.btn-buy').addEventListener('click', () => sessionStorage.setItem('placed', '1'));"
                "sessionStorage.removeItem('placed');")
        r = a.final_review()
        self.assertEqual(r.state, "FINAL_STEP", r.as_dict())
        self.assertEqual((r.data["total"], r.data["button_text"], r.data["button_enabled"]), ("₹12,999.00", "Place order", True))
        self.assertIn("By placing an order, you agree to the Test Terms", r.store_words)
        self.assertFalse(a._press(self.js("return document.querySelector('.btn-buy')"), "test"))   # refused by words
        self.assertIsNone(self.js("return sessionStorage.getItem('placed')"))

    def test_final_review_stops_with_vivos_words_when_a_dialog_covers_the_page(self):
        a = self.confirm()
        self.js(r"""const w = document.createElement('div'); w.className = 'el-dialog__wrapper';
            w.textContent = 'Order limit reached for this month'; document.body.appendChild(w);""")
        r = a.final_review()
        self.assertEqual(r.state, STORE_REFUSED)
        self.assertIn("Order limit reached", r.store_words)

    GST_REPLICA = r"""const t = document.querySelector('.gst-title');
        t.addEventListener('click', () => {
          const on = t.getAttribute('aria-checked') !== 'true'; t.setAttribute('aria-checked', on ? 'true' : 'false');
          const box = document.querySelector('.gst-code-box'); if (box) box.remove();
          if (on) t.insertAdjacentHTML('afterend', '<div class="gst-code-box"><div class="g-code"><div class="g-code-title">GSTIN '
            + '<span class="re-icon">*</span></div><div class="g-input-box"><div class="prefix">07</div><input type="text" '
            + 'maxlength="13" placeholder="Enter GSTIN"><div class="num-text">0/13</div></div></div>'
            + '<div role="alert" aria-live="assertive" class="company-info"></div></div>'); });"""

    def test_gstin_with_the_delivery_states_prefix_is_typed_after_it(self):
        a = self.confirm()
        self.js(self.GST_REPLICA)   # REPLICA of 'Use GSTIN' (seen: ticked -> 'GSTIN *', prefix 07, 13-character box)
        r = a.set_gst("07AAACT0000A1ZH", "Test Business")
        self.assertEqual(r.state, OK, r.as_dict())
        self.assertEqual(self.js("return document.querySelector('.gst-code-box input').value"), "AAACT0000A1ZH")

    def test_gstin_from_another_state_is_refused_and_the_box_unticked(self):
        a = self.confirm()
        self.js(self.GST_REPLICA)
        r = a.set_gst("09AAACT0000A1ZD")
        self.assertEqual(r.state, STORE_REFUSED, r.as_dict())
        self.assertIn("state code to 07", r.detail)
        self.assertEqual(self.js("return document.querySelector('.gst-title').getAttribute('aria-checked')"), "false")

    def test_signed_in_product_page_shows_the_saved_address_pin(self):
        a = self.adapter("product_signed_in.html")
        r = a.set_pincode("110001")
        self.assertEqual(r.state, OK, r.as_dict())
        self.assertIn("Free Delivery for Member", r.store_words)

    def test_payment_and_account_controls_are_never_pressed(self):
        a = self.adapter("after_checkout.html")
        el = a._find("//*[@role='button' and normalize-space()='Password sign-in']")
        self.assertIsNotNone(el)
        self.assertFalse(a._press(el, "test"))
        self.assertIn("Account sign-in", a.body_text())   # still on the same page


if __name__ == "__main__":
    unittest.main()
