"""Updater tests. Run from the updater folder:  python -m unittest discover -s tests -v"""
from __future__ import annotations

import contextlib
import io
import json
import os
import random
import shutil
import socket
import sqlite3
import subprocess
import sys
import tarfile
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
from helpers import (REPO_DIR, TMP_ROOT, TOKEN, UPDATER_DIR, FakeInstaller, UpdaterTestCase, setUpModule,  # noqa: F401
                     snapshot, tearDownModule, update)
from helpers import IS_WIN, load_launcher, make_venv_python, pid_alive  # noqa: E402


class CheckTests(UpdaterTestCase):
    def test_check_reports_latest_release(self):
        self.install("v1.0.0")
        res = self.updater().check()
        self.assertEqual(res["current"], "v1.0.0")
        self.assertEqual(res["latest"], "v1.1.0")  # v1.2.0-broken / v1.3.0-livefail are pre-releases
        self.assertTrue(res["update_available"])
        self.assertEqual(self.updater().check(allow_prerelease=True)["latest"], "v1.4.1-markfail")

    def test_cli_check_and_status(self):
        self.install("v1.0.0")
        out = subprocess.run([sys.executable, str(UPDATER_DIR / "update.py"), "--check", "--repo", str(REPO_DIR),
                              "--json"], capture_output=True, text=True, timeout=60, env=dict(os.environ))
        self.assertEqual(out.returncode, 0, out.stderr)
        res = json.loads(out.stdout)
        self.assertEqual((res["current"], res["latest"], res["update_available"]), ("v1.0.0", "v1.1.0", True))
        out = subprocess.run([sys.executable, str(UPDATER_DIR / "update.py"), "--status", "--json"],
                             capture_output=True, text=True, timeout=60, env=dict(os.environ))
        self.assertEqual(out.returncode, 0, out.stderr)
        st = json.loads(out.stdout)
        self.assertEqual(st["current"], "v1.0.0")
        self.assertFalse(st["update_running"])
        self.assertEqual(st["port"], self.port)

    def test_tag_ordering(self):
        self.assertTrue(update.is_newer("v1.10.0", "v1.9.9"))
        self.assertTrue(update.is_newer("v1.2.0", "v1.2.0-rc1"))
        self.assertFalse(update.is_newer("v1.2.0-rc1", "v1.2.0"))
        self.assertFalse(update.is_newer("nightly", "v1.0.0"))
        self.assertEqual(update.pick_latest(["v1.0.0", "v2.0.0-rc1", "junk", "v1.4.2"]), "v1.4.2")


class UpdateSuccessTests(UpdaterTestCase):
    def test_update_success_keeps_data_and_switches(self):
        self.install("v1.0.0")
        before = snapshot(self.data)
        top_before = sorted(p.name for p in self.data.iterdir())
        steps = []
        res = self.updater(progress_cb=lambda step, pct, msg: steps.append((step, pct))).apply()
        self.assertTrue(res["ok"], res)
        self.assertTrue(res["changed"])
        self.assertEqual((res["from"], res["to"]), ("v1.0.0", "v1.1.0"))
        # switched
        self.assertEqual(self.layout.current_tag(), "v1.1.0")
        if self.layout.windows:
            self.assertEqual(self.layout.current_txt.read_text().strip(), "v1.1.0")
            self.assertFalse(os.path.lexists(str(self.layout.current_link)))
        else:
            self.assertTrue(self.layout.current_link.is_symlink())
            self.assertEqual(os.readlink(str(self.layout.current_link)), os.path.join("releases", "v1.1.0"))
        self.assertEqual(self.layout.version_file.read_text().strip(), "v1.1.0")
        self.assertEqual(self.live_version(), (200, "v1.1.0"))
        self.assertEqual(json.loads(self.layout.state_file.read_text())["previous"], "v1.0.0")
        # data root: byte-identical, nothing new except backups/ (+ logs/ which existed)
        self.assertEqual(snapshot(self.data), before)
        self.assertEqual(sorted(set(p.name for p in self.data.iterdir()) - set(top_before)), ["backups"]
                         if "backups" not in top_before else [])
        # backup: verified, chrome profiles listed not copied, logs not copied
        backup = Path(res["backup"])
        count, size = update.verify_backup(backup)
        man = json.loads((backup / "manifest.json").read_text())
        self.assertEqual(man["chrome_profiles"], ["amazon/account_1", "croma/account_8"])
        self.assertEqual((man["from_version"], man["to_version"]), ("v1.0.0", "v1.1.0"))
        paths = {e["path"] for e in man["files"]}
        self.assertFalse(any(p.startswith(("chrome-profiles/", "logs/", "backups/")) for p in paths))
        self.assertTrue({"accounts.json", "db/salefox.sqlite3", "cards/cards.json", "api_token"} <= paths)
        self.assertEqual(count, len(before) - 2)  # everything except the 2 chrome-profile files
        # order of steps, log, status file, clean-up
        names = [s for s, _ in steps]
        for a, b in zip(["busy", "backup", "fetch", "install", "selftest", "switch", "health"],
                        ["backup", "fetch", "install", "selftest", "switch", "health", None]):
            if b:
                self.assertLess(names.index(a), names.index(b), names)
        log = (self.data / "logs" / "update.log").read_text()
        self.assertIn("RESULT ok", log)
        self.assertNotIn(TOKEN, log)
        self.assertEqual(json.loads(self.layout.status_file.read_text())["state"], "ok")
        self.assertFalse((self.home / "selftest").exists())
        self.assertEqual(sorted(p.name for p in self.layout.releases.iterdir()), ["v1.0.0", "v1.1.0"])
        # second press: nothing to do
        again = self.updater().apply()
        self.assertTrue(again["ok"])
        self.assertFalse(again["changed"])
        self.assertIn("up to date", again["message"])

    def test_release_pruning_keeps_last_two(self):
        self.install("v1.0.0")
        self.assertTrue(self.updater().apply(target_tag="v1.0.1")["ok"])
        self.assertTrue(self.updater().apply()["ok"])  # -> v1.1.0
        self.assertEqual(sorted(p.name for p in self.layout.releases.iterdir()), ["v1.0.1", "v1.1.0"])
        self.assertEqual(sorted(p.name for p in self.home.glob("venv-*")), ["venv-v1.0.1", "venv-v1.1.0"])
        self.assertEqual(json.loads(self.layout.state_file.read_text())["previous"], "v1.0.1")
        self.assertEqual(len(update.backup_dirs(self.layout)), 3)


class BusyTests(UpdaterTestCase):
    def test_busy_refusal_changes_nothing(self):
        self.install("v1.0.0")
        backups = len(update.backup_dirs(self.layout))
        cases = [({"croma": "awaiting_otp"}, "Croma is awaiting_otp"),
                 ({"amazon": "running"}, "Amazon is running"),
                 ({"vivo": "starting"}, "vivo is starting"),
                 ({"flipkart": "awaiting_upi_qr"}, "Flipkart is awaiting_upi_qr"),
                 ({"jiomart:upi": {"state": "waiting"}}, "JioMart is waiting for a bank / UPI payment"),
                 ({"reliance:bulk": "paused"}, "Reliance Digital bulk purchase is paused"),
                 ({"_token": "some-other-key"}, "refused the local admin key")]
        for mapping, expected in cases:
            with self.subTest(mapping=mapping):
                self.set_status(mapping)
                events = len(self.launcher.events)
                res = self.updater().apply()
                self.assertFalse(res["ok"])
                self.assertTrue(res["refused"])
                self.assertEqual(res["step"], "busy")
                self.assertIn(expected, res["reason"])
                self.assertEqual(self.layout.current_tag(), "v1.0.0")
                self.assertFalse(self.layout.release_dir("v1.1.0").exists())
                self.assertEqual(len(update.backup_dirs(self.layout)), backups)
                self.assertEqual(len(self.launcher.events), events)  # app never stopped
        self.set_status({})
        self.assertTrue(self.updater().apply()["ok"])

    def test_idle_states_are_not_busy(self):
        self.install("v1.0.0")
        self.set_status({"amazon": "idle", "croma": "completed", "flipkart": "error", "apple": "stopped"})
        self.assertEqual(self.updater().busy_reasons(), [])


class FailureTests(UpdaterTestCase):
    def test_failed_selftest_leaves_running_version_and_data(self):
        self.install("v1.0.0")
        self.assertTrue(self.updater().apply()["ok"])  # v1.1.0, previous v1.0.0
        before = snapshot(self.data)
        events = len(self.launcher.events)
        res = self.updater().apply(target_tag="v1.2.0-broken")
        self.assertFalse(res["ok"])
        self.assertEqual(res["step"], "selftest")
        self.assertIn("deliberate import failure", res["reason"])
        self.assertIn("running version was not touched", res["reason"])
        self.assertEqual(self.layout.current_tag(), "v1.1.0")
        self.assertEqual(self.live_version(), (200, "v1.1.0"))
        self.assertEqual(len(self.launcher.events), events)  # live app never stopped
        self.assertEqual(snapshot(self.data), before)
        self.assertFalse(self.layout.release_dir("v1.2.0-broken").exists())
        self.assertFalse(self.layout.venv_dir("v1.2.0-broken").exists())
        self.assertTrue(self.layout.release_dir("v1.0.0").exists())  # rollback target still kept
        self.assertEqual(json.loads(self.layout.status_file.read_text())["state"], "failed")
        self.assertIn("RESULT failed", (self.data / "logs" / "update.log").read_text())

    def test_failed_install_is_reported(self):
        self.install("v1.0.0")
        res = self.updater(installer=FakeInstaller(fail_for={"v1.1.0"})).apply()
        self.assertFalse(res["ok"])
        self.assertEqual(res["step"], "install")
        self.assertIn("fake installer failure", res["reason"])
        self.assertEqual(self.layout.current_tag(), "v1.0.0")

    def test_failed_live_health_rolls_back_and_restores_data(self):
        self.install("v1.0.0")
        self.assertTrue(self.updater().apply()["ok"])  # v1.1.0
        before = snapshot(self.data)
        res = self.updater(live_health_timeout=6).apply(target_tag="v1.3.0-livefail")
        self.assertFalse(res["ok"])
        self.assertEqual(res["step"], "health")
        self.assertIn("HTTP 500", res["reason"])
        self.assertTrue(res["rolled_back"], res)
        self.assertIn("v1.1.0 is running again", res["recovery"])
        self.assertEqual(self.layout.current_tag(), "v1.1.0")
        self.assertEqual(self.live_version(), (200, "v1.1.0"))
        self.assertEqual(self.layout.version_file.read_text().strip(), "v1.1.0")
        self.assertEqual(json.loads(self.layout.state_file.read_text())["previous"], "v1.0.0")
        # the failed version rewrote accounts.json and added a file: both undone, its files kept aside
        self.assertEqual(snapshot(self.data), before)
        quarantine = list(Path(res["backup"]).glob("replaced-*"))
        self.assertEqual(len(quarantine), 1)
        self.assertIn("migrated_by", (quarantine[0] / "accounts.json").read_text())
        self.assertTrue((quarantine[0] / "db" / "added_by_new_version.json").exists())
        self.assertFalse(self.layout.release_dir("v1.3.0-livefail").exists())
        con = sqlite3.connect(str(self.data / "db" / "salefox.sqlite3"))
        self.assertEqual(con.execute("SELECT COUNT(*) FROM orders").fetchone()[0], 2)
        con.close()


class StopFailureTests(UpdaterTestCase):
    def test_old_app_that_will_not_stop_means_nothing_switched(self):
        self.install("v1.0.0")
        before = snapshot(self.data)
        real_stop = self.launcher.stop
        self.launcher.stop = lambda port: self.launcher.events.append(("stop-ignored", port))
        try:
            res = self.updater(stop_timeout=1).apply()
        finally:
            self.launcher.stop = real_stop
        self.assertFalse(res["ok"])
        self.assertEqual(res["step"], "restart")
        self.assertIn("did not stop", res["reason"])
        self.assertIn("Nothing was switched", res["message"])
        self.assertEqual(self.layout.current_tag(), "v1.0.0")
        self.assertEqual(self.live_version(), (200, "v1.0.0"))
        self.assertEqual(snapshot(self.data), before)
        self.assertFalse(self.layout.release_dir("v1.1.0").exists())

    def test_non_release_tag_refused(self):
        self.install("v1.0.0")
        res = self.updater().apply(target_tag="../../etc")
        self.assertFalse(res["ok"])
        self.assertEqual(res["step"], "check")


class SmokeTests(UpdaterTestCase):
    def test_passing_smoke_module_runs_in_sandbox(self):
        self.install("v1.0.0")
        log = (self.data / "logs" / "update.log").read_text()
        self.assertIn("smoke tests (1 modules: test_smoke_ok)", log)

    def test_failing_smoke_blocks_update_for_both_markers(self):
        self.install("v1.0.0")
        before = snapshot(self.data)
        for tag, text in (("v1.4.0-smokefail", "deliberate smoke failure"),
                          ("v1.4.1-markfail", "deliberate mark.smoke failure")):
            with self.subTest(tag=tag):
                res = self.updater().apply(target_tag=tag)
                self.assertFalse(res["ok"])
                self.assertEqual(res["step"], "selftest")
                self.assertIn("smoke tests failed", res["reason"])
                self.assertIn(text, res["reason"])
                self.assertEqual(self.layout.current_tag(), "v1.0.0")
                self.assertFalse(self.layout.release_dir(tag).exists())
        self.assertEqual(snapshot(self.data), before)
        self.assertEqual(self.live_version(), (200, "v1.0.0"))

    def test_selection_rule_matches_ci(self):
        d = self.tmp / "app"
        (d / "tests").mkdir(parents=True)
        files = {"test_a.py": "@pytest.mark.smoke\ndef test(): pass\n",
                 "test_b.py": "import unittest\nSMOKE = True\n",
                 "test_c.py": "SMOKE=True  # spaces optional\n",
                 "test_d.py": "SMOKE = False\n",
                 "test_e.py": "class X:\n    SMOKE = True\n",  # indented: not a module line
                 "test_f.py": "NOSMOKE = True\nmark.smokey = 1\n",
                 "helper.py": "SMOKE = True\n"}  # not test_*.py
        for name, body in files.items():
            (d / name).write_text(body)
        (d / "tests" / "test_g.py").write_text("SMOKE = True\n")  # CI only looks at the top level
        self.assertEqual(update.Updater._smoke_files(d), ["test_a", "test_b", "test_c"])
        ci = UPDATER_DIR.parent / ".github" / "workflows" / "support" / "run_tests.py"
        if ci.exists():  # read as text: same regex as CI
            import re
            m = re.search(r'^SMOKE_MARK = re\.compile\((r".*?"), re\.M\)', ci.read_text(), re.M)
            self.assertIsNotNone(m, "run_tests.py no longer defines SMOKE_MARK the expected way")
            self.assertEqual(eval(m.group(1)), update.SMOKE_MARK.pattern)  # noqa: S307 - a string literal


class PortTests(UpdaterTestCase):
    def write_settings(self, port):
        (self.data / "settings.json").write_text(json.dumps({"schema_version": 1, "port": port}))

    def test_precedence(self):
        self.write_settings(6123)
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("SCALEFOX_PORT", None)
            self.assertEqual(update.Layout(self.home, self.data).port, 6123)          # settings.json
            self.assertEqual(update.Layout(self.home, self.data, 6555).port, 6555)    # explicit wins
            os.environ["SCALEFOX_PORT"] = "6200"
            self.assertEqual(update.Layout(self.home, self.data).port, 6200)          # env over settings
            self.assertEqual(update.Layout(self.home, self.data, "6556").port, 6556)  # explicit over env
            del os.environ["SCALEFOX_PORT"]
            for bad in ("abc", 70000, 0, None):
                self.write_settings(bad)
                self.assertEqual(update.Layout(self.home, self.data).port, 5077, bad)
            (self.data / "settings.json").write_text("not json")
            self.assertEqual(update.Layout(self.home, self.data).port, 5077)
            (self.data / "settings.json").unlink()
            self.assertEqual(update.Layout(self.home, self.data).port, 5077)
            with self.assertRaises(update.UpdateError):
                update.Layout(self.home, self.data, "nope")

    def test_custom_port_from_settings_used_for_update(self):
        self.write_settings(self.port)
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("SCALEFOX_PORT", None)
            self.layout = update.Layout(self.home, self.data)  # no port given anywhere but settings.json
            self.assertEqual(self.layout.port, self.port)
            self.launcher.layout = self.layout
            self.install("v1.0.0")
            self.set_status({"amazon": "awaiting_otp"})  # busy check really asks the custom port
            self.assertIn("Amazon is awaiting_otp", self.updater().apply()["reason"])
            self.set_status({})
            res = self.updater().apply()
            self.assertTrue(res["ok"], res)
            self.assertEqual(self.live_version(), (200, "v1.1.0"))

    def test_cli_port_sources(self):
        self.write_settings(6123)
        env = {k: v for k, v in os.environ.items() if k != "SCALEFOX_PORT"}
        cmd = [sys.executable, str(UPDATER_DIR / "update.py"), "--status", "--json"]
        out = subprocess.run(cmd, capture_output=True, text=True, timeout=60, env=env)
        self.assertEqual(json.loads(out.stdout)["port"], 6123, out.stderr)
        out = subprocess.run(cmd + ["--port", "6999"], capture_output=True, text=True, timeout=60, env=env)
        self.assertEqual(json.loads(out.stdout)["port"], 6999, out.stderr)
        out = subprocess.run(cmd, capture_output=True, text=True, timeout=60, env=dict(env, SCALEFOX_PORT="6200"))
        self.assertEqual(json.loads(out.stdout)["port"], 6200, out.stderr)


class RollbackTests(UpdaterTestCase):
    def test_manual_rollback(self):
        self.install("v1.0.0")
        self.assertTrue(self.updater().apply()["ok"])
        before = snapshot(self.data)
        res = self.updater().rollback()
        self.assertTrue(res["ok"], res)
        self.assertEqual((res["from"], res["to"]), ("v1.1.0", "v1.0.0"))
        self.assertEqual(self.layout.current_tag(), "v1.0.0")
        self.assertEqual(self.live_version(), (200, "v1.0.0"))
        self.assertEqual(self.layout.version_file.read_text().strip(), "v1.0.0")
        self.assertEqual(json.loads(self.layout.state_file.read_text())["previous"], "v1.1.0")
        self.assertEqual(snapshot(self.data), before)  # rollback is code only
        self.assertEqual(self.updater().rollback()["to"], "v1.1.0")  # and forward again
        self.assertEqual(self.live_version(), (200, "v1.1.0"))

    def test_rollback_refusals(self):
        self.install("v1.0.0")
        res = self.updater().rollback()
        self.assertTrue(res["refused"])
        self.assertIn("no earlier version", res["reason"])
        self.assertTrue(self.updater().apply()["ok"])
        self.set_status({"samsung": "awaiting_bank"})
        res = self.updater().rollback()
        self.assertTrue(res["refused"])
        self.assertIn("Samsung is awaiting_bank", res["reason"])
        self.assertEqual(self.layout.current_tag(), "v1.1.0")


class LockTests(UpdaterTestCase):
    def test_two_updates_never_overlap(self):
        self.install("v1.0.0")
        code = ("import sys, time; sys.path.insert(0, sys.argv[1]); import update; from pathlib import Path; "
                "held = update.FileLock(Path(sys.argv[2])).acquire(); print('locked', flush=True); time.sleep(60)")
        holder = subprocess.Popen([sys.executable, "-c", code, str(UPDATER_DIR), str(self.layout.lock_file)],
                                  stdout=subprocess.PIPE, text=True)
        try:
            self.assertEqual(holder.stdout.readline().strip(), "locked")
            res = self.updater().apply()
            self.assertTrue(res["refused"])
            self.assertEqual(res["step"], "lock")
            self.assertIn(f"pid {holder.pid}", res["reason"])
            self.assertTrue(self.updater().rollback()["refused"])
            self.assertTrue(self.updater().status()["update_running"])
            self.assertEqual(self.layout.current_tag(), "v1.0.0")
            self.assertFalse(self.layout.release_dir("v1.1.0").exists())
        finally:
            holder.kill()
            holder.wait()
            holder.stdout.close()
        # a short-lived holder (e.g. a UI status probe) is waited for instead of refusing the update
        brief = update.FileLock(self.layout.lock_file).acquire()
        import threading
        threading.Timer(0.5, brief.release).start()
        update.FileLock(self.layout.lock_file).acquire(wait=2.0).release()
        # the OS dropped the lock with the dead process: no stale lock
        self.assertFalse(self.updater().status()["update_running"])
        self.assertTrue(self.updater().apply()["ok"])


class BackupTests(UpdaterTestCase):
    def log(self, *_a, **_k):
        pass

    def test_backup_pruning_keeps_last_five_and_foreign_folders(self):
        foreign = self.layout.backups / "my own copy"
        foreign.mkdir(parents=True)
        (foreign / "note.txt").write_text("keep me")
        made = [update.make_backup(self.layout, "v1.0.0", "v1.1.0", self.log).name for _ in range(7)]
        self.assertEqual(made, sorted(made))  # name order == time order, even within one second
        removed = update.prune_backups(self.layout, 5, self.log)
        self.assertEqual(removed, made[:2])
        self.assertEqual([p.name for p in update.backup_dirs(self.layout)], made[2:])
        self.assertTrue((foreign / "note.txt").exists())

    def test_backup_verification_detects_damage(self):
        for damage in ("modify", "extra", "missing"):
            with self.subTest(damage=damage):
                b = update.make_backup(self.layout, None, None, self.log)
                update.verify_backup(b)
                target = b / "data" / "settings.json"
                if damage == "modify":
                    target.write_text(target.read_text().replace("light", "dark!"))
                elif damage == "extra":
                    (b / "data" / "intruder.txt").write_text("x")
                else:
                    target.unlink()
                with self.assertRaises(update.UpdateError) as ctx:
                    update.verify_backup(b)
                self.assertEqual(ctx.exception.step, "backup-verify")

    def test_restore_puts_data_back_and_never_deletes(self):
        original = snapshot(self.data)
        b = update.make_backup(self.layout, "v1.0.0", "v1.1.0", self.log)
        (self.data / "accounts.json").write_text("{\"broken\": true}")
        (self.data / "settings.json").unlink()
        (self.data / "db" / "new_table.json").write_text("{}")
        con = sqlite3.connect(str(self.data / "db" / "salefox.sqlite3"))
        con.execute("INSERT INTO orders (store, amount) VALUES ('flipkart', 1)")
        con.commit()
        con.close()
        prof_new = self.data / "chrome-profiles" / "amazon" / "account_1" / "Default" / "History"
        prof_new.write_bytes(b"history")  # Chrome profiles are never part of backup/restore
        (self.data / "logs" / "app.log").write_text("more log\n")
        info = update.restore_backup(self.layout, b, self.log)
        expected = dict(original)
        expected["chrome-profiles/amazon/account_1/Default/History"] = snapshot(self.data)[
            "chrome-profiles/amazon/account_1/Default/History"]
        self.assertEqual(snapshot(self.data), expected)
        self.assertEqual(sorted(info["moved_aside"]), ["accounts.json", "db/new_table.json", "db/salefox.sqlite3"])
        q = Path(info["quarantine"])
        self.assertEqual((q / "accounts.json").read_text(), "{\"broken\": true}")
        self.assertEqual((self.data / "logs" / "app.log").read_text(), "more log\n")
        con = sqlite3.connect(str(self.data / "db" / "salefox.sqlite3"))
        self.assertEqual(con.execute("SELECT COUNT(*) FROM orders").fetchone()[0], 2)
        con.close()

    def test_symlinks_are_listed_not_followed(self):
        outside = self.tmp / "outside.txt"
        outside.write_text("secret elsewhere")
        try:
            os.symlink(str(outside), str(self.data / "link.txt"))
        except OSError as exc:  # Windows without the symlink right (not admin, no developer mode)
            self.skipTest(f"cannot create a symlink here: {exc}")
        b = update.make_backup(self.layout, None, None, self.log)
        man = json.loads((b / "manifest.json").read_text())
        self.assertIn("link.txt", man["skipped"])
        self.assertFalse((b / "data" / "link.txt").exists())

    def test_data_root_write_guard(self):
        for bad in (self.data / "accounts.json", self.data / "db" / "x", self.data):
            with self.assertRaises(update.UpdateError):
                update._guard_data_write(self.layout, bad)
        update._guard_data_write(self.layout, self.data / "backups" / "x")
        update._guard_data_write(self.layout, self.data / "logs" / "update.log")
        update._guard_data_write(self.layout, self.data / "accounts.json", restoring=True)
        update._guard_data_write(self.layout, self.home / "releases" / "x")
        with self.assertRaises(update.UpdateError):
            update.Layout(self.data / "inner", self.data, self.port)


class LiveSqliteBackupTests(UpdaterTestCase):
    """Windows audit P1-9: an open WAL database (recent rows only in <db>-wal, -shm locked on Windows) is backed up
    with the sqlite3 backup API into one consistent file; its -wal / -shm are not copied."""

    def log(self, *_a, **_k):
        pass

    def open_live_db(self):
        db = self.data / "db" / "live.sqlite3"
        con = sqlite3.connect(str(db))
        self.addCleanup(con.close)
        con.execute("PRAGMA journal_mode=WAL")
        con.execute("PRAGMA wal_autocheckpoint=0")  # keep the rows in the -wal file, like a busy app
        con.execute("CREATE TABLE t (id INTEGER PRIMARY KEY, v TEXT)")
        con.executemany("INSERT INTO t (v) VALUES (?)", [(f"row {i}",) for i in range(50)])
        con.commit()
        self.assertTrue((self.data / "db" / "live.sqlite3-wal").exists())
        self.assertTrue((self.data / "db" / "live.sqlite3-shm").exists())
        return db, con

    def rows(self, path):
        con = sqlite3.connect(str(path))
        try:
            return con.execute("SELECT COUNT(*) FROM t").fetchone()[0]
        finally:
            con.close()

    def test_open_wal_database_is_backed_up_consistently(self):
        db, con = self.open_live_db()
        b = update.make_backup(self.layout, "v1.0.0", "v1.1.0", self.log)
        man = json.loads((b / "manifest.json").read_text())
        self.assertEqual(man["sqlite_backup_api"], ["db/live.sqlite3"])
        self.assertEqual(man["sqlite_sidecars_not_copied"], ["db/live.sqlite3-shm", "db/live.sqlite3-wal"])
        copied = b / "data" / "db" / "live.sqlite3"
        self.assertFalse((b / "data" / "db" / "live.sqlite3-wal").exists())
        self.assertFalse((b / "data" / "db" / "live.sqlite3-shm").exists())
        self.assertEqual(update.verify_backup(b)[0], man["file_count"])
        # a quiet database without -wal/-shm is still a plain byte copy
        self.assertIn("db/salefox.sqlite3", [e["path"] for e in man["files"]])
        self.assertEqual(self.rows(copied), 50)  # rows that only lived in the -wal are in the backup
        self.assertEqual(sorted(p.name for p in copied.parent.iterdir() if p.name.startswith("live")),
                         ["live.sqlite3"], "one self-contained file, no sidecars left in the backup")

        # the failed version damages the db; restore brings the backup back and moves the sidecars aside
        con.execute("DELETE FROM t")
        con.commit()
        con.close()
        info = update.restore_backup(self.layout, b, self.log)
        self.assertIn("db/live.sqlite3", info["restored"])
        self.assertEqual(self.rows(db), 50)

    def test_unreadable_file_is_a_backup_error_not_a_crash(self):
        with mock.patch.object(update.shutil, "copy2", side_effect=PermissionError(13, "sharing violation")), \
                mock.patch.object(update.time, "sleep"):
            with self.assertRaises(update.UpdateError) as cm:
                update.make_backup(self.layout, None, None, self.log)
        self.assertEqual(cm.exception.step, "backup")
        self.assertIn("could not be read", cm.exception.reason)
        self.assertEqual(update.backup_dirs(self.layout), [])

    def test_restore_retries_a_briefly_held_file_on_windows(self):
        calls = []

        def flaky(src, dst):
            calls.append(src)
            if len(calls) < 3:
                raise PermissionError(32, "being used by another process")
            return "ok"

        with mock.patch.object(update.os, "name", "nt"), mock.patch.object(update.time, "sleep"):
            self.assertEqual(update._retry_os(flaky, "a", "b"), "ok")
        self.assertEqual(len(calls), 3)
        with mock.patch.object(update.os, "name", "posix"):
            with self.assertRaises(PermissionError):
                update._retry_os(lambda: (_ for _ in ()).throw(PermissionError(13, "x")))


class NoConsoleWindowTests(unittest.TestCase):
    """Windows audit P1-1: the detached in-app updater must not open console windows for its children."""

    def test_children_get_create_no_window_on_windows(self):
        with mock.patch.object(update.os, "name", "nt"), mock.patch.object(update.subprocess, "run") as run:
            update.run_cmd(["schtasks", "/Query"])
        self.assertEqual(run.call_args.kwargs["creationflags"], update.CREATE_NO_WINDOW)
        self.assertEqual(run.call_args.kwargs["encoding"], "utf-8")
        with mock.patch.object(update.os, "name", "nt"), \
                mock.patch.object(update.subprocess, "CREATE_NEW_PROCESS_GROUP", 0x200, create=True), \
                mock.patch.object(update.subprocess, "Popen") as popen:
            update._popen_group(["python", "app.py"])
        self.assertEqual(popen.call_args.kwargs["creationflags"], 0x200 | update.CREATE_NO_WINDOW)
        self.assertNotIn("start_new_session", popen.call_args.kwargs)
        source = update.LocalGitSource(REPO_DIR)  # (made before os.name is faked: Path would turn Windows)
        with mock.patch.object(update.os, "name", "nt"), mock.patch.object(update.subprocess, "run") as run:
            run.return_value = subprocess.CompletedProcess([], 0, b"v1.0.0\n", b"")
            source._git("tag")
        self.assertEqual(run.call_args.kwargs["creationflags"], update.CREATE_NO_WINDOW)

    def test_posix_children_are_unchanged(self):
        with mock.patch.object(update.os, "name", "posix"), mock.patch.object(update.subprocess, "run") as run:
            update.run_cmd(["true"])
            self.assertEqual(update.no_window_flags(4), 4)  # inside the fake: on a Windows host os.name is 'nt'
        self.assertNotIn("creationflags", run.call_args.kwargs)

    def test_selftest_env_is_utf8_like_the_app(self):
        lay = update.Layout(Path(tempfile.gettempdir()) / "h", Path(tempfile.gettempdir()) / "d", 5299, windows=True)
        up = update.Updater(layout=lay, source=update.LocalGitSource(REPO_DIR), installer=FakeInstaller(),
                            restarter=mock.Mock())
        env = up._app_env(lay.data, 5299)
        self.assertEqual((env["PYTHONUTF8"], env["PYTHONIOENCODING"]), ("1", "utf-8"))


class WindowsLayoutTests(UpdaterTestCase):
    """The Windows code paths (current.txt, Scripts\\python.exe, schtasks) exercised on this Mac."""
    windows = True

    def test_windows_update_and_rollback_use_current_txt(self):
        self.install("v1.0.0")
        self.assertEqual(self.layout.current_txt.read_text().strip(), "v1.0.0")
        res = self.updater().apply()
        self.assertTrue(res["ok"], res)
        self.assertEqual(self.layout.current_txt.read_text().strip(), "v1.1.0")
        self.assertFalse(os.path.lexists(str(self.layout.current_link)))
        self.assertTrue((self.home / "venv-v1.1.0" / "Scripts" / "python.exe").exists())
        self.assertFalse((self.home / "venv-v1.1.0" / "bin").exists())
        self.assertEqual(self.live_version(), (200, "v1.1.0"))
        self.assertTrue(self.updater().rollback()["ok"])
        self.assertEqual(self.layout.current_txt.read_text().strip(), "v1.0.0")
        self.assertEqual(self.live_version(), (200, "v1.0.0"))

    def test_selftest_kill_tree_keeps_t_on_windows(self):
        """The throwaway self-test app is killed with its whole tree (/T); only the live app stop omits /T."""
        proc = mock.Mock(pid=777)
        proc.poll.return_value = None
        with mock.patch.object(update.os, "name", "nt"), \
                mock.patch.object(update.subprocess, "run") as run:
            update.kill_tree(proc)
        run.assert_called_once_with(["taskkill", "/PID", "777", "/T", "/F"], capture_output=True,
                                    creationflags=update.CREATE_NO_WINDOW)
        proc.wait.assert_called()

    def test_windows_failed_health_switches_current_txt_back(self):
        self.install("v1.1.0")
        res = self.updater(live_health_timeout=5).apply(target_tag="v1.3.0-livefail")
        self.assertTrue(res["rolled_back"], res)
        self.assertEqual(self.layout.current_txt.read_text().strip(), "v1.1.0")

    def test_windows_default_paths(self):
        with mock.patch.dict(os.environ, {"LOCALAPPDATA": "C:\\Users\\u\\AppData\\Local"}):
            for key in ("SCALEFOX_HOME", "SCALEFOX_DATA_DIR", "SCALEFOX_PORT"):
                os.environ.pop(key, None)
            lay = update.Layout(windows=True)
        self.assertEqual(lay.home, Path("C:\\Users\\u\\AppData\\Local") / "Scalefox")
        self.assertEqual(lay.data, Path("C:\\Users\\u\\AppData\\Local") / "ScalefoxData")
        self.assertEqual(lay.port, 5077)
        self.assertTrue(str(lay._python_in(Path("v"))).endswith(os.path.join("Scripts", "python.exe")))

    def test_task_scheduler_restarter_commands(self):
        """Without a layout (no app.pid known): /End, then a listener on the port is stopped only when its command
        line is a python running app.py - graceful taskkill first, then /F, never /T. (Full lifecycle with a
        simulated Windows process table: test_windows_restart.py.)"""
        calls = []
        srv = socket.socket()
        srv.bind(("127.0.0.1", self.port))
        srv.listen(64)
        alive = {4242}

        def runner(cmd, timeout=0, **_kw):
            calls.append(cmd)
            out = ""
            if cmd[0] == "netstat":
                out = (f"  TCP    0.0.0.0:135     0.0.0.0:0   LISTENING   900\n"
                       f"  TCP    127.0.0.1:{self.port}   0.0.0.0:0   LISTENING   4242\n")
            elif cmd[0] == "powershell":
                out = r'"C:\S\venv-v1\Scripts\python.exe" "C:\S\releases\v1\sale-fox-backend-main\app.py"'
            elif cmd[0] == "tasklist":
                out = '"python.exe","4242","Console"' if 4242 in alive else "INFO: No tasks"
            elif cmd[0] == "taskkill" and "/F" in cmd:
                alive.discard(4242)
                srv.close()
            return subprocess.CompletedProcess(cmd, 0, out, "")

        r = update.TaskSchedulerRestarter(runner=runner, free_wait=0.5)
        r.stop(self.port)
        self.assertEqual(calls[0], ["schtasks", "/End", "/TN", "Scalefox"])
        kills = [c for c in calls if c[0] == "taskkill"]
        self.assertEqual(kills, [["taskkill", "/PID", "4242"], ["taskkill", "/PID", "4242", "/F"]])
        self.assertFalse(any("/T" in c for c in kills))  # live app: its Chrome windows must survive
        calls.clear()
        r.stop(self.port)  # port free: no netstat / taskkill
        self.assertEqual(calls, [["schtasks", "/End", "/TN", "Scalefox"]])
        r.start()
        self.assertEqual(calls[-1], ["schtasks", "/Run", "/TN", "Scalefox"])
        bad = update.TaskSchedulerRestarter(runner=lambda cmd, timeout=0: subprocess.CompletedProcess(
            cmd, 1, "", "ERROR: The system cannot find the file specified."))
        with self.assertRaises(update.UpdateError):
            bad.start()


class MacRestarterTests(unittest.TestCase):
    @unittest.skipIf(os.name == "nt", "macOS launchctl domain uses os.getuid")
    def test_launch_agent_commands(self):
        calls = []

        def runner(cmd, timeout=0, **_kw):
            calls.append(cmd)
            return subprocess.CompletedProcess(cmd, 5 if cmd[1] == "bootstrap" else 0, "", "already loaded")

        r = update.LaunchAgentRestarter(runner=runner, plist=Path("/x/in.scalefox.user.plist"))
        r.stop(5199)
        r.start()
        dom = f"gui/{os.getuid()}"
        self.assertEqual(calls, [["launchctl", "bootout", f"{dom}/in.scalefox.user"],
                                 ["launchctl", "bootstrap", dom, "/x/in.scalefox.user.plist"],
                                 ["launchctl", "kickstart", "-k", f"{dom}/in.scalefox.user"]])
        self.assertNotIn("com.scalefox.app", json.dumps(calls))

    def test_default_restarter_by_platform(self):
        ok = lambda cmd, **_kw: subprocess.CompletedProcess(cmd, 0, "", "")  # noqa: E731 - fake launchctl/schtasks
        TMP_ROOT.mkdir(parents=True, exist_ok=True)
        agents = TMP_ROOT / f"agents-{time.time_ns()}"
        agents.mkdir()
        self.addCleanup(shutil.rmtree, str(agents), True)
        (agents / "in.scalefox.user.plist").write_text("<plist/>")
        with mock.patch.dict(os.environ, {"SCALEFOX_LAUNCHAGENTS_DIR": str(agents)}):
            self.assertIsInstance(update.default_restarter(update.Layout("/a/h", "/a/d", 5199, windows=True), ok),
                                  update.TaskSchedulerRestarter)
            # the macOS branch asks launchctl for gui/<uid>; a Windows host has no os.getuid (simulated here)
            with mock.patch.object(update.os, "getuid", create=True, return_value=501):
                self.assertIsInstance(update.default_restarter(update.Layout("/a/h", "/a/d", 5199, windows=False), ok,
                                                               system="Darwin"),
                                      update.LaunchAgentRestarter)


class GitHubSourceTests(unittest.TestCase):
    @staticmethod
    def tarball(members, top="owner-scalefox-abc1234", commit="abc1234def"):
        buf = io.BytesIO()
        with tarfile.open(fileobj=buf, mode="w:gz", format=tarfile.PAX_FORMAT,
                          pax_headers={"comment": commit}) as tar:
            for name, data in members:
                info = tarfile.TarInfo(name if name.startswith(("/", "..")) or "/../" in name else f"{top}/{name}")
                info.size = len(data)
                tar.addfile(info, io.BytesIO(data))
        return buf.getvalue()

    def fake_urlopen(self, routes):
        """routes: {url-fragment: bytes | (status, bytes)}; anything else answers 404 like GitHub does."""
        class Resp(io.BytesIO):
            def __enter__(self):
                return self

            def __exit__(self, *a):
                self.close()

        def opener(req, timeout=0):
            url = req.full_url
            self.urls.append(url)
            for key, body in routes.items():
                if url.endswith(key):
                    code, body = body if isinstance(body, tuple) else (200, body)
                    if code != 200:
                        raise update.urllib.error.HTTPError(url, code, "x", {}, io.BytesIO(body))
                    return Resp(body)
            raise update.urllib.error.HTTPError(url, 404, "Not Found", {}, io.BytesIO(b'{"message":"Not Found"}'))
        return opener

    @staticmethod
    def rel(tag, draft=False, prerelease=False):
        return {"tag_name": tag, "draft": draft, "prerelease": prerelease}

    def gh(self, routes):
        return mock.patch.object(update.urllib.request, "urlopen", self.fake_urlopen(
            {k: (json.dumps(v).encode() if isinstance(v, (dict, list)) else v) for k, v in routes.items()}))

    def setUp(self):
        self.urls = []
        TMP_ROOT.mkdir(parents=True, exist_ok=True)
        self.dest = TMP_ROOT / f"gh-{os.getpid()}-{time.time_ns()}"
        self.addCleanup(shutil.rmtree, str(self.dest), True)

    def test_latest_comes_from_published_release_not_tags(self):
        src = update.GitHubSource("acme/scalefox")
        # v9.9.9 exists only as a tag (its release run failed CI): it must never be offered
        with self.gh({"/releases/latest": self.rel("v1.1.0"), "/tags?per_page=100": [{"name": "v9.9.9"}]}):
            self.assertEqual(src.latest(), "v1.1.0")
            self.assertFalse(src.is_published("v9.9.9"))
        self.assertEqual(self.urls[0], "https://api.github.com/repos/acme/scalefox/releases/latest")
        self.assertFalse(any("/tags?" in u for u in self.urls), self.urls)

    def test_draft_prerelease_and_odd_tags_never_offered(self):
        src = update.GitHubSource("acme/scalefox")
        for rel in (self.rel("v2.0.0", draft=True), self.rel("v2.0.0", prerelease=True), self.rel("v2.0.0-rc1"),
                    self.rel("release-2"), {"tag_name": "v2.0.0"}):  # missing draft/prerelease flags = not trusted
            with self.subTest(rel=rel), self.gh({"/releases/latest": rel}):
                self.assertIsNone(src.latest())
        with self.gh({}):  # repo with no release at all -> 404 -> nothing offered
            self.assertIsNone(src.latest())
        with self.gh({"/releases/tags/v3.0.0": self.rel("v3.0.0", draft=True),
                      "/releases/tags/v2.1.0-rc1": self.rel("v2.1.0-rc1", prerelease=True),
                      "/releases/tags/v2.0.0": self.rel("v2.0.0")}):
            self.assertFalse(src.is_published("v3.0.0"))
            self.assertFalse(src.is_published("v3.0.0", allow_prerelease=True))
            self.assertFalse(src.is_published("v2.1.0-rc1"))
            self.assertTrue(src.is_published("v2.1.0-rc1", allow_prerelease=True))
            self.assertTrue(src.is_published("v2.0.0"))
        with self.gh({"/releases?per_page=100": [self.rel("v3.0.0", draft=True), self.rel("v2.1.0-rc1", prerelease=True),
                                                  self.rel("v2.0.0")]}):
            self.assertEqual(src.latest(allow_prerelease=True), "v2.1.0-rc1")  # drafts never, even then

    def test_updater_with_github_source(self):
        lay = update.Layout(self.dest / "home", self.dest / "data", 5199)
        (self.dest / "data").mkdir(parents=True)
        up = update.Updater(layout=lay, source=update.GitHubSource("acme/scalefox"), installer=FakeInstaller(),
                            restarter=mock.Mock(side_effect=AssertionError("must not restart")))
        lay.home.mkdir(parents=True)
        lay.set_current("v1.0.0")
        with self.gh({"/releases/latest": self.rel("v1.0.0", prerelease=True)}):
            res = up.check()
        self.assertFalse(res["update_available"])  # newer pre-release is not an update
        with self.gh({"/releases/latest": self.rel("v1.0.0")}):
            res = up.apply()
        self.assertTrue(res["ok"])
        self.assertFalse(res["changed"])
        with self.gh({}):  # named tag with no release: refused before anything is touched
            res = up.apply(target_tag="v9.9.9")
        self.assertFalse(res["ok"])
        self.assertEqual(res["step"], "check")
        self.assertIn("not a published release", res["reason"])
        self.assertFalse(lay.releases.exists())
        self.assertFalse(lay.backups.exists())

    def test_tarball_of_the_release_tag(self):
        tar = self.tarball([("sale-fox-backend-main/app.py", b"app = None\n"), ("requirements.lock", b"# none\n")])
        src = update.GitHubSource("acme/scalefox")
        with self.gh({"/tarball/v1.1.0": tar}):
            info = src.fetch("v1.1.0", self.dest, lambda *a, **k: None)
        # 29 Dec 2026: the release JSON is asked first (SHA256SUMS assets); this release has none -> source tarball
        self.assertEqual(self.urls, ["https://api.github.com/repos/acme/scalefox/releases/tags/v1.1.0",
                                     "https://api.github.com/repos/acme/scalefox/tarball/v1.1.0"])
        self.assertEqual((self.dest / "sale-fox-backend-main" / "app.py").read_text(), "app = None\n")
        self.assertEqual(update.find_app_dir(self.dest), self.dest / "sale-fox-backend-main")
        self.assertTrue((self.dest / "requirements.lock").exists())
        self.assertEqual(info["commit"], "abc1234def")

    def test_unsafe_tarball_rejected(self):
        tar = self.tarball([("ok.txt", b"x"), ("owner-scalefox-abc1234/../../evil.txt", b"evil")])
        src = update.GitHubSource("acme/scalefox")
        with self.gh({"/tarball/v9.9.9": tar}):
            with self.assertRaises(update.UpdateError) as ctx:
                src.fetch("v9.9.9", self.dest, lambda *a, **k: None)
        self.assertIn("unsafe path", ctx.exception.reason)
        self.assertFalse((TMP_ROOT / "evil.txt").exists())

    def test_http_errors_without_body(self):
        """HTTPError with fp=None (no body): 404 -> no release offered, 500 -> clear UpdateError, never a crash."""
        def raiser(code):
            def opener(req, timeout=0):
                raise update.urllib.error.HTTPError(req.full_url, code, "x", {}, None)
            return opener
        src = update.GitHubSource("acme/scalefox")
        with mock.patch.object(update.urllib.request, "urlopen", raiser(404)):
            self.assertIsNone(src.latest())
            self.assertFalse(src.is_published("v1.0.0"))
        with mock.patch.object(update.urllib.request, "urlopen", raiser(500)):
            with self.assertRaises(update.UpdateError) as ctx:
                src.latest()
        self.assertIn("HTTP 500", ctx.exception.reason)
        # the local /health and status client has the same guard
        with mock.patch.object(update._LOCAL_OPENER, "open", raiser(503)):
            self.assertEqual(update.local_get(5199, "/health"), (503, b""))

    def test_placeholder_repo_and_network_errors(self):
        with self.assertRaises(update.UpdateError) as ctx:
            update.GitHubSource("OWNER/scalefox").latest()
        self.assertIn("not configured", ctx.exception.reason)

        def down(req, timeout=0):
            raise update.urllib.error.URLError("no network")
        with mock.patch.object(update.urllib.request, "urlopen", down):
            with self.assertRaises(update.UpdateError) as ctx:
                update.GitHubSource("acme/scalefox").latest()
        self.assertIn("could not reach GitHub", ctx.exception.reason)
        with self.gh({"/releases/latest": (500, b"oops")}):
            with self.assertRaises(update.UpdateError) as ctx:
                update.GitHubSource("acme/scalefox").latest()
        self.assertIn("HTTP 500", ctx.exception.reason)


class SourceOverrideTests(unittest.TestCase):
    def test_same_github_hooks_as_the_installer(self):
        with mock.patch.dict(os.environ, {}, clear=False):
            for k in ("SCALEFOX_GITHUB_REPO", "SCALEFOX_GITHUB_API"):
                os.environ.pop(k, None)
            src = update.make_source()
            self.assertEqual((src.repo, src.api), (update.REPO, update.GITHUB_API))
        with mock.patch.dict(os.environ, {"SCALEFOX_GITHUB_REPO": "acme/scalefox",
                                          "SCALEFOX_GITHUB_API": "http://127.0.0.1:5999/"}):
            src = update.make_source()
            self.assertEqual((src.repo, src.api), ("acme/scalefox", "http://127.0.0.1:5999"))
            self.assertEqual(update.make_source("other/repo").repo, "other/repo")  # --repo still wins


class AppDirTests(unittest.TestCase):
    def test_search_order_matches_launcher(self):
        self.assertEqual(update.APP_DIR_CANDIDATES, ("", "backend", "sale-fox-backend-main"))
        launcher = UPDATER_DIR.parent / "installer" / "launcher.py"
        if not launcher.exists():
            self.skipTest("installer/launcher.py not present")
        import re  # read as text, not imported: the launcher belongs to the installer helper
        m = re.search(r"^APP_DIR_CANDIDATES = \(([^)]*)\)", launcher.read_text(encoding="utf-8"), re.M)  # launcher.py has non-ASCII; cp1252 on Windows
        self.assertIsNotNone(m, "launcher.py no longer defines APP_DIR_CANDIDATES")
        entries = tuple(e.strip().strip("\"'") for e in m.group(1).split(",") if e.strip())
        self.assertEqual(entries, update.APP_DIR_CANDIDATES)

    def test_first_match_wins(self):
        TMP_ROOT.mkdir(parents=True, exist_ok=True)
        rel = TMP_ROOT / f"appdir-{time.time_ns()}"
        self.addCleanup(shutil.rmtree, str(rel), True)
        (rel / "sale-fox-backend-main").mkdir(parents=True)
        (rel / "sale-fox-backend-main" / "app.py").write_text("real")
        self.assertEqual(update.find_app_dir(rel), rel / "sale-fox-backend-main")
        (rel / "backend").mkdir()
        (rel / "backend" / "app.py").write_text("b")
        self.assertEqual(update.find_app_dir(rel), rel / "backend")
        (rel / "app.py").write_text("root")
        self.assertEqual(update.find_app_dir(rel), rel)


def _python312():
    for cand in ("/opt/homebrew/bin/python3.12", "/usr/local/bin/python3.12", shutil.which("python3.12")):
        if cand and Path(cand).exists():
            return cand
    return None


@unittest.skipUnless(shutil.which("uv") and _python312(), "real uv + python3.12 not available")
class RealUvTests(UpdaterTestCase):
    """End-to-end with the REAL uv (offline, cache inside the test folder): venv-<tag> is a real 3.12 venv."""

    def test_update_with_real_uv(self):
        # interpreter= is a test hook (the real updater always uses <install>/python's managed 3.12; this machine has
        # none offline). UV_MANAGED_PYTHON=0 only because that interpreter is not uv-managed.
        inst = update.UvInstaller(interpreter=_python312(), extra_env={"UV_OFFLINE": "1", "UV_MANAGED_PYTHON": "0",
                                                                       "UV_CACHE_DIR": str(self.tmp / "uv-cache")})
        res = self.updater(installer=inst).apply(target_tag="v1.0.0")
        self.assertTrue(res["ok"], res)
        res = self.updater(installer=inst).apply()
        self.assertTrue(res["ok"], res)
        py = self.layout.venv_python("v1.1.0")
        self.assertTrue((self.home / "venv-v1.1.0" / "pyvenv.cfg").exists())
        ver = subprocess.run([str(py), "-c", "import sys; print(sys.version_info[:2])"], capture_output=True, text=True)
        self.assertEqual(ver.stdout.strip(), "(3, 12)")
        self.assertEqual(self.live_version(), (200, "v1.1.0"))


if __name__ == "__main__":
    unittest.main()


# ------------------------------------------------------------------------------- step-15 fix round (27 Dec)
FAKE_UV = r"""import json, os, sys
args = sys.argv[1:]
with open(__LOG__, "a") as fh:
    fh.write(json.dumps({"args": args, "cwd": os.getcwd(),
                         "env": {k: v for k, v in os.environ.items() if k.upper().startswith("UV_")}}) + "\n")
managed = os.path.join(os.environ.get("UV_PYTHON_INSTALL_DIR", "/nowhere"), "cpython-3.12.99-fake", "bin", "python3.12")


def wrapper(path, target):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as fh:
        fh.write('#!/bin/sh\nexec "%s" "$@"\n' % target)
    os.chmod(path, 0o755)


if args[:2] == ["python", "find"]:
    if os.environ.get("FAKE_UV_OFFER"):
        print(os.environ["FAKE_UV_OFFER"])
    elif os.path.exists(managed):
        print(managed)
    else:
        sys.stderr.write("error: no interpreter found\n")
        sys.exit(2)
elif args[:2] == ["python", "install"]:
    wrapper(managed, __PY__)
elif args[:1] == ["venv"]:
    py = args[args.index("--python") + 1]
    wrapper(os.path.join(args[-1], "bin", "python"), py)
    with open(os.path.join(args[-1], "pyvenv.cfg"), "w") as fh:
        fh.write("home = %s\n" % os.path.dirname(py))
elif args[:2] == ["pip", "install"]:
    pass
else:
    sys.stderr.write("fake uv: unsupported %r\n" % (args,))
    sys.exit(2)
"""


class UvEnvironmentTests(UpdaterTestCase):
    """The updater's uv calls use exactly the installer's uv environment and the install root's managed Python."""

    OUTSIDE = {"UV_PYTHON": "/opt/homebrew/bin/python3.12", "UV_INDEX_URL": "https://mirror.invalid/simple",
               "UV_SYSTEM_PYTHON": "1", "uv_python_preference": "system"}

    def setUp(self):
        super().setUp()
        self.uv_log = self.tmp / "uv-calls.jsonl"
        uv = self.home / "bin" / "uv"
        uv.parent.mkdir(parents=True)
        script = self.tmp / "fake_uv.py"  # outside the install root; only the uv binary path is inside it
        script.write_text(FAKE_UV.replace("__PY__", repr(sys.executable)).replace("__LOG__", repr(str(self.uv_log))))
        uv.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{script}" "$@"\n')  # (paths may contain spaces)
        uv.chmod(0o755)
        self.outside_cache, self.outside_python = self.tmp / "user-cache-uv", self.tmp / "user-uv-python"
        env = dict(self.OUTSIDE, UV_CACHE_DIR=str(self.outside_cache), UV_PYTHON_INSTALL_DIR=str(self.outside_python))
        patch = mock.patch.dict(os.environ, env)
        patch.start()
        self.addCleanup(patch.stop)
        os.environ.pop("SCALEFOX_UV", None)

    def calls(self):
        return [json.loads(line) for line in self.uv_log.read_text().splitlines()]

    def test_same_env_as_installer(self):
        launcher_py = UPDATER_DIR.parent / "installer" / "launcher.py"
        if not launcher_py.exists():
            self.skipTest("installer/launcher.py not present")
        import importlib.util
        spec = importlib.util.spec_from_file_location("scalefox_launcher_for_test", str(launcher_py))
        L = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(L)
        self.assertEqual(update.UV_ENV_NAMES, L.UV_ENV_NAMES)
        self.assertEqual(update.UV_SCRUB_ENV, L.SCRUB_ENV)
        self.assertEqual(update.uv_env(self.home), L.uv_env(self.home))
        self.assertEqual(update.UvInstaller().env(self.layout), L.uv_env(self.home))

    @unittest.skipIf(os.name == "nt", "fake uv is a POSIX script (POSIX managed-Python layout)")
    def test_update_builds_venv_on_install_root_python_only(self):
        res = self.updater(installer=update.UvInstaller()).apply(target_tag="v1.0.0")
        self.assertTrue(res["ok"], res)
        self.assertEqual(self.live_version(), (200, "v1.0.0"))
        calls = self.calls()
        self.assertEqual([c["args"][:2] for c in calls],
                         [["python", "find"], ["python", "install"], ["python", "find"], ["venv", "--python"],
                          ["pip", "install"]])
        managed = self.home / "python" / "cpython-3.12.99-fake" / "bin" / "python3.12"
        self.assertEqual(calls[1]["args"], ["python", "install", "3.12", "--no-bin"])
        self.assertEqual(calls[3]["args"], ["venv", "--python", str(managed), str(self.home / "venv-v1.0.0")])
        self.assertEqual(calls[4]["args"][:3], ["pip", "install", "--python"])
        self.assertEqual(calls[4]["args"][3], str(self.home / "venv-v1.0.0" / "bin" / "python"))
        want = {"UV_PYTHON_INSTALL_DIR": str(self.home / "python"), "UV_CACHE_DIR": str(self.home / "cache" / "uv"),
                "UV_NO_CONFIG": "1", "UV_MANAGED_PYTHON": "1", "UV_NO_PROGRESS": "1"}
        for c in calls:
            self.assertEqual(c["env"], want, c["args"])  # nothing inherited (UV_PYTHON, UV_INDEX_URL ...) leaks in
            for arg in c["args"]:
                if os.path.isabs(arg):
                    self.assertTrue(update._inside(arg, self.home), f"{arg} is outside the install root")
        self.assertIn(f"home = {managed.parent}", (self.home / "venv-v1.0.0" / "pyvenv.cfg").read_text())
        self.assertFalse(self.outside_cache.exists())
        self.assertFalse(self.outside_python.exists())
        # second update: the managed Python is found, not installed again
        self.uv_log.unlink()
        res = self.updater(installer=update.UvInstaller()).apply(target_tag="v1.1.0")
        self.assertTrue(res["ok"], res)
        self.assertEqual([c["args"][:2] for c in self.calls()],
                         [["python", "find"], ["venv", "--python"], ["pip", "install"]])

    @unittest.skipIf(os.name == "nt", "fake uv is a POSIX script")
    def test_python_outside_install_root_is_refused(self):
        log = []
        with mock.patch.dict(os.environ, {"FAKE_UV_OFFER": sys.executable}):
            with self.assertRaises(update.UpdateError) as cm:
                update.UvInstaller().install(self.home / "venv-v9.9.9", REPO_DIR / "requirements.lock",
                                             self.home / "venv-v9.9.9" / "bin" / "python", self.layout,
                                             lambda *a, **k: log.append(a))
        self.assertEqual(cm.exception.step, "install")
        self.assertIn("outside the install folder", cm.exception.reason)
        self.assertFalse((self.home / "venv-v9.9.9").exists())
        self.assertFalse(any(c["args"][:1] == ["venv"] for c in self.calls()))


class BackupExclusionTests(UpdaterTestCase):
    def test_run_folder_and_tmp_files_are_neither_backed_up_nor_restored(self):
        run = self.data / "run"
        run.mkdir()
        (run / "launcher.pid").write_text("111")
        (run / "app.pid").write_text("112")
        (run / "launcher.lock").write_text("")
        (self.data / "settings.json.tmp").write_text("half")
        (self.data / "db" / "orders.json.TMP").write_text("half")
        backup = update.make_backup(self.layout, "v1.0.0", "v1.1.0", lambda *a, **k: None)
        man = json.loads((backup / "manifest.json").read_text())
        paths = {e["path"] for e in man["files"]}
        self.assertIn("accounts.json", paths)
        self.assertFalse([p for p in paths if p.startswith("run/") or p.lower().endswith(".tmp")], paths)
        self.assertIn("run", man["excluded"])
        self.assertIn("*.tmp", man["excluded"])
        # the new version's launcher writes fresh pid files; a failed update restores the data
        (run / "launcher.pid").write_text("222")
        (run / "app.pid").write_text("223")
        (self.data / "accounts.json").write_text('{"changed": true}')
        info = update.restore_backup(self.layout, backup, lambda *a, **k: None)
        self.assertEqual(info["restored"], ["accounts.json"])
        self.assertEqual(info["moved_aside"], ["accounts.json"])  # the changed copy is kept aside, as always
        self.assertEqual((run / "launcher.pid").read_text(), "222")  # never put back the stale pid
        self.assertEqual((run / "app.pid").read_text(), "223")
        self.assertTrue((self.data / "settings.json.tmp").exists())
        self.assertTrue((self.data / "db" / "orders.json.TMP").exists())


class SelftestPortTests(unittest.TestCase):
    def assert_allowed(self, ports, live):
        for p in ports:
            self.assertNotEqual(p, live)
            self.assertTrue(1024 <= p <= 65535, p)
            self.assertFalse(9400 <= p <= 9899 or 12001 <= p <= 14600, p)

    def test_candidates(self):
        for live in (5077, 5080, 9300, 9400, 9850, 12000, 14500, 1024, 65500, 65535):
            ports = update.selftest_port_candidates(live)
            self.assertEqual(len(ports), update.SELFTEST_PORT_TRIES, live)
            self.assertEqual(len(set(ports)), len(ports))
            self.assert_allowed(ports, live)
        self.assertEqual(update.selftest_port_candidates(5077)[:2], [5177, 5178])
        self.assertEqual(update.selftest_port_candidates(9300)[0], 9900)   # 9400-9899 skipped
        self.assertEqual(update.selftest_port_candidates(12000)[0], 14601)  # 12100 is in 12001-14600
        self.assertEqual(update.selftest_port_candidates(65500)[0], 65400)  # no room above: go down
        self.assertEqual(update.SELFTEST_FORBIDDEN_PORTS, ((9400, 9899), (12001, 14600)))

    def test_busy_candidate_is_skipped(self):
        live = update.free_port(6000 + os.getpid() % 1500)
        first = update.selftest_port_candidates(live)[0]
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            try:
                s.bind(("127.0.0.1", first))
            except OSError:
                self.skipTest(f"port {first} already in use by another program")
            s.listen(1)
            got = update.selftest_port(live)
        self.assertNotEqual(got, first)
        self.assert_allowed([got], live)


class SelftestPortOverrideTests(unittest.TestCase):
    def test_override_validation(self):
        o = update.selftest_port_override
        self.assertEqual(o(5077, None), (None, ""))
        self.assertEqual(o(5077, "  "), (None, ""))
        self.assertEqual(o(5077, "6150"), (6150, ""))
        self.assertEqual(o(5077, " 6150 "), (6150, ""))
        for raw in ("abc", "-1", "61.5", "0", "1023", "65536", "5077", "9400", "9899", "9500", "12001", "14600"):
            port, why = o(5077, raw)
            self.assertIsNone(port, raw)
            self.assertIn("SCALEFOX_SELFTEST_PORT", why)
            self.assertIn("ignored", why)
        self.assertIn("live app", o(5080, "5080")[1])
        self.assertEqual(o(5080, "5077"), (5077, ""))  # 5077 is fine when the live app runs elsewhere
        self.assertEqual(o(5077, "9900")[0], 9900)

    def test_valid_free_override_is_used(self):
        live = update.free_port(6000 + os.getpid() % 1500)
        want = update.free_port(live + 1)
        logs = []
        with mock.patch.dict(os.environ, {"SCALEFOX_SELFTEST_PORT": str(want)}):
            self.assertEqual(update.selftest_port(live, log=lambda *a: logs.append(a)), want)
        self.assertEqual(logs, [])

    def test_bad_or_busy_override_is_ignored_with_a_log_line(self):
        live = update.free_port(6000 + os.getpid() % 1500)
        rule = update.selftest_port(live)
        for raw in ("9500", str(live), "80", "nope"):
            logs = []
            with mock.patch.dict(os.environ, {"SCALEFOX_SELFTEST_PORT": raw}):
                self.assertEqual(update.selftest_port(live, log=lambda *a: logs.append(a)), rule, raw)
            self.assertEqual(len(logs), 1, raw)
            self.assertIn("ignored", logs[0][0])
            self.assertEqual(logs[0][1], "WARN")
        busy = update.free_port(rule + 1)
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.bind(("127.0.0.1", busy))
            s.listen(1)
            logs = []
            with mock.patch.dict(os.environ, {"SCALEFOX_SELFTEST_PORT": str(busy)}):
                got = update.selftest_port(live, log=lambda *a: logs.append(a))
        self.assertNotEqual(got, busy)
        self.assertIn("in use", logs[0][0])


class SelftestUsesPortRuleTests(UpdaterTestCase):
    def test_self_test_port_comes_from_the_rule(self):
        with mock.patch.object(update, "selftest_port", wraps=update.selftest_port) as spy:
            self.install("v1.0.0")
        spy.assert_called_once()
        self.assertEqual(spy.call_args[0][0], self.port)

    def test_self_test_logs_an_ignored_override(self):
        with mock.patch.dict(os.environ, {"SCALEFOX_SELFTEST_PORT": "9500"}):
            self.install("v1.0.0")
        log = (self.data / "logs" / "update.log").read_text(encoding="utf-8")
        self.assertIn("SCALEFOX_SELFTEST_PORT=9500 ignored", log)


class LazyRestarterTests(UpdaterTestCase):
    def test_check_and_status_never_resolve_the_restarter(self):
        up = update.Updater(layout=self.layout, source=update.LocalGitSource(REPO_DIR))  # default_restarter raises
        self.assertEqual(up.check()["latest"], "v1.1.0")
        up.status()


def _completed(rc=0, out="", err=""):
    return lambda cmd, **kw: subprocess.CompletedProcess(cmd, rc, out, err)


class DirectLauncherRestarterTests(unittest.TestCase):
    """--no-autostart installs: the launcher is stopped with `launcher.py --stop` and started detached (fakes)."""

    def setUp(self):
        TMP_ROOT.mkdir(parents=True, exist_ok=True)
        self.tmp = Path(tempfile.mkdtemp(prefix="direct-", dir=str(TMP_ROOT)))
        self.addCleanup(shutil.rmtree, str(self.tmp), True)

    def layout(self, windows=False, with_files=True):
        lay = update.Layout(self.tmp / "Scalefox", self.tmp / "Data", 5288, windows=windows)
        if with_files:
            (lay.home / "launcher.py").parent.mkdir(parents=True, exist_ok=True)
            (lay.home / "launcher.py").write_text("# launcher")
            for rel in (("Scripts/python.exe", "Scripts/pythonw.exe") if windows else ("bin/python",)):
                py = lay.home / "launcher-venv" / rel
                py.parent.mkdir(parents=True, exist_ok=True)
                py.write_text("")
        return lay

    def test_posix_stop_and_start(self):
        lay = self.layout()
        runs, pops = [], []
        r = update.DirectLauncherRestarter(lay, runner=lambda cmd, **kw: runs.append((cmd, kw)) or
                                           subprocess.CompletedProcess(cmd, 0, "Scalefox stopped.", ""),
                                           popen=lambda cmd, **kw: pops.append((cmd, kw)))
        r.stop(5288)
        r.start()
        py = str(lay.home / "launcher-venv" / "bin" / "python")
        (cmd, kw), = runs
        self.assertEqual(cmd, [py, str(lay.home / "launcher.py"), "--stop"])
        self.assertEqual(kw["env"]["SCALEFOX_HOME"], str(lay.home))
        self.assertEqual(kw["env"]["SCALEFOX_DATA_DIR"], str(lay.data))
        self.assertEqual(kw["env"]["SCALEFOX_PORT"], "5288")
        (cmd, kw), = pops
        self.assertEqual(cmd, [py, str(lay.home / "launcher.py")])
        self.assertTrue(kw["start_new_session"])
        self.assertEqual((kw["stdin"], kw["stdout"], kw["stderr"]), (subprocess.DEVNULL,) * 3)
        self.assertEqual(kw["cwd"], str(lay.home))
        self.assertEqual(kw["env"]["SCALEFOX_PORT"], "5288")
        self.assertNotIn("launchctl", json.dumps([runs[0][0], pops[0][0]]))

    def test_windows_uses_pythonw_detached(self):
        lay = self.layout(windows=True)
        runs, pops = [], []
        r = update.DirectLauncherRestarter(lay, runner=lambda cmd, **kw: runs.append(cmd) or
                                           subprocess.CompletedProcess(cmd, 0, "", ""),
                                           popen=lambda cmd, **kw: pops.append((cmd, kw)))
        r.stop(5288)
        r.start()
        self.assertTrue(runs[0][0].endswith("python.exe") and not runs[0][0].endswith("pythonw.exe"))
        cmd, kw = pops[0]
        self.assertTrue(cmd[0].endswith("pythonw.exe"))
        self.assertEqual(kw["creationflags"], 0x00000008 | 0x00000200)
        self.assertNotIn("start_new_session", kw)
        self.assertNotIn("schtasks", json.dumps(runs + [cmd]))

    def test_failures_are_update_errors(self):
        r = update.DirectLauncherRestarter(self.layout(), runner=_completed(1, "Scalefox may still be running"),
                                           popen=lambda *a, **k: None)
        with self.assertRaises(update.UpdateError) as cm:
            r.stop(5288)
        self.assertEqual(cm.exception.step, "restart")
        self.assertIn("still running", cm.exception.reason)

        def boom(*_a, **_k):
            raise OSError("exec format error")
        with self.assertRaises(update.UpdateError):
            update.DirectLauncherRestarter(self.layout(), popen=boom).start()
        shutil.rmtree(str(self.tmp / "Scalefox"))
        missing = update.DirectLauncherRestarter(self.layout(with_files=False), runner=_completed(),
                                                 popen=lambda *a, **k: self.fail("must not start"))
        for call in (lambda: missing.stop(5288), missing.start):
            with self.assertRaises(update.UpdateError) as cm:
                call()
            self.assertIn("launcher-venv", cm.exception.reason)

    def test_choice_between_autostart_and_direct(self):
        agents = self.tmp / "LaunchAgents"
        agents.mkdir()
        calls = []

        def runner(rc):
            return lambda cmd, **kw: calls.append(cmd) or subprocess.CompletedProcess(cmd, rc, "", "")

        mac, win = self.layout(), self.layout(windows=True)
        with mock.patch.dict(os.environ, {"SCALEFOX_LAUNCHAGENTS_DIR": str(agents)}):
            if os.name != "nt":  # the macOS part asks launchctl for gui/<uid> (os.getuid does not exist on Windows)
                # macOS, no plist: direct, launchctl never asked (system="Darwin": the same on a Linux host)
                self.assertIsInstance(update.default_restarter(mac, runner(0), system="Darwin"),
                                      update.DirectLauncherRestarter)
                self.assertEqual(calls, [])
                (agents / "in.scalefox.user.plist").write_text("<plist/>")
                self.assertIsInstance(update.default_restarter(mac, runner(0), system="Darwin"),
                                      update.LaunchAgentRestarter)
                self.assertEqual(calls[-1], ["launchctl", "print", f"gui/{os.getuid()}/in.scalefox.user"])
                # plist present but not loaded in launchd (registration failed): direct
                self.assertIsInstance(update.default_restarter(mac, runner(113), system="Darwin"),
                                      update.DirectLauncherRestarter)
                self.assertEqual(update.LaunchAgentRestarter().plist, agents / "in.scalefox.user.plist")
        # Windows: install-state says autostart off -> direct without asking schtasks
        calls.clear()
        (win.home / "install-state.json").write_text(json.dumps({"autostart": None}))
        self.assertIsInstance(update.default_restarter(win, runner(0)), update.DirectLauncherRestarter)
        self.assertEqual(calls, [])
        (win.home / "install-state.json").write_text(json.dumps({"autostart": "schtasks"}))
        self.assertIsInstance(update.default_restarter(win, runner(0)), update.TaskSchedulerRestarter)
        self.assertEqual(calls[-1], ["schtasks", "/Query", "/TN", "Scalefox"])
        self.assertIsInstance(update.default_restarter(win, runner(1)), update.DirectLauncherRestarter)

        def broken(*_a, **_k):
            raise FileNotFoundError("schtasks")
        self.assertFalse(update.autostart_installed(win, broken))


class DirectRestartWithRealLauncherTests(UpdaterTestCase):
    """--no-autostart: update, failed update (recovery) and rollback restart the REAL installer/launcher.py directly
    (temp install root, stub app on a test port; no launchd, no scheduled task). On Windows the launcher-venv is a
    real stdlib venv, so this is WINDOWS_TEST_PLAN item 19 (pythonw launcher started detached, stopped by --stop)."""

    def setUp(self):
        super().setUp()
        src = UPDATER_DIR.parent / "installer" / "launcher.py"
        if not src.exists():
            self.skipTest("installer/launcher.py not present")
        self.home.mkdir(parents=True, exist_ok=True)
        shutil.copy2(str(src), str(self.home / "launcher.py"))
        venv = self.home / "launcher-venv"
        make_venv_python(venv, venv / ("Scripts/python.exe" if self.layout.windows else "bin/python"))
        env = mock.patch.dict(os.environ, {
            "SCALEFOX_KEEP_AWAKE": "0", "SCALEFOX_HEALTH_INTERVAL": "1", "SCALEFOX_HEALTH_TIMEOUT": "1",
            "SCALEFOX_HEALTH_FAILS": "2", "SCALEFOX_BACKOFF_BASE": "0.5", "SCALEFOX_BACKOFF_MAX": "2",
            "SCALEFOX_STARTUP_TIMEOUT": "20", "STUB_STATUS_FILE": str(self.status_file)})
        env.start()
        self.addCleanup(env.stop)
        self.restarter = update.DirectLauncherRestarter(self.layout)
        self.addCleanup(self._stop_everything)

    def _stop_everything(self):
        with contextlib.suppress(Exception):
            self.restarter.stop(self.port)
        launcher = load_launcher()
        for name in ("launcher.pid", "app.pid"):
            with contextlib.suppress(Exception):
                pid = int((self.data / "run" / name).read_text().strip())
                if IS_WIN:  # only a process of THIS test (its command line names our temp folders / app.py)
                    cmd = launcher.process_cmdline(pid) or ""
                    if pid_alive(pid) and (str(self.home) in cmd or str(self.data) in cmd or "app.py" in cmd):
                        subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True, timeout=30)
                    continue
                cmd = subprocess.run(["ps", "-o", "command=", "-p", str(pid)], capture_output=True,
                                     text=True).stdout
                if str(self.home) in cmd or str(self.data) in cmd or "app.py" in cmd:
                    os.kill(pid, 9)

    def up(self, **kw):
        return update.Updater(layout=self.layout, source=update.LocalGitSource(REPO_DIR), installer=self.installer,
                              restarter=self.restarter, live_health_timeout=kw.pop("live_health_timeout", 30),
                              selftest_health_timeout=15, stop_timeout=20, **kw)

    def launcher_pid(self):
        return int((self.data / "run" / "launcher.pid").read_text().strip())

    def test_update_recover_and_rollback_without_autostart(self):
        before = snapshot(self.data)
        res = self.up().apply(target_tag="v1.0.0")
        self.assertTrue(res["ok"], res)
        self.assertEqual(self.live_version(), (200, "v1.0.0"))
        first = self.launcher_pid()
        res = self.up().apply(target_tag="v1.1.0")
        self.assertTrue(res["ok"], res)
        self.assertEqual(self.live_version(), (200, "v1.1.0"))
        second = self.launcher_pid()
        self.assertNotEqual(first, second)  # the launcher itself was restarted
        self.assertFalse(pid_alive(first))
        # new version fails its live health: launcher stopped directly, switched back, data restored, old restarted
        res = self.up(live_health_timeout=8).apply(target_tag="v1.3.0-livefail")
        self.assertFalse(res["ok"], res)
        self.assertTrue(res["rolled_back"], res)
        self.assertEqual(self.layout.current_tag(), "v1.1.0")
        self.assertEqual(self.live_version(), (200, "v1.1.0"))
        self.assertEqual(snapshot(self.data).get("accounts.json"), before["accounts.json"])
        # manual rollback goes through the same direct restart
        res = self.up().rollback()
        self.assertTrue(res["ok"], res)
        self.assertEqual(self.live_version(), (200, "v1.0.0"))
        log = (self.data / "logs" / "update.log").read_text()
        self.assertIn("direct launcher start (no autostart installed)", log)
        self.assertNotIn("launchctl", log)


class SelftestServeSnippetTests(unittest.TestCase):
    def test_wsgiref_fallback_listens_without_a_reverse_lookup(self):
        # macOS CI (run 52087410291): with no waitress in the new venv the self-test served through wsgiref, whose
        # HTTPServer.server_bind calls socket.getfqdn() before listen; the runner's slow lookup outlasted the 15 s
        # health wait. Simulated: waitress missing, getfqdn sleeping 30 s; /health must answer within 8 s.
        TMP_ROOT.mkdir(parents=True, exist_ok=True)
        app_dir = Path(tempfile.mkdtemp(prefix="serve-", dir=str(TMP_ROOT)))
        self.addCleanup(shutil.rmtree, str(app_dir), True)
        (app_dir / "app.py").write_text(
            "def app(environ, start_response):\n"
            "    start_response('200 OK', [('Content-Type', 'application/json')])\n"
            "    return [b'{\"status\": \"healthy\"}']\n", encoding="utf-8")
        port = update.free_port(random.randint(5600, 7600))
        prelude = ("import socket, sys, time\nsys.modules['waitress'] = None\n"
                   "socket.getfqdn = lambda *a, **k: time.sleep(30) or 'slow'\n")
        env = dict(os.environ, PORT=str(port), PYTHONDONTWRITEBYTECODE="1")
        proc = subprocess.Popen([sys.executable, "-c", prelude + update.SERVE_SNIPPET], cwd=str(app_dir), env=env,
                                stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
        self.addCleanup(lambda: (proc.kill(), proc.wait(10), proc.stderr.close()))
        end, code = time.time() + 8, None
        while time.time() < end and code != 200:
            try:
                code, _body = update.local_get(port, "/health", timeout=1)
            except OSError:  # not listening yet
                time.sleep(0.2)
        self.assertEqual(code, 200)


class SnapshotHelperTests(unittest.TestCase):
    def test_run_folder_is_not_read(self):
        # Windows CI (run 52079952066): a running launcher holds run/launcher.lock with msvcrt.locking and reading it
        # raised PermissionError; run/ is launcher state, not data (update.BACKUP_EXCLUDE). Simulated: unreadable lock.
        TMP_ROOT.mkdir(parents=True, exist_ok=True)
        data = Path(tempfile.mkdtemp(prefix="snap-", dir=str(TMP_ROOT)))
        self.addCleanup(shutil.rmtree, str(data), True)
        (data / "run").mkdir()
        lock = data / "run" / "launcher.lock"
        lock.write_text("x")
        (data / "accounts.json").write_text("{}")
        lock.chmod(0)
        self.addCleanup(lock.chmod, 0o600)
        self.assertIn("run", update.BACKUP_EXCLUDE)
        self.assertEqual(sorted(snapshot(data)), ["accounts.json"])


if __name__ == "__main__":
    unittest.main()
