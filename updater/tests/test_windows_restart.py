"""Windows restart lifecycle of the updater, with a simulated Windows process table (runs on any OS).

Real Windows behaviour reproduced by the fake (release run 27 Dec, windows-task-probe): `schtasks /End` kills ONLY the
launcher; its app child keeps running and keeps LISTENING on the port. The app's socket here is a real socket bound on
127.0.0.1:76xx, so the restarter's port-free checks are real; processes, taskkill, tasklist, netstat and PowerShell
command lines are fakes. Asserted everywhere: never /T (the app's Chrome checkout windows survive), a foreign program
on the port is never killed, graceful taskkill before /F.
"""
from __future__ import annotations

import os
import socket
import subprocess
import sys
import threading
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from helpers import TMP_ROOT, update  # noqa: E402


def _free_port() -> int:
    for port in range(7600, 7700):
        with socket.socket() as s:
            try:
                s.bind(("127.0.0.1", port))
            except OSError:
                continue
            return port
    raise unittest.SkipTest("no free port in 7600-7699")


class FakeWindows:
    """Process table + scheduled task + LISTENING sockets."""

    def __init__(self, home: Path, data: Path, port: int):
        self.home, self.data, self.port = home, data, port
        self.procs: dict = {}        # pid -> {"cmd": str, "sock": socket|None, "kind": str, "graceful": bool}
        self.next_pid = 4000
        self.calls: list = []
        self.task_launcher = None    # pid of the launcher started by the task
        self.started_versions: list = []

    # -- world helpers
    def spawn(self, kind: str, cmd: str, listen: bool = False, graceful: bool = False) -> int:
        self.next_pid += 4
        pid = self.next_pid
        sock = None
        if listen:
            sock = socket.socket()
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            sock.bind(("127.0.0.1", self.port))
            sock.listen(64)
            threading.Thread(target=self._accept, args=(sock,), daemon=True).start()  # a real server accepts
        self.procs[pid] = {"cmd": cmd, "sock": sock, "kind": kind, "graceful": graceful}
        return pid

    @staticmethod
    def _accept(sock) -> None:
        while True:
            try:
                conn, _ = sock.accept()
            except OSError:
                return
            conn.close()

    def kill(self, pid: int) -> None:
        p = self.procs.pop(pid, None)
        if p and p["sock"]:
            p["sock"].close()

    def app_cmd(self, tag: str) -> str:
        return (f'"{self.home}\\python\\cpython-3.12-windows-x86_64-none\\python.exe" '
                f'"{self.home}\\releases\\{tag}\\sale-fox-backend-main\\app.py"')

    def start_launcher_and_app(self) -> None:
        tag = (self.home / "current.txt").read_text(encoding="utf-8").strip()
        launcher = self.spawn("launcher", f'"{self.home}\\launcher-venv\\Scripts\\pythonw.exe" '
                                          f'"{self.home}\\launcher.py" --wait-lock')
        app = self.spawn("app", self.app_cmd(tag), listen=True)
        (self.data / "run").mkdir(parents=True, exist_ok=True)
        (self.data / "run" / "app.pid").write_text(str(app), encoding="utf-8")
        self.task_launcher = launcher
        self.started_versions.append(tag)

    def alive(self, kind: str) -> list:
        return [pid for pid, p in self.procs.items() if p["kind"] == kind]

    def close(self) -> None:
        for pid in list(self.procs):
            self.kill(pid)

    # -- the runner given to the restarter
    def __call__(self, cmd, timeout=0, **_kw):
        cmd = [str(c) for c in cmd]
        self.calls.append(cmd)
        ok = lambda out="": subprocess.CompletedProcess(cmd, 0, out, "")  # noqa: E731
        name = Path(cmd[0]).name.lower()
        if cmd[:2] == ["schtasks", "/End"]:
            if self.task_launcher in self.procs:
                self.kill(self.task_launcher)   # ONLY the launcher: the app child survives (probe result)
            return ok()
        if cmd[:2] == ["schtasks", "/Run"]:
            self.start_launcher_and_app()
            return ok()
        if name == "python.exe" and cmd[-1] == "--stop":
            # launcher.py --stop of an interrupted launcher: launcher already gone, nothing else done here (the real
            # launcher.py logic is tested in installer/tests); the restarter must still stop the app itself
            return ok("Scalefox stopped.")
        if cmd[0] == "taskkill":
            assert "/T" not in cmd, cmd
            pid = int(cmd[cmd.index("/PID") + 1])
            p = self.procs.get(pid)
            if p is None:
                return subprocess.CompletedProcess(cmd, 128, "", "ERROR: not found")
            if "/F" in cmd or p["graceful"]:
                self.kill(pid)
                return ok("SUCCESS")
            return subprocess.CompletedProcess(cmd, 1, "", "ERROR: can only be terminated forcefully (/F)")
        if cmd[0] == "tasklist":
            pid = int(cmd[2].split()[-1])
            return ok(f'"python.exe","{pid}","Console","1","20,000 K"\n' if pid in self.procs else
                      "INFO: No tasks are running which match the specified criteria.\n")
        if cmd[0] == "powershell":
            pid = int(cmd[-1].split("ProcessId=")[1].split("'")[0])
            return ok(self.procs[pid]["cmd"] + "\n" if pid in self.procs else "")
        if cmd[0] == "netstat":
            rows = ["  TCP    0.0.0.0:135            0.0.0.0:0              LISTENING       900"]
            rows += [f"  TCP    127.0.0.1:{self.port}        0.0.0.0:0              LISTENING       {pid}"
                     for pid, p in self.procs.items() if p["sock"]]
            return ok("\n".join(rows) + "\n")
        raise AssertionError(f"unexpected command {cmd}")


class WindowsRestartLifecycleTests(unittest.TestCase):
    def setUp(self):
        TMP_ROOT.mkdir(parents=True, exist_ok=True)
        self.tmp = Path(__import__("tempfile").mkdtemp(prefix="winrestart-", dir=str(TMP_ROOT)))
        self.addCleanup(__import__("shutil").rmtree, str(self.tmp), True)
        self.port = _free_port()
        self.layout = update.Layout(self.tmp / "Rāj Scalefox", self.tmp / "Rāj ScalefoxData", self.port,
                                    windows=True)
        lay = self.layout
        for rel in ("launcher.py", "launcher-venv/Scripts/python.exe", "launcher-venv/Scripts/pythonw.exe"):
            (lay.home / rel).parent.mkdir(parents=True, exist_ok=True)
            (lay.home / rel).write_text("")
        lay.set_current("v1.0.0")
        self.win = FakeWindows(lay.home, lay.data, self.port)
        self.addCleanup(self.win.close)
        self.logs: list = []
        self.r = update.TaskSchedulerRestarter(runner=self.win, layout=lay, free_wait=3,
                                               log=lambda m, level="INFO": self.logs.append((level, m)))

    def assert_no_tree_kill(self):
        self.assertFalse(any(c[0] == "taskkill" and "/T" in c for c in self.win.calls), self.win.calls)

    def test_normal_start(self):
        self.r.start()
        self.assertEqual(self.win.started_versions, ["v1.0.0"])
        self.assertEqual(self.win.calls[-1], ["schtasks", "/Run", "/TN", "Scalefox"])
        self.assertTrue(update.port_open(self.port))

    def test_update_restart_stops_the_surviving_app_before_the_new_version_starts(self):
        self.win.start_launcher_and_app()
        old_app = self.win.alive("app")[0]
        self.r.stop(self.port)                     # /End kills only the launcher; the old app must be stopped
        self.assertNotIn(old_app, self.win.procs)
        self.assertFalse(update.port_open(self.port))
        names = [c[0] if c[0] != str(self.layout.home / "launcher-venv" / "Scripts" / "python.exe") else "stop"
                 for c in self.win.calls]
        self.assertEqual(names[:2], ["stop", "schtasks"])  # graceful launcher stop first, then /End
        kills = [c for c in self.win.calls if c[0] == "taskkill"]
        self.assertEqual(kills, [["taskkill", "/PID", str(old_app)], ["taskkill", "/PID", str(old_app), "/F"]])
        self.layout.set_current("v1.0.1")
        self.r.start()
        self.assertEqual(self.win.started_versions, ["v1.0.0", "v1.0.1"])
        self.assertEqual(len(self.win.alive("app")), 1)
        self.assert_no_tree_kill()

    def test_rollback_restart_uses_the_same_verified_sequence(self):
        self.win.start_launcher_and_app()
        self.r.stop(self.port)
        self.layout.set_current("v1.0.4")          # broken version starts ...
        self.r.start()
        broken_app = self.win.alive("app")[0]
        self.r.stop(self.port)                     # ... recovery: stop it (its launcher ended by /End)
        self.assertNotIn(broken_app, self.win.procs)
        self.layout.set_current("v1.0.0")
        self.r.start()
        self.assertEqual(self.win.started_versions, ["v1.0.0", "v1.0.4", "v1.0.0"])
        self.assertEqual(len(self.win.alive("app")), 1)
        self.assertIn("v1.0.0", self.win.procs[self.win.alive("app")[0]]["cmd"])
        self.assert_no_tree_kill()

    def test_repeated_restart_is_idempotent(self):
        self.win.start_launcher_and_app()
        for _ in range(3):
            self.r.stop(self.port)
            self.r.stop(self.port)                 # stopping a stopped app: harmless, no error
            self.r.start()
        self.assertEqual(len(self.win.alive("app")), 1)
        self.assertEqual(len(self.win.started_versions), 4)
        self.assert_no_tree_kill()

    def test_interrupted_launcher_stale_app_recovered(self):
        self.win.start_launcher_and_app()
        stale = self.win.alive("app")[0]
        self.win.kill(self.win.task_launcher)      # launcher crashed / was killed: app orphaned
        self.r.start()                             # start alone must clear the port first
        self.assertNotIn(stale, self.win.procs)
        self.assertEqual(len(self.win.alive("app")), 1)

    def test_orphan_without_app_pid_found_by_port_and_verified(self):
        self.win.start_launcher_and_app()
        orphan = self.win.alive("app")[0]
        (self.layout.data / "run" / "app.pid").unlink()
        self.r.stop(self.port)
        self.assertNotIn(orphan, self.win.procs)
        self.assertTrue(any("still listening" in m for _l, m in self.logs), self.logs)

    def test_graceful_exit_needs_no_force(self):
        pid = self.win.spawn("app", self.win.app_cmd("v1.0.0"), listen=True, graceful=True)
        (self.layout.data / "run").mkdir(parents=True, exist_ok=True)
        (self.layout.data / "run" / "app.pid").write_text(str(pid))
        self.r.stop(self.port)
        self.assertEqual([c for c in self.win.calls if c[0] == "taskkill"], [["taskkill", "/PID", str(pid)]])

    def test_foreign_process_on_the_port_is_never_killed(self):
        foreign = self.win.spawn("foreign", r'"C:\Tools\python.exe" C:\Tools\other\app.py', listen=True)
        (self.layout.data / "run").mkdir(parents=True, exist_ok=True)
        (self.layout.data / "run" / "app.pid").write_text(str(foreign))   # even a recycled PID in app.pid
        with self.assertRaises(update.UpdateError) as cm:
            self.r.stop(self.port)
        self.assertIn(f"port {self.port} is still in use", cm.exception.reason)
        self.assertIn(foreign, self.win.procs)
        self.assertFalse(any(c[0] == "taskkill" for c in self.win.calls), self.win.calls)
        with self.assertRaises(update.UpdateError):
            self.r.start()                         # never starts on top of another program
        self.assertNotIn(["schtasks", "/Run", "/TN", "Scalefox"], self.win.calls)

    def test_another_scalefox_copy_on_the_port_is_not_ours(self):
        other = self.tmp / "Other Scalefox"
        foreign = self.win.spawn("foreign", f'"{other}\\venv-v1.0.0\\Scripts\\python.exe" '
                                            f'"{other}\\releases\\v1.0.0\\sale-fox-backend-main\\app.py"', listen=True)
        with self.assertRaises(update.UpdateError):
            self.r.stop(self.port)
        self.assertIn(foreign, self.win.procs)

    def test_direct_launcher_restarter_also_clears_a_surviving_app(self):
        self.win.start_launcher_and_app()
        app = self.win.alive("app")[0]
        d = update.DirectLauncherRestarter(self.layout, runner=self.win, popen=lambda *a, **k: None)
        d.stop(self.port)
        self.assertNotIn(app, self.win.procs)
        self.assertFalse(update.port_open(self.port))
        self.assert_no_tree_kill()


class CmdlineRuleTests(unittest.TestCase):
    def test_updater_and_launcher_rules_agree(self):
        launcher = __import__("helpers").load_launcher()
        home = r"C:\Users\Rāj\AppData\Local\Scalefox"
        cases = [
            rf'"{home}\venv-v1.0.0\Scripts\python.exe" "{home}\releases\v1.0.0\sale-fox-backend-main\app.py"',
            rf'"c:\users\rāj\appdata\local\scalefox\python\cpython\python.exe" "C:\USERS\RĀJ\APPDATA\LOCAL\SCALEFOX\releases\v1\app.py"',
            r'"C:\Python312\python.exe" -c "import time; time.sleep(60)"',     # recycled PID: another python
            r'"C:\Other\venv\Scripts\python.exe" "C:\Other\app.py"',          # another app.py elsewhere
            '"python.exe","4242","Console","1","20,000 K"',                     # tasklist row: no command line
            r'"C:\Program Files\Google\Chrome\Application\chrome.exe" --user-data-dir=C:\x',
            rf'"{home}\launcher-venv\Scripts\pythonw.exe" "{home}\launcher.py" --wait-lock',
            "",
        ]
        expected = [True, True, False, False, False, False, False, False]
        for cmd, want in zip(cases, expected):
            self.assertEqual(update._is_our_app_cmdline(cmd, home, windows=True), want, cmd)
            self.assertEqual(launcher.is_our_app_cmdline(cmd, home, system="Windows"), want, cmd)
            self.assertEqual(update._is_app_cmdline(cmd, home, windows=True),
                             launcher.is_app_cmdline(cmd, home, system="Windows"), cmd)
        mac_home = "/Users/asha/Scalefox"
        for cmd in (f"{mac_home}/venv-v1/bin/python {mac_home}/releases/v1/sale-fox-backend-main/app.py",
                    f"{mac_home.lower()}/venv-v1/bin/python {mac_home.lower()}/releases/v1/app.py",
                    "/usr/bin/python3 -c pass", "/bin/sleep 60", ""):
            self.assertEqual(update._is_app_cmdline(cmd, mac_home, windows=False),
                             launcher.is_app_cmdline(cmd, mac_home, system="Darwin"), cmd)
        self.assertFalse(update._is_app_cmdline(f"{mac_home.lower()}/venv/bin/python {mac_home.lower()}/app.py",
                                                mac_home, windows=False), "POSIX paths are case-sensitive")


class EncodingSafeCliTests(unittest.TestCase):
    """The 27 Dec gate: a refused update's final print crashed with UnicodeEncodeError on a cp1252 pipe."""

    def test_status_with_non_cp1252_text_on_ansi_and_oem_streams(self):
        TMP_ROOT.mkdir(parents=True, exist_ok=True)
        tmp = Path(__import__("tempfile").mkdtemp(prefix="enc-", dir=str(TMP_ROOT)))
        self.addCleanup(__import__("shutil").rmtree, str(tmp), True)
        home, data = tmp / "Scalefox", tmp / "ScalefoxData"
        home.mkdir()
        data.mkdir()
        msg = "uv pip install failed: × No solution found\n  ╰─▶ Because pkg was not found; Rāj Kumar Tëst"
        (home / "update_status.json").write_text(__import__("json").dumps({"state": "failed", "message": msg}),
                                                 encoding="utf-8")
        for enc in ("cp1252", "cp437"):
            env = {k: v for k, v in os.environ.items() if k not in ("PYTHONUTF8",)}
            env.update({"SCALEFOX_HOME": str(home), "SCALEFOX_DATA_DIR": str(data), "SCALEFOX_PORT": "7698",
                        "PYTHONIOENCODING": enc, "PYTHONUTF8": "0"})
            out = subprocess.run([sys.executable, str(Path(update.__file__)), "--status"], capture_output=True,
                                 env=env, timeout=60)
            text = out.stdout.decode(enc)
            self.assertEqual(out.returncode, 0, out.stderr.decode(enc, "replace"))
            self.assertNotIn("UnicodeEncodeError", out.stderr.decode(enc, "replace"))
            self.assertIn("No solution found", text)
            self.assertIn("\\u2570", text)                      # escaped, not dropped: diagnostics survive
            self.assertIn("\\u25b6", text)
            if enc == "cp1252":
                self.assertIn("Rāj".encode("cp1252", "backslashreplace").decode("cp1252"), text)
                self.assertIn("Tëst", text)                       # representable text stays as it is


class SmartAppControlFallbackTests(unittest.TestCase):
    """Updater must also survive Windows Smart App Control blocking uv venv trampolines or pythonw.exe."""

    def test_uv_installer_falls_back_to_stdlib_venv_on_windows(self):
        from unittest import mock
        TMP_ROOT.mkdir(parents=True, exist_ok=True)
        tmp = Path(__import__("tempfile").mkdtemp(prefix="sacupd-", dir=str(TMP_ROOT)))
        self.addCleanup(__import__("shutil").rmtree, str(tmp), True)
        lay = update.Layout(tmp / "Scalefox", tmp / "Data", 7607, windows=True)
        venv = lay.home / "venv-v1.0.1"
        vpy = venv / "Scripts" / "python.exe"
        lock = tmp / "requirements.lock"
        lock.write_text("", encoding="utf-8")
        calls = []

        def fake_run(cmd, **_kw):
            calls.append([str(c) for c in cmd])
            if cmd[-2:] == ["-c", "import sys"] and sum(1 for c in calls if c[-2:] == ["-c", "import sys"]) == 1:
                return subprocess.CompletedProcess(cmd, 101, "", "Application Control policy blocked")
            return subprocess.CompletedProcess(cmd, 0, "", "")

        inst = update.UvInstaller(uv="C:\\fake\\uv.exe", interpreter="C:\\fake\\python.exe")
        logs = []
        with mock.patch.object(update, "run_cmd", side_effect=fake_run):
            inst.install(venv, lock, vpy, lay, lambda msg, level="INFO": logs.append((level, msg)))
        self.assertTrue(any(c[:4] == ["C:\\fake\\python.exe", "-m", "venv", "--without-pip"] for c in calls), calls)
        self.assertTrue(any("falling back to python -m venv" in m for _l, m in logs), logs)

    def test_direct_restarter_falls_back_to_python_exe_when_pythonw_blocked(self):
        from unittest import mock
        TMP_ROOT.mkdir(parents=True, exist_ok=True)
        tmp = Path(__import__("tempfile").mkdtemp(prefix="sacdir-", dir=str(TMP_ROOT)))
        self.addCleanup(__import__("shutil").rmtree, str(tmp), True)
        lay = update.Layout(tmp / "Scalefox", tmp / "Data", 7608, windows=True)
        for rel in ("launcher.py", "launcher-venv/Scripts/python.exe", "launcher-venv/Scripts/pythonw.exe"):
            (lay.home / rel).parent.mkdir(parents=True, exist_ok=True)
            (lay.home / rel).write_text("", encoding="utf-8")
        pops, logs = [], []
        r = update.DirectLauncherRestarter(lay, popen=lambda cmd, **kw: pops.append((cmd, kw)),
                                           log=lambda msg, level="INFO": logs.append((level, msg)))
        with mock.patch.object(update, "run_cmd", return_value=subprocess.CompletedProcess([], 101, "", "")):
            r.start()
        self.assertTrue(pops[0][0][0].endswith("python.exe") and not pops[0][0][0].endswith("pythonw.exe"))
        self.assertTrue(any("falling back to python.exe" in m for _l, m in logs), logs)


class NoPythonwPopupUpdaterTests(unittest.TestCase):
    """28 Dec 2026: with Smart App Control ON the updater never tries pythonw.exe (that showed a blocking error box)."""

    def make(self, port):
        TMP_ROOT.mkdir(parents=True, exist_ok=True)
        tmp = Path(__import__("tempfile").mkdtemp(prefix="sacpop-", dir=str(TMP_ROOT)))
        self.addCleanup(__import__("shutil").rmtree, str(tmp), True)
        lay = update.Layout(tmp / "Scalefox", tmp / "Data", port, windows=True)
        for rel in ("launcher.py", "launcher-venv/Scripts/python.exe", "launcher-venv/Scripts/pythonw.exe"):
            (lay.home / rel).parent.mkdir(parents=True, exist_ok=True)
            (lay.home / rel).write_text("", encoding="utf-8")
        return tmp, lay

    def test_smart_app_control_on_starts_python_exe_without_probing(self):
        from unittest import mock
        _tmp, lay = self.make(7624)
        pops = []
        r = update.DirectLauncherRestarter(lay, popen=lambda cmd, **kw: pops.append(cmd), log=lambda *a, **k: None)
        with mock.patch.object(update, "_smart_app_control_on", return_value=True), \
                mock.patch.object(update, "run_cmd") as run:
            r.start()
        run.assert_not_called()
        self.assertTrue(pops[0][0].endswith("python.exe") and not pops[0][0].endswith("pythonw.exe"))

    def test_base_pythonw_is_probed_before_the_venv_redirector(self):
        from unittest import mock
        tmp, lay = self.make(7625)
        base = tmp / "cpython"
        base.mkdir()
        (base / "pythonw.exe").write_text("", encoding="utf-8")
        (lay.home / "launcher-venv" / "pyvenv.cfg").write_text(f"home = {base}\n", encoding="utf-8")
        seen, pops = [], []
        r = update.DirectLauncherRestarter(lay, popen=lambda cmd, **kw: pops.append(cmd), log=lambda *a, **k: None)

        def run(cmd, **_kw):
            seen.append(str(cmd[0]))
            return subprocess.CompletedProcess(cmd, 1, "", "")
        with mock.patch.object(update, "_smart_app_control_on", return_value=False), \
                mock.patch.object(update, "run_cmd", side_effect=run):
            r.start()
        self.assertEqual(seen, [str(base / "pythonw.exe")])
        self.assertTrue(pops[0][0].endswith("python.exe") and not pops[0][0].endswith("pythonw.exe"))


if __name__ == "__main__":
    unittest.main()
