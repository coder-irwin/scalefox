"""Launcher integration tests: a real launcher process supervising the stub app on port 5199+ in a temp layout."""
from __future__ import annotations

import json
import logging.handlers
import os
import signal
import subprocess
import sys
import time
import unittest
from pathlib import Path

import support as S
import launcher as L


def build_layout(root: Path, version: str = "1.0.0") -> None:
    home = root / "Scalefox"
    rel = home / "releases" / f"v{version}"
    S.write_release_files(rel, version)
    S.point_current(home, f"v{version}")
    subprocess.run([sys.executable, "-m", "venv", "--without-pip", str(home / f"venv-v{version}")], check=True)
    (root / "ScalefoxData" / "run").mkdir(parents=True, exist_ok=True)


class LauncherProcessTests(unittest.TestCase):
    def setUp(self):
        self.root = S.make_tmp("launcher-")
        self.port = S.free_port()
        self.env = S.make_env(self.root, self.port)
        self.data = Path(self.env["SCALEFOX_DATA_DIR"])
        build_layout(self.root)
        self.procs = []

    def tearDown(self):
        for p in self.procs:
            if p.poll() is None:
                p.kill()
                p.wait(10)
        S.stop_all(self.env)
        S.cleanup_tmp(self.root)

    def start_launcher(self, *args, env=None):
        p = subprocess.Popen([sys.executable, str(S.LAUNCHER_PY), *args], env=env or self.env,
                             stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.procs.append(p)
        return p

    def healthy_pid(self, other_than=None):
        status, body = S.get_health(self.port)
        if status == 200 and body.get("pid") != other_than:
            return body["pid"]
        return None

    def log(self):
        return S.tail(self.data / "logs" / "launcher.log", 400)

    def wait_healthy(self, other_than=None, timeout=30):
        pid = S.wait_for(lambda: self.healthy_pid(other_than), timeout)
        self.assertTrue(pid, "app never became healthy\n" + self.log() + "\nAPP LOG:\n"
                        + S.tail(self.data / "logs" / "app.log"))
        return pid

    def assert_app_pid_file(self, healthy_pid):
        """app.pid is the process the launcher started: the app itself on macOS / Linux; on Windows the venv's
        Scripts\\python.exe, a redirector whose child interpreter answers /health (killing it ends that child)."""
        recorded = S.read_pid(self.data / "run" / "app.pid")
        if S.IS_WIN:
            self.assertTrue(S.alive(recorded), recorded)
            self.assertTrue(L.is_app_cmdline(L.process_cmdline(recorded)), L.process_cmdline(recorded))
        else:
            self.assertEqual(recorded, healthy_pid)
        return recorded

    def test_restarts_crashed_app(self):
        self.start_launcher()
        pid1 = self.wait_healthy()
        self.assert_app_pid_file(pid1)
        S.hard_kill(pid1)
        pid2 = self.wait_healthy(other_than=pid1)
        self.assertNotEqual(pid1, pid2)
        log = self.log()
        self.assertIn(f"app exited with code {S.KILLED_EXIT}", log)
        self.assertIn("restarting in 0.5s (restart #1", log)

    def test_restarts_hung_app(self):
        self.start_launcher()
        pid1 = self.wait_healthy()
        # hang only after the launcher itself has seen the app healthy (else it is a startup failure)
        self.assertTrue(S.wait_for(lambda: "app healthy after" in self.log(), 20), self.log())
        (self.data / "stub_hang").write_text(str(pid1))  # /health of this pid now never answers
        pid2 = self.wait_healthy(other_than=pid1, timeout=40)
        self.assertFalse(S.alive(pid1), "hung app must be stopped")
        log = self.log()
        self.assertIn("health check failed (1/2)", log)
        self.assertIn("treated as hung", log)
        self.assertNotEqual(pid1, pid2)

    def test_health_loop_runs_on_interval(self):
        env = dict(self.env, SCALEFOX_HEALTH_INTERVAL="2")
        self.start_launcher(env=env)
        pid = self.wait_healthy()
        hits_file = self.data / "stub_health_hits.log"
        before = len(hits_file.read_text().splitlines())
        time.sleep(7)
        lines = [ln for ln in hits_file.read_text().splitlines() if ln.startswith(str(pid))]
        new = len(hits_file.read_text().splitlines()) - before
        # 7 s at a 2 s interval -> about 3-4 launcher checks (my own probes add at most 1 per wait loop)
        self.assertGreaterEqual(new, 2, lines)
        self.assertLessEqual(new, 6, lines)
        ts = [float(ln.split()[1]) for ln in lines[-3:]]
        gaps = [b - a for a, b in zip(ts, ts[1:])]
        self.assertTrue(all(1.5 <= g <= 3.5 for g in gaps), gaps)

    def test_backoff_while_app_keeps_crashing(self):
        (self.data / "stub_crash_on_start").write_text("1")
        self.start_launcher()
        S.wait_for(lambda: "restarting in 2.0s" in self.log(), 30)
        log = self.log()
        self.assertIn("app exited with code 5", log)
        self.assertIn("restarting in 0.5s (restart #1", log)
        self.assertIn("restarting in 1.0s (restart #2", log)
        self.assertIn("restarting in 2.0s (restart #3", log)
        (self.data / "stub_crash_on_start").unlink()
        self.wait_healthy(timeout=30)

    def test_single_instance(self):
        first = self.start_launcher()
        self.wait_healthy()
        second = self.start_launcher()
        self.assertEqual(second.wait(20), 0)
        self.assertIn("another launcher is already running; exiting", self.log())
        waiter = self.start_launcher("--wait-lock")
        time.sleep(3)
        self.assertIsNone(waiter.poll(), "--wait-lock must wait, not exit")
        self.assertEqual(S.read_pid(self.data / "run" / "launcher.pid"), first.pid)
        waiter.kill()
        waiter.wait(10)

    def test_clean_shutdown_with_stop(self):
        launcher = self.start_launcher()
        app = self.wait_healthy()
        out = subprocess.run([sys.executable, str(S.LAUNCHER_PY), "--stop"], env=self.env, capture_output=True,
                             text=True, timeout=60)
        self.assertEqual(out.returncode, 0, out.stdout + out.stderr)
        self.assertEqual(launcher.wait(20), 0)
        self.assertFalse(S.alive(app))
        self.assertIsNone(S.get_health(self.port)[0])
        self.assertFalse((self.data / "run" / "launcher.pid").exists())
        self.assertFalse((self.data / "run" / "app.pid").exists())
        self.assertIn("launcher stopped", self.log())

    @unittest.skipIf(S.IS_WIN, "Windows has no SIGTERM for another process (send_signal = TerminateProcess); the "
                               "graceful stop there is launcher.py --stop, see test_clean_shutdown_with_stop")
    def test_clean_shutdown_on_sigterm(self):
        launcher = self.start_launcher()
        app = self.wait_healthy()
        launcher.send_signal(signal.SIGTERM)
        self.assertEqual(launcher.wait(30), 0)
        self.assertFalse(S.alive(app))
        self.assertIn("stopping app pid", self.log())

    def test_leftover_app_is_replaced(self):
        # an app left behind by a launcher that was killed with SIGKILL
        launcher = self.start_launcher()
        orphan = self.wait_healthy()
        recorded = self.assert_app_pid_file(orphan)
        launcher.kill()
        launcher.wait(10)
        self.assertTrue(S.alive(orphan))
        self.start_launcher()
        new = self.wait_healthy(other_than=orphan)
        self.assertFalse(S.alive(orphan))
        self.assertIn(f"stopping leftover app process {recorded}", self.log())
        self.assertNotEqual(orphan, new)

    def test_status(self):
        self.start_launcher()
        self.wait_healthy()
        out = subprocess.run([sys.executable, str(S.LAUNCHER_PY), "--status"], env=self.env, capture_output=True,
                             text=True, timeout=30)
        st = json.loads(out.stdout)
        self.assertTrue(st["launcher_running"])
        self.assertTrue(st["healthy"])
        self.assertEqual(st["port"], self.port)


class LauncherUnitTests(unittest.TestCase):
    def test_backoff(self):
        self.assertEqual([L.backoff_delay(i, 5, 300) for i in range(0, 9)],
                         [0, 5, 10, 20, 40, 80, 160, 300, 300])

    def test_defaults_match_contract(self):
        self.assertEqual(L.HEALTH_INTERVAL, 60.0)
        self.assertEqual(L.DEFAULT_PORT, 5077)
        self.assertEqual(L.HOST, "127.0.0.1")

    def test_app_env(self):
        env = L.app_env(Path("/i"), Path("/d"), 5199, base={"VIRTUAL_ENV": "/x", "PYTHONPATH": "/y", "KEEP": "1"})
        self.assertNotIn("VIRTUAL_ENV", env)
        self.assertNotIn("PYTHONPATH", env)
        self.assertEqual(env["KEEP"], "1")
        self.assertEqual(env["SALEFOX_SERVER"], "waitress")
        self.assertEqual(env["HOST"], "127.0.0.1")
        self.assertEqual(env["PORT"], "5199")
        self.assertEqual(env["SALEFOX_DATA_DIR"], str(Path("/d")))
        self.assertEqual(env["SALEFOX_TOKEN_FILE"], str(Path("/d") / "api_token"))
        self.assertEqual(env["PYTHONUTF8"], "1")
        self.assertEqual(env["PYTHONIOENCODING"], "utf-8")

    def test_frontend_dist_dir(self):
        root = S.make_tmp("fe-")
        try:
            rel = root / "releases" / "v1.0.0"
            rel.mkdir(parents=True)
            self.assertEqual(L.frontend_dist_dir(rel), (rel / "frontend-dist", "missing"))
            (rel / "sale-fox-frontend-main" / "dist").mkdir(parents=True)
            self.assertEqual(L.frontend_dist_dir(rel), (rel / "sale-fox-frontend-main" / "dist", "fallback"))
            (rel / "frontend-dist").mkdir()
            self.assertEqual(L.frontend_dist_dir(rel), (rel / "frontend-dist", "frontend-dist"))
            env = L.app_env(Path("/i"), Path("/d"), 5199, base={}, release=rel)
            self.assertEqual(env["FRONTEND_DIST_DIR"], str(rel / "frontend-dist"))
            self.assertNotIn("FRONTEND_DIST_DIR", L.app_env(Path("/i"), Path("/d"), 5199, base={}))
        finally:
            S.cleanup_tmp(root)

    def test_search_order_matches_updater(self):
        mod = S.load_updater()
        if mod is None:
            self.skipTest("updater/update.py not present")
        self.assertEqual(L.APP_DIR_CANDIDATES, mod.APP_DIR_CANDIDATES)
        root = S.make_tmp("order-")
        try:
            layouts = {
                "root+backend": ["app.py", "backend/app.py", "requirements.lock"],
                "backend+named": ["backend/app.py", "sale-fox-backend-main/app.py", "backend/requirements.lock",
                                  "sale-fox-backend-main/requirements.lock"],
                "named-only": ["sale-fox-backend-main/app.py", "sale-fox-backend-main/requirements.lock"],
                "lock-root-wins": ["sale-fox-backend-main/app.py", "requirements.lock",
                                   "sale-fox-backend-main/requirements.lock"],
            }
            for name, files in layouts.items():
                rel = root / name
                for f in files:
                    (rel / f).parent.mkdir(parents=True, exist_ok=True)
                    (rel / f).write_text("")
                self.assertEqual(L.find_app_dir(rel), mod.find_app_dir(rel), name)
                self.assertEqual(L.find_lock_file(rel), mod.find_lock_file(rel), name)
            self.assertEqual(L.find_app_dir(root / "root+backend"), root / "root+backend")
            self.assertEqual(L.find_app_dir(root / "backend+named"), root / "backend+named" / "backend")
            self.assertEqual(L.find_app_dir(root / "named-only"), root / "named-only" / "sale-fox-backend-main")
            self.assertIsNone(L.find_app_dir(root))
            self.assertIsNone(L.find_lock_file(root))
        finally:
            S.cleanup_tmp(root)

    def test_tag_rules(self):
        for ok in ("v1.0.0", "v10.2.33"):
            self.assertTrue(L.TAG_RE.match(ok), ok)
        for bad in ("v1.0", "1.0.0", "v1.0.0-rc1", "nightly", "v1.0.0/x"):
            self.assertFalse(L.TAG_RE.match(bad), bad)
        # current.txt may hold any safe folder name the updater wrote; traversal is refused
        self.assertTrue(L.SAFE_NAME_RE.match("v1.2.0-rc1"))
        self.assertFalse(L.SAFE_NAME_RE.match("../etc"))

    def test_port_resolution(self):
        root = S.make_tmp("port-")
        try:
            self.assertEqual(L.resolve_port(root, env={}), 5077)
            (root / "settings.json").write_text(json.dumps({"port": 5201}))
            self.assertEqual(L.resolve_port(root, env={}), 5201)
            self.assertEqual(L.resolve_port(root, env={"SCALEFOX_PORT": "5202"}), 5202)
        finally:
            S.cleanup_tmp(root)

    def test_current_release_and_entry(self):
        root = S.make_tmp("cur-")
        try:
            home = root / "Scalefox"
            S.write_release_files(home / "releases" / "v1.0.0", "1.0.0")
            self.assertIsNone(L.current_release(home))
            (home / "current.txt").write_text("v1.0.0\n")  # Windows style pointer
            self.assertEqual(L.current_release(home), home / "releases" / "v1.0.0")
            (home / "current.txt").write_text("../../etc\n")  # traversal refused
            self.assertIsNone(L.current_release(home))
            if not S.IS_WIN:  # (a symlink needs extra rights on Windows, and the installer never makes one there)
                os.symlink("releases/v1.0.0", home / "current")  # macOS style pointer wins
                self.assertEqual(L.current_release(home), (home / "releases" / "v1.0.0").resolve())
            (home / "current.txt").write_text("v1.0.0\n")
            entry = L.find_app_entry(home / "releases" / "v1.0.0")
            self.assertEqual(entry.name, "app.py")
            self.assertEqual(entry.parent.name, "sale-fox-backend-main")
            # same rule as the updater: venv-<tag> if it has a python, else venv/, else venv-<tag>
            self.assertEqual(L.venv_for_release(home, "v1.0.0"), home / "venv-v1.0.0")
            S.venv_py(home / "venv").parent.mkdir(parents=True)
            S.venv_py(home / "venv").write_text("")
            self.assertEqual(L.venv_for_release(home, "v1.0.0"), home / "venv")
            S.venv_py(home / "venv-v1.0.0").parent.mkdir(parents=True)
            self.assertEqual(L.venv_for_release(home, "v1.0.0"), home / "venv", "empty venv-<tag> is not used")
            S.venv_py(home / "venv-v1.0.0").write_text("")
            self.assertEqual(L.venv_for_release(home, "v1.0.0"), home / "venv-v1.0.0")
        finally:
            S.cleanup_tmp(root)

    def test_rotating_log(self):
        root = S.make_tmp("log-")
        try:
            L.setup_logging(root)
            handlers = [h for h in L.log.handlers if isinstance(h, logging.handlers.RotatingFileHandler)]
            self.assertEqual(len(handlers), 1)
            self.assertEqual(Path(handlers[0].baseFilename), root / "logs" / "launcher.log")
            self.assertEqual(handlers[0].maxBytes, L.LOG_MAX_BYTES)
            self.assertEqual(handlers[0].backupCount, L.LOG_BACKUPS)
            for h in handlers:
                h.close()
            L.log.handlers[:] = []
            app_log = root / "app.log"
            app_log.write_bytes(b"x" * 50)
            L.rotate_file(app_log, 10, 3)
            self.assertFalse(app_log.exists())
            self.assertTrue((root / "app.log.1").exists())
        finally:
            S.cleanup_tmp(root)

    def test_lock_is_exclusive(self):
        root = S.make_tmp("lock-")
        try:
            a, b = L.InstanceLock(root / "l.lock"), L.InstanceLock(root / "l.lock")
            self.assertTrue(a.try_acquire())
            # flock is per open file description, so a second handle in-process is refused too
            self.assertFalse(b.try_acquire())
            a.release()
            self.assertTrue(b.try_acquire())
            b.release()
        finally:
            S.cleanup_tmp(root)

    def test_keep_awake_macos_command(self):
        started = []

        class FakeProc:
            pid = 4242

            def poll(self):
                return None

            def terminate(self):
                started.append("terminated")

            def wait(self, *_):
                return 0

        def fake_popen(cmd, **_kw):
            started.append(cmd)
            return FakeProc()

        ka = L.KeepAwake(system="Darwin", popen=fake_popen)
        ka.tick()
        ka.tick()  # still running -> not started twice
        self.assertEqual(started, [["/usr/bin/caffeinate", "-s", "-w", str(os.getpid())]])
        ka.stop()
        self.assertEqual(started[-1], "terminated")
        off = L.KeepAwake(system="Darwin", enabled=False, popen=fake_popen)
        off.tick()
        self.assertEqual(len(started), 2)



class StaleLauncherPidTests(unittest.TestCase):
    """stop_running signals launcher.pid / app.pid only when that process really is our launcher / app."""

    def setUp(self):
        self.root = S.make_tmp("stalepid-")
        self.data = self.root / "ScalefoxData"
        (self.data / "run").mkdir(parents=True)
        self.procs = []

    def tearDown(self):
        for p in self.procs:
            if p.poll() is None:
                p.kill()
                p.wait(10)
        S.cleanup_tmp(self.root)

    def spawn(self, *cmd):
        p = subprocess.Popen(list(cmd), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL)
        self.procs.append(p)
        return p

    def test_foreign_processes_in_pid_files_are_never_signalled(self):
        # a python that is NOT launcher.py in launcher.pid (e.g. a pid file put back by an old backup) and a
        # non-python program in app.pid. Runs on Windows too (WINDOWS_TEST_PLAN item 20: command lines come from
        # PowerShell/CIM there, the stop is taskkill).
        foreign_py = self.spawn(sys.executable, "-c", "import time; time.sleep(60)")
        foreign_app = self.spawn(*(["ping", "-n", "60", "127.0.0.1"] if S.IS_WIN else ["/bin/sleep", "60"]))
        (self.data / "run" / "launcher.pid").write_text(str(foreign_py.pid))
        (self.data / "run" / "app.pid").write_text(str(foreign_app.pid))
        start = time.monotonic()
        self.assertTrue(L.stop_running(self.data, timeout=20))
        self.assertLess(time.monotonic() - start, 10, "must not wait for a process that is not our launcher")
        time.sleep(0.3)
        self.assertIsNone(foreign_py.poll(), "foreign python was signalled")
        self.assertIsNone(foreign_app.poll(), "foreign program was signalled")
        self.assertFalse((self.data / "run" / "launcher.stop").exists())

    def test_real_launcher_cmdline_is_recognised(self):  # POSIX: ps; Windows: PowerShell/CIM, then taskkill
        fake = self.root / "launcher.py"
        fake.write_text("import time\ntime.sleep(60)\n")
        proc = self.spawn(sys.executable, str(fake))
        time.sleep(0.3)
        self.assertTrue(L.is_launcher_cmdline(L.process_cmdline(proc.pid)))
        (self.data / "run" / "launcher.pid").write_text(str(proc.pid))
        # not honouring the stop file -> stop_running falls back to terminating it (it IS a launcher.py)
        self.assertTrue(L.stop_running(self.data, timeout=1))
        proc.wait(10)
        self.assertIsNotNone(proc.poll())

    def test_cmdline_rules(self):
        self.assertTrue(L.is_launcher_cmdline("/u/Scalefox/launcher-venv/bin/python /u/Scalefox/launcher.py",
                                              system="Darwin"))
        self.assertTrue(L.is_launcher_cmdline('"C:\\S\\launcher-venv\\Scripts\\pythonw.exe" C:\\S\\launcher.py --wait-lock',
                                              system="Windows"))
        self.assertFalse(L.is_launcher_cmdline("/usr/bin/python3 -m http.server", system="Darwin"))
        self.assertFalse(L.is_launcher_cmdline("", system="Darwin"))
        self.assertFalse(L.is_launcher_cmdline("", system="Windows"))
        # Windows tasklist fallback row (no command line known): python image accepted, anything else refused
        self.assertTrue(L.is_launcher_cmdline('"pythonw.exe","4242","Console","1","20,000 K"', system="Windows"))
        self.assertFalse(L.is_launcher_cmdline('"chrome.exe","4242","Console","1","20,000 K"', system="Windows"))
        self.assertFalse(L.is_launcher_cmdline('"pythonw.exe","4242","Console","1","20,000 K"', system="Darwin"))
        self.assertTrue(L.is_app_cmdline("/u/Scalefox/venv-v1/bin/python app.py"))
        self.assertFalse(L.is_app_cmdline("/bin/sleep 60"))

    def test_windows_cmdline_uses_cim_then_tasklist(self):
        from unittest import mock
        calls = []

        def fake_run(cmd, **kw):
            calls.append((cmd[0], kw.get("creationflags")))
            if cmd[0] == "powershell":
                return subprocess.CompletedProcess(cmd, 1, "", "no CIM")
            return subprocess.CompletedProcess(cmd, 0, '"pythonw.exe","77","Console","1","9 K"\n', "")

        with mock.patch.object(L, "system_name", return_value="Windows"), \
                mock.patch.object(L.subprocess, "run", side_effect=fake_run):
            self.assertEqual(L.process_cmdline(77), '"pythonw.exe","77","Console","1","9 K"')
        self.assertEqual(calls, [("powershell", 0x08000000), ("tasklist", 0x08000000)])

        def cim_ok(cmd, **kw):
            return subprocess.CompletedProcess(cmd, 0, "C:\\S\\pythonw.exe C:\\S\\launcher.py\r\n", "")

        with mock.patch.object(L, "system_name", return_value="Windows"), \
                mock.patch.object(L.subprocess, "run", side_effect=cim_ok) as run:
            self.assertEqual(L.process_cmdline(78), "C:\\S\\pythonw.exe C:\\S\\launcher.py")
        self.assertIn("ProcessId=78", run.call_args[0][0][-1])


class UvEnvTests(unittest.TestCase):
    """The installer and the updater give uv exactly the same environment (Python + cache inside the install root)."""

    BASE = {"PATH": "/usr/bin", "HOME": "/u", "VIRTUAL_ENV": "/v", "PYTHONSTARTUP": "/s.py",
            "UV_PYTHON": "/opt/homebrew/bin/python3.12", "UV_CACHE_DIR": "/u/.cache/uv",
            "UV_PYTHON_INSTALL_DIR": "/u/.local/share/uv/python", "UV_INDEX_URL": "https://mirror.invalid/simple",
            "uv_python_preference": "system", "UV_SYSTEM_PYTHON": "1"}

    def test_values(self):
        root = Path("/u/Scalefox")
        env = L.uv_env(root, self.BASE)
        uv = {k: v for k, v in env.items() if k.upper().startswith("UV_")}
        self.assertEqual(uv, {"UV_PYTHON_INSTALL_DIR": str(root / "python"),
                              "UV_CACHE_DIR": str(root / "cache" / "uv"), "UV_NO_CONFIG": "1",
                              "UV_MANAGED_PYTHON": "1", "UV_NO_PROGRESS": "1"})
        self.assertEqual(tuple(uv), L.UV_ENV_NAMES)
        self.assertNotIn("VIRTUAL_ENV", env)
        self.assertNotIn("PYTHONSTARTUP", env)
        self.assertEqual(env["PATH"], "/usr/bin")

    def test_installer_uses_it(self):
        import install as I
        root = S.make_tmp("uvenv-")
        try:
            from unittest import mock
            with mock.patch.dict(os.environ, dict(self.BASE, SCALEFOX_HOME=str(root / "Scalefox"),
                                                  SCALEFOX_DATA_DIR=str(root / "ScalefoxData")), clear=True):
                inst = I.Installer(I.build_parser().parse_args([]), system="Darwin")
                self.assertEqual(inst.uv_env(), L.uv_env(root / "Scalefox"))
                self.assertEqual(inst.uv_env()["UV_CACHE_DIR"], str(root / "Scalefox" / "cache" / "uv"))
                self.assertNotIn("UV_PYTHON", inst.uv_env())
        finally:
            S.cleanup_tmp(root)

    def test_identical_to_updater(self):
        upd = S.load_updater()
        if upd is None:
            self.skipTest("updater/update.py not present")
        self.assertEqual(upd.UV_ENV_NAMES, L.UV_ENV_NAMES)
        self.assertEqual(upd.UV_SCRUB_ENV, L.SCRUB_ENV)
        for root in (Path("/u/Scalefox"), Path("/u/with space/Scalefox")):
            self.assertEqual(upd.uv_env(root, self.BASE), L.uv_env(root, self.BASE))


if __name__ == "__main__":
    unittest.main()
