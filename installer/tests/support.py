"""Shared test helpers. Temp dirs live OUTSIDE the repo: $SCALEFOX_TEST_TMP if set, else
<repo parent>/analysis/public_release/tmp/installer-tests when that workspace folder exists, else the system temp dir.
Each test removes its own temp dir in tearDown.

Safety: tests never use port 5077, never touch the real home (HOME is a temp folder), ~/Scalefox, ~/ScalefoxData,
~/Library/LaunchAgents or ~/.config/systemd/user, never run launchctl/schtasks/icacls/systemctl
(SCALEFOX_SYSTEM_DRY_RUN=1), never open a browser (--no-browser) and never start Chrome.
"""
from __future__ import annotations

import json
import os
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import textwrap
import time
import urllib.request
from pathlib import Path

TESTS_DIR = Path(__file__).resolve().parent
INSTALLER_DIR = TESTS_DIR.parent
REPO_ROOT = INSTALLER_DIR.parent
_WORKSPACE = REPO_ROOT.parent / "analysis" / "public_release"


def _tmp_base() -> Path:
    if os.environ.get("SCALEFOX_TEST_TMP"):
        return Path(os.environ["SCALEFOX_TEST_TMP"])
    if _WORKSPACE.is_dir():
        return _WORKSPACE / "tmp" / "installer-tests"
    return Path(tempfile.gettempdir()) / "scalefox-installer-tests"


TMP_BASE = _tmp_base()
assert not TMP_BASE.resolve().is_relative_to(REPO_ROOT.resolve()), "test temp dir must be outside the repo"
INSTALL_PY = INSTALLER_DIR / "install.py"
LAUNCHER_PY = INSTALLER_DIR / "launcher.py"
OWNER_PORT = 5077
IS_WIN = os.name == "nt"
IS_LINUX = sys.platform.startswith("linux")
# exit code of a hard-killed app as the launcher reports it: SIGKILL on POSIX, TerminateProcess(handle, 9) on Windows
KILLED_EXIT = 9 if IS_WIN else -9
UV_NAME = "uv.exe" if IS_WIN else "uv"

if str(INSTALLER_DIR) not in sys.path:
    sys.path.insert(0, str(INSTALLER_DIR))

STUB_APP = textwrap.dedent('''
    """Stub Scalefox app for installer tests: /health via http.server (no Flask)."""
    import json, os, sys, time
    from http.server import BaseHTTPRequestHandler, HTTPServer
    from socketserver import ThreadingMixIn

    DATA = os.environ["SALEFOX_DATA_DIR"]
    PORT = int(os.environ["PORT"])
    HOST = os.environ.get("HOST", "127.0.0.1")
    VERSION = "__VERSION__"

    def flag(name):
        return os.path.join(DATA, name)

    if os.path.exists(flag("stub_crash_on_start")):
        sys.exit(5)

    KEYS = ("SALEFOX_SERVER", "HOST", "PORT", "SALEFOX_DATA_DIR", "SALEFOX_TOKEN_FILE", "SCALEFOX_HOME",
            "SCALEFOX_DATA_DIR", "VIRTUAL_ENV", "PYTHONPATH", "FRONTEND_DIST_DIR", "PYTHONUTF8")
    with open(flag("stub_starts.jsonl"), "a") as fh:
        fh.write(json.dumps({"pid": os.getpid(), "t": time.time(), "cwd": os.getcwd(), "exe": sys.executable,
                             "prefix": sys.prefix, "version": VERSION,
                             "env": {k: os.environ.get(k) for k in KEYS}}) + "\\n")

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path == "/health":
                with open(flag("stub_health_hits.log"), "a") as fh:
                    fh.write("%s %s\\n" % (os.getpid(), time.time()))
                try:
                    with open(flag("stub_hang")) as fh:
                        hang_pid = fh.read().strip()
                except OSError:
                    hang_pid = ""
                if hang_pid == str(os.getpid()):
                    time.sleep(3600)
                    return
                body = json.dumps({"status": "healthy", "version": VERSION, "pid": os.getpid()}).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            else:
                self.send_response(404)
                self.end_headers()

        def log_message(self, *args):
            pass

    class Server(ThreadingMixIn, HTTPServer):
        daemon_threads = True
        allow_reuse_address = True

        def server_bind(self):  # no socket.getfqdn(): a slow reverse lookup would delay listen() (macOS CI)
            import socketserver
            socketserver.TCPServer.server_bind(self)
            self.server_name, self.server_port = self.server_address[:2]

    def mark(event):  # when the stub binds / listens: shows where a start that never turns healthy stopped
        with open(flag("stub_events.log"), "a") as fh:
            fh.write("%s %s %.3f\\n" % (os.getpid(), event, time.time()))

    mark("binding")
    server = Server((HOST, PORT), Handler)
    mark("listening")
    server.serve_forever()
''')

FAKE_UV = textwrap.dedent('''
    """Fake uv for tests: records calls, makes venvs with the stdlib, never downloads anything."""
    import json, os, subprocess, sys
    REAL_PY = __REAL_PY__
    args = sys.argv[1:]
    # baked in: on Windows this script runs from inside a copied uv.exe launcher, where __file__ means nothing
    log = os.environ.get("FAKE_UV_LOG") or __LOG__
    with open(log, "a") as fh:
        fh.write(json.dumps({"args": args, "env": {k: v for k, v in os.environ.items() if k.startswith("UV_")}})
                 + "\\n")
    if args == ["--version"]:
        print("uv 0.0.0-fake")
    elif args[:2] == ["python", "install"]:
        pass
    elif args[:2] == ["python", "find"]:
        print(REAL_PY)
    elif args[:1] == ["venv"]:
        py = args[args.index("--python") + 1]
        path = [a for a in args[1:] if not a.startswith("-") and a != py][-1]
        subprocess.check_call([py, "-m", "venv", "--without-pip", path])
    elif args[:2] in (["pip", "sync"], ["pip", "install"]):
        pass
    else:
        sys.stderr.write("fake uv: unsupported %r\\n" % (args,))
        sys.exit(2)
''')


def make_tmp(prefix: str = "t-") -> Path:
    TMP_BASE.mkdir(parents=True, exist_ok=True)
    return Path(tempfile.mkdtemp(prefix=prefix, dir=str(TMP_BASE)))


def cleanup_tmp(path: Path) -> None:
    if os.environ.get("SCALEFOX_KEEP_TMP") == "1":
        return
    shutil.rmtree(path, ignore_errors=True)
    try:  # remove the shared base too once it is empty
        TMP_BASE.rmdir()
    except OSError:
        pass


def free_port(start: int = 5199) -> int:
    for port in range(start, start + 300):
        if port == OWNER_PORT:
            continue
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            try:
                s.bind(("127.0.0.1", port))
            except OSError:
                continue
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            if s.connect_ex(("127.0.0.1", port)) == 0:
                continue
        return port
    raise RuntimeError("no free test port")


def make_fake_uv(root: Path) -> Path:
    d = root / "fake-uv"
    d.mkdir(parents=True, exist_ok=True)
    script = d / "fake_uv.py"
    script.write_text(FAKE_UV.replace("__REAL_PY__", repr(sys.executable))
                      .replace("__LOG__", repr(str(d / "fake_uv.jsonl"))), encoding="utf-8")
    if IS_WIN:
        return _windows_exe_for(script, d / "uv.exe")
    wrapper = d / "uv"
    # A shell wrapper (not a shebang to python) because the project path contains a space.
    wrapper.write_text('#!/bin/sh\nexec "%s" "%s" "$@"\n' % (sys.executable, script), encoding="utf-8")
    wrapper.chmod(0o755)
    return wrapper


def _windows_exe_for(script: Path, exe: Path) -> Path:
    """A real, self-contained .exe that runs `script` with this Python (the installer copies it to bin\\uv.exe and
    runs it, so a .bat or a #!/bin/sh wrapper cannot stand in on Windows). Built with distlib's script launcher, the
    same one pip uses for console scripts (pip vendors it on every Windows Python)."""
    import unittest
    try:
        from pip._vendor.distlib.scripts import ScriptMaker
    except ImportError:  # pragma: no cover - pip without distlib
        try:
            from distlib.scripts import ScriptMaker
        except ImportError:
            raise unittest.SkipTest("no distlib launcher (pip) on this Python: cannot build a fake uv.exe")
    src = exe.parent / "exe-src"
    out = exe.parent / "exe-out"
    src.mkdir(exist_ok=True)
    out.mkdir(exist_ok=True)
    body = script.read_text(encoding="utf-8")
    (src / "fake_tool.py").write_text("#!python\n" + body, encoding="utf-8")  # '#!python' = use maker.executable
    maker = ScriptMaker(str(src), str(out), add_launchers=True)
    maker.executable = sys.executable
    maker.variants = {""}
    made = [Path(m) for m in maker.make("fake_tool.py")]
    built = [m for m in made if m.suffix.lower() == ".exe"]
    if not built:
        raise AssertionError(f"distlib made no .exe (made {made})")
    shutil.copyfile(built[0], exe)
    return exe


def link_file(env: dict) -> Path:
    """Where the installer puts the 'desktop link' on this OS: Windows Desktop\\Scalefox.url, macOS
    Desktop/Scalefox.webloc, Linux ~/.local/share/applications/scalefox.desktop (the app menu)."""
    if IS_WIN:
        return Path(env["SCALEFOX_DESKTOP_DIR"]) / "Scalefox.url"
    if IS_LINUX:
        return Path(env["SCALEFOX_APPLICATIONS_DIR"]) / "scalefox.desktop"
    return Path(env["SCALEFOX_DESKTOP_DIR"]) / "Scalefox.webloc"


def current_ref(home: Path) -> str:
    """'releases/<tag>' the install points at: macOS `current` symlink, Windows `current.txt` (holds the tag)."""
    link = home / "current"
    if link.is_symlink():
        return os.readlink(link).replace("\\", "/")
    txt = home / "current.txt"
    if txt.is_file():
        return "releases/" + txt.read_text(encoding="utf-8").strip()
    raise AssertionError(f"no current / current.txt in {home}")


def has_current(home: Path) -> bool:
    return (home / "current").exists() or (home / "current").is_symlink() or (home / "current.txt").exists()


def venv_py(venv: Path) -> Path:
    return venv / ("Scripts/python.exe" if IS_WIN else "bin/python")


def point_current(home: Path, tag: str) -> None:
    """What the installer/updater write: a relative symlink on POSIX, current.txt on Windows."""
    if IS_WIN:
        (home / "current.txt").write_text(tag, encoding="utf-8")
    else:
        os.symlink(f"releases/{tag}", home / "current")


def hard_kill(pid: int) -> None:
    """Kill one process at once (POSIX SIGKILL; Windows os.kill = TerminateProcess with exit code 9)."""
    os.kill(pid, 9 if IS_WIN else signal.SIGKILL)


def fake_uv_calls(root: Path) -> list:
    p = root / "fake-uv" / "fake_uv.jsonl"
    if not p.exists():
        return []
    return [json.loads(line) for line in p.read_text(encoding="utf-8").splitlines() if line.strip()]


def git(repo: Path, *args: str) -> str:
    env = clean_git_env(repo)
    return subprocess.run(["git", "-c", "user.name=Scalefox Test", "-c", "user.email=test@example.invalid",
                           "-c", "commit.gpgsign=false", "-c", "tag.gpgsign=false", "-c", "init.defaultBranch=main",
                           *args], cwd=str(repo), env=env, check=True, capture_output=True, text=True).stdout


def clean_git_env(repo: Path) -> dict:
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env["GIT_CONFIG_NOSYSTEM"] = "1"
    env["GIT_CONFIG_GLOBAL"] = os.devnull
    env["HOME"] = str(repo.parent)
    return env


def write_release_files(repo: Path, version: str, lock: str = "waitress==3.0.2\n",
                        frontend: str = "frontend-dist") -> None:
    """frontend: "frontend-dist" (prebuilt, normal), "fallback" (only sale-fox-frontend-main/dist) or None."""
    app_dir = repo / "sale-fox-backend-main"
    app_dir.mkdir(parents=True, exist_ok=True)
    if frontend:
        dist = repo / "frontend-dist" if frontend == "frontend-dist" else repo / "sale-fox-frontend-main" / "dist"
        dist.mkdir(parents=True, exist_ok=True)
        (dist / "index.html").write_text(f"<!doctype html><title>Scalefox {version}</title>", encoding="utf-8")
    (app_dir / "app.py").write_text(STUB_APP.replace("__VERSION__", version), encoding="utf-8")
    if lock is not None:
        (repo / "requirements.lock").write_text("# pinned by CI\n" + lock, encoding="utf-8")
    (repo / "VERSION").write_text("v" + version + "\n", encoding="utf-8")
    (repo / "updater").mkdir(exist_ok=True)
    (repo / "updater" / "update.py").write_text(f"# fake updater shipped with {version}\n", encoding="utf-8")


def make_fake_repo(root: Path, tags=("v1.0.0", "v1.1.0"), git_repo: bool = True, lock: str = "waitress==3.0.2\n",
                   name: str = "fake-repo", frontend: str = "frontend-dist") -> Path:
    repo = root / name
    repo.mkdir(parents=True, exist_ok=True)
    if git_repo:
        git(repo, "init", "-q")
    for tag in tags:
        write_release_files(repo, tag.lstrip("v"), lock, frontend)
        if git_repo:
            git(repo, "add", "-A")
            git(repo, "commit", "-q", "-m", f"release {tag}")
            git(repo, "tag", tag)
    if git_repo:
        git(repo, "tag", "nightly")  # non-semver tag must be ignored
    return repo


def add_release_tag(repo: Path, tag: str) -> None:
    write_release_files(repo, tag.lstrip("v"))
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", f"release {tag}")
    git(repo, "tag", tag)


def release_tarball(src: Path, top: str = "acme-scalefox-0123abc") -> bytes:
    """A GitHub-style tarball of `src`: every member under one top folder."""
    import io
    import tarfile
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tf:
        tf.add(str(src), arcname=top, filter=lambda ti: None if ".git" in ti.name.split("/") else ti)
    return buf.getvalue()


class FakeGitHub:
    """Local stand-in for api.github.com (http.server on 127.0.0.1): /repos/<repo>/releases/latest,
    /releases/tags/<tag>, /tarball/<tag>. Records every requested path."""

    def __init__(self, repo: str = "acme/scalefox"):
        import threading
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
        self.repo = repo
        self.latest = None          # release dict or None (-> 404)
        self.releases = {}          # tag -> release dict (published, draft or pre-release)
        self.tarballs = {}          # tag -> bytes (a tag can have a tarball without a release)
        self.requests = []
        gh = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                gh.requests.append(self.path)
                base = f"/repos/{gh.repo}"
                body, ctype = None, "application/json"
                if self.path == base + "/releases/latest" and gh.latest is not None:
                    body = json.dumps(gh.latest).encode()
                elif self.path.startswith(base + "/releases/tags/"):
                    rel = gh.releases.get(self.path.rsplit("/", 1)[1])
                    body = json.dumps(rel).encode() if rel else None
                elif self.path.startswith(base + "/tarball/"):
                    body, ctype = gh.tarballs.get(self.path.rsplit("/", 1)[1]), "application/gzip"
                if body is None:
                    self.send_response(404)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                self.send_response(200)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *a):
                pass

        self.port = free_port()
        self.server = ThreadingHTTPServer(("127.0.0.1", self.port), Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    @property
    def api(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    @staticmethod
    def release(tag: str, draft: bool = False, prerelease: bool = False) -> dict:
        return {"tag_name": tag, "draft": draft, "prerelease": prerelease, "name": tag}

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()


def load_updater():
    """updater/update.py imported read-only (None if that folder is not there)."""
    upd = INSTALLER_DIR.parent / "updater" / "update.py"
    if not upd.is_file():
        return None
    import importlib.util
    spec = importlib.util.spec_from_file_location("scalefox_update_for_test", str(upd))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def make_env(root: Path, port: int, **extra) -> dict:
    assert port != OWNER_PORT, "tests must never use the owner's port"
    home = root / "home"
    (home / "Desktop").mkdir(parents=True, exist_ok=True)
    env = {k: v for k, v in os.environ.items()
           if not k.startswith(("SCALEFOX_", "SALEFOX_", "UV_")) and k not in
           ("VIRTUAL_ENV", "PYTHONPATH", "PYTHONHOME", "CONDA_PREFIX", "XDG_CONFIG_HOME", "XDG_DATA_HOME")}
    env.update({
        "HOME": str(home),
        "SCALEFOX_HOME": str(root / "Scalefox"),
        "SCALEFOX_DATA_DIR": str(root / "ScalefoxData"),
        "SCALEFOX_PORT": str(port),
        "SCALEFOX_SYSTEM_DRY_RUN": "1",
        "SCALEFOX_DESKTOP_DIR": str(home / "Desktop"),
        "SCALEFOX_LAUNCHAGENTS_DIR": str(home / "LaunchAgents"),
        "SCALEFOX_LOCATION_DIR": str(home / "location-note"),  # install_path.txt (launcher / installer)
        # Linux: systemd user unit, XDG autostart entry and app-menu link go into the fake home only
        "SCALEFOX_SYSTEMD_USER_DIR": str(home / ".config" / "systemd" / "user"),
        "SCALEFOX_XDG_AUTOSTART_DIR": str(home / ".config" / "autostart"),
        "SCALEFOX_APPLICATIONS_DIR": str(home / ".local" / "share" / "applications"),
        "SCALEFOX_KEEP_AWAKE": "0",
        "SCALEFOX_HEALTH_INTERVAL": "1",
        "SCALEFOX_HEALTH_TIMEOUT": "1",
        "SCALEFOX_HEALTH_FAILS": "2",
        "SCALEFOX_BACKOFF_BASE": "0.5",
        "SCALEFOX_BACKOFF_MAX": "2",
        "SCALEFOX_STARTUP_TIMEOUT": "20",
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": os.devnull,
    })
    env.update({k: str(v) for k, v in extra.items()})
    for key in ("SCALEFOX_HOME", "SCALEFOX_DATA_DIR", "HOME"):
        assert Path(env[key]).resolve().is_relative_to(TMP_BASE.resolve()), f"{key} must stay in the test tmp dir"
    return env


def run_install(env: dict, *args: str, timeout: float = 240, python: str = sys.executable) -> subprocess.CompletedProcess:
    """Run install.py; on a hang, dump its Python stack (faulthandler via SIGABRT) into the error."""
    cmd = [python, str(INSTALL_PY), "--no-browser", *args]
    env = dict(env, PYTHONFAULTHANDLER="1")
    p = subprocess.Popen(cmd, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                         cwd=str(TMP_BASE), stdin=subprocess.DEVNULL)
    try:
        out, err = p.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        if IS_WIN:  # no SIGABRT for another process on Windows: no stack dump, just stop it
            p.kill()
        else:
            p.send_signal(signal.SIGABRT)
        try:
            out, err = p.communicate(timeout=30)
        except subprocess.TimeoutExpired:  # a child of install.py (launcher / app) still holds the pipes
            p.kill()
            out, err = p.communicate(timeout=30)
        msg = f"install.py hung for {timeout}s\nSTDOUT:\n{(out or '')[-4000:]}\nSTACK:\n{(err or '')[-6000:]}"
        sys.stderr.write("\n" + msg + "\n")  # in the log now (a whole-run timeout would drop the failure report)
        sys.stderr.flush()
        raise AssertionError(msg)
    return subprocess.CompletedProcess(cmd, p.returncode, out, err)


def get_health(port: int, timeout: float = 2.0):
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(f"http://127.0.0.1:{port}/health", timeout=timeout) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except Exception:  # noqa: BLE001
        return None, None


def wait_for(predicate, timeout: float = 30.0, interval: float = 0.3):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        value = predicate()
        if value:
            return value
        time.sleep(interval)
    return predicate()


def read_pid(path: Path) -> int:
    try:
        return int(path.read_text().strip() or 0)
    except (OSError, ValueError):
        return 0


def alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if IS_WIN:  # never os.kill(pid, 0) on Windows: that TERMINATES the process (and there is no WNOHANG)
        import launcher
        return launcher.pid_alive(pid)
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    try:
        done, _ = os.waitpid(pid, os.WNOHANG)
        if done == pid:
            return False
    except ChildProcessError:
        pass
    return True


def stop_all(env: dict) -> None:
    """Stop any launcher/app a test started (stop file first, then signals as a fallback)."""
    data = Path(env["SCALEFOX_DATA_DIR"])
    try:
        subprocess.run([sys.executable, str(LAUNCHER_PY), "--stop"], env=env, capture_output=True, timeout=60)
    except subprocess.SubprocessError:
        pass
    for name in ("launcher.pid", "app.pid"):
        pid = read_pid(data / "run" / name)
        if pid and alive(pid):
            try:
                if IS_WIN:
                    subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True, timeout=30)
                else:
                    os.kill(pid, signal.SIGKILL)
            except (OSError, subprocess.SubprocessError):
                pass


def tail(path: Path, n: int = 40) -> str:
    try:
        return "\n".join(path.read_text(encoding="utf-8", errors="replace").splitlines()[-n:])
    except OSError:
        return f"(no {path})"
