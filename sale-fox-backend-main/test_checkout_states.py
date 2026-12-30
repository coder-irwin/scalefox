"""18 Dec 2026 (UI-change resilience phase 1): the new page states, the 'next safe move' table, the per-page press
allow-list and the scoped pop-up rules. Pure tests (no browser): page texts are SYNTHETIC (made-up names, addresses,
products and amounts) and keep only the functional words the page model matches; the incident each one stands for is
named on each line."""
import sys, unittest
from pathlib import Path
from unittest import mock
sys.path.insert(0, str(Path(__file__).resolve().parent)); sys.path.insert(0, str(Path(__file__).resolve().parent / "automation"))
import tests_support  # noqa: F401,E402
import page_model, heal, checkout_states as cs  # noqa: E402


def snap(url, text="", dialogs=(), buttons=(), skeleton=0, unticked=(), inputs=()):
    return {"url": url, "text": text, "dialogs": list(dialogs), "buttons": list(buttons), "skeleton": skeleton,
            "unticked": list(unticked), "inputs": list(inputs), "title": ""}


# synthetic page words (functional phrases kept, everything else made up)
AMZ_LIMIT = ("Secure checkout\nMake updates to your items\nThere was a problem with some of the items in your order:\n"
             "Test Phone X 128GB\n1\nTest Person 1 Test...\nYou've reached the purchase limit for this item. The "
             "quantity was changed to the maximum allowable.\nRemove item\n"
             "Ship items to one address\nContinue\nOrder Total: ₹25,998.00\nSelect a delivery address")       # 123500_..._p1_s
AMZ_ADDON = ("Secure checkout\nMake updates to your items\nThere was a problem with some of the items in your order:\n"
             "Quantity: 1\n₹199.00 Test add-on\n₹199.00 Test add-on\n"
             "Continue\nOrder Total: ₹13,397.00")                                                             # 1243_amz_p8_s
AMZ_DEAD = ("Looking for something?\nThe Web address you entered is not a functioning page on our site.\n"
            "Home")                                                    # 124108_..._p7
PRIME = ("Prime Shopping Edition at ₹1 for 3 months No Thanks Join Prime Shopping Edition After 3 months, you will be "
         "auto-charged ₹100/year.")                                                                             # 123846_..._p5
FK_REFUSAL = ("Some of the item(s) you are trying to checkout are either out of stock or not deliverable to your address. "
              "Please try again Retry payment")                                                      # 1226_flipkart_screen
FK_PENDING = "Complete Payment\nThe transaction is currently pending\nCredit / Debit / ATM Card\nCard Number\nPay ₹14,499"  # 1230
FK_BALANCE = ("Complete Payment\nYou have insufficient balance to complete this payment. Please try a different payment "
              "method.\nUPI\nScan QR and Pay\nAMOUNT\n₹12,999")                                                 # 1233_fk_after_otp
JM_EMPTY = "Cart\nTest Gadget @ ₹299\nYour cart is empty!\nContinue Shopping"  # 134445
CHOOSER = ("Select a delivery address Use my current location Delivery addresses (3) Test Person, 1 Test Street, "
           "Testpur 110001 Deliver to this address")                                                  # 13:19 regression
AMZ_FINAL = ("Delivering to Test Person\nPaying with card 0000\nImportant message\nOne-time password required at time "
             "of delivery\nPay with debit card **0000\nOrder Total: ₹12,999.00")                              # 1326_amz_final_s


class NewPageStates(unittest.TestCase):
    def page(self, store, s):
        return page_model.classify(store, s)

    def test_amazon_itemselect_by_address_and_words(self):
        r = self.page("Amazon", snap("https://www.amazon.in/checkout/p/p-000-0001/itemselect?pipelineType=test", AMZ_LIMIT))
        self.assertEqual(r["page"], "amazon_itemselect"); self.assertGreaterEqual(r["confidence"], 0.9)
        self.assertEqual(self.page("Amazon", snap("https://www.amazon.in/checkout/p/p-1/x", AMZ_ADDON))["page"], "amazon_itemselect")

    def test_amazon_dead_page(self):
        self.assertEqual(self.page("Amazon", snap("https://www.amazon.in/checkout/p/p-1/billing", AMZ_DEAD))["page"], "amazon_dead_page")

    def test_amazon_prime_upsell_overlay(self):
        r = self.page("Amazon", snap("https://www.amazon.in/checkout/p/p-1/spc", "Delivering to Test Person Order Total", dialogs=[PRIME]))
        self.assertEqual(r["page"], "amazon_prime_upsell")
        # a 'Prime' word on the page (the badge, 'FREE Prime delivery') is not the sheet
        self.assertEqual(self.page("Amazon", snap("https://www.amazon.in/checkout/p/p-1/spc", "prime Place your order Order Total"))["page"], "order_summary")

    def test_flipkart_refusal_at_pay(self):
        r = self.page("Flipkart", snap("https://www.flipkart.com/payments?token=x", "Credit / Debit / ATM Card", dialogs=[FK_REFUSAL]))
        self.assertEqual(r["page"], "flipkart_pay_refusal")
        self.assertIn("out of stock or not deliverable to your address", r["store_words"])

    def test_flipkart_payment_retry_after_bank(self):
        for text, said in ((FK_PENDING, "The transaction is currently pending"),
                           (FK_BALANCE, "You have insufficient balance to complete this payment.")):
            r = self.page("Flipkart", snap("https://pay.flipkart.com/payments?isRevampedDesktopView=true&token=PN", text))
            self.assertEqual(r["page"], "flipkart_payment_retry"); self.assertEqual(r["store_words"], said)
        # the normal payment page (before Pay) is still 'payment'
        self.assertEqual(self.page("Flipkart", snap("https://www.flipkart.com/payments?x", "Complete Payment Credit / Debit / ATM Card Net Banking"))["page"], "payment")

    def test_jiomart_grey_and_empty_cart(self):
        grey = snap("https://www.jiomart.com/checkout/cart", "Work 1 Test Street Search", skeleton=24)
        self.assertEqual(self.page("JioMart", grey)["page"], "jiomart_cart_loading")
        drawn = snap("https://www.jiomart.com/checkout/cart", "Test Phone X Proceed to checkout", buttons=["Proceed to checkout"], skeleton=3)
        self.assertEqual(self.page("JioMart", drawn)["page"], "cart")  # shimmer in a recommendation strip is not 'grey'
        self.assertEqual(self.page("JioMart", snap("https://www.jiomart.com/cart/bag", JM_EMPTY))["page"], "jiomart_cart_empty")

    def test_store_scoped(self):
        # Amazon's words on another store's page are not Amazon's states
        self.assertNotEqual(self.page("Flipkart", snap("https://www.flipkart.com/x", AMZ_DEAD))["page"], "amazon_dead_page")
        self.assertNotEqual(self.page("Amazon", snap("https://www.amazon.in/gp/cart/view.html", JM_EMPTY))["page"], "jiomart_cart_empty")

    def test_existing_final_and_bank_pages_still_named(self):
        self.assertEqual(self.page("Amazon", snap("https://www.amazon.in/checkout/p/p-1/spc", AMZ_FINAL))["page"], "order_summary")
        self.assertEqual(self.page("Flipkart", snap("https://acs.testbank.example/acs", "Enter the One Time Password (OTP)",
                                                    inputs=["password:otp"]))["page"], "bank_otp")

    def test_new_amazon_checkout_subpage_is_named_in_reason(self):
        r = self.page("Amazon", snap("https://www.amazon.in/checkout/p/p-1/newstep", "hello"))
        self.assertEqual(r["page"], "unknown"); self.assertIn("newstep", r["reason"])

    def test_every_page_name_is_listed(self):
        for name in ("amazon_itemselect", "amazon_dead_page", "amazon_prime_upsell", "flipkart_pay_refusal",
                     "flipkart_payment_retry", "jiomart_cart_loading", "jiomart_cart_empty", "jiomart_cart_out_of_stock"):
            self.assertIn(name, page_model.PAGES)
            self.assertIn(name, heal.SAFE_PRESSES)


class DecisionTable(unittest.TestCase):
    def d(self, store, goal, page, **extra):
        return cs.decide(store, goal, {"page": page, **extra})

    def test_handlers(self):
        self.assertEqual(self.d("Amazon", "reach_payment", "amazon_itemselect"), "amazon_itemselect")
        self.assertEqual(self.d("Amazon", "reach_final", "amazon_dead_page"), "reopen_checkout_once")
        self.assertEqual(self.d("Amazon", "reach_payment", "amazon_prime_upsell"), "decline_upsell")
        self.assertEqual(self.d("Amazon", "reach_final", "save_card_sheet"), "decline_save_card")
        self.assertEqual(self.d("JioMart", "reach_checkout", "jiomart_cart_loading"), "wait")

    def test_reports_carry_the_store_words(self):
        m = self.d("Flipkart", "after_pay", "flipkart_pay_refusal", store_words="Some of the item(s) ... not deliverable to your address.")
        self.assertTrue(m.startswith("report:Flipkart refused the order at payment")); self.assertIn("not deliverable", m)
        m = self.d("Flipkart", "after_pay", "flipkart_payment_retry", store_words="You have insufficient balance to complete this payment.")
        self.assertIn("Payment not completed", m); self.assertIn("insufficient balance", m)
        m = self.d("JioMart", "reach_checkout", "jiomart_cart_empty")
        self.assertIn("JioMart emptied the cart after 'Proceed to checkout'", m)
        self.assertIn("item is not in the cart", self.d("JioMart", "fill_cart", "jiomart_cart_empty"))

    def test_after_pay_only_reads(self):
        for page in ("amazon_itemselect", "amazon_dead_page", "amazon_prime_upsell", "save_card_sheet", "jiomart_cart_loading"):
            self.assertEqual(self.d("Amazon", "after_pay", page), "none", page)

    def test_paid_goal_and_unknown_pages_do_nothing(self):
        self.assertEqual(self.d("Amazon", "reach_final", "paid"), "none")
        self.assertEqual(self.d("Amazon", "reach_payment", "payment"), "none")
        self.assertEqual(self.d("Flipkart", "reach_payment", "unknown"), "none")
        self.assertEqual(self.d("Flipkart", "after_pay", "bank_otp"), "none")

    def test_unknown_tick_next_to_pay_stops(self):
        info = dict(final_button="Pay with debit card **0000", unticked=["Important message"])
        self.assertEqual(self.d("Amazon", "reach_final", "order_summary", **info), "stop_unsafe")
        # boxes the app knows to leave unticked (save card: owner rule) are not 'unknown'
        self.assertEqual(self.d("Flipkart", "reach_final", "payment", final_button="Pay ₹12,999",
                                unticked=["Save this card for faster payments"]), "none")
        self.assertEqual(self.d("Amazon", "reach_final", "order_summary", unticked=["Important message"]), "none")  # no Pay seen

    def test_loop_guard(self):
        self.assertEqual(self.d("Amazon", "reach_payment", "amazon_itemselect"), "amazon_itemselect")
        again = cs.decide("Amazon", "reach_payment", {"page": "amazon_itemselect"}, {"amazon_itemselect": 1})
        self.assertTrue(again.startswith("report:Amazon still shows 'Make updates to your items'"))
        again = cs.decide("Amazon", "reach_final", {"page": "amazon_dead_page"}, {"amazon_dead_page": 1})
        self.assertIn("again after the checkout was reopened once", again)
        self.assertEqual(cs.decide("Amazon", "reach_final", {"page": "amazon_prime_upsell"}, {"amazon_prime_upsell": 1}), "decline_upsell")

    def test_reports_are_read_by_bulk(self):
        import bulk_fill
        self.assertEqual(bulk_fill.named_item_limit(heal.amazon_itemselect_message(
            "You've reached the purchase limit for this item. The quantity was changed to the maximum allowable.", "1"), 2), 1)
        self.assertTrue(bulk_fill.UNAVAILABLE.search(self.d("Flipkart", "after_pay", "flipkart_pay_refusal", store_words="x")))
        self.assertTrue(bulk_fill.STORE_NOT_ANSWERING.search(cs.decide("JioMart", "reach_checkout", {"page": "jiomart_cart_loading"},
                                                                       {"jiomart_cart_loading": 1})))
        self.assertTrue(bulk_fill.SIGNED_OUT.search(self.d("Croma", "reach_payment", "login")))
        self.assertTrue(bulk_fill.INSUFFICIENT_BALANCE.search(self.d("Flipkart", "after_pay", "flipkart_payment_retry",
                                                                     store_words="You have insufficient balance to complete this payment.")))


class BeforeGivingUp(unittest.TestCase):
    def test_report_raises_and_none_returns_false(self):
        eng = mock.MagicMock()
        with mock.patch.object(page_model, "where_am_i", return_value={"page": "flipkart_pay_refusal", "reason": "x",
                                                                       "store_words": "not deliverable to your address."}):
            with self.assertRaises(RuntimeError) as cm:
                cs.before_giving_up(mock.MagicMock(), eng, "Flipkart", "after_pay")
        self.assertIn("Nothing was paid", str(cm.exception))
        with mock.patch.object(page_model, "where_am_i", return_value={"page": "unknown", "reason": "New"}):
            self.assertFalse(cs.before_giving_up(mock.MagicMock(), eng, "Flipkart", "reach_payment"))

    def test_handler_runs_once_per_run(self):
        eng = mock.MagicMock(spec=["log", "raise_if_cancelled"])
        calls = []
        with mock.patch.object(page_model, "where_am_i", return_value={"page": "amazon_itemselect", "reason": "x"}), \
             mock.patch.dict(cs.HANDLERS, {"amazon_itemselect": lambda *a: calls.append(1) or True}):
            self.assertTrue(cs.before_giving_up(mock.MagicMock(), eng, "Amazon", "reach_payment"))
            with self.assertRaises(RuntimeError):
                cs.before_giving_up(mock.MagicMock(), eng, "Amazon", "reach_payment")
        self.assertEqual(calls, [1])

    def test_a_broken_snapshot_never_makes_it_worse(self):
        with mock.patch.object(page_model, "where_am_i", side_effect=Exception("gone")):
            self.assertFalse(cs.before_giving_up(mock.MagicMock(), None, "Amazon", "reach_final"))


class SafetyAllowList(unittest.TestCase):
    def test_money_consent_save_never(self):
        for state in heal.SAFE_PRESSES:
            for label in ("Pay ₹14,499", "Pay with debit card **0000", "Place your order", "Join Prime Shopping Edition",
                          "Save card & continue", "Save", "I agree", "Agree & continue", "Subscribe", "Retry payment",
                          "Accept", "Allow", "Buy Now", "Confirm"):
                self.assertFalse(heal.may_press(state, label)[0], (state, label))

    def test_exact_listed_labels_only(self):
        self.assertTrue(heal.may_press("amazon_itemselect", "Continue")[0])
        self.assertTrue(heal.may_press("amazon_prime_upsell", " No Thanks ")[0])
        self.assertTrue(heal.may_press("save_card_sheet", "Continue without saving")[0])
        self.assertFalse(heal.may_press("amazon_itemselect", "Continue to payment")[0])   # not exact
        self.assertFalse(heal.may_press("amazon_itemselect", "Remove item")[0])           # not listed
        self.assertFalse(heal.may_press("flipkart_pay_refusal", "Retry payment")[0])
        self.assertFalse(heal.may_press("jiomart_cart_empty", "Continue Shopping")[0])
        self.assertFalse(heal.may_press("some_new_page", "Continue")[0])                  # unlisted page: nothing

    def test_press_allowed_never_presses_an_unlisted_candidate(self):
        el = mock.MagicMock()
        with mock.patch.object(heal, "find", return_value=[{"el": el, "text": "join prime shopping edition"}]), \
             mock.patch.object(heal, "_click_methods", side_effect=AssertionError("must not press")):
            r = heal.press_allowed(mock.MagicMock(), None, "amazon_prime_upsell")
        self.assertFalse(r["ok"]); self.assertTrue(r["refused"])
        r = heal.press_allowed(mock.MagicMock(), None, "flipkart_pay_refusal")
        self.assertFalse(r["ok"])


class ScopedPopups(unittest.TestCase):
    def test_1319_address_chooser_is_never_a_popup(self):
        for store in ("Amazon", "amazon", "Flipkart", "JioMart", ""):
            kind, why = heal.overlay_kind(store, CHOOSER)
            self.assertEqual(kind, "", store); self.assertTrue(why)
        # JioMart / Flipkart address panels with a location button
        self.assertEqual(heal.overlay_kind("JioMart", "Select delivery location Use my current location Saved addresses")[0], "")
        self.assertEqual(heal.overlay_kind("Flipkart", "Use my current location Deliver here")[0], "")

    def test_location_rule_still_works_where_allowed(self):
        self.assertEqual(heal.overlay_kind("Flipkart", "Detect my current location for faster delivery Not now")[0], "location")
        self.assertEqual(heal.overlay_kind("Amazon", "Detect my current location for faster delivery Not now")[0], "")

    def test_payment_selector_is_never_a_popup(self):
        page = "Cookies help us. Credit / Debit / ATM Card Net Banking Cash on Delivery UPI"
        self.assertEqual(heal.overlay_kind("Flipkart", page)[0], "")
        self.assertEqual(heal.overlay_kind("Flipkart", "We use cookies. Reject all")[0], "cookies")

    def test_prime_and_need_anything_else_are_amazon_only(self):
        self.assertEqual(heal.overlay_kind("Amazon", PRIME)[0], "prime offer")
        self.assertEqual(heal.overlay_kind("", PRIME)[0], "prime offer")  # caller did not name the store: old behaviour
        self.assertEqual(heal.overlay_kind("Flipkart", "Join Prime for free delivery")[0], "")
        self.assertEqual(heal.overlay_kind("Croma", "Need anything else? Continue")[0], "")

    def test_save_card_sheet_still_closes(self):
        self.assertEqual(heal.overlay_kind("Amazon", "Your card is not saved yet Save your card as per RBI guidelines "
                                                      "Continue without saving")[0], "save card")
        self.assertEqual(heal.overlay_kind("Flipkart", "Secure your card Maybe later")[0], "save card")


if __name__ == "__main__":
    unittest.main()
