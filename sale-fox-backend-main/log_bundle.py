"""'Send logs to developer' (27 Dec 2026, public app step 10).

build_bundle(days) packs one zip in <data root>/logs/bundles/ with:
  system.json      app version (the same value GET /health answers), OS, Python, Chrome version (if found), days
  settings.json    <data root>/settings.json without any secret key
  activity/        logs/activity/YYYY-MM-DD.jsonl of the chosen days (step 9)
  journal/         logs/journal/<day>/*.jsonl run flight records of those days
  logs/            update.log (+ rotated), update-run.log, launcher.log (+ rotated), app.log tail, launchd out/err tail,
                   installer.log tail (install root)
  screenshots/     failure screenshots from evidence/<day>/ of those days (optional, newest first, size-capped);
                   never one of a payment / card / bank / OTP / UPI step (it can show the card number or CVV the app
                   filled in): only shots whose run-journal FAILURE record says the screen was not a payment step
  MANIFEST.json    every file packed, its size, what was skipped and how many lines the second redaction pass changed
Every text file is redacted AGAIN while it is packed (activity_log.redact / redact_obj), so a line written before a
redaction rule existed, or by another program (launcher, updater), never leaves the machine unredacted. Screenshots
are images and cannot be redacted: the dialog says so and lets the person leave them out.

Senders (pluggable): `Sender.send(zip_path) -> dict`. SaveToDownloadsSender (default) copies the zip to the person's
Downloads (else Desktop) folder; UploadSender POSTs it (HTTPS multipart) to settings.json "log_destination" and is
used only when that is an https:// URL - the owner decides the destination later.
Standard library only.
"""
from __future__ import annotations

import io
import json
import os
import platform
import plistlib
import re
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request
import uuid
import zipfile
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import activity_log
import app_paths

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
    for base in ("app.log", "launchd.out.log", "launchd.err.log"):
        f = logs / base
        if f.is_file():
            items.append({"arc": f"logs/{f.name}", "path": f, "kind": "text", "tail": APP_LOG_TAIL, "group": "app"})
    home = os.environ.get("SCALEFOX_HOME", "").strip()
    if home and (Path(home) / "installer.log").is_file():
        items.append({"arc": "logs/installer.log", "path": Path(home) / "installer.log", "kind": "text",
                      "tail": APP_LOG_TAIL, "group": "installer"})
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
    "installer": "Installer log (last part)",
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
            "always": ["App version, OS, Python and Chrome version", "Settings (secrets removed)"],
            "destination": sender.describe(), "screenshots": screenshots,
            "removed": ["passwords", "OTPs", "full card numbers (last 4 kept)", "CVV", "UPI / ATM PIN",
                        "tokens, cookies, Authorization headers"],
            "masked": ["phone numbers (98******11)", "emails (ab***@domain)",
                       "street lines and address names (PIN code kept for delivery checks)",
                       "receiver names (initials only)", "your home folder (shown as ~)"]}


# ============================================================================================= second pass
def redact_text(text: str, kind: str) -> Tuple[str, int]:
    """Redact every line again. jsonl lines are parsed and redacted field by field. Returns (text, changed lines)."""
    out: List[str] = []
    changed = 0
    for line in text.splitlines():
        new = line
        if kind == "jsonl" and line.strip():
            try:
                new = json.dumps(activity_log.redact_obj(json.loads(line)), ensure_ascii=False, default=str)
                if new != line and json.loads(new) == json.loads(line):
                    new = line  # same content, only formatting differed
            except ValueError:
                new = activity_log.redact(line)
        else:
            new = activity_log.redact(line)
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

            put("system.json", json.dumps(system_info(day_list), indent=1, ensure_ascii=False).encode("utf-8"))
            put("settings.json", json.dumps(settings_without_secrets(load_settings()), indent=1,
                                            ensure_ascii=False).encode("utf-8"))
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
                    "note": "Every text file was redacted again while packing (passwords, OTPs, card numbers, CVV, "
                            "UPI PIN, tokens and cookies removed; phones, emails and street lines masked)."}
            zf.writestr("MANIFEST.json", json.dumps(activity_log.redact_obj(meta), indent=1, ensure_ascii=False))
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
