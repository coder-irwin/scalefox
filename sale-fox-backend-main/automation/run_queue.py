"""Per-store run queue (19 Dec 2026, multi-user step 3, docs/MULTI_USER_DESIGN.md).

Only used when SALEFOX_MULTI_USER=1. Each store has ONE checkout engine (one browser slot), so when it is busy a new
Buy is queued FIFO instead of refused; the queue runner starts the next one as soon as the store is free, as the user
who queued it. A user sees and cancels only their own queued runs; the admin sees and cancels all. Kept in memory: a
restart empties the queue (the person presses Buy again) - nothing is ever started twice."""
from __future__ import annotations

import os
import secrets
import threading
import time
from typing import Any, Dict, List, Optional

_lock = threading.Lock()
_queues: Dict[str, List[Dict[str, Any]]] = {}
_history: Dict[str, Dict[str, Any]] = {}  # queue id -> last state (started / failed / cancelled), for the dashboard


def enabled() -> bool:
    return os.environ.get("SALEFOX_MULTI_USER", "0").strip() == "1"


def _who(user: Optional[Dict[str, Any]]) -> str:
    return "" if not user or user.get("role") == "admin" else str(user.get("username") or "")


def _is_admin(user: Optional[Dict[str, Any]]) -> bool:
    return not user or user.get("role") == "admin"


def enqueue(store: str, user: Optional[Dict[str, Any]], data: Dict[str, Any]) -> Dict[str, Any]:
    item = {"id": "Q-" + secrets.token_hex(4), "store": store, "owner": _who(user), "user": dict(user or {}),
            "data": dict(data or {}), "queued_at": time.strftime("%Y-%m-%d %H:%M:%S"), "state": "queued",
            "product": str((data or {}).get("product_name") or "")[:120], "units": (data or {}).get("total_units")}
    with _lock:
        q = _queues.setdefault(store, [])
        q.append(item)
        position = len(q)
    return {**public(item), "position": position}


def public(item: Dict[str, Any]) -> Dict[str, Any]:
    return {k: item.get(k) for k in ("id", "store", "owner", "queued_at", "state", "product", "units", "message")}


def view(store: str, user: Optional[Dict[str, Any]]) -> List[Dict[str, Any]]:
    with _lock:
        q = list(_queues.get(store, []))
    out = []
    for pos, item in enumerate(q, start=1):
        if _is_admin(user) or item["owner"] == _who(user):
            out.append({**public(item), "position": pos})
    return out


def cancel(store: str, queue_id: str, user: Optional[Dict[str, Any]]) -> bool:
    with _lock:
        q = _queues.get(store, [])
        for i, item in enumerate(q):
            if item["id"] == queue_id and (_is_admin(user) or item["owner"] == _who(user)):
                q.pop(i)
                _history[queue_id] = {**public(item), "state": "cancelled"}
                return True
    return False


def pop_next(store: str) -> Optional[Dict[str, Any]]:
    with _lock:
        q = _queues.get(store, [])
        return q.pop(0) if q else None


def note(item: Dict[str, Any], state: str, message: str = "") -> None:
    with _lock:
        _history[item["id"]] = {**public(item), "state": state, "message": message[:300]}


def history(queue_id: str) -> Optional[Dict[str, Any]]:
    with _lock:
        return _history.get(queue_id)


def clear(store: Optional[str] = None) -> None:  # tests
    with _lock:
        if store:
            _queues.pop(store, None)
        else:
            _queues.clear()
            _history.clear()
