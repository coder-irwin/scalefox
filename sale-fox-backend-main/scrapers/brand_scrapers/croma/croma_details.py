"""Croma product details from the product page's own server-rendered data (28 Dec 2026, issue D).

Before this module the app never read a Croma product page: product_details.get_details('croma', ...) only returned
the note "Croma loads offers, delivery and quantity with JavaScript; not available yet" and every field was
"Not available". A Croma product page is built by JavaScript, but the server already puts the product into the HTML
as `window.__INITIAL_DATA__ = {...}` (a JavaScript object literal: it contains bare `undefined` values, so it is not
valid JSON as it stands). Checked on a public Croma product page on 28 Dec 2026 (no account, no cart):

  window.__INITIAL_DATA__.pdpReducer.pdpData
      code, name, manufacturer, url, approvalStatus
      keyFeature1 .. keyFeature6          "Display: 6.1 inches ..." (the bullet list shown under the title)
      quickviewdesc                       "<ul><li>...</li></ul>" (same bullets as HTML)
      variantInfo [{name: 'Brand Color', value: ...}, ...]
      classifications [{name: group, features: [{name: 'Model Number', featureValues: [{value: ...}]}]}]
  window.__INITIAL_DATA__.pdpPriceReducer.pdpPriceData
      sellingPrice.value "71490.00", mrp.value "74900.00"

Not in that data (Croma asks for them in the browser after the page opens, per PIN code): bank offers, delivery
dates, stock, the most units per order, and a seller name. Those fields stay None ("Not available"); nothing is
guessed.

How to get the page: one plain HTTP GET of that public product page (normal browser headers, no account) was answered
HTTP 403 by Croma on 28 Dec 2026, so read_state_in_browser() reads it in a real Chrome tab (the store's own profile
window, as price_breakdown does for Croma offers). extract_croma() reads the same data from saved/fetched HTML.
"""
from __future__ import annotations

import json
import re
from typing import Any, Dict, List, Optional

FIELDS = ["model", "colour", "specs", "price", "mrp", "bank_offers", "other_offers", "delivery", "max_quantity",
          "in_stock", "seller"]

NOTE = ("Croma loads bank offers, delivery dates and stock with JavaScript after the page opens; "
        "model, colour, specifications and price are read from the product page.")

_STATE_MARK = "window.__INITIAL_DATA__"


class CromaPageError(ValueError):
    """The page came back but holds no readable product (a check page, or Croma changed its page data)."""


def _clean(text: Any) -> str:
    return re.sub(r"\s+", " ", str(text or "")).strip()


def _js_literal_to_json(raw: str) -> str:
    """Bare `undefined` (outside strings) -> null, so json can read the object literal. Strings are left alone."""
    out: List[str] = []
    i, n, in_str, esc = 0, len(raw), False, False
    while i < n:
        c = raw[i]
        if in_str:
            out.append(c)
            if esc:
                esc = False
            elif c == "\\":
                esc = True
            elif c == '"':
                in_str = False
            i += 1
            continue
        if c == '"':
            in_str = True
            out.append(c)
            i += 1
            continue
        if raw.startswith("undefined", i) and not (raw[i - 1:i].isalnum() or raw[i + 9:i + 10].isalnum()):
            out.append("null")
            i += 9
            continue
        out.append(c)
        i += 1
    return "".join(out)


def initial_data(html: str) -> Optional[Dict[str, Any]]:
    """window.__INITIAL_DATA__ of a Croma page as a dict, or None when the page has none / it cannot be read."""
    html = str(html or "")
    at = html.find(_STATE_MARK)
    if at < 0:
        return None
    eq = html.find("=", at + len(_STATE_MARK))
    if eq < 0:
        return None
    end = html.find("</script>", eq)
    raw = html[eq + 1:end if end > 0 else len(html)].strip()
    try:
        data, _ = json.JSONDecoder().raw_decode(_js_literal_to_json(raw))
    except ValueError:
        return None
    return data if isinstance(data, dict) else None


def _rupees(value: Any) -> Optional[str]:
    try:
        num = float(str(value).replace(",", ""))
    except (TypeError, ValueError):
        return None
    return f"₹{int(round(num)):,}" if num > 0 else None


def _features(pdp: Dict[str, Any]) -> Dict[str, str]:
    """Every 'Name: value' of the specification tables (first occurrence of a name wins)."""
    found: Dict[str, str] = {}
    for group in pdp.get("classifications") or []:
        for feature in (group or {}).get("features") or []:
            name = _clean((feature or {}).get("name"))
            values = [_clean(v.get("value")) for v in feature.get("featureValues") or [] if isinstance(v, dict)]
            values = [v for v in values if v and v.lower() != "not available"]
            if name and values and name not in found:
                found[name] = ", ".join(values)
    return found


def _key_features(pdp: Dict[str, Any]) -> List[str]:
    keys = sorted((k for k in pdp if re.fullmatch(r"keyFeature\d+", str(k))), key=lambda k: int(k[10:]))
    specs = [_clean(pdp.get(k)) for k in keys]
    specs = [re.sub(r"^USP:\s*", "", s, flags=re.I) for s in specs if s]
    if not specs and pdp.get("quickviewdesc"):
        specs = [_clean(re.sub(r"<[^>]+>", " ", li)) for li in re.findall(r"<li[^>]*>(.*?)</li>", str(pdp["quickviewdesc"]), re.S)]
        specs = [s for s in specs if s]
    return specs


def extract_croma(html: str) -> Dict[str, Any]:
    """Fields of one Croma product page's HTML (the same keys product_details uses). Raises CromaPageError when the page
    has no product data, so the caller reports a real error instead of a row of 'Not available'."""
    state = initial_data(html)
    if state is None:
        if re.search(r"access denied|captcha|are you a human|request blocked", str(html or "")[:20000], re.I):
            raise CromaPageError("Croma answered with a check page instead of the product page")
        raise CromaPageError("the product page has no readable product data (window.__INITIAL_DATA__)")
    return extract_croma_state(state)


def extract_croma_state(state: Dict[str, Any]) -> Dict[str, Any]:
    """Fields from window.__INITIAL_DATA__ (already parsed, e.g. read with read_state_in_browser)."""
    reducer = state.get("pdpReducer") if isinstance(state, dict) else None
    pdp = reducer.get("pdpData") if isinstance(reducer, dict) else None
    if not isinstance(pdp, dict) or not (pdp.get("code") or pdp.get("name")):
        raise CromaPageError("the product page data has no product (pdpReducer.pdpData)")

    out: Dict[str, Any] = {field: None for field in FIELDS}
    features = _features(pdp)
    variant = {_clean(v.get("name")): _clean(v.get("value")) for v in pdp.get("variantInfo") or [] if isinstance(v, dict)}

    model = " ".join(x for x in (features.get("Model Series") or features.get("Model Name"),
                                 features.get("Model Number")) if x)
    out["model"] = model or None
    colour = variant.get("Brand Color") or features.get("Brand Color") or features.get("Color") or features.get("Colour")
    out["colour"] = colour if colour and colour.lower() != "not available" else None
    specs = _key_features(pdp)
    out["specs"] = specs[:10] or None

    price_reducer = state.get("pdpPriceReducer")
    price_data = price_reducer.get("pdpPriceData") if isinstance(price_reducer, dict) else None
    if isinstance(price_data, dict):
        out["price"] = _rupees((price_data.get("sellingPrice") or {}).get("value"))
        out["mrp"] = _rupees((price_data.get("mrp") or {}).get("value"))
    # stock only when Croma's page data says it (not seen on 28 Dec 2026; the browser asks per PIN code)
    stock = (pdp.get("stock") or {}).get("stockLevelStatus") if isinstance(pdp.get("stock"), dict) else None
    if stock:
        out["in_stock"] = str(stock).lower() in ("instock", "lowstock")
    return out


# JSON.stringify drops `undefined`, so the browser hands back plain JSON of the two parts this module reads.
STATE_JS = ("var d=window.__INITIAL_DATA__;if(!d||!d.pdpReducer)return null;"
            "return JSON.stringify({pdpReducer:{pdpData:d.pdpReducer.pdpData||null},"
            "pdpPriceReducer:{pdpPriceData:(d.pdpPriceReducer||{}).pdpPriceData||null}});")


def read_state_in_browser(driver, url: str, wait_s: float = 12.0, sleep=None) -> Dict[str, Any]:
    """Open `url` in the caller's own tab of a real Chrome (Selenium driver) and return the product part of
    window.__INITIAL_DATA__. A plain HTTP GET of a Croma product page was answered HTTP 403 on 28 Dec 2026, so the page
    is read in a browser, the way price_breakdown reads Croma offers. Raises CromaPageError when no product data
    appears (a check page, or Croma changed its page data)."""
    import time
    sleep = sleep or time.sleep
    try:
        driver.get(url)
    except Exception:  # noqa: BLE001 - page-load timeout: the server-rendered state is usually there already
        pass
    raw = None
    for _ in range(max(1, int(wait_s / 0.5))):
        raw = driver.execute_script(STATE_JS)
        if raw:
            break
        sleep(0.5)
    if not raw:
        text = ""
        try:
            text = driver.execute_script("return (document.title||'')+' '+((document.body&&document.body.innerText)||'').slice(0,3000)") or ""
        except Exception:  # noqa: BLE001
            pass
        if re.search(r"access denied|captcha|are you a human|request blocked", text, re.I):
            raise CromaPageError("Croma showed a check page instead of the product page")
        raise CromaPageError("the product page has no readable product data (window.__INITIAL_DATA__)")
    try:
        state = json.loads(raw) if isinstance(raw, str) else raw
    except ValueError as exc:
        raise CromaPageError(f"the product page data could not be read ({exc})") from exc
    if not isinstance(state, dict):
        raise CromaPageError("the product page data could not be read")
    return state
