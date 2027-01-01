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
    -> busy re-check -> switch `current` -> restart the launcher -> /health on the live port within 90 s
    (longer, up to LIVE_HEALTH_MAX, while the new app's process is alive and simply has not answered yet).
    Any failure after the switch: stop the app, switch back, restore the data backup, start the old version.

Two stages (29 Dec 2026, G1): once the new release is fetched, the INSTALLED updater hands the rest (venv, self-test,
switch, health, rollback) to the NEW release's own updater/update.py (`--continue-update`, same Python), so a fix to
the updater ships through the Update button. A release whose updater cannot start (missing, does not compile, no
HANDOVER_API, exits without taking over) is installed by the installed updater as before. In the switch window (old
app stopped) launcher.py, install.py and the start-at-login entry (Windows task XML / macOS LaunchAgent plist) are
refreshed from the new release; a rollback puts the old ones back.

Switch-pending marker (G3): <install>/update-pending.json is written before the live app is stopped and removed when
the update has finished or was rolled back. If the update is killed half way, the launcher (at its next start) or the
next update finishes it (new version healthy) or undoes it (old version back, data restored from the backup):
`--finish-pending` / `--restore-pending`.

Data root rule: this file only ever writes inside <data>/backups and <data>/logs, except when restoring a
backup after a failed update (and then only files that the backup holds; files the new version created are
moved into the backup folder, never deleted).
"""
from __future__ import annotations

import argparse
import contextlib
import fnmatch
import hashlib
import importlib.util
import json
import os
import platform
import plistlib
import re
import secrets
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
import traceback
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
BUSY_POLL = 15  # seconds between busy checks while --wait-busy waits
LIVE_HEALTH_TIMEOUT = 90
# G5 (29 Dec 2026): a slow PC (Defender scanning a fresh venv) can need longer for the first start. After the base wait
# (LIVE_HEALTH_TIMEOUT, or 3x the self-test's start time when that is longer) the wait goes on, up to LIVE_HEALTH_MAX,
# ONLY while the app process named by <data>/run/app.pid is alive and /health has given no HTTP answer at all. A dead
# app, or one that answers with an error or another version, fails at the base wait as before.
LIVE_HEALTH_MAX = 240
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
# Two-stage update (G1). The installed updater runs the new release's updater only if that file has this line with
# the same number (`--continue-update` protocol below). Bump it only together with an incompatible protocol change.
HANDOVER_API = 1
HANDOVER_ENV = "SCALEFOX_UPDATE_HANDOVER"  # "0": never hand over (escape hatch; the installed updater does it all)
# 29 Dec 2026 (GitHub Windows run, client laptop recreated): the installed updater writes a one-time token next to its
# pid in update.lock.info and gives it to the new updater in this variable; with it the new updater knows the lock is
# held by the updater that started it even when its parent process is not that updater (Windows venv launcher)
HANDOVER_TOKEN_ENV = "SCALEFOX_HANDOVER_TOKEN"
# Files the installer copies into the install root (installer/README.md step 7), refreshed by an update in the switch
# window: (name in the install root, path in the release). update.py itself is replaced only after a successful update.
SUPPORT_FILES = (("launcher.py", "installer/launcher.py"), ("install.py", "installer/install.py"))
SETUP_BAT_URL = f"https://github.com/{REPO}/releases/latest/download/Scalefox-Setup.bat"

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


class ChecksumError(UpdateError):
    """The downloaded release does not match the SHA256SUMS published with it (or is not listed there)."""


# Release assets (29 Dec 2026, pipeline audit G5; built by .github/workflows/support/release_assets.py from v1.0.7 on):
# Scalefox-vX.Y.Z.tar.gz (the code, one top folder) + SHA256SUMS ("<sha256>  <file name>" per line). A release that
# lists SHA256SUMS is installed ONLY from its verified tarball asset; one without it (older releases) from GitHub's
# source tarball as before.
SUMS_ASSET = "SHA256SUMS"
_SUMS_LINE = re.compile(r"^([0-9a-fA-F]{64}) [ *](\S.*)$")


def release_tarball_name(tag: str) -> str:
    return f"Scalefox-{tag}.tar.gz"


def parse_sums(text: str) -> Dict[str, str]:
    """{file name: sha256} from SHA256SUMS (same rule as release_assets.py: a malformed line is an error)."""
    out: Dict[str, str] = {}
    for n, line in enumerate((text or "").splitlines(), start=1):
        line = line.strip()
        if not line:
            continue
        m = _SUMS_LINE.match(line)
        if not m:
            raise ChecksumError("fetch", f"{SUMS_ASSET} line {n} is not '<sha256>  <name>': {line[:80]!r}")
        out[m.group(2).strip()] = m.group(1).lower()
    return out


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
    pending_file = property(lambda self: self.home / "update-pending.json")  # G3 switch-pending marker
    handover_file = property(lambda self: self.home / "update-handover.json")  # G1: the new updater took over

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
        self._releases: Dict[str, dict] = {}  # release JSON seen by latest() / is_published(): fetch() reuses it

    def describe(self) -> str:
        return f"github:{self.repo}"

    def _check_repo(self):
        if not re.match(r"^[\w.-]+/[\w.-]+$", self.repo) or self.repo.startswith("OWNER/"):
            raise UpdateError("check", f"update source is not configured (REPO = {self.repo!r})")

    def _get(self, url: str, none_on_404: bool = False, accept: str = "application/vnd.github+json") -> Optional[bytes]:
        req = urllib.request.Request(url, headers={"Accept": accept, "User-Agent": "scalefox-updater"})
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
        for r in rels:
            if self._offerable(r, allow_prerelease):
                self._releases[r["tag_name"]] = r
        return pick_latest(tags, allow_prerelease)

    def is_published(self, tag: str, allow_prerelease: bool = False) -> bool:
        rel = self._get_json(f"/releases/tags/{tag}", none_on_404=True)
        ok = bool(rel) and rel.get("tag_name") == tag and self._offerable(rel, allow_prerelease)
        if ok:
            self._releases[tag] = rel
        return ok

    def _release(self, tag: str) -> Optional[dict]:
        rel = self._releases.get(tag)
        if rel is None:
            try:
                rel = self._get_json(f"/releases/tags/{tag}", none_on_404=True)
            except UpdateError as exc:
                raise UpdateError("fetch", exc.reason) from exc
        return rel if isinstance(rel, dict) and rel.get("tag_name") == tag else None

    def _asset(self, asset: dict, what: str) -> bytes:
        url = str(asset.get("browser_download_url") or "")
        if not url.startswith(("https://", "http://")):
            raise ChecksumError("fetch", f"the release lists {what} without a download address")
        try:
            body = self._get(url, accept="application/octet-stream")
        except UpdateError as exc:
            raise UpdateError("fetch", f"{what} could not be downloaded: {exc.reason}") from exc
        return body or b""

    def fetch(self, tag: str, dest: Path, log: Callable) -> dict:
        """The release's Scalefox-<tag>.tar.gz, verified against its SHA256SUMS (and GitHub's per-asset digest when
        given). Only a release WITHOUT SHA256SUMS (made before v1.0.7) is fetched as GitHub's source tarball."""
        self._check_repo()
        import io
        rel = self._release(tag)
        assets = {str(a.get("name")): a for a in ((rel or {}).get("assets") or []) if isinstance(a, dict)}
        if SUMS_ASSET not in assets:
            log(f"{tag} publishes no {SUMS_ASSET} (a release from before v1.0.7): using GitHub's source tarball "
                "(checked by HTTPS only)")
            try:
                body = self._get(f"{self.api}/repos/{self.repo}/tarball/{tag}")
            except UpdateError as exc:
                raise UpdateError("fetch", exc.reason) from exc
            info = _safe_extract_tar(io.BytesIO(body), dest, log)
            info["source"] = self.describe()
            return info
        name = release_tarball_name(tag)
        sums = parse_sums(self._asset(assets[SUMS_ASSET], SUMS_ASSET).decode("utf-8", errors="replace"))
        if name not in sums:
            raise ChecksumError("fetch", f"{name} is not listed in the release's {SUMS_ASSET}; refusing to install it")
        if name not in assets:
            raise ChecksumError("fetch", f"{SUMS_ASSET} lists {name} but the release has no such file")
        body = self._asset(assets[name], name)
        digest = hashlib.sha256(body).hexdigest()
        if digest != sums[name]:
            raise ChecksumError("fetch", f"{name} does not match the release's {SUMS_ASSET} (downloaded sha256 "
                                         f"{digest}, published {sums[name]}); refusing to install it")
        given = str(assets[name].get("digest") or "")
        if given.lower().startswith("sha256:") and given[7:].lower() != digest:
            raise ChecksumError("fetch", f"{name} does not match GitHub's digest for it ({given}); refusing to "
                                         "install it")
        log(f"{name}: sha256 {digest} matches the release's {SUMS_ASSET}")
        info = _safe_extract_tar(io.BytesIO(body), dest, log)
        info.update(source=f"{self.describe()} asset {name}", sha256=digest)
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


# Folders never copied from an unzipped release folder: version control, caches, local environments and any data a
# developer may have next to the code. The release zip has none of them; this guards a hand-made folder.
FOLDER_SOURCE_SKIP = frozenset({".git", "__pycache__", "node_modules", ".venv", "venv", ".local-data", ".pytest_cache",
                                ".mypy_cache", "chrome-profiles", "logs", "backups"})
FOLDER_SOURCE_SKIP_SUFFIX = (".pyc", ".pyo", ".tmp", ".log")


class LocalFolderSource:
    """An unzipped Scalefox release folder on disk: `--from-folder <path>` (30 Dec 2026, offline update).
    'Update (Windows).bat' / 'Update (Mac).command' in a NEWLY downloaded and unzipped release run the updater with
    this source, so the update needs no GitHub access. The folder offers exactly one version, v<its VERSION file>;
    everything after the fetch (backup, venv, self-test, switch, health check, rollback) is the normal update."""

    def __init__(self, path):
        self.path = Path(path).expanduser().resolve()
        if not self.path.is_dir():
            raise UpdateError("check", f"{self.path} is not a folder")
        vf = self.path / "VERSION"
        try:
            ver = vf.read_text(encoding="utf-8").strip()
        except OSError:
            raise UpdateError("check", f"{self.path} has no VERSION file, so it is not an unzipped Scalefox release")
        self.tag = ver if ver.startswith("v") else f"v{ver}"
        if parse_tag(self.tag) is None:
            raise UpdateError("check", f"{vf} holds {ver!r}, not a version like 1.2.3")
        if not any((self.path / sub / "app.py").is_file() if sub else (self.path / "app.py").is_file()
                   for sub in APP_DIR_CANDIDATES):
            raise UpdateError("check", f"{self.path} has no app.py, so it is not an unzipped Scalefox release")

    def describe(self) -> str:
        return f"folder:{self.path}"

    def latest(self, allow_prerelease: bool = False) -> Optional[str]:
        return self.tag if allow_prerelease or parse_tag(self.tag)[3] == 1 else None

    def is_published(self, tag: str, allow_prerelease: bool = False) -> bool:
        return tag == self.tag

    def fetch(self, tag: str, dest: Path, log: Callable) -> dict:
        if tag != self.tag:
            raise UpdateError("fetch", f"{self.path} holds {self.tag}, not {tag}")
        dest.mkdir(parents=True, exist_ok=True)
        count = 0
        for root, dirs, files in os.walk(str(self.path), followlinks=False):
            rel = Path(root).relative_to(self.path)
            dirs[:] = sorted(d for d in dirs if d not in FOLDER_SOURCE_SKIP and not os.path.islink(os.path.join(root, d)))
            (dest / rel).mkdir(parents=True, exist_ok=True)
            for name in files:
                src = Path(root) / name
                if name.endswith(FOLDER_SOURCE_SKIP_SUFFIX) or src.is_symlink() or not src.is_file():
                    continue
                shutil.copy2(str(src), str(dest / rel / name))
                count += 1
        if count == 0:
            raise UpdateError("fetch", f"{self.path} is empty")
        log(f"copied {count} files of {tag} from {self.path}")
        return {"commit": "", "files": count, "source": self.describe()}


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


def _same_version(a: str, b: str) -> bool:
    """'v1.0.7' and '1.0.7' are the same version (the app's /health and a tag may differ in the leading v)."""
    return str(a or "").strip().lstrip("vV") == str(b or "").strip().lstrip("vV")


def wait_health(port: int, timeout: float, expect_version: Optional[str] = None,
                proc: Optional[subprocess.Popen] = None, interval: float = 0.4,
                still_starting: Optional[Callable[[], bool]] = None, max_timeout: Optional[float] = None,
                log: Optional[Callable[..., None]] = None) -> Tuple[bool, str]:
    """(True, version) once GET /health is 200 (and, if the app reports a version, it is the expected one).

    G5: after `timeout`, the wait goes on in 10 s steps up to `max_timeout` while `still_starting()` is True AND
    /health never gave an HTTP answer (connection refused / timed out only). An app that answers with an error or with
    another version, or whose process is gone, fails at `timeout` as before."""
    start = time.time()
    deadline, last = start + timeout, "no answer yet"
    hard = start + max(timeout, max_timeout or 0)
    answered = extended = False
    while True:
        now = time.time()
        if now >= deadline:
            if still_starting is None or answered or now >= hard:
                break
            try:
                alive = bool(still_starting())
            except Exception:  # noqa: BLE001 - a probe problem never extends the wait
                alive = False
            if not alive:
                break
            if not extended and log is not None:
                log(f"/health on port {port} has not answered after {int(now - start)} s, but the app process is "
                    f"alive (still starting, slow computer?); waiting up to {int(hard - start)} s in total")
            extended = True
            deadline = min(hard, now + 10)
        if proc is not None and proc.poll() is not None:
            return False, f"the app exited with code {proc.returncode} before /health answered"
        try:
            code, body = local_get(port, "/health", timeout=3)
            answered = True
            if code == 200:
                try:
                    version = (json.loads(body.decode("utf-8") or "{}") or {}).get("version") or ""
                except (ValueError, AttributeError):
                    version = ""
                if expect_version and version and not _same_version(version, expect_version):
                    last = f"/health is answered by version {version}, expected {expect_version}"
                else:
                    return True, version
            else:
                last = f"/health returned HTTP {code}"
        except (urllib.error.URLError, OSError) as exc:
            last = f"/health not reachable ({getattr(exc, 'reason', exc)})"
        time.sleep(interval)
    elapsed = time.time() - start
    # 29 Dec 2026 (GitHub Windows): Windows refuses a connection to a closed port only after ~2 s, so one probe can
    # outlast the planned wait; say the time really waited
    waited = int(elapsed) if extended or elapsed > timeout + 1 else int(timeout)
    return False, f"no healthy answer on port {port} within {waited} s (last: {last})"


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


def _pid_alive(pid: int) -> bool:
    """Is process `pid` running? Windows: tasklist (never os.kill: that terminates it); POSIX: kill(pid, 0)."""
    if not pid or pid <= 0:
        return False
    if os.name == "nt":
        return _win_pid_alive(pid, run_cmd)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False
    return True


def _pid_cmdline(pid: int) -> str:
    """Full command line of `pid` ('' when unknown)."""
    if os.name == "nt":
        return _win_cmdline(pid, run_cmd)
    try:
        out = run_cmd(["ps", "-o", "command=", "-p", str(int(pid))], timeout=10)
    except (OSError, subprocess.SubprocessError):
        return ""
    return (out.stdout or "").strip() if out.returncode == 0 else ""


def app_process_alive(layout: "Layout") -> bool:
    """G5: the live app process named by <data>/run/app.pid (written by the launcher when it starts the app) is alive
    and its command line is this install's app.py. Used only to decide whether a slow /health may wait longer."""
    pid = _read_pid(layout.data / "run" / "app.pid")
    if pid <= 0 or pid == os.getpid() or not _pid_alive(pid):
        return False
    return _is_app_cmdline(_pid_cmdline(pid), layout.home, windows=(os.name == "nt"))


def _pid_runs_updater(pid: int) -> bool:
    """A live process whose command line runs update.py (the writer of a switch-pending marker / hand-over file)."""
    return bool(pid) and pid != os.getpid() and _pid_alive(pid) and "update.py" in _pid_cmdline(pid).lower()


def write_handover_token(info_path: Path) -> str:
    """Stage 1: a one-time token in update.lock.info (next to the lock owner's pid) for the new updater."""
    token = secrets.token_hex(16)
    info = _read_json(Path(info_path), {}) or {}
    if not isinstance(info, dict):
        info = {}
    info.setdefault("pid", os.getpid())
    info["handover_token"] = token
    _atomic_write(Path(info_path), json.dumps(info))
    return token


def _parent_alive(pid: Optional[int], info_path: Optional[os.PathLike] = None) -> bool:
    """Stage 2: is `pid` (the installed updater that holds update.lock) still running and the one that started us?
    Either it is our parent process, or (29 Dec 2026: on Windows a venv's Scripts\\python.exe is a launcher that runs
    the real python.exe as ITS child, so our parent is that launcher) update.lock.info names `pid` with the token we
    were given in SCALEFOX_HANDOVER_TOKEN. A dead process is never the owner."""
    if not pid:
        return False
    try:
        pid = int(pid)
    except (TypeError, ValueError):
        return False
    try:
        if os.getppid() == pid:
            return os.name != "nt" or _pid_alive(pid)  # Windows keeps reporting a dead parent's pid
    except OSError:
        pass
    token = os.environ.get(HANDOVER_TOKEN_ENV, "")
    if not token or info_path is None:
        return False
    info = _read_json(Path(info_path), {}) or {}
    if not isinstance(info, dict) or str(info.get("pid")) != str(pid):
        return False
    if not secrets.compare_digest(str(info.get("handover_token") or ""), token):
        return False
    return _pid_alive(pid)


def _run_handover(cmd: List[str], env: Dict[str, str], cwd: str) -> subprocess.CompletedProcess:
    """G1: run the new release's updater and wait for it (it has its own time limit on every step). List arguments,
    never one joined string: install folders with spaces / non-ASCII letters stay intact on Windows."""
    return subprocess.run([str(c) for c in cmd], capture_output=True, text=True, encoding="utf-8", errors="replace",
                          cwd=cwd, env=env, stdin=subprocess.DEVNULL, **_no_window_kw())


def _parse_json_result(text: str) -> Optional[dict]:
    """The JSON object a `--json` run printed (the whole stdout, or its last {...} block)."""
    text = (text or "").strip()
    for cand in (text, text[text.find("{"):] if "{" in text else ""):
        if not cand:
            continue
        try:
            obj = json.loads(cand)
        except ValueError:
            continue
        if isinstance(obj, dict):
            return obj
    return None


def _decode_xml(raw: Optional[bytes]) -> Optional[str]:
    """Text of a task XML file (install.py writes UTF-16 with a BOM; a hand-made copy may be UTF-8)."""
    if raw is None:
        return None
    for enc in (("utf-16",) if raw[:2] in (b"\xff\xfe", b"\xfe\xff") else ()) + ("utf-8-sig", "utf-16"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace")


def _norm_xml(text: str) -> str:
    """Task XML compared without line-ending / trailing-space differences (Windows writes CRLF)."""
    return "\n".join(line.rstrip() for line in (text or "").replace("\r\n", "\n").strip().split("\n"))


def _atomic_write_bytes(path: Path, data: bytes, mode_from: Optional[Path] = None) -> None:
    """Write bytes exactly (no newline translation) via a temp file + replace (retried while a reader holds it)."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=f".{path.name}.", dir=str(path.parent))
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        if mode_from is not None:
            with contextlib.suppress(OSError):
                shutil.copymode(str(mode_from), tmp)
        else:
            with contextlib.suppress(OSError):
                os.chmod(tmp, 0o644)
        _retry_os(os.replace, tmp, str(path), attempts=20, delay=0.1)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise


def _load_module_isolated(path: Path, name: str):
    """Import a release's installer/install.py (stdlib only; it imports its sibling launcher.py) without leaving its
    `launcher` module, sys.path entry or a __pycache__ folder behind in this process / the release."""
    saved_path, saved_launcher, saved_nobc = list(sys.path), sys.modules.get("launcher"), sys.dont_write_bytecode
    try:
        sys.modules.pop("launcher", None)
        sys.dont_write_bytecode = True
        spec = importlib.util.spec_from_file_location(name, str(path))
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)  # type: ignore[union-attr]
        return module
    finally:
        sys.path[:] = saved_path
        sys.dont_write_bytecode = saved_nobc
        if saved_launcher is not None:
            sys.modules["launcher"] = saved_launcher
        else:
            sys.modules.pop("launcher", None)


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


# 1 Jan 2027: the Windows task starts the launcher again every 5 minutes; while this updater has Scalefox stopped, such
# a launcher must not start the old version half way. Same file and format as installer/launcher.py write_hold /
# active_hold (a test checks both): {"pid", "by", "ts"} in <data>/run/launcher.hold; a hold of a dead updater whose
# update.lock is free is ignored by the launcher.
HOLD_FILE = "launcher.hold"


def write_hold(data: Path, by: str = "update") -> None:
    try:
        (Path(data) / "run").mkdir(parents=True, exist_ok=True)
        (Path(data) / "run" / HOLD_FILE).write_text(json.dumps({"pid": os.getpid(), "by": by, "ts": time.time()}),
                                                   encoding="utf-8")
    except OSError:
        pass


def clear_hold(data: Path) -> None:
    with contextlib.suppress(OSError):
        (Path(data) / "run" / HOLD_FILE).unlink()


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
        if self.layout is not None:
            write_hold(self.layout.data)  # the 5-minute task retry must not start Scalefox while files change
        self._launcher_stop()
        self.runner(["schtasks", "/End", "/TN", self.task], timeout=60)
        if not self._leftovers(port):
            raise UpdateError("restart", f"port {port} is still in use after stopping Scalefox: another program "
                                         "holds it, or the old app could not be stopped (details in update.log)")

    def start(self) -> None:
        if self.layout is not None and not self._leftovers(self.layout.port):
            raise UpdateError("restart", f"port {self.layout.port} is still in use by another program; "
                                         "Scalefox cannot start there")
        if self.layout is not None:
            clear_hold(self.layout.data)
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
                 keep_backups: int = KEEP_BACKUPS, keep_releases: int = KEEP_RELEASES,
                 live_health_max: float = LIVE_HEALTH_MAX, handover: Optional[bool] = None,
                 handover_runner: Optional[Callable] = None, handover_python: Optional[str] = None,
                 busy_wait: float = 0, busy_poll: float = BUSY_POLL):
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
        self.live_health_max = live_health_max
        # --wait-busy: the first busy check waits (re-checking every busy_poll s) instead of refusing at once
        self.busy_wait, self.busy_poll = float(busy_wait), float(busy_poll)
        # G1 hand-over to the new release's updater: None = on unless SCALEFOX_UPDATE_HANDOVER=0. runner/python are
        # test hooks (the real updater runs the new update.py as a child process with this same Python).
        self.handover = handover
        self.handover_runner = handover_runner or _run_handover
        self.handover_python = handover_python
        self._status: dict = {}
        self._ctx: dict = {}              # what the running update has done so far (phase, from, to, backup)
        self._support_backups: dict = {}  # launcher.py / install.py / autostart entry kept for a rollback
        self._selftest_start_s = 0.0      # how long the self-test app took to answer /health (G5 hint)
        self._lock_owner: Optional[int] = None  # stage 2: the installed updater (our parent) holds update.lock
        self._own_lock: Optional[FileLock] = None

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
        if result.pop("_adopted", False):  # the new release's updater wrote the final status and RESULT line itself
            self.log(f"hand-over finished: the new updater's result is '{'ok' if result.get('ok') else 'failed'}'")
            return result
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

    def _ensure_idle(self, wait: float = 0) -> None:
        reasons = self.busy_reasons()
        deadline = time.monotonic() + max(0.0, wait)
        while reasons and time.monotonic() < deadline:
            left = int(deadline - time.monotonic())
            self._progress("busy", 10, "waiting for the running order to finish (" + "; ".join(reasons) +
                           f"); the update starts by itself when it is done (gives up in {left} s)")
            time.sleep(min(self.busy_poll, max(0.1, deadline - time.monotonic())))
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

    def _health_timeouts(self) -> Tuple[float, float]:
        """(base, max) seconds for the live /health wait (G5): base = the configured wait, or 3x the self-test start
        time when that is longer; max = LIVE_HEALTH_MAX (never below base)."""
        base = max(float(self.live_health_timeout), 3.0 * float(self._selftest_start_s or 0))
        return base, max(base, float(self.live_health_max))

    def _app_still_starting(self) -> bool:
        return app_process_alive(self.layout)

    def _start_live(self, tag: str) -> None:
        self.restarter.start()
        base, hard = self._health_timeouts()
        ok, detail = wait_health(self.layout.port, base, expect_version=tag, still_starting=self._app_still_starting,
                                 max_timeout=hard, log=self.log)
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
                started = time.time()
                try:
                    ok, detail = wait_health(port, self.selftest_health_timeout, proc=proc)
                finally:
                    kill_tree(proc)
                if ok:
                    self._selftest_start_s = time.time() - started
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

    # ---------------------------------------------------------------- support files (G1)
    def _swap_support_files(self, tag: str) -> None:
        """Switch window (old app stopped): put the new release's launcher.py / install.py into the install root and
        refresh the start-at-login entry when its definition changed. The old copies are kept for _recover. Never
        raises: a file that cannot be replaced keeps the old one (the old launcher runs any release)."""
        lay = self.layout
        release = lay.release_dir(tag)
        self._support_backups = {"files": {}}
        for name, rel in SUPPORT_FILES:
            src, dst = release / rel, lay.home / name
            try:
                if not src.is_file():
                    continue
                new = src.read_bytes()
                compile(new, str(src), "exec")
                if dst.is_file() and dst.read_bytes() == new:
                    continue
                bak = lay.home / f"{name}.pre-update"
                if dst.is_file():
                    shutil.copy2(str(dst), str(bak))
                    self._support_backups["files"][name] = str(bak)
                else:
                    self._support_backups["files"][name] = ""  # did not exist: a rollback removes it
                _atomic_write_bytes(dst, new, mode_from=src)
                self.log(f"{name} refreshed from {tag}")
            except (OSError, SyntaxError, ValueError) as exc:
                self.log(f"{name} of {tag} not installed ({exc}); the current one is kept", "WARN")
        try:
            self._refresh_autostart(tag)
        except Exception as exc:  # noqa: BLE001 - the old start-at-login entry still starts the launcher
            self.log(f"start-at-login entry not refreshed ({type(exc).__name__}: {exc}); the current one is kept",
                     "WARN")
        with contextlib.suppress(OSError):
            self._write_pending("switched")  # the marker now names the kept copies (a rollback puts them back)

    def _restore_support_files(self, control: bool = True) -> List[str]:
        """Put back what _swap_support_files replaced. control=False (called by the launcher through
        --restore-pending): the task definition file is put back but not re-registered while the task runs."""
        done: List[str] = []
        info = self._support_backups or {}
        for name, bak in (info.get("files") or {}).items():
            dst = self.layout.home / name
            try:
                if bak and Path(bak).is_file():
                    _retry_os(os.replace, str(bak), str(dst))
                    done.append(name)
                elif not bak:
                    with contextlib.suppress(FileNotFoundError):
                        dst.unlink()
                    done.append(name)
            except OSError as exc:
                self.log(f"could not put back the previous {name} ({exc})", "WARN")
        auto = info.get("autostart") or {}
        if auto.get("file"):
            try:
                target, bak = Path(auto["file"]), Path(auto.get("backup") or "")
                if auto.get("backup") and bak.is_file():
                    _atomic_write_bytes(target, bak.read_bytes())
                    bak.unlink()
                    done.append("start-at-login entry")
                    if auto.get("kind") == "schtasks" and control:
                        runner = getattr(self._restarter, "runner", run_cmd)
                        out = runner(["schtasks", "/Create", "/TN", auto.get("task") or WINDOWS_TASK, "/XML",
                                      str(target), "/F"], timeout=60)
                        if out.returncode != 0:
                            self.log(f"previous scheduled task not registered again: {_tail(out.stderr or out.stdout)}",
                                     "WARN")
            except (OSError, subprocess.SubprocessError) as exc:
                self.log(f"could not put back the previous start-at-login entry ({exc})", "WARN")
        if done:
            self.log(f"previous {', '.join(done)} put back")
        self._support_backups = {}
        return done

    def _drop_support_backups(self) -> None:
        info = self._support_backups or {}
        for bak in list((info.get("files") or {}).values()) + [(info.get("autostart") or {}).get("backup") or ""]:
            if bak:
                with contextlib.suppress(OSError):
                    Path(bak).unlink()
        self._support_backups = {}

    def _release_installer(self, tag: str):
        path = self.layout.release_dir(tag) / "installer" / "install.py"
        if not path.is_file():
            self.log(f"{tag} has no installer/install.py; the start-at-login entry is left as it is")
            return None
        try:
            return _load_module_isolated(path, f"scalefox_release_installer_{re.sub(r'[^0-9A-Za-z]', '_', tag)}")
        except Exception as exc:  # noqa: BLE001 - a broken installer file must not stop the update
            self.log(f"{tag}'s install.py could not be loaded ({type(exc).__name__}: {exc}); the start-at-login "
                     "entry is left as it is", "WARN")
            return None

    def _refresh_autostart(self, tag: str) -> None:
        """Re-register the start-at-login entry when the new release's installer would write a different one (the
        same functions install.py uses). Only for the entry this update restarts the launcher through."""
        restarter = self._restarter
        if isinstance(restarter, TaskSchedulerRestarter):
            self._refresh_task(tag, restarter)
        elif isinstance(restarter, LaunchAgentRestarter):
            self._refresh_plist(tag, restarter)

    def _task_python(self, old_xml: str) -> Path:
        """Interpreter for the task: python.exe when Smart App Control is on (it blocks pythonw.exe), else the one
        the registered task already uses when it is the launcher-venv's, else the installer's probe rule."""
        scripts = self.layout.home / "launcher-venv" / "Scripts"
        if _smart_app_control_on():
            return scripts / "python.exe"
        m = re.search(r"<Command>\s*\"?([^<\"]+?)\"?\s*</Command>", old_xml or "")
        if m:
            from xml.sax.saxutils import unescape
            cmd = unescape(m.group(1).strip())
            norm = lambda p: str(p).replace("\\", "/").lower().rstrip("/")  # noqa: E731
            name = cmd.replace("\\", "/").rsplit("/", 1)[-1].lower()
            if name in ("python.exe", "pythonw.exe") and norm(cmd).rsplit("/", 1)[0] == norm(scripts):
                return scripts / name
        return DirectLauncherRestarter(self.layout, log=self.log)._launcher_python_for_start()

    def _refresh_task(self, tag: str, restarter: "TaskSchedulerRestarter") -> None:
        inst = self._release_installer(tag)
        if inst is None:
            return
        lay = self.layout
        xml_path = lay.home / "scalefox-task.xml"  # what install.py registered last (UTF-16)
        old_raw = xml_path.read_bytes() if xml_path.is_file() else None
        old_text = _decode_xml(old_raw)
        want = inst.windows_task_xml(str(self._task_python(old_text)), str(lay.home / "launcher.py"), str(lay.home),
                                     inst.windows_user(), data_root=str(lay.data))
        if old_text is not None and _norm_xml(old_text) == _norm_xml(want):
            self.log("start-at-login task unchanged")
            return
        bak = lay.home / "scalefox-task.xml.pre-update"
        if old_raw is not None:
            _atomic_write_bytes(bak, old_raw)
        else:  # no copy on disk: keep what Task Scheduler has now, so a rollback can register it again
            q = restarter.runner(["schtasks", "/Query", "/TN", restarter.task, "/XML"], timeout=60)
            if q.returncode == 0 and "<Task" in (q.stdout or ""):
                _atomic_write_bytes(bak, (q.stdout or "").encode("utf-16"))
        _atomic_write_bytes(xml_path, want.encode("utf-16"))
        out = restarter.runner(["schtasks", "/Create", "/TN", restarter.task, "/XML", str(xml_path), "/F"], timeout=60)
        if out.returncode != 0:
            self.log(f"scheduled task {restarter.task} not re-registered ({_tail(out.stderr or out.stdout)}); the "
                     "current one is kept", "WARN")
            if old_raw is not None:
                _atomic_write_bytes(xml_path, old_raw)
            with contextlib.suppress(OSError):
                bak.unlink()
            return
        self._support_backups["autostart"] = {"kind": "schtasks", "task": restarter.task, "file": str(xml_path),
                                              "backup": str(bak) if bak.is_file() else ""}
        self.log(f"start-at-login task {restarter.task} registered again from {tag} (its definition changed)")

    def _refresh_plist(self, tag: str, restarter: "LaunchAgentRestarter") -> None:
        plist = Path(restarter.plist)
        if not plist.is_file():
            return
        inst = self._release_installer(tag)
        if inst is None:
            return
        lay = self.layout
        want = plistlib.dumps(inst.launchagent_plist(str(lay._python_in(lay.home / "launcher-venv")),
                                                     str(lay.home / "launcher.py"), str(lay.home), str(lay.data),
                                                     label=restarter.label))
        old = plist.read_bytes()
        if old == want:
            self.log("start-at-login LaunchAgent unchanged")
            return
        bak = lay.home / "launchagent.plist.pre-update"  # not in LaunchAgents/: launchd must never load it
        _atomic_write_bytes(bak, old)
        _atomic_write_bytes(plist, want)
        self._support_backups["autostart"] = {"kind": "launchd", "file": str(plist), "backup": str(bak)}
        self.log(f"start-at-login LaunchAgent {restarter.label} rewritten from {tag} (its definition changed)")

    # ---------------------------------------------------------------- switch-pending marker (G3)
    def read_pending(self) -> Optional[dict]:
        data = _read_json(self.layout.pending_file, None)
        return data if isinstance(data, dict) and data.get("to") else None

    def _write_pending(self, phase: str, **extra) -> None:
        ctx = self._ctx
        data = {"schema": 1, "action": "update", "from": ctx.get("from"), "to": ctx.get("to"),
                "previous": ctx.get("previous"), "backup": str(ctx.get("backup") or ""), "phase": phase,
                "pid": os.getpid(), "updater": str(Path(__file__).resolve()), "port": self.layout.port,
                "support_backups": self._support_backups or {},
                "started_at": self._status.get("started_at"), "updated_at": time.strftime("%Y-%m-%d %H:%M:%S")}
        data.update(extra)
        _atomic_write(self.layout.pending_file, json.dumps(data, indent=1))

    def _clear_pending(self) -> None:
        with contextlib.suppress(FileNotFoundError):
            _retry_os(self.layout.pending_file.unlink)

    def _pending_finish(self, pending: dict) -> str:
        """The new version runs and is healthy: record it as installed (as a successful update does)."""
        to, frm = pending.get("to"), pending.get("from")
        self._support_backups = pending.get("support_backups") or {}
        self._save_state(to, frm)
        self._clear_pending()
        self._drop_support_backups()
        with contextlib.suppress(Exception):
            self._self_update_updater(to)
        with contextlib.suppress(Exception):
            self.prune_releases(keep=(to, frm))
        self.log(f"finished the interrupted update {frm} -> {to}: {to} is running and healthy")
        return f"{to} is running and healthy; the update was finished"

    def _pending_restore(self, pending: dict, control: bool) -> List[str]:
        """Undo an interrupted update. The app must be stopped. Old version back in `current`, old launcher/autostart
        files back, and the data backup restored when the new version may have run on the data."""
        lay = self.layout
        frm, to, phase = pending.get("from"), pending.get("to"), pending.get("phase")
        cur = lay.current_tag()
        notes: List[str] = []
        new_may_have_run = cur == to or phase == "recovering"
        if frm and cur != frm:
            if not lay.release_dir(frm).is_dir():
                raise UpdateError("pending", f"the files of {frm} are no longer on this computer; run the installer "
                                             "again to repair")
            lay.set_current(frm)
            notes.append(f"switched back to {frm}")
        if frm:
            _atomic_write(lay.version_file, frm + "\n")
        self._support_backups = pending.get("support_backups") or {}
        if self._restore_support_files(control=control):
            notes.append("previous launcher files put back")
        backup = Path(pending.get("backup") or "")
        if new_may_have_run and pending.get("backup") and backup.is_dir():
            info = restore_backup(lay, backup, self.log)
            notes.append(f"data restored from {backup.name}" + (
                f" ({len(info['moved_aside'])} files the new version wrote kept in {Path(info['quarantine']).name})"
                if info["moved_aside"] else ""))
        elif new_may_have_run:
            notes.append(f"data NOT restored: the backup {pending.get('backup') or '(none)'} is missing")
        self._clear_pending()
        if to and to not in (frm, pending.get("previous")):
            self._discard(to, keep=(frm, pending.get("previous")))
        self.log(f"interrupted update {frm} -> {to} undone: " + "; ".join(notes or ["nothing had changed"]))
        return notes

    def _resolve_pending_controlled(self, pending: dict) -> Tuple[bool, str]:
        """An updater that holds the lock found a marker left by an update that was killed half way (or by the new
        release's updater that stopped without a result). Finish it when the new version runs healthy, else undo it:
        stop the app, old version + data back, start the old version. Returns (ok, what was done)."""
        lay = self.layout
        frm, to, phase = pending.get("from"), pending.get("to"), pending.get("phase")
        cur = lay.current_tag()
        self.log(f"unfinished update found: {frm} -> {to}, stopped at '{phase}' (pid {pending.get('pid')}); "
                 f"running now: {cur}", "WARN")
        if cur == to and phase == "switched":
            ok, _detail = wait_health(lay.port, 15, expect_version=to)
            if ok:
                return True, self._pending_finish(pending)
        if phase == "stopping" and cur != to:
            self._clear_pending()
            note = f"the update to {to} had stopped before the switch; {cur} was not changed"
            if cur and not port_open(lay.port):
                try:
                    self._start_live(cur)
                    note += f"; {cur} is running again"
                except UpdateError as exc:
                    return False, note + f"; {cur} did not start: {exc.reason}"
            return True, note
        notes, ok = [], True
        try:
            self._stop_live()
        except UpdateError as exc:
            return False, f"could not stop the running app to undo the update to {to}: {exc.reason}"
        try:
            notes += self._pending_restore(pending, control=True)
        except (UpdateError, OSError) as exc:
            ok = False
            notes.append(f"undo FAILED: {getattr(exc, 'reason', exc)}")
        back = lay.current_tag()
        if back:
            try:
                self._start_live(back)
                notes.append(f"{back} is running again")
            except UpdateError as exc:
                ok = False
                notes.append(f"{back} did not come back: {exc.reason}")
        return ok, "; ".join(notes)

    def _resolve_stale_pending(self) -> None:
        """Start of an update (lock held): an earlier update that was killed half way is finished or undone first."""
        pending = self.read_pending()
        if pending is None:
            return
        if _pid_runs_updater(int(pending.get("pid") or 0)):
            raise Refused("pending", f"an earlier update (pid {pending.get('pid')}) is still finishing; wait for it")
        ok, what = self._resolve_pending_controlled(pending)
        self.log(f"earlier unfinished update: {what}", "INFO" if ok else "ERROR")
        if not ok:
            raise UpdateError("pending", f"an earlier update did not finish and could not be undone ({what})")

    # ---------------------------------------------------------------- plain words for the client (G4)
    @staticmethod
    def _repair_hint(windows: bool) -> str:
        if windows:
            return f"repair it with Scalefox-Setup.bat from {SETUP_BAT_URL}"
        return "repair it by running the Scalefox installer again"

    def _not_installed(self, exc: UpdateError, current: Optional[str], target: str) -> UpdateError:
        """A failure before the switch, as the person reads it: not installed, running version unchanged, data not
        touched, what to do. The exact technical cause stays in `reason` after the plain text (and in update.log)."""
        technical = exc.reason + "; the running version was not touched"
        running = f"Scalefox {current}" if current else "The installed Scalefox"
        unchanged = (f"{running} is still running, unchanged, and your data was not touched.")
        if exc.step == "selftest":
            plain = (f"The update to {target} was not installed: it failed its safety check (self-test) on this "
                     f"computer. {unchanged} This is a problem on our side, not on your computer. Please press "
                     f"\"Send logs to developer\" so we can fix it. If Scalefox does not work, "
                     f"{self._repair_hint(self.layout.windows)}.")
        elif exc.step == "install":
            plain = (f"The update to {target} was not installed: its Python packages could not be installed. "
                     f"{unchanged} Check the internet connection and press Update again later; if it keeps failing, "
                     "press \"Send logs to developer\".")
        elif exc.step == "fetch" and isinstance(exc, ChecksumError):
            plain = (f"The update to {target} was not installed: the downloaded file did not match the checksum "
                     f"published with the release (a damaged or changed download). {unchanged} Press Update again "
                     "later; if it keeps failing, press \"Send logs to developer\".")
        elif exc.step == "fetch":
            plain = (f"The update to {target} was not installed: it could not be downloaded. {unchanged} Press "
                     "Update again later.")
        else:
            plain = f"The update to {target} was not installed. {unchanged}"
        self.log(f"{exc.step} of {target} failed: {technical}", "ERROR")
        err = UpdateError(exc.step, f"{plain}\n\nTechnical detail (for the developer): {technical}")
        err.user_message, err.detail = plain, technical  # type: ignore[attr-defined]
        return err

    # ---------------------------------------------------------------- apply
    def apply(self, target_tag: Optional[str] = None, allow_prerelease: bool = False) -> dict:
        self._t0 = time.time()
        self._status = {"action": "update", "pid": os.getpid(), "started_at": time.strftime("%Y-%m-%d %H:%M:%S")}
        self._ctx = {"phase": "prepare"}
        result = {"ok": False, "action": "update", "changed": False, "refused": False, "rolled_back": False,
                  "from": None, "to": target_tag, "step": "", "reason": "", "backup": "", "recovery": ""}
        return self._locked_run(lambda: self._apply_locked(target_tag, allow_prerelease, result), result, "Update")

    def _locked_run(self, fn: Callable[[], dict], result: dict, what: str, lock_held: bool = False) -> dict:
        """Run `fn` under update.lock and ALWAYS end with a final status + RESULT line (G2): an unexpected error
        (antivirus holding a folder, disk full, a bug) is logged with its traceback and, if the switch had already
        happened, rolled back like a failed health check."""
        lock = None
        try:
            if not lock_held:
                lock = FileLock(self.layout.lock_file).acquire(wait=2.0)
            return self._finish(fn())
        except Refused as exc:
            result.update(refused=True, step=exc.step, reason=exc.reason,
                          message=f"{what} not started: {exc.reason}.")
            return self._finish(result)
        except UpdateError as exc:
            result.update(step=exc.step, reason=exc.reason, message=getattr(exc, "user_message", "") or
                          f"{what} failed at {exc.step}: {exc.reason}.")
            if getattr(exc, "detail", ""):
                result.update(detail=exc.detail, user_message=exc.user_message)  # type: ignore[attr-defined]
            return self._finish(result)
        except (Exception, KeyboardInterrupt) as exc:  # noqa: BLE001 - G2: never end without a final status
            self._unexpected(exc, result, what)
            return self._finish(result)
        finally:
            for held in (lock, self._own_lock):
                if held is not None:
                    with contextlib.suppress(Exception):
                        held.release()
            self._own_lock = None

    def _unexpected(self, exc: BaseException, result: dict, what: str) -> None:
        tb = traceback.format_exc()
        step = self._status.get("step") or "unexpected"
        reason = f"unexpected error {type(exc).__name__}: {exc}"
        self.log(f"{what.lower()} stopped by an unexpected error at step '{step}': {type(exc).__name__}: {exc}\n{tb}",
                 "ERROR")
        result.update(step=step, reason=reason, detail=tb[-4000:])
        ctx = self._ctx or {}
        phase, frm, to, backup = ctx.get("phase"), ctx.get("from"), ctx.get("to"), ctx.get("backup")
        keep = (frm, ctx.get("previous"))
        try:
            if what != "Update":
                result["message"] = f"{what} failed at {step}: {reason}. Details are in update.log."
                if self.layout.current_tag() and not port_open(self.layout.port):
                    self._start_live(self.layout.current_tag())
                return
            if phase == "switched":
                self._recover(frm, Path(backup) if backup else None, result)
                with contextlib.suppress(Exception):
                    self._discard(to, keep=keep)
            elif phase == "stopping":
                notes = []
                if frm:
                    try:
                        self._start_live(frm)
                        notes.append(f"{frm} is running")
                    except (UpdateError, OSError) as exc2:
                        notes.append(f"{frm} is not answering: {getattr(exc2, 'reason', exc2)}")
                with contextlib.suppress(Exception):
                    self._clear_pending()
                with contextlib.suppress(Exception):
                    self._discard(to, keep=keep)
                result.update(rolled_back=True, recovery="; ".join(notes),
                              message=f"Update to {to} not done ({reason}). Nothing was switched and the data was "
                                      "not touched; " + "; ".join(notes) + ". Details are in update.log.")
            elif phase == "done":
                result.update(ok=True, changed=True, message=f"Updated {frm or 'nothing'} -> {to}; a clean-up step "
                                                             f"afterwards failed ({reason}). Details are in update.log.")
            elif phase in ("fetch", "install", "handover"):
                pending = self.read_pending() if phase == "handover" else None
                if pending is not None:
                    ok, note = self._resolve_pending_controlled(pending)
                    result.update(rolled_back=ok, recovery=note,
                                  message=f"Update to {to} failed ({reason}): " + note + ". Details are in update.log.")
                else:
                    with contextlib.suppress(Exception):
                        self._discard(to, keep=keep)
                    running = f"Scalefox {frm}" if frm else "The installed Scalefox"
                    result.update(message=f"The update to {to} was not installed ({reason}). {running} is still "
                                          "running, unchanged, and your data was not touched. Details are in "
                                          "update.log.")
            else:
                result["message"] = (f"{what} failed at {step} ({reason}). Nothing was changed. Details are in "
                                     "update.log.")
        except BaseException as exc2:  # noqa: BLE001 - the final status must still be written
            self.log(f"handling the unexpected error failed too: {type(exc2).__name__}: {exc2}", "ERROR")
            result.setdefault("message", f"{what} failed at {step}: {reason}. Details are in update.log.")
        result.setdefault("message", f"{what} failed at {step}: {reason}. Details are in update.log.")

    def _apply_locked(self, target_tag, allow_prerelease, result) -> dict:
        lay = self.layout
        self._resolve_stale_pending()  # G3: an earlier update killed half way is finished or undone first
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
        self._ensure_idle(wait=self.busy_wait)
        self._check_disk()
        self._progress("backup", 20, "backing up the data folder (Chrome profiles are listed, not copied)")
        backup = make_backup(lay, current, target, self.log)
        result["backup"] = str(backup)
        prune_backups(lay, self.keep_backups, self.log)
        self._ctx.update({"phase": "fetch", "from": current, "to": target, "previous": previous, "backup": backup})
        try:
            self._progress("fetch", 35, f"downloading {target}")
            self._fetch(target)
        except UpdateError as exc:
            self._discard(target, keep=(current, previous))
            raise self._not_installed(exc, current, target) from exc
        handed = self._handover(target, current, previous, backup, result)
        if handed is not None:
            return handed
        return self._install_and_switch(target, current, previous, backup, result)

    # ---------------------------------------------------------------- hand-over to the new updater (G1)
    def _handover_refusal(self, script: Path) -> str:
        """'' when the new release's updater can take over, else why it is not used."""
        if self.handover is False or (self.handover is None and os.environ.get(HANDOVER_ENV, "1") == "0"):
            return "hand-over switched off"
        if not script.is_file():
            return "the release has no updater/update.py"
        try:
            text = script.read_text(encoding="utf-8")
        except (OSError, ValueError) as exc:
            return f"its update.py cannot be read ({exc})"
        if not re.search(rf"^HANDOVER_API\s*=\s*{HANDOVER_API}\b", text, re.M):
            return f"its update.py does not speak hand-over API {HANDOVER_API}"
        try:
            compile(text, str(script), "exec")
        except (SyntaxError, ValueError) as exc:
            return f"its update.py does not compile ({exc})"
        return ""

    def _handover(self, target: str, current: Optional[str], previous: Optional[str], backup: Path,
                  result: dict) -> Optional[dict]:
        """Run the NEW release's updater for install -> self-test -> switch -> health (-> rollback). None = it did not
        take over (missing / incompatible / could not start): the caller installs with this updater instead."""
        lay = self.layout
        script = lay.release_dir(target) / "updater" / "update.py"
        why = self._handover_refusal(script)
        if why:
            self.log(f"{target}: {why}; this updater installs it")
            return None
        hfile = lay.handover_file
        with contextlib.suppress(OSError):
            hfile.unlink()
        python = self.handover_python or sys.executable
        cmd = [python, str(script), "--continue-update", "--tag", target, "--backup", str(backup),
               "--from-tag", current or "", "--previous", previous or "", "--lock-held-by", str(os.getpid()),
               "--handover-file", str(hfile), "--port", str(lay.port), "--json", "--quiet"]
        env = _clean_env({"SCALEFOX_HOME": str(lay.home), "SCALEFOX_DATA_DIR": str(lay.data),
                          "SCALEFOX_PORT": str(lay.port), "PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8",
                          "PYTHONDONTWRITEBYTECODE": "1"})
        try:  # the new updater may not be our direct child on Windows (venv launcher): it proves the lock is ours
            env[HANDOVER_TOKEN_ENV] = write_handover_token(FileLock(lay.lock_file).info_path)
        except OSError as exc:
            self.log(f"could not write the hand-over token ({exc}); the new updater relies on its parent pid", "WARN")
        self._ctx["phase"] = "handover"
        self._progress("install", 45, f"handing over to the updater of {target}")
        try:
            out = self.handover_runner(cmd, env=env, cwd=str(lay.home))
            rc, stdout, stderr = out.returncode, out.stdout or "", out.stderr or ""
        except Exception as exc:  # noqa: BLE001 - e.g. the interpreter cannot be started
            rc, stdout, stderr = None, "", f"{type(exc).__name__}: {exc}"
        accepted = _read_json(hfile, {}) or {}
        took_over = isinstance(accepted, dict) and accepted.get("tag") == target and \
            accepted.get("api") == HANDOVER_API
        with contextlib.suppress(OSError):
            hfile.unlink()
        child = _parse_json_result(stdout)
        if child and child.get("refused") and child.get("step") == "lock" and not child.get("changed"):
            # 29 Dec 2026: the new updater did not recognise update.lock as ours (it holds nothing, changed nothing):
            # this updater installs the release itself instead of failing the update
            self.log(f"the updater of {target} did not recognise this updater's lock ({child.get('reason')}); "
                     f"this updater installs {target} itself", "WARN")
            self._ctx["phase"] = "fetch"
            return None
        if child and child.get("action") == "update" and "ok" in child:
            self.log(f"the updater of {target} did the update (exit {rc})")
            child.setdefault("backup", str(backup))
            result.clear()
            result.update(child, _adopted=True)
            return result
        if not took_over:
            self.log(f"the updater of {target} did not start (exit {rc}: {_tail(stderr, 6) or 'no output'}); "
                     f"this updater installs {target} itself", "WARN")
            self._ctx["phase"] = "fetch"
            return None
        self.log(f"the updater of {target} stopped without a result (exit {rc}): {_tail(stderr, 20)}", "ERROR")
        result.update(step="handover", reason=f"the updater of {target} stopped unexpectedly (exit {rc})")
        pending = self.read_pending()
        if pending is not None and pending.get("to") == target:
            ok, note = self._resolve_pending_controlled(pending)
            result.update(rolled_back=ok, recovery=note,
                          message=f"Update to {target} failed: its updater stopped unexpectedly. " + note + ".")
        elif lay.current_tag() == target and self._state().get("current") == target:
            result.update(ok=True, changed=True, step="", reason="",
                          message=f"Updated {current or 'nothing'} -> {target}. Your data was backed up to "
                                  f"{Path(backup).name}.")
        else:
            self._discard(target, keep=(current, previous))
            running = f"Scalefox {current}" if current else "The installed Scalefox"
            result.update(message=f"The update to {target} was not installed: its updater stopped unexpectedly. "
                                  f"{running} is still running, unchanged, and your data was not touched. Details "
                                  "are in update.log.")
        self._ctx["phase"] = "recovered"
        return result

    def continue_update(self, tag: str, current: Optional[str], previous: Optional[str], backup,
                        lock_owner: Optional[int] = None, handover_file: Optional[str] = None) -> dict:
        """Stage 2, run by the NEW release's update.py (`--continue-update`): the installed updater has checked,
        backed up and fetched `tag` and holds update.lock (pid `lock_owner`); do the rest."""
        self._t0 = time.time()
        now = time.strftime("%Y-%m-%d %H:%M:%S")
        self._status = {"action": "update", "pid": os.getpid(), "started_at": now, "from": current, "to": tag,
                        "stage": "new-updater"}
        self._ctx = {"phase": "install", "from": current, "to": tag, "previous": previous,
                     "backup": Path(backup) if backup else None}
        result = {"ok": False, "action": "update", "changed": False, "refused": False, "rolled_back": False,
                  "from": current, "to": tag, "step": "", "reason": "", "backup": str(backup or ""), "recovery": "",
                  "updater": "new"}
        if handover_file:
            with contextlib.suppress(OSError):
                _atomic_write(Path(handover_file), json.dumps({"api": HANDOVER_API, "tag": tag, "pid": os.getpid(),
                                                               "accepted_at": now}))
        self.log(f"the updater of {tag} takes over the update {current or 'nothing'} -> {tag} (from pid {lock_owner})")
        self._lock_owner = lock_owner
        held = _parent_alive(lock_owner, FileLock(self.layout.lock_file).info_path)
        return self._locked_run(lambda: self._continue_locked(tag, current, previous, backup, result), result,
                                "Update", lock_held=held)

    def _continue_locked(self, tag, current, previous, backup, result) -> dict:
        if parse_tag(tag or "") is None:
            raise UpdateError("check", f"{tag!r} is not a release tag (expected vX.Y.Z)")
        if not self.layout.release_dir(tag).is_dir():
            raise UpdateError("fetch", f"{tag} was not fetched into {self.layout.releases}")
        backup = Path(backup) if backup else None
        man = _read_json(backup / "manifest.json", {}) if backup else {}
        if not isinstance(man, dict) or man.get("created_by") != BACKUP_MARK:
            raise UpdateError("backup", f"the data backup {backup} is missing")
        return self._install_and_switch(tag, current, previous, backup, result)

    def _check_parent_lock(self) -> None:
        """Stage 2, just before stopping the app: the installed updater that holds update.lock must still be there;
        if it is gone, take the lock ourselves (never switch while another update may run)."""
        if self._lock_owner is None or self._own_lock is not None or \
                _parent_alive(self._lock_owner, FileLock(self.layout.lock_file).info_path):
            return
        self.log(f"the updater that started this one (pid {self._lock_owner}) is gone; taking update.lock", "WARN")
        self._own_lock = FileLock(self.layout.lock_file).acquire(wait=0.0)

    # ---------------------------------------------------------------- install, self-test, switch
    def _install_and_switch(self, target: str, current: Optional[str], previous: Optional[str], backup: Path,
                            result: dict) -> dict:
        lay = self.layout
        self._ctx.update({"phase": "install", "from": current, "to": target, "previous": previous, "backup": backup})
        try:
            self._progress("install", 50, f"creating venv-{target} and installing pinned packages")
            python = self._install(target)
            self._progress("selftest", 65, f"self-testing {target}")
            self.self_test(target, python, backup)
            self._progress("busy", 85, "checking again that no order started meanwhile")
            self._ensure_idle()
            self._check_parent_lock()
        except UpdateError as exc:
            self._discard(target, keep=(current, previous))
            if isinstance(exc, Refused):
                raise type(exc)(exc.step, exc.reason + "; the running version was not touched") from exc
            raise self._not_installed(exc, current, target) from exc
        self._support_backups = {}
        self._write_pending("stopping")  # G3: from here on an interrupted update is finished or undone later
        self._ctx["phase"] = "stopping"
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
            self._clear_pending()
            self._ctx["phase"] = "recovered"
            result.update(rolled_back=True, recovery="; ".join(notes),
                          message=f"Update to {target} not done: {exc.reason}. Nothing was switched and the data "
                                  f"was not touched; " + "; ".join(notes) + ".")
            return result
        self._write_pending("switched")
        self._ctx["phase"] = "switched"
        try:
            self._swap_support_files(target)
            lay.set_current(target)
            base, hard = self._health_timeouts()
            self._progress("health", 92, f"waiting up to {int(base)} s (up to {int(hard)} s while the app is still "
                                         f"starting) for /health on port {lay.port}")
            self._start_live(target)
        except UpdateError as exc:
            result.update(step=exc.step, reason=exc.reason)
            self._recover(current, backup, result)
            self._discard(target, keep=(current, previous))
            self._ctx["phase"] = "recovered"
            return result
        self._ctx["phase"] = "done"
        self._save_state(target, current)
        self._clear_pending()
        self._drop_support_backups()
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

    def _recover(self, old_tag: Optional[str], backup: Optional[Path], result: dict) -> None:
        """After a failed switch: stop the new app, switch back, old launcher files back, restore data, start the old
        version. Every step is guarded (G2): an unexpected error in one step is noted and the next is still tried."""
        notes, ok = [], True
        self.log(f"RECOVERING: {result['step']}: {result['reason']}", "ERROR")
        with contextlib.suppress(Exception):
            self._write_pending("recovering")
        self._progress("recover", 95, f"update failed ({result['reason']}); going back to {old_tag}")
        try:
            self._stop_live()
        except Exception as exc:  # noqa: BLE001
            ok = False
            notes.append(f"could not stop the new version: {getattr(exc, 'reason', exc)}")
        try:
            self.layout.set_current(old_tag)
        except Exception as exc:  # noqa: BLE001
            ok = False
            notes.append(f"could not switch back to {old_tag}: {exc}")
        with contextlib.suppress(Exception):
            self._restore_support_files(control=True)
        if ok and backup is not None:
            try:
                info = restore_backup(self.layout, backup, self.log)
                notes.append(f"data restored from {backup.name}" +
                             (f" ({len(info['moved_aside'])} new files kept in {Path(info['quarantine']).name})"
                              if info["moved_aside"] else ""))
            except Exception as exc:  # noqa: BLE001
                ok = False
                notes.append(f"data restore FAILED: {getattr(exc, 'reason', exc)} (backup kept at {backup})")
        elif backup is not None:
            notes.append(f"data NOT restored because the new version may still be running (backup at {backup})")
        if old_tag:
            try:
                self._start_live(old_tag)
                notes.append(f"{old_tag} is running again")
            except Exception as exc:  # noqa: BLE001
                ok = False
                notes.append(f"{old_tag} did not come back: {getattr(exc, 'reason', exc)}")
        if ok:
            with contextlib.suppress(Exception):
                self._clear_pending()
        else:  # kept: the launcher's next start (or the next update) tries the undo again
            with contextlib.suppress(Exception):
                self._write_pending("recovering", recovery_notes=notes)
        result.update(rolled_back=ok, recovery="; ".join(notes),
                      message=f"Update to {result['to']} failed at {result['step']}: {result['reason']}. " +
                              ("Rolled back: " if ok else "ROLLBACK INCOMPLETE: ") + "; ".join(notes) + ".")

    # ---------------------------------------------------------------- pending marker CLI (used by the launcher)
    def finish_pending(self) -> dict:
        """`--finish-pending`: the launcher started the new version after an interrupted update and it is healthy."""
        return self._pending_cli("finish")

    def restore_pending(self) -> dict:
        """`--restore-pending`: the launcher found an interrupted update it cannot finish; it has NOT started the app.
        Old version back, data restored when the new version may have run. Never starts or stops anything."""
        return self._pending_cli("restore")

    def _pending_cli(self, mode: str) -> dict:
        self._t0 = time.time()
        self._status = {"action": "update", "pid": os.getpid(), "started_at": time.strftime("%Y-%m-%d %H:%M:%S"),
                        "stage": f"{mode}-pending"}
        self._ctx = {"phase": "pending"}
        result = {"ok": False, "action": "update", "changed": False, "refused": False, "rolled_back": False,
                  "from": None, "to": None, "step": "pending", "reason": "", "recovery": ""}

        def run() -> dict:
            pending = self.read_pending()
            if pending is None:
                result.update(ok=True, message="No unfinished update.")
                return result
            frm, to = pending.get("from"), pending.get("to")
            result.update({"from": frm, "to": to})
            self._status.update({"from": frm, "to": to})
            if _pid_runs_updater(int(pending.get("pid") or 0)):
                raise Refused("pending", f"the update (pid {pending.get('pid')}) is still running")
            if mode == "finish":
                if self.layout.current_tag() != to:
                    raise UpdateError("pending", f"{to} is not the current version; nothing to finish")
                ok, detail = wait_health(self.layout.port, 30, expect_version=to)
                if not ok:
                    raise UpdateError("health", detail)
                note = self._pending_finish(pending)
                result.update(ok=True, changed=True, step="", recovery=note,
                              message=f"Updated {frm or 'nothing'} -> {to} (finished after an interruption).")
                return result
            if port_open(self.layout.port):
                raise Refused("pending", f"something answers on port {self.layout.port}; stop Scalefox first")
            notes = self._pending_restore(pending, control=False)
            back = self.layout.current_tag()
            text = (f"The update to {to} was interrupted and has been undone: " +
                    "; ".join(notes or ["nothing had changed"]) + f". Scalefox {back} starts again.")
            result.update(rolled_back=True, recovery="; ".join(notes), reason=text, message=text)
            return result

        return self._locked_run(run, result, "Update")

    # ---------------------------------------------------------------- rollback
    def rollback(self) -> dict:
        self._t0 = time.time()
        self._status = {"action": "rollback", "pid": os.getpid(), "started_at": time.strftime("%Y-%m-%d %H:%M:%S")}
        self._ctx = {"phase": "rollback"}
        result = {"ok": False, "action": "rollback", "changed": False, "refused": False, "rolled_back": False,
                  "from": None, "to": None, "step": "", "reason": "", "recovery": ""}
        return self._locked_run(lambda: self._rollback_locked(result), result, "Rollback")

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
    # G1 stage 2 (run by the installed updater, never by hand) and G3 (run by the launcher at its start)
    mode.add_argument("--continue-update", action="store_true", help=argparse.SUPPRESS)
    mode.add_argument("--finish-pending", action="store_true", help=argparse.SUPPRESS)
    mode.add_argument("--restore-pending", action="store_true", help=argparse.SUPPRESS)
    ap.add_argument("--backup", help=argparse.SUPPRESS)
    ap.add_argument("--from-tag", default="", help=argparse.SUPPRESS)
    ap.add_argument("--previous", default="", help=argparse.SUPPRESS)
    ap.add_argument("--handover-file", help=argparse.SUPPRESS)
    ap.add_argument("--lock-held-by", type=int, help=argparse.SUPPRESS)
    ap.add_argument("--repo", help="GitHub owner/name, or a local git repo path (tests / offline mirror)")
    ap.add_argument("--from-folder", help="update from this unzipped Scalefox release folder (no internet needed)")
    ap.add_argument("--wait-busy", type=float, default=0, metavar="SECONDS",
                    help="if an order is running, wait up to this long for it to finish instead of refusing")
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
        if a.from_folder and a.repo:
            raise UpdateError("check", "use --from-folder or --repo, not both")
        source = LocalFolderSource(a.from_folder) if a.from_folder else make_source(a.repo)
        up = Updater(layout=Layout(port=a.port), source=source, echo=not a.quiet and not a.json,
                     busy_wait=max(0.0, a.wait_busy))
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
    if a.continue_update:
        res = up.continue_update(a.tag, a.from_tag or None, a.previous or None, a.backup,
                                 lock_owner=a.lock_held_by, handover_file=a.handover_file)
    elif a.finish_pending:
        res = up.finish_pending()
    elif a.restore_pending:
        res = up.restore_pending()
    elif a.apply:
        res = up.apply(target_tag=a.tag, allow_prerelease=a.allow_prerelease)
    else:
        res = up.rollback()
    show(res, res.get("message", ""))
    if res["ok"] or (a.restore_pending and res.get("rolled_back")):  # the launcher reads 0 as "undone"
        return EXIT_OK
    if res.get("refused"):
        return EXIT_REFUSED
    if res.get("step") in ("switch", "health", "restart") and not res.get("rolled_back"):
        return EXIT_BROKEN
    return EXIT_FAILED


if __name__ == "__main__":
    sys.exit(main())
