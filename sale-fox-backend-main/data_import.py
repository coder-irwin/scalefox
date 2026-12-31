"""Import store profiles, cards, delivery addresses and payment defaults from a CSV / Excel file, or everything from a
Scalefox data file (data_bundle.py), 28 Dec 2026. Schema: docs/USER_GUIDE.md "Import from a spreadsheet".

Flow: preview(file) parses and checks every row and keeps the checked plan in memory only (never on disk; the uploaded
file is parsed from memory and dropped) under a random token for PLAN_TTL_S seconds -> the person reads the preview
(per-row errors / warnings, add / update / unchanged, what changes) -> confirm(token) saves the rows that passed, through
the app's own functions (account_setup.save_profiles / save_profile / save_cards / save_defaults, delivery_addresses.save,
credentials.set_password, order_log.append_order), and reports the result per row. Nothing is saved before confirm.

Re-importing the same profile (platform + profile number), card (last 4 digits) or address (PIN + house line + receiver)
updates it; an empty cell keeps what is saved. OTPs and card / UPI PINs are never read. Passwords, CVVs and card
numbers are never returned, logged or echoed: the preview says "password given (hidden)" / "**** 1111" / "CVV given".
"""
from __future__ import annotations

import csv
import io
import re
import secrets
import sys
import threading
import time
from datetime import date, datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

BACKEND = Path(__file__).resolve().parent
if str(BACKEND / "automation") not in sys.path:
    sys.path.insert(0, str(BACKEND / "automation"))

import account_setup as setup  # noqa: E402
import data_bundle  # noqa: E402
import delivery_addresses  # noqa: E402

SCHEMA_VERSION = 1
MAX_FILE_BYTES = 1_500_000
MAX_ROWS = 5000
PLAN_TTL_S = 15 * 60
MAX_PLANS = 8
PASSWORD_MAX = 128
UPI_RE = re.compile(r"[\w.\-]{2,64}@[A-Za-z][\w]{1,32}")
OTP_STORES = ("flipkart", "jiomart", "croma", "reliance")  # sign in with an OTP (GUIDES); a password is not used there

KINDS = ("profile", "card", "address", "payment")
COLUMNS: Dict[str, List[str]] = {
    "profile": ["platform", "profile", "label", "email", "phone", "password", "upi_id", "gstin", "business_name",
                "amazon_business"],
    "card": ["card_label", "card_number", "card_last4", "expiry", "card_name", "cvv", "bank", "main_card", "fund", "card_type"],
    "address": ["address_label", "name", "mobile", "house", "area", "landmark", "city", "state", "pincode",
                "address_type", "floor"],
    "payment": ["upi_id", "netbanking_bank"],
}
SHEETS = {"profiles": "profile", "cards": "card", "addresses": "address", "delivery addresses": "address",
          "payment defaults": "payment", "payment": "payment"}
SHEET_TITLES = {"profile": "Profiles", "card": "Cards", "address": "Addresses", "payment": "Payment defaults"}
IGNORED_SHEETS = ("read me", "readme", "examples", "example", "instructions")
CSV_COLUMNS = ["type"] + list(dict.fromkeys(c for k in KINDS for c in COLUMNS[k]))
ALIASES = {"store": "platform", "account": "profile", "profile_no": "profile", "profile_number": "profile",
           "nickname": "label", "profile_name": "label", "upi": "upi_id", "gst": "gstin", "gst_number": "gstin",
           "gst_business_name": "business_name", "name_on_card": "card_name", "card_holder": "card_name",
           "expiry_date": "expiry", "pin_code": "pincode", "postal_code": "pincode", "kind": "type",
           "mobile_number": "phone", "login_email": "email", "store_password": "password", "main_cards": "main_card"}
# never read: one-time codes and PINs (a column with one of these names is skipped, its cells untouched)
FORBIDDEN = {"otp", "one_time_password", "pin", "card_pin", "atm_pin", "upi_pin", "mpin", "ipin", "netbanking_password",
             "bank_password"}
PLATFORM_ALIASES = {"mi": "xiaomi", "mi (xiaomi)": "xiaomi", "mi xiaomi": "xiaomi", "jio mart": "jiomart",
                    "reliance digital": "reliance", "reliance-digital": "reliance", "reliancedigital": "reliance"}
FIELD_NAMES = {"label": "name", "email": "sign-in ID", "contact_email": "contact email", "gst_number": "GSTIN",
               "gst_business_name": "business name", "amazon_business": "Amazon Business", "upi_id": "UPI ID",
               "password": "password"}

_plans: Dict[str, Dict[str, Any]] = {}
_plans_lock = threading.Lock()
_apply_lock = threading.Lock()


class ImportError_(ValueError):
    """A file that cannot be read at all (message safe to show)."""


# ---------------------------------------------------------------- masking (what the dashboard may see)
def mask_phone(value: Any) -> str:
    digits = re.sub(r"\D", "", str(value or ""))
    return ("*" * (len(digits) - 4) + digits[-4:]) if len(digits) > 4 else digits


def mask_login(value: Any) -> str:
    text = str(value or "")
    return text if "@" in text else mask_phone(text)


def mask_card(last4: Any) -> str:
    return f"**** {last4}" if last4 else ""


_LONG_DIGITS = re.compile(r"\d(?:[ -]?\d){9,18}")  # 10-19 digits: a phone or card number, never a date


def scrub(text: Any) -> str:
    """A message with any long digit run (phone, card number) reduced to its last 4 digits."""
    return _LONG_DIGITS.sub(lambda m: mask_phone(m.group(0)), str(text or ""))


# ---------------------------------------------------------------- parsing (in memory only)
def _norm_header(text: Any) -> str:
    key = re.sub(r"[^a-z0-9]+", "_", str(text or "").strip().lower().rstrip("*")).strip("_")
    return ALIASES.get(key, key)


def _cell(value: Any) -> Tuple[str, str]:
    """(text, kind) of one spreadsheet cell; kind: '' text, 'number', 'date'."""
    if value is None:
        return "", ""
    if isinstance(value, bool):
        return ("yes" if value else "no"), ""
    if isinstance(value, int):
        return str(value), "number"
    if isinstance(value, float):
        return (str(int(value)) if value.is_integer() else repr(value)), "number"
    if isinstance(value, datetime):
        return value.strftime("%Y-%m-%d"), "date"
    if isinstance(value, date):
        return value.strftime("%Y-%m-%d"), "date"
    return str(value).strip(), ""


def _rows_from_table(header: List[Any], body: List[Tuple[int, List[Any]]], where: str, kind: str | None,
                     notes: List[str]) -> List[Dict[str, Any]]:
    keys = [_norm_header(h) for h in header]
    skip = {i for i, k in enumerate(keys) if k in FORBIDDEN}
    for i in sorted(skip):
        hint = " (for a PIN code, name the column pincode)" if keys[i] == "pin" else ""
        notes.append(f"{where}: the column '{header[i]}' was skipped: OTPs and PINs are never imported or saved{hint}.")
    known = set(CSV_COLUMNS)
    for i, k in enumerate(keys):
        if i not in skip and k and k not in known:
            notes.append(f"{where}: the column '{header[i]}' is not used by the import and was ignored.")
    if kind is None and "type" not in keys:
        raise ImportError_(f"{where}: add a 'type' column (profile, card, address or payment) - download the template "
                           "to see the columns.")
    rows = []
    for line, cells in body:
        values: Dict[str, str] = {}
        types: Dict[str, str] = {}
        for i, k in enumerate(keys):
            if i in skip or not k or k not in known or i >= len(cells):
                continue
            text, cell_kind = _cell(cells[i])
            if text and not values.get(k):
                values[k], types[k] = text, cell_kind
        if not any(values.values()):
            continue
        row_kind = values.pop("type", "").strip().lower()
        if row_kind.startswith("#"):
            continue  # example / comment row
        rows.append({"ref": f"{where} row {line}", "kind": kind or row_kind, "type_cell": row_kind if kind else "",
                     "values": values, "cell_types": types})
    return rows


def _decode(data: bytes) -> str:
    for enc in ("utf-8-sig", "cp1252"):
        try:
            return data.decode(enc)
        except UnicodeDecodeError:
            continue
    raise ImportError_("The CSV file's text encoding is not readable: save it as 'CSV UTF-8' and try again.")


def parse_csv(data: bytes) -> Tuple[List[Dict[str, Any]], List[str]]:
    text = _decode(data)
    first = text.split("\n", 1)[0]
    delimiter = next((d for d in (",", ";", "\t") if d in first), ",")  # Excel in some regions saves with ';'
    table = list(csv.reader(io.StringIO(text), delimiter=delimiter))
    while table and not any(c.strip() for c in table[0]):
        table.pop(0)
    if not table:
        raise ImportError_("The file is empty.")
    notes: List[str] = []
    body = [(i + 2, row) for i, row in enumerate(table[1:])]
    return _rows_from_table(table[0], body, "CSV", None, notes), notes


def parse_xlsx(data: bytes) -> Tuple[List[Dict[str, Any]], List[str]]:
    import openpyxl
    try:
        wb = openpyxl.load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    except Exception:  # noqa: BLE001 - any unreadable workbook gets the same plain answer
        raise ImportError_("This Excel file cannot be read: save it as .xlsx (Excel Workbook) and try again.") from None
    rows: List[Dict[str, Any]] = []
    notes: List[str] = []
    try:
        for ws in wb.worksheets:
            name = " ".join(str(ws.title).split()).lower()
            if name in IGNORED_SHEETS:
                continue
            table, filled = [], 0
            for r in ws.iter_rows(values_only=True):
                table.append(r)
                filled += 1 if any(_cell(c)[0] for c in r) else 0
                if filled > MAX_ROWS + 1 or len(table) > 20 * MAX_ROWS:
                    raise ImportError_(f"Sheet '{ws.title}' has more than {MAX_ROWS} rows; split it into smaller files.")
            start = next((i for i, r in enumerate(table) if any(_cell(c)[0] for c in r)), None)
            if start is None:
                continue
            body = [(start + i + 2, list(r)) for i, r in enumerate(table[start + 1:])]
            kind = SHEETS.get(name)
            if kind is None and "type" not in [_norm_header(h) for h in table[start]]:
                notes.append(f"Sheet '{ws.title}' was skipped (not one of: Profiles, Cards, Addresses, Payment defaults).")
                continue
            rows += _rows_from_table(list(table[start]), body, f"Sheet '{ws.title}'", kind, notes)
    finally:
        wb.close()
    return rows, notes


def parse_file(filename: str, data: bytes) -> Tuple[List[Dict[str, Any]], List[str]]:
    if not data:
        raise ImportError_("The file is empty.")
    if len(data) > MAX_FILE_BYTES:
        raise ImportError_(f"The file is larger than {MAX_FILE_BYTES // 1_000_000} MB; split it into smaller files.")
    name = str(filename or "").lower()
    if name.endswith((".xlsx", ".xlsm")) or data[:2] == b"PK":
        rows, notes = parse_xlsx(data)
    elif name.endswith((".csv", ".txt")) or not name:
        rows, notes = parse_csv(data)
    else:
        raise ImportError_("Upload a .csv or .xlsx file (an .xls file: open it in Excel and save as .xlsx).")
    if len(rows) > MAX_ROWS:
        raise ImportError_(f"The file has more than {MAX_ROWS} rows; split it into smaller files.")
    return rows, notes


# ---------------------------------------------------------------- checks per row
def platform_key(value: Any) -> str:
    text = " ".join(str(value or "").lower().split())
    return setup.store_key(PLATFORM_ALIASES.get(text, text))


def profile_number(value: Any) -> Optional[int]:
    m = re.fullmatch(r"(?:profile|id|account)?\s*#?\s*(\d{1,3})(?:\.0+)?", str(value or "").strip().lower())
    return int(m.group(1)) if m else None


def _yes_no(value: Any) -> Optional[bool]:
    text = str(value or "").strip().lower()
    if not text:
        return None
    if text in ("yes", "y", "true", "1", "x"):
        return True
    if text in ("no", "n", "false", "0"):
        return False
    return None


def _new_item(ref: str, kind: str, title: str) -> Dict[str, Any]:
    return {"ref": ref, "kind": kind, "title": title, "action": "add", "errors": [], "warnings": [], "changes": [],
            "details": "", "_data": {}}


def _clean_phone(value: Any) -> str:
    digits = re.sub(r"\D", "", str(value or ""))
    return digits[2:] if len(digits) == 12 and digits.startswith("91") else digits


def profile_item_from_values(ref: str, store: str, n: Optional[int], provided: Dict[str, Any], raw_store: Any = "",
                             raw_profile: Any = "") -> Dict[str, Any]:
    """Check one profile row. `provided`: label, login, contact_email, password, upi_id, gstin, business_name,
    amazon_business - a missing key keeps what is saved."""
    name = setup.STORE_NAMES.get(store, str(raw_store or "?"))
    item = _new_item(ref, "profile", f"{name} profile {n if n else raw_profile or '?'}")
    errors, warnings = item["errors"], item["warnings"]
    if not store:
        errors.append(f"Unknown platform '{raw_store}': use one of {', '.join(setup.STORE_NAMES.values())}." if raw_store
                      else "Enter the platform (e.g. Amazon).")
    if n is None or not 1 <= n <= setup.MAX_ACCOUNTS:
        errors.append(f"The profile must be a number from 1 to {setup.MAX_ACCOUNTS}.")
    login = str(provided.get("login") or "")
    if login:
        problem = setup.email_problem(login) if "@" in login else setup.phone_problem(login)
        if problem:  # (an email on a mobile-only store: validate_profiles warns when compared)
            errors.append(f"Sign-in ID: {problem}")
    if provided.get("contact_email") and setup.email_problem(provided["contact_email"]):
        errors.append(f"Email: {setup.email_problem(provided['contact_email'])}")
    password = provided.get("password")
    if password is not None:
        if len(password) > PASSWORD_MAX:
            errors.append(f"The password is longer than {PASSWORD_MAX} characters.")
        elif store in OTP_STORES:
            warnings.append(f"{name} signs in with an OTP; the password is saved but the store may never ask for it.")
    if provided.get("upi_id") and not UPI_RE.fullmatch(provided["upi_id"]):
        errors.append("The UPI ID must look like name@bank.")
    if provided.get("gstin") and setup.gstin_problem(provided["gstin"]):
        errors.append(f"GSTIN: {setup.gstin_problem(provided['gstin'])}")
    if "amazon_business" in provided and provided["amazon_business"] is None:
        errors.append("amazon_business must be yes or no (or empty).")
    item["_data"] = {"store": store, "account": n, "provided": provided}
    return item


def _profile_from_row(r: Dict[str, Any]) -> Dict[str, Any]:
    v = r["values"]
    store, n = platform_key(v.get("platform")), profile_number(v.get("profile"))
    email = v.get("email", "").strip()
    phone = _clean_phone(v.get("phone")) if v.get("phone") else ""
    provided: Dict[str, Any] = {}
    if v.get("label"):
        provided["label"] = " ".join(v["label"].split())[:setup.LABEL_MAX]
    # the store's sign-in ID: the mobile number when given (stores that sign in by OTP need it), else the email;
    # an email next to a mobile number (or on a mobile-only store) becomes the profile's contact email
    if phone:
        provided["login"] = phone
    elif email and store not in setup.MOBILE_ONLY_STORES:
        provided["login"] = email
    if email and provided.get("login") != email:
        provided["contact_email"] = email
    if v.get("password"):
        provided["password"] = v["password"]
    for key in ("upi_id", "gstin", "business_name"):
        if v.get(key):
            provided[key] = v[key].strip().upper() if key == "gstin" else v[key].strip()
    if v.get("amazon_business"):
        provided["amazon_business"] = _yes_no(v["amazon_business"])
    return profile_item_from_values(r["ref"], store, n, provided, v.get("platform"), v.get("profile"))


def _card_input(v: Dict[str, str], types: Dict[str, str], item: Dict[str, Any]) -> Dict[str, Any]:
    number = re.sub(r"[\s-]", "", v.get("card_number", ""))
    expiry = v.get("expiry", "")
    if types.get("card_number") == "number" and len(re.sub(r"\D", "", number)) >= 15:
        item["errors"].append("Excel stored the card number as a number and may have changed its last digits: format "
                              "the card_number column as Text and type the number again.")
    if types.get("expiry") == "date":
        d = datetime.strptime(expiry, "%Y-%m-%d")
        if d.day == 1:
            expiry = f"{d.month:02d}/{d.year % 100:02d}"
        else:
            item["errors"].append("Excel turned the expiry into a date: format the expiry column as Text and type MM/YY.")
    cvv = v.get("cvv", "").strip()
    if cvv and types.get("cvv") == "number" and len(cvv) < 3:
        item["errors"].append("Excel dropped a leading 0 of the CVV: format the cvv column as Text and type it again.")
    card = {"label": v.get("card_label", ""), "name": v.get("card_name", ""), "expiry": expiry, "bank": v.get("bank", "")}
    if number:
        card["number"] = number
    elif v.get("card_last4"):
        card["last4"] = v["card_last4"]
    if cvv:
        card["cvv"] = cvv
    for key in setup.SHEET_LABEL_KEYS:  # 29 Dec 2026: optional order-sheet labels; an empty cell keeps the saved one
        if v.get(key, "").strip():
            card[key] = v[key].strip()
    if v.get("card_type", "").strip():  # 31 Dec 2026: Credit / Debit (an empty cell keeps the saved one)
        card["card_type"] = v["card_type"].strip()
    return card


def card_item(ref: str, card: Dict[str, Any], item: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Check one card (validate_cards rules: Luhn, expiry not passed, name, CVV 3 / 4 digits on Amex)."""
    digits = re.sub(r"\D", "", str(card.get("number") or card.get("last4") or ""))
    item = item or _new_item(ref, "card", "Card")
    item["title"] = f"Card {mask_card(digits[-4:])}" if len(digits) >= 4 else "Card"
    if any(str(card.get(k) or "").strip() for k in ("pin", "otp", "password")):
        item["errors"].append("A card PIN / OTP / password is never imported.")
        return item
    if not card.get("number") and not card.get("last4"):
        item["errors"].append("Enter the card number (or at least its last 4 digits in card_last4).")
        return item
    if card.get("number") and not str(card.get("expiry") or "").strip():
        item["errors"].append("Enter the expiry as MM/YY.")
        return item
    if not item["errors"]:
        clean, errors = setup.validate_cards([card])
        item["errors"] += [scrub(re.sub(r"^Card 1: ", "", e)) for e in errors]
        if clean:
            item["_data"] = {"card": {**card, **{k: clean[0][k] for k in ("last4", "expiry") if clean[0].get(k)}},
                             "last4": clean[0]["last4"], "brand": clean[0].get("brand", ""), "label": clean[0]["label"]}
            notice = setup.card_test_notice(clean[0])
            if notice:
                item["warnings"].append(notice)
            if not card.get("cvv") and clean[0].get("number"):
                item["warnings"].append("No CVV given: the store's payment page waits for you to type it (add it here "
                                        "or later on Account Setup -> Cards).")
    return item


def address_item(ref: str, data: Dict[str, Any]) -> Dict[str, Any]:
    clean, errors = delivery_addresses.validate(data)
    item = _new_item(ref, "address", f"Address {clean.get('label') if data.get('label') else (clean.get('city') or '')} "
                                     f"{clean.get('pincode') or ''}".strip())
    item["errors"] += errors
    item["_data"] = {"address": clean, "label_given": bool(str(data.get("label") or "").strip())}
    return item


def _address_from_row(r: Dict[str, Any]) -> Dict[str, Any]:
    v = r["values"]
    data = {"label": v.get("address_label", ""), "name": v.get("name", ""), "mobile": v.get("mobile", ""),
            "house": v.get("house", ""), "area": v.get("area", ""), "landmark": v.get("landmark", ""),
            "city": v.get("city", ""), "state": v.get("state", ""), "pincode": v.get("pincode", ""),
            "type": v.get("address_type", "") or "Home", "floor": v.get("floor", "")}
    return address_item(r["ref"], data)


def payment_item(ref: str, upi: str, bank: str) -> Dict[str, Any]:
    item = _new_item(ref, "payment", "Payment defaults")
    upi, bank = str(upi or "").strip(), " ".join(str(bank or "").split())[:40]
    if upi and not UPI_RE.fullmatch(upi):
        item["errors"].append("The UPI ID must look like name@bank.")
    if not upi and not bank:
        item["errors"].append("Enter a UPI ID and / or a net-banking bank.")
    item["_data"] = {"upi_id": upi, "netbanking_bank": bank}
    return item


def items_from_rows(rows: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    items = []
    for r in rows:
        kind = r["kind"]
        if kind not in KINDS:
            item = _new_item(r["ref"], "unknown", "Row")
            item["errors"].append(f"Unknown type '{kind}': use profile, card, address or payment.")
        elif r.get("type_cell") and r["type_cell"] != kind:
            item = _new_item(r["ref"], kind, "Row")
            item["errors"].append(f"This row says type '{r['type_cell']}' on the {SHEET_TITLES[kind]} sheet.")
        elif kind == "profile":
            item = _profile_from_row(r)
        elif kind == "card":
            item = _new_item(r["ref"], "card", "Card")
            card = _card_input(r["values"], r["cell_types"], item)
            item = card_item(r["ref"], card, item)
        elif kind == "address":
            item = _address_from_row(r)
        else:
            item = payment_item(r["ref"], r["values"].get("upi_id", ""), r["values"].get("netbanking_bank", ""))
        items.append(item)
    return items


# ---------------------------------------------------------------- compare with what is saved (add / update / unchanged)
def _existing_profiles() -> Dict[Tuple[str, int], Dict[str, Any]]:
    data = setup._read_accounts_raw()
    out = {}
    for store in setup.STORES:
        for e in data.get(store) or []:
            try:
                if isinstance(e, dict):
                    out[(store, int(e.get("account", 0) or 0))] = e
            except (TypeError, ValueError):
                continue
    return out


def _merged_profile(store: str, n: int, old: Optional[Dict[str, Any]], p: Dict[str, Any]) -> Dict[str, Any]:
    """accounts.json fields after the import (an empty / missing cell keeps the saved value)."""
    old = old or {}
    row = {"account": n, "label": p.get("label") or old.get("label") or f"{setup.STORE_NAMES[store]} ID {n}",
           "email": p.get("login") or str(old.get("email") or ""),
           "gst_number": p.get("gstin") or str(old.get("gst_number") or ""),
           "gst_business_name": p.get("business_name") or str(old.get("gst_business_name") or ""),
           "upi_id": p.get("upi_id") or str(old.get("upi_id") or "")}
    if store == "amazon":
        ab = p.get("amazon_business")
        row["amazon_business"] = bool(old.get("amazon_business")) if ab is None else bool(ab)
    return row


def _profile_input(row: Dict[str, Any]) -> Dict[str, Any]:
    """An accounts.json row in the shape save_profiles takes."""
    return {"account": row.get("account"), "label": row.get("label"), "login": row.get("email") or "",
            "gstin": row.get("gst_number") or "", "business_name": row.get("gst_business_name") or "",
            "amazon_business": bool(row.get("amazon_business")), "upi_id": row.get("upi_id") or ""}


def _password_unchanged(creds, store: str, n: int, password: str) -> bool:
    try:
        return bool(creds.has_password(store, n)) and creds.get_password(store, n) == password
    except Exception:  # noqa: BLE001
        return False


def _compare_profile(item: Dict[str, Any], existing, contacts, creds) -> None:
    d = item["_data"]
    store, n, p = d["store"], d["account"], d["provided"]
    old = existing.get((store, n))
    merged = _merged_profile(store, n, old, p)
    _, errors, warnings = setup.validate_profiles(store, [_profile_input(merged)])
    item["errors"] += [scrub(e) for e in errors]
    item["warnings"] += [w for w in warnings if w not in item["warnings"]]
    if "password" in p and creds is None:
        p.pop("password")
        item["warnings"].append("Saving store passwords is not available in this version of the app: the password was "
                                "not imported (the rest of the row is).")
    changes = []
    if old is None:
        item["action"] = "add"
    else:
        for k in ("label", "email", "gst_number", "gst_business_name", "upi_id", "amazon_business"):
            if k in merged and str(merged[k] or "") != str(old.get(k) or "") and not (k == "amazon_business" and
                                                                                      bool(merged[k]) == bool(old.get(k))):
                changes.append(FIELD_NAMES[k])
    if p.get("contact_email") and p["contact_email"].lower() != setup._profile_contact(contacts, store, n).lower():
        changes.append(FIELD_NAMES["contact_email"])
    if "password" in p and not _password_unchanged(creds, store, n, p["password"]):
        changes.append(FIELD_NAMES["password"])
    d["save_contact"] = FIELD_NAMES["contact_email"] in changes
    d["save_password"] = FIELD_NAMES["password"] in changes
    d["file_change"] = old is None or any(c not in (FIELD_NAMES["contact_email"], FIELD_NAMES["password"]) for c in changes)
    if old is not None:
        item["action"] = "update" if changes else "unchanged"
    item["changes"] = changes if old is not None else []  # a new profile has no "changes", only details
    parts = [merged["label"], f"sign-in {mask_login(merged['email'])}" if merged["email"] else "no sign-in ID yet"]
    if p.get("contact_email"):
        parts.append(f"email {p['contact_email']}")
    if "password" in p:
        parts.append("password given (hidden)")
    if merged.get("upi_id"):
        parts.append(f"UPI {merged['upi_id']}")
    if merged.get("gst_number"):
        parts.append(f"GSTIN {merged['gst_number']}")
    item["details"] = " · ".join(parts)
    if old is None and not merged["email"]:
        item["warnings"].append("No sign-in ID yet: add the mobile number (or email) this store signs in with.")


def _compare_card(item: Dict[str, Any], saved: Dict[str, Dict[str, Any]]) -> None:
    d = item["_data"]
    card, old = d["card"], saved.get(d["last4"])
    parts = [d["label"], mask_card(d["last4"])]
    if card.get("number"):
        parts.append(f"expires {card.get('expiry')}")
    parts.append("CVV given (hidden)" if card.get("cvv") else "no CVV")
    item["details"] = " · ".join(p for p in parts if p)
    if old is None:
        item["action"] = "add"
        return
    changes = []
    old_number = re.sub(r"\D", "", str(old.get("number") or ""))
    new_number = re.sub(r"\D", "", str(card.get("number") or ""))
    if new_number and new_number != old_number:
        changes.append("card number")
        if setup.card_cvv(old) and not card.get("cvv"):
            item["warnings"].append("The CVV saved for the old card with these last 4 digits is removed: add the CVV.")
    if new_number and card.get("expiry") != old.get("expiry"):
        changes.append("expiry")
    name = " ".join(str(card.get("name") or "").split()).upper()
    if name and name != str(old.get("name") or ""):
        changes.append("name on card")
    if str(card.get("label") or "").strip() and str(card["label"]).strip() != str(old.get("label") or ""):
        changes.append("label")
    if str(card.get("bank") or "").strip() and str(card["bank"]).strip() != str(old.get("bank") or ""):
        changes.append("bank")
    if card.get("cvv") and card["cvv"] != setup.card_cvv(old):
        changes.append("CVV")
    for key, what in (("main_card", "main card"), ("fund", "fund")):
        given = " ".join(str(card.get(key) or "").split())
        if given and given != str(old.get(key) or ""):
            changes.append(what)
    item["changes"] = changes
    item["action"] = "update" if changes else "unchanged"


def address_key(a: Dict[str, Any]) -> Tuple[str, str, str]:
    return (str(a.get("pincode") or ""), delivery_addresses.house_key(a.get("house")),
            " ".join(str(a.get("name") or "").lower().split()))


ADDRESS_FIELDS = ("label", "name", "mobile", "house", "area", "landmark", "city", "state", "pincode", "type", "floor")


def _compare_address(item: Dict[str, Any], current: List[Dict[str, Any]]) -> None:
    d = item["_data"]
    a = d["address"]
    old = next((x for x in current if address_key(x) == address_key(a)), None)
    item["details"] = " · ".join(x for x in (a.get("label") if d["label_given"] else "", a.get("name"),
                                             f"mobile {mask_phone(a.get('mobile'))}", a.get("city"), a.get("pincode")) if x)
    if old is None:
        item["action"] = "add"
        return
    fields = [f for f in ADDRESS_FIELDS if f != "label" or d["label_given"]]
    item["changes"] = [f for f in fields if str(a.get(f) or "") != str(old.get(f) or "")]
    item["action"] = "update" if item["changes"] else "unchanged"


def _compare_payment(item: Dict[str, Any], current: Dict[str, str]) -> None:
    d = item["_data"]
    bank, upi = d["netbanking_bank"] or current.get("netbanking_bank", ""), d["upi_id"] or current.get("upi_id", "")
    item["changes"] = [n for n, new, old in (("net-banking bank", bank, current.get("netbanking_bank", "")),
                                             ("UPI ID", upi, current.get("upi_id", ""))) if new != old]
    item["action"] = "update" if item["changes"] else "unchanged"
    item["details"] = " · ".join(x for x in (f"UPI {upi}" if upi else "", f"net banking {bank}" if bank else "") if x)


def _mark_duplicates(items: List[Dict[str, Any]]) -> None:
    seen: Dict[Any, str] = {}
    for it in items:
        if it["errors"] or not it["_data"]:
            continue
        d = it["_data"]
        key = {"profile": lambda: ("p", d["store"], d["account"]), "card": lambda: ("c", d["last4"]),
               "address": lambda: ("a",) + address_key(d["address"]), "payment": lambda: ("pay",),
               "person": lambda: ("person", d["person"]["name"].lower())}.get(it["kind"], lambda: None)()
        if key is None:
            continue
        if key in seen:
            it["errors"].append(f"Listed twice in this file (first at {seen[key]}); only the first one is imported.")
        else:
            seen[key] = it["ref"]


def compare(items: List[Dict[str, Any]], user: Dict[str, Any] | None) -> None:
    """Fill action / changes / details of each checked item against what this app has saved now."""
    _mark_duplicates(items)
    existing = _existing_profiles()
    contacts = setup._contact_table()
    creds = data_bundle._credentials()
    saved_cards = {}
    for c in data_bundle.full_cards():
        digits = re.sub(r"\D", "", str(c.get("number") or ""))
        last4 = digits[-4:] if digits else re.sub(r"\D", "", str(c.get("last4") or ""))[-4:]
        if last4:
            saved_cards[last4] = c
    addresses = delivery_addresses.list_for(user)
    try:
        from accounts import setup_defaults
        defaults = setup_defaults()
    except (OSError, ValueError):
        defaults = {}
    for it in items:
        if it["errors"] or not it["_data"]:
            continue
        if it["kind"] == "profile":
            _compare_profile(it, existing, contacts, creds)
        elif it["kind"] == "card":
            _compare_card(it, saved_cards)
        elif it["kind"] == "address":
            _compare_address(it, addresses)
        elif it["kind"] == "payment":
            _compare_payment(it, defaults)
        elif it["kind"] == "person":
            _compare_person(it, existing, items)
        elif it["kind"] == "orders":
            _compare_orders(it)
    for it in items:
        if it["errors"]:
            it["action"] = "error"
            it["changes"] = []


# ---------------------------------------------------------------- data file (bundle) -> items
def _compare_person(item: Dict[str, Any], existing, items) -> None:
    person = item["_data"]["person"]
    names = {p.get("name", "").lower() for p in setup.load_people()}
    coming = {(it["_data"]["store"], it["_data"]["account"]) for it in items
              if it["kind"] == "profile" and not it["errors"] and it.get("_data")}
    links = {s: n for s, n in person["links"].items() if (s, n) in existing or (s, n) in coming}
    if len(links) < len(person["links"]):
        item["warnings"].append("Some of this person's store profiles are not in this app; those links are left out.")
    item["_data"]["person"] = {**person, "links": links}
    item["action"] = "unchanged" if person["name"].lower() in names else "add"
    if item["action"] == "unchanged":
        item["warnings"].append("A person with this name is already here; it is kept as it is.")
    item["details"] = " · ".join(x for x in (f"phone {mask_phone(person.get('phone'))}" if person.get("phone") else "",
                                             person.get("email") or "", f"{len(links)} store profile(s)") if x)


def _order_key(o: Dict[str, Any]) -> Tuple[str, str]:
    return str(o.get("recorded_at") or ""), str(o.get("store") or "")


def _compare_orders(item: Dict[str, Any]) -> None:
    orders = item["_data"]["orders"]
    try:
        import db
        with db.connection() as conn:
            have = {(r[0], r[1]) for r in conn.execute("SELECT recorded_at, store FROM orders").fetchall()}
    except Exception:  # noqa: BLE001 - no database yet: every order is new
        have = set()
    new = [o for o in orders if _order_key(o) not in have]
    item["_data"]["new"] = new
    item["action"] = "add" if new else "unchanged"
    item["details"] = f"{len(orders)} order row(s) in the file: {len(new)} new, {len(orders) - len(new)} already here"
    if new:
        item["changes"] = [f"{len(new)} new order row(s)"]


def items_from_bundle(content: Dict[str, Any]) -> Tuple[List[Dict[str, Any]], List[str]]:
    """The data file's content as checked items (same rules as a spreadsheet import)."""
    items: List[Dict[str, Any]] = []
    notes: List[str] = []
    if content.get("schema") != data_bundle.CONTENT_SCHEMA:
        raise data_bundle.BundleError("This data file's content is from a different Scalefox version; update this app.")
    for i, p in enumerate(content.get("profiles") or []):
        if not isinstance(p, dict):
            continue
        store, n = platform_key(p.get("platform")), profile_number(p.get("profile"))
        provided = {k: str(p[k]).strip() for k in ("label", "login", "contact_email", "upi_id", "gstin", "business_name")
                    if str(p.get(k) or "").strip()}
        if provided.get("login") and "@" not in provided["login"]:
            provided["login"] = _clean_phone(provided["login"])
        if p.get("password"):
            provided["password"] = str(p["password"])
        if store == "amazon":
            provided["amazon_business"] = bool(p.get("amazon_business"))
        items.append(profile_item_from_values(f"Profile {i + 1}", store, n, provided, p.get("platform"), p.get("profile")))
    for i, c in enumerate(content.get("cards") or []):
        if isinstance(c, dict):
            card = {k: c.get(k) for k in ("label", "name", "expiry", "bank", "emi", "number", "last4", "main_card", "fund")
                    if c.get(k)}
            if setup.card_cvv(c):
                card["cvv"] = setup.card_cvv(c)
            items.append(card_item(f"Card {i + 1}", card))
    for i, a in enumerate(content.get("addresses") or []):
        if isinstance(a, dict):
            items.append(address_item(f"Address {i + 1}", a))
    for i, p in enumerate(content.get("people") or []):
        if not isinstance(p, dict):
            continue
        item = _new_item(f"Person {i + 1}", "person", f"Person {str(p.get('name') or '')[:40]}")
        name = " ".join(str(p.get("name") or "").split())[:setup.PERSON_NAME_MAX]
        if not name:
            item["errors"].append("A person without a name is left out.")
        links = {}
        for s, n in (p.get("links") or {}).items() if isinstance(p.get("links"), dict) else []:
            key, num = setup.store_key(s), profile_number(n)
            if key and num:
                links[key] = num
        item["_data"] = {"person": {"name": name, "phone": _clean_phone(p.get("phone")), "email": str(p.get("email") or ""),
                                    "links": links}}
        items.append(item)
    defaults = (content.get("settings") or {}).get("defaults") or {}
    if isinstance(defaults, dict) and (defaults.get("upi_id") or defaults.get("netbanking_bank")):
        items.append(payment_item("Payment defaults", defaults.get("upi_id", ""), defaults.get("netbanking_bank", "")))
    orders = [o for o in content.get("orders") or [] if isinstance(o, dict)]
    if orders:
        item = _new_item("Order history", "orders", "Order history")
        good = [o for o in orders if str(o.get("store") or "").strip() and str(o.get("recorded_at") or "").strip()]
        if len(good) < len(orders):
            item["warnings"].append(f"{len(orders) - len(good)} order row(s) without a store or time are left out.")
        item["_data"] = {"orders": good}
        items.append(item)
    return items, notes


# ---------------------------------------------------------------- preview / confirm
def _public(item: Dict[str, Any]) -> Dict[str, Any]:
    return {k: v for k, v in item.items() if not k.startswith("_")}


def _summary(items: List[Dict[str, Any]]) -> Dict[str, Any]:
    out: Dict[str, Any] = {"rows": len(items), "errors": 0, "add": 0, "update": 0, "unchanged": 0, "by_kind": {}}
    for it in items:
        out[it["action"] if it["action"] in ("add", "update", "unchanged") else "errors"] += 1
        k = out["by_kind"].setdefault(it["kind"], {"rows": 0, "errors": 0})
        k["rows"] += 1
        k["errors"] += 1 if it["action"] == "error" else 0
    out["to_save"] = out["add"] + out["update"]
    return out


def _sweep(now: float) -> None:
    for token in [t for t, p in _plans.items() if now - p["created"] > PLAN_TTL_S]:
        _plans.pop(token, None)


def _store_plan(items: List[Dict[str, Any]], user: Dict[str, Any] | None, source: str) -> str:
    token = secrets.token_urlsafe(18)
    now = time.time()
    with _plans_lock:
        _sweep(now)
        while len(_plans) >= MAX_PLANS:
            _plans.pop(min(_plans, key=lambda t: _plans[t]["created"]))
        _plans[token] = {"items": items, "created": now, "username": (user or {}).get("username", "admin"),
                         "source": source}
    return token


def _preview(items: List[Dict[str, Any]], notes: List[str], user, source: str) -> Dict[str, Any]:
    compare(items, user)
    token = _store_plan(items, user, source)
    has_profiles = any(it["kind"] == "profile" and it["action"] != "error" for it in items)
    out = {"token": token, "source": source, "expires_in_s": PLAN_TTL_S, "summary": _summary(items), "notes": notes,
           "rows": [_public(it) for it in items], "saved": False}
    if has_profiles or source == "bundle":
        out["signin_note"] = data_bundle.SIGNIN_NOTE
    if not items:
        out["notes"] = notes + ["No rows to import (rows whose type starts with # are examples and are skipped)."]
    return out


def preview_file(filename: str, data: bytes, user: Dict[str, Any] | None = None) -> Dict[str, Any]:
    """Parse + check a CSV / Excel file (in memory) -> preview. Nothing is saved."""
    rows, notes = parse_file(filename, data)
    return _preview(items_from_rows(rows), notes, user, "file")


def preview_bundle(data: bytes, passphrase: str, user: Dict[str, Any] | None = None) -> Dict[str, Any]:
    """Open a Scalefox data file with its passphrase -> preview (same checks). Nothing is saved."""
    content = data_bundle.open_sealed(data, passphrase)
    items, notes = items_from_bundle(content)
    out = _preview(items, notes, user, "bundle")
    out["exported_at"] = str(content.get("exported_at") or "")
    out["from_version"] = str(content.get("app_version") or "")
    return out


def cancel(token: Any) -> Dict[str, Any]:
    with _plans_lock:
        return {"cancelled": _plans.pop(str(token or ""), None) is not None}


def _result(it: Dict[str, Any], status: str, message: str = "") -> Dict[str, Any]:
    return {"ref": it["ref"], "kind": it["kind"], "title": it["title"], "status": status, "message": scrub(message),
            "changes": it.get("changes", [])}


def _apply_profiles(items, user, results: Dict[int, Dict[str, Any]], creds) -> None:
    by_store: Dict[str, List[Dict[str, Any]]] = {}
    for it in items:
        by_store.setdefault(it["_data"]["store"], []).append(it)
    existing = _existing_profiles()
    for store, group in by_store.items():
        if any(it["_data"].get("file_change") for it in group):
            rows = {n: _profile_input(e) for (s, n), e in existing.items() if s == store}
            for it in group:
                d = it["_data"]
                rows[d["account"]] = _profile_input(_merged_profile(store, d["account"], existing.get((store, d["account"])),
                                                                    d["provided"]))
            try:
                setup.save_profiles(store, [rows[n] for n in sorted(rows)], user)
            except (setup.SetupError, PermissionError) as exc:
                for it in group:
                    results[id(it)] = _result(it, "failed", f"Not saved: {exc}")
                continue
        for it in group:
            d, p = it["_data"], it["_data"]["provided"]
            problems = []
            if d.get("save_contact"):
                try:
                    setup.save_profile(store, d["account"], None, p["contact_email"], user)
                except (setup.SetupError, PermissionError) as exc:
                    problems.append(f"the contact email was not saved ({exc})")
            if d.get("save_password") and creds is not None:
                try:
                    creds.set_password(store, d["account"], p["password"])
                except Exception as exc:  # noqa: BLE001 - never show the exception text (it could hold the value)
                    problems.append(f"the password was not saved ({type(exc).__name__})")
            status = "saved" if it["action"] == "add" else "updated"
            results[id(it)] = _result(it, "partly saved" if problems else status, "; ".join(problems))


def _apply_cards(items, results) -> None:
    current = setup.list_cards()
    imported = {it["_data"]["last4"]: it for it in items}
    final, used = [], set()
    for c in current:
        it = imported.get(c["last4"])
        if it is not None:
            final.append(dict(it["_data"]["card"]))
            used.add(c["last4"])
        else:
            final.append({"last4": c["last4"], "label": c.get("label", ""), "name": c.get("name", ""),
                          "bank": c.get("bank", ""), "emi": bool(c.get("emi")), "network": c.get("network", "")})
    final += [dict(it["_data"]["card"]) for last4, it in imported.items() if last4 not in used]
    try:
        setup.save_cards(final)
    except setup.SetupError as exc:
        for it in items:
            results[id(it)] = _result(it, "failed", f"Cards not saved: {exc}")
        return
    for it in items:
        results[id(it)] = _result(it, "saved" if it["action"] == "add" else "updated")


def _apply_address(it, user, results) -> None:
    d = it["_data"]
    a = dict(d["address"])
    old = next((x for x in delivery_addresses.list_for(user) if address_key(x) == address_key(a)), None)
    if old is not None:
        a["id"] = old["id"]
        if not d["label_given"]:
            a["label"] = old.get("label", "")
    try:
        delivery_addresses.save(a, user)
        results[id(it)] = _result(it, "saved" if old is None else "updated")
    except delivery_addresses.AddressError as exc:
        results[id(it)] = _result(it, "failed", str(exc))


def _apply_orders(it, results) -> None:
    from order_log import append_order
    saved = failed = 0
    for o in it["_data"].get("new") or []:
        try:
            append_order(dict(o))
            saved += 1
        except Exception:  # noqa: BLE001
            failed += 1
    results[id(it)] = _result(it, "saved" if not failed else "partly saved",
                              f"{saved} order row(s) added" + (f", {failed} could not be added" if failed else ""))


def confirm(token: Any, user: Dict[str, Any] | None = None) -> Dict[str, Any]:
    """Save every checked row of a preview (rows with errors and unchanged rows are skipped); result per row."""
    with _plans_lock:
        _sweep(time.time())
        plan = _plans.pop(str(token or ""), None)
    if plan is None:
        raise ImportError_("This preview has expired or was already used: upload the file again.")
    if plan["username"] != (user or {}).get("username", "admin"):
        raise ImportError_("This preview belongs to another user: upload the file again.")
    items = plan["items"]
    results: Dict[int, Dict[str, Any]] = {}
    todo = [it for it in items if it["action"] in ("add", "update")]
    for it in items:
        if it["action"] == "error":
            results[id(it)] = _result(it, "skipped", "Not imported: " + " ".join(it["errors"]))
        elif it["action"] == "unchanged":
            results[id(it)] = _result(it, "unchanged")
    creds = data_bundle._credentials()
    with _apply_lock:
        _apply_profiles([it for it in todo if it["kind"] == "profile"], user, results, creds)
        cards = [it for it in todo if it["kind"] == "card"]
        if cards:
            _apply_cards(cards, results)
        for it in todo:
            if it["kind"] == "address":
                _apply_address(it, user, results)
            elif it["kind"] == "payment":
                bank, upi = it["_data"]["netbanking_bank"], it["_data"]["upi_id"]
                try:
                    from accounts import setup_defaults
                    cur = setup_defaults()
                    setup.save_defaults(bank or cur.get("netbanking_bank", ""), upi or cur.get("upi_id", ""))
                    results[id(it)] = _result(it, "updated")
                except setup.SetupError as exc:
                    results[id(it)] = _result(it, "failed", str(exc))
            elif it["kind"] == "person":
                try:
                    setup.save_person(dict(it["_data"]["person"]), user)
                    results[id(it)] = _result(it, "saved")
                except (setup.SetupError, PermissionError) as exc:
                    results[id(it)] = _result(it, "failed", str(exc))
            elif it["kind"] == "orders":
                _apply_orders(it, results)
    out = [results.get(id(it)) or _result(it, "skipped") for it in items]
    counts: Dict[str, int] = {}
    for r in out:
        counts[r["status"]] = counts.get(r["status"], 0) + 1
    try:
        import db
        db.audit("data_import", plan["source"], " ".join(f"{k}={v}" for k, v in sorted(counts.items())),
                 (user or {}).get("username", "dashboard"))
    except Exception:  # noqa: BLE001
        pass
    signin = any(it["kind"] == "profile" for it in todo) or plan["source"] == "bundle"
    return {"saved": True, "results": out, "counts": counts,
            **({"signin_note": data_bundle.SIGNIN_NOTE} if signin else {})}


# ---------------------------------------------------------------- templates
EXAMPLES = [
    {"type": "# example profile", "platform": "Amazon", "profile": "1", "label": "Shop A", "email": "buyer.one@example.com",
     "phone": "9876543210", "password": "", "upi_id": "test.buyer@okaxis", "amazon_business": "no"},
    {"type": "# example profile", "platform": "Croma", "profile": "1", "label": "Shop A", "phone": "9876543210"},
    {"type": "# example card", "card_label": "Office card", "card_number": "4111 1111 1111 1111", "expiry": "08/30",
     "card_name": "TEST BUYER", "cvv": "123", "bank": "Example Bank", "main_card": "1234", "fund": "Example Fund"},
    {"type": "# example address", "address_label": "Office", "name": "Test Buyer", "mobile": "9876543210",
     "house": "Flat 4B, Example Tower", "area": "Sample Road", "city": "New Delhi", "state": "Delhi", "pincode": "110001",
     "address_type": "Work"},
    {"type": "# example payment", "upi_id": "test.buyer@okaxis", "netbanking_bank": "HDFC Bank"},
]
README = [
    "Scalefox import file (version 1). One sheet per kind: Profiles, Cards, Addresses, Payment defaults.",
    "Fill a row per item; leave a cell empty to keep what is already saved. Nothing is saved until you press Confirm.",
    "Profiles: platform (Amazon, Flipkart, JioMart, Croma, Reliance Digital, Samsung, vivo, OPPO, Mi, Apple), profile "
    "number 1-40, label, email and / or phone, password (optional, saved encrypted), upi_id, gstin, business_name, "
    "amazon_business (yes / no).",
    "Sign-in ID: the phone when given, else the email; an email next to a phone is saved as the profile's contact email.",
    "Cards: card_number (or only card_last4 for a card saved on the store), expiry MM/YY, card_name as printed, cvv "
    "(optional, saved encrypted), card_label, bank, main_card and fund (optional labels for the client-format order "
    "sheet: MAIN CARDS and Fund). Cards are shared by every profile.",
    "Addresses: name, mobile, house, area, city, state, pincode (6 digits), optional address_label, landmark, floor, "
    "address_type (Home / Work).",
    "Payment defaults: upi_id and / or netbanking_bank prefilled in every order window.",
    "Never put OTPs or PINs in this file: those columns are skipped.",
    "Keep card_number, cvv, phone, mobile, pincode and expiry formatted as Text (they are, in this template).",
    "Store sign-ins cannot be imported: after the import, sign in to each store profile on this computer.",
    "The Examples sheet is ignored by the import.",
]


def template_csv() -> bytes:
    out = io.StringIO()
    w = csv.DictWriter(out, fieldnames=CSV_COLUMNS, extrasaction="ignore", lineterminator="\r\n")
    w.writeheader()
    for ex in EXAMPLES:
        w.writerow(ex)
    return out.getvalue().encode("utf-8-sig")


def template_xlsx() -> bytes:
    import openpyxl
    from openpyxl.styles import Font
    from openpyxl.worksheet.datavalidation import DataValidation
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Read me"
    for line in README:
        ws.append([line])
    ws.column_dimensions["A"].width = 140
    for kind in KINDS:
        sheet = wb.create_sheet(SHEET_TITLES[kind])
        sheet.append(COLUMNS[kind])
        for i, col in enumerate(COLUMNS[kind], start=1):
            sheet.cell(row=1, column=i).font = Font(bold=True)
            letter = sheet.cell(row=1, column=i).column_letter
            sheet.column_dimensions[letter].width = max(14, len(col) + 4)
            sheet.column_dimensions[letter].number_format = "@"
            for r in range(2, 301):
                sheet.cell(row=r, column=i).number_format = "@"
        if kind == "profile":
            dv = DataValidation(type="list", formula1='"' + ",".join(setup.STORE_NAMES[s] for s in setup.STORES) + '"',
                                allow_blank=True)
            sheet.add_data_validation(dv)
            dv.add("A2:A300")
            yn = DataValidation(type="list", formula1='"yes,no"', allow_blank=True)
            sheet.add_data_validation(yn)
            yn.add("J2:J300")
        if kind == "address":
            ht = DataValidation(type="list", formula1='"Home,Work"', allow_blank=True)
            sheet.add_data_validation(ht)
            ht.add("J2:J300")
    ex = wb.create_sheet("Examples")
    ex.append(CSV_COLUMNS)
    for row in EXAMPLES:
        ex.append([row.get(c, "") for c in CSV_COLUMNS])
    for cells in ex.iter_rows(min_row=1, max_row=len(EXAMPLES) + 1):
        for c in cells:
            c.number_format = "@"
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()
