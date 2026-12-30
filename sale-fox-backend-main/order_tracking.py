"""Order tracking: current status of every logged order, read from the store's own "My Orders" page.

For each store/profile that has orders with an Order ID in the order log, the profile's own (already
logged-in) Chrome window opens My Orders; each order card's status line ("Delivery expected by Thu Dec 10",
"Shipped", "Out for delivery", "Delivered on Aug 17", "Cancelled Today, Dec 06", "Refund completed") is
stored in data/orders/tracking.json and shown on the Orders page. No OTP is needed; nothing is clicked
except navigation. Runs on demand (POST /api/orders/tracking/refresh) and every ORDER_TRACKING_INTERVAL_HOURS.
v1.0.7 (29 Dec 2026): for shipped orders the order's own page (Flipkart order details, Amazon "Track package",
Reliance Digital order details) is opened by its link too, to keep tracking_number, delivery_otp and delivered_on
(see TRACKING_FIELDS); the delivery OTP stays in tracking.json only.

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

# ------------------------------------------------------------------------------------------------------------------
# 29 Dec 2026 (v1.0.7, client order sheet "Tracking" / "OTP" / "REC DATE"): three more fields per tracking.json entry,
# read from the store's own pages: tracking_number (courier / AWB number), delivery_otp (digits) and delivered_on
# (YYYY-MM-DD). Absent = not written; a later blank read never erases a known value. Read live 29 Dec 2026 (headless,
# read only, copied profiles; fixtures in tests_data/tracking/):
#   Flipkart: the order page's own data (React props) holds "trackingId":"FMPP…" (shown only inside "See All Updates",
#             which is never clicked) and actualDeliveredDate; a shipped page says "Delivery Requires OTP / See code here
#             when the order is out for delivery" (OTP not shown yet). NOTE "Order can be tracked by <phone>" is a phone.
#   Amazon:   the order's "Track package" page says "Tracking ID: <12 digits>"; the card says "Delivered 15 December".
#   JioMart:  "Delivered, Nov 10" / "Delivered On Oct 14"; no courier number or OTP on its pages ("Shipment ID" is
#             JioMart's own id, not a courier number).
#   Reliance Digital: the order details page has an "AWB No." label (value "-" on the cancelled order seen).
#   Croma: no order on the copied profile (signed out); only the labelled patterns below apply to its card text.
# No store has been SEEN showing a delivery OTP yet: the OTP patterns are tight labels only. The OTP is private: it is
# stored in tracking.json only and masked out of 'detail' / history / e-mail / order-log text (mask_otp).
TRACKING_FIELDS = ("tracking_number", "delivery_otp", "delivered_on")
_ID_VALUE = r"([A-Z0-9]{8,25})(?![A-Za-z0-9])"
_TRACKING_RES = [
    re.compile(r"(?i:\b(?:courier\s+)?(?:tracking\s*(?:id|no\.?|number|#)|awb\s*(?:no\.?|number|#)?|"
               r"air\s*way\s*bill\s*(?:no\.?|number)?))[ \t]*[:#]?[ \t]*\n?[ \t]*" + _ID_VALUE),
    # Flipkart's shipped step (page data / "See All Updates"): "Ekart Logistics - FMPP…"
    re.compile(r"(?i:\bekart(?:\s+logistics)?)[ \t]*-[ \t]*([A-Z]{2,6}\d{8,14})(?![A-Za-z0-9])"),
]
_OTP_LABEL = (r"delivery\s+(?:otp|code)|otp\s+for\s+(?:your\s+)?delivery(?:\s+is)?|"
              r"share\s+(?:this\s+|the\s+)?(?:otp|code)|otp")
_OTP_RE = re.compile(r"(?i:\b(" + _OTP_LABEL + r"))([ \t]*[:\-]?[ \t]*\n?[ \t]*)(?<!\d)(\d{4,6})"
                     r"(?=[ \t]*(?:$|\n|[.,;)!]|with\b|to\b|for\b|and\b))", re.M)
_NOT_DELIVERY_OTP = re.compile(r"(?i)\b(payment|bank|card|login|log\s*in|sign\s*in|verify|verification|upi|wallet|"
                               r"mobile|email|enter|sent\s+to)\W*(?:\w+\W+){0,2}$")
_MONTHS = {m: i for i, names in enumerate(
    [("jan", "january"), ("feb", "february"), ("mar", "march"), ("apr", "april"), ("may",), ("jun", "june"),
     ("jul", "july"), ("aug", "august"), ("sep", "sept", "september"), ("oct", "october"), ("nov", "november"),
     ("dec", "december")], start=1) for m in names}
_DELIVERED_RE = re.compile(
    r"(?i)(?<![a-z])(?<!be\s)(?<!been\s)delivered(?:\s+on)?[ \t]*[,:]?\s*"
    r"(?:(?:mon|tue|wed|thu|fri|sat|sun)[a-z]*\.?,?[ \t]+)?"
    r"(?:(today|yesterday)\b|(\d{1,2})(?:st|nd|rd|th)?[ \t]+([a-z]{3,9})\.?|([a-z]{3,9})\.?[ \t]+(\d{1,2})(?:st|nd|rd|th)?)"
    r"(?![\d])(?:,?[ \t]+(\d{4})(?!\d))?")


def mask_otp(text: str) -> str:
    """The text with every labelled delivery OTP replaced by '******' (for detail / history / e-mail / logs)."""
    return _OTP_RE.sub(lambda m: m.group(1) + m.group(2) + "******", text or "")


def _tracking_number(text: str, order_id: str = "") -> str:
    for rx in _TRACKING_RES:
        for m in rx.finditer(text or ""):
            value = m.group(1)
            if sum(c.isdigit() for c in value) >= 6 and value != order_id and len(set(value)) > 2:
                return value
    return ""


def _delivery_otp(text: str) -> str:
    for m in _OTP_RE.finditer(text or ""):
        if _NOT_DELIVERY_OTP.search(text[max(0, m.start() - 30):m.start()]):
            continue  # a payment / sign-in OTP sentence, not the parcel hand-over code
        return m.group(3)
    return ""


def _delivered_date(text: str, now: datetime) -> str:
    from datetime import date, timedelta
    for m in _DELIVERED_RE.finditer(text or ""):
        word, day1, mon1, mon2, day2, year = m.groups()
        if word:
            return (now.date() - timedelta(days=1 if word.lower() == "yesterday" else 0)).isoformat()
        month = _MONTHS.get((mon1 or mon2 or "").lower())
        if not month:
            continue
        try:
            if year:
                return date(int(year), month, int(day1 or day2)).isoformat()
            found = date(now.year, month, int(day1 or day2))
            if found > now.date() + timedelta(days=1):  # "Delivered, Dec 30" read in January: last year
                found = date(now.year - 1, month, int(day1 or day2))
            return found.isoformat()
        except ValueError:
            continue
    return ""


def parse_extras(store: str, card: str, detail: str = "", props: Optional[Dict[str, Any]] = None, stage: str = "",
                 order_id: str = "", now: Optional[datetime] = None) -> Dict[str, str]:
    """tracking_number / delivery_otp / delivered_on found on the store's pages; a field not found is left out.
    `props` = what the page's own data said (Flipkart: {"tracking": [...], "delivered": [epoch ms]})."""
    now = now or datetime.now()
    props = props or {}
    texts = [t for t in (detail or "", card or "") if t]
    out: Dict[str, str] = {}
    ids = [str(t).strip() for t in props.get("tracking") or [] if re.fullmatch(r"[A-Z0-9]{8,25}", str(t).strip())]
    ids = [t for t in dict.fromkeys(ids) if t != order_id and sum(c.isdigit() for c in t) >= 6]
    tracking = " / ".join(ids) or next((v for v in (_tracking_number(t, order_id) for t in texts) if v), "")
    if tracking:
        out["tracking_number"] = tracking
    otp = next((v for v in (_delivery_otp(t) for t in texts) if v), "")
    if otp:
        out["delivery_otp"] = otp
    if stage == "Delivered":
        delivered = ""
        for ms in props.get("delivered") or []:
            try:
                if 1.5e12 < float(ms) < 4e12:  # epoch milliseconds (2017..2096)
                    delivered = datetime.fromtimestamp(float(ms) / 1000).date().isoformat()
                    break
            except (TypeError, ValueError):
                continue
        delivered = delivered or next((v for v in (_delivered_date(t, now) for t in [card or "", detail or ""]) if v), "")
        if delivered:
            out["delivered_on"] = delivered
    return out


def _split_card(value: Any) -> Tuple[str, str, Dict[str, Any]]:
    """A read_cards value: the card text (str), or {"card": str, "detail": str, "props": dict} when the order's own
    detail page was read too."""
    if isinstance(value, dict):
        return str(value.get("card") or ""), str(value.get("detail") or ""), dict(value.get("props") or {})
    return str(value or ""), "", {}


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
    detail = mask_otp(detail)  # 29 Dec 2026: a delivery OTP never reaches detail / history / e-mail / order log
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


# 29 Dec 2026 (v1.0.7): the order's own page that shows the courier number / OTP, linked from My Orders. Only these
# links are opened (plain navigation, driver.get); nothing on any page is clicked or typed.
DETAIL_LINKS = {  # store: (link selector, order id in the link, host, path of the page)
    "Flipkart": ("a[href*='order_details']", r"[?&]order_id=(OD\d+)", "www.flipkart.com", r"/order_details$"),
    "Amazon": ("a[href*='progress-tracker/package'], a[href*='ship-track']", r"[?&]orderI[dD]=(\d{3}-\d{7}-\d{7})",
               "www.amazon.in", r"/progress-tracker/package/?$|/ship-track/?$"),
    "Reliance Digital": ("a[href*='/order/details']", r"[?&]orderId=([A-Z0-9]{10,30})", "www.reliancedigital.in",
                         r"/c/order/details/?$"),
}
_UNSAFE_HREF = re.compile(r"(?i)cancel|return|replace|review|rate|feedback|chat|help|contact|invoice|exchange|refund|"
                          r"logout|signout|delete|remove")
_DETAIL_READY = {"Flipkart": re.compile(r"\bOD\d{15,}"),
                 "Amazon": re.compile(r"(?i)tracking id|delivered|arriving|shipped|out for delivery|not yet shipped"),
                 "Reliance Digital": re.compile(r"(?i)\bAWB\b|shipment id")}
# Flipkart keeps the courier number and the actual delivery time in the order page's own data (the "See All Updates"
# panel shows them); read from the React props of the page that is already open: no click, no extra request.
_FLIPKART_PROPS_JS = r"""
const out = {tracking: [], delivered: []}; const seen = new WeakSet(); const t0 = Date.now();
function scan(o, depth) {
  if (!o || typeof o !== 'object' || depth > 6 || seen.has(o) || Date.now() - t0 > 3000) return;
  seen.add(o);
  if (typeof o.trackingId === 'string' && o.trackingId) out.tracking.push(o.trackingId);
  if (typeof o.actualDeliveredDate === 'number') out.delivered.push(o.actualDeliveredDate);
  for (const k of Object.keys(o).slice(0, 200)) { try { scan(o[k], depth + 1); } catch (e) {} }
}
for (const el of document.querySelectorAll('#container *')) {
  const key = Object.keys(el).find(k => k.startsWith('__reactProps$'));
  if (key) scan(el[key], 0);
  if (Date.now() - t0 > 3000) break;
}
return {tracking: [...new Set(out.tracking)].slice(0, 5), delivered: [...new Set(out.delivered)].slice(0, 5)};
"""


def detail_links(store: str, driver) -> Dict[str, str]:
    """order_id -> the order's own detail / Track package URL, from the My Orders page open in `driver`."""
    spec = DETAIL_LINKS.get(store)
    if not spec:
        return {}
    selector, id_rx, host, path_rx = spec
    rows = driver.execute_script(
        "return [...document.querySelectorAll(arguments[0])].map(a => a.href)", selector) or []
    links: Dict[str, str] = {}
    for href in rows:
        href = str(href or "")
        path = href.split("?", 1)[0].split("#", 1)[0]
        if (not href.startswith(f"https://{host}/") or _UNSAFE_HREF.search(path)
                or not re.search(path_rx, path[len(f"https://{host}"):])):
            continue
        match = re.search(id_rx, href)
        if match and match.group(1) not in links:
            links[match.group(1)] = href
    return links


def read_details(store: str, driver, links: Dict[str, str], limit: int = 8) -> Dict[str, Dict[str, Any]]:
    """order_id -> {"detail": page text, "props": page data}: opens each order's own page (navigation only)."""
    out: Dict[str, Dict[str, Any]] = {}
    for oid, href in list(links.items())[:limit]:
        driver.get(href)
        text = ""
        for _ in range(10):
            time.sleep(1)
            text = driver.execute_script("return document.body ? document.body.innerText : ''") or ""
            if _DETAIL_READY.get(store, re.compile("x^")).search(text):
                break
        if LOGIN_HINTS.get(store, "login") in (driver.current_url or "").lower():
            break  # signed out meanwhile: stop (the window is never typed into)
        props: Dict[str, Any] = {}
        if store == "Flipkart":
            try:
                props = driver.execute_script(_FLIPKART_PROPS_JS) or {}
            except Exception:  # noqa: BLE001 - the page text is still read
                props = {}
        out[oid] = {"detail": text, "props": props if isinstance(props, dict) else {}}
    return out


def _needs_detail(card_text: str, known: Dict[str, Any]) -> bool:
    """Open the order's own page only while something is still missing: the courier number once shipped, the OTP
    while on the way, the delivered date once delivered."""
    stage = parse_card(card_text)["stage"]
    if stage not in ("Shipped", "Out for delivery", "Delivered"):
        return False
    if not known.get("tracking_number"):
        return True
    if stage == "Delivered":
        return not known.get("delivered_on")
    return not known.get("delivery_otp")


def _default_cards(store: str, account: int, wanted: Optional[List[str]] = None) -> Dict[str, Any]:
    """order_id -> card text, from the profile's logged-in My Orders page. For the `wanted` orders that have shipped,
    the order's own page is read too: {"card": text, "detail": page text, "props": page data} (v1.0.7)."""
    from unified_automation import ACTIVE_RUN_STATUSES, get_engine

    engine = get_engine({"Reliance Digital": "reliance"}.get(store, store.lower()))
    with engine.lock:
        if engine.state.get("status") in ACTIVE_RUN_STATUSES:
            raise RuntimeError(f"A {store} checkout is running; tracking will retry later.")
    already_open = engine.driver_is_alive() and engine.driver_account == account
    driver = None
    try:
        # 30 Dec 2026 (client, Windows: "the Amazon window automatically pops in front of me when I am not using it"):
        # the hourly / after-order check opened a visible, maximised store window (28 Dec 20:22:05 and 21:22:25, no
        # run active). A background read never shows or raises a window (unified_automation launch_browser).
        driver = engine.launch_browser(account, initial_url=MY_ORDERS[store], background=True)
        cards = read_cards(store, driver)
        if not cards and LOGIN_HINTS.get(store, "login") in (driver.current_url or "").lower():
            raise RuntimeError(f"{store} profile {account} is not logged in.")
        if wanted and store in DETAIL_LINKS:
            try:
                known = load()
                links = {oid: href for oid, href in detail_links(store, driver).items()
                         if oid in cards and oid in set(wanted) and _needs_detail(cards[oid], known.get(oid, {}))}
                details = read_details(store, driver, links) if links else {}
                if links:
                    logger.info("Tracking: read %d of %d %s order page(s) for courier number / delivery date.",
                                len(details), len(links), store)
                return {oid: ({"card": text, **details[oid]} if oid in details else text) for oid, text in cards.items()}
            except Exception as exc:  # noqa: BLE001 - the My Orders cards are still used
                logger.warning("Tracking: %s order pages not read (%s).", store, type(exc).__name__)
        return cards
    finally:
        # 17 Dec 2026 13:27 (owner): tracking left a visible store window open after every check (hourly and 3 / 30 min
        # after each order), so Chrome windows piled up on the Mac. Close the window this check opened itself, unless a
        # checkout started on that store meanwhile.
        if driver is None and engine.driver is not None and engine.driver_account == account:
            # 30 Dec 2026: launch_browser failed after it opened the window (28 Dec 20:22: "no such window" on the first
            # page load); that window stayed open until light mode closed it 10 minutes later
            driver = engine.driver
        if not already_open and driver is not None:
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
                if read_cards is _default_cards:  # v1.0.7: it may also open these orders' own pages
                    cards = read_cards(store, account, wanted=[r["order_id"] for r in rows])
                else:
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
                card_text, detail_text, page_props = _split_card(cards[oid])
                parsed = parse_card(card_text)
                extras = parse_extras(store, card_text, detail_text, page_props, stage=parsed["stage"], order_id=oid)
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
                # v1.0.7: courier number / delivery OTP / delivered date: a known value is kept unless a new one is read
                for key in TRACKING_FIELDS:
                    if extras.get(key) or previous.get(key):
                        data[oid][key] = extras.get(key) or previous[key]
                refund = re.search(r"refund[^\n|]{0,70}", card_text, re.I)
                if refund:
                    data[oid]["refund"] = mask_otp(" ".join(refund.group(0).split())[:90])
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
