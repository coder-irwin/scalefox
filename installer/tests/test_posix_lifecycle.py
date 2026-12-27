"""macOS / Linux regression guards for the Windows lifecycle changes (REGRESSION_AUDIT_E, 28 Dec).

(a) a FOREIGN python in run/app.pid is never signalled (real processes); (b) terminate_pid on POSIX = SIGTERM then
SIGKILL to that pid only (no taskkill, no creationflags, no killpg); (c) the port check is connect-based (TIME_WAIT /
a bound-but-not-listening socket never counts as busy) and shared; (d) install-root matching is exact on POSIX and
case-insensitive on Windows; Windows-only commands never run on POSIX.
"""
from __future__ import annotations

import os
import socket
import subprocess
import sys
import time
import unittest
from unittest import mock

import support as S
import install as I
import launcher as L

POSIX = os.name != "nt"


@unittest.skipUnless(POSIX, "POSIX behaviour")
class ForeignPythonInAppPidTests(unittest.TestCase):
    def setUp(self):
        self.root = S.make_tmp("posixpid-")
        self.addCleanup(S.cleanup_tmp, self.root)
        self.home, self.data = self.root / "Scalefox", self.root / "ScalefoxData"
        (self.data / "run").mkdir(parents=True)
        self.procs = []

    def tearDown(self):
        for p in self.procs:
            if p.poll() is None:
                p.kill()
                p.wait(10)

    def spawn(self, *cmd):
        p = subprocess.Popen(list(cmd), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL)
        self.procs.append(p)
        time.sleep(0.3)
        return p

    def test_foreign_python_and_foreign_app_py_survive_stop_and_stale_cleanup(self):
        other = self.root / "elsewhere"
        other.mkdir()
        (other / "app.py").write_text("import time\ntime.sleep(60)\n")
        cases = [self.spawn(sys.executable, "-c", "import time; time.sleep(60)"),   # recycled PID: plain python
                 self.spawn(sys.executable, str(other / "app.py"))]                 # python app.py, other folder
        for proc in cases:
            (self.data / "run" / "app.pid").write_text(str(proc.pid))
            self.assertTrue(L.stop_running(self.data, timeout=2, port=S.free_port(7650), install_root=self.home))
            with mock.patch.dict(os.environ, {"SCALEFOX_KEEP_AWAKE": "0"}):
                L.Supervisor(self.home, self.data, S.free_port(7650)).kill_stale_app()
            time.sleep(0.3)
            self.assertIsNone(proc.poll(), f"foreign process was signalled: {L.process_cmdline(proc.pid)}")

    def test_our_app_is_stopped(self):
        app_dir = self.home / "releases" / "v1.0.0" / "sale-fox-backend-main"
        app_dir.mkdir(parents=True)
        (app_dir / "app.py").write_text("import time\ntime.sleep(60)\n")
        proc = self.spawn(sys.executable, str(app_dir / "app.py"))
        self.assertTrue(L.is_app_cmdline(L.process_cmdline(proc.pid), self.home))
        (self.data / "run" / "app.pid").write_text(str(proc.pid))
        self.assertTrue(L.stop_running(self.data, timeout=2, install_root=self.home))
        proc.wait(20)  # SIGTERM (graceful) stopped it; never needed SIGKILL within the grace period
        self.assertIsNotNone(proc.returncode)


# Runs on every OS: the POSIX branch is forced and `signal` is faked too (Windows has no SIGKILL: CI run 52169835216
# raised AttributeError inside terminate_pid when only the platform was patched).
FAKE_SIGNAL = mock.Mock(SIGTERM=15, SIGKILL=9)


class PosixTerminateTests(unittest.TestCase):
    def test_sigterm_then_sigkill_on_that_pid_only(self):
        alive = iter([True] * 3 + [False] * 5)  # ignores SIGTERM for the whole grace period, gone after SIGKILL
        with mock.patch.object(L, "system_name", return_value="Darwin"), \
                mock.patch.object(L, "signal", FAKE_SIGNAL), \
                mock.patch.object(L, "pid_alive", side_effect=lambda pid: next(alive)), \
                mock.patch.object(L.os, "kill", create=True) as kill, \
                mock.patch.object(L.os, "killpg", create=True) as killpg, \
                mock.patch.object(L.subprocess, "run") as run, mock.patch.object(L.time, "sleep"), \
                mock.patch.object(L.time, "monotonic", side_effect=[float(i) for i in range(400)]):
            self.assertTrue(L.terminate_pid(4321, grace=3))
        self.assertEqual(kill.call_args_list, [mock.call(4321, 15), mock.call(4321, 9)])  # SIGTERM, then SIGKILL
        killpg.assert_not_called()
        run.assert_not_called()  # no taskkill, no creationflags on POSIX

    def test_graceful_exit_needs_no_sigkill(self):
        alive = iter([True, False])
        with mock.patch.object(L, "system_name", return_value="Darwin"), \
                mock.patch.object(L, "signal", FAKE_SIGNAL), \
                mock.patch.object(L, "pid_alive", side_effect=lambda pid: next(alive)), \
                mock.patch.object(L.os, "kill", create=True) as kill, mock.patch.object(L.time, "sleep"):
            self.assertTrue(L.terminate_pid(4321, grace=3))
        self.assertEqual(kill.call_args_list, [mock.call(4321, 15)])  # SIGTERM only


class PortCheckIsConnectBasedTests(unittest.TestCase):
    def test_bound_but_not_listening_is_free_listening_is_busy(self):
        port = S.free_port(7660)
        with socket.socket() as s:
            s.bind(("127.0.0.1", port))  # bound, like a socket in TIME_WAIT: a bind-based check would say busy
            self.assertFalse(L.port_in_use(port))
            self.assertTrue(L.wait_port_free(port, 0.5))
            s.listen(8)
            self.assertTrue(L.port_in_use(port))
            self.assertFalse(L.wait_port_free(port, 0.6))
            inst = I.Installer(I.build_parser().parse_args([]), system="Darwin")
            self.assertTrue(inst.port_busy(port))  # the installer uses the same function
        self.assertFalse(L.port_in_use(port))

    def test_installer_has_no_second_port_check(self):
        with mock.patch.object(L, "port_in_use", return_value=True) as shared:
            inst = I.Installer(I.build_parser().parse_args([]), system="Darwin")
            self.assertTrue(inst.port_busy(7661))
        shared.assert_called_once_with(7661)


class InstallRootMatchingTests(unittest.TestCase):
    def test_exact_on_posix_case_insensitive_on_windows(self):
        mac = "/Users/asha/Scalefox/venv-v1/bin/python /Users/asha/Scalefox/releases/v1/sale-fox-backend-main/app.py"
        self.assertTrue(L.is_app_cmdline(mac, "/Users/asha/Scalefox", system="Darwin"))
        self.assertFalse(L.is_app_cmdline(mac, "/Users/asha/scalefox", system="Darwin"))   # another folder on POSIX
        self.assertFalse(L.is_app_cmdline(mac, "/Users/asha/Scale", system="Darwin"))      # prefix is not inside
        win = r'"C:\Users\Asha\AppData\Local\Scalefox\venv-v1\Scripts\python.exe" "C:\USERS\ASHA\APPDATA\LOCAL\SCALEFOX\releases\v1\app.py"'
        self.assertTrue(L.is_app_cmdline(win, r"c:\users\asha\appdata\local\scalefox", system="Windows"))
        self.assertTrue(L.is_app_cmdline(win, "C:/Users/Asha/AppData/Local/Scalefox/", system="Windows"))
        self.assertFalse(L.is_app_cmdline(win, r"C:\Users\Asha\AppData\Local\Scalefox2", system="Windows"))


@unittest.skipUnless(POSIX, "POSIX behaviour")
class WindowsCommandsNeverRunOnPosixTests(unittest.TestCase):
    def test_no_netstat_taskkill_or_creationflags_on_posix(self):
        root = S.make_tmp("posixcmd-")
        self.addCleanup(S.cleanup_tmp, root)
        data = root / "data"
        (data / "run").mkdir(parents=True)
        port = S.free_port(7670)
        real_run = subprocess.run
        seen = []

        def spy(cmd, *a, **kw):
            seen.append((list(cmd), kw.get("creationflags")))
            return real_run(cmd, *a, **kw)

        with socket.socket() as s:
            s.bind(("127.0.0.1", port))
            s.listen(8)  # a port owner exists: the Windows-only owner lookup must still not run
            with mock.patch.object(L.subprocess, "run", side_effect=spy), \
                    mock.patch.dict(os.environ, {"SCALEFOX_KEEP_AWAKE": "0"}):
                self.assertEqual(L.listening_pids(port), [])
                L.Supervisor(root / "Scalefox", data, port).kill_stale_app()
                self.assertTrue(L.stop_running(data, timeout=1, port=port, install_root=root / "Scalefox"))
                self.assertEqual(L.stop_our_app_on_port(port, root / "Scalefox"), [])
        for cmd, flags in seen:
            self.assertNotIn(cmd[0], ("netstat", "taskkill", "tasklist", "schtasks", "powershell"), cmd)
            self.assertIsNone(flags, cmd)


if __name__ == "__main__":
    unittest.main()
