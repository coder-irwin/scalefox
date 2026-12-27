"""Linux updater restarts (28 Dec 2026, H17): the systemd --user unit scalefox.service is restarted through
SystemdRestarter (systemctl stop -> launcher.py --stop check -> reset-failed + start, direct-start fallback), and
default_restarter picks it only when the unit is installed AND enabled.

Runs on every OS: system="Linux" is passed explicitly and systemctl is always a fake (no real systemctl call, no unit
is ever loaded). SystemdRealLauncherTests drive the REAL installer/launcher.py through a fake systemctl that behaves
like the unit (start = launcher --wait-lock in its own session, stop = SIGTERM to the main PID only, KillMode=process),
on POSIX hosts."""
from __future__ import annotations

import contextlib
import importlib.util
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
from helpers import (IS_WIN, REPO_DIR, TMP_ROOT, UPDATER_DIR, UpdaterTestCase, load_launcher,  # noqa: E402,F401
                     make_venv_python, pid_alive, setUpModule, snapshot, tearDownModule, update)


def _tmp(prefix: str) -> Path:
    TMP_ROOT.mkdir(parents=True, exist_ok=True)
    return Path(tempfile.mkdtemp(prefix=prefix, dir=str(TMP_ROOT)))


def _layout(root: Path) -> "update.Layout":
    lay = update.Layout(root / "Scalefox", root / "ScalefoxData", 7691, windows=False)
    (lay.home / "launcher-venv" / "bin").mkdir(parents=True, exist_ok=True)
    (lay.home / "launcher-venv" / "bin" / "python").write_text("")
    (lay.home / "launcher.py").write_text("# launcher")
    lay.data.mkdir(parents=True, exist_ok=True)
    return lay


class Recorder:
    """Fake runner: systemctl answers from `rc` (by verb), launcher.py --stop answers `stop_rc`."""

    def __init__(self, rc=None, stop_rc=0):
        self.rc, self.stop_rc, self.calls, self.envs = dict(rc or {}), stop_rc, [], []

    def __call__(self, cmd, timeout=0, **kw):
        cmd = [str(c) for c in cmd]
        self.calls.append(cmd)
        self.envs.append(kw.get("env"))
        if cmd[0] == "systemctl":
            return subprocess.CompletedProcess(cmd, self.rc.get(cmd[2], 0), "", f"{cmd[2]}: Failed to connect to bus")
        if cmd[-1] == "--stop":
            return subprocess.CompletedProcess(cmd, self.stop_rc, "Scalefox may still be running" if self.stop_rc
                                               else "Scalefox stopped.", "")
        return subprocess.CompletedProcess(cmd, 0, "", "")  # e.g. schtasks /Query for a Windows layout


class SystemdRestarterTests(unittest.TestCase):
    def setUp(self):
        self.root = _tmp("systemd-")
        self.addCleanup(shutil.rmtree, str(self.root), True)
        self.lay = _layout(self.root)
        self.logs, self.pops = [], []

    def restarter(self, runner, layout=True):
        return update.SystemdRestarter(runner=runner, layout=self.lay if layout else None,
                                       popen=lambda cmd, **kw: self.pops.append((cmd, kw)),
                                       log=lambda m, level="INFO": self.logs.append((level, m)))

    def test_describe_and_unit_name(self):
        self.assertEqual(update.SYSTEMD_UNIT, "scalefox.service")
        self.assertEqual(self.restarter(Recorder()).describe(), "systemd user unit scalefox.service")

    def test_stop_is_systemctl_then_a_verified_launcher_stop(self):
        rec = Recorder()
        self.restarter(rec).stop(7691)
        self.assertEqual(rec.calls[0], ["systemctl", "--user", "stop", "scalefox.service"])
        self.assertEqual(rec.calls[1], [str(self.lay.home / "launcher-venv" / "bin" / "python"),
                                        str(self.lay.home / "launcher.py"), "--stop"])
        self.assertEqual(len(rec.calls), 2)
        self.assertNotIn("netstat", json.dumps(rec.calls))  # Windows-only commands never run on Linux
        self.assertEqual(self.pops, [])

    def test_stop_failure_still_stops_the_launcher_directly(self):
        rec = Recorder(rc={"stop": 1})
        self.restarter(rec).stop(7691)
        self.assertEqual(rec.calls[1][-1], "--stop")
        self.assertTrue(any(level == "WARNING" and "stopping the launcher directly" in m for level, m in self.logs))

    def test_something_still_running_is_an_error(self):
        with self.assertRaises(update.UpdateError) as cm:
            self.restarter(Recorder(stop_rc=1)).stop(7691)
        self.assertEqual(cm.exception.step, "restart")
        self.assertIn("still running", cm.exception.reason)
        with self.assertRaises(update.UpdateError):
            self.restarter(Recorder(rc={"stop": 5}), layout=False).stop(7691)
        self.restarter(Recorder(), layout=False).stop(7691)  # systemctl ok, no layout: nothing else to check

    def test_start_resets_then_starts(self):
        rec = Recorder()
        self.restarter(rec).start()
        self.assertEqual(rec.calls, [["systemctl", "--user", "reset-failed", "scalefox.service"],
                                     ["systemctl", "--user", "start", "scalefox.service"]])
        self.assertEqual(self.pops, [])

    def test_start_failure_starts_the_launcher_directly(self):
        rec = Recorder(rc={"start": 1})
        with mock.patch.dict(os.environ, {"SCALEFOX_SERVICE": "systemd"}):
            self.restarter(rec).start()
        (cmd, kw), = self.pops
        self.assertEqual(cmd, [str(self.lay.home / "launcher-venv" / "bin" / "python"), str(self.lay.home / "launcher.py")])
        self.assertTrue(kw["start_new_session"])
        self.assertNotIn("creationflags", kw)
        self.assertEqual(kw["env"]["SCALEFOX_HOME"], str(self.lay.home))
        self.assertEqual(kw["env"]["SCALEFOX_DATA_DIR"], str(self.lay.data))
        self.assertNotIn("SCALEFOX_SERVICE", kw["env"], "a directly started launcher is not systemd's")
        self.assertTrue(any(level == "WARNING" and "directly" in m for level, m in self.logs))
        with self.assertRaises(update.UpdateError):
            self.restarter(Recorder(rc={"start": 1}), layout=False).start()

    def test_missing_systemctl_is_a_failed_call_not_a_crash(self):
        def runner(cmd, **kw):
            if cmd[0] == "systemctl":
                raise FileNotFoundError("systemctl")
            return subprocess.CompletedProcess(cmd, 0, "", "")
        self.restarter(runner).stop(7691)
        self.restarter(runner).start()
        self.assertEqual(len(self.pops), 1, "fell back to a direct start")

    def test_systemctl_env_finds_the_user_manager(self):
        rec = Recorder()
        with mock.patch.dict(os.environ, {"XDG_RUNTIME_DIR": "/run/user/1234"}):
            self.restarter(rec).start()
        self.assertEqual(rec.envs[0]["XDG_RUNTIME_DIR"], "/run/user/1234")
        if hasattr(os, "getuid"):
            env = dict(os.environ)
            env.pop("XDG_RUNTIME_DIR", None)
            with mock.patch.dict(os.environ, env, clear=True), \
                    mock.patch.object(update.os.path, "isdir", side_effect=lambda p: p == f"/run/user/{os.getuid()}"):
                self.assertEqual(update.systemctl_env()["XDG_RUNTIME_DIR"], f"/run/user/{os.getuid()}")


class LinuxRestarterChoiceTests(unittest.TestCase):
    def setUp(self):
        self.root = _tmp("systemd-choice-")
        self.addCleanup(shutil.rmtree, str(self.root), True)
        self.lay = _layout(self.root)
        self.units = self.root / "systemd-user"
        p = mock.patch.dict(os.environ, {"SCALEFOX_SYSTEMD_USER_DIR": str(self.units)})
        p.start()
        self.addCleanup(p.stop)

    def choose(self, rc=0, state=None):
        rec = Recorder(rc={"is-enabled": rc})
        if state is not None:
            (self.lay.home / "install-state.json").write_text(json.dumps(state))
        return update.default_restarter(self.lay, rec, system="Linux"), rec

    def test_no_unit_means_direct_without_asking_systemctl(self):
        r, rec = self.choose()
        self.assertIsInstance(r, update.DirectLauncherRestarter)
        self.assertEqual(rec.calls, [])

    def test_installed_and_enabled_unit_means_systemd(self):
        self.units.mkdir()
        (self.units / "scalefox.service").write_text("[Service]\n")
        r, rec = self.choose(state={"autostart": "systemd"})
        self.assertIsInstance(r, update.SystemdRestarter)
        self.assertIs(r.layout, self.lay)
        self.assertEqual(rec.calls, [["systemctl", "--user", "is-enabled", "scalefox.service"]])  # read-only
        r, _ = self.choose()  # an older install-state without the key: the unit decides
        self.assertIsInstance(r, update.SystemdRestarter)

    def test_unit_not_enabled_or_other_autostart_means_direct(self):
        self.units.mkdir()
        (self.units / "scalefox.service").write_text("[Service]\n")
        self.assertIsInstance(self.choose(rc=1)[0], update.DirectLauncherRestarter)
        for state in ({"autostart": "xdg"}, {"autostart": None}):
            r, rec = self.choose(state=state)
            self.assertIsInstance(r, update.DirectLauncherRestarter, state)
            self.assertEqual(rec.calls, [], state)

    def test_systemctl_missing_means_direct(self):
        self.units.mkdir()
        (self.units / "scalefox.service").write_text("[Service]\n")

        def broken(*_a, **_k):
            raise FileNotFoundError("systemctl")
        self.assertFalse(update.autostart_installed(self.lay, broken, system="Linux"))

    def test_macos_and_windows_are_unchanged_on_any_host(self):
        rec = Recorder()
        win = update.Layout(self.root / "W", self.root / "WD", 7692, windows=True)
        r = update.default_restarter(win, rec, system="Linux")  # a Windows layout is Windows whatever is passed
        self.assertNotIsInstance(r, update.SystemdRestarter)
        self.assertNotIn("systemctl", json.dumps(rec.calls))

    def test_unit_path_matches_the_installer(self):
        src = UPDATER_DIR.parent / "installer" / "install.py"
        if not src.is_file():
            self.skipTest("installer/install.py not present")
        sys.path.insert(0, str(src.parent))
        self.addCleanup(sys.path.remove, str(src.parent))
        spec = importlib.util.spec_from_file_location("scalefox_install_for_updater_tests", str(src))
        inst_mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(inst_mod)
        self.assertEqual(inst_mod.SYSTEMD_UNIT, update.SYSTEMD_UNIT)
        home = self.root / "fakehome"
        for env in ({"HOME": str(home), "SCALEFOX_SYSTEMD_USER_DIR": str(self.units)},
                    {"HOME": str(home)},
                    {"HOME": str(home), "XDG_CONFIG_HOME": str(self.root / "cfg")},
                    {"HOME": str(home), "XDG_CONFIG_HOME": "relative/cfg"}):
            env = dict(env, LOCALAPPDATA=str(home))  # a Windows host: the Installer's own roots stay in the sandbox
            with mock.patch.dict(os.environ, env, clear=True):
                installer = inst_mod.Installer(inst_mod.build_parser().parse_args([]), system="Linux")
                self.assertEqual(installer.systemd_unit_path(), update.systemd_unit_path(), env)


@unittest.skipIf(IS_WIN, "the Linux unit's stop is SIGTERM to the launcher (POSIX)")
class SystemdRealLauncherTests(UpdaterTestCase):
    """Update, failed update (recovery) and manual rollback through SystemdRestarter with the REAL launcher.py; the
    fake systemctl behaves like scalefox.service (Restart=on-failure, KillMode=process)."""

    class FakeSystemctl:
        def __init__(self, layout, python, launcher):
            self.layout, self.python, self.launcher = layout, python, launcher
            self.main = None
            self.mains, self.verbs = [], []

        def __call__(self, cmd, timeout=600, cwd=None, env=None):
            cmd = [str(c) for c in cmd]
            if cmd[0] != "systemctl":
                return update.run_cmd(cmd, timeout=timeout, cwd=cwd, env=env)
            assert cmd[1] == "--user" and cmd[-1] == "scalefox.service", cmd
            verb = cmd[2]
            self.verbs.append(verb)
            if verb == "start" and not (self.main and self.main.poll() is None):
                lay = self.layout
                unit_env = dict(os.environ, SCALEFOX_HOME=str(lay.home), SCALEFOX_DATA_DIR=str(lay.data),
                                SCALEFOX_SERVICE="systemd", DISPLAY=":99")  # DISPLAY: no session import needed
                self.main = subprocess.Popen([str(self.python), str(self.launcher), "--wait-lock", "--home",
                                              str(lay.home), "--data-dir", str(lay.data)], cwd=str(lay.home),
                                             env=unit_env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                             stderr=subprocess.DEVNULL, start_new_session=True)
                self.mains.append(self.main)
            elif verb == "stop" and self.main and self.main.poll() is None:
                self.main.send_signal(signal.SIGTERM)  # KillMode=process: the main PID only
                self.main.wait(60)
            return subprocess.CompletedProcess(cmd, 0, "", "")

    def setUp(self):
        super().setUp()
        src = UPDATER_DIR.parent / "installer" / "launcher.py"
        if not src.exists():
            self.skipTest("installer/launcher.py not present")
        self.home.mkdir(parents=True, exist_ok=True)
        shutil.copy2(str(src), str(self.home / "launcher.py"))
        python = self.home / "launcher-venv" / "bin" / "python"
        make_venv_python(self.home / "launcher-venv", python)
        env = mock.patch.dict(os.environ, {
            "SCALEFOX_KEEP_AWAKE": "0", "SCALEFOX_HEALTH_INTERVAL": "1", "SCALEFOX_HEALTH_TIMEOUT": "1",
            "SCALEFOX_HEALTH_FAILS": "2", "SCALEFOX_BACKOFF_BASE": "0.5", "SCALEFOX_BACKOFF_MAX": "2",
            "SCALEFOX_STARTUP_TIMEOUT": "20", "STUB_STATUS_FILE": str(self.status_file)})
        env.start()
        self.addCleanup(env.stop)
        self.systemctl = self.FakeSystemctl(self.layout, python, self.home / "launcher.py")
        self.restarter = update.SystemdRestarter(runner=self.systemctl, layout=self.layout)
        self.addCleanup(self._stop_everything)

    def _stop_everything(self):
        with contextlib.suppress(Exception):
            self.restarter.stop(self.port)
        for p in self.systemctl.mains:
            if p.poll() is None:
                p.kill()
                p.wait(10)
        with contextlib.suppress(Exception):
            pid = int((self.data / "run" / "app.pid").read_text().strip())
            cmd = load_launcher().process_cmdline(pid) or ""
            if str(self.home) in cmd:
                os.kill(pid, 9)

    def up(self, **kw):
        return update.Updater(layout=self.layout, source=update.LocalGitSource(REPO_DIR), installer=self.installer,
                              restarter=self.restarter, live_health_timeout=kw.pop("live_health_timeout", 30),
                              selftest_health_timeout=15, stop_timeout=20, **kw)

    def test_update_recover_and_rollback_through_the_unit(self):
        before = snapshot(self.data)
        res = self.up().apply(target_tag="v1.0.0")
        self.assertTrue(res["ok"], res)
        self.assertEqual(self.live_version(), (200, "v1.0.0"))
        first = self.systemctl.main
        res = self.up().apply(target_tag="v1.1.0")
        self.assertTrue(res["ok"], res)
        self.assertEqual(self.live_version(), (200, "v1.1.0"))
        self.assertIsNot(self.systemctl.main, first)
        self.assertEqual(first.returncode, 0, "SIGTERM = a clean launcher exit (Restart=on-failure keeps it down)")
        res = self.up(live_health_timeout=8).apply(target_tag="v1.3.0-livefail")
        self.assertFalse(res["ok"], res)
        self.assertTrue(res["rolled_back"], res)
        self.assertEqual(self.layout.current_tag(), "v1.1.0")
        self.assertEqual(self.live_version(), (200, "v1.1.0"))
        self.assertEqual(snapshot(self.data).get("accounts.json"), before["accounts.json"])
        res = self.up().rollback()
        self.assertTrue(res["ok"], res)
        self.assertEqual(self.live_version(), (200, "v1.0.0"))
        log = (self.data / "logs" / "update.log").read_text()
        self.assertIn("systemd user unit scalefox.service", log)
        self.assertNotIn("starting launcher.py directly", log)
        self.assertGreaterEqual(self.systemctl.verbs.count("start"), 4)  # v1.0.0, v1.1.0, livefail + recovery, rollback
        self.assertGreaterEqual(self.systemctl.verbs.count("stop"), 3)
        self.assertTrue(all(p.poll() is not None for p in self.systemctl.mains[:-1]), "old launchers are gone")


if __name__ == "__main__":
    unittest.main()
