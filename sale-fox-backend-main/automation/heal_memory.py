"""Learning memory for heal.act (18 Dec 2026): per (store, intent), which way of pressing and which label text worked.

It only changes the ORDER in which heal.act tries things; it never decides what may be pressed (the FINAL_RE /
NEVER_RE refusals and allow_final stay in heal.act and run on every candidate).

- record(store, intent, method, label, ok): count a verified success or a failed attempt. `method` or `label` may be ''
  (e.g. a candidate that failed with every method records only its label).
- best(store, intent) -> {'methods': [...], 'labels': [...], 'demoted_methods': [...], 'demoted_labels': [...]}.
  'methods' / 'labels' are the learned order: entries with at least MIN_SUCCESSES successes, best success rate first.
  An entry that failed DEMOTE_AFTER times in a row is 'demoted' (tried last) until it succeeds again.

Bounded: at most MAX_KEYS (store, intent) pairs (least recently used dropped), MAX_LABELS labels per pair, and counts
are halved once an entry has seen MAX_COUNT attempts, so old history fades and a site change is learnt again.

Stored as JSON at $SALEFOX_HEAL_MEMORY or <data root>/run/heal_memory.json; written atomically under a thread lock.
Nothing here raises: a broken or unwritable file just means no learned order. Under the test suite (tests_support
imported) with no SALEFOX_HEAL_MEMORY set, the memory is kept in this process only, so tests never write data/.
"""

from __future__ import annotations

import json
import os
import re
import sys
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

MIN_SUCCESSES = 2
DEMOTE_AFTER = 3
MAX_KEYS = 500
MAX_LABELS = 20
MAX_METHODS = 10
MAX_COUNT = 200
MAX_TEXT = 80

_BACKEND_ROOT = Path(__file__).resolve().parent.parent
_lock = threading.RLock()
_cache: Dict[str, Dict[str, Any]] = {}  # path (or ':memory:') -> loaded data


def norm(text: Any) -> str:
    """lower, strip, collapse spaces (intents, stores and labels are free text from callers / pages)."""
    try:
        return re.sub(r"\s+", " ", str(text or "")).strip().lower()[:MAX_TEXT]
    except Exception:  # noqa: BLE001
        return ""


def _path() -> Optional[Path]:
    env = os.environ.get("SALEFOX_HEAL_MEMORY")
    if env:
        return Path(env)
    if "tests_support" in sys.modules:
        return None
    import app_paths
    return app_paths.data_dir("run", "heal_memory.json")


def _key(store: Any, intent: Any) -> str:
    return f"{norm(store)}|{norm(intent)}"


def _load(path: Optional[Path]) -> Dict[str, Any]:
    cache_key = str(path) if path else ":memory:"
    data = _cache.get(cache_key)
    if data is not None:
        return data
    data = {}
    if path is not None:
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(raw, dict) and isinstance(raw.get("entries"), dict):
                data = raw["entries"]
        except Exception:  # noqa: BLE001 - missing / broken file: start empty
            data = {}
    _cache[cache_key] = data
    return data


def _save(path: Optional[Path], data: Dict[str, Any]) -> None:
    if path is None:
        return
    tmp = None
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(f".{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
        tmp.write_text(json.dumps({"version": 1, "entries": data}, ensure_ascii=False, indent=1), encoding="utf-8")
        import oscompat  # 27 Dec 2026: Windows retries while the file is briefly open elsewhere
        oscompat.replace_file(tmp, path)
    except Exception:  # noqa: BLE001
        try:
            if tmp is not None:
                tmp.unlink(missing_ok=True)
        except Exception:  # noqa: BLE001
            pass


def _bump(table: Dict[str, Any], name: str, ok: bool, limit: int) -> None:
    stat = table.get(name)
    if not isinstance(stat, dict):
        if len(table) >= limit:  # full: drop the least recently used entry
            oldest = min(table, key=lambda k: (table[k] or {}).get("t", 0) if isinstance(table[k], dict) else 0)
            table.pop(oldest, None)
        stat = table[name] = {"s": 0, "f": 0, "streak": 0, "t": 0}
    if ok:
        stat["s"] = int(stat.get("s", 0)) + 1
        stat["streak"] = 0
    else:
        stat["f"] = int(stat.get("f", 0)) + 1
        stat["streak"] = int(stat.get("streak", 0)) + 1
    if stat["s"] + stat["f"] > MAX_COUNT:  # fade old history
        stat["s"] //= 2
        stat["f"] //= 2
    stat["t"] = time.time()


def record(store: Any, intent: Any, method: Any, label: Any, ok: bool) -> None:
    """Count one verified success (ok=True) or one failed attempt for (store, intent). Never raises."""
    try:
        intent_n = norm(intent)
        if not intent_n:
            return
        method_s = re.sub(r"\s+", " ", str(method or "")).strip()[:40]  # method names are heal's own: keep their case
        label_n = norm(label)
        if not method_s and not label_n:
            return
        with _lock:
            path = _path()
            data = _load(path)
            key = _key(store, intent)
            entry = data.get(key)
            if not isinstance(entry, dict):
                if len(data) >= MAX_KEYS:
                    oldest = min(data, key=lambda k: (data[k] or {}).get("t", 0) if isinstance(data[k], dict) else 0)
                    data.pop(oldest, None)
                entry = data[key] = {"methods": {}, "labels": {}, "t": 0}
            entry.setdefault("methods", {})
            entry.setdefault("labels", {})
            if method_s:
                _bump(entry["methods"], method_s, bool(ok), MAX_METHODS)
            if label_n:
                _bump(entry["labels"], label_n, bool(ok), MAX_LABELS)
            entry["t"] = time.time()
            _save(path, data)
    except Exception:  # noqa: BLE001
        pass


def _rank(table: Any) -> Tuple[List[str], List[str]]:
    learned, demoted = [], []
    if not isinstance(table, dict):
        return learned, demoted
    rows = []
    for name, stat in table.items():
        if not isinstance(stat, dict):
            continue
        s, f, streak = int(stat.get("s", 0)), int(stat.get("f", 0)), int(stat.get("streak", 0))
        if streak >= DEMOTE_AFTER:
            demoted.append(name)
        elif s >= MIN_SUCCESSES:
            rows.append((-(s / max(s + f, 1)), -s, name))
    learned = [name for _, _, name in sorted(rows)]
    return learned, demoted


def best(store: Any, intent: Any) -> Dict[str, List[str]]:
    """Learned order for (store, intent). Empty lists when nothing is learnt yet. Never raises."""
    out: Dict[str, List[str]] = {"methods": [], "labels": [], "demoted_methods": [], "demoted_labels": []}
    try:
        with _lock:
            entry = _load(_path()).get(_key(store, intent))
            if not isinstance(entry, dict):
                return out
            out["methods"], out["demoted_methods"] = _rank(entry.get("methods"))
            out["labels"], out["demoted_labels"] = _rank(entry.get("labels"))
    except Exception:  # noqa: BLE001
        pass
    return out


def order(default: List[str], learned: List[str], demoted: List[str]) -> List[str]:
    """`default` re-ordered: learned entries first (in learned order), then the rest as before, demoted ones last.
    Always the same set as `default` - nothing added, nothing dropped."""
    learned_in = [x for x in learned if x in default]
    demoted_in = [x for x in default if x in demoted and x not in learned_in]
    middle = [x for x in default if x not in learned_in and x not in demoted_in]
    return learned_in + middle + demoted_in


def reset_cache() -> None:
    """Forget what was loaded (tests switch SALEFOX_HEAL_MEMORY)."""
    with _lock:
        _cache.clear()
