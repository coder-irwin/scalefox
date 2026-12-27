"""23 Dec 2026 (owner): pre-fill the vivo sign-in window so the person only pastes the password.

Seen live 23 Dec 2026 13:35-13:50 IST in a throwaway profile (analysis/signin_prefill_2026-12-23/vivo/):
  * ACCOUNT_PAGES['vivo'] (shop.vivo.com/in/person/order/list) redirects a guest to passport.vivo.com/in/#/login, which
    moves on to #/loginPre about 0.5 s later. loginPre shows "Sign in with Google authorization / Stay signed in for two
    weeks / or / Password sign-in / Sign in with email verification code / Create vivo account". All are
    div.check-way[role=button] (Google is .google-btn). There is no SMS OTP option.
  * "Password sign-in" only changes the route to #/loginByPassword (network: one POST .../basic/getAreaList, the
    country list; nothing is sent to the person). The form has one "Phone number/Email" box and one "Password" box on
    the same page, a "Sign in" div button, "Forgot password?". No Next step. No captcha was seen (an empty
    div#vivo-captcha sits in the page).
  * Typing digits into the ID box makes a separate country-code selector appear in front of it: span.code-item "+91"
    (India is the default; the list .country-item holds "India +91", "China +86", ...). So the box takes the bare
    10-digit number. Typing and focusing the password box sent no network request.

prefill() never presses Sign in / Google / email code / Create / Forgot password / Enter. It only presses elements whose
words are on PRESS_ALLOWED (the "Password sign-in" switch, the country-code selector and the "India +91" row), clicks
into the two input boxes, and types the login. The person types the password and presses Sign in.
"""
from __future__ import annotations

import re
import time
from typing import Any, Dict, Optional, Tuple

try:  # the app's CAPTCHA detector (never solves anything); optional so the module imports on its own
    import captcha_guard
except Exception:  # noqa: BLE001
    captcha_guard = None

STORE = "vivo"
STEPS = ("password_ready", "needs_next", "otp_only", "captcha", "page_changed", "bad_login")
COUNTRY_CODE = "+91"
MAX_SWITCH_PRESSES = 8
# The only things prefill() may press (normalised words: lower case, single spaces). Inputs are clicked separately.
PRESS_ALLOWED = {"password sign-in", "india +91"}
CODE_SELECTOR = re.compile(r"^\+\d{1,4}$")     # the country-code selector shows only its code, e.g. "+91"
# Belt and braces: words that are never pressed even if a page reuses an allowed label in a bigger button.
NEVER_PRESS = re.compile(r"\b(sign in|log in|login|next|send|get code|verify|submit|create|register|google|otp|"
                         r"resend|forgot)\b", re.I)

_STATE_JS = r"""
const vis = (e) => { if (!e) return false; const r = e.getBoundingClientRect(); const cs = getComputedStyle(e);
  return r.width > 0 && r.height > 0 && cs.visibility !== 'hidden' && cs.display !== 'none'; };
const norm = (s) => (s || '').replace(/\s+/g, ' ').trim();
const inputs = [...document.querySelectorAll('input')].filter(vis);
const idBox = inputs.find(e => ['text', 'tel', 'email', 'number'].includes(e.type) && !/code/i.test(e.placeholder || ''));
const pwd = inputs.find(e => e.type === 'password');
const codeBox = inputs.find(e => /verification code|6-digit|enter code|otp/i.test(e.placeholder || ''));
const ways = [...document.querySelectorAll('.check-way, .google-btn, [role=button], button')].filter(vis).map(e => norm(e.innerText));
const nextBtn = [...document.querySelectorAll('button, [role=button], input[type=submit]')].filter(vis)
  .map(e => norm(e.innerText || e.value)).find(t => /^(next|continue)$/i.test(t)) || '';
let captcha = '';
const vc = document.getElementById('vivo-captcha');
if (vc && vis(vc) && vc.getBoundingClientRect().height > 60 && vc.querySelector('*')) captcha = 'vivo captcha';
for (const e of document.querySelectorAll('[class*="captcha" i], [id*="captcha" i]')) {
  if (e.id === 'vivo-captcha') continue;
  const r = e.getBoundingClientRect(); if (vis(e) && r.width > 120 && r.height > 60) { captcha = captcha || 'captcha box'; }
}
const text = norm(document.body ? document.body.innerText : '')
  .replace(/We use cookies and related technologies[^.]*\.[^.]*\.( Read more)?/i, '').trim();
return {url: location.href, id: !!idBox, pwd: !!pwd, code: !!codeBox, ways: ways, next: nextBtn, captcha: captcha,
        words: text.slice(0, 400)};
"""


def normalise_login(login: str) -> Tuple[str, str]:
    """('phone', 10 digits) or ('email', address) or ('', reason). +91 / 91 / leading 0 are dropped because vivo
    shows its own +91 selector in front of the box."""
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
    return "phone", digits


def _label(el) -> str:
    try:
        t = el.text or el.get_attribute("aria-label") or el.get_attribute("value") or ""
    except Exception:  # noqa: BLE001
        t = ""
    return " ".join(t.split()).lower()


def _press(driver, el, allowed=PRESS_ALLOWED, pattern: Optional[re.Pattern] = None, by_script: bool = False) -> str:
    """Press el only when its words are on the allow-list (or match the given selector pattern). Returns the words.
    by_script: press with a script click (used on a retry when a real click was not taken by the page)."""
    words = _label(el)
    ok = words in allowed or bool(pattern and pattern.match(words))
    if not ok or (words not in allowed and NEVER_PRESS.search(words)):
        raise PermissionError(f"refused to press '{words}' (not a sign-in method switch)")
    tag = (el.tag_name or "").lower()
    if tag == "input" or (el.get_attribute("type") or "").lower() == "submit":
        raise PermissionError(f"refused to press a {tag} submit control")
    if by_script:
        driver.execute_script("arguments[0].click();", el)
        return words
    try:
        el.click()
    except Exception:  # noqa: BLE001  (covered by a banner: the same allowed element, pressed by script)
        driver.execute_script("arguments[0].click();", el)
    return words


def _visible(driver, css: str):
    out = []
    for e in driver.find_elements("css selector", css):
        try:
            if e.is_displayed():
                out.append(e)
        except Exception:  # noqa: BLE001
            pass
    return out


def _focus_input(driver, el) -> None:
    if (el.tag_name or "").lower() != "input" or (el.get_attribute("type") or "text").lower() not in (
            "text", "tel", "email", "number", "password"):
        raise PermissionError("refused to click a non-input element as a box")
    try:
        el.click()
    except Exception:  # noqa: BLE001
        driver.execute_script("arguments[0].focus();", el)


def _type(driver, el, text: str) -> str:
    """Type text into an input (replacing what is there). Never sends Enter. Returns the box value afterwards."""
    if any(c in text for c in "\r\n"):
        raise ValueError("refusing to type a line break")
    from selenium.webdriver.common.keys import Keys
    _focus_input(driver, el)
    for _ in range(2):
        if el.get_attribute("value"):
            driver.execute_script("arguments[0].select();", el)
            el.send_keys(Keys.BACKSPACE)
        el.send_keys(text)
        time.sleep(0.3)
        value = el.get_attribute("value") or ""
        if re.sub(r"\s", "", value) == text:
            return value
    return el.get_attribute("value") or ""


def _type_settled(driver, find_box, text: str, attempts: int = 3) -> str:
    """Type text, wait a moment and read the box again (found afresh): 23 Dec live, vivo once re-drew the form right
    after the number was typed and the box came back empty. Retries up to attempts times. Returns the final value."""
    value = ""
    for _ in range(attempts):
        box = find_box()
        if box is None:
            time.sleep(0.7)
            continue
        try:
            _type(driver, box, text)
            time.sleep(0.6)
            again = find_box()
            value = (again.get_attribute("value") or "") if again is not None else ""
        except Exception:  # noqa: BLE001  (stale element: the form was re-drawn; type again)
            value = ""
        if re.sub(r"\s", "", value) == text:
            return value
        time.sleep(0.5)
    return value


def _state(driver) -> Dict[str, Any]:
    try:
        st = driver.execute_script(_STATE_JS) or {}
    except Exception:  # noqa: BLE001
        return {}
    if not st.get("captcha") and captcha_guard is not None:
        st["captcha"] = captcha_guard.captcha_visible(driver)
    return st


def _id_box(driver):
    boxes = [e for e in _visible(driver, "input") if (e.get_attribute("type") or "text") in ("text", "tel", "email", "number")
             and not re.search(r"code", e.get_attribute("placeholder") or "", re.I)]
    return boxes[0] if boxes else None


def _ensure_country_code(driver, wait_s: float = 3.0) -> str:
    """Make the +91 selector read +91 (it appears only after digits are typed). Returns what it shows ('' if none)."""
    end = time.time() + wait_s
    code_el = None
    while time.time() < end:
        found = _visible(driver, ".phone-code .code-item")
        if found:
            code_el = found[0]
            break
        time.sleep(0.25)
    if code_el is None:
        return ""
    shown = " ".join(code_el.text.split())
    if shown == COUNTRY_CODE:
        return shown
    _press(driver, code_el, allowed=set(), pattern=CODE_SELECTOR)
    time.sleep(0.6)
    rows = [r for r in _visible(driver, ".country-item") if _label(r) == "india +91"]
    if not rows:
        return shown
    driver.execute_script("arguments[0].scrollIntoView({block: 'center'});", rows[0])
    _press(driver, rows[0])
    time.sleep(0.4)
    found = _visible(driver, ".phone-code .code-item")
    return " ".join(found[0].text.split()) if found else shown


def prefill(driver, login: str, wait_s: float = 45.0) -> Dict[str, Any]:
    """Pre-fill vivo's sign-in page in the open window. Never submits, never asks for a code.

    Returns {ok, step, detail, store_words, store, typed}; step is one of STEPS:
      password_ready - Password sign-in chosen, the login typed (+91 selector checked), cursor in the Password box
      needs_next     - only an ID box and a Next/Continue button were shown; the login is typed, Next NOT pressed
      otp_only       - no password option on the page (e.g. only Google / email code); nothing typed
      captcha        - a captcha is on screen; nothing more is done (the person solves it)
      page_changed   - no vivo sign-in form found in time (already signed in, or the page changed)
      bad_login      - the account's login is not a usable phone number / email; nothing typed
    """
    kind, ident = normalise_login(login)
    typed = ""

    def out(ok: bool, step: str, detail: str, words: str = "") -> Dict[str, Any]:
        return {"ok": ok, "step": step, "detail": detail, "store_words": words, "store": STORE, "typed": typed}

    if not kind:
        return out(False, "bad_login", ident)
    start = time.time(); end = start + wait_s
    last_key, presses, st, reloaded = None, 0, {}, False
    while time.time() < end:
        st = _state(driver)
        # 23 Dec 2026 (live, fresh profile 2): the page sat on #/login (no options, no form) past 25 s. One reload after
        # 15 s on that bare page lets vivo move on to #/loginPre.
        if (not reloaded and time.time() - start > 15 and "#/login" in str((st or {}).get("url", ""))
                and "#/loginpre" not in str((st or {}).get("url", "")).lower()
                and not (st or {}).get("ways") and not (st or {}).get("id")):
            reloaded = True
            try:
                driver.refresh()
            except Exception:  # noqa: BLE001
                pass
            time.sleep(2)
            continue
        if not st:
            time.sleep(0.5)
            continue
        if st.get("captcha"):
            return out(False, "captcha", f"vivo shows a captcha ({st['captcha']}); solve it in the window, then sign in.",
                       st.get("words", ""))
        if st.get("id") and st.get("pwd"):
            break
        ways = [w.lower() for w in st.get("ways", [])]
        key = (st.get("url"), tuple(ways), st.get("id"), st.get("next"))
        stable = key == last_key   # same page two polls in a row: the #/login -> #/loginPre redirect is over
        last_key = key
        # 23 Dec live: once, three early presses were not taken (no getAreaList request, route stayed #/loginPre);
        # pressing again later worked. The switch only changes the route, so it is pressed again (real click, then a
        # script click, alternately) until the form shows, at most MAX_SWITCH_PRESSES times.
        if stable and "password sign-in" in ways and presses < MAX_SWITCH_PRESSES:
            btn = [e for e in _visible(driver, ".check-way, [role=button]") if _label(e) == "password sign-in"]
            if btn:
                _press(driver, btn[0], by_script=presses % 2 == 1)
                presses += 1
                time.sleep(1.5)
                continue
        if stable and "password sign-in" not in ways and not st.get("pwd") and (
                st.get("code") or (not st.get("id") and any(("verification code" in w or "google" in w) for w in ways))):
            return out(False, "otp_only", "vivo offers no password sign-in here (only: "
                       + ", ".join(w for w in st.get("ways", []) if w) + "). Nothing typed.", st.get("words", ""))
        if stable and st.get("id") and not st.get("pwd") and st.get("next"):
            box = _id_box(driver)
            if box is not None:
                typed = ident
                _type(driver, box, ident)
            return out(True, "needs_next", f"vivo shows only the ID box and '{st['next']}'. The login is typed; "
                       f"'{st['next']}' was NOT pressed (it may send a code).", st.get("words", ""))
        time.sleep(0.7)
    else:
        url = (st or {}).get("url", "")
        why = "no sign-in form: the window may already be signed in" if url and "passport.vivo.com" not in url \
            else "the vivo sign-in form did not appear"
        return out(False, "page_changed", f"{why} (url {url[:90]}).", (st or {}).get("words", ""))

    box = _id_box(driver)
    pwds = _visible(driver, "input[type=password]")
    if box is None or not pwds:
        return out(False, "page_changed", "the vivo sign-in boxes disappeared while filling.", st.get("words", ""))
    typed = ident
    value = _type_settled(driver, lambda: _id_box(driver), ident)
    if re.sub(r"\s", "", value) != ident:
        return out(False, "page_changed", f"the ID box shows '{value}' instead of the login.", st.get("words", ""))
    code = _ensure_country_code(driver) if kind == "phone" else ""
    if kind == "phone" and code and code != COUNTRY_CODE:
        return out(False, "page_changed", f"the country code shows {code}, not {COUNTRY_CODE}; pick India by hand.",
                   st.get("words", ""))
    st2 = _state(driver)
    if st2.get("captcha"):
        return out(False, "captcha", f"vivo shows a captcha ({st2['captcha']}) after the login was typed.",
                   st2.get("words", ""))
    pwds = _visible(driver, "input[type=password]")
    if not pwds:
        return out(False, "page_changed", "the Password box disappeared after typing the login.", st2.get("words", ""))
    _focus_input(driver, pwds[0])
    focused = driver.execute_script("const a = document.activeElement; return !!a && a.type === 'password';")
    if not focused:
        return out(False, "page_changed", "the login is typed but the Password box did not take the cursor.",
                   st2.get("words", ""))
    where = f"{code} {ident}" if code else ident
    return out(True, "password_ready", f"Password sign-in chosen, {where} typed, cursor in the Password box. "
               "Paste the password and press Sign in.", st2.get("words", ""))
