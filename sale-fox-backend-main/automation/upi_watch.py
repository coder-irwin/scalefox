"""UPI QR hand-off: after a person approved the store's QR step ("Show QR code" / "Generate QR code" / "Pay Now"),
show the store's own QR large in our window and watch the store page until the payment is done or has failed.

Nothing here pays or clicks anything: the person scans the QR in their UPI app. The watcher only READS the store page
(the store's own success / failure page) and updates the run:
  paid    -> order log row = Confirmed (+ the store's order ID), engine status "completed"
  failed  -> "Payment not completed" with the store's wording (QR expired / payment failed / cancelled)
  timeout -> "Payment not completed within N min"
Works the same on all stores: the QR is found by shape (square image / canvas / svg, also inside payment iframes).
"""
from __future__ import annotations

import base64
import re
import threading
import time
from typing import Any, Dict, Optional, Tuple
from urllib.parse import urlparse, urlsplit

from selenium.webdriver.common.by import By

WATCH_SECONDS = 12 * 60  # store QRs expire in ~5-10 min; after that nothing can be paid on it
BANK_WATCH_SECONDS = 15 * 60  # bank login / card OTP pages time out within ~10-15 min
POLL_SECONDS = 2.5

# Store order-success pages (Flipkart /orderresponse, Amazon /gp/buy/thankyou, JioMart / Reliance / Croma order-success
# or order-confirmation pages). A URL alone is enough; failure wording on the same page wins over it.
# 27 Dec 2026 (H9 dashboard E2E, F1, P1): these words were searched in the WHOLE address, query string included, so a bank
# OTP page whose URL carried the store's return address ('?ret=...orderConfirmation...') was taken as paid before any
# OTP was typed. Now only the PATH counts, and only on a store's own host (PAID_STORE_DOMAINS); a bank / gateway host
# is never 'paid'. The JioMart / Reliance gateway return '/cart/order-status?success=true' is the one store rule that
# reads the query, and only on the store's host.
_PAID_PATH_RE = re.compile(r"thank-?you|order-?success|order-?confirm|orderresponse|order-?placed|payment-?success", re.I)
_ORDER_STATUS_PATH_RE = re.compile(r"/order-status/?$", re.I)
_SUCCESS_TRUE_RE = re.compile(r"(?:^|&)success=true(?:&|$)", re.I)
# unified_automation.STORE_DOMAINS (every ordering store; test_h9_fix_a_paid_url keeps the two lists in step)
PAID_STORE_DOMAINS = ("amazon.in", "apple.com", "croma.com", "flipkart.com", "jiomart.com", "reliancedigital.in",
                      "samsung.com", "vivo.com", "mi.com", "oppo.com")


def store_host(host: str) -> bool:
    """The host is one of the ordering stores' own (www.flipkart.com, shop.samsung.com, secure8.store.apple.com), or a
    local test replica (tests serve the store's pages from 127.0.0.1). Never a bank / payment gateway."""
    host = (host or "").lower().rstrip(".")
    if host and _local_host(host):
        return True
    return any(host == d or host.endswith("." + d) for d in PAID_STORE_DOMAINS)


def paid_page(url: str) -> bool:
    """The address is a store's own order-success page (host + path only; the query string never counts, except the
    store's '/order-status?success=true' gateway return)."""
    try:
        parts = urlsplit(url or "")
    except ValueError:
        return False
    if not (store_host(parts.hostname or "") or (parts.scheme or "").lower() == "file"):  # (file:// = a saved test page)
        return False
    path = parts.path or ""
    if _PAID_PATH_RE.search(path):
        return True
    return bool(_ORDER_STATUS_PATH_RE.search(path) and _SUCCESS_TRUE_RE.search(parts.query or ""))


class _PaidUrl:
    """PAID_URL_RE kept for callers that do PAID_URL_RE.search(url) (croma_payment): it answers paid_page(url)."""
    pattern = "store host + order-success path (upi_watch.paid_page)"

    @staticmethod
    def search(url: str):
        return url if paid_page(url) else None


PAID_URL_RE = _PaidUrl()
# 17 Dec 2026 (Reliance Digital / JioMart, same platform + JioOnePay): the gateway returns to
# /cart/order-status?success=true&status=complete&order_id=JM6B18543401ECF970C8 (JioMart, seen live 9 Dec) or
# success=false on a failed payment. The order id is in the URL; the page text may carry none.
FAILED_URL_RE = re.compile(r"order-status\?(?:[^#]*&)?success=false\b", re.I)
URL_ORDER_ID_RE = re.compile(r"[?&]order_?id=([A-Za-z0-9-]{8,30})", re.I)
PAID_TEXT_RE = re.compile(
    r"your order (?:has been|is) (?:placed|confirmed)|order (?:placed|confirmed) successfully|placed successfully|"
    r"thank you for (?:your order|shopping)|order placed[,!.]|payment (?:successful|received|success)", re.I)
FAILED_TEXT_RE = re.compile(
    r"(payment (?:failed|unsuccessful|declined|cancell?ed|timed out|was declined)|revise your payment|transaction (?:failed|declined|cancell?ed|"
    r"timed out)|qr(?: code)? (?:has )?expired|session (?:has )?(?:expired|timed out))", re.I)
from order_log import ORDER_ID_RE, extract_order_id  # noqa: E402
UNPAID_TEXT_RE = re.compile(r"complete (?:your |the )?payment|revise (?:your )?payment|payment pending|awaiting payment|"
                            r"scan (?:the |this )?qr|pay (?:using|via|with) (?:any )?upi|retry payment", re.I)
# 24 Dec 2026 live (Mi / Juspay QR): "Approve payment within: 09:39"
EXPIRY_RE = re.compile(r"(?:expires?|valid|approve payment within)[^0-9]{0,30}(\d{1,2}:\d{2})", re.I)
# 19 Dec 2026 12:51 live (Samsung UPI, owner-approved, unpaid): the 'Scan QR & Pay' modal says "This QR code will expire
# 04M : 59S" (minutes / seconds written apart)
EXPIRY_MS_RE = re.compile(r"(?:expires?|valid)[^0-9]{0,30}(\d{1,2})\s*M\s*:\s*(\d{1,2})\s*S\b", re.I)
# Same run: when the QR expired unscanned Samsung went to
# /in/orderConfirmation;orderCode=IN261219-10000123_7;isPaymentAwaiting=true?viewEnd=true - "Thank you. Your order has
# been received" / "Your payment confirmation is still awaited. Your order will be processed post realization of the
# payment." / "Order number: IN261219-10000123". The URL says order-confirmation, but nothing was paid: an order that
# exists and waits for its payment (never 'paid').
AWAITING_ORDER_RE = re.compile(r"[;?&]isPaymentAwaiting=true\b|payment confirmation is still awaited|"
                               r"processed post realization of the payment", re.I)
# Samsung's order code in the URL carries a '_N' suffix the page's 'Order number' does not ('IN261219-10000123_7')
ORDER_CODE_URL_RE = re.compile(r"[;?&]orderCode=([A-Za-z0-9-]{6,30}?)(?:_\d+)?(?=[;?&#]|$)", re.I)


def expiry_text(text: str) -> str:
    """The QR's remaining time as 'MM:SS' ('' when the page shows none)."""
    m = EXPIRY_RE.search(text or "")
    if m:
        return m.group(1)
    m = EXPIRY_MS_RE.search(text or "")
    return f"{int(m.group(1)):02d}:{int(m.group(2)):02d}" if m else ""


def url_order_id(url: str) -> str:
    """The order number a store puts in its URL (order_id=... / Samsung's orderCode=... without the '_N' suffix)."""
    m = URL_ORDER_ID_RE.search(url or "") or ORDER_CODE_URL_RE.search(url or "")
    return m.group(1) if m else ""


def awaiting_order(url: str, text: str) -> Tuple[str, str]:
    """(order number, the store's words) when the page is an order that exists but still waits for its payment
    (Samsung's isPaymentAwaiting page); ('', '') otherwise."""
    m = AWAITING_ORDER_RE.search(url or "") or AWAITING_ORDER_RE.search(text or "")
    if not m:
        return "", ""
    words = re.search(r"your payment confirmation is still awaited[^\n]{0,120}", text or "", re.I)
    return (extract_order_id(text or "") or url_order_id(url)), (words.group(0).strip() if words else "payment awaited")

_FIND_QR_JS = r"""
const out = [];
for (const e of document.querySelectorAll('img, canvas, svg, [class*="qr" i], [id*="qr" i]')) {
  const r = e.getBoundingClientRect();
  if (r.width < 90 || r.height < 90 || r.width > 720 || Math.abs(r.width - r.height) > 0.2 * r.width) continue;
  const st = getComputedStyle(e);
  if (st.visibility === 'hidden' || st.display === 'none' || Number(st.opacity) === 0) continue;
  let blurred = /blur\(/.test(st.filter);
  for (let n = e.parentElement, i = 0; n && i < 4; n = n.parentElement, i++) if (/blur\(/.test(getComputedStyle(n).filter)) blurred = true;
  const cls = typeof e.className === 'string' ? e.className : (e.className && e.className.baseVal) || '';
  const attrs = [e.getAttribute('alt'), (e.getAttribute('src') || '').slice(0, 300), cls, e.id, e.getAttribute('aria-label')].join(' ');
  if (blurred) continue;
  out.push([e, /qr/i.test(attrs) ? 1 : 0, r.width * r.height]);
}
out.sort((a, b) => (b[1] - a[1]) || (b[2] - a[2]));
const text = document.body ? document.body.innerText : '';
// 17 Dec 2026 19:33 live (Croma UPI paid): the order-confirmation page's square product photo was taken for the QR
// because the page says 'Payment method UPI'; the run kept 'waiting' after the payment. A picture that is not marked
// as a QR counts only when the page asks to SCAN, and never when its alt text names something (a product photo).
const scan = /\bscan\b|qr code/i.test(text);
const top = out[0];
if (!top) return null;
if (top[1]) return top[0];
const alt = (top[0].getAttribute && top[0].getAttribute('alt')) || '';
return scan && !/[a-z]{3,}\s+[a-z]{3,}/i.test(alt.replace(/qr|upi|scan|code|pay/gi, '')) ? top[0] : null;
"""


def capture_qr(driver) -> Optional[bytes]:
    """PNG of the store's visible (not blurred) QR, searched in the page and in its payment iframes."""
    def grab() -> Optional[bytes]:
        el = driver.execute_script(_FIND_QR_JS)
        if el is None:
            return None
        driver.execute_script("arguments[0].scrollIntoView({block: 'center'});", el)
        return el.screenshot_as_png

    try:
        driver.switch_to.default_content()
        png = grab()
        if png:
            return png
        for frame in driver.find_elements(By.TAG_NAME, "iframe"):
            try:
                if not frame.is_displayed():
                    continue
                driver.switch_to.frame(frame)
                png = grab()
                driver.switch_to.default_content()
                if png:
                    return png
            except Exception:
                driver.switch_to.default_content()
    except Exception:
        try:
            driver.switch_to.default_content()
        except Exception:
            pass
    return None


def page_text(driver) -> str:
    """Visible text of the page and its iframes (payment gateways render inside iframes)."""
    parts = []
    try:
        driver.switch_to.default_content()
        parts.append(driver.find_element(By.TAG_NAME, "body").text or "")
        for frame in driver.find_elements(By.TAG_NAME, "iframe")[:6]:
            try:
                if frame.is_displayed():
                    driver.switch_to.frame(frame)
                    parts.append(driver.find_element(By.TAG_NAME, "body").text or "")
            except Exception:
                pass
            finally:
                driver.switch_to.default_content()
    except Exception:
        pass
    return "\n".join(parts)


def _page(url: str) -> str:
    return (url or "").split("?", 1)[0].split("#", 1)[0].rstrip("/")


def classify(url: str, text: str, qr_visible: bool, start_url: str = "") -> Tuple[str, str]:
    """('paid', order_id) | ('failed', store wording) | ('waiting', '').
    Success wording / an order number counts only once the page has LEFT the page the payment started on: on 8 Dec
    2026 Amazon's checkout small print ("…once your order is placed") was read as paid while nothing had happened."""
    failed = FAILED_TEXT_RE.search(text or "")
    if failed:
        return "failed", failed.group(1)
    if awaiting_order(url, text)[1]:  # 19 Dec 2026 (Samsung): an order page that still waits for its payment
        return "unpaid_order", awaiting_order(url, text)[1]
    if FAILED_URL_RE.search(url or ""):
        return "failed", "payment not successful (the store's order-status page says success=false)"
    paid_url = paid_page(url)
    in_url = url_order_id(url) if paid_url else ""
    order_id = extract_order_id(text or "") or in_url
    moved = _page(url) != _page(start_url)
    # 9 Dec 2026: Amazon's "Scan and Pay with UPI" creates the order first and shows the QR on an order/thank-you
    # page; the order then said "Payment Failed - Revise your payment". A QR on screen or wording that the payment
    # is still due is never "paid", whatever the address says.
    if qr_visible or UNPAID_TEXT_RE.search(text or ""):
        return "waiting", ""
    if not store_host(urlparse(url or "").hostname or "") and urlparse(url or "").hostname:
        return "waiting", ""  # 27 Dec 2026 (H9 F1): a bank / gateway page is never 'paid', whatever it says
    if paid_url or (moved and (PAID_TEXT_RE.search(text or "") or ORDER_ID_RE.search(text or ""))):
        return "paid", order_id
    return "waiting", ""


# ---- 16 Dec 2026 (owner): bank OTP typed in OUR dashboard, passed to the bank page by the bot --------------------
# The bank / 3-D Secure page (often inside an iframe or a new tab) shows a one-time-password box. While the run waits
# for the bank, the watcher looks for that box; when it is there the dashboard shows "Enter bank OTP". The OTP the person
# types there is held in memory only (engine.pending_bank_otp), typed into the bank's box and submitted, then cleared.
# 17 Dec 2026 10:26 (live client order, Flipkart card): IndusInd 'ID Check' page = text 'Enter OTP sent to your registered
# mobile number', one input placeholder 'Enter OTP', buttons 'Resend OTP' and 'Confirm & Pay'. Other Indian ACS pages
# (HDFC NetSafe, ICICI, SBI, Axis, Kotak) name the box otp / otpValue / txtOtp / security code, label it 'One Time
# Password', or split it into 4-8 single-digit boxes. The box is matched by its own attributes, by the <label> that
# points at it, and last by the page wording + a short numeric/password input; the split row is found by maxLength 1.
_FIND_OTP_JS = r"""
// 17 Dec 2026 (owner: 'any bank'): some 3-D Secure pages (Visa / Mastercard web components) keep the box and the
// button inside an open shadow root; the search goes through those too.
const deepAll = (sel, root = document) => { const out = [...root.querySelectorAll(sel)];
  for (const el of root.querySelectorAll('*')) if (el.shadowRoot) out.push(...deepAll(sel, el.shadowRoot)); return out; };
const vis = e => { const r = e.getBoundingClientRect(); const st = getComputedStyle(e);
  return r.width > 12 && r.height > 10 && st.visibility !== 'hidden' && st.display !== 'none'; };
// 17 Dec 2026 14:08 (Croma recon): on croma.com/payment ('Instant discount ... applied on the bank verification (OTP)
// page') a Croma input was taken for the bank's OTP box. A sentence about a LATER 'OTP page' is not an ask; card-form /
// PIN / voucher inputs are never the OTP box.
const text = (document.body && document.body.innerText || '').replace(/[^\n.]*\botp\)?\s+page\b[^\n.]*/gi, '');
const notOtp = /cc-(?:number|exp|csc)|card.?number|cvv|cvc|expir|mm.?\/.?yy|pin.?code|pincode|postal|zip|coupon|voucher|gift/i;
// 17 Dec 2026: a filled card number on screen = the store's card form, never the bank's OTP page - unless it is covered
// (16:01 live, JioOnePay: its own 'OTP Verification' panel lay over the filled card form) or a marked OTP box is shown.
const onTop = i => { const r = i.getBoundingClientRect(); if (r.bottom < 0 || r.top > innerHeight || r.right < 0 || r.left > innerWidth) return true;
  const e = document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2); return !!e && (e === i || i.contains(e) || e.contains(i)); };
const marked = deepAll('input').some(i => vis(i) && onTop(i) && (/one-time-code/i.test(i.autocomplete || '') || /\botp\b|native.?otp|one.?time/i.test([i.name, i.id, i.getAttribute('aria-label')].join(' '))));
if (!marked && deepAll('input').some(i => vis(i) && onTop(i) && /^\d{13,19}$/.test((i.value || '').replace(/[\s-]/g, '')))) return null;
const ins = deepAll('input').filter(i => vis(i) && !/hidden|checkbox|radio|submit|button|image|file|email|search|url/.test(i.type)
  && !notOtp.test([i.name, i.id, i.placeholder, i.getAttribute('aria-label'), i.autocomplete].join(' ')));
const labelOf = i => { const parts = [];
  if (i.id) for (const l of document.querySelectorAll('label[for="' + CSS.escape(i.id) + '"]')) parts.push(l.innerText || '');
  const wrap = i.closest('label'); if (wrap) parts.push(wrap.innerText || '');
  return parts.join(' '); };
const attrs = i => [i.name, i.id, i.placeholder, i.getAttribute('aria-label'), i.getAttribute('aria-labelledby'),
  i.autocomplete, i.className, i.getAttribute('data-testid'), i.title, labelOf(i)].join(' ');
const otpWord = /\botp\b|otp[_\-]?(value|code|pass|no|num|input|field|text)|txt.?otp|one.?time|passcode|pass.?code|verification code|auth.?code|security code|secure code|3d.?secure/i;
const pageAsks = /\bOTP\b|one[- ]time (password|passcode|pin)|verification code|authentication code|security code|passcode/i.test(text);
let box = ins.find(i => /one-time-code/i.test(i.autocomplete || '')) || ins.find(i => otpWord.test(attrs(i)));
// split boxes (one digit each): the first of a row of 4-8 single-character inputs, even when they are named digit1..6
const singles = ins.filter(i => i.maxLength === 1);
if (!box && singles.length >= 4 && singles.length <= 8 && (pageAsks || singles.some(i => otpWord.test(attrs(i))))) box = singles[0];
if (!box && pageAsks) {
  box = ins.find(i => (i.maxLength >= 4 && i.maxLength <= 8) || /tel|number|password/.test(i.type));
  // a bank page that asks for the OTP and shows exactly one free text box: that is the box (Kotak / SBI have no name on it)
  if (!box) { const free = ins.filter(i => !i.readOnly && (i.type === 'text' || !i.type)); if (free.length === 1) box = free[0]; }
}
return box || null;
"""
# The submit button: 'Submit' / 'Verify' / 'Confirm & Pay' (IndusInd) / 'Make Payment' / 'Pay' / 'Continue'; never
# 'Resend OTP', 'Cancel', 'Back' or an 'Exit' link, which sit next to it. A real <button>/<input type=submit> wins over
# a styled <a>/<div> of the same wording; first match in page order otherwise.
_OTP_SUBMIT_RE = (r"^(submit|verify|validate|confirm|continue|proceed|pay|authenticate|authorise|authorize|make payment|"
                  r"complete payment|submit otp|verify otp|confirm payment|confirm & pay|confirm and pay|pay now|next|done|ok|approve|authenticate & pay|go)\b")
_OTP_SUBMIT_SKIP_RE = (r"resend|cancel|back|exit|abort|decline|later|change|another|shopping|help|forgot|regenerate|"
                       r"not received|didn.t receive")
_OTP_SUBMIT_JS = r"""
// 17 Dec 2026 (owner: 'any bank'): some 3-D Secure pages (Visa / Mastercard web components) keep the box and the
// button inside an open shadow root; the search goes through those too.
const deepAll = (sel, root = document) => { const out = [...root.querySelectorAll(sel)];
  for (const el of root.querySelectorAll('*')) if (el.shadowRoot) out.push(...deepAll(sel, el.shadowRoot)); return out; };
const vis = e => { const r = e.getBoundingClientRect(); return r.width > 20 && r.height > 10; };
const want = new RegExp(arguments[0], 'i'); const skip = new RegExp(arguments[1], 'i');
const label = e => ((e.innerText || e.value || e.getAttribute('aria-label') || e.title || '') + '').replace(/\s+/g, ' ').trim();
const hits = deepAll('button, input[type=submit], input[type=button], a, [role=button]')
  .filter(e => vis(e) && !e.disabled && e.getAttribute('aria-disabled') !== 'true')
  .filter(e => { const t = label(e); return t.length <= 40 && want.test(t) && !skip.test(t); });
// 17 Dec 2026 16:01 (JioOnePay): its OTP panel lies over the card form whose 'Pay ₹…' is still in the page. A control
// the person can see (on top) beats a covered one; OTP wording ('Verify OTP', 'Submit', 'Confirm') beats a bare 'Pay';
// a real <button>/<input> beats a styled link. Ties keep page order.
const onTop = e => { const r = e.getBoundingClientRect(); if (r.bottom < 0 || r.top > innerHeight) return true;
  const x = document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2); return !!x && (x === e || e.contains(x) || x.contains(e)); };
const score = e => (onTop(e) ? 4 : 0) + (/otp|verify|submit|confirm|authenticat|authori|approve|validate/i.test(label(e)) ? 2 : 0)
  + (/^(button|input)$/i.test(e.tagName) ? 1 : 0);
const ranked = hits.map((e, i) => [score(e), i, e]).sort((a, b) => b[0] - a[0] || a[1] - b[1]);
return ranked.length ? ranked[0][2] : null;
"""

# The row of single-digit boxes the found box belongs to (itself included), in page order; [] when the box is a
# normal 4-8 character input. Looks up to five ancestors for a container holding 4-8 maxLength-1 inputs.
_SPLIT_ROW_JS = r"""
const b = arguments[0]; if (!b || b.maxLength !== 1) return [];
const vis = e => { const r = e.getBoundingClientRect(); return r.width > 8 && r.height > 8; };
let p = b.parentElement;
for (let i = 0; p && i < 5; p = p.parentElement, i++) {
  const row = [...p.querySelectorAll('input')].filter(e => e.maxLength === 1 && vis(e) && !/hidden|checkbox|radio/.test(e.type));
  if (row.length >= 4 && row.length <= 8 && row.includes(b)) return row;
}
return [];
"""


def find_otp_submit(driver):
    """The bank page's submit button in the CURRENT frame (the one find_otp_box left the driver in), or None."""
    return driver.execute_script(_OTP_SUBMIT_JS, _OTP_SUBMIT_RE, _OTP_SUBMIT_SKIP_RE)


def _in_frames(driver, fn, depth: int = 3):
    """Run fn(driver) in the page and its visible frames; returns (result, frame_path) with the driver LEFT in that frame."""
    try:
        r = fn(driver)
        if r:
            return r
    except Exception as exc:  # noqa: BLE001
        _raise_if_timeout(exc)  # a page that stopped answering: never walk its frames one timeout at a time
    if depth <= 0:
        return None
    try:
        frames = [f for f in driver.find_elements(By.CSS_SELECTOR, "iframe, frame") if f.is_displayed()]
    except Exception:  # noqa: BLE001
        return None
    for f in frames:
        try:
            driver.switch_to.frame(f)
            r = _in_frames(driver, fn, depth - 1)
            if r:
                return r
            driver.switch_to.parent_frame()
        except Exception:  # noqa: BLE001
            try:
                driver.switch_to.parent_frame()
            except Exception:  # noqa: BLE001
                pass
    return None


def _otp_box_digits(driver) -> str:
    """Digits currently in the bank's OTP box (single box or split cells), '' when none. Leaves default content."""
    try:
        box = find_otp_box(driver)  # driver left in the box's frame
        if box is None:
            return ""
        v = driver.execute_script("""const b = arguments[0];
            if (b.maxLength === 1) { const p = b.parentElement && b.parentElement.parentElement || document;
              return [...p.querySelectorAll('input')].filter(i => i.maxLength === 1).map(i => i.value || '').join(''); }
            return b.value || '';""", box) or ""
        return "".join(ch for ch in str(v) if ch.isdigit())
    except Exception:  # noqa: BLE001
        return ""
    finally:
        try:
            driver.switch_to.default_content()
        except Exception:  # noqa: BLE001
            pass


def _press_otp_submit(driver) -> bool:
    """Press the bank's Confirm / Submit next to a filled OTP box; True when a control was clicked."""
    try:
        if find_otp_box(driver) is None:  # puts the driver in the box's frame, where the button lives
            return False
        btn = find_otp_submit(driver)
        if btn is None:
            return False
        try:
            btn.click()
        except Exception:  # noqa: BLE001
            driver.execute_script("arguments[0].click();", btn)
        return True
    except Exception:  # noqa: BLE001
        return False
    finally:
        try:
            driver.switch_to.default_content()
        except Exception:  # noqa: BLE001
            pass


_OTP_SENT_TO_RE = re.compile(r"((?:one[- ]time password|otp)[^.\n]{0,60}?(?:sent|delivered)[^.\n]{0,40}?(?:to|on)[^.\n]{0,40}?"
                             r"(?:[x*•]{2,}[\dx*•\s-]{0,12}\d{2,4}|\d{2,4}[x*•]{2,}\d{2,4}|[\w.*•]+@[\w.-]+))", re.I)
_OTP_TIMER_RE = re.compile(r"((?:time remaining|expires? in|will expire in|valid for|session time-?out in)[:\s]*"
                           r"(?:\d{1,2}\s*(?:min\.?|minutes?|m)\s*\d{0,2}\s*(?:sec\.?|seconds?|s)?|\d{1,2}:\d{2})(?:\s*mins?)?)", re.I)


_BANK_OTP_REJECTED_RE = re.compile(r"(?:invalid|incorrect|wrong|mismatch(?:ed)?|expired)\s*(?:otp|one[- ]time password|code)[^.\n]{0,60}"
                                   r"|(?:otp|one[- ]time password)(?:\s+\w+){0,3}?\s+(?:is\s+|was\s+)?(?:invalid|incorrect|wrong|expired|not valid)[^.\n]{0,60}"
                                   r"|attempts?\s*(?:left|remaining)\s*:?\s*\d", re.I)

# 17 Dec 2026 16:24 live (JioMart, JioOnePay's own OTP panel): a wrong OTP got "Something went wrong! Please try
# again." under the box - no word "OTP" in it. A general failure line counts as the bank's answer ONLY right after an
# OTP was sent and while the OTP box is still on screen.
_BANK_OTP_ERROR_RE = re.compile(r"something went wrong[^.\n]{0,60}|(?:verification|authentication|validation) failed[^.\n]{0,60}"
                                r"|(?:could not|unable to|failed to) (?:verify|validate|authenticate)[^.\n]{0,60}"
                                r"|please try again(?: later)?", re.I)


def _bank_otp_hint(text: str) -> str:
    """The bank's own words about the OTP: where it was sent and how long is left. '' when the page says neither."""
    text = " ".join(str(text or "").split())
    parts = []
    m = _OTP_SENT_TO_RE.search(text)
    if m:
        parts.append(m.group(1).strip()[:110])
    t = _OTP_TIMER_RE.search(text)
    if t:
        parts.append(t.group(1).strip()[:40])
    return " · ".join(parts)


def find_otp_box(driver):
    try:
        driver.switch_to.default_content()
    except Exception:  # noqa: BLE001
        pass
    return _in_frames(driver, lambda d: d.execute_script(_FIND_OTP_JS))


# ---- 17 Dec 2026 10:57-11:08 (live client order, Flipkart card, IndusInd 'ID Check'): the OTP was sent from the
# dashboard, ONE character appeared in the bank's box and then every Selenium command on the session hung; otp_state
# stayed 'sending' for 7+ min and the live view froze. Two fixes here:
#   1. the typing runs in a worker thread with a hard deadline (OTP_TYPE_SECONDS): when it does not finish in time the
#      run says so (otp_state 'error' + what to do) and the watcher keeps going, so a second OTP can be sent;
#   2. digits are typed one at a time with a fresh lookup of the box between them (bank pages re-render the input on
#      each keystroke: a stale element reference or a swallowed digit no longer breaks the whole OTP), each digit is
#      read back and re-typed up to 3 times when the page dropped it.
OTP_TYPE_SECONDS = 20.0
OTP_DIGIT_PAUSE = 0.12
OTP_DIGIT_RETRIES = 3
OTP_PAGE_LOAD_S = 8.0  # page-load / script timeout while the OTP is typed (a navigation the page never finishes)


def _usual_timeouts() -> Tuple[float, float]:
    """(page-load, script) timeouts every checkout Chrome runs with (chrome_session), restored after the typing."""
    try:
        import chrome_session
        return float(chrome_session.PAGE_LOAD_TIMEOUT_S), float(chrome_session.SCRIPT_TIMEOUT_S)
    except Exception:  # noqa: BLE001
        return 45.0, 30.0
OTP_TYPE_TIMEOUT_DETAIL = ("The bank page did not accept the typing within {seconds:g} s: click the OTP field in the live "
                           "view and type it there, or press Resend OTP")


def _raise_if_timeout(exc: BaseException) -> None:
    """A chromedriver timeout (page still loading / renderer not answering) ends the typing at once: retrying would
    wait the whole page-load timeout again on every command (17 Dec 2026 11:26, ACS page navigating on input)."""
    text = str(exc).lower()
    if type(exc).__name__ == "TimeoutException" or "timed out" in text or "timeout" in text:
        raise exc

_CLEAR_INPUT_JS = r"""
const el = arguments[0]; if (!el) return;
const proto = Object.getPrototypeOf(el); const d = proto && Object.getOwnPropertyDescriptor(proto, 'value');
if (d && d.set) d.set.call(el, ''); else el.value = '';
el.dispatchEvent(new Event('input', {bubbles: true})); el.dispatchEvent(new Event('change', {bubbles: true}));
"""


def _box_here(driver):
    """Fresh lookup of the OTP box in the CURRENT frame (the one find_otp_box left the driver in), or None."""
    try:
        return driver.execute_script(_FIND_OTP_JS)
    except Exception as exc:  # noqa: BLE001
        _raise_if_timeout(exc)
        return None


def _digits_of(el) -> Optional[str]:
    """Digits in the element's value; None when the element is gone (stale: the page re-rendered it)."""
    if el is None:
        return None
    try:
        return "".join(ch for ch in (el.get_attribute("value") or "") if ch.isdigit())
    except Exception as exc:  # noqa: BLE001
        _raise_if_timeout(exc)
        return None


def _clear_box(driver, el) -> None:
    try:
        el.clear()
    except Exception as exc:  # noqa: BLE001
        _raise_if_timeout(exc)
    if _digits_of(el):
        try:
            driver.execute_script(_CLEAR_INPUT_JS, el)
        except Exception as exc:  # noqa: BLE001
            _raise_if_timeout(exc)


def _type_one_box(driver, box, otp: str, pause: float) -> str:
    """Type `otp` digit by digit into a single OTP input; returns the digits the box holds at the end."""
    for attempt_pass in range(2):  # a second pass (after clearing) when the page garbled the first
        current = _box_here(driver) or box
        _clear_box(driver, current)
        try:
            current.click()
        except Exception as exc:  # noqa: BLE001
            _raise_if_timeout(exc)
        garbled = False
        for i, digit in enumerate(otp):
            want = otp[:i + 1]
            for _retry in range(OTP_DIGIT_RETRIES):
                current = _box_here(driver) or current  # re-rendered on the last keystroke? use the new node
                try:
                    current.send_keys(digit)
                except Exception as exc:  # noqa: BLE001  (stale between lookup and keystroke: look again)
                    _raise_if_timeout(exc)
                    time.sleep(pause)
                    continue
                time.sleep(pause)
                have = _digits_of(_box_here(driver) or current)
                if have == want:
                    break
                if have is None or have == otp[:i]:  # swallowed (or the node was swapped): type this digit again
                    continue
                garbled = True  # something else is in the box (doubled digit, leftover): start over once
                break
            else:
                break  # three tries did not land this digit: stop this pass
            if garbled:
                break
        have = _digits_of(_box_here(driver) or current) or ""
        if have == otp or attempt_pass == 1:
            return have
    return have


def _type_split_row(driver, otp: str, pause: float) -> str:
    """One digit per cell of a 4-8 single-character row (fresh cell lookup each time); returns the digits held."""
    def fresh_row():
        box = _box_here(driver)
        if box is None:
            return []
        try:
            return driver.execute_script(_SPLIT_ROW_JS, box) or []
        except Exception as exc:  # noqa: BLE001
            _raise_if_timeout(exc)
            return []

    row = fresh_row()
    for cell in row:
        _clear_box(driver, cell)
    for i, digit in enumerate(otp):
        for _retry in range(OTP_DIGIT_RETRIES):
            row = fresh_row() or row
            if i >= len(row):
                break
            cell = row[i]
            try:
                cell.click()
            except Exception as exc:  # noqa: BLE001
                _raise_if_timeout(exc)
            try:
                cell.send_keys(digit)
            except Exception as exc:  # noqa: BLE001
                _raise_if_timeout(exc)
                time.sleep(pause)
                continue
            time.sleep(pause)
            row = fresh_row() or row
            if i < len(row) and _digits_of(row[i]) == digit:
                break
    row = fresh_row() or row
    return "".join(_digits_of(cell) or "" for cell in row)


def type_bank_otp(driver, otp: str, pause: float = OTP_DIGIT_PAUSE) -> str:
    """Type the OTP into the bank's box and press its Submit / Verify; returns '' when done, else what went wrong."""
    box = find_otp_box(driver)  # leaves the driver in the box's frame
    if box is None:
        return "the bank's OTP box is no longer on the page"
    try:
        box.click()
    except Exception as exc:  # noqa: BLE001
        _raise_if_timeout(exc)
    # 17 Dec 2026 (replica pages, not yet seen live): split boxes (one digit each, 4-8 of them, Axis / Kotak-style ACS)
    # are typed one digit per box in the row's own order; a maxLength-1 box can only hold the first digit of the number.
    try:
        row = driver.execute_script(_SPLIT_ROW_JS, box) or []
    except Exception as exc:  # noqa: BLE001
        _raise_if_timeout(exc)
        row = []
    if len(row) >= len(otp) and len(row) <= 8:
        typed = _type_split_row(driver, otp, pause)
    else:
        typed = _type_one_box(driver, box, otp, pause)
    if typed != otp:
        return "the bank's OTP box did not take the number"
    time.sleep(0.4)
    box = _box_here(driver) or box
    # 17 Dec 2026 (owner: 'any bank'): many banks enable Submit only after their own check of the typed OTP
    btn = None
    for _ in range(8):
        btn = find_otp_submit(driver)
        if btn is not None:
            break
        time.sleep(0.4)
    if btn is not None:
        try:
            btn.click()
        except Exception:  # noqa: BLE001
            driver.execute_script("arguments[0].click();", btn)
    elif _enter_is_safe(driver, box):
        from selenium.webdriver.common.keys import Keys
        box.send_keys(Keys.ENTER)
    else:
        return "the bank page has no Submit / Confirm button the app can press safely: press it in the window"
    try:
        driver.switch_to.default_content()
    except Exception:  # noqa: BLE001
        pass
    return ""


# Enter in the OTP box submits its form through the form's FIRST submit control: never when that is 'Resend OTP' /
# 'Cancel' (a new OTP would void the one just typed).
_ENTER_DEFAULT_JS = r"""const f = arguments[0] && arguments[0].form; if (!f) return '';
  const b = f.querySelector('button:not([type]), button[type=submit], input[type=submit], input[type=image]');
  return b ? ((b.innerText || b.value || b.alt || '') + '').trim() : '';"""


def _enter_is_safe(driver, box) -> bool:
    try:
        default = str(driver.execute_script(_ENTER_DEFAULT_JS, box) or "")
    except Exception:  # noqa: BLE001
        return False
    return not re.search(_OTP_SUBMIT_SKIP_RE, default, re.I)


def typing_lock(engine) -> threading.Lock:
    """The engine's typing lock (unified_automation creates it; made here for engines that lack one, e.g. in tests).
    The live-view capture skips its frame while this is held, so no command interleaves with the typing."""
    lock = getattr(engine, "typing_lock", None)
    if lock is None:
        with engine.lock:
            lock = getattr(engine, "typing_lock", None)
            if lock is None:
                lock = engine.typing_lock = threading.Lock()
    return lock


def type_bank_otp_guarded(engine, driver, otp: str, seconds: float = OTP_TYPE_SECONDS, type_fn=None) -> Tuple[str, Optional[threading.Thread]]:
    """Run type_bank_otp in a worker thread under the engine's typing lock with a hard deadline.
    Returns (problem, worker): problem '' when typed and submitted, the bank-page wording when not, or
    OTP_TYPE_TIMEOUT_DETAIL when the typing did not finish in `seconds` (the worker is then still running; it
    updates the run itself if it finishes later). Nothing but engine.pending_bank_otp's value is ever typed."""
    type_fn = type_fn or type_bank_otp
    result: Dict[str, Any] = {}
    started = time.time()
    timed_out = threading.Event()

    def set_timeouts(page_load_s: float, script_s: float) -> None:
        for setter, value in ((getattr(driver, "set_page_load_timeout", None), page_load_s),
                              (getattr(driver, "set_script_timeout", None), script_s)):
            try:
                if callable(setter):
                    setter(value)
            except Exception:  # noqa: BLE001
                pass

    def run():
        try:
            with typing_lock(engine):
                # 17 Dec 2026 11:26 (Amazon card, same ACS page): the session blocked the moment digits went into the
                # box, most likely on a navigation the page starts on input and never finishes (chromedriver waits
                # for it on EVERY command, up to the page-load timeout). While typing, that wait is cut to
                # OTP_PAGE_LOAD_S so a stuck command raises quickly; the usual timeouts come back afterwards.
                set_timeouts(OTP_PAGE_LOAD_S, OTP_PAGE_LOAD_S)
                try:
                    problem = type_fn(driver, otp)
                finally:
                    set_timeouts(_usual_timeouts()[0], _usual_timeouts()[1])
        except Exception as exc:  # noqa: BLE001
            text = str(exc).split("\n", 1)[0][:80]
            problem = (f"the bank page kept loading after the keystrokes ({text})" if "timed out" in text.lower()
                       or "timeout" in text.lower() else f"could not type it ({text})")
        result["problem"] = problem or ""
        if timed_out.is_set():  # the watcher already reported the timeout: say how it really ended
            took = time.time() - started
            if problem:
                engine.log(f"The late bank OTP typing ended after {took:.0f} s: {problem}.", "WARNING")
            else:
                _set(engine, otp_needed=False, otp_state="sent", detail="OTP sent to the bank (late); waiting for the result...")
                engine.log(f"Typed the bank OTP from the dashboard and submitted it after all ({took:.0f} s).", "SUCCESS")
        try:
            driver.switch_to.default_content()
        except Exception:  # noqa: BLE001
            pass

    worker = threading.Thread(target=run, daemon=True, name="bank-otp-typing")
    worker.start()
    worker.join(seconds)
    if worker.is_alive():
        timed_out.set()
        return OTP_TYPE_TIMEOUT_DETAIL.format(seconds=seconds), worker
    return result.get("problem", ""), None


def submit_bank_otp(engine, otp: str) -> str:
    """Called by the dashboard. Returns '' when accepted for typing, else why not."""
    otp = "".join(ch for ch in str(otp or "") if ch.isdigit())
    if not 4 <= len(otp) <= 8:
        return "The OTP is 4 to 8 digits."
    upi = engine.state.get("upi") or {}
    if upi.get("kind") != "bank" or upi.get("state") != "waiting":
        return "No bank payment is waiting for an OTP right now."
    engine.pending_bank_otp = otp
    _set(engine, otp_state="sending", detail="Typing your OTP into the bank page...")
    return ""


def _set(engine, **changes) -> None:
    with engine.lock:
        upi = dict(engine.state.get("upi") or {})
        upi.update(changes)
        engine.state["upi"] = upi


def stop_watch(engine) -> None:
    ev = getattr(engine, "upi_watch_stop", None)
    if ev is not None:
        ev.set()


NETBANKING_WORDS = ("netbanking", "net banking", "net_banking", "nb")
NETBANKING_DETAIL = "Log in at your bank in the live view (the app never types bank details)."


def bank_method(kind: str, card_last4: Any = "", payment_method: Any = "") -> str:
    """'upi' | 'card' | 'netbanking' for the payment step being watched (24 Dec 2026: the dashboard shows the bank-OTP
    box only for cards; net banking is a log-in at the bank in the live view)."""
    if kind == "upi":
        return "upi"
    if str(card_last4 or "").strip().upper() == "NETBANKING" or str(payment_method or "").strip().lower() in NETBANKING_WORDS:
        return "netbanking"
    return "card"


def start_watch(engine, amount: str = "", seconds: int = WATCH_SECONDS, kind: str = "upi",
                method: str = "") -> Optional[threading.Thread]:
    """Called when a run ends at 'awaiting_upi_qr'. Returns the watcher thread (None without a live browser)."""
    driver = getattr(engine, "driver", None)
    if driver is None:
        return None
    stop_watch(engine)
    stop = threading.Event()
    engine.upi_watch_stop = stop
    started = time.time()
    method = method or ("upi" if kind == "upi" else "card")
    with engine.lock:
        engine.state["upi"] = {"state": "waiting", "kind": kind, "method": method, "since": started,
                               "deadline": started + seconds, "amount": amount, "qr": None, "qr_at": None, "expiry": "",
                               "order_id": "",
                               "detail": "Waiting for the QR." if kind == "upi" else
                               NETBANKING_DETAIL if method == "netbanking" else "Waiting for the bank payment."}
    try:
        start_url = driver.current_url or ""
    except Exception:
        start_url = ""
    thread = threading.Thread(target=_watch, args=(engine, driver, stop, started + seconds, start_url), daemon=True)
    thread.start()
    return thread


_UPI_COLLECT_RE = re.compile(r"approve (the )?(payment|request)|open your upi app|request (has been )?sent|collect request|"
                             r"complete (the )?payment (in|on) your|check your upi app|pending in your", re.I)
NO_QR_WARN_SECONDS = 20


def _watch(engine, driver, stop: threading.Event, deadline: float, start_url: str = "") -> None:
    last_png = None
    watch_started = time.time()
    no_qr_warned = False
    nudges = 0  # self-healing steps taken while waiting at the bank (see 12:26 note)
    auto_seen, auto_submitted = "", ""  # auto-submit of a box filled by a person (see 11:53 note below)
    fail_hits, fail_said = 0, ""  # a failure line must be seen twice, and never while the OTP box is up (17:30 note)
    # 16 Dec 2026 17:44 (Flipkart profile 6): the store's order exists as soon as 'Show QR code' / 'Place your order and
    # pay' was clicked; a read that waits for the QR picture lost the race with Stop. Read it first thing.
    # 16 Dec 2026 18:50 (Flow 3, Flipkart card): the store creates the order at 'Pay' for cards / net banking too, so
    # the read is not limited to UPI (ORDER_AT_QR_STORES decides which stores do this).
    # 17 Dec 2026 11:33 (owner, live measurement): that read opens a second tab, which brings the store window to the
    # front on the Mac and steals the keyboard from the person typing the bank OTP. On a BANK wait no tab is opened
    # until the watch has ended (paid / failed / expired / stopped: _finish reads My Orders then, via
    # _known_or_read_order). The UPI wait keeps the early read (the person scans the QR from a phone).
    if (engine.state.get("upi") or {}).get("kind", "upi") != "bank":
        _note_order_at_qr(engine, driver)
    if order_at_press_store(engine) and not (engine.state.get("upi") or {}).get("order_id"):
        # 27 Dec 2026 (review R4-F4): vivo's cashier address carries its order number; note it before Paytm / the bank
        # moves the window away (only the address handed over is read)
        found = order_number_in_url(start_url)
        if found:
            _set(engine, order_id=found)
    typer: Optional[threading.Thread] = None  # a bank-OTP typing worker that outlived its deadline (17 Dec 2026)
    # 17 Dec 2026 14:08:49 (Croma recon): a store may name its own 'payment did not go through' signal
    # (bank_step_bounced); it counts only once the window has LEFT the store (the bank step began).
    store_host = _store_host(engine)
    left_store = _off_store(start_url, store_host)
    while not stop.is_set() and not engine.cancel_event.is_set():
        if time.time() > deadline:
            what = "the store's QR has expired" if (engine.state.get("upi") or {}).get("kind", "upi") == "upi" \
                else "the bank page has timed out"
            minutes = int((deadline - engine.state['upi']['since']) // 60)
            _finish(engine, "expired", _known_or_read_order(engine, driver),
                    f"Payment not completed within {minutes} min ({what}). Nothing was paid.")
            return
        if (engine.state.get("upi") or {}).get("kind") == "bank" and getattr(engine, "pending_bank_otp", ""):
            # 17 Dec 2026: type the dashboard's OTP FIRST (before the page reads), under the typing lock and a hard
            # deadline, so the state never stays 'sending' longer than OTP_TYPE_SECONDS.
            otp = engine.pending_bank_otp
            engine.pending_bank_otp = ""
            problem, typer = type_bank_otp_guarded(engine, driver, otp, seconds=OTP_TYPE_SECONDS)
            if typer is not None:  # the deadline passed: the worker is still inside a Selenium command
                _set(engine, otp_state="error", detail=problem)
                engine.log(f"Bank OTP not sent: {problem}.", "WARNING")
            elif problem:
                _set(engine, otp_state="error", detail=f"OTP not sent: {problem}. Type it again or in the store window.")
                engine.log(f"Bank OTP not sent: {problem}.", "WARNING")
            else:
                _set(engine, otp_needed=False, otp_state="sent", detail="OTP sent to the bank; waiting for the result...")
                engine.log("Typed the bank OTP from the dashboard and submitted it.", "SUCCESS")
                # 17 Dec 2026 14:08 (Croma recon): the code stayed in the bank's box and the 'box is filled' auto-submit
                # pressed Submit a second time 7 s later, burning one of the bank's limited attempts. A code this relay
                # just submitted is never auto-submitted again.
                auto_seen = auto_submitted = "".join(ch for ch in otp if ch.isdigit())
            stop.wait(POLL_SECONDS)
            continue
        if typer is not None and typer.is_alive():
            # the late typing worker still owns the session (a hung command raises within the command timeout):
            # no page reads from here until it is done; the deadline above still ends the watch.
            stop.wait(POLL_SECONDS)
            continue
        typer = None
        try:
            handles = driver.window_handles
            # 17 Dec 2026 11:30 (owner, by eye): re-selecting the tab on EVERY poll brought the store window to the
            # front on the Mac every few seconds and stole the keyboard from the person typing the OTP (one digit
            # landed per attempt). Switch only when our tab is gone or a NEW tab has appeared (gateways sometimes
            # continue in one), never just because a second tab exists.
            if "_seen_handles" not in locals():
                _seen_handles = set(handles)
            fresh = [h for h in handles if h not in _seen_handles]
            try:
                current_ok = driver.current_window_handle in handles
            except Exception:  # noqa: BLE001
                current_ok = False
            if current_ok and (engine.state.get("upi") or {}).get("otp_needed"):
                fresh = []  # the bank asks for the OTP: nothing may activate a window while the person types it
            if not current_ok or fresh:
                driver.switch_to.window((fresh or handles)[-1])
                _seen_handles.update(handles)
            png = capture_qr(driver) if (engine.state.get("upi") or {}).get("kind", "upi") == "upi" else None
            text = page_text(driver)
            url = driver.current_url or ""
        except Exception:
            stop.wait(POLL_SECONDS)
            continue
        if (engine.state.get("upi") or {}).get("kind") == "bank":
            if _off_store(url, store_host):
                left_store = True
            elif left_store:
                back = _store_bounce(engine, url, text)
                if back:
                    _finish(engine, "failed", _known_or_read_order(engine, driver), f"Payment not completed: {back}. Nothing was paid.")
                    return
        # 24 Dec 2026 (OPPO): a store that takes only a UPI ID sends the request to that UPI app (state 'collect'): no QR
        # is expected there, so no 'No UPI QR' warning either
        if (not no_qr_warned and last_png is None and not png and (engine.state.get("upi") or {}).get("kind", "upi") == "upi"
                and not (engine.state.get("upi") or {}).get("collect")
                and time.time() - watch_started > NO_QR_WARN_SECONDS and not _UPI_COLLECT_RE.search(text or "")):
            # 17 Dec 2026 (whole-flow review): Flipkart/Amazon never checked that a QR appeared after Pay, and JioMart /
            # Reliance accepted a missing QR; the dashboard just said 'scan the QR'. Say what is really on screen.
            no_qr_warned = True
            engine.log(f"No UPI QR on the store's page {NO_QR_WARN_SECONDS} s after the hand-off (page: {url[:90]}). "
                       "Check the live view: the store may want another step.", "WARNING")
            _set(engine, detail=f"No QR on the store's page yet ({url[:60]}). Look at the live view; nothing is paid until "
                                "you pay in your UPI app.")
        if png and png != last_png:
            first_qr = last_png is None
            last_png = png
            _set(engine, qr="data:image/png;base64," + base64.b64encode(png).decode(), qr_at=time.time(),
                 expiry=expiry_text(text), detail="Scan the QR with any UPI app and pay.")
            if first_qr and not (engine.state.get("upi") or {}).get("order_id"):
                # 17:38 (Flipkart profile 5): reading My Orders at the end failed because Stop had already closed the
                # Chrome. Second chance here if the read at watch start found nothing yet.
                _note_order_at_qr(engine, driver)
        if (engine.state.get("upi") or {}).get("kind") == "bank":
            if getattr(engine, "pending_bank_otp", ""):
                continue  # arrived during the reads above: typed at the top of the next loop (no wait)
            try:
                needs = find_otp_box(driver) is not None
                driver.switch_to.default_content()
            except Exception:  # noqa: BLE001
                needs = False
            # 17 Dec 2026 12:26 (live): the run waited 'at the bank' while Flipkart's 'Secure your card' prompt (or a
            # gateway's own Pay page) sat unpressed. While no OTP box is on screen, take one generic step at a time.
            if not needs and (engine.state.get("upi") or {}).get("kind") == "bank" and nudges < 4:
                try:
                    from payment_systems.base_payment import nudge_bank_wait
                    did = nudge_bank_wait(driver, engine, store_host, repress=str(getattr(engine, 'brand', '')).lower() != 'croma')
                except Exception:  # noqa: BLE001
                    did = ""
                if did:
                    nudges += 1
                    engine.log(f"While waiting for the bank: {did}.", "ACTION")
                    stop.wait(POLL_SECONDS)
                    continue
            # 17 Dec 2026 13:04 (owner): the person must SEE that the box was found, where the code went and how long
            # is left. Copy the bank's own line (masked phone / e-mail) and its countdown into the dashboard state.
            # 17 Dec 2026 13:23 (self-test, IndusInd): after a wrong code the bank said 'Invalid otp attempt .. attempts
            # left: 2' for a few seconds and the dashboard just went back to 'type the OTP'. Say the bank's words.
            flat = " ".join(str(text or "").split())
            bad = _BANK_OTP_REJECTED_RE.search(flat)
            if not bad and needs and (engine.state.get("upi") or {}).get("otp_state") == "sent":
                bad = _BANK_OTP_ERROR_RE.search(flat)
            if bad and (engine.state.get("upi") or {}).get("otp_state") in ("sent", "sending", None):
                said = bad.group(0).strip()[:120]
                if (engine.state.get("upi") or {}).get("otp_rejected") != said:
                    _set(engine, otp_state="error", otp_rejected=said,
                         detail=f"The bank says: '{said}'. Type the correct OTP (or press Resend OTP on the bank page).")
                    engine.log(f"The bank refused the OTP: '{said}'.", "WARNING")
                    # 17 Dec 2026 16:42 live (JioMart): resetting this made the app press 'Verify OTP' again with the SAME
                    # refused digits still in the box (one more bank attempt burnt). Only a different code is submitted.
                    try:
                        auto_submitted = _otp_box_digits(driver) or auto_submitted
                    except Exception:  # noqa: BLE001
                        pass
            if needs:
                hint = _bank_otp_hint(text)
                if hint != (engine.state.get("upi") or {}).get("otp_hint"):
                    _set(engine, otp_hint=hint)
            if needs != bool((engine.state.get("upi") or {}).get("otp_needed")):
                # 17 Dec 2026 21:56 live (client's Flipkart order, M2P bank): 6 s after the OTP was submitted the box
                # flickered away and back while the bank redirected, and the app said 'type the OTP' again (the order
                # was confirmed 7 s later). Once a code is with the bank, the box coming back is not a new request;
                # a refusal is still reported by the bank-answer check above (otp_state becomes 'error').
                sent = (engine.state.get("upi") or {}).get("otp_state") == "sent"
                netbanking = (engine.state.get("upi") or {}).get("method") == "netbanking"
                _set(engine, otp_needed=needs, detail=(
                    NETBANKING_DETAIL if netbanking else
                    "OTP sent; waiting for the bank's answer..." if needs and sent else
                    "The bank asks for an OTP: type it in this window." if needs else "Waiting for the bank payment."))
                if needs and not sent and not netbanking:
                    engine.log("The bank's OTP page is open: type the OTP in the app (Enter bank OTP).", "HANDOFF")
            # 17 Dec 2026 11:53 (owner): "after entering the OTP it must automate". Whoever fills the bank's box (the
            # dashboard bar, the live view, or a person at the keyboard), once it holds a full code that has stopped
            # changing for one poll the app presses Confirm & Pay / Submit itself. Never types anything here.
            # 24 Dec 2026: never on net banking - a bank LOGIN page's Customer ID box can hold 4-8 digits too, and the
            # person (not the app) decides when to press the bank's Login / Submit.
            if needs and (engine.state.get("upi") or {}).get("method") != "netbanking":
                filled = _otp_box_digits(driver)
                if filled and 4 <= len(filled) <= 8 and filled == auto_seen and filled != auto_submitted:
                    if _press_otp_submit(driver):
                        auto_submitted = filled
                        _set(engine, otp_state="sent", detail="OTP entered; pressed the bank's Confirm / Submit; waiting for the result...")
                        engine.log(f"The bank's OTP box holds {len(filled)} digits: pressed its Confirm / Submit button.", "ACTION")
                auto_seen = filled
        state, info = classify(url, text, bool(png), start_url)
        if state == "unpaid_order":
            # 19 Dec 2026 (Samsung): the QR expired unscanned and the store shows the order as awaiting its payment
            order_id = _known_or_read_order(engine, driver) or awaiting_order(url, text)[0]
            _finish(engine, "expired", order_id, f"Payment not completed: {engine.brand} says '{info}'.")
            return
        if state == "paid":
            info = info or _paid_order_id(engine, driver)
            _fill_row_address_from_page(engine, driver)
            _finish(engine, "paid", info, f"Payment received. Order placed{' · Order ID ' + info if info else ''}.")
            _track_soon(info)
            return
        if state == "failed":
            # 17 Dec 2026 17:30 live (owner's real JioMart order, Visa 4242): a passing 'session has timed out' line was
            # read while JioOnePay's OTP screen was live ('Resend OTP in 0:18'); the run ended and the dashboard's OTP bar
            # closed in front of the person. A failure line never ends the payment while the bank's OTP box is on screen,
            # and it must still be there on a second look.
            otp_up = bool((engine.state.get("upi") or {}).get("otp_needed"))
            fail_hits = fail_hits + 1 if info == fail_said else 1
            fail_said = info
            if otp_up and fail_hits == 1:
                engine.log(f"The page showed '{info}' while the bank's OTP box is on screen: checking again before deciding.", "INFO")
            if fail_hits >= (4 if otp_up else 2):
                _finish(engine, "failed", _known_or_read_order(engine, driver),
                        f"Payment not completed: the store says '{info}'. Nothing was paid.")
                return
        else:
            fail_hits, fail_said = 0, ""
        stop.wait(POLL_SECONDS)
    if not stop.is_set():  # Stop pressed in our window while waiting
        _finish(engine, "stopped", _known_or_read_order(engine, driver),
                "Stopped watching the payment (Stop pressed). Check the store's My Orders.")


ORDER_AT_QR_STORES = ("Flipkart", "Amazon")
STORE_HOSTS = {"Flipkart": ("flipkart.com",), "Amazon": ("amazon.in",)}


def _local_host(host: str) -> bool:
    """A test replica (never a store): nothing may be contacted from there."""
    return (not host or host in ("localhost", "127.0.0.1", "::1", "[::1]") or host.endswith((".localhost", ".test", ".local"))
            or host.startswith(("127.", "10.", "192.168.")))


def _note_order_at_qr(engine, driver) -> str:
    """Store the order the store created at the QR step on the run state and the Orders row (still 'Awaiting')."""
    order_id = _order_before_payment(engine, driver)
    if not order_id:
        return ""
    _set(engine, order_id=order_id)
    engine.log(f"{engine.brand} created order {order_id} for this payment (unpaid until the QR is paid).", "INFO")
    try:
        from order_log import update_order
        ctx = engine.run_context or {}
        if ctx.get("recorded_at"):
            update_order(ctx["recorded_at"], engine.brand, {"order_id": order_id})
    except Exception as exc:  # noqa: BLE001
        engine.log(f"Could not write the order ID {order_id} to the Orders row: {exc}", "WARNING")
    return order_id


_NOTIFY_DECLINE_JS = r"""
const vis = e => { const r = e.getBoundingClientRect(); return r.width > 8 && r.height > 8; };
const t = (document.body && document.body.innerText) || '';
if (!/desktop updates|notifications?|allow|stay updated/i.test(t)) return false;
const b = [...document.querySelectorAll('button, a, [role=button], span')].filter(vis)
  .find(e => /^(deny|not now|no thanks|maybe later|block|later|close|×|✕)$/i.test((e.innerText || e.getAttribute('aria-label') || '').trim()));
if (!b) return false; b.click(); return true;
"""


def _paid_order_id(engine, driver) -> str:
    """17 Dec 2026 13:35 (first fully paid card order, Flipkart OD339434997336328100): the store's 'order placed' page
    showed no order number and a Flipkart 'Get quick desktop updates ... Deny / Allow' modal covered it, so the row
    was Confirmed without an ID. After a payment: decline such a modal (never 'Allow'), read the ID from the page,
    else from My Orders in a second tab (the bank step is over, nothing waits for a person now)."""
    try:
        driver.switch_to.default_content()
        if driver.execute_script(_NOTIFY_DECLINE_JS):
            engine.log("Declined the store's 'desktop updates / notifications' prompt.", "ACTION")
            time.sleep(1.0)
        for _ in range(3):
            found = extract_order_id(page_text(driver))
            if found:
                return found
            # 17 Dec 2026 (owner: post-payment on every store): JioMart / Reliance return to
            # '/order-status?success=true&order_id=…' and the page text may carry no ID
            url = driver.current_url or ""
            in_url = url_order_id(url) if paid_page(url) else ""  # (H9 F1: never from a bank URL's query)
            if in_url:
                return in_url
            time.sleep(1.5)
    except Exception:  # noqa: BLE001
        pass
    try:
        found = _order_before_payment(engine, driver) or _latest_from_my_orders(engine, driver)
        if found:
            engine.log(f"Read the new order ID {found} from {engine.brand} My Orders.", "SUCCESS")
        return found
    except Exception:  # noqa: BLE001
        return ""


def _latest_from_my_orders(engine, driver) -> str:
    """17 Dec 2026 (owner: the same post-payment steps on JioMart / Croma / Reliance as on Flipkart / Amazon): after a
    PAID order whose page showed no ID, read the store's My Orders (order_tracking's reader for that store) in a second
    tab and take the newest order whose card names the product and that no other Orders row carries. '' otherwise."""
    if engine.brand in ORDER_AT_QR_STORES or driver is None:
        return ""  # Flipkart / Amazon: _order_before_payment already read their My Orders
    try:
        host = (urlparse(driver.current_url or "").hostname or "").lower()
    except Exception:  # noqa: BLE001
        host = ""
    if _local_host(host):
        return ""
    import order_tracking
    url = order_tracking.MY_ORDERS.get(engine.brand)
    if not url:
        return ""
    product = str((engine.run_context or {}).get("product_name") or engine.state.get("product_name") or "")
    words = [w for w in re.findall(r"[a-z0-9]{4,}", product.lower()) if w not in ("with", "pack", "black", "white")][:5]
    original = driver.current_window_handle
    driver.switch_to.new_window("tab")
    try:
        driver.get(url)
        cards = order_tracking.read_cards(engine.brand, driver)
    finally:
        try:
            driver.close()
        finally:
            driver.switch_to.window(original)
    try:
        from order_log import read_orders
        mine = str((engine.run_context or {}).get("recorded_at") or "")
        known = {str(r.get("order_id") or "") for r in read_orders()
                 if r.get("order_id") and str(r.get("recorded_at") or "") != mine}
    except Exception:  # noqa: BLE001
        known = set()
    need = min(2, len(words))
    for order_id, text in cards.items():  # page order: newest first
        if order_id in known:
            continue
        if sum(w in (text or "").lower() for w in words) >= need:
            return order_id
        break  # only the newest order can be this run's; an older one is never taken
    return ""


def _fill_row_address_from_page(engine, driver) -> None:
    """After a payment the store's 'order placed' page shows the delivery address (Flipkart 13:35): if the run had none,
    keep it for the Orders row."""
    try:
        from order_log import note_store_address
        if not note_store_address(engine, driver):  # a chosen address is already on the row; nothing new read
            return
        addr = (getattr(engine, "run_context", None) or {}).get("delivery_address")
        ctx = engine.run_context or {}
        if addr and ctx.get("recorded_at"):
            from order_log import update_order
            update_order(ctx["recorded_at"], engine.brand, {"delivery_address": addr if isinstance(addr, str) else str(addr)})
    except Exception:  # noqa: BLE001
        pass


def _track_soon(order_id: str) -> None:
    """A paid order gets the store's own status 3 and 30 minutes later (same as after a COD order)."""
    if not order_id:
        return
    try:
        import order_tracking
        order_tracking.check_later([order_id])
    except Exception:  # noqa: BLE001
        pass


def _store_host(engine) -> str:
    """Host words of the run's store, '|'-separated (JioMart / Reliance also own their JioOnePay pages)."""
    brand = str(getattr(engine, "brand", "") or "").lower()
    # 19 Dec 2026: the brand stores pay from their own hosts (shop.samsung.com / secure*.store.apple.com)
    # 24 Dec 2026 (post-payment review): Mi's engine is 'Xiaomi' but its pages are on www.mi.com, so 'xiaomi' never
    # matched and Mi's own page counted as 'another site' (its payment-failed check could never fire)
    return {"reliance digital": "reliancedigital|jio", "jiomart": "jiomart|jio", "samsung": "samsung",
            "apple": "apple", "xiaomi": "mi.com|xiaomi"}.get(brand, brand.split()[0] if brand else "")


def _off_store(url: str, store_host: str) -> bool:
    """The window is on another site (gateway / bank), not the store's own."""
    host = (urlparse(url or "").hostname or "").lower()
    if not host or not store_host:
        return False
    return not any(part and part in host for part in store_host.split("|"))


def _store_bounce(engine, url: str, text: str) -> str:
    """The store's own 'payment did not go through' signal after the bank step ('' = none / store has no hook)."""
    try:
        from payment_systems import get_payment_system
        hook = getattr(get_payment_system(engine.brand), "bank_step_bounced", None)
        return str(hook(url, text) or "") if callable(hook) else ""
    except Exception:  # noqa: BLE001
        return ""


# 27 Dec 2026 (edge-case review R4-F4 / F1): vivo / OPPO / Mi create the order when their final button is pressed, and
# this watch starts only after that press (brand_payment hands over at awaiting_upi_qr / awaiting_bank). A watch there
# that ends unpaid therefore leaves an order on the store, even when its number was never read. Same set as
# unified_automation.UNPAID_ORDER_STORES (not imported: this module stays light).
UNPAID_ON_STORE = "Unpaid on store"   # = unified_automation.UNPAID_ON_STORE (the Orders row status)
ORDER_AT_PRESS_STORES = {"vivo": "vivo", "oppo": "oppo", "xiaomi": "xiaomi", "mi": "xiaomi"}
# the store's order number in its payment page's address (vivo's cashier: .../cashier...?orderNo=V2612...; the same
# parameters brand_payment reads when the payment page opens)
_ORDER_PARAM_RE = re.compile(r"[?&#](?:orderNo|orderId|order_no|order_id|orderSn)=([A-Za-z0-9-]{6,40})")


def order_at_press_store(engine) -> str:
    """'vivo' | 'oppo' | 'xiaomi' when the watched store created its order at its final press, else ''."""
    return ORDER_AT_PRESS_STORES.get(str(getattr(engine, "brand", "") or "").lower().replace(" ", ""), "")


def order_number_in_url(url: Any) -> str:
    """The store's order number carried by a payment page address ('' = none)."""
    m = _ORDER_PARAM_RE.search(str(url or ""))
    return m.group(1) if m else ""


def _brand_order_from_page(engine, driver) -> str:
    """vivo / OPPO / Mi: the order number in the window's current address (vivo's cashier page carries orderNo when
    seen on the replica; the live address is NOT SEEN). Reads the address only: no tab, no click, no store contact."""
    if not order_at_press_store(engine) or driver is None:
        return ""
    try:
        return order_number_in_url(driver.current_url)
    except Exception:  # noqa: BLE001 - the Chrome may already be gone
        return ""


def _known_or_read_order(engine, driver) -> str:
    """The order ID noted at watch start, or one read now (end of the watch; the Chrome may already be gone)."""
    return (str((engine.state.get("upi") or {}).get("order_id") or "") or _order_before_payment(engine, driver)
            or _brand_order_from_page(engine, driver))


def _order_before_payment(engine, driver) -> str:
    """16 Dec 2026 (by eye): Flipkart and Amazon create the order when the QR is shown. If the payment is not made the
    order stays on the store (Amazon: 'Payment Failed / Revise Payment'; Flipkart: the seller cancelled it) while the
    app's row had no order ID. Read the newest matching order from My Orders in a second tab; '' when none/other store."""
    if engine.brand not in ORDER_AT_QR_STORES or driver is None:
        return ""
    try:  # only when the window really is on the store (a local replica / test page is never on it): no store contact
        host = (urlparse(driver.current_url or "").hostname or "").lower()
    except Exception:  # noqa: BLE001
        host = ""
    if _local_host(host):  # 19:12 (Flow 4): on net banking the window is already at the bank's site; only replicas are skipped
        return ""
    product = (engine.run_context or {}).get("product_name") or engine.state.get("product_name") or ""
    try:
        from payment_systems import get_payment_system
        system = get_payment_system(engine.brand)
        original = driver.current_window_handle
        driver.switch_to.new_window("tab")
        try:
            order_id = system._latest_order_id(driver, product) or ""
        finally:
            try:
                driver.close()
            finally:
                driver.switch_to.window(original)
        if not ORDER_ID_RE.fullmatch(order_id):
            return ""
        # 17 Dec 2026 04:50 (bug #66): the newest order on My Orders was the EARLIER unpaid UPI order and got attached
        # to a new net-banking run. An id that another Orders row already carries is never this run's order.
        try:
            from order_log import read_orders
            mine = str((engine.run_context or {}).get("recorded_at") or "")
            known = {str(r.get("order_id") or "") for r in read_orders()
                     if r.get("order_id") and str(r.get("recorded_at") or "") != mine}
        except Exception:  # noqa: BLE001
            known = set()
        if order_id in known:
            engine.log(f"{engine.brand} My Orders' newest order {order_id} already belongs to another row: not this run's order.", "INFO")
            return ""
        return order_id
    except Exception as exc:  # noqa: BLE001
        engine.log(f"Could not read My Orders for the unpaid order: {str(exc)[:80]}", "WARNING")
        return ""


def _finish(engine, state: str, order_id: str, detail: str) -> None:
    order_id = order_id or str((engine.state.get("upi") or {}).get("order_id") or "")
    kind = "UPI" if (engine.state.get("upi") or {}).get("kind", "upi") == "upi" else "Bank"
    title = {"paid": f"Order confirmed ({kind} paid)", "failed": f"{kind} payment not completed",
             "expired": f"{kind} payment not completed", "stopped": f"Awaiting {kind} payment"}[state]
    unpaid_order = bool(order_id) and state != "paid"
    # 27 Dec 2026 (review R4-F4 / F1): on vivo / OPPO / Mi the order exists once the final button was pressed (this watch
    # only runs after it), number read or not: never "No order was placed". The unpaid sentence goes into upi.detail too
    # (bulk reads it: bulk_fill.UNPAID_LEFT / bulk_runner.BRAND_FINAL never retry that profile) and the run context gets
    # unpaid_store_order, so the Orders row says 'Unpaid on store'.
    press_store = order_at_press_store(engine) if state != "paid" else ""
    store = str(engine.brand or "the store")
    if press_store:
        if order_id:
            title = f"{kind} not paid - order {order_id} is open on {store}"
            detail = (f"{detail} {store} created order {order_id} when its final button was pressed and it is unpaid: an "
                      f"unpaid order may exist on {store}; check {store}'s My Orders (pay it there or let it close).")
        else:
            title = f"{kind} not paid - an unpaid order may exist on {store}"
            detail = (f"{detail} An unpaid order may exist on {store}; check {store}'s My Orders (its order number was "
                      "not read; pay it there or let it close).")
        ctx = engine.run_context if isinstance(getattr(engine, "run_context", None), dict) else None
        if ctx is not None and not ctx.get("rehearsal"):
            old = ctx.get("unpaid_store_order") if isinstance(ctx.get("unpaid_store_order"), dict) else {}
            ctx["unpaid_store_order"] = {"order_id": str(order_id or old.get("order_id") or ""), "store": press_store}
        _set(engine, state=state, order_id=order_id, detail=detail, qr=None, ended=time.time())
        engine.log(detail, "WARNING")
    else:
        _set(engine, state=state, order_id=order_id, detail=detail, qr=None, ended=time.time())
        engine.log(detail, "SUCCESS" if state == "paid" else "WARNING")
        if unpaid_order:
            title = f"{kind} not paid - order {order_id} is open on {engine.brand}"
            detail = (f"{detail} {engine.brand} created order {order_id} before the payment; it is unpaid. "
                      "Pay it from the store's My Orders (Revise Payment) or cancel it there / from the Orders page.")
        elif state != "paid":
            detail = f"{detail} No order was placed."
    status = {"paid": "completed", "stopped": "awaiting_upi_qr"}.get(state, "error")
    with engine.lock:
        if state != "stopped":
            engine.state["status"] = status
            engine.state["upi_qr_active"] = False
        engine.state["notification"] = {"brand": engine.brand, "status": title, "reason": detail,
                                        "time": time.strftime("%H:%M:%S")}
        if press_store and isinstance((engine.run_context or {}).get("unpaid_store_order"), dict):
            engine.state["notification"]["unpaid_store_order"] = dict(engine.run_context["unpaid_store_order"])
    try:
        from order_log import update_order
        ctx = engine.run_context or {}
        if ctx.get("recorded_at"):
            changes: Dict[str, Any] = {"status": "Confirmed" if state == "paid" else "Not placed", "status_title": title,
                                       "details": detail}
            if order_id:
                changes["order_id"] = order_id
            if unpaid_order:
                changes["status"] = "Payment pending"
            if press_store:
                changes["status"] = UNPAID_ON_STORE
            if state != "stopped":
                update_order(ctx["recorded_at"], engine.brand, changes)
            elif unpaid_order or press_store:  # Stop pressed: the row keeps 'Awaiting' but must carry the store's order
                update_order(ctx["recorded_at"], engine.brand,
                             {"details": detail, **({"order_id": order_id} if order_id else {})})
    except Exception as exc:  # the run state above is still correct; the Orders page can be fixed by hand
        engine.log(f"Could not update the order log after the UPI result: {exc}", "WARNING")
