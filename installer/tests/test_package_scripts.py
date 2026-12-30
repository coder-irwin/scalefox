"""30 Dec 2026: rules for the install / update scripts in the release zip.

Windows files (.bat, .ps1, README-WINDOWS.txt): pure ASCII and CRLF (cmd.exe and Windows PowerShell 5.1 misread
other bytes silently), .bat files start PowerShell with -NoProfile -ExecutionPolicy Bypass -File, cd /d "%~dp0" and
pause at the end; on Windows every .ps1 is parsed by the real Windows PowerShell 5.1 (0 errors) and the helper
functions are run. Mac files (.command, mac/*.sh): LF only, executable, bash -n clean, and the install finder /
folder checks of mac/common.sh behave as documented (run on macOS and Linux)."""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import support as S  # noqa: E402

ROOT = S.REPO_ROOT
WIN_FILES = sorted({*ROOT.glob("*.bat"), *(ROOT / "installer").glob("*.bat"), *(ROOT / "windows").glob("*.ps1"),
                    *(ROOT / "installer").glob("*.ps1"), ROOT / "README-WINDOWS.txt"})
MAC_FILES = sorted({*ROOT.glob("*.command"), *(ROOT / "installer").glob("*.command"), *(ROOT / "mac").glob("*.sh")})
NEW_BATS = [ROOT / "Setup (Windows).bat", ROOT / "Update (Windows).bat"]
PS1 = sorted({*(ROOT / "windows").glob("*.ps1"), *(ROOT / "installer").glob("*.ps1")})
BASH = shutil.which("bash")


def git_mode(path: Path) -> str:
    try:
        out = subprocess.run(["git", "-C", str(ROOT), "ls-files", "-s", "--", str(path.relative_to(ROOT))],
                             capture_output=True, text=True, timeout=30).stdout
    except (OSError, subprocess.TimeoutExpired):
        return ""
    return out.split(" ", 1)[0] if out else ""


class FileRulesTests(unittest.TestCase):
    def test_expected_files_exist(self):
        for rel in ("Setup (Windows).bat", "Update (Windows).bat", "Install (Mac).command", "Update (Mac).command",
                    "windows/setup.ps1", "windows/update.ps1", "windows/common.ps1", "mac/setup.sh", "mac/update.sh",
                    "mac/common.sh", "README-WINDOWS.txt", "README-MAC.txt", "VERSION"):
            self.assertTrue((ROOT / rel).is_file(), rel)

    def test_windows_files_are_ascii_and_crlf(self):
        self.assertGreaterEqual(len(WIN_FILES), 8)
        for f in WIN_FILES:
            with self.subTest(file=f.name):
                raw = f.read_bytes()
                bad = [i for i, b in enumerate(raw) if b > 126 or (b < 32 and b not in (9, 10, 13))]
                self.assertEqual(bad[:5], [], f"{f.name}: non-ASCII bytes at {bad[:5]}")
                lf = raw.count(b"\n")
                self.assertGreater(lf, 0)
                self.assertEqual(raw.count(b"\r\n"), lf, f"{f.name}: every line must end with CRLF")
                self.assertNotIn(b"\xef\xbb\xbf", raw[:3], "no BOM")

    def test_mac_files_are_lf_and_executable(self):
        self.assertGreaterEqual(len(MAC_FILES), 6)
        for f in MAC_FILES:
            with self.subTest(file=f.name):
                raw = f.read_bytes()
                self.assertNotIn(b"\r", raw, f"{f.name}: bash refuses CR")
                self.assertTrue(raw.startswith(b"#!/bin/bash") or raw.startswith(b"#!/bin/sh"), f.name)
                raw.decode("ascii")
                mode = git_mode(f)
                if mode:
                    self.assertEqual(mode, "100755", f"{f.name} must be executable in git")
                elif not S.IS_WIN:
                    self.assertTrue(os.access(f, os.X_OK), f"{f.name} must be executable")

    def test_bat_files_follow_the_rules(self):
        for f in NEW_BATS:
            with self.subTest(file=f.name):
                text = f.read_text(encoding="ascii")
                self.assertIn('cd /d "%~dp0"', text)
                self.assertRegex(text, r'powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0windows\\[a-z]+\.ps1" %\*')
                self.assertIn("pause", text)
                self.assertIn("SCALEFOX_NO_PAUSE", text)
                self.assertIn("Extract All", text, "explains what to do when run from inside the ZIP")
                # a folder name with ')' breaks a parenthesised block that expands %~dp0
                for block in re.findall(r"\(([^()]*)\)", text):
                    self.assertNotIn("%~dp0", block)

    def test_no_powershell_7_only_syntax(self):
        """Cheap guard on every OS (the real check is the Windows PowerShell 5.1 parser below / PSScriptAnalyzer)."""
        for f in PS1:
            for n, line in enumerate(f.read_text(encoding="ascii").splitlines(), 1):
                code = re.sub(r"'[^']*'|\"[^\"]*\"", "''", line.split("#", 1)[0])
                for token, why in ((r"\?\?", "?? (PS 7)"), (r"&&|\|\|", "&& / || (PS 7)"), (r"\?\.", "?. (PS 7)"),
                                   (r"-Parallel\b", "-Parallel (PS 7)"), (r"\s\?\s.*\s:\s", "ternary (PS 7)")):
                    with self.subTest(file=f.name, line=n):
                        self.assertIsNone(re.search(token, code), f"{f.name}:{n} uses {why}: {line.strip()}")

    def test_scripts_never_store_or_type_passwords(self):
        for f in PS1 + MAC_FILES:
            text = f.read_text(encoding="ascii").lower()
            for word in ("read-host -assecurestring", "convertto-securestring", "sudo ", "runas", "-verb runas"):
                self.assertNotIn(word, text, f"{f.name}: {word}")


@unittest.skipUnless(S.IS_WIN, "Windows PowerShell 5.1 runs only on Windows")
class WindowsPowerShellTests(unittest.TestCase):
    def ps(self, script: str, env=None) -> subprocess.CompletedProcess:
        return subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
                               "-Command", script], capture_output=True, text=True, timeout=300, env=env)

    def test_parsed_by_windows_powershell_51_without_errors(self):
        for f in PS1:
            with self.subTest(file=f.name):
                out = self.ps("$t=$null;$e=$null;[void][System.Management.Automation.Language.Parser]::ParseFile("
                              f"'{f}',[ref]$t,[ref]$e); 'V=' + $PSVersionTable.PSVersion.Major + '.' + "
                              "$PSVersionTable.PSVersion.Minor; 'ERRORS=' + $e.Count; $e | % { $_.Message }")
                self.assertIn("V=5.1", out.stdout, out.stdout + out.stderr)
                self.assertIn("ERRORS=0", out.stdout, out.stdout + out.stderr)

    def test_helper_functions(self):
        # ASCII folder names here: the job without UTF-8 mode decodes PowerShell's console output with the ANSI code
        # page, so a non-ASCII name would only differ in how it is printed (GitHub run 52705246939). Non-ASCII user
        # folders are covered by the installer's own tests (C:\\Users\\First Last, Tëst temp folders).
        S.TMP_BASE.mkdir(parents=True, exist_ok=True)
        tmp = Path(tempfile.mkdtemp(prefix="ps helpers Test ", dir=str(S.TMP_BASE)))
        self.addCleanup(shutil.rmtree, str(tmp), True)
        inst = tmp / "Program Files Here" / "Scalefox"
        (inst / "releases" / "v1.0.7").mkdir(parents=True)
        (inst / "install-state.json").write_text("{}")
        (inst / "current.txt").write_text("v1.0.7\n")
        (tmp / "loc").mkdir()
        (tmp / "loc" / "install_path.txt").write_text(f"{inst}\ndata={tmp / 'Data X'}\n", encoding="utf-8")
        good = tmp / "Downloads" / "scalefox-1.0.8"
        (good / "installer").mkdir(parents=True)
        (good / "VERSION").write_text("1.0.8\n")
        (good / "installer" / "install.py").write_text("#")
        env = dict(os.environ, SCALEFOX_LOCATION_DIR=str(tmp / "loc"))
        common = ROOT / "windows" / "common.ps1"
        script = f"""$ErrorActionPreference='Stop'; . '{common}'
$f = Find-ScalefoxInstall; 'FOUND=' + $f.Path; 'DATA=' + $f.Data; 'HOW=' + $f.How
'INSTALLED=' + (Get-InstalledVersion $f.Path)
'GOOD=[' + (Get-BadLocationReason '{good}' @('VERSION','installer\\install.py')) + ']'
'ZIP=' + (Get-BadLocationReason 'C:\\Users\\x\\Downloads\\scalefox.zip\\scalefox-1.0.8' @())
'TEMP=' + (Get-BadLocationReason (Join-Path $env:TEMP 'scalefox-unzipped-here') @())
'MISSING=' + (Get-BadLocationReason '{good}' @('updater\\update.py'))
'NEWER=' + ((ConvertTo-Version '1.0.10') -gt (ConvertTo-Version 'v1.0.9'))
'BADVER=' + ($null -eq (ConvertTo-Version 'banana'))
"""
        out = self.ps(script, env=env)
        o = out.stdout
        self.assertIn(f"FOUND={inst}", o, o + out.stderr)
        self.assertIn(f"DATA={tmp / 'Data X'}", o)
        self.assertIn("HOW=location note", o)
        self.assertIn("INSTALLED=1.0.7", o)
        self.assertIn("GOOD=[]", o)
        self.assertIn("ZIP=These files are still inside the ZIP", o)
        self.assertIn("TEMP=This folder is a temporary folder", o)
        self.assertIn("MISSING=This folder is incomplete: updater\\update.py", o)
        self.assertIn("NEWER=True", o)
        self.assertIn("BADVER=True", o)


@unittest.skipIf(S.IS_WIN or not BASH, "bash scripts run on macOS / Linux")
class MacScriptTests(unittest.TestCase):
    def setUp(self):
        S.TMP_BASE.mkdir(parents=True, exist_ok=True)
        self.tmp = Path(tempfile.mkdtemp(prefix="mac scripts ", dir=str(S.TMP_BASE)))
        self.addCleanup(shutil.rmtree, str(self.tmp), True)
        self.home = self.tmp / "home"
        (self.home / "Library" / "LaunchAgents").mkdir(parents=True)

    def sh(self, body: str, **env) -> subprocess.CompletedProcess:
        e = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": str(self.home), "TMPDIR": str(self.tmp / "t")}
        e.update(env)
        return subprocess.run([BASH, "-c", f'. "{ROOT / "mac" / "common.sh"}"; {body}'], capture_output=True,
                              text=True, timeout=60, env=e)

    def make_install(self, where: Path, tag="v1.0.7") -> Path:
        (where / "releases" / tag).mkdir(parents=True)
        (where / "install-state.json").write_text("{}")
        os.symlink(where / "releases" / tag, where / "current")
        return where

    def test_syntax(self):
        for f in MAC_FILES:
            with self.subTest(file=f.name):
                out = subprocess.run([BASH, "-n", str(f)], capture_output=True, text=True)
                self.assertEqual(out.returncode, 0, out.stderr)

    def test_find_install_prefers_the_location_note(self):
        inst = self.make_install(self.tmp / "Odd Place" / "Scalefox")
        self.make_install(self.home / "Scalefox", "v1.0.6")  # the usual folder holds another install
        loc = self.tmp / "loc"
        loc.mkdir()
        (loc / "install_path.txt").write_text(f"{inst}\ndata=/d d\n")
        out = self.sh("find_install; echo rc=$?", SCALEFOX_LOCATION_DIR=str(loc))
        lines = out.stdout.splitlines()
        self.assertEqual(lines[:2], [str(inst), "/d d"], out.stdout + out.stderr)
        self.assertIn("location note", lines[2])
        self.assertEqual(self.sh(f'installed_version "{inst}"').stdout, "1.0.7")

    def test_stale_note_falls_back_to_the_usual_folder(self):
        usual = self.make_install(self.home / "Scalefox", "v1.0.6")
        loc = self.tmp / "loc"
        loc.mkdir()
        (loc / "install_path.txt").write_text(f"{self.tmp / 'gone'}\n")
        out = self.sh("find_install", SCALEFOX_LOCATION_DIR=str(loc))
        self.assertEqual(out.stdout.splitlines()[0], str(usual), out.stdout)
        self.assertIn("not a Scalefox install", out.stderr, "the note goes to stderr: callers capture stdout")

    @unittest.skipUnless(Path("/usr/libexec/PlistBuddy").exists(), "macOS PlistBuddy")
    def test_find_install_from_the_launch_agent(self):
        import plistlib
        inst = self.make_install(self.tmp / "Elsewhere" / "Scalefox")
        plist = self.home / "Library" / "LaunchAgents" / "in.scalefox.user.plist"
        plist.write_bytes(plistlib.dumps({"Label": "in.scalefox.user", "WorkingDirectory": str(inst),
                                          "EnvironmentVariables": {"SCALEFOX_HOME": str(inst),
                                                                   "SCALEFOX_DATA_DIR": "/data dir"}}))
        out = self.sh("find_install", SCALEFOX_LOCATION_DIR=str(self.tmp / "none"))
        self.assertEqual(out.stdout.splitlines()[:2], [str(inst), "/data dir"], out.stdout + out.stderr)

    def test_nothing_installed(self):
        out = self.sh("find_install; echo rc=$?", SCALEFOX_LOCATION_DIR=str(self.tmp / "none"))
        self.assertIn("rc=1", out.stdout)

    def test_folder_checks(self):
        good = self.tmp / "Downloads" / "scalefox 1.0.8"
        (good / "updater").mkdir(parents=True)
        (good / "VERSION").write_text("1.0.8\n")
        (good / "updater" / "update.py").write_text("#")
        self.assertEqual(self.sh(f'bad_location_reason "{good}" VERSION updater/update.py').stdout.strip(), "")
        self.assertIn("incomplete", self.sh(f'bad_location_reason "{good}" mac/update.sh').stdout)
        tmpd = self.tmp / "t" / "x"
        self.assertIn("temporary folder", self.sh(f'bad_location_reason "{tmpd}"').stdout)
        self.assertIn("protected copy", self.sh('bad_location_reason "/private/var/AppTranslocation/X/d"').stdout)

    def test_versions(self):
        out = self.sh('compare_versions 1.0.10 1.0.9; compare_versions 1.0.8 1.0.8; compare_versions 1.0.7 1.1.0; '
                      'plain_version " v1.2.3 "; echo; is_version 1.2 || echo no')
        self.assertEqual(out.stdout.split(), ["1", "0", "-1", "1.2.3", "no"])

    def test_location_note_is_written_atomically(self):
        out = self.sh('write_location_note "/i i" "/d d"', SCALEFOX_LOCATION_DIR=str(self.tmp / "n"))
        self.assertEqual((self.tmp / "n" / "install_path.txt").read_text(), "/i i\ndata=/d d\n")
        self.assertEqual([p.name for p in (self.tmp / "n").iterdir()], ["install_path.txt"])
        self.assertTrue(out.stdout.endswith("install_path.txt"))


if __name__ == "__main__":
    unittest.main()
