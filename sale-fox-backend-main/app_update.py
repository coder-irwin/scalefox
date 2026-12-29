"""In-app "Update available" + Update button (27 Dec 2026, public app step 12).

The app never updates itself. It asks the INSTALLED updater (<install root>/update.py, copied there by the installer
from <release>/updater/update.py; the launcher sets SCALEFOX_HOME) and starts it in its own process:
- status():   running version (the same value GET /health returns), newest PUBLISHED release (update.check_for_update,
              cached CHECK_CACHE_S so the dashboard never hits GitHub's 60-requests-an-hour limit), whether an update
              is running (update.lock), the last update's result (update_status.json: ok / rolled back + reason) and
              which store runs would block an update right now.
- apply():    refuses while any store is busy (same rule as the updater's own busy check, which still runs), then
              update.spawn_detached_update(): `update.py --apply` in its own session / process group, so stopping
              the launcher and this app half way through cannot kill it. Returns at once.
- progress(): the tail of <data root>/logs/update.log (written by the updater) + its status file.
A developer checkout (no SCALEFOX_HOME / no update.py there) reports "updates come from git" and never updates.
"""
from __future__ import annotations

import importlib.util
import json
import re
import os
import sys
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

import app_paths

CHECK_CACHE_S = 600.0          # GitHub allows 60 unauthenticated requests an hour per IP
LOG_TAIL_LINES = 40
DEV_MESSAGE = "Developer checkout: updates come from git (git pull), not from this button."

_lock = threading.Lock()
_cache: Dict[str, Any] = {"module": None, "key": None, "check": None, "checked": 0.0}
_last_status: Dict[str, Dict[str, Any]] = {}  # last update_status.json that parsed, per path
STATUS_READ_TRIES = 3
STATUS_RETRY_S = 0.05


class UpdateRefused(Exception):
    def __init__(self, message: str, status: int = 409):
        super().__init__(message)
        self.status = status


def install_root() -> Optional[Path]:
    """<install root> when this app runs installed (SCALEFOX_HOME with update.py in it), else None."""
    home = os.environ.get("SCALEFOX_HOME", "").strip()
    if home and (Path(home) / "update.py").is_file():
        return Path(home)
    return None


def load_updater(home: Path):
    """Import <home>/update.py (stdlib only); re-imported when the file changes (a repair copies a new one)."""
    path = home / "update.py"
    st = path.stat()
    key = (str(path), st.st_mtime_ns, st.st_size)
    with _lock:
        if _cache["key"] == key and _cache["module"] is not None:
            return _cache["module"]
    spec = importlib.util.spec_from_file_location("scalefox_installed_updater", str(path))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)  # type: ignore[union-attr]
    with _lock:
        _cache.update(module=module, key=key, check=None, checked=0.0)
    return module


def _layout(module, home: Path):
    return module.Layout(home=home, data=app_paths.data_root())


def _status_path(layout, home: Path) -> Path:
    return Path(getattr(layout, "status_file", None) or home / "update_status.json")


def read_status_file(path: Path) -> Dict[str, Any]:
    """update_status.json read so that it never gets in the updater's way (28 Dec 2026, H12 open item): open, read
    everything, close at once - no lock, no handle kept between polls (on Windows an open handle makes the updater's
    os.replace fail with PermissionError until it is closed; the updater retries for 2 s). A half-written, empty or
    momentarily unreadable file (a non-atomic writer, a sharing violation during the replace) is retried briefly,
    then the last status that parsed is returned instead of an empty one, so the dashboard does not flicker."""
    key = str(path)
    for attempt in range(STATUS_READ_TRIES):
        raw = None
        try:
            with open(path, "rb") as fh:
                raw = fh.read()
        except FileNotFoundError:
            return {}  # no update has run yet (os.replace never leaves the name missing)
        except OSError:
            pass
        if raw:
            try:
                data = json.loads(raw.decode("utf-8"))
            except ValueError:  # UnicodeDecodeError is a ValueError too
                data = None
            if isinstance(data, dict):
                with _lock:
                    _last_status[key] = data
                return data
        if attempt + 1 < STATUS_READ_TRIES:
            time.sleep(STATUS_RETRY_S)
    with _lock:
        return dict(_last_status.get(key) or {})


def busy_reasons() -> List[str]:
    """Store runs that block an update (light_mode.engine_busy: runs, payment waits, bulk jobs, sign-in windows)."""
    try:
        import light_mode
        return [f"{name} is busy" for name in light_mode.busy_stores()]
    except Exception:  # noqa: BLE001 - no engines loaded = nothing running
        return []


def _check(module, layout, refresh: bool) -> Dict[str, Any]:
    now = time.time()
    running_version = app_paths.version()
    with _lock:
        cached, at = _cache["check"], _cache["checked"]
    if (cached is not None and not refresh and now - at < CHECK_CACHE_S
            and cached.get("_app_version") == running_version):  # a new version answering = check again
        return cached
    try:
        result = dict(module.check_for_update(layout=layout))
    except Exception as exc:  # noqa: BLE001 - UpdateError (no network, repo not configured) or anything else
        result = {"error": str(getattr(exc, "reason", "") or exc), "update_available": False, "latest": None}
    result["checked_at"] = result.get("checked_at") or time.strftime("%Y-%m-%d %H:%M:%S")
    result["_app_version"] = running_version
    with _lock:
        _cache.update(check=result, checked=now)
    return result


DETAILS_MAX = 1500


def _details(text: str) -> str:
    """The updater's raw reason for the expandable 'details' (never the headline): home folder shown as '~', cut."""
    text = str(text or "").strip()
    try:
        import activity_log
        text = activity_log.redact(text)
    except Exception:  # noqa: BLE001
        pass
    return text if len(text) <= DETAILS_MAX else text[:DETAILS_MAX] + " ..."


def _short_reason(text: str) -> str:
    """A refusal reason short and plain enough for a headline ('Flipkart is busy'), else ''. Never a traceback, a
    path or a multi-line message."""
    text = str(text or "").strip()
    if not text or "\n" in text or len(text) > 90 or "/" in text or "\\" in text or "Traceback" in text:
        return ""
    return text.rstrip(".")


# a home folder in a text (C:\\Users\\<name>\\, /Users/<name>/, /home/<name>/): such a text is never shown unfolded
_HOME_PATH = re.compile(r"[A-Za-z]:\\(?:Users|Documents and Settings)\\|/(?:Users|home)/")


def summarize(last: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """The last finished update as the dashboard shows it. 28 Dec 2026 (step-15 fix): a SHORT headline only
    ("Updated to v0.1.2", "Update to v0.1.2 failed - your data was kept", "Rolled back to v0.1.1"); the updater's raw
    reason (tracebacks, paths) goes to `details` (shown folded in the panel) and the update log, never the headline."""
    if not isinstance(last, dict) or last.get("state") not in ("ok", "failed", "refused"):
        return None
    result = last.get("result") if isinstance(last.get("result"), dict) else {}
    raw = str(result.get("reason") or last.get("message") or result.get("message") or "")
    to, frm = result.get("to"), result.get("from")
    out = {"state": last["state"], "from": frm, "to": to, "changed": bool(result.get("changed")),
           "rolled_back": bool(result.get("rolled_back")), "action": result.get("action") or "update",
           "finished_at": str(last.get("updated_at") or ""), "details": "", "subline": "", "advice": ""}
    if last["state"] == "ok":
        out["headline"] = f"Updated to {to}" if result.get("changed") and to else "Up to date"
        out["message"] = out["headline"]
        return out
    out["details"] = _details(raw)
    # 29 Dec 2026 (client): the updater's plain words for the person (what happened, what to do) shown unfolded;
    # never a traceback or a path-heavy text (that stays in the folded Details)
    advice = str(result.get("user_message") or "").strip()
    if advice and "Traceback" not in advice and not _HOME_PATH.search(advice):
        out["advice"] = advice[:600]
    if last["state"] == "refused":
        short = _short_reason(result.get("reason") or last.get("message"))
        out["headline"] = f"Update not started: {short}" if short else "Update not started - nothing was changed"
    elif to:
        out["headline"] = f"Update to {to} failed - your data was kept"
    elif out["rolled_back"] and frm:
        out["headline"] = f"Rolled back to {frm}"
    else:
        out["headline"] = "Update failed - your data was kept"
    if out["rolled_back"] and frm and not out["headline"].startswith("Rolled back"):
        out["subline"] = f"Rolled back to {frm}."
    out["message"] = out["headline"]
    out["reason"] = out["details"]  # kept for older dashboards; the same folded text
    return out


def status(refresh: bool = False) -> Dict[str, Any]:
    current = app_paths.version()
    busy = busy_reasons()
    home = install_root()
    if home is None:
        return {"installed": False, "current": current, "latest": None, "update_available": False,
                "update_running": False, "busy": busy, "can_update": False, "message": DEV_MESSAGE,
                "result": None, "last": {}}
    try:
        module = load_updater(home)
        layout = _layout(module, home)
    except Exception as exc:  # noqa: BLE001 - a broken update.py must not break the dashboard
        return {"installed": True, "current": current, "latest": None, "update_available": False,
                "update_running": False, "busy": busy, "can_update": False, "result": None, "last": {},
                "error": f"The updater could not be loaded: {getattr(exc, 'reason', exc)}",
                "message": "The updater could not be loaded; run the installer's repair."}
    check = _check(module, layout, refresh)
    try:
        st = module.Updater(layout=layout).status()
    except Exception:  # noqa: BLE001
        st = {"update_running": False}
    last = read_status_file(_status_path(layout, home))
    running = bool(st.get("update_running"))  # the updater's lock; a 'running' status file without it is stale
    available = bool(check.get("update_available"))
    if running:
        message = f"Updating: {last.get('message') or 'starting'}"
    elif check.get("error"):
        message = f"Could not check for updates: {check['error']}"
    elif available:
        message = f"Update available {check.get('latest')}"
    else:
        message = f"Up to date ({current})"
    return {"installed": True, "current": current, "installed_tag": st.get("current"), "previous": st.get("previous"),
            "latest": check.get("latest"), "update_available": available, "checked_at": check.get("checked_at"),
            "check_error": check.get("error"), "update_running": running, "busy": busy,
            "can_update": available and not running and not busy, "message": message,
            "progress": {k: last.get(k) for k in ("state", "step", "percent", "message", "updated_at")},
            "result": summarize(last), "last": {k: v for k, v in last.items() if k != "result"}}


def updater_python(home: Path) -> str:
    """The launcher's own venv (stdlib only, never pruned by an update), else this app's Python."""
    for rel in ("launcher-venv/Scripts/python.exe", "launcher-venv/bin/python"):
        cand = home / rel
        if cand.is_file():
            return str(cand)
    return sys.executable


def apply() -> Dict[str, Any]:
    """Start the update in its own process and return at once. Raises UpdateRefused (status 409)."""
    home = install_root()
    if home is None:
        raise UpdateRefused(DEV_MESSAGE)
    busy = busy_reasons()
    if busy:
        raise UpdateRefused("Finish or stop the running store work first (" + "; ".join(busy) + "). Nothing was changed.")
    module = load_updater(home)
    layout = _layout(module, home)
    try:
        if module.Updater(layout=layout).status().get("update_running"):
            raise UpdateRefused("An update is already running.")
    except UpdateRefused:
        raise
    except Exception:  # noqa: BLE001 - the updater's own lock still stops a second copy
        pass
    pid = module.spawn_detached_update(python=updater_python(home), layout=layout)
    with _lock:
        _cache.update(check=None, checked=0.0)
    return {"started": True, "pid": pid, "message": "Update started. Scalefox restarts by itself when the new version "
                                                    "is ready (about 1-3 minutes); your data is backed up first."}


def progress(lines: int = LOG_TAIL_LINES) -> Dict[str, Any]:
    """Tail of <data root>/logs/update.log + the updater's status file (if installed)."""
    log = app_paths.data_root() / "logs" / "update.log"
    tail: List[str] = []
    try:
        with open(log, "rb") as fh:
            fh.seek(0, os.SEEK_END)
            size = fh.tell()
            fh.seek(max(0, size - 64 * 1024))
            tail = fh.read().decode("utf-8", errors="replace").splitlines()[-lines:]
    except OSError:
        pass
    last: Dict[str, Any] = {}
    home = install_root()
    if home is not None:
        try:
            module = load_updater(home)
            last = read_status_file(_status_path(_layout(module, home), home))
        except Exception:  # noqa: BLE001
            last = {}
    return {"log": tail, "state": last.get("state"), "step": last.get("step"), "percent": last.get("percent"),
            "message": last.get("message"), "updated_at": last.get("updated_at"), "result": summarize(last),
            "current": app_paths.version()}
