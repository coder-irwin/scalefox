#!/usr/bin/env python3
"""Scalefox updater (stdlib only, Python 3.9+, macOS + Windows + Linux).

CLI:
    python update.py --check              is a newer release available?
    python update.py --apply [--tag vX]   install the newest release (or the given tag) safely
    python update.py --rollback           go back to the version that ran before the last update
    python update.py --status             what is installed, what ran last, is an update running

API for the in-app "Update" button:
    check_for_update() -> dict
    apply_update(progress_cb=None) -> dict
    rollback() -> dict
    read_status() -> dict
    spawn_detached_update() -> pid      (run the update in its own process so the app restart cannot kill it)

Flow of --apply (see README.md):
    latest tag -> compare with VERSION -> refuse while any store run is busy -> back up the data folder
    (everything except chrome-profiles, logs, backups, run, *.tmp; verified file by file) -> fetch the tag into
    releases/<tag> -> new venv-<tag> with uv -> self-test on a spare port with a throwaway copy of the data
    -> busy re-check -> switch `current` -> restart the launcher -> /health on the live port within 90 s.
    Any failure after the switch: stop the app, switch back, restore the data backup, start the old version.

Data root rule: this file only ever writes inside <data>/backups and <data>/logs, except when restoring a
backup after a failed update (and then only files that the backup holds; files the new version created are
moved into the backup folder, never deleted).
"""
from __future__ import annotations

import argparse
import contextlib
import fnmatch
import hashlib
import json
import os
import platform
import re
import shutil
import signal
import stat
import socket
import sqlite3
import subprocess
import sys
import tarfile
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path, PurePosixPath
from typing import Callable, Dict, Iterable, List, Optional, Tuple

# ----------------------------------------------------------------------------------------------- constants
REPO = "coder-irwin/scalefox"  # public GitHub repo "owner/name"
GITHUB_API = "https://api.github.com"
STORES = ("amazon", "flipkart", "croma", "jiomart", "reliance", "apple", "samsung", "vivo", "oppo", "xiaomi")
STORE_NAMES = {"amazon": "Amazon", "flipkart": "Flipkart", "croma": "Croma", "jiomart": "JioMart",
               "reliance": "Reliance Digital", "apple": "Apple", "samsung": "Samsung", "vivo": "vivo",
               "oppo": "OPPO", "xiaomi": "Mi (Xiaomi)"}
# running / starting / awaiting_* are busy (contract). paused, busy (another user's run) and a missing status are
# treated as busy too, the same list tools/deploy_live.sh uses on the owner's laptop.
BUSY_STATES = frozenset({"running", "starting", "paused", "busy", "unknown"})
TOKEN_HEADER = "X-SaleFox-Token"
DEFAULT_PORT = 5077
KEEP_RELEASES = 2
KEEP_BACKUPS = 5
LIVE_HEALTH_TIMEOUT = 90
SELFTEST_HEALTH_TIMEOUT = 60
STOP_TIMEOUT = 30
# Top-level names in the data root that are never backed up or restored: chrome-profiles (listed only), our own
# backups/logs, and run/ (launcher.pid, app.pid, launcher.lock: a restore must never put back a stale pid that may
# now name another program). Files matching BACKUP_EXCLUDE_FILES (half-written temp files) are skipped at any depth.
BACKUP_EXCLUDE = ("chrome-profiles", "backups", "logs", "run")
BACKUP_EXCLUDE_FILES = ("*.tmp",)
SANDBOX_EXCLUDE = ("cards",)  # card data is never copied into the self-test sandbox
LAUNCH_AGENT_LABEL = "in.scalefox.user"
WINDOWS_TASK = "Scalefox"
SYSTEMD_UNIT = "scalefox.service"  # Linux: systemd --user unit written by install.py
UV_PYTHON = "3.12"
# uv settings for every uv call (Python + package cache inside the install root, uv-managed Python only, no uv.toml).
# MUST stay identical to UV_ENV_NAMES / uv_env in installer/launcher.py (a test compares both functions).
UV_ENV_NAMES = ("UV_PYTHON_INSTALL_DIR", "UV_CACHE_DIR", "UV_NO_CONFIG", "UV_MANAGED_PYTHON", "UV_NO_PROGRESS")
# = installer/launcher.py SCRUB_ENV: dropped from uv's environment (they would point at another Python).
UV_SCRUB_ENV = ("VIRTUAL_ENV", "CONDA_PREFIX", "CONDA_DEFAULT_ENV", "PYTHONHOME", "PYTHONPATH",
                "PYTHONSTARTUP", "__PYVENV_LAUNCHER__")
# Self-test server port: the first free port at or above <live port> + SELFTEST_PORT_OFFSET (downwards from
# <live port> - SELFTEST_PORT_OFFSET when that runs past 65535), trying up to SELFTEST_PORT_TRIES allowed ports.
# Never the live port, never below 1024, never inside SELFTEST_FORBIDDEN_PORTS (the Chrome DevTools ranges the app's
# store windows use: a throwaway server there could collide with a live checkout window).
SELFTEST_PORT_OFFSET = 100
SELFTEST_PORT_TRIES = 300
SELFTEST_FORBIDDEN_PORTS = ((9400, 9899), (12001, 14600))
# Optional fixed self-test port (env). Used only when it is 1024-65535, not the live port, not in
# SELFTEST_FORBIDDEN_PORTS and free; otherwise ignored with a log line and the rule above picks the port.
SELFTEST_PORT_ENV = "SCALEFOX_SELFTEST_PORT"
BACKUP_MARK = "scalefox-updater"
# Smoke-test modules: top-level test_*.py in the app folder containing `mark.smoke` or a line `SMOKE = True`.
# MUST stay identical to SMOKE_MARK in .github/workflows/support/run_tests.py (a test compares them); like CI, the
# selected modules are run whole with unittest.
SMOKE_MARK = re.compile(r"mark\.smoke\b|^SMOKE\s*=\s*True\b", re.M)
TAG_RE = re.compile(r"^v(\d+)\.(\d+)\.(\d+)(?:-([0-9A-Za-z][0-9A-Za-z.-]*))?$")
# Folders searched for app.py, first match wins. MUST stay identical to APP_DIR_CANDIDATES in installer/launcher.py
# (a test compares them) so the self-test checks exactly the app the launcher will run.
APP_DIR_CANDIDATES = ("", "backend", "sale-fox-backend-main")

# Started with the NEW venv's python inside the release's app folder: imports app and serves its WSGI object
# without running app.py's __main__ block (no schedulers, no browsers during the self-test).
SERVE_SNIPPET = r"""
import os, sys
sys.path.insert(0, os.getcwd())
import app as _m
application = getattr(_m, "app")
port = int(os.environ["PORT"])
try:
    from waitress import serve
except ImportError:
    print("waitress not installed; self-test uses wsgiref", file=sys.stderr)
    import socketserver
    from wsgiref.simple_server import WSGIServer, make_server

    class _Server(socketserver.ThreadingMixIn, WSGIServer):
        # a thread per connection, and no socket.getfqdn() between bind and listen (HTTPServer.server_bind does
        # one; on macOS CI runners it outlasted the 15 s self-test health wait)
        daemon_threads = True

        def server_bind(self):
            socketserver.TCPServer.server_bind(self)
            self.server_name, self.server_port = self.server_address[:2]
            self.setup_environ()

    make_server("127.0.0.1", port, application, server_class=_Server).serve_forever()
else:
    serve(application, host="127.0.0.1", port=port, threads=4)
"""

ProgressCb = Callable[[str, int, str], None]


# ------------------------------------------------------------------------------------------------- errors
class UpdateError(Exception):
    """A step failed. `step` names it, `reason` is the exact cause in plain words."""

    def __init__(self, step: str, reason: str):
        super().__init__(f"{step}: {reason}")
        self.step = step
        self.reason = reason


class Refused(UpdateError):
    """Nothing was changed: busy run, another update running, nothing kept to roll back to."""


# ------------------------------------------------------------------------------------------------- layout
def _abs(p) -> str:
    return os.path.normcase(os.path.abspath(str(p)))


def _inside(path, root) -> bool:
    path, root = _abs(path), _abs(root)
    return path == root or path.startswith(root.rstrip(os.sep) + os.sep)


class Layout:
    """Install root + data root paths. `windows` switches current.txt / Scripts\\python.exe (tests set it)."""

    def __init__(self, home=None, data=None, port=None, windows: Optional[bool] = None):
        self.windows = (os.name == "nt") if windows is None else bool(windows)
        if self.windows:
            base = Path(os.environ.get("LOCALAPPDATA") or (Path.home() / "AppData" / "Local"))
            def_home, def_data = base / "Scalefox", base / "ScalefoxData"
        else:
            def_home, def_data = Path.home() / "Scalefox", Path.home() / "ScalefoxData"
        self.home = Path(home or os.environ.get("SCALEFOX_HOME") or def_home)
        self.data = Path(data or os.environ.get("SCALEFOX_DATA_DIR") or def_data)
        self.port = resolve_port(self.data, port)
        if _inside(self.home, self.data) or _inside(self.data, self.home):
            raise UpdateError("setup", f"install folder {self.home} and data folder {self.data} must be separate")
        if self.data.name == ".sale-fox":
            raise UpdateError("setup", "refusing to use ~/.sale-fox as the data folder")

    releases = property(lambda self: self.home / "releases")
    backups = property(lambda self: self.data / "backups")
    logs = property(lambda self: self.data / "logs")
    token_file = property(lambda self: self.data / "api_token")
    version_file = property(lambda self: self.home / "VERSION")
    state_file = property(lambda self: self.home / "update_state.json")
    status_file = property(lambda self: self.home / "update_status.json")
    lock_file = property(lambda self: self.home / "update.lock")
    current_link = property(lambda self: self.home / "current")
    current_txt = property(lambda self: self.home / "current.txt")

    def release_dir(self, tag: str) -> Path:
        return self.releases / tag

    def venv_dir(self, tag: str) -> Path:
        return self.home / f"venv-{tag}"

    def venv_python(self, tag: str) -> Path:
        """venv-<tag>'s python; falls back to the installer's venv/ for a tag that never had its own venv."""
        own = self._python_in(self.venv_dir(tag))
        if own.exists():
            return own
        shared = self._python_in(self.home / "venv")
        return shared if shared.exists() else own

    def _python_in(self, venv: Path) -> Path:
        return venv / ("Scripts/python.exe" if self.windows else "bin/python")

    def current_tag(self) -> Optional[str]:
        try:
            if self.windows:
                tag = self.current_txt.read_text(encoding="utf-8").strip()
            else:
                tag = Path(os.readlink(str(self.current_link))).name
        except OSError:
            return None
        return tag or None

    def set_current(self, tag: Optional[str]) -> None:
        """Atomic switch. macOS: `current` symlink -> releases/<tag>; Windows: current.txt holds the tag."""
        self.home.mkdir(parents=True, exist_ok=True)
        if self.windows:
            if tag is None:
                with contextlib.suppress(FileNotFoundError):
                    self.current_txt.unlink()
                return
            _atomic_write(self.current_txt, tag + "\n")
            return
        if tag is None:
            with contextlib.suppress(FileNotFoundError):
                self.current_link.unlink()
            return
        tmp = self.home / f".current.{os.getpid()}"
        with contextlib.suppress(FileNotFoundError):
            tmp.unlink()
        os.symlink(os.path.join("releases", tag), str(tmp))
        os.replace(str(tmp), str(self.current_link))


def _valid_port(raw) -> Optional[int]:
    try:
        port = int(raw)
    except (TypeError, ValueError):
        return None
    return port if 1 <= port <= 65535 else None


def resolve_port(data_root: Path, explicit=None) -> int:
    """Live app port: explicit (--port), then SCALEFOX_PORT, then <data>/settings.json "port" (written by the
    installer), then 5077. Env/settings follow installer/launcher.py resolve_port (first value set wins; an invalid
    one means 5077). An invalid explicit --port is an error."""
    if explicit not in (None, ""):
        port = _valid_port(explicit)
        if port is None:
            raise UpdateError("setup", f"invalid port {explicit!r}")
        return port
    settings = _read_json(Path(data_root) / "settings.json", {})
    from_settings = settings.get("port") if isinstance(settings, dict) else None
    raw = os.environ.get("SCALEFOX_PORT") or from_settings or DEFAULT_PORT
    return _valid_port(raw) or DEFAULT_PORT


def _close_http_error(exc) -> None:
    """HTTPError.close() can raise when the error has no body (fp=None, seen on Python 3.9): ignore it."""
    try:
        exc.close()
    except Exception:  # noqa: BLE001
        pass


def _atomic_write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=f".{path.name}.", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        # Windows: a reader holding the file open (the app polling update_status.json for the dashboard, a test)
        # makes the replace fail with PermissionError for a moment; retry instead of losing the final status
        for attempt in range(20):
            try:
                os.replace(tmp, str(path))
                break
            except PermissionError:
                if attempt == 19:
                    raise
                time.sleep(0.1)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise


def _read_json(path: Path, default=None):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def _guard_data_write(layout: Layout, path, restoring: bool = False) -> None:
    """Every write the updater makes passes here: inside the data root only backups/ and logs/ are allowed."""
    if _inside(path, layout.data) and not restoring and not (
            _inside(path, layout.backups) or _inside(path, layout.logs)):
        raise UpdateError("safety", f"refusing to write inside the data folder: {path}")


# ----------------------------------------------------------------------------------------------- logging
_REDACT = [
    (re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+"), "<email>"),
    (re.compile(r"\b\d{12,19}\b"), "<number>"),
    (re.compile(r"(?<!\d)(?:\+?91[- ]?)?\d{10}(?!\d)"), "<phone>"),
]


def redact(text: str) -> str:
    for rx, rep in _REDACT:
        text = rx.sub(rep, text)
    return text


class UpdateLog:
    MAX_BYTES = 1_000_000

    def __init__(self, layout: Layout, echo: bool = False):
        self.layout, self.echo = layout, echo
        self.path = layout.logs / "update.log"

    def __call__(self, msg: str, level: str = "INFO") -> None:
        line = f"{time.strftime('%Y-%m-%d %H:%M:%S')} {level} {redact(str(msg))}"
        try:
            _guard_data_write(self.layout, self.path)
            self.path.parent.mkdir(parents=True, exist_ok=True)
            if self.path.exists() and self.path.stat().st_size > self.MAX_BYTES:
                for i in (2, 1):
                    src = self.path.with_name(f"update.log.{i}")
                    if src.exists():
                        os.replace(str(src), str(self.path.with_name(f"update.log.{i + 1}")))
                os.replace(str(self.path), str(self.path.with_name("update.log.1")))
            with open(self.path, "a", encoding="utf-8") as fh:
                fh.write(line + "\n")
        except OSError:
            pass
        if self.echo:
            print(line, file=sys.stderr)


# --------------------------------------------------------------------------------------------- lock file
class LockBusy(Refused):
    pass


class FileLock:
    """OS lock on <install>/update.lock: released by the OS if the process dies, so it never goes stale."""

    def __init__(self, path: Path):
        self.path = Path(path)
        self.info_path = self.path.with_name(self.path.name + ".info")
        self._fh = None

    @staticmethod
    def _try_lock(fh) -> bool:
        try:
            if os.name == "nt":
                import msvcrt
                fh.seek(0)
                msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            return True
        except OSError:
            return False

    def acquire(self, wait: float = 0.0) -> "FileLock":
        """wait: seconds to keep trying (covers a /status probe holding the lock for a moment)."""
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fh = open(self.path, "a+")
        deadline = time.time() + wait
        while not self._try_lock(fh):
            if time.time() < deadline:
                time.sleep(0.1)
                continue
            fh.close()
            info = _read_json(self.info_path, {}) or {}
            since = info.get("since", "unknown time")
            raise LockBusy("lock", f"another update or rollback is already running (pid {info.get('pid', '?')}, "
                                   f"started {since}); wait for it to finish")
        self._fh = fh
        with contextlib.suppress(OSError):
            _atomic_write(self.info_path, json.dumps({"pid": os.getpid(), "since": time.strftime("%Y-%m-%d %H:%M:%S")}))
        return self

    def release(self) -> None:
        if self._fh is None:
            return
        try:
            if os.name == "nt":
                import msvcrt
                self._fh.seek(0)
                with contextlib.suppress(OSError):
                    msvcrt.locking(self._fh.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl
                fcntl.flock(self._fh.fileno(), fcntl.LOCK_UN)
        finally:
            self._fh.close()
            self._fh = None

    def __enter__(self):
        return self.acquire(wait=2.0)

    def __exit__(self, *exc):
        self.release()


# -------------------------------------------------------------------------------------------- tags / git
def parse_tag(tag: str):
    m = TAG_RE.match(tag or "")
    if not m:
        return None
    major, minor, patch, pre = m.groups()
    return (int(major), int(minor), int(patch), 0 if pre else 1, pre or "")


def is_newer(candidate: str, current: Optional[str]) -> bool:
    c = parse_tag(candidate)
    if c is None:
        return False
    cur = parse_tag(current or "") or (0, 0, 0, 0, "")
    return c > cur


def pick_latest(tags: Iterable[str], allow_prerelease: bool = False) -> Optional[str]:
    good = [t for t in tags if parse_tag(t) and (allow_prerelease or parse_tag(t)[3] == 1)]
    return max(good, key=parse_tag) if good else None


def _safe_extract_tar(fileobj, dest: Path, log: Callable = lambda *_a, **_k: None) -> dict:
    """Extract a tarball whose members sit under ONE top folder into dest (top folder stripped).
    Rejects absolute paths and '..'; skips links and device files. Returns {"commit": ...}."""
    dest.mkdir(parents=True, exist_ok=True)
    with tarfile.open(fileobj=fileobj, mode="r:*") as tar:
        members = [m for m in tar.getmembers() if m.name not in ("pax_global_header",)]
        tops = {PurePosixPath(m.name).parts[0] for m in members if PurePosixPath(m.name).parts}
        if len(tops) != 1:
            raise UpdateError("fetch", f"release archive has {len(tops)} top folders, expected 1")
        count = 0
        for m in members:
            parts = PurePosixPath(m.name).parts[1:]
            if not parts:
                continue
            if m.name.startswith(("/", "\\")) or any(p in ("..", "") or ":" in p for p in parts):
                raise UpdateError("fetch", f"release archive has an unsafe path: {m.name!r}")
            target = dest.joinpath(*parts)
            if m.isdir():
                target.mkdir(parents=True, exist_ok=True)
            elif m.isreg():
                target.parent.mkdir(parents=True, exist_ok=True)
                src = tar.extractfile(m)
                with open(target, "wb") as out:
                    shutil.copyfileobj(src, out)
                os.chmod(str(target), 0o755 if m.mode & 0o111 else 0o644)
                count += 1
            else:
                log(f"skipped non-regular archive entry {m.name}", "WARN")
        if count == 0:
            raise UpdateError("fetch", "release archive is empty")
        return {"commit": (tar.pax_headers or {}).get("comment", ""), "files": count}


class GitHubSource:
    """Public GitHub repo, no token. Only PUBLISHED releases are offered: GET /releases/latest (GitHub leaves out
    drafts and pre-releases; checked again here) and the tag must be plain vX.Y.Z. A tag without a release (e.g.
    one whose release run failed CI) is never offered. Code comes from that tag's tarball (no git needed)."""

    def __init__(self, repo: str = REPO, api: str = GITHUB_API, timeout: int = 30):
        self.repo, self.api, self.timeout = repo, api.rstrip("/"), timeout

    def describe(self) -> str:
        return f"github:{self.repo}"

    def _check_repo(self):
        if not re.match(r"^[\w.-]+/[\w.-]+$", self.repo) or self.repo.startswith("OWNER/"):
            raise UpdateError("check", f"update source is not configured (REPO = {self.repo!r})")

    def _get(self, url: str, none_on_404: bool = False) -> Optional[bytes]:
        req = urllib.request.Request(url, headers={"Accept": "application/vnd.github+json",
                                                   "User-Agent": "scalefox-updater"})
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                return resp.read()
        except urllib.error.HTTPError as exc:
            _close_http_error(exc)
            if none_on_404 and exc.code == 404:
                return None
            raise UpdateError("check", f"GitHub answered HTTP {exc.code} for {url}") from exc
        except (urllib.error.URLError, OSError) as exc:
            raise UpdateError("check", f"could not reach GitHub ({getattr(exc, 'reason', exc)})") from exc

    def _get_json(self, path: str, none_on_404: bool = False):
        self._check_repo()
        body = self._get(f"{self.api}/repos/{self.repo}{path}", none_on_404=none_on_404)
        if body is None:
            return None
        try:
            return json.loads(body.decode("utf-8"))
        except ValueError as exc:
            raise UpdateError("check", f"GitHub sent unreadable JSON for {path}") from exc

    @staticmethod
    def _offerable(rel, allow_prerelease: bool) -> bool:
        if not isinstance(rel, dict) or rel.get("draft") is not False:
            return False
        if rel.get("prerelease") is not False and not allow_prerelease:
            return False
        tag = parse_tag(str(rel.get("tag_name") or ""))
        return tag is not None and (allow_prerelease or tag[3] == 1)

    def latest(self, allow_prerelease: bool = False) -> Optional[str]:
        """Newest published release; None if there is none. Never looks at bare tags."""
        if allow_prerelease:  # /releases lists pre-releases too (never drafts here: they fail _offerable)
            rels = self._get_json("/releases?per_page=100") or []
        else:
            rel = self._get_json("/releases/latest", none_on_404=True)
            rels = [rel] if rel else []
        tags = [r["tag_name"] for r in rels if self._offerable(r, allow_prerelease)]
        return pick_latest(tags, allow_prerelease)

    def is_published(self, tag: str, allow_prerelease: bool = False) -> bool:
        rel = self._get_json(f"/releases/tags/{tag}", none_on_404=True)
        return bool(rel) and rel.get("tag_name") == tag and self._offerable(rel, allow_prerelease)

    def fetch(self, tag: str, dest: Path, log: Callable) -> dict:
        self._check_repo()
        try:
            body = self._get(f"{self.api}/repos/{self.repo}/tarball/{tag}")
        except UpdateError as exc:
            raise UpdateError("fetch", exc.reason) from exc
        import io
        info = _safe_extract_tar(io.BytesIO(body), dest, log)
        info["source"] = self.describe()
        return info


class LocalGitSource:
    """A git repo on disk (tests, or an offline mirror): `--repo <path>`."""

    def __init__(self, path):
        self.path = str(Path(path).resolve())

    def describe(self) -> str:
        return f"git:{self.path}"

    def _git(self, *args, binary=False) -> bytes:
        try:
            out = subprocess.run(["git", "-C", self.path, *args], capture_output=True, timeout=300,
                                 **_no_window_kw())
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise UpdateError("check", f"git failed: {exc}") from exc
        if out.returncode != 0:
            raise UpdateError("check", f"git {' '.join(args)} failed: {out.stderr.decode(errors='replace').strip()}")
        return out.stdout

    def list_tags(self) -> List[str]:
        return [t.strip() for t in self._git("tag", "--list").decode().splitlines() if t.strip()]

    # A local repo has no GitHub releases: every vX.Y.Z tag counts as published (pre-release suffixes still only
    # with allow_prerelease for "latest"; an explicitly named tag is allowed, which the tests use).
    def latest(self, allow_prerelease: bool = False) -> Optional[str]:
        return pick_latest(self.list_tags(), allow_prerelease)

    def is_published(self, tag: str, allow_prerelease: bool = False) -> bool:
        return tag in self.list_tags()

    def fetch(self, tag: str, dest: Path, log: Callable) -> dict:
        import io
        try:
            body = self._git("archive", "--format=tar", "--prefix=release/", f"refs/tags/{tag}")
        except UpdateError as exc:
            raise UpdateError("fetch", exc.reason) from exc
        info = _safe_extract_tar(io.BytesIO(body), dest, log)
        info["source"] = self.describe()
        return info


def make_source(repo: Optional[str] = None):
    """--repo (a local git checkout or owner/name), else the published repo. SCALEFOX_GITHUB_REPO / SCALEFOX_GITHUB_API
    are the same test hooks the installer honours (the Windows E2E job serves releases from a local fake GitHub)."""
    if repo and (Path(repo).exists() or repo.startswith((".", "/", "~")) or "\\" in repo):
        return LocalGitSource(Path(repo).expanduser())
    return GitHubSource(repo or os.environ.get("SCALEFOX_GITHUB_REPO") or REPO,
                        api=os.environ.get("SCALEFOX_GITHUB_API") or GITHUB_API)


# -------------------------------------------------------------------------------------- commands / procs
def _clean_env(extra: Optional[Dict[str, str]] = None) -> Dict[str, str]:
    env = dict(os.environ)
    for key in ("VIRTUAL_ENV", "PYTHONHOME", "PYTHONPATH", "__PYVENV_LAUNCHER__"):
        env.pop(key, None)
    env.update(extra or {})
    return env


def uv_env(install_root, base: Optional[Dict[str, str]] = None) -> Dict[str, str]:
    """Environment for a uv command, identical to installer/launcher.py uv_env: `base` (default os.environ) without
    UV_SCRUB_ENV and without ANY inherited UV_* variable, plus UV_ENV_NAMES pointing into the install root."""
    env = {k: v for k, v in (os.environ if base is None else base).items()
           if k not in UV_SCRUB_ENV and not k.upper().startswith("UV_")}
    root = Path(install_root)
    env.update(dict(zip(UV_ENV_NAMES, (str(root / "python"), str(root / "cache" / "uv"), "1", "1", "1"))))
    return env


# 27 Dec 2026 (Windows audit P1-1): the in-app updater runs DETACHED (no console), so every console child (uv, git,
# the self-test `python -m unittest` and server, schtasks, netstat, taskkill) would open its own visible console
# window - and closing one aborted the update. CREATE_NO_WINDOW gives them a hidden console instead.
CREATE_NO_WINDOW = 0x08000000


def no_window_flags(flags: int = 0) -> int:
    return flags | CREATE_NO_WINDOW if os.name == "nt" else flags


def _no_window_kw() -> Dict[str, int]:
    return {"creationflags": CREATE_NO_WINDOW} if os.name == "nt" else {}


def run_cmd(cmd: List[str], timeout: int = 600, cwd=None, env=None) -> subprocess.CompletedProcess:
    return subprocess.run([str(c) for c in cmd], capture_output=True, text=True, encoding="utf-8",
                          errors="replace", timeout=timeout, cwd=str(cwd) if cwd else None, env=env,
                          **_no_window_kw())


_DEFAULT_RUN_CMD = run_cmd


def _tail(text: str, lines: int = 12) -> str:
    return "\n".join((text or "").strip().splitlines()[-lines:])


def _check_run(step: str, what: str, cmd: List[str], timeout: int, cwd=None, env=None) -> str:
    try:
        out = run_cmd(cmd, timeout=timeout, cwd=cwd, env=env)
    except subprocess.TimeoutExpired:
        raise UpdateError(step, f"{what} did not finish within {timeout} s")
    except OSError as exc:
        raise UpdateError(step, f"{what} could not start: {exc}")
    if out.returncode != 0:
        raise UpdateError(step, f"{what} failed (exit {out.returncode}): {_tail(out.stderr or out.stdout)}")
    return out.stdout


def _popen_group(cmd, **kw) -> subprocess.Popen:
    if os.name == "nt":
        kw["creationflags"] = no_window_flags(kw.get("creationflags", 0) | subprocess.CREATE_NEW_PROCESS_GROUP)
    else:
        kw["start_new_session"] = True
    return subprocess.Popen([str(c) for c in cmd], **kw)


def kill_tree(proc: subprocess.Popen, timeout: float = 8) -> None:
    if proc.poll() is not None:
        return
    if os.name == "nt":
        subprocess.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"], capture_output=True, **_no_window_kw())
        with contextlib.suppress(subprocess.TimeoutExpired):
            proc.wait(timeout)
        return
    with contextlib.suppress(ProcessLookupError):
        os.killpg(proc.pid, signal.SIGTERM)
    try:
        proc.wait(timeout)
    except subprocess.TimeoutExpired:
        with contextlib.suppress(ProcessLookupError):
            os.killpg(proc.pid, signal.SIGKILL)
        proc.wait(5)


# ------------------------------------------------------------------------------------------- local HTTP
_LOCAL_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))  # never send localhost to a proxy


def local_get(port: int, path: str, headers=None, timeout: float = 5) -> Tuple[int, bytes]:
    req = urllib.request.Request(f"http://127.0.0.1:{port}{path}", headers=headers or {})
    try:
        with _LOCAL_OPENER.open(req, timeout=timeout) as resp:
            return resp.status, resp.read()
    except urllib.error.HTTPError as exc:
        try:
            body = exc.read()
        except Exception:  # noqa: BLE001 - no body (fp=None)
            body = b""
        _close_http_error(exc)
        return exc.code, body


def port_open(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(1)
        return s.connect_ex(("127.0.0.1", port)) == 0


def free_port(start: int, span: int = 300) -> int:
    for port in range(start, start + span):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            try:
                s.bind(("127.0.0.1", port))
            except OSError:
                continue
            return port
    raise UpdateError("selftest", f"no free port between {start} and {start + span}")


def _port_forbidden(port: int) -> bool:
    return any(lo <= port <= hi for lo, hi in SELFTEST_FORBIDDEN_PORTS)


def selftest_port_candidates(live_port: int, tries: int = SELFTEST_PORT_TRIES) -> List[int]:
    """Ports the self-test may use, in order (see SELFTEST_PORT_OFFSET). Pure function, tested."""
    out: List[int] = []
    for start, step, stop in ((live_port + SELFTEST_PORT_OFFSET, 1, 65536),
                              (live_port - SELFTEST_PORT_OFFSET, -1, 1023)):
        for port in range(start, stop, step):
            if len(out) >= tries:
                return out
            if port != live_port and 1024 <= port <= 65535 and not _port_forbidden(port) and port not in out:
                out.append(port)
    return out


def selftest_port_override(live_port: int, raw: Optional[str]) -> Tuple[Optional[int], str]:
    """(port, "") when SCALEFOX_SELFTEST_PORT holds an allowed port, else (None, why it is ignored; "" = not set).
    Pure function (no bind test), tested."""
    if raw is None or not str(raw).strip():
        return None, ""
    text = str(raw).strip()
    if not text.isdigit():
        return None, f"{SELFTEST_PORT_ENV}={text!r} ignored: not a port number"
    port = int(text)
    if not 1024 <= port <= 65535:
        return None, f"{SELFTEST_PORT_ENV}={port} ignored: must be 1024-65535"
    if port == live_port:
        return None, f"{SELFTEST_PORT_ENV}={port} ignored: that is the live app's port"
    if _port_forbidden(port):
        return None, (f"{SELFTEST_PORT_ENV}={port} ignored: 9400-9899 and 12001-14600 are kept for the store "
                      "windows' Chrome")
    return port, ""


def _port_free(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        try:
            s.bind(("127.0.0.1", port))
        except OSError:
            return False
        return True


def selftest_port(live_port: int, tries: int = SELFTEST_PORT_TRIES,
                  log: Optional[Callable[..., None]] = None) -> int:
    """SCALEFOX_SELFTEST_PORT if allowed and free, else the first candidate nothing listens on (bind test on
    127.0.0.1)."""
    port, why = selftest_port_override(live_port, os.environ.get(SELFTEST_PORT_ENV))
    if port is not None and not _port_free(port):
        port, why = None, f"{SELFTEST_PORT_ENV}={port} ignored: the port is in use"
    if why and log is not None:
        log(why + "; using the usual self-test port rule", "WARN")
    if port is not None:
        return port
    for port in selftest_port_candidates(live_port, tries):
        if _port_free(port):
            return port
    raise UpdateError("selftest", f"no free port for the self-test near {live_port + SELFTEST_PORT_OFFSET}")


def wait_health(port: int, timeout: float, expect_version: Optional[str] = None,
                proc: Optional[subprocess.Popen] = None, interval: float = 0.4) -> Tuple[bool, str]:
    """(True, version) once GET /health is 200 (and, if the app reports a version, it is the expected one)."""
    deadline, last = time.time() + timeout, "no answer yet"
    while time.time() < deadline:
        if proc is not None and proc.poll() is not None:
            return False, f"the app exited with code {proc.returncode} before /health answered"
        try:
            code, body = local_get(port, "/health", timeout=3)
            if code == 200:
                try:
                    version = (json.loads(body.decode("utf-8") or "{}") or {}).get("version") or ""
                except (ValueError, AttributeError):
                    version = ""
                if expect_version and version and version != expect_version:
                    last = f"/health is answered by version {version}, expected {expect_version}"
                else:
                    return True, version
            else:
                last = f"/health returned HTTP {code}"
        except (urllib.error.URLError, OSError) as exc:
            last = f"/health not reachable ({getattr(exc, 'reason', exc)})"
        time.sleep(interval)
    return False, f"no healthy answer on port {port} within {int(timeout)} s (last: {last})"


def wait_port_free(port: int, timeout: float) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        if not port_open(port):
            return True
        time.sleep(0.3)
    return not port_open(port)


# ---------------------------------------------------------------------------------- installer (uv venvs)
def find_uv(layout: Layout) -> Optional[str]:
    exe = "uv.exe" if layout.windows else "uv"
    for cand in (os.environ.get("SCALEFOX_UV"), layout.home / "bin" / exe, layout.home / exe):
        if cand and Path(cand).is_file():
            return str(cand)
    return shutil.which("uv")


class UvInstaller:
    """New venv-<tag> on the install root's uv-managed Python, then `uv pip install -r requirements.lock` into it.

    Every uv call gets exactly the installer's environment (uv_env: UV_PYTHON_INSTALL_DIR=<install>/python,
    UV_CACHE_DIR=<install>/cache/uv, UV_MANAGED_PYTHON=1, UV_NO_CONFIG=1, inherited UV_* dropped), so nothing is
    downloaded or cached outside the install root and no system/Homebrew Python or user uv.toml is used. The Python
    is found with `uv python find --managed-python 3.12` (installed into <install>/python first if it is missing,
    like the installer does) and must resolve inside the install root, else the update stops.
    `interpreter` / `extra_env` are test hooks only (the real updater never sets them)."""

    def __init__(self, uv: Optional[str] = None, python: str = UV_PYTHON, extra_env: Optional[dict] = None,
                 interpreter: Optional[str] = None):
        self.uv, self.python, self.extra_env, self.interpreter = uv, python, extra_env or {}, interpreter

    def env(self, layout: Layout) -> Dict[str, str]:
        env = uv_env(layout.home)
        env.update(self.extra_env)
        return env

    def _find_python(self, uv: str, env: Dict[str, str]) -> Optional[str]:
        try:
            out = run_cmd([uv, "python", "find", "--managed-python", self.python], timeout=120, env=env)
        except (OSError, subprocess.TimeoutExpired):
            return None
        lines = (out.stdout or "").strip().splitlines()
        return lines[-1].strip() if out.returncode == 0 and lines else None

    def managed_python(self, uv: str, layout: Layout, env: Dict[str, str], log: Callable) -> str:
        """Path of the install root's managed Python (installing it there if needed). Refuses any other Python."""
        python = self._find_python(uv, env)
        if not python:
            log(f"Python {self.python} is not in {layout.home / 'python'}; installing it there")
            cmd = [uv, "python", "install", self.python, "--no-bin"] + (["--no-registry"] if layout.windows else [])
            _check_run("install", f"uv python install {self.python}", cmd, 1800, env=env)
            python = self._find_python(uv, env)
        if not python or not Path(python).exists():
            raise UpdateError("install", f"Python {self.python} was not found in {layout.home / 'python'}")
        if not _inside(os.path.realpath(python), os.path.realpath(str(layout.home))):
            raise UpdateError("install", f"uv offered Python {python}, which is outside the install folder "
                                         f"{layout.home}; refusing to build the new version on it")
        return python

    def install(self, venv_dir: Path, lock_file: Path, python_path: Path, layout: Layout, log: Callable) -> None:
        uv = self.uv or find_uv(layout)
        if not uv:
            raise UpdateError("install", "uv was not found (looked in the install folder and on PATH)")
        if not _inside(uv, layout.home):
            log(f"using uv from {uv} (not the install folder's bin/uv); Python and cache still stay in "
                f"{layout.home}", "WARN")
        env = self.env(layout)
        python = self.interpreter or self.managed_python(uv, layout, env, log)
        log(f"uv venv --python {python} {venv_dir}")
        self._create_venv(uv, python, venv_dir, python_path, layout, env, log)
        log(f"uv pip install -r {lock_file.name}")
        _check_run("install", "uv pip install", [uv, "pip", "install", "--python", str(python_path),
                                                 "-r", str(lock_file)], 1800, env=env)

    @staticmethod
    def _create_venv(uv: str, python: str, venv_dir: Path, python_path: Path, layout: Layout,
                     env: Dict[str, str], log: Callable) -> None:
        if not layout.windows:
            _check_run("install", "uv venv", [uv, "venv", "--python", python, str(venv_dir)], 900, env=env)
            return
        try:
            _check_run("install", "uv venv", [uv, "venv", "--python", python, str(venv_dir)], 900, env=env)
            _check_run("install", "venv probe", [str(python_path), "-c", "import sys"], 30, env=_clean_env())
        except UpdateError as exc:
            # Windows Smart App Control can block uv's venv trampoline (os error 4551); stdlib venv works.
            log(f"uv venv interpreter blocked or failed ({exc.reason}); falling back to python -m venv", "WARN")
            shutil.rmtree(venv_dir, ignore_errors=True)
            _check_run("install", "python -m venv", [python, "-m", "venv", "--without-pip", str(venv_dir)],
                       900, env=_clean_env())
            _check_run("install", "venv probe", [str(python_path), "-c", "import sys"], 30, env=_clean_env())



def _smart_app_control_on() -> bool:
    """Same as installer/launcher.py smart_app_control_on (update.py runs on its own, standard library only)."""
    if os.name != "nt":
        return False
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SYSTEM\CurrentControlSet\Control\CI\Policy") as key:
            value, _kind = winreg.QueryValueEx(key, "VerifiedAndReputablePolicyState")
        return int(value) == 1
    except (OSError, ValueError, TypeError):
        return False


def _venv_base_pythonw(venv_dir) -> Optional[Path]:
    """Same as installer/launcher.py venv_base_pythonw: the base pythonw.exe named by pyvenv.cfg 'home', or None."""
    try:
        for line in (Path(str(venv_dir)) / "pyvenv.cfg").read_text(encoding="utf-8", errors="replace").splitlines():
            name, sep, value = line.partition("=")
            if sep and name.strip().lower() == "home" and value.strip():
                cand = Path(value.strip()) / "pythonw.exe"
                return cand if cand.is_file() else None
    except OSError:
        return None
    return None

# --------------------------------------------------------------------------------- launcher restarting
class LaunchAgentRestarter:
    """macOS: the launcher runs as LaunchAgent in.scalefox.user (KeepAlive {SuccessfulExit: false}).
    stop  = `launchctl bootout`: launchd sends the LAUNCHER SIGTERM; the launcher's handler (request_stop ->
            stop_child) stops the app. launchd's process-group kill alone would NOT stop the app - the launcher starts
            it in its own session (start_new_session) so a dying launcher never takes Chrome windows with it.
    start = `launchctl bootstrap`, else `launchctl kickstart -k` (already loaded). If BOTH fail (launchd refuses,
            broken plist, sandboxed session) and the install layout is known, the launcher is started directly like
            DirectLauncherRestarter, so an update / rollback does not end with the app down ("ROLLBACK INCOMPLETE");
            the next login starts the LaunchAgent again (its instance lock makes it wait for this launcher)."""

    def __init__(self, label: str = LAUNCH_AGENT_LABEL, plist: Optional[Path] = None, runner=run_cmd,
                 layout: Optional["Layout"] = None, popen=subprocess.Popen, log: Callable = lambda *_a, **_k: None):
        self.label, self.runner, self.layout, self.popen, self.log = label, runner, layout, popen, log
        self.plist = plist or launch_agent_plist(label)

    def describe(self) -> str:
        return f"LaunchAgent {self.label}"

    def _domain(self) -> str:
        return f"gui/{os.getuid()}"

    def stop(self, port: int) -> None:
        self.runner(["launchctl", "bootout", f"{self._domain()}/{self.label}"], timeout=60)

    def start(self) -> None:
        out = self.runner(["launchctl", "bootstrap", self._domain(), str(self.plist)], timeout=60)
        if out.returncode == 0:
            return
        out = self.runner(["launchctl", "kickstart", "-k", f"{self._domain()}/{self.label}"], timeout=60)  # loaded
        if out.returncode == 0:
            return
        reason = f"launchctl could not start {self.label}: {_tail(out.stderr)}"
        if self.layout is None:
            raise UpdateError("restart", reason)
        self.log(f"{reason}; starting launcher.py directly instead", "WARNING")
        DirectLauncherRestarter(self.layout, runner=self.runner, popen=self.popen, log=self.log).start()


# ------------------------------------------------------------------ Windows: make sure the old app is really gone
# `schtasks /End` kills ONLY the launcher: its app child (and that app's Chrome windows) survive - proven on a real
# windows-latest runner (task_end_probe.py, release run 27 Dec). A surviving old app keeps the port and its files, so
# the new (or rolled-back) version cannot start. These helpers stop exactly that app: the PID in <data>/run/app.pid
# when its command line is a python/app.py (same check as launcher.is_app_cmdline), else a process LISTENING on the
# port whose full command line runs app.py from THIS install root. Never /T (Chrome checkout windows survive), never
# a foreign program. All commands go through `runner` (tests use fakes).
def _is_app_cmdline(cmd: str, home=None, windows: Optional[bool] = None) -> bool:
    """= installer/launcher.py is_app_cmdline: a python running app.py and, when `home` is known, a path inside this
    install root (Windows: case-insensitive, / and \\ alike; POSIX: exact). A recycled PID naming another program
    is never ours."""
    if not cmd:
        return False
    win = (os.name == "nt") if windows is None else windows
    text = cmd.lower().replace("\\", "/") if win else cmd
    if "app.py" not in text or "python" not in text.lower():
        return False
    if home:
        root = str(home)
        root = root.lower().replace("\\", "/").rstrip("/") if win else root.rstrip("/")
        return (root + "/") in text
    return True


def _is_our_app_cmdline(cmd: str, home, windows: Optional[bool] = None) -> bool:
    """= installer/launcher.py is_our_app_cmdline (port-listener check: the install root is required)."""
    return bool(home) and _is_app_cmdline(cmd, home, windows)


def _win_pid_alive(pid: int, runner) -> bool:
    try:
        out = runner(["tasklist", "/FI", f"PID eq {int(pid)}", "/FO", "CSV", "/NH"], timeout=30)
    except (OSError, subprocess.SubprocessError):
        return False
    return f'"{int(pid)}"' in (out.stdout or "")


def _win_cmdline(pid: int, runner) -> str:
    """Full command line via CIM ('' when unknown: then nothing is killed on the port-listener path)."""
    try:
        out = runner(["powershell", "-NoProfile", "-NonInteractive", "-Command",
                      "[Console]::OutputEncoding = [System.Text.Encoding]::UTF8; "  # non-English install folders
                      f"(Get-CimInstance Win32_Process -Filter 'ProcessId={int(pid)}').CommandLine"], timeout=60)
    except (OSError, subprocess.SubprocessError):
        return ""
    return (out.stdout or "").strip() if out.returncode == 0 else ""


def _win_listeners(port: int, runner) -> List[int]:
    try:
        out = runner(["netstat", "-ano", "-p", "TCP"], timeout=30)
    except (OSError, subprocess.SubprocessError):
        return []
    pids: List[int] = []
    for line in (out.stdout or "").splitlines():
        parts = line.split()
        if len(parts) >= 5 and parts[1].rsplit(":", 1)[-1] == str(port) and parts[3].upper() == "LISTENING":
            with contextlib.suppress(ValueError):
                pid = int(parts[4])
                if pid > 0 and pid not in pids:
                    pids.append(pid)
    return pids


def _read_pid(path: Path) -> int:
    try:
        return int(path.read_text(encoding="utf-8").strip() or "0")
    except (OSError, ValueError):
        return 0


def _win_stop_pid(pid: int, runner, grace: float = 3.0) -> bool:
    """Graceful first (`taskkill /PID` without /F: a close request), bounded wait, then `taskkill /PID /F`; never /T
    (the app's Chrome checkout windows survive). True when the process is gone."""
    runner(["taskkill", "/PID", str(pid)], timeout=30)
    deadline = time.time() + grace
    while time.time() < deadline:
        if not _win_pid_alive(pid, runner):
            return True
        time.sleep(0.3)
    runner(["taskkill", "/PID", str(pid), "/F"], timeout=30)
    deadline = time.time() + 10
    while time.time() < deadline:
        if not _win_pid_alive(pid, runner):
            return True
        time.sleep(0.3)
    return not _win_pid_alive(pid, runner)


def stop_leftover_app(port: int, runner=run_cmd, home=None, data=None, free_wait: float = 10,
                      log: Callable = lambda *_a, **_k: None) -> bool:
    """Windows: after the launcher is gone, stop the app it left behind and wait until `port` is free.
    True = port free. A process on the port that is not this install's app is left alone (-> False)."""
    killed = False
    if data is not None:
        app_pid = _read_pid(Path(data) / "run" / "app.pid")
        if app_pid and _win_pid_alive(app_pid, runner):
            cmd = _win_cmdline(app_pid, runner)
            if _is_app_cmdline(cmd, home, windows=True):
                log(f"stopping the old app (pid {app_pid} from app.pid) that outlived its launcher")
                _win_stop_pid(app_pid, runner)
                killed = True
            else:
                log(f"app.pid {app_pid} belongs to another program now; leaving it alone")
    if wait_port_free(port, free_wait if killed else min(free_wait, 2.0)):
        return True
    for pid in _win_listeners(port, runner):
        if pid == os.getpid():
            continue
        cmd = _win_cmdline(pid, runner)
        ours = (_is_our_app_cmdline(cmd, home, windows=True) if home is not None
                else _is_app_cmdline(cmd, windows=True))
        if ours:
            log(f"stopping the old app still listening on port {port} (pid {pid})")
            _win_stop_pid(pid, runner)
        else:
            log(f"port {port} is held by pid {pid}, which is not this Scalefox app ({(cmd or 'unknown')[:160]}); "
                "leaving it alone", "WARNING")
    return wait_port_free(port, free_wait)


class TaskSchedulerRestarter:
    """Windows: the launcher is the scheduled task "Scalefox".
    stop  = `launcher.py --stop` (the launcher stops its app; same verified PID checks as the installer), then
            `schtasks /End` (ends a launcher that did not stop and puts the task back to Ready, so /Run is not
            ignored by MultipleInstancesPolicy IgnoreNew), then stop_leftover_app: /End kills ONLY the launcher,
            so an app
            that survived is stopped by its verified PID and the port must be free.
    start = stop_leftover_app again (nothing of the old version may hold the port), then `schtasks /Run`.
    The live app is killed WITHOUT /T: /T would also close every Chrome window it opened (mailbox, store search,
    open store windows). kill_tree (with /T) is only for the throwaway self-test app."""

    STOP_TIMEOUT = 90

    def __init__(self, task: str = WINDOWS_TASK, runner=run_cmd, free_wait: float = 10,
                 layout: Optional["Layout"] = None, log: Callable = lambda *_a, **_k: None):
        self.task, self.runner, self.free_wait, self.layout, self.log = task, runner, free_wait, layout, log

    def describe(self) -> str:
        return f"scheduled task {self.task}"

    def _launcher_stop(self) -> None:
        lay = self.layout
        if lay is None:
            return
        python, launcher = lay.home / "launcher-venv" / "Scripts" / "python.exe", lay.home / "launcher.py"
        if not (python.is_file() and launcher.is_file()):
            return
        env = _clean_env({"SCALEFOX_HOME": str(lay.home), "SCALEFOX_DATA_DIR": str(lay.data),
                          "SCALEFOX_PORT": str(lay.port)})
        try:
            self.runner([str(python), str(launcher), "--stop"], timeout=self.STOP_TIMEOUT, cwd=str(lay.home),
                        env=env)
        except (OSError, subprocess.SubprocessError) as exc:
            self.log(f"launcher.py --stop did not finish ({exc}); ending the task instead", "WARNING")

    def _leftovers(self, port: int) -> bool:
        lay = self.layout
        return stop_leftover_app(port, self.runner, home=lay.home if lay else None, data=lay.data if lay else None,
                                 free_wait=self.free_wait, log=self.log)

    def stop(self, port: int) -> None:
        self._launcher_stop()
        self.runner(["schtasks", "/End", "/TN", self.task], timeout=60)
        if not self._leftovers(port):
            raise UpdateError("restart", f"port {port} is still in use after stopping Scalefox: another program "
                                         "holds it, or the old app could not be stopped (details in update.log)")

    def start(self) -> None:
        if self.layout is not None and not self._leftovers(self.layout.port):
            raise UpdateError("restart", f"port {self.layout.port} is still in use by another program; "
                                         "Scalefox cannot start there")
        out = self.runner(["schtasks", "/Run", "/TN", self.task], timeout=60)
        if out.returncode != 0:
            raise UpdateError("restart", f"schtasks could not start {self.task}: {_tail(out.stderr or out.stdout)}")


class DirectLauncherRestarter:
    """No autostart entry (installed with --no-autostart, or start-at-login could not be registered): the launcher
    was started directly, so it is restarted directly. stop = `<launcher-venv python> <install>/launcher.py --stop`
    (the launcher stops its app; exit 1 = something is still running -> the update stops before switching);
    start = the same python (pythonw on Windows) running launcher.py detached in its own session / process group,
    so it outlives the updater. Health check, recovery and rollback are the Updater's, same as with autostart."""

    STOP_TIMEOUT = 90  # launcher --stop waits up to 30 s for the launcher, then 5 s + 15 s grace for the app

    def __init__(self, layout: Layout, runner=run_cmd, popen=subprocess.Popen,
                 log: Callable = lambda *_a, **_k: None):
        self.layout, self.runner, self.popen, self.log = layout, runner, popen, log
        self._started: List = []  # launchers we started: kept so they are reaped (poll) once stopped, not zombies

    def describe(self) -> str:
        return "direct launcher start (no autostart installed)"

    @property
    def launcher_py(self) -> Path:
        return self.layout.home / "launcher.py"

    def python(self, windowed: bool = False) -> Path:
        venv = self.layout.home / "launcher-venv"
        if self.layout.windows:
            return venv / "Scripts" / ("pythonw.exe" if windowed else "python.exe")
        return venv / "bin" / "python"

    def env(self) -> Dict[str, str]:
        lay = self.layout
        env = _clean_env({"SCALEFOX_HOME": str(lay.home), "SCALEFOX_DATA_DIR": str(lay.data),
                          "SCALEFOX_PORT": str(lay.port)})
        env.pop("SCALEFOX_SERVICE", None)  # inherited from a systemd-started app: this launcher is NOT systemd's
        return env

    def _check_files(self, python: Path) -> None:
        for path in (python, self.launcher_py):
            if not path.is_file():
                raise UpdateError("restart", f"cannot restart Scalefox without autostart: {path} is missing "
                                             "(run the installer again to repair)")

    def stop(self, port: int) -> None:
        python = self.python()
        self._check_files(python)
        cmd = [str(python), str(self.launcher_py), "--stop"]
        try:
            out = self.runner(cmd, timeout=self.STOP_TIMEOUT, cwd=str(self.layout.home), env=self.env())
        except subprocess.TimeoutExpired:
            raise UpdateError("restart", f"launcher.py --stop did not finish within {self.STOP_TIMEOUT} s")
        except OSError as exc:
            raise UpdateError("restart", f"launcher.py --stop could not start: {exc}")
        for proc in self._started:
            with contextlib.suppress(Exception):
                proc.poll()
        self._started = [p for p in self._started if getattr(p, "returncode", 0) is None]
        if out.returncode != 0:
            raise UpdateError("restart", "launcher.py --stop reports that Scalefox is still running: "
                                         f"{_tail(out.stdout or out.stderr, 3)}")
        if self.layout.windows and not stop_leftover_app(port, self.runner, home=self.layout.home,
                                                         data=self.layout.data, log=self.log):
            # an app whose launcher was killed (not stopped) may still hold the port; a foreign one is never killed
            raise UpdateError("restart", f"port {port} is still in use after stopping Scalefox: another program "
                                         "holds it, or the old app could not be stopped (details in update.log)")

    def _launcher_python_for_start(self) -> Path:
        python = self.python(windowed=True)
        if self.layout.windows and self.runner is _DEFAULT_RUN_CMD:
            fallback = self.python(windowed=False)
            if _smart_app_control_on():  # 28 Dec 2026: never try pythonw.exe there (it showed a blocking error box)
                self.log(f"Windows Smart App Control is on: the launcher runs with {fallback.name}")
                return fallback
            for probe in [p for p in (_venv_base_pythonw(python.parent.parent), python) if p is not None]:
                try:
                    out = run_cmd([str(probe), "-c", "import sys"], timeout=30, env=self.env())
                    ok = out.returncode == 0
                except (OSError, subprocess.SubprocessError):
                    ok = False
                if not ok:
                    self.log(f"launcher pythonw.exe blocked or failed; falling back to {fallback.name}", "WARN")
                    return fallback
        return python

    def start(self) -> None:
        python = self._launcher_python_for_start()
        self._check_files(python)
        kw = {"cwd": str(self.layout.home), "env": self.env(), "stdin": subprocess.DEVNULL,
              "stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL, "close_fds": True}
        if self.layout.windows:
            kw["creationflags"] = 0x00000008 | 0x00000200  # DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP
        else:
            kw["start_new_session"] = True
        try:
            proc = self.popen([str(python), str(self.launcher_py)], **kw)
        except OSError as exc:
            raise UpdateError("restart", f"could not start launcher.py: {exc}")
        if proc is not None:
            self._started.append(proc)


def systemd_unit_path(unit: str = SYSTEMD_UNIT) -> Path:
    """Where the installer writes the systemd user unit (it honours SCALEFOX_SYSTEMD_USER_DIR the same way)."""
    base = os.environ.get("SCALEFOX_SYSTEMD_USER_DIR")
    if base:
        return Path(base) / unit
    cfg = os.environ.get("XDG_CONFIG_HOME") or ""
    if not (cfg and os.path.isabs(cfg)):
        cfg = str(Path(os.environ.get("HOME") or os.path.expanduser("~")) / ".config")
    return Path(cfg) / "systemd" / "user" / unit


def systemctl_env() -> Dict[str, str]:
    """systemctl --user finds the user manager through XDG_RUNTIME_DIR; a process started outside the login session
    may miss it, so the standard /run/user/<uid> is filled in when it exists."""
    env = _clean_env()
    if not env.get("XDG_RUNTIME_DIR") and hasattr(os, "getuid"):
        run = f"/run/user/{os.getuid()}"
        if os.path.isdir(run):
            env["XDG_RUNTIME_DIR"] = run
    return env


class SystemdRestarter:
    """Linux: the launcher runs as the systemd --user unit scalefox.service (Restart=on-failure, KillMode=process).
    stop  = `systemctl --user stop`: systemd sends the LAUNCHER SIGTERM (KillMode=process: only the launcher; its
            handler stops the app; the app's Chrome windows and this updater - which the in-app button starts inside
            the unit's cgroup - survive), then `launcher.py --stop` (DirectLauncherRestarter.stop): stops a launcher
            that runs outside systemd and verifies by PID that nothing of the old version is left (exit 1 -> error).
    start = `systemctl --user reset-failed` + `start`. If systemctl cannot start it and the install layout is known,
            launcher.py is started directly like DirectLauncherRestarter (no "ROLLBACK INCOMPLETE"); the next login
            starts the unit again (its instance lock makes it wait for this launcher).
    Health check, recovery and rollback are the Updater's, as with every restarter."""

    TIMEOUT = 90  # the unit's TimeoutStopSec is 60 s

    def __init__(self, unit: str = SYSTEMD_UNIT, runner=run_cmd, layout: Optional["Layout"] = None,
                 popen=subprocess.Popen, log: Callable = lambda *_a, **_k: None):
        self.unit, self.runner, self.layout, self.popen, self.log = unit, runner, layout, popen, log

    def describe(self) -> str:
        return f"systemd user unit {self.unit}"

    def _systemctl(self, verb: str) -> subprocess.CompletedProcess:
        cmd = ["systemctl", "--user", verb, self.unit]
        try:
            return self.runner(cmd, timeout=self.TIMEOUT, env=systemctl_env())
        except (OSError, subprocess.SubprocessError) as exc:
            return subprocess.CompletedProcess(cmd, 127, "", str(exc))

    def _direct(self) -> "DirectLauncherRestarter":
        return DirectLauncherRestarter(self.layout, runner=self.runner, popen=self.popen, log=self.log)

    def stop(self, port: int) -> None:
        out = self._systemctl("stop")
        if out.returncode != 0:
            self.log(f"systemctl --user stop {self.unit} failed: {_tail(out.stderr or out.stdout, 3)}; "
                     "stopping the launcher directly", "WARNING")
        if self.layout is not None:
            self._direct().stop(port)
        elif out.returncode != 0:
            raise UpdateError("restart", f"systemctl could not stop {self.unit}: {_tail(out.stderr or out.stdout)}")

    def start(self) -> None:
        self._systemctl("reset-failed")  # a unit that hit its start limit refuses `start` until reset
        out = self._systemctl("start")
        if out.returncode == 0:
            return
        reason = f"systemctl could not start {self.unit}: {_tail(out.stderr or out.stdout)}"
        if self.layout is None:
            raise UpdateError("restart", reason)
        self.log(f"{reason}; starting launcher.py directly instead", "WARNING")
        self._direct().start()


def host_system() -> str:
    return platform.system()  # "Darwin", "Windows", "Linux"


def launch_agent_plist(label: str = LAUNCH_AGENT_LABEL) -> Path:
    """Where the installer writes the LaunchAgent (it honours SCALEFOX_LAUNCHAGENTS_DIR the same way)."""
    base = os.environ.get("SCALEFOX_LAUNCHAGENTS_DIR")
    if base:
        return Path(base) / f"{label}.plist"
    return Path(os.environ.get("HOME") or os.path.expanduser("~")) / "Library" / "LaunchAgents" / f"{label}.plist"


def autostart_installed(layout: Layout, runner=run_cmd, system: Optional[str] = None) -> bool:
    """Is the launcher managed by autostart? macOS: the LaunchAgent plist exists AND launchd has it loaded
    (`launchctl print`, read-only). Windows: install-state.json does not say autostart is off AND
    `schtasks /Query` finds the task. Linux: install-state.json says "systemd" (or says nothing), the unit file
    exists AND `systemctl --user is-enabled` succeeds (read-only); an XDG autostart entry starts the launcher
    directly, so it is restarted directly. Any error answering means "no" (then the launcher is restarted directly)."""
    system = "Windows" if layout.windows else (system or host_system())
    try:
        state = _read_json(layout.home / "install-state.json", {}) or {}
        if layout.windows:
            if isinstance(state, dict) and "autostart" in state and not state["autostart"]:
                return False
            return runner(["schtasks", "/Query", "/TN", WINDOWS_TASK], timeout=60).returncode == 0
        if system == "Linux":
            if isinstance(state, dict) and "autostart" in state and state["autostart"] != "systemd":
                return False
            if not systemd_unit_path().is_file():
                return False
            return runner(["systemctl", "--user", "is-enabled", SYSTEMD_UNIT], timeout=60,
                          env=systemctl_env()).returncode == 0
        if not launch_agent_plist().is_file():
            return False
        return runner(["launchctl", "print", f"gui/{os.getuid()}/{LAUNCH_AGENT_LABEL}"], timeout=60).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def default_restarter(layout: Layout, runner=run_cmd, log: Callable = lambda *_a, **_k: None,
                      system: Optional[str] = None):
    """Autostart entry if there is one, else restart launcher.py directly (DirectLauncherRestarter)."""
    system = "Windows" if layout.windows else (system or host_system())
    if not autostart_installed(layout, runner, system=system):
        return DirectLauncherRestarter(layout, runner=runner, log=log)
    if layout.windows:
        return TaskSchedulerRestarter(runner=runner, layout=layout, log=log)
    if system == "Linux":
        return SystemdRestarter(runner=runner, layout=layout, log=log)
    return LaunchAgentRestarter(runner=runner, layout=layout, log=log)


# ------------------------------------------------------------------------------------------ data backup
def _sha256(path: Path) -> Tuple[int, str]:
    h, size = hashlib.sha256(), 0
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
            size += len(chunk)
    return size, h.hexdigest()


def _data_files(layout: Layout) -> Tuple[List[str], List[str]]:
    """(files, skipped) relative POSIX paths in the data root, excluding BACKUP_EXCLUDE top-level folders
    (chrome-profiles/, backups/, logs/, run/) and BACKUP_EXCLUDE_FILES (*.tmp) at any depth."""
    files, skipped = [], []
    root = layout.data
    if not root.is_dir():
        return files, skipped
    for dirpath, dirnames, filenames in os.walk(str(root)):
        rel_dir = Path(dirpath).relative_to(root)
        if rel_dir == Path("."):
            dirnames[:] = [d for d in dirnames if d not in BACKUP_EXCLUDE]
        for d in list(dirnames):
            if os.path.islink(os.path.join(dirpath, d)):
                skipped.append((rel_dir / d).as_posix())
                dirnames.remove(d)
        for name in filenames:
            full = Path(dirpath) / name
            rel = (rel_dir / name).as_posix()
            if any(fnmatch.fnmatch(name.lower(), pat) for pat in BACKUP_EXCLUDE_FILES):
                continue  # half-written temp file: neither backed up nor moved aside on restore
            if full.is_symlink() or not full.is_file():
                skipped.append(rel)
            else:
                files.append(rel)
    return sorted(files), sorted(skipped)


def chrome_profile_list(layout: Layout) -> List[str]:
    root = layout.data / "chrome-profiles"
    out = []
    if root.is_dir():
        for store in sorted(p for p in root.iterdir() if p.is_dir()):
            accounts = sorted(p.name for p in store.iterdir() if p.is_dir())
            out.extend(f"{store.name}/{a}" for a in accounts)
            if not accounts:
                out.append(store.name)
    return out


def _stable_copy(src: Path, dst: Path, attempts: int = 5) -> Tuple[int, str]:
    """Copy until source-before == copy == source-after (the app may be writing while we copy). A file another
    program holds (Windows sharing violation, antivirus scan) is retried, then reported as a backup error."""
    dst.parent.mkdir(parents=True, exist_ok=True)
    last_error: Optional[OSError] = None
    for _ in range(attempts):
        try:
            before = _sha256(src)
            shutil.copy2(str(src), str(dst))
            copied = _sha256(dst)
            if before == copied == _sha256(src):
                return copied
        except OSError as exc:
            last_error = exc
        time.sleep(0.3)
    if last_error is not None:
        raise UpdateError("backup", f"{src.name} could not be read for the backup ({last_error}); "
                                    "try again when the app is idle")
    raise UpdateError("backup", f"{src.name} kept changing while it was being copied; try again when the app is idle")


# 27 Dec 2026 (Windows audit P1-9): the app's database runs in WAL mode. While it is open, recent writes live in
# <db>-wal and Windows locks byte ranges of <db>-shm, so a raw copy of the three files could fail (WinError 33) and
# the copies were not consistent with each other. Such a database is copied with SQLite's online backup API into ONE
# self-contained file; its -wal / -shm are not copied (on restore, the current ones are moved aside with the rest).
SQLITE_SIDECARS = ("-wal", "-shm")
_SQLITE_MAGIC = b"SQLite format 3\x00"


def _is_sqlite(path: Path) -> bool:
    try:
        with open(path, "rb") as fh:
            return fh.read(16) == _SQLITE_MAGIC
    except OSError:
        return False


def live_sqlite_files(root: Path, files: List[str]) -> List[str]:
    """Databases among `files` (relative paths) that have a -wal or -shm next to them, i.e. are or were open."""
    present = set(files)
    return sorted(rel for rel in files if any(rel + s in present for s in SQLITE_SIDECARS) and _is_sqlite(root / rel))


def _sqlite_backup_copy(src: Path, dst: Path) -> Tuple[int, str]:
    dst.parent.mkdir(parents=True, exist_ok=True)
    tmp = dst.with_name(dst.name + ".sqlite-backup")
    for leftover in (tmp, *(tmp.with_name(tmp.name + s) for s in SQLITE_SIDECARS + ("-journal",))):
        with contextlib.suppress(FileNotFoundError):
            leftover.unlink()
    try:
        source = sqlite3.connect(str(src), timeout=15)
        try:
            target = sqlite3.connect(str(tmp))
            try:
                source.backup(target)
                mode = target.execute("PRAGMA journal_mode=DELETE").fetchone()  # one file; the app sets WAL again
                target.commit()
            finally:
                target.close()
        finally:
            source.close()
        if not mode or str(mode[0]).lower() != "delete":
            raise sqlite3.Error(f"the copy stayed in journal mode {mode!r}")
        # some SQLite builds (macOS) leave an empty -shm index behind; a -wal with content would be data
        for side in SQLITE_SIDECARS + ("-journal",):
            extra = tmp.with_name(tmp.name + side)
            if extra.exists():
                if side == "-wal" and extra.stat().st_size:
                    raise sqlite3.Error("the copy still has a non-empty -wal file")
                extra.unlink()
        with contextlib.suppress(OSError):  # the copy is a new file (umask, e.g. 0644): give it the source's mode
            shutil.copymode(str(src), str(tmp))
        os.replace(str(tmp), str(dst))
    except (sqlite3.Error, OSError) as exc:
        with contextlib.suppress(OSError):
            tmp.unlink()
        raise UpdateError("backup", f"{src.name}: database backup failed ({exc}); try again when the app is idle")
    return _sha256(dst)


def _retry_os(fn: Callable, *args, attempts: int = 10, delay: float = 0.2):
    """Windows: a file held for a moment by antivirus / the search indexer gives PermissionError; retry ~2 s."""
    for i in range(attempts):
        try:
            return fn(*args)
        except PermissionError:
            if os.name != "nt" or i == attempts - 1:
                raise
            time.sleep(delay)


def backup_dirs(layout: Layout) -> List[Path]:
    """Updater-made backups (they hold manifest.json marked by us), oldest first."""
    if not layout.backups.is_dir():
        return []
    found = []
    for d in layout.backups.iterdir():
        if d.is_dir() and not d.name.startswith("."):
            man = _read_json(d / "manifest.json", {}) or {}
            if man.get("created_by") == BACKUP_MARK:
                found.append(d)
    return sorted(found, key=lambda p: p.name)


def make_backup(layout: Layout, from_tag: Optional[str], to_tag: Optional[str], log: Callable) -> Path:
    stamp = time.strftime("%Y%m%d-%H%M%S")
    name, n = stamp, 1
    while (layout.backups / name).exists():
        n += 1
        name = f"{stamp}-{n:02d}"  # base < base-02 < ... < base-10: name order stays time order
    final = layout.backups / name
    staging = layout.backups / f".{name}.partial"
    _guard_data_write(layout, staging)
    shutil.rmtree(str(staging), ignore_errors=True)
    (staging / "data").mkdir(parents=True)
    files, skipped = _data_files(layout)
    live_dbs = live_sqlite_files(layout.data, files)
    sidecars = sorted(db + s for db in live_dbs for s in SQLITE_SIDECARS if db + s in set(files))
    entries, total = [], 0
    try:
        for rel in files:
            if rel in sidecars:
                continue  # its database is copied consistently through the backup API (WAL content included)
            copy = _sqlite_backup_copy if rel in live_dbs else _stable_copy
            size, digest = copy(layout.data / rel, staging / "data" / rel)
            entries.append({"path": rel, "size": size, "sha256": digest,
                            "mode": stat.S_IMODE((layout.data / rel).stat().st_mode)})  # restored as it was
            total += size
        manifest = {"created_by": BACKUP_MARK, "created_at": time.strftime("%Y-%m-%d %H:%M:%S"),
                    "from_version": from_tag, "to_version": to_tag, "data_root": str(layout.data),
                    "excluded": list(BACKUP_EXCLUDE) + list(BACKUP_EXCLUDE_FILES), "file_count": len(entries),
                    "total_bytes": total,
                    "files": entries, "skipped": skipped, "chrome_profiles": chrome_profile_list(layout),
                    "sqlite_backup_api": live_dbs, "sqlite_sidecars_not_copied": sidecars}
        _atomic_write(staging / "manifest.json", json.dumps(manifest, indent=1))
        verify_backup(staging)
        os.replace(str(staging), str(final))
    except BaseException:
        shutil.rmtree(str(staging), ignore_errors=True)
        raise
    log(f"backup {final.name}: {len(entries)} files, {total} bytes, {len(manifest['chrome_profiles'])} "
        f"chrome profiles recorded (not copied), {len(skipped)} skipped")
    return final


def verify_backup(backup: Path) -> Tuple[int, int]:
    """Backup must hold exactly the manifest's files with the same sizes and hashes."""
    man = _read_json(backup / "manifest.json")
    if not isinstance(man, dict) or man.get("created_by") != BACKUP_MARK:
        raise UpdateError("backup-verify", f"{backup.name}: manifest.json missing or unreadable")
    expected = {e["path"]: e for e in man.get("files", [])}
    root = backup / "data"
    present = set()
    if root.is_dir():
        for dirpath, _dirs, names in os.walk(str(root)):
            for name in names:
                present.add((Path(dirpath) / name).relative_to(root).as_posix())
    if len(expected) != man.get("file_count") or present != set(expected):
        missing, extra = sorted(set(expected) - present), sorted(present - set(expected))
        raise UpdateError("backup-verify", f"{backup.name}: file list differs (missing {missing[:5]}, extra {extra[:5]})")
    total = 0
    for rel, e in expected.items():
        size, digest = _sha256(root / rel)
        if size != e["size"] or digest != e["sha256"]:
            raise UpdateError("backup-verify", f"{backup.name}: {rel} differs from the manifest")
        total += size
    if total != man.get("total_bytes"):
        raise UpdateError("backup-verify", f"{backup.name}: total size {total} != {man.get('total_bytes')}")
    return len(expected), total


def restore_backup(layout: Layout, backup: Path, log: Callable) -> dict:
    """Put the data root back to the backup. Files the backup does not hold (written by the failed version) are
    MOVED into <backup>/replaced-<time>/, never deleted. chrome-profiles/, logs/, backups/, run/ and *.tmp files
    are not touched."""
    verify_backup(backup)
    man = _read_json(backup / "manifest.json")
    wanted = {e["path"]: e for e in man["files"]}
    quarantine = backup / f"replaced-{time.strftime('%Y%m%d-%H%M%S')}"
    moved, restored = [], []
    current_files, _skipped = _data_files(layout)
    for rel in current_files:
        src = layout.data / rel
        e = wanted.get(rel)
        if e is not None and _sha256(src) == (e["size"], e["sha256"]):
            continue
        dst = quarantine / rel
        _guard_data_write(layout, dst)
        dst.parent.mkdir(parents=True, exist_ok=True)
        _retry_os(shutil.move, str(src), str(dst))
        moved.append(rel)
    for rel, e in wanted.items():
        dst = layout.data / rel
        if dst.is_file() and _sha256(dst) == (e["size"], e["sha256"]):
            continue
        _guard_data_write(layout, dst, restoring=True)
        dst.parent.mkdir(parents=True, exist_ok=True)
        tmp = dst.with_name(f".{dst.name}.restore-{os.getpid()}")
        shutil.copy2(str(backup / "data" / rel), str(tmp))
        if isinstance(e.get("mode"), int) and not layout.windows:  # e.g. a 0600 database stays 0600
            os.chmod(str(tmp), e["mode"])
        _retry_os(os.replace, str(tmp), str(dst))
        restored.append(rel)
    for rel, e in wanted.items():
        if _sha256(layout.data / rel) != (e["size"], e["sha256"]):
            raise UpdateError("restore", f"{rel} could not be restored")
    log(f"restored backup {backup.name}: {len(restored)} files put back, {len(moved)} files moved to {quarantine.name}")
    return {"restored": restored, "moved_aside": moved, "quarantine": str(quarantine) if moved else ""}


def prune_backups(layout: Layout, keep: int, log: Callable) -> List[str]:
    removed = []
    for d in backup_dirs(layout)[:-keep] if keep > 0 else backup_dirs(layout):
        _guard_data_write(layout, d)
        shutil.rmtree(str(d), ignore_errors=True)
        removed.append(d.name)
    if removed:
        log(f"pruned old backups: {', '.join(removed)}")
    return removed


# --------------------------------------------------------------------------------------------- updater
def find_app_dir(release: Path) -> Path:
    for sub in APP_DIR_CANDIDATES:
        cand = release / sub if sub else release
        if (cand / "app.py").is_file():
            return cand
    raise UpdateError("selftest", f"no app.py found in release {release.name}")


def find_lock_file(release: Path) -> Path:
    for base in (release, *(release / s for s in APP_DIR_CANDIDATES if s)):
        if (base / "requirements.lock").is_file():
            return base / "requirements.lock"
    raise UpdateError("install", f"requirements.lock is missing in release {release.name}")


class Updater:
    def __init__(self, layout: Optional[Layout] = None, source=None, installer=None, restarter=None,
                 progress_cb: Optional[ProgressCb] = None, echo: bool = False,
                 live_health_timeout: float = LIVE_HEALTH_TIMEOUT,
                 selftest_health_timeout: float = SELFTEST_HEALTH_TIMEOUT,
                 stop_timeout: float = STOP_TIMEOUT, http_timeout: float = 5,
                 keep_backups: int = KEEP_BACKUPS, keep_releases: int = KEEP_RELEASES):
        self.layout = layout or Layout()
        self.source = source or make_source()
        self.installer = installer or UvInstaller()
        self._restarter = restarter  # resolved on first use: --check/--status never query launchd/schtasks
        self.progress_cb = progress_cb
        self.log = UpdateLog(self.layout, echo=echo)
        self.live_health_timeout = live_health_timeout
        self.selftest_health_timeout = selftest_health_timeout
        self.stop_timeout, self.http_timeout = stop_timeout, http_timeout
        self.keep_backups, self.keep_releases = keep_backups, keep_releases
        self._status: dict = {}

    @property
    def restarter(self):
        if self._restarter is None:
            self._restarter = default_restarter(self.layout, log=self.log)
        return self._restarter

    # ---------------------------------------------------------------- progress / status file
    def _progress(self, step: str, pct: int, message: str) -> None:
        self.log(f"[{step}] {message}")
        self._status.update({"state": "running", "step": step, "percent": pct, "message": message,
                             "updated_at": time.strftime("%Y-%m-%d %H:%M:%S")})
        self._write_status()
        if self.progress_cb:
            try:
                self.progress_cb(step, pct, message)
            except Exception as exc:  # noqa: BLE001 - a UI callback must never break an update
                self.log(f"progress callback raised {exc!r}", "WARN")

    def _write_status(self) -> None:
        with contextlib.suppress(OSError):
            _atomic_write(self.layout.status_file, json.dumps(self._status, indent=1))

    def _finish(self, result: dict) -> dict:
        result["duration_s"] = round(time.time() - getattr(self, "_t0", time.time()), 1)
        state = "ok" if result.get("ok") else ("refused" if result.get("refused") else "failed")
        self._status.update({"state": state, "percent": 100 if result.get("ok") else self._status.get("percent", 0),
                             "message": result.get("message", ""), "result": result,
                             "updated_at": time.strftime("%Y-%m-%d %H:%M:%S")})
        self._write_status()
        self.log(f"RESULT {state}: {result.get('message', '')}", "INFO" if result.get("ok") else "ERROR")
        return result

    # ---------------------------------------------------------------- state
    def _state(self) -> dict:
        return _read_json(self.layout.state_file, {}) or {}

    def _save_state(self, current: Optional[str], previous: Optional[str]) -> None:
        st = self._state()
        st.update({"current": current, "previous": previous, "updated_at": time.strftime("%Y-%m-%d %H:%M:%S")})
        _atomic_write(self.layout.state_file, json.dumps(st, indent=1))
        if current:
            _atomic_write(self.layout.version_file, current + "\n")

    def running_version(self) -> Optional[str]:
        tag = self.layout.current_tag()
        if tag:
            return tag
        with contextlib.suppress(OSError):
            return self.layout.version_file.read_text(encoding="utf-8").strip() or None
        return None

    # ---------------------------------------------------------------- check
    def check(self, allow_prerelease: bool = False) -> dict:
        current = self.running_version()
        latest = self.source.latest(allow_prerelease)
        result = {"current": current, "latest": latest, "update_available": bool(latest and is_newer(latest, current)),
                  "source": self.source.describe(), "checked_at": time.strftime("%Y-%m-%d %H:%M:%S")}
        self.log(f"check: running {current}, latest {latest}, update available: {result['update_available']}")
        return result

    # ---------------------------------------------------------------- busy check
    def busy_reasons(self) -> List[str]:
        """Reasons the app is busy ([] = idle or not running). Raises Refused if busy state cannot be confirmed."""
        port = self.layout.port
        try:
            local_get(port, "/health", timeout=self.http_timeout)
        except (urllib.error.URLError, OSError) as exc:
            if not port_open(port):
                self.log(f"busy check: nothing answers on port {port}; no run can be active")
                return []
            raise Refused("busy", f"the app on port {port} does not answer ({getattr(exc, 'reason', exc)}); "
                                  "cannot confirm that no order is running")
        try:
            token = self.layout.token_file.read_text(encoding="utf-8").strip()
        except OSError:
            token = ""
        if not token:
            raise Refused("busy", f"the local admin key {self.layout.token_file} is missing, so the updater "
                                  "cannot ask the app whether an order is running")
        headers = {TOKEN_HEADER: token}
        reasons = []
        for store in STORES:
            name = STORE_NAMES.get(store, store)
            data = self._status_json(port, f"/api/automation/{store}/status", headers, name)
            if data is None:
                continue
            status = str(data.get("status") or "unknown").lower()
            if status in BUSY_STATES or status.startswith("awaiting_"):
                reasons.append(f"{name} is {status}")
                continue
            upi = data.get("upi")
            if isinstance(upi, dict) and upi.get("state") in ("waiting", "sending"):
                reasons.append(f"{name} is waiting for a bank / UPI payment")
                continue
            bulk = self._status_json(port, f"/api/automation/{store}/bulk/status", headers, name)
            if bulk and str(bulk.get("status") or "").lower() in ("running", "paused", "starting"):
                reasons.append(f"{name} bulk purchase is {bulk.get('status')}")
        return reasons

    def _status_json(self, port, path, headers, name) -> Optional[dict]:
        try:
            code, body = local_get(port, path, headers=headers, timeout=self.http_timeout)
        except (urllib.error.URLError, OSError) as exc:
            raise Refused("busy", f"could not read the status of {name} ({getattr(exc, 'reason', exc)}); "
                                  "cannot confirm that no order is running")
        if code == 404:
            return None  # this version has no such route for that store
        if code in (401, 403):
            raise Refused("busy", f"the app refused the local admin key (HTTP {code}) while checking {name}")
        if code != 200:
            raise Refused("busy", f"status of {name} returned HTTP {code}; cannot confirm that no order is running")
        try:
            data = json.loads(body.decode("utf-8") or "{}")
        except ValueError:
            raise Refused("busy", f"status of {name} was not readable JSON")
        return data if isinstance(data, dict) else {}

    def _ensure_idle(self) -> None:
        reasons = self.busy_reasons()
        if reasons:
            raise Refused("busy", "an order is in progress (" + "; ".join(reasons) +
                          "). Finish or stop it, then press Update again")

    # ---------------------------------------------------------------- live app control
    def _stop_live(self) -> None:
        describe = getattr(self.restarter, "describe", None)
        self.log(f"stopping the live app via {describe() if describe else type(self.restarter).__name__}")
        self.restarter.stop(self.layout.port)
        if not wait_port_free(self.layout.port, self.stop_timeout):
            raise UpdateError("restart", f"the running app did not stop within {int(self.stop_timeout)} s "
                                         f"(port {self.layout.port} still in use)")

    def _start_live(self, tag: str) -> None:
        self.restarter.start()
        ok, detail = wait_health(self.layout.port, self.live_health_timeout, expect_version=tag)
        if not ok:
            raise UpdateError("health", detail)
        if not detail:
            self.log("live /health does not report a version; the restart order (old stopped first) is relied on")

    # ---------------------------------------------------------------- self-test
    def _app_env(self, data_dir: Path, port: int) -> Dict[str, str]:
        return _clean_env({"SALEFOX_DATA_DIR": str(data_dir), "SCALEFOX_DATA_DIR": str(data_dir),
                           "SALEFOX_TOKEN_FILE": str(data_dir / "api_token"), "PORT": str(port),
                           "SCALEFOX_PORT": str(port), "HOST": "127.0.0.1", "SALEFOX_SERVER": "waitress",
                           "SCALEFOX_SELFTEST": "1", "PYTHONDONTWRITEBYTECODE": "1",
                           "PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8"})  # as launcher.py gives the app

    def self_test(self, tag: str, python: Path, backup: Optional[Path]) -> None:
        release = self.layout.release_dir(tag)
        app_dir = find_app_dir(release)
        sandbox = self.layout.home / "selftest" / tag
        shutil.rmtree(str(sandbox), ignore_errors=True)
        data = sandbox / "data"
        data.mkdir(parents=True)
        try:
            if backup is not None and (backup / "data").is_dir():  # throwaway copy, never the real data folder
                for item in (backup / "data").iterdir():
                    if item.name in SANDBOX_EXCLUDE:
                        continue
                    (shutil.copytree if item.is_dir() else shutil.copy2)(str(item), str(data / item.name))
            port = selftest_port(self.layout.port, log=self.log)
            env = self._app_env(data, port)
            self._progress("selftest", 70, f"{tag}: import app")
            _check_run("selftest", "import app", [python, "-c", "import app"], 300, cwd=app_dir, env=env)
            smoke = self._smoke_files(app_dir)
            if smoke:  # run like CI: python -m unittest <modules>, HOME pointed into the sandbox
                self._progress("selftest", 74, f"{tag}: smoke tests ({len(smoke)} modules: {' '.join(smoke)})")
                home = sandbox / "home"
                home.mkdir()
                smoke_env = dict(env, HOME=str(home), USERPROFILE=str(home))
                try:
                    out = run_cmd([python, "-m", "unittest", *smoke], 900, cwd=app_dir, env=smoke_env)
                except subprocess.TimeoutExpired:
                    raise UpdateError("selftest", "smoke tests did not finish within 900 s")
                if out.returncode != 0:
                    raise UpdateError("selftest", f"smoke tests failed (exit {out.returncode}): "
                                                  f"{_tail(out.stdout + out.stderr)}")
            else:
                self.log(f"{tag}: no smoke-test modules in this release")
            self._progress("selftest", 78, f"{tag}: start on spare port {port} and GET /health")
            log_path = sandbox / "server.log"
            with open(log_path, "wb") as out_fh:
                proc = _popen_group([python, "-c", SERVE_SNIPPET], cwd=str(app_dir), env=env,
                                    stdout=out_fh, stderr=subprocess.STDOUT)
                try:
                    ok, detail = wait_health(port, self.selftest_health_timeout, proc=proc)
                finally:
                    kill_tree(proc)
            if not ok:
                tail = _tail(log_path.read_text(encoding="utf-8", errors="replace"))
                raise UpdateError("selftest", f"{detail}" + (f"; app output: {tail}" if tail else ""))
        finally:
            shutil.rmtree(str(sandbox), ignore_errors=True)
            with contextlib.suppress(OSError):
                (self.layout.home / "selftest").rmdir()

    @staticmethod
    def _smoke_files(app_dir: Path) -> List[str]:
        """Module names (as CI selects them: top-level test_*.py matching SMOKE_MARK)."""
        out = []
        for p in sorted(app_dir.glob("test_*.py")):
            with contextlib.suppress(OSError):
                if SMOKE_MARK.search(p.read_text(encoding="utf-8", errors="replace")):
                    out.append(p.stem)
        return out

    # ---------------------------------------------------------------- fetch + install
    def _fetch(self, tag: str) -> Path:
        dest = self.layout.release_dir(tag)
        staging = self.layout.releases / f".{tag}.partial-{os.getpid()}"
        shutil.rmtree(str(staging), ignore_errors=True)
        self.layout.releases.mkdir(parents=True, exist_ok=True)
        try:
            info = self.source.fetch(tag, staging, self.log)
            info.update({"tag": tag, "fetched_at": time.strftime("%Y-%m-%d %H:%M:%S")})
            _atomic_write(staging / ".scalefox-release.json", json.dumps(info, indent=1))
            shutil.rmtree(str(dest), ignore_errors=True)
            os.replace(str(staging), str(dest))
        except BaseException:
            shutil.rmtree(str(staging), ignore_errors=True)
            raise
        self.log(f"fetched {tag} ({info.get('files')} files, commit {info.get('commit') or 'unknown'})")
        return dest

    def _install(self, tag: str) -> Path:
        release = self.layout.release_dir(tag)
        lock = find_lock_file(release)
        venv = self.layout.venv_dir(tag)
        shutil.rmtree(str(venv), ignore_errors=True)
        python = self.layout._python_in(venv)
        self.installer.install(venv, lock, python, self.layout, self.log)
        if not python.exists():
            raise UpdateError("install", f"the new venv has no python at {python}")
        return python

    def _discard(self, tag: str, keep: Iterable[Optional[str]]) -> None:
        if tag in set(keep):
            return
        for path in (self.layout.release_dir(tag), self.layout.venv_dir(tag)):
            shutil.rmtree(str(path), ignore_errors=True)

    def prune_releases(self, keep: Iterable[Optional[str]]) -> List[str]:
        keep = {k for k in keep if k}
        removed = []
        if self.layout.releases.is_dir():
            for d in self.layout.releases.iterdir():
                if d.is_dir() and d.name not in keep:
                    shutil.rmtree(str(d), ignore_errors=True)
                    removed.append(d.name)
        for v in self.layout.home.glob("venv-*"):
            if v.is_dir() and v.name[len("venv-"):] not in keep:
                shutil.rmtree(str(v), ignore_errors=True)
                removed.append(v.name)
        if removed:
            self.log(f"pruned old releases: {', '.join(sorted(removed))}")
        return removed

    def _self_update_updater(self, tag: str) -> None:
        """Copy the release's updater/update.py over <install>/update.py (only if it compiles)."""
        src = self.layout.release_dir(tag) / "updater" / "update.py"
        if not src.is_file():
            return
        text = src.read_text(encoding="utf-8")
        try:
            compile(text, str(src), "exec")
        except SyntaxError as exc:
            self.log(f"new update.py does not compile ({exc}); kept the old one", "WARN")
            return
        _atomic_write(self.layout.home / "update.py", text)
        self.log(f"update.py replaced with the copy from {tag}")

    # ---------------------------------------------------------------- apply
    def apply(self, target_tag: Optional[str] = None, allow_prerelease: bool = False) -> dict:
        self._t0 = time.time()
        self._status = {"action": "update", "pid": os.getpid(), "started_at": time.strftime("%Y-%m-%d %H:%M:%S")}
        result = {"ok": False, "action": "update", "changed": False, "refused": False, "rolled_back": False,
                  "from": None, "to": target_tag, "step": "", "reason": "", "backup": "", "recovery": ""}
        try:
            with FileLock(self.layout.lock_file):
                return self._finish(self._apply_locked(target_tag, allow_prerelease, result))
        except Refused as exc:
            result.update(refused=True, step=exc.step, reason=exc.reason,
                          message=f"Update not started: {exc.reason}.")
            return self._finish(result)
        except UpdateError as exc:
            result.update(step=exc.step, reason=exc.reason, message=f"Update failed at {exc.step}: {exc.reason}.")
            return self._finish(result)

    def _apply_locked(self, target_tag, allow_prerelease, result) -> dict:
        lay = self.layout
        current = self.running_version() if lay.current_tag() else None
        previous = self._state().get("previous")
        result["from"] = current
        self._progress("check", 5, f"running {current or 'nothing'}; asking {self.source.describe()} for releases")
        if target_tag:
            if parse_tag(target_tag) is None:  # checked before it goes into a URL or a folder name
                raise UpdateError("check", f"{target_tag!r} is not a release tag (expected vX.Y.Z)")
            if not self.source.is_published(target_tag, allow_prerelease):
                raise UpdateError("check", f"{target_tag} is not a published release")
            target = target_tag
        else:
            target = self.source.latest(allow_prerelease)
            if not target or not is_newer(target, current):
                result.update(ok=True, to=current, message=f"Already up to date ({current}).")
                return result
        if parse_tag(target) is None:
            raise UpdateError("check", f"{target!r} is not a release tag (expected vX.Y.Z)")
        result["to"] = target
        self._status.update({"from": current, "to": target})
        if target == current:
            result.update(ok=True, message=f"{target} is already running.")
            return result
        self._progress("busy", 10, "checking that no order or bulk run is in progress")
        self._ensure_idle()
        self._check_disk()
        self._progress("backup", 20, "backing up the data folder (Chrome profiles are listed, not copied)")
        backup = make_backup(lay, current, target, self.log)
        result["backup"] = str(backup)
        prune_backups(lay, self.keep_backups, self.log)
        try:
            self._progress("fetch", 35, f"downloading {target}")
            self._fetch(target)
            self._progress("install", 50, f"creating venv-{target} and installing pinned packages")
            python = self._install(target)
            self._progress("selftest", 65, f"self-testing {target}")
            self.self_test(target, python, backup)
            self._progress("busy", 85, "checking again that no order started meanwhile")
            self._ensure_idle()
        except UpdateError as exc:
            self._discard(target, keep=(current, previous))
            raise type(exc)(exc.step, exc.reason + "; the running version was not touched") from exc
        try:
            self._progress("switch", 88, f"switching to {target} and restarting")
            self._stop_live()
        except UpdateError as exc:  # old app would not stop: nothing switched, new code never ran on the data
            result.update(step=exc.step, reason=exc.reason)
            notes = []
            try:
                if current:
                    self._start_live(current)
                    notes.append(f"{current} is running")
            except UpdateError as exc2:
                notes.append(f"{current} is not answering: {exc2.reason}")
            self._discard(target, keep=(current, previous))
            result.update(rolled_back=True, recovery="; ".join(notes),
                          message=f"Update to {target} not done: {exc.reason}. Nothing was switched and the data "
                                  f"was not touched; " + "; ".join(notes) + ".")
            return result
        try:
            lay.set_current(target)
            self._progress("health", 92, f"waiting up to {int(self.live_health_timeout)} s for /health on port {lay.port}")
            self._start_live(target)
        except UpdateError as exc:
            result.update(step=exc.step, reason=exc.reason)
            self._recover(current, backup, result)
            self._discard(target, keep=(current, previous))
            return result
        self._save_state(target, current)
        with contextlib.suppress(OSError, UpdateError):
            self._self_update_updater(target)
        self.prune_releases(keep=(target, current))
        result.update(ok=True, changed=True, message=f"Updated {current or 'nothing'} -> {target}. Your data was "
                                                     f"backed up to {backup.name}.")
        return result

    def _check_disk(self) -> None:
        files, _ = _data_files(self.layout)
        need = sum((self.layout.data / f).stat().st_size for f in files) * 2 + 600 * 1024 * 1024
        self.layout.home.mkdir(parents=True, exist_ok=True)
        for root in (self.layout.data, self.layout.home):
            if root.exists() and shutil.disk_usage(str(root)).free < need:
                raise UpdateError("disk", f"not enough free disk space on {root} (need about {need // 2**20} MB)")

    def _recover(self, old_tag: Optional[str], backup: Path, result: dict) -> None:
        """After a failed switch: stop the new app, switch back, restore data, start the old version."""
        notes, ok = [], True
        self.log(f"RECOVERING: {result['step']}: {result['reason']}", "ERROR")
        self._progress("recover", 95, f"update failed ({result['reason']}); going back to {old_tag}")
        try:
            self._stop_live()
        except UpdateError as exc:
            ok = False
            notes.append(f"could not stop the new version: {exc.reason}")
        self.layout.set_current(old_tag)
        if ok:
            try:
                info = restore_backup(self.layout, backup, self.log)
                notes.append(f"data restored from {backup.name}" +
                             (f" ({len(info['moved_aside'])} new files kept in {Path(info['quarantine']).name})"
                              if info["moved_aside"] else ""))
            except (UpdateError, OSError) as exc:
                ok = False
                notes.append(f"data restore FAILED: {getattr(exc, 'reason', exc)} (backup kept at {backup})")
        else:
            notes.append(f"data NOT restored because the new version may still be running (backup at {backup})")
        if old_tag:
            try:
                self._start_live(old_tag)
                notes.append(f"{old_tag} is running again")
            except UpdateError as exc:
                ok = False
                notes.append(f"{old_tag} did not come back: {exc.reason}")
        result.update(rolled_back=ok, recovery="; ".join(notes),
                      message=f"Update to {result['to']} failed at {result['step']}: {result['reason']}. " +
                              ("Rolled back: " if ok else "ROLLBACK INCOMPLETE: ") + "; ".join(notes) + ".")

    # ---------------------------------------------------------------- rollback
    def rollback(self) -> dict:
        self._t0 = time.time()
        self._status = {"action": "rollback", "pid": os.getpid(), "started_at": time.strftime("%Y-%m-%d %H:%M:%S")}
        result = {"ok": False, "action": "rollback", "changed": False, "refused": False, "rolled_back": False,
                  "from": None, "to": None, "step": "", "reason": "", "recovery": ""}
        try:
            with FileLock(self.layout.lock_file):
                return self._finish(self._rollback_locked(result))
        except Refused as exc:
            result.update(refused=True, step=exc.step, reason=exc.reason, message=f"Rollback not started: {exc.reason}.")
            return self._finish(result)
        except UpdateError as exc:
            result.update(step=exc.step, reason=exc.reason, message=f"Rollback failed at {exc.step}: {exc.reason}.")
            return self._finish(result)

    def _rollback_locked(self, result: dict) -> dict:
        lay = self.layout
        current, previous = lay.current_tag(), self._state().get("previous")
        result.update({"from": current, "to": previous})
        if not previous or previous == current:
            raise Refused("rollback", "no earlier version is kept on this computer")
        if not lay.release_dir(previous).is_dir() or not lay.venv_python(previous).exists():
            raise Refused("rollback", f"the files of {previous} are no longer on this computer")
        self._progress("busy", 10, "checking that no order or bulk run is in progress")
        self._ensure_idle()
        try:
            self._progress("switch", 50, f"switching back to {previous} (data is kept as it is now)")
            self._stop_live()
            lay.set_current(previous)
            self._progress("health", 70, f"waiting for /health on port {lay.port}")
            self._start_live(previous)
        except UpdateError as exc:
            result.update(step=exc.step, reason=exc.reason)
            notes = []
            try:
                self._stop_live()
                lay.set_current(current)
                if current:
                    self._start_live(current)
                notes.append(f"{current} is running again")
            except UpdateError as exc2:
                notes.append(f"{current} did not come back: {exc2.reason}")
            result.update(recovery="; ".join(notes),
                          message=f"Rollback to {previous} failed at {exc.step}: {exc.reason}; " + "; ".join(notes) + ".")
            return result
        self._save_state(previous, current)
        result.update(ok=True, changed=True, message=f"Rolled back {current} -> {previous}. Data was left as it is.")
        return result

    # ---------------------------------------------------------------- status
    def status(self) -> dict:
        lay = self.layout
        locked = False
        if lay.lock_file.exists():  # read-only on a machine where nothing was installed yet
            try:
                FileLock(lay.lock_file).acquire().release()
            except LockBusy:
                locked = True
        st = self._state()
        return {"current": lay.current_tag(), "version_file": self.running_version(), "previous": st.get("previous"),
                "releases": sorted(p.name for p in lay.releases.iterdir() if p.is_dir() and not p.name.startswith("."))
                if lay.releases.is_dir() else [],
                "backups": [p.name for p in backup_dirs(lay)], "update_running": locked,
                "last": _read_json(lay.status_file, {}) or {}, "install_root": str(lay.home),
                "data_root": str(lay.data), "port": lay.port}


# ------------------------------------------------------------------------------------- module-level API
def check_for_update(**kw) -> dict:
    allow = kw.pop("allow_prerelease", False)
    return Updater(**kw).check(allow_prerelease=allow)


def apply_update(progress_cb: Optional[ProgressCb] = None, target_tag: Optional[str] = None, **kw) -> dict:
    allow = kw.pop("allow_prerelease", False)
    return Updater(progress_cb=progress_cb, **kw).apply(target_tag=target_tag, allow_prerelease=allow)


def rollback(**kw) -> dict:
    return Updater(**kw).rollback()


def read_status(layout: Optional[Layout] = None) -> dict:
    """Progress of the running / last update (update_status.json) for the UI to poll."""
    lay = layout or Layout()
    return _read_json(lay.status_file, {}) or {}


def spawn_detached_update(args: Optional[List[str]] = None, python: Optional[str] = None,
                          layout: Optional[Layout] = None) -> int:
    """For the in-app button: run `update.py --apply` in its own session/process group, so stopping the launcher
    (and the app that called this) does not kill the update half way. Output goes to data/logs/update-run.log."""
    lay = layout or Layout()
    lay.logs.mkdir(parents=True, exist_ok=True)
    out = open(lay.logs / "update-run.log", "ab")
    kw = {"stdout": out, "stderr": subprocess.STDOUT, "stdin": subprocess.DEVNULL, "close_fds": True}
    if os.name == "nt":
        kw["creationflags"] = 0x00000008 | subprocess.CREATE_NEW_PROCESS_GROUP  # DETACHED_PROCESS
    else:
        kw["start_new_session"] = True
    proc = subprocess.Popen([python or sys.executable, str(Path(__file__).resolve()), *(args or ["--apply"])], **kw)
    out.close()
    return proc.pid


# ------------------------------------------------------------------------------------------------- CLI
def safe_stdio() -> None:
    """= installer/launcher.py safe_stdio. A Windows console / pipe without UTF-8 uses the ANSI code page (cp1252,
    cp437), which cannot encode uv's '╰─▶' or a non-Latin folder name: the release gate's run 27 Dec crashed the
    updater at its final print (UnicodeEncodeError) after a correctly refused update. Keep the stream's encoding
    (UTF-8 stays UTF-8), escape only what it cannot encode (\\uXXXX); the log file is always full UTF-8."""
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(errors="backslashreplace")
        except (AttributeError, ValueError, OSError):
            pass


EXIT_OK, EXIT_FAILED, EXIT_REFUSED, EXIT_BROKEN, EXIT_CHECK = 0, 1, 2, 3, 4


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="Scalefox updater")
    mode = ap.add_mutually_exclusive_group(required=True)
    mode.add_argument("--check", action="store_true", help="is a newer release available?")
    mode.add_argument("--apply", action="store_true", help="install the newest release safely")
    mode.add_argument("--rollback", action="store_true", help="go back to the previous version")
    mode.add_argument("--status", action="store_true", help="show installed versions and the last update")
    ap.add_argument("--repo", help="GitHub owner/name, or a local git repo path (tests / offline mirror)")
    ap.add_argument("--port", help="live app port (default: SCALEFOX_PORT, else settings.json \"port\", else 5077)")
    ap.add_argument("--tag", help="install this tag instead of the newest one (with --apply)")
    ap.add_argument("--allow-prerelease", action="store_true", help="consider tags like v1.2.0-rc1")
    ap.add_argument("--json", action="store_true", help="print the result as JSON")
    ap.add_argument("--quiet", action="store_true", help="do not echo log lines to stderr")
    a = ap.parse_args(argv)
    safe_stdio()

    def show(obj: dict, line: str) -> None:
        print(json.dumps(obj, indent=1) if a.json else line)

    try:
        up = Updater(layout=Layout(port=a.port), source=make_source(a.repo), echo=not a.quiet and not a.json)
    except UpdateError as exc:
        print(f"error: {exc.reason}", file=sys.stderr)
        return EXIT_CHECK
    if a.status:
        st = up.status()
        show(st, f"running {st['current']} (previous {st['previous']}); releases {st['releases']}; "
                 f"update running: {st['update_running']}; last: {st['last'].get('message', '-')}")
        return EXIT_OK
    if a.check:
        try:
            res = up.check(allow_prerelease=a.allow_prerelease)
        except UpdateError as exc:
            show({"error": exc.reason}, f"Could not check for updates: {exc.reason}")
            return EXIT_CHECK
        show(res, f"Update available: {res['current']} -> {res['latest']}" if res["update_available"]
             else f"Up to date ({res['current']}; latest {res['latest']}).")
        return EXIT_OK
    res = up.apply(target_tag=a.tag, allow_prerelease=a.allow_prerelease) if a.apply else up.rollback()
    show(res, res.get("message", ""))
    if res["ok"]:
        return EXIT_OK
    if res.get("refused"):
        return EXIT_REFUSED
    if res.get("step") in ("switch", "health", "restart") and not res.get("rolled_back"):
        return EXIT_BROKEN
    return EXIT_FAILED


if __name__ == "__main__":
    sys.exit(main())
