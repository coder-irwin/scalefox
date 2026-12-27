"""23 Dec 2026 (owner): Xiaomi sign-in pre-fill (automation/signin_prefill_xiaomi.py).
Replica pages in tests_data/signin_prefill/xiaomi/ are SYNTHETIC: small hand-written pages with only the structure the
module reads (password form, phone-code form; all values made up); otp_form_no_password_link.html is the code form
without its "Sign in using password" link. xiaomi_shim.js replays what the store's page did on 23 Dec (Country code
appears at +1 when digits are typed, the searchable list, the link back to the password form). Served from 127.0.0.1
in headless Chrome; no store is contacted. spy.js logs every click / submit / Enter so the tests prove Sign in / Next /
the agreement box were never pressed."""
import os
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent)); sys.path.insert(0, str(Path(__file__).resolve().parent / "automation"))
import tests_support  # noqa: F401,E402
import signin_prefill_xiaomi as sx  # noqa: E402
from test_signin_prefill_samsung import DATA, open_replica, serve, spy_log  # noqa: E402

ALLOWED_CLICKS = ("+1", "India +91", "Sign in using password")


@unittest.skipIf(os.environ.get("SKIP_BROWSER_TESTS"), "browser tests disabled")
class XiaomiReplica(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from selenium import webdriver
        cls.httpd = serve(DATA)
        cls.base = f"http://127.0.0.1:{cls.httpd.server_address[1]}/xiaomi"
        o = webdriver.ChromeOptions(); o.add_argument("--headless=new"); o.add_argument("--window-size=1300,950")
        cls.d = webdriver.Chrome(options=o)

    @classmethod
    def tearDownClass(cls):
        cls.d.quit()
        cls.httpd.shutdown()

    def js(self, script, *args):
        return self.d.execute_script(script, *args)

    def code(self):
        return self.js("return document.querySelector('.mi-calling-code .ant-select-selection-item').getAttribute('title')")

    def active(self):
        return self.js("const a = document.activeElement; return [a.tagName.toLowerCase(), a.name, a.type]")

    def agreement_ticked(self):
        return self.js("return [...document.querySelectorAll('input[type=checkbox]')].some(c => c.checked)")

    def clicks(self):
        return [m.split(":", 2)[2] for m in spy_log(self.d) if m.startswith("click:")]

    def assert_safe(self):
        log = spy_log(self.d)
        bad = [m for m in log if m in ("SUBMIT", "ENTER") or m.startswith("FORBIDDEN_PRESSED")]
        self.assertFalse(bad, log)
        for c in self.clicks():
            self.assertIn(c, ALLOWED_CLICKS, log)
        self.assertFalse(self.agreement_ticked(), "the agreement box is the owner's to tick")

    def test_password_form_number_plus91_cursor_in_password(self):
        open_replica(self.d, self.base, "password_form.html")
        self.assertFalse(self.js("return document.querySelector('.mi-calling-code').getClientRects().length > 0"))
        r = sx.prefill(self.d, "+91 90000 00001", timeout=5)
        self.assertEqual((r["ok"], r["step"]), (True, "password_ready"), r)
        self.assertEqual(self.js("return document.querySelector('input[name=account]').value"), "9000000001")
        self.assertEqual(self.js("return document.querySelector('input[name=account]').type"), "tel")
        self.assertEqual(self.code(), "+91")
        self.assertEqual(self.active(), ["input", "password", "password"])
        self.assertEqual(self.js("return document.querySelector('input[name=password]').value"), "")
        self.assertEqual(self.clicks(), ["+1", "India +91"])
        self.assertIsNone(sx._visible(self.d, ".ant-select-dropdown:not(.ant-select-dropdown-hidden)"))  # list closed
        self.assertIn("tick 'I've read and agreed", r["detail"])
        self.assert_safe()

    def test_already_plus91_is_not_touched(self):
        open_replica(self.d, self.base, "password_form.html?code=91")
        r = sx.prefill(self.d, "9000000001", timeout=5)
        self.assertEqual(r["step"], "password_ready", r)
        self.assertEqual(self.clicks(), [])
        self.assert_safe()

    def test_otp_form_switches_to_password_form_by_its_link(self):
        open_replica(self.d, self.base, "otp_form.html")
        r = sx.prefill(self.d, "09000000001", timeout=8)
        self.assertEqual((r["ok"], r["step"]), (True, "password_ready"), r)
        self.assertTrue(self.d.current_url.split("?")[0].endswith("/password_form.html"))
        self.assertEqual(self.code(), "+91")
        self.assertEqual(self.active(), ["input", "password", "password"])
        self.assertEqual(self.clicks()[:1], ["Sign in using password"])
        self.assert_safe()

    def test_no_password_option_is_otp_only_and_next_not_pressed(self):
        open_replica(self.d, self.base, "otp_form_no_password_link.html")
        r = sx.prefill(self.d, "9000000001", timeout=3)
        self.assertEqual((r["ok"], r["step"]), (False, "otp_only"), r)
        self.assertEqual(self.js("return document.querySelector('input[name=phone]').value"), "9000000001")
        self.assertEqual(self.code(), "+91")
        self.assertTrue(self.js("return [...document.querySelectorAll('button')].some(b => b.innerText.trim() === 'Next')"))
        self.assert_safe()

    def test_email_login_has_no_country_code(self):
        open_replica(self.d, self.base, "password_form.html")
        r = sx.prefill(self.d, "guest@example.invalid", timeout=5)
        self.assertEqual(r["step"], "password_ready", r)
        self.assertEqual(self.js("return document.querySelector('input[name=account]').value"), "guest@example.invalid")
        self.assertEqual(self.clicks(), [])
        self.assertEqual(self.active(), ["input", "password", "password"])
        self.assert_safe()

    def test_captcha_is_left_alone(self):
        open_replica(self.d, self.base, "password_form.html?captcha=1")
        r = sx.prefill(self.d, "9000000001", timeout=5)
        self.assertEqual((r["ok"], r["step"]), (False, "captcha"), r)
        self.assertEqual(self.js("return document.querySelector('input[name=account]').value"), "")
        self.assert_safe()

    def test_safe_click_refuses_submit_next_and_code_buttons(self):
        open_replica(self.d, self.base, "otp_form.html")
        self.js("""document.body.insertAdjacentHTML('beforeend', '<button id=b1 type=button>Send code</button>' +
                   '<button id=b2 type=button>Get OTP</button><button id=b3 type=button>Sign in</button>')""")
        for css in ("#b1", "#b2", "#b3", "button[type=submit]"):
            for el in self.d.find_elements("css selector", css):
                with self.assertRaises(sx.UnsafePress, msg=css):
                    sx._safe_click(self.d, el)
        nxt = [b for b in self.d.find_elements("css selector", "button") if b.text.strip() == "Next"]
        self.assertTrue(nxt)
        with self.assertRaises(sx.UnsafePress):
            sx._safe_click(self.d, nxt[0])
        self.assertEqual(self.clicks(), [])

    def test_not_a_sign_in_page(self):
        self.d.get("data:text/html,<title>My orders</title><h1>My orders</h1>")
        r = sx.prefill(self.d, "9000000001", timeout=1)
        self.assertEqual((r["ok"], r["step"]), (False, "page_changed"), r)


if __name__ == "__main__":
    unittest.main()
