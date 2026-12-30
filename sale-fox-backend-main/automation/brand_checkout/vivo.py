"""vivo India e-store (https://shop.vivo.com/in/) - brand checkout adapter.

Built 18-19 Dec 2026 from a GUEST walk-through in a throwaway profile (evidence: analysis/brand_explore_2026-12-19/vivo/,
notes: docs/brand_stores/vivo.md, snapshots: tests_data/brand/vivo/). What was SEEN as a guest:
- product page  /in/product/<spuId>[?skuId=<sku>]: h1.title = "T5 Lite 44W 5G 4GB+64GB Wave Blue"; variants are
  role=radio inside role=radiogroup aria-label "Specification" (RAM+storage) and "Colour"; out-of-stock variants carry
  "Out of stock" in their aria-label (data-status=disabled) and, once chosen, the Buy now button becomes "Out of stock".
  Picking a variant changes the URL (?skuId=...), the h1 and the price.
- delivery: input.pincode + "Check" (role=button). After a check the input is replaced by "<city> <pincode> Change"
  and the result ("Free Delivery", "Order by 12:00 PM Estimated delivery Tue 22 Dec"). "Change" opens a
  "Choose your address" dialog (input.p-input + "Check"). A refused pincode shows
  "Sorry, this item can not be delivered to the current pincode".
- "Add to cart" (role=button aria-label "Add to cart") works for a guest -> dialog "Added to cart" [Check out] [Confirm].
- cart: https://shop.vivo.com/in/cart/list (from the header's "Personal center" menu; /in/cart is a 404). Rows are
  role=row.shop-item with a role=checkbox (aria-label "T5 Lite 44W 5G,4GB+64GB,Wave Blue"), a stepper
  (button aria-label minus / plus, input.stepper-input) and a delete button (aria-label "<name> delete") that asks
  "Are you sure to delete this item from your cart?" [Confirm]. Items are NOT ticked when added: the footer says
  "0 Items selected,total:₹0.00" until the row's checkbox is ticked; Check out takes only ticked rows.
  After a delete the remaining row's labels are stale until the page is reloaded (seen live) - so we always reload.
- quantity: + and - are aria-disabled="true" at 1 as a guest (phone AND accessory); pressing + did nothing, no message.
  Product page policy "Order Limitation Policy": "Customers are allowed to place a maximum of one orders per month
  from a single account."
- Check out (and Buy now) as a guest -> https://passport.vivo.com/in/#/loginPre?...redirect_uri=.../in/order/confirm
  "Account sign-in": Sign in with Google authorization / Password sign-in / Sign in with email verification code /
  Create vivo account. No guest checkout. No mobile-OTP sign-in option was offered on that page.
23 Dec 2026, SIGNED IN (profiles 1-3, read only at the end; evidence analysis/signin_setup_1223/vivo/, snapshot
tests_data/brand/vivo/confirm_signed_in.html): Check out goes straight to https://shop.vivo.com/in/order/confirm?itemIds=N
("Billing page"): [Add address] + the saved addresses as role=radio rows (name, +91 phone, street, 'PIN state city',
Edit / Delete); "Billing address - Same as the delivery address" (role=checkbox, ticked); "Use GSTIN - Without GSTIN, the
invoice would be retail." (role=checkbox; ticked it shows 'GSTIN *' with a fixed state prefix '07' and a 13-character
box 'Enter GSTIN'); the item; "Delivery method Home Delivery (Free)"; "Payment method  Online payments" (the ONLY choice,
nothing to pick, no Cash on Delivery); Coupon / Discount code; Totaling / Discount / Delivery Charges / Payable Amount;
"By placing an order, you have read and agreed to Payment Terms and Policies and Privacy Terms for E-Store" (text, no
box); "Total: ₹17,999.00" and the final button "Place order" (div.btn-buy role=button). UPI / cards / net banking are
picked on vivo's payment page AFTER "Place order" - that press creates the order, so that page was NOT seen. vivo's own
payment FAQ (https://shop.vivo.com/in/sp/payment) lists: Credit Card (Visa / MasterCard / American Express), Debit Card,
Net Banking, EMI, UPI; "Is Cash on delivery available? No". Quantity: + is still disabled at 1 when signed in.

Never presses Pay / Place order / sign-in / Create account / Google; never types anything except a delivery pincode
(and a GSTIN when one is asked for).
"""
from __future__ import annotations

import re
import time
from typing import Any, Dict, List, Optional

from . import saved_address
from .base import (BrandAdapter, register, OK, FINAL_STEP, NEEDS_ACCOUNT, STORE_REFUSED, PAGE_CHANGED, FAILED)

HOME = "https://shop.vivo.com/in/"
CART_URL = "https://shop.vivo.com/in/cart/list"

# labels this adapter must never press (payment / account actions)
_FORBIDDEN = re.compile(r"\bpay\b|pay now|place order|subscribe|\bjoin\b|save card|sign[ -]?in|log[ -]?in|"
                        r"create .*account|google|register", re.I)

# what the store printed (seen live 18 Dec 2026)
_ADDED_WORDS = "Added to cart"
_PIN_REFUSED_RX = re.compile(r"can ?not be delivered|not deliverable|invalid pincode|not serviceable", re.I)
_NOT_FOUND_RX = re.compile(r"Oops.{0,3}looks like can.?t find the page", re.I)
_EMPTY_CART = "Your cart is empty"
_LIMIT_POLICY = ("Order Limitation Policy: Customers are allowed to place a maximum of one orders per month from a "
                 "single account.")

# 23 Dec 2026 (signed in): the order confirm page and what vivo says about paying (read live, profiles 1-3)
CONFIRM_PATH = "shop.vivo.com/in/order/confirm"
ONLINE_PAYMENTS = "Online payments"
FINAL_BUTTON = "Place order"
# vivo's payment FAQ https://shop.vivo.com/in/sp/payment (read 23 Dec 2026): the methods its payment page offers after
# "Place order" (that page itself is not seen: reaching it creates the order) and its answer about Cash on Delivery
PAYMENT_FAQ_METHODS = ("Credit Card issued by Visa / MasterCard / American Express", "Debit Card issued by Indian Banks",
                       "Net Banking", "EMI", "UPI")
COD_ANSWER = "Is Cash on delivery available? No, Cash on delivery facility."
# the request words for the methods vivo's payment page takes (picked there by the person, after 'Place order')
_ONLINE_METHODS = {"upi": "UPI", "netbanking": "Net Banking", "net banking": "Net Banking", "nb": "Net Banking",
                   "cards": "Credit / Debit Card", "card": "Credit / Debit Card", "credit card": "Credit Card",
                   "debit card": "Debit Card", "credit_debit": "Credit / Debit Card"}

_CONFIRM_JS = r"""
const t = e => (e ? (e.innerText || e.textContent || '') : '').replace(/\s+/g, ' ').trim();
const addrs = [...document.querySelectorAll('.address-list-box .address-item-wrapper')].map((w, i) => {
  const r = w.querySelector('[role=radio]');
  const spans = [...w.querySelectorAll('.info span')].map(t).filter(Boolean);
  return {index: i, id: (w.parentElement && w.parentElement.id) || '', name: t(w.querySelector('.name')),
          phone: t(w.querySelector('.phone')), street: t(w.querySelector('.content .address')),
          pincode: spans.find(x => /^\d{6}$/.test(x)) || '', place: spans.filter(x => !/^\d{6}$/.test(x)).join(' '),
          checked: !!r && r.getAttribute('aria-checked') === 'true'};
});
const bill = document.querySelector('[role=checkbox][aria-label="Same as the delivery address"]');
const gst = document.querySelector('.gst-title[role=checkbox]');
const gstIn = document.querySelector('.gst-code-box input');
const pay = document.querySelector('.pay-method-box');
const amt = document.querySelector('.payment-box .amaount .price');
const btn = document.querySelector('.btn-buy[role=button]');
const items = [...document.querySelectorAll('.shop-items .goods-item-box')].map(g => ({
  name: t(g.querySelector('.name')), qty: t(g.querySelector('.summary .num')),
  params: t(g.querySelector('.params')), price: t(g.querySelector('.price-row .price span'))}));
const rows = [...document.querySelectorAll('.payment-box > div')].map(d => [t(d.querySelector('.name')), t(d.querySelector('.price'))])
  .filter(x => x[0]);
return {on_page: !!(btn || pay), addresses: addrs,
        add_address: !!document.querySelector('.add-address-box[role=button]'),
        billing_same: bill ? bill.getAttribute('aria-checked') === 'true' : null,
        gst_box: !!gst, gst_ticked: gst ? gst.getAttribute('aria-checked') === 'true' : null,
        gst_prefix: t(document.querySelector('.gst-code-box .prefix')), gst_value: gstIn ? gstIn.value : '',
        gst_info: t(document.querySelector('.gst-code-box .company-info')),
        payment_title: pay ? t(pay.querySelector('.title')) : '',
        payment_options: pay ? [...pay.children].filter(c => !c.classList.contains('title')).map(t).filter(Boolean) : [],
        items: items, price_rows: rows, payable: t(amt),
        footer_total: t(document.querySelector('.order-footer .total-price')).replace(/^Total:\s*/i, ''),
        terms: t(document.querySelector('.pay-privacy-tip')),
        delivery: t(document.querySelector('.delivery-info')),
        button_text: btn ? t(btn) : '', button_label: btn ? (btn.getAttribute('aria-label') || '') : '',
        button_enabled: !!btn && btn.getAttribute('aria-disabled') !== 'true' && btn.getClientRects().length > 0};
"""

_READ_VARIANTS_JS = r"""
const out = [];
for (const g of document.querySelectorAll('[role=radiogroup]')) {
  const group = (g.getAttribute('aria-label') || '').trim();
  if (!/^(Specification|Colour|Color)$/i.test(group)) continue;
  for (const r of g.querySelectorAll('[role=radio]')) {
    const label = (r.getAttribute('aria-label') || r.innerText || '').replace(/\s+/g, ' ').trim();
    out.push({group: /^spec/i.test(group) ? 'spec' : 'colour', label: label,
              name: label.replace(/\s*Out of stock\s*$/i, '').trim(),
              checked: r.getAttribute('aria-checked') === 'true',
              out_of_stock: /Out of stock/i.test(label) || r.getAttribute('data-status') === 'disabled'});
  }
}
return out;
"""

_READ_CART_JS = r"""
const rows = [...document.querySelectorAll('[role=row].shop-item')].map((r, i) => {
  const cb = r.querySelector('[role=checkbox]');
  const inp = r.querySelector('input.stepper-input');
  const minus = r.querySelector('button.minus-btn'), plus = r.querySelector('button.plus-btn');
  const del = r.querySelector('button.remove-cart-button');
  const tot = r.querySelector('.total-price');
  const price = r.querySelector('.new-price');
  // the row's visible name + desc ('T5 Lite 44W 5G' + '4GB+64GB,Wave Blue'); the checkbox aria-label was seen live
  // as only 'T5 Lite 44W 5G,' on a first visit (19 Dec), so it is the fallback
  const nm = r.querySelector('.info .name'), ds = r.querySelector('.info .desc');
  const shown = nm ? (nm.innerText.trim() + (ds && ds.innerText.trim() ? ',' + ds.innerText.trim() : '')) : '';
  const use = cb ? cb.querySelector('use') : null;
  const icon = use ? (use.getAttribute('href') || use.getAttribute('xlink:href') || '') : '';
  return {index: i, name: shown || (cb ? (cb.getAttribute('aria-label') || '').trim() : (r.innerText || '').trim().split('\n')[0]),
          checked: cb ? (cb.getAttribute('aria-checked') === 'true' || /cart-select$/.test(icon)) : null,
          aria_label: cb ? (cb.getAttribute('aria-label') || '') : '',
          quantity: inp ? parseInt(inp.value || '0', 10) : null,
          minus_disabled: minus ? (minus.getAttribute('aria-disabled') === 'true' || minus.disabled) : null,
          plus_disabled: plus ? (plus.getAttribute('aria-disabled') === 'true' || plus.disabled) : null,
          price: price ? price.innerText.replace(/sale price/i, '').trim() : '',
          total: tot ? tot.innerText.trim() : '', delete_label: del ? del.getAttribute('aria-label') : ''};
});
const tip = document.querySelector('.bottom .tip-box, .tip-box');
const empty = document.querySelector('.cart-empty');
return {rows: rows, footer: tip ? tip.innerText.replace(/\s+/g, ' ').trim() : '',
        empty: !!empty || /Your cart is empty/i.test(document.body ? document.body.innerText : ''),
        has_table: !!document.querySelector('.cart-panel, [role=table]')};
"""


def _tokens(s: str) -> set:
    toks = set(re.findall(r"[a-z0-9]+", str(s or "").lower().replace("+", " ")))
    return toks - {"vivo", "5g"} if len(toks) > 2 else toks


def _same_item(keep_title: str, row_name: str) -> bool:
    """A cart row (e.g. 'T5 Lite 44W 5G,4GB+64GB,Wave Blue') is the wanted item when one name's words contain the
    other's (keep 'vivo T5 Lite 44W 5G 4GB+64GB Wave Blue' -> keeps only that variant; keep 'T5 Lite 44W 5G' keeps all
    T5 Lite rows)."""
    k, r = _tokens(keep_title), _tokens(row_name)
    return bool(k and r) and (r <= k or k <= r)


def _norm_spec(s: str) -> str:
    """'4GB+64GB (5G)' / '4GB + 64GB' -> '4gb+64gb'; 'Wave Blue' -> 'waveblue' (the network tag 5G is dropped)."""
    s = re.sub(r"\(?\b5G\b\)?", "", str(s or ""), flags=re.I)
    return re.sub(r"[^0-9a-z+]", "", s.lower())


@register
class VivoAdapter(BrandAdapter):
    key = "vivo"
    name = "vivo"
    home = HOME
    cart_url = CART_URL
    guest_checkout = False          # seen: Check out / Buy now -> passport.vivo.com "Account sign-in"
    gst_supported = True            # 23 Dec 2026 signed in: "Use GSTIN" on /in/order/confirm (typing it: not tried live)
    # 23 Dec 2026 signed in: the confirm page's "Payment method" offers only this; the real method is picked on vivo's
    # payment page after "Place order" (PAYMENT_FAQ_METHODS = what vivo's payment FAQ says that page offers)
    payment_methods_seen: tuple = ("Online payments",)

    wait_s = 12.0                   # how long a step waits for the page to react (tests lower it)
    confirm_path = CONFIRM_PATH     # the order confirm page's address (tests serve a saved copy elsewhere)

    def __init__(self, driver, log=lambda m, lvl="INFO": None, request: Optional[Dict[str, Any]] = None):
        super().__init__(driver, log, request)
        self.keep_title = str(self.req.get("keep_title") or "")

    # --- small helpers ------------------------------------------------------------------------------------------
    def _js(self, script: str, *args):
        return self.d.execute_script(script, *args)

    def _url(self) -> str:
        try:
            return self.d.current_url or ""
        except Exception:  # noqa: BLE001
            return ""

    def _wait(self, cond, timeout: Optional[float] = None, step: float = 0.4):
        end = time.time() + (self.wait_s if timeout is None else timeout)
        last, looked_again = None, False
        # 24 Dec 2026 live: a driver call to a slow Chrome hung ~45 s and came back blank, so the deadline passed with
        # no real look at the page (the cart HAD opened). After a check that itself took > 5 s, look once more.
        while True:
            t0 = time.time()
            try:
                last = cond()
            except Exception:  # noqa: BLE001
                last = None
            if last:
                return last
            if time.time() >= end:
                if time.time() - t0 > 5 and not looked_again:
                    looked_again = True
                    continue
                return last
            time.sleep(step)

    def _visible(self, el) -> bool:
        try:
            return el.is_displayed()
        except Exception:  # noqa: BLE001
            return False

    def _find(self, xpath: str, visible: bool = True):
        from selenium.webdriver.common.by import By
        for el in self.d.find_elements(By.XPATH, xpath):
            if not visible or self._visible(el):
                return el
        return None

    def _press(self, el, what: str) -> bool:
        """Scrolls the control to the middle (the sticky price bar at the bottom covers it otherwise) and presses it.
        Refuses payment / account controls."""
        try:
            label = " ".join(x for x in (el.get_attribute("aria-label") or "", el.text or "") if x).strip()
        except Exception:  # noqa: BLE001
            label = ""
        if _FORBIDDEN.search(label):
            self.log(f"[vivo] refused to press '{label[:60]}' ({what}): payment/account control", "WARNING")
            return False
        try:
            self._js("arguments[0].scrollIntoView({block:'center'})", el)
            time.sleep(0.2)
            el.click()
        except Exception:  # noqa: BLE001
            try:
                self._js("arguments[0].click()", el)
            except Exception:  # noqa: BLE001
                return False
        return True

    def _dismiss_cookie_notice(self) -> None:
        """Shop pages show 'Our site uses cookies ... you agree to our Cookie Policy' with only an X (no reject)."""
        try:
            self._js("const b=document.getElementById('vcm-v-close-btn'); const w=document.getElementById('vcm-v-banner-sdk');"
                     "if (b && w && /\\bshow\\b/.test(w.className)) b.click();")
        except Exception:  # noqa: BLE001
            pass

    def _visible_dialog_text(self) -> str:
        try:
            return self._js(r"""return [...document.querySelectorAll('.el-dialog__wrapper')]
                .filter(w => w.style.display !== 'none' && getComputedStyle(w).display !== 'none' && w.innerText.trim())
                .map(w => w.innerText.replace(/\s+/g, ' ').trim()).join(' | ')""") or ""
        except Exception:  # noqa: BLE001
            return ""

    def _on_sign_in_wall(self) -> bool:
        if "passport.vivo.com" in self._url():
            return True
        body = self.body_text()
        return bool(re.search(r"Account sign-in", body)) and bool(
            re.search(r"Password sign-in|Sign in with email verification code|Phone number/Email", body))

    # --- page readers (used by the steps and the tests) -----------------------------------------------------------
    def read_product(self) -> Dict[str, Any]:
        info = self._js(r"""
            const h = document.querySelector('h1.title') || document.querySelector('.goods-info h1');
            const p = document.querySelector('.goods-info .sale-price, .sale-price');
            const mrp = document.querySelector('.goods-info .old-price');
            const btn = (rx) => [...document.querySelectorAll('.btn-groups [role=button], .btn-groups .btn')]
                 .filter(b => rx.test(b.getAttribute('aria-label') || b.innerText || '')).length > 0;
            return {title: h ? h.innerText.trim() : '', price: p ? p.innerText.trim() : '',
                    mrp: mrp ? mrp.innerText.trim() : '',
                    add_to_cart: btn(/^\s*Add to cart\s*$/i), buy_now: btn(/^\s*Buy now\s*$/i),
                    out_of_stock: btn(/^\s*Out of stock\s*$/i)};""") or {}
        info["url"] = self._url()
        m = re.search(r"skuId=(\d+)", info["url"])
        info["sku"] = m.group(1) if m else ""
        return info

    def read_variants(self) -> List[Dict[str, Any]]:
        return self._js(_READ_VARIANTS_JS) or []

    def read_delivery(self) -> Dict[str, Any]:
        return self._js(r"""
            const box = document.querySelector('.delivery');
            if (!box) return {present: false};
            const inp = box.querySelector('input.pincode');
            const pin = box.querySelector('.pin-code'), city = box.querySelector('.address');
            const res = box.querySelector('.result');
            const err = [...document.querySelectorAll('.error-info')].filter(e => e.offsetParent && e.innerText.trim()).map(e => e.innerText.trim());
            const change = [...box.querySelectorAll('[role=button]')].some(b => /^\s*Change\s*$/.test(b.innerText));
            return {present: true, has_input: !!inp, pincode: pin ? pin.innerText.trim() : '',
                    city: city ? city.innerText.trim() : '', change: change,
                    result: res ? res.innerText.replace(/\s+/g, ' ').trim() : '', error: err.join(' ')};""") or {}

    def read_cart(self) -> Dict[str, Any]:
        return self._js(_READ_CART_JS) or {"rows": [], "footer": "", "empty": False, "has_table": False}

    def add_to_cart_control(self):
        return self._find("//*[@role='button' and normalize-space(@aria-label)='Add to cart']")

    def added_dialog_shown(self) -> bool:
        return _ADDED_WORDS.lower() in self._visible_dialog_text().lower()

    # --- steps ------------------------------------------------------------------------------------------------
    def open_product(self, url: str) -> Any:
        step = "open_product"
        try:
            self.d.get(url)
        except Exception as exc:  # noqa: BLE001  (slow trackers: the page is usually usable anyway)
            self.log(f"[vivo] page load: {exc.__class__.__name__}", "INFO")
        ok = self._wait(lambda: self.read_product().get("title") or _NOT_FOUND_RX.search(self.body_text()))
        if not ok:
            return self.result(step, PAGE_CHANGED, "No product title (h1.title) on the page.")
        if _NOT_FOUND_RX.search(self.body_text()) and not self.read_product().get("title"):
            return self.result(step, STORE_REFUSED, "vivo says the page does not exist.",
                               "Oops…looks like can't find the page.", url=self._url())
        self._dismiss_cookie_notice()
        p = self.read_product()
        if not (p.get("add_to_cart") or p.get("buy_now") or p.get("out_of_stock")):
            return self.result(step, PAGE_CHANGED, "No Add to cart / Buy now / Out of stock button on the product page.",
                               **p)
        return self.result(step, OK, p.get("title", ""), **p)

    def choose_variant(self, wanted: Dict[str, Any]) -> Any:
        """wanted: {'ram': '8GB', 'storage': '256GB'} or {'spec': '8GB+256GB'} and/or {'colour'|'color': 'Wave Blue'};
        a free 'variant' text like '4GB+64GB Wave Blue' is split into both."""
        step = "choose_variant"
        wanted = dict(wanted or {})
        spec = str(wanted.get("spec") or wanted.get("memory") or "")
        if not spec and (wanted.get("ram") or wanted.get("storage")):
            spec = f"{wanted.get('ram', '')}+{wanted.get('storage', '')}".strip("+")
        colour = str(wanted.get("colour") or wanted.get("color") or "")
        free = str(wanted.get("variant") or wanted.get("text") or "")
        if free and not spec:
            m = re.search(r"\d+\s*GB\s*\+\s*\d+\s*(?:GB|TB)", free, re.I)
            spec = m.group(0) if m else ""
        variants = self.read_variants()
        if not variants:
            return self.result(step, PAGE_CHANGED, "No Specification / Colour choices on the product page.")
        if free and not colour:
            rest = _norm_spec(free.replace(spec, "")) if spec else _norm_spec(free)
            for v in variants:
                if v["group"] == "colour" and _norm_spec(v["name"]) and _norm_spec(v["name"]) in rest:
                    colour = v["name"]
        chosen = {}
        for group, want in (("spec", spec), ("colour", colour)):
            if not want:
                continue
            opts = [v for v in self.read_variants() if v["group"] == group]
            match = next((v for v in opts if _norm_spec(v["name"]) == _norm_spec(want)), None) or \
                next((v for v in opts if _norm_spec(want) in _norm_spec(v["name"])), None)
            if not match:
                return self.result(step, STORE_REFUSED, f"vivo does not offer {group} '{want}' for this phone.",
                                   "Choices: " + ", ".join(v["label"] for v in opts), choices=[v["label"] for v in opts])
            if match["out_of_stock"]:
                return self.result(step, STORE_REFUSED, f"{match['name']} is out of stock on vivo.", match["label"],
                                   choices=[v["label"] for v in opts])
            if not match["checked"]:
                group_label = "Specification" if group == "spec" else "Colour"
                el = self._find(f"//*[@role='radiogroup' and @aria-label='{group_label}']//*[@role='radio' and "
                                f"starts-with(normalize-space(@aria-label), \"{match['name']}\")]")
                if el is None or not self._press(el, f"{group} {match['name']}"):
                    return self.result(step, PAGE_CHANGED, f"Could not press the {group} choice '{match['name']}'.")
                done = self._wait(lambda: any(v["checked"] and v["name"] == match["name"]
                                              for v in self.read_variants() if v["group"] == group))
                if not done:
                    return self.result(step, FAILED, f"vivo did not select {match['name']}.")
            chosen[group] = match["name"]
        p = self.read_product()
        title_n = _norm_spec(p.get("title", ""))
        missing = [v for v in chosen.values() if _norm_spec(v) not in title_n]
        if missing:
            return self.result(step, FAILED, f"Product title '{p.get('title')}' does not show {missing}.", **p)
        if p.get("out_of_stock"):
            return self.result(step, STORE_REFUSED, f"{p.get('title')} is out of stock on vivo.", "Out of stock", **p)
        return self.result(step, OK, p.get("title", ""), chosen=chosen, **p)

    def set_pincode(self, pincode: str) -> Any:
        step = "set_pincode"
        pincode = re.sub(r"\D", "", str(pincode or ""))
        if len(pincode) != 6:
            return self.result(step, FAILED, f"'{pincode}' is not a 6-digit pincode.")
        dv = self.read_delivery()
        if not dv.get("present"):
            return self.result(step, PAGE_CHANGED, "No Delivery box on the product page.")
        if dv.get("pincode") == pincode and dv.get("result") and not dv.get("error"):
            return self.result(step, OK, f"Delivery to {pincode} already checked.", dv.get("result", ""), **dv)
        if dv.get("has_input"):
            inp = self._find("//div[contains(@class,'delivery')]//input[contains(@class,'pincode')]")
            check = self._find("//div[contains(@class,'delivery')]//*[@role='button' and normalize-space()='Check']")
        else:
            change = self._find("//div[contains(@class,'delivery')]//*[@role='button' and normalize-space()='Change']")
            if change is None or not self._press(change, "Change pincode"):
                return self.result(step, PAGE_CHANGED, "No pincode box and no 'Change' button in Delivery.")
            inp = self._wait(lambda: self._find("//div[contains(@class,'el-dialog__wrapper')]//input[contains(@class,'p-input')]"))
            check = self._find("//div[contains(@class,'el-dialog__wrapper')]//span[contains(@class,'check') and normalize-space()='Check']")
        if inp is None or check is None:
            return self.result(step, PAGE_CHANGED, "Pincode box or its 'Check' button not found.")
        try:
            self._js("arguments[0].scrollIntoView({block:'center'})", inp)
            try:
                inp.click()
            except Exception:  # noqa: BLE001  (covered by the sticky price bar / dialog mask: focus it instead)
                self._js("arguments[0].focus()", inp)
            self._js("arguments[0].value='';", inp)
            inp.send_keys(pincode)
        except Exception as exc:  # noqa: BLE001
            return self.result(step, FAILED, f"Could not type the pincode: {exc.__class__.__name__}")
        self._press(check, "Check pincode")

        def settled():
            v = self.read_delivery()
            if v.get("error") and _PIN_REFUSED_RX.search(v["error"]):
                return v
            if v.get("pincode") == pincode and not v.get("has_input") and v.get("result"):
                return v
            return None
        v = self._wait(settled)
        if not v:
            return self.result(step, FAILED, f"vivo did not answer the pincode check for {pincode}.",
                               self.read_delivery().get("error", ""))
        if v.get("error"):
            self._js("const b=[...document.querySelectorAll('.el-dialog__wrapper .el-dialog__headerbtn, .el-dialog__wrapper .d-title img')]"
                     ".find(x=>x.offsetParent); if (b) b.click();")
            # 31 Dec 2026 (client report; checked by hand the same night: vivo refused two Delhi PINs for every phone and
            # delivered to 110058 / 110086 / 110001 / 400001): vivo's own delivery limit, not a page problem
            return self.result(step, STORE_REFUSED, f"vivo does not deliver this item to {pincode} (vivo's own pincode "
                               "check). Choose a delivery address with another PIN for vivo orders.", v["error"], **v)
        return self.result(step, OK, f"Delivery to {v.get('city', '')} {pincode}: {v.get('result', '')}",
                           v.get("result", ""), **v)

    def add_to_cart(self) -> Any:
        step = "add_to_cart"
        p = self.read_product()
        if p.get("out_of_stock"):
            return self.result(step, STORE_REFUSED, f"{p.get('title')} is out of stock on vivo.", "Out of stock", **p)
        btn = self.add_to_cart_control()
        if btn is None:
            return self.result(step, PAGE_CHANGED, "No 'Add to cart' button on the product page.")
        before = self._url()
        if not self._press(btn, "Add to cart"):
            return self.result(step, FAILED, "Could not press 'Add to cart'.")
        got = self._wait(lambda: self.added_dialog_shown() or self._on_sign_in_wall() or
                         (self._visible_dialog_text() and "added" not in self._visible_dialog_text().lower()
                          and self._visible_dialog_text()))
        if self._on_sign_in_wall():
            return self.sign_in_check()
        if not got:
            return self.result(step, FAILED, "No 'Added to cart' confirmation after pressing Add to cart.", url=before)
        if not self.added_dialog_shown():
            return self.result(step, STORE_REFUSED, "vivo did not add the item.", self._visible_dialog_text()[:300])
        # close the dialog with 'Confirm' (its other button, 'Check out', would leave the product page)
        conf = self._find("//div[contains(@class,'el-dialog__wrapper')]//*[@role='button' and @aria-label='Confirm']")
        if conf is not None:
            self._press(conf, "Confirm (close Added to cart)")
            self._wait(lambda: not self.added_dialog_shown(), timeout=3)
        return self.result(step, OK, f"Added to cart: {p.get('title', '')}", _ADDED_WORDS, **p)

    def open_cart(self) -> Any:
        step = "open_cart"
        try:
            self.d.get(CART_URL)
        except Exception as exc:  # noqa: BLE001
            self.log(f"[vivo] cart load: {exc.__class__.__name__}", "INFO")
        c = self._wait(lambda: self._on_sign_in_wall() or
                       (lambda r: r if (r.get("rows") or r.get("empty")) else None)(self.read_cart()))
        if self._on_sign_in_wall():
            return self.sign_in_check()
        c = self.read_cart() if c else None
        if not c or not (c.get("rows") or c.get("empty")):
            if _NOT_FOUND_RX.search(self.body_text()):
                return self.result(step, PAGE_CHANGED, f"The cart address {CART_URL} is gone.",
                                   "Oops…looks like can't find the page.")
            return self.result(step, PAGE_CHANGED, "Cart page shows neither items nor 'Your cart is empty'.")
        self._dismiss_cookie_notice()
        # each row should read '<model>,<RAM+storage>,<colour>'. Seen live 19 Dec right after the store's cookies were
        # cleared: rows showed only 'T5 Lite 44W 5G' (no variant) for a while - wait, then reload once.
        def complete():
            rr = self.read_cart()["rows"]
            return (rr or True) if all("," in r["name"] for r in rr) else None
        if not self._wait(complete):
            try:
                self.d.refresh()
            except Exception:  # noqa: BLE001
                pass
            self._wait(lambda: self.read_cart()["rows"] or self.read_cart()["empty"])
            self._wait(complete)
        c = self.read_cart()
        c["labels_complete"] = all("," in r["name"] for r in c["rows"])
        return self.result(step, OK, f"{len(c['rows'])} item(s) in the cart" + (" (empty)" if not c["rows"] else ""),
                           c.get("footer", ""), rows=c["rows"], footer=c.get("footer", ""), empty=not c["rows"],
                           labels_complete=c["labels_complete"])

    def rows_to_remove(self, keep_title: str, rows: Optional[List[Dict[str, Any]]] = None) -> List[Dict[str, Any]]:
        rows = self.read_cart()["rows"] if rows is None else rows
        return [r for r in rows if not (keep_title and _same_item(keep_title, r["name"]))]

    def clean_cart(self, keep_title: str) -> Any:
        """Deletes every cart row that is not keep_title (delete -> 'Are you sure to delete this item from your cart?'
        -> Confirm), reloading the cart after each delete (labels are stale until a reload)."""
        step = "clean_cart"
        # 19 Dec 2026 01:40 (dashboard): base.EMPTY_CART means "keep nothing" for this clean-up only; it must not become
        # the row to tick at checkout (it matched no row: "none chosen")
        from .base import EMPTY_CART
        if keep_title and keep_title != EMPTY_CART:
            self.keep_title = keep_title
        removed: List[str] = []
        if any("," not in r["name"] for r in self.read_cart()["rows"]):
            return self.result(step, FAILED, "Cart rows show no RAM/storage/colour yet - cannot tell items apart.",
                               rows=[r["name"] for r in self.read_cart()["rows"]])
        for _ in range(12):
            rows = self.read_cart()["rows"]
            extra = self.rows_to_remove(keep_title, rows)
            if not extra:
                break
            r = extra[0]
            btn = self._row_control(r["index"], "button.remove-cart-button")
            if btn is None or not self._press(btn, f"delete {r['name']}"):
                return self.result(step, PAGE_CHANGED, f"No delete button for '{r['name']}'.", removed=removed)
            xp_conf = ("//div[contains(@class,'el-dialog__wrapper')][.//*[contains(normalize-space(),'delete this item')]]"
                       "//button[@aria-label='Confirm']")
            conf = self._wait(lambda: "delete this item" in self._visible_dialog_text() and self._find(xp_conf), timeout=6)
            if not conf:
                return self.result(step, PAGE_CHANGED, "No 'Are you sure to delete this item' confirmation.",
                                   self._visible_dialog_text()[:200], removed=removed)
            self._press(conf, "Confirm delete")
            time.sleep(1.0)
            self.open_cart()   # reload: the page keeps stale names after a delete
            if any(x["name"] == r["name"] for x in self.read_cart()["rows"]) and \
                    sum(1 for x in rows if x["name"] == r["name"]) <= 1:
                return self.result(step, FAILED, f"'{r['name']}' is still in the cart after delete.", removed=removed)
            removed.append(r["name"])
        left = self.read_cart()["rows"]
        if self.rows_to_remove(keep_title, left):
            return self.result(step, FAILED, "Other items are still in the cart.", removed=removed,
                               rows=[x["name"] for x in left])
        return self.result(step, OK, f"Removed {len(removed)} other item(s); kept {[x['name'] for x in left]}",
                           removed=removed, rows=[x["name"] for x in left])

    def _row_control(self, index: int, css: str):
        try:
            return self._js("const r=document.querySelectorAll('[role=row].shop-item')[arguments[0]];"
                            "return r ? r.querySelector(arguments[1]) : null;", index, css)
        except Exception:  # noqa: BLE001
            return None

    def _selected_count(self) -> Optional[int]:
        m = re.search(r"(\d+)\s*Items? selected", self.read_cart().get("footer", ""))
        return int(m.group(1)) if m else None

    def _target_row(self, rows: List[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
        if self.keep_title:
            mine = [r for r in rows if _same_item(self.keep_title, r["name"])]
            return mine[0] if len(mine) == 1 else None
        return rows[0] if len(rows) == 1 else None

    def set_quantity(self, quantity: int) -> Any:
        step = "set_quantity"
        quantity = int(quantity or 1)
        rows = self.read_cart()["rows"]
        row = self._target_row(rows)
        if row is None:
            return self.result(step, FAILED, "Cannot tell which cart row to change (give keep_title or clean the cart).",
                               rows=[r["name"] for r in rows])
        for _ in range(abs(quantity - (row["quantity"] or 0)) + 1):
            row = self._target_row(self.read_cart()["rows"]) or row
            have = row["quantity"] or 0
            if have == quantity:
                return self.result(step, OK, f"Quantity {quantity} for {row['name']}", quantity=quantity)
            up = quantity > have
            if (row["plus_disabled"] if up else row["minus_disabled"]):
                return self.result(step, STORE_REFUSED,
                                   f"vivo's cart does not allow quantity {quantity}: the {'+' if up else '-'} button is "
                                   f"disabled at {have}.", _LIMIT_POLICY if up else "", quantity=have)
            b = self._row_control(row["index"], "button.plus-btn" if up else "button.minus-btn")
            if b is None or not self._press(b, "quantity"):
                return self.result(step, PAGE_CHANGED, "Quantity +/- button not found.")
            changed = self._wait(lambda: (self._target_row(self.read_cart()["rows"]) or {}).get("quantity") != have,
                                 timeout=6)
            if not changed:
                return self.result(step, STORE_REFUSED, f"vivo kept the quantity at {have}.", _LIMIT_POLICY if up else "",
                                   quantity=have)
        return self.result(step, FAILED, "Quantity did not reach the wanted value.")

    def start_checkout(self) -> Any:
        """Ticks only the wanted row (vivo adds items unticked: '0 Items selected'), checks the footer, presses
        'Check out'. A guest lands on passport.vivo.com (sign_in_check then says NEEDS_ACCOUNT)."""
        step = "start_checkout"
        c = self.read_cart()
        rows = c["rows"]
        if not rows:
            return self.result(step, FAILED, "The cart is empty.", _EMPTY_CART if c.get("empty") else "")
        if self.keep_title and any("," not in r["name"] for r in rows):
            return self.result(step, FAILED, "Cart rows show no RAM/storage/colour yet - cannot tell items apart.",
                               rows=[r["name"] for r in rows])
        row = self._target_row(rows)
        if row is None:
            return self.result(step, FAILED, "Several items in the cart and none chosen (give keep_title / clean the cart).",
                               rows=[r["name"] for r in rows])
        for r in rows:
            want = r["index"] == row["index"]
            if bool(r["checked"]) != want:
                before_n = self._selected_count()
                cb = self._row_control(r["index"], "[role=checkbox]")
                if cb is None or not self._press(cb, "tick cart row"):
                    return self.result(step, PAGE_CHANGED, f"No checkbox for '{r['name']}'.")

                def flipped(i=r["index"], want=want, before_n=before_n):
                    rr = self.read_cart()["rows"]
                    return (i < len(rr) and bool(rr[i]["checked"]) == want) or \
                        (before_n is not None and self._selected_count() == before_n + (1 if want else -1))
                if not self._wait(flipped, timeout=6):
                    return self.result(step, FAILED, f"vivo did not {'tick' if want else 'untick'} '{r['name']}'.",
                                       self.read_cart().get("footer", ""))
        footer = self.read_cart().get("footer", "")
        m = re.search(r"(\d+)\s*Items? selected", footer)
        if not m or int(m.group(1)) not in (1, row.get("quantity") or 1):
            return self.result(step, FAILED, f"Cart footer says '{footer}' (wanted 1 item selected).", footer)
        btn = self._find("//*[@role='button' and contains(@class,'checkout-btn')]") or \
            self._find("//*[@role='button' and normalize-space()='Check out']")
        if btn is None:
            return self.result(step, PAGE_CHANGED, "No 'Check out' button in the cart.")
        before = self._url()
        if not self._press(btn, "Check out"):
            return self.result(step, FAILED, "Could not press 'Check out'.")
        moved = self._wait(lambda: self._url() != before or self._on_sign_in_wall())
        if not moved:
            msg = self._visible_dialog_text()
            if msg:
                return self.result(step, STORE_REFUSED, "vivo did not start checkout.", msg[:300])
            return self.result(step, FAILED, "Still on the cart after pressing Check out.", footer)
        return self.result(step, OK, f"Checkout started for {row['name']} ({footer})", footer, url=self._url())

    def sign_in_check(self) -> Any:
        step = "sign_in_check"
        self._wait(lambda: self._on_sign_in_wall() or "/order/confirm" in self._url(), timeout=min(self.wait_s, 8))
        if self._on_sign_in_wall():
            # passport.vivo.com first shows #/login (only the cookie line), then #/loginPre with the sign-in choices
            self._wait(lambda: "Account sign-in" in self.body_text() and "sign-in" in self.body_text().split("Account sign-in", 1)[1])
            words = re.sub(r"\s+", " ", self.body_text())
            opts = [w for w in ("Account sign-in", "Sign in with Google authorization", "Password sign-in",
                                "Sign in with email verification code", "Create vivo account") if w in words]
            return self.result(step, NEEDS_ACCOUNT, "vivo needs a signed-in vivo account to check out (no guest checkout).",
                               " / ".join(opts) or words[:200], url=self._url())
        if "shop.vivo.com/in/order/confirm" in self._url():
            return self.result(step, OK, "Signed in: on vivo's order confirm page.", url=self._url())
        return self.result(step, PAGE_CHANGED, "Neither the sign-in page nor the order confirm page.", url=self._url())

    # --- signed-in steps on /in/order/confirm (seen 23 Dec 2026 with profiles 1-3; nothing pressed past this page) ---
    def read_confirm(self) -> Dict[str, Any]:
        """Read only: the order confirm page (saved addresses, billing, GSTIN, payment method, totals, final button)."""
        try:
            return self._js(_CONFIRM_JS) or {}
        except Exception:  # noqa: BLE001
            return {}

    def _on_confirm(self) -> Optional[Dict[str, Any]]:
        if self.confirm_path not in self._url():
            return None
        info = self._wait(lambda: (lambda c: c if c.get("on_page") else None)(self.read_confirm()))
        return info or None

    @staticmethod
    def _saved_text(saved: Dict[str, Any]) -> str:
        """One vivo address row as text for the matchers: the street line + its PIN (the place words after it)."""
        return f"{saved.get('street') or ''}, {saved.get('pincode') or ''} {saved.get('place') or ''}"

    @classmethod
    def address_matches(cls, wanted: Dict[str, Any], saved: Dict[str, Any]) -> bool:
        """A saved vivo address is the chosen one when the PIN is the same, the house numbers are whole words of its
        street line in the same order (delivery_addresses.matches) and most of the house + area words are in it (vivo
        shows one 'Full Address' line, e.g. 'Second Floor, AB-12C, Village Samplepur, Samplepur Road, Testapuri' for house
        'Second Floor, AB-12C, Village Samplepur' + area 'Samplepur Road, Testapuri'). 27 Dec 2026 (review R4-F2): never
        a substring ('Flat 1' is not 'Flat 12')."""
        pin = saved_address.pin_of(wanted)
        if not pin or pin != str(saved.get("pincode") or ""):
            return False
        return saved_address.same_address(wanted, cls._saved_text(saved))

    @classmethod
    def same_place(cls, wanted: Dict[str, Any], saved: Dict[str, Any]) -> bool:
        """27 Dec 2026 (Phase B): the chosen address already saved on vivo in OTHER words ('Flat No. 1, Test Bldg' for
        'Flat 1, Test Building'): same PIN, the house numbers as whole words in the same order and at least half of the
        area words (saved_address.same_place; review R4-F2: 'Plot 5, Sector 12' is not 'Flat 12, Sector 5'). Such a row
        is selected instead of adding a second copy. A house line without any number never matches this way."""
        pin = saved_address.pin_of(wanted)
        if not pin or pin != str(saved.get("pincode") or ""):
            return False
        return saved_address.same_place(wanted, cls._saved_text(saved))

    # --- adding a missing address on the confirm page (27 Dec 2026, Phase B) ---------------------------------------
    # vivo's 'Add address' form (seen 23 Dec 2026 on My Account > Addresses while setting up profiles 1-3, evidence
    # analysis/signin_setup_1223/vivo/raw/p1_03_add_form.html; the confirm page's [Add address] opens vivo's address
    # panel - that it is the SAME .details form there is NOT SEEN live): boxes found by their aria-labels 'Please enter
    # name' / 'Please enter address' (one 'Full Address' line, max 500) / 'Please enter landmark' / 'Please enter
    # pincode' (6) / 'Please enter phone number' (10); State and City are filled by vivo from the PIN (disabled); Email
    # is optional (left empty: the 23 Dec save worked without it); 'Use as default' is never pressed; the data-consent
    # declaration ('...vivo collects the necessary personal data to process my order, including delivery...') is
    # unticked and 'Save' (#save-address) stays greyed until it is ticked: it is ticked ONLY when Save is still greyed
    # with every box filled and no error shown (the owner ticked it by hand on 23 Dec 2026 for each profile).
    ADD_FIELDS = {"name": "Please enter name", "address": "Please enter address", "landmark": "Please enter landmark",
                  "pincode": "Please enter pincode", "phone": "Please enter phone number",
                  "state": "Please enter state", "city": "Please enter city"}
    # NOT SEEN LIVE: vivo's words for a full address book / an unknown PIN; these only sort the stop message, the
    # store's own words are always shown
    BOOK_FULL_RX = re.compile(r"(maximum|max\.?|at most|up to|upto|limit)\b.{0,40}\baddress|address(es)?\b.{0,40}\b"
                              r"(limit|maximum|full|exceed)|cannot add more|can't add more|no more address", re.I)
    PIN_BAD_RX = re.compile(r"can ?not be delivered|not deliverable|not serviceable|no delivery|invalid pin|incorrect pin|"
                            r"wrong pin|pin ?code (does not exist|not found|is not valid)|not (available|supported) "
                            r"(for|at|in) (this|the) pin", re.I)

    _FORM_JS = r"""
const vis = e => !!e && e.getClientRects().length > 0 && getComputedStyle(e).visibility !== 'hidden';
const t = e => (e ? (e.innerText || e.textContent || '') : '').replace(/\s+/g, ' ').trim();
const labels = arguments[0];
const pin = [...document.querySelectorAll('input')].find(i => vis(i) && i.getAttribute('aria-label') === labels.pincode);
if (!pin) return null;
const root = pin.closest('.details, [role=dialog], .el-dialog') || pin.closest('form') || document.body;
const box = k => [...root.querySelectorAll('input')].find(i => i.getAttribute('aria-label') === labels[k]) || null;
const save = root.querySelector('#save-address') || [...root.querySelectorAll('[role=button], button')]
  .find(b => vis(b) && /^\s*save\s*$/i.test(t(b))) || null;
const errs = [...root.querySelectorAll('[class*=error], [class*=err-], .el-form-item__error, [role=alert]')]
  .filter(e => vis(e) && !e.closest('.privacy-box')).map(t).filter(Boolean);
const toast = [...document.querySelectorAll('.el-message, .el-notification')].filter(vis).map(t).filter(Boolean);
const values = {}; for (const k of Object.keys(labels)) { const b = box(k); values[k] = b ? b.value : null; }
const def = root.querySelector('[role=checkbox][aria-label="Use as default"]');
return {root: root, values: values, errors: errs, toast: toast,
        save: save, save_enabled: !!save && save.getAttribute('aria-disabled') !== 'true' && !/\bbtn-disable\b/.test(save.className),
        privacy: !!root.querySelector('.privacy-box'), default_ticked: !!def && def.getAttribute('aria-checked') === 'true'};"""

    # 27 Dec 2026 (review R4-F10): the words of vivo's data-consent declaration (seen 23 Dec 2026: '...vivo collects
    # the necessary personal data to process my order, including delivery...'); marketing / newsletter words never
    CONSENT_RX = re.compile(r"(personal (data|details|information)|these details|my (data|details)).{0,80}"
                            r"(process|deliver|fulfil)|(process|deliver)\w*\b.{0,40}\b(my|this|the)\b.{0,15}\border", re.I)
    NOT_CONSENT_RX = re.compile(r"newsletter|marketing|promotion|subscri|offers|advert|whatsapp|\bsms\b|"
                                r"use as default|default address", re.I)
    _CONSENT_JS = r"""
const r = arguments[0]; const p = r && r.querySelector('.privacy-box'); if (!p) return {count: 0, words: ''};
const vis = e => !!e && e.getClientRects().length > 0;
const words = (p.innerText || p.textContent || '').replace(/\s+/g, ' ').trim();
const found = [...p.querySelectorAll('[role=checkbox], input[type=checkbox], :scope > svg, :scope > i, :scope > .check')]
  .filter(e => vis(e) && !e.closest('a, [role=link]'));
const top = found.filter(e => !found.some(o => o !== e && o.contains(e)));
return {count: top.length, control: top.length === 1 ? top[0] : null, words: words,
        checked: top.length === 1 && (top[0].getAttribute('aria-checked') === 'true' || top[0].checked === true)};"""

    def _consent_box(self, form: Dict[str, Any]) -> Dict[str, Any]:
        """The data-consent checkbox in vivo's '.privacy-box', or {'problem': why it is not ticked}."""
        try:
            got = self._js(self._CONSENT_JS, form.get("root")) or {}
        except Exception:  # noqa: BLE001
            got = {}
        words = str(got.get("words") or "")[:300]
        if not got.get("count"):
            return {"problem": "could not be found (no checkbox in vivo's declaration)", "words": words}
        if got["count"] > 1:
            return {"problem": f"area holds {got['count']} tick boxes (only the data-processing declaration may be "
                               "ticked)", "words": words}
        if self.NOT_CONSENT_RX.search(words) or not self.CONSENT_RX.search(words):
            return {"problem": f"reads '{words[:160]}', which is not vivo's data-processing declaration", "words": words}
        if got.get("checked"):
            return {"problem": "is already ticked", "words": words}
        return {"control": got.get("control"), "words": words}

    def _add_form(self) -> Optional[Dict[str, Any]]:
        try:
            return self._js(self._FORM_JS, self.ADD_FIELDS) or None
        except Exception:  # noqa: BLE001
            return None

    def _add_box(self, key: str):
        try:
            return self._js("const r = arguments[0]; if (!r) return null; return [...r.querySelectorAll('input')]"
                            ".find(i => i.getAttribute('aria-label') === arguments[1]) || null;",
                            (self._add_form() or {}).get("root"), self.ADD_FIELDS[key])
        except Exception:  # noqa: BLE001
            return None

    def _type_add(self, key: str, value: str) -> bool:
        el = self._add_box(key)
        if el is None:
            return False
        from selenium.webdriver.common.keys import Keys
        try:
            self._js("arguments[0].scrollIntoView({block:'center'})", el)
            el.click()
            el.clear()
            el.send_keys(value)
            el.send_keys(Keys.TAB)            # vivo checks a box when it is left (23 Dec 2026 fill tool did the same)
        except Exception:  # noqa: BLE001
            return False
        got = str(self._js("return arguments[0].value || ''", el))
        if key in ("pincode", "phone"):
            return re.sub(r"\D", "", got) == re.sub(r"\D", "", value)
        return " ".join(got.split()).lower() == " ".join(value.split()).lower()

    def _close_add_form(self) -> None:
        """Leaves the page as it was: the form's own 'Cancel' (never Save)."""
        try:
            self._js(r"""const r = arguments[0]; if (!r) return;
                const c = [...r.querySelectorAll('[role=button], button, .cancel')].find(b => /^\s*cancel\s*$/i.test(b.innerText || ''));
                if (c) c.click();""", (self._add_form() or {}).get("root"))
        except Exception:  # noqa: BLE001
            pass

    def _store_words_now(self, form: Optional[Dict[str, Any]] = None) -> str:
        form = form or self._add_form() or {}
        words = list(dict.fromkeys(list(form.get("errors") or []) + list(form.get("toast") or [])))
        try:
            toast = self._js(r"""return [...document.querySelectorAll('.el-message, .el-notification, [role=alert]')]
                .filter(e => e.getClientRects().length).map(e => (e.innerText || '').replace(/\s+/g, ' ').trim())
                .filter(Boolean);""") or []
        except Exception:  # noqa: BLE001
            toast = []
        dlg = self._visible_dialog_text()
        return " | ".join(dict.fromkeys(words + list(toast) + ([dlg] if dlg and not form else []))).strip()[:300]

    def _refusal(self, words: str) -> str:
        if self.BOOK_FULL_RX.search(words):
            return "vivo's address book is full: it did not take another address (delete an old address on this vivo " \
                   "account, or use another profile)"
        if self.PIN_BAD_RX.search(words) or _PIN_REFUSED_RX.search(words):
            return "vivo does not deliver to this PIN / does not know it"
        return "vivo did not accept the new address"

    def add_address(self, address: Dict[str, Any], saved_brief: List[str]) -> Any:
        """Adds the chosen app address through vivo's own 'Add address' form on the confirm page: name, the full address
        line (house + area), landmark, PIN, phone; State / City come from vivo's PIN lookup. Presses only 'Add address'
        and the form's 'Save' (and the data-consent tick when Save stays greyed, see ADD_FIELDS). On a store refusal the
        form is closed with its Cancel and vivo's own words are returned (STORE_REFUSED); nothing else is changed."""
        step = "select_address"
        a = dict(address or {})
        pin = re.sub(r"\D", "", str(a.get("pincode") or ""))
        mobile = re.sub(r"\D", "", str(a.get("mobile") or ""))[-10:]
        line = ", ".join(x for x in (" ".join(str(a.get("house") or "").split()),
                                     " ".join(str(a.get("area") or "").split())) if x)
        name = " ".join(str(a.get("name") or "").split())
        keep = ("add it to the account's vivo address book first" if saved_brief else
                "This vivo account has no saved delivery address; add the address to the account's vivo address book "
                "first (Account Setup / vivo My Account > Addresses)")
        if not (len(pin) == 6 and len(mobile) == 10 and line and name):
            return self.result(step, FAILED, f"The chosen address is not on this vivo account and it lacks a name, a "
                               f"10-digit mobile, a house line or a 6-digit PIN to add it: {keep}.",
                               " | ".join(saved_brief)[:300], saved=saved_brief)
        btn = self._js("return [...document.querySelectorAll('.add-address-box[role=button], .add-address-box')]"
                       ".find(e => e.getClientRects().length) || null;")
        if btn is None or not self._press(btn, "Add address"):
            return self.result(step, FAILED, f"The chosen address is not saved on this vivo account and vivo's 'Add "
                               f"address' is not on the confirm page: {keep}.", " | ".join(saved_brief)[:300],
                               saved=saved_brief)
        form = self._wait(self._add_form, timeout=min(self.wait_s, 8))
        if not form:
            return self.result(step, FAILED, f"The chosen address is not saved on this vivo account and vivo's 'Add "
                               f"address' form did not open (no 'Please enter pincode' box): {keep}.",
                               " | ".join(saved_brief)[:300], saved=saved_brief)
        self.log(f"[vivo] adding the chosen address on vivo (PIN {pin}) through its 'Add address' form", "ACTION")
        plan = [("name", name), ("address", line)]
        if a.get("landmark") and (form.get("values") or {}).get("landmark") is not None:
            plan.append(("landmark", " ".join(str(a["landmark"]).split())))
        plan += [("pincode", pin), ("phone", mobile)]
        for key, value in plan:
            if not self._type_add(key, value):
                words = self._store_words_now()
                self._close_add_form()
                return self.result(step, STORE_REFUSED if words else FAILED,
                                   f"vivo's 'Add address' form did not take the {key} '{value}'"
                                   + (f" ({self._refusal(words)})" if words else "") + ". Nothing was added.", words)
            if key == "pincode":
                # vivo fills State / City from the PIN; an unknown / undeliverable PIN shows its words instead
                self._wait(lambda: (lambda f: f and ((f.get("values") or {}).get("state") or f.get("errors")
                                                     or f.get("toast")))(self._add_form()), timeout=min(self.wait_s, 8))
                form = self._add_form() or {}
                words = self._store_words_now(form)
                if words and not (form.get("values") or {}).get("state"):
                    self._close_add_form()
                    why = self._refusal(words)
                    if why.startswith("vivo did not accept"):
                        why = "vivo does not deliver to this PIN / does not know it"
                    return self.result(step, STORE_REFUSED, f"{why}: PIN {pin} got no State / City from vivo's PIN "
                                       "lookup. Nothing was added.", words, pincode=pin)
        form = self._add_form() or {}
        words = self._store_words_now(form)
        if words:
            self._close_add_form()
            return self.result(step, STORE_REFUSED, f"{self._refusal(words)}. Nothing was added.", words)
        if self.req.get("rehearsal"):
            # 27 Dec 2026 (review R4-F14): a Test-only run never changes the store account: stop before the consent
            # tick and 'Save', close the form with its Cancel and say so
            self._close_add_form()
            return self.result(step, FAILED, f"Test only (rehearsal finished before saving): the chosen address is "
                               f"missing from this vivo account (PIN {pin}). vivo's 'Add address' form was filled "
                               "and closed with its Cancel before the consent tick and 'Save', so nothing was added to "
                               "the store account. A real order adds it there and goes on.",
                               values=form.get("values"), rehearsal_stop=True)
        if not form.get("save_enabled") and form.get("privacy"):
            # 27 Dec 2026 (review R4-F10): the tick goes ONLY on the data-processing declaration, read by its words, and
            # only once vivo's PIN lookup filled the State (a slow lookup must not leave a ticked box and a greyed Save);
            # the checkbox itself is clicked, never the box around it or a link in it; anything else = no tick, a stop.
            consent = self._consent_box(form)
            if not (form.get("values") or {}).get("state"):
                self._close_add_form()
                return self.result(step, FAILED, f"vivo's PIN lookup filled no State for PIN {pin} yet, so its "
                                   "data-consent declaration was not ticked. Nothing was added.", values=form.get("values"))
            if consent.get("problem"):
                self._close_add_form()
                return self.result(step, FAILED, f"vivo's 'Add address' form keeps 'Save' greyed and its tick box "
                                   f"{consent['problem']}, so nothing was ticked. Nothing was added.",
                                   consent.get("words", ""))
            icon = consent.get("control")
            try:
                icon.click()
            except Exception:  # noqa: BLE001
                self._js("arguments[0].dispatchEvent(new MouseEvent('click', {bubbles: true}))", icon)
            self.log("[vivo] ticked the address form's data-consent declaration (needed to save a delivery address; "
                     "'Use as default' left as vivo set it)", "ACTION")
            self._wait(lambda: (self._add_form() or {}).get("save_enabled"), timeout=min(self.wait_s, 4))
            form = self._add_form() or {}
        if not form.get("save_enabled") or form.get("save") is None:
            words = self._store_words_now(form)
            self._close_add_form()
            return self.result(step, STORE_REFUSED if words else FAILED, "vivo kept 'Save' greyed on its 'Add address' "
                               "form" + (f" ({self._refusal(words)})" if words else " (vivo showed no message)")
                               + ". Nothing was added.", words, values=form.get("values"))
        state = str((form.get("values") or {}).get("state") or "")
        if state and a.get("state") and re.sub(r"[^a-z]", "", state.lower()) != re.sub(r"[^a-z]", "", str(a["state"]).lower()):
            self.log(f"[vivo] vivo put PIN {pin} in '{state}', the app's address says '{a['state']}'", "WARNING")
        before = len(self.read_confirm().get("addresses") or [])
        if not self._press(form["save"], "Save"):
            self._close_add_form()
            return self.result(step, FAILED, "Could not press 'Save' on vivo's 'Add address' form. Nothing was added.")

        def settled():
            f = self._add_form()
            if f and (f.get("errors") or f.get("toast")):
                return "error"
            rows = self.read_confirm().get("addresses") or []
            if any(self.address_matches(a, r) or self.same_place(a, r) for r in rows) and (not f or len(rows) > before):
                return "saved"
            if not f and self._visible_dialog_text():
                return "error"
            return None
        got = self._wait(settled, timeout=min(self.wait_s, 10))
        if got != "saved":
            words = self._store_words_now()
            self._close_add_form()
            return self.result(step, STORE_REFUSED if words else FAILED,
                               (f"{self._refusal(words)}" if words else "vivo did not show the new address after 'Save'")
                               + ". Nothing was ordered.", words)
        self.log(f"[vivo] the new address (PIN {pin}) is saved on the vivo account", "SUCCESS")
        return self.result(step, OK, f"Added the chosen address on vivo (PIN {pin}).", added=True)

    def select_address(self, address: Dict[str, Any]) -> Any:
        """Picks the saved vivo address that is the chosen delivery address (same PIN + street words, or the same house
        numbers written differently: same_place) and checks vivo shows it selected. 27 Dec 2026 (Phase B): when it is
        not saved, it is ADDED through vivo's 'Add address' form (add_address), then selected and checked (PIN + name).
        Never edits or deletes an address. No address chosen: vivo's selected saved address is kept and reported."""
        step = "select_address"
        info = self._on_confirm()
        if not info:
            return self.result(step, PAGE_CHANGED, "Not on vivo's order confirm page.", url=self._url())
        saved = info.get("addresses") or []
        brief = [f"{a['name']}, {a['street']}, {a['pincode']} {a['place']}".strip() for a in saved]
        address = dict(address or {})
        has_pin = bool(re.sub(r"\D", "", str(address.get("pincode") or "")))
        if not saved and not has_pin:
            return self.result(step, FAILED, "This vivo account has no saved delivery address: add the address to the "
                               "account's vivo address book first (Account Setup / vivo My Account > Addresses).",
                               "Add address", saved=[])
        if not has_pin:
            cur = next((a for a in saved if a["checked"]), None)
            if cur is None:
                return self.result(step, FAILED, "No address was chosen and vivo shows none selected.", saved=brief)
            return self.result(step, OK, f"No address chosen: vivo's selected saved address is used: {brief[cur['index']]}",
                               address=cur, saved=brief)
        mine = [a for a in saved if self.address_matches(address, a)]
        if not mine:
            mine = [a for a in saved if self.same_place(address, a)]
            if mine:
                self.log(f"[vivo] the chosen address is already saved on vivo in other words ('{mine[0]['street']}'): "
                         "selecting it, nothing added", "INFO")
        added = False
        if not mine:
            want = ", ".join(str(address.get(k)) for k in ("name", "house", "area", "pincode") if address.get(k))
            r = self.add_address(address, brief)
            if not r.ok:
                if r.state == FAILED and saved and "address book first" in r.detail:
                    return self.result(step, FAILED, f"None of the {len(saved)} saved address(es) on this vivo account "
                                       f"is the chosen one ({want}); {r.detail[0].lower() + r.detail[1:]}",
                                       r.store_words, saved=brief)
                return r
            added = True
            now = self.read_confirm().get("addresses") or []
            mine = [x for x in now if self.address_matches(address, x)] or [x for x in now if self.same_place(address, x)]
            if not mine:
                return self.result(step, FAILED, f"vivo saved the address but its list does not show it ({want}). "
                                   "Nothing was ordered.")
            brief = [f"{x['name']}, {x['street']}, {x['pincode']} {x['place']}".strip() for x in now]
        pick = next((a for a in mine if a["checked"]), mine[0])
        if not pick["checked"]:
            radio = self._js("const w=document.querySelectorAll('.address-list-box .address-item-wrapper')[arguments[0]];"
                             "return w ? w.querySelector('[role=radio]') : null;", pick["index"])
            if radio is None or not self._press(radio, "saved address"):
                return self.result(step, PAGE_CHANGED, f"Could not press the saved address '{brief[pick['index']]}'.")
            ok = self._wait(lambda: (self.read_confirm().get("addresses") or [{}] * (pick["index"] + 1))
                            [pick["index"]].get("checked"), timeout=8)
            if not ok:
                return self.result(step, FAILED, f"vivo did not select the saved address '{brief[pick['index']]}'.")
        now = self.read_confirm()
        chosen = next((a for a in now.get("addresses") or [] if a.get("checked")), None) or pick
        digits = re.sub(r"\D", "", chosen.get("phone", ""))
        notes = []
        if address.get("name") and _norm_spec(address["name"]) != _norm_spec(chosen.get("name", "")):
            notes.append(f"name on vivo is '{chosen.get('name')}'")
        if address.get("mobile") and not digits.endswith(re.sub(r"\D", "", str(address["mobile"]))[-10:]):
            notes.append(f"phone on vivo is '{chosen.get('phone')}'")
        pin = re.sub(r"\D", "", str(address.get("pincode") or ""))
        if added and (str(chosen.get("pincode") or "") != pin or any(n.startswith("name") for n in notes)):
            # the page must show what was just typed (PIN + name) before the order can go on
            return self.result(step, FAILED, f"After adding the address vivo selects '{chosen.get('name')}, "
                               f"{chosen.get('pincode')}', not '{address.get('name')}, {pin}'. Nothing was ordered.")
        return self.result(step, OK, ("Added and selected" if added else "Deliver to the saved address")
                           + f" {chosen.get('name')}, {chosen.get('street')}, "
                           f"{chosen.get('pincode')} {chosen.get('place')}" + (f" ({'; '.join(notes)})" if notes else "")
                           + (f"; {len(mine)} saved addresses match, the selected one is used" if len(mine) > 1 else ""),
                           address=chosen, saved=brief, billing_same=now.get("billing_same"), notes=notes, added=added)

    def set_gst(self, gst_number: str, business_name: str = "") -> Any:
        """'Use GSTIN' on the confirm page: ticked it shows 'GSTIN *', a fixed state prefix taken from the delivery address
        ('07' for Delhi, seen 23 Dec 2026) and a 13-character box. A GSTIN from another state is refused before
        typing (vivo cannot take it). NOT seen live: what vivo shows after a GSTIN is typed (its check / company name)."""
        step = "set_gst"
        gst = re.sub(r"\s", "", str(gst_number or "")).upper()
        if not re.fullmatch(r"\d{2}[A-Z0-9]{13}", gst):
            return self.result(step, FAILED, f"'{gst_number}' is not a 15-character GSTIN.")
        info = self._on_confirm()
        if not info:
            return self.result(step, PAGE_CHANGED, "Not on vivo's order confirm page.", url=self._url())
        if not info.get("gst_box"):
            return self.result(step, PAGE_CHANGED, "No 'Use GSTIN' option on the confirm page.")
        box = lambda: self._js("return document.querySelector('.gst-title[role=checkbox]')")  # noqa: E731
        if not info.get("gst_ticked"):
            if not self._press(box(), "Use GSTIN"):
                return self.result(step, PAGE_CHANGED, "Could not press 'Use GSTIN'.")
            if not self._wait(lambda: self._js("return document.querySelector('.gst-code-box input')"), timeout=6):
                return self.result(step, FAILED, "'Use GSTIN' showed no GSTIN box.")
        info = self.read_confirm()
        prefix = re.sub(r"\D", "", info.get("gst_prefix") or "")
        if prefix and not gst.startswith(prefix):
            self._press(box(), "untick Use GSTIN")   # leave the page as it was: retail invoice
            return self.result(step, STORE_REFUSED, f"vivo fixes the GSTIN state code to {prefix} (the delivery address's "
                               f"state); GSTIN {gst} is from state {gst[:2]}.", f"GSTIN * {prefix}", prefix=prefix)
        rest = gst[len(prefix):]
        inp = self._js("return document.querySelector('.gst-code-box input')")
        try:
            self._js("arguments[0].scrollIntoView({block:'center'})", inp)
            inp.click()
            inp.clear()
            inp.send_keys(rest)
        except Exception as exc:  # noqa: BLE001
            return self.result(step, FAILED, f"Could not type the GSTIN: {exc.__class__.__name__}")
        self._wait(lambda: self.read_confirm().get("gst_info"), timeout=min(4.0, self.wait_s))
        after = self.read_confirm()
        words = after.get("gst_info", "")
        if (after.get("gst_value") or "").upper() != rest:
            return self.result(step, FAILED, f"vivo's GSTIN box shows '{after.get('gst_value')}', not '{rest}'.", words)
        if re.search(r"invalid|incorrect|not valid|error|wrong|does not match", words, re.I):
            return self.result(step, STORE_REFUSED, f"vivo did not accept GSTIN {gst}.", words)
        return self.result(step, OK, f"GSTIN {gst} entered ({prefix} + {rest})" + (f"; vivo says '{words}'" if words else ""),
                           words, gst=gst, company_info=words, business_name=business_name)

    def read_payment_methods(self) -> Any:
        """Read only: the confirm page's 'Payment method' (seen: 'Online payments', nothing else - no Cash on Delivery)."""
        step = "read_payment_methods"
        info = self._on_confirm()
        if not info:
            return self.result(step, PAGE_CHANGED, "Not on vivo's order confirm page.", url=self._url())
        opts = info.get("payment_options") or []
        if not opts:
            return self.result(step, PAGE_CHANGED, "No 'Payment method' on vivo's confirm page.")
        cod = any(re.search(r"cash on delivery|\bcod\b|pay on delivery", o, re.I) for o in opts)
        self.payment_methods_seen = tuple(opts)
        return self.result(step, OK, f"vivo's confirm page lists: {', '.join(opts)}" + ("" if cod else
                           " (no Cash on Delivery)") + f"; UPI / cards / Net Banking are chosen on vivo's payment page "
                           f"after '{info.get('button_text') or FINAL_BUTTON}'", f"{info.get('payment_title')}: "
                           + ", ".join(opts), methods=opts, cod_offered=cod, payment_page_methods_per_faq=list(PAYMENT_FAQ_METHODS),
                           total=info.get("payable", ""), button_text=info.get("button_text", ""))

    def select_payment(self, method: str) -> Any:
        """vivo's confirm page has one payment choice, 'Online payments' (already chosen); the method itself (UPI / card
        / Net Banking) is picked on vivo's payment page AFTER 'Place order'. So: COD -> refused in vivo's words; UPI /
        cards / Net Banking -> OK (nothing to press here); anything else -> not built. Never presses anything."""
        step = "select_payment"
        want = re.sub(r"\s+", " ", str(method or "").strip().lower())
        if re.search(r"\bcod\b|cash on delivery|pay on delivery", want):
            info = self.read_confirm() if self.confirm_path in self._url() else {}
            opts = info.get("payment_options") or [ONLINE_PAYMENTS]
            return self.result(step, STORE_REFUSED, "vivo takes online payment only (no Cash on Delivery).",
                               f"Payment method: {', '.join(opts)}. {COD_ANSWER}", methods=opts)
        info = self._on_confirm()
        if not info:
            return self.result(step, PAGE_CHANGED, "Not on vivo's order confirm page.", url=self._url())
        opts = info.get("payment_options") or []
        label = _ONLINE_METHODS.get(want)
        if not label:
            return self.unsupported(step, f"Paying vivo by {method!r} is not built (vivo's payment page after "
                                    f"'{FINAL_BUTTON}' is not seen).")
        if ONLINE_PAYMENTS not in opts:
            return self.result(step, STORE_REFUSED, f"vivo's confirm page does not offer '{ONLINE_PAYMENTS}'.",
                               f"{info.get('payment_title')}: {', '.join(opts)}", methods=opts)
        self._chosen_method = label
        button = info.get("button_text") or FINAL_BUTTON
        return self.result(step, OK, f"'{ONLINE_PAYMENTS}' is vivo's only choice here (already chosen); {label} is picked "
                           f"on vivo's payment page after '{button}' (not pressed).", f"{info.get('payment_title')}: "
                           + ", ".join(opts), method=ONLINE_PAYMENTS, wanted=label, picked_on_payment_page=True,
                           button_text=button, button_enabled=info.get("button_enabled"))

    def final_review(self) -> Any:
        """FINAL_STEP on the confirm page: payable amount, the selected address, payment, GSTIN and the final button's
        words ('Place order', seen). Never presses anything. A dialog over the page (e.g. a limit message) ends here with
        vivo's words."""
        step = "final_review"
        info = self._on_confirm()
        if not info:
            return self.result(step, PAGE_CHANGED, "Not on vivo's order confirm page.", url=self._url())
        dlg = self._visible_dialog_text()
        if dlg:
            return self.result(step, STORE_REFUSED, "vivo shows a message over its confirm page.", dlg[:300])
        if not info.get("button_text"):
            return self.result(step, PAGE_CHANGED, f"No '{FINAL_BUTTON}' button on vivo's confirm page.")
        chosen = next((a for a in info.get("addresses") or [] if a.get("checked")), None)
        if chosen is None:
            return self.result(step, FAILED, "No delivery address is selected on vivo's confirm page.",
                               "Add address" if not info.get("addresses") else "")
        total = info.get("payable") or info.get("footer_total", "")
        opts = ", ".join(info.get("payment_options") or [])
        enabled = info.get("button_enabled")
        return self.result(step, FINAL_STEP, f"Last page before the order: total {total or '?'}; deliver to "
                           f"{chosen.get('name')}, {chosen.get('pincode')}; payment '{opts}'; button "
                           f"'{info['button_text']}' (not pressed" + ("" if enabled else ", shown disabled") + ")",
                           info.get("terms", ""), total=total, button_text=info["button_text"], button_enabled=enabled,
                           opened_method=opts, chosen_method=getattr(self, "_chosen_method", ""), address=chosen,
                           gst={"ticked": info.get("gst_ticked"), "prefix": info.get("gst_prefix"),
                                "value": info.get("gst_value"), "info": info.get("gst_info")},
                           items=info.get("items"), price_rows=info.get("price_rows"), delivery=info.get("delivery", ""),
                           url=self._url())
