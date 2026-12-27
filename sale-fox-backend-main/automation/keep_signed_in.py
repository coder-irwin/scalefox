"""Keep store accounts signed in (18 Dec 2026, docs/RESEARCH_STAY_SIGNED_IN_2026-12-18.md options 2 + 3).

Every SALEFOX_KEEPALIVE_HOURS (default 12; 0 = off) each store profile whose sign-in record says "signed in" is opened
hidden through the app's own engine (account_setup.check_signin: chromedriver, so the profile keeps its mock-keychain
cookies), its account page is loaded and the window is closed again. That refreshes the store's session cookies and
keeps the sign-in record current. A profile that was signed in and is now signed out is listed as "newly signed out"
with the time, so Account Setup and the daily report can say "Profile N signed out at HH:MM, sign in again" hours
before an order needs it.

Safety:
  * nothing runs while ANY store is busy (tools/deploy_live.sh BUSY_STATES, a bank/UPI wait, a bulk batch, a checkout
    thread); the run stops at once when one becomes busy;
  * a store whose engine has a window open, and a profile that some Chrome already holds (its DevTools port answers,
    e.g. the Reliance search browser), are skipped: check_signin would otherwise close that window;
  * one profile at a time with a pause between; a profile checked in the last half interval is skipped;
  * the app never types a password / OTP here: a signed-out profile is only reported.

Results: data/keep_signed_in/<YYYY-MM-DD>.json ({"date", "runs": [summary, ...]}); SALEFOX_KEEPALIVE_DIR overrides.
"""
from __future__ import annotations

import json
import logging
import os
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

logger = logging.getLogger("keep-signed-in")

BACKEND = Path(__file__).resolve().parents[1]
STORES = ("flipkart", "amazon", "jiomart", "croma", "reliance")
STORE_NAMES = {"amazon": "Amazon", "flipkart": "Flipkart", "jiomart": "JioMart", "croma": "Croma",
               "reliance": "Reliance Digital"}
# The same list tools/deploy_live.sh treats as busy (a deploy waits for these; the keep-alive never runs during them).
BUSY_STATES = frozenset({"running", "starting", "awaiting_otp", "awaiting_upi_qr", "awaiting_bank", "awaiting_upi",
                         "awaiting_payment", "awaiting_confirmation", "paused", "busy", "unknown"})
DEFAULT_HOURS = 12.0
FIRST_DELAY_S = 30 * 60  # the first run waits 30 min after the app starts (a restart is often followed by an order)
MIN_AFTER_START_S = 5 * 60  # 18 Dec 2026: a pass that fell due during a restart runs 5 min after the app is back
RETRY_BUSY_S = 10 * 60   # a run skipped / stopped because a store was busy is tried again 10 min later


def _env_float(name: str, default: float) -> float:
    raw = str(os.environ.get(name, "")).strip().lower()
    if raw in ("off", "no", "false", "none"):
        return 0.0
    if not raw:
        return default
    try:
        return max(0.0, float(raw))
    except ValueError:
        return default


def interval_hours() -> float:
    """SALEFOX_KEEPALIVE_HOURS (default 12). 0 / off = the keep-alive is switched off."""
    return _env_float("SALEFOX_KEEPALIVE_HOURS", DEFAULT_HOURS)


def pause_s() -> float:
    return _env_float("SALEFOX_KEEPALIVE_PAUSE_S", 20.0)


def results_dir() -> Path:
    import app_paths
    return app_paths.env_path("SALEFOX_KEEPALIVE_DIR", "run", "keep_signed_in")


# ---------------------------------------------------------------- the app's real state (replaced by mocks in tests)
def _ua():
    import unified_automation  # the module object the app's routes use (automation/ is on sys.path)
    return unified_automation


def engine_busy(store: str) -> Tuple[bool, str]:
    """(busy, why) for one store, read the way tools/deploy_live.sh reads /api/automation/<store>/status."""
    engine = _ua().get_engine(store)
    with engine.lock:
        status = engine.state.get("status") or "unknown"
        upi = engine.state.get("upi") or {}
        batch = getattr(engine, "bulk", None) or {}
    if status in BUSY_STATES:
        return True, f"{STORE_NAMES.get(store, store)} is {status}"
    if isinstance(upi, dict) and upi.get("state") in ("waiting", "sending"):
        return True, f"{STORE_NAMES.get(store, store)} is waiting for a bank / UPI payment"
    if isinstance(batch, dict) and (batch.get("status") in ("running", "paused") or batch.get("_fill_active")):
        return True, f"{STORE_NAMES.get(store, store)} bulk {batch.get('id', '')} is {batch.get('status') or 'filling'}"
    thread = getattr(engine, "run_thread", None)
    if thread is not None and callable(getattr(thread, "is_alive", None)) and thread.is_alive():
        return True, f"{STORE_NAMES.get(store, store)} checkout thread is still closing"
    return False, ""


def profile_in_use(store: str, account: int) -> str:
    """Why this profile must not be opened now ('' = free): the store's engine has a window open (check_signin for
    another profile would close it), or some Chrome already holds this profile (its DevTools port answers)."""
    engine = _ua().get_engine(store)
    if getattr(engine, "driver", None) is not None:
        return "a window of this store is open"
    import chrome_session
    import app_paths
    brand_directory = engine.brand.lower().replace(" ", "-")
    # 28 Dec 2026 (step-15 fix): asked of THIS profile folder's lock holder, not of whatever answers on a fixed DevTools
    # port (another install's / the owner's window there made this copy think its own profile was open)
    if chrome_session.profile_owner_pid(app_paths.store_profile(brand_directory, int(account))):
        return "this profile is already open in another Chrome"
    return ""


def _signed_in_profiles(store: str) -> List[int]:
    import account_setup
    return account_setup.signed_in_profiles(store)


def _configured_profiles(store: str) -> List[int]:
    import account_setup
    return account_setup.configured_profiles(store)


def _was_signed_in(store: str, account: int) -> bool:
    try:
        import account_setup
        return bool((account_setup.signin_state(store, int(account)) or {}).get("signed_in"))
    except Exception:  # noqa: BLE001
        return False


def _last_checked(store: str, account: int) -> Optional[datetime]:
    import account_setup
    raw = (account_setup.signin_state(store, int(account)) or {}).get("checked_at")
    try:
        return datetime.strptime(str(raw), "%Y-%m-%d %H:%M:%S") if raw else None
    except ValueError:
        return None


def _check_signin(store: str, account: int) -> Dict[str, Any]:
    import account_setup
    return account_setup.check_signin(store, int(account))


@dataclass
class Deps:
    """Everything run_once touches outside this module; tests pass fakes."""
    # lambdas: the module functions are looked up at call time (patchable)
    stores: Sequence[str] = STORES
    profiles: Callable[[str], List[int]] = lambda store: _signed_in_profiles(store)
    busy: Callable[[str], Tuple[bool, str]] = lambda store: engine_busy(store)
    in_use: Callable[[str, int], str] = lambda store, account: profile_in_use(store, account)
    check: Callable[[str, int], Dict[str, Any]] = lambda store, account: _check_signin(store, account)
    last_checked: Callable[[str, int], Optional[datetime]] = lambda store, account: _last_checked(store, account)
    # the background pass lists only profiles recorded signed in; manual_deps reads each profile's own record
    was_signed_in: Callable[[str, int], bool] = lambda store, account: True
    sleep: Callable[[float], None] = lambda seconds: time.sleep(seconds)
    now: Callable[[], datetime] = lambda: datetime.now()
    pause_s: float = field(default_factory=pause_s)
    fresh_s: float = 0.0  # a profile checked less than this long ago is skipped (the scheduler uses half its interval)


def manual_deps() -> Deps:
    """28 Dec 2026 (H15 issue F): "Check all sign-ins now" checks EVERY configured profile (a fresh install / copied
    profiles have no sign-in record yet, and the person pressing it wants them all checked). Same one-at-a-time and
    window rules as the background pass, which still opens only profiles recorded signed in."""
    return Deps(profiles=lambda store: _configured_profiles(store),
                was_signed_in=lambda store, account: _was_signed_in(store, account))


def _first_busy(deps: Deps) -> str:
    """Why some store is busy ('' when all are idle). A store whose state cannot be read counts as busy."""
    for store in deps.stores:
        try:
            busy, why = deps.busy(store)
        except Exception as exc:  # noqa: BLE001
            return f"{STORE_NAMES.get(store, store)} state unknown ({exc})"
        if busy:
            return why or f"{STORE_NAMES.get(store, store)} is busy"
    return ""


# ---------------------------------------------------------------- one pass
_run_lock = threading.Lock()
_current: Dict[str, Any] = {}


def current_check() -> Dict[str, Any]:
    """The profile being checked right now ({} when none): {store, account, since}. An order start on that store can
    wait for it (check_signin closes its window when done, which would end an order that re-used that window)."""
    return dict(_current)


def run_once(deps: Optional[Deps] = None) -> Dict[str, Any]:
    """Check every profile deps.profiles lists (default: recorded signed in; manual_deps: every configured profile)
    of every store once (see the module text). Returns the run summary:
    {status: done | skipped_busy | stopped_busy | already_running, reason, started_at, finished_at, checked: [...],
     skipped: [...], newly_signed_out: [{store, account, at, message}], not_signed_in: [...], file}. Never raises."""
    deps = deps or Deps()
    started = deps.now()
    summary: Dict[str, Any] = {"started_at": started.strftime("%Y-%m-%d %H:%M:%S"), "finished_at": None,
                               "status": "done", "reason": "", "checked": [], "skipped": [], "newly_signed_out": [],
                               "not_signed_in": []}
    if not _run_lock.acquire(blocking=False):
        summary.update(status="already_running", finished_at=summary["started_at"])
        return summary
    try:
        why = _first_busy(deps)
        if why:
            summary.update(status="skipped_busy", reason=why)
            return _finish(summary, deps)
        opened = False
        for store in deps.stores:
            if summary["status"] != "done":
                break
            try:
                profiles = list(deps.profiles(store))
            except Exception as exc:  # noqa: BLE001
                summary["skipped"].append({"store": store, "account": None, "reason": f"profiles not readable: {exc}"})
                continue
            for account in profiles:
                if opened:
                    deps.sleep(deps.pause_s)
                why = _first_busy(deps)
                if why:
                    summary.update(status="stopped_busy", reason=why)
                    break
                if deps.fresh_s:
                    last = deps.last_checked(store, account)
                    if last and (deps.now() - last).total_seconds() < deps.fresh_s:
                        summary["skipped"].append({"store": store, "account": account,
                                                   "reason": f"checked at {last:%H:%M}"})
                        continue
                try:
                    in_use = deps.in_use(store, account)
                except Exception as exc:  # noqa: BLE001
                    in_use = f"state unknown ({exc})"
                if in_use:
                    summary["skipped"].append({"store": store, "account": account, "reason": in_use})
                    continue
                at = deps.now()
                opened = True
                try:
                    was = bool(deps.was_signed_in(store, account))
                except Exception:  # noqa: BLE001
                    was = False
                row = {"store": store, "account": account, "was_signed_in": was, "signed_in": None,
                       "at": at.strftime("%H:%M"), "checked_at": at.strftime("%Y-%m-%d %H:%M:%S"), "error": ""}
                _current.update(store=store, account=account, since=row["checked_at"])
                try:
                    row["signed_in"] = bool((deps.check(store, account) or {}).get("signed_in"))
                except Exception as exc:  # noqa: BLE001  (check_signin refuses a busy store with RuntimeError)
                    _current.clear()
                    row["error"] = str(exc)[:200]
                    summary["checked"].append(row)
                    why = _first_busy(deps)
                    if why:
                        summary.update(status="stopped_busy", reason=why)
                        break
                    continue
                _current.clear()
                summary["checked"].append(row)
                if row["signed_in"] is False and not row["was_signed_in"]:
                    # never recorded signed in (fresh install / copied profile): not "signed out at HH:MM"
                    summary["not_signed_in"].append({
                        "store": store, "account": account, "at": row["at"], "checked_at": row["checked_at"],
                        "message": f"{STORE_NAMES.get(store, store)} profile {account} is not signed in; sign it in "
                                   "once in Account Setup"})
                elif row["signed_in"] is False:
                    summary["newly_signed_out"].append({
                        "store": store, "account": account, "at": row["at"], "checked_at": row["checked_at"],
                        "message": f"{STORE_NAMES.get(store, store)} profile {account} signed out at {row['at']}, "
                                   "sign in again"})
        return _finish(summary, deps)
    except Exception as exc:  # noqa: BLE001  (a background check must never take the app down)
        logger.exception("keep-signed-in run failed")
        summary.update(status="error", reason=str(exc)[:200])
        return _finish(summary, deps)
    finally:
        _run_lock.release()


def _finish(summary: Dict[str, Any], deps: Deps) -> Dict[str, Any]:
    summary["finished_at"] = deps.now().strftime("%Y-%m-%d %H:%M:%S")
    summary["still_signed_in"] = sum(1 for r in summary["checked"] if r.get("signed_in"))
    try:
        summary["file"] = str(record(summary))
    except Exception as exc:  # noqa: BLE001
        logger.warning("keep-signed-in results not written: %s", exc)
        summary["file"] = ""
    for item in summary["newly_signed_out"]:
        logger.warning("Keep signed in: %s", item["message"])
    return summary


def record(summary: Dict[str, Any]) -> Path:
    """Append the run to results_dir()/<date of its start>.json (written through a temp file)."""
    day = str(summary.get("started_at") or datetime.now().strftime("%Y-%m-%d"))[:10]
    folder = results_dir()
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{day}.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict) or not isinstance(data.get("runs"), list):
            data = {"date": day, "runs": []}
    except (OSError, ValueError):
        data = {"date": day, "runs": []}
    data["runs"].append({k: v for k, v in summary.items() if k != "file"})
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data, indent=1, ensure_ascii=False), encoding="utf-8")
    import oscompat  # 27 Dec 2026: Windows retries while the file is briefly open elsewhere
    oscompat.replace_file(tmp, path)
    return path


def signed_out_warnings(day: Optional[str] = None,
                        signin_state: Optional[Callable[[str, int], Dict[str, Any]]] = None) -> List[Dict[str, Any]]:
    """The day's 'newly signed out' items (default today) that are still open: a profile signed in again since then
    (its sign-in record says signed in, checked after the warning) is dropped. For Account Setup / the daily report."""
    day = day or datetime.now().strftime("%Y-%m-%d")
    try:
        runs = json.loads((results_dir() / f"{day}.json").read_text(encoding="utf-8")).get("runs") or []
    except (OSError, ValueError, AttributeError):
        return []
    if signin_state is None:
        try:
            import account_setup
            signin_state = account_setup.signin_state
        except Exception:  # noqa: BLE001
            signin_state = None
    latest: Dict[Tuple[str, int], Dict[str, Any]] = {}
    for run in runs:
        for item in run.get("newly_signed_out") or []:
            latest[(item.get("store"), item.get("account"))] = item
    out = []
    for (store, account), item in sorted(latest.items(), key=lambda kv: kv[1].get("checked_at") or ""):
        state = {}
        if signin_state is not None:
            try:
                state = signin_state(store, account) or {}
            except Exception:  # noqa: BLE001
                state = {}
        if state.get("signed_in") and str(state.get("checked_at") or "") > str(item.get("checked_at") or ""):
            continue
        out.append(item)
    return out


def last_run(folder: Optional[Path] = None) -> Optional[Dict[str, Any]]:
    """18 Dec 2026: the newest run recorded in results_dir() (any day), as a short summary, or None:
    {status, reason, started_at, finished_at, checked, still_signed_in, skipped, newly_signed_out: [...]}."""
    folder = folder or results_dir()
    try:
        files = sorted(p for p in folder.glob("????-??-??.json"))
    except OSError:
        return None
    for path in reversed(files):
        try:
            runs = json.loads(path.read_text(encoding="utf-8")).get("runs") or []
        except (OSError, ValueError, AttributeError):
            continue
        if runs:
            run = runs[-1]
            return {"status": run.get("status", ""), "reason": run.get("reason", ""),
                    "started_at": run.get("started_at", ""), "finished_at": run.get("finished_at", ""),
                    "checked": len(run.get("checked") or []), "still_signed_in": run.get("still_signed_in", 0),
                    "errors": sum(1 for r in run.get("checked") or [] if r.get("error")),
                    "skipped": len(run.get("skipped") or []),
                    "newly_signed_out": list(run.get("newly_signed_out") or [])}
    return None


# ---------------------------------------------------------------- manual "check all sign-ins now" (18 Dec 2026)
_manual_lock = threading.Lock()
_manual: Dict[str, Any] = {"thread": None, "started_at": "", "by": "", "result": None}


def manual_status() -> Dict[str, Any]:
    thread = _manual.get("thread")
    return {"running": bool(thread is not None and thread.is_alive()) or _run_lock.locked(),
            "started_at": _manual.get("started_at", ""), "by": _manual.get("by", ""),
            "result": _manual.get("result")}


def start_manual_run(by: str = "", deps_factory: Optional[Callable[[], Deps]] = None) -> Dict[str, Any]:
    """One run_once pass in the background, started by a person (the scheduler is NOT switched on). Refused at once
    when any store is busy or a pass is already running: {started: bool, status, reason, started_at}."""
    with _manual_lock:
        thread = _manual.get("thread")
        if (thread is not None and thread.is_alive()) or _run_lock.locked():
            return {"started": False, "status": "already_running", "reason": "A sign-in check is already running.",
                    "started_at": _manual.get("started_at", "")}
        deps = (deps_factory or manual_deps)()
        why = _first_busy(deps)
        if why:
            return {"started": False, "status": "skipped_busy",
                    "reason": f"{why}; check the sign-ins when every store is idle.", "started_at": ""}
        started = deps.now().strftime("%Y-%m-%d %H:%M:%S")

        def body():
            _manual["result"] = run_once(deps)

        t = threading.Thread(target=body, name="keep-signed-in-manual", daemon=True)
        _manual.update(thread=t, started_at=started, by=str(by or ""), result=None)
        t.start()
        return {"started": True, "status": "started", "reason": "", "started_at": started}


def scheduler_running() -> bool:
    thread = _scheduler.get("thread")
    return bool(thread is not None and thread.is_alive())


# ---------------------------------------------------------------- scheduler
_scheduler: Dict[str, Any] = {"thread": None, "stop": None}


# 18 Dec 2026 19:50: three deploys (19:00, 19:17, 19:48) each restarted the 30-min first wait, so no pass ever ran.
# The next due time is now kept on disk (results_dir()/next_due.txt) and survives restarts.
def _due_path() -> Path:
    return results_dir() / "next_due.txt"


def _save_due(when: datetime) -> None:
    try:
        path = _due_path(); path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(when.isoformat(timespec="seconds"), encoding="utf-8")
    except OSError:
        pass


def _saved_due() -> Optional[datetime]:
    try:
        return datetime.fromisoformat(_due_path().read_text(encoding="utf-8").strip())
    except (OSError, ValueError):
        return None


def initial_delay_s(hours: float, now: Optional[datetime] = None) -> float:
    """Seconds until the first pass after a (re)start: the saved due time, else (last finished pass + hours), else
    FIRST_DELAY_S from now; never sooner than MIN_AFTER_START_S, never later than `hours`. Saves the result."""
    now = now or datetime.now()
    due = _saved_due()
    if due is None:
        last = last_run() or {}
        try:
            due = datetime.fromisoformat(str(last.get("finished_at") or last.get("started_at") or "")) + timedelta(hours=hours)
        except ValueError:
            due = now + timedelta(seconds=FIRST_DELAY_S)
    delay = min(max((due - now).total_seconds(), MIN_AFTER_START_S), hours * 3600)
    _save_due(now + timedelta(seconds=delay))
    return delay


def _loop(stop: threading.Event, hours: float, first_delay_s: float, deps_factory: Callable[[], Deps],
          max_runs: Optional[int] = None) -> int:
    """The scheduler body (returns the number of runs, for tests). Waits first_delay_s, then runs every `hours`;
    a run skipped / stopped because a store was busy is tried again RETRY_BUSY_S later."""
    runs = 0
    if stop.wait(first_delay_s):
        return runs
    while not stop.is_set():
        try:
            summary = run_once(deps_factory())
        except Exception:  # noqa: BLE001
            logger.exception("keep-signed-in run failed")
            summary = {"status": "error"}
        runs += 1
        if max_runs is not None and runs >= max_runs:
            return runs
        wait_s = RETRY_BUSY_S if summary.get("status") in ("skipped_busy", "stopped_busy", "already_running") \
            else hours * 3600
        _save_due(datetime.now() + timedelta(seconds=wait_s))
        if stop.wait(wait_s):
            return runs
    return runs


def start_scheduler(hours: Optional[float] = None, first_delay_s: Optional[float] = None,
                    deps_factory: Optional[Callable[[], Deps]] = None) -> Optional[threading.Thread]:
    """Start the background keep-alive (once per process). hours None = SALEFOX_KEEPALIVE_HOURS (default 12);
    0 = off (returns None). Never raises."""
    try:
        hours = interval_hours() if hours is None else max(0.0, float(hours))
    except (TypeError, ValueError):
        hours = 0.0
    if hours <= 0:
        return None
    current = _scheduler.get("thread")
    if current is not None and current.is_alive():
        return current
    if first_delay_s is None:
        first_delay_s = initial_delay_s(hours)
    fresh_s = hours * 3600 / 2
    factory = deps_factory or (lambda: Deps(fresh_s=fresh_s))
    stop = threading.Event()
    thread = threading.Thread(target=_loop, args=(stop, hours, first_delay_s, factory), name="keep-signed-in",
                              daemon=True)
    _scheduler.update(thread=thread, stop=stop)
    thread.start()
    return thread


def stop_scheduler() -> None:
    stop = _scheduler.get("stop")
    if stop is not None:
        stop.set()
