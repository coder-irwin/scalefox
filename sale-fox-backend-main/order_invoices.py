"""Invoice download per order (16 Dec 2026, client: PRD point 20). Stores issue the invoice only after the order is
shipped/delivered; before that the store shows no invoice link and this says so honestly. The PDF is read through the
profile's own Chrome (same login), saved as data/invoices/<store>/<order_id>.pdf and served by the dashboard.
Two ways a store hands out the file: a direct link (fetched with the page's cookies) or a button that starts a browser
download (captured with Chrome's download behaviour)."""
from __future__ import annotations

import base64
import hashlib
import os
import re
import shutil
import tempfile
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import app_paths  # noqa: E402
INVOICE_DIR = app_paths.env_path("SALEFOX_INVOICE_DIR", "orders", "invoices")
DOWNLOAD_WAIT_SECONDS = 30
_lock = threading.Lock()
_JOBS: Dict[str, Dict[str, Any]] = {}

MY_ORDERS = {"Flipkart": "https://www.flipkart.com/account/orders",
             "Amazon": "https://www.amazon.in/gp/css/order-history",
             "JioMart": "https://www.jiomart.com/profile/orders",
             "Croma": "https://www.croma.com/my-account/orders",
             "Reliance Digital": "https://www.reliancedigital.in/c/order/tracking?orderTab=10&oldOrderTab=1"}
SUPPORTED = tuple(MY_ORDERS)

# the store's own words for "get the invoice" (seen: Flipkart 'Download Invoice', Amazon 'Invoice' dropdown ->
# 'Invoice 1' / 'Printable Order Summary', JioMart/Croma/Reliance 'Download Invoice' / 'Invoice')
INVOICE_WORDS = re.compile(r"^(download )?(tax )?invoice( \d+)?$|^invoice.*download|^view invoice$|^get invoice$", re.I)


def jobs() -> Dict[str, Dict[str, Any]]:
    with _lock:
        return {k: dict(v) for k, v in _JOBS.items()}


def _set(order_id: str, **fields) -> None:
    with _lock:
        _JOBS.setdefault(order_id, {}).update(fields, updated_at=datetime.now().strftime("%H:%M:%S"))


def file_for(store: str, order_id: str) -> Optional[Path]:
    """The saved PDF for this order, if any (never raises)."""
    safe = re.sub(r"[^A-Za-z0-9_-]", "_", str(order_id or ""))
    if not safe:
        return None
    p = INVOICE_DIR / store.lower().replace(" ", "-") / f"{safe}.pdf"
    return p if p.exists() and p.stat().st_size > 0 else None


def _slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", (text or "").lower()).strip("-") or "document"


def extra_files(store: str, order_id: str) -> List[Dict[str, str]]:
    """Other documents saved with the invoice: [{"label", "part"}] (part = file-name suffix used by the route)."""
    safe = re.sub(r"[^A-Za-z0-9_-]", "_", str(order_id or ""))
    folder = INVOICE_DIR / store.lower().replace(" ", "-")
    if not safe or not folder.exists():
        return []
    out = []
    for p in sorted(folder.glob(f"{safe}__*.pdf")):
        part = p.stem.split("__", 1)[1]
        out.append({"label": part.replace("-", " ").title().replace("Pslip", "Pslip"), "part": part})
    return out


def extra_file(store: str, order_id: str, part: str) -> Optional[Path]:
    safe = re.sub(r"[^A-Za-z0-9_-]", "_", str(order_id or ""))
    part = _slug(part)
    p = INVOICE_DIR / store.lower().replace(" ", "-") / f"{safe}__{part}.pdf"
    return p if p.exists() and p.stat().st_size > 0 else None


def saved_index() -> Dict[str, str]:
    """order_id -> file name, for the Orders page."""
    out: Dict[str, str] = {}
    if INVOICE_DIR.exists():
        for p in INVOICE_DIR.rglob("*.pdf"):
            out[p.stem] = str(p)
    return out


# ---------------------------------------------------------------- browser helpers (no store contact in tests) -------------

_FETCH_PDF_JS = """const url = arguments[0]; const done = arguments[arguments.length - 1];
fetch(url, {credentials: 'include'}).then(r => { if (!r.ok) throw new Error('HTTP ' + r.status); return r.arrayBuffer(); })
  .then(buf => { let s = ''; const b = new Uint8Array(buf); for (let i = 0; i < b.length; i++) s += String.fromCharCode(b[i]);
                 done({ok: true, b64: btoa(s), type: 'application/pdf'}); })
  .catch(e => done({ok: false, error: String(e)}));"""


# presigned document links on the stores' own file hosts (Amazon 'Warranty / Pslip' -> s3.amazonaws.com/generated_invoices_v2/...)
# need no cookies and cannot be read from the store page (cross-origin): read them directly
DIRECT_HOSTS = ("s3.amazonaws.com", "amazonaws.com")


def _direct_pdf(url: str) -> bytes:
    import urllib.request
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    data = urllib.request.urlopen(req, timeout=30).read()
    if not data.startswith(b"%PDF"):
        raise RuntimeError("The document link did not return a PDF.")
    return data


def fetch_pdf(driver, url: str) -> bytes:
    """Read a PDF link with the page's own cookies (direct read for presigned file-host links)."""
    from urllib.parse import urlparse
    host = (urlparse(url).hostname or "").lower()
    if any(host == h or host.endswith("." + h) for h in DIRECT_HOSTS):
        return _direct_pdf(url)
    driver.set_script_timeout(25)
    res = driver.execute_async_script(_FETCH_PDF_JS, url) or {}
    if not res.get("ok"):
        raise RuntimeError(f"The invoice link could not be read ({res.get('error', 'no data')}).")
    data = base64.b64decode(res["b64"])
    if not data.startswith(b"%PDF"):
        raise RuntimeError("The invoice link did not return a PDF.")
    return data


def click_and_wait_download(driver, element, folder: Path, seconds: float = DOWNLOAD_WAIT_SECONDS) -> bytes:
    """Click a 'Download Invoice' button and collect the file Chrome saves (Chrome's download behaviour, no dialog)."""
    folder.mkdir(parents=True, exist_ok=True)
    for cmd in ("Browser.setDownloadBehavior", "Page.setDownloadBehavior"):  # new Chrome, then the older command
        try:
            driver.execute_cdp_cmd(cmd, {"behavior": "allow", "downloadPath": str(folder), "eventsEnabled": True} if cmd.startswith("Browser")
                                   else {"behavior": "allow", "downloadPath": str(folder)})
            break
        except Exception:  # noqa: BLE001  (not a Chrome/CDP session: the click alone)
            continue
    before = {p.name for p in folder.glob("*")}
    driver.execute_script("arguments[0].scrollIntoView({block: 'center'});", element)
    try:
        element.click()  # a real click: browser downloads need user activation (a JS click is ignored)
    except Exception:  # noqa: BLE001
        driver.execute_script("arguments[0].click();", element)
    deadline = time.time() + seconds
    while time.time() < deadline:
        time.sleep(0.5)
        fresh = [p for p in folder.glob("*") if p.name not in before and not p.name.endswith(".crdownload")]
        for p in fresh:
            data = p.read_bytes()
            if data.startswith(b"%PDF"):
                return data
    raise RuntimeError("The store did not hand out a PDF after the invoice button was clicked.")


_INVOICE_LINKS_JS = r"""const re = /^(download )?(tax )?invoice( \d+)?$|^invoice.*download|^view invoice$|^get invoice$|^printable order summary$|^warranty \/ pslip$|^credit note$/i;
return [...document.querySelectorAll('a, button, span, div')].filter(e => e.offsetParent && e.children.length <= 1
  && re.test((e.innerText || '').trim())).map(e => [e, (e.innerText || '').trim(), e.tagName === 'A' ? (e.href || '') : (e.closest('a') ? e.closest('a').href : '')]);"""


_CARD_CONTROLS_JS = r"""const id = arguments[0];
const re = /^(download )?(tax )?invoice( \d+)?$|^invoice.*download|^view invoice$|^get invoice$|^printable order summary$|^warranty \/ pslip$|^credit note$/i;
// the smallest elements whose text carries the order id, then the nearest ancestor that also holds an invoice control
const hits = [...document.querySelectorAll('*')].filter(e => e.children.length === 0 && (e.textContent || '').includes(id));
const out = [];
for (const h of hits) {
  let c = h;
  for (let i = 0; i < 8 && c; i++, c = c.parentElement) {
    const ctl = [...c.querySelectorAll('a, button, span, div')].filter(e => e.offsetParent && e.children.length <= 1 && re.test((e.innerText || '').trim()));
    if (ctl.length) { for (const e of ctl) out.push([e, (e.innerText || '').trim(), e.tagName === 'A' ? (e.href || '') : (e.closest('a') ? e.closest('a').href : '')]); break; }
  }
  if (out.length) break;
}
return out;"""


_POPOVER_CONTROLS_JS = r"""const re = /^(download )?(tax )?invoice( \d+)?$|^invoice.*download|^view invoice$|^get invoice$|^printable order summary$|^warranty \/ pslip$|^credit note$/i;
const boxes = [...document.querySelectorAll('.a-popover, [role=dialog], [class*=popover], [class*=modal]')].filter(e => e.offsetParent && e.getClientRects().length);
const out = [];
for (const b of boxes) for (const e of b.querySelectorAll('a, button, span, div')) {
  if (e.offsetParent && e.children.length <= 1 && re.test((e.innerText || '').trim()))
    out.push([e, (e.innerText || '').trim(), e.tagName === 'A' ? (e.href || '') : (e.closest('a') ? e.closest('a').href : '')]);
}
return out;"""


def invoice_controls(driver, order_id: str = ""):
    """[(element, text, href)] of everything on the page that offers an invoice; with `order_id`, only the controls
    inside the card that shows that order number (list pages with several orders, e.g. JioMart / Amazon)."""
    try:
        # 1) a popover / dialog that is open right now belongs to the order whose menu was just clicked (Amazon's
        #    'Invoice' menu: 'Printable Order Summary', 'Invoice' -> /documents/download/.../invoice.pdf, 'Credit note')
        popup = driver.execute_script(_POPOVER_CONTROLS_JS) or []
        if popup:
            return _pdf_first(popup)
        if order_id:
            scoped = driver.execute_script(_CARD_CONTROLS_JS, order_id) or []
            if scoped:
                return _pdf_first(scoped)
        return _pdf_first(driver.execute_script(_INVOICE_LINKS_JS) or [])
    except Exception:  # noqa: BLE001
        return []


def _pdf_first(controls):
    """Direct PDF links first (read without a click), then everything else in page order."""
    def is_pdf(c):
        h = (c[2] or "").lower()
        return h.endswith(".pdf") or "/documents/download/" in h
    return [c for c in controls if is_pdf(c)] + [c for c in controls if not is_pdf(c)]


def _is_pdf_link(href: str) -> bool:
    h = (href or "").lower()
    return h.split("?")[0].endswith(".pdf") or "/documents/download/" in h


def grab_all(driver, folder: Path, order_id: str = "", notes: Optional[list] = None) -> List[Tuple[str, bytes]]:
    """Every PDF the store offers for this order: [(label, bytes)], the tax invoice first. Amazon's menu can hold
    'Invoice' (Amazon's own fee invoice), 'Invoice 1/2' (seller invoices), 'Warranty / Pslip' (packing slip with
    IMEI and the seller's invoice number) and 'Credit note'. Falls back to grab() for single-button stores."""
    notes = notes if notes is not None else []
    first = grab(driver, folder, order_id, notes)  # waits for the menu, raises the honest message when nothing is offered
    out: List[Tuple[str, bytes]] = [("Invoice", first)]
    try:
        popup = driver.execute_script(_POPOVER_CONTROLS_JS) or []
    except Exception:  # noqa: BLE001
        popup = []
    seen = {hashlib.sha1(first).hexdigest()}
    for _el, text, href in popup:
        if not _is_pdf_link(href):
            continue
        try:
            data = fetch_pdf(driver, href)
        except Exception as exc:  # noqa: BLE001
            notes.append(f"extra '{text}': {str(exc).splitlines()[0][:100]}")
            continue
        digest = hashlib.sha1(data).hexdigest()
        if digest in seen:
            continue
        seen.add(digest)
        out.append((text, data))
    return out


def grab(driver, folder: Path, order_id: str = "", notes: Optional[list] = None) -> bytes:
    """From the current page: a direct PDF link is fetched; otherwise the first invoice control is clicked and the
    download collected. Raises with the store's situation when there is no invoice control at all.
    On a list page with several orders (Amazon), only controls that carry this order's id are considered."""
    notes = notes if notes is not None else []
    popup_open = False
    controls = invoice_controls(driver, order_id)
    # 16 Dec 2026 (Amazon, seen through the app): the 'Invoice' popover first shows only 'Printable Order Summary' and
    # fills in the PDF links ('Invoice', 'Credit note') a few seconds later -> wait for a direct PDF link, up to 12 s
    deadline = time.time() + 12
    while controls and not any((h or "").lower().endswith(".pdf") or "/documents/download/" in (h or "").lower() for _, _, h in controls) \
            and time.time() < deadline:
        time.sleep(1)
        controls = invoice_controls(driver, order_id)
    try:
        popup_open = bool(driver.execute_script(_POPOVER_CONTROLS_JS))
    except Exception:  # noqa: BLE001
        popup_open = False
    # An open popover already belongs to this order (its menu was just clicked). Amazon's real PDF link
    # (/documents/download/<id>/invoice.pdf) does not carry the order number, so the order-number filter below
    # would drop it and keep only 'Printable Order Summary' (seen through the app 16 Dec 21:40).
    if not popup_open and order_id and any(order_id in (href or "") for _, _, href in controls):
        controls = [c for c in controls if order_id in (c[2] or "")]  # never another order's invoice
    notes.append("controls: " + "; ".join(f"{t} -> {(h or '')[:70]}" for _, t, h in controls)[:400])
    if not controls:
        raise RuntimeError("The store shows no invoice for this order yet (invoices appear once the order is shipped or delivered).")
    for element, text, href in controls:
        if href and (href.lower().endswith(".pdf") or "invoice" in href.lower() or "document" in href.lower()) and not href.startswith("javascript"):
            try:
                return fetch_pdf(driver, href)
            except Exception as exc:  # noqa: BLE001  (not a direct PDF: fall through to the click)
                notes.append(f"fetch {href[:60]}: {str(exc).splitlines()[0][:100]}")
    element, text, _href = controls[0]
    notes.append(f"clicking '{text}'")
    return click_and_wait_download(driver, element, folder)


# ---------------------------------------------------------------- per store --------------------------------------------

_SIGNED_OUT_JS = r"""const t = (document.body ? document.body.innerText : '') || '';
return /please enter your email id or phone number|enter mobile number to continue|login or signup|sign in to your account|enter email\/mobile number/i.test(t)
  || /\/(login|signin|ap\/signin)/i.test(location.pathname);"""


def _signed_out(driver) -> bool:
    try:
        return bool(driver.execute_script(_SIGNED_OUT_JS))
    except Exception:  # noqa: BLE001
        return False


def _open_order_page(driver, store: str, order_id: str, account: int = 0) -> None:
    """My Orders → this order (each store keeps the order's own page behind a link that carries the order id)."""
    driver.get(MY_ORDERS[store])
    time.sleep(2)
    if _signed_out(driver):  # 16 Dec 2026: Croma profiles 1/2 showed the login modal instead of My Orders
        raise RuntimeError(f"Profile {account or '?'} is signed out on {store}. Sign it in from Account Setup, then try again.")
    # 16 Dec 2026 (seen live, JioMart profile 3): the list shows no order number; its shipment links
    # (/profile/orders/shipment/6AF319380104BF814D675CQ) share the order number's first 14 hex characters (JM6AF319380104BF7078).
    keys = [order_id] + ([order_id[2:16]] if store == "JioMart" and len(order_id) >= 16 else [])
    for _ in range(20):
        time.sleep(0.5)
        link = driver.execute_script("""const keys = arguments[0];
          return [...document.querySelectorAll('a[href]')].find(a => keys.some(k => (a.getAttribute('href') || '').includes(k))) || null;""", keys)
        if link is not None:
            if store == "Amazon":  # the order's own 'Invoice' dropdown lives on the list page
                inv = None
                for _ in range(16):  # the 'Invoice' menu link renders a moment after the order link (race seen 21:40)
                    inv = driver.execute_script("""const id = arguments[0];
                      return [...document.querySelectorAll('a[href]')].find(a => /invoice/i.test(a.getAttribute('href') || '') && (a.getAttribute('href') || '').includes(id)) || null;""", order_id)
                    if inv is not None:
                        break
                    time.sleep(0.5)
                if inv is not None:
                    driver.execute_script("arguments[0].scrollIntoView({block: 'center'}); arguments[0].click();", inv)
                    time.sleep(2)
                    return
            driver.execute_script("arguments[0].scrollIntoView({block: 'center'}); arguments[0].click();", link)
            time.sleep(3)
            return
    # 16 Dec 2026: Reliance keeps delivered orders under the 'Past Orders' tab (Recent Orders is empty); try the tabs
    for tab in ("Past Orders", "Pending/Failed Orders"):
        el = driver.execute_script("""const name = arguments[0];
          return [...document.querySelectorAll('a, button, div, span, li')].find(e => e.offsetParent && e.children.length <= 1
            && (e.innerText || '').trim().toLowerCase() === name.toLowerCase()) || null;""", tab)
        if el is None:
            continue
        driver.execute_script("arguments[0].click();", el)
        time.sleep(3)
        if driver.execute_script("return (document.body.innerText || '').includes(arguments[0])", order_id):
            link = driver.execute_script("""const id = arguments[0];
              return [...document.querySelectorAll('a[href]')].find(a => (a.getAttribute('href') || '').includes(id)) || null;""", order_id)
            if link is not None:
                driver.execute_script("arguments[0].scrollIntoView({block: 'center'}); arguments[0].click();", link)
                time.sleep(3)
            return
    if driver.execute_script(_CARD_CONTROLS_JS, order_id):
        return  # the list page itself offers this order's invoice (JioMart)
    if driver.execute_script("return (document.body.innerText || '').includes(arguments[0])", order_id):
        return  # the order is on the list but has no invoice control; grab() reports that honestly
    raise RuntimeError(f"Order {order_id} was not found on this {store} account's My Orders. Nothing was changed.")


def download(row: Dict[str, Any]) -> Dict[str, Any]:
    """Blocking: fetch this order's invoice through the profile's Chrome and save it. Returns {"file": path}."""
    store, order_id = row.get("store"), str(row.get("order_id") or "")
    if store not in SUPPORTED:
        raise ValueError(f"Invoices are not available for {store}.")
    if not order_id:
        raise ValueError("This row has no Order ID, so there is no invoice to fetch.")
    existing = file_for(store, order_id)
    if existing:
        return {"file": str(existing), "cached": True}
    from unified_automation import ACTIVE_RUN_STATUSES, get_engine
    engine = get_engine(store.lower().replace(" digital", ""))
    with engine.lock:
        if engine.state.get("status") in ACTIVE_RUN_STATUSES:
            raise RuntimeError(f"A {store} checkout is running; try again when it has finished.")
    driver = engine.launch_browser(int(row.get("account") or 1))
    folder = Path(tempfile.mkdtemp(prefix="salefox_inv_"))
    notes: list = []
    try:
        _open_order_page(driver, store, order_id, int(row.get('account') or 0))
        notes.append(f"page: {driver.current_url[:90]}")
        docs = grab_all(driver, folder, order_id, notes)
    except Exception as exc:
        try:  # what the store showed, for the person to look at (Account Setup → evidence folder)
            shot = INVOICE_DIR / "_debug" / f"{re.sub(r'[^A-Za-z0-9_-]', '_', order_id)}.png"
            shot.parent.mkdir(parents=True, exist_ok=True)
            driver.save_screenshot(str(shot))
            notes.append(f"screenshot: {shot}")
            notes.append("popover html: " + (driver.execute_script("const b=[...document.querySelectorAll('.a-popover')].find(e=>e.offsetParent); return b ? b.innerHTML.slice(0,600) : 'none'") or ""))
        except Exception:  # noqa: BLE001
            pass
        _set(order_id, notes=notes[-8:])
        raise
    finally:
        shutil.rmtree(folder, ignore_errors=True)
    safe = re.sub(r'[^A-Za-z0-9_-]', '_', order_id)
    target = INVOICE_DIR / store.lower().replace(" ", "-") / f"{safe}.pdf"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(docs[0][1])
    for label, data in docs[1:]:
        (target.parent / f"{safe}__{_slug(label)}.pdf").write_bytes(data)
    return {"file": str(target), "bytes": len(docs[0][1]), "documents": [label for label, _ in docs]}


def _run(row: Dict[str, Any]) -> None:
    order_id = str(row.get("order_id") or "")
    try:
        out = download(row)
        docs = out.get("documents") or ["Invoice"]
        _set(order_id, state="done", file=out["file"],
             message="Saved: " + ", ".join(docs) + (" (already saved)" if out.get("cached") else ""))
    except Exception as exc:  # noqa: BLE001
        _set(order_id, state="error", message=str(exc).splitlines()[0][:220])
        try:
            import logging
            logging.getLogger("salefox.invoices").warning("invoice %s: %s | %s", order_id, exc, _JOBS.get(order_id, {}).get("notes"))
        except Exception:  # noqa: BLE001
            pass


def start(row: Dict[str, Any]) -> Dict[str, Any]:
    order_id = str(row.get("order_id") or "")
    if row.get("store") not in SUPPORTED:
        raise ValueError(f"Invoices are not available for {row.get('store')}.")
    if not order_id:
        raise ValueError("This row has no Order ID, so there is no invoice to fetch.")
    if _JOBS.get(order_id, {}).get("state") == "running":
        raise RuntimeError("An invoice download is already running for this order.")
    threading.Thread(target=_run, args=(dict(row),), daemon=True).start()
    _set(order_id, state="running", message="Reading the invoice from the store…")
    return {"status": "started", "order_id": order_id}
