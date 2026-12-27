"""23 Dec 2026 (owner): pre-fill the OPPO (HeyTap ID) sign-in so the person only pastes the password.

Seen live 23 Dec 2026 13:40-13:50 IST in a throwaway profile (analysis/signin_prefill_2026-12-23/oppo/):
  * ACCOUNT_PAGES['oppo'] (id.oppo.com/v2/profile.html) redirects a guest to the full page
    id.oppo.com/v3/auth/login?...  ("Sign in"). The OPPO store's own pages open the same widget as a pop-up:
    iframe#heytap_popper_login-<n> (src id.oppo.com/identity/web/v1/authn/popper-redirect, then /v3/popper/login).
  * First view: "Sign in with Google / Don't have an account? Create / Other sign-in options / Email / Phone".
    Email and Phone are div[tabindex=0][aria-label=Email|Phone]. The view did not remember the last choice.
  * "Phone" switches (no navigation; network: only the analytics POST obus-in.dc.heytapmobile.com/v3/track) to a form
    with the region selector div.uc-input-account-region[role=button] "+91", input[type=tel] "Phone number",
    input[type=password] "Password", links "Use verification code" / "Forgot password?", and a "Sign in" div button
    (disabled until both boxes are filled). Password is the default; there is no Next step.
  * "Use verification code" swaps the Password box for "6-digit code" + "Get code" (nothing sent: analytics POST only,
    tested with an empty number); "Continue with password" swaps back (same).
  * The region list ("Select country/region", a.colorui-list-item[role=listitem] "India +91") is a separate selector,
    so the box takes the bare 10-digit number. Typing and focusing the password sent no network request.

prefill() never presses Sign in / Get code / Google / Create / Forgot password / Enter. It only presses PRESS_ALLOWED
(the "Phone"/"Email" method switch, "Continue with password", the region selector and its "India +91" row), clicks
into the boxes and types the login. The person types the password and presses Sign in.
"""
from __future__ import annotations

import re
import time
from typing import Any, Dict, Optional, Tuple

try:  # the app's CAPTCHA detector (never solves anything); optional so the module imports on its own
    import captcha_guard
except Exception:  # noqa: BLE001
    captcha_guard = None

STORE = "oppo"
STEPS = ("password_ready", "needs_next", "otp_only", "captcha", "page_changed", "bad_login")
COUNTRY_CODE = "+91"
MAX_SWITCH_PRESSES = 8   # method switches only (Phone / Continue with password); real and script clicks alternate
POPUP_FRAME = "iframe[id^='heytap_popper_login']"
PRESS_ALLOWED = {"phone", "email", "continue with password", "india +91"}
CODE_SELECTOR = re.compile(r"^\+\d{1,4}$")
NEVER_PRESS = re.compile(r"\b(sign in|log in|login|next|send|get code|verify|submit|create|register|google|otp|"
                         r"resend|forgot|agree)\b", re.I)

_STATE_JS = r"""
const vis = (e) => { if (!e) return false; const r = e.getBoundingClientRect(); const cs = getComputedStyle(e);
  return r.width > 0 && r.height > 0 && cs.visibility !== 'hidden' && cs.display !== 'none'; };
const norm = (s) => (s || '').replace(/\s+/g, ' ').trim();
const inputs = [...document.querySelectorAll('input')].filter(vis);
const tel = inputs.find(e => e.type === 'tel' && !/code/i.test(e.placeholder || ''));
const mail = inputs.find(e => (e.type === 'text' || e.type === 'email') && /mail/i.test(e.placeholder || ''));
const pwd = inputs.find(e => e.type === 'password');
const code = inputs.find(e => /6-digit|verification code|enter code|otp/i.test(e.placeholder || ''));
const opts = [...document.querySelectorAll('div[tabindex][aria-label]')].filter(vis).map(e => norm(e.getAttribute('aria-label')));
const links = [...document.querySelectorAll('a, [role=button]')].filter(vis).map(e => norm(e.innerText)).filter(Boolean);
const nextBtn = [...document.querySelectorAll('button, [role=button], .uc-button, input[type=submit]')].filter(vis)
  .map(e => norm(e.innerText || e.value)).find(t => /^(next|continue)$/i.test(t)) || '';
const region = [...document.querySelectorAll('.uc-input-account-region')].filter(vis).map(e => norm(e.innerText))[0] || '';
let captcha = '';
for (const e of document.querySelectorAll('[class*="captcha" i], [id*="captcha" i]')) {
  const r = e.getBoundingClientRect(); if (vis(e) && r.width > 120 && r.height > 60) captcha = 'captcha box';
}
const widget = !!(tel || mail || pwd || code || opts.includes('Phone') || opts.includes('Email') ||
                  /Sign in with Google|Other sign-in options/.test(document.body ? document.body.innerText : ''));
const text = norm(document.body ? document.body.innerText : '')
  .replace(/This website uses cookies[^.]*\.[^.]*\.[^.]*\.[^.]*\./i, '').trim();
return {url: location.href, widget: widget, tel: !!tel, mail: !!mail, pwd: !!pwd, code: !!code, opts: opts,
        links: links, next: nextBtn, region: region, captcha: captcha, words: text.slice(0, 400)};
"""


def normalise_login(login: str) -> Tuple[str, str]:
    """('phone', 10 digits) or ('email', address) or ('', reason). +91 / 91 / leading 0 are dropped because OPPO has
    its own region selector in front of the box."""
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


def _state_here(driver) -> Dict[str, Any]:
    try:
        st = driver.execute_script(_STATE_JS) or {}
    except Exception:  # noqa: BLE001
        return {}
    if not st.get("captcha") and captcha_guard is not None:
        st["captcha"] = captcha_guard.captcha_visible(driver)
    return st


def _enter_widget(driver) -> Tuple[Dict[str, Any], bool]:
    """Read the sign-in widget: the full page (id.oppo.com) or the store pop-up iframe. Leaves the driver inside the
    document that holds it. Returns (state, in_frame)."""
    try:
        driver.switch_to.default_content()
    except Exception:  # noqa: BLE001
        pass
    top = _state_here(driver)
    if top.get("captcha") or top.get("widget"):
        return top, False
    for fr in _visible(driver, POPUP_FRAME):
        try:
            driver.switch_to.frame(fr)
        except Exception:  # noqa: BLE001
            continue
        st = _state_here(driver)
        if st.get("widget") or st.get("captcha"):
            return st, True
        driver.switch_to.default_content()
    return top, False


def _by_label(driver, css: str, words: str):
    return [e for e in _visible(driver, css) if _label(e) == words]


def _ensure_region(driver) -> str:
    """Make the region selector read +91. Returns what it shows ('' when there is none)."""
    found = _visible(driver, ".uc-input-account-region")
    if not found:
        return ""
    shown = " ".join(found[0].text.split())
    if shown == COUNTRY_CODE:
        return shown
    _press(driver, found[0], allowed=set(), pattern=CODE_SELECTOR)
    time.sleep(0.8)
    rows = [r for r in driver.find_elements("css selector", "a.colorui-list-item[role=listitem], [role=listitem]")
            if _label(r) == "india +91"]
    if not rows:
        return shown
    driver.execute_script("arguments[0].scrollIntoView({block: 'center'});", rows[0])
    time.sleep(0.3)
    _press(driver, rows[0])
    time.sleep(0.6)
    found = _visible(driver, ".uc-input-account-region")
    return " ".join(found[0].text.split()) if found else shown


def prefill(driver, login: str, wait_s: float = 25.0) -> Dict[str, Any]:
    """Pre-fill OPPO's sign-in (full page or the store's pop-up) in the open window. Never submits, never asks for
    a code. Returns {ok, step, detail, store_words, store, typed, frame}; step is one of STEPS:
      password_ready - Phone (or Email) password form chosen, login typed (+91 checked), cursor in the Password box
      needs_next     - only an ID box and a Next/Continue button were shown; the login is typed, Next NOT pressed
      otp_only       - no password option for this login (e.g. only the code form, or no Phone option); nothing typed
      captcha        - a captcha is on screen; nothing more is done (the person solves it)
      page_changed   - no OPPO sign-in widget found in time (already signed in, or the page changed)
      bad_login      - the account's login is not a usable phone number / email; nothing typed
    The driver is left on the top document (the cursor stays in the pop-up's Password box)."""
    kind, ident = normalise_login(login)
    typed, in_frame = "", False

    def out(ok: bool, step: str, detail: str, words: str = "") -> Dict[str, Any]:
        try:
            driver.switch_to.default_content()
        except Exception:  # noqa: BLE001
            pass
        return {"ok": ok, "step": step, "detail": detail, "store_words": words, "store": STORE, "typed": typed,
                "frame": in_frame}

    if not kind:
        return out(False, "bad_login", ident)
    want_box = "tel" if kind == "phone" else "mail"
    switch = "phone" if kind == "phone" else "email"
    end = time.time() + wait_s
    last_key, presses, st = None, 0, {}
    while time.time() < end:
        st, in_frame = _enter_widget(driver)
        if st.get("captcha"):
            return out(False, "captcha", f"OPPO shows a captcha ({st['captcha']}); solve it in the window, then sign in.",
                       st.get("words", ""))
        if not st.get("widget"):
            time.sleep(0.7)
            continue
        if st.get(want_box) and st.get("pwd"):
            break
        opts = [o.lower() for o in st.get("opts", [])]
        links = [w.lower() for w in st.get("links", [])]
        key = (st.get("url"), tuple(opts), tuple(links), st.get("tel"), st.get("mail"), st.get("pwd"), st.get("code"))
        stable = key == last_key
        last_key = key
        if not stable or presses >= MAX_SWITCH_PRESSES:
            time.sleep(0.7)
            continue
        if st.get(want_box) and st.get("code"):          # the code form of the right method: back to password
            btn = _by_label(driver, "a, [role=button]", "continue with password")
            if btn:
                _press(driver, btn[0], by_script=presses % 2 == 1)
                presses += 1
                time.sleep(1.0)
                continue
            return out(False, "otp_only", "OPPO shows only the verification-code form here (no 'Continue with "
                       "password'). Nothing typed.", st.get("words", ""))
        if not st.get(want_box) and switch in opts:      # start view, or the other method's form
            btn = _by_label(driver, "div[tabindex][aria-label]", switch)
            if btn:
                _press(driver, btn[0], by_script=presses % 2 == 1)
                presses += 1
                time.sleep(1.0)
                continue
        if st.get(want_box) and not st.get("pwd") and st.get("next"):
            box = _visible(driver, "input[type=tel]" if kind == "phone" else "input[type=text], input[type=email]")
            if box:
                typed = ident
                _type(driver, box[0], ident)
            return out(True, "needs_next", f"OPPO shows only the ID box and '{st['next']}'. The login is typed; "
                       f"'{st['next']}' was NOT pressed (it may send a code).", st.get("words", ""))
        if not st.get(want_box) and switch not in opts:
            return out(False, "otp_only", f"OPPO offers no {switch} + password sign-in here (options: "
                       + ", ".join(st.get("opts", [])) + "). Nothing typed.", st.get("words", ""))
        time.sleep(0.7)
    else:
        url = (st or {}).get("url", "")
        why = "no OPPO sign-in widget: the window may already be signed in" if not (st or {}).get("widget") \
            else "the OPPO password form did not appear"
        return out(False, "page_changed", f"{why} (url {url[:90]}).", (st or {}).get("words", ""))

    css = "input[type=tel]" if kind == "phone" else "input[type=text], input[type=email]"
    boxes = [b for b in _visible(driver, css) if not re.search(r"code", b.get_attribute("placeholder") or "", re.I)]
    if not boxes or not _visible(driver, "input[type=password]"):
        return out(False, "page_changed", "the OPPO sign-in boxes disappeared while filling.", st.get("words", ""))
    code = _ensure_region(driver) if kind == "phone" else ""
    if kind == "phone" and code and code != COUNTRY_CODE:
        return out(False, "page_changed", f"the region shows {code}, not {COUNTRY_CODE}; pick India by hand.",
                   st.get("words", ""))
    def find_box():
        found = [b for b in _visible(driver, css) if not re.search(r"code", b.get_attribute("placeholder") or "", re.I)]
        return found[0] if found else None

    typed = ident
    value = _type_settled(driver, find_box, ident)
    if re.sub(r"\s", "", value) != ident:
        return out(False, "page_changed", f"the ID box shows '{value}' instead of the login.", st.get("words", ""))
    st2 = _state_here(driver)
    if st2.get("captcha"):
        return out(False, "captcha", f"OPPO shows a captcha ({st2['captcha']}) after the login was typed.",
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
    return out(True, "password_ready", f"{switch.title()} password sign-in chosen, {where} typed, cursor in the "
               f"Password box{' (store pop-up)' if in_frame else ''}. Paste the password and press Sign in.",
               st2.get("words", ""))
