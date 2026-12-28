"""Light mode (27 Dec 2026, public app step 13): settings in one place, the window cap, the live-view rate and the
idle-window closer. No Chrome is opened: engines are small fakes with a mock driver."""
import json
import os
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parent / "automation"))
import tests_support  # noqa: E402,F401
import light_mode as lm  # noqa: E402


class FakeEngine:
    def __init__(self, brand, status="idle", driver=True):
        self.brand = brand
        self.store_key = brand.lower()
        self.lock = threading.Lock()
        self.state = {"status": status}
        self.driver = MagicMock(name=f"{brand}-driver") if driver else None
        self.driver_account = 1 if driver else None
        self.run_thread = None
        self.bulk = None
        self.logs = []
        self.cancelled = False

    def log(self, message, level="INFO"):
        self.logs.append((level, message))

    def raise_if_cancelled(self):
        if self.cancelled:
            raise RuntimeError("Automation was stopped.")


class SettingsCase(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="light_"))
        self.settings = self.tmp / "settings.json"
        self.env = patch.dict(os.environ, {"SALEFOX_SETTINGS_FILE": str(self.settings)})
        self.env.start()
        os.environ.pop("SCALEFOX_HOME", None)
        lm._idle_since.clear()
        self.ram = patch.object(lm, "total_ram_gb", return_value=8.0)  # an 8 GB laptop: the default stays 4
        self.ram.start()

    def tearDown(self):
        self.ram.stop()
        self.env.stop()

    def write(self, **data):
        self.settings.write_text(json.dumps({"schema_version": 1, "port": 5077, **data}), encoding="utf-8")


class DefaultsTests(SettingsCase):
    def test_off_for_a_developer_checkout_on_for_an_installed_app(self):
        self.assertFalse(lm.enabled())
        self.assertEqual((lm.max_windows(), lm.live_view_interval(), lm.idle_close_minutes()), (0, 0.35, 0.0))
        with patch.dict(os.environ, {"SCALEFOX_HOME": str(self.tmp / "Scalefox")}):
            self.assertTrue(lm.enabled())
            self.assertEqual((lm.max_windows(), lm.live_view_interval(), lm.idle_close_minutes()), (4, 2.0, 10.0))

    def test_the_setting_wins_over_the_default_both_ways(self):
        self.write(light_mode=True)
        self.assertTrue(lm.enabled())
        with patch.dict(os.environ, {"SCALEFOX_HOME": str(self.tmp / "Scalefox")}):
            self.write(light_mode=False, port=5078)  # different size: the cache notices the change
            self.assertFalse(lm.enabled())
            self.assertEqual(lm.max_windows(), 0)

    def test_custom_numbers_and_invalid_ones_fall_back(self):
        self.write(light_mode=True, max_chrome_windows=2, live_view_interval_s=3.5, idle_close_minutes=0)
        self.assertEqual((lm.max_windows(), lm.live_view_interval(), lm.idle_close_minutes()), (2, 3.5, 0.0))
        self.write(light_mode=True, max_chrome_windows=99, live_view_interval_s="x", idle_close_minutes=True)
        self.assertEqual((lm.max_windows(), lm.live_view_interval(), lm.idle_close_minutes()), (4, 2.0, 10.0))

    def test_default_window_cap_follows_the_memory(self):
        # 28 Dec 2026 client laptop (31 GB): 4 windows closed the Croma sign-in window and stopped the Reliance search.
        self.assertEqual([lm.default_max_windows(g) for g in (0, 4, 8, 11.9, 12, 16, 19.9, 20, 24, 28, 31.4, 64)],
                         [4, 4, 4, 4, 6, 6, 6, 8, 8, 10, 10, 10])
        with patch.dict(os.environ, {"SCALEFOX_HOME": str(self.tmp / "Scalefox")}), \
                patch.object(lm, "total_ram_gb", return_value=31.4):
            self.assertEqual(lm.max_windows(), 10)
            self.assertEqual(lm.config()["max_chrome_windows"], 10)
            self.write(max_chrome_windows=3)  # a saved value still wins
            self.assertEqual(lm.max_windows(), 3)

    def test_total_ram_is_read_on_this_computer(self):
        lm._ram_cache.clear()
        self.ram.stop()
        try:
            self.assertGreater(lm.total_ram_gb(), 0.5)
        finally:
            self.ram.start()
            lm._ram_cache.clear()

    def test_live_view_is_fast_while_the_person_works_in_the_window(self):
        self.write(light_mode=True)
        e = FakeEngine("Flipkart", "running")
        self.assertEqual(lm.live_view_interval(e), 2.0)
        for state in ({"status": "awaiting_bank"}, {"status": "running", "otp_required": True},
                      {"status": "running", "final_pending": {"label": "Place order"}},
                      {"status": "running", "upi": {"state": "waiting"}}):
            e.state = state
            self.assertEqual(lm.live_view_interval(e), 0.35, state)
        e.state = {"status": "idle"}
        e.show_browser = True  # Account Setup sign-in window
        self.assertEqual(lm.live_view_interval(e), 0.35)

    def test_save_validates_and_keeps_the_other_settings(self):
        self.write(setup_wizard={"status": "done"}, host="127.0.0.1")
        with self.assertRaises(ValueError) as ctx:
            lm.save({"light_mode": "yes", "max_chrome_windows": 0, "live_view_interval_s": 60})
        for word in ("light_mode", "max_chrome_windows", "live_view_interval_s"):
            self.assertIn(word, str(ctx.exception))
        out = lm.save({"light_mode": True, "max_chrome_windows": 3, "idle_close_minutes": 15})
        self.assertEqual((out["light_mode"], out["max_chrome_windows"], out["idle_close_minutes"]), (True, 3, 15.0))
        saved = json.loads(self.settings.read_text())
        self.assertEqual((saved["setup_wizard"], saved["host"], saved["port"]), ({"status": "done"}, "127.0.0.1", 5077))
        self.assertEqual((saved["light_mode"], saved["max_chrome_windows"]), (True, 3))
        self.assertEqual(lm.config()["effective"]["max_chrome_windows"], 3)


class StoreHealthSettingTests(SettingsCase):
    """28 Dec 2026 (step-15 fix): the background store check is OFF in an installed single-user app unless
    settings.json "store_health" is true; a developer / owner checkout keeps it on; the env 0 turns it off everywhere."""

    def test_defaults_and_setting(self):
        self.assertTrue(lm.store_health_enabled())  # developer checkout: unchanged (on)
        with patch.dict(os.environ, {"SCALEFOX_HOME": str(self.tmp / "Scalefox"), "STORE_HEALTH_INTERVAL_HOURS": "6"}):
            self.assertFalse(lm.store_health_enabled())
            self.assertFalse(lm.config()["store_health"])
            self.write(store_health=True)
            self.assertTrue(lm.store_health_enabled())
            self.assertTrue(lm.config()["store_health"])
            with patch.dict(os.environ, {"STORE_HEALTH_INTERVAL_HOURS": "0"}):
                self.assertFalse(lm.config()["store_health"])  # env 0 = off whatever the file says
                self.assertEqual(lm.config()["store_health_interval_hours"], 0.0)
        self.write(store_health=False, port=5078)
        self.assertFalse(lm.store_health_enabled())

    def test_save_validates_the_flag(self):
        with patch.dict(os.environ, {"SCALEFOX_HOME": str(self.tmp / "Scalefox"), "STORE_HEALTH_INTERVAL_HOURS": "6"}):
            self.assertTrue(lm.save({"store_health": True})["store_health"])
            self.assertTrue(json.loads(self.settings.read_text())["store_health"])
            with self.assertRaises(ValueError):
                lm.save({"store_health": "yes"})


class StoreHealthSchedulerTests(unittest.TestCase):
    """store_health.start_scheduler with a fake clock (no thread sleeps, no store searched)."""

    def run_loop(self, enabled, first_delay_s, ticks, interval_h=6.0):
        import store_health as sh
        clock = {"t": 1000.0}
        runs = []

        def sleep(s):
            if len(clock.setdefault("log", [])) >= ticks:
                raise SystemExit  # end the loop
            clock["log"].append(s)
            clock["t"] += max(s, 1.0)

        threads = []

        class InlineThread:
            def __init__(self, target, name=None, daemon=None):
                threads.append(target)

            def start(self):
                pass

        # 27 Dec 2026 (release run flake): fake the clock for store_health ONLY. Patching sh.time.sleep patched the
        # GLOBAL time module, so a background thread left by an earlier test (same process) called the fake sleep,
        # moved the clock and ended this loop early. A module-local stand-in for `time` cannot be touched by others.
        import time as real_time
        import types
        fake_time = types.SimpleNamespace(**{k: getattr(real_time, k) for k in dir(real_time) if not k.startswith("__")})
        fake_time.time = lambda: clock["t"]
        fake_time.sleep = sleep
        with patch.object(sh, "time", fake_time), \
                patch.object(sh.threading, "Thread", InlineThread), \
                patch.object(sh, "run_checks", side_effect=lambda: runs.append(clock["t"]) or {"stores": {}}):
            sh.start_scheduler(interval_h, enabled=enabled, first_delay_s=first_delay_s)
            try:
                threads[0]()
            except SystemExit:
                pass
        return [t - 1000.0 for t in runs]

    def test_installed_first_run_after_the_full_interval_not_60_s(self):
        runs = self.run_loop(lambda: True, 6 * 3600, ticks=900)  # 900 one-minute ticks = 15 h
        self.assertTrue(runs)
        self.assertGreaterEqual(runs[0], 6 * 3600)
        self.assertLess(runs[0], 6 * 3600 + 61)
        self.assertGreaterEqual(runs[1] - runs[0], 6 * 3600)

    def test_off_never_runs_and_developer_default_starts_after_60_s(self):
        self.assertEqual(self.run_loop(lambda: False, 6 * 3600, ticks=900), [])
        self.assertEqual(self.run_loop(lambda: True, None, ticks=3)[0], 60.0)

    def test_turning_on_waits_a_full_interval(self):
        state = {"n": 0}

        def enabled():  # off for the first ~2 h, then on
            state["n"] += 1
            return state["n"] > 240
        runs = self.run_loop(enabled, 6 * 3600, ticks=900)
        self.assertTrue(runs)
        self.assertGreaterEqual(runs[0], 2 * 3600 + 6 * 3600 - 120)

    def test_zero_interval_starts_nothing(self):
        import store_health as sh
        self.assertIsNone(sh.start_scheduler(0, enabled=lambda: True))

    def test_start_up_log_tells_the_real_state(self):
        import store_health as sh

        class NoThread:
            def __init__(self, target, name=None, daemon=None):
                pass

            def start(self):
                pass

        def line(enabled, first_delay_s):
            with patch.object(sh.threading, "Thread", NoThread), self.assertLogs("store-health", "INFO") as logs:
                sh.start_scheduler(6.0, enabled=enabled, first_delay_s=first_delay_s)
            return logs.output[-1]

        off = line(lambda: False, 6 * 3600)
        self.assertIn("Store health checks: off (turn on in the sidebar: Check stores every 6 hours).", off)
        self.assertNotIn("every 6 h,", off)
        self.assertIn("Store health checks: every 6 h, first check in 6 h.", line(lambda: True, 6 * 3600))
        self.assertIn("Store health checks: every 6 h, first check in 1 min.", line(None, None))
        self.assertIn("Store health checks: off", line(lambda: 1 / 0, None))  # unreadable setting = off


class WindowCapTests(SettingsCase):
    def setUp(self):
        super().setUp()
        self.write(light_mode=True, max_chrome_windows=2)

    def test_free_slot_returns_at_once(self):
        me = FakeEngine("Amazon", driver=False)
        others = [FakeEngine("Flipkart", "running")]
        lm.wait_for_window_slot(me, others + [me], sleep=self.fail)
        self.assertIsNotNone(others[0].driver)

    def test_light_mode_off_never_limits(self):
        self.write(light_mode=False)
        me = FakeEngine("Amazon", driver=False)
        busy = [FakeEngine(f"S{i}", "running") for i in range(8)]
        lm.wait_for_window_slot(me, busy + [me], sleep=self.fail)

    def test_an_idle_window_is_closed_to_make_room(self):
        me = FakeEngine("Amazon", driver=False)
        busy, idle = FakeEngine("Flipkart", "running"), FakeEngine("Croma", "completed")
        driver = idle.driver
        lm.wait_for_window_slot(me, [busy, idle, me], sleep=self.fail)
        driver.quit.assert_called_once()
        self.assertIsNone(idle.driver)
        self.assertIsNotNone(busy.driver)
        busy.driver.quit.assert_not_called()
        self.assertIn("sign-in is kept", idle.logs[-1][1])

    def test_waits_for_a_busy_window_then_goes_on(self):
        me = FakeEngine("Amazon", driver=False)
        a, b = FakeEngine("Flipkart", "running"), FakeEngine("JioMart", "awaiting_bank")
        sleeps = []

        def sleep(s):
            sleeps.append(s)
            a.state["status"] = "running"
            if len(sleeps) == 3:  # the Flipkart run ends and its window closes
                a.driver = None
        lm.wait_for_window_slot(me, [a, b, me], sleep=sleep)
        self.assertEqual(len(sleeps), 3)
        self.assertEqual(sum("waits for one to finish" in m for _, m in me.logs), 1)  # told once
        b.driver.quit.assert_not_called()  # a payment window is never closed

    def test_stop_ends_the_wait_and_timeout_refuses(self):
        me = FakeEngine("Amazon", driver=False)
        pool = [FakeEngine("Flipkart", "running"), FakeEngine("JioMart", "running"), me]

        def stop(_s):
            me.cancelled = True
        with self.assertRaises(RuntimeError) as ctx:
            lm.wait_for_window_slot(me, pool, sleep=stop)
        self.assertIn("stopped", str(ctx.exception))
        me.cancelled = False
        t = [0.0]

        def clock():
            t[0] += 61.0
            return t[0]
        with self.assertRaises(RuntimeError) as ctx:
            lm.wait_for_window_slot(me, pool, timeout_s=120, sleep=lambda s: None, clock=clock)
        self.assertIn("Nothing was ordered", str(ctx.exception))
        self.assertIn("max_chrome_windows in settings.json", str(ctx.exception))
        self.assertNotIn("in Settings", str(ctx.exception))  # there is no such screen

    def test_busy_covers_bulk_upi_thread_signin_and_keepalive(self):
        e = FakeEngine("Flipkart", "completed")
        self.assertFalse(lm.engine_busy(e))
        e.bulk = {"status": "paused"}
        self.assertTrue(lm.engine_busy(e))
        e.bulk = None
        e.state["upi"] = {"state": "waiting"}
        self.assertTrue(lm.engine_busy(e))
        e.state.pop("upi")
        alive = MagicMock()
        alive.is_alive.return_value = True
        e.run_thread = alive
        self.assertTrue(lm.engine_busy(e))
        e.run_thread = None
        import account_setup
        with patch.dict(account_setup._watchers, {"flipkart:2": object()}):
            self.assertTrue(lm.engine_busy(e))
        import keep_signed_in
        with patch.object(keep_signed_in, "current_check", return_value={"store": "flipkart"}):
            self.assertTrue(lm.engine_busy(e))
        e.state["status"] = "paused"  # any status not known to be idle counts as busy
        self.assertTrue(lm.engine_busy(e))


class IdleCloserTests(SettingsCase):
    def setUp(self):
        super().setUp()
        self.write(light_mode=True, idle_close_minutes=10)

    def test_closes_after_the_idle_time_only(self):
        a, b = FakeEngine("Flipkart", "completed"), FakeEngine("Amazon", "idle", driver=False)
        self.assertEqual(lm.sweep_idle_windows([a, b], now=1000), [])
        self.assertEqual(lm.sweep_idle_windows([a, b], now=1000 + 9 * 60), [])
        drv = a.driver
        self.assertEqual(lm.sweep_idle_windows([a, b], now=1000 + 10 * 60), ["flipkart"])
        drv.quit.assert_called_once()
        self.assertIsNone(a.driver)

    def test_never_while_any_store_is_busy_and_the_clock_restarts(self):
        idle, busy = FakeEngine("Flipkart", "completed"), FakeEngine("Amazon", "awaiting_upi_qr")
        lm.sweep_idle_windows([idle, busy], now=0)
        self.assertEqual(lm.sweep_idle_windows([idle, busy], now=3600), [])
        idle.driver.quit.assert_not_called()
        busy.state["status"] = "idle"
        busy.driver = None
        self.assertEqual(lm.sweep_idle_windows([idle, busy], now=3700), [])   # clock starts again here
        self.assertEqual(lm.sweep_idle_windows([idle, busy], now=3700 + 600), ["flipkart"])

    def test_a_new_window_restarts_the_clock_and_off_means_never(self):
        a = FakeEngine("Flipkart", "idle")
        lm.sweep_idle_windows([a], now=0)
        a.driver = MagicMock()  # a new window opened meanwhile
        self.assertEqual(lm.sweep_idle_windows([a], now=700), [])
        self.assertEqual(lm.sweep_idle_windows([a], now=1300), ["flipkart"])
        self.write(light_mode=True, idle_close_minutes=0)
        b = FakeEngine("Croma", "idle")
        lm.sweep_idle_windows([b], now=0)
        self.assertEqual(lm.sweep_idle_windows([b], now=10 ** 6), [])
        self.write(light_mode=False, idle_close_minutes=10)
        self.assertEqual(lm.sweep_idle_windows([b], now=2 * 10 ** 6), [])


class EngineWiringTests(SettingsCase):
    def test_launch_browser_asks_for_a_slot_before_a_new_window(self):
        import unified_automation as ua
        engine = ua.AutomationEngine("Flipkart", "https://www.flipkart.com", "flipkart")
        with patch.object(ua.light_mode, "wait_for_window_slot", side_effect=RuntimeError("no slot")) as slot:
            with self.assertRaises(RuntimeError):
                engine.launch_browser(1)
        slot.assert_called_once_with(engine)

    def test_reusing_the_open_window_needs_no_slot(self):
        import unified_automation as ua
        engine = ua.AutomationEngine("Flipkart", "https://www.flipkart.com", "flipkart")
        engine.driver, engine.driver_account = MagicMock(window_handles=["a"], current_window_handle="a"), 1
        with patch.object(ua.light_mode, "wait_for_window_slot") as slot, \
                patch.object(ua.review_guard, "install"), patch.object(engine, "start_screen_capture"):
            engine.launch_browser(1)
        slot.assert_not_called()

    def test_capture_loop_sleeps_the_light_mode_interval(self):
        import unified_automation as ua
        engine = ua.AutomationEngine("Flipkart", "https://www.flipkart.com", "flipkart")
        engine.driver = MagicMock()
        engine.driver.execute_cdp_cmd.return_value = {"data": "AAA"}
        seen = []

        def interval(e):
            seen.append(e)
            engine.stop_capture.set()
            return 0.01
        with patch.object(ua.light_mode, "live_view_interval", side_effect=interval):
            engine.start_screen_capture()
            engine.capture_thread.join(5)
        self.assertEqual(seen, [engine])
        self.assertTrue(engine.state["screenshot"].endswith("AAA"))


class RouteTests(SettingsCase):
    def setUp(self):
        super().setUp()
        import app as appmod
        self.appmod = appmod
        self.client = tests_support.use_authed_client(appmod.app).test_client()

    def test_get_and_put(self):
        r = self.client.get("/api/settings/light-mode")
        self.assertEqual(r.status_code, 200)
        self.assertFalse(r.get_json()["light_mode"])
        r = self.client.put("/api/settings/light-mode", json={"light_mode": True, "max_chrome_windows": 3})
        self.assertEqual(r.status_code, 200, r.get_json())
        self.assertEqual(r.get_json()["effective"]["max_chrome_windows"], 3)
        self.assertEqual(self.client.put("/api/settings/light-mode", json={"light_mode": 1}).status_code, 400)
        with patch.object(self.appmod, "_is_admin", return_value=False):
            self.assertEqual(self.client.put("/api/settings/light-mode", json={"light_mode": False}).status_code, 403)
        self.assertTrue(json.loads(self.settings.read_text())["light_mode"])
        r = self.client.put("/api/settings/light-mode", json={"store_health": False})
        self.assertEqual(r.status_code, 200, r.get_json())
        self.assertFalse(r.get_json()["store_health"])
        self.assertFalse(self.client.get("/api/store-health").get_json()["scheduled"])


class SearchWindowSlotTests(SettingsCase):
    """28 Dec 2026: Chrome windows a SEARCH opens itself (Reliance / Samsung browser fallbacks) count against the cap.
    Fakes only: no Chrome, no chromedriver, no store request."""

    def setUp(self):
        super().setUp()
        lm._search["active"] = 0
        sys.path.insert(0, str(Path(__file__).resolve().parent / "scrapers/brand_scrapers/reliance"))
        sys.path.insert(0, str(Path(__file__).resolve().parent / "scrapers/brand_scrapers/samsung"))

    def slot(self, pool, **kw):
        return lm.search_window_slot("test search", engines=pool, **kw)

    def test_light_mode_off_always_grants_and_still_counts(self):
        with self.slot([FakeEngine(f"S{i}") for i in range(12)], sleep=self.fail) as granted:
            self.assertTrue(granted)
            self.assertEqual(lm.search_windows(), 1)
        self.assertEqual(lm.search_windows(), 0)

    def test_waits_for_a_free_slot_and_never_closes_a_window(self):
        self.write(light_mode=True, max_chrome_windows=2)
        a, b = FakeEngine("Flipkart"), FakeEngine("JioMart")  # idle windows: a search does not close them
        logs, sleeps = [], []

        def sleep(s):
            sleeps.append(s)
            if len(sleeps) == 3:
                b.driver = None  # a checkout window closed by itself
        with self.slot([a, b], log=logs.append, sleep=sleep) as granted:
            self.assertTrue(granted)
            self.assertEqual(lm.search_windows(), 1)
        self.assertEqual(len(sleeps), 3)
        self.assertEqual(len(logs), 1)  # told once
        self.assertIn("waits for one", logs[0])
        a.driver.quit.assert_not_called()

    def test_timeout_skips_the_browser_step(self):
        self.write(light_mode=True, max_chrome_windows=1)
        t, logs = [0.0], []

        def clock():
            t[0] += 31.0
            return t[0]
        with self.slot([FakeEngine("Amazon", "running")], log=logs.append, sleep=lambda s: None, clock=clock,
                       timeout_s=90) as granted:
            self.assertFalse(granted)
            self.assertEqual(lm.search_windows(), 0)
        self.assertIn("did not open a Chrome window", logs[-1])

    def test_a_search_window_counts_for_a_checkout_too(self):
        self.write(light_mode=True, max_chrome_windows=2)
        me, other = FakeEngine("Amazon", driver=False), FakeEngine("Flipkart", "running")
        lm.wait_for_window_slot(me, [other, me], sleep=self.fail)  # 1 window of 2: goes on at once
        sleeps = []
        with self.slot([other], sleep=self.fail):
            def sleep(s):
                sleeps.append(s)
                lm._search["active"] = 0  # the search finished
            lm.wait_for_window_slot(me, [other, me], sleep=sleep)
        self.assertEqual(len(sleeps), 1)
        self.assertIn("2 store windows are busy", me.logs[-1][1])

    # ---- the scrapers
    def reliance_search(self, pool, owner_running=False):
        import chrome_session
        import reliance_scraper as rs
        profile = self.tmp / "chrome-profiles" / "reliance-digital" / "account_1"
        profile.mkdir(parents=True, exist_ok=True)
        proc = MagicMock(name="chrome-proc")
        proc.poll.return_value = None
        proc.wait.side_effect = lambda *a: setattr(proc.poll, "return_value", 0)  # Chrome exits
        seen = {}

        def popen(cmd, **kw):
            seen["slots_while_launching"] = lm.search_windows()
            return proc
        driver = MagicMock(name="driver")
        driver.window_handles = ["a", "b"]
        driver.execute_script.return_value = {"state": None, "text": ""}
        with patch.object(lm, "_engines", return_value=pool), \
                patch.object(rs.app_paths, "store_profile", return_value=profile), \
                patch.object(chrome_session, "own_devtools_port", return_value=15990 if owner_running else None), \
                patch.object(chrome_session, "launch_port", return_value=55004), \
                patch.object(chrome_session, "owns_port", return_value=True), \
                patch.object(chrome_session, "attach_to_profile", return_value=driver), \
                patch("subprocess.Popen", side_effect=popen) as popen_mock, patch.object(rs.time, "sleep"):
            scraper = rs.RelianceScraper()
            out = scraper.scrape_via_checkout_browser("vivo t4 lite")
        return out, scraper, popen_mock, proc, driver, seen

    def test_reliance_search_waits_out_a_full_cap_and_skips_without_opening_chrome(self):
        self.write(light_mode=True, max_chrome_windows=1)
        with patch.object(lm, "SEARCH_WAIT_S", 0.0):
            out, scraper, popen, proc, driver, _ = self.reliance_search([FakeEngine("Amazon", "running")])
        self.assertEqual(out, [])
        self.assertEqual(scraper.browser_outcome, "unavailable")
        popen.assert_not_called()
        self.assertEqual(lm.search_windows(), 0)

    def test_reliance_search_holds_a_slot_and_closes_its_chrome_in_light_mode(self):
        self.write(light_mode=True, max_chrome_windows=2)
        out, _, popen, proc, driver, seen = self.reliance_search([FakeEngine("Amazon", "running")])
        popen.assert_called_once()
        self.assertEqual(seen["slots_while_launching"], 1)
        driver.execute_cdp_cmd.assert_called_once_with("Browser.close", {})  # a normal Chrome shutdown
        proc.wait.assert_called_once()
        proc.terminate.assert_not_called()  # it exited by itself after Browser.close
        self.assertEqual(lm.search_windows(), 0)

    def test_reliance_chrome_stays_when_the_checkout_uses_it_or_light_mode_is_off(self):
        self.write(light_mode=True, max_chrome_windows=3)
        _, _, popen, proc, driver, _ = self.reliance_search([FakeEngine("Reliance")])
        popen.assert_called_once()
        driver.execute_cdp_cmd.assert_not_called()
        proc.terminate.assert_not_called()
        self.write(light_mode=False)
        _, _, popen, proc, driver, _ = self.reliance_search([])
        popen.assert_called_once()
        driver.execute_cdp_cmd.assert_not_called()  # light mode off: unchanged behaviour (Chrome stays)
        self.assertEqual(lm.search_windows(), 0)

    def test_reliance_attach_to_its_running_window_needs_no_slot(self):
        self.write(light_mode=True, max_chrome_windows=1)
        _, _, popen, _, driver, seen = self.reliance_search([FakeEngine("Amazon", "running")], owner_running=True)
        popen.assert_not_called()
        driver.execute_cdp_cmd.assert_not_called()

    def test_stealth_fallbacks_do_not_start_chrome_when_every_slot_stays_busy(self):
        import reliance_scraper as rs
        import samsung_scraper as ss
        self.write(light_mode=True, max_chrome_windows=1)
        with patch.object(lm, "_engines", return_value=[FakeEngine("Amazon", "running")]), \
                patch.object(lm, "SEARCH_WAIT_S", 0.0), \
                patch("selenium.webdriver.Chrome", side_effect=AssertionError("no Chrome")) as chrome:
            scraper = rs.RelianceScraper()
            self.assertEqual(scraper.scrape_stealth_fallback("vivo"), [])
            self.assertEqual(scraper.stealth_outcome, "unavailable")
            ss.SamsungScraper(data_dir=str(self.tmp / "samsung")).fetch_catalog_stealth()
        chrome.assert_not_called()
        self.assertEqual(lm.search_windows(), 0)

    def test_stealth_fallbacks_free_their_slot_after_using_chrome(self):
        import reliance_scraper as rs
        import samsung_scraper as ss
        self.write(light_mode=True, max_chrome_windows=1)
        counts = []

        def chrome(*a, **kw):
            counts.append(lm.search_windows())
            d = MagicMock(name="stealth-driver")
            d.page_source = "<html></html>"
            d.find_elements.return_value = []
            return d
        with patch.object(lm, "_engines", return_value=[]), patch("selenium.webdriver.Chrome", side_effect=chrome), \
                patch.object(rs.time, "sleep"), patch.object(ss.time, "sleep"), \
                patch.object(rs.app_paths, "data_dir", return_value=self.tmp / "run" / "reliance-search"):
            rs.RelianceScraper().scrape_stealth_fallback("vivo")
            ss.SamsungScraper(data_dir=str(self.tmp / "samsung")).fetch_catalog_stealth()
        self.assertEqual(counts, [1, 1])
        self.assertEqual(lm.search_windows(), 0)


if __name__ == "__main__":
    unittest.main()
