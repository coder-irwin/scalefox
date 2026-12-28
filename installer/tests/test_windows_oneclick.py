"""28 Dec 2026 (owner: one-click setup on a fresh Windows laptop, fixed port, everything set up): a busy port 5077 picks
the next free port by itself (unless a port was chosen by hand), a missing Chrome is installed with Google's own
installer after Windows confirms Google's signature, and Scalefox-Setup.bat is the one file to download."""
from __future__ import annotations

import os
import subprocess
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


class OneFileSetupTests(unittest.TestCase):
    BAT = (REPO / "Scalefox-Setup.bat").read_bytes()

    def test_windows_line_endings_and_ascii(self):
        self.assertIn(b"\r\n", self.BAT)
        self.assertNotIn(b"\n", self.BAT.replace(b"\r\n", b""))
        self.BAT.decode("ascii")

    def test_downloads_the_newest_published_release_and_runs_the_one_click_installer(self):
        text = self.BAT.decode("ascii")
        self.assertIn("https://api.github.com/repos/coder-irwin/scalefox/releases/latest", text)
        self.assertIn("/archive/refs/tags/", text)
        self.assertIn(r'call "%LOCALAPPDATA%\ScalefoxSetup\scalefox\INSTALL_WINDOWS.bat" %*', text)
        ps = text.split('-Command "', 1)[1].split('"\r\n', 1)[0]
        self.assertNotIn("%", ps)   # cmd would expand it
        self.assertNotIn('"', ps)   # the PowerShell text sits inside cmd's double quotes

    def test_release_workflow_attaches_it(self):
        wf = (REPO / ".github" / "workflows" / "release.yml").read_text(encoding="utf-8")
        self.assertIn("Scalefox-Setup.bat", wf.split("gh release create", 1)[1])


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
