"""19 Dec 2026: Apple India brand-store adapter on SYNTHETIC pages (tests_data/brand/apple, 27 Dec 2026: hand-written
pages that keep only the DOM the adapter reads - data-autom / ids / names / the words it matches - with made-up
products, prices, people and addresses; no scripts, so nothing on a page reacts by itself). The pages follow the guest
walk-through of 18-19 Dec 2026. Where a test needs the page to react (a radio enabling Add to Bag, Remove taking a line
away, Check Out opening the sign-in page) a two-line replica script stands in for the store's, as noted in each test.
No store is contacted; nothing is typed or paid."""
import functools, http.server, os, socketserver, sys, threading, unittest
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent)); sys.path.insert(0, str(Path(__file__).resolve().parent / "automation"))
import tests_support  # noqa: F401,E402
from brand_checkout import adapter_for  # noqa: E402
from brand_checkout.base import OK, FINAL_STEP, NEEDS_ACCOUNT, STORE_REFUSED, FAILED, UNSUPPORTED, PAGE_CHANGED  # noqa: E402
from brand_checkout.apple import AppleAdapter, parse_wanted  # noqa: E402

DATA = Path(__file__).resolve().parent / "tests_data" / "brand" / "apple"

# replicas of what Apple's page code did live (the synthetic pages carry no scripts)
ENABLE_ADD_ON_NO_APPLECARE = """document.querySelector('input[data-autom=noapplecare]').addEventListener('change', () => {
  const b = document.querySelector('button[data-autom=add-to-cart]');  // live: iphone16_4_all_chosen has neither attribute
  b.removeAttribute('disabled'); b.removeAttribute('aria-disabled'); });"""
REMOVE_TAKES_LINE_AWAY = """document.addEventListener('click', e => { const b = e.target.closest('[data-autom=bag-item-remove-button]');
  if (!b) return; e.preventDefault(); let li = b.closest('li');
  while (li && !li.querySelector('[data-autom=bag-item-name]')) li = li.parentElement.closest('li'); if (li) li.remove(); }, true);"""
CHECKOUT_OPENS_SIGN_IN = """document.querySelectorAll('button[data-autom=checkout]').forEach(b => b.addEventListener('click',
  () => { location.href = '/checkout_sign_in.html'; }));"""


class Log:
    def __init__(self): self.lines = []
    def __call__(self, m, level="INFO"): self.lines.append((level, m))


@unittest.skipIf(os.environ.get("SKIP_BROWSER_TESTS"), "browser tests disabled")
class AppleSnapshotTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from selenium import webdriver
        class Quiet(http.server.SimpleHTTPRequestHandler):
            def log_message(self, *a, **k): pass
        handler = functools.partial(Quiet, directory=str(DATA))
        cls.srv = tests_support.ReplicaServer(("127.0.0.1", 0), handler)
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()
        cls.base = f"http://127.0.0.1:{cls.srv.server_address[1]}"
        o = webdriver.ChromeOptions(); o.add_argument("--headless=new"); o.add_argument("--window-size=1400,950")
        cls.d = webdriver.Chrome(options=o)

    @classmethod
    def tearDownClass(cls):
        cls.d.quit(); cls.srv.shutdown(); cls.srv.server_close()

    def ad(self, page=None, replica=None, cart="bag_one_item.html"):
        a = AppleAdapter(self.d, Log())
        a.wait_s = 3
        a.cart_url = f"{self.base}/{cart}"
        if page:
            self.d.get(f"{self.base}/{page}")
            if replica:
                self.d.execute_script(replica)
        return a

    # --- configurator ---------------------------------------------------------------------------------------------
    def test_registered(self):
        self.assertIs(adapter_for("apple"), AppleAdapter)
        self.assertTrue(AppleAdapter.guest_checkout)

    def test_configurator_choices_found(self):
        a = self.ad("iphone16_1_initial.html")
        c = a.read_configurator()
        self.assertEqual(c["models"], ["Test Phone X"])
        self.assertEqual(c["colours"], ["Blue", "Green", "White", "Red", "Black"])
        self.assertEqual(c["storages"], [])
        self.assertEqual(c["fixed_storage"], "128GB")
        self.assertEqual(c["checked"], ["dimensionScreensizesmall"])
        self.assertFalse(c["no_trade_in"]["enabled"]); self.assertFalse(c["no_applecare"]["enabled"])

        c = self.ad("pro_1_initial.html").read_configurator()
        self.assertEqual(c["models"], ["Test Phone X Pro", "Test Phone X Pro Max"])
        self.assertEqual(c["colours"], ["Red", "Grey", "Silver", "Black"])
        self.assertEqual(c["storages"], ["256GB", "512GB", "1TB", "2TB"])
        self.assertEqual(c["other_groups"], [])

    def test_add_to_bag_enabled_only_after_all_choices(self):
        seen = {}
        for f in ("iphone16_1_initial", "iphone16_2_colour", "iphone16_3_no_tradein", "iphone16_4_all_chosen",
                  "pro_1_initial", "pro_2_model", "pro_3_colour", "pro_4_storage", "pro_5_no_tradein",
                  "pro_6_all_chosen"):
            seen[f] = self.ad(f + ".html").button_state()
        enabled = sorted(f for f, s in seen.items() if s.get("enabled"))
        self.assertEqual(enabled, ["iphone16_4_all_chosen", "pro_6_all_chosen"], seen)
        self.assertEqual(seen["iphone16_1_initial"]["text"], "Continue")
        self.assertEqual(seen["pro_3_colour"]["text"], "Continue")          # storage not chosen yet
        self.assertEqual(seen["pro_4_storage"]["text"], "Add to Bag")       # Add to Bag shows, still greyed out
        self.assertEqual(seen["pro_6_all_chosen"]["text"], "Add to Bag")

    def test_choose_variant_on_a_finished_page_reads_title_and_part(self):
        a = self.ad("pro_6_all_chosen.html")
        r = a.choose_variant({"title": "Apple Test Phone X Pro Max (Silver, 512 GB)"})
        self.assertEqual(r.state, OK, r.detail)
        self.assertEqual(r.data["title"], "Test Phone X Pro Max 512GB Silver")
        self.assertEqual(r.data["part_number"], "TEST02HN/A")
        self.assertEqual(r.data["chosen"], {"model": "Test Phone X Pro Max", "colour": "Silver", "storage": "512GB"})

    def test_choose_variant_presses_no_applecare_and_waits_for_add_to_bag(self):
        a = self.ad("iphone16_3_no_tradein.html", ENABLE_ADD_ON_NO_APPLECARE)
        r = a.choose_variant({"model": "Test Phone X", "colour": "white", "storage": "128 GB"})
        self.assertEqual(r.state, OK, r.detail)
        self.assertIn("dimensionColorwhite", a.read_configurator()["checked"])
        self.assertIn("noapplecare", a.read_configurator()["checked"])
        self.assertNotIn("acp", a.read_configurator()["checked"])          # never AppleCare+
        self.assertEqual(r.data["title"], "Test Phone X 128GB White")

    def test_variant_not_offered_is_named_not_guessed(self):
        r = self.ad("pro_6_all_chosen.html").choose_variant({"model": "Test Phone X Pro Max", "colour": "Gold"})
        self.assertEqual(r.state, FAILED)
        self.assertIn("Gold", r.detail); self.assertIn("Silver", r.detail)
        r = self.ad("iphone16_4_all_chosen.html").choose_variant({"model": "Test Phone X", "storage": "256 GB"})
        self.assertEqual(r.state, FAILED); self.assertIn("128GB", r.detail)
        r = self.ad("iphone16_4_all_chosen.html").choose_variant({"model": "Test Phone X Plus"})
        self.assertEqual(r.state, FAILED); self.assertIn("it offers Test Phone X.", r.detail)

    def test_parse_wanted_from_search_title(self):
        self.assertEqual(parse_wanted({"title": "Apple Test Phone X (White, 128 GB)"}),
                         {"model": "Test Phone X", "colour": "White", "storage": "128 GB"})

    # --- Add to Bag outcomes (19 Dec 2026 00:45 dashboard run: 'Retry after a reset page: No configurator radios') --
    @staticmethod
    def press_goes_to(path):
        """Replica of where Apple's Add to Bag press took the browser (the synthetic page carries no scripts)."""
        return ("document.querySelector('button[data-autom=add-to-cart]').addEventListener('click', e => {"
                f" e.preventDefault(); location.href = '{path}'; }}, true);")

    def test_add_to_bag_page_not_found_is_refused_and_not_retried(self):
        # 19 Dec 00:45-01:08, every new profile (app headless/visible, plain Chrome): the add went as a plain GET
        # and Apple answered 'Page Not Found'
        a = self.ad("iphone16_4_all_chosen.html", self.press_goes_to(
            "/after_add_page_not_found.html?product=TEST01HN%2FA&purchaseOption=fullPrice&step=select&atbtoken=x"))
        a.add_wait_s = 5
        a._wanted = {"title": "Apple Test Phone X (White)"}
        r = a.add_to_cart()
        self.assertEqual(r.state, STORE_REFUSED, r.detail)
        self.assertIn("can’t be", r.store_words)
        self.assertIn("Not retried, not worked around", r.detail)
        self.assertFalse(any("choosing again" in m for _, m in a.log.lines))   # never read as a reset any more
        self.assertNotIn("atbtoken=x", r.data["url"])

    def test_add_to_bag_attach_page_then_bag_is_ok(self):
        # normal outcome (18 Dec 23:48, 19 Dec 01:00 and 01:04, older profile): ?product=..&step=attach, 'Review Bag'
        a = self.ad("iphone16_4_all_chosen.html", self.press_goes_to(
            "/iphone16_6_step_attach.html?product=test01hn/a&step=attach"), cart="bag_one_item.html")
        a.add_wait_s = 3
        a._title = "Test Phone X 128GB White"
        r = a.add_to_cart()
        self.assertEqual(r.state, OK, r.detail)
        self.assertEqual(r.data["outcome"], "attach")
        self.assertEqual(r.data["part_number"], "TEST01HN/A")
        self.assertEqual(r.data["title"], "Test Phone X 128GB White")

    # --- bag ------------------------------------------------------------------------------------------------------
    def test_bag_item_and_quantity_read(self):
        r = self.ad(cart="bag_one_item.html").open_cart()
        self.assertEqual(r.state, OK)
        self.assertEqual(len(r.data["lines"]), 1)
        line = r.data["lines"][0]
        self.assertEqual((line["title"], line["quantity"], line["max"], line["open_ended"]),
                         ("Test Phone X 128GB White", 1, 2, False))
        self.assertEqual(r.data["total"], "₹12999.00")
        r = self.ad(cart="bag_empty.html").open_cart()
        self.assertEqual(r.state, OK); self.assertTrue(r.data["empty"])

    def test_max_quantity_read_per_line(self):
        lines = self.ad(cart="bag_two_models.html").open_cart().data["lines"]
        got = {x["title"]: (x["max"], x["open_ended"]) for x in lines}
        self.assertEqual(got, {"Test Phone X Pro Max 512GB Silver": (9, True), "Test Phone X 128GB White": (2, False)})

    def test_quantity_above_the_list_is_refused_without_touching_the_bag(self):
        a = self.ad(cart="bag_one_item.html"); a.open_cart()
        r = a.set_quantity(3)
        self.assertEqual(r.state, STORE_REFUSED)
        self.assertEqual(r.data["max"], 2)
        self.assertIn("Quantity for Test Phone X 128GB White", r.store_words)
        self.assertEqual(a.lines()[0]["quantity"], 1)
        self.assertEqual(a.set_quantity(1).state, OK)

    def test_two_units_are_two_lines_of_one(self):
        a = self.ad(cart="bag_iphone16_two_lines.html"); a.open_cart()
        r = a.set_quantity(2)
        self.assertEqual(r.state, OK, r.detail); self.assertEqual(r.data["lines"], 2)

    def test_apple_limit_message_is_the_store_words(self):
        a = self.ad(cart="bag_iphone16_limit_message.html")
        r = a.open_cart()
        self.assertIn("A maximum of 2 Test Phone can be purchased per customer", r.data["alert"])
        q = a.set_quantity(3)
        self.assertEqual(q.state, STORE_REFUSED)
        self.assertIn("A maximum of 2 Test Phone can be purchased per customer", q.store_words)
        c = a.start_checkout()
        self.assertEqual(c.state, STORE_REFUSED)
        self.assertIn("Please change the quantity of Test Phone", c.store_words)

    def test_clean_cart_keeps_one_line_of_the_wanted_phone(self):
        a = self.ad("bag_promax_three_lines.html", REMOVE_TAKES_LINE_AWAY, cart="bag_promax_three_lines.html")
        r = a.clean_cart("Apple Test Phone X Pro Max (Silver, 512 GB)")
        self.assertEqual(r.state, OK, r.detail)
        self.assertEqual([x["title"] for x in a.lines()], ["Test Phone X Pro Max 512GB Silver"])
        self.assertEqual(sorted(r.data["removed"]), ["Test Phone X 128GB White", "Test Phone X Pro Max 512GB Silver",
                                                     "Test Phone X Pro Max 512GB Silver"])
        # add_to_cart then does not add the kept phone a second time
        a._title = "Test Phone X Pro Max 512GB Silver"
        self.assertTrue(a.add_to_cart().data.get("already_in_bag"))

    # --- checkout wall --------------------------------------------------------------------------------------------
    def test_check_out_then_sign_in_wall_needs_account(self):
        a = self.ad("bag_one_item.html", CHECKOUT_OPENS_SIGN_IN)
        s = a.start_checkout()
        self.assertEqual(s.state, OK, s.detail); self.assertEqual(s.data["page"], "sign_in")
        r = a.sign_in_check()
        self.assertEqual(r.state, NEEDS_ACCOUNT)
        self.assertTrue(r.data["guest_checkout"])
        self.assertIn("Sign in for faster checkout.", r.store_words)
        self.assertIn("Continue as Guest", r.store_words)

    def test_guest_button_is_never_pressed(self):
        a = self.ad("checkout_sign_in.html", "window.guest=0; document.querySelector('[data-autom=guest-checkout-btn]')"
                                              ".addEventListener('click', () => window.guest = 1);")
        a.sign_in_check()
        self.assertEqual(self.d.execute_script("return window.guest"), 0)

    def test_order_options_page_counts_as_checkout(self):
        r = self.ad("checkout_guest_order_options.html").sign_in_check()
        self.assertEqual(r.state, OK)
        self.assertIn("How would you like to get your order?", r.store_words)

    # --- guest checkout (19 Dec 2026 10:17-10:22, owner approved; synthetic pages, made-up details) ------------------
    CONTACT = {"name": "Test Person", "email": "guest@example.invalid", "mobile": "9000000000"}
    ADDRESS = {"house": "1 Test Street, Block T, Test Apartments", "area": "Test Road, Sector 1", "city": "Testpur",
               "state": "Delhi", "pincode": "110001"}

    @staticmethod
    def click_goes_to(autom, path, keep_values=False):
        save = ("sessionStorage.setItem('typed', JSON.stringify(Object.fromEntries([...document.querySelectorAll("
                "'input[data-autom^=form-field-], select[data-autom^=form-field-]')].filter(e => !/addressNotification/.test(e.id))"
                ".map(e => [e.name, e.type === 'checkbox' ? String(e.checked) : e.value]))));"
                if keep_values else "")
        return (f"document.querySelectorAll('[data-autom={autom}]').forEach(b => b.addEventListener('click', e => {{"
                f" e.preventDefault(); {save} location.href = '{path}'; }}, true));")

    def test_guest_order_options_to_shipping_form(self):
        a = self.ad("guest_2_order_options.html", self.click_goes_to("fulfillment-continue-button", "/guest_3_shipping_form.html"))
        a.step_wait_s = 5
        self.assertEqual(a.continue_as_guest({"name": "Test Person"}).state, FAILED)  # email + mobile are required
        r = a.continue_as_guest(self.CONTACT)
        self.assertEqual(r.state, OK, r.detail)
        self.assertEqual(r.store_words, "Where should we send your order?")

    def test_guest_shipping_form_is_typed_and_goes_to_payment(self):
        a = self.ad("guest_3_shipping_form.html", self.click_goes_to("shipping-continue-button", "/guest_4_payment.html", True))
        a.step_wait_s = 5
        a._contact = dict(self.CONTACT)
        self.assertEqual(a._stop_prompt(), "")    # the page's own 'One-Time Password (OTP)' note is no prompt
        r = a.select_address(self.ADDRESS)
        self.assertEqual(r.state, OK, r.detail)
        self.assertEqual(r.data["city_state"], "Testpur West, Delhi")      # the store's list for 110001 has no 'Testpur'
        typed = __import__("json").loads(self.d.execute_script("return sessionStorage.getItem('typed')"))
        self.assertEqual({k: typed[k] for k in ("firstName", "lastName", "street", "street2", "street3", "postalCode",
                                                 "emailAddress", "mobilePhone", "isBusinessAddress")},
                         {"firstName": "Test", "lastName": "Person", "street": "1 Test Street, Block T",
                          "street2": "Test Apartments, Test Road", "street3": "Sector 1", "postalCode": "110001",
                          "emailAddress": "guest@example.invalid", "mobilePhone": "9000000000",
                          "isBusinessAddress": "false"})

    def test_address_packing_keeps_every_word(self):
        from brand_checkout.apple import pack_address_lines
        self.assertEqual(pack_address_lines("1 Test Street, Block T", "Test Road", ""),
                         ("1 Test Street, Block T", "Test Road", ""))
        self.assertEqual(pack_address_lines(self.ADDRESS["house"], self.ADDRESS["area"], ""),
                         ("1 Test Street, Block T", "Test Apartments, Test Road", "Sector 1"))
        self.assertIsNone(pack_address_lines("A" * 40, "", ""))

    def test_payment_methods_are_read_without_pressing(self):
        a = self.ad("guest_4_payment.html")
        r = a.read_payment_methods()
        self.assertEqual(r.state, OK, r.detail)
        self.assertEqual(r.data["methods"], ["Credit or Debit Card", "Net Banking", "UPI", "Credit Card EMI", "Debit EMI"])
        self.assertEqual([m["group"] for m in r.data["method_details"]],
                         ["Pay in full.", "Pay in full.", "Pay in full.", "Pay over time.", "Pay over time."])
        self.assertIn("Visa, Mastercard, AMEX, Diners Club, RuPay", r.data["method_details"][0]["label"])
        self.assertTrue(r.data["gst_option"])
        self.assertEqual([i["name"] for i in r.data["invoice_options"]],
                         ["Consumer Invoice", "Business Invoice"])
        self.assertEqual((r.data["button"], r.data["total"]), ("Review Your Order", "₹12999.00"))
        self.assertFalse(any(m["checked"] for m in a._payment_state()["pay"]))

    def test_select_payment_from_the_snapshot_only(self):
        a = self.ad("guest_4_payment.html", "window.reviewed = 0; document.querySelector('[data-autom=continue-button-review]')"
                                             ".addEventListener('click', () => window.reviewed = 1);")
        r = a.select_payment("upi")
        self.assertEqual(r.state, OK, r.detail)
        self.assertEqual(r.data["code"], "UPI")
        self.assertEqual([m["code"] for m in a._payment_state()["pay"] if m["checked"]], ["UPI"])
        bad = a.select_payment("paypal")
        self.assertEqual(bad.state, FAILED); self.assertIn("Net Banking", bad.detail)
        self.assertEqual(self.d.execute_script("return window.reviewed"), 0)   # choosing never presses 'Review Your Order'

    # --- GST + payment options (19 Dec 2026 11:57-12:00, owner approved; synthetic pages, made-up GSTIN) -------------
    GSTIN = "07AAACT0000A1ZH"

    def test_set_gst_types_gstin_and_reports_apples_state_rule(self):
        a = self.ad("pay_2_gstin_state_message.html")     # Business Invoice chosen, no payment option yet
        self.assertEqual(a.set_gst("07AAACT0000").state, FAILED)          # not a GSTIN: never typed
        r = a.set_gst(self.GSTIN, "Test Company Private Limited")
        self.assertEqual(r.state, OK, r.detail)
        self.assertTrue(r.data["pending_state_check"])
        self.assertIn("Billing address must be in the same state as the GSTIN.", r.store_words)
        self.assertFalse(r.data["company_box"])                           # Apple showed no company-name box
        self.assertEqual(a.gst_state()["value"], self.GSTIN)
        f = a.final_review()                                              # still rejected -> never FINAL_STEP
        self.assertEqual(f.state, STORE_REFUSED); self.assertIn("same state", f.store_words)

    def test_each_payment_option_shows_what_apple_showed(self):
        a = self.ad("pay_3_upi.html")
        upi = a._shown_after_choice("UPI")
        self.assertTrue(upi["upi_note"].startswith("After you place your order, you will be prompted to scan a QR code"))
        self.assertTrue(upi["billing_uses_shipping"])
        self.assertEqual(upi["featured_banks"], [])
        nb = self.ad("pay_4_netbanking.html")._shown_after_choice("NET_BANKING")
        self.assertEqual(nb["net_banking_note"], "Select a featured bank or choose from Additional Banks.")
        self.assertEqual(nb["featured_banks"], ["State Bank of India", "HDFC Bank - Retail", "ICICI Bank", "Axis Bank"])
        self.assertEqual(len(nb["additional_banks"]), 63)
        self.assertIn("Test Bank 63", nb["additional_banks"])

    def test_card_form_finds_the_boxes_without_typing(self):
        a = self.ad("pay_5_card.html")
        c = a.card_form()
        self.assertTrue(c["found"])
        self.assertEqual((c["number"]["data_autom"], c["number"]["autocomplete"], c["number"]["maxlength"]),
                         ("card-number-input", "cc-number", "23"))
        self.assertEqual((c["expiry"]["data_autom"], c["expiry"]["autocomplete"]), ("expiration-input", "cc-exp"))
        self.assertEqual((c["cvv"]["data_autom"], c["cvv"]["autocomplete"], c["cvv"]["maxlength"]),
                         ("security-code-input", "cc-csc", "4"))
        self.assertTrue(c["number"]["id"].endswith("creditCard.cardInputs.cardInput-0.cardNumber"))
        self.assertIsNone(c["name"]); self.assertEqual(c["iframes"], []); self.assertEqual(c["save_card_text"], "")
        self.assertTrue(all(c[k]["empty"] for k in ("number", "expiry", "cvv")))

    def test_select_payment_cards_chooses_and_types_nothing(self):
        # the card boxes exist only once Apple draws them for the card choice: the card page (choice already made)
        a = self.ad("pay_5_card.html", "window.reviewed = 0; document.querySelector('[data-autom=continue-button-review]')"
                                       ".addEventListener('click', () => window.reviewed = 1);")
        r = a.select_payment("cards")
        self.assertEqual(r.state, OK, r.detail)
        self.assertEqual(r.data["code"], "CREDIT"); self.assertEqual(r.data["button"], "Review Your Order")
        self.assertTrue(r.data["shown"]["card_form"]["found"]); self.assertIn("nothing typed", r.detail)
        self.assertEqual(self.d.execute_script("return [...document.querySelectorAll('input[data-autom=card-number-input],"
                                               "input[data-autom=expiration-input],input[data-autom=security-code-input]')]"
                                               ".map(e => e.value).join('')"), "")
        f = a.final_review()
        self.assertEqual((f.state, f.data["payment_chosen"], f.data["invoice"], f.data["gstin"], f.data["button"]),
                         (FINAL_STEP, "Credit or Debit Card", "Business Invoice", self.GSTIN, "Review Your Order"))
        self.assertEqual(self.d.execute_script("return window.reviewed"), 0)

    def test_cash_on_delivery_is_refused_in_apples_words(self):
        r = self.ad("guest_4_payment.html").select_payment("COD")
        self.assertEqual(r.state, STORE_REFUSED)
        self.assertIn("no Cash on Delivery", r.detail)
        self.assertEqual(r.data["methods"], ["Credit or Debit Card", "Net Banking", "UPI", "Credit Card EMI", "Debit EMI"])

    # --- 'Review Your Order' -> GSTIN check -> review page (19 Dec 2026 13:1x-13:2x, owner approved) ----------------
    NAME = "Test Company Private Limited"          # the synthetic pages' registered business name
    DIALOG_SPY = ("window.pressed = []; document.getElementById('checkout.billing.invoiceOverlay.continueWithSelectedInvoice')"
                  ".addEventListener('click', () => window.pressed.push('use these details'));"
                  "[...document.querySelectorAll('button')].filter(b => (b.innerText || '').trim() === 'Go back and update my GSTIN')"
                  ".forEach(b => b.addEventListener('click', () => window.pressed.push('go back')));")
    ORDER_SPY = ("window.ordered = 0; document.querySelectorAll('[data-autom=continue-button-placeOrder]')"
                 ".forEach(b => b.addEventListener('click', () => window.ordered = 1, true));")

    def review_adapter(self, page, replica="", **state):
        a = self.ad(page, replica)
        a.step_wait_s = 3
        a._title, a._bag_total, a._ship_pin = "Test Phone X 128GB White", "₹12999.00", "110001"
        for k, v in state.items():
            setattr(a, k, v)
        return a

    def test_gstin_dialog_is_read(self):
        dlg = self.ad("review_1_gstin_verify_dialog.html")._gst_dialog()
        self.assertEqual((dlg["heading"], dlg["gstin"], dlg["business_name"]),
                         ("Please verify your GSTIN details.", self.GSTIN, self.NAME))
        self.assertEqual((dlg["ok_text"], dlg["back_text"]), ("Use these details for my invoice", "Go back and update my GSTIN"))

    def test_gstin_dialog_confirmed_only_when_gstin_and_name_match(self):
        a = self.ad("review_1_gstin_verify_dialog.html", self.DIALOG_SPY)
        a._gstin, a._gst_name = self.GSTIN, "TEST COMPANY PVT. LTD."      # case / punctuation / Pvt Ltd do not matter
        self.assertIsNone(a._handle_gst_dialog("final_review", a._gst_dialog()))
        self.assertEqual(self.d.execute_script("return window.pressed"), ["use these details"])

    def test_gstin_dialog_name_from_the_app_registry(self):
        from unittest import mock
        a = self.ad("review_1_gstin_verify_dialog.html", self.DIALOG_SPY)
        a._gstin, a._gst_name = self.GSTIN, ""
        with mock.patch("accounts.gst_registry", return_value={self.GSTIN: self.NAME.upper()}):
            self.assertIsNone(a._handle_gst_dialog("final_review", a._gst_dialog()))
        self.assertEqual(self.d.execute_script("return window.pressed"), ["use these details"])

    def test_gstin_dialog_mismatch_goes_back_and_is_refused(self):
        for gstin, name in ((self.GSTIN, "Other Traders Private Limited"), ("07BBBBB1111B1Z5", self.NAME), (self.GSTIN, "")):
            a = self.ad("review_1_gstin_verify_dialog.html", self.DIALOG_SPY)
            a._gstin, a._gst_name = gstin, name
            from unittest import mock
            with mock.patch("accounts.gst_registry", return_value={}):
                r = a._handle_gst_dialog("final_review", a._gst_dialog())
            self.assertEqual(r.state, STORE_REFUSED, (gstin, name))
            self.assertIn(self.NAME, r.store_words)
            self.assertEqual(r.data["gst_dialog"]["business_name"], self.NAME)
            self.assertEqual(self.d.execute_script("return window.pressed"), ["go back"])

    def test_review_page_is_read(self):
        info = self.ad("review_2_upi_gst.html").read_review()
        self.assertEqual(info["heading"], "Ready to place your order? Let’s make sure everything’s right.")
        self.assertEqual(info["items"], [{"title": "Test Phone X 128GB White", "quantity": 1, "price": "₹12999.00"}])
        self.assertEqual((info["total"], info["delivery"], info["pay_with"], info["gstin"], info["business_name"]),
                         ("₹12999.00", "Delivers Tomorrow Standard Delivery", "UPI", self.GSTIN, self.NAME))
        self.assertIn("110001", info["ship_to"])
        self.assertEqual(info["button"], "Continue to UPI Payment")
        self.assertFalse(info["terms_checked"])
        self.assertIn("Terms and Conditions", info["terms_label"])

    def test_review_page_ticks_only_terms_and_never_orders(self):
        extra = ("const t = document.querySelector('input[data-autom$=termsCheckbox], input[id$=termsCheckbox]').closest('div');"
                 "t.insertAdjacentHTML('afterend', '<input type=checkbox id=savecard checked><label for=savecard>Save this card "
                 "for future purchases</label><input type=checkbox id=news><label for=news>Send me Apple news, offers and "
                 "marketing</label><input type=checkbox id=other><label for=other>Gift message</label>');")
        a = self.review_adapter("review_2_upi_gst.html", self.ORDER_SPY + extra, _gstin=self.GSTIN, _gst_name=self.NAME,
                                _pay_name="UPI")
        r = a.final_review()
        self.assertEqual(r.state, FINAL_STEP, r.detail)
        self.assertEqual((r.data["button"], r.data["total"], r.data["payment_chosen"]), ("Continue to UPI Payment", "₹12999.00", "UPI"))
        boxes = {b["id"].split(".")[-1]: b["checked"] for b in a.read_review()["boxes"]}
        self.assertEqual(boxes, {"termsCheckbox": True, "savecard": False, "news": False, "other": False})
        self.assertEqual(r.data["boxes"]["unticked"], ["Save this card for future purchases"])
        self.assertEqual(r.data["boxes"]["left_alone"], [{"label": "Gift message", "checked": False}])
        self.assertEqual(self.d.execute_script("return window.ordered"), 0)
        with self.assertRaises(RuntimeError):   # the order button itself can never be pressed by this adapter
            a._press(self.d.find_element("css selector", "[data-autom=continue-button-placeOrder]"))
        self.assertEqual(self.d.execute_script("return window.ordered"), 0)

    def test_review_mismatch_is_refused_and_nothing_ticked(self):
        for state in ({"_qty": 2}, {"_gst_name": "Other Traders Private Limited"}, {"_bag_total": "₹14499.00"},
                      {"_pay_name": "Net Banking"}, {"_title": "Test Phone X 128GB Black"}, {"_gstin": ""}):
            base = {"_gstin": self.GSTIN, "_gst_name": self.NAME, "_pay_name": "UPI"}
            base.update(state)
            a = self.review_adapter("review_2_upi_gst.html", self.ORDER_SPY, **base)
            r = a.final_review()
            self.assertEqual(r.state, STORE_REFUSED, state)
            self.assertTrue(r.data["mismatches"], state)
            self.assertFalse(a.read_review()["terms_checked"], state)
            self.assertEqual(self.d.execute_script("return window.ordered"), 0)

    def test_review_netbanking_final_button(self):
        a = self.review_adapter("review_3_netbanking_sbi.html", self.ORDER_SPY, _pay_name="Net Banking",
                                _bank="State Bank of India")
        r = a.final_review()
        self.assertEqual(r.state, FINAL_STEP, r.detail)
        self.assertEqual((r.data["button"], r.data["payment_chosen"]),
                         ("Continue to Net Banking Payment", "Net Banking – State Bank of India"))
        self.assertTrue(a.read_review()["terms_checked"])
        self.assertEqual(self.d.execute_script("return window.ordered"), 0)

    def test_payment_step_to_review_page_on_replicas(self):
        # UPI chosen + Business Invoice on the payment step; 'Review Your Order' opens the GSTIN window (replica), whose
        # 'Use these details for my invoice' opens the review page (replica) - the order button is never pressed
        go = ("document.querySelector('[data-autom=continue-button-review]').addEventListener('click', e => {"
              " e.preventDefault(); location.href = '/review_1_gstin_verify_dialog.html'; }, true);")
        a = self.review_adapter("pay_3_upi.html", go, _gstin=self.GSTIN, _gst_name=self.NAME, _pay_name="UPI")
        real_wait = a._wait

        def wait_and_follow(cond, timeout=None, every=0.3):  # replica of Apple moving on after the confirmation
            if self.d.execute_script("return location.pathname").endswith("review_1_gstin_verify_dialog.html"):
                self.d.execute_script("const b = document.getElementById('checkout.billing.invoiceOverlay.continueWithSelectedInvoice');"
                                      "if (b && !b.__spy) { b.__spy = 1; b.addEventListener('click', () => location.href = '/review_2_upi_gst.html'); }")
            return real_wait(cond, timeout, every)
        a._wait = wait_and_follow
        r = a.final_review()
        self.assertEqual(r.state, FINAL_STEP, r.detail)
        self.assertEqual(r.data["gst_dialog"]["business_name"], self.NAME)
        self.assertEqual(r.data["button"], "Continue to UPI Payment")
        self.assertTrue(a.read_review()["terms_checked"])

    def test_card_payment_stops_on_the_payment_step(self):
        a = self.review_adapter("pay_5_card.html", "window.reviewed = 0; document.querySelector('[data-autom=continue-button-review]')"
                                                   ".addEventListener('click', () => window.reviewed = 1);")
        r = a.final_review()
        self.assertEqual((r.state, r.data["page"], r.data["button"]), (FINAL_STEP, "payment", "Review Your Order"))
        self.assertEqual(self.d.execute_script("return window.reviewed"), 0)   # a card needs details: not pressed

    def test_checkout_steps_off_their_page_do_nothing(self):
        a = self.ad("bag_one_item.html")
        a.step_wait_s = 1
        self.assertEqual(a.select_address(self.ADDRESS).state, UNSUPPORTED)   # signed-in address list: not seen yet
        for r in (a.set_gst(self.GSTIN), a.select_payment("card"), a.final_review(), a.read_payment_methods()):
            self.assertEqual(r.state, PAGE_CHANGED, r.detail)


if __name__ == "__main__":
    unittest.main()
