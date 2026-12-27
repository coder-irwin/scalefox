"""Guided first-run setup end to end in headless Chrome (27 Dec 2026, public app step 11).

The real built dashboard (sale-fox-frontend-main/dist, `npm run build`) and the real Flask app on a spare port, with an
EMPTY temporary data root: the wizard must open by itself, every step works, progress survives a reload, validation
messages show, no CVV box exists, and Account Setup hides the owner-only sections until "Show advanced options".
The store sign-in window is simulated (open_signin patched: the "person" signs in 2 s later); no store, no real Chrome
profile and no live app are touched.
Run: SALEFOX_E2E=1 SALEFOX_E2E_SHOTS=<folder> python -m unittest test_first_run_e2e
"""
import json
import os
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent / "automation"))

E2E = os.environ.get("SALEFOX_E2E") == "1"
PORT = int(os.environ.get("SALEFOX_E2E_PORT", "5301"))
BASE = f"http://127.0.0.1:{PORT}"
SHOTS = os.environ.get("SALEFOX_E2E_SHOTS", "")


@unittest.skipUnless(E2E, "dashboard E2E (set SALEFOX_E2E=1)")
class FirstRunWizardE2E(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.root = Path(tempfile.mkdtemp(prefix="s11_e2e_")) / "data"
        cls.root.mkdir(parents=True)
        r = cls.root
        cls.env = patch.dict(os.environ, {
            "SALEFOX_DATA_DIR": str(r), "SALEFOX_DB": str(r / "db" / "e2e.sqlite3"), "PRICE_WATCH_DIR": str(r / "watch"),
            "PORT": str(PORT), "SALEFOX_API_TOKEN": "e2e-token", "SALEFOX_RATE_LIMIT": "0",
            "AUTOMATION_ACCOUNTS_FILE": str(r / "accounts.json"), "SALEFOX_SETTINGS_FILE": str(r / "settings.json"),
            "SALEFOX_ADDRESSES": str(r / "accounts" / "delivery_addresses.json"), "SALEFOX_MAIL_ENV": str(r / "settings" / "mail.env"),
            "SALEFOX_PEOPLE_FILE": str(r / "accounts" / "people.json"),
            "SALEFOX_CONTACT_EMAILS": str(r / "accounts" / "contact_emails.json"),
            "AUTOMATION_NOTIFICATION_EMAIL": "", "SMTP_HOST": "", "SMTP_USER": "", "SMTP_PASS": ""})
        cls.env.start()
        os.environ.pop("AUTOMATION_CARDS_FILE", None)
        # the installer writes settings.json first; the wizard must keep its keys
        (r / "settings.json").write_text(json.dumps({"schema_version": 1, "port": PORT, "host": "127.0.0.1"}), encoding="utf-8")
        import account_setup
        import app as appmod
        from werkzeug.serving import make_server

        cls.opened = []

        def fake_open(store, account, url=""):  # the person signs in a moment later, in the store's own page
            cls.opened.append((store, int(account)))
            account_setup._set_signin(store, int(account), watching=True, signed_in=False)

            def later():
                time.sleep(2.5)
                account_setup._set_signin(store, int(account), watching=False, signed_in=True,
                                          checked_at=time.strftime("%Y-%m-%d %H:%M:%S"))
            threading.Thread(target=later, daemon=True).start()
            return {"status": "opened", "store": store, "account": int(account), "url": url}

        cls.cards_file = r / "cards" / "cards.local.json"
        cls.patches = [patch.object(account_setup, "CARDS_LOCAL", cls.cards_file),
                       patch.object(account_setup, "SIGNIN_FILE", r / "signin" / "signin_status.json"),
                       patch.object(account_setup, "open_signin", fake_open),
                       patch.object(account_setup, "single_user_mode", return_value=True)]
        for p in cls.patches:
            p.start()
        cls.server = make_server("127.0.0.1", PORT, appmod.app, threaded=True)
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        from selenium import webdriver
        o = webdriver.ChromeOptions()
        o.add_argument("--headless=new")
        o.add_argument("--window-size=1400,1000")
        o.add_argument(f"--user-data-dir={Path(tempfile.mkdtemp(prefix='s11_chrome_'))}")  # throwaway profile
        cls.d = webdriver.Chrome(options=o)
        cls.d.set_page_load_timeout(30)

    @classmethod
    def tearDownClass(cls):
        cls.d.quit()
        cls.server.shutdown()
        for p in cls.patches:
            p.stop()
        cls.env.stop()

    # ---------------------------------------------------------------- helpers
    def js(self, script, *args):
        return self.d.execute_script(script, *args)

    def wait(self, cond, timeout=20):
        end = time.time() + timeout
        while time.time() < end:
            if self.js(cond):
                return True
            time.sleep(0.25)
        said = self.js("return [...document.querySelectorAll('.setup-msg, .bad-text')].map(m => m.innerText).join(' / ')")
        self.fail(f"timed out waiting for: {cond[:100]} | page says: {said}")

    def tid(self, testid):
        from selenium.webdriver.common.by import By
        return self.d.find_element(By.CSS_SELECTOR, f"[data-testid='{testid}']")

    def click(self, testid):
        self.js("document.querySelector(arguments[0]).click()", f"[data-testid='{testid}']")

    def type(self, css, value):
        from selenium.webdriver.common.by import By
        box = self.d.find_element(By.CSS_SELECTOR, css)
        box.clear()
        box.send_keys(value)

    def body(self):
        return self.js("return document.body.innerText")

    def shot(self, name):
        if SHOTS:
            Path(SHOTS).mkdir(parents=True, exist_ok=True)
            self.js("window.scrollTo(0, 0); const o = document.querySelector('.frw-overlay'); if (o) o.scrollTop = arguments[0];", 0)
            self.d.save_screenshot(str(Path(SHOTS) / name))

    def shot_at(self, name, testid):
        """Scroll the element into view first (the wizard layer scrolls by itself)."""
        self.js("document.querySelector(arguments[0]).scrollIntoView({block: 'center'})", f"[data-testid='{testid}']")
        if SHOTS:
            Path(SHOTS).mkdir(parents=True, exist_ok=True)
            self.d.save_screenshot(str(Path(SHOTS) / name))

    def wizard_saved(self):
        return json.loads((self.root / "settings.json").read_text())

    def step_is(self, label):
        self.wait(f"return (document.querySelector('.frw-head small') || {{}}).innerText?.endsWith({json.dumps(label)})")

    # ---------------------------------------------------------------- the walk
    def test_wizard_walkthrough(self):
        from accounts import gst_check_char
        gstin = "07ABCDE1234F1Z"
        gstin += gst_check_char(gstin)

        # 1. empty data root: the guided setup opens by itself
        self.d.get(BASE)
        self.wait("return !!document.querySelector('[data-testid=first-run-wizard]')")
        self.wait("return !!document.querySelector('[data-testid=frw-step-welcome]')")
        self.assertIn("filled in automatically at payment", self.body())  # 27 Dec 2026 (Phase B): CVV saved
        self.assertNotIn("owner", self.body().lower())
        self.shot("01_welcome.png")

        # 2. stores
        self.click("frw-next")
        self.wait("return !!document.querySelector('[data-testid=frw-step-stores]')")
        self.assertTrue(self.js("return document.querySelector('[data-testid=frw-next]').disabled"))  # pick one first
        self.click("frw-store-amazon")
        self.click("frw-store-croma")
        self.wait("return !document.querySelector('[data-testid=frw-next]').disabled")
        self.shot("02_stores.png")
        self.click("frw-next")
        self.wait("return !!document.querySelector('[data-testid=frw-step-profiles]')")
        saved = self.wizard_saved()
        self.assertEqual((saved["schema_version"], saved["port"], saved["host"]), (1, PORT, "127.0.0.1"))  # installer keys kept
        self.assertEqual(saved["setup_wizard"]["stores"], ["amazon", "croma"])
        self.assertEqual(saved["setup_wizard"]["step"], "profiles")

        # 3. profiles: Croma refuses an email login with a clear message, then saves a mobile
        self.type("#frw-label-croma", "Croma - My shop")
        self.type("#frw-login-croma", "shop@example.com")
        self.click("frw-add-croma")
        self.wait("return !!document.querySelector('[data-testid=frw-login-problem-croma]')")
        self.assertIn("signs in with a mobile number + OTP", self.tid("frw-login-problem-croma").text)
        self.shot_at("03_profile_validation.png", "frw-add-form-croma")
        self.type("#frw-login-croma", "12345")
        self.click("frw-add-croma")
        self.wait("return document.querySelector('[data-testid=frw-login-problem-croma]').innerText.includes('10-digit mobile number')")
        self.type("#frw-login-croma", "9876543210")
        self.click("frw-add-croma")
        self.wait("return !!document.querySelector('[data-testid=frw-profiles-croma]')")
        self.type("#frw-label-amazon", "Amazon - My shop")
        self.type("#frw-login-amazon", "shop@example.com")
        self.click("frw-add-amazon")
        self.wait("return !!document.querySelector('[data-testid=frw-profiles-amazon]')")
        accounts = json.loads((self.root / "accounts.json").read_text())
        self.assertEqual([(r["account"], r["label"], r["email"]) for r in accounts["croma"]], [(1, "Croma - My shop", "9876543210")])
        self.assertEqual(accounts["amazon"][0]["email"], "shop@example.com")
        self.shot("04_profiles_saved.png")

        # 4. sign in: the store window opens (simulated), the profile turns "Signed in" by itself
        self.click("frw-next")
        self.wait("return !!document.querySelector('[data-testid=frw-step-signin]')")
        self.wait("return document.querySelector('[data-testid=frw-signin-count]').innerText === '0 of 2 signed in'")
        self.shot("05_signin_list.png")
        self.click("frw-signin-amazon-1")
        self.wait("return !!document.querySelector('[data-testid=signin-panel]')")
        self.wait("return document.body.innerText.includes('Waiting for you to sign in')", 10)
        self.assertIn("Chrome window on this computer", self.body())
        self.shot("06_signin_panel_waiting.png")
        self.wait("return !!document.querySelector('[data-testid=signin-done]')", 15)
        self.shot("07_signin_done.png")
        self.wait("return !document.querySelector('[data-testid=signin-panel]')", 10)  # closes by itself
        self.wait("return document.querySelector('[data-testid=frw-signin-count]').innerText === '1 of 2 signed in'")
        self.assertEqual(self.opened, [("amazon", 1)])

        # 5. resumable: a reload comes back to the same step
        self.d.get(BASE)
        self.wait("return !!document.querySelector('[data-testid=frw-step-signin]')")
        self.step_is("Sign in")
        self.click("frw-skip")  # Croma later

        # 6. addresses: a wrong PIN / mobile is explained, then saved
        self.wait("return !!document.querySelector('[data-testid=frw-step-addresses]')")
        self.js("[...document.querySelectorAll('[data-testid=frw-step-addresses] button')].find(b => b.innerText.includes('Add address')).click()")
        self.wait("return !!document.querySelector('[data-testid=address-form]')")
        for label, value in (("Receiver's full name", "Test Person"), ("Mobile number", "98765"),
                             ("Flat / house no. / building", "Flat 4B, Green Towers"), ("Area / street / sector", "Park Street"),
                             ("City", "New Delhi"), ("PIN code", "01100")):
            self.type(f"[aria-label=\"{label}\"]", value)
        self.js("const s = document.getElementById('addr-state'); const set = Object.getOwnPropertyDescriptor(HTMLSelectElement.prototype, 'value').set;"
                " set.call(s, 'Delhi'); s.dispatchEvent(new Event('change', {bubbles: true}));")
        self.js("[...document.querySelectorAll('[data-testid=address-form] button')].find(b => b.innerText === 'Save address').click()")
        self.wait("return document.body.innerText.includes('6-digit PIN code') && document.body.innerText.includes('10-digit mobile')")
        self.shot_at("08_address_validation.png", "address-form")
        self.type("[aria-label=\"Mobile number\"]", "9876543210")
        self.type("[aria-label=\"PIN code\"]", "110001")
        self.js("[...document.querySelectorAll('[data-testid=address-form] button')].find(b => b.innerText === 'Save address').click()")
        self.wait("return !document.querySelector('[data-testid=address-form]') && document.body.innerText.includes('110001')")
        self.shot("09_address_saved.png")

        # 7. cards (27 Dec 2026, Phase B): a CVV box with plain wording; an expired card, a bad number and a short CVV
        #    are explained; the saved file keeps number + CVV (0600); the list shows "CVV saved ✓", never the value
        self.click("frw-next")
        self.wait("return !!document.querySelector('[data-testid=new-card-form]')")
        self.assertTrue(self.js("return document.getElementById('nc-cvv').type === 'password'"))
        self.assertIn("Saved on this laptop only; filled automatically at payment.", self.body())
        self.assertNotIn("never saved", self.body())
        self.type("#nc-name", "TEST USER")
        self.type("#nc-number", "4111111111111112")
        self.type("#nc-expiry", "0120")
        self.type("#nc-cvv", "12")
        self.js("[...document.querySelectorAll('[data-testid=new-card-form] button')].find(b => b.innerText === 'Save card').click()")
        self.wait("return document.body.innerText.includes('This card has expired') && document.body.innerText.includes('card number is not valid')"
                  " && document.body.innerText.includes(\"Visa card's CVV has 3 digits\")")
        self.shot_at("10_card_validation.png", "new-card-form")
        self.type("#nc-number", "4111111111111111")
        self.type("#nc-expiry", "1230")
        self.type("#nc-cvv", "123")
        self.js("[...document.querySelectorAll('[data-testid=new-card-form] button')].find(b => b.innerText === 'Save card').click()")
        self.wait("return document.body.innerText.includes('Card saved.')")
        self.wait("return [...document.querySelectorAll('[data-testid=saved-card]')].some(li => li.innerText.includes('•••• 1111'))")
        self.assertNotIn("4111111111111111", self.body())
        self.wait("return [...document.querySelectorAll('[data-testid=cvv-saved]')].some(e => e.innerText.includes('CVV saved ✓'))")
        raw = self.cards_file.read_text()
        self.assertIn("4111111111111111", raw)  # kept locally so the app can type the card at checkout
        self.assertIn('"cvv": "123"', raw)      # and its CVV, filled in at the payment step
        if sys.platform != "win32":  # Windows: icacls instead of mode bits (test_private_files)
            self.assertEqual(oct(self.cards_file.stat().st_mode & 0o777), "0o600")
        self.shot("11_card_saved.png")

        # 8. GST: a mistyped GSTIN is caught, a valid one is saved on the ticked profile
        self.click("frw-next")
        self.wait("return !!document.querySelector('[data-testid=frw-step-gst]')")
        self.type("#frw-gstin", gstin[:-1] + ("A" if gstin[-1] != "A" else "B"))
        self.wait("return !!document.querySelector('[data-testid=frw-gstin-problem]')")
        self.type("#frw-business", "Test Traders")
        self.js("document.querySelector('[data-testid=frw-gst-amazon-1] input').click()")
        self.shot("12_gst_validation.png")
        self.type("#frw-gstin", gstin)
        self.wait("return !document.querySelector('[data-testid=frw-gstin-problem]')")
        self.click("frw-gst-save")
        self.wait("return document.body.innerText.includes('GST details saved on 1 account(s)')")
        amazon = json.loads((self.root / "accounts.json").read_text())["amazon"][0]
        self.assertEqual((amazon["gst_number"], amazon["gst_business_name"]), (gstin, "Test Traders"))
        self.shot("13_gst_saved.png")

        # 9. done: summary, then the dashboard; finished = never shown again by itself
        self.click("frw-next")
        self.wait("return !!document.querySelector('[data-testid=frw-step-done]')")
        summary = self.tid("frw-summary").text
        for text in ("Stores: Amazon, Croma", "2 store account(s) added", "1 of 2 signed in · skipped", "1 delivery address(es)",
                     "1 card(s) saved", "GST on 1 account(s)"):
            self.assertIn(text, summary)
        self.assertIn("change this any time in Account Setup", self.body())
        self.shot("14_done.png")
        self.click("frw-finish")
        self.wait("return !document.querySelector('[data-testid=first-run-wizard]')")
        self.assertEqual(self.wizard_saved()["setup_wizard"]["status"], "done")
        self.d.get(BASE)
        time.sleep(2)
        self.assertFalse(self.js("return !!document.querySelector('[data-testid=first-run-wizard]')"))

        # 10. Account Setup: end-user wording; owner-only sections only behind "Show advanced options"
        self.js("[...document.querySelectorAll('a,button,li,div,span')].find(x => x.childElementCount === 0 && x.textContent.trim() === 'Account Setup').click()")
        self.wait("return !!document.querySelector('[data-testid=setup-page]') && document.querySelectorAll('.store-tab').length > 0")
        steps = self.js("return [...document.querySelectorAll('.setup-step')].map(s => s.innerText.replace(/^\\S+\\s*/, ''))")
        self.assertNotIn("Email alerts", steps)
        self.assertFalse(self.js("return !!document.querySelector('[data-testid=inbox-list]')"))
        text = self.body()
        for owner_word in ("owner's computer", "Open remote view", "Rediff inboxes"):
            self.assertNotIn(owner_word, text)
        self.shot("15_setup_page.png")
        self.click("advanced-toggle")
        self.wait("return [...document.querySelectorAll('.setup-step')].some(s => s.innerText.includes('Email alerts'))")
        self.wait("return !!document.querySelector('[data-testid=inbox-list]')")
        self.assertTrue(self.wizard_saved()["show_advanced_setup"])
        self.shot("16_setup_advanced.png")
        self.click("advanced-toggle")
        self.wait("return ![...document.querySelectorAll('.setup-step')].some(s => s.innerText.includes('Email alerts'))")

        # 11. run the guided setup again from Account Setup
        self.click("restart-wizard")
        self.wait("return !!document.querySelector('[data-testid=frw-step-welcome]')")
        self.assertEqual(self.wizard_saved()["setup_wizard"]["status"], "in_progress")
        self.click("frw-later")  # "Skip setup for now"
        self.wait("return !document.querySelector('[data-testid=first-run-wizard]')")
        self.assertEqual(self.wizard_saved()["setup_wizard"]["status"], "dismissed")


if __name__ == "__main__":
    unittest.main()
