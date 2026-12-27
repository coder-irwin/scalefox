"""23 Dec 2026: OPPO sign-in pre-fill (automation/signin_prefill_oppo.py) on SYNTHETIC hand-written pages
(tests_data/signin_prefill/oppo/: the full-page sign-in start / Phone+password / verification-code views and the store
pop-up iframe's first view, holding only the structure prefill() reads, made-up values; hidden views are display:none).
Served from a local http.server to headless Chrome; no store is contacted. A small replica script (HARNESS, added to
every page and frame before it loads) does what the live widget did on 23 Dec: "Phone" opens the phone+password form,
"Use verification code" / "Continue with password" swap the forms, the region selector opens the country list. It
records every click, Enter key and form submit, so the tests prove nothing else was pressed.
The pop-up test puts popup_frame_start.html in iframe#heytap_popper_login-1 on a plain local page; after "Phone" the
frame shows the full-page phone form page (same widget markup; the pop-up's own phone view was seen live only)."""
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
import signin_prefill_oppo as sp  # noqa: E402
import tests_support  # noqa: E402,F401  (ReplicaServer)

SNAP = HERE / "tests_data" / "signin_prefill" / "oppo"
NUMBER = "9000000001"
CLICK_OK = {"phone", "continue with password", "+91", "+62", "india +91", "phone number", "password"}

HARNESS = r"""
(function () {
  const S = window.sessionStorage;
  const log = (k, v) => { const a = JSON.parse(S.getItem('__log') || '[]'); a.push([k, v]); S.setItem('__log', JSON.stringify(a)); };
  const norm = (s) => (s || '').replace(/\s+/g, ' ').trim();
  document.addEventListener('click', (e) => {
    const t = e.target.closest('[role=listitem], .uc-input-account-region, div[tabindex][aria-label], a, button, .uc-button, [role=button], input') || e.target;
    log('click', norm(t.innerText || t.getAttribute('aria-label') || t.placeholder || t.tagName).toLowerCase());
  }, true);
  document.addEventListener('submit', (e) => { log('submit', ''); e.preventDefault(); }, true);
  document.addEventListener('keydown', (e) => { if (e.key === 'Enter') log('enter', ''); }, true);
  HTMLFormElement.prototype.submit = function () { log('submit', ''); };
  HTMLFormElement.prototype.requestSubmit = function () { log('submit', ''); };
  const page = location.pathname.split('/').pop();
  const go = (p) => setTimeout(() => { location.href = p; }, 300);
  const byText = (sel, t) => [...document.querySelectorAll(sel)].filter(e => norm(e.innerText) === t);
  window.addEventListener('DOMContentLoaded', () => {
    if (S.getItem('captcha') && page !== 'orders.html' && page !== 'popup_host.html') {
      const f = document.createElement('iframe');
      f.src = 'data:text/html,<p>recaptcha/api2/bframe</p>'; f.style.cssText = 'width:400px;height:400px';
      document.body.appendChild(f);
    }
    if (page === 'full_start.html' || page === 'popup_frame_start.html') {
      const ph = document.querySelector('div[tabindex][aria-label="Phone"]');
      if (S.getItem('drop_phone')) ph.remove(); else ph.addEventListener('click', () => go('full_phone_password.html'));
    }
    if (page === 'full_phone_password.html') {
      byText('a', 'Use verification code').forEach(a => a.addEventListener('click', () => go('full_code_mode.html')));
    }
    if (page === 'full_code_mode.html') {
      byText('a', 'Continue with password').forEach(a => {
        if (S.getItem('drop_continue')) a.remove(); else a.addEventListener('click', () => go('full_phone_password.html'));
      });
    }
    for (const r of document.querySelectorAll('.uc-input-account-region')) {
      r.querySelector('span').textContent = S.getItem('oppo_region') || '+91';
      r.addEventListener('click', () => {
        const list = document.createElement('div'); list.className = 'region-list';
        list.innerHTML = '<div>Select country/region</div><a class="colorui-list-item" role="listitem"><div>Indonesia</div><div>+62</div></a>' +
                         '<a class="colorui-list-item" role="listitem"><div>India</div><div>+91</div></a>';
        document.body.appendChild(list);
        for (const a of list.querySelectorAll('a')) a.addEventListener('click', () => {
          const code = a.querySelectorAll('div')[1].textContent; S.setItem('oppo_region', code);
          document.querySelectorAll('.uc-input-account-region span').forEach(s => { s.textContent = code; }); list.remove(); });
      });
    }
  });
})();
"""

POPUP_HOST = ("<html><body><h1>OPPO store</h1><p>Orders</p><iframe id='heytap_popper_login-1' src='popup_frame_start.html'"
              " style='width:900px;height:820px'></iframe></body></html>")
ID_NEXT = ("<html><body><p>Sign in</p><input type='tel' placeholder='Phone number'>"
           "<div class='uc-button' role='button'>Next</div></body></html>")
ORDERS = "<html><body><h1>Order history</h1><p>No orders yet</p></body></html>"


class _Quiet(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *a):  # noqa: D401
        pass


@unittest.skipIf(os.environ.get("SKIP_BROWSER_TESTS"), "browser tests disabled")
class OppoPrefillTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from selenium import webdriver
        cls.tmp = tempfile.TemporaryDirectory()
        root = Path(cls.tmp.name)
        for f in SNAP.glob("*.html"):
            shutil.copy(f, root / f.name)
        (root / "popup_host.html").write_text(POPUP_HOST)
        (root / "id_next.html").write_text(ID_NEXT)
        (root / "orders.html").write_text(ORDERS)
        cls.srv = tests_support.ReplicaServer(("127.0.0.1", 0), functools.partial(_Quiet, directory=str(root)))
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
        self.d.switch_to.default_content()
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

    JS_STATE = ("const v = (e) => e && e.getBoundingClientRect().width > 0;"
                "const tel = [...document.querySelectorAll('input[type=tel]')].find(e => v(e) && !/code/i.test(e.placeholder));"
                "const a = document.activeElement;"
                "return {tel: tel ? tel.value : null, focused: !!a && a.type === 'password' && v(a),"
                " region: [...document.querySelectorAll('.uc-input-account-region')].filter(v).map(e => e.innerText.trim())[0]};")

    def page_state(self):
        return self.d.execute_script(self.JS_STATE)

    # --- the live flow on the full page: start -> Phone -> number typed -> cursor in Password ------------------------
    def test_full_page_start_to_password_ready(self):
        self.open("full_start.html")
        r = sp.prefill(self.d, "+91 90000 00001", wait_s=10)
        self.assertTrue(r["ok"], r); self.assertEqual(r["step"], "password_ready", r); self.assertFalse(r["frame"])
        st = self.page_state()
        self.assertEqual(st["tel"], NUMBER); self.assertTrue(st["focused"]); self.assertEqual(st["region"], "+91")
        log = self.assert_nothing_submitted()
        self.assertIn(["click", "phone"], log)
        self.assertNotIn(["click", "sign in"], log); self.assertNotIn(["click", "get code"], log)

    def test_code_form_is_switched_back_to_password(self):
        self.open("full_code_mode.html")
        r = sp.prefill(self.d, NUMBER, wait_s=10)
        self.assertEqual(r["step"], "password_ready", r)
        st = self.page_state()
        self.assertEqual(st["tel"], NUMBER); self.assertTrue(st["focused"])
        log = self.assert_nothing_submitted()
        self.assertIn(["click", "continue with password"], log); self.assertNotIn(["click", "get code"], log)

    def test_phone_form_already_open(self):
        self.open("full_phone_password.html")
        r = sp.prefill(self.d, "09000000001", wait_s=8)
        self.assertEqual(r["step"], "password_ready", r)
        self.assertEqual(self.page_state()["tel"], NUMBER)
        self.assertNotIn(["click", "phone"], self.assert_nothing_submitted())

    def test_wrong_region_is_switched_to_india(self):
        self.open("full_start.html", oppo_region="+62")
        r = sp.prefill(self.d, NUMBER, wait_s=10)
        self.assertEqual(r["step"], "password_ready", r)
        st = self.page_state()
        self.assertEqual(st["region"], "+91"); self.assertEqual(st["tel"], NUMBER); self.assertTrue(st["focused"])
        log = self.assert_nothing_submitted()
        self.assertIn(["click", "+62"], log); self.assertIn(["click", "india +91"], log)

    def test_store_popup_iframe(self):
        self.open("popup_host.html")
        r = sp.prefill(self.d, NUMBER, wait_s=12)
        self.assertEqual(r["step"], "password_ready", r); self.assertTrue(r["frame"])
        self.assertEqual(self.d.execute_script("return document.activeElement.id"), "heytap_popper_login-1")
        self.d.switch_to.frame(self.d.find_element("css selector", "#heytap_popper_login-1"))
        st = self.page_state()
        self.assertEqual(st["tel"], NUMBER); self.assertTrue(st["focused"])
        log = self.assert_nothing_submitted()
        self.d.switch_to.default_content()
        self.assertIn(["click", "phone"], log)

    # --- no password option / captcha / not a sign-in page / Next ----------------------------------------------------
    def test_otp_only_when_code_form_has_no_password_link(self):
        self.open("full_code_mode.html", drop_continue=1)
        r = sp.prefill(self.d, NUMBER, wait_s=8)
        self.assertFalse(r["ok"]); self.assertEqual(r["step"], "otp_only", r)
        self.assertEqual(self.log(), []); self.assertEqual(r["typed"], "")
        self.assertIn("Get code", r["store_words"])

    def test_otp_only_when_no_phone_option(self):
        self.open("full_start.html", drop_phone=1)
        r = sp.prefill(self.d, NUMBER, wait_s=8)
        self.assertEqual(r["step"], "otp_only", r)
        self.assertEqual(self.log(), [])

    def test_captcha_stops_before_anything(self):
        self.open("full_start.html", captcha=1)
        r = sp.prefill(self.d, NUMBER, wait_s=8)
        self.assertEqual(r["step"], "captcha", r)
        self.assertEqual(self.log(), [])

    def test_signed_in_page_is_page_changed(self):
        self.open("orders.html")
        r = sp.prefill(self.d, NUMBER, wait_s=3)
        self.assertEqual(r["step"], "page_changed", r)
        self.assertEqual(self.log(), [])

    def test_id_and_next_only_types_but_never_presses_next(self):
        self.open("id_next.html")
        r = sp.prefill(self.d, NUMBER, wait_s=6)
        self.assertEqual(r["step"], "needs_next", r)
        self.assertEqual(self.d.execute_script("return document.querySelector('input[type=tel]').value"), NUMBER)
        self.assertNotIn(["click", "next"], self.assert_nothing_submitted())

    def test_bad_login_types_nothing(self):
        self.open("full_start.html")
        for bad in ("", "12345", "+1 4155550100", "90000\n00001"):
            self.assertEqual(sp.prefill(self.d, bad, wait_s=2)["step"], "bad_login", bad)
        self.assertEqual(self.log(), [])


class OppoPrefillUnitTests(unittest.TestCase):
    def test_normalise_login(self):
        for raw in ("9000000001", "+919000000001", "+91 90000 00001", "919000000001", "09000000001"):
            self.assertEqual(sp.normalise_login(raw), ("phone", NUMBER), raw)

    def test_press_refuses_anything_not_allow_listed(self):
        class El:
            def __init__(self, text): self.text, self.tag_name, self.clicked = text, "div", False
            def get_attribute(self, _): return ""
            def click(self): self.clicked = True
        for words in ("Sign in", "Sign in with Google", "Google", "Get code", "Create", "Forgot password?",
                      "Use verification code", "Agree and continue", "Next", "Continue"):
            el = El(words)
            with self.assertRaises(PermissionError):
                sp._press(None, el)
            self.assertFalse(el.clicked, words)
        for words in ("Phone", "Continue with password", "India +91"):
            el = El(words); sp._press(None, el); self.assertTrue(el.clicked, words)


if __name__ == "__main__":
    unittest.main()
