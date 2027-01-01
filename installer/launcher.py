#!/usr/bin/env python3
"""Scalefox launcher: keeps the local Scalefox app running on this computer.

Started at login (macOS LaunchAgent ``in.scalefox.user`` / Windows scheduled task ``Scalefox`` / Linux systemd
user unit ``scalefox.service``, or an XDG autostart entry where systemd --user is missing) or by the installer.
What it does:

* sets the app environment (waitress on 127.0.0.1:<port>, data paths -> the data root,
  FRONTEND_DIST_DIR -> the release's prebuilt ``frontend-dist/``),
* starts the app from the ``current`` release with that release's venv (``venv-<tag>``, fallback ``venv/``),
* checks ``GET /health`` every 60 s and restarts the app on crash or hang, with backoff,
* keeps the computer awake while it is on mains (AC) power (macOS caffeinate, Windows SetThreadExecutionState,
  Linux systemd-inhibit),
* writes a rotated log to ``<data root>/logs/launcher.log``,
* allows only one running copy (lock file in ``<data root>/run/``),
* shuts down cleanly on SIGTERM / Ctrl+C / ``launcher.py --stop``.

Standard library only (Python 3.9+). Test overrides: SCALEFOX_HOME, SCALEFOX_DATA_DIR, SCALEFOX_PORT.
"""
from __future__ import annotations

import argparse
import json
import logging
import logging.handlers
import os
import platform
import re
import signal
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Dict, List, Optional

APP_NAME = "Scalefox"
DEFAULT_PORT = 5077
HOST = "127.0.0.1"
# Folders (inside a release checkout) searched for app.py, first match wins; requirements.lock is searched in the
# release root first, then the same folders.
# MUST stay identical to APP_DIR_CANDIDATES / find_app_dir / find_lock_file in updater/update.py (a test checks).
APP_DIR_CANDIDATES = ("", "backend", "sale-fox-backend-main")
# Prebuilt dashboard inside a release (built by the release script); older checkouts only have the source tree's dist.
FRONTEND_DIST = "frontend-dist"
FRONTEND_DIST_FALLBACK = ("sale-fox-frontend-main", "dist")
# Release tags the installer accepts: plain vX.Y.Z only.
TAG_RE = re.compile(r"^v\d+\.\d+\.\d+$")
# Safe folder name check for the tag read from current.txt (written by installer or updater): path safety only.
SAFE_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")

# Timings (seconds). Each can be overridden by an env var for tests.
HEALTH_INTERVAL = 60.0          # SCALEFOX_HEALTH_INTERVAL
HEALTH_TIMEOUT = 10.0           # SCALEFOX_HEALTH_TIMEOUT
HEALTH_FAILS_BEFORE_RESTART = 3  # SCALEFOX_HEALTH_FAILS (consecutive failed checks = hang)
STARTUP_TIMEOUT = 180.0         # SCALEFOX_STARTUP_TIMEOUT (first /health must answer within this)
STARTUP_POLL = 2.0              # how often /health is polled until the first success
BACKOFF_BASE = 5.0              # SCALEFOX_BACKOFF_BASE
BACKOFF_MAX = 300.0             # SCALEFOX_BACKOFF_MAX
STABLE_AFTER = 600.0            # SCALEFOX_STABLE_AFTER (healthy this long -> backoff resets)
STOP_GRACE = 15.0               # seconds the app gets to exit after SIGTERM before it is killed
PORT_FREE_WAIT = 15.0           # Windows: how long a stopped app may keep the port before starting anyway
LOG_MAX_BYTES = 1_000_000
LOG_BACKUPS = 5
APP_LOG_MAX_BYTES = 10_000_000
APP_LOG_BACKUPS = 3

# Env vars that must not leak from the user's shell into the app (they would point at another Python).
SCRUB_ENV = ("VIRTUAL_ENV", "CONDA_PREFIX", "CONDA_DEFAULT_ENV", "PYTHONHOME", "PYTHONPATH",
             "PYTHONSTARTUP", "__PYVENV_LAUNCHER__")

# uv settings for EVERY uv call made by the installer AND the updater: Python downloads and the package cache stay
# inside the install root (removed on uninstall), only uv-managed Pythons are used (never a system/Homebrew one), and
# no user/system uv.toml is read. MUST stay identical to UV_ENV_NAMES / uv_env in updater/update.py (tests compare
# both functions on the same input).
UV_ENV_NAMES = ("UV_PYTHON_INSTALL_DIR", "UV_CACHE_DIR", "UV_NO_CONFIG", "UV_MANAGED_PYTHON", "UV_NO_PROGRESS")

log = logging.getLogger("scalefox.launcher")


# --------------------------------------------------------------------------- paths (shared with install.py)

def system_name() -> str:
    return platform.system()  # "Darwin", "Windows", "Linux"


def default_roots(system: Optional[str] = None, env: Optional[Dict[str, str]] = None):
    """Contract defaults: macOS ~/Scalefox + ~/ScalefoxData; Windows %LOCALAPPDATA%\\Scalefox(+Data)."""
    system = system or system_name()
    env = os.environ if env is None else env
    if system == "Windows":
        base = env.get("LOCALAPPDATA")
        if not base:
            base = str(PureWindowsPath(env.get("USERPROFILE") or "C:\\Users\\Default") / "AppData" / "Local")
        base_p = PureWindowsPath(base)
        return base_p / "Scalefox", base_p / "ScalefoxData"
    home = PurePosixPath(env.get("HOME") or os.path.expanduser("~"))
    return home / "Scalefox", home / "ScalefoxData"


LOCATION_NOTE = "install_path.txt"


def location_dir(system: Optional[str] = None, env: Optional[Dict[str, str]] = None):
    """Fixed folder of the location note (30 Dec 2026): Windows %LOCALAPPDATA%\\Scalefox, macOS
    ~/Library/Application Support/Scalefox, Linux $XDG_DATA_HOME/Scalefox (~/.local/share). The update scripts look
    here first, so they find an install even when it is not in the default folder. SCALEFOX_LOCATION_DIR overrides."""
    system = system or system_name()
    env = os.environ if env is None else env
    if env.get("SCALEFOX_LOCATION_DIR"):
        return Path(env["SCALEFOX_LOCATION_DIR"])
    if system == "Windows":
        return Path(str(default_roots("Windows", env)[0]))
    home = PurePosixPath(env.get("HOME") or os.path.expanduser("~"))
    if system == "Darwin":
        return Path(str(home / "Library" / "Application Support" / "Scalefox"))
    return Path(env.get("XDG_DATA_HOME") or str(home / ".local" / "share")) / "Scalefox"


def location_note_text(install_root, data_root) -> str:
    """Line 1 = the install folder (what the update scripts read); line 2 = data=<data folder>."""
    return f"{install_root}\ndata={data_root}\n"


def write_location_note(install_root, data_root, system: Optional[str] = None,
                        env: Optional[Dict[str, str]] = None) -> Optional[Path]:
    """Write <location_dir>/install_path.txt when it is missing or different. Never raises: a start must not fail
    because of the note. Returns the note path, or None when it could not be written."""
    try:
        note = location_dir(system, env) / LOCATION_NOTE
        text = location_note_text(install_root, data_root)
        try:
            if note.read_text(encoding="utf-8") == text:
                return note
        except (OSError, ValueError):
            pass
        note.parent.mkdir(parents=True, exist_ok=True)
        tmp = note.with_name(f"{LOCATION_NOTE}.{os.getpid()}.tmp")
        with open(tmp, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(text)
        os.replace(str(tmp), str(note))
        return note
    except OSError:
        return None


def read_location_note(system: Optional[str] = None, env: Optional[Dict[str, str]] = None):
    """(install_root, data_root or None) from the note, or None when there is no readable note."""
    try:
        lines = (location_dir(system, env) / LOCATION_NOTE).read_text(encoding="utf-8").splitlines()
    except (OSError, ValueError):
        return None
    if not lines or not lines[0].strip():
        return None
    data = next((ln[5:].strip() for ln in lines[1:] if ln.startswith("data=")), "") or None
    return Path(lines[0].strip()), (Path(data) if data else None)


def resolve_roots(env: Optional[Dict[str, str]] = None, system: Optional[str] = None):
    env = os.environ if env is None else env
    d_home, d_data = default_roots(system, env)
    home = env.get("SCALEFOX_HOME") or str(d_home)
    data = env.get("SCALEFOX_DATA_DIR") or str(d_data)
    return Path(home).expanduser(), Path(data).expanduser()


def venv_python(venv_dir, system: Optional[str] = None, windowed: bool = False):
    system = system or system_name()
    if system == "Windows":
        p = PureWindowsPath(str(venv_dir)) / "Scripts" / ("pythonw.exe" if windowed else "python.exe")
        return Path(str(p)) if system_name() == "Windows" else p
    return Path(venv_dir) / "bin" / "python"


def smart_app_control_on() -> bool:
    """Windows 11 Smart App Control is ON (registry VerifiedAndReputablePolicyState == 1; 0 off, 2 evaluation). It
    blocks the unsigned pythonw.exe. False on other systems and when the value cannot be read."""
    if os.name != "nt":
        return False
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SYSTEM\CurrentControlSet\Control\CI\Policy") as key:
            value, _kind = winreg.QueryValueEx(key, "VerifiedAndReputablePolicyState")
        return int(value) == 1
    except (OSError, ValueError, TypeError):
        return False


def venv_base_pythonw(venv_dir) -> Optional[Path]:
    """The base interpreter's pythonw.exe behind a Windows venv ('home' in pyvenv.cfg), or None. 28 Dec 2026 (client
    laptop, Smart App Control ON): probing the VENV's pythonw.exe starts Python's venv redirector, which shows a modal
    'Python Launcher is sorry to say ... Unable to create process' box when Windows blocks the base pythonw.exe; probing
    the base file directly just fails to start, with no box."""
    try:
        for line in (Path(str(venv_dir)) / "pyvenv.cfg").read_text(encoding="utf-8", errors="replace").splitlines():
            name, sep, value = line.partition("=")
            if sep and name.strip().lower() == "home" and value.strip():
                cand = Path(value.strip()) / "pythonw.exe"
                return cand if cand.is_file() else None
    except OSError:
        return None
    return None


def run_dir(data_root: Path) -> Path:
    return data_root / "run"


def read_settings(data_root: Path) -> dict:
    try:
        with open(data_root / "settings.json", "r", encoding="utf-8") as fh:
            data = json.load(fh)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def resolve_port(data_root: Path, env: Optional[Dict[str, str]] = None) -> int:
    env = os.environ if env is None else env
    raw = env.get("SCALEFOX_PORT") or read_settings(data_root).get("port") or DEFAULT_PORT
    try:
        port = int(raw)
    except (TypeError, ValueError):
        port = DEFAULT_PORT
    return port if 1 <= port <= 65535 else DEFAULT_PORT


def current_release(install_root: Path) -> Optional[Path]:
    """macOS: ``current`` symlink -> releases/<tag>. Windows: ``current.txt`` holds the tag."""
    link = install_root / "current"
    if link.is_symlink() or link.is_dir():
        target = link.resolve()
        return target if target.is_dir() else None
    txt = install_root / "current.txt"
    try:
        tag = txt.read_text(encoding="utf-8").strip()
    except OSError:
        return None
    if not SAFE_NAME_RE.match(tag):
        return None
    rel = install_root / "releases" / tag
    return rel if rel.is_dir() else None


def find_app_dir(release_dir: Path) -> Optional[Path]:
    """Same search as updater/update.py find_app_dir: release root, backend/, sale-fox-backend-main/."""
    for sub in APP_DIR_CANDIDATES:
        cand = release_dir / sub if sub else release_dir
        if (cand / "app.py").is_file():
            return cand
    return None


def find_app_entry(release_dir: Path) -> Optional[Path]:
    app_dir = find_app_dir(release_dir)
    return app_dir / "app.py" if app_dir is not None else None


def find_lock_file(release_dir: Path) -> Optional[Path]:
    """Same search as updater/update.py find_lock_file: release root first, then the app folders."""
    for base in (release_dir, *(release_dir / s for s in APP_DIR_CANDIDATES if s)):
        if (base / "requirements.lock").is_file():
            return base / "requirements.lock"
    return None


def frontend_dist_dir(release_dir: Path):
    """(path, which) for FRONTEND_DIST_DIR: <release>/frontend-dist, else <release>/sale-fox-frontend-main/dist.
    which = "frontend-dist" | "fallback" | "missing" (missing still points at <release>/frontend-dist)."""
    primary = release_dir / FRONTEND_DIST
    if primary.is_dir():
        return primary, "frontend-dist"
    fallback = release_dir.joinpath(*FRONTEND_DIST_FALLBACK)
    if fallback.is_dir():
        return fallback, "fallback"
    return primary, "missing"


def venv_for_release(install_root: Path, tag: str, system: Optional[str] = None) -> Path:
    """App venv for a release: venv-<tag> (built by installer and updater); falls back to venv/ for a tag that never
    had its own venv. Same rule as the updater's Layout.venv_python."""
    tagged = install_root / f"venv-{tag}"
    if Path(str(venv_python(tagged, system))).exists():
        return tagged
    shared = install_root / "venv"
    return shared if Path(str(venv_python(shared, system))).exists() else tagged


def app_env(install_root: Path, data_root: Path, port: int, base: Optional[Dict[str, str]] = None,
            release: Optional[Path] = None) -> Dict[str, str]:
    env = dict(os.environ if base is None else base)
    for k in SCRUB_ENV:
        env.pop(k, None)
    env.update({
        "SALEFOX_SERVER": "waitress",
        "HOST": HOST,
        "PORT": str(port),
        "SALEFOX_DATA_DIR": str(data_root),
        "SALEFOX_TOKEN_FILE": str(data_root / "api_token"),
        "SCALEFOX_HOME": str(install_root),
        "SCALEFOX_DATA_DIR": str(data_root),
        "SCALEFOX_PORT": str(port),
        "PYTHONUNBUFFERED": "1",
        "PYTHONIOENCODING": "utf-8",
        "PYTHONUTF8": "1",  # UTF-8 mode: Windows would otherwise use the ANSI code page (the rupee sign in logs)
    })
    if release is not None:
        env["FRONTEND_DIST_DIR"] = str(frontend_dist_dir(release)[0])
    return env


def uv_env(install_root: Path, base: Optional[Dict[str, str]] = None) -> Dict[str, str]:
    """Environment for a uv command: `base` (default os.environ) without SCRUB_ENV and without ANY inherited UV_*
    variable (a user's UV_PYTHON / UV_CACHE_DIR / UV_INDEX_URL must not leak in), plus the UV_ENV_NAMES settings
    pointing into the install root. Same function in updater/update.py."""
    env = {k: v for k, v in (os.environ if base is None else base).items()
           if k not in SCRUB_ENV and not k.upper().startswith("UV_")}
    root = Path(install_root)
    env.update(dict(zip(UV_ENV_NAMES, (str(root / "python"), str(root / "cache" / "uv"), "1", "1", "1"))))
    return env


def health_url(port: int) -> str:
    return f"http://{HOST}:{port}/health"


_NO_PROXY_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def check_health(port: int, timeout: float = HEALTH_TIMEOUT) -> bool:
    """True when GET /health answers 200 (proxies are ignored: this is always 127.0.0.1)."""
    try:
        with _NO_PROXY_OPENER.open(health_url(port), timeout=timeout) as resp:
            return resp.status == 200
    except (urllib.error.URLError, OSError, ValueError):
        return False
    except Exception:  # noqa: BLE001 - http.client oddities on half-open sockets
        return False


def backoff_delay(attempt: int, base: float = BACKOFF_BASE, cap: float = BACKOFF_MAX) -> float:
    """attempt 1 -> base, 2 -> 2*base, 3 -> 4*base ... capped."""
    if attempt <= 0:
        return 0.0
    return float(min(cap, base * (2 ** min(attempt - 1, 30))))


# --------------------------------------------------------------------------- processes

def pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if system_name() == "Windows":
        import ctypes
        from ctypes import wintypes
        kernel32 = ctypes.windll.kernel32
        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
        if not handle:
            return False
        try:
            code = wintypes.DWORD()
            if not kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
                return False
            return code.value == 259  # STILL_ACTIVE
        finally:
            kernel32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False
    # A zombie still "exists" for kill(0): reap it if it is our child, otherwise ask /proc (Linux) or ps for its state.
    try:
        done, _ = os.waitpid(pid, os.WNOHANG)
        return done != pid
    except ChildProcessError:
        pass
    except OSError:
        return True
    state = proc_state(pid)
    if state is not None:
        return state != "Z" and state != "X"
    try:
        state = subprocess.run(["ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True,
                               timeout=10).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return True
    return bool(state) and not state.startswith("Z")


PROC_ROOT = "/proc"  # Linux process table (tests point it at a fake folder)


def proc_state(pid: int, root: Optional[str] = None) -> Optional[str]:
    """Linux: the one-letter state from /proc/<pid>/stat (R, S, D, Z, ...), None when /proc cannot answer (not
    Linux, hidepid, gone). The command name in field 2 may contain spaces and ')', so the state is read after the
    LAST ')'."""
    if system_name() != "Linux":
        return None
    try:
        with open(os.path.join(root or PROC_ROOT, str(int(pid)), "stat"), "rb") as fh:
            raw = fh.read().decode("utf-8", errors="replace")
    except (OSError, ValueError):
        return None
    rest = raw.rsplit(")", 1)[-1].split()
    return rest[0] if rest else None


def proc_cmdline(pid: int, root: Optional[str] = None) -> Optional[str]:
    """Linux: /proc/<pid>/cmdline (NUL-separated argv) joined with spaces like `ps -o command=`. '' for a zombie or
    kernel thread, None when /proc cannot answer (not Linux, no permission) so the caller falls back to ps."""
    if system_name() != "Linux":
        return None
    try:
        with open(os.path.join(root or PROC_ROOT, str(int(pid)), "cmdline"), "rb") as fh:
            raw = fh.read()
    except FileNotFoundError:
        return ""
    except (OSError, ValueError):
        return None
    return " ".join(a.decode("utf-8", errors="replace") for a in raw.split(b"\0") if a)


def kill_command(pid: int, force: bool, system: Optional[str] = None) -> List[str]:
    """Command that stops ONE process (tested with mocks).

    Windows: `taskkill /PID <pid>` (a graceful close request) or with /F (forced), never /T. /T would also kill
    every child of the app: the Chrome checkout windows (even mid-payment), the mailbox Chrome and chromedriver.
    A windowless python usually ignores the graceful request, so terminate_pid forces it after a short wait.
    macOS: SIGTERM, or SIGKILL when forced; only the app process itself, like on Windows."""
    system = system or system_name()
    if system == "Windows":
        return ["taskkill", "/PID", str(pid), "/F"] if force else ["taskkill", "/PID", str(pid)]
    return ["kill", "-9" if force else "-15", str(pid)]


def terminate_pid(pid: int, grace: float = STOP_GRACE) -> bool:
    """Ask a process to exit, wait `grace` seconds, then force it. Returns True when it is gone."""
    if not pid_alive(pid):
        return True
    if system_name() == "Windows":
        # graceful first: `taskkill /PID` without /F (a close request; a windowless python usually ignores it), a
        # short bounded wait, then forced - this process only, never /T (the app's Chrome windows survive)
        subprocess.run(kill_command(pid, force=False), capture_output=True, creationflags=0x08000000)
        soft = time.monotonic() + min(3.0, grace)
        while time.monotonic() < soft:
            if not pid_alive(pid):
                return True
            time.sleep(0.2)
        subprocess.run(kill_command(pid, force=True), capture_output=True, creationflags=0x08000000)
        deadline = time.monotonic() + grace
        while time.monotonic() < deadline:
            if not pid_alive(pid):
                return True
            time.sleep(0.2)
        return not pid_alive(pid)
    try:
        os.kill(pid, signal.SIGTERM)
    except OSError:
        pass
    deadline = time.monotonic() + grace
    while time.monotonic() < deadline:
        if not pid_alive(pid):
            return True
        time.sleep(0.2)
    try:
        os.kill(pid, signal.SIGKILL)
    except OSError:
        pass
    time.sleep(0.3)
    return not pid_alive(pid)


def read_pid(path: Path) -> int:
    try:
        return int(path.read_text(encoding="utf-8").strip() or "0")
    except (OSError, ValueError):
        return 0


# PowerShell writes to a pipe in the OEM code page (cp437/cp850): 'Rāj Kumar Tëst' would come back as 'R?j Kumar
# T?st' and an install under a non-English folder would never match its own command line. Force UTF-8 output.
PS_UTF8 = "[Console]::OutputEncoding = [System.Text.Encoding]::UTF8; "


def process_cmdline(pid: int) -> str:
    """Best-effort command line of a process ('' if unknown). Windows: the full command line via PowerShell/CIM;
    if that fails, the tasklist CSV row (image name only, e.g. '"pythonw.exe","1234",...')."""
    try:
        if system_name() == "Windows":
            no_window = {"creationflags": 0x08000000}  # CREATE_NO_WINDOW: no console flash under pythonw
            try:
                out = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", PS_UTF8 +
                                      f"(Get-CimInstance Win32_Process -Filter 'ProcessId={int(pid)}').CommandLine"],
                                     capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=20,
                                     **no_window)
                if out.returncode == 0 and out.stdout.strip():
                    return out.stdout.strip()
            except (OSError, subprocess.SubprocessError):
                pass
            out = subprocess.run(["tasklist", "/FI", f"PID eq {pid}", "/FO", "CSV", "/NH"],
                                 capture_output=True, text=True, errors="replace", timeout=10, **no_window).stdout
            return out.strip()
        linux = proc_cmdline(pid)
        if linux is not None:
            return linux
        out = subprocess.run(["ps", "-o", "command=", "-p", str(pid)], capture_output=True, text=True,
                             encoding="utf-8", errors="replace", timeout=10).stdout
        return out.strip()
    except (OSError, subprocess.SubprocessError):
        return ""


def is_app_cmdline(cmd: str, install_root=None, system: Optional[str] = None) -> bool:
    """Is this command line OUR app? A python running app.py - and, when `install_root` is known, a path inside that
    install root (venv-<tag> and releases/<tag> live there). Windows: case-insensitive, / and \\ alike (NTFS
    paths); macOS / Linux: exact (two folders may differ only in case). A recycled PID now naming another python
    program, a bare tasklist row (image name only, no command line), Chrome or the launcher itself is never ours."""
    if not cmd:
        return False
    win = (system or system_name()) == "Windows"
    text = cmd.lower().replace("\\", "/") if win else cmd
    if "app.py" not in text or "python" not in text.lower():
        return False
    if install_root:
        root = str(install_root)
        root = root.lower().replace("\\", "/").rstrip("/") if win else root.rstrip("/")
        return (root + "/") in text
    return True


def is_our_app_cmdline(cmd: str, install_root, system: Optional[str] = None) -> bool:
    """Strict check for a process found only by the port it listens on (no app.pid): is_app_cmdline WITH the
    install root required. Another Scalefox copy or a developer checkout on the same port is never ours."""
    return bool(install_root) and is_app_cmdline(cmd, install_root, system)


def port_in_use(port: int, timeout: float = 1.0) -> bool:
    """Something accepts connections on 127.0.0.1:<port>. CONNECT-based on purpose: a bind-based check is fooled by
    a closed connection in TIME_WAIT on macOS / Linux (the port looks busy although the app could listen). The one
    implementation for launcher + installer; updater/update.py port_open is the same rule (standalone file; a test
    compares both)."""
    import socket
    try:
        with socket.create_connection((HOST, int(port)), timeout=timeout):
            return True
    except OSError:
        return False


def wait_port_free(port: int, timeout: float, poll: float = 0.3) -> bool:
    deadline = time.monotonic() + timeout
    while True:
        if not port_in_use(port):
            return True
        if time.monotonic() >= deadline:
            return False
        time.sleep(poll)


def listening_pids(port: int, runner=None) -> List[int]:
    """Windows: PIDs LISTENING on <port> (netstat -ano). Empty on any error and on other systems."""
    if system_name() != "Windows":
        return []
    runner = runner or subprocess.run
    try:
        out = runner(["netstat", "-ano", "-p", "TCP"], capture_output=True, text=True, errors="replace",
                     timeout=30, creationflags=0x08000000).stdout or ""
    except (OSError, subprocess.SubprocessError, ValueError):
        return []
    pids: List[int] = []
    for line in out.splitlines():
        parts = line.split()
        if len(parts) >= 5 and parts[1].rsplit(":", 1)[-1] == str(port) and parts[3].upper() == "LISTENING":
            try:
                pid = int(parts[4])
            except ValueError:
                continue
            if pid > 0 and pid not in pids:
                pids.append(pid)
    return pids


def stop_our_app_on_port(port: int, install_root, runner=None) -> List[int]:
    """Windows: stop a Scalefox app of THIS install that still listens on <port> although no app.pid names it
    (its launcher was ended by `schtasks /End`, which kills only the launcher: the app child survives). Each listener
    is checked with is_our_app_cmdline; any other program is left alone. Stopped with terminate_pid (graceful
    taskkill, then /F; never /T: the app's Chrome checkout windows survive). Returns the PIDs stopped."""
    stopped: List[int] = []
    for pid in listening_pids(port, runner=runner):
        if pid == os.getpid():
            continue
        cmd = process_cmdline(pid)
        if is_our_app_cmdline(cmd, install_root):
            log.warning("stopping an orphaned Scalefox app on port %s: pid %s (%s)", port, pid, cmd[:200])
            terminate_pid(pid)
            stopped.append(pid)
        else:
            log.warning("port %s is held by pid %s, which is not this Scalefox app (%s); leaving it alone",
                        port, pid, (cmd or "command line unknown")[:200])
    return stopped


def is_launcher_cmdline(cmd: str, system: Optional[str] = None) -> bool:
    """launcher.pid check: the process runs launcher.py. On Windows, when only the tasklist row is known (no command
    line), a python/pythonw image is accepted (same strength as the app check). '' (unknown) is never ours."""
    low = cmd.lower()
    if "launcher.py" in low:
        return True
    if (system or system_name()) == "Windows":
        return low.startswith(('"python.exe"', '"pythonw.exe"'))
    return False


# --------------------------------------------------------------------------- single instance lock

class InstanceLock:
    """Exclusive lock on <data root>/run/launcher.lock (fcntl on macOS, msvcrt on Windows)."""

    def __init__(self, path: Path):
        self.path = path
        self.fh = None

    def try_acquire(self) -> bool:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fh = open(self.path, "a+")
        try:
            if system_name() == "Windows":
                import msvcrt
                fh.seek(0)
                msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            fh.close()
            return False
        self.fh = fh
        return True

    def release(self) -> None:
        if not self.fh:
            return
        try:
            if system_name() == "Windows":
                import msvcrt
                self.fh.seek(0)
                msvcrt.locking(self.fh.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl
                fcntl.flock(self.fh.fileno(), fcntl.LOCK_UN)
        except OSError:
            pass
        self.fh.close()
        self.fh = None


# --------------------------------------------------------------------------- keep awake

ES_CONTINUOUS = 0x80000000
ES_SYSTEM_REQUIRED = 0x00000001


def caffeinate_command(launcher_pid: int) -> List[str]:
    # -s: prevent system sleep, honoured by macOS only while on AC power. -w: exit with the launcher.
    return ["/usr/bin/caffeinate", "-s", "-w", str(launcher_pid)]


# Linux: `systemd-inhibit` holds a logind "sleep:idle" block lock for as long as its child runs. The child is a tiny
# Python loop that exits when the launcher is gone (the counterpart of caffeinate -w), so a SIGKILLed launcher never
# leaves a lock behind. Only while on AC power (macOS caffeinate -s and the Windows branch do the same).
WATCH_PID_SNIPPET = ("import os, sys, time\n"
                     "pid = int(sys.argv[1])\n"
                     "while True:\n"
                     "    time.sleep(5)\n"
                     "    try:\n"
                     "        os.kill(pid, 0)\n"
                     "    except OSError:\n"
                     "        break\n")
POWER_SUPPLY_ROOT = "/sys/class/power_supply"
EXTERNAL_POWER_TYPES = ("Mains", "USB", "USB_C", "USB_PD", "USB_PD_DRP")


def inhibit_command(launcher_pid: int, python: Optional[str] = None) -> List[str]:
    return ["systemd-inhibit", "--what=sleep:idle", f"--who={APP_NAME}",
            "--why=Scalefox keeps running store work while the computer is on mains power", "--mode=block",
            python or sys.executable, "-c", WATCH_PID_SNIPPET, str(launcher_pid)]


def on_ac_power_linux(root: str = POWER_SUPPLY_ROOT) -> bool:
    """True on mains power: an external supply (Mains / USB-C ...) reports online=1, or the machine has no battery at
    all (a desktop, a VM). False only when a battery exists and no external supply is online."""
    battery = False
    try:
        names = sorted(os.listdir(root))
    except OSError:
        return True
    for name in names:
        def read(field: str) -> str:
            try:
                with open(os.path.join(root, name, field), "r", encoding="utf-8", errors="replace") as fh:
                    return fh.read().strip()
            except OSError:
                return ""
        kind = read("type")
        if kind == "Battery":
            battery = battery or read("scope") != "Device"  # a mouse / headset battery is not the laptop's
        elif kind in EXTERNAL_POWER_TYPES and read("online") == "1":
            return True
    return not battery


class KeepAwake:
    """macOS: a `caffeinate -s` child. Windows: SetThreadExecutionState while on AC power. Linux: a `systemd-inhibit`
    child while on AC power (stopped on battery); if systemd-inhibit is missing or refused, logged once, no retries."""

    def __init__(self, system: Optional[str] = None, enabled: bool = True, kernel32=None, popen=None):
        self.system = system or system_name()
        self.enabled = enabled
        self._kernel32 = kernel32
        self._popen = popen or subprocess.Popen
        self.proc = None
        self.win_state = None  # True = awake requested, False = released
        self.linux_failed = False  # systemd-inhibit missing / refused: not retried every minute

    def _k32(self):
        if self._kernel32 is None:
            import ctypes
            self._kernel32 = ctypes.windll.kernel32
        return self._kernel32

    def on_ac_power_windows(self) -> Optional[bool]:
        import ctypes

        class SYSTEM_POWER_STATUS(ctypes.Structure):
            _fields_ = [("ACLineStatus", ctypes.c_ubyte), ("BatteryFlag", ctypes.c_ubyte),
                        ("BatteryLifePercent", ctypes.c_ubyte), ("SystemStatusFlag", ctypes.c_ubyte),
                        ("BatteryLifeTime", ctypes.c_ulong), ("BatteryFullLifeTime", ctypes.c_ulong)]
        status = SYSTEM_POWER_STATUS()
        if not self._k32().GetSystemPowerStatus(ctypes.byref(status)):
            return None
        if status.ACLineStatus == 255:  # unknown: treat as AC (desktops)
            return True
        return status.ACLineStatus == 1

    def tick(self) -> None:
        """Called about once a minute from the launcher's main thread."""
        if not self.enabled:
            return
        try:
            if self.system == "Darwin":
                if self.proc is None or self.proc.poll() is not None:
                    self.proc = self._popen(caffeinate_command(os.getpid()), stdin=subprocess.DEVNULL,
                                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                    log.info("keep-awake: caffeinate -s started (pid %s; macOS applies it on AC power only)",
                             self.proc.pid)
            elif self.system == "Linux":
                self._tick_linux(on_ac_power_linux())
            elif self.system == "Windows":
                on_ac = self.on_ac_power_windows()
                want = bool(on_ac)
                if want != self.win_state:
                    flags = ES_CONTINUOUS | ES_SYSTEM_REQUIRED if want else ES_CONTINUOUS
                    self._k32().SetThreadExecutionState(flags)
                    self.win_state = want
                    log.info("keep-awake: %s", "on (AC power)" if want else "off (battery)")
        except Exception:  # noqa: BLE001 - keep-awake must never take the launcher down
            log.exception("keep-awake update failed")

    def _tick_linux(self, on_ac: bool) -> None:
        running = self.proc is not None and self.proc.poll() is None
        if self.proc is not None and not running:
            code = self.proc.returncode
            self.proc = None
            if code not in (0, None) and not self.linux_failed:
                self.linux_failed = True  # e.g. no logind / polkit refused the lock: say so once, keep running
                log.warning("keep-awake: systemd-inhibit exited with code %s; the computer may sleep on its own "
                            "(not retried)", code)
        if on_ac and not running and not self.linux_failed:
            try:
                self.proc = self._popen(inhibit_command(os.getpid()), stdin=subprocess.DEVNULL,
                                        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                log.info("keep-awake: systemd-inhibit started (pid %s, AC power)", self.proc.pid)
            except OSError as exc:
                self.linux_failed = True
                log.warning("keep-awake: systemd-inhibit is not available (%s); the computer may sleep on its own",
                            exc)
        elif not on_ac and running:
            self._end_proc()
            log.info("keep-awake: off (battery)")

    def _end_proc(self) -> None:
        if self.proc is not None and self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(5)
            except subprocess.TimeoutExpired:
                self.proc.kill()
        self.proc = None

    def stop(self) -> None:
        if self.proc is not None and self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(5)
            except subprocess.TimeoutExpired:
                self.proc.kill()
        self.proc = None
        if self.system == "Windows" and self.win_state:
            try:
                self._k32().SetThreadExecutionState(ES_CONTINUOUS)
            except Exception:  # noqa: BLE001
                pass
            self.win_state = False


# --------------------------------------------------------------------------- Linux desktop session

# A systemd --user service starts with the user manager's environment, which may not have the desktop session's
# display variables yet at login (default.target is reached before the desktop imports them). The app opens visible
# Chrome windows (store sign-in, mailbox), so before an app start the launcher copies them from the user manager
# (`systemctl --user show-environment`, read-only). Only when the unit marks the launcher (SCALEFOX_SERVICE=systemd).
SESSION_ENV_NAMES = ("DISPLAY", "WAYLAND_DISPLAY", "XAUTHORITY", "XDG_SESSION_TYPE", "XDG_CURRENT_DESKTOP",
                     "DBUS_SESSION_BUS_ADDRESS")
DISPLAY_WAIT = 20.0  # SCALEFOX_DISPLAY_WAIT: a launcher started by systemd waits this long for a desktop session


def under_systemd(env: Optional[Dict[str, str]] = None) -> bool:
    env = os.environ if env is None else env
    return system_name() == "Linux" and env.get("SCALEFOX_SERVICE") == "systemd"


def has_display(env: Optional[Dict[str, str]] = None) -> bool:
    env = os.environ if env is None else env
    return bool(env.get("DISPLAY") or env.get("WAYLAND_DISPLAY"))


def import_session_env(env: Optional[Dict[str, str]] = None, runner=None) -> List[str]:
    """Copy the desktop session variables the user manager knows into `env` (default os.environ) when no display is
    set yet. Returns the names added. Never overwrites a value; skips shell-escaped values."""
    env = os.environ if env is None else env
    if not under_systemd(env) or has_display(env):
        return []
    runner = runner or subprocess.run
    try:
        out = runner(["systemctl", "--user", "show-environment"], capture_output=True, text=True, encoding="utf-8",
                     errors="replace", timeout=10)
    except (OSError, subprocess.SubprocessError):
        return []
    if out.returncode != 0:
        return []
    added = []
    for line in (out.stdout or "").splitlines():
        name, sep, value = line.partition("=")
        if sep and name in SESSION_ENV_NAMES and value and not value.startswith("$'") and not env.get(name):
            env[name] = value
            added.append(name)
    return added


def wait_for_display(timeout: float, poll: float = 2.0, runner=None, should_stop=lambda: False) -> bool:
    """Under systemd: wait up to `timeout` s for the desktop session's display (import_session_env). True = a display
    is set. A machine without a desktop (server) just starts the app after the wait."""
    if not under_systemd() or has_display():
        return has_display()
    deadline = time.monotonic() + timeout
    while True:
        added = import_session_env(runner=runner)
        if added:
            log.info("desktop session found: %s", ", ".join(added))
        if has_display():
            return True
        if time.monotonic() >= deadline or should_stop():
            log.warning("no desktop session (DISPLAY / WAYLAND_DISPLAY) after %.0fs; starting anyway: store windows "
                        "need a desktop session", timeout)
            return False
        time.sleep(poll)


# --------------------------------------------------------------------------- interrupted update (G3)

# updater/update.py writes <install>/update-pending.json before it stops the app for a switch and removes it when the
# update has finished or was rolled back. A marker found at launcher start, while no updater holds <install>/update.lock
# and its writer is gone, means the update was killed half way: the launcher finishes it (the new version starts and
# answers /health -> `update.py --finish-pending`) or undoes it (`update.py --restore-pending`: old version back, data
# restored from the update's backup) before it starts the app. update.py does the file work; the launcher only decides.
PENDING_FILE = "update-pending.json"
PENDING_FAILED_FILE = "update-pending.failed.json"
UPDATE_LOCK_FILE = "update.lock"
PENDING_RESTORE_TIMEOUT = 900.0
PENDING_FINISH_TIMEOUT = 120.0


def read_pending_update(install_root: Path) -> Optional[dict]:
    try:
        with open(Path(install_root) / PENDING_FILE, "r", encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) and data.get("to") else None


def update_lock_free(install_root: Path) -> bool:
    """True when no updater holds <install>/update.lock (the same OS lock update.py's FileLock takes; it is released
    by the OS when the updater dies). Only probes: the lock is released again at once."""
    path = Path(install_root) / UPDATE_LOCK_FILE
    if not path.exists():
        return True
    try:
        fh = open(path, "a+")
    except OSError:
        return False
    try:
        if system_name() == "Windows":
            import msvcrt
            fh.seek(0)
            msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
            fh.seek(0)
            msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl
            fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
        return True
    except OSError:
        return False
    finally:
        fh.close()


def pending_writer_alive(pending: dict) -> bool:
    """The process that wrote the marker still runs update.py (e.g. the new release's updater whose parent died)."""
    try:
        pid = int(pending.get("pid") or 0)
    except (TypeError, ValueError):
        return False
    return bool(pid) and pid != os.getpid() and pid_alive(pid) and "update.py" in process_cmdline(pid).lower()


def current_tag(install_root: Path) -> Optional[str]:
    """The tag `current` names (macOS / Linux symlink target name, Windows current.txt), even if its folder is gone."""
    link = Path(install_root) / "current"
    if link.is_symlink():
        try:
            return Path(os.readlink(str(link))).name or None
        except OSError:
            return None
    try:
        tag = (Path(install_root) / "current.txt").read_text(encoding="utf-8").strip()
    except OSError:
        return None
    return tag if SAFE_NAME_RE.match(tag) else None


def pending_action(pending: dict, current: Optional[str], marker_mtime: float = 0.0,
                   install_state_mtime: float = 0.0):
    """(action, why) for an interrupted update. action: "trial" (the new version is in place: start it; healthy ->
    finish, else undo), "restore" (undo before starting), "drop" (nothing to do: remove the marker). Pure function."""
    frm, to, phase = pending.get("from"), pending.get("to"), pending.get("phase")
    if install_state_mtime and marker_mtime and install_state_mtime > marker_mtime + 1:
        return "drop", "the installer ran after the interrupted update; its result is kept"
    if current == to:
        if phase == "switched":
            return "trial", f"{to} is in place; starting it to see whether it is healthy"
        return "restore", f"the update to {to} was being rolled back"
    if current is not None and current == frm:
        if phase == "stopping":
            return "drop", f"the update stopped before the switch; {frm} was not changed"
        return "restore", f"{frm} is current again; putting back what the update had changed"
    return "drop", f"the current version ({current}) is neither {frm} nor {to}"


def updater_command(install_root: Path, mode: str) -> List[str]:
    """`<python> <install>/update.py <mode> --json --quiet` with this launcher's interpreter (python.exe rather than
    pythonw.exe on Windows, so the updater's output can be read; Smart App Control allows python.exe)."""
    exe = Path(sys.executable)
    if exe.name.lower() == "pythonw.exe" and (exe.parent / "python.exe").is_file():
        exe = exe.parent / "python.exe"
    return [str(exe), str(Path(install_root) / "update.py"), mode, "--json", "--quiet"]


def run_updater(install_root: Path, data_root: Path, port: int, mode: str, timeout: float):
    """(exit code, message) of update.py <mode>. 127 when update.py is missing or cannot run."""
    if not (Path(install_root) / "update.py").is_file():
        return 127, f"{Path(install_root) / 'update.py'} is missing"
    env = {k: v for k, v in os.environ.items() if k not in SCRUB_ENV}
    env.update({"SCALEFOX_HOME": str(install_root), "SCALEFOX_DATA_DIR": str(data_root), "SCALEFOX_PORT": str(port),
                "PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8", "PYTHONDONTWRITEBYTECODE": "1"})
    kw = {"creationflags": 0x08000000} if system_name() == "Windows" else {}  # CREATE_NO_WINDOW
    try:
        out = subprocess.run(updater_command(install_root, mode), capture_output=True, text=True, encoding="utf-8",
                             errors="replace", timeout=timeout, cwd=str(install_root), env=env,
                             stdin=subprocess.DEVNULL, **kw)
    except subprocess.TimeoutExpired:
        return 124, f"update.py {mode} did not finish within {timeout:.0f}s"
    except OSError as exc:
        return 127, f"update.py {mode} could not start: {exc}"
    message = ""
    try:
        message = str((json.loads((out.stdout or "").strip() or "{}") or {}).get("message") or "")
    except ValueError:
        pass
    tail = "\n".join(((out.stderr or "") + (out.stdout or "")).strip().splitlines()[-6:])
    return out.returncode, message or tail


def point_current_at(install_root: Path, tag: str) -> None:
    """Fallback when update.py cannot undo: `current` back to `tag` (same file rules as the updater)."""
    root = Path(install_root)
    link = root / "current"
    if link.is_symlink() or (system_name() != "Windows" and not (root / "current.txt").exists()):
        tmp = root / f".current.launcher.{os.getpid()}"
        try:
            tmp.unlink()
        except OSError:
            pass
        os.symlink(os.path.join("releases", tag), str(tmp))
        os.replace(str(tmp), str(link))
        return
    tmp = root / f".current.txt.launcher.{os.getpid()}"
    tmp.write_text(tag + "\n", encoding="utf-8")
    os.replace(str(tmp), str(root / "current.txt"))


# --------------------------------------------------------------------------- supervisor

def _env_float(name: str, default: float) -> float:
    try:
        return float(os.environ.get(name, default))
    except ValueError:
        return default


def rotate_file(path: Path, max_bytes: int, backups: int) -> None:
    try:
        if not path.exists() or path.stat().st_size < max_bytes:
            return
        for i in range(backups - 1, 0, -1):
            src = path.with_name(f"{path.name}.{i}")
            if src.exists():
                os.replace(src, path.with_name(f"{path.name}.{i + 1}"))
        os.replace(path, path.with_name(f"{path.name}.1"))
    except OSError:
        log.exception("could not rotate %s", path)


class Supervisor:
    def __init__(self, install_root: Path, data_root: Path, port: int):
        self.install_root = install_root
        self.data_root = data_root
        self.port = port
        self.run = run_dir(data_root)
        self.stop_file = self.run / "launcher.stop"
        self.app_pid_file = self.run / "app.pid"
        self.child: Optional[subprocess.Popen] = None
        self.stopping = False
        self.health_interval = _env_float("SCALEFOX_HEALTH_INTERVAL", HEALTH_INTERVAL)
        self.health_timeout = _env_float("SCALEFOX_HEALTH_TIMEOUT", HEALTH_TIMEOUT)
        self.health_fails = int(_env_float("SCALEFOX_HEALTH_FAILS", HEALTH_FAILS_BEFORE_RESTART))
        self.startup_timeout = _env_float("SCALEFOX_STARTUP_TIMEOUT", STARTUP_TIMEOUT)
        self.backoff_base = _env_float("SCALEFOX_BACKOFF_BASE", BACKOFF_BASE)
        self.backoff_max = _env_float("SCALEFOX_BACKOFF_MAX", BACKOFF_MAX)
        self.stable_after = _env_float("SCALEFOX_STABLE_AFTER", STABLE_AFTER)
        self.keep_awake = KeepAwake(enabled=os.environ.get("SCALEFOX_KEEP_AWAKE", "1") != "0")
        self.restarts = 0
        self.pending_trial: Optional[dict] = None  # G3: interrupted update whose new version is being tried

    # -- interrupted update (G3)
    def handle_pending_update(self) -> Optional[str]:
        """Called once before the first app start. Returns the action taken (None = no marker)."""
        pending = read_pending_update(self.install_root)
        if pending is None:
            return None
        frm, to, phase = pending.get("from"), pending.get("to"), pending.get("phase")
        if not update_lock_free(self.install_root) or pending_writer_alive(pending):
            log.info("update %s -> %s in progress (update.lock held or its updater still runs); leaving it to the "
                     "updater", frm, to)
            return "busy"
        marker = self.install_root / PENDING_FILE
        try:
            marker_mtime = marker.stat().st_mtime
        except OSError:
            marker_mtime = 0.0
        try:
            state_mtime = (self.install_root / "install-state.json").stat().st_mtime
        except OSError:
            state_mtime = 0.0
        current = current_tag(self.install_root)
        action, why = pending_action(pending, current, marker_mtime, state_mtime)
        log.warning("interrupted update found: %s -> %s, stopped at '%s' (current: %s): %s", frm, to, phase, current,
                    why)
        if action == "drop":
            try:
                marker.unlink()
                log.info("removed the interrupted-update marker (nothing to finish or undo)")
            except OSError as exc:
                log.warning("could not remove %s: %s", marker, exc)
        elif action == "restore":
            self.undo_pending(pending, why)
        elif action == "trial":
            self.pending_trial = pending
        return action

    def undo_pending(self, pending: dict, why: str) -> bool:
        frm, to = pending.get("from"), pending.get("to")
        log.warning("undoing the interrupted update %s -> %s (%s)", frm, to, why)
        code, message = run_updater(self.install_root, self.data_root, self.port, "--restore-pending",
                                    PENDING_RESTORE_TIMEOUT)
        if code == 0:
            log.info("interrupted update undone: %s", message)
            return True
        log.error("update.py --restore-pending failed (exit %s): %s", code, message)
        marker = self.install_root / PENDING_FILE
        if frm and SAFE_NAME_RE.match(str(frm)) and (self.install_root / "releases" / frm).is_dir() \
                and update_lock_free(self.install_root):
            try:
                point_current_at(self.install_root, frm)
                log.error("switched back to %s myself; the data backup %s was NOT restored automatically (restore "
                          "it with update.py --restore-pending, or send the logs to the developer)", frm,
                          pending.get("backup"))
            except OSError as exc:
                log.error("could not switch back to %s: %s", frm, exc)
        try:
            os.replace(str(marker), str(self.install_root / PENDING_FAILED_FILE))  # never retried at every start
        except OSError:
            pass
        return False

    def finish_pending_trial(self) -> None:
        pending, self.pending_trial = self.pending_trial, None
        if pending is None:
            return
        code, message = run_updater(self.install_root, self.data_root, self.port, "--finish-pending",
                                    PENDING_FINISH_TIMEOUT)
        if code == 0:
            log.info("interrupted update to %s finished: %s", pending.get("to"), message)
        else:
            log.warning("could not record the finished update to %s (exit %s: %s); tried again at the next start",
                        pending.get("to"), code, message)

    # -- helpers
    def request_stop(self, *_args) -> None:
        self.stopping = True

    def _should_stop(self) -> bool:
        if self.stopping:
            return True
        if self.stop_file.exists():
            log.info("stop requested (stop file)")
            try:
                self.stop_file.unlink()
            except OSError:
                pass
            self.stopping = True
        return self.stopping

    def _sleep(self, seconds: float) -> bool:
        """Sleep in small steps; returns True if a stop was requested meanwhile."""
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            if self._should_stop():
                return True
            time.sleep(min(0.5, max(0.0, end - time.monotonic())))
        return self._should_stop()

    def kill_stale_app(self) -> None:
        """An app left over from a launcher that was killed would keep the port busy."""
        pid = read_pid(self.app_pid_file)
        if pid and pid_alive(pid):
            cmd = process_cmdline(pid)
            if is_app_cmdline(cmd, self.install_root):
                log.warning("stopping leftover app process %s (%s)", pid, cmd[:200])
                terminate_pid(pid)
            else:
                log.info("app.pid %s belongs to another program now; leaving it alone", pid)
        try:
            self.app_pid_file.unlink()
        except OSError:
            pass
        if system_name() == "Windows":
            # `schtasks /End` (updater, installer, Task Scheduler) kills only the launcher: its app keeps the port.
            # An app of THIS install still listening is stopped (verified command line), then the port must be free
            # before the new app starts - otherwise the new/rolled-back version cannot bind it.
            if port_in_use(self.port):
                stop_our_app_on_port(self.port, self.install_root)
                if not wait_port_free(self.port, PORT_FREE_WAIT):
                    log.warning("port %s is still in use after %.0fs; the app will probably fail to start",
                                self.port, PORT_FREE_WAIT)

    def start_child(self) -> Optional[subprocess.Popen]:
        release = current_release(self.install_root)
        if release is None:
            log.error("no current release under %s (missing 'current' / 'current.txt')", self.install_root)
            return None
        entry = find_app_entry(release)
        if entry is None:
            log.error("release %s has no app.py (looked in: %s)", release,
                      ", ".join(s or "release root" for s in APP_DIR_CANDIDATES))
            return None
        python = venv_python(venv_for_release(self.install_root, release.name))
        if not Path(str(python)).exists():
            log.error("python not found for release %s: %s", release.name, python)
            return None
        added = import_session_env()  # Linux under systemd: display variables the desktop imported after login
        if added:
            log.info("desktop session variables taken from the user manager: %s", ", ".join(added))
        if check_health(self.port, timeout=2):
            log.warning("port %s already answers /health before the app started: another program may be "
                        "using it; the new app will probably fail to start", self.port)
        logs = self.data_root / "logs"
        logs.mkdir(parents=True, exist_ok=True)
        app_log_path = logs / "app.log"
        rotate_file(app_log_path, APP_LOG_MAX_BYTES, APP_LOG_BACKUPS)
        app_log = open(app_log_path, "ab")
        kwargs = {}
        if system_name() == "Windows":
            kwargs["creationflags"] = 0x08000000 | 0x00000200  # CREATE_NO_WINDOW | CREATE_NEW_PROCESS_GROUP
        else:
            kwargs["start_new_session"] = True
        env = app_env(self.install_root, self.data_root, self.port, release=release)
        dist, which = frontend_dist_dir(release)
        if which == "frontend-dist":
            log.info("dashboard: FRONTEND_DIST_DIR=%s", dist)
        elif which == "fallback":
            log.warning("dashboard: %s/%s missing; FRONTEND_DIST_DIR=%s (fallback)", release.name, FRONTEND_DIST, dist)
        else:
            log.error("dashboard: no prebuilt frontend in %s (neither %s nor %s); the dashboard will not load",
                      release.name, FRONTEND_DIST, "/".join(FRONTEND_DIST_FALLBACK))
        try:
            child = subprocess.Popen([str(python), str(entry)], cwd=str(entry.parent), env=env,
                                     stdin=subprocess.DEVNULL, stdout=app_log, stderr=subprocess.STDOUT, **kwargs)
        except OSError:
            log.exception("could not start the app")
            app_log.close()
            return None
        app_log.close()  # the child keeps its own handle
        self.run.mkdir(parents=True, exist_ok=True)
        self.app_pid_file.write_text(str(child.pid), encoding="utf-8")
        log.info("app started: pid %s, release %s, port %s", child.pid, release.name, self.port)
        return child

    def stop_child(self, reason: str) -> None:
        child = self.child
        self.child = None
        if child is None:
            return
        if child.poll() is None:
            log.info("stopping app pid %s (%s)", child.pid, reason)
            child.terminate()
            try:
                child.wait(STOP_GRACE)
            except subprocess.TimeoutExpired:
                log.warning("app pid %s did not exit in %ss; killing it", child.pid, STOP_GRACE)
                child.kill()
                try:
                    child.wait(10)
                except subprocess.TimeoutExpired:
                    pass
        try:
            self.app_pid_file.unlink()
        except OSError:
            pass

    # -- main loop
    def run_forever(self) -> int:
        self.kill_stale_app()
        try:
            self.handle_pending_update()
        except Exception:  # noqa: BLE001 - the app must start anyway
            log.exception("checking for an interrupted update failed")
        wait_for_display(_env_float("SCALEFOX_DISPLAY_WAIT", DISPLAY_WAIT), should_stop=self._should_stop)
        attempt = 0
        last_awake = 0.0
        while not self._should_stop():
            self.child = self.start_child()
            started = time.monotonic()
            healthy_since = None
            fails = 0
            next_check = started + STARTUP_POLL
            reason = "start failed"
            while self.child is not None and not self._should_stop():
                now = time.monotonic()
                if now - last_awake >= 60 or last_awake == 0.0:
                    self.keep_awake.tick()
                    last_awake = now
                code = self.child.poll()
                if code is not None:
                    reason = f"app exited with code {code}"
                    log.error("%s", reason)
                    self.child = None
                    break
                if now >= next_check:
                    ok = check_health(self.port, timeout=self.health_timeout)
                    if ok:
                        if healthy_since is None:
                            healthy_since = time.monotonic()
                            log.info("app healthy after %.1fs (GET %s)", healthy_since - started,
                                     health_url(self.port))
                            if self.pending_trial is not None:
                                self.finish_pending_trial()
                        if fails:
                            log.info("health recovered after %d failed check(s)", fails)
                        fails = 0
                    elif healthy_since is None:
                        if now - started > self.startup_timeout:
                            reason = f"no healthy /health within {self.startup_timeout:.0f}s of start"
                            log.error("%s", reason)
                            self.stop_child(reason)
                            break
                    else:
                        fails += 1
                        log.warning("health check failed (%d/%d)", fails, self.health_fails)
                        if fails >= self.health_fails:
                            reason = f"app not answering /health ({fails} checks in a row): treated as hung"
                            log.error("%s", reason)
                            self.stop_child(reason)
                            break
                    next_check = time.monotonic() + (self.health_interval if healthy_since else STARTUP_POLL)
                if healthy_since and attempt and time.monotonic() - healthy_since >= self.stable_after:
                    log.info("app stable for %.0fs; restart backoff reset", self.stable_after)
                    attempt = 0
                time.sleep(0.5)
            if self.stopping:
                break
            if self.pending_trial is not None and healthy_since is None:
                # the new version of an interrupted update did not start: undo it, then the old version starts
                pending, self.pending_trial = self.pending_trial, None
                self.stop_child("undoing the interrupted update")
                self.undo_pending(pending, f"{pending.get('to')} did not start ({reason})")
            attempt += 1
            self.restarts += 1
            delay = backoff_delay(attempt, self.backoff_base, self.backoff_max)
            log.info("restarting in %.1fs (restart #%d, reason: %s)", delay, self.restarts, reason)
            if self._sleep(delay):
                break
        self.stop_child("launcher shutting down")
        self.keep_awake.stop()
        log.info("launcher stopped")
        return 0


# --------------------------------------------------------------------------- entry points

def console_is_ours(image_names: List[str]) -> bool:
    """True when every process attached to this console is a Python interpreter (the venv's python.exe redirector and
    the real python.exe): Windows made the console just for this launcher (a scheduled task or a double-click), not a
    terminal the person opened (cmd.exe / powershell.exe / WindowsTerminal would be in the list)."""
    names = [str(n or "").lower() for n in image_names]
    return bool(names) and all(n in ("python.exe", "pythonw.exe") for n in names)


def hide_own_console() -> bool:
    """28 Dec 2026 (client's Windows 11 laptop, Smart App Control ON): pythonw.exe is blocked, so the start-at-login
    task runs the launcher with python.exe, which opens a black console window at every login (closing it stopped the
    launcher). Hide that window when it belongs to this launcher only (console_is_ours). Never raises; False = left as
    it was (not Windows, no console, a person's terminal, or any API failure)."""
    if os.name != "nt":
        return False
    try:
        import ctypes
        from ctypes import wintypes
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        u32 = ctypes.WinDLL("user32", use_last_error=True)
        k32.GetConsoleWindow.restype = wintypes.HWND
        k32.GetConsoleProcessList.argtypes = [ctypes.POINTER(wintypes.DWORD), wintypes.DWORD]
        k32.GetConsoleProcessList.restype = wintypes.DWORD
        k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        k32.OpenProcess.restype = wintypes.HANDLE
        k32.QueryFullProcessImageNameW.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR,
                                                   ctypes.POINTER(wintypes.DWORD)]
        k32.QueryFullProcessImageNameW.restype = wintypes.BOOL
        k32.CloseHandle.argtypes = [wintypes.HANDLE]
        u32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
        hwnd = k32.GetConsoleWindow()
        if not hwnd:
            return False
        pids = (wintypes.DWORD * 32)()
        count = k32.GetConsoleProcessList(pids, 32)
        if not 0 < count <= 32:
            return False
        names = []
        for i in range(count):
            handle = k32.OpenProcess(0x1000, False, pids[i])  # PROCESS_QUERY_LIMITED_INFORMATION
            if not handle:
                return False
            try:
                buf = ctypes.create_unicode_buffer(32768)
                size = wintypes.DWORD(32768)
                if not k32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size)):
                    return False
                names.append(buf.value.replace("/", "\\").rsplit("\\", 1)[-1])
            finally:
                k32.CloseHandle(handle)
        if not console_is_ours(names):
            return False
        u32.ShowWindow(hwnd, 0)  # SW_HIDE
        return True
    except Exception:  # noqa: BLE001 - cosmetic; the launcher must start anyway
        return False


def safe_stdio() -> None:
    """Never crash on printing: a Windows console / pipe without UTF-8 uses the ANSI code page (cp1252), which cannot
    encode text such as uv's '╰─▶' or a non-Latin folder name. Keep the stream's encoding, escape what it cannot
    encode (as \\uXXXX, so diagnostics survive). pythonw has no streams (None): nothing to do."""
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(errors="backslashreplace")
        except (AttributeError, ValueError, OSError):
            pass


def setup_logging(data_root: Path) -> None:
    logs = data_root / "logs"
    logs.mkdir(parents=True, exist_ok=True)
    handler = logging.handlers.RotatingFileHandler(logs / "launcher.log", maxBytes=LOG_MAX_BYTES,
                                                   backupCount=LOG_BACKUPS, encoding="utf-8")
    fmt = logging.Formatter("%(asctime)s %(levelname)s [pid %(process)d] %(message)s")
    handler.setFormatter(fmt)
    log.handlers[:] = [handler]
    if sys.stderr is not None and hasattr(sys.stderr, "isatty") and sys.stderr.isatty():
        stream = logging.StreamHandler(sys.stderr)
        stream.setFormatter(fmt)
        log.addHandler(stream)
    log.setLevel(logging.INFO)
    log.propagate = False


def stop_running(data_root: Path, timeout: float = 30.0, port: Optional[int] = None,
                 install_root: Optional[Path] = None) -> bool:
    """Stop a running launcher (and its app). Used by --stop and by the installer. True = nothing left.
    Windows, when `port` and `install_root` are given: afterwards an app of THIS install still listening on the port
    (left by `schtasks /End`, app.pid gone) is stopped too and the port must become free (else False)."""
    ok = _stop_pids(data_root, timeout, install_root)
    if system_name() == "Windows" and port and install_root:
        if port_in_use(port):
            stop_our_app_on_port(port, install_root)
        if not wait_port_free(port, PORT_FREE_WAIT):
            log.warning("port %s is still in use after stopping Scalefox", port)
            return False
    return ok


def _stop_pids(data_root: Path, timeout: float, install_root: Optional[Path] = None) -> bool:
    rd = run_dir(data_root)
    pid = read_pid(rd / "launcher.pid")
    app_pid = read_pid(rd / "app.pid")
    if pid and pid_alive(pid) and not is_launcher_cmdline(process_cmdline(pid)):
        # stale launcher.pid (e.g. put back by an old backup) now naming another program: never signal it
        log.info("launcher.pid %s belongs to another program now; leaving it alone", pid)
        pid = 0
    if pid and pid_alive(pid):
        rd.mkdir(parents=True, exist_ok=True)
        (rd / "launcher.stop").write_text(str(time.time()), encoding="utf-8")
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline and pid_alive(pid):
            time.sleep(0.3)
        if pid_alive(pid):
            terminate_pid(pid, grace=5)
    try:
        (rd / "launcher.stop").unlink()
    except OSError:
        pass
    if app_pid and pid_alive(app_pid):
        if is_app_cmdline(process_cmdline(app_pid), install_root):
            terminate_pid(app_pid)
        else:
            log.info("app.pid %s belongs to another program now; leaving it alone", app_pid)
            app_pid = 0
    return not (pid and pid_alive(pid)) and not (app_pid and pid_alive(app_pid))


# --------------------------------------------------------------------------- hold while an update / repair works
# 1 Jan 2027: the Windows task now starts the launcher again every 5 minutes (install.py windows_task_xml). An update or
# a repair stops Scalefox for a few seconds up to a minute while it swaps files; a retry landing in that gap must not
# start the old version half way. The updater / installer writes <data>/run/launcher.hold {"pid", "by", "ts"} before it
# stops Scalefox and removes it right before it starts Scalefox again. A launcher that finds a hold whose writer still
# runs (and is younger than HOLD_MAX_AGE) exits: the updater / installer starts Scalefox itself. A hold left by a
# writer that died is ignored, so a crashed update never keeps Scalefox down. updater/update.py writes the same file.
HOLD_FILE = "launcher.hold"
HOLD_MAX_AGE = 45 * 60.0


def write_hold(data_root: Path, by: str, pid: Optional[int] = None) -> None:
    rd = run_dir(Path(data_root))
    try:
        rd.mkdir(parents=True, exist_ok=True)
        (rd / HOLD_FILE).write_text(json.dumps({"pid": int(pid or os.getpid()), "by": by, "ts": time.time()}),
                                    encoding="utf-8")
    except OSError:
        pass


def clear_hold(data_root: Path) -> None:
    try:
        (run_dir(Path(data_root)) / HOLD_FILE).unlink()
    except OSError:
        pass


def active_hold(data_root: Path, install_root: Optional[Path] = None, now: Optional[float] = None,
                alive=None) -> Optional[dict]:
    """The hold of a running updater / installer, else None (no file, unreadable, too old, or its writer is gone).
    An update hands over between two updater processes, so for an update the OS lock <install>/update.lock (released
    by the OS when the updater dies) also counts as 'still running'."""
    try:
        with open(run_dir(Path(data_root)) / HOLD_FILE, "r", encoding="utf-8") as fh:
            hold = json.load(fh)
        pid, ts = int(hold.get("pid") or 0), float(hold.get("ts") or 0)
    except (OSError, ValueError, TypeError, AttributeError):
        return None
    if pid == os.getpid() or not (0 <= (now or time.time()) - ts <= HOLD_MAX_AGE):
        return None
    if (alive or pid_alive)(pid):
        return hold
    if hold.get("by") == "update" and install_root is not None and not update_lock_free(Path(install_root)):
        return hold
    return None


# --------------------------------------------------------------------------- missing start-at-login task (Windows)
def _hidden_run(cmd: List[str]) -> subprocess.CompletedProcess:
    kw = {"creationflags": 0x08000000} if os.name == "nt" else {}  # CREATE_NO_WINDOW
    return subprocess.run(cmd, capture_output=True, text=True, timeout=60, check=False, **kw)


def ensure_task(install_root: Path, system: Optional[str] = None, runner=None) -> Optional[str]:
    """1 Jan 2027: Scalefox must come back after every restart. When the scheduled task 'Scalefox' has gone (removed by
    a clean-up tool, or its creation failed) but this install wants it (install-state.json autostart "schtasks") and
    <install>/scalefox-task.xml is there, register it again. Returns a line for the log, or None. Never raises."""
    if (system or system_name()) != "Windows":
        return None
    root = Path(install_root)
    try:
        with open(root / "install-state.json", "r", encoding="utf-8") as fh:
            state = json.load(fh)
        xml = root / "scalefox-task.xml"
        if not (isinstance(state, dict) and state.get("autostart") == "schtasks" and xml.is_file()):
            return None
        run = runner or _hidden_run
        if run(["schtasks", "/Query", "/TN", "Scalefox"]).returncode == 0:
            return None
        proc = run(["schtasks", "/Create", "/TN", "Scalefox", "/XML", str(xml), "/F"])
        if proc.returncode == 0:
            return "start-at-login task Scalefox was missing; registered it again"
        return "start-at-login task Scalefox is missing and could not be registered again: " + (
            (proc.stderr or proc.stdout or "").strip()[:200])
    except Exception as exc:  # noqa: BLE001 - never stop the launcher for this
        return f"could not check the start-at-login task ({type(exc).__name__}: {exc})"


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Keeps the local Scalefox app running.")
    parser.add_argument("--stop", action="store_true", help="stop the running launcher and app, then exit")
    parser.add_argument("--status", action="store_true", help="print whether the launcher/app are running")
    parser.add_argument("--wait-lock", action="store_true",
                        help="if another launcher is running, wait for it to exit instead of quitting")
    # The Windows scheduled task passes both: a task does not carry the installer's environment, so without them a
    # launcher installed outside the default folders (SCALEFOX_HOME / SCALEFOX_DATA_DIR) looked in the wrong place.
    parser.add_argument("--home", help="install root (same as SCALEFOX_HOME; this wins)")
    parser.add_argument("--data-dir", help="data root (same as SCALEFOX_DATA_DIR; this wins)")
    args = parser.parse_args(argv)
    safe_stdio()
    if args.home:
        os.environ["SCALEFOX_HOME"] = args.home
    if args.data_dir:
        os.environ["SCALEFOX_DATA_DIR"] = args.data_dir

    if not (args.stop or args.status):
        hide_own_console()  # Windows: python.exe fallback (Smart App Control) opens a console; hide it if it is ours
    install_root, data_root = resolve_roots()
    port = resolve_port(data_root)
    rd = run_dir(data_root)

    if args.stop:
        ok = stop_running(data_root, port=port, install_root=install_root)
        print("Scalefox stopped." if ok else f"Scalefox may still be running, or another program uses port {port}; "
              f"see {data_root / 'logs'}.")
        return 0 if ok else 1
    if args.status:
        pid = read_pid(rd / "launcher.pid")
        running = bool(pid and pid_alive(pid))
        healthy = check_health(port, timeout=3)
        print(json.dumps({"launcher_running": running, "launcher_pid": pid if running else None,
                          "port": port, "healthy": healthy}))
        return 0

    setup_logging(data_root)
    lock = InstanceLock(rd / "launcher.lock")
    if not lock.try_acquire():
        if not args.wait_lock:
            log.info("another launcher is already running; exiting")
            return 0
        log.info("another launcher is running; waiting for it to exit")
        while not lock.try_acquire():
            time.sleep(2)
    hold = active_hold(data_root, install_root)
    if hold is not None:
        log.info("an %s (pid %s) is working on Scalefox and starts it itself; this launcher exits",
                 hold.get("by") or "update", hold.get("pid"))
        lock.release()
        return 0
    sup = Supervisor(install_root, data_root, port)
    signal.signal(signal.SIGTERM, sup.request_stop)
    signal.signal(signal.SIGINT, sup.request_stop)
    if hasattr(signal, "SIGBREAK"):
        signal.signal(signal.SIGBREAK, sup.request_stop)  # Windows console close / Ctrl+Break
    if hasattr(signal, "SIGHUP"):
        signal.signal(signal.SIGHUP, sup.request_stop)
    try:
        (rd / "launcher.stop").unlink()  # a stale stop request must not kill the new launcher
    except OSError:
        pass
    (rd / "launcher.pid").write_text(str(os.getpid()), encoding="utf-8")
    log.info("launcher starting: install root %s, data root %s, port %s, python %s",
             install_root, data_root, port, sys.version.split()[0])
    def _check_task() -> None:  # in the background: a slow schtasks never delays the app
        note_ = ensure_task(install_root)
        if note_:
            log.warning(note_)
    import threading
    threading.Thread(target=_check_task, name="task-check", daemon=True).start()
    note = write_location_note(install_root, data_root)
    if note is None:
        log.warning("could not write the location note in %s (the update scripts then search the usual folders)",
                    location_dir())
    try:
        return sup.run_forever()
    except Exception:  # noqa: BLE001
        log.exception("launcher crashed")
        sup.stop_child("launcher error")
        sup.keep_awake.stop()
        return 1
    finally:
        try:
            if read_pid(rd / "launcher.pid") == os.getpid():
                (rd / "launcher.pid").unlink()
        except OSError:
            pass
        lock.release()


if __name__ == "__main__":
    sys.exit(main())
