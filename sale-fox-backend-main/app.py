from __future__ import annotations

import os as _os
_os.environ.setdefault("SE_AVOID_STATS", "true")  # Selenium Manager: no telemetry
import csv
import io
import json
import logging
import math
import mimetypes
import os
import re
import sys
import threading
import time
from pathlib import Path
from typing import Any

from flask import g, Flask, jsonify, request, send_file, send_from_directory
import app_paths
if __name__ == "__main__" and "--version" in sys.argv[1:]:
    # 30 Dec 2026: `python app.py --version` prints the release (as /health does) before anything else is loaded,
    # so it never creates a data folder or an admin key
    print(app_paths.version())
    sys.exit(0)
import oscompat
import security

from scraper_registry import SCRAPERS, STATUS_TEXT, classify_error, result_status, run_scraper


# 27 Dec 2026 (Windows audit P0-3): Flask/werkzeug take the Content-Type from `mimetypes`, which on Windows reads the
# registry. Software that sets HKCR\.js "Content Type" to text/plain made the dashboard blank (browsers refuse a
# <script type="module"> served as text/plain). The types the dashboard needs are fixed here, at import, on every OS.
WEB_MIME_TYPES = {".js": "text/javascript", ".mjs": "text/javascript", ".css": "text/css",
                  ".svg": "image/svg+xml", ".json": "application/json"}


def register_web_mimetypes() -> None:
    mimetypes.init()  # read the system tables (Windows registry) first, so the lines below win over them
    for ext, mime in WEB_MIME_TYPES.items():
        mimetypes.add_type(mime, ext)


register_web_mimetypes()

ROOT_DIR = Path(__file__).resolve().parent
# 16 Dec 2026 (bug #13): the folder is 'sale-fox-frontend-main' here and 'sale-fox-frontend' in older copies
# (Docker / AWS); the first one that exists is used unless FRONTEND_DIR says otherwise.
_FRONTEND_CANDIDATES = [ROOT_DIR.parent / "sale-fox-frontend-main", ROOT_DIR.parent / "sale-fox-frontend"]
FRONTEND_DIR = Path(
    os.environ.get("FRONTEND_DIR", str(next((c for c in _FRONTEND_CANDIDATES if c.exists()), _FRONTEND_CANDIDATES[-1])))
).resolve()
DATA_DIR = app_paths.catalog_dir()  # search results per store (<data root>/catalog)
DIST_DIR = Path(
    os.environ.get("FRONTEND_DIST_DIR", str(FRONTEND_DIR / "dist"))
).resolve()
AUTOMATION_BACKEND_DIR = ROOT_DIR / "automation"
if str(AUTOMATION_BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(AUTOMATION_BACKEND_DIR))

from payment_systems import ORDERING_STORES, PAYMENT_METHODS_BY_PLATFORM
from unified_automation import ENGINES, attach_flask_automation_routes
from order_log import export_csv_text, read_orders
import price_watch
import smtp_mail

PRICE_WATCH_INTERVAL_MIN = float(os.environ.get("PRICE_WATCH_INTERVAL_MIN", "30"))
STORE_HEALTH_INTERVAL_HOURS = float(os.environ.get("STORE_HEALTH_INTERVAL_HOURS", "6"))
ORDER_TRACKING_INTERVAL_HOURS = float(os.environ.get("ORDER_TRACKING_INTERVAL_HOURS", "1"))  # 17 Dec 2026: hourly (was 3 h)

DATA_DIR.mkdir(parents=True, exist_ok=True)

# 29 Dec 2026 (Windows audit G9): app.log lines had no date ("INFO:order-tracking:..."), so a traceback could only be
# dated through the activity log. Every logged line now starts with an ISO date-time (local time with UTC offset);
# the level:name:message part keeps its old shape. Printed lines ("[JioMart] [21:50:44] ...") get the same stamp from
# StampedStream once the server starts (stamp_console in main).
LOG_FORMAT = "%(asctime)s %(levelname)s:%(name)s:%(message)s"
LOG_DATEFMT = "%Y-%m-%dT%H:%M:%S%z"
logging.basicConfig(level=logging.INFO, format=LOG_FORMAT, datefmt=LOG_DATEFMT)


class StampedStream:
    """A text stream that starts every line with an ISO date-time (lines that already start with one are left as
    they are). Everything else (encoding, fileno, flush, buffer...) is the wrapped stream's."""
    _STAMPED = re.compile(r"\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}")

    def __init__(self, stream):
        self._stream = stream
        self._at_line_start = True
        self._lock = threading.Lock()

    def _stamp(self, line: str) -> str:
        if not line or self._STAMPED.match(line):
            return line
        return time.strftime(LOG_DATEFMT) + " " + line

    def write(self, text):
        if not isinstance(text, str) or not text:
            return self._stream.write(text)
        with self._lock:
            parts = text.split("\n")
            out = []
            for i, part in enumerate(parts):
                at_start = self._at_line_start if i == 0 else True
                out.append(self._stamp(part) if at_start and part else part)
            self._at_line_start = text.endswith("\n")
            self._stream.write("\n".join(out))
        return len(text)

    def __getattr__(self, name):
        return getattr(self._stream, name)


def stamp_console() -> None:
    """sys.stdout / sys.stderr (app.log when the launcher started the app) -> StampedStream, once."""
    for name in ("stdout", "stderr"):
        stream = getattr(sys, name, None)
        if stream is not None and not isinstance(stream, StampedStream):
            setattr(sys, name, StampedStream(stream))

# Selenium <-> chromedriver chatter ("Retrying…", "Connection pool is full") is noise when a Chrome window closes or
# the live screen polls during a step; it never changes a result, so only real errors from it are logged.
logging.getLogger("urllib3.connectionpool").setLevel(logging.ERROR)
app = Flask(__name__, static_folder=None)
security.install(app)  # token/cookie auth, Host + Origin checks, CORS allowlist, rate limits
app.config["MAX_CONTENT_LENGTH"] = 2 * 1024 * 1024
logger = logging.getLogger("unified-scraper")

for automation_store in PAYMENT_METHODS_BY_PLATFORM:
    if automation_store not in ENGINES:
        raise RuntimeError(f"No automation engine is registered for {automation_store}.")
for automation_store in PAYMENT_METHODS_BY_PLATFORM:
    attach_flask_automation_routes(
        app,
        automation_store,
        url_prefix=f"/api/automation/{automation_store}",
    )

# 23 Dec 2026: OPPO / Mi are not ordering stores yet, but their Account Setup sign-in window needs the same
# GET /api/automation/<store>/status (live picture, URL, log) as the others. Status only: no start/stop/order routes.
def _signin_status_route(store_key: str):
    def _status():
        return jsonify(ENGINES[store_key].get_status())
    _status.__name__ = f"signin_status_{store_key}"
    app.add_url_rule(f"/api/automation/{store_key}/status", view_func=_status, methods=["GET"])


for _k in ENGINES:
    if _k not in PAYMENT_METHODS_BY_PLATFORM:
        _signin_status_route(_k)


jobs: dict[str, dict[str, Any]] = {
    slug: {
        "status": "idle",
        "progress": 0,
        "message": "Ready",
        "query": "",
        "logs": [],
        "error": None,
    }
    for slug in SCRAPERS
}
job_lock = threading.RLock()


def _search_pincode(requested: Any = None) -> str:
    """PIN for a store search: the request's, else the user's own (delivery_addresses.search_pincode)."""
    import delivery_addresses
    return delivery_addresses.search_pincode(requested)


def _data_file(slug: str, suffix: str) -> Path:
    return DATA_DIR / slug / f"{slug}_products.{suffix}"


def _query_file(slug: str, query: str) -> Path:
    """16 Dec 2026 (bug #47): results per query, so two people searching different phones never see each other's."""
    import hashlib
    key = hashlib.sha1(" ".join(str(query or "").lower().split()).encode("utf-8")).hexdigest()[:12]
    return DATA_DIR / slug / f"{slug}_q_{key}.json"


_BAD_CATALOGS: dict[str, tuple] = {}  # path -> (mtime_ns, size) already reported (one warning per bad file)


def _bad_catalog(slug: str, saved_file: Path, why: str) -> list:
    """29 Dec 2026 (client 28 Dec: GET /api/brands/samsung/status crashed on a half-written samsung_products.json):
    a bad saved catalog is 'no catalog'. One warning per bad file; a copy is kept as <name>.bad for the developer.
    The file itself is left alone (the next search replaces it)."""
    try:
        st = saved_file.stat()
        stamp = (st.st_mtime_ns, st.st_size)
    except OSError:
        stamp = None
    if _BAD_CATALOGS.get(str(saved_file)) != stamp:
        _BAD_CATALOGS[str(saved_file)] = stamp
        try:
            import shutil
            shutil.copy2(saved_file, saved_file.with_name(saved_file.name + ".bad"))
            kept = f"; a copy was kept as {saved_file.name}.bad"
        except OSError:
            kept = ""
        logger.warning("Saved %s catalog %s is unreadable (%s); treated as no catalog%s.", slug, saved_file.name, why, kept)
    return []


def _read_products(slug: str, query: str = "") -> list[dict[str, Any]]:
    saved_file = _query_file(slug, query) if query else _data_file(slug, "json")
    if query and not saved_file.exists():
        return []  # this query has no result yet; never another person's latest list
    if saved_file.exists():
        try:
            with saved_file.open(encoding="utf-8") as file:
                products = json.load(file)
        except (ValueError, UnicodeDecodeError) as exc:  # JSONDecodeError is a ValueError
            return _bad_catalog(slug, saved_file, f"{type(exc).__name__}: {str(exc)[:120]}")
        except OSError:
            return []  # vanished / locked while being replaced: nothing to show this time
        if not isinstance(products, list):
            return _bad_catalog(slug, saved_file, f"a JSON {type(products).__name__}, not a list")
        import product_identity  # identity for catalogs saved before 7 Dec (model / storage / colour)
        return [product_identity.tag(p, slug) for p in products if isinstance(p, dict)]

    return []


def _save_products(slug: str, products: list[dict[str, Any]], query: str = "") -> None:
    output_dir = DATA_DIR / slug
    output_dir.mkdir(parents=True, exist_ok=True)
    if query:
        qf = _query_file(slug, query)
        qtmp = qf.with_suffix(".json.tmp")
        with qtmp.open("w", encoding="utf-8") as file:
            json.dump(products, file, ensure_ascii=False, indent=2)
        oscompat.replace_file(qtmp, qf)
        _prune_query_files(output_dir, keep=40)
    json_file = _data_file(slug, "json")
    csv_file = _data_file(slug, "csv")
    json_temp = json_file.with_suffix(".json.tmp")
    csv_temp = csv_file.with_suffix(".csv.tmp")

    with json_temp.open("w", encoding="utf-8") as file:
        json.dump(products, file, ensure_ascii=False, indent=2)
    oscompat.replace_file(json_temp, json_file)

    columns = list(dict.fromkeys(key for product in products for key in product))
    with csv_temp.open("w", encoding="utf-8", newline="") as file:
        if columns:
            writer = csv.DictWriter(file, fieldnames=columns, extrasaction="ignore")
            writer.writeheader()
            for product in products:
                writer.writerow({
                    key: json.dumps(value, ensure_ascii=False) if isinstance(value, (dict, list)) else value
                    for key, value in product.items()
                })
    oscompat.replace_file(csv_temp, csv_file)


def _record_progress(slug: str, progress: int, message: str) -> None:
    with job_lock:
        job = jobs[slug]
        job["progress"] = max(0, min(100, int(progress)))
        job["message"] = str(message)
        job["logs"].append(str(message))
        job["logs"] = job["logs"][-100:]


def _run_job(slug: str, payload: dict[str, Any]) -> None:
    try:
        _record_progress(slug, 10, f"Starting {SCRAPERS[slug]['name']} scraper")
        products = run_scraper(
            slug,
            payload,
            progress_callback=lambda progress, message: _record_progress(slug, progress, message),
        )
        _save_products(slug, products, query=str(payload.get("query", "")))
        outcome = result_status(products)
        with job_lock:
            jobs[slug].update({
                "status": "completed",
                "progress": 100,
                "message": f"Finished: {len(products)} products" if products else f"{SCRAPERS[slug]['name']}: {STATUS_TEXT[outcome]}",
                "error": None,
                "count": len(products),
                "result_status": outcome,
                "result_reason": STATUS_TEXT[outcome],
                "checked_at": _now(),
            })
    except Exception as exc:
        logger.exception("Scrape failed for %s", slug)
        outcome = classify_error(exc)
        with job_lock:
            jobs[slug].update({
                "status": "error",
                "progress": 100,
                "message": f"{STATUS_TEXT[outcome]}: {str(exc)[:200]}",
                "error": str(exc)[:300],
                "result_status": outcome,
                "result_reason": STATUS_TEXT[outcome],
                "checked_at": _now(),
            })


def _now() -> str:
    from datetime import datetime
    return datetime.now().isoformat(timespec="seconds")


def _valid_number(value: Any, field: str) -> float | None:
    if value in (None, ""):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{field} must be a number.") from exc
    if not math.isfinite(number) or number < 0:
        raise ValueError(f"{field} must be a finite, non-negative number.")
    return number


@app.get("/health")
def health():
    """Liveness for the launcher / updater: 200 + the release that answers (VERSION as 'vX.Y.Z', 'dev' in a checkout)."""
    response = jsonify({"status": "ok", "version": app_paths.version(), "service": "Scalefox"})
    response.headers["Cache-Control"] = "no-store"
    return response


@app.get("/api/brands")
def list_brands():
    return jsonify([
        {
            "id": slug,
            "name": config["name"],
            "description": config["description"],
            "status": jobs[slug]["status"],
            "payment_automation": slug in PAYMENT_METHODS_BY_PLATFORM,
        }
        for slug, config in SCRAPERS.items()
    ])


@app.get("/api/payment-systems")
def list_payment_systems():
    return jsonify({
        "stores": [
            {
                "id": slug,
                "name": SCRAPERS[slug]["name"],
                "methods": PAYMENT_METHODS_BY_PLATFORM[slug],
            }
            for slug in PAYMENT_METHODS_BY_PLATFORM
            if slug in ORDERING_STORES  # reference stores (Samsung/Apple/Vivo) are compare-only: no 'Order with bot'
        ]
    })


@app.get("/api/products")
def all_products():
    products = []
    for slug in SCRAPERS:
        for index, product in enumerate(_read_products(slug)):
            products.append({**product, "_source_brand": slug, "_source_id": f"{slug}-{index}"})
    return jsonify({"count": len(products), "products": products})


SCRAPE_SLOT_WAIT_SECONDS = float(os.environ.get("SCRAPE_SLOT_WAIT_SECONDS", "25"))


@app.get("/api/brands/<slug>/status")
def get_status(slug: str):
    if slug not in SCRAPERS:
        return jsonify({"error": f"Unknown scraper: {slug}"}), 404
    with job_lock:
        status = dict(jobs[slug])
    status["count"] = len(_read_products(slug))
    return jsonify(status)


@app.post("/api/brands/<slug>/scrape")
def start_scrape(slug: str):
    if slug not in SCRAPERS:
        return jsonify({"error": f"Unknown scraper: {slug}"}), 404
    payload = request.get_json(silent=True) or {}
    if not isinstance(payload, dict):
        return jsonify({"error": "The request body must be a JSON object."}), 400
    query = str(payload.get("query", "")).strip()
    if not query:
        return jsonify({"error": "A search query is required."}), 400

    try:
        pages = int(payload.get("pages", 1))
        if not 1 <= pages <= 10:
            raise ValueError("pages must be between 1 and 10.")
        min_price = _valid_number(payload.get("min_price"), "min_price")
        max_price = _valid_number(payload.get("max_price"), "max_price")
        if min_price is not None and max_price is not None and min_price > max_price:
            raise ValueError("min_price cannot exceed max_price.")
    except (TypeError, ValueError) as exc:
        return jsonify({"error": str(exc)}), 400

    payload.update({
        "query": query,
        "pages": pages,
        "min_price": min_price,
        "max_price": max_price,
        "pincode": _search_pincode(payload.get("pincode")),
    })

    # 16 Dec 2026 19:24 (Flow 13): two people searching at once made the second one's chips 'Busy, try again'.
    # Same query -> share the running job; different query -> wait for the slot (a store search takes 1-15 s).
    with job_lock:
        running = jobs[slug]["status"] == "running"
        same = running and jobs[slug].get("query") == query
    if same:
        return jsonify({"status": "started", "message": f"{SCRAPERS[slug]['name']} search for this query is already running; showing its result."}), 202
    waited = 0.0
    while running and waited < SCRAPE_SLOT_WAIT_SECONDS:
        time.sleep(0.5)
        waited += 0.5
        with job_lock:
            running = jobs[slug]["status"] == "running"
    with job_lock:
        if jobs[slug]["status"] == "running":
            return jsonify({"error": "A scrape is already running for this store."}), 409
        jobs[slug].update({
            "status": "running",
            "progress": 0,
            "message": "Queued",
            "query": query,
            "logs": [],
            "error": None,
        })

    threading.Thread(target=_run_job, args=(slug, payload), daemon=True).start()
    return jsonify({"status": "started", "message": f"{SCRAPERS[slug]['name']} scrape started."}), 202


@app.get("/api/brands/<slug>/products")
def brand_products(slug: str):
    if slug not in SCRAPERS:
        return jsonify({"error": f"Unknown scraper: {slug}"}), 404
    query = str(request.args.get("query", "")).strip()  # per-query results (bug #47); no query = the latest list
    products = _read_products(slug, query)
    return jsonify({"count": len(products), "products": products, "query": query})


def _prune_query_files(folder: Path, keep: int = 40) -> None:
    try:
        files = sorted(folder.glob("*_q_*.json"), key=lambda f: f.stat().st_mtime, reverse=True)
        for old in files[keep:]:
            old.unlink(missing_ok=True)
    except Exception:  # noqa: BLE001
        pass


@app.get("/api/brands/<slug>/export/<format>")
def export_brand(slug: str, format: str):
    if slug not in SCRAPERS:
        return jsonify({"error": f"Unknown scraper: {slug}"}), 404
    if format not in {"json", "csv"}:
        return jsonify({"error": "Export format must be json or csv."}), 404
    products = _read_products(slug)
    if not products:
        return jsonify({"error": "No products are available to export."}), 404
    _save_products(slug, products)
    export_file = _data_file(slug, format)
    mime_type = "application/json" if format == "json" else "text/csv"
    return send_file(export_file, mimetype=mime_type, as_attachment=True)


@app.get("/api/export/<format>")
def export_all(format: str):
    if format not in {"json", "csv"}:
        return jsonify({"error": "Export format must be json or csv."}), 404
    products = [
        {**product, "_source_brand": slug}
        for slug in SCRAPERS
        for product in _read_products(slug)
    ]
    if not products:
        return jsonify({"error": "No products are available to export."}), 404
    if format == "json":
        payload = json.dumps(products, ensure_ascii=False, indent=2)
        return send_file(
            io.BytesIO(payload.encode("utf-8")),
            mimetype="application/json",
            as_attachment=True,
            download_name="all_products.json",
        )

    columns = list(dict.fromkeys(key for product in products for key in product))
    output = io.StringIO()
    writer = csv.DictWriter(output, fieldnames=columns, extrasaction="ignore")
    writer.writeheader()
    for product in products:
        writer.writerow({
            key: json.dumps(value, ensure_ascii=False) if isinstance(value, (dict, list)) else value
            for key, value in product.items()
        })
    return send_file(
        io.BytesIO(output.getvalue().encode("utf-8")),
        mimetype="text/csv",
        as_attachment=True,
        download_name="all_products.csv",
    )


@app.get("/api/orders")
def list_orders():
    import order_tracking
    from order_log import masked, read_orders_full
    reveal = request.args.get("reveal") == "1"
    orders = [r for r in read_orders_full() if _owned(r)]  # a client sees only their own orders
    if reveal:
        import db
        from order_log import readable_address
        db.audit("orders_reveal_pii", "orders", f"{len(orders)} rows")
        # 17 Dec 2026: the full address as one readable line, never the raw stored dict
        orders = [{**row, "delivery_address": readable_address(row.get("delivery_address", ""))} for row in orders]
    else:
        orders = [masked(row) for row in orders]  # personal data masked in the summary view
    tracking = order_tracking.load()
    import order_cancel
    cancel_jobs = order_cancel.jobs()
    import order_invoices
    invoice_jobs = order_invoices.jobs()
    for row in orders:  # live status from the store's My Orders page (order_tracking.py)
        t = tracking.get(row.get("order_id") or "", {})
        row["tracking_stage"] = t.get("stage", "")
        row["tracking_detail"] = t.get("detail", "")
        row["tracking_checked_at"] = t.get("checked_at", "")
        row["refund"] = t.get("refund", "")  # 18 Dec 2026: the store's own refund words after a cancel
        row["cancel_state"] = cancel_jobs.get(row.get("order_id") or "", {})
        row["invoice_state"] = invoice_jobs.get(row.get("order_id") or "", {})
        row["invoice_saved"] = bool(order_invoices.file_for(row.get("store", ""), row.get("order_id") or ""))
        row["invoice_extras"] = order_invoices.extra_files(row.get("store", ""), row.get("order_id") or "") if row["invoice_saved"] else []
    _add_profile_names(orders, masked_view=not reveal)
    return jsonify({"count": len(orders), "orders": orders, "tracking_running": order_tracking.is_running(),
                    "masked": not reveal})


def _add_profile_names(orders, masked_view: bool = True) -> None:
    """18 Dec 2026: each order row gets the profile's name and its person (one lookup table per request)."""
    import re as _re
    import account_setup
    try:
        index = account_setup.profile_index()
    except Exception:  # noqa: BLE001  (a broken setup file never hides the orders)
        index = {}
    for row in orders:
        try:
            item = index.get((account_setup.store_key(row.get("store")), int(row.get("account") or 0))) or {}
        except (TypeError, ValueError):
            item = {}
        name = item.get("label", "")
        if masked_view:
            name = _re.sub(r"\b(\d{2})\d{6}(\d{2})\b", r"\1******\2", name)
        row["profile_name"] = name
        row["person"] = item.get("person", "")
        row["person_id"] = item.get("person_id", "")


@app.get("/api/orders/<int:row_id>/events")
def order_event_history(row_id: int):
    from order_log import order_events, read_orders_full
    row = next((r for r in read_orders_full() if int(r.get("row_id") or 0) == row_id), None)
    if row is None or not _owned(row):
        return jsonify({"error": "Order row not found."}), 404
    return jsonify({"row_id": row_id, "events": order_events(row_id)})


@app.get("/api/orders/timeline")
def order_timeline_route():
    """18 Dec 2026 (Order timeline, My Orders): the recorded steps of one order row (created -> updates -> now), oldest
    first. A client reads only their own rows (404 otherwise, as for the other order routes); the admin all."""
    from order_log import order_timeline
    found = order_timeline(request.args.get("recorded_at", ""), request.args.get("store", ""))
    if found is None or not _owned(found["row"]):
        return jsonify({"error": "Order row not found."}), 404
    return jsonify({"store": found["row"]["store"], "recorded_at": found["row"]["recorded_at"], "events": found["events"]})


@app.post("/api/orders/tracking/refresh")
def refresh_order_tracking():
    import order_tracking
    if order_tracking.is_running():
        return jsonify({"status": "busy", "message": "Order tracking is already running."}), 409
    threading.Thread(target=order_tracking.refresh, daemon=True).start()
    return jsonify({"status": "started"}), 202


@app.post("/api/orders/cancel")
def cancel_order_route():
    import order_cancel
    payload = request.get_json(silent=True)
    if not isinstance(payload, dict) or payload.get("confirm") is not True:
        return jsonify({"error": "Send confirm: true to cancel an order on the store."}), 400
    rows = [r for r in read_orders() if r.get("recorded_at") == payload.get("recorded_at") and r.get("store") == payload.get("store")]
    if len(rows) != 1 or not _owned(rows[0]):
        return jsonify({"error": "Order row not found."}), 404
    try:
        return jsonify(order_cancel.start(rows[0])), 202
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    except RuntimeError as exc:
        return jsonify({"error": str(exc)}), 409


_CANCEL_TODAY: dict = {"state": "idle"}


def _cancel_today_rows():
    from datetime import datetime as _dt
    today = _dt.now().strftime("%Y-%m-%d")
    return [r for r in read_orders() if str(r.get("recorded_at") or "").startswith(today) and r.get("order_id")
            and r.get("status") in ("Confirmed", "Cancel not confirmed") and _owned(r)]


@app.get("/api/orders/cancel-today")
def cancel_today_status_route():
    """What 'Cancel all of today's orders' would cancel, and the progress of a running one (18 Dec 2026)."""
    rows = _cancel_today_rows()
    return jsonify({**_CANCEL_TODAY, "candidates": [{"store": r.get("store"), "order_id": r.get("order_id"),
                                                    "total": r.get("total_amount"), "recorded_at": r.get("recorded_at")} for r in rows]})


@app.post("/api/orders/cancel-today")
def cancel_today_route():
    """Cancel every order placed today that is still confirmed, ONE AT A TIME through the verified cancel flow (each is
    re-read on the store; a store that still shows it active marks the row 'Cancel not confirmed'). Owner ask, 17-18 Dec."""
    import order_cancel
    payload = request.get_json(silent=True)
    if not isinstance(payload, dict) or payload.get("confirm") is not True:
        return jsonify({"error": "Send confirm: true to cancel today's orders on the stores."}), 400
    if _CANCEL_TODAY.get("state") == "running":
        return jsonify({"error": "Already cancelling today's orders."}), 409
    rows = _cancel_today_rows()
    if not rows:
        return jsonify({"status": "nothing", "message": "No confirmed order from today to cancel."})
    _CANCEL_TODAY.clear()
    _CANCEL_TODAY.update(state="running", total=len(rows), done=0, results=[])

    def worker():
        for row in rows:
            oid = row.get("order_id")
            try:
                order_cancel.start(row)
                for _ in range(400):  # up to ~10 min per order
                    time.sleep(1.5)
                    job = order_cancel.jobs().get(oid, {})
                    if job.get("state") in ("done", "error"):
                        break
                job = order_cancel.jobs().get(oid, {})
                result = {"store": row.get("store"), "order_id": oid, "state": job.get("state") or "unknown",
                          "message": (job.get("message") or "")[:200]}
            except Exception as exc:  # noqa: BLE001
                result = {"store": row.get("store"), "order_id": oid, "state": "error", "message": str(exc)[:200]}
            _CANCEL_TODAY["results"].append(result)
            _CANCEL_TODAY["done"] = len(_CANCEL_TODAY["results"])
        _CANCEL_TODAY["state"] = "finished"

    threading.Thread(target=worker, daemon=True).start()
    return jsonify({"status": "started", "total": len(rows)}), 202


_CARD_METHODS_REBUY = ("cards", "card", "credit_debit", "emi")


def _rebuy_choice(row: dict, method: str):
    """The original order's card (card_index found by its last 4 in today's card list, + card_last4 so /bulk/start
    re-checks it) and address (address_id when it came from the address book, address_mode 'own' when it was the
    profile's own saved address). A refusal text when the card or the address is no longer saved."""
    import ast
    import delivery_addresses
    out: dict = {}
    if method == "netbanking":
        # 27 Dec 2026 (coordinator decision): the original order's bank when the row recorded one, else the bank saved
        # in Account Setup -> Payment defaults; never a hard-coded bank
        bank = " ".join(str(row.get("bank_name") or "").split())
        if not bank:
            try:
                from accounts import setup_defaults
                bank = " ".join(str((setup_defaults() or {}).get("netbanking_bank") or "").split())
            except Exception:  # noqa: BLE001
                bank = ""
        if not bank:
            return ("No Net Banking bank is known for this re-buy: save your bank in Account Setup -> Payment defaults "
                    "(or re-buy from the order window). Nothing was started.")
        out["bank_name"] = bank
    if method in _CARD_METHODS_REBUY:
        last4 = re.sub(r"\D", "", str(row.get("card_last4") or ""))[-4:]
        if len(last4) != 4:
            return "This order does not say which card paid for it, so it cannot be re-bought by card. Use the order window."
        try:  # the same card list /bulk/start validates against (the store engine's)
            store_key = {"Reliance Digital": "reliance"}.get(row.get("store"), str(row.get("store") or "").lower())
            cards = ENGINES[store_key].available_cards()
        except Exception as exc:  # noqa: BLE001
            return f"The saved cards could not be read ({exc}); nothing was started."
        hits = [i for i, c in enumerate(cards) if str(c.get("last4") or "")[-4:] == last4 and not c.get("test")]
        if len(hits) != 1:
            return (f"The card ending {last4} used for this order is not saved any more" if not hits else
                    f"Two saved cards end in {last4}") + ", so the re-buy was not started. Use the order window."
        out.update(card_index=hits[0], card_last4=last4)
    raw = row.get("delivery_address")
    address = raw
    if isinstance(raw, str) and raw.strip().startswith("{"):
        try:
            address = ast.literal_eval(raw)
        except Exception:  # noqa: BLE001
            address = raw
    if isinstance(address, dict) and address.get("id"):
        if not delivery_addresses.get_for(address["id"], _current_user_for_rebuy()):
            return (f"The delivery address of this order ({address.get('label') or address.get('pincode') or 'chosen'}) "
                    "is no longer in the address book, so the re-buy was not started. Use the order window.")
        out["address_id"] = str(address["id"])
    elif isinstance(address, str) and address.strip().lower().startswith("profile's own saved address"):
        out["address_mode"] = delivery_addresses.OWN
    return out


def _current_user_for_rebuy():
    from flask import g
    return getattr(g, "user", None)  # the same user /bulk/start resolves the address for (None outside a request)


@app.post("/api/orders/rebuy")
def rebuy_order_route():
    """17 Dec 2026 (owner): re-buy a cancelled order (seller cancellation) on the OTHER signed-in profiles of that store,
    same product / quantity / payment method / GST. A person presses it and confirms; it is never automatic."""
    import account_setup
    from automation.unified_automation import MAX_ACCOUNTS
    payload = request.get_json(silent=True)
    if not isinstance(payload, dict):
        return jsonify({"error": "The request body must be a JSON object."}), 400
    rows = [r for r in read_orders() if r.get("recorded_at") == payload.get("recorded_at") and r.get("store") == payload.get("store")]
    if len(rows) != 1 or not _owned(rows[0]):
        return jsonify({"error": "Order row not found."}), 404
    row = rows[0]
    if payload.get("confirm") is not True:
        return jsonify({"error": "Confirm the re-buy first."}), 400
    if str(row.get("status") or "") != "Cancelled":
        return jsonify({"error": "Only a cancelled order can be re-bought."}), 400
    store_key = {"Reliance Digital": "reliance"}.get(row["store"], str(row["store"]).lower())
    if store_key not in ("flipkart", "amazon", "jiomart", "croma", "reliance"):
        return jsonify({"error": f"{row['store']} is not an ordering store."}), 400
    own = int(row.get("account") or 0)
    accounts = [a for a in range(1, MAX_ACCOUNTS + 1)
                if a != own and account_setup.signin_state(store_key, a).get("signed_in") is True]
    if not accounts:
        return jsonify({"error": f"No other signed-in {row['store']} profile to re-buy on."}), 409
    qty = max(1, int(row.get("quantity") or 1))
    method = str(row.get("payment_method") or "cod").lower()
    # 27 Dec 2026 (edge-case review R5-F2 / R2 #6): the re-buy carries the ORIGINAL order's card and address. It used to
    # send card_index 0 (the first card in the list - a test card, or whichever real card came first) and no address
    # (refused whenever the address book has entries; otherwise each profile's default instead of the order's address).
    choice = _rebuy_choice(row, method)
    if isinstance(choice, str):
        return jsonify({"error": choice}), 409
    body = {"product_name": row.get("product_name") or "", "product_url": row.get("product_url") or "",
            "fill_mode": True, "fallback_methods": False, "max_orders_per_profile": 1, "tries_per_profile": 2,
            # 27 Dec 2026 (public app): no auto_approve_* here, so settings.json approve_each_order decides like any
            # Buy (installed app: each re-buy order waits for Approve; developer checkout: goes on by itself as before)
            "expected_price": row.get("unit_price") or None,
            "payment_method": method, "upi_id": "", "bank_name": choice.pop("bank_name", ""),
            "card_index": 0, "gst_number": row.get("gst_number") or "", "gst_business_name": "",
            "total_units": qty, "units_per_order": qty, "accounts": accounts,
            "confirm_bulk": True, "confirm_total_units": str(qty), "pause_seconds": 5, **choice}
    import urllib.request
    req = urllib.request.Request(f"http://127.0.0.1:{request.environ.get('SERVER_PORT') or 5077}/api/automation/{store_key}/bulk/start",
                                 method="POST", data=json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json",
                                          "X-SaleFox-Token": request.headers.get("X-SaleFox-Token", ""),
                                          "Cookie": request.headers.get("Cookie", "")})
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            started = json.loads(resp.read() or b"{}")
    except urllib.error.HTTPError as exc:
        return jsonify({"error": (json.loads(exc.read() or b"{}") or {}).get("error") or f"bulk start failed ({exc.code})"}), 409
    return jsonify({"status": "started", "batch": started.get("id"), "accounts": accounts, "quantity": qty,
                    "message": f"Re-buy started on profile(s) {', '.join(map(str, accounts))}: {qty} unit(s) of "
                               f"'{(row.get('product_name') or '')[:60]}' by {method}. Watch it on the Dashboard."}), 202


@app.post("/api/orders/invoice")
def invoice_order_route():
    """16 Dec 2026 (client, PRD 20): fetch this order's invoice PDF through the profile's Chrome; served below."""
    import order_invoices
    payload = request.get_json(silent=True)
    if not isinstance(payload, dict):
        return jsonify({"error": "The request body must be a JSON object."}), 400
    rows = [r for r in read_orders() if r.get("recorded_at") == payload.get("recorded_at") and r.get("store") == payload.get("store")]
    if len(rows) != 1 or not _owned(rows[0]):
        return jsonify({"error": "Order row not found."}), 404
    try:
        return jsonify(order_invoices.start(rows[0])), 202
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    except RuntimeError as exc:
        return jsonify({"error": str(exc)}), 409


def _invoice_allowed(store_name: str, order_id: str) -> bool:
    """18 Dec 2026 (Phase 2 security): a saved invoice / store document is served only for an order the user owns."""
    if _is_admin():
        return True
    return any(str(r.get("order_id") or "") == str(order_id) and r.get("store") == store_name and _owned(r)
               for r in read_orders())


@app.get("/api/orders/invoice/<store>/<order_id>")
def invoice_file_route(store: str, order_id: str):
    import order_invoices
    store_name = {"flipkart": "Flipkart", "amazon": "Amazon", "jiomart": "JioMart", "croma": "Croma",
                  "reliance": "Reliance Digital", "reliance-digital": "Reliance Digital"}.get(store.lower(), store)
    if not _invoice_allowed(store_name, order_id):
        return jsonify({"error": "No invoice has been saved for this order yet."}), 404  # not this user's order: same answer as 'none'
    path = order_invoices.file_for(store_name, order_id)
    if path is None:
        return jsonify({"error": "No invoice has been saved for this order yet."}), 404
    return send_file(str(path), mimetype="application/pdf", as_attachment=True, download_name=f"{order_id}.pdf")


@app.get("/api/orders/invoice/<store>/<order_id>/<part>")
def invoice_extra_route(store: str, order_id: str, part: str):
    """Other documents saved with the invoice (Amazon: packing slip with IMEI, credit note)."""
    import order_invoices
    store_name = {"flipkart": "Flipkart", "amazon": "Amazon", "jiomart": "JioMart", "croma": "Croma",
                  "reliance": "Reliance Digital", "reliance-digital": "Reliance Digital"}.get(store.lower(), store)
    if not _invoice_allowed(store_name, order_id):
        return jsonify({"error": "That document has not been saved for this order."}), 404  # not this user's order: same answer as 'none'
    path = order_invoices.extra_file(store_name, order_id, part)
    if path is None:
        return jsonify({"error": "That document has not been saved for this order."}), 404
    return send_file(str(path), mimetype="application/pdf", as_attachment=True, download_name=f"{order_id}_{part}.pdf")


@app.post("/api/orders/return")
def return_order_route():
    import order_returns
    payload = request.get_json(silent=True)
    if not isinstance(payload, dict):
        return jsonify({"error": "The request body must be a JSON object."}), 400
    rows = [r for r in read_orders() if r.get("recorded_at") == payload.get("recorded_at") and r.get("store") == payload.get("store")]
    if len(rows) != 1 or not _owned(rows[0]):
        return jsonify({"error": "Order row not found."}), 404
    try:
        return jsonify(order_returns.open_return_page(rows[0])), 200
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    except RuntimeError as exc:
        return jsonify({"error": str(exc)}), 409


@app.post("/api/orders/update")
def update_order_route():
    payload = request.get_json(silent=True)
    if not isinstance(payload, dict):
        return jsonify({"error": "The request body must be a JSON object."}), 400
    from order_log import update_order
    changes = {k: payload[k] for k in ("order_id", "status", "status_title", "details") if k in payload}
    try:
        row = update_order(str(payload.get("recorded_at", "")), str(payload.get("store", "")), changes)
    except KeyError as exc:
        return jsonify({"error": str(exc).strip("\"")}), 404
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    return jsonify(row)


@app.get("/api/orders/export.csv")
def export_orders():
    return send_file(
        io.BytesIO(export_csv_text().encode("utf-8-sig")),  # BOM so Excel shows ₹ and names correctly
        mimetype="text/csv",
        as_attachment=True,
        download_name="orders.csv",
    )


@app.get("/api/orders/export.xlsx")
def export_orders_xlsx():
    """16 Dec 2026 (client): the orders as an Excel sheet after ordering — one row per order, PRD columns."""
    import order_log
    # 18 Dec 2026 (Phase 2 security): a client gets only their own orders; the admin all of them.
    # 29 Dec 2026: read_orders_full - read_orders() has no unit_price / total_amount (those columns were blank)
    rows = [r for r in order_log.read_orders_full() if _owned(r)]
    return send_file(io.BytesIO(order_log.export_xlsx_bytes(rows)),
                     mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                     as_attachment=True, download_name="orders.xlsx")


@app.get("/api/orders/export-client.xlsx")
def export_orders_client_xlsx():
    """29 Dec 2026 (owner): the same orders in the client's own sheet format (client_sheet.py: 24 columns, placed
    orders only). Same ownership rule as orders.xlsx; read_orders_full carries the totals (NET LANDING)."""
    import client_sheet
    from order_log import read_orders_full
    return send_file(io.BytesIO(client_sheet.export_client_xlsx_bytes([r for r in read_orders_full() if _owned(r)])),
                     mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                     as_attachment=True, download_name="orders-client-format.xlsx")


# 19 Dec 2026: Test checkout on the 5 brand stores (automation/brand_checkout). Runs in the store's own profile; with no
# signed-in account it stops at the store's sign-in page. Never pays (Test only).
def _brand_service():
    import sys as _sys
    _sys.path.insert(0, str(Path(__file__).resolve().parent / "automation"))
    from brand_checkout import service
    return service


@app.post("/api/brand/<store>/test")
def brand_test_start(store: str):
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify({"error": "Send the test as a JSON object."}), 400
    try:
        account = int(data.get("account") or 1)
        quantity = max(1, min(20, int(data.get("quantity") or 1)))
    except (TypeError, ValueError):
        return jsonify({"error": "account and quantity must be numbers."}), 400
    store = "xiaomi" if str(store).lower() == "mi" else str(store).lower()
    if not _is_admin():
        import account_setup
        try:
            account_setup.require_owner(store, account, _user())
        except PermissionError as exc:
            return jsonify({"error": str(exc)}), 403
    import delivery_addresses
    address = None
    if data.get("address_id"):
        address = delivery_addresses.get_for(data.get("address_id"), _user())
        if not address:
            return jsonify({"error": "The chosen delivery address was not found."}), 404
    else:  # 19 Dec 2026: Test checkout from a product card: the user's first saved address (guest checkout needs one)
        mine = delivery_addresses.list_for(_user())
        address = mine[0] if mine else None
    try:
        out = _brand_service().start_test(
            store, account, str(data.get("product_url") or ""), product_name=str(data.get("product_name") or "")[:200],
            variant=data.get("variant") if isinstance(data.get("variant"), dict) else None,
            pincode=str(data.get("pincode") or (address or {}).get("pincode") or "")[:6], quantity=quantity,
            keep_title=str(data.get("keep_title") or "")[:200], user=_user(), address=address,
            gst_number=str(data.get("gst_number") or "")[:15], payment_method=str(data.get("payment_method") or "")[:20],
            place_order=data.get("place_order") is True and _is_admin(),
            confirm_total=str(data.get("confirm_total") or "")[:20])
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 409 if "busy" in str(exc) or "already running" in str(exc) else 400
    return jsonify(out), 202


@app.get("/api/brand/<store>/test")
def brand_test_status(store: str):
    st = _brand_service().status("xiaomi" if store.lower() == "mi" else store.lower())
    if st.get("owner") and not _is_admin() and st.get("owner") != _user()["username"]:
        return jsonify({"state": "idle", "other_user": True})
    return jsonify(st)


@app.post("/api/brand/<store>/test/stop")
def brand_test_stop(store: str):
    service = _brand_service()
    key = "xiaomi" if store.lower() == "mi" else store.lower()
    st = service.status(key)
    if st.get("owner") and not _is_admin() and st.get("owner") != _user()["username"]:
        return jsonify({"error": "This test was started by another user."}), 403
    return jsonify({"stopped": service.stop(key)})


@app.get("/api/price-watch")
def list_price_watches():
    return jsonify({
        "watches": price_watch.list_watches(_user()),
        "checking": price_watch.is_checking(),
        "interval_minutes": PRICE_WATCH_INTERVAL_MIN,
        # 28 Dec 2026: the page says whether price drops are also e-mailed (never the password, recipient masked)
        "email": {"configured": smtp_mail.configured(), "to": smtp_mail.masked_recipient() if smtp_mail.configured() else ""},
    })


@app.post("/api/price-watch")
def add_price_watch():
    payload = request.get_json(silent=True)
    if not isinstance(payload, dict):
        return jsonify({"error": "The request body must be a JSON object."}), 400
    try:
        watch = price_watch.add_watch(
            store=payload.get("store"),
            product_url=payload.get("product_url"),
            title=payload.get("title"),
            price=payload.get("price"),
            query=payload.get("query", ""),
            target_price=payload.get("target_price"),
            min_drop_amount=payload.get("min_drop_amount"),
            min_drop_percent=payload.get("min_drop_percent"),
            user=_user(),
        )
    except (TypeError, ValueError) as exc:
        return jsonify({"error": str(exc)}), 400
    return jsonify(watch), 201


@app.patch("/api/price-watch/<watch_id>")
def update_price_watch(watch_id: str):
    payload = request.get_json(silent=True)
    if not isinstance(payload, dict):
        return jsonify({"error": "The request body must be a JSON object."}), 400
    try:
        watch = price_watch.update_watch(watch_id, payload.get("target_price"), payload.get("min_drop_amount"),
                                         payload.get("min_drop_percent"), user=_user())
    except KeyError:
        return jsonify({"error": "Watch not found."}), 404
    except (TypeError, ValueError) as exc:
        return jsonify({"error": str(exc)}), 400
    return jsonify(watch)


@app.delete("/api/price-watch/<watch_id>")
def delete_price_watch(watch_id: str):
    if not price_watch.remove_watch(watch_id, _user()):
        return jsonify({"error": "Watch not found."}), 404
    return jsonify({"status": "removed"})


@app.post("/api/price-watch/check")
def check_price_watches():
    payload = request.get_json(silent=True) or {}
    if price_watch.is_checking():
        return jsonify({"status": "busy", "message": "A price check is already running."}), 409
    only_id = payload.get("id") if isinstance(payload, dict) else None
    threading.Thread(target=price_watch.check_all, kwargs={"only_id": only_id}, daemon=True).start()
    return jsonify({"status": "started"}), 202


@app.get("/api/price-alerts")
def list_price_alerts():
    alerts = price_watch.list_alerts(_user())
    return jsonify({"alerts": alerts, "unread": sum(1 for a in alerts if not a.get("read"))})


@app.post("/api/price-alerts/read")
def read_price_alerts():
    return jsonify({"marked_read": price_watch.mark_alerts_read(_user())})


# ---------------- Phase 0: account setup from the dashboard (account_setup.py) ----------------
def _setup_call(fn, *args, **kwargs):
    import account_setup
    try:
        return jsonify(fn(*args, **kwargs)), 200
    except account_setup.SetupError as exc:
        return jsonify({"error": str(exc)}), 400
    except PermissionError as exc:
        return jsonify({"error": str(exc)}), 403
    except RuntimeError as exc:
        return jsonify({"error": str(exc)}), 409


def _user():
    from flask import g
    return getattr(g, "user", None) or {"username": "admin", "role": "admin"}


def _is_admin() -> bool:
    return _user().get("role") == "admin"


def _owned(row) -> bool:
    """A client sees / acts on only the orders they started; the admin on all."""
    return _is_admin() or (row.get("owner") or "") == _user()["username"]


@app.get("/api/setup/keep-signed-in")
def keep_signed_in_route():
    """18 Dec 2026: profiles the keep-alive found signed out today and not signed in again since."""
    import account_setup, keep_signed_in
    items = keep_signed_in.signed_out_warnings()
    if not _is_admin():
        items = [i for i in items if account_setup.owner_of(i["store"], i["account"]) == _user()["username"]]
    on = bool(os.environ.get("SALEFOX_KEEPALIVE_HOURS")) and keep_signed_in.interval_hours() > 0
    # 18 Dec 2026: the last pass (scheduled or "check all now") and the manual pass state
    last = keep_signed_in.last_run()
    manual = keep_signed_in.manual_status()
    if not _is_admin():
        mine = lambda i: account_setup.owner_of(i.get("store", ""), i.get("account") or 0) == _user()["username"]
        if last:
            last = {**last, "newly_signed_out": [i for i in last["newly_signed_out"] if mine(i)]}
        if manual.get("result"):
            manual = {**manual, "result": {**manual["result"], "checked": [i for i in manual["result"].get("checked") or [] if mine(i)],
                                           "skipped": [i for i in manual["result"].get("skipped") or [] if mine(i)],
                                           "newly_signed_out": [i for i in manual["result"].get("newly_signed_out") or [] if mine(i)],
                                           "not_signed_in": [i for i in manual["result"].get("not_signed_in") or [] if mine(i)]}}
    return jsonify({"warnings": items, "hours": keep_signed_in.interval_hours() if on else 0,
                    "checking": keep_signed_in.current_check(), "last_run": last, "manual": manual,
                    "scheduler_running": keep_signed_in.scheduler_running()})


@app.post("/api/setup/keep-signed-in/run")
def keep_signed_in_run_route():
    """18 Dec 2026: 'Check all sign-ins now' (admin): one keep-alive pass in the background, only when every store is
    idle (409 otherwise). Opens every configured profile (28 Dec 2026: not only those recorded signed in) one at a time,
    reads its account page, closes it. Never types anything."""
    import keep_signed_in
    if not _is_admin():
        return jsonify({"error": "Only the admin can check all sign-ins."}), 403
    result = keep_signed_in.start_manual_run(by=_user().get("username", ""))
    return jsonify(result), (202 if result.get("started") else 409)


@app.get("/api/setup/people")
def setup_people_route():
    """18 Dec 2026: person records across stores + suggested links (profiles sharing a login phone / email).
    Phones are masked (last 4) unless ?reveal=1."""
    import account_setup
    reveal = request.args.get("reveal") == "1"
    if reveal:
        import db
        db.audit("people_reveal_pii", "people", _user().get("username", ""))
    return _setup_call(account_setup.list_people, _user(), reveal)


@app.post("/api/setup/people")
def setup_people_save_route():
    """{action: 'save' (default), id?, name, phone, email, links: {store: account}} | {action: 'delete', id} |
    {action: 'accept_suggestions', keys: [...] | 'all'}."""
    import account_setup
    d = request.get_json(silent=True)
    if not isinstance(d, dict):
        return jsonify({"error": "Send a JSON object."}), 400
    action = str(d.get("action") or "save")
    if action == "delete":
        return _setup_call(account_setup.delete_person, d.get("id"), _user())
    if action == "accept_suggestions":
        return _setup_call(account_setup.accept_suggestions, d.get("keys", "all"), _user())
    if action != "save":
        return jsonify({"error": f"Unknown action '{action}'."}), 400
    return _setup_call(account_setup.save_person, d, _user())


@app.post("/api/setup/profile")
def setup_profile_edit_route():
    """18 Dec 2026: edit one profile's name and / or contact email: {store, account, name?, email?}."""
    import account_setup
    d = request.get_json(silent=True)
    if not isinstance(d, dict):
        return jsonify({"error": "Send {store, account, name, email}."}), 400
    return _setup_call(account_setup.save_profile, d.get("store"), d.get("account"), d.get("name"), d.get("email"), _user())


@app.get("/api/setup/ready")
def setup_ready_route():
    """18 Dec 2026: ready matrix person x store from the records (nothing is opened)."""
    import account_setup
    return _setup_call(account_setup.ready_matrix, _user())


@app.get("/api/setup/overview")
def setup_overview_route():
    import account_setup
    return _setup_call(account_setup.overview, _user())


@app.get("/api/setup/first-run")
def setup_first_run_route():
    """27 Dec 2026 (public app step 11): should the guided first-run setup open, where to resume it, and counts."""
    import account_setup
    return _setup_call(account_setup.first_run_state, _user())


@app.put("/api/setup/first-run")
def setup_first_run_save_route():
    """Save guided-setup progress {status?, step?, stores?, skipped?, completed?, restart?} and / or the
    'Show advanced options' toggle {advanced: bool}. Admin only (the local user is the admin)."""
    import account_setup
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify({"error": "Send a JSON object."}), 400
    return _setup_call(account_setup.save_first_run, data, _user())


@app.post("/api/setup/validate")
def setup_validate_route():
    """{kind: phone | email | login | pin | gstin | expiry | card_number, value, store?} -> {ok, message}.
    Nothing is saved or logged (the value may be a card number)."""
    import account_setup
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify({"error": "Send {kind, value}."}), 400
    return _setup_call(account_setup.validate_field, data.get("kind"), data.get("value"), data.get("store", ""))


@app.get("/api/automation/<store>/preflight")
def preflight_route(store):
    """Before Buy (18 Dec 2026, owner): which profiles of this store can take an order now: signed in (with the date it
    was last checked) and not on the 3-hour skip list (with the reason). Facts only; nothing is opened or clicked."""
    import time as _t
    import account_setup
    import bulk_fill
    key = "reliance" if store.lower().startswith("reliance") else store.lower()
    try:
        overview = account_setup.overview(_user())
    except Exception as exc:  # noqa: BLE001
        return jsonify({"error": str(exc)[:200]}), 500
    stores = overview.get("stores") or {}
    entry = stores.get(key) or stores.get("reliance-digital" if key == "reliance" else key) or {}
    blocks = bulk_fill._load_blocks()
    now = _t.time()
    out = []
    for p in entry.get("profiles") or []:
        acc = p.get("account")
        signin = p.get("signin") or {}
        b = blocks.get(f"{key}:{acc}")
        skipped = bool(b and float(b.get("until", 0)) > now)
        out.append({"account": acc, "label": p.get("label") or "", "person": (p.get("person") or {}).get("name", ""),
                    "signed_in": signin.get("signed_in"),
                    "signin_checked_at": signin.get("checked_at") or "",
                    "skipped": skipped, "skip_reason": (b or {}).get("reason", "") if skipped else "",
                    "skip_until": _t.strftime("%H:%M", _t.localtime(float(b["until"]))) if skipped else ""})
    ready = [p for p in out if p["signed_in"] is not False and not p["skipped"]]
    return jsonify({"store": key, "profiles": out, "ready": len(ready), "total": len(out),
                    "skipped": [p["account"] for p in out if p["skipped"]],
                    "signed_out": [p["account"] for p in out if p["signed_in"] is False]})


@app.put("/api/setup/profiles/<store>")
def setup_profiles_route(store):
    import account_setup
    data = request.get_json(silent=True)
    if not isinstance(data, dict) or not isinstance(data.get("profiles"), list):
        return jsonify({"error": "Send {profiles: [...]}."}), 400
    return _setup_call(account_setup.save_profiles, store.lower(), data["profiles"], _user())


@app.put("/api/setup/cards")
def setup_cards_route():
    import account_setup
    data = request.get_json(silent=True)
    if not isinstance(data, dict) or not isinstance(data.get("cards"), list):
        return jsonify({"error": "Send {cards: [...]}."}), 400
    return _setup_call(account_setup.save_cards, data["cards"])


# 28 Dec 2026 (owner): a store profile's sign-in password can be saved (encrypted, credentials.py) for a later sign-in
# filler. The API only ever says saved yes / no: the password is never returned, logged or echoed in an error.
def _password_target(store, account):
    import account_setup
    store = str(store or "").lower()
    store = "reliance" if store.startswith("reliance") else store
    if store not in account_setup.STORES:
        raise account_setup.SetupError("Unknown store.")
    try:
        account = int(account)
    except (TypeError, ValueError):
        raise account_setup.SetupError("The profile must be a number.") from None
    account_setup.require_owner(store, account, _user())
    return store, account


@app.get("/api/setup/passwords")
def setup_passwords_route():
    """[{store, account, saved: true}] for the profiles this user may see (never a password)."""
    import account_setup
    import credentials
    user = _user()
    rows = credentials.list_saved()
    if user.get("role") != "admin":
        rows = [r for r in rows if account_setup.owner_of(r["store"], r["account"]) == user.get("username")]
    return jsonify({"passwords": rows})


@app.put("/api/setup/passwords/<store>/<int:account>")
def setup_password_save_route(store, account):
    import account_setup
    import credentials
    data = request.get_json(silent=True)
    if not isinstance(data, dict) or not isinstance(data.get("password"), str):
        return jsonify({"error": "Send {password: \"...\"}."}), 400

    def save():
        target = _password_target(store, account)
        if not account_setup.owner_of(*target):
            raise account_setup.SetupError("Save this profile first, then save its password.")
        try:
            return credentials.set_password(*target, data["password"])
        except credentials.CredentialError as exc:
            raise account_setup.SetupError(str(exc)) from None
        except credentials.secret_store.SecretStoreError as exc:
            raise RuntimeError(f"The password could not be saved securely on this computer: {exc}") from None
    return _setup_call(save)


@app.delete("/api/setup/passwords/<store>/<int:account>")
def setup_password_delete_route(store, account):
    import account_setup
    import credentials

    def remove():
        target = _password_target(store, account)
        try:
            removed = credentials.delete_password(*target)
        except credentials.CredentialError as exc:
            raise account_setup.SetupError(str(exc)) from None
        return {"store": target[0], "account": target[1], "saved": False, "removed": removed}
    return _setup_call(remove)


@app.put("/api/setup/defaults")
def setup_defaults_route():
    import account_setup
    data = request.get_json(silent=True) or {}
    return _setup_call(account_setup.save_defaults, data.get("netbanking_bank", ""), data.get("upi_id", ""))


# 28 Dec 2026: import profiles / cards / addresses / payment defaults from a CSV or Excel file, and move all data to
# another computer with a passphrase-protected data file (data_import.py, data_bundle.py; docs/USER_GUIDE.md).
# Admin only (security.ADMIN_ONLY). Files arrive as base64 inside JSON and are parsed in memory: never written to disk.
# Nothing is saved before /import/confirm; passwords, CVVs and card numbers are never sent back.
DATA_FILE_MAX_BYTES = 30 * 1024 * 1024


def _import_call(fn, *args):
    import data_bundle
    import data_import
    try:
        return jsonify(fn(*args)), 200
    except data_bundle.WrongPassphrase as exc:
        return jsonify({"error": str(exc), "wrong_passphrase": True}), 400
    except (data_import.ImportError_, data_bundle.BundleError) as exc:
        return jsonify({"error": str(exc)}), 400


def _uploaded_file(data: dict):
    """(filename, bytes) from {filename, content_base64}; (None, error response) when missing / unreadable."""
    import base64
    import binascii
    content = data.get("content_base64")
    if not isinstance(content, str) or not content:
        return None, (jsonify({"error": "Choose a file to upload."}), 400)
    try:
        raw = base64.b64decode(content.split(",", 1)[-1], validate=True)
    except (binascii.Error, ValueError):
        return None, (jsonify({"error": "The file could not be read; choose it again."}), 400)
    return (str(data.get("filename") or "")[:200], raw), None


@app.get("/api/setup/import/template")
def setup_import_template_route():
    import data_import
    if request.args.get("format", "xlsx") == "csv":
        return send_file(io.BytesIO(data_import.template_csv()), mimetype="text/csv", as_attachment=True,
                         download_name="scalefox-import-template.csv")
    return send_file(io.BytesIO(data_import.template_xlsx()), as_attachment=True,
                     mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                     download_name="scalefox-import-template.xlsx")


@app.post("/api/setup/import/preview")
def setup_import_preview_route():
    """{filename, content_base64} (.csv / .xlsx) -> checked rows + token. Nothing is saved."""
    import data_import
    request.max_content_length = 3 * 1024 * 1024  # a 1.5 MB file as base64 in JSON
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify({"error": "Send {filename, content_base64}."}), 400
    upload, error = _uploaded_file(data)
    if error:
        return error
    return _import_call(data_import.preview_file, upload[0], upload[1], _user())


@app.post("/api/setup/import/confirm")
def setup_import_confirm_route():
    """{token} from a preview -> save the rows that passed; result per row."""
    import data_import
    data = request.get_json(silent=True) or {}
    return _import_call(data_import.confirm, data.get("token"), _user())


@app.post("/api/setup/import/cancel")
def setup_import_cancel_route():
    import data_import
    data = request.get_json(silent=True) or {}
    return _import_call(data_import.cancel, data.get("token"))


@app.post("/api/setup/bundle/preview")
def setup_bundle_preview_route():
    """{filename, content_base64, passphrase}: open a Scalefox data file -> same preview as a spreadsheet import."""
    import data_import
    request.max_content_length = DATA_FILE_MAX_BYTES  # order history can make a data file larger than 2 MB
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify({"error": "Send {filename, content_base64, passphrase}."}), 400
    upload, error = _uploaded_file(data)
    if error:
        return error
    return _import_call(data_import.preview_bundle, upload[1], str(data.get("passphrase") or ""), _user())


@app.post("/api/setup/export")
def setup_export_route():
    """{passphrase} -> the data file (download). The passphrase is never stored."""
    import data_bundle
    import db
    data = request.get_json(silent=True) or {}
    try:
        out = data_bundle.export_file(str(data.get("passphrase") or ""), _user())
    except data_bundle.BundleError as exc:
        return jsonify({"error": str(exc)}), 400
    db.audit("data_export", "bundle", " ".join(f"{k}={v}" for k, v in sorted(out["counts"].items())),
             _user().get("username", "dashboard"))
    resp = send_file(io.BytesIO(out["data"]), mimetype="application/octet-stream", as_attachment=True,
                     download_name=data_bundle.safe_name(out["filename"]))
    resp.headers["Cache-Control"] = "no-store"
    resp.headers["X-Scalefox-Counts"] = json.dumps(out["counts"], separators=(",", ":"))
    return resp


# 16 Dec 2026 (owner): delivery address book; the person picks the address for each order
@app.get("/api/setup/addresses")
def setup_addresses_route():
    import delivery_addresses
    return jsonify({"addresses": delivery_addresses.list_for(_user()), "states": delivery_addresses.STATES,
                    "types": list(delivery_addresses.TYPES)})


@app.post("/api/setup/addresses")
def setup_address_save_route():
    import delivery_addresses
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify({"error": "Send the address as a JSON object."}), 400
    try:
        return jsonify({"address": delivery_addresses.save(data, _user())}), 200
    except delivery_addresses.AddressError as exc:
        return jsonify({"error": str(exc)}), 400


@app.delete("/api/setup/addresses/<address_id>")
def setup_address_delete_route(address_id):
    import delivery_addresses
    if not delivery_addresses.delete(address_id, _user()):
        return jsonify({"error": "Address not found."}), 404
    return jsonify({"deleted": address_id})


@app.put("/api/setup/email")
def setup_email_route():
    import account_setup
    d = request.get_json(silent=True) or {}
    return _setup_call(account_setup.save_email, d.get("notify_to"), d.get("smtp_host"), d.get("smtp_port"),
                       d.get("smtp_user"), d.get("smtp_app_password", ""))


@app.post("/api/setup/signin")
def setup_signin_route():
    import account_setup
    d = request.get_json(silent=True) or {}
    try:
        account = int(d.get("account", 1))
    except (TypeError, ValueError):
        return jsonify({"error": "account must be a number."}), 400
    page = str(d.get("page") or "")
    store = str(d.get("store", "")).lower()
    url = (account_setup.GUIDES.get(store, {}).get("cards_url") or "") if page == "cards" else ""
    try:
        account_setup.require_owner(store, account, _user())
    except PermissionError as exc:
        return jsonify({"error": str(exc)}), 403
    return _setup_call(account_setup.open_signin, store, account, url)


@app.post("/api/setup/mailbox")
def setup_mailbox_route():
    """12 Dec 2026: open a Rediffmail profile's inbox (person types the mailbox password once)."""
    import account_setup
    d = request.get_json(silent=True) or {}
    try:
        account = int(d.get("account", 1))
    except (TypeError, ValueError):
        return jsonify({"error": "account must be a number."}), 400
    store = str(d.get("store", "")).lower()
    try:
        account_setup.require_owner(store, account, _user())
    except PermissionError as exc:
        return jsonify({"error": str(exc)}), 403
    return _setup_call(account_setup.open_mailbox, store, account)


# ---------------- Remote inbox sign-in (19 Dec 2026, owner): a client on the tunnel link signs in a Rediffmail inbox from
# the dashboard. POST /api/setup/mailbox opens the inbox window on this Mac; these routes show it (DevTools capture, no
# window activation) and replay clicks / typing into it (mailbox_live.py). They never start Chrome or close the window,
# and the typed text (the mailbox password) is never logged.
@app.get("/api/setup/mailboxes")
def setup_mailboxes_route():
    """Every saved profile whose login is a Rediffmail ID (the admin sees all, a client their own), ready = its inbox
    profile exists."""
    import account_setup
    try:
        return jsonify({"mailboxes": account_setup.mailbox_profiles(_user())})
    except (OSError, ValueError) as exc:
        return jsonify({"error": f"Could not read the saved profiles: {exc}"}), 500


def _mailbox_target(data):
    """(login, None) for the {store, account} this user may use whose login is a Rediffmail ID, else (None, response)."""
    import account_setup
    if not isinstance(data, dict):
        return None, (jsonify({"error": "The request body must be a JSON object."}), 400)
    store = str(data.get("store", "")).strip().lower()
    try:
        account = int(data.get("account", 1))
    except (TypeError, ValueError):
        return None, (jsonify({"error": "account must be a number."}), 400)
    try:
        account_setup.require_owner(store, account, _user())
    except PermissionError as exc:
        return None, (jsonify({"error": str(exc)}), 403)
    try:
        return account_setup.mailbox_login(store, account), None
    except account_setup.SetupError as exc:
        return None, (jsonify({"error": str(exc)}), 400)
    except (OSError, ValueError) as exc:
        return None, (jsonify({"error": f"Could not read the saved profiles: {exc}"}), 500)


@app.get("/api/setup/mailbox/live")
def setup_mailbox_live_route():
    import mailbox_live, otp_mailbox
    login, problem = _mailbox_target(request.args.to_dict())
    if problem:
        return problem
    try:
        return jsonify(mailbox_live.state(login))
    except mailbox_live.NotOpen as exc:
        return jsonify({"error": str(exc), "open": False, "login": login, "signed_in": False,
                        "ready": otp_mailbox.has_mailbox(login)}), 409
    except Exception as exc:  # noqa: BLE001
        return jsonify({"error": f"Could not show the inbox window: {str(exc).splitlines()[0][:150]}",
                        "open": False, "login": login, "signed_in": False}), 409


@app.post("/api/setup/mailbox/live/click")
def setup_mailbox_live_click_route():
    import mailbox_live
    data = request.get_json(silent=True)
    login, problem = _mailbox_target(data)
    if problem:
        return problem
    try:
        result = mailbox_live.click(login, data.get("x"), data.get("y"), data.get("w"), data.get("h"))
    except mailbox_live.NotOpen as exc:
        return jsonify({"error": str(exc)}), 409
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    except Exception as exc:  # noqa: BLE001
        return jsonify({"error": f"The click did not reach the inbox window: {str(exc).splitlines()[0][:150]}"}), 409
    return jsonify({"status": "clicked", **result})


@app.post("/api/setup/mailbox/live/type")
def setup_mailbox_live_type_route():
    import mailbox_live
    data = request.get_json(silent=True)
    login, problem = _mailbox_target(data)
    if problem:
        return problem
    try:
        result = mailbox_live.type_text(login, data.get("text", ""), bool(data.get("enter")))
    except mailbox_live.NotOpen as exc:
        return jsonify({"error": str(exc)}), 409
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    except Exception as exc:  # noqa: BLE001 - the message names the failure, never the typed text
        return jsonify({"error": f"Typing did not reach the inbox window: {type(exc).__name__}"}), 409
    return jsonify({"status": "typed", **result})


@app.post("/api/setup/signin/check")
def setup_signin_check_route():
    import account_setup
    d = request.get_json(silent=True) or {}
    try:
        account = int(d.get("account", 1))
    except (TypeError, ValueError):
        return jsonify({"error": "account must be a number."}), 400
    try:
        account_setup.require_owner(str(d.get("store", "")).lower(), account, _user())
    except PermissionError as exc:
        return jsonify({"error": str(exc)}), 403
    return _setup_call(account_setup.check_signin, str(d.get("store", "")).lower(), account)


@app.get("/api/setup/status")
def setup_status_route():
    """What the app has loaded from the client setup (tools/apply_setup.py): profiles, GST, saved cards, email.
    Login IDs, card numbers and CVVs are not returned (counts, last 4 digits, cvv_saved and masked email only)."""
    from accounts import load_accounts, setup_defaults
    from payment_systems.base_payment import load_cards
    try:
        accounts = load_accounts()
        cards = load_cards()
    except (OSError, ValueError) as exc:
        return jsonify({"error": f"Setup files have a problem: {exc}"}), 500
    stores = {}
    for store in ("amazon", "flipkart", "jiomart", "croma", "reliance"):
        rows = accounts.get(store, [])
        stores[store] = {
            "profiles": len(rows),
            "with_login": sum(1 for r in rows if r.get("email")),
            "gst_profiles": [r["account"] for r in rows if r.get("gst_number")],
            "cards": [{"label": c.get("label", ""), "last4": c["last4"], "profiles": (c.get("saved_on") or {}).get(store, []),
                       "full_details": not c.get("store_saved_only"),
                       "cvv_saved": bool(c.get("cvv"))}  # 27 Dec 2026 (Phase B): true/false only, never the CVV
                      for c in cards if not c.get("test") and (store in (c.get("saved_on") or {}) or not c.get("store_saved_only"))],
        }
    to = os.environ.get("AUTOMATION_NOTIFICATION_EMAIL", "").strip()
    email_ready = bool(to and os.environ.get("SMTP_HOST") and os.environ.get("SMTP_USER") and os.environ.get("SMTP_PASS"))
    masked = (to[:2] + "***" + to[to.find("@"):]) if "@" in to else ""
    return jsonify({"stores": stores, "defaults": setup_defaults(), "email": {"configured": email_ready, "to": masked}})


@app.post("/api/notifications/test")
def notification_test_route():
    from unified_automation import dispatch_order_email
    ok, message = dispatch_order_email("Scalefox", "Test email", "Test email from the dashboard",
                                       "If you can read this, order and price-drop emails will arrive here.", "")
    return jsonify({"sent": ok, "message": message}), (200 if ok else 409)


# ---------------- Admin (11 Dec 2026): users, every store account, every order (security.py: admin only) ----------------
@app.get("/api/admin/overview")
def admin_overview_route():
    import account_setup
    import users
    from accounts import load_accounts
    from order_log import read_orders_full
    import order_cancel
    accounts = load_accounts()
    stores = {}
    for store in account_setup.STORES:
        stores[store] = [{"account": r["account"], "label": r["label"], "login": r["email"], "owner": r.get("owner", "admin"),
                          "gst_number": r.get("gst_number", ""), "signin": account_setup.signin_state(store, r["account"])}
                         for r in accounts.get(store, [])]
    orders = read_orders_full()
    jobs = order_cancel.jobs()
    by_owner = {}
    for o in orders:
        who = o.get("owner") or "admin"
        stat = by_owner.setdefault(who, {"orders": 0, "confirmed": 0, "cancelled": 0})
        stat["orders"] += 1
        stat["confirmed"] += 1 if o.get("status") == "Confirmed" else 0
        stat["cancelled"] += 1 if (o.get("status") or "").startswith("Cancel") else 0
    recent = [{"id": o.get("row_id"), "recorded_at": o.get("recorded_at"), "store": o.get("store"), "account": o.get("account"),
               "owner": o.get("owner") or "admin", "product_name": o.get("product_name"), "status": o.get("status"),
               "order_id": o.get("order_id"), "total_amount": o.get("total_amount"), "payment_method": o.get("payment_method"),
               "cancel_state": jobs.get(o.get("order_id") or "", {})} for o in orders[:60]]
    return jsonify({"users": users.list_users(), "stores": stores, "orders_by_owner": by_owner, "recent_orders": recent,
                    "cancellable_stores": sorted(order_cancel.SUPPORTED)})


@app.post("/api/admin/users")
def admin_create_user_route():
    import users
    d = request.get_json(silent=True) or {}
    try:
        return jsonify(users.create(d.get("username"), d.get("password"), d.get("role") or "client")), 201
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400


@app.post("/api/admin/users/<username>")
def admin_update_user_route(username):
    import users
    d = request.get_json(silent=True) or {}
    try:
        limit = d.get("daily_limit")
        return jsonify(users.update(username, password=d.get("password") or None,
                                    disabled=d["disabled"] if isinstance(d.get("disabled"), bool) else None,
                                    daily_limit=float(limit) if isinstance(limit, (int, float, str)) and str(limit).strip() not in ("", "0") else None,
                                    clear_limit=d.get("daily_limit") in ("", 0, "0") or d.get("clear_limit") is True))
    except (TypeError, ValueError) as exc:
        return jsonify({"error": str(exc)}), 400


# 19 Dec 2026 (multi-user step 4): who did what and when. Every changing API request is recorded (method + path +
# result + user); the request BODY is never recorded (no passwords, cards, OTPs, addresses).
_AUDIT_SKIP = re.compile(r"/bulk/check$|/price-alerts/read$|/heartbeat|/client-log|/notifications/read", re.I)


@app.after_request
def _audit_changes(resp):
    try:
        if request.method in ("POST", "PUT", "PATCH", "DELETE") and (request.path.startswith("/api/") or request.path == "/login") \
                and not _AUDIT_SKIP.search(request.path):
            import db
            who = (getattr(g, "user", None) or {}).get("username") or ("visitor" if request.path == "/login" else "admin")
            db.audit(f"{request.method} {request.path}", target=request.path.split("/")[3] if request.path.count("/") > 2 else "",
                     detail=f"HTTP {resp.status_code}", actor=who)
    except Exception:  # noqa: BLE001 - the log never breaks the request
        pass
    return resp


@app.get("/api/admin/audit")
def admin_audit_route():
    """Admin: the activity log, newest first (?actor=<username>&limit=200)."""
    import db
    actor = (request.args.get("actor") or "").strip()
    limit = max(1, min(1000, int(request.args.get("limit") or 200)))
    with db.connection() as conn:
        if actor:
            rows = conn.execute("SELECT at, actor, action, target, detail FROM audit_log WHERE actor = ? ORDER BY id DESC LIMIT ?",
                                (actor, limit)).fetchall()
        else:
            rows = conn.execute("SELECT at, actor, action, target, detail FROM audit_log ORDER BY id DESC LIMIT ?",
                                (limit,)).fetchall()
    return jsonify({"entries": [dict(r) for r in rows]})


@app.post("/api/admin/accounts/owner")
def admin_account_owner_route():
    """Give one store account to a user (or back to the admin)."""
    import account_setup
    import users
    d = request.get_json(silent=True) or {}
    store, owner = str(d.get("store", "")).lower(), str(d.get("owner") or "admin").lower()
    try:
        account = int(d.get("account"))
    except (TypeError, ValueError):
        return jsonify({"error": "account must be a number."}), 400
    if owner != "admin" and not users.get(owner):
        return jsonify({"error": f"No user '{owner}'."}), 400
    with account_setup._lock:
        data = account_setup._read_accounts_raw()
        rows = [e for e in (data.get(store) or []) if isinstance(e, dict)]
        hit = next((e for e in rows if int(e.get("account", 0) or 0) == account), None)
        if hit is None:
            return jsonify({"error": f"No {store} profile {account}."}), 404
        hit["owner"] = owner
        account_setup._write_accounts_raw(data)
    return jsonify({"store": store, "account": account, "owner": owner})


@app.get("/api/store-rules")
def store_rules_route():
    import store_rules
    return jsonify(store_rules.public_rules())


@app.get("/api/store-health")
def store_health_route():
    import store_health
    import light_mode
    return jsonify({**store_health.latest(), "interval_hours": STORE_HEALTH_INTERVAL_HOURS,
                    "scheduled": STORE_HEALTH_INTERVAL_HOURS > 0 and light_mode.store_health_enabled()})


@app.get("/api/run-health")
def run_health_route():
    """Checkout runs per store (today / last 7 days) from the order log, plus where the last failed run stopped
    (run journal, 18 Dec 2026). App-side failures are separated from store answers (stock, COD, limits)."""
    import re as _re
    from datetime import datetime as _dt, timedelta as _td
    from order_log import read_orders
    import run_journal
    STORE_SIDE = _re.compile(r"out of stock|currently unavailable|not deliverable|cod not available|unavailable for this payment|"
                             r"not available|limit|quantity limit|sold out|not answering|did not accept gstin|signed out|"
                             r"not signed in|did not show its otp screen", _re.I)
    today = _dt.now().strftime("%Y-%m-%d")
    week = (_dt.now() - _td(days=7)).strftime("%Y-%m-%d")
    out = {}
    for row in read_orders():
        day = str(row.get("recorded_at") or "")[:10]
        if day < week:
            continue
        store = str(row.get("store") or "")
        key = "reliance" if store.lower().startswith("reliance") else store.lower()
        rec = out.setdefault(key, {"store": store, "today": {"runs": 0, "placed": 0, "store_said_no": 0, "app_failed": 0, "stopped": 0},
                                   "week": {"runs": 0, "placed": 0, "store_said_no": 0, "app_failed": 0, "stopped": 0}})
        status, details = str(row.get("status") or ""), str(row.get("details") or "")
        if status in ("Confirmed", "Cancelled", "Cancellation requested", "Returned", "Refunded") and row.get("order_id"):
            kind = "placed"
        elif status in ("Stopped", "Rehearsed", "Not placed", "Payment pending", "Awaiting confirmation", "Awaiting bank login"):
            kind = "stopped"
        elif status == "COD not available" or STORE_SIDE.search(details):
            kind = "store_said_no"
        else:
            kind = "app_failed"
        for bucket in (("today",) if day == today else ()) + ("week",):
            rec[bucket]["runs"] += 1
            rec[bucket][kind] += 1
    for f in run_journal.recent(days=7, limit=200):
        key = str(f.get("run", "")).split("_")[0]
        if key in out and not out[key].get("last_stop"):
            out[key]["last_stop"] = {"time": f.get("t"), "run": f.get("run"), "where": f.get("where"), "message": f.get("msg"),
                                     "page": f.get("page"), "screenshot": f.get("screenshot")}
    for rec in out.values():
        w = rec["week"]
        decided = w["placed"] + w["app_failed"]
        rec["app_success_rate"] = round(100 * w["placed"] / decided) if decided else None
        rec["health"] = ("ok" if (rec["app_success_rate"] or 0) >= 80 else "degraded" if (rec["app_success_rate"] or 0) >= 50
                         else "failing") if decided else "no runs"
    return jsonify({"stores": out, "generated_at": _dt.now().strftime("%Y-%m-%d %H:%M:%S")})


@app.post("/api/admin/rehearse-now")
def admin_rehearse_now_route():
    """18 Dec 2026: rehearse one store now (or store=all): runs to the final payment step and stops; nothing is ordered."""
    import rehearsals
    store = (request.args.get("store") or "").strip().lower()
    stores = list(rehearsals.PLAN) if store == "all" else [store]
    if any(s not in rehearsals.PLAN for s in stores):
        return jsonify({"error": f"store must be one of: {', '.join(rehearsals.PLAN)}, all"}), 400
    if not rehearsals.run_in_background(app, stores):
        return jsonify({"error": "A rehearsal is already running; try again when it finishes."}), 409
    return jsonify({"status": "started", "stores": stores,
                    "message": "Rehearsal started; results appear in /api/admin/rehearsals."}), 202


@app.get("/api/admin/rehearsals")
def admin_rehearsals_route():
    import rehearsals
    day = (request.args.get("date") or "").strip() or None
    if day and not __import__("re").fullmatch(r"\d{4}-\d{2}-\d{2}", day):
        return jsonify({"error": "date must be YYYY-MM-DD"}), 400
    return jsonify({"date": day, "results": rehearsals.read_results(day)})


@app.get("/api/admin/daily-report")
def daily_report_route():
    """Daily health report: orders per store x payment method, failed runs, self-heals, store canaries.
    ?day=YYYY-MM-DD (default today), ?format=md for Markdown. Admin only (/api/admin/)."""
    import daily_report
    try:
        report = daily_report.build_report(request.args.get("day") or None)
    except ValueError:
        return jsonify({"error": "day must be YYYY-MM-DD."}), 400
    if request.args.get("format") == "md":
        return app.response_class(daily_report.render_markdown(report), mimetype="text/markdown")
    return jsonify(report)


@app.get("/api/payment-tests")
def payment_tests_route():
    """24 Dec 2026 (owner spec Phase 5): Platform x {UPI, Card, Net Banking} with a status taken only from recorded runs
    (Orders rows, their events, run journals, bulk evidence, the engines' live state). Read only; admin only.
    ?n= runs kept per cell (1-50, default 10)."""
    if not _is_admin():
        return jsonify({"error": "Only the admin can do this."}), 403
    try:
        n = max(1, min(50, int(request.args.get("n", 10))))
    except (TypeError, ValueError):
        return jsonify({"error": "n must be a whole number from 1 to 50."}), 400
    import payment_tests
    return jsonify(payment_tests.build_report(n=n))


@app.get("/api/evidence/<name>")
def evidence_route(name):
    """One evidence screenshot (admin only; <data root>/evidence/<date>/<name>.png). Plain file names only."""
    import re as _re
    # 24 Dec 2026 (Payment tests page): also the Test-only evidence of a bulk rehearsal ("<HHMMSS>_samsung_B-1a2b3c_order1_
    # profile1.png", bulk_runner._save_evidence): a capital B and '-' in the job ID. Still a plain name, no path.
    if not _re.fullmatch(r"\d{6}_[a-z0-9-]+_[A-Za-z0-9_-]+(?:\.png)?", name or ""):
        return jsonify({"error": "bad name"}), 400
    name = name if name.endswith(".png") else name + ".png"
    root = app_paths.evidence_root()
    for day in sorted(root.glob("*"), reverse=True)[:10]:
        f = day / name
        if f.is_file():
            return send_file(str(f), mimetype="image/png")
    return jsonify({"error": "not found"}), 404


@app.post("/api/store-health/check")
def store_health_check_route():
    import store_health
    if store_health._run_lock.locked():
        return jsonify({"status": "busy", "message": "A store-health check is already running."}), 409
    threading.Thread(target=store_health.run_checks, daemon=True).start()
    return jsonify({"status": "started"}), 202


@app.get("/api/product-details")
def product_details_route():
    """Live details (offers, delivery, max quantity, colour, specs) from the store's own product page."""
    import product_details
    try:
        details = product_details.get_details(request.args.get("store", ""), request.args.get("url", ""))
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    return jsonify(details)


@app.get("/api/offers/breakdown")
def offers_breakdown_route():
    """Every price for one product on one store: listed, each bank/cashback offer applied, best, GST credit."""
    import price_breakdown
    try:
        listed = float(request.args.get("listed") or request.args.get("price") or 0) or None  # both names accepted
        return jsonify(price_breakdown.breakdown(request.args.get("store", ""), request.args.get("url", ""), listed))
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400


@app.post("/api/offers/compare")
def offers_compare_route():
    """Breakdown for several store listings at once (one per store), read in parallel."""
    import price_breakdown
    from concurrent.futures import ThreadPoolExecutor
    payload = request.get_json(silent=True) or {}
    items = [i for i in (payload.get("items") or []) if isinstance(i, dict) and i.get("store") and i.get("url")][:8]
    if not items:
        return jsonify({"error": "Send items: [{store, url, price}]."}), 400

    def one(item):
        store_key = str(item["store"]).lower()
        if store_key not in ("flipkart", "amazon", "jiomart", "croma", "reliance", "samsung", "vivo", "oppo", "xiaomi", "apple"):
            return {"store": item["store"], "url": item["url"], "listed": item.get("price"), "offers": [], "best": None,
                    "gst": {}, "title": item.get("title"), "note": "Listed price only (offers are not read for this store)."}
        # 31 Dec 2026: the listing as the search saved it (brand stores need its product code: Samsung sku, OPPO
        # sku_code, vivo sku_id)
        try:
            listing = next((p for p in _read_products(store_key) if p.get("url") == item["url"]), None)
        except Exception:  # noqa: BLE001
            listing = None
        try:
            result = price_breakdown.breakdown(store_key, item["url"], float(item.get("price") or 0) or None,
                                               refresh=bool(payload.get("refresh")), listing=listing)
        except Exception as exc:  # noqa: BLE001 - one store failing must not hide the others
            result = {"store": item["store"], "url": item["url"], "error": str(exc)[:200], "offers": [], "best": None,
                      "listed": item.get("price"), "gst": {}}
        result["title"] = item.get("title")
        return result

    with ThreadPoolExecutor(max_workers=5) as pool:
        results = list(pool.map(one, items))
    import time as _time
    return jsonify({"results": results, "fetched_at": _time.strftime("%Y-%m-%d %H:%M:%S")})


@app.post("/api/compare-everywhere")
def compare_everywhere_route():
    """One click on any product: the same model on all 10 stores, every storage and colour (compare_everywhere.py)."""
    import compare_everywhere
    from product_query import normalize_query
    payload = request.get_json(silent=True)
    if not isinstance(payload, dict) or not str(payload.get("title") or "").strip():
        return jsonify({"error": "Send {title, store} of the product to compare."}), 400
    title = str(payload["title"]).strip()[:400]
    store = str(payload.get("store") or "").strip().lower()

    def run_store(slug: str, query: str) -> dict[str, Any]:
        # re-use what the dashboard just searched (same words, < 15 min old) so the comparison opens fast
        with job_lock:
            job = dict(jobs.get(slug, {}))
        saved = _data_file(slug, "json")
        if (job.get("status") == "completed" and normalize_query(job.get("query", "")).lower() == normalize_query(query).lower()
                and saved.exists() and time.time() - saved.stat().st_mtime < 900):
            products = _read_products(slug)
            return {"products": products, "status": job.get("result_status") or result_status(products),
                    "reason": job.get("result_reason"), "cached": True}
        try:
            products = run_scraper(slug, {"query": query, "pages": 1, "min_price": None, "max_price": None,
                                          "pincode": _search_pincode()}, lambda *_a: None)
        except Exception as exc:  # noqa: BLE001 - reported per store
            status = classify_error(exc)
            return {"products": [], "status": status, "reason": STATUS_TEXT.get(status, str(exc)[:160])}
        status = result_status(products)
        return {"products": products, "status": status, "reason": STATUS_TEXT.get(status)}

    return jsonify(compare_everywhere.compare(title, store, run_store, refresh=bool(payload.get("refresh"))))


@app.post("/api/offers/gst-check")
def offers_gst_check_route():
    """Flipkart: verify GST invoice availability by a checkout run that stops before payment (no order)."""
    import price_breakdown
    payload = request.get_json(silent=True) or {}
    if str(payload.get("store", "")).lower() != "flipkart" or not payload.get("url"):
        return jsonify({"error": "GST check runs on Flipkart product links (Amazon shows GST on the product page)."}), 400
    try:
        account = int(payload["account"]) if str(payload.get("account") or "").strip() else None
        return jsonify(price_breakdown.start_gst_check(payload["url"], account,
                                                       product_name=str(payload.get("title") or "")[:120])), 202
    except (TypeError, ValueError):
        return jsonify({"error": "account must be a profile number."}), 400
    except RuntimeError as exc:
        return jsonify({"error": str(exc)}), 409


@app.get("/api/offers/gst-checks")
def offers_gst_checks_route():
    import price_breakdown
    return jsonify(price_breakdown.gst_checks())


# ---------------- Live view hand-off (17 Dec 2026): clicks / typing on the dashboard's live view reach the store window ----
# Same guards as the other automation routes: security.install's token/cookie check on every /api/ path, and only the
# user who started the run (or the admin) may control it (_owner_refused). The typed text is never logged.
def _live_engine(store: str):
    """(engine, None) when the store has a live Chrome window this user may control, else (None, (response, status))."""
    from unified_automation import _owner_refused
    key = str(store or "").strip().lower()
    engine = ENGINES.get(key)
    if engine is None:
        return None, (jsonify({"error": f"No automation is configured for {store!r}."}), 404)
    refused = _owner_refused(engine)  # already (response, 403) for another user's run
    if refused is not None:
        return None, refused
    driver = engine.driver
    if driver is None:
        return None, (jsonify({"error": f"No {engine.brand} window is open. Press Buy (or Open browser) first; "
                                         "the live view then shows the store page and clicks go to it."}), 409)
    try:
        driver.current_url  # a closed window answers with an exception
    except Exception:
        return None, (jsonify({"error": f"The {engine.brand} window has closed. Start the checkout again."}), 409)
    return engine, None


@app.post("/api/automation/<store>/live/click")
def live_click_route(store: str):
    import live_control
    engine, problem = _live_engine(store)
    if problem:
        return problem
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify({"error": "The request body must be a JSON object."}), 400
    try:
        result = live_control.click_at(engine.driver, data.get("x"), data.get("y"), data.get("w"), data.get("h"))
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    except Exception as exc:
        return jsonify({"error": f"The click did not reach the store window: {str(exc).splitlines()[0][:150]}"}), 409
    where = f" on {result['target']}" if result.get("target") else ""
    engine.log(f"Live view: clicked the store window at ({result['css_x']}, {result['css_y']}){where}", "ACTION")
    return jsonify({"status": "clicked", **result})


@app.post("/api/automation/<store>/live/type")
def live_type_route(store: str):
    import live_control
    engine, problem = _live_engine(store)
    if problem:
        return problem
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify({"error": "The request body must be a JSON object."}), 400
    try:
        result = live_control.type_text(engine.driver, data.get("text", ""), bool(data.get("enter")))
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    except Exception as exc:
        return jsonify({"error": f"Typing did not reach the store window: {str(exc).splitlines()[0][:150]}"}), 409
    # the value itself is never logged (it may be an OTP or a password)
    engine.log(f"Live view: typed {result['typed']} character(s) into the store window"
               + (" and pressed Enter" if result["enter"] else ""), "ACTION")
    return jsonify({"status": "typed", **result})


# --- logs (steps 9-10) ---
# 27 Dec 2026 (public app steps 9-10): redacted activity log (activity_log.py) and "Send logs to developer"
# (log_bundle.py). This block only wires app start/stop, error hooks, setup actions (names only) and three admin routes.
# Nothing here may break a request or the app: every hook swallows its own errors.
import activity_log as _activity_log  # noqa: E402

_ACTIVITY_SETUP_ROUTES = [  # (method, path, action) - the request body is read for names only
    ("POST", re.compile(r"^/api/setup/signin$"), "signin_started"),
    ("POST", re.compile(r"^/api/setup/signin/check$"), "signin_checked"),
    ("PUT", re.compile(r"^/api/setup/profiles/(?P<store>[\w-]+)$"), "profiles_saved"),
    ("POST", re.compile(r"^/api/setup/profile$"), "profile_edited"),
    ("PUT", re.compile(r"^/api/setup/cards$"), "cards_saved"),
    ("POST", re.compile(r"^/api/setup/addresses$"), "address_saved"),
    ("DELETE", re.compile(r"^/api/setup/addresses/(?P<id>[^/]+)$"), "address_removed"),
    ("PUT", re.compile(r"^/api/setup/defaults$"), "payment_defaults_saved"),
    ("PUT", re.compile(r"^/api/setup/email$"), "alert_email_saved"),
    ("POST", re.compile(r"^/api/setup/mailbox$"), "mailbox_opened"),
    ("PUT", re.compile(r"^/api/setup/first-run$"), "first_run_progress"),
    ("POST", re.compile(r"^/api/setup/people$"), "person_saved"),
    ("PUT", re.compile(r"^/api/setup/passwords/(?P<store>[\w-]+)/(?P<account>\d+)$"), "password_saved"),
    ("DELETE", re.compile(r"^/api/setup/passwords/(?P<store>[\w-]+)/(?P<account>\d+)$"), "password_removed"),
]


def _activity_profiles(store: str) -> dict:
    """{account: {label, gst}} of one store in accounts.json (for profile added / removed / GST saved)."""
    try:
        data = json.loads(app_paths.accounts_file().read_text(encoding="utf-8"))
        rows = data.get(store) or [] if isinstance(data, dict) else []
        return {int(r.get("account") or 0): {"label": str(r.get("label") or ""), "gst": str(r.get("gst_number") or "")}
                for r in rows if isinstance(r, dict)}
    except Exception:  # noqa: BLE001
        return {}


@app.before_request
def _activity_before_setup():
    try:
        m = re.match(r"^/api/setup/profiles/([\w-]+)$", request.path)
        if request.method == "PUT" and m:
            g._activity_profiles_before = _activity_profiles(m.group(1).lower())
    except Exception:  # noqa: BLE001
        pass


@app.after_request
def _activity_setup_actions(resp):
    try:
        for method, pattern, action in _ACTIVITY_SETUP_ROUTES:
            m = pattern.match(request.path) if request.method == method else None
            if m:
                _activity_setup_event(action, m, resp)
                break
    except Exception:  # noqa: BLE001
        pass
    return resp


def _activity_setup_event(action, match, resp) -> None:
    body = request.get_json(silent=True) if request.is_json else None
    body = body if isinstance(body, dict) else {}
    out = resp.get_json(silent=True) if resp.mimetype == "application/json" else None
    out = out if isinstance(out, dict) else {}
    names = {"store": str(body.get("store") or match.groupdict().get("store") or "").lower() or None,
             "profile": body.get("account") if isinstance(body.get("account"), int) else None}
    if str(match.groupdict().get("account") or "").isdigit():  # /api/setup/passwords/<store>/<account>
        names["profile"] = int(match.group("account"))
    if resp.status_code >= 400:
        _activity_log.setup_event(action, ok=False, status=resp.status_code, error=str(out.get("error") or "")[:300], **names)
        return
    if action == "signin_checked" and isinstance(out.get("signed_in"), bool):
        names["signed_in"] = out["signed_in"]
    elif action == "profiles_saved":
        store = names["store"] or ""
        before = getattr(g, "_activity_profiles_before", {}) or {}
        after = _activity_profiles(store)
        for acc in sorted(set(after) - set(before)):
            _activity_log.setup_event("profile_added", store=store, profile=acc, label=after[acc]["label"])
        for acc in sorted(set(before) - set(after)):
            _activity_log.setup_event("profile_removed", store=store, profile=acc, label=before[acc]["label"])
        for acc in sorted(after):
            if after[acc]["gst"] and after[acc]["gst"] != (before.get(acc) or {}).get("gst"):
                _activity_log.setup_event("gst_saved", store=store, profile=acc, label=after[acc]["label"])
        names["profiles"] = sorted(after)
    elif action == "cards_saved":
        cards = [c for c in (body.get("cards") or []) if isinstance(c, dict)]
        names["cards"] = [{"label": str(c.get("label") or "")[:60],
                           "last4": (re.sub(r"\D", "", str(c.get("number") or "")) or str(c.get("last4") or ""))[-4:]}
                          for c in cards]
    elif action == "address_saved":
        addr = out.get("address") if isinstance(out.get("address"), dict) else {}
        names.update(label=str(addr.get("label") or body.get("label") or "")[:60] or None,
                     pincode=str(addr.get("pincode") or body.get("pincode") or "") or None)
    elif action == "address_removed":
        names["address_id"] = match.groupdict().get("id")
    elif action == "first_run_progress":
        names["step"] = str(body.get("step") or body.get("status") or "")[:40] or None
    elif action == "person_saved":
        names["what"] = str(body.get("action") or "save")[:30]
    _activity_log.setup_event(action, ok=True, **names)


def _activity_boot() -> None:
    import atexit
    import signal
    _activity_log.install_error_hooks()
    _activity_log.app_event("app_start", port=os.environ.get("PORT"), server=os.environ.get("SALEFOX_SERVER") or "flask")
    stopped = {"done": False}

    def _stop(reason: str) -> None:
        if not stopped["done"]:
            stopped["done"] = True
            _activity_log.app_event("app_stop", reason=reason)
    atexit.register(_stop, "exit")
    if os.environ.get("SALEFOX_ACTIVITY_SIGNALS", "1") != "0" and threading.current_thread() is threading.main_thread():
        previous = signal.getsignal(signal.SIGTERM)

        def _on_term(signum, frame):
            _stop("SIGTERM")
            if callable(previous):
                previous(signum, frame)
            elif previous != signal.SIG_IGN:
                signal.signal(signal.SIGTERM, signal.SIG_DFL)
                os.kill(os.getpid(), signal.SIGTERM)
        signal.signal(signal.SIGTERM, _on_term)
    if os.environ.get("SALEFOX_NO_QUEUE_THREAD") == "1":
        _activity_log.cleanup()  # tests: no background thread
    else:
        _activity_log.start_maintenance()  # retention cleanup now + daily, sign-in watch


try:
    _activity_boot()
except Exception:  # noqa: BLE001
    logger.warning("activity log not started", exc_info=False)


def _logs_args(source) -> tuple:
    try:
        days = int(source.get("days") or 7)
    except (TypeError, ValueError):
        days = 7
    shots = source.get("screenshots")
    shots = not (shots is False or str(shots).lower() in ("0", "false", "no", "off"))
    return max(1, min(30, days)), shots


@app.get("/api/logs/summary")
def logs_summary_route():
    """Admin: what a log bundle for ?days=N (&screenshots=0) would contain, where it goes, and what is removed."""
    if not _is_admin():
        return jsonify({"error": "Only the admin can do this."}), 403
    import log_bundle
    days, shots = _logs_args(request.args)
    return jsonify(log_bundle.summary(days, shots))


@app.get("/api/logs/bundle")
def logs_bundle_route():
    """Admin: build the redacted zip of the last ?days=N (default 7) and download it."""
    if not _is_admin():
        return jsonify({"error": "Only the admin can do this."}), 403
    import log_bundle
    days, shots = _logs_args(request.args)
    try:
        built = log_bundle.build_bundle(days, shots)
    except Exception as exc:  # noqa: BLE001
        _activity_log.error("logs bundle", str(exc), exc)
        return jsonify({"error": f"Could not build the log bundle: {exc}"}), 500
    resp = send_file(built["path"], mimetype="application/zip", as_attachment=True, download_name=built["name"])
    resp.headers["Cache-Control"] = "no-store"
    return resp


@app.post("/api/logs/send")
def logs_send_route():
    """Admin: build the zip ({days, screenshots}) and hand it to the configured sender (default: save to Downloads)."""
    if not _is_admin():
        return jsonify({"error": "Only the admin can do this."}), 403
    import log_bundle
    data = request.get_json(silent=True)
    days, shots = _logs_args(data if isinstance(data, dict) else {})
    try:
        out = log_bundle.send_bundle(days, shots)
    except Exception as exc:  # noqa: BLE001
        _activity_log.error("logs send", str(exc), exc)
        return jsonify({"error": f"Could not build the log bundle: {exc}"}), 500
    return jsonify(out), (200 if out["result"].get("ok") or (out["result"].get("fallback") or {}).get("ok") else 502)
# --- end logs (steps 9-10) ---


# 17 Dec 2026: the dashboard polls this and reloads itself when the bundle or the backend process changes.
from datetime import datetime as _datetime  # noqa: E402
_BACKEND_STARTED = _datetime.now().isoformat(timespec="seconds")


def _frontend_bundle_name() -> str:
    """Hashed JS bundle named in DIST_DIR/index.html, read fresh each call so a rebuild is noticed at once."""
    import re
    try:
        html = (DIST_DIR / "index.html").read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""
    match = re.search(r'src="[^"]*?/?assets/([^"/]+\.js)"', html) or re.search(r'([\w.-]+\.js)"', html)
    return match.group(1) if match else ""


@app.get("/api/build-info")
def build_info():
    frontend = _frontend_bundle_name()
    response = jsonify({"frontend": frontend, "backend_started": _BACKEND_STARTED,
                        "version": f"{frontend}|{_BACKEND_STARTED}"})
    response.headers["Cache-Control"] = "no-store"
    return response


# --- update (step 12) ---
# 27 Dec 2026 (public app): in-app "Update available" + Update button. app_update.py asks the INSTALLED updater
# (<install root>/update.py); a developer checkout only reports that updates come from git.
@app.get("/api/update/status")
def update_status_route():
    import app_update
    response = jsonify(app_update.status(refresh=request.args.get("refresh") == "1"))
    response.headers["Cache-Control"] = "no-store"
    return response


@app.post("/api/update/apply")
def update_apply_route():
    """Admin only. Starts `update.py --apply` in its own process (spawn_detached_update) and returns at once."""
    import app_update
    if not _is_admin():
        return jsonify({"error": "Only the admin can update Scalefox."}), 403
    try:
        result = app_update.apply()
    except app_update.UpdateRefused as exc:
        return jsonify({"error": str(exc)}), exc.status
    except Exception as exc:  # noqa: BLE001 - the updater could not be started; nothing changed
        logger.exception("update could not be started")
        return jsonify({"error": f"The update could not be started: {exc}. Nothing was changed."}), 500
    try:
        import db
        db.audit("update_started", "update", _user().get("username", ""))
    except Exception:  # noqa: BLE001
        pass
    return jsonify(result), 202


@app.get("/api/update/progress")
def update_progress_route():
    import app_update
    response = jsonify(app_update.progress())
    response.headers["Cache-Control"] = "no-store"
    return response


# --- light mode (step 13) ---
# 27 Dec 2026 (public app): light_mode.py is the one place for the window cap, live-view rate and idle closing.
@app.get("/api/settings/light-mode")
def light_mode_route():
    import light_mode
    return jsonify(light_mode.config())


@app.put("/api/settings/light-mode")
def light_mode_save_route():
    import light_mode
    if not _is_admin():
        return jsonify({"error": "Only the admin can change these settings."}), 403
    try:
        return jsonify(light_mode.save(request.get_json(silent=True)))
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400


@app.get("/api/<path:_path>")
def unknown_api_route(_path: str):
    return jsonify({"error": "API route not found."}), 404


@app.get("/")
def frontend_index():
    if not (DIST_DIR / "index.html").is_file():
        return jsonify({"message": "Unified frontend is not built. Run npm run dev in the unified dashboard folder."})
    return send_from_directory(DIST_DIR, "index.html")


@app.get("/<path:path>")
def frontend_asset(path: str):
    requested_path = (DIST_DIR / path).resolve()
    try:
        requested_path.relative_to(DIST_DIR.resolve())
    except ValueError:
        return jsonify({"error": "Not found."}), 404
    if requested_path.is_file():
        return send_from_directory(DIST_DIR, path)
    if (DIST_DIR / "index.html").is_file():
        return send_from_directory(DIST_DIR, "index.html")
    return jsonify({"error": "Not found."}), 404


DEFAULT_PORT = 5077  # 27 Dec 2026 (public app step 14): the installed app's port (was 5000)
DEFAULT_HOST = "127.0.0.1"  # this computer only; another address needs HOST / settings.json "host" on purpose


def _settings_json() -> dict:
    try:
        import account_setup
        return account_setup.read_settings()
    except Exception:  # noqa: BLE001
        return {}


def _valid_port(raw) -> int | None:
    if isinstance(raw, bool):
        return None
    try:
        port = int(str(raw).strip())
    except (TypeError, ValueError):
        return None
    return port if 1 <= port <= 65535 else None


def resolve_port(argv=None, env=None, settings=None) -> int:
    """--port > SCALEFOX_PORT > PORT > settings.json "port" > 5077 (CONTRACT: same order as installer, launcher and
    updater; PORT is the older name, still set by the launcher and Docker). An invalid value is skipped."""
    argv = sys.argv[1:] if argv is None else list(argv)
    env = os.environ if env is None else env
    for i, arg in enumerate(argv):
        raw = arg.split("=", 1)[1] if arg.startswith("--port=") else argv[i + 1] if arg == "--port" and i + 1 < len(argv) else None
        if raw is not None:
            port = _valid_port(raw)
            if port is None:
                raise SystemExit(f"invalid --port {raw!r}")
            return port
    settings = _settings_json() if settings is None else settings
    for raw in (env.get("SCALEFOX_PORT"), env.get("PORT"), settings.get("port") if isinstance(settings, dict) else None):
        if raw not in (None, ""):
            port = _valid_port(raw)
            if port is not None:
                return port
    return DEFAULT_PORT


def resolve_host(env=None, settings=None) -> str:
    """HOST > settings.json "host" > 127.0.0.1 (single-user local app: nothing outside this computer by default)."""
    env = os.environ if env is None else env
    settings = _settings_json() if settings is None else settings
    host = (env.get("HOST") or (settings.get("host") if isinstance(settings, dict) else "") or "").strip()
    return host or DEFAULT_HOST


def main(argv=None) -> None:
    stamp_console()  # 29 Dec 2026 (G9): printed app.log lines get a date-time too
    try:  # the card file and alert email saved from the dashboard (data root) are live again after a restart
        import account_setup
        account_setup.load_saved_settings()
    except Exception:  # noqa: BLE001
        logger.exception("saved settings not loaded")
    import bulk_runner
    recovered = bulk_runner.recover_interrupted()  # jobs cut off by a restart -> paused for review
    if recovered:
        logger.warning("%d bulk job(s) were interrupted by a restart and are now paused.", recovered)
    price_watch.start_scheduler(PRICE_WATCH_INTERVAL_MIN)  # 0 disables background checks
    import store_health
    import light_mode
    # 28 Dec 2026 (step-15 fix): installed single-user app = OFF unless settings.json "store_health" is true (the
    # "Check stores every 6 hours" switch), and then the first check waits a full interval; a developer / owner
    # checkout keeps the old behaviour (on, first check 60 s after start). STORE_HEALTH_INTERVAL_HOURS=0 = off.
    store_health.start_scheduler(STORE_HEALTH_INTERVAL_HOURS, enabled=light_mode.store_health_enabled,
                                 first_delay_s=STORE_HEALTH_INTERVAL_HOURS * 3600 if light_mode.installed() else None)
    try:  # 18 Dec 2026: the daily report writes itself at 23:55 (SALEFOX_DAILY_REPORT_AT=off disables)
        import daily_report
        daily_report.start_scheduler()
    except Exception:  # noqa: BLE001
        logger.exception("daily report scheduler not started")
    import order_tracking
    order_tracking.start_scheduler(ORDER_TRACKING_INTERVAL_HOURS)  # 0 disables order tracking
    if os.environ.get("SALEFOX_KEEPALIVE_HOURS"):  # 18 Dec 2026: keep store accounts signed in; OFF unless set
        try:
            import keep_signed_in
            keep_signed_in.start_scheduler()
        except Exception:  # noqa: BLE001
            logger.exception("keep-signed-in scheduler not started")
    try:  # 18 Dec 2026: opt-in nightly rehearsals, only when SALEFOX_REHEARSALS_AT=HH:MM is set
        import rehearsals
        rehearsals.start_scheduler(app=app)
    except Exception:  # noqa: BLE001
        logger.exception("rehearsal scheduler not started")
    try:  # 27 Dec 2026 (step 13): light mode closes idle store windows (only while no store is busy)
        import light_mode
        light_mode.start_idle_closer()
    except Exception:  # noqa: BLE001
        logger.exception("light-mode idle closer not started")
    port = resolve_port(argv)
    host = resolve_host()
    os.environ["PORT"] = str(port)  # security.py allows Host / Origin for this port; internal calls use it too
    try:  # 29 Dec 2026 (G9): the logs bundle asks this port's /health (only inside the running app)
        import log_bundle
        log_bundle.SERVING_PORT = port
    except Exception:  # noqa: BLE001
        pass
    if os.environ.get("SALEFOX_SERVER", "").lower() == "waitress":  # production WSGI server (Docker)
        from waitress import serve
        logger.info("Serving with waitress on %s:%s", host, port)
        serve(app, host=host, port=port, threads=int(os.environ.get("SALEFOX_THREADS", "16")))
    else:
        app.run(host=host, port=port, threaded=True)


if __name__ == "__main__":
    main()
