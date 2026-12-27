"""27 Dec 2026 (CI run 52064406830): run_tests.py moves USERPROFILE to a scratch home; on Windows the per-user shell
folders (%USERPROFILE%\\AppData\\Local ...) must exist there, or headless Chrome starts but never opens DevTools.
No Chrome is started here; the folders are checked in a temp directory."""
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

SUPPORT = Path(__file__).resolve().parent.parent / ".github" / "workflows" / "support"


@unittest.skipUnless((SUPPORT / "run_tests.py").is_file(), "run_tests.py is not part of this checkout")
class IsolatedEnvTests(unittest.TestCase):
    def setUp(self):
        sys.path.insert(0, str(SUPPORT))
        self.addCleanup(sys.path.remove, str(SUPPORT))
        import run_tests
        self.rt = run_tests
        self.scratch = Path(tempfile.mkdtemp(prefix="salefox_run_tests_env_"))
        self.addCleanup(shutil.rmtree, self.scratch, True)

    def test_windows_home_gets_the_shell_folders(self):
        with mock.patch.object(self.rt, "IS_WINDOWS", True):
            env = self.rt.isolated_env(self.scratch)
        home = Path(env["USERPROFILE"])
        self.assertEqual(home, self.scratch / "home")
        for sub in ("AppData/Local", "AppData/Local/Temp", "AppData/Roaming", "AppData/LocalLow", "Documents"):
            self.assertTrue((home / sub).is_dir(), sub)
        # the real per-user folders are not redirected (installer / updater read LOCALAPPDATA themselves)
        self.assertEqual(env.get("LOCALAPPDATA"), os.environ.get("LOCALAPPDATA"))
        self.assertEqual(env.get("APPDATA"), os.environ.get("APPDATA"))

    def test_other_systems_keep_a_plain_home(self):
        with mock.patch.object(self.rt, "IS_WINDOWS", False):
            env = self.rt.isolated_env(self.scratch)
        self.assertFalse((Path(env["HOME"]) / "AppData").exists())
        self.assertEqual(env["HOME"], env["USERPROFILE"])


@unittest.skipUnless((SUPPORT / "run_tests.py").is_file(), "run_tests.py is not part of this checkout")
class TimeoutTests(unittest.TestCase):
    """--timeout (macOS installer tests hung 40 min with no output in CI run 52064406830)."""
    def run_dir(self, body, timeout):
        root = Path(tempfile.mkdtemp(prefix="salefox_run_tests_timeout_"))
        self.addCleanup(shutil.rmtree, root, True)
        (root / "tests").mkdir()
        (root / "tests" / "test_probe.py").write_text("import time, unittest\n\n\nclass T(unittest.TestCase):\n"
                                                      f"    def test_it(self):\n        {body}\n", encoding="utf-8")
        env = {k: v for k, v in os.environ.items() if k != "RUN_TESTS_ARTIFACTS"}
        return subprocess.run([sys.executable, str(SUPPORT / "run_tests.py"), "dir", str(root / "tests"), "-v",
                               "--timeout", str(timeout)], capture_output=True, text=True, timeout=120, env=env)

    def test_a_hung_test_prints_its_stack_and_fails(self):
        res = self.run_dir("time.sleep(60)", 3)
        self.assertNotEqual(res.returncode, 0)
        self.assertIn("Timeout", res.stderr)
        self.assertIn("test_probe.py", res.stderr)  # the stack shows where it hung
        self.assertIn("test_it", res.stderr)

    def test_a_thread_left_running_is_named_and_does_not_hold_the_run(self):
        # Windows CI run 52089774278: a test's non-daemon thread kept the process alive after 'Ran ... FAILED'
        res = self.run_dir("import threading; threading.Thread(target=time.sleep, args=(60,), name='leaky').start()", 30)
        self.assertEqual(res.returncode, 0, res.stderr)  # the tests passed: their result is kept
        self.assertIn("1 non-daemon thread(s) still running", res.stderr)
        self.assertIn("--- leaky", res.stderr)

    def test_a_normal_run_is_unchanged(self):
        res = self.run_dir("self.assertTrue(True)", 60)
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertIn("Ran 1 test", res.stderr)


if __name__ == "__main__":
    unittest.main()
