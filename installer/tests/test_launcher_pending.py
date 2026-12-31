"""29 Dec 2026 (Windows pipeline audit G3): the launcher finishes or undoes an update that was killed half way.

updater/update.py leaves <install>/update-pending.json while it switches versions. At its start the launcher looks at
it (only when no updater holds update.lock and the marker's writer is gone) and either starts the new version and, once
it is healthy, runs `update.py --finish-pending`, or runs `update.py --restore-pending` (old version back, data
restored from the update's backup) before starting the app. Real launcher process, real update.py, stub app releases
on a test port, an install root with a space and non-ASCII letters."""
from __future__ import annotations

import json
import shutil
import subprocess
import sys
import time
import unittest
from pathlib import Path

import support as S
import launcher as L

UPDATE_PY = S.REPO_ROOT / "updater" / "update.py"


class PendingActionTests(unittest.TestCase):
    def test_decisions(self):
        p = {"from": "v1.0.0", "to": "v1.1.0"}
        cases = [
            (dict(p, phase="switched"), "v1.1.0", "trial"),
            (dict(p, phase="recovering"), "v1.1.0", "restore"),
            (dict(p, phase="stopping"), "v1.1.0", "restore"),
            (dict(p, phase="stopping"), "v1.0.0", "drop"),
            (dict(p, phase="switched"), "v1.0.0", "restore"),  # launcher files may have been swapped already
            (dict(p, phase="recovering"), "v1.0.0", "restore"),
            (dict(p, phase="switched"), "v0.9.0", "drop"),
            (dict(p, phase="switched"), None, "drop"),
        ]
        for pending, current, want in cases:
            with self.subTest(pending=pending, current=current):
                self.assertEqual(L.pending_action(pending, current)[0], want)
        # the installer ran after the marker was written (a repair): its result wins
        self.assertEqual(L.pending_action(dict(p, phase="switched"), "v1.1.0", 100.0, 200.0)[0], "drop")
        self.assertEqual(L.pending_action(dict(p, phase="switched"), "v1.1.0", 200.0, 100.0)[0], "trial")

    def test_updater_command_is_a_list_with_the_install_root_intact(self):
        root = Path("C:/Users/First Last/AppData/Local/Scalefox Tëst")
        cmd = L.updater_command(root, "--restore-pending")
        self.assertEqual(cmd[1:], [str(root / "update.py"), "--restore-pending", "--json", "--quiet"])


class PendingLauncherTests(unittest.TestCase):
    def setUp(self):
        self.root = S.make_tmp("pending-")
        self.port = S.free_port()
        self.home = self.root / "Scalefox Tëst Ü"
        self.env = S.make_env(self.root, self.port, SCALEFOX_HOME=str(self.home))
        self.data = Path(self.env["SCALEFOX_DATA_DIR"])
        for version in ("1.0.0", "1.1.0"):
            S.write_release_files(self.home / "releases" / f"v{version}", version)
            subprocess.run([sys.executable, "-m", "venv", "--without-pip", str(self.home / f"venv-v{version}")],
                           check=True)
        (self.data / "run").mkdir(parents=True, exist_ok=True)
        shutil.copy2(str(UPDATE_PY), str(self.home / "update.py"))
        self.U = S.load_updater()
        (self.data / "accounts.json").write_text('{"accounts": "before the update"}', encoding="utf-8")
        (self.data / "db").mkdir(exist_ok=True)
        (self.data / "db" / "orders.json").write_text("[1, 2]", encoding="utf-8")
        lay = self.U.Layout(self.home, self.data, self.port, windows=S.IS_WIN)
        self.backup = self.U.make_backup(lay, "v1.0.0", "v1.1.0", lambda *a, **k: None)
        self.procs = []

    def tearDown(self):
        for p in self.procs:
            if p.poll() is None:
                p.kill()
                p.wait(10)
        S.stop_all(self.env)
        S.cleanup_tmp(self.root)

    def dead_pid(self) -> int:
        proc = subprocess.Popen([sys.executable, "-c", "pass"])
        proc.wait(30)
        return proc.pid

    def write_marker(self, phase: str, current: str) -> Path:
        S.point_current(self.home, current)
        marker = self.home / "update-pending.json"
        marker.write_text(json.dumps({"schema": 1, "from": "v1.0.0", "to": "v1.1.0", "previous": None,
                                      "backup": str(self.backup), "phase": phase, "pid": self.dead_pid(),
                                      "support_backups": {}}), encoding="utf-8")
        return marker

    def start_launcher(self):
        p = subprocess.Popen([sys.executable, str(S.LAUNCHER_PY)], env=self.env, stdin=subprocess.DEVNULL,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.procs.append(p)
        return p

    def log(self):
        return S.tail(self.data / "logs" / "launcher.log", 200)

    def healthy_version(self):
        status, body = S.get_health(self.port)
        return body.get("version") if status == 200 else None

    def wait_version(self, version, timeout=60):
        got = S.wait_for(lambda: self.healthy_version() == version, timeout)
        self.assertTrue(got, f"app {version} never healthy\n{self.log()}\nAPP LOG:\n"
                             f"{S.tail(self.data / 'logs' / 'app.log')}\nUPDATE LOG:\n"
                             f"{S.tail(self.data / 'logs' / 'update.log')}")

    def test_new_version_that_does_not_start_is_undone_and_data_restored(self):
        (self.home / "releases" / "v1.1.0" / "sale-fox-backend-main" / "app.py").write_text(
            "import sys\nsys.exit(3)\n", encoding="utf-8")
        marker = self.write_marker("switched", "v1.1.0")
        (self.data / "accounts.json").write_text('{"accounts": "migrated by v1.1.0"}', encoding="utf-8")
        self.start_launcher()
        self.wait_version("1.0.0")
        self.assertFalse(marker.exists())
        self.assertEqual(S.current_ref(self.home), "releases/v1.0.0")
        self.assertEqual((self.data / "accounts.json").read_text(encoding="utf-8"), '{"accounts": "before the update"}')
        self.assertFalse((self.home / "releases" / "v1.1.0").exists())
        log = self.log()
        self.assertIn("interrupted update found: v1.0.0 -> v1.1.0, stopped at 'switched'", log)
        self.assertIn("undoing the interrupted update v1.0.0 -> v1.1.0 (v1.1.0 did not start (app exited with code 3))",
                      log)
        self.assertIn("interrupted update undone", log)
        status = json.loads((self.home / "update_status.json").read_text(encoding="utf-8"))
        self.assertEqual(status["state"], "failed")
        self.assertTrue(status["result"]["rolled_back"])
        self.assertIn("interrupted update v1.0.0 -> v1.1.0 undone", S.tail(self.data / "logs" / "update.log"))

    def test_new_version_that_starts_healthy_is_finished(self):
        marker = self.write_marker("switched", "v1.1.0")
        self.start_launcher()
        self.wait_version("1.1.0")
        self.assertTrue(S.wait_for(lambda: not marker.exists(), 60), self.log())
        state = json.loads((self.home / "update_state.json").read_text(encoding="utf-8"))
        self.assertEqual((state["current"], state["previous"]), ("v1.1.0", "v1.0.0"))
        self.assertEqual((self.home / "VERSION").read_text(encoding="utf-8").strip(), "v1.1.0")
        # 31 Dec 2026 (v1.0.12 release run, windows-latest): the launcher writes this line just after it removes the
        # marker; read at once, a slow runner saw the log one line short (the update itself had finished). Wait for it.
        S.wait_for(lambda: "interrupted update to v1.1.0 finished" in self.log(), 30)
        self.assertIn("interrupted update to v1.1.0 finished", self.log())

    def test_switch_that_never_happened_is_dropped(self):
        marker = self.write_marker("stopping", "v1.0.0")
        self.start_launcher()
        self.wait_version("1.0.0")
        self.assertFalse(marker.exists())
        self.assertIn("removed the interrupted-update marker", self.log())

    def test_marker_of_a_running_update_is_left_alone(self):
        marker = self.write_marker("switched", "v1.1.0")
        holder = subprocess.Popen(
            [sys.executable, "-c", "import sys, time; sys.path.insert(0, sys.argv[1]); import update; "
             "lock = update.FileLock(update.Path(sys.argv[2])).acquire(); print('locked', flush=True); "
             "time.sleep(120)", str(UPDATE_PY.parent), str(self.home / "update.lock")],
            stdout=subprocess.PIPE, text=True)
        self.procs.append(holder)
        self.addCleanup(holder.stdout.close)
        self.assertEqual(holder.stdout.readline().strip(), "locked")
        self.assertFalse(L.update_lock_free(self.home))
        self.start_launcher()
        self.wait_version("1.1.0")
        time.sleep(1)
        self.assertTrue(marker.exists())
        self.assertIn("in progress (update.lock held or its updater still runs); leaving it to the updater", self.log())
        holder.kill()
        holder.wait(10)
        self.assertTrue(S.wait_for(lambda: L.update_lock_free(self.home), 10))


if __name__ == "__main__":
    unittest.main()
