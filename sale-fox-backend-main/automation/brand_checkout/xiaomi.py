"""Xiaomi / Mi India store (https://www.mi.com/in/) - brand checkout adapter (key 'xiaomi', alias 'mi').

Built 18-19 Dec 2026 from a GUEST walk-through in a throwaway profile (evidence: analysis/brand_explore_2026-12-19/xiaomi/,
notes: docs/brand_stores/xiaomi.md, snapshots: tests_data/brand/xiaomi/). What was SEEN as a guest:
- product page /in/product/<slug>/: sticky header "From ₹28,999 [Buy Now]" (a#nav-buy_now.xm-navbar-btn) -> /buy/.
- buy page /in/product/<slug>/buy/: variants are button[role=radio] (aria-label "Dark Night", "8 GB + 128 GB",
  aria-checked) inside ul[role=radiogroup], each group headed by h2.sku-select__title ("Colour", "Storage"; the order of
  the groups differs per product). A sold-out combination carries class sku-select__button--sold-out (relative to the
  other chosen option). Choosing a variant adds ?gid=<id> to the URL and updates the summary line
  p.order-list-section__title ("REDMI Note 17 5G Dark Night 8 GB + 128 GB") and the price.
  The action button (button.button-action__submit, twice: sticky header + panel) reads "Add to cart" when in stock and
  "Notify Me" when sold out, with "Looking to purchase this product? Click 'NOTIFY ME'". A banner for guests says
  "To facilitate your purchase, please Login sooner the better!". No pincode checker on product / buy / cart pages.
- Add to cart works for a guest: the store goes straight to https://www.mi.com/in/cart with the item in it.
- cart: article.cart-item rows (a.cart-item__product-link = "REDMI Note 17 5G Dark Night 8 GB + 128 GB"). A phone row
  shows only "Max 1" (p.quantity-section__notice, no stepper); an accessory row has a stepper (buttons aria-label
  "Decrease Quantity" / "Increase Quantity", input aria-label "Quantity 2"); + went aria-disabled at 2 for a power bank
  with no message. Row Delete (button aria-label "Delete") asks "Are you sure to remove this product from shopping
  cart?" [Cancel] [Confirm]. Guest empty cart: "Your shopping cart is empty. Login to view your shopping cart and have
  better experience." Coupon: "Sign in to check your coupon". Footer button "Checkout" (button.cart-footer__submit).
- Checkout as a guest -> https://www.mi.com/in/checkout -> redirect to https://account.xiaomi.com/fe/service/login/password
  "Xiaomi Account - Sign in" (Email/Phone/Xiaomi Account + Password, "Sign in with Google", "Sign in using phone number").
  No guest checkout. That page shows a cookie bar with only "Accept cookies" (left alone).
- Note: mi.com pages never finish "loading" (trackers), so a plain driver.get / element.click that waits for the load can
  hang (seen: driver.get hung >120 s; a Checkout click hung the tab once). This adapter navigates with a short page-load
  timeout + window.stop() and presses navigating buttons with a deferred JS click.
- Sign-in detection (guest, seen 19 Dec): header button.account__btn aria-label "My Account, 0 unread messages"; on hover its
  popover (#account-popover) lists "Sign In" / "Sign Up" -> //store.mi.com/in/site/login?redirectUrl=<page> ->
  account.xiaomi.com sign-in. /in/user/ shows "Sign in / Sign up" over tiles (My Account, Reviews, Coupons, Address
  Manager, Gift Card, Messages, Notifications, F-code, Notification Preferences; no orders tile for a guest).
  /in/user/order/ (and store.mi.com/in/user/order) redirect a guest to the sign-in page.
SIGNED IN (seen live 23 Dec 2026 on profiles 1-3 after the owner signed them in; analysis/signin_setup_1223/xiaomi/):
- /in/user/ greets "Good Evening, <Mi ID>" + "Email: user****@rediffmail.com" instead of "Sign in / Sign up"; the buy
  page has no "please Login" banner; the cart's coupon line reads "Coupon View more" (not "Sign in to check your coupon");
  the empty cart says only "Your shopping cart is empty." Cart lines carry a ticked [role=checkbox] (all ticked).
- cart Checkout -> https://www.mi.com/in/checkout, title "Checkout - Xiaomi India", bar "1 Shopping cart 2 Checkout
  3 Review". ONE page with: "Delivery address" (saved cards .user-address__card--checkout; the chosen one has
  user-address__card--selected and its name div [role=radio] aria-checked="true"; "Add new address"),
  "Billing address / GSTIN" (box "Use GSTIN for this order (optional)" -> "GSTIN Code*" + a "Create your billing
  address" form), "Delivery method" ("Standard Delivery Estimated delivery 28 Dec 2026 Free"), "Payment method":
  two radios - "Online payment" (input value hybridpay; "Select for following options: Credit or Debit card, UPI, Net
  Banking, EMI / BNPL, Wallet" - those are chosen on Mi's payment page AFTER the final button) and "Cash On Delivery"
  ("Pay with cash when your order is delivered.", input value cod). Order summary: Total / Subtotal / "Mi points
  - ₹100" (100 Mi Points = ₹100, box ticked by Mi) / Shipping fee Free; then the ONE final button "Pay now"
  (button.checkout-footer__submit--pc; the same words with COD chosen) and "By placing an order, you have read and
  agreed to Mi.com's Terms of Use and Privacy Policy." (no terms box). "Pay now" was NEVER pressed; what follows it
  (Mi's payment page / "3 Review") is NOT seen.

Never presses Notify Me / Pay now / Place order / Sign in / Subscribe / Save card; types nothing on checkout.
"""
from __future__ import annotations

import re
import time
from typing import Any, Dict, List, Optional
from urllib.parse import urlsplit

from . import saved_address
from .base import (BrandAdapter, StepResult, register, OK, FINAL_STEP, NEEDS_ACCOUNT, STORE_REFUSED, UNSUPPORTED,
                   PAGE_CHANGED, FAILED)

HOME = "https://www.mi.com/in/"
CART_URL = "https://www.mi.com/in/cart/"

# labels this adapter must never press
_FORBIDDEN = re.compile(r"notify me|\bpay\b|pay now|place order|subscribe|save card|sign[ -]?in|log[ -]?in|sign up|"
                        r"google|register", re.I)

# the store's words (seen live 18 Dec 2026)
_NOTIFY = "Notify Me"
# 19 Dec 2026 00:50 (dashboard run, background mode): right after Buy Now the buy page draws its action buttons with this
# placeholder label for a moment (seen 0-1.2 s, longer in the app) before they turn into "Add to cart" / "Notify Me"
_PLACEHOLDER = "Please select a product"
_NOTIFY_LINE = "Looking to purchase this product? Click 'NOTIFY ME'"
_LOGIN_BANNER_RX = re.compile(r"To facilitate your purchase, please\s*Login\s*sooner the better!?", re.I)
_EMPTY_CART_RX = re.compile(r"Your shopping cart is empty\.?(?:\s*Login to view your shopping cart and have better "
                            r"experience\.?)?", re.I)
_COUPON_SIGNIN = "Sign in to check your coupon"
_REMOVE_Q_RX = re.compile(r"remove this product from shopping cart", re.I)
_BOT_RX = re.compile(r"captcha|verify you are (a )?human|unusual traffic|access denied|are you a robot", re.I)
# 24 Dec 2026 live (owner-approved test, signed-in profile): mi.com answered the cart (and, another time, 'Pay now') with
# its firewall page instead of the store: "您的请求可能对网站造成安全威胁，请求已被阻断，如有疑问，请小米办公联系“MiWAF用户支持话题群”
# reqID: 927edc...". In English: "your request may pose a security threat to the website; the request has been blocked".
# It was reported as PAGE_CHANGED ("Cart page shows neither items nor the empty-cart message") and retried. It is Mi's
# own refusal: STORE_REFUSED with Mi's words and the reqID, final for the attempt, and NEVER worked around.
_MIWAF_RX = re.compile(r"MiWAF|您的请求可能对网站造成安全威胁|请求已被阻断")
_MIWAF_WORDS_RX = re.compile(r"您的请求[^\n]{0,200}?(?:reqID\s*[:：]\s*[A-Za-z0-9._-]+|$)|[^\n]*MiWAF[^\n]*", re.I | re.M)
_REQID_RX = re.compile(r"reqID\s*[:：]\s*([A-Za-z0-9._-]{6,80})", re.I)
MIWAF_DETAIL = "Mi's firewall blocked the request (MiWAF)"


def miwaf_block(text: str) -> Optional[Dict[str, str]]:
    """Mi's firewall page in `text` (a page's innerText / title): {'words', 'req_id', 'detail'}; None when it is not."""
    text = str(text or "")
    if not _MIWAF_RX.search(text):
        return None
    m = _MIWAF_WORDS_RX.search(text)
    words = " ".join((m.group(0) if m else _MIWAF_RX.search(text).group(0)).split())[:300]
    rid = _REQID_RX.search(text)
    req_id = rid.group(1) if rid else ""
    detail = (f"{MIWAF_DETAIL}: mi.com answered with its security page ('your request may pose a security threat to "
              f"the website; the request has been blocked'){', reqID ' + req_id if req_id else ''}. The app stopped "
              "and does not try to get around it; it is not retried")
    return {"words": words, "req_id": req_id, "detail": detail}

_READ_VARIANTS_JS = r"""
const out = [];
for (const g of document.querySelectorAll('ul[role=radiogroup]')) {
  let h = g.previousElementSibling;
  while (h && !/^H\d$/.test(h.tagName) && !h.classList.contains('sku-select__title')) h = h.previousElementSibling;
  const group = ((h && h.textContent) || g.getAttribute('aria-label') || '').replace(/\s+/g, ' ').trim();
  for (const r of g.querySelectorAll('[role=radio]')) {
    out.push({group: group,
              label: (r.getAttribute('aria-label') || r.textContent || '').replace(/\s+/g, ' ').trim(),
              checked: r.getAttribute('aria-checked') === 'true',
              sold_out: /sold-out/.test(r.className),
              disabled: r.getAttribute('aria-disabled') === 'true' || !!r.disabled});
  }
}
return out;
"""

_VISIBLE_JS = "const e=arguments[0]; return !!(e && (e.offsetWidth || e.offsetHeight || e.getClientRects().length));"

_ACTION_JS = r"""
const vis = e => !!(e.offsetWidth || e.offsetHeight || e.getClientRects().length);
let bs = [...document.querySelectorAll('button.button-action__submit')].filter(vis);
// fallback: other buttons with the same words, but never the product page's header link 'Buy Now' (a.xm-navbar-btn)
if (!bs.length) bs = [...document.querySelectorAll('button,a[role=button]')].filter(vis)
  .filter(b => !b.classList.contains('xm-navbar-btn'))
  .filter(b => /^(add to cart|buy now|notify me)$/i.test(((b.getAttribute('aria-label') || b.textContent) || '').trim()));
return bs.map(b => ({label: ((b.getAttribute('aria-label') || b.textContent) || '').replace(/\s+/g, ' ').trim(),
                     sold_out: /sold-out/.test(b.className), disabled: b.disabled || b.getAttribute('aria-disabled') === 'true'}));
"""

_CART_ROWS_JS = r"""
return [...document.querySelectorAll('article.cart-item')].map((row, i) => {
  const t = row.querySelector('.cart-item__product-link, .cart-item__product-title');
  const q = row.querySelector('input.quantity-section__value');
  const inc = row.querySelector('button[aria-label="Increase Quantity"]');
  const n = row.querySelector('.quantity-section__notice');
  const box = row.querySelector('[role=checkbox]');
  return {index: i, title: t ? t.textContent.replace(/\s+/g, ' ').trim() : '',
          qty: q ? parseInt(q.value || '0', 10) : null,
          can_increase: !!inc && inc.getAttribute('aria-disabled') !== 'true' && !/--disabled/.test(inc.className),
          notice: n ? n.textContent.replace(/\s+/g, ' ').trim() : '',
          ticked: box ? box.getAttribute('aria-checked') === 'true' : null};
});
"""


# 27 Dec 2026 (review R4-F12): Mi's note under 'Cash On Delivery' saying it cannot be used (NOT SEEN LIVE: only the
# 'Pay with cash when your order is delivered.' note was seen; these words only stop the run before any press)
_COD_REFUSED_RX = re.compile(r"not (available|applicable|supported|eligible|allowed)|unavailable|cannot be used|"
                             r"can't be used|exceed|above|more than|only (for|up ?to|below)", re.I)

# 23 Dec 2026 (signed in, seen live): checkout readers
_GREETING_RX = re.compile(r"Good (?:Morning|Afternoon|Evening|Night),\s*\S+", re.I)

_ADDRESSES_JS = r"""
return [...document.querySelectorAll('section.checkout-address .user-address__card--checkout')].map((c, i) => {
  const t = s => { const e = c.querySelector(s); return e ? e.textContent.replace(/\s+/g, ' ').trim() : ''; };
  const r = c.querySelector('[role=radio]');
  return {index: i, name: t('.user-address__card-title'), tel: t('.user-address__card-tel'),
          text: t('.user-address__card-content--wrapper'),
          selected: c.classList.contains('user-address__card--selected') || (!!r && r.getAttribute('aria-checked') === 'true')};
});
"""

_PAY_OPTIONS_JS = r"""
const sec = document.querySelector('section.checkout-pay'); if (!sec) return [];
return [...sec.querySelectorAll('input.radio__input[name="radio-type"]')].map(inp => {
  // the radio's whole option: .checkout-pay__item (Online payment, with Mi's option list) / .mi-radio__item (COD)
  const box = inp.closest('.checkout-pay__item, .mi-radio__item') || inp.parentElement;
  const t = s => { const e = box && box.querySelector(s); return e ? e.textContent.replace(/\s+/g, ' ').trim() : ''; };
  const r = box && box.querySelector('[role=radio]');
  return {value: inp.value, title: t('.pay-item__title'), tips: t('.pay-item__tips'),
          checked: !!r && r.getAttribute('aria-checked') === 'true',
          disabled: !!r && r.getAttribute('aria-disabled') === 'true',
          options: box ? [...box.querySelectorAll('.juspay-prompt-content__list-item')].map(e => e.textContent.trim()) : []};
});
"""

_PAY_RADIO_JS = r"""
const inp = document.querySelector('section.checkout-pay input.radio__input[value="' + arguments[0] + '"]');
let box = inp && inp.parentElement;
while (box && !box.querySelector('[role=radio]')) box = box.parentElement;
return box ? box.querySelector('[role=radio]') : null;
"""

_FINAL_BUTTON_JS = r"""
const vis = e => !!(e.offsetWidth || e.offsetHeight || e.getClientRects().length);
const bs = [...document.querySelectorAll('button.checkout-footer__submit--pc, button.checkout-footer, button')]
  .filter(b => vis(b) && /^\s*(pay now|place order)\s*$/i.test(b.textContent || '')
               && !b.disabled && b.getAttribute('aria-disabled') !== 'true');
return bs[0] || null;
"""

_SUMMARY_JS = r"""
const t = e => e ? e.textContent.replace(/\s+/g, ' ').trim() : '';
const ps = document.querySelector('section.price-summary');
const out = {total: t(ps && ps.querySelector('.price-summary__total strong')), subtotal: '', points: '', shipping: ''};
for (const li of (ps ? ps.querySelectorAll('.price-summary__item') : [])) {
  const k = t(li.querySelector('span')).toLowerCase(), v = t(li.querySelector('strong'));
  if (k === 'subtotal') out.subtotal = v; else if (/points/.test(k)) out.points = v; else if (/shipping/.test(k)) out.shipping = v;
}
out.lines = [...document.querySelectorAll('.checkout-product-overview--main .product-params__name-text')]
  .map(e => t(e)).filter(x => x && x.length < 200).slice(0, 5);
const terms = document.querySelector('.checkout-terms__item');
out.terms = t(terms);
return out;
"""

_CHECKOUT_ERRORS_JS = r"""
const vis = e => !!(e.offsetWidth || e.offsetHeight || e.getClientRects().length);
const out = [];
for (const e of document.querySelectorAll('.mi-toast, [role=alert], .checkout-module .error, .checkout-module [class*="--error"], .checkout-module [class*="error-msg"]'))
  { const w = (e.innerText || '').replace(/\s+/g, ' ').trim(); if (vis(e) && w && w.length < 300) out.push(w); }
const body = (document.body && document.body.innerText) || '';
for (const rx of [/not (?:deliverable|serviceable)[^.\n]*\.?/i, /cannot be delivered[^.\n]*\.?/i, /out of stock[^.\n]*\.?/i,
                  /exceeds? the (?:maximum|limit)[^.\n]*\.?/i])
  { const m = body.match(rx); if (m) out.push(m[0].trim()); }
return out;
"""


def _addr_norm(s: Any) -> str:
    """Address words compared without case, spaces or punctuation ('AB-12C,' == 'ab12c')."""
    return re.sub(r"[^a-z0-9]", "", str(s or "").lower())


def _norm(s: Any) -> str:
    """'8 GB + 128 GB' == '8GB+128GB' == '8/128' == '8 | 128'; colours case/space-insensitive."""
    s = str(s or "").lower().replace("|", "+").replace("/", "+")
    s = re.sub(r"\s+", "", s)
    return s.replace("gb", "")


@register
class XiaomiAdapter(BrandAdapter):
    key = "xiaomi"
    name = "Xiaomi"
    home = HOME
    cart_url = CART_URL
    guest_checkout = False          # seen: cart Checkout -> account.xiaomi.com sign-in
    # 23 Dec 2026 (signed in): checkout offers "Use GSTIN for this order (optional)" (GSTIN Code + a billing address
    # form); the app does not fill it yet (set_gst says so)
    gst_supported = True
    # 23 Dec 2026 (signed in, /in/checkout, profiles 1-3): the two radios and the online options Mi lists under the first
    payment_methods_seen = ("Online payment", "Cash On Delivery")
    online_options_seen = ("Credit or Debit card", "UPI", "Net Banking", "EMI / BNPL", "Wallet")
    wait_s = 15.0                   # how long to wait for the page to react
    _cod_chosen = False             # select_payment chose Cash On Delivery (checked again before the final press)
    pin_wait_s = 20.0               # mi.com's PIN lookup in the address form (6 s refused real PINs on slow PCs)
    # 24 Dec 2026 13:07 live (all 3 profiles): after 'Add to cart' the cart HAD opened, but each driver call to the slow
    # Chrome hung ~45 s and came back blank, so the 15-s wait gave up ('neither opened the cart'). The wait after a
    # press that loads a new page now allows a slow Chrome (tests set it low).
    after_press_wait_s = 90.0
    nav_timeout_s = 25              # page-load cap (mi.com never fully "loads")

    def __init__(self, driver, log=lambda m, lvl="INFO": None, request: Optional[Dict[str, Any]] = None):
        super().__init__(driver, log, request)
        self.explicit_variant = False   # True when choose_variant was asked for a colour / storage
        self.chosen_title = ""      # summary line of the chosen variant ("REDMI Note 17 5G Dark Night 8 GB + 128 GB")

    # --- small helpers --------------------------------------------------------------------------------------------
    def js(self, script: str, *args):
        return self.d.execute_script(script, *args)

    def _wait(self, cond, timeout: Optional[float] = None, step: float = 0.3):
        end = time.time() + (self.wait_s if timeout is None else timeout)
        retried = False
        while True:
            raised = False
            t0 = time.time()
            try:
                v = cond()
            except Exception:  # noqa: BLE001
                v, raised = None, True
            raised = raised or time.time() - t0 > 5  # 24 Dec 2026: a hung call can come back blank without an error
            if v:
                return v
            if time.time() >= end:
                # 23 Dec 2026 (live, profile 3): after Add to cart the next driver command hung ~45 s on mi.com's
                # never-ending load and timed out past the deadline while the cart HAD opened; one more look after such a
                # hang (profiles 1-2 got the answer from that same late call)
                if raised and not retried:
                    retried = True
                    continue
                return v
            time.sleep(step)

    def _goto(self, url: str) -> None:
        """Navigate without waiting for mi.com's never-ending load (trackers)."""
        old = None
        try:
            old = getattr(self.d.timeouts, "page_load", None)
            self.d.set_page_load_timeout(self.nav_timeout_s)
        except Exception:  # noqa: BLE001
            pass
        try:
            self.d.get(url)
        except Exception as exc:  # noqa: BLE001  - TimeoutException: the DOM is there, stop the trackers
            self.log(f"[Xiaomi] page load capped ({type(exc).__name__}); continuing with the DOM", "INFO")
            try:
                self.js("window.stop()")
            except Exception:  # noqa: BLE001
                pass
        finally:
            if old:
                try:
                    self.d.set_page_load_timeout(old)
                except Exception:  # noqa: BLE001
                    pass

    def _press(self, el, label: str = "") -> None:
        """Deferred JS click: returns at once, so a navigation that never 'finishes loading' cannot hang the driver."""
        words = label or (el.get_attribute("aria-label") or el.text or "")
        if _FORBIDDEN.search(words):
            raise RuntimeError(f"refused to press '{words}'")
        self.js("arguments[0].scrollIntoView({block:'center'}); const e=arguments[0]; setTimeout(() => e.click(), 30);",
                el)

    def _visible(self, el) -> bool:
        try:
            return bool(self.js(_VISIBLE_JS, el))
        except Exception:  # noqa: BLE001
            return False

    def _url(self) -> str:
        try:
            return self.d.current_url or ""
        except Exception:  # noqa: BLE001
            return ""

    def miwaf(self) -> Optional[Dict[str, str]]:
        """Mi's firewall block page on screen now (see _MIWAF_RX), else None. Read only."""
        try:
            title = self.d.title or ""
        except Exception:  # noqa: BLE001
            title = ""
        return miwaf_block(self.body_text()[:3000] + "\n" + title)

    def result(self, step: str, state: str, detail: str = "", store_words: str = "", **data) -> StepResult:
        """Every step's answer: when Mi's firewall page is on screen, that is the answer (STORE_REFUSED, Mi's words +
        reqID), whatever the step itself made of the page."""
        waf = self.miwaf() if state != STORE_REFUSED or MIWAF_DETAIL not in (detail or "") else None
        if waf:
            data.update(blocked_by="MiWAF", req_id=waf["req_id"], url=self._url())
            return super().result(step, STORE_REFUSED, waf["detail"], store_words=waf["words"], **data)
        return super().result(step, state, detail, store_words, **data)

    def _bot_check(self) -> str:
        if self.miwaf():
            return "MiWAF"       # ends the waits at once; result() reports the block in Mi's words
        t = self.body_text()[:3000]
        m = _BOT_RX.search(t) or _BOT_RX.search(self.d.title or "")
        if m:
            return m.group(0)
        try:
            # 19 Dec 2026 (background run): the cart carries an invisible reCAPTCHA frame (size=invisible) with no
            # challenge on screen; only a VISIBLE challenge-sized frame counts as a bot check
            if self.js("""return [...document.querySelectorAll('iframe')].some(f => {
                    const s = f.getAttribute('src') || ''; if (!/captcha|geetest/i.test(s) || /size=invisible/i.test(s)) return false;
                    const r = f.getBoundingClientRect(), cs = getComputedStyle(f);
                    return cs.visibility !== 'hidden' && cs.display !== 'none' && r.width * r.height >= 15000; })"""):
                return "captcha frame"
        except Exception:  # noqa: BLE001
            pass
        return ""

    # --- page readers (also used by the tests) --------------------------------------------------------------------
    def page_kind(self) -> str:
        """'login' | 'checkout' | 'cart' | 'buy' | 'product' | 'unknown' from what is on the page."""
        url = self._url()
        host = urlsplit(url).netloc
        if "account.xiaomi.com" in host or "/site/login" in url or self.js(
                "return !!document.querySelector('input[name=password], input[type=password]')"):
            return "login"
        if re.search(r"/in/checkout", url) or self.js(
                "return !!document.querySelector('section.checkout-address, section.checkout-pay')"):
            return "checkout"
        if self.js("return !!document.querySelector('article.cart-item, .site-cart, button.cart-footer__submit')") \
                or _EMPTY_CART_RX.search(self.body_text()[:4000]):
            return "cart"
        if self.read_actions() or self.read_variants():
            return "buy"
        if self.buy_now_link() is not None:
            return "product"
        return "unknown"

    def read_variants(self) -> List[Dict[str, Any]]:
        try:
            return self.js(_READ_VARIANTS_JS) or []
        except Exception:  # noqa: BLE001
            return []

    def read_actions(self) -> List[Dict[str, Any]]:
        try:
            return self.js(_ACTION_JS) or []
        except Exception:  # noqa: BLE001
            return []

    def summary_title(self) -> str:
        try:
            return (self.js("const e=document.querySelector('p.order-list-section__title');"
                            "return e ? e.textContent.replace(/\\s+/g,' ').trim() : ''") or "")
        except Exception:  # noqa: BLE001
            return ""

    def stock_state(self) -> str:
        """'in_stock' (Add to cart / Buy Now on the buy page), 'sold_out' (Notify Me) or 'unknown'."""
        labels = [a["label"].lower() for a in self.read_actions()]
        if any(l == "notify me" for l in labels):
            return "sold_out"
        if any(l in ("add to cart", "buy now") for l in labels):
            return "in_stock"
        return "unknown"

    def buy_now_link(self):
        for sel in ("a#nav-buy_now", "a.xm-navbar-btn"):
            for e in self.d.find_elements("css selector", sel):
                if re.fullmatch(r"\s*buy now\s*", e.text or e.get_attribute("textContent") or "", re.I):
                    return e
        return None

    def cart_rows(self) -> List[Dict[str, Any]]:
        try:
            return self.js(_CART_ROWS_JS) or []
        except Exception:  # noqa: BLE001
            return []

    def _sold_out_words(self) -> str:
        t = self.body_text()
        return _NOTIFY_LINE if "click 'notify me'" in t.lower() else _NOTIFY

    # --- steps ----------------------------------------------------------------------------------------------------
    def _buy_url(self, url: str) -> str:
        """https://www.mi.com/in/product/<slug>/ -> .../<slug>/buy/ (the header Buy Now goes there, seen 18 Dec)."""
        parts = urlsplit(url or "")
        m = re.fullmatch(r"(/in/product/[^/]+)/?(buy/?)?", parts.path or "")
        if parts.netloc.endswith("mi.com") and m and m.group(1) != "/in/product/bundle":
            return f"{parts.scheme or 'https'}://{parts.netloc}{m.group(1)}/buy/" + (f"?{parts.query}" if parts.query else "")
        return url

    def wait_stock(self, timeout: Optional[float] = None) -> str:
        """Waits until the action button reads 'Add to cart' / 'Notify Me' (not the 'Please select a product'
        placeholder or nothing). Returns the stock state ('unknown' if it never settled)."""
        self._wait(lambda: self.stock_state() != "unknown", timeout=self.wait_s * 2 if timeout is None else timeout)
        return self.stock_state()

    def open_product(self, url: str) -> StepResult:
        step = "open_product"
        self._goto(self._buy_url(url))
        ready = self._wait(lambda: self.read_actions() or self.read_variants() or self.buy_now_link()
                           or self._bot_check())
        bot = self._bot_check()
        if bot:
            return self.result(step, FAILED, "mi.com showed a bot check; stopped (never worked around).",
                               store_words=bot)
        if not ready:
            return self.result(step, PAGE_CHANGED, "No Buy Now / variant buttons / Add to cart on the page.",
                               url=self._url())
        if not (self.read_actions() or self.read_variants()):
            # product overview page: its header "Buy Now" opens /buy/ (seen); fall back to the /buy/ URL itself
            link = self.buy_now_link()
            if link is not None:
                self._press(link, "Buy Now")
            if not self._wait(lambda: self.read_actions() or self.read_variants(), timeout=self.wait_s):
                parts = urlsplit(self._url())
                if parts.netloc.endswith("mi.com") and "/product/" in parts.path and not parts.path.rstrip("/").endswith("/buy"):
                    self._goto(f"{parts.scheme}://{parts.netloc}{parts.path.rstrip('/')}/buy/")
                    self._wait(lambda: self.read_actions() or self.read_variants())
            if not (self.read_actions() or self.read_variants()):
                return self.result(step, PAGE_CHANGED, "Pressed Buy Now but the buy panel (variants / Add to cart) "
                                                       "did not appear.", url=self._url())
        state = self.wait_stock()
        self._wait(self.summary_title, timeout=3)
        self.chosen_title = self.summary_title()
        variants = self.read_variants()
        return self.result(step, OK, f"Buy page open: {self.chosen_title or '(no summary line)'}; stock: {state}.",
                           url=self._url(), title=self.chosen_title, variants=variants, stock=state)

    def choose_variant(self, wanted: Dict[str, Any]) -> StepResult:
        step = "choose_variant"
        opts = self.read_variants()
        if not opts:
            return self.result(step, PAGE_CHANGED, "No variant buttons (role=radio) on the buy page.")
        want: List[str] = []
        w = {str(k).lower(): v for k, v in (wanted or {}).items() if v not in (None, "")}
        colour = w.pop("colour", None) or w.pop("color", None)
        if colour:
            want.append(str(colour))
        ram, storage = w.pop("ram", None), w.pop("storage", None)
        if ram and storage:
            want.append(f"{ram} + {storage}")
        elif storage:
            want.append(str(storage))
        elif ram:
            want.append(str(ram))
        for k in ("variant", "memory", "size", "model"):
            if w.get(k):
                want.append(str(w.pop(k)))
        self.explicit_variant = bool(want)
        if not want:
            state = self.wait_stock()
            if state == "sold_out":
                default = self.summary_title()
                if self.pick_in_stock():
                    self.chosen_title = self.summary_title()
                    return self.result(step, OK, f"Nothing asked; the default ({default}) is sold out, so picked the "
                                                 f"in-stock {self.chosen_title}.", chosen=self.chosen_title,
                                       title=self.chosen_title, auto_picked=True)
                return self.result(step, STORE_REFUSED, "Every variant offered is sold out (only 'Notify Me').",
                                   store_words=self._sold_out_words())
            self.chosen_title = self.summary_title()
            return self.result(step, OK, f"Nothing to choose; kept the store's default ({self.chosen_title}; "
                                         f"stock: {state}).", chosen=self.chosen_title, title=self.chosen_title)
        for value in want:
            match = [o for o in opts if _norm(o["label"]) == _norm(value)]
            if not match:
                offered = "; ".join(f"{o['group']}: {o['label']}" for o in opts)
                return self.result(step, FAILED, f"'{value}' is not offered on this page. Offered: {offered}",
                                   offered=opts)
            label = match[0]["label"]
            if not match[0]["checked"]:
                els = [e for e in self.d.find_elements("css selector", "button[role=radio]")
                       if _norm(e.get_attribute("aria-label") or e.text) == _norm(label)]
                if not els:
                    return self.result(step, PAGE_CHANGED, f"Option '{label}' vanished before the click.")
                self._press(els[0], label)
                ok = self._wait(lambda: any(o["checked"] for o in self.read_variants()
                                            if _norm(o["label"]) == _norm(label)), timeout=self.wait_s)
                if not ok:
                    return self.result(step, FAILED, f"Clicked '{label}' but the store did not select it.")
                time.sleep(0.5)
                self.wait_stock()
            opts = self.read_variants()
        chosen = [o for o in opts if o["checked"]]
        self.chosen_title = self.summary_title()
        missing = [v for v in want if not any(_norm(o["label"]) == _norm(v) for o in chosen)]
        if missing:
            return self.result(step, FAILED, f"After choosing, these are not selected: {', '.join(missing)}.")
        if self.stock_state() == "sold_out" or any(o["sold_out"] for o in chosen):
            return self.result(step, STORE_REFUSED, f"{self.chosen_title or ' + '.join(want)} is sold out on mi.com "
                                                    f"(the store offers only 'Notify Me').",
                               store_words=self._sold_out_words(), chosen=[o["label"] for o in chosen])
        return self.result(step, OK, f"Chosen: {self.chosen_title or ', '.join(o['label'] for o in chosen)}.",
                           chosen=[o["label"] for o in chosen], title=self.chosen_title, url=self._url())

    def _click_option(self, label: str) -> bool:
        els = [e for e in self.d.find_elements("css selector", "button[role=radio]")
               if _norm(e.get_attribute("aria-label") or e.text) == _norm(label)]
        if not els:
            return False
        self._press(els[0], label)
        return bool(self._wait(lambda: any(o["checked"] for o in self.read_variants()
                                           if _norm(o["label"]) == _norm(label)), timeout=self.wait_s))

    def pick_in_stock(self, max_clicks: int = 12) -> bool:
        """The default variant is sold out and nothing was asked: try the options the store does NOT mark sold out
        (sku-select__button--sold-out is relative to the other chosen option) until the button reads 'Add to cart'.
        Never presses Notify Me."""
        tried = set()
        for _ in range(max_clicks):
            if self.wait_stock() == "in_stock":
                return True
            cand = [o for o in self.read_variants() if not o["checked"] and not o["sold_out"] and not o["disabled"]
                    and (o["group"], o["label"]) not in tried]
            if not cand:
                return False
            o = cand[0]
            tried.add((o["group"], o["label"]))
            if not self._click_option(o["label"]):
                return False
            time.sleep(0.3)
        return self.wait_stock() == "in_stock"

    def set_pincode(self, pincode: str) -> StepResult:
        # seen 18 Dec: no pincode / delivery checker on the product, buy or cart page for a guest
        # TODO (signed-in): check whether /in/checkout validates the pincode of the chosen address and what it says.
        return self.result("set_pincode", UNSUPPORTED, "mi.com/in shows no pincode checker before checkout "
                                                       "(product, buy and cart pages, seen 18 Dec 2026).")

    def add_to_cart(self) -> StepResult:
        step = "add_to_cart"
        state = self.wait_stock()
        if state == "sold_out" and not getattr(self, "explicit_variant", False) and self.pick_in_stock():
            self.chosen_title = self.summary_title()
            self.log(f"[Xiaomi] the default variant was sold out; picked the in-stock {self.chosen_title}", "INFO")
            state = self.stock_state()
        if state == "sold_out":
            return self.result(step, STORE_REFUSED, "Sold out: the store offers only 'Notify Me' (not pressed).",
                               store_words=self._sold_out_words())
        btns = [e for e in self.d.find_elements("css selector", "button.button-action__submit")
                if self._visible(e) and (e.get_attribute("aria-label") or e.text or "").strip().lower() == "add to cart"]
        if not btns:
            btns = [e for e in self.d.find_elements("css selector", "button")
                    if self._visible(e) and (e.get_attribute("aria-label") or e.text or "").strip().lower() == "add to cart"]
        if not btns:
            labels = [a["label"] for a in self.read_actions()]
            return self.result(step, PAGE_CHANGED, f"No 'Add to cart' button (stock reads '{state}'; action buttons: "
                                                   f"{labels or 'none'}; page: {self.page_kind()}).", url=self._url())
        title = self.chosen_title or self.summary_title()
        before = self._url()
        self._press(btns[-1], "Add to cart")

        def landed():
            if "/cart" in self._url() and self._url() != before:
                return "cart"
            if self.page_kind() == "login":
                return "login"
            t = self.js("return [...document.querySelectorAll('.mi-toast')].map(e=>e.innerText.trim()).filter(Boolean).join(' / ')")
            return f"toast:{t}" if t else None
        how = self._wait(landed, timeout=max(self.wait_s, self.after_press_wait_s))
        if not how:
            how = landed()  # one more look: the last call may have hung past the deadline (blank answer, no error)
        if how == "login":
            return self.result(step, NEEDS_ACCOUNT, "Add to cart opened the Xiaomi Account sign-in.",
                               store_words=(self.d.title or "Xiaomi Account - Sign in"))
        if how and how.startswith("toast:"):
            return self.result(step, STORE_REFUSED, "The store answered Add to cart with a message.",
                               store_words=how[6:])
        if how != "cart" and title:
            # 24 Dec 2026 15:40 (checked by hand on profile 3): the press works but mi.com took 113 s to show the cart,
            # every driver call blocking meanwhile; profile 1 gave up at 135 s on the product page. Like a person: open
            # the cart and look for the phone. 'Add to cart' is never pressed a second time (no double add).
            self.log("[Xiaomi] the cart did not open by itself after 'Add to cart'; opening the cart to check.", "INFO")
            self._goto(self.cart_url)
            self._wait(lambda: self.cart_rows() or _EMPTY_CART_RX.search(self.body_text()[:4000]),
                       timeout=max(self.wait_s, self.after_press_wait_s / 2))
            if any(_norm(title) == _norm(r["title"]) for r in self.cart_rows()):
                how = "cart"
        if how != "cart":
            return self.result(step, FAILED, "Pressed 'Add to cart' but the store neither opened the cart nor said "
                                             "anything.", url=self._url())
        self._wait(lambda: self.cart_rows() or _EMPTY_CART_RX.search(self.body_text()[:4000]))
        rows = self.cart_rows()
        if title and not any(_norm(title) == _norm(r["title"]) for r in rows):
            return self.result(step, FAILED, f"Cart opened but '{title}' is not in it.",
                               cart=[r["title"] for r in rows])
        return self.result(step, OK, f"Added; the store opened the cart ({len(rows)} line(s)).",
                           cart=[r["title"] for r in rows], url=self._url())

    def open_cart(self) -> StepResult:
        step = "open_cart"
        self._goto(self.cart_url)
        ready = self._wait(lambda: self.cart_rows() or _EMPTY_CART_RX.search(self.body_text()[:4000])
                           or self.page_kind() == "login" or self._bot_check())
        bot = self._bot_check()
        if bot:
            return self.result(step, FAILED, "mi.com showed a bot check; stopped.", store_words=bot)
        if self.page_kind() == "login":
            return self.result(step, NEEDS_ACCOUNT, "The cart opened the Xiaomi Account sign-in.",
                               store_words=self.d.title or "Xiaomi Account - Sign in")
        if not ready:
            return self.result(step, PAGE_CHANGED, "Cart page shows neither items nor the empty-cart message.")
        rows = self.cart_rows()
        if not rows:
            m = _EMPTY_CART_RX.search(self.body_text())
            return self.result(step, OK, "Cart is empty.", store_words=" ".join(m.group(0).split()) if m else "",
                               items=[])
        return self.result(step, OK, f"Cart has {len(rows)} line(s).", items=rows)

    def clean_cart(self, keep_title: str) -> StepResult:
        """Removes every line whose title is not keep_title (all lines when keep_title is empty). Seen as a guest:
        row Delete -> 'Are you sure to remove this product from shopping cart?' [Confirm]."""
        step = "clean_cart"
        removed: List[str] = []
        for _ in range(20):
            rows = self.cart_rows()
            drop = [r for r in rows if not (keep_title and _norm(keep_title) in _norm(r["title"]))]
            if not drop:
                break
            row = drop[0]
            els = self.d.find_elements("css selector", "article.cart-item")
            if row["index"] >= len(els):
                return self.result(step, PAGE_CHANGED, "Cart rows changed while cleaning.")
            dels = els[row["index"]].find_elements("css selector", "button[aria-label='Delete']")
            if not dels:
                return self.result(step, PAGE_CHANGED, f"No Delete button on '{row['title']}'.")
            self._press(dels[0], "Delete")

            def confirm_btn():
                for m in self.d.find_elements("css selector", ".mi-modal, [role=dialog]"):
                    if self._visible(m) and _REMOVE_Q_RX.search(m.text or ""):
                        for b in m.find_elements("css selector", "button"):
                            if (b.text or "").strip().lower() == "confirm":
                                return b
                return None
            b = self._wait(confirm_btn, timeout=self.wait_s)
            if b is None:
                return self.result(step, PAGE_CHANGED, "Delete pressed but the remove question did not appear.")
            self._press(b, "Confirm")
            n = len(rows)
            if not self._wait(lambda: len(self.cart_rows()) < n, timeout=self.wait_s):
                return self.result(step, FAILED, f"Confirmed removal of '{row['title']}' but it is still in the cart.")
            removed.append(row["title"])
        left = [r["title"] for r in self.cart_rows()]
        return self.result(step, OK, f"Removed {len(removed)} line(s); left: {left or 'nothing'}.",
                           removed=removed, left=left)

    def set_quantity(self, quantity: int) -> StepResult:
        """Seen as a guest: phones show only 'Max 1'; accessories have a stepper that stops (aria-disabled) at the
        store's limit (2 for a power bank) without a message."""
        step = "set_quantity"
        q = int(quantity or 1)
        rows = self.cart_rows()
        if not rows:
            return self.result(step, FAILED, "The cart is empty.")
        idx = 0
        if self.chosen_title:
            hit = [r for r in rows if _norm(r["title"]) == _norm(self.chosen_title)]
            if hit:
                idx = hit[0]["index"]
        row = rows[idx]
        m = re.search(r"Max\s*(\d+)", row["notice"] or "", re.I)
        if row["qty"] is None:
            if m and q > int(m.group(1)):
                return self.result(step, STORE_REFUSED, f"The store allows at most {m.group(1)} of "
                                                        f"'{row['title']}' per order.", store_words=row["notice"])
            if m and q <= int(m.group(1)):
                return self.result(step, OK, f"Quantity is {q} (the store's limit is {m.group(1)}).", quantity=q)
            return self.result(step, PAGE_CHANGED, "No quantity control on the cart line.")
        for _ in range(30):
            cur = self.cart_rows()[idx]
            if cur["qty"] == q:
                return self.result(step, OK, f"Quantity is {q}.", quantity=q)
            name = "Increase Quantity" if cur["qty"] < q else "Decrease Quantity"
            el = self.d.find_elements("css selector", "article.cart-item")[idx]
            btn = el.find_elements("css selector", f"button[aria-label='{name}']")
            if not btn or btn[0].get_attribute("aria-disabled") == "true" or "--disabled" in (btn[0].get_attribute("class") or ""):
                words = cur["notice"] or ""
                return self.result(step, STORE_REFUSED, f"The store's '{name}' button stopped at {cur['qty']} "
                                                        f"(wanted {q}).", store_words=words or f"Quantity {cur['qty']}",
                                   quantity=cur["qty"])
            before = cur["qty"]
            self._press(btn[0], name)
            if not self._wait(lambda: self.cart_rows()[idx]["qty"] != before, timeout=self.wait_s):
                return self.result(step, FAILED, f"Pressed '{name}' but the quantity stayed {before}.")
        return self.result(step, FAILED, "Quantity did not settle.")

    def start_checkout(self) -> StepResult:
        step = "start_checkout"
        btns = [e for e in self.d.find_elements("css selector", "button.cart-footer__submit") if self._visible(e)]
        if not btns:
            btns = [e for e in self.d.find_elements("css selector", "button")
                    if self._visible(e) and (e.text or "").strip().lower() == "checkout"]
        if not btns:
            return self.result(step, PAGE_CHANGED, "No 'Checkout' button on the cart page.")
        before = self._url()
        self._press(btns[0], "Checkout")
        moved = self._wait(lambda: self._url() != before and ("/checkout" in self._url()
                                                               or "account.xiaomi.com" in self._url()),
                           timeout=max(self.wait_s, 20))
        if not moved:
            # 19 Dec 2026 01:40 (dashboard, app window): the first press after a fresh Add sometimes does nothing; one more
            # press (the store's own button, re-found) before giving up
            again = [e for e in self.d.find_elements("css selector", "button.cart-footer__submit") if self._visible(e)] or \
                    [e for e in self.d.find_elements("css selector", "button")
                     if self._visible(e) and (e.text or "").strip().lower() == "checkout"]
            if again:
                self._press(again[0], "Checkout")
                moved = self._wait(lambda: self._url() != before and ("/checkout" in self._url()
                                                                       or "account.xiaomi.com" in self._url()),
                                   timeout=max(self.wait_s, 20))
        if not moved:
            return self.result(step, FAILED, "Pressed 'Checkout' twice but the page did not move.", url=self._url())
        self._wait(lambda: self.page_kind() in ("login", "checkout"), timeout=5)
        return self.result(step, OK, f"Checkout pressed; now at {urlsplit(self._url()).netloc}"
                                     f"{urlsplit(self._url()).path}.", url=self._url())

    def sign_in_check(self) -> StepResult:
        step = "sign_in_check"
        if self.page_kind() != "login" and re.search(r"/in/checkout", self._url()):
            # 23 Dec 2026: /in/checkout draws its modules a moment after the URL changes
            self._wait(lambda: self.page_kind() == "login" or self._checkout_ready(), timeout=self.wait_s * 2)
        kind = self.page_kind()
        if kind == "login":
            return self.result(step, NEEDS_ACCOUNT, "mi.com sends a guest to the Xiaomi Account sign-in at checkout "
                                                    "(no guest checkout).",
                               store_words=(self.d.title or "Xiaomi Account - Sign in").strip())
        t = self.body_text()
        m = _LOGIN_BANNER_RX.search(t) or _EMPTY_CART_RX.search(t)
        if m and "login" in m.group(0).lower():
            return self.result(step, NEEDS_ACCOUNT, "Signed out: the store asks to log in.",
                               store_words=" ".join(m.group(0).split()))
        if re.search(r"Sign in\s*/\s*Sign up", t):   # /in/user/ header and the empty cart (guest, seen 18-19 Dec)
            return self.result(step, NEEDS_ACCOUNT, "Signed out: the store shows 'Sign in / Sign up'.",
                               store_words="Sign in / Sign up")
        if _COUPON_SIGNIN in t:
            return self.result(step, NEEDS_ACCOUNT, "Signed out: the cart asks to sign in.", store_words=_COUPON_SIGNIN)
        if kind == "checkout":
            if not self._checkout_ready():
                return self.result(step, PAGE_CHANGED, "On /in/checkout but no 'Delivery address' / 'Payment method' "
                                                       "modules appeared.", url=self._url())
            # 23 Dec 2026 (seen signed in, profiles 1-3): the checkout page itself only opens for a signed-in account
            return self.result(step, OK, "Signed in: mi.com opened its checkout (Delivery address / Payment method).",
                               url=self._url())
        g = _GREETING_RX.search(t)
        if g:   # /in/user/ signed in: "Good Evening, 5708397769" (seen 23 Dec)
            return self.result(step, OK, f"Signed in: the account page says '{g.group(0)}'.", store_words=g.group(0))
        return self.result(step, FAILED, "Could not tell whether the profile is signed in.", url=self._url())

    # --- signed-in checkout (seen live 23 Dec 2026, profiles 1-3) -----------------------------------------------
    def _checkout_ready(self) -> bool:
        try:
            return bool(self.js("return !!(document.querySelector('section.checkout-address') && "
                                "document.querySelector('section.checkout-pay'))"))
        except Exception:  # noqa: BLE001
            return False

    def _not_checkout(self, step: str) -> Optional[StepResult]:
        """NEEDS_ACCOUNT on the sign-in page, PAGE_CHANGED when the checkout modules are missing, else None."""
        if self.page_kind() == "login":
            return self.result(step, NEEDS_ACCOUNT, "Needs a signed-in Xiaomi account.",
                               store_words=(self.d.title or "Xiaomi Account - Sign in").strip())
        if not self._wait(self._checkout_ready, timeout=self.wait_s):
            return self.result(step, PAGE_CHANGED, "Not on mi.com's checkout page (no 'Delivery address' / 'Payment "
                                                   "method').", url=self._url())
        return None

    def read_addresses(self) -> List[Dict[str, Any]]:
        try:
            return self.js(_ADDRESSES_JS) or []
        except Exception:  # noqa: BLE001
            return []

    def checkout_errors(self) -> List[str]:
        """The store's own warning words on the checkout page now (toasts / field errors), empty = none. Once Cash On
        Delivery was chosen (select_payment), COD no longer chosen / greyed out is reported too, so the payment step stops
        before the approval gate and before 'Pay now' (27 Dec 2026, review R4-F12)."""
        try:
            out = [w for w in (self.js(_CHECKOUT_ERRORS_JS) or []) if w]
        except Exception:  # noqa: BLE001
            out = []
        if self._cod_chosen:
            cod = next((o for o in self.payment_options() if o.get("value") == "cod"), None)
            if cod is None or cod.get("disabled") or not cod.get("checked"):
                out.append("Cash On Delivery is no longer " + ("offered" if cod is None else "available (greyed out)"
                           if cod.get("disabled") else "selected") + " on mi.com's checkout")
        return out

    @staticmethod
    def address_matches(card: Dict[str, Any], address: Dict[str, Any]) -> bool:
        """A saved card is the order's address when its PIN code is the same and the house / area words are in it
        (mi.com shows: 'Second Floor, AB-12C, Village Samplepur, Samplepur Road, Testapuri  110001 NEW DELHI DELHI')."""
        pin = re.sub(r"\D", "", str(address.get("pincode") or ""))
        if not pin or pin not in re.sub(r"[^0-9 ]", " ", str(card.get("text") or "")).split():
            return False
        # 27 Dec 2026 (review R4-F2): the house numbers as whole words in order (delivery_addresses.matches) and every
        # house / area word a whole word of the card - never a substring ('Flat 1' is not 'Flat 12')
        if not saved_address.same_address(address, str(card.get("text") or ""), need=1.0):
            return False
        name = _addr_norm(address.get("name"))
        return not name or name == _addr_norm(card.get("name"))

    @staticmethod
    def same_place(card: Dict[str, Any], address: Dict[str, Any]) -> bool:
        """27 Dec 2026 (Phase B): the order's address already saved on Mi in OTHER words ('Flat No 1, Test Bldg' for
        'Flat 1, Test Building'): same PIN and every house number of the order's house line (a word with a digit,
        'AB-12C' -> 'ab12c') is a word of Mi's card, in the same order, and at least half of the area words are there
        (saved_address.same_place; review R4-F2: 'Plot 5, Sector 12' is not 'Flat 12, Sector 5'). Selected instead of
        adding a second copy. No number: never."""
        text = str(card.get("text") or "")
        pin = re.sub(r"\D", "", str(address.get("pincode") or ""))
        if not pin or pin not in re.sub(r"[^0-9 ]", " ", text).split():
            return False
        return saved_address.same_place(address, text)

    # --- adding a missing address on the checkout (27 Dec 2026, Phase B) --------------------------------------------
    # mi.com's address form (seen 23 Dec 2026 signed in: 'Create your address' on My account > Delivery address, shots
    # analysis/signin_setup_1223/xiaomi/shots/p1_address_form*.png, and the SAME form component as 'Create your billing
    # address' on the checkout, raw/p1_checkout_gst_dialog.html): the checkout's 'Add new address' card
    # (.user-address__card--add, aria-haspopup=dialog) opens a modal (.user-address__edit-modal role=dialog) with
    # form.address-form: 'Name *' (max 30, 'It should be 2-30 characters.'), 'Phone number *' (+91, 10), 'Pin-code *'
    # (6, a combobox with a PIN suggestion list), 'Address *' (max 150), 'Landmark' (optional, max 60), 'Town/City *'
    # (filled by mi.com from the PIN, editable), 'State *' (filled from the PIN, disabled), 'Email Address *'; each box's
    # error is .mi-form-item__explain (role=alert, hidden by the class mi-form-item__explain-hide); 'Save' is the modal's
    # confirm button. That the checkout's 'Add new address' opens exactly this modal is NOT SEEN live (the account page's
    # did). The email comes from the address, the request, the profile's contact email (account_setup.contact_email:
    # Account Setup's 'Mi (Xiaomi)' entry or the linked person's email; then contact_emails.json 'Mi' / 'Xiaomi'), else the user's checkout contact email (guest_contact.json); none = a clear stop before typing.
    BOOK_FULL_RX = re.compile(r"(maximum|max\.?|at most|up to|upto|limit)\b.{0,40}\baddress|address(es)?\b.{0,40}\b"
                              r"(limit|maximum|full|exceed)|cannot add more|can't add more|no more address", re.I)
    PIN_BAD_RX = re.compile(r"not (deliverable|serviceable)|can ?not be delivered|invalid pin|incorrect pin|wrong pin|"
                            r"pin-?code (does not exist|not found|is not valid)|does not deliver", re.I)
    _MODAL_JS = r"""
const vis = e => !!e && e.getClientRects().length > 0 && getComputedStyle(e).visibility !== 'hidden';
const t = e => (e ? (e.innerText || e.textContent || '') : '').replace(/\s+/g, ' ').trim();
const m = [...document.querySelectorAll('.user-address__edit-modal, [role=dialog]')]
  .filter(e => vis(e) && e.querySelector('form.address-form')).pop();
if (!m) return null;
const title = t(m.querySelector('.mi-modal__title'));
const fields = {};
for (const item of m.querySelectorAll('form.address-form .mi-form-item')) {
  const lab = item.querySelector('label.mi-form-item__label');
  const inp = item.querySelector('input, textarea');
  if (!lab || !inp) continue;
  const key = t(lab).replace(/\*/g, '').trim().toLowerCase();
  const exp = item.querySelector('.mi-form-item__explain');
  fields[key] = {value: inp.value, disabled: !!inp.disabled,
                 error: exp && !/mi-form-item__explain-hide/.test(exp.className) && vis(exp) ? t(exp) : ''};
}
const save = [...m.querySelectorAll('.mi-modal__button--confirm, footer button')].find(b => vis(b) && /^\s*save\s*$/i.test(t(b))) || null;
const options = [...document.querySelectorAll('#zipcode-listbox [role=option], [role=listbox] [role=option]')].filter(vis).map(t);
return {modal: m, title, fields, save, options,
        toast: [...document.querySelectorAll('.mi-toast, .mi-message')].filter(vis).map(t).filter(Boolean)};"""
    _MODAL_INPUT_JS = r"""
const m = arguments[0], want = arguments[1];
for (const item of m.querySelectorAll('form.address-form .mi-form-item')) {
  const lab = item.querySelector('label.mi-form-item__label');
  if (lab && lab.textContent.replace(/\*/g, '').replace(/\s+/g, ' ').trim().toLowerCase() === want)
    return item.querySelector('input, textarea');
}
return null;"""

    def _modal(self) -> Optional[Dict[str, Any]]:
        try:
            return self.js(self._MODAL_JS) or None
        except Exception:  # noqa: BLE001
            return None

    def _contact_email(self, a: Dict[str, Any]) -> str:
        import json
        for mail in (a.get("email"), self.req.get("contact_email")):
            if mail and "@" in str(mail):
                return str(mail).strip()
        # 27 Dec 2026 (review R4-F3): Account Setup saves the profile's contact email under its own store name ('Mi
        # (Xiaomi)') and links a person's email to the profile; account_setup.contact_email reads both. The old key
        # lookups below stay as fallbacks for tables written by hand.
        try:
            import account_setup  # backend folder (on sys.path when the app runs)
            mail = str(account_setup.contact_email("xiaomi", self.req.get("account")) or "").strip()
            if "@" in mail:
                return mail
        except Exception:  # noqa: BLE001
            pass
        try:
            import app_paths  # backend folder (on sys.path when the app runs)
        except Exception:  # noqa: BLE001
            return ""
        try:
            table = json.loads(app_paths.contact_emails_file().read_text(encoding="utf-8"))
            for key in ("Mi", "Xiaomi", "xiaomi", "mi"):
                mail = str(((table.get(key) or {}).get(str(self.req.get("account") or ""))) or "").strip()
                if "@" in mail:
                    return mail
        except (OSError, ValueError, AttributeError):
            pass
        try:
            mail = str(json.loads(app_paths.guest_contact_file().read_text(encoding="utf-8")).get("email") or "").strip()
            return mail if "@" in mail else ""
        except (OSError, ValueError, AttributeError):
            return ""

    def _type_modal(self, label: str, value: str) -> bool:
        m = self._modal()
        try:
            el = self.js(self._MODAL_INPUT_JS, m["modal"], label) if m else None
        except Exception:  # noqa: BLE001 - the form was redrawn / closed
            el = None
        if el is None:
            return False
        from selenium.webdriver.common.keys import Keys
        from payment_systems.base_payment import select_all_key   # the one select-all helper (Cmd on macOS, Ctrl else)
        try:
            self.js("arguments[0].scrollIntoView({block:'center'})", el)
            el.click()
            el.send_keys(select_all_key(), "a")
            el.send_keys(Keys.DELETE)
            el.send_keys(value)
        except Exception:  # noqa: BLE001
            return False
        got = str(self.js("return arguments[0].value || ''", el))
        if label in ("phone number", "pin-code"):
            return re.sub(r"\D", "", got) == re.sub(r"\D", "", value)
        return " ".join(got.split()).lower() == " ".join(value.split()).lower()

    def _modal_words(self, m: Optional[Dict[str, Any]] = None) -> str:
        m = m if m is not None else (self._modal() or {})
        errs = [f"{k.title()}: {v['error']}" for k, v in (m.get("fields") or {}).items() if v.get("error")]
        # while the form is open its own box errors are the answer (the page's role=alert boxes include them)
        page = [] if m.get("modal") is not None else self.checkout_errors()
        return " | ".join(dict.fromkeys(errs + list(m.get("toast") or []) + page))[:300]

    def _close_modal(self) -> None:
        try:
            self.js(r"""const m = [...document.querySelectorAll('.user-address__edit-modal')].find(e => e.getClientRects().length);
                const x = m && m.querySelector('.mi-modal__close'); if (x) x.click();""")
        except Exception:  # noqa: BLE001
            pass

    def _refusal(self, words: str) -> str:
        if self.BOOK_FULL_RX.search(words):
            return ("Mi's address book is full: it did not take another address (delete an old address on this Mi "
                    "account, or use another profile)")
        if self.PIN_BAD_RX.search(words):
            return "Mi does not deliver to this PIN / does not know it"
        return "Mi did not accept the new address"

    def add_address(self, address: Dict[str, Any], keep: str) -> StepResult:
        """Adds the order's address through mi.com's 'Add new address' form on the checkout: Name, Phone number,
        Pin-code (its suggestion picked when mi.com lists one), Address (house + area), Landmark, Town/City (mi.com's
        own from the PIN, else the address's city), Email Address. Presses only 'Add new address' and the form's 'Save'.
        A refusal closes the form with its X and returns mi.com's own words (STORE_REFUSED). `keep` = the old 'not saved'
        stop, used when the form cannot be found at all."""
        step = "select_address"
        a = dict(address or {})
        pin = re.sub(r"\D", "", str(a.get("pincode") or ""))
        mobile = re.sub(r"\D", "", str(a.get("mobile") or ""))[-10:]
        name = " ".join(str(a.get("name") or "").split())
        line = ", ".join(x for x in (" ".join(str(a.get("house") or "").split()),
                                     " ".join(str(a.get("area") or "").split())) if x)
        if not (len(pin) == 6 and len(mobile) == 10 and name and line):
            return self.result(step, FAILED, f"{keep} It lacks a name, a 10-digit mobile, a house line or a 6-digit PIN "
                               "to add it on Mi.")
        if len(name) > 30 or len(line) > 150:
            return self.result(step, FAILED, f"{keep} Mi's form takes a name of at most 30 and an address of at most 150 "
                               f"characters (this one: {len(name)} / {len(line)}); shorten it in the address book.")
        email = self._contact_email(a)
        if not email:
            return self.result(step, FAILED, f"{keep} Mi's address form needs an Email Address and none is set (address "
                               "email / the profile's contact email / the checkout contact email).")
        add = next((e for e in self.d.find_elements("css selector", "section.checkout-address .user-address__card--add")
                    if self._visible(e)), None)
        if add is None:
            return self.result(step, FAILED, f"{keep} mi.com's 'Add new address' is not on the checkout.")
        self._press(add, "Add new address")
        m = self._wait(self._modal, timeout=min(self.wait_s, 8))
        if not m:
            return self.result(step, FAILED, f"{keep} mi.com's 'Add new address' form did not open.")
        self.log(f"[Xiaomi] adding the order's address on Mi (PIN {pin}) through its 'Add new address' form", "ACTION")
        fields = m.get("fields") or {}
        plan = [("name", name), ("phone number", mobile), ("pin-code", pin)]
        for label, value in plan:
            if label not in fields or not self._type_modal(label, value):
                words = self._modal_words()
                self._close_modal()
                return self.result(step, STORE_REFUSED if words else FAILED, f"mi.com's address form did not take the "
                                   f"{label} '{value}'" + (f" ({self._refusal(words)})" if words else "")
                                   + ". Nothing was added.", store_words=words)
        # the PIN box suggests the PIN; picking it fills Town/City and State (an unknown PIN shows its words instead)
        opt = self._wait(lambda: next((o for o in (self._modal() or {}).get("options") or [] if pin in o), None)
                         or ((self._modal() or {}).get("fields") or {}).get("state", {}).get("value")
                         or self._modal_words(), timeout=self.pin_wait_s)
        if isinstance(opt, str) and pin in opt and re.search(r"\d{6}", opt):
            el = self.js("return [...document.querySelectorAll('#zipcode-listbox [role=option], [role=listbox] [role=option]')]"
                         ".find(o => o.getClientRects().length && o.textContent.includes(arguments[0])) || null;", pin)
            if el is not None:
                self._press(el, "PIN suggestion")
        self._wait(lambda: ((self._modal() or {}).get("fields") or {}).get("state", {}).get("value")
                   or self._modal_words(), timeout=self.pin_wait_s)
        m = self._modal() or {}
        fields = m.get("fields") or {}
        words = self._modal_words(m)
        if not words and not (fields.get("state") or {}).get("value"):
            # 27 Dec 2026 (review R4-F14): no State and no words from mi.com = its PIN lookup did not answer in time
            # (a slow PC / page), not Mi refusing the PIN: never reported as 'does not deliver' (bulk would rotate every
            # profile on it)
            self._close_modal()
            return self.result(step, FAILED, f"mi.com's PIN lookup gave no State and no message for PIN {pin} within "
                               f"{int(self.pin_wait_s)} s (a slow page?); this is not a refusal by Mi. Nothing was "
                               "added; try again.", pincode=pin)
        if words or not (fields.get("state") or {}).get("value"):
            self._close_modal()
            why = self._refusal(words)
            if not (fields.get("state") or {}).get("value") and why.startswith("Mi did not accept"):
                why = "Mi does not deliver to this PIN / does not know it"
            no_state = not (fields.get("state") or {}).get("value")
            return self.result(step, STORE_REFUSED, f"{why} (PIN {pin}"
                               + (": mi.com filled no State" if no_state else "")
                               + (f"; it says '{words}'" if words else "") + "). Nothing was added.",
                               store_words=words or f"Pin-code {pin}: no State")
        plan = [("address", line)]
        if a.get("landmark") and "landmark" in fields:
            plan.append(("landmark", " ".join(str(a["landmark"]).split())[:60]))
        if not (fields.get("town/city") or {}).get("value") and a.get("city"):
            plan.append(("town/city", str(a["city"]).strip()))
        if "email address" in fields and not (fields["email address"].get("value") or "").strip():
            plan.append(("email address", email))
        for label, value in plan:
            if not self._type_modal(label, value):
                words = self._modal_words()
                self._close_modal()
                return self.result(step, STORE_REFUSED if words else FAILED, f"mi.com's address form did not take the "
                                   f"{label}" + (f" ({self._refusal(words)})" if words else "") + ". Nothing was added.",
                                   store_words=words)
        m = self._modal() or {}
        words = self._modal_words(m)
        if words:
            self._close_modal()
            return self.result(step, STORE_REFUSED, f"{self._refusal(words)}. Nothing was added.", store_words=words)
        if m.get("save") is None:
            self._close_modal()
            return self.result(step, FAILED, "mi.com's address form shows no 'Save'. Nothing was added.")
        if self.req.get("rehearsal"):
            # 27 Dec 2026 (review R4-F14): a Test-only run never changes the store account: stop before 'Save'
            self._close_modal()
            return self.result(step, FAILED, f"Test only (rehearsal finished before saving): the order's address is "
                               f"missing from this Mi account (PIN {pin}). mi.com's 'Add new address' form was "
                               "filled and closed with its X before 'Save', so nothing was added to the store account. "
                               "A real order adds it there and goes on.",
                               rehearsal_stop=True)
        before = len(self.read_addresses())
        self._press(m["save"], "Save")

        def settled():
            mm = self._modal()
            if mm and self._modal_words(mm):
                return "error"
            cards = self.read_addresses()
            if not mm and len(cards) > before and any(self.address_matches(c, a) or self.same_place(c, a) for c in cards):
                return "saved"
            if not mm and self.checkout_errors():
                return "error"
            return None
        got = self._wait(settled, timeout=min(self.wait_s, 10))
        if got != "saved":
            words = self._modal_words()
            self._close_modal()
            return self.result(step, STORE_REFUSED if words else FAILED,
                               (self._refusal(words) if words else "mi.com did not list the new address after 'Save'")
                               + ". Nothing was ordered.", store_words=words)
        self.log(f"[Xiaomi] the new address (PIN {pin}) is saved on the Mi account", "SUCCESS")
        return self.result(step, OK, f"Added the order's address on Mi (PIN {pin}).", added=True)

    def select_address(self, address: Dict[str, Any]) -> StepResult:
        """Picks the saved delivery address that matches the order's (PIN code + house / area text + name), or the same
        house numbers written differently (same_place). 27 Dec 2026 (Phase B): a missing address is ADDED through
        mi.com's 'Add new address' form (add_address), then selected and checked (PIN + name). Never edits or deletes
        an address; with no address asked for it keeps the one mi.com selected."""
        self._order_address = dict(address or {})  # 31 Dec 2026: set_gst fills the billing address from it
        step = "select_address"
        bad = self._not_checkout(step)
        if bad is not None:
            return bad
        self._wait(self.read_addresses, timeout=self.wait_s)
        cards = self.read_addresses()
        added = False
        if not cards and not address:
            return self.result(step, STORE_REFUSED, "This Mi account has no saved delivery address (mi.com shows only "
                                                    "'Add new address'). Add it on the account first.",
                               store_words="Add new address")
        shown = "; ".join(f"{c['name']} {c['text']}" for c in cards)[:400]
        if not address:
            sel = [c for c in cards if c["selected"]]
            if not sel:
                return self.result(step, FAILED, "No address was asked for and mi.com has none selected.", saved=shown)
            return self.result(step, OK, f"Kept mi.com's selected address: {sel[0]['name']}, {sel[0]['text']}.",
                               address=sel[0], saved=cards)
        hit = [c for c in cards if self.address_matches(c, address)]
        if not hit:
            hit = [c for c in cards if self.same_place(c, address)]
            if hit:
                self.log(f"[Xiaomi] the order's address is already saved on Mi in other words ('{hit[0]['text']}'): "
                         "selecting it, nothing added", "INFO")
        if not hit:
            keep = (f"The order's address ({address.get('name', '')}, PIN {address.get('pincode', '?')}) is not saved on "
                    f"this Mi account. Saved: {shown or 'none'}." if cards else
                    "This Mi account has no saved delivery address (mi.com shows only 'Add new address').")
            r = self.add_address(address, keep)
            if not r.ok:
                if r.state == FAILED and r.detail.startswith(keep):
                    return self.result(step, r.state if cards else STORE_REFUSED,
                                       r.detail + " Nothing was added." * ("Nothing was added" not in r.detail),
                                       store_words=r.store_words or ("" if cards else "Add new address"), saved=cards)
                return r
            added = True
            cards = self.read_addresses()
            hit = [c for c in cards if self.address_matches(c, address)] or [c for c in cards if self.same_place(c, address)]
            if not hit:
                return self.result(step, FAILED, "mi.com saved the address but its checkout does not list it. Nothing "
                                                 "was ordered.", saved=cards)
        card = hit[0]
        if not card["selected"]:
            els = self.d.find_elements("css selector", "section.checkout-address .user-address__card--checkout")
            if card["index"] >= len(els):
                return self.result(step, PAGE_CHANGED, "The address cards changed before the click.")
            radio = els[card["index"]].find_elements("css selector", "[role=radio]")
            self._press(radio[0] if radio else els[card["index"]], card["name"] or "address")
            if not self._wait(lambda: (self.read_addresses()[card["index"]:card["index"] + 1] or [{}])[0].get("selected"),
                              timeout=self.wait_s):
                return self.result(step, FAILED, f"Clicked the saved address '{card['name']}, {card['text']}' but mi.com "
                                                 "did not select it.")
        errs = self.checkout_errors()
        if errs:
            return self.result(step, STORE_REFUSED, "mi.com shows a message for this address.",
                               store_words=" | ".join(errs)[:300])
        chosen = (self.read_addresses()[card["index"]:card["index"] + 1] or [card])[0]
        if added:
            pin = re.sub(r"\D", "", str(address.get("pincode") or ""))
            sel = next((c for c in self.read_addresses() if c["selected"]), {})
            if not (pin in re.sub(r"[^0-9 ]", " ", str(sel.get("text") or "")).split()
                    and _addr_norm(sel.get("name")) == _addr_norm(address.get("name"))):
                return self.result(step, FAILED, f"After adding the address mi.com selects '{sel.get('name')}, "
                                                 f"{sel.get('text')}', not '{address.get('name')}, {pin}'. Nothing was "
                                                 "ordered.")
        return self.result(step, OK, f"Delivery address: {chosen['name']}, {chosen['text']} "
                           + ("(added on the account now)." if added else "(saved on the account)."),
                           address=chosen, delivery=self._delivery_text(), added=added)

    def _delivery_text(self) -> str:
        try:
            return self.js("const e=document.querySelector('section.checkout-delivery .checkout-delivery-item');"
                           "return e ? e.innerText.replace(/\\s+/g,' ').trim() : ''") or ""
        except Exception:  # noqa: BLE001
            return ""

    # 31 Dec 2026 (owner: PRD "multiple different GST numbers"; walked live on Mi test profile 1, checkout of a ₹1,399
    # order): "Billing address / GSTIN" -> tick "Use GSTIN for this order (optional)" (#isInvoiceChecked). With no
    # billing address yet mi.com opens "Create your billing address" (Name*, Phone number*, Pin-code* -> Town/City + State
    # filled by mi.com, Address*, Landmark, Email Address*, Save). With one saved it shows "Billing address*" + "The state
    # code (first 2 digits) in GSTIN should match with the state in billing address" and the box "GSTIN Code*", whose
    # first 2 digits mi.com shows itself from the billing state ("07" for Delhi; the box takes the other 13). mi.com checks
    # the number at once: a made-up one answered "No tax is required for this GSTIN code".
    GSTIN_RX = re.compile(r"^\d{2}[A-Z]{5}\d{4}[A-Z][1-9A-Z]Z[0-9A-Z]$")
    _GST_STATE_JS = r"""
const vis = e => !!e && e.getClientRects().length > 0;
const t = e => (e ? (e.innerText || e.textContent || '') : '').replace(/\s+/g, ' ').trim();
// the checkbox: #isInvoiceChecked (seen live 31 Dec) or only its [role=checkbox] icon (saved page of 23 Dec)
const sec = document.querySelector('section.checkout-invoice') || (document.getElementById('isInvoiceChecked') || {closest: () => null}).closest('section');
const icon = sec ? sec.querySelector('.invoice-box .checkbox__icon, [role=checkbox]') : null;
const box = document.getElementById('isInvoiceChecked') || icon;
const dlg = [...document.querySelectorAll('[role=dialog], .mi-modal, .user-address__edit-modal')]
  .filter(e => vis(e) && /create your billing address/i.test(t(e))).pop() || null;
const code = sec ? sec.querySelector('.gstin-code') : null;
const inp = code ? code.querySelector('input') : null;
const prefix = code ? t(code).replace(t(inp), '').replace(/[^0-9]/g, '').slice(0, 2) : '';
const msgs = sec ? [...sec.querySelectorAll('.gstin-wrap [class*=error], .gstin-wrap [class*=tip], .gstin-code [class*=err], .mi-input__error')]
  .filter(vis).map(t).filter(Boolean) : [];
return {present: !!box, ticked: box ? box.getAttribute('aria-checked') === 'true' : false,
        icon: icon, dialog: dlg, input: vis(inp) ? inp : null,
        prefix, value: inp ? inp.value : '', messages: [...new Set(msgs)],
        billing: sec ? t(sec.querySelector('.checkout-invoice__address')) : ''};"""
    _BILL_FIELDS_JS = r"""
const d = arguments[0];
const vis = e => !!e && e.getClientRects().length > 0;
const t = e => (e ? (e.innerText || e.textContent || '') : '').replace(/\s+/g, ' ').trim();
return [...d.querySelectorAll('input')].filter(i => vis(i) && i.type !== 'checkbox').map(i => {
  let n = i, label = '';
  for (let k = 0; k < 5 && n && !label; k++) { n = n.parentElement; const l = n && n.querySelector('label, .mi-form-item__label');
    if (l && n.querySelectorAll('input').length <= 2) label = t(l); }
  return {el: i, label: label.replace(/\*/g, '').trim().toLowerCase(), type: i.type, value: i.value, ro: i.readOnly || i.disabled};
});"""
    # the order mi.com showed live when the labels cannot be read
    _BILL_ORDER = ["name", "phone number", "pin-code", "address", "landmark", "town/city", "state", "email address"]

    def _gst_state(self) -> Dict[str, Any]:
        try:
            return self.js(self._GST_STATE_JS) or {}
        except Exception:  # noqa: BLE001
            return {}

    def _billing_form(self, dialog, a: Dict[str, Any], email: str) -> Optional[str]:
        """Fill 'Create your billing address' from the order's address. Returns None when filled, else why not."""
        from selenium.webdriver.common.keys import Keys
        from payment_systems.base_payment import select_all_key
        pin = re.sub(r"\D", "", str(a.get("pincode") or ""))
        mobile = re.sub(r"\D", "", str(a.get("mobile") or ""))[-10:]
        name = " ".join(str(a.get("name") or "").split())
        line = ", ".join(x for x in (" ".join(str(a.get("house") or "").split()),
                                     " ".join(str(a.get("area") or "").split())) if x)
        if not (len(pin) == 6 and len(mobile) == 10 and name and line):
            return "the delivery address lacks a name, a 10-digit mobile, a house line or a 6-digit PIN for it"
        if not email:
            return "it needs an Email Address and none is set (the profile's contact email / the checkout contact email)"
        want = {"name": name[:30], "phone number": mobile, "pin-code": pin, "address": line[:150],
                "landmark": " ".join(str(a.get("landmark") or "").split())[:60], "email address": email}

        def fields():
            try:
                rows = self.js(self._BILL_FIELDS_JS, dialog) or []
            except Exception:  # noqa: BLE001
                return {}
            if all(r.get("label") for r in rows):
                return {r["label"]: r for r in rows}
            return {self._BILL_ORDER[i]: r for i, r in enumerate(rows) if i < len(self._BILL_ORDER)}

        for key in ("name", "phone number", "pin-code", "address", "landmark", "town/city", "email address"):
            row = fields().get(key)  # read again each time: mi.com redraws the form after the PIN
            if key == "town/city":
                if row and not str(row.get("value") or "").strip() and a.get("city"):
                    want[key] = str(a["city"]).strip()[:60]
                else:
                    continue
            value = want.get(key, "")
            if row is None:
                if key in ("landmark",):
                    continue
                return f"its '{key}' box was not found"
            if not value or row.get("ro"):
                continue
            el = row["el"]
            try:
                self.js("arguments[0].scrollIntoView({block:'center'})", el)
                el.click()
                el.send_keys(select_all_key(), "a")
                el.send_keys(Keys.DELETE)
                el.send_keys(value)
            except Exception:  # noqa: BLE001
                return f"its '{key}' box did not take the value"
            if key == "pin-code":
                time.sleep(2.5)  # mi.com looks the PIN up and fills Town/City + State
        st = fields().get("state") or {}
        if not str(st.get("value") or "").strip():
            return f"mi.com filled no State for PIN {pin}"
        return None

    def set_gst(self, gst_number: str, business_name: str = "") -> StepResult:
        step = "set_gst"
        bad = self._not_checkout(step)
        if bad is not None:
            return bad
        gst = re.sub(r"\s", "", str(gst_number or "")).upper()
        if not self.GSTIN_RX.match(gst):
            return self.result(step, FAILED, f"'{gst_number}' is not a 15-character GSTIN. Nothing was typed.")
        s = self._gst_state()
        if not s.get("present"):
            return self.result(step, PAGE_CHANGED, "mi.com's checkout shows no 'Use GSTIN for this order (optional)'.")
        if not s.get("ticked") and s.get("icon") is not None:
            self._press(s["icon"], "Use GSTIN for this order")
            s = self._wait(lambda: (lambda x: x if (x.get("dialog") is not None or x.get("input") is not None) else None)(
                self._gst_state()), timeout=8) or self._gst_state()
        if s.get("dialog") is not None:
            a = dict(getattr(self, "_order_address", None) or self.req.get("address") or {})
            why = self._billing_form(s["dialog"], a, self._contact_email(a))
            if why:
                self._close_billing()
                return self.result(step, FAILED, f"mi.com's 'Create your billing address' (needed for a GSTIN): {why}. "
                                                 "Nothing was saved and no GSTIN was typed.")
            if self.req.get("rehearsal"):
                self._close_billing()
                return self.result(step, FAILED, "Test only (rehearsal finished before saving): mi.com asked for a billing "
                                                 "address for the GSTIN; its form was filled and closed before 'Save', so "
                                                 "the store account was not changed. A real order saves it and goes on.",
                                   rehearsal_stop=True)
            save = self.js("return [...arguments[0].querySelectorAll('button')].find(b => b.getClientRects().length && "
                           "/^\\s*save\\s*$/i.test(b.innerText || '')) || null;", s["dialog"])
            if save is None:
                self._close_billing()
                return self.result(step, FAILED, "mi.com's billing address form shows no 'Save'. Nothing was typed.")
            self._press(save, "Save (billing address)")
            s = self._wait(lambda: (lambda x: x if x.get("dialog") is None and x.get("input") is not None else None)(
                self._gst_state()), timeout=10) or self._gst_state()
            if s.get("dialog") is not None:
                words = self._modal_words() or "the form stayed open"
                self._close_billing()
                return self.result(step, STORE_REFUSED, f"mi.com did not save the billing address ({words}). No GSTIN "
                                                        "was typed.", store_words=words)
        if s.get("input") is None:
            return self.result(step, PAGE_CHANGED, "mi.com's 'GSTIN Code' box did not appear after ticking the option.")
        prefix = str(s.get("prefix") or "")
        if prefix and prefix != gst[:2]:
            return self.result(step, STORE_REFUSED, f"mi.com's billing address is in the state with GST code {prefix}, but "
                                                    f"this GSTIN starts with {gst[:2]} ('The state code (first 2 digits) in "
                                                    "GSTIN should match with the state in billing address'). Use a "
                                                    "billing address in that state on mi.com. No GSTIN was typed.",
                               store_words="The state code (first 2 digits) in GSTIN should match with the state in "
                                           "billing address")
        from selenium.webdriver.common.keys import Keys
        from payment_systems.base_payment import select_all_key
        rest = gst[len(prefix):] if prefix else gst
        el = s["input"]
        try:
            el.click()
            el.send_keys(select_all_key(), "a")
            el.send_keys(Keys.DELETE)
            el.send_keys(rest)
            el.send_keys(Keys.TAB)
        except Exception as exc:  # noqa: BLE001
            return self.result(step, FAILED, f"mi.com's GSTIN box did not take the number ({exc.__class__.__name__}).")
        time.sleep(3)  # mi.com checks the number at once
        s = self._gst_state()
        typed = (prefix + str(s.get("value") or "")).upper()
        words = " | ".join(s.get("messages") or [])
        if words:
            return self.result(step, STORE_REFUSED, f"mi.com did not accept GSTIN {gst}: '{words}'. Nothing was ordered.",
                               store_words=words)
        if typed != gst:
            return self.result(step, FAILED, f"mi.com's GSTIN box shows '{typed}', not {gst}.")
        return self.result(step, OK, f"GSTIN {gst} entered on mi.com (billing address: {s.get('billing') or 'saved'}).",
                           gstin=gst)

    def _close_billing(self) -> None:
        try:
            self.js(r"""const d = [...document.querySelectorAll('[role=dialog], .mi-modal, .user-address__edit-modal')]
                .filter(e => e.getClientRects().length && /create your billing address/i.test(e.innerText || '')).pop();
                const x = d && (d.querySelector('.mi-modal__close') || d.querySelector('button')); if (x) x.click();""")
        except Exception:  # noqa: BLE001
            pass

    def read_payment_methods(self) -> StepResult:
        """Read only: the payment radios on /in/checkout (labels as shown, which one is chosen, the online options)."""
        step = "read_payment_methods"
        bad = self._not_checkout(step)
        if bad is not None:
            return bad
        opts = self.payment_options()
        if not opts:
            return self.result(step, PAGE_CHANGED, "The 'Payment method' section lists no options.")
        names = [o["title"] for o in opts]
        online = next((o["options"] for o in opts if o["value"] == "hybridpay"), [])
        return self.result(step, OK, f"mi.com offers: {', '.join(names)}"
                                     f"{' (online: ' + ', '.join(online) + ')' if online else ''}.",
                           methods=names, options=opts, online_options=online)

    def payment_options(self) -> List[Dict[str, Any]]:
        try:
            return self.js(_PAY_OPTIONS_JS) or []
        except Exception:  # noqa: BLE001
            return []

    @staticmethod
    def payment_value(method: str) -> str:
        """The app's method word -> mi.com's radio value ('hybridpay' = Online payment, 'cod' = Cash On Delivery)."""
        m = re.sub(r"[^a-z]", "", str(method or "").lower())
        if m in ("cod", "cashondelivery", "payondelivery"):
            return "cod"
        if m in ("upi", "cards", "card", "creditdebit", "creditcard", "debitcard", "netbanking", "nb", "emi", "wallet",
                 "online", "onlinepayment", "hybridpay"):
            return "hybridpay"
        return ""

    def select_payment(self, method: str) -> StepResult:
        """Chooses the payment radio for the method: card / UPI / Net Banking -> 'Online payment' (the instrument is
        picked on Mi's own payment page after 'Pay now', not seen); COD -> 'Cash On Delivery'. Never presses Pay now."""
        step = "select_payment"
        bad = self._not_checkout(step)
        if bad is not None:
            return bad
        value = self.payment_value(method)
        if not value:
            return self.result(step, UNSUPPORTED, f"'{method}' is not a payment mi.com's checkout offers (it shows "
                                                  f"{', '.join(self.payment_methods_seen)}).")
        opts = self.payment_options()
        opt = next((o for o in opts if o["value"] == value), None)
        if opt is None:
            shown = ", ".join(o["title"] for o in opts) or "nothing"
            what = "Cash On Delivery" if value == "cod" else "Online payment"
            return self.result(step, STORE_REFUSED, f"mi.com does not offer {what} for this order (it shows: {shown}).",
                               store_words=shown)
        self._cod_chosen = False
        if opt["disabled"]:
            return self.result(step, STORE_REFUSED, f"mi.com shows '{opt['title']}' greyed out for this order.",
                               store_words=f"{opt['title']} {opt['tips']}".strip())
        if value == "cod" and _COD_REFUSED_RX.search(str(opt.get("tips") or "")):
            # 27 Dec 2026 (review R4-F12): Mi's own note under COD says it cannot be used: refused BEFORE any press
            return self.result(step, STORE_REFUSED, f"mi.com says Cash On Delivery cannot be used for this order: "
                               f"'{opt['tips']}'.", store_words=f"{opt['title']} {opt['tips']}".strip())
        if not opt["checked"]:
            radio = self.js(_PAY_RADIO_JS, value)
            if radio is None:
                return self.result(step, PAGE_CHANGED, f"No radio for '{opt['title']}'.")
            self._press(radio, opt["title"])
            if not self._wait(lambda: any(o["value"] == value and o["checked"] for o in self.payment_options()),
                              timeout=self.wait_s):
                return self.result(step, FAILED, f"Clicked '{opt['title']}' but mi.com did not select it.")
        errs = self.checkout_errors()
        if errs:
            return self.result(step, STORE_REFUSED, f"mi.com shows a message after choosing '{opt['title']}'.",
                               store_words=" | ".join(errs)[:300])
        self._cod_chosen = value == "cod"
        note = ("" if value == "cod" else f" Mi asks for the {method.upper() if method.lower() == 'upi' else method} "
                f"details on its own payment page after 'Pay now' (not seen yet).")
        return self.result(step, OK, f"Payment: '{opt['title']}' chosen.{note}", method=opt["title"], value=value,
                           online_options=opt.get("options") or [])

    def final_button(self):
        """mi.com's one final button on /in/checkout ('Pay now', seen with Online payment and with COD). Read only:
        the adapter never presses it (its words match _FORBIDDEN); brand_payment presses it after the approval gate."""
        try:
            return self.js(_FINAL_BUTTON_JS)
        except Exception:  # noqa: BLE001
            return None

    def read_summary(self) -> Dict[str, Any]:
        try:
            return self.js(_SUMMARY_JS) or {}
        except Exception:  # noqa: BLE001
            return {}

    def final_review(self) -> StepResult:
        """FINAL_STEP on /in/checkout: the chosen address and payment, the total and the final button's own words."""
        step = "final_review"
        bad = self._not_checkout(step)
        if bad is not None:
            return bad
        info = self.read_summary()
        btn = self.final_button()
        if btn is None:
            return self.result(step, PAGE_CHANGED, "No enabled final button ('Pay now') on mi.com's checkout.",
                               total=info.get("total", ""))
        words = " ".join((btn.text or btn.get_attribute("textContent") or "").split())
        sel = [c for c in self.read_addresses() if c["selected"]]
        if not sel:
            return self.result(step, FAILED, "mi.com has no delivery address selected.", total=info.get("total", ""))
        pay = next((o for o in self.payment_options() if o["checked"]), None)
        errs = self.checkout_errors()
        if errs:
            return self.result(step, STORE_REFUSED, "mi.com shows a message on its checkout page.",
                               store_words=" | ".join(errs)[:300], total=info.get("total", ""))
        lines = info.get("lines") or []
        detail = (f"Last page before payment: total {info.get('total') or '?'}; deliver to {sel[0]['name']}, "
                  f"{sel[0]['text']}; payment '{pay['title'] if pay else '?'}'; final button '{words}' (not pressed).")
        if info.get("points"):
            detail += f" Mi points applied by mi.com: {info['points']}."
        return self.result(step, FINAL_STEP, detail, total=info.get("total", ""), subtotal=info.get("subtotal", ""),
                           points=info.get("points", ""), shipping=info.get("shipping", ""), final_button=words,
                           payment=pay["title"] if pay else "", address=sel[0], items=lines,
                           delivery=self._delivery_text(), terms=info.get("terms", ""))
