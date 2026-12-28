"""28 Dec 2026 (client's Windows 11 laptop, Smart App Control ON, v1.0.3 install): checking pythonw.exe through the
launcher venv started Python's venv redirector, which showed a modal "Python Launcher is sorry to say ... Unable to
create process using ...\\pythonw.exe" box plus a Windows Security "Part of this app has been blocked" message. Now:
Smart App Control ON -> python.exe without trying pythonw.exe; otherwise the BASE pythonw.exe is tried first (a blocked
file just fails to start, no box)."""
from __future__ import annotations

import os
import subprocess
import unittest
from pathlib import Path
from unittest import mock

import support as S
import install as I
import launcher as L


class NoPythonwPopupTests(unittest.TestCase):
    def make(self, port):
        root = S.make_tmp("sacpopup-")
        self.addCleanup(S.cleanup_tmp, root)
        self.enterContext(mock.patch.dict(os.environ, S.make_env(root, port), clear=True))
        inst = I.Installer(I.build_parser().parse_args([]), system="Windows")
        inst.dry_system = False
        inst.install_root.mkdir(parents=True)
        inst.setup_logging(root / "sac.log")
        return root, inst

    def test_smart_app_control_on_uses_python_exe_without_trying_pythonw(self):
        _root, inst = self.make(7621)
        with mock.patch.object(L, "smart_app_control_on", return_value=True), mock.patch.object(inst, "run") as run:
            chosen = inst.launcher_python()
        self.assertEqual(chosen.name, "python.exe")
        run.assert_not_called()  # nothing was started: no box, no Windows Security warning

    def test_base_pythonw_is_tried_before_the_venv_redirector(self):
        root, inst = self.make(7622)
        base = root / "cpython-3.12-windows-x86_64-none"
        base.mkdir()
        (base / "pythonw.exe").write_bytes(b"")
        inst.launcher_venv.mkdir(parents=True)
        (inst.launcher_venv / "pyvenv.cfg").write_text(f"home = {base}\ninclude-system-site-packages = false\n",
                                                      encoding="utf-8")
        calls = []

        def run(cmd, **_kw):
            calls.append(str(cmd[0]))
            return subprocess.CompletedProcess(cmd, 1, "", "blocked")  # the base pythonw.exe is blocked
        with mock.patch.object(L, "smart_app_control_on", return_value=False), \
                mock.patch.object(inst, "run", side_effect=run):
            chosen = inst.launcher_python()
        self.assertEqual(chosen.name, "python.exe")
        self.assertEqual(calls, [str(base / "pythonw.exe")])  # the venv's pythonw.exe (the box) was never started

    def test_pythonw_allowed_is_still_used(self):
        root, inst = self.make(7623)
        with mock.patch.object(L, "smart_app_control_on", return_value=False), \
                mock.patch.object(inst, "run", return_value=subprocess.CompletedProcess([], 0, "", "")):
            self.assertEqual(inst.launcher_python().name, "pythonw.exe")

    def test_venv_base_pythonw_reads_pyvenv_cfg(self):
        root = S.make_tmp("pyvenvcfg-")
        self.addCleanup(S.cleanup_tmp, root)
        (root / "base").mkdir()
        (root / "base" / "pythonw.exe").write_bytes(b"")
        (root / "venv").mkdir()
        self.assertIsNone(L.venv_base_pythonw(root / "venv"))  # no pyvenv.cfg
        (root / "venv" / "pyvenv.cfg").write_text(f"home = {root / 'base'}\n", encoding="utf-8")
        self.assertEqual(L.venv_base_pythonw(root / "venv"), root / "base" / "pythonw.exe")
        (root / "venv" / "pyvenv.cfg").write_text(f"home = {root / 'missing'}\n", encoding="utf-8")
        self.assertIsNone(L.venv_base_pythonw(root / "venv"))

    @unittest.skipIf(os.name == "nt", "POSIX check")
    def test_smart_app_control_is_off_on_other_systems(self):
        self.assertFalse(L.smart_app_control_on())


if __name__ == "__main__":
    unittest.main()
