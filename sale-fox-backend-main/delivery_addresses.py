"""Delivery address book (16 Dec 2026, owner after the demo): the person chooses where each order goes.

The bot uses the chosen address at checkout on every store: it selects the store account's saved address that matches
(PIN + house line), or adds it through the store's own "Add new address" form when the account does not have it, and
checks it again on the final page. Stored locally in <data root>/accounts/delivery_addresses.json (never sent anywhere else).
"""
from __future__ import annotations

import json
import os
import re
import secrets
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import oscompat

BACKEND = Path(__file__).resolve().parent
_lock = threading.Lock()

STATES = [
    "Andaman and Nicobar Islands", "Andhra Pradesh", "Arunachal Pradesh", "Assam", "Bihar", "Chandigarh", "Chhattisgarh",
    "Dadra and Nagar Haveli and Daman and Diu", "Delhi", "Goa", "Gujarat", "Haryana", "Himachal Pradesh",
    "Jammu and Kashmir", "Jharkhand", "Karnataka", "Kerala", "Ladakh", "Lakshadweep", "Madhya Pradesh", "Maharashtra",
    "Manipur", "Meghalaya", "Mizoram", "Nagaland", "Odisha", "Puducherry", "Punjab", "Rajasthan", "Sikkim",
    "Tamil Nadu", "Telangana", "Tripura", "Uttar Pradesh", "Uttarakhand", "West Bengal",
]
TYPES = ("Home", "Work")
LIMITS = {"label": 40, "name": 60, "house": 120, "area": 120, "landmark": 80, "city": 40}


class AddressError(ValueError):
    pass


def path() -> Path:
    import app_paths
    return app_paths.env_path("SALEFOX_ADDRESSES", "accounts", "delivery_addresses.json")


def _clean(text: Any, limit: int) -> str:
    return " ".join(str(text or "").split())[:limit]


def validate(data: Dict[str, Any]) -> Tuple[Dict[str, Any], List[str]]:
    """The address exactly as it will be typed into a store, or the list of problems."""
    errors: List[str] = []
    a = {k: _clean(data.get(k), n) for k, n in LIMITS.items()}
    mobile = re.sub(r"\D", "", str(data.get("mobile") or ""))
    if len(mobile) == 12 and mobile.startswith("91"):
        mobile = mobile[2:]
    pincode = re.sub(r"\D", "", str(data.get("pincode") or ""))
    state = next((s for s in STATES if s.lower() == _clean(data.get("state"), 60).lower()), "")
    kind = next((t for t in TYPES if t.lower() == str(data.get("type") or "Home").strip().lower()), "")
    if len(a["name"]) < 3:
        errors.append("Enter the receiver's full name.")
    if not re.fullmatch(r"[6-9]\d{9}", mobile):
        errors.append("Enter a 10-digit mobile number (starting 6-9).")
    if len(a["house"]) < 3:
        errors.append("Enter the flat / house no. / building.")
    if len(a["area"]) < 3:
        errors.append("Enter the area / street / sector.")
    if len(a["city"]) < 2:
        errors.append("Enter the city.")
    if not state:
        errors.append("Choose the state.")
    if not re.fullmatch(r"[1-9]\d{5}", pincode):
        errors.append("Enter a 6-digit PIN code.")
    if not kind:
        errors.append("Type must be Home or Work.")
    a.update(mobile=mobile, pincode=pincode, state=state, type=kind or "Home")
    if not a["label"]:
        # QA 16 Dec: never cut a word ("Testapuri" became "Testapur"); keep whole words up to 30 characters
        words, area = a["area"].replace(",", " ,").split(), ""
        for w in words:
            if len((area + " " + w).strip()) > 30:
                break
            area = (area + " " + w).strip()
        area = area.replace(" ,", ",").rstrip(",")
        a["label"] = f"{a['name'].split(' ')[0] if a['name'] else 'Address'} - {area} {pincode}".strip()
    return a, errors


def list_all() -> List[Dict[str, Any]]:
    try:
        data = json.loads(path().read_text(encoding="utf-8"))
        return data if isinstance(data, list) else []
    except (OSError, json.JSONDecodeError):
        return []


def _write(rows: List[Dict[str, Any]]) -> None:
    p = path()
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(rows, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    oscompat.replace_file(tmp, p)
    oscompat.restrict_to_current_user(p)


# 27 Dec 2026 (public app): no built-in delivery locality. When nothing more specific is known, the PIN comes from the
# user's own data (AUTOMATION_DEFAULT_PINCODE, else the first saved address). Only a price READ (a store search before any
# address exists) falls back to a public PIN, so the stores answer at all; it is never used for a delivery.
PRICE_CHECK_FALLBACK_PIN = "110001"  # New Delhi GPO, public


def _pin(value: Any) -> str:
    pin = re.sub(r"\D", "", str(value or ""))
    return pin if re.fullmatch(r"[1-9]\d{5}", pin) else ""


def default_pincode() -> str:
    """AUTOMATION_DEFAULT_PINCODE, else the PIN of the first saved delivery address; '' when the user has neither."""
    env = _pin(os.environ.get("AUTOMATION_DEFAULT_PINCODE"))
    if env:
        return env
    return next((p for p in (_pin(a.get("pincode")) for a in list_all()) if p), "")


def search_pincode(requested: Any = None) -> str:
    """PIN for reading store prices / stock: the one asked for, else default_pincode(), else the public fallback."""
    return _pin(requested) or default_pincode() or PRICE_CHECK_FALLBACK_PIN


def get(address_id: Any) -> Optional[Dict[str, Any]]:
    return next((a for a in list_all() if a.get("id") == str(address_id or "")), None)


# 19 Dec 2026 (multi-user step 1, docs/MULTI_USER_DESIGN.md): every address has an owner (username; missing = admin).
# The admin sees and uses all; a client only their own. "Not yours" answers like "not found".
def owner_of(a: Dict[str, Any]) -> str:
    return str(a.get("owner") or "admin").lower()


def visible(a: Optional[Dict[str, Any]], user: Optional[Dict[str, Any]]) -> bool:
    if a is None:
        return False
    if not user or user.get("role") == "admin":
        return True
    return owner_of(a) == str(user.get("username") or "").lower()


def list_for(user: Optional[Dict[str, Any]]) -> List[Dict[str, Any]]:
    return [a for a in list_all() if visible(a, user)]


def get_for(address_id: Any, user: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    a = get(address_id)
    return a if visible(a, user) else None


def save(data: Dict[str, Any], user: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Create (no id) or update (existing id) one address; returns it. With a user: a client creates addresses owned by
    them and can only update their own; the admin keeps each address's owner."""
    clean, errors = validate(data)
    if errors:
        raise AddressError(" ".join(errors))
    with _lock:
        rows = list_all()
        wanted = str(data.get("id") or "")
        if wanted:
            for i, row in enumerate(rows):
                if row.get("id") == wanted:
                    if not visible(row, user):
                        break  # not this user's address: same answer as a missing one
                    rows[i] = {**clean, "id": wanted, "created_at": row.get("created_at", ""),
                               "updated_at": time.strftime("%Y-%m-%d %H:%M:%S"), "owner": owner_of(row)}
                    _write(rows)
                    return rows[i]
            raise AddressError("That address no longer exists.")
        mine = "admin" if not user or user.get("role") == "admin" else str(user.get("username") or "admin").lower()
        row = {**clean, "id": "A-" + secrets.token_hex(4), "created_at": time.strftime("%Y-%m-%d %H:%M:%S"),
               "owner": mine}
        rows.append(row)
        _write(rows)
        return row


def delete(address_id: Any, user: Optional[Dict[str, Any]] = None) -> bool:
    with _lock:
        rows = list_all()
        keep = [a for a in rows if not (a.get("id") == str(address_id or "") and visible(a, user))]
        if len(keep) == len(rows):
            return False
        _write(keep)
        return True


def one_line(a: Dict[str, Any]) -> str:
    parts = [a.get("name"), a.get("house"), a.get("area"), a.get("landmark"), a.get("city"), a.get("state"), a.get("pincode")]
    return ", ".join(p for p in parts if p)


def house_key(text: Any) -> str:
    """Comparable form of a house / street line: lowercase letters and digits only ("Flat 4B, Park Street" -> "flat4bparkstreet")."""
    return re.sub(r"[^a-z0-9]", "", str(text or "").lower())


def matches(a: Dict[str, Any], store_text: str) -> bool:
    """True when a store's address text is this address: same PIN and the house line (letters+digits) inside it."""
    text = str(store_text or "")
    if a.get("pincode") not in re.findall(r"\b\d{6}\b", text):
        return False
    key = house_key(text)
    # 16 Dec 2026 (live, Flipkart profile 9): the same address was written "Second floor Samplepur road testapuri
    # AB-12C" on the store; comparing the start of the line missed it. Same PIN + the house NUMBER (a word with a
    # digit, e.g. "AB-12C" -> "ab12c") anywhere in the store's text = same address.
    numbers = [house_key(t) for t in re.findall(r"[A-Za-z0-9/-]*\d[A-Za-z0-9/-]*", str(a.get("house") or ""))]
    numbers = [t for t in numbers if len(t) >= 2]
    if numbers:
        return any(t in key for t in numbers)
    house = house_key(a.get("house"))[:12]
    return bool(house) and house in key
