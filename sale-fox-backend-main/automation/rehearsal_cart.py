"""Test only (rehearsal) runs put the item in the store's cart: put the cart back as it was (28 Dec 2026).

Seen live on the test install (H15, 28 Dec 2026 02:14-02:21): Amazon's new Buy Now ('Secure checkout') and Flipkart's
Buy now both leave the bought item in the account's cart; after Test-only runs the owner's carts went 2 -> 3 (Amazon)
and 4 -> 5 (Flipkart) and nothing said so.

Rules (owner's carts are shared with real shopping):
  * the cart is read BEFORE the item is added (snapshot) and again after the run;
  * only the ONE line of the tested product is removed, and only when it was NOT in the cart before and its
    quantity is exactly what the test added; every other line is never touched;
  * when that cannot be proven (the product was already in the cart, the cart could not be read, another quantity),
    nothing is removed and the run says plainly that the item stays;
  * read-only otherwise: no checkout control is pressed (the run is still inside the final-step guard).
"""
from __future__ import annotations

import re
import time
from typing import Any, Callable, Dict, Optional

AMAZON_CART = "https://www.amazon.in/gp/cart/view.html"
FLIPKART_CART = "https://www.flipkart.com/viewcart"

# Amazon: the ACTIVE cart's rows (never 'Saved for later'), keyed by ASIN, with the line quantity.
_AMAZON_LINES_JS = r"""
const root = document.querySelector('#sc-active-cart') || document.querySelector('#activeCartViewForm');
if (!root) return /your amazon cart is empty/i.test((document.body && document.body.innerText) || '') ? {} : null;
const out = {};
for (const e of root.querySelectorAll('[data-asin]')) {
  const asin = e.getAttribute('data-asin');
  if (!asin || (asin in out) || e.closest('#sc-saved-cart')) continue;
  if (!e.querySelector("input[name^='submit.delete'], [data-feature-id='item-delete-button'], input[name='quantityBox'], [data-a-selector='value'], select[name='quantity']")) continue;
  let q = parseInt(e.getAttribute('data-quantity') || '', 10);
  if (!(q > 0)) { const s = e.querySelector("select[name='quantity']"); if (s) q = parseInt(s.value, 10); }
  if (!(q > 0)) { const b = e.querySelector("input[name='quantityBox']"); if (b) q = parseInt(b.value, 10); }
  if (!(q > 0)) { const v = e.querySelector("[data-a-selector='value']"); if (v) q = parseInt((v.innerText || '').trim(), 10); }
  out[asin] = q > 0 ? q : 1;
}
return out;
"""

_AMAZON_DELETE_JS = r"""
const root = document.querySelector('#sc-active-cart') || document.querySelector('#activeCartViewForm');
if (!root) return null;
const row = [...root.querySelectorAll('[data-asin]')].find(e => e.getAttribute('data-asin') === arguments[0]
  && !e.closest('#sc-saved-cart') && e.querySelector("input[name^='submit.delete'], [data-feature-id='item-delete-button'] input, input[value='Delete'], [aria-label^='Delete']"));
if (!row) return null;
return [...row.querySelectorAll("input[value='Delete'], [data-feature-id='item-delete-button'] input, input[name^='submit.delete'], [aria-label^='Delete']")]
  .find(c => c.offsetWidth || c.offsetHeight) || null;
"""

# Flipkart: rows found from their own 'Save for later' control (seen live 28 Dec 2026 03:05 on the real cart: the row
# is plain divs, no product link; its text holds "Qty: N" and the product title line). Keyed by title in Python.
_FK_ROWS = r"""
const rows = [...document.querySelectorAll('*')].filter(e => e.offsetParent && e.childElementCount === 0 &&
    /^save for later$/i.test((e.innerText || '').trim())).map(btn => {
  let row = btn;
  for (let i = 0; i < 12 && row; i++) { row = row.parentElement; if (row && /Qty:?\s*\d/i.test(row.innerText || '') && (row.innerText || '').length > 60) break; }
  return row;
}).filter(Boolean);
"""
_FLIPKART_LINES_JS = _FK_ROWS + r"""
if (!rows.length && !/your cart is empty|missing cart items|flipkart \(0\)/i.test((document.body && document.body.innerText) || '')) return null;
return rows.map(row => { const t = row.innerText || ''; const m = t.match(/Qty:?\s*(\d+)/i);
  return {text: t.slice(0, 600), qty: m ? parseInt(m[1], 10) : 1}; });
"""
_FLIPKART_REMOVE_JS = _FK_ROWS + r"""
const row = rows[arguments[0]];
if (!row) return null;
return [...row.querySelectorAll('*')].find(e => e.offsetParent && e.childElementCount === 0 && /^remove$/i.test((e.innerText || '').trim())) || null;
"""


def _norm(text: str) -> str:
    return " ".join(re.findall(r"[a-z0-9]+", str(text or "").lower()))


def _fk_row_key(text: str, want: str) -> str:
    """'name:<product>' when the row is the tested product (its title line, or every word of it as whole words), else
    'row:<title>' for the owner's other lines."""
    lines = [l.strip() for l in str(text or "").split("\n") if l.strip()]
    if want:
        wanted = set(want.split())
        # the title line itself (exactly, or the same words in another order); never "every word somewhere in the row":
        # "... Konnect A" in the owner's cart must not count as the tested "... Konnect"
        if any(_norm(l) == want or set(_norm(l).split()) == wanted for l in lines):
            return "name:" + want
    title = next((l for l in lines if len(l) > 15 and not re.match(r"(?i)(qty|₹|delivery|deliver to)", l)),
                 lines[0] if lines else "")
    return "row:" + _norm(title)[:80]


# The 'Remove Item - Are you sure...?' confirmation: its own 'Remove' (not the row's).
_FLIPKART_CONFIRM_JS = r"""
const row = arguments[0];
const inRow = e => !!row && row.isConnected && row.contains(e);
return [...document.querySelectorAll('*')].find(e => {
  if (!(e.offsetParent && e.childElementCount === 0 && /^remove$/i.test((e.innerText || '').trim())) || inRow(e)) return false;
  let n = e;
  for (let i = 0; i < 6 && n; i++, n = n.parentElement) {
    const t = n.innerText || '';
    if (t.length > 400 || /save for later/i.test(t)) return false;  // reached a cart row / the page: not the dialog
    if (/are you sure|remove item/i.test(t)) return true;
  }
  return false; }) || null;
"""


def product_key(store: str, product_url: str, product_name: str = "") -> str:
    """The cart's key for the product: Amazon ASIN; Flipkart 'name:<title words>' (its cart rows carry no product
    link). '' when unknown."""
    url = str(product_url or "")
    if store == "amazon":
        m = re.search(r"/(?:dp|gp/product|gp/aw/d)/([A-Z0-9]{10})", url, re.I)
        return m.group(1).upper() if m else ""
    if store == "flipkart":
        return ("name:" + _norm(product_name)) if _norm(product_name) else ""
    return ""


def _read(driver, store: str, sleep: Callable[[float], None], key: str = "") -> Optional[Dict[str, int]]:
    url, js = (AMAZON_CART, _AMAZON_LINES_JS) if store == "amazon" else (FLIPKART_CART, _FLIPKART_LINES_JS)
    driver.get(url)
    lines = None
    for _ in range(8):
        sleep(1.0)
        try:
            lines = driver.execute_script(js)
        except Exception:  # noqa: BLE001
            lines = None
        if lines is not None:
            break
    if lines is None:
        return None
    if store == "flipkart":
        want = key[5:] if key.startswith("name:") else ""
        out: Dict[str, int] = {}
        for row in lines:
            k = _fk_row_key(row.get("text", ""), want)
            out[k] = out.get(k, 0) + int(row.get("qty") or 1)
        return out
    return {str(k): int(v) for k, v in dict(lines).items()}


def _fk_hits(driver, key: str) -> int:
    """How many Flipkart cart rows are the tested product right now (-1 = unreadable)."""
    try:
        rows = driver.execute_script(_FLIPKART_LINES_JS)
    except Exception:  # noqa: BLE001
        return -1
    if rows is None:
        return -1
    want = key[5:] if key.startswith("name:") else ""
    return sum(1 for r in rows if _fk_row_key(r.get("text", ""), want) == key)


def _fk_row_index(driver, key: str) -> Optional[int]:
    """Index of the ONE Flipkart cart row of the tested product (None when there is not exactly one)."""
    rows = driver.execute_script(_FLIPKART_LINES_JS) or []
    want = key[5:] if key.startswith("name:") else ""
    hits = [i for i, r in enumerate(rows) if _fk_row_key(r.get("text", ""), want) == key]
    return hits[0] if len(hits) == 1 else None


def snapshot(driver, store: str, product_url: str, sleep: Callable[[float], None] = time.sleep,
             product_name: str = "") -> Dict[str, Any]:
    """Read the cart before the test adds the item. {ok, key, lines: {key: qty}}; ok False = unreadable."""
    key = product_key(store, product_url, product_name)
    if store not in ("amazon", "flipkart") or not key:
        return {"ok": False, "key": key, "lines": {}}
    try:
        lines = _read(driver, store, sleep, key)
    except Exception:  # noqa: BLE001
        lines = None
    return {"ok": lines is not None, "key": key, "lines": lines or {}}


def restore(driver, engine, store: str, product_name: str, quantity: int, before: Dict[str, Any],
            sleep: Callable[[float], None] = time.sleep) -> str:
    """After a Test-only run: remove the one cart line the test added, if (and only if) it is provably the test's.
    Logs and returns what happened: 'removed' / 'kept: <why>' / 'unchanged'. Never raises."""
    name = {"amazon": "Amazon", "flipkart": "Flipkart"}.get(store, store)
    title = (product_name or "the test item")[:70]

    def say(msg: str, level: str = "INFO") -> None:
        try:
            engine.log(msg, level)
        except Exception:  # noqa: BLE001
            pass

    try:
        key = (before or {}).get("key") or ""
        if not (before or {}).get("ok") or not key:
            say(f"Test only: the {name} cart could not be read before the test, so '{title}' (if the store put it in "
                "the cart) stays there; remove it in the store's cart if you do not want it.", "WARNING")
            return "kept: cart not read before"
        after = _read(driver, store, sleep, key)
        if after is None:
            say(f"Test only: the {name} cart did not load after the test; '{title}' may still be in it.", "WARNING")
            return "kept: cart not read after"
        had, has = int(before["lines"].get(key, 0)), int(after.get(key, 0))
        if has == had:
            if after != before["lines"]:
                say(f"Test only: the {name} cart changed during the test, but no line could be matched to '{title}' with "
                    "certainty, so nothing was removed. Check the cart.", "WARNING")
                return "kept: line not recognised"
            say(f"Test only: the {name} cart is as it was before the test (nothing to remove).", "INFO")
            return "unchanged"
        others_same = {k: v for k, v in after.items() if k != key} == {k: v for k, v in before["lines"].items() if k != key}
        if had or has != int(quantity) or not others_same:
            why = ("it was already in your cart before the test" if had else
                   f"the cart line holds {has}, not the {quantity} the test added" if has != int(quantity) else
                   "other cart lines changed meanwhile")
            say(f"Test only: '{title}' stays in your {name} cart ({why}); nothing was removed. Check the cart "
                "if you do not want it.", "WARNING")
            return f"kept: {why}"
        if store == "amazon":
            control = driver.execute_script(_AMAZON_DELETE_JS, key)
            if control is None:
                say(f"Test only: '{title}' stays in your Amazon cart (its Delete control was not found).", "WARNING")
                return "kept: no delete control"
            driver.execute_script("arguments[0].scrollIntoView({block: 'center'});", control)
            try:
                control.click()
            except Exception:  # noqa: BLE001
                driver.execute_script("arguments[0].click();", control)
        else:
            index = _fk_row_index(driver, key)
            control = driver.execute_script(_FLIPKART_REMOVE_JS, index) if index is not None else None
            if control is None:
                say(f"Test only: '{title}' stays in your Flipkart cart (its Remove control was not found).", "WARNING")
                return "kept: no remove control"
            row = driver.execute_script("return arguments[0].parentElement;", control)
            driver.execute_script("arguments[0].scrollIntoView({block: 'center'});", control)
            try:
                control.click()
            except Exception:  # noqa: BLE001
                driver.execute_script("arguments[0].click();", control)
            confirm = None
            for _ in range(6):
                sleep(0.5)
                # 28 Dec 2026 live: the cart redraws after 'Remove' (the row element goes stale); look again without it
                try:
                    confirm = driver.execute_script(_FLIPKART_CONFIRM_JS, row)
                except Exception:  # noqa: BLE001
                    row = None
                    try:
                        confirm = driver.execute_script(_FLIPKART_CONFIRM_JS, None)
                    except Exception:  # noqa: BLE001
                        confirm = None
                if confirm is not None:
                    break
                if _fk_hits(driver, key) == 0:
                    break  # removed straight away, no 'Are you sure?' dialog
            if confirm is not None:
                try:
                    confirm.click()
                except Exception:  # noqa: BLE001
                    driver.execute_script("arguments[0].click();", confirm)
        sleep(2.0)
        check = _read(driver, store, sleep, key)
        if check is not None and key not in check and {k: v for k, v in check.items()} == \
                {k: v for k, v in before["lines"].items() if k != key}:
            left = len(check)
            say(f"Test only: removed '{title}' that the test put in the {name} cart; nothing else in the cart was "
                f"touched" + (f" ({left} other item(s) still there)." if left else "."), "SUCCESS")
            return "removed"
        say(f"Test only: tried to remove '{title}' from the {name} cart but the cart does not show it gone; check the "
            "cart.", "WARNING")
        return "kept: not confirmed gone"
    except Exception as exc:  # noqa: BLE001
        say(f"Test only: the {name} cart was not restored ({str(exc).splitlines()[0][:100]}); '{title}' may still be "
            "in it.", "WARNING")
        return "kept: error"
