"""Windows launcher lifecycle (fakes, runs on any OS) + encoding-safe console output (release run 27 Dec).

* The scheduled task carries no environment: it must pass --home / --data-dir, else a launcher installed outside the
  default folders looked in %LOCALAPPDATA% and never started the app (gate scenarios C / D3 on windows-latest).
* `schtasks /End` kills only the launcher: a new launcher must stop the surviving app of THIS install (app.pid, or
  the port owner when app.pid is gone) - verified command line, graceful then forced, never /T - and never a foreign
  program; `launcher.py --stop` likewise.
* A cp1252 / cp437 console must not crash or lose diagnostics.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path
from unittest import mock

import support as S
import install as I
import launcher as L

NS = {"t": "http://schemas.microsoft.com/windows/2004/02/mit/task"}
HOME = r"C:\Users\Rāj Kumar\AppData\Local\Scalefox"
DATA = r"C:\Users\Rāj Kumar\AppData\Local\ScalefoxData"
OUR_APP = rf'"{HOME}\venv-v1.0.0\Scripts\python.exe" "{HOME}\releases\v1.0.0\sale-fox-backend-main\app.py"'
OUR_APP_CHILD = rf'"{HOME}\python\cpython-3.12\python.exe" "{HOME}\releases\v1.0.0\sale-fox-backend-main\app.py"'
FOREIGN_PY = r'"C:\Python312\python.exe" -c "import time; time.sleep(60)"'
FOREIGN_APP = r'"C:\Other\venv\Scripts\python.exe" "C:\Other\app.py"'


class TaskArgumentsTests(unittest.TestCase):
    def test_task_passes_install_and_data_roots(self):
        launcher = HOME + r"\launcher.py"
        xml = I.windows_task_xml(HOME + r"\launcher-venv\Scripts\pythonw.exe", launcher, HOME, "PC\\asha",
                                 data_root=DATA)
        args = ET.fromstring(xml.encode("utf-16")).find("t:Actions/t:Exec/t:Arguments", NS).text
        self.assertEqual(args, f'"{launcher}" --wait-lock --home "{HOME}" --data-dir "{DATA}"')
        self.assertEqual(ET.fromstring(xml.encode("utf-16")).find("t:Actions/t:Exec/t:WorkingDirectory", NS).text,
                         HOME)

    def test_trailing_backslash_does_not_escape_the_quote(self):
        self.assertEqual(I.windows_task_arguments(r"D:\launcher.py", "D:\\", r"E:\Data" + "\\"),
                         '"D:\\launcher.py" --wait-lock --home "D:\\\\" --data-dir "E:\\Data\\\\"')

    def test_installer_writes_the_paths_into_the_task(self):
        root = S.make_tmp("taskargs-")
        self.addCleanup(S.cleanup_tmp, root)
        env = S.make_env(root, 7601, USERNAME="asha", USERDOMAIN="PC")
        with mock.patch.dict(os.environ, env, clear=True):
            inst = I.Installer(I.build_parser().parse_args([]), system="Windows")
            inst.install_root.mkdir(parents=True)
            inst.setup_logging(root / "win.log")
            inst.install_autostart()
        tree = ET.fromstring((inst.install_root / "scalefox-task.xml").read_bytes())
        args = tree.find("t:Actions/t:Exec/t:Arguments", NS).text
        self.assertIn(f'--home "{inst.install_root}"', args)
        self.assertIn(f'--data-dir "{inst.data_root}"', args)

    def test_launcher_honours_home_and_data_dir_without_env(self):
        """What the task does: no SCALEFOX_* variables, only the arguments; the port comes from settings.json."""
        root = S.make_tmp("argroots-")
        self.addCleanup(S.cleanup_tmp, root)
        home, data = root / "Rāj Scalefox", root / "Rāj ScalefoxData"
        home.mkdir()
        data.mkdir()
        (data / "settings.json").write_text(json.dumps({"port": 7602}), encoding="utf-8")
        env = {k: v for k, v in os.environ.items() if not k.startswith(("SCALEFOX_", "SALEFOX_"))}
        env["HOME"] = str(root / "home")
        out = subprocess.run([sys.executable, str(S.TESTS_DIR.parent / "launcher.py"), "--status",
                              "--home", str(home), "--data-dir", str(data)],
                             capture_output=True, text=True, encoding="utf-8", env=env, timeout=60)
        self.assertEqual(out.returncode, 0, out.stderr)
        st = json.loads(out.stdout)
        self.assertEqual(st["port"], 7602)
        self.assertFalse(st["launcher_running"])
        self.assertFalse((root / "home" / "ScalefoxData").exists(), "must not fall back to the default data root")


class CmdlineRuleTests(unittest.TestCase):
    def test_our_app_only(self):
        self.assertTrue(L.is_app_cmdline(OUR_APP, HOME, system="Windows"))
        self.assertTrue(L.is_app_cmdline(OUR_APP_CHILD.upper(), HOME.lower(), system="Windows"))  # NTFS: any case
        self.assertTrue(L.is_app_cmdline("/u/Scalefox/venv-v1/bin/python /u/Scalefox/releases/v1/app.py",
                                         "/u/Scalefox", system="Darwin"))
        for cmd in (FOREIGN_PY, FOREIGN_APP, '"python.exe","4242","Console","1","20,000 K"',
                    rf'"{HOME}\launcher-venv\Scripts\pythonw.exe" "{HOME}\launcher.py" --wait-lock',
                    r'"C:\Program Files\Google\Chrome\Application\chrome.exe" --type=renderer', ""):
            self.assertFalse(L.is_app_cmdline(cmd, HOME, system="Windows"), cmd)
            self.assertFalse(L.is_our_app_cmdline(cmd, HOME, system="Windows"), cmd)
        # recycled PID now naming another python program: refused even without an install root
        self.assertFalse(L.is_app_cmdline(FOREIGN_PY, system="Windows"))
        self.assertFalse(L.is_our_app_cmdline(OUR_APP, None, system="Windows"), "port-owner check needs the root")


class FakeProcs:
    """pid -> command line; terminate_pid / port state faked; records what was terminated."""

    def __init__(self, procs: dict, listeners: list, port_busy_until_killed=True):
        self.procs, self.listeners, self.killed = dict(procs), list(listeners), []
        self.port_busy_until_killed = port_busy_until_killed

    def alive(self, pid):
        return pid in self.procs

    def cmdline(self, pid):
        return self.procs.get(pid, "")

    def terminate(self, pid, grace=0):
        self.killed.append(pid)
        self.procs.pop(pid, None)
        return True

    def port_in_use(self, _port, timeout=1.0):
        return any(p in self.procs for p in self.listeners)

    def wait_port_free(self, port, timeout, poll=0.3):
        return not self.port_in_use(port)

    def patches(self):
        return [mock.patch.object(L, "system_name", return_value="Windows"),
                mock.patch.object(L, "pid_alive", side_effect=self.alive),
                mock.patch.object(L, "process_cmdline", side_effect=self.cmdline),
                mock.patch.object(L, "terminate_pid", side_effect=self.terminate),
                mock.patch.object(L, "port_in_use", side_effect=self.port_in_use),
                mock.patch.object(L, "wait_port_free", side_effect=self.wait_port_free),
                mock.patch.object(L, "listening_pids", side_effect=lambda port, runner=None:
                                  [p for p in self.listeners if p in self.procs])]


class LauncherLifecycleTests(unittest.TestCase):
    def setUp(self):
        self.root = S.make_tmp("winlife-")
        self.addCleanup(S.cleanup_tmp, self.root)
        self.home, self.data = Path(HOME), self.root / "data"
        (self.data / "run").mkdir(parents=True)
        os.environ.setdefault("SCALEFOX_KEEP_AWAKE", "0")

    def run_with(self, fake: FakeProcs, fn):
        patches = fake.patches()
        for p in patches:
            p.start()
        try:
            with self.assertLogs(L.log, "INFO") as logs:
                L.log.info("start")
                result = fn()
        finally:
            for p in reversed(patches):
                p.stop()
        return result, "\n".join(logs.output)

    def supervisor(self):
        with mock.patch.dict(os.environ, {"SCALEFOX_KEEP_AWAKE": "0"}):
            return L.Supervisor(self.home, self.data, 7603)

    def test_normal_start_nothing_to_stop(self):
        fake = FakeProcs({}, [])
        sup = self.supervisor()
        _r, out = self.run_with(fake, sup.kill_stale_app)
        self.assertEqual(fake.killed, [])

    def test_interrupted_launcher_stale_app_from_app_pid(self):
        (self.data / "run" / "app.pid").write_text("4100")
        fake = FakeProcs({4100: OUR_APP, 4104: OUR_APP_CHILD}, [4104])
        fake.terminate_original = fake.terminate

        def term(pid, grace=0):  # killing the venv redirector ends its interpreter child (the listener)
            fake.terminate_original(pid)
            if pid == 4100:
                fake.procs.pop(4104, None)
            return True
        fake.terminate = term
        _r, out = self.run_with(fake, self.supervisor().kill_stale_app)
        self.assertEqual(fake.killed, [4100])
        self.assertFalse((self.data / "run" / "app.pid").exists())

    def test_orphan_found_by_port_when_app_pid_is_gone(self):
        fake = FakeProcs({4204: OUR_APP_CHILD}, [4204])
        _r, out = self.run_with(fake, self.supervisor().kill_stale_app)
        self.assertEqual(fake.killed, [4204])
        self.assertIn("orphaned Scalefox app", out)

    def test_recycled_app_pid_naming_a_foreign_python_is_never_signalled(self):
        (self.data / "run" / "app.pid").write_text("4300")
        fake = FakeProcs({4300: FOREIGN_PY}, [])
        _r, out = self.run_with(fake, self.supervisor().kill_stale_app)
        self.assertEqual(fake.killed, [])
        self.assertIn("belongs to another program", out)

    def test_foreign_program_on_the_port_is_left_alone(self):
        fake = FakeProcs({4400: FOREIGN_APP}, [4400])
        _r, out = self.run_with(fake, self.supervisor().kill_stale_app)
        self.assertEqual(fake.killed, [])
        self.assertIn("not this Scalefox app", out)
        self.assertIn("still in use", out)

    def test_stop_running_after_schtasks_end(self):
        """/End killed the launcher (launcher.pid stale); its app survives: --stop must stop it and free the port."""
        (self.data / "run" / "launcher.pid").write_text("4500")      # dead
        (self.data / "run" / "app.pid").write_text("4504")
        fake = FakeProcs({4504: OUR_APP}, [4504])
        ok, _out = self.run_with(fake, lambda: L.stop_running(self.data, timeout=1, port=7603,
                                                              install_root=self.home))
        self.assertTrue(ok)
        self.assertEqual(fake.killed, [4504])
        again, _ = self.run_with(fake, lambda: L.stop_running(self.data, timeout=1, port=7603,
                                                              install_root=self.home))
        self.assertTrue(again, "stopping twice is harmless")

    def test_stop_running_refuses_to_kill_a_foreign_port_owner(self):
        fake = FakeProcs({4600: FOREIGN_APP}, [4600])
        ok, out = self.run_with(fake, lambda: L.stop_running(self.data, timeout=1, port=7603,
                                                             install_root=self.home))
        self.assertFalse(ok)
        self.assertEqual(fake.killed, [])
        self.assertIn("still in use", out)

    def test_terminate_is_graceful_first_then_forced_never_tree(self):
        alive = iter([True] * 3 + [False] * 5)
        with mock.patch.object(L, "system_name", return_value="Windows"), \
                mock.patch.object(L, "pid_alive", side_effect=lambda pid: next(alive)), \
                mock.patch.object(L.subprocess, "run") as run, \
                mock.patch.object(L.time, "monotonic", side_effect=[float(i) for i in range(100)]), \
                mock.patch.object(L.time, "sleep"):
            self.assertTrue(L.terminate_pid(4321, grace=5))
        cmds = [c.args[0] for c in run.call_args_list]
        self.assertEqual(cmds, [["taskkill", "/PID", "4321"], ["taskkill", "/PID", "4321", "/F"]])
        self.assertFalse(any("/T" in c for c in cmds))

    def test_terminate_stops_after_graceful_exit(self):
        alive = iter([True, False])
        with mock.patch.object(L, "system_name", return_value="Windows"), \
                mock.patch.object(L, "pid_alive", side_effect=lambda pid: next(alive)), \
                mock.patch.object(L.subprocess, "run") as run, mock.patch.object(L.time, "sleep"):
            self.assertTrue(L.terminate_pid(4321, grace=5))
        self.assertEqual([c.args[0] for c in run.call_args_list], [["taskkill", "/PID", "4321"]])

    def test_netstat_parsing(self):
        out = ("  TCP    0.0.0.0:135        0.0.0.0:0   LISTENING   900\n"
               "  TCP    127.0.0.1:7603     0.0.0.0:0   LISTENING   4242\n"
               "  TCP    127.0.0.1:7603     127.0.0.1:50000   ESTABLISHED   4242\n"
               "  TCP    [::1]:7603         [::]:0      LISTENING   4243\n"
               "  TCP    127.0.0.1:17603    0.0.0.0:0   LISTENING   999\n")
        fake_run = lambda *a, **k: subprocess.CompletedProcess(a[0], 0, out, "")  # noqa: E731
        with mock.patch.object(L, "system_name", return_value="Windows"):
            self.assertEqual(L.listening_pids(7603, runner=fake_run), [4242, 4243])


class EncodingSafeOutputTests(unittest.TestCase):
    """A console / pipe in the ANSI or OEM code page: no crash, no 'Logging error', nothing silently dropped."""

    def test_installer_and_launcher_on_cp1252_and_cp437(self):
        root = S.make_tmp("enc-")
        self.addCleanup(S.cleanup_tmp, root)
        base = root / "Rāj ╰ Tëst"
        base.mkdir()
        for enc in ("cp1252", "cp437"):
            env = S.make_env(base, 7604, PYTHONIOENCODING=enc, PYTHONUTF8="0")
            out = subprocess.run([sys.executable, str(S.INSTALL_PY), "--uninstall"], capture_output=True, env=env,
                                 cwd=str(root), timeout=120)
            so, se = out.stdout.decode(enc), out.stderr.decode(enc, "replace")
            self.assertNotIn("Logging error", se)
            self.assertNotIn("UnicodeEncodeError", se + so)
            self.assertIn("\\u2570", so, so)            # escaped, the diagnostic survives
            self.assertIn("Scalefox uninstall", so)
            lout = subprocess.run([sys.executable, str(S.TESTS_DIR.parent / "launcher.py"), "--stop",
                                   "--data-dir", str(base / "ScalefoxData ╰")], capture_output=True, env=env,
                                  timeout=60)
            self.assertEqual(lout.returncode, 0, lout.stderr.decode(enc, "replace"))


class SmartAppControlFallbackTests(unittest.TestCase):
    """Windows Smart App Control can block uv's venv trampoline (4551) and pythonw.exe (exit 101)."""

    def test_create_venv_falls_back_to_stdlib_when_uv_trampoline_blocked(self):
        root = S.make_tmp("sacvenv-")
        self.addCleanup(S.cleanup_tmp, root)
        env = S.make_env(root, 7605)
        with mock.patch.dict(os.environ, env, clear=True):
            inst = I.Installer(I.build_parser().parse_args([]), system="Windows")
            inst.install_root.mkdir(parents=True)
            inst.setup_logging(root / "sac.log")
            inst.uv = "C:\\fake\\uv.exe"
            venv = inst.install_root / "venv-v1.0.0"
            calls = []

            def fake_run(cmd, **_kw):
                calls.append([str(c) for c in cmd])
                if cmd[-2:] == ["-c", "import sys"]:
                    raise I.InstallError("An Application Control policy has blocked this file. (os error 4551)")
                return subprocess.CompletedProcess(cmd, 0, "", "")

            with mock.patch.object(inst, "run", side_effect=fake_run):
                vpy = inst._create_venv("C:\\fake\\python.exe", venv)
        self.assertTrue(str(vpy).endswith("Scripts\\python.exe"))
        self.assertEqual([c[1] for c in calls], ["venv", "-c", "-m"])
        self.assertEqual(calls[-1], ["C:\\fake\\python.exe", "-m", "venv", "--without-pip", str(venv)])

    def test_launcher_python_falls_back_to_python_exe_when_pythonw_blocked(self):
        root = S.make_tmp("sacpyw-")
        self.addCleanup(S.cleanup_tmp, root)
        env = S.make_env(root, 7606)
        with mock.patch.dict(os.environ, env, clear=True):
            inst = I.Installer(I.build_parser().parse_args([]), system="Windows")
            inst.dry_system = False
            inst.install_root.mkdir(parents=True)
            inst.setup_logging(root / "sac-pyw.log")
            with mock.patch.object(inst, "run", return_value=subprocess.CompletedProcess([], 101, "", "")):
                chosen = inst.launcher_python()
        self.assertEqual(chosen.name, "python.exe")

    def test_windows_task_match_ignores_other_install_root(self):
        root = S.make_tmp("taskmatch-")
        self.addCleanup(S.cleanup_tmp, root)
        env = S.make_env(root, 7609)
        with mock.patch.dict(os.environ, env, clear=True):
            inst = I.Installer(I.build_parser().parse_args([]), system="Windows")
            inst.dry_system = False
            inst.install_root.mkdir(parents=True)
            inst.setup_logging(root / "tm.log")
            other_xml = f"<Task><WorkingDirectory>C:\\Other\\Scalefox</WorkingDirectory></Task>"
            own_xml = f"<Task><WorkingDirectory>{inst.install_root}</WorkingDirectory></Task>"
            with mock.patch.object(inst, "run", return_value=subprocess.CompletedProcess([], 0, other_xml, "")):
                self.assertFalse(inst._windows_task_matches_install())
            with mock.patch.object(inst, "run", return_value=subprocess.CompletedProcess([], 0, own_xml, "")):
                self.assertTrue(inst._windows_task_matches_install())


if __name__ == "__main__":
    unittest.main()
