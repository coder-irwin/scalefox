"""Unit tests: macOS LaunchAgent generation (never loaded), Windows code paths with mocks, uv download/checksum."""
from __future__ import annotations

import argparse
import io
import json
import os
import plistlib
import shutil
import subprocess
import tarfile
import unittest
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path, PureWindowsPath
from unittest import mock

import support as S
import install as I
import launcher as L

NS = {"t": "http://schemas.microsoft.com/windows/2004/02/mit/task"}


def make_args(**kw):
    ns = I.build_parser().parse_args([])
    for k, v in kw.items():
        setattr(ns, k, v)
    return ns


class SandboxEnv(unittest.TestCase):
    """Patches os.environ with the sandbox overrides for in-process Installer tests."""

    def setUp(self):
        self.root = S.make_tmp("unit-")
        self.port = S.free_port()
        self.env = S.make_env(self.root, self.port)
        self._patch = mock.patch.dict(os.environ, self.env, clear=True)
        self._patch.start()
        self.home = Path(self.env["SCALEFOX_HOME"])
        self.data = Path(self.env["SCALEFOX_DATA_DIR"])

    def tearDown(self):
        self._patch.stop()
        for h in list(I.log.handlers):
            h.close()
        I.log.handlers[:] = []
        S.cleanup_tmp(self.root)


# ----------------------------------------------------------------------------------------------- macOS

class LaunchAgentTests(SandboxEnv):
    def test_plist_contents(self):
        content = I.launchagent_plist("/u/Scalefox/venv/bin/python", "/u/Scalefox/launcher.py", "/u/Scalefox",
                                      "/u/ScalefoxData")
        self.assertEqual(content["Label"], "in.scalefox.user")
        self.assertEqual(content["KeepAlive"], {"SuccessfulExit": False})
        self.assertIs(content["RunAtLoad"], True)
        self.assertEqual(content["ProgramArguments"],
                         ["/u/Scalefox/venv/bin/python", "/u/Scalefox/launcher.py", "--wait-lock"])
        self.assertEqual(content["EnvironmentVariables"]["SCALEFOX_HOME"], "/u/Scalefox")
        self.assertEqual(content["EnvironmentVariables"]["SCALEFOX_DATA_DIR"], "/u/ScalefoxData")
        self.assertEqual(content["StandardErrorPath"], "/u/ScalefoxData/logs/launchd.err.log")
        with self.assertRaises(I.InstallError):
            I.launchagent_plist("p", "l", "i", "d", label="com.scalefox.app")
        with self.assertRaises(I.InstallError):
            I.launchctl_commands(501, "/x.plist", label="com.scalefox.app")

    def test_launchctl_command_lines(self):
        c = I.launchctl_commands(501, "/h/Library/LaunchAgents/in.scalefox.user.plist")
        self.assertEqual(c["bootout"], ["launchctl", "bootout", "gui/501/in.scalefox.user"])
        self.assertEqual(c["bootstrap"], ["launchctl", "bootstrap", "gui/501",
                                          "/h/Library/LaunchAgents/in.scalefox.user.plist"])

    @unittest.skipIf(os.name == "nt", "macOS LaunchAgent (os.getuid, plutil); the Windows twin is "
                                      "WindowsInstallerFlowTests.test_scheduled_task_and_token_acl")
    def test_install_autostart_generates_plist_but_never_runs_launchctl(self):
        inst = I.Installer(make_args(), system="Darwin")
        inst.setup_logging(self.root / "unit.log")
        real_run = subprocess.run

        def guard(cmd, *a, **kw):
            if cmd and "launchctl" in str(cmd[0]):
                raise AssertionError("launchctl must not run in tests")
            return real_run(cmd, *a, **kw)

        with mock.patch("subprocess.run", side_effect=guard), mock.patch("subprocess.Popen") as popen:
            inst.install_autostart()
            popen.assert_not_called()
        plist = Path(self.env["SCALEFOX_LAUNCHAGENTS_DIR"]) / "in.scalefox.user.plist"
        with open(plist, "rb") as fh:
            content = plistlib.load(fh)
        self.assertEqual(content["Label"], "in.scalefox.user")
        self.assertEqual(content["KeepAlive"], {"SuccessfulExit": False})
        self.assertIs(content["RunAtLoad"], True)
        self.assertEqual(content["ThrottleInterval"], 30)
        self.assertEqual(content["ProgramArguments"][0], str(self.home / "launcher-venv" / "bin" / "python"))
        self.assertEqual(content["ProgramArguments"][1], str(self.home / "launcher.py"))
        self.assertFalse(inst.autostart_started, "dry run must not claim the agent started")
        if shutil.which("plutil"):  # macOS only (read-only check); the generated content is asserted above anyway
            lint = subprocess.run(["plutil", "-lint", str(plist)], capture_output=True, text=True)
            self.assertEqual(lint.returncode, 0, lint.stdout + lint.stderr)
        log = (self.root / "unit.log").read_text()
        self.assertIn("DRY RUN (not executed): launchctl bootstrap gui/", log)

        # uninstall path: bootout + remove the generated file, still dry-run only
        with mock.patch("subprocess.run", side_effect=guard):
            inst.stop_everything(remove_autostart=True)
        self.assertFalse(plist.exists())
        self.assertIn("DRY RUN (not executed): launchctl bootout gui/", (self.root / "unit.log").read_text())


class StopMessageTests(SandboxEnv):
    def stop_log(self, running):
        inst = I.Installer(make_args(), system="Darwin")
        with mock.patch.object(inst, "_scalefox_running", return_value=running), \
                mock.patch.object(L, "stop_running", return_value=True), self.assertLogs(I.log, "INFO") as logs:
            inst.stop_everything(remove_autostart=True)
        return "\n".join(logs.output)

    def test_wording_depends_on_whether_something_was_stopped(self):
        out = self.stop_log(True)
        self.assertIn("Scalefox stopped.", out)
        self.assertNotIn("left running", out)
        out = self.stop_log(False)
        self.assertIn("no Scalefox launcher/app left running", out)
        self.assertNotIn("Scalefox stopped.", out)

    def test_running_check_needs_our_own_process(self):
        inst = I.Installer(make_args(), system="Darwin")
        self.assertFalse(inst._scalefox_running())  # no pid files
        rd = L.run_dir(self.data)
        rd.mkdir(parents=True, exist_ok=True)
        (rd / "launcher.pid").write_text(str(os.getpid()))  # alive, but this test process is no launcher
        self.assertFalse(inst._scalefox_running())
        with mock.patch.object(L, "is_launcher_cmdline", return_value=True):
            self.assertTrue(inst._scalefox_running())



class DeleteDataConfirmTests(SandboxEnv):
    """--uninstall --delete-data asks for DELETE only on a terminal; no answer means 'not confirmed'."""
    def confirm(self, isatty, answer):
        inst = I.Installer(make_args(delete_data=True, confirm_delete_data=None), system="Windows")
        stdin = mock.Mock(isatty=mock.Mock(return_value=isatty))
        with mock.patch.object(I.sys, "stdin", stdin), mock.patch("builtins.input", side_effect=answer), \
                mock.patch("builtins.print"):
            return inst.confirm_delete_data()

    def test_end_of_input_is_not_confirmed(self):
        # Windows CI (run 52074833457): stdin on the NUL device says isatty() True, then input() raised EOFError
        self.assertFalse(self.confirm(True, EOFError()))

    def test_only_delete_confirms(self):
        self.assertTrue(self.confirm(True, ["DELETE"]))
        self.assertFalse(self.confirm(True, ["yes"]))
        self.assertFalse(self.confirm(False, AssertionError("no prompt without a terminal")))

# ----------------------------------------------------------------------------------------------- Windows

class WindowsPathTests(unittest.TestCase):
    ENV = {"LOCALAPPDATA": r"C:\Users\Asha Rao\AppData\Local", "USERPROFILE": r"C:\Users\Asha Rao",
           "USERNAME": "asha", "USERDOMAIN": "LAPTOP-1", "PROGRAMFILES": r"C:\Program Files",
           "PROGRAMFILES(X86)": r"C:\Program Files (x86)"}

    def test_default_roots(self):
        home, data = L.default_roots("Windows", self.ENV)
        self.assertEqual(str(home), r"C:\Users\Asha Rao\AppData\Local\Scalefox")
        self.assertEqual(str(data), r"C:\Users\Asha Rao\AppData\Local\ScalefoxData")
        home, data = L.default_roots("Windows", {"USERPROFILE": r"C:\Users\b"})
        self.assertEqual(str(home), r"C:\Users\b\AppData\Local\Scalefox")
        mh, md = L.default_roots("Darwin", {"HOME": "/Users/b"})
        self.assertEqual((str(mh), str(md)), ("/Users/b/Scalefox", "/Users/b/ScalefoxData"))

    def test_venv_python_paths(self):
        v = r"C:\Users\a\AppData\Local\Scalefox\venv"
        self.assertEqual(str(L.venv_python(v, system="Windows")), v + r"\Scripts\python.exe")
        self.assertEqual(str(L.venv_python(v, system="Windows", windowed=True)), v + r"\Scripts\pythonw.exe")

    def test_task_xml(self):
        pyw = r"C:\Users\Asha Rao\AppData\Local\Scalefox\venv\Scripts\pythonw.exe"
        launcher = r"C:\Users\Asha Rao\AppData\Local\Scalefox\launcher.py"
        xml = I.windows_task_xml(pyw, launcher, r"C:\Users\Asha Rao\AppData\Local\Scalefox", "R&D\\asha")
        tree = ET.fromstring(xml.encode("utf-16"))
        self.assertEqual(tree.find("t:Triggers/t:LogonTrigger/t:UserId", NS).text, "R&D\\asha")
        # 1 Jan 2027: Smart App Control blocked Python at one login; Task Scheduler must try again while signed in,
        # forever (no Duration), and skip the try while the launcher runs (IgnoreNew)
        rep = tree.find("t:Triggers/t:LogonTrigger/t:Repetition", NS)
        self.assertEqual(rep.find("t:Interval", NS).text, "PT5M")
        self.assertEqual(rep.find("t:StopAtDurationEnd", NS).text, "false")
        self.assertIsNone(rep.find("t:Duration", NS))
        self.assertEqual(tree.find("t:Settings/t:MultipleInstancesPolicy", NS).text, "IgnoreNew")
        self.assertEqual(tree.find("t:Settings/t:RestartOnFailure/t:Interval", NS).text, "PT1M")
        self.assertEqual(tree.find("t:Settings/t:RestartOnFailure/t:Count", NS).text, "999")
        self.assertEqual(tree.find("t:Settings/t:ExecutionTimeLimit", NS).text, "PT0S")
        self.assertEqual(tree.find("t:Settings/t:DisallowStartIfOnBatteries", NS).text, "false")
        self.assertEqual(tree.find("t:Settings/t:StopIfGoingOnBatteries", NS).text, "false")
        self.assertEqual(tree.find("t:Settings/t:MultipleInstancesPolicy", NS).text, "IgnoreNew")
        self.assertEqual(tree.find("t:Principals/t:Principal/t:LogonType", NS).text, "InteractiveToken")
        self.assertEqual(tree.find("t:Principals/t:Principal/t:RunLevel", NS).text, "LeastPrivilege")
        self.assertEqual(tree.find("t:Actions/t:Exec/t:Command", NS).text, f'"{pyw}"')
        self.assertEqual(tree.find("t:Actions/t:Exec/t:Arguments", NS).text, f'"{launcher}" --wait-lock')
        self.assertIn("R&amp;D", xml)
        # audit P1-4: 7 = BELOW_NORMAL, inherited by the launcher, the app and every Chrome window; 5 = normal
        self.assertEqual(tree.find("t:Settings/t:Priority", NS).text, "5")

    def test_schtasks_icacls_kill_lines(self):
        c = I.schtasks_commands(r"C:\S\scalefox-task.xml")
        self.assertEqual(c["create"], ["schtasks", "/Create", "/TN", "Scalefox", "/XML", r"C:\S\scalefox-task.xml",
                                       "/F"])
        self.assertEqual(c["run"], ["schtasks", "/Run", "/TN", "Scalefox"])
        self.assertEqual(c["end"], ["schtasks", "/End", "/TN", "Scalefox"])
        self.assertEqual(c["delete"], ["schtasks", "/Delete", "/TN", "Scalefox", "/F"])
        self.assertEqual(c["query"], ["schtasks", "/Query", "/TN", "Scalefox"])
        self.assertEqual(I.icacls_command(r"C:\D\api_token", "LAPTOP-1\\asha"),
                         ["icacls", r"C:\D\api_token", "/inheritance:r", "/grant:r", "LAPTOP-1\\asha:F"])
        self.assertEqual(I.windows_user(self.ENV), "LAPTOP-1\\asha")
        # never /T: that would also kill the app's Chrome checkout windows, mailbox Chrome and chromedriver
        self.assertEqual(L.kill_command(12, False, "Windows"), ["taskkill", "/PID", "12"])  # graceful request
        self.assertEqual(L.kill_command(12, True, "Windows"), ["taskkill", "/PID", "12", "/F"])
        self.assertEqual(L.kill_command(12, False, "Darwin"), ["kill", "-15", "12"])
        self.assertEqual(L.kill_command(12, True, "Darwin"), ["kill", "-9", "12"])

    def test_windows_terminate_kills_only_that_process(self):
        alive = iter([True] * 3 + [False] * 5)  # ignores the graceful request: forced after the short wait
        with mock.patch.object(L, "system_name", return_value="Windows"), \
                mock.patch.object(L, "pid_alive", side_effect=lambda pid: next(alive)), \
                mock.patch.object(L.subprocess, "run") as run, mock.patch.object(L.time, "sleep"), \
                mock.patch.object(L.time, "monotonic", side_effect=[float(i) for i in range(100)]):
            self.assertTrue(L.terminate_pid(4321, grace=5))
        cmds = [c.args[0] for c in run.call_args_list]
        self.assertEqual(cmds, [["taskkill", "/PID", "4321"], ["taskkill", "/PID", "4321", "/F"]])
        self.assertFalse(any("/T" in c for c in cmds))

    def test_desktop_and_shortcut(self):
        self.assertEqual(I.windows_desktop_dir(self.ENV, registry_value=r"%USERPROFILE%\OneDrive\Desktop"),
                         r"C:\Users\Asha Rao\OneDrive\Desktop")
        self.assertEqual(I.windows_desktop_dir(self.ENV, registry_value=""), r"C:\Users\Asha Rao\Desktop")
        self.assertEqual(I.windows_desktop_dir(self.ENV, registry_value=r"%NOPE%\Desktop"),
                         r"C:\Users\Asha Rao\Desktop")
        path, body = I.shortcut_spec("Windows", r"C:\Users\Asha Rao\Desktop", "http://127.0.0.1:5077/")
        self.assertEqual(path, r"C:\Users\Asha Rao\Desktop\Scalefox.url")
        self.assertEqual(body, b"[InternetShortcut]\r\nURL=http://127.0.0.1:5077/\r\nIconIndex=0\r\n")
        mpath, mbody = I.shortcut_spec("Darwin", "/Users/a/Desktop", "http://127.0.0.1:5077/")
        self.assertEqual(mpath, "/Users/a/Desktop/Scalefox.webloc")
        self.assertEqual(plistlib.loads(mbody), {"URL": "http://127.0.0.1:5077/"})

    def test_chrome_candidates_and_arch(self):
        c = I.chrome_candidates("Windows", self.ENV)
        self.assertIn(r"C:\Program Files\Google\Chrome\Application\chrome.exe", c)
        self.assertIn(r"C:\Users\Asha Rao\AppData\Local\Google\Chrome\Application\chrome.exe", c)
        self.assertEqual(I.detect_arch("Windows", {"PROCESSOR_ARCHITECTURE": "AMD64"}), "x86_64")
        self.assertEqual(I.detect_arch("Windows", {"PROCESSOR_ARCHITECTURE": "ARM64"}), "arm64")
        self.assertEqual(I.detect_arch("Windows", {"PROCESSOR_ARCHITECTURE": "x86",
                                                   "PROCESSOR_ARCHITEW6432": "AMD64"}), "x86_64")
        self.assertEqual(I.uv_asset("Windows", "x86_64")[0], "uv-x86_64-pc-windows-msvc.zip")
        self.assertEqual(I.uv_asset("Windows", "x86_64")[2], "uv.exe")
        self.assertEqual(I.uv_asset("Darwin", "arm64")[0], "uv-aarch64-apple-darwin.tar.gz")
        with self.assertRaises(I.InstallError):
            I.uv_asset("Windows", "x86")

    def test_keep_awake_windows(self):
        calls = []

        class K32:
            def SetThreadExecutionState(self, flags):
                calls.append(flags)
                return 1

        ka = L.KeepAwake(system="Windows", kernel32=K32())
        with mock.patch.object(ka, "on_ac_power_windows", side_effect=[True, True, False, True]):
            ka.tick()
            ka.tick()  # unchanged -> no extra call
            ka.tick()
            ka.tick()
        self.assertEqual(calls, [L.ES_CONTINUOUS | L.ES_SYSTEM_REQUIRED, L.ES_CONTINUOUS,
                                 L.ES_CONTINUOUS | L.ES_SYSTEM_REQUIRED])
        ka.stop()
        self.assertEqual(calls[-1], L.ES_CONTINUOUS)


class WindowsInstallerFlowTests(SandboxEnv):
    """Installer methods with system="Windows" on this Mac; all system commands are dry-run (logged only)."""

    def setUp(self):
        super().setUp()
        os.environ.update({"USERNAME": "asha", "USERDOMAIN": "LAPTOP-1"})
        self.inst = I.Installer(make_args(), system="Windows")
        self.home.mkdir(parents=True)
        self.logf = self.root / "win.log"
        self.inst.setup_logging(self.logf)

    def test_current_txt_pointer(self):
        S.write_release_files(self.home / "releases" / "v3.1.0", "3.1.0")
        self.inst.point_current("v3.1.0")
        self.assertEqual((self.home / "current.txt").read_text(), "v3.1.0")
        self.assertFalse((self.home / "current").exists(), "no symlink on Windows")
        self.assertEqual(L.current_release(self.home), self.home / "releases" / "v3.1.0")
        self.assertEqual((self.home / "VERSION").read_text().strip(), "v3.1.0")

    def test_scheduled_task_and_token_acl(self):
        self.inst.install_autostart()
        xml_path = self.home / "scalefox-task.xml"
        raw = xml_path.read_bytes()
        self.assertTrue(raw.startswith(b"\xff\xfe") or raw.startswith(b"\xfe\xff"), "UTF-16 with BOM")
        tree = ET.fromstring(raw)
        cmd = tree.find("t:Actions/t:Exec/t:Command", NS).text
        self.assertTrue(cmd.endswith('launcher-venv\\Scripts\\pythonw.exe"'), cmd)
        self.assertEqual(tree.find("t:Triggers/t:LogonTrigger/t:UserId", NS).text, "LAPTOP-1\\asha")
        log = self.logf.read_text()
        self.assertIn(f"DRY RUN (not executed): schtasks /Create /TN Scalefox /XML {xml_path} /F", log)
        self.assertIn("DRY RUN (not executed): schtasks /Run /TN Scalefox", log)
        self.assertEqual(self.inst.state["autostart"], "schtasks")
        self.assertFalse(self.inst.autostart_started)

        self.inst.prepare_data_root()
        self.assertIn(f"icacls {self.data / 'api_token'} /inheritance:r /grant:r LAPTOP-1\\asha:F",
                      self.logf.read_text())

        self.inst.stop_everything(remove_autostart=True)
        log = self.logf.read_text()
        self.assertIn("DRY RUN (not executed): schtasks /End /TN Scalefox", log)
        self.assertIn("DRY RUN (not executed): schtasks /Delete /TN Scalefox /F", log)

    def test_windows_start_uses_pythonw_detached(self):
        with mock.patch("subprocess.Popen") as popen, mock.patch.object(L, "check_health", return_value=True), \
                mock.patch.object(self.inst, "port_busy", return_value=False):
            self.inst.start_app()
        cmd = popen.call_args[0][0]
        self.assertTrue(cmd[0].endswith("launcher-venv\\Scripts\\pythonw.exe"), cmd)
        self.assertEqual(cmd[1], str(self.home / "launcher.py"))
        self.assertEqual(popen.call_args[1]["creationflags"], 0x00000008 | 0x00000200)
        self.assertNotIn("start_new_session", popen.call_args[1])

    def test_windows_python_install_flags(self):
        self.inst.uv = Path("uv.exe")
        seen = []

        def fake_run(cmd, env=None, **_kw):
            seen.append([str(c) for c in cmd])
            out = str(S.TESTS_DIR / "support.py") if cmd[1:3] == ["python", "find"] else "3.12.9"
            return subprocess.CompletedProcess(cmd, 0, out, "")

        with mock.patch.object(self.inst, "run", side_effect=fake_run):
            self.inst.ensure_python()
        self.assertEqual(seen[0], ["uv.exe", "python", "install", "3.12", "--no-bin", "--no-registry"])
        self.assertEqual(seen[1], ["uv.exe", "python", "find", "--managed-python", "3.12"])


class Utf8ChildOutputTests(SandboxEnv):
    """Windows audit P0-2: uv prints UTF-8; text=True alone decodes with the ANSI code page (cp1252 on Windows)."""

    def test_run_decodes_utf8_for_a_non_ascii_user_name(self):
        inst = I.Installer(make_args(), system="Windows")
        path = "C:\\Users\\R\u0101j K\u00fcmar\\AppData\\Local\\Scalefox\\python\\python.exe"
        script = f"import sys; sys.stdout.buffer.write({path!r}.encode('utf-8'))"
        # a parent whose locale is ASCII/ANSI must still read the bytes as UTF-8 (0x81 is undefined in cp1252)
        with mock.patch.dict(os.environ, {"PYTHONUTF8": "0", "PYTHONIOENCODING": "ascii"}):
            out = inst.run([S.sys.executable, "-c", script]).stdout
        self.assertEqual(out, path)

    def test_every_child_call_names_utf8_and_no_console_window(self):
        inst = I.Installer(make_args(), system="Windows")
        seen = []

        def fake(cmd, **kw):
            seen.append(kw)
            return subprocess.CompletedProcess(cmd, 0, "uv 0.11.26", "")

        uv = Path("uv.exe")
        with mock.patch.object(I.subprocess, "run", side_effect=fake), \
                mock.patch.object(I, "no_window_kwargs", return_value={"creationflags": 0x08000000}):
            inst.run(["uv", "python", "find"])
            self.assertEqual(inst._uv_version(uv), "uv 0.11.26")
        self.assertEqual(len(seen), 2)
        for kw in seen:
            self.assertEqual((kw.get("encoding"), kw.get("errors")), ("utf-8", "replace"))
            self.assertEqual(kw.get("creationflags"), 0x08000000)  # CREATE_NO_WINDOW
        with mock.patch.object(I.os, "name", "nt"):
            self.assertEqual(I.no_window_kwargs(), {"creationflags": 0x08000000})
        with mock.patch.object(I.os, "name", "posix"):
            self.assertEqual(I.no_window_kwargs(), {})

    def test_windows_scripts_set_utf8_and_quiet_progress(self):
        bat = (S.REPO_ROOT / "installer" / "install_windows.bat").read_text(encoding="utf-8")
        ps1 = (S.REPO_ROOT / "installer" / "bootstrap_windows.ps1").read_text(encoding="utf-8")
        self.assertIn('set "PYTHONUTF8=1"', bat)
        self.assertLess(bat.index("PYTHONUTF8"), bat.index('"%HERE%install.py"'))
        self.assertIn('$env:PYTHONUTF8 = "1"', ps1)
        self.assertIn("$ProgressPreference = 'SilentlyContinue'", ps1)
        self.assertLess(ps1.index("$ProgressPreference"), ps1.index("Invoke-WebRequest"))


class PortCheckTests(SandboxEnv):
    """Windows audit P1-5: a port in a Hyper-V/WSL/Docker excluded range cannot be bound although nothing listens."""

    NETSH = """
Protocol tcp Port Exclusion Ranges

Start Port    End Port
----------    --------
      5040        5139
     50000       50059     *

* - Administered port exclusions.
"""

    def test_parse_excluded_ranges(self):
        self.assertEqual(I.parse_excluded_ranges(self.NETSH), [(5040, 5139), (50000, 50059)])
        self.assertEqual(I.parse_excluded_ranges("Anfangsport  Endport\n  1 2\n 9 3\n"), [(1, 2)])
        self.assertEqual(I.parse_excluded_ranges(""), [])

    def test_port_problem_real_sockets(self):
        import socket
        free = S.free_port()
        self.assertEqual(I.port_problem(free), "")
        with socket.socket() as srv:
            srv.bind(("127.0.0.1", 0))
            srv.listen(1)
            self.assertEqual(I.port_problem(srv.getsockname()[1]), "busy")

    def test_port_problem_maps_bind_errors(self):
        import socket as sk
        cases = [(OSError(10013, "forbidden"), 10013, "reserved"), (OSError(13, "denied"), None, "reserved"),
                 (OSError(10048, "in use"), 10048, "in_use"), (OSError(48, "in use"), None, "in_use")]
        for exc, winerror, want in cases:
            exc.winerror = winerror
            sock = mock.MagicMock()
            sock.__enter__.return_value = sock
            sock.connect_ex.return_value = 111
            sock.bind.side_effect = exc
            with self.subTest(want=want), mock.patch.object(I.socket, "socket", return_value=sock):
                self.assertEqual(I.port_problem(5077), want)
        self.assertTrue(hasattr(sk, "SO_REUSEADDR"))

    def test_suggest_port_skips_excluded_ranges_and_busy_ports(self):
        probe = lambda p: "busy" if p == 5141 else ""  # noqa: E731
        self.assertEqual(I.suggest_port(5077, [(5040, 5139), (5140, 5140)], probe=probe), 5142)
        self.assertIsNone(I.suggest_port(5077, [(5078, 65535)], probe=probe))

    def test_reserved_port_stops_the_install_with_a_clear_message(self):
        inst = I.Installer(make_args(port=5077), system="Windows")
        with mock.patch.object(I, "port_problem", side_effect=lambda p, *a: "reserved" if p == 5077 else ""), \
                mock.patch.object(I, "windows_excluded_ranges", return_value=[(5040, 5139)]):
            with self.assertRaises(I.InstallError) as ctx:
                inst.check_port()
        self.assertIn("Port 5077 cannot be used", str(ctx.exception))
        self.assertIn("excluded port range 5040-5139", str(ctx.exception))
        self.assertIn("install_windows.bat --port 5140", ctx.exception.hint)

    def test_busy_port_message_and_free_port_passes(self):
        inst = I.Installer(make_args(port=5077), system="Darwin")
        with mock.patch.object(I, "port_problem", side_effect=lambda p, *a: "busy" if p == 5077 else ""):
            with self.assertRaises(I.InstallError) as ctx:
                inst.check_port()
        self.assertIn("already used by another program", str(ctx.exception))
        self.assertIn("--port 5078", ctx.exception.hint)
        with mock.patch.object(I, "port_problem", return_value=""):
            inst.check_port()  # no exception

    def test_listener_that_refuses_connects_is_busy_time_wait_is_not(self):
        # Windows CI run 52169835216: a listen(1) socket that never accepts, its backlog filled by earlier connect
        # checks -> Windows refuses the connect, the bind says address-in-use -> was 'in_use' -> 240 s hang
        sock = mock.MagicMock()
        sock.__enter__.return_value = sock
        sock.connect_ex.return_value = 10061  # WSAECONNREFUSED
        exc = OSError(10048, "in use")
        exc.winerror = 10048
        sock.bind.side_effect = exc
        with mock.patch.object(I.socket, "socket", return_value=sock):
            self.assertEqual(I.port_problem(5077, listeners=lambda p: [6476]), "busy")
            self.assertEqual(I.port_problem(5077, listeners=lambda p: []), "in_use")  # TIME_WAIT: no LISTENING row
            self.assertEqual(I.port_problem(5077, listeners=mock.Mock(side_effect=OSError("netstat"))), "in_use")

    def test_never_accepting_listener_with_full_backlog_stops_the_install(self):
        """Real sockets on every OS: a listen(1) server that never accepts, plus connects that fill its backlog."""
        import socket
        port = S.free_port(7680)
        inst = I.Installer(make_args(port=port), system=L.system_name())
        clients = []
        try:
            with socket.socket() as srv:
                srv.bind(("127.0.0.1", port))
                srv.listen(1)
                for _ in range(8):
                    c = socket.socket()
                    c.settimeout(0.3)
                    c.connect_ex(("127.0.0.1", port))
                    clients.append(c)
                self.assertNotEqual(I.port_problem(port), "", "the port is taken")
                with self.assertRaises(I.InstallError) as ctx:
                    inst.check_port(wait=1.0)
                self.assertIn(f"Port {port} is already used by another program", str(ctx.exception))
        finally:
            for c in clients:
                c.close()

    def test_lasting_in_use_on_posix_is_busy_windows_still_tries(self):
        with mock.patch.object(I, "port_problem", return_value="in_use"), mock.patch.object(I.time, "sleep"):
            with self.assertRaises(I.InstallError) as ctx:
                I.Installer(make_args(port=5077), system="Linux").check_port(wait=0)
            self.assertIn("already used by another program", str(ctx.exception))
            with self.assertRaises(I.InstallError):
                I.Installer(make_args(port=5077), system="Darwin").check_port(wait=0)
            win = I.Installer(make_args(port=5077), system="Windows")
            with mock.patch.object(I, "windows_excluded_ranges", return_value=[]), \
                    mock.patch.object(I, "suggest_port", return_value=5078):
                win.check_port(wait=0)  # TIME_WAIT-like in_use without a listener: warned, install goes on
            self.assertTrue(any("still looks in use" in w for w in win.warnings))

    def test_brief_in_use_after_a_stop_is_waited_for(self):
        inst = I.Installer(make_args(port=5077), system="Windows")
        answers = iter(["in_use", "in_use", ""])
        with mock.patch.object(I, "port_problem", side_effect=lambda p, *a: next(answers)), \
                mock.patch.object(I.time, "sleep"):
            inst.check_port()


# ----------------------------------------------------------------------------------------------- uv download

class UvDownloadTests(SandboxEnv):
    def _fake_archive(self, kind: str) -> Path:
        src = self.root / "assets"
        src.mkdir(exist_ok=True)
        uv_script = b"#!/bin/sh\necho 'uv 0.11.26 (fake)'\n"
        if kind == "tar":
            path = src / "uv-aarch64-apple-darwin.tar.gz"
            with tarfile.open(path, "w:gz") as tf:
                for name, data in (("uv-aarch64-apple-darwin/uv", uv_script), ("uv-aarch64-apple-darwin/uvx", b"x"),
                                   ("../evil", b"nope")):
                    info = tarfile.TarInfo(name)
                    info.size = len(data)
                    info.mode = 0o755
                    tf.addfile(info, io.BytesIO(data))
        else:
            path = src / "uv-x86_64-pc-windows-msvc.zip"
            with zipfile.ZipFile(path, "w") as zf:
                zf.writestr("uv.exe", b"MZfake")
                zf.writestr("uvx.exe", b"MZ")
        return path

    @unittest.skipIf(os.name == "nt", "runs the extracted #!/bin/sh fake uv; Windows: test_zip_member_extract")
    def test_download_verify_extract(self):
        archive = self._fake_archive("tar")
        sha = I.sha256_file(archive)
        inst = I.Installer(make_args(), system="Darwin")
        inst.setup_logging(self.root / "uv.log")
        url = archive.parent.as_uri() + "/{asset}"
        with mock.patch.object(I, "UV_DOWNLOAD", url), \
                mock.patch.dict(I.UV_ASSETS, {("Darwin", "arm64"): (archive.name, sha)}):
            uv = inst.ensure_uv("arm64")
        self.assertEqual(uv, self.home / "bin" / "uv")
        self.assertIn("uv 0.11.26", subprocess.run([str(uv), "--version"], capture_output=True, text=True).stdout)
        self.assertFalse((self.home / "downloads" / archive.name).exists())
        self.assertFalse((self.home.parent / "evil").exists())
        self.assertIn("checksum OK", (self.root / "uv.log").read_text())
        # second run: pinned version already there -> no download
        with mock.patch.object(I, "download", side_effect=AssertionError("must not download again")):
            self.assertEqual(inst.ensure_uv("arm64"), uv)

    def test_checksum_mismatch_rejected(self):
        archive = self._fake_archive("tar")
        inst = I.Installer(make_args(), system="Darwin")
        inst.setup_logging(None)
        with mock.patch.object(I, "UV_DOWNLOAD", archive.parent.as_uri() + "/{asset}"), \
                mock.patch.dict(I.UV_ASSETS, {("Darwin", "arm64"): (archive.name, "0" * 64)}):
            with self.assertRaises(I.InstallError) as ctx:
                inst.ensure_uv("arm64")
        self.assertIn("Checksum mismatch", str(ctx.exception))
        self.assertFalse((self.home / "bin" / "uv").exists())
        self.assertFalse((self.home / "downloads" / archive.name).exists())

    def test_zip_member_extract(self):
        archive = self._fake_archive("zip")
        dest = self.root / "uv.exe"
        I.extract_member(archive, "uv.exe", dest)
        self.assertEqual(dest.read_bytes(), b"MZfake")

    def test_pinned_checksums_look_valid(self):
        self.assertEqual(I.UV_VERSION, "0.11.26")
        for (system, arch), (asset, sha) in I.UV_ASSETS.items():
            self.assertRegex(sha, r"^[0-9a-f]{64}$")
            self.assertIn(asset.split("-")[1], ("aarch64", "x86_64"))


# ----------------------------------------------------------------------------------------------- misc helpers

class HelperTests(unittest.TestCase):
    def test_tags(self):
        self.assertEqual(I.pick_latest_tag(["v1.2.0", "v1.10.0", "v1.9.9", "nightly", "v2.0.0-rc1"]), "v1.10.0")
        self.assertIsNone(I.pick_latest_tag(["main", "nightly"]))
        out = "abc\trefs/tags/v1.0.0\ndef\trefs/tags/v1.0.0^{}\n123\trefs/tags/v1.1.0\nzz\trefs/heads/main\n"
        self.assertEqual(I.parse_ls_remote_tags(out), ["v1.0.0", "v1.1.0"])

    def test_release_rules_match_updater(self):
        R = S.FakeGitHub.release
        self.assertTrue(I.release_offerable(R("v1.0.0")))
        for bad in (R("v1.0.0", draft=True), R("v1.0.0", prerelease=True), R("v1.0.0-rc1"), R("1.0.0"),
                    {"tag_name": "v1.0.0"}, {"tag_name": "v1.0.0", "draft": None, "prerelease": False}, None, []):
            self.assertFalse(I.release_offerable(bad), bad)
        mod = S.load_updater()
        if mod is not None:  # same verdicts as the updater's own rule
            for rel in (R("v1.0.0"), R("v1.0.0", draft=True), R("v1.0.0", prerelease=True), R("v1.0.0-rc1")):
                self.assertEqual(I.release_offerable(rel), mod.GitHubSource._offerable(rel, False), rel)

    def test_release_api_calls_with_mock(self):
        import urllib.error
        calls = []

        class Resp(io.BytesIO):
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

        answers = {
            "/repos/o/r/releases/latest": {"tag_name": "v2.1.0", "draft": False, "prerelease": False},
            "/repos/o/r/releases/tags/v2.1.0": {"tag_name": "v2.1.0", "draft": False, "prerelease": False},
            "/repos/o/r/releases/tags/v2.2.0": {"tag_name": "v2.2.0", "draft": True, "prerelease": False},
        }

        class Opener:
            def open(self, req, timeout=None):
                path = req.full_url.replace("https://api.github.com", "")
                calls.append((path, req.get_header("User-agent")))
                if path not in answers:
                    raise urllib.error.HTTPError(req.full_url, 404, "Not Found", {}, None)
                return Resp(json.dumps(answers[path]).encode())

        with mock.patch.object(I, "_OPENER", Opener()), mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("SCALEFOX_GITHUB_API", None)
            self.assertEqual(I.latest_published_release("o/r"), "v2.1.0")
            self.assertTrue(I.is_published_release("o/r", "v2.1.0"))
            self.assertFalse(I.is_published_release("o/r", "v2.2.0"))   # draft
            self.assertFalse(I.is_published_release("o/r", "v2.0.9"))   # tag without a release (404)
            answers.pop("/repos/o/r/releases/latest")
            self.assertIsNone(I.latest_published_release("o/r"))        # no release at all (404)
        self.assertEqual(calls[0][0], "/repos/o/r/releases/latest")
        self.assertTrue(calls[0][1].startswith("scalefox-installer/"))
        self.assertFalse(any("/tags?" in c[0] or c[0].endswith("/tags") for c in calls))

    def test_repo_placeholder(self):
        self.assertTrue(I.repo_configured(I.GITHUB_REPO))  # the public repo is set (coder-irwin/scalefox)
        self.assertFalse(I.repo_configured("OWNER/scalefox"))
        self.assertFalse(I.repo_configured("not a repo"))
        self.assertTrue(I.repo_configured("acme/scalefox"))

    def test_tar_strip_is_safe(self):
        root = S.make_tmp("tar-")
        try:
            def make(name, entries):
                path = root / name
                with tarfile.open(path, "w:gz") as tf:
                    for arc, data, kind in entries:
                        info = tarfile.TarInfo(arc)
                        if kind == "sym":
                            info.type, info.linkname = tarfile.SYMTYPE, "/etc/passwd"
                            tf.addfile(info)
                        else:
                            info.size, info.mode = len(data), 0o755 if kind == "exe" else 0o644
                            tf.addfile(info, io.BytesIO(data))
                return path
            good = make("good.tgz", [("top/app.py", b"print(1)", "f"), ("top/bin/run", b"#!/bin/sh", "exe"),
                                     ("top/link", b"", "sym")])
            self.assertEqual(I.extract_tar_strip(good, root / "out"), 2)
            self.assertEqual((root / "out" / "app.py").read_text(), "print(1)")
            self.assertTrue(os.access(root / "out" / "bin" / "run", os.X_OK))
            self.assertFalse((root / "out" / "link").exists(), "links are skipped")
            for name, entries in (("two.tgz", [("a/x", b"1", "f"), ("b/y", b"2", "f")]),
                                  ("dots.tgz", [("top/../../escape.txt", b"x", "f")]),
                                  ("empty.tgz", [("top/link", b"", "sym")])):
                with self.assertRaises(I.InstallError, msg=name):
                    I.extract_tar_strip(make(name, entries), root / ("o-" + name))
            self.assertFalse((root / "escape.txt").exists())
        finally:
            S.cleanup_tmp(root)

    def test_lock_and_git_url(self):
        self.assertFalse(I.lock_has_requirements("# only comments\n\n"))
        self.assertTrue(I.lock_has_requirements("# x\nflask==3.0.3\n"))
        self.assertTrue(I.is_git_url("https://github.com/o/r.git"))
        self.assertTrue(I.is_git_url("git@github.com:o/r.git"))
        self.assertFalse(I.is_git_url("/Users/a/folder"))

    def test_constants_match_contract(self):
        self.assertEqual(I.LAUNCHD_LABEL, "in.scalefox.user")
        self.assertEqual(I.WINDOWS_TASK_NAME, "Scalefox")
        self.assertEqual(I.PYTHON_VERSION, "3.12")
        self.assertNotIn("OWNER/", I.GITHUB_REPO)
        self.assertEqual(I.REPO_URL, f"https://github.com/{I.GITHUB_REPO}.git")
        self.assertEqual(I.GITHUB_API, "https://api.github.com")


if __name__ == "__main__":
    unittest.main()
