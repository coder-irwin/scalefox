"""Bulk purchasing (PRD 3.3): buy N units as a sequence of separate orders, persisted in SQLite.

Example: 100 units, 10 per order ("sets of 10"), profiles 1-3 rotating -> 10 orders, placed one after another.
Every order goes through the normal single-order checkout (including the approval pause for its final
click) and is written to the order log with a batch tag ("B-1a2b3c 3/10").

Per-unit state machine (bulk_items.status):
    PENDING -> PREPARING -> AWAITING_APPROVAL -> APPROVED -> SUBMITTED -> CONFIRMED
    failure states: FAILED (before submission; may be retried), CANCELLED, REQUIRES_REVIEW (outcome unknown)

Rules:
* Fail-closed: the batch stops as soon as an order is not cleanly confirmed (never queues orders behind it).
* Retries: only FAILED items that never reached the final click AND failed for a recoverable reason
  (lost window, timeout, store not reachable) are retried, up to MAX_RETRIES with backoff. An order whose final
  click was approved/clicked but not confirmed is REQUIRES_REVIEW and is NEVER retried automatically.
* Duplicates: each unit has an idempotency key (bulk_items.idempotency_key = "<job>:<idx>"); before running a unit
  the order log is checked for a confirmed order with the same batch tag (reconciliation).
* Pause / resume / cancel: pause takes effect between orders (an order waiting for approval can be stopped;
  it returns to PENDING because nothing was submitted). Cancel stops the running order and cancels the rest.
* Restart recovery: jobs that were running when the app stopped are marked paused; their in-flight units are
  reconciled (PENDING if nothing was submitted, REQUIRES_REVIEW if the final click may have happened).
* Concurrency: one checkout at a time per store (one browser engine per store); different stores can run in
  parallel. The bot never switches accounts to get around a store's purchase limits.
"""

from __future__ import annotations

import json
import math
import re
import threading
import time
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

MAX_TOTAL_UNITS = 500
MAX_PAUSE_SECONDS = 120
MAX_RETRIES = 2
RETRY_BACKOFF = (10.0, 30.0)
RECOVERABLE = re.compile(r"page changed while the bot|window was closed|lost|timed? ?out|not reachable|temporar|connection|chrome not reachable|"
                         r"stopped responding|network problem|"
                         # 16 Dec 2026 (QA, Flipkart profile 2): the cart button did not add the item ("0 of this product");
                         # the same 10-unit order worked on the next attempt
                         r", 0 of this product\)|"
                         # 28 Dec 2026: the same case, now said before anything in the cart is touched
                         r"cart did not take .{0,200}holds 0 of this product|"
                         # 14 Dec 2026, measured on 105 failed bulk rows: a store button / page that did not show up in time
                         # (11 rows: 'Place your order' not found, payment page did not open, checkout button not found).
                         # Retried only when the message itself says nothing was ordered or paid.
                         r"(not found|did not open|could not find)(?=.*(nothing was (ordered|paid)|checkout was stopped))", re.I)
# 16 Dec 2026 18:10 (Flow 1 by eye): "checkout did not open: this variant is out of stock ... Nothing was ordered" matched
# the retry rule above and was retried 3x (~80 s) for nothing. A store's own refusal is final for this profile/attempt.
DEFINITIVE = re.compile(r"out of stock|sold out|currently unavailable|quantity limit met|unavailable for this payment|"
                        r"not available|cancelled as per seller|seller policy|notify me", re.I)


# 19 Dec 2026 16:28 live (Apple UPI, Test only, bulk window): "Apple refused at 'add_to_cart': ... Apple says: 'Page Not
# Found' ... Nothing was ordered." matched the 'not found ... nothing was ordered' retry rule above and was retried 4 times.
# A brand store's own refusal / sign-in wall / missing step (brand_checkout/orders.py step_error, brand_payment errors) is
# final for this attempt. Only these exact brand wordings are excluded: marketplace retries are unchanged.
BRAND_FINAL = re.compile(r" refused at '| needs a signed-in account at '|: the '[a-z_]+' step is not built yet|"
                         r" shows an error (on its card form|before the final step|on its review page|before Place Order)|"
                         r" is not ordering yet| ordering is not built for |"
                         # 24 Dec 2026 live: Mi's firewall page (MiWAF) is Mi refusing the request: never retried
                         r"\bMiWAF\b|firewall blocked the request|"
                         # 24 Dec 2026: after the store's final button the order exists (vivo / OPPO / Mi): a failure on
                         # its payment page says so and is never retried (a retry would place a second order)
                         r"an unpaid order may exist| exists unpaid|order may exist unpaid|"
                         # 27 Dec 2026 (Phase B): the engine's notice for an unpaid order left on vivo / OPPO / Mi
                         r"unpaid order left on ", re.I)


# a unit whose detail says the store kept an unpaid order (bulk_fill.UNPAID_LEFT, _unpaid_detail, _unpaid_after_payment)
UNPAID_TEXT_RE = re.compile(r"unpaid order left on|an unpaid order may exist| exists unpaid|order may exist unpaid", re.I)


def brand_final(detail: str) -> bool:
    return bool(BRAND_FINAL.search(detail or ""))


def is_recoverable(detail: str) -> bool:
    """Retry only transient failures; never a refusal the store spelled out, and never a card the bank refused
    (18 Dec 2026: 'payment failed / session timed out' after the OTP read as a 'timeout')."""
    text = detail or ""
    if outcomes().classify(text)["error_code"] in outcomes().CARD_STOP_CODES:
        return False
    return bool(RECOVERABLE.search(text)) and not DEFINITIVE.search(text) and not brand_final(text)


def outcomes():
    import sys
    here = str(Path(__file__).resolve().parent)
    if here not in sys.path:
        sys.path.insert(0, here)
    import outcomes as _outcomes
    return _outcomes


_STATE_STATUS = {"CONFIRMED": "Confirmed", "REHEARSED": "Rehearsed", "SUBMITTED": "Payment pending", "CANCELLED": "Stopped"}


def outcome_fields(detail: Any, state: str = "", payment_method: str = "") -> Dict[str, str]:
    """error_code / money_state / store_words / next_action for one bulk unit (18 Dec 2026, outcomes.py)."""
    got = outcomes().classify(detail, status=_STATE_STATUS.get(str(state or "").upper(), ""),
                              payment_method=str(payment_method or ""))
    return {k: got[k] for k in outcomes().OUTCOME_FIELDS}


# ---------------------------------------------------------------------------
# 18 Dec 2026 (research D (b) #1/#6/#7, CLIENT_FLOWS #5): the bank refused the CARD (insufficient balance, declined,
# not enabled online). The card is the problem, not the profile: it is never tried again in this batch. The batch moves
# to the next card the person set for it (request 'backup_cards': [{card_index, card_cvv?}, ...] or [card_index, ...]),
# else it stops with a clear message.
# ---------------------------------------------------------------------------

def _backup_cards(batch: Dict[str, Any]) -> List[Dict[str, Any]]:
    out = []
    for c in (batch.get("_request") or {}).get("backup_cards") or []:
        raw = c.get("card_index") if isinstance(c, dict) else c
        if isinstance(raw, bool) or not str(raw).strip().isdigit():
            continue
        cvv = re.sub(r"\D", "", str(c.get("card_cvv") or "")) if isinstance(c, dict) else ""
        out.append({"card_index": int(str(raw).strip()), "card_cvv": cvv})  # '' never reuses another card's CVV
    return out


def current_card(batch: Dict[str, Any], req: Dict[str, Any]) -> int:
    over = batch.get("_card_override") or {}
    raw = over.get("card_index", req.get("card_index", (batch.get("_request") or {}).get("card_index", 0)))
    try:
        return int(raw or 0)
    except (TypeError, ValueError):
        return 0


def _card_last4(engine, index: int) -> str:
    try:
        return str((engine.available_cards()[index] or {}).get("last4") or "")
    except Exception:  # noqa: BLE001
        return ""


def card_refused(engine, batch: Dict[str, Any], req: Dict[str, Any], detail: Any) -> Optional[Dict[str, Any]]:
    """None unless the bank refused the card of a card payment. Else the card is recorded in batch['refused_cards']
    (never used again in this batch) and {'switched': True/False, 'message', 'outcome'} is returned: switched = the next
    configured card is set for every later order (batch['_card_override']); not switched = batch['_card_stop'] holds
    the message the batch stops with."""
    method = str(req.get("payment_method") or batch.get("payment_method") or "").lower()
    got = outcomes().card_refusal(detail, method)
    if not got:
        return None
    index = current_card(batch, req)
    refused = batch.setdefault("refused_cards", [])
    entry = next((r for r in refused if r["card_index"] == index), None)
    if entry is None:
        entry = {"card_index": index, "last4": _card_last4(engine, index), "error_code": got["error_code"],
                 "store_words": got["store_words"], "time": _now()}
        refused.append(entry)
    name = f"••{entry['last4']}" if entry.get("last4") else f"#{index + 1}"
    words = f": '{got['store_words'][:100]}'" if got["store_words"] else ""
    head = f"The bank refused card {name} ({got['label'].split(': ')[-1].lower()}{words}). Nothing was paid."
    used = {r["card_index"] for r in refused}
    nxt = next((c for c in _backup_cards(batch) if c["card_index"] not in used), None)
    if nxt is not None:
        batch["_card_override"] = nxt
        new = _card_last4(engine, nxt["card_index"])
        message = (f"{head} This card is not used again in this batch; switching to card "
                   f"{'••' + new if new else '#' + str(nxt['card_index'] + 1)}.")
        switched = True
    else:
        message = (f"{head} The batch stopped: this card is not used again, and no other card is set for this batch. "
                   "Choose another card (or UPI) and press Buy again.")
        batch["_card_stop"] = message
        switched = False
    try:
        engine.log(f"Bulk {batch.get('id', '')}: {message}", "WARNING")
    except Exception:  # noqa: BLE001
        pass
    return {"switched": switched, "message": message, "outcome": got}


def units_text(batch: Dict[str, Any]) -> str:
    """'3 units placed' / '2 units placed, 1 awaiting payment' (18 Dec 2026, report A #7: unpaid units are not 'done')."""
    done, waiting = int(batch.get("units_done") or 0), int(batch.get("units_awaiting_payment") or 0)
    text = f"{done} unit{'s' if done != 1 else ''} placed"
    return text + (f", {waiting} awaiting payment" if waiting else "")


FINAL_STATES = {"CONFIRMED", "CANCELLED", "REQUIRES_REVIEW", "REHEARSED"}
_Thread = threading.Thread  # captured at import: the approval watcher must stay a real thread


def plan_orders(total_units: int, units_per_order: int, accounts: List[int]) -> List[Dict[str, int]]:
    """Split total_units into orders of units_per_order (last one takes the remainder), rotating accounts."""
    orders = []
    count = math.ceil(total_units / units_per_order)
    remaining = total_units
    for index in range(count):
        quantity = min(units_per_order, remaining)
        orders.append({"index": index + 1, "account": accounts[index % len(accounts)], "quantity": quantity})
        remaining -= quantity
    return orders


def _now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


# ---------------------------------------------------------------------------
# persistence
# ---------------------------------------------------------------------------

def _db():
    import sys
    from pathlib import Path
    root = str(Path(__file__).resolve().parents[1])
    if root not in sys.path:
        sys.path.insert(0, root)
    import db
    return db


def _save_job(batch: Dict[str, Any]) -> None:
    db = _db()
    with db.transaction() as conn:
        conn.execute(
            "INSERT INTO bulk_jobs (id, store, product_name, product_url, request_json, total_units, units_per_order,"
            " accounts_json, payment_method, pause_seconds, status, message, created_at, updated_at, finished_at)"
            " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET status=excluded.status,"
            " message=excluded.message, updated_at=excluded.updated_at, finished_at=excluded.finished_at",
            (batch["id"], batch["store"], batch["product_name"], batch.get("product_url", ""),
             json.dumps(_safe_request(batch.get("_request") or {}), default=str),
             batch["total_units"], batch["units_per_order"],
             json.dumps(batch["accounts"]), batch["payment_method"], batch["pause_seconds"], batch["status"],
             batch.get("message", ""), batch["started_at"], _now(), batch.get("finished_at")))


_CVV_FIELDS = ("card_cvv", "cvv", "cvc", "cvv2", "csc", "security_code")


def _strip_cvv(value: Any) -> Any:
    """A copy of value with every CVV-like key removed at any depth (dicts inside dicts / lists)."""
    if isinstance(value, dict):
        return {k: _strip_cvv(v) for k, v in value.items() if str(k).lower() not in _CVV_FIELDS}
    if isinstance(value, list):
        return [_strip_cvv(v) for v in value]
    return value


def _safe_request(request: Dict[str, Any]) -> Dict[str, Any]:
    """The request as stored with the job: no CVV anywhere (top level, backup cards, the per-profile plan, nested
    per-order card dicts such as orders[].card). 27 Dec 2026: the CVV may be saved with the card in the cards file, but
    the job database never holds one."""
    return _strip_cvv(dict(request or {}))


# ---------------------------------------------------------------------------
# 27 Dec 2026 (owner, Phase B): every order may use its own address and card; each bulk row says which (last 4 only)
# ---------------------------------------------------------------------------
CARD_METHODS = ("cards", "card", "credit_debit", "emi")
# the profile was signed out while its checkout ran (marketplace login wall, brand store sign-in step)
SIGNED_OUT_MID = re.compile(r"is not signed in|not signed in any more|is not logged in|needs a signed-in account|"
                            r"login was not completed|sign-in wall|signed out", re.I)


def order_choice(engine, req: Dict[str, Any]) -> Dict[str, str]:
    """{'address': 'Home (110001)' / "Profile's own saved address" / '', 'card_last4': '1234' / ''} for one order."""
    try:
        import delivery_addresses
        address = delivery_addresses.choice_label(req.get("delivery_address"), bool(req.get("own_address")))
    except Exception:  # noqa: BLE001
        address = ""
    card = ""
    if str(req.get("payment_method") or "").lower() in CARD_METHODS:
        try:
            card = _card_last4(engine, int(req.get("card_index") or 0)) or str(req.get("card_last4") or "")[-4:]
        except (TypeError, ValueError):
            card = str(req.get("card_last4") or "")[-4:]
    return {"address": address, "card_last4": card}


def _card_gone(engine, req: Dict[str, Any]) -> str:
    """'' when the chosen card is still the one at its index (or no card is used); else the stop text. A card removed
    from Account Setup after the Buy started shifts the list: never pay with whatever card took its place."""
    want = re.sub(r"\D", "", str(req.get("card_last4") or ""))[-4:]
    if len(want) != 4 or str(req.get("payment_method") or "").lower() not in CARD_METHODS:
        return ""
    try:
        cards = engine.available_cards()
    except Exception:  # noqa: BLE001
        return ""
    index = int(req.get("card_index") or 0)
    if 0 <= index < len(cards) and str(cards[index].get("last4") or "")[-4:] == want:
        return ""
    hits = [i for i, c in enumerate(cards) if str(c.get("last4") or "")[-4:] == want and not c.get("test")]
    if len(hits) == 1:
        req["card_index"] = hits[0]  # the same card moved in the list
        return ""
    return (f"The card ending in {want} is not saved on this computer any more (removed from Account Setup → Cards after "
            f"the Buy started). Nothing was ordered on profile {req.get('account')}; choose another card for it.")


def record_unstarted(engine, batch: Dict[str, Any], index: int, account: Any, quantity: int, detail: str,
                     payment_method: str = "") -> None:
    """27 Dec 2026 (H9 F8): an order the app refused before opening the store (e.g. the chosen card was removed from
    Account Setup after Buy) still gets its FAILED bulk row with the reason. Never raises."""
    detail = str(detail or "")
    try:
        _save_job(batch)  # parent row first (bulk_items.job_id is a foreign key)
        _ensure_items(batch, [{"_index": index, "account": account, "quantity": quantity}])
        _set_item(batch["id"], index, status="FAILED", detail=detail[:500])
    except Exception:  # noqa: BLE001
        pass
    batch.setdefault("results", []).append({
        "index": index, "account": account, "quantity": quantity, "status": "not_started", "state": "FAILED",
        "detail": detail, "time": _now(),
        **outcome_fields(detail, "FAILED", payment_method or batch.get("payment_method") or "")})


def _signed_out_detail(engine, req: Dict[str, Any], detail: str) -> str:
    """The order's detail, saying 'sign in again' when the profile was signed out during its checkout."""
    if not detail or not SIGNED_OUT_MID.search(detail) or "sign in again" in detail.lower():
        return detail
    store = str(getattr(engine, "brand", "") or "the store")
    return (f"Profile {req.get('account')} is not signed in on {store} any more (signed out during checkout): sign in "
            f"again in Account Setup. Nothing was ordered on this profile. ({detail[:220]})")


def _unpaid_detail(engine, detail: str) -> Dict[str, Any]:
    """{'unpaid_store_order': {...}, 'detail': ...} when the store kept an unpaid order (vivo / OPPO / Mi), else {}."""
    ctx = getattr(engine, "run_context", None) or {}
    got = ctx.get("unpaid_store_order")
    if not isinstance(got, dict):
        try:
            from unified_automation import unpaid_store_order
            got = unpaid_store_order(engine, str((getattr(engine, "state", {}) or {}).get("status") or ""), detail)
        except Exception:  # noqa: BLE001
            got = None
    if not isinstance(got, dict):
        return {}
    store = str(got.get("store") or getattr(engine, "brand", "") or "the store")
    notice = f"Unpaid order left on {store}{' (' + str(got['order_id']) + ')' if got.get('order_id') else ''}; it closes by itself."
    return {"unpaid_store_order": {"order_id": str(got.get("order_id") or ""), "store": store},
            "detail": detail if "unpaid order left on" in detail.lower() else f"{notice} {detail}".strip()}


def _order_exists_before_payment(engine) -> bool:
    """vivo / OPPO / Mi create the order before payment (unified_automation.UNPAID_ORDER_STORES), or the run said the
    store kept an unpaid order (run_context['unpaid_store_order'])."""
    if _store_kept_unpaid_order(engine):
        return True
    try:
        from unified_automation import UNPAID_ORDER_STORES
    except Exception:  # noqa: BLE001
        UNPAID_ORDER_STORES = {"vivo", "oppo", "xiaomi", "mi"}
    return str(getattr(engine, "brand", "") or "").lower().replace(" ", "") in UNPAID_ORDER_STORES


def _unpaid_marker(engine) -> Dict[str, str]:
    ctx = getattr(engine, "run_context", None) or {}
    got = ctx.get("unpaid_store_order") if isinstance(ctx.get("unpaid_store_order"), dict) else {}
    upi = (getattr(engine, "state", {}) or {}).get("upi") or {}
    return {"order_id": str(got.get("order_id") or upi.get("order_id") or ""),
            "store": str(got.get("store") or getattr(engine, "brand", "") or "the store")}


def _unpaid_after_payment(engine, detail: str) -> str:
    """The unit's detail with the unpaid-order notice in front (bulk_fill.UNPAID_LEFT / BRAND_FINAL read it)."""
    if "unpaid order left on" in str(detail or "").lower():
        return detail
    got = _unpaid_marker(engine)
    notice = (f"Unpaid order left on {got['store']}{' (' + got['order_id'] + ')' if got['order_id'] else ''}; it closes "
              "by itself. This profile is not tried again.")
    return f"{notice} {detail or ''}".strip()


def _ensure_items(batch: Dict[str, Any], order_reqs: List[Dict[str, Any]]) -> None:
    db = _db()
    with db.transaction() as conn:
        for req in order_reqs:
            conn.execute("INSERT OR IGNORE INTO bulk_items (job_id, idx, account, quantity, status, idempotency_key, updated_at)"
                         " VALUES (?,?,?,?,?,?,?)",
                         (batch["id"], req["_index"], req["account"], req["quantity"], "PENDING",
                          f"{batch['id']}:{req['_index']}", _now()))


def _set_item(job_id: str, idx: int, **fields) -> None:
    db = _db()
    fields["updated_at"] = _now()
    with db.transaction() as conn:
        conn.execute(f"UPDATE bulk_items SET {', '.join(f'{k} = ?' for k in fields)} WHERE job_id = ? AND idx = ?",
                     list(fields.values()) + [job_id, idx])


def items(job_id: str) -> List[Dict[str, Any]]:
    with _db().connection() as conn:
        return [dict(r) for r in conn.execute("SELECT * FROM bulk_items WHERE job_id = ? ORDER BY idx", (job_id,))]


def _item(job_id: str, idx: int) -> Optional[Dict[str, Any]]:
    with _db().connection() as conn:
        r = conn.execute("SELECT * FROM bulk_items WHERE job_id = ? AND idx = ?", (job_id, idx)).fetchone()
    return dict(r) if r else None


def _confirmed_in_order_log(tag: str) -> Optional[Dict[str, Any]]:
    with _db().connection() as conn:
        r = conn.execute("SELECT recorded_at, order_id FROM orders WHERE batch = ? AND status = 'Confirmed' ORDER BY id DESC LIMIT 1",
                         (tag,)).fetchone()
    return dict(r) if r else None


def list_jobs(store: str, limit: int = 20) -> List[Dict[str, Any]]:
    with _db().connection() as conn:
        rows = conn.execute("SELECT id, store, product_name, total_units, units_per_order, payment_method, status, message,"
                            " created_at, finished_at FROM bulk_jobs WHERE store = ? ORDER BY created_at DESC LIMIT ?",
                            (store, limit)).fetchall()
    return [dict(r) for r in rows]


# ---------------------------------------------------------------------------
# execution
# ---------------------------------------------------------------------------

def run_one_order(engine, brand_key: str, req: Dict[str, Any], batch_tag: str) -> str:
    """Run one real checkout synchronously and return the engine's final status."""
    from unified_automation import begin_run, pipeline_call

    if not begin_run(engine, req, batch=batch_tag):
        return "busy"
    target_fn, args = pipeline_call(engine, brand_key, req)
    target_fn(*args)  # pipelines finish via finish_flow / handle_pipeline_error
    with engine.lock:
        return engine.state.get("status", "error")


def verify_unconfirmed(engine, req: Dict[str, Any]):
    """The final click may have happened (REQUIRES_REVIEW): read the store's My Orders in a second tab.
    Returns ('confirmed', order_id) for a NEW order of this product, else ('unknown', '') - the unit stays held for a
    person. 27 Dec 2026 (edge-case review R1-4 / C1, P0): this used to return ('not_placed', '') when the reader found
    nothing new, and fill mode then ordered AGAIN. But the readers return None both for "unreadable" (their errors are
    swallowed) and for "not listed yet" (My Orders lists a new order late), and a newest matching order that the app
    already knows may just be the previous order of the same item. None of that proves nothing was placed, so the app
    never concludes 'not placed' by itself any more."""
    driver = getattr(engine, "driver", None)
    if driver is None:
        return "unknown", ""
    try:
        from payment_systems import get_payment_system
        from order_log import read_orders
        reader = getattr(get_payment_system(engine.brand), "_latest_order_id", None)
        if reader is None:
            return "unknown", ""
        known = {str(r.get("order_id") or "") for r in read_orders() if r.get("order_id")}
        original = driver.current_window_handle
        driver.switch_to.new_window("tab")
        try:
            order_id = str(reader(driver, req.get("product_name", "")) or "")
        finally:
            try:
                driver.close()
            finally:
                driver.switch_to.window(original)
        if order_id and order_id not in known:
            # 17 Dec 2026 13:14: the row may still be 'Payment pending' (card/net banking); the caller decides.
            engine.log(f"{engine.brand} My Orders shows the new order {order_id}.", "SUCCESS")
            return "confirmed", order_id
        engine.log(f"{engine.brand} My Orders shows no new order for this product yet (it may be listed late, or the page "
                   "could not be read): the order is held for review, not placed again.", "WARNING")
        return "unknown", ""
    except Exception as exc:  # noqa: BLE001
        engine.log(f"Could not read {engine.brand} My Orders to settle the unconfirmed order: {str(exc)[:100]}", "WARNING")
        return "unknown", ""


def _update_order_row(engine, changes: Dict[str, Any]) -> None:
    """Keep the Orders table in step with what the app found on the store (never raises)."""
    try:
        from order_log import update_order
        ctx = getattr(engine, "run_context", None) or {}
        if ctx.get("recorded_at"):
            update_order(ctx["recorded_at"], engine.brand, changes)
    except Exception as exc:  # noqa: BLE001
        engine.log(f"Could not update the Orders row: {str(exc)[:100]}", "WARNING")


def _release_engine(engine, status: str) -> None:
    """A run that ended at 'awaiting_confirmation' must not keep the engine 'active' (16 Dec 2026: it blocked a cancel)."""
    try:
        with engine.lock:
            if engine.state.get("status") in ("awaiting_confirmation",):
                engine.state["status"] = status
                engine.state["upi_qr_active"] = False
    except Exception:  # noqa: BLE001
        pass


def _watch_approval(engine, job_id: str, idx: int, done: threading.Event, rehearse: Optional[Dict[str, Any]] = None) -> None:
    """While one order runs: mirror its approval stages into the unit's state. In a rehearsal the order is stopped at
    its final step (never approved), so the batch can go on to the next order / account without placing anything."""
    seen_pending = False
    while not done.wait(0.5):
        with engine.lock:
            pending = engine.state.get("final_pending")
        if pending and not seen_pending:
            seen_pending = True
            _set_item(job_id, idx, status="AWAITING_APPROVAL", detail=f"{pending.get('label', '')} · {pending.get('total', '')}")
            if rehearse is not None and not getattr(engine, "final_approved", False):
                rehearse["seen"] = {"label": pending.get("label", ""), "total": pending.get("total", "")}
                try:  # 18 Dec 2026: the run's own row is then 'Rehearsed' (handle_pipeline_error), not 'Stopped'
                    if isinstance(getattr(engine, "run_context", None), dict):
                        engine.run_context["rehearsal_reached"] = dict(rehearse["seen"])
                except Exception:  # noqa: BLE001
                    pass
                rehearse["evidence"] = _save_evidence(engine, job_id, idx)
                engine.log(f"Rehearsal: order reached '{pending.get('label', '')[:40]}' ({pending.get('total', '')}); "
                           "stopping it here, nothing is submitted.", "ACTION")
                engine.cancel_event.set()  # the approval guard raises: the final click never happens
                return
        if seen_pending and not pending and getattr(engine, "final_approved", False):
            _set_item(job_id, idx, status="APPROVED")
            return


# upi_watch states the bulk run handles itself: still waiting, or already answered (paid / not paid / unknown)
UPI_WATCH_RESULTS = ("waiting", "paid", "failed", "expired", "unknown")


def _evidence_root() -> Path:
    """<data root>/evidence (SALEFOX_EVIDENCE_DIR overrides); never a folder outside the data root."""
    _db()  # puts the backend folder (app_paths) on sys.path
    import app_paths
    return app_paths.evidence_root()


def _save_evidence(engine, job_id: str, idx: int) -> str:
    """Screenshot of the store's own final-step page (what a person would approve), kept locally as proof."""
    try:
        driver = getattr(engine, "driver", None)
        if driver is None:
            return ""
        folder = _evidence_root() / time.strftime("%Y-%m-%d")
        folder.mkdir(parents=True, exist_ok=True)
        account = engine.state.get("account")
        name = f"{time.strftime('%H%M%S')}_{engine.brand.lower().replace(' ', '-')}_{job_id}_order{idx}_profile{account}.png"
        driver.save_screenshot(str(folder / name))
        return str(folder / name)
    except Exception:
        return ""


def _final_pressed(engine) -> bool:
    try:
        from payment_systems.base_payment import final_pressed
        return final_pressed(engine)
    except Exception:  # noqa: BLE001
        return bool(getattr(engine, "final_approved", False))


def _store_kept_unpaid_order(engine) -> bool:
    ctx = getattr(engine, "run_context", None) or {}
    return isinstance(ctx.get("unpaid_store_order"), dict)


def _classify(engine, status: str, stop_requested: bool, paused: bool) -> str:
    # 27 Dec 2026 (review R2 #7 / C8): a final press made with the approval pause switched off counts like an approval
    # (run_context['final_pressed'], base_payment.note_final_press): an error after it is never retried automatically.
    approved = _final_pressed(engine)
    if status == "completed":
        return "CONFIRMED"
    if status in ("awaiting_upi_qr", "awaiting_bank"):
        return "SUBMITTED"  # payment step handed to the person; confirmation comes from tracking
    if status in ("cancelled", "stopped") or stop_requested:
        if approved:
            return "REQUIRES_REVIEW"
        return "PENDING" if paused and not stop_requested else "CANCELLED"
    if approved and status == "error" and _store_refused_account_at_final(engine):
        # 24 Dec 2026 17:21 live (vivo profile 1): 'Maximum order limit reached on this account. Please use another
        # account.' right after 'Place order': the store itself refused THIS account and stayed on its order page (no
        # payment page, no order number), so the next profile may take the order.
        return "FAILED"
    if approved and status == "error" and _store_kept_unpaid_order(engine):
        # 27 Dec 2026 (review R4-F5): the store itself said an unpaid order was left (vivo / OPPO / Mi / the
        # unpaid_store_order contract): the outcome is known, so the unit FAILS with "unpaid order left on <store>" and
        # bulk moves to the NEXT profile; this profile is never tried again (run_batch / bulk_fill skip every retry,
        # card switch and re-queue for it). Before, an approved press always held the whole batch for review.
        return "FAILED"
    if approved or status == "awaiting_confirmation":
        return "REQUIRES_REVIEW"  # final click may have happened: never retry automatically
    return "FAILED"


def _store_refused_account_at_final(engine) -> bool:
    try:
        from payment_systems.brand_payment import ACCOUNT_ORDER_LIMIT_RX
    except Exception:  # noqa: BLE001
        return False
    text = str((getattr(engine, "state", {}) or {}).get("error") or "")
    return "refused at 'place_order'" in text and bool(ACCOUNT_ORDER_LIMIT_RX.search(text))


def run_batch(
    engine,
    brand_key: str,
    batch: Dict[str, Any],
    order_reqs: List[Dict[str, Any]],
    run_order: Callable[..., str] = run_one_order,
    sleep: Callable[[float], None] = time.sleep,
) -> Dict[str, Any]:
    """Execute the planned orders one by one. Mutates and returns `batch` (the shared status dict)."""
    stop_event: threading.Event = batch["_stop"]
    pause_event: threading.Event = batch.setdefault("_pause", threading.Event())
    try:
        _save_job(batch)  # parent row first (bulk_items.job_id is a foreign key)
        _ensure_items(batch, order_reqs)
        for position, req in enumerate(order_reqs):
            idx = req["_index"]
            tag = f"{batch['id']} {idx}/{batch['orders_planned']}"
            existing = _item(batch["id"], idx)
            if existing and existing["status"] in FINAL_STATES | {"SUBMITTED"}:
                if existing["status"] == "CONFIRMED":
                    batch["orders_done"] += 1
                    batch["units_done"] += req["quantity"]
                continue  # idempotency: a unit that already reached a final state is never placed again
            done_before = _confirmed_in_order_log(tag)
            if done_before:  # reconciliation: the order log already has this unit confirmed
                _set_item(batch["id"], idx, status="CONFIRMED", order_recorded_at=done_before["recorded_at"],
                          order_id=done_before.get("order_id") or "", detail="found confirmed in the order log")
                batch["orders_done"] += 1
                batch["units_done"] += req["quantity"]
                continue
            while pause_event.is_set() and not stop_event.is_set():
                batch.update(status="paused", message=f"Paused before order {idx}. Resume to continue.")
                sleep(0.5)
            if stop_event.is_set():
                batch.update(status="stopped", message="Stopped by user before the next order.")
                _cancel_rest(batch, order_reqs[position:])
                return batch
            batch["status"] = "running"
            attempts = (existing or {}).get("attempts", 0)
            if int(req.get("account") or 0) in (batch.get("_no_retry_profiles") or set()):
                # 27 Dec 2026: this profile left an unpaid / possibly pending order earlier in this batch: never used again
                skip = (f"Profile {req['account']} left an unpaid order on {getattr(engine, 'brand', '') or 'the store'} "
                        "earlier in this batch (check its My Orders), so it is not used again. Nothing was ordered on it.")
                _set_item(batch["id"], idx, status="FAILED", detail=skip[:500])
                batch["results"].append({"index": idx, "account": req["account"], "quantity": req["quantity"],
                                         "status": "skipped", "state": "FAILED", "detail": skip, "time": _now(),
                                         **outcome_fields(skip, "FAILED", req.get("payment_method") or batch.get("payment_method"))})
                continue
            gone = _card_gone(engine, req)  # (also follows the same card to its new place in the list)
            choice = order_choice(engine, {**req, **(batch.get("_card_override") or {})})
            batch.setdefault("order_choices", {})[str(idx)] = choice
            if gone:
                # nothing was opened on the store: this order fails, the next orders go on
                _set_item(batch["id"], idx, status="FAILED", detail=gone[:500])
                batch["results"].append({"index": idx, "account": req["account"], "quantity": req["quantity"],
                                         "status": "error", "state": "FAILED", "detail": gone, "time": _now(), **choice,
                                         **outcome_fields(gone, "FAILED", req.get("payment_method") or batch.get("payment_method"))})
                engine.log(f"Bulk {batch['id']}: {gone}", "WARNING")
                continue
            while True:
                attempts += 1
                batch["current"] = {"index": idx, "account": req["account"], "quantity": req["quantity"], "attempt": attempts}
                if batch.get("fill"):  # one-box Buy / fill: the number of orders is not planned up front
                    left = batch["fill"].get("remaining", batch.get("total_units"))
                    batch["message"] = (f"Profile {req['account']}: trying {req['quantity']} unit(s) "
                                        f"({batch.get('total_units', 0) - (left or 0)} of {batch.get('total_units')} done).")
                else:
                    batch["message"] = f"Placing order {idx} of {batch['orders_planned']} (profile {req['account']}, qty {req['quantity']})."
                _set_item(batch["id"], idx, status="PREPARING", attempts=attempts)
                engine.final_approved = False
                done = threading.Event()
                rehearse = {} if batch.get("rehearsal") else None
                watcher = _Thread(target=_watch_approval, args=(engine, batch["id"], idx, done, rehearse), daemon=True)
                watcher.start()
                try:
                    status = run_order(engine, brand_key, {**{k: v for k, v in req.items() if not k.startswith("_")},
                                                           "rehearsal": bool(batch.get("rehearsal")),
                                                           **(batch.get("_card_override") or {})}, tag)
                finally:
                    done.set()
                notification = engine.state.get("notification") or {}
                detail = notification.get("reason") or engine.state.get("error") or ""
                # 27 Dec 2026 (H9 F12): never raw Selenium text on a bulk row / in the window (the engine already words
                # its own failures; this catches any other path). No 'nothing was ordered' claim here: unknown.
                detail = outcomes().plain_browser_error(detail, getattr(engine, "brand", ""), nothing_ordered=False)
                state = _classify(engine, status, stop_event.is_set(), pause_event.is_set())
                unpaid = _unpaid_detail(engine, detail) if state not in ("CONFIRMED", "SUBMITTED", "REHEARSED") else {}
                detail = unpaid.get("detail", detail)
                if state == "FAILED":
                    detail = _signed_out_detail(engine, req, detail)
                if rehearse is not None and rehearse.get("seen") and not getattr(engine, "final_approved", False):
                    seen = rehearse["seen"]
                    state = "REHEARSED"
                    detail = (f"Rehearsal: profile {req['account']} reached '{seen['label']}' ({seen['total']}); "
                              "stopped there, nothing was ordered."
                              + (f" Evidence: {Path(rehearse['evidence']).name}" if rehearse.get("evidence") else ""))
                if (notification.get("status") == "Rehearsal passed" and status == "cancelled" and batch.get("rehearsal")
                        and state != "REHEARSED" and not getattr(engine, "final_approved", False)):
                    # 27 Dec 2026 (FC): a Test-only run that stopped on purpose before saving the store's address form
                    state, detail = "REHEARSED", notification.get("reason") or detail
                if notification.get("status") == "Card check passed" and status == "cancelled":
                    # 10 Dec 2026: card checks stopped the batch after order 1 ("ended as 'cancelled'"): reaching the card
                    # form IS this mode's final step, so it counts like a rehearsed order and the next profile runs.
                    state = "REHEARSED"
                    detail = (f"Card check: profile {req['account']} reached the store's card form; nothing was typed "
                              "or ordered.")
                if state == "FAILED" and not stop_event.is_set():
                    refusal = card_refused(engine, batch, req, detail)
                    if refusal and refusal["switched"] and unpaid:
                        # 27 Dec 2026 (review R4-F1): the store kept an unpaid order on THIS profile: the next card
                        # serves the next profile, never this one again (a second order would be placed here)
                        refusal = None
                    if refusal and refusal["switched"]:
                        # the bank refused this card: the same unit again at once with the next card (nothing was paid)
                        _set_item(batch["id"], idx, status="PENDING", detail=refusal["message"][:500])
                        batch["message"] = refusal["message"]
                        continue
                # 17 Dec 2026 (bug #10): in fill mode the fill loop retries a glitch itself, so the runner retries once
                # (10 s) instead of twice (10 s + 30 s): a hopeless unit costs ~20 s, not ~80 s
                if (state == "FAILED" and not unpaid and attempts <= int(batch.get("max_retries", MAX_RETRIES))
                        and is_recoverable(detail) and not stop_event.is_set()):
                    wait = RETRY_BACKOFF[min(attempts - 1, len(RETRY_BACKOFF) - 1)]
                    _set_item(batch["id"], idx, status="PENDING", detail=f"retry in {wait:.0f}s after: {detail[:200]}")
                    batch["message"] = f"Order {idx}: recoverable error, retrying in {wait:.0f}s (attempt {attempts + 1})."
                    waited = 0.0
                    while waited < wait and not stop_event.is_set():
                        sleep(0.5)
                        waited += 0.5
                    continue
                break
            confirmed = _confirmed_in_order_log(tag) if state == "CONFIRMED" else None
            if state == "FAILED" and UNPAID_TEXT_RE.search(detail or ""):
                batch.setdefault("_no_retry_profiles", set()).add(int(req.get("account") or 0))
            _set_item(batch["id"], idx, status=state, detail=detail[:500],
                      order_recorded_at=(confirmed or {}).get("recorded_at"), order_id=(confirmed or {}).get("order_id"))
            batch["results"].append({"index": idx, "account": req["account"], "quantity": req["quantity"],
                                     "status": status, "state": state, "detail": detail, "time": _now(), **choice,
                                     **({"unpaid_store_order": unpaid["unpaid_store_order"]} if unpaid else {}),
                                     **outcome_fields(detail, state, req.get("payment_method") or batch.get("payment_method"))})
            batch["current"] = None
            if state == "PENDING" and pause_event.is_set():  # stopped while paused before submission: redo later
                batch.update(status="paused", message=f"Paused; order {idx} was not submitted and will run on resume.")
                _save_job(batch)
                while pause_event.is_set() and not stop_event.is_set():
                    sleep(0.5)
                if stop_event.is_set():
                    batch.update(status="stopped", message="Stopped by user.")
                    _cancel_rest(batch, order_reqs[position:])
                    return batch
                return run_batch(engine, brand_key, batch, order_reqs[position:], run_order, sleep)
            # 27 Dec 2026 (Windows CI race): also when the watcher has ALREADY answered (paid / not paid / unknown) by
            # the time the order returns; that used to fall through to the generic 'submitted: Resume' pause below.
            # upi is per run (begin_run sets it to None), so a value here belongs to this order. 'stopped' (the watch
            # ended without a result) keeps the old path.
            if state == "SUBMITTED" and not stop_event.is_set() and \
                    (engine.state.get("upi") or {}).get("state") in UPI_WATCH_RESULTS:
                # UPI QR: the QR is shown in our window and the store page is watched (upi_watch). Paid -> CONFIRMED and
                # the batch goes on by itself; not paid -> the unit is FAILED (nothing ordered) and the batch pauses.
                # 24 Dec 2026: net banking is a log-in at the bank in the live view (no dashboard OTP box; the app never
                # types bank details). Only cards are told to use the Bank OTP box.
                upi_now = engine.state.get("upi") or {}
                kind = upi_now.get("kind", "upi")
                method = str(req.get("payment_method") or "").strip().lower()
                netbanking = upi_now.get("method") == "netbanking" or method in ("netbanking", "net banking", "net_banking", "nb")
                still_waiting = upi_now.get("state") == "waiting"  # else the result is handled below at once
                if still_waiting:
                    _set_item(batch["id"], idx, status="SUBMITTED", detail=(
                        "UPI QR on screen: waiting for the payment." if method == "upi" else
                        "Bank page open in the live view: log in at your bank there (the app never types bank details)."
                        if netbanking else "Card submitted: waiting for the bank OTP (dashboard box)."))
                    batch["message"] = (f"Order {idx}: scan the UPI QR in this window and pay ({req['quantity']} unit(s))." if kind == "upi"
                                        else f"Order {idx}: log in at your bank in the live view and approve the payment; the app "
                                             f"never types bank details ({req['quantity']} unit(s))." if netbanking
                                        else f"Order {idx}: finish the card payment at your bank (type the bank OTP in the dashboard's "
                                             f"Bank OTP box) ({req['quantity']} unit(s)).")
                    if kind == "bank":
                        # 17 Dec 2026 10:26 (live client order, Flipkart card): the store lists the order on My Orders as soon
                        # as Pay is clicked, before the bank OTP. Until the watcher reports 'paid' the row is payment pending
                        # (never 'Confirmed'); upi_watch._finish then writes Confirmed / Not placed / Payment pending.
                        _update_order_row(engine, {"status": "Payment pending",
                                                   "status_title": "Awaiting bank login" if netbanking else "Awaiting bank OTP",
                                                   "details": ("Pay was approved and clicked; the bank step is not finished yet. "
                                                               + ("Log in at your bank in the live view (the app never types bank "
                                                                  "details)." if netbanking
                                                                  else "Type the bank OTP in the dashboard's Bank OTP box.")
                                                               + " The order is confirmed only once the payment succeeds.")})
                    _save_job(batch)
                # 17 Dec 2026 (self-healing audit): this wait had no deadline of its own; if the payment watcher died the
                # batch sat 'running' until someone pressed Stop. Bound it by the watcher's own deadline + 90 s.
                started_wait = time.time()
                while not stop_event.is_set() and (engine.state.get("upi") or {}).get("state") == "waiting":
                    upi_now = engine.state.get("upi") or {}
                    limit = float(upi_now.get("deadline") or (float(upi_now.get("since") or started_wait) + 900)) + 90
                    if time.time() > limit:
                        with engine.lock:
                            upi_now = dict(engine.state.get("upi") or {})
                            upi_now.update(state="unknown", detail=(
                                "The payment watch stopped answering after its time limit; the store may or may not have "
                                "taken the payment. Check the store's My Orders (held for review, not retried)."))
                            engine.state["upi"] = upi_now
                        engine.log(f"Bulk {batch['id']}: order {idx}: the payment watch ended without an answer; held for review.",
                                   "WARNING")
                        break
                    sleep(0.5)
                upi = engine.state.get("upi") or {}
                if upi.get("state") == "unknown" and not stop_event.is_set():
                    _set_item(batch["id"], idx, status="REQUIRES_REVIEW", detail=upi.get("detail", "")[:500])
                    pause_event.set()
                    batch.update(status="paused", message=(f"Order {idx}: the payment result is unknown ({upi.get('detail', '')[:140]}) "
                                                           "Check the store, then Resume for the next order, or Cancel bulk."))
                    _save_job(batch)
                    while pause_event.is_set() and not stop_event.is_set():
                        sleep(0.5)
                    if stop_event.is_set():
                        batch.update(status="stopped", message=f"Stopped by user at order {idx} (payment result unknown).")
                        _cancel_rest(batch, order_reqs[position + 1:])
                        return batch
                    batch.update(status="running", message=f"Resumed after order {idx}.")
                    _save_job(batch)
                    continue
                if upi.get("state") == "paid":
                    _set_item(batch["id"], idx, status="CONFIRMED", detail=upi.get("detail", "UPI paid.")[:500],
                              order_id=upi.get("order_id") or None)
                    batch["results"][-1].update(state="CONFIRMED", detail=upi.get("detail", "UPI paid."),
                                                **outcome_fields(upi.get("detail", ""), "CONFIRMED", req.get("payment_method")))
                    batch["orders_done"] += 1
                    batch["units_done"] += req["quantity"]
                    batch["message"] = f"Order {idx} paid{' · ' + upi['order_id'] if upi.get('order_id') else ''}; next order."
                    _save_job(batch)
                    continue
                refusal = None if stop_event.is_set() else card_refused(engine, batch, req, upi.get("detail", ""))
                if refusal:
                    # 18 Dec 2026: the bank refused the CARD after the OTP: never this card again in this batch
                    _set_item(batch["id"], idx, status="FAILED", detail=f"{upi.get('detail', '')} {refusal['message']}"[:500])
                    batch["results"][-1].update(state="FAILED", detail=upi.get("detail", ""),
                                                **outcome_fields(upi.get("detail", ""), "FAILED", req.get("payment_method")))
                    if refusal["switched"] and _order_exists_before_payment(engine):
                        # 27 Dec 2026 (review R4-F1 a): on vivo / OPPO / Mi the order already exists once the payment
                        # page opened; re-queueing the SAME profile with the next card placed a second order there.
                        # The unit ends with the unpaid order noted; the next card serves the next orders / profiles.
                        unpaid_note = _unpaid_after_payment(engine, upi.get("detail", ""))
                        _set_item(batch["id"], idx, status="FAILED", detail=unpaid_note[:500])
                        batch.setdefault("_no_retry_profiles", set()).add(int(req.get("account") or 0))
                        batch["results"][-1].update(state="FAILED", detail=unpaid_note,
                                                    unpaid_store_order=_unpaid_marker(engine),
                                                    **outcome_fields(unpaid_note, "FAILED", req.get("payment_method")))
                        batch.update(status="running", message=f"{refusal['message']} {unpaid_note[:160]}")
                        _save_job(batch)
                        continue
                    if refusal["switched"]:
                        order_reqs.append(req)  # the same unit again (nothing was paid), with the next card
                        batch.update(status="running", message=refusal["message"])
                        _save_job(batch)
                        continue
                    batch.update(status="failed", message=f"{refusal['message']} ({units_text(batch)}.)")
                    return batch  # the units left stay PENDING: Resume with another card places them
                if not stop_event.is_set():
                    not_paid = upi.get("detail", "UPI payment not completed.")
                    if _order_exists_before_payment(engine):
                        # 27 Dec 2026 (review R4-F1 b): "the bank page has timed out. Nothing was paid." on vivo / OPPO /
                        # Mi leaves the store's unpaid order: say so, so the fill loop never glitch-retries this profile
                        not_paid = _unpaid_after_payment(engine, not_paid)
                        batch["results"][-1].update(state="FAILED", detail=not_paid, unpaid_store_order=_unpaid_marker(engine))
                    else:
                        # 27 Dec 2026 (coordinator decision): a marketplace QR / bank wait that expired after the final
                        # press may still have a pending order on the store (Amazon / Flipkart create one at that press).
                        # The result is unknown: "check My Orders", and this profile is never tried again (the words
                        # below are bulk_fill.UNPAID_LEFT / BRAND_FINAL ones: no glitch retry, next profile).
                        store = str(getattr(engine, "brand", "") or "the store")
                        not_paid = (f"{not_paid} The payment step was reached, so an unpaid order may exist on {store}: "
                                    f"check {store}'s My Orders before ordering again. This profile is not tried again.")
                        batch["results"][-1].update(state="FAILED", detail=not_paid)
                    _set_item(batch["id"], idx, status="FAILED", detail=not_paid[:500])
                    batch.setdefault("_no_retry_profiles", set()).add(int(req.get("account") or 0))
                    pause_event.set()
                    batch.update(status="paused", message=(f"Order {idx} was not paid ({upi.get('detail', '')[:140]}). "
                                                           "Resume to go on with the next order, or Cancel bulk."))
                    _save_job(batch)
                    while pause_event.is_set() and not stop_event.is_set():
                        sleep(0.5)
                if stop_event.is_set():
                    batch.update(status="stopped", message=f"Stopped by user at order {idx} (UPI payment step).")
                    _cancel_rest(batch, order_reqs[position + 1:])
                    return batch
                batch.update(status="running", message=f"Resumed after order {idx}.")
                _save_job(batch)
                continue
            if state == "SUBMITTED" and not stop_event.is_set():
                # UPI / bank: the store's QR or bank page is on screen; a person pays it. Bulk waits here instead of
                # ending as "failed" (it did on 8 Dec 2026), and goes on with the next order when the person resumes.
                # 18 Dec 2026 (report A #7): submitted but not paid is not 'done': counted as awaiting payment
                batch["orders_awaiting_payment"] = batch.get("orders_awaiting_payment", 0) + 1
                batch["units_awaiting_payment"] = batch.get("units_awaiting_payment", 0) + req["quantity"]
                pause_event.set()
                batch.update(status="paused", message=(
                    f"Order {idx} is at the payment step ({detail[:120]}). Pay it (scan the QR in the live view), "
                    "then press Resume for the next order, or Cancel bulk."))
                _save_job(batch)
                engine.log(f"Bulk {batch['id']}: order {idx} waits for payment. Press Resume after paying.", "HANDOFF")
                while pause_event.is_set() and not stop_event.is_set():
                    sleep(0.5)
                if stop_event.is_set():
                    batch.update(status="stopped", message=f"Stopped by user after order {idx} (payment step).")
                    _cancel_rest(batch, order_reqs[position + 1:])
                    return batch
                batch.update(status="running", message=f"Resumed after order {idx}.")
                _save_job(batch)
                continue
            if state == "REHEARSED":
                batch["rehearsed"] = batch.get("rehearsed", 0) + 1
                batch["message"] = f"Rehearsal: {batch['rehearsed']} of {batch['orders_planned']} orders reached their final step."
                _save_job(batch)
                if stop_event.is_set():
                    batch.update(status="stopped", message=f"Stopped by user after rehearsing order {idx}.")
                    _cancel_rest(batch, order_reqs[position + 1:])
                    return batch
                continue
            if state != "CONFIRMED":
                if stop_event.is_set():
                    batch.update(status="stopped", message=f"Stopped by user during order {idx}.")
                    _cancel_rest(batch, order_reqs[position + 1:])
                elif state == "REQUIRES_REVIEW" and unpaid and "may exist" not in (detail or "").lower():
                    # 27 Dec 2026 (H9 F13): the store itself said its order exists UNPAID (vivo / OPPO / Mi, said in words
                    # only, so _classify held it for review). The window said "may have been submitted ... My Orders
                    # could not be read" while the row said "Unpaid order left on vivo"; and reading My Orders here could
                    # take that unpaid order for a confirmed one. The sentence now says what the row says.
                    got = unpaid.get("unpaid_store_order") or {}
                    store = got.get("store") or getattr(engine, "brand", "") or "the store"
                    oid = f" ({got['order_id']})" if got.get("order_id") else ""
                    batch.update(status="requires_review", message=(
                        f"Unpaid order left on {store}{oid} (order {idx}); nothing was paid and it closes by itself. "
                        f"Check {store}'s My Orders (pay it there or let it lapse), then mark it on the Bulk panel. "
                        "No further orders were placed."))
                    _release_engine(engine, "error")
                elif state == "REQUIRES_REVIEW":
                    # 16 Dec 2026 18:27 (Flow 1, Flipkart profile 4): the final step was reached but not confirmed; the
                    # whole batch stopped and the engine stayed 'awaiting_confirmation' (it even refused a cancel later).
                    # Check the store's My Orders first; only an unreadable store still needs a person.
                    verdict, order_id = verify_unconfirmed(engine, req)
                    prepaid = str(req.get("payment_method") or "").lower() in ("cards", "card", "netbanking", "emi")
                    if verdict == "confirmed" and prepaid:
                        # 17 Dec 2026 10:26 (live client order): a card order sits in My Orders BEFORE the bank OTP is
                        # entered; the dashboard said 'Confirmed' for an unpaid order. Prepaid orders found this way
                        # are payment pending until tracking reads the store's own words.
                        note = (f"order {order_id} is on {engine.brand} My Orders but the bank step was not finished "
                                "through the app: payment pending (tracking rechecks the store).")
                        _set_item(batch["id"], idx, status="SUBMITTED", order_id=order_id, detail=note)
                        batch["results"][-1].update(state="SUBMITTED", detail=note,
                                                    **outcome_fields(note, "SUBMITTED", req.get("payment_method")))
                        _update_order_row(engine, {"status": "Payment pending", "status_title": "Payment pending (bank step not finished)",
                                                   "order_id": order_id, "details": note})
                        _release_engine(engine, "completed")
                        batch["orders_awaiting_payment"] = batch.get("orders_awaiting_payment", 0) + 1
                        batch["units_awaiting_payment"] = batch.get("units_awaiting_payment", 0) + req["quantity"]
                        batch["message"] = f"Order {idx}: on the store as {order_id}, payment pending; next order."
                        _save_job(batch)
                        continue
                    if verdict == "confirmed":
                        note = f"confirmed on {engine.brand} My Orders by the app ({order_id})"
                        _set_item(batch["id"], idx, status="CONFIRMED", order_id=order_id, detail=note)
                        batch["results"][-1].update(state="CONFIRMED", detail=note,
                                                    **outcome_fields(note, "CONFIRMED", req.get("payment_method")))
                        _update_order_row(engine, {"status": "Confirmed", "status_title": "Order confirmed (checked on My Orders)",
                                                   "order_id": order_id, "details": f"Final step reached; {note}."})
                        _release_engine(engine, "completed")
                        batch["orders_done"] += 1
                        batch["units_done"] += req["quantity"]
                        batch["message"] = f"Order {idx} confirmed on the store ({order_id}); next order."
                        _save_job(batch)
                        continue
                    if verdict == "not_placed":
                        note = (f"the final step was reached but {engine.brand} My Orders shows no new order: nothing was "
                                "placed (checked by the app); next profile.")
                        _set_item(batch["id"], idx, status="FAILED", detail=note[:500])
                        batch["results"][-1].update(state="FAILED", detail=note, **outcome_fields(note, "FAILED"))
                        _update_order_row(engine, {"status": "Not placed", "status_title": "Not placed (checked on My Orders)",
                                                   "details": note})
                        _release_engine(engine, "error")
                        batch.update(status="running", message=f"Order {idx}: not placed (checked on the store). Next order.")
                        _save_job(batch)
                        continue
                    batch.update(status="requires_review",
                                 message=(f"Order {idx} may have been submitted but was not confirmed, and My Orders could "
                                          "not be read. Check the store's My Orders, then mark it on the Bulk panel. "
                                          "No further orders were placed."))
                    _release_engine(engine, "error")
                elif batch.get("_card_stop"):
                    batch.update(status="failed", message=f"{batch['_card_stop']} ({units_text(batch)}.)")
                else:
                    batch.update(status="failed", message=(f"Stopped after order {idx}: it ended as '{status}', not confirmed. "
                                                           "No further orders were placed. Check the browser and the Orders page."
                                                           # 19 Dec 2026: a brand store's refusal is the answer: say it
                                                           + (f" {detail[:300]}" if brand_final(detail) else "")))
                return batch
            batch["orders_done"] += 1
            batch["units_done"] += req["quantity"]
            _save_job(batch)
            if position < len(order_reqs) - 1 and batch["pause_seconds"]:
                waited = 0.0
                while waited < batch["pause_seconds"] and not stop_event.is_set():
                    sleep(0.5)
                    waited += 0.5
        if batch.get("rehearsal"):
            batch.update(status="rehearsed", message=(f"Rehearsal done: {batch.get('rehearsed', 0)} of {batch['orders_planned']} "
                                                      "orders reached their final step on their profiles; nothing was ordered."))
            return batch
        if batch.get("units_awaiting_payment"):
            batch.update(status="completed", message=(
                f"All orders handled: {units_text(batch)}. Units awaiting payment count as placed only once the "
                "payment succeeds (see the Orders page)."))
            return batch
        batch.update(status="completed", message=f"All {batch['orders_done']} orders confirmed ({batch['units_done']} units).")
        return batch
    except Exception as exc:  # never leave a batch "running" forever
        batch.update(status="failed", message=f"Bulk runner error: {exc}", current=None)
        return batch
    finally:
        batch["finished_at"] = _now() if batch["status"] not in ("paused", "running") else batch.get("finished_at")
        try:
            _save_job(batch)
        except Exception:
            pass


def _cancel_rest(batch: Dict[str, Any], reqs: List[Dict[str, Any]]) -> None:
    for req in reqs:
        it = _item(batch["id"], req["_index"])
        if it and it["status"] in ("PENDING", "PREPARING", "AWAITING_APPROVAL"):
            _set_item(batch["id"], req["_index"], status="CANCELLED", detail="cancelled by user")


def new_batch(brand: str, product_name: str, total_units: int, units_per_order: int,
              accounts: List[int], payment_method: str, pause_seconds: float, orders_planned: int,
              request: Optional[Dict[str, Any]] = None, product_url: str = "") -> Dict[str, Any]:
    return {
        "id": "B-" + uuid.uuid4().hex[:6],
        "status": "running",
        "store": brand,
        "product_name": product_name,
        "product_url": product_url,
        "total_units": total_units,
        "units_per_order": units_per_order,
        "accounts": accounts,
        "payment_method": payment_method,
        "pause_seconds": pause_seconds,
        "orders_planned": orders_planned,
        "orders_done": 0,
        "units_done": 0,  # placed / paid only (18 Dec 2026)
        "orders_awaiting_payment": 0,  # submitted at the store's payment step, not paid yet
        "units_awaiting_payment": 0,
        "refused_cards": [],  # cards the bank refused in this batch (never tried again)
        "current": None,
        "results": [],
        "message": "Starting…",
        "started_at": _now(),
        "finished_at": None,
        "_stop": threading.Event(),
        "_pause": threading.Event(),
        "_request": request or {},
    }


def public_view(batch) -> Dict[str, Any]:
    if not batch:
        return {"status": "idle"}
    view = {k: v for k, v in batch.items() if not k.startswith("_")}
    if batch.get("_fill_active") and view.get("status") not in ("running", "paused"):
        # 15 Dec 2026: fill mode runs one order at a time; between two orders the inner run briefly reads "rehearsed" /
        # "completed" / "failed". Until the whole fill batch ends it is still running.
        view["status"] = "running"
    view.setdefault("units_awaiting_payment", 0)
    view.setdefault("orders_awaiting_payment", 0)
    view.setdefault("refused_cards", [])
    choices = batch.get("order_choices") or {}
    try:
        view["items"] = [{**it, **outcome_fields(it.get("detail"), it.get("status"), batch.get("payment_method")),
                          **choices.get(str(it.get("idx")), {})}
                         for it in items(batch["id"])]
    except Exception:
        view["items"] = []
    return view


def recover_interrupted() -> int:
    """At startup: jobs left running/paused by a stopped app become 'paused'; in-flight units are reconciled."""
    db = _db()
    count = 0
    with db.transaction() as conn:
        jobs = conn.execute("SELECT id, orders FROM (SELECT id, total_units AS orders FROM bulk_jobs WHERE status IN ('running', 'paused'))").fetchall()
        for job in jobs:
            for it in conn.execute("SELECT * FROM bulk_items WHERE job_id = ? AND status IN ('PREPARING','AWAITING_APPROVAL','APPROVED','SUBMITTED')",
                                   (job["id"],)).fetchall():
                new = "PENDING" if it["status"] in ("PREPARING", "AWAITING_APPROVAL") else "REQUIRES_REVIEW"
                conn.execute("UPDATE bulk_items SET status = ?, detail = ?, updated_at = ? WHERE id = ?",
                             (new, f"app restarted while {it['status']}", _now(), it["id"]))
            conn.execute("UPDATE bulk_jobs SET status = 'paused', message = ?, updated_at = ? WHERE id = ?",
                         ("Interrupted by an app restart. Check units marked REQUIRES_REVIEW, then resume.", _now(), job["id"]))
            count += 1
    return count


def load_job(job_id: str) -> Optional[Dict[str, Any]]:
    with _db().connection() as conn:
        r = conn.execute("SELECT * FROM bulk_jobs WHERE id = ?", (job_id,)).fetchone()
    return dict(r) if r else None


def check_store_for_item(engine, job_id: str, idx: int) -> Dict[str, Any]:
    """16 Dec 2026 (bug #2): a unit left REQUIRES_REVIEW (crash / unclear final click) is settled by reading the store's
    My Orders on that unit's own profile instead of a person looking. 'unknown' (store not readable) changes nothing:
    the unit stays held, so it is never bought twice."""
    it = _item(job_id, idx)
    if not it:
        raise KeyError("No such bulk unit.")
    if it["status"] not in ("REQUIRES_REVIEW", "SUBMITTED"):
        raise ValueError(f"Unit {idx} is {it['status']}; only units needing review can be checked.")
    job = load_job(job_id) or {}
    engine.launch_browser(int(it.get("account") or 1))
    verdict, order_id = verify_unconfirmed(engine, {"product_name": job.get("product_name") or ""})
    if verdict == "unknown":
        return {"item": it, "verdict": "unknown",
                "message": "The store's My Orders could not be read; the unit stays held. Check it yourself, then press Placed or Not placed."}
    item = review_item(job_id, idx, verdict, order_id)
    _set_item(job_id, idx, detail=f"checked on the store's My Orders: {verdict}" + (f" ({order_id})" if order_id else ""))
    return {"item": _item(job_id, idx), "verdict": verdict, "order_id": order_id,
            "message": (f"The store shows order {order_id}: counted as placed." if verdict == "confirmed"
                        else "The store shows no new order for this product: the unit goes back to the queue.")}


def review_item(job_id: str, idx: int, resolution: str, order_id: str = "") -> Dict[str, Any]:
    """A person checked the store for a REQUIRES_REVIEW / SUBMITTED unit: 'confirmed' or 'not_placed'."""
    it = _item(job_id, idx)
    if not it:
        raise KeyError("No such bulk unit.")
    if it["status"] not in ("REQUIRES_REVIEW", "SUBMITTED"):
        raise ValueError(f"Unit {idx} is {it['status']}; only units needing review can be resolved.")
    if resolution not in ("confirmed", "not_placed"):
        raise ValueError("resolution must be 'confirmed' or 'not_placed'.")
    _set_item(job_id, idx, status="CONFIRMED" if resolution == "confirmed" else "PENDING",
              order_id=order_id or it.get("order_id") or "",
              detail=f"reviewed by a person: {resolution}" + (f" ({order_id})" if order_id else ""))
    _db().audit("bulk_review", f"{job_id}:{idx}", resolution)
    return _item(job_id, idx)
