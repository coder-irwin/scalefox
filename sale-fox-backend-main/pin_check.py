"""Delivery to a PIN, checked during the search (31 Dec 2026, owner: "while scraping the user can add the pincode ...
so that we have an idea in starting that that item is available or not").

Every check below is the store's OWN check, the same request its product page makes, seen live on 31 Dec 2026 with a
PIN the store serves (110058) and PINs it does not (194101 Leh, 744101 Port Blair). Nothing is guessed:
  JioMart   POST /api/service/application/catalog/v1.0/products/sizes/price (x-location-detail PIN header):
            is_serviceable / delivery_promise, or "Product is not serviceable at given locality"
  Croma     POST api.croma.com/inventory/oms/v2/tms/details-pwa/ (home delivery line): a deliveryDate, or
            unavailableLines (page: "Not Available for your pincode")
  Samsung   GET p1-smi-api-cdn.shop.samsung.com/.../postal-code-check/getDeliveryTat: isServiceable
            (page: "Sorry, this product is currently not available at your pin code.")
  Flipkart  POST flipkart.com/api/3/product/serviceability: listingSummary.available / serviceable / deliveryDate
  vivo      GET shop.vivo.com/in/api/region/pin/detail: success 1 + estimatedArrivalTime, or
            "Sorry, this item can not be delivered to the current pincode"
  OPPO      POST opsg-gateway-in.oppo.com/.../mall/product/retail/store/fetch: deliveryOnlineSupport + eta, or no
            products for the PIN (page: "Please input valid pincode")
  Amazon    the session's "Deliver to" is set to the PIN (amazon_scraper.amazon_set_location), then each product
            page says "In stock" + its delivery line, or "Currently unavailable."
  Reliance  inside the Reliance browser tab of the search (reliance_scraper: articles-v2), set by the scraper itself
  Xiaomi, Apple: no PIN check before checkout (mi.com: "2-5 days FREE delivery" only; apple.com/in: "Delivery details
            for your area will be shown in Checkout.") -> said as "not checked", never guessed.

Result on each product: product["pin_check"] = {"pin", "status", "words", "store"} with status
  "delivers" | "no_delivery" | "out_of_stock" | "unknown"
and, for no_delivery / out_of_stock, in_stock False (the dashboard then offers no Order button and never shows it as
the lowest price). "unknown" changes nothing else: the store did not answer in time, or has no check.
"""
from __future__ import annotations

import re
import time
from concurrent.futures import ThreadPoolExecutor, wait
from datetime import datetime, timezone, timedelta
from typing import Any, Callable, Dict, List, Optional, Tuple

import requests

STORE_NAMES = {"amazon": "Amazon", "flipkart": "Flipkart", "jiomart": "JioMart", "reliance": "Reliance Digital",
               "croma": "Croma", "samsung": "Samsung", "vivo": "vivo", "oppo": "OPPO", "xiaomi": "Xiaomi",
               "apple": "Apple"}
NO_CHECK = {"xiaomi": "mi.com shows delivery only at checkout",
            "apple": "Apple shows delivery details only in checkout"}
BUDGET_S = 15.0          # whole check per store; results not answered by then stay "unknown"
MAX_ITEMS = 24           # results checked per store (the ones shown first)
AMAZON_MAX_ITEMS = 10    # Amazon: one product page per item
UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) "
      "Chrome/131.0.0.0 Safari/537.36")
IST = timezone(timedelta(hours=5, minutes=30))

Verdict = Tuple[str, str]  # (status, words)


def _store_module(slug: str, name: str):
    """The scraper module scraper_registry loaded for this store (module '_unified_scraper_<slug>'): the SAME copy the
    search used (Amazon's location state lives in it). Plain import only when it was not loaded that way (tests)."""
    import importlib
    import sys
    return sys.modules.get(f"_unified_scraper_{slug}") or importlib.import_module(name)


def enabled() -> bool:
    """On unless SCALEFOX_SEARCH_PIN_CHECK=0 (tests_support turns it off: unit tests never contact a store)."""
    import os
    return str(os.environ.get("SCALEFOX_SEARCH_PIN_CHECK", "1")).strip().lower() not in ("0", "false", "off", "no")


def valid_pin(pin: Any) -> str:
    pin = re.sub(r"\D", "", str(pin or ""))
    return pin if len(pin) == 6 and pin[0] != "0" else ""


def _day(dt: datetime) -> str:
    return f"{dt.day} {dt.strftime('%b')}"


def _iso_day(value: Any) -> str:
    """'2027-01-06T06:29:00Z' -> '6 Jan' (IST)."""
    try:
        dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        return _day(dt.astimezone(IST) if dt.tzinfo else dt)
    except (TypeError, ValueError):
        return ""


def _ms_day(value: Any) -> str:
    try:
        return _day(datetime.fromtimestamp(int(value) / 1000, IST))
    except (TypeError, ValueError, OSError):
        return ""


def apply(product: Dict[str, Any], slug: str, pin: str, status: str, words: str = "") -> None:
    """Write one verdict onto a product (the same shape for every store)."""
    store = STORE_NAMES.get(slug, slug)
    words = re.sub(r"\s+", " ", str(words or "")).strip()[:160]
    product["pin_check"] = {"pin": pin, "status": status, "words": words, "store": store}
    if status == "delivers":
        product["delivery"] = f"Delivers to {pin}" + (f": {words}" if words else "")
    elif status == "no_delivery":
        product["in_stock"] = False
        product["availability"] = f"Not deliverable to {pin}"
        product["delivery"] = f"Doesn't deliver to {pin} ({store}'s own check" + (f": {words})" if words else ")")
    elif status == "out_of_stock":
        product["in_stock"] = False
        product["availability"] = "Out of Stock"
        product["delivery"] = f"Out of stock for {pin} ({store}'s own check" + (f": {words})" if words else ")")
    else:
        product["pin_check"]["status"] = "unknown"


# ----------------------------------------------------------------------------------------------------------- stores
def _jiomart(items: List[Dict[str, Any]], pin: str, deadline: float) -> Dict[int, Verdict]:
    J = _store_module("jiomart", "jiomart_scraper")
    scraper_cls = [v for v in vars(J).values() if isinstance(v, type) and hasattr(v, "verify_live_stock")][0]
    session = scraper_cls(pincode=pin).session
    out: Dict[int, Verdict] = {}
    sizes: Dict[int, str] = {}

    def size_of(i: int, slug: str) -> None:
        r = session.get(f"{J.BASE_URL}/api/service/application/catalog/v2.0/products/{slug}/sizes",
                        timeout=max(2.0, deadline - time.time()))
        if r.status_code != 200:
            return
        d = r.json()
        if d.get("sellable") is False or not d.get("sizes"):
            out[i] = ("out_of_stock", "JioMart: not sellable")
            return
        avail = [s for s in d["sizes"] if s.get("is_available")] or d["sizes"]
        sizes[i] = str(avail[0].get("value") or "OS")

    slugs = {i: str(p.get("slug") or "") for i, p in enumerate(items) if p.get("slug")}
    _parallel([(size_of, i, s) for i, s in slugs.items()], deadline)
    ask = [(i, slugs[i], sz) for i, sz in sizes.items()]
    if not ask or time.time() > deadline:
        return out
    r = session.post(f"{J.BASE_URL}/api/service/application/catalog/v1.0/products/sizes/price",
                     json={"items": [{"slug": s, "size": sz} for _i, s, sz in ask]},
                     timeout=max(2.0, deadline - time.time()))
    if r.status_code != 200:
        return out
    answers = r.json().get("items") or []
    by_slug = {str(a.get("slug") or ""): a for a in answers if isinstance(a, dict)}
    for i, slug, _sz in ask:
        a = by_slug.get(slug)
        if not a:
            continue
        err = str(a.get("error") or "")
        if a.get("is_serviceable") is True:
            day = _iso_day((a.get("delivery_promise") or {}).get("min"))
            out[i] = ("delivers", f"delivery by {day}" if day else "")
        elif re.search(r"not serviceable", err, re.I):
            out[i] = ("no_delivery", err)
        elif err:
            out[i] = ("unknown", err)
    return out


_CROMA_URL = "https://api.croma.com/inventory/oms/v2/tms/details-pwa/"


def _croma(items: List[Dict[str, Any]], pin: str, deadline: float) -> Dict[int, Verdict]:
    out: Dict[int, Verdict] = {}
    # the Croma search's own request headers (croma_scraper._get_headers); a bare request is answered 403 (seen live)
    C = _store_module("croma", "croma_scraper")
    cls = [v for v in vars(C).values() if isinstance(v, type) and hasattr(v, "_get_headers")][0]
    headers = dict(cls._get_headers(cls.__new__(cls), pin))
    headers["Content-Type"] = "application/json"

    def line(kind: str, n: int, item_id: str) -> Dict[str, Any]:
        return {"fulfillmentType": kind, "mch": "", "itemID": item_id, "lineId": str(n), "categoryType": "",
                "reqEndDate": "2500-01-01" if kind == "HDEL" else "", "reqStartDate": "", "requiredQty": "1",
                "shipToAddress": {"company": "", "country": "", "city": "", "mobilePhone": "", "state": "",
                                  "zipCode": pin, "extn": {"irlAddressLine1": "", "irlAddressLine2": ""}},
                "extn": {"widerStoreFlag": "N"}}

    def one(i: int, item_id: str) -> None:
        # the product page asks home delivery (HDEL), store pick-up (STOR) and express (SDEL) at once; seen live
        # (iPhone 16 Teal, 110058): HDEL unavailable but SDEL "Express delivery within 3 hours" -> delivers.
        # Pick-up is not delivery to the PIN, so HDEL + SDEL are asked.
        body = {"promise": {"allocationRuleID": "SYSTEM", "checkInventory": "Y", "organizationCode": "CROMA",
                            "sourcingClassification": "EC",
                            "promiseLines": {"promiseLine": [line("HDEL", 1, item_id), line("SDEL", 3, item_id)]}}}
        r = requests.post(_CROMA_URL, json=body, headers=headers, timeout=max(2.0, deadline - time.time()))
        if r.status_code != 200:
            return
        so = (r.json().get("promise") or {}).get("suggestedOption") or {}
        lines = (((so.get("option") or {}).get("promiseLines") or {}).get("promiseLine")) or []
        unavailable = ((so.get("unavailableLines") or {}).get("unavailableLine")) or []
        if lines:
            best = next((ln for ln in lines if ln.get("fulfillmentType") == "SDEL"), None) or lines[0]
            a = (((best.get("assignments") or {}).get("assignment")) or [{}])[0]
            day = _iso_day(a.get("deliveryDate"))
            kind = "express delivery" if best.get("fulfillmentType") == "SDEL" else "delivery"
            out[i] = ("delivers", f"{kind} by {day}" if day else kind)
        elif unavailable:
            out[i] = ("no_delivery", "Not Available for your pincode")

    ids = {}
    for i, p in enumerate(items):
        m = re.search(r"/p/(\d+)", str(p.get("url") or ""))
        item_id = str(p.get("sku") or p.get("product_id") or (m.group(1) if m else ""))
        if item_id.isdigit():
            ids[i] = item_id
    _parallel([(one, i, s) for i, s in ids.items()], deadline)
    return out


_SAMSUNG_URL = ("https://p1-smi-api-cdn.shop.samsung.com/tokocommercewebservices/v2/in/servicesv2/postal-code-check/"
                "getDeliveryTat")


def _samsung(items: List[Dict[str, Any]], pin: str, deadline: float) -> Dict[int, Verdict]:
    out: Dict[int, Verdict] = {}
    headers = {"User-Agent": UA, "Accept": "application/json", "Origin": "https://www.samsung.com",
               "Referer": "https://www.samsung.com/"}

    def one(i: int, sku: str) -> None:
        r = requests.get(_SAMSUNG_URL, params={"postCode": pin, "sku": sku, "fields": "PDP_DELIVERY_INFO"},
                         headers=headers, timeout=max(2.0, deadline - time.time()))
        if r.status_code != 200:
            return
        ok = (r.json().get("pdpDeliveryInfo") or {}).get("isServiceable")
        if ok is True:
            out[i] = ("delivers", "")
        elif ok is False:
            out[i] = ("no_delivery", "Sorry, this product is currently not available at your pin code.")

    # seen live: the search's codes end in the country suffix 'INS' (SM-S931BDBQINS -> 400 "not found"); the product
    # page asks without it (SM-S931BDBQ -> isServiceable), renewed codes too (SM5S938BZTB)
    skus = {i: re.sub(r"INS$", "", str(p.get("sku") or "")) for i, p in enumerate(items)
            if re.fullmatch(r"[A-Z0-9-]{6,}", str(p.get("sku") or ""))}
    _parallel([(one, i, s) for i, s in skus.items()], deadline)
    return out


_FK_URL = "https://www.flipkart.com/api/3/product/serviceability"


def _flipkart(items: List[Dict[str, Any]], pin: str, deadline: float) -> Dict[int, Verdict]:
    out: Dict[int, Verdict] = {}
    pids: Dict[int, str] = {}
    for i, p in enumerate(items):
        m = re.search(r"[?&]pid=([A-Z0-9]{10,20})", str(p.get("url") or ""))
        pid = str(p.get("product_id") or (m.group(1) if m else ""))
        if re.fullmatch(r"[A-Z0-9]{10,20}", pid):
            pids[i] = pid
    if not pids:
        return out
    headers = {"User-Agent": UA, "X-User-Agent": f"{UA} FKUA/website/42/website/Desktop",
               "Content-Type": "application/json", "Origin": "https://www.flipkart.com",
               "Referer": "https://www.flipkart.com/"}
    unique = sorted(set(pids.values()))
    answers: Dict[str, Any] = {}
    for start in range(0, len(unique), 20):
        if time.time() > deadline:
            break
        r = requests.post(_FK_URL, json={"requestContext": {"products": [{"productId": x} for x in unique[start:start + 20]]},
                                         "locationContext": {"pincode": pin}},
                          headers=headers, timeout=max(2.0, deadline - time.time()))
        if r.status_code == 200:
            answers.update(r.json().get("RESPONSE") or {})
    for i, pid in pids.items():
        s = ((answers.get(pid) or {}).get("listingSummary")) or {}
        if not s:
            continue
        if s.get("available") is False:
            out[i] = ("out_of_stock", "")
        elif s.get("serviceable") is True:
            day = str(((s.get("deliveryInfo") or {}).get("primaryOption") or {}).get("deliveryDate") or "")
            out[i] = ("delivers", f"delivery by {day}" if day else "")
        elif s.get("serviceable") is False:
            out[i] = ("no_delivery", "Not deliverable at your location")  # the product page's words (seen live)
    return out


def _vivo(items: List[Dict[str, Any]], pin: str, deadline: float) -> Dict[int, Verdict]:
    out: Dict[int, Verdict] = {}
    headers = {"User-Agent": UA, "Accept": "application/json", "Referer": "https://shop.vivo.com/in/"}

    def one(i: int, sku: str, price: float) -> None:
        r = requests.get("https://shop.vivo.com/in/api/region/pin/detail",
                         params={"type": 3, "pinCode": pin, "skuId": sku, "salePrice": int(price or 0),
                                 "t": int(time.time() * 1000)},
                         headers=headers, timeout=max(2.0, deadline - time.time()))
        if r.status_code != 200:
            return
        j = r.json()
        data = j.get("data") or {}
        if str(j.get("success")) == "1" and data.get("deliveryStatus") == 1:
            out[i] = ("delivers", str(data.get("estimatedArrivalTime") or ""))
        elif str(j.get("success")) == "0" and re.search(r"can ?not be delivered", str(j.get("msg") or ""), re.I):
            out[i] = ("no_delivery", str(j.get("msg")))

    jobs = [(one, i, str(p.get("sku_id")), float(p.get("price_num") or 0)) for i, p in enumerate(items)
            if str(p.get("sku_id") or "").isdigit()]
    _parallel(jobs, deadline)
    return out


def _oppo(items: List[Dict[str, Any]], pin: str, deadline: float) -> Dict[int, Verdict]:
    out: Dict[int, Verdict] = {}
    codes = {i: str(p.get("sku_code")) for i, p in enumerate(items) if str(p.get("sku_code") or "").isdigit()}
    if not codes:
        return out
    r = requests.post("https://opsg-gateway-in.oppo.com/v2/api/rest/mall/product/retail/store/fetch",
                      json={"pincode": pin, "skuCodes": sorted(set(codes.values())), "storeViewCode": "in",
                            "configModule": 3, "settleChannel": 3},
                      headers={"User-Agent": UA, "Content-Type": "application/json", "Origin": "https://www.oppo.com",
                               "Referer": "https://www.oppo.com/"}, timeout=max(2.0, deadline - time.time()))
    if r.status_code != 200:
        return out
    j = r.json()
    if j.get("success") is not True:
        return out
    by_code = {str(p.get("skuCode")): p for p in ((j.get("data") or {}).get("products") or [])}
    for i, code in codes.items():
        p = by_code.get(code)
        if p is None:
            # seen live: a PIN OPPO does not serve answers with no products at all (page: "Please input valid pincode")
            out[i] = (("no_delivery", "OPPO does not serve this PIN") if not by_code
                      else ("unknown", "OPPO's delivery check gave no answer for this variant"))
        elif p.get("deliveryOnlineSupport") is True:
            ship = (p.get("shippingList") or [{}])[0]
            day = _ms_day(ship.get("eta"))
            name = str(ship.get("shippingTypeName") or "")
            out[i] = ("delivers", " ".join(x for x in (f"{name} delivery" if name else "", f"by {day}" if day else "") if x))
        elif p.get("deliveryOnlineSupport") is False:
            out[i] = ("no_delivery", "")
    return out


def _amazon(items: List[Dict[str, Any]], pin: str, deadline: float) -> Dict[int, Verdict]:
    A = _store_module("amazon", "amazon_scraper")
    out: Dict[int, Verdict] = {}
    asins = {}
    for i, p in enumerate(items[:AMAZON_MAX_ITEMS]):
        m = re.search(r"/dp/([A-Z0-9]{10})", str(p.get("url") or ""))
        asin = str(p.get("asin") or (m.group(1) if m else ""))
        if re.fullmatch(r"[A-Z0-9]{10}", asin):
            asins[i] = asin
    if not asins or not A.amazon_location_is(pin):
        return out

    def one(i: int, asin: str) -> None:
        v = A.amazon_page_delivery(asin, pin, timeout=max(2.0, deadline - time.time()))
        if v:
            out[i] = v

    _parallel([(one, i, a) for i, a in asins.items()], deadline, workers=5)
    return out


CHECKS: Dict[str, Callable[[List[Dict[str, Any]], str, float], Dict[int, Verdict]]] = {
    "jiomart": _jiomart, "croma": _croma, "samsung": _samsung, "flipkart": _flipkart, "vivo": _vivo,
    "oppo": _oppo, "amazon": _amazon}


def _parallel(jobs: List[tuple], deadline: float, workers: int = 8) -> None:
    if not jobs:
        return
    pool = ThreadPoolExecutor(max_workers=min(workers, len(jobs)))
    try:
        futures = [pool.submit(lambda j=j: _safe(j)) for j in jobs]
        wait(futures, timeout=max(0.5, deadline - time.time()))
    finally:
        pool.shutdown(wait=False, cancel_futures=True)


def _safe(job: tuple) -> None:
    fn, *args = job
    try:
        fn(*args)
    except Exception:  # noqa: BLE001 - one product's check failing leaves it "unknown"
        pass


def annotate(slug: str, products: List[Dict[str, Any]], pin: Any, log: Optional[Callable[[str], None]] = None,
             budget_s: float = BUDGET_S) -> Dict[str, int]:
    """Check delivery to `pin` for the first MAX_ITEMS products (in place). Returns counts per status."""
    pin = valid_pin(pin)
    counts = {"delivers": 0, "no_delivery": 0, "out_of_stock": 0, "unknown": 0}
    if not pin or not products or not enabled():
        return counts
    head = products[:MAX_ITEMS]
    verdicts: Dict[int, Verdict] = {}
    reason = ""
    if slug in NO_CHECK:
        reason = NO_CHECK[slug]
    elif slug == "reliance":
        reason = "Reliance's own check did not answer (it needs the Reliance browser window)"
    elif slug in CHECKS:
        try:
            verdicts = CHECKS[slug](head, pin, time.time() + budget_s)
        except Exception as exc:  # noqa: BLE001
            reason = f"{STORE_NAMES.get(slug, slug)}'s check did not answer ({exc.__class__.__name__})"
    for i, p in enumerate(head):
        if slug == "reliance" and isinstance(p.get("pin_check"), dict) and p["pin_check"].get("pin") == pin:
            counts[p["pin_check"].get("status", "unknown")] = counts.get(p["pin_check"].get("status", "unknown"), 0) + 1
            continue  # set by the Reliance scraper inside its browser tab
        status, words = verdicts.get(i, ("unknown", ""))
        if status == "no_delivery" and p.get("in_stock") is False:
            status = "out_of_stock"  # the store already lists it out of stock (seen live: Samsung's check then says
            # "not available at your pin code" for any PIN); out of stock is the truer reason
        if status == "unknown":
            words = words or reason or f"{STORE_NAMES.get(slug, slug)} did not answer in time"
        apply(p, slug, pin, status, words)
        counts[status] = counts.get(status, 0) + 1
    if log:
        log(f"Delivery to {pin}: {counts['delivers']} deliver, {counts['no_delivery']} do not deliver there, "
            f"{counts['out_of_stock']} out of stock, {counts['unknown']} not checked")
    return counts
