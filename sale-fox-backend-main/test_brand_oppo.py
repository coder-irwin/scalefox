"""19 Dec 2026: OPPO brand-store adapter (automation/brand_checkout/oppo.py) on SYNTHETIC pages.
The pages in tests_data/brand/oppo/ are hand-written: only the structure the adapter reads (seen on oppo.com/in in a guest
walk and signed in), all values made up (product 'Test Phone X', prices, addresses). They are served
from a local http.server and headless Chrome blocks every outside address, so no store is contacted and nothing is
clicked on a real store."""
import functools
import http.server
import os
import sys
import threading
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE)); sys.path.insert(0, str(HERE / "automation"))
import tests_support  # noqa: F401,E402
from brand_checkout import adapter_for  # noqa: E402
from brand_checkout.base import (OK, FINAL_STEP, NEEDS_ACCOUNT, PAGE_CHANGED, STORE_REFUSED, FAILED,  # noqa: E402
                                 UNSUPPORTED, run_checkout)
from brand_checkout.oppo import OppoAdapter, lines_to_remove, safe_to_press, norm  # noqa: E402
from brand_checkout.base import StepResult  # noqa: E402

PAGES = HERE / "tests_data" / "brand" / "oppo"
OUTSIDE = ["*oppo.com*", "*heytap*", "*google*", "*gstatic*", "*everesttech*", "*youtube*", "*facebook*",
           "*instagram*", "*twitter*", "*whatsapp*", "*peoplestrong*", "*hotjar*", "*doubleclick*"]


class Quiet(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def translate_path(self, path):
        # 23 Dec 2026: the adapter knows the checkout by its path; /in/store/checkout/onepage?f=<snapshot> serves one
        from urllib.parse import parse_qs, urlparse
        u = urlparse(path)
        if u.path.endswith("/store/checkout/onepage"):
            return str(PAGES / (parse_qs(u.query).get("f", ["missing"])[0] + ".html"))
        return super().translate_path(path)


class OppoHelpers(unittest.TestCase):
    def test_registered(self):
        self.assertIs(adapter_for("oppo"), OppoAdapter)
        self.assertFalse(OppoAdapter.guest_checkout)
        self.assertEqual(OppoAdapter.cart_url, "https://www.oppo.com/in/store/cart")

    def test_never_presses_payment_or_sign_in(self):
        for t in ("Buy now", "Pay now", "Place order", "Sign in with Google", "Sign in to see my address", "Create",
                  "Use my location", "Save card", "Verify Now"):
            self.assertFalse(safe_to_press(t), t)
        for t in ("Add to cart", "Check out", "Check", "Yes", "White", "6+256GB ₹13,999 from ₹4,666/mo",
                  "Increase Test Phone X quantity", "Delete Test Phone Y"):
            self.assertTrue(safe_to_press(t), t)

    def test_store_writes_storage_two_ways(self):
        self.assertEqual(norm("6+256GB"), norm("6+256 GB"))

    def test_which_cart_lines_go(self):
        items = [{"title": "Test Phone Y 5G", "variant": "Green | 4+128 GB"},
                 {"title": "Test Phone X 5G", "variant": "White | 8+256GB"},
                 {"title": "Test Phone X 5G", "variant": "Alpha Blue | 6+256 GB"}]
        gone = lambda keep: [f"{i['title']} {i['variant']}" for i in lines_to_remove(items, keep)]
        self.assertEqual(gone("Test Phone X 5G White 8+256 GB"),
                         ["Test Phone Y 5G Green | 4+128 GB", "Test Phone X 5G Alpha Blue | 6+256 GB"])
        self.assertEqual(gone("Test Phone X 5G"), ["Test Phone Y 5G Green | 4+128 GB"])   # model only: keep every variant
        self.assertEqual(len(gone("Test Phone Xs 5G Alpha Blue 6+256GB")), 3)          # Xs is not X


@unittest.skipIf(os.environ.get("SKIP_BROWSER_TESTS"), "browser tests disabled")
class OppoSavedPages(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(Quiet, directory=str(PAGES)))
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()
        cls.base = f"http://127.0.0.1:{cls.srv.server_address[1]}"
        from selenium import webdriver
        o = webdriver.ChromeOptions(); o.add_argument("--headless=new"); o.add_argument("--window-size=1400,900")
        # 24 Dec 2026: with only setBlockedURLs the saved checkout page sometimes never finished loading (d.get hung past
        # the run's limit, no request pending); no outside name resolves at all now, as in the Mi / Samsung tests
        o.add_argument("--host-resolver-rules=MAP * ~NOTFOUND , EXCLUDE 127.0.0.1")
        cls.d = webdriver.Chrome(options=o)
        cls.d.set_page_load_timeout(30)
        cls.d.execute_cdp_cmd("Network.enable", {})
        cls.d.execute_cdp_cmd("Network.setBlockedURLs", {"urls": OUTSIDE})

    @classmethod
    def tearDownClass(cls):
        cls.d.quit()
        cls.srv.shutdown()

    def adapter(self, **req):
        a = OppoAdapter(self.d, request=req)
        a.wait_s = 3.0
        a.pin_settle_s = 1.5
        return a

    def url(self, name):
        return f"{self.base}/{name}.html"

    # --- product page ----------------------------------------------------------------------------------------------
    def test_product_page_is_read(self):
        a = self.adapter()
        r = a.open_product(self.url("product"))
        self.assertEqual(r.state, OK, r.as_dict())
        self.assertEqual(r.data["title"], "Test Phone X")
        self.assertIn("₹14,999", r.data["price"])
        self.assertIn("Add to cart", r.data["buttons"])
        self.assertTrue(r.data["in_stock"])
        groups = {(o["group"], o["label"]): o for o in r.data["options"]}
        self.assertTrue(groups[("Color", "White")]["active"])
        self.assertTrue(groups[("Storage", "8+256GB")]["active"])
        self.assertTrue(groups[("Storage", "6+256GB")]["out_of_stock"])
        self.assertIn(("Storage", "6+256 GB"), groups)   # the store's second '6+256' tile (another SKU)

    def test_variant_found_and_checked(self):
        a = self.adapter()
        a.open_product(self.url("product"))
        r = a.choose_variant({"color": "White", "storage": "8+256 GB"})
        self.assertEqual(r.state, OK, r.as_dict())
        self.assertEqual(r.data["chosen"], {"Color": "White", "Storage": "8+256GB"})
        r = a.choose_variant({"title": "Test Phone X White 8+256GB"})
        self.assertEqual(r.state, OK, r.as_dict())

    def test_unknown_keys_are_ignored_not_taken_as_groups(self):
        # 19 Dec 2026 dashboard run: {'title', 'text'} stopped with "no 'text' group on the page"
        a = self.adapter()
        a.open_product(self.url("product"))
        r = a.choose_variant({"title": "Test Phone X White 8+256GB", "text": "Test Phone X White 8+256GB",
                              "model": "X"})
        self.assertEqual(r.state, OK, r.as_dict())
        self.assertEqual(r.data["chosen"], {"Color": "White", "Storage": "8+256GB"})
        r = a.choose_variant({"colour": "White", "text": "anything"})
        self.assertEqual(r.state, OK, r.as_dict())
        self.assertEqual(r.data["chosen"], {"Color": "White"})
        self.assertEqual(a.choose_variant({"text": "anything"}).state, FAILED)   # nothing usable asked for

    def test_variant_not_offered_lists_what_is(self):
        a = self.adapter()
        a.open_product(self.url("product"))
        r = a.choose_variant({"storage": "12+512GB"})
        self.assertEqual(r.state, FAILED)
        self.assertIn("8+256GB", r.detail)

    def test_add_to_cart_button_found(self):
        a = self.adapter()
        a.open_product(self.url("product"))
        btns = a.visible_buttons("Add to cart")
        self.assertEqual(len(btns), 1)
        self.assertEqual(btns[0].text.strip(), "Add to cart")
        self.assertEqual(a.visible_buttons("Buy now")[0].text.strip(), "Buy now")   # there, and never pressed

    def test_pincode_already_checked_is_read_without_typing(self):
        a = self.adapter()
        a.open_product(self.url("product"))
        r = a.set_pincode("110001")
        self.assertEqual(r.state, OK, r.as_dict())
        self.assertIn("Delivery to 110001", r.data["delivery"])

    def test_sold_out_product(self):
        a = self.adapter()
        r = a.open_product(self.url("product_sold_out"))
        self.assertEqual(r.data["title"], "Test Phone X Pro")
        self.assertFalse(r.data["in_stock"])
        r = a.add_to_cart()
        self.assertEqual(r.state, STORE_REFUSED)
        self.assertEqual(r.store_words, "Out of stock")
        r = a.set_pincode("110001")
        self.assertEqual(r.state, STORE_REFUSED)
        self.assertIn("Delivery is unavailable", r.store_words)

    # 24 Dec 2026 live: a signed-in product page (in stock, 'Add to cart' / 'Buy now') stopped at set_pincode with
    # "no delivery to 110001" in the same second as choose_variant. Only a visible, settled no-delivery message refuses.
    def test_no_delivery_section_is_unsupported_and_the_run_goes_on(self):
        a = self.adapter()
        a.open_product(self.url("product"))
        self.d.execute_script("document.querySelectorAll('.delivery-wrapper').forEach(e => e.remove())")
        r = a.set_pincode("110001")
        self.assertEqual(r.state, UNSUPPORTED, r.as_dict())
        self.assertIn("OPPO checks the saved address at checkout", r.detail)
        a.add_to_cart = lambda: StepResult("add_to_cart", STORE_REFUSED, "stop here")
        opened = a.open_product            # the run opens the product again: the section is gone there too
        a.open_product = lambda u: (opened(u), self.d.execute_script(
            "document.querySelectorAll('.delivery-wrapper').forEach(e => e.remove())"))[0]
        res = run_checkout(a, self.url("product"), pincode="110001")
        steps = [(s["step"], s["state"]) for s in res["steps"]]
        self.assertIn(("set_pincode", UNSUPPORTED), steps)
        self.assertEqual(res["stopped_at"], "add_to_cart", res)          # went past the PIN step

    def test_hidden_no_delivery_words_are_not_a_refusal(self):
        a = self.adapter()
        a.open_product(self.url("product"))
        self.d.execute_script("""const w = document.querySelector('.delivery-wrapper');
            w.querySelector('.product-delivery').style.display = 'none';
            const c = document.createElement('div'); c.className = 'product-delivery'; c.style.display = 'none';
            c.textContent = 'Delivery to 110001 Delivery is unavailable'; w.appendChild(c);""")
        r = a.set_pincode("110001")
        self.assertEqual(r.state, UNSUPPORTED, r.as_dict())
        self.assertNotIn("unavailable", r.detail)

    def test_no_pin_checker_in_the_section_is_unsupported(self):
        a = self.adapter()
        a.open_product(self.url("product"))
        self.d.execute_script("""const s = document.querySelector('.product-delivery');
            s.innerHTML = '<div class="delivery-text">Add delivery details at checkout</div>';""")
        r = a.set_pincode("110001")
        self.assertEqual(r.state, UNSUPPORTED, r.as_dict())

    def test_a_moment_of_unavailable_while_the_eta_loads_is_ok(self):
        a = self.adapter()
        a.open_product(self.url("product"))
        self.d.execute_script("""const m = document.querySelector('.product-delivery__main'); const keep = m.innerHTML;
            m.innerHTML = '<div class="delivery-text">Delivery is unavailable</div>';
            setTimeout(() => { m.innerHTML = keep; }, 700);""")
        r = a.set_pincode("110001")
        self.assertEqual(r.state, OK, r.as_dict())
        self.assertIn("Priority Delivery", r.data["delivery"])

    def test_unavailable_that_stays_is_refused_with_oppos_words(self):
        a = self.adapter()
        a.open_product(self.url("product"))
        self.d.execute_script("""document.querySelector('.product-delivery__main').innerHTML =
            '<div class="delivery-text">Delivery is unavailable</div>';""")
        r = a.set_pincode("110001")
        self.assertEqual(r.state, STORE_REFUSED, r.as_dict())
        self.assertEqual(r.store_words, "Delivery is unavailable")
        self.assertIn("'Delivery is unavailable'", r.detail)

    # --- cart ------------------------------------------------------------------------------------------------------
    def test_cart_with_one_item(self):
        a = self.adapter()
        a.cart_url = self.url("cart_1_item")
        r = a.open_cart()
        self.assertEqual(r.state, OK, r.as_dict())
        self.assertEqual(r.data["heading"], "Your Cart(1)")
        self.assertEqual(len(r.data["items"]), 1)
        it = r.data["items"][0]
        self.assertEqual((it["title"], it["variant"], it["quantity"]), ("Test Phone X", "White | 8+256GB", 1))
        self.assertEqual(it["delete_label"], "Delete Test Phone X")
        self.assertIn("Total ₹14,999", r.data["summary"])  # label + amount
        # quantity already right: nothing is pressed
        a.req["keep_title"] = "Test Phone X White 8+256GB"
        self.assertEqual(a.set_quantity(1).state, OK)
        # the stepper buttons the adapter presses are there, named by the store
        labels = [b.get_attribute("aria-label") for b in self.d.find_elements("css selector", "button[aria-label]")]
        self.assertIn("Increase Test Phone X quantity", labels)
        self.assertIn("Decrease Test Phone X quantity", labels)

    def test_cart_with_two_items_and_what_clean_cart_removes(self):
        a = self.adapter()
        a.cart_url = self.url("cart_2_items")
        r = a.open_cart()
        self.assertEqual([i["title"] for i in r.data["items"]], ["Test Phone Y", "Test Phone X"])
        drop = lines_to_remove(r.data["items"], "Test Phone X White 8+256GB")
        self.assertEqual([i["delete_label"] for i in drop], ["Delete Test Phone Y"])

    def test_empty_cart(self):
        a = self.adapter()
        a.cart_url = self.url("cart_empty")
        r = a.open_cart()
        self.assertEqual(r.state, OK, r.as_dict())
        self.assertTrue(r.data["empty"])
        self.assertEqual(r.data["items"], [])
        self.assertEqual(a.clean_cart("Test Phone X").state, OK)
        self.assertEqual(a.start_checkout().state, FAILED)   # nothing to check out

    # --- sign-in wall ----------------------------------------------------------------------------------------------
    def test_sign_in_wall_is_needs_account_with_store_words(self):
        a = self.adapter()
        self.d.get(self.url("after_checkout"))
        r = a.sign_in_check()
        self.assertEqual(r.state, NEEDS_ACCOUNT, r.as_dict())
        self.assertIn("Sign in with Google", r.store_words)
        self.assertIn("Phone", r.store_words)

    def test_cart_without_wall_is_not_signed_in(self):
        a = self.adapter()
        self.d.get(self.url("cart_1_item"))
        self.assertEqual(a.sign_in_wall(), "")

    def test_header_tells_a_guest(self):
        a = self.adapter()
        for page in ("product", "cart_1_item", "cart_empty"):
            self.d.get(self.url(page))
            self.assertEqual(a.account_state(), "guest", page)
        # the same header with the store's signed-in switches flipped (avatar shown, sync line hidden, a name)
        self.d.get(self.url("cart_1_item"))
        self.d.execute_script("""document.querySelectorAll('img.nav-avatar').forEach(e => e.style.display = '');
          document.querySelectorAll('.no-sign, .login-tip').forEach(e => e.style.display = 'none');
          document.querySelectorAll('.user-name p, p.user-name').forEach(e => e.textContent = 'Hi, Test');""")
        self.assertEqual(a.account_state(), "signed_in")

    # --- signed in (synthetic checkout pages: the structure seen 23 Dec 2026, made-up values) ---------------------------
    ADDRESS = {"name": "Test Person", "mobile": "9000000010", "house": "Floor 2, Block T-1, Test Village",
               "area": "Testpur Road, Testnagar", "city": "New Delhi", "state": "Delhi", "pincode": "110001"}

    def checkout(self, name, **req):
        self.d.get(f"{self.base}/in/store/checkout/onepage?f={name}")
        return self.adapter(**req)

    def test_signed_in_checkout_page_is_recognised(self):
        a = self.checkout("checkout_signed_in")
        self.assertEqual(a.account_state(), "signed_in")   # as seen live: avatar shown, sync line hidden, a name
        r = a.sign_in_check()
        self.assertEqual(r.state, OK, r.as_dict())
        self.assertEqual(r.data["saved_addresses"], 1)
        self.d.get(self.url("cart_1_item"))   # a page that is neither the cart path nor the checkout
        self.assertEqual(a.sign_in_check().state, PAGE_CHANGED)

    def test_saved_address_picked_by_pin_and_text(self):
        a = self.checkout("checkout_signed_in")
        r = a.select_address(self.ADDRESS)
        self.assertEqual(r.state, OK, r.as_dict())
        self.assertTrue(r.data["address"].endswith("110001"))
        self.assertEqual(r.data["tel"], "+91 9000000010")
        # another PIN, or the same PIN with another house line: never 'close enough'
        r = a.select_address({**self.ADDRESS, "pincode": "110005"})
        self.assertEqual(r.state, FAILED)
        self.assertIn("saved PINs: 110001", r.detail)
        self.assertEqual(a.select_address({**self.ADDRESS, "house": "House 9, Other Street"}).state, FAILED)
        self.assertEqual(a.select_address({**self.ADDRESS, "pincode": ""}).state, FAILED)

    def test_two_saved_addresses_the_matching_one_is_chosen(self):
        a = self.checkout("checkout_two_addresses")
        r = a.select_address(self.ADDRESS)
        self.assertEqual(r.state, OK, r.as_dict())
        self.assertTrue(r.data["address"].endswith("110001"))
        # the matching card not chosen: its select button is pressed; the saved page cannot react, so it is FAILED,
        # never OK on the wrong address
        self.d.execute_script("""const c = document.querySelectorAll('.shipping-address .address-list-item');
          c[1].classList.remove('active'); c[1].querySelector('.select-action').setAttribute('aria-pressed', 'false');
          c[0].classList.add('active');""")
        r = a.select_address(self.ADDRESS)
        self.assertEqual(r.state, FAILED, r.as_dict())
        self.assertIn("did not choose it", r.detail)

    def test_no_saved_address_stops_before_the_last_step(self):
        a = self.checkout("checkout_no_address")
        self.assertEqual(a.sign_in_check().state, OK)
        r = a.select_address(self.ADDRESS)
        self.assertEqual(r.state, FAILED, r.as_dict())
        self.assertIn("no saved address", r.detail)
        self.assertEqual(a.final_review().state, FAILED)

    def test_payment_is_chosen_after_place_order_so_not_here(self):
        a = self.checkout("checkout_signed_in")
        for r in (a.read_payment_methods(), a.select_payment("upi")):
            self.assertEqual(r.state, UNSUPPORTED)
            self.assertIn("after 'Place order'", r.detail)
        self.assertEqual(OppoAdapter.payment_methods_seen, ())

    def test_final_review_reads_place_order_and_never_presses_it(self):
        a = self.checkout("checkout_signed_in", quantity=1)
        pressed = []
        a.press = lambda el: pressed.append(el) or True
        r = a.final_review()
        self.assertEqual(r.state, FINAL_STEP, r.as_dict())
        self.assertEqual(r.data["button_text"], "Place order")
        self.assertEqual(r.data["total"], "₹14,499")
        self.assertEqual(r.data["items"][0]["title"], "Test Phone X")
        self.assertIn("Terms of Sale", r.store_words)
        self.assertEqual(pressed, [])
        self.assertEqual(self.d.current_url.split("?")[0], f"{self.base}/in/store/checkout/onepage")
        self.assertEqual(self.checkout("checkout_signed_in", quantity=3).final_review().state, FAILED)  # 1 piece there
        self.assertFalse(safe_to_press("Place order"))
        self.assertFalse(safe_to_press("Agree & Continue"))

    def test_gstin_box(self):
        a = self.checkout("checkout_signed_in")
        self.assertEqual(a.set_gst("").state, OK)                        # retail invoice, nothing typed
        self.assertEqual(a.set_gst("12345").state, FAILED)
        r = a.set_gst("07AAAAA0000A1Z5", "Test Traders")
        self.assertEqual(r.state, OK, r.as_dict())
        self.assertEqual(self.d.execute_script("return document.querySelector('input[name=gstin]').value"),
                         "07AAAAA0000A1Z5")
        self.assertEqual(self.checkout("checkout_no_address").set_gst("07AAAAA0000A1Z5").state, PAGE_CHANGED)

    def test_signed_in_run_reaches_the_last_step_and_stops(self):
        a = self.checkout("checkout_signed_in", quantity=1)
        url = self.d.current_url
        a.open_product = lambda u: StepResult("open_product", OK)
        a.add_to_cart = lambda: StepResult("add_to_cart", OK)
        a.open_cart = lambda: StepResult("open_cart", OK)
        a.start_checkout = lambda: (self.d.get(url), StepResult("start_checkout", OK))[1]
        res = run_checkout(a, "https://www.oppo.com/in/product/test-phone-x.P.P0000001", address=self.ADDRESS)
        self.assertEqual((res["state"], res["stopped_at"]), (FINAL_STEP, "final_review"), res)
        steps = [s["step"] for s in res["steps"]]
        self.assertEqual(steps[-4:], ["sign_in_check", "select_address", "read_payment_methods", "final_review"])

    def test_guest_run_stops_at_a_failed_step_never_past(self):
        # a run on the sold-out page stops at add_to_cart with the store's words; nothing after it runs
        a = self.adapter()
        a.cart_url = self.url("cart_empty")
        res = run_checkout(a, self.url("product_sold_out"))
        self.assertEqual((res["stopped_at"], res["state"], res["store_words"]), ("add_to_cart", STORE_REFUSED,
                                                                              "Out of stock"))


if __name__ == "__main__":
    unittest.main()
