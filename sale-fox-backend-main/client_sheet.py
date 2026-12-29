"""The orders in the client's own sheet format (29 Dec 2026, owner): a second Excel download next to orders.xlsx.

The client's sheet (Sheet1, 24 columns, this order):
  SNO, MONTH, DATE, SHIP TO, BILL TO, ACCOUNT ID, ORDER ID, Virtual Card, MAIN CARDS, Fund, CHANNEL, MODEL, COLOR,
  NET LANDING, DISCOUNT, AFTER CASHBACK, REC DATE, STATUS, Tracking, OTP, PHONE, BILL STATUS, REMARK, NAME
Where each value comes from:
  MONTH / DATE      the order's date (recorded_at): 'NOV', 14
  SHIP TO / BILL TO the delivery address's person name (BILL TO: a stored billing name, else the same)
  ACCOUNT ID        the store login used (login_email), as text
  ORDER ID          the store's order id, as text
  Virtual Card      last 4 of the card the order was paid with (card_last4)
  MAIN CARDS / Fund the two labels saved with that card in Account Setup -> Cards (blank when two saved cards share
                    the last 4: never guessed)
  CHANNEL           the store name
  MODEL / COLOR     split from the product name (model_and_color)
  NET LANDING       the order total (total_amount, else unit price x quantity), a number
  REC DATE / STATUS / Tracking / OTP  order tracking (order_tracking.load): delivered_on, stage (else the row's status),
                    tracking_number, delivery_otp - read defensively, blank when absent
  PHONE             the delivery address mobile, else the login when it is a phone number
  NAME              the person the store profile belongs to (Account Setup -> People)
  DISCOUNT, AFTER CASHBACK, BILL STATUS, REMARK  blank: the client fills them in
Text in capitals (as in the client's sheet); only orders that were really placed (PLACED_STATUSES with an order id).
"""
from __future__ import annotations

import ast
import re
from datetime import datetime
from io import BytesIO
from typing import Any, Dict, Iterable, List, Optional, Tuple

HEADER = ["SNO", "MONTH", "DATE", "SHIP TO", "BILL TO", "ACCOUNT ID", "ORDER ID", "Virtual Card", "MAIN CARDS", "Fund",
          "CHANNEL", "MODEL", "COLOR", "NET LANDING", "DISCOUNT", "AFTER CASHBACK", "REC DATE", "STATUS", "Tracking",
          "OTP", "PHONE", "BILL STATUS", "REMARK", "NAME"]
WIDTHS = {"D": 14.7, "E": 11.3, "F": 28.8, "G": 22.6, "J": 12.8, "K": 12.4, "L": 20.4, "R": 14.1, "S": 23.2,
          "U": 11.0, "W": 10.8}  # the client's own column widths
DATE_FORMAT = "d-mmm"  # REC DATE as the client's sheet shows it (16-Nov)
# Placed on the store (daily_report.PLACED_STATUSES + 'Cancel not confirmed': placed, a cancel was tried and the store
# still shows it active). Left out: Rehearsed / Card check passed (Test only), Not placed, Stopped, Failed,
# COD not available, Payment pending / Awaiting ... (no confirmation yet).
PLACED_STATUSES = ("Confirmed", "Cancelled", "Cancellation requested", "Cancel not confirmed", "Returned", "Refunded")

_SIZE_PAIR_RE = re.compile(r"(\d+)\s*(?:GB)?\s*\+\s*(\d+)\s*(GB|TB)\b", re.I)   # 8+128GB, 8GB+256GB
_SIZE_RE = re.compile(r"\d+(?:\.\d+)?\s*(GB|TB|MB)\b", re.I)
_NETWORK_RE = re.compile(r"^[2345]g$", re.I)
_MOBILE_RE = re.compile(r"(?<![\d+])(?:\+?91[\s-]?)?([6-9]\d{4})[\s-]?(\d{5})(?!\d)")
_KEEP_WORDS = {"certified", "re-newed", "renewed", "refurbished", "pre-owned"}  # a refurbished phone stays visible


def _identity():
    import sys
    from pathlib import Path
    here = str(Path(__file__).resolve().parent)
    if here not in sys.path:
        sys.path.insert(0, here)
    import product_identity
    return product_identity


def model_and_color(name: Any) -> Tuple[str, str]:
    """('IPHONE 17 256', 'GREEN') from 'Apple iPhone 17 (Green, 256 GB)'. Brand words are dropped as the client does
    (Apple, SAMSUNG, vivo, OPPO, boAt ...; series names such as iPhone / Galaxy / Redmi stay), except when the model
    would then start with a digit ('OnePlus 13R' stays 'ONEPLUS 13R'); storage is kept as the number ('256', '1TB');
    RAM, '5G' and product-type words are dropped. No colour found: COLOR '' and MODEL the cleaned name."""
    title = " ".join(str(name or "").split())
    if not title:
        return "", ""
    pi = _identity()
    ident = pi.parse(title)
    colour = " ".join(str(ident.get("colour") or "").split())
    head = pi.SEPARATORS.split(title, maxsplit=1)[0]
    head = _SIZE_PAIR_RE.sub(" ", head)
    head = _SIZE_RE.sub(" ", head)
    if colour:  # a colour written inside the name ('OPPO Reno16 5G Starry White 8+128GB') is not part of the model
        head = re.sub(r"(?<!\w)" + r"\s+".join(map(re.escape, colour.split())) + r"(?!\w)", " ", head, flags=re.I)
    drop = set(pi.NOISE) - _KEEP_WORDS
    words: List[str] = []
    brand_word = ""
    for raw in head.split():
        w = raw.strip(".,;:'\"…")
        low = w.lower()
        if not w or low in drop or _NETWORK_RE.match(w) or not re.search(r"[A-Za-z0-9]", w):
            continue
        if not words and not brand_word and low in pi.BRANDS and low not in pi.SERIES_KEEP:
            brand_word = w
            continue
        words.append(w)
    if brand_word and (not words or words[0][:1].isdigit()):
        words.insert(0, brand_word)
    storage = ident.get("storage_gb")
    if storage:
        storage = float(storage)
        if storage >= 1024 and storage % 1024 == 0:
            words.append(f"{int(storage // 1024)}TB")
        else:
            words.append(str(int(storage)) if storage == int(storage) else f"{storage:g}")
    return " ".join(words).upper(), colour.upper()


# ------------------------------------------------------------------------------------------------- one order row
def _address(value: Any) -> Any:
    if isinstance(value, str) and value.strip().startswith("{"):
        try:
            return ast.literal_eval(value.strip())
        except Exception:  # noqa: BLE001 - a damaged stored dict is read as text
            return value
    return value


def _name_from_text(text: str) -> str:
    """'Sample Testname' from 'Sample Testname, SECOND FLOOR, AB-12C, ..., Delhi - 110001 (as shown by Flipkart)'
    (the order the stores print it, order_log.address_from_page_text); '' when the first part is not a name."""
    text = re.sub(r"\s*\(as shown by [^)]*\)\s*$", "", text.strip())
    if " — " in text:  # readable_address form: 'Label — Name, house, ...'
        text = text.split(" — ", 1)[1]
    first = text.split(",", 1)[0].strip()
    if first and not re.search(r"\d", first) and re.search(r"[A-Za-z]", first) and len(first.split()) <= 5:
        return first
    return ""


def _names_and_mobile(value: Any) -> Tuple[str, str, str]:
    a = _address(value)
    if isinstance(a, dict):
        ship = " ".join(str(a.get("name") or "").split())
        bill = " ".join(str(a.get("billing_name") or a.get("bill_to") or "").split()) or ship
        mobile = re.sub(r"\D", "", str(a.get("mobile") or a.get("phone") or ""))
        if len(mobile) == 12 and mobile.startswith("91"):
            mobile = mobile[2:]
        return ship, bill, mobile if re.fullmatch(r"[6-9]\d{9}", mobile) else ""
    text = "" if a is None else str(a)
    name = _name_from_text(text)
    m = _MOBILE_RE.search(text)
    return name, name, (m.group(1) + m.group(2)) if m else ""


def _phone_login(login: str) -> str:
    if "@" in login:
        return ""
    digits = re.sub(r"\D", "", login)
    if len(digits) == 12 and digits.startswith("91"):
        digits = digits[2:]
    return digits if re.fullmatch(r"[6-9]\d{9}", digits) else ""


def _number_or_text(value: Any) -> Any:
    """A digits-only value as a number (1111, 135790), unless a leading 0 would be lost ('0123' stays text)."""
    text = str(value or "").strip()
    if not text:
        return None
    if re.fullmatch(r"[1-9]\d{0,14}", text):
        return int(text)
    return text


def _label(value: Any) -> Any:
    """A card label: '1111' -> 1111 (a number, as in the client's sheet), other text in capitals."""
    text = " ".join(str(value or "").split())
    return _number_or_text(text) if re.fullmatch(r"\d+", text) else _text(text)


def _amount(value: Any) -> Optional[float]:
    if value in (None, ""):
        return None
    try:
        return float(str(value).replace(",", "").replace("₹", "").strip())
    except (TypeError, ValueError):
        return None


def _whole(number: Optional[float]) -> Any:
    if number is None:
        return None
    return int(number) if float(number).is_integer() else round(number, 2)


def net_landing(row: Dict[str, Any]) -> Any:
    """The order total paid (as export_xlsx_bytes reads it): total_amount, else unit_price x quantity."""
    total = _amount(row.get("total_amount"))
    if total is None:
        unit = _amount(row.get("unit_price"))
        if unit is not None:
            try:
                quantity = int(float(row.get("quantity") or 1))
            except (TypeError, ValueError):
                quantity = 1
            total = unit * max(1, quantity)
    return _whole(total)


def _date(value: Any) -> Optional[datetime]:
    text = str(value or "").strip()[:10]
    try:
        return datetime.strptime(text, "%Y-%m-%d")
    except ValueError:
        return None


def _text(value: Any) -> Any:
    """Capitals, single spaces; '' -> None."""
    text = " ".join(str(value or "").split()).upper()
    return _safe(text)


def _safe(text: str) -> Any:
    """'' -> None; scraped text starting with '=' is quoted (openpyxl would store it as a formula)."""
    if not text:
        return None
    return "'" + text if text.startswith("=") else text


def is_placed(row: Dict[str, Any]) -> bool:
    return str(row.get("status") or "") in PLACED_STATUSES and bool(str(row.get("order_id") or "").strip())


def _card_labels(cards: Iterable[Dict[str, Any]]) -> Dict[str, Optional[Dict[str, Any]]]:
    """{last4: card} for last-4 digits saved once; None when two saved cards share them (then nothing is guessed)."""
    out: Dict[str, Optional[Dict[str, Any]]] = {}
    for c in cards or []:
        if not isinstance(c, dict):
            continue
        last4 = re.sub(r"\D", "", str(c.get("last4") or ""))[-4:]
        if last4:
            out[last4] = None if last4 in out else c
    return out


def _profile_key(row: Dict[str, Any]) -> Optional[Tuple[str, int]]:
    try:  # the same key the Orders page uses (app._add_profile_names): 'Reliance Digital' -> 'reliance', 'Mi' -> 'xiaomi'
        import account_setup
        store = account_setup.store_key(row.get("store"))
    except Exception:  # noqa: BLE001
        store = str(row.get("store") or "").strip().lower()
    try:
        return store, int(row.get("account") or 0)
    except (TypeError, ValueError):
        return None


def client_row(n: int, row: Dict[str, Any], cards: Dict[str, Optional[Dict[str, Any]]],
               tracking: Dict[str, Dict[str, Any]], profiles: Dict[Tuple[str, int], Dict[str, Any]]) -> List[Any]:
    when = _date(row.get("recorded_at"))
    ship, bill, mobile = _names_and_mobile(row.get("delivery_address"))
    login = " ".join(str(row.get("login_email") or "").split())
    order_id = str(row.get("order_id") or "").strip()
    last4 = re.sub(r"\D", "", str(row.get("card_last4") or ""))[-4:]
    card = cards.get(last4) if last4 else None
    t = tracking.get(order_id) if isinstance(tracking.get(order_id), dict) else {}
    model, color = model_and_color(row.get("product_name"))
    person = (profiles.get(_profile_key(row)) or {}).get("person", "") if _profile_key(row) else ""
    return [
        n,
        when.strftime("%b").upper() if when else None,
        when.day if when else None,
        _text(ship),
        _text(bill),
        _safe(login),                                   # the login as typed on the store (an email stays lower case)
        _safe(order_id),
        _number_or_text(last4),
        _label((card or {}).get("main_card")),
        _text((card or {}).get("fund")),
        _text(row.get("store")),
        _text(model),
        _text(color),
        net_landing(row),
        None,                                           # DISCOUNT (the client fills it in)
        None,                                           # AFTER CASHBACK
        _date(t.get("delivered_on")),
        _text(t.get("stage") or row.get("status")),
        _text(t.get("tracking_number")),
        _number_or_text(t.get("delivery_otp")),
        _number_or_text(mobile or _phone_login(login)),
        None,                                           # BILL STATUS
        None,                                           # REMARK
        _text(person),
    ]


def _load_cards() -> List[Dict[str, Any]]:
    try:
        import account_setup
        return account_setup.list_cards()
    except Exception:  # noqa: BLE001 - an unreadable cards file never stops the export (MAIN CARDS / Fund blank)
        return []


def _load_tracking() -> Dict[str, Dict[str, Any]]:
    try:
        import order_tracking
        data = order_tracking.load()
        return data if isinstance(data, dict) else {}
    except Exception:  # noqa: BLE001
        return {}


def _load_profiles() -> Dict[Tuple[str, int], Dict[str, Any]]:
    try:
        import account_setup
        return account_setup.profile_index()
    except Exception:  # noqa: BLE001 - a broken setup file never hides the orders (NAME blank)
        return {}


def client_rows(orders: Iterable[Dict[str, Any]], cards: Optional[List[Dict[str, Any]]] = None,
                tracking: Optional[Dict[str, Dict[str, Any]]] = None,
                profiles: Optional[Dict[Tuple[str, int], Dict[str, Any]]] = None) -> List[List[Any]]:
    """The sheet's body rows: placed orders only, oldest first, SNO 1, 2, 3 ... (None = read it from the app)."""
    cards_by_last4 = _card_labels(_load_cards() if cards is None else cards)
    tracking = _load_tracking() if tracking is None else tracking
    profiles = _load_profiles() if profiles is None else profiles
    placed = sorted((r for r in orders or [] if isinstance(r, dict) and is_placed(r)),
                    key=lambda r: str(r.get("recorded_at") or ""))
    return [client_row(i, r, cards_by_last4, tracking, profiles) for i, r in enumerate(placed, start=1)]


def export_client_xlsx_bytes(orders: Iterable[Dict[str, Any]], cards: Optional[List[Dict[str, Any]]] = None,
                             tracking: Optional[Dict[str, Dict[str, Any]]] = None,
                             profiles: Optional[Dict[Tuple[str, int], Dict[str, Any]]] = None) -> bytes:
    """The workbook (bytes, so nothing is written to disk): Sheet1 with the client's header, widths and look."""
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Border, Font, Side
    wb = Workbook()
    ws = wb.active
    ws.title = "Sheet1"
    side = Side(style="medium")
    border = Border(left=side, right=side, top=side, bottom=side)
    centre = Alignment(horizontal="center", vertical="center")
    ws.append(HEADER)
    for cell in ws[1]:
        cell.font = Font(name="Verdana", size=10, bold=True)
        cell.alignment = centre
        cell.border = border
    rec_date = HEADER.index("REC DATE")
    for values in client_rows(orders, cards=cards, tracking=tracking, profiles=profiles):
        ws.append(values)
        for i, cell in enumerate(ws[ws.max_row]):
            cell.font = Font(name="Arial", size=10)
            cell.alignment = centre
            cell.border = border
            if i == rec_date and cell.value is not None:
                cell.number_format = DATE_FORMAT
    for col, width in WIDTHS.items():
        ws.column_dimensions[col].width = width
    out = BytesIO()
    wb.save(out)
    return out.getvalue()
