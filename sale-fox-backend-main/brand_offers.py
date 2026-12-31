"""Bank offers of the five brand stores, read live from each store's own product-page answer (31 Dec 2026, owner: PRD
3.1 "Get the available bank offers from the selected platforms"). Seen live on 31 Dec 2026 (see the notes per store);
nothing is estimated. Offers come back in price_breakdown's shape {type, bank, card, discount, text[, no_saving, why]}.

  Samsung  GET p1-smi-api-cdn.shop.samsung.com/tokocommercewebservices/v2/in/products/<code>/offers?fields=SIMPLE_INFO
           (code without the country suffix 'INS', as the product page asks it). benefits[]: "Instant Bank Discount -
           ₹17000 instant discount on all leading banks' Credit Cards Full Payment", "Samsung Axis Bank Credit Card -
           Extra 10%* cashback ... as per card limits", "First Purchase Benefit". Plain request OK.
  vivo     the product page asks GET /in/api/product/payment/info?skuId=..&salePrice=.. when "Instant Discount" is opened;
           a copy of that request (plain or from the page) answers "common.msg.systemError", so the vivo tab keeps a copy
           of the page's own answer. data[type 0].bankList[]: HDFC Bank / State Bank of India / Axis Bank, Credit Card +
           Banks EMI, discountAmount 5300 (the panel: "The final discount amount is subject to the final display of the
           payment page").
  OPPO     POST opsg-gateway-in.oppo.com/v2/api/rest/mall/product/detail/fetch {productCode}: data.prices[<skuCode>]
           .discountBankList[] {bankName, offerDiscounts[{discount, type INSTANT, minTxnAmount, supportMethods}]}
           (Federal / Yes / HDFC / IDFC First / SBI / Kotak / Axis: ₹5,400 on ₹8,000+). Plain request OK.
  Xiaomi   mi.com product and /buy/ pages show no bank offer (only Snapmint EMI, Exchange, Mi Points).
  Apple    apple.com/in buy page shows no bank offer (EMI only).
"""
from __future__ import annotations

import html as _html
import json
import logging
import re
import time
from typing import Any, Dict, List, Optional, Tuple

import requests

logger = logging.getLogger("brand-offers")
UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) "
      "Chrome/131.0.0.0 Safari/537.36")
NO_OFFERS = {"xiaomi": "mi.com shows no bank offer on its product page (only EMI, Exchange and Mi Points).",
             "apple": "Apple's buy page shows no bank offer (EMI only)."}


def _text(value: Any) -> str:
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", _html.unescape(str(value or "")))).strip()


# ------------------------------------------------------------------------------------------------------- Samsung
def samsung_code(url: str, listing: Optional[Dict[str, Any]] = None) -> str:
    code = str((listing or {}).get("sku") or "")
    if not code:
        m = re.search(r"(sm-[a-z0-9]+)/?$", str(url or "").lower().rstrip("/"))
        code = m.group(1).upper() if m else ""
    return re.sub(r"INS$", "", code.upper())


def samsung_offers(url: str, listing: Optional[Dict[str, Any]] = None) -> Tuple[List[Dict[str, Any]], str]:
    code = samsung_code(url, listing)
    if not re.fullmatch(r"[A-Z0-9-]{6,}", code):
        return [], "The Samsung model code of this listing is not known, so its offers could not be read."
    r = requests.get(f"https://p1-smi-api-cdn.shop.samsung.com/tokocommercewebservices/v2/in/products/{code}/offers",
                     params={"fields": "SIMPLE_INFO"}, timeout=15,
                     headers={"User-Agent": UA, "Accept": "application/json", "Origin": "https://www.samsung.com",
                              "Referer": "https://www.samsung.com/"})
    if r.status_code != 200:
        return [], f"Samsung's offer service answered HTTP {r.status_code}."
    offers = []
    for b in r.json().get("benefits") or []:
        title, body = _text(b.get("title")), _text(b.get("description") or b.get("offerText"))
        words = body if body.lower().startswith(title.lower()) else f"{title}: {body}".strip(": ")
        low = words.lower()
        if not title or re.search(r"gst invoice|video demonstration|live demo", low) or b.get("type") == "INSTALLMENT":
            continue
        if "instant" in low and "bank" in low:
            amt = re.search(r"₹\s*([\d,]+)\s*instant discount", words, re.I) or re.search(r"₹\s*([\d,]+)", words)
            card = "Credit Card (full payment)" if re.search(r"credit card", low) and "full payment" in low else \
                "Credit Card" if "credit card" in low else None
            offers.append({"type": "Bank offer", "bank": "All leading banks" if "all leading banks" in low else None,
                           "card": card, "discount": f"₹{amt.group(1)}" if amt else "", "text": words[:260]})
        elif "cashback" in low and "bank" in low:
            bank = re.match(r"(Samsung [A-Za-z]+ Bank|[A-Z][A-Za-z]+ Bank)", title)
            offers.append({"type": "Cashback", "bank": bank.group(1) if bank else None, "card": "Credit Card",
                           "discount": "", "text": words[:260], "no_saving": True,
                           "why": "cashback limited per card type (Samsung's card limits): not counted"})
        elif re.search(r"first purchase|first-time", low):
            offers.append({"type": "Store offer", "bank": None, "card": None, "discount": "", "text": words[:260],
                           "no_saving": True, "why": "first purchase on Samsung.com only: not counted"})
    return offers, ""


# ---------------------------------------------------------------------------------------------------------- OPPO
def oppo_offers(url: str, listing: Optional[Dict[str, Any]] = None) -> Tuple[List[Dict[str, Any]], str]:
    m = re.search(r"\.P\.(P\d{6,})", str(url or ""))
    if not m:
        return [], "The OPPO product code is not in this link, so its offers could not be read."
    r = requests.post("https://opsg-gateway-in.oppo.com/v2/api/rest/mall/product/detail/fetch",
                      json={"productCode": m.group(1), "storeViewCode": "in", "configModule": 3, "settleChannel": 3},
                      headers={"User-Agent": UA, "Content-Type": "application/json", "Origin": "https://www.oppo.com",
                               "Referer": "https://www.oppo.com/"}, timeout=20)
    if r.status_code != 200:
        return [], f"OPPO's product service answered HTTP {r.status_code}."
    prices = ((r.json().get("data") or {}).get("prices")) or {}
    code = str((listing or {}).get("sku_code") or "")
    entry = prices.get(code) if code else None
    if entry is None and prices:
        entry = next((v for v in prices.values() if isinstance(v, dict) and v.get("discountBankList")), None)
    offers, seen = [], set()
    for b in (entry or {}).get("discountBankList") or []:
        for od in b.get("offerDiscounts") or []:
            methods = ", ".join(str(x) for x in od.get("supportMethods") or [])
            card = ("Credit / Debit Card" if "CC,DC" in methods else "Credit Card" if "CC" in methods else
                    "Debit Card" if "DC" in methods else methods) + (" or Credit Card EMI" if "EMI" in methods else "")
            amount, minimum = od.get("discount") or od.get("maxDiscount"), od.get("minTxnAmount")
            key = (b.get("bankName"), card, amount)
            if not amount or key in seen:
                continue
            seen.add(key)
            offers.append({"type": "Bank offer", "bank": str(b.get("bankName") or ""), "card": card,
                           "discount": f"₹{float(amount):,.0f}",
                           "text": f"₹{float(amount):,.0f} instant discount with {b.get('bankName')} ({card})"
                                   + (f" on orders of ₹{float(minimum):,.0f} or more" if minimum else "")})
    return offers, "" if entry is not None else "OPPO's product service had no offers for this variant."


# ---------------------------------------------------------------------------------------------------------- vivo
_VIVO_HOOK = r"""(() => { if (window.__sfxVivo) return; window.__sfxVivo = true; window.__sfxPay = null;
  const keep = (u, t) => { try { if (/\/api\/product\/payment\/info/.test(u)) window.__sfxPay = t; } catch (e) {} };
  const oo = XMLHttpRequest.prototype.open, os = XMLHttpRequest.prototype.send;
  XMLHttpRequest.prototype.open = function (m, u) { this.__u = String(u); return oo.apply(this, arguments); };
  XMLHttpRequest.prototype.send = function (b) { this.addEventListener('load', () => keep(this.__u, String(this.responseText || ''))); return os.apply(this, arguments); };
  const of = window.fetch; window.fetch = async function (i, init) { const r = await of.apply(this, arguments);
    try { const u = typeof i === 'string' ? i : (i && i.url) || ''; if (/\/api\/product\/payment\/info/.test(u)) r.clone().text().then(t => keep(u, t)); } catch (e) {}
    return r; };
})();"""

_VIVO_OPEN_JS = r"""const e = [...document.querySelectorAll('*')].filter(x => x.offsetWidth && x.childElementCount <= 2
  && /^Instant Discount$/i.test((x.innerText || '').trim())).pop();
if (!e) return false; let n = e;
for (let i = 0; i < 4 && n.parentElement; i++) { n = n.parentElement; if (/bank cards|₹/i.test(n.innerText || '')) break; }
n.click(); return true;"""


def vivo_offers(url: str, listing: Optional[Dict[str, Any]] = None) -> Tuple[List[Dict[str, Any]], str]:
    import store_reader
    with store_reader.profile_tab("vivo", "vivo offer check", log=logger.info) as driver:
        try:
            driver.execute_cdp_cmd("Page.addScriptToEvaluateOnNewDocument", {"source": _VIVO_HOOK})
        except Exception:  # noqa: BLE001
            pass
        try:
            driver.get(url)
        except Exception:  # noqa: BLE001
            pass
        raw, clicked = None, False
        for _ in range(40):
            time.sleep(0.5)
            if not clicked:
                try:
                    clicked = bool(driver.execute_script(_VIVO_OPEN_JS))
                except Exception:  # noqa: BLE001
                    clicked = False
                continue
            raw = driver.execute_script("return window.__sfxPay || null")
            if raw:
                break
    if not clicked:
        return [], "vivo's page shows no 'Instant Discount' offer for this product."
    try:
        data = json.loads(raw).get("data") if raw else None
    except ValueError:
        data = None
    if data is None:
        return [], "vivo's page did not show its bank offers in time."
    offers = []
    for blk in data or []:
        if blk.get("type") != 0:  # type 1 = No Cost EMI banks (no price cut)
            continue
        for b in blk.get("bankList") or []:
            ms = b.get("payMethodInfoList") or []
            amount = max((m.get("discountAmount") or 0 for m in ms), default=0)
            if not amount:
                continue
            methods = sorted({str(m.get("paymentMethod")) for m in ms if m.get("discountAmount")})
            offers.append({"type": "Bank offer", "bank": str(b.get("bankName") or ""), "card": " / ".join(methods),
                           "discount": f"₹{float(amount):,.0f}",
                           "text": f"₹{float(amount):,.0f} instant discount with {b.get('bankName')} ({', '.join(methods)}); "
                                   "vivo: the final discount amount is subject to the final display of the payment page"})
    return offers, ""


READERS = {"samsung": samsung_offers, "oppo": oppo_offers, "vivo": vivo_offers}


def read(store: str, url: str, listing: Optional[Dict[str, Any]] = None) -> Tuple[List[Dict[str, Any]], str, str]:
    """(offers, note, source) for a brand store."""
    if store in NO_OFFERS:
        return [], NO_OFFERS[store], f"live {store} page (checked 31 Dec 2026)"
    offers, note = READERS[store](url, listing)
    source = {"samsung": "Samsung's own offer service", "oppo": "OPPO's own product service",
              "vivo": "vivo's product page (vivo browser profile)"}[store]
    return offers, note or ("" if offers else "No bank offers shown for this product."), source
