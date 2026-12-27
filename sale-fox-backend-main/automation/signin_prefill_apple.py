"""24 Dec 2026 (owner): pre-fill the Apple Store sign-in window so the person only presses Apple's arrow and pastes the
password.

Seen live 24 Dec 2026 09:00-09:15 IST in a throwaway profile (analysis/signin_prefill_2026-12-24/apple/, shots 01-03;
only a dummy e-mail was typed, nothing pressed except the Remember me box):
  * ACCOUNT_PAGES['apple'] (secure7.store.apple.com/in/shop/account/home) redirects a guest to
    /in/shop/signIn/account?ssi=... "Sign in to Apple Store". The form is NOT on the store page: it is the cross-origin
    iframe#aid-auth-widget-iFrame (name aid-auth-widget, title "Sign In to your Apple Account",
    src idmsa.apple.com/appleauth/auth/authorize/signin?...). The store page itself has no input boxes or checkboxes.
  * Inside the iframe: input#account_name_text_field ("Email or Phone Number", autocomplete "username webauthn", has
    the cursor on load), input#password_text_field (in the page but collapsed: its wrapper is 0 px high, the
    div.password parent is aria-hidden=true and the form div#sign_in_form has class 'fed-auth hide-password'),
    the round arrow button#sign-in (aria-label "Continue", disabled until something is typed) and
    input#remember-me with <label for=remember-me> "Remember me" (unticked on a fresh load; shot 01 once showed it
    ticked before the box was focused - not seen again). There is no other checkbox and no captcha on this page.
  * Typing the e-mail enabled the arrow and sent no sign-in request (only Apple's own log and passkey-challenge
    calls that also run on load). Ticking Remember me sent no request.
  * Apple's widget code (identity widget 8.0.15, saved under raw/js): the arrow / Enter in the box runs
    _callAuthFederate = POST /appleauth/auth/federate {accountName, rememberMe}; then, depending on the account's
    answer and the store's widget settings, it either shows the password box (+ POST /auth/signin/init), routes to a
    verification flow, or runs autoGenerateEmailOTP -> POST /appleauth/auth/otp/generate, which e-mails a code.
    So the arrow MAY send a code: prefill() never presses it (nor Enter) and returns 'needs_next'.

prefill() types the Apple ID in the iframe box, ticks Apple's own "Remember me" (a sign-in option; nothing else is ever
ticked), and leaves the cursor in the box. If the password box is already showing (one-step form, or the person
pressed the arrow) it types / keeps the Apple ID and puts the cursor in the password box. It never clicks a button or
link, never sends Enter, never types a password or code, never touches a captcha."""
from __future__ import annotations

import re
import time
from typing import Any, Dict, Optional, Tuple

try:  # the app's CAPTCHA detector (never solves anything); optional so the module imports on its own
    import captcha_guard
except Exception:  # noqa: BLE001
    captcha_guard = None

STORE = "apple"
STEPS = ("password_ready", "needs_next", "otp_only", "captcha", "page_changed", "bad_login")
FRAME_CSS = ("iframe#aid-auth-widget-iFrame, iframe[name='aid-auth-widget'], iframe[src*='idmsa.apple.com'], "
             "iframe[src*='appleauth']")
ID_BOX = "account_name_text_field"
PASSWORD_BOX = "password_text_field"
SETTLE_S = 1.2           # wait after Apple's box first appears before typing (keys were dropped on a slow load)
REMEMBER_WORDS = re.compile(r"^(remember me|keep me signed in)$", re.I)

_STATE_JS = r"""
const vis = e => { if (!e) return false; const r = e.getBoundingClientRect(); const s = getComputedStyle(e);
  return r.width > 0 && r.height > 0 && s.visibility !== 'hidden' && s.display !== 'none'; };
const norm = s => (s || '').replace(/\s+/g, ' ').trim();
const acct = document.getElementById('account_name_text_field');
const pwd = document.getElementById('password_text_field');
// the password box counts as shown only when nothing collapses it (Apple: 0 px wrapper, aria-hidden parent, hide-password)
let pwdShown = vis(pwd) && !pwd.closest('[aria-hidden="true"]') && !pwd.closest('.hide-password');
if (pwdShown) { for (let n = pwd.parentElement; n && n !== document.body; n = n.parentElement) {
  if (n.getBoundingClientRect().height < 4 && getComputedStyle(n).overflow !== 'visible') { pwdShown = false; break; } } }
const code = [...document.querySelectorAll('input')].filter(vis).find(e =>
  /security-code|one-time-code|verification|char\d/i.test((e.className || '') + ' ' + (e.id || '') + ' ' +
  (e.getAttribute('autocomplete') || '') + ' ' + (e.getAttribute('aria-label') || '')));
const btn = document.getElementById('sign-in');
let captcha = '';
for (const e of document.querySelectorAll('iframe[src*="captcha" i], iframe[title*="captcha" i], img[src*="captcha" i], [id*="captcha" i]')) {
  const r = e.getBoundingClientRect(); if (vis(e) && r.width > 100 && r.height > 50) captcha = 'captcha box';
}
return {url: location.href, widget: !!acct || !!code, acct: vis(acct), acct_value: acct ? acct.value : '',
        acct_disabled: !!(acct && acct.disabled), pwd: pwdShown, pwd_value_len: pwd ? pwd.value.length : 0,
        code: !!code, arrow: btn ? norm(btn.getAttribute('aria-label') || btn.innerText) : '', captcha: captcha,
        words: norm((document.title || '') + ' | ' + (document.body ? document.body.innerText : '')).slice(0, 400)};
"""

# Apple's own "Remember me" (or "Keep me signed in") box only: matched by its label words, ticked only when unticked
# (a click toggles), cursor left where it was. Returns 'ticked' / 'already' / 'not ticked' / 'none'.
_REMEMBER_JS = r"""
const rx = /^(remember me|keep me signed in)$/i;
const norm = s => (s || '').replace(/\s+/g, ' ').trim();
const was = document.activeElement;
for (const box of document.querySelectorAll('input[type=checkbox]')) {
  const lab = (box.id && document.querySelector('label[for="' + CSS.escape(box.id) + '"]')) || box.closest('label');
  const words = norm(lab ? lab.innerText : (box.parentElement ? box.parentElement.innerText : ''));
  if (!rx.test(words)) continue;
  if (box.checked) return 'already';
  box.click();
  if (was && was !== box && was.focus) was.focus();
  return box.checked ? 'ticked' : 'not ticked';
}
return 'none';"""


def normalise_login(login: str) -> Tuple[str, str]:
    """('email', address) or ('phone', '+91' + 10 digits) or ('', reason). Apple's box takes either; a phone number
    gets +91 in front because the box has no country selector (unverified with a real phone Apple ID)."""
    s = (login or "").strip()
    if not s or any(c in s for c in "\r\n\t"):
        return "", "login is empty or has line breaks"
    if "@" in s:
        return ("email", s) if re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", s) else ("", "login does not look like an email")
    digits = re.sub(r"[\s\-().]", "", s)
    if digits.startswith("+"):
        if not digits.startswith("+91"):
            return "", "login has a non-India country code"
        digits = digits[3:]
    if not digits.isdigit():
        return "", "login is not a phone number or email"
    if len(digits) == 12 and digits.startswith("91"):
        digits = digits[2:]
    elif len(digits) == 11 and digits.startswith("0"):
        digits = digits[1:]
    if len(digits) != 10:
        return "", f"phone number has {len(digits)} digits, expected 10"
    return "phone", "+91" + digits


def _same(value: str, ident: str) -> bool:
    """The box shows the login (Apple IDs ignore case; Apple may space out a phone number)."""
    clean = lambda v: re.sub(r"[\s\-()]", "", v or "").lower()
    return clean(value) == clean(ident)


def _state_here(driver) -> Dict[str, Any]:
    try:
        st = driver.execute_script(_STATE_JS) or {}
    except Exception:  # noqa: BLE001
        return {}
    if not st.get("captcha") and captcha_guard is not None:
        st["captcha"] = captcha_guard.captcha_visible(driver)
    return st


def _enter_widget(driver) -> Tuple[Dict[str, Any], bool]:
    """Find Apple's sign-in form: the top document (idmsa full page) or the store page's idmsa iframe. Leaves the driver
    inside the document that holds it. Returns (state, in_frame)."""
    try:
        driver.switch_to.default_content()
    except Exception:  # noqa: BLE001
        pass
    top = _state_here(driver)
    if top.get("captcha") or top.get("widget"):
        return top, False
    for fr in driver.find_elements("css selector", FRAME_CSS):
        try:
            driver.switch_to.frame(fr)
        except Exception:  # noqa: BLE001
            continue
        st = _state_here(driver)
        if st.get("widget") or st.get("captcha"):
            return st, True
        driver.switch_to.default_content()
    return top, False


def _box(driver, box_id: str):
    found = driver.find_elements("id", box_id)
    return found[0] if found else None


def _focus(driver, el) -> bool:
    """Put the cursor in an input box without clicking. True when it has focus."""
    if (el.tag_name or "").lower() != "input" or (el.get_attribute("type") or "text").lower() not in (
            "text", "email", "tel", "password"):
        raise PermissionError("refused to focus a non-input element as a box")
    driver.execute_script("arguments[0].focus();", el)
    return bool(driver.execute_script("return document.activeElement === arguments[0]", el))


_SET_VALUE_JS = r"""
const e = arguments[0];
Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value').set.call(e, arguments[1]);
e.dispatchEvent(new Event('input', {bubbles: true})); e.dispatchEvent(new Event('change', {bubbles: true}));
e.dispatchEvent(new KeyboardEvent('keyup', {bubbles: true, key: 'Unidentified'}));"""


def _type_id(driver, text: str, attempts: int = 3) -> Tuple[str, str]:
    """Replace the Apple ID box's text with `text`. Never sends Enter. Returns (box value afterwards, how).
    how: 'keys' (key presses), 'insert' (Chrome's text insertion into the focused box) or 'set' (value + input event).
    24 Dec live: when the window is covered / not visible (document.visibilityState 'hidden') Chrome dropped every key
    press into the idmsa frame, while text insertion and a value set + input event both reached Apple's form (its
    arrow became enabled and the form showed 'account-name-entered'). Retries when the widget re-draws the box."""
    if any(c in text for c in "\r\n"):
        raise ValueError("refusing to type a line break")

    def read() -> str:
        again = _box(driver, ID_BOX)
        return (again.get_attribute("value") or "") if again is not None else ""

    value = ""
    for _ in range(attempts):
        el = _box(driver, ID_BOX)
        if el is None:
            time.sleep(0.6)
            continue
        for how in ("keys", "insert", "set"):
            try:
                _focus(driver, el)
                if el.get_attribute("value"):
                    driver.execute_script(_SET_VALUE_JS, el, "")
                if how == "keys":
                    el.send_keys(text)
                elif how == "insert":
                    driver.execute_cdp_cmd("Input.insertText", {"text": text})
                else:
                    driver.execute_script(_SET_VALUE_JS, el, text)
                time.sleep(0.5)
                value = read()
            except Exception:  # noqa: BLE001  (stale element / no CDP: try the next way or type again)
                value = ""
            if _same(value, text):
                return value, how
        time.sleep(0.8)
    return value, ""


def _tick_remember(driver) -> str:
    try:
        return str(driver.execute_script(_REMEMBER_JS) or "none")
    except Exception:  # noqa: BLE001
        return "error"


def prefill(driver, login: str, wait_s: float = 25.0) -> Dict[str, Any]:
    """Pre-fill Apple's sign-in (store page with the idmsa iframe, or the idmsa page itself) in the open window.
    Never submits. Returns {ok, step, detail, note, store_words, store, typed, frame, remember, typed_by}; step is one
    of STEPS:
      needs_next     - Apple ID typed (Remember me ticked); the password box appears only after Apple's arrow, which
                       is NOT pressed (it may e-mail a code). The person presses the arrow, then pastes the password.
      password_ready - the password box is showing: Apple ID typed / kept, cursor in the password box
      otp_only       - Apple shows a code page (two-factor / e-mail code); nothing typed
      captcha        - a captcha is on screen; nothing typed
      page_changed   - no Apple sign-in form found in time (already signed in, or the page changed)
      bad_login      - the account's login is not a usable e-mail / phone number; nothing typed
    The driver is left on the top document (the cursor stays in the iframe's box)."""
    kind, ident = normalise_login(login)
    typed, in_frame, remember, how = "", False, "", ""

    def out(ok: bool, step: str, detail: str, note: str = "", words: str = "") -> Dict[str, Any]:
        try:
            driver.switch_to.default_content()
        except Exception:  # noqa: BLE001
            pass
        return {"ok": ok, "step": step, "detail": detail, "note": note or detail, "store_words": words,
                "store": STORE, "typed": typed, "frame": in_frame, "remember": remember,
                "typed_by": how}

    if not kind:
        return out(False, "bad_login", ident)
    end = time.time() + max(0.0, wait_s)
    st: Dict[str, Any] = {}
    while True:
        try:
            st, in_frame = _enter_widget(driver)
        except Exception as exc:  # noqa: BLE001  (window closed)
            return out(False, "page_changed", f"The window is not reachable ({type(exc).__name__}).")
        if st.get("captcha"):
            return out(False, "captcha", f"Apple shows a captcha ({st['captcha']}); solve it in the window, then sign in.",
                       "Apple shows a robot check; solve it, then type the Apple ID and password", st.get("words", ""))
        if st.get("code") and not st.get("acct"):
            return out(False, "otp_only", "Apple shows a code page (two-factor / e-mail code). Nothing typed.",
                       "Apple is asking for a code; type the code Apple sent", st.get("words", ""))
        if st.get("acct") and not st.get("acct_disabled"):
            # 24 Dec live: keys typed the moment the box first appeared (slow first load) were dropped; let the
            # widget settle, then read it again
            time.sleep(SETTLE_S)
            st, in_frame = _enter_widget(driver)
            if st.get("acct") and not st.get("acct_disabled"):
                break
        if time.time() >= end:
            why = ("no Apple sign-in form: the window may already be signed in" if not st.get("widget")
                   else "Apple's Apple ID box did not become usable")
            return out(False, "page_changed", f"{why} (url {str(st.get('url', ''))[:90]}).", words=st.get("words", ""))
        time.sleep(0.6)

    where = " (store page's Apple ID frame)" if in_frame else ""
    how = "kept"
    if _same(st.get("acct_value", ""), ident):
        _focus(driver, _box(driver, ID_BOX))
        value = st.get("acct_value", "")
    else:
        typed = ident
        value, how = _type_id(driver, ident)
    if not _same(value, ident):
        return out(False, "page_changed", f"the Apple ID box shows '{value}' instead of the login.",
                   words=st.get("words", ""))
    remember = _tick_remember(driver)
    st2 = _state_here(driver)
    if st2.get("captcha"):
        return out(False, "captcha", f"Apple shows a captcha ({st2['captcha']}) after the Apple ID was typed.",
                   "Apple ID filled in; solve the robot check, then sign in", st2.get("words", ""))
    kept = ", Remember me ticked" if remember in ("ticked", "already") else ""
    if st2.get("pwd"):
        pw = _box(driver, PASSWORD_BOX)
        if pw is None or not _focus(driver, pw):
            return out(False, "page_changed", "the Apple ID is typed but the password box did not take the cursor.",
                       words=st2.get("words", ""))
        return out(True, "password_ready", f"Apple ID {ident} typed{kept}, cursor in Apple's password box{where}. "
                   "Paste the password and press the arrow yourself.",
                   f"Apple ID filled in{kept}; paste the password, then press Apple's arrow", st2.get("words", ""))
    box = _box(driver, ID_BOX)
    if box is not None:
        _focus(driver, box)
    return out(True, "needs_next", f"Apple ID {ident} typed{kept}{where}. Apple shows the password box only after its "
               f"arrow ('{st2.get('arrow') or 'Continue'}'); the arrow was NOT pressed (for some accounts Apple e-mails a "
               "code at that step).",
               f"Apple ID filled in{kept}; press Apple's arrow (Continue), then paste the password", st2.get("words", ""))
