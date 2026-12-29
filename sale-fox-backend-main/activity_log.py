"""Activity log for the shareable app (27 Dec 2026, public app step 9).

One JSON object per line in <data root>/logs/activity/YYYY-MM-DD.jsonl (SALEFOX_ACTIVITY_DIR overrides the folder).
Events ("event" field):
  line       every engine log line: store, profile, level, run (run id), msg
  run_start  store, profile, method, quantity, rehearsal, batch, run
  run_end    store, profile, method, quantity, result, title, order_id, duration_s, run
  app_start / app_stop   version, os, python, pid
  setup      action (signin_started, signin_detected, profile_added, profile_removed, address_saved, cards_saved, ...)
             with names only (store, profile number, label, last 4 of a card, PIN code)
  error      where, message, traceback

Every record goes through `redact_obj` (the single redaction function `redact` for every string) BEFORE it is written:
no passwords, OTPs, full card numbers (Luhn 12-19 digits -> ****1234), CVV, UPI / ATM PIN, API tokens, cookies or
Authorization headers, and any saved store sign-in password written anywhere in the line (credentials.py, 28 Dec
2026); phones become 98******11, emails ab***@domain, street lines "[street hidden]" (the 6-digit PIN
code is kept: it is needed to diagnose delivery problems), GSTINs 07********1Z5. Amounts (₹ / Rs / INR) and store
order IDs (also a number labelled as an order number / order id / orderNo, even when it passes Luhn) are never masked.

Retention: files older than 30 days are deleted, then the oldest files until the folder is under 200 MB (on app start
and once a day). A single day stops growing at 50 MB.

Nothing here may block or crash the app: every public function swallows its own errors, and after a failed write
(e.g. a read-only folder) writes are skipped for a minute instead of retrying on every line.
Standard library only (+ app_paths; card_vault / credentials / secret_store, also standard library only, to mask the
saved CVVs and saved store passwords: 28 Dec 2026).
"""
from __future__ import annotations

import json
import os
import platform
import re
import sys
import threading
import time
import traceback
import uuid
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional

import app_paths

RETENTION_DAYS = 30
MAX_TOTAL_BYTES = 200 * 1024 * 1024
MAX_DAY_BYTES = 50 * 1024 * 1024
MAX_FIELD_CHARS = 4000          # one message / traceback is cut to this many characters
FAIL_BACKOFF_S = 60.0            # after a failed write, skip writes this long

_lock = threading.Lock()
_state: Dict[str, Any] = {"disabled_until": 0.0, "dropped": 0, "maint_started": False, "signin": None}

# ===================================================================================================== redaction
REDACTED = "[redacted]"

# Store order-ID shapes (same as automation/order_log.ORDER_ID_RE) and the "Order ID: X" label: never masked.
_ORDER_ID_RE = re.compile(r"\b(?:OD\d{16,20}|\d{3}-\d{7}-\d{7}|SOA\d{9,15}|EC\d{10,14}|JM[0-9A-F]{14,24}|\d{15,20}[A-Z])\b")
_LABELLED_ID_RE = re.compile(r"(?i)(\border\s*(?:id|no\.?|number|#)\s*[:#]?\s*)([A-Z0-9][A-Z0-9-]{7,24})")
_MONEY_RE = re.compile(r"(?i)(?:₹|\brs\.?|\binr)\s?\d[\d,]*(?:\.\d+)?")

_HEADER_RE = re.compile(
    r"(?i)\b(authorization|proxy-authorization|set-cookie|cookie|x-[\w-]*?(?:token|api-?key|auth)[\w-]*)"
    r"(\s*[\"']?\s*[:=]\s*)")
_SCHEME_TOKEN_RE = re.compile(r"\b(Bearer|Basic|Token|Digest)\s+[A-Za-z0-9._~+/=-]{8,}")
_JWT_RE = re.compile(r"\beyJ[A-Za-z0-9_-]{5,}\.[A-Za-z0-9_-]{5,}\.[A-Za-z0-9_-]{5,}")
_PREFIX_TOKEN_RE = re.compile(r"\b(?:gh[pousr]_|github_pat_|sk-|sk_live_|sk_test_|pk_live_|rk_live_|xox[abprs]-|AIza)"
                              r"[A-Za-z0-9_\-]{10,}|\bAKIA[0-9A-Z]{16}\b")
_LONG_SECRET_RE = re.compile(r"(?<![\w/.-])[A-Za-z0-9_+/=]{32,}(?![\w/.-])")
_QUERY_SECRET_RE = re.compile(
    r"(?i)([?&;](?:code|state|token|access_token|refresh_token|id_token|auth|authtoken|sig|signature|key|apikey|"
    r"api_key|session|sessionid|sid|password|pwd|otp|secret|client_secret)=)[^&#\s\"']+")
# key: value / key=value / "key": "value"
_KV_RE = re.compile(r"(?<![\w-])([\"']?)([A-Za-z][\w-]{0,40}?)\1(\s*[:=]\s*)")
_PROSE_PASSWORD_RE = re.compile(r"(?i)\b(password|passcode|passwd|pwd)(\s+(?:is|was|set to)\s+)(\S+)")
# 27 Dec 2026 (owner, Phase B: the CVV is now saved with the card): also csc / card_code / security_code / card_cvv and
# an escaped JSON gap (\"cvv\": \"123\"); a letter may not touch the word ("card_cvv" counts, "cvvx" does not).
_CVV_RE = re.compile(r"(?i)(?<![a-z])(cvv2?|cvc2?|csc|card[ _-]?code|card verification (?:value|code)|security[ _-]?code)"
                     r"(?![a-z])([^\d\n]{0,16}?)(?<!\d)(\d{3,4})(?!\d)")
# a saved CVV written on its own (no CVV word next to it) in a line about a card / payment: masked when it equals a CVV
# saved in the cards file (saved_cvvs); see _mask_saved_cvvs
_CARD_CONTEXT_RE = re.compile(r"(?i)card|cvv|cvc|csc|security|expir|payment|\bpay\b|\*{4}\d{4}")
_BARE_CVV_RE = re.compile(r"(?<![\d*•/.,:-])(\d{3,4})(?!\d|[/.,:-]\d)")
_UPI_PIN_RE = re.compile(r"(?i)\b(upi\s*pin|m-?pin|atm\s*pin|card\s*pin|transaction\s*pin|txn\s*pin|debit\s*card\s*pin)\b"
                         r"([^\d\n]{0,15}?)(?<!\d)(\d{4,6})(?!\d)")
_OTP_KW = (r"otp|one[\s-]?time[\s-]?(?:password|passcode|code|pin)|verification\s+code|security\s+code|"
           r"auth(?:entication)?\s+code|login\s+code|passcode|code|pin")
# 29 Dec 2026 (delivery OTP from store pages): the code may sit on the NEXT line ("Delivery OTP\n135790"): the gap
# may hold one line break (never two)
_OTP_FWD_RE = re.compile(r"(?i)\b(" + _OTP_KW + r")\b([^\d\n]{0,25}?(?:\n[^\d\n]{0,10}?)?)(?<![\d₹*•])(\d{4,8})(?!\d|[,.]\d)")
_OTP_REV_RE = re.compile(r"(?i)(?<![\d₹])(?<!\d[,.])(\d{4,8})(\s+(?:is|as)\s+(?:your|the)\s+(?:[a-z]+\s+){0,3}?(?:" + _OTP_KW + r"))\b")
_NOT_OTP_BEFORE = re.compile(r"(?i)\b(pin|postal|zip|status|error|http|response|exit|return|area|country|product|item|"
                             r"hsn|sac|ifsc|swift|coupon|promo|offer|sku|model|order|bank|qr)\s*$")
_CARD_RE = re.compile(r"(?<![\w*])(?:\d{12,19}|\d{4}([ -])\d{4}\1\d{4}\1\d{1,7}|\d{4}([ -])\d{6}\2\d{4,5})(?![\w*])")
# 28 Dec 2026 (H9 F11): also "orderNo" / "order_id" / "orderId" and a JSON or query value ('"order_id": "', 'order=')
_ID_BEFORE = re.compile(r"(?i)\b(order|invoice|awb|tracking|shipment|consignment|imei|serial|utr|txn|transaction|"
                        r"ref(?:erence)?|batch|request)[\s_-]*(?:id|no\.?|num(?:ber)?|#)?[\"']?\s*[:#=-]?\s*[\"']?\s*$")
# 28 Dec 2026 (H9 F11): a GSTIN (15 chars: 2-digit state code, PAN, entity, Z, check) -> state code + last 3 kept
_GSTIN_RE = re.compile(r"(?i)(?<![A-Z0-9])(\d{2})[A-Z]{5}\d{4}[A-Z][1-9A-Z]Z([0-9A-Z])(?![A-Z0-9])")
_EMAIL_RE = re.compile(r"(?<![\w.+-])([A-Za-z0-9._%+-]+)@([A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,})")
_PHONE_RE = re.compile(r"(?<![\w*])((?:\+91|91|0)[\s-]?)?([6-9]\d{4})([\s-]?)(\d{5})(?![\w*])")
_PIN_CODE_RE = re.compile(r"(?<!\d)[1-9]\d{5}(?!\d)")
_ADDRESS_LEAD_RE = re.compile(
    r"(?i)((?:address|deliver(?:s|ing|y)?\s+to|ship(?:s|ping)?\s+to)[^:\n'\"]{0,50}?:\s*)(['\"]?)([^'\"\n]{8,240})")
_STREET_WORDS = re.compile(r"(?i)\b(flat|house|h\.?\s?no|plot|floor|road|rd|street|st|lane|nagar|sector|block|apartments?|"
                           r"apts?|tower|colony|marg|layout|cross|society|villa|bldg|building|near|opp)\b")
_STREET_INLINE_RE = re.compile(r"(?<![\w])((?:[^\n,'\":;]{1,60},\s*){1,8}[^\n,'\":;]{0,60}?)(?<!\d)([1-9]\d{5})(?!\d)")

_ORDER_ID_KEYS = {"orderid", "orderno", "ordernumber", "ordernum", "order", "storeorderid", "orderids"}
_ORDER_ID_VALUE_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9-]{5,29}")
_SECRET_WORDS = {"password", "passwd", "pwd", "passcode", "secret", "token", "cookie", "cookies", "cvv", "cvv2", "cvc",
                 "cvc2", "csc",
                 "otp", "mpin", "csrf", "xsrf", "signature", "apikey", "authorization", "credential", "credentials",
                 "jwt", "bearer", "privatekey"}
_SECRET_KEYS = {"pass", "auth", "sid", "session", "sessionid", "session_id", "sig", "api_key", "access_key", "private_key",
                "smtp_pass", "card_number", "cardnumber", "card_no", "cardno", "pan_number", "app_password",
                "smtp_app_password", "client_secret", "key"}
_ADDRESS_KEYS = {"address", "address1", "address2", "address_line", "address_line1", "address_line2", "addressline1",
                 "addressline2", "line1", "line2", "line3", "street", "street1", "street2", "house", "house_no", "flat",
                 "building", "landmark", "locality", "area", "delivery_address", "full_address", "address_text"}


def _key_words(key: str) -> List[str]:
    spaced = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", str(key))
    return [w for w in re.split(r"[\s_\-.]+", spaced.lower()) if w]


def is_secret_key(key: str) -> bool:
    """True when a field / setting called `key` holds a secret (its value is never written)."""
    low = str(key).strip().lower()
    if low in _SECRET_KEYS:
        return True
    words = _key_words(key)
    if any(w in _SECRET_WORDS for w in words):
        return True
    if "".join(words) in {"apikey", "accesskey", "privatekey", "sessionid", "cardnumber", "upipin", "atmpin", "cardpin",
                          "securitycode", "cardcode", "cardverificationvalue", "cardverificationcode"}:
        return True
    for i, w in enumerate(words):  # pin / upi_pin / cardPin are secrets; pin_code / pincode (postal) are not
        if w == "pin" and (i + 1 >= len(words) or words[i + 1] not in ("code", "codes")):
            return True
    return False


def _postal_pin(key: str, value: Any) -> bool:
    """A bare 'pin' field holding a 6-digit Indian PIN code is the delivery PIN (kept); 4-digit pins are secrets."""
    return _key_words(key) == ["pin"] and bool(re.fullmatch(r"[1-9]\d{5}", str(value).strip("\"' ")))


def _is_address_key(key: str) -> bool:
    return "_".join(_key_words(key)) in _ADDRESS_KEYS


def _luhn(digits: str) -> bool:
    total, alt = 0, False
    for ch in reversed(digits):
        d = ord(ch) - 48
        if alt:
            d *= 2
            if d > 9:
                d -= 9
        total += d
        alt = not alt
    return total % 10 == 0


def _mask_gstin(m: "re.Match") -> str:
    g = m.group(0)
    return g[:2] + "********" + g[-3:]


def _is_order_id_key(key: str) -> bool:
    return "".join(_key_words(key)) in _ORDER_ID_KEYS


def _mask_email(m: "re.Match") -> str:
    local, domain = m.group(1), m.group(2)
    keep = local[:2] if len(local) > 2 else local[:1]
    return f"{keep}***@{domain}"


def mask_phone(digits: str) -> str:
    d = re.sub(r"\D", "", digits)
    return f"{d[:2]}{'*' * (len(d) - 4)}{d[-2:]}" if len(d) >= 6 else "*" * len(d)


def _street(value: str) -> str:
    pins = _PIN_CODE_RE.findall(value)
    return "[street hidden]" + (f" {pins[-1]}" if pins else "")


def _value_end(text: str, start: int) -> int:
    """End of a key's value starting at `start`: a quoted string to its closing quote, else up to a separator."""
    if start < len(text) and text[start] in "\"'":
        q = text[start]
        i = start + 1
        while i < len(text):
            if text[i] == "\\":
                i += 2
                continue
            if text[i] == q:
                return i + 1
            i += 1
        return len(text)
    m = re.compile(r"[\s,;&}\])]").search(text, start)
    return m.start() if m else len(text)


def _redact_kv(text: str) -> str:
    out, pos = [], 0
    for m in _KV_RE.finditer(text):
        if m.start() < pos or not is_secret_key(m.group(2)):
            continue
        vstart = m.end()
        if text.startswith(REDACTED, vstart) or text.startswith(REDACTED, vstart + 1):
            continue
        vend = _value_end(text, vstart)
        value = text[vstart:vend]
        if not value or value.strip("\"'") in (REDACTED, "") or _postal_pin(m.group(2), value):
            continue
        quote = value[0] if value[0] in "\"'" else ""
        out.append(text[pos:vstart])
        out.append(f"{quote}{REDACTED}{quote}")
        pos = vend
    out.append(text[pos:])
    return "".join(out)


def _redact_headers(text: str) -> str:
    out, pos = [], 0
    for m in _HEADER_RE.finditer(text):
        if m.start() < pos:
            continue
        vstart = m.end()
        if text.startswith(REDACTED, vstart) or text.startswith(REDACTED, vstart + 1):
            continue
        if vstart < len(text) and text[vstart] in "\"'":
            vend = _value_end(text, vstart)
            replacement = f"{text[vstart]}{REDACTED}{text[vstart]}"
        else:
            nl = text.find("\n", vstart)
            vend = nl if nl >= 0 else len(text)
            replacement = REDACTED
        if text[vstart:vend].strip("\"' ") in (REDACTED, ""):
            continue
        out.append(text[pos:vstart] + replacement)
        pos = vend
    out.append(text[pos:])
    return "".join(out)


_PATH_SEGMENT_RE = re.compile(r"[A-Za-z][a-z0-9_.-]*|[0-9][a-z0-9_.-]*")


def _looks_like_path(token: str) -> bool:
    """28 Dec 2026: 'automation/analysis/public_release/s15/ScalefoxData' is a folder path, not a secret (the long-secret
    rule turned data_root into '<home>/e-comm [redacted]'). A path = 2+ '/'-separated segments, no '+' / '=', and
    most segments are plain words (one capital at most at the start); random base64 segments mix cases inside."""
    if "/" not in token or "+" in token or "=" in token:
        return False
    parts = [p for p in token.split("/") if p]
    if len(parts) < 2 or any(len(p) > 40 for p in parts):
        return False
    wordy = sum(1 for p in parts if _PATH_SEGMENT_RE.fullmatch(p) or re.fullmatch(r"(?:[A-Z][a-z0-9]+){1,4}", p))
    return wordy * 2 >= len(parts) + 1


def _protect(text: str, regex: "re.Pattern", vault: List[str], group: int = 0) -> str:
    def keep(m: "re.Match") -> str:
        if group:
            vault.append(m.group(group))
            return m.group(0)[: m.start(group) - m.start()] + f"\x00{chr(0xE000 + len(vault) - 1)}\x00"
        vault.append(m.group(0))
        return f"\x00{chr(0xE000 + len(vault) - 1)}\x00"
    return regex.sub(keep, text)


# ---- 27 Dec 2026 (owner, Phase B): the CVV is saved with the card (cards file). Besides the key/word rules above, a
# CVV written on its own is masked when it equals one saved in the cards file and the line is about a card or payment
# (a 3-4 digit number elsewhere is left alone). The file is re-read only when its size / mtime changes.
_CVV_FILE_KEYS = ("cvv", "cvc", "cvv2", "csc", "security_code")  # same names as account_setup.CVV_KEYS
_saved_cvv_cache: Dict[str, Any] = {"key": None, "values": frozenset()}


def _cards_files() -> List[Path]:
    paths: List[Path] = []
    env = os.environ.get("AUTOMATION_CARDS_FILE", "").strip()
    if env:
        paths.append(Path(env).expanduser())
    try:
        paths.append(app_paths.cards_file())
    except Exception:  # noqa: BLE001
        pass
    return list(dict.fromkeys(paths))


def saved_cvvs() -> frozenset:
    """The CVVs saved in the cards file(s) for real cards (test cards' public values are left out). Never logged."""
    files = _cards_files()
    key = []
    for f in files:
        try:
            st = f.stat()
            key.append((str(f), st.st_mtime_ns, st.st_size))
        except OSError:
            key.append((str(f), None, None))
    key_t = tuple(key)
    if _saved_cvv_cache["key"] == key_t:
        return _saved_cvv_cache["values"]
    if getattr(_reentry, "busy", False):  # a log line written while the cards are being read: use what we have
        return _saved_cvv_cache["values"]
    values = set()
    _reentry.busy = True
    try:
        for f, mtime, _size in key_t:
            if mtime is None:
                continue
            values.update(_cvvs_in(Path(f)))
    finally:
        _reentry.busy = False
    _saved_cvv_cache.update(key=key_t, values=frozenset(values))
    return _saved_cvv_cache["values"]


def _cvvs_in(path: Path) -> set:
    """28 Dec 2026: the cards file is encrypted at rest; card_vault (its one reader) decrypts it in memory (no
    migration from here: this runs inside log filters)."""
    values: set = set()
    try:
        import card_vault
        cards = card_vault.read_cards(path, migrate=False)
    except Exception:  # noqa: BLE001 - unreadable / damaged: nothing to mask from it
        return values
    for c in cards if isinstance(cards, list) else []:
        if not isinstance(c, dict) or c.get("test"):
            continue
        for k in _CVV_FILE_KEYS:
            v = str(c.get(k) or "").strip()
            if re.fullmatch(r"\d{3,4}", v):
                values.add(v)
    return values


# ---- 28 Dec 2026 (owner): store sign-in passwords are saved (encrypted, credentials.py). A saved password that shows
# up anywhere in a log line is replaced by [redacted] (besides the password key / prose rules above), in every log and
# in the Send-logs bundle. Passwords shorter than 4 characters are not searched for (they would mask ordinary words).
_reentry = threading.local()
MIN_MASKED_PASSWORD = 4


def saved_passwords() -> frozenset:
    if getattr(_reentry, "busy", False):
        return frozenset()
    _reentry.busy = True
    try:
        import credentials
        return frozenset(p for p in credentials.saved_values_for_redaction() if len(p) >= MIN_MASKED_PASSWORD)
    except Exception:  # noqa: BLE001
        return frozenset()
    finally:
        _reentry.busy = False


def _mask_saved_passwords(s: str) -> str:
    """A saved password as written, inside a JSON string or URL-encoded -> [redacted]."""
    from urllib.parse import quote, quote_plus
    for pw in sorted(saved_passwords(), key=len, reverse=True):
        for form in dict.fromkeys((pw, json.dumps(pw)[1:-1], quote(pw, safe=""), quote_plus(pw, safe=""))):
            if form in s:
                s = s.replace(form, REDACTED)
    return s


def _mask_saved_cvvs(s: str) -> str:
    if not _CARD_CONTEXT_RE.search(s):
        return s
    cvvs = saved_cvvs()
    if not cvvs:
        return s
    return _BARE_CVV_RE.sub(lambda m: "[cvv]" if m.group(1) in cvvs else m.group(0), s)


def redact_card_text(text: Any) -> Any:
    """Card-only redaction for app.log lines written by Python logging (install_error_hooks): CVV key/value pairs, the
    CVV words, saved CVVs on their own and full card numbers. Other text is left as it is (the Send-logs bundle redacts
    everything again)."""
    if not isinstance(text, str) or not text:
        return text
    try:
        text = _mask_saved_passwords(text)  # 28 Dec 2026: a saved store password, wherever it appears
        out, pos = [], 0
        for m in _KV_RE.finditer(text):
            words = _key_words(m.group(2))
            if m.start() < pos or not (set(words) & {"cvv", "cvv2", "cvc", "cvc2", "csc"} or
                                       "".join(words) in {"securitycode", "cardcode", "cardnumber"} or
                                       "_".join(words) in {"card_number", "card_no", "cardno"}):
                continue
            vend = _value_end(text, m.end())
            value = text[m.end():vend]
            if not value or value.strip("\"'") in (REDACTED, ""):
                continue
            quote = value[0] if value[0] in "\"'" else ""
            out.append(text[pos:m.end()] + f"{quote}{REDACTED}{quote}")
            pos = vend
        out.append(text[pos:])
        s = _CVV_RE.sub(lambda m: f"{m.group(1)}{m.group(2)}[cvv]", "".join(out))
        s = _mask_saved_cvvs(s)

        def card(m: "re.Match") -> str:
            digits = re.sub(r"\D", "", m.group(0))
            if not 12 <= len(digits) <= 19 or not _luhn(digits) or set(digits) == {"0"}:
                return m.group(0)
            if _ID_BEFORE.search(s[max(0, m.start() - 40):m.start()]):
                return m.group(0)
            return "****" + digits[-4:]
        return _CARD_RE.sub(card, s)
    except Exception:  # noqa: BLE001 - a redaction bug must never let the raw text through
        return "[redaction failed; line dropped]"


def redact(text: Any) -> Any:
    """THE redaction function: every string written to the activity log or packed into a log bundle passes here.
    Non-strings are returned unchanged. Idempotent (redacting twice gives the same text)."""
    if not isinstance(text, str) or not text:
        return text
    try:
        return _redact(text)
    except Exception:  # noqa: BLE001 - a redaction bug must never let the raw text through
        return "[redaction failed; line dropped]"


# ---- 28 Dec 2026 (step-15 fix): the person's home folder (it carries their account name) becomes "~" everywhere:
# the known homes first (exact, so a Windows name with spaces is covered), then any /Users/<name>, /home/<name> or
# C:\Users\<name> (another account's folder, or HOME pointing elsewhere when the log was written).
_HOME_POSIX_RE = re.compile(r"(?<![\w/~.])/(?:Users|home)/(?!Shared(?:/|\b))[^/\s\"'`:;,)\]}]+")
_HOME_WIN_RE = re.compile(r"(?i)(?<![\w])[a-z]:(?:\\+|/)Users(?:\\+|/)(?:[^\\/\"'\n:*?<>|]+?(?=\\|/)|[^\\/\"'\s:*?<>|]+)")


def _known_homes() -> List[str]:
    homes = {os.path.expanduser("~"), os.environ.get("HOME", ""), os.environ.get("USERPROFILE", "")}
    try:
        import pwd  # POSIX only: the real home even when HOME was changed
        homes.add(pwd.getpwuid(os.getuid()).pw_dir)
    except Exception:  # noqa: BLE001
        pass
    out = []
    for h in homes:
        h = str(h or "").rstrip("/\\")
        if h and h not in ("~",) and len(h) > 3:
            out.append(h)
            if "\\" in h:
                out.append(h.replace("\\", "\\\\"))  # the same folder as written inside a JSON string
    return sorted(set(out), key=len, reverse=True)


def redact_home(text: str) -> str:
    """The person's home folder -> '~' (paths stay readable: ~/ScalefoxData, ~\\AppData\\Local\\Scalefox)."""
    if not isinstance(text, str) or not text:
        return text
    for home in _known_homes():
        text = text.replace(home, "~")
    text = _HOME_WIN_RE.sub("~", text)  # first: 'C:/Users/x' must not become 'C:~'
    return _HOME_POSIX_RE.sub("~", text)


def _redact(s: str) -> str:
    s = s.replace("\x00", "")
    s = _mask_saved_passwords(s)  # 28 Dec 2026: a saved store password, wherever it appears (before other rules)
    s = redact_home(s)
    # secrets first (they can contain digits / @ that other rules would half-mask)
    s = _redact_headers(s)
    s = _SCHEME_TOKEN_RE.sub(lambda m: f"{m.group(1)} {REDACTED}" if (m.group(1) == "Bearer" or re.search(
        r"[\d+/=.]", m.group(0).split(None, 1)[1])) else m.group(0), s)
    s = _JWT_RE.sub(REDACTED, s)
    s = _PREFIX_TOKEN_RE.sub(REDACTED, s)
    s = _QUERY_SECRET_RE.sub(lambda m: m.group(1) + REDACTED, s)
    s = _redact_kv(s)
    s = _PROSE_PASSWORD_RE.sub(lambda m: m.group(1) + m.group(2) + REDACTED, s)
    s = _GSTIN_RE.sub(_mask_gstin, s)
    # order IDs and amounts are kept as they are
    vault: List[str] = []
    s = _protect(s, _ORDER_ID_RE, vault)
    s = _protect(s, _LABELLED_ID_RE, vault, group=2)
    s = _protect(s, _MONEY_RE, vault)
    s = _LONG_SECRET_RE.sub(lambda m: REDACTED if (re.search(r"[a-z]", m.group(0)) and re.search(r"[A-Z]", m.group(0))
                                                  and re.search(r"\d", m.group(0)) and not _looks_like_path(m.group(0)))
                            else m.group(0), s)
    s = _CVV_RE.sub(lambda m: f"{m.group(1)}{m.group(2)}[cvv]", s)
    s = _mask_saved_cvvs(s)
    s = _UPI_PIN_RE.sub(lambda m: f"{m.group(1)}{m.group(2)}[pin]", s)

    def card(m: "re.Match") -> str:
        digits = re.sub(r"\D", "", m.group(0))
        if not 12 <= len(digits) <= 19 or not _luhn(digits) or set(digits) == {"0"}:
            return m.group(0)
        if _ID_BEFORE.search(s[max(0, m.start() - 40):m.start()]):
            return m.group(0)
        return "****" + digits[-4:]
    s = _CARD_RE.sub(card, s)

    def otp_fwd(m: "re.Match") -> str:
        kw, gap, digits = m.group(1), m.group(2), m.group(3)
        low = kw.lower()
        if low == "pin" and len(digits) == 6 and not re.search(r"(?i)\b(enter|your|upi|atm|secret)\b", gap):
            return m.group(0)  # "PIN 110001" / "delivery PIN 560001": a postal PIN code
        if low == "code" and _NOT_OTP_BEFORE.search(s[max(0, m.start() - 25):m.start()]):
            return m.group(0)  # PIN code / status code / coupon code / order code ...
        if re.search(r"(?i)(₹|\brs\.?|\binr|\x00)\s*$", gap) or re.search(r"(?i)\b(order|step|account|profile|item|units?|card|ending)\b", gap):
            return m.group(0)
        return f"{kw}{gap}[otp]"
    s = _OTP_FWD_RE.sub(otp_fwd, s)
    s = _OTP_REV_RE.sub(lambda m: f"[otp]{m.group(2)}", s)
    s = _EMAIL_RE.sub(_mask_email, s)

    def phone(m: "re.Match") -> str:
        if _ID_BEFORE.search(s[max(0, m.start() - 40):m.start()]):
            return m.group(0)
        prefix = m.group(1) or ""
        return prefix + mask_phone(m.group(2) + m.group(4))
    s = _PHONE_RE.sub(phone, s)

    def address_lead(m: "re.Match") -> str:
        value = m.group(3)
        if value.startswith("[street hidden]"):
            return m.group(0)
        if _PIN_CODE_RE.search(value) or (value.count(",") >= 2 and _STREET_WORDS.search(value)):
            return m.group(1) + m.group(2) + _street(value)
        return m.group(0)
    s = _ADDRESS_LEAD_RE.sub(address_lead, s)

    def street_inline(m: "re.Match") -> str:
        if "[street hidden]" in m.group(1) or not _STREET_WORDS.search(m.group(1)):
            return m.group(0)
        return "[street hidden] " + m.group(2)
    s = _STREET_INLINE_RE.sub(street_inline, s)
    # restore kept values (protected tokens can nest: an amount inside a labelled id, etc.)
    for _ in range(3):
        if "\x00" not in s:
            break
        s = re.sub("\x00([\ue000-\uf8ff])\x00", lambda m: vault[ord(m.group(1)) - 0xE000]
                   if ord(m.group(1)) - 0xE000 < len(vault) else "", s)
    return s


# 28 Dec 2026 (step-15 fix): a receiver's / contact's name is masked to initials ("Testraj Singh" -> "T*** S***"), and the
# label of an ADDRESS record (people name addresses "Ravi - Flat 4, MG Road 110001") is hidden like a street line.
_NAME_KEYS = {"name", "receiver", "receiver_name", "recipient", "recipient_name", "full_name", "fullname", "contact_name",
              "customer_name", "buyer_name", "first_name", "firstname", "last_name", "lastname", "person_name",
              "deliver_to", "ship_to_name"}
_GENERIC_ADDRESS_LABELS = {"home", "office", "work", "other", "default", "primary", "billing", "shipping", "main"}
_ADDRESS_RECORD_HINTS = {"pincode", "pin_code", "postal_code", "address_id", "line1", "address_line1", "address1"}


def mask_name(value: str) -> str:
    """'Testraj Singh' -> 'T*** S***' (first letter of each word; idempotent)."""
    words = [w for w in re.split(r"\s+", str(value or "").strip()) if w]
    return " ".join(f"{w[0]}***" for w in words) if words else value


def _is_name_key(key: str) -> bool:
    return "_".join(_key_words(key)) in _NAME_KEYS


def _address_record(obj: Dict[str, Any]) -> bool:
    keys = {"_".join(_key_words(str(k))) for k in obj}
    return bool(keys & _ADDRESS_RECORD_HINTS) or "address" in str(obj.get("action") or "").lower()


def redact_obj(obj: Any, _depth: int = 0) -> Any:
    """Redact a JSON-like value: secret keys -> [redacted], address keys (and an address record's label) ->
    [street hidden] <PIN>, name keys -> initials, strings -> redact()."""
    if _depth > 12:
        return REDACTED
    if isinstance(obj, str):
        return redact(obj)
    if isinstance(obj, dict):
        out = {}
        address_record = _address_record(obj)
        for k, v in obj.items():
            key = str(k)
            if is_secret_key(key) and v not in (None, "", [], {}) and not isinstance(v, bool) and not _postal_pin(key, v):
                out[key] = REDACTED
            elif isinstance(v, str) and v.strip() and (_is_address_key(key) or (
                    address_record and "_".join(_key_words(key)) in ("label", "address_label", "title")
                    and v.strip().lower() not in _GENERIC_ADDRESS_LABELS)):
                out[key] = v if v.startswith("[street hidden]") else _street(v)
            elif _is_order_id_key(key) and (isinstance(v, int) and not isinstance(v, bool) or isinstance(v, str)
                                            and _ORDER_ID_VALUE_RE.fullmatch(v.strip())):
                out[key] = v  # 28 Dec 2026 (H9 F11): a store order number (Mi's pass Luhn) is not a card number
            elif _is_name_key(key) and isinstance(v, str) and v.strip():
                out[key] = mask_name(redact(v))
            else:
                out[key] = redact_obj(v, _depth + 1)
        return out
    if isinstance(obj, (list, tuple)):
        return [redact_obj(v, _depth + 1) for v in obj]
    return obj


# ===================================================================================================== writing
def log_dir() -> Path:
    return app_paths.env_path("SALEFOX_ACTIVITY_DIR", "logs", "activity")


def _day_file(day: Optional[str] = None) -> Path:
    return log_dir() / f"{day or time.strftime('%Y-%m-%d')}.jsonl"


def _cut(value: Any) -> Any:
    if isinstance(value, str) and len(value) > MAX_FIELD_CHARS:
        return value[:MAX_FIELD_CHARS] + " …[cut]"
    return value


def write(event: str, **fields: Any) -> bool:
    """Append one redacted record. Returns False (never raises) when it could not be written."""
    try:
        now = time.time()
        if now < _state["disabled_until"]:
            _state["dropped"] += 1
            return False
        record = {"ts": datetime.now().isoformat(timespec="milliseconds"), "event": str(event)}
        record.update({k: _cut(v) for k, v in fields.items() if v is not None})
        line = json.dumps(redact_obj(record), ensure_ascii=False, default=str) + "\n"
        path = _day_file()
        with _lock:
            path.parent.mkdir(parents=True, exist_ok=True)
            try:
                size = path.stat().st_size
            except OSError:
                size = 0
            if size >= MAX_DAY_BYTES:
                return False
            # bytes, not characters (non-ASCII text), and '\n' written as-is (Windows text mode would add '\r')
            if size + len(line.encode("utf-8")) >= MAX_DAY_BYTES:
                line = json.dumps({"ts": record["ts"], "event": "cap_reached",
                                   "msg": f"today's activity log reached {MAX_DAY_BYTES // (1024 * 1024)} MB; "
                                          "later lines today are not kept"}) + "\n"
            with open(path, "a", encoding="utf-8", newline="\n") as fh:
                fh.write(line)
        return True
    except Exception:  # noqa: BLE001 - logging never breaks the app
        _state["disabled_until"] = time.time() + FAIL_BACKOFF_S
        _state["dropped"] += 1
        return False


# ---- engine (automation/unified_automation.AutomationEngine.log calls engine_line for every line) -----------------
def _store_of(engine) -> str:
    return str(getattr(engine, "brand", "") or "store").lower().replace(" digital", "").replace(" ", "")


def _ctx(engine) -> Dict[str, Any]:
    ctx = getattr(engine, "run_context", None)
    return ctx if isinstance(ctx, dict) else {}


def _profile(engine) -> Any:
    ctx = _ctx(engine)
    state = getattr(engine, "state", None) or {}
    return ctx.get("account") or (state.get("account") if isinstance(state, dict) else None)


def run_start(engine, message: str = "") -> None:
    try:
        ctx = _ctx(engine)
        engine._activity_run = "r" + uuid.uuid4().hex[:10]
        engine._activity_t0 = time.time()
        engine._activity_ended = False
        write("run_start", store=_store_of(engine), profile=_profile(engine), run=engine._activity_run,
              method=ctx.get("payment_method") or None, quantity=ctx.get("quantity"),
              rehearsal=bool(ctx.get("rehearsal")) or None, batch=ctx.get("batch") or None, msg=str(message)[:400])
    except Exception:  # noqa: BLE001
        pass


def engine_line(engine, level: str, message: str) -> None:
    """One engine log line. A START line opens a new run (run_start); ERROR lines carry the traceback if any."""
    try:
        if level == "START" or not getattr(engine, "_activity_run", None):
            if level == "START":
                run_start(engine, message)
            else:
                engine._activity_run = "x" + uuid.uuid4().hex[:10]  # lines before any START (e.g. a sign-in window)
        fields: Dict[str, Any] = {"store": _store_of(engine), "profile": _profile(engine), "level": str(level),
                                  "run": getattr(engine, "_activity_run", None), "msg": str(message)}
        if level == "ERROR":
            exc = sys.exc_info()
            if exc[0] is not None:
                fields["traceback"] = "".join(traceback.format_exception(*exc))[-MAX_FIELD_CHARS:]
        write("line", **fields)
    except Exception:  # noqa: BLE001
        pass


def _order_id(*texts: str) -> str:
    try:
        automation = str(Path(__file__).resolve().parent / "automation")
        if automation not in sys.path:
            sys.path.append(automation)
        from order_log import extract_order_id
        return extract_order_id(*texts) or ""
    except Exception:  # noqa: BLE001
        m = _ORDER_ID_RE.search(" ".join(t or "" for t in texts))
        return m.group(0) if m else ""


def run_end(engine, status: str, title: str = "", details: str = "") -> None:
    """The run's outcome (once per run: called where the order-tracking row is written)."""
    try:
        if getattr(engine, "_activity_ended", False):
            return
        ctx = _ctx(engine)
        t0 = getattr(engine, "_activity_t0", None)
        if not getattr(engine, "_activity_run", None):
            engine._activity_run = "x" + uuid.uuid4().hex[:10]
        engine._activity_ended = True
        write("run_end", store=_store_of(engine), profile=_profile(engine), run=engine._activity_run,
              method=ctx.get("payment_method") or None, quantity=ctx.get("quantity"),
              rehearsal=bool(ctx.get("rehearsal")) or None, result=str(status), title=str(title or "")[:200],
              detail=str(details or "")[:600], order_id=_order_id(str(details or ""), str(title or "")) or None,
              duration_s=round(time.time() - t0, 1) if isinstance(t0, (int, float)) else None)
    except Exception:  # noqa: BLE001
        pass


# ---- app / setup / errors -----------------------------------------------------------------------------------------
def system_info() -> Dict[str, Any]:
    return {"version": app_paths.version(), "os": platform.platform(terse=True), "machine": platform.machine(),
            "python": platform.python_version()}


def app_event(event: str, **fields: Any) -> None:
    try:
        write(event, **system_info(), pid=os.getpid(), **fields)
    except Exception:  # noqa: BLE001
        pass


def setup_event(action: str, **names: Any) -> None:
    """A setup action with names only (store, profile number, label, card last 4, PIN code) - never values."""
    try:
        write("setup", action=str(action), **names)
    except Exception:  # noqa: BLE001
        pass


def error(where: str, message: str = "", exc: Optional[BaseException] = None, tb: Optional[str] = None) -> None:
    try:
        if tb is None and exc is not None:
            tb = "".join(traceback.format_exception(type(exc), exc, exc.__traceback__))
        write("error", where=str(where), msg=str(message or (repr(exc) if exc else ""))[:1000],
              traceback=(tb or "")[-MAX_FIELD_CHARS:] or None)
    except Exception:  # noqa: BLE001
        pass


class ErrorHandler:
    """logging.Handler-like hook: every ERROR record with a traceback (logger.exception) becomes an 'error' event."""

    def __new__(cls):
        import logging

        class _H(logging.Handler):
            def emit(self, record):
                try:
                    if record.levelno < logging.ERROR or record.name.startswith("activity_log"):
                        return
                    tb = None
                    if record.exc_info and record.exc_info[0] is not None:
                        tb = "".join(traceback.format_exception(*record.exc_info))
                    error(record.name, record.getMessage(), tb=tb)
                except Exception:  # noqa: BLE001
                    pass
        h = _H(level=logging.ERROR)
        h._scalefox_activity = True
        return h


class CardFilter:
    """logging filter (27 Dec 2026, Phase B): the record's message and traceback pass redact_card_text before any
    handler writes them (the root handler writes to stderr = data/logs/app.log). Never drops a record."""

    def filter(self, record) -> bool:
        try:
            msg = record.getMessage()
            clean = redact_card_text(msg)
            if clean != msg:
                record.msg, record.args = clean, ()
            if record.exc_info and record.exc_info[0] is not None and not getattr(record, "_scalefox_card_tb", False):
                tb = "".join(traceback.format_exception(*record.exc_info))
                record.exc_text = redact_card_text(tb).rstrip("\n")
                record._scalefox_card_tb = True
        except Exception:  # noqa: BLE001
            pass
        return True


def install_error_hooks() -> None:
    """Root-logger ERROR records and uncaught thread exceptions -> 'error' events (idempotent)."""
    try:
        import logging
        root = logging.getLogger()
        if not any(getattr(h, "_scalefox_activity", False) for h in root.handlers):
            root.addHandler(ErrorHandler())
        for h in root.handlers:  # 27 Dec 2026 (Phase B): app.log (stderr) never gets a card number or CVV in clear
            if not any(isinstance(f, CardFilter) for f in getattr(h, "filters", [])):
                h.addFilter(CardFilter())
        if not getattr(threading.excepthook, "_scalefox_activity", False):
            previous = threading.excepthook

            def hook(args):
                try:
                    error(f"thread {getattr(args.thread, 'name', '?')}", str(args.exc_value),
                          tb="".join(traceback.format_exception(args.exc_type, args.exc_value, args.exc_traceback)))
                except Exception:  # noqa: BLE001
                    pass
                previous(args)
            hook._scalefox_activity = True
            threading.excepthook = hook
    except Exception:  # noqa: BLE001
        pass


# ---- sign-in detection (read-only watch of <data root>/signin/signin_status.json) ---------------------------------
def watch_signin_once() -> None:
    """Compare the sign-in status file with the last look: profiles that became signed in (or signed out) -> setup
    events. The first look only records the baseline."""
    try:
        path = app_paths.signin_file()
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            data = {}
        now = {k: bool(v.get("signed_in")) for k, v in data.items() if isinstance(v, dict)} if isinstance(data, dict) else {}
        before = _state.get("signin")
        _state["signin"] = now
        if before is None:
            return
        for key, signed in sorted(now.items()):
            store, _, account = key.partition(":")
            if signed and not before.get(key):
                setup_event("signin_detected", store=store, profile=account)
            elif not signed and before.get(key):
                setup_event("signed_out_detected", store=store, profile=account)
    except Exception:  # noqa: BLE001
        pass


# ===================================================================================================== retention
def _day_of(path: Path) -> Optional[datetime]:
    try:
        return datetime.strptime(path.name.split(".")[0], "%Y-%m-%d")
    except ValueError:
        return None


def cleanup(retention_days: int = RETENTION_DAYS, max_total_bytes: int = MAX_TOTAL_BYTES,
            today: Optional[datetime] = None) -> Dict[str, Any]:
    """Delete activity files older than `retention_days`, then the oldest until the folder is under
    `max_total_bytes` (today's file is never deleted). Only *.jsonl files named YYYY-MM-DD in the activity folder."""
    removed: List[str] = []
    try:
        folder = log_dir()
        if not folder.is_dir():
            return {"removed": removed}
        today = today or datetime.now()
        cutoff = (today - timedelta(days=retention_days)).replace(hour=0, minute=0, second=0, microsecond=0)
        today_name = today.strftime("%Y-%m-%d")
        files = []
        for f in folder.glob("*.jsonl"):
            day = _day_of(f)
            if day is None or not f.is_file():
                continue
            if day < cutoff and f.name[:10] != today_name:
                try:
                    f.unlink()
                    removed.append(f.name)
                except OSError:
                    pass
                continue
            files.append((day, f))
        files.sort()
        sizes = {}
        for _, f in files:
            try:
                sizes[f] = f.stat().st_size
            except OSError:
                sizes[f] = 0
        total = sum(sizes.values())
        for _, f in files:
            if total <= max_total_bytes:
                break
            if f.name[:10] == today_name:
                continue
            try:
                f.unlink()
                removed.append(f.name)
                total -= sizes[f]
            except OSError:
                pass
        return {"removed": removed, "total_bytes": total}
    except Exception:  # noqa: BLE001
        return {"removed": removed}


def days_on_disk() -> List[str]:
    try:
        return sorted(f.name[:10] for f in log_dir().glob("*.jsonl") if _day_of(f))
    except Exception:  # noqa: BLE001
        return []


def start_maintenance(interval_s: float = 24 * 3600, signin_every_s: float = 30.0) -> bool:
    """Retention cleanup now and once a day, plus the sign-in watch, in one daemon thread (idempotent)."""
    try:
        if _state["maint_started"]:
            return False
        _state["maint_started"] = True
        cleanup()

        pause = threading.Event()  # 28 Dec 2026: not time.sleep, which tests mock (see unified_automation._queue_runner)

        def loop():
            last = time.time()
            while True:
                pause.wait(signin_every_s)
                watch_signin_once()
                if time.time() - last >= interval_s:
                    last = time.time()
                    cleanup()
        threading.Thread(target=loop, name="activity-log-maintenance", daemon=True).start()
        return True
    except Exception:  # noqa: BLE001
        return False


def read_records(days: Iterable[str]) -> List[Dict[str, Any]]:
    """Records of the given days (for tests / the bundle summary); unreadable lines are skipped."""
    out: List[Dict[str, Any]] = []
    for day in days:
        try:
            for line in _day_file(day).read_text(encoding="utf-8").splitlines():
                try:
                    out.append(json.loads(line))
                except ValueError:
                    continue
        except OSError:
            continue
    return out
