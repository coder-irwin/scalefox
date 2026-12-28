"""
Base Payment System Architecture for Scalefox Automation
Provides common card utilities, hardware clicks, DOM helpers,
and payment gateway verification across all 5 e-commerce platforms.
"""

import os
import re
import sys
import json
import time
import logging
from typing import List, Dict, Any, Optional
from selenium.webdriver.common.by import By
from selenium.webdriver.common.keys import Keys

logger = logging.getLogger("BasePaymentSystem")

DEFAULT_CARDS: List[Dict[str, Any]] = []

from order_log import ORDER_ID_RE  # noqa: E402  (one definition of the store order-ID shapes)


_ON_TARGET_JS = """
const e = arguments[0], at = document.elementFromPoint(arguments[1], arguments[2]);
if (!at) return false;
const box = n => (n.closest && n.closest('.a-button, button, a, [role=button], label')) || n;
return at === e || e.contains(at) || box(at) === box(e) || box(at).contains(e);
"""


class CardFormReached(Exception):
    """Card check mode: the store's card-entry form is on screen; the run stops before anything is typed."""


CARD_INPUT_CSS = ("input[autocomplete='cc-number'], input[name*='cardnumber' i], input[name*='card_number' i], "
                  "input[name*='cardNumber'], input[id*='cardnumber' i], input[placeholder*='card number' i], "
                  "input[aria-label*='card number' i], input[name='addCreditCardNumber']")


def select_all_key() -> str:
    """The select-all modifier for send_keys(select_all_key(), "a"): Command on macOS, Control on Windows / Linux.

    27 Dec 2026 (Windows fix): Command+A was hard-coded in the address / GST typing, so on Windows a prefilled field
    was not cleared and the new text was typed after the old one; Control+A (flipkart _type_into, amazon card fields)
    does not select on macOS (end users run Windows, where Cmd+A types nothing). The one helper for every select-all
    (payment systems, unified_automation, brand checkouts). Read at call time, so a test can patch sys.platform."""
    return Keys.COMMAND if sys.platform == "darwin" else Keys.CONTROL


# 27 Dec 2026 (money safety, JioMart / Reliance COD fail-open): clicking a GREYED Cash on Delivery row "succeeds" (the
# click lands) but selects nothing, and the order button then submits the PRE-SELECTED method (UPI). Before any COD
# Place / Confirm press the page must show a checked, enabled COD control.
COD_LABEL_RE = r"cash on delivery|pay on delivery|\bcod\b"
_COD_SELECTED_JS = r"""
const pat = /cash on delivery|pay on delivery|\bcod\b/i;
// 27 Dec 2026 (review R2-3): value / id must hold 'cod' as a WHOLE token ('cod', 'cod-option', 'pay_cod'); 'code',
// 'promoCode', 'pinCode', 'barcode' never count. The radio's group name is not looked at (a group 'pay-cod-prepaid' made
// a checked UPI radio read as COD) and checkboxes never count.
const codId = /(^|[^a-z])cod([^a-z]|$)|cash.?on.?delivery|pay.?on.?delivery/i;
const othersRe = /\b(UPI|Credit|Debit|Card|Net ?Banking|EMI|Wallet|Gift Card|Pay Later)\b/i;
// a COD option's own description may name UPI ("pay via cash/UPI upon receiving", JioMart's COD wording): not another method
const codNote = /(pay\s+(via|by|using|with)\s+)?cash\s*(\/|or|&)\s*upi(\s+(upon|on|at)\s+(receiving|delivery)[^.\n]*)?/gi;
const others = { test: t => othersRe.test(String(t || '').replace(codNote, ' ')) };
const vis = e => { const r = e.getBoundingClientRect(); return r.width > 0 && r.height > 0; };
for (const i of document.querySelectorAll('input[type=radio]')) {
  if (!i.checked || i.disabled || i.getAttribute('aria-disabled') === 'true' || i.closest('[aria-disabled=true], fieldset:disabled')) continue;
  if (codId.test(String(i.value || '')) || codId.test(String(i.id || ''))) return true;
  const lab = (i.labels && i.labels[0]) || i.closest('label');
  if (lab && pat.test(lab.innerText || '') && !others.test((lab.innerText || '').replace(new RegExp(pat.source, 'gi'), ' '))) return true;
  let row = i.parentElement;
  for (let k = 0; k < 3 && row; k++, row = row.parentElement) {
    if (row.querySelectorAll('input[type=radio]').length > 1) break;   // past this option's own row
    const t = row.innerText || '';
    if (t.length < 200 && pat.test(t) && !others.test(t.replace(new RegExp(pat.source, 'gi'), ' '))) return true;
  }
}
for (const e of document.querySelectorAll('[role=radio][aria-checked=true], [aria-selected=true]')) {
  if (vis(e) && pat.test((e.innerText || '').slice(0, 120)) && e.getAttribute('aria-disabled') !== 'true'
      && !others.test((e.innerText || '').slice(0, 120).replace(new RegExp(pat.source, 'gi'), ' '))) return true;
}
return false;
"""
_CONTROL_DISABLED_JS = r"""
const e = arguments[0];
const t = e.tagName === 'LABEL' ? (e.control || e.querySelector('input')) : e;
return !!((t && (t.disabled || t.getAttribute('aria-disabled') === 'true')) || e.getAttribute('aria-disabled') === 'true'
          || e.closest('[aria-disabled=true], fieldset:disabled'));
"""


def cod_is_selected(driver, wait: float = 3.0) -> bool:
    """True when the page shows a checked, enabled Cash on Delivery radio (by a whole-token 'cod' value / id, its own
    label or its own row; or an aria-checked / aria-selected COD option). Waits up to `wait` seconds for the store's own
    script."""
    end = time.time() + max(0.0, wait)
    while True:
        try:
            if driver.execute_script(_COD_SELECTED_JS):
                return True
        except Exception:
            pass
        if time.time() >= end:
            return False
        time.sleep(0.25)


def control_disabled(driver, el) -> bool:
    """A disabled radio / input, or a label whose radio is disabled (a greyed payment option): never 'select' it."""
    try:
        return bool(driver.execute_script(_CONTROL_DISABLED_JS, el))
    except Exception:
        pass
    try:
        return el.is_enabled() is False
    except Exception:
        return False


def card_form_visible(driver) -> bool:
    """True when a card-number field is visible in the page or any of its frames (nothing is typed)."""
    def here() -> bool:
        try:
            return any(e.is_displayed() for e in driver.find_elements(By.CSS_SELECTOR, CARD_INPUT_CSS))
        except Exception:
            return False
    try:
        driver.switch_to.default_content()
        if here():
            return True
        for frame in driver.find_elements(By.TAG_NAME, "iframe"):
            try:
                driver.switch_to.default_content()
                driver.switch_to.frame(frame)
                if here():
                    return True
            except Exception:
                continue
    finally:
        try:
            driver.switch_to.default_content()
        except Exception:
            pass
    return False


def stop_if_card_check(driver, engine, store: str) -> None:
    """In card check mode: wait for the card-entry form, then stop the run (no card details typed)."""
    if not (getattr(engine, "run_context", None) or {}).get("card_form_check"):
        return
    for _ in range(20):
        if card_form_visible(driver):
            raise CardFormReached(f"CARD CHECK PASSED: {store}'s card-entry form is on screen. "
                                  "Stopped here: no card number, expiry or CVV was typed and nothing was ordered.")
        time.sleep(0.5)
    raise RuntimeError(f"Card check: {store} did not show a card-number field after choosing card payment. Nothing was ordered.")


# --- Saved cards (9 Dec 2026, "both, saved first"): a card saved on the store account is found by its last 4 digits;
# the CVV / OTP are typed by the person in the visible window unless the local cards file has the full details.

# 27 Dec 2026 (edge-case review R2-4): the old picker climbed 6 levels from the shortest masked-number text and took the
# FIRST radio under that ancestor (with two saved cards: often the other card's radio), matched a saved BANK ACCOUNT
# 'XXXX1234' as card 1234, never read the choice back, and the CVV went into the first CVV box on the page. Now one
# card ROW is found (the largest ancestor that still holds exactly one masked number), it must look like a card
# (card / Visa / Mastercard / RuPay ... wording, never a bank account / UPI ID row), its own radio is clicked, the
# checked radio is read back from that row, and the CVV goes into that row's own CVV box.
_CARD_ROW_JS = r"""
const last4 = arguments[0];
const maskedAny = /(?:[\u2022\u25cf*xX\u00b7]\s*){2,}[\s-]*\d{4}\b|ending\s+(?:in|with)\s+\d{4}\b/gi;
const mine = new RegExp('(?:(?:[\u2022\u25cf*xX\u00b7]\\s*){2,}[\\s-]*|ending\\s+(?:in|with)\\s+|card\\s+no\\.?\\s*)' + last4 + '\\b', 'i');
const cardWord = /\b(card|visa|master\s*card|mastercard|rupay|amex|american express|maestro|diners|discover|credit|debit)\b/i;
const notCard = /\b(a\/c|acct|account|savings|current account|upi|vpa|bank account)\b|@/i;
const visible = e => !!(e.offsetWidth || e.offsetHeight || e.getClientRects().length);
const text = e => (e.innerText || '').replace(/\s+/g, ' ');
const count = e => ((text(e).match(maskedAny)) || []).length;
const rowOf = el => {   // the largest ancestor holding exactly one masked number (this card's own row)
  let row = el, n = el;
  while (n && n.parentElement && n.parentElement !== document.body && count(n.parentElement) <= 1) { n = n.parentElement; row = n; }
  return row;
};
const hits = [...document.querySelectorAll('label, li, div, span, p, td, button, [role=radio], [role=button]')]
  .filter(e => visible(e) && mine.test(text(e)) && text(e).length < 400);
const rows = [];
for (const h of hits) { const r = rowOf(h); if (count(r) === 1 && !rows.includes(r)) rows.push(r); }
const cards = rows.filter(r => !rows.some(o => o !== r && r.contains(o)))
  .filter(r => cardWord.test(text(r)) && !notCard.test(text(r).replace(cardWord, ' ')));
if (!cards.length) return null;
if (cards.length > 1) return 'AMBIGUOUS';
const row = cards[0];
const radio = row.querySelector('input[type=radio], [role=radio]');
return {row: row, radio: radio};
"""
_CARD_ROW_SELECTED_JS = r"""
const row = arguments[0];
if (!row || !row.isConnected) return false;
const r = row.querySelector('input[type=radio], [role=radio]');
if (!r) return null;   // a row with no radio of its own: the store shows the choice another way
const on = x => x.matches('input') ? x.checked : x.getAttribute('aria-checked') === 'true';
if (!on(r)) return false;
// no OTHER checked radio in the same group / list says something else is the chosen instrument
const group = r.name ? [...document.querySelectorAll('input[type=radio]')].filter(x => x.name === r.name) : [];
return !group.some(x => x !== r && x.checked);
"""
_CVV_IN_ROW_JS = r"""
const row = arguments[0];
const visible = e => !!(e.offsetWidth || e.offsetHeight || e.getClientRects().length);
const isCvv = e => visible(e) && !e.disabled && /cvv|cvc|security.?code|card.?verification/i.test([e.name, e.id,
  e.placeholder, e.getAttribute('aria-label'), e.getAttribute('autocomplete')].join(' '));
if (row && row.isConnected) { const own = [...row.querySelectorAll('input')].find(isCvv); if (own) return own; }
// no box inside the row: the ONE CVV box on the page, and only when it sits in no other card's row
const maskedAny = /(?:[\u2022\u25cf*xX\u00b7]\s*){2,}[\s-]*\d{4}\b/;
const all = [...document.querySelectorAll('input')].filter(isCvv);
if (all.length !== 1) return null;
let n = all[0].parentElement;
for (let i = 0; n && i < 6 && n !== document.body; i++, n = n.parentElement) {
  if (maskedAny.test((n.innerText || '')) && !(row && (n.contains(row) || row.contains(n)))) return null;
}
return all[0];
"""
# The old single-shot picker, still used inside Croma's Juspay frame (croma_payment.py, not part of this fix).
_SAVED_CARD_JS = r"""
const last4 = arguments[0];
const masked = new RegExp('(?:[•*xX·]{2,}[\\s-]*|ending\\s+(?:in|with)\\s+|card\\s+no\\.?\\s*)' + last4 + '\\b', 'i');
const visible = e => !!(e.offsetWidth || e.offsetHeight || e.getClientRects().length);
const hits = [...document.querySelectorAll('label, li, div, span, p, td, button, [role=radio], [role=button]')]
  .filter(e => visible(e) && masked.test((e.innerText || '').replace(/\s+/g, ' ')) && (e.innerText || '').length < 400);
if (!hits.length) return null;
hits.sort((a, b) => (a.innerText || '').length - (b.innerText || '').length);
const row = hits[0];
let node = row;
for (let i = 0; i < 6 && node; i++, node = node.parentElement) {
  const radio = node.querySelector && node.querySelector('input[type=radio]');
  if (radio) return radio;
}
return row;
"""


def card_last4(card: Dict[str, Any]) -> str:
    number = re.sub(r"\D", "", str(card.get("number", "")))
    return number[-4:] if number else re.sub(r"\D", "", str(card.get("last4", "")))[-4:]


def card_has_full_details(card: Dict[str, Any]) -> bool:
    number = re.sub(r"\D", "", str(card.get("number", "")))
    return len(number) >= 12 and bool(str(card.get("expiry", "")).strip()) and bool(str(card.get("cvv", "")).strip())


# 27 Dec 2026 (edge-case review R1-1 / R2 P1 / C4 / C8): once a run has pressed a store's FINAL button (Place your
# order, Pay now, Pay with card, CONFIRM ORDER, Pay ₹…), that order may exist on the store. The press is noted in the run
# context so that (a) no final button is pressed again in that run, (b) a later error never says "Nothing was ordered",
# and (c) bulk never retries the unit automatically - also when the approval pause is switched off
# (AUTOMATION_REQUIRE_FINAL_APPROVAL=0, where engine.final_approved stays False).
FINAL_PRESSED_KEY = "final_pressed"


def note_final_press(engine, label: str = "") -> None:
    """Record that this run pressed a final order / pay button (label = the button's words, for the log)."""
    ctx = getattr(engine, "run_context", None)
    if isinstance(ctx, dict):
        ctx[FINAL_PRESSED_KEY] = str(label or "final button")[:80]


def final_pressed(engine) -> bool:
    """True once this run approved or pressed a final button, or the store kept an order from it (unpaid_store_order,
    the H2/H3 contract): the order may exist on the store."""
    if getattr(engine, "final_approved", False) is True:
        return True
    ctx = getattr(engine, "run_context", None)
    return isinstance(ctx, dict) and bool(ctx.get(FINAL_PRESSED_KEY) or isinstance(ctx.get("unpaid_store_order"), dict))


def _in_each_document(driver, visitor, depth: int = 2):
    """Run visitor(driver) on the page and on its (nested) frames until it returns something truthy."""
    try:
        found = visitor(driver)
        if found:
            return found
    except Exception as exc:  # noqa: BLE001
        if type(exc).__name__ == "AutomationCancelled":  # Stop pressed during an approval pause is never swallowed
            raise
    if depth <= 0:
        return None
    try:
        frames = [f for f in driver.find_elements(By.CSS_SELECTOR, "iframe") if f.is_displayed()]
    except Exception:
        return None
    for frame in frames:
        try:
            driver.switch_to.frame(frame)
            found = _in_each_document(driver, visitor, depth - 1)
            if found:
                return found
        except Exception:
            pass
        finally:
            try:
                driver.switch_to.parent_frame()
            except Exception:
                pass
    return None


# ---- 17 Dec 2026 (live client order, Flipkart card): save-card prompts and the final pay button, generic -----------
# Every store's card path can show a "save / secure / tokenise your card (RBI guidelines)" prompt before the bank step,
# with a decline control worded 'Maybe later' (Flipkart), 'Continue without saving' (Amazon), 'Not now', 'Skip', 'No
# thanks' or "Don't save" (gateways). The decline is clicked ONLY when the prompt wording is on the same document; a
# bare 'Skip' elsewhere is never touched. The final pay button is matched by its wording on every store: 'Pay ₹1,234',
# 'Pay with (debit|credit )?card **1234', 'Pay now', 'Place your order', 'Make payment', 'Proceed to pay',
# 'Confirm & Pay'; never a UPI / QR / Pay Later / wallet / EMI row.
SAVE_CARD_PROMPT_RE = re.compile(r"secure your card|save (?:this )?card|tokeni[sz]e|rbi guidelines", re.I)
SAVE_CARD_DECLINE_RE = re.compile(r"maybe later|not now|skip|continue without saving|no thanks|don[’']?t save|"
                                  r"opt[\s-]*out(?:\s+for\s+now)?", re.I)  # 17 Dec 14:08: Juspay 'Opt out for now' (Croma)
# the decline control is never a save/secure/agree control, whatever else its text says
SAVE_CARD_KEEP_RE = re.compile(r"\b(?:save (?:this |my |your )?card|secure (?:this |my |your )?card|yes|agree|accept|tokeni[sz]e)", re.I)
PAY_BUTTON_RE = re.compile(
    r"^(?:pay\s*(?:₹|rs\.?|inr|\$|usd|us\$)\s*[\d,]+(?:\.\d+)?(?:\s*(?:now|securely))?"
    r"|pay with (?:debit |credit |debit/credit |credit/debit )?card(?:\s*\*+\s*\d{4})?"
    r"|pay now|place (?:your )?order(?: (?:and|&) pay)?|make (?:a )?payment|proceed to pay(?:ment)?|confirm (?:&|and) pay)$",
    re.I)
PAY_BUTTON_SKIP_RE = re.compile(r"upi|\bqr\b|pay by|pay later|phonepe|gpay|google pay|paytm|net ?banking|\bemi\b|wallet|"
                                r"gift card|resend|cash on delivery|\bcod\b", re.I)

# 27 Dec 2026 (Phase B, replica proof): the store's own words when it refuses the CARD itself (expired, wrong CVV,
# card type not accepted). Without them the run waited for a bank OTP that never comes, or pressed Pay a second time.
# One pattern, used by Python (re) and by the page scripts (JS RegExp source: no '/' and no look-behind in it). Static
# small print such as "Amex cards are not accepted" does not match: the card must be "this / your / the card".
CARD_REFUSAL_PATTERN = (
    r"(?:card|expiry date)[^.\n]{0,40}\b(?:has|is|was) expired\b|\bexpired card\b|\bcard (?:has )?expired\b"
    r"|(?:cvv|cvc|security code)[^.\n]{0,40}\b(?:incorrect|invalid|wrong|not valid)\b"
    r"|\b(?:incorrect|invalid|wrong) (?:cvv|cvc|security code)\b"
    r"|\b(?:this|your|the) card(?: type)?[^.\n]{0,30}\bnot (?:accepted|supported)\b"
    r"|\bcard type (?:is )?(?:not (?:accepted|supported)|unsupported)\b")
CARD_REFUSAL_RE = re.compile(CARD_REFUSAL_PATTERN, re.I)
# the whole sentence around it (page scripts: `t.match(/<this>/i)` on innerText, which keeps its line breaks)
CARD_REFUSAL_SENTENCE_JS = r"[^.\n]*(?:" + CARD_REFUSAL_PATTERN + r")[^.\n]*"


def card_refusal_words(text: str) -> str:
    """The store's sentence refusing the card ('The card you entered has expired'), '' when there is none."""
    for line in str(text or "").splitlines():
        if not CARD_REFUSAL_RE.search(line):
            continue
        for sentence in re.split(r"(?<=[.!?])\s+", line.strip()):
            if CARD_REFUSAL_RE.search(sentence):
                return " ".join(sentence.split()).rstrip(".")[:160]
    return ""


def page_card_refusal(driver) -> str:
    """card_refusal_words of the current document's visible text."""
    try:
        return card_refusal_words(driver.execute_script("return document.body ? document.body.innerText : ''") or "")
    except Exception:  # noqa: BLE001
        return ""


# The message a card form shows under its fields (role=alert / aria-live / an error box), for a refusal worded in a way
# CARD_REFUSAL_PATTERN does not know: the store's words are quoted instead of pressing Pay again.
_CARD_FORM_MESSAGE_JS = r"""
const vis = e => { const r = e.getBoundingClientRect(); const st = getComputedStyle(e);
  return r.width > 0 && r.height > 0 && st.visibility !== 'hidden' && st.display !== 'none'; };
const els = [...document.querySelectorAll('[role=alert], [aria-live=assertive], [class*=error i], [class*=invalid i], '
  + '[id*=error i], [id$=err i], [id^=err i]')].filter(vis);
for (const e of els) { const t = (e.innerText || '').replace(/\s+/g, ' ').trim(); if (t.length >= 6 && t.length <= 200) return t; }
return '';
"""


def card_form_message(driver) -> str:
    """The error line shown in the current document's card form, or ''."""
    try:
        return str(driver.execute_script(_CARD_FORM_MESSAGE_JS) or "").strip()[:200]
    except Exception:  # noqa: BLE001
        return ""


def split_expiry(expiry: str):
    """(MM, YY) from a saved expiry: '12/30', '12/2030', '1/30', '12-2030', '1230', '122030'. None when it is not a
    month and a year (12/2030 used to become 12/20 when the digits were cut by position)."""
    text = str(expiry or "").strip()
    m = re.fullmatch(r"(\d{1,2})\s*[/\-.\s]\s*(\d{2}|\d{4})", text)
    if m:
        month, year = m.group(1), m.group(2)
    else:
        digits = re.sub(r"\D", "", text)
        if len(digits) == 4:
            month, year = digits[:2], digits[2:]
        elif len(digits) == 6:
            month, year = digits[:2], digits[2:]
        else:
            return None
    if not 1 <= int(month) <= 12:
        return None
    if len(year) == 4:
        if not year.startswith("20"):
            return None
        year = year[2:]
    return month.zfill(2), year

# The decline control must sit in the prompt's OWN container (up to 6 ancestors of the element that carries the
# prompt wording, never the whole page): a static 'save card as per RBI guidelines' line plus an unrelated 'Not now'
# elsewhere on the page is not a prompt and nothing is clicked.
_SAVE_CARD_DECLINE_JS = r"""
const promptRe = new RegExp(arguments[0], 'i'), declineRe = new RegExp(arguments[1], 'i'), keepRe = new RegExp(arguments[2], 'i');
const text = document.body ? document.body.innerText : '';
if (!promptRe.test(text)) return null;
const vis = e => { const r = e.getBoundingClientRect(); const st = getComputedStyle(e);
  return r.width > 20 && r.height > 10 && st.visibility !== 'hidden' && st.display !== 'none' && Number(st.opacity) !== 0; };
const label = e => ((e.innerText || e.value || e.getAttribute('aria-label') || '') + '').replace(/\s+/g, ' ').trim();
const real = e => /^(button|a|input)$/i.test(e.tagName) || e.getAttribute('role') === 'button';
// the smallest visible elements whose text carries the prompt wording
const carriers = [...document.querySelectorAll('body *')].filter(e => vis(e) && promptRe.test(e.innerText || e.value || '')
  && ![...e.children].some(c => promptRe.test(c.innerText || '')));
const declineIn = root => {
  const hits = [...root.querySelectorAll('button, a, [role=button], input[type=button], input[type=submit], span, div, label, p')]
    .filter(e => vis(e) && !e.disabled && e.getAttribute('aria-disabled') !== 'true')
    .map(e => [e, label(e)])
    .filter(([e, t]) => t && t.length <= 40 && declineRe.test(t) && !keepRe.test(t));
  hits.sort((a, b) => ((real(b[0]) ? 1 : 0) - (real(a[0]) ? 1 : 0)) || (a[1].length - b[1].length));
  return hits.length ? hits[0][0] : null;
};
for (const carrier of carriers) {
  let node = carrier;
  for (let level = 0; node && node !== document.body && node !== document.documentElement && level < 6; node = node.parentElement, level++) {
    const hit = declineIn(node);
    if (hit) return hit;
  }
}
return null;
"""
_PAY_BUTTON_JS = r"""
const want = new RegExp(arguments[0], 'i'), skip = new RegExp(arguments[1], 'i'), last4 = arguments[2] || '';
const vis = e => { const r = e.getBoundingClientRect(); const st = getComputedStyle(e);
  return r.width > 40 && r.height > 16 && st.visibility !== 'hidden' && st.display !== 'none' && Number(st.opacity) !== 0; };
const label = e => ((e.innerText || e.value || e.getAttribute('aria-label') || '') + '').replace(/\s+/g, ' ').trim();
const hits = [...document.querySelectorAll('button, input[type=submit], input[type=button], a, [role=button], div, span')]
  .filter(e => vis(e) && !e.disabled && e.getAttribute('aria-disabled') !== 'true')
  .map(e => [e, label(e)])
  .filter(([e, t]) => t && t.length <= 48 && want.test(t) && !skip.test(t)
          && (!last4 || !/\*\s*\d{4}$/.test(t) || t.endsWith(last4)));
const real = e => /^(button|a|input)$/i.test(e.tagName) || e.getAttribute('role') === 'button';
hits.sort((a, b) => ((real(b[0]) ? 1 : 0) - (real(a[0]) ? 1 : 0)) || (a[1].length - b[1].length));
return hits.length ? hits[0][0] : null;
"""


def _plain_click(driver, el) -> bool:
    try:
        driver.execute_script("arguments[0].scrollIntoView({block: 'center'});", el)
    except Exception:  # noqa: BLE001
        pass
    try:
        el.click()
        return True
    except Exception:  # noqa: BLE001
        try:
            driver.execute_script("arguments[0].click();", el)
            return True
        except Exception:  # noqa: BLE001
            return False


def _element_label(driver, el) -> str:
    try:
        return str(driver.execute_script(
            "const e = arguments[0]; return ((e.innerText || e.value || e.getAttribute('aria-label') || '') + '')"
            ".replace(/\\s+/g, ' ').trim();", el) or "")
    except Exception:  # noqa: BLE001
        return ""


def save_card_prompt_visible(driver, search_frames: bool = True) -> bool:
    """A 'save / secure / tokenise your card' prompt WITH its own decline control is on the current document (or a
    frame). Static small print about saving the card, with no decline control next to it, is not a prompt."""
    def check(current):
        return find_save_card_decline(current) is not None
    if not search_frames:
        return check(driver)
    return bool(_in_each_document(driver, check))


def find_save_card_decline(driver):
    """The decline control of a save-card prompt in the CURRENT document, or None (no prompt wording -> None)."""
    try:
        return driver.execute_script(_SAVE_CARD_DECLINE_JS, SAVE_CARD_PROMPT_RE.pattern, SAVE_CARD_DECLINE_RE.pattern,
                                     SAVE_CARD_KEEP_RE.pattern)
    except Exception:  # noqa: BLE001
        return None


def decline_save_card_prompt(driver, clicker=None, search_frames: bool = True) -> bool:
    """Click the decline control ('Maybe later' / 'Not now' / 'Skip' / 'Continue without saving' / 'No thanks' /
    "Don't save") of a save-card prompt on the current document or its frames. False when there is no such prompt."""
    click = clicker or _plain_click

    def attempt(current) -> bool:
        el = find_save_card_decline(current)
        return el is not None and bool(click(current, el))

    if not search_frames:
        try:
            return attempt(driver)
        except Exception:  # noqa: BLE001
            return False
    return bool(_in_each_document(driver, attempt))


# 27 Dec 2026 (owner rule: the store's "save card" is always declined; H4 replica proof): a PRE-TICKED "save this card"
# checkbox INSIDE the card form (Amazon's add-card popup, Flipkart's card form, JioOnePay) was left ticked at Pay.
# Only a box labelled like saving / remembering the card is touched; the purchase T&C box ("I agree to the Terms and
# Conditions") never is.
SAVE_CARD_BOX_RE = re.compile(SAVE_CARD_PROMPT_RE.pattern + r"|remember (?:this |my |your )?card|"
                              r"save (?:this |my |your )?card|securely save|save card details|keep (?:this |my )?card", re.I)
PURCHASE_TERMS_RE = re.compile(r"terms|conditions|t\s*&\s*c\b|polic(?:y|ies)", re.I)
_SAVE_VERB_RE = re.compile(r"\b(?:save|saving|remember|secure|securely|tokeni[sz]e|keep)\b[^.]{0,30}\bcard", re.I)
_SAVE_BOXES_JS = r"""
const untick = arguments[0] === true;
const vis = e => !!e && !!(e.offsetWidth || e.offsetHeight || e.getClientRects().length)
  && getComputedStyle(e).visibility !== 'hidden';
const own = (b) => {
  // the box's OWN label: <label for>, the wrapping <label>, aria-label(ledby), else the nearest small container
  const parts = [];
  if (b.labels) for (const l of b.labels) parts.push(l.innerText || '');
  const wrap = b.closest && b.closest('label'); if (wrap) parts.push(wrap.innerText || '');
  parts.push(b.getAttribute('aria-label') || '');
  if (!b.matches('input')) parts.push(b.innerText || '');   // an ARIA box carries its own text
  const by = b.getAttribute('aria-labelledby');
  if (by) for (const id of by.split(/\s+/)) { const l = document.getElementById(id); if (l) parts.push(l.innerText || ''); }
  let text = parts.join(' ').replace(/\s+/g, ' ').trim();
  if (!text) {
    let n = b.parentElement;
    for (let i = 0; n && i < 3; i++, n = n.parentElement) {
      const t = (n.innerText || '').replace(/\s+/g, ' ').trim();
      if (n.querySelectorAll('input[type=checkbox], [role=checkbox]').length > 1 || t.length > 200) break;
      if (t) { text = t; break; }
    }
  }
  return text;
};
const isChecked = b => b.matches('input') ? !!b.checked : b.getAttribute('aria-checked') === 'true';
const shown = b => vis(b) || (b.labels && [...b.labels].some(vis)) || vis(b.closest && b.closest('label')) || vis(b.parentElement);
const out = [];
for (const b of document.querySelectorAll('input[type=checkbox], [role=checkbox]')) {
  if (!shown(b) || !isChecked(b)) continue;
  out.push({box: b, label: own(b)});
}
return out.map(x => [x.box, x.label.slice(0, 160)]);
"""


def _save_card_box_label(label: str) -> bool:
    """A 'save card' box (never the purchase T&C box, even when the T&C line mentions the card)."""
    if not SAVE_CARD_BOX_RE.search(label or ""):
        return False
    return not (PURCHASE_TERMS_RE.search(label) and not _SAVE_VERB_RE.search(label))


def _each_document(driver, visitor, depth: int = 2) -> None:
    """visitor(driver) on the page and on every (nested) frame; unlike _in_each_document it never stops early."""
    visitor(driver)
    if depth <= 0:
        return
    try:
        frames = driver.find_elements(By.CSS_SELECTOR, "iframe, frame")
    except Exception:  # noqa: BLE001
        return
    for frame in frames:
        try:
            driver.switch_to.frame(frame)
        except Exception:  # noqa: BLE001
            continue
        try:
            _each_document(driver, visitor, depth - 1)
        finally:
            try:
                driver.switch_to.parent_frame()
            except Exception:  # noqa: BLE001
                pass


def untick_save_card_boxes(driver, store: str = "The store", engine=None) -> int:
    """Untick every ticked 'save / remember / securely save this card' checkbox on the page and in its frames, then read
    them back. Returns how many were unticked. Raises when a box stays ticked ('... could not untick 'save card'.
    Nothing was paid.'): Pay is never pressed with the store's save-card box ticked."""
    unticked, stuck = [], []

    def visit(current) -> None:
        try:
            found = current.execute_script(_SAVE_BOXES_JS) or []
        except Exception:  # noqa: BLE001
            return
        for box, label in found:
            if not _save_card_box_label(str(label or "")):
                continue
            for how in ("click", "label", "js"):
                try:
                    if how == "click":
                        current.execute_script("arguments[0].scrollIntoView({block: 'center'});", box)
                        try:
                            box.click()
                        except Exception:  # noqa: BLE001  (a styled box hides the input: its label takes the click)
                            current.execute_script("arguments[0].click();", box)
                    elif how == "label":
                        current.execute_script("const b = arguments[0]; const l = (b.labels && b.labels[0]) || b.closest('label');"
                                               " if (l) l.click();", box)
                    else:
                        current.execute_script(
                            "const b = arguments[0]; if (b.matches('input')) { b.checked = false;"
                            " b.dispatchEvent(new Event('input', {bubbles: true})); b.dispatchEvent(new Event('change', {bubbles: true})); }"
                            " else { b.click(); }", box)
                except Exception:  # noqa: BLE001
                    pass
                time.sleep(0.2)
                try:
                    still = bool(current.execute_script(
                        "const b = arguments[0]; return b.matches('input') ? !!b.checked : b.getAttribute('aria-checked') === 'true';", box))
                except Exception:  # noqa: BLE001
                    still = True
                if not still:
                    unticked.append(label)
                    break
            else:
                stuck.append(label)

    try:
        driver.switch_to.default_content()
    except Exception:  # noqa: BLE001
        pass
    try:
        _each_document(driver, visit)
        # read back: no ticked save-card box may be left anywhere (a store re-render could tick it again)
        left = []

        def check(current) -> None:
            try:
                found = current.execute_script(_SAVE_BOXES_JS) or []
            except Exception:  # noqa: BLE001
                return
            left.extend(label for _box, label in found if _save_card_box_label(str(label or "")))
        try:
            driver.switch_to.default_content()
        except Exception:  # noqa: BLE001
            pass
        _each_document(driver, check)
    finally:
        try:
            driver.switch_to.default_content()
        except Exception:  # noqa: BLE001
            pass
    if stuck or left:
        label = (stuck or left)[0]
        raise RuntimeError(f"{store} could not untick 'save card' ('{label[:80]}' stayed ticked), so Pay was not "
                           "pressed. Nothing was paid.")
    if unticked and engine is not None:
        engine.log(f"Unticked {store}'s 'save card' box ({unticked[0][:60]}): the card is not stored on the store.", "INFO")
    return len(unticked)


def find_pay_button(driver, last4: str = ""):
    """The final pay button of the CURRENT document by its wording (see PAY_BUTTON_RE), or None. With last4, a
    'Pay with card **1234' button must end in that card's digits."""
    try:
        return driver.execute_script(_PAY_BUTTON_JS, PAY_BUTTON_RE.pattern, PAY_BUTTON_SKIP_RE.pattern, last4 or "")
    except Exception:  # noqa: BLE001
        return None


def click_pay_button(driver, last4: str = "", clicker=None, search_frames: bool = True) -> bool:
    """Click the final pay button in the current document or its frames. Wordings that review_guard's own list does
    not know ('Make payment', 'Confirm & Pay') are put through its approval pause first, so no new wording skips it."""
    click = clicker or _plain_click

    def attempt(current) -> bool:
        el = find_pay_button(current, last4)
        if el is None:
            return False
        label = _element_label(current, el)
        try:
            import review_guard
            if label and not review_guard.FINAL_RE.search(label):
                review_guard.confirm_final(current, label)
        except ImportError:
            pass
        return bool(click(current, el))

    if not search_frames:
        try:
            return attempt(driver)
        except Exception as exc:  # noqa: BLE001
            if type(exc).__name__ == "AutomationCancelled":
                raise
            return False
    return bool(_in_each_document(driver, attempt))


_LAST_CARD_ROW: Dict[int, Any] = {}  # id(driver) -> the chosen card's row (the CVV goes into ITS box)


def select_saved_card_generic(driver, last4: str) -> bool:
    """Choose the saved CARD whose masked number ends in last4 (page or payment iframes) and read the choice back.
    False when no such card row exists (a bank-account / UPI row with the same digits does not count) or the row's own
    radio did not become the checked one. Raises when two card rows end in the same digits (never guess). Nothing is
    typed."""
    if not re.fullmatch(r"\d{4}", last4 or ""):
        return False
    _LAST_CARD_ROW.pop(id(driver), None)

    def visit(current):
        found = current.execute_script(_CARD_ROW_JS, last4)
        if found == "AMBIGUOUS":
            raise ValueError(f"two saved cards end in {last4}")
        if not isinstance(found, dict) or found.get("row") is None:
            return False
        row, radio = found["row"], found.get("radio")
        target = radio if radio is not None else row
        current.execute_script("arguments[0].scrollIntoView({block: 'center'}); arguments[0].click();", target)
        for _ in range(6):
            chosen = current.execute_script(_CARD_ROW_SELECTED_JS, row)
            if chosen is True or (chosen is None and radio is None):
                _LAST_CARD_ROW[id(driver)] = row
                return True
            time.sleep(0.25)
        return "NOT_SELECTED"

    try:
        driver.switch_to.default_content()
    except Exception:
        pass
    ambiguous = []

    def guarded(current):
        try:
            return visit(current)
        except ValueError as exc:
            ambiguous.append(str(exc))
            return "AMBIGUOUS"

    got = _in_each_document(driver, guarded)
    try:
        driver.switch_to.default_content()
    except Exception:
        pass
    if ambiguous:
        raise RuntimeError(f"The payment page lists two saved cards ending in {last4}, so the app did not pick one. "
                           "Nothing was paid; remove the old card on the store or type the card in full.")
    return got is True


def chosen_card_row(driver):
    """The row of the card select_saved_card_generic chose on this driver (or None)."""
    return _LAST_CARD_ROW.get(id(driver))


_CVV_LEN_JS = r"""
const visible = e => !!(e.offsetWidth || e.offsetHeight || e.getClientRects().length);
const f = [...document.querySelectorAll('input')].find(e => visible(e) &&
  /cvv|cvc|security.?code|card.?verification/i.test([e.name, e.id, e.placeholder, e.getAttribute('aria-label'),
   e.getAttribute('autocomplete')].join(' ')));
return f ? (f.value || '').length : -1;
"""


def cvv_length_anywhere(driver) -> int:
    """Number of characters in the visible CVV field (page or frames); -1 when there is none. The value is never read."""
    best = [-1]

    def visit(current):
        n = current.execute_script(_CVV_LEN_JS)
        if isinstance(n, int) and n > best[0]:
            best[0] = n
        return isinstance(n, int) and n >= 3

    try:
        driver.switch_to.default_content()
    except Exception:
        pass
    _in_each_document(driver, visit)
    try:
        driver.switch_to.default_content()
    except Exception:
        pass
    return best[0]


def wait_for_person_cvv(driver, engine, last4: str, store: str, length_fn=None, seconds: int = 300) -> None:
    """Hand the CVV to the person (visible window) and wait until the field holds 3-4 characters."""
    length_fn = length_fn or cvv_length_anywhere
    engine.log(f"Type the CVV for the card ending in {last4} in the {store} live view in the dashboard "
               f"(no CVV is saved for this card). Waiting up to {seconds // 60} minutes.", "HANDOFF")
    end = time.time() + seconds
    while time.time() < end:
        if hasattr(engine, "raise_if_cancelled"):
            engine.raise_if_cancelled()
        if (length_fn(driver) or 0) >= 3:
            time.sleep(1.0)
            engine.log(f"CVV entered for the card ending in {last4}.", "SUCCESS")
            return
        time.sleep(2)
    raise RuntimeError(f"No CVV was typed for the card ending in {last4} within {seconds // 60} minutes. Nothing was ordered.")


_CVV_FIELD_JS = r"""
const visible = e => !!(e.offsetWidth || e.offsetHeight || e.getClientRects().length);
return [...document.querySelectorAll('input')].find(e => visible(e) && !e.disabled &&
  /cvv|cvc|security.?code|card.?verification/i.test([e.name, e.id, e.placeholder, e.getAttribute('aria-label'),
   e.getAttribute('autocomplete')].join(' '))) || null;
"""


def fill_cvv_anywhere(driver, cvv: str, last4: str = "") -> bool:
    """Type the card's CVV (saved with the card in the local cards file, owner decision 27 Dec 2026; or one given for
    this buy) into the visible CVV box (page or frames). The value is never logged. False when there is no such box or
    the value is not 3-4 digits; the person then types it in the live view. With last4 (a saved card chosen by
    select_saved_card_generic): only THAT card's own CVV box (review R2-4), never the first box on the page."""
    if not re.fullmatch(r"\d{3,4}", cvv or ""):
        return False
    row = chosen_card_row(driver) if last4 else None

    def visit(current):
        if last4:
            field = current.execute_script(_CVV_IN_ROW_JS, row)
        else:
            field = current.execute_script(_CVV_FIELD_JS)
        if field is None:
            return False
        field.clear()
        field.send_keys(cvv)
        return int(current.execute_script("return (arguments[0].value || '').length;", field) or 0) == len(cvv)

    try:
        driver.switch_to.default_content()
    except Exception:
        pass
    ok = bool(_in_each_document(driver, visit))
    try:
        driver.switch_to.default_content()
    except Exception:
        pass
    return ok


def cvv_missing_message(last4: str) -> str:
    """The card's number + expiry are saved but no CVV is (owner decision 27 Dec 2026: the CVV is saved with the card
    and filled in by the app)."""
    return (f"No CVV is saved for the card ending {last4}. Add it in Account Setup -> Cards (Add CVV), then start "
            "again. Nothing was ordered.")


def _has_number_and_expiry(card: Optional[Dict[str, Any]]) -> bool:
    card = card or {}
    return len(re.sub(r"\D", "", str(card.get("number", "")))) >= 12 and bool(str(card.get("expiry", "")).strip())


def card_not_saved_error(store: str, last4: str, account: Any, card: Optional[Dict[str, Any]] = None) -> RuntimeError:
    """The card is not saved on the store account and the app cannot type it. When the local cards file HAS its number
    and expiry (so only its CVV is missing), the message says exactly that."""
    if card is None:
        try:
            card = next((c for c in load_cards() if c.get("last4") == str(last4) and not c.get("test")), None)
        except (OSError, ValueError):
            card = None
    if _has_number_and_expiry(card):
        return RuntimeError(cvv_missing_message(last4))
    return RuntimeError(
        f"The card ending in {last4} is not saved on this {store} account (profile {account}), and the app cannot type "
        "it in: add the card's number, expiry and CVV in Account Setup -> Cards. Nothing was ordered.")


_CVV_KEYS = ("cvv", "cvc", "cvv2", "csc", "security_code")  # same names as account_setup.CVV_KEYS


def _saved_cvv(card: Dict[str, Any]) -> str:
    """The card's saved CVV under any of _CVV_KEYS, digits only; '' when none or not 3-4 digits (the store's CVV box
    then waits for the person, as before)."""
    for key in _CVV_KEYS:
        value = card.get(key)
        if value is not None and not isinstance(value, bool) and str(value).strip():
            value = str(value).strip()
            return value if re.fullmatch(r"\d{3,4}", value) else ""
    return ""


def load_cards() -> List[Dict[str, Any]]:
    """Load payment cards from the configured cards file (AUTOMATION_CARDS_FILE). 28 Dec 2026: the file is encrypted
    at rest; card_vault (the one reader of that file) decrypts it into memory only, and encrypts an older plain file on
    the way. A card that cannot be decrypted on this computer / Windows user comes back with its last 4 digits only
    (it then pays like a card saved on the store account, or asks the person to re-enter it)."""
    import card_vault  # backend root (on sys.path whenever the app / the automation runs)
    cards_path = card_vault.configured_path()
    if not cards_path:
        return []

    cards = card_vault.read_cards(cards_path)
    if not isinstance(cards, list):
        raise ValueError("AUTOMATION_CARDS_FILE must contain a JSON list.")

    normalized = []
    for index, card in enumerate(cards):
        if not isinstance(card, dict):
            raise ValueError(f"Card entry {index + 1} must be a JSON object.")
        number = re.sub(r"\D", "", str(card.get("number", "")))
        expiry = str(card.get("expiry", "")).strip()
        # 27 Dec 2026 (owner, Phase B): the CVV saved with the card is kept and filled in at the payment step (any of
        # the older key names is read; the card always carries it as "cvv" only).
        cvv = _saved_cvv(card)
        card = {k: v for k, v in card.items() if k not in _CVV_KEYS}
        last4 = number[-4:] if number else re.sub(r"\D", "", str(card.get("last4", "")))[-4:]
        if number and (len(number) < 12 or not expiry):
            raise ValueError(f"Card entry {index + 1}: a full card number needs its expiry.")
        if len(last4) != 4:
            raise ValueError(f"Card entry {index + 1} needs the card's last 4 digits (card saved on the store) "
                             "or its full number and expiry.")
        card = {k: v for k, v in card.items() if k not in (card_vault.LOCKED_KEY,)}
        normalized.append(card_vault.MaskedCard({
            **card,
            "number": number,
            "expiry": expiry,
            "cvv": cvv,
            "last4": last4,
            "store_saved_only": not number,
            # Dummy/test cards (published test numbers) are only for the local test page, never a real store.
            "test": bool(card.get("test")),
            "brand": card.get("brand") or (
                "Visa" if number.startswith("4")
                else "Mastercard" if number.startswith("5")
                else "Card"
            ),
        }))
    return normalized


def get_configured_card(engine, card_index: int, custom_card: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    if custom_card is not None:
        return custom_card

    cards = getattr(engine, "imported_cards", None) or load_cards()
    if not cards:
        raise ValueError(
            "No payment card is configured. Import a card through the local UI or set AUTOMATION_CARDS_FILE."
        )
    if not 0 <= card_index < len(cards):
        raise ValueError("Selected payment card index is unavailable.")
    card = cards[card_index]
    # 27 Dec 2026 (owner, Phase B): the card's saved CVV is used; a CVV given for this buy (run memory only, e.g. an
    # older order window) wins over it.
    cvv = str((getattr(engine, "run_context", None) or {}).get("card_cvv") or "")
    if cvv and not card.get("test"):
        card = {**card, "cvv": cvv}
    return _masked(card)


def _masked(card: Dict[str, Any]) -> Dict[str, Any]:
    """The card as a dict whose repr / str show the last 4 only (a stray log line or traceback never prints it)."""
    try:
        import card_vault
        return card if isinstance(card, card_vault.MaskedCard) else card_vault.MaskedCard(card)
    except ImportError:  # pragma: no cover - card_vault ships with the backend
        return card


class BasePaymentSystem:
    """Base class providing shared payment routines for any e-commerce storefront."""

    def __init__(self, brand_name: str):
        self.brand_name = brand_name

    def fill_card_inputs(self, driver, engine, card: Dict[str, Any]) -> None:
        """Fill visible payment fields without submitting the payment form."""
        values = (
            (
                str(card.get("number", "")),
                [
                    "input[autocomplete='cc-number']",
                    "input[name*='cardNumber' i]",
                    "input[placeholder*='card number' i]",
                ],
                "card number",
            ),
            (
                str(card.get("name", "")),
                [
                    "input[autocomplete='cc-name']",
                    "input[name*='cardHolder' i]",
                    "input[placeholder*='cardholder' i]",
                ],
                "cardholder name",
            ),
            (
                str(card.get("expiry", "")),
                [
                    "input[autocomplete='cc-exp']",
                    "input[name*='expiry' i]",
                    "input[placeholder*='expiry' i]",
                ],
                "card expiry",
            ),
            (
                str(card.get("cvv", "")),
                [
                    "input[autocomplete='cc-csc']",
                    "input[name*='cvv' i]",
                    "input[name*='cvc' i]",
                    "input[placeholder*='cvv' i]",
                ],
                "card security code",
            ),
        )

        for value, selectors, field_name in values:
            if not value:
                raise ValueError(f"Configured card is missing its {field_name}.")
            for selector in selectors:
                elements = driver.find_elements(By.CSS_SELECTOR, selector)
                target = next((element for element in elements if element.is_displayed()), None)
                if target is not None:
                    target.clear()
                    target.send_keys(value)
                    break
            else:
                raise RuntimeError(f"Could not find a visible {field_name} field.")

    def click_element_hard(self, driver, el) -> bool:
        """Clicks an element using CDP hardware mouse events if possible, else JS click.
        An operator Stop raised by the approval guard is never swallowed here (8 Dec 2026: after Stop the Flipkart step
        went on and reported 'Pay was approved and clicked')."""
        try:
            return self._click_element_hard(driver, el)
        except Exception as exc:
            if type(exc).__name__ == "AutomationCancelled":
                raise
            return False

    def _click_element_hard(self, driver, el) -> bool:
        def stop_wins(exc):
            if type(exc).__name__ == "AutomationCancelled":
                raise exc
        try:
            driver.execute_script("arguments[0].scrollIntoView({block: 'center'});", el)
            time.sleep(0.2)
        except Exception as exc:
            stop_wins(exc)

        try:
            rect = driver.execute_script("return arguments[0].getBoundingClientRect();", el)
            x = int(rect.get("left", 0) + rect.get("width", 0) / 2)
            y = int(rect.get("top", 0) + rect.get("height", 0) / 2)
            # The point must really be on this element (8 Dec 2026: Amazon's sticky "Pay with Net Banking" sat
            # outside the viewport; the coordinate click hit nothing but was reported as clicked). Otherwise fall
            # through to an element click (review_guard inspects that one by the element's own text).
            on_target = driver.execute_script(_ON_TARGET_JS, el, x, y)
            if x > 0 and y > 0 and on_target:
                driver.execute_cdp_cmd("Input.dispatchMouseEvent", {"type": "mouseMoved", "x": x, "y": y})
                driver.execute_cdp_cmd("Input.dispatchMouseEvent", {"type": "mousePressed", "x": x, "y": y, "button": "left", "clickCount": 1})
                time.sleep(0.05)
                driver.execute_cdp_cmd("Input.dispatchMouseEvent", {"type": "mouseReleased", "x": x, "y": y, "button": "left", "clickCount": 1})
                return True
        except Exception as exc:
            stop_wins(exc)

        try:
            driver.execute_script("arguments[0].click();", el)
            return True
        except Exception as exc:
            stop_wins(exc)
            try:
                el.click()
                return True
            except Exception as exc2:
                stop_wins(exc2)
                return False

    def click_final_action(self, driver, labels: List[str]) -> str:
        """Click a visible final checkout/payment action or fail explicitly."""
        for element in driver.find_elements(
            By.CSS_SELECTOR,
            "button, input[type='submit'], a[role='button']",
        ):
            if not element.is_displayed() or not element.is_enabled():
                continue
            label = (
                element.text
                or element.get_attribute("value")
                or element.get_attribute("aria-label")
                or ""
            ).strip().lower()
            matched = next(
                (
                    candidate
                    for candidate in labels
                    if label == candidate
                    or (
                        candidate != "continue"
                        and label.startswith(f"{candidate} ")
                    )
                ),
                None,
            )
            if not matched:
                continue
            if not self.click_element_hard(driver, element):
                raise RuntimeError(f"Could not click the {self.brand_name} {matched} control.")
            return matched
        raise RuntimeError(
            f"Could not find a visible {self.brand_name} final action "
            f"({', '.join(labels)})."
        )

    def find_by_text(self, driver, keywords: List[str], tags: Optional[List[str]] = None):
        """Locates first visible DOM element containing one of the provided keywords."""
        tag_str = " or ".join([f"self::{t}" for t in tags]) if tags else "self::*"
        for kw in keywords:
            kw_up = kw.upper()
            xpath = f"//*[({tag_str}) and contains(translate(normalize-space(.), 'abcdefghijklmnopqrstuvwxyz', 'ABCDEFGHIJKLMNOPQRSTUVWXYZ'), '{kw_up}')]"
            try:
                for el in driver.find_elements(By.XPATH, xpath):
                    if el.is_displayed():
                        return el
            except Exception:
                pass
        return None

    def watch_order_confirmation(self, driver, extra_keywords: Optional[List[str]] = None, timeout: int = 15) -> tuple[bool, Optional[str]]:
        """Watches the VISIBLE page text and the URL for the store's order confirmation. 9 Dec 2026: scanning the raw
        HTML picked a random '659000396728516z' as JioMart's order number; the real one was in the URL
        (order_id=JM6B18543401ECF970C8)."""
        default_keywords = [
            "order placed", "order confirmed", "your order has been placed",
            "order is confirmed", "thank you for your order", "placed successfully"
        ]
        target_keywords = default_keywords + (extra_keywords or [])

        deadline = time.time() + timeout
        while time.time() < deadline:
            time.sleep(1.0)
            try:
                text = driver.find_element(By.TAG_NAME, "body").text or ""
                url = driver.current_url or ""
                match = ORDER_ID_RE.search(text)
                if match:
                    return True, match.group(1)
                in_url = re.search(r"[?&]order_?id=([A-Za-z0-9-]{8,30})", url, re.I)
                # 17 Dec 2026 (Reliance agent): '...order-status?success=false&order_id=…' (failed JioOnePay return)
                # also contains 'success' and was read as a confirmed order
                if re.search(r"[?&]success=false\b", url, re.I):
                    return False, None
                if in_url and re.search(r"[?&]success=true\b", url, re.I):
                    return True, in_url.group(1)
                if any(k in text.lower() for k in target_keywords):
                    return True, (in_url.group(1) if in_url else None)
                if any(u in url.lower() for u in ["order-confirm", "orderconfirm", "thankyou", "orderresponse", "success=true"]):
                    return True, (in_url.group(1) if in_url else None)
            except Exception:
                pass

        return False, None



# Net banking: the bank the person chose (free text from the order form) -> the short names stores list
# (Croma Juspay "Popular Banks": Axis / HDFC / ICICI / SBI; JioOnePay: Axis / HDFC / ICICI / SBI / Kotak / PNB).
BANK_ALIASES = {
    "state bank": "SBI", "sbi": "SBI", "hdfc": "HDFC", "icici": "ICICI", "axis": "Axis", "kotak": "Kotak",
    "punjab national": "PNB", "pnb": "PNB", "yes bank": "Yes Bank", "indusind": "IndusInd Bank", "idfc": "IDFC Bank",
    "bank of baroda": "Bank of Baroda", "canara": "Canara Bank", "union bank": "Union Bank of India",
}


def bank_names(bank: str) -> List[str]:
    """Names to look for on a store's bank list, most specific first ('HDFC Bank' -> ['HDFC Bank', 'HDFC'])."""
    bank = " ".join(str(bank or "").split())
    low = bank.lower()
    names = [bank] if bank else []
    for key, short in BANK_ALIASES.items():
        if key in low and short not in names:
            names.append(short)
    return names



# ---- 17 Dec 2026 12:26 (live client order, Flipkart, real card): after Pay, Flipkart showed 'Secure your card as per
# RBI guidelines' (Maybe later / Yes, secure my card) and nothing pressed it; an iframe whose address held 'secure'
# was read as 'the bank page is open', the dashboard said 'awaiting bank' and the run sat on Flipkart's payment page.
# 11:47 (synthetic Visa): PayU's own page 'Paying via card ****1111 · Choose currency · Pay $1.74' sat unpressed.
# One generic settle step for every store: decline a save-card prompt and press Pay again; on a payment gateway's
# own page press its Pay (rupees preferred over a foreign currency); stop only when a bank OTP box / bank login is
# on screen (that is the person's step) or the store bounced the payment.
_SETTLE_JS = r"""
const vis = e => { const r = e.getBoundingClientRect(); const st = getComputedStyle(e);
  return r.width > 8 && r.height > 8 && st.visibility !== 'hidden' && st.display !== 'none'; };
const t = (document.body && document.body.innerText) || '';
const ins = [...document.querySelectorAll('input')].filter(vis);
const attrs = i => [i.name, i.id, i.placeholder, i.getAttribute('aria-label'), i.autocomplete].join(' ');
// 17 Dec 2026 14:53 live (Reliance / JioOnePay): the store's own card form (filled number, password-type CVV) was read
// as the bank's page one second after Pay. While a card-entry field is on screen this is still the card form.
const near = i => { const l = i.closest('label') || (i.id && document.querySelector('label[for="' + CSS.escape(i.id) + '"]'));
  const p = i.parentElement && i.parentElement.parentElement; return ((l && l.innerText) || '') + ' ' + ((p && p.innerText) || '').slice(0, 60); };
const cardIn = i => /cc-(?:number|exp|csc)|card.?number|cvv|cvc|expir|name.?on.?card/i.test(attrs(i) + ' ' + near(i))
  || /^\d{13,19}$/.test((i.value || '').replace(/[\s-]/g, ''));
const onTop = i => { const r = i.getBoundingClientRect(); if (r.bottom < 0 || r.top > innerHeight || r.right < 0 || r.left > innerWidth) return true;
  const e = document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2); return !!e && (e === i || i.contains(e) || e.contains(i)); };
const marked = ins.some(i => onTop(i) && (/one-time-code/i.test(i.autocomplete || '') || /\botp\b|native.?otp|one.?time/i.test([i.name, i.id, i.getAttribute('aria-label')].join(' '))));
const cardForm = !marked && ins.some(i => onTop(i) && (/^\d{13,19}$/.test((i.value || '').replace(/[\s-]/g, '')) || /cc-number|card.?number/i.test(attrs(i) + ' ' + near(i))));
const otpIns = ins.filter(i => !cardIn(i));
const otp = marked || !cardForm && otpIns.some(i => /one-time-code/i.test(i.autocomplete || '') || /otp|one.?time|passcode|verification code|auth.?code|authvalue/i.test(attrs(i)))
  || (!cardForm && /\bOTP\b|one[- ]time password/i.test(t) && otpIns.some(i => (i.maxLength >= 4 && i.maxLength <= 8) || /tel|number|password/.test(i.type)));
const login = !cardForm && otpIns.some(i => i.type === 'password') && /user ?id|customer id|login|net ?banking|ipin|password/i.test(t);
// 27 Dec 2026: the store refusing the card itself (expired / wrong CVV / card type not accepted) is a bounce too
const bounced = /transaction is currently pending|insufficient (balance|funds)|payment (was )?(failed|declined|unsuccessful)|could not be processed|try (another|a different) payment|__CARD_REFUSAL__/i.test(t);
const acs = [...document.querySelectorAll('iframe')].some(f => vis(f) && /acs|3ds|threeds|authenticat|otp/i.test(f.src || ''));
// 18 Dec 2026 12:24 live (client, Flipkart, 3 x iPhone 17): after Pay Flipkart showed 'Some of the item(s) you are trying
// to checkout are either out of stock or not deliverable to your address' + 'Retry payment'; the app said 'Awaiting Bank
// OTP'. The store refusing the order at Pay is its own outcome: read its words.
const refusedEl = [...document.querySelectorAll('div,p,span')].filter(e => vis(e) && e.childElementCount <= 3
  && /out of stock or not deliverable|not deliverable to your address|items? (?:you are trying to checkout|in your (?:cart|order)) (?:are|is) (?:either )?(?:out of stock|unavailable|sold out)/i.test(e.innerText || ''))
  .sort((a, b) => (a.innerText || '').length - (b.innerText || '').length)[0];
const refused = refusedEl ? (refusedEl.innerText || '').replace(/\s+/g, ' ').trim().slice(0, 200) : '';
return {host: location.hostname, otp, login, bounced, acs, cardForm, refused, dcc: /choose currency|currency conversion|pay in/i.test(t)};
"""
_SETTLE_JS = _SETTLE_JS.replace("__CARD_REFUSAL__", CARD_REFUSAL_PATTERN)

_INR_CHOICE_JS = r"""
const vis = e => { const r = e.getBoundingClientRect(); return r.width > 8 && r.height > 8; };
const c = [...document.querySelectorAll('label, button, div, li, [role=radio], [role=option]')].filter(vis)
  .find(e => /^(?:\W*)(inr|₹|indian rupee)/i.test((e.innerText || '').trim()) && (e.innerText || '').length < 40);
if (!c) return false;
const r = c.querySelector('input[type=radio]') || c; r.click(); return true;
"""


def _on_store(store_host: str, host: str) -> bool:
    """True when the page belongs to the store. `store_host` may list several parts separated by '|' (17 Dec 2026:
    JioMart and Reliance pay on their own JioOnePay pages, payments.jio.com / jiopay.co.in; treating those as a separate
    'payment gateway' made the bank-wait nudge press JioOnePay's Pay again). An empty host (local test page) counts as
    the store only when no store name is given."""
    if not host:
        return not store_host
    return any(part and part in host for part in str(store_host or "").lower().split("|"))


def settle_after_pay(driver, engine, store_host: str, seconds: float = 35, presses: int = 3,
                     store_failed=None, repress_on_store: bool = True) -> str:
    """Drive the page from 'Pay pressed' to the person's step. Returns 'bank' (OTP box / bank login / ACS frame on
    screen), 'bounced' (store's payment options back with a failed/pending note) or 'unknown' (still settling).
    store_failed(url, text) -> the store's own 'payment failed' words ('' = none), checked while on the store's page
    (24 Dec 2026, Samsung '...&paymenterror=601' + 'Your payment has failed!'); its words go to engine._store_refusal."""
    store_host = (store_host or "").lower()
    end = time.time() + seconds
    pressed = 0
    while time.time() < end:
        if hasattr(engine, "raise_if_cancelled"):
            engine.raise_if_cancelled()
        try:
            driver.switch_to.default_content()
            info = driver.execute_script(_SETTLE_JS) or {}
        except Exception:  # noqa: BLE001
            info = {}
        host = str(info.get("host") or "").lower()
        on_store = _on_store(store_host, host)
        if store_failed is not None:      # its own signs (a URL code / exact words), on any page
            try:
                said = str(store_failed(str(driver.current_url or ""),
                                        str(driver.execute_script("return document.body ? document.body.innerText : ''")
                                            or "")) or "")
            except Exception as exc:  # noqa: BLE001
                if type(exc).__name__ == "AutomationCancelled":
                    raise
                said = ""
            if said:
                try:
                    engine._store_refusal = said
                except Exception:  # noqa: BLE001
                    pass
                engine.log(f"The store says the payment failed: '{said}'. Nothing was paid.", "WARNING")
                return "bounced"
        if info.get("otp") or info.get("login") or info.get("acs"):
            engine.log(f"Bank step on screen ({'OTP box' if info.get('otp') else 'bank login' if info.get('login') else 'bank frame'}, {host}).", "INFO")
            return "bank"
        try:
            from upi_watch import find_otp_box  # frames too
            box = find_otp_box(driver)  # per document: a frame with the bank OTP still counts
            driver.switch_to.default_content()
            if box is not None:
                engine.log(f"Bank step on screen (OTP box, {host}).", "INFO")
                return "bank"
        except Exception:  # noqa: BLE001
            pass
        if info.get("refused") and on_store:  # 18 Dec 2026: the store refused the order at Pay (stock / delivery)
            try:
                engine._store_refusal = str(info["refused"])
            except Exception:  # noqa: BLE001
                pass
            engine.log(f"The store refused the order at payment: '{info['refused']}'. Nothing was paid.", "WARNING")
            return "bounced"
        if info.get("bounced") and on_store:
            return "bounced"
        if save_card_prompt_visible(driver):
            if decline_save_card_prompt(driver):
                engine.log("Declined the 'save / secure your card' prompt.", "ACTION")
                time.sleep(1.5)
                # repress_on_store=False (27 Dec 2026, Flipkart): the prompt WAS the store's answer to our Pay, so the
                # store's own Pay is never pressed a second time
                if (repress_on_store and pressed < presses and on_store and not save_card_prompt_visible(driver)
                        and click_pay_button(driver)):
                    pressed += 1
                    engine.log("Pressed Pay again after the card prompt.", "ACTION")
                    time.sleep(2.0)
                continue
        if not on_store and pressed < presses:
            if info.get("dcc"):
                try:
                    if driver.execute_script(_INR_CHOICE_JS):
                        engine.log("The payment page offered a currency choice: picked rupees (INR).", "ACTION")
                        time.sleep(1.0)
                except Exception:  # noqa: BLE001
                    pass
            el = find_pay_button(driver)
            if el is not None:
                label = _element_label(driver, el)
                if click_pay_button(driver):
                    pressed += 1
                    engine.log(f"Pressed the payment page's '{label[:40]}' ({host}).", "ACTION")
                    time.sleep(2.5)
                    continue
        time.sleep(1.0)
    try:
        driver.switch_to.default_content()
        host = str(driver.execute_script("return location.hostname") or "").lower()
    except Exception:  # noqa: BLE001
        host = ""
    return "unknown"


def nudge_bank_wait(driver, engine, store_host: str, repress: bool = True) -> str:
    """One self-healing step while the app waits at the bank and NO OTP box is on screen: decline a save-card prompt
    (then press the store's Pay again) or press a payment gateway's own Pay. Returns what was done ('' = nothing)."""
    store_host = (store_host or "").lower()
    try:
        driver.switch_to.default_content()
        info = driver.execute_script(_SETTLE_JS) or {}
    except Exception:  # noqa: BLE001
        return ""
    if info.get("otp") or info.get("login") or info.get("acs"):
        return ""
    host = str(info.get("host") or "").lower()
    on_store = _on_store(store_host, host)
    if save_card_prompt_visible(driver) and decline_save_card_prompt(driver):
        time.sleep(1.5)
        # 17 Dec 2026 (Croma agent): Croma's top page has its own 'Pay Now' (gift card / NeuCoins); never re-press there
        if repress and on_store and not save_card_prompt_visible(driver) and click_pay_button(driver):
            return "declined the card prompt and pressed Pay again"
        return "declined the card prompt"
    if not on_store:
        if info.get("dcc"):
            try:
                driver.execute_script(_INR_CHOICE_JS)
            except Exception:  # noqa: BLE001
                pass
        el = find_pay_button(driver)
        if el is not None:
            label = _element_label(driver, el)
            if click_pay_button(driver):
                return f"pressed the payment page's '{label[:40]}'"
    return ""
