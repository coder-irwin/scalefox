"""17 Dec 2026 (client at the bank's OTP page, live): the dashboard's hand-off UI, end to end and by eye.

A second headless Chrome plays the STORE WINDOW with a replica of the bank's 'ID Check' page (Enter OTP + Confirm & Pay).
The dashboard (real built React app in the dev copy, real Flask app in-process) shows its screenshot as the live view.
Checks: the green 'Your bank asks for an OTP' banner is the first thing in the modal (autofocused, paste strips
non-digits, Submit from 4 digits, result line from the watcher), the stale login-OTP popout no longer covers it,
a click on the live view lands on the replica's OTP box, the type-in row types into it and presses Enter, and the
Orders page shows 'Payment pending' in amber. Screenshots go to SALEFOX_E2E_SHOTS (default: .dev/analysis/evidence/<date>).

Run alone (own port): SALEFOX_E2E=1 .venv/bin/python -m unittest test_live_handoff_ui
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
# its own variable: tests_support sets PORT=5077 (the live app's port) when another module imported it first, and
# a full shard with SALEFOX_E2E=1 then served this test on 5077 (27 Dec 2026)
PORT = int(os.environ.get("SALEFOX_LIVE_HANDOFF_PORT", "5098"))
TMP = Path(tempfile.mkdtemp(prefix="salefox_handoff_"))
HERE = Path(__file__).resolve().parent
SHOTS = Path(os.environ.get("SALEFOX_E2E_SHOTS") or (Path(tempfile.gettempdir()) / "salefox_test_shots" / time.strftime("%Y-%m-%d")))  # outside the repo
import sys  # noqa: E402
sys.path.insert(0, str(HERE)); sys.path.insert(0, str(HERE / "automation"))
import tests_support  # noqa: F401,E402

BASE = f"http://127.0.0.1:{PORT}"
BANK_PAGE = """<meta charset=utf-8><title>ID Check</title>
<style>body{font-family:Arial;margin:0;background:#f4f6fa} .card{width:420px;margin:60px auto;background:#fff;padding:28px;border:1px solid #ccd}
h1{font-size:20px;margin:0 0 6px} p{font-size:13px;color:#555} label{display:block;margin:18px 0 6px;font-weight:bold}
#otp{width:100%;box-sizing:border-box;padding:10px;font-size:18px;border:1px solid #999}
#pay{margin-top:18px;width:100%;padding:12px;background:#98272b;color:#fff;border:0;font-size:15px}</style>
<div class=card><h1>ID Check</h1><p>IndusInd Bank · a one-time password has been sent to your registered mobile number.</p>
<label for=otp>Enter OTP</label><input id=otp autocomplete=one-time-code
 onkeydown="if(event.key==='Enter'){document.title='entered:'+this.value}">
<button id=pay onclick="document.title='pay-clicked:'+document.getElementById('otp').value">Confirm &amp; Pay</button></div>"""


def product(store, title, price, url):
    return {"title": title, "price": f"₹{price:,}", "price_num": float(price), "url": url, "in_stock": True,
            "seller": store.title(), "brand": "vivo", "_match": "exact", "_source_brand": store}


FIXTURES = {"flipkart": [product("flipkart", "vivo T4 Lite 5G (Titanium Gold, 128 GB)", 14999,
                                 "https://www.flipkart.com/vivo-t4-lite/p/itm1?pid=MOB1")]}


def fake_run_scraper(slug, payload, progress_callback=None):
    return [dict(p) for p in FIXTURES.get(slug, [])]


@unittest.skipUnless(E2E, "dashboard E2E (set SALEFOX_E2E=1)")
class LiveHandoffUI(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # the test's own data and port, only while this class runs (was set at import: other modules in the same
        # process then saw this database / port)
        (TMP / "accounts.json").write_text('{"flipkart": [{"account": 1, "email": "e2e@example.com"}]}', encoding="utf-8")
        cls.env = patch.dict(os.environ, {
            "SALEFOX_DB": str(TMP / "e2e.sqlite3"), "PRICE_WATCH_DIR": str(TMP / "watch"), "PORT": str(PORT),
            "SALEFOX_API_TOKEN": "e2e-token", "SALEFOX_RATE_LIMIT": "0", "AUTOMATION_ORDERS_LOG": str(TMP / "orders.csv"),
            "AUTOMATION_ACCOUNTS_FILE": str(TMP / "accounts.json"), "SALEFOX_ADDRESSES": str(TMP / "addresses.json")})
        cls.env.start()
        from werkzeug.serving import make_server
        from selenium import webdriver
        import app as appmod
        import order_log
        cls.appmod = appmod
        cls.patches = [patch.object(appmod, "run_scraper", fake_run_scraper), patch.object(appmod, "DATA_DIR", TMP / "data")]
        for p in cls.patches:
            p.start()
        order_log.append_order({"store": "Flipkart", "account": "1", "login_email": "9000000002", "product_name": "vivo T4 Lite 5G",
                                "quantity": 1, "payment_method": "card", "status": "Payment pending",
                                "status_title": "Payment pending (bank step not finished)", "order_id": "OD339341701691385100",
                                "recorded_at": "2026-12-17 09:40:00", "total_amount": 14999, "unit_price": 14999})
        order_log.append_order({"store": "Flipkart", "account": "1", "login_email": "9000000002", "product_name": "vivo T4 Lite 5G",
                                "quantity": 1, "payment_method": "cod", "status": "Confirmed", "order_id": "OD339341701691385101",
                                "recorded_at": "2026-12-17 09:41:00", "total_amount": 14999, "unit_price": 14999})
        order_log.append_order({"store": "Flipkart", "account": "1", "login_email": "9000000002", "product_name": "vivo T4 Lite 5G",
                                "quantity": 1, "payment_method": "card", "status": "Not placed", "order_id": "",
                                "recorded_at": "2026-12-17 09:42:00", "total_amount": 14999, "unit_price": 14999})
        cls.server = make_server("127.0.0.1", PORT, appmod.app, threaded=True)
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        o = webdriver.ChromeOptions(); o.add_argument("--headless=new"); o.add_argument("--window-size=1500,1100")
        cls.d = webdriver.Chrome(options=o); cls.d.set_page_load_timeout(30)
        # the "store window": a second Chrome with the bank replica
        s = webdriver.ChromeOptions(); s.add_argument("--headless=new"); s.add_argument("--window-size=1280,900")
        cls.store = webdriver.Chrome(options=s)
        page = TMP / "bank.html"; page.write_text(BANK_PAGE, encoding="utf-8"); cls.store.get(page.as_uri())
        SHOTS.mkdir(parents=True, exist_ok=True)

    @classmethod
    def tearDownClass(cls):
        cls.d.quit(); cls.store.quit(); cls.server.shutdown()
        for p in cls.patches:
            p.stop()
        cls.env.stop()
        shutil.rmtree(TMP, ignore_errors=True)

    # helpers (as in test_frontend_e2e)
    def js(self, script, *args):
        return self.d.execute_script(script, *args)

    def wait(self, cond, timeout=20):
        end = time.time() + timeout
        while time.time() < end:
            if self.js(cond):
                return True
            time.sleep(0.3)
        self.fail(f"timed out waiting for: {cond[:100]}")

    def shot(self, name):
        time.sleep(0.6)
        self.d.save_screenshot(str(SHOTS / f"handoff_{name}.png"))

    def search(self, q="vivo t4 lite"):
        self.d.get(BASE)
        self.wait("return document.querySelectorAll('input').length > 0")
        from selenium.webdriver.common.by import By
        from selenium.webdriver.common.keys import Keys
        # the top search box; the sidebar's "Approve each order myself" checkbox is an earlier <input> (27 Dec 2026)
        box = [e for e in self.d.find_elements(By.CSS_SELECTOR, "input[type=text], input[type=search], input:not([type])")
               if e.is_displayed()][0]
        box.clear(); box.send_keys(q); box.send_keys(Keys.ENTER)
        self.wait("return [...document.querySelectorAll('.scraper-chip')].filter(c => /\\(/.test(c.innerText)).length >= 10", 40)
        self.wait("return !!document.querySelector('.mg-toggle')")
        self.js("[...document.querySelectorAll('.mg-toggle button')].find(b => b.innerText.startsWith('All store listings')).click()")
        self.wait("return document.querySelectorAll('.product-card').length > 0")

    def open_flipkart_modal(self):
        self.js("""const btn=[...document.querySelectorAll('button')].filter(b=>b.textContent.trim()==='Order with bot');
                   for (const b of btn){ let c=b; while(c && !(c.innerText||'').includes('₹')) c=c.parentElement;
                     if (c && /flipkart/i.test(c.innerText)) { b.click(); return; } }""")
        self.wait("return !!document.querySelector('.samsung-bulk-modal-container')")

    def store_shot_data_url(self):
        return "data:image/png;base64," + self.store.get_screenshot_as_base64()

    def test_bank_otp_banner_live_click_and_type(self):
        from unified_automation import ENGINES
        eng = ENGINES["flipkart"]
        self.search()
        now = time.time()
        with eng.lock:
            saved = dict(eng.state); saved_driver = eng.driver
            eng.state.update(status="awaiting_bank", final_pending=None, otp_required=True,  # stale login flag, as on 17 Dec
                             screenshot=self.store_shot_data_url(), current_url="https://secure.indusind.com/acs/otp",
                             upi={"state": "waiting", "kind": "bank", "since": now, "deadline": now + 600, "amount": "₹14,999",
                                  "otp_needed": True, "otp_state": None, "qr": None, "order_id": "",
                                  "detail": "The bank asks for an OTP: type it in this window."})
            eng.driver = self.store
        eng.pending_bank_otp = ""
        try:
            self.open_flipkart_modal()
            # 1. the banner is the first thing in the modal body, above the live view, and its input has focus
            self.wait("return !!document.querySelector('[data-testid=bank-otp-banner]')", 15)
            first = self.js("return document.querySelector('.samsung-bulk-body').firstElementChild.getAttribute('data-testid')")
            self.assertEqual(first, "bank-otp-banner")
            banner_text = self.js("return document.querySelector('[data-testid=bank-otp-banner]').innerText")
            self.assertIn("Your bank asks for an OTP", banner_text); self.assertIn("₹14,999", banner_text)
            self.assertEqual(self.js("return document.activeElement.getAttribute('aria-label')"), "Bank OTP")
            banner_top = self.js("return document.querySelector('[data-testid=bank-otp-banner]').getBoundingClientRect().top")
            live_top = self.js("return document.querySelector('.screen-live-img').getBoundingClientRect().top")
            self.assertLess(banner_top, live_top)
            # the stale login-OTP popout must NOT cover the modal
            self.assertNotIn("Login OTP Verification", self.js("return document.body.innerText"))
            self.assertEqual(self.js("return document.querySelectorAll('[data-testid=bank-otp]').length"), 1)  # one form only
            self.assertTrue(self.js("return document.querySelector('.bank-otp-submit').disabled"))
            self.shot("1_bank_otp_banner")
            # 2. paste strips non-digits; Submit enables from 4 digits; Enter / Submit posts to /bank-otp
            self.js("""const inp=document.querySelector('[data-testid=bank-otp-banner] input'); const dt=new DataTransfer();
                       dt.setData('text/plain', 'Your OTP is 48-29 13'); inp.focus();
                       inp.dispatchEvent(new ClipboardEvent('paste', {clipboardData: dt, bubbles: true, cancelable: true}));""")
            self.wait("return document.querySelector('[data-testid=bank-otp-banner] input').value === '482913'", 5)
            self.assertFalse(self.js("return document.querySelector('.bank-otp-submit').disabled"))
            self.shot("2_bank_otp_pasted")
            self.js("document.querySelector('.bank-otp-submit').click()")
            self.wait("return document.body.innerText.includes('Typing your OTP into the bank page')", 10)
            self.assertEqual(eng.pending_bank_otp, "482913")
            self.assertNotIn("482913", " ".join(eng.state["logs"]))  # never logged
            self.shot("3_bank_otp_sent")
            # 3. a click on the live view lands on the replica's OTP box in the store window
            self.js("document.querySelector('.screen-live-img').scrollIntoView({block: 'center'})")
            time.sleep(0.4)
            self.assertEqual(self.js("return getComputedStyle(document.querySelector('.screen-live-img')).cursor"), "crosshair")
            rect = self.js("const r=document.querySelector('.screen-live-img').getBoundingClientRect(); const i=document.querySelector('.screen-live-img');"
                           "return [r.left, r.top, r.width, r.height, i.naturalWidth, i.naturalHeight]")
            left, top, width, height, nat_w, nat_h = rect
            inner_w, inner_h, dpr = self.store.execute_script("return [window.innerWidth, window.innerHeight, window.devicePixelRatio||1]")
            self.assertEqual((round(nat_w), round(nat_h)), (round(inner_w * dpr), round(inner_h * dpr)))
            ox, oy = self.store.execute_script("const r=document.getElementById('otp').getBoundingClientRect(); return [r.left+r.width/2, r.top+r.height/2]")
            scale = min(width / nat_w, height / nat_h)
            drawn_w, drawn_h = nat_w * scale, nat_h * scale
            px = left + (width - drawn_w) / 2 + ox * dpr * scale
            py = top + (height - drawn_h) / 2 + oy * dpr * scale
            from selenium.webdriver.common.actions.action_builder import ActionBuilder
            ab = ActionBuilder(self.d); ab.pointer_action.move_to_location(int(px), int(py)).click(); ab.perform()
            self.wait("return (document.querySelector('.live-type-result')||{}).innerText?.startsWith('Clicked')", 10)
            self.assertEqual(self.store.execute_script("return document.activeElement.id"), "otp")
            self.assertIn("input#otp", self.js("return document.querySelector('.live-type-result').innerText"))
            self.assertIn("Clicks and typing go to the store window on the owner's computer", self.js("return document.body.innerText"))
            # 4. the type-in row types into the focused box and presses Enter
            from selenium.webdriver.common.by import By
            box = self.d.find_element(By.ID, "live-type-flipkart")
            box.send_keys("123456")
            self.assertTrue(self.js("return document.querySelector('.live-type-enter input').checked"))
            self.js("document.querySelector('.live-type-send').click()")
            self.wait("return (document.querySelector('.live-type-result')||{}).innerText === 'Typed 6 characters and pressed Enter.'", 10)
            self.assertEqual(self.store.execute_script("return document.getElementById('otp').value"), "123456")
            self.assertEqual(self.store.title, "entered:123456")
            self.assertEqual(self.js("return document.getElementById('live-type-flipkart').value"), "")
            logs = " ".join(eng.state["logs"])
            self.assertIn("typed 6 character(s)", logs); self.assertNotIn("123456", logs)
            with eng.lock:  # the next live frame shows the typed digits in the store window
                eng.state["screenshot"] = self.store_shot_data_url()
            time.sleep(1.0)
            self.shot("4_live_click_and_typed")
            self.store.save_screenshot(str(SHOTS / "handoff_store_window_after_typing.png"))
        finally:
            eng.pending_bank_otp = ""
            with eng.lock:
                eng.state.clear(); eng.state.update(saved); eng.driver = saved_driver

    def test_netbanking_shows_the_bank_login_note_not_the_card_otp_box(self):
        # 24 Dec 2026 live (Samsung net banking, HDFC login page): the card-style 'Your bank asks for an OTP / Bank OTP /
        # Submit OTP' box was shown. Net banking: 'Log in at your bank in the live view (the app never types bank details)'.
        from unified_automation import ENGINES
        eng = ENGINES["flipkart"]
        self.search()
        now = time.time()
        with eng.lock:
            saved = dict(eng.state); saved_driver = eng.driver
            eng.state.update(status="awaiting_bank", final_pending=None, otp_required=True,
                             screenshot=self.store_shot_data_url(), current_url="https://merchant.now.hdfc.bank.in/epi-ui/",
                             notification={"status": "Awaiting your bank login", "card": "Card ending in NETBANKING",
                                           "method": "netbanking"},
                             upi={"state": "waiting", "kind": "bank", "method": "netbanking", "since": now,
                                  "deadline": now + 600, "amount": "₹48,999", "otp_needed": False, "otp_state": None,
                                  "qr": None, "order_id": "",
                                  "detail": "Log in at your bank in the live view (the app never types bank details)."})
            eng.driver = self.store
        try:
            self.open_flipkart_modal()
            self.wait("return !!document.querySelector('[data-testid=bank-login-banner]')", 15)
            text = self.js("return document.querySelector('.samsung-bulk-modal-container').innerText")
            self.assertIn("Log in at your bank in the live view", text)
            self.assertIn("the app never types bank details", text)
            self.assertEqual(self.js("return document.querySelectorAll('[data-testid=bank-otp-banner], [data-testid=bank-otp]').length"), 0)
            self.assertNotIn("Your bank asks for an OTP", text)
            self.assertNotIn("Submit OTP", text)
            self.assertNotIn("Login OTP Verification", self.js("return document.body.innerText"))
            self.shot("6_netbanking_login_note")
            # the same window with a CARD bank step still shows the OTP box
            with eng.lock:
                eng.state["upi"] = dict(eng.state["upi"], method="card", otp_needed=True)
                eng.state["notification"] = {"status": "Awaiting card OTP", "card": "Card ending in 1111", "method": "card"}
            self.wait("return !!document.querySelector('[data-testid=bank-otp-banner]')", 15)
            self.assertEqual(self.js("return document.querySelectorAll('[data-testid=bank-login-banner]').length"), 0)
            self.shot("7_card_otp_box")
        finally:
            with eng.lock:
                eng.state.clear(); eng.state.update(saved); eng.driver = saved_driver

    def test_orders_payment_pending_is_amber(self):
        self.d.get(BASE)
        self.wait("return document.querySelectorAll('input').length > 0")
        self.js("[...document.querySelectorAll('a,button,li,div,span')].find(x => x.childElementCount===0 && x.textContent.trim()==='Orders').click()")
        self.wait("return document.querySelectorAll('.order-status').length >= 3", 15)
        rows = self.js("return [...document.querySelectorAll('.order-status')].map(e => [e.innerText.trim(), e.className, getComputedStyle(e).color])")
        by_status = {text: (cls, color) for text, cls, color in rows}
        self.assertEqual(by_status["Payment pending"][0], "order-status wait")
        self.assertEqual(by_status["Payment pending"][1], "rgb(180, 83, 9)")   # amber, not green
        self.assertEqual(by_status["Confirmed"][0], "order-status ok")
        self.assertEqual(by_status["Confirmed"][1], "rgb(21, 128, 61)")        # green
        self.assertEqual(by_status["Not placed"][0], "order-status bad")
        self.assertEqual(by_status["Not placed"][1], "rgb(185, 28, 28)")       # red
        self.js("document.querySelector('.order-status').scrollIntoView({block: 'center'})")
        self.shot("5_orders_status_colours")


if __name__ == "__main__":
    unittest.main()
