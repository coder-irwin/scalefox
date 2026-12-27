"""The brand stores' OWN payment pages, reached after their final button (24 Dec 2026, owner-approved build #1).

vivo ('Place order') and OPPO ('Place order') create the order and then open their payment page; the person's approval
was given at that final button (review_guard). This module continues on that page for UPI and Net Banking:
- UPI: choose UPI and reach the store's QR (vivo, via Paytm) or, where the store only takes a UPI ID (OPPO), type the
  run's UPI ID (not a secret) and press its pay button: the store sends the request to that UPI app. Never pays.
- Net Banking: choose the run's bank from the store's featured tiles or its full list (no fallback bank) and press the
  gateway's pay button with a REAL mouse click (vivo's Paytm 'Pay Securely' ignored a script click live, 24 Dec), so
  the bank's login page opens for the person.
- Card (owner, 24 Dec 2026 later): each page opens its card boxes (card_form) and presses its pay button (press_card_pay);
  brand_payment._pay_card_on_page types the app's saved card into them the same way Samsung's card goes (number, expiry,
  name when asked, the CVV typed for this buy) and hands over at the bank OTP. NOT RUN LIVE on any of the three stores.
Nothing else is ever typed: no OTP, bank login or UPI PIN (and the card only through _pay_card_on_page).

Seen live 24 Dec 2026 (analysis/payment_nav_1224/):
- vivo: pay.vivo.com/global/cashier - 'Choose payment method:' tiles Debit Card, Credit Card, Banks EMI, Bajaj Finserv EMI,
  UPI, Net Banking and 'Pay Now'. UPI -> Pay Now -> Paytm pop-up 'Select an option to pay ₹17,999 ... Scan with any UPI
  App' with the QR. Net Banking -> Pay Now -> Paytm pop-up 'Amount to be paid ₹... Select your Bank': HDFC (pre-ticked),
  SBI, ICICI, AXIS, Kotak, Canara, PNB, IOB, 'See all'; 'Pay Securely ₹17,999' -> new tab at the bank (HDFC NetBanking).
  NOT SEEN: the page's DOM (screenshots only: elements are found by their visible words), whether the Paytm pop-up is
  in an iframe (both are searched), the list behind 'See all', the pop-up's 'selected bank' marker.
- OPPO: payment.oppo.com/in/payment?... (saved: raw/oppo_payment_page.html, raw/oppo_payment_netbanking_icici.html) -
  accordion .payment-method__list > .method-item (header div[role=button][aria-expanded]): EMI, Credit/Debit Card,
  Net Banking (tiles .bank-list__item ICICI Bank (active by default), AXIS bank, SBI, Bank Of India + 'Additional Bank'
  oe-select whose li[role=option] list is alphabetical, no HDFC), Wallet, UPI ('Enter your Virtual Payment Address (VPA)',
  input placeholder 'username@bank'; NO QR). Each section ends with its own 'Pay now'. 'Order Number' in the summary.
  NOT SEEN: OPPO's page after 'Pay now' with a UPI ID; choosing from 'Additional Bank' live.
- Mi (seen 24 Dec 09:35; saved raw/mi_payment_page.html, raw/mi_juspay_frame_{cards,upi,qr,netbanking}.html):
  www.mi.com/in/buy/payment?id=<order>&bank=juspay_in with Juspay's iframe (payments.juspay.in/payment-page/client/xiaomi,
  cross-origin): 'Reference' (the order number) + 'Amount', menu Offers / Cards / Pay using EMI / UPI / NetBanking /
  Wallets. UPI -> 'Generate QR Code' -> QR 'Scan QR and Pay'. NetBanking -> list of 61 banks (radio per row); a chosen
  row shows 'Proceed to Pay' -> the bank's login in the same tab. NOT SEEN: the chosen-row marker (the saved page had none
  chosen; the app checks that 'Proceed to Pay' opened under that row).
- any other page after the final button: not recognised, the run stops with the page's address and title.
"""
from __future__ import annotations

import re
import time
from typing import Any, Callable, Dict, List, Optional

# what each store's UPI step is (24 Dec 2026, owner): 'qr' = a UPI QR is shown (the dashboard shows it), 'upi_id_required'
# = the store only takes a UPI ID and sends the payment request to that UPI app (no QR); 'not_seen' = the store's UPI
# page after its final button has not been seen yet (Apple).
UPI_MODES: Dict[str, str] = {
    "amazon": "qr", "flipkart": "qr", "jiomart": "qr", "reliance": "qr", "croma": "qr",
    "samsung": "qr", "vivo": "qr", "apple": "not_seen",
    "oppo": "not_offered",   # 24 Dec 2026 16:28 live: OPPO hides its UPI-ID section on the website (CSS display:none)
    "xiaomi": "qr",   # 24 Dec 2026 09:35 live: Juspay's 'Generate QR Code' -> 'Scan QR and Pay'

}
UPI_MODE_WORDS = {"qr": "UPI: QR", "upi_id_required": "UPI: UPI ID required", "not_seen": "UPI: page not seen yet",
                  "not_offered": "UPI: not offered by the store"}
UPI_ID_RE = re.compile(r"[\w.\-]{2,64}@[A-Za-z][\w]{1,32}")


def upi_mode(store: str) -> str:
    return UPI_MODES.get(str(store or "").strip().lower(), "qr")


def upi_id_required_message(brand_name: str) -> str:
    """The owner's words (24 Dec 2026) when a UPI-ID-only store is asked for UPI without a UPI ID."""
    return (f"{brand_name} has no UPI QR - enter your UPI ID; {brand_name} sends the payment request to that UPI app.")


# 24 Dec 2026 12:32 live: one call to a slow Chrome blocked ~45 s, so 35-s waits after a store / bank button failed
# while the next page was already opening. Waits that follow a press now allow a slow Chrome.
SLOW_PAGE_WAIT = 90

class PaymentPageError(RuntimeError):
    """The store's payment page did not do what was asked (the order already exists; nothing was paid)."""


_VIS_JS = r"""const vis = e => { if (!e) return false; const r = e.getBoundingClientRect(); const s = getComputedStyle(e);
  return r.width > 0 && r.height > 0 && s.visibility !== 'hidden' && s.display !== 'none' && Number(s.opacity) !== 0; };
const words = e => (e ? (e.innerText || e.textContent || '') : '').replace(/\s+/g, ' ').trim();"""

# the smallest visible element whose own words are exactly one of arguments[0] (case-insensitive), not inside an
# element matching arguments[1] (CSS, optional) and inside arguments[2] (optional root)
_FIND_WORDS_JS = _VIS_JS + r"""
const want = arguments[0].map(w => w.toLowerCase()), skip = arguments[1] || '', root = arguments[2] || document;
const hits = [...root.querySelectorAll('*')].filter(e => vis(e) && want.includes(words(e).toLowerCase())
  && !(skip && e.closest(skip)));
return hits.filter(e => !hits.some(o => o !== e && e.contains(o)))[0] || null;"""

# a control is free to click when the element at its centre is the control itself or inside it (not under a pop-up)
# 24 Dec 2026 14:40 live experiment (Mi / Juspay): a click inside the payment frame lands one row low ONLY while the
# frame's top is scrolled above the screen (frame top -56 px: 'NetBanking' -> 'Wallets'); frame top 0 / 71 / 131 px:
# every click was exact. Centring an element inside the frame scrolled the store page that far, so inside a frame
# scroll only 'nearest'.
_ON_TOP_JS = r"""const e = arguments[0]; e.scrollIntoView({block: window !== window.top ? 'nearest' : 'center', inline: 'nearest'}); const r = e.getBoundingClientRect();
const top = document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2);
return !!top && (top === e || e.contains(top) || top.contains(e));"""

# a 'chosen' marker on an element or its 3 nearest ancestors (class / aria words)
_CHOSEN_JS = r"""let e = arguments[0];
for (let i = 0; e && i < 4; i++, e = e.parentElement) {
  const c = (typeof e.className === 'string' ? e.className : '') || '';
  if (/(^|[\s_-])(active|selected|checked|is-checked|is-active|current)([\s_-]|$)/i.test(c)) return true;
  for (const a of ['aria-checked', 'aria-selected', 'aria-pressed']) if (e.getAttribute && e.getAttribute(a) === 'true') return true;
}
return false;"""


def real_click(driver, el) -> None:
    """A REAL mouse click (move + press + release) on el, after scrolling it into view. 24 Dec 2026 live: vivo's Paytm
    'Pay Securely' ignored a script click."""
    from selenium.webdriver.common.action_chains import ActionChains
    try:
        # 24 Dec 2026 14:05 live (Mi / Juspay, measured): centring an element inside a cross-site payment frame also
        # scrolled the store page (187 px) and the mouse then landed one 70-px row low ('Wallets' for 'NetBanking').
        # Inside a frame scroll only as much as needed; with the frame on screen the store page does not move.
        driver.execute_script("const inFrame = window !== window.top; arguments[0].scrollIntoView("
                              "{block: inFrame ? 'nearest' : 'center', inline: 'nearest'});", el)
    except Exception:  # noqa: BLE001
        pass
    # 24 Dec 2026 13:39 live (Mi / Juspay, page scrolled): the click meant for 'NetBanking' landed one row lower on
    # 'Wallets'. The mouse was moved while the scroll was still settling; wait until the element stops moving.
    import time as _t
    last, end = None, _t.time() + 2.0
    while _t.time() < end:
        try:
            r = driver.execute_script("const r = arguments[0].getBoundingClientRect(); return [Math.round(r.left), "
                                      "Math.round(r.top), Math.round(window.scrollY)];", el)
        except Exception:  # noqa: BLE001
            break
        if r == last:
            break
        last = r
        _t.sleep(0.15)
    ActionChains(driver).move_to_element(el).pause(0.15).click().perform()


def in_frames(driver, fn: Callable[[Any], Any], depth: int = 2):
    """fn(driver) in the page, then in its visible iframes (nested up to `depth`). Returns the first truthy result with
    the driver LEFT in that frame; None (driver back in the page) when nothing was found."""
    def walk(level: int):
        try:
            v = fn(driver)
        except Exception as exc:  # noqa: BLE001
            if type(exc).__name__ == "AutomationCancelled":
                raise
            v = None
        if v:
            return v
        if level <= 0:
            return None
        try:
            frames = [f for f in driver.find_elements("css selector", "iframe, frame") if f.is_displayed()]
        except Exception:  # noqa: BLE001
            frames = []
        for f in frames:
            try:
                driver.switch_to.frame(f)
            except Exception:  # noqa: BLE001
                continue
            v = walk(level - 1)
            if v:
                return v
            try:
                driver.switch_to.parent_frame()
            except Exception:  # noqa: BLE001
                driver.switch_to.default_content()
        return None

    try:
        driver.switch_to.default_content()
    except Exception:  # noqa: BLE001
        pass
    found = walk(depth)
    if not found:
        try:
            driver.switch_to.default_content()
        except Exception:  # noqa: BLE001
            pass
    return found


class PaymentPage:
    """One store's payment page. Subclasses: recognise(), order_number(), amount(), pay_upi(), pay_netbanking()."""
    store = ""
    name = ""
    wait_s = 25.0          # longest wait for one reaction of the page (tests lower it)

    def __init__(self, driver, engine, brand_name: str = ""):
        self.d = driver
        self.engine = engine
        self.brand = brand_name or self.name

    # --- helpers ----------------------------------------------------------------------------------------------------
    def log(self, msg: str, level: str = "INFO") -> None:
        try:
            self.engine.log(msg, level)
        except Exception:  # noqa: BLE001
            pass

    def cancelled(self) -> None:
        if hasattr(self.engine, "raise_if_cancelled"):
            self.engine.raise_if_cancelled()

    def wait(self, fn, seconds: Optional[float] = None, every: float = 0.3):
        end = time.time() + (self.wait_s if seconds is None else seconds)
        while True:
            self.cancelled()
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

    def js(self, script: str, *args):
        return self.d.execute_script(script, *args)

    def find_words(self, words: List[str], skip: str = "", root=None):
        return self.js(_FIND_WORDS_JS, list(words), skip, root)

    def click(self, el, what: str) -> None:
        """A real click on a control that is not covered by anything."""
        if not self.wait(lambda: self.js(_ON_TOP_JS, el), 4):
            raise PaymentPageError(f"{self.brand}'s '{what}' is covered by something on the page; it was not pressed")
        real_click(self.d, el)

    def chosen(self, el) -> bool:
        try:
            return bool(self.js(_CHOSEN_JS, el))
        except Exception:  # noqa: BLE001
            return False

    def body_text(self) -> str:
        try:
            return str(self.js("return document.body ? document.body.innerText : ''") or "")
        except Exception:  # noqa: BLE001
            return ""

    def handles(self) -> List[str]:
        try:
            return list(self.d.window_handles)
        except Exception:  # noqa: BLE001
            return []

    def left_page(self, before_url: str, before_handles: List[str]) -> Optional[Dict[str, str]]:
        """{'tab': handle} when a new tab opened, {'url': url} when this tab left the page; None while still on it."""
        fresh = [h for h in self.handles() if h not in before_handles]
        if fresh:
            return {"tab": fresh[-1]}
        try:
            self.d.switch_to.default_content()
            url = str(self.d.current_url or "")
        except Exception:  # noqa: BLE001
            return None
        return {"url": url} if url and url.split("#")[0] != before_url.split("#")[0] else None

    def to_new_tab(self, moved: Dict[str, str]) -> str:
        """Switch to the bank's tab (when one opened) and return the address now shown."""
        if moved.get("tab"):
            try:
                self.d.switch_to.window(moved["tab"])
            except Exception:  # noqa: BLE001
                pass
        try:
            return str(self.d.current_url or "")
        except Exception:  # noqa: BLE001
            return moved.get("url", "")

    # --- per store ----------------------------------------------------------------------------------------------------
    @classmethod
    def recognise(cls, driver) -> bool:
        return False

    def order_number(self) -> str:
        return ""

    def amount(self) -> str:
        return ""

    def pay_upi(self, upi_id: str) -> Dict[str, Any]:
        raise PaymentPageError(f"UPI on {self.brand}'s payment page is not built")

    def pay_netbanking(self, bank: str) -> Dict[str, Any]:
        raise PaymentPageError(f"Net Banking on {self.brand}'s payment page is not built")

    # --- cards (24 Dec 2026, owner): the app's saved card, typed by brand_payment._enter_card (the Samsung path) ----
    card_supported = False      # False: the person enters the card on the store's page (vivo until its form is seen)

    def card_form(self) -> Dict[str, Dict[str, str]]:
        """Opens the card form and returns its boxes as brand_payment._field specs ({'number', 'expiry', 'cvv',
        optional 'name'} -> {'selector': css}); the driver is LEFT in the form's page or frame."""
        raise PaymentPageError(f"cards on {self.brand}'s payment page are not built")

    def form_document(self) -> bool:
        """Back into the card form's document (page or frame)."""
        self.d.switch_to.default_content()
        return True

    def card_errors(self) -> List[str]:
        """The page's own words under / about the card boxes now (driver in the form's document)."""
        return []

    def press_card_pay(self) -> Dict[str, str]:
        """Real click on the card form's pay button; {'tab'|'url'} when the page moved, {'toast': words} when it
        answered with an error, {} when it is still on the page (the bank step may draw inside it)."""
        raise PaymentPageError(f"cards on {self.brand}'s payment page are not built")

    def switch_card_kind(self, errs: List[str]) -> Optional[Dict[str, Dict[str, str]]]:
        """The page says the card belongs to another card type: reopen the right form (its boxes) or None."""
        return None

    @staticmethod
    def payment_failed(url: str, text: str) -> str:
        """The store's / gateway's own 'payment failed' words after the card's pay button ('' = none)."""
        return ""


# a gateway's 'payment failed' words (NOT SEEN live on OPPO / Juspay: the wording is assumed from common gateways). OPPO's
# hidden payment FAQ reads 'Transaction failed due to a lot of different reasons...': 'due to' is never a result.
CARD_FAILED_RE = re.compile(r"\b(?:payment|transaction)\s+(?:has\s+|was\s+)?(?:failed|declined|unsuccessful)\b(?!\s+due to)"
                            r"[^\n]{0,160}|\byour (?:card|bank) (?:was |has been )?declined[^\n]{0,120}", re.I)


def card_payment_failed(url: str, text: str) -> str:
    m = CARD_FAILED_RE.search(str(text or ""))
    return " ".join(m.group(0).split())[:200] if m else ""


def bank_not_offered(brand: str, bank: str, labels: List[str]) -> PaymentPageError:
    shown = ", ".join(dict.fromkeys(x for x in labels if x)) or "none could be read"
    return PaymentPageError(f"{brand} does not offer '{bank}' for Net Banking. Banks {brand} offers: {shown}. No other "
                            "bank was chosen")


# ------------------------------------------------------------------------------------------------------------------
# vivo cashier + Paytm pop-up
# ------------------------------------------------------------------------------------------------------------------
PAYTM_UPI_RE = re.compile(r"scan with any upi app", re.I)
PAYTM_BANKS_RE = re.compile(r"select your bank", re.I)
PAYTM_FEEDBACK_RE = re.compile(r"reason for cancell?ing this payment", re.I)
# the Paytm pop-up's own words that are not bank names
_PAYTM_NOT_BANKS = re.compile(r"select your bank|amount to be paid|pay securely|see all|vivo india|paytm|₹|secure|"
                              r"search|popular|all banks|net ?banking|powered|^\W*$", re.I)

# Paytm pop-up state in the CURRENT document: 'upi' (QR), 'netbanking' (bank list), 'feedback' (cancel question), ''
_PAYTM_STATE_JS = r"""const t = (document.body && document.body.innerText) || '';
if (/reason for cancell?ing this payment/i.test(t)) return 'feedback';
if (/select your bank/i.test(t) && /pay securely/i.test(t)) return 'netbanking';
if (/enter (debit|credit) card details/i.test(t) && /pay securely/i.test(t)) return 'card';
if (/scan with any upi app/i.test(t)) return 'upi';
return '';"""
# 24 Dec 2026 ~10:00 live (raw/vivo_cashier_paytm_card_popup.html, raw/vivo_paytm_card_frame.html): Paytm's card boxes are
# in iframe.ptm-card-iframe (staticpg.paytm.in/.../card.html): #cardNumber, #cardExpirationMonth (MM), #cardExpirationYear
# (YY), #cvv; a hidden #storeCard 'Save this card as per latest RBI Guidelines.' (never left ticked); errors p.ptm-msg-red
# ('Please enter valid card number', 'Invalid Expiry Date', 'Please enter valid CVV') shown when not .ptm-hidden.
_PAYTM_CARD_FRAME_JS = "return !!document.querySelector('#cardNumber') && !!document.querySelector('#cvv');"
_PAYTM_ERRORS_JS = r"""const vis = e => { const r = e.getBoundingClientRect(); const s = getComputedStyle(e);
  return r.width > 0 && r.height > 0 && s.visibility !== 'hidden' && s.display !== 'none'; };
return [...document.querySelectorAll('.ptm-msg-red, [class*=ptm-error], [class*=ptm-err], [role=alert]')]
  .filter(e => vis(e) && !e.classList.contains('ptm-hidden'))
  .map(e => (e.innerText || e.textContent || '').replace(/\s+/g, ' ').trim()).filter(Boolean);"""

# the bank names on the Paytm 'Select your Bank' pop-up: short visible leaf words inside the smallest element holding
# both 'Select your Bank' and 'Pay Securely' (the pop-up's DOM was not seen; its words were)
_PAYTM_BANKS_JS = _VIS_JS + r"""
const all = [document.body, ...document.querySelectorAll('body *')].filter(e => vis(e) && /select your bank/i.test(words(e)) && /pay securely/i.test(words(e)));
const box = all.filter(e => !all.some(o => o !== e && e.contains(o)))[0];
if (!box) return [];
const skip = new RegExp(arguments[0], 'i');
const out = [];
for (const e of box.querySelectorAll('*')) {
  if (!vis(e)) continue;
  const own = [...e.childNodes].filter(n => n.nodeType === 3).map(n => n.textContent).join(' ').replace(/\s+/g, ' ').trim();
  if (!own || own.length > 60 || skip.test(own) || out.some(x => x[0] === own)) continue;
  out.push([own, e]);
}
return out;"""


class VivoCashier(PaymentPage):
    store = "vivo"
    name = "vivo"
    POPUP_SKIP = "[class*=ptm], [id*=paytm i], [class*=paytm i]"

    @classmethod
    def recognise(cls, driver) -> bool:
        try:
            driver.switch_to.default_content()
            url = str(driver.current_url or "")
            text = str(driver.execute_script("return document.body ? document.body.innerText : ''") or "")
        except Exception:  # noqa: BLE001
            return False
        return bool(re.search(r"/cashier\b", url, re.I)) and bool(re.search(r"choose payment method", text, re.I))

    def amount(self) -> str:
        m = re.search(r"amount payable:?\s*(₹\s*[\d,]+(?:\.\d+)?)", self.body_text(), re.I)
        return m.group(1).replace(" ", "") if m else ""

    def paytm_state(self) -> str:
        """The Paytm pop-up's state, searched in the page and its frames (driver left where it was found)."""
        return in_frames(self.d, lambda d: d.execute_script(_PAYTM_STATE_JS)) or ""

    def _choose_and_pay_now(self, tile: str) -> str:
        """Press vivo's tile `tile` and 'Pay Now' (real clicks); returns the Paytm pop-up state that answered."""
        self.d.switch_to.default_content()
        el = self.wait(lambda: self.find_words([tile], self.POPUP_SKIP), 8)
        if el is None:
            raise PaymentPageError(f"vivo's payment page shows no '{tile}' choice")
        self.click(el, tile)
        self.log(f"vivo payment page: chose '{tile}'.", "ACTION")
        btn = self.wait(lambda: self.find_words(["Pay Now"], self.POPUP_SKIP), 8)
        if btn is None:
            raise PaymentPageError("vivo's payment page shows no 'Pay Now' button")
        time.sleep(0.3)
        self.click(btn, "Pay Now")
        self.log("vivo payment page: pressed 'Pay Now'; waiting for the Paytm window.", "ACTION")
        return self.wait(self.paytm_state) or ""

    def pay_upi(self, upi_id: str = "") -> Dict[str, Any]:
        state = self._choose_and_pay_now("UPI")
        if state != "upi":
            words = {"netbanking": "its bank list", "feedback": "its 'reason for cancelling' question"}.get(state, "")
            raise PaymentPageError("after UPI and 'Pay Now' vivo's Paytm window did not show the UPI QR"
                                   + (f" (it shows {words})" if words else " within the wait"))
        self.d.switch_to.default_content()
        self.log("vivo / Paytm: 'Scan with any UPI App' QR is on screen.", "SUCCESS")
        return {"qr": True, "detail": "Paytm shows 'Scan with any UPI App' with the QR"}

    def bank_choices(self) -> List[tuple]:
        """[(label, element)] on the Paytm bank pop-up (the driver must be in the pop-up's document)."""
        return self.js(_PAYTM_BANKS_JS, _PAYTM_NOT_BANKS.pattern) or []

    def pay_netbanking(self, bank: str) -> Dict[str, Any]:
        from .brand_payment import bank_match
        state = self._choose_and_pay_now("Net Banking")
        if state != "netbanking":
            words = {"upi": "the UPI QR", "feedback": "its 'reason for cancelling' question"}.get(state, "")
            raise PaymentPageError("after Net Banking and 'Pay Now' vivo's Paytm window did not show 'Select your Bank'"
                                   + (f" (it shows {words})" if words else " within the wait"))
        featured = self.bank_choices()
        labels = [x[0] for x in featured]
        label = bank_match(bank, labels)
        all_labels = list(labels)
        if label is None:
            more = self.find_words(["See all"])
            if more is not None:
                # NOT SEEN LIVE: the list behind 'See all' (read by its words like the featured tiles)
                self.click(more, "See all")
                self.log("vivo / Paytm: opened 'See all' banks.", "ACTION")
                self.wait(lambda: len(self.bank_choices()) > len(featured), 6)
                all_labels += [x[0] for x in self.bank_choices()]
                label = bank_match(bank, [x[0] for x in self.bank_choices()])
        if label is None:
            self.d.switch_to.default_content()
            raise bank_not_offered("vivo (Paytm)", bank, all_labels)
        el = next((e for lab, e in self.bank_choices() if lab == label), None)
        if el is None:
            raise PaymentPageError(f"vivo's Paytm bank '{label}' could not be found again to choose it")
        others = [e for lab, e in self.bank_choices() if lab != label]
        if not self.chosen(el):
            self.click(el, label)
        marked = self.wait(lambda: self.chosen(el), 3)
        if not marked and any(self.chosen(o) for o in others):
            raise PaymentPageError(f"vivo's Paytm window kept another bank ticked after '{label}' was pressed")
        self.log(f"vivo / Paytm: chose '{label}' for '{bank}'" + ("" if marked else
                 " (Paytm shows no 'chosen' mark the app can read: check the tick in the live view)") + ".", "ACTION")
        pay = self.wait(lambda: self.js(_VIS_JS + r"""return [...document.querySelectorAll('button, [role=button], a, div')]
            .filter(e => vis(e) && /^pay securely\b/i.test(words(e)) && words(e).length < 60)
            .sort((a, b) => words(a).length - words(b).length)[0] || null;"""), 6)
        if pay is None:
            raise PaymentPageError("vivo's Paytm window shows no 'Pay Securely' button")
        before_handles = self.handles()
        self.d.switch_to.default_content()
        before_url = str(self.d.current_url or "")
        if not self.paytm_state() == "netbanking":     # back into the pop-up's document for the click
            raise PaymentPageError("vivo's Paytm bank window closed before 'Pay Securely'")
        words = " ".join(str(pay.text or "").split()) or "Pay Securely"
        self.click(pay, words)
        self.log(f"vivo / Paytm: pressed '{words}' (real click); waiting for {label}'s page.", "ACTION")
        moved = self.wait(lambda: self.left_page(before_url, before_handles), SLOW_PAGE_WAIT)
        if not moved:
            raise PaymentPageError(f"'{words}' was pressed on vivo's Paytm window but {label}'s page did not open")
        return {"bank_label": label, "url": self.to_new_tab(moved), "button": words}


    # --- card (24 Dec 2026 ~10:00 live): tile 'Debit Card' (chosen first) / 'Credit Card' -> 'Pay Now' -> Paytm's card
    # pop-up ('Enter Debit Card details', boxes in iframe.ptm-card-iframe) -> 'Pay Securely ₹..' (top document) ---------
    card_supported = True
    payment_failed = staticmethod(lambda url, text: card_payment_failed(url, text))
    card_kind = ""              # 'debit' / 'credit' from the app's card record ('' = not recorded: vivo's default tile)
    KIND_TILES = {"debit": "Debit Card", "credit": "Credit Card"}

    def _tile_now(self) -> str:
        """The cashier's chosen card tile ('debit' / 'credit' / '')."""
        try:
            self.d.switch_to.default_content()
            words = self.js(r"""const a = document.querySelector('.method-item-content.z-active, .z-active');
                return a ? (a.innerText || '') : '';""") or ""
        except Exception:  # noqa: BLE001
            words = ""
        return "credit" if re.search(r"credit card", words, re.I) else "debit" if re.search(r"debit card", words, re.I) else ""

    def _open_card(self, kind: str) -> Dict[str, Dict[str, str]]:
        self.card_tile = kind or self._tile_now() or "debit"
        state = self._choose_and_pay_now(self.KIND_TILES[self.card_tile])
        if state != "card":
            raise PaymentPageError(f"after '{self.KIND_TILES[self.card_tile]}' and 'Pay Now' vivo's Paytm window did not "
                                   "show its card boxes")
        if not self.wait(self.form_document, 10):
            raise PaymentPageError("vivo's Paytm card boxes did not load")
        self.log(f"vivo / Paytm: card boxes open ('{self.KIND_TILES[self.card_tile]}').", "ACTION")
        return {"number": {"selector": "#cardNumber"}, "expiry_month": {"selector": "#cardExpirationMonth"},
                "expiry_year": {"selector": "#cardExpirationYear"}, "cvv": {"selector": "#cvv"}}

    def card_form(self) -> Dict[str, Dict[str, str]]:
        return self._open_card(self.card_kind if self.card_kind in self.KIND_TILES else "")

    def form_document(self) -> bool:
        return bool(in_frames(self.d, lambda d: d.execute_script(_PAYTM_CARD_FRAME_JS)))

    def card_errors(self) -> List[str]:
        out: List[str] = []
        try:
            self.d.switch_to.default_content()
            out += self.js(_PAYTM_ERRORS_JS) or []
        except Exception:  # noqa: BLE001
            pass
        if self.form_document():
            try:
                out += self.js(_PAYTM_ERRORS_JS) or []
            except Exception:  # noqa: BLE001
                pass
        return list(dict.fromkeys(out))[:6]

    def switch_card_kind(self, errs: List[str]) -> Optional[Dict[str, Dict[str, str]]]:
        """Paytm's words say the card belongs to the OTHER tile (e.g. a credit card under 'Debit Card'): close the
        pop-up (its X, then 'Skip Feedback' - both seen live), choose the other tile and open the boxes again. None when
        the words are not about the card type. NOT SEEN LIVE: Paytm's exact mismatch wording."""
        other = "credit" if getattr(self, "card_tile", "debit") == "debit" else "debit"
        said = " ".join(errs)
        if not re.search(rf"\b{other}\b", said, re.I) or not re.search(r"\bcard\b", said, re.I):
            return None
        self.d.switch_to.default_content()
        cross = self.js(_VIS_JS + r"""return [...document.querySelectorAll('[class*=ptm-cross]')].filter(vis).pop() || null;""")
        if cross is None:
            raise PaymentPageError("vivo's Paytm window has no close (X) to change the card type")
        self.click(cross, "close (X)")
        skip = self.wait(lambda: self.find_words(["Skip Feedback"]), 6)
        if skip is not None:
            self.click(skip, "Skip Feedback")
        if not self.wait(lambda: not self.paytm_state(), 8):
            raise PaymentPageError("vivo's Paytm window did not close to change the card type")
        self.d.switch_to.default_content()
        return self._open_card(other)

    def press_card_pay(self) -> Dict[str, str]:
        if not self.form_document():
            raise PaymentPageError("vivo's Paytm card boxes are gone")
        box = self.js("return document.querySelector('#storeCard');")
        if box is not None and box.is_selected():
            # owner rule: never save the card; the box is hidden and unticked when seen live
            if box.is_displayed():
                self.click(box, "Save this card")
            else:
                self.js("arguments[0].click();", box)
            if box.is_selected():
                raise PaymentPageError("vivo's Paytm 'Save this card' box could not be unticked; nothing was paid")
            self.log("vivo / Paytm: unticked 'Save this card as per latest RBI Guidelines.'", "ACTION")
        self.d.switch_to.default_content()
        pay = self.wait(lambda: self.js(_VIS_JS + r"""return [...document.querySelectorAll('.ptm-btn-wrapper button, button.ptm-custom-btn, button')]
            .find(b => vis(b) && /^pay securely\b/i.test(words(b)) && !b.disabled) || null;"""), 6)
        if pay is None:
            raise PaymentPageError("vivo's Paytm window shows no 'Pay Securely' button")
        before_url, before_handles = str(self.d.current_url or ""), self.handles()
        words = " ".join(str(pay.text or "").split()) or "Pay Securely"
        self.click(pay, words)
        self.log(f"vivo / Paytm: pressed '{words}' for the card (real click).", "ACTION")
        got = self.wait(lambda: self.left_page(before_url, before_handles), 12) or {}
        if got.get("tab"):
            self.to_new_tab(got)
        return got


# ------------------------------------------------------------------------------------------------------------------
# OPPO payment page (payment.oppo.com)
# ------------------------------------------------------------------------------------------------------------------
_OPPO_SECTION_JS = r"""const want = arguments[0].toLowerCase();
return [...document.querySelectorAll('.payment-method__list .method-item')].find(m => {
  const s = m.querySelector('.header .label span'); return s && (s.textContent || '').trim().toLowerCase() === want; }) || null;"""


class OppoPaymentPage(PaymentPage):
    store = "oppo"
    name = "OPPO"

    @classmethod
    def recognise(cls, driver) -> bool:
        try:
            driver.switch_to.default_content()
            return bool(driver.execute_script(
                "return !!document.querySelector('.payment-method__list .method-item') && "
                "/select payment method/i.test(document.body ? document.body.innerText : '')"))
        except Exception:  # noqa: BLE001
            return False

    def order_number(self) -> str:
        try:
            v = self.js("const e = document.querySelector('.order-detail .order-number .value');"
                        "return e ? (e.textContent || '').trim() : '';") or ""
        except Exception:  # noqa: BLE001
            v = ""
        return v if re.fullmatch(r"[A-Za-z0-9-]{6,40}", v) else ""

    def amount(self) -> str:
        try:
            return str(self.js("const e = document.querySelector('.order-detail__item .title .value');"
                               "return e ? (e.textContent || '').replace(/\\s+/g, '') : '';") or "")
        except Exception:  # noqa: BLE001
            return ""

    def toast(self) -> str:
        try:
            return str(self.js(_VIS_JS + r"""return [...document.querySelectorAll('.oe-toast, [role=alert], .oe-message, .error-tip, .err-tip')]
                .filter(vis).map(words).filter(Boolean).join(' | ');""") or "")
        except Exception:  # noqa: BLE001
            return ""

    def section(self, title: str):
        """Opens the accordion section `title` (real click on its header) and returns it."""
        self.d.switch_to.default_content()
        sec = self.js(_OPPO_SECTION_JS, title)
        if sec is None:
            names = self.js("return [...document.querySelectorAll('.payment-method__list .method-item .header .label span:first-child')]"
                            ".map(s => (s.textContent || '').trim());") or []
            raise PaymentPageError(f"OPPO's payment page has no '{title}' section (it lists: {', '.join(names)})")
        head = sec.find_element("css selector", ".header")
        if head.get_attribute("aria-expanded") != "true":
            self.click(head, title)
        if not self.wait(lambda: head.get_attribute("aria-expanded") == "true" and self.js(
                _VIS_JS + "return vis(arguments[0].querySelector(':scope > .content'));", sec), 8):
            raise PaymentPageError(f"OPPO's '{title}' section did not open")
        self.log(f"OPPO payment page: opened '{title}'.", "ACTION")
        return sec

    def pay_button(self, sec):
        return self.js(_VIS_JS + r"""return [...arguments[0].querySelectorAll('.payment-bar button')]
            .find(b => vis(b) && /^pay now$/i.test(words(b)) && !b.disabled) || null;""", sec)

    def _press_pay(self, sec, what: str) -> Dict[str, str]:
        btn = self.wait(lambda: self.pay_button(sec), 6)
        if btn is None:
            raise PaymentPageError(f"OPPO's {what} section shows no enabled 'Pay now'")
        before_url, before_handles = str(self.d.current_url or ""), self.handles()
        old_toast = self.toast()
        self.click(btn, "Pay now")
        self.log(f"OPPO payment page: pressed 'Pay now' for {what} (real click).", "ACTION")

        def reaction():
            moved = self.left_page(before_url, before_handles)
            if moved:
                return moved
            t = self.toast()
            return {"toast": t} if t and t != old_toast else None
        return self.wait(reaction, SLOW_PAGE_WAIT) or {}

    def pay_upi(self, upi_id: str) -> Dict[str, Any]:
        upi_id = str(upi_id or "").strip()
        if not upi_id:
            raise PaymentPageError(upi_id_required_message("OPPO"))
        if not UPI_ID_RE.fullmatch(upi_id):
            raise PaymentPageError(f"'{upi_id}' is not a UPI ID (name@bank)")
        sec = self.section("UPI")
        if re.search(r"\bscan\b|qr code", str(sec.text or ""), re.I):
            # never seen (24 Dec 2026 the section had only the UPI ID box): say so; the UPI ID way below is the built one
            self.log("OPPO's UPI section now mentions a QR / scan option (not seen before); using the UPI ID as built.",
                     "WARNING")
        box = self.js(r"""const s = arguments[0];
            return s.querySelector('.pay-upi input[placeholder="username@bank"]') || s.querySelector('.pay-upi input[type=text]');""", sec)
        if box is None:
            raise PaymentPageError("OPPO's UPI section shows no UPI ID box")
        self.click(box, "UPI ID box")
        box.clear()
        box.send_keys(upi_id)
        if str(box.get_attribute("value") or "").strip() != upi_id:
            raise PaymentPageError(f"OPPO's UPI ID box did not take '{upi_id}'")
        # the box is a combobox with @okaxis / @okhdfcbank / ... suggestions: close them so 'Pay now' is not covered
        # and no suggestion replaces the typed ID
        drop = lambda: self.js(_VIS_JS + "return vis(arguments[0].querySelector('.pay-upi .oe-select__dropdown'));", sec)
        if drop():
            from selenium.webdriver.common.keys import Keys
            box.send_keys(Keys.ESCAPE)
            if self.wait(lambda: not drop(), 2) is None:
                title = self.js("return arguments[0].querySelector('.pay-upi .vpa .title span');", sec)
                if title is not None:
                    self.click(title, "Enter your Virtual Payment Address (VPA)")
        if str(box.get_attribute("value") or "").strip() != upi_id:
            raise PaymentPageError(f"OPPO's UPI ID box changed from '{upi_id}' to '{box.get_attribute('value')}'")
        self.log(f"OPPO payment page: typed the UPI ID {upi_id}.", "ACTION")
        got = self._press_pay(sec, "UPI")
        if got.get("toast"):
            raise PaymentPageError(f"OPPO did not take the UPI ID {upi_id}: it says '{got['toast'][:200]}'")
        url = self.to_new_tab(got) if (got.get("tab") or got.get("url")) else str(self.d.current_url or "")
        return {"qr": False, "upi_id": upi_id, "url": url, "page_changed": bool(got),
                "detail": (f"OPPO sends the payment request to {upi_id}: approve it in that UPI app"
                           + ("" if got else " (OPPO's page did not change after 'Pay now'; look at the live view)"))}

    # --- card: OPPO's own boxes in 'Credit/Debit Card' (.pay-card; the EMI section has look-alike boxes) -------------
    card_supported = True
    payment_failed = staticmethod(card_payment_failed)
    CARD = ".payment-method__list .pay-card"

    def card_form(self) -> Dict[str, Dict[str, str]]:
        self._card_sec = self.section("Credit/Debit Card")
        form = {k: {"selector": f"{self.CARD} input[autocomplete='{v}']"}
                for k, v in (("number", "cc-number"), ("name", "cc-name"), ("expiry", "cc-exp"), ("cvv", "cc-csc"))}
        if not self.wait(lambda: self.js(_VIS_JS + "return vis(document.querySelector(arguments[0]));",
                                         form["number"]["selector"]), 6):
            raise PaymentPageError("OPPO's 'Credit/Debit Card' section shows no 'Card Number' box")
        return form

    def card_errors(self) -> List[str]:
        try:
            got = self.js(_VIS_JS + r"""const s = document.querySelector(arguments[0]); if (!s) return [];
                return [...s.querySelectorAll('[class*=error], [class*=err-tip], [role=alert], .oe-input__tips')]
                  .filter(vis).map(words).filter(Boolean);""", self.CARD) or []
        except Exception:  # noqa: BLE001
            got = []
        t = self.toast()
        return [x for x in list(dict.fromkeys(got)) + ([t] if t else []) if x][:6]

    def press_card_pay(self) -> Dict[str, str]:
        sec = getattr(self, "_card_sec", None) or self.section("Credit/Debit Card")
        return self._press_pay(sec, "card")

    def bank_tiles(self, sec) -> List[str]:
        return self.js(r"""return [...arguments[0].querySelectorAll('.pay-net-bank .bank-list__item .label')]
            .map(e => (e.textContent || '').trim()).filter(Boolean);""", sec) or []

    def bank_list(self, sec) -> List[str]:
        return self.js(r"""return [...arguments[0].querySelectorAll('.pay-net-bank .oe-select__dropdown li[role=option]')]
            .map(e => (e.textContent || '').replace(/\s+/g, ' ').trim()).filter(Boolean);""", sec) or []

    def pay_netbanking(self, bank: str) -> Dict[str, Any]:
        from .brand_payment import bank_match
        sec = self.section("Net Banking")
        tiles, more = self.bank_tiles(sec), self.bank_list(sec)
        label = bank_match(bank, tiles)
        if label is not None:
            tile = self.js(r"""return [...arguments[0].querySelectorAll('.pay-net-bank .bank-list__item')]
                .find(e => ((e.querySelector('.label') || {}).textContent || '').trim() === arguments[1]) || null;""", sec, label)
            if tile is None:
                raise PaymentPageError(f"OPPO's bank tile '{label}' could not be found again")
            if "active" not in str(tile.get_attribute("class") or "").split():
                self.click(tile, label)
            if not self.wait(lambda: "active" in str(tile.get_attribute("class") or "").split(), 4):
                raise PaymentPageError(f"OPPO did not mark the bank tile '{label}' as chosen")
            where = "tile"
        else:
            label = bank_match(bank, more)
            if label is None:
                raise bank_not_offered("OPPO", bank, tiles + more)
            box = self.js("return arguments[0].querySelector('.pay-net-bank .oe-select input[role=combobox]');", sec)
            if box is None:
                raise PaymentPageError("OPPO's 'Additional Bank' list could not be opened")
            open_ = lambda: self.js(_VIS_JS + "return vis(arguments[0].querySelector('.pay-net-bank .oe-select__dropdown'));", sec)
            if not open_():
                self.click(box, "Additional Bank")
            if not self.wait(open_, 5):
                raise PaymentPageError("OPPO's 'Additional Bank' list did not open")
            opt = self.js(r"""return [...arguments[0].querySelectorAll('.pay-net-bank .oe-select__dropdown li[role=option]')]
                .find(e => (e.textContent || '').replace(/\s+/g, ' ').trim() === arguments[1]) || null;""", sec, label)
            if opt is None:
                raise PaymentPageError(f"OPPO's 'Additional Bank' list has no '{label}' to press")
            self.click(opt, label)
            # NOT SEEN LIVE: what OPPO shows once an additional bank is chosen; the box's value or the option's
            # aria-selected must name it
            ok = self.wait(lambda: str(box.get_attribute("value") or "").strip() == label
                           or opt.get_attribute("aria-selected") == "true", 4)
            if not ok:
                raise PaymentPageError(f"OPPO's 'Additional Bank' box does not show '{label}' after choosing it")
            where = "Additional Bank list"
        self.log(f"OPPO payment page: chose '{label}' ({where}) for '{bank}'.", "ACTION")
        got = self._press_pay(sec, f"Net Banking ({label})")
        if got.get("toast"):
            raise PaymentPageError(f"OPPO did not go on to {label}: it says '{got['toast'][:200]}'")
        if not got:
            raise PaymentPageError(f"'Pay now' was pressed on OPPO's payment page but {label}'s page did not open")
        return {"bank_label": label, "url": self.to_new_tab(got), "button": "Pay now"}


# ------------------------------------------------------------------------------------------------------------------
# Mi payment page (www.mi.com/in/buy/payment?id=<order>&bank=juspay_in) with Juspay's iframe
# ------------------------------------------------------------------------------------------------------------------
# the Juspay frame's own document (seen live 24 Dec 2026 09:35, saved raw/mi_juspay_frame_{upi,qr,netbanking}.html):
# left menu div[role=tab] (aria-selected) 'Offers', 'Cards', 'Pay using EMI', 'UPI', 'NetBanking', 'Wallets'; header
# [role=banner] with 'Reference:' / 'Amount:' and their values; UPI -> div[role=button][aria-label='Generate QR Code'] ->
# img[aria-label='QR Code'] 'Scan QR and Pay', 'Approve payment within:'; NetBanking -> heading 'Net Banking', 'Search
# banks' box, .listView rows div[role=button][aria-labelledby=<name>] each followed by an .accordionLayout (max-height 0
# until the row is chosen) holding div[role=button][aria-label^='Proceed to Pay'].
_JUSPAY_FRAME_JS = r"""return !!document.querySelector('[role=tablist] [role=tab]') &&
  [...document.querySelectorAll('[role=tab]')].some(t => /^\s*NetBanking\s*$/i.test(t.innerText || t.textContent || ''));"""
_JUSPAY_TAB_JS = r"""return [...document.querySelectorAll('[role=tab]')].find(t =>
  ((t.innerText || t.textContent || '').replace(/\s+/g, ' ').trim().toLowerCase()) === arguments[0].toLowerCase()) || null;"""
_JUSPAY_BANNER_JS = r"""const b = document.querySelector('[role=banner]'); if (!b) return {};
const texts = [...b.querySelectorAll('.textView, article')].map(e => (e.innerText || e.textContent || '').trim()).filter(Boolean);
return {reference: texts.find(t => /^\d{8,30}$/.test(t)) || '', amount: texts.find(t => /^₹\s*[\d,]+(\.\d+)?$/.test(t)) || ''};"""
# 24 Dec 2026 15:35 live (checked by hand): every Juspay bank row pointed aria-labelledby at the SAME id ('1873'), so the
# label read 'Yes Bank' for all 61 rows; the row's own visible text is right ('HDFC Bank'). Name = the row's text.
_JUSPAY_BANKS_JS = r"""return [...document.querySelectorAll('.listView [role=button][aria-labelledby]')].map(r => {
  const own = (r.innerText || r.textContent || '').split('\n').map(x => x.trim()).filter(Boolean)[0] || '';
  const l = document.getElementById(r.getAttribute('aria-labelledby'));
  return [(own || (l && (l.innerText || l.textContent)) || '').replace(/\s+/g, ' ').trim(), r]; }).filter(x => x[0]);"""
_JUSPAY_ROW_OPEN_JS = r"""const w = arguments[0].parentElement; const a = w && w.querySelector('.accordionLayout');
const b = w && w.querySelector('[role=button][aria-label^="Proceed to Pay"]');
if (!a || !b || a.clientHeight < 10 || b.getAttribute('aria-disabled') === 'true') return null;
const r = b.getBoundingClientRect(); return r.width > 0 && r.height > 0 ? b : null;"""


class MiJuspayPage(PaymentPage):
    store = "xiaomi"
    name = "Mi"

    @classmethod
    def recognise(cls, driver) -> bool:
        try:
            driver.switch_to.default_content()
            url = str(driver.current_url or "")
            frame = driver.execute_script("return !!document.querySelector('iframe[name=HyperServices], "
                                          "iframe[src*=\"juspay\"]');")
        except Exception:  # noqa: BLE001
            return False
        return "/buy/payment" in url and bool(frame)

    def frame(self) -> bool:
        """Into Juspay's iframe (cross-origin live: switch_to.frame); False when it is not drawn yet. The frame is first
        put at the top of the screen (24 Dec 2026 live: clicks inside it were one row off while the store page was
        scrolled; with the page at the top 'NetBanking' was hit exactly)."""
        try:
            self.d.switch_to.default_content()
            self.d.execute_script("const f = document.querySelector('iframe[name=HyperServices], iframe[src*=\"juspay\"]');"
                                  " if (f) f.scrollIntoView({block: 'start'}); else window.scrollTo(0, 0);")
        except Exception:  # noqa: BLE001
            pass
        return bool(in_frames(self.d, lambda d: d.execute_script(_JUSPAY_FRAME_JS)))

    def _banner(self) -> Dict[str, str]:
        if not self.frame():
            return {}
        try:
            return self.js(_JUSPAY_BANNER_JS) or {}
        finally:
            self.d.switch_to.default_content()

    def order_number(self) -> str:
        """Mi's own order number. 24 Dec 2026 18:10 (checked by hand on Mi's My Orders, profile 1): My Orders lists
        'Order number: 5261224221100015' = the payment page's ?id=; Juspay's 'Reference' is that number + '01'
        (526122422110001501), which My Orders never shows. The id in the address first; the Reference only as a
        fallback, trimmed to the order number when it is exactly id + 2 digits."""
        try:
            self.d.switch_to.default_content()
        except Exception:  # noqa: BLE001
            pass
        m = re.search(r"[?&]id=(\d{10,24})\b", str(self.d.current_url or ""))
        if m:
            return m.group(1)
        ref = str(self._banner().get("reference") or "")
        return ref[:-2] if re.fullmatch(r"\d{12,26}", ref) and ref.endswith("01") else ref

    def amount(self) -> str:
        return str(self._banner().get("amount") or "").replace(" ", "")

    def tab(self, name: str) -> None:
        if not self.wait(self.frame, 20):
            raise PaymentPageError("Mi's Juspay payment window did not load")
        # 24 Dec 2026 16:31 live (Mi card): checked the same second the page opened, before Juspay drew its menu
        tab = self.wait(lambda: self.js(_JUSPAY_TAB_JS, name), 20)
        if tab is None:
            raise PaymentPageError(f"Mi's Juspay window shows no '{name}' choice")
        if tab.get_attribute("aria-selected") != "true":
            self.click(tab, name)
        def selected():  # looked up again each time: Juspay may re-draw its menu after a press (24 Dec 2026)
            t = self.js(_JUSPAY_TAB_JS, name)
            return t is not None and t.get_attribute("aria-selected") == "true"
        if not self.wait(selected, 6):
            # 24 Dec 2026 live: the click landed on the next row ('Wallets'); press the right one once more
            other = self.js("return (([...document.querySelectorAll('[role=tab]')].find(t => "
                            "t.getAttribute('aria-selected') === 'true') || {}).innerText || '').trim();")
            self.log(f"Mi payment page (Juspay): '{other or 'another choice'}' opened instead of '{name}'; pressing "
                     f"'{name}' again.", "WARNING")
            tab = self.js(_JUSPAY_TAB_JS, name) or tab
            self.click(tab, name)
            if not self.wait(selected, 10):
                raise PaymentPageError(f"Mi's Juspay window did not open '{name}'"
                                       + (f" ('{other}' is open)" if other else ""))
        self.log(f"Mi payment page (Juspay): opened '{name}'.", "ACTION")

    # --- card: Juspay's 'Cards' (open first; boxes in the same frame, no name box; 'Proceed to Pay' grey until valid) -
    card_supported = True
    payment_failed = staticmethod(card_payment_failed)
    _CARD_PROCEED_JS = _VIS_JS + r"""return [...document.querySelectorAll('[role=button][aria-label^="Proceed to Pay"]')]
        .find(b => { if (!vis(b)) return false; const r = b.getBoundingClientRect();
          const top = document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2);
          return !!top && (top === b || b.contains(top)); }) || null;"""

    def form_document(self) -> bool:
        return self.frame()

    def card_form(self) -> Dict[str, Dict[str, str]]:
        self.tab("Cards")
        form = {"number": {"selector": "input[testid='edt_card_number'], input[name='cc-number']"},
                "expiry": {"selector": "input[testid='edt_expiry_date'], input[name='cc-exp']"},
                "cvv": {"selector": "input[testid='edt_cvv'], input[name='cc-csc']"}}
        if not self.wait(lambda: self.js(_VIS_JS + "return vis(document.querySelector(arguments[0]));",
                                         form["number"]["selector"]), 8):
            raise PaymentPageError("Mi's Juspay 'Cards' shows no 'Enter Card Number' box")
        return form

    def card_errors(self) -> List[str]:
        try:
            return self.js(_VIS_JS + r"""return [...document.querySelectorAll('[role=alert]')].filter(vis).map(words)
                .filter(Boolean);""") or []
        except Exception:  # noqa: BLE001
            return []

    def press_card_pay(self) -> Dict[str, str]:
        btn = self.wait(lambda: (lambda b: b if b is not None and b.get_attribute("aria-disabled") != "true" else None)(
            self.js(self._CARD_PROCEED_JS)), 8)
        if btn is None:
            raise PaymentPageError("Mi's Juspay kept 'Proceed to Pay' grey after the card was entered (the card "
                                   "details were not accepted)")
        before_handles = self.handles()
        self.d.switch_to.default_content()
        before_url = str(self.d.current_url or "")
        self.frame()
        self.click(btn, "Proceed to Pay")
        self.log("Mi / Juspay: pressed 'Proceed to Pay' for the card (real click).", "ACTION")
        got = self.wait(lambda: self.left_page(before_url, before_handles), 12) or {}
        if got.get("tab"):
            self.to_new_tab(got)
        return got

    def pay_upi(self, upi_id: str = "") -> Dict[str, Any]:
        self.tab("UPI")
        gen = self.wait(lambda: self.js(_VIS_JS + r"""const b = document.querySelector('[role=button][aria-label="Generate QR Code"]');
            return b && vis(b) && b.getAttribute('aria-disabled') !== 'true' ? b : null;"""), 8)
        if gen is None:
            raise PaymentPageError("Mi's Juspay UPI section shows no 'Generate QR Code' button")
        self.click(gen, "Generate QR Code")
        self.log("Mi payment page (Juspay): pressed 'Generate QR Code'.", "ACTION")
        qr = self.wait(lambda: self.js(_VIS_JS + r"""const q = document.querySelector('img[aria-label="QR Code"]');
            if (!q || !vis(q)) return null; const r = q.getBoundingClientRect();
            return r.width >= 90 && (q.getAttribute('src') || '').length > 20 ? q : null;"""))
        if qr is None:
            raise PaymentPageError("after 'Generate QR Code' Mi's Juspay window did not show the UPI QR")
        timer = re.search(r"approve payment within:?\s*(\d{1,2}:\d{2})", self.body_text(), re.I)
        self.d.switch_to.default_content()
        self.log("Mi / Juspay: 'Scan QR and Pay' QR is on screen.", "SUCCESS")
        return {"qr": True, "expiry": timer.group(1) if timer else "",
                "detail": "Juspay shows 'Scan QR and Pay' with the QR" + (f" (approve within {timer.group(1)})"
                                                                           if timer else "")}

    def pay_netbanking(self, bank: str) -> Dict[str, Any]:
        from .brand_payment import bank_match
        self.tab("NetBanking")
        rows = self.wait(lambda: self.js(_JUSPAY_BANKS_JS), 8) or []
        labels = [x[0] for x in rows]
        label = bank_match(bank, labels)
        if label is None:
            self.d.switch_to.default_content()
            raise bank_not_offered("Mi (Juspay)", bank, labels)
        row = next(e for lab, e in rows if lab == label)
        # the list scrolls inside the frame; the 'Search banks' box is never typed in (only a UPI ID is ever typed)
        self.click(row, label)

        def opened():
            # 24 Dec 2026 14:58 live: Juspay re-draws the bank list when a bank is chosen, so the row pressed is gone
            # ('stale element'); 'HDFC Bank' was chosen and 'Proceed to Pay' shown, but the check kept reading the
            # old row. Look the bank up again by its name on every check.
            fresh = next((e for lab, e in (self.js(_JUSPAY_BANKS_JS) or []) if lab == label), None)
            return self.js(_JUSPAY_ROW_OPEN_JS, fresh) if fresh is not None else None
        proceed = self.wait(opened, 12)
        if proceed is None:
            raise PaymentPageError(f"Mi's Juspay window did not open 'Proceed to Pay' under '{label}'")
        self.log(f"Mi / Juspay: chose '{label}' for '{bank}'.", "ACTION")
        before_handles = self.handles()
        self.d.switch_to.default_content()
        before_url = str(self.d.current_url or "")
        if not self.frame():
            raise PaymentPageError("Mi's Juspay window closed before 'Proceed to Pay'")
        self.click(proceed, "Proceed to Pay")
        self.log(f"Mi / Juspay: pressed 'Proceed to Pay' (real click); waiting for {label}'s page.", "ACTION")
        moved = self.wait(lambda: self.left_page(before_url, before_handles), SLOW_PAGE_WAIT)
        if not moved:
            raise PaymentPageError(f"'Proceed to Pay' was pressed on Mi's Juspay window but {label}'s page did not open")
        return {"bank_label": label, "url": self.to_new_tab(moved), "button": "Proceed to Pay"}


PAGES = {"vivo": [VivoCashier], "oppo": [OppoPaymentPage], "xiaomi": [MiJuspayPage]}


def recognise(store: str, driver, engine, brand_name: str = "", seconds: float = 20.0) -> Optional[PaymentPage]:
    """The payment page the app knows for this store, once it is drawn (None = not recognised within `seconds`)."""
    kinds = PAGES.get(str(store or "").lower(), [])
    if not kinds:
        return None
    end = time.time() + seconds
    while True:
        if hasattr(engine, "raise_if_cancelled"):
            engine.raise_if_cancelled()
        for cls in kinds:
            if cls.recognise(driver):
                return cls(driver, engine, brand_name)
        if time.time() >= end:
            return None
        time.sleep(0.4)


def page_identity(driver) -> str:
    """'<address>' (title '<title>') of the page now shown, for a clear failure on an unknown payment page."""
    try:
        driver.switch_to.default_content()
    except Exception:  # noqa: BLE001
        pass
    try:
        url = str(driver.current_url or "")
    except Exception:  # noqa: BLE001
        url = "?"
    try:
        title = " ".join(str(driver.title or "").split())[:120]
    except Exception:  # noqa: BLE001
        title = ""
    return f"{url[:200]} (title '{title}')"
