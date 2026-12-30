"""29 Dec 2026 (Windows pipeline audit G4, G5, G7): the release pipeline's own logic, without GitHub.

- G7 ci.yml skips its push run ONLY for the exact "Release vX.Y.Z" commit whose tag already points at it (release.yml
  runs the full matrix on that commit); every other push, any error or doubt = CI runs
  (support/release_commit_check.py, and every ci.yml job waits for that answer but still runs when it is skipped).
- G5 the release files (zip, tar.gz, Scalefox-Setup.bat, SHA256SUMS) are built once, checked, and published unchanged
  (support/release_assets.py, release.yml verify-tag / windows-e2e / publish).
- G4 the Windows client-path gate (support/windows_setup_e2e.py): its matrix, environment, task / link checks and the
  fake GitHub it serves the release from. The Windows runs themselves only happen on GitHub's windows-latest.
Local only: temporary git repos, a fake GitHub on 127.0.0.1, nothing installed or pushed."""
import contextlib
import io
import json
import os
import shutil
import subprocess
import sys
import tarfile
import tempfile
import unittest
import urllib.error
import urllib.request
import zipfile
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
SUPPORT = REPO / ".github" / "workflows" / "support"
WORKFLOWS = REPO / ".github" / "workflows"


def _support(name):
    sys.path.insert(0, str(SUPPORT))
    try:
        return __import__(name)
    finally:
        sys.path.remove(str(SUPPORT))


def _git(cwd, *args):
    return subprocess.run(["git", "-c", "user.name=pipeline test", "-c", "user.email=pipeline@localhost",
                           "-c", "commit.gpgsign=false", "-c", "tag.gpgsign=false", *args],
                          cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


SHA = "a" * 40
OTHER = "b" * 40


class ReleaseCommitCheckTests(unittest.TestCase):
    def setUp(self):
        self.m = _support("release_commit_check")

    def decide(self, message, ls="", event="push", ref="refs/heads/main", sha=SHA, lookup=None):
        sleeps = []
        out = self.m.decide(event, ref, message, sha, lookup or (lambda tag: ls), tries=3, wait=1,
                            sleep=sleeps.append)
        return out, sleeps

    def test_exact_release_commit_with_its_tag_here_is_skipped(self):
        ls = f"{OTHER}\trefs/tags/v1.0.7\n{SHA}\trefs/tags/v1.0.7^{{}}\n"  # annotated: tag object + peeled commit
        (skip, why), _ = self.decide("Release v1.0.7\n", ls)
        self.assertTrue(skip, why)
        self.assertIn("release.yml runs the full CI matrix", why)
        (skip, _), _ = self.decide("Release v1.0.7", f"{SHA}\trefs/tags/v1.0.7\n")  # lightweight tag
        self.assertTrue(skip)

    def test_normal_commits_always_run(self):
        for msg in ("Fix Croma pop-up", "Release v1.0.7 and a fix", "Release v1.0.7\n\nmore text", "Release 1.0.7",
                    "release v1.0.7", "Release v1.0", "Merge Release v1.0.7", ""):
            (skip, why), sleeps = self.decide(msg, f"{SHA}\trefs/tags/v1.0.7\n")
            self.assertFalse(skip, (msg, why))
            self.assertEqual(sleeps, [], msg)  # a normal commit never waits

    def test_only_branch_pushes_can_be_skipped(self):
        ls = f"{SHA}\trefs/tags/v1.0.7\n"
        for event, ref in (("push", "refs/tags/v1.0.7"), ("pull_request", "refs/pull/1/merge"),
                           ("workflow_dispatch", "refs/heads/main")):
            (skip, _), _ = self.decide("Release v1.0.7", ls, event=event, ref=ref)
            self.assertFalse(skip, (event, ref))

    def test_tag_elsewhere_or_missing_or_error_runs(self):
        (skip, why), sleeps = self.decide("Release v1.0.7", f"{OTHER}\trefs/tags/v1.0.7\n")
        self.assertFalse(skip)
        self.assertEqual(sleeps, [])  # exists elsewhere: no waiting
        self.assertIn(OTHER[:12], why)
        (skip, why), sleeps = self.decide("Release v1.0.7", "")
        self.assertFalse(skip)
        self.assertEqual(len(sleeps), 2)  # looked 3 times for a tag pushed a moment later
        self.assertIn("not on GitHub", why)

        def boom(tag):
            raise RuntimeError("network down")
        (skip, why), _ = self.decide("Release v1.0.7", lookup=boom)
        self.assertFalse(skip)
        self.assertIn("network down", why)

    def test_tag_pushed_a_moment_later_is_found(self):
        answers = iter(["", f"{SHA}\trefs/tags/v1.0.7\n"])
        (skip, _), sleeps = self.decide("Release v1.0.7", lookup=lambda tag: next(answers))
        self.assertTrue(skip)
        self.assertEqual(len(sleeps), 1)

    def test_main_writes_the_output_and_fails_open(self):
        out = Path(tempfile.mkdtemp(prefix="salefox_rcc_")) / "out"
        self.addCleanup(shutil.rmtree, out.parent, True)
        env = {"GITHUB_EVENT_NAME": "push", "GITHUB_REF": "refs/heads/main", "HEAD_COMMIT_MESSAGE": "Fix x",
               "GITHUB_SHA": SHA, "GITHUB_OUTPUT": str(out), "GITHUB_REPOSITORY": "coder-irwin/scalefox"}
        from unittest import mock
        with mock.patch.dict(os.environ, env), contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(self.m.main(), 0)
        self.assertEqual(out.read_text(), "skip=false\n")


class CiWorkflowSkipTests(unittest.TestCase):
    """ci.yml: every job waits for release-commit and runs unless it said skip=true (also when it was skipped)."""

    def test_every_job_depends_on_the_release_commit_check(self):
        text = (WORKFLOWS / "ci.yml").read_text("utf-8")
        jobs = text[text.index("\njobs:\n"):]
        import re
        names = re.findall(r"^  ([a-z0-9-]+):$", jobs, re.M)
        self.assertEqual(names[0], "release-commit")
        self.assertGreaterEqual(len(names), 9, names)
        for name in names[1:]:
            block = jobs[jobs.index(f"\n  {name}:\n"):]
            nxt = [i for i in (block.find(f"\n  {n}:\n", 1) for n in names) if i > 0]
            block = block[:min(nxt)] if nxt else block
            self.assertIn("    needs: release-commit\n", block, name)
            self.assertIn("!cancelled() && needs.release-commit.outputs.skip != 'true'", block, name)
        head = jobs[jobs.index("\n  release-commit:\n"):jobs.index("\n  repo-checks:\n")]
        self.assertIn("if: github.event_name == 'push' && startsWith(github.ref, 'refs/heads/')", head)
        self.assertIn("HEAD_COMMIT_MESSAGE: ${{ github.event.head_commit.message }}", head)  # env, never inline
        self.assertIn("release_commit_check.py", head)

    def test_concurrency_fix_of_848541b_is_kept(self):
        text = (WORKFLOWS / "ci.yml").read_text("utf-8")
        self.assertIn("group: ci-${{ github.workflow }}-${{ github.ref }}-${{ inputs.only_macos == true && 'macos' "
                      "|| 'main' }}", text)

    def test_space_temp_smoke_step_is_kept(self):
        self.assertIn('TMP="$spaced" TEMP="$spaced" TMPDIR="$spaced" python "$RUN_TESTS" backend --smoke -v',
                      (WORKFLOWS / "ci.yml").read_text("utf-8"))


class ReleaseAssetsTests(unittest.TestCase):
    def setUp(self):
        self.m = _support("release_assets")
        self.root = Path(tempfile.mkdtemp(prefix="salefox_assets_"))
        self.addCleanup(shutil.rmtree, self.root, True)
        self.repo = self.root / "repo"
        self.repo.mkdir()
        (self.repo / ".gitattributes").write_text(
            "* text=auto eol=lf\n*.bat text eol=crlf\n*.ps1 text eol=crlf\nREADME-WINDOWS.txt text eol=crlf\n"
            "*.command text eol=lf\n*.sh text eol=lf\n", encoding="utf-8")
        (self.repo / "VERSION").write_text("1.2.3\n", encoding="utf-8")
        # the one-zip package files (30 Dec 2026): verify audits that they are all there with the right line endings
        for rel in self.m.PACKAGE_FILES:
            f = self.repo / rel
            f.parent.mkdir(parents=True, exist_ok=True)
            if rel.endswith((".command", ".sh")):
                f.write_bytes(b"#!/bin/bash\necho hi\n")
                f.chmod(0o755)
            elif rel != "VERSION":
                f.write_bytes(b"x\r\n")
        (self.repo / "Scalefox-Setup.bat").write_bytes(b"@echo off\r\necho hi\r\n")
        (self.repo / "INSTALL_WINDOWS.bat").write_bytes(b"@echo off\r\nexit /b 0\r\n")
        (self.repo / "app.py").write_text("print('x')\n", encoding="utf-8")
        _git(self.repo, "init", "-q", "-b", "main")
        _git(self.repo, "config", "core.autocrlf", "false")
        # Windows has no executable bit on disk: git records it only through update-index (GitHub run 52722552274)
        _git(self.repo, "config", "core.fileMode", "false" if os.name == "nt" else "true")
        _git(self.repo, "add", "-A")
        self.mark_exec()
        _git(self.repo, "commit", "-q", "-m", "base")

    def build(self, tag="v1.2.3"):
        out = self.root / "out"
        return self.m.build(self.repo, "HEAD", tag, out), out

    def test_build_lists_every_file_and_verify_passes(self):
        hashes, out = self.build()
        self.assertEqual(sorted(hashes), ["Scalefox-Setup.bat", "Scalefox-v1.2.3.tar.gz", "Scalefox-v1.2.3.zip"])
        self.assertEqual(self.m.parse_sums((out / "SHA256SUMS").read_text("ascii")), hashes)
        self.assertEqual(self.m.verify(out, "v1.2.3"), [])
        with zipfile.ZipFile(out / "Scalefox-v1.2.3.zip") as zf:
            names = zf.namelist()
            self.assertIn("scalefox-1.2.3/INSTALL_WINDOWS.bat", names)
            self.assertEqual(zf.read("scalefox-1.2.3/INSTALL_WINDOWS.bat"), b"@echo off\r\nexit /b 0\r\n")  # CRLF
        with tarfile.open(out / "Scalefox-v1.2.3.tar.gz") as tf:
            self.assertEqual({m.name.split("/")[0] for m in tf.getmembers()}, {"scalefox-1.2.3"})
        self.assertEqual((out / "Scalefox-Setup.bat").read_bytes(), b"@echo off\r\necho hi\r\n")

    def test_version_must_match_the_tag(self):
        with self.assertRaises(SystemExit):
            self.build("v1.2.4")

    def test_tampered_missing_or_extra_files_fail_verify(self):
        _, out = self.build()
        (out / "Scalefox-v1.2.3.zip").write_bytes(b"not the zip")
        self.assertTrue(any("Scalefox-v1.2.3.zip: sha256" in p for p in self.m.verify(out, "v1.2.3")))
        _, out = self.build()
        (out / "SHA256SUMS").write_text((out / "SHA256SUMS").read_text() + "0" * 64 + "  evil.exe\n")
        self.assertTrue(any("unexpected files" in p for p in self.m.verify(out, "v1.2.3")))
        (out / "SHA256SUMS").write_text("garbage line\n")
        self.assertTrue(any("is not '<sha256>  <name>'" in p for p in self.m.verify(out, "v1.2.3")))
        _, out = self.build()
        (out / "Scalefox-Setup.bat").unlink()
        self.assertIn("Scalefox-Setup.bat missing", self.m.verify(out, "v1.2.3"))

    MAC_SCRIPTS = ("Install (Mac).command", "Update (Mac).command", "mac/setup.sh", "mac/update.sh", "mac/common.sh")

    def mark_exec(self, off=()):
        """The Mac scripts executable in git (as in the real repo), except `off`."""
        for rel in self.MAC_SCRIPTS:
            if (self.repo / rel).exists():
                _git(self.repo, "update-index", "--chmod=" + ("-x" if rel in off else "+x"), rel)

    def commit(self, msg="change", exec_off=()):
        _git(self.repo, "add", "-A")
        self.mark_exec(off=exec_off)
        _git(self.repo, "commit", "-q", "-m", msg)

    def test_audit_refuses_user_data_secrets_logs_and_profiles(self):
        for rel in ("ScalefoxData/accounts.json", "sale-fox-backend-main/.env", "logs/app.log", "x/api_token",
                    "amazon_profiles/p1/Cookies", "chrome-profiles/a/b", "sale-fox-backend-main/__pycache__/a.pyc",
                    "data.sqlite3", "node_modules/a/b.js", "cards_live.json", ".local-data/settings.json"):
            with self.subTest(rel=rel):
                f = self.repo / rel
                f.parent.mkdir(parents=True, exist_ok=True)
                f.write_text("x", encoding="utf-8")
                _git(self.repo, "add", "-f", "-A")
                self.mark_exec()
                _git(self.repo, "commit", "-q", "-m", f"add {rel}")
                _, out = self.build()
                self.assertTrue(any(f"must not contain {rel}" in p for p in self.m.verify(out, "v1.2.3")), rel)
                _git(self.repo, "rm", "-q", "-r", "--cached", rel)
                f.unlink()
                self.commit(f"drop {rel}")
                shutil.rmtree(out)
        _, out = self.build()
        self.assertEqual(self.m.verify(out, "v1.2.3"), [])
        (self.repo / "sale-fox-backend-main").mkdir(exist_ok=True)
        (self.repo / "sale-fox-backend-main" / ".env.example").write_text("PORT=5077\n", encoding="utf-8")
        self.commit("example env is fine")
        shutil.rmtree(out)
        _, out = self.build()
        self.assertEqual(self.m.verify(out, "v1.2.3"), [])

    def test_audit_checks_line_endings_ascii_exec_bit_and_missing_files(self):
        (self.repo / ".gitattributes").write_text("* -text\n", encoding="utf-8")  # no conversion: bytes as written
        (self.repo / "windows" / "setup.ps1").write_bytes(b"lf only\n")
        (self.repo / "windows" / "update.ps1").write_bytes("caf\u00e9\r\n".encode("utf-8"))
        (self.repo / "mac" / "setup.sh").write_bytes(b"#!/bin/bash\r\n")
        (self.repo / "mac" / "update.sh").chmod(0o644)
        (self.repo / "README-MAC.txt").unlink()
        self.commit("break the rules", exec_off=("mac/update.sh",))
        _, out = self.build()
        problems = "\n".join(self.m.verify(out, "v1.2.3"))
        for want in ("windows/setup.ps1 is not CRLF", "windows/update.ps1 has non-ASCII bytes",
                     "mac/setup.sh has CR line endings", "mac/update.sh is not executable", "README-MAC.txt missing"):
            self.assertIn(want, problems)

    def test_real_repo_head_package_passes_the_audit(self):
        if not (REPO / ".git").exists():
            self.skipTest("not a git checkout")
        version = (REPO / "VERSION").read_text(encoding="utf-8").strip()
        zpath = self.root / "real.zip"
        subprocess.run(["git", "archive", "--format=zip", f"--prefix=scalefox-{version}/", "-o", str(zpath), "HEAD"],
                       cwd=REPO, capture_output=True, check=True)
        self.assertEqual(self.m.audit_zip(zpath, f"v{version}"), [])

    def test_real_repo_setup_bat_survives_git_archive_with_crlf(self):
        if not (REPO / ".git").exists():
            self.skipTest("not a git checkout")
        data = subprocess.run(["git", "archive", "--format=tar", "HEAD", "Scalefox-Setup.bat"], cwd=REPO,
                              capture_output=True, check=True).stdout
        with tarfile.open(fileobj=io.BytesIO(data)) as tf:
            body = tf.extractfile("Scalefox-Setup.bat").read()
        self.assertIn(b"\r\n", body)
        self.assertNotIn(b"\n", body.replace(b"\r\n", b""))


class ReleaseWorkflowTests(unittest.TestCase):
    """release.yml: assets built once in verify-tag, installed by every Windows leg, published unchanged."""
    TEXT = (WORKFLOWS / "release.yml").read_text("utf-8")

    def job(self, name):
        start = self.TEXT.index(f"\n  {name}:\n")
        rest = self.TEXT[start + 1:]
        nxt = [i for i in (rest.find(f"\n  {n}:\n") for n in ("verify-tag", "ci", "ci-macos", "install-gate",
                                                              "install-gate-macos", "windows-e2e", "windows-client-repro",
                                                              "publish")) if i > 0]
        return rest[:min(nxt)] if nxt else rest

    def test_publish_needs_are_unchanged(self):
        self.assertIn("needs: [verify-tag, ci, install-gate, windows-e2e]", self.job("publish"))

    def test_verify_tag_builds_and_uploads_the_release_files_and_the_legs(self):
        vt = self.job("verify-tag")
        self.assertIn("windows_legs: ${{ steps.legs.outputs.legs }}", vt)
        self.assertIn("release_assets.py build --repo . --ref \"$GITHUB_SHA\" --tag \"$TAG\"", vt)
        self.assertIn("name: release-assets", vt)
        self.assertIn("if-no-files-found: error", vt)
        self.assertIn("set -euo pipefail", vt)  # an API error must not drop the update-from legs
        self.assertIn("windows_setup_e2e.py legs", vt)

    def test_windows_e2e_runs_every_leg(self):
        w = self.job("windows-e2e")
        self.assertIn("leg: ${{ fromJSON(needs.verify-tag.outputs.windows_legs) }}", w)
        self.assertIn("fail-fast: false", w)
        self.assertIn("if: matrix.leg == 'e2e'", w)
        self.assertIn("windows_e2e.py", w)
        self.assertIn("if: matrix.leg == 'setup'", w)
        self.assertIn("windows_setup_e2e.py setup", w)
        self.assertIn("if: startsWith(matrix.leg, 'from-')", w)
        self.assertIn('update-from --from-tag "${LEG#from-}"', w)
        self.assertIn('--profile "C:/Users/First Last"', w)
        self.assertIn("release_assets.py verify", w)
        self.assertIn("runs-on: windows-latest", w)

    def test_publish_uploads_the_tested_files(self):
        p = self.job("publish")
        self.assertIn("name: release-assets", p)
        self.assertIn("release_assets.py verify", p)
        self.assertIn('cmp Scalefox-Setup.bat "$RUNNER_TEMP/release-assets/Scalefox-Setup.bat"', p)
        create = p[p.index("gh release create"):]
        for f in ('"$a/Scalefox-Setup.bat"', '"$a/Scalefox-$TAG.zip"', '"$a/Scalefox-$TAG.tar.gz"', '"$a/SHA256SUMS"'):
            self.assertIn(f, create)

    def test_actions_are_pinned_to_commit_shas(self):
        import re
        for wf in ("ci.yml", "release.yml"):
            for line in (WORKFLOWS / wf).read_text("utf-8").splitlines():
                m = re.search(r"uses: ([\w.-]+/[\w.-]+)@(\S+)", line)
                if m:
                    self.assertRegex(m.group(2), r"^[0-9a-f]{40}$", f"{wf}: {line.strip()}")


class ClientReproJobTests(ReleaseWorkflowTests):
    """29 Dec 2026: the client's laptop recreated on a manual run only; it never gates or triggers a publish (its
    'real release' step expects the client's v1.0.6 self-test failure, which stops being true after v1.0.7)."""

    def test_manual_only_and_never_in_publish_needs(self):
        job = self.job("windows-client-repro")
        self.assertIn("if: github.event_name == 'workflow_dispatch'", job)
        self.assertIn("windows_setup_e2e.py client-repro", job)
        self.assertIn('--profile "C:/Users/First Last"', job)
        self.assertNotIn("windows-client-repro", self.job("publish"))
        self.assertIn("needs: [verify-tag, ci, install-gate, windows-e2e]", self.job("publish"))

    def test_leg_knows_the_client_facts(self):
        w = _support("windows_setup_e2e")
        self.assertEqual((w.CLIENT_OLD, w.CLIENT_ERROR, w.USER_NAME), ("v1.0.3", "127.0.0.1:15777", "First Last"))
        self.assertTrue(issubclass(w.ClientReproLeg, w.UpdateFromLeg))
        out = subprocess.run([sys.executable, str(SUPPORT / "windows_setup_e2e.py"), "client-repro", "--tag",
                              "v1.0.7"], capture_output=True, text=True)
        self.assertNotIn("invalid choice", out.stderr)  # a real leg name (it then refuses outside Windows / CI)


class WindowsClientGateHelperTests(unittest.TestCase):
    def setUp(self):
        self.w = _support("windows_setup_e2e")

    def test_legs_one_per_published_older_release(self):
        legs = self.w.windows_legs(["v1.0.6", "v1.0.3", "v1.0.1", "v1.0.7", "v1.1.0", "junk", "v1.0.3"], "v1.0.7")
        self.assertEqual(legs, ["e2e", "setup", "from-v1.0.6", "from-v1.0.3", "from-v1.0.1"])
        self.assertEqual(self.w.windows_legs([], "v1.0.7"), ["e2e", "setup"])
        many = [f"v1.0.{i}" for i in range(20)]
        self.assertEqual(len(self.w.windows_legs(many, "v1.0.99")), 2 + 6)  # newest 6 only

    def test_legs_cli_prints_json(self):
        out = subprocess.run([sys.executable, str(SUPPORT / "windows_setup_e2e.py"), "legs", "--tag", "v1.0.7",
                              "--published", "v1.0.6 v1.0.3 v1.0.1"], capture_output=True, text=True, check=True)
        self.assertEqual(json.loads(out.stdout), ["e2e", "setup", "from-v1.0.6", "from-v1.0.3", "from-v1.0.1"])

    def test_profile_environment_is_a_user_with_a_space_and_no_python(self):
        work = Path(tempfile.mkdtemp(prefix="salefox_profile_"))
        self.addCleanup(shutil.rmtree, work, True)
        py_dir = work / "Python312"
        py_dir.mkdir()
        (py_dir / "python.exe").write_bytes(b"")
        from unittest import mock
        fake = {"PATH": os.pathsep.join([str(py_dir), str(work / "Windows"), "C:/Users/x/AppData/Local/Microsoft/"
                                         "WindowsApps", str(work / "bin")]),
                "SCALEFOX_HOME": "x", "SALEFOX_DATA_DIR": "y", "VIRTUAL_ENV": "z", "PYTHONUTF8": "1"}
        with mock.patch.dict(os.environ, fake, clear=True):
            prof = self.w.Profile(work)
            env = prof.env({"EXTRA": "1"})
        self.assertTrue(str(prof.root).endswith(os.path.join("Users", "First Last")))
        self.assertEqual(env["LOCALAPPDATA"], str(prof.local))
        self.assertEqual(env["TEMP"], env["TMP"])
        self.assertIn("First Last", env["TEMP"])
        self.assertEqual(prof.home, prof.local / "Scalefox")   # the default folders, no SCALEFOX_HOME
        for gone in ("SCALEFOX_HOME", "SALEFOX_DATA_DIR", "VIRTUAL_ENV", "PYTHONUTF8"):
            self.assertNotIn(gone, env)
        self.assertNotIn(str(py_dir), env["PATH"])
        self.assertNotIn("WindowsApps", env["PATH"])
        self.assertIn(str(work / "bin"), env["PATH"])
        self.assertEqual((env["PY_PYTHON"], env["PY_PYTHON3"]), ("3.99", "3.99"))
        self.assertEqual(env["SCALEFOX_NO_PAUSE"], "1")
        self.assertEqual(env["EXTRA"], "1")
        explicit = self.w.Profile(work, root=work / "C" / "Users" / "First Last")
        self.assertEqual(explicit.root, work / "C" / "Users" / "First Last")

    def test_registry_desktop_expansion(self):
        env = {"USERPROFILE": r"C:\Users\First Last", "OneDrive": r"C:\Users\First Last\OneDrive"}
        self.assertEqual(self.w.expand_registry_path(r"%USERPROFILE%\Desktop", env), r"C:\Users\First Last\Desktop")
        self.assertEqual(self.w.expand_registry_path(r"%ONEDRIVE%\Desktop", env),
                         r"C:\Users\First Last\OneDrive\Desktop")
        self.assertEqual(self.w.expand_registry_path(r"%NOPE%\Desktop", env), "")

    def test_task_check(self):
        home = Path(r"C:\Users\First Last\AppData\Local\Scalefox") if os.name == "nt" else \
            Path("C:/Users/First Last/AppData/Local/Scalefox")
        h = str(home).replace("/", "\\")
        good = {"exists": True, "state": "Running", "execute": f'"{h}\\launcher-venv\\Scripts\\pythonw.exe"',
                "arguments": f'"{h}\\launcher.py" --wait-lock --home "{h}" --data-dir "{h}Data"', "workdir": h}
        self.assertEqual(self.w.task_problem(good, home), "")
        self.assertIn("does not exist", self.w.task_problem({"exists": False}, home))
        self.assertIn("not Running", self.w.task_problem({**good, "state": "Ready"}, home))
        other = {**good, "execute": r'"C:\Users\runneradmin\AppData\Local\Scalefox\launcher-venv\Scripts\pythonw.exe"'}
        self.assertIn("is not under", self.w.task_problem(other, home))
        self.assertIn("do not start", self.w.task_problem({**good, "arguments": "--wait-lock"}, home))

    def test_cmd_line_keeps_every_quote(self):
        line = self.w.cmd_line(r"C:\Users\First Last\x.bat", "--source", r"C:\a b\c", "--port", "5199")
        self.assertEqual(line, r'cmd.exe /d /s /c ""C:\Users\First Last\x.bat" --source "C:\a b\c" --port 5199"')

    def test_old_installer_command(self):
        root = Path(tempfile.mkdtemp(prefix="salefox_oldinst_"))
        self.addCleanup(shutil.rmtree, root, True)
        (root / "installer").mkdir()
        v101 = self.w.old_installer_command(root, "v1.0.1", 5199)
        self.assertIn("install_windows.bat", v101)
        self.assertIn(f'--source "{root}"' if " " in str(root) else f"--source {root}", v101)
        self.assertIn("--tag v1.0.1", v101)
        (root / "INSTALL_WINDOWS.bat").write_text("@echo off\r\n")
        self.assertIn("INSTALL_WINDOWS.bat", self.w.old_installer_command(root, "v1.0.3", 5199))
        self.assertNotIn("--source", self.w.old_installer_command(root, "v1.0.3", 5199))

    def test_safe_extract_refuses_members_outside(self):
        root = Path(tempfile.mkdtemp(prefix="salefox_zip_"))
        self.addCleanup(shutil.rmtree, root, True)
        good, bad = root / "good.zip", root / "bad.zip"
        with zipfile.ZipFile(good, "w") as zf:
            zf.writestr("scalefox-1.0.3/INSTALL_WINDOWS.bat", "x")
        with zipfile.ZipFile(bad, "w") as zf:
            zf.writestr("../evil.txt", "x")
        self.assertEqual(self.w.safe_extract(good, root / "g").name, "scalefox-1.0.3")
        with self.assertRaises(self.w.Fail):
            self.w.safe_extract(bad, root / "b")
        self.assertFalse((root / "evil.txt").exists())

    def test_fake_github_serves_setup_and_updater_paths(self):
        gh = self.w.FakeGitHub()
        self.addCleanup(gh.server.server_close)
        self.addCleanup(gh.server.shutdown)
        folder = Path(tempfile.mkdtemp(prefix="salefox_fakegh_"))
        self.addCleanup(shutil.rmtree, folder, True)
        for name, body in (("Scalefox-v2.0.0.zip", b"zip"), ("Scalefox-v2.0.0.tar.gz", b"tgz"),
                           ("Scalefox-Setup.bat", b"bat"), ("SHA256SUMS", b"sums")):
            (folder / name).write_bytes(body)
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

        def get(path):
            try:
                with opener.open(gh.base + path, timeout=10) as r:
                    return r.status, r.read()
            except urllib.error.HTTPError as e:
                return e.code, b""
        r = "coder-irwin/scalefox"
        self.assertEqual(get(f"/repos/{r}/releases/latest")[0], 404)
        with contextlib.redirect_stdout(io.StringIO()):
            gh.publish_assets("v2.0.0", folder)
        latest = json.loads(get(f"/repos/{r}/releases/latest")[1])
        self.assertEqual(latest["tag_name"], "v2.0.0")
        tgz = [a for a in latest["assets"] if a["name"] == "Scalefox-v2.0.0.tar.gz"][0]  # as GitHub lists assets
        self.assertEqual(tgz["browser_download_url"], f"{gh.base}/{r}/releases/download/v2.0.0/Scalefox-v2.0.0.tar.gz")
        self.assertEqual(tgz["digest"], "sha256:" + __import__("hashlib").sha256(b"tgz").hexdigest())
        self.assertEqual(get(tgz["browser_download_url"][len(gh.base):]), (200, b"tgz"))
        self.assertEqual(get(f"/repos/{r}/releases/tags/v2.0.0")[0], 200)
        self.assertEqual(get(f"/repos/{r}/releases/tags/v9.9.9")[0], 404)
        self.assertEqual(get(f"/repos/{r}/tarball/v2.0.0"), (200, b"tgz"))  # the updater gets the tested tar.gz
        self.assertEqual(get(f"/{r}/releases/download/v2.0.0/SHA256SUMS"), (200, b"sums"))
        self.assertEqual(get(f"/{r}/releases/download/v2.0.0/Scalefox-v2.0.0.zip"), (200, b"zip"))
        self.assertEqual(get(f"/{r}/releases/download/v1.0.0/SHA256SUMS")[0], 404)
        gh.zips["v1.0.0"] = b"old"
        self.assertEqual(get(f"/{r}/archive/refs/tags/v1.0.0.zip"), (200, b"old"))
        self.assertIn(f"/{r}/releases/download/v2.0.0/SHA256SUMS", gh.requests)

    def test_installer_path_report(self):
        self.assertIn("as on the client", self.w.installer_path_used("No usable Python found; downloading uv"))
        self.assertIn("NOT the client", self.w.installer_path_used("Using py -3 to run the installer."))
        self.assertEqual(self.w.installer_path_used(""), "unknown")


if __name__ == "__main__":
    unittest.main()
