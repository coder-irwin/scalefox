"""Samsung India (www.samsung.com/in + shop.samsung.com/in) brand-store adapter.

Built 19 Dec 2026 from a guest walk-through on 18 Dec 2026 23:15-23:58 IST (screenshots + notes:
analysis/brand_explore_2026-12-19/samsung/, page snapshots: tests_data/brand/samsung/, flow: docs/brand_stores/samsung.md).

What the store showed a guest (seen, not guessed):
- Two kinds of product page. The marketing page (the search reader's pdpUrl, e.g. '.../galaxy-a37-5g-awesome-charcoal-
  256gb-sm-a376ezagins/') has a 'Buy' / 'BUY NOW' link to the buying tool ('/in/smartphones/galaxy-a37/buy/?modelCode=
  SM-A376EZAGINS', variant preselected). '/in/smartphones/galaxy-s25/buy/' is the buying tool directly.
- Buying tool sections: Device, Storage, Colour, Delivery Details (PIN box), Exchange ('Yes, please' / 'No, thanks'),
  Samsung Care+ (plans / 'No, thanks'), then 'Buy now'. 'Buy now' does nothing until Exchange and Care+ are answered
  ("Please choose an option", "Please select Samsung Care+ or no coverage"). An out-of-stock variant shows
  'Get stock alert' instead of 'Buy now' (S25 256 GB Navy and Mint on 18 Dec).
- 'Buy now' puts the phone in the cart at once (header count 0 -> 1) and shows 'Amazing Additions' (accessories) with
  'Continue'. Nothing is added from that list.
- The cart is https://shop.samsung.com/in/cart (https://www.samsung.com/in/cart/ is an error page). No quantity box:
  one line per unit; 'Buy One More' adds a line; the bin button ('Remove') asks "Remove item?" No / Yes.
  A guest cart took 6 lines of one model with no limit message.
- 'Continue to checkout' -> https://shop.samsung.com/in/guestlogin/checkout: 'Login via Samsung account' OR
  'Checkout as Guest' ('Guest checkout'). The guest path asks for an email (hidden field) and was not entered.
- Cookie bar "Samsung and Cookies": only 'Accept' or close (X); no reject / necessary-only. The adapter presses X only.
- Certified Re-Newed (refurbished) phones are in the same search results: model codes start 'SM5' (new: 'SM-'), URLs
  contain 'certified-re-newed', titles say 'Certified Re-Newed' / 'Refurbished'. Refused unless the request asks.

Signed in (23 Dec 2026, profiles 1-3, docs 'Signed-in profiles 1-3'): 'Continue to checkout' opens step 1 directly;
sign_in_check -> OK; select_address picks the matching SAVED address (else 'New address' with the address's contact);
everything after it is the same as for a guest. The www 'Privacy Policy' consent layer is reported, never answered.

Never pressed here: Accept (cookies), 'Yes, please' (trade-in), any Care+ plan, accessories 'Add', 'Login via Samsung
account', 'Guest checkout', Pay / Place order / Subscribe / Join / Save card.
"""
from __future__ import annotations

import re
import time
from typing import Any, Dict, List, Optional
from urllib.parse import unquote, urljoin, urlparse

from selenium.common.exceptions import StaleElementReferenceException

from .base import (BrandAdapter, StepResult, register, OK, FINAL_STEP, AWAITING_PAYMENT, NEEDS_ACCOUNT, STORE_REFUSED, UNSUPPORTED,  # noqa: F401
                   PAGE_CHANGED, FAILED)

CART_URL = "https://shop.samsung.com/in/cart"
RENEWED_RX = re.compile(r"re-?\s?newed|refurbish", re.I)
RENEWED_CODE_RX = re.compile(r"^SM5", re.I)          # SM5S938BZBBINS = S25 Ultra Certified Re-Newed; new = SM-S938...
BOT_RX = re.compile(r"captcha|verify you are (a )?human|are you a robot|unusual traffic|access denied", re.I)
NEVER_PRESS_RX = re.compile(r"\bpay\b|place order|subscribe|\bjoin\b|save card|yes, please|^accept$|login via|"
                            r"guest checkout|sign ?in|sign ?up", re.I)
ERROR_PAGE_RX = re.compile(r"the page you've requested for is not available", re.I)
CARD_LOGOS_ON_CART = ("Visa", "Mastercard", "Maestro", "Rupay", "America Express", "Diner Club")  # cart footer, 18 Dec

# One read of the buying tool. Returns the sections with their options (and the elements to click), the Buy-now
# control, the store's own validation messages, the delivery result and the header cart count.
READ_TOOL_JS = r"""
const vis = e => !!e && e.getClientRects().length > 0 && getComputedStyle(e).visibility !== 'hidden'
                 && getComputedStyle(e).display !== 'none';
const txt = e => (e ? (e.innerText || e.textContent || '') : '').replace(/\s+/g, ' ').trim();
const out = {sections: [], cta: null, msgs: [], delivery: '', delivery_error: '', trade: null, care: null};
document.querySelectorAll('.hubble-product__options').forEach(sec => {
  if (!vis(sec)) return;
  const title = txt(sec.querySelector('.s-option-title'));
  const opts = [];
  sec.querySelectorAll('.hubble-pd-radio').forEach(w => {
    if (w.closest('.hubble-product__options-payment')) return;      // Care+ plan sub-choices: never touched
    const lab = w.querySelector('label'); const inp = w.querySelector('input');
    // the store's own name element (storage .s-rdo-name, colour .s-color-name, Care+ .s-option-name); the device name
    // is the first text of .s-rdo-text (followed by '15.64 cm display', reward text and price)
    const nameEl = w.querySelector('.s-rdo-name, .s-color-name, .s-option-name');
    const rdo = w.querySelector('.s-rdo-text');
    const own = rdo ? [...rdo.childNodes].filter(n => n.nodeType === 3).map(n => n.textContent).join(' ').trim() : '';
    const name = (nameEl ? (nameEl.innerText || nameEl.textContent) : own) ||
                 ((w.innerText || w.textContent || '').split('\n').map(s => s.trim()).filter(Boolean)[0] || '');
    opts.push({name: name.replace(/\s+/g, ' ').trim(),
               checked: w.classList.contains('is-checked') || !!(inp && inp.checked)
                        || !!(lab && lab.getAttribute('aria-select') === 'true'),
               disabled: w.classList.contains('is-disabled') || !!(inp && inp.disabled),
               out_of_stock: w.classList.contains('is-out-stock'),
               label: lab || w, wrap: w});
  });
  out.sections.push({title: title, opts: opts});
});
const trade = document.querySelector('.s-option-trade');
if (trade && vis(trade)) {
  const no = trade.querySelector('a.js-no-tradein') ||
             [...trade.querySelectorAll('a,button')].find(a => /^no,? thanks/i.test(txt(a)));
  out.trade = {no: no || null, no_selected: !!(no && no.classList.contains('is-selected')),
               yes_selected: !!trade.querySelector('.js-tradein-btn.is-selected')};
}
const care = document.querySelector('.s-option-care');
if (care && vis(care)) {
  let lab = care.querySelector('label.js-care-pop');
  if (!lab) lab = [...care.querySelectorAll('label')].find(l => /^no,? thanks/i.test(txt(l))) || null;
  const w = lab ? lab.closest('.hubble-pd-radio') : null;
  out.care = {no: lab, no_selected: !!((w && w.classList.contains('is-checked')) ||
                                        (lab && lab.getAttribute('aria-select') === 'true'))};
}
const ctas = [...document.querySelectorAll('a.add-to-cart-btn, a.price-bar-cart-btn')];
const cta = ctas.find(vis) || ctas[0] || null;
if (cta) out.cta = {el: cta, text: txt(cta), model_code: cta.getAttribute('data-modelcode') || '',
                    display: cta.getAttribute('data-modeldisplay') || '', price: cta.getAttribute('data-discountprice') || cta.getAttribute('data-modelprice') || '',
                    mrp: cta.getAttribute('data-modelprice') || ''};
document.querySelectorAll('.js-select-msg').forEach(m => { if (vis(m) && txt(m)) out.msgs.push(txt(m)); });
const dd = document.querySelector('.s-service-delivery-desc');
if (dd && vis(dd)) out.delivery = txt(dd).replace(/\s*Close layer\s*$/i, '');
const de = document.querySelector('.s-service-delivery-detail .red-s-text-error');
if (de) out.delivery_error = txt(de);
return out;
"""

READ_CART_JS = r"""
const txt = e => (e ? (e.innerText || e.textContent || '') : '').replace(/\s+/g, ' ').trim();
const lines = [...document.querySelectorAll('.cart-item')].filter(c => c.querySelector('.cart-item__name'));
const body = txt(document.body);
const head = (body.match(/You have \d+ items? in your cart/i) || [''])[0];
return {empty: /your cart is empty/i.test(body), header: head,
        lines: lines.map(c => ({
          title: txt(c.querySelector('.cart-item__name')),
          options: [...c.querySelectorAll('.cart-item__options')].map(txt).join('').replace(/\s*,\s*/g, ', '),
          sku: txt(c.querySelector('.cart-item__sku-show')) || c.getAttribute('data-modelcode') || '',
          price: txt(c.querySelector('.price__current')),
          stock: [...c.querySelectorAll('.cart-item__stock')].map(txt).filter(Boolean).join(' '),
          unit: c.getAttribute('data-modelunit') || '1',
          remove: c.querySelector('button.cart-item__remove--btn'),
          more: c.querySelector('button.btn-buy-one-more')}))};
"""

# 'Continue to checkout' (seen: button.order-summary__btn, plus a sticky copy 'order-summary__btn sticky-cta-enabled',
# data-an-tr="cart-to-checkout"). Text first; the class / attribute only as a second way to find the same button.
CHECKOUT_BTN_JS = r"""
const txt = b => (b.innerText || b.textContent || '').replace(/\s+/g, ' ').trim();
const vis = b => b.getClientRects().length > 0 && getComputedStyle(b).visibility !== 'hidden' && !b.disabled;
const byText = [...document.querySelectorAll('button, a, [role=button]')].filter(b => /^continue to checkout$/i.test(txt(b)));
const bySel = [...document.querySelectorAll('button.order-summary__btn, [data-an-tr="cart-to-checkout"]')]
                .filter(b => !byText.includes(b) && /check ?out/i.test(txt(b)));
return [...byText, ...bySel].find(vis) || null;
"""

CART_STATE_JS = r"""
const txt = e => (e ? (e.innerText || e.textContent || '') : '').replace(/\s+/g, ' ').trim();
return {lines: document.querySelectorAll('.cart-item').length,
        header: (txt(document.body).match(/You have \d+ items? in your cart/i) || [''])[0],
        buttons: [...document.querySelectorAll('button, a')].filter(b => /check ?out/i.test(b.textContent || ''))
                   .map(b => txt(b).slice(0, 40) + (b.getClientRects().length ? '' : ' (hidden)') + (b.disabled ? ' (disabled)' : ''))
                   .slice(0, 6),
        words: txt(document.querySelector('main') || document.body).slice(0, 300)};
"""

CART_COUNT_JS = r"""
const g = document.querySelector('.gnb-cart-count');
if (g) { const m = (g.innerText || g.textContent || '').match(/(\d+)\s*$/); if (m) return +m[1]; }
const b = document.querySelector('.mini-cart__trigger');
if (b) { const m = (b.innerText || b.textContent || '').match(/with (\d+) items?/i); if (m) return +m[1]; }
return null;
"""


def _norm(s: Any) -> str:
    return re.sub(r"\s+", " ", str(s or "").replace("｜", "|")).strip().lower()


def _gb(s: Any) -> List[int]:
    """'256 GB | 12 GB' -> [256, 12]; '1 TB' -> [1024]."""
    out = []
    for n, unit in re.findall(r"(\d+)\s*(gb|tb)", _norm(s)):
        out.append(int(n) * (1024 if unit == "tb" else 1))
    return out


@register
class SamsungAdapter(BrandAdapter):
    key = "samsung"
    name = "Samsung"
    home = "https://www.samsung.com/in/"
    cart_url = CART_URL
    # The store OFFERS 'Guest checkout' (seen 18 Dec) but it asks for an email + address that a run must not invent;
    # this adapter stops at that page with NEEDS_ACCOUNT. The flag reports what the store offers.
    guest_checkout = True
    # 27 Dec 2026 (fix FA-8): "each profile's own saved address" = the address the signed-in account has selected
    own_address_ok = True
    gst_supported: Optional[bool] = None   # buy page advertises "Save 18% with GST Invoice"; the field itself not seen
    # guest payment step, 19 Dec 2026 (read only): read_payment_methods() refreshes this per run
    payment_methods_seen: tuple = ("Credit Card", "Debit Card", "Credit Card EMI", "Wallets", "Net Banking", "UPI",
                                   "NEFT/RTGS")

    def __init__(self, driver, log=lambda m, lvl="INFO": None, request=None):
        super().__init__(driver, log, request)
        self.wait_s = float(self.req.get("wait_s", 15))
        self._model_code = ""
        self._kept_skus: List[str] = []   # model codes clean_cart left in the cart (one line each)
        self._product_url = ""            # the buying tool open_product reached
        self._wanted: Dict[str, Any] = {}  # the last variant choose_variant applied
        self._cod_words = ""               # Samsung's COD sentence from the PIN check
        self._contact: Dict[str, str] = {}  # the guest contact continue_as_guest typed (billing copy for a GSTIN)
        self._chosen_method = ""           # the payment panel select_payment opened
        self._signed_in = False            # sign_in_check saw the signed-in checkout (23 Dec 2026)
        self.order_code = ""               # the checkout's code read on the payment step (becomes the order number)

    # --- small helpers ------------------------------------------------------------------------------------------
    def _js(self, script: str, *args):
        return self.d.execute_script(script, *args)

    def _wait(self, cond, timeout: Optional[float] = None, every: float = 0.25):
        end = time.time() + (self.wait_s if timeout is None else timeout)
        while True:
            try:
                v = cond()
                if v:
                    return v
            except Exception:  # noqa: BLE001
                pass
            if time.time() >= end:
                return None
            time.sleep(every)

    def _words(self, n: int = 400) -> str:
        return re.sub(r"\s+", " ", self.body_text())[:n]

    def _click(self, el, what: str = "") -> None:
        label = re.sub(r"\s+", " ", (el.text or el.get_attribute("aria-label") or "")).strip()
        if label and NEVER_PRESS_RX.search(label) and not re.match(r"^no,? thanks$", label, re.I):
            raise RuntimeError(f"refused to press '{label}' ({what})")
        try:
            self._js("arguments[0].scrollIntoView({block:'center'})", el)
            el.click()
        except Exception:  # noqa: BLE001  (sticky bars / overlays: same element, script click)
            self._js("arguments[0].click()", el)

    def _bot_wall(self, step: str) -> Optional[StepResult]:
        head = (self.d.title or "") + " " + self._words(1500)
        m = BOT_RX.search(head)
        if m:
            return self.result(step, FAILED, "Samsung showed a bot check / block page: stopped (never worked around).",
                               store_words=self._words(300), bot_check=True)
        return None

    def _close_cookie_bar(self) -> str:
        """'Samsung and Cookies' bar: no reject offered, so press the close (X) only; never 'Accept'."""
        bar = self._js("const b=document.querySelector('.cookie-bar');"
                       "return b && b.getClientRects().length && getComputedStyle(b).display!=='none' ? b : null")
        if not bar:
            return "none"
        try:
            x = bar.find_element("css selector", "button.cookie-bar__close")
            self._js("arguments[0].click()", x)
        except Exception:  # noqa: BLE001
            return "no close button"
        gone = self._wait(lambda: not self._js(
            "const b=document.querySelector('.cookie-bar');"
            "return !!(b && b.getClientRects().length && getComputedStyle(b).display!=='none')"), timeout=3)
        return "closed" if gone else "still shown"

    def _tool(self) -> Dict[str, Any]:
        return self._js(READ_TOOL_JS) or {}

    @staticmethod
    def _chosen(t: Dict[str, Any]) -> Dict[str, str]:
        """Device / Storage / Colour as the page shows them selected (Exchange and Care+ are reported separately)."""
        return {s["title"]: next((o["name"] for o in s["opts"] if o["checked"]), "") for s in t.get("sections", [])
                if s.get("opts") and not re.search(r"care|exchange|trade", s.get("title", ""), re.I)}

    def _on_buy_tool(self) -> bool:
        t = self._tool()
        return bool(t.get("cta")) and bool(t.get("sections"))

    def _renewed_allowed(self, wanted: Optional[Dict[str, Any]] = None) -> bool:
        src = dict(self.req)
        src.update(wanted or {})
        if src.get("allow_renewed") or src.get("allow_refurbished"):
            return True
        return bool(RENEWED_RX.search(str(src.get("condition", ""))))

    def _renewed_evidence(self) -> str:
        """Why this page is a Certified Re-Newed (refurbished) listing, or '' when it is not."""
        url = self.d.current_url or ""
        if RENEWED_RX.search(url):
            return f"URL says '{RENEWED_RX.search(url).group(0)}'"
        heads = self._js(r"""
          const t=[document.title, (document.querySelector('meta[property="og:title"]')||{}).content||''];
          document.querySelectorAll('h1, .pdd39-anchor-nav__headline, .hubble-price-bar__detail-title, .s-pd-title')
            .forEach(e => t.push((e.innerText||e.textContent||'').trim()));
          const codes=[...document.querySelectorAll('a.anchorBtn, a.add-to-cart-btn, [data-modelcode]')].slice(0,6)
            .map(e=>e.getAttribute('data-modelcode')||'');
          return {t: t.join(' | '), codes: codes};""") or {}
        m = RENEWED_RX.search(heads.get("t", ""))
        if m:
            return f"page title/heading says '{m.group(0)}'"
        for c in heads.get("codes", []):
            if c and RENEWED_CODE_RX.search(c):
                return f"model code {c} (SM5... = Certified Re-Newed)"
        return ""

    def _refuse_renewed(self, step: str, why: str) -> StepResult:
        return self.result(step, FAILED, "This is a Samsung Certified Re-Newed (refurbished) phone and the request did "
                           f"not ask for one ({why}). Refused: choose a new phone listing.",
                           store_words=(self.d.title or "")[:120], refused="renewed")

    def _cart_count(self) -> Optional[int]:
        try:
            return self._js(CART_COUNT_JS)
        except Exception:  # noqa: BLE001
            return None

    def header_sign_in_state(self) -> str:
        """'guest' / 'signed_in' from Samsung's own markers, else 'unknown'.
        Guest (seen 19 Dec): www.samsung.com visible 'Log-In/Sign-Up' (.loginBtn) with the signed-in menu hidden;
        shop.samsung.com button 'My Profile' class 'profile-header-menu__trigger--guest'; checkout pages: link 'Sign in &
        Earn N Samsung Rewards points' (a.sign-in-hyperlink).
        Signed in (seen 23 Dec 2026, profiles 1-3): www.samsung.com '.loginBtn' hidden, 'Log Out' (.logoutBtn) and
        '.js-user-name' shown; shop.samsung.com 'My Profile' class 'profile-header-menu__trigger--signed-in'; checkout pages
        (no header menu): no sign-in link and the order summary says "Thanks for being a Base tier Samsung Rewards member"."""
        return self._js(r"""
          const v=e=>!!e && e.getClientRects().length>0 && getComputedStyle(e).visibility!=='hidden';
          if (document.querySelector('.profile-header-menu__trigger--guest')) return 'guest';
          // checkout pages (no profile button): 'Sign in & Earn N Samsung Rewards points' link (a.sign-in-hyperlink)
          if ([...document.querySelectorAll('a.sign-in-hyperlink')].some(v)) return 'guest';
          const login=[...document.querySelectorAll('.loginBtn, [aria-label="Log-In/Sign-Up"]')].some(v);
          const logout=[...document.querySelectorAll('.logoutBtn')].some(v);
          if (login && !logout) return 'guest';
          if (document.querySelector('.profile-header-menu__trigger--signed-in')) return 'signed_in';
          if (logout && !login) return 'signed_in';
          const t=(document.body && document.body.innerText) || '';
          if (/thanks for being an? [\w ]{0,30}samsung rewards member/i.test(t)) return 'signed_in';
          return 'unknown';""") or "unknown"

    def privacy_layer_shown(self) -> bool:
        """Seen 23 Dec 2026 on www.samsung.com (signed-in profile 1, once per session): layer 'Privacy Policy' with
        [ ] "I have read and agree to the Samsung.com Privacy Policy" (required: "Tick this box to proceed to Samsung.com"),
        [ ] "By ticking this box, I accept Samsung Service Updates ... special offers, events and newsletters", 'PROCEED TO
        SAMSUNG.COM' / 'LEAVE PAGE' / X. Never ticked or answered by a run (a consent is the account holder's). Samsung's
        own script for site 'in' only hides the layer on LEAVE / X (sign-out on those is for site 'es' only); the buying
        tool still works under it. Reported so the person can answer it once in the profile window."""
        try:
            return bool(self._js("const l=document.querySelector('#layerPrivacy, #layerPrivacyGPV2');"
                                 "return !!(l && l.classList.contains('show') && l.getClientRects().length)"))
        except Exception:  # noqa: BLE001
            return False

    # --- steps --------------------------------------------------------------------------------------------------
    def open_product(self, url: str) -> StepResult:
        step = "open_product"
        if not re.match(r"^https://(www|shop)\.samsung\.com/in/", url or "") and not self.req.get("allow_any_host"):
            return self.result(step, FAILED, f"Not a Samsung India link: {url!r}")
        self.d.get(url)
        self._wait(lambda: self._js("return document.readyState") == "complete")
        self._wait(lambda: self._on_buy_tool() or self._js("return !!document.querySelector('a.anchorBtn')")
                   or ERROR_PAGE_RX.search(self.body_text()), timeout=self.wait_s)
        bot = self._bot_wall(step)
        if bot:
            return bot
        cookie = self._close_cookie_bar()
        if ERROR_PAGE_RX.search(self.body_text()):
            return self.result(step, PAGE_CHANGED, "Samsung says this page does not exist.", store_words=self._words(200))
        why = self._renewed_evidence()
        if why and not self._renewed_allowed():
            return self._refuse_renewed(step, why)
        if not self._on_buy_tool():
            # marketing page: follow its 'Buy' / 'BUY NOW' link to the buying tool (it carries ?modelCode=...)
            link = self._js(r"""
              const v=e=>e.getClientRects().length>0;
              const a=[...document.querySelectorAll('a.anchorBtn, a')].find(a=>v(a) &&
                 /^(buy|buy now)$/i.test((a.innerText||'').trim()) && /\/buy\//.test(a.getAttribute('href')||''));
              return a ? a.getAttribute('href') : null;""")
            if not link:
                return self.result(step, PAGE_CHANGED, "No Samsung buying tool and no 'Buy' link on this page.",
                                   store_words=self._words(200))
            self.d.get(urljoin(self.d.current_url, link))
            self._wait(lambda: self._js("return document.readyState") == "complete")
            self._wait(self._on_buy_tool)
            bot = self._bot_wall(step)
            if bot:
                return bot
            self._close_cookie_bar()
            why = self._renewed_evidence()
            if why and not self._renewed_allowed():
                return self._refuse_renewed(step, why)
        t = self._tool()
        if not (t.get("cta") and t.get("sections")):
            return self.result(step, PAGE_CHANGED, "The buying tool (Device / Storage / Colour + 'Buy now') was not found.",
                               store_words=self._words(200))
        cta = t["cta"]
        self._model_code = cta.get("model_code", "")
        self._product_url = self.d.current_url
        chosen = self._chosen(t)
        privacy = self.privacy_layer_shown()
        if privacy:
            self.log(f"[{self.name}] Samsung shows its 'Privacy Policy' consent layer on this profile; the run does not "
                     "answer it (the account holder ticks it once in the profile window).", "WARNING")
        return self.result(step, OK, f"Buying tool open: {cta.get('display') or ''} {self._model_code}".strip(),
                           url=self.d.current_url, model_code=self._model_code, title=cta.get("display", ""),
                           price=cta.get("price", ""), chosen=chosen, button=cta.get("text", ""), cookie_bar=cookie,
                           privacy_consent_asked=privacy)

    def _section(self, t: Dict[str, Any], rx: str) -> Optional[Dict[str, Any]]:
        return next((s for s in t.get("sections", []) if re.search(rx, s.get("title", ""), re.I) and s.get("opts")), None)

    @staticmethod
    def _match(kind: str, want: str, opts: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        w = _norm(want)
        if kind == "Storage":
            nums = _gb(want)
            if not nums:
                return []
            return [o for o in opts if all(n in _gb(o["name"]) for n in nums)]
        exact = [o for o in opts if _norm(o["name"]) == w]
        if exact:
            return exact
        if kind == "Colour":   # 'Charcoal' -> 'Awesome Charcoal'
            return [o for o in opts if re.search(r"\b" + re.escape(w) + r"\b", _norm(o["name"]))]
        return []               # Device: exact only ('Galaxy S25' must not pick 'Galaxy S25 FE')

    def _decline_addons(self) -> List[str]:
        """Exchange -> 'No, thanks'; Samsung Care+ -> 'No, thanks'. Returns problems (empty = both declined)."""
        problems = []
        for key, what in (("trade", "Exchange"), ("care", "Samsung Care+")):
            for attempt in range(3):          # the sections re-render after each choice: always read them fresh
                sec = self._tool().get(key)
                if not sec or sec.get("no_selected"):
                    break
                if sec.get("yes_selected"):
                    problems.append(f"{what} shows 'Yes, please' selected: not changed by the run")
                    break
                if not sec.get("no"):
                    problems.append(f"{what} 'No, thanks' not found")
                    break
                try:
                    self._click(sec["no"], f"{what} no")
                except StaleElementReferenceException:
                    continue
                if self._wait(lambda key=key: (self._tool().get(key) or {}).get("no_selected"), timeout=6):
                    break
            else:
                problems.append(f"{what} 'No, thanks' did not stay selected")
        return problems

    def choose_variant(self, wanted: Dict[str, Any]) -> StepResult:
        step = "choose_variant"
        wanted = dict(wanted or {})
        self._wanted = wanted
        why = self._renewed_evidence()
        if why and not self._renewed_allowed(wanted):
            return self._refuse_renewed(step, why)
        t = self._tool()
        if not t.get("sections"):
            return self.result(step, PAGE_CHANGED, "Not on a Samsung buying tool.")
        storage = " ".join(str(x) for x in (wanted.get("storage"), wanted.get("ram")) if x)
        plan = [("Device", r"^device$", wanted.get("model") or wanted.get("device")),
                ("Storage", r"storage|memory", storage),
                ("Colour", r"^colou?r$", wanted.get("colour") or wanted.get("color"))]
        for kind, rx, want in plan:
            if not want:
                continue
            sec = self._section(self._tool(), rx)
            if not sec:
                return self.result(step, PAGE_CHANGED, f"No '{kind}' choice on this Samsung page (wanted {want!r}).")
            hits = self._match(kind, str(want), sec["opts"])
            offered = ", ".join(o["name"] for o in sec["opts"])
            if not hits:
                return self.result(step, STORE_REFUSED, f"{kind} {want!r} is not offered here.",
                                   store_words=f"{kind}: {offered}", offered=offered)
            pick = next((o for o in hits if o["checked"]), None) or next((o for o in hits if not o["disabled"]), None)
            if not pick:
                return self.result(step, STORE_REFUSED, f"{kind} {hits[0]['name']!r} is shown as unavailable"
                                   f"{' (out of stock)' if hits[0]['out_of_stock'] else ''}.",
                                   store_words=f"{kind}: {offered}")
            if not pick["checked"]:
                name = pick["name"]
                code_before = (self._tool().get("cta") or {}).get("model_code", "")
                try:
                    self._click(pick["label"], f"{kind} {name}")
                except StaleElementReferenceException:   # the section re-rendered: find the same option again
                    again = next((o for o in (self._section(self._tool(), rx) or {}).get("opts", [])
                                  if o["name"] == name), None)
                    if not again:
                        return self.result(step, PAGE_CHANGED, f"{kind} {name!r} vanished while choosing it.")
                    self._click(again["label"], f"{kind} {name}")

                def selected(rx=rx, name=name):
                    s = self._section(self._tool(), rx)
                    return s and any(o["checked"] and o["name"] == name for o in s["opts"])
                if not self._wait(selected, timeout=8):
                    return self.result(step, FAILED, f"Pressed {kind} {name!r} but the page did not select it.")
                # seen 18 Dec: the tick moves first, the Buy button (model code, 'Buy now' / 'Get stock alert') a moment
                # later; read stock only after the button carries the new variant's code
                self._wait(lambda cb=code_before: (self._tool().get("cta") or {}).get("model_code", "") != cb,
                           timeout=min(8.0, self.wait_s))
        problems = self._decline_addons()
        if problems:
            return self.result(step, PAGE_CHANGED, "; ".join(problems))
        t = self._tool()
        cta = t.get("cta") or {}
        chosen = self._chosen(t)
        self._model_code = cta.get("model_code") or self._model_code
        if re.search(r"stock alert|notify", cta.get("text", ""), re.I):
            return self.result(step, STORE_REFUSED, "This variant is out of stock on Samsung.com.",
                               store_words=cta.get("text", ""), chosen=chosen, model_code=self._model_code)
        return self.result(step, OK, ", ".join(v for v in chosen.values() if v) + " (Exchange: No, thanks; Care+: No, thanks)",
                           chosen=chosen, model_code=self._model_code, price=cta.get("price", ""),
                           button=cta.get("text", ""))

    def set_pincode(self, pincode: str) -> StepResult:
        step = "set_pincode"
        pin = re.sub(r"\D", "", str(pincode or ""))
        if len(pin) != 6:
            return self.result(step, FAILED, f"PIN code must be 6 digits, got {pincode!r}.")
        box = self._js("return document.querySelector('#deliveryPinCode, .s-service-delivery-detail input[type=text]')")
        if not box:
            return self.result(step, PAGE_CHANGED, "No 'Enter PIN Code' box (Samsung hides Delivery Details when the "
                               "variant is out of stock).")
        self._js("arguments[0].scrollIntoView({block:'center'}); arguments[0].focus();"
                 "arguments[0].value=''; arguments[0].dispatchEvent(new Event('input',{bubbles:true}));", box)
        try:
            box.send_keys(pin)
        except Exception:  # noqa: BLE001  (the floating label covers the box: click it first)
            lab = self._js("return document.querySelector('label[for=deliveryPinCode]')")
            if lab:
                self._js("arguments[0].click()", lab)
            box.send_keys(pin)
        if (box.get_attribute("value") or "") != pin:
            return self.result(step, FAILED, "The PIN code did not stay in the box.")
        go = self._js("return document.querySelector('.s-service-delivery-detail button.s-btn-search')")
        if not go:
            return self.result(step, PAGE_CHANGED, "PIN 'Search' button not found.")
        self._js("arguments[0].click()", go)
        time.sleep(min(1.5, self.wait_s / 4))
        res = self._wait(lambda: (lambda t: t if (t.get("delivery") or t.get("delivery_error")) else None)(self._tool()))
        if not res:
            return self.result(step, FAILED, "No delivery answer after the PIN check.")
        if res.get("delivery_error"):
            return self.result(step, STORE_REFUSED, f"Samsung does not deliver this phone to {pin}.",
                               store_words=res["delivery_error"])
        m = re.search(r"cash on delivery is not available[^.]*\.?", res["delivery"], re.I)
        if m:
            self._cod_words = m.group(0)
        return self.result(step, OK, f"Delivery to {pin}: {res['delivery'][:80]}", store_words=res["delivery"],
                           pincode=pin, cod_available=not re.search(r"cash on delivery is not available", res["delivery"], re.I))

    def add_to_cart(self) -> StepResult:
        step = "add_to_cart"
        why = self._renewed_evidence()
        if why and not self._renewed_allowed():
            return self._refuse_renewed(step, why)
        if not self._on_buy_tool() and self._product_url:
            # base.run_checkout opens the cart before adding (to clean it): come back to the buying tool and
            # re-apply the requested variant before pressing 'Buy now'
            self.d.get(self._product_url)
            self._wait(self._on_buy_tool)
            self._close_cookie_bar()
            if self._wanted:
                r = self.choose_variant(self._wanted)
                if not r.ok:
                    return self.result(step, r.state, f"Back on the product page: {r.detail}", r.store_words, **r.data)
        if not self._on_buy_tool():
            return self.result(step, PAGE_CHANGED, "Not on a Samsung buying tool ('Buy now' not found).")
        problems = self._decline_addons()
        if problems:
            return self.result(step, PAGE_CHANGED, "; ".join(problems))
        cta = self._tool().get("cta") or {}
        text = cta.get("text", "")
        if re.search(r"stock alert|notify|out of stock", text, re.I):
            return self.result(step, STORE_REFUSED, "This variant is out of stock on Samsung.com.", store_words=text)
        # 29 Dec 2026 (live, Galaxy A17 buy page): Samsung renamed the same button (a.add-to-cart-btn /
        # a.price-bar-cart-btn, the only elements read as `cta`) to 'Continue'; it adds the phone once Exchange is
        # answered ('No, thanks', done above). Any other wording still stops the run.
        if not re.search(r"^(buy now|add to cart|buy|continue)$", text.strip(), re.I):
            return self.result(step, PAGE_CHANGED, f"Unexpected buy button text {text!r}.")
        before = self._cart_count() or 0
        self._model_code = cta.get("model_code") or self._model_code
        if self._model_code and _norm(self._model_code) in [_norm(k) for k in self._kept_skus]:
            # seen 18 Dec: 'Buy now' for a phone already in the cart adds a SECOND line (one line per unit)
            return self.result(step, OK, f"Already in the cart ({self._model_code}, kept by clean_cart): not added again.",
                               cart_count=before, model_code=self._model_code, already_in_cart=True)
        self._click(cta["el"], "buy now")

        def landed():
            if "shop.samsung.com/in/cart" in (self.d.current_url or ""):
                return "cart"
            n = self._cart_count()
            if n is not None and n > before:
                return "count"
            if self._tool().get("msgs"):
                return "msgs"
            return None
        how = self._wait(landed)
        msgs = self._tool().get("msgs") or [] if how != "cart" else []
        if how == "msgs" or (not how and msgs):
            return self.result(step, FAILED, "Samsung did not add the phone: a choice is missing.",
                               store_words=" | ".join(msgs))
        if not how:
            return self.result(step, FAILED, "Pressed 'Buy now' but the cart count did not change.")
        addons = bool(self._js("const a=document.querySelector('a.addon-continue-btn');"
                               "return !!(a && a.getClientRects().length)"))
        return self.result(step, OK, f"In the cart ({self._model_code})" +
                           ("; 'Amazing Additions' shown, nothing added" if addons else ""),
                           cart_count=self._cart_count(), model_code=self._model_code, addons_offered=addons)

    def _read_cart(self) -> Dict[str, Any]:
        return self._js(READ_CART_JS) or {"lines": [], "empty": False, "header": ""}

    @staticmethod
    def _public_lines(lines: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        return [{k: v for k, v in ln.items() if k not in ("remove", "more")} for ln in lines]

    def open_cart(self) -> StepResult:
        step = "open_cart"
        if not (self.d.current_url or "").startswith(self.cart_url):
            self.d.get(self.cart_url)
        c = self._wait(lambda: (lambda r: r if (r["lines"] or r["empty"]) else None)(self._read_cart()))
        bot = self._bot_wall(step)
        if bot:
            return bot
        if c and c["lines"]:
            # app run 19 Dec 00:47 (background window): the lines were drawn before the 'You have N item(s)' header and
            # the order summary with 'Continue to checkout'. Give the rest of the cart a moment to draw (not fatal).
            if self._wait(lambda: self._read_cart()["header"] and self._js(CHECKOUT_BTN_JS), timeout=min(10.0, self.wait_s)):
                c = self._read_cart()
        if not c:
            return self.result(step, PAGE_CHANGED, "Samsung cart page did not show items or 'Your cart is empty'.",
                               store_words=self._words(200))
        lines = self._public_lines(c["lines"])
        units: Dict[str, int] = {}
        for ln in lines:
            units[ln["sku"]] = units.get(ln["sku"], 0) + int(ln.get("unit") or 1)
        return self.result(step, OK, c.get("header") or ("Cart is empty" if c["empty"] else f"{len(lines)} line(s)"),
                           items=lines, lines=len(lines), units=units, empty=bool(c["empty"] and not lines))

    def _line_matches(self, ln: Dict[str, Any], keep: str) -> bool:
        k = _norm(keep)
        sku = _norm(ln.get("sku"))
        if sku and sku in k:
            return True
        # cart says 'Galaxy A37 5G (8 GB Memory)'; the search reader's title drops that suffix (RAM is in the options)
        name = re.sub(r"\s*\(\d+\s*gb memory\)", "", _norm(ln.get("title"))).strip()
        m = re.search(re.escape(name) + r"(?P<after>.{0,8})", k)
        if not name or not m:
            return False
        if re.match(r"^\s*(?:\+|(?:plus|ultra|fe|edge|flip|fold|lite)\b)", m.group("after")):
            return False                     # 'Galaxy S25' line must not stand for 'Galaxy S25 Ultra'
        want_gb = _gb(k)
        if want_gb and not all(n in want_gb for n in _gb(ln.get("options"))):
            return False                     # e.g. keep '256 GB' but the line is '128 GB 12 GB'
        colour = _norm((ln.get("options") or "").split(",")[0])
        return not colour or colour in k or not re.search(r"\(|colou?r|,", keep or "")

    def _remove_line(self, line: Dict[str, Any]) -> Optional[str]:
        """Bin -> "Remove item?" -> Yes. Returns an error text, or None when the line count went down."""
        before = len(self._read_cart()["lines"])
        if not line.get("remove"):
            return "no Remove button on the line"
        self._js("arguments[0].scrollIntoView({block:'center'}); arguments[0].click()", line["remove"])
        yes = self._wait(lambda: self._js(r"""
            const m=[...document.querySelectorAll('app-cart-item-remove-modal, [role=dialog]')]
              .find(d=>/remove item\?/i.test(d.innerText||d.textContent||''));
            return m ? [...m.querySelectorAll('button')].find(b=>/^\s*yes\s*$/i.test(b.innerText||b.textContent||''))
                     : null;"""), timeout=6)
        if not yes:
            return "the 'Remove item?' question did not appear"
        self._js("arguments[0].click()", yes)
        if not self._wait(lambda: len(self._read_cart()["lines"]) < before, timeout=10):
            return "the line did not go away after 'Yes'"
        return None

    def clean_cart(self, keep_title: str) -> StepResult:
        """Removes every line that is not `keep_title`, and extra copies of it (Samsung keeps one line per unit), so the cart
        ends empty or with exactly one line of the wanted phone. add_to_cart then does not press 'Buy now' again for that
        model code (seen 18 Dec: a second 'Buy now' adds a second line); set_quantity adds the other units."""
        step = "clean_cart"
        if not (self.d.current_url or "").startswith(self.cart_url):
            r = self.open_cart()
            if not r.ok:
                return self.result(step, r.state, r.detail, r.store_words)
        removed, kept = [], []
        for _ in range(40):
            lines = self._read_cart()["lines"]
            keep_lines = [ln for ln in lines if keep_title and self._line_matches(ln, keep_title)]
            drop = [ln for ln in lines if ln not in keep_lines] + keep_lines[1:]
            if not drop:
                kept = self._public_lines(keep_lines)
                break
            target = drop[-1]
            err = self._remove_line(target)
            if err:
                return self.result(step, FAILED, f"Could not remove {target['title']} ({target['options']}): {err}.",
                                   removed=removed)
            removed.append(f"{target['title']} ({target['options']})")
        else:
            return self.result(step, FAILED, "Cart cleaning did not finish after 40 removals.", removed=removed)
        self._kept_skus = [k["sku"] for k in kept if k.get("sku")]
        return self.result(step, OK, f"Removed {len(removed)} line(s); kept {len(kept)}.", removed=removed, kept=kept)

    def set_quantity(self, quantity: int) -> StepResult:
        """No quantity box on Samsung: one cart line per unit. 'Buy One More' adds a line, Remove takes one away."""
        step = "set_quantity"
        q = int(quantity or 0)
        if q < 1:
            return self.result(step, FAILED, f"Quantity must be at least 1, got {quantity!r}.")
        if not (self.d.current_url or "").startswith(self.cart_url):
            r = self.open_cart()
            if not r.ok:
                return self.result(step, r.state, r.detail, r.store_words)

        def mine():
            ls = self._read_cart()["lines"]
            code = _norm(self._model_code)
            sel = [ln for ln in ls if code and _norm(ln["sku"]) in code] if code else []
            return sel or ([ln for ln in ls if _norm(ln["sku"]) == _norm(ls[0]["sku"])] if ls else [])
        lines = mine()
        if not lines:
            return self.result(step, FAILED, "The phone is not in the Samsung cart.")
        for _ in range(q + 10):
            lines = mine()
            n = len(lines)
            if n == q:
                return self.result(step, OK, f"{q} unit(s) of {lines[0]['title']} ({lines[0]['options']}) in the cart "
                                   "(one line per unit).", units=q, sku=lines[0]["sku"])
            if n < q:
                more = lines[-1].get("more")
                if not more:
                    return self.result(step, PAGE_CHANGED, "'Buy One More' not found on the cart line.")
                self._js("arguments[0].scrollIntoView({block:'center'}); arguments[0].click()", more)
                if not self._wait(lambda n=n: len(mine()) > n, timeout=10):
                    words = self._js(r"""return [...document.querySelectorAll(
                        '[role=alert],[class*=error],[class*=toast],[class*=snack],[role=dialog]')]
                        .map(e=>(e.innerText||'').trim()).filter(Boolean).join(' | ')""")
                    return self.result(step, STORE_REFUSED, f"Samsung did not take unit {n + 1}.",
                                       store_words=(words or "")[:300], units=n)
            else:
                err = self._remove_line(lines[-1])
                if err:
                    return self.result(step, FAILED, f"Could not reduce to {q}: {err}.", units=n)
        return self.result(step, FAILED, f"Quantity did not reach {q}.")

    def start_checkout(self) -> StepResult:
        step = "start_checkout"
        if not (self.d.current_url or "").startswith(self.cart_url):
            r = self.open_cart()
            if not r.ok:
                return self.result(step, r.state, r.detail, r.store_words)
        c = self._read_cart()
        if not c["lines"]:
            return self.result(step, FAILED, "The Samsung cart is empty.")
        # the order summary can be drawn after the lines (app run 19 Dec 00:47): wait for the button; half way, scroll
        # to the bottom and back once in case the summary is drawn only when it comes into view
        tries = {"n": 0}

        def find_btn():
            tries["n"] += 1
            if tries["n"] == 12:
                self._js("window.scrollTo(0, document.body.scrollHeight)")
            elif tries["n"] == 16:
                self._js("window.scrollTo(0, 0)")
            return self._js(CHECKOUT_BTN_JS)
        btn = self._wait(find_btn)
        if not btn:
            st = self._js(CART_STATE_JS) or {}
            return self.result(step, PAGE_CHANGED, f"'Continue to checkout' not found on the cart after {self.wait_s:.0f} s "
                               f"({st.get('lines', 0)} line(s); header {st.get('header') or 'not drawn'}; checkout-like "
                               f"buttons: {st.get('buttons') or 'none'}).", store_words=st.get("words", ""),
                               lines=st.get("lines", 0), buttons=st.get("buttons", []), url=self.d.current_url)
        moved = lambda: re.search(r"/checkout|guestlogin|account\.samsung\.com", self.d.current_url or "")  # noqa: E731
        for attempt in range(2):   # a click before the page is fully live can do nothing: press once more
            self._js("arguments[0].scrollIntoView({block:'center'}); arguments[0].click()", btn)  # sticky box: script click
            if self._wait(moved, timeout=self.wait_s if attempt else min(8.0, self.wait_s)):
                break
            btn = self._js(CHECKOUT_BTN_JS) or btn
        else:
            return self.result(step, FAILED, "Still on the cart after 'Continue to checkout' (pressed twice).",
                               store_words=self._words(200))
        bot = self._bot_wall(step)
        if bot:
            return bot
        return self.result(step, OK, f"Checkout opened: {self.d.current_url}", url=self.d.current_url)

    def sign_in_check(self) -> StepResult:
        step = "sign_in_check"
        url = self.d.current_url or ""
        # 23 Dec 2026: a signed-in profile goes from the cart straight to step 1 (no login-or-guest page); stop waiting for
        # the wall words as soon as the checkout page shows either sign-in state
        info = self._wait(lambda: self._js(r"""
            const t=(document.body.innerText||'');
            const login=/Login via Samsung account/i.test(t), guest=/Guest checkout|Checkout as Guest/i.test(t);
            if(!login && !guest) return /step=CHECKOUT_STEP_/.test(location.href) &&
                 ([...document.querySelectorAll('a.sign-in-hyperlink')].some(e=>e.getClientRects().length) ||
                  /thanks for being an? [\w ]{0,30}samsung rewards member/i.test(t)) ? {step: true} : null;
            const slot=document.querySelector('cx-page-slot.LeftContentSlot') || document.body;
            return {login, guest, words:(slot.innerText||'').replace(/\s+/g,' ').trim().slice(0,300)};"""),
            timeout=min(self.wait_s, 8))
        if info and info.get("step"):
            info = None
        url = self.d.current_url or ""
        if info or "guestlogin" in url or "account.samsung.com" in url:
            info = info or {"words": self._words(200), "guest": False, "login": True}
            return self.result(step, NEEDS_ACCOUNT, "Samsung asks for a Samsung account sign-in (or a guest email) "
                               "before the address step.", store_words=info["words"],
                               guest_checkout_offered=bool(info.get("guest")), url=url,
                               header=self.header_sign_in_state())
        header = self.header_sign_in_state() if re.search(self.STEP_RX, url) else "unknown"
        if header == "guest":
            # seen 19 Dec: after one 'Guest checkout' the same browser session goes from the cart straight to
            # /in/checkout/one?step=CHECKOUT_STEP_CONTACT_INFO (still a guest: 'My Profile' button has the --guest class)
            return self.result(step, NEEDS_ACCOUNT, "Not signed in: Samsung reopened the guest checkout chosen earlier in "
                               "this browser session.", store_words="1. Contact Details", guest_checkout_offered=True,
                               guest_session=True, url=url, header="guest")
        if header == "signed_in":
            # seen 23 Dec 2026 (profiles 1-3): 'Continue to checkout' opens /in/checkout/one?step=CHECKOUT_STEP_CONTACT_INFO
            # directly; no sign-in link, "Thanks for being a Base tier Samsung Rewards member", the contact pre-filled
            # from the account and, once the account has addresses, 'Saved address' / 'New address' + the saved list
            self._signed_in = True
            saved = self._address_form_settled() if self._checkout_step() == "CONTACT_INFO" else {}
            return self.result(step, OK, "Signed in to the Samsung account: checkout opened at "
                               f"{self._checkout_step() or 'its first step'}"
                               + (f" with {len(saved.get('items') or [])} saved address(es)." if saved.get("items")
                                  else "."), url=url, header="signed_in",
                               saved_addresses=[i["text"] for i in (saved.get("items") or [])])
        return self.result(step, UNSUPPORTED, "No Samsung sign-in wall on this page and no signed-in marker either "
                           "(unrecognised page).", url=url, header=header)

    # --- guest checkout (seen 19 Dec 2026 ~10:10, owner-approved contact + address; payment page read only) ---------
    # /in/guestlogin/checkout 'Guest checkout' -> /in/checkout/one?step=CHECKOUT_STEP_CONTACT_INFO:
    #   '1. Contact Details' First Name*, Last Name*, Mobile Number*, Alternate Number, Email Address*;
    #   'Delivery Address' Pincode* (fills the read-only City* / State*), Flat/House No*, Floor* (dropdown 'Ground Floor',
    #   '1st Floor' ... '100th Floor'), Street/Locality*, Landmark, 'Address Type*' Home (preset) / Work / Neighbour;
    #   'Billing Address' [x] Same as delivery address; [ ] Need a GSTIN Invoice (shows Legal Business Name + GST Number);
    #   button 'Continue to delivery options'
    # -> step=CHECKOUT_STEP_DELIVERY '2. Delivery Options': 'Priority Delivery: By Tomorrow' (preset) / 'Free Delivery: by
    #   Tuesday, Dec 22nd'; button 'Continue to payment'
    # -> step=CHECKOUT_STEP_PAYMENT '3. Payment' "How would you like to pay?": Credit Card, Debit Card, Credit Card EMI,
    #   Wallets, Net Banking, UPI, NEFT/RTGS (collapsed panels; their contents and any Pay button load only when a panel
    #   is opened - never opened by a probe). No Cash on Delivery for 110001.
    STEP_RX = r"step=CHECKOUT_STEP_(CONTACT_INFO|DELIVERY|PAYMENT)"
    STOP_RX = re.compile(r"\botp\b|one[- ]time password|verification code|captcha|verify you are (a )?human", re.I)
    FLOOR_WORDS = {"ground": 0, "first": 1, "second": 2, "third": 3, "fourth": 4, "fifth": 5, "sixth": 6, "seventh": 7,
                   "eighth": 8, "ninth": 9, "tenth": 10}
    PAY_TITLES = {  # request word -> panel title shown by Samsung
        "credit card": "Credit Card", "card": "Credit Card", "credit": "Credit Card", "debit card": "Debit Card",
        "debit": "Debit Card", "emi": "Credit Card EMI", "credit card emi": "Credit Card EMI", "wallet": "Wallets",
        "wallets": "Wallets", "net banking": "Net Banking", "netbanking": "Net Banking", "nb": "Net Banking",
        "upi": "UPI", "neft": "NEFT/RTGS", "rtgs": "NEFT/RTGS", "neft/rtgs": "NEFT/RTGS", "cards": "Credit Card",
        "credit cards": "Credit Card", "debit cards": "Debit Card", "net-banking": "Net Banking"}

    def _checkout_step(self) -> str:
        m = re.search(self.STEP_RX, self.d.current_url or "")
        return m.group(1) if m else ""

    def _stop_words(self) -> str:
        """An OTP / CAPTCHA request on a checkout page: the run stops there (never worked around)."""
        t = self._js("const m=document.querySelector('main')||document.body; return (m.innerText||'')") or ""
        m = self.STOP_RX.search(t)
        if not m:
            return ""
        i = max(0, m.start() - 80)
        return re.sub(r"\s+", " ", t[i:m.end() + 120]).strip()

    def _field(self, name: str):
        """The first enabled field of that name (the page also holds a hidden, disabled billing copy)."""
        return self._js("""const f=[...document.querySelectorAll('[name="'+arguments[0]+'"]')]
              .filter(e=>!e.disabled && e.getAttribute('aria-disabled')!=='true');
            return f.find(e=>e.getClientRects().length) || f[0] || null;""", name)

    def _type(self, name: str, value: str, el=None) -> Optional[str]:
        """Types one value into a checkout field and reads it back. Returns an error text or None."""
        el = el if el is not None else self._field(name)
        if el is None:
            return f"field '{name}' not found"
        if el.get_attribute("readonly") is not None:
            return f"field '{name}' is read-only"
        self._js("arguments[0].scrollIntoView({block:'center'}); arguments[0].focus(); arguments[0].value='';"
                 "arguments[0].dispatchEvent(new Event('input',{bubbles:true}));", el)
        el.send_keys(str(value))
        self._js("arguments[0].dispatchEvent(new Event('blur',{bubbles:true}))", el)
        got = el.get_attribute("value") or ""
        return None if got == str(value) else f"field '{name}' shows {got!r} instead of {str(value)!r}"

    def _errors_for(self, names) -> List[str]:
        """Error words under these fields only (an earlier, half-filled GST billing form can show its own errors)."""
        out = []
        for n in names:
            el = self._field(n)
            if el is None:
                continue
            t = self._js(r"""const f=arguments[0].closest('mat-form-field'); if(!f) return '';
                  return [...f.querySelectorAll('mat-error, .mat-mdc-form-field-error')].filter(e=>e.getClientRects().length)
                    .map(e=>(e.innerText||'').trim()).filter(Boolean).join(' ')""", el)
            if t:
                out.append(f"{n}: {t}")
        return out

    def _field_errors(self) -> List[str]:
        return self._js(r"""return [...document.querySelectorAll('mat-error, .mat-mdc-form-field-error, .error-message')]
              .filter(e=>e.getClientRects().length && (e.innerText||'').trim())
              .map(e=>(e.innerText||'').replace(/\s+/g,' ').trim()).slice(0,8)""") or []

    def _press_text(self, text: str):
        """Script-clicks the visible button with exactly this text (the chat bubble / sticky bars cover it)."""
        b = self._js(r"""return [...document.querySelectorAll('button')].find(b=>b.getClientRects().length && !b.disabled &&
              (b.innerText||b.textContent||'').replace(/\s+/g,' ').trim().toLowerCase()===arguments[0].toLowerCase())
              || null""", text)
        if b is None:
            return None
        # owner-approved 19 Dec: 'Guest checkout' and the two shipping 'Continue' buttons; Pay / Place order never
        if NEVER_PRESS_RX.search(text) and not re.match(r"^(guest checkout|continue to (delivery options|payment))$",
                                                        text, re.I):
            raise RuntimeError(f"refused to press '{text}'")
        self._js("arguments[0].scrollIntoView({block:'center'}); arguments[0].click()", b)
        return b

    def continue_as_guest(self, contact: Dict[str, Any]) -> StepResult:
        """'Guest checkout' on the login-or-guest page, then the '1. Contact Details' fields (owner-approved contact only).
        contact = {'name': 'First Last', 'email', 'mobile'}."""
        step = "continue_as_guest"
        c = dict(contact or {})
        parts = str(c.get("name") or "").split()
        mobile = re.sub(r"\D", "", str(c.get("mobile") or ""))[-10:]
        email = str(c.get("email") or "").strip()
        if len(parts) < 2:
            return self.result(step, FAILED, "Samsung needs a first and a last name (contact['name']).")
        if len(mobile) != 10 or not re.match(r"^[^@\s]+@[^@\s]+\.[^@\s]+$", email):
            return self.result(step, FAILED, "Contact needs a 10-digit mobile number and an email address.")
        if self._checkout_step() != "CONTACT_INFO":
            if self._press_text("Guest checkout") is None:
                return self.result(step, PAGE_CHANGED, "'Guest checkout' not found (expected on /in/guestlogin/checkout).",
                                   store_words=self._words(200))
            if not self._wait(lambda: self._checkout_step() == "CONTACT_INFO" and self._field("firstName")):
                words = self._stop_words()
                return self.result(step, FAILED if words else PAGE_CHANGED,
                                   "Samsung asked for an OTP / CAPTCHA: stopped." if words else
                                   "The contact form did not open after 'Guest checkout'.",
                                   store_words=words or self._words(200), url=self.d.current_url)
        for name, value in (("firstName", " ".join(parts[:-1])), ("lastName", parts[-1]), ("phone", mobile),
                            ("email", email)):
            err = self._type(name, value)
            if err:
                return self.result(step, PAGE_CHANGED, f"Contact details: {err}.")
        errs = self._errors_for(("firstName", "lastName", "phone", "email"))
        if errs:
            return self.result(step, STORE_REFUSED, "Samsung did not accept the contact details.",
                               store_words=" | ".join(errs))
        words = self._stop_words()
        if words:
            return self.result(step, FAILED, "Samsung asked for an OTP / CAPTCHA: stopped.", store_words=words)
        self._contact = {"firstName": " ".join(parts[:-1]), "lastName": parts[-1], "phone": mobile, "email": email}
        # 28 Dec 2026: the receiver's name is not put in the log line (logs are shared with the developer)
        return self.result(step, OK, "Guest checkout: contact details typed (name, mobile, email).", guest_checkout=True,
                           url=self.d.current_url)

    # 27 Dec 2026 (edge-case review R3-3, P0): a bare number before 'Floor' was read as the floor ("B-12 Floor 3" -> 12th
    # Floor, house line typed "B- 3"). A floor in the house line is now only an ordinal ('2nd Floor', 'Second Floor') or
    # 'Floor <n>' ('Floor 3' = 3rd); a bare '<n> Floor' is ambiguous and asks for the floor field instead.
    _FLOOR_WORD = r"ground|first|second|third|fourth|fifth|sixth|seventh|eighth|ninth|tenth"
    FLOOR_IN_LINE_RX = re.compile(r"(?<![\w/-])(?:(?P<ord>" + _FLOOR_WORD + r"|\d{1,3}(?:st|nd|rd|th))\s*(?:floor|flr)\b"
                                  r"|(?:floor|flr)\.?\s*(?:no\.?\s*)?(?P<num>\d{1,3}|ground)(?![\w/-]))", re.I)
    FLOOR_FIELD_RX = re.compile(r"^\s*(?:(?:floor|flr)\.?\s*(?:no\.?\s*)?)?(?P<n>\d{1,3}|" + _FLOOR_WORD +
                                r")(?:st|nd|rd|th)?\s*(?:floor|flr)?\.?\s*$", re.I)
    AMBIGUOUS_FLOOR_RX = re.compile(r"\b\d{1,3}\s*(?:floor|flr)\b", re.I)

    def _floor_label(self, word: str) -> str:
        w = re.sub(r"(st|nd|rd|th)$", "", word.lower()) if word[:1].isdigit() else word.lower()
        n = self.FLOOR_WORDS[w] if w in self.FLOOR_WORDS else int(w)
        return "Ground Floor" if n == 0 else \
            f"{n}{'th' if 10 <= n % 100 <= 20 else {1: 'st', 2: 'nd', 3: 'rd'}.get(n % 10, 'th')} Floor"

    def _floor_from(self, address: Dict[str, Any]):
        """('2nd Floor', 'Second Floor') from address['floor'] or the house line; (None, '') when no floor is given.
        The second value is the exact floor phrase of the house line (cut out of line 1), '' when it came from 'floor'."""
        src = str(address.get("floor") or "").strip()
        house = str(address.get("house") or address.get("line1") or "")
        if src:
            m = self.FLOOR_FIELD_RX.match(src)
            if m:
                return self._floor_label(m.group("n")), ""
        m = self.FLOOR_IN_LINE_RX.search(house)
        if m:
            return self._floor_label(m.group("ord") or m.group("num")), m.group(0)
        return None, ""

    def _choose_floor(self, label: str) -> Optional[str]:
        sel = self._field("floor")
        if sel is None:
            return "Floor dropdown not found"
        self._js("arguments[0].scrollIntoView({block:'center'}); arguments[0].click()", sel)
        opt = self._wait(lambda: self._js(r"""return [...document.querySelectorAll('mat-option')]
              .find(o=>(o.innerText||o.textContent||'').trim()===arguments[0]) || null""", label), timeout=6)
        if not opt:
            self._js("document.body.dispatchEvent(new KeyboardEvent('keydown',{key:'Escape',bubbles:true}))")
            return f"Floor option '{label}' not offered"
        self._js("arguments[0].click()", opt)
        if not self._wait(lambda: (self._field("floor").text or self._field("floor").get_attribute("textContent") or "")
                          .strip() == label, timeout=5):
            return f"Floor '{label}' did not stay selected"
        return None

    # --- signed-in address step (seen 23 Dec 2026, profiles 1-3, read + owner-approved address only) -------------------
    # Account with NO saved address: the same form as a guest, but First/Last Name and Mobile are pre-filled from the
    # account (profile 2: the account's own number), Email Address* empty, 'Save Shipping Address' pre-ticked; the
    # 'Saved address' / 'New address' radios exist but are hidden and disabled. After 'Continue to delivery options' the
    # address is in the account's address book (Saved Address page).
    # Account WITH saved addresses: 'Saved address' (preset) / 'New address' radios (input[name=addressOptionShipping],
    # values SAVED_ADDRESS / NEW_ADDRESS), then one radio per saved address (div.address-box > mat-radio-button, value =
    # Samsung's address id, preset on the first) whose label reads "TESTRAJ SINGH, 2nd Floor, AB-12C, Village Samplepur,
    # Samplepur Road, Testapuri New Delhi, Delhi - 110001 <email>, <mobile>", with an Edit link (a.actions__edit; never
    # pressed). The new-address fields are disabled until 'New address' is chosen.
    SAVED_JS = r"""
      const txt=e=>(e?(e.innerText||e.textContent||''):'').replace(/\s+/g,' ').trim();
      const opt=v=>document.querySelector('input[name=addressOptionShipping][value='+v+']');
      const s=opt('SAVED_ADDRESS'), n=opt('NEW_ADDRESS');
      const items=[...document.querySelectorAll('.address-box mat-radio-button input[type=radio]')]
        .filter(i=>i.name!=='addressOptionShipping' && i.name!=='checkoutAddressType')
        .map(i=>{const b=i.closest('mat-radio-button'); const l=b.querySelector('.address-content')||b.querySelector('label')||b;
                 return {value:i.value, text:txt(l), checked:!!i.checked, input:i};});
      return {saved: s ? {enabled: !s.disabled, checked: !!s.checked, el: s} : null,
              fresh: n ? {enabled: !n.disabled, checked: !!n.checked, el: n} : null, items: items};"""
    FLOOR_TOKEN_RX = FLOOR_IN_LINE_RX   # 27 Dec 2026 (R3-3): only real floor phrases are left out of the tokens

    def _saved_addresses(self) -> Dict[str, Any]:
        try:
            return self._js(self.SAVED_JS) or {}
        except Exception:  # noqa: BLE001
            return {}

    def _address_form_settled(self, timeout: Optional[float] = None) -> Dict[str, Any]:
        """Step 1 is drawn in two goes (23 Dec 2026, profile 2: the saved list came a moment after the page): wait until
        either the saved addresses are listed or the new-address form is usable (Pincode box shown and enabled)."""
        def ready():
            sv = self._saved_addresses()
            if sv.get("items"):
                return sv
            box = self._field("postalCode")
            if box is not None and box.is_displayed() and not box.get_attribute("disabled"):
                return sv or {"items": []}
            return None
        return self._wait(ready, timeout=min(10.0, self.wait_s) if timeout is None else timeout) or self._saved_addresses()

    @classmethod
    def address_tokens(cls, a: Dict[str, Any]) -> List[str]:
        """The words of the house + area lines that a saved address must show (floor words left out: Samsung writes the
        floor as '2nd Floor' from its own dropdown)."""
        line = " ".join(str(a.get(k) or "") for k in ("house", "line1", "area", "line2", "street"))
        line = cls.FLOOR_TOKEN_RX.sub(" ", line)
        return [w for w in (re.sub(r"[^a-z0-9-]", "", x) for x in _norm(line).replace(",", " ").split())
                if len(w) >= 2 and w not in ("floor", "flr")]

    @classmethod
    def saved_address_matches(cls, text: str, a: Dict[str, Any]) -> bool:
        """A saved address is the chosen one when it shows the same 6-digit PIN and, in its text BEFORE that PIN (so the
        mobile number and e-mail after it never count), every word of the house / area line.
        27 Dec 2026 (Phase B, replica finding S1): a house number is punctuation/space-insensitive ('AB 12C' / 'AB12C'
        is the app's 'AB-12C'), so no duplicate address is added.
        27 Dec 2026 (edge-case review R3-1, P0): ...but only as a WHOLE token, in the order of the chosen lines
        (delivery_addresses.house_numbers_in): 'B-12' never matches 'B-125', 'House 12, Sector 21' never matches
        'House 21, Sector 12', and digits inside the mobile number never count. Words without a digit are compared as
        whole words (any order; hyphen-free forms accepted)."""
        import delivery_addresses as da
        pin = re.sub(r"\D", "", str(a.get("pincode") or ""))
        text = str(text or "")
        at = re.search(r"(?<!\d)" + pin + r"(?!\d)", text) if len(pin) == 6 else None
        if at is None:
            return False
        head = text[:at.start()]
        words = set(re.sub(r"[^a-z0-9-]", " ", _norm(head)).split())
        bare = {re.sub(r"[^a-z0-9]", "", w) for w in words}
        toks = cls.address_tokens(a)
        plain = [t for t in toks if not re.search(r"\d", t)]
        line = ", ".join(str(a.get(k) or "") for k in ("house", "line1", "area", "line2", "street") if a.get(k))
        numbers = da.house_number_choices(cls.FLOOR_TOKEN_RX.sub(" ", line))
        if not toks or not all(t in words or re.sub(r"[^a-z0-9]", "", t) in bare for t in plain):
            return False
        return not numbers or da.house_numbers_in(numbers, head)

    def _contact_email(self, a: Dict[str, Any]) -> str:
        """Email for the address form (Samsung requires one; the profiles sign in by phone): the address's own email,
        the request's contact_email, the profile's contact email (<data root>/accounts/contact_emails.json, 'Samsung' ->
        account), else the user's checkout contact email (<data root>/accounts/guest_contact.json). '' when none."""
        import json
        import app_paths  # backend folder (on sys.path when the app runs)
        for mail in (a.get("email"), self.req.get("contact_email"), (self._contact or {}).get("email")):
            if mail and "@" in str(mail):
                return str(mail).strip()
        try:
            table = json.loads(app_paths.contact_emails_file().read_text(encoding="utf-8"))
            mail = str(((table.get("Samsung") or {}).get(str(self.req.get("account") or ""))) or "").strip()
            if "@" in mail:
                return mail
        except (OSError, ValueError, AttributeError):
            pass
        try:
            mail = str(json.loads(app_paths.guest_contact_file().read_text(encoding="utf-8")).get("email") or "").strip()
            return mail if "@" in mail else ""
        except (OSError, ValueError, AttributeError):
            return ""

    def _set_signed_in_contact(self, a: Dict[str, Any]) -> Optional[str]:
        """New address on a signed-in account: the delivery contact is the chosen address's person (name + mobile, which
        replace the account's pre-filled values when they differ) and the email is filled only when empty."""
        parts = str(a.get("name") or "").split()
        mobile = re.sub(r"\D", "", str(a.get("mobile") or ""))[-10:]
        want = {}
        if len(parts) >= 2:
            want.update(firstName=" ".join(parts[:-1]), lastName=parts[-1])
        if len(mobile) == 10:
            want["phone"] = mobile
        for name, value in want.items():
            el = self._field(name)
            if el is None:
                return f"field '{name}' not found"
            if _norm(el.get_attribute("value")) != _norm(value):
                err = self._type(name, value, el=el)
                if err:
                    return err
        el = self._field("email")
        if el is not None and not (el.get_attribute("value") or "").strip():
            mail = self._contact_email(a)
            if not mail:
                return "Samsung asks for an Email Address and none is set (address email / profile contact email)"
            err = self._type("email", mail, el=el)
            if err:
                return err
        return None

    def select_address(self, address: Dict[str, Any]) -> StepResult:
        """'1. Contact Details' > Delivery Address, then 'Continue to delivery options', keeps the preset delivery option
        (reported in data), 'Continue to payment'. OK = the payment step is open.
        address = {'house', 'area', 'city', 'state', 'pincode', optional 'floor', 'landmark', 'type': home|work|neighbour,
        'name', 'mobile', 'email'}.
        Guest: types the delivery address (the contact was typed by continue_as_guest).
        Signed in (23 Dec 2026): picks the SAVED address that shows the same PIN and house / area words; when none
        matches, chooses 'New address' and types it like a guest, with the address's name + mobile as the contact and an
        email when Samsung's box is empty. Samsung's pre-ticked 'Save Shipping Address' is left as Samsung set it."""
        step = "select_address"
        a = dict(address or {})
        if a.get("own_address") and not (a.get("pincode") or a.get("house")):
            return self._use_own_saved_address(step, a)
        pin = re.sub(r"\D", "", str(a.get("pincode") or ""))
        house = str(a.get("house") or a.get("line1") or "").strip()
        area = str(a.get("area") or a.get("line2") or a.get("street") or "").strip()
        if len(pin) != 6 or not house or not area:
            return self.result(step, FAILED, "The address needs pincode, house and area (street/locality).")
        cur = self._checkout_step()
        if cur == "PAYMENT":
            return self.result(step, OK, "Already on the payment step.", url=self.d.current_url)
        if cur != "CONTACT_INFO":
            return self.result(step, PAGE_CHANGED, "Not on Samsung's checkout address step.", url=self.d.current_url)
        sv = self._address_form_settled()
        signed_in = self._signed_in or bool((sv.get("saved") or {}).get("enabled"))
        if signed_in and sv.get("items") and (sv.get("saved") or {}).get("enabled"):
            hits = [i for i in sv["items"] if self.saved_address_matches(i["text"], a)]
            mobile = re.sub(r"\D", "", str(a.get("mobile") or ""))[-10:]
            pick = (next((i for i in hits if mobile and mobile in re.sub(r"\D", "", i["text"])), None)
                    or (hits[0] if hits else None))
            if pick is not None:
                return self._use_saved_address(step, a, pick, sv)
            self.log(f"[{self.name}] None of the {len(sv['items'])} saved Samsung address(es) is {pin} / '{house}': "
                     "adding it as a New address.", "INFO")
        if signed_in and (sv.get("fresh") or {}).get("enabled") and not sv["fresh"]["checked"]:
            self._js("arguments[0].scrollIntoView({block:'center'}); arguments[0].click()", sv["fresh"]["el"])
            if not self._wait(lambda: (self._saved_addresses().get("fresh") or {}).get("checked")
                              and self._field("postalCode") is not None
                              and not self._field("postalCode").get_attribute("disabled"), timeout=8):
                return self.result(step, FAILED, "'New address' did not open the address form.")
        if signed_in:
            err = self._set_signed_in_contact(a)
            if err:
                return self.result(step, PAGE_CHANGED if "not found" in err else FAILED, f"Contact details: {err}.")
        floor, floor_words = self._floor_from(a)
        if not floor:
            # 28 Dec 2026 (H9 F10): plain words (no internal keys); Samsung's form has no neutral floor, so none is guessed
            if self.AMBIGUOUS_FLOOR_RX.search(house):
                return self.result(step, FAILED, "Samsung needs the floor and the house line's floor is unclear "
                                   f"('{self.AMBIGUOUS_FLOOR_RX.search(house).group(0)}'): add the floor to this address "
                                   "in Account Setup (Floor), or write it in the house line as '3rd Floor' or 'Floor 3'.")
            return self.result(step, FAILED, "Samsung needs the floor: add it to this address in Account Setup (Floor), "
                               "or write it in the house line (e.g. 'Second Floor, ...').")
        line1 = house
        if floor_words:   # the floor goes in its own dropdown; the house line keeps the rest (only that one phrase)
            cut = re.sub(r"\s+,", ",", " ".join(house.replace(floor_words, " ", 1).split()))
            line1 = re.sub(r",\s*,", ",", cut).strip(" ,") or house
        err = self._type("postalCode", pin)
        if err:
            return self.result(step, PAGE_CHANGED, f"Delivery address: {err}.")
        got = self._wait(lambda: (lambda c, s: (c, s) if (c and s) else None)(
            (self._field("town").get_attribute("value") or "").strip(),
            (self._field("regionIso").get_attribute("value") or "").strip()))
        if not got:
            return self.result(step, STORE_REFUSED, f"Samsung did not fill City / State for PIN {pin}.",
                               store_words=" | ".join(self._field_errors()))
        city, state = got
        if a.get("state") and _norm(a["state"]) != _norm(state):
            return self.result(step, STORE_REFUSED, f"PIN {pin} is in {city}, {state} for Samsung, not {a['state']}.",
                               store_words=f"City {city}, State {state}")
        for name, value in (("line1", line1), ("line2", area), ("landmark", a.get("landmark") or "")):
            if value:
                err = self._type(name, value)
                if err:
                    return self.result(step, PAGE_CHANGED, f"Delivery address: {err}.")
        err = self._choose_floor(floor)
        if err:
            return self.result(step, PAGE_CHANGED, f"Delivery address: {err}.")
        kind = {"home": "Home", "work": "Work", "neighbour": "Neighbour", "neighbor": "Neighbour"}.get(
            str(a.get("type") or "home").lower(), "Home")
        radio = self._js(r"""return [...document.querySelectorAll('input[name=checkoutAddressType]')].find(i=>{
              const b=i.closest('mat-radio-button')||i.parentElement.parentElement;
              return (b.textContent||'').trim()===arguments[0] || i.value==='in_'+arguments[0].toLowerCase()}) || null""", kind)
        if radio is None:
            return self.result(step, PAGE_CHANGED, f"Address Type '{kind}' not found (Home / Work / Neighbour expected).")
        if not self._js("return arguments[0].checked", radio):
            self._js("arguments[0].click()", radio)
            if not self._wait(lambda: self._js("return arguments[0].checked", radio), timeout=4):
                return self.result(step, FAILED, f"Address Type '{kind}' did not stay selected.")
        errs = self._errors_for(("postalCode", "line1", "line2", "landmark", "town", "regionIso", "floor"))
        if errs:
            return self.result(step, STORE_REFUSED, "Samsung did not accept the address.", store_words=" | ".join(errs))
        return self._continue_to_payment(step, a, f"Address accepted ({city}, {state} {pin})",
                                         dict(city=city, region=state, floor=floor, line1=line1, new_address=self._signed_in,
                                              save_in_address_book=self._save_box_state() if self._signed_in else None))

    def _use_own_saved_address(self, step: str, a: Dict[str, Any]) -> StepResult:
        """27 Dec 2026 (edge-case review R3 P1-1, fix FA-8): "each profile's own saved address". Signed in only: the saved
        address Samsung has selected (or the only one) is kept, after checking its PIN is one of the profile's own
        saved PINs read on Account Setup (when known). Never types or adds an address; anything unclear stops."""
        cur = self._checkout_step()
        if cur == "PAYMENT":
            return self.result(step, FAILED, "Samsung opened its payment step straight away, so the saved address could "
                               "not be checked.", url=self.d.current_url)
        if cur != "CONTACT_INFO":
            return self.result(step, PAGE_CHANGED, "Not on Samsung's checkout address step.", url=self.d.current_url)
        sv = self._address_form_settled()
        items = sv.get("items") or []
        if not ((self._signed_in or (sv.get("saved") or {}).get("enabled")) and items
                and (sv.get("saved") or {}).get("enabled")):
            return self.result(step, FAILED, "Samsung shows no saved address on this profile to use as its own saved "
                               "address. Choose a delivery address from the address book.")
        checked = [i for i in items if i.get("checked")]
        pick = checked[0] if len(checked) == 1 else (items[0] if len(items) == 1 else None)
        if pick is None:
            return self.result(step, FAILED, f"Samsung lists {len(items)} saved addresses on this profile and none is "
                               "selected, so its own saved address is unclear. Choose a delivery address from the address "
                               "book.")
        pins = [re.sub(r"\D", "", str(p)) for p in (a.get("own_address_pins") or self.req.get("own_address_pins") or [])]
        pins = [p for p in pins if len(p) == 6]
        shown = re.findall(r"(?<!\d)[1-9]\d{5}(?!\d)", pick.get("text") or "")
        if pins and not set(shown) & set(pins):
            return self.result(step, FAILED, f"The saved address Samsung selected ('{(pick.get('text') or '')[:80]}') is "
                               f"not one of this profile's own saved addresses (PIN {', '.join(pins[:4])}).")
        self.log(f"[{self.name}] Own saved address: keeping the saved address Samsung has selected.", "INFO")
        return self._use_saved_address(step, a, pick, sv)

    def _save_box_state(self) -> Optional[bool]:
        """'Save Shipping Address' (saveInAddressBook): ticked by Samsung on a signed-in new address; read, never changed."""
        return self._js("const c=[...document.querySelectorAll('input[name=saveInAddressBook]')].find(c=>!c.disabled);"
                        "return c ? !!c.checked : null")

    def _use_saved_address(self, step: str, a: Dict[str, Any], pick: Dict[str, Any], sv: Dict[str, Any]) -> StepResult:
        """Signed in: 'Saved address' + the saved address `pick` (its own radio), then the shared end of the step."""
        if not (sv.get("saved") or {}).get("checked"):
            self._js("arguments[0].scrollIntoView({block:'center'}); arguments[0].click()", sv["saved"]["el"])
            if not self._wait(lambda: (self._saved_addresses().get("saved") or {}).get("checked"), timeout=6):
                return self.result(step, FAILED, "'Saved address' did not stay chosen.")
        value = pick["value"]

        def chosen():
            return next((i for i in self._saved_addresses().get("items") or [] if i["value"] == value and i["checked"]),
                        None)
        if not pick["checked"]:
            self._js("arguments[0].scrollIntoView({block:'center'}); arguments[0].click()", pick["input"])
            if not self._wait(chosen, timeout=6):
                return self.result(step, FAILED, f"The saved address '{pick['text'][:80]}' did not stay chosen.")
        others = [i["text"] for i in self._saved_addresses().get("items") or [] if i["value"] != value]
        return self._continue_to_payment(step, a, f"Saved address chosen ({pick['text'][:90]})",
                                         dict(saved_address=pick["text"], saved_address_id=value, other_saved=others,
                                              new_address=False))

    # 27 Dec 2026 (Phase B, replica finding S2): Samsung's answer outside a form field (toast / role=alert / alert
    # banner), read first so the person sees the store's reason instead of the page's first words
    _ALERT_WORDS_JS = r"""const t = e => (e ? (e.innerText || e.textContent || '') : '').replace(/\s+/g, ' ').trim();
      const vis = e => !!e && e.getClientRects().length > 0 && getComputedStyle(e).visibility !== 'hidden';
      const out = [];
      for (const e of document.querySelectorAll('[role=alert], [role=status][class*=toast i], [class*=toast i], ' +
                                                '[class*=snack i], [class*=alert i], [class*=notification i]')) {
        const w = t(e); if (vis(e) && w && w.length < 300 && !out.some(o => o.includes(w))) out.push(w); }
      return out.slice(0, 4);"""

    def _alert_words(self) -> str:
        try:
            return " | ".join(self._js(self._ALERT_WORDS_JS) or [])[:300]
        except Exception:  # noqa: BLE001
            return ""

    def _signed_out_now(self) -> bool:
        """27 Dec 2026 (replica finding S3): Samsung's sign-in wall during checkout (what sign_in_check detects)."""
        url = str(self.d.current_url or "")
        if "guestlogin" in url or "account.samsung.com" in url:
            return True
        return bool(re.search(r"Login via Samsung account", self._words(3000), re.I))

    def _signed_out_result(self, step: str) -> StepResult:
        """Never continues as a guest here: the profile has to be signed in again (orders.step_error words the row)."""
        return self.result(step, NEEDS_ACCOUNT, "Samsung signed this profile out during checkout. Sign in again in "
                           "Account Setup. Nothing was ordered", store_words=self._words(160), url=self.d.current_url)

    def _continue_to_payment(self, step: str, a: Dict[str, Any], what: str, extra: Dict[str, Any]) -> StepResult:
        """Shared end of the address step (guest, signed-in new or saved address): GSTIN (or clearing an old one),
        'Continue to delivery options', the preset delivery option, 'Continue to payment'."""
        # 27 Dec 2026 (H9 F3 follow-up): the order request always carries the GST decision made in the order window
        # ("No GST invoice" = ""), so an address's own saved GSTIN is used only when the request carries no decision
        gst = str(self.req["gst_number"] if "gst_number" in self.req else a.get("gst_number") or "").strip()
        gst_res = None
        if gst:   # preferred: the GSTIN goes on this step, before 'Continue to delivery options' (seen 19 Dec)
            gst_res = self._apply_gst(step, gst, str(self.req.get("gst_business_name") or a.get("gst_business_name") or ""))
            if not gst_res.ok:
                return gst_res
        elif self._js("const c=document.querySelector('input[name=businessAddress]'); return !!(c && c.checked)"):
            # seen 19 Dec: Samsung keeps an earlier GSTIN ticked in the same browser session. No GSTIN asked for ->
            # tick 'Same as delivery address', which unticks 'Need a GSTIN Invoice' (the two exclude each other)
            same = self._js("const c=document.querySelector('input[name=sameAsShipping]'); if(!c) return null;"
                            "const m=c.closest('mat-checkbox'); return (m && m.querySelector('label')) || c")
            if same is not None:
                self._js("arguments[0].scrollIntoView({block:'center'}); arguments[0].click()", same)
            if not self._wait(lambda: not self._js("const c=document.querySelector('input[name=businessAddress]');"
                                                   "return !!(c && c.checked)"), timeout=6):
                return self.result(step, FAILED, "An earlier GSTIN is still ticked and would go on this invoice; it "
                                   "could not be cleared.")
        # Samsung keeps this button disabled until every required field is accepted (seen 19 Dec on the empty form)
        ready = self._wait(lambda: self._js(r"""return [...document.querySelectorAll('button')].some(b=>
              b.getClientRects().length && !b.disabled &&
              /^continue to delivery options$/i.test((b.innerText||b.textContent||'').replace(/\s+/g,' ').trim()))"""))
        if not ready:
            exists = self._js(r"""return [...document.querySelectorAll('button')].some(b=>
                  /continue to delivery options/i.test(b.textContent||''))""")
            return self.result(step, STORE_REFUSED if exists else PAGE_CHANGED,
                               "'Continue to delivery options' stays disabled: Samsung has not accepted a field."
                               if exists else "'Continue to delivery options' not found.",
                               store_words=" | ".join(self._field_errors()))
        if self._press_text("Continue to delivery options") is None:
            return self.result(step, PAGE_CHANGED, "'Continue to delivery options' not found.")
        if not self._wait(lambda: self._checkout_step() in ("DELIVERY", "PAYMENT") or self._field_errors()):
            if self._signed_out_now():
                return self._signed_out_result(step)
            return self.result(step, FAILED, "Still on the address step after 'Continue to delivery options'.",
                               store_words=self._alert_words() or self._stop_words() or self._words(200))
        if self._checkout_step() not in ("DELIVERY", "PAYMENT"):
            words = [w for w in (self._alert_words(), " | ".join(self._field_errors())) if w]
            return self.result(step, STORE_REFUSED, "Samsung did not accept the address.",
                               store_words=" | ".join(dict.fromkeys(words)))
        words = self._stop_words()
        if words:
            return self.result(step, FAILED, "Samsung asked for an OTP / CAPTCHA: stopped.", store_words=words)
        options = self._wait(lambda: self._js(r"""return [...document.querySelectorAll('input[name$=delivery_mode_option]')]
              .map(i=>({text:((i.closest('.delivery-mode-tab,label')||i.parentElement).textContent||'')
                         .replace(/\s+/g,' ').replace(/\s*(Tooltip|Cancellation fee|Free cancellation|FREE\b).*$/,'')
                         .trim(), checked: i.checked || !!(i.closest('.delivery-mode-tab') &&
                                    i.closest('.delivery-mode-tab').classList.contains('selected-mode'))}))"""),
                             timeout=10) or []
        chosen = next((o["text"] for o in options if o["checked"]), "")
        if self._checkout_step() == "DELIVERY":
            if self._press_text("Continue to payment") is None:
                return self.result(step, PAGE_CHANGED, "'Continue to payment' not found on Delivery Options.",
                                   delivery_options=options)
            reached = self._wait(lambda: self._checkout_step() == "PAYMENT" or self._signed_out_now())
            if self._checkout_step() != "PAYMENT" and self._signed_out_now():
                return self._signed_out_result(step)        # never continued as a guest here
            if not reached:
                return self.result(step, FAILED, "Still on Delivery Options after 'Continue to payment'.",
                                   store_words=self._alert_words() or self._stop_words() or self._words(200),
                                   delivery_options=options)
        # the step summaries are drawn a moment after the payment step opens (23 Dec: read empty at once)
        summary = self._wait(lambda: self._js(r"""const t=(document.body.innerText||'').replace(/\s+/g,' ');
              const m=t.match(/1\.\s*Contact Details\s*(.*?)\s*2\.\s*Delivery Options/i);
              return m ? m[1].replace(/\s*\bEdit\b\s*/g,' ').trim() : ''"""), timeout=min(5.0, self.wait_s)) or ""
        return self.result(step, OK, f"{what}; delivery: {chosen or 'preset'}; "
                           "payment step open." + (f" GSTIN {gst} on the invoice." if gst_res else ""),
                           gst=(gst_res.data if gst_res else {}), **extra,
                           delivery_options=options, delivery=chosen, summary=summary[:300], url=self.d.current_url)

    # --- GSTIN invoice (seen 19 Dec ~11:15 with the owner-approved GSTIN 07AAACT0000A1ZH) ---------------------------
    # Ticking 'Need a GSTIN Invoice' (input[name=businessAddress]) unticks 'Same as delivery address', switches Address
    # Type to Work and opens a billing form: GST Number* (companyTaxNumber, 15), Legal Business Name* (companyName,
    # read-only), billing Street/Locality*, City*, State*, Landmark, Pincode*, Building No/Name*, First Name*, Last Name*,
    # Mobile Number*, Alternate Number, Email Address*. Typing the GSTIN brings up Samsung's registry match as an option
    # (mat-option.in-address-gst-search) "EXAMPLE TRADENET PRIVATE LIMITED AB-12C,SECOND FLOOR, VILLAGE SAMPLEPUR,New Delhi
    # New Delhi Delhi 110001"; choosing it fills the business name and billing address (read-only). The billing contact
    # stays empty and is required. 'Same as delivery address' and the GSTIN exclude each other. After 'Continue to delivery
    # options' the summary reads "Billing GSTIN: 07AAACT0000A1ZH / Billing Address AB-12C,SECOND FLOOR,, VILLAGE SAMPLEPUR,
    # New Delhi, New Delhi, Delhi, 110001". No error wording was seen (the GSTIN was accepted).
    GSTIN_RX = re.compile(r"^\d{2}[A-Z]{5}\d{4}[A-Z][0-9A-Z]Z[0-9A-Z]$")

    def _billing_field(self, name: str):
        """The billing copy of a field: the first enabled one after the GST Number box (the shipping copy comes first)."""
        return self._js("""const g=document.querySelector('input[name=companyTaxNumber]'); if(!g) return null;
            const f=[...document.querySelectorAll('[name="'+arguments[0]+'"]')].filter(e=>!e.disabled &&
              (g.compareDocumentPosition(e) & Node.DOCUMENT_POSITION_FOLLOWING));
            return f.find(e=>e.getClientRects().length) || f[0] || null;""", name)

    def _gst_on_order(self, gst: str) -> bool:
        return bool(re.search(r"Billing GSTIN:\s*" + re.escape(gst.upper()), self.body_text(), re.I))

    def _apply_gst(self, step: str, gst: str, business: str = "") -> StepResult:
        """On the contact step: tick 'Need a GSTIN Invoice', type the GSTIN, choose Samsung's registry match, fill the
        billing contact (the guest contact typed earlier, else the shipping contact on the page). Does not press Continue."""
        gst = re.sub(r"\s", "", str(gst or "")).upper()
        if not self.GSTIN_RX.match(gst):
            return self.result(step, FAILED, f"{gst!r} is not a 15-character GSTIN.")
        cb = self._js("return document.querySelector('input[name=businessAddress]')")
        if cb is None:
            return self.result(step, PAGE_CHANGED, "'Need a GSTIN Invoice' not found on the address step.")
        if not self._js("return arguments[0].checked", cb):
            lab = self._js("const m=arguments[0].closest('mat-checkbox'); return (m && m.querySelector('label')) || "
                           "(arguments[0].id && document.querySelector('label[for=\"'+arguments[0].id+'\"]')) || arguments[0]", cb)
            self._js("arguments[0].scrollIntoView({block:'center'}); arguments[0].click()", lab)
            if not self._wait(lambda: self._js("return arguments[0].checked", cb), timeout=6):
                return self.result(step, FAILED, "'Need a GSTIN Invoice' did not stay ticked.")
        if not self._wait(lambda: self._field("companyTaxNumber"), timeout=6):
            return self.result(step, PAGE_CHANGED, "'GST Number' box did not appear after ticking 'Need a GSTIN Invoice'.")
        # seen 19 Dec (after step-1 'Edit'): the box is enabled first and redrawn a moment later, which drops what was
        # typed at once; settle, type, and type once more into the redrawn box if the value did not stay
        time.sleep(min(1.5, self.wait_s / 4))
        err = self._type("companyTaxNumber", gst)
        if err:
            time.sleep(min(1.5, self.wait_s / 4))
            err = self._type("companyTaxNumber", gst)
        if err:
            return self.result(step, PAGE_CHANGED, f"GSTIN: {err}.")
        opt = self._wait(lambda: self._js(r"""return [...document.querySelectorAll('mat-option.in-address-gst-search, mat-option')]
              .find(o=>o.getClientRects().length && /\d{6}/.test(o.textContent||'') &&
              !/floor$/i.test((o.textContent||'').trim())) || null"""), timeout=min(12.0, self.wait_s))
        if not opt:
            errs = self._field_errors()
            return self.result(step, STORE_REFUSED, f"Samsung found no registration for GSTIN {gst}.",
                               store_words=" | ".join(errs) or "no match was offered under 'GST Number'")
        registered = re.sub(r"\s+", " ", opt.get_attribute("textContent") or "").strip()
        if business and _norm(business) not in _norm(registered):
            return self.result(step, STORE_REFUSED, f"GSTIN {gst} is registered to someone else for Samsung.",
                               store_words=registered)
        self._js("arguments[0].click()", opt)
        name_box = self._field("companyName")
        if not self._wait(lambda: (name_box.get_attribute("value") or "").strip(), timeout=8):
            return self.result(step, FAILED, "Choosing the GSTIN match did not fill 'Legal Business Name'.",
                               store_words=registered)
        legal = (name_box.get_attribute("value") or "").strip()
        contact = dict(self._contact) or {n: (self._field(n).get_attribute("value") or "") for n in
                                          ("firstName", "lastName", "phone", "email") if self._field(n) is not None}
        last = None
        for n in ("firstName", "lastName", "phone", "email"):
            el = self._billing_field(n)
            if el is None or (el.get_attribute("value") or "").strip():
                continue
            if not contact.get(n):
                return self.result(step, FAILED, f"The GST invoice needs a billing {n}; no contact was given.")
            err = self._type(n, contact[n], el=el)
            if err:
                return self.result(step, PAGE_CHANGED, f"GST billing contact: {err}.")
            last = el
        # seen: the form re-validates only when a box loses focus; do it even when the billing contact was already
        # filled (Samsung keeps it within a browser session)
        from selenium.webdriver.common.keys import Keys
        blur = last if last is not None else (self._billing_field("email") or self._field("companyTaxNumber"))
        if blur is not None:
            try:
                self._js("arguments[0].focus()", blur)
                blur.send_keys(Keys.TAB)
            except Exception:  # noqa: BLE001
                self._js("arguments[0].dispatchEvent(new Event('blur',{bubbles:true}))", blur)
        errs = self._field_errors()
        if errs:
            return self.result(step, STORE_REFUSED, "Samsung did not accept the GST details.", store_words=" | ".join(errs))
        kind = self._js("const i=[...document.querySelectorAll('input[name=checkoutAddressType]')].find(i=>i.checked);"
                        "return i? i.value : ''") or ""
        return self.result(step, OK, f"GSTIN {gst} set ({legal}).", store_words=registered, gst_number=gst,
                           legal_name=legal, registered=registered, address_type=kind)

    def set_gst(self, gst_number: str, business_name: str = "") -> StepResult:
        """GSTIN invoice. Samsung asks for it on the address step; base.run_checkout calls this after select_address, so:
        already on the order -> OK; on the address step -> fill it there; on Delivery / Payment -> press the step-1 'Edit',
        fill it, then 'Continue to delivery options' and 'Continue to payment' again (the preferred way is to pass
        gst_number / gst_business_name in the adapter request: select_address then fills it on the first pass)."""
        step = "set_gst"
        gst = re.sub(r"\s", "", str(gst_number or "")).upper()
        if not gst:
            return self.result(step, OK, "No GSTIN asked for.")
        if self._gst_on_order(gst):
            return self.result(step, OK, f"GSTIN {gst} is already on the order.", gst_number=gst)
        where = self._checkout_step()
        if where == "CONTACT_INFO":
            return self._apply_gst(step, gst, business_name)
        if where not in ("DELIVERY", "PAYMENT"):
            return self.result(step, PAGE_CHANGED, "Not on Samsung's checkout.", url=self.d.current_url)
        edit = self._js(r"""const t=[...document.querySelectorAll('a.actions__edit, button.actions__edit')];
              return t.find(e=>e.getClientRects().length) || t[0] || null""")
        if edit is None:
            return self.result(step, PAGE_CHANGED, "Step 1 'Edit' not found (to add the GSTIN).")
        self._js("arguments[0].scrollIntoView({block:'center'}); arguments[0].click()", edit)
        if not self._wait(lambda: self._checkout_step() == "CONTACT_INFO" and self._field("postalCode")):
            return self.result(step, FAILED, "Step 1 did not reopen after 'Edit'.", url=self.d.current_url)
        r = self._apply_gst(step, gst, business_name)
        if not r.ok:
            return r
        if not self._wait(lambda: self._js(r"""return [...document.querySelectorAll('button')].some(b=>
              b.getClientRects().length && !b.disabled &&
              /^continue to delivery options$/i.test((b.innerText||b.textContent||'').replace(/\s+/g,' ').trim()))""")):
            return self.result(step, STORE_REFUSED, "'Continue to delivery options' stays disabled after the GSTIN.",
                               store_words=" | ".join(self._field_errors()))
        self._press_text("Continue to delivery options")
        if not self._wait(lambda: self._checkout_step() in ("DELIVERY", "PAYMENT")):
            return self.result(step, FAILED, "Still on step 1 after adding the GSTIN.", store_words=self._words(200))
        if self._checkout_step() == "DELIVERY":
            self._wait(lambda: self._js(r"""return [...document.querySelectorAll('button')].some(b=>b.getClientRects().length
                  && /^continue to payment$/i.test((b.innerText||'').trim()))"""), timeout=10)
            self._press_text("Continue to payment")
            self._wait(lambda: self._checkout_step() == "PAYMENT")
        # the step summaries are drawn a moment after the payment step opens
        if self._checkout_step() != "PAYMENT" or not self._wait(lambda: self._gst_on_order(gst)):
            return self.result(step, FAILED, f"GSTIN {gst} is not shown on the order after adding it.",
                               store_words=self._words(200))
        return self.result(step, OK, f"GSTIN {gst} added ({r.data.get('legal_name', '')}); back on the payment step.",
                           store_words=r.store_words, **{k: v for k, v in r.data.items() if k != "address_type"})

    PAYMENT_JS = r"""
      const txt=e=>(e?(e.innerText||e.textContent||''):'').replace(/\s+/g,' ').trim();
      const panels=[...document.querySelectorAll('mat-expansion-panel[data-index]')].filter(p=>p.querySelector('.payment-title'));
      const body=txt(document.body);
      return {heading: txt(document.querySelector('.payment-modes-type__header')),
        methods: panels.map(p=>{const h=p.querySelector('mat-expansion-panel-header'), img=p.querySelector('img.payment-image');
          const b=p.querySelector('.mat-expansion-panel-body');
          const btn=b ? [...b.querySelectorAll('button')].find(x=>/\bpay\b|place order|confirm order/i.test(txt(x))) : null;
          const terms=b ? [...b.querySelectorAll('input[type=checkbox]')].find(c=>/agree/i.test(txt(c.closest('mat-checkbox')||c.parentElement))) : null;
          return {title: txt(p.querySelector('.payment-title')), index: p.getAttribute('data-index'),
                  expanded: !!h && h.getAttribute('aria-expanded')==='true',
                  disabled: !!h && h.getAttribute('aria-disabled')==='true', promo: txt(p.querySelector('app-promo-message')),
                  gateway_hint: img ? ((img.className.match(/\b(paytm|payu)\w*/i)||[''])[0]) : '',
                  text: b ? txt(b).slice(0, 600) : '',
                  options: b ? [...b.querySelectorAll('mat-radio-button')].map(txt).filter(Boolean) : [],
                  radios: b ? b.querySelectorAll('input[type=radio]').length : 0,
                  dropdowns: b ? [...b.querySelectorAll('mat-select, select')].map(s=>txt(s.closest('mat-form-field')||s)) : [],
                  button: btn ? {text: txt(btn), enabled: !btn.disabled && !btn.classList.contains('disabled')} : null,
                  terms_ticked: terms ? (!!terms.checked || !!(terms.closest('mat-checkbox') &&
                                terms.closest('mat-checkbox').classList.contains('mat-mdc-checkbox-checked'))) : null,
                  fields: b ? [...b.querySelectorAll('input:not([type=checkbox]):not([type=radio]), select, iframe')]
                            .map(f=>f.tagName.toLowerCase()+(f.id?'#'+f.id:'')+(f.getAttribute('formcontrolname')?
                                 ' ['+f.getAttribute('formcontrolname')+']':'')) : []}}),
        total: ((body.match(/Total\s*​?\s*(₹\s?[\d,]+(?:\.\d+)?)/)||[])[1]||'').replace(/\s/g,''),
        buttons: [...document.querySelectorAll('button')].filter(b=>b.getClientRects().length &&
                   /\bpay\b|place order|pay now|proceed to pay|complete order|confirm order/i.test(txt(b))).map(txt),
        cod: /cash on delivery|\bcod\b|pay on delivery/i.test(txt(document.querySelector('.payment-modes-type'))),
        gst: ((body.match(/Billing GSTIN:\s*([0-9A-Z]{15})/)||[])[1]||''),
        delivery: ((body.match(/2\. Delivery Options .*? Edit (.*?) 3\. Payment/)||[])[1]||'')};
    """

    def read_payment_methods(self) -> StepResult:
        """Read only: the payment methods Samsung lists, COD, the total and any pay button. Clicks nothing."""
        step = "read_payment_methods"
        if self._checkout_step() != "PAYMENT":
            return self.result(step, PAGE_CHANGED, "Not on Samsung's payment step.", url=self.d.current_url)
        info = self._wait(lambda: (lambda r: r if r.get("methods") else None)(self._js(self.PAYMENT_JS) or {}))
        if not info:
            return self.result(step, PAGE_CHANGED, "No payment methods listed on the payment step.",
                               store_words=self._words(200))
        titles = [m["title"] for m in info["methods"]]
        self.payment_methods_seen = tuple(titles)
        open_fields = {m["title"]: m["fields"] for m in info["methods"] if m["fields"]}
        return self.result(step, OK, "Samsung lists: " + ", ".join(titles) + ("" if info["cod"] else "; no Cash on Delivery"),
                           store_words=info.get("heading", ""), methods=titles, methods_detail=info["methods"],
                           cod_offered=bool(info["cod"]), total=info["total"], pay_buttons=info["buttons"],
                           card_form=open_fields or "not in the page until the Credit Card / Debit Card panel is opened",
                           gst=info.get("gst", ""), delivery=info.get("delivery", ""))

    CARD_FORM_JS = r"""
      const p=[...document.querySelectorAll('mat-expansion-panel[data-index]')].find(p=>{
        const h=p.querySelector('mat-expansion-panel-header');
        return h && h.getAttribute('aria-expanded')==='true' && p.querySelector('input[formcontrolname=cardNumber]')});
      if(!p) return null;
      const scope='mat-expansion-panel[data-index="'+p.getAttribute('data-index')+'"] ';
      const txt=e=>(e?(e.innerText||e.textContent||''):'').replace(/\s+/g,' ').trim();
      const f=(fcn,label)=>{const e=p.querySelector('input[formcontrolname='+fcn+']'); if(!e) return null;
        return {selector: scope+(e.id?'#'+e.id:'input[formcontrolname='+fcn+']'), id:e.id, formcontrolname:fcn, type:e.type,
                maxlength:e.maxLength>0?e.maxLength:null, label: label, in_iframe:false}};
      const btn=[...p.querySelectorAll('.mat-expansion-panel-body button')].find(x=>/pay|order/i.test(txt(x)));
      const boxes=[...p.querySelectorAll('.mat-expansion-panel-body input[type=checkbox]')]
        .map(c=>({id:c.id, text:txt(c.closest('mat-checkbox')||c.parentElement), checked:c.checked}));
      return {panel: txt(p.querySelector('.payment-title')), index: p.getAttribute('data-index'),
        number: f('cardNumber','Card Number'), name: f('cardName','Name on Card'), expiry: f('cardExpiry','MM/YY'),
        cvv: f('cardCvv','CVV'), iframes: p.querySelectorAll('iframe').length,
        checkboxes: boxes, save_card: boxes.find(b=>/save/i.test(b.text)) || null,
        button: btn ? {text: txt(btn), enabled: !btn.disabled && !btn.classList.contains('disabled')} : null};
    """

    def card_form(self) -> Dict[str, Any]:
        """Where the open card panel's fields are (CSS selectors scoped to that panel; seen 19 Dec: plain inputs, no
        iframe): number #card-number [cardNumber], name #card-name [cardName], expiry #expiry [cardExpiry] 'MM/YY',
        cvv #cvnNumber [cardCvv] (password, max 4). {} when no card panel is open. Reads only: for the app's saved-card
        filler to use later; this adapter never types into these fields."""
        return self._js(self.CARD_FORM_JS) or {}

    def select_payment(self, method: str) -> StepResult:
        """Opens the named payment panel (closing any other) and reports what it shows. Never types, never ticks, never
        presses the panel's 'Place Order' / 'Confirm order and pay'. Seen 19 Dec (one panel at a time, read only):
        UPI: 'Scan QR and Pay' / 'Pay with UPI ID' choices + app logos, terms ticked, 'Place Order' (disabled until a
        choice); Net Banking: 6 bank logo choices + 'Find your bank*' list (60 banks), 'Confirm order and pay';
        Credit / Debit Card: Card Number, Name on Card, MM/YY, CVV, terms ticked, no 'Save card' box for a guest,
        'Confirm order and pay'."""
        step = "select_payment"
        want = re.sub(r"\s+", " ", str(method or "").strip().lower())
        if re.search(r"\bcod\b|cash on delivery|pay on delivery", want):
            return self.result(step, STORE_REFUSED, "Samsung does not offer Cash on Delivery here.",
                               store_words=self._cod_words or "Cash on delivery is not available for this location.")
        if self._checkout_step() != "PAYMENT":
            return self.result(step, PAGE_CHANGED, "Not on Samsung's payment step.", url=self.d.current_url)
        title = self.PAY_TITLES.get(want) or next((t for t in self.PAY_TITLES.values() if _norm(t) == want), "")
        info = self._js(self.PAYMENT_JS) or {}
        titles = [m["title"] for m in info.get("methods", [])]
        if not title or title not in titles:
            return self.result(step, STORE_REFUSED, f"Payment method {method!r} is not offered by Samsung here.",
                               store_words="How would you like to pay? " + ", ".join(titles), methods=titles)
        header_js = r"""return [...document.querySelectorAll('mat-expansion-panel[data-index]')]
              .find(p=>(p.querySelector('.payment-title')||{}).textContent.trim()===arguments[0])
              .querySelector('mat-expansion-panel-header')"""
        for m in info.get("methods", []):   # one panel at a time
            if m["expanded"] and m["title"] != title:
                self._js("arguments[0].click()", self._js(header_js, m["title"]))
        header = self._js(header_js, title)
        if header.get_attribute("aria-expanded") != "true":
            self._js("arguments[0].scrollIntoView({block:'center'}); arguments[0].click()", header)
        if not self._wait(lambda: header.get_attribute("aria-expanded") == "true", timeout=8):
            return self.result(step, FAILED, f"The '{title}' panel did not open.")
        # seen live: the panel first says "Please wait a moment", then draws its choices and button
        panel = self._wait(lambda: next((m for m in (self._js(self.PAYMENT_JS) or {}).get("methods", [])
                                         if m["title"] == title and m["expanded"] and m["button"]
                                         and not re.search(r"please wait", m["text"], re.I)), None),
                           timeout=min(15.0, self.wait_s))
        if not panel:
            return self.result(step, PAGE_CHANGED, f"The '{title}' panel opened but showed nothing.", method=title)
        self._chosen_method = title
        data = {"method": title, "options": panel["options"], "radios": panel["radios"], "dropdowns": panel["dropdowns"],
                "button_text": (panel["button"] or {}).get("text", ""), "button_enabled": (panel["button"] or {}).get("enabled"),
                "terms_ticked": panel["terms_ticked"], "panel_text": panel["text"]}
        if title in ("Credit Card", "Debit Card"):
            data["card_form"] = self.card_form()
        return self.result(step, OK, f"'{title}' open: " + (", ".join(panel["options"]) or panel["text"][:80]) +
                           f"; button '{data['button_text']}' (not pressed). Details are for the person to enter.",
                           store_words=panel["text"][:200], **data)

    def final_review(self) -> StepResult:
        """FINAL_STEP on the payment step: total, GSTIN, delivery and the chosen panel's pay button words (seen:
        'Place Order' for UPI, 'Confirm order and pay' for Net Banking / cards). Never presses anything. Samsung has no
        separate review page: the payment step is the last page before paying."""
        step = "final_review"
        if self._checkout_step() != "PAYMENT":
            return self.result(step, PAGE_CHANGED, "Not on Samsung's payment step.", url=self.d.current_url)
        info = self._js(self.PAYMENT_JS) or {}
        opened = next((m for m in info.get("methods", []) if m.get("expanded")), None)
        button = (opened or {}).get("button") or {}
        text = button.get("text") or (info.get("buttons") or [""])[0]
        self.order_code = self.checkout_code() or self.order_code
        return self.result(step, FINAL_STEP, f"Last page before payment: total {info.get('total') or '?'}"
                           + (f"; {opened['title']} open, button '{text}' (not pressed)" if opened and text else
                              "; no pay button drawn (no payment panel open)"),
                           store_words=info.get("heading", ""), total=info.get("total", ""), button_text=text,
                           button_enabled=button.get("enabled"), opened_method=(opened or {}).get("title", ""),
                           gst=info.get("gst", ""), delivery=info.get("delivery", ""), order_code=self.order_code,
                           url=self.d.current_url)

    # --- UPI QR end of flow (built 19 Dec 2026 on replica pages; NOT run live until the owner's explicit go) -------------
    # Seen live (read only): the UPI panel has 'Scan QR and Pay' / 'Pay with UPI ID', the terms box pre-ticked and a
    # disabled 'Place Order'. NOT seen yet: what Samsung / its gateway (image class paytmUPI) shows after 'Place Order'.
    # So the QR is looked for on the page, in a new window and inside iframes, and read only.
    QR_JS = r"""
      const v=e=>{const r=e.getBoundingClientRect(); return e.getClientRects().length && r.width>=100 && r.height>=100 &&
                  Math.abs(r.width-r.height)<=r.width*0.35};
      const pick=sel=>{const c=[...document.querySelectorAll(sel)].filter(v);
                       c.sort((a,b)=>b.getBoundingClientRect().width-a.getBoundingClientRect().width); return c[0]||null};
      // QR-labelled first; a bare data-image or canvas only when nothing is labelled QR
      return pick('img[alt*="QR" i], img[src*="qr" i], img[class*="qr" i], [class*="qr" i] img, [id*="qr" i] img, '
                  + '[class*="qr" i] canvas, [id*="qr" i] canvas, canvas[class*="qr" i], svg[class*="qr" i], [class*="qr" i] svg')
          || pick('img[src^="data:image"], canvas');"""

    # --- Samsung's order number (24 Dec 2026, from saved evidence) -------------------------------------------------------
    # Where Samsung shows it:
    # - AFTER the order, on its order page: 19 Dec 2026 12:54 live (owner-approved UPI order, QR expired unpaid) Samsung
    #   opened /in/orderConfirmation;orderCode=IN261219-10000123_7;isPaymentAwaiting=true?viewEnd=true saying
    #   "Order number: IN261219-10000123" (analysis/dashboard_all_2026-12-19/samsung_6_after_qr_expiry.png). Note the ';'
    #   before orderCode and the '_7' the page's number does not have.
    # - NOT on the hand-off pages: the 'Scan QR & Pay' pop-up (QR, 'This QR code will expire 01 : 58', logos; the address
    #   stays .../checkout/one?step=CHECKOUT_STEP_PAYMENT), the card bank page (IndusInd / M2P OTP page) and the HDFC
    #   net-banking login show no Samsung order number (analysis/flows_2026-12-16/shots/pn_samsung_upi_11_qr_panel.png,
    #   pn_samsung_upi_12_after_stop.png, pn_samsung_nb_13_qr_panel.png, analysis/payment_nav_1224/samsung_card/
    #   2_payment_interface.png; 24 Dec 00:03 / 00:07 / 03:35). The HDFC address carries PayU's key
    #   (uniqueKey=PAYUSAMSUNG_..._1798051032309), which is not Samsung's order number and is never used as one.
    # - BEFORE the press, in the checkout's own page: every saved checkout page carries the checkout's code in the page's
    #   ad-pixel image addresses (img src ...adsct?...conversion_id":"IN261219-10000123"... - URL-encoded). The payment-step
    #   pages saved 19 Dec 11:52-11:55 (analysis/brand_explore_2026-12-19/samsung/raw/p_upi.html, p_credit_card.html,
    #   p_net_banking.html, h05_payment_with_gst.html) carry IN261219-10000123 - the very number Samsung showed as the
    #   order's 'Order number' at 12:54. Signed-in checkout pages carry it too (IN261223-81528950,
    #   analysis/signin_setup_1223/samsung/raw/p1_checkout_saved_address.html). Seen matching ONCE (one order).
    # So the number is read from the payment step before the final press and kept: on Stop at the QR / bank page nothing
    # else on screen names the order.
    ORDER_CODE = r"IN\d{6}-\d{6,10}"                 # IN + yymmdd + '-' + 8 digits in every saved page
    _CONVERSION_ID_RX = re.compile(r'conversion_id"\s*:\s*"(' + ORDER_CODE + r')"')
    _PIXEL_SRCS_JS = r"""return [...document.querySelectorAll('img[src*="conversion_id"]')]
        .map(i => i.getAttribute('src') || i.src || '').slice(-40);"""

    def checkout_code(self) -> str:
        """Samsung's code of this checkout as its own page carries it (the ad-pixel images' conversion_id), '' when the
        page has none or names more than one (never a guess). Read only: no click, no request."""
        try:
            srcs = self._js(self._PIXEL_SRCS_JS) or []
        except Exception:  # noqa: BLE001
            return ""
        found: List[str] = []
        for src in srcs:
            s = str(src or "")
            for _ in range(3):                              # the pixel's JSON is URL-encoded once or twice
                if "%" not in s:
                    break
                s = unquote(s)
            for code in self._CONVERSION_ID_RX.findall(s):
                if code not in found:
                    found.append(code)
        if len(found) > 1:
            self.log(f"[{self.name}] the payment page names {len(found)} checkout codes ({', '.join(found[:3])}): "
                     "none is taken as the order number", "WARNING")
            return ""
        return found[0] if found else ""

    @classmethod
    def _order_id_from(cls, url: str, text: str) -> str:
        # ';' too: Samsung's order page is /in/orderConfirmation;orderCode=IN261219-10000123_7;isPaymentAwaiting=true
        m = re.search(r"[?&#;](?:orderCode|orderId|order_id|orderNumber|order)=([A-Za-z0-9-]{6,}?)(?:_\d+)?(?=[;?&#/]|$)",
                      url or "")
        if m:
            return m.group(1)
        m = re.search(r"Order\s*(?:ID|No\.?|Number|#)\s*[:#-]?\s*(" + cls.ORDER_CODE + r")\b", text or "", re.I)
        if m:
            return m.group(1)
        m = re.search(r"Order\s*(?:ID|No\.?|Number|#)\s*[:#-]?\s*([A-Z0-9][A-Z0-9-]{5,})", text or "", re.I)
        return m.group(1) if m else ""

    def order_number(self) -> str:
        """The order number for this run: the one Samsung's page shows now (its order page), else the checkout's code read
        on the payment step before the final press (see above). '' when neither is known."""
        try:
            url = str(self.d.current_url or "")
        except Exception:  # noqa: BLE001
            url = ""
        # only Samsung's own page: a bank / gateway page may name its own reference next to 'Order No'
        host = (urlparse(url).hostname or "").lower()
        on_store = host == "samsung.com" or host.endswith(".samsung.com") or bool(self.req.get("allow_any_host"))
        shown = self._order_id_from(url, self.body_text()) if on_store else ""
        return shown or self.order_code

    def _qr_data_url(self, el) -> str:
        """The QR as a data URL: an <img> data: src as is, a <canvas> via toDataURL, else a PNG screenshot of the element."""
        src = self._js("""const e=arguments[0]; if(e.tagName==='IMG' && /^data:image/.test(e.src)) return e.src;
            if(e.tagName==='CANVAS'){ try { return e.toDataURL('image/png'); } catch(x) { return ''; } } return '';""", el)
        if src:
            return src
        try:
            return "data:image/png;base64," + el.screenshot_as_base64
        except Exception:  # noqa: BLE001
            return ""

    def _find_qr(self):
        """(element, where) on this page, then inside each iframe (one level). Leaves the driver in the frame it found."""
        el = self._js(self.QR_JS)
        if el is not None:
            return el, "page"
        for i, fr in enumerate(self.d.find_elements("css selector", "iframe")):
            try:
                self.d.switch_to.frame(fr)
                el = self._js(self.QR_JS)
                if el is not None:
                    return el, f"iframe {i}"
            except Exception:  # noqa: BLE001
                pass
            self.d.switch_to.default_content()
        return None, ""

    # an amount line that is an offer, not the amount to pay
    OFFER_RX = re.compile(r"discount|\boff\b|cashback|save|saving|offer|coupon|upto|up to|emi|/mo|per month|"
                          r"no cost|reward|bonus|trade.?in|exchange|instant", re.I)
    AMOUNT_RX = re.compile(r"₹\s?[\d,]+(?:\.\d{1,2})?")
    _QR_PANEL_TEXT_JS = r"""let e = arguments[0], best = '';
      for (let i = 0; e && i < 6; i++, e = e.parentElement) {
        const t = (e.innerText || '').trim();
        if (t.length > 600) break;                     // past the QR panel: the rest of the page
        if (/₹/.test(t)) best = t;
      }
      return best;"""

    def _qr_panel_amount(self, el) -> str:
        """The amount shown in the QR's own panel (its nearest containers, at most ~600 characters): a '₹' amount on
        a line that is not an offer / discount / cashback / EMI line; a line labelled pay / amount / total / payable
        wins. '' when the panel shows none (24 Dec 2026 live: Samsung's 'Scan QR & Pay' pop-up showed no amount)."""
        try:
            text = str(self._js(self._QR_PANEL_TEXT_JS, el) or "")
        except Exception:  # noqa: BLE001
            return ""
        found = []
        for line in text.splitlines():
            line = " ".join(line.split())
            m = self.AMOUNT_RX.search(line)
            if not m or self.OFFER_RX.search(line):
                continue
            found.append((bool(re.search(r"\bpay|amount|total|payable", line, re.I)), m.group(0).replace(" ", "")))
        labelled = [a for lab, a in found if lab]
        if labelled:
            return labelled[0]
        return ("~" + found[0][1]) if found else ""     # unlabelled: used only when no order total is known

    def place_order_upi_qr(self, approved: bool = False) -> StepResult:
        """THE ONLY FINAL PRESS IN THIS ADAPTER, and only with approved=True (the owner's explicit go for this order).
        Opens the UPI panel, chooses 'Scan QR and Pay' (never 'Pay with UPI ID', never types a UPI ID), checks the terms
        box is already ticked (never ticks it), presses the panel's 'Place Order' once, then waits for the QR and returns
        it with the amount, timer and order number. Presses nothing after that (no 'I have paid', no cancel)."""
        step = "place_order"
        if approved is not True:
            return self.result(step, UNSUPPORTED, "Not approved: nothing was pressed (Place Order needs the owner's go).")
        if self._checkout_step() != "PAYMENT":
            return self.result(step, PAGE_CHANGED, "Not on Samsung's payment step.", url=self.d.current_url)
        if self._chosen_method != "UPI" or not any(m["title"] == "UPI" and m["expanded"] for m in
                                                   (self._js(self.PAYMENT_JS) or {}).get("methods", [])):
            r = self.select_payment("upi")
            if not r.ok:
                return self.result(step, r.state, f"UPI panel: {r.detail}", r.store_words)
        panel = self._js(r"""return [...document.querySelectorAll('mat-expansion-panel[data-index]')]
              .find(p=>(p.querySelector('.payment-title')||{}).textContent.trim()==='UPI')""")
        qr_radio = self._js(r"""const p=arguments[0];
              const b=[...p.querySelectorAll('mat-radio-button')].find(b=>/^\s*scan qr and pay\s*$/i.test(b.textContent||''));
              return b ? b.querySelector('input[type=radio]') : null""", panel)
        if qr_radio is None:
            return self.result(step, PAGE_CHANGED, "'Scan QR and Pay' not found in the UPI panel.")
        if not self._js("return arguments[0].checked", qr_radio):
            # the native radio input itself (Angular Material listens to it; its label may have no 'for')
            self._js("arguments[0].scrollIntoView({block:'center'}); arguments[0].click()", qr_radio)
            if not self._wait(lambda: self._js("return arguments[0].checked", qr_radio), timeout=6):
                return self.result(step, FAILED, "'Scan QR and Pay' did not stay chosen.")
        if self._js(r"""return [...arguments[0].querySelectorAll('mat-radio-button')].some(b=>/upi id/i.test(b.textContent||'')
              && b.querySelector('input[type=radio]') && b.querySelector('input[type=radio]').checked)""", panel):
            return self.result(step, FAILED, "'Pay with UPI ID' is chosen: stopped (the run never uses it).")
        info = next((m for m in (self._js(self.PAYMENT_JS) or {}).get("methods", []) if m["title"] == "UPI"), {})
        if info.get("terms_ticked") is not True:
            return self.result(step, STORE_REFUSED, "The terms box in the UPI panel is not ticked; the run never ticks it.",
                               store_words="I agree to the Terms of Service, Terms of Use and Privacy Policy.")
        btn = self._wait(lambda: self._js(r"""return [...arguments[0].querySelectorAll('.mat-expansion-panel-body button')]
              .find(b=>/^\s*place order\s*$/i.test(b.innerText||b.textContent||'') && !b.disabled &&
                       !b.classList.contains('disabled')) || null""", panel), timeout=min(10.0, self.wait_s))
        if btn is None:
            return self.result(step, STORE_REFUSED, "'Place Order' stays disabled after 'Scan QR and Pay'.",
                               store_words=info.get("text", "")[:200])
        before_url, before_handles = self.d.current_url, list(self.d.window_handles)
        total = (self._js(self.PAYMENT_JS) or {}).get("total", "")
        # read BEFORE the press: the 'Scan QR & Pay' pop-up names no order (24 Dec 2026 00:03 live); see ORDER_CODE notes
        self.order_code = self.checkout_code() or self.order_code
        self.log(f"[{self.name}] place_order: pressing 'Place Order' (UPI, Scan QR and Pay) - approved by the owner",
                 "WARNING")
        self.place_order_pressed = False
        try:
            self._js("arguments[0].scrollIntoView({block:'center'}); arguments[0].click()", btn)   # the one final press
        finally:
            self.place_order_pressed = True   # from here on the order may exist on Samsung (IN..., awaiting payment)
        # 27 Dec 2026 (edge-case review R3 P0-4, fix FA-5): everything after the press runs inside a safety net. A lost
        # pop-up window or a redrawn QR used to escape as NoSuchWindow / StaleElement, which the run reported as
        # "Nothing was ordered" (and dropped the browser) although Samsung had created the order.
        try:
            return self._after_place_order(step, before_url, before_handles, total)
        except Exception as exc:  # noqa: BLE001
            if type(exc).__name__ == "AutomationCancelled":
                raise
            try:
                handles = list(self.d.window_handles)
                if handles and self.d.current_window_handle not in handles:
                    self.d.switch_to.window(before_handles[0] if before_handles and before_handles[0] in handles
                                            else handles[0])
            except Exception:  # noqa: BLE001
                try:
                    handles = list(self.d.window_handles)
                    if handles:
                        self.d.switch_to.window(handles[0])
                except Exception:  # noqa: BLE001
                    pass
            order_id = self.order_code or ""
            return self.result(step, FAILED, "'Place Order' WAS pressed, then reading Samsung's page failed "
                               f"({type(exc).__name__}): the order may exist unpaid on Samsung"
                               + (f" ({order_id})" if order_id else "") + ". Check the live view / Samsung's orders; "
                               "nothing else was pressed.", order_id=order_id, order_id_source="checkout code" if order_id
                               else "", amount=str(total or "").replace(" ", ""), qr_data_url="", url_before=before_url,
                               error=type(exc).__name__)

    def _after_place_order(self, step: str, before_url: str, before_handles: List[str], total: str) -> StepResult:
        """place_order_upi_qr after its one press: wait for the QR, read amount / timer / order number."""
        def qr_now():
            new = [h for h in self.d.window_handles if h not in before_handles]
            if new:
                self.d.switch_to.window(new[-1])
            self.d.switch_to.default_content()
            return self._find_qr()[0] is not None
        found = self._wait(qr_now, timeout=max(45.0, self.wait_s * 3), every=0.5)
        el, where = self._find_qr() if found else (None, "")
        qr = self._qr_data_url(el) if el is not None else ""
        panel_amount = self._qr_panel_amount(el) if el is not None else ""
        self.d.switch_to.default_content()
        text = self.body_text()
        # 24 Dec 2026 live (Galaxy A37 ₹48,999): the order row said "scan the QR to pay ₹4000" - the first '₹' on the
        # whole page (an offer / discount line) was taken as the amount. The amount comes from the QR panel itself
        # (a labelled amount, never an offer / discount / cashback line), else the order total read before the press.
        total = str(total or "").replace(" ", "")
        unlabelled = panel_amount.startswith("~")
        amount = panel_amount.lstrip("~")
        if not amount or (unlabelled and total):
            amount = total
        elif total and re.sub(r"[^\d]", "", amount.split(".")[0]) != re.sub(r"[^\d]", "", total.split(".")[0]):
            self.log(f"[{self.name}] place_order: the QR panel says {amount}, the order total read before the press "
                     f"was {total}; the QR panel's amount is shown", "WARNING")
        timer = ""
        m = re.search(r"(?:expires?|valid|time left|remaining)[^\n]{0,40}?\b(\d{1,2}:\d{2})\b|\b(\d{1,2}:\d{2})\b\s*(?:min|mins|minutes)?",
                      text, re.I)
        if m:
            timer = re.sub(r"\s+", " ", m.group(0)).strip()[:60]
        order_id = self._order_id_from(self.d.current_url, text)
        source = "page" if order_id else ""
        if not order_id and self.order_code:
            order_id, source = self.order_code, "checkout code"
            self.log(f"[{self.name}] place_order: Samsung's QR shows no order number; the order number is the "
                     f"checkout's code {order_id} read on the payment step before the press", "INFO")
        data = {"qr_data_url": qr, "amount": amount or total, "order_id": order_id, "order_id_source": source,
                "timer_text": timer, "url": self.d.current_url, "qr_found_in": where, "url_before": before_url}
        if not qr:
            return self.result(step, FAILED, "'Place Order' WAS pressed but no QR was found: check the order by hand "
                               "(nothing else was pressed).", store_words=re.sub(r"\s+", " ", text)[:300], **data)
        return self.result(step, AWAITING_PAYMENT, f"Order placed; Samsung shows a UPI QR to pay {data['amount'] or '?'}"
                           + (f", order {order_id}" if order_id else "") + ". Waiting for the person to pay.",
                           store_words=re.sub(r"\s+", " ", text)[:200], **data)

    def read_order_status(self, order_id: str = "") -> StepResult:
        """Read only. A guest's order is visible on the page shown after 'Place Order' (this window). Samsung's guest
        lookup https://shop.samsung.com/in/mypage/orders asks for Order ID + Email ID/Phone Number + an OTP: that lookup is
        manual (the run never asks for or types an OTP). Signed-in order history: TODO with a Samsung account."""
        step = "read_order_status"
        url = self.d.current_url or ""
        text = self.body_text()
        found = self._order_id_from(url, text)
        lookup = ("Guest lookup is manual: https://shop.samsung.com/in/mypage/orders needs Order ID + Email ID/Phone "
                  "Number + OTP.")
        if order_id and order_id not in (text + url) and found != order_id:
            return self.result(step, UNSUPPORTED, f"Order {order_id} is not on this page. {lookup}", url=url,
                               lookup_url="https://shop.samsung.com/in/mypage/orders")
        if not (found or order_id):
            return self.result(step, UNSUPPORTED, f"No order on this page. {lookup}", url=url,
                               lookup_url="https://shop.samsung.com/in/mypage/orders")
        oid = order_id or found
        i = (text + " ").find(oid)
        near = re.sub(r"\s+", " ", text[max(0, i - 200): i + 300]) if i >= 0 else re.sub(r"\s+", " ", text[:400])
        m = re.search(r"(payment (?:pending|received|successful|failed)|awaiting payment|order (?:placed|confirmed|"
                      r"cancelled|failed)|thank you[^.]{0,60}|scan (?:the )?qr[^.]{0,40})", text, re.I)
        return self.result(step, OK, f"Order {oid}: {m.group(0) if m else 'status words not found on the page'}",
                           store_words=near[:300], order_id=oid, status_text=m.group(0) if m else "", url=url,
                           lookup_url="https://shop.samsung.com/in/mypage/orders", lookup_note=lookup)
