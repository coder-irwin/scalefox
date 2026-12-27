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
LIMITS = {"label": 40, "name": 60, "house": 120, "area": 120, "landmark": 80, "city": 40, "floor": 20}
# 28 Dec 2026 (H9 F10): optional floor. Samsung's address form requires one (dropdown 'Ground Floor' ... '100th Floor')
# and has no neutral choice, so the app never guesses it: the floor comes from this field or from the house line
# ('2nd Floor, ...'). Accepted: the forms Samsung's adapter reads (brand_checkout/samsung.FLOOR_FIELD_RX), 0-100.
_FLOOR_WORD = r"ground|first|second|third|fourth|fifth|sixth|seventh|eighth|ninth|tenth"
FLOOR_RX = re.compile(r"^\s*(?:(?:floor|flr)\.?\s*(?:no\.?\s*)?)?(?P<n>\d{1,3}|" + _FLOOR_WORD +
                      r")(?:st|nd|rd|th)?\s*(?:floor|flr)?\.?\s*$", re.I)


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
    floor = FLOOR_RX.match(a["floor"]) if a["floor"] else None
    if a["floor"] and (not floor or (floor.group("n").isdigit() and int(floor.group("n")) > 100)):
        errors.append("Write the floor as a number from 0 to 100 (e.g. 2 or 2nd) or Ground, or leave it empty.")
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


# 27 Dec 2026 (edge-case review R1-3 / R2-1 / R5-F1, P0): the house number used to be searched as a SUBSTRING of the
# whole store text with every separator removed, so house "12" was "found" in PIN 122001, "Flat 40" in PIN 400001 and
# "Flat 12" in the phone 90000120.., and another flat with the same PIN passed both the store pickers and the final-page
# guard. Now: PINs, phone numbers, prices and e-mails are removed from the store text first, and each house number
# must equal a WHOLE store token (separators inside a token ignored: AB-12C == AB 12C == AB12C; 12 != 122001,
# 12 != B-125, 12 != B-12, Flat 40 != Flat 4), in the same order as on the chosen house line.
_PIN_TEXT_RE = re.compile(r"(?<!\d)[1-9]\d{5}(?!\d)")
_NOISE_RE = re.compile(
    r"(?:₹|\brs\.?|\binr)\s*[\d,]+(?:\.\d+)?"                       # prices: ₹1,12,999 / Rs. 499 / INR 10
    r"|[\w.+-]+@[\w-]+(?:\.[\w-]+)+"                                     # e-mail addresses
    r"|(?<![\w])(?:\+?91[\s-]?)?[6-9]\d{4}[\s-]?\d{5}(?!\d)"            # mobiles: 9000012000, +91 90000 12000
    r"|(?<![\w])(?:\+?91[\s-]?)?[6-9]\d[\dxX*•]{6,8}\d{0,2}(?![\w])",  # masked mobiles: 98xxxxxx11
    re.I)
_WORD_RE = re.compile(r"[a-z0-9]+(?:[-/][a-z0-9]+)*")   # one store word; '-' and '/' join a compound (B-12, 4/12)
_FLOOR_NUM_RE = re.compile(r"^(?:\d{1,3}(?:st|nd|rd|th)|ground|first|second|third|fourth|fifth|sixth|seventh|eighth|"
                           r"ninth|tenth)$")


def address_text_without_noise(store_text: Any) -> str:
    """The store's address text with PINs, phone numbers, prices and e-mails blanked out (lowercase)."""
    return _PIN_TEXT_RE.sub(" ", _NOISE_RE.sub(" ", str(store_text or "")).lower())


def _store_keys(text: str) -> List[Tuple[str, int]]:
    """(key, index) for every store word and every 2-3 word run that meets at a letter/digit change ('AB 12C' ->
    'ab12c'), so a house number written with spaces is one token, but '1 2' never becomes '12'."""
    words = [re.sub(r"[^a-z0-9]", "", w) for w in _WORD_RE.findall(text)]
    out = []
    for i, w in enumerate(words):
        out.append((w, i))
        key = w
        for j in range(i + 1, min(i + 3, len(words))):
            prev, nxt = words[j - 1], words[j]
            if not prev or not nxt or prev[-1].isdigit() == nxt[0].isdigit():
                break
            key += nxt
            out.append((key, j))
    return out


def house_number_choices(house: Any) -> List[List[str]]:
    """The house line's numbers in order, each as its accepted keys: every word that holds a digit ('Flat 4B, Tower 3'
    -> [['4b'], ['3']]); a short letter prefix written apart joins it too ('AB 12C' -> [['12c', 'ab12c']]). Floor words
    are left out ('2nd Floor', 'Floor 3': stores rewrite the floor)."""
    text = str(house or "").lower()
    found = [(m.group(0), m.start(), m.end()) for m in _WORD_RE.finditer(text)]
    out = []
    for i, (w, start, end) in enumerate(found):
        key = re.sub(r"[^a-z0-9]", "", w)
        if not re.search(r"\d", key):
            continue
        prev = found[i - 1] if i else None
        nxt = found[i + 1] if i + 1 < len(found) else None
        glued_prev = prev is not None and not re.search(r"[,;]", text[prev[2]:start])
        glued_next = nxt is not None and not re.search(r"[,;]", text[end:nxt[1]])
        if _FLOOR_NUM_RE.match(key) and glued_next and nxt[0] in ("floor", "flr"):
            continue                                       # '2nd Floor'
        if key.isdigit() and len(key) <= 3 and glued_prev and prev[0] in ("floor", "flr"):
            continue                                       # 'Floor 3'
        keys = [key]
        if glued_prev and re.fullmatch(r"[a-z]{1,3}", prev[0]) and prev[0] not in ("no", "flat", "h") \
                and key[0].isdigit():
            keys.append(prev[0] + key)
        out.append(keys)
    return out


def house_numbers(house: Any) -> List[str]:
    """The house line's numbers as comparable keys, in order ('Flat 4B, Tower 3' -> ['4b', '3'])."""
    return [c[0] for c in house_number_choices(house)]


def house_numbers_in(numbers: List[Any], store_text: Any) -> bool:
    """Every house number (a key, or a list of accepted keys) is a whole token of the noise-free store text, in the
    same order as on the house line. An empty list is False."""
    if not numbers:
        return False
    keys = _store_keys(address_text_without_noise(store_text))
    at = -1
    for n in numbers:
        choices = [n] if isinstance(n, str) else list(n)
        hit = min((i for k, i in keys if k in choices and i > at), default=None)
        if hit is None:
            return False
        at = hit
    return True


def same_house(a: Dict[str, Any], store_text: str) -> bool:
    """PIN-less half of matches() (Flipkart's product-page chooser shows no PIN): the chosen house line is the store's.
    House numbers as whole tokens in order; a house line without a digit: its letters at the start of a store word."""
    numbers = house_number_choices(a.get("house"))
    if numbers:
        return house_numbers_in(numbers, store_text)
    house = house_key(a.get("house"))[:12]
    if len(house) < 3:
        return False
    # letters only ('Rose Villa'): the same letters, separators ignored, starting at a store word
    pattern = r"(?<![a-z0-9])" + r"[^a-z0-9]*".join(re.escape(c) for c in house)
    return bool(re.search(pattern, address_text_without_noise(store_text)))


def matches(a: Dict[str, Any], store_text: str) -> bool:
    """True when a store's address text is this address: the same PIN and the same house line (see same_house)."""
    text = str(store_text or "")
    if a.get("pincode") not in re.findall(r"\b\d{6}\b", text):
        return False
    # 16 Dec 2026 (live, Flipkart profile 9): the same address was written "Second floor Samplepur road testapuri
    # AB-12C" on the store; comparing the start of the line missed it. Same PIN + the house NUMBER(S) as whole tokens.
    return same_house(a, text)


# ---------------------------------------------------------------------------
# 27 Dec 2026 (owner, Phase B): "each profile's own saved address" is an explicit choice (per order or per profile).
# The order then goes to the address the store account already has; the final page must show one of that account's own
# saved addresses (PINs read on Account Setup), never somewhere else.
# ---------------------------------------------------------------------------

OWN = "own"  # address_id / address_mode value for "this profile's own saved address on the store"
OWN_LABEL = "Profile's own saved address"


def is_own(value: Any) -> bool:
    return str(value or "").strip().lower() == OWN


def choice_label(address: Optional[Dict[str, Any]], own: bool = False) -> str:
    """Short text for bulk rows / logs: 'Home (110001)' or "Profile's own saved address"; '' when nothing was chosen."""
    if isinstance(address, dict) and address.get("pincode"):
        label = str(address.get("label") or "Address")
        return label if str(address["pincode"]) in label else f"{label} ({address['pincode']})"
    return OWN_LABEL if own else ""


def own_address_mismatch(blocks: List[str], pins: List[str]) -> Optional[str]:
    """Stop text when the final page's delivering-to block(s) show a PIN that is none of this profile's own saved
    addresses on the store; None when one matches, the page shows no readable block, or the PINs are unknown."""
    known = [p for p in (re.sub(r"\D", "", str(x or "")) for x in pins or []) if len(p) == 6]
    if not known or not blocks:
        return None
    seen = [b for b in blocks if re.findall(r"\b[1-9]\d{5}\b", b)]
    if not seen or any(set(re.findall(r"\b[1-9]\d{5}\b", b)) & set(known) for b in seen):
        return None
    return (f"The final page delivers to '{seen[0][:120]}', which is not one of this profile's own saved addresses on the "
            f"store (PIN {', '.join(known[:4])}); nothing was paid.")
