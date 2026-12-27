"""Opt-in network test (skipped unless SCALEFOX_TEST_NETWORK=1): no fake uv.

Downloads the pinned uv from GitHub and verifies its SHA-256, installs a private Python 3.12 into the temp
install root, runs a real `uv pip sync` from PyPI, then starts the stub app. Still sandboxed: temp dirs, port 5199+,
--no-autostart, --no-browser, dry-run system commands. Downloads roughly 50-60 MB.
"""
from __future__ import annotations

import os
import subprocess
import unittest
from pathlib import Path

import support as S


@unittest.skipUnless(os.environ.get("SCALEFOX_TEST_NETWORK") == "1", "set SCALEFOX_TEST_NETWORK=1 to run")
class RealUvInstallTest(unittest.TestCase):
    def setUp(self):
        self.root = S.make_tmp("net-")
        self.port = S.free_port()
        self.env = S.make_env(self.root, self.port)
        self.home = Path(self.env["SCALEFOX_HOME"])

    def tearDown(self):
        S.stop_all(self.env)
        S.cleanup_tmp(self.root)

    def test_real_uv_python_and_lock(self):
        repo = S.make_fake_repo(self.root, tags=("v1.0.0",), lock="waitress==3.0.2\n")
        proc = S.run_install(self.env, "--source", str(repo), "--no-autostart", "--no-shortcut", timeout=900)
        self.assertEqual(proc.returncode, 0, proc.stdout[-4000:] + proc.stderr[-2000:])
        self.assertIn("checksum OK", proc.stdout)
        self.assertIn("installed uv 0.11.26", proc.stdout)
        py = self.home / "venv-v1.0.0" / "bin" / "python"
        out = subprocess.run([str(py), "-c", "import sys, waitress; print(sys.version_info[:2], waitress.__file__)"],
                             capture_output=True, text=True, env={"PATH": "/usr/bin:/bin"})
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertIn("(3, 12)", out.stdout)
        self.assertIn(str(self.home / "venv-v1.0.0"), out.stdout)
        # the managed Python lives inside the install root, not in ~/.local
        self.assertTrue(str(py.resolve()).startswith(str((self.home / "python").resolve())), py.resolve())
        self.assertEqual(S.get_health(self.port)[0], 200)
        # re-run reuses the pinned uv (no second download)
        proc2 = S.run_install(self.env, "--source", str(repo), "--no-autostart", "--no-shortcut", timeout=900)
        self.assertEqual(proc2.returncode, 0, proc2.stdout[-3000:])
        self.assertIn("already present: uv 0.11.26", proc2.stdout)


if __name__ == "__main__":
    unittest.main()
