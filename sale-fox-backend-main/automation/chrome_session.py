"""Keep checkout Chrome windows usable across server restarts.

Checkout windows are started detached (they stay open when the server stops). Before this module,
a restart lost the handle to such a window and its profile stayed locked ("already open outside the
current session") until someone closed it by hand.

- Every profile gets a fixed DevTools port, so after a restart the server re-attaches to the window
  that is already open (session, cart and login kept).
- An older window without that port (opened by a previous version) is closed gracefully (SIGTERM,
  Chrome saves its cookies) and the profile is relaunched.
- 27 Dec 2026 (public app step 8): the same on Windows 10/11. There is no SingletonLock symlink, `ps` or SIGTERM:
  the profile's Chrome is found by its --user-data-dir in the process list (PowerShell Win32_Process), closed through
  DevTools (Browser.close) or `taskkill /T` (WM_CLOSE) and only as a last resort `taskkill /T /F`.
"""

from __future__ import annotations

import json
import logging
import ntpath
import os
import posixpath
import re
import signal
import socket
import subprocess
import sys
import time
import urllib.request
import zlib
from pathlib import Path
from typing import List, Optional

_log = logging.getLogger(__name__)

try:
    import oscompat
except ImportError:  # automation/ imported on its own: the backend root holds oscompat
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    import oscompat

# ---- 28 Dec 2026 (public app, step-15 fix): the DevTools port base comes from THIS install's data root. Before, every
# copy used 9400: a test copy on the owner's Mac re-attached to the owner's LIVE Reliance window (port 9401) and ran
# searches in it. Now each data root gets its own block in 15000-20900 (never 9400-9899 / 12001-14600, the legacy ranges,
# and below every OS's ephemeral range), and nothing is ever attached unless the Chrome on the port is this profile's
# own (see owns_port). AUTOMATION_DEVTOOLS_BASE_PORT still overrides (e.g. 9400 = the old fixed ports).
PORT_BLOCK_FIRST = 15000
PORT_BLOCK_STEP = 100
PORT_BLOCK_COUNT = 60  # bases 15000..20900; a block spans base..base+4800 (store ports + mailbox ports)
MAILBOX_PORT_OFFSET = 4700  # mailbox windows: base + 4700 + n (above every store port base + 4600)


def data_root_key(root=None) -> str:
    """Stable text key of the data root (resolved; case-insensitive on Windows) the port base is derived from."""
    if root is None:
        try:
            import app_paths
            root = app_paths.data_root()
        except Exception:  # noqa: BLE001 - app_paths missing (module used alone): the current folder's key
            root = os.getcwd()
    try:
        text = str(Path(root).expanduser().resolve())
    except OSError:
        text = str(root)
    return text.lower() if oscompat.is_windows() else text


def port_base(env: Optional[dict] = None, root=None) -> int:
    """AUTOMATION_DEVTOOLS_BASE_PORT when set (int); else a block derived from the data root, so two installs / instances
    on one computer (or a test copy next to a live app) never share DevTools ports."""
    env = os.environ if env is None else env
    raw = str(env.get("AUTOMATION_DEVTOOLS_BASE_PORT") or "").strip()
    if raw.isdigit():
        return int(raw)
    slot = zlib.crc32(data_root_key(root).encode("utf-8")) % PORT_BLOCK_COUNT
    return PORT_BLOCK_FIRST + slot * PORT_BLOCK_STEP


BASE_PORT = port_base()  # fixed for the life of the process (the data root does not change while the app runs)
MAIN_SCREEN_POSITION = os.environ.get("AUTOMATION_MAIN_SCREEN_POSITION", "200,60")
_displays = {"checked": 0.0, "count": 1}

# ---- 17 Dec 2026 (live client order, Flipkart card, 10:57-11:08): every Selenium command on the session hung while
# IndusInd's OTP page was open (one character typed, the live view frozen for 7+ min, DevTools' HTTP port still up).
# Selenium 4.54's chromedriver connection waits 120 s per HTTP request and urllib3 retries a GET (screenshot, URL,
# title) three times, so one stuck command could block a thread for up to 8 min. Every driver now gets:
#   - unhandled_prompt_behavior 'dismiss' (an alert / confirm never blocks the session; Chrome's default also notifies),
#   - a command (HTTP read) timeout of COMMAND_TIMEOUT_S with NO read retries: a hung command raises instead,
#   - page-load 45 s and script 30 s timeouts.
COMMAND_TIMEOUT_S = float(os.environ.get("AUTOMATION_COMMAND_TIMEOUT_S", "60"))
PAGE_LOAD_TIMEOUT_S = float(os.environ.get("AUTOMATION_PAGE_LOAD_TIMEOUT_S", "45"))
SCRIPT_TIMEOUT_S = float(os.environ.get("AUTOMATION_SCRIPT_TIMEOUT_S", "30"))
UNHANDLED_PROMPT_BEHAVIOR = "dismiss"
# 17 Dec 2026 11:26 (Amazon card, IndusInd ACS): the session blocked the moment digits went into the bank's box, most
# likely on a navigation the page starts and never finishes; with 'normal' chromedriver waits for it on every command.
# 'eager' (DOMContentLoaded) or 'none' would stop that wait for the whole session but change how every driver.get()
# returns on all five stores, which no replica test can vouch for: the default stays 'normal' and upi_watch cuts the
# page-load timeout to 8 s while it types instead. Owner switch for a live trial: AUTOMATION_PAGE_LOAD_STRATEGY=eager.
PAGE_LOAD_STRATEGY = os.environ.get("AUTOMATION_PAGE_LOAD_STRATEGY", "normal").strip().lower() or "normal"


def harden_options(options):
    """Capabilities every checkout Chrome (fresh launch or re-attach) is created with. Returns the same options."""
    try:
        options.unhandled_prompt_behavior = UNHANDLED_PROMPT_BEHAVIOR  # selenium >= 4.x property
    except Exception:  # noqa: BLE001  (older selenium: plain capability)
        options.set_capability("unhandledPromptBehavior", UNHANDLED_PROMPT_BEHAVIOR)
    if PAGE_LOAD_STRATEGY in ("normal", "eager", "none"):
        try:
            options.page_load_strategy = PAGE_LOAD_STRATEGY
        except Exception:  # noqa: BLE001
            options.set_capability("pageLoadStrategy", PAGE_LOAD_STRATEGY)
    return options


def harden_driver(driver, command_s: float = COMMAND_TIMEOUT_S, page_load_s: float = PAGE_LOAD_TIMEOUT_S,
                  script_s: float = SCRIPT_TIMEOUT_S) -> dict:
    """Make a hung chromedriver command raise instead of blocking a thread forever. Returns what was applied:
    {'command_timeout': s or None, 'retries': bool, 'page_load': s, 'script': s}; never raises (best effort)."""
    applied = {"command_timeout": None, "retries": False, "page_load": None, "script": None}
    executor = getattr(driver, "command_executor", None)
    config = getattr(executor, "_client_config", None)
    if config is not None:
        try:
            config.timeout = command_s
            applied["command_timeout"] = command_s
        except Exception:  # noqa: BLE001
            pass
        try:
            import urllib3
            retries = urllib3.Retry(total=1, connect=1, read=0, redirect=0, status=0)
            config.init_args_for_pool_manager = {"init_args_for_pool_manager": {"retries": retries}}
            executor._conn = executor._get_connection_manager()  # a fresh pool with the timeout and no read retries
            applied["retries"] = True
        except Exception:  # noqa: BLE001  (selenium internals changed: the timeout above still applies per request)
            pass
    try:
        driver.set_page_load_timeout(page_load_s)
        applied["page_load"] = page_load_s
    except Exception:  # noqa: BLE001
        pass
    try:
        driver.set_script_timeout(script_s)
        applied["script"] = script_s
    except Exception:  # noqa: BLE001
        pass
    return applied


def _count_displays(system: Optional[str] = None) -> int:
    """Attached displays: macOS system_profiler, Windows GetSystemMetrics(SM_CMONITORS); 1 elsewhere / when unknown."""
    system = system or oscompat.system()
    if system == "Darwin":
        out = subprocess.run(["system_profiler", "SPDisplaysDataType"], capture_output=True, text=True,
                             encoding="utf-8", errors="replace", timeout=10).stdout
        return max(1, out.count("Resolution:"))
    if system == "Windows":
        import ctypes
        return max(1, int(ctypes.windll.user32.GetSystemMetrics(80)))  # 80 = SM_CMONITORS (visible monitors)
    return 1


def display_count() -> int:
    """Number of attached displays (cached 60 s; 1 when unknown)."""
    if time.time() - _displays["checked"] > 60:
        count = 1
        try:
            count = _count_displays()
        except Exception:  # noqa: BLE001
            pass
        _displays.update(checked=time.time(), count=count)
    return _displays["count"]


def onscreen_position(position: str) -> str:
    """The configured window position (e.g. a second monitor at -2520,-244) only while a second display is attached;
    otherwise the main screen, so a sign-in window is never opened where nobody can see it (14 Dec 2026)."""
    try:
        x, y = (int(v) for v in position.split(","))
    except ValueError:
        return position
    if (x < 0 or y < 0) and display_count() < 2:
        return MAIN_SCREEN_POSITION
    return position


SLOT_OVERRIDES = {"xiaomi": 1}


def debug_port(brand_directory: str, account: int) -> int:
    """Stable per store × profile. Accounts 1–9: 9400 + (store slot × 10) + account (unchanged, keeps open sessions).
    Accounts 10–40 (12 Dec 2026, up to 40 per store): 12000 + (store slot × 40) + account, a separate range."""
    # 19 Dec 2026 01:10: crc32('apple') % 50 == crc32('xiaomi') % 50 == 38, so Mi re-attached to Apple's profile-1
    # window. Fixed slots for stores added later keep every existing store's ports unchanged.
    slot = SLOT_OVERRIDES.get(brand_directory, zlib.crc32(brand_directory.encode()) % 50)
    if int(account) <= 9:
        return BASE_PORT + slot * 10 + int(account)
    return BASE_PORT + 2600 + slot * 40 + int(account)


def devtools_alive(port: int) -> bool:
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/json/version", timeout=1.5) as response:
            return response.status == 200
    except Exception:
        return False


def has_pages(port: int) -> bool:
    """True if that Chrome still has at least one open tab (re-attaching to a window-less Chrome hangs ~60 s)."""
    import json
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/json/list", timeout=1.5) as response:
            return any(t.get("type") == "page" for t in json.loads(response.read() or b"[]"))
    except Exception:
        return False


def port_free(port: int) -> bool:
    """True when nothing listens on 127.0.0.1:port and this user may listen there (Chrome can take it). False when
    another program holds it, or (Windows) the port sits in a range the system reserved (Hyper-V / WSL / Docker
    'excludedportrange', bind fails with WSAEACCES)."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        if not oscompat.is_windows():  # like Chrome: a port left in TIME_WAIT by a closed window counts as free
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind(("127.0.0.1", int(port)))
        return True
    except OSError:
        return False
    finally:
        sock.close()


def profile_owner_pid(profile_dir: Path) -> Optional[int]:
    """PID of the Chrome that holds this profile's lock, if it is running on this machine."""
    if oscompat.is_windows():
        return _win_profile_owner_pid(profile_dir)
    lock = Path(profile_dir) / "SingletonLock"
    try:
        target = os.readlink(lock)  # "<hostname>-<pid>"
    except OSError:
        return None
    host, _, pid_text = target.rpartition("-")
    if not pid_text.isdigit():
        return None
    pid = int(pid_text)
    if host and host.split(".")[0] != socket.gethostname().split(".")[0]:
        return None
    command = _ps(pid, "command")
    if not command:
        return None
    if "Z" in _ps(pid, "stat"):
        # Chrome already exited but its leftover chromedriver has not collected it: still "holds" the lock.
        parent = _ps(pid, "ppid")
        return pid if parent.isdigit() and "chromedriver" in _ps(int(parent), "command") else None
    # Only ever touch a Chrome process started for THIS automation profile.
    if "chrome" not in command.lower() or not any(k in command for k in _profile_keys(profile_dir)):
        return None
    return pid


def _ps(pid: int, field: str) -> str:
    """One `ps` column for pid (macOS / Linux only; '' on Windows, which has no ps)."""
    if oscompat.is_windows():
        return ""
    try:
        return subprocess.run(["ps", "-p", str(pid), "-o", f"{field}="], capture_output=True, text=True,
                              encoding="utf-8", errors="replace", timeout=5).stdout.strip()
    except Exception:
        return ""


def _running(pid: int) -> bool:
    """Alive and not a zombie (an exited Chrome whose parent chromedriver has not collected it)."""
    if oscompat.is_windows():
        return oscompat.pid_alive(pid)  # never os.kill(pid, 0) on Windows: that terminates the process
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    return "Z" not in _ps(pid, "stat")


# ---- Windows (27 Dec 2026, step 8): no SingletonLock symlink (Chrome keeps a plain 'lockfile'), no ps, no SIGTERM.
# 27 Dec 2026 (Windows audit P0-4): UTF8Encoding($false) = UTF-8 WITHOUT a BOM preamble ([Text.Encoding]::UTF8 carries
# one, and a leading U+FEFF made json.loads fail, so every lookup silently said "no Chrome of ours").
_WIN_PS_SCRIPT = (
    "[Console]::OutputEncoding = New-Object System.Text.UTF8Encoding $false; "
    "Get-CimInstance Win32_Process -Filter \"Name='chrome.exe' OR Name='chromedriver.exe'\" | "
    "Select-Object ProcessId, ParentProcessId, Name, CommandLine | ConvertTo-Json -Compress")
_win_ps_failures = 0  # the first failure is logged as a warning, later ones only at debug level (no log flood)


def _win_ps_failed(why: str) -> List[dict]:
    global _win_ps_failures
    _win_ps_failures += 1
    level = logging.WARNING if _win_ps_failures == 1 else logging.DEBUG
    _log.log(level, "Windows process list (PowerShell Get-CimInstance) failed: %s - Chrome windows of this app "
                    "cannot be recognised, so re-attaching to an open profile is not possible", why[:300])
    return []


def _win_processes() -> List[dict]:
    """[{'pid', 'ppid', 'name', 'cmd'}] for every chrome.exe / chromedriver.exe of this machine ([] when unknown).

    Empty output with exit code 0 means no such process. A failed PowerShell (blocked by policy, missing, timed out,
    non-JSON output) is logged (once as a warning) instead of being swallowed silently."""
    try:
        res = subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
                              "-Command", _WIN_PS_SCRIPT], capture_output=True, text=True, encoding="utf-8",
                             errors="replace", timeout=30, **oscompat.no_window_kwargs())
    except Exception as exc:  # noqa: BLE001
        return _win_ps_failed(f"{type(exc).__name__}: {exc}")
    out = (res.stdout or "").lstrip("\ufeff").strip()  # a BOM can still come from a profile / host override
    code = getattr(res, "returncode", 0)
    if code not in (0, None) and not out:
        return _win_ps_failed(f"exit code {code}: {(getattr(res, 'stderr', '') or '').strip()}")
    try:
        data = json.loads(out) if out else []
    except ValueError:
        return _win_ps_failed(f"output is not JSON: {out[:120]!r}")
    if isinstance(data, dict):  # ConvertTo-Json gives a bare object for a single process
        data = [data]
    rows = []
    for item in data if isinstance(data, list) else []:
        try:
            rows.append({"pid": int(item.get("ProcessId")), "ppid": int(item.get("ParentProcessId") or 0),
                         "name": str(item.get("Name") or ""), "cmd": str(item.get("CommandLine") or "")})
        except (TypeError, ValueError, AttributeError):
            continue
    return rows


def win_split(cmdline: str) -> List[str]:
    """Split a Windows command line like CommandLineToArgvW (quotes, 2n / 2n+1 backslashes before a quote)."""
    args, cur, in_quotes, have, i, n = [], [], False, False, 0, len(cmdline or "")
    while i < n:
        c = cmdline[i]
        if c == "\\":
            j = i
            while j < n and cmdline[j] == "\\":
                j += 1
            count = j - i
            if j < n and cmdline[j] == '"':
                cur.append("\\" * (count // 2))
                if count % 2:
                    cur.append('"')
                    j += 1
                i, have = j, True
                continue
            cur.append("\\" * count)
            i, have = j, True
            continue
        if c == '"':
            in_quotes, have = not in_quotes, True
        elif c in " \t" and not in_quotes:
            if have:
                args.append("".join(cur))
                cur, have = [], False
        else:
            cur.append(c)
            have = True
        i += 1
    if have:
        args.append("".join(cur))
    return args


def _win_norm(path: str) -> str:
    """Windows path key: no \\?\\ prefix, normalised separators, case-insensitive."""
    path = str(path or "").strip().strip('"')
    if path.startswith("\\\\?\\"):
        path = path[4:]
    return ntpath.normcase(ntpath.normpath(path)) if path else ""


def _win_user_data_dir(cmdline: str) -> str:
    for arg in win_split(cmdline):
        if arg.startswith("--user-data-dir="):
            return arg.split("=", 1)[1]
    return ""


def _win_profile_owner_pid(profile_dir) -> Optional[int]:
    """The chrome.exe BROWSER process (no --type=: renderers / GPU / crashpad also carry --user-data-dir) whose
    --user-data-dir is exactly this profile folder (account_1 never matches account_10)."""
    try:
        wanted = {_win_norm(str(profile_dir)), _win_norm(str(Path(profile_dir).resolve()))}
    except OSError:
        wanted = {_win_norm(str(profile_dir))}
    wanted.discard("")
    for proc in _win_processes():
        if proc["name"].lower() != "chrome.exe" or "--type=" in proc["cmd"]:
            continue
        if _win_norm(_win_user_data_dir(proc["cmd"])) in wanted:
            return proc["pid"]
    return None


def _win_parent_driver(pid: int, procs: Optional[dict] = None) -> Optional[int]:
    procs = procs if procs is not None else {p["pid"]: p for p in _win_processes()}
    parent = procs.get(procs.get(pid, {}).get("ppid"))
    return parent["pid"] if parent and parent["name"].lower() == "chromedriver.exe" else None


def _taskkill(pid: int, force: bool) -> None:
    cmd = ["taskkill", "/PID", str(int(pid)), "/T"] + (["/F"] if force else [])
    try:
        subprocess.run(cmd, capture_output=True, timeout=15, **oscompat.no_window_kwargs())
    except Exception:  # noqa: BLE001
        pass


def close_via_devtools(port: int) -> bool:
    """Ask the Chrome on DevTools `port` to quit normally (CDP Browser.close: cookies saved, works headless).
    True when the command was sent."""
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{int(port)}/json/version", timeout=2) as response:
            ws_url = json.loads(response.read() or b"{}").get("webSocketDebuggerUrl")
        if not ws_url:
            return False
        import websocket  # websocket-client, a selenium dependency
        conn = websocket.create_connection(ws_url, timeout=5, suppress_origin=True)
        try:
            conn.send(json.dumps({"id": 1, "method": "Browser.close"}))
            try:
                conn.recv()
            except Exception:  # noqa: BLE001 - Chrome may drop the socket while it quits
                pass
        finally:
            try:
                conn.close()
            except Exception:  # noqa: BLE001
                pass
        return True
    except Exception:  # noqa: BLE001
        return False


def _wait_gone(pid: int, timeout_s: float, step: float = 0.3) -> bool:
    deadline = time.time() + timeout_s
    while time.time() < deadline and _running(pid):
        time.sleep(step)
    return not _running(pid)


def _win_close_profile_window(pid: int, timeout_s: float, port: Optional[int]) -> bool:
    procs = {p["pid"]: p for p in _win_processes()}
    driver_pid = _win_parent_driver(pid, procs)
    # DevTools only when THIS Chrome was started with that port (never quit another store's window on a mixed port)
    own_port = port is not None and pid in procs and \
        f"--remote-debugging-port={int(port)}" in win_split(procs[pid]["cmd"])
    gone = False
    if own_port and close_via_devtools(port):
        gone = _wait_gone(pid, timeout_s / 2)
    if not gone:
        _taskkill(pid, force=False)  # WM_CLOSE to its windows: a normal quit (a headless Chrome has none)
        gone = _wait_gone(pid, timeout_s / 2)
    if not gone:
        # last resort (a headless window without a DevTools port): end the tree; cookies saved earlier are kept
        _taskkill(pid, force=True)
        gone = _wait_gone(pid, 5)
    if gone and driver_pid:
        _taskkill(driver_pid, force=True)  # the leftover chromedriver from the earlier server run
        _wait_gone(driver_pid, 5, 0.2)
    return gone


def close_profile_window(pid: int, timeout_s: float = 15.0, port: Optional[int] = None) -> bool:
    """Ask that Chrome to quit (SIGTERM = normal shutdown, cookies saved). True once it has exited.
    Its leftover chromedriver (from the earlier server run) is stopped too, so the profile is unlocked.
    Windows: DevTools Browser.close (when `port` is given), then taskkill /T, then taskkill /T /F."""
    if oscompat.is_windows():
        return _win_close_profile_window(pid, timeout_s, port)
    parent = _ps(pid, "ppid")
    driver_pid = int(parent) if parent.isdigit() and "chromedriver" in _ps(int(parent), "command") else None
    try:
        os.kill(pid, signal.SIGTERM)
    except OSError:
        pass
    deadline = time.time() + timeout_s
    while time.time() < deadline and _running(pid):
        time.sleep(0.3)
    if _running(pid):
        return False
    if driver_pid:
        try:
            os.kill(driver_pid, signal.SIGTERM)
        except OSError:
            pass
        end = time.time() + 5
        while time.time() < end and _running(driver_pid):
            time.sleep(0.2)
    return True


# ---- 28 Dec 2026 (public app, step-15 fix): attach ONLY to this data root's own Chrome. A DevTools port is just a number:
# another program, another install, or the owner's live app may hold it. Before any chromedriver attach (and before any
# HTTP request to the port) the Chrome that holds THIS profile folder (SingletonLock / Windows process list) must have
# been started with exactly --user-data-dir=<profile> and --remote-debugging-port=<port>; only then is it ours.
class NotOurChrome(RuntimeError):
    """The Chrome on that DevTools port was not started by this app for this profile: never attached."""


_PORT_ARG_RE = re.compile(r"(?:^|\s)--remote-debugging-port=(\d+)(?=\s|$)")


def process_cmdline(pid: int) -> str:
    """Full command line of a process ('' when unknown). Linux: /proc (exact argv joined by spaces); macOS: ps -ww;
    Windows: the PowerShell process list."""
    if pid is None:
        return ""
    if oscompat.is_windows():
        return next((p["cmd"] for p in _win_processes() if p["pid"] == int(pid)), "")
    proc = Path(f"/proc/{int(pid)}/cmdline")
    try:
        if proc.exists():
            return proc.read_bytes().replace(b"\0", b" ").decode("utf-8", "replace").strip()
    except OSError:
        pass
    try:
        return subprocess.run(["ps", "-ww", "-p", str(int(pid)), "-o", "command="], capture_output=True, text=True,
                              encoding="utf-8", errors="replace", timeout=5).stdout.strip()
    except Exception:  # noqa: BLE001
        return ""


def _profile_keys(profile_dir) -> set:
    keys = {str(profile_dir)}
    try:
        keys.add(str(Path(profile_dir).resolve()))
    except OSError:
        pass
    keys.discard("")
    return keys


def cmdline_user_data_dir_is(cmd: str, profile_dir) -> bool:
    """True when the command line carries --user-data-dir=<exactly this profile folder> (account_1 never matches
    account_10; paths with spaces work)."""
    if not cmd:
        return False
    if oscompat.is_windows():
        wanted = {_win_norm(k) for k in _profile_keys(profile_dir)}
        return _win_norm(_win_user_data_dir(cmd)) in wanted
    return any(re.search(r"(?:^|\s)--user-data-dir=" + re.escape(k) + r"/?(?=\s|$)", cmd) for k in _profile_keys(profile_dir))


def cmdline_devtools_port(cmd: str) -> Optional[int]:
    """The --remote-debugging-port of a Chrome command line (None when it has none)."""
    if oscompat.is_windows():
        for arg in win_split(cmd or ""):
            if arg.startswith("--remote-debugging-port=") and arg.split("=", 1)[1].isdigit():
                return int(arg.split("=", 1)[1])
        return None
    match = _PORT_ARG_RE.search(cmd or "")
    return int(match.group(1)) if match else None


def profile_devtools_port(profile_dir) -> Optional[int]:
    """DevTools port THIS profile's own Chrome was started with (from its command line; no network). None when the
    profile's Chrome is not running, has no port, or the lock holder is not a Chrome started on this folder."""
    pid = profile_owner_pid(profile_dir)
    if not pid:
        return None
    cmd = process_cmdline(pid)
    if not cmdline_user_data_dir_is(cmd, profile_dir):
        return None
    port = cmdline_devtools_port(cmd)
    return port if port and port > 0 else None


def profile_is_headless(profile_dir) -> Optional[bool]:
    """30 Dec 2026: True when THIS profile's running Chrome was started headless (a background read), False when it has
    a window on screen, None when the profile's Chrome is not running or its command line is unknown."""
    pid = profile_owner_pid(profile_dir)
    if not pid:
        return None
    cmd = process_cmdline(pid)
    if not cmdline_user_data_dir_is(cmd, profile_dir):
        return None
    return "--headless" in cmd


def owns_port(port: int, profile_dir) -> bool:
    """True only when the Chrome holding THIS profile folder was started with --remote-debugging-port=port and
    answers /json/version there. A Chrome of another profile / install / program on the port -> False (and no HTTP
    request is ever sent to it)."""
    try:
        port = int(port)
    except (TypeError, ValueError):
        return False
    return profile_devtools_port(profile_dir) == port and devtools_alive(port)


def own_devtools_port(profile_dir) -> Optional[int]:
    """The DevTools port of this profile's own running Chrome when it answers there (verified), else None."""
    port = profile_devtools_port(profile_dir)
    return port if port and devtools_alive(port) else None


def free_port() -> int:
    """A port nothing listens on right now (chosen by the OS, in its ephemeral range: never one of the fixed blocks)."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])
    finally:
        sock.close()


def launch_port(preferred: int, log=None) -> int:
    """Port for a NEW Chrome of this profile: `preferred` when free; otherwise (another Chrome / program holds it, or
    Windows reserved it) a free port picked by the OS - never the busy one, never attached to."""
    if port_free(preferred):
        return int(preferred)
    other = free_port()
    if log:
        try:
            log(f"DevTools port {preferred} is used by another program or another Chrome (not this app's); "
                f"using port {other} for this window instead.")
        except Exception:  # noqa: BLE001
            pass
    return other


def attach_to_profile(profile_dir, port: Optional[int] = None, options=None):
    """A chromedriver session ATTACHED (debugger_address) to this profile's own Chrome. Raises NotOurChrome when the
    Chrome on the port is not this profile's (another install, the owner's live app, another program) or none runs.
    End it with end_session(driver) (quits chromedriver; the attached Chrome keeps running)."""
    own = profile_devtools_port(profile_dir)
    if port is None:
        port = own
    if port is None or own != int(port) or not devtools_alive(int(port)):
        if port is not None and own != int(port) and not port_free(int(port)):
            raise NotOurChrome(f"port {port} is used by another Chrome; not ours (nothing was attached)")
        raise NotOurChrome(f"this app's Chrome for {Path(str(profile_dir)).name} is not running"
                           + (f" on port {port}" if port is not None else ""))
    from selenium import webdriver
    opts = options if options is not None else webdriver.ChromeOptions()
    opts.debugger_address = f"127.0.0.1:{int(port)}"
    return webdriver.Chrome(options=opts)


def stop_service(driver) -> None:
    """Stop only this session's chromedriver process (no WebDriver command: works for a dead session too)."""
    service = getattr(driver, "service", None)
    try:
        if service is not None and callable(getattr(service, "stop", None)):
            service.stop()
            return
    except Exception:  # noqa: BLE001
        pass
    try:
        process = getattr(service, "process", None)
        if process is not None and process.poll() is None:
            process.terminate()
    except Exception:  # noqa: BLE001
        pass


def end_session(driver, close_tab: bool = False) -> None:
    """End a chromedriver session so its chromedriver process never leaks: optionally close our own tab first (never
    the window's last one), then driver.quit() (an attached / detached Chrome keeps running; chromedriver stops). If
    quit fails, the chromedriver service is stopped directly. Never raises."""
    if driver is None:
        return
    if close_tab:
        try:
            if len(driver.window_handles) > 1:
                driver.close()
        except Exception:  # noqa: BLE001
            pass
    try:
        driver.quit()
    except Exception:  # noqa: BLE001
        stop_service(driver)


# ---- 18 Dec 2026 (docs/RESEARCH_STAY_SIGNED_IN_2026-12-18.md, option 1): chromedriver always starts Chrome with
# --use-mock-keychain --password-store=basic, so a store profile's saved login cookies are locked with that "mock" key.
# A plain Chrome started on the same folder WITHOUT the two flags uses the macOS Keychain key instead: it cannot read
# the login (the account looks signed out) and writes cookies the app cannot read (14 Dec: Flipkart 6-8, Amazon 4,
# JioMart 4 lost that way; 18 Dec: Reliance profile 1 through the Reliance search). Every launch of a STORE profile that
# does not go through chromedriver must use launch_profile_cmd (test_keep_signed_in scans the code for it).
# Mailbox profiles (chrome-profiles/mailbox/*) are the opposite: their logins were saved by plain Chrome, so they must
# stay plain (no flags, never chromedriver).
_APP_PATHS_KEY = r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\chrome.exe"


def _win_registry_chrome() -> list:
    """chrome.exe registered by Chrome's installer (App Paths; per-user first, then machine-wide). [] elsewhere."""
    try:
        import winreg
    except ImportError:  # not Windows
        return []
    found = []
    for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
        try:
            with winreg.OpenKey(hive, _APP_PATHS_KEY) as key:
                value, _ = winreg.QueryValueEx(key, "")
        except OSError:
            continue
        value = str(value or "").strip().strip('"')
        if value:
            found.append(value)
    return found


def chrome_candidates(system: Optional[str] = None, env: Optional[dict] = None, registry=None) -> list:
    """Standard Google Chrome install locations for this OS, most likely first (27 Dec 2026: macOS, Windows, Linux).
    `system` = platform.system() value ('Darwin' / 'Windows' / 'Linux'); `env` = the environment to read (tests);
    `registry` = callable giving the Windows App Paths entries (default: read the real registry)."""
    import shutil
    system = system or oscompat.system()
    env = os.environ if env is None else env
    out = []
    if system == "Darwin":
        app = "Google Chrome.app/Contents/MacOS/Google Chrome"
        out += [f"/Applications/{app}"]
        if env.get("HOME"):
            out.append(posixpath.join(env["HOME"], "Applications", app))  # POSIX path on any host (tests on Windows)
    elif system == "Windows":
        for var in ("PROGRAMFILES", "PROGRAMFILES(X86)", "LOCALAPPDATA", "PROGRAMW6432"):
            base = env.get(var)
            if base:
                out.append(ntpath.join(base, "Google", "Chrome", "Application", "chrome.exe"))
        out += [r"C:\Program Files\Google\Chrome\Application\chrome.exe",
                r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe"]
        try:  # a Chrome installed somewhere else (other drive / custom folder) is still found
            out += list((registry or _win_registry_chrome)())
        except Exception:  # noqa: BLE001
            pass
    else:  # Linux and other Unix
        for name in ("google-chrome", "google-chrome-stable", "chromium", "chromium-browser"):
            found = shutil.which(name, path=env.get("PATH"))
            if found:
                out.append(found)
        out += ["/usr/bin/google-chrome", "/usr/bin/google-chrome-stable", "/opt/google/chrome/chrome",
                "/usr/bin/chromium", "/usr/bin/chromium-browser", "/snap/bin/chromium"]
    seen, unique = set(), []
    for c in out:
        if c not in seen:
            seen.add(c)
            unique.append(c)
    return unique


def find_chrome_binary(system: Optional[str] = None, env: Optional[dict] = None, exists=None, registry=None) -> str:
    """AUTOMATION_CHROME_BINARY when set; else the first standard install location that exists; else the first
    candidate (so an error names the expected place). Chromedriver sessions do not need this (Selenium Manager finds
    Chrome); plain launches (launch_profile_cmd, mailbox windows) do."""
    env = os.environ if env is None else env
    override = str(env.get("AUTOMATION_CHROME_BINARY") or "").strip()
    if override:
        return override
    exists = exists or (lambda c: Path(c).is_file())
    candidates = chrome_candidates(system, env, registry)
    return next((c for c in candidates if exists(c)), candidates[0] if candidates else "google-chrome")


CHROME_BINARY = find_chrome_binary()
# Same two flags on every OS (27 Dec 2026, step 8), because chromedriver adds both on every desktop OS and a plain launch
# must open the profile exactly as chromedriver does:
#   macOS   - the cookie key comes from a mock keychain instead of the login Keychain (the reason for the rule above);
#   Linux   - "basic" = Chrome's built-in key instead of GNOME Keyring / KWallet;
#   Windows - both are ignored: cookies are protected with the user's DPAPI key plus Chrome's App-Bound Encryption
#             (Chrome 127+), which ties them to this Windows user on this machine AND to the installed chrome.exe.
#             A profile folder copied from another computer or user therefore opens signed out: store profiles must
#             be signed in on the Windows laptop itself, and every launch must use the same chrome.exe
#             (launch_options_binary below pins chromedriver to CHROME_BINARY for that reason).
PROFILE_KEY_FLAGS = ("--use-mock-keychain", "--password-store=basic")


def launch_options_binary() -> Optional[str]:
    """The Chrome executable chromedriver should start: CHROME_BINARY when that file exists (so chromedriver sessions
    and plain launches always use the same Chrome; on Windows a different chrome.exe, e.g. a downloaded 'Chrome for
    Testing', could not read the App-Bound-encrypted logins). None = let Selenium Manager choose."""
    try:
        return CHROME_BINARY if CHROME_BINARY and Path(CHROME_BINARY).is_file() else None
    except OSError:
        return None


_UA_PLATFORM = {"Darwin": "Macintosh; Intel Mac OS X 10_15_7", "Windows": "Windows NT 10.0; Win64; x64",
                "Linux": "X11; Linux x86_64"}


def desktop_user_agent(chrome_version: str, system: Optional[str] = None) -> str:
    """A normal desktop Chrome user agent for THIS OS (a headless window replaces 'HeadlessChrome'). The platform part
    must match the real OS: a Mac UA on Windows contradicts navigator.platform and the UA client hints, which bot
    checks notice (before 27 Dec 2026 every OS sent the macOS string)."""
    platform_part = _UA_PLATFORM.get(system or oscompat.system(), _UA_PLATFORM["Linux"])
    return (f"Mozilla/5.0 ({platform_part}) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/{chrome_version} "
            "Safari/537.36")
_FIXED_PREFIXES = ("--user-data-dir=", "--password-store=", "--use-mock-keychain", "--remote-debugging-port=")


def launch_profile_cmd(user_data_dir, port, headless: bool = False, extra=()) -> list:
    """Command line for a plain (non-chromedriver) Chrome on a STORE profile: always with --use-mock-keychain and
    --password-store=basic (the key chromedriver uses), plus --no-first-run --no-default-browser-check. `port` None = no
    DevTools port. `extra` keeps its order and goes last (a start URL belongs at its end); an extra argument that would
    change the profile folder, port or cookie key is dropped."""
    cmd = [CHROME_BINARY, f"--user-data-dir={user_data_dir}", *PROFILE_KEY_FLAGS]
    if port is not None:
        cmd.append(f"--remote-debugging-port={int(port)}")
    if headless:
        cmd.append("--headless=new")
    cmd += ["--no-first-run", "--no-default-browser-check"]
    for arg in extra or ():
        arg = str(arg)
        if arg.startswith(_FIXED_PREFIXES) or (headless and arg.startswith("--headless")) or arg in cmd:
            continue
        cmd.append(arg)
    return cmd
