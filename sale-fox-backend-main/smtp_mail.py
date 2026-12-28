"""One way to send the app's alert e-mails (price drops, order updates, the dashboard's test e-mail).

Settings come from the environment (account_setup.save_email writes them to <data root>/settings/mail.env and
load_saved_settings() makes them live at start): AUTOMATION_NOTIFICATION_EMAIL (recipient), SMTP_HOST, SMTP_PORT
(default 587), SMTP_USER, SMTP_PASS.

28 Dec 2026 (price-alert spec audit):
- port 465 uses SSL from the first byte (SMTP_SSL); any other port upgrades with STARTTLS. Both verify the server's
  certificate (system roots + certifi when installed); before this STARTTLS ran without a certificate check and port
  465 could not work at all.
- the login is never sent in clear text: a server without STARTTLS is refused, except a server on this computer
  (localhost / 127.x / ::1, e.g. a local relay or the tests' fake server), where nothing crosses the network.
- error text never contains the SMTP password (safe_error), so logs and the dashboard can show it.
"""
from __future__ import annotations

import ipaddress
import os
import smtplib
import ssl
from email.message import Message
from typing import Dict, Optional

TIMEOUT_S = 10


class MailError(RuntimeError):
    """Sending failed; the message is safe to log or show (no password in it)."""


def settings() -> Optional[Dict[str, str]]:
    """The configured e-mail settings, or None when any required value is missing."""
    values = {
        "to": os.environ.get("AUTOMATION_NOTIFICATION_EMAIL", "").strip(),
        "host": (os.environ.get("SMTP_HOST") or "").strip(),
        "port": (os.environ.get("SMTP_PORT") or "587").strip(),
        "user": (os.environ.get("SMTP_USER") or "").strip(),
        "password": os.environ.get("SMTP_PASS") or "",
    }
    if not (values["to"] and values["host"] and values["user"] and values["password"]):
        return None
    return values


def configured() -> bool:
    return settings() is not None


def masked_recipient() -> str:
    to = os.environ.get("AUTOMATION_NOTIFICATION_EMAIL", "").strip()
    return (to[:2] + "***" + to[to.find("@"):]) if "@" in to else ""


def is_local_host(host: str) -> bool:
    host = str(host or "").strip().strip("[]").lower()
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def _tls_context() -> ssl.SSLContext:
    context = ssl.create_default_context()
    try:  # Windows' root list can miss a CA that a fresh machine has not fetched yet; certifi ships with requests
        import certifi
        context.load_verify_locations(certifi.where())
    except (ImportError, OSError):
        pass
    return context


def safe_error(exc: BaseException, password: str = "") -> str:
    text = f"{type(exc).__name__}: {exc}"
    if password:
        text = text.replace(password, "***")
    return text[:300]


def send(msg: Message) -> None:
    """Send one message to the configured recipient. Raises MailError (password-free text) on any problem."""
    cfg = settings()
    if cfg is None:
        raise MailError("Notification email is not configured.")
    password = cfg["password"]
    try:
        port = int(cfg["port"])
    except ValueError:
        raise MailError("SMTP_PORT must be a number (587 or 465).")
    if not msg.get("From"):
        msg["From"] = cfg["user"]
    if not msg.get("To"):
        msg["To"] = cfg["to"]
    try:
        if port == 465:
            server = smtplib.SMTP_SSL(cfg["host"], port, timeout=TIMEOUT_S, context=_tls_context())
        else:
            server = smtplib.SMTP(cfg["host"], port, timeout=TIMEOUT_S)
        with server as conn:
            conn.ehlo()
            if port != 465:
                if conn.has_extn("starttls"):
                    conn.starttls(context=_tls_context())
                    conn.ehlo()
                elif not is_local_host(cfg["host"]):
                    raise MailError(f"{cfg['host']} does not offer an encrypted connection (STARTTLS); the password "
                                    "was not sent. Use port 587 (STARTTLS) or 465 (SSL).")
            conn.login(cfg["user"], password)
            conn.send_message(msg)
    except MailError:
        raise
    except Exception as exc:  # noqa: BLE001 - any SMTP / network / TLS problem
        raise MailError(safe_error(exc, password)) from None
