"""Test checkout for the 5 brand stores (19 Dec 2026 foundation).

Runs a store adapter (brand_checkout/<store>.py) in that store's own Chrome profile <data root>/chrome-profiles/<store>/
account_N (the same profile Account Setup signs in), so tomorrow's signed-in accounts plug in with no code change.
Today (no accounts) it runs as a guest and stops at the store's sign-in page with NEEDS_ACCOUNT.

Never pays: the last possible state is FINAL_STEP. The outcome is saved as a Test-only row in My Orders (listed with the
test runs). One run per store at a time (the store engine's single browser slot)."""
from __future__ import annotations

import threading
import time
from typing import Any, Dict, Optional

from . import base

BRAND_STORES = ("apple", "samsung", "vivo", "oppo", "xiaomi")
_lock = threading.Lock()
_runs: Dict[str, Dict[str, Any]] = {}   # store -> {"state": running|done, "result": {...}, "owner", "stop": Event}


def variant_from_title(title: str) -> Dict[str, Any]:
    """19 Dec 2026 (owner: 'build the automation from the scraper, progressively'): the listing the search found names
    the variant; pass it on. Keeps the title (Apple / OPPO / vivo read it) and adds colour / storage / ram fields
    (Samsung / Mi / vivo read those). Examples: 'Apple iPhone 16 (White)', 'Galaxy S25 (Navy, 128 GB)',
    'vivo T5 Lite 44W 5G 4GB+64GB Wave Blue', 'OPPO K14 5G Icy Blue 6+256 GB'."""
    import re
    t = str(title or "").strip()
    out: Dict[str, Any] = {"title": t, "text": t} if t else {}
    m = re.search(r"\(([^)]*)\)\s*$", t)
    if m:
        for part in (x.strip() for x in m.group(1).split(",")):
            if re.fullmatch(r"\d+\s*(GB|TB)\s*RAM", part, re.I):
                out.setdefault("ram", re.sub(r"\s*RAM", "", part, flags=re.I))
            elif re.fullmatch(r"\d+\s*(GB|TB)", part, re.I):
                out.setdefault("storage", part)
            elif part and not re.search(r"\d", part):
                out.setdefault("colour", part)
        return out
    m = re.search(r"(\d+)\s*(?:GB)?\s*\+\s*(\d+)\s*(GB|TB)\b\s*(.*)$", t, re.I)
    if m:
        out["ram"], out["storage"] = f"{m.group(1)} GB", f"{m.group(2)} {m.group(3).upper()}"
        tail = re.sub(r"[^A-Za-z ]", " ", m.group(4)).strip()
        if tail:
            out["colour"] = " ".join(tail.split()[:3])
    return out


# 19 Dec 2026 00:50 (dashboard run): each adapter reads its own keys; an unknown key can be taken as a variant group
# (OPPO read 'text' as a group name and stopped). Pass each store only the keys its adapter understands.
VARIANT_KEYS = {"apple": ("title", "model", "colour", "storage"),
                "samsung": ("model", "colour", "storage", "ram"),
                "vivo": ("text", "colour", "storage", "ram"),
                "oppo": ("title",),
                "xiaomi": ("colour", "storage", "ram")}


def for_store(store: str, v: Dict[str, Any]) -> Dict[str, Any]:
    keys = VARIANT_KEYS.get(store)
    return {k: v[k] for k in keys if v.get(k)} if keys else dict(v)


def guest_contact(address: Optional[dict]) -> Optional[Dict[str, str]]:
    """19 Dec 2026 (owner approved): the contact a guest checkout types = the chosen address's name + mobile and the
    user's own guest email in <data root>/accounts/guest_contact.json ({"email": ...}). None when anything is missing (then
    the run stops at the store's sign-in page as before)."""
    import json
    import app_paths  # backend folder (on sys.path when the app runs)
    try:
        cfg = json.loads(app_paths.guest_contact_file().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    email = str(cfg.get("email") or "").strip()
    a = address or {}
    if not (email and a.get("name") and a.get("mobile")):
        return None
    return {"name": str(a["name"]), "email": email, "mobile": str(a["mobile"])}


def status(store: str) -> Dict[str, Any]:
    with _lock:
        run = dict(_runs.get(store) or {})
    run.pop("stop", None)
    return run or {"state": "idle"}


def stop(store: str) -> bool:
    with _lock:
        run = _runs.get(store)
        if not run or run.get("state") != "running":
            return False
        run["stop"].set()
        return True


def start_test(store: str, account: int, product_url: str, *, product_name: str = "", variant: Optional[dict] = None,
               pincode: str = "", quantity: int = 1, keep_title: str = "", user: Optional[dict] = None,
               address: Optional[dict] = None, gst_number: str = "", gst_business_name: str = "",
               payment_method: str = "", place_order: bool = False, confirm_total: str = "",
               launch=None) -> Dict[str, Any]:
    """Starts the run in the background. Raises ValueError for a bad request / busy store."""
    store = str(store or "").lower()
    if store == "mi":
        store = "xiaomi"
    if store not in BRAND_STORES:
        raise ValueError(f"'{store}' is not one of the brand stores ({', '.join(BRAND_STORES)}).")
    if not str(product_url or "").startswith("https://"):
        raise ValueError("A product link (https://...) from this store is required.")
    adapter_cls = base.adapter_for(store)
    if adapter_cls is None:
        raise ValueError(f"The {store} checkout adapter is not available yet.")
    import unified_automation as ua
    engine = ua.get_engine(store)
    with _lock:
        if (_runs.get(store) or {}).get("state") == "running":
            raise ValueError(f"A test checkout is already running on {engine.brand}.")
        with engine.lock:
            if engine.state.get("status") in ua.ACTIVE_RUN_STATUSES:
                raise ValueError(f"{engine.brand} is busy with another run.")
        ev = threading.Event()
        contact = guest_contact(address) if getattr(adapter_cls, "guest_checkout", False) else None
        owner = "" if not user or user.get("role") == "admin" else str(user.get("username") or "")
        _runs[store] = {"state": "running", "started_at": time.strftime("%Y-%m-%d %H:%M:%S"), "account": int(account),
                        "product_url": product_url, "owner": owner, "stop": ev, "result": None}

    def run():
        result: Dict[str, Any] = {"state": base.FAILED, "detail": "did not start", "steps": []}
        try:
            # 19 Dec 2026 00:33 (dashboard run, Apple): launching straight onto the heavy product page timed out in the
            # renderer (43 s); open the profile on a blank page and let the adapter load the product with its own limits
            driver = (launch or engine.launch_browser)(int(account), "data:,")
            try:
                driver.set_page_load_timeout(45)
            except Exception:  # noqa: BLE001
                pass
            # 27 Dec 2026 (FC): a Test-only run never saves a new address on the real store (vivo / OPPO / Mi adapters read
            # req["rehearsal"]); only a run allowed to place the order (place_order) may
            adapter = adapter_cls(driver, engine.log, {"account": account, "product_url": product_url,
                                                       "rehearsal": not place_order})
            # signed in or not is decided by the store's own sign-in check on this profile (base.run_checkout)
            wanted = variant or for_store(store, variant_from_title(product_name))  # the search's listing names it
            result = base.run_checkout(adapter, product_url, variant=wanted, pincode=pincode, quantity=quantity,
                                       keep_title=keep_title or base.EMPTY_CART, stop=ev.is_set, address=address,
                                       gst_number=gst_number, gst_business_name=gst_business_name,
                                       payment_method=payment_method,
                                       allow_guest=bool(contact), contact=contact)
            # 19 Dec 2026 (owner: "place the order, go till the end"): only with place_order=True, UPI, a FINAL_STEP run
            # and the exact total the owner confirmed - then the store's own "Place Order" is pressed once and the QR is
            # returned. The order stays UNPAID until someone scans it (nobody does in a test).
            if place_order and result.get("state") == base.FINAL_STEP:
                result = _place_upi(adapter, result, payment_method, confirm_total)
        except Exception as exc:  # noqa: BLE001
            result = {"state": base.FAILED, "stopped_at": "launch", "detail": f"{type(exc).__name__}: {str(exc)[:200]}",
                      "steps": []}
        finally:
            _record(engine, store, account, product_url, product_name, quantity, owner, result,
                    real=bool(place_order and result.get("state") == getattr(base, "AWAITING_PAYMENT", "AWAITING_PAYMENT")),
                    address=address, payment_method=payment_method)
            with _lock:
                _runs[store].update(state="done", finished_at=time.strftime("%Y-%m-%d %H:%M:%S"), result=result)

    threading.Thread(target=run, name=f"brand-test-{store}", daemon=True).start()
    return status(store)


def _amount(text: Any) -> float:
    import re
    m = re.sub(r"[^0-9.]", "", str(text or "").replace(",", ""))
    try:
        return float(m) if m else 0.0
    except ValueError:
        return 0.0


def _place_upi(adapter, result: Dict[str, Any], payment_method: str, confirm_total: str) -> Dict[str, Any]:
    """Press the store's Place Order for a UPI QR, only when every condition holds. Returns the updated result."""
    steps = list(result.get("steps") or [])
    final = next((st for st in reversed(steps) if st.get("step") == "final_review"), {}) or {}
    total = _amount((final.get("data") or {}).get("total") or final.get("detail"))
    why = ""
    if str(payment_method or "").lower() != "upi":
        why = "placing an order is built for UPI (QR) only; card / net banking go through the person's own bank step"
    elif not hasattr(adapter, "place_order_upi_qr"):
        why = f"{adapter.name}: placing a UPI order is not built yet"
    elif not confirm_total or abs(_amount(confirm_total) - total) > 1.0:
        why = f"the confirmed total ({confirm_total or 'none'}) does not match the store's total (₹{total:,.2f})"
    if why:
        steps.append({"step": "place_order", "state": base.UNSUPPORTED, "detail": why, "store_words": "", "data": {}})
        return {**result, "steps": steps, "detail": f"Not placed: {why}."}
    placed = adapter.place_order_upi_qr(approved=True)
    d = placed.as_dict() if hasattr(placed, "as_dict") else dict(placed)
    steps.append(d)
    return {**result, "state": d.get("state"), "stopped_at": "place_order", "detail": d.get("detail"),
            "store_words": d.get("store_words", ""), "steps": steps, "qr": (d.get("data") or {}).get("qr_data_url", ""),
            "order_id": (d.get("data") or {}).get("order_id", ""), "total": total}


def _record(engine, store, account, product_url, product_name, quantity, owner, result, real: bool = False,
            address: Optional[dict] = None, payment_method: str = "") -> None:
    """A Test-only row in My Orders (listed with the test runs); a REAL placed (unpaid UPI) order is a normal row.
    24 Dec 2026 (Payment tests page): a Test-only row carries the payment method the test chose (was always '', so
    the run could not be shown under UPI / Card / Net Banking)."""
    try:
        engine.run_context = {"rehearsal": not real, "account": account, "product_name": product_name or product_url,
                              "product_url": product_url, "quantity": quantity,
                              "payment_method": "upi" if real else str(payment_method or "").strip().lower(),
                              "owner": owner, "final_total": result.get("total") or None,
                              # 19 Dec 2026 (live Samsung UPI row had no address): the address the run typed
                              "delivery_address": address or None}
        if real:
            engine.record_order("awaiting_upi_qr", "Awaiting UPI payment",
                                f"Order placed on {engine.brand} with UPI (QR shown, not paid). Order ID "
                                f"{result.get('order_id') or '(not shown)'}. Nothing was paid.")
            return
        words = f" Store says: '{result.get('store_words')}'." if result.get("store_words") else ""
        detail = (f"Test checkout (brand store) stopped at '{result.get('stopped_at')}' with {result.get('state')}: "
                  f"{result.get('detail') or ''}.{words}")[:900]
        if result.get("state") == base.FINAL_STEP:
            engine.record_order("rehearsed", "Rehearsed (Test only)", detail)
        elif result.get("state") == base.NEEDS_ACCOUNT:
            engine.record_order("error", "Needs a signed-in account", detail)
        else:
            engine.record_order("error", "Not placed", detail)
    except Exception:  # noqa: BLE001
        pass
    finally:
        engine.run_context = None
