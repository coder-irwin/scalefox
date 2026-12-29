"""Scalefox data file ("Export my data" / "Import a data file"), 28 Dec 2026.

One file moves a person's Scalefox data to another computer: store profiles (with contact emails, UPI IDs and saved
store passwords), cards (full number + CVV when saved), delivery addresses, people, order history and the payment
defaults. Store sign-ins (Chrome profiles) can NOT move: they are tied to the computer, so the person signs in to each
store again on the new computer.

The whole content is encrypted with a passphrase the person types (standard library only, no new dependency):

  key derivation   PBKDF2-HMAC-SHA256, 16-byte random salt, PBKDF2_ITERATIONS rounds -> 32-byte master key
  sub-keys         enc / mac / check = HMAC-SHA256(master, label) for three fixed labels (independent keys)
  encryption       HMAC-SHA256 in counter mode: keystream block i = HMAC-SHA256(enc, nonce || i as 8 bytes),
                   16-byte random nonce; ciphertext = zlib(JSON) XOR keystream. A PRF in counter mode is a standard
                   stream cipher (same PRF assumption on HMAC-SHA256 that HKDF and the TLS 1.2 PRF rely on).
  authentication   encrypt-then-MAC: HMAC-SHA256(mac, len(header) || header || ciphertext); the header (format,
                   version, KDF parameters, salt, nonce, check value) is covered, so any changed byte is refused.
                   The MAC is checked (constant time) BEFORE anything is decrypted.
  check value      HMAC-SHA256(check, "passphrase check")[:16] lets the app say "wrong passphrase" apart from
                   "the file was changed"; it gives an attacker nothing the MAC does not (both cost one PBKDF2).

Only the format name / version / KDF parameters are readable without the passphrase. If a dependency is ever allowed,
AES-256-GCM (package `cryptography`) would replace the stream + MAC pair under a new "cipher" name / version.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import re
import sys
import unicodedata
import zlib
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List

FORMAT = "scalefox-data"
VERSION = 1
CIPHER = "hmac-sha256-ctr+hmac-sha256"
KDF = "pbkdf2-hmac-sha256"
PBKDF2_ITERATIONS = 600_000  # OWASP 2023 figure for PBKDF2-HMAC-SHA256
MIN_ITERATIONS = 100_000     # a file asking for fewer rounds is refused (a weakened file is not trusted)
MAX_ITERATIONS = 10_000_000  # ... and for more (a file must not make the app spin for minutes)
PASSPHRASE_MIN = 8
FILE_SUFFIX = ".scalefox"
MAX_PLAIN_BYTES = 200 * 1024 * 1024  # decompressed content limit (a zip bomb is refused)
SIGNIN_NOTE = ("Store sign-ins do not move with this file: they belong to the computer they were made on. After the "
               "import, sign in to each store profile on this computer (Account Setup -> Store accounts -> Sign in); "
               "you type the OTP yourself.")

BACKEND = Path(__file__).resolve().parent
if str(BACKEND / "automation") not in sys.path:
    sys.path.insert(0, str(BACKEND / "automation"))


class BundleError(ValueError):
    """A data file that cannot be opened (message is safe to show; it never holds file content)."""


class WrongPassphrase(BundleError):
    pass


# ---------------------------------------------------------------- crypto (standard library only)
def _b64(data: bytes) -> str:
    return base64.b64encode(data).decode("ascii")


def _unb64(text: Any, what: str) -> bytes:
    try:
        return base64.b64decode(str(text), validate=True)
    except (ValueError, TypeError):
        raise BundleError(f"This data file is damaged ({what} is unreadable).") from None


def _keys(passphrase: str, salt: bytes, iterations: int) -> Dict[str, bytes]:
    secret = unicodedata.normalize("NFC", str(passphrase)).encode("utf-8")
    master = hashlib.pbkdf2_hmac("sha256", secret, salt, iterations, dklen=32)
    return {name: hmac.digest(master, f"scalefox-data v1 {name}".encode(), "sha256") for name in ("enc", "mac", "check")}


def _keystream_xor(key: bytes, nonce: bytes, data: bytes) -> bytes:
    if not data:
        return b""
    blocks = (len(data) + 31) // 32
    stream = b"".join(hmac.digest(key, nonce + i.to_bytes(8, "big"), "sha256") for i in range(blocks))[:len(data)]
    return (int.from_bytes(data, "big") ^ int.from_bytes(stream, "big")).to_bytes(len(data), "big")


def _header_bytes(header: Dict[str, Any]) -> bytes:
    return json.dumps(header, sort_keys=True, separators=(",", ":")).encode("utf-8")


def _mac(key: bytes, header: Dict[str, Any], ciphertext: bytes) -> bytes:
    hb = _header_bytes(header)
    return hmac.digest(key, len(hb).to_bytes(8, "big") + hb + ciphertext, "sha256")


def passphrase_problem(passphrase: Any) -> str:
    text = str(passphrase or "")
    if len(text.strip()) < PASSPHRASE_MIN:
        return f"Choose a passphrase of at least {PASSPHRASE_MIN} characters (a short sentence is best)."
    return ""


def seal(content: Dict[str, Any], passphrase: str, iterations: int | None = None,
         created_at: str | None = None) -> bytes:
    """The data file's bytes: a small JSON envelope around the encrypted, compressed content."""
    problem = passphrase_problem(passphrase)
    if problem:
        raise BundleError(problem)
    iterations = int(iterations or PBKDF2_ITERATIONS)
    salt, nonce = os.urandom(16), os.urandom(16)
    keys = _keys(passphrase, salt, iterations)
    plain = zlib.compress(json.dumps(content, ensure_ascii=False, separators=(",", ":")).encode("utf-8"), 9)
    ciphertext = _keystream_xor(keys["enc"], nonce, plain)
    header = {"format": FORMAT, "version": VERSION, "created_at": created_at or datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
              "kdf": {"name": KDF, "iterations": int(iterations), "salt": _b64(salt)},
              "cipher": {"name": CIPHER, "nonce": _b64(nonce)},
              "check": _b64(hmac.digest(keys["check"], b"passphrase check", "sha256")[:16])}
    envelope = {**header, "ciphertext": _b64(ciphertext), "mac": _b64(_mac(keys["mac"], header, ciphertext))}
    return (json.dumps(envelope, indent=1) + "\n").encode("utf-8")


def read_header(data: bytes) -> Dict[str, Any]:
    """The envelope (no secrets in it) or BundleError when this is not a Scalefox data file."""
    try:
        envelope = json.loads(bytes(data).decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        raise BundleError("This is not a Scalefox data file (export one with 'Export my data').") from None
    if not isinstance(envelope, dict) or envelope.get("format") != FORMAT:
        raise BundleError("This is not a Scalefox data file (export one with 'Export my data').")
    if envelope.get("version") != VERSION:
        raise BundleError(f"This data file was made by a newer Scalefox (format {envelope.get('version')}); "
                          "update this app first.")
    kdf, cipher = envelope.get("kdf") or {}, envelope.get("cipher") or {}
    if not isinstance(kdf, dict) or not isinstance(cipher, dict) or kdf.get("name") != KDF or cipher.get("name") != CIPHER:
        raise BundleError("This data file uses an encryption this app does not know.")
    iterations = kdf.get("iterations")
    if not isinstance(iterations, int) or not MIN_ITERATIONS <= iterations <= MAX_ITERATIONS:
        raise BundleError("This data file's protection settings are not accepted (the file may have been changed).")
    return envelope


def open_sealed(data: bytes, passphrase: str) -> Dict[str, Any]:
    """Check and decrypt a data file -> its content. WrongPassphrase / BundleError (changed or damaged file)."""
    envelope = read_header(data)
    header = {k: envelope[k] for k in ("format", "version", "created_at", "kdf", "cipher", "check") if k in envelope}
    salt = _unb64(envelope["kdf"].get("salt"), "salt")
    nonce = _unb64(envelope["cipher"].get("nonce"), "nonce")
    check = _unb64(envelope.get("check"), "check value")
    ciphertext = _unb64(envelope.get("ciphertext"), "content")
    mac = _unb64(envelope.get("mac"), "seal")
    if len(salt) != 16 or len(nonce) != 16 or len(mac) != 32:
        raise BundleError("This data file is damaged or was changed after it was exported.")
    keys = _keys(passphrase, salt, envelope["kdf"]["iterations"])
    if not hmac.compare_digest(hmac.digest(keys["check"], b"passphrase check", "sha256")[:16], check):
        raise WrongPassphrase("Wrong passphrase for this data file (type the one chosen at export).")
    if not hmac.compare_digest(_mac(keys["mac"], header, ciphertext), mac):
        raise BundleError("This data file was changed or damaged after it was exported; it is not imported.")
    try:
        inflater = zlib.decompressobj()
        plain = inflater.decompress(_keystream_xor(keys["enc"], nonce, ciphertext), MAX_PLAIN_BYTES)
        if inflater.unconsumed_tail:
            raise BundleError("This data file is too large to import.")
        content = json.loads(plain.decode("utf-8"))
    except (zlib.error, ValueError, UnicodeDecodeError):
        raise BundleError("This data file is damaged; it is not imported.") from None
    if not isinstance(content, dict):
        raise BundleError("This data file is damaged; it is not imported.")
    return content


# ---------------------------------------------------------------- what goes into the file
CONTENT_SCHEMA = 1
ORDER_EXTRA = ("unit_price", "total_amount")


def _credentials():
    """credentials.py (saved store passwords) when this version has it, else None."""
    try:
        import credentials  # noqa: WPS433 (optional module, built separately)
    except Exception:  # noqa: BLE001
        return None
    needed = ("set_password", "get_password", "has_password")
    return credentials if all(callable(getattr(credentials, n, None)) for n in needed) else None


def full_cards() -> List[Dict[str, Any]]:
    """The saved cards with their full number / CVV (for the data file only; never sent to the dashboard).
    Values a newer version keeps protected (secret_store) are unprotected here. Test cards are left out."""
    import account_setup
    path = account_setup.cards_path()
    # 29 Dec 2026: the cards file is encrypted at rest (card_vault, bf4c808); reading it as plain JSON gave [] - the
    # data file then carried no cards and a re-import added duplicates instead of updating
    try:
        import card_vault
        raw = card_vault.read_cards(path, migrate=False) if path.is_file() else []
    except Exception:  # noqa: BLE001 - card_vault missing / unreadable: the plain file of an older version
        try:
            raw = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else []
        except (OSError, ValueError):
            raw = []
    try:
        import secret_store  # optional (built separately)
        unprotect = secret_store.unprotect if callable(getattr(secret_store, "is_protected", None)) else None
    except Exception:  # noqa: BLE001
        secret_store, unprotect = None, None
    out = []
    for c in raw if isinstance(raw, list) else []:
        if not isinstance(c, dict) or c.get("test"):
            continue
        card = dict(c)
        if unprotect is not None:
            for k, v in list(card.items()):
                if isinstance(v, str) and secret_store.is_protected(v):
                    card[k] = unprotect(v)
        out.append(card)
    return out


def _profile_rows(user: Dict[str, Any] | None) -> List[Dict[str, Any]]:
    import account_setup
    data = account_setup._read_accounts_raw()
    contacts = account_setup._contact_table()
    creds = _credentials()
    rows = []
    for store in account_setup.STORES:
        for e in data.get(store) or []:
            if not isinstance(e, dict):
                continue
            try:
                n = int(e.get("account", 0) or 0)
            except (TypeError, ValueError):
                continue
            row = {"platform": store, "profile": n, "label": str(e.get("label") or ""), "login": str(e.get("email") or ""),
                   "contact_email": account_setup._profile_contact(contacts, store, n),
                   "gstin": str(e.get("gst_number") or ""), "business_name": str(e.get("gst_business_name") or ""),
                   "amazon_business": bool(e.get("amazon_business")), "upi_id": str(e.get("upi_id") or "")}
            if creds is not None:
                try:
                    if creds.has_password(store, n):
                        row["password"] = creds.get_password(store, n) or ""
                except Exception:  # noqa: BLE001 - a password that cannot be read is left out, never guessed
                    pass
            rows.append(row)
    return rows


def collect(user: Dict[str, Any] | None = None) -> Dict[str, Any]:
    """Everything that goes into the data file, read from this app's data root."""
    import account_setup
    import delivery_addresses
    from accounts import setup_defaults
    from order_log import ORDER_FIELDS, read_orders_full
    import app_paths
    try:
        orders = [{**{f: r.get(f, "") for f in ORDER_FIELDS}, **{k: r.get(k) for k in ORDER_EXTRA}}
                  for r in read_orders_full()]
    except Exception:  # noqa: BLE001 - no database yet = no order history
        orders = []
    addresses = [{k: a.get(k, "") for k in ("label", "name", "mobile", "house", "area", "landmark", "city", "state",
                                             "pincode", "type", "floor")} for a in delivery_addresses.list_all()]
    try:
        defaults = setup_defaults()
    except (OSError, ValueError):
        defaults = {}
    return {"schema": CONTENT_SCHEMA, "app_version": app_paths.version(),
            "exported_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "profiles": _profile_rows(user), "cards": full_cards(), "addresses": addresses,
            "people": [{k: p.get(k) for k in ("name", "phone", "email", "links")} for p in account_setup.load_people()],
            "orders": orders, "settings": {"defaults": defaults}}


def counts(content: Dict[str, Any]) -> Dict[str, int]:
    return {k: len(content.get(k) or []) for k in ("profiles", "cards", "addresses", "people", "orders")} | {
        "passwords": sum(1 for p in content.get("profiles") or [] if isinstance(p, dict) and p.get("password"))}


def export_file(passphrase: str, user: Dict[str, Any] | None = None) -> Dict[str, Any]:
    """{filename, data (bytes), counts}. Nothing is written to disk here (the dashboard downloads the bytes)."""
    problem = passphrase_problem(passphrase)
    if problem:
        raise BundleError(problem)
    content = collect(user)
    return {"filename": f"scalefox-data-{datetime.now():%Y%m%d-%H%M}{FILE_SUFFIX}", "data": seal(content, passphrase),
            "counts": counts(content)}


def safe_name(name: Any) -> str:
    """A filename for a download header (letters, digits, '.', '-', '_' only)."""
    return re.sub(r"[^\w.-]", "_", str(name or "scalefox-data"))[:80]
