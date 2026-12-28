"""24 Dec 2026 (owner): the order window says how each store's UPI step works (backend config upi_mode).
OPPO has no UPI QR: choosing UPI there shows "OPPO has no UPI QR - enter your UPI ID; OPPO sends the payment request to
that UPI app", the UPI ID box is required and Buy / Test stay off until a name@bank ID is typed. A QR store (Samsung)
keeps the UPI ID optional and says it shows a UPI QR. Real built React app (dev copy) + real Flask app in-process on its
own port, MOCKED search results; nothing is started (Buy is never pressed), no store is contacted.
Screenshots go to SALEFOX_E2E_SHOTS (default analysis/payment_page_build_1224/shots under the project folder).

Run alone: SALEFOX_E2E=1 .venv/bin/python -m unittest test_upi_mode_ui
"""
import os
import shutil
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

E2E = os.environ.get("SALEFOX_E2E") == "1"
PORT = 5096
TMP = Path(tempfile.mkdtemp(prefix="salefox_upimode_"))
HERE = Path(__file__).resolve().parent
SHOTS = Path(os.environ.get("SALEFOX_E2E_SHOTS") or (Path(tempfile.gettempdir()) / "salefox_test_shots" / "upi_mode"))  # outside the repo
if E2E:
    os.environ.update({"SALEFOX_DB": str(TMP / "e2e.sqlite3"), "PRICE_WATCH_DIR": str(TMP / "watch"), "PORT": str(PORT),
                       "SALEFOX_API_TOKEN": "e2e-token", "SALEFOX_RATE_LIMIT": "0",
                       "AUTOMATION_ORDERS_LOG": str(TMP / "orders.csv")})
    (TMP / "accounts.json").write_text('{"oppo": [{"account": 1, "email": "e2e@example.com"}], '
                                       '"samsung": [{"account": 1, "email": "e2e@example.com"}]}', encoding="utf-8")
    os.environ["AUTOMATION_ACCOUNTS_FILE"] = str(TMP / "accounts.json")
    os.environ["SALEFOX_ADDRESSES"] = str(TMP / "addresses.json")
import sys  # noqa: E402
sys.path.insert(0, str(HERE)); sys.path.insert(0, str(HERE / "automation"))
import tests_support  # noqa: F401,E402

BASE = f"http://127.0.0.1:{PORT}"
FAKE_UPI = "testbuyer.qa@okaxis"   # made up


def product(store, title, price, url):
    return {"title": title, "price": f"₹{price:,}", "price_num": float(price), "url": url, "in_stock": True,
            "seller": store.title(), "brand": "oppo", "_match": "exact", "_source_brand": store}


FIXTURES = {
    "oppo": [product("oppo", "OPPO K14 5G (Icy Blue, 6GB RAM, 256GB)", 28999, "https://www.oppo.com/in/smartphones/series-k/k14-5g/")],
    "samsung": [product("samsung", "Samsung Galaxy S25 (Navy, 128 GB)", 74999,
                        "https://www.samsung.com/in/smartphones/galaxy-s25/buy/")],
}


def fake_run_scraper(slug, payload, progress_callback=None):
    return [dict(p) for p in FIXTURES.get(slug, [])]


@unittest.skipUnless(E2E, "dashboard E2E (set SALEFOX_E2E=1)")
class UpiModeOrderWindow(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from werkzeug.serving import make_server
        import app as appmod
        appmod.DATA_DIR = TMP / "data"
        cls.patches = [patch.object(appmod, "run_scraper", fake_run_scraper)]
        for p in cls.patches:
            p.start()
        cls.server = make_server("127.0.0.1", PORT, appmod.app, threaded=True)
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        from selenium import webdriver
        o = webdriver.ChromeOptions()
        for a in ("--headless=new", "--window-size=1500,1100"):
            o.add_argument(a)
        cls.d = webdriver.Chrome(options=o)
        cls.d.set_page_load_timeout(30)
        SHOTS.mkdir(parents=True, exist_ok=True)

    @classmethod
    def tearDownClass(cls):
        cls.d.quit()
        cls.server.shutdown()
        for p in cls.patches:
            p.stop()
        shutil.rmtree(TMP, ignore_errors=True)

    def js(self, script, *args):
        return self.d.execute_script(script, *args)

    def wait(self, cond, timeout=25):
        end = time.time() + timeout
        while time.time() < end:
            if self.js(cond):
                return True
            time.sleep(0.3)
        self.d.save_screenshot(str(SHOTS / f"failed_wait_{self._testMethodName}.png"))
        self.fail(f"timed out waiting for: {cond[:90]} (page: {self.js('return document.body.innerText')[:600]!r})")

    def open_order_window(self, store_word, query, pick_upi=True):
        from selenium.webdriver.common.by import By
        from selenium.webdriver.common.keys import Keys
        self.d.get(BASE)
        self.wait("return document.querySelectorAll('input').length > 0")
        # the top search box; the sidebar's "Approve each order myself" checkbox is an earlier <input> (27 Dec 2026)
        box = [e for e in self.d.find_elements(By.CSS_SELECTOR, "input[type=text], input[type=search], input:not([type])")
               if e.is_displayed()][0]
        box.clear()
        box.send_keys(query)
        box.send_keys(Keys.ENTER)
        self.wait("return [...document.querySelectorAll('.scraper-chip')].filter(c => /\\(/.test(c.innerText)).length >= 10", 40)
        if self.js("return !!document.querySelector('.mg-toggle')"):
            self.js("[...document.querySelectorAll('.mg-toggle button')].find(b => b.innerText.startsWith('All store listings')).click()")
        self.wait("return [...document.querySelectorAll('button')].some(b => b.textContent.trim() === 'Order with bot')")
        clicked = self.js("""const re = new RegExp(arguments[0], 'i');
            for (const b of [...document.querySelectorAll('button')].filter(b => b.textContent.trim() === 'Order with bot')) {
              let c = b; while (c && !(c.innerText || '').includes('₹')) c = c.parentElement;
              if (c && re.test(c.innerText)) { b.scrollIntoView({block: 'center'}); b.click(); return true; } }
            return false;""", store_word)
        self.assertTrue(clicked, f"no 'Order with bot' for {store_word}")
        self.wait("return !!document.querySelector('.btn-start-bot')")
        if not pick_upi:
            return
        self.wait("return [...document.querySelectorAll('button')].some(b => /^UPI/.test(b.innerText.trim()))")
        self.js("[...document.querySelectorAll('button')].find(b => /^UPI/.test(b.innerText.trim())).click()")
        self.wait("return !!document.querySelector('[data-testid=upi-mode-note]')")

    def buy_disabled(self):
        return self.js("return document.querySelector('.btn-start-bot').disabled")

    def type_upi(self, value):
        self.js("const i = document.querySelector('[data-testid=upi-id-input]');"
                "const s = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value').set;"
                "s.call(i, arguments[0]); i.dispatchEvent(new Event('input', {bubbles: true}));", value)
        time.sleep(0.4)

    def test_oppo_shows_no_upi_and_says_why(self):
        # 24 Dec 2026 16:28 live: OPPO's payment page hides its UPI option: no UPI choice in the order window
        self.open_order_window("oppo", "OPPO K14 5G", pick_upi=False)
        self.wait("return !!document.querySelector('[data-testid=upi-not-offered-note]')", 20)
        note = self.js("return document.querySelector('[data-testid=upi-not-offered-note]').innerText")
        self.assertIn("OPPO does not offer UPI on its website: pay by card or Net Banking.", note)
        labels = self.js("return [...document.querySelectorAll('button strong')].map(s => s.innerText.trim())")
        self.assertNotIn("UPI", labels)
        self.assertIn("Net Banking", labels)
        self.d.save_screenshot(str(SHOTS / "oppo_upi_not_offered.png"))

    def test_samsung_keeps_the_upi_id_optional(self):
        self.open_order_window("samsung", "Samsung Galaxy S25")
        note = self.js("return document.querySelector('[data-testid=upi-mode-note]').innerText")
        self.assertIn("Samsung shows a UPI QR here", note)
        self.assertIn("typed only if Samsung asks for one instead of the QR", note)  # 28 Dec 2026: no promise to use it
        self.type_upi("")
        self.assertEqual(self.js("return document.querySelector('[data-testid=upi-id-input]').placeholder"),
                         "name@bank (optional)")
        self.assertFalse(self.js("return document.querySelector('[data-testid=upi-id-input]').required"))
        self.d.save_screenshot(str(SHOTS / "samsung_upi_qr_optional.png"))

    def advanced_options(self, on):
        """Account Setup -> 'Show advanced options' (27 Dec 2026: owner tools such as Payment tests show only with it)."""
        self.js("[...document.querySelectorAll('a,button,li,div,span')].find(x => x.childElementCount === 0 && "
                "x.textContent.trim() === 'Account Setup').click()")
        self.wait("return !!document.querySelector('[data-testid=advanced-toggle]')")
        if self.js("return document.querySelector('[data-testid=advanced-toggle]').checked") != on:
            self.js("document.querySelector('[data-testid=advanced-toggle]').click()")
        self.wait(f"return document.querySelector('[data-testid=advanced-toggle]').checked === {'true' if on else 'false'}")

    def test_payment_tests_page_shows_each_stores_upi_way(self):
        self.d.get(BASE)
        self.wait("return document.querySelectorAll('input').length > 0")
        self.assertFalse(self.js("return [...document.querySelectorAll('a,button,li,div,span')].some(x => "
                                 "x.childElementCount === 0 && x.textContent.trim() === 'Payment tests')"))
        self.advanced_options(True)
        self.addCleanup(self.advanced_options, False)
        self.wait("return [...document.querySelectorAll('a,button,li,div,span')].some(x => x.childElementCount === 0 && "
                  "x.textContent.trim() === 'Payment tests')")
        self.js("[...document.querySelectorAll('a,button,li,div,span')].find(x => x.childElementCount === 0 && "
                "x.textContent.trim() === 'Payment tests').click()")
        self.wait("return !!document.querySelector('[data-testid=upi-mode-oppo]')", 40)
        self.assertEqual(self.js("return document.querySelector('[data-testid=upi-mode-oppo]').innerText.trim()"),
                         "UPI: not offered by the store")
        self.assertEqual(self.js("return document.querySelector('[data-testid=upi-mode-samsung]').innerText.trim()"),
                         "UPI: QR")
        self.js("document.querySelector('[data-testid=upi-mode-samsung]').scrollIntoView({block: 'start'})")
        self.d.save_screenshot(str(SHOTS / "payment_tests_upi_modes.png"))


if __name__ == "__main__":
    unittest.main()
