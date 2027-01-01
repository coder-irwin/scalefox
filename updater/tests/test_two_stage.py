"""29 Dec 2026 (Windows pipeline audit G1-G5): two-stage update, final status on every error, switch-pending marker,
plain words for a failed self-test, adaptive live health wait. Run: python -m unittest discover -s tests -v

Releases here come from a FolderSource (prepared folders, no git): each one holds the stub app of helpers.py plus,
where a test needs it, an updater/update.py (the REAL one from this checkout, or a small stub child) and
installer/launcher.py + installer/install.py. The install root has a space and non-ASCII letters in its name."""
from __future__ import annotations

import http.server
import importlib.util
import json
import os
import plistlib
import shutil
import subprocess
import sys
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
from helpers import SMOKE_OK, STUB_APP, TMP_ROOT, FakeLauncher, UpdaterTestCase, snapshot, update
from helpers import setUpModule, tearDownModule  # noqa: F401  (unittest module hooks)
from helpers import UPDATER_DIR

UPDATE_PY = UPDATER_DIR / "update.py"
INSTALLER_DIR = UPDATER_DIR.parent / "installer"
LAUNCHER_PY = INSTALLER_DIR / "launcher.py"
INSTALL_PY = INSTALLER_DIR / "install.py"


class Killed(BaseException):
    """Stands in for the process being killed (power cut, Task Manager): nothing in the updater catches it."""


class FolderSource:
    """Releases from prepared folders: {tag: folder}. Every tag counts as published."""

    def __init__(self, folders):
        self.folders = dict(folders)

    def describe(self):
        return "folders"

    def latest(self, allow_prerelease=False):
        return update.pick_latest(self.folders, allow_prerelease)

    def is_published(self, tag, allow_prerelease=False):
        return tag in self.folders

    def fetch(self, tag, dest, log):
        shutil.copytree(str(self.folders[tag]), str(dest), dirs_exist_ok=True)
        return {"commit": "", "files": sum(1 for p in Path(dest).rglob("*") if p.is_file())}


# 29 Dec 2026 (GitHub Windows run 52528537926): the release's updater / launcher / installer are written as bytes,
# as a real release delivers them (Windows text mode added \r and the byte-for-byte copy checks failed)
def make_release(root: Path, tag: str, mode: str = "ok", updater_text=None, launcher_text=None,
                 install_text=None) -> Path:
    rel = root / tag
    (rel / "backend").mkdir(parents=True)
    (rel / "backend" / "app.py").write_text(STUB_APP.replace("__TAG__", tag).replace("__MODE__", mode),
                                            encoding="utf-8")
    (rel / "backend" / "test_smoke_ok.py").write_text(SMOKE_OK, encoding="utf-8")
    (rel / "requirements.lock").write_text(f"# none for the stub {tag}\n", encoding="utf-8")
    if updater_text is not None:
        (rel / "updater").mkdir()
        (rel / "updater" / "update.py").write_bytes(updater_text.encode("utf-8"))
    if launcher_text is not None or install_text is not None:
        (rel / "installer").mkdir()
        if launcher_text is not None:
            (rel / "installer" / "launcher.py").write_bytes(launcher_text.encode("utf-8"))
        if install_text is not None:
            (rel / "installer" / "install.py").write_bytes(install_text.encode("utf-8"))
    return rel


def real_updater(build: str) -> str:
    return UPDATE_PY.read_text(encoding="utf-8") + f"\nUPDATER_BUILD = {build!r}\n"


def real_launcher(build: str) -> str:
    return LAUNCHER_PY.read_text(encoding="utf-8") + f"\n# launcher build {build}\n"


# A new release's updater that takes over and reports a result, recording exactly the argv it got.
STUB_CHILD_OK = r'''
HANDOVER_API = 1
import json, os, sys
from pathlib import Path
args = sys.argv[1:]
def opt(name):
    return args[args.index(name) + 1]
Path(os.environ["STUB_ARGV_FILE"]).write_text(json.dumps(sys.argv), encoding="utf-8")
Path(opt("--handover-file")).write_text(json.dumps({"api": 1, "tag": opt("--tag"), "pid": os.getpid()}),
                                        encoding="utf-8")
res = {"ok": True, "action": "update", "changed": True, "refused": False, "rolled_back": False,
       "from": opt("--from-tag"), "to": opt("--tag"), "step": "", "reason": "", "message": "stub child did it"}
home = Path(os.environ["SCALEFOX_HOME"])
(home / "update_status.json").write_text(json.dumps({"state": "ok", "message": res["message"], "result": res}),
                                         encoding="utf-8")
print(json.dumps(res, indent=1))
'''

# Exits before taking over (as an argparse error of an incompatible future updater would).
STUB_CHILD_REFUSES = "HANDOVER_API = 1\nimport sys\nsys.stderr.write('usage: unknown option')\nsys.exit(2)\n"

# Takes over, writes the switch marker, switches `current` and "migrates" data, then dies without a result.
STUB_CHILD_CRASHES_AFTER_SWITCH = r'''
HANDOVER_API = 1
import json, os, sys
from pathlib import Path
args = sys.argv[1:]
def opt(name):
    return args[args.index(name) + 1]
home, data = Path(os.environ["SCALEFOX_HOME"]), Path(os.environ["SCALEFOX_DATA_DIR"])
tag = opt("--tag")
Path(opt("--handover-file")).write_text(json.dumps({"api": 1, "tag": tag, "pid": os.getpid()}), encoding="utf-8")
(home / "update-pending.json").write_text(json.dumps({
    "schema": 1, "from": opt("--from-tag") or None, "to": tag, "previous": opt("--previous") or None,
    "backup": opt("--backup"), "phase": "switched", "pid": os.getpid(), "support_backups": {}}), encoding="utf-8")
if os.environ.get("STUB_WINDOWS") == "1":
    (home / "current.txt").write_text(tag + "\n", encoding="utf-8")
else:
    tmp = home / ".current.stub"
    os.symlink(os.path.join("releases", tag), str(tmp))
    os.replace(str(tmp), str(home / "current"))
(data / "accounts.json").write_text(json.dumps({"migrated_by": tag}), encoding="utf-8")
sys.stderr.write("stub child: simulated crash after the switch\n")
sys.stderr.flush()
os._exit(9)
'''

# Takes over, then dies before stopping anything (no marker).
STUB_CHILD_CRASHES_EARLY = r'''
HANDOVER_API = 1
import json, os, sys
from pathlib import Path
args = sys.argv[1:]
hf = args[args.index("--handover-file") + 1]
Path(hf).write_text(json.dumps({"api": 1, "tag": args[args.index("--tag") + 1], "pid": os.getpid()}))
os._exit(3)
'''


class TwoStageCase(UpdaterTestCase):
    """Install root with a space and non-ASCII letters (C:\\Users\\First Last style)."""

    def setUp(self):
        super().setUp()
        self.home = self.tmp / "Scalefox Tëst Ü"
        self.layout = update.Layout(self.home, self.data, self.port, windows=self.windows)
        self.launcher = FakeLauncher(self.layout, self.status_file, self.tmp / "launcher-logs")
        self.addCleanup(self.launcher.stop, self.port)
        self.rels = self.tmp / "release folders"
        self.rels.mkdir()
        self.folders = {}

    def add(self, tag, **kw):
        self.folders[tag] = make_release(self.rels, tag, **kw)

    def up(self, **kw):
        kw.setdefault("installer", self.installer)
        return update.Updater(layout=self.layout, source=FolderSource(self.folders), restarter=self.launcher,
                              live_health_timeout=kw.pop("live_health_timeout", 12), selftest_health_timeout=15,
                              stop_timeout=kw.pop("stop_timeout", 10), **kw)

    def inprocess_runner(self, seen):
        """Runs the NEW release's update.py --continue-update in this process (its own module object), with the same
        fake launcher / installer, so the test can watch it; the real child-process path has its own tests."""
        def run(cmd, env, cwd):
            seen.append(list(cmd))
            script, args = Path(cmd[1]), cmd[2:]

            def opt(name):
                return args[args.index(name) + 1]
            spec = importlib.util.spec_from_file_location(f"stage2_{len(seen)}", str(script))
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)
            mod._parent_alive = lambda pid, info_path=None: True  # same process: the parent's update.lock counts as held
            lay = mod.Layout(self.home, self.data, self.port, windows=self.windows)
            child = mod.Updater(layout=lay, source=FolderSource(self.folders), installer=self.installer,
                                restarter=self.launcher, live_health_timeout=8, selftest_health_timeout=15,
                                stop_timeout=10)
            res = child.continue_update(opt("--tag"), opt("--from-tag") or None, opt("--previous") or None,
                                        opt("--backup"), lock_owner=int(opt("--lock-held-by")),
                                        handover_file=opt("--handover-file"))
            return subprocess.CompletedProcess(cmd, 0 if res["ok"] else 1, json.dumps(res), "")
        return run

    def log_text(self):
        return (self.data / "logs" / "update.log").read_text(encoding="utf-8")


# ---------------------------------------------------------------------------------------------------- G1
class HandoverTests(TwoStageCase):
    def test_new_release_updater_installs_and_refreshes_launcher_and_itself(self):
        self.add("v2.0.0", updater_text=real_updater("v2.0.0"), launcher_text=real_launcher("v2.0.0"),
                 install_text=INSTALL_PY.read_text(encoding="utf-8"))
        self.add("v2.1.0", updater_text=real_updater("v2.1.0"), launcher_text=real_launcher("v2.1.0"),
                 install_text=INSTALL_PY.read_text(encoding="utf-8"))
        self.assertTrue(self.up(handover=False).apply(target_tag="v2.0.0")["ok"])
        self.assertIn("# launcher build v2.0.0", (self.home / "launcher.py").read_text(encoding="utf-8"))
        before = snapshot(self.data)
        seen = []
        res = self.up(handover_runner=self.inprocess_runner(seen)).apply()
        self.assertTrue(res["ok"], res)
        self.assertEqual((res["from"], res["to"]), ("v2.0.0", "v2.1.0"))
        self.assertEqual(res.get("updater"), "new")
        # the child got the new release's update.py, list arguments with the install root intact
        self.assertEqual(len(seen), 1)
        self.assertEqual(Path(seen[0][1]), self.layout.release_dir("v2.1.0") / "updater" / "update.py")
        self.assertEqual(seen[0][2], "--continue-update")
        self.assertIn(str(Path(res["backup"])), seen[0])
        self.assertEqual(self.layout.current_tag(), "v2.1.0")
        self.assertEqual(self.live_version(), (200, "v2.1.0"))
        self.assertIn("# launcher build v2.1.0", (self.home / "launcher.py").read_text(encoding="utf-8"))
        self.assertIn("UPDATER_BUILD = 'v2.1.0'", (self.home / "update.py").read_text(encoding="utf-8"))
        self.assertEqual((self.home / "install.py").read_bytes(), INSTALL_PY.read_bytes())
        self.assertFalse(self.layout.pending_file.exists())
        self.assertFalse(self.layout.handover_file.exists())
        self.assertEqual(sorted(p.name for p in self.home.glob("*.pre-update")), [])
        self.assertEqual(snapshot(self.data), before)
        log = self.log_text()
        self.assertIn("the updater of v2.1.0 takes over the update v2.0.0 -> v2.1.0", log)
        self.assertIn("launcher.py refreshed from v2.1.0", log)
        self.assertEqual(log.count("RESULT ok"), 2)  # one per update: the parent does not write a second one
        st = json.loads(self.layout.status_file.read_text(encoding="utf-8"))
        self.assertEqual((st["state"], st.get("stage")), ("ok", "new-updater"))

    def test_failed_health_with_new_updater_puts_old_launcher_back(self):
        for tag, mode in (("v2.1.0", "ok"), ("v2.2.0", "livefail")):
            self.add(tag, mode=mode, updater_text=real_updater(tag), launcher_text=real_launcher(tag))
        self.assertTrue(self.up(handover=False).apply(target_tag="v2.1.0")["ok"])
        old_launcher = (self.home / "launcher.py").read_bytes()
        before = snapshot(self.data)
        res = self.up(handover_runner=self.inprocess_runner([])).apply(target_tag="v2.2.0")
        self.assertFalse(res["ok"], res)
        self.assertTrue(res["rolled_back"], res)
        self.assertEqual(res["step"], "health")
        self.assertEqual(self.layout.current_tag(), "v2.1.0")
        self.assertEqual(self.live_version(), (200, "v2.1.0"))
        self.assertEqual((self.home / "launcher.py").read_bytes(), old_launcher)
        self.assertEqual(snapshot(self.data), before)
        self.assertFalse(self.layout.pending_file.exists())
        self.assertIn("previous launcher.py put back", self.log_text())

    def test_child_process_gets_exact_arguments_with_spaces_and_its_result_is_used(self):
        self.add("v3.0.0")
        self.add("v3.1.0", updater_text=STUB_CHILD_OK)
        self.assertTrue(self.up(handover=False).apply(target_tag="v3.0.0")["ok"])
        argv_file = self.tmp / "child argv.json"
        with mock.patch.dict(os.environ, {"STUB_ARGV_FILE": str(argv_file)}):
            res = self.up().apply(target_tag="v3.1.0")
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["message"], "stub child did it")
        argv = json.loads(argv_file.read_text(encoding="utf-8"))
        script = str(self.layout.release_dir("v3.1.0") / "updater" / "update.py")
        self.assertEqual(argv[0], script)  # one argument although the path has spaces and 'ë', 'Ü'
        self.assertEqual(argv[1:], ["--continue-update", "--tag", "v3.1.0", "--backup", res["backup"],
                                    "--from-tag", "v3.0.0", "--previous", "", "--lock-held-by", str(os.getpid()),
                                    "--handover-file", str(self.layout.handover_file), "--port", str(self.port),
                                    "--json", "--quiet"])
        # the child's final status is kept (not overwritten by the parent)
        self.assertEqual(json.loads(self.layout.status_file.read_text(encoding="utf-8"))["message"],
                         "stub child did it")

    def test_new_updater_that_cannot_start_falls_back_to_the_installed_one(self):
        self.add("v3.0.0")
        self.add("v3.1.0", updater_text=STUB_CHILD_REFUSES)
        self.assertTrue(self.up(handover=False).apply(target_tag="v3.0.0")["ok"])
        res = self.up().apply(target_tag="v3.1.0")
        self.assertTrue(res["ok"], res)
        self.assertEqual(self.live_version(), (200, "v3.1.0"))
        log = self.log_text()
        self.assertIn("the updater of v3.1.0 did not start (exit 2", log)
        self.assertIn("this updater installs v3.1.0 itself", log)

    def test_release_without_handover_api_is_installed_by_the_installed_updater(self):
        self.add("v3.0.0")
        self.add("v3.1.0", updater_text="# an updater from before the two-stage update\nprint('hi')\n")
        self.assertTrue(self.up(handover=False).apply(target_tag="v3.0.0")["ok"])
        runner = mock.Mock(side_effect=AssertionError("must not run"))
        res = self.up(handover_runner=runner).apply(target_tag="v3.1.0")
        self.assertTrue(res["ok"], res)
        runner.assert_not_called()
        self.assertIn("does not speak hand-over API 1; this updater installs it", self.log_text())

    def test_child_that_dies_after_the_switch_is_rolled_back_by_the_installed_updater(self):
        self.add("v3.0.0")
        self.add("v3.1.0", updater_text=STUB_CHILD_CRASHES_AFTER_SWITCH)
        self.assertTrue(self.up(handover=False).apply(target_tag="v3.0.0")["ok"])
        before = snapshot(self.data)
        with mock.patch.dict(os.environ, {"STUB_WINDOWS": "1" if self.layout.windows else "0"}):
            res = self.up().apply(target_tag="v3.1.0")
        self.assertFalse(res["ok"], res)
        self.assertEqual(res["step"], "handover")
        self.assertTrue(res["rolled_back"], res)
        self.assertIn("stopped unexpectedly", res["message"])
        self.assertEqual(self.layout.current_tag(), "v3.0.0")
        self.assertEqual(self.live_version(), (200, "v3.0.0"))
        self.assertEqual(snapshot(self.data), before)  # the child's "migration" was undone from the backup
        self.assertFalse(self.layout.pending_file.exists())
        self.assertFalse(self.layout.release_dir("v3.1.0").exists())
        log = self.log_text()
        self.assertIn("simulated crash after the switch", log)
        self.assertIn("unfinished update found: v3.0.0 -> v3.1.0", log)
        st = json.loads(self.layout.status_file.read_text(encoding="utf-8"))
        self.assertEqual(st["state"], "failed")

    def test_child_that_dies_before_stopping_anything_leaves_the_running_version(self):
        self.add("v3.0.0")
        self.add("v3.1.0", updater_text=STUB_CHILD_CRASHES_EARLY)
        self.assertTrue(self.up(handover=False).apply(target_tag="v3.0.0")["ok"])
        events = len(self.launcher.events)
        res = self.up().apply(target_tag="v3.1.0")
        self.assertFalse(res["ok"], res)
        self.assertIn("was not installed: its updater stopped unexpectedly", res["message"])
        self.assertEqual(len(self.launcher.events), events)  # the live app was never stopped
        self.assertEqual(self.live_version(), (200, "v3.0.0"))
        self.assertFalse(self.layout.release_dir("v3.1.0").exists())

    def test_new_updater_refusing_our_own_lock_falls_back_to_the_installed_updater(self):
        """29 Dec 2026 (GitHub Windows run, client laptop recreated): the new updater said 'another update is already
        running (pid <the installed updater>)' and the update failed. A lock refusal that changed nothing now makes
        the installed updater install the release itself."""
        self.add("v2.0.0")
        self.add("v2.1.0", updater_text=real_updater("v2.1.0"))
        self.assertTrue(self.up(handover=False).apply(target_tag="v2.0.0")["ok"])
        seen = []

        def refusing(cmd, env, cwd):
            seen.append(env.get(update.HANDOVER_TOKEN_ENV))
            args = cmd[2:]
            Path(args[args.index("--handover-file") + 1]).write_text(json.dumps({"api": 1, "tag": "v2.1.0"}))
            res = {"ok": False, "action": "update", "refused": True, "changed": False, "step": "lock",
                   "reason": f"another update or rollback is already running (pid {os.getpid()})"}
            return subprocess.CompletedProcess(cmd, 2, json.dumps(res), "")
        res = self.up(handover_runner=refusing).apply(target_tag="v2.1.0")
        self.assertTrue(res["ok"], res)
        self.assertEqual(self.layout.current_tag(), "v2.1.0")
        self.assertNotEqual(res.get("updater"), "new")
        self.assertTrue(seen and seen[0] and len(seen[0]) >= 32)  # the token was given to the new updater
        self.assertIn("did not recognise this updater's lock", self.log_text())

    def test_handover_can_be_switched_off(self):
        self.add("v3.0.0")
        self.add("v3.1.0", updater_text=STUB_CHILD_OK)
        self.assertTrue(self.up(handover=False).apply(target_tag="v3.0.0")["ok"])
        with mock.patch.dict(os.environ, {update.HANDOVER_ENV: "0"}):
            res = self.up().apply(target_tag="v3.1.0")
        self.assertTrue(res["ok"], res)
        self.assertNotEqual(res.get("message"), "stub child did it")
        self.assertIn("hand-over switched off", self.log_text())


class WindowsHandoverTests(HandoverTests):
    """Same, with the Windows layout (current.txt, Scripts\\python.exe) on any OS."""
    windows = True


# ---------------------------------------------------------------------------------------------------- G2
class UnexpectedErrorTests(UpdaterTestCase):
    def test_error_before_switch_ends_with_final_status_and_nothing_changed(self):
        self.install("v1.0.0")
        before = snapshot(self.data)
        err = PermissionError(13, "Access is denied", str(self.home / "venv-v1.1.0"))
        with mock.patch.object(update.Updater, "_install", side_effect=err):
            res = self.updater().apply()
        self.assertFalse(res["ok"])
        self.assertEqual(res["step"], "install")
        self.assertIn("PermissionError", res["reason"])
        self.assertIn("was not installed", res["message"])
        self.assertIn("v1.0.0 is still running", res["message"])
        self.assertEqual(self.layout.current_tag(), "v1.0.0")
        self.assertEqual(self.live_version(), (200, "v1.0.0"))
        self.assertFalse(self.layout.release_dir("v1.1.0").exists())
        self.assertEqual(snapshot(self.data), before)
        st = json.loads(self.layout.status_file.read_text(encoding="utf-8"))
        self.assertEqual(st["state"], "failed")
        self.assertIn("PermissionError", st["result"]["reason"])
        log = (self.data / "logs" / "update.log").read_text(encoding="utf-8")
        self.assertIn("RESULT failed", log)
        self.assertIn("Traceback (most recent call last)", log)
        self.assertFalse(update.FileLock(self.layout.lock_file).acquire().release())  # lock released

    def test_error_after_switch_is_rolled_back(self):
        self.install("v1.0.0")
        before = snapshot(self.data)
        real_start = self.launcher.start

        def start():
            if self.layout.current_tag() == "v1.1.0":
                raise OSError(28, "No space left on device")
            real_start()
        self.launcher.start = start
        res = self.updater().apply()
        self.assertFalse(res["ok"])
        self.assertTrue(res["rolled_back"], res)
        self.assertIn("OSError", res["reason"])
        self.assertIn("v1.0.0 is running again", res["recovery"])
        self.assertEqual(self.layout.current_tag(), "v1.0.0")
        self.assertEqual(self.live_version(), (200, "v1.0.0"))
        self.assertEqual(snapshot(self.data), before)
        self.assertFalse(self.layout.pending_file.exists())
        self.assertEqual(json.loads(self.layout.status_file.read_text(encoding="utf-8"))["state"], "failed")

    def test_unexpected_error_in_rollback_still_writes_a_result(self):
        self.install("v1.0.0")
        self.assertTrue(self.updater().apply()["ok"])
        with mock.patch.object(update.Updater, "_ensure_idle", side_effect=RuntimeError("boom")):
            res = self.updater().rollback()
        self.assertFalse(res["ok"])
        self.assertIn("RuntimeError: boom", res["reason"])
        self.assertEqual(json.loads(self.layout.status_file.read_text(encoding="utf-8"))["state"], "failed")


# ---------------------------------------------------------------------------------------------------- G3
class PendingMarkerTests(UpdaterTestCase):
    def kill_after_switch(self, target="v1.1.0"):
        """Run an update that dies right after `current` was switched (before /health)."""
        real = update.Updater._start_live

        def start_live(up, tag):
            if tag == target:
                raise Killed()
            return real(up, tag)
        with mock.patch.object(update.Updater, "_start_live", start_live):
            with self.assertRaises(Killed):
                self.updater().apply(target_tag=target)

    def test_marker_is_written_before_the_stop_and_removed_after_success(self):
        self.install("v1.0.0")
        seen = []
        real_stop = self.launcher.stop

        def stop(port):
            seen.append(update._read_json(self.layout.pending_file, None))
            real_stop(port)
        self.launcher.stop = stop
        self.assertTrue(self.updater().apply()["ok"])
        marker = seen[0]
        self.assertIsNotNone(marker)
        self.assertEqual((marker["from"], marker["to"], marker["phase"]), ("v1.0.0", "v1.1.0", "stopping"))
        self.assertTrue(Path(marker["backup"]).is_dir())
        self.assertFalse(self.layout.pending_file.exists())

    def test_killed_after_switch_then_restore_pending_undoes_it(self):
        self.install("v1.0.0")
        before = snapshot(self.data)
        self.kill_after_switch()
        marker = update._read_json(self.layout.pending_file, None)
        self.assertEqual((marker["phase"], self.layout.current_tag()), ("switched", "v1.1.0"))
        (self.data / "accounts.json").write_text('{"migrated_by": "v1.1.0"}')  # the new version ran a little
        res = self.updater().restore_pending()  # what the launcher runs at its next start
        self.assertFalse(res["ok"], res)  # the update did not happen (the dashboard says so) ...
        self.assertTrue(res["rolled_back"], res)  # ... and it was undone
        self.assertEqual(json.loads(self.layout.status_file.read_text(encoding="utf-8"))["state"], "failed")
        self.assertEqual(self.layout.current_tag(), "v1.0.0")
        self.assertEqual(self.layout.version_file.read_text().strip(), "v1.0.0")
        self.assertEqual(snapshot(self.data), before)
        self.assertFalse(self.layout.pending_file.exists())
        self.assertFalse(self.layout.release_dir("v1.1.0").exists())
        self.launcher.start()
        self.assertTrue(update.wait_health(self.port, 10, expect_version="v1.0.0")[0])

    def test_restore_pending_refuses_while_an_app_answers(self):
        self.install("v1.0.0")
        self.kill_after_switch()
        self.launcher.start()  # something runs on the port: data must not be restored under it
        self.assertTrue(update.wait_health(self.port, 10)[0])
        res = self.updater().restore_pending()
        self.assertTrue(res["refused"], res)
        self.assertTrue(self.layout.pending_file.exists())

    def test_killed_after_switch_then_finish_pending_records_it(self):
        self.install("v1.0.0")
        self.kill_after_switch()
        self.launcher.start()  # the launcher started the new version and saw it healthy
        self.assertTrue(update.wait_health(self.port, 10, expect_version="v1.1.0")[0])
        res = self.updater().finish_pending()
        self.assertTrue(res["ok"], res)
        st = json.loads(self.layout.state_file.read_text(encoding="utf-8"))
        self.assertEqual((st["current"], st["previous"]), ("v1.1.0", "v1.0.0"))
        self.assertFalse(self.layout.pending_file.exists())

    def test_next_update_first_undoes_a_killed_one(self):
        self.install("v1.0.0")
        self.kill_after_switch()  # nothing runs now: the app was stopped, the new one never started
        res = self.updater().apply()
        self.assertTrue(res["ok"], res)
        self.assertEqual(self.live_version(), (200, "v1.1.0"))
        self.assertFalse(self.layout.pending_file.exists())
        log = (self.data / "logs" / "update.log").read_text(encoding="utf-8")
        self.assertIn("unfinished update found: v1.0.0 -> v1.1.0, stopped at 'switched'", log)
        self.assertIn("interrupted update v1.0.0 -> v1.1.0 undone", log)

    def test_cli_modes_exist(self):
        out = subprocess.run([sys.executable, str(UPDATE_PY), "--restore-pending", "--json", "--quiet",
                              "--port", str(self.port)], capture_output=True, text=True, timeout=60)
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertEqual(json.loads(out.stdout)["message"], "No unfinished update.")


# ---------------------------------------------------------------------------------------------------- G4
class PlainSelftestMessageTests(UpdaterTestCase):
    def check(self):
        self.install("v1.1.0")
        res = self.updater().apply(target_tag="v1.2.0-broken")
        self.assertFalse(res["ok"])
        self.assertEqual(res["step"], "selftest")
        plain = res["reason"].split("\n\n")[0]
        for words in ("The update to v1.2.0-broken was not installed", "Scalefox v1.1.0 is still running, unchanged",
                      "your data was not touched", "problem on our side", '"Send logs to developer"'):
            self.assertIn(words, plain)
        self.assertNotIn("Traceback", plain)
        self.assertNotIn("deliberate import failure", plain)
        self.assertEqual(res["message"], plain)
        self.assertEqual(res["user_message"], plain)
        # the technical cause is still there for the developer (and for the release gate's checks)
        self.assertIn("deliberate import failure", res["reason"])
        self.assertIn("running version was not touched", res["reason"])
        self.assertIn("deliberate import failure", res["detail"])
        log = (self.data / "logs" / "update.log").read_text(encoding="utf-8")
        self.assertIn("selftest of v1.2.0-broken failed: import app failed", log)
        st = json.loads(self.layout.status_file.read_text(encoding="utf-8"))
        self.assertEqual(st["result"]["reason"], res["reason"])
        return plain

    def test_mac_message(self):
        if self.windows:  # this host's real layout is Windows (base class); the Windows subclass checks that wording
            self.skipTest("Windows layout on this host: WindowsPlainSelftestMessageTests covers the message")
        self.assertIn("running the Scalefox installer again", self.check())


class WindowsPlainSelftestMessageTests(PlainSelftestMessageTests):
    windows = True

    def test_mac_message(self):  # replaced by the Windows wording
        pass

    def test_windows_message_names_setup_bat(self):
        plain = self.check()
        self.assertIn("Scalefox-Setup.bat from https://github.com/coder-irwin/scalefox/releases/latest/download/"
                      "Scalefox-Setup.bat", plain)


# ---------------------------------------------------------------------------------------------------- G5
class _Health(http.server.BaseHTTPRequestHandler):
    code = 200

    def do_GET(self):  # noqa: N802
        body = json.dumps({"version": "v9.9.9"}).encode()
        self.send_response(self.server.code)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *a):
        pass


class AdaptiveHealthTests(unittest.TestCase):
    def setUp(self):
        self.port = update.free_port(7700 + os.getpid() % 500)

    def serve_later(self, delay, code=200):
        srv_box = {}

        def go():
            srv = http.server.ThreadingHTTPServer(("127.0.0.1", self.port), _Health)
            srv.code = code
            srv_box["srv"] = srv
            srv.serve_forever()
        timer = threading.Timer(delay, go)
        timer.start()

        def stop():
            timer.cancel()
            if "srv" in srv_box:
                srv_box["srv"].shutdown()
                srv_box["srv"].server_close()
        self.addCleanup(stop)

    def test_waits_longer_while_the_app_process_is_alive(self):
        self.serve_later(2.5)
        logs = []
        t0 = time.time()
        ok, version = update.wait_health(self.port, 1, still_starting=lambda: True, max_timeout=8, interval=0.1,
                                         log=lambda m, *a: logs.append(m))
        self.assertTrue(ok, version)
        self.assertGreater(time.time() - t0, 2)
        self.assertIn("still starting", logs[0])

    def test_gives_up_at_the_maximum(self):
        t0 = time.time()
        ok, detail = update.wait_health(self.port, 0.5, still_starting=lambda: True, max_timeout=2, interval=0.1)
        self.assertFalse(ok)
        self.assertLess(time.time() - t0, 6)
        self.assertIn("within 2 s", detail)

    def test_message_says_the_time_really_waited_when_one_probe_is_slow(self):
        """Windows refuses a connection to a closed port only after ~2 s: the first probe alone outlasted the wait,
        and the message said 'within 0 s' (GitHub Windows run 52528537926)."""
        def slow_refusal(*a, **k):
            time.sleep(2.2)
            raise OSError("[WinError 10061] No connection could be made")
        with mock.patch.object(update, "local_get", side_effect=slow_refusal):
            ok, detail = update.wait_health(self.port, 0.5, still_starting=lambda: True, max_timeout=2, interval=0.1)
        self.assertFalse(ok)
        self.assertIn("within 2 s", detail)

    def test_dead_app_is_not_waited_for(self):
        t0 = time.time()
        ok, _ = update.wait_health(self.port, 0.5, still_starting=lambda: False, max_timeout=30, interval=0.1)
        self.assertFalse(ok)
        self.assertLess(time.time() - t0, 3)

    def test_an_answering_error_is_not_waited_for(self):
        self.serve_later(0, code=500)
        time.sleep(0.3)
        t0 = time.time()
        ok, detail = update.wait_health(self.port, 1, still_starting=lambda: True, max_timeout=30, interval=0.1)
        self.assertFalse(ok)
        self.assertLess(time.time() - t0, 4)
        self.assertIn("HTTP 500", detail)

    def test_base_wait_grows_with_the_selftest_start_time(self):
        lay = update.Layout(TMP_ROOT / "h", TMP_ROOT / "d", self.port, windows=False)
        up = update.Updater(layout=lay, source=FolderSource({}), restarter=object(), live_health_timeout=90)
        self.assertEqual(up._health_timeouts(), (90.0, float(update.LIVE_HEALTH_MAX)))
        up._selftest_start_s = 50
        self.assertEqual(up._health_timeouts(), (150.0, float(update.LIVE_HEALTH_MAX)))
        up._selftest_start_s = 100
        self.assertEqual(up._health_timeouts(), (300.0, 300.0))


class AppProcessAliveTests(UpdaterTestCase):
    def test_reads_app_pid_and_checks_the_command_line(self):
        app = self.home / "releases" / "v1.0.0" / "backend" / "app.py"
        app.parent.mkdir(parents=True)
        app.write_text("import time\ntime.sleep(60)\n")
        proc = subprocess.Popen([sys.executable, str(app)])
        self.addCleanup(lambda: (proc.kill(), proc.wait(10)))
        (self.data / "run").mkdir(exist_ok=True)
        self.assertFalse(update.app_process_alive(self.layout))  # no app.pid yet
        (self.data / "run" / "app.pid").write_text(str(proc.pid))
        deadline = time.time() + 10
        while not update.app_process_alive(self.layout) and time.time() < deadline:
            time.sleep(0.2)
        self.assertTrue(update.app_process_alive(self.layout))
        proc.kill()
        proc.wait(10)
        self.assertFalse(update.app_process_alive(self.layout))
        (self.data / "run" / "app.pid").write_text(str(os.getpid()))  # this test runner is not an app
        self.assertFalse(update.app_process_alive(self.layout))


# -------------------------------------------------------------------------------- start-at-login refresh (G1)
class AutostartRefreshTests(unittest.TestCase):
    def setUp(self):
        TMP_ROOT.mkdir(parents=True, exist_ok=True)
        import tempfile
        self.tmp = Path(tempfile.mkdtemp(prefix="auto-", dir=str(TMP_ROOT)))
        self.addCleanup(shutil.rmtree, str(self.tmp), True)
        self.home = self.tmp / "Users" / "First Last" / "AppData" / "Local" / "Scalefox"
        self.data = self.tmp / "Users" / "First Last" / "AppData" / "Local" / "ScalefoxData"
        self.data.mkdir(parents=True)
        self.tag = "v9.0.0"
        rel = self.home / "releases" / self.tag / "installer"
        rel.mkdir(parents=True)
        shutil.copy2(str(INSTALL_PY), str(rel / "install.py"))
        shutil.copy2(str(LAUNCHER_PY), str(rel / "launcher.py"))
        self.inst = update._load_module_isolated(INSTALL_PY, "install_for_autostart_tests")

    def test_windows_task_is_registered_again_only_when_it_changed_and_restored_on_rollback(self):
        lay = update.Layout(self.home, self.data, 5199, windows=True)
        calls = []

        def runner(cmd, timeout=0, **_kw):
            calls.append(list(cmd))
            return subprocess.CompletedProcess(cmd, 0, "", "")
        restarter = update.TaskSchedulerRestarter(runner=runner, layout=lay)
        up = update.Updater(layout=lay, source=FolderSource({}), restarter=restarter)
        python = self.home / "launcher-venv" / "Scripts" / "python.exe"
        old_xml = self.inst.windows_task_xml(str(python), str(self.home / "launcher.py"), str(self.home), "PC\\First Last")
        xml_file = self.home / "scalefox-task.xml"
        xml_file.write_text(old_xml, encoding="utf-16")  # an older task: no --home / --data-dir
        with mock.patch.dict(os.environ, {"USERNAME": "First Last", "USERDOMAIN": "PC"}):
            up._swap_support_files(self.tag)
            self.assertEqual(calls, [["schtasks", "/Create", "/TN", "Scalefox", "/XML", str(xml_file), "/F"]])
            new_text = xml_file.read_text(encoding="utf-16")
            self.assertIn("--data-dir", new_text)
            self.assertIn(f"<Command>\"{python}\"</Command>", new_text)  # the interpreter the task already used
            up._restore_support_files(control=True)
            self.assertEqual(xml_file.read_text(encoding="utf-16"), old_xml)
            self.assertEqual(len(calls), 2)
            self.assertEqual(calls[1][-3:], ["/XML", str(xml_file), "/F"])
            self.assertFalse((self.home / "scalefox-task.xml.pre-update").exists())
            # same definition: nothing is registered
            want = self.inst.windows_task_xml(str(python), str(self.home / "launcher.py"), str(self.home),
                                              "PC\\First Last", data_root=str(self.data))
            xml_file.write_text(want.replace("\n", "\r\n"), encoding="utf-16")  # as Windows wrote it (CRLF)
            calls.clear()
            up._swap_support_files(self.tag)
            self.assertEqual(calls, [])

    def test_client_task_without_retry_gets_the_retry_on_update(self):
        """1 Jan 2027: the client's v1.0.10 task (at logon only) did not start Scalefox after Smart App Control
        blocked Python at one login. Updating must register the new definition that retries every 5 minutes."""
        import re as _re
        lay = update.Layout(self.home, self.data, 5199, windows=True)
        calls = []
        restarter = update.TaskSchedulerRestarter(runner=lambda cmd, timeout=0, **_kw: (
            calls.append(list(cmd)), subprocess.CompletedProcess(cmd, 0, "", ""))[1], layout=lay)
        up = update.Updater(layout=lay, source=FolderSource({}), restarter=restarter)
        python = self.home / "launcher-venv" / "Scripts" / "python.exe"
        with mock.patch.dict(os.environ, {"USERNAME": "First Last", "USERDOMAIN": "PC"}):
            want = self.inst.windows_task_xml(str(python), str(self.home / "launcher.py"), str(self.home),
                                              self.inst.windows_user(), data_root=str(self.data))
            v1010 = _re.sub(r"\s*<Repetition>.*?</Repetition>", "", want, flags=_re.S)
            self.assertNotIn("Repetition", v1010)
            xml_file = self.home / "scalefox-task.xml"
            xml_file.write_text(v1010.replace("\n", "\r\n"), encoding="utf-16")
            up._swap_support_files(self.tag)
        self.assertEqual(calls, [["schtasks", "/Create", "/TN", "Scalefox", "/XML", str(xml_file), "/F"]])
        self.assertIn("<Interval>PT5M</Interval>", xml_file.read_text(encoding="utf-16"))

    def test_failed_registration_keeps_the_current_task(self):
        lay = update.Layout(self.home, self.data, 5199, windows=True)
        restarter = update.TaskSchedulerRestarter(runner=lambda cmd, timeout=0, **_kw: subprocess.CompletedProcess(
            cmd, 1, "", "ERROR: Access is denied."), layout=lay)
        up = update.Updater(layout=lay, source=FolderSource({}), restarter=restarter)
        xml_file = self.home / "scalefox-task.xml"
        old = self.inst.windows_task_xml("C:\\x\\python.exe", "C:\\x\\launcher.py", "C:\\x", "PC\\u")
        xml_file.write_text(old, encoding="utf-16")
        up._swap_support_files(self.tag)
        self.assertEqual(xml_file.read_text(encoding="utf-16"), old)
        self.assertNotIn("autostart", up._support_backups)

    def test_mac_launchagent_is_rewritten_and_put_back(self):
        lay = update.Layout(self.home, self.data, 5199, windows=False)
        plist = self.tmp / "LaunchAgents" / "in.scalefox.user.plist"
        plist.parent.mkdir()
        old = self.inst.launchagent_plist("/old/python", str(self.home / "launcher.py"), str(self.home),
                                          str(self.data))
        plist.write_bytes(plistlib.dumps(old))
        restarter = update.LaunchAgentRestarter(plist=plist, runner=lambda *a, **k: None, layout=lay)
        up = update.Updater(layout=lay, source=FolderSource({}), restarter=restarter)
        up._swap_support_files(self.tag)
        new = plistlib.loads(plist.read_bytes())
        self.assertEqual(new["ProgramArguments"][0], str(self.home / "launcher-venv" / "bin" / "python"))
        self.assertTrue((self.home / "launchagent.plist.pre-update").is_file())
        self.assertEqual((self.home / "launcher.py").read_bytes(), LAUNCHER_PY.read_bytes())
        up._restore_support_files()
        self.assertEqual(plistlib.loads(plist.read_bytes()), old)
        self.assertFalse((self.home / "launcher.py").exists())  # it did not exist before the update

    def test_broken_new_launcher_is_not_installed(self):
        lay = update.Layout(self.home, self.data, 5199, windows=False)
        (self.home / "releases" / self.tag / "installer" / "launcher.py").write_text("def broken(:\n")
        (self.home / "launcher.py").write_text("# the working launcher\n")
        up = update.Updater(layout=lay, source=FolderSource({}), restarter=FakeLauncher(lay, self.tmp, self.tmp))
        up._swap_support_files(self.tag)
        self.assertEqual((self.home / "launcher.py").read_text(), "# the working launcher\n")


if __name__ == "__main__":
    unittest.main()
