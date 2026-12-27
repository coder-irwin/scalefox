"""23 Dec 2026: vivo sign-in pre-fill (automation/signin_prefill_vivo.py) on SYNTHETIC hand-written pages
(tests_data/signin_prefill/vivo/: the structure of passport.vivo.com #/loginPre and #/loginByPassword that prefill reads,
all values made up). Served from a local http.server to headless Chrome; no
store is contacted. A small replica script (HARNESS, added to every page before it loads) does what the live page did
on 23 Dec: "Password sign-in" opens the password form, typing digits shows the "+91" selector, the selector opens the
country list. It also records every click, Enter key and form submit, so the tests prove nothing else was pressed."""
import functools
import http.server
import json
import os
import shutil
import socketserver
import sys
import tempfile
import threading
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE)); sys.path.insert(0, str(HERE / "automation"))
import signin_prefill_vivo as sp  # noqa: E402
import tests_support  # noqa: E402,F401  (ReplicaServer)

SNAP = HERE / "tests_data" / "signin_prefill" / "vivo"
NUMBER = "9000000001"
# Everything prefill may click: the method switch, the code selector + India row, and the two boxes.
CLICK_OK = {"password sign-in", "+91", "+86", "india +91", "phone number/email", "password"}

HARNESS = r"""
(function () {
  const S = window.sessionStorage;
  const log = (k, v) => { const a = JSON.parse(S.getItem('__log') || '[]'); a.push([k, v]); S.setItem('__log', JSON.stringify(a)); };
  const norm = (s) => (s || '').replace(/\s+/g, ' ').trim();
  document.addEventListener('click', (e) => {
    const t = e.target.closest('.country-item, .code-item, .check-way, .google-btn, a, button, [role=button], input') || e.target;
    log('click', norm(t.innerText || t.getAttribute('aria-label') || t.placeholder || t.tagName).toLowerCase());
  }, true);
  document.addEventListener('submit', (e) => { log('submit', ''); e.preventDefault(); }, true);
  document.addEventListener('keydown', (e) => { if (e.key === 'Enter') log('enter', ''); }, true);
  HTMLFormElement.prototype.submit = function () { log('submit', ''); };
  HTMLFormElement.prototype.requestSubmit = function () { log('submit', ''); };
  const page = location.pathname.split('/').pop();
  const loaded = Date.now();
  window.addEventListener('DOMContentLoaded', () => {
    if (S.getItem('captcha')) {
      const c = document.getElementById('vivo-captcha'); if (!c) return;
      c.innerHTML = '<div style="width:320px;height:160px;background:#ddd">Drag the slider to fit the puzzle</div>';
      c.style.cssText = 'display:block;width:320px;height:160px';
    }
    if (page === 'loginpre.html') {
      for (const w of document.querySelectorAll('.check-way')) {
        if (norm(w.innerText) === 'Password sign-in') {
          if (S.getItem('drop_password')) { w.remove(); continue; }
          w.addEventListener('click', () => {
            if (S.getItem('slow') && Date.now() - loaded < 1500) return;   // the #/login -> #/loginPre redirect not over
            const n = Number(S.getItem('ignored') || 0);                  // 23 Dec live: 3 presses not taken
            if (n < Number(S.getItem('ignore_n') || 0)) { S.setItem('ignored', n + 1); return; }
            setTimeout(() => { location.href = 'login_by_password.html'; }, 300);
          });
        }
      }
    }
    if (page === 'login_by_password.html') {
      const box = document.querySelector('input[placeholder="Phone number/Email"]');
      box.addEventListener('input', () => {   // 23 Dec live: the form was once re-drawn just after typing
        if (S.getItem('wipe_once') && box.value.length === 10 && !S.getItem('wiped')) {
          S.setItem('wiped', 1); setTimeout(() => { const fresh = box.cloneNode(true); fresh.value = ''; box.replaceWith(fresh); }, 150);
        }
        const wrap = box.closest('.email-box, .phone-box');
        if (/^\d+$/.test(box.value) && !document.querySelector('.phone-code')) {
          wrap.className = 'phone-box';
          const pc = document.createElement('div'); pc.className = 'phone-code';
          pc.innerHTML = '<span tabindex="0" role="button" class="code-item">' + (S.getItem('vivo_code') || '+91') + '</span><em class="icon-arrow-down"></em>';
          wrap.insertBefore(pc, wrap.firstChild);
          pc.querySelector('.code-item').addEventListener('click', () => {
            if (document.querySelector('.country-list-box')) { document.querySelector('.country-list-box').remove(); return; }
            const list = document.createElement('div'); list.className = 'country-list-box';
            list.innerHTML = '<div class="country-list"><div class="country-item"><span>China</span> <span>+86</span></div>' +
                             '<div class="country-item"><span>India</span> <span>+91</span></div></div>';
            wrap.appendChild(list);
            for (const it of list.querySelectorAll('.country-item')) it.addEventListener('click', () => {
              pc.querySelector('.code-item').textContent = it.querySelectorAll('span')[1].textContent; list.remove(); });
          });
        }
      });
    }
  });
})();
"""

class _Quiet(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *a):  # noqa: D401
        pass


ID_NEXT = ("<html><body><div class='title'>Account sign-in</div><input type='text' placeholder='Phone number/Email'>"
           "<button type='button'>Next</button></body></html>")
ORDERS = "<html><body><h1>My Orders</h1><p>No orders yet</p></body></html>"


@unittest.skipIf(os.environ.get("SKIP_BROWSER_TESTS"), "browser tests disabled")
class VivoPrefillTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from selenium import webdriver
        cls.tmp = tempfile.TemporaryDirectory()
        root = Path(cls.tmp.name)
        for f in SNAP.glob("*.html"):
            shutil.copy(f, root / f.name)
        (root / "id_next.html").write_text(ID_NEXT)
        (root / "orders.html").write_text(ORDERS)
        handler = functools.partial(_Quiet, directory=str(root))
        cls.srv = tests_support.ReplicaServer(("127.0.0.1", 0), handler)
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()
        cls.base = f"http://127.0.0.1:{cls.srv.server_address[1]}"
        o = webdriver.ChromeOptions(); o.add_argument("--headless=new"); o.add_argument("--window-size=1300,950")
        cls.d = webdriver.Chrome(options=o)
        cls.d.set_page_load_timeout(30)
        cls.d.execute_cdp_cmd("Page.addScriptToEvaluateOnNewDocument", {"source": HARNESS})

    @classmethod
    def tearDownClass(cls):
        cls.d.quit(); cls.srv.shutdown(); cls.srv.server_close(); cls.tmp.cleanup()

    def open(self, page, **flags):
        self.d.get(f"{self.base}/orders.html")
        self.d.execute_script("sessionStorage.clear(); for (const [k, v] of Object.entries(arguments[0])) "
                              "sessionStorage.setItem(k, v);", {k: str(v) for k, v in flags.items()})
        self.d.get(f"{self.base}/{page}")

    def log(self):
        return json.loads(self.d.execute_script("return sessionStorage.getItem('__log') || '[]'"))

    def assert_nothing_submitted(self):
        log = self.log()
        self.assertFalse([k for k, _ in log if k in ("submit", "enter")], log)
        bad = [v for k, v in log if k == "click" and v not in CLICK_OK]
        self.assertFalse(bad, f"pressed something other than a switch / box: {bad}")
        return log

    def id_value(self):
        return self.d.execute_script("return document.querySelector('input[placeholder=\"Phone number/Email\"]').value")

    def assert_password_focused(self):
        self.assertTrue(self.d.execute_script(
            "const a = document.activeElement; return a && a.type === 'password' && a.placeholder === 'Password';"))

    # --- the live flow: loginPre -> Password sign-in -> number typed -> cursor in Password ---------------------------
    def test_loginpre_to_password_ready(self):
        self.open("loginpre.html")
        r = sp.prefill(self.d, "+91 90000 00001", wait_s=10)
        self.assertTrue(r["ok"], r); self.assertEqual(r["step"], "password_ready", r)
        self.assertEqual(self.id_value(), NUMBER)                         # +91 stripped: the page has its own selector
        self.assertEqual(self.d.execute_script("return document.querySelector('.code-item').textContent"), "+91")
        self.assert_password_focused()
        log = self.assert_nothing_submitted()
        self.assertIn(["click", "password sign-in"], log)
        self.assertNotIn(["click", "sign in"], log)
        self.assertIn("+91 9000000001", r["detail"]); self.assertEqual(r["typed"], NUMBER)

    def test_password_form_already_open(self):
        self.open("login_by_password.html")
        r = sp.prefill(self.d, "09000000001", wait_s=8)
        self.assertEqual(r["step"], "password_ready", r)
        self.assertEqual(self.id_value(), NUMBER)
        self.assert_password_focused()
        self.assertNotIn(["click", "password sign-in"], self.assert_nothing_submitted())

    def test_box_with_old_text_is_replaced(self):
        self.open("login_by_password.html")
        self.d.execute_script("const b = document.querySelector('input[placeholder=\"Phone number/Email\"]');"
                              "b.value = '12345'; b.dispatchEvent(new Event('input'));")
        r = sp.prefill(self.d, "919000000001", wait_s=8)
        self.assertEqual(r["step"], "password_ready", r)
        self.assertEqual(self.id_value(), NUMBER)

    def test_wrong_country_code_is_switched_to_india(self):
        self.open("loginpre.html", vivo_code="+86")
        r = sp.prefill(self.d, NUMBER, wait_s=10)
        self.assertEqual(r["step"], "password_ready", r)
        self.assertEqual(self.d.execute_script("return document.querySelector('.code-item').textContent"), "+91")
        log = self.assert_nothing_submitted()
        self.assertIn(["click", "+86"], log); self.assertIn(["click", "india +91"], log)
        self.assert_password_focused()

    def test_press_retried_when_redirect_not_settled(self):
        self.open("loginpre.html", slow=1)
        r = sp.prefill(self.d, NUMBER, wait_s=12)
        self.assertEqual(r["step"], "password_ready", r)
        self.assertGreaterEqual([v for k, v in self.log() if k == "click"].count("password sign-in"), 1)
        self.assert_nothing_submitted()

    def test_presses_again_when_first_three_presses_are_not_taken(self):
        self.open("loginpre.html", ignore_n=3)          # what happened once live on 23 Dec (route stayed #/loginPre)
        r = sp.prefill(self.d, NUMBER, wait_s=20)
        self.assertEqual(r["step"], "password_ready", r)
        self.assertEqual([v for k, v in self.log() if k == "click"].count("password sign-in"), 4)
        self.assert_password_focused()
        self.assert_nothing_submitted()

    def test_number_typed_again_when_form_is_redrawn(self):
        self.open("login_by_password.html", wipe_once=1)
        r = sp.prefill(self.d, NUMBER, wait_s=10)
        self.assertEqual(r["step"], "password_ready", r)
        self.assertEqual(self.d.execute_script("return sessionStorage.getItem('wiped')"), "1")
        self.assertEqual(self.id_value(), NUMBER)
        self.assert_password_focused()
        self.assert_nothing_submitted()

    def test_email_login_typed_as_is(self):
        self.open("loginpre.html")
        r = sp.prefill(self.d, "someone@example.com", wait_s=10)
        self.assertEqual(r["step"], "password_ready", r)
        self.assertEqual(self.id_value(), "someone@example.com")
        self.assertFalse(self.d.execute_script("return !!document.querySelector('.phone-code')"))
        self.assert_password_focused()
        self.assert_nothing_submitted()

    # --- no password option / captcha / not a sign-in page / Next ----------------------------------------------------
    def test_otp_only_when_no_password_option(self):
        self.open("loginpre.html", drop_password=1)
        r = sp.prefill(self.d, NUMBER, wait_s=8)
        self.assertFalse(r["ok"]); self.assertEqual(r["step"], "otp_only", r)
        self.assertIn("Sign in with email verification code", r["store_words"])
        self.assertEqual(self.log(), [])                                   # nothing pressed, nothing typed
        self.assertEqual(r["typed"], "")

    def test_captcha_stops_before_anything(self):
        self.open("loginpre.html", captcha=1)
        r = sp.prefill(self.d, NUMBER, wait_s=8)
        self.assertEqual(r["step"], "captcha", r)
        self.assertEqual(self.log(), [])

    def test_signed_in_page_is_page_changed(self):
        self.open("orders.html")
        r = sp.prefill(self.d, NUMBER, wait_s=3)
        self.assertEqual(r["step"], "page_changed", r)
        self.assertIn("already be signed in", r["detail"])
        self.assertEqual(self.log(), [])

    def test_id_and_next_only_types_but_never_presses_next(self):
        self.open("id_next.html")
        r = sp.prefill(self.d, NUMBER, wait_s=6)
        self.assertEqual(r["step"], "needs_next", r)
        self.assertEqual(self.id_value(), NUMBER)
        self.assertNotIn(["click", "next"], self.assert_nothing_submitted())

    def test_bad_login_types_nothing(self):
        self.open("loginpre.html")
        for bad in ("", "12345", "+1 4155550100", "90000\n00001"):
            r = sp.prefill(self.d, bad, wait_s=2)
            self.assertEqual(r["step"], "bad_login", (bad, r))
        self.assertEqual(self.log(), [])


class VivoPrefillUnitTests(unittest.TestCase):
    def test_normalise_login(self):
        for raw in ("9000000001", "+919000000001", "+91 90000 00001", "919000000001", "09000000001", "90000-00001"):
            self.assertEqual(sp.normalise_login(raw), ("phone", NUMBER), raw)
        self.assertEqual(sp.normalise_login("a.b@rediffmail.com"), ("email", "a.b@rediffmail.com"))
        self.assertEqual(sp.normalise_login("+44 7700900123")[0], "")

    def test_press_refuses_anything_not_allow_listed(self):
        class El:
            def __init__(self, text): self.text, self.tag_name, self.clicked = text, "div", False
            def get_attribute(self, _): return ""
            def click(self): self.clicked = True
        for words in ("Sign in", "Sign in with Google authorization", "Sign in with email verification code",
                      "Create vivo account", "Forgot password?", "Next", "Get code"):
            el = El(words)
            with self.assertRaises(PermissionError):
                sp._press(None, el)
            self.assertFalse(el.clicked, words)
        el = El("Password sign-in"); sp._press(None, el); self.assertTrue(el.clicked)


if __name__ == "__main__":
    unittest.main()
