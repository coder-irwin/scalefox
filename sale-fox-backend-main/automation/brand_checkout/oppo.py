"""OPPO India store (https://www.oppo.com/in/) - brand checkout adapter.

Built 19 Dec 2026 from a hand-driven GUEST walk (notes + screenshots: analysis/brand_explore_2026-12-19/oppo/,
page snapshots: tests_data/brand/oppo/, flow write-up: docs/brand_stores/oppo.md). What was seen as a guest:

- product page: 'Color' and 'Storage' option groups (div[role=button] tiles; the chosen tile is marked active, a tile
  that cannot be bought with the other choice is marked outStock / shows 'Unavailable'); price bar at the bottom with
  'Add to cart' and 'Buy now' (a sold-out product shows a disabled 'Out of stock' button instead);
- delivery check: 'Add your location to check delivery time' opens 'Choose your location' with an
  'Enter 6-digit PIN Code' box and a 'Check' word; after it the section reads 'Delivery to 110001' + an ETA
  (a sold-out product read 'Delivery is unavailable');
- cart (/in/store/cart): 'Your Cart(N)' heading (N = total pieces), per line a stepper with aria-labels
  'Decrease <name> quantity' / 'Increase <name> quantity' / group '<name> quantity N', a 'Delete <name>' button that
  asks 'Are you sure to remove this item from your cart?' (No / Yes); store limit 20 pieces: the store said
  'Sorry, the total purchase quantity has reached the purchase limit!';
- 'Check out' as a guest opens OPPO's sign-in pop-up (iframe from id.oppo.com: 'Sign in with Google',
  'Don't have an account? Create', 'Other sign-in options' Email / Phone). No guest checkout.

Signed in (23 Dec 2026, profiles signed in on id.oppo.com from a plain Chrome window, then used in the app's
chromedriver window; evidence analysis/signin_setup_1223/oppo/): the store header shows the account nickname and avatar
(no store sign-in hand-off needed) and 'Check out' opens ONE page, /in/store/checkout/onepage ('Checkout'):
- 'Shipping Address' with the saved addresses (div.address-list-item, chosen = 'active', a select button with
  aria-pressed; 'Default' tag; full text unmasked here: '<line2>, <line1>, <city>, <state>, <PIN>', '+91 <mobile>') and
  '+ New address' / 'Edit'; with NO saved address the section is an inline 'Add new address' form instead;
- 'Billing address same as shipping address' (pre-ticked, left alone);
- 'GSTIN' box (input[name=gstin], max 15) 'Please insert your GSTIN here', 'Without GSTIN, the invoice would be retail.';
  the page also carries 'Cash on delivery would not be available if GSTIN is filled.';
- 'Shipping Method' ('Express Delivery ... Free'), 'Order Detail' (lines, '+ Add promo code', 'Points'), totals;
- footer: 'By placing this order, I agree to the Privacy Policy and Terms of Sale.' (no box to tick), 'Total ₹..' and
  the 'Place order' button. NO payment method is listed on this page: OPPO asks for it after 'Place order' (its
  payment page, payment.oppo.com, was NOT seen: pressing 'Place order' creates the order). So 'Place order' is the
  last click (final_review = FINAL_STEP there, never pressed) and read_payment_methods / select_payment say so.
- No 'Device environment not secure' or other bot check on any store page or the checkout (it only appeared on
  id.oppo.com's sign-in form in a chromedriver window).

Safety: this adapter never presses Buy now / Pay / Place order / Agree / Sign in / Create, never types anything except
a delivery pincode in the store's own pincode box and a GSTIN the request gives, and never touches the sign-in pop-up.
"""
from __future__ import annotations

import re
import time
from typing import Any, Dict, List, Optional

from . import saved_address
from .base import (BrandAdapter, StepResult, register, OK, FINAL_STEP, NEEDS_ACCOUNT, STORE_REFUSED, PAGE_CHANGED,
                   FAILED, UNSUPPORTED)

# words this adapter must never press, whatever the page calls them ('Agree & Continue' / 'Agree & Proceed' is the
# dialog the footer keeps for after 'Place order', 23 Dec 2026)
NEVER_PRESS = re.compile(r"\b(buy now|pay|place order|subscribe|join|save card|sign in|log ?in|create|verify now|"
                         r"use my location|agree)\b", re.I)
CHECKOUT_PATH = "/store/checkout/onepage"
# 23 Dec 2026: what OPPO's checkout says about paying (no payment list on it; the method is chosen after 'Place order')
PAYMENT_AFTER_PLACE_ORDER = ("OPPO's checkout page lists no payment methods: OPPO asks for the payment method only "
                             "after 'Place order' (pressing it creates the order), on its payment page payment.oppo.com "
                             "(seen 24 Dec 2026; payment_systems/brand_pay_pages.py continues there).")


def norm(s: str) -> str:
    """'Prism White | 8+256 GB' -> 'prismwhite8+256gb' (the store writes '6+256GB' and '6+256 GB' for different SKUs)."""
    return re.sub(r"[\s|/,()\-]+", "", str(s or "")).lower()


def squash(s: str) -> str:
    return re.sub(r"\s+", " ", str(s or "")).strip()


def safe_to_press(text: str) -> bool:
    return bool(text) and not NEVER_PRESS.search(text)


def lines_to_remove(items: List[Dict[str, Any]], keep_title: str) -> List[Dict[str, Any]]:
    """Cart lines that do not belong to keep_title. A line is kept when its name is in keep_title and every part of its
    variant ('Icy Blue | 6+256 GB') is in keep_title too; a keep_title with only the model name keeps every variant."""
    keep = norm(keep_title)
    out = []
    for it in items:
        name, variant = norm(it.get("title")), [norm(p) for p in str(it.get("variant") or "").split("|") if p.strip()]
        same_name = bool(name) and name in keep
        variant_named = any(p in keep for p in variant)
        if same_name and (all(p in keep for p in variant) or (not variant_named and keep == name)):
            continue
        out.append(it)
    return out


# --- page readers (JavaScript, run in the page) -----------------------------------------------------------------------

JS_OPTIONS = r"""
return [...document.querySelectorAll('.option-item')].map((e, i) => {
  const grp = e.closest('.option'); const h = grp && grp.querySelector('h2, h3, .title');
  const lab = e.querySelector('.label__title');
  const priceEl = e.querySelector('.label__price');
  const cls = ' ' + (e.className || '') + ' ';
  return {index: i, group: h ? h.innerText.trim() : '', label: (lab ? lab.innerText : e.innerText.split('\n')[0]).trim(),
          price: priceEl ? priceEl.innerText.replace(/\s+/g, ' ').trim() : '',
          active: cls.includes(' active '), out_of_stock: cls.includes(' outStock '),
          disabled: cls.includes(' disabled ') || /\bUnavailable\b/.test(e.innerText || '')};
});"""

JS_BAR = r"""
const bar = document.querySelector('.product-station__bar-container');
const btns = [...(bar || document).querySelectorAll('button')].map(b => ({
  text: (b.innerText || '').trim(), aria: b.getAttribute('aria-label') || '',
  disabled: b.disabled || b.getAttribute('aria-disabled') === 'true'}));
const price = bar && bar.querySelector('.price, .action-info');
const h1 = document.querySelector('h1');
const sku = document.querySelector('[selected-sku-code]');
return {buttons: btns, price: price ? price.innerText.replace(/\s+/g, ' ').trim() : '',
        title: h1 ? h1.innerText.trim() : '', sku: sku ? sku.getAttribute('selected-sku-code') : ''};"""

JS_CART = r"""
const heading = [...document.querySelectorAll('[role=heading]')].map(e => e.innerText.trim())
  .find(t => /^Your Cart/i.test(t)) || '';
const items = [...document.querySelectorAll('.cart-item')].map(c => {
  const t = c.querySelector('.name-title, [role=link]');
  const a = c.querySelector('.info-attr');
  const g = c.querySelector('[role=group][aria-label*="quantity"]');
  const m = g ? (g.getAttribute('aria-label') || '').match(/quantity\s+(\d+)\s*$/i) : null;
  const num = c.querySelector('.num');
  const p = c.querySelector('.price .now, .price');
  const del = c.querySelector('button[aria-label^="Delete "]');
  return {title: t ? t.innerText.trim() : '', variant: a ? a.innerText.trim() : '',
          quantity: m ? parseInt(m[1], 10) : (num ? parseInt(num.innerText, 10) : null),
          price: p ? p.innerText.trim() : '', delete_label: del ? del.getAttribute('aria-label') : '',
          available: !!c.closest('.cart-list__available')};
});
const total = [...document.querySelectorAll('.price-detail .form-item')].map(e =>
  [...e.children].map(c => c.innerText.trim()).filter(Boolean).join(' ') || e.innerText.replace(/\s+/g, ' ').trim());
const body = document.body ? document.body.innerText : '';
return {heading: heading, items: items, summary: total, empty: /No items in your cart/i.test(body),
        blocked: /The following items cannot go to checkout/i.test(
          [...document.querySelectorAll('.err-tip, [class*=err]')].filter(e => e.offsetParent !== null)
            .map(e => e.innerText).join(' '))};"""

JS_HEADER_COUNT = r"""
// header mini-cart: 'Your Cart (N)' counts LINES; each line carries 'xQ' (pieces). Return pieces, else lines.
let best = -1;
for (const box of document.querySelectorAll('.cart-box')) {
  const q = [...box.querySelectorAll('.product-item .sku-count')].map(e => parseInt((e.textContent || '').replace(/\D/g, ''), 10) || 0);
  if (q.length) best = Math.max(best, q.reduce((a, b) => a + b, 0));
}
if (best >= 0) return best;
const t = [...document.querySelectorAll('.cart-num')].map(e => e.textContent).join(' ');
const n = (t.match(/\((\d+)\)/g) || []).map(x => parseInt(x.slice(1), 10));
return n.length ? Math.max(...n) : -1;"""

JS_TOAST = r"""
// the store's pop-up messages (seen: div.oe-toast[role=status] 'Sorry, the total purchase quantity has reached the
// purchase limit!'); plain [role=status] is NOT used: the product page marks price labels ('Save ₹15,000') with it
return [...document.querySelectorAll('.oe-toast, .v-snackbar, [role=alert]')]
  .filter(e => e.getBoundingClientRect().height > 0)
  .map(e => e.innerText.replace(/\s+/g, ' ').trim()).filter(Boolean).join(' | ');"""

JS_CHECKOUT = r"""
// /in/store/checkout/onepage, seen signed in 23 Dec 2026
const vis = e => !!e && e.getClientRects().length > 0;
const t = e => (e ? (e.innerText || e.textContent || '') : '').replace(/\s+/g, ' ').trim();
const heading = [...document.querySelectorAll('[role=heading]')].map(t).find(x => /^Checkout$/i.test(x)) || '';
const ship = document.querySelector('.shipping-address');
const addresses = [...document.querySelectorAll('.shipping-address .address-list-item')].map((e, i) => ({
  index: i, name: t(e.querySelector('.name')), location: t(e.querySelector('.location')),
  tel: t(e.querySelector('.tel')), is_default: /\bDefault\b/.test(t(e.querySelector('.tag'))),
  active: (' ' + e.className + ' ').includes(' active ') ||
          (!!e.querySelector('.select-action') && e.querySelector('.select-action').getAttribute('aria-pressed') === 'true')}));
// no saved address: the section is an inline 'Add new address' form (name / tel / address-line1 / postal-code boxes)
const addForm = !addresses.length && !![...document.querySelectorAll('input[name="address-line1"], input[name="postal-code"]')].find(vis);
const g = document.querySelector('input[name=gstin]');
const gstBox = g ? g.closest('article.gstin, .gstin') : null;
const gstErr = gstBox ? [...gstBox.querySelectorAll('[class*=error], [class*=err], [role=alert]')].filter(vis).map(t).filter(Boolean) : [];
const items = [...document.querySelectorAll('.order-products .product-item')].map(e => ({
  title: t(e.querySelector('.product-display-name span')), attrs: t(e.querySelector('.product-attrs')),
  quantity: parseInt(t(e.querySelector('.product-quantity')).replace(/\D/g, ''), 10) || null,
  price: t(e.querySelector('.now-price'))}));
const foot = document.querySelector('.footer-bar');
const btn = foot ? [...foot.querySelectorAll('button.footer-button, .footer-price button')].find(vis) : null;
const priceInfo = foot ? foot.querySelector('.price-info') : null;
const total = priceInfo ? t(priceInfo.querySelector('div')) : '';
const errors = [...document.querySelectorAll('.checkout-page [role=alert], .checkout-page [class*=error-tip], .checkout-page .err-tip')]
  .filter(vis).map(t).filter(Boolean);
return {heading, has_shipping: !!ship, addresses, add_form: addForm,
        gstin: g ? {present: vis(g), value: g.value || '', maxlength: g.maxLength, errors: gstErr,
                    note: t(gstBox && gstBox.querySelector('.text-tips'))} : null,
        shipping: t(document.querySelector('.shipping-method-list')),
        items, summary: t(document.querySelector('.price-detail')),
        terms: t(foot && foot.querySelector('.footer-link')), total,
        save: t(priceInfo && priceInfo.querySelector('.save-amt')),
        button: btn ? {text: t(btn), disabled: !!btn.disabled || btn.getAttribute('aria-disabled') === 'true'} : null,
        errors, toast: [...document.querySelectorAll('.oe-toast')].filter(vis).map(t).filter(Boolean).join(' | ')};"""


@register
class OppoAdapter(BrandAdapter):
    key = "oppo"
    name = "OPPO"
    home = "https://www.oppo.com/in/"
    cart_url = "https://www.oppo.com/in/store/cart"
    guest_checkout = False        # seen 19 Dec 2026: 'Check out' as a guest opens the id.oppo.com sign-in pop-up
    gst_supported = True          # seen 23 Dec 2026 (signed in): 'GSTIN' box on the checkout page (not typed live)
    payment_methods_seen = ()     # none: the checkout lists no methods; OPPO asks after 'Place order' (not pressed)
    final_button_text = "Place order"   # the checkout's last button (seen 23 Dec 2026, never pressed)
    max_quantity_seen = 20        # cart stopped at 20 with the store's purchase-limit message (guest cart)

    wait_s = 20.0                 # longest wait for one page change (tests lower it)

    def __init__(self, driver, log=lambda m, lvl="INFO": None, request: Optional[Dict[str, Any]] = None):
        super().__init__(driver, log, request)
        self.product_title = ""
        self.product_url = ""
        self.wanted_variant: Dict[str, Any] = {}

    # --- small helpers --------------------------------------------------------------------------------------------
    def js(self, script: str, *args):
        return self.d.execute_script(script, *args)

    def wait_for(self, cond, timeout: Optional[float] = None, every: float = 0.3):
        end = time.time() + (self.wait_s if timeout is None else timeout)
        looked_again = False
        # 24 Dec 2026 live: a driver call to a slow Chrome hung ~45 s and came back blank, so the deadline passed with
        # no real look at the page (the cart HAD opened). After a check that itself took > 5 s, look once more.
        while True:
            t0 = time.time()
            try:
                v = cond()
            except Exception:  # noqa: BLE001 - page still changing
                v = None
            if v:
                return v
            if time.time() >= end:
                if time.time() - t0 > 5 and not looked_again:
                    looked_again = True
                    continue
                return None
            time.sleep(every)

    def press(self, el) -> bool:
        text = squash(el.text or el.get_attribute("aria-label") or "")
        if not safe_to_press(text):
            raise RuntimeError(f"refused to press '{text}'")
        try:
            self.js("arguments[0].scrollIntoView({block:'center'})", el)
        except Exception:  # noqa: BLE001
            pass
        try:
            el.click()
        except Exception:  # noqa: BLE001 - covered by a floating chat badge etc.
            self.js("arguments[0].click()", el)
        return True

    def visible_buttons(self, text: str, root=None):
        root = root or self.d
        xp = f".//button[normalize-space(.)={xpath_literal(text)}]"
        return [b for b in root.find_elements("xpath", xp) if b.is_displayed()]

    def close_cookie_banner(self) -> bool:
        """OPPO's cookie note has no reject / necessary-only choice, only a close (X). Closing it is all we do."""
        try:
            return bool(self.js(r"""
              const tip = document.querySelector('.cp-cookie-tip');
              if (!tip || getComputedStyle(tip).display === 'none') return false;
              const x = tip.querySelector('.cookie-tip-close, .close, [aria-label*=lose]');
              if (!x) return false;
              x.dispatchEvent(new MouseEvent('click', {bubbles: true})); return true;"""))
        except Exception:  # noqa: BLE001
            return False

    def toast(self) -> str:
        try:
            return self.js(JS_TOAST) or ""
        except Exception:  # noqa: BLE001
            return ""

    def header_cart_count(self) -> int:
        try:
            return int(self.js(JS_HEADER_COUNT))
        except Exception:  # noqa: BLE001
            return -1

    def options(self) -> List[Dict[str, Any]]:
        return self.js(JS_OPTIONS) or []

    def bar(self) -> Dict[str, Any]:
        return self.js(JS_BAR) or {}

    def cart(self) -> Dict[str, Any]:
        return self.js(JS_CART) or {}

    def account_state(self) -> str:
        """'guest' / 'signed_in' / 'unknown' from the header, without opening anything.
        Seen as a guest (19 Dec): account menu says 'Hi, Friends' with 'Sign up' / 'Sign in' ('Log out' hidden); the
        header avatar img.nav-avatar (v-show=isLogin) has style display:none; 'Sign in to synchronize your shopping
        cart' (div.no-sign, v-show=noLogin) is not hidden. Seen signed in (23 Dec 2026, 3 profiles): the avatar is shown,
        the menu names the account (its OPPO nickname, e.g. 'NickName113…') and the 'Sign in to synchronize' line has
        style display:none."""
        try:
            m = self.js(r"""
              const shown = e => e && (e.style.display !== 'none');
              const avatar = [...document.querySelectorAll('img.nav-avatar')].some(shown);
              const friends = [...document.querySelectorAll('.user-name p, p.user-name')]
                .some(e => /^Hi,\s*Friends$/i.test((e.textContent || '').trim()));
              const syncLine = [...document.querySelectorAll('.no-sign, .login-tip')].some(shown);
              const any = document.querySelector('img.nav-avatar, .user-name, .no-sign, .login-tip');
              return {avatar, friends, syncLine, any: !!any};""") or {}
        except Exception:  # noqa: BLE001
            return "unknown"
        if not m.get("any"):
            return "unknown"
        if m.get("friends") or (m.get("syncLine") and not m.get("avatar")):
            return "guest"
        if m.get("avatar") and not m.get("syncLine"):
            return "signed_in"
        return "unknown"

    def settle(self, timeout: float = 8.0) -> None:
        """Waits until the cart's lines and totals read the same twice in a row (they lag a quantity change)."""
        last = [None]

        def same():
            now = repr(self.cart())
            ok = now == last[0]
            last[0] = now
            return ok
        self.wait_for(same, timeout=timeout, every=0.8)

    def sign_in_wall(self) -> str:
        """The store's own words when OPPO's sign-in pop-up (iframe from id.oppo.com) is open, else ''."""
        frames = [f for f in self.d.find_elements("css selector", "iframe")
                  if re.search(r"heytap_popper_login", f.get_attribute("id") or "")
                  or "id.oppo.com" in (f.get_attribute("src") or "") + (f.get_attribute("data-original-src") or "")]
        frames = [f for f in frames if f.is_displayed()]
        if not frames and "id.oppo.com" not in (self.d.current_url or ""):
            return ""
        words = ""
        if frames:
            try:
                self.d.switch_to.frame(frames[0])
                words = self.wait_for(lambda: squash(self.body_text()), timeout=min(self.wait_s, 8)) or ""
            except Exception:  # noqa: BLE001
                words = ""
            finally:
                self.d.switch_to.default_content()
        else:
            words = squash(self.body_text())
        return words[:300] or "OPPO sign-in pop-up (id.oppo.com)"

    # --- steps ------------------------------------------------------------------------------------------------------
    def open_product(self, url: str) -> StepResult:
        step = "open_product"
        self.product_url = url
        try:
            self.d.get(url)
        except Exception as exc:  # noqa: BLE001
            return self.result(step, FAILED, f"could not open {url}: {exc.__class__.__name__}")
        bar = self.wait_for(lambda: (lambda b: b if b.get("title") and b.get("buttons") else None)(self.bar()))
        if bar and not bar.get("price"):   # the price bar fills a moment after the buttons
            bar = self.wait_for(lambda: (lambda b: b if b.get("price") else None)(self.bar()), timeout=5) or bar
        self.close_cookie_banner()
        if not bar:
            words = squash(self.body_text())[:200]
            if re.search(r"captcha|are you a robot|access denied|unusual traffic", words, re.I):
                return self.result(step, STORE_REFUSED, "bot check on the product page", store_words=words)
            return self.result(step, PAGE_CHANGED, "no product title / price bar found on the product page",
                               store_words=words)
        self.product_title = bar["title"]
        texts = [b["text"] for b in bar["buttons"]]
        return self.result(step, OK, f"{bar['title']} - {bar.get('price', '')}", title=bar["title"],
                           price=bar.get("price", ""), sku=bar.get("sku", ""), buttons=texts,
                           in_stock=not any(t.lower() == "out of stock" for t in texts),
                           options=self.options())

    def choose_variant(self, wanted: Dict[str, Any]) -> StepResult:
        """wanted: {'color': 'Icy Blue', 'storage': '6+256 GB'} (also 'colour', 'ram', 'memory', 'variant', 'size'), or
        {'title': 'OPPO K14 5G Icy Blue 6+256 GB'} - then each group's option named in the title is chosen.
        Any other key (e.g. 'text', 'model') is ignored, never read as a group name."""
        step = "choose_variant"
        self.wanted_variant = dict(wanted or {})
        opts = self.options()
        if not opts:
            return self.result(step, PAGE_CHANGED, "no Color / Storage options on the product page")
        groups = []
        for o in opts:
            if o["group"] not in groups:
                groups.append(o["group"])
        plan = []   # (group, wanted label)
        aliases = {"color": "color", "colour": "color", "storage": "storage", "ram": "storage", "memory": "storage",
                   "variant": "storage", "size": "storage"}
        ignored = []
        for k, v in (wanted or {}).items():
            if not v or k == "title":
                continue
            g = aliases.get(str(k).lower())
            if not g:
                # 19 Dec 2026 (dashboard run): the service passed {'title', 'text'} and 'text' was taken as a group;
                # only the documented keys name a group, anything else is ignored (and logged)
                ignored.append(str(k))
                continue
            match = next((x for x in groups if x.lower().startswith(g[:5])), None)
            if not match:
                return self.result(step, PAGE_CHANGED, f"no '{k}' group on the page (groups: {', '.join(groups)})")
            plan.append((match, str(v)))
        if wanted.get("title") and not plan:
            title = str(wanted["title"])
            for g in groups:
                labels = [o["label"] for o in opts if o["group"] == g]
                exact = [l for l in labels if l.lower() in title.lower()]
                loose = [l for l in labels if norm(l) and norm(l) in norm(title)]
                pick = max(exact or loose or [""], key=len)
                if pick:
                    plan.append((g, pick))
        if ignored:
            self.log(f"[{self.name}] choose_variant: ignored unknown key(s) {', '.join(ignored)}", "INFO")
        if not plan:
            return self.result(step, FAILED, "no colour / storage asked for", ignored=ignored)
        plan.sort(key=lambda p: 0 if p[0].lower().startswith("colo") else 1)   # colour first: it changes storage
        chosen = {}
        for group, label in plan:
            res = self._pick(group, label)
            if isinstance(res, StepResult):
                return res
            chosen[group] = res
        # verify every choice is still active (picking a colour can move the storage) and can be bought
        opts = self.options()
        for group, label in chosen.items():
            o = next((x for x in opts if x["group"] == group and x["label"] == label), None)
            if not o or not o["active"]:
                return self.result(step, FAILED, f"'{label}' did not stay chosen in {group}")
            if o["disabled"] or o["out_of_stock"]:
                return self.result(step, STORE_REFUSED, f"{group} '{label}' cannot be bought with this choice",
                                   store_words="Unavailable" if o["disabled"] else "Out of stock")
        bar = self.bar()
        texts = [b["text"] for b in bar.get("buttons", [])]
        if any(t.lower() == "out of stock" for t in texts):
            return self.result(step, STORE_REFUSED, "the chosen variant is out of stock", store_words="Out of stock")
        return self.result(step, OK, ", ".join(f"{g}: {l}" for g, l in chosen.items()) + f" - {bar.get('price', '')}",
                           chosen=chosen, price=bar.get("price", ""), sku=bar.get("sku", ""))

    def _pick(self, group: str, label: str):
        opts = [o for o in self.options() if o["group"] == group]
        exact = [o for o in opts if squash(o["label"]).lower() == squash(label).lower()]
        loose = [o for o in opts if norm(o["label"]) == norm(label)]
        cands = exact or loose
        if not cands:
            return self.result("choose_variant", FAILED, f"{group} '{label}' is not offered "
                               f"(the page has: {', '.join(o['label'] for o in opts)})")
        # '6+256GB' and '6+256 GB' can both exist: prefer the one already chosen, then one that can be bought
        o = sorted(cands, key=lambda x: (not x["active"], x["disabled"], x["out_of_stock"]))[0]
        if o["active"]:
            return o["label"]
        if o["disabled"]:
            return self.result("choose_variant", STORE_REFUSED, f"{group} '{o['label']}' is not sold with this choice",
                               store_words="Unavailable")
        el = self.d.find_elements("css selector", ".option-item")[o["index"]]
        self.press(el)
        ok = self.wait_for(lambda: next((x["active"] for x in self.options()
                                         if x["group"] == group and x["label"] == o["label"]), False), timeout=8)
        if not ok:
            return self.result("choose_variant", FAILED, f"clicked {group} '{o['label']}' but it was not chosen")
        return o["label"]

    # 24 Dec 2026 live (signed in, K14 5G Icy Blue 6+256, in stock with 'Add to cart' / 'Buy now'): set_pincode ran in
    # the same second as choose_variant and stopped with "no delivery to 110001", although a helper had seen 'Delivery to
    # 110001 ... Priority Delivery Monday' on that page earlier. The section is redrawn for the newly chosen SKU and its
    # ETA arrives a moment later; one early read (or a hidden copy of the section) is not OPPO saying "no delivery".
    # So: only VISIBLE delivery text counts, a no-delivery message must still be there after the section settles
    # (pin_settle_s) and is quoted; no checker / no result on the page -> UNSUPPORTED (an optional step: the run goes on
    # and OPPO checks the saved address at checkout).
    NO_DELIVERY_RX = re.compile(r"delivery is (?:currently )?unavailable|(?:is|are) not deliverable|not deliverable to|"
                                r"cannot be delivered|can't be delivered|not serviceable|unserviceable|"
                                r"(?:does|do) not deliver|doesn't deliver|unable to deliver|no delivery (?:available|to)",
                                re.I)
    ETA_RX = re.compile(r"\b(?:priority|standard|express|free|fast) delivery\b|\border by\b|"
                        r"\b(?:mon|tue|wed|thu|fri|sat|sun)[a-z]*,?\s+[A-Z][a-z]{2,8}\s+\d{1,2}\b|"
                        r"\bget it (?:by|on)\b|\bdelivered (?:by|in|on)\b", re.I)
    pin_settle_s = 8.0            # how long a no-delivery message must stay before it is taken as OPPO's answer
    _DELIVERY_JS = r"""const vis = e => e.getClientRects().length > 0 && getComputedStyle(e).visibility !== 'hidden';
      return [...document.querySelectorAll('.product-delivery')].filter(vis).map(e => e.innerText || '')
        .join('\n');"""

    def _delivery_raw(self) -> str:
        """The visible Delivery section's text, one line per line on screen."""
        try:
            return str(self.js(self._DELIVERY_JS) or "")
        except Exception:  # noqa: BLE001
            return ""

    def _delivery_words(self) -> str:
        return squash(self._delivery_raw())

    def _no_delivery_quote(self, text: str) -> str:
        """OPPO's own no-delivery line in `text` (as shown on screen, '' when there is none)."""
        for line in str(text or "").splitlines():
            line = squash(line)
            if line and self.NO_DELIVERY_RX.search(line):
                return line[:200]
        return ""

    def _no_pin_check(self, pin: str, why: str, words: str = "") -> StepResult:
        return self.result("set_pincode", UNSUPPORTED,
                           f"{why}; no delivery answer for {pin} on the product page, so the run goes on (OPPO checks "
                           "the saved address at checkout)", store_words=words[:200])

    def _close_dialog(self, dlg) -> None:
        """Close 'Choose your location' with its own close (X) / Escape (never 'Use my location' or 'Sign in')."""
        try:
            x = [e for e in dlg.find_elements("css selector", "[aria-label*=lose], .close, .v-dialog__close, "
                                              "button.dialog-close, .icon-close") if e.is_displayed()]
            if x and safe_to_press(squash(x[0].text or x[0].get_attribute("aria-label") or "")):
                self.js("arguments[0].click()", x[0])
            else:
                from selenium.webdriver.common.keys import Keys
                dlg.send_keys(Keys.ESCAPE)
        except Exception:  # noqa: BLE001
            pass

    def _settled_delivery(self, pin: str) -> StepResult:
        """Reads the Delivery section until it shows an ETA (OK) or a no-delivery message that stays for pin_settle_s
        (STORE_REFUSED, quoted). Neither: OK with a note (the PIN is shown, no ETA)."""
        step = "set_pincode"
        settle = max(0.5, float(self.pin_settle_s))
        end = time.time() + settle
        raw = self._delivery_raw()
        while True:
            words = squash(raw)
            if re.search(rf"Delivery to {pin}\b", words) and self.ETA_RX.search(words) \
                    and not self.NO_DELIVERY_RX.search(words):
                return self.result(step, OK, words[:160], delivery=words[:200])
            if time.time() >= end:
                break
            time.sleep(0.4)
            raw = self._delivery_raw() or raw
        quote = self._no_delivery_quote(raw)
        if quote:
            return self.result(step, STORE_REFUSED, f"OPPO shows no delivery to {pin}: '{quote}'",
                               store_words=quote[:200], delivery=words[:200])
        if not words:
            return self._no_pin_check(pin, "the Delivery section went away")
        return self.result(step, OK, f"{words[:120]} (no delivery date shown yet; OPPO checks the address at checkout)",
                           delivery=words[:200], note="no ETA shown")

    def set_pincode(self, pincode: str) -> StepResult:
        """Uses only the store's own delivery checker ('Add your location to check delivery time' -> 'Enter 6-digit
        PIN Code' -> 'Check'). Never presses 'Use my location' or 'Sign in to see my address'. Refuses ONLY when OPPO
        shows an explicit no-delivery message (quoted); no checker / no answer -> UNSUPPORTED (the run goes on)."""
        step = "set_pincode"
        pin = re.sub(r"\D", "", str(pincode or ""))
        if len(pin) != 6:
            return self.result(step, FAILED, f"'{pincode}' is not a 6-digit pincode")
        words = self.wait_for(self._delivery_words, timeout=min(4.0, self.wait_s)) or ""
        if not words:
            return self._no_pin_check(pin, "no Delivery section is visible on the product page")
        if not re.search(rf"Delivery to {pin}\b", words):
            self.close_cookie_banner()
            opener = (self.visible_buttons("Add your location to check delivery time")
                      or [b for b in self.d.find_elements("css selector", ".product-delivery button")
                          if b.is_displayed() and squash(b.text) == "Edit"])
            if not opener:
                # a no-delivery message shown for another / no PIN is not OPPO's answer for this PIN
                return self._no_pin_check(pin, "no 'Add your location' / 'Edit' in the Delivery section", words)
            self.press(opener[0])
            dlg = self.wait_for(lambda: next((e for e in self.d.find_elements("css selector", "[role=dialog]")
                                              if e.is_displayed() and "Choose your location" in e.text), None), 8)
            if not dlg:
                return self._no_pin_check(pin, "'Choose your location' did not open", words)
            # the box is a 1-char-wide Vuetify input: Selenium calls it 'not displayed' although it is on screen
            box = self.wait_for(lambda: dlg.find_elements(
                "css selector", "input[autocomplete='postal-code'], input[maxlength='6']"), timeout=8)
            if not box:
                self._close_dialog(dlg)
                return self._no_pin_check(pin, "no 'Enter 6-digit PIN Code' box in 'Choose your location'")
            try:
                box[0].click()
            except Exception:  # noqa: BLE001
                self.js("arguments[0].focus()", box[0])
            box[0].clear()
            box[0].send_keys(pin)
            if (box[0].get_attribute("value") or "") != pin:
                self._close_dialog(dlg)
                return self._no_pin_check(pin, f"the pincode box did not take {pin}")
            check = [c for c in dlg.find_elements("xpath", ".//*[normalize-space(text())='Check']") if c.is_displayed()]
            if not check:
                self._close_dialog(dlg)
                return self._no_pin_check(pin, "no 'Check' next to the pincode box")
            self.press(check[0])
            done = self.wait_for(lambda: re.search(rf"Delivery to {pin}\b", self._delivery_words()), timeout=12)
            if not done:
                said = ""
                try:
                    said = (dlg.text or "") if dlg.is_displayed() else ""
                except Exception:  # noqa: BLE001
                    pass
                quote = self._no_delivery_quote(said)
                said = squash(said)
                if quote:
                    self._close_dialog(dlg)
                    return self.result(step, STORE_REFUSED, f"OPPO shows no delivery to {pin}: '{quote}'",
                                       store_words=quote[:200])
                self._close_dialog(dlg)
                return self._no_pin_check(pin, f"OPPO did not show 'Delivery to {pin}' after 'Check'", said)
        return self._settled_delivery(pin)

    def add_to_cart(self) -> StepResult:
        step = "add_to_cart"
        bar = self.bar()
        if not bar.get("title") and self.product_url:
            # base.run_checkout opens the cart before add_to_cart when no keep_title is given: go back to the
            # product page (and the same colour / storage) first
            r = self.open_product(self.product_url)
            if not r.ok:
                return r
            if self.wanted_variant:
                r = self.choose_variant(self.wanted_variant)
                if not r.ok:
                    return r
            bar = self.bar()
        self.close_cookie_banner()
        texts = [b["text"] for b in bar.get("buttons", [])]
        if any(t.lower() == "out of stock" for t in texts):
            return self.result(step, STORE_REFUSED, "the product is out of stock", store_words="Out of stock")
        btns = self.visible_buttons("Add to cart")
        if not btns:
            return self.result(step, PAGE_CHANGED, "no 'Add to cart' button on the product page",
                               buttons=texts)
        before = self.header_cart_count()
        self.press(btns[0])
        said = []

        def changed():
            t = self.toast()
            if t and t not in said:
                said.append(t)
            n = self.header_cart_count()
            return n if (before >= 0 and n > before) else None
        if before < 0:
            # header count not readable: check the cart page itself for this product instead
            time.sleep(3)
            wall = self.sign_in_wall()
            if wall:
                return self.result(step, NEEDS_ACCOUNT, "the store asked to sign in", store_words=wall)
            if said or self.toast():
                return self.result(step, STORE_REFUSED, "the store did not add the item",
                                   store_words=" | ".join(said) or self.toast())
            r = self.open_cart()
            title = norm(self.product_title)
            if r.ok and any(norm(i.get("title")) == title for i in r.data.get("items") or []):
                return self.result(step, OK, f"'{self.product_title}' is in the cart (checked on the cart page)",
                                   items=r.data.get("items"))
            return self.result(step, FAILED, "'Add to cart' pressed but the product is not in the cart")
        after = self.wait_for(changed, timeout=15)
        if after:
            return self.result(step, OK, f"cart now holds {after} piece(s) (was {before})", cart_count=after, before=before)
        wall = self.sign_in_wall()
        if wall:
            return self.result(step, NEEDS_ACCOUNT, "the store asked to sign in", store_words=wall)
        if said:
            return self.result(step, STORE_REFUSED, "the store did not add the item", store_words=" | ".join(said))
        return self.result(step, FAILED, f"'Add to cart' pressed but the cart count stayed {before}")

    cart_wait_factor = 3.0        # the cart is polled for wait_s x this (60 s live) after its page load

    def open_cart(self) -> StepResult:
        """Opens /in/store/cart and waits for 'Your Cart' with its lines (or 'No items'). 24 Dec 2026 live: on 2 of 3
        runs the cart page outlasted the page-load limit (TimeoutException) and did load on a retry, so a load timeout
        is not the end: the page is polled (wait_s x cart_wait_factor) and loaded once more if it still shows no cart."""
        step = "open_cart"
        drawn = lambda: (lambda x: x if x.get("heading") and (x.get("items") or x.get("empty")) else None)(self.cart())
        c = None
        for attempt in (1, 2):
            try:
                self.d.get(self.cart_url)
            except Exception as exc:  # noqa: BLE001
                if "timeout" not in exc.__class__.__name__.lower():
                    return self.result(step, FAILED, f"could not open the cart: {exc.__class__.__name__}")
                self.log(f"[OPPO] open_cart: the cart page was still loading at the page-load limit "
                         f"({exc.__class__.__name__}, try {attempt} of 2); waiting for it to draw", "WARNING")
            c = self.wait_for(drawn, timeout=self.wait_s * self.cart_wait_factor, every=0.5)
            if c:
                break
            if attempt == 1:
                self.log("[OPPO] open_cart: no cart drawn yet; loading the cart page once more", "WARNING")
        self.close_cookie_banner()
        if not c:
            return self.result(step, PAGE_CHANGED, "no 'Your Cart' heading / cart lines found",
                               store_words=squash(self.body_text())[:200])
        pieces = sum(i.get("quantity") or 0 for i in c["items"])
        return self.result(step, OK, f"{c['heading']}: {len(c['items'])} line(s), {pieces} piece(s)",
                           items=c["items"], empty=bool(c["empty"]), heading=c["heading"], summary=c["summary"])

    def clean_cart(self, keep_title: str) -> StepResult:
        """Removes every cart line that is not keep_title (Delete <name> -> 'Yes'). Keeps the matching line as is."""
        step = "clean_cart"
        c = self.cart()
        if not c.get("heading"):
            r = self.open_cart()
            if not r.ok:
                return r
            c = self.cart()
        removed = []
        for _ in range(15):
            drop = lines_to_remove(c.get("items") or [], keep_title)
            if not drop:
                break
            it = drop[0]
            btn = [b for b in self.d.find_elements("css selector", "button[aria-label^='Delete ']")
                   if b.get_attribute("aria-label") == it.get("delete_label")]
            if not btn:
                return self.result(step, PAGE_CHANGED, f"no delete button for '{it.get('title')}'", removed=removed)
            n_before = len(c["items"])
            self.press(btn[0])
            dlg = self.wait_for(lambda: next((e for e in self.d.find_elements("css selector", "[role=dialog]")
                                              if e.is_displayed() and "remove this item" in e.text), None), 6)
            if not dlg:
                return self.result(step, PAGE_CHANGED, "the 'remove this item' question did not open", removed=removed)
            yes = self.visible_buttons("Yes", dlg)
            if not yes:
                return self.result(step, PAGE_CHANGED, "no 'Yes' in the remove question", removed=removed)
            self.press(yes[0])
            c2 = self.wait_for(lambda: (lambda x: x if len(x.get("items") or []) < n_before else None)(self.cart()), 10)
            if not c2:
                return self.result(step, FAILED, f"'{it.get('title')}' is still in the cart after 'Yes'",
                                   store_words=self.toast(), removed=removed)
            removed.append(f"{it.get('title')} ({it.get('variant')})")
            c = c2
        left = c.get("items") or []
        if lines_to_remove(left, keep_title):
            return self.result(step, FAILED, "other items are still in the cart", removed=removed, items=left)
        return self.result(step, OK, f"removed {len(removed)} line(s); {len(left)} line(s) left", removed=removed,
                           items=left)

    def _line(self, items: List[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
        keep = self.req.get("keep_title") or self.req.get("title") or self.product_title
        if keep:
            mine = [i for i in items if i not in lines_to_remove(items, keep)]
            if mine:
                return mine[0]
        return items[0] if len(items) == 1 else None

    def set_quantity(self, quantity: int) -> StepResult:
        """Presses the cart line's + / - until it shows `quantity` (the store has no typing box). The store stopped a
        guest cart at 20 pieces in total with 'Sorry, the total purchase quantity has reached the purchase limit!'."""
        step = "set_quantity"
        want = int(quantity or 1)
        c = self.cart()
        if not c.get("heading"):
            r = self.open_cart()
            if not r.ok:
                return r
            c = self.cart()
        line = self._line(c.get("items") or [])
        if not line:
            return self.result(step, FAILED, "could not tell which cart line to change", items=c.get("items"))
        name = line["title"]

        def qty():
            for i in self.cart().get("items") or []:
                if i["title"] == name and i["variant"] == line["variant"]:
                    return i["quantity"]
            return None
        def agreed():
            # the 'Your Cart(N)' heading follows the store's answer one beat after the stepper: wait for it
            x = self.cart()
            m = re.search(r"\((\d+)\)", x.get("heading", ""))
            return bool(m) and int(m.group(1)) == sum(i.get("quantity") or 0 for i in x.get("items") or [])
        misses = 0
        for _ in range(want + 30):
            self.wait_for(agreed, timeout=6, every=0.2)
            now = qty()
            if now is None:
                return self.result(step, PAGE_CHANGED, f"'{name}' left the cart while changing quantity")
            if now == want:
                break
            label = f"{'Increase' if now < want else 'Decrease'} {name} quantity"
            btn = [b for b in self.d.find_elements("css selector", "button[aria-label]")
                   if b.get_attribute("aria-label") == label]
            if not btn:
                return self.result(step, PAGE_CHANGED, f"no '{label}' button")
            if btn[0].get_attribute("disabled"):
                return self.result(step, STORE_REFUSED, f"the store stopped at {now}",
                                   store_words=self.toast() or f"'{label}' is greyed out", quantity=now)
            old_toast = ""
            if self.toast():   # let an earlier message fade out first
                self.wait_for(lambda: not self.toast(), timeout=6)
                old_toast = self.toast()
            self.press(btn[0])
            said = []

            def moved():
                t = self.toast()
                if t and t != old_toast:   # an earlier message still fading out is not an answer to this press
                    said.append(t)
                    return "toast"
                q = qty()
                return q if q is not None and q != now else None
            nxt = self.wait_for(moved, timeout=6, every=0.15)
            if said:
                # seen live: the stepper shows 21 for a moment, then the store puts it back to 20 with
                # 'Sorry, the total purchase quantity has reached the purchase limit!'
                self.wait_for(agreed, timeout=6, every=0.2)
                self.settle(timeout=5)
                return self.result(step, STORE_REFUSED, f"the store kept the quantity at {qty()}",
                                   store_words=" | ".join(dict.fromkeys(said)), quantity=qty(), wanted=want)
            if nxt is None:
                misses += 1
                if misses >= 2:   # one ignored press was seen live while the cart was still saving; two is a fault
                    return self.result(step, FAILED, f"pressed '{label}' twice but the quantity stayed {now}",
                                       quantity=now)
                continue
            misses = 0
        self.wait_for(agreed, timeout=8)
        self.settle()
        final = qty()
        if final != want:   # the store can put the number back after showing it (see above)
            words = self.toast()
            return self.result(step, STORE_REFUSED if words else FAILED, f"quantity is {final}, wanted {want}",
                               store_words=words, quantity=final, wanted=want)
        c = self.cart()
        return self.result(step, OK, f"'{name}' quantity {want}", quantity=want, summary=c.get("summary"))

    def start_checkout(self) -> StepResult:
        step = "start_checkout"
        c = self.cart()
        if not c.get("heading"):
            r = self.open_cart()
            if not r.ok:
                return r
            c = self.cart()
        if c.get("empty") or not c.get("items"):
            return self.result(step, FAILED, "the cart is empty")
        if c.get("blocked"):
            return self.result(step, STORE_REFUSED, "an item cannot go to checkout",
                               store_words="The following items cannot go to checkout.")
        want = self.req.get("quantity")
        line = self._line(c["items"])
        if isinstance(want, int) and want >= 1 and line and line.get("quantity") != want:
            r = self.set_quantity(want)
            if not r.ok:
                return r
        self.settle()
        btn = self.wait_for(lambda: self.visible_buttons("Check out"), timeout=10)
        if not btn:
            return self.result(step, PAGE_CHANGED, "no 'Check out' button on the cart page")
        start_url = self.d.current_url
        self.press(btn[0])

        def moved():
            if self.sign_in_wall():
                return "wall"
            if self.d.current_url != start_url and "/store/cart" not in self.d.current_url:
                return "page"
            t = self.toast()
            return f"toast:{t}" if t else None
        what = self.wait_for(moved, timeout=8)
        if not what:
            # seen live 19 Dec: a press right after a quantity change was ignored once; press 'Check out' once more
            again = self.visible_buttons("Check out")
            if again:
                self.log("[OPPO] start_checkout: no reaction, pressing 'Check out' once more", "INFO")
                self.press(again[0])
            what = self.wait_for(moved)
        if what == "wall":
            return self.result(step, OK, "pressed 'Check out'; the store opened its sign-in pop-up", sign_in=True)
        if what == "page":
            return self.result(step, OK, f"pressed 'Check out'; now at {self.d.current_url[:120]}",
                               url=self.d.current_url)
        if what and what.startswith("toast:"):
            return self.result(step, STORE_REFUSED, "the store did not start checkout", store_words=what[6:])
        return self.result(step, FAILED, "pressed 'Check out' but nothing happened")

    def checkout(self) -> Dict[str, Any]:
        try:
            return self.js(JS_CHECKOUT) or {}
        except Exception:  # noqa: BLE001
            return {}

    def on_checkout(self) -> bool:
        return CHECKOUT_PATH in (self.d.current_url or "")

    def _checkout_ready(self, timeout: Optional[float] = None) -> Dict[str, Any]:
        """The checkout page once its address section (saved list or the inline add form) and footer are drawn."""
        return self.wait_for(lambda: (lambda c: c if c.get("heading") and c.get("button")
                                      and (c.get("addresses") or c.get("add_form")) else None)(self.checkout()),
                             timeout=timeout) or {}

    def sign_in_check(self) -> StepResult:
        step = "sign_in_check"
        wall = self.sign_in_wall()
        if wall:
            return self.result(step, NEEDS_ACCOUNT, "OPPO wants a sign-in before checkout (no guest checkout)",
                               store_words=wall, account=self.account_state())
        url = self.d.current_url or ""
        if "/store/cart" in url:
            return self.result(step, FAILED, "still on the cart page and no sign-in pop-up")
        if not self.on_checkout():
            # 23 Dec 2026: signed in, 'Check out' always went to /in/store/checkout/onepage
            return self.result(step, PAGE_CHANGED, f"not OPPO's checkout page: {url[:120]}",
                               store_words=squash(self.body_text())[:200], url=url)
        c = self._checkout_ready()
        if not c:
            return self.result(step, PAGE_CHANGED, "the checkout page has no 'Checkout' heading / address section / "
                               "'Place order' footer", store_words=squash(self.body_text())[:200], url=url)
        return self.result(step, OK, f"signed in: on OPPO's checkout page ({len(c.get('addresses') or [])} saved "
                           "address(es))", url=url, account=self.account_state(),
                           saved_addresses=len(c.get("addresses") or []))

    # --- signed-in steps (seen 23 Dec 2026 on 2 signed-in profiles; see the module notes) -----------------------------
    @staticmethod
    def address_matches(item: Dict[str, Any], address: Dict[str, Any]) -> int:
        """Score of a saved OPPO address for the request's address (0 = not this one). The PIN must be the one asked
        for; then the house line, the area / street line, the mobile and the name each add a point. OPPO writes the
        saved address as '<line2>, <line1>, <city>, <state>, <PIN>' (city from its own PIN lookup, e.g. 'West')."""
        a = dict(address or {})
        pin = re.sub(r"\D", "", str(a.get("pincode") or ""))
        loc = str(item.get("location") or "")
        if len(pin) != 6 or not re.search(rf"(?<!\d){pin}(?!\d)", loc):
            return 0
        # 27 Dec 2026 (review R4-F2): the house numbers as whole words in order (delivery_addresses.matches), and each
        # line the request names wholly present as whole words - never a substring ('Flat 1' is not 'Flat 12')
        if not saved_address.house_matches(a, loc):
            return 0
        score = 1
        for key in (("house", "line1"), ("area", "line2", "street")):
            words = next((str(a[k]) for k in key if a.get(k)), "")
            if words and saved_address.share(words, loc) >= 1.0:
                score += 1
            elif words:
                return 0   # the request names this line and the saved address does not have it
        mobile = re.sub(r"\D", "", str(a.get("mobile") or ""))[-10:]
        if mobile and mobile == re.sub(r"\D", "", str(item.get("tel") or ""))[-10:]:
            score += 1
        if a.get("name") and norm(a["name"]) == norm(item.get("name")):
            score += 1
        return score

    @staticmethod
    def same_place(item: Dict[str, Any], address: Dict[str, Any]) -> bool:
        """27 Dec 2026 (Phase B): the chosen address already saved on OPPO in OTHER words ('Flr 2, Blk T-1' for 'Floor 2,
        Block T-1'): same PIN and every house number of the chosen house line (a word with a digit, 'T-1' -> 't1') is a
        word of OPPO's saved text, in the same order, and at least half of the area words are there (saved_address.same_place;
        review R4-F2: 'Plot 5, Sector 12' is not 'Flat 12, Sector 5'). Selected instead of adding a second copy. No number
        in the house line: never."""
        a = dict(address or {})
        pin = re.sub(r"\D", "", str(a.get("pincode") or ""))
        loc = str(item.get("location") or "")
        if len(pin) != 6 or not re.search(rf"(?<!\d){pin}(?!\d)", loc):
            return False
        return saved_address.same_place(a, loc)

    # --- adding a missing address on the checkout page (27 Dec 2026, Phase B) ---------------------------------------
    # OPPO's address form (seen 23 Dec 2026 signed in, evidence analysis/signin_setup_1223/oppo/raw/: the checkout of a
    # profile with no address shows it inline under 'Add new address'; the address book's '+ New address' / 'Add new
    # address' opens the same form in a panel 'Add New Address'; that the checkout's '+ New address' opens it is NOT SEEN
    # live): .address-detail with input[name] name / tel (10, '+91' prefix) / address-line1 'House Number, Street
    # Address' / address-line2 'Apt, Suite, Building (Optional)' / postal-code (6); address-level2 (City) and
    # address-level1 (State) are filled by OPPO from the PIN (disabled); 'Set as default' is never ticked; the form's
    # own 'Save' button. A box OPPO refuses shows 'oe-input__error' (role=alert) under it (seen: 'Please enter your full
    # name' on the empty inline form).
    BOOK_FULL_RX = re.compile(r"(maximum|max\.?|at most|up to|upto|limit)\b.{0,40}\baddress|address(es)?\b.{0,40}\b"
                              r"(limit|maximum|full|exceed)|cannot add more|can't add more|no more address", re.I)
    PIN_BAD_RX = re.compile(r"not (deliverable|serviceable|served)|can ?not be delivered|delivery is unavailable|invalid pin|"
                            r"incorrect pin|wrong pin|pin ?code (does not exist|not found|is not valid)|"
                            r"enter a valid (pin|postal)", re.I)
    _FORM_JS = r"""
const vis = e => !!e && e.getClientRects().length > 0 && getComputedStyle(e).visibility !== 'hidden';
const t = e => (e ? (e.innerText || e.textContent || '') : '').replace(/\s+/g, ' ').trim();
const pin = [...document.querySelectorAll('.address-detail input[name="postal-code"]')].filter(vis).pop();
if (!pin) return null;
const root = pin.closest('.address-detail');
const box = n => root.querySelector('input[name="' + n + '"]');
const values = {}; for (const n of ['name', 'tel', 'address-line1', 'address-line2', 'postal-code', 'address-level2', 'address-level1'])
  values[n] = box(n) ? box(n).value : null;
const save = [...root.querySelectorAll('button')].find(b => vis(b) && /^\s*save\s*$/i.test(t(b))) || null;
const errors = [...root.querySelectorAll('.oe-input__error, [role=alert], [class*=error-tip]')].filter(vis).map(t).filter(Boolean);
const def = root.querySelector('input[type=checkbox][aria-label="Set as default"]');
return {root, values, errors, save, save_disabled: !!save && (save.disabled || save.getAttribute('aria-disabled') === 'true'),
        in_panel: !!pin.closest('.oe-panel, [role=dialog]'), default_ticked: !!def && def.checked};"""

    def _add_form(self) -> Optional[Dict[str, Any]]:
        try:
            return self.js(self._FORM_JS) or None
        except Exception:  # noqa: BLE001
            return None

    def _type_add(self, name: str, value: str) -> bool:
        form = self._add_form() or {}
        try:
            el = self.js("return arguments[0] ? arguments[0].querySelector('input[name=\"' + arguments[1] + '\"]') : null;",
                         form.get("root"), name)
        except Exception:  # noqa: BLE001 - the form was redrawn / closed
            el = None
        if el is None:
            return False
        try:
            self.js("arguments[0].scrollIntoView({block:'center'})", el)
            el.click()
            el.clear()
            el.send_keys(value)
            self.js("arguments[0].blur()", el)
        except Exception:  # noqa: BLE001
            return False
        got = str(el.get_attribute("value") or "")
        if name in ("tel", "postal-code"):
            return re.sub(r"\D", "", got) == re.sub(r"\D", "", value)
        return squash(got).lower() == squash(value).lower()

    def _store_words(self, form: Optional[Dict[str, Any]] = None) -> str:
        form = form if form is not None else (self._add_form() or {})
        words = list(form.get("errors") or [])
        t = self.toast()
        return " | ".join(dict.fromkeys([w for w in words + ([t] if t else []) if w]))[:300]

    def _refusal(self, words: str) -> str:
        if self.BOOK_FULL_RX.search(words):
            return ("OPPO's address book is full: it did not take another address (delete an old address on this OPPO "
                    "account, or use another profile)")
        if self.PIN_BAD_RX.search(words):
            return "OPPO does not deliver to this PIN / does not know it"
        return "OPPO did not accept the new address"

    def _close_add_panel(self) -> None:
        """A panel form is closed with its own close (X); the inline form (no saved address) is left as it is."""
        try:
            self.js(r"""const p = [...document.querySelectorAll('.oe-panel')].find(e => e.getClientRects().length);
                const x = p && p.querySelector('.oe-panel__header [aria-label=Close]'); if (x) x.click();""")
        except Exception:  # noqa: BLE001
            pass

    def add_address(self, address: Dict[str, Any], keep: str) -> StepResult:
        """Adds the chosen app address through OPPO's own address form on the checkout: the inline 'Add new address'
        form (no saved address) or the one '+ New address' opens. Types name / mobile / line 1 (house) / line 2 (area,
        landmark) / PIN; OPPO fills City and State from the PIN. Presses only '+ New address' and the form's 'Save'.
        A refusal returns OPPO's own words (STORE_REFUSED) and closes a panel form; `keep` is the old stop advice used
        when the form cannot be found at all."""
        step = "select_address"
        a = dict(address or {})
        pin = re.sub(r"\D", "", str(a.get("pincode") or ""))
        mobile = re.sub(r"\D", "", str(a.get("mobile") or ""))[-10:]
        name = squash(str(a.get("name") or ""))
        line1 = squash(str(a.get("house") or ""))
        line2 = ", ".join(x for x in (squash(str(a.get("area") or "")), squash(str(a.get("landmark") or ""))) if x)
        if not (len(mobile) == 10 and name and line1):
            return self.result(step, FAILED, f"the chosen address lacks a name, a 10-digit mobile or a house line to add "
                               f"it on OPPO: {keep}")
        form = self._add_form()
        if not form:
            btn = next((b for b in self.d.find_elements("css selector", ".shipping-address button.add-new-address, "
                                                         ".shipping-address .oe-empty-btn") if b.is_displayed()), None)
            if btn is None:
                return self.result(step, FAILED, f"OPPO's '+ New address' is not on the checkout: {keep}")
            self.press(btn)
            form = self.wait_for(self._add_form, timeout=min(self.wait_s, 8))
            if not form:
                return self.result(step, FAILED, f"OPPO's address form did not open after '+ New address': {keep}")
        self.log(f"[{self.name}] adding the chosen address on OPPO (PIN {pin}) through its address form", "ACTION")
        plan = [("name", name), ("tel", mobile), ("address-line1", line1)]
        if line2:
            plan.append(("address-line2", line2))
        plan.append(("postal-code", pin))
        for field, value in plan:
            if not self._type_add(field, value):
                words = self._store_words()
                self._close_add_panel()
                return self.result(step, STORE_REFUSED if words else FAILED, f"OPPO's address form did not take the "
                                   f"{field} '{value}'" + (f" ({self._refusal(words)})" if words else "")
                                   + ". Nothing was added", store_words=words)
        # OPPO looks the PIN up: City / State filled, or its words under the PIN box
        self.wait_for(lambda: (lambda f: f and ((f.get("values") or {}).get("address-level2") is None
                                                or (f.get("values") or {}).get("address-level2") or f.get("errors")
                                                or self.toast()))(self._add_form()), timeout=min(self.wait_s, 8))
        form = self._add_form() or {}
        words = self._store_words(form)
        if words:
            self._close_add_panel()
            why = self._refusal(words)
            if not (form.get("values") or {}).get("address-level2") and why.startswith("OPPO did not accept"):
                why = "OPPO does not deliver to this PIN / does not know it"
            return self.result(step, STORE_REFUSED, f"{why} (PIN {pin}"
                               + ("" if (form.get("values") or {}).get("address-level2") else ": no City from OPPO's "
                                  "PIN lookup") + "). Nothing was added", store_words=words, values=form.get("values"))
        if (form.get("values") or {}).get("address-level2") is None or form.get("save") is None:
            self._close_add_panel()
            return self.result(step, FAILED, f"OPPO's address form has no City box / 'Save' button (the form is not the "
                               f"one seen on 23 Dec 2026): {keep}")
        if not (form.get("values") or {}).get("address-level2"):
            self._close_add_panel()
            return self.result(step, STORE_REFUSED, f"OPPO filled no City for PIN {pin} (it does not know / deliver to "
                               "it). Nothing was added", store_words=f"PIN {pin}: no City")
        if form.get("save") is None or form.get("save_disabled"):
            self._close_add_panel()
            return self.result(step, FAILED, "OPPO's address form shows no enabled 'Save'. Nothing was added")
        if self.req.get("rehearsal"):
            # 27 Dec 2026 (review R4-F14): a Test-only run never changes the store account: stop before 'Save'
            self._close_add_panel()
            return self.result(step, FAILED, f"Test only (rehearsal finished before saving): the chosen address is "
                               f"missing from this OPPO account (PIN {pin}). OPPO's address form was filled and "
                               "left without pressing 'Save', so nothing was added to the store account. A real order "
                               "adds it there and goes on",
                               values=form.get("values"), rehearsal_stop=True)
        if form.get("default_ticked"):
            self.log(f"[{self.name}] OPPO's 'Set as default' was already ticked by OPPO; left as it is", "INFO")
        before = len(self.checkout().get("addresses") or [])
        self.press(form["save"])

        def settled():
            c = self.checkout()
            rows = c.get("addresses") or []
            if len(rows) > before and any(self.address_matches(i, a) or self.same_place(i, a) for i in rows):
                return "saved"
            f = self._add_form()
            if (f and f.get("errors")) or c.get("toast"):
                return "error"
            return None
        got = self.wait_for(settled, timeout=min(self.wait_s, 10))
        if got != "saved":
            words = self._store_words()
            self._close_add_panel()
            return self.result(step, STORE_REFUSED if words else FAILED,
                               (self._refusal(words) if words else "OPPO did not list the new address after 'Save'")
                               + ". Nothing was ordered", store_words=words)
        self.log(f"[{self.name}] the new address (PIN {pin}) is saved on the OPPO account", "SUCCESS")
        return self.result(step, OK, f"added the chosen address on OPPO (PIN {pin})", added=True)

    def select_address(self, address: Dict[str, Any]) -> StepResult:
        """Picks the SAVED address with the request's PIN and house / area lines (the mobile and name break ties, then
        the one already chosen), or the same house numbers written differently (same_place). 27 Dec 2026 (Phase B):
        a missing address is ADDED through OPPO's address form (add_address), then chosen and checked (PIN + name).
        Never edits or deletes an address. No address at all ({}: "each profile's own saved address"): OPPO's chosen
        saved address is kept and reported (27 Dec 2026, review R4-F8; was always FAILED 'no 6-digit pincode')."""
        step = "select_address"
        a = dict(address or {})
        pin = re.sub(r"\D", "", str(a.get("pincode") or ""))
        own = not any(str(v or "").strip() for v in a.values())   # "each profile's own saved address": no address sent
        if len(pin) != 6 and not own:
            return self.result(step, FAILED, "the delivery address has no 6-digit pincode")
        if not self.on_checkout():
            return self.result(step, PAGE_CHANGED, "not on OPPO's checkout page", url=self.d.current_url)
        c = self._checkout_ready()
        if not c:
            return self.result(step, PAGE_CHANGED, "no address section on the checkout page")
        saved = c.get("addresses") or []
        if own:
            # 27 Dec 2026 (review R4-F8): the profile's own saved address = the one OPPO has chosen on its checkout (as
            # vivo / Mi keep theirs). Nothing is added, pressed or edited; no chosen saved address = a clear stop.
            act = next((i for i in saved if i.get("active")), None)
            if act is None:
                return self.result(step, FAILED, "the order uses this profile's own saved OPPO address, but OPPO's "
                                   + ("checkout shows no saved address: add one to the account's OPPO address book "
                                      "first (Account Setup / OPPO My Account > Addresses)" if not saved else
                                      f"checkout has none of its {len(saved)} saved address(es) chosen: choose one on the "
                                      "account's OPPO checkout first") + ". Nothing was ordered",
                                   store_words="Add new address" if not saved else "",
                                   saved=[i.get("location") for i in saved])
            words = " | ".join(x for x in (c.get("toast") or "", " | ".join(c.get("errors") or [])) if x)
            if words:
                return self.result(step, STORE_REFUSED, "OPPO shows a message on its checkout", store_words=words)
            return self.result(step, OK, f"no address chosen: OPPO's chosen saved address is used: {act.get('name')}, "
                               f"{act.get('location')}", address=act.get("location"), name=act.get("name"),
                               tel=act.get("tel"), default=act.get("is_default"), shipping=c.get("shipping", ""),
                               added=False, own=True, saved=[i.get("location") for i in saved])
        added = False
        if not saved:
            keep = (f"this OPPO account has no saved address (the checkout shows its 'Add new address' form): add the "
                    f"{pin} address to the account's OPPO address book first")
            r = self.add_address(a, keep)
            if not r.ok:
                if r.state == FAILED and "address book first" not in r.detail and not r.data.get("rehearsal_stop"):
                    return self.result(step, FAILED, f"{r.detail}; {keep}", store_words=r.store_words or "Add new address")
                return r
            added = True
            saved = self.checkout().get("addresses") or []
        scored = sorted(((self.address_matches(i, a), i) for i in saved), key=lambda x: (-x[0], not x[1]["active"]))
        best_score, pick = scored[0] if scored else (0, {})
        if best_score == 0:
            dup = next((i for i in sorted(saved, key=lambda x: not x["active"]) if self.same_place(i, a)), None)
            if dup is not None:
                self.log(f"[{self.name}] the chosen address is already saved on OPPO in other words "
                         f"('{dup.get('location')}'): selecting it, nothing added", "INFO")
                best_score, pick = 1, dup
        if best_score == 0 and not added:
            pins = sorted({m for i in saved for m in re.findall(r"(?<!\d)\d{6}(?!\d)", i.get("location") or "")})
            keep = (f"none of the {len(saved)} saved OPPO address(es) is {pin} / '{a.get('house') or ''}' (saved PINs: "
                    f"{', '.join(pins) or 'none'}): add it to the OPPO address book first")
            r = self.add_address(a, keep)
            if not r.ok:
                if r.state == FAILED and "address book first" not in r.detail and not r.data.get("rehearsal_stop"):
                    return self.result(step, FAILED, f"{r.detail}; {keep}", store_words=r.store_words,
                                       saved=[i.get("location") for i in saved])
                return r
            added = True
            saved = self.checkout().get("addresses") or []
            scored = sorted(((self.address_matches(i, a), i) for i in saved), key=lambda x: (-x[0], not x[1]["active"]))
            best_score, pick = scored[0] if scored else (0, {})
            if best_score == 0:
                dup = next((i for i in saved if self.same_place(i, a)), None)
                best_score, pick = (1, dup) if dup is not None else (0, {})
        if best_score == 0:
            return self.result(step, FAILED, f"OPPO saved the address but its checkout does not list {pin} / "
                               f"'{a.get('house') or ''}'. Nothing was ordered", saved=[i.get("location") for i in saved])
        if not pick["active"]:
            # NOT SEEN LIVE (every profile had one address): the card's select button (aria-pressed) chooses it
            btns = self.d.find_elements("css selector", ".shipping-address .address-list-item .select-action")
            if len(btns) <= pick["index"]:
                return self.result(step, PAGE_CHANGED, "no select button on the saved address card")
            try:
                self.js("arguments[0].scrollIntoView({block:'center'}); arguments[0].click();", btns[pick["index"]])
            except Exception as exc:  # noqa: BLE001
                return self.result(step, FAILED, f"could not choose the saved address: {exc.__class__.__name__}")
            ok = self.wait_for(lambda: next((i["active"] for i in self.checkout().get("addresses") or []
                                             if i["index"] == pick["index"]), False), timeout=8)
            if not ok:
                return self.result(step, FAILED, "pressed the saved address but OPPO did not choose it",
                                   store_words=self.toast())
        c = self.checkout()
        words = " | ".join(x for x in (c.get("toast") or "", " | ".join(c.get("errors") or [])) if x)
        if words:
            return self.result(step, STORE_REFUSED, "OPPO shows a message after choosing the address", store_words=words)
        if added:
            # the checkout must now show what was just typed: the active card with the PIN and the name
            act = next((i for i in c.get("addresses") or [] if i.get("active")), {})
            if not (re.search(rf"(?<!\d){pin}(?!\d)", act.get("location") or "")
                    and norm(act.get("name")) == norm(a.get("name"))):
                return self.result(step, FAILED, f"after adding the address OPPO's checkout shows '{act.get('name')}, "
                                   f"{act.get('location')}', not '{a.get('name')}, {pin}'. Nothing was ordered")
        return self.result(step, OK, ("added and chosen" if added else "saved address chosen")
                           + f": {pick['name']}, {pick['location']}",
                           address=pick["location"], name=pick["name"], tel=pick["tel"], default=pick["is_default"],
                           shipping=c.get("shipping", ""), added=added)

    def set_gst(self, gst_number: str, business_name: str = "") -> StepResult:
        """Types the GSTIN in the checkout's 'GSTIN' box (input[name=gstin], 15 characters) and reads OPPO's words under
        it. OPPO has no business-name box (business_name is not used). NOT TYPED LIVE (23 Dec 2026: the box was seen,
        no GSTIN was given). The page says 'Cash on delivery would not be available if GSTIN is filled.'"""
        step = "set_gst"
        gst = re.sub(r"\s", "", str(gst_number or "")).upper()
        if not gst:
            return self.result(step, OK, "no GSTIN asked for (retail invoice)")
        if not re.fullmatch(r"\d{2}[A-Z0-9]{13}", gst):
            return self.result(step, FAILED, f"'{gst_number}' is not a 15-character GSTIN")
        if not self.on_checkout():
            return self.result(step, PAGE_CHANGED, "not on OPPO's checkout page", url=self.d.current_url)
        box = [b for b in self.d.find_elements("css selector", "input[name=gstin]") if b.is_displayed()]
        if not box:
            return self.result(step, PAGE_CHANGED, "no 'GSTIN' box on the checkout page (it shows once an address is "
                               "saved)")
        try:
            box[0].click()
        except Exception:  # noqa: BLE001
            self.js("arguments[0].focus()", box[0])
        box[0].clear()
        box[0].send_keys(gst)
        self.js("arguments[0].blur()", box[0])
        if (box[0].get_attribute("value") or "").upper() != gst:
            return self.result(step, FAILED, f"could not type {gst} in the GSTIN box")
        time.sleep(1.0)
        g = (self.checkout().get("gstin") or {})
        if g.get("errors"):
            return self.result(step, STORE_REFUSED, "OPPO did not accept the GSTIN",
                               store_words=" | ".join(g["errors"])[:300])
        if business_name:
            self.log(f"[{self.name}] set_gst: OPPO has no business-name box; '{business_name}' not used", "INFO")
        return self.result(step, OK, f"GSTIN {gst} typed (OPPO: no cash on delivery with a GSTIN)", gstin=gst)

    def read_payment_methods(self) -> StepResult:
        # optional step: base.run_checkout carries on after UNSUPPORTED
        return self.result("read_payment_methods", UNSUPPORTED, PAYMENT_AFTER_PLACE_ORDER, methods=[])

    def select_payment(self, method: str) -> StepResult:
        return self.result("select_payment", UNSUPPORTED, PAYMENT_AFTER_PLACE_ORDER, method=str(method or ""))

    def final_review(self) -> StepResult:
        """FINAL_STEP on the checkout page: a saved address chosen, the order lines, the total and the 'Place order'
        button (read, never pressed). It is the last click before OPPO's payment page."""
        step = "final_review"
        if not self.on_checkout():
            return self.result(step, PAGE_CHANGED, "not on OPPO's checkout page", url=self.d.current_url)
        c = self._checkout_ready()
        if not c:
            return self.result(step, PAGE_CHANGED, "the checkout page has no address section / 'Place order' footer")
        active = next((i for i in c.get("addresses") or [] if i.get("active")), None)
        if not active:
            return self.result(step, FAILED, "no saved delivery address is chosen on the checkout page")
        words = " | ".join(x for x in (c.get("toast") or "", " | ".join(c.get("errors") or [])) if x)
        if words:
            return self.result(step, STORE_REFUSED, "OPPO shows a message on the checkout page", store_words=words)
        btn = c.get("button") or {}
        if not re.fullmatch(r"place order", btn.get("text", ""), re.I):
            return self.result(step, PAGE_CHANGED, f"the checkout's last button reads '{btn.get('text', '')}', not "
                               "'Place order'")
        if btn.get("disabled"):
            return self.result(step, STORE_REFUSED, "OPPO keeps 'Place order' disabled", store_words=c.get("terms", ""))
        want = self.req.get("quantity")
        pieces = sum(i.get("quantity") or 0 for i in c.get("items") or [])
        if isinstance(want, int) and want >= 1 and pieces != want:
            return self.result(step, FAILED, f"the checkout holds {pieces} piece(s), {want} asked for",
                               items=c.get("items"))
        return self.result(step, FINAL_STEP, f"last page before payment: total {c.get('total') or '?'}, "
                           f"'{btn['text']}' (not pressed)", store_words=c.get("terms", ""),
                           total=c.get("total", ""), button_text=btn["text"], items=c.get("items"),
                           address=active.get("location"), gstin=(c.get("gstin") or {}).get("value", ""),
                           shipping=c.get("shipping", ""), summary=c.get("summary", ""), url=self.d.current_url)


def xpath_literal(s: str) -> str:
    if "'" not in s:
        return f"'{s}'"
    if '"' not in s:
        return f'"{s}"'
    return "concat(" + ", \"'\", ".join(f"'{p}'" for p in s.split("'")) + ")"
