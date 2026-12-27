"""In-app Update banner, light-mode switch and the single-user sidebar, end to end in headless Chrome (27 Dec 2026,
public app steps 12-14).

The real built dashboard (sale-fox-frontend-main/dist, `npm run build`) and the real Flask app on a spare port with a
temporary data root and a temporary install root whose update.py is tests_data/fake_update.py (it simulates the
detached updater: progress lines, then 'updated' or 'rolled back'). No GitHub, LaunchAgent, store, store profile or
live app is touched.
Run: SALEFOX_E2E=1 SALEFOX_E2E_PORT=5531 SALEFOX_E2E_SHOTS=<folder> python -m unittest test_update_e2e
"""
import json
import os
import shutil
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE / "automation"))

E2E = os.environ.get("SALEFOX_E2E") == "1"
PORT = int(os.environ.get("SALEFOX_E2E_PORT", "5531"))
BASE = f"http://127.0.0.1:{PORT}"
SHOTS = os.environ.get("SALEFOX_E2E_SHOTS", "")


@unittest.skipUnless(E2E, "dashboard E2E (set SALEFOX_E2E=1)")
class UpdateBannerE2E(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = Path(tempfile.mkdtemp(prefix="s12_e2e_"))
        cls.home, cls.data = tmp / "Scalefox", tmp / "ScalefoxData"
        cls.home.mkdir()
        cls.data.mkdir()
        shutil.copy(HERE / "tests_data" / "fake_update.py", cls.home / "update.py")
        (cls.home / "VERSION").write_text("v1.2.0\n")
        (cls.home / "latest.txt").write_text("v1.3.0")
        (cls.home / "delay.txt").write_text("0.6")
        d = cls.data
        cls.settings = d / "settings.json"
        cls.settings.write_text(json.dumps({"schema_version": 1, "port": PORT, "host": "127.0.0.1",
                                            "setup_wizard": {"status": "dismissed", "step": "welcome"}}))
        cls.env = patch.dict(os.environ, {
            "SALEFOX_DATA_DIR": str(d), "SCALEFOX_HOME": str(cls.home), "SALEFOX_DB": str(d / "db" / "e2e.sqlite3"),
            "PRICE_WATCH_DIR": str(d / "watch"), "PORT": str(PORT), "SALEFOX_API_TOKEN": "e2e-token",
            "SALEFOX_RATE_LIMIT": "0", "AUTOMATION_ACCOUNTS_FILE": str(d / "accounts.json"),
            "SALEFOX_SETTINGS_FILE": str(cls.settings), "SALEFOX_ADDRESSES": str(d / "accounts" / "addresses.json")})
        cls.env.start()
        import app_paths
        import app_update
        import account_setup
        import app as appmod
        from werkzeug.serving import make_server
        app_update._cache.update(module=None, key=None, check=None, checked=0.0)
        # /health's version in an installed app = the running release (here: the fake install's VERSION)
        cls.patches = [patch.object(app_paths, "version",
                                    lambda: (cls.home / "VERSION").read_text().strip()),
                       patch.object(account_setup, "single_user_mode", return_value=True)]
        for p in cls.patches:
            p.start()
        cls.server = make_server("127.0.0.1", PORT, appmod.app, threaded=True)
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        from selenium import webdriver
        o = webdriver.ChromeOptions()
        o.add_argument("--headless=new")
        o.add_argument("--window-size=1400,950")
        o.add_argument(f"--user-data-dir={Path(tempfile.mkdtemp(prefix='s12_chrome_'))}")  # throwaway profile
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
            time.sleep(0.2)
        panel = self.js("const p = document.querySelector('[data-testid=update-panel]'); return p ? p.innerText : '(no panel)'")
        self.fail(f"timed out waiting for: {cond[:120]} | panel says: {panel}")

    def panel(self):
        return self.js("const p = document.querySelector('[data-testid=update-panel]'); return p ? p.innerText : ''")

    def sidebar(self):
        return self.js("return document.querySelector('.sidebar-nav').innerText")

    def open_app(self):
        import app_update
        app_update._cache.update(check=None, checked=0.0)  # a restarted app checks again
        self.d.get(BASE + "/")
        self.wait("return !!document.querySelector('[data-testid=update-panel]')")

    def shot(self, name):
        if SHOTS:
            Path(SHOTS).mkdir(parents=True, exist_ok=True)
            self.d.save_screenshot(str(Path(SHOTS) / name))

    def set_settings(self, **kw):
        data = json.loads(self.settings.read_text())
        data.update(kw)
        self.settings.write_text(json.dumps(data))

    # ---------------------------------------------------------------- the flow
    def test_1_sidebar_hides_owner_tools_until_advanced(self):
        self.open_app()
        self.wait("return document.querySelector('.sidebar-nav').innerText.includes('Account Setup')")
        time.sleep(0.8)  # the advanced flag arrives after the first paint
        nav = self.sidebar()
        self.assertNotIn("Admin dashboard", nav)
        self.assertNotIn("Payment tests", nav)
        self.shot("01_sidebar_single_user.png")
        self.set_settings(show_advanced_setup=True)
        self.open_app()
        self.wait("return document.querySelector('.sidebar-nav').innerText.includes('Admin dashboard')")
        self.assertIn("Payment tests", self.sidebar())
        self.shot("02_sidebar_advanced.png")
        self.set_settings(show_advanced_setup=False)

    def test_2_banner_disabled_while_a_checkout_runs(self):
        import unified_automation as ua
        engine = ua.ENGINES["flipkart"]
        old = engine.state["status"]
        engine.state["status"] = "running"
        try:
            self.open_app()
            self.wait("return !!document.querySelector('[data-testid=update-banner]')")
            self.assertIn("Update available v1.3.0", self.panel())
            self.assertTrue(self.js("return document.querySelector('[data-testid=update-button]').disabled"))
            self.assertIn("Flipkart is busy", self.panel())
            self.shot("03_update_blocked_by_run.png")
        finally:
            engine.state["status"] = old

    def test_3_update_progress_then_new_version(self):
        self.open_app()
        self.wait("return !!document.querySelector('[data-testid=update-button]') && "
                  "!document.querySelector('[data-testid=update-button]').disabled")
        self.assertIn("You have v1.2.0", self.panel())
        self.shot("04_update_available.png")
        self.js("document.querySelector('[data-testid=update-button]').click()")
        self.wait("return !!document.querySelector('[data-testid=update-progress]')")
        self.wait("return document.querySelector('[data-testid=update-progress]').innerText.includes('%') || "
                  "document.querySelector('[data-testid=update-progress] div[style*=\"width\"]') !== null", 10)
        self.wait("return /backing up|downloading|installing|self-test/.test("
                  "document.querySelector('[data-testid=update-progress]').innerText)", 10)
        self.shot("05_update_progress.png")
        self.wait("return !!document.querySelector('[data-testid=update-result]')", 30)
        self.assertIn("Updated to v1.3.0", self.panel())
        self.assertIn("Scalefox v1.3.0", self.panel())
        self.assertIsNone(self.js("return document.querySelector('[data-testid=update-banner]')"))
        self.shot("06_update_done.png")
        calls = [json.loads(l) for l in (self.home / "calls.jsonl").read_text().splitlines()]
        self.assertEqual(sum(c["call"] == "spawn" for c in calls), 1)

    def test_4_rollback_shows_the_reason(self):
        (self.home / "latest.txt").write_text("v1.4.0")
        (self.home / "outcome.txt").write_text("rollback")
        (self.home / "delay.txt").write_text("0.2")
        self.open_app()
        self.wait("return !!document.querySelector('[data-testid=update-button]') && "
                  "document.querySelector('[data-testid=update-banner]').innerText.includes('v1.4.0')")
        self.js("document.querySelector('[data-testid=update-button]').click()")
        self.wait("return !!document.querySelector('[data-testid=update-result]') && "
                  "document.querySelector('[data-testid=update-result]').innerText.includes('Rolled back')", 30)
        text = self.panel()
        # 28 Dec 2026: short headline; the reason is folded under Details
        self.assertIn("Update to v1.4.0 failed - your data was kept", text)
        self.assertIn("Rolled back to v1.3.0.", text)
        self.assertIn("Running v1.3.0", text)
        self.assertNotIn("did not answer", text)  # folded
        self.shot("07_update_rolled_back.png")
        self.js("document.querySelector('[data-testid=update-result-details] summary').click()")
        self.wait("return document.querySelector('[data-testid=update-result-details]').open")
        self.assertIn("v1.4.0 did not answer /health within 90 s", self.panel())
        self.shot("07b_update_rolled_back_details.png")
        # after a reload (the app restarted) the result is still shown until OK
        self.open_app()
        self.wait("return !!document.querySelector('[data-testid=update-result]')")
        self.js("[...document.querySelectorAll('[data-testid=update-result] button')].find(b => b.innerText === 'OK').click()")
        self.wait("return !document.querySelector('[data-testid=update-result]')")

    def test_4b_traceback_stays_in_the_details(self):
        (self.home / "latest.txt").write_text("v1.5.0")
        (self.home / "outcome.txt").write_text("traceback")
        (self.home / "delay.txt").write_text("0.2")
        self.open_app()
        self.wait("return !!document.querySelector('[data-testid=update-button]') && "
                  "document.querySelector('[data-testid=update-banner]').innerText.includes('v1.5.0')")
        self.js("document.querySelector('[data-testid=update-button]').click()")
        self.wait("return !!document.querySelector('[data-testid=update-result]') && "
                  "document.querySelector('[data-testid=update-result]').innerText.includes('failed')", 30)
        headline = self.js("return document.querySelector('[data-testid=update-result-headline]').innerText")
        self.assertEqual(headline, "Update to v1.5.0 failed - your data was kept")
        self.assertNotIn("Traceback", self.panel())
        self.shot("09_update_failed_headline.png")
        self.js("document.querySelector('[data-testid=update-result-details] summary').click()")
        self.wait("return document.querySelector('[data-testid=update-result-details]').open")
        self.assertIn("Traceback", self.panel())
        # the folded text wraps inside the sidebar: nothing sticks out of the result box
        widths = self.js("const b = document.querySelector('[data-testid=update-result]');"
                         "const p = b.querySelector('pre'); return [b.scrollWidth, b.clientWidth, p.scrollWidth, p.clientWidth]")
        self.assertLessEqual(widths[0], widths[1] + 1, widths)
        self.assertLessEqual(widths[2], widths[3] + 1, widths)
        self.shot("10_update_failed_details.png")
        self.js("[...document.querySelectorAll('[data-testid=update-result] button')].find(b => b.innerText === 'OK').click()")
        (self.home / "outcome.txt").write_text("ok")

    def test_5_light_mode_switch(self):
        self.open_app()
        self.wait("return !!document.querySelector('[data-testid=light-mode-toggle]')")
        self.assertEqual(self.js("return document.querySelector('[data-testid=light-mode-toggle]').innerText"), "Light mode on")
        self.shot("08_light_mode_on.png")
        self.js("document.querySelector('[data-testid=light-mode-toggle]').click()")
        self.wait("return document.querySelector('[data-testid=light-mode-toggle]').innerText === 'Light mode off'")
        self.assertIs(json.loads(self.settings.read_text())["light_mode"], False)
        self.js("document.querySelector('[data-testid=light-mode-toggle]').click()")
        self.wait("return document.querySelector('[data-testid=light-mode-toggle]').innerText === 'Light mode on'")

    def test_6_store_health_switch(self):
        # 28 Dec 2026: "Check stores every 6 hours" - OFF by default in an installed app; the click saves settings.json
        with patch.dict(os.environ, {"STORE_HEALTH_INTERVAL_HOURS": "6"}):
            self.open_app()
            self.wait("return !!document.querySelector('[data-testid=store-health-toggle]')")
            label = self.js("return document.querySelector('[data-testid=store-health-toggle]').innerText")
            self.assertEqual(label.strip(), "Check stores every 6 hours")
            self.assertFalse(self.js("return document.querySelector('[data-testid=store-health-checkbox]').checked"))
            self.shot("11_store_health_off.png")
            self.js("document.querySelector('[data-testid=store-health-checkbox]').click()")
            self.wait("return document.querySelector('[data-testid=store-health-checkbox]').checked")
            self.assertIs(json.loads(self.settings.read_text())["store_health"], True)
            self.shot("12_store_health_on.png")
            self.js("document.querySelector('[data-testid=store-health-checkbox]').click()")
            self.wait("return !document.querySelector('[data-testid=store-health-checkbox]').checked")
            self.assertIs(json.loads(self.settings.read_text())["store_health"], False)
        with patch.dict(os.environ, {"STORE_HEALTH_INTERVAL_HOURS": "0"}):
            self.open_app()
            time.sleep(0.8)
            self.assertIsNone(self.js("return document.querySelector('[data-testid=store-health-toggle]')"))


if __name__ == "__main__":
    unittest.main()
