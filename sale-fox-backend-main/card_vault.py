"""The ONE reader / writer of the saved-cards file (28 Dec 2026: cards encrypted at rest, owner decision).

The app keeps the whole card (number, expiry, name on card, CVV) so it can fill the store's payment form; only the bank
OTP is typed by the person. On disk the card is encrypted with secret_store (Windows DPAPI for this user / macOS
Keychain key / Linux key file - see secret_store's docstring for what each one protects against).

File format (cards/cards.local.json, 0600 / this Windows user only):
  {"format": "scalefox-cards", "version": 2,
   "cards": [{"label": "...", "last4": "1234", "brand": "Visa", "bank": "", "emi": false, "test": false,
              "saved_on": {...}, "secret": "dpapi:v1:..."}]}
  Only the SUMMARY_KEYS are readable without the key (what the dashboard shows anyway: name of the card, last 4,
  network); the full card (every field, also number / expiry / name / CVV) is inside "secret" and is what a read
  returns (exactly as saved; the secret is integrity-checked, the summary is not). The summary is used only for a card
  that cannot be decrypted here.

Old files (a plain JSON list, every version before this one) are read as they are and re-written encrypted on the
first read (migrate=True, the default), atomically: the encrypted file is written to <name>.tmp, read back and
compared, then renamed over the old one. The file's own backups (<name>.bak-*) that are still plain JSON are
re-written encrypted the same way and a stray <name>.tmp is deleted, so no plain-text copy is left in the cards folder.
(The bytes the old file used on disk are not wiped: SSDs / file systems keep them until reused - say so, don't claim
more.) The repository's dummy_cards.json (published test numbers only) is never rewritten.
Not touched: copies outside the cards folder, e.g. the updater's backups made BEFORE this version first ran
(<data root>/backups/<stamp>/data/cards/...): they are the roll-back copy for the previous version, which can only read
the plain format; they age out after 5 further updates (updater KEEP_BACKUPS).

A card that cannot be decrypted here (file restored on another computer / Windows user, key gone, file changed) is
returned with only its summary plus "unreadable": True - never a crash. The dashboard says "re-enter the card";
payment treats it like a last-4-only card (the card saved on the store account, if any). Its opaque token is kept on
re-save (LOCKED_KEY) so the original computer can still read it.

In memory the cards are plain dicts (MaskedCard: repr / str show only the last 4) for the payment code; nothing here
logs a card field.
"""
from __future__ import annotations

import json
import logging
import os
import re
import threading
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

import secret_store

logger = logging.getLogger("card-vault")

FORMAT = "scalefox-cards"
VERSION = 2
SUMMARY_KEYS = ("label", "last4", "brand", "bank", "emi", "test", "saved_on", "kind")  # kind: credit / debit (31 Dec 2026)
LOCKED_KEY = "_locked_secret"      # an unreadable card's token, carried through a re-save untouched
UNREADABLE_KEY = "unreadable"
BACKEND_DIR = Path(__file__).resolve().parent
BUNDLED_TEST_CARDS = BACKEND_DIR / "dummy_cards.json"
REENTER_NOTICE = ("was saved on another computer or Windows user (or its key is gone) and cannot be read here: "
                  "re-enter the card's number, expiry and CVV.")

_lock = threading.RLock()


class CardFileError(ValueError):
    """The cards file is not valid JSON / not a cards file."""


class MaskedCard(dict):
    """A card dict whose repr / str never show the number, expiry or CVV (an accidental log line or traceback)."""

    def __repr__(self) -> str:  # pragma: no cover - trivial
        last4 = re.sub(r"\D", "", str(self.get("last4") or self.get("number") or ""))[-4:]
        return f"<card ending {last4 or '????'}>"

    __str__ = __repr__


def _digits(value: Any) -> str:
    return re.sub(r"\D", "", str(value or ""))


def summary(card: Dict[str, Any]) -> Dict[str, Any]:
    """The fields stored readable next to the secret (nothing the dashboard does not already show)."""
    number = _digits(card.get("number"))
    out: Dict[str, Any] = {}
    for key in SUMMARY_KEYS:
        if key == "last4":
            last4 = number[-4:] if number else _digits(card.get("last4"))[-4:]
            if last4:
                out["last4"] = last4
        elif key in card and card[key] not in (None, ""):
            out[key] = card[key]
    return out


def is_envelope(data: Any) -> bool:
    return isinstance(data, dict) and data.get("format") == FORMAT


def _parse(raw: bytes, path: Path) -> Any:
    try:
        data = json.loads(raw.decode("utf-8-sig"))
    except (UnicodeDecodeError, ValueError):
        raise CardFileError(f"The cards file {path.name} is not valid JSON.") from None
    if isinstance(data, list) or is_envelope(data):
        return data
    raise CardFileError(f"The cards file {path.name} must contain a JSON list of cards.")


def _open_envelope(data: Dict[str, Any]) -> List[Dict[str, Any]]:
    out: List[Dict[str, Any]] = []
    for entry in data.get("cards") or []:
        if not isinstance(entry, dict):
            continue
        clear = {k: entry[k] for k in SUMMARY_KEYS if k in entry}
        token = entry.get("secret")
        if not token:
            out.append(clear)
            continue
        try:
            inner = json.loads(secret_store.unprotect(token))
            if not isinstance(inner, dict):
                raise ValueError("not a card")
        except (secret_store.SecretStoreError, ValueError):
            out.append({**clear, UNREADABLE_KEY: True, LOCKED_KEY: token})
            continue
        out.append(inner)  # the full card exactly as saved (the summary is only for an unreadable card)
    return out


def _seal_cards(cards: List[Any]) -> bytes:
    entries = []
    for card in cards:
        if not isinstance(card, dict):
            continue
        card = {k: v for k, v in card.items() if k != UNREADABLE_KEY}
        locked = card.pop(LOCKED_KEY, None)
        clear = summary(card)
        if locked and not _digits(card.get("number")) and secret_store.is_protected(locked):
            entries.append({**clear, "secret": locked})  # still unreadable here: keep the original computer's copy
            continue
        entries.append({**clear, "secret": secret_store.protect(json.dumps(card, ensure_ascii=False,
                                                                           sort_keys=True))})
    doc = {"format": FORMAT, "version": VERSION,
           "note": "Saved cards, encrypted for this user on this computer (Scalefox). Do not edit.", "cards": entries}
    return (json.dumps(doc, indent=2) + "\n").encode("utf-8")


# ------------------------------------------------------------------------------------------------- files
def write_private(path: Path, data: bytes) -> None:
    """Write via a temp file created 0600 (a leftover temp file is removed first), then rename over `path` and
    restrict it to this user (Windows: icacls, after the rename)."""
    import oscompat
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.unlink(missing_ok=True)
    fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "wb") as fh:
        fh.write(data)
        fh.flush()
        os.fsync(fh.fileno())
    oscompat.replace_file(tmp, path)
    oscompat.restrict_to_current_user(path)


def _may_migrate(path: Path) -> bool:
    try:
        return path.resolve() != BUNDLED_TEST_CARDS.resolve()
    except OSError:
        return False


def read_cards(path: Optional[os.PathLike], migrate: bool = True) -> List[Any]:
    """The cards in `path` in plain form (memory only). [] when the file does not exist.
    Raises CardFileError (a ValueError) for a file that is not a cards file; OSError when it cannot be read.
    A plain-JSON (older) file is re-written encrypted on the way (migrate=True), see the module docstring."""
    if not path:
        return []
    path = Path(path)
    if not migrate:  # lock-free: the log redaction filter reads the saved CVVs through here
        try:
            data = _parse(path.read_bytes(), path)
        except FileNotFoundError:
            return []
        return _open_envelope(data) if is_envelope(data) else list(data)
    with _lock:
        try:
            raw = path.read_bytes()
        except FileNotFoundError:
            return []
        data = _parse(raw, path)
        if is_envelope(data):
            return _open_envelope(data)
        if _may_migrate(path):
            _migrate(path, data)
        return list(data)


def write_cards(path: os.PathLike, cards: List[Any]) -> None:
    """Encrypt and save `cards` (atomic, private). Unreadable cards keep their original token."""
    path = Path(path)
    with _lock:
        sealed = _seal_cards(cards)
        write_private(path, sealed)
        _tidy_plain_copies(path)


def _migrate(path: Path, cards: List[Any]) -> None:
    """Plain list -> encrypted file, verified before the plain file is replaced. A failure keeps the old file (logged,
    no card data in the message) so the app keeps working; the next read tries again."""
    try:
        sealed = _seal_cards(cards)
        check = _open_envelope(json.loads(sealed.decode("utf-8")))
        if any(c.get(UNREADABLE_KEY) for c in check) or len(check) != sum(isinstance(c, dict) for c in cards):
            raise secret_store.SecretStoreError("verification failed")
        write_private(path, sealed)
        _tidy_plain_copies(path)
        logger.info("cards file %s is now encrypted (%s)", path.name, secret_store.backend())
    except (secret_store.SecretStoreError, OSError) as exc:
        logger.warning("could not encrypt the cards file %s yet (%s); it stays as it was",
                       path.name, type(exc).__name__)


def _tidy_plain_copies(path: Path) -> None:
    """Backups of this file still in the plain format are re-written encrypted; a stray temp file is deleted."""
    stray = path.with_name(path.name + ".tmp")
    try:
        stray.unlink(missing_ok=True)
    except OSError:
        pass
    for backup in sorted(path.parent.glob(path.name + ".bak-*")):
        try:
            data = _parse(backup.read_bytes(), backup)
        except (OSError, ValueError):
            continue
        if is_envelope(data):
            continue
        try:
            write_private(backup, _seal_cards(data))
        except (secret_store.SecretStoreError, OSError) as exc:
            logger.warning("could not encrypt the card backup %s (%s)", backup.name, type(exc).__name__)


def backup(path: os.PathLike) -> Optional[Path]:
    """Timestamped copy of the (encrypted) cards file, private from its first byte. A plain file is encrypted first,
    so a backup is never a plain copy. Returns the backup path (None when there is nothing to back up)."""
    path = Path(path)
    with _lock:
        if not path.is_file():
            return None
        try:
            data = _parse(path.read_bytes(), path)
        except ValueError:
            data = None
        if isinstance(data, list):
            sealed = _seal_cards(data)  # a plain file must never be copied as it is
        else:
            sealed = path.read_bytes()
        dest = path.with_name(path.name + f".bak-{datetime.now():%Y%m%d-%H%M%S}")
        write_private(dest, sealed)
        return dest


def is_plaintext_file(path: os.PathLike) -> bool:
    """True when `path` is a cards file in the old plain format (diagnostics / tests)."""
    try:
        return isinstance(_parse(Path(path).read_bytes(), Path(path)), list)
    except (OSError, ValueError):
        return False


def configured_path() -> Optional[Path]:
    """The cards file the payment code reads: $AUTOMATION_CARDS_FILE (set by account_setup at start / on save)."""
    env = os.environ.get("AUTOMATION_CARDS_FILE", "").strip()
    return Path(env).expanduser() if env else None
