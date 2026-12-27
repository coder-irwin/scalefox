"""Bulk "fill" mode (15 Dec 2026, client request): buy the most a profile allows, then switch to the next profile by
itself, until the total is bought or every ticked profile is used up.

How it decides, order by order (nothing is planned up front):
- start each profile at the largest quantity allowed per order (store rule + value caps + the user's maximum);
- the store accepted the order (or a rehearsal reached the last button): stay on this profile for the next order,
  up to `max_orders_per_profile`;
- the store refused the QUANTITY or VALUE ("kept the quantity at 3", "Maximum quantity", UPI ₹1,00,000, COD for N units):
  retry the same profile with fewer units (the number the store names, else half);
- the store refused the PROFILE (COD off, not signed in, no address, item unavailable, anything else): next profile;
- an order that may have been placed but was not confirmed (REQUIRES_REVIEW), or Stop: the whole batch stops.

Each order runs through bulk_runner.run_batch (one order at a time), so approvals, UPI/bank waiting, retries,
rehearsals, evidence and the bulk_items records work exactly as in a planned bulk run.
"""
from __future__ import annotations

import re
from typing import Any, Callable, Dict, List, Optional

import bulk_runner
import store_answers

QUANTITY_REFUSAL = re.compile(
    r"quantity|maximum|max(imum)? \d+|only \d+|for \d+ units|units? per order|kept the quantity|exceed|"
    r"1,00,000|₹1 lakh|value|over ₹|limit|"
    # 15 Dec 2026 (Amazon, 10 phones = ₹1,13,330): "Amazon shows no UPI option for this order" = UPI's ₹1 lakh limit
    r"no upi option for this order|upi not offered", re.I)
# the store refused the PAYMENT METHOD on this profile (not the quantity): try the profile's next method
METHOD_REFUSAL = re.compile(r"not available|unavailable|did not (offer|show)|does not offer|no cash on delivery|"
                            r"online payment only|needs an online advance|advance", re.I)
# the profile cannot take the GST invoice the order asks for (16 Dec 2026: Flipkart "GST invoice form ... not found";
# Amazon "GST invoice requested ... needs an Amazon Business account")
# (all stores' own messages: Flipkart form / field / "did not show GSTIN", JioMart "no 'Add GSTIN' option" / "did not
# accept GSTIN", Reliance "offers no GST invoice" / "did not accept GSTIN", Amazon "GST invoice requested ... Business")
GST_REFUSAL = re.compile(r"\bGST(IN)?\b", re.I)
# the chosen delivery address could not be set on this profile (16 Dec 2026 19:07, Amazon): not a quantity problem
ADDRESS_STEP = re.compile(r"delivery address|address list|new-address form|Deliver to this address|does not show the chosen address", re.I)
# the item cannot be bought on this profile at all (stock / location) - fewer units would not help
# 18 Dec 2026 22:44 (Phase 1, Croma): "is not available for delivery to PIN 110001: 'Not Available for your pincode'" fell
# through to METHOD_REFUSAL ('not available') and the run said "CARDS was refused ... choose another payment method"
UNAVAILABLE = re.compile(r"currently unavailable|out of stock|sold out|not deliverable|unavailable for the selected pin|"
                         r"not available for (?:delivery|your pin ?code)|not available for delivery to pin", re.I)
# The ITEM's own quantity limit (the store's quantity control stopped there), the same on every profile:
# "Flipkart kept the quantity at 2, not 3", "Amazon kept the quantity at 1, not 5".
ITEM_KEPT_AT = re.compile(r"(?:kept|stopped) the quantity at (\d+)", re.I)
# The store's quantity control could not be set to Q at all ("...could be set and verified at 5"): the item takes < Q.
ITEM_NOT_SETTABLE = re.compile(r"quantity control that could be set and verified at (\d+)", re.I)
OUT_OF_STOCK = re.compile(r"out of stock|sold out|currently unavailable", re.I)
UNNAMED_LIMIT = re.compile(r"reached the purchase limit|maximum allowable", re.I)
# Only refusals about the CHOSEN delivery PIN (same on every profile). Never Flipkart's product-page "not deliverable to this
# account's saved address": that is each account's own default address and differs per profile (23:11 live regression:
# the run stopped after profiles 1-2 although profile 3's address is 110001).
NOT_AT_PIN = re.compile(r"not available for delivery to pin|not available for your pin ?code|unavailable for the selected pin", re.I)
# 17 Dec 2026: the store itself not answering (cart page never loads) is the same on every profile
NOT_DELIVERABLE = re.compile(r"not deliverable", re.I)
STORE_NOT_ANSWERING = re.compile(r"cart page did not finish loading|not answering right now", re.I)
# 17 Dec 2026 22:11-22:27 live (client, Amazon card): the store's card PAGE did not move ('Use this payment method stayed
# unavailable', 'add-card popup did not open', billing address not accepted) and the run retried the same profile with
# 1 unit instead of 3: fewer units cannot fix a page step, and the client's order got split. Next profile instead.
CARD_STEP = re.compile(r"use this payment method stayed unavailable|add-card popup (did not open|stayed open)|"
                       r"billing address, but use this address was not accepted", re.I)
CARD_NOT_SAVED = re.compile(r"did not open the bank page for the card|did not add the card|could not enter the cvv|card ending in \d{4} is not saved on this", re.I)
STORE_NAMED_QTY = re.compile(r"(?:kept the quantity at|stopped the quantity at|at most|maximum(?: quantity)?(?: of| is)?|only|up to)\s+(\d+)", re.I)
# 18 Dec 2026 (client, sets; CLIENT_FLOWS #3/#7/#21): the ITEM's per-order limit as the store itself NAMED it - "Flipkart
# kept the quantity at 2", "Amazon allows at most 1 per order" (Amazon's 'purchase limit ... maximum allowable' page, see
# heal.amazon_checkout_interruptions), "maximum 2 units per order". Stricter than STORE_NAMED_QTY: "only 3 left" (stock)
# is not a per-order limit. A named limit splits the remaining units at once (5 -> 2+2+1) instead of one run per size.
ITEM_NAMED_LIMIT = re.compile(
    r"(?:kept|stopped) the quantity at (\d+)"
    r"|allows? (?:at most|only|up to|a maximum of) (\d+)(?: units?| items?| of (?:this|these) items?)? per (?:order|customer)"
    r"|(?:at most|max(?:imum)?(?: of)?|limit(?: of| is)?|only|up to) (\d+) (?:units? |items? |pieces? |qty )?"
    r"(?:of this item )?per (?:order|customer)", re.I)


def named_item_limit(detail: str, quantity: Optional[int] = None) -> Optional[int]:
    """The item's per-order limit the store named in `detail` (below the refused `quantity`), else None."""
    found = [int(g) for m in ITEM_NAMED_LIMIT.finditer(detail or "") for g in m.groups() if g]
    found = [n for n in found if n >= 1 and (quantity is None or n < quantity)]
    return max(found) if found else None


def split_units(total: int, size: int) -> List[int]:
    """Orders of `size` units (the last takes the rest): split_units(5, 2) -> [2, 2, 1]."""
    total, size = max(0, int(total)), max(1, int(size))
    return [size] * (total // size) + ([total % size] if total % size else [])


def describe_split(total: int, size: int) -> str:
    """'3 orders (2+2+1)', '1 order of 2', '10 orders (9 x 2 + 1 x 1)'."""
    parts = split_units(total, size)
    if len(parts) == 1:
        return f"1 order of {parts[0]}"
    if len(parts) <= 5:
        return f"{len(parts)} orders ({'+'.join(map(str, parts))})"
    full, rest = total // size, total % size
    return f"{len(parts)} orders ({full} x {size}" + (f" + 1 x {rest})" if rest else ")")


def next_quantity(detail: str, quantity: int) -> Optional[int]:
    """Fewer units after a quantity/value refusal, or None when the refusal is about the profile, not the quantity."""
    if quantity <= 1 or not QUANTITY_REFUSAL.search(detail or ""):
        return None
    named = [int(n) for n in STORE_NAMED_QTY.findall(detail or "") if 0 < int(n) < quantity]
    if named:
        return max(named)
    return quantity - 1 if quantity <= 4 else max(1, quantity // 2)  # small orders step down 3 -> 2 -> 1


# 17 Dec 2026 18:44 (owner: "why are you looping"): Reliance profile 5 failed at the same step (no contact email for
# Reliance's address form) on every run and cost ~90 s each time before the next profile was tried. A profile that
# failed for a LASTING reason (signed out, the account cannot take the chosen address / its form) is skipped for a few
# hours; never all profiles (then every profile is tried as before).
LASTING_FAILURE = re.compile(r"did not show its OTP screen|is not logged in|log in once|asks for an email|"
                             r"add-address form has no field|did not accept the new address|"
                             r"does not show the chosen address", re.I)
# 27 Dec 2026 (H9 F7): an ADDRESS refusal belongs to (profile, address), not to the profile: the skip after "Amazon's
# checkout does not show the chosen address (Home Delhi)" carried over to the next Buy with another address. Those
# blocks now carry the address and skip the profile only when the next Buy sends it to the SAME address. The profile
# reasons (signed out, no contact email for the store's address form) still skip it for every address.
PROFILE_LASTING = re.compile(r"did not show its OTP screen|is not logged in|log in once|asks for an email", re.I)
# 28 Dec 2026 (live, test install): "the delivery address could not be set (...)" is bulk's OWN wrapper around every
# address-step failure, so it blocked Amazon profile 1 for 3 h after the app's own click missed ("Amazon showed no
# 'Deliver to this address' button"). Only the store's answers block now: it did not accept the address, its form has
# no such field, or it shows another address after the choice. A control the app did not find never blocks.
ADDRESS_LASTING = re.compile(r"add-address form has no field|did not accept the new address|"
                             r"does not show the chosen address", re.I)
BLOCK_HOURS = 3.0
# 18 Dec 2026 (demo prep): Croma profiles 1-2 were signed out since 15 Dec and cost ~1 min each on EVERY Croma run (a
# 3-hour skip ran out between runs). Signed out does not fix itself: 12 hours, cleared at once by a successful sign-in
# check (clear_block, called from account_setup when the profile is seen signed in).
SIGNED_OUT = re.compile(r"did not show its OTP screen|is not logged in|not signed in|log in once|sign-in did not complete", re.I)
SIGNED_OUT_BLOCK_HOURS = 12.0


def _blocks_path():
    import os
    from pathlib import Path
    import app_paths
    return app_paths.env_path("SALEFOX_PROFILE_BLOCKS", "accounts", "profile_blocks.json")


def _load_blocks() -> Dict[str, Any]:
    import json
    try:
        return json.loads(_blocks_path().read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return {}


def address_key(req: Optional[Dict[str, Any]]) -> str:
    """Which delivery address an order request uses ('' = none chosen / unknown): the address-book id, else its
    label + PIN; 'own' for the profile's own saved address on the store."""
    req = req or {}
    a = req.get("delivery_address")
    if isinstance(a, dict) and a:
        return str(a.get("id") or "") or f"{a.get('label') or a.get('name') or ''}|{a.get('pincode') or ''}"
    if req.get("own_address") or str(req.get("address_mode") or "") == "own":
        return "own"
    return str(req.get("address_id") or "")


def _address_label(req: Optional[Dict[str, Any]]) -> str:
    try:
        import delivery_addresses
        return delivery_addresses.choice_label((req or {}).get("delivery_address"), bool((req or {}).get("own_address")))
    except Exception:  # noqa: BLE001
        a = (req or {}).get("delivery_address")
        return str(a.get("label") or "") if isinstance(a, dict) else ""


def _skip_known_blocked(brand_key: str, profiles: List[int], log: List[str],
                        address_of: Optional[Callable[[int], Optional[str]]] = None,
                        skipped_out: Optional[List[str]] = None) -> List[int]:
    """Profiles without a live block. A block for an ADDRESS refusal (H9 F7) skips the profile only when
    address_of(profile) is that same address; an unknown address never skips (tried rather than guessed)."""
    import time as _t
    blocks = _load_blocks()
    now = _t.time()
    keep, skipped = [], []
    for profile in profiles:
        b = blocks.get(f"{brand_key}:{profile}")
        live = bool(b) and float(b.get("until", 0)) > now
        if live and b.get("address"):
            try:
                current = address_of(profile) if address_of else None
            except Exception:  # noqa: BLE001
                current = None
            live = bool(current) and current == b["address"]
        if live:
            skipped.append((profile, b))
        else:
            keep.append(profile)
    if not keep:
        return list(profiles)
    for profile, b in skipped:
        until = _t.strftime("%H:%M", _t.localtime(float(b["until"])))
        where = f" with the address {b['address_label']}" if b.get("address_label") else ""
        log.append(f"profile {profile} skipped: it failed{where} at {b.get('at', '?')} ({str(b.get('reason', ''))[:90]}); "
                   f"it is tried again after {until}.")
        if skipped_out is not None:
            skipped_out.append(f"profile {profile}{where} (failed at {b.get('at', '?')}; tried again after {until})")
    return keep


def clear_block(brand_key: str, profile: int, why: str = "") -> bool:
    """Remove a profile from the skip list at once (e.g. the sign-in check saw it signed in). Never raises."""
    import json
    try:
        blocks = _load_blocks()
        key = f"{brand_key}:{profile}"
        if key not in blocks:
            return False
        blocks.pop(key)
        path = _blocks_path()
        path.write_text(json.dumps(blocks, indent=1), encoding="utf-8")
        return True
    except Exception:  # noqa: BLE001
        return False


def _record_blocks(brand_key: str, log: List[str], addresses: Optional[Dict[Any, str]] = None,
                   address_labels: Optional[Dict[Any, str]] = None) -> None:
    """addresses: profile -> address_key of the order that failed (H9 F7). An address refusal is recorded only with
    its address (unknown address = not recorded); a profile reason (signed out, no email) blocks every address."""
    import json, os, time as _t
    if os.environ.get("SALEFOX_PROFILE_BLOCKS_OFF"):
        return
    addresses = {str(k): v for k, v in (addresses or {}).items()}
    address_labels = {str(k): v for k, v in (address_labels or {}).items()}
    found = {}
    for line in log:
        m = re.match(r"order \d+: profile (\d+)\b(.*)", line)
        if not m:
            continue
        reason = m.group(2).strip(" :;")[:200]
        if PROFILE_LASTING.search(m.group(2)):
            found[m.group(1)] = (reason, "", "")
        elif ADDRESS_LASTING.search(m.group(2)) and addresses.get(m.group(1)):
            found[m.group(1)] = (reason, addresses[m.group(1)], address_labels.get(m.group(1), ""))
    if not found:
        return
    blocks = _load_blocks()
    now = _t.time()
    for profile, (reason, address, label) in found.items():
        hours = SIGNED_OUT_BLOCK_HOURS if SIGNED_OUT.search(reason) else BLOCK_HOURS
        blocks[f"{brand_key}:{profile}"] = {"reason": reason, "at": _t.strftime("%H:%M"), "until": now + hours * 3600,
                                            **({"address": address, "address_label": label} if address else {})}
    try:
        path = _blocks_path(); path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(blocks, indent=1), encoding="utf-8")
    except Exception:  # noqa: BLE001
        pass


def _save_named_limit(brand_key: str, batch: Dict[str, Any], most: int, detail: str) -> None:
    """Remember the item's named limit (store_answers.save_item_limit, 24 h) for the next Buy; never raises."""
    try:
        store_answers.save_item_limit(brand_key, batch.get("product_url", ""), batch.get("product_name", ""), most, detail)
    except Exception:  # noqa: BLE001
        pass


def _set_size(batch: Dict[str, Any]) -> Optional[int]:
    """The units per order the person chose (one-box Buy: 1 = one by one, N = sets of N); None = not given."""
    try:
        n = int(batch.get("units_per_order") or 0)
    except (TypeError, ValueError):
        return None
    return n if n >= 1 else None


# ---------------------------------------------------------------------------
# 18 Dec 2026 (report A #7, research D (b) #1): only placed / paid units are 'done'; a unit submitted at the store's
# payment step but not paid is 'awaiting payment'. A card the bank refused is never tried again in the batch.
# ---------------------------------------------------------------------------

_STATE_WORD = {"CONFIRMED": "placed", "SUBMITTED": "submitted, awaiting payment", "REHEARSED": "rehearsed"}


def _tally(batch: Dict[str, Any], state: str, quantity: int) -> None:
    """Count one accepted order: units_done = placed / paid only; units_awaiting_payment = submitted, not paid."""
    tally = batch.setdefault("_fill_tally", {"CONFIRMED": [0, 0], "SUBMITTED": [0, 0]})
    if state in tally:
        tally[state][0] += 1
        tally[state][1] += int(quantity)
    batch["orders_done"], batch["units_done"] = tally["CONFIRMED"]
    batch["orders_awaiting_payment"], batch["units_awaiting_payment"] = tally["SUBMITTED"]


def _done_text(batch: Dict[str, Any], total_units: int, remaining: int) -> str:
    """'2 of 5 units placed' / '1 of 5 units placed, 2 awaiting payment' / '3 of 5 units rehearsed (nothing ordered)'."""
    if batch.get("rehearsal"):
        return f"{total_units - remaining} of {total_units} units rehearsed (nothing ordered)"
    placed, waiting = int(batch.get("units_done") or 0), int(batch.get("units_awaiting_payment") or 0)
    return f"{placed} of {total_units} units placed" + (f", {waiting} awaiting payment" if waiting else "")


def _all_word(batch: Dict[str, Any]) -> str:
    """How a fully handled batch reads: 'done' only when every unit was placed."""
    if batch.get("rehearsal"):
        return "rehearsed (nothing ordered)"
    waiting = int(batch.get("units_awaiting_payment") or 0)
    if waiting:
        return f"handled ({int(batch.get('units_done') or 0)} placed, {waiting} awaiting payment)"
    return "done"


# 27 Dec 2026 (Phase B): vivo / OPPO / Mi create the order before payment. A unit whose payment failed after that left an
# unpaid order on the store account: the SAME profile is never tried again (fewer units / the next card would place a
# second order there); the run notes it and goes to the next profile.
UNPAID_LEFT = re.compile(r"unpaid order left on|an unpaid order may exist| exists unpaid|order may exist unpaid", re.I)


def _unpaid_note(engine, result: Dict[str, Any], detail: str, index: int, profile: int) -> str:
    """'' unless this unit left an unpaid order on the store; else the run-log line for it."""
    got = result.get("unpaid_store_order") if isinstance(result, dict) else None
    if not isinstance(got, dict) and not UNPAID_LEFT.search(detail or ""):
        return ""
    store = (got or {}).get("store") or str(getattr(engine, "brand", "") or "the store")
    oid = (got or {}).get("order_id") or ""
    if not isinstance(got, dict) and "may exist" in (detail or "").lower():
        # (27 Dec 2026) not known for sure: e.g. a marketplace QR / bank wait that expired after the final press
        return (f"order {index}: profile {profile}: an unpaid order may exist on {store} (check its My Orders). This "
                "profile is not tried again; next profile.")
    return (f"order {index}: profile {profile}: unpaid order left on {store}{' (' + oid + ')' if oid else ''}; it closes "
            "by itself. This profile is not tried again; next profile.")


def _with_card(batch: Dict[str, Any], req: Dict[str, Any]) -> Dict[str, Any]:
    """The order request with the batch's current card (after a bank refusal moved it to the next card)."""
    over = batch.get("_card_override") or {}
    return {**req, **over} if over else req


def _card_decision(engine, batch: Dict[str, Any], req: Dict[str, Any], state: str, detail: str) -> Optional[str]:
    """'stop' (the bank refused the card and no other card is set: batch['_card_stop'] has the message), 'switched'
    (the next card is set; run the same order again) or None (not a card refusal)."""
    if state in ("CONFIRMED", "REHEARSED", "SUBMITTED"):
        return None
    if batch.get("_card_stop"):
        return "stop"  # run_batch already stopped on the refused card
    if state != "FAILED":
        return None
    refusal = bulk_runner.card_refused(engine, batch, req, detail)
    if not refusal:
        return None
    return "switched" if refusal["switched"] else "stop"


def _note_address(batch: Dict[str, Any], profile: int, req: Dict[str, Any]) -> None:
    """The address this profile's order used (H9 F7: an address refusal is remembered with its address)."""
    batch.setdefault("_fill_addresses", {})[profile] = address_key(req)
    batch.setdefault("_fill_address_labels", {})[profile] = _address_label(req)


def _not_started(engine, batch: Dict[str, Any], index: int, profile: int, quantity: int, exc: Exception,
                 method: str = "") -> None:
    """H9 F8: the order request was refused before the store was opened (e.g. the chosen card was removed from Account
    Setup after Buy): a FAILED bulk row with the reason, and the end message names it."""
    detail = str(exc).strip() or type(exc).__name__
    batch["orders_planned"] = max(int(batch.get("orders_planned") or 0), index)
    bulk_runner.record_unstarted(engine, batch, index, profile, quantity, detail, method)
    batch.setdefault("_fill_not_started", []).append((profile, detail))


_PLACED_STATES = ("CONFIRMED", "REHEARSED", "SUBMITTED")


def _not_started_note(batch: Dict[str, Any]) -> str:
    """' Not ordered on profile 2: <reason>.' for the orders refused before the store was opened ('' when none)."""
    placed = {r.get("account") for r in batch.get("results") or [] if str(r.get("state") or "").upper() in _PLACED_STATES}
    seen, parts = set(), []
    for profile, detail in batch.get("_fill_not_started") or []:
        if profile in seen or profile in placed:
            continue
        seen.add(profile)
        detail = re.sub(rf"^profile {profile}:\s*", "", detail, flags=re.I)  # (make_req's own 'Profile N: ' prefix)
        parts.append(f"profile {profile}: {detail.rstrip('. ')[:180]}")
    return (" Not ordered on " + "; ".join(parts) + ".") if parts else ""


def _shortfall_advice(batch: Dict[str, Any]) -> str:
    """The end of a 'not all units placed' message: when every profile that did not order was refused before the
    store was opened (H9 F8: a removed card), 'sign in more profiles' is not the answer."""
    not_started = {p for p, _ in batch.get("_fill_not_started") or []}
    tried = {r.get("account") for r in batch.get("results") or [] if r.get("status") != "not_started"}
    placed = {r.get("account") for r in batch.get("results") or [] if str(r.get("state") or "").upper() in _PLACED_STATES}
    if not_started and not (tried - placed - not_started):
        return " Fix that and press Buy again for the rest."
    return " Sign in more profiles or choose another payment method."


def run_fill_batch(engine, brand_key: str, batch: Dict[str, Any], profiles: List[int], total_units: int,
                   start_quantity: int, make_req: Callable[..., Dict[str, Any]],
                   max_orders_per_profile: int = 5, run_batch: Callable[..., Dict[str, Any]] = bulk_runner.run_batch,
                   methods: Optional[List[str]] = None, start_by_method: Optional[Dict[str, int]] = None,
                   tries_per_profile: Optional[int] = None, probe_max: Optional[int] = None,
                   second_by_method: Optional[Dict[str, int]] = None,
                   ) -> Dict[str, Any]:
    """make_req(account, quantity, index[, method=]) -> a validated order request (raises on an invalid one).
    methods: payment methods in order of preference (15 Dec 2026): when a profile refuses one, the same profile is tried
    with the next before the batch moves on. UPI / net banking still stop for a person to pay."""
    log: List[str] = []

    def address_of(profile: int) -> Optional[str]:
        """The address this Buy sends the profile's order to (only asked for a profile with an address block)."""
        return address_key(make_req(profile, 1, 0)) or None

    skipped: List[str] = []
    profiles = _skip_known_blocked(brand_key, list(profiles), log, address_of=address_of, skipped_out=skipped)
    batch["fill"] = {"profiles": profiles, "log": log, "remaining": total_units}
    batch["_fill_active"] = True
    try:
        if tries_per_profile:
            out = _fill_probe(engine, brand_key, batch, profiles, total_units, make_req, run_batch, methods,
                              second_by_method or {}, log, tries_per_profile, probe_max or start_quantity,
                              max_orders_per_profile)
        else:
            out = _fill(engine, brand_key, batch, profiles, total_units, start_quantity, make_req, max_orders_per_profile,
                        run_batch, methods, start_by_method, log)
        if skipped and batch.get("status") not in ("running", "paused"):
            # H9 F7: the end message names the profiles left out because they failed before
            batch["message"] = (f"{batch.get('message') or ''} Skipped because they failed before: "
                                f"{'; '.join(skipped)}.").strip()
            try:
                bulk_runner._save_job(batch)
            except Exception:  # noqa: BLE001
                pass
        return out
    except Exception as exc:  # noqa: BLE001  16 Dec 2026 (owner): never leave the run "RUNNING" after an app error
        why = bulk_runner.outcomes().plain_browser_error(str(exc), getattr(engine, "brand", ""), nothing_ordered=False)
        batch.update(status="failed", current=None,
                     message=(f"The run stopped on an app error ({why[:160]}). Orders already placed are in the "
                              "Orders table; press Buy again for the rest."))
        try:
            engine.log(f"Bulk fill error: {exc!r}", "ERROR")
        except Exception:  # noqa: BLE001
            pass
        return batch
    finally:
        try:
            _record_blocks(brand_key, log, batch.get("_fill_addresses"), batch.get("_fill_address_labels"))
        except Exception:  # noqa: BLE001
            pass
        batch["_fill_active"] = False
        try:
            bulk_runner._save_job(batch)
        except Exception:  # noqa: BLE001
            pass


def _fill(engine, brand_key, batch, profiles, total_units, start_quantity, make_req, max_orders_per_profile, run_batch,
          methods, start_by_method, log):
    methods = list(methods or [])
    starts = dict(start_by_method or {})
    remaining, index = total_units, 0
    stop = batch["_stop"]

    def note(text: str) -> None:
        log.append(text)
        batch["message"] = text
        try:
            engine.log(f"Bulk {batch['id']} (fill): {text}", "ACTION")
        except Exception:  # noqa: BLE001
            pass

    item_caps: Dict[str, int] = {}  # per method: a quantity the store refused for the ITEM caps the next profiles too

    def first_quantity(method: str) -> int:
        start = starts.get(method, start_quantity)
        cap = item_caps.get(method, 0)
        return max(1, min(start, cap) if cap else start)

    for profile in profiles:
        method_i = 0
        method = methods[0] if methods else ""
        quantity, orders_here, tried_one = first_quantity(method), 0, False
        refused_qty_here = glitch_retried = False
        while remaining > 0 and orders_here < max_orders_per_profile and not stop.is_set():
            quantity = min(quantity, remaining)
            index += 1
            try:
                req = make_req(profile, quantity, index, method=method) if methods else make_req(profile, quantity, index)
            except Exception as exc:  # noqa: BLE001  (e.g. profile not set up)
                note(f"profile {profile} skipped: {exc}")
                _not_started(engine, batch, index, profile, quantity, exc, method)
                break
            req = _with_card(batch, req)
            _note_address(batch, profile, req)
            batch["orders_planned"] = index
            before = len(batch["results"])
            batch["max_retries"] = 1; run_batch(engine, brand_key, batch, [{**req, "_index": index}])
            result = batch["results"][-1] if len(batch["results"]) > before else {"state": batch.get("status"), "detail": batch.get("message", "")}
            stored = bulk_runner._item(batch["id"], index) or {}
            state = stored.get("status") or result.get("state")  # the record wins (an unpaid UPI order ends FAILED)
            detail = str(stored.get("detail") or result.get("detail") or "")
            if state in ("CONFIRMED", "REHEARSED", "SUBMITTED"):
                if refused_qty_here:
                    item_caps[method] = item_caps.get(method) or quantity  # first item-level limit for this method
                remaining -= quantity
                orders_here += 1
                _tally(batch, state, quantity)
                note(f"order {index}: profile {profile} took {quantity} unit(s){' by ' + method if method else ''} "
                     f"({_STATE_WORD.get(state, state.lower())}); {remaining} left.")
                batch["fill"]["remaining"] = remaining
                batch["status"] = "running"
                continue
            if state == "REQUIRES_REVIEW" or stop.is_set():
                batch["fill"]["remaining"] = remaining
                return batch  # run_batch already set the status and message
            # 27 Dec 2026 (review R4-F1): an unpaid order left on the store ends THIS profile first, before any card
            # decision (run_batch already recorded a refused card and set the next one; asking again here would mark
            # the NEW card as refused too)
            unpaid = _unpaid_note(engine, result, detail, index, profile)
            if unpaid:
                note(unpaid)
                if batch.get("_card_stop"):
                    batch["fill"]["remaining"] = remaining
                    batch.update(status="failed", message=f"{batch['_card_stop']} ({_done_text(batch, total_units, remaining)}.)")
                    return batch
                batch["status"] = "running"
                break
            card = _card_decision(engine, batch, req, state, detail)
            if card == "stop":
                batch["fill"]["remaining"] = remaining
                batch.update(status="failed", message=f"{batch['_card_stop']} ({_done_text(batch, total_units, remaining)}.)")
                return batch
            if card == "switched":
                note(f"order {index}: profile {profile}: the bank refused the card; the same {quantity} unit(s) again "
                     "with the next card.")
                batch["status"] = "running"
                continue
            if bulk_runner.RECOVERABLE.search(detail) and not bulk_runner.brand_final(detail) and not glitch_retried:
                # 15 Dec 2026 (Amazon 7): a page redraw / timeout is not a refusal; the order did not run through, so the
                # same profile gets one more try before the batch moves on.
                glitch_retried = True
                note(f"order {index}: profile {profile} hit a temporary page problem ({detail[:80]}); trying it again.")
                batch["status"] = "running"
                continue
            smaller = next_quantity(detail, quantity)
            named = named_item_limit(detail, quantity)
            if named:
                # 18 Dec 2026 (client sets): the store named the item's limit; every next order (this profile and the
                # next ones) is cut to it at once, not one failed order per smaller size
                smaller = named
                if not item_caps.get(method):  # the first limit named for this method (as on an accepted order)
                    item_caps[method] = named
                    _save_named_limit(brand_key, batch, named, detail)
                    note(f"the store allows at most {named} of this item per order: the {remaining} unit(s) left go as "
                         f"{describe_split(remaining, named)}.")
            if smaller:
                refused_qty_here = True
            if not smaller and quantity > 1 and not tried_one:
                # 15 Dec 2026 (Reliance): at 3 units the store page broke differently (no address shown) although the same
                # profiles pass at 1 unit. Before giving a profile up, always try a single unit once.
                smaller, tried_one = 1, True
            if smaller == 1:
                tried_one = True
            if smaller:
                note(f"order {index}: profile {profile} refused {quantity} unit(s) ({detail[:120]}); trying {smaller}.")
                quantity = smaller
                batch["status"] = "running"
                continue
            if method_i + 1 < len(methods) and METHOD_REFUSAL.search(detail):
                method_i += 1
                old_method, method = method, methods[method_i]
                note(f"order {index}: profile {profile} refused {old_method} ({detail[:100]}); trying {method} on it.")
                quantity, tried_one, refused_qty_here, glitch_retried = first_quantity(method), False, False, False
                batch["status"] = "running"
                continue
            note(f"order {index}: profile {profile} cannot take more ({detail[:140]}); switching profile.")
            batch["status"] = "running"
            break
        if remaining <= 0 or stop.is_set():
            break

    batch["fill"]["remaining"] = remaining
    if stop.is_set():
        batch.update(status="stopped", message=f"Stopped by user: {_done_text(batch, total_units, remaining)}.")
    elif remaining <= 0:
        word = _all_word(batch)
        batch.update(status="rehearsed" if batch.get("rehearsal") else "completed",
                     message=f"All {total_units} units {word} over {len({r.get('account') for r in batch['results'] if r.get('account')}) or 1} profile(s).")
    elif batch.get("_fill_not_started"):
        # H9 F8: a profile refused before the store was opened (e.g. its card was removed) was not 'used up'
        batch.update(status="failed", message=(f"{_done_text(batch, total_units, remaining)} ({remaining} left)."
                                                f"{_not_started_note(batch)}{_shortfall_advice(batch)}"))
    else:
        batch.update(status="failed", message=(f"{_done_text(batch, total_units, remaining)}; every ticked profile was used up "
                                                f"({remaining} left). Tick more profiles or another payment method."))
    try:
        bulk_runner._save_job(batch)
    except Exception:  # noqa: BLE001
        pass
    return batch


def _fill_probe(engine, brand_key, batch, profiles, total_units, make_req, run_batch, methods, second_by_method, log,
                tries_per_profile, probe_max, max_orders_per_profile):
    """One-box Buy (15 Dec 2026, owner after the demo): "open one account, see how many it takes - try the full number,
    at most 2 tries - order that many ONCE, then the next account".
    - try 1: the remaining quantity (at most `probe_max`, the most one order may hold);
    - try 2 (only if the store refused the quantity): the number the store names, else the limit learned before
      (start_by_method), else fewer units; a refusal that is not about the quantity gets one try with 1 unit;
    - an accepted order -> next profile (repeat orders on one Flipkart profile were cancelled by the seller: "as per
      seller policy restrictions applicable to this brand", 15 Dec 21:17);
    - an order nobody approved (approval timeout) ends the whole run: a person is needed, the next profile is not tried;
    - Stop ends the whole run."""
    methods = list(methods or [])
    gst_skipped: List[int] = []
    learned = dict(second_by_method or {})  # units that fit the highest total the store ACCEPTED (any profile)
    remaining, index = total_units, 0
    # 16 Dec 2026 (owner): the item's own limit (seen on any profile, or in the last 24 h) caps every try, so a store
    # that allows only 2 of this item is never asked for 5 again.
    url, name = batch.get("product_url", ""), batch.get("product_name", "")
    try:
        item_max = store_answers.item_limit(brand_key, url, name)
    except Exception:  # noqa: BLE001
        item_max = None
    if item_max:
        note_first = f"the store allows at most {item_max} of this item per order (seen before); every order starts at {item_max}."
    else:
        note_first = ""
    # 18 Dec 2026 (client: "20 as 4 orders x 5, or 1 by 1"): the units per order the person chose cap every order
    # (one by one = 1; before this the one-box Buy ignored it and probed up to the store's maximum)
    set_size = _set_size(batch)

    seen_kept: List[int] = []
    out_of_stock_streak = [0]
    pin_streak = [0]
    undeliverable_streak = [0]  # 19 Dec 2026: Flipkart 'not deliverable' on ~170 profiles in a row
    unnamed_low = {}  # profile -> lowest quantity refused with an unnamed limit (this run)
    store_down_streak = [0]
    card_fail_streak = [0]
    card_step_streak = [0]
    # 16 Dec 2026 18:44 (Flow 5, Amazon Galaxy M06): "no COD for 2 units; try fewer" then "no COD" at 1 unit on
    # profile 5, and the next profile started again at 2. The store's method answers carry over like quantity caps:
    method_refused_at_one: Dict[str, int] = {}  # method -> profiles in a row that refused it at 1 unit

    def learn_item_limit(detail, quantity):
        """The store named the item's limit. Limits can differ a little per account (15 Dec: JioMart 3, profile 8: 2),
        so the cap is the HIGHEST limit any profile showed: one stricter profile never lowers the others."""
        nonlocal item_max
        # 18 Dec 2026 (client sets): any limit the store NAMED counts (was only "kept the quantity at N"; Amazon's
        # "allows at most 1 per order" was missed, so every next profile tried the full set again and failed)
        named = named_item_limit(detail, quantity)
        unset = ITEM_NOT_SETTABLE.search(detail or "")
        if named:
            seen_kept.append(named)
            most = max(seen_kept)
        elif unset and not seen_kept:
            most = min(item_max or 10 ** 6, int(unset.group(1)) - 1)
        else:
            return
        if most >= 1 and most != item_max:
            item_max = most
            try:
                store_answers.save_item_limit(brand_key, url, name, most, detail)
            except Exception:  # noqa: BLE001
                pass
            if named:
                note(f"the store allows at most {most} of this item per order: the {remaining} unit(s) left go as "
                     f"{describe_split(remaining, most)} on the next profiles.")
            else:
                note(f"the store allows at most {most} of this item per order; the next profiles start at {most}.")

    stop = batch["_stop"]

    def note(text):
        log.append(text)
        batch["message"] = text
        try:
            engine.log(f"Bulk {batch['id']} (buy): {text}", "ACTION")
        except Exception:  # noqa: BLE001
            pass

    def end(status, message):
        batch["fill"]["remaining"] = remaining
        batch.update(status=status, message=message)
        try:
            bulk_runner._save_job(batch)
        except Exception:  # noqa: BLE001
            pass
        return batch

    if note_first:
        note(note_first)
    for profile in profiles:
        if remaining <= 0 or stop.is_set():
            break
        method_i = 0
        method = methods[0] if methods else ""
        orders_here = 0
        while remaining > 0 and orders_here < max_orders_per_profile and not stop.is_set():
            tries, glitch_retried = 0, False
            # every profile is checked from the full remaining number: limits can belong to the account, not only
            # to the item (QA 16 Dec: carrying one profile's limit to the next would buy fewer than possible)
            quantity = max(1, min(remaining, probe_max, item_max or probe_max, set_size or probe_max))
            placed = False
            while tries < tries_per_profile and not stop.is_set():
                index += 1
                try:
                    req = make_req(profile, quantity, index, method=method) if methods else make_req(profile, quantity, index)
                except Exception as exc:  # noqa: BLE001
                    note(f"profile {profile} skipped: {exc}")
                    _not_started(engine, batch, index, profile, quantity, exc, method)
                    tries = tries_per_profile
                    break
                req = _with_card(batch, req)
                _note_address(batch, profile, req)
                batch["orders_planned"] = index
                before = len(batch["results"])
                batch["max_retries"] = 1; run_batch(engine, brand_key, batch, [{**req, "_index": index}])
                result = batch["results"][-1] if len(batch["results"]) > before else {"state": batch.get("status"), "detail": batch.get("message", "")}
                stored = bulk_runner._item(batch["id"], index) or {}
                state = stored.get("status") or result.get("state")
                detail = str(stored.get("detail") or result.get("detail") or "")
                removed = [x for x in (engine.state.get("cart_removed") or []) if x]
                if removed:  # 18 Dec 2026 (Phase 2): the report lists what the cart clean-up took out of this profile's cart
                    note(f"order {index}: profile {profile}: cart clean-up removed {len(removed)} item(s) not in this order: "
                         + "; ".join(removed[:6]) + (" ..." if len(removed) > 6 else ""))
                if state in ("CONFIRMED", "REHEARSED", "SUBMITTED"):
                    remaining -= quantity
                    orders_here += 1
                    placed = True
                    method_refused_at_one[method] = 0
                    _tally(batch, state, quantity)
                    note(f"order {index}: profile {profile} took {quantity} unit(s){' by ' + method if method else ''} "
                         f"({_STATE_WORD.get(state, state.lower())}); {remaining} left.")
                    batch["fill"]["remaining"] = remaining
                    batch["status"] = "running"
                    break
                if state == "REQUIRES_REVIEW":
                    batch["fill"]["remaining"] = remaining
                    return batch  # run_batch set the status: a person must check the store
                if stop.is_set():
                    break
                unpaid = _unpaid_note(engine, result, detail, index, profile)  # (R4-F1: before any card decision)
                if unpaid:
                    note(unpaid)
                    if batch.get("_card_stop"):
                        return end("failed", f"{batch['_card_stop']} ({_done_text(batch, total_units, remaining)}.)")
                    batch["status"] = "running"
                    break
                card = _card_decision(engine, batch, req, state, detail)
                if card == "stop":
                    return end("failed", f"{batch['_card_stop']} ({_done_text(batch, total_units, remaining)}.)")
                if card == "switched":
                    note(f"order {index}: profile {profile}: the bank refused the card; the same {quantity} unit(s) "
                         "again with the next card.")
                    batch["status"] = "running"
                    continue  # not counted as a try: the card was the problem, not the profile
                if state == "CANCELLED":
                    # nobody approved it in time (or it was cancelled at the final step): a person is needed
                    return end("stopped", f"Order {index} (profile {profile}, {quantity} unit(s)) was not approved, so "
                                          f"the run stopped here: {_done_text(batch, total_units, remaining)}. "
                                          "Nothing else was ordered; press Buy again when you are ready to approve.")
                if STORE_NOT_ANSWERING.search(detail):
                    store_down_streak[0] += 1
                    if store_down_streak[0] >= 2:
                        return end("failed", f"{detail[:160]} (seen on 2 profiles in a row, so the run stopped): "
                                             f"{_done_text(batch, total_units, remaining)}. Try again later.")
                    note(f"order {index}: profile {profile}: {detail[:130]}; next profile.")
                    break
                store_down_streak[0] = 0
                if UNAVAILABLE.search(detail):
                    # not a quantity problem: fewer units will not help on this profile (QA 16 Dec, JioMart A06)
                    out_of_stock_streak[0] = out_of_stock_streak[0] + 1 if OUT_OF_STOCK.search(detail) else 0
                    pin_streak[0] = pin_streak[0] + 1 if NOT_AT_PIN.search(detail) else 0
                    undeliverable_streak[0] = undeliverable_streak[0] + 1 if NOT_DELIVERABLE.search(detail) else 0
                    if undeliverable_streak[0] >= 3:
                        # 19 Dec 2026 (live, Flipkart T4 Lite): 'not deliverable' on 3 profiles in a row is the product /
                        # page, not the profile - the run had tried ~170 profiles one after another.
                        return end("failed", f"{detail[:160]} (seen on 3 profiles in a row, so the run stopped): "
                                             f"{_done_text(batch, total_units, remaining)}. Check the product page and "
                                             "the delivery address, or pick another product.")
                    if pin_streak[0] >= 2:
                        # 18 Dec 2026 (Phase 1, Croma): every profile delivers to the same chosen address, so the
                        # store's 'not available for your pincode' on 2 profiles in a row will not change on the next
                        return end("failed", f"{detail[:160]} (seen on 2 profiles in a row, so the run stopped): "
                                             f"{_done_text(batch, total_units, remaining)}. Choose another delivery "
                                             "address or another product.")
                    if out_of_stock_streak[0] >= 2:
                        # 16 Dec 2026 (live): the same variant out of stock on 2 profiles in a row = out of stock for
                        # this item; trying 30 more profiles only wastes time (stock can depend on the PIN, so not 1)
                        return end("failed", f"{detail[:160]} (seen on 2 profiles in a row, so the run stopped): "
                                             f"{_done_text(batch, total_units, remaining)}. Pick an in-stock product or colour.")
                    note(f"order {index}: profile {profile}: {detail[:130]}; next profile.")
                    break
                if bulk_runner.RECOVERABLE.search(detail) and not bulk_runner.brand_final(detail) and not glitch_retried:
                    glitch_retried = True
                    what = ("the store's cart did not take the item" if "0 of this product" in detail
                            else f"a temporary page problem ({detail[:80]})")
                    note(f"order {index}: profile {profile}: {what}; trying the same {quantity} unit(s) again.")
                    batch["status"] = "running"
                    continue  # not counted as a try
                if CARD_NOT_SAVED.search(detail):
                    # 16 Dec 2026 (live, client): the card is the problem, not the quantity: fewer units will not help.
                    # 17 Dec 2026 05:11: the same card refused on 2 profiles in a row = the card itself; stop the run.
                    card_fail_streak[0] += 1
                    if card_fail_streak[0] >= 2:
                        return end("failed", f"{detail[:160]} (seen on 2 profiles in a row, so the run stopped): "
                                             f"{_done_text(batch, total_units, remaining)}. Check the card or choose another payment method.")
                    note(f"order {index}: profile {profile}: {detail[:130]}; next profile.")
                    break
                card_fail_streak[0] = 0
                if CARD_STEP.search(detail):
                    card_step_streak[0] += 1
                    if card_step_streak[0] >= 3:
                        return end("failed", f"{detail[:160]} (the store's card step failed on 3 profiles in a row, so the run "
                                             f"stopped): {_done_text(batch, total_units, remaining)}. Nothing was paid on "
                                             "those profiles. Try again, or choose another payment method.")
                    note(f"order {index}: profile {profile}: the store's card step did not go through ({detail[:110]}); "
                         f"next profile with the same {quantity} unit(s).")
                    break
                card_step_streak[0] = 0
                if GST_REFUSAL.search(detail):
                    # 16 Dec 2026 (owner): every order must carry the chosen GSTIN; a profile that cannot take the GST
                    # invoice is skipped (no second try, no order without GST)
                    note(f"order {index}: profile {profile} cannot take the GST invoice ({detail[:110]}); skipped.")
                    gst_skipped.append(profile)
                    break
                if SIGNED_OUT.search(detail):
                    # 19 Dec 2026 00:37 (dashboard run, Croma): "did not show its OTP screen" (the profile is signed out)
                    # matched METHOD_REFUSAL ('did not show') and the run said "CARDS was refused"; it is the PROFILE
                    note(f"order {index}: profile {profile} is signed out on the store ({detail[:110]}); sign it in once "
                         "in Account Setup; next profile.")
                    break
                if ADDRESS_STEP.search(detail):
                    # the address step failed on this profile: fewer units will not help; next profile
                    note(f"order {index}: profile {profile}: the delivery address could not be set ({detail[:100]}); next profile.")
                    break
                learn_item_limit(detail, quantity)
                if UNNAMED_LIMIT.search(detail or "") and not named_item_limit(detail, quantity):
                    # 18 Dec 2026 22:50 (Phase 1, Amazon): "reached the purchase limit ... maximum allowable" names no
                    # number, so every profile restarted at the full quantity (5 -> 2 -> 1 each). The same lowest refused
                    # quantity on 2 profiles = the item's own per-order limit for the rest of THIS run (not saved:
                    # limits can belong to an account)
                    unnamed_low[profile] = min(unnamed_low.get(profile, quantity), quantity)
                    low = unnamed_low[profile]
                    if low > 1 and sum(1 for v in unnamed_low.values() if v == low) >= 2 and (item_max is None or item_max > low - 1):
                        item_max = low - 1
                        note(f"{low} unit(s) were refused on 2 profiles ('maximum allowable', no number named): this run "
                             f"orders at most {item_max} per order from now on.")
                if METHOD_REFUSAL.search(detail) and not GST_REFUSAL.search(detail):
                    # (no carry-over of a refusal at N>1 units: owner's QA rule above — every profile is probed from
                    # the full remaining number, limits can belong to the account)
                    if quantity == 1 and not (method_i + 1 < len(methods)):
                        method_refused_at_one[method] = method_refused_at_one.get(method, 0) + 1
                        if method_refused_at_one[method] >= 2:
                            return end("failed", f"{(method or 'the payment method').upper()} was refused at 1 unit on 2 profiles "
                                                 f"in a row ({detail[:120]}), so the run stopped: "
                                                 f"{_done_text(batch, total_units, remaining)}. Choose another payment method or product.")
                tries += 1
                if tries >= tries_per_profile:
                    note(f"order {index}: profile {profile} refused {quantity} unit(s) ({detail[:120]}); "
                         f"{tries} tries used, next profile.")
                    break
                smaller = next_quantity(detail, quantity)
                named = named_item_limit(detail, quantity)
                if named:
                    smaller = named  # 18 Dec 2026: the store named the item's limit: order exactly that, no step-down
                elif item_max and item_max < quantity and not STORE_NAMED_QTY.search(detail or ""):
                    smaller = item_max  # the item's known limit is the next try, not a guess
                if smaller:
                    cap = learned.get(method)
                    if cap and cap < quantity and not named and not STORE_NAMED_QTY.search(detail or ""):
                        smaller = cap  # the highest total this store accepted for the method (store's own answer)
                    note(f"order {index}: profile {profile} refused {quantity} unit(s) ({detail[:120]}); trying {smaller}.")
                    quantity = smaller
                    batch["status"] = "running"
                    continue
                if method_i + 1 < len(methods) and METHOD_REFUSAL.search(detail):
                    method_i += 1
                    old_method, method = method, methods[method_i]
                    note(f"order {index}: profile {profile} refused {old_method} ({detail[:100]}); trying {method} on it.")
                    batch["status"] = "running"
                    continue
                if quantity > 1:
                    note(f"order {index}: profile {profile} could not take {quantity} ({detail[:120]}); trying 1 unit.")
                    quantity = 1
                    batch["status"] = "running"
                    continue
                note(f"order {index}: profile {profile} cannot take this order ({detail[:140]}); next profile.")
                break
            if not placed:
                break  # this profile is done (refused twice / skipped); go to the next one
        if stop.is_set():
            break

    try:  # 17 Dec 2026: the store's own status for the orders just placed, 3 and 30 min later, by itself
        import order_tracking
        from order_log import read_orders
        ids = {r.get("order_id") for r in batch["results"] if r.get("order_id")}
        # UPI / card / net-banking units get their order id on the Orders row (read at the QR / bank step), not in
        # the batch results (04:55: three unpaid orders had no 3-minute check for that reason)
        ids |= {str(r.get("order_id") or "") for r in read_orders() if r.get("order_id") and str(r.get("batch") or "") == str(batch.get("id") or "")}
        order_tracking.check_later(sorted(i for i in ids if i))
    except Exception:  # noqa: BLE001  (never affects the run)
        pass
    if stop.is_set():
        return end("stopped", f"Stopped by user: {_done_text(batch, total_units, remaining)}.")
    if remaining <= 0:
        # bug #59 (17 Dec 2026): count the profiles that ORDERED, not every profile tried
        used = len({r.get("account") for r in batch["results"]
                    if r.get("account") and str(r.get("state") or "").upper() in ("CONFIRMED", "REHEARSED", "SUBMITTED")}) or 1
        word = _all_word(batch)
        gst_note = (f" Skipped for the GST invoice: profile(s) {', '.join(map(str, gst_skipped))}." if gst_skipped else "")
        return end("rehearsed" if batch.get("rehearsal") else "completed",
                   f"All {total_units} units {word}, one order per profile on {used} profile(s).{gst_note}")
    gst_note = (f" Skipped for the GST invoice: profile(s) {', '.join(map(str, gst_skipped))}." if gst_skipped else "")
    if batch.get("_fill_not_started"):
        # H9 F8: a profile refused before the store was opened (e.g. its card was removed after Buy) was not 'tried'
        return end("failed", f"{_done_text(batch, total_units, remaining)} ({remaining} left).{gst_note}"
                             f"{_not_started_note(batch)}{_shortfall_advice(batch)}")
    return end("failed", f"{_done_text(batch, total_units, remaining)}; every profile was tried ({remaining} left).{gst_note} "
                         "Sign in more profiles or choose another payment method.")


# ---------------------------------------------------------------------------
# 18 Dec 2026 (client sets, CLIENT_FLOWS #21 / #5): what the order window shows before Buy (via /bulk/check)
# ---------------------------------------------------------------------------

HARD_MAX_PER_ORDER = 10  # bulk_quantity.MAX_BULK_QUANTITY (kept here so this module never imports Selenium code)


def _profiles_text(profiles: List[int]) -> str:
    """[1, 2, 3, 4] -> 'profiles 1-4'; [3] -> 'profile 3'; [1, 2, 3, 5] -> 'profiles 1-3, 5'."""
    if not profiles:
        return "no profile"
    runs: List[List[int]] = []
    for p in profiles:
        if runs and p == runs[-1][-1] + 1:
            runs[-1].append(p)
        else:
            runs.append([p])
    text = ", ".join(f"{r[0]}-{r[-1]}" if len(r) > 2 else ", ".join(map(str, r)) for r in runs)
    return f"profile{'s' if len(profiles) > 1 else ''} {text}"


def _orders_text(total: int, size: int) -> str:
    parts = split_units(total, size)
    if len(parts) == 1 or parts[-1] == size:
        return f"{len(parts)} order{'s' if len(parts) > 1 else ''} x {size if len(parts) > 1 else parts[0]}"
    full = len(parts) - 1
    return f"{len(parts)} orders ({full} x {size} + 1 x {parts[-1]})"


def _item_limit_seen_at(brand_key: str, url: Any, name: Any) -> str:
    """HH:MM when the item's limit was learned ('' when unknown)."""
    import json, time as _t
    try:
        key = f"{brand_key}|{store_answers.product_key(url, name)}"
        row = json.loads(store_answers._limits_path().read_text(encoding="utf-8")).get(key) or {}
        return _t.strftime("%H:%M", _t.localtime(float(row["at"]))) if row.get("at") else ""
    except Exception:  # noqa: BLE001
        return ""


def sets_plan(brand_key: str, total_units: Any, units_per_order: Any, profiles: List[int], product_url: str = "",
              product_name: str = "", max_orders_per_profile: Any = 1, payment_method: str = "",
              unit_price: Any = None) -> Dict[str, Any]:
    """The plan the one-box Buy will follow: '20 units = 4 orders x 5 on profiles 1-4'. Uses the same caps as the run:
    the chosen units per order, the store's hard limit (Croma 1), UPI's ₹1 lakh per payment, and the item's learned
    per-order limit (store_answers.item_limit, 24 h). Profiles skipped for a recent lasting failure are left out, as the
    run does. Never raises: {} when the input is not a plan."""
    try:
        total = int(total_units)
        size = int(units_per_order or HARD_MAX_PER_ORDER)
        per_profile = max(1, int(max_orders_per_profile or 1))
    except (TypeError, ValueError):
        return {}
    if total < 1 or size < 1:
        return {}
    key = str(brand_key or "").lower()
    asked = min(size, HARD_MAX_PER_ORDER)
    hard = 1 if key == "croma" else HARD_MAX_PER_ORDER
    reasons: List[str] = []
    if hard < asked:
        reasons.append(f"{key.title()} takes {hard} per order")
    try:
        price = float(unit_price or 0)
    except (TypeError, ValueError):
        price = 0.0
    if str(payment_method or "").lower() == "upi" and price > 0:
        upi_cap = max(1, int(99999 // price))
        if upi_cap < min(asked, hard):
            hard = upi_cap
            reasons.append(f"UPI allows ₹1,00,000 per payment ({upi_cap} per order)")
    try:
        limit = store_answers.item_limit(key, product_url, product_name)
    except Exception:  # noqa: BLE001
        limit = None
    effective = max(1, min(asked, hard, limit or asked))
    limit_text = ""
    if limit:
        at = _item_limit_seen_at(key, product_url, product_name)
        limit_text = f"Store limit: {limit} per order for this item" + (f" (learned at {at})" if at else "")
        if limit < min(asked, hard):
            reasons.append(f"store limit {limit} per order")
    log: List[str] = []
    try:
        usable = _skip_known_blocked(key, [int(p) for p in profiles or []], log)
    except Exception:  # noqa: BLE001
        usable = [int(p) for p in profiles or []]
    parts = split_units(total, effective)
    capacity = len(usable) * per_profile
    orders, i = [], 0
    for p in usable:
        for _ in range(per_profile):
            if i >= len(parts):
                break
            orders.append({"index": i + 1, "account": p, "quantity": parts[i]})
            i += 1
    placed = sum(o["quantity"] for o in orders)
    used = []
    for o in orders:
        if o["account"] not in used:
            used.append(o["account"])
    text = f"{total} unit{'s' if total > 1 else ''} = {_orders_text(total, effective)} on " + (
        _profiles_text(used) if len(parts) <= capacity else _profiles_text(usable))
    if reasons:
        text += f" ({'; '.join(reasons)})"
    shortfall = total - placed
    if shortfall > 0:
        text += (f"; only {len(usable)} profile(s) can be used ({per_profile} order each), so {placed} of {total} fit and "
                 f"{shortfall} would be left: tick or sign in more profiles")
    return {"text": text, "total_units": total, "units_per_order": asked, "set_size": effective,
            "order_count": len(parts), "orders": orders, "profiles": used, "shortfall": shortfall,
            "store_limit": limit, "limit_text": limit_text, "skipped": log}


INSUFFICIENT_BALANCE = re.compile(r"insufficient (?:balance|funds)", re.I)


def card_balance_warning(card_last4: Any, orders: Optional[List[Dict[str, Any]]] = None,
                         journal_root: Any = None, today: Optional[str] = None) -> str:
    """'Card ••1111 was refused for insufficient balance at 12:33 today' when the bank refused this card for its balance
    today (CLIENT_FLOWS #5: the balance is only known after the OTP; the client spent 3 OTP rounds on an empty card).
    Sources: the Orders rows (card_last4 + the bank's words in details / title; time of the row's last update) and the
    run journal (a run file that names the card and has the bank's words). '' when none / on any error."""
    import json, time as _t
    from pathlib import Path
    last4 = re.sub(r"\D", "", str(card_last4 or ""))[-4:]
    if len(last4) != 4:
        return ""
    today = today or _t.strftime("%Y-%m-%d")
    times: List[str] = []
    try:
        if orders is None:
            from order_log import read_orders_full, order_events
            orders = read_orders_full()
        else:
            order_events = None  # type: ignore[assignment]
        for row in orders:
            if not str(row.get("recorded_at") or "").startswith(today):
                continue
            if re.sub(r"\D", "", str(row.get("card_last4") or ""))[-4:] != last4:
                continue
            if not INSUFFICIENT_BALANCE.search(f"{row.get('status_title') or ''} {row.get('details') or ''}"):
                continue
            at = str(row.get("refused_at") or "")
            if not at and order_events and row.get("row_id"):
                try:  # the update that wrote the bank's words (event details are cut at 80 characters)
                    events = order_events(int(row["row_id"]))
                    ev = ([e for e in events if INSUFFICIENT_BALANCE.search(str(e.get("detail") or ""))]
                          or [e for e in events if "details=" in str(e.get("detail") or "")])
                    at = str(ev[-1]["at"]) if ev else ""
                except Exception:  # noqa: BLE001
                    at = ""
            at = at or str(row.get("recorded_at") or "")
            m = re.search(r"(\d{1,2}:\d{2})", at[10:] if len(at) > 10 else at)
            if m:
                times.append(m.group(1).zfill(5))
    except Exception:  # noqa: BLE001
        pass
    try:
        if journal_root is None:
            import run_journal
            journal_root = run_journal._root()
        day = Path(journal_root) / today
        card_re = re.compile(rf"(?<!\d){last4}(?!\d)")
        for f in sorted(day.glob("*.jsonl")) if day.is_dir() else []:
            lines = f.read_text(encoding="utf-8", errors="replace").splitlines()
            if not any(card_re.search(line) for line in lines):
                continue
            for line in lines:
                try:
                    e = json.loads(line)
                except ValueError:
                    continue
                if INSUFFICIENT_BALANCE.search(str(e.get("msg") or "")) and e.get("t"):
                    times.append(str(e["t"])[:5])
    except Exception:  # noqa: BLE001
        pass
    if not times:
        return ""
    return f"Card ••{last4} was refused for insufficient balance at {max(times)} today"


def cart_cleanup_note(brand_key: str, data: Dict[str, Any], planned: List[int], more: bool, names: str) -> str:
    """28 Dec 2026 (live, H15 issue I): the order window said every order empties the store cart, but a 1-unit order on
    Amazon / Flipkart uses the store's Buy now and never touches the cart (unified_automation: cart_checkout is only
    quantity > 1, JioMart, Reliance; Croma always uses its cart; Flipkart's cart orders move other items to 'Save for
    later'). Say what really happens, per store and per-order quantity, and what Test only does afterwards."""
    who = f"the profile used ({names}" + (", or the next ticked profile if the store refuses one" if more else "") + ")"
    store = str(brand_key or "").lower()
    try:
        total = max(1, int(data.get("total_units") or 1))
        per = max(1, min(total, int(data.get("units_per_order") or total)))
    except (TypeError, ValueError):
        per = 2
    test_note = (" Test only: afterwards the app takes back only the cart line the test added (when it can prove it "
                 "was not there before; otherwise it says the item stays).")
    if store in ("amazon", "flipkart") and per <= 1:
        return (f"Each order is 1 unit and uses {store.title()}'s Buy now: the other items in the cart of {who} are not "
                "touched." + test_note)
    if store == "flipkart":
        return (f"Orders of 2 or more units go through the Flipkart cart: before each one, the other items in the cart of "
                f"{who} are moved to 'Save for later' (kept), so only this product is bought; 1-unit orders use Buy now "
                "and touch nothing. This also happens in Test only. Pressing Buy approves this; the run report lists "
                "every item moved.")
    lead = ("Orders of 2 or more units go through the Amazon cart (1-unit orders use Buy now and touch nothing): before "
            "each one, " if store == "amazon" else "Before each order, ")
    return (lead + f"the store cart of {who} is emptied of other items, so only this product is bought. This also "
            "happens in Test only. Pressing Buy approves this; the run report lists every item removed."
            + (test_note if store == "amazon" else ""))


def check_extras(brand_key: str, data: Dict[str, Any], accounts: List[int]) -> Dict[str, Any]:
    """Extra answers for POST /bulk/check (the order window, before Buy): the sets plan and the card warning.
    Never raises (the check is advisory)."""
    data = data or {}
    out: Dict[str, Any] = {}
    try:
        plan = sets_plan(brand_key, data.get("total_units"), data.get("units_per_order"), accounts,
                         data.get("product_url") or "", data.get("product_name") or "",
                         data.get("max_orders_per_profile") or 1, str(data.get("payment_method") or ""),
                         data.get("expected_price") or data.get("unit_price"))
        if plan:
            out["sets_plan"] = plan
    except Exception:  # noqa: BLE001
        pass
    try:  # 18 Dec 2026 (Phase 2, owner decision): say before Buy that carts are cleaned; pressing Buy approves it
        # 19 Dec 2026 (seen by eye 23:10): name the profiles the plan uses, not every ticked one
        planned = [int(a) for a in ((out.get("sets_plan") or {}).get("profiles") or [])] or list(accounts or [])
        names = ", ".join(str(a) for a in planned[:12]) + (" ..." if len(planned) > 12 else "")
        if planned:
            out["cart_cleanup"] = cart_cleanup_note(brand_key, data, planned, len(accounts or []) > len(planned), names)
    except Exception:  # noqa: BLE001
        pass
    try:
        warning = card_balance_warning(data.get("card_last4"))
        if warning:
            out["card_warning"] = warning
    except Exception:  # noqa: BLE001
        pass
    return out
