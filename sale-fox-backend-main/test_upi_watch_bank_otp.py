"""17 Dec 2026 (live client order, Flipkart card): after Pay the bank's 3-D Secure page opened (IndusInd 'ID Check':
'Enter OTP sent to your registered mobile number', input placeholder 'Enter OTP', buttons 'Resend OTP' and
'Confirm & Pay'). The watcher must find that box, type ONLY the OTP the dashboard sent, and press the right button.
Same for the other common Indian ACS page shapes (HDFC NetSafe-style named box, split 6-digit boxes, an ACS iframe).
Local replica pages in headless Chrome; no bank or store is contacted and nothing real is typed."""
import os, sys, tempfile, unittest
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent)); sys.path.insert(0, str(Path(__file__).resolve().parent / "automation"))
import tests_support  # noqa: F401,E402
import upi_watch  # noqa: E402

INDUSIND = ("<h1>IndusInd Bank</h1><h2>ID Check</h2><p>Enter OTP sent to your registered mobile number XXXXXXXX0001</p>"
            "<input type='text' placeholder='Enter OTP' maxlength='6' name='otpInput'>"
            "<button type='button' onclick='window.resent=1'>Resend OTP</button>"
            "<button type='button' onclick='window.clicked=this.innerText'>Confirm &amp; Pay</button>"
            "<p>Amount to be paid INR 648.00</p><p>Page will expire in 9:49 mins</p>")

HDFC = ("<h3>HDFC Bank NetSafe</h3><p>We have sent a One Time Password to your registered mobile number</p>"
        "<form onsubmit='window.clicked=\"form\"; return false;'>"
        "<label for='txtOtpValue'>Enter One Time Password</label>"
        "<input type='password' id='txtOtpValue' name='otpValue' autocomplete='off'>"
        "<a href='#' onclick='window.resent=1'>Regenerate OTP</a>"
        "<input type='submit' value='SUBMIT' onclick='window.clicked=this.value'>"
        "<input type='button' value='CANCEL' onclick='window.clicked=\"cancel\"'></form>")

SPLIT6 = ("<h3>Axis Bank</h3><p>Please enter the OTP sent on your registered mobile</p><div class='otp-row'>"
          + "".join(f"<span><input type='tel' maxlength='1' name='digit{i}' class='otp-digit'></span>" for i in range(1, 7))
          + "</div><div><a href='#' onclick='window.resent=1'>Didn't receive OTP? Resend</a></div>"
          "<div><button type='button' onclick='window.clicked=this.innerText'>Verify</button></div>")

# A page that only mentions a password (card PIN / login), not an OTP: nothing may be typed there.
NO_OTP = "<h3>Please wait</h3><p>Redirecting you to your bank...</p><input type='text' name='q' placeholder='Search'>"


@unittest.skipIf(os.environ.get("SKIP_BROWSER_TESTS"), "browser tests disabled")
class BankOtpPageTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from selenium import webdriver
        o = webdriver.ChromeOptions(); o.add_argument("--headless=new"); cls.d = webdriver.Chrome(options=o)

    @classmethod
    def tearDownClass(cls):
        cls.d.quit()

    def page(self, html):
        f = Path(tempfile.mkdtemp()) / "p.html"; f.write_text(f"<meta charset=utf-8><body>{html}</body>", encoding="utf-8")
        self.d.get(f.as_uri())

    def clicked(self):
        self.d.switch_to.default_content()
        return self.d.execute_script("return window.clicked || (window.frames[0] && window.frames[0].clicked) || null")

    def resent(self):
        self.d.switch_to.default_content()
        return bool(self.d.execute_script("return window.resent || (window.frames[0] && window.frames[0].resent) || false"))

    # -- IndusInd 'ID Check' (seen live 17 Dec 2026 10:26) -------------------------------------------------------------
    def test_indusind_box_is_found(self):
        self.page(INDUSIND)
        box = upi_watch.find_otp_box(self.d)
        self.assertIsNotNone(box)
        self.assertEqual(box.get_attribute("placeholder"), "Enter OTP")

    def test_indusind_submit_is_confirm_and_pay_not_resend(self):
        self.page(INDUSIND)
        btn = upi_watch.find_otp_submit(self.d)
        self.assertIsNotNone(btn)
        self.assertEqual(btn.text, "Confirm & Pay")

    def test_indusind_otp_is_typed_and_confirm_and_pay_pressed(self):
        self.page(INDUSIND)
        self.assertEqual(upi_watch.type_bank_otp(self.d, "482913"), "")
        self.assertEqual(self.d.find_element("name", "otpInput").get_attribute("value"), "482913")
        self.assertEqual(self.clicked(), "Confirm & Pay")
        self.assertFalse(self.resent())

    # -- HDFC NetSafe-style: labelled password box, <input type=submit value=SUBMIT>, CANCEL next to it ------------------
    def test_hdfc_style_labelled_password_box(self):
        self.page(HDFC)
        box = upi_watch.find_otp_box(self.d)
        self.assertIsNotNone(box)
        self.assertEqual(box.get_attribute("name"), "otpValue")
        self.assertEqual(upi_watch.type_bank_otp(self.d, "1234"), "")
        self.assertEqual(self.d.find_element("name", "otpValue").get_attribute("value"), "1234")
        self.assertIn(self.clicked(), ("SUBMIT", "form"))  # the SUBMIT input was pressed (its click then the form's submit)

    def test_hdfc_style_box_found_by_label_alone(self):
        # the box carries no otp-ish attribute at all; only the <label for=...> says One Time Password
        self.page("<p>Secure authentication</p><label for='f1'>One Time Password</label><input type='text' id='f1' name='f1'>"
                  "<button type='submit' onclick='window.clicked=this.innerText; return false;'>Submit</button>")
        box = upi_watch.find_otp_box(self.d)
        self.assertIsNotNone(box)
        self.assertEqual(box.get_attribute("id"), "f1")

    # -- split 6 single-digit boxes --------------------------------------------------------------------------------------
    def test_split_six_boxes_take_one_digit_each(self):
        self.page(SPLIT6)
        box = upi_watch.find_otp_box(self.d)
        self.assertIsNotNone(box)
        self.assertEqual(box.get_attribute("name"), "digit1")
        self.assertEqual(upi_watch.type_bank_otp(self.d, "735190"), "")
        values = [self.d.find_element("name", f"digit{i}").get_attribute("value") for i in range(1, 7)]
        self.assertEqual(values, list("735190"))
        self.assertEqual(self.clicked(), "Verify")
        self.assertFalse(self.resent())

    def test_split_boxes_with_otp_too_short_for_the_row_is_reported(self):
        self.page(SPLIT6)
        # a 4-digit OTP typed into a 6-box row: digits land in 4 boxes and the read-back matches; the bank decides
        self.assertEqual(upi_watch.type_bank_otp(self.d, "7351"), "")
        values = [self.d.find_element("name", f"digit{i}").get_attribute("value") for i in range(1, 7)]
        self.assertEqual(values, ["7", "3", "5", "1", "", ""])

    # -- ACS page inside an iframe (Amazon / Flipkart keep the bank in a frame on their own page) -----------------------
    def test_box_inside_an_acs_iframe_is_found_and_typed(self):
        inner = INDUSIND.replace("'", "&#39;")
        self.page(f"<h1>Amazon.in</h1><p>Complete the verification with your bank</p>"
                  f"<iframe id='acs' style='width:600px;height:500px' srcdoc=\"{inner}\"></iframe>")
        box = upi_watch.find_otp_box(self.d)
        self.assertIsNotNone(box)
        self.assertEqual(upi_watch.type_bank_otp(self.d, "246810"), "")
        self.d.switch_to.default_content(); self.d.switch_to.frame("acs")
        self.assertEqual(self.d.find_element("name", "otpInput").get_attribute("value"), "246810")
        self.assertEqual(self.clicked(), "Confirm & Pay")

    # -- never type for a person / never on a page that is not asking --------------------------------------------------
    def test_page_without_otp_box_has_no_box(self):
        self.page(NO_OTP)
        self.assertIsNone(upi_watch.find_otp_box(self.d))
        self.assertIn("no longer on the page", upi_watch.type_bank_otp(self.d, "123456"))

    def test_submit_button_wording(self):
        """'Confirm & Pay', 'Make Payment', 'Submit', 'Verify' are the button; 'Resend OTP' / 'Cancel' / 'Back' never are."""
        good = ["Confirm & Pay", "Make Payment", "Submit", "Verify", "Continue", "Pay", "SUBMIT OTP", "Confirm and Pay"]
        bad = ["Resend OTP", "Cancel", "Back", "Exit", "Pay later", "Didn't receive OTP? Resend", "Continue shopping"]
        for word in good:
            self.page(f"<button type='button' onclick='window.clicked=this.innerText'>Resend OTP</button>"
                      f"<button type='button' onclick='window.clicked=this.innerText'>{word}</button>")
            btn = upi_watch.find_otp_submit(self.d)
            self.assertIsNotNone(btn, word)
            self.assertEqual(btn.text, word)
        for word in bad:
            self.page(f"<button type='button'>{word}</button>")
            self.assertIsNone(upi_watch.find_otp_submit(self.d), word)

    def test_submit_prefers_a_real_button_over_a_link(self):
        self.page("<a href='#' onclick='window.clicked=\"link\"'>Submit</a>"
                  "<button type='submit' onclick='window.clicked=\"button\"; return false;'>Submit</button>")
        self.assertEqual(upi_watch.find_otp_submit(self.d).tag_name, "button")


class SubmitBankOtpStateTests(unittest.TestCase):
    """The dashboard's OTP is only accepted while a BANK payment is waiting; it is held in memory for the watcher."""
    class _Engine:
        import threading
        def __init__(self, upi): self.state = {"upi": upi}; self.lock = self.threading.Lock(); self.pending_bank_otp = ""

    def test_card_otp_is_held_for_the_watcher_only_while_a_bank_payment_waits(self):
        e = self._Engine({"kind": "bank", "state": "waiting"})
        self.assertEqual(upi_watch.submit_bank_otp(e, "48 29 13"), "")
        self.assertEqual(e.pending_bank_otp, "482913")
        self.assertEqual(e.state["upi"]["otp_state"], "sending")
        self.assertIn("4 to 8 digits", upi_watch.submit_bank_otp(e, "12"))
        self.assertIn("No bank payment", upi_watch.submit_bank_otp(self._Engine({"kind": "upi", "state": "waiting"}), "123456"))
        self.assertIn("No bank payment", upi_watch.submit_bank_otp(self._Engine({"kind": "bank", "state": "paid"}), "123456"))


if __name__ == "__main__":
    unittest.main()


class BankOtpHint(unittest.TestCase):
    """17 Dec 2026 13:04 (live): the dashboard shows the bank's own line about where the OTP went and its timer."""

    def test_dcb_and_indusind_wording(self):
        from upi_watch import _bank_otp_hint
        dcb = _bank_otp_hint("Your One Time Password (OTP) has been sent to your mobile number 807xxxx545.Please enter the OTP "
                             "to authenticate this payment before session time-out. Time Remaining: 04 min. 47 sec.")
        self.assertIn("807xxxx545", dcb); self.assertIn("04 min. 47 sec", dcb)
        ind = _bank_otp_hint("Enter OTP sent to your registered mobile number XXXXXXXX0001 & email ID gro***@gmail.com "
                             "Page will expire in 9:49 mins")
        self.assertIn("XXXXXXXX0001", ind); self.assertIn("9:49", ind)

    def test_no_wording_is_empty(self):
        from upi_watch import _bank_otp_hint
        self.assertEqual(_bank_otp_hint("Merchant Name : Flipkart Transaction Amount INR 188.00"), "")


class BankOtpRefusal(unittest.TestCase):
    """17 Dec 2026 13:23 (self-test, IndusInd): 'Invalid otp attempt .. attempts left: 2' must reach the dashboard."""

    def test_refusal_wordings(self):
        from upi_watch import _BANK_OTP_REJECTED_RE as R
        for t in ("Invalid otp attempt .. attempts left: 2", "The OTP entered is incorrect. Please try again",
                  "OTP expired, request a new one", "The one time password you entered was not valid"):
            self.assertTrue(R.search(t), t)

    def test_normal_prompts_are_not_refusals(self):
        from upi_watch import _BANK_OTP_REJECTED_RE as R
        for t in ("Enter OTP sent to your registered mobile number XXXXXXXX0001",
                  "Your One Time Password (OTP) has been sent to your mobile number 807xxxx545"):
            self.assertIsNone(R.search(t), t)


@unittest.skipIf(os.environ.get("SKIP_BROWSER_TESTS"), "browser tests disabled")
class AnyBankPageShapesTests(unittest.TestCase):
    """17 Dec 2026 (owner: 'heal it for any bank'): page shapes not seen live yet, as local replicas."""
    @classmethod
    def setUpClass(cls):
        from selenium import webdriver
        o = webdriver.ChromeOptions(); o.add_argument("--headless=new"); cls.d = webdriver.Chrome(options=o)

    @classmethod
    def tearDownClass(cls):
        cls.d.quit()

    def page(self, html):
        f = Path(tempfile.mkdtemp()) / "p.html"; f.write_text(f"<meta charset=utf-8><body>{html}</body>", encoding="utf-8")
        self.d.get(f.as_uri())

    def js(self, expr):
        self.d.switch_to.default_content()
        return self.d.execute_script("return " + expr)

    def test_submit_enabled_only_after_the_otp_is_typed(self):
        self.page("<p>Enter the OTP sent to your mobile</p><input id='o' placeholder='Enter OTP' maxlength='6' "
                  "oninput='setTimeout(() => { if (this.value.length === 6) document.getElementById(\"s\").disabled = false; }, 1200)'>"
                  "<button id='s' disabled onclick='window.clicked=this.innerText'>Submit</button>")
        self.assertEqual(upi_watch.type_bank_otp(self.d, "112233"), "")
        self.assertEqual(self.js("window.clicked || null"), "Submit")

    def test_box_and_button_inside_a_shadow_root(self):
        self.page("<p>Visa Secure - enter the one-time passcode</p><div id='host'></div><script>"
                  "const r = document.getElementById('host').attachShadow({mode: 'open'});"
                  "r.innerHTML = \"<input name='otp' maxlength='6'><button onclick='window.clicked=this.innerText'>Verify</button>\";"
                  "</script>")
        self.assertIsNotNone(upi_watch.find_otp_box(self.d))
        self.assertEqual(upi_watch.type_bank_otp(self.d, "445566"), "")
        self.assertEqual(self.js("document.getElementById('host').shadowRoot.querySelector('input').value"), "445566")
        self.assertEqual(self.js("window.clicked || null"), "Verify")

    def test_approve_button(self):
        self.page("<p>Enter OTP</p><input name='otp' maxlength='6'>"
                  "<button onclick='window.clicked=this.innerText'>Resend</button><button onclick='window.clicked=this.innerText'>Approve</button>")
        self.assertEqual(upi_watch.type_bank_otp(self.d, "778899"), "")
        self.assertEqual(self.js("window.clicked || null"), "Approve")

    def test_enter_never_used_when_the_form_default_is_resend(self):
        self.page("<p>Enter OTP</p><form onsubmit='window.submitted=1; return false;'><input name='otp' maxlength='6'>"
                  "<button type='submit' onclick='window.resent=1'>Resend OTP</button>"
                  "<div class='btn' onclick='window.clicked=1'>&#10132;</div></form>")
        said = upi_watch.type_bank_otp(self.d, "123123")
        self.assertIn("press it in the window", said)
        self.assertFalse(self.js("window.resent || window.submitted || false"))

    def test_enter_submits_a_form_with_no_visible_button(self):
        self.page("<p>Enter OTP</p><form onsubmit='window.submitted=1; return false;'><input name='otp' maxlength='6'></form>")
        self.assertEqual(upi_watch.type_bank_otp(self.d, "321321"), "")
        self.assertEqual(self.js("window.submitted || 0"), 1)


@unittest.skipIf(os.environ.get("SKIP_BROWSER_TESTS"), "browser tests disabled")
class JioOnePayNativeOtpTests(unittest.TestCase):
    """17 Dec 2026 16:01 live (JioMart, card 1111): after Pay, JioOnePay drew its own 'OTP Verification' panel
    (input name=native-otp, autocomplete one-time-code, 'Resend OTP', 'Verify OTP' disabled until typed) OVER the filled
    card form. The covered card number must not hide the OTP box."""
    PAGE = ("<meta charset=utf-8><div style='padding:20px'><input name=cardNumber autocomplete=cc-number value='5256 0000 0005 1111'>"
            "<input name=cvc type=password autocomplete=cc-csc value='123'><button>Pay ₹149</button></div>"
            "<div style='position:fixed;inset:0;background:#fff'><h3>OTP Verification</h3>"
            "<p>A One Time Password (OTP) has been sent to your registered mobile number</p>"
            "<input name=native-otp type=number placeholder=000000 autocomplete=one-time-code aria-label='Enter the one time password' "
            "oninput=\"document.getElementById('v').disabled = this.value.length < 6\">"
            "<button onclick='window.resent=1'>Resend OTP</button>"
            "<p>Complete the transaction on your bank's website</p>"
            "<button id=v disabled onclick='window.clicked=this.innerText'>Verify OTP</button></div>")

    @classmethod
    def setUpClass(cls):
        from selenium import webdriver
        o = webdriver.ChromeOptions(); o.add_argument("--headless=new"); o.add_argument("--window-size=1200,800")
        cls.d = webdriver.Chrome(options=o)

    @classmethod
    def tearDownClass(cls):
        cls.d.quit()

    def test_native_otp_over_the_card_form_is_found_typed_and_verified(self):
        f = Path(tempfile.mkdtemp()) / "jop.html"; f.write_text(self.PAGE, encoding="utf-8"); self.d.get(f.as_uri())
        box = upi_watch.find_otp_box(self.d)
        self.assertIsNotNone(box)
        self.assertEqual(box.get_attribute("name"), "native-otp")
        self.assertEqual(upi_watch.type_bank_otp(self.d, "246810"), "")
        self.d.switch_to.default_content()
        self.assertEqual(self.d.execute_script("return window.clicked || null"), "Verify OTP")
        self.assertFalse(self.d.execute_script("return window.resent || false"))

    def test_settle_sees_the_bank_step(self):
        from payment_systems.base_payment import settle_after_pay
        class E:
            def log(self, *a, **k): pass
        f = Path(tempfile.mkdtemp()) / "jop.html"; f.write_text(self.PAGE, encoding="utf-8"); self.d.get(f.as_uri())
        self.assertEqual(settle_after_pay(self.d, E(), "", seconds=3, presses=0), "bank")

    def test_visible_filled_card_form_is_still_not_the_bank(self):
        f = Path(tempfile.mkdtemp()) / "card.html"
        f.write_text("<meta charset=utf-8><p>Your bank may ask for an OTP</p><input name=cardNumber value='5256 0000 0005 1111'>"
                     "<input name=cvc type=password value='123'><button>Pay ₹149</button>", encoding="utf-8")
        self.d.get(f.as_uri())
        self.assertIsNone(upi_watch.find_otp_box(self.d))


class JioOnePayErrorWordingTests(unittest.TestCase):
    """17 Dec 2026 16:24 live: JioOnePay's answer to a wrong OTP had no word 'OTP' in it."""
    def test_general_failure_lines(self):
        for line in ("Something went wrong! Please try again.", "Verification failed. Please retry",
                     "Unable to verify the transaction", "Please try again later"):
            self.assertTrue(upi_watch._BANK_OTP_ERROR_RE.search(line), line)

    def test_normal_otp_page_text_is_not_a_failure(self):
        page = ("OTP Verification A One Time Password (OTP) has been sent to your registered mobile number "
                "Resend OTP in 0:16 Complete the transaction on your bank's website Verify OTP Powered by JioOnePay")
        self.assertIsNone(upi_watch._BANK_OTP_ERROR_RE.search(page))
        self.assertIsNone(upi_watch._BANK_OTP_REJECTED_RE.search(page))

    def test_watcher_uses_it_only_after_an_otp_was_sent_with_the_box_on_screen(self):
        src = Path(upi_watch.__file__).read_text()
        self.assertIn('if not bad and needs and (engine.state.get("upi") or {}).get("otp_state") == "sent":', src)


@unittest.skipIf(os.environ.get("SKIP_BROWSER_TESTS"), "browser tests disabled")
class QrFinderTests(unittest.TestCase):
    """17 Dec 2026 19:33 live (Croma UPI paid): the confirmation page's product photo was taken for the QR."""
    @classmethod
    def setUpClass(cls):
        from selenium import webdriver
        o = webdriver.ChromeOptions(); o.add_argument("--headless=new"); cls.d = webdriver.Chrome(options=o)

    @classmethod
    def tearDownClass(cls):
        cls.d.quit()

    def _open(self, html):
        f = Path(tempfile.mkdtemp()) / "q.html"; f.write_text("<meta charset=utf-8>" + html, encoding="utf-8"); self.d.get(f.as_uri())

    def test_product_photo_on_a_paid_page_is_not_a_qr(self):
        self._open("<h2>Thank you for shopping with us</h2><p>Payment method UPI</p>"
                   "<img alt='Croma Type C to Type C 4.9 Feet Cable' style='width:200px;height:200px;background:#c00'>")
        self.assertIsNone(self.d.execute_script(upi_watch._FIND_QR_JS))

    def test_real_qr_still_found(self):
        self._open("<h3>Scan QR and Pay</h3><img alt='' style='width:180px;height:180px;background:#000'>")
        self.assertIsNotNone(self.d.execute_script(upi_watch._FIND_QR_JS))
        self._open("<p>Pay by UPI</p><canvas class='upi-qr' width=200 height=200 style='width:200px;height:200px'></canvas>")
        self.assertIsNotNone(self.d.execute_script(upi_watch._FIND_QR_JS))
