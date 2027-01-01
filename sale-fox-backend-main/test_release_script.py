"""29 Dec 2026 (pipeline audit G6): scripts/release.py refuses a release that GitHub would refuse or publish without
notes - not on main (a tag made on release/v1.0.7 is refused by release.yml verify-tag and its number is burnt), a
dirty tree, or a CHANGELOG.md without a "## vX.Y.Z" section (release.yml takes the notes from it and skipped a
missing one silently). --allow-non-main is the emergency override (loud warning); --name-unreleased renames
"## Unreleased" to "## vX.Y.Z" inside the release commit. Every test works on a throwaway git repo holding a copy of
release.py; nothing is pushed, no network, no real repo touched."""
import contextlib
import hashlib
import importlib.util
import io
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parent.parent
RELEASE_PY = REPO / "scripts" / "release.py"
CHANGELOG = """# Changelog

## Unreleased
- Fixed the thing the client saw.

## v1.0.6
- Older notes.
"""


def _git(cwd, *args):
    return subprocess.run(["git", "-c", "user.name=release test", "-c", "user.email=release@localhost",
                           "-c", "commit.gpgsign=false", "-c", "tag.gpgsign=false", *args],
                          cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


class ReleaseRepo:
    """A minimal repo release.py can run in: VERSION 1.0.6, a lock in sync, real repo names, a fake frontend build."""

    def __init__(self, branch="main", changelog=CHANGELOG):
        self.root = Path(tempfile.mkdtemp(prefix="salefox_release_py_"))
        r = self.root
        (r / "scripts").mkdir()
        shutil.copy2(RELEASE_PY, r / "scripts" / "release.py")
        (r / "scripts" / "build_frontend_dist.py").write_text(
            "import sys, pathlib\n"
            "if '--check' not in sys.argv:\n"
            "    d = pathlib.Path(__file__).resolve().parents[1] / 'frontend-dist'; d.mkdir(exist_ok=True)\n"
            "    (d / 'index.html').write_text('<script src=\"/a.js\"></script>')\n"
            "sys.exit(0)\n", encoding="utf-8")
        (r / "VERSION").write_text("1.0.6\n", encoding="utf-8")
        req = r / "sale-fox-backend-main" / "requirements.txt"
        req.parent.mkdir()
        req.write_text("flask==3.0.0\n", encoding="utf-8")
        (r / "requirements.lock").write_text(
            "# lock\n# made by test\n# requirements.txt sha256: " + hashlib.sha256(req.read_bytes()).hexdigest()
            + "\nflask==3.0.0\n", encoding="utf-8")
        (r / "installer").mkdir()
        (r / "installer" / "install.py").write_text('REPO_URL = "https://github.com/coder-irwin/scalefox"\n'
                                                    'GITHUB_REPO = "coder-irwin/scalefox"\n', encoding="utf-8")
        (r / "updater").mkdir()
        (r / "updater" / "update.py").write_text('REPO = "coder-irwin/scalefox"\n', encoding="utf-8")
        (r / "frontend-dist").mkdir()
        (r / "frontend-dist" / "index.html").write_text('<script src="/a.js"></script>', encoding="utf-8")
        (r / ".gitignore").write_text("__pycache__/\n", encoding="utf-8")  # importing the copy writes .pyc files
        if changelog is not None:
            # bytes: a text-mode write on Windows turns a CRLF test changelog into \r\r\n (GitHub run 52528537926)
            (r / "CHANGELOG.md").write_bytes(changelog.encode("utf-8"))
        _git(r, "init", "-q", "-b", "main")
        # 29 Dec 2026 (GitHub run 52516117510): runners have no global git identity; release.py's own
        # `git commit` runs in this repo, so the repo carries one (else: exit 128)
        _git(r, "config", "user.name", "release test")
        _git(r, "config", "user.email", "release@localhost")
        _git(r, "add", "-A")
        _git(r, "commit", "-q", "-m", "base")
        if branch != "main":
            _git(r, "checkout", "-q", "-b", branch)

    def cleanup(self):
        shutil.rmtree(self.root, ignore_errors=True)

    def module(self):
        """release.py imported from the copy (REPO = this throwaway repo)."""
        spec = importlib.util.spec_from_file_location(f"release_copy_{id(self)}", self.root / "scripts" / "release.py")
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod

    def cli(self, *args):
        env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
        proc = subprocess.run([sys.executable, str(self.root / "scripts" / "release.py"), *args], cwd=self.root,
                              env=env, capture_output=True, text=True, timeout=120)
        return proc.returncode, proc.stdout + proc.stderr


class ReleaseRefusalTests(unittest.TestCase):
    def repo(self, **kw):
        r = ReleaseRepo(**kw)
        self.addCleanup(r.cleanup)
        return r

    def test_branch_other_than_main_is_refused(self):
        r = self.repo(branch="release/v1.0.7")
        (r.root / "CHANGELOG.md").write_text(CHANGELOG.replace("## Unreleased", "## v1.0.7"), encoding="utf-8")
        _git(r.root, "commit", "-qam", "notes")
        mod = r.module()
        with contextlib.redirect_stdout(io.StringIO()), self.assertRaises(mod.Refuse) as cm:
            mod.preflight("1.0.7")
        self.assertIn("not 'main'", str(cm.exception))
        self.assertIn("--allow-non-main", str(cm.exception))
        code, out = r.cli("patch")
        self.assertEqual(code, 1, out)
        self.assertIn("REFUSED: on branch 'release/v1.0.7'", out)
        self.assertEqual(_git(r.root, "tag", "--list"), "")  # nothing tagged
        self.assertEqual((r.root / "VERSION").read_text(encoding="utf-8"), "1.0.6\n")

    def test_emergency_override_warns_loudly_and_goes_on(self):
        r = self.repo(branch="hotfix")
        mod = r.module()
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            self.assertEqual(mod.preflight("1.0.7", allow_non_main=True), "hotfix")
        self.assertIn("WARNING: releasing from branch 'hotfix'", buf.getvalue())
        self.assertIn("is used up", buf.getvalue())

    def test_dry_run_on_a_branch_goes_on_with_a_note(self):
        r = self.repo(branch="release/v1.0.7")
        code, out = r.cli("patch", "--dry-run", "--skip-tests", "--name-unreleased")
        self.assertEqual(code, 0, out)
        self.assertIn("a real release would be refused here", out)
        self.assertIn("DRY RUN OK", out)
        self.assertIn("CHANGELOG.md (## Unreleased -> ## v1.0.7)", out)
        self.assertEqual(_git(r.root, "status", "--porcelain"), "")  # a dry run changes nothing

    def test_dirty_tree_is_refused(self):
        r = self.repo()
        (r.root / "stray.txt").write_text("x", encoding="utf-8")  # untracked counts
        code, out = r.cli("patch", "--name-unreleased")
        self.assertEqual(code, 1, out)
        self.assertIn("working tree is not clean", out)
        self.assertIn("stray.txt", out)

    def test_changelog_without_a_section_for_the_new_version_is_refused(self):
        r = self.repo()  # only "## Unreleased" + "## v1.0.6"
        code, out = r.cli("patch", "--dry-run", "--skip-tests")
        self.assertEqual(code, 1, out)
        self.assertIn("CHANGELOG.md has no '## v1.0.7' section", out)
        self.assertIn("--name-unreleased", out)  # the way out is named

    def test_changelog_missing_or_empty_section_is_refused(self):
        mod_problem = lambda r, *a: r.module().changelog_problem(*a)  # noqa: E731
        r = self.repo(changelog=None)
        self.assertIn("CHANGELOG.md is missing", mod_problem(r, "1.0.7"))
        r = self.repo(changelog="# Changelog\n\n## v1.0.7\n\n## v1.0.6\n- old\n")
        self.assertIn("nothing under it", mod_problem(r, "1.0.7"))
        r = self.repo(changelog="# Changelog\n\n## Unreleased\n\n## v1.0.6\n- old\n")
        self.assertIn("'## Unreleased' is empty", mod_problem(r, "1.0.7", True))
        r = self.repo(changelog="# Changelog\n\n## v1.0.6\n- old\n")
        self.assertIn("exactly one '## Unreleased'", mod_problem(r, "1.0.7", True))

    def test_version_heading_matching(self):
        mod = self.repo().module()
        text = "## v1.0.70\n- no\n## v1.0.7.1\n- no\n## v1.0.7 (29 Dec 2026)\n- yes\n## v1.0.6\n- old\n"
        self.assertEqual(mod.changelog_section(text, "1.0.7"), "- yes")
        self.assertIsNone(mod.changelog_section("## v1.0.70\n- no\n", "1.0.7"))
        self.assertIsNone(mod.changelog_section("## 1.0.7\n- no v\n", "1.0.7"))

    def test_check_with_tag_needs_the_changelog_section(self):
        r = self.repo()
        (r.root / "VERSION").write_text("1.0.7\n", encoding="utf-8")
        code, out = r.cli("--check", "--strict", "--tag", "v1.0.7")
        self.assertEqual(code, 1, out)
        self.assertIn("FAIL: CHANGELOG.md has no '## v1.0.7' section", out)
        (r.root / "CHANGELOG.md").write_text(CHANGELOG.replace("## Unreleased", "## v1.0.7"), encoding="utf-8")
        code, out = r.cli("--check", "--strict", "--tag", "v1.0.7")
        self.assertEqual(code, 0, out)
        code, out = r.cli("--check")  # ci.yml on every push: "## Unreleased" is fine there
        self.assertEqual(code, 0, out)


class ReleaseCommitTests(unittest.TestCase):
    """A real (not dry) run in the throwaway repo, with the test suite and venv stubbed out."""

    def run_release(self, r, **kw):
        mod = r.module()
        with mock.patch.object(mod, "build_test_venv", return_value=Path(sys.executable)), \
                mock.patch.object(mod, "run_all_tests"), mock.patch.object(mod, "run_dashboard_e2e") as e2e, \
                contextlib.redirect_stdout(io.StringIO()) as out:
            code = mod.cmd_release("patch", dry_run=False, skip_tests=False, refresh_lock=False, **kw)
        self.e2e = e2e
        return code, out.getvalue()

    def test_dashboard_e2e_runs_and_a_failure_stops_the_release(self):
        """1 Jan 2027: the Dashboard E2E (v1.0.12's GitHub failure) runs locally before the release commit."""
        r = ReleaseRepo()
        self.addCleanup(r.cleanup)
        code, out = self.run_release(r, name_unreleased=True)
        self.assertEqual(code, 0, out)
        self.e2e.assert_called_once_with(Path(sys.executable))
        r2 = ReleaseRepo()
        self.addCleanup(r2.cleanup)
        mod = r2.module()
        head = _git(r2.root, "rev-parse", "HEAD")
        with mock.patch.object(mod, "build_test_venv", return_value=Path(sys.executable)), \
                mock.patch.object(mod, "run_all_tests"), \
                mock.patch.object(mod, "run_dashboard_e2e", side_effect=mod.Refuse("dashboard E2E failed")), \
                contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            try:
                code = mod.cmd_release("patch", dry_run=False, skip_tests=False, refresh_lock=False,
                                       name_unreleased=True)
            except mod.Refuse:
                code = 1
        self.assertNotEqual(code, 0)
        self.assertEqual(_git(r2.root, "rev-parse", "HEAD"), head)  # no release commit
        self.assertEqual(_git(r2.root, "tag", "--list"), "")
        self.assertEqual(_git(r2.root, "status", "--porcelain", "--untracked-files=no"), "")  # files put back

    def test_name_unreleased_goes_into_the_release_commit(self):
        r = ReleaseRepo(changelog=CHANGELOG.replace("\n", "\r\n"))  # line endings are kept
        self.addCleanup(r.cleanup)
        code, out = self.run_release(r, name_unreleased=True)
        self.assertEqual(code, 0, out)
        self.assertEqual(_git(r.root, "log", "-1", "--format=%s"), "Release v1.0.7")
        self.assertEqual(_git(r.root, "tag", "--list"), "v1.0.7")
        changed = set(_git(r.root, "show", "--name-only", "--format=", "HEAD").split())
        self.assertIn("CHANGELOG.md", changed)
        body = (r.root / "CHANGELOG.md").read_bytes()
        self.assertIn(b"\r\n## v1.0.7\r\n- Fixed the thing the client saw.", body)
        self.assertNotIn(b"Unreleased", body)
        self.assertEqual(_git(r.root, "status", "--porcelain"), "")

    def test_without_the_flag_changelog_is_not_touched(self):
        r = ReleaseRepo(changelog=CHANGELOG.replace("## Unreleased", "## v1.0.7"))
        self.addCleanup(r.cleanup)
        code, out = self.run_release(r)
        self.assertEqual(code, 0, out)
        changed = set(_git(r.root, "show", "--name-only", "--format=", "HEAD").split())
        self.assertNotIn("CHANGELOG.md", changed)

    def test_a_failure_after_the_rename_puts_the_changelog_back(self):
        r = ReleaseRepo()
        self.addCleanup(r.cleanup)
        mod = r.module()
        real_run = mod.run

        def failing_build(cmd, *a, **k):
            if any("build_frontend_dist" in str(c) for c in cmd):
                raise mod.Refuse("frontend build failed (test)")
            return real_run(cmd, *a, **k)
        with mock.patch.object(mod, "build_test_venv", return_value=Path(sys.executable)), \
                mock.patch.object(mod, "run_all_tests"), mock.patch.object(mod, "run", failing_build), \
                mock.patch.object(mod, "run_dashboard_e2e"), \
                contextlib.redirect_stdout(io.StringIO()), self.assertRaises(mod.Refuse):
            mod.cmd_release("patch", dry_run=False, skip_tests=False, refresh_lock=False, name_unreleased=True)
        self.assertEqual((r.root / "CHANGELOG.md").read_text(encoding="utf-8"), CHANGELOG)
        self.assertEqual((r.root / "VERSION").read_text(encoding="utf-8"), "1.0.6\n")
        self.assertEqual(_git(r.root, "status", "--porcelain"), "")
        self.assertEqual(_git(r.root, "tag", "--list"), "")


if __name__ == "__main__":
    unittest.main()
