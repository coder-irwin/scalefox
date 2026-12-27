"""Store accounts stay signed in (18 Dec 2026, docs/RESEARCH_STAY_SIGNED_IN_2026-12-18.md options 1-3).

1. chrome_session.launch_profile_cmd always carries --use-mock-keychain --password-store=basic, the Reliance search
   uses it, and a scan of the code fails if a plain Chrome is started on a STORE profile without the two flags
   (mailbox profiles must stay plain).
2./3. automation/keep_signed_in.py: idle / busy, newly signed out, results file, scheduler.
No store, no real profile and no Chrome is opened: every engine, driver, Popen and sign-in check is a mock, and every
file goes to a temporary folder that is removed afterwards."""
import ast
import json
import os
import shutil
import sys
import tempfile
import threading
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE / "automation"))
sys.path.insert(0, str(HERE / "scrapers/brand_scrapers/reliance"))
import tests_support  # noqa: F401,E402
import account_setup  # noqa: E402
import chrome_session  # noqa: E402
import keep_signed_in as k  # noqa: E402

FLAGS = ("--use-mock-keychain", "--password-store=basic")


class TempDir(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="salefox_keepalive_"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        env = mock.patch.dict(os.environ, {"SALEFOX_KEEPALIVE_DIR": str(self.tmp / "results")})
        env.start()
        self.addCleanup(env.stop)


# ---------------------------------------------------------------- 1. the launcher
class LaunchCommandTests(unittest.TestCase):
    def test_flags_always_there(self):
        for headless in (False, True):
            cmd = chrome_session.launch_profile_cmd("/x/chrome-profiles/flipkart/account_2", 9402, headless=headless)
            for flag in FLAGS + ("--no-first-run", "--no-default-browser-check", "--remote-debugging-port=9402",
                                 "--user-data-dir=/x/chrome-profiles/flipkart/account_2"):
                self.assertIn(flag, cmd)
            self.assertEqual(cmd[0], chrome_session.CHROME_BINARY)
            self.assertEqual("--headless=new" in cmd, headless)

    def test_extra_kept_in_order_url_last(self):
        cmd = chrome_session.launch_profile_cmd("/p", 1, headless=True,
                                                extra=("--window-size=1440,1000", "--user-agent=UA", "https://x.in"))
        self.assertEqual(cmd[-3:], ["--window-size=1440,1000", "--user-agent=UA", "https://x.in"])

    def test_extra_cannot_change_folder_port_or_key(self):
        cmd = chrome_session.launch_profile_cmd("/p", 5, extra=("--password-store=keychain", "--user-data-dir=/other",
                                                                "--remote-debugging-port=7", "--use-mock-keychain"))
        self.assertEqual([a for a in cmd if a.startswith("--password-store")], ["--password-store=basic"])
        self.assertEqual([a for a in cmd if a.startswith("--user-data-dir")], ["--user-data-dir=/p"])
        self.assertEqual([a for a in cmd if a.startswith("--remote-debugging-port")], ["--remote-debugging-port=5"])
        self.assertEqual(cmd.count("--use-mock-keychain"), 1)

    def test_no_port(self):
        self.assertFalse(any(a.startswith("--remote-debugging-port") for a in chrome_session.launch_profile_cmd("/p", None)))


class RelianceSearchLaunchTests(unittest.TestCase):
    """The Reliance search starts profile 1 (when it is not open yet) with the two flags. The data root is a temp folder;
    Popen and the Selenium driver are mocks."""

    def test_popen_has_the_flags(self):
        import reliance_scraper as rs
        home = Path(tempfile.mkdtemp(prefix="salefox_home_"))
        self.addCleanup(shutil.rmtree, home, True)
        profile = home / "chrome-profiles" / "reliance-digital" / "account_1"
        profile.mkdir(parents=True)
        s = rs.RelianceScraper()
        env = {k: v for k, v in os.environ.items() if k not in ("AUTOMATION_PROFILE_ROOT", "SCALEFOX_DATA_DIR")}
        with mock.patch.dict(os.environ, {**env, "SALEFOX_DATA_DIR": str(home)}, clear=True), \
                mock.patch.object(chrome_session, "devtools_alive", return_value=False), \
                mock.patch("subprocess.Popen") as popen, mock.patch.object(rs.time, "sleep"), \
                mock.patch("selenium.webdriver.Chrome", side_effect=RuntimeError("no browser in tests")):
            self.assertEqual(s.scrape_via_checkout_browser("vivo"), [])
        # on Windows chrome_session lists processes through PowerShell (subprocess.run -> Popen): count Chrome launches
        launches = [c for c in popen.call_args_list
                    if c.args and isinstance(c.args[0], (list, tuple)) and any("--user-data-dir=" in str(a) for a in c.args[0])]
        self.assertEqual(len(launches), 1, popen.call_args_list)
        cmd = launches[0].args[0]
        for flag in FLAGS + ("--headless=new", "--window-size=1440,1000", "--no-first-run",
                             f"--remote-debugging-port={chrome_session.debug_port('reliance-digital', 1)}"):
            self.assertIn(flag, cmd)
        self.assertIn(f"--user-data-dir={profile}", cmd)
        self.assertTrue(any(a.startswith("--user-agent=") for a in cmd))
        self.assertEqual(cmd[-1], rs.BASE_URL)
        # detached from this server: start_new_session on macOS / Linux, DETACHED_PROCESS | new group on Windows
        detached = chrome_session.oscompat.detached_kwargs()
        self.assertTrue(detached)
        self.assertEqual({k: launches[0].kwargs.get(k) for k in detached}, detached)


# ---------------------------------------------------------------- 1b. guard: no plain Chrome on a store profile
SUBPROCESS_CALLS = {"Popen", "run", "call", "check_call", "check_output"}


def chrome_launches(root: Path):
    """[(relative path, line, kind 'store' | 'mailbox', text)] for every subprocess call that starts Chrome on a
    --user-data-dir (or through launch_profile_cmd). Skips .venv, legacy and test files. A launch is 'mailbox' when
    the call or its function mentions the mailbox (otp_mailbox.profile_dir / chrome-profiles/mailbox); every other
    one is treated as a store profile."""
    found = []
    for path in sorted(root.rglob("*.py")):
        rel = path.relative_to(root)
        if rel.parts[0] in (".venv", "legacy", "tests", "__pycache__", "node_modules") or \
                path.name.startswith(("test_", "tests_")):
            continue
        src = path.read_text(encoding="utf-8", errors="replace")
        if "user-data-dir" not in src and "launch_profile_cmd" not in src:
            continue
        tree = ast.parse(src)
        parents = {}
        for node in ast.walk(tree):
            for child in ast.iter_child_nodes(node):
                parents[child] = node
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            f = node.func
            name = f.attr if isinstance(f, ast.Attribute) else (f.id if isinstance(f, ast.Name) else "")
            if name not in SUBPROCESS_CALLS:
                continue
            if isinstance(f, ast.Attribute) and not (isinstance(f.value, ast.Name) and f.value.id in ("subprocess", "sp")):
                continue
            scope = node
            while scope in parents and not isinstance(scope, (ast.FunctionDef, ast.AsyncFunctionDef)):
                scope = parents[scope]
            scope_src = ast.get_source_segment(src, scope) or src if scope is not tree else src
            text = ast.get_source_segment(src, node) or ""
            if node.args and isinstance(node.args[0], ast.Name):  # command built in a variable first
                text += "\n" + scope_src
            if "user-data-dir" not in text and "launch_profile_cmd" not in text:
                continue
            kind = "mailbox" if "mailbox" in (text + scope_src).lower() else "store"
            found.append((rel.as_posix(), node.lineno, kind, text))
    return found


def has_key_flags(text: str) -> bool:
    return "launch_profile_cmd" in text or all(flag in text for flag in FLAGS)


class ProfileLaunchGuardTests(unittest.TestCase):
    def test_store_profiles_always_get_the_flags_and_mailboxes_stay_plain(self):
        launches = chrome_launches(HERE)
        store = [(p, line) for p, line, kind, text in launches if kind == "store" and not has_key_flags(text)]
        self.assertEqual(store, [], "Chrome started on a store profile without --use-mock-keychain "
                                    "--password-store=basic: use chrome_session.launch_profile_cmd")
        mixed = [(p, line) for p, line, kind, text in launches
                 if kind == "mailbox" and ("launch_profile_cmd" in text or any(f in text for f in FLAGS))]
        self.assertEqual(mixed, [], "a mailbox profile must stay plain Chrome (its login was saved without the flags)")

    def test_scan_sees_the_known_launches(self):  # the guard is not vacuous
        launches = chrome_launches(HERE)
        files = {(p, kind) for p, _, kind, _ in launches}
        self.assertIn(("scrapers/brand_scrapers/reliance/reliance_scraper.py", "store"), files)
        self.assertIn(("otp_mailbox.py", "mailbox"), files)
        self.assertIn(("account_setup.py", "mailbox"), files)

    def test_scan_flags_a_plain_store_launch(self):
        root = Path(tempfile.mkdtemp(prefix="salefox_guard_"))
        self.addCleanup(shutil.rmtree, root, True)
        (root / "bad.py").write_text(
            "import subprocess\n"
            "def open_store(p):\n"
            "    subprocess.Popen(['/Applications/Google Chrome.app/Contents/MacOS/Google Chrome',\n"
            "                      f'--user-data-dir={p}', '--no-first-run'])\n"
            "def open_store_var(p):\n"
            "    cmd = ['chrome', f'--user-data-dir={p}']\n"
            "    subprocess.Popen(cmd)\n"
            "def good(p):\n"
            "    import chrome_session\n"
            "    subprocess.Popen(chrome_session.launch_profile_cmd(p, 1))\n")
        bad = [(line, kind) for _, line, kind, text in chrome_launches(root) if not has_key_flags(text)]
        self.assertEqual(bad, [(3, "store"), (7, "store")])


# ---------------------------------------------------------------- 2./3. keep-alive
class FakeWorld:
    """Stores, records and engines for run_once. busy_after: (calls to busy() before 'store' turns busy)."""

    def __init__(self, profiles, signed=None, busy=(), busy_after=None, in_use=None, errors=None):
        self.profiles_by_store = profiles
        self.signed = signed or {}
        self.busy_stores = set(busy)
        self.busy_after = busy_after
        self.in_use_map = in_use or {}
        self.errors = errors or {}
        self.checked, self.sleeps, self.busy_calls = [], [], 0
        self.clock = datetime(2026, 12, 18, 14, 0, 0)

    def deps(self, **kw):
        return k.Deps(stores=k.STORES, profiles=lambda s: self.profiles_by_store.get(s, []), busy=self.busy,
                      in_use=lambda s, n: self.in_use_map.get((s, n), ""), check=self.check,
                      last_checked=lambda s, n: None, sleep=self.sleeps.append, now=self.now, pause_s=7, **kw)

    def now(self):
        self.clock += timedelta(seconds=30)
        return self.clock

    def busy(self, store):
        self.busy_calls += 1
        if self.busy_after and self.busy_calls > self.busy_after[0] and store == self.busy_after[1]:
            return True, f"{store} is running"
        return (store in self.busy_stores), (f"{store} is running" if store in self.busy_stores else "")

    def check(self, store, n):
        self.checked.append((store, n))
        if (store, n) in self.errors:
            raise self.errors[(store, n)]
        return {"store": store, "account": n, "signed_in": self.signed.get((store, n), True)}


class RunOnceTests(TempDir):
    def test_idle_checks_every_signed_in_profile_one_at_a_time(self):
        w = FakeWorld({"flipkart": [1, 2], "reliance": [1]})
        out = k.run_once(w.deps())
        self.assertEqual(out["status"], "done")
        self.assertEqual(w.checked, [("flipkart", 1), ("flipkart", 2), ("reliance", 1)])
        self.assertEqual(w.sleeps, [7, 7])  # a pause between profiles, none before the first
        self.assertEqual(out["newly_signed_out"], [])
        self.assertEqual(out["still_signed_in"], 3)

    def test_busy_store_means_nothing_is_opened(self):
        w = FakeWorld({"flipkart": [1], "amazon": [1]}, busy={"croma"})
        out = k.run_once(w.deps())
        self.assertEqual((out["status"], w.checked), ("skipped_busy", []))
        self.assertIn("croma", out["reason"])

    def test_stops_at_once_when_a_store_becomes_busy(self):
        # 5 stores x 1 check before the start + 5 before profile 1 = 10 calls; 'amazon' turns busy after that
        w = FakeWorld({"flipkart": [1, 2, 3]}, busy_after=(10, "amazon"))
        out = k.run_once(w.deps())
        self.assertEqual(out["status"], "stopped_busy")
        self.assertEqual(w.checked, [("flipkart", 1)])
        self.assertIn("amazon", out["reason"])

    def test_check_refused_because_busy_stops_the_run(self):
        w = FakeWorld({"flipkart": [1, 2]}, errors={("flipkart", 1): RuntimeError("A Flipkart checkout is running")})
        w.busy_after = (10, "flipkart")  # the store turned busy just as the check started
        out = k.run_once(w.deps())
        self.assertEqual(out["status"], "stopped_busy")
        self.assertEqual(w.checked, [("flipkart", 1)])
        self.assertEqual(out["newly_signed_out"], [])

    def test_check_error_is_recorded_not_reported_signed_out(self):
        w = FakeWorld({"amazon": [1, 2]}, errors={("amazon", 1): OSError("chromedriver died")})
        out = k.run_once(w.deps())
        self.assertEqual(out["status"], "done")
        self.assertEqual(w.checked, [("amazon", 1), ("amazon", 2)])
        self.assertIsNone(out["checked"][0]["signed_in"])
        self.assertIn("chromedriver died", out["checked"][0]["error"])
        self.assertEqual(out["newly_signed_out"], [])

    def test_newly_signed_out_with_time(self):
        w = FakeWorld({"croma": [3], "reliance": [1, 2]}, signed={("reliance", 1): False})
        out = k.run_once(w.deps())
        self.assertEqual([(i["store"], i["account"]) for i in out["newly_signed_out"]], [("reliance", 1)])
        item = out["newly_signed_out"][0]
        self.assertRegex(item["at"], r"^\d\d:\d\d$")
        self.assertEqual(item["message"], f"Reliance Digital profile 1 signed out at {item['at']}, sign in again")
        self.assertEqual(out["still_signed_in"], 2)

    def test_profile_in_use_is_skipped(self):
        w = FakeWorld({"jiomart": [1, 2]}, in_use={("jiomart", 1): "a window of this store is open"})
        out = k.run_once(w.deps())
        self.assertEqual(w.checked, [("jiomart", 2)])
        self.assertEqual(out["skipped"], [{"store": "jiomart", "account": 1, "reason": "a window of this store is open"}])

    def test_recently_checked_profile_is_skipped(self):
        w = FakeWorld({"amazon": [1, 2]})
        deps = w.deps(fresh_s=6 * 3600)
        deps.last_checked = lambda s, n: w.clock - timedelta(hours=1) if n == 1 else w.clock - timedelta(hours=7)
        k.run_once(deps)
        self.assertEqual(w.checked, [("amazon", 2)])

    def test_results_file_in_env_dir_appends_runs(self):
        w = FakeWorld({"flipkart": [1]}, signed={("flipkart", 1): False})
        first = k.run_once(w.deps())
        k.run_once(w.deps())
        path = self.tmp / "results" / "2026-12-18.json"
        self.assertEqual(first["file"], str(path))
        data = json.loads(path.read_text())
        self.assertEqual(data["date"], "2026-12-18")
        self.assertEqual(len(data["runs"]), 2)
        self.assertEqual(data["runs"][0]["newly_signed_out"][0]["account"], 1)

    def test_default_results_dir_is_in_the_data_root(self):
        import app_paths
        with mock.patch.dict(os.environ, {"SALEFOX_KEEPALIVE_DIR": ""}):
            self.assertEqual(k.results_dir(), app_paths.data_dir("run", "keep_signed_in"))

    def test_current_check_is_published_while_a_profile_is_open(self):
        w = FakeWorld({"amazon": [4]})
        seen = []
        w.check = lambda s, n: seen.append(k.current_check()) or {"signed_in": True}
        k.run_once(w.deps())
        self.assertEqual([(c["store"], c["account"]) for c in seen], [("amazon", 4)])
        self.assertEqual(k.current_check(), {})
        w.check = lambda s, n: 1 / 0
        k.run_once(w.deps())
        self.assertEqual(k.current_check(), {})

    def test_second_run_while_one_is_going_returns_at_once(self):
        with k._run_lock:
            out = k.run_once(FakeWorld({"flipkart": [1]}).deps())
        self.assertEqual(out["status"], "already_running")

    def test_signed_out_warnings_drop_profiles_signed_in_again(self):
        w = FakeWorld({"flipkart": [1, 2]}, signed={("flipkart", 1): False, ("flipkart", 2): False})
        out = k.run_once(w.deps())
        at1 = out["newly_signed_out"][0]["checked_at"]
        states = {("flipkart", 1): {"signed_in": True, "checked_at": "2026-12-18 23:00:00"},
                  ("flipkart", 2): {"signed_in": False, "checked_at": at1}}
        left = k.signed_out_warnings("2026-12-18", signin_state=lambda s, n: states[(s, n)])
        self.assertEqual([(i["store"], i["account"]) for i in left], [("flipkart", 2)])
        self.assertEqual(k.signed_out_warnings("2026-12-17", signin_state=lambda s, n: {}), [])


class FakeEngine:
    def __init__(self, status="idle", upi=None, bulk=None, thread=None, driver=None, brand="Reliance Digital"):
        self.lock = threading.Lock()
        self.state = {"status": status, "upi": upi}
        self.bulk, self.run_thread, self.driver, self.brand = bulk, thread, driver, brand


class EngineStateTests(unittest.TestCase):
    def busy_with(self, engine):
        with mock.patch.object(k, "_ua", return_value=SimpleNamespace(get_engine=lambda s: engine)):
            return k.engine_busy("reliance")[0]

    def test_deploy_busy_states_and_waits(self):
        self.assertFalse(self.busy_with(FakeEngine("idle")))
        self.assertFalse(self.busy_with(FakeEngine("completed")))
        self.assertFalse(self.busy_with(FakeEngine("error")))
        for status in ("running", "starting", "awaiting_otp", "awaiting_upi_qr", "awaiting_bank", "awaiting_upi",
                       "awaiting_payment", "awaiting_confirmation", "paused", "busy", None):
            self.assertTrue(self.busy_with(FakeEngine(status)), status)
        self.assertTrue(self.busy_with(FakeEngine("completed", upi={"state": "waiting", "kind": "bank"})))
        self.assertFalse(self.busy_with(FakeEngine("completed", upi={"state": "stopped"})))
        self.assertTrue(self.busy_with(FakeEngine("idle", bulk={"status": "running", "id": "b1"})))
        self.assertTrue(self.busy_with(FakeEngine("idle", bulk={"status": "paused"})))
        self.assertTrue(self.busy_with(FakeEngine("idle", thread=SimpleNamespace(is_alive=lambda: True))))

    def test_deploy_script_list_matches(self):
        script = HERE.parent / "tools" / "deploy_live.sh"  # only inside this repository (never a folder above it)
        script = script if script.exists() else None
        if script is None:
            self.skipTest("tools/deploy_live.sh not found")
        line = next(l for l in script.read_text().splitlines() if l.startswith("BUSY_STATES="))
        self.assertEqual(set(line.split("=", 1)[1].strip('"').split()), set(k.BUSY_STATES))

    def test_profile_in_use(self):
        engine = FakeEngine(driver=object())
        with mock.patch.object(k, "_ua", return_value=SimpleNamespace(get_engine=lambda s: engine)):
            self.assertIn("window", k.profile_in_use("reliance", 1))
            engine.driver = None
            # 28 Dec 2026: asked of THIS profile folder's lock holder; no DevTools port is contacted at all
            import app_paths
            with mock.patch.object(chrome_session, "profile_owner_pid", return_value=612) as owner, \
                    mock.patch.object(chrome_session, "devtools_alive", side_effect=AssertionError("no port probe")):
                self.assertIn("already open", k.profile_in_use("reliance", 1))
            owner.assert_called_once_with(app_paths.store_profile("reliance-digital", 1))
            with mock.patch.object(chrome_session, "profile_owner_pid", return_value=None), \
                    mock.patch.object(chrome_session, "devtools_alive", side_effect=AssertionError("no port probe")):
                self.assertEqual(k.profile_in_use("reliance", 1), "")

    def test_default_deps_use_check_signin(self):
        with mock.patch.object(account_setup, "check_signin", return_value={"signed_in": True}) as check:
            self.assertEqual(k.Deps().check("amazon", 2), {"signed_in": True})
        check.assert_called_once_with("amazon", 2)


class SignedInProfilesTests(TempDir):
    def test_only_profiles_recorded_signed_in(self):
        (self.tmp / "accounts.json").write_text(json.dumps({"croma": [{"account": 1}, {"account": 2}, {"account": 3}]}))
        (self.tmp / "signin.json").write_text(json.dumps({"croma:1": {"signed_in": True}, "croma:2": {"signed_in": False},
                                                          "croma:4": {"signed_in": True}, "amazon:1": {"signed_in": True}}))
        with mock.patch.dict(os.environ, {"AUTOMATION_ACCOUNTS_FILE": str(self.tmp / "accounts.json")}), \
                mock.patch.object(account_setup, "SIGNIN_FILE", self.tmp / "signin.json"):
            self.assertEqual(account_setup.signed_in_profiles("croma"), [1])
            self.assertEqual(account_setup.signed_in_profiles("amazon"), [])


class FakeStop:
    def __init__(self, stop_after=None):
        self.waits, self.stop_after = [], stop_after

    def wait(self, seconds):
        self.waits.append(seconds)
        return self.stop_after is not None and len(self.waits) >= self.stop_after

    def is_set(self):
        return False


class SchedulerTests(TempDir):
    def tearDown(self):
        k.stop_scheduler()
        k._scheduler.update(thread=None, stop=None)
        super().tearDown()

    def test_off_at_zero(self):
        for value in ("0", "off", "-3"):
            with mock.patch.dict(os.environ, {"SALEFOX_KEEPALIVE_HOURS": value}):
                self.assertEqual(k.interval_hours(), 0.0)
                self.assertIsNone(k.start_scheduler())
        self.assertIsNone(k.start_scheduler(hours=0))

    def test_default_every_12_hours(self):
        with mock.patch.dict(os.environ, {"SALEFOX_KEEPALIVE_HOURS": ""}):
            self.assertEqual(k.interval_hours(), 12.0)
        with mock.patch.dict(os.environ, {"SALEFOX_KEEPALIVE_HOURS": "nonsense"}):
            self.assertEqual(k.interval_hours(), 12.0)

    def test_loop_waits_30_min_then_every_interval_and_retries_busy_sooner(self):
        results = iter([{"status": "done"}, {"status": "skipped_busy"}, {"status": "stopped_busy"}, {"status": "done"}])
        stop = FakeStop()
        with mock.patch.object(k, "run_once", side_effect=lambda deps: next(results)):
            runs = k._loop(stop, 12, k.FIRST_DELAY_S, lambda: None, max_runs=4)
        self.assertEqual(runs, 4)
        self.assertEqual(stop.waits, [30 * 60, 12 * 3600, k.RETRY_BUSY_S, k.RETRY_BUSY_S])

    def test_stop_during_first_delay_runs_nothing(self):
        with mock.patch.object(k, "run_once") as run:
            self.assertEqual(k._loop(FakeStop(stop_after=1), 12, k.FIRST_DELAY_S, lambda: None), 0)
        run.assert_not_called()

    def test_a_failing_run_does_not_end_the_loop(self):
        with mock.patch.object(k, "run_once", side_effect=[ValueError("x"), {"status": "done"}]):
            self.assertEqual(k._loop(FakeStop(), 1, 0, lambda: None, max_runs=2), 2)

    def test_start_once_and_stop(self):
        with mock.patch.object(k, "run_once") as run:
            thread = k.start_scheduler(hours=12, first_delay_s=3600, deps_factory=lambda: None)
            self.assertIsNotNone(thread)
            self.assertIs(k.start_scheduler(hours=12, first_delay_s=3600), thread)  # one per process
            k.stop_scheduler()
            thread.join(5)
            self.assertFalse(thread.is_alive())
        run.assert_not_called()

    def test_scheduler_deps_skip_profiles_checked_in_the_last_half_interval(self):
        captured = {}
        with mock.patch.object(k, "_loop", side_effect=lambda stop, h, d, factory: captured.update(deps=factory())):
            thread = k.start_scheduler(hours=12, first_delay_s=0)
            thread.join(5)
        self.assertEqual(captured["deps"].fresh_s, 6 * 3600)


if __name__ == "__main__":
    unittest.main()
