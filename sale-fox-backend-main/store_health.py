"""Store health monitor: catches store website changes (new page layout, blocked access) early.

On a schedule (STORE_HEALTH_INTERVAL_HOURS, default 6; 0 = off) each store gets a real test search
(the same code path as a user search) and, for the first result, a live product-details read.
Checks:
  search   - the search finished, returned products, and they have a title, a price and a link
  details  - the product-page reader still finds the fields it is known to find on that store
  expect   - a few known-good queries per store must still return at least N products (EXPECTATIONS, 18 Dec 2026),
             so a store change that silently shrinks results raises an alert instead of looking like "not sold"
Each store is marked "ok", "degraded" (works but something is missing) or "failing", with reasons.
When a store's status gets worse, an alert is stored (and emailed if SMTP is configured).
Results: <data root>/run/store_health/ (latest.json, history.json). No synthetic data is ever produced.
"""

from __future__ import annotations

import json
import logging
import os
import smtplib
import threading
import time
from datetime import datetime
from email.mime.text import MIMEText
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

import oscompat

logger = logging.getLogger("store-health")

BACKEND_ROOT = Path(__file__).resolve().parent
STORES = ["amazon", "flipkart", "croma", "jiomart", "reliance"]
CANARY_QUERY = os.environ.get("STORE_HEALTH_QUERY", "vivo t4 lite")
# A store that simply does not sell the first phone is not broken (Reliance does not list the vivo T4 Lite: it was
# flagged "failing" on 8 Dec 2026). A second, widely sold phone decides.
FALLBACK_QUERY = os.environ.get("STORE_HEALTH_FALLBACK_QUERY", "samsung galaxy s25")
# Fields the product-page reader is known to extract on each store (verified 6 Dec 2026).
EXPECTED_DETAIL_FIELDS = {
    "amazon": ["delivery", "bank_offers", "seller"],
    "flipkart": ["bank_offers", "seller"],  # delivery needs a chosen location on Flipkart (8 Dec 2026), not checked
    "jiomart": ["max_quantity", "colour"],
    "croma": [],
    "reliance": [],
}
# Known-good queries per store and the minimum number of products page 1 must return (18 Dec 2026). Fewer than the
# minimum marks the store "degraded"; zero marks it "failing". Applied to real store searches (the scheduler and
# /api/store-health/check); callers that inject their own search function pass `expectations` explicitly.
EXPECTATIONS: Dict[str, List[Dict[str, Any]]] = {
    "flipkart": [{"query": "vivo t4 lite", "min": 3}, {"query": "usb cables", "min": 10}],
    "amazon": [{"query": "wired earphones", "min": 10}],
    "jiomart": [{"query": "wired earphones", "min": 3}],
    "croma": [{"query": "wired earphones", "min": 5}],
    "reliance": [{"query": "wired earphones", "min": 2}],
}
MAX_HISTORY = 300
RANK = {"ok": 0, "degraded": 1, "failing": 2}

_lock = threading.Lock()
_run_lock = threading.Lock()


def _dir() -> Path:
    import app_paths
    return app_paths.env_path("STORE_HEALTH_DIR", "run", "store_health")


def _read(name: str, default):
    path = _dir() / name
    if not path.exists():
        return default
    with path.open(encoding="utf-8") as handle:
        return json.load(handle)


def _write(name: str, data) -> None:
    path = _dir() / name
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    oscompat.replace_file(tmp, path)  # Windows: retried while a reader has it open


def _now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _default_search(store: str, query: str) -> List[Dict[str, Any]]:
    from scraper_registry import run_scraper
    import delivery_addresses
    payload = {"query": query, "pages": 1, "pincode": delivery_addresses.search_pincode(), "min_price": None, "max_price": None}
    return run_scraper(store, payload, lambda _p, _m: None)


def _default_details(store: str, url: str) -> Dict[str, Any]:
    import product_details
    product_details._cache.pop(f"{store}|{url}", None)  # always a fresh read
    return product_details.get_details(store, url)


def _worse(current: str, new: str) -> str:
    return new if RANK[new] > RANK[current] else current


def _expectations_for(search: Callable, expectations: Optional[Dict[str, List[Dict[str, Any]]]]):
    """None = the fixed table for real searches, none for an injected (fake) search."""
    if expectations is not None:
        return expectations
    return EXPECTATIONS if search is _default_search else {}


def _check_expectations(store: str, search: Callable, result: Dict[str, Any], counts: Dict[str, Optional[int]],
                        rules: List[Dict[str, Any]]) -> None:
    """Run each known-good query (reusing searches already made) and compare the product count to its minimum."""
    checked = []
    for rule in rules:
        query, minimum = str(rule["query"]), int(rule["min"])
        got: Optional[int] = counts.get(query.lower())
        error = ""
        if got is None:
            try:
                got = len(search(store, query) or [])
            except Exception as exc:
                error = str(exc)
                got = 0
            counts[query.lower()] = got
        ok = got >= minimum
        checked.append({"query": query, "min": minimum, "got": got, "ok": ok, **({"error": error} if error else {})})
        if not ok:
            result["status"] = _worse(result["status"], "failing" if got == 0 else "degraded")
            reason = f"expected >= {minimum} results for '{query}', got {got}"
            result["reasons"].append(f"{reason} (search failed: {error})" if error else reason)
    result["expectations"] = checked


def check_store(store: str, search: Callable = _default_search, details: Callable = _default_details,
                expectations: Optional[Dict[str, List[Dict[str, Any]]]] = None) -> Dict[str, Any]:
    started = time.time()
    counts: Dict[str, Optional[int]] = {}  # query (lower case) -> products returned, so no query is searched twice
    result = {"store": store, "checked_at": _now(), "query": CANARY_QUERY, "status": "ok", "reasons": [],
              "products": 0, "with_price": 0, "detail_fields_found": [], "detail_fields_missing": [], "seconds": None}
    try:
        products = search(store, CANARY_QUERY)
        counts[CANARY_QUERY.lower()] = len(products or [])
    except Exception as exc:
        result["status"] = "failing"
        result["reasons"].append(f"Search failed: {_plain(exc)}")
        products = []
    if result["status"] == "ok" and not products and FALLBACK_QUERY and FALLBACK_QUERY != CANARY_QUERY:
        try:
            products = search(store, FALLBACK_QUERY)
            counts[FALLBACK_QUERY.lower()] = len(products or [])
            if products:
                result["query"] = FALLBACK_QUERY
                result["note"] = f"'{CANARY_QUERY}' is not sold here; checked with '{FALLBACK_QUERY}'."
        except Exception as exc:
            result["status"] = "failing"
            result["reasons"].append(f"Search failed: {_plain(exc)}")
    result["products"] = len(products)
    if result["status"] == "ok" and not products:
        result["status"] = "failing"
        result["reasons"].append(f"Search returned 0 products for '{CANARY_QUERY}' and '{FALLBACK_QUERY}' (page layout may have changed).")
    if products:
        complete = [p for p in products
                    if (p.get("title") or p.get("name")) and isinstance(p.get("price_num"), (int, float))
                    and p.get("price_num", 0) > 0 and str(p.get("url", "")).startswith("http")]
        result["with_price"] = len(complete)
        if len(complete) < len(products):
            result["status"] = "degraded"
            result["reasons"].append(f"{len(products) - len(complete)} of {len(products)} products lack a title, price or link.")
        expected = EXPECTED_DETAIL_FIELDS.get(store, [])
        if expected and complete:
            try:
                info = details(store, complete[0]["url"])
                fields = info.get("fields") or {}
                if info.get("error"):
                    raise RuntimeError(info["error"])
                found = [f for f in expected if fields.get(f) not in (None, [], "")]
                missing = [f for f in expected if f not in found]
                result["detail_fields_found"], result["detail_fields_missing"] = found, missing
                if missing:
                    result["status"] = "degraded" if result["status"] == "ok" else result["status"]
                    result["reasons"].append(f"Product page no longer shows: {', '.join(missing)}.")
            except Exception as exc:
                result["status"] = "degraded" if result["status"] == "ok" else result["status"]
                result["reasons"].append(f"Product page read failed: {exc}")
    rules = _expectations_for(search, expectations).get(store) or []
    if rules:
        _check_expectations(store, search, result, counts, rules)
    result["seconds"] = round(time.time() - started, 1)
    return result


def _send_email(subject: str, body: str) -> str:
    recipient = os.environ.get("AUTOMATION_NOTIFICATION_EMAIL", "").strip()
    host, user, password = os.environ.get("SMTP_HOST"), os.environ.get("SMTP_USER"), os.environ.get("SMTP_PASS")
    if not (recipient and host and user and password):
        return "email not configured"
    msg = MIMEText(body, "plain", "utf-8")
    msg["Subject"], msg["From"], msg["To"] = subject, user, recipient
    try:
        with smtplib.SMTP(host, int(os.environ.get("SMTP_PORT", 587)), timeout=10) as server:
            server.starttls()
            server.login(user, password)
            server.send_message(msg)
        return "email sent"
    except Exception:
        logger.exception("Store-health email failed.")
        return "email failed"


def run_checks(search: Callable = _default_search, details: Callable = _default_details,
               stores: Optional[List[str]] = None,
               expectations: Optional[Dict[str, List[Dict[str, Any]]]] = None) -> Dict[str, Any]:
    """Check every store once. Only one run at a time."""
    if not _run_lock.acquire(blocking=False):
        return {"status": "busy"}
    try:
        previous = _read("latest.json", {}).get("stores", {})
        results, alerts = {}, []
        for store in stores or STORES:
            res = check_store(store, search, details, expectations)
            results[store] = res
            before = (previous.get(store) or {}).get("status")
            if before and RANK[res["status"]] > RANK.get(before, 0):
                alerts.append({"store": store, "from": before, "to": res["status"], "reasons": res["reasons"],
                               "time": res["checked_at"], "read": False})
        latest = {"checked_at": _now(), "stores": results}
        with _lock:
            _write("latest.json", latest)
            history = _read("history.json", [])
            history.append({"checked_at": latest["checked_at"],
                            "stores": {s: r["status"] for s, r in results.items()}})
            _write("history.json", history[-MAX_HISTORY:])
            if alerts:
                body = "\n".join(f"{a['store']}: {a['from']} -> {a['to']}: {'; '.join(a['reasons'])}" for a in alerts)
                note = _send_email(f"[Sale-Fox] Store health: {len(alerts)} store(s) got worse", body)
                for a in alerts:
                    a["notified"] = note
                _write("alerts.json", (_read("alerts.json", []) + alerts)[-MAX_HISTORY:])
        return {"status": "done", **latest, "alerts": alerts}
    finally:
        _run_lock.release()


def latest() -> Dict[str, Any]:
    with _lock:
        snap = _read("latest.json", {"checked_at": None, "stores": {}})
        snap["stores"] = {k: ({**v, "reasons": [_plain(r) for r in (v.get("reasons") or [])]} if isinstance(v, dict) else v)
                          for k, v in (snap.get("stores") or {}).items()}
        return {**snap,
                "alerts": [{**a, "reasons": [_plain(r) for r in (a.get("reasons") or [])]}
                           for a in list(reversed(_read("alerts.json", [])))[:50]],
                "running": _run_lock.locked()}


def _plain(reason) -> str:
    """18 Dec 2026 (by-eye QA): a browser error's chromedriver stack trace reached the Store Health page. Keep the first
    sentence-like part only (cut at 'Stacktrace' / '(Session info' / a line break), at most 200 characters."""
    import re as _re
    text = str(reason or "")
    text = _re.split(r"\s*(?:Stacktrace:|\(Session info|\n)", text, maxsplit=1)[0].strip()
    text = text.replace("Message: ", "")
    return text[:200]


def start_scheduler(interval_hours: float, enabled: Optional[Callable[[], bool]] = None,
                    first_delay_s: Optional[float] = None, tick_s: float = 60.0) -> Optional[threading.Thread]:
    """Background store check every `interval_hours` (0 = never; no thread).
    28 Dec 2026 (public app, step-15 fix): `enabled` is asked on every tick (settings.json "store_health", so the switch
    in the app needs no restart); while it says no, nothing runs and the countdown restarts, so turning it on waits a
    FULL interval. `first_delay_s` = wait before the first check (None = 60 s, the owner / developer behaviour; the
    installed app passes the full interval: no store searches right after start-up)."""
    if interval_hours <= 0:
        logger.info("Store health checks: off (STORE_HEALTH_INTERVAL_HOURS=0).")
        return None
    interval_s = interval_hours * 3600
    first = 60.0 if first_delay_s is None else max(0.0, float(first_delay_s))

    def is_on() -> bool:
        try:
            return True if enabled is None else bool(enabled())
        except Exception:  # noqa: BLE001 - an unreadable setting never starts searches
            return False

    def loop():
        due = time.time() + first
        while True:
            time.sleep(max(0.0, min(tick_s, due - time.time())) if is_on() else tick_s)
            now = time.time()
            if not is_on():
                due = now + interval_s  # off: nothing runs; turning it on later waits a full interval
                continue
            if now < due:
                continue
            try:
                out = run_checks()
                logger.info("Store health: %s", {s: r["status"] for s, r in out.get("stores", {}).items()})
            except Exception:
                logger.exception("Store-health run failed.")
            due = time.time() + interval_s

    thread = threading.Thread(target=loop, name="store-health", daemon=True)
    thread.start()
    logger.info(_schedule_line(interval_hours, first, is_on()))
    return thread


def _schedule_line(interval_hours: float, first_delay_s: float, on: bool) -> str:
    """Start-up log line with the REAL state (an installed app starts with store health off)."""
    if not on:
        return ("Store health checks: off (turn on in the sidebar: Check stores every %g hours)." % interval_hours)
    if first_delay_s >= 3600:
        first = "%g h" % round(first_delay_s / 3600, 2)
    elif first_delay_s >= 60:
        first = "%d min" % round(first_delay_s / 60)
    else:
        first = "%d s" % first_delay_s
    return "Store health checks: every %g h, first check in %s." % (interval_hours, first)
