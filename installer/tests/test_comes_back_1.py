"""Scalefox comes back after every restart (1 Jan 2027, client's Windows laptop on v1.0.10: at the sign-in after a
shutdown Smart App Control blocked Scalefox's Python for ~40 s, the task tried once, localhost:5077 stayed down).

* the task retries every 5 minutes while signed in (install.py windows_task_xml, checked in test_platform_units);
* that retry never starts Scalefox while an update / repair has it stopped (run/launcher.hold), and a hold left by
  an updater / installer that died is ignored, so a crashed update never keeps Scalefox down;
* a missing task is registered again from scalefox-task.xml by the next launcher;
* real Windows accepts the new task definition (windows-latest only; a throwaway task name).
Fakes run on any OS."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

import support as S  # noqa: F401  (sys.path like the other installer tests)
import install as I
import launcher as L

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "updater"))
import update as U  # noqa: E402


def _done(rc=0, out="", err=""):
    return subprocess.CompletedProcess([], rc, out, err)


class Hold(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.data = Path(self.tmp.name) / "data"
        self.home = Path(self.tmp.name) / "home"
        self.home.mkdir()

    def tearDown(self):
        self.tmp.cleanup()

    def test_updater_and_launcher_share_the_file(self):
        with mock.patch.object(U.os, "getpid", return_value=4242):
            U.write_hold(self.data)
        hold = L.active_hold(self.data, self.home, alive=lambda pid: pid == 4242)
        self.assertEqual((hold["pid"], hold["by"]), (4242, "update"))
        U.clear_hold(self.data)
        self.assertIsNone(L.active_hold(self.data, self.home, alive=lambda pid: True))

    def test_dead_writer_or_old_hold_is_ignored(self):
        L.write_hold(self.data, "install", pid=4242)
        self.assertIsNone(L.active_hold(self.data, self.home, alive=lambda pid: False))  # installer died
        self.assertIsNone(L.active_hold(self.data, self.home, now=time.time() + L.HOLD_MAX_AGE + 5,
                                        alive=lambda pid: True))  # pid reused long after
        (L.run_dir(self.data) / L.HOLD_FILE).write_text("not json", encoding="utf-8")
        self.assertIsNone(L.active_hold(self.data, self.home, alive=lambda pid: True))

    def test_update_hold_counts_while_update_lock_is_held(self):
        L.write_hold(self.data, "update", pid=4242)  # the updater that wrote it handed over to the next stage
        with mock.patch.object(L, "update_lock_free", return_value=False):
            self.assertIsNotNone(L.active_hold(self.data, self.home, alive=lambda pid: False))
        with mock.patch.object(L, "update_lock_free", return_value=True):
            self.assertIsNone(L.active_hold(self.data, self.home, alive=lambda pid: False))

    def test_launcher_exits_while_held_and_starts_nothing(self):
        free = mock.MagicMock()
        free.try_acquire.return_value = True
        with mock.patch.object(L, "InstanceLock", return_value=free), \
                mock.patch.object(L, "active_hold", return_value={"pid": 7, "by": "update"}), \
                mock.patch.object(L, "Supervisor") as sup, mock.patch.object(L, "setup_logging"):
            rc = L.main(["--wait-lock", "--home", str(self.home), "--data-dir", str(self.data)])
        self.assertEqual(rc, 0)
        sup.assert_not_called()
        free.release.assert_called_once()

    def test_task_restarter_holds_from_stop_until_its_own_start(self):
        lay = U.Layout(self.home, self.data, 5199, windows=True)
        seen = []

        def runner(cmd, timeout=0, **_kw):
            seen.append((cmd[:2] if cmd[0] == "schtasks" else ["launcher"], (L.run_dir(self.data) / L.HOLD_FILE).exists()))
            return _done()
        r = U.TaskSchedulerRestarter(runner=runner, layout=lay)
        with mock.patch.object(U, "stop_leftover_app", return_value=True):
            r.stop(5199)
            self.assertTrue((L.run_dir(self.data) / L.HOLD_FILE).exists())
            r.start()
        self.assertEqual(seen[-1], (["schtasks", "/Run"], False))  # cleared before its own start
        self.assertIn((["schtasks", "/End"], True), seen)

    def test_installer_holds_during_a_repair(self):
        inst = mock.MagicMock(is_win=True, dry_system=False, data_root=self.data)
        with mock.patch.object(I.Installer, "_scalefox_running", return_value=False), \
                mock.patch.object(I.L, "stop_running", return_value=True):
            inst.system = "Windows"
            inst._windows_task_matches_install.return_value = False
            inst._scalefox_running.return_value = False
            I.Installer.stop_everything(inst, remove_autostart=False)
        self.assertTrue((L.run_dir(self.data) / L.HOLD_FILE).exists())
        inst.port.return_value = 5199
        inst.autostart_started = True
        inst.args.timeout = 0
        with self.assertRaises(I.InstallError):
            I.Installer.start_app(inst)  # no app in this test: it only has to clear the hold first
        self.assertFalse((L.run_dir(self.data) / L.HOLD_FILE).exists())


class MissingTask(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.calls = []

    def tearDown(self):
        self.tmp.cleanup()

    def state(self, autostart="schtasks"):
        (self.root / "install-state.json").write_text(json.dumps({"autostart": autostart}), encoding="utf-8")
        (self.root / "scalefox-task.xml").write_text("<Task/>", encoding="utf-16")

    def run_(self, exists, create_rc=0):
        def run(cmd):
            self.calls.append(cmd)
            return _done(0 if (cmd[1] == "/Query" and exists) else (1 if cmd[1] == "/Query" else create_rc))
        return run

    def test_missing_task_is_registered_again(self):
        self.state()
        note = L.ensure_task(self.root, system="Windows", runner=self.run_(exists=False))
        self.assertEqual(self.calls[-1], ["schtasks", "/Create", "/TN", "Scalefox", "/XML",
                                          str(self.root / "scalefox-task.xml"), "/F"])
        self.assertIn("registered it again", note)

    def test_present_task_is_left_alone(self):
        self.state()
        self.assertIsNone(L.ensure_task(self.root, system="Windows", runner=self.run_(exists=True)))
        self.assertEqual([c[1] for c in self.calls], ["/Query"])

    def test_no_autostart_install_other_system_and_errors(self):
        self.state(autostart=None)
        self.assertIsNone(L.ensure_task(self.root, system="Windows", runner=self.run_(exists=False)))
        self.state()
        self.assertIsNone(L.ensure_task(self.root, system="Darwin", runner=self.run_(exists=False)))
        self.assertEqual(self.calls, [])

        def boom(cmd):
            raise OSError("no schtasks")
        self.assertIn("could not check", L.ensure_task(self.root, system="Windows", runner=boom))


@unittest.skipUnless(os.name == "nt", "real Windows Task Scheduler")
class RealTaskScheduler(unittest.TestCase):
    NAME = "ScalefoxCITestRetry"

    def test_windows_accepts_the_retrying_definition(self):
        with tempfile.TemporaryDirectory() as tmp:
            xml = Path(tmp) / "task.xml"
            text = I.windows_task_xml(sys.executable, str(Path(tmp) / "launcher.py"), tmp, I.windows_user(),
                                      data_root=tmp)
            xml.write_text(text.replace(r"<URI>\Scalefox</URI>", rf"<URI>\{self.NAME}</URI>"), encoding="utf-16")
            try:
                made = subprocess.run(["schtasks", "/Create", "/TN", self.NAME, "/XML", str(xml), "/F"],
                                      capture_output=True, text=True, timeout=60)
                self.assertEqual(made.returncode, 0, made.stdout + made.stderr)
                got = subprocess.run(["schtasks", "/Query", "/TN", self.NAME, "/XML"], capture_output=True,
                                     text=True, timeout=60)
                self.assertIn("<Interval>PT5M</Interval>", got.stdout)
                self.assertIn("IgnoreNew", got.stdout)
            finally:
                subprocess.run(["schtasks", "/Delete", "/TN", self.NAME, "/F"], capture_output=True, timeout=60)


if __name__ == "__main__":
    unittest.main()
