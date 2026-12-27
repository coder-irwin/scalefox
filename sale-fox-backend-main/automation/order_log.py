"""Order tracking log shared by every checkout pipeline.

Each checkout run (confirmed, waiting for payment/confirmation, not placed, failed, or stopped) is stored as one
row in SQLite (`orders` + `order_events`, see db.py) so the dashboard can show an Excel-style order table.
The CSV in data/orders/ is legacy history (imported once); CSV export is generated from the database.
"""

from __future__ import annotations

import csv
import io
import os
import re
import threading
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

BACKEND_ROOT = Path(__file__).resolve().parents[1]

try:
    import app_paths  # backend folder (on sys.path when the app or the tests run)
except ImportError:  # automation/ imported on its own: app_paths lives one folder up, inside the repository
    import sys as _sys
    _sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    import app_paths
DEFAULT_ORDERS_FILE = app_paths.orders_file()  # at import; orders_file() re-reads the env

ORDER_FIELDS = [
    "recorded_at",
    "store",
    "account",
    "login_email",
    "gst_number",
    "delivery_address",
    "product_name",
    "product_url",
    "quantity",
    "payment_method",
    "order_id",
    "status",
    "status_title",
    "details",
    "card_last4",
    "batch",
    "owner",  # username of the client who started it; '' = admin (11 Dec 2026)
    # 18 Dec 2026 (Phase 0 'reason codes', outcomes.py): one outcome per row (see OUTCOME_FIELDS below)
    "error_code",
    "money_state",
    "store_words",
    "next_action",
]

STATUS_LABELS = {
    "completed": "Confirmed",
    "awaiting_confirmation": "Awaiting confirmation",
    "awaiting_upi_qr": "Awaiting UPI payment",
    "awaiting_bank": "Awaiting bank login",  # Net Banking: Pay approved + clicked; the person logs in at the bank
    "cancelled": "Not placed",
    "stopped": "Stopped",
    "error": "Failed",
    "order_cancelled": "Cancelled",  # placed, then cancelled on the store
    "cod_unavailable": "COD not available",  # the store offers no Cash on Delivery for this item
    "card_check": "Card check passed",  # dummy-card run reached the store's card form; nothing typed or ordered
    # 18 Dec 2026 (report A #10): a finished Test-only run is 'Rehearsed', not 'Stopped' (306 old rows were mislabelled)
    "rehearsed": "Rehearsed",
}

# 18 Dec 2026 (Phase 0 'reason codes', outcomes.py): every row also carries error_code / money_state / store_words /
# next_action. Columns are added to an older database by ALTER TABLE (ensure_outcome_columns), never by a migration.
OUTCOME_FIELDS = ["error_code", "money_state", "store_words", "next_action"]

# Store order-ID shapes, all seen on the stores' own pages: Flipkart OD + 16-20 digits, Amazon 123-1234567-1234567,
# Croma SOA + digits (My Orders "Order ID: SOA122367184807", 8 Dec 2026), JioMart 17 digits + a letter
# ("Order ID 17679709101494874A", shipment "…-01", 8 Dec 2026). Shared by the payment systems and the UPI watcher.
# Croma online orders: EC + 12 digits ("Order # EC265343195137", My Orders, 8 Dec 2026).
# JioMart (9 Dec 2026): newer orders are "JM" + hex, e.g. order_id=JM6B18543401ECF970C8 on the success page.
ORDER_ID_RE = re.compile(r"\b(OD\d{16,20}|\d{3}-\d{7}-\d{7}|SOA\d{9,15}|EC\d{10,14}|JM[0-9A-F]{14,24}|\d{15,20}[A-Z])\b")
# Stores whose ID shape is not known yet (Reliance Digital: no order on the account so far): the ID printed next to
# an "Order ID / Order No." label, with at least 5 digits in it.
LABELLED_ID_RE = re.compile(r"order\s*(?:id|no\.?|number|#)\s*[:#]?\s*([A-Z0-9][A-Z0-9-]{7,24})", re.IGNORECASE)


def _plausible_id(value: str) -> bool:
    return bool(re.fullmatch(r"[A-Z0-9][A-Z0-9-]{7,24}", value or "", re.I)) and sum(c.isdigit() for c in value) >= 5

_lock = threading.Lock()


def orders_file() -> Path:
    return app_paths.orders_file()


def extract_order_id(*texts: Optional[str]) -> str:
    for text in texts:
        match = ORDER_ID_RE.search(text or "")
        if match:
            return match.group(1)
    for text in texts:
        for match in LABELLED_ID_RE.finditer(text or ""):
            if _plausible_id(match.group(1)):
                return match.group(1)
    return ""


def _db():
    import sys
    root = str(BACKEND_ROOT)
    if root not in sys.path:
        sys.path.insert(0, root)
    import db
    return db


def _outcomes():
    import sys
    here = str(Path(__file__).resolve().parent)
    if here not in sys.path:
        sys.path.insert(0, here)
    import outcomes
    return outcomes


def ensure_outcome_columns(conn) -> List[str]:
    """Add the outcome columns to `orders` when missing (older databases). Returns the columns added."""
    have = {r[1] for r in conn.execute("PRAGMA table_info(orders)").fetchall()}
    added = []
    for field in OUTCOME_FIELDS:
        if field not in have:
            conn.execute(f"ALTER TABLE orders ADD COLUMN {field} TEXT NOT NULL DEFAULT ''")
            added.append(field)
    return added


def _row(r) -> Dict[str, str]:
    keys = set(r.keys()) if hasattr(r, "keys") else set(ORDER_FIELDS)
    row = {field: "" if field not in keys or r[field] is None else str(r[field]) for field in ORDER_FIELDS}
    row.update(_outcomes().view(row))  # stored fields (classified now when empty) + the 2-hour stale-pending rule
    return row


def outcome_for(row: Dict[str, Any]) -> Dict[str, str]:
    """The four outcome fields for a row about to be written (classified from its status / title / details)."""
    got = _outcomes().classify_row(row)
    return {k: got[k] for k in OUTCOME_FIELDS}


def _log_event(conn, row_id, at: str, event: str, detail: str) -> None:
    """One step in an order's timeline (order_events). Never raises: a failed event write never loses the order row
    (sqlite rolls back only this statement, the surrounding order write still commits)."""
    try:
        conn.execute("INSERT INTO order_events (order_row, at, event, detail) VALUES (?, ?, ?, ?)",
                     (row_id, at, event, detail))
    except Exception:  # noqa: BLE001
        pass


def append_order(record: Dict[str, Any]) -> Dict[str, Any]:
    """Store one order row (SQLite, see db.py). Unknown keys are ignored; missing keys are stored empty.
    A repeated idempotency_key returns the existing row instead of creating a duplicate."""
    row = {field: "" if record.get(field) is None else str(record.get(field)) for field in ORDER_FIELDS}
    if not row["recorded_at"]:
        row["recorded_at"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    outcome = outcome_for(row)
    outcome.update({k: str(record[k]) for k in OUTCOME_FIELDS if record.get(k)})  # a caller's own code wins
    row.update(outcome)
    db = _db()
    key = record.get("idempotency_key") or None
    with db.transaction() as conn:
        ensure_outcome_columns(conn)
        if key:
            hit = conn.execute("SELECT * FROM orders WHERE idempotency_key = ?", (key,)).fetchone()
            if hit:
                return _row(hit)
        # same second + store would collide on (recorded_at, store): keep both rows by nudging the time key
        stamp, n = row["recorded_at"], 1
        while conn.execute("SELECT 1 FROM orders WHERE recorded_at = ? AND store = ?", (row["recorded_at"], row["store"])).fetchone():
            row["recorded_at"] = f"{stamp}.{n}"
            n += 1
        cur = conn.execute(
            f"INSERT INTO orders ({', '.join(ORDER_FIELDS)}, unit_price, total_amount, idempotency_key) "
            f"VALUES ({', '.join('?' * len(ORDER_FIELDS))}, ?, ?, ?)",
            [row[f] for f in ORDER_FIELDS] + [record.get("unit_price"), record.get("total_amount"), key])
        _log_event(conn, cur.lastrowid, row["recorded_at"], f"recorded:{row['status']}", row["status_title"])
    return row


def read_orders() -> List[Dict[str, str]]:
    """Return all logged orders, newest first (with error_code / money_state / store_words / next_action)."""
    with _db().connection() as conn:
        ensure_outcome_columns(conn)
        rows = conn.execute("SELECT * FROM orders ORDER BY id DESC").fetchall()
    return [_row(r) for r in rows]


def read_orders_full() -> List[Dict[str, Any]]:
    """Orders with the extra numeric columns (unit_price, total_amount), newest first."""
    with _db().connection() as conn:
        ensure_outcome_columns(conn)
        rows = conn.execute("SELECT * FROM orders ORDER BY id DESC").fetchall()
    return [{**_row(r), "row_id": r["id"], "unit_price": r["unit_price"], "total_amount": r["total_amount"]} for r in rows]


def order_events(row_id: int) -> List[Dict[str, Any]]:
    with _db().connection() as conn:
        return [dict(r) for r in conn.execute("SELECT at, event, detail FROM order_events WHERE order_row = ? ORDER BY id",
                                              (row_id,))]


_EVENT_KEYS_RE = re.compile(r",\s(?=(?:%s)=)" % "|".join(sorted(["order_id", "status", "status_title", "details",
                                                                      *OUTCOME_FIELDS], key=len, reverse=True)))
_PHONE_RE = re.compile(r"\b(\d{2})\d{6}(\d{2})\b")


def _event_changes(detail: str) -> Dict[str, str]:
    """'status=Confirmed, order_id=407-…' (as written by update_order / reclassify) -> {'status': 'Confirmed', …}."""
    out: Dict[str, str] = {}
    for part in _EVENT_KEYS_RE.split(detail or ""):
        key, sep, value = part.partition("=")
        if sep and re.fullmatch(r"[a-z_0-9]+", key.strip()):
            out[key.strip()] = value.strip()
    return out


def order_timeline(recorded_at: str, store: str) -> Optional[Dict[str, Any]]:
    """18 Dec 2026 (Order timeline, My Orders): the row (matched by recorded_at + store) and its recorded steps, oldest
    first: [{at, kind, event, status, title, detail}]. `status` is the order's status after that step. Rows from before
    the event log (imported CSV history) get one 'created' step from the row itself. None when no such row."""
    with _db().connection() as conn:
        ensure_outcome_columns(conn)
        r = conn.execute("SELECT * FROM orders WHERE recorded_at = ? AND store = ?", (recorded_at, store)).fetchone()
        if r is None:
            return None
        raw = [dict(e) for e in conn.execute("SELECT id, at, event, detail FROM order_events WHERE order_row = ?",
                                             (r["id"],))]
    row = _row(r)
    raw.sort(key=lambda e: (str(e["at"] or "")[:19], e["id"]))
    events: List[Dict[str, Any]] = []
    if not any(str(e["event"]).startswith("recorded:") for e in raw):
        raw.insert(0, {"id": 0, "at": row["recorded_at"], "event": f"recorded:{row['status']}",
                       "detail": row["status_title"], "note": "Recorded before steps were logged: shows the row as it is now."})
    status = ""
    for e in raw:
        name, detail = str(e["event"] or ""), str(e["detail"] or "")
        if name.startswith("recorded:"):
            status = name.partition(":")[2]
            item = {"kind": "created", "status": status, "title": detail, "detail": e.get("note", "")}
        else:
            changes = _event_changes(detail)
            status = changes.get("status") or status
            rest = []
            if changes.get("order_id"):
                rest.append(f"Order ID {changes['order_id']}")
            if changes.get("details"):
                rest.append(changes["details"])
            if changes.get("error_code"):
                rest.append(f"reason {changes['error_code']}")
            if not changes:
                rest.append(detail)
            item = {"kind": "updated" if name == "updated" else name, "status": status,
                    "title": changes.get("status_title", ""), "detail": "; ".join(x for x in rest if x)[:200]}
        item["title"] = _PHONE_RE.sub(r"\1******\2", item["title"])
        item["detail"] = _PHONE_RE.sub(r"\1******\2", item["detail"])
        events.append({"at": str(e["at"] or "")[:19], "event": name, **item})
    return {"row": row, "events": events}


def _mask_id(value: str) -> str:
    value = value or ""
    if "@" in value:
        name, _, domain = value.partition("@")
        return (name[:2] + "***@" + domain) if name else value
    digits = re.sub(r"\D", "", value)
    if len(digits) >= 8:
        return digits[:2] + "*" * (len(digits) - 4) + digits[-2:]
    return value


def masked(row: Dict[str, Any]) -> Dict[str, Any]:
    """Summary view: login email / phone and address are masked (full values only on explicit reveal)."""
    out = dict(row)
    out["login_email"] = _mask_id(out.get("login_email", ""))
    # 17 Dec 2026 18:30 (owner, Orders page by eye): the column showed "{'label': 'Jan… 2:05'}" - the raw stored dict.
    # Mask the readable line ('Testapuri office — …, 110001'): label and PIN stay visible.
    address = readable_address(out.get("delivery_address", "") or "")
    if len(address) > 24:
        head = address.split(" — ")[0] if " — " in address else address[:14]
        pin = re.findall(r"\b\d{6}\b", address)
        address = f"{head[:24]} … {pin[-1] if pin else address[-6:]}"
    out["delivery_address"] = address
    out["details"] = re.sub(r"\b(\d{2})\d{6}(\d{2})\b", r"\1******\2", out.get("details", "") or "")
    out["store_words"] = re.sub(r"\b(\d{2})\d{6}(\d{2})\b", r"\1******\2", out.get("store_words", "") or "")
    return out


UPDATABLE_FIELDS = {"order_id", "status", "status_title", "details", *OUTCOME_FIELDS}


def update_order(recorded_at: str, store: str, changes: Dict[str, Any]) -> Dict[str, str]:
    """Update one logged row (matched by recorded_at + store), e.g. the Order ID read from the store's
    My Orders page or 'Cancelled' after a cancellation. Only order_id/status/status_title/details (and the outcome
    fields) change. A new status / title / details re-classifies the outcome unless the caller gives error_code."""
    unknown = set(changes) - UPDATABLE_FIELDS
    if unknown:
        raise ValueError(f"These fields cannot be changed: {', '.join(sorted(unknown))}.")
    if "order_id" in changes and changes["order_id"] and not (ORDER_ID_RE.fullmatch(str(changes["order_id"]))
                                                              or _plausible_id(str(changes["order_id"]))):
        raise ValueError("order_id does not look like a store order ID.")
    with _db().transaction() as conn:
        ensure_outcome_columns(conn)
        match = conn.execute("SELECT * FROM orders WHERE recorded_at = ? AND store = ?", (recorded_at, store)).fetchall()
        if len(match) != 1:
            raise KeyError(f"Found {len(match)} rows for {store} at {recorded_at}.")
        sets = ", ".join(f"{k} = ?" for k in changes)
        conn.execute(f"UPDATE orders SET {sets} WHERE id = ?",
                     ["" if v is None else str(v) for v in changes.values()] + [match[0]["id"]])
        _log_event(conn, match[0]["id"], datetime.now().strftime("%Y-%m-%d %H:%M:%S"), "updated",
                   ", ".join(f"{k}={str(v)[:80]}" for k, v in changes.items()))
        if {"status", "status_title", "details"} & set(changes) and "error_code" not in changes:
            fresh = dict(conn.execute("SELECT * FROM orders WHERE id = ?", (match[0]["id"],)).fetchone())
            outcome = outcome_for({k: "" if v is None else str(v) for k, v in fresh.items()})
            conn.execute(f"UPDATE orders SET {', '.join(f'{k} = ?' for k in OUTCOME_FIELDS)} WHERE id = ?",
                         [outcome[k] for k in OUTCOME_FIELDS] + [match[0]["id"]])
        row = conn.execute("SELECT * FROM orders WHERE id = ?", (match[0]["id"],)).fetchone()
    return _row(row)


def _rehearsed_units(conn) -> Dict[str, str]:
    """'<job> <idx>' -> how the unit ended, for bulk units / jobs that were Test-only (rehearsal) runs."""
    out: Dict[str, str] = {}
    try:
        for r in conn.execute("SELECT job_id, idx, status FROM bulk_items WHERE status = 'REHEARSED'"):
            out[f"{r['job_id']} {r['idx']}"] = "unit"
        for r in conn.execute("SELECT id FROM bulk_jobs WHERE status = 'rehearsed'"):
            out[r["id"]] = "job"
    except Exception:  # noqa: BLE001  (a database without the bulk tables)
        pass
    return out


def reclassify(path: Optional[str] = None, statuses: Optional[List[str]] = None, dry_run: bool = False) -> Dict[str, Any]:
    """One-off (18 Dec 2026): give old rows their outcome fields. Rows whose error_code is empty (or, with `statuses`,
    rows in those statuses) are classified from their own status / title / details. A 'Stopped' row whose bulk unit
    ended REHEARSED (or whose bulk job finished as a rehearsal, with the plain 'Automation stopped.' text) was a
    finished Test-only run: its status becomes 'Rehearsed'. Returns counts; `dry_run` changes nothing."""
    counts: Dict[str, Any] = {"rows_seen": 0, "rows_changed": 0, "stopped_to_rehearsed": 0, "by_code": {},
                              "by_status_code": {}, "db": str(path or _db().db_path())}
    db = _db()
    with db.transaction(Path(path) if path else None) as conn:
        ensure_outcome_columns(conn)
        rehearsed = _rehearsed_units(conn)
        rows = conn.execute("SELECT * FROM orders ORDER BY id").fetchall()
        for r in rows:
            row = {k: "" if r[k] is None else str(r[k]) for k in r.keys()}
            if statuses is not None:
                if row.get("status") not in statuses:
                    continue
            elif row.get("error_code"):
                continue
            counts["rows_seen"] += 1
            new_status = row.get("status", "")
            batch = row.get("batch", "")
            m = re.match(r"(B-[0-9a-f]+) (\d+)/\d+", batch)
            if new_status == "Stopped" and m and (
                    rehearsed.get(f"{m.group(1)} {m.group(2)}") == "unit"
                    or (rehearsed.get(m.group(1)) == "job" and row.get("details", "").strip() == "Automation stopped.")):
                new_status = "Rehearsed"
                counts["stopped_to_rehearsed"] += 1
            outcome = outcome_for({**row, "status": new_status})
            key = f"{row.get('status', '')} -> {outcome['error_code']}"
            counts["by_code"][outcome["error_code"]] = counts["by_code"].get(outcome["error_code"], 0) + 1
            counts["by_status_code"][key] = counts["by_status_code"].get(key, 0) + 1
            if dry_run:
                continue
            changes = dict(outcome)
            if new_status != row.get("status"):
                changes.update(status=new_status, status_title="Rehearsed (Test only)",
                               details=(row.get("details", "") + " (Test only: the run reached its final step and was "
                                        "stopped there; nothing was ordered.)").strip())
            conn.execute(f"UPDATE orders SET {', '.join(f'{k} = ?' for k in changes)} WHERE id = ?",
                         list(changes.values()) + [r["id"]])
            _log_event(conn, r["id"], datetime.now().strftime("%Y-%m-%d %H:%M:%S"), "reclassified",
                       f"error_code={outcome['error_code']}" + (f", status={new_status}" if new_status != row.get("status") else ""))
            counts["rows_changed"] += 1
    return counts


def _excel_safe(value: str) -> str:
    # Stop spreadsheet apps from treating scraped text such as "=HYPERLINK(...)" as a formula.
    return "'" + value if value[:1] in ("=", "+", "-", "@", "\t", "\r") else value


XLSX_COLUMNS = [  # the client's sheet (PRD §5): readable headers, one order per row
    ("recorded_at", "Time"), ("store", "Store / platform"), ("order_id", "Order ID"), ("account", "Profile"),
    ("login_email", "Email / phone used"), ("gst_number", "GST number"), ("delivery_address", "Delivery address"),
    ("product_name", "Product"), ("quantity", "Quantity"), ("payment_method", "Payment method"),
    ("unit_price", "Unit price"), ("total_amount", "Order total"), ("status", "Status"), ("status_title", "Status detail"),
    ("card_last4", "Card (last 4)"), ("batch", "Bulk run"), ("product_url", "Product link"),
]


def readable_address(value) -> str:
    """'Testapuri office — Testraj Singh, AB-12C …, Testapuri, New Delhi 110001' from the row's address (dict, its
    str() form, or plain text)."""
    import ast
    if isinstance(value, str) and value.strip().startswith("{"):
        try:
            value = ast.literal_eval(value)
        except Exception:  # noqa: BLE001
            return value
    if not isinstance(value, dict):
        return "" if value is None else str(value)
    parts = [value.get(k) for k in ("name", "house", "area", "landmark", "city", "state") if value.get(k)]
    line = ", ".join(str(x) for x in parts)
    if value.get("pincode"):
        line = f"{line} {value['pincode']}".strip()
    label = value.get("label")
    return f"{label} — {line}" if label and line else (label or line)


def export_xlsx_bytes(rows=None) -> bytes:
    """Excel workbook of the given orders (default: all) (openpyxl); numbers stay numbers so the sheet can be totalled.
    18 Dec 2026: the dashboard passes only the signed-in user's own orders (admin: all)."""
    from io import BytesIO
    from openpyxl import Workbook
    from openpyxl.styles import Font
    wb = Workbook()
    ws = wb.active
    ws.title = "Orders"
    ws.append([title for _, title in XLSX_COLUMNS])
    for cell in ws[1]:
        cell.font = Font(bold=True)
    for row in (read_orders() if rows is None else rows):
        values = []
        for key, _ in XLSX_COLUMNS:
            value = row.get(key, "")
            if value is None:
                value = ""  # 17 Dec 2026: no 'None' in the sheet
            if key == "delivery_address":
                value = readable_address(value)  # 17 Dec 2026: not a raw dict
            if key in ("quantity", "unit_price", "total_amount"):
                try:
                    value = float(value) if value not in ("", None) else ""
                    if key == "quantity" and value != "":
                        value = int(value)
                except (TypeError, ValueError):
                    pass
            values.append(value)
        ws.append(values)
    widths = {"A": 19, "B": 16, "C": 24, "D": 8, "E": 24, "F": 17, "G": 40, "H": 40, "I": 9, "J": 14, "K": 11, "L": 12, "M": 18, "N": 30, "O": 12, "P": 10, "Q": 50}
    for col, width in widths.items():
        ws.column_dimensions[col].width = width
    ws.freeze_panes = "A2"
    out = BytesIO()
    wb.save(out)
    return out.getvalue()


def export_csv_text() -> str:
    output = io.StringIO()
    writer = csv.DictWriter(output, fieldnames=ORDER_FIELDS)
    writer.writeheader()
    for row in read_orders():
        writer.writerow({key: _excel_safe(value) for key, value in row.items()})
    return output.getvalue()



# 17 Dec 2026 13:48 (owner: "automate this as well"): a run where nobody chose 'Deliver to' (rows 1473 / 1476) went to
# the store account's own default address and the Orders row stayed blank. Read the address the store itself shows
# (checkout or 'order placed' page): the lines just above a 6-digit Indian PIN, without prices or buttons.
_PIN_LINE_RE = re.compile(r"(?<!\d)[1-9]\d{5}(?!\d)")
_NOT_ADDRESS_RE = re.compile(r"₹|\brs\.?\s*\d|order id|order total|price|qty|quantity|pay|change|deliver(?:y|ed)? by|arriving|"
                             r"continue|shop|offer|cashback|emi|phone number|mobile", re.I)


def address_from_page_text(text: str) -> str:
    """'' when the page shows no address; else e.g. 'Sample Testname, SECOND FLOOR, AB-12C, …, Delhi - 110001'."""
    lines = [" ".join(l.split()) for l in str(text or "").splitlines()]
    lines = [l for l in lines if l]
    for i, line in enumerate(lines):
        if not _PIN_LINE_RE.search(line) or len(line) > 160 or re.search(r"₹|order id", line, re.I):
            continue
        block = [line]
        for prev in reversed(lines[max(0, i - 6):i]):
            if _NOT_ADDRESS_RE.search(prev) or len(prev) > 120:
                break
            block.insert(0, prev)
        block = [b for b in block if re.search(r"[A-Za-z0-9]", b)]  # drop '--' placeholders (Amazon's empty totals)
        if block:
            block[0] = re.sub(r"^\s*(?:delivering|deliver(?:y)?|shipping)\s+(?:to|address)\s*:?\s*", "", block[0], flags=re.I)
        joined = ", ".join(b.strip(" ,") for b in block if b.strip(" ,"))
        if len(block) >= 2 and joined:
            return joined[:300]
    return ""



def note_store_address(engine, driver) -> str:
    """At the store's payment page: when nobody chose 'Deliver to', remember the address the store shows (its own default
    for this account) so the Orders row is never blank. Never raises; '' when nothing readable."""
    try:
        ctx = getattr(engine, "run_context", None)
        if ctx is None or ctx.get("delivery_address"):
            return ""
        text = driver.execute_script("return (document.body && document.body.innerText) || ''") or ""
        found = address_from_page_text(text)
        if found:
            ctx["delivery_address"] = f"{found} (as shown by {engine.brand})"
            engine.log(f"Delivering to the address {engine.brand} shows: {found[:90]}", "INFO")
        return found
    except Exception:  # noqa: BLE001
        return ""
