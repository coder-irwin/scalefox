"""Read store OTPs from a rediffmail inbox, so Flipkart logins on the rediffmail IDs need no one to copy codes.

Setup (once per ID, done by a person): Account Setup -> open the mailbox -> log in to rediffmail with "Keep me signed in".
That session lives in <data root>/chrome-profiles/mailbox/<id>; this module re-uses it (no password is ever typed
by the software). Verified 6 Dec 2026 on user02@rediffmail.com: the inbox list shows rows like
    "Flipkart . com | 25/11/2026 10:37 PM | Flipkart Account - 226464 is your verification code for secure access"
and today's rows show only the time ("06:54 PM"). Only codes received AFTER the request are used.
"""

from __future__ import annotations

import json
import logging
import os
import re
import subprocess
import threading
import time
import urllib.request
import zlib
from datetime import datetime, timedelta
from pathlib import Path
from typing import List, Optional, Tuple

import app_paths
import oscompat

try:
    import chrome_session
except ImportError:  # automation/ not on sys.path yet (this module imported on its own)
    import sys as _sys
    _sys.path.insert(0, str(Path(__file__).resolve().parent / "automation"))
    import chrome_session

logger = logging.getLogger("otp-mailbox")
INBOX_URL = "https://mail.rediff.com/cgi-bin/login.cgi"
CODE_RE = {"flipkart": re.compile(r"(\d{6}) is your verification code", re.I)}
DATE_RE = re.compile(r"^(?:(\d{1,2})/(\d{1,2})/(\d{4})\s+)?(\d{1,2}):(\d{2})\s*([AP]M)$", re.I)


def profile_dir(mail_id: str) -> Path:
    return app_paths.mailbox_profile_root() / mail_id.strip().lower().replace("@", "_at_")


PORTS_FILE = app_paths.env_path("SALEFOX_MAILBOX_PORTS", "mailbox", "mailbox_ports.json")
# 28 Dec 2026 (step-15 fix): was a fixed 14100, inside the range another install / the owner's live app uses. Now above
# every store port of THIS install's own port block (chrome_session.BASE_PORT + 4700; 14100 with the legacy base 9400).
MAILBOX_BASE_PORT = chrome_session.BASE_PORT + chrome_session.MAILBOX_PORT_OFFSET
_ports_lock = threading.Lock()


def port(mail_id: str) -> int:
    """A fixed DevTools port per mailbox. The old hash (9700 + crc32 % 90) gave two mailboxes the same port
    (user07/user04 9722, user08/user06 9773, ...): one inbox window then answered for another (12-13 Dec 2026)."""
    key = mail_id.strip().lower()
    with _ports_lock:
        try:
            ports = json.loads(PORTS_FILE.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            ports = {}
        if key not in ports:
            used = set(ports.values())
            p = MAILBOX_BASE_PORT
            while p in used:
                p += 1
            ports[key] = p
            PORTS_FILE.parent.mkdir(parents=True, exist_ok=True)
            PORTS_FILE.write_text(json.dumps(ports, indent=1, sort_keys=True), encoding="utf-8")
        return int(ports[key])


def has_mailbox(mail_id: str) -> bool:
    """A mailbox profile exists (someone logged in once from Account Setup)."""
    return (profile_dir(mail_id) / "Default").exists()


def _alive(p: int) -> bool:
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{p}/json/version", timeout=1.5):
            return True
    except Exception:
        return False


def open_port(mail_id: str) -> Optional[int]:
    """28 Dec 2026 (step-15 fix): the DevTools port of THIS data root's own Chrome on this mailbox profile (its command
    line names the profile folder and the port; it answers there), else None. A Chrome of another install / program on
    the mailbox's port is never used."""
    return chrome_session.own_devtools_port(profile_dir(mail_id))


def launch_port(mail_id: str) -> int:
    """Port for a NEW Chrome on this mailbox profile: its assigned port when free, else a free one (never a busy one)."""
    return chrome_session.launch_port(port(mail_id), log=logger.warning)


def parse_inbox(text: str, store: str = "flipkart", now: Optional[datetime] = None) -> List[Tuple[datetime, str]]:
    """(received_at, code) for every OTP row in the inbox list text, newest first as listed."""
    now = now or datetime.now()
    lines = [line.strip() for line in (text or "").split("\n") if line.strip()]
    found = []
    for i, line in enumerate(lines):
        match = CODE_RE[store].search(line)
        if not match:
            continue
        for back in range(1, 4):  # the row's date/time sits just above the subject
            if i - back < 0:
                break
            d = DATE_RE.match(lines[i - back])
            if d:
                day, month, year, hour, minute, ampm = d.groups()
                hour = int(hour) % 12 + (12 if ampm.upper() == "PM" else 0)
                base = datetime(int(year), int(month), int(day)) if year else datetime(now.year, now.month, now.day)
                found.append((base.replace(hour=hour, minute=int(minute)), match.group(1)))
                break
    return found


def _chrome_binary() -> str:
    """Google Chrome on this computer (chrome_session.find_chrome_binary: AUTOMATION_CHROME_BINARY, else the standard
    install place on macOS / Windows / Linux)."""
    try:
        import chrome_session
    except ImportError:  # automation/ not on sys.path yet (this module imported on its own)
        import sys
        sys.path.insert(0, str(Path(__file__).resolve().parent / "automation"))
        import chrome_session
    return chrome_session.find_chrome_binary()


def _driver(mail_id: str):
    p = open_port(mail_id)
    if p is None:  # start the mailbox profile in the background (session from the one-time login)
        p = launch_port(mail_id)
        # 18 Dec 2026: mailbox profiles stay PLAIN Chrome on purpose (no mock-keychain / basic password-store flags and never
        # chromedriver, unlike store profiles, see chrome_session.launch_profile_cmd): the Rediff login was saved by plain
        # Chrome, so mixing launch kinds would make it unreadable. test_keep_signed_in checks both.
        subprocess.Popen([_chrome_binary(), f"--user-data-dir={profile_dir(mail_id)}",
                          f"--remote-debugging-port={p}", "--headless=new", "--window-size=1440,900",
                          "--no-first-run", "--no-default-browser-check", INBOX_URL],
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         **oscompat.detached_kwargs())  # outlives the server (setsid / Windows DETACHED_PROCESS)
        for _ in range(30):
            time.sleep(0.5)
            if chrome_session.owns_port(p, profile_dir(mail_id)):
                break
    if not chrome_session.owns_port(p, profile_dir(mail_id)):  # never send a request to a Chrome that is not ours
        raise RuntimeError(f"The {mail_id} mailbox window did not open (port {p} is not this app's Chrome).")
    try:  # the mailbox window may have been closed (Chrome still running): open an inbox tab first
        import json as _json
        with urllib.request.urlopen(f"http://127.0.0.1:{p}/json/list", timeout=2) as response:
            pages = [t for t in _json.loads(response.read() or b"[]") if t.get("type") == "page"]
        if not pages:
            urllib.request.urlopen(urllib.request.Request(f"http://127.0.0.1:{p}/json/new?{INBOX_URL}", method="PUT"), timeout=5)
            time.sleep(2)
    except Exception:
        pass
    driver = _attach_port(p, mail_id)
    if not driver.window_handles:
        driver.switch_to.new_window("window")
    driver.switch_to.window(driver.window_handles[-1])
    return driver


def _attach_port(p: int, mail_id: str):
    """A Selenium session on this mailbox profile's own Chrome on DevTools port p. chromedriver only ATTACHES here
    (debugger_address): it never starts Chrome, so the mailbox profile stays the plain Chrome that opened it.
    28 Dec 2026: chrome_session.attach_to_profile refuses (NotOurChrome) a Chrome that is not this profile's."""
    return chrome_session.attach_to_profile(profile_dir(mail_id), p)


def page_targets(p: int) -> List[dict]:
    """The open tabs ('page' targets) of the Chrome on port p, as DevTools lists them; [] when none answers."""
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{p}/json/list", timeout=1.5) as response:
            return [t for t in json.loads(response.read() or b"[]") if t.get("type") == "page"]
    except Exception:
        return []


def attach(mail_id: str):
    """19 Dec 2026 (remote inbox sign-in, app /api/setup/mailbox/live): a driver on the mailbox Chrome that is ALREADY
    running (opened by account_setup.open_mailbox or by _driver), focused on its Rediff tab; None when no Chrome with
    an open tab answers on the mailbox port. Unlike _driver it never starts Chrome and never opens a tab."""
    p = open_port(mail_id)  # 28 Dec 2026: only this data root's own mailbox Chrome
    if p is None:
        return None
    pages = page_targets(p)
    if not pages:  # Chrome still running but its window was closed: attaching to a page-less Chrome hangs
        return None
    driver = _attach_port(p, mail_id)
    handles = list(driver.window_handles or [])
    if not handles:
        return driver
    want = next((t for t in pages if "rediff" in str(t.get("url", "")).lower()), pages[0])
    tid = str(want.get("id") or "")
    handle = next((h for h in handles if tid and (h == tid or h.endswith(tid))), handles[-1])
    driver.switch_to.window(handle)
    return driver


def logged_in_as(driver) -> Optional[str]:
    """Rediffmail's own login cookie (Rl = 'user%40rediffmail.com'), or None."""
    from urllib.parse import unquote
    for cookie in driver.get_cookies():
        if cookie.get("name") == "Rl" and cookie.get("value"):
            return unquote(cookie["value"]).strip().lower()
    return None


def check_identity(driver, mail_id: str) -> None:
    """Refuse an inbox that belongs to another ID (6 Dec 2026: three windows were logged into each other's IDs)."""
    actual = logged_in_as(driver)
    if actual and actual != mail_id.strip().lower():
        raise RuntimeError(f"The {mail_id} mailbox profile is logged in as {actual}; refusing to read its OTPs.")


def fetch_code(mail_id: str, since: datetime, store: str = "flipkart", timeout_s: int = 180) -> Optional[str]:
    """Wait for a NEW OTP email (received at/after `since`, minute precision) and return its code."""
    driver = _driver(mail_id)
    try:  # 28 Dec 2026: the attached chromedriver is always quit (it leaked one process per OTP read)
        return _read_code(driver, mail_id, since, store, timeout_s)
    finally:
        chrome_session.end_session(driver)  # chromedriver stops; the mailbox Chrome and its window keep running


def _read_code(driver, mail_id: str, since: datetime, store: str, timeout_s: int) -> Optional[str]:
    from selenium.webdriver.common.by import By
    floor = since.replace(second=0, microsecond=0) - timedelta(minutes=1)
    deadline = time.time() + timeout_s
    while time.time() < deadline:
        try:
            driver.get(INBOX_URL)  # the kept-signed-in session lands on the inbox
            for _ in range(50):  # the list renders after placeholders: wait until rows (with dates) are there
                time.sleep(0.5)
                if any(DATE_RE.match(line.strip()) for line in driver.find_element(By.TAG_NAME, "body").text.split("\n")):
                    break
            if "login" in driver.current_url.lower() and "container" not in driver.current_url.lower():
                raise RuntimeError(f"The {mail_id} mailbox is not logged in any more; open it from Account Setup and log in again.")
            check_identity(driver, mail_id)
            rows = parse_inbox(driver.find_element(By.TAG_NAME, "body").text, store)
            fresh = [code for received, code in rows if received >= floor]
            if fresh:
                return fresh[0]
        except RuntimeError:
            raise
        except Exception as exc:  # noqa: BLE001 - page still loading; try again
            logger.info("Mailbox read retry: %s", exc)
        time.sleep(5)
    return None
