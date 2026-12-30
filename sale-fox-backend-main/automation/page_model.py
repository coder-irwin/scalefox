"""Where am I? One page model for the 5 stores' checkout (17 Dec 2026, self-awareness phase 1).

`where_am_i(driver, store)` reads the page ONCE (address, title, the text a person sees, open dialogs, input kinds,
frames) and `classify(store, snap)` names the page with the reason it matched. `classify` is pure (no browser), so
every signature is tested with text captured from the stores' real pages.

Rules learnt from the logs (6-17 Dec 2026):
- read what is on screen (innerText), never page_source (script text matched words on the wrong page);
- an open dialog / sheet is a page of its own (Amazon 'Your card is not saved yet', Croma 'Secure your card');
- the bank's or UPI page is recognised by being OFF the store's host with an OTP box / QR, not by words alone.
"""

from __future__ import annotations

import re
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urlparse

STORE_HOSTS = {
    "flipkart": ("flipkart.com",),
    "amazon": ("amazon.in",),
    "jiomart": ("jiomart.com", "payments.jio.com"),
    "croma": ("croma.com",),
    "reliance": ("reliancedigital.in", "payments.jio.com"),
}

_SNAPSHOT_JS = r"""
const vis = e => { const r = e.getBoundingClientRect(); const s = getComputedStyle(e);
  return r.width > 1 && r.height > 1 && s.visibility !== 'hidden' && s.display !== 'none' && +s.opacity > 0.05; };
const dialogs = [...document.querySelectorAll('[role=dialog], [aria-modal=true], .a-popover, .modal, [class*=modal i], [class*=popup i], [class*=sheet i]')]
  .filter(vis).map(d => (d.innerText || '').replace(/\s+/g, ' ').trim().slice(0, 300)).filter(t => t.length > 3).slice(0, 4);
const inputs = [...document.querySelectorAll('input')].filter(vis).map(i => (i.type || 'text') + ':' +
  ((i.name || i.id || i.placeholder || i.getAttribute('autocomplete') || '') + '').toLowerCase().slice(0, 40)).slice(0, 40);
const frames = [...document.querySelectorAll('iframe')].filter(vis).map(f => (f.src || '').slice(0, 120)).slice(0, 8);
const buttons = [...document.querySelectorAll('button, a, [role=button], input[type=submit], .a-button-text')].filter(vis)
  .map(b => (b.innerText || b.value || b.getAttribute('aria-label') || '').replace(/\s+/g, ' ').trim())
  .filter(t => t && t.length < 40).slice(0, 60);
// 18 Dec 2026 (phase 1): grey placeholders (JioMart cart), and unticked boxes (Amazon final page 'Important message')
const cls = e => String((e.className && e.className.baseVal !== undefined) ? e.className.baseVal : (e.className || ''));
let skeleton = 0;
for (const e of document.querySelectorAll('[class]')) {
  if (/(^|\s|__)(sk|skeleton|shimmer)(\s|$|-|_)/i.test(cls(e)) && vis(e)) { if (++skeleton >= 50) break; } }
const unticked = [...document.querySelectorAll('input[type=checkbox]')].filter(c => !c.checked && !c.disabled
  && (vis(c) || vis(c.closest('label') || c.parentElement || c)))
  .map(c => ((c.closest('label') || c.parentElement || c).innerText || c.getAttribute('aria-label') || c.name || 'checkbox')
    .replace(/\s+/g, ' ').trim().slice(0, 80)).slice(0, 6);
return {url: location.href, title: document.title || '', text: (document.body ? document.body.innerText : '').slice(0, 8000),
        dialogs, inputs, frames, buttons, skeleton, unticked};
"""

# Pages, most specific first. Each rule: (page, url regex or None, text regex or None, extra check name or None).
_COMMON_TAIL: List[Tuple[str, Optional[str], Optional[str], Optional[str]]] = [
    ("captcha", None, r"enter the characters you see|type the characters|captcha|i'?m not a robot|verify you are human", None),
    ("login", r"/ap/signin|/account/login|/login|/signin", r"enter (your )?(email|mobile)|sign in to|login with otp|"
     r"enter mobile number|verify (your )?otp", "login_inputs"),
]

STORE_RULES: Dict[str, List[Tuple[str, Optional[str], Optional[str], Optional[str]]]] = {
    "flipkart": [
        ("paid", r"/orderresponse|ordersuccess|order_confirmation", r"order (has been )?placed|thank you for (your order|shopping)", None),
        ("payment", r"/payments", r"(credit|debit).{0,20}card|net banking|cash on delivery|upi", None),
        ("order_summary", r"/checkout", r"order summary", None),
        ("address", r"/checkout", r"deliver here|delivery address|add a new address", None),
        ("cart", r"/viewcart", None, None),
        ("product", r"/p/", r"buy now|add to cart|go to cart", None),
        ("my_orders", r"/account/orders|order_details", None, None),
    ],
    "amazon": [
        ("paid", r"/thankyou|/buy/thankyou", r"order placed|thank you", None),
        ("payment", r"/checkout/p/[^/]+/pay|/payselect|/gp/buy/payselect", None, None),
        ("order_summary", r"/checkout/p/[^/]+/spc|/gp/buy/spc", r"place your order|order total", None),
        ("address", r"/checkout/p/[^/]+/address|/addressselect", None, None),
        ("cart", r"/gp/cart|/cart/", None, None),
        ("product", r"/dp/|/gp/product/", r"buy now|add to cart", None),
        ("my_orders", r"order-history|your-orders|/gp/css", None, None),
    ],
    "jiomart": [
        ("paid", r"order-status\?.*success=true", None, None),
        ("payment_failed", r"order-status\?.*success=false", None, None),
        ("payment", r"payments\.jio\.com", None, None),
        ("cart", r"/checkout/cart|/cart", None, None),
        ("address", r"/checkout", r"delivery address|select delivery location|deliver to", None),
        # 18 Dec 2026 00:20 (real page check): JioMart product pages are /product/<slug>, not /p/
        ("product", r"/product/|/p/", r"add to cart|buy now|notify me|out of stock", None),
        ("my_orders", r"/profile/orders", None, None),
    ],
    "croma": [
        ("paid", r"/order-?confirmation|/thank", r"order (is )?(placed|confirmed)|thank you", None),
        ("payment", r"/payment|juspay", None, None),
        ("address", r"/checkout", r"shipping address|add address|proceed to payment", None),
        ("cart", r"/cart", None, None),
        ("product", r"/p/\d+", r"add to cart|buy now", None),
        ("my_orders", r"/my-account/orders", None, None),
    ],
    "reliance": [
        ("paid", r"order-status\?.*success=true", None, None),
        ("payment_failed", r"order-status\?.*success=false", None, None),
        ("payment", r"payments\.jio\.com", None, None),
        ("order_summary", r"/order-review", None, None),
        ("cart", r"/cart", None, None),
        ("product", r"/product/|/p/", r"buy now|add to cart", None),
        ("my_orders", r"/order/tracking|/order/details", None, None),
    ],
}

_OTP_TEXT = re.compile(r"\b(one[- ]time password|otp)\b", re.I)
_QR_TEXT = re.compile(r"scan (the )?qr|scan (and|&) pay|qr code", re.I)
_SAVE_CARD_SHEET = re.compile(r"your card is not saved yet|save (this|your) card|secure your card|tokeni[sz]e", re.I)

# ---------------------------------------------------------------------------------------------------------------
# 18 Dec 2026 (UI-change resilience phase 1): pages the client met today that the model called 'unknown' (or a wrong
# page), with detectors written from the screenshots in analysis/evidence/2026-12-18/. Each needs TWO signals where it
# can (an address part + words, or a dialog + its buttons) so a broad wording cannot misname another page.
# ---------------------------------------------------------------------------------------------------------------
# 123500_amazon_failure_p1_s.png / 1243_amz_p8_s.png: /checkout/p/<id>/itemselect 'Make updates to your items'
_AMZ_ITEMSELECT_URL = re.compile(r"/checkout/p/[^/?#]+/itemselect|/itemselect\b", re.I)
_AMZ_ITEMSELECT_TEXT = re.compile(r"make updates to your items", re.I)
# 124108_amazon_failure_p7.png: 'Looking for something? We're sorry. The Web address you entered is not a functioning
# page on our site.' (after the billing address on the new-card path)
_AMZ_DEAD_TEXT = re.compile(r"not a functioning page on our site|web address you entered is not a functioning page", re.I)
# 123846_amazon_failure_p5.png: 'Prime Shopping Edition at ₹99 for 3 months' sheet: No Thanks / Join Prime Shopping Edition
_AMZ_PRIME_UPSELL = re.compile(r"prime shopping edition|join prime|try prime|\bprime\b.{0,80}(free trial|for 3 months|auto-charged)", re.I)
_AMZ_PRIME_BUTTONS = re.compile(r"no thanks|join prime|not now", re.I)
# 1226_flipkart_screen_p1_small.png: pop-up at Pay 'Some of the item(s) you are trying to checkout are either out of
# stock or not deliverable to your address. Please review and try again' + 'Retry payment' (same words as
# base_payment._SETTLE_JS 'refused')
_FK_REFUSAL = re.compile(r"out of stock or not deliverable|not deliverable to your address|items? (?:you are trying to "
                         r"checkout|in your (?:cart|order)) (?:are|is) (?:either )?(?:out of stock|unavailable|sold out)", re.I)
# 1230_fk_bank_s.png / 1233_fk_after_otp_s.png: back on 'Complete Payment' after the bank step with the bank's answer
# (same words as FlipkartPaymentSystem.bank_step_bounced; duplicated here so the page model stays import-light)
_FK_RETRY_WORDS = re.compile(r"you have insufficient balance[^.\n]*|insufficient (?:balance|funds)[^.\n]*|transaction is "
                             r"currently pending|payment (?:was )?(?:failed|declined|unsuccessful)|could not be processed|"
                             r"try (?:another|a different) payment", re.I)
# 125558_jiomart_failure_p1.png (all grey placeholders) / 134445_jiomart_failure_p1.png ('Your cart is empty!')
_JM_CART_URL = re.compile(r"/cart(/bag)?\b|/checkout/cart", re.I)
_JM_EMPTY = re.compile(r"your cart is empty", re.I)
_JM_CHECKOUT_BUTTON = re.compile(r"proceed to (checkout|pay)|^checkout$|place order", re.I)
# 30 Dec 2026 (client): the cart's red box when every line is out of stock for the delivery address
_JM_OUT_OF_STOCK = re.compile(r"\b\d+\s+items?\s+(?:is|are)\s+out\s+of\s+stock\b", re.I)
_FINAL_BUTTON = re.compile(r"\b(pay\b|pay now|pay ₹|pay with (debit|credit) card|place (your )?order|confirm (order|payment|and pay)|"
                           r"make payment|complete (order|purchase|payment))", re.I)

# Every page name this model can give (the checkout_states decision table covers each one).
PAGES = ("blank", "save_card_sheet", "bank_otp", "upi_qr", "off_store", "paid", "payment", "payment_failed",
         "order_summary", "address", "cart", "product", "my_orders", "captcha", "login", "store_otp", "unknown",
         "amazon_itemselect", "amazon_dead_page", "amazon_prime_upsell", "flipkart_pay_refusal",
         "flipkart_payment_retry", "jiomart_cart_loading", "jiomart_cart_empty", "jiomart_cart_out_of_stock")


def _new_states(key: str, url: str, text: str, dialogs: List[str], buttons: List[str], skeleton: int) -> Optional[Dict[str, Any]]:
    """18 Dec 2026 phase 1: today's new pages (see the detectors above). None = not one of them."""
    path = urlparse(url).path if url else ""
    if key == "amazon":
        upsell = next((d for d in dialogs if _AMZ_PRIME_UPSELL.search(d) and _AMZ_PRIME_BUTTONS.search(d)), "")
        if upsell:
            return {"page": "amazon_prime_upsell", "reason": upsell[:80], "confidence": 0.9, "overlay": upsell[:160]}
        if _AMZ_DEAD_TEXT.search(text):
            return {"page": "amazon_dead_page", "reason": "'not a functioning page' on " + (path[:60] or "/"), "confidence": 0.95}
        in_url, in_text = bool(_AMZ_ITEMSELECT_URL.search(url)), bool(_AMZ_ITEMSELECT_TEXT.search(text))
        if in_url or in_text:
            return {"page": "amazon_itemselect", "reason": ("address /itemselect" if in_url else "") +
                    (" + words" if in_text else ""), "confidence": 0.95 if (in_url and in_text) else 0.8}
    elif key == "flipkart":
        refusal_text = next((d for d in dialogs if _FK_REFUSAL.search(d)), "") or (text if _FK_REFUSAL.search(text) else "")
        retry_button = any(re.search(r"retry payment", b, re.I) for b in buttons) or re.search(r"retry payment", refusal_text, re.I)
        if refusal_text and retry_button:
            said = _FK_REFUSAL.search(refusal_text)
            words = _sentence_around(refusal_text, said.start(), said.end()) if said else refusal_text[:160]
            return {"page": "flipkart_pay_refusal", "reason": words[:200], "confidence": 0.9, "store_words": words[:200]}
        if "/payments" in path.lower() and re.search(r"complete payment", text, re.I):
            said = _FK_RETRY_WORDS.search(text)
            if said:
                words = _sentence_around(text, said.start(), said.end())
                return {"page": "flipkart_payment_retry", "reason": words[:200], "confidence": 0.9, "store_words": words[:200]}
    elif key == "jiomart":
        if _JM_CART_URL.search(path):
            if _JM_EMPTY.search(text):
                return {"page": "jiomart_cart_empty", "reason": "'Your cart is empty!' on " + path[:40], "confidence": 0.95}
            oos = _JM_OUT_OF_STOCK.search(text)
            if oos and not any(_JM_CHECKOUT_BUTTON.search(b.strip()) for b in buttons):
                # before the skeleton test: carousels under the red box may still show grey placeholders
                return {"page": "jiomart_cart_out_of_stock", "reason": f"'{oos.group(0)}' on " + path[:40],
                        "confidence": 0.9, "store_words": oos.group(0)}
            if skeleton and not any(_JM_CHECKOUT_BUTTON.search(b.strip()) for b in buttons):
                return {"page": "jiomart_cart_loading", "reason": f"{skeleton} grey placeholders, no checkout button",
                        "confidence": 0.85}
    return None


def _sentence_around(text: str, start: int, end: int) -> str:
    """The store's own sentence containing text[start:end] (its words for the person, never our paraphrase). Stays
    inside the visible line, so a heading above ('Complete Payment') is not glued on."""
    raw = str(text or "")
    line_start = raw.rfind("\n", 0, start) + 1
    line_end = raw.find("\n", end)
    line = " ".join(raw[line_start:(len(raw) if line_end < 0 else line_end)].split())
    piece = " ".join(raw[start:end].split())
    i = line.lower().find(piece.lower())
    if i < 0:
        return piece
    left = max(line.rfind(". ", 0, i), line.rfind("? ", 0, i), line.rfind("! ", 0, i))
    right = line.find(".", i + len(piece))
    return line[(left + 2 if left >= 0 else 0):(right + 1 if right >= 0 else len(line))].strip()


def store_key(store: str) -> str:
    s = (store or "").lower()
    return "reliance" if s.startswith("reliance") else s.replace(" ", "")


def _host(url: str) -> str:
    try:
        return (urlparse(url).hostname or "").lower()
    except Exception:  # noqa: BLE001
        return ""


def on_store(store: str, url: str) -> bool:
    host = _host(url)
    return any(host == h or host.endswith("." + h) for h in STORE_HOSTS.get(store_key(store), ()))


def classify(store: str, snap: Dict[str, Any]) -> Dict[str, Any]:
    """Name the page in `snap` (from _SNAPSHOT_JS). Returns {page, reason, confidence, url, overlay}."""
    key = store_key(store)
    url = str(snap.get("url") or "")
    text = str(snap.get("text") or "")
    dialogs = [str(d) for d in (snap.get("dialogs") or [])]
    inputs = [str(i) for i in (snap.get("inputs") or [])]
    buttons = [str(b) for b in (snap.get("buttons") or [])]
    overlay = next((d for d in dialogs if _SAVE_CARD_SHEET.search(d)), "")
    out = {"url": url, "overlay": overlay[:160],
           # 18 Dec 2026 phase 1: what sits next to the money button (checkout_states stops on an unknown tick)
           "final_button": next((b for b in buttons if _FINAL_BUTTON.search(b)), ""),
           "unticked": [str(u) for u in (snap.get("unticked") or [])][:6]}
    if not url or url.startswith(("about:", "data:", "chrome-error:")):
        return {**out, "page": "blank", "reason": url[:40] or "no address", "confidence": 1.0}
    if overlay:
        return {**out, "page": "save_card_sheet", "reason": overlay[:80], "confidence": 0.95}
    otp_box = any(re.search(r"otp|one.?time|passcode|tel:|number:", i) for i in inputs) and _OTP_TEXT.search(text)
    if not on_store(key, url):
        if otp_box:
            return {**out, "page": "bank_otp", "reason": f"OTP box on {_host(url)}", "confidence": 0.9}
        if _QR_TEXT.search(text):
            return {**out, "page": "upi_qr", "reason": f"QR on {_host(url)}", "confidence": 0.8}
        return {**out, "page": "off_store", "reason": _host(url), "confidence": 0.7}
    new = _new_states(key, url, text, dialogs, buttons, int(snap.get("skeleton") or 0))
    if new:
        return {**out, **new}
    for page, url_rx, text_rx, extra in STORE_RULES.get(key, []) + _COMMON_TAIL:
        if url_rx and not re.search(url_rx, url, re.I):
            continue
        if text_rx and not re.search(text_rx, text, re.I):
            if not url_rx:
                continue
            # URL matched but the words did not: weaker match, keep looking for a better one
            if page in ("payment", "paid", "payment_failed", "order_summary", "my_orders", "cart"):
                return {**out, "page": page, "reason": f"address {url_rx}", "confidence": 0.6}
            continue
        if extra == "login_inputs" and not url_rx and not any(re.search(r"password|tel:|email|mobile|otp", i) for i in inputs):
            continue
        conf = 0.9 if (url_rx and text_rx) else 0.75
        return {**out, "page": page, "reason": (f"address {url_rx}" if url_rx else "") + (" + words" if text_rx else ""),
                "confidence": conf}
    if otp_box:
        return {**out, "page": "store_otp", "reason": "OTP box on the store", "confidence": 0.7}
    if _QR_TEXT.search(text) and key in ("flipkart", "amazon", "croma"):
        return {**out, "page": "upi_qr", "reason": "QR words on the store's page", "confidence": 0.6}
    sub = re.search(r"/checkout/p/[^/?#]+/([a-z0-9_-]+)", url, re.I) if key == "amazon" else None
    if sub:  # 18 Dec 2026 (I4): name the new Amazon checkout sub-page in the record instead of a bare 'unknown'
        return {**out, "page": "unknown", "reason": f"Amazon checkout sub-page '{sub.group(1)[:30]}'", "confidence": 0.0}
    return {**out, "page": "unknown", "reason": (snap.get("title") or "")[:60], "confidence": 0.0}


def snapshot(driver) -> Dict[str, Any]:
    try:
        snap = driver.execute_script(_SNAPSHOT_JS) or {}
        return snap if isinstance(snap, dict) else {}
    except Exception as exc:  # noqa: BLE001
        try:
            return {"url": driver.current_url, "error": str(exc)[:120]}
        except Exception:  # noqa: BLE001
            return {"error": str(exc)[:120]}


def where_am_i(driver, store: str) -> Dict[str, Any]:
    snap = snapshot(driver)
    result = classify(store, snap)
    result["buttons"] = list(snap.get("buttons") or [])[:20]
    result["text"] = str(snap.get("text") or "")[:1500]
    result["dialogs"] = [str(d) for d in (snap.get("dialogs") or [])][:4]
    return result
