"""'Send logs to developer' (27 Dec 2026, public app step 10).

build_bundle(days) packs one zip in <data root>/logs/bundles/ with:
  system.json      app version (the same value GET /health answers), OS, Python, Chrome version (if found), days
  environment.json 29 Dec 2026 (Windows audit G9): Windows edition + build, Smart App Control, the last 50
                   CodeIntegrity blocks, Defender real-time, the "Scalefox" scheduled task, install state (current.txt,
                   VERSION, releases/, venv-*, launcher.py / update.py vs the active release), free disk, Chrome, app
                   port + /health; on macOS / Linux the OS version, LaunchAgent / systemd unit and install state.
                   Each probe has a short time limit and never fails the bundle (environment_facts)
  settings.json    <data root>/settings.json without any secret key
  activity/        logs/activity/YYYY-MM-DD.jsonl of the chosen days (step 9)
  journal/         logs/journal/<day>/*.jsonl run flight records of those days
  logs/            update.log (+ rotated), update-run.log, launcher.log (+ rotated), app.log tail (+ the last rotated
                   one), launchd out/err tail, any other *.log of the data root's logs folder, installer.log tail
                   (+ rotated) and any *.log of the install root / its logs folder (bootstrap / setup logs)
  screenshots/     failure screenshots from evidence/<day>/ of those days (optional, newest first, size-capped);
                   never one of a payment / card / bank / OTP / UPI step (it can show the card number or CVV the app
                   filled in): only shots whose run-journal FAILURE record says the screen was not a payment step
  MANIFEST.json    every file packed, its size, what was skipped and how many lines the second redaction pass changed
Every text file is redacted AGAIN while it is packed (activity_log.redact / redact_obj), so a line written before a
redaction rule existed, or by another program (launcher, updater), never leaves the machine unredacted. The bundle
adds its own pass on top (bundle_redact, Windows audit G10): computer and account names, address labels, order ids
(store prefix + last 4 kept) and card last-4 digits. Screenshots
are images and cannot be redacted: the dialog says so and lets the person leave them out.

Senders (pluggable): `Sender.send(zip_path) -> dict`. SaveToDownloadsSender (default) copies the zip to the person's
Downloads (else Desktop) folder; UploadSender POSTs it (HTTPS multipart) to settings.json "log_destination" and is
used only when that is an https:// URL - the owner decides the destination later.
Standard library only.
"""
from __future__ import annotations

import getpass
import hashlib
import io
import json
import os
import platform
import plistlib
import re
import shutil
import socket
import subprocess
import sys
import threading
import time
import xml.etree.ElementTree as ET
import urllib.error
import urllib.request
import uuid
import zipfile
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

import activity_log
import app_paths
import oscompat

DEFAULT_DAYS = 7
MAX_DAYS = 30
TEXT_FILE_MAX = 8 * 1024 * 1024          # a bigger log is cut to its last 8 MB
APP_LOG_TAIL = 2 * 1024 * 1024           # app.log / launchd logs: last 2 MB
SCREENSHOT_MAX_TOTAL = 20 * 1024 * 1024  # all screenshots together
SCREENSHOT_MAX_COUNT = 60
TOTAL_MAX = 80 * 1024 * 1024             # everything (uncompressed); the rest is listed as skipped
KEEP_BUNDLES = 3


# ============================================================================================= what goes in
def chosen_days(days: int = DEFAULT_DAYS, today: Optional[datetime] = None) -> List[str]:
    days = max(1, min(MAX_DAYS, int(days)))
    today = today or datetime.now()
    return [(today - timedelta(days=i)).strftime("%Y-%m-%d") for i in range(days)][::-1]


def chrome_version() -> str:
    """Installed Google Chrome version, '' when not found (never starts Chrome on macOS / Windows)."""
    try:
        if sys.platform == "darwin":
            for chrome_app in (Path("/Applications/Google Chrome.app"), _user_home() / "Applications/Google Chrome.app"):
                plist = chrome_app / "Contents" / "Info.plist"
                if plist.is_file():
                    with open(plist, "rb") as fh:
                        return str(plistlib.load(fh).get("CFBundleShortVersionString") or "")
            return ""
        if os.name == "nt":
            import winreg  # type: ignore[import-not-found]
            for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
                try:
                    with winreg.OpenKey(hive, r"Software\Google\Chrome\BLBeacon") as key:
                        return str(winreg.QueryValueEx(key, "version")[0])
                except OSError:
                    continue
            return ""
        for exe in ("google-chrome", "google-chrome-stable", "chromium", "chromium-browser"):
            path = shutil.which(exe)
            if path:
                out = subprocess.run([path, "--version"], capture_output=True, text=True, timeout=5).stdout
                m = re.search(r"\d+(?:\.\d+){1,3}", out)
                return m.group(0) if m else ""
    except Exception:  # noqa: BLE001
        pass
    return ""


def settings_file() -> Path:
    return app_paths.env_path("SALEFOX_SETTINGS_FILE", "settings.json")


def load_settings() -> Dict[str, Any]:
    try:
        data = json.loads(settings_file().read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def settings_without_secrets(settings: Dict[str, Any]) -> Dict[str, Any]:
    """settings.json with every secret key removed (not just blanked), then redacted."""
    def strip(obj: Any) -> Any:
        if isinstance(obj, dict):
            return {k: strip(v) for k, v in obj.items() if not activity_log.is_secret_key(str(k))}
        if isinstance(obj, list):
            return [strip(v) for v in obj]
        return obj
    return activity_log.redact_obj(strip(settings))


def system_info(days: List[str]) -> Dict[str, Any]:
    info: Dict[str, Any] = {
        "app_version": app_paths.version(),
        "os": platform.platform(),
        "os_name": {"darwin": "macOS", "win32": "Windows"}.get(sys.platform, sys.platform),
        "machine": platform.machine(),
        "python": platform.python_version(),
        "chrome": chrome_version() or "not found",
        "data_root": str(app_paths.data_root()),
        "created": datetime.now().astimezone().isoformat(timespec="seconds"),
        "days": days,
    }
    home = os.environ.get("SCALEFOX_HOME", "").strip()
    if home:
        try:
            info["install_version_file"] = (Path(home) / "VERSION").read_text(encoding="utf-8").strip()
        except OSError:
            pass
    return activity_log.redact_obj(info)


# ============================================================================================= environment.json (G9)
# 29 Dec 2026 (Windows audit G9): the 28 Dec client case needed a second round (an assistant on the laptop) for facts
# the bundle did not carry. Read-only probes, each with a short time limit, run side by side; whatever fails is written
# down with its reason (PowerShell blocked / Constrained Language Mode, access denied, timed out) and never stops the
# bundle. Everything is redacted by clean_obj before it is packed.
SERVING_PORT: Optional[int] = None  # set by app.main(): /health is asked only inside the running app
FACT_TIMEOUT = 8.0                  # one probe (seconds)
FACTS_DEADLINE = 20.0               # all probes together
TASK_NAME = "Scalefox"              # installer/install.py WINDOWS_TASK_NAME
LAUNCHD_LABEL = "in.scalefox.user"  # installer/install.py LAUNCHD_LABEL (never the developer's com.scalefox.app)
SYSTEMD_UNIT = "scalefox.service"   # installer/install.py SYSTEMD_UNIT
CI_EVENT_IDS = (3033, 3034, 3076, 3077)
CI_MAX_EVENTS = 50
_TASK_RESULTS = {0: "finished OK", 1: "exit code 1", 267008: "ready", 267009: "running", 267010: "disabled",
                 267011: "has not run yet", 267014: "stopped by the user", 2147750687: "already running",
                 3221225786: "closed (Ctrl+C / window closed)"}
_SAFE_TAG = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
# PowerShell 5.1, Constrained-Language safe: cmdlets, hashtables, string concatenation only (no .NET calls except the
# optional UTF-8 output line inside its own try). No double quotes, so it passes through the command line unchanged.
_PS_SCRIPT = "; ".join([
    "$ErrorActionPreference = 'Stop'",
    "try { [Console]::OutputEncoding = [Text.Encoding]::UTF8 } catch { }",
    "$o = @{}",
    "$o.language_mode = '' + $ExecutionContext.SessionState.LanguageMode",
    "try { $m = Get-MpComputerStatus; $o.defender = @{ realtime = $m.RealTimeProtectionEnabled; "
    "antivirus = $m.AntivirusEnabled; mode = '' + $m.AMRunningMode } } catch { $o.defender = @{ error = '' + "
    "$_.Exception.Message } }",
    "try { $t = Get-ScheduledTask -TaskName '" + TASK_NAME + "' -ErrorAction SilentlyContinue; "
    "if ($null -eq $t) { $o.task = @{ exists = $false } } else { $t = @($t)[0]; $i = Get-ScheduledTaskInfo -InputObject $t; "
    "$acts = @(); foreach ($a in $t.Actions) { $acts += ('' + $a.Execute + ' ' + $a.Arguments).Trim() }; "
    "$last = $null; if ($i.LastRunTime) { $last = Get-Date $i.LastRunTime -Format o }; "
    "$o.task = @{ exists = $true; state = '' + $t.State; last_run = $last; last_result = $i.LastTaskResult; "
    "actions = $acts; run_level = '' + $t.Principal.RunLevel; logon_type = '' + $t.Principal.LogonType; "
    "user = '' + $t.Principal.UserId } } } catch { $o.task = @{ error = '' + $_.Exception.Message } }",
    "$o | ConvertTo-Json -Depth 4 -Compress",
])


def _run(cmd: List[str], timeout: float = FACT_TIMEOUT) -> subprocess.CompletedProcess:
    """One read-only helper program, no window, no input, at most FACT_TIMEOUT seconds."""
    return subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace",
                          timeout=min(float(timeout), FACT_TIMEOUT), stdin=subprocess.DEVNULL,
                          **oscompat.no_window_kwargs())


def _first_line(*texts: str, limit: int = 300) -> str:
    for t in texts:
        lines = [x.strip() for x in str(t or "").splitlines() if x.strip()]
        if lines:
            return " ".join(lines)[:limit]
    return ""


def _reg_value(path: str, name: str) -> Any:
    """A registry value (HKLM\\... / HKCU\\...), None when missing or unreadable: winreg, else reg.exe."""
    hive, _, sub = path.partition("\\")
    try:
        import winreg  # type: ignore[import-not-found]
    except ImportError:
        winreg = None
    if winreg is not None:
        try:
            root = {"HKLM": winreg.HKEY_LOCAL_MACHINE, "HKCU": winreg.HKEY_CURRENT_USER}[hive]
            with winreg.OpenKey(root, sub, 0, winreg.KEY_READ | getattr(winreg, "KEY_WOW64_64KEY", 0)) as key:
                return winreg.QueryValueEx(key, name)[0]
        except (OSError, KeyError):
            return None
    try:
        r = _run(["reg.exe", "query", path, "/v", name], FACT_TIMEOUT)
        m = re.search(r"^\s*" + re.escape(name) + r"\s+(REG_\w+)\s+(.*?)\s*$", r.stdout or "", re.M)
        if r.returncode != 0 or not m:
            return None
        return int(m.group(2), 16) if m.group(1) in ("REG_DWORD", "REG_QWORD") else m.group(2)
    except Exception:  # noqa: BLE001
        return None


def _win_edition() -> Dict[str, Any]:
    base = r"HKLM\SOFTWARE\Microsoft\Windows NT\CurrentVersion"
    v = {k: _reg_value(base, k) for k in ("ProductName", "EditionID", "DisplayVersion", "CurrentBuild",
                                          "CurrentBuildNumber", "UBR")}
    build = str(v["CurrentBuild"] or v["CurrentBuildNumber"] or "").strip()
    name = str(v["ProductName"] or "").strip() or f"Windows {platform.release()}"
    if build.isdigit() and int(build) >= 22000 and name.startswith("Windows 10"):
        name = "Windows 11" + name[len("Windows 10"):]  # Windows 11 still says "Windows 10" in ProductName
    return {"edition": f"{name} {build}".strip(), "product_name": v["ProductName"], "edition_id": v["EditionID"],
            "display_version": v["DisplayVersion"], "build": build, "ubr": v["UBR"], "platform": platform.platform()}


def _win_sac() -> Dict[str, Any]:
    raw = _reg_value(r"HKLM\SYSTEM\CurrentControlSet\Control\CI\Policy", "VerifiedAndReputablePolicyState")
    if raw is None:
        state = "not set"
    else:
        state = {0: "off", 1: "on", 2: "evaluation"}.get(raw if isinstance(raw, int) else -1, f"unknown ({raw})")
    return {"state": state, "raw": raw,
            "note": "on = Smart App Control blocks unsigned / unknown programs (pythonw.exe, uv's venv launcher)"}


def _parse_ci_events(text: str) -> List[Dict[str, Any]]:
    ns = "{http://schemas.microsoft.com/win/2004/08/events/event}"
    body = re.sub(r"<\?xml[^>]*\?>", "", text or "")
    root = ET.fromstring("<Events>" + body + "</Events>")
    out = []
    for ev in root.iter(ns + "Event"):
        system = ev.find(ns + "System")
        if system is None:
            continue
        try:
            eid = int((system.findtext(ns + "EventID") or "0").strip())
        except ValueError:
            eid = 0
        created = system.find(ns + "TimeCreated")
        data = {d.get("Name"): (d.text or "") for d in ev.iter(ns + "Data")}
        out.append({"id": eid, "time": created.get("SystemTime") if created is not None else None,
                    # 3076/3077 say "File Name"/"Process Name"; 3033/3034 say FileNameBuffer/ProcessNameBuffer
                    # (1 Jan 2027 client bundle: 48 events of 3033 came back without a file name)
                    "file": data.get("File Name") or data.get("FileName") or data.get("FileNameBuffer"),
                    "process": (data.get("Process Name") or data.get("ProcessName")
                                or data.get("ProcessNameBuffer")),
                    "policy": data.get("PolicyName")})
    return out


def _win_codeintegrity() -> Dict[str, Any]:
    query = "*[System[(" + " or ".join(f"EventID={i}" for i in CI_EVENT_IDS) + ")]]"
    r = _run(["wevtutil.exe", "qe", "Microsoft-Windows-CodeIntegrity/Operational", f"/q:{query}",
              f"/c:{CI_MAX_EVENTS}", "/rd:true", "/f:xml"], FACT_TIMEOUT)
    if r.returncode != 0:
        return {"error": f"wevtutil exit {r.returncode}: {_first_line(r.stderr, r.stdout)}"}
    try:
        events = _parse_ci_events(r.stdout)
    except ET.ParseError as exc:
        return {"error": f"could not read the events ({exc})", "raw": (r.stdout or "")[:2000]}
    counts: Dict[str, int] = {}
    for e in events:
        counts[str(e["id"])] = counts.get(str(e["id"]), 0) + 1
    return {"events": events, "counts": dict(sorted(counts.items())), "ids": list(CI_EVENT_IDS), "newest_first": True}


def _win_powershell() -> Dict[str, Any]:
    cmd = ["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-Command", _PS_SCRIPT]
    try:
        r = _run(cmd, FACT_TIMEOUT)
    except subprocess.TimeoutExpired as exc:
        return {"error": f"PowerShell timed out after {exc.timeout:g} s"}
    except OSError as exc:
        return {"error": f"PowerShell could not start: {type(exc).__name__}: {exc}"}
    out = (r.stdout or "").strip()
    start = out.find("{")
    try:
        data = json.loads(out[start:]) if r.returncode == 0 and start >= 0 else None
    except ValueError:
        data = None
    if not isinstance(data, dict):
        return {"error": f"PowerShell failed (exit {r.returncode}): {_first_line(r.stderr, r.stdout)}"}
    return data


_WELL_KNOWN_PRINCIPALS = re.compile(r"(?i)^(?:NT AUTHORITY\\)?(?:SYSTEM|LOCAL SERVICE|NETWORK SERVICE|INTERACTIVE|"
                                    r"Users|Administrators)$|^S-1-5-(?:18|19|20|4|32-545|32-544)$")


def _task_result(task: Dict[str, Any]) -> Dict[str, Any]:
    user = str(task.get("user") or "").strip()
    if user and not _WELL_KNOWN_PRINCIPALS.match(user):
        task["user"] = "[user]"  # the person's own account (HOST\First Last / a SID): who, not which name
    code = task.get("last_result")
    if isinstance(code, int) and not isinstance(code, bool):
        code &= 0xFFFFFFFF
        task["last_result_hex"] = hex(code)
        task["last_result_text"] = _TASK_RESULTS.get(code, "the launcher's / Windows' exit code")
    return task


def _win_task_schtasks(timeout: float = FACT_TIMEOUT) -> Dict[str, Any]:
    """Fallback when PowerShell cannot answer: schtasks.exe (definition as XML; the status text as written)."""
    timeout = max(1.0, min(timeout, FACT_TIMEOUT))
    r = _run(["schtasks.exe", "/Query", "/TN", TASK_NAME, "/XML"], timeout)
    if r.returncode != 0:
        return {"exists": False, "source": "schtasks", "reason": _first_line(r.stderr, r.stdout)}
    task: Dict[str, Any] = {"exists": True, "source": "schtasks"}
    try:
        root = ET.fromstring(re.sub(r"<\?xml[^>]*\?>", "", r.stdout or "").strip())
        ns = root.tag.split("}")[0] + "}" if root.tag.startswith("{") else ""
        task["actions"] = [((ex.findtext(ns + "Command") or "") + " " + (ex.findtext(ns + "Arguments") or "")).strip()
                           for ex in root.iter(ns + "Exec")]
        task["run_level"] = root.findtext(f".//{ns}Principal/{ns}RunLevel") or "LeastPrivilege (default)"
        task["logon_type"] = root.findtext(f".//{ns}Principal/{ns}LogonType")
        task["user"] = root.findtext(f".//{ns}Principal/{ns}UserId")
    except ET.ParseError as exc:
        task["xml_error"] = str(exc)
    try:
        v = _run(["schtasks.exe", "/Query", "/TN", TASK_NAME, "/V", "/FO", "LIST"], timeout)
        task["status_text"] = (v.stdout or v.stderr or "")[:2000]  # Status / Last Run Time / Last Result (as written)
        m = re.search(r"(?im)^\s*Last Result:\s*(-?\d+)", v.stdout or "")
        if m:
            task["last_result"] = int(m.group(1))
    except Exception as exc:  # noqa: BLE001
        task["status_error"] = f"{type(exc).__name__}: {exc}"
    return _task_result(task)


def _install_root() -> Optional[Path]:
    home = os.environ.get("SCALEFOX_HOME", "").strip()  # set by the launcher for the app it starts
    return Path(home) if home else None


def _sha256(path: Path) -> Optional[str]:
    try:
        return hashlib.sha256(path.read_bytes()).hexdigest()
    except OSError:
        return None


def _read_line(path: Path) -> Optional[str]:
    try:
        return path.read_text(encoding="utf-8", errors="replace").strip()[:80]
    except OSError:
        return None


def _install_state() -> Dict[str, Any]:
    root = _install_root()
    if root is None:
        return {"install_root": None, "note": "SCALEFOX_HOME is not set (the app was not started by the launcher)"}
    out: Dict[str, Any] = {"install_root": str(root), "exists": root.is_dir(),
                           "current_txt": _read_line(root / "current.txt"), "version_file": _read_line(root / "VERSION")}
    link = root / "current"
    if link.is_symlink():
        try:
            out["current"] = Path(os.readlink(link)).name
        except OSError:
            out["current"] = None
    try:
        out["releases"] = sorted(p.name for p in (root / "releases").iterdir() if p.is_dir())[:40]
    except OSError:
        out["releases"] = []
    try:
        out["venvs"] = sorted(p.name for p in root.glob("venv-*") if p.is_dir())[:40]
    except OSError:
        out["venvs"] = []
    out["launcher_venv"] = (root / "launcher-venv").is_dir()
    tag = out.get("current") or out.get("current_txt") or ""
    active = root / "releases" / tag if tag and _SAFE_TAG.match(tag) and (root / "releases" / tag).is_dir() else None
    out["active_release"] = tag if active else None
    files: Dict[str, Any] = {}
    for name, rel in (("launcher.py", ("installer", "launcher.py")), ("update.py", ("updater", "update.py"))):
        here, there = _sha256(root / name), (_sha256(active.joinpath(*rel)) if active else None)
        files[name] = {"sha256": here, "release_sha256": there,
                       "matches_release": (here == there) if here and there else None}
    out["files"] = files
    return out


def _disk() -> Dict[str, Any]:
    out: Dict[str, Any] = {}
    for key, folder in (("data_root", app_paths.data_root()), ("install_root", _install_root())):
        if folder is None:
            continue
        try:
            u = shutil.disk_usage(str(folder))
            out[key] = {"free_gb": round(u.free / 1e9, 1), "total_gb": round(u.total / 1e9, 1)}
        except OSError as exc:
            out[key] = {"error": type(exc).__name__}
    return out


def _configured_port() -> int:
    """Same order as app.resolve_port (no --port here): SCALEFOX_PORT > PORT > settings.json "port" > 5077."""
    for raw in (os.environ.get("SCALEFOX_PORT"), os.environ.get("PORT"), load_settings().get("port")):
        try:
            port = int(str(raw).strip())
        except (TypeError, ValueError):
            continue
        if 1 <= port <= 65535 and not isinstance(raw, bool):
            return port
    return 5077


def _health(port: int) -> Dict[str, Any]:
    """GET http://127.0.0.1:<port>/health (no proxy, 3 s)."""
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(f"http://127.0.0.1:{int(port)}/health", timeout=3) as resp:
            try:
                version = json.loads(resp.read(4000).decode("utf-8", errors="replace")).get("version")
            except (ValueError, AttributeError):
                version = None
            return {"answers": True, "status": resp.status, "version": version}
    except urllib.error.HTTPError as exc:
        return {"answers": True, "status": exc.code}
    except Exception as exc:  # noqa: BLE001
        return {"answers": False, "error": type(exc).__name__}


def _app_port() -> Dict[str, Any]:
    out: Dict[str, Any] = {"port": _configured_port()}
    if SERVING_PORT:
        out["serving_port"] = SERVING_PORT
        out["port_matches"] = SERVING_PORT == out["port"]
        out["health"] = _health(SERVING_PORT)
    else:
        out["health"] = "not checked (the bundle was built outside the running app)"
    return out


def _mac_version() -> Dict[str, Any]:
    try:
        r = _run(["sw_vers"], FACT_TIMEOUT)
        kv = dict(re.findall(r"(?m)^\s*(\w+):\s*(.+?)\s*$", r.stdout or ""))
        if kv.get("ProductVersion"):
            return {"version": kv["ProductVersion"], "build": kv.get("BuildVersion")}
    except Exception:  # noqa: BLE001
        pass
    return {"version": platform.mac_ver()[0] or None, "build": None}


def _mac_launchagent() -> Dict[str, Any]:
    out: Dict[str, Any] = {"label": LAUNCHD_LABEL,
                           "plist": (Path(os.path.expanduser("~")) / "Library" / "LaunchAgents" /
                                     f"{LAUNCHD_LABEL}.plist").is_file()}
    r = _run(["launchctl", "print", f"gui/{os.getuid()}/{LAUNCHD_LABEL}"], FACT_TIMEOUT)
    if r.returncode != 0:
        out.update(loaded=False, reason=_first_line(r.stderr, r.stdout))
        return out
    out["loaded"] = True
    text = r.stdout or ""
    for key, rx, conv in (("state", r"^\s*state = (\S+)", str), ("pid", r"^\s*pid = (\d+)", int),
                          ("last_exit_code", r"^\s*last exit code = (-?\d+)", int)):
        m = re.search(rx, text, re.M)
        out[key] = conv(m.group(1)) if m else None
    return out


def _linux_os() -> Dict[str, Any]:
    try:
        text = Path("/etc/os-release").read_text(encoding="utf-8", errors="replace")
        m = re.search(r'(?m)^PRETTY_NAME="?([^"\n]+)"?', text)
        return {"version": m.group(1) if m else None, "kernel": platform.release()}
    except OSError:
        return {"version": None, "kernel": platform.release()}


def _linux_systemd() -> Dict[str, Any]:
    out: Dict[str, Any] = {"unit": SYSTEMD_UNIT, "xdg_autostart": (Path(os.path.expanduser("~")) / ".config" /
                                                                    "autostart" / "scalefox.desktop").is_file()}
    r = _run(["systemctl", "--user", "show", SYSTEMD_UNIT, "-p", "ActiveState", "-p", "SubState", "-p",
              "UnitFileState", "-p", "ExecMainStatus", "-p", "ExecMainStartTimestamp"], FACT_TIMEOUT)
    if r.returncode != 0:
        out["reason"] = _first_line(r.stderr, r.stdout)
    out.update(dict(re.findall(r"(?m)^(\w+)=(.*)$", r.stdout or "")))
    return out


def _collect(jobs: Dict[str, Callable[[], Any]], deadline: float) -> Dict[str, Any]:
    """Run the probes side by side (daemon threads); a probe still running at the deadline is reported, not waited
    for; an exception becomes {"error": ...}."""
    results: Dict[str, Any] = {}

    def run(name: str, fn: Callable[[], Any]) -> None:
        try:
            results[name] = fn()
        except subprocess.TimeoutExpired as exc:
            results[name] = {"error": f"timed out after {exc.timeout:g} s"}
        except FileNotFoundError as exc:
            results[name] = {"error": f"not found: {exc.filename or exc}"}
        except Exception as exc:  # noqa: BLE001
            results[name] = {"error": f"{type(exc).__name__}: {exc}"[:300]}
    threads = {name: threading.Thread(target=run, args=(name, fn), name=f"bundle-fact-{name}", daemon=True)
               for name, fn in jobs.items()}
    for t in threads.values():
        t.start()
    for name, t in threads.items():
        t.join(max(0.0, deadline - time.monotonic()))
    return {name: results[name] if name in results else {"error": f"timed out (all probes stop after "
                                                                  f"{FACTS_DEADLINE:g} s)"} for name in jobs}


def environment_facts() -> Dict[str, Any]:
    """Short, read-only facts about this computer and the install (environment.json). Never raises."""
    started = time.monotonic()
    deadline = started + FACTS_DEADLINE
    system = oscompat.system()
    facts: Dict[str, Any] = {"os_name": {"Windows": "Windows", "Darwin": "macOS"}.get(system, system),
                             "collected": datetime.now().astimezone().isoformat(timespec="seconds")}
    jobs: Dict[str, Callable[[], Any]] = {"install": _install_state, "disk": _disk, "app": _app_port,
                                          "chrome": lambda: chrome_version() or "not found"}
    if system == "Windows":
        jobs.update(windows=_win_edition, smart_app_control=_win_sac, codeintegrity=_win_codeintegrity,
                    powershell=_win_powershell)
    elif system == "Darwin":
        jobs.update(macos=_mac_version, autostart=_mac_launchagent)
    else:
        jobs.update(linux=_linux_os, autostart=_linux_systemd)
    got = _collect(jobs, deadline)
    if system == "Windows":
        ps = got.pop("powershell", {}) or {}
        ps_error = ps.get("error") if isinstance(ps, dict) else "no answer"
        facts["powershell"] = {"error": ps_error} if ps_error else {"language_mode": ps.get("language_mode")}
        defender = ps.get("defender") if not ps_error else None
        if not isinstance(defender, dict) or "error" in defender:
            raw = _reg_value(r"HKLM\SOFTWARE\Microsoft\Windows Defender\Real-Time Protection", "DisableRealtimeMonitoring")
            fallback: Dict[str, Any] = {"realtime": (raw != 1) if isinstance(raw, int) else None, "source": "registry"}
            if isinstance(defender, dict) and defender.get("error"):
                fallback["powershell_error"] = defender["error"]
            defender = fallback
        got["defender"] = defender
        task = ps.get("task") if not ps_error else None
        if isinstance(task, dict) and "error" not in task:
            got["scheduled_task"] = _task_result({**task, "source": "powershell"})
        elif deadline - time.monotonic() > 1:
            try:
                got["scheduled_task"] = _win_task_schtasks((deadline - time.monotonic()) / 2)
            except Exception as exc:  # noqa: BLE001
                got["scheduled_task"] = {"error": f"{type(exc).__name__}: {exc}"[:300]}
            if isinstance(task, dict) and task.get("error"):
                got["scheduled_task"]["powershell_error"] = task["error"]
        else:
            got["scheduled_task"] = {"error": "not checked (time limit reached)"}
    facts.update(got)
    facts["seconds"] = round(time.monotonic() - started, 1)
    return facts


def _logs_dir() -> Path:
    return app_paths.data_dir("logs")


def _journal_root() -> Path:
    return app_paths.env_path("SALEFOX_JOURNAL_DIR", "logs", "journal")


# 27 Dec 2026 (Phase B: the CVV is saved with the card and filled in by the app). A screenshot is an image: it cannot be
# redacted. So a failure screenshot is packed only when the run journal's FAILURE record that names it says the screen
# was NOT a payment step (run_journal.payment_step: page / address / message / last step). Left out: the
# "failure-payment" shots, any name with a payment word, and any shot with no journal record (unknown step).
_PAYMENT_NAME = re.compile(r"(?i)failure-payment|card|cvv|cvc|pay|bank|otp|upi|qr|billing|emi")


def _journal_failures(days: List[str]) -> Dict[str, Dict[str, Any]]:
    """{screenshot name: its FAILURE record} from the run journal of those days."""
    out: Dict[str, Dict[str, Any]] = {}
    root = _journal_root()
    for day in days:
        folder = root / day
        if not folder.is_dir():
            continue
        for f in folder.glob("*.jsonl"):
            try:
                lines = f.read_text(encoding="utf-8", errors="replace").splitlines()
            except OSError:
                continue
            for line in lines:
                try:
                    rec = json.loads(line)
                except ValueError:
                    continue
                if isinstance(rec, dict) and rec.get("level") == "FAILURE" and rec.get("screenshot"):
                    out[str(rec["screenshot"])] = rec
    return out


def payment_screenshot(name: str, record: Optional[Dict[str, Any]]) -> str:
    """'' when the failure screenshot may be packed, else why it is left out."""
    if _PAYMENT_NAME.search(name):
        return "payment step: may show card details"
    if record is None:
        return "step unknown (no run record): may show card details"
    try:
        import run_journal
    except ImportError:  # automation/ not on sys.path (log_bundle used on its own)
        sys.path.insert(0, str(Path(__file__).resolve().parent / "automation"))
        import run_journal
    if record.get("payment_step") or run_journal.payment_step(record.get("page", ""), record.get("url", ""),
                                                              record.get("msg", ""), record.get("last_step", "")):
        return "payment step: may show card details"
    return ""


def _plan(days: List[str], screenshots: bool) -> Tuple[List[Dict[str, Any]], List[str]]:
    """[{arc, path, kind: text|jsonl|image, tail}] in packing order, and notes on what was skipped."""
    items: List[Dict[str, Any]] = []
    skipped: List[str] = []
    act = activity_log.log_dir()
    for day in days:
        f = act / f"{day}.jsonl"
        if f.is_file():
            items.append({"arc": f"activity/{f.name}", "path": f, "kind": "jsonl", "group": "activity"})
    jroot = _journal_root()
    for day in days:
        folder = jroot / day
        if folder.is_dir():
            for f in sorted(folder.glob("*.jsonl")):
                items.append({"arc": f"journal/{day}/{f.name}", "path": f, "kind": "jsonl", "group": "journal"})
    logs = _logs_dir()
    names = [("update.log", "update"), ("update-run.log", "update"), ("launcher.log", "launcher")]
    for base, group in names:
        for f in [logs / base] + sorted(logs.glob(base + ".[0-9]*")):
            if f.is_file():
                items.append({"arc": f"logs/{f.name}", "path": f, "kind": "text", "group": group})
    for f in [logs / "app.log"] + sorted(logs.glob("app.log.[0-9]*"))[:1] + [logs / "launchd.out.log",
                                                                           logs / "launchd.err.log"]:
        if f.is_file():
            items.append({"arc": f"logs/{f.name}", "path": f, "kind": "text", "tail": APP_LOG_TAIL, "group": "app"})
    # 29 Dec 2026 (G9): any other log of the data root's logs folder (Chrome / setup helpers)
    packed = {it["path"].name for it in items if it["arc"].startswith("logs/")}
    try:
        others = sorted(f for f in logs.glob("*.log") if f.is_file() and f.name not in packed)
    except OSError:
        others = []
    for f in others:
        items.append({"arc": f"logs/{f.name}", "path": f, "kind": "text", "tail": APP_LOG_TAIL, "group": "other"})
    home = os.environ.get("SCALEFOX_HOME", "").strip()
    if home:
        root = Path(home)
        for f in [root / "installer.log"] + sorted(root.glob("installer.log.[0-9]*")):
            if f.is_file():
                items.append({"arc": f"logs/{f.name}", "path": f, "kind": "text", "tail": APP_LOG_TAIL,
                              "group": "installer"})
        # 29 Dec 2026 (G9): bootstrap / setup logs the Windows installer writes (install root or its logs folder)
        try:
            extra = sorted(f for f in list(root.glob("*.log")) + list((root / "logs").glob("*.log"))
                           if f.is_file() and f.name != "installer.log")
        except OSError:
            extra = []
        seen: set = set()
        for f in extra:
            if f.name in seen:
                continue
            seen.add(f.name)
            items.append({"arc": f"logs/install_root/{f.name}", "path": f, "kind": "text", "tail": APP_LOG_TAIL,
                          "group": "installer"})
    if screenshots:
        shots: List[Path] = []
        ev = app_paths.evidence_root()
        for day in days:
            folder = ev / day
            if folder.is_dir():
                shots += [f for f in folder.glob("*.png") if "failure" in f.name.lower() and f.is_file()]
        shots.sort(key=lambda f: f.stat().st_mtime, reverse=True)
        records = _journal_failures(days) if shots else {}
        total = 0
        for f in shots:
            why = payment_screenshot(f.name, records.get(f.name))
            if why:
                skipped.append(f"screenshot {f.parent.name}/{f.name} ({why})")
                continue
            size = f.stat().st_size
            if len([i for i in items if i["kind"] == "image"]) >= SCREENSHOT_MAX_COUNT or total + size > SCREENSHOT_MAX_TOTAL:
                skipped.append(f"screenshot {f.parent.name}/{f.name} (screenshot limit reached)")
                continue
            total += size
            items.append({"arc": f"screenshots/{f.parent.name}/{f.name}", "path": f, "kind": "image", "group": "screenshots"})
    return items, skipped


GROUP_LABELS = {
    "activity": "Activity log (runs, setup actions, errors)",
    "journal": "Checkout run records",
    "update": "Update log",
    "launcher": "Launcher log",
    "app": "App log (last part)",
    "installer": "Installer and setup logs (last part)",
    "other": "Other logs",
    "screenshots": "Screenshots of failed pages",
}


def summary(days: int = DEFAULT_DAYS, screenshots: bool = True) -> Dict[str, Any]:
    """What a bundle for `days` would contain (for the dialog): groups with file counts and sizes."""
    day_list = chosen_days(days)
    items, skipped = _plan(day_list, screenshots)
    groups: Dict[str, Dict[str, Any]] = {}
    for it in items:
        g = groups.setdefault(it["group"], {"id": it["group"], "label": GROUP_LABELS.get(it["group"], it["group"]),
                                            "files": 0, "bytes": 0})
        g["files"] += 1
        try:
            g["bytes"] += min(it["path"].stat().st_size, it.get("tail") or TEXT_FILE_MAX) if it["kind"] != "image" \
                else it["path"].stat().st_size
        except OSError:
            pass
    sender = get_sender(load_settings())
    return {"days": day_list, "groups": list(groups.values()), "skipped": skipped,
            "always": ["App version, OS, Python and Chrome version", "Settings (secrets removed)",
                       "Computer facts: Windows edition and build, Smart App Control, Defender, blocked-program "
                       "events, the start-at-login task, install folders, free disk space"],
            "destination": sender.describe(), "screenshots": screenshots,
            "removed": ["passwords", "OTPs", "card numbers and their last 4 digits", "CVV", "UPI / ATM PIN",
                        "tokens, cookies, Authorization headers"],
            "masked": ["phone numbers (98******11)", "emails (ab***@domain)",
                       "street lines and address names (PIN code kept for delivery checks)",
                       "receiver names (initials only)", "your home folder (shown as ~)",
                       "computer name and account name", "order numbers (last 4 kept)"]}


# ============================================================================================= bundle pass (G10)
# 29 Dec 2026 (Windows audit G10, the 28 Dec client bundles): on top of activity_log's rules the bundle hides what is
# private but was still in the files. Shape rules work on any computer (an old log, files re-packed elsewhere); the
# exact names of THIS computer, person and address book (_private_terms) catch every other spelling.
HOST_MASK, NAME_MASK, ADDRESS_MASK, LAST4_MASK = "[host]", "[name]", "[address hidden]", "XXXX"
_DEVICE_HOME_RE = re.compile(r"(?i)\\{1,2}Device\\{1,2}HarddiskVolume\d+\\{1,2}Users\\{1,2}[^\\\"'\n]+")
_DEFAULT_HOST_RE = re.compile(r"\b(?:DESKTOP|LAPTOP)-[A-Z0-9]{5,15}\b")       # Windows' own computer names
_GRANT_RE = re.compile(r"(?i)(/grant(?::r)?[\s'\",]+)(?!\[user\])([^'\"\n:]{1,80}?)(:\(?[A-Z,()]{1,20}\)?)")  # icacls
_XML_USER_RE = re.compile(r"(?i)(<(UserId|Author)>)([^<]{1,160})(</\2>)")    # scheduled-task XML
_SID_RE = re.compile(r"\bS-1-5-21(?:-\d+){3,4}\b")
# "<First> - <area> <PIN>" (delivery_addresses' label), wherever it is written
_LABEL_SHAPE_RE = re.compile(r"(?<![\w\[\]])(?!(?:the|a|an|to|with|address|at|for|of|and|in|on|is|it)\b)"
                             r"([A-Za-z][\w.'’]*(?: [A-Za-z][\w.'’]*)?) - ([^()\n'\"\[\]|]{1,80}?)\s*,?\s*"
                             r"(?<!\d)([1-9]\d{5})(?!\d)")
# "... chosen address (<label>)", "delivers to it (<label>, <PIN>)", "ships to it (<label>)"
_PAREN_LABEL_RE = re.compile(r"(?i)(chosen address|delivers to it|ships to it|delivering to it|added address|"
                             r"the address|saved address)(\s+)\((?!\[)([^()\n]{2,160}?)\)")
_QUOTED_LABEL_RE = re.compile(r"(?i)((?:chosen|added|saved|the) address|the chosen|house line of)(\s+)'(?!\[)([^'\n]{2,120})'")
_WITH_ADDRESS_RE = re.compile(r"(?i)(with the address )(?!\[)([^\n]{2,120}?)(?= at [\d?])")
# page text "Deliver to <name> <city> <PIN>" (Amazon's header)
_DELIVER_TO_RE = re.compile(r"(?i)\b(deliver(?:ing)?\s+to)\s+(?!\[)(?!(?:pin|pincode|pin code|postal code|the|this|it)\b)"
                            r"([^\n\"'|:()\[\]]{2,60}?)\s*(?<!\d)([1-9]\d{5})(?!\d)")
_ORDER_QUERY_RE = re.compile(r"(?i)([?&;](?:order|order_?id|order_?no|order_?number)=)([A-Za-z0-9-]{6,30})")
_LAST4_WORD_RE = re.compile(r"(?i)\b(ending(?:\s+(?:in|with))?|ends\s+(?:in|with)|last\s*(?:4|four)(?:\s+digits)?)"
                            r"(\s*[:#-]?\s*)(\d{4})(?!\d)")
_LAST4_STARS_RE = re.compile(r"(?<![\w*•])([*•xX]{2,})(\d{4})(?!\d)")
_LAST4_BRAND_RE = re.compile(r"(?i)\b(visa|master\s?card|rupay|amex|american express|maestro|diners(?: club)?|discover)"
                             r"(\s+(?:(?:debit|credit)\s+)?(?:card\s+)?)(\d{4})(?!\d)")
_CARD_BRANDS = ("visa", "master", "rupay", "amex", "american express", "maestro", "diners", "discover")
_LAST4_QUERY_RE = re.compile(r"(?i)([?&;](?:last_?4|card_?last_?4|last_?four)=)(\d{4})")
_LAST4_KEYS = {"last4", "last_4", "cardlast4", "card_last4", "card_last_4", "lastfour", "last_four", "card_last_four"}
# never treated as a person's / computer's name (Windows / macOS default accounts, words every log has)
_NAME_STOP = {"admin", "administrator", "user", "users", "owner", "guest", "default", "defaultuser0", "public",
              "windows", "scalefox", "office", "home", "test", "tester", "laptop", "desktop", "shop", "store", "work",
              "main", "local", "localhost", "system", "root", "support", "computer", "address", "profile", "account",
              "workgroup", "runner", "runneradmin", "mac", "macbook", "imac", "pc", "new", "the", "and"}


def _mask_order_id(value: Any) -> str:
    """'OD439512345678901234' -> 'OD…1234', '403-1234567-7654321' -> '…4321' (store prefix + last 4: enough to
    match an order with the person, not enough to look it up)."""
    s = str(value)
    if "…" in s:
        return s
    m = re.match(r"[A-Za-z]{1,3}(?=\d)", s)
    return (m.group(0) if m else "") + "…" + s[-4:]


def _clean_term(value: Any) -> str:
    return " ".join(str(value or "").split()).strip(" ,.-")


def _read_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _private_terms() -> Tuple[Tuple[Tuple[str, str], ...], Tuple[str, ...]]:
    """((exact term, mask), ...) and name words of THIS computer and person: the computer name, the account name
    (Windows USERNAME is the full 'First Last' of a local account), the macOS full name, the people / labels / areas /
    house lines of the saved address book and the store-profile labels. Common words never count (_NAME_STOP)."""
    exact: Dict[str, str] = {}
    words: set = set()

    def add(term: Any, mask: str, split: bool = False) -> None:
        term = _clean_term(term)
        if len(term) < 3 or term.lower() in _NAME_STOP or term.isdigit() or term.startswith(("[", "~", "/")):
            return
        exact.setdefault(term, mask)
        if split:
            for w in re.split(r"[\s._,-]+", term):
                if len(w) >= 4 and w.lower() not in _NAME_STOP and not w.isdigit():
                    words.add(w)
    try:
        hosts = {os.environ.get("COMPUTERNAME"), os.environ.get("HOSTNAME"), os.environ.get("USERDOMAIN")}
        try:
            name = socket.gethostname()
            hosts |= {name, name.split(".")[0]}
        except OSError:
            pass
        for h in hosts:
            add(h, HOST_MASK)
        people = {os.environ.get("USERNAME"), os.environ.get("USER"), os.environ.get("LOGNAME"),
                  os.path.basename(os.path.expanduser("~").rstrip("/\\"))}
        try:
            people.add(getpass.getuser())
        except Exception:  # noqa: BLE001
            pass
        try:
            import pwd  # POSIX only: the account's full name ("First Last")
            people.add(pwd.getpwuid(os.getuid()).pw_gecos.split(",")[0])
        except Exception:  # noqa: BLE001
            pass
        for person in people:
            add(person, NAME_MASK, split=True)
        book = _read_json(app_paths.env_path("SALEFOX_ADDRESSES", "accounts", "delivery_addresses.json"))
        for a in book if isinstance(book, list) else []:
            if isinstance(a, dict):
                add(a.get("name"), NAME_MASK, split=True)
                for key in ("label", "area", "house", "landmark", "line1", "line2", "street"):
                    if len(_clean_term(a.get(key))) >= 6:
                        add(a.get(key), ADDRESS_MASK)
        accounts = _read_json(app_paths.accounts_file())
        for rows in (accounts.values() if isinstance(accounts, dict) else []):
            for r in rows if isinstance(rows, list) else []:
                label = _clean_term(r.get("label")) if isinstance(r, dict) else ""
                if label and not re.fullmatch(r"(?i)(profile|account)\s*\d*", label):
                    add(label, NAME_MASK)
    except Exception:  # noqa: BLE001 - names are an extra; the shape rules still run
        pass
    pairs = tuple(sorted(exact.items(), key=lambda kv: len(kv[0]), reverse=True))
    return pairs, tuple(sorted(words, key=len, reverse=True))


def _compile_terms(terms: Tuple[Tuple[Tuple[str, str], ...], Tuple[str, ...]]):
    pairs, words = terms
    exact = re.compile(r"(?i)(?<![\w])(" + "|".join(re.escape(t) for t, _ in pairs) + r")(?![\w])") if pairs else None
    masks = {t.lower(): m for t, m in pairs}
    word = re.compile(r"(?i)(?<![\w])(" + "|".join(re.escape(w) for w in words) + r")(?![\w])") if words else None
    return exact, masks, word


def _label_mask(inner: str) -> str:
    pins = activity_log._PIN_CODE_RE.findall(inner)
    return ADDRESS_MASK + (f" {pins[-1]}" if pins else "")


def bundle_redact(s: Any, compiled=None) -> Any:
    """The bundle's own pass over one (already activity_log-redacted) string. Idempotent."""
    if not isinstance(s, str) or not s:
        return s
    try:
        exact, masks, word = compiled if compiled is not None else _compile_terms(_private_terms())
        low = s.lower()  # cheap word checks first: a rule runs only on a line that can contain its shape
        if "device" in low:
            s = _DEVICE_HOME_RE.sub("~", s)
        if "/grant" in low:
            s = _GRANT_RE.sub(lambda m: m.group(1) + "[user]" + m.group(3), s)
        if "<userid>" in low or "<author>" in low:
            s = _XML_USER_RE.sub(lambda m: m.group(1) + "[user]" + m.group(4), s)
        if "s-1-5-21" in low:
            s = _SID_RE.sub("[sid]", s)
        if "desktop-" in low or "laptop-" in low:
            s = _DEFAULT_HOST_RE.sub(HOST_MASK, s)
        if "addr" in low or " to it" in low:
            s = _PAREN_LABEL_RE.sub(lambda m: m.group(0) if re.fullmatch(r"[\s\d,]*", m.group(3))
                                    else f"{m.group(1)}{m.group(2)}({_label_mask(m.group(3))})", s)
            s = _WITH_ADDRESS_RE.sub(lambda m: m.group(1) + _label_mask(m.group(2)), s)
        if "addr" in low or "the chosen" in low or "house line" in low:
            s = _QUOTED_LABEL_RE.sub(lambda m: f"{m.group(1)}{m.group(2)}'{_label_mask(m.group(3))}'", s)
        if " - " in s:
            s = _LABEL_SHAPE_RE.sub(lambda m: f"{ADDRESS_MASK} {m.group(3)}", s)
        if "deliver" in low:
            s = _DELIVER_TO_RE.sub(lambda m: f"{m.group(1)} {ADDRESS_MASK} {m.group(3)}", s)
        # exact names after the label rules (a whole label becomes one mask, not '[name] - [address hidden]')
        if exact is not None:
            s = exact.sub(lambda m: masks.get(m.group(1).lower(), NAME_MASK), s)
        if word is not None:
            s = word.sub(NAME_MASK, s)
        s = activity_log._ORDER_ID_RE.sub(lambda m: _mask_order_id(m.group(0)), s)
        if "order" in low:
            s = activity_log._LABELLED_ID_RE.sub(lambda m: m.group(1) + _mask_order_id(m.group(2))
                                                 if re.search(r"\d", m.group(2)) else m.group(0), s)
            s = _ORDER_QUERY_RE.sub(lambda m: m.group(1) + _mask_order_id(m.group(2)), s)
        if "end" in low or "last" in low:
            s = _LAST4_WORD_RE.sub(lambda m: m.group(1) + m.group(2) + LAST4_MASK, s)
            s = _LAST4_QUERY_RE.sub(lambda m: m.group(1) + LAST4_MASK, s)
        if "**" in low or "xx" in low or "••" in low:
            s = _LAST4_STARS_RE.sub(lambda m: m.group(1) + LAST4_MASK, s)
        if any(b in low for b in _CARD_BRANDS):
            s = _LAST4_BRAND_RE.sub(lambda m: m.group(1) + m.group(2) + LAST4_MASK, s)
        return s
    except Exception:  # noqa: BLE001 - a redaction bug must never let the raw text through
        return "[redaction failed; line dropped]"


def bundle_redact_obj(obj: Any, compiled=None, _depth: int = 0) -> Any:
    """bundle_redact over a JSON-like value, plus: order-id keys -> prefix + last 4, last-4 keys -> XXXX, the label of
    a store-profile setup record (people name their profiles after themselves) -> initials."""
    if compiled is None:
        compiled = _compile_terms(_private_terms())
    if _depth > 12:
        return activity_log.REDACTED
    if isinstance(obj, str):
        return bundle_redact(obj, compiled)
    if isinstance(obj, (list, tuple)):
        return [bundle_redact_obj(v, compiled, _depth + 1) for v in obj]
    if not isinstance(obj, dict):
        return obj
    profile_record = str(obj.get("action") or "").lower().startswith("profile")
    out = {}
    for k, v in obj.items():
        key = "_".join(activity_log._key_words(str(k)))
        if activity_log._is_order_id_key(str(k)) and not isinstance(v, bool) and isinstance(v, (str, int)) \
                and len(str(v).strip()) >= 6 and re.search(r"\d", str(v)):
            out[k] = _mask_order_id(str(v).strip())
        elif key in _LAST4_KEYS and isinstance(v, (str, int)) and not isinstance(v, bool) and str(v).strip():
            out[k] = LAST4_MASK
        elif profile_record and key in ("label", "profile_label", "name") and isinstance(v, str) and v.strip():
            out[k] = activity_log.mask_name(bundle_redact(v, compiled)) if "[" not in v else v
        else:
            out[k] = bundle_redact_obj(v, compiled, _depth + 1)
    return out


def clean_obj(obj: Any) -> Any:
    """Both passes over a JSON-like value (system.json, settings.json, environment.json, MANIFEST.json)."""
    return bundle_redact_obj(activity_log.redact_obj(obj))


# ============================================================================================= second pass
def redact_text(text: str, kind: str) -> Tuple[str, int]:
    """Redact every line again (activity_log, then the bundle pass). jsonl lines are parsed and redacted field by
    field. Returns (text, changed lines)."""
    out: List[str] = []
    changed = 0
    compiled = _compile_terms(_private_terms())
    for line in text.splitlines():
        new = line
        if kind == "jsonl" and line.strip():
            try:
                new = json.dumps(bundle_redact_obj(activity_log.redact_obj(json.loads(line)), compiled),
                                 ensure_ascii=False, default=str)
                if new != line and json.loads(new) == json.loads(line):
                    new = line  # same content, only formatting differed
            except ValueError:
                new = bundle_redact(activity_log.redact(line), compiled)
        else:
            new = bundle_redact(activity_log.redact(line), compiled)
        if new != line:
            changed += 1
        out.append(new)
    return "\n".join(out) + ("\n" if text.endswith("\n") else ""), changed


def _read_tail(path: Path, limit: int) -> Tuple[str, bool]:
    size = path.stat().st_size
    with open(path, "rb") as fh:
        if size > limit:
            fh.seek(size - limit)
            data = fh.read()
            nl = data.find(b"\n")
            data = data[nl + 1:] if 0 <= nl < 4096 else data
            return data.decode("utf-8", errors="replace"), True
        return fh.read().decode("utf-8", errors="replace"), False


def bundles_dir() -> Path:
    return app_paths.data_dir("logs", "bundles")


def build_bundle(days: int = DEFAULT_DAYS, screenshots: bool = True, out_dir: Optional[Path] = None) -> Dict[str, Any]:
    """Build the zip. Returns {path, name, bytes, files, redacted_lines, skipped}. Raises OSError if it cannot write."""
    day_list = chosen_days(days)
    items, skipped = _plan(day_list, screenshots)
    folder = Path(out_dir) if out_dir else bundles_dir()
    folder.mkdir(parents=True, exist_ok=True)
    name = f"scalefox-logs-{datetime.now().strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex[:4]}.zip"
    path = folder / name
    tmp = folder / (name + ".part")
    manifest: List[Dict[str, Any]] = []
    redacted_lines = 0
    total = 0
    try:
        with zipfile.ZipFile(tmp, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            def put(arc: str, data: bytes, **meta: Any) -> None:
                nonlocal total
                zf.writestr(arc, data)
                total += len(data)
                manifest.append({"file": arc, "bytes": len(data), **meta})

            put("system.json", json.dumps(clean_obj(system_info(day_list)), indent=1, ensure_ascii=False).encode("utf-8"))
            put("settings.json", json.dumps(clean_obj(settings_without_secrets(load_settings())), indent=1,
                                            ensure_ascii=False).encode("utf-8"))
            try:  # 29 Dec 2026 (G9): never fails the bundle
                env = environment_facts()
            except Exception as exc:  # noqa: BLE001
                env = {"error": f"computer facts not collected: {type(exc).__name__}: {exc}"[:300]}
            put("environment.json", json.dumps(clean_obj(env), indent=1, ensure_ascii=False, default=str).encode("utf-8"))
            for it in items:
                try:
                    size = it["path"].stat().st_size
                    if total + min(size, it.get("tail") or TEXT_FILE_MAX) > TOTAL_MAX:
                        skipped.append(f"{it['arc']} (bundle size limit reached)")
                        continue
                    if it["kind"] == "image":
                        put(it["arc"], it["path"].read_bytes())
                        continue
                    text, cut = _read_tail(it["path"], it.get("tail") or TEXT_FILE_MAX)
                    clean, changed = redact_text(text, it["kind"])
                    redacted_lines += changed
                    put(it["arc"], clean.encode("utf-8"), redacted_lines=changed, **({"cut_to_last_bytes": it.get("tail")
                                                                                    or TEXT_FILE_MAX} if cut else {}))
                except OSError as exc:
                    skipped.append(f"{it['arc']} (could not read: {type(exc).__name__})")
            meta = {"created": datetime.now().astimezone().isoformat(timespec="seconds"), "days": day_list,
                    "files": manifest, "skipped": skipped, "redacted_lines_second_pass": redacted_lines,
                    "screenshots_included": screenshots,
                    "note": "Every text file was redacted again while packing (passwords, OTPs, card numbers and "
                            "their last 4 digits, CVV, UPI PIN, tokens and cookies removed; phones, emails, street "
                            "lines, address labels, computer / account names and order numbers masked)."}
            zf.writestr("MANIFEST.json", json.dumps(clean_obj(meta), indent=1, ensure_ascii=False))
        os.replace(tmp, path)
    finally:
        try:
            tmp.unlink()
        except OSError:
            pass
    prune_bundles(folder)
    activity_log.write("logs_bundle", file=name, bytes=path.stat().st_size, days=len(day_list),
                       files=len(manifest), screenshots=screenshots)
    return {"path": str(path), "name": name, "bytes": path.stat().st_size, "files": len(manifest) + 1,
            "redacted_lines": redacted_lines, "skipped": skipped, "days": day_list}


def prune_bundles(folder: Optional[Path] = None, keep: int = KEEP_BUNDLES) -> None:
    try:
        folder = folder or bundles_dir()
        zips = sorted(folder.glob("scalefox-logs-*.zip"), key=lambda f: f.stat().st_mtime, reverse=True)
        for f in zips[keep:]:
            f.unlink()
    except OSError:
        pass


# ============================================================================================= senders
class Sender:
    """Interface: send(zip_path) -> {"ok": bool, "method": str, ...}. describe() -> one line for the dialog."""
    name = "sender"

    def send(self, zip_path: Path) -> Dict[str, Any]:  # pragma: no cover - interface
        raise NotImplementedError

    def describe(self) -> Dict[str, Any]:
        return {"method": self.name, "label": self.name}


def _user_home() -> Path:
    """The person's home folder: only for Chrome's location and the Downloads / Desktop folder the zip is saved to
    (never a data path; the data root stays app_paths.data_root())."""
    return Path(os.path.expanduser("~"))


def downloads_dir() -> Path:
    """Where SaveToDownloadsSender puts the zip: $SCALEFOX_LOGS_SAVE_DIR, else ~/Downloads, else ~/Desktop, else home."""
    override = os.environ.get("SCALEFOX_LOGS_SAVE_DIR", "").strip()
    if override:
        return Path(override).expanduser()
    home = _user_home()
    for sub in ("Downloads", "Desktop"):
        if (home / sub).is_dir():
            return home / sub
    return home


class SaveToDownloadsSender(Sender):
    name = "save"

    def __init__(self, folder: Optional[Path] = None):
        self.folder = Path(folder) if folder else None

    def describe(self) -> Dict[str, Any]:
        folder = self.folder or downloads_dir()
        return {"method": self.name, "label": f"Saved to your {folder.name or 'home'} folder; send the file to the developer",
                "folder": str(folder)}

    def send(self, zip_path: Path) -> Dict[str, Any]:
        folder = self.folder or downloads_dir()
        try:
            folder.mkdir(parents=True, exist_ok=True)
            target = folder / Path(zip_path).name
            if target.exists():
                target = folder / f"{target.stem}-{uuid.uuid4().hex[:4]}{target.suffix}"
            shutil.copy2(zip_path, target)
            return {"ok": True, "method": self.name, "path": str(target), "folder": str(folder),
                    "message": f"Saved {target.name} in {folder}. Send this file to the developer."}
        except OSError as exc:
            return {"ok": False, "method": self.name, "error": f"Could not save the file in {folder}: {exc.strerror or exc}",
                    "path": str(zip_path)}


class UploadSender(Sender):
    """HTTPS multipart POST of the zip (field 'file') to the owner's endpoint; disabled unless an https URL is set."""
    name = "upload"

    def __init__(self, url: str = "", timeout: float = 60.0, token: str = ""):
        self.url = str(url or "").strip()
        self.timeout = timeout
        self.token = str(token or "")

    @property
    def enabled(self) -> bool:
        return self.url.lower().startswith("https://")

    def describe(self) -> Dict[str, Any]:
        host = re.sub(r"^https://([^/?#]+).*$", r"\1", self.url) if self.enabled else ""
        return {"method": self.name, "label": f"Uploaded to the developer ({host})" if host else "Upload not configured",
                "enabled": self.enabled}

    def send(self, zip_path: Path) -> Dict[str, Any]:
        if not self.enabled:
            return {"ok": False, "method": self.name, "error": "No upload destination is configured (settings.json "
                                                               "\"log_destination\" must be an https:// URL)."}
        boundary = "----scalefox" + uuid.uuid4().hex
        data = Path(zip_path).read_bytes()
        body = io.BytesIO()
        body.write(f"--{boundary}\r\nContent-Disposition: form-data; name=\"version\"\r\n\r\n{app_paths.version()}\r\n".encode())
        body.write((f"--{boundary}\r\nContent-Disposition: form-data; name=\"file\"; filename=\"{Path(zip_path).name}\"\r\n"
                    "Content-Type: application/zip\r\n\r\n").encode())
        body.write(data)
        body.write(f"\r\n--{boundary}--\r\n".encode())
        headers = {"Content-Type": f"multipart/form-data; boundary={boundary}", "User-Agent": f"Scalefox/{app_paths.version()}"}
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        req = urllib.request.Request(self.url, data=body.getvalue(), method="POST", headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:  # noqa: S310 - https only (enabled)
                text = resp.read(2000).decode("utf-8", errors="replace")
                return {"ok": 200 <= resp.status < 300, "method": self.name, "status": resp.status,
                        "response": activity_log.redact(text[:300]),
                        "message": "Uploaded to the developer." if 200 <= resp.status < 300 else "Upload failed."}
        except urllib.error.HTTPError as exc:
            return {"ok": False, "method": self.name, "status": exc.code, "error": f"The upload was refused (HTTP {exc.code})."}
        except (urllib.error.URLError, OSError, ValueError) as exc:
            return {"ok": False, "method": self.name, "error": f"Upload failed: {getattr(exc, 'reason', exc)}"}


def get_sender(settings: Optional[Dict[str, Any]] = None) -> Sender:
    """UploadSender when settings.json "log_destination" is an https URL (or {"url": ..., "token": ...}), else save."""
    dest = (settings or {}).get("log_destination")
    url, token = "", ""
    if isinstance(dest, str):
        url = dest
    elif isinstance(dest, dict):
        url, token = str(dest.get("url") or ""), str(dest.get("token") or "")
    upload = UploadSender(url, token=token)
    return upload if upload.enabled else SaveToDownloadsSender()


def send_bundle(days: int = DEFAULT_DAYS, screenshots: bool = True, sender: Optional[Sender] = None) -> Dict[str, Any]:
    """Build + send. When an upload fails, the zip is still saved locally (so it can be sent another way)."""
    built = build_bundle(days, screenshots)
    sender = sender or get_sender(load_settings())
    result = sender.send(Path(built["path"]))
    if not result.get("ok") and not isinstance(sender, SaveToDownloadsSender):
        fallback = SaveToDownloadsSender().send(Path(built["path"]))
        result = {**result, "fallback": fallback}
    activity_log.write("logs_sent", method=result.get("method"), ok=bool(result.get("ok")),
                       fallback_ok=(result.get("fallback") or {}).get("ok"), file=built["name"])
    return {"bundle": {k: v for k, v in built.items() if k != "path"}, "result": result}
