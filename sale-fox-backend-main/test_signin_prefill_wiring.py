"""23 Dec 2026: account_setup.prefill_signin runs the store's pre-fill module with the profile's login, records the
result and never raises (a failed pre-fill must not stop the sign-in watch)."""
import sys, types, unittest
from unittest import mock
sys.path.insert(0, "."); sys.path.insert(0, "automation")
import account_setup


class _Eng:
    def __init__(self): self.lines = []
    def log(self, msg, kind=""): self.lines.append(msg)


class _Drv:
    def __init__(self): self.scripts = []
    def execute_script(self, js, *a): self.scripts.append(js); return "Stay signed in for two weeks"


class PrefillWiringTests(unittest.TestCase):
    def _run(self, store, res, rows):
        mod = types.SimpleNamespace(prefill=mock.MagicMock(return_value=res))
        eng, drv, saved = _Eng(), _Drv(), {}
        with mock.patch("accounts.load_accounts", return_value=rows), \
             mock.patch.object(account_setup, "_set_signin", side_effect=lambda s, a, **f: saved.update(f)), \
             mock.patch("importlib.import_module", return_value=mod):
            out = account_setup.prefill_signin(eng, store, 2, drv)
        return mod, eng, saved, out

    def test_runs_module_with_login_and_records(self):
        mod, eng, saved, out = self._run("vivo", {"ok": True, "step": "password_ready"},
                                         {"vivo": [{"account": 2, "email": "9000000003"}]})
        mod.prefill.assert_called_once()
        self.assertEqual(mod.prefill.call_args[0][1], "9000000003")
        self.assertEqual(saved["prefill"], "password_ready")
        self.assertIn("paste the password", saved["prefill_note"])
        self.assertTrue(any("ticked" in l for l in eng.lines))

    def test_other_stores_untouched(self):
        self.assertEqual(account_setup.prefill_signin(_Eng(), "flipkart", 1, _Drv()), {})

    def test_never_raises(self):
        eng = _Eng()
        with mock.patch("accounts.load_accounts", side_effect=OSError("x")):
            self.assertEqual(account_setup.prefill_signin(eng, "oppo", 1, _Drv()), {})
        self.assertTrue(any("could not pre-fill" in l for l in eng.lines))


if __name__ == "__main__":
    unittest.main()


class SigninLiveRoutesTests(unittest.TestCase):
    """23 Dec 2026: every store with a sign-in window (incl. OPPO / Mi, not ordering yet) has a status route."""
    def test_status_route_for_every_engine_and_ordering_still_refused(self):
        import os
        os.environ.setdefault("SALEFOX_NO_QUEUE_THREAD", "1")
        import app as appmod
        from unified_automation import ENGINES
        rules = {r.rule for r in appmod.app.url_map.iter_rules()}
        for k in ENGINES:
            self.assertIn(f"/api/automation/{k}/status", rules, k)
        from payment_systems import ORDERING_STORES
        # Mi orders since 23 Dec; OPPO since 24 Dec 2026 (its payment page: brand_pay_pages)
        self.assertIn("oppo", ORDERING_STORES); self.assertIn("xiaomi", ORDERING_STORES)


class StaySignedInTickTests(unittest.TestCase):
    """23 Dec 2026 (live, vivo): the 'Stay signed in' box is a <div role=checkbox aria-label=...>, not an <input>."""
    def test_ticks_role_checkbox_and_input_only_for_stay_signed_in(self):
        from selenium import webdriver
        o = webdriver.ChromeOptions(); o.add_argument("--headless=new")
        d = webdriver.Chrome(options=o)
        try:
            d.get("data:text/html," + """<div role=checkbox aria-checked=false aria-label="Stay signed in for two weeks" id=v
              onclick="this.setAttribute('aria-checked','true')"></div>
              <label><input type=checkbox id=agree> I agree to the User Agreement</label>""".replace("\\n", " "))
            got = d.execute_script(account_setup._STAY_SIGNED_IN_JS)
            self.assertIn("Stay signed in", got)
            self.assertEqual(d.find_element("id", "v").get_attribute("aria-checked"), "true")
            self.assertFalse(d.find_element("id", "agree").is_selected())  # agreement boxes are never ticked
        finally:
            d.quit()


class AfterPrefillTests(unittest.TestCase):
    """23 Dec 2026 (owner): Samsung - press Next after the number; Mi - tick the sign-in agreement box."""
    @classmethod
    def setUpClass(cls):
        from selenium import webdriver
        o = webdriver.ChromeOptions(); o.add_argument("--headless=new")
        cls.d = webdriver.Chrome(options=o)

    @classmethod
    def tearDownClass(cls):
        cls.d.quit()

    def test_samsung_next_opens_password_page(self):
        self.d.get("data:text/html,<input id=account value=9000000001><button onclick=\"document.body.innerHTML="
                   "'<input type=password id=pw>'\">Next</button>")
        out = account_setup._after_prefill("samsung", self.d, {"step": "needs_next"})
        self.assertEqual(out["step"], "password_ready")
        self.assertEqual(self.d.execute_script("return document.activeElement.id"), "pw")

    def test_samsung_disabled_next_not_pressed(self):
        self.d.get("data:text/html,<input id=account><button disabled onclick=\"document.title='pressed'\">Next</button>")
        account_setup._after_prefill("samsung", self.d, {"step": "needs_next"})
        self.assertNotEqual(self.d.title, "pressed")

    def test_mi_agreement_ticked_and_cursor_back_in_password(self):
        self.d.get("data:text/html,<input name=password id=pw><label><input type=checkbox id=a> I've read and agreed to "
                   "the Xiaomi Account User Agreement and Xiaomi Account Privacy Policy</label><button id=s>Sign in</button>")
        out = account_setup._after_prefill("xiaomi", self.d, {"step": "password_ready"})
        self.assertEqual(out["agreement"], "ticked")
        self.assertTrue(self.d.find_element("id", "a").is_selected())
        self.assertEqual(self.d.execute_script("return document.activeElement.id"), "pw")

    def test_other_steps_untouched(self):
        self.d.get("data:text/html,<button onclick=\"document.title='pressed'\">Next</button>")
        out = account_setup._after_prefill("vivo", self.d, {"step": "needs_next"})
        self.assertEqual(out["step"], "needs_next"); self.assertNotEqual(self.d.title, "pressed")


class OppoSignedInPageTests(unittest.TestCase):
    """23 Dec 2026 (live): OPPO's account page has no order words; it must still count as signed in."""
    def test_oppo_account_page(self):
        t = "OPPO Account English Sign out NickName113 Account: 935*****10 Personal information Account & security"
        self.assertTrue(account_setup.page_signed_in("oppo", "https://id.oppo.com/v3/user-center/profile/account-security", t, False))

    def test_oppo_login_page_still_signed_out(self):
        self.assertFalse(account_setup.page_signed_in("oppo", "https://id.oppo.com/v3/auth/login?x=1", "Sign in Password", True))
