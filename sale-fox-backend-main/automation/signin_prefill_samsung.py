"""23 Dec 2026 (owner): pre-fill the Samsung Account sign-in window so the owner only has to paste the password.

Seen live on 23 Dec (throwaway profile, analysis/signin_prefill_2026-12-23/samsung/shots):
- ACCOUNT_PAGES['samsung'] (https://www.samsung.com/in/mypage/) redirects a signed-out profile to
  https://account.samsung.com/iam/oauth2/authorize?...&locale=en-IN, title "Sign in": "One account. Any device. Just for
  you. Sign in to get started", ONE box input#account (name=account, label "Phone number or email", maxlength 50, focused
  on load), "Remember my ID", **Next** (disabled until something is typed), Find ID, Create account, Sign in with
  Google, Sign in with QR code. No country-code selector; no password box on this page. An invisible reCAPTCHA
  Enterprise badge sits bottom-right.
- The password box is on the NEXT page (/sign-in/password). Page source (authorize chunk): Next = POST
  /challenges/credentials then PATCH /challenges/credentials/<key>/id {account} (an ID check with a reCAPTCHA header);
  if the answer lists "password" it routes to /sign-in/password, otherwise to a password-less notice. No code is sent by
  Next; the password page only OFFERS an OTP option when the account has one (nothing sent on load). Enter in the ID box
  also submits the form (onSubmit = Next).
- Pressing Next once in the chromedriver window: the ID check answered with a visible reCAPTCHA "I'm not a robot"
  checkbox (shot 04). Not solved; nothing else pressed.

So prefill() types the number and stops BEFORE Next ('needs_next'): the owner presses Next (and ticks the reCAPTCHA box
if Samsung shows one). If the window is already on the password page, prefill() puts the cursor in the password box.
Never presses Next / Sign in / any OTP control, never sends Enter, never types a password or code, never touches a
captcha."""
import re
import time
from typing import Any, Dict

from selenium.webdriver.common.by import By
from selenium.webdriver.common.keys import Keys

STORE = "samsung"
SIGNIN_HOST = "account.samsung.com"
ID_BOX = "input#account, input[name='account']"
PASSWORD_BOX = "input[type='password']"
CODE_BOX = "input[autocomplete='one-time-code'], input[name*='otp' i], input[name*='code' i]"

_VIS = "const e=arguments[0]; const r=e.getBoundingClientRect(); const s=getComputedStyle(e);" \
       "return r.width>0 && r.height>0 && s.visibility!=='hidden' && s.display!=='none';"

_CAPTCHA_JS = r"""
const vis = e => { let n = e; while (n && n.nodeType === 1) { const s = getComputedStyle(n);
    if (s.display === 'none' || s.visibility === 'hidden' || s.opacity === '0') return false; n = n.parentElement; }
  const r = e.getBoundingClientRect(); return r.width > 0 && r.height > 0; };
return [...document.querySelectorAll('iframe')].some(f => { const src = f.getAttribute('src') || '';
    const big = f.getBoundingClientRect().height > 100;
    return vis(f) && ((/recaptcha/i.test(src) && /size=normal/.test(src)) || (/recaptcha.*bframe/i.test(src) && big)
                      || /geetest|hcaptcha|captcha-delivery/i.test(src)); })
  || [...document.querySelectorAll('img')].some(i => vis(i) && /captcha/i.test(i.getAttribute('src') || ''));"""

_WORDS_JS = "return (document.title + ' | ' + (document.body ? document.body.innerText : '')).replace(/\\s+/g, ' ').trim()" \
            ".slice(0, 400);"


def national_number(login: str) -> str:
    """'+91 90000 00001' / '919000000001' / '09000000001' / '9000000001' -> '9000000001'. E-mails come back as typed."""
    raw = str(login or "").strip()
    if "@" in raw:
        return raw
    digits = re.sub(r"\D", "", raw)
    if len(digits) == 12 and digits.startswith("91"):
        return digits[2:]
    if len(digits) == 11 and digits.startswith("0"):
        return digits[1:]
    return digits


def _result(ok: bool, step: str, detail: str, driver=None) -> Dict[str, Any]:
    words = ""
    if driver is not None:
        try:
            words = driver.execute_script(_WORDS_JS) or ""
        except Exception:  # noqa: BLE001
            pass
    return {"ok": ok, "step": step, "detail": detail, "store_words": words, "store": STORE}


def _visible(driver, css: str):
    for e in driver.find_elements(By.CSS_SELECTOR, css):
        try:
            if driver.execute_script(_VIS, e):
                return e
        except Exception:  # noqa: BLE001  (stale)
            continue
    return None


def _captcha(driver) -> bool:
    try:
        return bool(driver.execute_script(_CAPTCHA_JS))
    except Exception:  # noqa: BLE001
        return False


def _focus(driver, element) -> bool:
    """Put the cursor in a box without clicking (a floating label can sit over it). True when it has focus."""
    driver.execute_script("arguments[0].scrollIntoView({block:'center'}); arguments[0].focus();", element)
    return bool(driver.execute_script("return document.activeElement === arguments[0]", element))


def _type_into(driver, element, text: str) -> str:
    """Replace the box's text with `text` by key presses (React only sees real key events). Never sends Enter."""
    _focus(driver, element)
    old = element.get_attribute("value") or ""
    if old:
        element.send_keys(Keys.END)
        element.send_keys(Keys.BACKSPACE * len(old))
    element.send_keys(text)
    return element.get_attribute("value") or ""


def prefill(driver, login: str, timeout: float = 20.0) -> Dict[str, Any]:
    """Pre-fill the open Samsung sign-in window. Never submits.
    Returns {ok, step, detail, store_words}; step is one of
      'password_ready' - the password page is showing and the cursor is in the password box,
      'needs_next'     - the number is typed in the ID box; the owner presses Next (Samsung asks the password next),
      'otp_only'       - Samsung shows a code-entry page and no password box,
      'captcha'        - a reCAPTCHA / image check is showing (left for the owner),
      'page_changed'   - not the Samsung sign-in page seen on 23 Dec (e.g. already signed in, error page).
    ok is True for 'password_ready' and 'needs_next'."""
    target = national_number(login)
    if not target:
        return _result(False, "page_changed", "No phone number / e-mail saved for this account.", driver)
    end = time.time() + max(0.0, timeout)
    id_box = pw_box = None
    while True:
        try:
            url = driver.current_url or ""
        except Exception as exc:  # noqa: BLE001  (window closed)
            return _result(False, "page_changed", f"The window is not reachable ({type(exc).__name__}).")
        if SIGNIN_HOST in url or url.startswith(("file:", "data:", "http://127.0.0.1", "http://localhost")):
            if _captcha(driver):
                return _result(False, "captcha", "Samsung is showing a reCAPTCHA check; tick it yourself. Nothing was "
                                                 "typed or pressed.", driver)
            pw_box = _visible(driver, PASSWORD_BOX)
            id_box = None if pw_box else _visible(driver, ID_BOX)
            if pw_box or id_box:
                break
            if _visible(driver, CODE_BOX) is not None:
                return _result(False, "otp_only", "Samsung shows a code box and no password box; the code step is "
                                                  "left for you (nothing typed or pressed).", driver)
        if time.time() >= end:
            on = "the Samsung sign-in page" if SIGNIN_HOST in url else url[:120]
            return _result(False, "page_changed", f"No ID or password box on {on} after {timeout:.0f} s "
                                                  "(already signed in, or the page changed).", driver)
        time.sleep(0.5)

    if pw_box is not None:  # already on /sign-in/password (the owner pressed Next, or Samsung remembered the ID)
        if not _focus(driver, pw_box):
            return _result(False, "page_changed", "The password box is showing but would not take the cursor.", driver)
        return _result(True, "password_ready", "Samsung's password page is open; the cursor is in the password box. "
                                               "Paste the password and press Sign in yourself.", driver)

    # ID page: type the number, leave Next for the owner
    value = (id_box.get_attribute("value") or "").strip()
    if value != target:
        value = _type_into(driver, id_box, target)
    else:
        _focus(driver, id_box)
    if value != target:
        return _result(False, "page_changed", f"Typed '{target}' but the ID box shows '{value}'.", driver)
    if _captcha(driver):
        return _result(False, "captcha", f"Number {target} typed; Samsung is showing a reCAPTCHA check - tick it "
                                         "yourself, then press Next.", driver)
    return _result(True, "needs_next", f"Number {target} is typed in Samsung's 'Phone number or email' box. Samsung "
                                       "asks for the password on the next page: press Next yourself (if an 'I'm not a "
                                       "robot' box appears, tick it), then paste the password.", driver)
