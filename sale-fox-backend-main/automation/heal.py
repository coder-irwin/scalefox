"""Self-healing actions for the store checkouts (18 Dec 2026, phase 2).

Learnt from 1,560 attempts (6-17 Dec): 1 in 5 failed on an app step. The same few causes repeat across stores:
- the button's words differ a little ('Proceed to Checkout' / 'Checkout' / 'Proceed to Buy');
- the visible text is not the clickable element (Amazon's invisible <input class=a-button-input> over the words;
  17 Dec 22:26: ten text clicks did nothing);
- a click 'succeeds' but the page does not move (Flipkart's Cancel ignored element.click(); Croma opt-out);
- a pop-up sits over the page (save card, Prime, notifications, app download, location).

`act()` finds a control by its INTENT (a list of label wordings), tries ranked ways to find it and ranked ways to click
it, and VERIFIES each try (the page moved, or the caller's `expect` became true). `dismiss_overlays()` closes pop-ups
with their decline control only. Every attempt is written to the run journal, so a heal is visible, not silent.

Safety (absolute): `act()` never targets a money action (Pay / Place order / Confirm payment …) unless the caller says
`allow_final=True`; nothing here ever presses Save card / Allow / Accept / Agree / Subscribe / Join.
"""

from __future__ import annotations

import re
import time
from typing import Any, Callable, Dict, List, Optional, Tuple

FINAL_RE = re.compile(r"\b(pay\b|pay now|pay ₹|place (your )?order|confirm (order|payment|and pay)|make payment|"
                      r"complete (order|purchase|payment)|proceed to pay\b(?!ment)|submit order|buy now and pay)", re.I)
NEVER_RE = re.compile(r"\b(save card|save (&|and) continue|save this card|allow|accept|agree|subscribe|join( prime)?|"
                      r"sign up|turn on|enable|start (your )?free trial|try prime|secure (&|and) pay)\b", re.I)

# Where clicking can happen. Shortest exact text first; the element really on top at its centre is what gets pressed.
_FIND_JS = r"""
const labels = arguments[0].map(s => s.toLowerCase()), scopeSel = arguments[1];
const root = scopeSel ? (document.querySelector(scopeSel) || document) : document;
const norm = s => (s || '').replace(/\s+/g, ' ').trim().toLowerCase();
const vis = e => { const r = e.getBoundingClientRect(); const s = getComputedStyle(e);
  return r.width > 1 && r.height > 1 && s.visibility !== 'hidden' && s.display !== 'none' && +s.opacity > 0.02 &&
         r.bottom > 0 && r.right > 0; };
const out = [];
for (const e of root.querySelectorAll('button, a, [role=button], input[type=submit], input[type=button], span, div, label, li')) {
  if (!vis(e)) continue;
  const t = norm(e.innerText || e.value || e.getAttribute('aria-label') || e.title);
  if (!t || t.length > 80) continue;
  let score = 0, which = -1;
  labels.forEach((l, i) => {
    let s = 0;
    if (t === l) s = 1000 - i * 10;
    else if (t.startsWith(l) && t.length <= l.length + 12) s = 700 - i * 10;
    else if (t.includes(l) && t.length <= l.length + 30) s = 400 - i * 10 - t.length;
    if (s > score) { score = s; which = i; }
  });
  if (!score) continue;
  // innermost wins over a wrapper with the same words
  if (e.querySelector('button, a, [role=button], input[type=submit]') && !/^(button|a|input)$/i.test(e.tagName)) score -= 50;
  const r = e.getBoundingClientRect();
  const hit = document.elementFromPoint(Math.min(Math.max(r.x + r.width / 2, 1), innerWidth - 1), Math.min(Math.max(r.y + r.height / 2, 1), innerHeight - 1));
  const onTop = !!(hit && (hit === e || e.contains(hit) || hit.contains(e) || (hit.closest('.a-button') && hit.closest('.a-button') === e.closest('.a-button'))));
  out.push({el: e, top: hit, text: t, score, which, onTop, disabled: !!(e.disabled || e.getAttribute('aria-disabled') === 'true' || e.closest('[disabled], .a-button-disabled'))});
}
out.sort((a, b) => b.score - a.score);
return out.slice(0, 6);
"""

_POINTER_JS = r"""const e = arguments[0]; const r = e.getBoundingClientRect(); const x = r.x + r.width / 2, y = r.y + r.height / 2;
const hit = document.elementFromPoint(x, y) || e;
const o = {bubbles: true, cancelable: true, view: window, clientX: x, clientY: y, button: 0};
for (const type of ['pointerdown', 'mousedown', 'pointerup', 'mouseup', 'click'])
  hit.dispatchEvent(type.startsWith('pointer') ? new PointerEvent(type, o) : new MouseEvent(type, o));
return hit.tagName;"""

_STATE_JS = r"""const t = document.body ? document.body.innerText : '';
let h = 0; for (let i = 0; i < Math.min(t.length, 3000); i++) h = (h * 31 + t.charCodeAt(i)) | 0;
return [location.href, t.length,
  [...document.querySelectorAll('[role=dialog], [aria-modal=true], .a-popover, .modal')].filter(d => d.offsetParent).length, h];"""


def _log(engine, message: str, level: str = "INFO") -> None:
    try:
        if engine is not None:
            engine.log(message, level)
    except Exception:  # noqa: BLE001
        pass


def _state(driver):
    try:
        return tuple(driver.execute_script(_STATE_JS) or ())
    except Exception:  # noqa: BLE001
        return ()


def _moved(before, after) -> bool:
    if not before or not after:
        return False
    return before[0] != after[0] or abs((after[1] or 0) - (before[1] or 0)) > 40 or before[2] != after[2] or \
        (len(before) > 3 and len(after) > 3 and before[3] != after[3])


def _click_methods(driver):
    """Ranked ways to press an element; each returns True if the command itself went through."""
    def webdriver_click(c):
        c["el"].click(); return True

    def cdp_mouse(c):
        try:
            from payment_systems.base_payment import BasePaymentSystem
        except Exception:  # noqa: BLE001
            return False
        return BasePaymentSystem().click_element_hard(driver, c["el"])

    def js_click(c):
        driver.execute_script("arguments[0].click();", c["el"]); return True

    def pointer_on_top(c):
        driver.execute_script(_POINTER_JS, c["el"]); return True

    def enter_key(c):
        from selenium.webdriver.common.keys import Keys
        c["el"].send_keys(Keys.ENTER); return True

    return [("click", webdriver_click), ("real mouse", cdp_mouse), ("script click", js_click),
            ("pointer on top", pointer_on_top), ("Enter key", enter_key)]


def find(driver, labels: List[str], scope_css: Optional[str] = None) -> List[Dict[str, Any]]:
    try:
        return list(driver.execute_script(_FIND_JS, [l.lower() for l in labels], scope_css) or [])
    except Exception:  # noqa: BLE001
        return []


def act(driver, engine, intent: str, labels: List[str], expect: Optional[Callable[[Any], bool]] = None,
        scope_css: Optional[str] = None, settle: float = 4.0, allow_final: bool = False,
        dismiss_first: bool = True, store: str = "") -> Dict[str, Any]:
    """Press the control for `intent`; verified. Returns {ok, how, text, tries, learned}.

    Learning memory (heal_memory): a press method / label text that worked before for this (store, intent) is TRIED
    FIRST. It only re-orders; every candidate still passes the NEVER_RE / FINAL_RE refusals below, the candidate set
    (top 3 found, not disabled) and the click kinds are unchanged."""
    tries: List[str] = []
    learned = _learned(store, intent)
    for round_no in range(2):
        if dismiss_first or round_no:
            dismiss_overlays(driver, engine, store)
        candidates = [c for c in find(driver, labels, scope_css) if not c.get("disabled")]
        if not candidates:
            tries.append("not on the page")
            time.sleep(1.0)
            continue
        for cand in _order_candidates(candidates[:3], learned):
            text = str(cand.get("text") or "")
            if NEVER_RE.search(text):
                tries.append(f"refused '{text[:30]}' (never pressed)")
                continue
            if FINAL_RE.search(text) and not allow_final:
                tries.append(f"refused '{text[:30]}' (a payment action)")
                continue
            pressed = False
            for how, method in _order_methods(_click_methods(driver), learned):
                if how == "Enter key":
                    try:
                        tag = str(driver.execute_script("return arguments[0].tagName", cand["el"]) or "")
                    except Exception:  # noqa: BLE001 - the element is gone: the page changed after all
                        if not pressed:  # learned order put Enter first: nothing of ours changed the page
                            break
                        return {"ok": True, "how": tries[-1].split(":")[0] if tries else how, "text": text,
                                "tries": tries, "learned": bool(learned["methods"] or learned["labels"])}
                    if not re.match(r"^(button|a|input)$", tag, re.I):
                        continue
                pressed = True
                before = _state(driver)
                try:
                    if not method(cand):
                        tries.append(f"{how}: no effect")
                        _remember(store, intent, how, "", False)
                        continue
                except Exception as exc:  # noqa: BLE001
                    if type(exc).__name__ == "AutomationCancelled":
                        raise
                    tries.append(f"{how}: {type(exc).__name__}")
                    _remember(store, intent, how, "", False)
                    continue
                end = time.time() + settle
                while time.time() < end:
                    time.sleep(0.4)
                    try:
                        ok = expect(driver) if expect else _moved(before, _state(driver))
                    except Exception:  # noqa: BLE001
                        ok = False
                    if ok:
                        used = bool(learned["methods"] or learned["labels"])
                        _remember(store, intent, how, text, True)
                        if how != "click" or round_no:
                            _log(engine, f"Healed '{intent}': pressed '{text[:40]}' by {how}"
                                         f"{' after closing a pop-up' if round_no else ''}"
                                         f"{' (learned order)' if used else ''} (tried: {'; '.join(tries[-4:]) or 'first try'}).", "INFO")
                        return {"ok": True, "how": how, "text": text, "tries": tries, "learned": used}
                tries.append(f"{how}: page did not change")
                _remember(store, intent, how, "", False)
            if pressed:
                _remember(store, intent, "", text, False)  # this label failed with every way of pressing
    _log(engine, f"Could not complete '{intent}' ({'; '.join(tries[-6:])}).", "WARNING")
    return {"ok": False, "how": "", "text": "", "tries": tries, "learned": bool(learned["methods"] or learned["labels"])}


# ---------------------------------------------------------------------------------------------------------------
# Learning memory glue (order only; never decides what may be pressed). Any failure here = default order.
# ---------------------------------------------------------------------------------------------------------------
_NO_LEARNING = {"methods": [], "labels": [], "demoted_methods": [], "demoted_labels": []}


def _mem():
    try:
        import heal_memory  # automation/ on sys.path (how the app and tests import heal)
    except ImportError:
        from . import heal_memory  # imported as automation.heal
    return heal_memory


def _learned(store: str, intent: str) -> Dict[str, List[str]]:
    try:
        got = _mem().best(store, intent)
        return {k: list(got.get(k) or []) for k in _NO_LEARNING}
    except Exception:  # noqa: BLE001
        return {k: [] for k in _NO_LEARNING}


def _remember(store: str, intent: str, how: str, text: str, ok: bool) -> None:
    try:
        _mem().record(store, intent, how, text, ok)
    except Exception:  # noqa: BLE001
        pass


def _order_methods(methods, learned):
    """Same (name, fn) pairs, learned ones first, demoted ones last."""
    try:
        names = _mem().order([n for n, _ in methods], learned["methods"], learned["demoted_methods"])
        by_name = dict(methods)
        if sorted(names) != sorted(by_name) or len(names) != len(methods):
            return methods
        return [(n, by_name[n]) for n in names]
    except Exception:  # noqa: BLE001
        return methods


def _order_candidates(candidates, learned):
    """Same candidates (a stable re-sort): text equal to a learned label first, demoted labels last."""
    try:
        norm = _mem().norm
        good, bad = learned["labels"], learned["demoted_labels"]
        if not good and not bad:
            return list(candidates)

        def rank(c):
            t = norm(c.get("text"))
            if t in good:
                return (0, good.index(t))
            return (2, 0) if t in bad else (1, 0)
        return sorted(candidates, key=rank)
    except Exception:  # noqa: BLE001
        return list(candidates)


# ---------------------------------------------------------------------------------------------------------------
# Pop-ups: one registry for all stores, decline controls only
# ---------------------------------------------------------------------------------------------------------------
OVERLAYS = [
    ("save card", re.compile(r"your card is not saved yet|save (this |your )?card|secure your card|tokeni[sz]e", re.I),
     ["continue without saving", "opt out for now", "not now", "maybe later", "skip", "no thanks", "don't save", "do not save"]),
    ("prime offer", re.compile(r"prime shopping edition|\bprime\b.{0,60}(free|trial|join|benefit)|join prime|try prime", re.I),
     ["no thanks", "not now", "skip", "continue without prime", "i don't want", "no, thanks"]),
    ("notifications", re.compile(r"notification|desktop updates|stay updated|allow .{0,30}to send", re.I),
     ["deny", "not now", "no thanks", "block", "later", "don't allow", "maybe later"]),
    ("location", re.compile(r"(detect|share|enable|use) (my |your )?(current )?location", re.I),
     ["not now", "no thanks", "later", "skip", "enter pincode"]),
    ("cookies", re.compile(r"\bcookies?\b", re.I), ["reject", "decline", "necessary only", "reject all"]),
    ("app download", re.compile(r"(download|get|open in) (the )?app|continue (in|on) (the )?app", re.I),
     ["not now", "continue on web", "continue in browser", "no thanks", "skip"]),
    ("need anything else", re.compile(r"need anything else\??", re.I), ["no thanks", "continue", "proceed to checkout"]),
    # 19 Dec 2026 (owner, brand stores): promo / chat pop-ups over a brand store's pages (Samsung 'Got questions? Chat
    # with us', Samsung Week offers, 'Amazing Additions' accessories, Apple offers). Closed with a decline or the X only;
    # an offer, add-on, plan or subscription is never accepted (NEVER_RE refuses those labels).
    ("promo", re.compile(r"got questions\??|chat with (us|an? (expert|agent))|samsung week|amazing additions|"
                         r"exclusive (offers?|deals?)|special offers?|limited[- ]time (offers?|deals?)|newsletter|"
                         r"(sign up|subscribe) (for|to) (our )?(offers|updates|deals|exclusive)", re.I),
     ["no thanks", "no, thanks", "not now", "maybe later", "skip", "close", "dismiss", "continue without"]),
]

# 18 Dec 2026 (UI-change resilience phase 1, T7). 13:19 live regression: Amazon's address chooser ('Select a delivery
# address ... Use my current location ... Deliver to this address') matched the global 'location' rule and was closed,
# cancelling the address change on profiles 7 and 8. Each pop-up kind now has the STORES it may act on and the page
# parts it must NEVER match. These are guards only: they can stop a close, never widen what is pressed.
ADDRESS_CHOOSER_RE = re.compile(
    r"deliver to this address|use this address|select a delivery address|choose a delivery address|"
    r"add a new (delivery )?address|your addresses|delivery addresses|saved addresses|deliver here|"
    r"select (a |your )?delivery location|change (delivery )?address|edit address", re.I)
_PAYMENT_METHODS = [re.compile(p, re.I) for p in (
    r"net ?banking", r"cash on delivery", r"\bupi\b", r"\bemi\b", r"credit (or|/|&) ?debit|debit (or|/) ?credit|"
    r"credit / debit", r"\bwallets?\b", r"pay later")]
CARD_FORM_RE = re.compile(r"card number|\bcvv\b|valid thru|expiry (date|month)|name on card", re.I)
UPI_QR_RE = re.compile(r"scan (the )?qr|qr code|\bupi\b", re.I)          # 19 Dec: Samsung's 'Scan QR & Pay' modal
OTP_RE = re.compile(r"\botp\b|one[- ]time password|verification code", re.I)
BRAND_STORES = ("samsung", "apple", "vivo", "oppo", "xiaomi")


def is_payment_selector(text: str) -> bool:
    """A store's list of payment methods (two or more methods named): never a pop-up to close."""
    return sum(1 for rx in _PAYMENT_METHODS if rx.search(text or "")) >= 2


_MUST_NOT = {
    "address chooser": lambda t: bool(ADDRESS_CHOOSER_RE.search(t)),
    "payment methods": is_payment_selector,
    "card form": lambda t: bool(CARD_FORM_RE.search(t)),
    "upi qr": lambda t: bool(UPI_QR_RE.search(t)),
    "otp": lambda t: bool(OTP_RE.search(t)),
}
# kind -> (stores it may act on (None = all), page parts it must never match). store '' (caller did not say) keeps
# the old all-stores behaviour; the must-not guards always apply.
OVERLAY_SCOPE: Dict[str, Any] = {
    "save card": (None, ("address chooser",)),
    "prime offer": (("amazon",), ("address chooser", "payment methods", "card form")),
    "notifications": (None, ("address chooser", "payment methods", "card form")),
    # Amazon's own 'Use my current location' lives in its address chooser: never a pop-up there (13:19)
    "location": (("flipkart", "jiomart", "croma", "reliance"), ("address chooser", "payment methods", "card form")),
    "cookies": (None, ("address chooser", "payment methods", "card form")),
    "app download": (None, ("address chooser", "payment methods", "card form")),
    "need anything else": (("amazon",), ("address chooser", "payment methods", "card form")),
    "promo": (BRAND_STORES, ("address chooser", "payment methods", "card form", "upi qr", "otp")),
}


def _store_key(store: str) -> str:
    s = (store or "").lower().strip()
    return "reliance" if s.startswith("reliance") else s.replace(" ", "")


def overlay_kind(store: str, text: str, only=None) -> Tuple[str, str]:
    """Which pop-up kind `text` (a dialog's visible words) is for `store`: (kind, '') to close it, ('', why) to leave it.
    Pure, so every rule is unit-tested with the words seen live."""
    key = _store_key(store)
    why = ""
    for name, rx, _declines in OVERLAYS:
        if only is not None and name not in only:
            continue
        if not rx.search(text or ""):
            continue
        stores, never = OVERLAY_SCOPE.get(name, (None, ()))
        if key and stores is not None and key not in stores:
            why = why or f"'{name}' is not a pop-up on {store}"
            continue
        hit = next((part for part in never if _MUST_NOT[part](text or "")), "")
        if hit:
            why = why or f"looks like the store's {hit}, not a '{name}' pop-up"
            continue
        return name, ""
    return "", why


def _overlay_declines(name: str) -> List[str]:
    return next((d for n, _rx, d in OVERLAYS if n == name), [])


def _overlay_rx(name: str):
    return next((rx for n, rx, _d in OVERLAYS if n == name), re.compile(r"(?!x)x"))


_DIALOGS_JS = r"""const vis = e => { const r = e.getBoundingClientRect(); const s = getComputedStyle(e);
  return r.width > 40 && r.height > 30 && s.visibility !== 'hidden' && s.display !== 'none' && +s.opacity > 0.05; };
const sel = '[role=dialog], [aria-modal=true], .a-popover, .modal, [class*=modal i], [class*=popup i], [class*=sheet i], [class*=overlay i], [class*=bubble i], [class*=promo-layer i]';
return [...document.querySelectorAll(sel)].filter(vis).map((d, i) => { d.setAttribute('data-heal-dialog', String(i));
  return [String(i), (d.innerText || '').replace(/\s+/g, ' ').trim().slice(0, 400)]; }).filter(x => x[1].length > 3).slice(0, 6);"""

_CLOSE_X_JS = r"""const d = document.querySelector('[data-heal-dialog="' + arguments[0] + '"]'); if (!d) return '';
const x = d.querySelector('[data-action=a-popover-close], .a-button-close, [aria-label=Close i], [aria-label=close i], [aria-label*=dismiss i], button.close, .close-btn, [class*=close i]');
if (!x) return ''; x.click(); return 'closed with X';"""


def dismiss_overlays(driver, engine=None, store: str = "", rounds: int = 3, only=None) -> List[str]:
    """Close pop-ups over the page with their DECLINE control (or their ✕). Returns what was closed. `only`: names of
    OVERLAYS kinds to act on (None = all)."""
    closed: List[str] = []
    for _ in range(rounds):
        try:
            dialogs = driver.execute_script(_DIALOGS_JS) or []
        except Exception:  # noqa: BLE001
            return closed
        acted = False
        for idx, text in dialogs:
            name, _why = overlay_kind(store, text, only)  # one kind per dialog; '' = leave it alone (scope / must-not)
            if not name:
                continue
            rx, declines = _overlay_rx(name), _overlay_declines(name)
            scope = f'[data-heal-dialog="{idx}"]'
            done = ""
            for cand in find(driver, declines, scope)[:2]:
                label = str(cand.get("text") or "")
                if NEVER_RE.search(label) or FINAL_RE.search(label):
                    continue
                for how, method in _click_methods(driver)[1:4]:  # real mouse, script click, pointer on top
                    try:
                        method(cand)
                    except Exception as exc:  # noqa: BLE001
                        if type(exc).__name__ == "AutomationCancelled":
                            raise
                        continue
                    time.sleep(0.8)
                    if not _dialog_still_there(driver, idx, rx):
                        done = f"'{label[:30]}' by {how}"
                        break
                if done:
                    break
            if not done:
                try:
                    how = driver.execute_script(_CLOSE_X_JS, idx) or ""
                    time.sleep(0.8)
                    if how and not _dialog_still_there(driver, idx, rx):
                        done = how
                except Exception:  # noqa: BLE001
                    pass
            if done:
                closed.append(name)
                acted = True
                _log(engine, f"Closed the store's '{name}' pop-up ({done}); nothing was accepted or saved.", "ACTION")
        if not acted:
            break
    return closed


# 19 Dec 2026 15:53 live (Samsung, Test only): the bottom-right chat prompt "Got questions? Chat with our experts for
# Samsung Week!" (also "Find your perfect Samsung Week deal here. Chat now", "Check for special offers, chat with us")
# stayed open. It is Sprinklr's proactive prompt: div.spr-chat__proactive-box holding a cross-origin iframe
# ('Proactive Prompt', name spr-chat__proactive-frame) - its words and × live inside that frame, so the dialog scan above
# never sees them. Known chat prompts: (name, box, frame inside it). The chat itself (#spr-chat__trigger-button
# 'Open chat') is never pressed.
CHAT_PROMPTS = [("Samsung chat prompt", ".spr-chat__proactive-box", "iframe[name='spr-chat__proactive-frame'], iframe")]
_CHAT_CLOSE_JS = r"""const ok = e => { const r = e.getBoundingClientRect(); return r.width > 4 && r.height > 4; };
const parts = e => [e.getAttribute('aria-label'), e.getAttribute('title'), e.innerText].filter(Boolean)
  .map(w => w.replace(/\s+/g, ' ').trim());
const closeWord = /^(close|dismiss|close prompt|close chat( prompt)?|×|✕|x)$/i, chatWord = /chat now|open|start|yes|accept/i;
const btn = [...document.querySelectorAll('button, [role=button], a, span, div')].filter(ok).find(e => {
  const p = parts(e); return p.some(w => closeWord.test(w)) && !p.some(w => chatWord.test(w)); });
if (!btn) return '';
btn.click(); return parts(btn).join(' ');"""
_SHOWN_JS = r"""return [...document.querySelectorAll(arguments[0])].filter(b => { const r = b.getBoundingClientRect();
  const s = getComputedStyle(b); return r.width > 20 && r.height > 20 && s.display !== 'none' && s.visibility !== 'hidden'; });"""


def close_chat_prompts(driver, engine=None, store: str = "") -> List[str]:
    """Close a chat prompt bubble: its own × inside its frame; if no × can be reached, the bubble is hidden on the
    page (no click, nothing accepted). Never opens the chat. Returns the prompts closed."""
    closed: List[str] = []
    for name, box_css, frame_css in CHAT_PROMPTS:
        try:
            boxes = driver.execute_script(_SHOWN_JS, box_css) or []
        except Exception:  # noqa: BLE001
            return closed
        for box in boxes:
            said, how = "", ""
            try:
                frame = box.find_element("css selector", frame_css)
                driver.switch_to.frame(frame)
                said = " ".join(str(driver.execute_script("return document.body ? document.body.innerText : ''") or "").split())
                pressed = driver.execute_script(_CHAT_CLOSE_JS) or ""
                how = f"its '{pressed}'" if pressed else ""
            except Exception as exc:  # noqa: BLE001
                if type(exc).__name__ == "AutomationCancelled":
                    raise
            finally:
                try:
                    driver.switch_to.default_content()
                except Exception:  # noqa: BLE001
                    pass
            time.sleep(0.5)
            try:
                if box in (driver.execute_script(_SHOWN_JS, box_css) or []):
                    driver.execute_script("arguments[0].style.setProperty('display', 'none', 'important');", box)
                    how = how + (" then " if how else "") + "hidden on the page (no × reachable)"
            except Exception:  # noqa: BLE001
                pass
            closed.append(name)
            _log(engine, f"Closed the {name}{' (' + repr(said[:70]) + ')' if said else ''} with {how or 'its ×'}; the chat "
                         "was not opened.", "ACTION")
    return closed


def _dialog_still_there(driver, idx: str, rx) -> bool:
    try:
        text = driver.execute_script(
            "const d = document.querySelector('[data-heal-dialog=\"' + arguments[0] + '\"]');"
            "if (!d) return ''; const r = d.getBoundingClientRect(); const s = getComputedStyle(d);"
            "return (r.width > 40 && s.display !== 'none' && s.visibility !== 'hidden') ? (d.innerText || '') : '';", idx) or ""
        return bool(rx.search(text))
    except Exception:  # noqa: BLE001
        return False


# ---------------------------------------------------------------------------------------------------------------
# Recovery ladder for an unexpected page
# ---------------------------------------------------------------------------------------------------------------
def recover(driver, engine, store: str, want: Callable[[Any], bool], last_good_url: str = "",
            labels: Optional[List[str]] = None, intent: str = "") -> str:
    """Try to get to a state where `want(driver)` is true: pop-ups → (press `labels`) → reload → last good page.
    Returns the rung that worked, or '' (the caller then moves on / stops honestly). Never touches payment."""
    try:
        if want(driver):
            return "already there"
    except Exception:  # noqa: BLE001
        pass
    if dismiss_overlays(driver, engine, store):
        if _safe(want, driver):
            return "closed a pop-up"
    if labels:
        r = act(driver, engine, intent or "continue", labels, expect=want, store=store, dismiss_first=False)
        if r["ok"]:
            return f"pressed '{r['text'][:30]}'"
    try:
        driver.refresh()
        time.sleep(4)
        dismiss_overlays(driver, engine, store)
        if _safe(want, driver):
            _log(engine, f"Healed: reloading the page fixed '{intent or 'the step'}'.", "INFO")
            return "reload"
    except Exception:  # noqa: BLE001
        pass
    if last_good_url:
        try:
            driver.get(last_good_url)
            time.sleep(4)
            dismiss_overlays(driver, engine, store)
            if labels:
                act(driver, engine, intent or "continue", labels, expect=want, store=store, dismiss_first=False)
            if _safe(want, driver):
                _log(engine, f"Healed: went back to {last_good_url[:60]} and redid '{intent or 'the step'}'.", "INFO")
                return "back to the last good page"
        except Exception:  # noqa: BLE001
            pass
    return ""


def _safe(fn, driver) -> bool:
    try:
        return bool(fn(driver))
    except Exception:  # noqa: BLE001
        return False


# ---------------------------------------------------------------------------------------------------------------
# 18 Dec 2026 (UI-change resilience phase 1, T15): per-page SAFETY ALLOW-LIST. On a page the checkout recognised
# (page_model names), only the control labels listed for that page may be pressed, matched EXACTLY (no prefix /
# contains). Money, consent and save words are refused even if someone lists them. A page with no list = press nothing.
# This is for the new-page handlers (checkout_states); act() keeps its own FINAL_RE / NEVER_RE refusals.
# ---------------------------------------------------------------------------------------------------------------
SAFE_PRESSES: Dict[str, List[str]] = {
    "amazon_itemselect": ["continue"],  # 1243_amz_p8_s.png: Amazon's own Continue (no limit named)
    "amazon_prime_upsell": ["no thanks", "no, thanks", "not now"],  # 123846_amazon_failure_p5.png (never Join)
    "save_card_sheet": ["continue without saving", "opt out for now", "not now", "maybe later", "skip", "no thanks"],
    "cart": ["proceed to buy", "proceed to checkout", "checkout"],
    # read-only pages: report what the store says, press nothing
    "amazon_dead_page": [], "flipkart_pay_refusal": [], "flipkart_payment_retry": [], "jiomart_cart_loading": [],
    "jiomart_cart_empty": [], "jiomart_cart_out_of_stock": [], "payment": [], "order_summary": [], "bank_otp": [], "upi_qr": [], "store_otp": [],
    "paid": [], "payment_failed": [], "captcha": [], "login": [], "off_store": [], "unknown": [], "blank": [],
}
# Never pressed by an allow-listed handler, whatever the list says (Pay / Join / Save / Agree / Subscribe ...).
ALWAYS_REFUSE_RE = re.compile(
    r"\b(pay|pay now|payment|place (your )?order|buy now|confirm|join|save|agree|i agree|accept|allow|subscribe|"
    r"sign ?up|enable|turn on|start (your )?(free )?trial|try prime|retry|add (to|a) |upgrade|yes)\b", re.I)


def _norm_label(text: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"^[^\w₹]+|[^\w₹]+$", "", str(text or ""))).strip().lower()


def may_press(state: str, label: str) -> Tuple[bool, str]:
    """(True, '') if `label` may be pressed on page `state`; else (False, plain reason). Pure."""
    norm = _norm_label(label)
    if not norm:
        return False, "no label"
    if ALWAYS_REFUSE_RE.search(norm) or FINAL_RE.search(norm) or NEVER_RE.search(norm):
        return False, f"'{label[:40]}' is a money / consent / save control (never pressed by the app's own choice)"
    allowed = SAFE_PRESSES.get(state)
    if allowed is None:
        return False, f"no press is allowed on an unlisted page ('{state}')"
    if norm not in allowed:
        return False, f"'{label[:40]}' is not on the allow-list for the '{state}' page"
    return True, ""


def press_allowed(driver, engine, state: str, scope_css: Optional[str] = None,
                  expect: Optional[Callable[[Any], bool]] = None, settle: float = 4.0, store: str = "") -> Dict[str, Any]:
    """Press ONE allow-listed control for page `state` (exact label), verified like act(). Returns
    {ok, text, how, refused: [...]}. Nothing outside SAFE_PRESSES[state] is ever pressed."""
    allowed = SAFE_PRESSES.get(state) or []
    refused: List[str] = []
    if not allowed:
        return {"ok": False, "text": "", "how": "", "refused": [f"nothing may be pressed on '{state}'"]}
    for cand in [c for c in find(driver, allowed, scope_css) if not c.get("disabled")][:4]:
        text = str(cand.get("text") or "")
        ok, why = may_press(state, text)
        if not ok:
            refused.append(why)
            continue
        for how, method in _click_methods(driver)[1:4]:  # real mouse, script click, pointer on top
            before = _state(driver)
            try:
                if not method(cand):
                    continue
            except Exception as exc:  # noqa: BLE001
                if type(exc).__name__ == "AutomationCancelled":
                    raise
                continue
            end = time.time() + settle
            while time.time() < end:
                time.sleep(0.4)
                try:
                    moved = expect(driver) if expect else _moved(before, _state(driver))
                except Exception:  # noqa: BLE001
                    moved = False
                if moved:
                    _remember(store, f"{state}: press", how, text, True)
                    return {"ok": True, "text": text, "how": how, "refused": refused}
            break  # pressed once with no visible effect: never press the same control again by another way
    return {"ok": False, "text": "", "how": "", "refused": refused}


# Amazon 'Make updates to your items' (/itemselect): the item's red note, the quantity (text 'Quantity: N' on
# 1243_amz_p8_s.png, a '- 1 +' stepper on 123500_amazon_failure_p1_s.png) and Amazon's Continue
_AMZ_ITEMSELECT_JS = r"""
const vis = e => e && (e.offsetWidth || e.offsetHeight);
const t = (document.body && document.body.innerText) || '';
if (!/\/itemselect/i.test(location.pathname) && !/make updates to your items/i.test(t)) return null;
const notes = [...document.querySelectorAll('div,span,p')].filter(e => vis(e) && e.childElementCount <= 2
  && /purchase limit|maximum allowable|limit for this item|no longer available|currently unavailable|out of stock|cannot be (shipped|delivered)/i.test(e.innerText || ''))
  .map(e => (e.innerText || '').replace(/\s+/g, ' ').trim()).sort((a, b) => a.length - b.length);
const cont = [...document.querySelectorAll('input[type=submit], button, span.a-button-text, a')].filter(e => vis(e)
  && /^continue$/i.test(((e.innerText || e.value || '') + '').trim()));
let qty = (t.match(/Quantity:\s*(\d+)/i) || [])[1] || '';
if (!qty) {  // the stepper: a lone number between a delete / minus control and a '+'
  const box = [...document.querySelectorAll('input[name*=quantity i], select[name*=quantity i]')].find(vis);
  if (box && /^\d+$/.test(String(box.value || '').trim())) qty = String(box.value).trim();
}
if (!qty) {
  const lone = [...document.querySelectorAll('span,div')].filter(e => vis(e) && e.childElementCount === 0
    && /^\d{1,2}$/.test((e.innerText || '').trim()));
  const inStepper = lone.find(e => { let n = e.parentElement; for (let i = 0; i < 3 && n; i++, n = n.parentElement) {
    if (n.querySelector('[aria-label*=increase i], [aria-label*=increment i], [data-a-selector=increment], button, [role=button]')
        && /\+/.test(n.innerText || '') && (n.innerText || '').replace(/\s+/g, '').length <= 6) return true; } return false; });
  if (inStepper) qty = inStepper.innerText.trim();
}
return {note: notes[0] || '', cont: cont[0] || null, qty};
"""


def amazon_itemselect_read(driver) -> Optional[Dict[str, Any]]:
    """{note, qty, cont} on Amazon's 'Make updates to your items' page, else None."""
    try:
        info = driver.execute_script(_AMZ_ITEMSELECT_JS)
    except Exception:  # noqa: BLE001
        return None
    return info if isinstance(info, dict) else None


def amazon_itemselect_message(note: str, qty: str) -> str:
    """The plain stop line for a named problem (bulk_fill.ITEM_NAMED_LIMIT reads 'at most N per order')."""
    limit = f" Amazon allows at most {qty} per order." if qty and re.search(r"limit|maximum", note, re.I) else ""
    return f"Amazon's 'Make updates to your items' page says: '{note[:160]}'.{limit} Nothing was ordered."


def amazon_checkout_interruptions(driver, engine=None) -> str:
    """18 Dec 2026 (client session): Amazon put things between the steps that a person simply skips:
    a 'Prime Shopping Edition at Rs 99' pop-up (-> No Thanks, never Join), save-card / other offers (-> decline), and
    the 'Make updates to your items' page (/itemselect). On that page: if Amazon names a limit / stock problem, raise it
    in Amazon's words (bulk then splits the units); else press its Continue once, like a person. Returns what was done
    ('' = nothing in the way). Never presses a FINAL_RE / NEVER_RE control."""
    done = []
    try:  # 13:19 live regression: Amazon's own address chooser ('Use my current location', 'Deliver to this address')
        # matched the 'location' pop-up rule and was closed, cancelling the address change. Leave it alone.
        # (Phase 1: dismiss_overlays itself now refuses it too - OVERLAY_SCOPE / ADDRESS_CHOOSER_RE.)
        chooser = driver.execute_script(
            "return [...document.querySelectorAll('[role=dialog],[aria-modal=true],.a-popover')].some(d => (d.offsetWidth||d.offsetHeight) "
            "&& /deliver to this address|use this address|select a delivery address|choose a delivery address|add a new delivery address|your addresses/i.test(d.innerText||''));")
    except Exception:  # noqa: BLE001
        chooser = False
    if chooser:
        return ""
    try:
        closed = dismiss_overlays(driver, engine, "amazon",
                                  only=("prime offer", "save card", "notifications", "app download", "need anything else"))
        if closed:
            done.append("closed " + ", ".join(closed))
    except Exception:  # noqa: BLE001
        pass
    info = amazon_itemselect_read(driver)
    if info:
        note = str(info.get("note") or "")
        if note:
            raise RuntimeError(amazon_itemselect_message(note, str(info.get("qty") or "")))
        btn = info.get("cont")
        if btn is not None:
            try:
                label = (btn.text or btn.get_attribute("value") or "").strip()
            except Exception:  # noqa: BLE001
                label = "Continue"
            if may_press("amazon_itemselect", label)[0]:
                try:
                    driver.execute_script("arguments[0].scrollIntoView({block:'center'}); arguments[0].click();", btn)
                    done.append("pressed Continue on 'Make updates to your items'")
                    time.sleep(3.0)
                except Exception:  # noqa: BLE001
                    pass
    if done and engine is not None:
        try:
            engine.log("Amazon: " + "; ".join(done) + ".", "ACTION")
        except Exception:  # noqa: BLE001
            pass
    return "; ".join(done)
