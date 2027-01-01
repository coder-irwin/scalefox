#!/usr/bin/env python3
"""Scalefox installer (macOS, Windows, Linux). Standard library only, Python 3.9+.

    python install.py                 install, or repair an existing install (safe to re-run)
    python install.py --latest        re-run and move to the newest published release
    python install.py --uninstall     remove the app and autostart; your data folder is KEPT
    python install.py --uninstall --delete-data   also delete the data folder (asks you to confirm)

Every step is printed and appended to <install root>/installer.log.

Layout:
    install root  macOS / Linux ~/Scalefox        Windows %LOCALAPPDATA%\\Scalefox      (code, venv-<tag>, launcher)
    data root     macOS / Linux ~/ScalefoxData    Windows %LOCALAPPDATA%\\ScalefoxData  (never touched by updates)
Start at login: macOS LaunchAgent in.scalefox.user; Windows scheduled task "Scalefox"; Linux systemd --user unit
scalefox.service (fallback: an XDG autostart entry ~/.config/autostart/scalefox.desktop when systemd --user is not
available).
Overrides (tests): SCALEFOX_HOME, SCALEFOX_DATA_DIR, SCALEFOX_PORT.
"""
from __future__ import annotations

import argparse
import contextlib
import datetime as _dt
import hashlib
import json
import logging
import os
import platform
import plistlib
import re
import secrets
import shutil
import socket
import stat
import subprocess
import sys
import tarfile
import time
import urllib.error
import urllib.request
import webbrowser
import zipfile
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Dict, List, Optional, Tuple
from xml.sax.saxutils import escape as xml_escape

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))
import launcher as L  # noqa: E402  (shared paths/health/stop helpers; lives next to this file)

INSTALLER_VERSION = "1.0.0"
APP_NAME = "Scalefox"

# Public repo. PLACEHOLDER until the owner publishes it: set both before the first public release
# (scripts/release.py refuses to release while an OWNER/ placeholder is left). Installs use GITHUB_REPO's
# PUBLISHED GitHub Releases only, exactly like updater/update.py; REPO_URL is the human-facing address.
REPO_URL = "https://github.com/coder-irwin/scalefox.git"
GITHUB_REPO = "coder-irwin/scalefox"
GITHUB_API = "https://api.github.com"
# Test/override hooks (same idea as the updater's `api` argument): SCALEFOX_GITHUB_API, SCALEFOX_GITHUB_REPO.

LAUNCHD_LABEL = "in.scalefox.user"
FORBIDDEN_LAUNCHD_LABELS = ("com.scalefox.app",)  # reserved for the developer build; never touched
WINDOWS_TASK_NAME = "Scalefox"
TASK_RETRY_INTERVAL = "PT5M"  # the task starts the launcher again this often if it is not running (see windows_task_xml)
SYSTEMD_UNIT = "scalefox.service"          # Linux: systemd --user unit (~/.config/systemd/user/scalefox.service)
XDG_DESKTOP_FILE = "scalefox.desktop"       # Linux: autostart fallback + app-menu link use this file name
PYTHON_VERSION = "3.12"
CHROME_DOWNLOAD_URL = "https://www.google.com/chrome/"
# 28 Dec 2026 (owner: one-click setup on a fresh Windows laptop): Google's own Chrome installer, tagged for a PER-USER
# install (needsadmin=false: no administrator rights, no UAC prompt). It is run only after Windows confirms the file is
# validly signed by Google LLC (Get-AuthenticodeSignature).
CHROME_INSTALLER_URL = ("https://dl.google.com/tag/s/appguid%3D%7B8A69D345-D564-463C-AFF1-A69D9E530F96%7D"
                        "%26iid%3D%7B00000000-0000-0000-0000-000000000000%7D%26lang%3Den%26browser%3D4"
                        "%26usagestats%3D0%26appname%3DGoogle%2520Chrome%26needsadmin%3Dfalse"
                        "/update2/installers/ChromeSetup.exe")
CHROME_SIGNER_RE = re.compile(r"O=Google LLC\b")

# uv: pinned release, SHA-256 from the official release assets (astral-sh/uv 0.11.26).
UV_VERSION = "0.11.26"
UV_DOWNLOAD = "https://github.com/astral-sh/uv/releases/download/{version}/{asset}"
UV_ASSETS: Dict[Tuple[str, str], Tuple[str, str]] = {
    ("Darwin", "arm64"): ("uv-aarch64-apple-darwin.tar.gz",
                          "8f7fbf1708399b921857bce71e1d60f0d3ccf52a30caebc1c1a2f175dce13ab6"),
    ("Darwin", "x86_64"): ("uv-x86_64-apple-darwin.tar.gz",
                           "922b460202707dd5f4ccacbadbe7f6a546cc46e82a99bf50ca99a7977a78eddd"),
    ("Windows", "x86_64"): ("uv-x86_64-pc-windows-msvc.zip",
                            "4e1278ede866be6c0bf32d2f466cc6de7a9fb399ecf20c9ce2d186e52424be47"),
    ("Windows", "arm64"): ("uv-aarch64-pc-windows-msvc.zip",
                           "98246149741f558e25e45ecf2b0b20f34de0634269f2bf0dcb4012d4b6ba289a"),
    # Linux (glibc builds, as uv's own installer picks on glibc systems); 28 Dec 2026: from the release's
    # <asset>.sha256 files, and the downloaded archives hashed to the same values.
    ("Linux", "x86_64"): ("uv-x86_64-unknown-linux-gnu.tar.gz",
                          "6426a73c3837e6e2483ee344cbc00f36394d179afcba6183cb77437e67db4af0"),
    ("Linux", "arm64"): ("uv-aarch64-unknown-linux-gnu.tar.gz",
                         "befa1a59c91e96eb601b0fd9a97c03dd666f17baba644b2b4db9c59a767e387e"),
}

DATA_SUBDIRS = ("db", "cards", "chrome-profiles", "logs", "backups", "run")
COPY_IGNORE = (".git", "__pycache__", "*.pyc", "node_modules", ".venv", "venv", ".DS_Store", "_tmp",
               ".pytest_cache")
SEMVER_TAG = re.compile(r"^v(\d+)\.(\d+)\.(\d+)$")

log = logging.getLogger("scalefox.install")


class InstallError(Exception):
    def __init__(self, message: str, hint: str = ""):
        super().__init__(message)
        self.hint = hint


# =========================================================================== pure helpers (unit tested)

def normalize_arch(machine: str) -> str:
    m = (machine or "").lower()
    if m in ("arm64", "aarch64", "armv8", "arm64e"):
        return "arm64"
    if m in ("x86_64", "amd64", "x64"):
        return "x86_64"
    return m


def detect_arch(system: str, env: Optional[Dict[str, str]] = None) -> str:
    env = os.environ if env is None else env
    if system == "Windows":
        return normalize_arch(env.get("PROCESSOR_ARCHITEW6432") or env.get("PROCESSOR_ARCHITECTURE")
                              or platform.machine())
    arch = normalize_arch(platform.machine())
    if system == "Darwin" and arch == "x86_64":  # Python under Rosetta on Apple silicon
        try:
            out = subprocess.run(["sysctl", "-n", "hw.optional.arm64"], capture_output=True, text=True,
                                 timeout=10).stdout.strip()
            if out == "1":
                return "arm64"
        except (OSError, subprocess.SubprocessError):
            pass
    return arch


def uv_asset(system: str, arch: str) -> Tuple[str, str, str]:
    """(asset file name, sha256, binary name inside the archive)."""
    key = (system, arch)
    if key not in UV_ASSETS:
        raise InstallError(f"This computer ({system} {arch}) is not supported.",
                           "Scalefox supports macOS (Apple silicon / Intel), Windows 64-bit and Linux "
                           "(x86_64 / arm64).")
    asset, sha = UV_ASSETS[key]
    return asset, sha, ("uv.exe" if system == "Windows" else "uv")


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def extract_member(archive: Path, binary: str, dest: Path) -> None:
    """Copy the single file named `binary` (any folder) out of a .tar.gz or .zip; nothing else is extracted."""
    data = None
    if archive.name.endswith(".zip"):
        with zipfile.ZipFile(archive) as zf:
            for info in zf.infolist():
                if not info.is_dir() and info.filename.replace("\\", "/").rsplit("/", 1)[-1] == binary:
                    data = zf.read(info)
                    break
    else:
        with tarfile.open(archive, "r:gz") as tf:
            for member in tf.getmembers():
                if member.isfile() and member.name.rsplit("/", 1)[-1] == binary:
                    fh = tf.extractfile(member)
                    data = fh.read() if fh else None
                    break
    if not data:
        raise InstallError(f"{binary} not found inside {archive.name}")
    tmp = dest.with_name(dest.name + ".tmp")
    tmp.write_bytes(data)
    tmp.chmod(0o755)
    os.replace(tmp, dest)


def pick_latest_tag(tags: List[str]) -> Optional[str]:
    best = None
    for t in tags:
        m = SEMVER_TAG.match(t.strip())
        if m:
            key = tuple(int(x) for x in m.groups())
            if best is None or key > best[0]:
                best = (key, t.strip())
    return best[1] if best else None


def parse_ls_remote_tags(output: str) -> List[str]:
    tags = []
    for line in output.splitlines():
        parts = line.split("\t")
        if len(parts) == 2 and parts[1].startswith("refs/tags/"):
            name = parts[1][len("refs/tags/"):]
            if name.endswith("^{}"):
                name = name[:-3]
            tags.append(name)
    return sorted(set(tags))


def is_git_url(s: str) -> bool:
    return "://" in s or s.startswith("git@") or s.endswith(".git")


def lock_has_requirements(text: str) -> bool:
    for line in text.splitlines():
        line = line.strip()
        if line and not line.startswith("#"):
            return True
    return False


def launchagent_plist(python: str, launcher: str, install_root: str, data_root: str,
                      label: str = LAUNCHD_LABEL) -> dict:
    if label in FORBIDDEN_LAUNCHD_LABELS:
        raise InstallError(f"Refusing to use LaunchAgent label {label} (reserved).")
    logs = str(PurePosixPath(data_root) / "logs")  # a macOS file: POSIX paths on any host (tests run on Windows too)
    return {
        "Label": label,
        "ProgramArguments": [python, launcher, "--wait-lock"],
        "WorkingDirectory": install_root,
        "RunAtLoad": True,
        # Restart the launcher whenever it exits with an error or is killed; a clean `launcher.py --stop`
        # (exit 0) stays stopped until the next login. The launcher itself restarts a crashed/hung app.
        "KeepAlive": {"SuccessfulExit": False},
        "ThrottleInterval": 30,
        "EnvironmentVariables": {
            "SCALEFOX_HOME": install_root,
            "SCALEFOX_DATA_DIR": data_root,
            "PATH": "/usr/local/bin:/opt/homebrew/bin:/usr/bin:/bin:/usr/sbin:/sbin",
        },
        "StandardOutPath": str(PurePosixPath(logs) / "launchd.out.log"),
        "StandardErrorPath": str(PurePosixPath(logs) / "launchd.err.log"),
    }


def launchctl_commands(uid: int, plist_path: str, label: str = LAUNCHD_LABEL) -> Dict[str, List[str]]:
    if label in FORBIDDEN_LAUNCHD_LABELS:
        raise InstallError(f"Refusing to touch LaunchAgent {label} (reserved).")
    domain = f"gui/{uid}"
    return {
        "bootout": ["launchctl", "bootout", f"{domain}/{label}"],
        "bootstrap": ["launchctl", "bootstrap", domain, plist_path],
        "load_fallback": ["launchctl", "load", "-w", plist_path],
        "unload_fallback": ["launchctl", "unload", "-w", plist_path],
        "kickstart": ["launchctl", "kickstart", "-k", f"{domain}/{label}"],
    }


def windows_user(env: Optional[Dict[str, str]] = None) -> str:
    env = os.environ if env is None else env
    user = env.get("USERNAME") or "user"
    domain = env.get("USERDOMAIN")
    return f"{domain}\\{user}" if domain else user


def windows_task_arguments(launcher: str, install_root: str = "", data_root: str = "") -> str:
    """Arguments of the task's action. A scheduled task does NOT carry the installer's environment, so the install
    and data roots are passed explicitly (launcher.py --home / --data-dir); without them a launcher installed outside
    the default folders (SCALEFOX_HOME / SCALEFOX_DATA_DIR, e.g. the release gate) looked in %LOCALAPPDATA% and
    never started the app. Windows paths cannot contain '"'; trailing backslashes are doubled so they do not escape
    the closing quote (Windows command-line rules: "C:\\" becomes "C:\\\\")."""
    def q(path: str) -> str:
        path = str(path)
        trailing = len(path) - len(path.rstrip("\\"))
        return f'"{path}{chr(92) * trailing}"'
    args = f"{q(launcher)} --wait-lock"
    if install_root:
        args += f" --home {q(install_root)}"
    if data_root:
        args += f" --data-dir {q(data_root)}"
    return args


def windows_task_xml(pythonw: str, launcher: str, workdir: str, user: str, data_root: str = "") -> str:
    """Task Scheduler 1.2 XML: at logon and then every TASK_RETRY_INTERVAL while signed in, restart on failure every
    minute, never time out, runs on battery.

    The repetition (1 Jan 2027, client laptop on v1.0.10): at the login after a shutdown Windows Smart App Control
    blocked Scalefox's Python for about 40 seconds (48 Code Integrity events from 11:52:45), the launcher never
    started, and RestartOnFailure does not help a program that starts and then exits, so localhost:5077 stayed down
    until Setup was run by hand. The same files ran at the login before and right after. Now Task Scheduler tries
    again every TASK_RETRY_INTERVAL; while the launcher runs, MultipleInstancesPolicy IgnoreNew skips the try.
    Existing installs get this definition on their next update (update.py _refresh_task re-registers a changed task).
    `workdir` is the install root; with `data_root` both are passed to launcher.py (windows_task_arguments)."""
    e = xml_escape
    arguments = windows_task_arguments(launcher, workdir if data_root else "", data_root)
    return f"""<?xml version="1.0" encoding="UTF-16"?>
<Task version="1.2" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
  <RegistrationInfo>
    <Description>Starts the local Scalefox app at logon and keeps it running.</Description>
    <URI>\\{e(WINDOWS_TASK_NAME)}</URI>
  </RegistrationInfo>
  <Triggers>
    <LogonTrigger>
      <Repetition>
        <Interval>{TASK_RETRY_INTERVAL}</Interval>
        <StopAtDurationEnd>false</StopAtDurationEnd>
      </Repetition>
      <Enabled>true</Enabled>
      <UserId>{e(user)}</UserId>
    </LogonTrigger>
  </Triggers>
  <Principals>
    <Principal id="Author">
      <UserId>{e(user)}</UserId>
      <LogonType>InteractiveToken</LogonType>
      <RunLevel>LeastPrivilege</RunLevel>
    </Principal>
  </Principals>
  <Settings>
    <MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>
    <DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>
    <StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>
    <AllowHardTerminate>true</AllowHardTerminate>
    <StartWhenAvailable>true</StartWhenAvailable>
    <RunOnlyIfNetworkAvailable>false</RunOnlyIfNetworkAvailable>
    <IdleSettings>
      <StopOnIdleEnd>false</StopOnIdleEnd>
      <RestartOnIdle>false</RestartOnIdle>
    </IdleSettings>
    <AllowStartOnDemand>true</AllowStartOnDemand>
    <Enabled>true</Enabled>
    <Hidden>false</Hidden>
    <RunOnlyIfIdle>false</RunOnlyIfIdle>
    <WakeToRun>false</WakeToRun>
    <ExecutionTimeLimit>PT0S</ExecutionTimeLimit>
    <Priority>5</Priority>
    <RestartOnFailure>
      <Interval>PT1M</Interval>
      <Count>999</Count>
    </RestartOnFailure>
  </Settings>
  <Actions Context="Author">
    <Exec>
      <Command>"{e(pythonw)}"</Command>
      <Arguments>{e(arguments)}</Arguments>
      <WorkingDirectory>{e(workdir)}</WorkingDirectory>
    </Exec>
  </Actions>
</Task>
"""


def schtasks_commands(xml_path: str = "", name: str = WINDOWS_TASK_NAME) -> Dict[str, List[str]]:
    return {
        "create": ["schtasks", "/Create", "/TN", name, "/XML", xml_path, "/F"],
        "run": ["schtasks", "/Run", "/TN", name],
        "end": ["schtasks", "/End", "/TN", name],
        "delete": ["schtasks", "/Delete", "/TN", name, "/F"],
        "query": ["schtasks", "/Query", "/TN", name],
    }


# ---------------------------------------------------------------------------------------------------------- Linux

def _no_newline(*values: str) -> None:
    for v in values:
        if "\n" in str(v) or "\r" in str(v):
            raise InstallError(f"Refusing a folder name with a line break: {v!r}")


def systemd_quote(arg: str) -> str:
    """One ExecStart= argument: double-quoted, C escapes for \\ and ", %% for systemd specifiers, $$ so no variable
    is expanded (paths may contain spaces, %, $)."""
    arg = str(arg)
    return '"' + arg.replace("\\", "\\\\").replace('"', '\\"').replace("%", "%%").replace("$", "$$") + '"'


def _systemd_env_assignment(name: str, value: str) -> str:
    value = str(value).replace("\\", "\\\\").replace('"', '\\"').replace("%", "%%")
    return f'"{name}={value}"'


def systemd_unit(python: str, launcher: str, install_root: str, data_root: str) -> str:
    """The systemd --user unit (Linux autostart), the counterpart of the LaunchAgent / scheduled task.
    - Restart=on-failure: a crashed / killed launcher is restarted; a clean stop (`launcher.py --stop`, exit 0) stays
      stopped until the next login, like the LaunchAgent's KeepAlive {SuccessfulExit: false}.
    - KillMode=process: `systemctl --user stop` signals ONLY the launcher, whose SIGTERM handler stops the app. The
      default (control-group) would also kill every Chrome window the app opened (even mid-payment) AND the in-app
      updater, which runs inside this unit's cgroup and is the one calling `systemctl --user stop/start`.
    - --home / --data-dir are passed explicitly (like the scheduled task) plus the same environment variables."""
    _no_newline(python, launcher, install_root, data_root)
    exec_start = " ".join([systemd_quote(python), systemd_quote(launcher), "--wait-lock",
                           "--home", systemd_quote(install_root), "--data-dir", systemd_quote(data_root)])
    return "\n".join([
        "# Scalefox: starts the local Scalefox app at login and keeps it running. Written by install.py;",
        "# removed by `install.py --uninstall` (your data folder is kept).",
        "[Unit]",
        "Description=Scalefox local app (launcher)",
        "After=graphical-session.target",
        "",
        "[Service]",
        "Type=simple",
        f"ExecStart={exec_start}",
        f"WorkingDirectory={str(install_root).replace('%', '%%')}",
        f"Environment={_systemd_env_assignment('SCALEFOX_HOME', install_root)}",
        f"Environment={_systemd_env_assignment('SCALEFOX_DATA_DIR', data_root)}",
        # tells launcher.py it runs under systemd: it then copies the desktop session's DISPLAY / WAYLAND_DISPLAY
        # from the user manager before starting the app (they may arrive after login; Chrome windows need them)
        f"Environment={_systemd_env_assignment('SCALEFOX_SERVICE', 'systemd')}",
        "Restart=on-failure",
        "RestartSec=30",
        "KillMode=process",
        "TimeoutStopSec=60",
        "",
        "[Install]",
        "WantedBy=default.target",
        "",
    ])


def systemctl_commands(unit: str = SYSTEMD_UNIT) -> Dict[str, List[str]]:
    base = ["systemctl", "--user"]
    return {
        "daemon_reload": base + ["daemon-reload"],
        "enable_now": base + ["enable", "--now", unit],
        "disable": base + ["disable", unit],
        "stop": base + ["stop", unit],
        "reset_failed": base + ["reset-failed", unit],
        "is_enabled": base + ["is-enabled", unit],
        "probe": base + ["show-environment"],  # read-only: is there a systemd user manager for this login?
    }


def desktop_exec_quote(arg: str) -> str:
    """One argument of a .desktop Exec= key (freedesktop Desktop Entry spec): quoted, with ", `, $ and \\ escaped
    inside the quotes, % doubled, then the string-value escaping of \\ applied on top."""
    arg = str(arg)
    inner = "".join("\\" + c if c in '"`$\\' else c for c in arg).replace("%", "%%")
    return '"' + inner.replace("\\", "\\\\") + '"'


def xdg_autostart_entry(python: str, launcher: str, install_root: str, data_root: str) -> str:
    """Linux login autostart when systemd --user is not available (~/.config/autostart/scalefox.desktop). No
    --wait-lock: a launcher that is still running (e.g. it survived a logout) is kept and this copy exits."""
    _no_newline(python, launcher, install_root, data_root)
    exec_line = " ".join([desktop_exec_quote(python), desktop_exec_quote(launcher),
                          "--home", desktop_exec_quote(install_root), "--data-dir", desktop_exec_quote(data_root)])
    return "\n".join([
        "[Desktop Entry]",
        "Type=Application",
        f"Name={APP_NAME}",
        "Comment=Starts the local Scalefox app at login",
        f"Exec={exec_line}",
        "Terminal=false",
        "NoDisplay=true",
        "X-GNOME-Autostart-enabled=true",
        "",
    ])


def app_menu_entry(url: str) -> str:
    """~/.local/share/applications/scalefox.desktop: the Linux 'desktop link' (app menu entry) that opens the app."""
    _no_newline(url)
    return "\n".join([
        "[Desktop Entry]",
        "Type=Application",
        f"Name={APP_NAME}",
        "Comment=Open the local Scalefox app in your browser",
        f"Exec=xdg-open {url.replace('%', '%%')}",
        "Icon=web-browser",
        "Terminal=false",
        "Categories=Network;Office;",
        "",
    ])


def xdg_dir(kind: str, env: Optional[Dict[str, str]] = None) -> Path:
    """$XDG_CONFIG_HOME (default ~/.config) or $XDG_DATA_HOME (default ~/.local/share); relative values are ignored
    (XDG Base Directory spec)."""
    env = os.environ if env is None else env
    var, default = {"config": ("XDG_CONFIG_HOME", (".config",)),
                    "data": ("XDG_DATA_HOME", (".local", "share"))}[kind]
    value = env.get(var) or ""
    if value and os.path.isabs(value):
        return Path(value)
    return Path(env.get("HOME") or os.path.expanduser("~")).joinpath(*default)


def icacls_command(path: str, user: str) -> List[str]:
    """Windows equivalent of chmod 600: drop inherited ACEs, grant only the current user full control."""
    return ["icacls", path, "/inheritance:r", "/grant:r", f"{user}:F"]


def windows_desktop_dir(env: Optional[Dict[str, str]] = None, registry_value: Optional[str] = None) -> str:
    """Desktop folder (honours OneDrive redirection via the User Shell Folders registry value)."""
    env = os.environ if env is None else env
    if registry_value is None and L.system_name() == "Windows":
        try:
            import winreg
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                                r"Software\Microsoft\Windows\CurrentVersion\Explorer\User Shell Folders") as k:
                registry_value = winreg.QueryValueEx(k, "Desktop")[0]
        except OSError:
            registry_value = None
    if registry_value:
        expanded = re.sub(r"%([^%]+)%", lambda m: env.get(m.group(1), m.group(0)), registry_value)
        if "%" not in expanded:
            return expanded
    return str(PureWindowsPath(env.get("USERPROFILE") or "C:\\Users\\Default") / "Desktop")


def shortcut_spec(system: str, desktop: str, url: str) -> Tuple[str, bytes]:
    """(file path, file bytes) of the desktop link that opens the app in the browser."""
    if system == "Windows":
        path = str(PureWindowsPath(desktop) / f"{APP_NAME}.url")
        body = f"[InternetShortcut]\r\nURL={url}\r\nIconIndex=0\r\n".encode("utf-8")
        return path, body
    if system == "Linux":  # `desktop` is the applications folder here: an app-menu entry, not a Desktop file
        return str(PurePosixPath(desktop) / XDG_DESKTOP_FILE), app_menu_entry(url).encode("utf-8")
    path = str(PurePosixPath(desktop) / f"{APP_NAME}.webloc")  # macOS link: POSIX path on any host
    return path, plistlib.dumps({"URL": url})


def chrome_candidates(system: str, env: Optional[Dict[str, str]] = None) -> List[str]:
    env = os.environ if env is None else env
    if system == "Darwin":
        rel = "Google Chrome.app/Contents/MacOS/Google Chrome"
        home = env.get("HOME") or os.path.expanduser("~")
        return [f"/Applications/{rel}", f"{home}/Applications/{rel}"]
    if system == "Windows":
        out = []
        for var in ("PROGRAMFILES", "PROGRAMFILES(X86)", "LOCALAPPDATA"):
            base = env.get(var)
            if base:
                out.append(str(PureWindowsPath(base) / "Google" / "Chrome" / "Application" / "chrome.exe"))
        return out
    # Linux: the same names and places the app itself looks at (automation/chrome_session.chrome_candidates)
    out = []
    for name in LINUX_CHROME_NAMES:
        found = shutil.which(name, path=env.get("PATH"))
        if found:
            out.append(found)
    out += ["/usr/bin/google-chrome", "/usr/bin/google-chrome-stable", "/opt/google/chrome/chrome",
            "/usr/bin/chromium", "/usr/bin/chromium-browser", "/snap/bin/chromium"]
    return list(dict.fromkeys(out))


LINUX_CHROME_NAMES = ("google-chrome", "google-chrome-stable", "chromium", "chromium-browser")


def find_chrome(system: str, env: Optional[Dict[str, str]] = None) -> Optional[str]:
    for c in chrome_candidates(system, env):
        if os.path.isfile(c):
            return c
    if system == "Windows":
        try:
            import winreg
            for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
                try:
                    with winreg.OpenKey(hive, r"Software\Microsoft\Windows\CurrentVersion\App Paths\chrome.exe") as k:
                        val = winreg.QueryValueEx(k, "")[0]
                        if val and os.path.isfile(val):
                            return val
                except OSError:
                    continue
        except ImportError:
            pass
    return None


def clean_env(base: Optional[Dict[str, str]] = None) -> Dict[str, str]:
    env = dict(os.environ if base is None else base)
    for k in L.SCRUB_ENV:
        env.pop(k, None)
    return env


def no_window_kwargs() -> Dict[str, int]:
    """CREATE_NO_WINDOW for console children on Windows (the bootstrap console is not theirs to flash); {} elsewhere."""
    return {"creationflags": 0x08000000} if os.name == "nt" else {}


# 27 Dec 2026 (Windows audit P1-5): Hyper-V / WSL / Docker reserve "excluded port ranges" on Windows. A port inside one
# cannot be bound (WSAEACCES) although nothing listens on it, so a connect-only check passed and the install timed out.
_EACCES = {13, 10013}        # EACCES / WSAEACCES
_EADDRINUSE = {48, 98, 10048}  # EADDRINUSE (macOS, Linux) / WSAEADDRINUSE


def port_problem(port: int, host: str = "127.0.0.1", listeners=None) -> str:
    """'' = the app can listen on port; 'busy' = another program listens there; 'reserved' = the system refuses the
    port (Windows excluded range, permission); 'in_use' = the bind fails with address-in-use but nobody answers.
    `listeners(port) -> [pid]` (default on Windows: launcher.listening_pids, netstat LISTENING rows; tests pass a
    fake): consulted when the bind says address-in-use although the connect got no answer."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(1)
        if s.connect_ex((host, port)) == 0:
            return "busy"
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        if os.name != "nt":  # like waitress on POSIX: a closed connection in TIME_WAIT does not block the port
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            s.bind((host, port))
        except OSError as exc:
            codes = {getattr(exc, "winerror", None), exc.errno}
            if codes & _EACCES:
                return "reserved"
            if not codes & _EADDRINUSE:
                return "reserved"
            # 28 Dec 2026 (Windows CI run 52169835216): a program that listens but never accepts (or a full backlog,
            # e.g. filled by our own earlier connect checks) makes Windows REFUSE new connects, so the connect above
            # failed although the port is taken; the install then waited 240 s for /health. A LISTENING socket means
            # busy; a connection in TIME_WAIT has no LISTENING row, so that case stays 'in_use'.
            find = listeners if listeners is not None else (L.listening_pids if os.name == "nt" else None)
            try:
                if find is not None and find(port):
                    return "busy"
            except Exception:  # noqa: BLE001 - netstat trouble must not hide the in_use answer
                pass
            return "in_use"
    return ""


def parse_excluded_ranges(text: str) -> List[Tuple[int, int]]:
    """`netsh interface ipv4 show excludedportrange protocol=tcp` -> [(start, end)] (headers are localized: only
    lines with two numbers count)."""
    out = []
    for line in (text or "").splitlines():
        m = re.match(r"\s*(\d{1,5})\s+(\d{1,5})\b", line)
        if m and int(m.group(1)) <= int(m.group(2)) <= 65535:
            out.append((int(m.group(1)), int(m.group(2))))
    return out


def windows_excluded_ranges() -> List[Tuple[int, int]]:
    if os.name != "nt":
        return []
    try:
        proc = subprocess.run(["netsh", "interface", "ipv4", "show", "excludedportrange", "protocol=tcp"],
                              capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=20,
                              **no_window_kwargs())
    except (OSError, subprocess.SubprocessError, ValueError):
        return []
    return parse_excluded_ranges(proc.stdout)


def suggest_port(port: int, excluded: List[Tuple[int, int]], probe=port_problem) -> Optional[int]:
    """The first port after `port` that is outside every excluded range and free right now."""
    for cand in range(port + 1, min(port + 400, 65535)):
        if any(a <= cand <= b for a, b in excluded):
            continue
        if probe(cand) == "":
            return cand
    return None


def path_inside(child: Path, parent: Path) -> bool:
    try:
        child.resolve().relative_to(parent.resolve())
        return True
    except ValueError:
        return False


def _rmtree_onerror(func, path, _exc):
    try:
        os.chmod(path, stat.S_IWRITE | stat.S_IREAD)
        func(path)
    except OSError:
        pass


def rmtree(path: Path) -> None:
    if path.is_symlink() or path.is_file():
        path.unlink()
    elif path.exists():
        if sys.version_info >= (3, 12):
            shutil.rmtree(path, onexc=_rmtree_onerror)
        else:
            shutil.rmtree(path, onerror=_rmtree_onerror)


def now_iso() -> str:
    return _dt.datetime.now().astimezone().isoformat(timespec="seconds")


# =========================================================================== installer

class Installer:
    def __init__(self, args: argparse.Namespace, system: Optional[str] = None):
        self.args = args
        self.system = system or L.system_name()
        self.is_win = self.system == "Windows"
        self.install_root, self.data_root = L.resolve_roots()
        self.dry_system = os.environ.get("SCALEFOX_SYSTEM_DRY_RUN") == "1"
        self.step_no = 0
        self.step_total = 0
        self.warnings: List[str] = []
        self.state = self._read_state()
        self.uv: Optional[Path] = None
        self.autostart_started = False

    # ---------------------------------------------------------------- plumbing
    @property
    def bin_dir(self) -> Path:
        return self.install_root / "bin"

    def app_venv(self, tag: str) -> Path:
        """Per-release app venv, same name the updater uses (its Layout.venv_dir)."""
        return self.install_root / f"venv-{tag}"

    @property
    def launcher_venv(self) -> Path:
        """Stable stdlib-only interpreter for launcher.py (autostart points here; updates never prune it)."""
        return self.install_root / "launcher-venv"

    @property
    def releases(self) -> Path:
        return self.install_root / "releases"

    @property
    def state_path(self) -> Path:
        return self.install_root / "install-state.json"

    def _read_state(self) -> dict:
        try:
            with open(self.install_root / "install-state.json", "r", encoding="utf-8") as fh:
                data = json.load(fh)
            return data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            return {}

    def _write_state(self) -> None:
        self.state["schema_version"] = 1
        self.state["updated_at"] = now_iso()
        self.state.setdefault("installed_at", self.state["updated_at"])
        tmp = self.state_path.with_name("install-state.json.tmp")
        tmp.write_text(json.dumps(self.state, indent=2, sort_keys=True), encoding="utf-8")
        os.replace(tmp, self.state_path)

    def setup_logging(self, log_file: Optional[Path]) -> None:
        log.handlers[:] = []
        log.setLevel(logging.DEBUG)  # command output goes to the log file only
        log.propagate = False
        console = logging.StreamHandler(sys.stdout)
        console.setLevel(logging.INFO)
        console.setFormatter(logging.Formatter("%(message)s"))
        log.addHandler(console)
        if log_file is not None:
            log_file.parent.mkdir(parents=True, exist_ok=True)
            fh = logging.FileHandler(log_file, encoding="utf-8")
            fh.setLevel(logging.DEBUG)
            fh.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
            log.addHandler(fh)

    def step(self, title: str) -> None:
        self.step_no += 1
        log.info("")
        log.info("[%d/%d] %s", self.step_no, self.step_total, title)

    def info(self, msg: str, *a) -> None:
        log.info("    " + msg, *a)

    def warn(self, msg: str) -> None:
        self.warnings.append(msg)
        log.warning("    WARNING: %s", msg)

    def run(self, cmd: List[str], env: Optional[Dict[str, str]] = None, check: bool = True,
            cwd: Optional[str] = None, timeout: Optional[float] = 1800) -> subprocess.CompletedProcess:
        log.debug("run: %s", cmd)
        try:
            # 27 Dec 2026 (Windows audit P0-2): uv writes UTF-8; text=True alone decodes with the ANSI code page
            # (cp1252), so a user name like 'Rāj' garbled the `uv python find` path or crashed with UnicodeDecodeError.
            proc = subprocess.run([str(c) for c in cmd], env=env, cwd=cwd, capture_output=True, text=True,
                                  encoding="utf-8", errors="replace", timeout=timeout, **no_window_kwargs())
        except FileNotFoundError as exc:
            raise InstallError(f"Program not found: {cmd[0]}") from exc
        except subprocess.TimeoutExpired as exc:
            raise InstallError(f"Timed out: {' '.join(map(str, cmd[:3]))}") from exc
        for stream in (proc.stdout, proc.stderr):
            for line in (stream or "").strip().splitlines()[-40:]:
                log.debug("    | %s", line)
        if check and proc.returncode != 0:
            tail = "\n".join(((proc.stderr or "") + (proc.stdout or "")).strip().splitlines()[-12:])
            raise InstallError(f"Command failed ({proc.returncode}): {' '.join(map(str, cmd[:4]))}\n{tail}")
        return proc

    def run_system(self, cmd: List[str], check: bool = False) -> subprocess.CompletedProcess:
        """Commands that change the computer (launchctl / schtasks / icacls / systemctl). Dry-run for tests."""
        if self.dry_system:
            log.info("    DRY RUN (not executed): %s", " ".join(map(str, cmd)))
            return subprocess.CompletedProcess(cmd, 0, "", "")
        return self.run(cmd, check=check, timeout=120)

    def safety_checks(self) -> None:
        home = Path(os.environ.get("HOME") or os.path.expanduser("~")).resolve()
        for name, p in (("install root", self.install_root), ("data root", self.data_root)):
            rp = p.resolve()
            if rp == home or rp == Path(rp.anchor) or ".sale-fox" in rp.parts:
                raise InstallError(f"Refusing to use {rp} as the {name}.")
        if self.install_root.resolve() == self.data_root.resolve() \
                or path_inside(self.data_root, self.install_root) or path_inside(self.install_root, self.data_root):
            raise InstallError("The install root and data root must be separate folders "
                               f"({self.install_root} / {self.data_root}).")

    def port(self) -> int:
        if getattr(self.args, "port", None):
            return int(self.args.port)
        return L.resolve_port(self.data_root)

    def url(self) -> str:
        return f"http://127.0.0.1:{self.port()}"

    # ---------------------------------------------------------------- install
    def install(self) -> int:
        self.safety_checks()
        self.install_root.mkdir(parents=True, exist_ok=True)
        self.setup_logging(self.install_root / "installer.log")
        self.step_total = 13
        log.info("=" * 60)
        log.info("Scalefox installer %s  (%s)", INSTALLER_VERSION, now_iso())
        log.info("Install folder: %s", self.install_root)
        log.info("Data folder:    %s", self.data_root)

        self.step("Checking this computer")
        arch = detect_arch(self.system)
        self.info("%s %s, installer running on Python %s", self.system, arch, platform.python_version())
        if self.system not in ("Darwin", "Windows", "Linux"):
            self.warn(f"{self.system} is not an officially supported system (macOS, Windows and Linux are).")

        self.step("Stopping Scalefox if it is already running (repair)")
        # --no-autostart on a repair also removes an autostart entry left by an earlier install
        self.stop_everything(remove_autostart=bool(self.args.no_autostart))
        self.check_port()

        self.step("Getting uv (Python/package manager)")
        self.uv = self.ensure_uv(arch)

        self.step(f"Getting Python {PYTHON_VERSION}")
        python = self.ensure_python()

        self.step("Getting the Scalefox code")
        tag, release = self.fetch_code()

        self.step("Creating the Python environment from requirements.lock")
        self.build_venv(python, release, tag)

        self.step(f"Switching to version {tag}")
        self.point_current(tag)
        self.copy_support_files(release)

        self.step("Creating the data folder, admin key and settings")
        self.prepare_data_root()

        self.step("Checking Google Chrome")
        self.check_chrome()

        self.step("Setting up start at login")
        if self.args.no_autostart:
            self.info("skipped (--no-autostart)")
            self.state["autostart"] = None
        else:
            self.install_autostart()

        self.step("Creating the desktop link")
        if self.args.no_shortcut:
            self.info("skipped (--no-shortcut)")
        else:
            self.create_shortcut()
        self._write_state()
        note = L.write_location_note(self.install_root, self.data_root)
        if note:
            self.info("location note (the update scripts find this install with it): %s", note)
        else:
            self.warn(f"Could not write the location note in {L.location_dir()}; the update scripts then look in "
                      "the usual folders.")

        self.step("Starting Scalefox")
        self.start_app()

        self.step("Opening Scalefox in your browser")
        if self.args.no_browser:
            self.info("skipped (--no-browser); open %s yourself", self.url())
        else:
            try:
                webbrowser.open(self.url())
                self.info("opened %s", self.url())
            except Exception:  # noqa: BLE001
                self.warn(f"Could not open the browser. Open {self.url()} yourself.")

        log.info("")
        log.info("Scalefox %s is installed and running: %s", tag, self.url())
        log.info("  Code:  %s", self.install_root)
        log.info("  Data:  %s  (kept on updates and uninstall)", self.data_root)
        log.info("  Logs:  %s and %s", self.install_root / "installer.log", self.data_root / "logs")
        for w in self.warnings:
            log.info("  WARNING: %s", w)
        return 0

    # ---------------------------------------------------------------- steps
    def stop_everything(self, remove_autostart: bool) -> None:
        """Stop autostart-managed and manually started launchers (so files can be replaced)."""
        was_running = self._scalefox_running()  # asked first: the LaunchAgent bootout below stops the launcher
        if self.is_win and not self.dry_system:
            L.write_hold(self.data_root, "install")  # the 5-minute task retry waits until start (L.active_hold)
        if self.system == "Darwin":
            plist = self.launchagent_path()
            if plist.exists():
                cmds = launchctl_commands(os.getuid(), str(plist))
                proc = self.run_system(cmds["bootout"])
                if proc.returncode != 0:  # not loaded, or an older macOS: try the legacy command too
                    self.run_system(cmds["unload_fallback"])
                self.info("LaunchAgent %s stopped", LAUNCHD_LABEL)
                if remove_autostart:
                    plist.unlink()
                    self.info("removed %s", plist)
        elif self.is_win and self._windows_task_matches_install():
            cmds = schtasks_commands()
            self.run_system(cmds["end"])
            if remove_autostart:
                self.run_system(cmds["delete"])
                self.info("removed scheduled task %s", WINDOWS_TASK_NAME)
        elif self.system == "Linux":
            unit = self.systemd_unit_path()
            if unit.exists():
                cmds = systemctl_commands()
                self._systemctl(cmds["stop"])  # systemd sends the launcher SIGTERM; it stops its app (KillMode=process)
                self.info("systemd user service %s stopped", SYSTEMD_UNIT)
                if remove_autostart:
                    self._systemctl(cmds["disable"])
                    unit.unlink()
                    self._systemctl(cmds["daemon_reload"])
                    self.info("removed %s", unit)
            xdg = self.xdg_autostart_path()
            if remove_autostart and xdg.exists():
                xdg.unlink()
                self.info("removed %s", xdg)
        if L.stop_running(self.data_root, port=self.port(), install_root=self.install_root):
            self.info("Scalefox stopped." if was_running else "no Scalefox launcher/app left running")
        else:
            self.warn("A Scalefox process may still be running.")

    def _scalefox_running(self) -> bool:
        """True when this data root's launcher or app process is alive (same pid checks as launcher.stop_running)."""
        rd = L.run_dir(self.data_root)
        pid, app_pid = L.read_pid(rd / "launcher.pid"), L.read_pid(rd / "app.pid")
        try:
            return bool((pid and L.pid_alive(pid) and L.is_launcher_cmdline(L.process_cmdline(pid)))
                        or (app_pid and L.pid_alive(app_pid) and L.is_app_cmdline(L.process_cmdline(app_pid),
                                                                                  self.install_root)))
        except Exception:  # noqa: BLE001 - only picks the wording of a log line
            return False

    # -- Linux autostart
    def systemd_unit_path(self) -> Path:
        base = os.environ.get("SCALEFOX_SYSTEMD_USER_DIR")  # tests
        return (Path(base) if base else xdg_dir("config") / "systemd" / "user") / SYSTEMD_UNIT

    def xdg_autostart_path(self) -> Path:
        base = os.environ.get("SCALEFOX_XDG_AUTOSTART_DIR")  # tests
        return (Path(base) if base else xdg_dir("config") / "autostart") / XDG_DESKTOP_FILE

    def _systemctl(self, cmd: List[str]) -> subprocess.CompletedProcess:
        """systemctl --user through run_system (dry-run in tests); a missing systemctl is rc 127, never a crash."""
        try:
            return self.run_system(cmd)
        except InstallError as exc:
            return subprocess.CompletedProcess(cmd, 127, "", str(exc))

    def systemd_user_available(self) -> bool:
        """Is there a systemd user manager for this login? SCALEFOX_SYSTEMD_USER=1/0 decides (tests); a dry run
        assumes yes; otherwise `systemctl --user show-environment` (read-only) must succeed."""
        forced = os.environ.get("SCALEFOX_SYSTEMD_USER")
        if forced in ("0", "1"):
            return forced == "1"
        if self.dry_system:
            return True
        if not shutil.which("systemctl"):
            return False
        try:
            return self.run(systemctl_commands()["probe"], check=False, timeout=30).returncode == 0
        except InstallError:
            return False

    def _install_systemd(self) -> bool:
        unit = self.systemd_unit_path()
        unit.parent.mkdir(parents=True, exist_ok=True)
        unit.write_text(systemd_unit(str(L.venv_python(self.launcher_venv, system=self.system)),
                                     str(self.install_root / "launcher.py"), str(self.install_root),
                                     str(self.data_root)), encoding="utf-8")
        self.info("wrote %s", unit)
        cmds = systemctl_commands()
        self._systemctl(cmds["daemon_reload"])
        self._systemctl(cmds["reset_failed"])
        proc = self._systemctl(cmds["enable_now"])
        if proc.returncode != 0:
            self.warn("Could not enable the systemd user service (systemctl --user enable --now failed); "
                      "using a login autostart entry instead.")
            unit.unlink()
            self._systemctl(cmds["daemon_reload"])
            return False
        xdg = self.xdg_autostart_path()
        if xdg.exists():  # an earlier fallback entry would start a second launcher at login
            xdg.unlink()
            self.info("removed the older autostart entry %s", xdg)
        self.autostart_started = not self.dry_system
        self.info("Scalefox will start at every login (systemd user service %s, restarts if it stops)", SYSTEMD_UNIT)
        self.state["autostart"] = "systemd"
        return True

    def _install_xdg_autostart(self) -> None:
        path = self.xdg_autostart_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(xdg_autostart_entry(str(L.venv_python(self.launcher_venv, system=self.system)),
                                            str(self.install_root / "launcher.py"), str(self.install_root),
                                            str(self.data_root)), encoding="utf-8")
        self.info("wrote %s", path)
        self.info("Scalefox will start at every login (autostart entry; the launcher restarts the app if it stops)")
        self.state["autostart"] = "xdg"

    def _windows_task_matches_install(self) -> bool:
        """True only when the existing Scalefox scheduled task points to THIS install root."""
        if self.dry_system:
            return bool(self.state.get("autostart") == "schtasks")
        try:
            proc = self.run(["schtasks", "/Query", "/TN", WINDOWS_TASK_NAME, "/XML"], check=False, timeout=60)
        except InstallError:
            return False
        if proc.returncode != 0:
            return False
        xml_text = (proc.stdout or "").lower().replace("\\", "/")
        roots = {
            str(self.install_root).lower().replace("\\", "/").rstrip("/"),
            str(self.install_root.resolve()).lower().replace("\\", "/").rstrip("/"),
            os.path.realpath(str(self.install_root)).lower().replace("\\", "/").rstrip("/"),
        }
        for root in roots:
            if any(tok in xml_text for tok in (root + "/", f">{root}<", f'"{root}"')):
                return True
        self.info("scheduled task %s belongs to a different install folder; leaving it alone", WINDOWS_TASK_NAME)
        return False

    def uv_env(self) -> Dict[str, str]:
        """Shared with the updater (launcher.uv_env == update.uv_env): Python + cache inside the install root."""
        return L.uv_env(self.install_root)

    def _uv_version(self, uv: Path) -> str:
        try:
            out = subprocess.run([str(uv), "--version"], capture_output=True, text=True, encoding="utf-8",
                                 errors="replace", timeout=60, env=self.uv_env(), **no_window_kwargs())
            return out.stdout.strip() if out.returncode == 0 else ""
        except (OSError, subprocess.SubprocessError, ValueError):
            return ""

    def ensure_uv(self, arch: str) -> Path:
        self.bin_dir.mkdir(parents=True, exist_ok=True)
        target = self.bin_dir / ("uv.exe" if self.is_win else "uv")
        given = self.args.uv or os.environ.get("SCALEFOX_UV")
        if given:
            src = Path(given).expanduser().resolve()
            if not src.is_file():
                raise InstallError(f"--uv {src} does not exist")
            if src != target.resolve():
                shutil.copy2(src, target)
            ver = self._uv_version(target)
            if not ver:
                raise InstallError(f"{src} does not run (uv --version failed)")
            self.info("using provided uv: %s", ver)
            return target
        ver = self._uv_version(target) if target.exists() else ""
        if ver.startswith(f"uv {UV_VERSION}"):
            self.info("already present: %s", ver)
            return target
        asset, sha, binary = uv_asset(self.system, arch)
        url = UV_DOWNLOAD.format(version=UV_VERSION, asset=asset)
        dl_dir = self.install_root / "downloads"
        dl_dir.mkdir(parents=True, exist_ok=True)
        archive = dl_dir / asset
        self.info("downloading %s", url)
        download(url, archive)
        got = sha256_file(archive)
        if got != sha:
            archive.unlink()
            raise InstallError(f"Checksum mismatch for {asset}: expected {sha}, got {got}. Download not used.",
                               "Check your internet connection and run the installer again.")
        self.info("checksum OK (sha256 %s)", sha[:16] + "...")
        extract_member(archive, binary, target)
        archive.unlink()
        ver = self._uv_version(target)
        if not ver:
            raise InstallError("uv was downloaded but does not run on this computer.")
        self.info("installed %s", ver)
        return target

    def ensure_python(self) -> str:
        cmd = [self.uv, "python", "install", PYTHON_VERSION, "--no-bin"]
        if self.is_win:
            cmd.append("--no-registry")
        self.run(cmd, env=self.uv_env())
        proc = self.run([self.uv, "python", "find", "--managed-python", PYTHON_VERSION], env=self.uv_env())
        python = proc.stdout.strip().splitlines()[-1].strip() if proc.stdout.strip() else ""
        if not python or not Path(python).exists():
            raise InstallError(f"Python {PYTHON_VERSION} was not found after installing it.")
        ver = self.run([python, "-c", "import sys; print(sys.version.split()[0])"], env=clean_env()).stdout.strip()
        self.info("Python %s at %s", ver, python)
        return python

    # -- code
    def resolve_source(self) -> Tuple[str, str]:
        src = self.args.source
        if src:
            if is_git_url(src) and not Path(src).expanduser().exists():
                return "git", src
            p = Path(src).expanduser().resolve()
            if not p.is_dir():
                raise InstallError(f"--source {p} is not a folder or git URL")
            if path_inside(self.install_root, p) or path_inside(self.data_root, p):
                raise InstallError("The install/data folders cannot be inside --source.")
            if (p / ".git").exists():
                return "git", str(p)
            return "dir", str(p)
        repo = github_repo()
        if not repo_configured(repo):
            raise InstallError(f"The public repository is not set yet (GITHUB_REPO placeholder {repo!r}).",
                               "Use --source <folder or git repo>, or set REPO_URL/GITHUB_REPO in install.py.")
        return "github-release", repo

    def git_env(self) -> Dict[str, str]:
        env = clean_env()
        env["GIT_TERMINAL_PROMPT"] = "0"
        return env

    def git_url(self, source: str) -> str:
        p = Path(source)
        return p.as_uri() if p.is_absolute() and p.exists() else source

    def active_tag(self) -> str:
        """The version that runs NOW: `current` (macOS/Linux) or current.txt (Windows), which the in-app updater also
        switches. 28 Dec 2026 (v1.0.2 release run, Windows E2E step 7): a repair kept the tag the installer had last
        written in install-state.json, so after an in-app update v1.0.1 -> v1.0.2 the repair went back to v1.0.1.
        Falls back to that state tag when no current release is set. '' = nothing installed."""
        rel = L.current_release(self.install_root)
        if rel is not None and L.TAG_RE.match(rel.name) and rel.is_dir():
            return rel.name
        tag = str(self.state.get("tag") or "")
        return tag if tag and L.TAG_RE.match(tag) and (self.releases / tag).is_dir() else ""

    def choose_tag(self, kind: str, source: str) -> str:
        if self.args.tag and not L.TAG_RE.match(self.args.tag):
            raise InstallError(f"Invalid version tag {self.args.tag!r}: releases are tagged vX.Y.Z "
                               "(for example v1.4.0).")
        if kind == "github-release" and self.args.tag:
            tag = self.args.tag
            if not is_published_release(source, tag):
                raise InstallError(f"{tag} is not a published release of {source} (drafts, pre-releases and "
                                   "tags without a release are never installed).",
                                   "Pick a version listed on the repository's Releases page, or leave out --tag.")
            self.info("%s is a published release", tag)
        elif self.args.tag:
            tag = self.args.tag
        elif kind == "dir":
            vf = Path(source) / "VERSION"
            tag = vf.read_text(encoding="utf-8").strip() if vf.is_file() else "v0.0.0"
            if tag[:1].isdigit():  # a release's VERSION holds 1.2.3; its tag is v1.2.3
                tag = f"v{tag}"
        elif not self.args.latest and self.state.get("source") == source and self.active_tag():
            tag = self.active_tag()
            self.info("repair: keeping installed version %s (use --latest for the newest)", tag)
        elif kind == "git":
            out = self.run(["git", "ls-remote", "--tags", "--refs", self.git_url(source)], env=self.git_env(),
                           timeout=300).stdout
            tag = pick_latest_tag(parse_ls_remote_tags(out)) or ""
        else:
            tag = latest_published_release(source) or ""
            if not tag:
                raise InstallError(f"No published release of {source} was found.",
                                   "A release appears once its release run has passed; try again later.")
            self.info("newest published release: %s", tag)
        if not tag:
            raise InstallError(f"No release tags (vX.Y.Z) found in {source}.", "Pass --tag <name>.")
        if not L.TAG_RE.match(tag):
            raise InstallError(f"Invalid version tag {tag!r}: releases are tagged vX.Y.Z (for example v1.4.0).")
        return tag

    def fetch_code(self) -> Tuple[str, Path]:
        kind, source = self.resolve_source()
        tag = self.choose_tag(kind, source)
        self.info("source: %s (%s), version %s", source, kind, tag)
        self.releases.mkdir(parents=True, exist_ok=True)
        final = self.releases / tag
        if kind != "dir" and final.is_dir() and L.find_app_entry(final) and not self.args.refetch:
            self.info("releases/%s already present", tag)
        else:
            incoming = self.releases / f".incoming-{tag}-{os.getpid()}"
            rmtree(incoming)
            try:
                if kind == "git":
                    if not git_available(self.system):
                        raise InstallError("git is needed for a git --source but is not installed.")
                    self.run(["git", "-c", "advice.detachedHead=false", "clone", "--quiet", "--depth", "1",
                              "--branch", tag, self.git_url(source), str(incoming)], env=self.git_env(),
                             timeout=1800)
                elif kind == "dir":
                    shutil.copytree(source, incoming, symlinks=True,
                                    ignore=shutil.ignore_patterns(*COPY_IGNORE))
                else:  # github-release: the published tag's tarball, as the updater fetches it
                    tpath = self.install_root / "downloads" / f"{tag}.tar.gz"
                    tpath.parent.mkdir(parents=True, exist_ok=True)
                    download(f"{github_api()}/repos/{source}/tarball/{tag}", tpath)
                    try:
                        extract_tar_strip(tpath, incoming)
                    finally:
                        tpath.unlink()
                if not L.find_app_entry(incoming):
                    raise InstallError(f"Version {tag} has no app.py (looked in: "
                                       f"{', '.join(s or 'release root' for s in L.APP_DIR_CANDIDATES)}).")
                rmtree(final)
                os.replace(incoming, final)
            finally:
                rmtree(incoming)
            self.info("code ready in releases/%s", tag)
        dist, which = L.frontend_dist_dir(final)
        if which == "frontend-dist":
            self.info("dashboard files: %s", dist)
        elif which == "fallback":
            self.warn(f"Version {tag} has no {L.FRONTEND_DIST}/; the dashboard will be served from {dist}.")
        else:
            self.warn(f"Version {tag} has no prebuilt dashboard ({L.FRONTEND_DIST}/); the dashboard will not load.")
        self.state.update({"tag": tag, "source": source, "source_kind": kind})
        return tag, final

    def _create_venv(self, python: str, venv: Path) -> Path:
        rmtree(venv)
        vpy = L.venv_python(venv, system=self.system)
        if not self.is_win:
            self.run([self.uv, "venv", "--python", python, str(venv)], env=self.uv_env())
            return vpy
        try:
            self.run([self.uv, "venv", "--python", python, str(venv)], env=self.uv_env())
            self.run([str(vpy), "-c", "import sys"], env=clean_env(), timeout=30)
            return vpy
        except (InstallError, OSError):
            # Windows Smart App Control can block uv's venv trampoline (os error 4551); stdlib venv works.
            rmtree(venv)
            self.info("uv venv interpreter blocked or failed; falling back to python -m venv")
            self.run([python, "-m", "venv", "--without-pip", str(venv)], env=clean_env())
            return vpy

    def build_venv(self, python: str, release: Path, tag: str) -> None:
        lock = L.find_lock_file(release)  # same search order as the updater
        if lock is None:
            raise InstallError(f"requirements.lock not found in {release.name}.",
                               "Every release must ship a pinned requirements.lock.")
        venv = self.app_venv(tag)
        vpy = self._create_venv(python, venv)
        if lock_has_requirements(lock.read_text(encoding="utf-8")):
            self.info("installing pinned packages from %s (this can take a few minutes)",
                      lock.relative_to(release))
            self.run([self.uv, "pip", "sync", "--python", str(vpy), str(lock)], env=self.uv_env(), timeout=3600)
        else:
            self.info("%s lists no packages", lock.name)
        self.run([str(vpy), "-c", "import sys; print(sys.version)"], env=clean_env())
        self.info("app environment ready: %s", venv)
        # The launcher gets its own small venv so the autostart entry survives updates that prune venv-<tag>.
        self._create_venv(python, self.launcher_venv)
        self.run([str(L.venv_python(self.launcher_venv, system=self.system)), "-c", "import sys"], env=clean_env())
        self.info("launcher environment ready: %s", self.launcher_venv)

    def point_current(self, tag: str) -> None:
        if self.is_win:
            tmp = self.install_root / "current.txt.tmp"
            tmp.write_text(tag, encoding="utf-8")
            os.replace(tmp, self.install_root / "current.txt")
        else:
            cur = self.install_root / "current"
            if cur.exists() and not cur.is_symlink():
                raise InstallError(f"{cur} exists and is not a link; move it away and re-run.")
            tmp = self.install_root / "current.tmp"
            if tmp.is_symlink() or tmp.exists():
                tmp.unlink()
            os.symlink(f"releases/{tag}", tmp)
            os.replace(tmp, cur)
        (self.install_root / "VERSION").write_text(tag + "\n", encoding="utf-8")
        self.info("current -> releases/%s", tag)

    def copy_support_files(self, release: Path) -> None:
        """launcher.py and update.py come from the release being installed (so a repair/upgrade refreshes them);
        the copies next to this installer are only a fallback. install.py is this installer itself."""
        candidates = {
            "launcher.py": (release / "installer" / "launcher.py", HERE / "launcher.py"),
            "update.py": (release / "updater" / "update.py", HERE.parent / "updater" / "update.py"),
            "install.py": (HERE / "install.py",),
        }
        for name, srcs in candidates.items():
            dst = self.install_root / name
            src = next((s for s in srcs if s.is_file()), None)
            if src is None:
                if name == "update.py":
                    self.warn(f"update.py was not found in {release.name}/updater/; in-app updates will not work.")
                    continue
                raise InstallError(f"{name} is missing ({' / '.join(str(s) for s in srcs)}).")
            if src.resolve() != dst.resolve():
                shutil.copy2(src, dst)
            self.info("%s <- %s", name, src)

    def prepare_data_root(self) -> None:
        self.data_root.mkdir(parents=True, exist_ok=True)
        if not self.is_win:
            os.chmod(self.data_root, 0o700)
        for sub in DATA_SUBDIRS:
            (self.data_root / sub).mkdir(exist_ok=True)
        token = self.data_root / "api_token"
        if token.is_file() and len(token.read_text(encoding="utf-8").strip()) >= 20:
            self.info("admin key kept (%s)", token)
        else:
            tmp = token.with_name("api_token.tmp")
            if tmp.exists():
                tmp.unlink()
            fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(secrets.token_urlsafe(32))
            os.replace(tmp, token)
            self.info("admin key created (%s)", token)
        if self.is_win:
            self.run_system(icacls_command(str(token), windows_user()))
        else:
            os.chmod(token, 0o600)
        settings_path = self.data_root / "settings.json"
        settings = L.read_settings(self.data_root)
        settings.setdefault("schema_version", 1)
        settings.setdefault("created_at", now_iso())
        settings.setdefault("host", L.HOST)
        if getattr(self.args, "port", None) or os.environ.get("SCALEFOX_PORT"):
            settings["port"] = int(self.args.port or os.environ["SCALEFOX_PORT"])
        settings.setdefault("port", L.DEFAULT_PORT)
        settings["install_root"] = str(self.install_root)
        settings["updated_at"] = now_iso()
        tmp = settings_path.with_name("settings.json.tmp")
        tmp.write_text(json.dumps(settings, indent=2, sort_keys=True), encoding="utf-8")
        os.replace(tmp, settings_path)
        self.info("settings: %s (port %s)", settings_path, settings["port"])

    def chrome_signed_by_google(self, path: Path) -> bool:
        """Windows' own checks: WinVerifyTrust says the file's Authenticode signature is valid and trusted, and the
        signing certificate belongs to Google LLC. 28 Dec 2026 (GitHub's Windows runner): Get-AuthenticodeSignature
        could not load its PowerShell module there, so the validity check uses the Windows API directly and the signer
        name comes from plain .NET (no PowerShell module)."""
        valid = windows_signature_valid(path)
        script = ("[Console]::Out.Write([System.Security.Cryptography.X509Certificates.X509Certificate]::"
                  "CreateFromSignedFile($env:SCALEFOX_SIGNED_FILE).Subject)")
        env = clean_env()
        env["SCALEFOX_SIGNED_FILE"] = str(path)
        env.pop("PSModulePath", None)  # Windows PowerShell 5.1 with its own module path (see Scalefox-Setup.bat)
        ps_exe = str(PureWindowsPath(os.environ.get("SystemRoot") or r"C:\Windows") / "System32" / "WindowsPowerShell"
                     / "v1.0" / "powershell.exe")
        try:
            out = self.run([ps_exe, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-Command", script],
                           env=env, check=False, timeout=120)
            signer = (out.stdout or "").strip() if out.returncode == 0 else ""
        except (InstallError, OSError):
            signer = ""
        self.info("Chrome installer signature: %s, signed by: %s", "valid" if valid else "NOT valid",
                  signer[:120] or "unknown")
        return valid is True and bool(CHROME_SIGNER_RE.search(signer))

    def install_chrome_windows(self, wait_s: float = 180.0) -> Optional[str]:
        """Download Google's per-user Chrome installer, check Google's signature, run it silently; the chrome.exe path
        when Chrome is there afterwards, else None (the caller then shows the download link, as before)."""
        dest = self.install_root / "downloads" / "ChromeSetup.exe"
        self.info("Google Chrome is not installed: downloading Google's installer (dl.google.com) ...")
        try:
            dest.parent.mkdir(parents=True, exist_ok=True)
            download(CHROME_INSTALLER_URL, dest, timeout=300)
            if not self.chrome_signed_by_google(dest):
                self.warn("The downloaded Chrome installer is not validly signed by Google, so it was not run.")
                return None
            self.info("installing Google Chrome for this Windows user (no admin rights needed; 1-3 minutes) ...")
            proc = self.run([str(dest), "/silent", "/install"], env=clean_env(), check=False, timeout=900)
            deadline = time.monotonic() + wait_s  # Google's installer can return before chrome.exe is in place
            while True:
                found = find_chrome(self.system)
                if found or time.monotonic() >= deadline:
                    break
                time.sleep(3)
            if not found:
                self.warn(f"Google's Chrome installer ended (exit {proc.returncode}) but Chrome was not found.")
            return found
        except (InstallError, OSError) as exc:
            self.warn(f"Installing Google Chrome did not work ({exc}).")
            return None
        finally:
            with contextlib.suppress(OSError):
                dest.unlink()

    def check_chrome(self) -> None:
        found = find_chrome(self.system)
        if not found and self.is_win and not self.dry_system and not getattr(self.args, "no_chrome_install", False):
            found = self.install_chrome_windows()
            if found:
                self.info("Google Chrome installed")
        if found:
            self.info("found %s", found)
        elif self.system == "Linux":
            self.warn("Google Chrome (or Chromium) is not installed. Scalefox needs it to place orders. "
                      f"Download Google Chrome from {CHROME_DOWNLOAD_URL} (the .deb / .rpm for your system) or "
                      "install Chromium from your distribution, then you are ready.")
        else:
            self.warn("Google Chrome is not installed. Scalefox needs it to place orders. "
                      f"Download it from {CHROME_DOWNLOAD_URL} , install it, then you are ready.")

    def launchagent_path(self) -> Path:
        base = os.environ.get("SCALEFOX_LAUNCHAGENTS_DIR")
        if base:
            return Path(base) / f"{LAUNCHD_LABEL}.plist"
        return Path(os.environ.get("HOME") or os.path.expanduser("~")) / "Library" / "LaunchAgents" / \
            f"{LAUNCHD_LABEL}.plist"

    def install_autostart(self) -> None:
        if self.system == "Darwin":
            plist = self.launchagent_path()
            plist.parent.mkdir(parents=True, exist_ok=True)
            content = launchagent_plist(str(L.venv_python(self.launcher_venv, system=self.system)), str(self.install_root / "launcher.py"),
                                        str(self.install_root), str(self.data_root))
            with open(plist, "wb") as fh:
                plistlib.dump(content, fh)
            self.info("wrote %s", plist)
            cmds = launchctl_commands(os.getuid(), str(plist))
            self.run_system(cmds["bootout"])
            proc = self.run_system(cmds["bootstrap"])
            if proc.returncode != 0:
                proc = self.run_system(cmds["load_fallback"])
            if proc.returncode != 0:
                self.warn("Could not register start-at-login (launchctl failed). Scalefox will still start now.")
            else:
                self.autostart_started = not self.dry_system
                self.info("Scalefox will start at every login (LaunchAgent %s, restarts if it stops)",
                          LAUNCHD_LABEL)
            self.state["autostart"] = "launchd"
        elif self.is_win:
            xml_path = self.install_root / "scalefox-task.xml"
            xml = windows_task_xml(str(self.launcher_python()),
                                   str(self.install_root / "launcher.py"), str(self.install_root), windows_user(),
                                   data_root=str(self.data_root))
            xml_path.write_text(xml, encoding="utf-16")
            cmds = schtasks_commands(str(xml_path))
            L.clear_hold(self.data_root)  # Scalefox may start from here on (the /Run below, or the task's retry)
            proc = self.run_system(cmds["create"])
            if proc.returncode != 0:
                self.warn("Could not create the scheduled task 'Scalefox'. Scalefox will still start now.")
            else:
                run = self.run_system(cmds["run"])
                self.autostart_started = run.returncode == 0 and not self.dry_system
                self.info("Scalefox will start at every logon (scheduled task %s, restarts on failure)",
                          WINDOWS_TASK_NAME)
            self.state["autostart"] = "schtasks"
        elif self.system == "Linux":
            if not (self.systemd_user_available() and self._install_systemd()):
                self._install_xdg_autostart()
        else:
            self.warn("Start at login is not supported on this system; start it with launcher.py.")
            self.state["autostart"] = None

    def desktop_dir(self) -> Path:
        if self.system == "Linux":  # the app menu (~/.local/share/applications), where Linux desktops look
            return Path(os.environ.get("SCALEFOX_APPLICATIONS_DIR") or xdg_dir("data") / "applications")
        override = os.environ.get("SCALEFOX_DESKTOP_DIR")
        if override:
            return Path(override)
        if self.is_win:
            return Path(windows_desktop_dir())
        return Path(os.environ.get("HOME") or os.path.expanduser("~")) / "Desktop"

    def create_shortcut(self) -> None:
        path, body = shortcut_spec(self.system, str(self.desktop_dir()), self.url() + "/")
        try:
            Path(path).parent.mkdir(parents=True, exist_ok=True)
            Path(path).write_bytes(body)
            self.state["shortcut"] = path
            self.info("created %s (opens %s)", path, self.url())
        except OSError as exc:
            self.warn(f"Could not create the desktop link ({exc}). Bookmark {self.url()} instead.")

    def port_busy(self, port: int) -> bool:
        return L.port_in_use(port)  # one connect-based check shared with the launcher (TIME_WAIT never counts)

    def check_port(self, wait: float = 5.0) -> None:
        """Stop with a clear message when the app port cannot be used (another program, or reserved by Windows)."""
        port = self.port()
        problem = port_problem(port)
        deadline = time.monotonic() + wait
        while problem == "in_use" and time.monotonic() < deadline:  # a just-stopped app may still hold it briefly
            time.sleep(0.5)
            problem = port_problem(port)
        if problem == "in_use" and not self.is_win:
            # POSIX binds with SO_REUSEADDR (like waitress): TIME_WAIT never fails it, so an address-in-use that
            # outlasts the wait is a socket bound/listening there (one that does not accept, or a full backlog).
            # The app could not bind either: say so now instead of waiting for /health.
            problem = "busy"
        if not problem:
            self.info("port %d is free", port)
            return
        excluded = windows_excluded_ranges() if self.is_win else []
        hit = [r for r in excluded if r[0] <= port <= r[1]]
        free = suggest_port(port, excluded)
        chosen_by_hand = bool(getattr(self.args, "port", None) or os.environ.get("SCALEFOX_PORT"))
        if (problem in ("busy", "reserved") or hit) and free and not chosen_by_hand:
            # 28 Dec 2026 (owner: one-click setup, fixed port): no port was chosen by hand, so take the next free one;
            # prepare_data_root saves it in settings.json (the launcher, the updater and the desktop link use it).
            why = "is used by another program" if problem == "busy" else "is reserved by Windows"
            self.warn(f"Port {port} {why}, so Scalefox uses port {free} instead (saved as its port). "
                      f"The dashboard is at http://127.0.0.1:{free}")
            self.args.port = free
            return
        again = (f"Run the installer again with another port, e.g.  "
                 f"{'install_windows.bat' if self.is_win else 'install.py'} --port {free}  "
                 "(the choice is saved in settings.json)." if free else
                 "Restart the computer and run the installer again.")
        if problem == "busy":
            raise InstallError(f"Port {port} is already used by another program, so Scalefox cannot start.",
                               "Close that program (or restart the computer) and run the installer again. " + again)
        if problem == "reserved" or hit:
            where = (f" (Windows excluded port range {hit[0][0]}-{hit[0][1]}, used by Hyper-V, WSL or Docker)"
                     if hit else " (reserved by the system; on Windows Hyper-V, WSL or Docker reserve port ranges - "
                     "see: netsh interface ipv4 show excludedportrange protocol=tcp)")
            raise InstallError(f"Port {port} cannot be used{where}, so Scalefox cannot start.", again)
        self.warn(f"Port {port} still looks in use although nothing answers on it; trying anyway. {again}")

    def launcher_python(self) -> Path:
        py = L.venv_python(self.launcher_venv, system=self.system, windowed=self.is_win)
        if self.is_win and not self.dry_system:
            fallback = L.venv_python(self.launcher_venv, system=self.system, windowed=False)
            if L.smart_app_control_on():
                # 28 Dec 2026 (client laptop): Smart App Control blocks pythonw.exe; trying it showed the venv
                # redirector's "Python Launcher is sorry to say" box and a Windows Security warning. Do not try it.
                self.info("Windows Smart App Control is on: the launcher runs with %s", fallback.name)
                return fallback
            # probe the base interpreter's pythonw.exe first: a blocked file then fails to start without any box
            for probe in [p for p in (L.venv_base_pythonw(self.launcher_venv), py) if p is not None]:
                try:
                    proc = self.run([str(probe), "-c", "import sys"], env=clean_env(), check=False, timeout=30)
                except (InstallError, OSError):
                    proc = None
                if proc is None or proc.returncode != 0:
                    self.info("launcher pythonw.exe blocked or failed; falling back to %s", fallback.name)
                    return fallback
        return py

    def launcher_env(self) -> Dict[str, str]:
        env = clean_env()
        env["SCALEFOX_HOME"] = str(self.install_root)
        env["SCALEFOX_DATA_DIR"] = str(self.data_root)
        return env

    def start_app(self) -> None:
        port = self.port()
        L.clear_hold(self.data_root)
        if not self.autostart_started:
            if self.port_busy(port):
                raise InstallError(f"Port {port} is already used by another program, so Scalefox cannot start.",
                                   "Close that program (or restart the computer) and run the installer again.")
            py = self.launcher_python()
            cmd = [str(py), str(self.install_root / "launcher.py")]
            kwargs = {}
            if self.is_win:
                kwargs["creationflags"] = 0x00000008 | 0x00000200  # DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP
            else:
                kwargs["start_new_session"] = True
            subprocess.Popen(cmd, cwd=str(self.install_root), env=self.launcher_env(), stdin=subprocess.DEVNULL,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, close_fds=True, **kwargs)
            self.info("launcher started")
        timeout = float(self.args.timeout)
        self.info("waiting for %s (up to %.0fs)", L.health_url(port), timeout)
        start = time.monotonic()
        while time.monotonic() - start < timeout:
            if L.check_health(port, timeout=3):
                self.info("healthy after %.1fs", time.monotonic() - start)
                return
            time.sleep(1)
        tail = ""
        for name in ("launcher.log", "app.log"):
            p = self.data_root / "logs" / name
            if p.is_file():
                lines = p.read_text(encoding="utf-8", errors="replace").splitlines()[-15:]
                tail += f"\n--- last lines of {p} ---\n" + "\n".join(lines)
        raise InstallError(f"Scalefox did not answer {L.health_url(port)} within {timeout:.0f}s.{tail}",
                           "Run the installer again; if it fails again send installer.log and the data logs folder.")

    # ---------------------------------------------------------------- uninstall
    def confirm_delete_data(self) -> bool:
        want = str(self.data_root)
        given = self.args.confirm_delete_data
        if given is not None:
            return Path(given).expanduser().resolve() == self.data_root.resolve()
        if sys.stdin is not None and sys.stdin.isatty():
            print(f"\nThis permanently deletes ALL Scalefox data in:\n  {want}\n"
                  "(accounts, cards, signed-in store profiles, order history, backups).")
            try:  # Windows: a stdin on the NUL device reports isatty() True, then input() hits end of file
                return input("Type DELETE to confirm: ").strip() == "DELETE"
            except (EOFError, OSError):
                print()
                return False
        return False

    def uninstall(self) -> int:
        self.safety_checks()
        log_file = self.install_root / "installer.log" if self.install_root.is_dir() else None
        self.setup_logging(log_file)
        if self.args.delete_data and not self.confirm_delete_data():
            log.info("Data deletion was not confirmed. Nothing was changed.")
            log.info("(To delete data non-interactively pass --confirm-delete-data \"%s\")", self.data_root)
            return 2
        self.step_total = 5 if self.args.delete_data else 4
        log.info("=" * 60)
        log.info("Scalefox uninstall (%s)", now_iso())

        self.step("Stopping Scalefox and removing start at login")
        self.stop_everything(remove_autostart=True)

        self.step("Removing the desktop link")
        sc = self.state.get("shortcut")
        if sc and Path(sc).is_file():
            Path(sc).unlink()
            self.info("removed %s", sc)
        else:
            self.info("none found")

        self.step("Removing the Scalefox code")
        markers = ("install-state.json", "installer.log", "releases", "launcher.py")
        if self.install_root.is_dir():
            if not any((self.install_root / m).exists() for m in markers):
                raise InstallError(f"{self.install_root} does not look like a Scalefox install; not deleting it.")
            for h in list(log.handlers):
                if isinstance(h, logging.FileHandler):
                    log.removeHandler(h)
                    h.close()
            rmtree(self.install_root)
            self.info("removed %s", self.install_root)
        else:
            self.info("not installed at %s", self.install_root)
        noted = L.read_location_note()
        if noted and str(noted[0]) == str(self.install_root):
            with contextlib.suppress(OSError):
                (L.location_dir() / L.LOCATION_NOTE).unlink()
                self.info("removed the location note")

        if self.data_root.is_dir():
            ulog = self.data_root / "logs" / "uninstall.log"
            ulog.parent.mkdir(parents=True, exist_ok=True)
            with open(ulog, "a", encoding="utf-8") as fh:
                fh.write(f"{now_iso()} code removed from {self.install_root}; data kept until next step\n")

        if self.args.delete_data:
            self.step("Deleting the data folder (confirmed)")
            if self.data_root.is_dir():
                if not any((self.data_root / m).exists() for m in ("api_token", "settings.json")):
                    raise InstallError(f"{self.data_root} does not look like Scalefox data; not deleting it.")
                rmtree(self.data_root)
                self.info("deleted %s", self.data_root)
            else:
                self.info("no data folder at %s", self.data_root)
        else:
            self.step("Keeping your data")
            self.info("kept %s (delete it yourself, or run --uninstall --delete-data)", self.data_root)
        log.info("")
        log.info("Scalefox was uninstalled.")
        return 0


# =========================================================================== network / git helpers

_OPENER = urllib.request.build_opener()


def windows_signature_valid(path) -> Optional[bool]:
    """WinVerifyTrust (WINTRUST_ACTION_GENERIC_VERIFY_V2, no UI, whole chain): True = the file carries a valid, trusted
    Authenticode signature; False = it does not; None = not Windows / the check could not run."""
    if os.name != "nt":
        return None
    try:
        import ctypes
        from ctypes import wintypes

        class _Guid(ctypes.Structure):
            _fields_ = [("Data1", wintypes.DWORD), ("Data2", wintypes.WORD), ("Data3", wintypes.WORD),
                        ("Data4", ctypes.c_ubyte * 8)]

        class _FileInfo(ctypes.Structure):
            _fields_ = [("cbStruct", wintypes.DWORD), ("pcwszFilePath", wintypes.LPCWSTR), ("hFile", wintypes.HANDLE),
                        ("pgKnownSubject", ctypes.c_void_p)]

        class _TrustData(ctypes.Structure):
            _fields_ = [("cbStruct", wintypes.DWORD), ("pPolicyCallbackData", ctypes.c_void_p),
                        ("pSIPClientData", ctypes.c_void_p), ("dwUIChoice", wintypes.DWORD),
                        ("fdwRevocationChecks", wintypes.DWORD), ("dwUnionChoice", wintypes.DWORD),
                        ("pFile", ctypes.POINTER(_FileInfo)), ("dwStateAction", wintypes.DWORD),
                        ("hWVTStateData", wintypes.HANDLE), ("pwszURLReference", wintypes.LPCWSTR),
                        ("dwProvFlags", wintypes.DWORD), ("dwUIContext", wintypes.DWORD),
                        ("pSignatureSettings", ctypes.c_void_p)]

        action = _Guid(0x00AAC56B, 0xCD44, 0x11D0, (ctypes.c_ubyte * 8)(0x8C, 0xC2, 0x00, 0xC0, 0x4F, 0xC2, 0x95, 0xEE))
        info = _FileInfo(ctypes.sizeof(_FileInfo), str(path), None, None)
        data = _TrustData()
        data.cbStruct = ctypes.sizeof(_TrustData)
        data.dwUIChoice = 2            # WTD_UI_NONE
        data.fdwRevocationChecks = 0   # WTD_REVOKE_NONE
        data.dwUnionChoice = 1         # WTD_CHOICE_FILE
        data.pFile = ctypes.pointer(info)
        data.dwStateAction = 1         # WTD_STATEACTION_VERIFY
        wvt = ctypes.windll.wintrust.WinVerifyTrust
        wvt.argtypes = [wintypes.HWND, ctypes.POINTER(_Guid), ctypes.c_void_p]
        wvt.restype = ctypes.c_long
        result = wvt(None, ctypes.byref(action), ctypes.byref(data))
        data.dwStateAction = 2         # WTD_STATEACTION_CLOSE
        wvt(None, ctypes.byref(action), ctypes.byref(data))
        return result == 0
    except Exception:  # noqa: BLE001
        return None


def download(url: str, dest: Path, timeout: float = 120) -> None:
    req = urllib.request.Request(url, headers={"User-Agent": f"scalefox-installer/{INSTALLER_VERSION}"})
    tmp = dest.with_name(dest.name + ".part")
    try:
        with _OPENER.open(req, timeout=timeout) as resp, open(tmp, "wb") as out:
            shutil.copyfileobj(resp, out, 1 << 20)
    except OSError as exc:
        if tmp.exists():
            tmp.unlink()
        raise InstallError(f"Download failed: {url} ({exc})", "Check your internet connection and re-run.")
    os.replace(tmp, dest)


def github_api() -> str:
    return (os.environ.get("SCALEFOX_GITHUB_API") or GITHUB_API).rstrip("/")


def github_repo() -> str:
    return os.environ.get("SCALEFOX_GITHUB_REPO") or GITHUB_REPO


def repo_configured(repo: str) -> bool:
    return bool(re.match(r"^[\w.-]+/[\w.-]+$", repo)) and not repo.startswith("OWNER/")


def _github_get(url: str, none_on_404: bool = False, timeout: float = 60) -> Optional[bytes]:
    req = urllib.request.Request(url, headers={"Accept": "application/vnd.github+json",
                                               "User-Agent": f"scalefox-installer/{INSTALLER_VERSION}"})
    try:
        with _OPENER.open(req, timeout=timeout) as resp:
            return resp.read()
    except urllib.error.HTTPError as exc:
        try:
            exc.close()
        except Exception:  # noqa: BLE001 - Python 3.9 raises KeyError for an HTTPError without a body
            pass
        if none_on_404 and exc.code == 404:
            return None
        raise InstallError(f"GitHub answered HTTP {exc.code} for {url}")
    except (urllib.error.URLError, OSError) as exc:
        raise InstallError(f"Could not reach GitHub ({getattr(exc, 'reason', exc)}).",
                           "Check your internet connection and run the installer again.")


def github_json(repo: str, path: str, none_on_404: bool = False):
    body = _github_get(f"{github_api()}/repos/{repo}{path}", none_on_404=none_on_404)
    if body is None:
        return None
    try:
        return json.loads(body.decode("utf-8"))
    except ValueError:
        raise InstallError(f"GitHub sent unreadable data for {path}.")


def release_offerable(rel) -> bool:
    """Same rule as the updater: a published (non-draft, non-pre-release) release with a plain vX.Y.Z tag."""
    if not isinstance(rel, dict) or rel.get("draft") is not False:
        return False
    if rel.get("prerelease") is not False:
        return False
    return bool(L.TAG_RE.match(str(rel.get("tag_name") or "")))


def latest_published_release(repo: str) -> Optional[str]:
    """GET /releases/latest (GitHub leaves out drafts and pre-releases; checked again). Never looks at bare tags."""
    rel = github_json(repo, "/releases/latest", none_on_404=True)
    return str(rel["tag_name"]) if rel and release_offerable(rel) else None


def is_published_release(repo: str, tag: str) -> bool:
    rel = github_json(repo, f"/releases/tags/{tag}", none_on_404=True)
    return bool(rel) and rel.get("tag_name") == tag and release_offerable(rel)


def extract_tar_strip(archive: Path, dest: Path) -> int:
    """Extract a GitHub release tarball whose members sit under ONE top folder (stripped), like the updater:
    rejects absolute paths, '..' and ':' parts; skips links/devices; returns the number of files."""
    dest.mkdir(parents=True, exist_ok=True)
    with tarfile.open(archive, mode="r:*") as tar:
        members = [m for m in tar.getmembers() if m.name not in ("pax_global_header",)]
        tops = {PurePosixPath(m.name).parts[0] for m in members if PurePosixPath(m.name).parts}
        if len(tops) != 1:
            raise InstallError(f"The release archive has {len(tops)} top folders, expected 1.")
        count = 0
        for m in members:
            parts = PurePosixPath(m.name).parts[1:]
            if not parts:
                continue
            if m.name.startswith(("/", "\\")) or any(p in ("..", "") or ":" in p for p in parts):
                raise InstallError(f"The release archive has an unsafe path: {m.name!r}")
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
                log.debug("skipped non-regular archive entry %s", m.name)
        if count == 0:
            raise InstallError("The release archive is empty.")
        return count


def git_available(system: str) -> bool:
    git = shutil.which("git")
    if not git:
        return False
    if system == "Darwin" and os.path.realpath(git) == "/usr/bin/git":
        # /usr/bin/git is only a stub (it pops up an install dialog) until the Command Line Tools exist.
        try:
            return subprocess.run(["xcode-select", "-p"], capture_output=True, timeout=10).returncode == 0
        except (OSError, subprocess.SubprocessError):
            return False
    return True


# =========================================================================== CLI

def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="install.py",
        description="Install, repair or uninstall Scalefox on this computer (macOS, Windows or Linux). "
                    "Re-running it is safe: it repairs the install and keeps your data.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="Folders: code in ~/Scalefox (Windows %LOCALAPPDATA%\\Scalefox), data in ~/ScalefoxData "
               "(Windows %LOCALAPPDATA%\\ScalefoxData).\nLog: <code folder>/installer.log")
    p.add_argument("--source", help="install from this local folder or git repo/URL instead of the public repo")
    p.add_argument("--tag", help="install this published release vX.Y.Z (default: the newest published release; "
                                 "a repair keeps the installed one)")
    p.add_argument("--latest", action="store_true", help="on a repair, move to the newest published release")
    p.add_argument("--refetch", action="store_true", help="download the code again even if it is present")
    p.add_argument("--uv", help="use this uv binary instead of downloading the pinned one")
    p.add_argument("--port", type=int, help="local port (default 5077; env SCALEFOX_PORT)")
    p.add_argument("--no-autostart", action="store_true", help="do not set up start at login")
    p.add_argument("--no-shortcut", action="store_true", help="do not create the desktop link")
    p.add_argument("--no-browser", action="store_true", help="do not open the browser at the end")
    p.add_argument("--no-chrome-install", action="store_true",
                   help="Windows: do not install Google Chrome when it is missing (only say so)")
    p.add_argument("--timeout", type=float, default=240, help="seconds to wait for the app to answer /health")
    p.add_argument("--uninstall", action="store_true", help="remove code, autostart and desktop link (keeps data)")
    p.add_argument("--delete-data", action="store_true", help="with --uninstall: also delete the data folder")
    p.add_argument("--confirm-delete-data", metavar="DATA_PATH",
                   help="non-interactive confirmation for --delete-data: the exact data folder path")
    return p


def main(argv: Optional[List[str]] = None) -> int:
    L.safe_stdio()  # a Windows console / pipe without UTF-8 (cp1252) must not crash the installer on any message
    args = build_parser().parse_args(argv)
    if args.delete_data and not args.uninstall:
        print("--delete-data only works together with --uninstall")
        return 2
    if sys.version_info < (3, 9):
        print("Python 3.9 or newer is needed to run the installer.")
        return 2
    inst = Installer(args)
    try:
        return inst.uninstall() if args.uninstall else inst.install()
    except InstallError as exc:
        if not log.handlers:
            inst.setup_logging(None)
        log.error("")
        log.error("FAILED: %s", exc)
        if exc.hint:
            log.error("What to do: %s", exc.hint)
        if (inst.install_root / "installer.log").exists():
            log.error("Full log: %s", inst.install_root / "installer.log")
        return 1
    except KeyboardInterrupt:
        log.error("Cancelled.")
        return 130


if __name__ == "__main__":
    sys.exit(main())
