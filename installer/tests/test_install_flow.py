"""End-to-end installer tests on this Mac, fully sandboxed in tests/_tmp (fake home, port 5199+, fake uv,
fake app repo, --no-autostart, --no-browser, system commands in dry-run)."""
from __future__ import annotations

import json
import os
import plistlib
import shutil
import socket
import stat
import sys
import unittest
from pathlib import Path

import support as S
import launcher as L


class InstallFlowTests(unittest.TestCase):
    def setUp(self):
        self.root = S.make_tmp("flow-")
        self.port = S.free_port()
        self.env = S.make_env(self.root, self.port)
        self.uv = S.make_fake_uv(self.root)
        self.home = Path(self.env["SCALEFOX_HOME"])
        self.data = Path(self.env["SCALEFOX_DATA_DIR"])

    def tearDown(self):
        S.stop_all(self.env)
        S.cleanup_tmp(self.root)

    def install(self, *args, ok=True):
        proc = S.run_install(self.env, "--uv", str(self.uv), *args)
        if ok:
            self.assertEqual(proc.returncode, 0, f"install failed\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}\n"
                             f"LAUNCHER LOG:\n{S.tail(self.data / 'logs' / 'launcher.log')}")
        return proc

    def health_version(self):
        status, body = S.get_health(self.port)
        return body.get("version") if status == 200 else None

    # ------------------------------------------------------------------ tests
    def test_fresh_install_layout_token_and_health(self):
        repo = S.make_fake_repo(self.root)
        proc = self.install("--source", str(repo), "--no-autostart")
        out = proc.stdout
        self.assertIn("[1/13] Checking this computer", out)
        self.assertIn("[13/13] Opening Scalefox in your browser", out)
        self.assertIn("is installed and running", out)

        # install root layout
        self.assertTrue((self.home / "releases" / "v1.1.0" / "sale-fox-backend-main" / "app.py").is_file())
        self.assertFalse((self.home / "releases" / "v1.0.0").exists(), "latest tag only")
        if S.IS_WIN:
            self.assertFalse((self.home / "current").exists(), "no symlink on Windows")
            self.assertEqual((self.home / "current.txt").read_text(encoding="utf-8").strip(), "v1.1.0")
        else:
            self.assertTrue((self.home / "current").is_symlink())
        self.assertEqual(S.current_ref(self.home), "releases/v1.1.0")
        self.assertEqual((self.home / "VERSION").read_text().strip(), "v1.1.0")
        for name in ("launcher.py", "install.py", "installer.log", "install-state.json", f"bin/{S.UV_NAME}"):
            self.assertTrue((self.home / name).exists(), name)
        for venv in ("venv-v1.1.0", "launcher-venv"):
            self.assertTrue(S.venv_py(self.home / venv).exists(), venv)
        if S.IS_WIN:  # the launcher runs windowless (pythonw) from the scheduled task and the installer
            self.assertTrue((self.home / "launcher-venv" / "Scripts" / "pythonw.exe").exists())
        self.assertFalse((self.home / "venv").exists(), "per-release venv-<tag> only (updater layout)")
        self.assertFalse(list((self.home / "releases").glob(".incoming-*")))
        log_text = (self.home / "installer.log").read_text()
        self.assertIn("[5/13] Getting the Scalefox code", log_text)
        state = json.loads((self.home / "install-state.json").read_text())
        self.assertEqual(state["tag"], "v1.1.0")
        self.assertIsNone(state["autostart"])
        # 30 Dec 2026: the location note the update scripts read first (installer and launcher both write it)
        note = Path(self.env["SCALEFOX_LOCATION_DIR"]) / "install_path.txt"
        self.assertEqual(note.read_text(encoding="utf-8").splitlines(),
                         [str(self.home), f"data={self.data}"])

        # data root
        for sub in ("db", "cards", "chrome-profiles", "logs", "backups", "run"):
            self.assertTrue((self.data / sub).is_dir(), sub)
        token = self.data / "api_token"
        if S.IS_WIN:  # icacls runs in dry-run here: the exact command is logged
            self.assertIn(f"icacls {token} /inheritance:r /grant:r", log_text)
        else:
            self.assertEqual(stat.S_IMODE(token.stat().st_mode), 0o600)
            self.assertEqual(stat.S_IMODE(self.data.stat().st_mode), 0o700)
        self.assertGreaterEqual(len(token.read_text().strip()), 40)
        settings = json.loads((self.data / "settings.json").read_text())
        self.assertEqual(settings["port"], self.port)
        self.assertIsInstance(settings["port"], int, 'updater reads settings.json "port" as an int')
        # the release's updater/update.py is copied into the install root
        self.assertEqual((self.home / "update.py").read_bytes(),
                         (self.home / "releases" / "v1.1.0" / "updater" / "update.py").read_bytes())
        self.assertEqual(settings["schema_version"], 1)
        self.assertEqual(settings["install_root"], str(self.home))

        # running app + environment it got from the launcher
        self.assertEqual(self.health_version(), "1.1.0")
        starts = [json.loads(x) for x in (self.data / "stub_starts.jsonl").read_text().splitlines()]
        env = starts[-1]["env"]
        self.assertEqual(env["SALEFOX_SERVER"], "waitress")
        self.assertEqual(env["HOST"], "127.0.0.1")
        self.assertEqual(env["PORT"], str(self.port))
        self.assertEqual(env["SALEFOX_DATA_DIR"], str(self.data))
        self.assertEqual(env["SALEFOX_TOKEN_FILE"], str(token))
        self.assertIsNone(env["VIRTUAL_ENV"])
        self.assertEqual(env["PYTHONUTF8"], "1")
        self.assertEqual(Path(starts[-1]["prefix"]).resolve(), (self.home / "venv-v1.1.0").resolve())
        self.assertTrue(starts[-1]["cwd"].endswith("sale-fox-backend-main"))
        # dashboard: FRONTEND_DIST_DIR points at the running release's prebuilt frontend-dist
        self.assertEqual(Path(env["FRONTEND_DIST_DIR"]).resolve(),
                         (self.home / "releases" / "v1.1.0" / "frontend-dist").resolve())
        self.assertTrue((Path(env["FRONTEND_DIST_DIR"]) / "index.html").is_file())
        self.assertIn("dashboard: FRONTEND_DIST_DIR=", S.tail(self.data / "logs" / "launcher.log", 200))
        self.assertIn("dashboard files:", out)
        self.assertTrue((self.data / "logs" / "launcher.log").is_file())

        # uv calls: Python 3.12 into the install root, venv, pinned sync from requirements.lock
        calls = S.fake_uv_calls(self.root)
        args = [c["args"] for c in calls]
        # Windows also passes --no-registry (no PEP 514 registry entries for the app's own Python)
        self.assertIn(["python", "install", "3.12", "--no-bin", *(["--no-registry"] if S.IS_WIN else [])], args)
        sync = [a for a in args if a[:2] == ["pip", "sync"]]
        self.assertEqual(len(sync), 1)
        self.assertEqual(Path(sync[0][-1]), self.home / "releases" / "v1.1.0" / "requirements.lock")
        self.assertEqual(sync[0][2:4], ["--python", str(S.venv_py(self.home / "venv-v1.1.0"))])
        py_call = [c for c in calls if c["args"][:2] == ["python", "install"]][0]
        self.assertEqual(py_call["env"]["UV_PYTHON_INSTALL_DIR"], str(self.home / "python"))
        self.assertEqual(py_call["env"]["UV_CACHE_DIR"], str(self.home / "cache" / "uv"))

        # desktop link (fake home), and no autostart files anywhere
        link = S.link_file(self.env)
        if S.IS_WIN:
            self.assertIn(f"URL=http://127.0.0.1:{self.port}/", link.read_text(encoding="utf-8"))
            self.assertNotIn("schtasks /Create", log_text)  # --no-autostart
        elif S.IS_LINUX:  # the app-menu entry opens the app in the default browser
            self.assertIn(f"Exec=xdg-open http://127.0.0.1:{self.port}/\n", link.read_text(encoding="utf-8"))
        else:
            self.assertEqual(plistlib.loads(link.read_bytes())["URL"], f"http://127.0.0.1:{self.port}/")
        self.assertFalse(Path(self.env["SCALEFOX_LAUNCHAGENTS_DIR"]).exists())
        self.assertFalse(Path(self.env["SCALEFOX_SYSTEMD_USER_DIR"]).exists())
        self.assertFalse(Path(self.env["SCALEFOX_XDG_AUTOSTART_DIR"]).exists())
        self.assertNotIn("launchctl", log_text)
        self.assertNotIn("systemctl", log_text)

    def test_layout_matches_updater(self):
        """The updater's own Layout class (imported read-only) must read what the installer wrote."""
        mod = S.load_updater()
        if mod is None:
            self.skipTest("updater/update.py not present")
        repo = S.make_fake_repo(self.root)
        self.install("--source", str(repo), "--no-autostart", "--no-shortcut")
        lay = mod.Layout(home=self.home, data=self.data, port=self.port, windows=S.IS_WIN)
        self.assertEqual(lay.current_tag(), "v1.1.0")
        self.assertEqual(lay.version_file.read_text().strip(), "v1.1.0")
        self.assertEqual(lay.venv_python("v1.1.0"), S.venv_py(self.home / "venv-v1.1.0"))
        self.assertEqual(lay.token_file, self.data / "api_token")
        release = self.home / "releases" / "v1.1.0"
        self.assertEqual(mod.find_app_dir(release), L.find_app_dir(release))
        self.assertEqual(mod.find_lock_file(release), L.find_lock_file(release))
        starts = [json.loads(x) for x in (self.data / "stub_starts.jsonl").read_text().splitlines()]
        self.assertEqual(Path(starts[-1]["prefix"]).resolve(), lay.venv_python("v1.1.0").parent.parent.resolve())

    def test_frontend_fallback_is_used_and_logged(self):
        repo = S.make_fake_repo(self.root, tags=("v1.0.0",), frontend="fallback")
        proc = self.install("--source", str(repo), "--no-autostart", "--no-shortcut")
        self.assertIn("has no frontend-dist/", proc.stdout)
        starts = [json.loads(x) for x in (self.data / "stub_starts.jsonl").read_text().splitlines()]
        self.assertEqual(Path(starts[-1]["env"]["FRONTEND_DIST_DIR"]).resolve(),
                         (self.home / "releases" / "v1.0.0" / "sale-fox-frontend-main" / "dist").resolve())
        self.assertIn("(fallback)", S.tail(self.data / "logs" / "launcher.log", 200))

    def test_only_plain_vxyz_tags(self):
        repo = S.make_fake_repo(self.root, tags=("v1.0.0",))
        for bad in ("v1.0", "v1.0.0-rc1", "nightly", "../v1.0.0"):
            proc = self.install("--source", str(repo), "--no-autostart", "--tag", bad, ok=False)
            self.assertEqual(proc.returncode, 1, bad)
            self.assertIn("releases are tagged vX.Y.Z", proc.stdout, bad)
        self.assertFalse(S.has_current(self.home))

    def test_rerun_repairs_and_keeps_data_and_version(self):
        repo = S.make_fake_repo(self.root)
        self.install("--source", str(repo), "--no-autostart")
        token = (self.data / "api_token").read_text()
        created = json.loads((self.data / "settings.json").read_text())["created_at"]
        (self.data / "accounts.json").write_text('{"schema_version": 1, "accounts": ["keep me"]}')
        (self.data / "db" / "orders.db").write_bytes(b"sqlite-ish")
        first_launcher = S.read_pid(self.data / "run" / "launcher.pid")
        self.assertTrue(S.alive(first_launcher))

        # break things, add a newer tag, re-run: repair keeps v1.1.0
        S.add_release_tag(repo, "v1.2.0")
        if S.IS_WIN:  # Windows cannot delete a venv whose python.exe is running: stop first (the repair's own stop
            S.stop_all(self.env)  # of a RUNNING launcher is covered on macOS and by test_uninstall_keeps_data)
        shutil.rmtree(self.home / "venv-v1.1.0")
        shutil.rmtree(self.home / "launcher-venv")
        (self.home / "launcher.py").unlink()
        self.install("--source", str(repo), "--no-autostart")
        self.assertEqual((self.data / "api_token").read_text(), token)
        self.assertEqual(json.loads((self.data / "settings.json").read_text())["created_at"], created)
        self.assertIn("keep me", (self.data / "accounts.json").read_text())
        self.assertEqual((self.data / "db" / "orders.db").read_bytes(), b"sqlite-ish")
        self.assertTrue(S.venv_py(self.home / "venv-v1.1.0").exists())
        self.assertTrue(S.venv_py(self.home / "launcher-venv").exists())
        self.assertTrue((self.home / "launcher.py").is_file())
        self.assertEqual(S.current_ref(self.home), "releases/v1.1.0")
        self.assertEqual(self.health_version(), "1.1.0")
        self.assertFalse(S.alive(first_launcher), "old launcher must be stopped during repair")
        second_launcher = S.read_pid(self.data / "run" / "launcher.pid")
        self.assertTrue(S.alive(second_launcher))
        log_text = (self.home / "installer.log").read_text()
        self.assertEqual(log_text.count("Scalefox installer "), 2, "log is appended, not replaced")

        # --latest moves to v1.2.0
        self.install("--source", str(repo), "--no-autostart", "--latest")
        self.assertEqual(S.current_ref(self.home), "releases/v1.2.0")
        self.assertEqual(self.health_version(), "1.2.0")
        self.assertEqual((self.data / "api_token").read_text(), token)
        self.assertEqual((self.home / "VERSION").read_text().strip(), "v1.2.0")
        self.assertEqual((self.home / "update.py").read_text(), "# fake updater shipped with 1.2.0\n",
                         "update.py is refreshed from the new release")
        last = json.loads((self.data / "stub_starts.jsonl").read_text().splitlines()[-1])
        self.assertEqual(Path(last["prefix"]).resolve(), (self.home / "venv-v1.2.0").resolve())

    def test_uninstall_keeps_data(self):
        repo = S.make_fake_repo(self.root)
        self.install("--source", str(repo), "--no-autostart")
        (self.data / "accounts.json").write_text('{"accounts": []}')
        launcher_pid = S.read_pid(self.data / "run" / "launcher.pid")
        app_pid = S.read_pid(self.data / "run" / "app.pid")
        proc = S.run_install(self.env, "--uninstall")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertFalse(self.home.exists())
        self.assertTrue((self.data / "api_token").is_file())
        self.assertFalse((Path(self.env["SCALEFOX_LOCATION_DIR"]) / "install_path.txt").exists(),
                         "uninstall removes the location note of this install")
        self.assertTrue((self.data / "accounts.json").is_file())
        self.assertTrue((self.data / "logs" / "uninstall.log").is_file())
        self.assertFalse(S.link_file(self.env).exists())
        self.assertFalse(S.alive(launcher_pid))
        self.assertFalse(S.alive(app_pid))
        self.assertIsNone(S.get_health(self.port)[0])
        self.assertIn("kept", proc.stdout)
        self.assertIn("Scalefox stopped.", proc.stdout)  # it was running: say so plainly
        self.assertNotIn("no Scalefox launcher/app left running", proc.stdout)

    def test_delete_data_needs_explicit_confirmation(self):
        repo = S.make_fake_repo(self.root)
        self.install("--source", str(repo), "--no-autostart")
        # no tty + no confirmation -> refused and NOTHING changed
        proc = S.run_install(self.env, "--uninstall", "--delete-data")
        self.assertEqual(proc.returncode, 2, proc.stdout)
        self.assertIn("not confirmed", proc.stdout)
        self.assertTrue(self.home.is_dir())
        self.assertEqual(self.health_version(), "1.1.0")
        # wrong path -> refused
        proc = S.run_install(self.env, "--uninstall", "--delete-data", "--confirm-delete-data", str(self.root))
        self.assertEqual(proc.returncode, 2)
        self.assertTrue(self.data.is_dir())
        # --delete-data without --uninstall is rejected
        self.assertEqual(S.run_install(self.env, "--delete-data").returncode, 2)
        # exact data path -> deleted
        proc = S.run_install(self.env, "--uninstall", "--delete-data", "--confirm-delete-data", str(self.data))
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertFalse(self.home.exists())
        self.assertFalse(self.data.exists())

    def test_plain_folder_source_uses_version_file(self):
        repo = S.make_fake_repo(self.root, tags=("v2.0.0",), git_repo=False)
        self.install("--source", str(repo), "--no-autostart", "--no-shortcut")
        self.assertEqual(S.current_ref(self.home), "releases/v2.0.0")
        self.assertEqual(self.health_version(), "2.0.0")
        self.assertFalse(S.link_file(self.env).exists())

    def test_missing_requirements_lock_fails_clearly(self):
        repo = S.make_fake_repo(self.root, tags=("v1.0.0",), lock=None)
        proc = self.install("--source", str(repo), "--no-autostart", ok=False)
        self.assertEqual(proc.returncode, 1)
        self.assertIn("FAILED: requirements.lock not found", proc.stdout)
        self.assertIn("requirements.lock not found", (self.home / "installer.log").read_text())
        self.assertFalse(S.has_current(self.home))

    def test_placeholder_repo_needs_source(self):
        self.env["SCALEFOX_GITHUB_REPO"] = "OWNER/scalefox"  # the real repo is set now; never asks GitHub here
        proc = self.install("--no-autostart", ok=False)
        self.assertEqual(proc.returncode, 1)
        self.assertIn("GITHUB_REPO placeholder", proc.stdout)

    def test_busy_port_is_reported(self):
        repo = S.make_fake_repo(self.root, tags=("v1.0.0",))
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.bind(("127.0.0.1", self.port))
            s.listen(1)
            proc = self.install("--source", str(repo), "--no-autostart", ok=False)
        self.assertEqual(proc.returncode, 1)
        self.assertIn(f"Port {self.port} is already used", proc.stdout)

    def test_refuses_data_root_inside_install_root(self):
        env = dict(self.env, SCALEFOX_DATA_DIR=str(self.home / "data"))
        proc = S.run_install(env, "--uv", str(self.uv), "--no-autostart", "--source", str(self.root))
        self.assertEqual(proc.returncode, 1)
        self.assertIn("must be separate folders", proc.stdout)

    def test_runs_under_python_39(self):
        """The bootstrap must work on a stock macOS Python 3.9 (Command Line Tools)."""
        py39 = "/usr/bin/python3"
        if not os.path.exists(py39):
            self.skipTest("no /usr/bin/python3")
        repo = S.make_fake_repo(self.root, tags=("v1.0.0",))
        proc = S.run_install(self.env, "--uv", str(self.uv), "--source", str(repo), "--no-autostart",
                             python=py39)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertEqual(self.health_version(), "1.0.0")


class GitHubReleaseSourceTests(unittest.TestCase):
    """Default source (no --source): only PUBLISHED GitHub releases, via a local fake api.github.com."""

    def setUp(self):
        self.root = S.make_tmp("gh-")
        self.gh = S.FakeGitHub("acme/scalefox")
        self.port = S.free_port()
        self.env = S.make_env(self.root, self.port, SCALEFOX_GITHUB_API=self.gh.api,
                              SCALEFOX_GITHUB_REPO="acme/scalefox")
        self.uv = S.make_fake_uv(self.root)
        self.home = Path(self.env["SCALEFOX_HOME"])
        self.data = Path(self.env["SCALEFOX_DATA_DIR"])
        for version in ("1.0.0", "1.1.0", "1.2.0", "1.3.0"):
            src = self.root / "rel-src" / f"v{version}"
            S.write_release_files(src, version)
            self.gh.tarballs[f"v{version}"] = S.release_tarball(src)
        R = S.FakeGitHub.release
        self.gh.releases = {"v1.0.0": R("v1.0.0"),                    # published
                            "v1.2.0": R("v1.2.0", draft=True),        # draft
                            "v1.3.0": R("v1.3.0", prerelease=True)}   # pre-release
        # v1.1.0: tag + tarball exist but there is no release (e.g. its release run failed CI)
        self.gh.latest = R("v1.0.0")

    def tearDown(self):
        S.stop_all(self.env)
        self.gh.close()
        S.cleanup_tmp(self.root)

    def install(self, *args):
        return S.run_install(self.env, "--uv", str(self.uv), "--no-autostart", "--no-shortcut", *args)

    def tarballs_requested(self):
        return [p.rsplit("/", 1)[1] for p in self.gh.requests if "/tarball/" in p]

    def test_installs_newest_published_release_only(self):
        proc = self.install()
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn("newest published release: v1.0.0", proc.stdout)
        self.assertEqual(S.current_ref(self.home), "releases/v1.0.0")
        self.assertEqual(S.get_health(self.port)[1]["version"], "1.0.0")
        self.assertIn("/repos/acme/scalefox/releases/latest", self.gh.requests)
        self.assertEqual(self.tarballs_requested(), ["v1.0.0"])
        self.assertFalse(any(p.endswith("/tags") or "/tags?" in p for p in self.gh.requests),
                         "the bare tag list is never consulted")
        self.assertEqual((self.home / "update.py").read_text(), "# fake updater shipped with 1.0.0\n")
        self.assertTrue((self.home / "releases" / "v1.0.0" / "frontend-dist" / "index.html").is_file())
        st = json.loads((self.home / "install-state.json").read_text())
        self.assertEqual((st["source_kind"], st["source"], st["tag"]), ("github-release", "acme/scalefox", "v1.0.0"))

    def test_tag_without_release_draft_and_prerelease_are_refused(self):
        for tag, why in (("v1.1.0", "tag without a release"), ("v1.2.0", "draft"), ("v1.3.0", "pre-release")):
            proc = self.install("--tag", tag)
            self.assertEqual(proc.returncode, 1, f"{why}: {proc.stdout}")
            self.assertIn(f"{tag} is not a published release", proc.stdout, why)
            self.assertIn(f"/repos/acme/scalefox/releases/tags/{tag}", self.gh.requests)
        self.assertEqual(self.tarballs_requested(), [], "nothing is downloaded for an unpublished tag")
        self.assertFalse(S.has_current(self.home))
        proc = self.install("--tag", "v1.0.0")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn("v1.0.0 is a published release", proc.stdout)
        self.assertEqual(S.current_ref(self.home), "releases/v1.0.0")

    def test_latest_that_is_draft_or_prerelease_is_refused(self):
        R = S.FakeGitHub.release
        for bad in (R("v1.2.0", draft=True), R("v1.3.0", prerelease=True), R("v1.3.0-rc1"), None):
            self.gh.latest = bad
            proc = self.install()
            self.assertEqual(proc.returncode, 1, f"{bad}: {proc.stdout}")
            self.assertIn("No published release of acme/scalefox was found", proc.stdout)
        self.assertEqual(self.tarballs_requested(), [])
        self.assertFalse(S.has_current(self.home))

    def test_repair_keeps_version_offline_and_latest_upgrades(self):
        self.assertEqual(self.install().returncode, 0)
        self.gh.releases["v1.1.0"] = S.FakeGitHub.release("v1.1.0")   # v1.1.0 gets published later
        self.gh.latest = S.FakeGitHub.release("v1.1.0")
        before = len(self.gh.requests)
        proc = self.install()
        self.assertEqual(proc.returncode, 0, proc.stdout)
        self.assertEqual(S.current_ref(self.home), "releases/v1.0.0")
        self.assertEqual(self.gh.requests[before:], [], "a repair of an installed release needs no GitHub call")
        proc = self.install("--latest")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertEqual(S.current_ref(self.home), "releases/v1.1.0")
        self.assertEqual(S.get_health(self.port)[1]["version"], "1.1.0")
        self.assertEqual((self.home / "update.py").read_text(), "# fake updater shipped with 1.1.0\n")


if __name__ == "__main__":
    unittest.main()
