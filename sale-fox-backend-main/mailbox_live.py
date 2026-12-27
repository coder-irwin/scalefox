"""Remote inbox sign-in (19 Dec 2026, owner): a client using the app through the tunnel link signs in the Rediffmail
inboxes the app reads OTPs from, from the dashboard only. account_setup.open_mailbox opens the inbox window on this Mac
(plain Chrome, DevTools port otp_mailbox.port(login)); this module shows that window and replays clicks / typing into
it, like the checkout live view (app.py /api/automation/<store>/live/*, automation/live_control.py).

- Nothing here starts Chrome or opens a tab: otp_mailbox.attach only attaches chromedriver to the Chrome already on
  the mailbox port, and NotOpen is raised when there is none.
- One attached driver per login is kept and re-used across polls (a new chromedriver per frame would be slow). A
  stale one is dropped by stopping only its chromedriver process: never driver.quit(), and the inbox window is never
  closed here (OTP reading uses it).
- Frames are DevTools captures (unified_automation.quiet_screenshot_b64): no window is brought to the front.
- Typed text (the mailbox password) is never logged; only its length.
"""
from __future__ import annotations

import logging
import threading
from typing import Any, Dict, Optional
from urllib.parse import unquote

import otp_mailbox

logger = logging.getLogger("mailbox-live")
COMMAND_TIMEOUT_S = 20.0  # a hung page answers the poll with an error instead of blocking a request thread
_drivers: Dict[str, Any] = {}
_lock = threading.Lock()


class NotOpen(RuntimeError):
    """No inbox window for this login is open on this computer."""


def _key(login: str) -> str:
    return str(login or "").strip().lower()


def _release(driver) -> None:
    """Stop this session's chromedriver process only; Chrome and the inbox window keep running."""
    try:
        process = getattr(getattr(driver, "service", None), "process", None)
        if process is not None and process.poll() is None:
            process.terminate()
    except Exception:  # noqa: BLE001
        pass


def forget(login: str) -> None:
    with _lock:
        driver = _drivers.pop(_key(login), None)
    if driver is not None:
        _release(driver)


def driver_for(login: str):
    """The attached driver for this inbox (cached), or NotOpen when its window is not open."""
    key = _key(login)
    message = (f"The inbox window for {key} is not open. Press Open inbox first; this view then shows it "
               "and your clicks and typing go to it.")
    with _lock:
        driver = _drivers.get(key)
        if driver is not None:
            if otp_mailbox.open_port(key) is not None:  # 28 Dec 2026: this data root's own inbox Chrome only
                try:
                    driver.current_url  # a closed tab answers with an exception
                    return driver
                except Exception:  # noqa: BLE001
                    pass
            _drivers.pop(key, None)
            _release(driver)
        driver = otp_mailbox.attach(key)
        if driver is None:
            raise NotOpen(message)
        try:
            import chrome_session
            chrome_session.harden_driver(driver, command_s=COMMAND_TIMEOUT_S)
        except Exception:  # noqa: BLE001
            pass
        _drivers[key] = driver
        return driver


def signed_in_as(driver) -> Optional[str]:
    """Rediffmail's login cookie (Rl) of the inbox window: the page's own cookies first (otp_mailbox.logged_in_as),
    then every rediff.com cookie through DevTools (the tab may sit on another rediff host)."""
    try:
        who = otp_mailbox.logged_in_as(driver)
        if who:
            return who
    except Exception:  # noqa: BLE001
        pass
    try:
        data = driver.execute_cdp_cmd("Network.getCookies", {"urls": ["https://mail.rediff.com/", "https://www.rediff.com/"]})
        for cookie in (data or {}).get("cookies") or []:
            if cookie.get("name") == "Rl" and cookie.get("value"):
                return unquote(cookie["value"]).strip().lower()
    except Exception:  # noqa: BLE001
        pass
    return None


def on_login_page(url: str) -> bool:
    """otp_mailbox.fetch_code's rule: a URL with 'login' and without 'container' is Rediff's sign-in page."""
    url = str(url or "").lower()
    return "login" in url and "container" not in url


def state(login: str) -> Dict[str, Any]:
    """{open, url, title, signed_in, signed_in_as, ready, screenshot} of the inbox window; NotOpen when none."""
    key = _key(login)
    driver = driver_for(key)
    from unified_automation import quiet_screenshot_b64
    try:
        url = str(driver.current_url or "")
        title = str(driver.title or "")
        b64 = quiet_screenshot_b64(driver)
    except Exception as exc:  # noqa: BLE001 - the window closed between the check and the capture
        forget(key)
        raise NotOpen(f"The inbox window for {key} closed ({str(exc).splitlines()[0][:120]}). Press Open inbox again.")
    who = signed_in_as(driver)
    signed_in = bool(who == key and not on_login_page(url))
    if signed_in:
        message = f"{key} is signed in. OTPs for this ID are read from this inbox automatically."
    elif who and who != key:
        message = f"This inbox window is signed in as {who}, not {key}. Sign out there and sign in as {key}."
    else:
        message = f"Sign in as {key}: click the password box in the picture, type the password below and press Enter."
    return {"open": True, "login": key, "url": url, "title": title, "signed_in": signed_in, "signed_in_as": who,
            "ready": otp_mailbox.has_mailbox(key), "screenshot": f"data:image/png;base64,{b64}", "message": message}


def click(login: str, x: Any, y: Any, w: Any, h: Any) -> Dict[str, Any]:
    import live_control
    key = _key(login)
    result = live_control.click_at(driver_for(key), x, y, w, h)
    logger.info("Mailbox live view: clicked the %s inbox at (%s, %s)", key, result.get("css_x"), result.get("css_y"))
    return result


def type_text(login: str, text: Any, enter: bool = False) -> Dict[str, Any]:
    import live_control
    key = _key(login)
    result = live_control.type_text(driver_for(key), text, bool(enter))
    # the value itself is never logged (it is the mailbox password)
    logger.info("Mailbox live view: typed %s character(s) into the %s inbox%s", result.get("typed"), key,
                " and pressed Enter" if result.get("enter") else "")
    return result
