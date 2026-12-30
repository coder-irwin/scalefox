"""Where am I, and what is the next SAFE move? (18 Dec 2026, UI-change resilience phase 1)

On 18 Dec the client's runs met pages the fixed step sequences did not expect (Amazon 'Make updates to your items',
Amazon's 'not a functioning page', the Prime Shopping Edition sheet, Flipkart's 'Retry payment' refusal and its
'Complete Payment' page after the bank, JioMart's grey and emptied cart). Each step then raised ITS OWN error ("no
'Change' for the delivery address", "Awaiting bank OTP", "no checkout button"), which was wrong for the person.

`before_giving_up(driver, engine, store, goal)` is called by a step just before it raises. It names the page once
(page_model), picks ONE move from the table in `decide()`, and runs it once:
  - a handler (press ONE allow-listed control, or reopen the checkout) -> returns True: the caller retries its step once;
  - 'wait' (JioMart grey cart: wait, never reload) -> True when the cart drew;
  - 'report:<reason>' -> raises RuntimeError(<the store's own words, plainly>);
  - 'stop_unsafe' (an unknown unticked box next to Pay) -> raises; the app never ticks it;
  - 'none' (not a page we know / nothing to do) -> returns False: the caller raises its own error as before.
It never presses Pay / Join / Save / Agree / Subscribe (heal.SAFE_PRESSES + heal.ALWAYS_REFUSE_RE), never reloads,
and after a payment click ('after_pay') it only reads and reports.

`decide()` is pure (no browser), so the whole table is unit-tested.
"""

from __future__ import annotations

import re
import time
from typing import Any, Callable, Dict, Optional

try:  # automation/ on sys.path (how the app and tests import it)
    import heal
    import page_model
except ImportError:  # imported as automation.checkout_states
    from . import heal, page_model  # type: ignore

GOALS = ("fill_cart", "reach_checkout", "reach_payment", "reach_final", "after_pay")

# The pages each goal is satisfied by. Amazon's final step is its /spc page ('order_summary'); on Flipkart, JioMart,
# Croma and Reliance the money button sits on the 'payment' page.
GOAL_PAGES = {
    "fill_cart": {"cart"},
    "reach_checkout": {"address", "order_summary", "payment"},
    "reach_payment": {"payment", "order_summary"},
    "reach_final": {"order_summary", "payment"},
    "after_pay": {"bank_otp", "upi_qr", "store_otp", "paid"},
}

# Handlers that press something / navigate: never after a payment click.
PRESSING = {"amazon_itemselect", "decline_upsell", "decline_save_card", "reopen_checkout_once"}

# How often each move may run in one run (per page): a loop guard. The second visit reports instead.
MAX_VISITS = {"amazon_itemselect": 1, "amazon_dead_page": 1, "amazon_prime_upsell": 2, "save_card_sheet": 2,
              "jiomart_cart_loading": 1}

# Unticked boxes the owner has approved as plain acknowledgements (none yet), and boxes the app knows and must LEAVE
# unticked (save / secure card: owner rule, cards stay unsaved; GST: its own step). Anything else next to Pay = stop.
KNOWN_ACK_TICKS: tuple = ()
KNOWN_LEAVE_UNTICKED = (r"save (this |your )?card|secure (this |your )?card|remember (this )?card|tokeni[sz]e",
                        r"\bgst(in)?\b|business purchase")

JIOMART_GREY_WAIT = 60  # s; JioMart's cart drew after 16-60 s on 18 Dec (CLIENT_FLOWS #14)
# Reopening Amazon's checkout after its dead page (CLIENT_FLOWS #10). Not yet seen live: a replica test only.
AMAZON_CHECKOUT_URL = "https://www.amazon.in/gp/buy/spc/handlers/display.html?hasWorkingJavascript=1"
_CHECKOUT_PAGES = {"address", "order_summary", "payment", "amazon_itemselect", "amazon_prime_upsell", "save_card_sheet"}

_NAMES = {"amazon": "Amazon", "flipkart": "Flipkart", "jiomart": "JioMart", "croma": "Croma", "reliance": "Reliance Digital"}


def _name(store: str) -> str:
    return _NAMES.get(page_model.store_key(store), store or "The store")


def _unknown_ticks(info: Dict[str, Any]) -> list:
    return [u for u in (info.get("unticked") or [])
            if not any(re.search(k, u, re.I) for k in KNOWN_ACK_TICKS + KNOWN_LEAVE_UNTICKED)]


# ---------------------------------------------------------------------------------------------------------------
# The decision table (pure)
# ---------------------------------------------------------------------------------------------------------------
def decide(store: str, goal: str, info: Dict[str, Any], visits: Optional[Dict[str, int]] = None) -> str:
    """One move for (store, goal, page). Returns a handler name, 'wait', 'report:<plain reason>', 'stop_unsafe' or
    'none'. `info` is page_model.classify / where_am_i output; `visits` counts moves already run in this run."""
    page = str(info.get("page") or "unknown")
    visits = visits or {}
    store_name = _name(store)
    words = str(info.get("store_words") or info.get("reason") or "").strip()
    move = "none"

    if page == "paid":
        return "none"  # never act on a paid page
    # an unknown box next to the money button (Amazon 'Important message', 1326_amz_final_s.png): stop and ask
    if page in ("order_summary", "payment") and info.get("final_button") and _unknown_ticks(info) \
            and goal in ("reach_payment", "reach_final"):
        return "stop_unsafe"
    if page in GOAL_PAGES.get(goal, ()):
        return "none"  # already where the step wanted to be: its own error stands

    if page == "amazon_itemselect":
        move = "amazon_itemselect"
    elif page == "amazon_dead_page":
        move = "reopen_checkout_once"
    elif page == "amazon_prime_upsell":
        move = "decline_upsell"
    elif page == "save_card_sheet":
        move = "decline_save_card"
    elif page == "flipkart_pay_refusal":
        move = ("report:Flipkart refused the order at payment: '" + words[:200] + "'. Nothing was paid. The item may be "
                "out of stock or limited per order: try fewer units, another profile or another address.")
    elif page == "flipkart_payment_retry":
        if goal == "after_pay":
            move = ("report:Payment not completed: Flipkart's payment page is back saying '" + words[:160] + "' after "
                    "the bank step. No order was confirmed; do not type another OTP in this window. Start the order "
                    "again or use another card.")
        else:
            move = ("report:Flipkart's payment page says '" + words[:160] + "' (from an earlier payment attempt). "
                    "Nothing was paid by this run; start the order again.")
    elif page == "jiomart_cart_loading":
        move = "wait"
    elif page == "jiomart_cart_out_of_stock":
        move = ("report:Out of stock on JioMart for this delivery address: its cart says '" + (words[:120] or "out of "
                "stock") + "' and shows no item to order (no Proceed button). Nothing was ordered.")
    elif page == "jiomart_cart_empty":
        if goal == "fill_cart":
            move = "report:JioMart's cart says 'Your cart is empty!': the item is not in the cart. Nothing was ordered."
        else:
            move = ("report:JioMart emptied the cart after 'Proceed to checkout' (its cart page now says 'Your cart is "
                    "empty!'). Nothing was ordered. JioMart did not say why (stock or delivery to this pincode); try "
                    "again later or skip JioMart for this item.")
    elif page == "captcha":
        move = f"report:{store_name} shows a robot check (captcha); a person must solve it in the window. Nothing was ordered."
    elif page == "login":
        move = f"report:{store_name} is not signed in on this profile (its sign-in page is showing). Nothing was ordered; sign in once and try again."
    elif page == "payment_failed":
        move = f"report:{store_name}'s page says the payment failed. No order was confirmed."

    # loop guard: a move that already ran this run is not repeated
    if move in PRESSING or move == "wait":
        if visits.get(page, 0) >= MAX_VISITS.get(page, 1):
            again = {
                "amazon_itemselect": "report:Amazon still shows 'Make updates to your items' after its Continue was "
                                     "pressed once. Nothing was ordered; check the item (quantity, add-ons) in the window.",
                "amazon_dead_page": "report:Amazon showed 'not a functioning page' again after the checkout was reopened "
                                    "once. Nothing was ordered (no Pay was pressed); start the order again.",
                "amazon_prime_upsell": "report:Amazon's Prime Shopping Edition pop-up keeps coming back after 'No "
                                       "Thanks'. Nothing was joined and nothing was ordered.",
                "save_card_sheet": f"report:{store_name}'s 'save your card' sheet keeps coming back after it was "
                                   "declined. The card was not saved; nothing was ordered.",
                "jiomart_cart_loading": f"report:JioMart's cart page did not finish loading in {JIOMART_GREY_WAIT} s "
                                        "(grey placeholders): JioMart is not answering right now. Nothing was ordered; "
                                        "start again in a few minutes.",
            }
            move = again.get(page, "none")
    # after a payment click only reading / reporting is allowed (owner rule; no re-press, no navigation)
    if goal == "after_pay" and (move in PRESSING or move == "wait"):
        return "none"
    return move


# ---------------------------------------------------------------------------------------------------------------
# Handlers: each runs once, presses at most ONE allow-listed control, returns True (retry the step) or raises a report
# ---------------------------------------------------------------------------------------------------------------
def _sleep(seconds: float) -> None:
    time.sleep(seconds)


def _log(engine, message: str, level: str = "INFO") -> None:
    try:
        if engine is not None:
            engine.log(message, level)
    except Exception:  # noqa: BLE001
        pass


def _page(driver, store: str) -> str:
    try:
        return str(page_model.classify(store, page_model.snapshot(driver)).get("page") or "unknown")
    except Exception:  # noqa: BLE001
        return "unknown"


def _cancelled(engine) -> None:
    if engine is not None and hasattr(engine, "raise_if_cancelled"):
        engine.raise_if_cancelled()


def h_amazon_itemselect(driver, engine, store: str, info: Dict[str, Any]) -> bool:
    """'Make updates to your items' (CLIENT_FLOWS #7, #11): a named problem (purchase limit, stock) is raised in Amazon's
    words (bulk reads 'at most N per order' and splits the units); no named problem -> Amazon's Continue, once."""
    read = heal.amazon_itemselect_read(driver)
    if not read:
        return True  # the page already moved on
    note = str(read.get("note") or "")
    if note:
        raise RuntimeError(heal.amazon_itemselect_message(note, str(read.get("qty") or "")))
    r = heal.press_allowed(driver, engine, "amazon_itemselect", settle=8.0, store="amazon",
                           expect=lambda d: _page(d, store) != "amazon_itemselect")
    if r["ok"]:
        _log(engine, "Amazon showed 'Make updates to your items' with no problem named for the item; pressed its "
                     "Continue once (as a person would) and checking the page again.", "ACTION")
        return True
    general = re.search(r"there was a problem with some of the items[^\n]*", str(info.get("text") or ""), re.I)
    raise RuntimeError("Amazon's checkout stopped on 'Make updates to your items'"
                       + (f" ('{general.group(0)[:120].strip()}')" if general else "")
                       + " and its Continue did not move on. Nothing was ordered; check the item (quantity, add-ons) "
                         "in the window.")


def h_reopen_checkout_once(driver, engine, store: str, info: Dict[str, Any]) -> bool:
    """Amazon 'Looking for something? ... not a functioning page' (CLIENT_FLOWS #10): back one page, else open the
    checkout address once. Navigation only: nothing is pressed. The caller then redoes its step (e.g. the card)."""
    _log(engine, "Amazon showed 'not a functioning page' (its dead page); reopening the checkout once. Nothing is "
                 "pressed on it.", "ACTION")
    for how in ("back", "open"):
        try:
            if how == "back":
                driver.back()
            else:
                driver.get(AMAZON_CHECKOUT_URL)
        except Exception as exc:  # noqa: BLE001
            if type(exc).__name__ == "AutomationCancelled":
                raise
            continue
        _sleep(3.0)
        _cancelled(engine)
        now = _page(driver, store)
        if now in _CHECKOUT_PAGES:
            _log(engine, f"Amazon's checkout is back ({now.replace('_', ' ')}, by {'going back one page' if how == 'back' else 'opening the checkout'}).", "SUCCESS")
            return True
    raise RuntimeError("Amazon showed 'Looking for something? ... not a functioning page' and reopening its checkout did "
                       "not bring it back. Nothing was ordered (no Pay was pressed); start the order again.")


def h_decline_upsell(driver, engine, store: str, info: Dict[str, Any]) -> bool:
    """Amazon 'Prime Shopping Edition at ₹99 for 3 months' sheet (CLIENT_FLOWS #9): 'No Thanks' only, never Join."""
    gone = lambda d: _page(d, store) != "amazon_prime_upsell"  # noqa: E731
    r = heal.press_allowed(driver, engine, "amazon_prime_upsell", store="amazon", expect=gone)
    if not r["ok"]:
        heal.dismiss_overlays(driver, engine, "amazon", only=("prime offer",))
    if gone(driver):
        _log(engine, "Amazon: declined the Prime Shopping Edition pop-up ('No Thanks'); nothing was joined.", "ACTION")
        return True
    raise RuntimeError("Amazon's Prime Shopping Edition pop-up did not close with 'No Thanks'. Nothing was joined and "
                       "nothing was ordered.")


def h_decline_save_card(driver, engine, store: str, info: Dict[str, Any]) -> bool:
    closed = heal.dismiss_overlays(driver, engine, store, only=("save card",))
    if closed or _page(driver, store) != "save_card_sheet":
        return True
    raise RuntimeError(f"{_name(store)}'s 'save your card' sheet did not close with its decline control. The card was "
                       "not saved; nothing was ordered.")


def h_wait_grey_cart(driver, engine, store: str, info: Dict[str, Any], goal: str = "reach_checkout") -> bool:
    """JioMart grey placeholders (CLIENT_FLOWS #14, #15): wait up to JIOMART_GREY_WAIT s. NEVER reload (the reload
    re-blanked a cart that had just drawn, 13:00)."""
    started = time.time()
    _log(engine, f"JioMart's cart is still grey placeholders; waiting up to {JIOMART_GREY_WAIT} s (no reload).", "ACTION")
    while time.time() - started < JIOMART_GREY_WAIT:
        _cancelled(engine)
        _sleep(1.0)
        now = page_model.classify(store, page_model.snapshot(driver))
        if now.get("page") == "jiomart_cart_loading":
            continue
        if now.get("page") in ("jiomart_cart_empty", "jiomart_cart_out_of_stock"):
            move = decide(store, goal, now)
            raise RuntimeError(move[len("report:"):] if move.startswith("report:") else "JioMart's cart is empty.")
        _log(engine, f"JioMart's cart drew after {int(time.time() - started)} s (waited; no reload).", "SUCCESS")
        return True
    raise RuntimeError(f"JioMart's cart page did not finish loading in {JIOMART_GREY_WAIT} s (grey placeholders): "
                       "JioMart is not answering right now. Nothing was ordered; start again in a few minutes.")


HANDLERS: Dict[str, Callable[..., bool]] = {
    "amazon_itemselect": h_amazon_itemselect,
    "reopen_checkout_once": h_reopen_checkout_once,
    "decline_upsell": h_decline_upsell,
    "decline_save_card": h_decline_save_card,
}

UNSAFE_MESSAGE = ("Stopped before payment: {store}'s page shows a box that is not ticked ('{label}') next to "
                  "'{button}'. The app never ticks a box it does not know (it could be a consent or a subscription); "
                  "check it in the window and decide. Nothing was ordered.")


def _visits(engine, driver) -> Dict[str, int]:
    holder = engine if engine is not None else driver
    try:
        got = getattr(holder, "_checkout_state_visits", None)
        if not isinstance(got, dict):
            got = {}
            setattr(holder, "_checkout_state_visits", got)
        return got
    except Exception:  # noqa: BLE001
        return {}


def before_giving_up(driver, engine, store: str, goal: str) -> bool:
    """Call just before a checkout step raises. True = a known page was handled: retry the step ONCE. False = nothing
    known: raise your own error. Raises RuntimeError with a plain reason when the page itself is the answer (store
    refusal, bank's words, JioMart emptied / not answering, unknown tick next to Pay). Runs at most one move."""
    try:
        info = page_model.where_am_i(driver, store)
    except Exception:  # noqa: BLE001 - never make a failing step worse
        return False
    visits = _visits(engine, driver)
    move = decide(store, goal, info, visits)
    page = str(info.get("page") or "unknown")
    if move == "none":
        if page == "unknown" or page not in GOAL_PAGES.get(goal, ()):
            _log(engine, f"Where it stopped: the {page.replace('_', ' ')} page ({str(info.get('reason') or '')[:60]}); "
                         "no known safe move for it.", "INFO")
        return False
    _log(engine, f"Before giving up: the page is '{page}' ({str(info.get('reason') or '')[:80]}); next move: "
                 f"{move.split(':', 1)[0]}.", "WARNING" if move.startswith(("report:", "stop_unsafe")) else "ACTION")
    if move.startswith("report:"):
        raise RuntimeError(move[len("report:"):])
    if move == "stop_unsafe":
        label = (_unknown_ticks(info) or ["a checkbox"])[0]
        raise RuntimeError(UNSAFE_MESSAGE.format(store=_name(store), label=label[:80],
                                                 button=str(info.get("final_button") or "Pay")[:40]))
    visits[page] = visits.get(page, 0) + 1
    if move == "wait":
        return h_wait_grey_cart(driver, engine, store, info, goal)
    handler = HANDLERS.get(move)
    if handler is None:
        return False
    return bool(handler(driver, engine, store, info))
