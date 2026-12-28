"""Encryption at rest for the secrets the app keeps on this computer (28 Dec 2026, owner decision).

What is protected: the saved cards (number, expiry, name, CVV: card_vault.py) and the store sign-in passwords
(credentials.py). OTPs are never stored anywhere.

  protect(plaintext: str) -> str      a self-describing token, e.g. "dpapi:v1:<base64>"
  unprotect(token: str) -> str        the plaintext; raises SecretUnavailable when it cannot be read HERE
  is_protected(value) -> bool         True for a token made by protect() (any scheme / computer)

Schemes (the token's prefix names it, so a token always says how it was made):

  dpapi:v1:     Windows. DPAPI CryptProtectData / CryptUnprotectData (crypt32, via ctypes), current-user scope, with
                a fixed application entropy and CRYPTPROTECT_UI_FORBIDDEN. Windows derives the key from the user's
                logon credentials; the blob carries its own integrity check.
                STRENGTH: only this Windows user on this computer can decrypt (also after a reboot / password change
                done through Windows). A copy of the data folder (backup zip, another computer, another Windows user,
                a restored updater backup on a new PC) cannot decrypt: the app then says "re-enter the card / the
                password". NOT protected against: malware or another program running as the same Windows user while
                the user is logged in (it can call CryptUnprotectData too) - the same limit as every browser's saved
                passwords on Windows.

  keychain:v1:  macOS. A random 256-bit key lives in the user's login Keychain (generic password, service
                KEYCHAIN_SERVICE), written and read with /usr/bin/security (the key is passed on the tool's stdin,
                never on a command line). The data is encrypted with that key (construction below).
                STRENGTH: the key is never in the data folder, so a copy of the data folder alone is useless; the
                login Keychain is encrypted with the user's login password while the user is logged out / the disk
                is read offline. NOT protected against: programs running as the same macOS user while the Keychain
                is unlocked (they can run /usr/bin/security too: the item trusts that tool).
                If the Keychain cannot be used (no GUI session, locked, `security` missing) the key-file scheme
                below is used instead and a warning is logged once.

  keyfile:v1:   Linux (and the macOS fallback; also any run with HOME redirected, e.g. the test runner's sandbox,
                so tests never touch the real Keychain). A random 256-bit key in a file OUTSIDE the data folder:
                $SALEFOX_SECRET_KEY_FILE, else $XDG_CONFIG_HOME/scalefox/secret.key (~/.config/scalefox/secret.key;
                macOS: ~/Library/Application Support/Scalefox/secret.key), folder 0700, file 0600.
                STRENGTH: protects copies of the data folder (backups, a zipped data folder, a log bundle) because the
                key is not in it. NOT protected against anyone who can read this user's home folder (same user, root,
                an unencrypted disk taken out of the computer). It is obfuscation-plus-separation, not a vault.

Construction for keychain/keyfile (standard library only: Python has no AES; requirements.lock pins no crypto
library and adding one is not needed for this threat model):
  master key K: 32 random bytes (secrets.token_bytes).
  enc_key = HMAC-SHA256(K, "scalefox/enc/v1"), mac_key = HMAC-SHA256(K, "scalefox/mac/v1"),
  key_id  = HMAC-SHA256(K, "scalefox/id/v1")[:4] (tells "another key" apart from "tampered").
  nonce: 16 random bytes per token. Keystream block i = HMAC-SHA256(enc_key, nonce || i as 8-byte big-endian);
  ciphertext = framed plaintext XOR keystream (CTR mode with HMAC-SHA256 as the PRF).
  tag = HMAC-SHA256(mac_key, "scalefox-secret-v1" || scheme || key_id || nonce || ciphertext), checked in constant
  time BEFORE anything is decrypted (encrypt-then-MAC).
  This is a textbook PRF-CTR + encrypt-then-MAC composition; it is secure if HMAC-SHA256 is a PRF (the standard
  assumption behind HKDF / TLS 1.2 PRF), with 256-bit keys and a 256-bit tag. It is NOT a NIST-standard AEAD
  (AES-GCM / ChaCha20-Poly1305) and has not been independently reviewed.
Framing (every scheme): version byte 1, the UTF-8 length as 4 bytes, the UTF-8 text, zero padding to a multiple of 32
bytes - the token does not reveal a password's exact length (only its 32-byte bucket).

Never logged: plaintexts, keys and tokens. Exceptions carry a fixed message (no plaintext, no token).
Standard library only.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import logging
import os
import secrets
import subprocess
import sys
import threading
from pathlib import Path
from typing import Any, Optional

logger = logging.getLogger("secret-store")

DPAPI_PREFIX = "dpapi:v1:"
KEYCHAIN_PREFIX = "keychain:v1:"
KEYFILE_PREFIX = "keyfile:v1:"
PREFIXES = (DPAPI_PREFIX, KEYCHAIN_PREFIX, KEYFILE_PREFIX)

KEYCHAIN_SERVICE = "Scalefox data key"
KEYCHAIN_ACCOUNT = "secret_store-v1"
SECURITY_TOOL = "/usr/bin/security"
KEY_FILE_ENV = "SALEFOX_SECRET_KEY_FILE"
BACKEND_ENV = "SALEFOX_SECRET_BACKEND"          # dpapi | keychain | keyfile (tests / support; normally unset)
KEYCHAIN_FILE_ENV = "SALEFOX_SECRET_KEYCHAIN"   # a keychain file instead of the login Keychain (tests)
DPAPI_ENTROPY = b"Scalefox secret_store v1"
_TAG_LABEL = b"scalefox-secret-v1"
_PAD = 32
_MAX_TEXT = 1 << 20  # 1 MB: a cards list is a few KB
_KEY_LEN = 32
_SECURITY_TIMEOUT_S = 20

_lock = threading.RLock()  # never log while holding it (log filters decrypt to mask saved values)
_key_cache: dict = {}
_warned: set = set()


class SecretStoreError(Exception):
    """A secret could not be protected (key unavailable, cannot write the key)."""


class SecretUnavailable(SecretStoreError, ValueError):
    """A token cannot be read here: made on another computer / Windows user, its key is gone, or it was changed."""


def _fail(cls, message: str):
    raise cls(message) from None


# ------------------------------------------------------------------------------------------------- framing
def _frame(text: str) -> bytes:
    data = text.encode("utf-8")
    if len(data) > _MAX_TEXT:
        _fail(SecretStoreError, "The value is too large to protect.")
    body = b"\x01" + len(data).to_bytes(4, "big") + data
    return body + b"\x00" * (-len(body) % _PAD)


def _unframe(body: bytes) -> str:
    if len(body) < 5 or body[0] != 1:
        _fail(SecretUnavailable, "The protected value has an unknown format.")
    n = int.from_bytes(body[1:5], "big")
    if n > len(body) - 5:
        _fail(SecretUnavailable, "The protected value is damaged.")
    try:
        return body[5:5 + n].decode("utf-8")
    except UnicodeDecodeError:
        _fail(SecretUnavailable, "The protected value is damaged.")


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode("ascii")


def _unb64(text: str) -> bytes:
    try:
        return base64.urlsafe_b64decode(text.encode("ascii"))
    except (ValueError, UnicodeEncodeError):
        _fail(SecretUnavailable, "The protected value is damaged.")


# ------------------------------------------------------------------------------------------------- public API
def is_protected(value: Any) -> bool:
    """True when `value` is a token made by protect() (on this or another computer)."""
    return isinstance(value, str) and value.startswith(PREFIXES) and len(value) > len("keyfile:v1:")


def protect(plaintext: str) -> str:
    """Encrypt `plaintext` for this user on this computer; returns a token like 'dpapi:v1:<base64>'."""
    if not isinstance(plaintext, str):
        _fail(TypeError, "protect() takes a str.")
    scheme = backend()
    if scheme == "dpapi":
        return DPAPI_PREFIX + _b64(_dpapi_protect(_frame(plaintext)))
    if scheme == "keychain":
        try:
            key = _keychain_key(create=True)
        except SecretStoreError:
            _warn_once("keychain", "The macOS Keychain could not be used; secrets use the key file instead.")
            key = None
        if key is not None:
            return KEYCHAIN_PREFIX + _b64(_seal(key, KEYCHAIN_PREFIX, _frame(plaintext)))
    return KEYFILE_PREFIX + _b64(_seal(_file_key(create=True), KEYFILE_PREFIX, _frame(plaintext)))


def unprotect(token: str) -> str:
    """The plaintext of a token from protect(). Raises SecretUnavailable when it cannot be read here (another
    computer / user, key missing, changed bytes) - callers say "re-enter it", they never crash."""
    if not is_protected(token):
        _fail(SecretUnavailable, "The value is not a protected secret.")
    if token.startswith(DPAPI_PREFIX):
        if os.name != "nt":
            _fail(SecretUnavailable, "This secret was saved on Windows and can only be read there by the same user.")
        return _unframe(_dpapi_unprotect(_unb64(token[len(DPAPI_PREFIX):])))
    if token.startswith(KEYCHAIN_PREFIX):
        key = _keychain_key(create=False)
        if key is None:
            _fail(SecretUnavailable, "The key for this secret is not in this user's Keychain.")
        return _unframe(_open(key, KEYCHAIN_PREFIX, _unb64(token[len(KEYCHAIN_PREFIX):])))
    key = _file_key(create=False)
    if key is None:
        _fail(SecretUnavailable, "The key file for this secret is missing on this computer.")
    return _unframe(_open(key, KEYFILE_PREFIX, _unb64(token[len(KEYFILE_PREFIX):])))


def backend() -> str:
    """'dpapi' (Windows), 'keychain' (macOS login Keychain) or 'keyfile' (Linux, sandboxed runs, fallback)."""
    forced = os.environ.get(BACKEND_ENV, "").strip().lower()
    if forced in ("dpapi", "keychain", "keyfile"):
        return forced
    if os.name == "nt":
        return "dpapi"
    if sys.platform == "darwin" and not os.environ.get(KEY_FILE_ENV, "").strip() and _home_is_real() \
            and os.path.exists(SECURITY_TOOL):
        return "keychain"
    return "keyfile"


def describe() -> str:
    """One line for the docs / diagnostics (no key material)."""
    return {"dpapi": "Windows DPAPI (this Windows user on this computer)",
            "keychain": "macOS login Keychain key", "keyfile": f"key file {key_file_path()}"}[backend()]


def _home_is_real() -> bool:
    """False when HOME points somewhere else than the user's real home (test sandbox): then the real login Keychain
    is never used."""
    try:
        import pwd
        real = pwd.getpwuid(os.getuid()).pw_dir
    except Exception:  # noqa: BLE001
        return True
    home = os.environ.get("HOME", "")
    try:
        return not home or os.path.realpath(home) == os.path.realpath(real)
    except OSError:
        return False


def _warn_once(key: str, message: str) -> None:
    if key not in _warned:
        _warned.add(key)
        logger.warning(message)


def reset_cache() -> None:
    """Forget cached keys (tests; after the key file / Keychain item was changed)."""
    with _lock:
        _key_cache.clear()


# ------------------------------------------------------------------------------------------------- PRF-CTR + EtM
def _subkeys(master: bytes):
    enc = hmac.new(master, b"scalefox/enc/v1", hashlib.sha256).digest()
    mac = hmac.new(master, b"scalefox/mac/v1", hashlib.sha256).digest()
    kid = hmac.new(master, b"scalefox/id/v1", hashlib.sha256).digest()[:4]
    return enc, mac, kid


def _keystream_xor(enc_key: bytes, nonce: bytes, data: bytes) -> bytes:
    out = bytearray(len(data))
    for block in range(0, (len(data) + 31) // 32):
        ks = hmac.new(enc_key, nonce + block.to_bytes(8, "big"), hashlib.sha256).digest()
        start = block * 32
        chunk = data[start:start + 32]
        out[start:start + len(chunk)] = bytes(a ^ b for a, b in zip(chunk, ks))
    return bytes(out)


def _seal(master: bytes, scheme: str, body: bytes) -> bytes:
    enc, mac, kid = _subkeys(master)
    nonce = secrets.token_bytes(16)
    ct = _keystream_xor(enc, nonce, body)
    tag = hmac.new(mac, _TAG_LABEL + scheme.encode() + kid + nonce + ct, hashlib.sha256).digest()
    return kid + nonce + ct + tag


def _open(master: bytes, scheme: str, blob: bytes) -> bytes:
    if len(blob) < 4 + 16 + 32 + 1:
        _fail(SecretUnavailable, "The protected value is damaged.")
    enc, mac, kid = _subkeys(master)
    got_kid, nonce, ct, tag = blob[:4], blob[4:20], blob[20:-32], blob[-32:]
    if not hmac.compare_digest(got_kid, kid):
        _fail(SecretUnavailable, "This secret was protected with another key (another computer or user).")
    want = hmac.new(mac, _TAG_LABEL + scheme.encode() + kid + nonce + ct, hashlib.sha256).digest()
    if not hmac.compare_digest(tag, want):
        _fail(SecretUnavailable, "The protected value was changed or is damaged.")
    return _keystream_xor(enc, nonce, ct)


# ------------------------------------------------------------------------------------------------- key file
def key_file_path() -> Path:
    explicit = os.environ.get(KEY_FILE_ENV, "").strip()
    if explicit:
        return Path(explicit).expanduser()
    home = Path(os.environ.get("HOME") or os.path.expanduser("~"))
    if sys.platform == "darwin":
        return home / "Library" / "Application Support" / "Scalefox" / "secret.key"
    if os.name == "nt":
        base = os.environ.get("LOCALAPPDATA") or str(home / "AppData" / "Local")
        return Path(base) / "Scalefox" / "secret.key"
    xdg = os.environ.get("XDG_CONFIG_HOME", "").strip()
    return (Path(xdg) if xdg else home / ".config") / "scalefox" / "secret.key"


def _parse_key(text: str) -> Optional[bytes]:
    text = (text or "").strip()
    try:
        key = bytes.fromhex(text)
    except ValueError:
        return None
    return key if len(key) == _KEY_LEN else None


def _file_key(create: bool) -> Optional[bytes]:
    path = key_file_path()
    cache_key = ("file", str(path))
    with _lock:
        if cache_key in _key_cache:
            return _key_cache[cache_key]
        key = _read_key_file(path)
        if key is None and create:
            key = _create_key_file(path)
        if key is not None:
            _key_cache[cache_key] = key
        return key


def _read_key_file(path: Path) -> Optional[bytes]:
    try:
        text = path.read_text(encoding="ascii")
    except (OSError, UnicodeDecodeError):
        return None
    return _parse_key(text)  # None for a damaged file: unprotect() then says the value cannot be read here


def _create_key_file(path: Path) -> bytes:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        if os.name != "nt":
            try:
                os.chmod(path.parent, 0o700)
            except OSError:
                pass
        key = secrets.token_bytes(_KEY_LEN)
        try:
            fd = os.open(str(path), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        except FileExistsError:  # another process made it first (or a damaged file: never overwrite a key)
            existing = _read_key_file(path)
            if existing is None:
                _fail(SecretStoreError, "The secret key file exists but cannot be read.")
            return existing
        with os.fdopen(fd, "w", encoding="ascii") as fh:
            fh.write(key.hex() + "\n")
            fh.flush()
            os.fsync(fh.fileno())
    except OSError:
        _fail(SecretStoreError, "The secret key file could not be created.")
    try:
        import oscompat
        oscompat.restrict_to_current_user(path)
    except Exception:  # noqa: BLE001 - 0600 from the first byte on POSIX already
        pass
    return key


# ------------------------------------------------------------------------------------------------- macOS Keychain
def _security(args: list, stdin: Optional[str] = None) -> subprocess.CompletedProcess:
    return subprocess.run([SECURITY_TOOL, *args], input=stdin, capture_output=True, text=True,
                          timeout=_SECURITY_TIMEOUT_S)


def _keychain_args() -> list:
    kc = os.environ.get(KEYCHAIN_FILE_ENV, "").strip()
    return [kc] if kc else []


def _keychain_key(create: bool) -> Optional[bytes]:
    cache_key = ("keychain", os.environ.get(KEYCHAIN_FILE_ENV, ""))
    with _lock:
        if cache_key in _key_cache:
            return _key_cache[cache_key]
        key = _keychain_read()
        if key is None and create:
            key = _keychain_create()
        if key is not None:
            _key_cache[cache_key] = key
        return key


def _keychain_read() -> Optional[bytes]:
    try:
        proc = _security(["find-generic-password", "-s", KEYCHAIN_SERVICE, "-a", KEYCHAIN_ACCOUNT, "-w",
                          *_keychain_args()])
    except (OSError, subprocess.SubprocessError):
        return None
    if proc.returncode != 0:
        return None
    return _parse_key(proc.stdout)


def _keychain_create() -> bytes:
    key = secrets.token_bytes(_KEY_LEN)
    kc = _keychain_args()
    target = (' "' + kc[0].replace("\\", "\\\\").replace('"', '\\"') + '"') if kc else ""
    # `security -i` reads the command from stdin: the key never appears on a command line (ps)
    command = (f'add-generic-password -s "{KEYCHAIN_SERVICE}" -a "{KEYCHAIN_ACCOUNT}" '
               f'-l "{KEYCHAIN_SERVICE}" -D "application key" -w {key.hex()}{target}\n')
    try:
        proc = _security(["-i"], stdin=command)
    except (OSError, subprocess.SubprocessError):
        _fail(SecretStoreError, "The macOS Keychain could not be used.")
    if proc.returncode != 0 or "error" in (proc.stderr or "").lower():
        # another process may have added it meanwhile: use theirs
        again = _keychain_read()
        if again is not None:
            return again
        _fail(SecretStoreError, "The macOS Keychain could not be used.")
    stored = _keychain_read()
    if stored is None:
        _fail(SecretStoreError, "The macOS Keychain did not keep the key.")
    return stored


# ------------------------------------------------------------------------------------------------- Windows DPAPI
CRYPTPROTECT_UI_FORBIDDEN = 0x1


def _dpapi():
    import ctypes
    from ctypes import wintypes

    class DATA_BLOB(ctypes.Structure):
        _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]

    crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    crypt32.CryptProtectData.argtypes = [ctypes.POINTER(DATA_BLOB), wintypes.LPCWSTR, ctypes.POINTER(DATA_BLOB),
                                         ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(DATA_BLOB)]
    crypt32.CryptProtectData.restype = wintypes.BOOL
    crypt32.CryptUnprotectData.argtypes = [ctypes.POINTER(DATA_BLOB), ctypes.POINTER(wintypes.LPWSTR),
                                           ctypes.POINTER(DATA_BLOB), ctypes.c_void_p, ctypes.c_void_p,
                                           wintypes.DWORD, ctypes.POINTER(DATA_BLOB)]
    crypt32.CryptUnprotectData.restype = wintypes.BOOL
    kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    kernel32.LocalFree.restype = ctypes.c_void_p
    return ctypes, DATA_BLOB, crypt32, kernel32


def _blob(ctypes, DATA_BLOB, data: bytes):
    buf = ctypes.create_string_buffer(data, len(data))
    return DATA_BLOB(len(data), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char))), buf


def _dpapi_protect(data: bytes, entropy: bytes = DPAPI_ENTROPY) -> bytes:
    if os.name != "nt":
        _fail(SecretStoreError, "DPAPI is only available on Windows.")
    ctypes, DATA_BLOB, crypt32, kernel32 = _dpapi()
    blob_in, _keep1 = _blob(ctypes, DATA_BLOB, data)
    blob_ent, _keep2 = _blob(ctypes, DATA_BLOB, entropy)
    blob_out = DATA_BLOB()
    ok = crypt32.CryptProtectData(ctypes.byref(blob_in), "Scalefox", ctypes.byref(blob_ent), None, None,
                                  CRYPTPROTECT_UI_FORBIDDEN, ctypes.byref(blob_out))
    if not ok:
        _fail(SecretStoreError, f"Windows could not protect the value (DPAPI error {ctypes.get_last_error()}).")
    try:
        return ctypes.string_at(blob_out.pbData, blob_out.cbData)
    finally:
        kernel32.LocalFree(ctypes.cast(blob_out.pbData, ctypes.c_void_p))


def _dpapi_unprotect(data: bytes, entropy: bytes = DPAPI_ENTROPY) -> bytes:
    ctypes, DATA_BLOB, crypt32, kernel32 = _dpapi()
    blob_in, _keep1 = _blob(ctypes, DATA_BLOB, data)
    blob_ent, _keep2 = _blob(ctypes, DATA_BLOB, entropy)
    blob_out = DATA_BLOB()
    ok = crypt32.CryptUnprotectData(ctypes.byref(blob_in), None, ctypes.byref(blob_ent), None, None,
                                    CRYPTPROTECT_UI_FORBIDDEN, ctypes.byref(blob_out))
    if not ok:
        _fail(SecretUnavailable, "This secret was saved by another Windows user or on another computer, or it "
                                 "was changed; it cannot be read here.")
    try:
        return ctypes.string_at(blob_out.pbData, blob_out.cbData)
    finally:
        kernel32.LocalFree(ctypes.cast(blob_out.pbData, ctypes.c_void_p))
