"""28 Dec 2026 (client's Windows 11 laptop, Smart App Control ON): the start-at-login task falls back to python.exe
(pythonw.exe is blocked), which opens a console window. The launcher hides that window only when every process in
the console is Python (the window was made for the launcher), never a terminal the person opened."""
from __future__ import annotations

import os
import subprocess
import sys
import unittest
from pathlib import Path
from unittest import mock

import support as S  # noqa: F401  (puts installer/ on sys.path like the other modules)
import launcher as L


class ConsoleIsOursTests(unittest.TestCase):
    def test_only_python_processes_is_ours(self):
        self.assertTrue(L.console_is_ours(["python.exe", "python.exe"]))   # venv redirector + real interpreter
        self.assertTrue(L.console_is_ours(["PYTHON.EXE"]))
        self.assertTrue(L.console_is_ours(["pythonw.exe", "python.exe"]))

    def test_a_terminal_in_the_console_is_never_ours(self):
        for shell in ("cmd.exe", "powershell.exe", "pwsh.exe", "WindowsTerminal.exe", "bash.exe", "OpenConsole.exe"):
            self.assertFalse(L.console_is_ours([shell, "python.exe", "python.exe"]), shell)

    def test_empty_or_unknown_is_not_ours(self):
        self.assertFalse(L.console_is_ours([]))
        self.assertFalse(L.console_is_ours(["", "python.exe"]))


class HideOwnConsoleTests(unittest.TestCase):
    @unittest.skipIf(os.name == "nt", "POSIX check")
    def test_not_windows_does_nothing(self):
        self.assertFalse(L.hide_own_console())

    @unittest.skipUnless(os.name == "nt", "needs Windows")
    def test_console_shared_with_a_shell_is_left_visible(self):
        # A child python in this test's console shares it with the runner's shell (bash/pwsh/cmd): never ours.
        code = "import launcher, sys; sys.exit(0 if launcher.hide_own_console() is False else 3)"
        r = subprocess.run([sys.executable, "-c", code], cwd=str(Path(L.__file__).parent), timeout=60)
        self.assertEqual(r.returncode, 0)

    @unittest.skipUnless(os.name == "nt", "needs Windows")
    def test_own_new_console_is_hidden(self):
        # A python started with CREATE_NEW_CONSOLE owns its console alone: it is ours and gets hidden.
        code = "import launcher, sys; sys.exit(0 if launcher.hide_own_console() is True else 4)"
        r = subprocess.run([sys.executable, "-c", code], cwd=str(Path(L.__file__).parent), timeout=60,
                           creationflags=0x00000010)  # CREATE_NEW_CONSOLE
        self.assertEqual(r.returncode, 0)

    def test_stop_and_status_never_touch_the_console(self):
        with mock.patch.object(L, "hide_own_console") as hide, \
                mock.patch.object(L, "stop_running", return_value=True), \
                mock.patch.object(L, "resolve_roots", return_value=(Path("/nonexistent/a"), Path("/nonexistent/b"))), \
                mock.patch.object(L, "resolve_port", return_value=5077), \
                mock.patch.object(L, "run_dir", return_value=Path("/nonexistent/run")):
            L.main(["--stop"])
        hide.assert_not_called()


if __name__ == "__main__":
    unittest.main()
