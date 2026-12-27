"""27 Dec 2026 (CI run 52064406830): run_tests.py moves USERPROFILE to a scratch home; on Windows the per-user shell
folders (%USERPROFILE%\\AppData\\Local ...) must exist there, or headless Chrome starts but never opens DevTools.
No Chrome is started here; the folders are checked in a temp directory."""
import os
import shutil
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


if __name__ == "__main__":
    unittest.main()
