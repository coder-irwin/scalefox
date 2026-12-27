"""Real orders on the brand stores through the marketplaces' machinery (19 Dec 2026, Phase 2 brand-store checkout).

unified_automation._pipeline_target routes a brand store here (run_brand_pipeline), so /start, bulk buying
(bulk_runner.run_one_order) and the approval guard (pipeline_call -> review_guard.guarded) work as for the 5
marketplaces. This runs the store adapter (base.run_checkout, the same steps as the Test checkout in service.py) on the
engine's own Chrome profile up to the last page before payment, then hands over to the payment processor
(payment_systems.handle_platform_payment -> brand_payment.BrandPaymentSystem). Every non-OK step becomes a clear error
for handle_pipeline_error (the Orders row says what the store said); nothing is ordered on any error path.
"""
from __future__ import annotations

from typing import Any, Dict

from . import base, service

# what a non-OK adapter state means for the person (handle_pipeline_error records it as the row's reason)
STATE_WORDS = {
    base.NEEDS_ACCOUNT: "needs a signed-in account",
    base.STORE_REFUSED: "refused",
    base.UNSUPPORTED: "is not built yet",
    base.PAGE_CHANGED: "page changed (the expected control was not found)",
    base.FAILED: "stopped",
}


def step_error(brand: str, result: Dict[str, Any], guest_contact: bool = False) -> Exception:
    """The exception for a run_checkout result that did not reach FINAL_STEP."""
    state = str(result.get("state") or base.FAILED)
    step = str(result.get("stopped_at") or "?")
    detail = str(result.get("detail") or "").strip().rstrip(".")
    words = str(result.get("store_words") or "").strip()
    said = f" {brand} says: '{words[:200]}'." if words else ""
    if step == "stop":
        from unified_automation import AutomationCancelled
        return AutomationCancelled("Automation was stopped.")
    if state == base.NEEDS_ACCOUNT:
        why = ("" if guest_contact else " No guest checkout was possible: it needs the chosen address's name and mobile "
               "and the approved guest email (data/guest_contact.json).")
        return RuntimeError(f"{brand} needs a signed-in account at '{step}': {detail}.{said}{why} Sign the profile in on "
                            "Account Setup. Nothing was ordered.")
    if state == base.STORE_REFUSED:
        return RuntimeError(f"{brand} refused at '{step}': {detail}.{said} Nothing was ordered.")
    if state == base.UNSUPPORTED:
        return RuntimeError(f"{brand}: the '{step}' step is not built yet ({detail}).{said} Nothing was ordered.")
    if state == base.PAGE_CHANGED:
        return RuntimeError(f"{brand}'s page changed at '{step}' (the expected control was not found): {detail}.{said} "
                            "Nothing was ordered.")
    return RuntimeError(f"{brand} checkout stopped at '{step}': {detail or state}.{said} Nothing was ordered.")


def signed_out_message(brand: str) -> str:
    return f"{brand} signed this profile out. Sign in again in Account Setup. Nothing was ordered."


def listed_signed_in(brand_key: str, account: int) -> bool:
    """Account Setup lists this profile as signed in on the store (account_setup's sign-in record)."""
    try:
        import account_setup
        return account_setup.signin_state(brand_key, int(account)).get("signed_in") is True
    except Exception:  # noqa: BLE001
        return False


def _note_signed_out(brand_key: str, account: int) -> None:
    """Account Setup shows the sign-out the checkout found (bookkeeping only; never affects the order)."""
    try:
        import time as _time
        import account_setup
        account_setup._set_signin(brand_key, int(account), signed_in=False,
                                  checked_at=_time.strftime("%Y-%m-%d %H:%M:%S"),
                                  detail="checkout found the store's sign-in page")
    except Exception:  # noqa: BLE001
        pass


def own_address_refusal(brand: str, adapter_cls) -> str:
    """'' when the store can order to the profile's own saved address, else why not (said before anything opens)."""
    if getattr(adapter_cls, "own_address_ok", False):
        return ""
    return (f"{brand} cannot use the profile's own saved address: orders on {brand} go through its guest checkout, "
            f"which needs an address typed in. Choose a delivery address from the address book for {brand}. "
            "Nothing was ordered.")


def run_order(engine, brand_key: str, req: Dict[str, Any]) -> None:
    """One real (or Test-only) order on a brand store. Ends via finish_flow (payment step) or handle_pipeline_error."""
    import unified_automation as ua
    from payment_systems import PAYMENT_METHODS_BY_PLATFORM, get_payment_system, handle_platform_payment
    from payment_systems.brand_payment import tidy   # decline-only pop-up closing + save-card boxes, every step

    account, quantity = int(req["account"]), int(req.get("quantity") or 1)
    product_name, product_url = req["product_name"], str(req.get("product_url") or "")
    options = dict(req.get("_adapter_options") or {})   # tests only (wait_s, allow_any_host); never from a request
    try:
        with engine.lock:
            engine.state.update(status="running", current_step=1, progress=10, account=account, error=None,
                                notification=None)
        engine.log(f"Initiating {engine.brand} checkout for profile {account} (brand store, {req['payment_method']}"
                   f"{', Test only' if req.get('rehearsal') else ''})...", "START")
        adapter_cls = base.adapter_for(brand_key)
        if adapter_cls is None:
            raise RuntimeError(f"The {engine.brand} checkout adapter is not available. Nothing was ordered.")
        # 27 Dec 2026 (edge-case review R3 P1-1, fix FA-8): "each profile's own saved address" sent no address at all, so
        # Samsung failed with a misleading "needs pincode, house and area" and Apple stopped at the sign-in page.
        # Samsung now keeps the account's selected saved address (checked); Apple (guest only) is refused up front.
        own = bool(req.get("own_address")) and not req.get("delivery_address")
        if own and own_address_refusal(engine.brand, adapter_cls):
            raise RuntimeError(own_address_refusal(engine.brand, adapter_cls))
        if not (product_url.startswith("https://") or options.get("allow_any_host")):
            raise RuntimeError(f"A {engine.brand} product link (https://...) is needed to order on the store. "
                               "Nothing was ordered.")
        ua._cancel_point(engine)
        # like the Test checkout: open the profile on a blank page, the adapter loads the product with its own limits
        driver = engine.launch_browser(account, "data:,")
        if engine.cancel_event.is_set():
            ua._cancel_after_launch(engine, driver)
        try:
            driver.set_page_load_timeout(45)
        except Exception:  # noqa: BLE001
            pass
        ctx = engine.run_context if isinstance(engine.run_context, dict) else {}
        own_pins = [str(p) for p in (ctx.get("own_address_pins") or []) if p]
        address = req.get("delivery_address") or ({"own_address": True, "own_address_pins": own_pins} if own else {})
        # "rehearsal": a Test-only run never saves a new address on the store (the vivo / OPPO / Mi adapters read it)
        request = {"account": account, "product_url": product_url, "quantity": quantity,
                   "gst_number": req.get("gst_number", ""), "gst_business_name": req.get("gst_business_name", ""),
                   "rehearsal": bool(req.get("rehearsal")), "own_address_pins": own_pins, **options}
        adapter = adapter_cls(driver, engine.log, request)
        engine.brand_adapter = adapter   # the payment processor continues on the same adapter (same page state)
        # 27 Dec 2026 (coordinator decision, edge-case review R3 P1-2, fix FA-6): a profile Account Setup lists as signed
        # in NEVER falls back to guest checkout by itself (its order would go under the shared guest email); only an
        # order that explicitly chose guest mode (guest_checkout: true) may continue as a guest then.
        signed_in_listed = listed_signed_in(brand_key, account)
        explicit_guest = req.get("guest_checkout") is True
        contact = (service.guest_contact(address) if getattr(adapter_cls, "guest_checkout", False) and not own
                   and (explicit_guest or not signed_in_listed) else None)
        variant = req.get("variant") or service.for_store(brand_key, service.variant_from_title(product_name))
        with engine.lock:
            engine.state.update(current_step=2, progress=25)
        result = base.run_checkout(adapter, product_url, variant=variant or None, quantity=quantity,
                                   pincode=str(address.get("pincode") or ""),
                                   keep_title=base.EMPTY_CART, stop=engine.cancel_event.is_set, address=address,
                                   gst_number=req.get("gst_number", ""),
                                   gst_business_name=req.get("gst_business_name", ""),
                                   allow_guest=bool(contact), contact=contact,
                                   between=lambda _res: tidy(driver, engine, engine.brand))
        if any(st.get("step") == "continue_as_guest" and st.get("state") == base.OK for st in result.get("steps") or []):
            # a guest order never marks the profile "signed in" (review_guard._note_signed_in reads this)
            if isinstance(engine.run_context, dict):
                engine.run_context["guest_checkout"] = True
        if result.get("state") != base.FINAL_STEP:
            if result.get("state") == base.NEEDS_ACCOUNT and signed_in_listed and not explicit_guest:
                _note_signed_out(brand_key, account)
                raise RuntimeError(signed_out_message(engine.brand))
            raise step_error(engine.brand, result, guest_contact=bool(contact))
        final = next((s for s in reversed(result.get("steps") or []) if s.get("step") == "final_review"), {}) or {}
        total = str((final.get("data") or {}).get("total") or "")
        if total and isinstance(engine.run_context, dict):
            engine.run_context["checkout_total_text"] = total.replace(" ", "")
        with engine.lock:
            engine.state.update(current_step=4, progress=80)
        engine.log(f"{engine.brand}: reached the last page before payment{' (total ' + total + ')' if total else ''}.",
                   "SUCCESS")
        ua._cancel_point(engine)
        method = str(req["payment_method"] or "").strip().lower()
        if method in PAYMENT_METHODS_BY_PLATFORM.get(brand_key, []):
            handle_platform_payment(platform=brand_key, driver=driver, engine=engine, product_name=product_name,
                                    payment_method=method, upi_id=req.get("upi_id", ""),
                                    card_index=int(req.get("card_index") or 0), quantity=quantity,
                                    gst_number=req.get("gst_number", ""))
        else:
            # a method the order window does not offer here (e.g. a bulk plan with COD): the processor says why in the
            # store's own words (COD -> 'COD not available' row) instead of a generic 'not supported'
            get_payment_system(brand_key).process_payment(driver, engine, product_name, payment_method=method,
                                                          card_index=int(req.get("card_index") or 0))
    except Exception as exc:  # noqa: BLE001
        engine.handle_pipeline_error(exc)
    finally:
        engine.brand_adapter = None
