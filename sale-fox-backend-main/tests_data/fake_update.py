"""Stand-in for <install root>/update.py in tests (test_app_update, test_update_e2e). Same public names the app uses:
Layout, UpdateError, check_for_update, read_status, Updater(...).status(), spawn_detached_update. Never touches
GitHub, launchd or a real install. Behaviour is steered by files in the fake install root:
  latest.txt      newest published tag ('error' = the check fails like an offline GitHub)
  outcome.txt     what the simulated update does: 'ok' (default), 'rollback' or 'traceback' (self-test failure)
  calls.jsonl     every call, appended (the tests read it)
spawn_detached_update simulates the detached updater in a thread: holds RUNNING, writes data/logs/update.log lines and
update_status.json like the real one, then the result."""
import json
import threading
import time
from pathlib import Path


class UpdateError(Exception):
    def __init__(self, step, reason):
        super().__init__(f"{step}: {reason}")
        self.step, self.reason = step, reason


class Layout:
    def __init__(self, home=None, data=None, port=None, windows=None):
        self.home, self.data = Path(home), Path(data)
        self.status_file = self.home / "update_status.json"
        self.logs = self.data / "logs"


def _call(layout, what, **kw):
    with open(layout.home / "calls.jsonl", "a", encoding="utf-8") as fh:
        fh.write(json.dumps({"call": what, **kw}) + "\n")


def _read(path, default=""):
    try:
        return path.read_text(encoding="utf-8").strip()
    except OSError:
        return default


def check_for_update(layout=None, **kw):
    _call(layout, "check")
    latest = _read(layout.home / "latest.txt", "v1.3.0")
    if latest == "error":
        raise UpdateError("check", "could not reach GitHub (offline)")
    current = _read(layout.home / "VERSION", "v1.2.0")
    return {"current": current, "latest": latest, "update_available": latest != current,
            "source": "github:test/scalefox", "checked_at": time.strftime("%Y-%m-%d %H:%M:%S")}


def read_status(layout=None):
    try:
        return json.loads(layout.status_file.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


class Updater:
    def __init__(self, layout=None, **kw):
        self.layout = layout

    def status(self):
        return {"current": _read(self.layout.home / "VERSION", "v1.2.0"), "previous": None,
                "update_running": (self.layout.home / "RUNNING").exists(), "last": read_status(self.layout)}


def _simulate(layout, delay):
    home, log = layout.home, layout.logs / "update.log"
    log.parent.mkdir(parents=True, exist_ok=True)
    target = _read(home / "latest.txt", "v1.3.0")
    current = _read(home / "VERSION", "v1.2.0")
    steps = [("busy", 10, "checking that no order or bulk run is in progress"),
             ("backup", 25, "backing up the data folder"), ("fetch", 45, f"downloading {target}"),
             ("install", 65, "installing packages"), ("selftest", 80, "self-test on a spare port"),
             ("switch", 90, f"switching to {target}"), ("health", 95, "waiting for /health on the live port")]
    for step, pct, msg in steps:
        with open(log, "a", encoding="utf-8") as fh:
            fh.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} INFO [{step}] {msg}\n")
        (home / "update_status.json").write_text(json.dumps({"state": "running", "step": step, "percent": pct,
                                                             "message": msg, "updated_at": time.strftime("%Y-%m-%d %H:%M:%S")}))
        time.sleep(delay)
    if _read(home / "outcome.txt", "ok") == "traceback":  # 28 Dec 2026: a self-test failure with a raw traceback
        reason = ("import app failed (exit 1): Traceback (most recent call last):\n  File \"<string>\", line 1, in <module>\n"
                  f"  File \"{home}/releases/{target}/sale-fox-backend-main/app.py\", line 3, in <module>\n"
                  "    raise RuntimeError(\"deliberately broken build: app.py fails at import\")\n"
                  "RuntimeError: deliberately broken build: app.py fails at import; the running version was not touched")
        result = {"ok": False, "action": "update", "changed": False, "refused": False, "rolled_back": False,
                  "from": current, "to": target, "step": "selftest", "reason": reason,
                  "message": f"Update failed at selftest: {reason}."}
        state = "failed"
    elif _read(home / "outcome.txt", "ok") == "rollback":
        result = {"ok": False, "action": "update", "changed": False, "refused": False, "rolled_back": True,
                  "from": current, "to": target, "step": "health", "reason": f"{target} did not answer /health within 90 s",
                  "message": f"Update to {target} failed at health: {target} did not answer /health within 90 s. "
                             f"Rolled back to {current}."}
        state = "failed"
    else:
        (home / "VERSION").write_text(target + "\n")
        result = {"ok": True, "action": "update", "changed": True, "refused": False, "rolled_back": False,
                  "from": current, "to": target, "message": f"Updated {current} -> {target}. Your data was backed up."}
        state = "ok"
    with open(log, "a", encoding="utf-8") as fh:
        fh.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {'INFO' if state == 'ok' else 'ERROR'} RESULT {state}: "
                 f"{result['message']}\n")
    (home / "update_status.json").write_text(json.dumps({"state": state, "percent": 100 if state == "ok" else 95,
                                                         "message": result["message"], "result": result,
                                                         "updated_at": time.strftime("%Y-%m-%d %H:%M:%S")}))
    (home / "RUNNING").unlink()


def spawn_detached_update(args=None, python=None, layout=None):
    _call(layout, "spawn", python=python, args=args)
    (layout.home / "RUNNING").write_text("1")
    delay = float(_read(layout.home / "delay.txt", "0") or 0)
    threading.Thread(target=_simulate, args=(layout, delay), daemon=True).start()
    return 4242
