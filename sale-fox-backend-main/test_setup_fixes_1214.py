"""Fixes from the 14 Dec 2026 account-setup session."""
import json
import os
import sys
import tempfile
import unittest
from unittest.mock import patch
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent / "automation"))
import account_setup  # noqa: E402
import chrome_session  # noqa: E402
import otp_mailbox  # noqa: E402


class MidLoginTests(unittest.TestCase):
    def test_otp_and_verification_pages_count_as_signing_in(self):
        self.assertTrue(account_setup.mid_login("amazon", "https://www.amazon.in/ax/claim?arb=1", "Enter OTP", False))
        self.assertTrue(account_setup.mid_login("amazon", "https://www.amazon.in/ap/signin", "", False))
        self.assertTrue(account_setup.mid_login("jiomart", "https://www.jiomart.com/auth/login", "", False))
        self.assertTrue(account_setup.mid_login("croma", "https://www.croma.com/", "Please enter the verification code", False))
        self.assertTrue(account_setup.mid_login("reliance", "https://www.reliancedigital.in/", "", True))

    def test_home_page_is_not_mid_login(self):
        self.assertFalse(account_setup.mid_login("jiomart", "https://www.jiomart.com/", "Groceries Electronics", False))

    def test_store_login_errors_are_quoted(self):
        self.assertIn("OTP entered is incorrect", account_setup.login_error("Login\nOTP entered is incorrect. Please enter the correct OTP\n"))
        self.assertIn("too many OTPs", account_setup.login_error("Enter OTP\nYou have requested too many OTPs today. Please try again later.\n"))
        self.assertEqual(account_setup.login_error("Your Orders\nHello, Dynamic"), "")


class WindowPositionTests(unittest.TestCase):
    def test_second_monitor_position_used_only_when_attached(self):
        with mock.patch.object(chrome_session, "display_count", return_value=2):
            self.assertEqual(chrome_session.onscreen_position("-2520,-244"), "-2520,-244")
        with mock.patch.object(chrome_session, "display_count", return_value=1):
            self.assertEqual(chrome_session.onscreen_position("-2520,-244"), chrome_session.MAIN_SCREEN_POSITION)
            self.assertEqual(chrome_session.onscreen_position("100,50"), "100,50")


class MailboxTests(unittest.TestCase):
    def test_single_digit_dates_parse(self):
        self.assertTrue(otp_mailbox.DATE_RE.match("5/12/2026 10:04 AM"))
        self.assertTrue(otp_mailbox.DATE_RE.match("05/12/2026 9:04 PM"))
        self.assertTrue(otp_mailbox.DATE_RE.match("9:04 PM"))

    def test_ports_unique_and_stable(self):
        with tempfile.TemporaryDirectory() as d:
            with mock.patch.object(otp_mailbox, "PORTS_FILE", Path(d) / "ports.json"):
                ids = ["user07@rediffmail.com", "user04@rediffmail.com", "user08@rediffmail.com", "user06@rediffmail.com"]
                ports = [otp_mailbox.port(i) for i in ids]
                self.assertEqual(len(set(ports)), len(ids))  # these pairs collided with the old hash
                self.assertTrue(all(p >= otp_mailbox.MAILBOX_BASE_PORT for p in ports))
                self.assertEqual(otp_mailbox.port(" USER04@rediffmail.com "), ports[1])  # stable, case-insensitive
                self.assertEqual(json.loads((Path(d) / "ports.json").read_text())["user04@rediffmail.com"], ports[1])


class AddressSummaryTests(unittest.TestCase):
    """Real page texts read on 14 Dec 2026 (shortened)."""
    AMAZON = ("Your Addresses\nAdd address\nDefault:\nSample Studios Entertainment\nAb-283/26,27,28 gali no. 1 , first wali gali\n"
              "NEW DELHI, DELHI 110002\nIndia\nPhone number: 9000000004\nEdit\nSample Studios Entertainment\n"
              "Opposite metro pillar no654\nNEW DELHI, DELHI 110059\nIndia\nPhone number: 9000000004\nSet as Default")
    JIOMART = "Delivery Address\n2 saved addresses\nJioMart Wallet\n₹0.00\nPAN Card Information"
    CROMA_NO_DEFAULT = ("My Addresses\nADD NEW ADDRESS\nHOME\nDUMMY SAMPLEWAL\n+91 9000000008\n"
                        "Ab-123/456 Gali Number 8 First Wali Gali Sample Garden, Delhi, Delhi - 110002\nSet as default")

    def test_amazon_two_addresses_with_default(self):
        a = account_setup.address_summary("amazon", self.AMAZON)
        self.assertEqual(a["count"], 2); self.assertTrue(a["default"]); self.assertIn("110002", a["first"])

    def test_jiomart_count_from_text(self):
        real = "Location\nMUMBAI, MAHARASHTRA, 400001, INDIA\nSearch\n" + self.JIOMART  # header location is not an address
        a = account_setup.address_summary("jiomart", real)
        self.assertEqual(a["count"], 2); self.assertIsNone(a["default"]); self.assertEqual(a["first"], "")

    def test_croma_header_location_ignored(self):
        a = account_setup.address_summary("croma", "Menu\nMumbai,\n400049\n" + self.CROMA_NO_DEFAULT)
        self.assertEqual(a["count"], 1); self.assertIn("110002", a["first"])

    def test_croma_set_as_default_link_is_not_a_default(self):
        a = account_setup.address_summary("croma", self.CROMA_NO_DEFAULT)
        self.assertEqual(a["count"], 1)
        self.assertFalse(a["default"])  # only a "Set as default" button: Croma 7 really has no default (14 Dec)
        self.assertNotIn("+91", a["first"])


class BulkPreflightTests(unittest.TestCase):
    def _check(self, rehearsal, states):
        import unified_automation as ua
        with mock.patch("store_rules.check_plan", return_value={"errors": [], "warnings": []}), \
                mock.patch.object(account_setup, "signin_state", side_effect=lambda s, a: states.get(a, {})):
            return ua._bulk_rule_check("amazon", {"payment_method": "upi", "rehearsal": rehearsal}, 2, 1, [3, 4])

    def test_signed_out_profile_refused_for_real_run(self):
        out = self._check(False, {3: {"signed_in": True, "checked_at": "x"}, 4: {"signed_in": False, "checked_at": "2026-12-14 20:42"}})
        self.assertEqual(len(out["errors"]), 1); self.assertIn("Profile 4", out["errors"][0])

    def test_rehearsal_only_warns_and_unchecked_profiles_pass(self):
        out = self._check(True, {4: {"signed_in": False, "checked_at": "2026-12-14 20:42"}})
        self.assertEqual(out["errors"], []); self.assertIn("Profile 4", out["warnings"][0])
        self.assertEqual(self._check(False, {})["errors"], [])  # never checked: not refused


class BulkRetryRuleTests(unittest.TestCase):
    """Real failure texts from the bulk_items table (14 Dec 2026)."""
    def test_late_page_steps_retry_only_when_nothing_was_ordered(self):
        import bulk_runner
        for text in ("Amazon's 'Place your order' button was not found. Nothing was ordered.",
                     "Croma did not open its payment page (still on https://www.croma.com/checkout). Nothing was ordered.",
                     "Could not find a JioMart checkout button after verifying cart quantity. Checkout was stopped."):
            self.assertTrue(bulk_runner.RECOVERABLE.search(text), text)
        for text in ("COD not available: Amazon offers no Cash on Delivery for this item right now (online payment only).",
                     "Could not empty the JioMart cart (2 item(s) still in it). Nothing was ordered; remove them",
                     "Amazon shows a Prime sign-up step without a 'No Thanks' option. Nothing was ordered",
                     "Order button was not found after the order was submitted"):
            self.assertFalse(bulk_runner.RECOVERABLE.search(text), text)


class DeliveryPinTests(unittest.TestCase):
    """Owner, 14 Dec 2026: Testapuri when the profile has it, otherwise the profile's own saved address."""
    def _pin(self, address):
        import unified_automation as ua
        with mock.patch.object(account_setup, "signin_state", return_value={"address": address} if address is not None else {}), \
                mock.patch.dict(ua.CUSTOMER, {"pincode": ""}), mock.patch.dict(os.environ, {"AUTOMATION_DEFAULT_PINCODE": "110001"}):
            return ua.delivery_pin("croma", 3)

    def test_testapuri_kept_when_on_the_account(self):
        self.assertEqual(self._pin({"pins": ["110002", "110001"]}), "110001")

    def test_own_address_used_when_testapuri_missing(self):
        self.assertEqual(self._pin({"pins": ["110002", "110085"]}), "110002")
        self.assertEqual(self._pin({"first": "NEW DELHI, DELHI 110059"}), "110059")  # older records without "pins"

    def test_unknown_addresses_keep_the_configured_pin(self):
        self.assertEqual(self._pin(None), "110001")
        self.assertEqual(self._pin({"count": 2, "pins": []}), "110001")

    def test_summary_keeps_every_pin(self):
        a = account_setup.address_summary("amazon", AddressSummaryTests.AMAZON)
        self.assertEqual(a["pins"], ["110002", "110059"])


class RelianceOwnAddressTests(unittest.TestCase):
    def _run(self, shown):
        import unified_automation as ua
        engine = mock.MagicMock(); engine.run_context = {"account": 5}
        driver = mock.MagicMock(); driver.find_elements.return_value = []
        with mock.patch.object(ua, "_reliance_delivering_to", return_value=shown), mock.patch.object(ua.time, "sleep"), \
                mock.patch.object(ua, "delivery_pin", return_value="110001"):
            ua._reliance_use_delivery_pincode(driver, engine)
        return engine

    def test_own_saved_address_accepted(self):
        engine = self._run("Delivering to Testraj samplewal other Change Ab-123/456 Gali No. 8, First Wali Gali, Sample Garden 110002")
        self.assertTrue(any("own saved address" in str(c) for c in engine.log.call_args_list))

    def test_no_address_still_stops(self):
        with self.assertRaises(RuntimeError):
            self._run("")


@unittest.skipIf(os.environ.get("SKIP_BROWSER_TESTS"), "browser tests disabled")
class AmazonCodUnavailableTests(unittest.TestCase):
    """Text of Amazon profile 8's payment page, 14 Dec 2026 (screenshot shots_1214/single_amazon_cod_p8_end.png)."""
    def test_plain_cash_on_delivery_label_detected(self):
        from selenium import webdriver
        from payment_systems.amazon_payment import AmazonPaymentSystem
        o = webdriver.ChromeOptions(); o.add_argument("--headless=new")
        d = webdriver.Chrome(options=o)
        try:
            page = ("<p>Net Banking</p><p>Scan and Pay with UPI</p><p>EMI</p><p>Cash on Delivery</p>"
                    "<p>Unavailable for this payment</p>")
            d.get("data:text/html," + page)
            self.assertTrue(d.execute_script(AmazonPaymentSystem._COD_UNAVAILABLE_JS))
            d.get("data:text/html,<p>Cash on Delivery/Pay on Delivery</p><p>Pay with cash at your doorstep</p>")
            self.assertFalse(d.execute_script(AmazonPaymentSystem._COD_UNAVAILABLE_JS))
        finally:
            d.quit()


class SameNumberPinTests(unittest.TestCase):
    def test_jiomart_uses_the_numbers_amazon_address(self):
        import unified_automation as ua
        with tempfile.TemporaryDirectory() as d:
            f = Path(d) / "accounts.json"
            f.write_text(json.dumps({"jiomart": [{"account": 3, "label": "9000000004 · Sample Studios"}],
                                     "amazon": [{"account": 3, "label": "9000000004 · Sample Studios"},
                                                {"account": 4, "label": "9000000006 · Testraj"}]}))
            states = {("jiomart", 3): {"address": {"count": 2, "default": None, "first": ""}},
                      ("amazon", 3): {"address": {"pins": ["110002", "110059"]}},
                      ("amazon", 4): {"address": {"pins": ["110085"]}}}
            with mock.patch("accounts.accounts_file", return_value=f), \
                    mock.patch.object(account_setup, "signin_state", side_effect=lambda s, a: states.get((s, a), {})), \
                    mock.patch.dict(ua.CUSTOMER, {"pincode": ""}), mock.patch.dict(os.environ, {"AUTOMATION_DEFAULT_PINCODE": "110001"}):
                self.assertEqual(ua.delivery_pin("jiomart", 3), "110002")


@unittest.skipIf(os.environ.get("SKIP_BROWSER_TESTS"), "browser tests disabled")
class AmazonPrimeCloseTests(unittest.TestCase):
    """Owner, 14 Dec 2026: if Amazon's Prime offer has no 'No thanks', close it with its X; never a join control."""
    def _run(self, html):
        from selenium import webdriver
        from payment_systems.amazon_payment import AmazonPaymentSystem
        o = webdriver.ChromeOptions(); o.add_argument("--headless=new")
        d = webdriver.Chrome(options=o)
        try:
            d.get("data:text/html," + html)
            r = d.execute_script(AmazonPaymentSystem._PRIME_UPSELL_JS)
            return r if isinstance(r, str) or r is None else (r.get_attribute("aria-label") or r.text)
        finally:
            d.quit()

    OFFER = '<p>Sign up for Prime or select "Not right now" to continue checking out</p><button>Join Prime Lite</button>'

    def test_no_thanks_preferred(self):
        self.assertEqual(self._run(self.OFFER + "<a>No Thanks</a><button aria-label='Close'>x</button>"), "No Thanks")

    def test_close_x_used_when_no_decline(self):
        self.assertEqual(self._run(self.OFFER + "<button aria-label='Close'>x</button>"), "Close")

    def test_nothing_safe_still_stops(self):
        self.assertEqual(self._run(self.OFFER), "UPSELL_WITHOUT_DECLINE")

    def test_normal_checkout_is_not_an_offer(self):
        self.assertIsNone(self._run("<p>Secure checkout</p><p>Setting your payment method...</p>"))


class AmazonPrimeRadioTests(AmazonPrimeCloseTests):
    """15 Dec 2026, Amazon 5 '/offers': the decline is a choice whose text only contains 'Not right now'."""
    def test_radio_choice_containing_not_right_now(self):
        html = (self.OFFER + "<label><input type=radio name=p> Join Prime Lite for Rs 799</label>"
                "<label><input type=radio name=p> Not right now, continue</label>")
        self.assertIn("Not right now", self._run(html))


class AmazonPrimeContinueTests(AmazonPrimeCloseTests):
    """15 Dec 2026, Amazon 5 fill run: '/offers' had the Prime sentence but only checkout controls incl. Review Order."""
    def test_review_order_used_when_no_prime_control(self):
        self.assertEqual(self._run(self.OFFER.replace("<button>Join Prime Lite</button>", "")
                                   + "<a>Change</a><button>Review Order</button>"), "Review Order")

    def test_not_used_when_prime_is_selected(self):
        html = (self.OFFER.replace("<button>Join Prime Lite</button>", "")
                + "<label><input type=radio checked> Join Prime Lite</label><button>Review Order</button>")
        self.assertEqual(self._run(html), "UPSELL_WITHOUT_DECLINE")


@unittest.skipIf(os.environ.get("SKIP_BROWSER_TESTS"), "browser tests disabled")
class FlipkartOtherAddressTests(unittest.TestCase):
    """15 Dec 2026: Flipkart's 'Select delivery address' panel (seen live on profile 24): pick the address with the user's
    configured PIN, else another (27 Dec 2026: by PIN only, no locality words)."""
    def test_pick(self):
        import inspect, re as _re
        from selenium import webdriver
        import unified_automation as ua
        src = inspect.getsource(ua._flipkart_use_other_address)
        js = _re.search(r'pick = driver.execute_script\("""(.*?)""", pin, current\)', src, _re.S).group(1).encode().decode("unicode_escape")
        o = webdriver.ChromeOptions(); o.add_argument("--headless=new"); d = webdriver.Chrome(options=o)
        base = ("<div><div>Select delivery address</div><div>Saved addresses <span>+ Add New</span></div>"
                "<div><div><span>TESTER</span> <span>Selected</span></div><div>House no 123 testpur</div></div>%s</div>")
        try:
            for extra, want in [("<div><div><span>Rohit</span></div><div>12 Rohini sector 5</div></div>"
                                 "<div><div><span>Aadarh</span></div><div>AB-12C, Park Road, New Delhi 110001</div></div>", "Aadarh"),
                                ("<div><div><span>Rohit</span></div><div>12 Rohini sector 5</div></div>", "Rohit"), ("", None)]:
                d.get("data:text/html," + base % extra)
                el = d.execute_script(js, "110001", "Deliver to: TESTER House no 123 testpur")
                self.assertEqual(el.text.split("\n")[0] if el else None, want)
            # 15 Dec 2026 (profile 26): only the current address in the panel -> nothing to switch to
            d.get("data:text/html," + "<div><div>Saved addresses</div><div><div><span>Adarsh</span> <span>Selected</span></div>"
                  "<div>AB-12C samplepur testapuri, testapuri, New Delhi</div></div></div><div>Deliver to: Adarsh AB-12C samplepur testapuri, testapuri, 4643</div>")
            self.assertIsNone(d.execute_script(js, "110001", "Adarsh AB-12C samplepur testapuri, testapuri, 4643, New Delhi 110001"))
            d.get("data:text/html,<div>Deliver to: Adarsh AB-12C samplepur testapuri</div>")  # panel not open yet
            self.assertIsNone(d.execute_script(js, "110001", "Adarsh AB-12C samplepur testapuri"))
        finally:
            d.quit()


class FlipkartMapStepTests(unittest.TestCase):
    """15 Dec 2026 (Flipkart 26/33 screenshot 13:36): map 'Confirm' then the 'Edit Address' form's 'Update address'."""
    PAGE = ("<div><h2>Edit Address</h2><div>Place pin on the exact location</div>"
            "<button id=c onclick=\"this.remove(); document.getElementById('f').style.display='block'\">Confirm</button>"
            "<div id=f style=display:none><div>Deliver To</div><input value='AB-12C samplepur testapuri'>"
            "<button id=u onclick=\"%s\">Update address</button></div></div>")

    def run_page(self, update_js):
        from selenium import webdriver
        import unified_automation as ua
        logs = []
        engine = type("E", (), {"log": lambda self, m, lvl="INFO": logs.append((lvl, m))})()
        o = webdriver.ChromeOptions(); o.add_argument("--headless=new"); d = webdriver.Chrome(options=o)
        try:
            d.get("data:text/html," + self.PAGE % update_js)
            with patch.object(ua, "FK_MAP_WAIT", 0.3):
                ok = ua._flipkart_confirm_map_pin(d, engine)
            return ok, logs, d.execute_script("return document.body.innerText")
        finally:
            d.quit()

    def test_presses_confirm_then_update_address(self):
        ok, logs, body = self.run_page("document.body.innerHTML='<div>Order Summary</div><button>Continue</button>'")
        self.assertTrue(ok, logs)
        self.assertIn("Order Summary", body)
        pressed = [m for _, m in logs if "pressed" in m]
        self.assertEqual(len(pressed), 2, logs)
        self.assertIn("'Confirm'", pressed[0]); self.assertIn("'Update address'", pressed[1])

    def test_reports_flipkart_words_when_form_stays(self):
        ok, logs, _ = self.run_page("document.getElementById('f').insertAdjacentHTML('beforeend','<span>Please enter a valid landmark</span>')")
        self.assertFalse(ok)
        self.assertTrue(any("still on the address page" in m and "valid landmark" in m for _, m in logs), logs)


if __name__ == "__main__":
    unittest.main()
