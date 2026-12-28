"""Saved store sign-in passwords, encrypted at rest (28 Dec 2026, owner decision).

The app keeps a store profile's sign-in password so a later feature can fill it into the store's own sign-in form; the
person still types every OTP (OTPs are never stored). Each password is encrypted with secret_store (Windows DPAPI for
this user / macOS Keychain key / Linux key file; see secret_store for what each protects against).

  set_password(store, account, password)     save (replaces); raises CredentialError for a bad store / profile / value
  has_password(store, account) -> bool       saved or not (no decryption)
  get_password(store, account) -> str        ONLY for the sign-in filler: the plain password (memory only; its repr
                                             is masked). PasswordNotSaved when none is saved; PasswordUnavailable when
                                             it was saved on another computer / Windows user ("re-enter the password")
  delete_password(store, account) -> bool    True when one was removed
  list_saved() -> [{store, account, saved: True}]   never the password; what the dashboard / API may show

Keyed by store + profile number ("amazon", 3). File: <data root>/accounts/store_passwords.json
($SALEFOX_CREDENTIALS_FILE overrides), written atomically, 0600 on macOS / Linux and this Windows user only (icacls,
like api_token). No backups of this file are kept (fewer copies of a secret). The updater's data backup copies it as it
is (encrypted): restored for the same user on the same computer it works; on another computer / user every password
says "re-enter".

Never logged, never returned by an API, never in exceptions: the password. activity_log masks a saved password that
appears anywhere in a log line (saved_values_for_redaction).
"""
from __future__ import annotations

import json
import os
import re
import threading
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, FrozenSet, List, Optional

import app_paths
import secret_store

FORMAT = "scalefox-store-passwords"
VERSION = 1
MAX_PASSWORD_CHARS = 256
MAX_PROFILE = 99
STORE_ALIASES = {"reliance digital": "reliance", "reliance-digital": "reliance", "reliancedigital": "reliance",
                 "mi": "xiaomi", "mi (xiaomi)": "xiaomi"}
_STORE_RE = re.compile(r"[a-z][a-z0-9_-]{1,30}")

_lock = threading.RLock()
_redaction_cache: Dict[str, Any] = {"key": None, "values": frozenset()}


class CredentialError(ValueError):
    """A bad store / profile / password (the message never contains the password)."""


class PasswordNotSaved(LookupError):
    """No password is saved for this store profile."""


class PasswordUnavailable(secret_store.SecretUnavailable):
    """A password is saved but cannot be read on this computer / Windows user: re-enter it."""


class Password(str):
    """The plain password as a str whose repr never shows it (a stray log line / traceback prints '<password>')."""

    def __repr__(self) -> str:
        return "<password hidden>"


def credentials_file() -> Path:
    return app_paths.env_path("SALEFOX_CREDENTIALS_FILE", "accounts", "store_passwords.json")


def normalize_store(store: Any) -> str:
    key = " ".join(str(store or "").strip().lower().split())
    key = STORE_ALIASES.get(key, key)
    if not _STORE_RE.fullmatch(key):
        raise CredentialError("Unknown store.")
    return key


def normalize_account(account: Any) -> int:
    try:
        number = int(str(account).strip())
    except (TypeError, ValueError):
        raise CredentialError("The profile must be a number.") from None
    if not 1 <= number <= MAX_PROFILE:
        raise CredentialError(f"The profile number must be 1-{MAX_PROFILE}.")
    return number


def _key(store: Any, account: Any) -> str:
    return f"{normalize_store(store)}:{normalize_account(account)}"


def check_password(password: Any) -> str:
    """'' when the value can be saved as a password, else the reason (never echoes the value)."""
    if not isinstance(password, str) or not password.strip():
        return "Enter the password."
    if len(password) > MAX_PASSWORD_CHARS:
        return f"The password is longer than {MAX_PASSWORD_CHARS} characters."
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in password):
        return "The password cannot contain line breaks or control characters."
    return ""


# ------------------------------------------------------------------------------------------------- file
def _read() -> Dict[str, Dict[str, Any]]:
    path = credentials_file()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except (OSError, ValueError):
        raise CredentialError("The saved-passwords file cannot be read.") from None
    if not isinstance(data, dict) or data.get("format") != FORMAT:
        raise CredentialError("The saved-passwords file has an unknown format.")
    entries = data.get("passwords") or {}
    return {k: v for k, v in entries.items() if isinstance(v, dict) and secret_store.is_protected(v.get("secret"))}


def _write(entries: Dict[str, Dict[str, Any]]) -> None:
    import card_vault  # the shared private atomic writer (temp 0600 -> rename -> this user only)
    doc = {"format": FORMAT, "version": VERSION,
           "note": "Store sign-in passwords, encrypted for this user on this computer (Scalefox). Do not edit.",
           "passwords": dict(sorted(entries.items()))}
    card_vault.write_private(credentials_file(), (json.dumps(doc, indent=2) + "\n").encode("utf-8"))


def _set_aside_damaged() -> None:
    path = credentials_file()
    try:
        path.replace(path.with_name(path.name + f".damaged-{datetime.now():%Y%m%d-%H%M%S}"))
    except OSError:
        pass


# ------------------------------------------------------------------------------------------------- API
def set_password(store: Any, account: Any, password: Any) -> Dict[str, Any]:
    key = _key(store, account)
    problem = check_password(password)
    if problem:
        raise CredentialError(problem)
    token = secret_store.protect(password)
    with _lock:
        try:
            entries = _read()
        except CredentialError:  # a damaged file must not block saving: keep it aside (still private), start fresh
            _set_aside_damaged()
            entries = {}
        entries[key] = {"secret": token, "saved_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S")}
        _write(entries)
    store_key, account_no = key.split(":")
    return {"store": store_key, "account": int(account_no), "saved": True}


def has_password(store: Any, account: Any) -> bool:
    try:
        key = _key(store, account)
        return key in _read()
    except CredentialError:
        return False


def get_password(store: Any, account: Any) -> str:
    """For the sign-in filler only. Never log / return the result."""
    key = _key(store, account)
    entry = _read().get(key)
    if not entry:
        raise PasswordNotSaved("No password is saved for this profile.")
    try:
        return Password(secret_store.unprotect(entry["secret"]))
    except secret_store.SecretUnavailable:
        raise PasswordUnavailable("The saved password cannot be read on this computer or Windows user: "
                                  "re-enter it in Account Setup.") from None


def delete_password(store: Any, account: Any) -> bool:
    key = _key(store, account)
    with _lock:
        entries = _read()
        if key not in entries:
            return False
        del entries[key]
        _write(entries)
    return True


def list_saved() -> List[Dict[str, Any]]:
    """[{store, account, saved: True}] for every saved password (never the value)."""
    try:
        entries = _read()
    except CredentialError:
        return []
    out = []
    for key in entries:
        store, _, account = key.partition(":")
        if account.isdigit():
            out.append({"store": store, "account": int(account), "saved": True})
    return sorted(out, key=lambda e: (e["store"], e["account"]))


def unreadable() -> List[Dict[str, Any]]:
    """[{store, account}] of saved passwords that cannot be decrypted here (saved on another computer / user)."""
    out = []
    try:
        entries = _read()
    except CredentialError:
        return out
    for key, entry in entries.items():
        try:
            secret_store.unprotect(entry["secret"])
        except secret_store.SecretUnavailable:
            store, _, account = key.partition(":")
            if account.isdigit():
                out.append({"store": store, "account": int(account)})
    return out


def saved_values_for_redaction() -> FrozenSet[str]:
    """The saved passwords (decrypted, memory only) so activity_log can mask one that shows up in a log line. Re-read
    only when the file changes. Never raises."""
    path = credentials_file()
    try:
        st = path.stat()
        key: Optional[tuple] = (str(path), st.st_mtime_ns, st.st_size)
    except OSError:
        key = (str(path), None, None)
    if _redaction_cache["key"] == key:
        return _redaction_cache["values"]
    values = set()
    if key[1] is not None:
        try:
            entries = _read()
        except Exception:  # noqa: BLE001
            entries = {}
        for entry in entries.values():
            try:
                values.add(secret_store.unprotect(entry["secret"]))
            except Exception:  # noqa: BLE001
                continue
    _redaction_cache.update(key=key, values=frozenset(values))
    return _redaction_cache["values"]
