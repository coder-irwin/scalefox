"""Payment step for the brand stores (Samsung, Apple; Vivo / OPPO / Xiaomi pluggable later), 19 Dec 2026.

The brand pipeline (brand_checkout/orders.py) runs the store adapter up to the last page before payment (FINAL_STEP).
This processor then does the payment step with the SAME machinery the 5 marketplaces use:
- the adapter opens the payment panel (adapter.select_payment), the store-specific bits that are not in the adapters
  (where the panel's pay button is, how a bank is chosen) live in the small per-store hooks below;
- every press that can pay / place an order goes through review_guard.confirm_final (the person's approval in the
  dashboard; a Test-only run stops there, exactly like the marketplaces) - nothing is pressed before it;
- UPI: Samsung's own adapter.place_order_upi_qr(approved=True) after approval -> finish_flow('awaiting_upi_qr') so
  upi_watch shows the QR; Apple has no UPI end of flow yet (refused with a clear error);
- cards: the app's saved card (get_configured_card: number, expiry, name and, since 27 Dec 2026, the CVV saved with the
  card; a CVV given for the buy still wins) typed into adapter.card_form()'s boxes, the CVV handed to the person only
  when none is known (wait_for_person_cvv); never ticks 'save card' and unticks a pre-ticked one inside the store's card
  form (untick_save_card_in_form); then settle_after_pay + finish_flow('awaiting_bank') so the dashboard's bank-OTP box
  is used (the PERSON types the bank OTP);
- vivo / OPPO / Mi create the order at their final button: a payment failure after it sets
  run_context['unpaid_store_order'] = {'order_id', 'store'} for the Orders row (_mark_unpaid);
- net banking: the bank chosen in the order window (run_context bank_name, bank_names) picked on the store's panel;
- vivo / OPPO / Mi (24 Dec 2026): the final button creates the order and opens the store's own payment page, where UPI
  and Net Banking are continued after the same approval (brand_pay_pages; _pay_method_after_order);
- cash on delivery: the store's refusal in the cod_missing wording (handle_pipeline_error -> 'COD not available' row).
"""
from __future__ import annotations

import re
import time
from typing import Any, Dict, List, Optional

from .base_payment import (BasePaymentSystem, bank_names, card_has_full_details, card_last4, card_not_saved_error,
                           decline_save_card_prompt, fill_cvv_anywhere, get_configured_card, select_saved_card_generic,
                           settle_after_pay, stop_if_card_check, wait_for_person_cvv)

# What each brand store can be ORDERED with through this processor (payment_systems.PAYMENT_METHODS_BY_PLATFORM
# offers the same lists to the order window). A store that is not listed is not ordering yet.
READY_METHODS: Dict[str, tuple] = {
    "samsung": ("upi", "cards", "netbanking"),
    # 19 Dec 2026 13:3x (owner-pasted): Apple's review page 'Ready to place your order?' ends with a T&C-of-Sale box and
    # 'Continue to UPI Payment' / 'Continue to Net Banking Payment'. The page after that press (Apple's UPI QR) is NOT seen.
    "apple": ("upi", "cards", "netbanking"),
    # 23 Dec 2026 (signed-in profiles 1-3, read only): vivo's confirm page offers only 'Online payments' and its final
    # button 'Place order' CREATES the order; UPI / card / Net Banking are picked afterwards on vivo's payment page (NOT
    # seen - reaching it creates an order). These three are what vivo's payment FAQ (shop.vivo.com/in/sp/payment) lists;
    # no COD ("Is Cash on delivery available? No"). See _VivoHooks / _pay_method_after_order.
    "vivo": ("upi", "cards", "netbanking"),
    # 23 Dec 2026 (Mi helper, signed-in profiles 1-3, read only): mi.com/in/checkout has two radios, 'Online payment'
    # (Mi lists Credit or Debit card / UPI / Net Banking / EMI / BNPL / Wallet - picked on Mi's own payment page AFTER
    # 'Pay now', NOT seen) and 'Cash On Delivery'; the one final button reads 'Pay now' for both. See _XiaomiHooks.
    "xiaomi": ("cod", "upi", "cards", "netbanking"),
    # 24 Dec 2026 (owner-approved build #1): OPPO's 'Place order' opens payment.oppo.com, where UPI (a UPI ID only, no
    # QR), Net Banking and the app's saved card are done by brand_pay_pages.OppoPaymentPage.
    # 24 Dec 2026 16:28 live: OPPO's payment page shows NO UPI - its own CSS hides the UPI-ID ('VPA') section
    # ('.payment-method__list .method-item:has(.vpa) { display: none !important }'). Card and Net Banking only.
    "oppo": ("netbanking", "cards"),
}
NOT_ORDERING_YET: Dict[str, str] = {}   # 24 Dec 2026: OPPO orders too (see READY_METHODS)
# stores whose payment page (brand_pay_pages) takes the app's saved card; vivo joins once its card form is seen
CARD_PAGE_STORES = ("oppo", "xiaomi", "vivo")   # vivo: Paytm's card pop-up (seen 24 Dec 2026 ~10:00)
CARD_WORDS = {"cards", "card", "credit_debit", "credit card", "debit card"}
NETBANKING_WORDS = {"netbanking", "net banking", "nb"}
COD_WORDS = {"cod", "cash on delivery", "pay on delivery"}


def _norm(s: Any) -> str:
    return re.sub(r"[^a-z0-9]", "", str(s or "").lower())


def bank_match(wanted: str, labels: List[str]) -> Optional[str]:
    """The label on a store's bank list that is the bank asked for ('HDFC Bank' -> 'HDFC Bank - Retail', 'HDFC';
    'Punjab National Bank' -> 'PunjabNationalBank'). Corporate log-ins only when asked for. None when no label fits."""
    names = bank_names(wanted)
    want = {_norm(n) for n in names if _norm(n)}
    corporate_ok = bool(re.search(r"corp", str(wanted or ""), re.I))
    best = None
    for label in labels:
        if not label or (re.search(r"corp", label, re.I) and not corporate_ok):
            continue
        key = _norm(label)
        theirs = {_norm(n) for n in bank_names(label)}
        if key in want:
            score = 3
        elif want & theirs:
            score = 2
        elif any(w and len(w) >= 4 and key.startswith(w) for w in want):
            score = 1
        else:
            continue
        rank = (score, -len(label))
        if best is None or rank > best[0]:
            best = (rank, label)
    return best[1] if best else None


# 19 Dec 2026 (owner): boxes the app never leaves ticked - save / secure card, marketing / newsletter, subscriptions,
# protection plans, trade-in. A box whose own label is the store's terms (of sale / service) is never touched by this.
TERMS_BOX_RE = r"terms\s*(and|&)\s*conditions|terms of (sale|service|use)|conditions of sale|privacy policy"
# the ONE box the app ticks: the purchase Terms & Conditions OF SALE (Apple's review page). Samsung's 'Terms of Service'
# box is pre-ticked by Samsung and is never touched (its adapter refuses to go on when it is not ticked).
SALE_TERMS_RE = r"(terms\s*(and|&)\s*conditions|t\s*&\s*c)\s+of\s+sale|terms of sale|conditions of sale"
UNWANTED_BOX_RE = (r"newsletter|marketing|promotional|subscri|(offers|updates|news)\b.{0,30}\b(e-?mail|sms|whatsapp)|"
                   r"(e-?mail|sms|whatsapp)\b.{0,30}\b(offers|updates|news)|protection plan|applecare|care\+|trade-?in")
_BOX_WORDS_JS = r"""const words = c => { const l = (c.id && document.querySelector('label[for="' + CSS.escape(c.id) + '"]'))
    || c.closest('label, mat-checkbox') || c.parentElement;
  return ((l && (l.innerText || l.textContent)) || '').replace(/\s+/g, ' ').trim(); };"""
_UNTICK_SAVE_CARD_JS = _BOX_WORDS_JS + r"""const rx = new RegExp(arguments[0], 'i'), terms = new RegExp(arguments[1], 'i');
const out = [];
for (const c of document.querySelectorAll('input[type=checkbox]')) {
  if (!c.checked || c.disabled) continue;
  const w = words(c);
  if (w.length < 200 && rx.test(w) && !terms.test(w)) { c.click(); out.push(w.slice(0, 60)); }
}
return out;"""
_TICK_TERMS_JS = _BOX_WORDS_JS + r"""const terms = new RegExp(arguments[0], 'i'), unwanted = new RegExp(arguments[1], 'i');
const out = [];
for (const c of document.querySelectorAll('input[type=checkbox]')) {
  if (c.checked || c.disabled) continue;
  const w = words(c);
  if (w.length < 200 && terms.test(w) && !unwanted.test(w)) { c.click(); if (c.checked) out.push(w.slice(0, 80)); }
}
return out;"""


def tick_purchase_terms(driver, engine=None, store: str = "") -> List[str]:
    """Tick the store's required purchase Terms & Conditions box (by its own words) when it is unticked. Nothing else is
    ever ticked; a box that also mentions marketing / subscriptions is left alone. Samsung's is pre-ticked: untouched."""
    try:
        done = driver.execute_script(_TICK_TERMS_JS, SALE_TERMS_RE, UNWANTED_BOX_RE) or []
    except Exception:  # noqa: BLE001
        return []
    if done and engine is not None:
        engine.log(f"Ticked {store or 'the store'}'s purchase terms box ('{done[0]}'), required to place the order.", "INFO")
    return list(done)


def untick_save_card_boxes(driver, engine=None, store: str = "") -> List[str]:
    """Untick a pre-ticked 'save / secure / remember this card' box (never ticks anything, never touches the terms box).
    The words are the ones the marketplaces' final-page check already knows to leave unticked (checkout_states)."""
    try:
        from checkout_states import KNOWN_LEAVE_UNTICKED
        rx = "|".join(k for k in KNOWN_LEAVE_UNTICKED if "card" in k or "tokeni" in k) or r"save (this |your )?card"
        done = driver.execute_script(_UNTICK_SAVE_CARD_JS, rx + "|" + UNWANTED_BOX_RE, TERMS_BOX_RE) or []
    except Exception:  # noqa: BLE001
        return []
    if done and engine is not None:
        engine.log(f"Unticked {store or 'the store'}'s box '{done[0]}' (save card / marketing / plan boxes are never "
                   "left ticked).", "INFO")
    return list(done)


# 27 Dec 2026 (Phase B, owner rule 'decline save-card / promos, tick only the purchase T&C'): a 'save this card' box or
# switch INSIDE a store's card form (OPPO's own boxes, Mi's Juspay frame, vivo's Paytm window) that is pre-ticked is
# unticked before the card's pay button, in the form's own document (page or frame; tidy() only reaches the main page).
# Juspay / Paytm draw these as an <input type=checkbox> or a role=checkbox / role=switch with aria-checked. NOT SEEN
# LIVE on OPPO or Mi (no save box was noticed on 24 Dec 2026); the words are the usual gateway wordings.
SAVE_CARD_FORM_RE = (r"save (this |your |my )?card|save card details|secure(ly)? save|remember (this |my )?card|"
                     r"tokeni[sz]e|save (it |this |details )?for (later|future|faster)|faster (checkout|payments?) next time")
_SAVE_CARD_FORM_JS = r"""const rx = new RegExp(arguments[0], 'i'), terms = new RegExp(arguments[1], 'i');
const sq = x => (x || '').replace(/\s+/g, ' ').trim();
const near = c => { const l = (c.id && document.querySelector('label[for="' + CSS.escape(c.id) + '"]')) || c.closest('label') || c.parentElement;
  return sq(l && (l.innerText || l.textContent)); };
const on = c => c.matches('input') ? c.checked : c.getAttribute('aria-checked') === 'true';
const out = [];
for (const c of document.querySelectorAll('input[type=checkbox], [role=checkbox], [role=switch]')) {
  if (!on(c) || c.disabled || c.getAttribute('aria-disabled') === 'true') continue;
  const own = sq(c.getAttribute('aria-label')), w = sq(own + ' ' + near(c));
  if (w.length < 200 && rx.test(w) && !terms.test(w)) out.push([c, (own || near(c)).slice(0, 80)]);
}
return out;"""


def untick_save_card_in_form(driver, engine=None, store: str = "") -> List[str]:
    """Unticks every pre-ticked save-card box / switch in the CURRENT document (the card form's page or frame): a real
    click on a visible one, a script click on a hidden one; never ticks anything, never touches a terms box. Returns
    the words of the boxes unticked; raises RuntimeError when one stays ticked (the card is then not paid)."""
    # 27 Dec 2026 (edge-case review R4 F11): fail CLOSED - when the form cannot be scanned (frame redrawn, stale), the
    # pay button is not pressed (a pre-ticked save-card box could be left on)
    try:
        found = driver.execute_script(_SAVE_CARD_FORM_JS, SAVE_CARD_FORM_RE, TERMS_BOX_RE) or []
    except Exception as exc:  # noqa: BLE001
        if type(exc).__name__ == "AutomationCancelled":
            raise
        raise RuntimeError(f"{store or 'The store'}'s card form could not be checked for a pre-ticked save-card box "
                           f"({type(exc).__name__}) and the app never saves a card on a store") from None
    done: List[str] = []
    for el, words in found:
        try:
            if el.is_displayed():
                el.click()
            else:
                driver.execute_script("arguments[0].click();", el)
        except Exception:  # noqa: BLE001
            try:
                driver.execute_script("arguments[0].click();", el)
            except Exception:  # noqa: BLE001
                pass
        done.append(words)
    if found:
        time.sleep(0.2)
        try:
            left = driver.execute_script(_SAVE_CARD_FORM_JS, SAVE_CARD_FORM_RE, TERMS_BOX_RE) or []
        except Exception as exc:  # noqa: BLE001
            if type(exc).__name__ == "AutomationCancelled":
                raise
            raise RuntimeError(f"{store or 'The store'}'s card form could not be read back after unticking "
                               f"'{done[0] if done else 'save card'}' ({type(exc).__name__}) and the app never saves a "
                               "card on a store") from None
        if left:
            raise RuntimeError(f"{store or 'The store'}'s card form keeps its '{left[0][1]}' box ticked and the app "
                               "never saves a card on a store")
        if engine is not None:
            engine.log(f"Unticked {store or 'the store'}'s pre-ticked '{done[0]}' in its card form (the app never saves "
                       "a card on a store).", "ACTION")
    return done


def tidy(driver, engine, store: str, after_pay: bool = False) -> List[str]:
    """19 Dec 2026 (owner): at each brand step boundary - close pop-ups with their DECLINE control / X only (heal's
    one registry: promo / chat bubbles, notifications, cookie notes, save-card prompts; never an offer, add-on, plan or
    subscription), untick a pre-ticked save-card box, decline a save-card prompt. After Pay only save-card / promo
    layers are touched (the bank's own page is left alone). Never raises except for a Stop."""
    done: List[str] = []
    try:
        import heal
        only = ("save card", "promo") if after_pay else ("save card", "promo", "notifications", "cookies", "app download")
        done += heal.dismiss_overlays(driver, engine, store, rounds=2, only=only)
        done += heal.close_chat_prompts(driver, engine, store)
    except Exception as exc:  # noqa: BLE001
        if type(exc).__name__ == "AutomationCancelled":
            raise
    done += untick_save_card_boxes(driver, engine, store)
    try:
        if decline_save_card_prompt(driver):
            done.append("save-card prompt declined")
    except Exception as exc:  # noqa: BLE001
        if type(exc).__name__ == "AutomationCancelled":
            raise
    return done


def _mask_cards(text: Any) -> str:
    """A card number (12-19 digits, spaces / dashes allowed) in any text becomes '••••1234' (last 4 only)."""
    return re.sub(r"\b\d(?:[ -]?\d){11,18}\b", lambda m: "••••" + re.sub(r"\D", "", m.group(0))[-4:], str(text or ""))


def _dedupe(words: List[str]) -> List[str]:
    out: List[str] = []
    for w in sorted({" ".join(str(x).split()) for x in words if str(x).strip()}, key=len, reverse=True):
        if not any(w in o for o in out):
            out.append(w)
    return out


def _expiry_mm_yy(expiry: str) -> str:
    digits = re.sub(r"\D", "", str(expiry or ""))
    if len(digits) == 3:
        digits = "0" + digits
    if len(digits) == 6:          # MMYYYY
        digits = digits[:2] + digits[4:]
    return f"{digits[:2]}/{digits[2:4]}" if len(digits) == 4 else str(expiry or "")


# ------------------------------------------------------------------------------------------------------------------
# per-store hooks: only what the adapters do not already do (they never press pay buttons nor pick banks)
# ------------------------------------------------------------------------------------------------------------------
class _Hooks:
    host = ""                     # upi_watch / settle_after_pay store host word
    pay_button_is_final = True    # False: the button opens the store's own review page first (Apple)

    def __init__(self, adapter):
        self.a = adapter
        self.d = adapter.d

    def pay_button(self):
        return None

    def bank_labels(self) -> List[str]:
        return []

    def choose_bank(self, label: str) -> bool:
        return False

    def total(self) -> str:
        try:
            return str((self.a.final_review().data or {}).get("total") or "")
        except Exception:  # noqa: BLE001
            return ""

    def page_errors(self) -> List[str]:
        """The store's own error words on the page now (empty = none). Checked before every gate."""
        return []

    @staticmethod
    def payment_failed(url: str, text: str) -> str:
        """The store's own 'your payment failed' words after Pay / the bank step ('' = none)."""
        return ""


# 24 Dec 2026 live (Samsung, card): after the card Pay (once at once, once after the bank page) Samsung came back to
# .../checkout/one?step=CHECKOUT_STEP_PAYMENT&paymenterror=601 saying "Your payment has failed! Please click here to see
# the possible reasons of payment failure. If any money is deducted, it will be refunded within 7-10 business days" - and
# the run said "Awaiting card OTP" (status awaiting_bank). Either sign is Samsung's answer: the payment failed.
SAMSUNG_PAYMENT_ERROR_RE = re.compile(r"[?&;]paymenterror=([A-Za-z0-9_-]{1,12})", re.I)
SAMSUNG_PAYMENT_FAILED_RE = re.compile(r"your payment has failed!?(?:[^\n]{0,300})(?:\n[^\n]{0,200}business days\.?)?", re.I)


def samsung_payment_failed(url: str, text: str) -> str:
    """Samsung's words for a failed payment (its paymenterror URL code and / or 'Your payment has failed!'), else ''."""
    code = SAMSUNG_PAYMENT_ERROR_RE.search(str(url or ""))
    m = SAMSUNG_PAYMENT_FAILED_RE.search(str(text or ""))
    if not (code or m):
        return ""
    words = " ".join(m.group(0).split())[:300] if m else "Samsung's payment page came back with a payment error"
    return words + (f" (Samsung payment error {code.group(1)})" if code else "")


class _SamsungHooks(_Hooks):
    """Samsung payment step (seen 19 Dec 2026, guest): one expansion panel open at a time; its body ends with
    'Place Order' (UPI) / 'Confirm order and pay' (Net Banking, cards). Net Banking: 6 featured bank logos (radio
    values are PayU bank codes, the logos carry no text) + 'Find your bank*' (mat-select, 60 names written without
    spaces, e.g. 'PunjabNationalBank')."""
    host = "samsung"
    payment_failed = staticmethod(samsung_payment_failed)
    # PayU's bank codes behind Samsung's featured logos (values seen 19 Dec: HDFB, ICIB, SBIB, AXIB, 162B, CABB)
    FEATURED = {"HDFB": "HDFC Bank", "ICIB": "ICICI Bank", "SBIB": "State Bank of India", "AXIB": "Axis Bank",
                "162B": "Kotak Mahindra Bank", "CABB": "Canara Bank"}
    _PANEL = r"""return [...document.querySelectorAll('mat-expansion-panel[data-index]')].find(p => {
        const h = p.querySelector('mat-expansion-panel-header'); return h && h.getAttribute('aria-expanded') === 'true'; }) || null;"""

    def panel(self):
        return self.d.execute_script(self._PANEL)

    # Samsung's error words: the open panel's field errors and a page banner ("Oops! Something went wrong", "Please use
    # the Debit Card Section ...", "Please enter a valid card number"), seen live 19 Dec 2026 16:2x
    _ERRORS_JS = r"""const t = e => (e ? (e.innerText || e.textContent || '') : '').replace(/\s+/g, ' ').trim();
      const vis = e => !!e && e.getClientRects().length > 0 && getComputedStyle(e).visibility !== 'hidden';
      const said = /oops|something went wrong|please (use|enter)|not valid|invalid|declined|not supported/i;
      const out = [], p = arguments[0];
      if (p) for (const e of p.querySelectorAll('mat-error, .mat-mdc-form-field-error, .error-message, .field-error, [role=alert]'))
        if (vis(e) && t(e)) out.push(t(e));
      for (const e of document.querySelectorAll('[role=alert], [class*=alert i], [class*=toast i], [class*=notification i], [class*=error i], [class*=banner i]')) {
        const w = t(e); if (vis(e) && w && w.length < 300 && said.test(w)) out.push(w); }
      const body = (document.body && document.body.innerText) || '';   // line breaks kept: one message per line
      for (const rx of [/Oops! Something went wrong[^.!\n]*[.!]?/i, /Please use the (Debit|Credit) Card Section[^.\n]*\.?/i,
                        /Please enter a valid [A-Za-z ]{3,40}/i])
        { const m = body.match(rx); if (m) out.push(m[0].replace(/\s+/g, ' ').trim()); }
      return out;"""

    def page_errors(self) -> List[str]:
        try:
            return _dedupe(self.d.execute_script(self._ERRORS_JS, self.panel()) or [])[:6]
        except Exception:  # noqa: BLE001
            return []

    def pay_button(self):
        return self.d.execute_script(r"""const p = arguments[0]; if (!p) return null;
            return [...p.querySelectorAll('.mat-expansion-panel-body button')].find(b =>
              /confirm order|place order|\bpay\b/i.test(b.innerText || b.textContent || '') && !b.disabled &&
              !b.classList.contains('disabled')) || null;""", self.panel())

    def _options(self):
        return self.d.execute_script(r"""const p = arguments[0]; if (!p) return [];
            return [...document.querySelectorAll('mat-option')].filter(o => o.getClientRects().length)
              .map(o => (o.innerText || o.textContent || '').trim());""", self.panel()) or []

    def choose_upi_qr(self, engine) -> None:
        """UPI: 'Scan QR and Pay' chosen BEFORE the approval gate, so the person approves an enabled 'Place Order' and the
        approval is ONE click (live 19 Dec 15:53: neither choice made, 'Place Order' grey at the gate). Never 'Pay with UPI
        ID'. place_order_upi_qr then finds it chosen and presses only 'Place Order'."""
        panel = self.panel()
        radio = self.d.execute_script(r"""const p = arguments[0]; if (!p) return null;
            const b = [...p.querySelectorAll('mat-radio-button')].find(b => /^\s*scan qr and pay\s*$/i.test(b.textContent || ''));
            return b ? b.querySelector('input[type=radio]') : null;""", panel)
        if radio is None:
            raise RuntimeError("Samsung's UPI panel shows no 'Scan QR and Pay' choice. Nothing was ordered.")
        if not self.d.execute_script("return arguments[0].checked", radio):
            self.d.execute_script("arguments[0].scrollIntoView({block:'center'}); arguments[0].click();", radio)
        end = time.time() + 10
        while time.time() < end:
            engine.raise_if_cancelled()
            ready = self.d.execute_script(r"""const p = arguments[0], r = arguments[1];
                const b = [...p.querySelectorAll('.mat-expansion-panel-body button')].find(x => /^\s*place order\s*$/i.test(x.innerText || x.textContent || ''));
                return !!(r.checked && b && !b.disabled && !b.classList.contains('disabled'));""", panel, radio)
            if ready:
                return
            time.sleep(0.3)
        raise RuntimeError("Samsung kept 'Place Order' disabled after 'Scan QR and Pay' was chosen. Nothing was ordered.")

    def bank_labels(self) -> List[str]:
        codes = self.d.execute_script(r"""const p = arguments[0]; if (!p) return [];
            return [...p.querySelectorAll('mat-radio-button input[type=radio]')].map(i => i.value);""", self.panel()) or []
        return [self.FEATURED[c] for c in codes if c in self.FEATURED]

    def choose_bank(self, label: str) -> bool:
        code = next((c for c, n in self.FEATURED.items() if n == label), None)
        panel = self.panel()
        if code:
            radio = self.d.execute_script("return arguments[0].querySelector('input[type=radio][value=\"' + arguments[1] + '\"]')",
                                          panel, code)
            if radio is not None:
                self.d.execute_script("arguments[0].scrollIntoView({block:'center'}); arguments[0].click();", radio)
                end = time.time() + 5
                while time.time() < end:
                    if self.d.execute_script("return arguments[0].checked", radio):
                        return True
                    time.sleep(0.25)
                return False
        return self.choose_from_list(label)

    def list_labels(self) -> List[str]:
        """Opens 'Find your bank*' and returns its names (the list is drawn when opened)."""
        sel = self.d.execute_script("return arguments[0] ? arguments[0].querySelector('mat-select[formcontrolname=bank]') : null",
                                    self.panel())
        if sel is None:
            return []
        if not self._options():
            self.d.execute_script("arguments[0].scrollIntoView({block:'center'}); arguments[0].click();", sel)
            end = time.time() + 5
            while time.time() < end and not self._options():
                time.sleep(0.25)
        return self._options()

    def choose_from_list(self, label: str) -> bool:
        if label not in self.list_labels():
            return False
        opt = self.d.execute_script(r"""return [...document.querySelectorAll('mat-option')].find(o => o.getClientRects().length &&
            (o.innerText || o.textContent || '').trim() === arguments[0]) || null;""", label)
        if opt is None:
            return False
        self.d.execute_script("arguments[0].scrollIntoView({block:'center'}); arguments[0].click();", opt)
        end = time.time() + 5
        while time.time() < end:
            shown = self.d.execute_script(r"""const s = arguments[0] && arguments[0].querySelector('mat-select[formcontrolname=bank]');
                return s ? (s.innerText || s.textContent || '').trim() : '';""", self.panel())
            if shown == label:
                return True
            time.sleep(0.25)
        return False


class _AppleHooks(_Hooks):
    """Apple payment step (seen 19 Dec 2026, guest): the option's section is followed by 'Review Your Order'
    (data-autom continue-button-review), which opens Apple's own review page; the order is placed from THAT page.
    NOT SEEN LIVE: Apple's review page and its final button - it is recognised only by final wording (review_guard)."""
    host = "apple"
    pay_button_is_final = False

    def pay_button(self):
        return self.d.execute_script("const b = document.querySelector('[data-autom=continue-button-review]');"
                                     "return b && !b.disabled ? b : null;")

    def page_errors(self) -> List[str]:
        """Apple's own words under the card / payment fields (adapter._form_errors), when it shows any."""
        try:
            err = self.a._form_errors() if hasattr(self.a, "_form_errors") else ""
        except Exception:  # noqa: BLE001
            err = ""
        if isinstance(err, str):
            return [err.strip()] if err.strip() else []
        return [str(e).strip() for e in (err or []) if str(e).strip()]

    def final_button(self):
        """The review page's final button (data-autom continue-button-placeOrder, seen 19 Dec 2026)."""
        return self.d.execute_script("const b = document.querySelector('[data-autom=continue-button-placeOrder]');"
                                     "return b && b.getClientRects().length && !b.disabled ? b : null;")

    def total(self) -> str:
        """Read only (Apple's final_review would press 'Review Your Order')."""
        try:
            if self.a._review_page():
                return str(self.a.read_review().get("total") or "")
            return str(self.a._payment_state(wait=False).get("total") or "")
        except Exception:  # noqa: BLE001
            return ""

    def to_review_page(self, engine) -> None:
        """Apple's review page ('Ready to place your order?'). UPI / Net Banking: the adapter's final_review presses
        'Review Your Order' (owner approved: not the order button) and confirms a matching GSTIN dialog. Card: the
        adapter stops on the payment step (card details), so 'Review Your Order' is pressed here, same rules."""
        if self.a._review_page():
            self._checked_review(engine, check_payment=True)
            return
        f = self.a.final_review()
        if f.state == "FINAL_STEP" and (f.data or {}).get("page") == "review":
            return   # final_review already ran Apple's review-page checks (_review_result)
        if f.state != "FINAL_STEP":
            words = f" Apple says: '{f.store_words}'." if f.store_words else ""
            raise RuntimeError(f"Apple did not open its review page: {f.detail}.{words} Nothing was ordered.")
        btn = self.pay_button()
        if btn is None:
            raise RuntimeError("Apple's 'Review Your Order' button is disabled / missing. Nothing was ordered.")
        self.a._press(btn)
        end = time.time() + float(getattr(self.a, "step_wait_s", 30))
        while time.time() < end and not self.a._review_page():
            engine.raise_if_cancelled()
            dlg = self.a._gst_dialog() if hasattr(self.a, "_gst_dialog") else {}
            if dlg:
                bad = self.a._handle_gst_dialog("final_review", dlg)
                if bad is not None:
                    raise RuntimeError(f"Apple: {bad.detail} Apple says: '{bad.store_words[:200]}'. Nothing was ordered.")
            err = self.a._form_errors() if hasattr(self.a, "_form_errors") else ""
            if err:
                raise RuntimeError(f"Apple did not accept the details: '{err}'. Nothing was ordered.")
            time.sleep(0.4)
        if not self.a._review_page():
            raise RuntimeError("Apple did not open its review page after 'Review Your Order'. Nothing was ordered.")
        # 27 Dec 2026 (edge-case review R3 P0-5, fix FA-7): the card path reached the review page here without Apple's
        # review checks (item, quantity, total vs bag, GSTIN / business name, delivery PIN): run them as the UPI / Net
        # Banking path does, before anything is ticked or the gated final button is pressed
        self._checked_review(engine, check_payment=False)

    def _checked_review(self, engine, check_payment: bool) -> None:
        """Apple's review-page checks (adapter._review_result: compares, then ticks only the T&C of Sale); raises unless
        the page matches the request (FINAL_STEP)."""
        r = self.a._review_result("final_review", check_payment=check_payment)
        if r.state != "FINAL_STEP":
            words = f" Apple says: '{r.store_words}'." if r.store_words else ""
            raise RuntimeError(f"Apple's review page does not match this order: {r.detail}.{words} Nothing was ordered.")

    def bank_labels(self) -> List[str]:
        return self.d.execute_script(r"""const vis = e => !!(e && (e.offsetParent || (e.labels && [...e.labels].some(l => l.offsetParent))));
            const f = [...document.querySelectorAll('input[name=netBankingSelector]')].filter(vis).map(e => e.getAttribute('data-autom') || '');
            const s = [...document.querySelectorAll('select[data-autom=additional-bank-options]')].find(vis);
            return f.concat(s ? [...s.options].map(o => (o.text || '').trim()).filter(t => t && !/^Additional Banks$/i.test(t)) : []);""") or []

    def choose_bank(self, label: str) -> bool:
        radio = self.d.execute_script("return [...document.querySelectorAll('input[name=netBankingSelector]')]"
                                      ".find(e => e.getAttribute('data-autom') === arguments[0]) || null", label)
        if radio is not None:
            self.a._press_input(radio)
            return bool(self.d.execute_script("return arguments[0].checked", radio))
        sel = self.d.execute_script("return document.querySelector('select[data-autom=additional-bank-options]')")
        if sel is None:
            return False
        from selenium.webdriver.support.ui import Select
        Select(sel).select_by_visible_text(label)
        return (Select(sel).first_selected_option.text or "").strip() == label


class _VivoHooks(_Hooks):
    """vivo (seen 23 Dec 2026, signed-in profiles 1-3): /in/order/confirm is the last page. Its 'Payment method' is only
    'Online payments' and its 'Place order' (div.btn-buy role=button, aria-label 'Place order, Total: ₹...') CREATES the
    order; UPI / card / Net Banking are then picked on vivo's payment page (pay.vivo.com/global/cashier, seen live 24 Dec
    2026): after the approved press UPI and Net Banking are done there by brand_pay_pages.VivoCashier (Paytm QR / the
    run's bank + 'Pay Securely'); cards stay with the person in the live view (the app never types a card there)."""
    host = "vivo"
    method_after_order = True     # the payment method is picked on the store's page AFTER the order is placed

    def pay_button(self):
        return self.d.execute_script(r"""const b = document.querySelector('.btn-buy[role=button]');
            return b && b.getClientRects().length && b.getAttribute('aria-disabled') !== 'true' &&
              /^\s*place order\s*$/i.test(b.innerText || b.textContent || '') ? b : null;""")

    def total(self) -> str:
        """Read only (the confirm page's 'Payable Amount')."""
        try:
            info = self.a.read_confirm()
            return str(info.get("payable") or info.get("footer_total") or "")
        except Exception:  # noqa: BLE001
            return ""

    def page_errors(self) -> List[str]:
        """A vivo dialog / toast over the confirm page (e.g. a limit or stock message): its own words."""
        try:
            words = self.a._visible_dialog_text() if hasattr(self.a, "_visible_dialog_text") else ""
            toast = self.d.execute_script(r"""return [...document.querySelectorAll('.el-message, .el-notification, [role=alert]')]
                .filter(e => e.getClientRects().length && !e.closest('.gst-code-box'))
                .map(e => (e.innerText || '').replace(/\s+/g, ' ').trim()).filter(Boolean);""") or []
        except Exception:  # noqa: BLE001
            return []
        return _dedupe(([words] if words else []) + list(toast))[:6]


class _XiaomiHooks(_Hooks):
    """Mi (seen 23 Dec 2026, signed-in profiles 1-3): /in/checkout is the last page. The method is a radio there
    ('Online payment' / 'Cash On Delivery', adapter.select_payment) and the ONE final button is 'Pay now'
    (adapter.final_button; the adapter never presses it). Online: card / UPI / bank are picked on Mi's own payment page
    after 'Pay now': www.mi.com/in/buy/payment with Juspay's window (seen live 24 Dec 2026 09:35), where UPI (Juspay's
    QR) and Net Banking are done by brand_pay_pages.MiJuspayPage; cards are handed to the person as for vivo. A page that
    is not Mi's Juspay page stops the run with its address and title. COD: _pay_cod_on_page."""
    host = "mi.com"
    method_after_order = True
    cod_on_page = True

    def pay_button(self):
        return self.a.final_button()

    def total(self) -> str:
        try:
            return str(self.a.read_summary().get("total") or "")
        except Exception:  # noqa: BLE001
            return ""

    def page_errors(self) -> List[str]:
        waf = self.blocked()
        if waf:
            return [waf]
        try:
            return _dedupe(list(self.a.checkout_errors()))[:6]
        except Exception:  # noqa: BLE001
            return []

    def blocked(self) -> str:
        """24 Dec 2026 live: Mi's firewall page (MiWAF) instead of the store, on any Mi page (also after 'Pay now'):
        the error words for it ('' = not blocked). Never worked around, never retried (bulk_runner BRAND_FINAL)."""
        try:
            waf = self.a.miwaf() if hasattr(self.a, "miwaf") else None
        except Exception:  # noqa: BLE001
            waf = None
        if not waf:
            return ""
        return f"{waf['detail']}. Mi says: '{waf['words']}'"


class _OppoHooks(_Hooks):
    """OPPO (checkout seen signed in 23 Dec 2026, payment page 24 Dec 2026): /in/store/checkout/onepage lists no payment
    method; its footer 'Place order' creates the order and opens payment.oppo.com, where the method is chosen
    (brand_pay_pages.OppoPaymentPage). The adapter has no select_payment for it (UNSUPPORTED: nothing to choose here)."""
    host = "oppo"
    method_after_order = True
    select_on_checkout = False    # adapter.select_payment is not used: the method is chosen on the payment page

    def pay_button(self):
        return self.d.execute_script(r"""const vis = e => !!e && e.getClientRects().length > 0;
            const foot = document.querySelector('.footer-bar'); if (!foot) return null;
            return [...foot.querySelectorAll('button.footer-button, .footer-price button')].find(b => vis(b) && !b.disabled
              && b.getAttribute('aria-disabled') !== 'true' && /^\s*place order\s*$/i.test(b.innerText || b.textContent || '')) || null;""")

    def total(self) -> str:
        try:
            return str(self.a.checkout().get("total") or "")
        except Exception:  # noqa: BLE001
            return ""

    def page_errors(self) -> List[str]:
        try:
            c = self.a.checkout()
        except Exception:  # noqa: BLE001
            return []
        return _dedupe([x for x in [c.get("toast") or ""] + list(c.get("errors") or []) if x])[:6]

    # the checkout keeps a hidden 'Agree & Proceed' dialog ('By placing this order, I agree to the Privacy Policy and
    # Terms of Sale.' + 'Agree & Continue'). NOT SEEN after a live 'Place order' (24 Dec 2026 went straight to payment):
    # if it shows, it is the purchase-terms acceptance (owner rule: the purchase T&C is the one box the app accepts).
    _TERMS_DIALOG_JS = r"""const vis = e => !!e && e.getClientRects().length > 0 && getComputedStyle(e).display !== 'none';
        const d = [...document.querySelectorAll('.oe-dialog')].find(x => vis(x) && /agree\s*&\s*proceed/i.test(x.innerText || '')
          && /terms of sale/i.test(x.innerText || ''));
        if (!d) return null;
        return [...d.querySelectorAll('button')].find(b => vis(b) && /^\s*agree\s*&\s*continue\s*$/i.test(b.innerText || '')) || null;"""

    def after_final(self, engine) -> None:
        try:
            btn = self.d.execute_script(self._TERMS_DIALOG_JS)
        except Exception:  # noqa: BLE001
            btn = None
        if btn is not None:
            self.d.execute_script("arguments[0].click();", btn)
            engine.log("OPPO asked to agree to its Privacy Policy and Terms of Sale for this order: pressed 'Agree & "
                       "Continue' (purchase terms only).", "ACTION")


HOOKS = {"samsung": _SamsungHooks, "apple": _AppleHooks, "vivo": _VivoHooks, "xiaomi": _XiaomiHooks, "oppo": _OppoHooks}


# a store refusing the ACCOUNT at its final button (24 Dec 2026 live, vivo): move to another profile
ACCOUNT_ORDER_LIMIT_RX = re.compile(r"maximum order limit|order limit reached|use another account", re.I)


class BrandPaymentSystem(BasePaymentSystem):
    """One processor for every brand store; `store_key` picks the adapter and hooks."""
    store_key = ""

    def __init__(self, store_key: str = "", brand_name: str = ""):
        self.store_key = store_key or self.store_key
        super().__init__(brand_name or self.store_key.title())

    # --- helpers --------------------------------------------------------------------------------------------------
    def _adapter(self, driver, engine):
        adapter = getattr(engine, "brand_adapter", None)
        if adapter is not None and getattr(adapter, "key", "") == self.store_key and getattr(adapter, "d", None) is driver:
            return adapter
        from brand_checkout.base import adapter_for
        cls = adapter_for(self.store_key)
        if cls is None:
            raise RuntimeError(f"The {self.brand_name} checkout adapter is not available. Nothing was ordered.")
        return cls(driver, engine.log, {})

    @staticmethod
    def _ctx(engine) -> Dict[str, Any]:
        ctx = getattr(engine, "run_context", None)
        return ctx if isinstance(ctx, dict) else {}

    def _gate(self, driver, engine, label: str) -> None:
        """The approval pause before a press that pays / places the order (review_guard). A Test-only run never goes
        past it: review_guard stops it there; if approval is switched off it is stopped here all the same."""
        import review_guard
        review_guard.confirm_final(driver, label)
        if self._ctx(engine).get("rehearsal"):
            from unified_automation import AutomationCancelled
            raise AutomationCancelled("Rehearsal finished at the final step. Nothing was submitted.")

    def _refused(self, r, what: str) -> RuntimeError:
        words = f" {self.brand_name} says: '{r.store_words}'." if getattr(r, "store_words", "") else ""
        return RuntimeError(f"{self.brand_name} {what}: {r.detail}.{words} Nothing was ordered.".replace("..", "."))

    def _note_total(self, engine, adapter) -> str:
        total = HOOKS.get(self.store_key, _Hooks)(adapter).total()
        if total:
            self._ctx(engine)["checkout_total_text"] = total.replace(" ", "")
        return total

    def _press(self, driver, el) -> None:
        driver.execute_script("arguments[0].scrollIntoView({block:'center'}); arguments[0].click();", el)

    def _press_final(self, driver, engine, el, label: str = "") -> None:
        """THE one place a brand store's order / pay button is pressed (Samsung 'Confirm order and pay', Apple review page
        'Continue to UPI Payment' / 'Continue to Net Banking Payment'). The adapters refuse these buttons themselves
        (Apple _guard, Samsung NEVER_PRESS_RX); here it goes only after _gate: the person's approval (or the order's
        auto-approve rule) has set engine.final_approved, or approval is switched off; never in a Test-only run."""
        import review_guard
        if self._ctx(engine).get("rehearsal"):
            from unified_automation import AutomationCancelled
            raise AutomationCancelled("Rehearsal finished at the final step. Nothing was submitted.")
        if review_guard.require_approval() and not getattr(engine, "final_approved", False):
            raise RuntimeError(f"{self.brand_name}: the final button was not approved; nothing was pressed or ordered.")
        try:
            self._press(driver, el)
        finally:
            self._note_pressed(engine, label)

    @staticmethod
    def _note_pressed(engine, label: str = "") -> None:
        """27 Dec 2026 (edge-case review R3 P0-4 / R4 F6): from here on the store's order may exist (no 'Nothing was
        ordered', no bulk retry): base_payment.note_final_press, else the same run_context key."""
        try:
            from .base_payment import note_final_press
            note_final_press(engine, label)
        except Exception:  # noqa: BLE001
            ctx = getattr(engine, "run_context", None)
            if isinstance(ctx, dict):
                ctx["final_pressed"] = str(label or "final button")[:80]

    @staticmethod
    def _was_pressed(engine) -> bool:
        ctx = getattr(engine, "run_context", None)
        return isinstance(ctx, dict) and bool(ctx.get("final_pressed"))

    PAYMENT_PAGE_WAIT = 120  # seconds for the store's payment page after its final button (35 s was too short live)

    def _wait(self, fn, seconds: float, engine=None, every: float = 0.4):
        end = time.time() + seconds
        while True:
            if engine is not None and hasattr(engine, "raise_if_cancelled"):
                engine.raise_if_cancelled()
            try:
                v = fn()
            except Exception as exc:  # noqa: BLE001
                if type(exc).__name__ == "AutomationCancelled":
                    raise
                v = None
            if v:
                return v
            if time.time() >= end:
                return None
            time.sleep(every)

    def _final_button(self, driver):
        """A visible, enabled button whose words are a final order / pay action (review_guard.FINAL_RE)."""
        import review_guard
        els = driver.execute_script(r"""return [...document.querySelectorAll("button, input[type=submit], a[role=button]")]
            .filter(b => b.getClientRects().length && !b.disabled);""") or []
        for el in els:
            try:
                text = " ".join(((el.text or el.get_attribute("value") or el.get_attribute("aria-label") or "")).split())
            except Exception:  # noqa: BLE001
                continue
            if text and len(text) <= review_guard.MAX_LABEL_CHARS and review_guard.FINAL_RE.search(text):
                return el
        return None

    def _no_store_errors(self, hooks: _Hooks, when: str) -> None:
        """Never report the last step (Test only 'Rehearsed' / awaiting approval) while the store shows an error."""
        errs = hooks.page_errors()
        if errs:
            raise RuntimeError(f"{self.brand_name} shows an error {when}: '" + _mask_cards(" | ".join(errs))
                               + "'. Nothing was pressed or ordered.")

    def _submit(self, driver, engine, hooks: _Hooks, label: str) -> str:
        """Presses the payment page's button: through the approval gate when it pays (Samsung); Apple's 'Review Your
        Order' first opens Apple's review page, whose final button is then pressed through the gate. Returns the label
        of the pressed final control."""
        tidy(driver, engine, self.brand_name)              # before the guarded final press
        self._no_store_errors(hooks, "before the final step")
        if hooks.pay_button_is_final:
            tick_purchase_terms(driver, engine, self.brand_name)
            btn = self._wait(hooks.pay_button, 12, engine)
            if btn is None:
                raise RuntimeError(f"{self.brand_name} kept its payment button disabled / missing after the details were "
                                   "entered. Nothing was paid.")
            text = " ".join((btn.text or "").split()) or "Pay"
            self._gate(driver, engine, f"{text} · {label}")
            self._press_final(driver, engine, btn, text)
            tidy(driver, engine, self.brand_name, after_pay=True)
            return text
        # Apple: 'Review Your Order' is not a payment (owner approved, 19 Dec 2026); the review page's own final button
        # ('Continue to UPI Payment' / 'Continue to Net Banking Payment' / ...) is pressed only through the gate.
        hooks.to_review_page(engine)
        tidy(driver, engine, self.brand_name)
        tick_purchase_terms(driver, engine, self.brand_name)
        self._no_store_errors(hooks, "on its review page")
        final = self._wait(lambda: hooks.final_button() or self._final_button(driver), 15, engine)
        total = hooks.total()
        if total:
            self._ctx(engine)["checkout_total_text"] = total.replace(" ", "")
            label = re.sub(r" · ₹[\d,.]+$", "", label) + f" · {total}"
        if final is None:
            words = re.sub(r"\s+", " ", driver.execute_script("return document.body ? document.body.innerText : ''") or "")[:200]
            raise RuntimeError(f"{self.brand_name}'s review page shows no final button (the page says: '{words}'). "
                               "Nothing was ordered.")
        text = " ".join((final.text or final.get_attribute("value") or "").split()) or "Place order"
        self._gate(driver, engine, f"{text} · {label}")
        self._press_final(driver, engine, final, text)
        tidy(driver, engine, self.brand_name, after_pay=True)
        return text

    def bank_step_bounced(self, url: str, text: str) -> str:
        """upi_watch: the store's own 'payment failed' words once the window is back on the store after the bank step
        (24 Dec 2026: Samsung paymenterror=601 / 'Your payment has failed!'); '' = none."""
        return HOOKS.get(self.store_key, _Hooks).payment_failed(url, text)

    def _settled(self, driver, engine, hooks: _Hooks, what: str) -> str:
        where = settle_after_pay(driver, engine, hooks.host, seconds=35, store_failed=hooks.payment_failed)
        if where == "bounced":
            said = str(getattr(engine, "_store_refusal", "") or "")
            raise RuntimeError(f"{self.brand_name} did not take the payment ({what})"
                               + (f": it says '{said}'" if said else ": its payment page came back with a failed / pending note")
                               + ". Nothing was paid; check the store's orders before trying again.")
        return where

    # --- the payment step -----------------------------------------------------------------------------------------
    def process_payment(self, driver, engine, product_name: str, payment_method: str = "cards", upi_id: str = "",
                        card_index: int = 0, custom_card: Optional[Dict[str, Any]] = None,
                        customer_info: Optional[Dict[str, Any]] = None) -> bool:
        with engine.lock:
            engine.state["current_step"] = 5
            engine.state["progress"] = 90
        method = str(payment_method or "").strip().lower()
        key = self.store_key
        engine.log(f"{self.brand_name} payment step: {method.upper()}.", "ACTION")
        if key in NOT_ORDERING_YET:
            raise RuntimeError(NOT_ORDERING_YET[key] + " Nothing was ordered.")
        adapter = self._adapter(driver, engine)
        hooks = HOOKS.get(key, _Hooks)(adapter)
        tidy(driver, engine, self.brand_name)                  # before select_payment
        if method in COD_WORDS and getattr(hooks, "cod_on_page", False) and "cod" in READY_METHODS.get(key, ()):
            return self._pay_cod_on_page(driver, engine, adapter, hooks, product_name)   # Mi (23 Dec 2026)
        if method in COD_WORDS:
            r = adapter.select_payment("cod")
            words = r.store_words or r.detail
            raise RuntimeError(f"Cash on Delivery is not available: {self.brand_name} says: '{words}'. Nothing was ordered."
                               if not r.ok else
                               f"{self.brand_name} offers Cash on Delivery here, but ordering with it is not built yet. "
                               "Nothing was ordered.")
        if getattr(hooks, "method_after_order", False) and method in READY_METHODS.get(key, ()):
            # 23 Dec 2026 (vivo): the method is picked on the store's own page after its 'Place order'
            return self._pay_method_after_order(driver, engine, adapter, hooks, product_name, method, card_index,
                                                custom_card, upi_id=upi_id)
        if method == "upi":
            return self._pay_upi(driver, engine, adapter, product_name)
        if method not in READY_METHODS.get(key, ()):
            raise RuntimeError(f"Paying {self.brand_name} by {method!r} is not built yet. Nothing was ordered.")
        if method in CARD_WORDS:
            return self._pay_card(driver, engine, adapter, hooks, product_name, card_index, custom_card)
        if method in NETBANKING_WORDS:
            return self._pay_netbanking(driver, engine, adapter, hooks, product_name)
        raise RuntimeError(f"Paying {self.brand_name} by {method!r} is not built yet. Nothing was ordered.")

    METHOD_WORDS = {"upi": "UPI", "netbanking": "Net Banking", "cards": "card", "card": "card", "credit_debit": "card"}

    def _upi_id(self, engine, upi_id: str = "") -> str:
        """The run's UPI ID (the order window's box; not a secret). '' = none given (QR stores do not need one)."""
        return str(upi_id or self._ctx(engine).get("upi_id") or "").strip()

    def _record_order_id(self, engine, order_id: str) -> None:
        """The store's order number into this run's Orders row (and the UPI / bank watch)."""
        if not order_id:
            return
        try:
            import upi_watch
            if isinstance(engine.state.get("upi"), dict):
                upi_watch._set(engine, order_id=order_id)
        except Exception:  # noqa: BLE001
            pass
        try:
            from order_log import update_order
            ctx = self._ctx(engine)
            if ctx.get("recorded_at"):
                update_order(ctx["recorded_at"], engine.brand, {"order_id": order_id})
        except Exception as exc:  # noqa: BLE001
            engine.log(f"Could not write the order number {order_id} to the Orders row: {exc}", "WARNING")

    def _mark_unpaid(self, engine, order_id: str = "") -> None:
        """27 Dec 2026 (Phase B, agreed with the order-window helper): the store's order exists (its final button created
        it) but was not paid - card declined / wrong CVV / gateway refusal / a stop on its payment page. Set BEFORE the
        failure is raised so the Orders row can say 'Unpaid on store': run_context['unpaid_store_order'] =
        {'order_id': <the store's order number, '' when not read>, 'store': 'vivo' | 'oppo' | 'xiaomi'}. A later call with
        an order number fills in a missing one; a known number is never replaced by ''."""
        ctx = getattr(engine, "run_context", None)
        if not isinstance(ctx, dict):
            return
        old = ctx.get("unpaid_store_order") if isinstance(ctx.get("unpaid_store_order"), dict) else {}
        ctx["unpaid_store_order"] = {"order_id": str(order_id or old.get("order_id") or ""), "store": self.store_key}

    def _pay_method_after_order(self, driver, engine, adapter, hooks: _Hooks, product_name: str, method: str,
                                card_index: int = 0, custom_card: Optional[Dict[str, Any]] = None,
                                upi_id: str = "") -> bool:
        """vivo / OPPO / Mi: the store's final button ('Place order' / 'Pay now') creates the order and opens the store's
        own payment page, where the method is chosen. Order: the method's checks BEFORE the gate (a UPI-ID-only store
        refuses UPI without a UPI ID, Net Banking needs a bank: nothing is ordered then), the payable total, the gated
        final press (Test only stops at the gate), then on the payment page (brand_pay_pages, 24 Dec 2026):
        - UPI: vivo -> UPI + Pay Now -> Paytm's QR -> awaiting_upi_qr (upi_watch shows the QR); OPPO -> the run's UPI ID
          typed + Pay now -> awaiting_upi_qr (the request goes to that UPI app; no QR);
        - Net Banking: the run's bank from the featured tiles or the full list (never another bank) + the gateway's pay
          button (real click) -> awaiting_bank (the person logs in at the bank);
        - cards: unchanged hand-off (the person enters the card on the store's page; the app types nothing);
        - a payment page the app does not know (Mi: not seen yet) -> a clear failure with its address and title.
        After the final press every failure says the order exists unpaid (My Orders) and that nothing was paid, and sets
        run_context['unpaid_store_order'] (_mark_unpaid) for the Orders row."""
        from .brand_pay_pages import UPI_ID_RE, upi_id_required_message, upi_mode
        what = self.METHOD_WORDS.get(method, method)
        brand, key = self.brand_name, self.store_key
        on_checkout = ""
        if getattr(hooks, "select_on_checkout", True):
            r = adapter.select_payment(method)
            if not r.ok:
                raise self._refused(r, f"did not take {what}")
            on_checkout = str((r.data or {}).get("method") or "Online payments")
        upi = self._upi_id(engine, upi_id) if method == "upi" else ""
        bank = str(self._ctx(engine).get("bank_name") or "").strip() if method in NETBANKING_WORDS else ""
        extra = ""
        if method in CARD_WORDS:
            card = get_configured_card(engine, card_index, custom_card)
            last4 = card_last4(card)
            if card.get("test"):
                raise RuntimeError(f"Card ending {last4} is a dummy test card; it only works on the local test page. "
                                   "Nothing was ordered.")
            if self._ctx(engine).get("card_form_check"):
                # the card form only exists after the final button has created the order: no 'check' run is possible
                raise RuntimeError(f"A card check cannot run on {brand}: its card form appears only after its final "
                                   "button has created the order. Nothing was ordered.")
            extra = f" ending {last4}" if last4 else ""
        elif method in NETBANKING_WORDS:
            if not bank:
                raise RuntimeError("Choose the bank for Net Banking. Nothing was ordered.")
            extra = f" ({bank})"
        elif method == "upi" and upi_mode(key) == "upi_id_required":
            if not upi:
                raise RuntimeError(upi_id_required_message(brand) + " Nothing was ordered.")
            if not UPI_ID_RE.fullmatch(upi):
                raise RuntimeError(f"'{upi}' is not a UPI ID (name@bank). Nothing was ordered.")
            extra = f" (UPI ID {upi})"
        total = self._note_total(engine, adapter)
        engine.log(f"{brand}: {(repr(on_checkout) + ' on the checkout page; ') if on_checkout else ''}{what}{extra} is "
                   f"chosen on {brand}'s payment page after its final button. Waiting for approval.", "ACTION")
        before = str(getattr(driver, "current_url", "") or "")
        # 27 Dec 2026 (edge-case review R4 F6): the press, OPPO's after_final click and everything after them sit inside
        # the try, so ANY failure after the order-creating press (a click error, a lost window) sets the unpaid signal
        # (no bulk retry); a failure before the press (gate, Test only, a store error) never does
        try:
            pressed = self._submit(driver, engine, hooks, f"then {what}{extra} on {brand}'s payment page"
                                   + (f" · {total}" if total else ""))
            if hasattr(hooks, "after_final"):
                hooks.after_final(engine)
            return self._after_final_press(driver, engine, hooks, product_name, method, what, extra, before, pressed,
                                           total, upi, bank, card if method in CARD_WORDS else {},
                                           last4 if method in CARD_WORDS else "")
        except Exception as exc:  # noqa: BLE001
            # every failure after the final press (except a store refusal that showed no payment page: no order then)
            if self._was_pressed(engine) and not getattr(exc, "no_store_order", False):
                self._mark_unpaid(engine)
            raise

    def _after_final_press(self, driver, engine, hooks: _Hooks, product_name: str, method: str, what: str, extra: str,
                           before: str, pressed: str, total: str, upi: str, bank: str, card: Dict[str, Any],
                           last4: str) -> bool:
        """_pay_method_after_order after the store's final button was pressed (its order exists from here on)."""
        from .brand_pay_pages import PaymentPageError, page_identity, recognise
        brand, key = self.brand_name, self.store_key
        # 24 Dec 2026 12:32 live (Mi, machine under load): the payment page opened (Juspay, reference ...061301) but
        # one current_url call to a slow Chrome blocked ~45 s ('Timed out receiving message from renderer'), so the
        # old 35-s window ran out first and the run failed with 'payment page did not open'. Allow a slow Chrome.
        moved = self._wait(lambda: (lambda u: u if u and u != before and "/order/confirm" not in u else None)(
            str(getattr(driver, "current_url", "") or "")), self.PAYMENT_PAGE_WAIT, engine)
        if not moved:
            errs = hooks.page_errors()
            said = f" It says: '{_mask_cards(' | '.join(errs))}'." if errs else ""
            limit = next((e for e in errs if ACCOUNT_ORDER_LIMIT_RX.search(e)), "")
            if limit:
                # 24 Dec 2026 16:38 live (vivo profile 1): 'Maximum order limit reached on this account. Please use
                # another account.' after 'Place order': the store refused this ACCOUNT and stayed on its confirm page
                # (no payment page, no order number). Worded as a store refusal so a bulk run moves to the next profile.
                err = RuntimeError(f"{brand} refused at 'place_order': this account reached {brand}'s order limit. "
                                   f"{brand} says: '{_mask_cards(limit)}'. {brand} stayed on its order page and showed "
                                   "no payment page or order number. Nothing was paid; use another profile.")
                err.no_store_order = True      # no order was created: not an unpaid store order
                err.nothing_ordered = True     # unified_automation keeps these words (the press was refused, no order)
                raise err
            raise RuntimeError(f"'{pressed}' was pressed on {brand} but its payment page did not open.{said} "
                               f"Check {brand}'s My Orders (To Pay) before trying again: an unpaid order may "
                               "exist. Nothing was paid.")
        blocked = hooks.blocked() if hasattr(hooks, "blocked") else ""
        if blocked:
            # 24 Dec 2026 live (Mi): 'Pay now' was answered with the MiWAF page: no payment page, never worked around
            raise RuntimeError(f"'{pressed}' was pressed on {brand} but {blocked}. Check {brand}'s "
                               "My Orders before trying again: an unpaid order may exist. Nothing was paid.")
        m = re.search(r"[?&](?:orderNo|orderId|order_no|order_id|orderSn)=([A-Za-z0-9-]{6,40})", moved)
        order_id = m.group(1) if m else ""
        engine.log(f"{brand}: payment page opened ({moved[:120]}).", "ACTION")
        page = recognise(key, driver, engine, brand) if (method not in CARD_WORDS or key in CARD_PAGE_STORES) else None
        if method in CARD_WORDS and page is not None and page.card_supported:
            return self._pay_card_on_page(driver, engine, hooks, page, card, last4, product_name, order_id, total)
        if method in CARD_WORDS:
            # a payment page whose card form the app does not know yet (vivo): the person enters the card there
            reason = (f"'{pressed}' was pressed on {brand} with the person's approval"
                      f"{' (order ' + order_id + ')' if order_id else ''}. Pick {what}{extra} on {brand}'s payment "
                      f"page in the live view and pay{' ' + total if total else ''}; until then the order is unpaid "
                      f"({brand} My Orders > To Pay). The app does not enter cards on {brand}'s payment page.")
            engine.finish_flow(success=True, status_title=f"{brand} order placed - pay on its page", reason=reason,
                               card_last4=extra.strip()[-4:], product_name=product_name, status="awaiting_bank")
            return True
        if page is None:
            self._mark_unpaid(engine, order_id)
            raise RuntimeError(f"'{pressed}' was pressed on {brand} and it opened {page_identity(driver)}, which is not a "
                               f"payment page the app knows ({brand}'s payment page has not been seen live), so {what} "
                               f"was not chosen on it. The order may exist unpaid: pay it from {brand}'s My Orders in "
                               "the live view. Nothing was paid.")
        order_id = page.order_number() or order_id
        amount = page.amount() or total
        if amount:
            self._ctx(engine)["checkout_total_text"] = amount.replace(" ", "")
        unpaid = (f"The {brand} order{(' number ' + order_id) if order_id else ''} exists unpaid: pay it from {brand}'s "
                  "My Orders (To Pay) or in the live view. Nothing was paid.")
        changed = self._amount_changed(engine, page.amount(), total)
        if changed:   # stopped before UPI / Net Banking is chosen on the payment page
            self._mark_unpaid(engine, order_id)
            raise RuntimeError(f"{changed}. {unpaid}")
        try:
            info = page.pay_upi(upi) if method == "upi" else page.pay_netbanking(bank)
        except PaymentPageError as exc:
            self._mark_unpaid(engine, order_id)
            raise RuntimeError(f"{brand}'s payment page: {exc}. {unpaid}") from None
        number = f" (order number {order_id})" if order_id else ""
        if method == "upi":
            if info.get("qr"):
                reason = (f"{brand} order placed with UPI{number}: {info.get('detail')}. Scan the QR"
                          f"{' to pay ' + amount if amount else ''} with any UPI app. Nothing is paid until it is scanned.")
                title = f"{brand} UPI QR shown - awaiting payment"
            else:
                reason = (f"{brand} order placed with UPI{number}: {info.get('detail')}"
                          f"{' (' + amount + ')' if amount else ''}. {brand} has no UPI QR. Nothing is paid until it is "
                          "approved in the UPI app.")
                title = f"{brand} UPI request sent - awaiting payment"
            engine.finish_flow(success=True, status_title=title, reason=reason, card_last4="UPI",
                               product_name=product_name, status="awaiting_upi_qr")
            if not info.get("qr"):
                try:
                    import upi_watch
                    if isinstance(engine.state.get("upi"), dict):
                        upi_watch._set(engine, collect=True, upi_id=info.get("upi_id", ""), detail=info.get("detail", ""))
                except Exception:  # noqa: BLE001
                    pass
            self._record_order_id(engine, order_id)
            return True
        label = info.get("bank_label") or bank
        engine.log(f"Net Banking: '{label}' chosen on {brand}'s payment page for '{bank}'.", "ACTION")
        engine.log(f"{brand}: pressed '{info.get('button')}' for Net Banking ({label}); bank page "
                   f"{str(info.get('url') or '')[:100]}.", "ACTION")
        engine.finish_flow(success=True, status_title="Awaiting your bank login",
                           reason=(f"{brand} order placed{number}: Net Banking with {label} chosen on {brand}'s payment "
                                   f"page for '{bank}'; log in at your bank in the live view and confirm the payment"
                                   f"{' of ' + amount if amount else ''} there (the app never types bank details)."),
                           card_last4="NETBANKING", product_name=product_name, status="awaiting_bank")
        self._record_order_id(engine, order_id)
        return True

    def _card_errors_settled(self, engine, page, seconds: float = 2.5) -> List[str]:
        """The payment page's words about the card just entered (they show a moment after the boxes are left)."""
        end = time.time() + seconds
        while True:
            errs = page.card_errors()
            if errs or time.time() >= end:
                page.form_document()
                return errs
            engine.raise_if_cancelled()
            time.sleep(0.4)

    @staticmethod
    def _rupees_whole(text: Any) -> Optional[int]:
        digits = re.sub(r"[^\d]", "", str(text or "").replace(" ", "").split(".")[0])
        return int(digits) if digits else None

    def _amount_changed(self, engine, page_amount: str, total: str) -> str:
        """27 Dec 2026 (edge-case review R4 F13): '' when the store's payment page asks for the approved amount (or
        either is unknown); else the stop text. Approved = the total approved at the gate (final_total), else the
        checkout total read before it."""
        asked = self._rupees_whole(page_amount)
        approved_value = self._ctx(engine).get("final_total")
        approved = int(float(approved_value)) if isinstance(approved_value, (int, float)) and approved_value else \
            self._rupees_whole(total)
        if asked is None or not approved or abs(asked - approved) <= 1:
            return ""
        return (f"{self.brand_name}'s payment page asks for ₹{asked:,} but ₹{approved:,} was approved; the app does not "
                "pay a different amount")

    def _pay_card_on_page(self, driver, engine, hooks: _Hooks, page, card: Dict[str, Any], last4: str,
                          product_name: str, order_id: str, total: str) -> bool:
        """24 Dec 2026 (owner): the app's saved card on the store's own payment page (OPPO's boxes, Mi's Juspay boxes),
        the same way Samsung's card goes: get_configured_card (the order window's card + the CVV typed for this buy)
        typed by _enter_card (number, name when asked, expiry, CVV - or the CVV handed to the person), the page's own
        error words checked, its pay button REAL-clicked, then settle_after_pay with the gateway's 'payment failed'
        words and finish_flow('awaiting_bank') for the bank OTP. Only after the final button's approval (this runs after
        it); never in a Test-only run (stopped at the gate). The card is never logged (last 4 only); while the app types
        it the live view takes no pictures (typing_lock) and on any failure the boxes are emptied before the run's
        failure picture."""
        from .brand_pay_pages import PaymentPageError
        brand = self.brand_name
        order_id = page.order_number() or order_id
        amount = page.amount() or total
        if amount:
            self._ctx(engine)["checkout_total_text"] = amount.replace(" ", "")
        unpaid = (f"The {brand} order{(' number ' + order_id) if order_id else ''} exists unpaid: pay it from {brand}'s "
                  "My Orders (To Pay) or in the live view. Nothing was paid.")
        changed = self._amount_changed(engine, page.amount(), total)
        if changed:   # stopped before the card is typed
            self._mark_unpaid(engine, order_id)
            raise RuntimeError(f"{changed}. {unpaid}")
        lock = getattr(engine, "typing_lock", None)
        held = {"on": False}

        def hold():
            if lock is not None and not held["on"]:
                held["on"] = lock.acquire(timeout=10)

        def let_go():
            if held["on"]:
                lock.release()
                held["on"] = False
        form: Dict[str, Any] = {}
        words = " ".join(str(card.get(k) or "") for k in ("kind", "type", "card_type", "label")).lower()
        page.card_kind = "debit" if "debit" in words else "credit" if "credit" in words else ""   # '' = not recorded
        try:
            try:
                form = page.card_form()
                hold()                                     # no live-view pictures while the card is typed
                form = self._enter_card(driver, engine, None, card, last4, form=form, before_handoff=let_go)
                hold()
                errs = self._card_errors_settled(engine, page)
                if errs and form and page.form_document():
                    self._clear_card(driver, form)              # never left in the boxes (also on the error path)
                    other = page.switch_card_kind(errs)
                    if other is not None:
                        # 24 Dec 2026 (owner): the card record has no debit / credit type; the store's own words said
                        # it belongs to the other choice: entered there once more, its words shown in the dashboard
                        engine.log(f"{brand} says about the card ending {last4}: '{_mask_cards(' | '.join(errs))}'. "
                                   "Entering it once more under the other card type.", "WARNING")
                        form = self._enter_card(driver, engine, None, card, last4, form=other, before_handoff=let_go)
                        hold()
                        errs = self._card_errors_settled(engine, page)
                if errs:
                    raise PaymentPageError(f"{brand} shows an error on its card form: '" + _mask_cards(" | ".join(errs))
                                           + f"' (card ending {last4})")
                # 27 Dec 2026 (owner rule): a PRE-TICKED 'save card' box inside the card form is unticked before paying
                if page.form_document():
                    try:
                        untick_save_card_in_form(driver, engine, brand)
                    except RuntimeError as exc:
                        raise PaymentPageError(f"{exc}; the card ending {last4} was not paid") from None
                got = page.press_card_pay()
                if got.get("toast"):
                    raise PaymentPageError(f"{brand} did not take the card ending {last4}: it says "
                                           f"'{_mask_cards(got['toast'])[:200]}'")
            except Exception as exc:  # noqa: BLE001
                self._mark_unpaid(engine, order_id)
                if form:
                    try:
                        if page.form_document():
                            self._clear_card(driver, form)
                    except Exception:  # noqa: BLE001
                        pass
                if isinstance(exc, PaymentPageError):
                    raise RuntimeError(f"{brand}'s payment page: {exc}. {unpaid}") from None
                if type(exc).__name__ == "AutomationCancelled":
                    raise
                raise RuntimeError(f"{_mask_cards(str(exc)).rstrip('.')}. {unpaid}") from None
        finally:
            let_go()
            try:
                driver.switch_to.default_content()
            except Exception:  # noqa: BLE001
                pass
        engine.log(f"Pressed the pay button on {brand}'s payment page for the card ending in {last4}; waiting for the "
                   "bank's page.", "ACTION")
        where = settle_after_pay(driver, engine, hooks.host, seconds=35, store_failed=page.payment_failed)
        if where == "bounced":
            self._mark_unpaid(engine, order_id)
            said = str(getattr(engine, "_store_refusal", "") or "")
            raise RuntimeError(f"{brand} did not take the payment (card ending {last4})"
                               + (f": it says '{_mask_cards(said)}'" if said else ": its payment page came back with a "
                                  "failed / pending note") + f". {unpaid}")
        engine.finish_flow(success=True, status_title="Awaiting card OTP",
                           reason=(f"Card ending in {last4} was submitted on {brand}'s payment page"
                                   f"{' (order number ' + order_id + ')' if order_id else ''}. Type the bank OTP in the "
                                   "dashboard's Bank OTP box; the order is confirmed here once the payment succeeds."),
                           card_last4=last4, product_name=product_name, status="awaiting_bank")
        self._record_order_id(engine, order_id)
        return True

    def _pay_cod_on_page(self, driver, engine, adapter, hooks: _Hooks, product_name: str) -> bool:
        """23 Dec 2026 (Mi, seen signed in): 'Cash On Delivery' is a radio on the checkout page and the final button
        still reads 'Pay now'. select_payment('cod') (the store's own refusal words if COD is not offered), then the
        gated press (Test only stops at the gate). NOT seen: the page after 'Pay now' with COD - the order is reported
        confirmed only when that page shows a confirmation; otherwise the person is told to check My Orders."""
        r = adapter.select_payment("cod")
        if not r.ok:
            words = r.store_words or r.detail
            raise RuntimeError(f"Cash on Delivery is not available: {self.brand_name} says: '{words}'. Nothing was ordered.")
        total = self._note_total(engine, adapter)
        engine.log(f"{self.brand_name}: 'Cash On Delivery' chosen on the checkout page; waiting for approval.", "ACTION")
        pressed = self._submit(driver, engine, hooks, f"Cash On Delivery{' · ' + total if total else ''}")
        # 27 Dec 2026 (edge-case review R4 F12): after the COD press the order may exist: MiWAF's block page and a
        # missing confirmation both say so and set the unpaid signal (no bulk retry on this profile)
        blocked = ""
        try:
            blocked = hooks.blocked() if hasattr(hooks, "blocked") else ""
        except Exception:  # noqa: BLE001
            blocked = ""
        if blocked:
            self._mark_unpaid(engine)
            raise RuntimeError(f"'{pressed}' was pressed on {self.brand_name} with Cash On Delivery (approved), but "
                               f"{blocked}. Check {self.brand_name}'s My Orders: an order may exist unpaid. Nothing was "
                               "paid online.")
        try:
            confirmed, order_id = self.watch_order_confirmation(driver, timeout=30)
        except Exception as exc:  # noqa: BLE001
            if type(exc).__name__ == "AutomationCancelled":
                self._mark_unpaid(engine)
                raise
            confirmed, order_id = False, None
        if not confirmed:
            self._mark_unpaid(engine, str(order_id or ""))
            raise RuntimeError(f"'{pressed}' was pressed on {self.brand_name} with Cash On Delivery (approved), but no "
                               "order confirmation was seen within 30 s (that page has not been seen before). Check "
                               f"{self.brand_name}'s My Orders: an order may exist unpaid. Nothing was paid online.")
        engine.finish_flow(success=True, status_title=f"{self.brand_name} Order Confirmed (Cash On Delivery)",
                           reason=f"Order confirmation detected{f' ({order_id})' if order_id else ''}. Cash On Delivery: "
                                  "nothing was paid online.",
                           card_last4="COD", product_name=product_name, status=None)
        return True

    def _pay_upi(self, driver, engine, adapter, product_name: str) -> bool:
        hooks = HOOKS.get(self.store_key, _Hooks)(adapter)
        if "upi" in READY_METHODS.get(self.store_key, ()) and not hooks.pay_button_is_final:
            return self._pay_upi_review_page(driver, engine, adapter, hooks, product_name)
        if "upi" not in READY_METHODS.get(self.store_key, ()) or not hasattr(adapter, "place_order_upi_qr"):
            from .brand_pay_pages import upi_mode as _upi_mode
            if _upi_mode(self.store_key) == "not_offered":
                # 24 Dec 2026 16:28 live: OPPO's payment page hides its UPI option
                raise RuntimeError(f"{self.brand_name} does not offer UPI on its website: pay by card or Net Banking. "
                                   "Nothing was ordered.")
            raise RuntimeError(f"UPI ordering is not built for {self.brand_name} yet: the store's page after its final "
                               "button (where the QR is shown) has not been seen. Nothing was ordered. Pay by card or "
                               "Net Banking.")
        r = adapter.select_payment("upi")
        if not r.ok:
            raise self._refused(r, "did not open its UPI payment")
        if hasattr(hooks, "choose_upi_qr"):
            hooks.choose_upi_qr(engine)                         # one click at the gate: 'Place Order' is ready
        total = self._note_total(engine, adapter)
        tidy(driver, engine, self.brand_name)                  # before the guarded Place Order
        self._no_store_errors(hooks, "before Place Order")
        engine.log(f"{self.brand_name}: UPI panel open (Scan QR and Pay); total {total or '?'}. Placing the order shows "
                   "the QR: waiting for approval.", "ACTION")
        self._gate(driver, engine, f"Place Order (UPI QR){' · ' + total if total else ''}")
        # 27 Dec 2026 (edge-case review R3 P0-4, fix FA-5): once 'Place Order' was pressed Samsung holds an order (IN...,
        # awaiting payment). From then on nothing may say "Nothing was ordered", the browser stays open (QR / live
        # view) and the unpaid signal is set when no QR was read, so bulk never retries this profile.
        try:
            placed = adapter.place_order_upi_qr(approved=True)   # the adapter's one final press, after the approval
        except Exception as exc:  # noqa: BLE001
            if not getattr(adapter, "place_order_pressed", False):
                raise
            self._note_pressed(engine, "Place Order (UPI QR)")
            if type(exc).__name__ == "AutomationCancelled":
                self._mark_unpaid(engine, getattr(adapter, "order_code", "") or "")
                raise
            from brand_checkout.base import StepResult, FAILED
            placed = StepResult("place_order", FAILED, f"'Place Order' WAS pressed, then the run hit "
                                f"{type(exc).__name__}", "", {"order_id": getattr(adapter, "order_code", "") or ""})
        data = dict(placed.data or {})
        pressed = (placed.state == "AWAITING_PAYMENT" or "WAS pressed" in str(placed.detail or "")
                   or bool(getattr(adapter, "place_order_pressed", False)))
        if not pressed:
            raise self._refused(placed, "did not place the UPI order")
        self._note_pressed(engine, "Place Order (UPI QR)")
        try:
            return self._samsung_qr_result(engine, placed, data, total, product_name)
        except Exception as exc:  # noqa: BLE001
            self._mark_unpaid(engine, str(data.get("order_id") or ""))
            if type(exc).__name__ == "AutomationCancelled":
                raise
            raise RuntimeError(f"'Place Order' was pressed on {self.brand_name}, then recording the QR failed "
                               f"({type(exc).__name__}). An unpaid order may exist on {self.brand_name}"
                               f"{' (' + str(data.get('order_id')) + ')' if data.get('order_id') else ''}: pay it in the "
                               f"live view or from {self.brand_name}'s orders, or let it lapse. Nothing was paid.") from None

    def _samsung_qr_result(self, engine, placed, data: Dict[str, Any], total: str, product_name: str) -> bool:
        """Samsung UPI after its pressed 'Place Order': the QR (awaiting_upi_qr), or - no QR read - the order kept as
        unpaid on the store with the browser left open for the person."""
        order_id = str(data.get("order_id") or "")
        amount = str(data.get("amount") or total or "")
        reason = (f"{self.brand_name} order placed with UPI{' (order ' + order_id + ')' if order_id else ''}: scan the "
                  f"QR{' to pay ' + amount if amount else ''} with any UPI app. Nothing is paid until it is scanned.")
        if placed.state != "AWAITING_PAYMENT":
            self._mark_unpaid(engine, order_id)
            reason = (f"'Place Order' was pressed on {self.brand_name} but the QR was not found yet: look at the live view "
                      f"(the store page is watched). An unpaid order may exist on {self.brand_name}"
                      f"{' (' + order_id + ')' if order_id else ''}; it is not ordered again. Nothing is paid until the "
                      "QR is scanned.")
        engine.finish_flow(success=True, status_title=f"{self.brand_name} UPI QR shown - awaiting payment",
                           reason=reason, card_last4="UPI", product_name=product_name, status="awaiting_upi_qr")
        import upi_watch
        changes: Dict[str, Any] = {}
        if data.get("qr_data_url"):
            changes.update(qr=data["qr_data_url"], qr_at=time.time(), detail="Scan the QR with any UPI app and pay.")
        if order_id:
            changes["order_id"] = order_id
        if data.get("timer_text"):
            changes["expiry"] = str(data["timer_text"])
        if changes:
            upi_watch._set(engine, **changes)
        if order_id:
            try:
                from order_log import update_order
                ctx = self._ctx(engine)
                if ctx.get("recorded_at"):
                    update_order(ctx["recorded_at"], engine.brand, {"order_id": order_id})
            except Exception as exc:  # noqa: BLE001
                engine.log(f"Could not write the order ID {order_id} to the Orders row: {exc}", "WARNING")
        return True

    def _pay_upi_review_page(self, driver, engine, adapter, hooks: _Hooks, product_name: str) -> bool:
        """Apple: UPI chosen -> review page -> T&C of Sale -> gated 'Continue to UPI Payment' -> awaiting_upi_qr. The page
        after that press (Apple's UPI QR) has NOT been seen live: the watcher looks for a QR on it (unverified)."""
        r = adapter.select_payment("upi")
        if not r.ok:
            raise self._refused(r, "did not take UPI")
        pressed = self._submit(driver, engine, hooks, "UPI")
        engine.finish_flow(success=True, status_title=f"{self.brand_name} UPI - awaiting payment",
                           reason=(f"'{pressed}' was pressed on {self.brand_name} with the person's approval. Apple's UPI QR "
                                   "page has not been seen live yet: the QR is looked for on the page (live view). Nothing "
                                   "is paid until the QR is scanned."),
                           card_last4="UPI", product_name=product_name, status="awaiting_upi_qr")
        return True

    def _card_kind(self, card: Dict[str, Any]) -> str:
        words = " ".join(str(card.get(k) or "") for k in ("kind", "type", "card_type", "label", "brand")).lower()
        return "debit card" if "debit" in words else "cards"

    def _field(self, driver, spec: Optional[Dict[str, Any]]):
        if not spec:
            return None
        return driver.execute_script(r"""const s = arguments[0];
            if (s.selector) { const e = document.querySelector(s.selector); if (e) return e; }
            if (s.data_autom) { const e = document.querySelector('input[data-autom="' + s.data_autom + '"]'); if (e) return e; }
            if (s.id) return document.getElementById(s.id);
            return null;""", spec)

    def _type(self, driver, spec, value: str, digits_only: bool = False) -> bool:
        el = self._field(driver, spec)
        if el is None:
            return False
        el.clear()
        el.send_keys(value)
        got = str(driver.execute_script("return arguments[0].value || ''", el))
        if digits_only:
            return re.sub(r"\D", "", got) == re.sub(r"\D", "", value)
        return got.strip().lower() == value.strip().lower()

    # 19 Dec 2026 16:2x live (Samsung, Test only): a DEBIT card (Visa 4242) typed into the 'Credit Card' panel made
    # Samsung show "Oops! Something went wrong - Please use the Debit Card Section for payment as the entered card is a
    # Debit Card" and "Please enter a valid card number" - and the run was still recorded as reaching the last step.
    # The app's saved cards carry no credit / debit type (account_setup.validate_cards), so: the card's own hint when it
    # has one, else Credit first; on the store's 'use the Debit/Credit Card Section' words the boxes are cleared and the
    # card is entered once in the other panel. Any store error left on the page ends the run BEFORE the gate.
    SWITCH_PANEL = ((re.compile(r"debit card section|entered card is a debit card", re.I), "debit card"),
                    (re.compile(r"credit card section|entered card is a credit card", re.I), "credit card"))

    def _clear_card(self, driver, form: Dict[str, Any]) -> None:
        """Empty the card boxes (number / name / expiry / CVV): nothing of the card stays on a page the app leaves or
        photographs on a failure."""
        for key in ("number", "name", "expiry", "expiry_month", "expiry_year", "cvv"):
            el = self._field(driver, form.get(key))
            if el is None:
                continue
            try:
                el.clear()
                driver.execute_script("arguments[0].value = ''; arguments[0].dispatchEvent(new Event('input', {bubbles: true}));"
                                      "arguments[0].dispatchEvent(new Event('change', {bubbles: true}));", el)
            except Exception:  # noqa: BLE001
                pass

    def _enter_card(self, driver, engine, adapter, card: Dict[str, Any], last4: str,
                    form: Optional[Dict[str, Any]] = None, before_handoff=None) -> Dict[str, Any]:
        """The saved card into the open panel's boxes (adapter.card_form, or `form` from a store's payment page), CVV
        typed for this buy or handed to the person (before_handoff() runs first). Returns the form it filled ({} when a
        store-saved card was chosen instead)."""
        form = form if form is not None else (adapter.card_form() or {})
        cvv = str(card.get("cvv") or "").strip()
        cvv_spec = form.get("cvv")
        if card_has_full_details(card):
            if not (form.get("number") and (form.get("expiry") or (form.get("expiry_month") and form.get("expiry_year")))):
                raise RuntimeError(f"{self.brand_name}'s card boxes (Card Number / expiry) were not found after choosing "
                                   "card payment. Nothing was paid.")
            number = re.sub(r"\D", "", str(card.get("number")))
            if not self._type(driver, form.get("number"), number, digits_only=True):
                self._clear_card(driver, form)
                raise RuntimeError(f"Could not type the card ending in {last4} into {self.brand_name}'s Card Number box. "
                                   "Nothing was paid.")
            expiry = _expiry_mm_yy(card.get("expiry"))
            if form.get("expiry_month") and form.get("expiry_year") and not form.get("expiry"):
                # 24 Dec 2026 (vivo / Paytm): month and year in two 2-digit boxes
                mm, yy = expiry[:2], expiry[-2:]
                if not (re.fullmatch(r"\d\d", mm) and re.fullmatch(r"\d\d", yy)
                        and self._type(driver, form.get("expiry_month"), mm, digits_only=True)
                        and self._type(driver, form.get("expiry_year"), yy, digits_only=True)):
                    self._clear_card(driver, form)
                    raise RuntimeError(f"{self.brand_name}'s card expiry boxes did not take {expiry}. Nothing was paid.")
            elif not (self._type(driver, form.get("expiry"), expiry, digits_only=True)
                      or self._type(driver, form.get("expiry"), re.sub(r"\D", "", expiry), digits_only=True)):
                self._clear_card(driver, form)
                raise RuntimeError(f"{self.brand_name}'s card expiry box did not take {expiry}. Nothing was paid.")
            if form.get("name"):
                holder = str(card.get("name") or card.get("holder") or "").strip()
                if not holder or not self._type(driver, form.get("name"), holder):
                    self._clear_card(driver, form)
                    raise RuntimeError(f"{self.brand_name} asks for the Name on Card and it could not be entered for the "
                                       f"card ending {last4} (add the name in Account Setup -> Cards). Nothing was paid.")
            engine.log(f"Entered the saved card ending in {last4} on {self.brand_name} (number, expiry"
                       f"{', name' if form.get('name') else ''}).", "SUCCESS")
        elif select_saved_card_generic(driver, last4):
            engine.log(f"Chose the card ending in {last4} saved on the {self.brand_name} account.", "SUCCESS")
            form, cvv_spec = {}, None
        else:
            raise card_not_saved_error(self.brand_name, last4, self._ctx(engine).get("account", "?"))
        if cvv and cvv_spec:
            # 27 Dec 2026 (edge-case review R3 P2): Apple's CVV box is type="text"; the saved CVV is drawn as dots so it
            # never shows in the live view / a failure picture (display only: the value and the page's events are not
            # changed; a password box is untouched)
            try:
                driver.execute_script("const e = arguments[0]; if (e && e.type !== 'password') "
                                      "{ e.style.webkitTextSecurity = 'disc'; e.style.textSecurity = 'disc'; }",
                                      self._field(driver, cvv_spec))
            except Exception:  # noqa: BLE001
                pass
        if cvv and (self._type(driver, cvv_spec, cvv, digits_only=True) if cvv_spec else fill_cvv_anywhere(driver, cvv)):
            given = str(self._ctx(engine).get("card_cvv") or "").strip()
            engine.log(f"Entered the CVV for the card ending in {last4} ("
                       + ("typed for this buy" if given and given == cvv else "the card's saved CVV") + ").", "SUCCESS")
        else:
            length = ((lambda d: len(str(d.execute_script("return arguments[0] ? (arguments[0].value || '') : ''",
                                                          self._field(d, cvv_spec)) or "")))
                      if cvv_spec else None)
            if before_handoff is not None:
                before_handoff()
            wait_for_person_cvv(driver, engine, last4, self.brand_name, length_fn=length)
        return form

    def _errors_after_entry(self, engine, hooks: _Hooks, seconds: float = 3.0) -> List[str]:
        """The store's words about the details just entered (they appear a moment after the boxes lose focus)."""
        end = time.time() + seconds
        while True:
            errs = hooks.page_errors()
            if errs or time.time() >= end:
                return errs
            engine.raise_if_cancelled()
            time.sleep(0.4)

    def _pay_card(self, driver, engine, adapter, hooks: _Hooks, product_name: str, card_index: int, custom_card) -> bool:
        card = get_configured_card(engine, card_index, custom_card)
        last4 = card_last4(card)
        if len(last4) != 4:
            raise ValueError("The selected card has no last 4 digits.")
        if card.get("test"):
            raise RuntimeError(f"Card ending {last4} is a dummy test card; it only works on the local test page. "
                               "Nothing was ordered.")
        kind = self._card_kind(card)
        r = adapter.select_payment(kind)
        if not r.ok:
            raise self._refused(r, "did not open its card payment")
        total = self._note_total(engine, adapter)
        stop_if_card_check(driver, engine, self.brand_name)  # card check mode ends here: nothing typed
        # Test only works as on the marketplaces (jiomart_payment._pay_card): the card is entered, then the gated press
        # stops the run (review_guard), so nothing is paid
        form = self._enter_card(driver, engine, adapter, card, last4)
        errs = self._errors_after_entry(engine, hooks)
        other = next((panel for rx, panel in self.SWITCH_PANEL if any(rx.search(e) for e in errs)), "")
        if other and other != kind:
            engine.log(f"{self.brand_name} says the card ending {last4} belongs in its {other.title()} section: "
                       f"'{_mask_cards(errs[0])}'. Clearing the boxes and entering it there.", "WARNING")
            self._clear_card(driver, form)
            r = adapter.select_payment(other)
            if not r.ok:
                raise self._refused(r, f"did not open its {other.title()} payment")
            form = self._enter_card(driver, engine, adapter, card, last4)
            errs = self._errors_after_entry(engine, hooks)
        if errs:
            self._clear_card(driver, form)
            raise RuntimeError(f"{self.brand_name} shows an error on its card form: '"
                               + _mask_cards(" | ".join(errs)) + f"' (card ending {last4}). Nothing was pressed or "
                               "ordered.")
        try:
            pressed = self._submit(driver, engine, hooks, f"card ending {last4}{' · ' + total if total else ''}")
        except Exception as exc:  # noqa: BLE001
            # 27 Dec 2026 (edge-case review R3 P2): a failure before the press (store error, review-page mismatch,
            # approval refused) never leaves the card number / CVV typed on the page; a Test-only stop keeps them (the
            # person checks what was entered)
            if not self._was_pressed(engine) and type(exc).__name__ != "AutomationCancelled" and form:
                try:
                    self._clear_card(driver, form)
                except Exception:  # noqa: BLE001
                    pass
            raise
        engine.log(f"Pressed '{pressed}' for the card ending in {last4}; waiting for the bank's page.", "ACTION")
        where = self._settled(driver, engine, hooks, f"card ending {last4}")
        confirmed, order_id = (False, None) if where == "bank" else self.watch_order_confirmation(driver, timeout=8)
        engine.finish_flow(
            success=True,
            status_title=f"{self.brand_name} Order Confirmed" if confirmed else "Awaiting card OTP",
            reason=(f"Order confirmation detected{f' ({order_id})' if order_id else ''}." if confirmed else
                    f"Card ending in {last4} was submitted on {self.brand_name}. Type the bank OTP in the dashboard's Bank OTP "
                    "box; the order is confirmed here once the payment succeeds."),
            card_last4=last4, product_name=product_name, status=None if confirmed else "awaiting_bank")
        # 24 Dec 2026: Samsung's own order code (read from its checkout page before the final press) on the row
        self._record_order_id(engine, (order_id if confirmed else "") or (adapter.order_number() if hasattr(adapter, "order_number") else ""))
        return True

    def _pay_netbanking(self, driver, engine, adapter, hooks: _Hooks, product_name: str) -> bool:
        bank = str(self._ctx(engine).get("bank_name") or "").strip()
        if not bank:
            raise RuntimeError("Choose the bank for Net Banking. Nothing was ordered.")
        r = adapter.select_payment("netbanking")
        if not r.ok:
            raise self._refused(r, "did not open its Net Banking payment")
        total = self._note_total(engine, adapter)
        label = bank_match(bank, hooks.bank_labels())
        if label is None and hasattr(hooks, "list_labels"):
            label = bank_match(bank, hooks.list_labels())
        if label is not None and hasattr(adapter, "_pick_bank"):
            # Apple: its adapter picks the bank itself (and checks it again on the review page): give it Apple's own name
            adapter.req["bank"] = label
            r = adapter.select_payment("netbanking")
            if not r.ok:
                raise self._refused(r, f"did not take the bank '{label}'")
        elif label is None or not hooks.choose_bank(label):
            raise RuntimeError(f"{self.brand_name}'s Net Banking list has no '{bank}'"
                               + (f" (it could not be chosen: '{label}')" if label else "") + ". Nothing was ordered.")
        engine.log(f"Net Banking: '{label}' chosen on {self.brand_name} for '{bank}'. The pay button is the final step.",
                   "ACTION")
        pressed = self._submit(driver, engine, hooks, f"Net Banking {label}{' · ' + total if total else ''}")
        engine.log(f"Pressed '{pressed}' for Net Banking ({label}); waiting for the bank's page.", "ACTION")
        self._settled(driver, engine, hooks, f"Net Banking {label}")
        engine.finish_flow(success=True, status_title="Awaiting your bank login",
                           reason=(f"{self.brand_name}: Net Banking with {label} approved; log in at your bank in the "
                                   "live view and confirm the payment there (the app never types bank details). The order "
                                   "is confirmed here once it is paid."),
                           card_last4="NETBANKING", product_name=product_name, status="awaiting_bank")
        self._record_order_id(engine, adapter.order_number() if hasattr(adapter, "order_number") else "")
        return True
