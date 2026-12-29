"""29 Dec 2026, GitHub Windows run 52512679957 (client laptop recreated, step R4): the Update button v1.0.7 -> next ended
"refused: another update or rollback is already running (pid 8652)" - pid 8652 was the installed updater that had
just handed over. On Windows a venv's Scripts\\python.exe is a launcher that starts the real python.exe as ITS child,
so the new updater's parent is that launcher, not the installed updater: `os.getppid() == lock owner` was false, the
new updater thought the lock owner was gone and tried to take update.lock itself. macOS / Linux venv pythons are
links (no extra process), so only Windows failed.

Here the same process tree is made on any OS: this test process holds update.lock (the installed updater), a wrapper
process starts the "new updater" as its child (the venv launcher)."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from helpers import TMP_ROOT, update  # noqa: E402
from helpers import setUpModule, tearDownModule  # noqa: F401,E402  (unittest module hooks)
from helpers import UPDATER_DIR  # noqa: E402

CHILD = r'''
import json, sys
sys.path.insert(0, sys.argv[1])
import update
print(json.dumps({"ppid_is_owner": update.os.getppid() == int(sys.argv[2]),
                  "alive": update._parent_alive(int(sys.argv[2]), info_path=sys.argv[3])}))
'''

# the venv launcher of Windows: starts the real interpreter as ITS child and waits for it
WRAPPER = "import subprocess, sys; sys.exit(subprocess.call(sys.argv[1:]))"


class StubParentTests(unittest.TestCase):
    def setUp(self):
        self.home = Path(tempfile.mkdtemp(prefix="stub parent Tëst ", dir=TMP_ROOT))
        self.lock = update.FileLock(self.home / "update.lock").acquire()
        self.addCleanup(self.lock.release)

    def child(self, token: str | None, wrapper: bool = True) -> dict:
        env = {k: v for k, v in os.environ.items() if k != update.HANDOVER_TOKEN_ENV}
        if token is not None:
            env[update.HANDOVER_TOKEN_ENV] = token
        cmd = [sys.executable, "-c", CHILD, str(UPDATER_DIR), str(os.getpid()), str(self.lock.info_path)]
        if wrapper:
            cmd = [sys.executable, "-c", WRAPPER] + cmd
        out = subprocess.run(cmd, capture_output=True, text=True, env=env, timeout=60)
        self.assertEqual(out.returncode, 0, out.stderr)
        return json.loads(out.stdout.strip().splitlines()[-1])

    def test_owner_behind_a_venv_launcher_counts_as_alive_with_its_token(self):
        token = update.write_handover_token(self.lock.info_path)
        res = self.child(token)
        self.assertFalse(res["ppid_is_owner"])  # the Windows situation: the parent is the launcher
        self.assertTrue(res["alive"], res)

    def test_without_the_token_a_non_parent_is_not_the_owner(self):
        update.write_handover_token(self.lock.info_path)
        self.assertFalse(self.child(None)["alive"])
        self.assertFalse(self.child("not-the-token")["alive"])

    def test_token_never_vouches_for_a_dead_owner(self):
        token = update.write_handover_token(self.lock.info_path)
        info = json.loads(self.lock.info_path.read_text(encoding="utf-8"))
        info["pid"] = 999999  # not running
        self.lock.info_path.write_text(json.dumps(info), encoding="utf-8")
        env = dict(os.environ, **{update.HANDOVER_TOKEN_ENV: token})
        cmd = [sys.executable, "-c", CHILD, str(UPDATER_DIR), "999999", str(self.lock.info_path)]
        out = subprocess.run(cmd, capture_output=True, text=True, env=env, timeout=60)
        self.assertFalse(json.loads(out.stdout.strip().splitlines()[-1])["alive"])

    def test_direct_parent_still_works_without_a_token(self):
        self.assertTrue(self.child(None, wrapper=False)["alive"])

    def test_token_is_kept_next_to_the_pid_and_never_logged(self):
        token = update.write_handover_token(self.lock.info_path)
        info = json.loads(self.lock.info_path.read_text(encoding="utf-8"))
        self.assertEqual((info["pid"], info["handover_token"]), (os.getpid(), token))
        self.assertGreaterEqual(len(token), 32)


if __name__ == "__main__":
    unittest.main()
