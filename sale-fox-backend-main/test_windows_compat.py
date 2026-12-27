"""Windows 10/11 runtime (27 Dec 2026, public app step 8), proven on any OS by pretending to be Windows.

oscompat.system is patched to 'Windows' (and back to 'Darwin' / 'Linux' for the unchanged paths); every subprocess,
ctypes call, DevTools socket and Chrome is a mock. Nothing is started, killed or opened, no store profile is read, and
every file goes to a temporary folder. What only a real Windows laptop can prove is listed in the step 8 report."""
import os
import shutil
import socket
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE / "automation"))
import tests_support  # noqa: F401,E402
import oscompat  # noqa: E402
import chrome_session  # noqa: E402

WIN = mock.patch.object(oscompat, "system", return_value="Windows")
MAC = mock.patch.object(oscompat, "system", return_value="Darwin")
LINUX = mock.patch.object(oscompat, "system", return_value="Linux")


def _no_os_kill(*_a, **_k):
    raise AssertionError("os.kill on Windows calls TerminateProcess: it must never be used there")


class OsCompatTests(unittest.TestCase):
    def test_detached_kwargs_per_os(self):
        with WIN:
            self.assertEqual(oscompat.detached_kwargs(),
                             {"creationflags": oscompat.DETACHED_PROCESS | oscompat.CREATE_NEW_PROCESS_GROUP})
            self.assertEqual(oscompat.no_window_kwargs(), {"creationflags": oscompat.CREATE_NO_WINDOW})
        for patch in (MAC, LINUX):
            with patch:
                self.assertEqual(oscompat.detached_kwargs(), {"start_new_session": True})
                self.assertEqual(oscompat.no_window_kwargs(), {})

    def test_pid_alive_on_windows_never_uses_os_kill(self):
        with WIN, mock.patch.object(oscompat.os, "kill", side_effect=_no_os_kill), \
                mock.patch.object(oscompat, "_win_pid_alive", side_effect=lambda pid: pid == 42) as probe:
            self.assertTrue(oscompat.pid_alive(42))
            self.assertFalse(oscompat.pid_alive(43))
            self.assertFalse(oscompat.pid_alive(0))
            self.assertFalse(oscompat.pid_alive("x"))
        self.assertEqual([c.args[0] for c in probe.call_args_list], [42, 43])

    def test_pid_alive_on_windows_when_ctypes_fails_is_false(self):
        with WIN, mock.patch.object(oscompat.os, "kill", side_effect=_no_os_kill), \
                mock.patch.object(oscompat, "_win_pid_alive", side_effect=OSError("no kernel32")):
            self.assertFalse(oscompat.pid_alive(42))

    def test_pid_alive_posix(self):
        with MAC:
            self.assertTrue(oscompat.pid_alive(os.getpid()))
            with mock.patch.object(oscompat.os, "kill", side_effect=ProcessLookupError()):
                self.assertFalse(oscompat.pid_alive(12345))
            with mock.patch.object(oscompat.os, "kill", side_effect=PermissionError()):
                self.assertTrue(oscompat.pid_alive(1))

    def test_replace_file_retries_on_windows(self):
        tmp = Path(tempfile.mkdtemp(prefix="salefox_replace_"))
        self.addCleanup(shutil.rmtree, tmp, True)
        src, dst = tmp / "a.tmp", tmp / "a.json"
        src.write_text("new", encoding="utf-8")
        dst.write_text("old", encoding="utf-8")
        real = os.replace
        calls = []

        def flaky(a, b):
            calls.append(1)
            if len(calls) < 3:
                raise PermissionError(32, "The process cannot access the file")
            real(a, b)
        with WIN, mock.patch.object(oscompat.os, "replace", side_effect=flaky), mock.patch.object(oscompat.time, "sleep"):
            oscompat.replace_file(src, dst)
        self.assertEqual(len(calls), 3)
        self.assertEqual(dst.read_text(encoding="utf-8"), "new")

    def test_replace_file_gives_up_and_posix_does_not_retry(self):
        with WIN, mock.patch.object(oscompat.os, "replace", side_effect=PermissionError()) as rep, \
                mock.patch.object(oscompat.time, "sleep"), self.assertRaises(PermissionError):
            oscompat.replace_file("a", "b", attempts=4)
        self.assertEqual(rep.call_count, 4)
        with MAC, mock.patch.object(oscompat.os, "replace", side_effect=PermissionError()) as rep, \
                self.assertRaises(PermissionError):
            oscompat.replace_file("a", "b")
        self.assertEqual(rep.call_count, 1)


class RestrictToCurrentUserTests(unittest.TestCase):
    """cards.local.json / .bak-* / mail.env: 0600 on POSIX, icacls on Windows (0600 does nothing there)."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="salefox_secure_"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.file = self.tmp / "cards.local.json"
        self.file.write_text("{}", encoding="utf-8")
        self.file.chmod(0o644)

    def test_windows_runs_the_installers_icacls_command(self):
        env = {"USERNAME": "asha", "USERDOMAIN": "LAPTOP-1"}
        with WIN, mock.patch.dict(os.environ, env), \
                mock.patch.object(oscompat.os, "chmod", side_effect=AssertionError("chmod does nothing on Windows")), \
                mock.patch.object(oscompat.subprocess, "run", return_value=SimpleNamespace(returncode=0)) as run:
            self.assertTrue(oscompat.restrict_to_current_user(self.file))
        self.assertEqual(run.call_args.args[0],
                         ["icacls", str(self.file), "/inheritance:r", "/grant:r", "LAPTOP-1\\asha:F"])
        self.assertEqual(run.call_args.kwargs.get("creationflags"), oscompat.CREATE_NO_WINDOW)

    def test_same_command_as_the_installer(self):
        sys.path.insert(0, str(HERE.parent / "installer"))
        try:
            import install
        except Exception as exc:  # noqa: BLE001
            self.skipTest(f"installer not importable here: {exc}")
        self.assertEqual(oscompat.icacls_command("C:\\d\\f", "D\\u"), install.icacls_command("C:\\d\\f", "D\\u"))
        env = {"USERNAME": "u", "USERDOMAIN": "D"}
        self.assertEqual(oscompat.windows_user(env), install.windows_user(env))
        self.assertEqual(oscompat.windows_user({"USERNAME": "u"}), install.windows_user({"USERNAME": "u"}))

    def test_windows_failure_is_reported_not_raised(self):
        for outcome in (SimpleNamespace(returncode=5, stderr="Access is denied.", stdout=""), FileNotFoundError("icacls")):
            kw = {"side_effect": outcome} if isinstance(outcome, Exception) else {"return_value": outcome}
            with WIN, mock.patch.object(oscompat.subprocess, "run", **kw), self.assertLogs("oscompat", "WARNING"):
                self.assertFalse(oscompat.restrict_to_current_user(self.file))

    def test_posix_chmod_0600_and_no_subprocess(self):
        with MAC, mock.patch.object(oscompat.subprocess, "run", side_effect=AssertionError("no icacls on POSIX")), \
                mock.patch.object(oscompat.os, "chmod", wraps=os.chmod) as chmod:
            self.assertTrue(oscompat.restrict_to_current_user(self.file))
        chmod.assert_called_once_with(str(self.file), 0o600)
        if os.name != "nt":  # on a Windows host os.chmod only sets the read-only flag: no POSIX mode bits to read back
            self.assertEqual(self.file.stat().st_mode & 0o777, 0o600)

    def test_missing_file_is_false(self):
        with WIN, mock.patch.object(oscompat.subprocess, "run", side_effect=AssertionError("nothing to protect")):
            self.assertFalse(oscompat.restrict_to_current_user(self.tmp / "missing.json"))


# Process rows as PowerShell's Win32_Process query returns them (CommandLine as Windows writes it).
PROFILE1 = r"C:\Users\Asha Rao\AppData\Local\ScalefoxData\chrome-profiles\amazon\account_1"
PROFILE10 = r"C:\Users\Asha Rao\AppData\Local\ScalefoxData\chrome-profiles\amazon\account_10"
CHROME = r'"C:\Program Files\Google\Chrome\Application\chrome.exe"'


def _procs():
    return [
        {"pid": 500, "ppid": 4, "name": "chromedriver.exe", "cmd": "chromedriver.exe --port=50111"},
        {"pid": 610, "ppid": 4, "name": "chrome.exe",
         "cmd": f'{CHROME} --remote-debugging-port=9661 "--user-data-dir={PROFILE10}" --no-first-run'},
        {"pid": 611, "ppid": 610, "name": "chrome.exe",
         "cmd": f'{CHROME} --type=renderer "--user-data-dir={PROFILE1}" --lang=en-US'},
        {"pid": 612, "ppid": 500, "name": "chrome.exe",  # case and separators differ from the app's own path string
         "cmd": f'{CHROME} --remote-debugging-port=9651 '
                f'"--user-data-dir={PROFILE1.lower().replace(chr(92) + "users", "/USERS")}" data:,'},
    ]


class WindowsProfileOwnerTests(unittest.TestCase):
    def test_win_split_follows_windows_quoting(self):
        self.assertEqual(chrome_session.win_split(r'"C:\Program Files\x.exe" "--user-data-dir=C:\A B\c" --n'),
                         [r"C:\Program Files\x.exe", r"--user-data-dir=C:\A B\c", "--n"])
        self.assertEqual(chrome_session.win_split(r'--user-data-dir="C:\A B\c" x'), [r"--user-data-dir=C:\A B\c", "x"])
        self.assertEqual(chrome_session.win_split(r'a\\\"b c\\"d e"'), [r'a\"b', r'c\d e'])
        self.assertEqual(chrome_session.win_split(r'C:\dir\ "" end'), [r"C:\dir" + "\\", "", "end"])

    def test_finds_the_browser_process_of_exactly_this_profile(self):
        with WIN, mock.patch.object(chrome_session, "_win_processes", side_effect=_procs), \
                mock.patch.object(chrome_session.os, "readlink", side_effect=AssertionError("no SingletonLock on Windows")):
            self.assertEqual(chrome_session.profile_owner_pid(PROFILE1), 612)   # not the renderer 611
            self.assertEqual(chrome_session.profile_owner_pid(PROFILE10), 610)  # account_1 never matches account_10
            self.assertIsNone(chrome_session.profile_owner_pid(PROFILE1.replace("amazon", "flipkart")))

    def test_no_process_list_means_no_owner(self):
        with WIN, mock.patch.object(chrome_session, "_win_processes", return_value=[]):
            self.assertIsNone(chrome_session.profile_owner_pid(PROFILE1))

    def test_process_list_comes_from_powershell_without_a_console_window(self):
        out = ('[{"ProcessId":612,"ParentProcessId":500,"Name":"chrome.exe","CommandLine":"chrome.exe --x"},'
               '{"ProcessId":"bad"}]')
        with WIN, mock.patch.object(chrome_session.subprocess, "run",
                                    return_value=SimpleNamespace(stdout=out)) as run:
            rows = chrome_session._win_processes()
        self.assertEqual(rows, [{"pid": 612, "ppid": 500, "name": "chrome.exe", "cmd": "chrome.exe --x"}])
        cmd, kwargs = run.call_args.args[0], run.call_args.kwargs
        self.assertEqual(cmd[0], "powershell.exe")
        self.assertIn("Win32_Process", cmd[-1])
        self.assertIn("UTF8", cmd[-1])  # non-ASCII user names survive (console code page is not UTF-8)
        self.assertEqual(kwargs.get("encoding"), "utf-8")
        self.assertEqual(kwargs.get("creationflags"), oscompat.CREATE_NO_WINDOW)

    def test_process_list_single_object_and_failures(self):
        one = '{"ProcessId":7,"ParentProcessId":1,"Name":"chrome.exe","CommandLine":null}'
        with WIN, mock.patch.object(chrome_session.subprocess, "run", return_value=SimpleNamespace(stdout=one)):
            self.assertEqual(chrome_session._win_processes(), [{"pid": 7, "ppid": 1, "name": "chrome.exe", "cmd": ""}])
        with WIN, mock.patch.object(chrome_session.subprocess, "run", side_effect=FileNotFoundError("powershell")):
            self.assertEqual(chrome_session._win_processes(), [])
        with WIN, mock.patch.object(chrome_session.subprocess, "run", return_value=SimpleNamespace(stdout="garbage")):
            self.assertEqual(chrome_session._win_processes(), [])

    def test_process_list_survives_a_bom_and_asks_for_utf8_without_one(self):
        """Windows audit P0-4: [Text.Encoding]::UTF8 writes a BOM; a leading U+FEFF used to make every lookup []."""
        self.assertIn("UTF8Encoding $false", chrome_session._WIN_PS_SCRIPT)
        self.assertNotIn("[System.Text.Encoding]::UTF8", chrome_session._WIN_PS_SCRIPT)
        out = '﻿[{"ProcessId":612,"ParentProcessId":500,"Name":"chrome.exe","CommandLine":"chrome.exe --x"}]\r\n'
        with WIN, mock.patch.object(chrome_session.subprocess, "run",
                                    return_value=SimpleNamespace(stdout=out, returncode=0, stderr="")):
            rows = chrome_session._win_processes()
        self.assertEqual(rows, [{"pid": 612, "ppid": 500, "name": "chrome.exe", "cmd": "chrome.exe --x"}])

    def test_process_list_failures_are_logged_not_silent(self):
        cases = [
            SimpleNamespace(stdout="", returncode=1, stderr="running scripts is disabled on this system"),
            SimpleNamespace(stdout="Get-CimInstance : Access denied", returncode=0, stderr=""),
        ]
        for res in cases:
            with self.subTest(res=res), WIN, mock.patch.object(chrome_session, "_win_ps_failures", 0), \
                    mock.patch.object(chrome_session.subprocess, "run", return_value=res), \
                    self.assertLogs(chrome_session._log, "WARNING") as logs:
                self.assertEqual(chrome_session._win_processes(), [])
            self.assertIn("PowerShell", logs.output[0])
        with WIN, mock.patch.object(chrome_session, "_win_ps_failures", 0), \
                mock.patch.object(chrome_session.subprocess, "run", side_effect=OSError("powershell.exe missing")), \
                self.assertLogs(chrome_session._log, "DEBUG") as logs:
            chrome_session._win_processes()
            chrome_session._win_processes()  # the second failure does not flood the log
        self.assertEqual([r.levelname for r in logs.records], ["WARNING", "DEBUG"])
        # no Chrome running: empty output with exit code 0 is a normal answer, nothing is logged
        with WIN, mock.patch.object(chrome_session, "_win_ps_failures", 0), \
                mock.patch.object(chrome_session.subprocess, "run",
                                  return_value=SimpleNamespace(stdout="", returncode=0, stderr="")), \
                mock.patch.object(chrome_session._log, "log") as log:
            self.assertEqual(chrome_session._win_processes(), [])
        log.assert_not_called()

    def test_ps_and_running_on_windows(self):
        with WIN, mock.patch.object(chrome_session.subprocess, "run", side_effect=AssertionError("no ps on Windows")), \
                mock.patch.object(chrome_session.os, "kill", side_effect=_no_os_kill), \
                mock.patch.object(oscompat, "_win_pid_alive", return_value=True):
            self.assertEqual(chrome_session._ps(612, "ppid"), "")
            self.assertTrue(chrome_session._running(612))


class WindowsCloseWindowTests(unittest.TestCase):
    def _run(self, devtools_ok, exits_after, port=9651):
        """exits_after: 'devtools' | 'graceful' | 'force' | 'never' - which step makes Chrome 612 exit."""
        state = {"alive": True, "killed": []}

        def taskkill(cmd, **kwargs):
            self.assertEqual(kwargs.get("creationflags"), oscompat.CREATE_NO_WINDOW)
            state["killed"].append(cmd)
            pid, force = int(cmd[2]), "/F" in cmd
            if pid == 612 and ((force and exits_after == "force") or (not force and exits_after == "graceful")):
                state["alive"] = False
            return SimpleNamespace(returncode=0)

        def devtools(port):
            if exits_after == "devtools":
                state["alive"] = False
            return devtools_ok

        with WIN, mock.patch.object(chrome_session, "_win_processes", side_effect=_procs), \
                mock.patch.object(chrome_session.os, "kill", side_effect=_no_os_kill), \
                mock.patch.object(chrome_session, "close_via_devtools", side_effect=devtools) as cdp, \
                mock.patch.object(chrome_session.subprocess, "run", side_effect=taskkill), \
                mock.patch.object(oscompat, "_win_pid_alive", side_effect=lambda pid: state["alive"] if pid == 612 else False), \
                mock.patch.object(chrome_session.time, "sleep"), \
                mock.patch.object(chrome_session.time, "time", side_effect=[float(i) for i in range(0, 10000)]):
            ok = chrome_session.close_profile_window(612, timeout_s=4, port=port)
        return ok, state["killed"], cdp

    def test_devtools_close_first_then_the_leftover_chromedriver(self):
        ok, killed, cdp = self._run(True, "devtools")
        self.assertTrue(ok)
        cdp.assert_called_once_with(9651)
        self.assertEqual(killed, [["taskkill", "/PID", "500", "/T", "/F"]])  # Chrome itself was never force-killed

    def test_devtools_never_used_on_a_port_this_chrome_does_not_own(self):
        ok, killed, cdp = self._run(True, "graceful", port=9661)  # 9661 belongs to account_10's Chrome (pid 610)
        self.assertTrue(ok)
        cdp.assert_not_called()
        self.assertEqual(killed[0], ["taskkill", "/PID", "612", "/T"])

    def test_graceful_taskkill_when_devtools_is_not_answering(self):
        ok, killed, _ = self._run(False, "graceful")
        self.assertTrue(ok)
        self.assertEqual(killed[0], ["taskkill", "/PID", "612", "/T"])
        self.assertNotIn(["taskkill", "/PID", "612", "/T", "/F"], killed)

    def test_force_only_as_last_resort(self):
        ok, killed, _ = self._run(False, "force")
        self.assertTrue(ok)
        self.assertEqual(killed[:2], [["taskkill", "/PID", "612", "/T"], ["taskkill", "/PID", "612", "/T", "/F"]])

    def test_reports_false_when_chrome_survives(self):
        ok, killed, _ = self._run(False, "never")
        self.assertFalse(ok)
        self.assertNotIn(["taskkill", "/PID", "500", "/T", "/F"], killed)  # chromedriver left alone while Chrome runs

    def test_macos_path_is_unchanged(self):
        with MAC, mock.patch.object(chrome_session, "_ps", side_effect=lambda pid, f: "1" if f == "ppid" else ""), \
                mock.patch.object(chrome_session.os, "kill") as kill, \
                mock.patch.object(chrome_session, "_running", return_value=False), \
                mock.patch.object(chrome_session, "close_via_devtools", side_effect=AssertionError("mac uses SIGTERM")):
            self.assertTrue(chrome_session.close_profile_window(77, port=9651))
        kill.assert_called_once_with(77, chrome_session.signal.SIGTERM)


class PortAndDisplayTests(unittest.TestCase):
    def test_port_free_sees_a_listening_program(self):
        srv = socket.socket()
        srv.bind(("127.0.0.1", 0))
        srv.listen(1)
        port = srv.getsockname()[1]
        try:
            for patch in (MAC, WIN):
                with patch:
                    self.assertFalse(chrome_session.port_free(port))
        finally:
            srv.close()
        with MAC:
            self.assertTrue(chrome_session.port_free(port))

    def test_windows_never_sets_reuseaddr(self):
        # on Windows SO_REUSEADDR would let the check bind a port another program is using
        fake = mock.MagicMock()
        with WIN, mock.patch.object(chrome_session.socket, "socket", return_value=fake):
            self.assertTrue(chrome_session.port_free(9651))
        fake.setsockopt.assert_not_called()
        fake.bind.side_effect = PermissionError(10013, "access forbidden (excludedportrange)")
        with WIN, mock.patch.object(chrome_session.socket, "socket", return_value=fake):
            self.assertFalse(chrome_session.port_free(9651))

    def test_display_count_windows_and_linux(self):
        import ctypes
        user32 = mock.Mock()
        user32.GetSystemMetrics.return_value = 2
        with mock.patch.object(ctypes, "windll", SimpleNamespace(user32=user32), create=True), \
                mock.patch.object(chrome_session.subprocess, "run", side_effect=AssertionError("no system_profiler")):
            self.assertEqual(chrome_session._count_displays("Windows"), 2)
            self.assertEqual(chrome_session._count_displays("Linux"), 1)
        user32.GetSystemMetrics.assert_called_once_with(80)
        with mock.patch.object(chrome_session.subprocess, "run",
                               return_value=SimpleNamespace(stdout="Resolution: a\nResolution: b")):
            self.assertEqual(chrome_session._count_displays("Darwin"), 2)


class ChromeCommandLineTests(unittest.TestCase):
    def test_user_agent_names_the_real_os(self):
        self.assertIn("(Windows NT 10.0; Win64; x64)", chrome_session.desktop_user_agent("158.0.0.0", "Windows"))
        mac = chrome_session.desktop_user_agent("158.0.0.0", "Darwin")
        self.assertEqual(mac, "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) "
                              "Chrome/158.0.0.0 Safari/537.36")  # byte-identical to the string used before
        self.assertIn("(X11; Linux x86_64)", chrome_session.desktop_user_agent("1", "Linux"))

    def test_profile_key_flags_are_the_same_on_windows(self):
        # chromedriver adds both on every desktop OS; a plain launch must open a profile the same way everywhere
        with WIN, mock.patch.object(chrome_session, "CHROME_BINARY", r"C:\Program Files\Google\Chrome\Application\chrome.exe"):
            cmd = chrome_session.launch_profile_cmd(PROFILE1, 9651, headless=True)
        self.assertEqual(cmd[0], r"C:\Program Files\Google\Chrome\Application\chrome.exe")
        self.assertIn(f"--user-data-dir={PROFILE1}", cmd)
        for flag in chrome_session.PROFILE_KEY_FLAGS:
            self.assertIn(flag, cmd)

    def test_registry_chrome_is_a_windows_candidate(self):
        env = {"PROGRAMFILES": r"C:\Program Files", "LOCALAPPDATA": r"C:\Users\a\AppData\Local"}
        custom = r"D:\Apps\Chrome\chrome.exe"
        cands = chrome_session.chrome_candidates("Windows", env, registry=lambda: [custom])
        self.assertEqual(cands[0], r"C:\Program Files\Google\Chrome\Application\chrome.exe")
        self.assertEqual(cands[-1], custom)
        found = chrome_session.find_chrome_binary("Windows", env, exists=lambda c: c == custom,
                                              registry=lambda: [custom])
        self.assertEqual(found, custom)
        broken = chrome_session.chrome_candidates("Windows", env, registry=mock.Mock(side_effect=OSError()))
        self.assertNotIn(custom, broken)
        self.assertEqual(chrome_session._win_registry_chrome() if sys.platform != "win32" else [], [])

    def test_chromedriver_binary_pinned_only_when_the_file_exists(self):
        tmp = Path(tempfile.mkdtemp(prefix="salefox_chrome_"))
        self.addCleanup(shutil.rmtree, tmp, True)
        exe = tmp / "chrome.exe"
        with mock.patch.object(chrome_session, "CHROME_BINARY", str(exe)):
            self.assertIsNone(chrome_session.launch_options_binary())
            exe.write_text("", encoding="utf-8")
            self.assertEqual(chrome_session.launch_options_binary(), str(exe))


class LaunchBrowserWindowsTests(unittest.TestCase):
    """unified_automation.launch_browser as on Windows: no Chrome starts (webdriver.Chrome is a mock)."""

    def setUp(self):
        import unified_automation as ua
        self.ua = ua
        self.root = Path(tempfile.mkdtemp(prefix="salefox_profiles_"))
        self.addCleanup(shutil.rmtree, self.root, True)
        env = mock.patch.dict(os.environ, {"AUTOMATION_PROFILE_ROOT": str(self.root),
                                           "AUTOMATION_BROWSER_MODE": "background",
                                           "AUTOMATION_WINDOW_POSITION": ""})
        env.start()
        self.addCleanup(env.stop)
        self.engine = ua.AutomationEngine("Amazon", "https://www.amazon.in/", "amazon_profiles")
        self.engine.start_screen_capture = mock.Mock()
        self.engine.ensure_usable_window = mock.Mock()

    def _launch(self, **patches):
        driver = mock.MagicMock()
        driver.window_handles = ["w1"]
        defaults = dict(devtools_alive=False, port_free=True, profile_owner_pid=None,
                        launch_options_binary=r"C:\Program Files\Google\Chrome\Application\chrome.exe")
        defaults.update(patches)
        ctx = [mock.patch.object(chrome_session, k, return_value=v) for k, v in defaults.items()]
        ctx += [WIN, mock.patch.object(chrome_session, "harden_driver", return_value={"command_timeout": 60}),
                mock.patch.object(self.ua.review_guard, "install"),
                mock.patch.object(self.ua.webdriver, "Chrome", return_value=driver)]
        for c in ctx:
            c.start()
        try:
            self.engine.launch_browser(1, "data:,")
            return self.ua.webdriver.Chrome.call_args
        finally:
            for c in reversed(ctx):
                c.stop()

    def test_windows_headless_launch_options(self):
        call = self._launch()
        opts = call.kwargs["options"]
        self.assertEqual(opts.binary_location, r"C:\Program Files\Google\Chrome\Application\chrome.exe")
        ua_args = [a for a in opts.arguments if a.startswith("--user-agent=")]
        self.assertEqual(len(ua_args), 1)
        self.assertIn("Windows NT 10.0; Win64; x64", ua_args[0])
        self.assertNotIn("Macintosh", ua_args[0])
        profile = (self.root / "amazon" / "account_1").resolve()
        self.assertIn(f"--user-data-dir={profile}", opts.arguments)
        self.assertIn(f"--remote-debugging-port={chrome_session.debug_port('amazon', 1)}", opts.arguments)

    def test_no_binary_pin_when_chrome_is_not_at_a_known_place(self):
        opts = self._launch(launch_options_binary=None).kwargs["options"]
        self.assertFalse(opts.binary_location)

    def test_port_held_by_another_program_gets_a_different_port_and_no_attach(self):
        # 28 Dec 2026 (step-15 fix): never attach to / stop for a port another program holds: our own new window
        # starts on a free port instead
        with mock.patch.object(chrome_session, "free_port", return_value=55123):
            call = self._launch(port_free=False, profile_owner_pid=None)
        opts = call.kwargs["options"]
        self.assertFalse(opts.debugger_address)
        self.assertIn("--remote-debugging-port=55123", opts.arguments)
        self.assertNotIn(f"--remote-debugging-port={chrome_session.debug_port('amazon', 1)}", opts.arguments)

    def test_port_held_by_this_profiles_own_chrome_is_re_attached(self):
        port = chrome_session.debug_port("amazon", 1)
        profile = (self.root / "amazon" / "account_1").resolve()
        cmd = f'"C:\\chrome.exe" "--user-data-dir={profile}" --remote-debugging-port={port}'
        with mock.patch.object(chrome_session, "process_cmdline", return_value=cmd), \
                mock.patch.object(chrome_session, "has_pages", return_value=True):
            call = self._launch(port_free=False, profile_owner_pid=612, devtools_alive=True)
        self.assertEqual(call.kwargs["options"].debugger_address, f"127.0.0.1:{port}")

    def test_visible_window_closes_the_background_copy_through_its_port(self):
        self.engine.show_browser = True
        own = iter([chrome_session.debug_port("amazon", 1)] + [None] * 5)  # the headless copy, then it is gone
        with mock.patch.object(chrome_session, "close_profile_window", return_value=True) as close, \
                mock.patch.object(chrome_session, "own_devtools_port", side_effect=lambda p: next(own)), \
                mock.patch.object(chrome_session, "profile_owner_pid", return_value=612), \
                mock.patch.object(chrome_session, "port_free", return_value=True), \
                mock.patch.object(chrome_session, "launch_options_binary", return_value=None), \
                mock.patch.object(chrome_session, "harden_driver", return_value={"command_timeout": 60}), \
                mock.patch.object(self.ua.review_guard, "install"), mock.patch.object(self.ua.time, "sleep"), \
                mock.patch.object(self.ua.webdriver, "Chrome", return_value=mock.MagicMock(window_handles=["w"])), WIN:
            self.engine.launch_browser(1, "data:,")
        close.assert_called_once_with(612, port=chrome_session.debug_port("amazon", 1))


class DetachedLaunchTests(unittest.TestCase):
    def test_mailbox_chrome_is_detached_on_windows(self):
        import otp_mailbox
        with WIN, mock.patch.object(otp_mailbox, "open_port", return_value=None), \
                mock.patch.object(otp_mailbox, "launch_port", return_value=19900), \
                mock.patch.object(chrome_session, "owns_port", return_value=True), \
                mock.patch.object(otp_mailbox, "_chrome_binary", return_value=r"C:\chrome.exe"), \
                mock.patch.object(otp_mailbox.time, "sleep"), \
                mock.patch.object(otp_mailbox.subprocess, "Popen") as popen, \
                mock.patch.object(otp_mailbox.urllib.request, "urlopen", side_effect=OSError("no chrome")), \
                mock.patch.object(otp_mailbox, "_attach_port", return_value=mock.MagicMock(window_handles=["w"])):
            otp_mailbox._driver("someone@rediffmail.com")
        self.assertIn("--remote-debugging-port=19900", popen.call_args.args[0])
        kwargs = popen.call_args.kwargs
        self.assertNotIn("start_new_session", kwargs)
        self.assertEqual(kwargs["creationflags"], oscompat.DETACHED_PROCESS | oscompat.CREATE_NEW_PROCESS_GROUP)
        cmd = popen.call_args.args[0]
        self.assertFalse(any(f in cmd for f in chrome_session.PROFILE_KEY_FLAGS))  # mailbox stays plain Chrome

    def test_reliance_search_chrome_is_detached_with_a_windows_user_agent(self):
        sys.path.insert(0, str(HERE / "scrapers/brand_scrapers/reliance"))
        import reliance_scraper as rs
        home = Path(tempfile.mkdtemp(prefix="salefox_home_"))
        self.addCleanup(shutil.rmtree, home, True)
        (home / "chrome-profiles" / "reliance-digital" / "account_1").mkdir(parents=True)
        env = {k: v for k, v in os.environ.items() if k not in ("AUTOMATION_PROFILE_ROOT", "SCALEFOX_DATA_DIR")}
        with WIN, mock.patch.dict(os.environ, {**env, "SALEFOX_DATA_DIR": str(home)}, clear=True), \
                mock.patch.object(chrome_session, "devtools_alive", return_value=False), \
                mock.patch.object(chrome_session, "profile_owner_pid", return_value=None), \
                mock.patch("subprocess.Popen") as popen, mock.patch.object(rs.time, "sleep"), \
                mock.patch("selenium.webdriver.Chrome", side_effect=RuntimeError("no browser in tests")):
            self.assertEqual(rs.RelianceScraper().scrape_via_checkout_browser("vivo"), [])
        kwargs = popen.call_args.kwargs
        self.assertEqual(kwargs["creationflags"], oscompat.DETACHED_PROCESS | oscompat.CREATE_NEW_PROCESS_GROUP)
        ua_arg = [a for a in popen.call_args.args[0] if a.startswith("--user-agent=")][0]
        self.assertIn("Windows NT 10.0", ua_arg)


class DashboardMimeTypeTests(unittest.TestCase):
    """Windows audit P0-3: a registry .js -> text/plain must not blank the dashboard (module scripts need JS types)."""

    def test_registry_text_plain_is_overridden_for_the_dashboard_assets(self):
        import mimetypes
        import app as appmod
        dist = Path(tempfile.mkdtemp(prefix="salefox_dist_"))
        self.addCleanup(shutil.rmtree, dist, True)
        (dist / "assets").mkdir()
        (dist / "index.html").write_text('<script type="module" src="/assets/index.js"></script>', encoding="utf-8")
        for name in ("index.js", "chunk.mjs", "index.css", "logo.svg", "manifest.json"):
            (dist / "assets" / name).write_text("x", encoding="utf-8")
        # what a bad registry gives (mimetypes.init reads HKCR on Windows); register_web_mimetypes runs at import
        for ext in appmod.WEB_MIME_TYPES:
            mimetypes.add_type("text/plain", ext)
        self.addCleanup(appmod.register_web_mimetypes)
        appmod.register_web_mimetypes()
        client = tests_support.use_authed_client(appmod.app).test_client()
        want = {"index.js": "text/javascript", "chunk.mjs": "text/javascript", "index.css": "text/css",
                "logo.svg": "image/svg+xml", "manifest.json": "application/json"}
        with mock.patch.object(appmod, "DIST_DIR", dist):
            for name, mime in want.items():
                with self.subTest(name=name):
                    resp = client.get(f"/assets/{name}")
                    self.assertEqual(resp.status_code, 200)
                    self.assertEqual(resp.mimetype, mime)
                    resp.close()


class NoConsoleWindowTests(unittest.TestCase):
    def test_product_details_curl_has_no_console_window_on_windows(self):
        import product_details
        fake_amazon = SimpleNamespace(ensure_amazon_cookies=lambda: None, CURL_BIN="curl.exe",
                                      COOKIE_FILE=Path(tempfile.gettempdir()) / "x.txt")
        with WIN, mock.patch.dict(sys.modules, {"amazon_scraper": fake_amazon}), \
                mock.patch.object(product_details.subprocess, "check_output", return_value=b"<html>") as co:
            self.assertEqual(product_details._fetch_amazon("https://www.amazon.in/dp/X"), "<html>")
        self.assertEqual(co.call_args.kwargs.get("creationflags"), oscompat.CREATE_NO_WINDOW)

    def test_amazon_scraper_curl_calls_pass_the_no_window_flags(self):
        sys.path.insert(0, str(HERE / "scrapers/brand_scrapers/amazon"))
        import amazon_scraper as amz
        tmp = Path(tempfile.mkdtemp(prefix="salefox_cookies_"))
        self.addCleanup(shutil.rmtree, tmp, True)
        flags = {"creationflags": oscompat.CREATE_NO_WINDOW}
        with mock.patch.object(amz, "_NO_WINDOW", flags), mock.patch.object(amz, "COOKIE_FILE", tmp / "c.txt"), \
                mock.patch.object(amz.subprocess, "call", return_value=0) as call:
            amz.ensure_amazon_cookies()
        self.assertEqual(call.call_args.kwargs.get("creationflags"), oscompat.CREATE_NO_WINDOW)
        if sys.platform != "win32":
            self.assertEqual(amz._NO_WINDOW, {})  # macOS / Linux: subprocess called exactly as before


if __name__ == "__main__":
    unittest.main()
