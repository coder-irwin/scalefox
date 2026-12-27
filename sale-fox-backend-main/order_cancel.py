"""Cancel a placed order on the store, from the dashboard (Orders page -> Cancel order -> Confirm).

Uses the order's own logged-in browser profile (background browser, no OTP). Every step is checked on the
store's page; the Orders row only says "Cancelled" / "Cancellation requested" when the store shows it.

Flows (recorded live 6 Dec 2026):
- Flipkart: order_details -> "Cancel" -> dialog "Cancel Order" -> reason (select) + comment -> CONTINUE ->
  refund mode -> REQUEST CANCELLATION -> order page shows "Cancelled". (Run end to end on OD339341159126302100.)
- Amazon: progress-tracker/package/preship/cancel-items?orderID=… -> tick the item(s) -> reason ->
  "Request cancellation" -> Amazon confirms the request. (Run end to end on 5 orders, 9 Dec 2026.)
- JioMart and Croma: see _cancel_jiomart / _cancel_croma (both run end to end by hand on 9 Dec 2026).
"""

from __future__ import annotations

import logging
import re
import threading
import time
from datetime import datetime
from typing import Any, Dict

logger = logging.getLogger("order-cancel")
_jobs: Dict[str, Dict[str, Any]] = {}
_lock = threading.Lock()
SUPPORTED = {"Flipkart", "Amazon", "JioMart", "Croma", "Reliance Digital"}
# 19 Dec 2026 (brand-store orders): not built - the store's own cancel flow has not been seen (never guessed)
NOT_SUPPORTED_WHY = {
    "Samsung": " Cancel it on Samsung (https://shop.samsung.com/in/mypage/orders: Order ID + email / phone + OTP); an "
               "unpaid UPI order lapses by itself when it is not paid.",
    "Apple": " Cancel it on apple.com/in (Your Orders).",
}
ENGINE_KEYS = {"Reliance Digital": "reliance"}  # store name on the Orders row -> engine key
COMMENT = "Cancelled from our ordering dashboard."


# Reliance Digital cancel dialog (seen live 17 Dec 2026): tick every item of the multi-select, pick 'No longer needed'
# (else the first reason) in the single-select, write the comment. Returns what was done.
_RD_DIALOG_JS = r"""const comment = arguments[0], m = document.querySelector('.cancel-modal'); if (!m) return 'no dialog';
const out = [];
const multi = m.querySelector('.multi-select-wrapper'), single = m.querySelector('.single-select-wrapper');
if (multi) { const t = multi.querySelector('.selected'); if (t) t.click();
  const items = [...multi.querySelectorAll('.option')]; items.forEach(o => o.click()); out.push('items:' + items.length); }
if (single) { const t = single.querySelector('.selected'); if (t) t.click();
  const opts = [...single.querySelectorAll('.option')];
  const pick = opts.find(o => /no longer needed/i.test(o.innerText || '')) || opts[0];
  if (pick) { pick.click(); out.push('reason:' + (pick.innerText || '').trim()); } }
const ta = m.querySelector('textarea');
if (ta) { Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, 'value').set.call(ta, comment);
  ta.dispatchEvent(new Event('input', {bubbles: true})); }
out.push('confirm-next'); return out.join(' ');"""


def jobs() -> Dict[str, Dict[str, Any]]:
    with _lock:
        return {k: dict(v) for k, v in _jobs.items()}


def _set(order_id: str, **fields) -> None:
    with _lock:
        _jobs.setdefault(order_id, {}).update(fields, updated_at=datetime.now().strftime("%H:%M:%S"))


def _visible(driver, xpath):
    from selenium.webdriver.common.by import By
    try:
        return [e for e in driver.find_elements(By.XPATH, xpath) if e.is_displayed()]
    except Exception:
        return []


def _body(driver) -> str:
    from selenium.webdriver.common.by import By
    return driver.find_element(By.TAG_NAME, "body").text


def _wait_for(probe, seconds: float):
    """Call probe() every 0.5 s until it returns something truthy (returned) or the time is up (None)."""
    end = time.time() + seconds
    while time.time() < end:
        try:
            found = probe()
            if found:
                return found
        except Exception:
            pass
        time.sleep(0.5)
    return None


def jiomart_shipment_state(text: str) -> str:
    """'cancelled' / 'active' / '' for ONE JioMart shipment page (17 Dec 2026 22:52 live: JM6B23D11901F1D48FE4 was
    recorded 'Cancelled (verified on JioMart)' at 18:25 while JioMart still showed 'Arriving by Dec 21' with 'Cancel
    Order'; the old check took any line starting 'Cancelled' anywhere on the page). Only this shipment's status block
    (above 'Items in this order') counts, and an order that still offers 'Cancel Order' is never cancelled."""
    lines = [l.strip() for l in (text or "").split("\n") if l.strip()]
    if any(l == "Cancel Order" for l in lines):
        return "active"
    top = lines[:next((i for i, l in enumerate(lines) if l.startswith("Items in this order")), len(lines))]
    if any(re.match(r"^Cancell?ed\b", l) for l in top):
        return "cancelled"
    if any(re.match(r"^(Arriving|Ordered|Under Process|Shipped|Out For Delivery|Order Confirmed)\b", l) for l in top):
        return "active"
    return ""


def order_card(text: str, order_id: str, id_pattern: str) -> str:
    """The text of ONE order's card on a My Orders page: from its order id up to the next order id (17 Dec 2026: a
    fixed 300 characters after the id could run into the NEXT card and read that order's 'Cancelled')."""
    i = (text or "").find(order_id)
    if i < 0:
        return ""
    rest = text[i + len(order_id):]
    nxt = re.search(id_pattern, rest)
    return text[i:i + len(order_id) + (nxt.start() if nxt else min(len(rest), 600))]


CROMA_ID = r"\b(?:EC|SOA)[A-Z0-9]{8,}"
RELIANCE_ID = r"\bRD[0-9A-F]{14,}"


def _cancel_jiomart(driver, order_id: str) -> str:
    """JioMart (done live 9 Dec 2026): My Orders -> the shipment whose detail shows this 'Order ID' -> 'Cancel Order'
    -> reason 'No longer needed' (radio name=cancelReason) -> 'Confirm' -> the shipment shows 'Cancelled'."""
    import re
    from selenium.webdriver.common.by import By
    driver.get("https://www.jiomart.com/profile/orders")
    links = _wait_for(lambda: driver.execute_script(
        "return [...new Set([...document.querySelectorAll(\"a[href*='/profile/orders/shipment/']\")].map(a => a.href))]"), 20) or []
    for href in links[:15]:
        old = re.search(r"/shipment/([0-9]{15,20}[A-Z])-\d+$", href)
        if old and old.group(1) != order_id:
            continue
        driver.get(href)
        text = _wait_for(lambda: (_body(driver) if "Order ID" in _body(driver) else ""), 15) or ""
        found = re.search(r"Order ID\s*\n?\s*([A-Z0-9]{10,30})", text)
        if not found or found.group(1) != order_id:
            continue
        if jiomart_shipment_state(_body(driver)) == "cancelled":
            return "Cancelled"
        btn = _wait_for(lambda: [b for b in driver.find_elements(By.TAG_NAME, "button")
                                 if b.is_displayed() and b.text.strip() == "Cancel Order"], 10)
        if not btn:
            raise RuntimeError("JioMart shows no 'Cancel Order' for this order (already packed or shipped?).")
        driver.execute_script("arguments[0].scrollIntoView({block:'center'})", btn[0])
        btn[0].click()
        radios = _wait_for(lambda: driver.find_elements(By.CSS_SELECTOR, "input[type=radio][name=cancelReason]"), 10)
        if not radios:
            raise RuntimeError("JioMart's cancellation reasons did not open.")
        labels = driver.execute_script("return arguments[0].map(r => (r.closest('label') || r.parentElement).innerText.trim())", radios)
        pick = next((i for i, t in enumerate(labels) if "No longer needed" in t), len(radios) - 1)
        driver.execute_script("arguments[0].click()", radios[pick])
        conf = _wait_for(lambda: [b for b in driver.find_elements(By.TAG_NAME, "button") if b.is_displayed() and b.text.strip() == "Confirm"], 10)
        if not conf:
            raise RuntimeError("JioMart's 'Confirm' button was not found.")
        conf[0].click()
        time.sleep(5)
        driver.get(href)
        if _wait_for(lambda: "Order ID" in _body(driver) and jiomart_shipment_state(_body(driver)) == "cancelled", 20):
            return "Cancelled"
        raise RuntimeError("JioMart did not show this order as cancelled after the request (it may still offer 'Cancel "
                           "Order'). Check the order on JioMart.")
    raise RuntimeError(f"Order {order_id} was not found on this JioMart profile's My Orders.")


def _cancel_croma(driver, order_id: str) -> str:
    """Croma (done live 9 Dec 2026): My Orders -> this order's 'Track Order' -> 'Cancel Order' -> reason 'Product no
    longer required' -> 'Cancel Product' (#raise-request; Croma's mini-cart can cover it, so it is clicked directly)
    -> My Orders shows 'Cancelled on …' and 'Refund Initiated'."""
    from selenium.webdriver.common.by import By

    def card_text():
        return order_card(_body(driver), order_id, CROMA_ID)

    driver.get("https://www.croma.com/my-account/orders")
    if not _wait_for(card_text, 20):
        raise RuntimeError(f"Order {order_id} was not found on this Croma profile's My Orders.")
    if "Cancelled" in card_text():
        return "Cancelled"
    track = driver.execute_script("""const id = arguments[0];
      const leaf = [...document.querySelectorAll('*')].find(e => e.childElementCount === 0 && (e.innerText || '').trim() === id);
      let n = leaf; for (let i = 0; i < 8 && n; i++) {
        const t = [...n.querySelectorAll('a,button,span')].find(x => (x.innerText || '').trim() === 'Track Order');
        if (t) return t; n = n.parentElement; }
      return null;""", order_id)
    if track is None:
        raise RuntimeError("Croma shows no 'Track Order' for this order (cannot open its cancel page).")
    driver.execute_script("arguments[0].click()", track)
    cancel_link = _wait_for(lambda: driver.execute_script(
        "return [...document.querySelectorAll('a,button,span')].find(e => (e.innerText || '').trim() === 'Cancel Order') || null"), 15)
    if cancel_link is None:
        raise RuntimeError("Croma shows no 'Cancel Order' for this order (already shipped?).")
    driver.execute_script("arguments[0].click()", cancel_link)
    if not _wait_for(lambda: order_id in _body(driver) and "Cancel Product" in _body(driver), 15):
        raise RuntimeError("Croma's cancel page did not open for this order.")
    radio = driver.execute_script("""return [...document.querySelectorAll('input[type=radio]')].find(i =>
        /Product no longer required/.test((i.closest('label') || i.parentElement).innerText)) || null""")
    if radio is None:
        raise RuntimeError("Croma's cancellation reasons were not found.")
    driver.execute_script("arguments[0].click()", radio)
    button = driver.find_element(By.ID, "raise-request")
    if button.text.strip() != "Cancel Product":
        raise RuntimeError("Croma's 'Cancel Product' button was not found.")
    driver.execute_script("arguments[0].scrollIntoView({block:'center'}); arguments[0].click();", button)
    time.sleep(6)
    driver.get("https://www.croma.com/my-account/orders")
    if _wait_for(lambda: "Cancelled" in card_text(), 20):
        return "Cancelled"
    raise RuntimeError("Croma did not show 'Cancelled' after the request. Check the order on Croma.")


RELIANCE_ORDERS = "https://www.reliancedigital.in/c/order/tracking?orderTab=10&oldOrderTab=1"
_RD_CONTROL_JS = r"""const re = new RegExp(arguments[0], 'i');
  return [...document.querySelectorAll('a, button, span, div, li')].find(e => e.offsetParent && e.children.length <= 1
    && re.test((e.innerText || '').trim())) || null;"""


def _cancel_reliance(driver, order_id: str) -> str:
    """Reliance Digital (built 17 Dec 2026 without a live order to look at: every step names what it did not find, so a
    first real cancel tells exactly where Reliance's page differs). My Orders (Recent, then Past) -> the order's own
    page -> 'Cancel Order' -> a reason, if asked -> confirm -> My Orders shows 'Cancelled'."""
    def card_text():
        return order_card(_body(driver), order_id, RELIANCE_ID)

    def open_my_orders() -> bool:
        """My Orders with this order's card on screen (Recent first, then the Past / Pending tabs)."""
        driver.get(RELIANCE_ORDERS)
        if _wait_for(card_text, 20):
            return True
        for tab in ("Past Orders", "Pending/Failed Orders"):
            el = driver.execute_script(_RD_CONTROL_JS, f"^{tab}$")
            if el is not None:
                driver.execute_script("arguments[0].click()", el)
                if _wait_for(card_text, 10):
                    return True
        return False

    if not open_my_orders():
        raise RuntimeError(f"Order {order_id} was not found on this Reliance Digital profile's My Orders.")
    if re.search(r"\bCancelled\b", card_text()):
        return "Cancelled"
    link = driver.execute_script("""const id = arguments[0];
      return [...document.querySelectorAll('a[href]')].find(a => (a.getAttribute('href') || '').includes(id)) || null;""", order_id)
    if link is not None:
        driver.execute_script("arguments[0].click()", link)
        time.sleep(3)
    else:
        # 17 Dec 2026 18:51 live (first real Reliance order, RD6B23E09A0ED4C27F05): the card has a 'View Details' button
        # (no link with the order id); it opens /c/order/details?shipmentId=<id>-01&orderId=<id>, where 'Cancel Order' is.
        details = driver.execute_script("""const id = arguments[0];
          const card = [...document.querySelectorAll('div, li, section')].filter(e => (e.innerText || '').includes(id)
            && /view details/i.test(e.innerText || '')).sort((a, b) => a.innerText.length - b.innerText.length)[0];
          return card ? [...card.querySelectorAll('button, a, [role=button], div, span')].find(e => e.childElementCount === 0
            && /^view details$/i.test((e.innerText || '').trim())) || null : null;""", order_id)
        if details is not None:
            driver.execute_script("arguments[0].click()", details)
            time.sleep(3)
        if order_id not in (driver.current_url or ""):
            driver.get(f"https://www.reliancedigital.in/c/order/details?shipmentId={order_id}-01&orderId={order_id}")
            time.sleep(4)
    cancel_btn = _wait_for(lambda: driver.execute_script(_RD_CONTROL_JS, r"^cancel( order| item)?$"), 15)
    if cancel_btn is None:
        raise RuntimeError("Reliance Digital shows no 'Cancel Order' for this order (already shipped, or the page differs).")
    driver.execute_script("arguments[0].scrollIntoView({block:'center'}); arguments[0].click();", cancel_btn)
    time.sleep(2)
    # 17 Dec 2026 18:58 live (RD6B23E09A0ED4C27F05): Reliance's 'Cancel Order' dialog (.cancel-modal) has a multi-select
    # of the items and a single-select of reasons (custom dropdowns, not <select>), a comment box, and 'Confirm'
    # (disabled until both are chosen) next to its own 'Cancel', which only closes the dialog.
    if driver.execute_script("return !!document.querySelector('.cancel-modal')"):
        done = driver.execute_script(_RD_DIALOG_JS, COMMENT)
        if not done or "confirm" not in str(done):
            raise RuntimeError(f"Reliance Digital's cancel dialog could not be filled ({done}); nothing was cancelled.")
        confirm = None
        for _ in range(20):
            confirm = driver.execute_script("""return [...document.querySelectorAll('.cancel-modal button')].find(b =>
              /^confirm$/i.test((b.innerText || '').trim()) && !b.disabled) || null""")
            if confirm is not None:
                break
            time.sleep(0.5)
        if confirm is None:
            raise RuntimeError("Reliance Digital's cancel dialog kept 'Confirm' disabled after the item and reason were "
                               "chosen; nothing was cancelled.")
        driver.execute_script("arguments[0].click();", confirm)
        time.sleep(5)
        if open_my_orders() and _wait_for(lambda: re.search(r"\bCancell(ed|ation requested)\b", card_text()), 20):
            return "Cancelled" if "Cancelled" in card_text() else "Cancellation requested"
        raise RuntimeError("Reliance Digital did not show 'Cancelled' after the request. Check the order on Reliance Digital.")
    reason = driver.execute_script("""return [...document.querySelectorAll('input[type=radio]')].find(i => i.offsetParent) || null""")
    if reason is not None:
        driver.execute_script("arguments[0].click()", reason)
    else:
        sel = driver.execute_script("return [...document.querySelectorAll('select')].find(s => s.offsetParent && s.options.length > 1) || null")
        if sel is not None:
            driver.execute_script("const s=arguments[0]; s.selectedIndex=1; s.dispatchEvent(new Event('change',{bubbles:true}));", sel)
    def find_confirm():
        # the dialog's own button first; the 'Cancel Order' that opened it must not be clicked again
        for pattern in (r"^(yes,? cancel( order)?|confirm( cancellation)?|submit|proceed)$", r"^cancel( order)?$"):
            el = driver.execute_script("""const re = new RegExp(arguments[0], 'i'); const skip = arguments[1];
              return [...document.querySelectorAll('a, button, span, div, li')].find(e => e !== skip && e.offsetParent
                && e.children.length <= 1 && re.test((e.innerText || '').trim())) || null;""", pattern, cancel_btn)
            if el is not None:
                return el
        return None
    confirm = _wait_for(find_confirm, 10)
    if confirm is None:
        raise RuntimeError("Reliance Digital's cancel confirmation button was not found; nothing was cancelled.")
    driver.execute_script("arguments[0].scrollIntoView({block:'center'}); arguments[0].click();", confirm)
    time.sleep(5)
    if open_my_orders() and _wait_for(lambda: re.search(r"\bCancell(ed|ation requested)\b", card_text()), 20):
        return "Cancelled" if "Cancelled" in card_text() else "Cancellation requested"
    raise RuntimeError("Reliance Digital did not show 'Cancelled' after the request. Check the order on Reliance Digital.")


CANCELLERS = {}  # filled below: store -> function(driver, order_id) -> "Cancelled" / "Cancellation requested"


FK_BASE = "https://www.flipkart.com"
_FK_UNIT_STATUS_JS = r"""const t = (document.body ? document.body.innerText : '');
  const cut = t.search(/Cancellation & Returns|Rate & Review|Send Order Details/i);
  const main = cut > 0 ? t.slice(0, cut) : t;
  if (/seller policy|cancelled by the seller|cancell?ed as per seller/i.test(main)) return 'Cancelled by the seller';
  if (/\b(Cancelled(,| Today| on)|was cancell?ed|has been cancell?ed)/i.test(main)) return 'Cancelled';
  if (/Cancellation (requested|in progress)/i.test(main)) return 'Cancellation requested';
  return '';"""

SELLER = "Cancelled by the seller"


def _flipkart_unit_links(driver, order_id: str):
    """16 Dec 2026 (live): Flipkart now redirects order_details?order_id=<id> to My Orders; each phone (unit) of an
    order has its own link (order_id + item_id + unit_id). Returns [(href, card text)] for this order only."""
    for _ in range(20):
        links = driver.execute_script("""const id = arguments[0];
          return [...document.querySelectorAll('a[href*="order_details"]')].filter(a => (a.getAttribute('href') || '').includes('order_id=' + id))
            .map(a => [a.getAttribute('href'), (a.innerText || '').replace(/\\n/g, ' | ')]);""", order_id) or []
        if links:
            return links
        time.sleep(1)
    return []


def _fk_button(driver, label: str):
    return driver.execute_script("""const want = arguments[0].toLowerCase();
      return [...document.querySelectorAll('button,a,div,span')].filter(e => e.offsetWidth && (e.innerText || '').trim().toLowerCase() === want)
        .sort((a, b) => (a.tagName === 'BUTTON' ? 0 : 1) - (b.tagName === 'BUTTON' ? 0 : 1))[0] || null;""", label)


def _fk_mouse_click(driver, element) -> None:
    """A real mouse click (16 Dec 2026, live: Flipkart's 'Cancel' on the order page ignored element.click())."""
    from selenium.webdriver.common.action_chains import ActionChains
    driver.execute_script("arguments[0].scrollIntoView({block: 'center'});", element)
    time.sleep(0.4)
    try:
        ActionChains(driver).move_to_element(element).click().perform()
    except Exception:  # noqa: BLE001
        driver.execute_script("arguments[0].click();", element)


def _cancel_flipkart_unit(driver, href: str) -> str:
    """Cancel ONE phone of a Flipkart order on its own page (steps seen live 16 Dec 2026, by eye):
    'Cancel' -> (price warning 'Do you still want to cancel?' -> 'Cancel Order') -> EASY CANCELLATION (reason in a hidden
    <select>, required comment) -> CONTINUE -> REFUND MODES -> REQUEST CANCELLATION; then the same phone's page must show
    'Cancelled'. Buttons are clicked with the element's own click (a mouse event on CONTINUE did not register)."""
    url = href if href.startswith("http") else FK_BASE + href
    driver.get(url)
    cancel = None
    for _ in range(40):  # the order page renders its Cancel link late (seen 6 Dec: missed after a fixed 5 s)
        time.sleep(0.5)
        state = driver.execute_script(_FK_UNIT_STATUS_JS)
        if state in ("Cancelled", SELLER):
            return state
        cancel = _fk_button(driver, "Cancel")
        if cancel is not None:
            break
    if cancel is None:
        raise RuntimeError("Flipkart shows no Cancel option for this phone (already shipped or cancelled?).")
    _fk_mouse_click(driver, cancel)  # Cancel needs a real mouse click; CONTINUE / REQUEST CANCELLATION need element.click()
    form = None
    for _ in range(30):  # either the price warning or straight to the cancellation form
        time.sleep(0.5)
        warn = _fk_button(driver, "Cancel Order")
        if warn is not None:
            _fk_mouse_click(driver, warn)
            time.sleep(2)
        form = driver.execute_script("return document.querySelector('select') && document.querySelector('textarea') ? true : null;")
        if form:
            break
    if not form:
        raise RuntimeError("Flipkart's cancellation reason form did not open.")
    picked = driver.execute_script("""const s = document.querySelector('select');
      const o = [...s.options].find(o => /not listed here/i.test(o.text)) || [...s.options].find(o => o.index > 0);
      if (!o) return '';
      Object.getOwnPropertyDescriptor(HTMLSelectElement.prototype, 'value').set.call(s, o.value);
      s.dispatchEvent(new Event('change', {bubbles: true}));
      const t = document.querySelector('textarea');
      Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, 'value').set.call(t, arguments[0]);
      t.dispatchEvent(new Event('input', {bubbles: true}));
      return o.text;""", COMMENT)
    if not picked:
        raise RuntimeError("Flipkart's cancellation reason list is empty.")
    req = None
    for _ in range(20):
        time.sleep(0.5)
        cont = _fk_button(driver, "CONTINUE")
        if cont is not None:
            driver.execute_script("arguments[0].click();", cont)
        time.sleep(1.5)
        req = _fk_button(driver, "REQUEST CANCELLATION")
        if req is not None:
            break
    if req is None:
        # 16 Dec 2026 (OD339427551175712100, by eye): the seller had cancelled the phone while the form was open, so the
        # last button never came. Read the phone's page once more before calling it a failure.
        driver.get(url)
        time.sleep(3)
        state = driver.execute_script(_FK_UNIT_STATUS_JS)
        if state in ("Cancelled", SELLER):
            return state
        raise RuntimeError("Flipkart's REQUEST CANCELLATION button was not found.")
    driver.execute_script("arguments[0].click();", req)
    time.sleep(6)
    driver.get(url)  # the same phone's page again: the answer is read there, nowhere else
    for _ in range(20):
        time.sleep(1)
        state = driver.execute_script(_FK_UNIT_STATUS_JS)
        if state:
            return state
    raise RuntimeError("Flipkart did not show 'Cancelled' on this phone's page after the request. Check it on Flipkart.")


def _cancel_flipkart(driver, order_id: str) -> str:
    """16 Dec 2026 (owner's test, checked by eye): the old check read 'cancelled' anywhere on the page - after
    Flipkart's redirect to My Orders that matched OTHER orders and reported a false 'verified'. Now every phone (unit)
    of this order is opened on its own page, cancelled there if still placed, and checked on that page."""
    driver.get(f"{FK_BASE}/account/orders")
    links = _flipkart_unit_links(driver, order_id)
    if not links:
        raise RuntimeError(f"Order {order_id} was not found on this Flipkart account's My Orders. Nothing was changed.")
    results = []
    for href, card in links:
        if re.search(r"seller policy", card, re.I):
            results.append(SELLER)
            continue
        if re.search(r"\bCancelled\b", card):
            results.append("Cancelled")
            continue
        results.append(_cancel_flipkart_unit(driver, href))
    if results and all(r == SELLER for r in results):
        return SELLER
    if all(r in ("Cancelled", SELLER) for r in results):
        return "Cancelled"
    if all(r in ("Cancelled", "Cancellation requested") for r in results):
        return "Cancellation requested"
    raise RuntimeError(f"Flipkart did not confirm the cancellation of every phone of {order_id}: {results}.")


def _cancel_amazon(driver, order_id: str) -> str:
    """Cancel items page (verified live 6 Dec 2026): item tick boxes (styled, the <input> itself is hidden),
    'Select a cancellation reason' <select> (the header's search-category <select> must NOT be used),
    'Request cancellation'."""
    from selenium.webdriver.common.by import By
    from selenium.webdriver.support.ui import Select
    driver.get(f"https://www.amazon.in/progress-tracker/package/preship/cancel-items?orderID={order_id}")
    reason_xpath = "//select[option[@value='ORDER_WAS_CREATED_BY_MISTAKE'] or option[contains(., 'cancellation reason')]]"
    for _ in range(20):
        time.sleep(0.5)
        if driver.find_elements(By.XPATH, reason_xpath):
            break
    else:
        raise RuntimeError("Amazon's cancel page did not open (order may be shipped already: use Return instead).")
    boxes = driver.find_elements(By.XPATH, "//input[@type='checkbox']")  # only the item boxes on this page
    for box in boxes:
        if not box.is_selected():
            driver.execute_script("arguments[0].click();", box)
    time.sleep(1)
    if not boxes or not all(b.is_selected() for b in boxes):
        raise RuntimeError("Could not tick the item(s) on Amazon's cancel page.")
    select = Select(driver.find_element(By.XPATH, reason_xpath))
    values = [o.get_attribute("value") for o in select.options]
    select.select_by_value("ORDER_WAS_CREATED_BY_MISTAKE" if "ORDER_WAS_CREATED_BY_MISTAKE" in values else "OTHER_REASON")
    time.sleep(1)
    if not select.first_selected_option.get_attribute("value"):
        raise RuntimeError("Could not choose a cancellation reason on Amazon.")
    req = [b for b in _visible(driver, "//button | //input[@type='submit']")
           if (b.text or b.get_attribute("value") or "").strip().lower() == "request cancellation"]
    if not req:
        raise RuntimeError("Amazon's 'Request cancellation' button was not found.")
    req[0].click()
    time.sleep(6)
    text = _body(driver).lower()
    if any(k in text for k in ("has been cancelled", "have been cancelled", "cancelled successfully", "items cancelled", "cancellation successful")):
        return "Cancelled"
    if any(k in text for k in ("attempting to cancel", "cancellation request", "request received", "requested cancellation", "request to cancel")):
        return "Cancellation requested"
    raise RuntimeError("Amazon did not confirm the cancellation request. Check Your Orders.")


CANCELLERS.update({"Flipkart": _cancel_flipkart, "Amazon": _cancel_amazon, "JioMart": _cancel_jiomart, "Croma": _cancel_croma,
                   "Reliance Digital": _cancel_reliance})


def cancel(row: Dict[str, str]) -> None:
    """Background job: cancel one logged order and update its Orders row."""
    from order_log import update_order
    from unified_automation import ACTIVE_RUN_STATUSES, get_engine
    import order_tracking

    store, order_id = row.get("store", ""), row.get("order_id", "")
    _set(order_id, state="running", message=f"Cancelling {order_id} on {store}…")
    try:
        engine = get_engine(ENGINE_KEYS.get(store, store.lower()))
        with engine.lock:
            if engine.state.get("status") in ACTIVE_RUN_STATUSES:
                raise RuntimeError(f"A {store} checkout is running; try again when it has finished.")
        result = None
        for attempt in range(2):  # one automatic retry (9 Dec 2026: 2 of 4 Flipkart cancels and a dropped browser
            try:                  # session failed once and succeeded on the second try)
                driver = engine.launch_browser(int(row.get("account") or 1))
                result = CANCELLERS[store](driver, order_id)
                break
            except Exception as exc:  # noqa: BLE001
                if attempt == 1 or "not found on this" in str(exc) or "shows no" in str(exc):
                    raise
                if _driver_gone(exc):
                    # 16 Dec 2026 (2 of 4 cancels): the profile's Chrome had just been closed by the run that placed the
                    # order; re-attaching to the dead session failed the same way. Open a fresh window instead.
                    with engine.lock:
                        gone, engine.driver = engine.driver, None
                        engine.driver_account = None
                    if gone is not None:  # 28 Dec 2026: stop the dead session's chromedriver (it leaked before)
                        _stop_service(gone)
                _set(order_id, state="running", message=f"Retrying once after: {str(exc).splitlines()[0][:120]}")
                time.sleep(3)
        seller = result == SELLER
        update_order(row["recorded_at"], store, {
            # a request is not a cancellation: the row says "Cancelled" only when the store says so
            # (tracking promotes "Cancellation requested" to "Cancelled" once My Orders shows it)
            "status": "Cancelled" if result in ("Cancelled", SELLER) else "Cancellation requested",
            "status_title": result,
            "details": (row.get("details", "") + (
                f" | {store} had already cancelled this order (seller policy), seen on "
                f"{datetime.now().strftime('%d %b %H:%M')}; nothing was requested from the dashboard." if seller else
                f" | {result} from the dashboard on {datetime.now().strftime('%d %b %H:%M')} (verified on {store}).")).strip(" |"),
        })
        _set(order_id, state="done", message=(f"{store} had already cancelled this order (seller policy); nothing to cancel."
                                              if seller else f"{result} on {store} (verified on the store's page)."))
        try:  # the tracking column shows the cancellation at once, not only after the next scheduled check
            order_tracking.note_stage(order_id, store, row.get("account"),
                                      "Cancelled" if result in ("Cancelled", SELLER) else "Cancellation requested",
                                      f"{result} (seen on {store} by the dashboard's cancel)", verify=True)
            # 17 Dec 2026 22:52: a 'verified' JioMart cancel was wrong for 4 hours and nobody was told. The store's own
            # My Orders is read again 2 and 30 minutes later; an order still active there is flagged.
            order_tracking.check_later([order_id], delays=(120, 1800))
        except Exception:  # noqa: BLE001
            pass
        try:
            order_tracking.refresh()
        except Exception:  # noqa: BLE001
            pass
    except Exception as exc:  # noqa: BLE001
        logger.exception("Cancel failed")
        _set(order_id, state="error", message=str(exc).split("\nStacktrace:")[0][:300])


def _stop_service(driver) -> None:
    """Stop a dead session's chromedriver process (chrome_session.stop_service; never raises)."""
    try:
        import chrome_session
        chrome_session.stop_service(driver)
    except Exception:  # noqa: BLE001
        pass


def _driver_gone(exc: BaseException) -> bool:
    """True when Selenium lost the Chrome window (closed, or its devtools port is gone)."""
    text = str(exc).lower()
    return any(k in text for k in ("httpconnectionpool", "max retries exceeded", "chrome not reachable", "no such window",
                                   "invalid session id", "connection refused", "web view not found"))


def start(row: Dict[str, str]) -> Dict[str, Any]:
    if row.get("store") not in SUPPORTED:
        extra = NOT_SUPPORTED_WHY.get(str(row.get("store") or ""), "")
        raise ValueError(f"Cancelling from the dashboard is not available for {row.get('store')} yet.{extra}")
    if not row.get("order_id"):
        raise ValueError("This row has no Order ID, so there is nothing to cancel.")
    if row.get("status") == "Cancelled":
        raise ValueError("This order is already cancelled.")
    if jobs().get(row["order_id"], {}).get("state") == "running":
        raise RuntimeError("A cancellation is already running for this order.")
    threading.Thread(target=cancel, args=(dict(row),), daemon=True).start()
    _set(row["order_id"], state="running", message="Starting…")
    return {"status": "started", "order_id": row["order_id"]}
