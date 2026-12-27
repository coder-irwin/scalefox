"""23 Dec 2026 (owner): Samsung sign-in pre-fill (automation/signin_prefill_samsung.py).
Replica pages in tests_data/signin_prefill/samsung/ are SYNTHETIC (rewritten 27 Dec 2026): small hand-written pages with
only the structure prefill() reads (the ID / password / code boxes, Next, the reCAPTCHA frames as seen on 23 Dec) and
made-up values. Served from 127.0.0.1 in headless Chrome; no store is contacted.
tests_data/signin_prefill/spy.js logs every click / submit / Enter so the tests prove nothing was pressed."""
import functools
import http.server
import os
import sys
import threading
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent)); sys.path.insert(0, str(Path(__file__).resolve().parent / "automation"))
import tests_support  # noqa: F401,E402
import signin_prefill_samsung as sp  # noqa: E402

DATA = Path(__file__).resolve().parent / "tests_data" / "signin_prefill"
FORBIDDEN = ("SUBMIT", "ENTER", "NEXT_PRESSED")


class _Quiet(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *args):  # noqa: D401
        pass


def serve(directory: Path):
    httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(_Quiet, directory=str(directory)))
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    return httpd


def spy_log(driver):
    return driver.execute_script("return JSON.parse(sessionStorage.getItem('spy') || '[]')")


def open_replica(driver, base: str, page: str):
    driver.get(f"{base}/{page}")
    driver.execute_script("sessionStorage.removeItem('spy')")
    end = time.time() + 5
    while time.time() < end and not driver.execute_script("return !!window.__spyLog"):
        time.sleep(0.05)


class NationalNumber(unittest.TestCase):
    def test_country_code_and_leading_zero_are_stripped(self):
        for login in ("9000000001", "+91 90000 00001", "+91-9000000001", "919000000001", "09000000001", " 90000-00001 "):
            self.assertEqual(sp.national_number(login), "9000000001", login)

    def test_email_kept_as_typed(self):
        self.assertEqual(sp.national_number(" guest@example.invalid "), "guest@example.invalid")

    def test_empty_login_types_nothing(self):
        r = sp.prefill(None, "")
        self.assertEqual((r["ok"], r["step"]), (False, "page_changed"))


@unittest.skipIf(os.environ.get("SKIP_BROWSER_TESTS"), "browser tests disabled")
class SamsungReplica(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from selenium import webdriver
        cls.httpd = serve(DATA)
        cls.base = f"http://127.0.0.1:{cls.httpd.server_address[1]}/samsung"
        o = webdriver.ChromeOptions(); o.add_argument("--headless=new"); o.add_argument("--window-size=1300,950")
        cls.d = webdriver.Chrome(options=o)

    @classmethod
    def tearDownClass(cls):
        cls.d.quit()
        cls.httpd.shutdown()

    def value(self, css):
        return self.d.execute_script("return document.querySelector(arguments[0]).value", css)

    def active(self):
        return self.d.execute_script("const a = document.activeElement; return [a.tagName.toLowerCase(), a.name, a.type]")

    def assert_nothing_pressed(self):
        log = spy_log(self.d)
        self.assertFalse([m for m in log if m in FORBIDDEN or m.startswith("click:")], log)

    def test_id_page_types_number_and_leaves_next_for_the_owner(self):
        open_replica(self.d, self.base, "id_page.html")
        r = sp.prefill(self.d, "+91 90000 00001", timeout=5)
        self.assertEqual((r["ok"], r["step"]), (True, "needs_next"), r)
        self.assertEqual(self.value("input#account"), "9000000001")
        self.assertEqual(self.active(), ["input", "account", "text"])
        self.assertIn("press Next yourself", r["detail"])
        self.assertIn("Phone number or email", r["store_words"])
        self.assert_nothing_pressed()
        # Next is enabled for the owner but was not pressed
        self.assertTrue(self.d.execute_script(
            "return [...document.querySelectorAll('button')].some(b => b.innerText.trim() === 'Next' && !b.disabled)"))

    def test_other_text_in_the_id_box_is_replaced(self):
        open_replica(self.d, self.base, "id_page.html")
        self.d.find_element("css selector", "input#account").send_keys("9000000001y")  # seen live: a stray key
        r = sp.prefill(self.d, "9000000001", timeout=5)
        self.assertEqual(r["step"], "needs_next")
        self.assertEqual(self.value("input#account"), "9000000001")
        self.assert_nothing_pressed()

    def test_password_page_gets_the_cursor(self):
        open_replica(self.d, self.base, "password_page.html")
        r = sp.prefill(self.d, "9000000001", timeout=5)
        self.assertEqual((r["ok"], r["step"]), (True, "password_ready"), r)
        self.assertEqual(self.active(), ["input", "password", "password"])
        self.assertEqual(self.value("input[name=password]"), "")  # nothing typed into it
        self.assert_nothing_pressed()

    def test_recaptcha_box_is_left_alone(self):
        open_replica(self.d, self.base, "captcha_after_next.html")
        r = sp.prefill(self.d, "9000000001", timeout=5)
        self.assertEqual((r["ok"], r["step"]), (False, "captcha"), r)
        self.assertEqual(self.value("input#account"), "")  # nothing typed under the captcha
        self.assert_nothing_pressed()

    def test_invisible_recaptcha_badge_is_not_a_captcha(self):
        open_replica(self.d, self.base, "id_page.html")
        self.assertTrue(self.d.execute_script("return [...document.querySelectorAll('iframe')].some(f => /size=invisible/"
                                              ".test(f.src))"))
        self.assertFalse(sp._captcha(self.d))

    def test_code_only_page_reports_otp_only(self):
        open_replica(self.d, self.base, "code_page.html")
        r = sp.prefill(self.d, "9000000001", timeout=5)
        self.assertEqual((r["ok"], r["step"]), (False, "otp_only"), r)
        self.assertEqual(self.value("input[name=otp]"), "")
        self.assert_nothing_pressed()

    def test_not_a_sign_in_page(self):
        open_replica(self.d, self.base, "signed_in_page.html")
        r = sp.prefill(self.d, "9000000001", timeout=1)
        self.assertEqual((r["ok"], r["step"]), (False, "page_changed"), r)
        self.assert_nothing_pressed()


if __name__ == "__main__":
    unittest.main()
