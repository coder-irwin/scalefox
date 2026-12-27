"""macOS / Linux regression guards for the updater (REGRESSION_AUDIT_E, 28 Dec): LaunchAgent restart falls back to a
direct launcher start, backups keep file modes, the port check is connect-based and agrees with the launcher, and the
Windows-only commands never run on POSIX."""
from __future__ import annotations

import json
import os
import shutil
import socket
import sqlite3
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
from helpers import TMP_ROOT, load_launcher, update  # noqa: E402

POSIX = os.name != "nt"


def _tmp(prefix: str) -> Path:
    TMP_ROOT.mkdir(parents=True, exist_ok=True)
    return Path(tempfile.mkdtemp(prefix=prefix, dir=str(TMP_ROOT)))


def _layout(root: Path, windows=False) -> "update.Layout":
    lay = update.Layout(root / "Scalefox", root / "ScalefoxData", 7690, windows=windows)
    for rel in (("Scripts/python.exe", "Scripts/pythonw.exe") if windows else ("bin/python",)):
        (lay.home / "launcher-venv" / rel).parent.mkdir(parents=True, exist_ok=True)
        (lay.home / "launcher-venv" / rel).write_text("")
    (lay.home / "launcher.py").write_text("# launcher")
    lay.data.mkdir(parents=True, exist_ok=True)
    return lay


class LaunchAgentFallbackTests(unittest.TestCase):
    def setUp(self):
        self.root = _tmp("lafallback-")
        self.addCleanup(shutil.rmtree, str(self.root), True)

    def restarter(self, rc_bootstrap, rc_kickstart, layout=True):
        calls, pops, logs = [], [], []

        def runner(cmd, timeout=0, **_kw):
            calls.append(cmd)
            rc = {"bootstrap": rc_bootstrap, "kickstart": rc_kickstart}.get(cmd[1], 0)
            return subprocess.CompletedProcess(cmd, rc, "", "Bootstrap failed: 5: Input/output error")

        lay = _layout(self.root) if layout else None
        with mock.patch.object(update.os, "getuid", create=True, return_value=501):
            r = update.LaunchAgentRestarter(runner=runner, plist=self.root / "in.scalefox.user.plist", layout=lay,
                                            popen=lambda cmd, **kw: pops.append((cmd, kw)),
                                            log=lambda m, level="INFO": logs.append((level, m)))
            r.start()
        return calls, pops, logs, lay

    def test_bootstrap_ok_no_fallback(self):
        calls, pops, _logs, _ = self.restarter(0, 0)
        self.assertEqual([c[1] for c in calls], ["bootstrap"])
        self.assertEqual(pops, [])

    def test_kickstart_ok_no_fallback(self):
        calls, pops, _logs, _ = self.restarter(5, 0)
        self.assertEqual([c[1] for c in calls], ["bootstrap", "kickstart"])
        self.assertEqual(pops, [])

    def test_both_fail_starts_the_launcher_directly(self):
        calls, pops, logs, lay = self.restarter(5, 113)
        self.assertEqual([c[1] for c in calls], ["bootstrap", "kickstart"])
        (cmd, kw), = pops
        self.assertEqual(cmd, [str(lay.home / "launcher-venv" / "bin" / "python"), str(lay.home / "launcher.py")])
        self.assertTrue(kw["start_new_session"])
        self.assertNotIn("creationflags", kw)
        self.assertEqual(kw["env"]["SCALEFOX_HOME"], str(lay.home))
        self.assertEqual(kw["env"]["SCALEFOX_DATA_DIR"], str(lay.data))
        self.assertTrue(any(level == "WARNING" and "directly" in m for level, m in logs), logs)

    def test_both_fail_without_layout_is_an_update_error(self):
        with self.assertRaises(update.UpdateError) as cm:
            self.restarter(5, 113, layout=False)
        self.assertEqual(cm.exception.step, "restart")

    def test_default_restarter_gives_the_layout(self):
        lay = _layout(self.root)
        agents = self.root / "LaunchAgents"
        agents.mkdir()
        (agents / "in.scalefox.user.plist").write_text("<plist/>")
        ok = lambda cmd, **_kw: subprocess.CompletedProcess(cmd, 0, "", "")  # noqa: E731
        with mock.patch.dict(os.environ, {"SCALEFOX_LAUNCHAGENTS_DIR": str(agents)}), \
                mock.patch.object(update.os, "getuid", create=True, return_value=501):
            r = update.default_restarter(lay, ok, system="Darwin")
        self.assertIsInstance(r, update.LaunchAgentRestarter)
        self.assertIs(r.layout, lay)


@unittest.skipUnless(POSIX, "POSIX file modes")
class BackupKeepsFileModesTests(unittest.TestCase):
    def test_live_database_and_files_keep_0600_through_backup_and_restore(self):
        root = _tmp("modes-")
        self.addCleanup(shutil.rmtree, str(root), True)
        lay = _layout(root)
        db = lay.data / "db" / "orders.sqlite3"
        db.parent.mkdir(parents=True)
        con = sqlite3.connect(str(db))
        con.execute("PRAGMA journal_mode=WAL")
        con.execute("CREATE TABLE t (x)")
        con.execute("INSERT INTO t VALUES (1)")
        con.commit()                      # stays open: -wal/-shm exist -> backup API path (a NEW file)
        self.addCleanup(con.close)
        cards = lay.data / "cards" / "cards.json"
        cards.parent.mkdir()
        cards.write_text(json.dumps({"schema_version": 1}))
        for p in (db, cards):
            os.chmod(str(p), 0o600)
        self.assertIn("db/orders.sqlite3", update.live_sqlite_files(lay.data, update._data_files(lay)[0]))
        old_umask = os.umask(0o022)
        try:
            backup = update.make_backup(lay, "v1.0.0", "v1.0.1", lambda *a, **k: None)
        finally:
            os.umask(old_umask)
        for rel in ("db/orders.sqlite3", "cards/cards.json"):
            self.assertEqual(stat.S_IMODE((backup / "data" / rel).stat().st_mode), 0o600, rel)
        man = json.loads((backup / "manifest.json").read_text())
        self.assertEqual({e["path"]: e["mode"] for e in man["files"]}["db/orders.sqlite3"], 0o600)
        con.close()
        for side in ("-wal", "-shm"):
            Path(str(db) + side).unlink(missing_ok=True)
        db.write_bytes(b"changed by a failed version")
        os.chmod(str(db), 0o644)
        cards.unlink()
        update.restore_backup(lay, backup, lambda *a, **k: None)
        for p in (db, cards):
            self.assertEqual(stat.S_IMODE(p.stat().st_mode), 0o600, p)


class PortCheckAgreementTests(unittest.TestCase):
    def test_connect_based_like_the_launcher(self):
        L = load_launcher()
        port = next(p for p in range(7680, 7700) if not update.port_open(p))
        with socket.socket() as s:
            s.bind(("127.0.0.1", port))   # bound, not listening (like TIME_WAIT): free for a connect-based check
            self.assertFalse(update.port_open(port))
            self.assertEqual(update.port_open(port), L.port_in_use(port))
            self.assertTrue(update.wait_port_free(port, 0.5))
            s.listen(8)
            self.assertTrue(update.port_open(port))
            self.assertEqual(update.port_open(port), L.port_in_use(port))
            self.assertFalse(update.wait_port_free(port, 0.6))


@unittest.skipUnless(POSIX, "POSIX behaviour")
class WindowsCommandsNeverRunOnPosixTests(unittest.TestCase):
    def test_direct_restarter_on_posix_runs_only_launcher_stop(self):
        root = _tmp("posixdirect-")
        self.addCleanup(shutil.rmtree, str(root), True)
        lay = _layout(root)
        calls = []
        r = update.DirectLauncherRestarter(lay, runner=lambda cmd, **kw: calls.append(cmd) or
                                           subprocess.CompletedProcess(cmd, 0, "Scalefox stopped.", ""),
                                           popen=lambda *a, **k: None)
        with socket.socket() as s:
            s.bind(("127.0.0.1", lay.port))
            s.listen(8)  # even with the port busy: no netstat / taskkill / tasklist / powershell on POSIX
            r.stop(lay.port)
        self.assertEqual(calls, [[str(lay.home / "launcher-venv" / "bin" / "python"), str(lay.home / "launcher.py"),
                                  "--stop"]])

    def test_run_cmd_passes_no_creationflags_on_posix(self):
        with mock.patch.object(update.subprocess, "run") as run:
            update.run_cmd(["true"])
        self.assertNotIn("creationflags", run.call_args.kwargs)


if __name__ == "__main__":
    unittest.main()
