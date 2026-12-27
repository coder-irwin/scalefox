"""24 Dec 2026: Apple sign-in pre-fill (automation/signin_prefill_apple.py) on a SYNTHETIC copy of the idmsa sign-in
iframe's structure (tests_data/signin_prefill/apple/apple_signin_frame.html, hand-written 27 Dec 2026: only the ids,
classes and labels the module reads, following the frame seen live on 24 Dec 2026; the collapsed password wrapper keeps
height:0;overflow:hidden as on the live page). Served from a local http.server to headless Chrome; no store is contacted.
The store-page case puts the page in iframe#aid-auth-widget-iFrame served from a DIFFERENT origin (localhost vs
127.0.0.1), like secure7.store.apple.com -> idmsa.apple.com. A replica script (HARNESS, added to every page and frame)
does what the live widget did on 24 Dec: typing enables the arrow button#sign-in; the arrow (if ever pressed) would
reveal the password box. It records every click, Enter key and form submit, so the tests prove prefill() typed the
Apple ID, typed no password and pressed nothing (Remember me is the only box it may tick)."""
import functools
import http.server
import json
import os
import socketserver
import sys
import tempfile
import threading
import types
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE)); sys.path.insert(0, str(HERE / "automation"))
import signin_prefill_apple as sp  # noqa: E402

SNAP = HERE / "tests_data" / "signin_prefill" / "apple" / "apple_signin_frame.html"
EMAIL = "test.example@gmail.com"

HARNESS = r"""
(function () {
  const S = window.sessionStorage;
  const log = (k, v) => { const a = JSON.parse(S.getItem('__log') || '[]'); a.push([k, v]); S.setItem('__log', JSON.stringify(a)); };
  const norm = s => (s || '').replace(/\s+/g, ' ').trim();
  document.addEventListener('click', e => {
    const t = e.target.closest('button, a, input, label, [role=button]') || e.target;
    log('click', (t.id || norm(t.innerText || t.getAttribute('aria-label') || t.tagName)).toLowerCase());
  }, true);
  document.addEventListener('submit', e => { log('submit', ''); e.preventDefault(); }, true);
  document.addEventListener('keydown', e => { if (e.key === 'Enter') log('enter', ''); }, true);
  document.addEventListener('keyup', e => { if (e.key === 'Enter') log('enter', ''); }, true);
  HTMLFormElement.prototype.submit = function () { log('submit', ''); };
  HTMLFormElement.prototype.requestSubmit = function () { log('submit', ''); };
  const page = location.pathname.split('/').pop();
  window.addEventListener('DOMContentLoaded', () => {
    if (page !== 'apple_signin_frame.html') return;
    const q = new URLSearchParams(location.search);
    const on = k => q.get(k) === '1';
    const acct = document.getElementById('account_name_text_field');
    const pwd = document.getElementById('password_text_field');
    const btn = document.getElementById('sign-in');
    const form = document.getElementById('sign_in_form');
    const showPwd = () => { form.classList.remove('hide-password'); pwd.closest('.password').removeAttribute('aria-hidden');
                            pwd.parentElement.style.cssText = ''; };
    acct.addEventListener('input', () => { btn.disabled = !acct.value; btn.classList.toggle('disable', !acct.value); });
    btn.addEventListener('click', () => { log('arrow', ''); showPwd(); });
    if (on('pw_shown')) showPwd();
    if (on('drop_keys')) {  // 24 Dec live: a covered window dropped every key press into the frame
      for (const t of ['keydown', 'keypress']) acct.addEventListener(t, e => { if (e.key !== 'Unidentified') e.preventDefault(); }, true);
    }
    if (q.get('prefilled')) acct.value = q.get('prefilled');
    if (on('remember_on')) document.getElementById('remember-me').checked = true;
    if (on('no_remember')) document.querySelector('.si-remember-password').remove();
    if (on('decoys')) {
      const d = document.createElement('div');
      d.innerHTML = '<input type=checkbox id=terms><label for=terms>I agree to the Terms and Conditions</label>' +
                    '<label><input type=checkbox id=news> Send me Apple news and offers</label>';
      document.body.appendChild(d);
    }
    if (on('captcha')) {
      const f = document.createElement('iframe'); f.title = 'captcha'; f.style.cssText = 'width:400px;height:300px';
      document.body.appendChild(f);
    }
    if (on('code_page')) {
      document.body.innerHTML = '<h1>Two-Factor Authentication</h1><p>Enter the verification code sent to your device.</p>' +
        [0,1,2,3,4,5].map(i => '<input type=tel maxlength=1 id=char' + i + ' class="form-security-code-input">').join('');
    }
  });
})();
"""

HOST = ("<html><head><title>Sign in - Apple (IN)</title></head><body><h1>Store</h1><div id=signin-host>"
        "<iframe id='aid-auth-widget-iFrame' name='aid-auth-widget' title='Sign In to your Apple Account' "
        "src='{src}' style='width:640px;height:480px'></iframe></div><p>Need some help?</p></body></html>")
ORDERS = "<html><body><h1>Your Account</h1><p>Orders</p></body></html>"


class _Quiet(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *a):  # noqa: D401
        pass


@unittest.skipIf(os.environ.get("SKIP_BROWSER_TESTS"), "browser tests disabled")
class ApplePrefillTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from selenium import webdriver
        cls.tmp = tempfile.TemporaryDirectory()
        root = Path(cls.tmp.name)
        # the replica script goes inline at the top of the frame page: a CDP new-document script does not reach a
        # cross-origin (out-of-process) iframe, and the spy must run inside the frame to see every click / key
        html = SNAP.read_text()
        head = html.index("<head")
        head = html.index(">", head) + 1
        (root / SNAP.name).write_text(html[:head] + "<script>" + HARNESS + "</script>" + html[head:])
        (root / "orders.html").write_text(ORDERS)
        # threaded: Chrome keeps idle pre-connections to the second origin open, which stalls a one-thread server
        socketserver.ThreadingTCPServer.daemon_threads = True
        cls.srv = socketserver.ThreadingTCPServer(("127.0.0.1", 0), functools.partial(_Quiet, directory=str(root)))
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()
        cls.port = cls.srv.server_address[1]
        cls.root = root
        o = webdriver.ChromeOptions(); o.add_argument("--headless=new"); o.add_argument("--window-size=1300,950")
        o.add_argument("--site-per-process")  # the iframe runs in its own process, as idmsa.apple.com does live
        cls.d = webdriver.Chrome(options=o)
        cls.d.set_page_load_timeout(30)

    @classmethod
    def tearDownClass(cls):
        cls.d.quit(); cls.srv.shutdown(); cls.srv.server_close(); cls.tmp.cleanup()

    # --- helpers ---
    def frame_url(self, **flags):
        q = "&".join(f"{k}={v}" for k, v in flags.items())
        return f"http://localhost:{self.port}/{SNAP.name}" + (f"?{q}" if q else "")

    def open_store_page(self, **flags):
        """Store page on 127.0.0.1 holding the Apple ID frame from localhost (cross-origin, like idmsa)."""
        ApplePrefillTests._n = getattr(ApplePrefillTests, "_n", 0) + 1
        name = f"host{self._n}.html"  # a new name each time: Chrome caches a re-written host.html
        (self.root / name).write_text(HOST.format(src=self.frame_url(**flags)))
        self.d.switch_to.default_content()
        self.d.get(f"http://127.0.0.1:{self.port}/{name}")
        self._clear_frame_log()

    def open_direct(self, **flags):
        self.d.switch_to.default_content()
        self.d.get(self.frame_url(**flags))
        self.d.execute_script("sessionStorage.removeItem('__log')")

    def _clear_frame_log(self):
        fr = self.d.find_elements("css selector", "iframe#aid-auth-widget-iFrame")
        if fr:
            self.d.switch_to.frame(fr[0]); self.d.execute_script("sessionStorage.removeItem('__log')")
            self.d.switch_to.default_content()

    def in_widget(self, js):
        self.d.switch_to.default_content()
        fr = self.d.find_elements("css selector", "iframe#aid-auth-widget-iFrame")
        if fr:
            self.d.switch_to.frame(fr[0])
        try:
            return self.d.execute_script(js)
        finally:
            self.d.switch_to.default_content()

    def widget(self):
        return self.in_widget("""const g = id => document.getElementById(id);
          return {acct: g('account_name_text_field') ? g('account_name_text_field').value : null,
                  pwd: g('password_text_field') ? g('password_text_field').value : null,
                  active: document.activeElement ? document.activeElement.id : '',
                  remember: g('remember-me') ? g('remember-me').checked : null,
                  terms: g('terms') ? g('terms').checked : null, news: g('news') ? g('news').checked : null,
                  codes: [...document.querySelectorAll('input[id^=char]')].map(e => e.value).join(''),
                  log: JSON.parse(sessionStorage.getItem('__log') || '[]')};""")

    def assert_nothing_pressed(self, w):
        bad = [e for e in w["log"] if e[0] in ("submit", "enter", "arrow")
               or (e[0] == "click" and e[1] not in ("remember-me",))]
        self.assertEqual(bad, [], w["log"])
        self.assertEqual(w["pwd"] or "", "", "a password was typed")

    # --- tests ---
    def test_spy_is_live_inside_the_frame(self):
        """Control: the replica spy in the cross-origin frame does record a press and Enter (so the 'nothing pressed'
        checks below are not empty by accident)."""
        self.open_store_page()
        self.d.switch_to.frame(self.d.find_element("css selector", "iframe#aid-auth-widget-iFrame"))
        from selenium.webdriver.common.keys import Keys
        box = self.d.find_element("id", "account_name_text_field")
        box.send_keys("x@y.com"); box.send_keys(Keys.ENTER)
        self.d.find_element("id", "sign-in").click()
        self.d.switch_to.default_content()
        log = self.widget()["log"]
        self.assertIn(["arrow", ""], log); self.assertIn(["enter", ""], log); self.assertIn(["click", "sign-in"], log)

    def test_store_page_iframe_email_typed_arrow_not_pressed(self):
        self.open_store_page()
        r = sp.prefill(self.d, EMAIL, wait_s=8)
        self.assertEqual(r["step"], "needs_next", r)
        self.assertTrue(r["ok"]); self.assertTrue(r["frame"]); self.assertEqual(r["store"], "apple")
        self.assertIn("arrow", r["note"]); self.assertIn("NOT pressed", r["detail"])
        w = self.widget()
        self.assertEqual(w["acct"], EMAIL)
        self.assertEqual(w["active"], "account_name_text_field")
        self.assertTrue(w["remember"]); self.assertEqual(r["remember"], "ticked")
        self.assert_nothing_pressed(w)
        # the driver is handed back on the top document
        self.assertEqual(self.d.execute_script("return location.hostname"), "127.0.0.1")

    def test_dropped_key_presses_fall_back_to_text_insertion(self):
        self.open_store_page(drop_keys=1)
        r = sp.prefill(self.d, EMAIL, wait_s=8)
        self.assertEqual(r["step"], "needs_next", r); self.assertEqual(r["typed_by"], "insert")
        w = self.widget()
        self.assertEqual(w["acct"], EMAIL)  # typed once, not doubled
        self.assertTrue(self.in_widget("return !document.getElementById('sign-in').disabled"))  # the form saw it
        self.assert_nothing_pressed(w)

    def test_password_still_collapsed_after_prefill(self):
        self.open_store_page()
        sp.prefill(self.d, EMAIL, wait_s=8)
        hidden = self.in_widget("return document.getElementById('sign_in_form').classList.contains('hide-password')")
        self.assertTrue(hidden)  # prefill never revealed the password step (that needs Apple's arrow)

    def test_direct_idmsa_page(self):
        self.open_direct()
        r = sp.prefill(self.d, EMAIL, wait_s=8)
        self.assertEqual(r["step"], "needs_next", r); self.assertFalse(r["frame"])
        w = self.widget()
        self.assertEqual(w["acct"], EMAIL); self.assertTrue(w["remember"])
        self.assert_nothing_pressed(w)

    def test_password_box_showing_cursor_goes_there(self):
        self.open_store_page(pw_shown=1)
        r = sp.prefill(self.d, EMAIL, wait_s=8)
        self.assertEqual(r["step"], "password_ready", r)
        w = self.widget()
        self.assertEqual(w["acct"], EMAIL); self.assertEqual(w["active"], "password_text_field")
        self.assert_nothing_pressed(w)

    def test_remembered_same_id_not_retyped(self):
        self.open_store_page(pw_shown=1, prefilled=EMAIL.upper())
        r = sp.prefill(self.d, EMAIL, wait_s=8)
        self.assertEqual(r["step"], "password_ready", r); self.assertEqual(r["typed"], "")
        w = self.widget()
        self.assertEqual(w["acct"], EMAIL.upper()); self.assertEqual(w["active"], "password_text_field")
        self.assert_nothing_pressed(w)

    def test_other_id_in_box_is_replaced(self):
        self.open_store_page(prefilled="someone.else@icloud.com")
        r = sp.prefill(self.d, EMAIL, wait_s=8)
        self.assertEqual(r["step"], "needs_next", r)
        self.assertEqual(self.widget()["acct"], EMAIL)

    def test_remember_already_ticked_stays_ticked(self):
        self.open_store_page(remember_on=1)
        r = sp.prefill(self.d, EMAIL, wait_s=8)
        self.assertEqual(r["remember"], "already")
        w = self.widget()
        self.assertTrue(w["remember"])
        self.assertNotIn(["click", "remember-me"], w["log"])  # a click would have unticked it

    def test_only_remember_me_is_ticked(self):
        self.open_store_page(decoys=1)
        sp.prefill(self.d, EMAIL, wait_s=8)
        w = self.widget()
        self.assertTrue(w["remember"]); self.assertFalse(w["terms"]); self.assertFalse(w["news"])

    def test_no_remember_box(self):
        self.open_store_page(no_remember=1)
        r = sp.prefill(self.d, EMAIL, wait_s=8)
        self.assertEqual(r["step"], "needs_next"); self.assertEqual(r["remember"], "none")
        self.assertNotIn("Remember me ticked", r["note"])

    def test_phone_login_gets_plus91(self):
        self.open_store_page()
        r = sp.prefill(self.d, "090000 00001", wait_s=8)
        self.assertEqual(r["step"], "needs_next", r)
        self.assertEqual(self.widget()["acct"], "+919000000001")

    def test_code_page_nothing_typed(self):
        self.open_store_page(code_page=1)
        r = sp.prefill(self.d, EMAIL, wait_s=5)
        self.assertEqual(r["step"], "otp_only", r); self.assertFalse(r["ok"])
        w = self.widget()
        self.assertEqual(w["codes"], ""); self.assertEqual(w["log"], [])

    def test_captcha_nothing_typed(self):
        self.open_store_page(captcha=1)
        r = sp.prefill(self.d, EMAIL, wait_s=5)
        self.assertEqual(r["step"], "captcha", r)
        w = self.widget()
        self.assertEqual(w["acct"], ""); self.assertEqual(w["log"], [])

    def test_signed_in_page(self):
        self.d.switch_to.default_content()
        self.d.get(f"http://127.0.0.1:{self.port}/orders.html")
        r = sp.prefill(self.d, EMAIL, wait_s=1.5)
        self.assertEqual(r["step"], "page_changed"); self.assertFalse(r["ok"])

    def test_bad_login(self):
        self.open_store_page()
        for bad in ("", "not an id", "+1 2025550100", "12345"):
            self.assertEqual(sp.prefill(self.d, bad, wait_s=1)["step"], "bad_login", bad)
        w = self.widget()
        self.assertEqual(w["acct"], ""); self.assertEqual(w["log"], [])


class AppleLoginParsingTests(unittest.TestCase):
    def test_normalise(self):
        self.assertEqual(sp.normalise_login(" a.b@icloud.com "), ("email", "a.b@icloud.com"))
        self.assertEqual(sp.normalise_login("+91 90000-00001"), ("phone", "+919000000001"))
        self.assertEqual(sp.normalise_login("919000000001"), ("phone", "+919000000001"))
        self.assertEqual(sp.normalise_login("a@b\nc.com")[0], "")

    def test_module_never_clicks_buttons(self):
        src = (HERE / "automation" / "signin_prefill_apple.py").read_text()
        code = src.split('"""', 2)[2]  # skip the module docstring
        self.assertNotIn(".click()", code.replace("box.click();", ""))  # only the Remember me box is ever clicked
        self.assertNotIn("Keys.ENTER", code); self.assertNotIn("Keys.RETURN", code)


class AppleWiringTests(unittest.TestCase):
    """account_setup.prefill_signin runs the Apple module and records its own note."""
    def test_apple_in_prefill_stores_and_note_recorded(self):
        import account_setup
        self.assertIn("apple", account_setup.PREFILL_STORES)
        res = {"ok": True, "step": "needs_next", "note": "Apple ID filled in; press Apple's arrow (Continue), then paste the password"}
        mod = types.SimpleNamespace(prefill=mock.MagicMock(return_value=res))
        saved, lines = {}, []
        eng = types.SimpleNamespace(log=lambda m, k="": lines.append(m))
        drv = types.SimpleNamespace(execute_script=lambda *a: "")
        with mock.patch("accounts.load_accounts", return_value={"apple": [{"account": 1, "email": EMAIL}]}), \
             mock.patch.object(account_setup, "_set_signin", side_effect=lambda s, a, **f: saved.update(f)), \
             mock.patch("importlib.import_module", return_value=mod) as imp:
            account_setup.prefill_signin(eng, "apple", 1, drv)
        imp.assert_called_with("signin_prefill_apple")
        self.assertEqual(mod.prefill.call_args[0][1], EMAIL)
        self.assertEqual(saved["prefill"], "needs_next")
        self.assertIn("Apple's arrow", saved["prefill_note"])
        self.assertNotIn("number filled in", saved["prefill_note"])


if __name__ == "__main__":
    unittest.main()
