"""Order tracking: current status of every logged order, read from the store's own "My Orders" page.

For each store/profile that has orders with an Order ID in the order log, the profile's own (already
logged-in) Chrome window opens My Orders; each order card's status line ("Delivery expected by Thu Dec 10",
"Shipped", "Out for delivery", "Delivered on Aug 17", "Cancelled Today, Dec 06", "Refund completed") is
stored in data/orders/tracking.json and shown on the Orders page. No OTP is needed; nothing is clicked
except navigation. Runs on demand (POST /api/orders/tracking/refresh) and every ORDER_TRACKING_INTERVAL_HOURS.

Stores: Flipkart and Amazon (verified live 6 Dec 2026); JioMart and Croma (read live on real past orders 8 Dec 2026);
Reliance Digital (My Orders page read live; no order on the account yet, so its card layout is read generically by
"Order ID" labels). Others are reported as "not supported yet".
"""

from __future__ import annotations

import json
import logging
import os
import re
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Tuple, Any, Callable, Dict, List, Optional

import oscompat

logger = logging.getLogger("order-tracking")
BACKEND_ROOT = Path(__file__).resolve().parent
_lock = threading.Lock()
_run_lock = threading.Lock()

MY_ORDERS = {"Flipkart": "https://www.flipkart.com/account/orders",
             "Amazon": "https://www.amazon.in/gp/css/order-history",
             "JioMart": "https://www.jiomart.com/profile/orders",
             "Croma": "https://www.croma.com/my-account/orders",
             "Reliance Digital": "https://www.reliancedigital.in/c/order/tracking?orderTab=10&oldOrderTab=1"}
# 19 Dec 2026 (brand-store orders): why these stores are not read automatically (shown on the Orders page, not faked).
# Samsung: a guest order is looked up at shop.samsung.com/in/mypage/orders with Order ID + email/phone + an OTP that the
# app never asks for or types (brand_checkout/samsung.py read_order_status reads only the page the run is on); a
# signed-in Samsung order history has not been seen yet. Apple: the order-status page has not been seen yet.
NOT_TRACKED = {
    "Samsung": "Not supported yet: Samsung's order lookup (https://shop.samsung.com/in/mypage/orders) needs the Order ID, "
               "the email / phone and an OTP; check it there by hand.",
    "Apple": "Not supported yet: Apple's order status page has not been read by the app; check it on apple.com/in "
             "(Your Orders) by hand.",
}
LOGIN_HINTS = {"Flipkart": "login", "Amazon": "signin", "JioMart": "login", "Croma": "login", "Reliance Digital": "login"}
FINAL_STAGES = {"Delivered", "Cancelled", "Refunded", "Returned", "Payment failed"}
UNPAID_STATUSES = {"Payment pending", "Awaiting UPI payment", "Awaiting bank login", "Awaiting confirmation"}

# First match wins (most final first).
_STAGES = [
    ("Cancelled", re.compile(r"\bcancel+ed\b", re.I)),
    ("Refunded", re.compile(r"\brefund (completed|initiated|processed)\b", re.I)),
    ("Returned", re.compile(r"\breturn(ed| completed)\b", re.I)),
    ("Delivered", re.compile(r"\bdelivered on\b|\byour item has been delivered\b|^delivered\b|\border delivered\b", re.I | re.M)),
    # 16 Dec 2026 (Flipkart, by eye): "Payment not successful. Please contact your bank"; Amazon: "Payment Failed"
    # 17 Dec 2026 (after the live client card orders): Amazon's unpaid card order says "Payment revision needed" /
    # "Revise payment"; both mean the first payment was refused.
    ("Payment failed", re.compile(r"\bpayment (failed|unsuccessful|declined|not successful|not confirmed)\b|\border not placed\b|"
                                  r"\bpayment revision needed\b|\brevise (your )?payment\b", re.I)),
    # 17 Dec 2026 04:57 (Flipkart, by eye, 20 min after an unpaid UPI/card/net-banking order): "We are waiting for the
    # payment confirmation. Please check again after 2 hours … Payment not yet confirmed from the bank"
    # Same day, card orders before the bank OTP: Flipkart "Order not confirmed yet / Order confirmation pending",
    # Amazon "Awaiting payment" / "Payment under process" - the bank may still confirm, so the row stays open.
    ("Payment pending", re.compile(r"\bpayment pending\b|\bpayment .{0,20}still in process\b|\bwaiting for the payment confirmation\b|"
                                   r"\bpayment not yet confirmed\b|\border (is )?not (yet )?confirmed\b|\border confirmation pending\b|"
                                   r"\bawaiting payment\b|\bpayment awaited\b|\bpending payment\b|\bpayment (is )?under process\b|"
                                   r"\bpayment confirmation (is )?pending\b", re.I)),
    ("Out for delivery", re.compile(r"\bout for delivery\b", re.I)),
    ("Shipped", re.compile(r"\bshipped\b|\bin transit\b|\bdispatched\b", re.I)),
    ("Placed", re.compile(r"\bdelivery expected by\b|\border has been placed\b|\border (confirmed|placed)\b|\barriving\b|"
                          r"\bunder process\b|\bprocessing\b|\bpacked\b", re.I)),
]


def _path() -> Path:
    import app_paths
    return app_paths.env_path("ORDER_TRACKING_FILE", "orders", "tracking.json")


def load() -> Dict[str, Dict[str, Any]]:
    path = _path()
    if not path.exists():
        return {}
    with _lock:
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return {}


def _save(data: Dict[str, Dict[str, Any]]) -> None:
    path = _path()
    path.parent.mkdir(parents=True, exist_ok=True)
    with _lock:
        temp = path.with_suffix(".tmp")
        temp.write_text(json.dumps(data, indent=1, ensure_ascii=False), encoding="utf-8")
        oscompat.replace_file(temp, path)  # Windows: retried while a reader has it open


def note_stage(order_id: str, store: str, account: Any, stage: str, detail: str, verify: bool = False) -> None:
    """Record a stage the app itself saw on the store (17 Dec 2026 18:44: a JioMart order cancelled from the dashboard
    kept 'Placed, arriving Dec 21' in the tracking column until the next scheduled check)."""
    if not order_id:
        return
    data = load()
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    entry = data.get(order_id) or {"store": store, "account": account, "history": []}
    entry.update(stage=stage, detail=detail, checked_at=now)
    if verify:  # a final stage the app wrote itself is re-read on the store once (refresh skips final stages otherwise)
        entry["verify"] = True
    entry.setdefault("history", []).append({"time": now, "stage": stage, "detail": detail})
    data[order_id] = entry
    _save(data)


def parse_card(text: str) -> Dict[str, str]:
    """Stage + the store's own status words from one My Orders card."""
    parts = [p.strip() for p in re.split(r"\s*\|\s*|\n", text or "") if p.strip()]
    # the status line with a date ("Delivered, Jan 09", "Delivered on Aug 17") beats a bare heading ("Delivered")
    lines = [p for p in parts if any(rx.search(p) for _s, rx in _STAGES)]
    detail = next((p for p in lines if re.search(r"\d", p)), lines[0] if lines else "")
    for stage, rx in _STAGES:
        if rx.search(text or ""):
            return {"stage": stage, "detail": detail}
    return {"stage": "Unknown", "detail": detail}


def read_cards(store: str, driver) -> Dict[str, str]:
    """order_id -> the store's own card text, from a My Orders page that is already open in `driver`."""
    cards: Dict[str, str] = {}
    for _ in range(10):
        time.sleep(1)
        if store == "Amazon":
            # Your Orders: one block per order, "ORDER PLACED … ORDER # 407-… … Arriving tomorrow / Delivered … / Cancelled".
            text = driver.execute_script("return document.body.innerText") or ""
            for block in re.split(r"(?i)order placed", text)[1:]:
                match = re.search(r"ORDER #\s*(\d{3}-\d{7}-\d{7})", block)
                if match:
                    cards[match.group(1)] = block.split(match.group(0), 1)[1]
        elif store == "Flipkart":
            rows = driver.execute_script(
                "return [...document.querySelectorAll(\"a[href*='order_details']\")].map(a => [a.href, a.innerText])") or []
            for href, text in rows:
                match = re.search(r"order_id=(OD\d+)", href or "")
                if match:
                    cards[match.group(1)] = text or ""
        elif store == "JioMart":
            # each order card is a link /profile/orders/shipment/<shipment id> with the status ("Delivered, Jan 09",
            # "Arriving today · Order Confirmed"). Older shipment ids are "<order id>-01"; newer ones (9 Dec 2026:
            # 6B18543401ECF9FC37E9F9Q for order JM6B18543401ECF970C8) differ, so the detail page's "Order ID" is read.
            rows = driver.execute_script(
                "return [...document.querySelectorAll(\"a[href*='/profile/orders/shipment/']\")].map(a => [a.href, a.innerText])") or []
            by_href: Dict[str, str] = {}
            for href, text in rows:
                by_href[href] = (by_href.get(href, "") + "\n" + (text or "")).strip()
            for href, text in list(by_href.items())[:12]:
                old = re.search(r"/shipment/([0-9]{15,20}[A-Z])-\d+$", href or "")
                if old:
                    cards[old.group(1)] = text
                    continue
                try:
                    driver.get(href)
                    time.sleep(4)
                    detail = driver.execute_script("return document.body.innerText") or ""
                    oid = re.search(r"Order ID\s*\n?\s*([A-Z0-9]{10,30})", detail)
                    if oid:
                        cards[oid.group(1)] = text
                except Exception:
                    continue
        else:
            # Croma ("Order ID: SOA… | Order Date | product | Order Delivered | View Details") and Reliance Digital:
            # one block per "Order ID" label in the page text.
            text = driver.execute_script("return document.body.innerText") or ""
            blocks = re.split(r"(?i)\border\s*(?:id|no\.?|number)\s*[:#]?\s*", text)[1:]
            for block in blocks:
                match = re.match(r"([A-Z0-9][A-Z0-9-]{7,24})", block.strip(), re.I)
                if match and sum(c.isdigit() for c in match.group(1)) >= 5:
                    cards[match.group(1)] = block[:400]
            if re.search(r"no orders to show|no current orders|you have not placed any order", text, re.I):
                break
        if cards:
            break
    return cards


def _default_cards(store: str, account: int) -> Dict[str, str]:
    """order_id -> card text, from the profile's logged-in My Orders page."""
    from unified_automation import ACTIVE_RUN_STATUSES, get_engine

    engine = get_engine({"Reliance Digital": "reliance"}.get(store, store.lower()))
    with engine.lock:
        if engine.state.get("status") in ACTIVE_RUN_STATUSES:
            raise RuntimeError(f"A {store} checkout is running; tracking will retry later.")
    already_open = engine.driver_is_alive() and engine.driver_account == account
    driver = engine.launch_browser(account, initial_url=MY_ORDERS[store])
    try:
        cards = read_cards(store, driver)
        if not cards and LOGIN_HINTS.get(store, "login") in (driver.current_url or "").lower():
            raise RuntimeError(f"{store} profile {account} is not logged in.")
        return cards
    finally:
        # 17 Dec 2026 13:27 (owner): tracking left a visible store window open after every check (hourly and 3 / 30 min
        # after each order), so Chrome windows piled up on the Mac. Close the window this check opened itself, unless a
        # checkout started on that store meanwhile.
        if not already_open:
            with engine.lock:
                idle = engine.state.get("status") not in ACTIVE_RUN_STATUSES
            if idle and engine.driver is driver:
                engine.driver = None
                engine.driver_account = None
                try:
                    driver.quit()
                except Exception:  # noqa: BLE001
                    pass


def refresh(read_cards: Callable[[str, int], Dict[str, str]] = _default_cards,
            orders: Optional[List[Dict[str, str]]] = None) -> Dict[str, Any]:
    """Update tracking for every logged order that has an Order ID and is not already final."""
    if not _run_lock.acquire(blocking=False):
        return {"status": "busy"}
    try:
        if orders is None:
            from order_log import read_orders  # automation/ is on sys.path when app.py runs
            orders = read_orders()
        data = load()
        wanted: Dict[tuple, List[Dict[str, str]]] = {}
        for row in orders:
            oid = row.get("order_id")
            entry = data.get(oid, {}) if oid else {}
            # 18 Dec 2026 (refund tracker): a cancelled PAID order keeps being read until the store shows the refund done
            # (at most 10 days after the cancel), so the Orders page can say 'Refund of Rs 149 completed on 17 Dec'.
            watching_refund = (entry.get("stage") == "Cancelled" and entry.get("refund_watch")
                               and not re.search(r"completed|credited|processed", str(entry.get("refund") or ""), re.I)
                               and (time.time() - float(entry.get("refund_watch") or 0)) < 10 * 86400)
            if not oid or (entry.get("stage") in FINAL_STAGES and not entry.get("verify") and not watching_refund):
                continue
            try:
                account = int(row.get("account") or 1)
            except ValueError:
                account = 1
            wanted.setdefault((row.get("store", ""), account), []).append(row)
        now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        summary = {"checked": 0, "updated": 0, "errors": []}
        for (store, account), rows in wanted.items():
            if store not in MY_ORDERS:
                for row in rows:
                    data[row["order_id"]] = {**data.get(row["order_id"], {}), "store": store,
                                             "stage": "Not supported yet", "checked_at": now,
                                             **({"detail": NOT_TRACKED[store]} if store in NOT_TRACKED else {})}
                continue
            try:
                cards = read_cards(store, account)
            except Exception as exc:  # noqa: BLE001 - report, keep going with other profiles
                summary["errors"].append(f"{store} profile {account}: {exc}")
                continue
            for row in rows:
                oid = row["order_id"]
                summary["checked"] += 1
                if oid not in cards:
                    data[oid] = {**data.get(oid, {}), "store": store, "stage": "Not found on My Orders",
                                 "checked_at": now}
                    continue
                parsed = parse_card(cards[oid])
                previous = data.get(oid, {})
                history = previous.get("history", [])
                if parsed["stage"] != previous.get("stage"):
                    history = history + [{"time": now, "stage": parsed["stage"], "detail": parsed["detail"]}]
                    summary["updated"] += 1
                    if previous.get("stage"):  # a real change (not the first read): email it if mail is configured
                        try:
                            from unified_automation import dispatch_order_email
                            dispatch_order_email(store, f"{row.get('product', '')[:80]} ({oid})",
                                                 f"Order {parsed['stage']}", parsed["detail"], "")
                        except Exception:  # noqa: BLE001 - tracking must not fail because mail failed
                            logger.exception("Tracking email failed")
                unpaid = row.get("status") in UNPAID_STATUSES
                if unpaid and parsed["stage"] in ("Payment failed", "Cancelled"):
                    # 16 Dec 2026 (Flow 12): Flipkart/Amazon create the order at the QR / Pay click; when it is not paid
                    # the store closes it ("Payment not successful" / seller cancels). Close our row the same way.
                    failed = parsed["stage"] == "Payment failed"
                    try:
                        from order_log import update_order
                        update_order(row["recorded_at"], store, {
                            "status": "Not placed" if failed else "Cancelled",
                            "status_title": ("Payment not made (closed by the store)" if failed
                                             else "Cancelled by the seller (unpaid order)"),
                            "details": (row.get("details", "") + f" | {store} My Orders {now}: {parsed['detail'][:120]}").strip(" |")})
                    except Exception:  # noqa: BLE001
                        logger.exception("Could not close the unpaid row %s", oid)
                elif unpaid and parsed["stage"] == "Payment pending" and row.get("status") != "Payment pending":
                    # 17 Dec 2026 (card orders before the bank OTP): the store itself says the payment is pending; the
                    # row said 'Awaiting bank login' / 'Awaiting confirmation'. Show the store's own words, still unpaid.
                    try:
                        from order_log import update_order
                        update_order(row["recorded_at"], store, {
                            "status": "Payment pending",
                            "status_title": f"Payment pending ({store} My Orders)",
                            "details": (row.get("details", "") + f" | {store} My Orders {now}: {parsed['detail'][:120]}").strip(" |")})
                    except Exception:  # noqa: BLE001
                        logger.exception("Could not mark the unpaid row %s payment pending", oid)
                elif unpaid and parsed["stage"] in ("Shipped", "Out for delivery", "Delivered"):
                    # An unpaid row whose order the store has SHIPPED was paid outside the app's view (OTP typed in the
                    # store window, UPI paid after Stop). 'Placed' alone is NOT enough: Flipkart lists a card order on
                    # My Orders before the bank OTP is entered (17 Dec 2026 10:26), so only movement counts.
                    try:
                        from order_log import update_order
                        update_order(row["recorded_at"], store, {
                            "status": "Confirmed",
                            "status_title": f"Confirmed (paid; {store} shows {parsed['stage'].lower()})",
                            "details": (row.get("details", "") + f" | {store} My Orders {now}: {parsed['detail'][:120]}").strip(" |")})
                    except Exception:  # noqa: BLE001
                        logger.exception("Could not confirm the paid row %s", oid)
                elif row.get("status") == "Cancelled" and parsed["stage"] in ("Placed", "Shipped", "Out for delivery"):
                    # 17 Dec 2026 22:52 live: JioMart JM6B23D11901F1D48FE4 was 'Cancelled (verified)' on our row while
                    # JioMart kept showing 'Arriving by Dec 21' with 'Cancel Order' (read 4 times, nobody was told).
                    logger.warning("Cancel NOT confirmed: %s %s still shows %s", store, oid, parsed["stage"])
                    try:
                        from order_log import update_order
                        update_order(row["recorded_at"], store, {
                            "status": "Cancel not confirmed",
                            "status_title": f"Cancel NOT confirmed: {store} still shows '{parsed['detail'][:40] or parsed['stage']}'",
                            "details": (row.get("details", "") + f" | {store} My Orders {now} still shows the order as "
                                        f"{parsed['stage'].lower()} ({parsed['detail'][:80]}); cancel it again.").strip(" |")})
                    except Exception:  # noqa: BLE001
                        logger.exception("Could not flag %s", oid)
                elif parsed["stage"] == "Cancelled" and row.get("status") in ("Cancellation requested", "Confirmed", "Cancel not confirmed"):
                    # requested from the dashboard and now confirmed, or cancelled by the store/seller itself
                    by_store = row.get("status") == "Confirmed"
                    try:
                        from order_log import update_order
                        update_order(row["recorded_at"], store, {
                            "status": "Cancelled",
                            "status_title": f"Cancelled by {store} / seller" if by_store else "Cancelled",
                            "details": (row.get("details", "") + (
                                f" | Cancelled by {store} or its seller (not from this dashboard); seen on My Orders {now}."
                                if by_store else f" | Cancelled (confirmed on {store} My Orders {now}).")).strip(" |")})
                    except Exception:  # noqa: BLE001
                        logger.exception("Could not mark %s cancelled", oid)
                data[oid] = {"store": store, "account": account, "stage": parsed["stage"],
                             "detail": parsed["detail"], "checked_at": now, "history": history[-50:]}
                refund = re.search(r"refund[^\n|]{0,70}", cards[oid] or "", re.I)
                if refund:
                    data[oid]["refund"] = " ".join(refund.group(0).split())[:90]
                if previous.get("refund_watch"):
                    data[oid]["refund_watch"] = previous["refund_watch"]
                elif parsed["stage"] == "Cancelled" and str(row.get("payment_method") or "").lower() in ("cards", "card", "upi", "netbanking"):
                    data[oid]["refund_watch"] = time.time()
                if previous.get("verify") and parsed["stage"] not in FINAL_STAGES and parsed["stage"] not in ("Placed", "Shipped", "Out for delivery"):
                    data[oid]["verify"] = True  # an unclear read ('Unknown', 'Payment pending') keeps the second look
        _save(data)
        return {"status": "done", **summary}
    finally:
        _run_lock.release()


def is_running() -> bool:
    return _run_lock.locked()


def _pending_path() -> Path:
    """17 Dec 2026 13:57: an app restart dropped the 3 / 30-min checks after a paid order (Amazon 407-3823552-9283545
    waited for the hourly run). Pending checks are kept on disk and picked up again at start."""
    return _path().with_name("pending_checks.json")


def _pending_load() -> List[Dict[str, Any]]:
    try:
        data = json.loads(_pending_path().read_text(encoding="utf-8"))
        return [e for e in data if isinstance(e, dict) and e.get("ids") and e.get("due")]
    except Exception:  # noqa: BLE001
        return []


_pending_lock = threading.Lock()


def _pending_save(entries: List[Dict[str, Any]]) -> None:
    try:
        path = _pending_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(entries, indent=1), encoding="utf-8")
        oscompat.replace_file(tmp, path)
    except Exception:  # noqa: BLE001
        logger.exception("Could not save the pending tracking checks.")


def _pending_add(ids: List[str], due: float) -> None:
    with _pending_lock:
        entries = _pending_load()
        entries.append({"ids": ids, "due": due})
        _pending_save(entries)


def _pending_done(ids: List[str], due: float) -> None:
    with _pending_lock:
        _pending_save([e for e in _pending_load() if not (e.get("ids") == ids and abs(float(e.get("due", 0)) - due) < 1)])


def resume_pending() -> int:
    """Re-schedule the checks that were pending when the app stopped (overdue ones run now). Returns how many."""
    entries = _pending_load()
    _pending_save([])
    now = time.time()
    for e in entries:
        check_later([str(i) for i in e["ids"]], delays=(max(0, int(float(e["due"]) - now)),))
    if entries:
        logger.info("Resumed %d pending post-order tracking check(s).", len(entries))
    return len(entries)


def check_later(order_ids: List[str], delays: Tuple[int, ...] = (180, 1800)) -> Optional[threading.Thread]:
    """17 Dec 2026 (owner: 'whatever the dashboard shows must be reflected'): after a run places orders, read their
    status from the store by itself 3 min and 30 min later (Flipkart's seller cancelled an AI+ Pulse 2 order within a
    minute at 04:27). A store with a checkout running is left alone and tried again a minute later (up to 10 times)."""
    ids = [str(o) for o in order_ids if o]
    if not ids or os.environ.get("ORDER_TRACKING_AFTER_ORDER", "1").strip().lower() in {"0", "false", "no", "off"}:
        return None  # switched off (the unit tests set it off: a real store must never be read from a test)

    def rows_now():
        from order_log import read_orders
        return [r for r in read_orders() if str(r.get("order_id") or "") in ids]

    def store_busy(rows) -> bool:
        try:
            from unified_automation import ACTIVE_RUN_STATUSES, get_engine
            for key in {({"Reliance Digital": "reliance"}).get(r.get("store"), str(r.get("store") or "").lower()) for r in rows}:
                try:
                    engine = get_engine(key)
                except Exception:  # noqa: BLE001
                    continue
                with engine.lock:
                    if engine.state.get("status") in ACTIVE_RUN_STATUSES:
                        return True
        except Exception:  # noqa: BLE001
            return False
        return False

    start = time.time()
    dues, total = [], 0
    for delay in delays:  # each delay counts from the previous check (as before); kept on disk with its due time
        total += delay
        dues.append(start + total)
        _pending_add(ids, start + total)

    def loop():
        for delay, due in zip(delays, dues):
            time.sleep(delay)
            try:
                for _ in range(10):
                    rows = rows_now()
                    if not rows:
                        return
                    if store_busy(rows):
                        time.sleep(60)
                        continue
                    try:
                        result = refresh(orders=rows)
                        logger.info("Post-order tracking check for %s: %s", ids, result)
                    except Exception:  # noqa: BLE001
                        logger.exception("Post-order tracking check failed.")
                    break
            finally:
                _pending_done(ids, due)

    thread = threading.Thread(target=loop, name="tracking-after-order", daemon=True)
    thread.start()
    return thread


def start_scheduler(interval_hours: float) -> Optional[threading.Thread]:
    if interval_hours <= 0:
        logger.info("Order-tracking scheduler disabled.")
        return None

    try:  # the 3 / 30-min checks that were pending when the app last stopped
        if os.environ.get("ORDER_TRACKING_AFTER_ORDER", "1").strip().lower() not in {"0", "false", "no", "off"}:
            resume_pending()
    except Exception:  # noqa: BLE001
        logger.exception("Could not resume the pending tracking checks.")

    def loop():
        time.sleep(120)
        while True:
            try:
                result = refresh()
                logger.info("Order tracking: %s", result)
            except Exception:  # noqa: BLE001
                logger.exception("Order tracking failed")
            time.sleep(interval_hours * 3600)

    thread = threading.Thread(target=loop, daemon=True, name="order-tracking")
    thread.start()
    logger.info("Order-tracking scheduler: every %.1f hour(s).", interval_hours)
    return thread
