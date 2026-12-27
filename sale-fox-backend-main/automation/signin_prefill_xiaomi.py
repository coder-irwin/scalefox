"""23 Dec 2026 (owner): pre-fill the Xiaomi Account sign-in window so the owner only has to paste the password.

Seen live on 23 Dec (throwaway profile, analysis/signin_prefill_2026-12-23/xiaomi/shots):
- ACCOUNT_PAGES['xiaomi'] (https://www.mi.com/in/user/order/) redirects a signed-out profile to
  https://account.xiaomi.com/fe/service/login/password?_locale=en_US&...&sid=i18n_in_pc_pro..., title
  "Xiaomi Account - Sign in". The PASSWORD form is the default: tabs "Sign in | Sign up", box input[name=account]
  (aria-label "Email/Phone/Xiaomi Account"), input[name=password] (aria-label "Password"), an UNTICKED agreement box
  "I've read and agreed to the Xiaomi Account User Agreement and Xiaomi Account Privacy Policy", "Sign in" (submit,
  disabled while empty), "Sign in with Google", "Forgot password?", "Sign in using phone number", "More options", and a
  cookie bar "Accept cookies". No captcha on load. A floating <label> sits over each box (a plain click on the box is
  intercepted), so boxes are focused by script.
- As soon as digits are typed, the account box turns into type=tel "Phone number" (maxlength 13) and a "Country code"
  selector appears next to it, preset to **+1** (the page locale is en_US). Opening it shows "Search for country or
  region" and a list (244 entries, "India +91"); choosing India makes it "+91" and keeps the typed number.
- "Sign in using phone number" goes to /fe/service/login/phone: Country code (+1) + Phone number, the agreement box,
  **Next** (that one sends the SMS code - never pressed) and a link "Sign in using password" back to the password form.

prefill() therefore: switches to the password form when the OTP form is showing (link only), types the national number
(+91 / leading 0 stripped), sets Country code to +91 via the list's own search, and puts the cursor in the password box.
It never ticks the agreement box (that is the owner's consent), never presses Sign in / Next / any code button, never
sends Enter, never types a password or code, never touches a captcha."""
import re
import time
from typing import Any, Dict

from selenium.webdriver.common.by import By
from selenium.webdriver.common.keys import Keys

STORE = "xiaomi"
SIGNIN_HOST = "account.xiaomi.com"
ACCOUNT_BOX = "input[name='account']"
PHONE_BOX = "input[name='phone']"          # the OTP ("Sign in using phone number") form
PASSWORD_BOX = "input[name='password'], input[type='password']"
CODE_SELECT = ".mi-calling-code"
INDIA_CODE = "+91"
SWITCH_TO_PASSWORD = re.compile(r"(sign in|log in|login) (using|with) (a )?password|use password|password sign.?in", re.I)
# What this module must never press. Full-text match so links like "Sign in using password" stay allowed.
FORBIDDEN_PRESS = re.compile(r"^\s*(next|continue|sign ?in|log ?in|login|submit|verify|confirm|accept( cookies)?|"
                             r"agree|ok|(re)?send( (the )?(otp|code|sms))?|get (the )?(otp|code))\s*$", re.I)
FORBIDDEN_ANYWHERE = re.compile(r"\b(send|resend|get)\b.{0,12}\b(otp|code|sms)\b", re.I)

_VIS_JS = r"""const vis = e => { let n = e; while (n && n.nodeType === 1) { const s = getComputedStyle(n);
    if (s.display === 'none' || s.visibility === 'hidden') return false; n = n.parentElement; }
  const r = e.getBoundingClientRect(); return r.width > 0 && r.height > 0; };"""
_IS_VIS = _VIS_JS + "return vis(arguments[0]);"
_CAPTCHA_JS = _VIS_JS + r"""
return [...document.querySelectorAll('iframe')].some(f => vis(f) && /recaptcha|geetest|hcaptcha|captcha/i.test(f.getAttribute('src') || '')
          && !/size=invisible/.test(f.getAttribute('src') || ''))
  || [...document.querySelectorAll('img')].some(i => vis(i) && /captcha|icode|verifycode/i.test(i.getAttribute('src') || ''))
  || [...document.querySelectorAll('input')].some(i => vis(i) && /captcha|icode/i.test((i.name || '') + ' ' + (i.id || '')));"""
_WORDS_JS = "return (document.title + ' | ' + (document.body ? document.body.innerText : '')).replace(/\\s+/g, ' ').trim()" \
            ".slice(0, 400);"


class UnsafePress(RuntimeError):
    """Raised instead of pressing a control whose words look like submit / Next / send-code."""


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


def _visible(driver, css: str, root=None):
    for e in (root or driver).find_elements(By.CSS_SELECTOR, css):
        try:
            if driver.execute_script(_IS_VIS, e):
                return e
        except Exception:  # noqa: BLE001  (stale)
            continue
    return None


def _captcha(driver) -> bool:
    try:
        return bool(driver.execute_script(_CAPTCHA_JS))
    except Exception:  # noqa: BLE001
        return False


def _safe_click(driver, element) -> None:
    """Click a selector / list option / link - refuses anything that reads like submit, Next or send-code."""
    text = (driver.execute_script("return (arguments[0].innerText || arguments[0].value || '').replace(/\\s+/g,' ')"
                                  ".trim()", element) or "")
    kind = (element.get_attribute("type") or "").lower()
    tag = (element.tag_name or "").lower()
    if (FORBIDDEN_PRESS.match(text) or FORBIDDEN_ANYWHERE.search(text) or kind == "submit"
            or (tag == "input" and kind in ("button", "image", "checkbox"))):
        raise UnsafePress(f"refused to press '{text[:40]}' ({tag} {kind})")
    driver.execute_script("arguments[0].scrollIntoView({block:'center'});", element)
    try:
        element.click()
    except Exception:  # noqa: BLE001  (covered by a label / overlay: same element, script click)
        driver.execute_script("arguments[0].click();", element)


def _focus(driver, element) -> bool:
    driver.execute_script("arguments[0].scrollIntoView({block:'center'}); arguments[0].focus();", element)
    return bool(driver.execute_script("return document.activeElement === arguments[0]", element))


def _type_into(driver, element, text: str) -> None:
    """Replace the box's text by key presses (React only sees real key events). Never sends Enter."""
    _focus(driver, element)
    old = element.get_attribute("value") or ""
    if old:
        element.send_keys(Keys.END)
        element.send_keys(Keys.BACKSPACE * len(old))
    element.send_keys(text)


def _wait(fn, seconds: float, step: float = 0.25):
    end = time.time() + seconds
    while True:
        value = fn()
        if value or time.time() >= end:
            return value
        time.sleep(step)


def _code_shown(driver) -> str:
    box = _visible(driver, CODE_SELECT)
    if box is None:
        return ""
    item = box.find_elements(By.CSS_SELECTOR, ".ant-select-selection-item")
    return (item[0].get_attribute("title") or item[0].text or "").strip() if item else ""


def set_country_code(driver, code: str = INDIA_CODE, country: str = "India") -> str:
    """Choose `code` in Xiaomi's Country code list (opens it, types `country` in its search, clicks the option whose code
    is `code`). Returns the code shown afterwards ('' when there is no selector)."""
    shown = _code_shown(driver)
    if not shown or shown == code:
        return shown
    box = _visible(driver, CODE_SELECT)
    opener = _visible(driver, ".ant-select-selector", root=box) or box
    _safe_click(driver, opener)
    dropdown = _wait(lambda: _visible(driver, ".ant-select-dropdown:not(.ant-select-dropdown-hidden)"), 3)
    if dropdown is None:
        return _code_shown(driver)
    search = _visible(driver, "input.mi-region-field__search-input, input[name='search']", root=dropdown)
    if search is not None:
        search.send_keys(country)
        time.sleep(0.6)

    def pick():
        for opt in dropdown.find_elements(By.CSS_SELECTOR, ".ant-select-item-option"):
            codes = opt.find_elements(By.CSS_SELECTOR, ".mi-region-field__code")
            names = opt.find_elements(By.CSS_SELECTOR, ".mi-region-field__name")
            c = (codes[0].text if codes else "").strip()
            n = (names[0].text if names else opt.text).strip()
            if c == code and (not country or n.lower() == country.lower()):
                return opt
        return None
    option = _wait(pick, 3)
    if option is not None:
        _safe_click(driver, option)
        _wait(lambda: _code_shown(driver) == code, 3)
        # the list fades out (~0.3 s); wait so it never sits over the password box when the owner looks
        _wait(lambda: _visible(driver, ".ant-select-dropdown:not(.ant-select-dropdown-hidden)") is None, 2)
    if _visible(driver, ".ant-select-dropdown:not(.ant-select-dropdown-hidden)") is not None and search is not None:
        try:  # close the list without choosing anything
            search.send_keys(Keys.ESCAPE)
        except Exception:  # noqa: BLE001
            pass
    return _code_shown(driver)


def _password_link(driver):
    for a in driver.find_elements(By.CSS_SELECTOR, "a, [role='link'], [role='tab'], button[type='button']"):
        try:
            if SWITCH_TO_PASSWORD.search(a.text or "") and driver.execute_script(_IS_VIS, a):
                return a
        except Exception:  # noqa: BLE001
            continue
    return None


def prefill(driver, login: str, timeout: float = 25.0) -> Dict[str, Any]:
    """Pre-fill the open Xiaomi Account sign-in window. Never submits.
    Returns {ok, step, detail, store_words}; step is one of
      'password_ready' - number typed (Country code +91), cursor in the password box,
      'otp_only'       - only the phone-code form is offered (no password form / link),
      'captcha'        - a captcha is showing (left for the owner),
      'page_changed'   - not the Xiaomi sign-in page seen on 23 Dec, or a box would not take the number / +91.
    ('needs_next' is never returned: Xiaomi's ID and password boxes are on one page.) ok is True for 'password_ready'."""
    target = national_number(login)
    if not target:
        return _result(False, "page_changed", "No phone number / e-mail saved for this account.", driver)
    is_phone = "@" not in target
    end = time.time() + max(0.0, timeout)
    switched = False
    while True:
        try:
            url = driver.current_url or ""
        except Exception as exc:  # noqa: BLE001
            return _result(False, "page_changed", f"The window is not reachable ({type(exc).__name__}).")
        on_page = SIGNIN_HOST in url or url.startswith(("file:", "data:", "http://127.0.0.1", "http://localhost"))
        if on_page:
            if _captcha(driver):
                return _result(False, "captcha", "Xiaomi is showing a captcha; solve it yourself. Nothing was typed.",
                               driver)
            account, password = _visible(driver, ACCOUNT_BOX), _visible(driver, PASSWORD_BOX)
            if account is not None and password is not None:
                break
            if _visible(driver, PHONE_BOX) is not None or (account is not None and password is None):
                link = None if switched else _password_link(driver)
                if link is not None:  # OTP form showing: the store's own link back to the password form
                    _safe_click(driver, link)
                    switched = True
                    time.sleep(1)
                    continue
                if switched and time.time() < end:
                    time.sleep(0.5)
                    continue
                phone = _visible(driver, PHONE_BOX)
                if phone is not None and is_phone:
                    _type_into(driver, phone, target)
                    set_country_code(driver)
                return _result(False, "otp_only", "Xiaomi offers only the phone-code form here (no password form). "
                                                  "The number is typed; Next (sends the code) is left for you.", driver)
        if time.time() >= end:
            where = "the Xiaomi sign-in page" if on_page else url[:120]
            return _result(False, "page_changed", f"No account + password boxes on {where} after {timeout:.0f} s "
                                                  "(already signed in, or the page changed).", driver)
        time.sleep(0.5)

    current = (account.get_attribute("value") or "").strip()
    if current != target:
        _type_into(driver, account, target)
    if is_phone:
        _wait(lambda: _visible(driver, CODE_SELECT) is not None, 3)
    account = _visible(driver, ACCOUNT_BOX) or account  # the box re-renders as type=tel after the first digit
    value = (account.get_attribute("value") or "").strip()
    if value != target:
        return _result(False, "page_changed", f"Typed '{target}' but the box shows '{value}'.", driver)
    code = ""
    if is_phone:
        try:
            code = set_country_code(driver)
        except UnsafePress as exc:
            return _result(False, "page_changed", f"Country code not changed: {exc}.", driver)
        if code and code != INDIA_CODE:
            return _result(False, "page_changed", f"Number typed but Country code still shows '{code}' (not +91); "
                                                  "choose India +91 yourself.", driver)
        value = ((_visible(driver, ACCOUNT_BOX) or account).get_attribute("value") or "").strip()
        if value != target:
            return _result(False, "page_changed", f"After choosing +91 the box shows '{value}', not '{target}'.", driver)
    if _captcha(driver):
        return _result(False, "captcha", "Number typed; Xiaomi is showing a captcha - solve it yourself.", driver)
    password = _visible(driver, PASSWORD_BOX)
    if password is None or not _focus(driver, password):
        return _result(False, "page_changed", "Number typed but the password box would not take the cursor.", driver)
    with_code = f"{code} " if code else ""
    return _result(True, "password_ready", f"{with_code}{target} is typed and the cursor is in Xiaomi's password box. "
                                           "Paste the password, tick 'I've read and agreed ...' yourself, then press "
                                           "Sign in.", driver)
