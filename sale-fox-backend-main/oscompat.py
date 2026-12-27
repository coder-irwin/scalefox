"""Small operating-system differences in one place (27 Dec 2026, public app step 8: Windows 10/11 + macOS + Linux).

Standard library only; safe to import before anything else. Every helper takes the platform from `system()` so a test
can pretend to be Windows on a Mac (patch oscompat.system).

- detached_kwargs():  Popen keyword arguments for a process that must outlive this server (a Chrome window).
                      POSIX: start_new_session=True. Windows: DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP
                      (start_new_session is silently ignored there).
- no_window_kwargs(): Popen / run keyword arguments for a helper console tool (curl, taskkill, powershell): on Windows
                      CREATE_NO_WINDOW, so no black console window flashes on the user's screen.
- pid_alive(pid):     True while the process runs. Never os.kill(pid, 0) on Windows: there os.kill calls
                      TerminateProcess, i.e. it KILLS the process instead of checking it.
- replace_file(a, b): os.replace with a short retry on Windows, where the target cannot be replaced while another
                      thread / the virus scanner has it open (PermissionError); same as os.replace elsewhere.
- restrict_to_current_user(path): only this user may read / write the file. POSIX: chmod 0600. Windows (where 0600
                      does nothing): icacls <path> /inheritance:r /grant:r DOMAIN\\user:F, the same command the
                      installer uses for api_token. Call it AFTER the final write / rename (a renamed temp file keeps
                      the folder's inherited ACL).
"""
from __future__ import annotations

import logging
import os
import platform
import subprocess
import time

logger = logging.getLogger("oscompat")

# Windows process creation flags (values from winbase.h; defined here so the module imports on every OS)
DETACHED_PROCESS = 0x00000008
CREATE_NEW_PROCESS_GROUP = 0x00000200
CREATE_NO_WINDOW = 0x08000000
_STILL_ACTIVE = 259
_PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
_ERROR_ACCESS_DENIED = 5


def system() -> str:
    """platform.system(): 'Darwin', 'Windows' or 'Linux' (patched by tests)."""
    return platform.system()


def is_windows() -> bool:
    return system() == "Windows"


def detached_kwargs() -> dict:
    """Popen keyword arguments for a child that keeps running when this server stops (and gets no Ctrl+C from it)."""
    if is_windows():
        return {"creationflags": DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP}
    return {"start_new_session": True}


def no_window_kwargs() -> dict:
    """Popen / run keyword arguments for a short helper console program (no console window on Windows)."""
    return {"creationflags": CREATE_NO_WINDOW} if is_windows() else {}


def _win_pid_alive(pid: int) -> bool:  # pragma: no cover - Windows only (mocked in tests)
    import ctypes
    from ctypes import wintypes
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
    handle = kernel32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
    if not handle:
        # exists but belongs to someone else (access denied) = alive; any other error = no such process
        return ctypes.get_last_error() == _ERROR_ACCESS_DENIED
    try:
        code = wintypes.DWORD()
        if not kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
            return False
        return code.value == _STILL_ACTIVE
    finally:
        kernel32.CloseHandle(handle)


def pid_alive(pid) -> bool:
    """True while process `pid` exists (POSIX: may still be a zombie; callers that care check `ps`)."""
    try:
        pid = int(pid)
    except (TypeError, ValueError):
        return False
    if pid <= 0:
        return False
    if is_windows():
        try:
            return _win_pid_alive(pid)
        except Exception:  # noqa: BLE001 - ctypes unavailable: assume gone rather than guess
            return False
    try:
        os.kill(pid, 0)
    except PermissionError:
        return True  # exists, owned by another user
    except OSError:
        return False
    return True


def replace_file(src, dst, attempts: int = 20, delay_s: float = 0.05) -> None:
    """os.replace(src, dst); on Windows retried for ~1 s while the target is briefly open elsewhere."""
    if not is_windows():
        os.replace(src, dst)
        return
    for attempt in range(max(1, attempts)):
        try:
            os.replace(src, dst)
            return
        except PermissionError:
            if attempt == attempts - 1:
                raise
            time.sleep(delay_s)


def windows_user(env=None) -> str:
    """DOMAIN\\user for icacls (installer/install.py windows_user, same rule)."""
    env = os.environ if env is None else env
    user = env.get("USERNAME") or "user"
    domain = env.get("USERDOMAIN")
    return f"{domain}\\{user}" if domain else user


def icacls_command(path, user: str) -> list:
    """Windows equivalent of chmod 600 (identical to installer/install.py icacls_command): drop inherited entries,
    grant only `user` full control."""
    return ["icacls", str(path), "/inheritance:r", "/grant:r", f"{user}:F"]


def restrict_to_current_user(path) -> bool:
    """Make `path` readable / writable by the current user only. True when applied; False (logged, never raised)
    when it could not be (missing file, icacls failure): callers keep working, the file stays as it was."""
    path = str(path)
    if not os.path.exists(path):
        return False
    if not is_windows():
        try:
            os.chmod(path, 0o600)
            return True
        except OSError as exc:
            logger.warning("could not restrict %s to this user: %s", os.path.basename(path), exc)
            return False
    try:
        proc = subprocess.run(icacls_command(path, windows_user()), capture_output=True, text=True,
                              encoding="utf-8", errors="replace", timeout=30, **no_window_kwargs())
    except (OSError, subprocess.SubprocessError) as exc:
        logger.warning("could not restrict %s to this user (icacls: %s)", os.path.basename(path), exc)
        return False
    if proc.returncode != 0:
        logger.warning("could not restrict %s to this user (icacls exit %s: %s)", os.path.basename(path),
                       proc.returncode, (proc.stderr or proc.stdout or "").strip()[-200:])
        return False
    return True
