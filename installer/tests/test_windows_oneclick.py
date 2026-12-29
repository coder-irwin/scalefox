"""28 Dec 2026 (owner: one-click setup on a fresh Windows laptop, fixed port, everything set up): a busy port 5077 picks
the next free port by itself (unless a port was chosen by hand), a missing Chrome is installed with Google's own
installer after Windows confirms Google's signature, and Scalefox-Setup.bat is the one file to download."""
from __future__ import annotations

import os
import subprocess
import sys
import unittest
from pathlib import Path
from unittest import mock

import support as S
import install as I

REPO = Path(__file__).resolve().parents[2]


class PortChosenAutomaticallyTests(unittest.TestCase):
    def make(self, port, extra_args=(), keep_env_port=False):
        root = S.make_tmp("oneclick-port-")
        self.addCleanup(S.cleanup_tmp, root)
        env = S.make_env(root, port)
        if not keep_env_port:
            env.pop("SCALEFOX_PORT", None)
        self.enterContext(mock.patch.dict(os.environ, env, clear=True))
        inst = I.Installer(I.build_parser().parse_args(list(extra_args)), system="Windows")
        inst.install_root.mkdir(parents=True)
        inst.setup_logging(root / "port.log")
        self.enterContext(mock.patch.object(I, "windows_excluded_ranges", return_value=[]))
        return inst

    def busy_on(self, *ports):
        return mock.patch.object(I, "port_problem", side_effect=lambda p, *a, **k: "busy" if p in ports else "")

    def test_busy_default_port_moves_to_the_next_free_one(self):
        inst = self.make(7631)
        expected = I.suggest_port(5077, [])  # the next free port on this computer (suggest_port probes for real)
        with self.busy_on(5077), mock.patch.object(I.L, "resolve_port", return_value=5077):
            inst.check_port()
        self.assertEqual(inst.port(), expected)
        self.assertTrue(any(f"uses port {expected} instead" in w for w in inst.warnings), inst.warnings)

    def test_reserved_port_also_moves(self):
        inst = self.make(7632)
        expected = I.suggest_port(5077, [])
        with mock.patch.object(I, "port_problem", side_effect=lambda p, *a, **k: "reserved" if p == 5077 else ""), \
                mock.patch.object(I.L, "resolve_port", return_value=5077):
            inst.check_port()
        self.assertEqual(inst.port(), expected)

    def test_port_chosen_by_hand_still_stops_with_the_reason(self):
        inst = self.make(7633, extra_args=["--port", "5090"])
        with self.busy_on(5090), self.assertRaises(I.InstallError) as ctx:
            inst.check_port()
        self.assertIn("already used by another program", str(ctx.exception))

    def test_port_from_the_environment_counts_as_chosen_by_hand(self):
        inst = self.make(7634, keep_env_port=True)
        with self.busy_on(7634), self.assertRaises(I.InstallError):
            inst.check_port()

    def test_free_port_is_kept(self):
        inst = self.make(7635)
        with self.busy_on(), mock.patch.object(I.L, "resolve_port", return_value=5077):
            inst.check_port()
        self.assertEqual(inst.port(), 5077)


class ChromeInstalledWhenMissingTests(unittest.TestCase):
    def make(self, port, extra_args=()):
        root = S.make_tmp("oneclick-chrome-")
        self.addCleanup(S.cleanup_tmp, root)
        self.enterContext(mock.patch.dict(os.environ, S.make_env(root, port), clear=True))
        inst = I.Installer(I.build_parser().parse_args(list(extra_args)), system="Windows")
        inst.dry_system = False
        inst.install_root.mkdir(parents=True)
        inst.setup_logging(root / "chrome.log")
        return inst

    def test_missing_chrome_is_downloaded_checked_and_installed(self):
        inst = self.make(7636)
        found = iter([None, r"C:\Users\Example\AppData\Local\Google\Chrome\Application\chrome.exe"])
        ran = []
        with mock.patch.object(I, "find_chrome", side_effect=lambda *a, **k: next(found)), \
                mock.patch.object(I, "download", side_effect=lambda url, dest, timeout=0: Path(dest).write_bytes(b"x")) as dl, \
                mock.patch.object(inst, "chrome_signed_by_google", return_value=True), \
                mock.patch.object(inst, "run", side_effect=lambda cmd, **k: ran.append(cmd) or subprocess.CompletedProcess(cmd, 0, "", "")):
            inst.check_chrome()
        self.assertIn("needsadmin%3Dfalse", dl.call_args[0][0])  # Google's per-user installer
        self.assertTrue(ran and ran[0][1:] == ["/silent", "/install"], ran)
        self.assertFalse(inst.warnings, inst.warnings)
        self.assertFalse((inst.install_root / "downloads" / "ChromeSetup.exe").exists())  # removed afterwards

    def test_installer_not_signed_by_google_is_never_run(self):
        inst = self.make(7637)
        with mock.patch.object(I, "find_chrome", return_value=None), \
                mock.patch.object(I, "download", side_effect=lambda url, dest, timeout=0: Path(dest).write_bytes(b"x")), \
                mock.patch.object(inst, "chrome_signed_by_google", return_value=False), \
                mock.patch.object(inst, "run") as run:
            inst.check_chrome()
        run.assert_not_called()
        self.assertTrue(any("not validly signed by Google" in w for w in inst.warnings), inst.warnings)
        self.assertTrue(any("Google Chrome is not installed" in w for w in inst.warnings), inst.warnings)  # link shown

    def test_download_failure_falls_back_to_the_link(self):
        inst = self.make(7638)
        with mock.patch.object(I, "find_chrome", return_value=None), \
                mock.patch.object(I, "download", side_effect=I.InstallError("Download failed: x")):
            inst.check_chrome()
        self.assertTrue(any("Google Chrome is not installed" in w for w in inst.warnings), inst.warnings)

    def test_no_chrome_install_only_says_so(self):
        inst = self.make(7639, extra_args=["--no-chrome-install"])
        with mock.patch.object(I, "find_chrome", return_value=None), mock.patch.object(I, "download") as dl:
            inst.check_chrome()
        dl.assert_not_called()
        self.assertTrue(any("Google Chrome is not installed" in w for w in inst.warnings))

    def test_chrome_present_is_left_alone(self):
        inst = self.make(7640)
        with mock.patch.object(I, "find_chrome", return_value=r"C:\Program Files\Google\Chrome\Application\chrome.exe"), \
                mock.patch.object(I, "download") as dl:
            inst.check_chrome()
        dl.assert_not_called()

    def test_signature_check_needs_a_valid_signature_and_google_as_signer(self):
        inst = self.make(7641)
        google = "CN=Google LLC, O=Google LLC, L=Mountain View, S=California, C=US"
        cases = [(True, google, True), (True, "CN=Example Corp, O=Example Corp", False), (False, google, False),
                 (None, google, False), (True, "", False)]
        for valid, subject, ok in cases:
            with mock.patch.object(I, "windows_signature_valid", return_value=valid), \
                    mock.patch.object(inst, "run", return_value=subprocess.CompletedProcess([], 0, subject, "")):
                self.assertEqual(inst.chrome_signed_by_google(Path("ChromeSetup.exe")), ok, (valid, subject))


def setup_powershell(bat_text: str) -> str:
    """The PowerShell program inside Scalefox-Setup.bat (the -Command "..." text). The file has CRLF line ends; a
    text-mode read turns them into LF (29 Dec 2026, GitHub Windows: the parse test then took the rest of the .bat)."""
    return bat_text.replace("\r\n", "\n").split('-Command "', 1)[1].split('"\n', 1)[0]


def unbalanced(ps: str) -> str:
    """'' when (), {} and [] pair up outside PowerShell's single-quoted strings ('' is a quote inside one)."""
    pairs, stack, i, in_str = {")": "(", "}": "{", "]": "["}, [], 0, False
    while i < len(ps):
        c = ps[i]
        if in_str:
            if c == "'" and ps[i + 1:i + 2] == "'":
                i += 1
            elif c == "'":
                in_str = False
        elif c == "'":
            in_str = True
        elif c in "({[":
            stack.append((c, i))
        elif c in ")}]":
            if not stack or stack[-1][0] != pairs[c]:
                return f"unexpected {c!r} at {i}: ...{ps[max(0, i - 60):i + 1]}"
            stack.pop()
        i += 1
    if in_str:
        return "a single-quoted string is not closed"
    return f"not closed: {stack[-1][0]!r} at {stack[-1][1]}" if stack else ""


class OneFileSetupTests(unittest.TestCase):
    BAT = (REPO / "Scalefox-Setup.bat").read_bytes()
    TEXT = BAT.decode("ascii", "replace")
    PS = setup_powershell(TEXT)

    def test_windows_line_endings_and_ascii(self):
        self.assertIn(b"\r\n", self.BAT)
        self.assertNotIn(b"\n", self.BAT.replace(b"\r\n", b""))
        self.BAT.decode("ascii")

    def test_downloads_the_newest_published_release_and_runs_the_one_click_installer(self):
        self.assertIn("$repo='coder-irwin/scalefox'", self.PS)
        self.assertIn("$api='https://api.github.com/repos/'+$repo", self.PS)
        self.assertIn("$web='https://github.com/'+$repo", self.PS)
        self.assertIn("($api+'/releases/latest')", self.PS)
        self.assertIn("/archive/refs/tags/", self.PS)
        self.assertIn(r'call "%LOCALAPPDATA%\ScalefoxSetup\scalefox\INSTALL_WINDOWS.bat" %*', self.TEXT)
        self.assertNotIn("%", self.PS)   # cmd would expand it
        self.assertNotIn('"', self.PS)   # the PowerShell text sits inside cmd's double quotes
        self.assertEqual(unbalanced(self.PS), "")
        self.assertLess(len(self.TEXT.split("\r\n")[[i for i, l in enumerate(self.TEXT.split("\r\n"))
                                                     if l.startswith("powershell ")][0]]), 8000)  # cmd line limit

    def test_balance_checker_finds_a_typo(self):
        self.assertEqual(unbalanced("if ($a) { 'x)' }"), "")
        self.assertEqual(unbalanced("Write-Host 'it''s ok'"), "")
        self.assertIn("not closed", unbalanced("if ($a) { 'x' "))
        self.assertIn("unexpected", unbalanced("if ($a)) { }"))

    def test_zip_is_checked_against_sha256sums_when_the_release_has_one(self):
        # 29 Dec 2026 (pipeline audit G5): only a 404 (a release from before SHA256SUMS) falls back to GitHub's source
        # zip; any other error, an unlisted zip or a different hash stops before anything is installed
        ps = self.PS
        self.assertIn("/releases/download/'+$t+'/SHA256SUMS'", ps)
        self.assertIn("if ((Get-Code $_) -ne 404) { throw }", ps)
        self.assertIn("$n='Scalefox-'+$t+'.zip'", ps)
        self.assertIn("Get-FileHash -Algorithm SHA256 -LiteralPath $z", ps)
        self.assertIn("if ($got -ne $want) { Remove-Item -LiteralPath $z -Force; throw ('checksum mismatch", ps)
        self.assertIn("does not list ' + $n", ps)
        self.assertLess(ps.index("checksum mismatch"), ps.index("ExtractToDirectory"))

    def test_test_download_address_only_inside_github_actions_and_only_localhost(self):
        ps = self.PS
        self.assertIn("if ($test -and ($env:GITHUB_ACTIONS -ne 'true')) {", ps)
        self.assertIn("$test=''", ps)  # ignored on a client
        self.assertIn("$test -notmatch '^http://127[.]0[.]0[.]1:[0-9]+$'", ps)
        self.assertLess(ps.index("GITHUB_ACTIONS"), ps.index("$api=$test"))

    def test_version_pin_argument_or_environment(self):
        lines = self.TEXT.split("\r\n")
        self.assertIn('set "SCALEFOX_SETUP_PIN=%SCALEFOX_VERSION%"', lines)
        self.assertIn('if /i not "%ARG1:~0,1%"=="v" goto download', lines)
        self.assertIn('call set "PINNED_ARGS=%%PINNED_ARGS:*%ARG1%=%%"', lines)
        self.assertIn(r'call "%LOCALAPPDATA%\ScalefoxSetup\scalefox\INSTALL_WINDOWS.bat" %PINNED_ARGS%', lines)
        self.assertIn("$pin=[string]$env:SCALEFOX_SETUP_PIN", self.PS)
        self.assertIn("($api+'/releases/tags/'+$pin)", self.PS)
        self.assertIn("is not a published release", self.PS)

    def test_release_workflow_attaches_it(self):
        wf = (REPO / ".github" / "workflows" / "release.yml").read_text(encoding="utf-8")
        create = wf.split("gh release create", 1)[1]
        for name in ("Scalefox-Setup.bat", "Scalefox-$TAG.zip", "Scalefox-$TAG.tar.gz", "SHA256SUMS"):
            self.assertIn(name, create)


@unittest.skipUnless(os.name == "nt", "needs Windows (runs the real Scalefox-Setup.bat)")
class SetupBatRunsOnWindowsTests(unittest.TestCase):
    """The real Scalefox-Setup.bat from a folder with a space, LOCALAPPDATA under "First Last", against a local fake
    GitHub (windows_setup_e2e.FakeGitHub). The downloaded zip holds a stand-in INSTALL_WINDOWS.bat that only writes
    the arguments it got, so this checks the download, checksum, pin and argument handling in seconds."""
    TAG = "v1.2.3"

    def setUp(self):
        sys.path.insert(0, str(REPO / ".github" / "workflows" / "support"))
        self.addCleanup(sys.path.remove, str(REPO / ".github" / "workflows" / "support"))
        import windows_setup_e2e as W
        self.W = W
        self.root = S.make_tmp("setup bat ")
        self.addCleanup(S.cleanup_tmp, self.root)
        self.local = self.root / "First Last" / "AppData" / "Local"
        self.local.mkdir(parents=True)
        self.bat = self.root / "Down loads" / "Scalefox-Setup.bat"
        self.bat.parent.mkdir()
        self.bat.write_bytes((REPO / "Scalefox-Setup.bat").read_bytes())
        self.args_file = self.root / "installer-args.txt"
        self.gh = W.FakeGitHub()
        self.addCleanup(self.gh.server.server_close)
        self.addCleanup(self.gh.server.shutdown)
        self.zip = self.make_zip()
        self.publish(self.TAG, sums=True)

    def make_zip(self) -> bytes:
        import io
        import zipfile
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as zf:
            zf.writestr("scalefox-1.2.3/INSTALL_WINDOWS.bat",
                        '@echo off\r\n>"%SETUP_TEST_ARGS%" echo(%*\r\nexit /b 0\r\n')
            zf.writestr("scalefox-1.2.3/VERSION", "1.2.3\n")
        return buf.getvalue()

    def publish(self, tag, sums=True, sums_hash=None):
        import hashlib
        name = f"Scalefox-{tag}.zip"
        assets = {name: self.zip}
        if sums:
            assets["SHA256SUMS"] = f"{sums_hash or hashlib.sha256(self.zip).hexdigest()}  {name}\n".encode()
        self.gh.assets[tag] = assets
        self.gh.zips[tag] = self.zip
        self.gh.released.add(tag)
        self.gh.latest = tag

    def run_setup(self, *args, env_extra=None, drop=()):
        env = {k: v for k, v in os.environ.items() if not k.upper().startswith(("SCALEFOX_", "SALEFOX_"))}
        env.update({"LOCALAPPDATA": str(self.local), "SCALEFOX_NO_PAUSE": "1", "GITHUB_ACTIONS": "true",
                    "SCALEFOX_SETUP_TEST_BASE": self.gh.base, "SETUP_TEST_ARGS": str(self.args_file)})
        env.update(env_extra or {})
        for k in drop:
            env.pop(k, None)
        proc = subprocess.run(self.W.cmd_line(self.bat, *args), env=env, capture_output=True, text=True,
                              errors="replace", timeout=300, stdin=subprocess.DEVNULL)
        return proc.returncode, proc.stdout + proc.stderr

    def installer_args(self):
        return self.args_file.read_text(errors="replace").strip() if self.args_file.exists() else None

    def test_newest_release_checksum_ok_and_options_passed_on(self):
        code, out = self.run_setup("--port", "5080", "--no-browser")
        self.assertEqual(code, 0, out)
        self.assertIn("Checksum OK", out)
        self.assertEqual(self.installer_args(), "--port 5080 --no-browser")
        self.assertTrue(any(p.endswith("/releases/latest") for p in self.gh.requests), self.gh.requests)
        self.assertTrue(any(p.endswith(f"/releases/download/{self.TAG}/Scalefox-{self.TAG}.zip")
                            for p in self.gh.requests))
        self.assertTrue((self.local / "ScalefoxSetup" / "scalefox" / "INSTALL_WINDOWS.bat").is_file())

    def test_checksum_mismatch_installs_nothing(self):
        self.publish(self.TAG, sums_hash="0" * 64)
        code, out = self.run_setup("--port", "5080")
        self.assertNotEqual(code, 0, out)
        self.assertIn("checksum mismatch", out)
        self.assertIsNone(self.installer_args())

    def test_release_without_sha256sums_uses_the_github_source_zip(self):
        self.publish(self.TAG, sums=False)
        code, out = self.run_setup()
        self.assertEqual(code, 0, out)
        self.assertIn("released before checksums were published", out)
        self.assertTrue(any(p.endswith(f"/archive/refs/tags/{self.TAG}.zip") for p in self.gh.requests))

    def test_version_argument_pins_and_the_rest_goes_to_the_installer(self):
        self.publish("v1.2.4")  # newer "latest": must NOT be used
        code, out = self.run_setup(self.TAG, "--port", "5080")
        self.assertEqual(code, 0, out)
        self.assertIn(f"Scalefox version chosen: {self.TAG}", out)
        self.assertEqual(self.installer_args(), "--port 5080")
        self.assertFalse(any(p.endswith("/releases/latest") for p in self.gh.requests), self.gh.requests)
        self.assertTrue(any(p.endswith(f"/releases/tags/{self.TAG}") for p in self.gh.requests))

    def test_version_from_the_environment(self):
        self.publish("v1.2.4")
        code, out = self.run_setup("--port", "5080", env_extra={"SCALEFOX_VERSION": self.TAG})
        self.assertEqual(code, 0, out)
        self.assertIn(f"Scalefox version chosen: {self.TAG}", out)
        self.assertEqual(self.installer_args(), "--port 5080")

    def test_unpublished_version_is_refused(self):
        code, out = self.run_setup("v9.9.9")
        self.assertNotEqual(code, 0, out)
        self.assertIn("is not a published release", out)
        self.assertIsNone(self.installer_args())

    def test_test_address_is_ignored_outside_github_actions(self):
        # a bad pin makes it stop before any download, so nothing reaches the real GitHub here
        code, out = self.run_setup(env_extra={"SCALEFOX_VERSION": "v1"}, drop=("GITHUB_ACTIONS",))
        self.assertNotEqual(code, 0, out)
        self.assertIn("SCALEFOX_SETUP_TEST_BASE is ignored", out)
        self.assertIn("not a Scalefox version", out)
        self.assertEqual(self.gh.requests, [])

    def test_test_address_must_be_localhost(self):
        code, out = self.run_setup(env_extra={"SCALEFOX_SETUP_TEST_BASE": "http://example.com:80"})
        self.assertNotEqual(code, 0, out)
        self.assertIn("must be http://127.0.0.1:PORT", out)

    def test_powershell_parses_the_program(self):
        ps1 = self.root / "setup-program.ps1"
        ps1.write_text(setup_powershell((REPO / "Scalefox-Setup.bat").read_text(encoding="ascii")),
                       encoding="utf-8-sig")
        check = ("$e = $null; [void][System.Management.Automation.Language.Parser]::ParseFile($env:PS1, "
                 "[ref]$null, [ref]$e); if ($e) { $e | ForEach-Object { $_.Message }; exit 1 }")
        proc = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", check], capture_output=True,
                              text=True, timeout=120, env={**os.environ, "PS1": str(ps1), "PSModulePath": ""})
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)


@unittest.skipUnless(os.name == "nt", "needs Windows")
class SignatureCheckOnWindowsTests(unittest.TestCase):
    def test_a_microsoft_signed_file_is_valid_but_not_google(self):
        root = S.make_tmp("oneclick-sig-")
        self.addCleanup(S.cleanup_tmp, root)
        self.enterContext(mock.patch.dict(os.environ, S.make_env(root, 7642), clear=True))
        inst = I.Installer(I.build_parser().parse_args([]), system="Windows")
        inst.dry_system = False
        inst.install_root.mkdir(parents=True)
        inst.setup_logging(root / "sig.log")
        system32 = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32"
        self.assertFalse(inst.chrome_signed_by_google(system32 / "notepad.exe"))  # real checks: not Google
        unsigned = Path(S.make_tmp("oneclick-unsigned-")) / "x.exe"
        unsigned.write_bytes(b"MZ" + b"\0" * 64)
        self.assertFalse(I.windows_signature_valid(unsigned))  # WinVerifyTrust: no valid signature


if __name__ == "__main__":
    unittest.main()
