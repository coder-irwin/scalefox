"""Opt-in nightly REHEARSALS (18 Dec 2026).

A rehearsal runs one store's checkout to its final payment step on one signed-in profile and stops there. It goes
through the same function as POST /api/automation/<store>/bulk/start with rehearsal=true: the bulk runner cancels the
run as soon as the final step appears (bulk_runner._watch_approval) and review_guard never auto-approves a rehearsal.
Nothing is ordered.

- PLAN: per store, method 'cards', 1 unit, the cheapest in-stock exact match for QUERY from the app's own saved search
  results (data/<store>/<store>_q_<hash>.json), on the first signed-in profile.
- run_rehearsal(store): one store; refuses unless the payload says rehearsal=True with no auto approval.
- run_all(): the stores one at a time; a busy store is skipped. Results go to data/rehearsals/<date>.json
  (SALEFOX_REHEARSALS_DIR overrides the folder).
- start_scheduler(): OFF by default. Starts only when SALEFOX_REHEARSALS_AT=HH:MM is set. If any store is busy at that
  minute the whole night is skipped and the reason recorded.
"""
from __future__ import annotations

import hashlib
import inspect
import json
import os
import re
import threading
import time
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple
from urllib.parse import urlparse

BACKEND_DIR = Path(__file__).resolve().parents[1]
try:
    import app_paths  # backend folder
except ImportError:  # automation/ imported on its own
    import sys as _sys
    _sys.path.insert(0, str(BACKEND_DIR))
    import app_paths
import oscompat  # noqa: E402  (backend folder, on the path from here on)
DATA_DIR = app_paths.catalog_dir()  # the app's saved search results (same folder as app.DATA_DIR)
AUTOMATION_DIR = Path(__file__).resolve().parent

QUERY = "usb type c cable"
STORES = ("flipkart", "amazon", "jiomart", "croma", "reliance")
PLAN: Dict[str, Dict[str, Any]] = {
    store: {"method": "cards", "query": QUERY, "units": 1, "card_index": 0} for store in STORES
}
STORE_DOMAINS = {"flipkart": "flipkart.com", "amazon": "amazon.in", "jiomart": "jiomart.com",
                 "croma": "croma.com", "reliance": "reliancedigital.in"}

FINISHED = {"rehearsed", "failed", "stopped", "requires_review", "completed"}
ACTIVE_RUN_STATUSES = {"starting", "running", "awaiting_otp", "awaiting_upi_qr", "awaiting_bank", "awaiting_confirmation"}
POLL_SECONDS = 2.0


def _timeout_default() -> float:
    try:
        return max(1.0, float(os.environ.get("SALEFOX_REHEARSAL_TIMEOUT_MIN", "15"))) * 60
    except ValueError:
        return 15 * 60.0


# Lines that must still be in the code for rehearsal=True to mean "stop at the final step". If any disappears, the
# rehearsal is refused instead of trusting a flag that may now be ignored.
START_MARKS = ('batch["rehearsal"] = data.get("rehearsal") is True',)
RUNNER_MARKS = {
    "bulk_runner.py": ('rehearse = {} if batch.get("rehearsal") else None',
                       '"rehearsal": bool(batch.get("rehearsal"))',
                       "engine.cancel_event.set()"),
    "review_guard.py": ("if auto and not rehearsal:",),
}

_RUN_LOCK = threading.Lock()   # one rehearsal pass at a time (scheduler or admin button)
_FILE_LOCK = threading.Lock()
_scheduler_started = False


class RehearsalRefused(RuntimeError):
    """The rehearsal would not be safe (not marked as a rehearsal, auto approval on, guard code missing)."""


# ---------------------------------------------------------------- product + profile
def _norm(query: Any) -> str:
    return " ".join(str(query or "").lower().split())


def _query_file(store: str, query: str) -> Path:
    """Same file name as app._query_file (results saved per query)."""
    key = hashlib.sha1(_norm(query).encode("utf-8")).hexdigest()[:12]
    return DATA_DIR / store / f"{store}_q_{key}.json"


def saved_products(store: str, query: str) -> Tuple[List[Dict[str, Any]], Optional[Path]]:
    """The app's saved search results for `query`: the per-query file, else the latest-search file filtered to rows
    found for this same query."""
    qf = _query_file(store, query)
    for path in (qf, DATA_DIR / store / f"{store}_products.json"):
        if not path.is_file():
            continue
        try:
            rows = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(rows, list):
            continue
        if path != qf:
            rows = [r for r in rows if isinstance(r, dict) and _norm(r.get("_match_query")) == _norm(query)]
        if rows:
            return rows, path
    return [], None


def _price(row: Dict[str, Any]) -> Optional[float]:
    for value in (row.get("price_num"), row.get("price")):
        if isinstance(value, bool) or value in (None, ""):
            continue
        try:
            number = float(value) if isinstance(value, (int, float)) else float(re.sub(r"[^\d.]", "", str(value)) or 0)
        except ValueError:
            continue
        if number > 0:
            return number
    return None


def _on_store(store: str, url: str) -> bool:
    parsed = urlparse(url or "")
    host = (parsed.hostname or "").lower()
    domain = STORE_DOMAINS.get(store, "")
    return parsed.scheme in ("http", "https") and bool(domain) and (host == domain or host.endswith("." + domain))


def pick_product(store: str, query: str = QUERY) -> Optional[Dict[str, Any]]:
    """Cheapest in-stock exact match (in_stock True, _match 'exact', a price, a URL on the store)."""
    rows, path = saved_products(store, query)
    good = []
    for row in rows:
        if not isinstance(row, dict) or row.get("_match") != "exact" or row.get("in_stock") is not True:
            continue
        price, url, title = _price(row), str(row.get("url") or ""), str(row.get("title") or "").strip()
        if price and title and _on_store(store, url):
            good.append((price, title, url))
    if not good or path is None:
        return None
    price, title, url = min(good, key=lambda g: g[0])
    try:
        saved_at = datetime.fromtimestamp(path.stat().st_mtime).isoformat(timespec="seconds")
    except OSError:
        saved_at = ""
    return {"product_name": title[:250], "product_url": url, "expected_price": price,
            "source": path.name, "saved_at": saved_at}


def first_ready_profile(store: str) -> Optional[int]:
    """Lowest-numbered profile whose last sign-in check says signed in."""
    import account_setup
    from accounts import load_accounts
    for entry in sorted(load_accounts().get(store, []), key=lambda e: e["account"]):
        if account_setup.signin_state(store, entry["account"]).get("signed_in") is True:
            return int(entry["account"])
    return None


# ---------------------------------------------------------------- payload + guards
def build_payload(store: str, product: Dict[str, Any], account: int) -> Dict[str, Any]:
    plan = PLAN[store]
    units = int(plan["units"])
    return {
        "product_name": product["product_name"], "product_url": product["product_url"],
        "expected_price": product.get("expected_price"),
        "payment_method": plan["method"], "card_index": int(plan.get("card_index", 0)),
        "total_units": units, "units_per_order": units, "accounts": [int(account)],
        "confirm_bulk": True, "confirm_total_units": str(units), "pause_seconds": 0,
        "fill_mode": False,
        "rehearsal": True,
        "auto_approve_pay": False,
        "auto_approve_cod": False,
    }


def check_payload(payload: Dict[str, Any]) -> None:
    """Raise RehearsalRefused unless this payload can only rehearse."""
    problems = []
    if payload.get("rehearsal") is not True:
        problems.append("rehearsal is not True")
    if payload.get("auto_approve_pay") is not False:
        problems.append("auto_approve_pay is not False")
    if payload.get("auto_approve_cod") is not False:
        problems.append("auto_approve_cod is not False")
    if payload.get("fill_mode") is True:
        problems.append("fill mode is not used for rehearsals")
    if payload.get("auto_approve_max_total") not in (None, "", 0, "0"):
        problems.append("an auto-approve price cap is set")
    if payload.get("card_form_check"):
        problems.append("card_form_check is set")
    if payload.get("total_units") != 1 or payload.get("units_per_order") != 1 or len(payload.get("accounts") or []) != 1:
        problems.append("a rehearsal is 1 unit on 1 profile")
    if problems:
        raise RehearsalRefused("Rehearsal refused: " + "; ".join(problems) + ". Nothing was started.")


def honours_rehearsal(view: Callable) -> bool:
    """The bulk/start function still turns rehearsal=true into a rehearsal batch (source check)."""
    try:
        source = inspect.getsource(view)
    except (OSError, TypeError):
        return False
    return all(mark in source for mark in START_MARKS)


def runner_honours_rehearsal(folder: Optional[Path] = None) -> bool:
    """The bulk runner still stops a rehearsal at the final step and review_guard never auto-approves one."""
    folder = folder or AUTOMATION_DIR
    for name, marks in RUNNER_MARKS.items():
        try:
            text = (folder / name).read_text(encoding="utf-8")
        except OSError:
            return False
        if not all(mark in text for mark in marks):
            return False
    return True


def app_start_fn(app) -> Callable[[str, Dict[str, Any]], Tuple[int, Dict[str, Any]]]:
    """start(store, payload) -> (http_code, body): calls the bulk/start view function itself (no HTTP), inside a
    request context with no dashboard user (the admin)."""
    def start(store: str, payload: Dict[str, Any]) -> Tuple[int, Dict[str, Any]]:
        view = app.view_functions.get(f"automation_{store}.bulk_start")
        if view is None:
            raise RehearsalRefused(f"No bulk start function is registered for {store}. Nothing was started.")
        if not honours_rehearsal(view) or not runner_honours_rehearsal():
            raise RehearsalRefused("The bulk start / runner code no longer shows that it honours rehearsal=true; "
                                   "refusing so nothing can be ordered. Nothing was started.")
        check_payload(payload)
        with app.test_request_context(f"/api/automation/{store}/bulk/start", method="POST", json=payload):
            rv = view()
        response, code = rv if isinstance(rv, tuple) else (rv, getattr(rv, "status_code", 200))
        body = response.get_json(silent=True) if hasattr(response, "get_json") else response
        return int(code), body if isinstance(body, dict) else {}
    return start


# ---------------------------------------------------------------- engine
def _ua():
    import unified_automation  # the same module object the app's routes use (automation/ is on sys.path)
    return unified_automation


def engine_busy(store: str) -> Tuple[bool, str]:
    engine = _ua().get_engine(store)
    with engine.lock:
        status = engine.state.get("status")
        batch = getattr(engine, "bulk", None) or {}
    if batch.get("status") in ("running", "paused") or batch.get("_fill_active"):
        return True, f"bulk {batch.get('id', '')} is {batch.get('status')}"
    if status in getattr(_ua(), "ACTIVE_RUN_STATUSES", ACTIVE_RUN_STATUSES):
        return True, f"a checkout is {status}"
    thread = getattr(engine, "run_thread", None)
    if thread is not None and callable(getattr(thread, "is_alive", None)) and thread.is_alive():
        return True, "a checkout thread is still closing"
    return False, ""


def current_batch(store: str) -> Dict[str, Any]:
    batch = getattr(_ua().get_engine(store), "bulk", None) or {}
    view = {k: v for k, v in batch.items() if not str(k).startswith("_")}
    view["results"] = list(batch.get("results") or [])
    return view


def stop_batch(store: str, batch_id: str) -> None:
    engine = _ua().get_engine(store)
    batch = getattr(engine, "bulk", None)
    if batch and batch.get("id") == batch_id:  # never touch someone else's run
        batch["_stop"].set()
        engine.cancel_event.set()


# ---------------------------------------------------------------- one store
_REACHED = re.compile(r"reached '(?P<label>.*)' \((?P<total>[^()]*)\); stopped there")


def summarise(view: Dict[str, Any]) -> Dict[str, Any]:
    results = view.get("results") or []
    last = results[-1] if results else {}
    detail = str(last.get("detail") or "")
    match = _REACHED.search(detail)
    reached = last.get("state") == "REHEARSED"
    label, total = (match.group("label"), match.group("total")) if match else ("", "")
    where = (f"final step '{label}' ({total}); stopped there, not approved" if reached
             else detail or str(view.get("message") or ""))
    out = {"reached_final": bool(reached), "final_label": label, "total": total, "where_stopped": where[:500]}
    if any(r.get("state") in ("CONFIRMED", "SUBMITTED") for r in results) or view.get("orders_done"):
        out["alert"] = "A REHEARSAL REPORTED A PLACED/SUBMITTED ORDER: check the store's My Orders now."
    return out


def run_rehearsal(store: str, *, app=None, start_fn: Optional[Callable] = None,
                  busy_fn: Callable = engine_busy, product_fn: Callable = pick_product,
                  profile_fn: Callable = first_ready_profile, batch_fn: Callable = current_batch,
                  stop_fn: Callable = stop_batch, timeout: Optional[float] = None, poll: float = POLL_SECONDS,
                  sleep: Callable[[float], None] = time.sleep, clock: Callable[[], float] = time.monotonic) -> Dict[str, Any]:
    """Rehearse one store. Returns {store, status, reached_final, final_label, total, where_stopped, seconds, ...}.
    status: rehearsed / failed / stopped / requires_review / timeout / skipped / not_started / refused / error."""
    began = clock()
    result: Dict[str, Any] = {"store": store, "status": "", "reached_final": False, "final_label": "", "total": "",
                              "where_stopped": "", "seconds": 0.0,
                              "at": datetime.now().isoformat(timespec="seconds"), "batch": "", "account": None,
                              "product": None}

    def done(status: str, where: str = "", **extra) -> Dict[str, Any]:
        result.update(extra)
        result["status"] = status
        if where:
            result["where_stopped"] = where
        result["seconds"] = round(clock() - began, 1)
        return result

    if store not in PLAN:
        return done("refused", f"{store} has no rehearsal plan")
    try:
        busy, why = busy_fn(store)
    except Exception as exc:  # noqa: BLE001
        busy, why = True, f"status unreadable: {exc}"
    if busy:
        return done("skipped", f"store busy: {why}")
    query = PLAN[store]["query"]
    try:
        product = product_fn(store, query)
    except Exception as exc:  # noqa: BLE001
        return done("error", f"product lookup failed: {exc}")
    if not product:
        return done("skipped", f"no in-stock exact match for '{query}' in the saved search results "
                               "(search it on the dashboard first)")
    result["product"] = {k: product.get(k) for k in ("product_name", "product_url", "expected_price", "saved_at")}
    try:
        account = profile_fn(store)
    except Exception as exc:  # noqa: BLE001
        return done("error", f"profile lookup failed: {exc}")
    if not account:
        return done("skipped", "no signed-in profile")
    result["account"] = account
    if start_fn is None:
        if app is None:
            return done("refused", "no start function (the app was not given)")
        start_fn = app_start_fn(app)

    payload = build_payload(store, product, account)
    try:
        check_payload(payload)
        if payload.get("rehearsal") is not True:  # belt and braces, right before the start call
            raise RehearsalRefused("rehearsal is not True")
        code, body = start_fn(store, payload)
    except RehearsalRefused as exc:
        return done("refused", str(exc))
    except Exception as exc:  # noqa: BLE001
        return done("error", f"start failed: {exc}")
    body = body if isinstance(body, dict) else {}
    if code >= 300 or not body.get("id"):
        return done("not_started", str(body.get("error") or f"bulk start answered {code}"))
    batch_id = str(body["id"])
    result["batch"] = batch_id
    if body.get("rehearsal") is not True:
        stop_fn(store, batch_id)
        return done("refused", "the started batch is not marked as a rehearsal; it was stopped at once")

    limit = _timeout_default() if timeout is None else float(timeout)
    deadline = clock() + limit
    view: Dict[str, Any] = body
    while True:
        try:
            view = batch_fn(store) or {}
        except Exception as exc:  # noqa: BLE001
            return done("error", f"batch status unreadable: {exc}")
        if str(view.get("id") or "") != batch_id:
            return done("error", "the store's batch changed while waiting (another run replaced it)")
        if view.get("status") in FINISHED:
            break
        if clock() >= deadline:
            stop_fn(store, batch_id)
            summary = summarise(view)
            summary["where_stopped"] = f"no result after {limit:.0f}s; stopped. {summary['where_stopped']}"
            return done("timeout", **summary)
        sleep(poll)
    summary = summarise(view)
    status = str(view.get("status"))
    if summary.get("alert"):
        status = "ALERT_order_reported"
    return done(status, **summary)


# ---------------------------------------------------------------- results file
def results_dir() -> Path:
    return app_paths.env_path("SALEFOX_REHEARSALS_DIR", "run", "rehearsals")


def read_results(day: Optional[str] = None) -> List[Dict[str, Any]]:
    path = results_dir() / f"{day or datetime.now().strftime('%Y-%m-%d')}.json"
    try:
        rows = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    return rows if isinstance(rows, list) else []


def append_result(record: Dict[str, Any], day: Optional[str] = None) -> Path:
    day = day or datetime.now().strftime("%Y-%m-%d")
    folder = results_dir()
    with _FILE_LOCK:
        folder.mkdir(parents=True, exist_ok=True)
        rows = read_results(day)
        rows.append(record)
        path = folder / f"{day}.json"
        tmp = path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(rows, ensure_ascii=False, indent=1), encoding="utf-8")
        oscompat.replace_file(tmp, path)  # Windows: retried while a reader has it open
    return path


# ---------------------------------------------------------------- all stores
def _note(status: str, why: str, store: str = "all") -> Dict[str, Any]:
    return {"store": store, "status": status, "reached_final": False, "final_label": "", "total": "",
            "where_stopped": why, "seconds": 0.0, "at": datetime.now().isoformat(timespec="seconds")}


def run_all(stores: Optional[List[str]] = None, **deps) -> List[Dict[str, Any]]:
    """Rehearse the stores one at a time (each waits for the previous one to finish); each result is saved as soon
    as it is known. A second pass while one is running is refused and recorded."""
    stores = list(stores or PLAN)
    if not _RUN_LOCK.acquire(blocking=False):
        record = _note("skipped", "another rehearsal pass is running")
        append_result(record)
        return [record]
    try:
        out = []
        for store in stores:
            try:
                record = run_rehearsal(store, **deps)
            except Exception as exc:  # noqa: BLE001 - one store never stops the others
                record = _note("error", f"rehearsal crashed: {exc}", store)
            append_result(record)
            out.append(record)
        return out
    finally:
        _RUN_LOCK.release()


def run_in_background(app=None, stores: Optional[List[str]] = None, **deps) -> bool:
    """For the admin 'rehearse now' button. False if a rehearsal pass is already running."""
    if _RUN_LOCK.locked():
        return False
    threading.Thread(target=run_all, args=(stores,), kwargs={"app": app, **deps},
                     name="rehearse-now", daemon=True).start()
    return True


# ---------------------------------------------------------------- nightly scheduler (opt-in)
def _parse_at(value: Any) -> Optional[Tuple[int, int]]:
    m = re.fullmatch(r"([01]?\d|2[0-3]):([0-5]\d)", str(value or "").strip())
    return (int(m.group(1)), int(m.group(2))) if m else None


def scheduled_tick(stores: Optional[List[str]] = None, *, busy_fn: Callable = engine_busy,
                   run_all_fn: Optional[Callable] = None, **deps) -> List[Dict[str, Any]]:
    """The nightly moment: if ANY store is busy (or a rehearsal pass is running) nothing runs tonight; the reason is
    recorded. Otherwise run_all."""
    stores = list(stores or PLAN)
    busy = []
    if _RUN_LOCK.locked():
        busy.append("a rehearsal pass is already running")
    for store in stores:
        try:
            is_busy, why = busy_fn(store)
        except Exception as exc:  # noqa: BLE001
            is_busy, why = True, f"status unreadable: {exc}"
        if is_busy:
            busy.append(f"{store}: {why}")
    if busy:
        record = _note("skipped", "night skipped, store busy at the scheduled time: " + "; ".join(busy))
        append_result(record)
        return [record]
    return (run_all_fn or run_all)(stores, busy_fn=busy_fn, **deps)


def start_scheduler(at: Optional[str] = None, app=None, **deps) -> Optional[threading.Thread]:
    """OFF unless SALEFOX_REHEARSALS_AT=HH:MM is set (`at` may only override the time when it is). Never raises."""
    global _scheduler_started
    env = os.environ.get("SALEFOX_REHEARSALS_AT", "").strip()
    if not env or _scheduler_started:
        return None
    when = _parse_at(at or env)
    if when is None:
        return None
    if app is None and deps.get("start_fn") is None:
        return None
    hour, minute = when

    def loop():
        while True:
            now = datetime.now()
            nxt = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
            if nxt <= now:
                nxt += timedelta(days=1)
            time.sleep(max(1.0, (nxt - datetime.now()).total_seconds()))
            try:
                scheduled_tick(app=app, **deps)
            except Exception:  # noqa: BLE001 - a rehearsal must never take the app down
                pass
            time.sleep(61)

    _scheduler_started = True
    thread = threading.Thread(target=loop, name="nightly-rehearsals", daemon=True)
    thread.start()
    return thread
