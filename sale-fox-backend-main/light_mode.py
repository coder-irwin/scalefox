"""Light mode (27 Dec 2026, public app step 13): the ONE place that decides how heavy Scalefox may be on a laptop.

Stored in <data root>/settings.json (the installer writes that file; account_setup keeps its other keys):
    "light_mode": true | false          missing = ON for an installed app (SCALEFOX_HOME set by the launcher),
                                        OFF for a developer checkout
    "max_chrome_windows": 4             store Chrome windows open at the same time (1-10); missing = by memory
                                        (default_max_windows: 4 under 12 GB, 6 under 20 GB, 8 under 28 GB, else 10)
    "live_view_interval_s": 2.0         seconds between live-view pictures of a store window (0.5-10)
    "idle_close_minutes": 10            close a store window nobody used for this long (0 = never, max 240)
The three numbers apply only while light mode is on; off = no window cap, a picture every 0.35 s, no idle closing.
    "store_health": true | false        28 Dec 2026: the background store check (a real test search on every store every
                                        STORE_HEALTH_INTERVAL_HOURS, default 6). Missing = OFF for an installed app
                                        (single user: no searches nobody asked for), ON for a developer / owner checkout.
                                        The env STORE_HEALTH_INTERVAL_HOURS=0 still turns it off everywhere.
    "approve_each_order": true | false  27 Dec 2026 (owner): every order (single Buy and bulk, every store, Cash on
                                        Delivery and pay methods alike) stops at the store's final step and waits for
                                        the person's Approve. Missing = ON for an installed app, OFF for a developer /
                                        owner checkout (there COD places directly and pay methods go straight to the
                                        payment page, as before). A request that explicitly sends auto_approve_cod /
                                        auto_approve_pay = true (the order window's box unticked for that run) still
                                        goes on by itself; the bot-error stops (unreadable total, price jump, wrong
                                        quantity / address) apply either way. Read by
                                        unified_automation.validate_checkout_request.

Readers (nothing else decides these values):
- unified_automation.AutomationEngine.launch_browser -> wait_for_window_slot(engine) before a NEW Chrome window opens:
  an idle store window is closed to make room, otherwise the run waits (Stop still works) for a busy one to finish.
- the live-view capture loop -> live_view_interval(engine): fast again while the person works in the window
  (bank / UPI / OTP / sign-in), the light interval otherwise.
- search browser fallbacks that open their OWN Chrome (Reliance: the profile window when it is closed + the throwaway
  "stealth" window; Samsung: the stealth window) -> search_window_slot(): they count against max_chrome_windows too,
  wait (at most SEARCH_WAIT_S) while every slot is in use and then skip their browser step; a search never closes
  anyone's window. Searches through plain web requests open no Chrome and are not limited.
- app.main() -> start_idle_closer(): every minute, and ONLY when no store is busy (no run, no payment wait, no bulk
  job, no sign-in window being watched, no keep-signed-in check), closes store windows idle for idle_close_minutes.
Closing a window never signs anyone out: the profile folder keeps the store login.
Log cleanup (30-day retention) belongs to the activity logs (step 9), not here.
"""
from __future__ import annotations

import contextlib
import json
import logging
import os
import threading
import time
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional

import app_paths

logger = logging.getLogger("light_mode")

LIGHT_DEFAULTS = {"max_chrome_windows": 4, "live_view_interval_s": 2.0, "idle_close_minutes": 10.0}
FULL_LIVE_VIEW_INTERVAL_S = 0.35  # the interval the app always had (17 Dec 2026)
LIMITS = {"max_chrome_windows": (1, 10), "live_view_interval_s": (0.5, 10.0), "idle_close_minutes": (0.0, 240.0)}
WINDOW_WAIT_S = 30 * 60  # a run waits at most this long for a free window slot
SEARCH_WAIT_S = 90.0  # a search's browser step waits at most this long, then is skipped (the search goes on without it)
IDLE_STATUSES = {"idle", "completed", "cancelled", "error", None, ""}
SWEEP_EVERY_S = 60.0

_cache: Dict[str, Any] = {"key": None, "data": {}, "at": 0.0}
_cache_lock = threading.Lock()
_idle_since: Dict[int, tuple] = {}  # id(engine) -> (driver, first time seen idle)
_closer: Dict[str, Any] = {"thread": None, "stop": threading.Event()}
_search: Dict[str, int] = {"active": 0}  # Chrome windows a search opened itself and still uses
_search_lock = threading.Lock()


def settings_path() -> Path:
    """Same file as account_setup.settings_path() (SALEFOX_SETTINGS_FILE, else <data root>/settings.json)."""
    return app_paths.env_path("SALEFOX_SETTINGS_FILE", "settings.json")


def _settings() -> Dict[str, Any]:
    """settings.json, re-read only when it changed (the live-view loop asks every frame)."""
    path = settings_path()
    try:
        st = path.stat()
        key = (str(path), st.st_mtime_ns, st.st_size)
    except OSError:
        return {}
    with _cache_lock:
        if _cache["key"] == key:
            return _cache["data"]
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        data = data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        data = {}
    with _cache_lock:
        _cache.update(key=key, data=data)
    return data


def installed() -> bool:
    """True for the installed app (the launcher sets SCALEFOX_HOME); a developer checkout has no SCALEFOX_HOME."""
    return bool(os.environ.get("SCALEFOX_HOME", "").strip())


def enabled() -> bool:
    value = _settings().get("light_mode")
    return value if isinstance(value, bool) else installed()


def store_health_enabled() -> bool:
    """settings.json "store_health" (bool); missing = off for an installed app, on for a developer checkout."""
    value = _settings().get("store_health")
    return value if isinstance(value, bool) else not installed()


def approve_each_order() -> bool:
    """settings.json "approve_each_order" (bool); missing = on for an installed app, off for a developer checkout."""
    value = _settings().get("approve_each_order")
    return value if isinstance(value, bool) else installed()


def store_health_interval_hours() -> float:
    """STORE_HEALTH_INTERVAL_HOURS (default 6; 0 = off everywhere, whatever settings.json says)."""
    try:
        return max(0.0, float(os.environ.get("STORE_HEALTH_INTERVAL_HOURS", "6")))
    except ValueError:
        return 6.0


def _number(name: str, raw: Any) -> Optional[float]:
    if isinstance(raw, bool):
        return None
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return None
    low, high = LIMITS[name]
    return value if low <= value <= high else None


_ram_cache: Dict[str, float] = {}


def total_ram_gb() -> float:
    """Physical memory of this computer in GB (0.0 when it cannot be read). Read once per process."""
    if "gb" in _ram_cache:
        return _ram_cache["gb"]
    gb = 0.0
    try:
        if os.name == "nt":
            import ctypes

            class _MemoryStatus(ctypes.Structure):
                _fields_ = [("dwLength", ctypes.c_ulong), ("dwMemoryLoad", ctypes.c_ulong),
                            ("ullTotalPhys", ctypes.c_ulonglong), ("ullAvailPhys", ctypes.c_ulonglong),
                            ("ullTotalPageFile", ctypes.c_ulonglong), ("ullAvailPageFile", ctypes.c_ulonglong),
                            ("ullTotalVirtual", ctypes.c_ulonglong), ("ullAvailVirtual", ctypes.c_ulonglong),
                            ("ullAvailExtendedVirtual", ctypes.c_ulonglong)]
            status = _MemoryStatus()
            status.dwLength = ctypes.sizeof(_MemoryStatus)
            if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
                gb = status.ullTotalPhys / 1024 ** 3
        else:
            gb = os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES") / 1024 ** 3
    except (AttributeError, ValueError, OSError):
        gb = 0.0
    _ram_cache["gb"] = float(gb)
    return _ram_cache["gb"]


def default_max_windows(ram_gb: Optional[float] = None) -> int:
    """28 Dec 2026 (client's Windows laptop, 31 GB RAM): the fixed default of 4 store windows closed the Croma sign-in
    window and stopped the Reliance browser search ("all 4 store windows stayed in use") on a laptop with plenty of
    memory. The default now follows the memory (a store window measured ~0.33 GB): under 12 GB 4 (unchanged for weak
    laptops), under 20 GB 6, under 28 GB 8, else 10. Unknown memory = 4. A value saved in settings.json still wins."""
    ram = total_ram_gb() if ram_gb is None else float(ram_gb)
    if ram <= 0 or ram < 12:
        return 4
    if ram < 20:
        return 6
    if ram < 28:
        return 8
    return 10


def _value(name: str) -> float:
    saved = _number(name, _settings().get(name))
    if saved is not None:
        return saved
    return float(default_max_windows()) if name == "max_chrome_windows" else LIGHT_DEFAULTS[name]


def max_windows() -> int:
    """Store Chrome windows allowed at once; 0 = no limit (light mode off)."""
    return int(_value("max_chrome_windows")) if enabled() else 0


def idle_close_minutes() -> float:
    """Minutes after which an idle store window is closed; 0 = never (light mode off or set to 0)."""
    return _value("idle_close_minutes") if enabled() else 0.0


def _interactive(engine) -> bool:
    """The person is (or may be) working in this window: OTP, bank, UPI, final approval or a sign-in window."""
    if engine is None:
        return False
    state = getattr(engine, "state", {}) or {}
    status = str(state.get("status") or "")
    upi = state.get("upi")
    return (status.startswith("awaiting_") or bool(state.get("otp_required")) or bool(state.get("final_pending"))
            or (isinstance(upi, dict) and upi.get("state") in ("waiting", "sending"))
            or bool(getattr(engine, "show_browser", False)))


def live_view_interval(engine=None) -> float:
    """Seconds between two live-view pictures of a store window."""
    if not enabled() or _interactive(engine):
        return FULL_LIVE_VIEW_INTERVAL_S
    return _value("live_view_interval_s")


def config() -> Dict[str, Any]:
    on = enabled()
    return {"light_mode": on, "default_light_mode": installed(), "installed": installed(),
            "saved": isinstance(_settings().get("light_mode"), bool),
            "max_chrome_windows": int(_value("max_chrome_windows")),
            "live_view_interval_s": _value("live_view_interval_s"),
            "idle_close_minutes": _value("idle_close_minutes"),
            "effective": {"max_chrome_windows": max_windows(), "live_view_interval_s": live_view_interval(),
                          "idle_close_minutes": idle_close_minutes()},
            "limits": {k: list(v) for k, v in LIMITS.items()},
            "store_health": store_health_enabled() and store_health_interval_hours() > 0,
            "store_health_saved": isinstance(_settings().get("store_health"), bool),
            "store_health_interval_hours": store_health_interval_hours(),
            "approve_each_order": approve_each_order(),
            "approve_each_order_saved": isinstance(_settings().get("approve_each_order"), bool),
            "default_approve_each_order": installed()}


def save(data: Dict[str, Any]) -> Dict[str, Any]:
    """Validate and store {light_mode?, store_health?, approve_each_order?, max_chrome_windows?, live_view_interval_s?, idle_close_minutes?}. Raises
    ValueError with every problem at once. Other settings.json keys are kept (account_setup writes the file)."""
    if not isinstance(data, dict):
        raise ValueError("Send the light-mode settings as a JSON object.")
    errors, changes = [], {}
    for flag in ("light_mode", "store_health", "approve_each_order"):
        if flag in data:
            if not isinstance(data[flag], bool):
                errors.append(f"{flag} must be true or false.")
            else:
                changes[flag] = data[flag]
    for name, (low, high) in LIMITS.items():
        if name in data:
            value = _number(name, data[name])
            if value is None:
                errors.append(f"{name} must be a number from {low:g} to {high:g}.")
            else:
                changes[name] = int(value) if name == "max_chrome_windows" else value
    if errors:
        raise ValueError(" ".join(errors))
    if changes:
        import account_setup  # one writer for settings.json (same lock and atomic write as the guided setup)
        with account_setup._lock:
            settings = account_setup.read_settings()
            settings.update(changes)
            account_setup._write_settings(settings)
    return config()


# ---------------------------------------------------------------- store windows
def _engines() -> List[Any]:
    from unified_automation import ENGINES
    return list(ENGINES.values())


def engine_busy(engine) -> bool:
    """True while the store is doing anything a closed window would break (a run, a payment wait, a bulk job, a
    sign-in window being watched, a keep-signed-in check). Unknown status = busy."""
    state = getattr(engine, "state", {}) or {}
    if state.get("status") not in IDLE_STATUSES:
        return True
    thread = getattr(engine, "run_thread", None)
    if thread is not None and thread.is_alive():
        return True
    upi = state.get("upi")
    if isinstance(upi, dict) and upi.get("state") in ("waiting", "sending"):
        return True
    bulk = getattr(engine, "bulk", None)
    if isinstance(bulk, dict) and str(bulk.get("status") or "").lower() in ("running", "paused", "starting"):
        return True
    key = getattr(engine, "store_key", "")
    try:
        import account_setup
        if any(str(k).split(":", 1)[0] == key for k in list(account_setup._watchers)):
            return True
    except Exception:  # noqa: BLE001
        pass
    try:
        import keep_signed_in
        if (keep_signed_in.current_check() or {}).get("store") == key:
            return True
    except Exception:  # noqa: BLE001
        pass
    return False


def busy_stores(engines: Optional[Iterable[Any]] = None) -> List[str]:
    return [getattr(e, "brand", "?") for e in (_engines() if engines is None else engines) if engine_busy(e)]


def close_window(engine, why: str) -> bool:
    """Close this store's Chrome window (the profile keeps its sign-in). False when it had none."""
    with engine.lock:
        driver = engine.driver
        if driver is None:
            return False
        engine.driver = None
        engine.driver_account = None
    try:
        driver.quit()
    except Exception as exc:  # noqa: BLE001
        logger.warning("closing the %s window failed: %s", getattr(engine, "brand", "?"), exc)
    try:
        engine.log(f"Light mode: closed the {engine.brand} Chrome window ({why}). The store sign-in is kept.", "INFO")
    except Exception:  # noqa: BLE001
        pass
    return True


def wait_for_window_slot(engine, engines: Optional[Iterable[Any]] = None, timeout_s: float = WINDOW_WAIT_S,
                         poll_s: float = 2.0, sleep=time.sleep, clock=time.time) -> None:
    """Called before `engine` opens a NEW Chrome window. Returns at once when light mode is off or a slot is free; else
    closes an idle store window to make room, or waits (engine.raise_if_cancelled() between checks) for a busy one."""
    cap = max_windows()
    if cap <= 0:
        return
    pool = list(_engines() if engines is None else engines)
    deadline = clock() + timeout_s
    told = False
    while True:
        others = [e for e in pool if e is not engine and getattr(e, "driver", None) is not None]
        searching = search_windows()  # a search's own Chrome counts too (it closes by itself within a minute or two)
        if len(others) + searching < cap:
            return
        idle = [e for e in others if not engine_busy(e)]
        if idle:
            close_window(idle[0], f"light mode keeps at most {cap} store windows open; "
                                  f"{engine.brand} needs one now")
            continue
        if not told:
            engine.log(f"Light mode: {len(others) + searching} store windows are busy (at most {cap} at a time). This "
                       "run waits for one to finish; nothing was ordered yet.", "INFO")
            told = True
        engine.raise_if_cancelled()
        if clock() >= deadline:
            raise RuntimeError(f"Light mode: all {cap} store windows stayed busy for {int(timeout_s // 60)} minutes, so "
                               "no window was opened for this run. Nothing was ordered. Try again when a run has "
                               "finished and a window is free (the owner can raise max_chrome_windows in "
                               "settings.json).")
        sleep(poll_s)


def search_windows() -> int:
    """Chrome windows searches opened themselves and still use (see search_window_slot)."""
    return _search["active"]


@contextlib.contextmanager
def search_window_slot(label: str, log=None, engines: Optional[Iterable[Any]] = None,
                       timeout_s: Optional[float] = None, poll_s: float = 2.0, sleep=time.sleep, clock=time.time):
    """Hold one store-window slot while a search opens and uses its OWN Chrome. Yields True when granted (always with
    light mode off; still counted), False when every slot stayed in use for `timeout_s`: the caller then skips its
    browser step. Unlike a checkout, a search never closes another store's window to make room."""
    deadline = clock() + (SEARCH_WAIT_S if timeout_s is None else timeout_s)
    told = False
    while True:
        cap = max_windows()
        with _search_lock:
            in_use = _search["active"] + (0 if cap <= 0 else sum(
                1 for e in (_engines() if engines is None else engines) if getattr(e, "driver", None) is not None))
            if cap <= 0 or in_use < cap:
                _search["active"] += 1
                break
        if clock() >= deadline:
            if log:
                log(f"Light mode: all {cap} store windows stayed in use, so the {label} did not open a Chrome window "
                    "this time.")
            yield False
            return
        if not told and log:
            log(f"Light mode: {in_use} store windows are in use (at most {cap} at a time); the {label} waits for one.")
            told = True
        sleep(poll_s)
    try:
        yield True
    finally:
        with _search_lock:
            _search["active"] = max(0, _search["active"] - 1)


def store_window_in_use(store_key: str, engines: Optional[Iterable[Any]] = None) -> bool:
    """True when this store's checkout engine has a window (it may have attached to a Chrome a search started)."""
    return any(getattr(e, "store_key", "") == store_key and (getattr(e, "driver", None) is not None or engine_busy(e))
               for e in (_engines() if engines is None else engines))


def sweep_idle_windows(engines: Optional[Iterable[Any]] = None, now: Optional[float] = None) -> List[str]:
    """One idle-closer pass. Never closes anything while ANY store is busy. Returns the stores closed."""
    minutes = idle_close_minutes()
    pool = list(_engines() if engines is None else engines)
    now = time.time() if now is None else now
    if minutes <= 0 or any(engine_busy(e) for e in pool):
        _idle_since.clear()  # the idle clock starts again after the run / payment
        return []
    closed = []
    for engine in pool:
        driver = getattr(engine, "driver", None)
        key = id(engine)
        if driver is None:
            _idle_since.pop(key, None)
            continue
        seen = _idle_since.get(key)
        if seen is None or seen[0] is not driver:
            _idle_since[key] = (driver, now)
            continue
        if now - seen[1] >= minutes * 60:
            if close_window(engine, f"not used for {minutes:g} minutes"):
                closed.append(getattr(engine, "store_key", "?"))
            _idle_since.pop(key, None)
    return closed


def start_idle_closer(every_s: float = SWEEP_EVERY_S) -> threading.Thread:
    """Background idle-closer (one per process). Reads the settings on every pass, so toggling needs no restart."""
    thread = _closer.get("thread")
    if thread is not None and thread.is_alive():
        return thread
    stop = threading.Event()

    def loop():
        while not stop.wait(every_s):
            try:
                sweep_idle_windows()
            except Exception:  # noqa: BLE001 - never let the closer die
                logger.exception("idle window sweep failed")

    thread = threading.Thread(target=loop, name="light-mode-idle-closer", daemon=True)
    _closer.update(thread=thread, stop=stop)
    thread.start()
    return thread


def stop_idle_closer() -> None:
    _closer["stop"].set()
