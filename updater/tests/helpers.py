"""Test fixtures for the updater: a local git repo with tagged stub releases, a fake venv installer, a fake
launcher that runs the stub app from `current` on a test port (5199+), and a data root that looks real.
Everything lives under <project>/.scalefox-test-tmp/updater (outside the repo) and is removed afterwards."""
from __future__ import annotations

import hashlib
import json
import os
import random
import shutil
import sqlite3
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
UPDATER_DIR = HERE.parent
sys.path.insert(0, str(UPDATER_DIR))
import update  # noqa: E402

# Temp folders live OUTSIDE the repo (scalefox-public) but inside the project folder; SCALEFOX_TEST_TMP overrides.
TMP_ROOT = Path(os.environ.get("SCALEFOX_TEST_TMP") or (UPDATER_DIR.parent.parent / ".scalefox-test-tmp")) / "updater"
REPO_DIR = TMP_ROOT / "repo with space"
TOKEN = "test-token-7f3a"
FORBIDDEN_PORT = 5077  # the owner's live app: never used by tests
IS_WIN = os.name == "nt"

TAGS = [("v1.0.0", "ok"), ("v1.0.1", "ok"), ("v1.1.0", "ok"),
        ("v1.2.0-broken", "broken"), ("v1.3.0-livefail", "livefail"),
        ("v1.4.0-smokefail", "smokefail"), ("v1.4.1-markfail", "markfail")]

# Smoke-test modules shipped in the stub releases (selected the CI way: `SMOKE = True` or `mark.smoke`).
SMOKE_OK = '''import os, unittest
from pathlib import Path

SMOKE = True


class SmokeOk(unittest.TestCase):
    def test_runs_isolated_in_the_selftest_sandbox(self):
        self.assertEqual(os.environ.get("SCALEFOX_SELFTEST"), "1")
        self.assertIn("selftest", os.environ["SALEFOX_DATA_DIR"])
        self.assertEqual(Path.home().name, "home")
        import app
        self.assertTrue(callable(app.app))
'''
SMOKE_FAIL = '''import unittest

SMOKE = True


class SmokeFail(unittest.TestCase):
    def test_fails(self):
        self.fail("deliberate smoke failure")
'''
MARK_FAIL = '''import unittest


class MarkFail(unittest.TestCase):
    # @pytest.mark.smoke  (CI marker; selected by the text, run with unittest)
    def test_fails(self):
        self.fail("deliberate mark.smoke failure")
'''
SMOKE_BY_MODE = {"smokefail": ("test_smoke_fail.py", SMOKE_FAIL), "markfail": ("test_mark_fail.py", MARK_FAIL)}

STUB_APP = r'''"""Stub Scalefox app for updater tests (pure WSGI, stdlib only)."""
import json, os, re, sys
from pathlib import Path

VERSION = "__TAG__"
MODE = "__MODE__"
if MODE == "broken":
    raise RuntimeError("stub __TAG__: deliberate import failure")

DATA = Path(os.environ.get("SALEFOX_DATA_DIR", "."))
STATUS_FILE = os.environ.get("STUB_STATUS_FILE", "")
LIVE_BAD = False
if MODE == "livefail" and (DATA / "chrome-profiles").is_dir():
    # only with the real data (the self-test sandbox has no chrome-profiles): "migrate" data, then fail /health
    (DATA / "accounts.json").write_text(json.dumps({"migrated_by": VERSION}))
    (DATA / "db" / "added_by_new_version.json").write_text("{}")
    LIVE_BAD = True


def _statuses():
    try:
        return json.loads(Path(STATUS_FILE).read_text())
    except (OSError, ValueError):
        return {}


def app(environ, start_response):
    path = environ.get("PATH_INFO", "")

    def reply(code, obj):
        body = json.dumps(obj).encode()
        start_response(code, [("Content-Type", "application/json"), ("Content-Length", str(len(body)))])
        return [body]

    if path == "/health":
        if LIVE_BAD:
            return reply("500 Internal Server Error", {"status": "broken", "version": VERSION})
        return reply("200 OK", {"status": "healthy", "version": VERSION})
    m = re.match(r"^/api/automation/([a-z]+)/(status|bulk/status)$", path)
    if m:
        st = _statuses()
        try:
            expected = st.get("_token") or (DATA / "api_token").read_text().strip()
        except OSError:
            expected = ""
        if not expected or environ.get("HTTP_X_SALEFOX_TOKEN", "") != expected:
            return reply("401 Unauthorized", {"error": "token"})
        store, kind = m.groups()
        if kind == "status":
            return reply("200 OK", {"status": st.get(store, "idle"), "upi": st.get(store + ":upi")})
        return reply("200 OK", {"status": st.get(store + ":bulk", "idle")})
    return reply("404 Not Found", {"error": "not found"})


if __name__ == "__main__":
    import socketserver, time
    from wsgiref.simple_server import WSGIRequestHandler, WSGIServer, make_server

    class Quiet(WSGIRequestHandler):
        def log_message(self, *args):
            pass

    class Server(socketserver.ThreadingMixIn, WSGIServer):
        # a thread per connection (an idle client never blocks /health) and no socket.getfqdn() between bind and
        # listen (HTTPServer.server_bind does one; slow on macOS CI runners: health never answered in 12 s)
        daemon_threads = True

        def server_bind(self):
            socketserver.TCPServer.server_bind(self)
            self.server_name, self.server_port = self.server_address[:2]
            self.setup_environ()

    print("stub %s binding %.3f" % (os.getpid(), time.time()), flush=True)
    server = make_server("127.0.0.1", int(os.environ["PORT"]), app, server_class=Server, handler_class=Quiet)
    print("stub %s listening %.3f" % (os.getpid(), time.time()), flush=True)
    server.serve_forever()
'''


def git_env():
    env = dict(os.environ)
    env.update({"GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_SYSTEM": os.devnull, "GIT_AUTHOR_NAME": "t",
                "GIT_AUTHOR_EMAIL": "t@example.invalid", "GIT_COMMITTER_NAME": "t",
                "GIT_COMMITTER_EMAIL": "t@example.invalid"})
    return env


def _force_rmtree(path: Path) -> None:
    """rmtree that also removes READ-ONLY files: git marks its object files read-only, and on Windows a plain
    rmtree(ignore_errors=True) then silently leaves the folder behind (CI run 52180174086: the next module's
    build_repo hit FileExistsError on 'repo with space')."""
    def clear_readonly(func, p, _exc):
        try:
            os.chmod(p, stat.S_IWRITE | stat.S_IREAD)
            func(p)
        except OSError:
            pass
    if sys.version_info >= (3, 12):
        shutil.rmtree(str(path), onexc=clear_readonly)
    else:
        shutil.rmtree(str(path), onerror=clear_readonly)


def build_repo(path: Path = REPO_DIR) -> Path:
    _force_rmtree(path)
    if path.exists():
        raise RuntimeError(f"could not remove the old test repository {path} (a file is still in use?)")
    path.mkdir(parents=True)
    env = git_env()

    def git(*args):
        subprocess.run(["git", "-c", "commit.gpgsign=false", "-c", "tag.gpgsign=false", *args], cwd=str(path),
                       env=env, check=True, capture_output=True)

    git("init", "-q")
    for tag, mode in TAGS:
        (path / "backend").mkdir(exist_ok=True)
        (path / "backend" / "app.py").write_text(STUB_APP.replace("__TAG__", tag).replace("__MODE__", mode))
        for old in (path / "backend").glob("test_*.py"):
            old.unlink()
        name, body = SMOKE_BY_MODE.get(mode, ("test_smoke_ok.py", SMOKE_OK))
        (path / "backend" / name).write_text(body)
        (path / "requirements.lock").write_text(f"# pinned packages for {tag} (none for the stub)\n")
        (path / "README.md").write_text(f"stub release {tag}\n")
        git("add", "-A")
        git("commit", "-q", "-m", f"release {tag}")
        git("tag", tag)
    return path


def make_venv_python(venv_dir: Path, python_path: Path) -> None:
    """A python at `python_path` that runs this interpreter. POSIX: a tiny sh wrapper (fast). Windows: a real
    stdlib venv (`python -m venv --without-pip`), because a #!/bin/sh file cannot run there (WinError 193); it
    also gives the pythonw.exe the launcher needs."""
    if IS_WIN:
        subprocess.run([sys.executable, "-m", "venv", "--without-pip", str(venv_dir)], check=True,
                       capture_output=True, timeout=300)
        if not python_path.exists():
            raise AssertionError(f"venv made no {python_path}")
        return
    python_path.parent.mkdir(parents=True, exist_ok=True)
    python_path.write_text(f'#!/bin/sh\nexec "{sys.executable}" "$@"\n')
    python_path.chmod(0o755)


def load_launcher():
    """installer/launcher.py imported read-only (None if that folder is not there): pid / command-line helpers."""
    src = UPDATER_DIR.parent / "installer" / "launcher.py"
    if not src.exists():
        return None
    import importlib.util
    spec = importlib.util.spec_from_file_location("scalefox_launcher_for_updater_tests", str(src))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def pid_alive(pid: int) -> bool:
    """Never os.kill(pid, 0) on Windows: that TERMINATES the process."""
    if IS_WIN:
        return bool(load_launcher().pid_alive(pid))
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    return True


class FakeInstaller:
    """Stands in for uv: makes <venv>/bin/python (or Scripts/python.exe) run this interpreter."""

    def __init__(self, fail_for=()):
        self.fail_for, self.calls = set(fail_for), []

    def install(self, venv_dir, lock_file, python_path, layout, log):
        self.calls.append((Path(venv_dir).name, Path(lock_file).name))
        if Path(venv_dir).name[len("venv-"):] in self.fail_for:
            raise update.UpdateError("install", "fake installer failure")
        make_venv_python(Path(venv_dir), Path(python_path))


class FakeLauncher:
    """Stands in for launcher.py + LaunchAgent/Task: starts the stub app from `current` on the test port."""

    def __init__(self, layout: update.Layout, status_file: Path, log_dir: Path):
        self.layout, self.status_file, self.log_dir = layout, status_file, log_dir
        self.proc = None
        self.events = []

    def stop(self, port):
        self.events.append(("stop", port))
        if self.proc is not None:
            update.kill_tree(self.proc)
            self.proc = None

    def start(self):
        lay = self.layout
        tag = lay.current_tag()
        self.events.append(("start", tag))
        if not tag or (self.proc is not None and self.proc.poll() is None):
            return  # like the real launcher: already running -> nothing to start
        # macOS goes through the `current` symlink (as the real launcher will); Windows reads current.txt
        release = lay.release_dir(tag) if lay.windows else lay.current_link
        app_dir = update.find_app_dir(release)
        env = update._clean_env({"PORT": str(lay.port), "SALEFOX_DATA_DIR": str(lay.data),
                                 "STUB_STATUS_FILE": str(self.status_file), "PYTHONDONTWRITEBYTECODE": "1"})
        out = open(self.log_dir / f"live-{tag}-{len(self.events)}.log", "wb")
        self.proc = update._popen_group([lay.venv_python(tag), "app.py"], cwd=str(app_dir), env=env,
                                        stdout=out, stderr=subprocess.STDOUT)
        out.close()


def make_data(data: Path) -> None:
    (data / "db" / "nested").mkdir(parents=True)
    con = sqlite3.connect(str(data / "db" / "salefox.sqlite3"))
    con.execute("CREATE TABLE orders (id INTEGER PRIMARY KEY, store TEXT, amount INTEGER)")
    con.executemany("INSERT INTO orders (store, amount) VALUES (?, ?)", [("amazon", 100), ("croma", 250)])
    con.commit()
    con.close()
    (data / "db" / "nested" / "blob.bin").write_bytes(os.urandom(200_000))
    (data / "accounts.json").write_text(json.dumps({"schema_version": 1, "amazon": [{"account": 1}]}))
    (data / "settings.json").write_text(json.dumps({"schema_version": 1, "theme": "light"}))
    (data / "cards").mkdir()
    (data / "cards" / "cards.json").write_text(json.dumps({"schema_version": 1, "cards": []}))
    (data / "api_token").write_text(TOKEN)
    (data / "api_token").chmod(stat.S_IRUSR | stat.S_IWUSR)
    for store, acct in (("amazon", "account_1"), ("croma", "account_8")):
        prof = data / "chrome-profiles" / store / acct / "Default"
        prof.mkdir(parents=True)
        (prof / "Cookies").write_bytes(b"cookie-bytes-" + store.encode())
    (data / "logs").mkdir()
    (data / "logs" / "app.log").write_text("app started\n")


def snapshot(data: Path) -> dict:
    """sha256 of every file in the data root except backups/ and logs/ (the updater's only write areas) and run/
    (the launcher's pid files and lock, as update.BACKUP_EXCLUDE: on Windows a running launcher holds launcher.lock
    with msvcrt.locking, and reading it raises PermissionError)."""
    out = {}
    for dirpath, dirnames, filenames in os.walk(str(data)):
        rel_dir = Path(dirpath).relative_to(data)
        if rel_dir == Path("."):
            dirnames[:] = [d for d in dirnames if d not in ("backups", "logs", "run")]
        for name in filenames:
            p = Path(dirpath) / name
            out[(rel_dir / name).as_posix()] = hashlib.sha256(p.read_bytes()).hexdigest()
    return out


def setUpModule():  # noqa: N802 - unittest hook, called from the test module
    TMP_ROOT.mkdir(parents=True, exist_ok=True)
    build_repo()


def tearDownModule():  # noqa: N802
    if TMP_ROOT.exists():
        _force_rmtree(TMP_ROOT)
    try:
        TMP_ROOT.parent.rmdir()  # only if no other helper's tests left anything there
    except OSError:
        pass


class UpdaterTestCase(unittest.TestCase):
    windows = IS_WIN  # the real layout of this OS (WindowsLayoutTests forces True to run the Windows paths on a Mac)

    def setUp(self):
        TMP_ROOT.mkdir(parents=True, exist_ok=True)
        self.tmp = Path(tempfile.mkdtemp(prefix="case-", dir=str(TMP_ROOT)))
        self.addCleanup(shutil.rmtree, str(self.tmp), True)
        self.home = self.tmp / "Scalefox"
        self.data = self.tmp / "Scalefox Data"
        # random base: other helpers run their own test servers on 5199+ at the same time
        self.port = update.free_port(random.randint(5600, 7600))
        self.assertNotEqual(self.port, FORBIDDEN_PORT)
        self.assertGreaterEqual(self.port, 5199)
        self.layout = update.Layout(self.home, self.data, self.port, windows=self.windows)
        make_data(self.data)
        self.status_file = self.tmp / "stub_status.json"
        self.status_file.write_text("{}")
        (self.tmp / "launcher-logs").mkdir()
        self.launcher = FakeLauncher(self.layout, self.status_file, self.tmp / "launcher-logs")
        self.addCleanup(self.launcher.stop, self.port)
        self.installer = FakeInstaller()
        # a test must never reach the real LaunchAgent / scheduled task or the real GitHub repo
        patcher = mock.patch.object(update, "default_restarter",
                                    side_effect=AssertionError("tests must not use the real launcher"))
        patcher.start()
        self.addCleanup(patcher.stop)
        env = mock.patch.dict(os.environ, {"SCALEFOX_HOME": str(self.home), "SCALEFOX_DATA_DIR": str(self.data),
                                           "SCALEFOX_PORT": str(self.port)})
        env.start()
        self.addCleanup(env.stop)

    def updater(self, **kw) -> update.Updater:
        kw.setdefault("installer", self.installer)
        return update.Updater(layout=self.layout, source=update.LocalGitSource(REPO_DIR), restarter=self.launcher,
                              live_health_timeout=kw.pop("live_health_timeout", 12),
                              selftest_health_timeout=15, stop_timeout=kw.pop("stop_timeout", 10), **kw)

    def install(self, tag="v1.0.0"):
        res = self.updater().apply(target_tag=tag)
        self.assertTrue(res["ok"], f"{res}\n{self.app_output()}")
        self.assertEqual(self.layout.current_tag(), tag)
        return res

    def app_output(self) -> str:
        """The stub app's own output (live-<tag>-<n>.log): a start that never turns healthy shows why."""
        parts = []
        for log in sorted((self.tmp / "launcher-logs").glob("*.log")):
            text = log.read_text(encoding="utf-8", errors="replace")
            parts.append(f"--- {log.name}\n{text[-3000:]}")
        return "\n".join(parts) or "(no app output)"

    def set_status(self, mapping: dict):
        self.status_file.write_text(json.dumps(mapping))

    def live_version(self):
        code, body = update.local_get(self.port, "/health", timeout=3)
        return code, json.loads(body.decode()).get("version")
