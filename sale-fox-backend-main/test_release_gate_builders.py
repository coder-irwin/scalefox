"""28 Dec 2026 (release run 52159737977, v1.0.0 not published): the release gate's synthetic releases must break ONLY
the intended way, and the good one must really load.

Found on that run: the D1 "app fails at import" builder put `raise SystemExit(...)` on line 1 of app.py, above
`from __future__ import annotations`, so the release was a SyntaxError (Windows and macOS logs: "from __future__
imports must occur at the beginning of the file") - and the macOS gate reported D1 PASS because any failed update was
accepted. These tests build the gate's releases from THIS tree exactly as the gate does (release_e2e.make_mirror +
synth_tag; windows_e2e.tarball_of_tag + mutated_tarball), then import / serve each generated tree with this
interpreter the way the updater's self-test does (`python -c "import app"` in the release's app folder, scratch data
folder, PORT set). Nothing is installed, no browser or store is opened, nothing listens on a port."""
import ast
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
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
SUPPORT = REPO / ".github" / "workflows" / "support"
BASE_TAG = "v9.9.0"          # tags exist only in the temp repositories below
LIVE_PORT = 7741             # the "live" port D3 breaks /health on; never bound (Flask test client only)
SKIP_DIRS = {".git", "node_modules", "__pycache__", ".venv", "venv", "data", "logs", "scraped_data", ".pytest_cache"}


def _load_support():
    sys.path.insert(0, str(SUPPORT))
    try:
        import release_e2e
        import windows_e2e
    finally:
        sys.path.remove(str(SUPPORT))
    return release_e2e, windows_e2e


def _git(cwd, *args):
    return subprocess.run(["git", "-c", "user.name=gate test", "-c", "user.email=gate@localhost",
                           "-c", "commit.gpgsign=false", "-c", "tag.gpgsign=false", *args],
                          cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


def _release_files():
    """The files a release of this tree contains: tracked + untracked-not-ignored (what the release sync copies)."""
    if (REPO / ".git").exists():
        out = subprocess.run(["git", "ls-files", "-co", "--exclude-standard", "-z"], cwd=REPO, check=True,
                             capture_output=True).stdout.decode("utf-8")
        return [f for f in out.split("\0") if f and (REPO / f).is_file()]
    files = []
    for root, dirs, names in os.walk(REPO):
        dirs[:] = [d for d in dirs if d not in SKIP_DIRS]
        files += [str((Path(root) / n).relative_to(REPO)) for n in names if not n.endswith(".pyc")]
    return files


def _app_env(data: Path, port: int) -> dict:
    """As update.py Updater._app_env gives the self-test (scratch data folder, PORT, UTF-8), on a clean env."""
    env = {k: v for k, v in os.environ.items() if not k.startswith(("SCALEFOX_", "SALEFOX_", "PYTHONPATH"))}
    env.update({"SALEFOX_DATA_DIR": str(data), "SCALEFOX_DATA_DIR": str(data),
                "SALEFOX_TOKEN_FILE": str(data / "api_token"), "PORT": str(port), "SCALEFOX_PORT": str(port),
                "HOST": "127.0.0.1", "SALEFOX_SERVER": "waitress", "SCALEFOX_SELFTEST": "1",
                "PYTHONDONTWRITEBYTECODE": "1", "PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8",
                "HOME": str(data / "home"), "USERPROFILE": str(data / "home")})
    (data / "home").mkdir(parents=True, exist_ok=True)
    return env


HEALTH_PROBE = ("import json, app; r = app.app.test_client().get('/health'); "
                "print('HEALTH', r.status_code, json.dumps(r.get_json()))")


class HeaderInsertTests(unittest.TestCase):
    """release_e2e.insert_after_header: after the docstring and every `from __future__` import, nothing else moves."""

    @classmethod
    def setUpClass(cls):
        cls.gate, _ = _load_support()

    def check(self, text, header_lines):
        out = self.gate.insert_after_header(text, self.gate.BROKEN_IMPORT_LINE)
        compile(out, "app.py", "exec")  # valid Python: the failure must come from running it
        lines = out.splitlines(keepends=True)
        self.assertEqual(lines[header_lines], self.gate.BROKEN_IMPORT_LINE)
        self.assertEqual("".join(lines[:header_lines] + lines[header_lines + 1:]).rstrip("\n"), text.rstrip("\n"))
        with self.assertRaises(SystemExit) as ctx:
            exec(compile(out, "app.py", "exec"), {"__name__": "gate_probe"})  # noqa: S102 - generated test module
        self.assertEqual(str(ctx.exception), self.gate.BROKEN_IMPORT_MESSAGE)

    def test_future_import_first_like_app_py(self):
        self.check("from __future__ import annotations\n\nimport os\nX = 1\n", 1)

    def test_docstring_then_several_future_imports(self):
        text = ('"""Module\n\nwith a long docstring."""\nfrom __future__ import annotations\n'
                "from __future__ import (\n    division,\n)\nimport sys\n")
        self.check(text, 7)  # 3 docstring lines + 4 lines of __future__ imports

    def test_comments_and_shebang_stay_above(self):
        self.check("#!/usr/bin/env python3\n# -*- coding: utf-8 -*-\n# note\nfrom __future__ import annotations\nY = 2\n", 4)

    def test_no_header_inserts_at_the_top(self):
        self.check("import os\nZ = 3\n", 0)

    def test_header_without_trailing_newline(self):
        out = self.gate.insert_after_header('"""doc"""', self.gate.BROKEN_IMPORT_LINE)
        self.assertEqual(out, '"""doc"""\n' + self.gate.BROKEN_IMPORT_LINE)

    def test_the_real_app_py(self):
        """Regression for run 52159737977: prepending made the real app.py a SyntaxError; the gate's insert does not."""
        text = (REPO / "sale-fox-backend-main" / "app.py").read_text("utf-8")
        with self.assertRaises(SyntaxError):
            compile(self.gate.BROKEN_IMPORT_LINE + text, "app.py", "exec")  # the old builder
        out = self.gate.insert_after_header(text, self.gate.BROKEN_IMPORT_LINE)
        tree = ast.parse(out)
        raises = [i for i, n in enumerate(tree.body) if isinstance(n, ast.Raise)]
        futures = [i for i, n in enumerate(tree.body) if isinstance(n, ast.ImportFrom) and n.module == "__future__"]
        self.assertTrue(raises)
        self.assertLess(max(futures or [-1]), raises[0])
        self.assertTrue(all(isinstance(n, (ast.ImportFrom, ast.Expr)) for n in tree.body[:raises[0]]))


class GeneratedReleaseTests(unittest.TestCase):
    """Every synthetic release of the gate (C good, D1-D3 broken) built from this tree as the gate builds it."""

    @classmethod
    def setUpClass(cls):
        cls.gate, cls.win = _load_support()
        cls.root = Path(tempfile.mkdtemp(prefix="salefox_gate_builders_"))
        src = cls.root / "src"
        for rel in _release_files():
            dest = src / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(REPO / rel, dest)
        (src / "VERSION").write_text(BASE_TAG.lstrip("v") + "\n", encoding="utf-8")
        _git(src, "init", "--quiet")
        _git(src, "add", "-A")
        _git(src, "commit", "--quiet", "-m", "base")
        _git(src, "tag", "-a", BASE_TAG, "-m", BASE_TAG)
        cls.src = src
        with contextlib.redirect_stdout(io.StringIO()):  # the gate logs every git command
            cls.mirror = cls.gate.make_mirror(src, cls.root / "mirror")
            cls.nxt = cls.gate.bump(BASE_TAG, 1)
            cls.gate.synth_tag(cls.mirror, BASE_TAG, cls.nxt, cls.gate.harmless_next, "good")
            cls.broken = {}
            for i, b in enumerate(cls.gate.broken_releases(LIVE_PORT), start=2):
                bad = cls.gate.bump(BASE_TAG, i)
                cls.gate.synth_tag(cls.mirror, cls.nxt, bad, b.mutate, b.name)  # D builds on C, as in the gate
                cls.broken[b.name.split()[0]] = (bad, b)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.root, ignore_errors=True)

    # ---------------------------------------------------------------- helpers
    def tree(self, tag) -> Path:
        dest = self.root / f"tree-{tag}"
        if not dest.exists():
            data = subprocess.run(["git", "archive", "--format=tar", tag], cwd=self.mirror, check=True,
                                  capture_output=True).stdout
            with tarfile.open(fileobj=io.BytesIO(data)) as tf:
                tf.extractall(dest, filter="data") if hasattr(tarfile, "data_filter") else tf.extractall(dest)
        return dest

    def changed(self, base, tag):
        return set(_git(self.mirror, "diff", "--name-only", base, tag).splitlines())

    def run_app(self, tree: Path, code: str, port: int):
        data = Path(tempfile.mkdtemp(prefix="data-", dir=self.root))
        return subprocess.run([sys.executable, "-c", code], cwd=tree / "sale-fox-backend-main",
                              env=_app_env(data, port), capture_output=True, text=True, timeout=300)

    def health(self, tree: Path, port: int):
        proc = self.run_app(tree, HEALTH_PROBE, port)
        self.assertEqual(proc.returncode, 0, proc.stderr[-2000:])
        line = [ln for ln in proc.stdout.splitlines() if ln.startswith("HEALTH ")][-1]
        _, status, body = line.split(" ", 2)
        return int(status), json.loads(body)

    def assert_imports(self, tree: Path):
        proc = self.run_app(tree, "import app", LIVE_PORT + 1)
        self.assertEqual(proc.returncode, 0, f"`import app` failed in {tree.name}: {proc.stderr[-2000:]}")

    # ---------------------------------------------------------------- C
    def test_c_next_version_differs_only_by_version_and_one_file_and_loads(self):
        self.assertEqual(self.changed(BASE_TAG, self.nxt), {"VERSION", self.gate.GOOD_UPDATE_FILE})
        tree = self.tree(self.nxt)
        self.assertEqual((tree / "VERSION").read_text("utf-8").strip(), self.nxt.lstrip("v"))
        self.assert_imports(tree)
        status, body = self.health(tree, LIVE_PORT)  # the good release is healthy on the live port too
        self.assertEqual(status, 200, body)
        self.assertEqual(str(body.get("version", "")).lstrip("v"), self.nxt.lstrip("v"))

    # ---------------------------------------------------------------- D1
    def test_d1_fails_at_import_with_the_gate_message_not_a_syntax_error(self):
        bad, broken = self.broken["D1"]
        self.assertEqual(self.changed(self.nxt, bad), {"VERSION", "sale-fox-backend-main/app.py"})
        tree = self.tree(bad)
        app_py = tree / "sale-fox-backend-main" / "app.py"
        compile(app_py.read_text("utf-8"), str(app_py), "exec")
        proc = self.run_app(tree, "import app", LIVE_PORT + 1)
        self.assertEqual(proc.returncode, 1)
        self.assertIn(self.gate.BROKEN_IMPORT_MESSAGE, proc.stderr)
        self.assertNotIn("SyntaxError", proc.stderr)
        self.assertEqual((broken.step, broken.rolled_back), ("selftest", False))

    # ---------------------------------------------------------------- D2
    def test_d2_only_adds_one_missing_pin_and_the_code_still_loads(self):
        bad, broken = self.broken["D2"]
        self.assertEqual(self.changed(self.nxt, bad), {"VERSION", "requirements.lock"})
        before = (self.tree(self.nxt) / "requirements.lock").read_text("utf-8").splitlines()
        after = (self.tree(bad) / "requirements.lock").read_text("utf-8").splitlines()
        self.assertEqual(after[:-1], before)  # every existing pin unchanged (none glued to the new line)
        self.assertEqual(after[-1], f"{self.gate.MISSING_PACKAGE}==0.0.0")
        self.assert_imports(self.tree(bad))
        self.assertEqual((broken.step, broken.rolled_back, broken.reason), ("install", False, self.gate.MISSING_PACKAGE))

    def test_d2_lock_without_trailing_newline(self):
        tmp = Path(tempfile.mkdtemp(dir=self.root))
        (tmp / "requirements.lock").write_text("flask==3.0.0", encoding="utf-8")
        self.gate.break_dependency(tmp)
        self.assertEqual((tmp / "requirements.lock").read_text("utf-8").splitlines(),
                         ["flask==3.0.0", f"{self.gate.MISSING_PACKAGE}==0.0.0"])

    # ---------------------------------------------------------------- D3
    def test_d3_passes_the_self_test_and_fails_health_only_on_the_live_port(self):
        bad, broken = self.broken["D3"]
        self.assertEqual(self.changed(self.nxt, bad), {"VERSION", "sale-fox-backend-main/app.py"})
        tree = self.tree(bad)
        self.assert_imports(tree)
        status, body = self.health(tree, LIVE_PORT + 100)  # the updater's spare self-test port
        self.assertEqual(status, 200, body)
        status, body = self.health(tree, LIVE_PORT)
        self.assertEqual(status, 503, body)
        self.assertEqual((broken.step, broken.rolled_back, broken.reason), ("health", True, "503"))

    # ---------------------------------------------------------------- Windows E2E (GitHub-style tarballs)
    def test_windows_e2e_tarballs_break_the_same_way(self):
        base = self.win.tarball_of_tag(self.src, BASE_TAG)
        cases = {kind: mutate for kind, mutate, _ in self.win.broken_cases(LIVE_PORT)}
        self.assertEqual(len(cases), 2)
        for (kind, mutate), version in zip(cases.items(), ("v9.9.1", "v9.9.2")):
            data = self.win.mutated_tarball(base, version, mutate)
            dest = self.root / f"tarball-{version}"
            with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as tf:
                tf.extractall(dest, filter="data") if hasattr(tarfile, "data_filter") else tf.extractall(dest)
            (top,) = [p for p in dest.iterdir() if p.is_dir()]
            self.assertEqual((top / "VERSION").read_text("utf-8").strip(), version.lstrip("v"))
            if "import" in kind:
                proc = self.run_app(top, "import app", LIVE_PORT + 1)
                self.assertEqual(proc.returncode, 1, proc.stderr[-2000:])
                self.assertIn(self.gate.BROKEN_IMPORT_MESSAGE, proc.stderr)
                self.assertNotIn("SyntaxError", proc.stderr)
            else:
                self.assertEqual(self.health(top, LIVE_PORT + 100)[0], 200)
                self.assertEqual(self.health(top, LIVE_PORT)[0], 503)
        scratch_root = Path(os.environ.get("RUNNER_TEMP") or tempfile.gettempdir())
        self.assertFalse(list(scratch_root.glob("mutate-v9.9.*")), "mutated_tarball left its scratch folder")


class UpdaterResultTests(unittest.TestCase):
    """The gate / Windows E2E accept a broken release only when update.py reports the intended failure."""

    @classmethod
    def setUpClass(cls):
        cls.gate, cls.win = _load_support()
        cls.d = {b.name.split()[0]: b for b in cls.gate.broken_releases(LIVE_PORT)}

    def test_the_27_dec_macos_false_pass_is_now_a_failure(self):
        # macOS gate, run 52159737977: D1 "PASS" although the release was a SyntaxError
        result = {"step": "selftest", "rolled_back": False,
                  "reason": "import app failed (exit 1): Traceback ...\n    from __future__ import annotations\n"
                            "SyntaxError: from __future__ imports must occur at the beginning of the file; the "
                            "running version was not touched"}
        self.assertIn("another reason", self.d["D1"].problem(result))

    def test_intended_failures_pass(self):
        self.assertEqual(self.d["D1"].problem({"step": "selftest", "rolled_back": False, "reason":
                                               "import app failed (exit 1): " + self.gate.BROKEN_IMPORT_MESSAGE}), "")
        self.assertEqual(self.d["D2"].problem({"step": "install", "rolled_back": False, "reason":
                                               f"uv pip install failed: {self.gate.MISSING_PACKAGE} was not found"}), "")
        self.assertEqual(self.d["D3"].problem({"step": "health", "rolled_back": True, "reason":
                                               "no healthy answer (last: /health returned HTTP 503)"}), "")

    def test_wrong_step_or_incomplete_rollback_fails(self):
        self.assertIn("expected step 'health'", self.d["D3"].problem(
            {"step": "health", "rolled_back": False, "reason": "HTTP 503"}))
        self.assertIn("another reason", self.d["D3"].problem(
            {"step": "health", "rolled_back": True, "reason": "/health not reachable ([WinError 10061])"}))
        self.assertIn("expected step 'install'", self.d["D2"].problem({"step": "selftest", "reason": "x"}))
        self.assertTrue(self.d["D1"].problem({}))

    def test_windows_e2e_in_app_statuses(self):
        (_, _, d1), (_, _, d3) = [(k, m, e) for k, m, e in self.win.broken_cases(LIVE_PORT)]
        ok = {"state": "failed", "result": {"step": "selftest", "rolled_back": False,
                                            "reason": "import app failed: " + self.gate.BROKEN_IMPORT_MESSAGE}}
        self.assertEqual(self.win.broken_problem(ok, d1), "")
        busy = {"state": "refused", "message": "Update not started: an order is running.",
                "result": {"step": "busy", "refused": True}}
        self.assertIn("expected 'failed'", self.win.broken_problem(busy, d1))  # used to be accepted
        rolled = {"state": "failed", "result": {"step": "health", "rolled_back": True, "reason": "HTTP 503"}}
        self.assertEqual(self.win.broken_problem(rolled, d3), "")
        self.assertIn("rolled_back", self.win.broken_problem(
            {"state": "failed", "result": {"step": "health", "rolled_back": False, "reason": "HTTP 503"}}, d3))


class PreviousReleaseTests(unittest.TestCase):
    """--prev-tag: the gate (scenario A) and the Windows E2E (step 5) skip for the same reasons, in the same words."""

    @classmethod
    def setUpClass(cls):
        cls.gate, cls.win = _load_support()
        cls.root = Path(tempfile.mkdtemp(prefix="salefox_gate_prev_"))
        (cls.root / "installer").mkdir()
        (cls.root / "installer" / "install.py").write_text("# installer\n", encoding="utf-8")
        _git(cls.root, "init", "--quiet")
        _git(cls.root, "add", "-A")
        _git(cls.root, "commit", "--quiet", "-m", "one")
        for t in ("v1.0.0", "v1.0.1"):
            _git(cls.root, "tag", t)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.root, ignore_errors=True)

    def both(self, wanted, tag):
        gate = self.gate.resolve_prev_tag(wanted, tag, lambda: self.gate.previous_tag(self.root, tag))
        win = self.win.resolve_prev(self.root, tag, wanted)
        self.assertEqual(gate, win)
        return gate

    def test_published_release_equal_to_the_tag_is_skipped(self):
        prev, why = self.both("v1.0.1", "v1.0.1")
        self.assertIsNone(prev)
        self.assertEqual(why, "SKIP: the previous release v1.0.1 is not older than v1.0.1: nothing to update from")

    def test_newer_published_release_is_skipped(self):
        self.assertIsNone(self.both("v1.0.1", "v1.0.0")[0])

    def test_none_and_default(self):
        self.assertEqual(self.both("none", "v1.0.1"),
                         (None, "SKIP: no published release to update from (--prev-tag none)"))
        self.assertEqual(self.both("", "v1.0.1"), ("v1.0.0", ""))
        self.assertEqual(self.both("v1.0.0", "v1.0.2"), ("v1.0.0", ""))
        self.assertEqual(self.both("", "v1.0.0"), (None, "SKIP: no vX.Y.Z tag older than v1.0.0 to update from"))

    def test_bad_values_fail_instead_of_skipping(self):
        with self.assertRaises(self.gate.Fail):
            self.gate.resolve_prev_tag("latest", "v1.0.1", lambda: None)
        with self.assertRaises(self.win.Fail):
            self.win.resolve_prev(self.root, "v1.0.5", "v1.0.3")  # older, but no such git tag


class FakeGitHubTests(unittest.TestCase):
    """windows_e2e.FakeGitHub: what the installer / in-app updater ask api.github.com for."""

    def test_latest_tags_and_tarballs(self):
        _, win = _load_support()
        gh = win.FakeGitHub(0)
        self.addCleanup(gh.server.server_close)
        self.addCleanup(gh.server.shutdown)
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

        def get(path):
            try:
                with opener.open(gh.api + path, timeout=10) as r:
                    return r.status, r.read()
            except urllib.error.HTTPError as e:
                return e.code, b""

        base = f"/repos/{win.FAKE_REPO}"
        self.assertEqual(get(base + "/releases/latest")[0], 404)
        with contextlib.redirect_stdout(io.StringIO()):
            gh.publish("v2.0.0", b"tarball-bytes")
        code, body = get(base + "/releases/latest")
        self.assertEqual((code, json.loads(body)["tag_name"]), (200, "v2.0.0"))
        self.assertEqual(get(base + "/releases/tags/v2.0.0")[0], 200)
        self.assertEqual(get(base + "/releases/tags/v2.0.1")[0], 404)
        self.assertEqual(get(base + "/tarball/v2.0.0"), (200, b"tarball-bytes"))
        self.assertIn(base + "/tarball/v2.0.0", gh.requests)


class GateLayoutTests(unittest.TestCase):
    """release_e2e.Install.current() reads what the LAUNCHER starts: the `current` symlink first (audit E 2.10)."""

    def test_symlink_wins_over_a_stale_current_txt(self):
        gate, _ = _load_support()
        root = Path(tempfile.mkdtemp(prefix="salefox_gate_layout_"))
        self.addCleanup(shutil.rmtree, root, True)
        inst = gate.Install(root, 7742, "layout")
        (inst.home / "releases" / "v1.0.1").mkdir(parents=True)
        (inst.home / "current.txt").write_text("v1.0.0\n", encoding="utf-8")  # stale
        self.assertEqual(inst.current(), "v1.0.0")  # no symlink: current.txt (Windows layout)
        link = inst.home / "current"
        real = str(inst.home / "releases" / "v1.0.1")
        from unittest import mock
        with mock.patch.object(gate.Path, "is_symlink", lambda self: self == link), \
                mock.patch.object(gate.os.path, "realpath", lambda p: real if Path(p) == link else str(p)):
            self.assertEqual(inst.current(), "v1.0.1")


class LockedFileSnapshotTests(unittest.TestCase):
    """Release check run 52169130566 (Windows): every scenario failed with '[Errno 13] Permission denied' because the
    gate hashed files the RUNNING app holds byte-range locks on (SQLite -shm). A locked app file counts as present;
    an unreadable PROTECTED file (sentinel, sentinel DB, api_token) must still fail the data check."""

    def _inst(self, gate):
        root = Path(tempfile.mkdtemp(prefix="salefox_gate_lock_"))
        self.addCleanup(shutil.rmtree, root, True)
        inst = gate.Install(root, 7743, "lock")
        (inst.data / "db").mkdir(parents=True)
        (inst.data / "api_token").write_text("k", encoding="utf-8")
        (inst.data / "db" / "app.sqlite3-shm").write_bytes(b"shm")
        return inst

    def _locked(self, gate, names):
        from unittest import mock
        real = gate.Path.read_bytes
        def read_bytes(path):
            if path.name in names:
                raise PermissionError(13, "Permission denied")
            return real(path)
        return mock.patch.object(gate.Path, "read_bytes", read_bytes)

    def test_app_locked_file_is_present_not_fatal(self):
        gate, _ = _load_support()
        inst = self._inst(gate)
        with self._locked(gate, {"app.sqlite3-shm"}):
            snap = gate.snapshot(inst)
        self.assertEqual(snap["db/app.sqlite3-shm"], gate.LOCKED)
        self.assertNotEqual(snap["api_token"], gate.LOCKED)

    def test_unreadable_protected_file_fails_the_data_check(self):
        gate, _ = _load_support()
        inst = self._inst(gate)
        with self._locked(gate, {"api_token"}):
            before = gate.snapshot(inst)
            with self.assertRaises(gate.Fail) as cm:
                gate.assert_data_intact(inst, before)
        self.assertIn("api_token", str(cm.exception))


class ResourceMeasurementTests(unittest.TestCase):
    """windows_e2e report-only resource step: parsing and process selection (no process is started)."""

    def test_cpu_time_formats(self):
        _, win = _load_support()
        self.assertAlmostEqual(win._cpu_seconds("0:00.12"), 0.12)
        self.assertEqual(win._cpu_seconds("01:02:03"), 3723)
        self.assertEqual(win._cpu_seconds("1-02:03:04"), 93784)

    def test_selects_install_processes_and_their_children(self):
        _, win = _load_support()
        home, data = Path("/x/Rāj Kumar Tëst/Scalefox"), Path("/x/Rāj Kumar Tëst/ScalefoxData")
        rows = [{"pid": 1, "ppid": 0, "name": "python", "cmd": f"python {home}/launcher.py", "ws": 10, "cpu": 0},
                {"pid": 2, "ppid": 1, "name": "python", "cmd": f"{home}/venv-v1/bin/python app.py", "ws": 20, "cpu": 0},
                {"pid": 3, "ppid": 2, "name": "chromedriver", "cmd": "chromedriver --port=1", "ws": 5, "cpu": 0},
                {"pid": 4, "ppid": 3, "name": "chrome.exe", "cmd": f"chrome --user-data-dir={data}/chrome-profiles/a",
                 "ws": 30, "cpu": 0},
                {"pid": 5, "ppid": 0, "name": "python", "cmd": "python unrelated.py", "ws": 99, "cpu": 0}]
        chosen = win.app_processes(rows, (home, data))
        self.assertEqual(sorted(chosen), [1, 2, 3, 4])
        self.assertEqual({p: r["role"] for p, r in chosen.items()},
                         {1: "launcher", 2: "app", 3: "chrome", 4: "chrome"})


class WorkflowGuardTests(unittest.TestCase):
    """release.yml: a manual run validates with the same jobs but can never publish or push."""

    def test_publish_only_for_a_real_tag_push(self):
        text = (REPO / ".github" / "workflows" / "release.yml").read_text("utf-8")
        self.assertIn("workflow_dispatch:", text)
        publish = text[text.index("\n  publish:"):]
        self.assertIn("if: success() && github.event_name == 'push' && startsWith(github.ref, 'refs/tags/')", publish)
        self.assertIn('select(.value.result != "success")', publish)  # cancelled / skipped needs block publishing
        self.assertIn("needs: [verify-tag, ci, install-gate, windows-e2e]", publish)
        self.assertEqual(text.count("contents: write"), 1)  # only the publish job can write
        before_publish = text[:text.index("\n  publish:")]
        self.assertNotIn("persist-credentials: true", text)
        self.assertEqual(before_publish.count("actions/checkout@"), before_publish.count("persist-credentials: false"))
        self.assertNotIn("git push", text)


if __name__ == "__main__":
    unittest.main()
