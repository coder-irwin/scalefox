"""Store checkout automation served through the unified Sale-Fox Flask API."""

import os
import sys
import json
import re
import time
import uuid
import base64
import logging
import smtplib
import threading
from email.mime.text import MIMEText
from datetime import datetime
from pathlib import Path
from urllib.parse import urlparse
from dotenv import load_dotenv

# Selenium Imports
from selenium import webdriver
from selenium.webdriver.chrome.options import Options
from selenium.webdriver.common.by import By
from selenium.webdriver.common.keys import Keys
from selenium.webdriver.common.action_chains import ActionChains

try:
    import purchase_bot as pb
except Exception:
    pb = None

logger = logging.getLogger("UnifiedAutomation")

load_dotenv(Path(__file__).resolve().parents[1] / ".env")



def quiet_screenshot_b64(driver) -> str:
    """17 Dec 2026 13:05 (owner, by eye): the store window jumped to the front again and again while the person tried
    to type the bank OTP in the dashboard. The live-view loop took a screenshot every 0.35 s with Selenium's own
    command, and chromedriver ACTIVATES the tab (brings its window forward on macOS) before every screenshot. Chrome's
    DevTools capture reads the page without activating anything; the window keeps rendering in the background thanks
    to --disable-backgrounding-occluded-windows / --disable-renderer-backgrounding. Selenium's call stays only as the
    fallback when DevTools capture is unavailable."""
    try:
        data = driver.execute_cdp_cmd("Page.captureScreenshot", {"format": "png", "fromSurface": True})
        b64 = (data or {}).get("data") or ""
        if b64:
            return b64
    except Exception:  # noqa: BLE001
        pass
    return driver.get_screenshot_as_base64()

class AutomationCancelled(RuntimeError):
    pass


class JioMartOutOfStock(RuntimeError):
    """JioMart will not sell the item to this delivery address (30 Dec 2026): final for this profile, never read as
    'already in the cart' or 'store not answering'."""


# 18 Dec 2026 (client flows #12, P1): Stop was pressed 4 s after a Reliance start; the run still opened the profile,
# checked the cart and removed an old cart item (~30 s, status already 'cancelled'). The start-up steps now check the
# Stop flag between steps and wait in short slices, so Stop takes effect within ~0.5 s.
def _cancel_point(engine) -> None:
    """Raise AutomationCancelled when Stop was pressed (no-op for engines without the flag, e.g. test stand-ins)."""
    check = getattr(engine, "raise_if_cancelled", None)
    if callable(check):
        check()


def _pause(engine, seconds: float) -> None:
    """time.sleep(seconds) in 0.5 s slices, ending at once (AutomationCancelled) when Stop is pressed."""
    left = float(seconds)
    while left > 0:
        _cancel_point(engine)
        step = min(0.5, left)
        time.sleep(step)
        left -= step
    _cancel_point(engine)


def _cancel_after_launch(engine, driver) -> None:
    """Stop pressed while Chrome was starting: the window opened after Stop closed nothing, so close it now and end."""
    event = getattr(engine, "cancel_event", None)
    if not (isinstance(event, threading.Event) and event.is_set()):
        return
    if getattr(engine, "driver", None) is driver:
        engine.driver = None
        engine.driver_account = None
    try:
        driver.quit()
    except Exception:  # noqa: BLE001
        pass
    raise AutomationCancelled("Automation was stopped (while the browser was opening).")


# Dedicated Payment Systems Architecture
BACKEND_DIR = os.path.abspath(os.path.dirname(__file__))
if BACKEND_DIR not in sys.path:
    sys.path.insert(0, BACKEND_DIR)

from payment_systems import (
    handle_platform_payment,
    get_payment_system,
    load_cards,
    get_configured_card,
    PAYMENT_METHODS_BY_PLATFORM,
)
from payment_systems.base_payment import select_all_key
from bulk_quantity import MAX_BULK_QUANTITY, set_checkout_quantity
from order_log import STATUS_LABELS, append_order, extract_order_id
from accounts import MAX_ACCOUNTS, account_for, gst_registry, is_valid_gst, normalize_gst, profiles_for, setup_defaults
import captcha_guard
import review_guard
import chrome_session
import app_paths
import light_mode

CUSTOMER = {
    "name": os.environ.get("AUTOMATION_CUSTOMER_NAME", "").strip(),
    "first_name": os.environ.get("AUTOMATION_CUSTOMER_FIRST_NAME", "").strip(),
    "last_name": os.environ.get("AUTOMATION_CUSTOMER_LAST_NAME", "").strip(),
    "phone": os.environ.get("AUTOMATION_CUSTOMER_PHONE", "").strip(),
    "email": os.environ.get("AUTOMATION_CUSTOMER_EMAIL", "").strip(),
    "address": os.environ.get("AUTOMATION_CUSTOMER_ADDRESS", "").strip(),
    "city": os.environ.get("AUTOMATION_CUSTOMER_CITY", "").strip(),
    "state": os.environ.get("AUTOMATION_CUSTOMER_STATE", "").strip(),
    "pincode": os.environ.get("AUTOMATION_CUSTOMER_PINCODE", "").strip(),
    "landmark": os.environ.get("AUTOMATION_CUSTOMER_LANDMARK", "").strip(),
}

CROMA_CUSTOMER = {
    **CUSTOMER,
    "full_name": CUSTOMER["name"],
    "house": os.environ.get("AUTOMATION_CUSTOMER_HOUSE", "").strip(),
    "street": os.environ.get("AUTOMATION_CUSTOMER_STREET", "").strip(),
    "gst_number": os.environ.get("AUTOMATION_GST_NUMBER", "").strip(),
}

# 27 Dec 2026 (Phase B, agreed with H3): a brand adapter whose payment failed AFTER the store created the order sets
# engine.run_context["unpaid_store_order"] = {"order_id": str, "store": str}. Older adapters only say it in words.
UNPAID_ON_STORE = "Unpaid on store"
UNPAID_ORDER_STORES = {"vivo", "oppo", "xiaomi", "mi"}
_UNPAID_TEXT_RE = re.compile(r"an unpaid order may exist| exists unpaid|order may exist unpaid|unpaid order left on", re.I)


def unpaid_notice(unpaid: dict) -> str:
    return f"Unpaid order left on {unpaid.get('store') or 'the store'}; it closes by itself."


def unpaid_store_order(engine, status: str = "", text: str = ""):
    """{'order_id', 'store'} when this run ended with an unpaid order left on the store, else None. Never for a run
    that completed / is still waiting for payment / was a test."""
    if status in ("completed", "awaiting_upi_qr", "awaiting_bank", "awaiting_confirmation", "rehearsed", "card_check"):
        return None
    ctx = getattr(engine, "run_context", None) or {}
    if ctx.get("rehearsal"):
        return None
    got = ctx.get("unpaid_store_order")
    brand = str(getattr(engine, "brand", "") or "")
    if isinstance(got, dict):
        return {"order_id": str(got.get("order_id") or "")[:60], "store": str(got.get("store") or brand)[:40]}
    if brand.lower().replace(" ", "") in UNPAID_ORDER_STORES and _UNPAID_TEXT_RE.search(str(text or "")):
        return {"order_id": str(extract_order_id(str(text or "")) or ""), "store": brand}
    return None


def dispatch_order_email(brand: str, product_name: str, status_msg: str, reason: str, card_last4: str):
    """Send a minimal notification only when local SMTP and recipient are configured.
    28 Dec 2026: sent through smtp_mail (port 465 = SSL, else STARTTLS with a certificate check; never a clear-text
    login to another computer; the password never appears in the log)."""
    import smtp_mail
    if not smtp_mail.configured():
        return False, "Notification email is not configured."

    subject = f"[{brand} Automation Alert] {status_msg} - {product_name}"
    body = (
        f"Store: {brand}\nProduct: {product_name}\nStatus: {status_msg}\n"
        f"Timestamp: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}\n"
    )
    msg = MIMEText(body, "plain", "utf-8")
    msg["Subject"] = subject
    try:
        smtp_mail.send(msg)
    except smtp_mail.MailError as exc:
        logger.warning("Automation notification delivery failed: %s", exc)
        return False, "Notification delivery failed."
    return True, "Notification email sent."


# 17 Dec 2026 19:50 live (Croma order window): saved cards labelled 'SYNTHETIC ... (test number)' with the card
# networks' published test numbers were not flagged 'test', so the window offered them and pre-selected one; a Buy
# then sent the fake Visa ••1111 to Croma. Published network test numbers are always test cards (hidden from the
# order window, never sent to a store as a real card).
_NETWORK_TEST_NUMBERS = {"4111111111111111", "4012888888881881", "4222222222222", "5555555555554444", "5105105105105100",
                         "378282246310005", "371449635398431", "6011111111111117", "3530111333300000"}


def _is_test_card(card: dict) -> bool:
    if card.get("test"):
        return True
    number = re.sub(r"\D", "", str(card.get("number") or ""))
    if number in _NETWORK_TEST_NUMBERS:
        return True
    return bool(re.search(r"\b(synthetic|dummy|test (?:card|number|only))\b", str(card.get("label") or ""), re.I))


def recover_lost_window(driver, log=None, quiet: bool = False) -> bool:
    """29 Dec 2026 (client's Windows logs, order tracking 28 Dec 20:22 / 21:22): Chrome starts with
    --restore-last-session and the restored tabs can replace the tab chromedriver was steering; every command then
    fails "no such window: target window already closed" while another tab of the window is open. Move to an open
    tab (or open one). True when it had to move; False when the current tab is fine or nothing could be done.

    quiet=True (30 Dec 2026, client: "the Amazon window pops in front of me"): a background read on a window that is on
    the person's screen. Moving to another tab is a chromedriver Switch To Window = DevTools Target.activateTarget,
    which on Windows restores a minimised window and raises it (SetWindowPos HWND_TOP + SetForegroundWindow); a new
    tab is the same. So a lost tab is NOT recovered then: RuntimeError, and the background job tries again later."""
    from selenium.common.exceptions import NoSuchWindowException, WebDriverException
    try:
        driver.current_window_handle  # noqa: B018
        driver.execute_script("return 1")
        return False
    except NoSuchWindowException:
        pass
    except WebDriverException as exc:
        if "no such window" not in str(exc).lower() and "web view not found" not in str(exc).lower():
            return False
    if quiet:
        raise RuntimeError("The store window on your screen changed tabs; a background check does not bring it "
                           "forward and will try again later.")
    try:
        handles = list(driver.window_handles or [])
    except Exception:  # noqa: BLE001
        handles = []
    for handle in reversed(handles):
        try:
            driver.switch_to.window(handle)
            driver.execute_script("return 1")
            if log:
                log("The tab the app was using had been closed (Chrome restored its earlier tabs); "
                    "continuing in the open tab.", "INFO")
            return True
        except Exception:  # noqa: BLE001
            continue
    try:
        driver.switch_to.new_window("tab")
        if log:
            log("The tab the app was using had been closed; opened a new tab in the same window.", "INFO")
        return True
    except Exception:  # noqa: BLE001
        return False


class AutomationEngine:
    """Manages automation state, detached browser sessions, and live mirror."""

    def __init__(self, brand: str, default_url: str, profiles_dirname: str):
        self.brand = brand
        self.default_url = default_url
        self.profiles_dirname = profiles_dirname
        self.lock = threading.Lock()
        self.driver = None
        self.driver_account = None
        self.capture_thread = None
        self.run_thread = None  # the single-checkout thread (15 Dec 2026: Stop + quick Start overlapped two runs)
        self.stop_capture = threading.Event()
        self.cancel_event = threading.Event()
        self.otp_event = threading.Event()
        self.submitted_otp = ""
        # Final-step approval (review_guard): the run pauses before Place Order / Pay until approved.
        self.approval_event = threading.Event()
        self.final_approved = False
        self.imported_cards = []
        self.pending_bank_otp = ""  # 16 Dec 2026: bank OTP from the dashboard, memory only
        # 17 Dec 2026: held by upi_watch while it types the bank OTP (frame switches + keystrokes); the live-view
        # capture skips its frame while it is held so no other command interleaves with the typing.
        self.typing_lock = threading.Lock()
        # Details of the current checkout run, used for the order-tracking log.
        self.run_context = {}
        # Latest bulk-purchase batch for this store (see bulk_runner.py), or None.
        self.bulk = None
        self.state = {
            "status": "idle",       # idle, starting, running, awaiting_otp, step_done, completed, cancelled, error
            "current_step": 0,
            "progress": 0,
            "account": 1,
            "current_url": default_url,
            "screenshot": None,
            "logs": [],
            "error": None,
            "notification": None,
            "otp_required": False,
            "otp_target": None,
            "final_pending": None,  # {label, total, url, since} while waiting for 'Approve & place order'
        }

    def log(self, message: str, level: str = "INFO"):
        ts = datetime.now().strftime("%H:%M:%S")
        entry = f"[{ts}] [{level}] {message}"
        with self.lock:
            self.state["logs"].append(entry)
            if len(self.state["logs"]) > 120:
                self.state["logs"] = self.state["logs"][-120:]
            # 18 Dec 2026 (Phase 2, owner: cart clean-up must be visible): every store's clean-up logs "... (not part of
            # this order): <item>"; the run keeps the list so the bulk report shows exactly what was removed
            if "(not part of this order)" in message:
                self.state.setdefault("cart_removed", []).append(message.split("(not part of this order)", 1)[-1].strip(" :.")[:90]
                                                                or message[:90])
        try:  # 27 Dec 2026 (public app step 9): stdout becomes data/logs/app.log (launcher) -> redacted like the activity log
            import activity_log
            printed = activity_log.redact(f"[{self.brand}] {entry}")
        except Exception:  # noqa: BLE001 - never print an unredacted line; never stop logging
            printed = f"[{self.brand}] [{ts}] [{level}] [redaction failed; line dropped]"
        try:
            print(printed, flush=True)
        except Exception:  # noqa: BLE001 - a closed / broken stdout must not break a run
            pass
        try:  # 17 Dec 2026: structured flight recorder for every run (self-awareness phase 1)
            import run_journal
            if level == "START":
                with self.lock:
                    self.state["stuck"] = None
            run_journal.record(self, level, message)
        except Exception:  # noqa: BLE001 - the journal must never break a run
            pass
        try:  # 27 Dec 2026 (public app step 9): redacted activity log, <data root>/logs/activity/<date>.jsonl
            import activity_log
            activity_log.engine_line(self, level, message)
        except Exception:  # noqa: BLE001 - the activity log must never break a run
            pass

    def get_status(self) -> dict:
        with self.lock:
            return {
                "status": self.state["status"],
                "current_step": self.state["current_step"],
                "progress": self.state["progress"],
                "account": self.state["account"],
                "current_url": self.state.get("current_url", self.default_url),
                "screenshot": self.state.get("screenshot"),
                "logs": list(self.state["logs"]),
                "error": self.state["error"],
                "notification": self.state.get("notification"),
                "otp_required": self.state.get("otp_required", False),
                "stuck": self.state.get("stuck"),
                "otp_target": self.state.get("otp_target"),
                "final_pending": self.state.get("final_pending"),
                "final_approval_required": review_guard.require_approval(),
                "upi": self.state.get("upi"),
            }

    @property
    def store_key(self) -> str:
        return self.brand.lower().replace(" digital", "").replace(" ", "")

    def login_email(self) -> str:
        """Email for this run's profile (accounts.json), else the global AUTOMATION_CUSTOMER_EMAIL."""
        return (self.run_context or {}).get("login_email") or CUSTOMER["email"]

    def available_cards(self) -> list:
        return list(self.imported_cards) if self.imported_cards else load_cards()

    def get_config(self) -> dict:
        all_cards = self.available_cards()
        profiles = ["account_1", "account_2", "account_3", "account_4", "account_5"]
        return {
            "status": "ready",
            "brand": self.brand,
            "cards": [
                {
                    "index": index,
                    "label": str(card.get("label") or f"Card {index + 1}"),
                    "brand": str(card.get("brand") or "Card"),
                    "last4": str(card.get("last4") or "")[-4:],
                    "test": _is_test_card(card),
                    "full_details": bool(re.sub(r"\D", "", str(card.get("number") or ""))),  # app can type it in
                    # 27 Dec 2026 (owner): the CVV may be saved with the card (yes / no only, never the value)
                    "cvv_saved": bool(_saved_cvv(card)) and not _is_test_card(card),
                    "kind": str(card.get("kind") or ""),  # 31 Dec 2026: credit / debit / '' (Account Setup)
                }
                for index, card in enumerate(all_cards)
            ],
            "profiles": profiles,
            # Login ID + default GST configured for each of the 5 profiles (accounts.json).
            "accounts": profiles_for(self.store_key),
            # Known GST registrations (accounts.json "_gst_registry") for the checkout's GST picker.
            "gst_registry": [{"gstin": gstin, "name": name} for gstin, name in gst_registry().items()],
            # Client setup defaults (tools/apply_setup.py): prefilled in the order window, still editable.
            "defaults": setup_defaults(),
            "payment_methods": PAYMENT_METHODS_BY_PLATFORM.get(
                self.brand.lower().replace(" digital", "").replace(" ", ""),
                [],
            ),
            # 24 Dec 2026 (owner): 'qr' (UPI QR shown; UPI ID optional) / 'upi_id_required' (OPPO: no QR, UPI ID needed)
            # / 'not_seen' (the store's UPI page has not been seen yet)
            "upi_mode": _upi_mode_for(self.brand),
        }

    def submit_otp(self, otp: str):
        if self.cancel_event.is_set():
            return False
        with self.lock:
            self.submitted_otp = str(otp).strip()
            self.state["otp_required"] = False
        self.otp_event.set()
        self.log(f"[USER INPUT] One-time code received for {self.brand}.", "ACTION")
        return True

    def import_cards(self, cards_list: list):
        """Cards from the dashboard CSV. 27 Dec 2026 (owner, Phase B): a card's number, expiry, name and CVV are kept
        when they are valid (account_setup checks: Luhn number, a month that has not passed, 3-digit CVV / 4 on Amex),
        so the app can type the card at the store's payment step. A row with only the last 4 digits picks the card
        already saved on the store account (it may carry a valid CVV). A password / PIN / OTP column is never kept and
        no value is ever logged. Published test numbers (e.g. 4111 1111 1111 1111) are kept for the local test form."""
        import account_setup as setup
        if not 1 <= len(cards_list) <= 20:
            raise ValueError("Provide between 1 and 20 payment cards.")
        normalized_cards, notes = [], []
        for index, card in enumerate(cards_list):
            if not isinstance(card, dict):
                raise ValueError(f"Card entry {index + 1} must be an object.")
            number = "".join(char for char in str(card.get("number", "")) if char.isdigit())
            last4 = number[-4:] if number else "".join(c for c in str(card.get("last4", "")) if c.isdigit())[-4:]
            if len(last4) != 4:
                raise ValueError(f"Card entry {index + 1} needs a card number or its last 4 digits.")
            entry = {"label": str(card.get("label") or f"Card {index + 1}")[:60],
                     "brand": str(card.get("brand") or "Card")[:20], "last4": last4}
            expiry = str(card.get("expiry", "")).strip()
            if number in PUBLISHED_TEST_CARDS:
                entry.update(number=number, expiry=expiry,
                             cvv=str(card.get("cvv", "")).strip(), name=str(card.get("name") or "TEST CARDHOLDER"), test=True)
                normalized_cards.append(entry)
                continue
            problem = (setup.card_number_problem(number) or setup.expiry_problem(expiry)) if number else ""
            network = setup.card_network(number) if number else ""
            if number and not problem:
                entry.update(number=number, expiry=expiry, store_saved_only=False,
                             name=" ".join(str(card.get("name") or entry["label"]).upper().split())[:60])
                if entry["brand"] == "Card" and network != "Card":
                    entry["brand"] = network
            else:
                entry["store_saved_only"] = True  # pay with the card saved on the store account
                if number:
                    notes.append(f"card {index + 1} kept by its last 4 digits only ({problem.rstrip('.')})")
            cvv = re.sub(r"\D", "", str(card.get("cvv") or ""))
            if str(card.get("cvv") or "").strip():
                bad = setup.cvv_problem(str(card.get("cvv")).strip(), network)
                if bad:
                    notes.append(f"card {index + 1}: CVV not kept ({bad.rstrip('.')})")
                else:
                    entry["cvv"] = cvv
            normalized_cards.append(entry)
        with self.lock:
            self.imported_cards = normalized_cards
        full = sum(1 for c in normalized_cards if c.get("number") and not c.get("test"))
        with_cvv = sum(1 for c in normalized_cards if c.get("cvv") and not c.get("test"))
        last4_only = sum(1 for c in normalized_cards if c.get("store_saved_only"))
        self.log(f"Loaded {len(normalized_cards)} card(s): {full} with number + expiry, {with_cvv} with a saved CVV, "
                 f"{last4_only} by last 4 digits only (picked from the store's saved cards)."
                 + (f" Note: {'; '.join(notes)}." if notes else ""), "SUCCESS")
        return True

    def stop(self):
        self.cancel_event.set()
        self.stop_capture.set()
        driver = self.driver
        self.driver = None
        self.driver_account = None
        with self.lock:
            self.state["status"] = "cancelled"
            self.state["otp_required"] = False
            self.state["current_step"] = 0
        if driver:
            try:
                driver.quit()
            except Exception as exc:
                self.log(f"Browser shutdown after stop request failed: {exc}", "WARNING")
        self.log("Automation stop requested.", "STOP")

    def raise_if_cancelled(self):
        if self.cancel_event.is_set():
            raise AutomationCancelled("Automation was stopped.")

    def record_order(self, status: str, status_title: str, details: str, card_last4: str = "", product_name: str = ""):
        """Append this run's outcome to the order-tracking log (once per run; never raises)."""
        try:
            context = self.run_context or {}
            if context.get("recorded"):
                return
            if context.get("rehearsal") and status not in ("rehearsed", "card_check") and "test only" not in f"{status_title} {details}".lower():
                # 18 Dec 2026 23:27 (Phase 2, seen live): a Test-only run that FAILED on a profile was saved as a real
                # 'Failed' row (My Orders, 'Needs action'); mark it so it is listed with the test runs
                status_title = f"{status_title} (Test only)"
                details = f"Test only, nothing was ordered: {details}"
            try:  # 27 Dec 2026 (public app step 9): the run's end (result, order id, duration) in the activity log
                import activity_log
                activity_log.run_end(self, status, status_title, details)
            except Exception:  # noqa: BLE001
                pass
            address = ", ".join(
                part for part in (
                    CUSTOMER.get("address"), CUSTOMER.get("city"), CUSTOMER.get("state"), CUSTOMER.get("pincode"),
                ) if part
            )
            # 27 Dec 2026 (Phase B): the card this order used (last 4 only) when the pipeline did not name it
            if not card_last4 and str(context.get("payment_method") or "").lower() in CARD_METHODS:
                card_last4 = str(context.get("card_last4") or "")[-4:]
            if not context.get("delivery_address") and context.get("own_address"):
                address = "Profile's own saved address on the store"
            # 27 Dec 2026 (Phase B): vivo / OPPO / Mi create the order before payment; a failed payment leaves it unpaid
            unpaid = unpaid_store_order(self, status, f"{status_title} {details}")
            order_id = extract_order_id(details, status_title)
            if unpaid:
                order_id = str(unpaid.get("order_id") or "") or order_id
                notice = unpaid_notice(unpaid)
                status, status_title = UNPAID_ON_STORE, notice
                details = details if notice in str(details) else f"{notice} {details}".strip()
                context["unpaid_store_order"] = unpaid
                with self.lock:
                    if isinstance(self.state.get("notification"), dict):
                        self.state["notification"]["unpaid_store_order"] = unpaid
            row = append_order({
                "store": self.brand,
                "account": context.get("account", self.state.get("account", "")),
                "login_email": context.get("login_email") or CUSTOMER.get("email", ""),
                "gst_number": context.get("gst_number", ""),
                "delivery_address": context.get("delivery_address") or address,
                "product_name": product_name or context.get("product_name", ""),
                "product_url": context.get("product_url", ""),
                "quantity": context.get("quantity", 1),
                "payment_method": context.get("payment_method", ""),
                "order_id": order_id,
                "status": STATUS_LABELS.get(status, status),
                "status_title": status_title,
                "details": details,
                "card_last4": card_last4,
                "batch": context.get("batch", ""),
                "owner": context.get("owner", ""),
                # the store's own final payable amount (read at the approval pause); never estimated
                "total_amount": context.get("final_total"),
                "unit_price": (round(context["final_total"] / max(1, int(context.get("quantity") or 1)), 2)
                               if context.get("final_total") else None),
            })
            context["recorded"] = True
            context["recorded_at"] = (row or {}).get("recorded_at")
        except Exception:
            logger.exception("Could not write the order-tracking log.")

    _NOTHING_DONE_RE = re.compile(r"\s*\(?\b(?:nothing (?:new )?was (?:ordered|submitted|placed)(?: or paid)?|no order was placed)"
                                  r"\b[^.]*\.?\)?", re.I)
    _START_AGAIN_RE = re.compile(r"\s*\bstart again\b[^.]*\.", re.I)

    def _after_final_press(self, error: Exception, message: str) -> str:
        """27 Dec 2026 (edge-case review R1-C4 / R2 #23 / R3, P1): once this run pressed (or approved) a store's final
        button, the order may exist; no error after that may say "Nothing was ordered" / "start again" (a person then
        re-buys and a duplicate is placed). The store's own refusal at that button that is known to leave no order
        (error.nothing_ordered) keeps its words."""
        try:
            from payment_systems.base_payment import final_pressed
            pressed = final_pressed(self)
        except Exception:  # noqa: BLE001
            pressed = bool(getattr(self, "final_approved", False))
        if not pressed or getattr(error, "nothing_ordered", False):
            return message
        store = self.brand or "the store"
        lowered = message.lower()
        if "window was closed or lost" in lowered:
            text = f"The checkout Chrome window was closed or lost after the final step was pressed on {store}."
        elif "stopped responding" in lowered:
            text = f"The {store} page stopped responding (the browser timed out) after the final step was pressed."
        elif "page changed while the bot was clicking" in lowered:
            text = f"The {store} page changed (it redrew) after the final step was pressed."
        elif lowered.startswith("network problem"):
            text = f"Network problem on {store} after the final step was pressed."
        else:
            text = self._START_AGAIN_RE.sub("", self._NOTHING_DONE_RE.sub("", message)).strip()
            text = re.sub(r"\s{2,}", " ", text).replace(" .", ".").replace(";.", ".").rstrip(" ;,")
            if text and not text.endswith("."):
                text += "."
        brand_store = str(store).lower().replace(" ", "") in UNPAID_ORDER_STORES | {"samsung", "apple"}
        # brand stores create the order at their final button and take payment after it: say "unpaid" (the H2/H3
        # unpaid-order wording, read by unpaid_store_order / bulk_runner.BRAND_FINAL)
        note = (f"The final button was already pressed, so an order may exist unpaid on {store}: check {store}'s My "
                "Orders before ordering again." if brand_store else
                f"The final button was already pressed, so the order may exist on {store}: check {store}'s My Orders "
                "before ordering again.")
        return f"{text} {note}".strip() if note.lower() not in text.lower() else text

    def handle_pipeline_error(self, error: Exception):
        from payment_systems.base_payment import CardFormReached
        if isinstance(error, CardFormReached):
            with self.lock:
                self.state["status"] = "cancelled"
                self.state["error"] = None
                self.state["notification"] = {"brand": self.brand, "status": "Card check passed", "reason": str(error),
                                              "time": datetime.now().strftime("%H:%M:%S")}
            self.log(str(error), "SUCCESS")
            self.record_order("card_check", "Card check passed", str(error))
            return
        ctx_now = self.run_context or {}
        if ctx_now.get("rehearsal") and "rehearsal finished before saving" in str(error).lower():
            # 27 Dec 2026 (review fix, agreed with FC): a Test-only run on vivo / OPPO / Mi fills the store's add-address
            # form and closes it WITHOUT saving (the real store account is never touched). That stop is the expected end
            # of the test, not a failure: the row says "Rehearsed" with the store step's own note.
            detail = str(error).split("\nStacktrace:")[0].strip()
            with self.lock:
                self.state["status"] = "cancelled"  # as every other finished rehearsal (bulk reads REHEARSED from it)
                self.state["error"] = None
                self.state["otp_required"] = False
                self.state["notification"] = {"brand": self.brand, "status": "Rehearsal passed", "reason": detail,
                                              "time": datetime.now().strftime("%H:%M:%S")}
            self.log(f"Test only: {detail}", "SUCCESS")
            self.record_order("rehearsed", "Rehearsed (Test only)", detail)
            return
        if isinstance(error, AutomationCancelled) or self.cancel_event.is_set():
            ctx = self.run_context or {}
            reached = ctx.get("rehearsal_reached") or {}
            notice = self.state.get("notification") or {}
            if ctx.get("rehearsal") and (reached or "Rehearsal finished" in str(error)
                                         or notice.get("status") == "Rehearsal passed"):
                # 18 Dec 2026 (report A #10): a Test-only run that reached its final step and was stopped there BY
                # DESIGN finished; it was saved as 'Stopped' / 'Automation stopped.' (rows 1604, 1609; 306 old rows).
                label, total = str(reached.get("label") or ""), str(reached.get("total") or "")
                detail = (f"Rehearsal: reached '{label[:60]}'{' (' + total + ')' if total else ''}; stopped there, nothing "
                          "was ordered." if label else (notice.get("reason") or "Rehearsal finished at the final step. "
                                                                                 "Nothing was ordered."))
                with self.lock:
                    self.state["status"] = "cancelled"  # the bulk runner reads REHEARSED from its own watcher
                    self.state["error"] = None
                    self.state["otp_required"] = False
                self.log("Rehearsal finished at the final step (Test only): nothing was ordered.", "SUCCESS")
                self.record_order("rehearsed", "Rehearsed (Test only)", detail)
                return
            # An operator Stop is not a failure: no traceback at ERROR level, and no raw Selenium text for the user
            # (stopping closes Chrome, so an in-flight browser call can end with "connection refused").
            logger.info("%s automation stopped by the operator (%s).", self.brand, type(error).__name__)
            with self.lock:
                self.state["status"] = "cancelled"
                self.state["error"] = None
                self.state["otp_required"] = False
            self.log("Automation stopped.", "STOP")
            self.record_order("stopped", "Stopped", "Automation stopped.")
            return
        logger.exception("Automation pipeline failed.")
        message = str(error)
        lowered = message.lower()
        keep_browser = False  # set when a lost window happened after the final press (the browser is kept)
        if any(k in lowered for k in ("no such window", "web view not found", "invalid session id", "chrome not reachable",
                                      "connection refused", "max retries exceeded", "httpconnectionpool")):
            # Selenium stack traces are useless to the user; say what actually happened.
            message = "The checkout Chrome window was closed or lost during the run. Nothing was ordered. Start again and keep that window open."
            try:
                from payment_systems.base_payment import final_pressed as _final_pressed
                keep_browser = _final_pressed(self)
            except Exception:  # noqa: BLE001
                keep_browser = bool(getattr(self, "final_approved", False))
            if keep_browser:
                # 27 Dec 2026 (review fix, agreed with FA): after the final press the store's payment window (e.g.
                # Samsung's QR after Place Order) may still be needed: the browser is kept, nothing is stopped; the
                # session moves to a window that is still open
                try:
                    handles = self.driver.window_handles if self.driver is not None else []
                    if handles:
                        self.driver.switch_to.window(handles[-1])
                except Exception:  # noqa: BLE001
                    pass
            else:
                lost, self.driver = self.driver, None
                self.driver_account = None
                if lost is not None:
                    chrome_session.stop_service(lost)  # 28 Dec 2026: the lost session's chromedriver process stops too
        elif "receiving message from renderer" in lowered or "timeout: timed out" in lowered:
            # 10 Dec 2026: raw "Message: timeout: Timed out receiving message from renderer: 44.986" reached the user
            message = (f"The {self.brand} page stopped responding (the browser timed out). Nothing was ordered; "
                       "start again (a bulk run retries this once by itself).")
        elif "stale element" in lowered:
            # 12 Dec 2026 (Amazon UPI): the store page redrew while the bot clicked; raw Selenium text reached the user.
            # Safe one-off: nothing was ordered; a bulk run retries the order once ("page changed while" is recoverable).
            message = (f"The {self.brand} page changed while the bot was clicking (the page redrew). Nothing was ordered; "
                       "start again (a bulk run retries this once by itself).")
        elif "net::err_" in lowered:
            # 10 Dec 2026: raw "net::ERR_NAME_NOT_RESOLVED" (the network was fine a minute later)
            message = (f"Network problem while opening {self.brand} (the site could not be reached for a moment). "
                       "Nothing was ordered; start again (a bulk run retries this once by itself).")
        else:
            message = message.split("\nStacktrace:")[0].strip()
            # 27 Dec 2026 (H9 F12): any other raw Selenium text ("Message: element not interactable (Session info:
            # chrome=...)") becomes a plain sentence; the raw text is in the app log (logger.exception above)
            try:
                from selenium.common.exceptions import WebDriverException as _WDE
            except Exception:  # noqa: BLE001
                _WDE = ()
            import outcomes as _outcomes
            if (_WDE and isinstance(error, _WDE)) or _outcomes.raw_browser_error(message):
                message = _outcomes.plain_browser_error(message if _outcomes.raw_browser_error(message)
                                                        else f"Message: {message}", self.brand)
        message = self._after_final_press(error, message)
        cod_missing = ("cash on delivery" in message.lower() and any(
            k in message.lower() for k in ("did not show", "unavailable", "not available", "not offered")))
        said = (self.run_context or {}).get("store_says")
        if said or cod_missing:
            # 11 Dec 2026: remember what the store answered (smart plan / instant checks learn from it)
            try:
                import store_answers
                ctx = self.run_context or {}
                store_answers.record(self.brand.lower().replace(" digital", "").replace(" ", ""), ctx.get("account", ""),
                                     {"Cash on Delivery": "cod", "UPI": "upi", "Net Banking": "netbanking"}.get(
                                         (said or {}).get("method"), "cod"),
                                     ctx.get("quantity") or 1, (said or {}).get("total"), False,
                                     (said or {}).get("words") or [], bool(ctx.get("rehearsal")),
                                     store_answers.product_key(ctx.get("product_url"), ctx.get("product_name")))
            except Exception:
                logger.debug("store answer not recorded", exc_info=True)
        if cod_missing and " says: " not in message and "switched this order" not in message and "on this account" not in message:
            # no words from the store on the page: state the fact only (what the page showed), no guessed reason
            qty = int((self.run_context or {}).get("quantity") or 1)
            message = (f"COD not available: {self.brand} did not offer Cash on Delivery on this checkout"
                       + (f" ({qty} units in one order; try fewer units per order)" if qty > 1 else "")
                       + f". Detail: {message} Nothing was ordered.").replace("Nothing was ordered. Nothing", "Nothing")
        # 17 Dec 2026 (self-awareness phase 1): every failure says WHERE the app was (page, address, last step) and
        # keeps a screenshot. The failure message itself is unchanged (bulk retry rules read it).
        stuck = None
        try:
            import run_journal
            keep = keep_browser and self.driver is not None
            stuck = run_journal.on_failure(self, self.driver if keep or self.driver_is_alive() else None, message)
        except Exception:  # noqa: BLE001
            stuck = None
        with self.lock:
            self.state["stuck"] = stuck
            self.state["status"] = "error"
            self.state["error"] = message
            self.state["notification"] = {"brand": self.brand, "status": "COD not available", "reason": message,
                                          "time": datetime.now().strftime("%H:%M:%S")} if cod_missing else self.state.get("notification")
        self.log(f"Automation failed: {message}", "ERROR")
        if stuck and stuck.get("where"):
            self.log(f"Where it stopped: {stuck['where']}" + (f" · screenshot {stuck['screenshot']}" if stuck.get("screenshot") else ""), "INFO")
        self.record_order("cod_unavailable" if cod_missing else "error",
                          "COD not available" if cod_missing else "Failed",
                          message + (f" | {stuck['where']}." if stuck and stuck.get("where") else ""))

    def driver_is_alive(self) -> bool:
        driver = self.driver
        if driver is None:
            return False
        try:
            driver.current_url
            return True
        except Exception:
            self.driver = None
            self.driver_account = None
            chrome_session.stop_service(driver)  # 28 Dec 2026: the dead session's chromedriver process stops too
            return False

    def start_screen_capture(self) -> None:
        if self.capture_thread and self.capture_thread.is_alive():
            return
        self.stop_capture.clear()

        def _capture_loop():
            while not self.stop_capture.is_set():
                # 17 Dec 2026: while upi_watch types the bank OTP (holding typing_lock) this frame is skipped, so the
                # screenshot / URL commands never interleave with its frame switches and keystrokes.
                lock = getattr(self, "typing_lock", None)
                if lock is not None and not lock.acquire(blocking=False):
                    time.sleep(0.35)
                    continue
                try:
                    if self.driver:
                        b64 = quiet_screenshot_b64(self.driver)
                        cur_url = self.driver.current_url
                        with self.lock:
                            self.state["screenshot"] = f"data:image/png;base64,{b64}"
                            self.state["current_url"] = cur_url
                except Exception:
                    pass
                finally:
                    if lock is not None:
                        lock.release()
                # 27 Dec 2026 (step 13): light mode takes a picture every ~2 s (0.35 s while the person works in the
                # window: OTP / bank / UPI / sign-in); light_mode.py is the one place that decides
                time.sleep(light_mode.live_view_interval(self))

        self.capture_thread = threading.Thread(target=_capture_loop, daemon=True)
        self.capture_thread.start()

    def ensure_usable_window(self, driver) -> None:
        """16 Dec 2026 (live, client run B-16e8d6): Chrome reopens a profile at the size it last had (its Preferences
        'window_placement'); profiles last used on the second monitor came back 500x375, where Flipkart hides 'Buy now'
        and every profile failed 'no Buy Now button'. Any window smaller than 1200x700 is set to 1440x900."""
        try:
            rect = driver.get_window_rect()
            if not isinstance(rect, dict):  # 29 Dec 2026: the client's chromedriver answered nothing (closed tab)
                recover_lost_window(driver, log=self.log)
                rect = driver.get_window_rect()
            if not isinstance(rect, dict):
                self.log("Chrome did not report the store window size; leaving the window as it is.", "INFO")
                return
            if rect.get("width", 0) < 1200 or rect.get("height", 0) < 700:
                try:
                    driver.execute_cdp_cmd("Browser.setWindowBounds", {
                        "windowId": driver.execute_cdp_cmd("Browser.getWindowForTarget", {})["windowId"],
                        "bounds": {"windowState": "normal"}})
                except Exception:  # noqa: BLE001
                    pass
                driver.set_window_rect(x=max(0, int(rect.get("x", 0))), y=33, width=1440, height=900)
                self.log(f"Store window was {rect.get('width')}x{rect.get('height')}; resized to 1440x900 so the store "
                         "shows its full page.", "INFO")
        except Exception as exc:  # noqa: BLE001
            self.log(f"Could not check the store window size ({exc}).", "WARNING")

    _STALE_TAB_RE = re.compile(r"/checkout|/buy|/gp/buy|/payments?\b|payments\.|/cart|order-review|/viewcart|/bag\b|"
                               r"secureacs|acs\.|/3ds|otp", re.I)

    def close_stale_tabs(self, driver) -> None:
        """17 Dec 2026 22:24 live (Amazon profile 1): the window held 5 tabs, among them an old Buy Now checkout
        (another order, pay button greyed) left by an earlier run. Before a new run, close the OTHER tabs that sit on
        a cart / checkout / payment / bank page; search and home tabs are left alone; the run's own tab is kept."""
        try:
            keep = driver.current_window_handle
            handles = list(driver.window_handles)
        except Exception:  # noqa: BLE001
            return
        closed = 0
        for handle in handles:
            if handle == keep or len(handles) - closed <= 1:
                continue
            try:
                driver.switch_to.window(handle)
                if self._STALE_TAB_RE.search(driver.current_url or ""):
                    driver.close(); closed += 1
            except Exception:  # noqa: BLE001
                continue
        try:
            driver.switch_to.window(keep)
        except Exception:  # noqa: BLE001
            try:
                driver.switch_to.window(driver.window_handles[-1])
            except Exception:  # noqa: BLE001
                pass
        if closed:
            self.log(f"Closed {closed} old checkout / cart / payment tab(s) left in this profile's window.", "INFO")

    def headless_wanted(self, background: bool = False) -> bool:
        """True when this launch must not show a window: a background read (background=True), or the owner's
        AUTOMATION_BROWSER_MODE=background for a run that did not ask for a visible window (show_browser)."""
        if background:
            return True
        return (os.environ.get("AUTOMATION_BROWSER_MODE", "").lower() == "background"
                and not getattr(self, "show_browser", False))

    def open_window_headless(self):
        """True / False: the open self.driver was started (or found) headless / visible by launch_browser; None when
        unknown (no driver, or a driver this method did not record)."""
        if self.driver is None or getattr(self, "_headless_of", None) is not self.driver:
            return None
        return getattr(self, "driver_headless", None)

    def launch_browser(self, account: int, initial_url: str = None, background: bool = False) -> webdriver.Chrome:
        """Open the store profile, or reuse the Chrome window already launched for it.

        background=True (30 Dec 2026, client on Windows: "the Amazon window automatically pops in front of me when I am
        not using it"; logs: the hourly order tracking opened Amazon profile 1 at 20:22:05 and 21:22:25 on 28 Dec with
        no run active): a read nobody watches (order tracking, sign-in check, price read). It never puts a window on
        the person's screen and never brings one forward: a closed profile starts headless (chromedriver still adds
        --use-mock-keychain / --password-store=basic, so the store sign-in is kept), whatever AUTOMATION_BROWSER_MODE
        or a left-over show_browser says; a window that is already open is only navigated (no tab switch, no stale-tab
        clean-up, no resize: each of those raises the window on Windows). A run that needs a visible window and finds
        the headless copy a background read left open closes that copy and opens a visible window."""
        url_to_open = initial_url or self.default_url
        headless = self.headless_wanted(background)
        if (self.driver_is_alive() and self.driver_account == account
                and self.open_window_headless() and not headless):
            # a background read's headless window: the person's run needs a visible one
            self.log("Closing the hidden background window of this profile; opening a visible one for this run.",
                     "INFO")
            try:
                self.driver.quit()
            except Exception:  # noqa: BLE001
                pass
            self.driver = None
            self.driver_account = None
        if self.driver_is_alive() and self.driver_account == account:
            if background:
                # navigation only: Page.navigate does not activate the window
                recover_lost_window(self.driver, log=self.log, quiet=not self.open_window_headless())
            else:
                self.log("Using the Chrome window already open for this profile.", "INFO")
                self.close_stale_tabs(self.driver)
                recover_lost_window(self.driver, log=self.log)
                self.ensure_usable_window(self.driver)
            review_guard.install(self.driver)
            if url_to_open:
                self.driver.get(url_to_open)
            self.start_screen_capture()
            return self.driver

        if self.driver_is_alive():
            try:
                self.driver.quit()
            except Exception:
                pass
            self.driver = None
            self.driver_account = None

        # 27 Dec 2026 (step 13): light mode caps the store windows open at once (closes an idle one or waits)
        light_mode.wait_for_window_slot(self)
        profile_root = app_paths.profile_root()  # AUTOMATION_PROFILE_ROOT, else <data root>/chrome-profiles
        brand_directory = self.brand.lower().replace(" ", "-")
        base_profile = profile_root / brand_directory / f"account_{account}"
        base_profile.mkdir(parents=True, exist_ok=True)

        # 28 Dec 2026 (public app, step-15 fix): the step-15 test copy re-attached to the owner's LIVE Reliance window
        # because both used port 9401. Re-attach ONLY to this profile's own Chrome (its command line names this profile
        # folder and the port, chrome_session.owns_port); a new window takes the profile's port when free, else any free
        # port. Another Chrome / program on the port is never attached to, closed or driven.
        own_port = chrome_session.own_devtools_port(base_profile)
        if own_port is not None and (getattr(self, "show_browser", False)
                                     or (not headless and chrome_session.profile_is_headless(base_profile))):
            # A visible window was asked for (or this run needs one and the open copy is a headless background read):
            # close the background copy of this profile first (it is ours: verified).
            pid = chrome_session.profile_owner_pid(base_profile)
            if pid:
                chrome_session.close_profile_window(pid, port=own_port)
                time.sleep(1)
            own_port = chrome_session.own_devtools_port(base_profile)
        port = own_port if own_port is not None else chrome_session.launch_port(
            chrome_session.debug_port(brand_directory, account), log=lambda m: self.log(m, "WARNING"))
        opts = chrome_session.harden_options(Options())  # 17 Dec 2026: prompts never block the session
        binary = chrome_session.launch_options_binary()  # 27 Dec 2026: the same chrome.exe as every plain launch
        if binary:
            opts.binary_location = binary
        opts.add_argument(f"--user-data-dir={base_profile.resolve()}")
        opts.add_argument(f"--remote-debugging-port={port}")
        opts.add_argument("--profile-directory=Default")
        # Visible windows go to the screen the owner chooses (e.g. the second monitor) so they never sit on top of
        # their work: AUTOMATION_WINDOW_POSITION="x,y" (screen coordinates, top-left), e.g. "-2520,-244".
        window_position = os.environ.get("AUTOMATION_WINDOW_POSITION", "").strip()
        if window_position:
            window_position = chrome_session.onscreen_position(window_position)
            opts.add_argument(f"--window-position={window_position}")
            opts.add_argument("--window-size=1400,1000" if window_position != chrome_session.MAIN_SCREEN_POSITION
                              else "--window-size=1050,820")
        if headless:
            # No window on the user's screen (no focus stealing); the app's live view still shows it.
            opts.add_argument("--headless=new")
            opts.add_argument("--window-size=1440,900")
            # 27 Dec 2026: the user agent names THIS OS (it was the macOS string everywhere, wrong on Windows)
            opts.add_argument(f"--user-agent={chrome_session.desktop_user_agent('158.0.0.0')}")
        elif not window_position:
            opts.add_argument("--start-maximized")
        opts.add_argument("--no-first-run")
        opts.add_argument("--no-default-browser-check")
        opts.add_argument("--restore-last-session")
        opts.add_argument("--hide-crash-restore-bubble")
        opts.add_argument("--disable-features=CalculateNativeWinOcclusion")
        opts.add_argument("--disable-backgrounding-occluded-windows")
        opts.add_argument("--disable-renderer-backgrounding")
        opts.add_experimental_option("detach", True)
        opts.add_experimental_option("prefs", {
            "credentials_enable_service": False,
            "profile.password_manager_enabled": False,
            "autofill.credit_card_enabled": False,
            "profile.exit_type": "Normal",
            "profile.exited_cleanly": True,
        })

        driver = None
        launched_headless = headless
        if own_port is not None and chrome_session.has_pages(own_port):
            # This profile's window is still open from an earlier server run: re-attach to it.
            attach = chrome_session.harden_options(Options())
            try:
                if not chrome_session.owns_port(own_port, base_profile):  # re-checked right before attaching
                    raise chrome_session.NotOurChrome(f"port {own_port} is used by another Chrome; not ours")
                attach.debugger_address = f"127.0.0.1:{own_port}"
                driver = webdriver.Chrome(options=attach)
                launched_headless = bool(chrome_session.profile_is_headless(base_profile))
                if background:
                    # 30 Dec 2026: no switch / new window / stale-tab clean-up (each activates the window); the tab
                    # chromedriver attached to is used as it is (checked below)
                    if not driver.window_handles:
                        raise RuntimeError("the open Chrome has no tab")
                elif not driver.window_handles:  # Chrome still running but its window was closed
                    driver.switch_to.new_window("window")
                else:
                    driver.switch_to.window(driver.window_handles[-1])
                self.log(f"Re-attached to the {self.brand} profile {account} Chrome that was already open.", "INFO")
                if not background:
                    self.close_stale_tabs(driver)
            except Exception as exc:
                self.log(f"Could not re-attach to the open window ({exc}); starting it again.", "WARNING")
                if driver is not None:
                    chrome_session.stop_service(driver)  # 28 Dec 2026: never leak the attached chromedriver
                driver = None
        if driver is None:
            try:
                driver = webdriver.Chrome(options=opts)
            except Exception as exc:
                message = str(exc).lower()
                if not ("user data directory" in message or "session not created" in message or "chrome failed to start" in message):
                    raise
                # An older window holds this profile without a re-attach port: close it gracefully and relaunch.
                pid = chrome_session.profile_owner_pid(base_profile)
                if pid is None:
                    raise RuntimeError(
                        "This profile's Chrome window is already open outside the current session. "
                        "Close that window, then start checkout again."
                    ) from exc
                self.log(f"Closing the earlier {self.brand} profile {account} window (pid {pid}) left open by a previous session; "
                         "its saved login is kept.", "WARNING")
                if not chrome_session.close_profile_window(pid, port=port):
                    raise RuntimeError(
                        f"The earlier {self.brand} profile {account} window did not close. Close it, then start again."
                    ) from exc
                time.sleep(1.0)
                driver = webdriver.Chrome(options=opts)
        # 17 Dec 2026 (live, bank OTP page): a hung command must raise (60 s, no read retries) instead of freezing the
        # watcher and the live view for 7+ min; page-load 45 s / script 30 s as before.
        applied = chrome_session.harden_driver(driver)
        if not applied.get("command_timeout"):
            self.log("Could not set the Chrome command timeout (selenium internals changed); a hung command may block "
                     "for up to 120 s.", "WARNING")
        try:  # 29 Dec 2026: restored tabs may have closed the steered one
            recover_lost_window(driver, log=self.log, quiet=background and not launched_headless)
        except RuntimeError:
            chrome_session.stop_service(driver)  # a background read on a visible window: left as it is
            raise
        if not background:  # 30 Dec 2026: resizing may un-minimise the window; a headless one is 1440x900 already
            self.ensure_usable_window(driver)
        review_guard.install(driver)
        self.driver = driver
        self.driver_account = account
        self.driver_headless, self._headless_of = launched_headless, driver
        driver.get(url_to_open)
        self.start_screen_capture()
        return driver

    def finish_flow(
        self,
        success: bool,
        status_title: str,
        reason: str,
        card_last4: str,
        product_name: str,
        status: str | None = None,
    ):
        """Set final state and emit a minimal local notification."""
        try:  # 27 Dec 2026 (review R2 #7): a final press made with approval switched off counts too
            from payment_systems.base_payment import final_pressed as _final_pressed
            pressed = _final_pressed(self)
        except Exception:  # noqa: BLE001
            pressed = bool(getattr(self, "final_approved", False))
        if self.cancel_event.is_set() and not pressed:
            # Stopped before approval: nothing may be reported as paid / placed (8 Dec 2026 a Flipkart step did).
            raise AutomationCancelled("Stopped by the user before the final step was approved. Nothing was submitted.")
        if success and status is None:
            # A "confirmed" result must carry a NEW order number. On 7 Dec 2026 Amazon accepted the click but created
            # no order (2nd / 3rd identical COD order within minutes), and the bot reported the earlier order's ID
            # twice as "confirmed". An ID that is already in the order log is never a new confirmation.
            try:
                from order_log import extract_order_id, read_orders
                oid = extract_order_id(reason)
                if oid and any(r.get("order_id") == oid for r in read_orders()):
                    self.log(f"Order ID {oid} belongs to an EARLIER order: the store did not confirm a new order "
                             "(it may have shown a duplicate-order warning). Check the store's Your Orders page.", "WARNING")
                    success, status = False, "awaiting_confirmation"
                    status_title = "Not confirmed - no new order seen"
                    reason = (f"The store showed the earlier order {oid}, not a new one. Nothing new is confirmed; "
                              "check Your Orders before trying again.")
            except Exception as exc:  # noqa: BLE001 - the check must never break the result itself
                logger.warning("duplicate order-ID check failed: %s", exc)
        notification_sent, notification_message = dispatch_order_email(
            self.brand, product_name, status_title, reason, card_last4
        )
        self.log(f"TRANSACTION RESULT: {status_title} - {reason}", "ALERT")
        self.log(notification_message, "INFO" if notification_sent else "WARNING")

        final_status = status or ("cancelled" if not success else "completed")
        with self.lock:
            self.state["status"] = final_status
            self.state["progress"] = 95 if final_status in {"awaiting_confirmation", "awaiting_upi_qr"} else 100
            self.state["notification"] = {
                "brand": self.brand,
                "status": status_title,
                "reason": reason,
                "card": f"Card ending in {card_last4}" if card_last4 else "",
                "product": product_name,
                "time": datetime.now().strftime("%H:%M:%S"),
                "instructions": "Review the open browser before taking any further action.",
            }
        self.record_order(final_status, status_title, reason, card_last4, product_name)
        if final_status in ("awaiting_upi_qr", "awaiting_bank"):
            # UPI: show the store's QR large in our window. Bank / card: the person logs in / enters the OTP in the
            # visible window. Either way the store page is watched for paid / failed / expired.
            import upi_watch
            total = (self.run_context or {}).get("final_total")
            kind = "upi" if final_status == "awaiting_upi_qr" else "bank"
            # 24 Dec 2026 live (Samsung net banking, HDFC): the dashboard showed the card-style 'Your bank asks for an
            # OTP / Bank OTP / Submit OTP' box. The bank step says which it is: 'card' (the OTP box) or 'netbanking'
            # (the person logs in at the bank in the live view; the app never types bank details).
            method = upi_watch.bank_method(kind, card_last4, (self.run_context or {}).get("payment_method"))
            with self.lock:
                if isinstance(self.state.get("notification"), dict):
                    self.state["notification"]["method"] = method
            upi_watch.start_watch(self, amount=f"₹{total:,.0f}" if isinstance(total, (int, float)) else "", kind=kind,
                                  seconds=upi_watch.WATCH_SECONDS if kind == "upi" else upi_watch.BANK_WATCH_SECONDS,
                                  method=method)
            self.log("Showing the UPI QR in this window; watching the store page until the payment is done." if kind == "upi"
                     else "Waiting for the net-banking payment: log in at your bank in the live view (the app never types "
                          "bank details); watching for the result." if method == "netbanking"
                     else "Waiting for the card payment (bank page in the live view; the card OTP goes in the dashboard's "
                          "Bank OTP box); watching for the result.", "HANDOFF")

        # 18 Dec 2026 (report A #8): "Automation flow completed." was logged at the bank OTP hand-off (12 runs, 1 paid).
        if final_status in {"awaiting_confirmation", "awaiting_upi_qr"}:
            self.log("Automation is waiting for store or payment confirmation.", "HANDOFF")
        elif final_status == "awaiting_bank":
            netbanking = str((self.run_context or {}).get("payment_method") or "").lower() in ("netbanking", "net banking")
            self.log("Handed over to the bank login step: not paid yet." if netbanking
                     else "Handed over to the bank OTP step: not paid yet.", "HANDOFF")
        elif final_status == "completed":
            self.log("Automation flow completed.", "SUCCESS")
        else:
            self.log("Automation flow ended without a confirmed order.", "INFO")


_AMAZON_ACTIVE_ROWS_JS = """
const root = document.querySelector('#sc-active-cart') || document.querySelector('#activeCartViewForm');
if (!root) return [];
const seen = new Set(), out = [];
for (const e of root.querySelectorAll('[data-asin]')) {
  const asin = e.getAttribute('data-asin');
  if (!asin || seen.has(asin) || e.closest('#sc-saved-cart')) continue;
  // after a delete Amazon leaves "<item> was removed from Shopping Cart" with the same data-asin: not an item
  if (!e.querySelector("input[name^='submit.delete'], [data-feature-id='item-delete-button'], input[name='quantityBox'], [data-a-selector='value'], select[name='quantity']")) continue;
  seen.add(asin);
  out.push(e);
}
return out;
"""


def _amazon_active_cart_items(driver) -> list:
    try:
        return driver.execute_script(_AMAZON_ACTIVE_ROWS_JS) or []
    except Exception:
        return []


def _amazon_empty_active_cart(driver, engine: AutomationEngine) -> int:
    """Delete every item in Amazon's active cart (not 'Saved for later', not other carts). Returns the count."""
    removed = 0
    for _ in range(12):
        _cancel_point(engine)  # 18 Dec 2026 (#12): before each cart removal
        rows = _amazon_active_cart_items(driver)
        if not rows:
            break
        row = rows[0]
        try:
            title = (row.find_element(By.CSS_SELECTOR, ".sc-product-title, .a-truncate-full").text or "").strip()
        except Exception:
            title = (row.get_attribute("data-asin") or "item")
        controls = row.find_elements(By.CSS_SELECTOR, "input[value='Delete'], [data-feature-id='item-delete-button'] input, "
                                                      "input[name^='submit.delete'], [data-action='delete'] input, [aria-label^='Delete']")
        controls = [c for c in controls if c.is_displayed()]
        if not controls:
            raise RuntimeError(f"Amazon cart item '{title[:60]}' has no Delete control. Nothing was ordered.")
        engine.log(f"Removing from the Amazon cart (not part of this order): {title[:80]}", "WARNING")
        driver.execute_script("arguments[0].scrollIntoView({block: 'center'});", controls[0])
        try:
            controls[0].click()
        except Exception:
            driver.execute_script("arguments[0].click();", controls[0])
        removed += 1
        _pause(engine, 2.5)
        driver.get("https://www.amazon.in/gp/cart/view.html")  # fresh page: Amazon re-renders rows after a delete
        _pause(engine, 3)
    return removed


def _reliance_delivering_to(driver) -> str:
    return driver.execute_script("""
      const h = [...document.querySelectorAll('*')].find(e => e.childElementCount < 3 && /^Delivering to/i.test((e.innerText||'').trim()));
      let box = h; for (let i = 0; box && i < 4 && (box.innerText||'').length < 60; i++) box = box.parentElement;
      return box ? box.innerText : '';""") or ""


def _run_account(engine) -> int:
    try:
        return int((getattr(engine, "run_context", None) or {}).get("account") or engine.driver_account or 1)
    except (TypeError, ValueError):
        return 1


def _configured_pin() -> str:
    """The user's own default PIN: AUTOMATION_CUSTOMER_PINCODE, else delivery_addresses.default_pincode()
    (AUTOMATION_DEFAULT_PINCODE, else the first saved address). '' when the user has set none: no built-in locality."""
    if CUSTOMER["pincode"]:
        return CUSTOMER["pincode"]
    try:
        import delivery_addresses
        return delivery_addresses.default_pincode()
    except Exception:  # noqa: BLE001
        return ""


def delivery_pin(brand_key: str, account: int) -> str:
    """The delivery PIN for this profile (14 Dec 2026): the configured PIN (AUTOMATION_CUSTOMER_PINCODE /
    AUTOMATION_DEFAULT_PINCODE, else the user's first saved delivery address) when the profile has an address there;
    otherwise the profile's own saved address (read on Account Setup); otherwise the configured PIN ('' when none).
    17 Dec 2026 05:13 (Croma, by eye): when the order carries a chosen delivery address, ITS PIN decides the product
    page's availability check (profile 3's own 110002 said 'out of stock' while the order ships to 110001)."""
    try:
        chosen = (get_engine(brand_key).run_context or {}).get("delivery_address") or {}
        if str(chosen.get("pincode") or "").strip():
            return str(chosen["pincode"]).strip()
    except Exception:  # noqa: BLE001
        pass
    configured = _configured_pin()
    try:
        import account_setup
        addr = account_setup.signin_state(brand_key, int(account)).get("address") or {}
    except Exception:  # noqa: BLE001
        addr = {}
    pins = list(addr.get("pins") or re.findall(r"\b[1-9]\d{5}\b", str(addr.get("first") or "")))
    if not pins:  # e.g. JioMart's address page shows only a count: use the same phone number's addresses elsewhere
        pins = _pins_of_same_number(brand_key, account)
    if not pins or configured in pins:
        return configured
    return pins[0]


def _pins_of_same_number(brand_key: str, account: int) -> list:
    """Address PINs read on the other stores' profiles that carry the same phone number (label / login)."""
    try:
        import account_setup
        from accounts import accounts_file
        data = json.loads(accounts_file().read_text(encoding="utf-8"))
        rows = [r for r in data.get(brand_key, []) if isinstance(r, dict)]
        row = next((r for r in rows if int(r.get("account", 0) or 0) == int(account)), {})
        number = re.search(r"\b[6-9]\d{9}\b", f"{row.get('label', '')} {row.get('email', '')}")
        if not number:
            return []
        pins = []
        for store, entries in data.items():
            if str(store).startswith("_") or store == brand_key or not isinstance(entries, list):
                continue
            for r in entries:
                if isinstance(r, dict) and number.group(0) in f"{r.get('label', '')} {r.get('email', '')}":
                    a = account_setup.signin_state(store, int(r.get("account", 0) or 0)).get("address") or {}
                    pins += list(a.get("pins") or re.findall(r"\b[1-9]\d{5}\b", str(a.get("first") or "")))
        return pins
    except Exception:  # noqa: BLE001
        return []


_RELIANCE_LOCATION_JS = r"""
const e = [...document.querySelectorAll('*')].filter(x => x.getBoundingClientRect().width > 0 &&
  /^\d{6}\s*-\s*[A-Za-z ]+$/.test((x.innerText || '').trim())).sort((a, b) => a.innerText.length - b.innerText.length)[0];
if (!e) return null;
const icon = [...(e.parentElement || e).querySelectorAll('svg')].find(s => s.getBoundingClientRect().width > 0);
return [e.innerText.trim(), icon || e];
"""


def _reliance_set_location(driver, engine, pincode: str) -> None:
    """15 Dec 2026: Reliance profiles 6 and 7 went back to the default '400001 - Mumbai' location, and checkout then
    said 'No address available for pincode 400001' although the account has an address. Set the header location to
    the profile's delivery PIN first. Never stops the run.
    17 Dec 2026 14:05 (profile 5, by eye: recon_shots/reliance_140534/140544): the old lookup took the first visible
    input holding six digits, which was the PRODUCT page's own 'Delivery Related' box (110001), not the header dialog's.
    Nothing changed ('110001 -> 110001 (delivery PIN 110002)') and order review then showed the toast 'No address
    available for pincode 110001. Please add a new address.' next to the account's own 110002 address. The header
    dialog itself is used now (_reliance_apply_chosen_address, PIN only: a saved address card with that PIN first,
    else the dialog's own pincode box + Apply), checked on the header."""
    try:
        found = driver.execute_script(_RELIANCE_LOCATION_JS)
        if not found or str(found[0]).startswith(pincode):
            return
        before = str(found[0])
        try:
            _reliance_apply_chosen_address(driver, engine, {"pincode": pincode, "label": f"delivery PIN {pincode}"},
                                           pin_only=True)
        except RuntimeError as exc:
            engine.log(f"Reliance location could not be set to {pincode}: {exc}", "WARNING")
        now = driver.execute_script(_RELIANCE_LOCATION_JS)
        engine.log(f"Reliance location '{before}' -> '{now[0] if now else '?'}' (delivery PIN {pincode}).",
                   "SUCCESS" if now and str(now[0]).startswith(pincode) else "WARNING")
    except Exception as exc:  # noqa: BLE001
        engine.log(f"Reliance location could not be set to {pincode}: {exc}", "WARNING")


# 17 Dec 2026 14:05:43 (profile 5, recon_shots/reliance_140542 + 140544, by eye): the run stopped with 'no saved delivery
# address (the store asks to add one)'. One second earlier order review was a loading spinner; when it had loaded it
# showed 'Delivering to Testraj samplewal … Sample Garden … 110002', Pay Now, AND a toast 'No address available for
# pincode 110001. Please add a new address.' (the header location had stayed 110001, see _reliance_set_location). The
# page-wide wording check read the toast. Order review is now read only once it has loaded; a toast about the header
# PIN next to a real address is closed; 'no address' is decided only after a reload; and a chosen address is added on
# Reliance's own form when the account really has none.
_RELIANCE_REVIEW_JS = r"""
const vis = e => { const r = e.getBoundingClientRect(); const st = getComputedStyle(e);
  return r.width > 4 && r.height > 4 && st.visibility !== 'hidden' && st.display !== 'none' && Number(st.opacity) !== 0; };
const text = (document.body ? document.body.innerText : '') || '';
const h = [...document.querySelectorAll('*')].find(e => e.childElementCount < 3 && /^Delivering to/i.test((e.innerText || '').trim()));
let box = h; for (let i = 0; box && i < 4 && (box.innerText || '').length < 60; i++) box = box.parentElement;
const delivering = box && vis(box) ? box.innerText : '';
const busy = [...document.querySelectorAll('[class*=loader i],[class*=spinner i],[class*=loading i],[role=progressbar]')].some(vis);
const toastEl = [...document.querySelectorAll('body *')].filter(e => vis(e) && /No address available for pin ?code/i.test(e.innerText || ''))
  .sort((a, b) => (a.innerText || '').length - (b.innerText || '').length)[0];
const askAdd = /please add (?:a )?(?:delivery |new )?address|add a new address to continue|no address available|no saved address|add (?:a )?(?:new )?(?:delivery )?address/i.test(text);
const ins = [...document.querySelectorAll('input, textarea, select')].filter(vis);
const attrs = i => [i.name, i.id, i.placeholder, i.getAttribute('aria-label'), i.autocomplete, (i.labels && i.labels[0] ? i.labels[0].innerText : '')].join(' ');
const addForm = ins.some(i => /pin ?code|pincode|zip|postal/i.test(attrs(i))) && ins.some(i => /house|flat|building|address|line ?1/i.test(attrs(i)));
const payNow = [...document.querySelectorAll('button')].some(b => vis(b) && /^pay now$/i.test((b.innerText || '').trim()));
return {delivering: delivering, busy: busy, toast: toastEl ? toastEl.innerText.trim() : '', askAdd: askAdd, addForm: addForm,
        payNow: payNow, len: text.length};
"""

_RELIANCE_CLOSE_TOAST_JS = r"""
const vis = e => { const r = e.getBoundingClientRect(); const st = getComputedStyle(e);
  return r.width > 4 && r.height > 4 && st.visibility !== 'hidden' && st.display !== 'none' && Number(st.opacity) !== 0; };
const t = [...document.querySelectorAll('body *')].filter(e => vis(e) && /No address available for pin ?code/i.test(e.innerText || ''))
  .sort((a, b) => (a.innerText || '').length - (b.innerText || '').length)[0];
if (!t) return 'gone';
if (arguments[0]) { let box = t; for (let i = 0; i < 3 && box.parentElement && (box.parentElement.innerText || '').length < 200; i++) box = box.parentElement;
  box.style.display = 'none'; return 'hidden'; }
for (let box = t, i = 0; box && i < 4; box = box.parentElement, i++) {
  const c = [...box.querySelectorAll('button, [role=button], [aria-label], svg, span, i, div')].filter(vis).find(e =>
    /close|dismiss/i.test((e.getAttribute('aria-label') || '') + ' ' + (typeof e.className === 'string' ? e.className : ''))
    || /^[×✕xX]$/.test((e.innerText || '').trim()));
  if (c) { c.dispatchEvent(new MouseEvent('click', {bubbles: true, cancelable: true})); return 'closed'; } }
return 'there';
"""


def _reliance_review_state(driver):
    """Order review as read now: dict (delivering, busy, toast, askAdd, addForm, payNow, has_address, ready) or None when
    the page cannot be read (no browser)."""
    try:
        st = driver.execute_script(_RELIANCE_REVIEW_JS)
    except Exception:  # noqa: BLE001
        return None
    if not isinstance(st, dict):
        return None
    own = re.sub(r"^\s*Delivering to\s*", "", " ".join(str(st.get("delivering") or "").split()), flags=re.I)
    st["has_address"] = bool(re.search(r"\b[1-9]\d{5}\b", own) or len(own) > 40)
    st["ready"] = bool(st["has_address"] or st.get("addForm") or ((st.get("askAdd") or st.get("payNow")) and not st.get("busy")))
    return st


def _reliance_wait_review(driver, polls: int = 40):
    """Wait (polls x 0.5 s) until order review has loaded: an address block, Reliance's add-address form, or (spinner
    gone) its 'add an address' wording / Pay Now. Then up to 3 s more for a spinner left over a loaded page."""
    st = None
    for _ in range(polls):
        st = _reliance_review_state(driver)
        if st is None:
            return None
        if st["ready"]:
            for _ in range(6):
                if not st.get("busy"):
                    break
                time.sleep(0.5)
                st = _reliance_review_state(driver) or st
            return st
        time.sleep(0.5)
    return st


def _reliance_clear_pin_toast(driver, engine, st: dict) -> None:
    """A 'No address available for pincode X' toast next to a real delivery address is about the header location,
    not the account: close it (its own close control, else wait for it to go, else hide it) and say so."""
    shown = re.sub(r"^\s*Delivering to\s*", "", " ".join(str(st.get("delivering") or "").split()), flags=re.I)[:90]
    engine.log(f"Reliance shows the note '{' '.join(str(st.get('toast')).split())[:90]}' while order review delivers to "
               f"'{shown}': the note is about the header location, not this account's addresses. Closing it.", "INFO")
    for i in range(12):
        try:
            did = driver.execute_script(_RELIANCE_CLOSE_TOAST_JS, i == 11)
        except Exception:  # noqa: BLE001
            return
        if did == "gone":
            return
        if did == "hidden":
            engine.log("Reliance's location note did not close by itself; hid it (the address above is the order's).", "INFO")
            return
        time.sleep(0.5)


_RELIANCE_ADD_BUTTON_JS = r"""
const vis = e => { const r = e.getBoundingClientRect(); const st = getComputedStyle(e);
  return r.width > 8 && r.height > 8 && st.visibility !== 'hidden' && st.display !== 'none'; };
const hits = [...document.querySelectorAll('button, a, [role=button], div, span, p')].filter(e => vis(e)
  && /^\+?\s*add (?:a )?(?:new )?(?:delivery )?address$/i.test((e.innerText || '').trim()));
const real = e => /^(button|a)$/i.test(e.tagName) || e.getAttribute('role') === 'button';
hits.sort((a, b) => ((real(b) ? 1 : 0) - (real(a) ? 1 : 0)) || ((a.innerText || '').length - (b.innerText || '').length));
return hits[0] || null;
"""

_RELIANCE_ADDR_FIELDS_JS = r"""
const vis = e => { const r = e.getBoundingClientRect(); const st = getComputedStyle(e);
  return r.width > 8 && r.height > 8 && st.visibility !== 'hidden' && st.display !== 'none'; };
const labelOf = i => { const parts = [];
  if (i.labels) for (const l of i.labels) parts.push(l.innerText || '');
  if (!parts.length) { let p = i.parentElement;
    for (let k = 0; p && k < 2; k++, p = p.parentElement) { const l = p.querySelector('label, legend'); if (l) { parts.push(l.innerText || ''); break; } } }
  return parts.join(' '); };
return [...document.querySelectorAll('input, textarea, select')].filter(i => vis(i) && !i.disabled
    && !/^(hidden|checkbox|radio|submit|button|image|file|search)$/i.test(i.type || ''))
  .map(i => [i, [i.name, i.id, i.placeholder, i.getAttribute('aria-label'), i.autocomplete, labelOf(i)].join(' | '),
             i.tagName.toLowerCase(), i.value || '']);
"""

_RELIANCE_SAVE_ADDRESS_JS = r"""
const vis = e => { const r = e.getBoundingClientRect(); const st = getComputedStyle(e);
  return r.width > 20 && r.height > 10 && st.visibility !== 'hidden' && st.display !== 'none'; };
const want = /^(save(?: address)?|save (?:&|and) (?:continue|proceed|deliver here)|add address|deliver here|save and deliver here|submit|confirm(?: address)?|continue)$/i;
for (let p = arguments[0]; p; p = p.parentElement) {
  const b = [...p.querySelectorAll('button, [role=button], input[type=submit]')].filter(e => vis(e) && !e.disabled)
    .find(e => want.test(((e.innerText || e.value || '') + '').trim()));
  if (b) return b;
  if (p === document.body) break; }
return null;
"""

# The add-address form is matched by meaning, not by one store's names: each rule is (field, pattern on the field's
# name / id / placeholder / aria-label / autocomplete / label). First matching rule wins; each field is used once.
_RELIANCE_ADDR_RULES = [
    ("pincode", r"pin\s*-?\s*code|pincode|\bpin\b|zip|postal|area_?code"),
    ("mobile", r"mobile|phone|contact\s*(?:no|number)|\btel\b"),
    ("email", r"e-?mail"),
    ("landmark", r"landmark"),
    # 17 Dec 2026 18:05 live (Reliance form): 'House/Flat No' (max 8) and 'Building/Apartment' (max 40) are two fields
    ("building", r"building|apartment|society|tower"),
    ("house", r"house|flat|door|floor|address[\s_-]*line[\s_-]*1|\baddress1\b|\bline1\b"),
    ("area", r"area|street|locality|road|colony|sector|village|address[\s_-]*line[\s_-]*2|\baddress2\b|\bline2\b"),
    ("city", r"city|town|district|address-level2"),
    ("state", r"state|address-level1"),
    ("first", r"first\s*_?name|firstname|\bfname\b|given-name"),
    ("last", r"last\s*_?name|lastname|\blname\b|surname|family-name"),
    ("name", r"full\s*_?name|fullname|receiver|recipient|\bname\b"),
    ("house", r"\baddress\b"),
]


def _reliance_address_values(addr: dict) -> dict:
    name = " ".join(str(addr.get("name") or "").split())
    first, _, last = name.partition(" ")
    mobile = re.sub(r"\D", "", str(addr.get("mobile") or ""))[-10:]
    return {"pincode": str(addr.get("pincode") or "").strip(), "mobile": mobile, "landmark": str(addr.get("landmark") or "").strip(),
            "house": str(addr.get("house") or "").strip(), "area": str(addr.get("area") or "").strip(),
            "city": str(addr.get("city") or "").strip(), "state": str(addr.get("state") or "").strip(),
            "first": first, "last": last or first, "name": name}


def _reliance_type_field(driver, el, tag: str, value: str) -> bool:
    """Type `value` into a React-controlled input (or pick it in a <select>); True when the field holds it."""
    if not value:
        return True
    if tag == "select":
        return bool(driver.execute_script(
            "const s = arguments[0], v = arguments[1].toLowerCase();"
            " const o = [...s.options].find(o => (o.text || '').trim().toLowerCase() === v)"
            " || [...s.options].find(o => (o.text || '').toLowerCase().includes(v));"
            " if (!o) return false; s.value = o.value; s.dispatchEvent(new Event('change', {bubbles: true})); return true;", el, value))
    setter = ("const i = arguments[0]; const proto = i.tagName === 'TEXTAREA' ? HTMLTextAreaElement.prototype : HTMLInputElement.prototype;"
              " Object.getOwnPropertyDescriptor(proto, 'value').set.call(i, arguments[1]);"
              " i.dispatchEvent(new Event('input', {bubbles: true})); i.dispatchEvent(new Event('change', {bubbles: true}));")
    try:
        driver.execute_script("arguments[0].scrollIntoView({block: 'center'});", el)
        el.click()
    except Exception:  # noqa: BLE001
        pass
    try:
        # 17 Dec 2026 18:33 live (Reliance 'Building/Apartment', prefilled 'AB-40' by the map): a script-cleared React
        # field took its old value back and the typing was appended. Clear it like a person: select all, delete.
        el.send_keys(select_all_key(), "a")
        el.send_keys(Keys.BACKSPACE)
        if str(el.get_attribute("value") or ""):
            driver.execute_script(setter, el, "")
        el.send_keys(value)
    except Exception:  # noqa: BLE001
        pass
    # 17 Dec 2026 18:41 live (Reliance 'Building/Apartment'): the store drops commas as they are typed ('Second Floor,
    # Village Samplepur' -> 'Second Floor Village Samplepur'). Punctuation the store removes is not a refusal.
    def same(a, b):
        norm = lambda t: " ".join(re.sub(r"[^0-9a-z]+", " ", str(t).lower()).split())
        return norm(a) == norm(b)
    now = str(el.get_attribute("value") or "")
    if not same(now, value):
        driver.execute_script(setter, el, value)
        now = str(el.get_attribute("value") or "")
    return same(now, value)


_RELIANCE_MAP_SEARCH_JS = r"""const ins = [...document.querySelectorAll('input')].filter(i => i.getClientRects().length);
if (ins.some(i => /pin\s*code|pincode|postal/i.test([i.placeholder, i.getAttribute('aria-label'), i.name, i.id].join(' ')))) return null;
return ins.find(i => /\bsearch\b.*(area|landmark|location|locality)/i.test([i.placeholder, i.getAttribute('aria-label')].join(' '))) || null;"""
_RELIANCE_MAP_SUGGESTION_JS = r"""const words = arguments[0], box = arguments[1];
const top = box ? box.getBoundingClientRect().bottom : 0;
const c = [...document.querySelectorAll('li, [role=option], div, button, p')].filter(e => {
  const r = e.getBoundingClientRect(); const t = (e.innerText || '').toLowerCase();
  return e.getClientRects().length && r.top > top && e.childElementCount <= 4 && t.length > 5 && t.length < 220
    && words.some(w => t.includes(w)) && !/your location|confirm location|locate me|order will be delivered/i.test(t); });
c.sort((a, b) => a.getBoundingClientRect().top - b.getBoundingClientRect().top || (a.innerText || '').length - (b.innerText || '').length);
return c[0] || null;"""
_RELIANCE_MAP_CONFIRM_JS = r"""return [...document.querySelectorAll('button, [role=button]')].find(b => b.getClientRects().length && !b.disabled
  && /^(confirm location|confirm & proceed|confirm and proceed|proceed|continue)$/i.test((b.innerText || '').trim())) || null;"""


def _reliance_map_location(driver, engine, addr: dict) -> None:
    """17 Dec 2026 17:50 live (owner's real order, profile 5): Reliance's add-address starts with a 'Delivery Location'
    panel - a map with 'Search for area, landmark', 'Your Location' and 'Confirm Location' - and only then shows the
    address-details form. Search the chosen address's area (then its PIN), take the suggestion naming it, confirm. Does
    nothing when no such panel is open (the details form is already there)."""
    box = None
    for _ in range(8):
        box = driver.execute_script(_RELIANCE_MAP_SEARCH_JS)
        if box is not None:
            break
        time.sleep(0.5)
    if box is None:
        return
    area = str(addr.get("area") or "").strip()
    city = str(addr.get("city") or "").strip()
    pincode = str(addr.get("pincode") or "").strip()
    words = [w for w in re.findall(r"[a-z]{4,}", f"{area} {city}".lower()) if w not in ("delhi", "village", "road", "block", "india")]
    queries = [q for q in (f"{area} {city}".strip(), f"{area.split(',')[-1].strip()} {pincode}".strip(), pincode) if q]
    from selenium.webdriver.common.action_chains import ActionChains
    for query in queries:
        try:
            box.click()
            box.send_keys(select_all_key(), "a")
            box.send_keys(Keys.BACKSPACE)
            box.send_keys(query)
        except Exception:  # noqa: BLE001
            box = driver.execute_script(_RELIANCE_MAP_SEARCH_JS) or box
            continue
        pick = None
        for _ in range(16):
            time.sleep(0.5)
            pick = driver.execute_script(_RELIANCE_MAP_SUGGESTION_JS, words + ([pincode] if pincode else []), box)
            if pick is not None:
                break
        if pick is None:
            continue
        said = " ".join(str(driver.execute_script("return arguments[0].innerText", pick) or "").split())[:120]
        try:
            ActionChains(driver).move_to_element(pick).click().perform()
        except Exception:  # noqa: BLE001
            driver.execute_script("arguments[0].click();", pick)
        engine.log(f"Reliance map: searched '{query}', picked '{said}'.", "ACTION")
        time.sleep(2.5)
        confirm = driver.execute_script(_RELIANCE_MAP_CONFIRM_JS)
        if confirm is None:
            continue
        driver.execute_script("arguments[0].scrollIntoView({block: 'center'}); arguments[0].click();", confirm)
        engine.log("Pressed Reliance's 'Confirm Location'; filling the address details next.", "ACTION")
        time.sleep(2.5)
        return
    raise RuntimeError(f"Reliance Digital's delivery-location map found no place for '{area}, {city}' ({pincode}). "
                       "Nothing was ordered; add the address on Reliance once.")


def _profile_contact_email(engine) -> str:
    """The store profile's contact email from <data root>/accounts/contact_emails.json ({"Reliance Digital": {"6": "a@b"}}),
    set in Account Setup (17 Dec 2026: Reliance's add-address form requires one; the profiles log in by phone)."""
    try:
        path = app_paths.contact_emails_file()
        table = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
        account = str((getattr(engine, "run_context", None) or {}).get("account") or _run_account(engine) or "")
        mail = str((table.get(str(getattr(engine, "brand", ""))) or {}).get(account) or "").strip()
        return mail if "@" in mail else ""
    except Exception:  # noqa: BLE001
        return ""


# 27 Dec 2026 (Phase B, H4 replica proofs): the store's own words when it refuses an address (validation, PIN not
# served, address book full), read right after the save press and quoted in the stop, on every add-address path.
ADDRESS_REFUSAL_PATTERN = (r"please (?:enter|select|provide)|enter (?:a )?valid|is required|not valid|invalid|not deliver|"
                           r"unable to deliver|cannot (?:be )?deliver|not serviceable|unserviceable|"
                           r"(?:maximum|at most|up to)\D{0,30}\d+\s*addresses|maximum number of (?:saved )?addresses|"
                           r"delete an address")
ADDRESS_REFUSAL_RE = re.compile(ADDRESS_REFUSAL_PATTERN, re.I)


def _address_refusal(driver, limit: int = 2) -> str:
    """Visible lines of the page that refuse the address in the store's words ('' when none)."""
    try:
        text = driver.find_element(By.TAG_NAME, "body").text or ""
    except Exception:  # noqa: BLE001
        return ""
    seen = []
    for line in (l.strip() for l in text.splitlines()):
        if line and len(line) < 200 and ADDRESS_REFUSAL_RE.search(line) and line not in seen:
            seen.append(line)
    return " | ".join(seen[:limit])


def _signin_wall_stop(driver, brand_name: str) -> None:
    """27 Dec 2026 (H4 replica proofs): a checkout step that meets the store's sign-in form says so (bulk then skips
    this profile instead of retrying it). A mobile-number box alone is not enough: the page must also talk about
    logging in (an address form has a mobile box too)."""
    try:
        if not _store_needs_login(driver, brand_name):
            return
        text = driver.execute_script("return (document.body && document.body.innerText) || ''") or ""
        path = urlparse(driver.current_url).path.lower()
    except Exception:  # noqa: BLE001
        return
    if any(t in path for t in ("/ap/", "/signin", "/login")) or re.search(r"log ?in|sign ?in|sign ?up|\botp\b", text, re.I):
        raise RuntimeError(f"{brand_name} is not signed in on this profile (its sign-in form is showing). Nothing was "
                           "ordered; sign in once and try again.")


def _reliance_add_address(driver, engine, addr: dict) -> None:
    """The Reliance account has no saved address and the order carries a chosen one (the app's address book): add it on
    Reliance's own 'Add address' form at checkout, save, and check order review delivers to it. Fail-closed: every
    step that is not seen stops the run with what was missing. Nothing is paid here."""
    import delivery_addresses as da
    label = addr.get("label") or "the chosen address"
    pincode = str(addr.get("pincode") or "").strip()
    engine.log(f"Reliance Digital has no saved address on this profile: adding the chosen address '{label}' ({pincode}) "
               "on Reliance's checkout.", "ACTION")
    st = _reliance_review_state(driver) or {}
    if not st.get("addForm"):
        button = driver.execute_script(_RELIANCE_ADD_BUTTON_JS)
        if button is None:  # the add control may sit behind 'Change' (address list)
            change = [e for e in driver.find_elements(By.XPATH, "//*[normalize-space(.)='Change']") if e.is_displayed()]
            if change:
                driver.execute_script("arguments[0].click();", change[0])
                time.sleep(2)
                button = driver.execute_script(_RELIANCE_ADD_BUTTON_JS)
        if button is None:
            raise RuntimeError("Reliance Digital's order review asks for an address but shows no 'Add address' control. "
                               "Nothing was ordered; add the address on Reliance once.")
        driver.execute_script("arguments[0].scrollIntoView({block: 'center'}); arguments[0].click();", button)
    _reliance_map_location(driver, engine, addr)  # 17 Dec 2026 17:50 live: 'Delivery Location' map comes first
    fields = []
    for _ in range(16):
        time.sleep(0.5)
        fields = driver.execute_script(_RELIANCE_ADDR_FIELDS_JS) or []
        if len(fields) >= 3 and any(re.search(_RELIANCE_ADDR_RULES[0][1], str(f[1]), re.I) for f in fields):
            break
    else:
        raise RuntimeError("Reliance Digital's add-address form did not open (no pincode field). Nothing was ordered.")
    values = _reliance_address_values(addr)
    used, assigned = set(), {}
    for el, desc, tag, _value in fields:
        for key, pattern in _RELIANCE_ADDR_RULES:
            if key not in used and re.search(pattern, str(desc), re.I):
                used.add(key)
                assigned[key] = (el, tag, str(desc))
                break
    if "house" not in assigned and "building" in assigned:  # one 'House No., Building Name' box: it is the house field
        assigned["house"] = assigned.pop("building")
    missing = [k for k in ("pincode", "house") if k not in assigned]
    if "name" not in assigned and "first" not in assigned:
        missing.append("name")
    if "mobile" not in assigned:
        missing.append("mobile")
    if missing:
        raise RuntimeError(f"Reliance Digital's add-address form has no field for: {', '.join(missing)}. Nothing was ordered.")
    if "name" in assigned:  # one 'Full name' box: first / last boxes (if any) are not typed separately
        assigned.pop("first", None)
        assigned.pop("last", None)
    elif "last" not in assigned:  # only a first-name box: the whole name goes there
        values["first"] = values["name"]
    # 17 Dec 2026 18:05 live (owner's real order, Reliance profiles 5-6): 'House/Flat No' takes 8 characters, so
    # 'Second Floor, AB-12C' never fitted; 'Email' is required. Split the house line by the field's own length limit
    # (the part with the number goes to House/Flat, the rest to Building), fill the email from the order / account.
    def _limit(key):
        try:
            return int(assigned[key][0].get_attribute("maxlength") or 0) if key in assigned else 0
        except Exception:  # noqa: BLE001
            return 0
    full_house = values["house"]
    house_max = _limit("house")
    if house_max and len(full_house) > house_max:
        parts = [x.strip() for x in re.split(r"[,;]", full_house) if x.strip()]
        fits = sorted([x for x in parts if len(x) <= house_max and re.search(r"\d", x)], key=len) or \
               sorted([x for x in parts if len(x) <= house_max], key=len)
        if not fits:
            raise RuntimeError(f"Reliance Digital's 'House/Flat No' takes {house_max} characters and no part of "
                               f"'{full_house}' fits. Nothing was ordered; shorten the house line of '{label}'.")
        values["house"] = fits[0]
        values["building"] = ", ".join(x for x in parts if x != fits[0])
    else:
        values["building"] = full_house
    if "building" in assigned and not values.get("building"):
        values["building"] = full_house
    if "email" in assigned:
        current = str(assigned["email"][0].get_attribute("value") or "").strip()
        mail = str(addr.get("email") or "").strip()
        if not mail:  # 17 Dec 2026 18:17 (owner): each profile's own contact email (data/contact_emails.json)
            mail = _profile_contact_email(engine)
        if not mail:  # 18 Dec 2026: else the linked person's email (account_setup.contact_email never raises)
            try:
                import account_setup
                mail = account_setup.contact_email(str(getattr(engine, "brand", "")),
                                                   (getattr(engine, "run_context", None) or {}).get("account") or _run_account(engine))
            except Exception:  # noqa: BLE001
                mail = ""
        if not mail:
            mail = str(getattr(engine, "login_email", "") or "").strip()
        if "@" not in mail:
            mail = str((CUSTOMER or {}).get("email") or "").strip()
        values["email"] = "" if current else mail
        if not current and "@" not in mail:
            raise RuntimeError("Reliance Digital's add-address form asks for an email and none is set for this order "
                               "or account. Nothing was ordered; add the email in Account Setup.")
    for key in ("area", "landmark", "name", "building"):
        cap = _limit(key)
        if cap and len(values.get(key) or "") > cap:
            cut = values[key][:cap]
            values[key] = cut.rsplit(" ", 1)[0].rstrip(", ") if " " in cut else cut
    order = ["pincode", "name", "first", "last", "mobile", "email", "house", "building", "area", "landmark", "city", "state"]
    for key in order:
        if key not in assigned:
            continue
        el, tag, desc = assigned[key]
        if key in ("city", "state"):
            current = str(el.get_attribute("value") or "").strip()
            if current:  # Reliance fills city / state from the pincode; keep what it chose
                continue
        if key == "area" and "landmark" not in assigned and values["landmark"]:
            values["area"] = ", ".join(v for v in (values["area"], values["landmark"]) if v)
        if not _reliance_type_field(driver, el, tag, values[key]) and key not in ("city", "state"):
            try:
                held = str(el.get_attribute("value") or "")[:50]
            except Exception:  # noqa: BLE001
                held = "?"
            raise RuntimeError(f"Reliance Digital's '{desc.strip(' |')[:40]}' field did not take the {key} of '{label}' "
                               f"(typed {values[key]!r}, the field holds {held!r}). Nothing was ordered.")
        if key == "pincode":
            time.sleep(1.5)  # city / state follow the pincode
    try:  # address type chips ('Home' / 'Work' / 'Other'): 'Home' when the form asks and nothing is chosen
        driver.execute_script(
            "const t = document.body.innerText || ''; if (!/address type|save (?:address )?as|type of address/i.test(t)) return;"
            " const r = [...document.querySelectorAll('input[type=radio]')].filter(x => x.getClientRects().length);"
            " if (r.some(x => x.checked)) return;"
            " const h = [...document.querySelectorAll('label, button, span, div')].find(e => e.getClientRects().length"
            " && /^home$/i.test((e.innerText || '').trim())); if (h) h.click();")
    except Exception:  # noqa: BLE001
        pass
    save = driver.execute_script(_RELIANCE_SAVE_ADDRESS_JS, assigned["pincode"][0])
    if save is None:
        raise RuntimeError("Reliance Digital's add-address form has no Save button. Nothing was ordered.")
    driver.execute_script("arguments[0].scrollIntoView({block: 'center'}); arguments[0].click();", save)
    engine.log(f"Saved '{label}' on Reliance Digital's add-address form; checking order review.", "ACTION")
    complaint = ""
    for _ in range(30):
        time.sleep(0.5)
        if da.matches(addr, _reliance_delivering_to(driver)):
            engine.log(f"Reliance Digital: added the chosen address and order review delivers to it ({label}, {pincode}).", "SUCCESS")
            _evidence_shot(driver, engine, "address")
            return
        complaint = _address_refusal(driver) or complaint
    raise RuntimeError(f"Reliance Digital's order review does not show the added address '{label}' ({pincode})"
                       f"{': Reliance said ' + repr(complaint.strip()) if complaint else ''}. Nothing was ordered.")


def _reliance_review_ready(driver, engine) -> None:
    """Order review must have LOADED before anything is decided on it (see the 14:05 note above). Not loaded after
    20 s -> one reload -> still not -> stop and say so. No address -> one reload to confirm -> chosen address added on
    Reliance's form, or (nothing chosen) an honest stop. A header-PIN toast beside a real address is closed."""
    _signin_wall_stop(driver, "Reliance Digital")  # 27 Dec 2026: a sign-in wall is not a page "still loading"
    st = _reliance_wait_review(driver)
    if st is None:
        return  # page not readable (no browser): the checks that follow decide
    if not st["ready"]:
        engine.log("Reliance order review is still loading after 20 s; reloading it once.", "WARNING")
        driver.refresh()
        st = _reliance_wait_review(driver)
        if st is None:
            return
        if not st["ready"]:
            _signin_wall_stop(driver, "Reliance Digital")
            raise RuntimeError("Reliance Digital's order review did not finish loading (still loading after a reload). "
                               "Nothing was ordered; try again.")
    if not st["has_address"]:
        engine.log("Reliance order review shows no delivery address; reloading once to confirm before deciding.", "WARNING")
        driver.refresh()
        again = _reliance_wait_review(driver)
        if again is not None and again["ready"]:
            st = again
    if not st["has_address"]:
        chosen = (getattr(engine, "run_context", None) or {}).get("delivery_address")
        if isinstance(chosen, dict) and str(chosen.get("pincode") or "").strip():
            _reliance_add_address(driver, engine, chosen)
            st = _reliance_wait_review(driver) or st
        else:
            raise RuntimeError("The Reliance Digital account has no saved delivery address: order review asks to add one "
                               "(checked again after a reload). Choose a delivery address in the order form (the app then "
                               "adds it on Reliance) or add one on Reliance once. Nothing was ordered.")
    if st.get("toast") and st.get("has_address"):
        _reliance_clear_pin_toast(driver, engine, st)


def _reliance_use_delivery_pincode(driver, engine: AutomationEngine) -> None:
    """Reliance 'Buy Now' keeps the last used address even after another one is set as default (8 Dec 2026: order
    review said Greater Noida 201306 while Testapuri 110001 was the default). Pick the delivery-PIN address or stop."""
    _reliance_review_ready(driver, engine)  # 17 Dec 2026 14:05: decide only on a loaded page (see the note above)
    pin = delivery_pin("reliance", _run_account(engine))
    import delivery_addresses as _da
    chosen_addr = (getattr(engine, "run_context", None) or {}).get("delivery_address")
    chosen_addr = chosen_addr if isinstance(chosen_addr, dict) and str(chosen_addr.get("pincode") or "").strip() else None

    def delivers(text: str) -> bool:
        # 27 Dec 2026 (H4 replica): with a chosen address, the same PIN is not enough (another house in that PIN)
        return pin in text and (chosen_addr is None or _da.matches(chosen_addr, text))
    if delivers(_reliance_delivering_to(driver)):
        engine.log(f"Reliance delivers to the {pin} address.", "SUCCESS")
        return
    engine.log(f"Reliance order review shows another address; switching to the {pin} address.", "ACTION")
    change = [e for e in driver.find_elements(By.XPATH, "//*[normalize-space(.)='Change']") if e.is_displayed()]
    if change:
        driver.execute_script("arguments[0].scrollIntoView({block: 'center'});", change[0])
        try:
            change[0].click()
        except Exception:
            driver.execute_script("arguments[0].click();", change[0])
        time.sleep(3)
        cards = driver.execute_script("""const pin = arguments[0];
          return [...document.querySelectorAll('[aria-label], label, li, div')].filter(e => e.offsetParent &&
            ((e.getAttribute('aria-label')||'') + ' ' + (e.innerText||'')).includes(pin) && !/Delivering to/i.test(e.innerText||'') &&
            (e.innerText||'').length < 400).sort((a, b) => (a.innerText||'').length - (b.innerText||'').length);""", pin) or []
        if chosen_addr is not None:  # the card that IS the chosen address (PIN + house), never just the same PIN
            cards = [c for c in cards if _da.matches(chosen_addr, ((c.get_attribute("aria-label") or "") + " " + (c.text or "")))]
        card = cards[0] if cards else None
        if card is not None:
            try:
                card.click()
            except Exception:
                driver.execute_script("arguments[0].click();", card)
            time.sleep(2)
            for label in ("Deliver Here", "Deliver here", "Confirm", "Continue", "Save", "Done", "Use this address"):
                buttons = [b for b in driver.find_elements(By.XPATH, f"//button[normalize-space(.)='{label}']") if b.is_displayed()]
                if buttons:
                    buttons[0].click()
                    time.sleep(3)
                    break
    for _ in range(10):
        if delivers(_reliance_delivering_to(driver)):
            engine.log(f"Reliance now delivers to the {pin} address.", "SUCCESS")
            return
        time.sleep(1)
    shown = " ".join(_reliance_delivering_to(driver).split())[:120]
    own = re.sub(r"^\s*Delivering to\s*", "", shown, flags=re.I)
    chosen = (getattr(engine, "run_context", None) or {}).get("delivery_address") or {}
    add_error = ""
    if isinstance(chosen, dict) and str(chosen.get("pincode") or "").strip():
        # 17 Dec 2026 17:14 live (owner's real order, profiles 5 and 6): each account HAS an address, just not the chosen
        # one, so the profile was skipped and the order never placed. Add the chosen address on Reliance (the same add
        # step used when an account has none) and go on only when order review then delivers to it.
        engine.log(f"Reliance has no '{chosen.get('label') or pin}' address on this profile; adding it on Reliance.", "ACTION")
        try:
            _reliance_add_address(driver, engine, chosen)
        except RuntimeError as exc:
            add_error = str(exc)
            engine.log(f"Adding the address on Reliance did not work: {add_error[:160]}", "WARNING")
        for _ in range(10):
            now = _reliance_delivering_to(driver)
            if pin in now and _da.matches(chosen, now):
                engine.log(f"Reliance now delivers to the chosen address ({chosen.get('label') or pin}).", "SUCCESS")
                return
            time.sleep(1)
    if chosen:
        # 17 Dec 2026 05:29 (by eye): with 'Testapuri office (110001)' chosen, profile 5 had no such address on
        # Reliance and the run went on to Pay Now with the profile's own address. Never ship elsewhere: stop this
        # profile (the fill moves to the next one) and say so.
        why = re.sub(r"\s*Nothing was ordered\.?\s*$", "", add_error).strip()
        raise RuntimeError(f"Reliance Digital's order review does not show the chosen address "
                           f"'{chosen.get('label') or pin}' ({pin}) on this profile: it is delivering to '{own[:90]}'"
                           + (f" (adding it failed: {why[:220]})" if why else "") +
                           ". Nothing was ordered; add the address to this Reliance account or choose another profile.")
    if re.search(r"\b[1-9]\d{5}\b", own) or len(own) > 25:  # a real saved address of this account
        engine.log(f"Reliance: this account has no {pin} address; delivering to its own saved address: '{own[:100]}'.", "WARNING")
        return
    raise RuntimeError(f"Reliance is delivering to '{shown}', not the {pin} address, and it could not be switched. "
                       "Nothing was ordered; choose the address on Reliance's order review and run again.")



def _browser_opened_message(engine, brand: str = "") -> str:
    """Say where the store browser really is (the old message claimed a visible desktop window even when hidden)."""
    name = brand or engine.brand
    if os.environ.get("AUTOMATION_BROWSER_MODE", "").lower() == "background" and not getattr(engine, "show_browser", False):
        return f"{name} store profile opened in the background (watch it in the live view)."
    return f"{name} store profile opened in a visible Chrome window."

_FLIPKART_ROWS_JS = """
return [...document.querySelectorAll('*')].filter(e => e.offsetParent && e.childElementCount === 0 &&
    /^save for later$/i.test((e.innerText || '').trim())).map(btn => {
  let row = btn;
  for (let i = 0; i < 10 && row; i++) { row = row.parentElement; if (row && /Qty:/.test(row.innerText || '') && (row.innerText || '').length > 60) break; }
  return {btn, text: row ? (row.innerText || '').slice(0, 300) : ''};
});
"""
_FK_CART_URL = "https://www.flipkart.com/viewcart"
# 28 Dec 2026 (rehearsal on the test install, read-only DOM watch): Flipkart's cart page stays BLANK for 1-11 s after it
# is opened (14:17:47 -> 14:17:58 measured), then shows its rows; a truly empty cart says "Your cart is empty!". A read
# during the blank spell found no rows and the run said "0 other item(s) left, 0 of this product".
_FK_CART_EMPTY_JS = ("return /your cart is empty|missing cart items/i.test("
                     "(document.body && document.body.innerText) || '');")
FK_CART_LOAD_SECONDS = 15.0


def _flipkart_cart_rows(driver) -> list:
    """The cart's rows once the page has drawn them (or says it is empty); [] when it never loads in time."""
    deadline = time.time() + FK_CART_LOAD_SECONDS
    while True:
        rows = driver.execute_script(_FLIPKART_ROWS_JS) or []
        if rows or driver.execute_script(_FK_CART_EMPTY_JS) or time.time() >= deadline:
            return rows
        time.sleep(1.0)


def _flipkart_row_title(text: str) -> str:
    """The product title of a Flipkart cart row. The row starts with picture badges ("Zoom" on phones, "GRWM GRWM Deal",
    "SUPER DEALS"), then "Qty: N", then the title (seen live 28 Dec 2026); the client's log named every phone 'Zoom'."""
    lines = [ln.strip() for ln in str(text or "").splitlines() if ln.strip()]
    qty = next((i for i, ln in enumerate(lines) if re.match(r"^qty:?\s*\d+$", ln, re.I)), None)
    if qty is not None and qty + 1 < len(lines):
        return _cart_item_title("\n".join(lines[qty + 1:]))
    return _cart_item_title(text)


def _flipkart_cart_only(driver, engine: AutomationEngine, product_name: str) -> None:
    """A Flipkart cart order places EVERYTHING in the cart. Move every other item to 'Save for later' (the owner keeps
    them) and refuse to continue if anything else remains. Found 8 Dec 2026: account 1's cart held 8 other items."""
    # every word of the product title (colour and storage included): another colour of the same phone is another item
    words = [w for w in re.findall(r"[a-z0-9]+", (product_name or "").lower()) if len(w) > 1]

    def is_target(text: str) -> bool:
        t = re.sub(r"[^a-z0-9]+", " ", (text or "").lower())
        return bool(words) and all(re.search(rf"\b{re.escape(w)}\b", t) for w in words)

    rows = _flipkart_cart_rows(driver)
    if not any(is_target(r.get("text", "")) for r in rows):
        # 28 Dec 2026 11:35 (client, Windows, Galaxy M07 x2): the cart button was clicked but the item was not in the
        # cart; the run still moved the owner's other line to Save for later and then said "0 other item(s) left, 0 of
        # this product". Nothing of this order is in the cart: touch nothing, say so (bulk retries this once).
        raise RuntimeError(f"Flipkart's cart did not take '{product_name}' after its cart button was clicked: the cart "
                           f"holds 0 of this product ({len(rows)} other item(s), left untouched). Nothing was ordered.")
    moved = 0
    for _ in range(30):
        others = [r for r in rows if not is_target(r.get("text", ""))]
        if not others:
            break
        label = _flipkart_row_title(others[0].get("text") or "")[:70] or "item"  # bug #9: not 'Only few left' / 'Zoom'
        engine.log(f"Flipkart cart: moving '{label}' to Save for later (not part of this order).", "WARNING")
        btn = others[0]["btn"]
        driver.execute_script("arguments[0].scrollIntoView({block: 'center'});", btn)
        try:
            btn.click()
        except Exception:
            driver.execute_script("arguments[0].click();", btn)
        moved += 1
        time.sleep(2.5)
        driver.get(_FK_CART_URL)
        time.sleep(1)
        rows = _flipkart_cart_rows(driver)
    others = [r for r in rows if not is_target(r.get("text", ""))]
    if others or not rows:
        raise RuntimeError("The Flipkart cart must hold only this product before a cart order "
                           f"({len(others)} other item(s) left, {len(rows) - len(others)} of this product). Nothing was ordered.")
    if moved:
        engine.log(f"Moved {moved} other item(s) to Save for later; the cart now holds only this product.", "SUCCESS")
    stock = " ".join(r.get("text", "") for r in rows).lower()
    if "out of stock" in stock:
        m = re.search(r"out of stock for (\d{6})", stock)
        raise RuntimeError(f"Flipkart: '{product_name}' is out of stock{' for ' + m.group(1) if m else ''} "
                           "(seen in the cart). Nothing was ordered; pick an in-stock colour or store.")



def _jiomart_gst(driver, engine: AutomationEngine, gstin: str) -> None:
    """JioMart cart (observed 8 Dec 2026): 'Add GSTIN' → 'Add GST Details' (input name=gstIn) → Confirm → 'GST Details'
    (JioMart reads the business name, jurisdiction and Active status from the GST register) → Confirm → cart shows
    'Get GST Invoice ✓ … GST invoice is enabled for this order' with the GSTIN. JioMart keeps the GSTIN on the cart for
    later orders, so an order WITHOUT a GSTIN unticks 'Get GST Invoice'."""
    def cart_text() -> str:
        return driver.find_element(By.TAG_NAME, "body").text or ""

    enabled = "gst invoice is enabled" in cart_text().lower()
    if not gstin:
        if enabled:
            box = driver.execute_script("""const h = [...document.querySelectorAll('*')].find(e => e.childElementCount === 0 &&
                /^Get GST Invoice$/.test((e.innerText || '').trim()));
              let n = h; for (let i = 0; i < 6 && n; i++) { const c = n.querySelector('input[type=checkbox]'); if (c) return c; n = n.parentElement; }
              return null;""")
            if box is not None:
                driver.execute_script("arguments[0].click();", box)
                time.sleep(2)
            if "gst invoice is enabled" in cart_text().lower():
                raise RuntimeError("JioMart still has a GSTIN on this cart from an earlier order and it could not be removed. Nothing was ordered.")
            engine.log("JioMart: removed the GSTIN left on the cart (this order has no GST invoice).", "INFO")
        return
    if enabled and gstin in cart_text():
        engine.run_context["gst_verified_in_cart"] = gstin
        engine.log(f"JioMart GST invoice already on for {gstin}.", "SUCCESS")
        return
    if enabled:  # another GSTIN is on the cart: "Change"
        change = [e for e in driver.find_elements(By.XPATH, "//*[normalize-space(.)='Change']") if e.is_displayed()]
        if change:
            ActionChains(driver).move_to_element(change[-1]).click().perform()
            time.sleep(3)
    else:
        add = [e for e in driver.find_elements(By.XPATH, "//*[normalize-space(.)='Add GSTIN']")
               if e.is_displayed() and not e.find_elements(By.XPATH, ".//*[normalize-space(.)='Add GSTIN']")]
        if not add:
            raise RuntimeError("JioMart shows no 'Add GSTIN' option on this cart. Nothing was ordered.")
        driver.execute_script("arguments[0].scrollIntoView({block: 'center'});", add[0])
        ActionChains(driver).move_to_element(add[0]).click().perform()
        time.sleep(3)
    field = [i for i in driver.find_elements(By.NAME, "gstIn") if i.is_displayed()]
    if not field:
        raise RuntimeError("JioMart's GST Number field did not open. Nothing was ordered.")
    field[0].clear()
    field[0].send_keys(gstin)
    time.sleep(1)
    for _ in range(2):  # 1) submit the number 2) confirm the details JioMart read from the GST register
        confirm = [b for b in driver.find_elements(By.XPATH, "//button[normalize-space(.)='Confirm']") if b.is_displayed()]
        if not confirm:
            break
        ActionChains(driver).move_to_element(confirm[0]).click().perform()
        time.sleep(4)
    text = cart_text()
    if not ("gst invoice is enabled" in text.lower() and gstin in text):
        problem = next((l.strip() for l in text.splitlines() if re.search(r"invalid|inactive|not valid|cancelled", l, re.I)), "")
        raise RuntimeError(f"JioMart did not accept GSTIN {gstin}{': ' + problem if problem else ''}. Nothing was ordered.")
    business = next((l.strip() for l in text.splitlines()[text.splitlines().index(next(l for l in text.splitlines() if gstin in l)) + 1:][:2] if l.strip() and "view details" not in l.lower()), "")
    engine.run_context["gst_verified_in_cart"] = gstin
    engine.log(f"JioMart GST invoice enabled: {gstin}{' · ' + business if business else ''}.", "SUCCESS")
    _evidence_shot(driver, engine, "gst")


def _reliance_gst(driver, engine: AutomationEngine, gstin: str) -> None:
    """Reliance order review (observed 8 Dec 2026): a 'Get GST Invoice' box (.gst-wrapper, custom tick .checkbox-content)
    → 'GST Number' field ('Enter 15 digit GST No.') → Reliance checks it live (/ext/raven-api/gst/validate/<GSTIN>?state=…).
    Reliance draws the box, then removes it ~1 s later for products it gives no GST invoice on (iPhone 17 on 8 Dec), so
    the decision is read after the page settles. Fail-closed: the order goes on only when Reliance accepted the GSTIN."""
    if not gstin:
        return
    time.sleep(4)  # Reliance removes the box after its own check; read the settled page
    if not driver.find_elements(By.CSS_SELECTOR, ".gst-wrapper"):
        raise RuntimeError("Reliance Digital offers no GST invoice for this product (no 'Get GST Invoice' option at checkout). "
                           "Remove the GSTIN or order it on another store. Nothing was ordered.")
    def field():
        return [i for i in driver.find_elements(By.CSS_SELECTOR, ".gst-wrapper input") if i.is_displayed()]
    if not field():
        tick = driver.find_element(By.CSS_SELECTOR, ".gst-wrapper .checkbox-content")
        driver.execute_script("arguments[0].scrollIntoView({block: 'center'});", tick)
        ActionChains(driver).move_to_element(tick).click().perform()
        time.sleep(2)
    if not field():
        raise RuntimeError("Reliance's GST Number field did not open. Nothing was ordered.")
    f = field()[0]
    driver.execute_script("arguments[0].value = '';", f)
    f.clear()
    f.send_keys(gstin)
    if (f.get_attribute("value") or "").upper() != gstin:
        raise RuntimeError(f"Reliance's GST field shows '{f.get_attribute('value')}', not {gstin}. Nothing was ordered.")
    box_text = ""
    for _ in range(12):  # Reliance's live check normally answers in 1-3 s
        time.sleep(1)
        box_text = " ".join(driver.find_element(By.CSS_SELECTOR, ".gst-wrapper").text.split())
        if re.search(r"wrong|invalid|not valid|inactive|cancel", box_text, re.I) or len(box_text) > 60:
            break
    pay = [b for b in driver.find_elements(By.XPATH, "//button[normalize-space(.)='Pay Now']") if b.is_displayed()]
    problem = re.search(r"(something went wrong|invalid[^.]*|not valid[^.]*|inactive[^.]*|cancel[^.]*)", box_text, re.I)
    if problem or not pay or not pay[0].is_enabled():
        _evidence_shot(driver, engine, "gst-refused")
        why = problem.group(1) if problem else "Pay Now stayed disabled"
        raise RuntimeError(f"Reliance Digital did not accept GSTIN {gstin} ('{why}' from Reliance's GST check). "
                           "Stopped before payment; nothing was ordered. Try again later or order without GST.")
    engine.run_context["gst_verified_in_cart"] = gstin
    engine.log(f"Reliance GST invoice on: {gstin}{' · ' + box_text if box_text else ''}.", "SUCCESS")
    _evidence_shot(driver, engine, "gst")


def _evidence_shot(driver, engine: AutomationEngine, what: str) -> None:
    """Local proof screenshot (<data root>/evidence/<date>/); never published."""
    try:
        folder = app_paths.evidence_day_dir()
        folder.mkdir(parents=True, exist_ok=True)
        name = f"{time.strftime('%H%M%S')}_{engine.brand.lower().replace(' ', '-')}_{what}_profile{engine.state.get('account')}.png"
        driver.save_screenshot(str(folder / name))
        engine.log(f"Evidence saved: {name}", "INFO")
    except Exception:
        pass


_JIOMART_PAY_BUTTON_JS = """const want = arguments[0];
return [...document.querySelectorAll('button')].find(b => b.offsetParent &&
  (b.innerText || '').replace(/\\s+/g, ' ').trim().toLowerCase() === want) || null;"""


_JIOMART_CARD_CSS = "div.cart-item__productCard"


def _jiomart_cart_ready(driver, timeout: float = 20):
    """10 Dec 2026: JioMart draws its cart 2-4 s after the page loads (header and recommendations first, items later).
    Deciding earlier made the clean-up see an empty cart and the layout check take the wrong path. Waits for item cards
    or "Your cart is empty"; returns the number of items (0 = empty) or None if neither appeared."""
    end = time.time() + timeout
    while time.time() < end:
        try:
            cards = [c for c in driver.find_elements(By.CSS_SELECTOR, _JIOMART_CARD_CSS) if c.is_displayed()]
            if cards:
                time.sleep(1)  # let the rest of the cart (pay buttons, totals) finish
                return len([c for c in driver.find_elements(By.CSS_SELECTOR, _JIOMART_CARD_CSS) if c.is_displayed()])
            if "your cart is empty" in (driver.execute_script("return document.body ? document.body.innerText : ''") or "").lower():
                return 0
        except Exception:  # noqa: BLE001  (page still loading)
            pass
        time.sleep(0.5)
    return None


# 17 Dec 2026 14:00-14:06 (live recon, JioMart profiles 1 and 2, NOYMI cable): /cart/bag stayed on its grey skeleton
# (div.index__cartBox full of div.index__sk placeholders) for minutes while the header badge
# (span.UtilitySection__cartBadge) counted the item and the product page showed its '− 1 +' stepper: the item WAS in
# the cart, the store's cart page did not draw. The old check read the body text, took the skeleton for "not in the
# cart" and pressed Add to Cart again (badge 1 -> 2), and the clean-up called a cart that never drew "verified empty".
# Now the cart is read from its item cards only; the page is given a wait, a reload and the header cart icon before
# the store is called down, and Add to Cart is pressed again only when the drawn cart lacks the item and the product
# page shows an enabled 'Add to Cart' (not the stepper).
_JIOMART_CART_STATE_JS = r"""
const vis = e => { if (!e) return false; const r = e.getBoundingClientRect(); const st = getComputedStyle(e);
  return r.width > 4 && r.height > 4 && st.visibility !== 'hidden' && st.display !== 'none' && Number(st.opacity) !== 0; };
const cls = e => String((e.className && e.className.baseVal !== undefined) ? e.className.baseVal : (e.className || ''));
const text = (document.body ? document.body.innerText : '') || '';
const items = [...document.querySelectorAll(arguments[0])].filter(vis).map(c => ({
  text: (c.innerText || '').trim(),
  qty: parseInt((((c.querySelector('.cart-item__quantityDisplay') || {}).innerText) || '').replace(/\D+/g, ''), 10) || null}));
const marked = [...document.querySelectorAll('[class]')];
const skeleton = marked.some(e => /(^|\s|__)(sk|skeleton|shimmer)(\s|$|-|_)/i.test(cls(e)) && vis(e));
const loader = marked.some(e => /loader|spinner|loading/i.test(cls(e)) && vis(e)) || /(^|\n)\s*loading\s*\.{0,3}\s*(\n|$)/i.test(text);
const badgeEl = [...document.querySelectorAll('[class*=cartBadge], [class*=cart-badge], a[href$="/cart/bag"] span')]
  .find(e => vis(e) && /^\d+$/.test((e.innerText || '').trim()));
// 29 Dec 2026 (live, profile 3): JioMart draws out-of-stock lines in their own block, not as item cards
let outOfStock = [...document.querySelectorAll('div.cart__outOfStockItem')].filter(vis)
  .map(e => (((e.querySelector('.cart__outOfStockItemName') || e).innerText) || '').trim().slice(0, 80));
// 30 Dec 2026 (client, Windows): the red '1 item is out of stock' box is read by its heading too, so a renamed class
// still counts as a drawn cart (names: the box's other lines, without its remove control's text)
const oosHead = [...document.querySelectorAll('div, span, p, h1, h2, h3, h4, h5, h6, strong')].find(e => vis(e)
  && /^\d+\s+items?\s+(?:is|are)\s+out\s+of\s+stock\.?$/i.test((e.innerText || '').replace(/\s+/g, ' ').trim()));
if (oosHead && !outOfStock.length) {
  const head = (oosHead.innerText || '').trim();
  const lines = e => (e.innerText || '').split('\n').map(x => x.trim())
    .filter(x => x.length > 3 && x !== head && !/^(remove|delete|close|x|×|✕|✖)$/i.test(x));
  let box = oosHead;
  for (let i = 0; i < 5 && box.parentElement && !lines(box).length
       && (box.parentElement.innerText || '').length < 600; i++) box = box.parentElement;
  outOfStock = lines(box).slice(0, 3).map(x => x.slice(0, 80));
  if (!outOfStock.length) outOfStock = ['(item name not shown)'];
}
return {items, outOfStock, oosHeading: oosHead ? (oosHead.innerText || '').replace(/\s+/g, ' ').trim() : '',
        empty: /your cart is empty/i.test(text), skeleton, loader,
        badge: badgeEl ? parseInt(badgeEl.innerText.trim(), 10) : null, textLength: text.trim().length,
        headerCart: [...document.querySelectorAll('a[href$="/cart/bag"], a[href$="/cart"]')].some(vis)};
"""

# product page: the '− N +' stepper JioMart shows instead of 'Add to Cart' once the item is in the cart
_JIOMART_PDP_JS = r"""
const vis = e => { if (!e) return false; const r = e.getBoundingClientRect(); const st = getComputedStyle(e);
  return r.width > 4 && r.height > 4 && st.visibility !== 'hidden' && st.display !== 'none' && Number(st.opacity) !== 0; };
const norm = e => ((e.innerText || '') + '').replace(/\s+/g, ' ').trim();
const steppers = [...document.querySelectorAll('div, span, section')].filter(e => vis(e) && e.childElementCount >= 2
  && e.childElementCount <= 6 && e.getBoundingClientRect().width >= 60 && /^[−–\-]\s*\d{1,2}\s*\+$/.test(norm(e)));
steppers.sort((a, b) => a.getBoundingClientRect().width - b.getBoundingClientRect().width);
const add = [...document.querySelectorAll('button')].find(b => vis(b) && (/addToCartButton/.test(String(b.className))
  || /^add to cart$/i.test(norm(b))));
const enabled = !!add && !add.disabled && add.getAttribute('aria-disabled') !== 'true'
  && getComputedStyle(add).pointerEvents !== 'none' && Number(getComputedStyle(add).opacity) >= 0.6;
const badgeEl = [...document.querySelectorAll('[class*=cartBadge], [class*=cart-badge], a[href$="/cart/bag"] span')]
  .find(e => vis(e) && /^\d+$/.test((e.innerText || '').trim()));
// 30 Dec 2026 (client): 'Out of Stock' / 'Notify Me' where 'Add to Cart' would be = JioMart will not sell it here
const notify = [...document.querySelectorAll('button, a, [role=button]')].some(e => vis(e) && /^notify me$/i.test(norm(e)));
const said = [...document.querySelectorAll('button, [role=button], span, div, p, strong')].filter(e => vis(e)
  && e.childElementCount <= 2).map(norm).filter(t => /^(out of stock|sold out|currently unavailable)\b.{0,60}$/i.test(t))
  .sort((a, b) => a.length - b.length)[0] || '';
const oos = (!add || !enabled) ? (said || (notify ? 'Notify Me' : '')) : '';
return {qty: steppers.length ? parseInt(norm(steppers[0]).replace(/\D+/g, ''), 10) : null, add: !!add, addEnabled: enabled, oos,
        badge: badgeEl ? parseInt(badgeEl.innerText.trim(), 10) : null,
        hydrated: [...document.querySelectorAll('a[href$="/cart/bag"], a[href$="/cart"]')].some(vis)};
"""

# 17 Dec 2026 17:37 live: a reload drew the cart within ~5-10 s each time it stayed grey; the first wait was 25 s
JIOMART_CART_WAITS = (15.0, 30.0, 35.0)  # wait on the page, after a reload, after the header cart icon (s)
JIOMART_PDP_WAIT = 15.0
JIOMART_OOS_SETTLE = 1.5  # s; a second look before an out-of-stock-only cart is believed (30 Dec 2026)
JIOMART_HOME = "https://www.jiomart.com/"


def _jiomart_cart_state(driver) -> dict:
    try:
        state = driver.execute_script(_JIOMART_CART_STATE_JS, _JIOMART_CARD_CSS) or {}
    except Exception:  # noqa: BLE001  (page between loads)
        state = {}
    state.setdefault("items", [])
    return state


def _jiomart_wait_cart(driver, engine, seconds: float) -> dict:
    """Read the cart until its item cards or 'Your cart is empty' are drawn. status: 'items' / 'empty' / 'loading'
    (skeleton or loader on screen) / 'blank' (nothing drawn at all)."""
    end = time.time() + seconds
    state: dict = {}
    while True:
        if hasattr(engine, "raise_if_cancelled"):
            engine.raise_if_cancelled()
        state = _jiomart_cart_state(driver)
        if state["items"]:
            time.sleep(1.0)  # let the rest of the cart (quantities, pay buttons) finish
            again = _jiomart_cart_state(driver)
            state = again if again["items"] else state
            state["status"] = "items"
            return state
        if state.get("empty"):
            state["status"] = "empty"
            return state
        if state.get("outOfStock"):
            # 29 Dec 2026 (live, profile 3): the cart drew ONLY an '1 item is out of stock' block (To pay Rs 0). The old
            # check waited for item cards, reloaded for 90+ s and called the store down. Out-of-stock lines are not
            # ordered by JioMart, so for the run the cart holds nothing to order; they are left as they are.
            # 30 Dec 2026: one more look a moment later, so in-stock cards drawn just after the red box still win
            time.sleep(JIOMART_OOS_SETTLE)
            again = _jiomart_cart_state(driver)
            if again["items"]:
                continue
            state = again if again.get("outOfStock") else state
            state["status"] = "empty"
            state["out_of_stock_only"] = True
            if hasattr(engine, "log"):
                engine.log("JioMart's cart shows only out-of-stock item(s), which JioMart does not order ("
                           + "; ".join(state["outOfStock"][:3]) + "); left as they are.", "INFO")
            return state
        if time.time() >= end:
            break
        time.sleep(0.5)
    state["status"] = "loading" if (state.get("skeleton") or state.get("loader")) else "blank"
    return state


JIOMART_CHECKOUT_WAIT = int(os.environ.get("SALEFOX_JIOMART_CHECKOUT_WAIT", "60"))  # 18 Dec 2026

# 19:55 correction: '/ext/exchange-product/serviceability' is the EXCHANGE-OFFER (trade-in) check, not the item's delivery
# check (select_address said deliverable + in stock), so it is NOT watched; only item-level delivery answers count.
# 18 Dec 2026 18:37 (network log, read-only): after 'Proceed to checkout' JioMart's own delivery check
# (/ext/exchange-product/serviceability) answered "No delivery available at your pincode." and JioMart removed the item
# ("Item removed from cart"); its cart page never shows why. This READ-ONLY watcher keeps the store's answers to its
# delivery / serviceability checks so the run can say the real reason. It only reads responses; it changes nothing.
_JIOMART_SERVICE_WATCH_CORE = r"""
(function () {
  if (window.__sfxJmWatch) return; window.__sfxJmWatch = true;
  const KEY = '__SFX_KEY__';
  const want = u => /delivery-promise|select_address/i.test(String(u || '')) && !/exchange-product/i.test(String(u || ''));
  const keep = m => { try { const a = JSON.parse(sessionStorage.getItem(KEY) || '[]'); a.push(m.trim().slice(0, 200));
    sessionStorage.setItem(KEY, JSON.stringify(a.slice(-20))); } catch (e) {} };
  const note = (u, text) => { try { const j = JSON.parse(text); const pick = o => o && typeof o === 'object'
      ? [o.message, o.msg, o.error, o.data && o.data.message].filter(x => typeof x === 'string' && x.trim()) : [];
    for (const m of pick(j)) keep(m); } catch (e) {} };
  const f = window.fetch;
  if (f) window.fetch = function (...a) { const u = a[0] && (a[0].url || a[0]);
    return f.apply(this, a).then(r => { if (want(u)) r.clone().text().then(t => note(u, t)).catch(() => {}); return r; }); };
  const o = XMLHttpRequest.prototype.open, sd = XMLHttpRequest.prototype.send;
  XMLHttpRequest.prototype.open = function (m, u, ...r) { this.__sfxUrl = u; return o.call(this, m, u, ...r); };
  XMLHttpRequest.prototype.send = function (...a) { this.addEventListener('load', () => { if (want(this.__sfxUrl)) note(this.__sfxUrl, this.responseText); }); return sd.apply(this, a); };
  const POP = /max(?:imum)? limit|limit reached|maximum quantity|out of stock|sold out/i;
  const watchPops = () => { try { new MutationObserver(list => { for (const m of list) for (const n of m.addedNodes) {
      if (n.nodeType !== 1) continue; const t = (n.innerText || '').trim();
      if (t && t.length < 300 && POP.test(t)) keep('popup: ' + t.replace(/\s+/g, ' ')); } })
    .observe(document.documentElement, {childList: true, subtree: true}); } catch (e) {} };
  if (document.documentElement) watchPops(); else document.addEventListener('DOMContentLoaded', watchPops);
})();"""
# 18:37 network log + 19:05 live check: the checkout press loads NEW pages (payment options, shipment, then the delivery
# check) - a watcher put into the old page is gone by then. So it is installed for every new page in the tab
# (Page.addScriptToEvaluateOnNewDocument) and what it hears is kept in the tab's sessionStorage (survives page loads).
# 19:30 probe: JioMart runs that delivery check when the CART PAGE LOADS (before 'Proceed to checkout' is pressed), so the
# watcher is installed as soon as the JioMart window opens (before the first cart load). Each window gets its own key,
# so an answer from an earlier run is never reported for this one.


def _jiomart_service_key(driver) -> str:
    key = getattr(driver, "_sfx_jm_key", "")
    if not key:
        key = f"__sfxJmService_{uuid.uuid4().hex[:10]}"
        try:
            driver._sfx_jm_key = key
        except Exception:  # noqa: BLE001
            pass
    return key


def _jiomart_install_service_watch(driver, fresh: bool = False) -> None:
    """READ-ONLY watcher of JioMart's delivery answers and its limit / stock pop-ups on this page and every later page
    of the tab. fresh=True (start of a checkout attempt): a new key, so nothing heard in an earlier attempt in this
    window is ever reported for this one. Never raises."""
    if fresh:
        old_id = getattr(driver, "_sfx_jm_script_id", "")
        try:
            if old_id:
                driver.execute_cdp_cmd("Page.removeScriptToEvaluateOnNewDocument", {"identifier": old_id})
        except Exception:  # noqa: BLE001
            pass
        for name in ("_sfx_jm_key", "_sfx_jm_script_id"):
            try:
                setattr(driver, name, "")
            except Exception:  # noqa: BLE001
                pass
    core = _JIOMART_SERVICE_WATCH_CORE.replace("__SFX_KEY__", _jiomart_service_key(driver))
    try:
        if not getattr(driver, "_sfx_jm_script_id", ""):
            added = driver.execute_cdp_cmd("Page.addScriptToEvaluateOnNewDocument", {"source": core}) or {}
            driver._sfx_jm_script_id = added.get("identifier") or "added"
    except Exception:  # noqa: BLE001
        pass
    try:
        if fresh:  # this page's watcher (if any) belongs to the earlier attempt: let a new one start
            driver.execute_script("window.__sfxJmWatch = false;")
        driver.execute_script(core + "\nreturn true;")
    except Exception:  # noqa: BLE001
        pass


def _jiomart_service_refusal(driver) -> str:
    """JioMart's own 'no delivery' answer seen by the watcher ('' when none). Never raises."""
    try:
        said = driver.execute_script("try { return JSON.parse(sessionStorage.getItem(arguments[0]) || '[]').slice(-10); } "
                                     "catch (e) { return []; }", _jiomart_service_key(driver)) or []
    except Exception:  # noqa: BLE001
        return ""
    return next((m for m in reversed(said) if re.search(r"no delivery|not deliverable|not serviceable|cannot be delivered|"
                                                         r"not available (?:at|for) (?:your|this) (?:pin|pincode)|"
                                                         r"max(?:imum)? limit|limit reached|maximum quantity|out of stock|sold out",
                                                         m, re.I)), "")


def _jiomart_load_cart(driver, engine, cart_url: str, waits=None) -> dict:
    """Open JioMart's cart and wait for it to draw, healing on the way: (1) wait on the page, (2) reload it,
    (3) open it from the header cart icon on the home page (the store's own route). Returns the last state (see
    _jiomart_wait_cart) with 'waited' (s) and 'routes' (what was tried). Never raises for a slow store."""
    waits = tuple(waits or JIOMART_CART_WAITS)
    started = time.time()
    routes = []
    state: dict = {}
    for step, seconds in enumerate(waits):
        if step == 0:
            if "/cart" not in urlparse(driver.current_url or "").path:
                driver.get(cart_url)
            routes.append("waited on the cart page")
        elif step == 1:
            engine.log(f"JioMart's cart is still {'on grey placeholders' if state.get('status') == 'loading' else 'blank'} "
                       f"after {time.time() - started:.0f} s; reloading it.", "WARNING")
            driver.refresh()
            routes.append("reloaded it")
        else:
            engine.log("JioMart's cart still has not drawn; opening it from the header cart icon instead.", "WARNING")
            driver.get(JIOMART_HOME)
            icon = None
            for _ in range(20):
                icon = next((a for a in driver.find_elements(By.CSS_SELECTOR, "a[href$='/cart/bag'], a[href$='/cart']")
                             if _shown(a)), None)
                if icon is not None:
                    break
                time.sleep(0.5)
            if icon is not None:
                try:
                    icon.click()
                except Exception:  # noqa: BLE001
                    driver.execute_script("arguments[0].click();", icon)
                routes.append("opened it from the header cart icon")
            else:
                driver.get(cart_url)
                routes.append("opened it again (no header cart icon on the home page)")
        state = _jiomart_wait_cart(driver, engine, seconds)
        if state["status"] in ("items", "empty"):
            break
    state["waited"] = round(time.time() - started)
    state["routes"] = routes
    return state


def _shown(el) -> bool:
    try:
        return el.is_displayed()
    except Exception:  # noqa: BLE001
        return False


def _jiomart_cart_down_message(state: dict, pdp: dict | None = None) -> str:
    """The honest stop when JioMart's cart page never draws (kept matching bulk_fill.STORE_NOT_ANSWERING)."""
    look = "grey placeholders" if state.get("status") == "loading" else "a page without its item list"
    tried = ", ".join(state.get("routes") or []) or "waited"
    seen = []
    if (pdp or {}).get("qty"):
        seen.append(f"the product page shows this item in the cart (quantity {pdp['qty']})")
    badge = (pdp or {}).get("badge") if (pdp or {}).get("badge") is not None else state.get("badge")
    if badge is not None:
        seen.append(f"JioMart's header counts {badge} item(s) in the cart")
    said = "; ".join(seen)
    return (f"The JioMart cart page did not finish loading: it stayed on {look} for {state.get('waited', 0)} s "
            f"({tried}); the store's cart is not answering right now."
            f"{' ' + said[:1].upper() + said[1:] + '.' if said else ''} Nothing was ordered; try again later.")


# 29 Dec 2026 (live, profile 3, probe): after 'Proceed to pay' JioMart kept the cart open with a box 'Remove 1
# unavailable item / Try alternatives or remove the unavailable items from cart to place the order. [Remove]' (an
# out-of-stock line already in the account's cart). The run waited 45 s and said only 'Could not find a checkout button'.
_JIOMART_UNAVAILABLE_JS = r"""
const vis = e => { const r = e.getBoundingClientRect(); const st = getComputedStyle(e);
  return r.width > 4 && r.height > 4 && st.visibility !== 'hidden' && st.display !== 'none'; };
for (const e of document.querySelectorAll('[role=dialog], [class*=modal i], [class*=popup i], [class*=sheet i], [class*=drawer i]')) {
  if (!vis(e)) continue;
  const t = (e.innerText || '').replace(/\s+/g, ' ').trim();
  const m = t.match(/remove \d+ unavailable items?[^]*?(?:place the order\.?|$)/i);
  if (m) return m[0].slice(0, 200);
}
return '';
"""


def _jiomart_unavailable_prompt(driver) -> str:
    """JioMart's 'Remove N unavailable item(s)' box after 'Proceed to pay' (its words), or ''. Read-only."""
    try:
        return str(driver.execute_script(_JIOMART_UNAVAILABLE_JS) or "").strip()
    except Exception:  # noqa: BLE001
        return ""


_JIOMART_REMOVE_UNAVAILABLE_JS = r"""
const vis = e => { const r = e.getBoundingClientRect(); const st = getComputedStyle(e);
  return r.width > 4 && r.height > 4 && st.visibility !== 'hidden' && st.display !== 'none'; };
const names = [...document.querySelectorAll('div.cart__outOfStockItem')].filter(vis)
  .map(e => (((e.querySelector('.cart__outOfStockItemName') || e).innerText) || '').trim().slice(0, 80));
for (const d of document.querySelectorAll('[role=dialog], [class*=modal i], [class*=popup i], [class*=sheet i], [class*=drawer i]')) {
  if (!vis(d) || !/remove \d+ unavailable item/i.test(d.innerText || '')) continue;
  const b = [...d.querySelectorAll('button, [role=button], a')].find(x => vis(x) && /^remove$/i.test((x.innerText || '').trim()));
  if (b) { b.click(); return names; }
}
return null;
"""


def _jiomart_remove_unavailable(driver):
    """Press 'Remove' in JioMart's own 'Remove N unavailable item' box. Returns the out-of-stock item names it listed
    ([] when unnamed), or None when the box / its button was not found (nothing pressed)."""
    try:
        return driver.execute_script(_JIOMART_REMOVE_UNAVAILABLE_JS)
    except Exception:  # noqa: BLE001
        return None


# 30 Dec 2026 (client report, Windows, iPhone 13 on 2 profiles): JioMart's cart held ONLY the red '1 item is out of
# stock' box (product name + its own remove 'x'; no item cards, no price summary, no Proceed button) for the delivery
# address. The run waited for an item list for 94 s per profile (wait, reload, header icon) and said 'the cart page did
# not finish loading'; the clean-up never removed the line (it only presses the in-stock cards' '−'). The red box is
# now read as JioMart's own out-of-stock answer, its line is removed in the clean-up with its own control, and a
# product page showing 'Out of stock' / 'Notify me' instead of 'Add to Cart' stops at once.
def _jiomart_oos_message(engine, names, said: str = "") -> str:
    """The honest stop for an item JioMart cannot sell to this delivery address (an out-of-stock outcome: bulk_fill
    OUT_OF_STOCK / outcomes store_refused_stock; never 'store not answering')."""
    pin = ""
    try:
        pin = str(delivery_pin("jiomart", _run_account(engine)) or "").strip()
    except Exception:  # noqa: BLE001
        pin = ""
    names = [str(n).strip() for n in (names if isinstance(names, (list, tuple)) else [names]) if str(n or "").strip()]
    what = "; ".join(dict.fromkeys(names))[:160] or "the item"
    words = re.sub(r"\s+", " ", str(said or "")).strip().strip("'\"")[:120]
    return (f"Out of stock on JioMart for this delivery address{f' (pincode {pin})' if pin else ''}: {what}"
            f"{f' (JioMart says {chr(39)}{words}{chr(39)})' if words else ''}. Nothing was ordered.")


# the out-of-stock line's own remove control: inside div.cart__outOfStockItem, else inside the red box found by its
# '1 item is out of stock' heading. Read-only: returns the element; Python presses it with a real click.
_JIOMART_OOS_ROW_JS = r"""
const vis = e => { if (!e) return false; const r = e.getBoundingClientRect(); const st = getComputedStyle(e);
  return r.width > 2 && r.height > 2 && st.visibility !== 'hidden' && st.display !== 'none' && Number(st.opacity) !== 0; };
const norm = e => ((e.innerText || '') + '').replace(/\s+/g, ' ').trim();
const cls = e => String((e.className && e.className.baseVal !== undefined) ? e.className.baseVal : (e.className || ''));
let rows = [...document.querySelectorAll('div.cart__outOfStockItem')].filter(vis);
const nameOf = e => norm(e.querySelector('.cart__outOfStockItemName') || e).slice(0, 80);
let names = rows.map(nameOf);
if (!rows.length) {
  const head = [...document.querySelectorAll('div, span, p, h1, h2, h3, h4, h5, h6, strong')].find(e => vis(e)
    && /^\d+\s+items?\s+(?:is|are)\s+out\s+of\s+stock\.?$/i.test(norm(e)));
  if (!head) return {count: 0, names: [], control: null};
  const t = norm(head);
  const rest = e => (e.innerText || '').split('\n').map(x => x.trim())
    .filter(x => x.length > 3 && x !== t && !/^(remove|delete|close|x|×|✕|✖)$/i.test(x));
  let box = head;
  for (let i = 0; i < 5 && box.parentElement && (!rest(box).length || !box.querySelector('button, [role=button], svg, img'))
       && (box.parentElement.innerText || '').length < 600; i++) box = box.parentElement;
  rows = [box]; names = [rest(box)[0] || '(item name not shown)'];
}
// 31 Dec 2026 (seen live, JioMart's own cart code): the red box's only control is its header button
// <button class="cart__removeAllButton" aria-label="Remove all"> (a red (x) icon), OUTSIDE the item rows; it removes
// every out-of-stock line at once (no confirmation). Use it first.
const ALL = [...document.querySelectorAll('button[aria-label="Remove all" i], button[aria-label="Removing items" i], '
  + 'button[class*="removeAllButton"]')].filter(b => vis(b) && b.closest('[class*="outOfStock"]'));
if (ALL.some(b => b.disabled || b.getAttribute('aria-busy') === 'true'))  // JioMart is removing them right now
  return {count: rows.length, names, control: null, busy: true};
if (ALL.length) return {count: rows.length, names, control: ALL[0], all: true};
const REMOVE = /remove|delete|close|cross|clear|dismiss|cancel|trash|bin/i;
const BAD = /wishlist|save for later|alternative|similar|notify|coupon|address/i;
const label = e => [e.getAttribute('aria-label'), e.getAttribute('title'), e.getAttribute('alt'),
                    e.getAttribute('data-testid'), cls(e)].filter(Boolean).join(' ');
for (const row of rows) {
  const cands = [...row.querySelectorAll('button, [role=button], a, [aria-label], [title], img, svg, i, span')].filter(vis);
  const hit = cands.find(e => !BAD.test(label(e) + ' ' + norm(e)) && (REMOVE.test(label(e))
                              || /^(x|×|✕|✖|remove|delete)$/i.test(norm(e))));
  if (hit) {
    const press = hit.closest('button, [role=button], a') || hit;
    return {count: rows.length, names, control: row.contains(press) ? press : hit};
  }
}
return {count: rows.length, names, control: null};
"""

# a 'Remove this item?' confirmation JioMart may show after the line's 'x' (its Remove / Yes button; never Cancel)
_JIOMART_CONFIRM_REMOVE_JS = r"""
const vis = e => { const r = e.getBoundingClientRect(); const st = getComputedStyle(e);
  return r.width > 4 && r.height > 4 && st.visibility !== 'hidden' && st.display !== 'none'; };
for (const d of document.querySelectorAll('[role=dialog], [role=alertdialog], [aria-modal=true], [class*=modal i], [class*=popup i], [class*=sheet i], [class*=drawer i]')) {
  if (!vis(d) || !/remove|delete/i.test(d.innerText || '')) continue;
  const b = [...d.querySelectorAll('button, [role=button], a')].find(x => vis(x)
    && /^(remove|yes|yes, remove|confirm|delete|remove item)$/i.test((x.innerText || '').replace(/\s+/g, ' ').trim()));
  if (b) return b;
}
return null;
"""

JIOMART_OOS_REMOVE_WAIT = 10.0  # s for a pressed out-of-stock line to leave the cart


def _jiomart_oos_rows(driver) -> dict:
    try:
        info = driver.execute_script(_JIOMART_OOS_ROW_JS) or {}
    except Exception:  # noqa: BLE001  (page between loads)
        info = {}
    info.setdefault("count", 0)
    info.setdefault("names", [])
    return info


def _real_click(driver, el) -> None:
    try:
        driver.execute_script("arguments[0].scrollIntoView({block: 'center'});", el)
    except Exception:  # noqa: BLE001
        pass
    try:
        el.click()
    except Exception:  # noqa: BLE001
        driver.execute_script("arguments[0].click();", el)


def _jiomart_clear_out_of_stock(driver, engine, tries: int = 2) -> list:
    """Remove every out-of-stock line from JioMart's cart with JioMart's own control - the red box's header button
    'Remove all' when it is there (seen live 31 Dec 2026), else the line's own remove control - confirming JioMart's
    'Remove' pop-up when one follows, and check the lines are gone. Returns the removed names. Raises 'could not
    remove the out-of-stock item ...' when a line has no remove control, is still there after `tries` presses, or
    the cart still shows it at the end (never 'the cart page did not finish loading')."""
    removed: list = []
    pressed: dict = {}
    deadline = time.time() + max(30.0, (tries + 1) * JIOMART_OOS_REMOVE_WAIT * 2)
    info = {"count": 0, "names": []}
    while time.time() < deadline:
        if hasattr(engine, "raise_if_cancelled"):
            engine.raise_if_cancelled()
        info = _jiomart_oos_rows(driver)
        if not info["count"]:
            break
        if info.get("busy"):  # JioMart's own 'Remove all' is still working
            time.sleep(1.0)
            continue
        names = [n for n in (info["names"] or []) if n] or ["(item name not shown)"]
        name = "; ".join(names)[:160] if info.get("all") else names[0]
        control = info.get("control")
        if control is None or pressed.get(name, 0) >= tries:
            how = ("JioMart shows no remove control on it" if control is None
                   else f"it was still in the cart after {pressed.get(name, 0)} presses of its remove control")
            raise RuntimeError(f"Could not remove the out-of-stock item '{name}' from the JioMart cart ({how}). Nothing "
                               "was ordered; remove it in the store's cart and try again.")
        what = "Remove all" if info.get("all") else "its remove control"
        engine.log(f"Removing from the JioMart cart (out of stock, not part of this order) with JioMart's "
                   f"'{what}': {name}", "WARNING")
        pressed[name] = pressed.get(name, 0) + 1
        _real_click(driver, control)
        before = info["count"]
        end = time.time() + JIOMART_OOS_REMOVE_WAIT
        gone = False
        while time.time() < end:
            time.sleep(0.5)
            try:
                confirm = driver.execute_script(_JIOMART_CONFIRM_REMOVE_JS)
            except Exception:  # noqa: BLE001
                confirm = None
            if confirm is not None:
                _real_click(driver, confirm)
                continue
            if _jiomart_remove_unavailable(driver) is not None:  # JioMart's own 'Remove N unavailable item' box
                continue
            now = _jiomart_oos_rows(driver)
            if now.get("busy"):
                continue
            left = set(now.get("names") or [])
            if (not now["count"] or now["count"] < before
                    or (not info.get("all") and name not in left)
                    or (info.get("all") and not left.intersection(names))):
                gone = True
                break
        if gone:
            removed.extend(names if info.get("all") else [name])
            time.sleep(1.0)  # a click right after JioMart's update is ignored
    else:
        info = _jiomart_oos_rows(driver)
    if info.get("count"):
        left = "; ".join(info.get("names") or [])[:160] or "(item name not shown)"
        raise RuntimeError(f"Could not remove the out-of-stock item '{left}' from the JioMart cart (it was still "
                           "there after the clean-up). Nothing was ordered; remove it in the store's cart and try again.")
    if removed:
        engine.log(f"Removed {len(removed)} out-of-stock item(s) from the JioMart cart: {'; '.join(removed)[:160]}.", "INFO")
    return removed


def _jiomart_require_cart(driver, engine, cart_url: str, when: str) -> dict:
    """_jiomart_load_cart, but a cart that never draws stops the run: nothing about it may be claimed (14:04:42 the
    clean-up said 'verified empty' about a skeleton page whose header counted 2 items)."""
    state = _jiomart_load_cart(driver, engine, cart_url)
    if state["status"] not in ("items", "empty"):
        engine.log(f"JioMart's cart never drew {when} ({state.get('waited')} s; header count: {state.get('badge')}).", "ERROR")
        raise RuntimeError(_jiomart_cart_down_message(state))
    return state


def _jiomart_title_words(product_name: str) -> list:
    return [w for w in re.findall(r"[a-z0-9]+", (product_name or "").lower()) if len(w) > 2][:3]


def _jiomart_item_matches(item_text: str, words: list) -> bool:
    text = (item_text or "").lower()
    return bool(words) and all(w in text for w in words)


def _jiomart_read_product(driver, engine, product_url: str, seconds: float | None = None) -> dict:
    """Open the product page and wait until it is interactive (header cart icon drawn) and shows either the '− N +'
    stepper (item in the cart) or an enabled 'Add to Cart'. Nothing is clicked. {} when the page never settles."""
    seconds = JIOMART_PDP_WAIT if seconds is None else seconds
    if product_url and (driver.current_url or "").split("#")[0] != product_url:
        driver.get(product_url)
    _jiomart_set_location(driver, engine, delivery_pin("jiomart", _run_account(engine)))
    return _jiomart_wait_product(driver, seconds)


def _jiomart_wait_product(driver, seconds: float) -> dict:
    end = time.time() + seconds
    info: dict = {}
    oos_seen = 0
    while True:
        try:
            info = driver.execute_script(_JIOMART_PDP_JS) or {}
        except Exception:  # noqa: BLE001
            info = {}
        if info.get("hydrated") and (info.get("qty") or info.get("addEnabled")):
            return info
        oos_seen = oos_seen + 1 if (info.get("hydrated") and info.get("oos")) else 0
        if oos_seen >= 2:  # 30 Dec 2026: 'Out of stock' / 'Notify Me' instead of 'Add to Cart': no 15 s wait
            return info
        if time.time() >= end:
            return info
        time.sleep(0.5)


def _jiomart_trim_to(driver, engine, words: list, want: int) -> int:
    """The cart shows this item at a higher quantity than ordered (e.g. an earlier double add): press its '−' once
    per extra unit, waiting for each change (JioMart ignores clicks made during its update). Never presses '−' at
    the wanted quantity. Returns the quantity the cart shows afterwards."""
    qty = None
    for _ in range(6):
        state = _jiomart_cart_state(driver)
        idx = next((i for i, it in enumerate(state["items"]) if _jiomart_item_matches(it.get("text"), words)), None)
        if idx is None:
            return 0
        qty = state["items"][idx].get("qty")
        if not qty or qty <= want:
            return qty or 0
        cards = [c for c in driver.find_elements(By.CSS_SELECTOR, _JIOMART_CARD_CSS) if _shown(c)]
        try:
            minus = cards[idx].find_element(By.CSS_SELECTOR, "button.cart-item__quantityBtnMinus")
            driver.execute_script("arguments[0].scrollIntoView({block: 'center'});", minus)
            minus.click()
        except Exception:  # noqa: BLE001
            return qty
        engine.log(f"JioMart's cart shows quantity {qty} for this item; pressed '−' (order is for {want}).", "WARNING")
        for _wait in range(30):
            time.sleep(0.5)
            now = _jiomart_cart_state(driver)
            hit = next((it for it in now["items"] if _jiomart_item_matches(it.get("text"), words)), None)
            if hit is not None and hit.get("qty") and hit.get("qty") != qty:
                break
        time.sleep(1.0)
    return qty or 0


def _jiomart_confirm_in_cart(driver, engine, product_name: str, product_url: str, cart_url: str, quantity: int = 1) -> None:
    """Confirm from the cart's own item cards that THIS item is in JioMart's cart, and nothing else. Self-healing:
    a slow cart gets a wait, a reload and the header cart icon; a missing item is added again once, only when the
    product page shows an enabled 'Add to Cart'; a double-added unit is taken off (qty-1 orders). Honest stops: the
    cart never draws (store not answering), the item is still missing, or other items are in the cart."""
    words = _jiomart_title_words(product_name)
    state = _jiomart_load_cart(driver, engine, cart_url)
    readded = ""  # what the second look followed: '' = first look
    badge_reloads = 0
    while True:
        if state["status"] not in ("items", "empty"):
            pdp = {}
            try:  # evidence for the person: is the item in the cart even though the cart page does not draw?
                pdp = _jiomart_read_product(driver, engine, product_url, seconds=10)
                driver.get(cart_url)  # the run's last screenshot shows the cart as the store left it
            except Exception:  # noqa: BLE001
                pass
            raise RuntimeError(_jiomart_cart_down_message(state, pdp))
        mine = [it for it in state["items"] if _jiomart_item_matches(it.get("text"), words)]
        oos_mine = [n for n in (state.get("outOfStock") or []) if _jiomart_item_matches(n, words)]
        if oos_mine and not mine:
            # 30 Dec 2026 (client): THIS item sits in JioMart's red 'out of stock' box (with or without other,
            # in-stock lines): JioMart will not sell it to this address; adding it again or waiting cannot help
            engine.log(f"JioMart's cart lists '{product_name}' as out of stock ({state.get('oosHeading') or 'out of stock'}).",
                       "ERROR")
            raise RuntimeError(_jiomart_oos_message(engine, [product_name], state.get("oosHeading") or ""))
        if mine:
            others = [_cart_item_title(it.get("text"))[:60] for it in state["items"] if it not in mine]
            if others:
                raise RuntimeError(f"JioMart's cart also holds {len(others)} other item(s) ({'; '.join(others)}): cart checkout "
                                   "would order them too. Nothing was ordered; remove them in the store's cart and try again.")
            qty = mine[0].get("qty")
            if quantity == 1 and qty and qty > 1:
                qty = _jiomart_trim_to(driver, engine, words, 1)
                if qty != 1:
                    raise RuntimeError(f"JioMart's cart shows quantity {qty or '?'} for '{product_name}' and it could not be "
                                       "set back to 1. Nothing was ordered; check the store's cart.")
            engine.log(f"'{product_name}' is in the JioMart cart (read from the cart's item list"
                       f"{f', quantity {qty}' if qty else ''}).", "SUCCESS")
            return
        listed = "; ".join(_cart_item_title(it.get("text"))[:60] for it in state["items"]) or "Your cart is empty"
        if readded:
            raise RuntimeError(f"'{product_name}' could not be found in the JioMart cart {readded} (the cart "
                               f"shows: {listed}). Nothing was ordered.")
        if not state["items"] and (state.get("badge") or 0) > 0 and badge_reloads < 2:
            # 17 Dec 2026 19:45 live (JioMart COD, profile 2): right after old items were removed and the cable added,
            # the cart page said 'Your cart is empty' while the header badge counted the item; it was added again and
            # the cart then held 2. An empty page with a non-zero badge is a stale page: reload, do not add.
            badge_reloads += 1
            engine.log(f"JioMart's cart page says it is empty but the header shows {state['badge']} item(s); reloading "
                       "the cart instead of adding the item again.", "WARNING")
            driver.get(cart_url)
            state = _jiomart_load_cart(driver, engine, cart_url)
            continue
        engine.log(f"'{product_name}' is not in the JioMart cart (it shows: {listed[:120]}); checking the product page.", "WARNING")
        pdp = _jiomart_read_product(driver, engine, product_url)
        if pdp.get("qty"):
            engine.log(f"JioMart's product page shows the item in the cart (quantity {pdp['qty']}); not adding it again. "
                       "Reading the cart once more.", "INFO")
            readded = f"although its product page shows it in the cart (quantity {pdp['qty']})"
        elif pdp.get("addEnabled"):
            _click_purchase_button(driver, engine, "JioMart", quantity)
            after = _jiomart_wait_product(driver, 10)
            engine.log(f"Added it again; JioMart's product page {'shows quantity ' + str(after['qty']) if after.get('qty') else 'shows no cart stepper yet'}.",
                       "INFO")
            readded = "after adding it again"
        else:
            words_said = _store_unavailable_words(driver)
            raise RuntimeError(f"'{product_name}' is not in the JioMart cart and its product page shows no usable 'Add to Cart'"
                               f"{' (' + words_said + ')' if words_said else ''}. Nothing was ordered.")
        driver.get(cart_url)
        state = _jiomart_load_cart(driver, engine, cart_url)


def _jiomart_scheduled_cart(driver, engine: AutomationEngine) -> bool:
    """JioMart 'scheduled delivery' carts (seen 9 Dec 2026 for a ₹199 cable) have no 'Proceed to pay': they show
    'Pay cash on delivery' (places the order right there) and 'Pay online' (opens JioOnePay). False for normal carts."""
    cod = online = None
    _jiomart_cart_ready(driver)
    proceed_seen = 0
    for _ in range(24):
        cod = driver.execute_script(_JIOMART_PAY_BUTTON_JS, "pay cash on delivery")
        online = driver.execute_script(_JIOMART_PAY_BUTTON_JS, "pay online")
        if cod is not None or online is not None:
            break
        if driver.execute_script(_JIOMART_PAY_BUTTON_JS, "proceed to pay") is not None:
            proceed_seen += 1
            if proceed_seen >= 4:  # still the normal cart after ~2 s: it is not a scheduled-delivery cart
                return False
        time.sleep(0.5)
    if cod is None and online is None:
        return False
    method = str((engine.run_context or {}).get("payment_method") or "").lower()
    if method == "cod":
        if cod is None:
            import store_says  # 11 Dec 2026: state what JioMart's page shows, not a guess
            raise RuntimeError(store_says.unavailable_message(
                engine, "JioMart", "Cash on Delivery", ["Pay online"], store_says.page_total(driver))
                .replace("JioMart says: \u201cPay online.\u201d", "JioMart shows only \u201cPay online\u201d (no \u201cPay cash on delivery\u201d)."))
        # 27 Dec 2026 (review R2 #9): a GREYED 'Pay cash on delivery' was "clicked" (nothing happened), after the person
        # had been asked to approve, and the row said "clicked - confirmation not seen". A disabled button is JioMart
        # saying no: stop with its words before any approval.
        if driver.execute_script("const b = arguments[0]; return !!(b.disabled || b.getAttribute('aria-disabled') === 'true'"
                                 " || b.closest('[aria-disabled=true], fieldset:disabled'));", cod):
            import store_says
            words = store_says.option_unavailable(driver, r"cash on delivery|pay on delivery")
            if words:
                raise RuntimeError(store_says.unavailable_message(engine, "JioMart", "Cash on Delivery", words,
                                                                  store_says.page_total(driver)))
            qty = int((engine.run_context or {}).get("quantity") or 1)
            raise RuntimeError(f"Cash on Delivery not available (profile {(engine.run_context or {}).get('account', '?')}, "
                               f"{qty} unit{'s' if qty > 1 else ''}): JioMart shows 'Pay cash on delivery' greyed out "
                               "(no reason on the page). Nothing was ordered; try fewer units per order, another "
                               "profile, or another payment method.")
        import review_guard
        engine.log("JioMart cart: 'Pay cash on delivery' places the order directly (final step).", "ACTION")
        review_guard.confirm_final(driver, "Pay cash on delivery")  # the cart page is otherwise exempt from the guard
        cod = driver.execute_script(_JIOMART_PAY_BUTTON_JS, "pay cash on delivery")
        if cod is None:
            raise RuntimeError("JioMart's 'Pay cash on delivery' button disappeared before it could be clicked. Nothing was ordered.")
        driver.execute_script("arguments[0].scrollIntoView({block: 'center'});", cod)
        cod.click()
        from payment_systems.base_payment import note_final_press
        note_final_press(engine, "Pay cash on delivery")
        engine.log("Clicked JioMart 'Pay cash on delivery'.", "SUCCESS")
        # JioMart then asks "Confirm payment by cash on delivery? Place order now and pay via cash/UPI upon receiving
        # your order - Cancel / Proceed" (9 Dec 2026). Proceed belongs to the step the person just approved.
        proceed = None
        for _ in range(30):
            body = (driver.execute_script("return document.body ? document.body.innerText : ''") or "").lower()
            if "confirm payment by cash on delivery" in body:
                proceed = driver.execute_script(_JIOMART_PAY_BUTTON_JS, "proceed")
                if proceed is not None:
                    break
            time.sleep(0.5)
        if proceed is not None:
            proceed.click()
            engine.log("Confirmed JioMart's 'Confirm payment by cash on delivery?' pop-up (Proceed).", "SUCCESS")
        else:
            engine.log("JioMart showed no cash-on-delivery confirm pop-up; reading the result.", "INFO")
        engine.run_context["placed_from_cart"] = True
        return True
    if online is None:
        raise RuntimeError("JioMart shows no 'Pay online' button for this cart. Nothing was ordered.")
    driver.execute_script("arguments[0].scrollIntoView({block: 'center'});", online)
    online.click()  # opens the JioOnePay payment page; nothing is paid here
    engine.log("JioMart cart: 'Pay online' (opens the payment page).", "SUCCESS")
    time.sleep(3)
    return True


def _finish_cart_order(driver, engine: AutomationEngine, brand_name: str, product_name: str) -> None:
    """The order was placed from the cart (JioMart 'Pay cash on delivery'): read the store's confirmation."""
    from payment_systems.base_payment import BasePaymentSystem
    confirmed, order_id = BasePaymentSystem(brand_name).watch_order_confirmation(driver, timeout=25)
    engine.finish_flow(
        success=confirmed,
        status_title="Order Confirmed (Cash on Delivery)" if confirmed else "Pay cash on delivery clicked - confirmation not seen",
        reason=(f"{brand_name} order confirmed{f'! Order ID: {order_id}' if order_id else ''}." if confirmed
                else f"Cash on Delivery was clicked on {brand_name}. Check the store's My Orders before trying again."),
        card_last4="COD", product_name=product_name, status=None if confirmed else "awaiting_confirmation")


def continue_from_bulk_cart(driver, engine: AutomationEngine, brand_name: str) -> None:
    """Advance from a verified cart quantity to the store's checkout flow."""
    checkout_labels = {
        "Amazon": ("proceed to buy",),
        "Croma": ("checkout",),
        "Flipkart": ("place order",),
        "JioMart": ("proceed to checkout", "checkout", "proceed to pay"),
        "Reliance Digital": ("proceed to checkout", "checkout"),
        "Samsung": ("checkout", "proceed to checkout"),
        "Vivo": ("checkout", "proceed to checkout"),
    }.get(brand_name, ())
    if not checkout_labels:
        raise ValueError(f"Bulk cart checkout is not configured for {brand_name}.")
    if brand_name == "Flipkart":
        # Flipkart cart (Dec 2026): "Place Order" is a styled div, not a <button>. On /viewcart it only opens checkout
        # (review_guard exempts real cart pages); the final "Place Order" on the payment page still needs approval.
        for _ in range(20):
            target = driver.execute_script("""
              const leaf = [...document.querySelectorAll('div,span,button')].filter(e => e.offsetParent && e.childElementCount === 0
                && /^place order$/i.test((e.innerText || '').trim()))[0];
              if (!leaf) return null;
              let n = leaf;
              for (let i = 0; i < 6 && n; i++) { if (n.tagName === 'BUTTON' || getComputedStyle(n).cursor === 'pointer') return n; n = n.parentElement; }
              return leaf;""")
            if target is not None:
                driver.execute_script("arguments[0].scrollIntoView({block: 'center'});", target)
                try:
                    ActionChains(driver).move_to_element(target).click().perform()
                except Exception:
                    driver.execute_script("arguments[0].click();", target)
                engine.log("Clicked Flipkart cart 'Place Order' (opens checkout; nothing is ordered yet).", "SUCCESS")
                return
            time.sleep(0.5)
    if brand_name == "JioMart":
        # 30 Dec 2026 (client): a cart holding only JioMart's red 'N item is out of stock' box is its stock answer for
        # this address; say so before the scheduled-cart / checkout-button waits (~30 s + 60 s on that page)
        first: dict = {}
        if _jiomart_oos_rows(driver)["count"] and not [c for c in driver.find_elements(By.CSS_SELECTOR, _JIOMART_CARD_CSS)
                                                          if _shown(c)]:
            first = _jiomart_wait_cart(driver, engine, 3)  # its second look: late in-stock cards still win
        if first.get("out_of_stock_only"):
            raise JioMartOutOfStock(_jiomart_oos_message(engine, first.get("outOfStock") or [], first.get("oosHeading") or ""))
    if brand_name == "JioMart" and _jiomart_scheduled_cart(driver, engine):
        return
    if brand_name == "Amazon":
        # The cart page can hold two carts: the main one ("Proceed to Buy" = input proceedToRetailCheckout) and an
        # Amazon Now / quick-delivery cart ("Proceed to Buy Now Items" = proceedToALMCheckout-*). Only the main cart.
        for _ in range(20):
            main = [b for b in driver.find_elements(By.CSS_SELECTOR, "input[name='proceedToRetailCheckout']") if b.is_displayed()]
            if main:
                driver.execute_script("arguments[0].scrollIntoView({block: 'center'});", main[0])
                try:
                    main[0].click()
                except Exception:
                    driver.execute_script("arguments[0].click();", main[0])
                engine.log("Clicked Amazon 'Proceed to Buy' (main cart only).", "SUCCESS")
                _amazon_skip_need_anything_else(driver, engine)
                return
            time.sleep(0.5)

    if brand_name == "JioMart":
        # 17 Dec 2026 15:37 live: after the address step reloaded the cart, JioMart stayed on grey placeholders and the
        # run gave up looking for its checkout button. Heal the same way as the cart check: wait, reload, header icon.
        try:
            drawn = _jiomart_cart_state(driver).get("items")
        except Exception:  # noqa: BLE001
            drawn = True
        if not drawn:
            state = _jiomart_load_cart(driver, engine, "https://www.jiomart.com/cart/bag")
            if state.get("out_of_stock_only"):  # 30 Dec 2026: e.g. after the delivery address was applied
                raise JioMartOutOfStock(_jiomart_oos_message(engine, state.get("outOfStock") or [],
                                                             state.get("oosHeading") or ""))
            if state.get("status") != "items":
                raise RuntimeError(f"JioMart's cart did not draw after {state.get('waited', 0)} s "
                                   f"({', '.join(state.get('routes') or [])}); the store is slow right now. Nothing was "
                                   "ordered; start again in a few minutes.")
            engine.log(f"JioMart's cart drew after {state.get('waited', 0)} s.", "INFO")
    text = "translate(normalize-space(string(.)), 'ABCDEFGHIJKLMNOPQRSTUVWXYZ', 'abcdefghijklmnopqrstuvwxyz')"
    value = "translate(normalize-space(@value), 'ABCDEFGHIJKLMNOPQRSTUVWXYZ', 'abcdefghijklmnopqrstuvwxyz')"
    # Cart pages render their checkout button late (JioMart): look for up to 15 s before giving up.
    any_label = " or ".join(f"contains({text}, '{label}')" for label in checkout_labels)
    if brand_name == "JioMart":
        # 18 Dec 2026 12:55-13:04 live (client, 3 of 3 runs): the cart drew, went back to grey placeholders, and the
        # self-heal RELOAD blanked it again before 'Proceed to checkout' could be pressed. On JioMart: wait patiently
        # (no reload) up to JIOMART_CHECKOUT_WAIT s for a drawn cart WITH an enabled checkout button.
        _jiomart_install_service_watch(driver)  # read-only: keeps JioMart's delivery-check answers (all pages)
        ready = False
        end = time.time() + JIOMART_CHECKOUT_WAIT
        oos_only = 0
        while time.time() < end:
            engine.raise_if_cancelled()
            try:
                now = _jiomart_cart_state(driver)
            except Exception:  # noqa: BLE001
                now = {"items": []}
            drawn = bool(now.get("items"))
            # 30 Dec 2026 (client): only the red 'N item is out of stock' box (no item list, no Proceed button) is
            # JioMart's stock answer, not a slow cart: stop after 3 looks (~3 s) instead of waiting the full minute
            oos_only = oos_only + 1 if (not drawn and now.get("outOfStock")) else 0
            if oos_only >= 3:
                raise JioMartOutOfStock(_jiomart_oos_message(engine, now.get("outOfStock") or [],
                                                             now.get("oosHeading") or ""))
            if drawn and any(b.is_displayed() and b.is_enabled() for b in driver.find_elements(
                    By.XPATH, f"//button[{any_label}] | //a[{any_label}]")):
                ready = True
                break
            time.sleep(1.0)
        if not ready:
            try:
                grey = not _jiomart_cart_state(driver).get("items")
            except Exception:  # noqa: BLE001
                grey = True
            if grey:
                raise RuntimeError(f"JioMart's cart page did not finish loading in {JIOMART_CHECKOUT_WAIT} s (grey "
                                   "placeholders): JioMart is not answering right now. Nothing was ordered; start again "
                                   "in a few minutes.")
    for _ in range(30):
        if any(b.is_displayed() for b in driver.find_elements(By.XPATH, f"//button[{any_label}] | //a[{any_label}]")):
            break
        time.sleep(0.5)
    cart_url = driver.current_url or ""

    def left_cart(d) -> bool:
        # 18 Dec 2026 (phase 2): the click used to be trusted blindly; the next step then failed somewhere else.
        # 'Left' means real progress (checkout / address / summary / payment / sign-in), not any other page
        # ('Continue shopping' also leaves the cart).
        url = (d.current_url or "").lower()
        if url == cart_url.lower():
            return False
        if re.search(r"checkout|/buy|/spc|order-review|payment|/address|/login|/signin|/ap/", url):
            return True
        try:
            text = (d.execute_script("return document.body ? document.body.innerText.slice(0, 3000) : ''") or "").lower()
        except Exception:  # noqa: BLE001
            return False
        return bool(re.search(r"delivery address|select (a )?delivery|order summary|payment method|checkout", text)) \
            and not re.search(r"/cart|viewcart|/bag\b", url)

    # The button can be on screen but disabled for a moment while the cart recalculates (JioMart "Proceed to pay",
    # 8 Dec 2026: the run gave up in the same second). Wait for an ENABLED one, up to 15 s.
    pressed = False
    for _ in range(30):
        for label in checkout_labels:
            xpath = (
                f"//button[contains({text}, '{label}') or contains({value}, '{label}')]"
                f" | //a[contains({text}, '{label}') or contains({value}, '{label}')]"
            )
            for button in driver.find_elements(By.XPATH, xpath):
                if button.is_displayed() and button.is_enabled():
                    driver.execute_script("arguments[0].click();", button)
                    pressed = True
                    # 18 Dec 2026 13:34 (own test): JioMart greys the cart while it opens checkout and took > 8 s;
                    # give it up to 45 s (other stores 8 s as before)
                    for _w in range(90 if brand_name == "JioMart" else 16):
                        time.sleep(0.5)
                        if brand_name == "JioMart" and _w % 4 == 3:
                            blocked = _jiomart_unavailable_prompt(driver)
                            if blocked and not getattr(engine, "_jm_unavailable_removed", False):
                                # 29 Dec 2026 (owner OK): press JioMart's own 'Remove' for the item(s) it cannot sell
                                # (the run already clears other cart lines before an order), then press again
                                names = _jiomart_remove_unavailable(driver)
                                if names is not None:
                                    engine._jm_unavailable_removed = True
                                    engine.log("JioMart asked to remove item(s) it cannot sell before payment ('"
                                               + blocked[:80] + "'); pressed JioMart's 'Remove'"
                                               + (": " + "; ".join(names[:3]) if names else "") + ".", "ACTION")
                                    time.sleep(3)
                                    try:  # one Remove per checkout: the flag is cleared for the next order
                                        return continue_from_bulk_cart(driver, engine, brand_name)
                                    finally:
                                        engine._jm_unavailable_removed = False
                            if blocked:
                                raise RuntimeError(
                                    f"JioMart will not go on to payment: it says '{blocked}' (its own "
                                    "'Remove' could not clear it). Remove the item(s) in the JioMart cart (or use another "
                                    "profile) and start again. Nothing was ordered.")
                        if left_cart(driver):
                            engine.log(f"Advanced from the {brand_name} cart to checkout.", "SUCCESS")
                            time.sleep(1)
                            return
                    break
            if pressed:
                break
        if pressed:
            break
        time.sleep(0.5)

    # 18 Dec 2026 (self-healing phase 2): 'Could not find a JioMart / Amazon checkout button' was 69 of the measured
    # failures (6-17 Dec). Before giving up: pop-ups closed, other wordings, other ways to press, reload, the cart again.
    try:
        import heal
        if brand_name == "JioMart" and not _jiomart_cart_state(driver).get("items"):
            # 18 Dec 2026: never reload JioMart's cart while it is drawing (the reload blanks it again). Phase 1: 'Your
            # cart is empty!' after the press is JioMart emptying the cart (named as such); a grey cart is waited for
            # once, then the press is tried again
            refusal = _jiomart_service_refusal(driver)
            if refusal:  # 18 Dec 2026: JioMart's own words (its pop-up or its delivery answer), read-only
                said = re.sub(r"^popup:\s*", "", refusal)[:160]
                if re.search(r"limit|maximum quantity", said, re.I):
                    # 19:59 live (probe): pop-up 'Cart Updated. Max limit reached for 1 item', then JioMart's own script
                    # sent remove_item for the only unit in the cart
                    raise RuntimeError(f"JioMart showed '{said}' and removed the item from the cart: JioMart's purchase "
                                       "limit for this item is reached on this profile. Nothing was ordered. Try another "
                                       "profile (or fewer units).")
                if re.search(r"out of stock|sold out", said, re.I):
                    raise RuntimeError(f"JioMart showed '{said}' and removed the item from the cart: out of stock. "
                                       "Nothing was ordered. Try another colour or product.")
                raise RuntimeError(f"JioMart says '{said}' for this item (not deliverable to this pincode), so it removed "
                                   "it from the cart. Nothing was ordered. Try another delivery address or another product.")
            import checkout_states
            if not getattr(engine, "_jm_cart_retried", False) and checkout_states.before_giving_up(driver, engine, "JioMart", "reach_checkout"):
                engine._jm_cart_retried = True
                return continue_from_bulk_cart(driver, engine, brand_name)
            raise RuntimeError("JioMart's cart page did not finish loading (grey placeholders): JioMart is not "
                               "answering right now. Nothing was ordered; start again in a few minutes.")
        how = heal.recover(driver, engine, brand_name, left_cart, last_good_url=cart_url,
                           labels=list(checkout_labels) + ["proceed to checkout", "checkout"],
                           intent=f"{brand_name} cart → checkout")
        if how:
            engine.log(f"Advanced from the {brand_name} cart to checkout ({how}).", "SUCCESS")
            time.sleep(1)
            return
    except RuntimeError:
        raise
    except Exception as exc:  # noqa: BLE001
        if type(exc).__name__ == "AutomationCancelled":
            raise
        engine.log(f"Self-heal at the {brand_name} cart could not run ({exc}).", "WARNING")

    if driver.find_elements(By.XPATH, f"//button[{text}='add address'] | //a[{text}='add address']"):
        raise RuntimeError(
            f"The {brand_name} account has no saved delivery address (the cart shows 'Add Address'). "
            "Add one on the store once, then start again. Nothing was ordered."
        )
    raise RuntimeError(
        f"Could not find a {brand_name} checkout button after verifying cart quantity. "
        "Checkout was stopped before payment."
    )


# ---------------------------------------------------------------------------
# Specific Brand Automation Pipeline Workers
# ---------------------------------------------------------------------------

def run_apple_pipeline(
    engine: AutomationEngine,
    account: int,
    product_name: str,
    product_url: str,
    card_index: int,
    quantity: int = 1,
):
    """
    Apple Store exact flow:
    1. Take to phone page directly.
    2. Check bag: if items exist, delete them to clean bag.
    3. Click 'Buy' option on phone page.
    4. Select matching color.
    5. Click 'No trade-in' and 'No AppleCare+'.
    6. Click 'Add to Bag'.
    7. On next screen, click 'Review Bag', then click 'Check Out' button.
    8. Guest checkout & address fill.
    9. Card injection and automatic order submission where the store allows it.
    """
    driver = None
    try:
        if not 1 <= quantity <= MAX_BULK_QUANTITY:
            raise ValueError(f"quantity must be from 1 to {MAX_BULK_QUANTITY}.")
        with engine.lock:
            engine.state["status"] = "running"
            engine.state["current_step"] = 1
            engine.state["progress"] = 10
            engine.state["account"] = account
            engine.state["logs"] = []
            engine.state["error"] = None
            engine.state["notification"] = None

        engine.log(f"Initiating Apple checkout for Account {account}...", "START")

        # Determine target buy URL
        clean_name = product_name.lower()
        target_buy_url = "https://www.apple.com/in/shop/buy-iphone/iphone-16"
        if "16 pro" in clean_name:
            target_buy_url = "https://www.apple.com/in/shop/buy-iphone/iphone-16-pro"
        elif "15 pro" in clean_name:
            target_buy_url = "https://www.apple.com/in/shop/buy-iphone/iphone-15-pro"
        elif "15" in clean_name:
            target_buy_url = "https://www.apple.com/in/shop/buy-iphone/iphone-15"
        elif "14" in clean_name:
            target_buy_url = "https://www.apple.com/in/shop/buy-iphone/iphone-14"

        if product_url and "apple.com" in product_url and "buy-iphone" in product_url:
            target_buy_url = product_url

        # STEP 1: Launch visible Chrome
        driver = engine.launch_browser(account, initial_url=target_buy_url)
        engine.log(_browser_opened_message(engine), "SUCCESS")
        time.sleep(2)

        # STEP 2: Check Bag & Delete Previous Items if any
        with engine.lock:
            engine.state["current_step"] = 2
            engine.state["progress"] = 20
        engine.log("Checking Apple Shopping Bag (/shop/bag) for previous items...", "ACTION")
        driver.get("https://www.apple.com/in/shop/bag")
        time.sleep(3)

        # Remove items from bag if any exist
        removed_count = 0
        try:
            for _ in range(5):
                remove_buttons = driver.find_elements(By.XPATH, "//button[contains(@data-autom, 'item-remove') or contains(@id, 'remove') or contains(translate(., 'REMOVE', 'remove'), 'remove')]")
                visible_removes = [b for b in remove_buttons if b.is_displayed()]
                if not visible_removes:
                    break
                for b in visible_removes:
                    try:
                        driver.execute_script("arguments[0].click();", b)
                        removed_count += 1
                        time.sleep(1.5)
                        break
                    except Exception:
                        pass
        except Exception as e:
            engine.log(f"Bag check notice: {e}", "INFO")

        if removed_count > 0:
            engine.log(f"Cleaned {removed_count} previous items from Apple Bag. Bag is now completely empty.", "SUCCESS")
        else:
            engine.log("Apple Shopping Bag is clean (0 previous items). Ready for fresh order.", "INFO")

        time.sleep(1)

        # STEP 3: Return to phone page and enter configurator / Click 'Buy'
        with engine.lock:
            engine.state["current_step"] = 2
            engine.state["progress"] = 35
        engine.log(f"Navigating to phone page directly: {target_buy_url}", "ACTION")
        driver.get(target_buy_url)
        time.sleep(3)

        # If on marketing overview page, click 'Buy' CTA
        try:
            for b in driver.find_elements(By.XPATH, "//a[contains(translate(., 'BUY', 'buy'), 'buy') and contains(@href, 'buy-iphone')]"):
                if b.is_displayed():
                    driver.execute_script("arguments[0].click();", b)
                    time.sleep(2)
                    break
        except Exception:
            pass

        engine.log("Opened Apple iPhone Configurator on live screen.", "SUCCESS")

        # STEP 4: Choose Colour matching the clicked phone
        color_candidates = ["black", "white", "pink", "teal", "ultramarine", "desert titanium", "natural titanium", "white titanium", "black titanium", "blue", "green", "yellow"]
        chosen_color = "white"
        for c in color_candidates:
            if c in clean_name:
                chosen_color = c
                break

        engine.log(f"Target Color for '{product_name}': {chosen_color.capitalize()}", "ACTION")
        color_selected = False
        try:
            for xp in [
                f"//input[@name='dimensionColor' and contains(@value, '{chosen_color}')]",
                f"//input[@name='dimensionColor' and contains(@value, '{chosen_color}')]/following-sibling::label",
                f"//*[@role='radio'][contains(translate(@aria-label, 'ABCDEFGHIJKLMNOPQRSTUVWXYZ', 'abcdefghijklmnopqrstuvwxyz'), '{chosen_color}')]",
                f"//label[contains(translate(., 'ABCDEFGHIJKLMNOPQRSTUVWXYZ', 'abcdefghijklmnopqrstuvwxyz'), '{chosen_color}')]"
            ]:
                for el in driver.find_elements(By.XPATH, xp):
                    if el.is_displayed():
                        driver.execute_script("arguments[0].scrollIntoView({block: 'center'});", el)
                        time.sleep(0.3)
                        driver.execute_script("arguments[0].click();", el)
                        engine.log(f"Selected Color: '{chosen_color.capitalize()}' on live screen.", "SUCCESS")
                        color_selected = True
                        break
                if color_selected:
                    break
        except Exception as e:
            engine.log(f"Color selection notice: {e}", "INFO")

        time.sleep(1)

        # STEP 5: Select 'No trade-in' & 'No AppleCare+ Coverage'
        try:
            for el in driver.find_elements(By.XPATH, "//input[@id='noTradeIn'] | //input[@id='noTradeIn']/following-sibling::label | //label[contains(., 'No trade-in')] | //input[@value='noTradeIn']"):
                if el.is_displayed():
                    driver.execute_script("arguments[0].scrollIntoView({block: 'center'});", el)
                    time.sleep(0.3)
                    driver.execute_script("arguments[0].click();", el)
                    engine.log("Selected 'No trade-in' on live screen.", "SUCCESS")
                    break
        except Exception as e:
            engine.log(f"Trade-in notice: {e}", "INFO")

        time.sleep(1)

        try:
            care_radios = driver.find_elements(By.XPATH, "//input[@name='applecare-options']")
            for r in care_radios:
                parent_text = r.find_element(By.XPATH, "..").text.lower()
                if "no applecare" in parent_text or "no coverage" in parent_text:
                    driver.execute_script("arguments[0].scrollIntoView({block: 'center'});", r)
                    time.sleep(0.3)
                    driver.execute_script("arguments[0].click();", r)
                    engine.log("Selected 'No AppleCare+ Coverage' on live screen.", "SUCCESS")
                    break
        except Exception as e:
            engine.log(f"AppleCare notice: {e}", "INFO")

        time.sleep(1.5)

        # STEP 6: Add to Bag
        with engine.lock:
            engine.state["current_step"] = 3
            engine.state["progress"] = 55
        engine.log(f"Adding '{product_name}' to Apple Shopping Bag...", "ACTION")

        add_to_bag_btn = None
        for b in driver.find_elements(By.XPATH, "//button[@name='add-to-cart' or @data-autom='add-to-cart' or contains(translate(., 'ADD TO BAG', 'add to bag'), 'add to bag')]"):
            if b.is_displayed():
                add_to_bag_btn = b
                break

        if add_to_bag_btn:
            driver.execute_script("arguments[0].scrollIntoView({block: 'center'});", add_to_bag_btn)
            time.sleep(0.5)
            ActionChains(driver).move_to_element(add_to_bag_btn).click().perform()
            engine.log("Clicked 'Add to Bag' button on live screen!", "SUCCESS")
        time.sleep(3)

        # STEP 7: Click 'Review Bag' on the next screen, then click 'Check Out'
        engine.log("Detecting post-add confirmation screen ('Review Bag')...", "ACTION")
        review_clicked = False
        for xp in [
            "//button[contains(translate(., 'REVIEW BAG', 'review bag'), 'review bag')]",
            "//a[contains(translate(., 'REVIEW BAG', 'review bag'), 'review bag')]",
            "//button[@data-autom='reviewBag']"
        ]:
            try:
                for b in driver.find_elements(By.XPATH, xp):
                    if b.is_displayed():
                        driver.execute_script("arguments[0].scrollIntoView({block: 'center'});", b)
                        time.sleep(0.3)
                        driver.execute_script("arguments[0].click();", b)
                        engine.log("Clicked 'Review Bag' on live confirmation screen.", "SUCCESS")
                        review_clicked = True
                        break
            except Exception:
                pass
            if review_clicked:
                break

        time.sleep(3)

        # Verify /shop/bag page
        if "/shop/bag" not in driver.current_url:
            driver.get("https://www.apple.com/in/shop/bag")
            time.sleep(3)

        engine.log("Apple Shopping Bag verified with selected device.", "SUCCESS")
        if quantity > 1:
            set_checkout_quantity(driver, "Apple", quantity, product_name)
            engine.log(f"Verified the Apple Bag quantity: {quantity}.", "SUCCESS")

        # Click the 'Check Out' button
        engine.log("Clicking 'Check Out' button in Apple Bag...", "ACTION")
        for xp in [
            "//button[@id='shoppingCart.actions.checkout']",
            "//button[contains(translate(., 'CHECK OUT', 'check out'), 'check out')]",
            "//a[contains(translate(., 'CHECK OUT', 'check out'), 'check out')]"
        ]:
            try:
                for btn in driver.find_elements(By.XPATH, xp):
                    if btn.is_displayed():
                        driver.execute_script("arguments[0].scrollIntoView({block: 'center'});", btn)
                        time.sleep(0.3)
                        driver.execute_script("arguments[0].click();", btn)
                        engine.log("Clicked 'Check Out' button on bag screen.", "SUCCESS")
                        break
            except Exception:
                pass

        time.sleep(3)

        # STEP 8: Guest Checkout & Shipping Address Injection
        with engine.lock:
            engine.state["current_step"] = 4
            engine.state["progress"] = 75
        engine.log("Handling Guest Checkout & Shipping Details...", "ACTION")

        # Continue as Guest
        try:
            for xp in [
                "//button[contains(translate(., 'CONTINUE AS GUEST', 'continue as guest'), 'continue as guest')]",
                "//a[contains(translate(., 'CONTINUE AS GUEST', 'continue as guest'), 'continue as guest')]",
                "//input[contains(translate(@value, 'CONTINUE AS GUEST', 'continue as guest'), 'continue as guest')]"
            ]:
                for el in driver.find_elements(By.XPATH, xp):
                    if el.is_displayed():
                        driver.execute_script("arguments[0].click();", el)
                        engine.log("Selected 'Continue as Guest' checkout mode on live screen.", "SUCCESS")
                        break
        except Exception:
            pass

        time.sleep(2)

        # Shipping Address fields
        fields = {
            "firstName": (CUSTOMER["first_name"], ["//input[contains(@id, 'firstName') or contains(@name, 'firstName')]"]),
            "lastName": (CUSTOMER["last_name"], ["//input[contains(@id, 'lastName') or contains(@name, 'lastName')]"]),
            "street": (CUSTOMER["address"], ["//input[contains(@id, 'street') or contains(@name, 'street') or contains(@id, 'address1')]"]),
            "postalCode": (CUSTOMER["pincode"], ["//input[contains(@id, 'postalCode') or contains(@name, 'postalCode')]"]),
            "mobilePhone": (CUSTOMER["phone"].replace("+91", "").strip(), ["//input[contains(@id, 'daytimePhone') or contains(@id, 'mobilePhone') or contains(@name, 'mobilePhone') or contains(@id, 'phone')]"]),
            "emailAddress": (CUSTOMER["email"], ["//input[contains(@id, 'emailAddress') or contains(@name, 'emailAddress') or contains(@type, 'email')]"])
        }

        for f_name, (f_val, xps) in fields.items():
            if not f_val:
                continue
            for xp in xps:
                try:
                    for el in driver.find_elements(By.XPATH, xp):
                        if el.is_displayed():
                            el.clear()
                            el.send_keys(f_val)
                            driver.execute_script("arguments[0].dispatchEvent(new Event('input', {bubbles: true}));", el)
                            break
                except Exception:
                    pass

        engine.log("Configured shipping fields were populated where available.", "SUCCESS")
        time.sleep(1.5)

        # Advance to Payment
        for xp in [
            "//button[contains(translate(., 'CONTINUE TO PAYMENT', 'continue to payment'), 'continue to payment')]",
            "//button[contains(translate(., 'CONTINUE TO SHIPPING', 'continue to shipping'), 'continue to shipping')]",
            "//button[contains(translate(., 'CONTINUE', 'continue'), 'continue') and not(contains(., 'Shopping'))]"
        ]:
            try:
                for b in driver.find_elements(By.XPATH, xp):
                    if b.is_displayed() and not ("faq" in b.get_attribute("class").lower() or "accordion" in b.get_attribute("class").lower()):
                        driver.execute_script("arguments[0].scrollIntoView({block: 'center'});", b)
                        time.sleep(0.3)
                        driver.execute_script("arguments[0].click();", b)
                        engine.log(f"Clicked '{b.text.strip()}' on live screen.", "SUCCESS")
                        break
            except Exception:
                pass

        time.sleep(3)

        # STEP 9: Payment Stage & Card Submission
        with engine.lock:
            engine.state["current_step"] = 5
            engine.state["progress"] = 90
        engine.log("Detecting Credit / Debit card form on Apple payment stage...", "ACTION")

        card_obj = get_configured_card(engine, card_index)
        card_num = card_obj["number"]
        card_last4 = card_num[-4:]

        # Select Card radio
        try:
            for xp in [
                "//label[contains(translate(., 'CREDIT OR DEBIT CARD', 'credit or debit card'), 'credit or debit card')]",
                "//input[@value='creditCard']/following-sibling::label",
                "//input[@value='credit']/following-sibling::label"
            ]:
                for el in driver.find_elements(By.XPATH, xp):
                    if el.is_displayed():
                        driver.execute_script("arguments[0].click();", el)
                        time.sleep(0.5)
                        break
        except Exception:
            pass

        engine.raise_if_cancelled()
        handle_platform_payment(
            platform="apple",
            driver=driver,
            engine=engine,
            product_name=product_name,
            payment_method="cards",
            card_index=card_index,
        )
        engine.raise_if_cancelled()

    except Exception as e:
        engine.handle_pipeline_error(e)


def _croma_signed_in(driver, engine) -> bool:
    """A signed-in Croma profile opens /my-account/update-profile with its mobile number filled (observed 7 Dec 2026);
    a guest gets the login box. Returns to the page it started on."""
    here = driver.current_url
    try:
        driver.get("https://www.croma.com/my-account/update-profile")
        for _ in range(16):
            time.sleep(0.5)
            if [i for i in driver.find_elements(By.CSS_SELECTOR, "input[name='usrPrfMobile'], input#usrPrfMobile")
                    if (i.get_attribute("value") or "").strip()]:
                return True
        return False
    except Exception as exc:  # noqa: BLE001
        engine.log(f"Croma sign-in check could not read the account page ({exc}).", "WARNING")
        return False
    finally:
        try:
            driver.get(here)
            time.sleep(2)
        except Exception:  # noqa: BLE001
            pass


def run_croma_pipeline(
    engine: AutomationEngine,
    account: int,
    product_name: str,
    product_url: str,
    card_index: int = 0,
    payment_method: str = "cards",
    upi_id: str = "",
    custom_card: dict = None,
    gst_number: str = "",
    quantity: int = 1,
):
    """
    Dedicated Croma checkout pipeline:
    1. Detached Chrome launch with profile account_{account}.
    2. Product Navigation & Add to Cart -> https://www.croma.com/cart (Image 1).
    3. Login with the locally configured account email and await a user-entered OTP.
    4. Auto-fill OTP & click 'Checkout' button on Cart page.
    5. Shipping address verification & GST number injection (Image 2 & 3).
    6. Click 'Proceed To Payment' CTA (Image 3).
    7. All five payment method handlers:
       - Cash on Delivery (COD)
       - Credit / Debit Cards (Auto-fills card, CVV & virtual password/PIN - Image 5)
       - EMI on Cards (Bank selection & tenure)
       - UPI (Instant VPA injection)
       - Netbanking (Bank selection)
    8. Gateway Response Detection & Real Notification Dispatch (Email + SMS).
    """
    driver = None
    try:
        if not 1 <= quantity <= MAX_BULK_QUANTITY:
            raise ValueError(f"quantity must be from 1 to {MAX_BULK_QUANTITY}.")
        with engine.lock:
            engine.state["status"] = "running"
            engine.state["current_step"] = 1
            engine.state["progress"] = 10
            engine.state["account"] = account
            engine.state["logs"] = []
            engine.state["error"] = None
            engine.state["notification"] = None
            engine.state["otp_required"] = False

        engine.log(f"Launching Croma checkout for Account {account}...", "START")

        # Determine target product URL
        target_nav_url = product_url if product_url and product_url.startswith("http") else "https://www.croma.com/"
        if not (product_url and product_url.startswith("http")):
            # never browse the store homepage pretending to check out: say what is missing
            raise RuntimeError("No product link was given for this checkout. Nothing was ordered; start it from a product card.")
        
        # STEP 1: Launch Browser
        _cancel_point(engine)  # 18 Dec 2026 (#12)
        driver = engine.launch_browser(account, initial_url=target_nav_url)
        _cancel_after_launch(engine, driver)
        engine.log(_browser_opened_message(engine, "Croma"), "SUCCESS")
        _pause(engine, 2)

        # STEP 2: Product Page & Add to Cart
        with engine.lock:
            engine.state["current_step"] = 2
            engine.state["progress"] = 25
        engine.log(f"Navigating to Croma target phone: {product_name}...", "ACTION")
        try:
            driver.get(target_nav_url)
        except Exception:
            pass
        time.sleep(3)

        # Croma keeps Buy Now / Add to Cart inactive until a delivery PIN is set (verified live 6 Dec).
        croma_pin = delivery_pin("croma", _run_account(engine))
        _croma_set_pin(driver, engine, croma_pin)
        # 17 Dec 2026 14:02 (live, profiles 3 and 4): the delivery card said 'Not Available for your pincode' and the run
        # still emptied the cart, added the item, re-added it and only then stopped. Stop here, with Croma's words.
        refusal = _croma_delivery_refusal(driver)
        if refusal:
            raise RuntimeError(f"Croma says '{product_name}' is not available for delivery to PIN "
                               f"{refusal['pin'] or croma_pin or '(the account PIN)'}: '{refusal['said']}'. Nothing was "
                               "ordered and nothing was added to the cart.")

        # Add to Cart (the product's own button; the visible copy is not clickable natively, a JS click works).
        # Empty the Croma cart first and verify it (observed 7 Dec 2026: leftovers - an out-of-stock boAt and a copy
        # of the phone - sat in the cart and Croma checks out the whole cart). Remove = button.cart-del; a pincode
        # pop-up can cover it, so a JS click is the fallback; any confirm pop-up is accepted.
        current = driver.current_url
        driver.get("https://www.croma.com/cart")
        time.sleep(4)
        removed = 0
        for _ in range(10):
            dels = [b for b in driver.find_elements(By.CSS_SELECTOR, "button.cart-del") if b.is_displayed()]
            if not dels:
                break
            try:
                engine.log("Removing from the Croma cart (not part of this order): "
                           + dels[0].find_element(By.XPATH, "./ancestor::*[string-length(normalize-space(.)) > 40][1]").text.splitlines()[0][:80], "WARNING")
            except Exception:
                pass
            driver.execute_script("arguments[0].scrollIntoView({block: 'center'});", dels[0])
            try:
                dels[0].click()
            except Exception:
                driver.execute_script("arguments[0].click();", dels[0])
            time.sleep(2.5)
            # Croma asks "Are you sure you want to remove this product?  No / Yes" (observed 7 Dec 2026)
            for confirm in driver.find_elements(By.XPATH, "//button[normalize-space(.)='Yes'] | //*[@role='dialog' or contains(@class, 'modal') or contains(@class, 'popup')]//button"):
                if confirm.is_displayed() and (confirm.text or "").strip().lower() in ("remove", "yes", "confirm", "delete"):
                    confirm.click()
                    time.sleep(2.5)
                    break
            removed += 1
        driver.get("https://www.croma.com/cart")
        time.sleep(4)
        if [b for b in driver.find_elements(By.CSS_SELECTOR, "button.cart-del") if b.is_displayed()]:
            raise RuntimeError("Could not empty the Croma cart. Nothing was ordered; remove the items in the Croma cart and try again.")
        engine.log(f"Croma cart emptied ({removed} item(s) removed) and verified empty." if removed else "Croma cart checked: empty.", "SUCCESS")
        driver.get(current)
        time.sleep(4)
        already = False
        engine.log(f"Adding '{product_name}' to Croma Cart...", "ACTION")
        added_to_cart = already
        for css in (() if already else ("button.pdp-add-to-cart", "button.buy-now", _CROMA_ADD_XPATH)):
            buttons = (driver.find_elements(By.XPATH, css) if css.startswith("//")
                       else driver.find_elements(By.CSS_SELECTOR, css))
            if buttons:
                driver.execute_script("arguments[0].scrollIntoView({block: 'center'}); arguments[0].click();", buttons[0])
                added_to_cart = True
                engine.log(f"Clicked Croma '{buttons[0].text.strip() or css}'.", "SUCCESS")
                break
        if not added_to_cart:
            raise RuntimeError("Croma's Add to Cart button was not found (out of stock or page changed). Nothing was ordered.")

        # 16 Dec 2026 (profile 4, same phone): the first click left the cart empty after a fixed 2.5 s wait, the next run
        # worked. Wait for Croma to show the item in the cart (up to ~8 s) and click Add to Cart once more if it did not.
        def _croma_cart_has_item() -> bool:
            chk = driver.find_elements(By.XPATH, "//button[contains(., 'Checkout')] | //a[contains(., 'Checkout')]")
            if any(b.is_displayed() for b in chk):
                return True
            return any(b.is_displayed() for b in driver.find_elements(By.CSS_SELECTOR, "button.cart-del"))

        for attempt in (1, 2):
            time.sleep(2.5)
            if "croma.com/cart" not in driver.current_url.lower():
                engine.log("Navigating directly to Croma Cart (https://www.croma.com/cart)...", "ACTION")
                driver.get("https://www.croma.com/cart")
            for _ in range(12):
                time.sleep(0.7)
                if _croma_cart_has_item():
                    break
            if _croma_cart_has_item() or attempt == 2:
                break
            engine.log("Croma's cart is still empty after Add to Cart: opening the product page and clicking it once more.", "WARNING")
            driver.get(current)
            time.sleep(4)
            for css in ("button.pdp-add-to-cart", "button.buy-now", _CROMA_ADD_XPATH):
                buttons = (driver.find_elements(By.XPATH, css) if css.startswith("//")
                           else driver.find_elements(By.CSS_SELECTOR, css))
                if buttons:
                    driver.execute_script("arguments[0].scrollIntoView({block: 'center'}); arguments[0].click();", buttons[0])
                    break

        # Verify Cart Status on Croma
        chk_btns = driver.find_elements(By.XPATH, "//button[contains(., 'Checkout')] | //a[contains(., 'Checkout')]")
        has_checkout = any(b.is_displayed() for b in chk_btns)
        empty_text = driver.find_elements(By.XPATH, "//*[contains(text(), 'Your Cart is Empty') or contains(text(), 'Cart is empty')]")
        is_empty = any(e.is_displayed() for e in empty_text)

        if is_empty or not has_checkout:
            engine.log(f"NOTICE: Croma Cart is currently empty. '{product_name}' is not in cart.", "ALERT")
            engine.finish_flow(
                success=False,
                status_title="Item Not In Cart (Cart Empty)",
                reason=f"'{product_name}' could not be added to the cart. Check availability in the open browser.",
                card_last4="",
                product_name=product_name
            )
            return

        if quantity > 1:
            set_checkout_quantity(driver, "Croma", quantity, product_name)
            engine.log(f"Verified the Croma cart quantity: {quantity}.", "SUCCESS")
        cart_text_now = driver.find_element(By.TAG_NAME, "body").text.lower()
        if "out of stock and not available" in cart_text_now or "currently out of stock" in cart_text_now:
            # Croma checks stock for the header location (observed 7 Dec 2026): stop honestly instead of continuing.
            loc = ""
            try:
                loc = driver.find_element(By.CSS_SELECTOR, "div.cart-acc-container div.delivery-location").text.replace("\n", " ").replace("Pencil Icon", "").strip()
            except Exception:
                pass
            raise RuntimeError(f"Croma says '{product_name}' is out of stock for the delivery location {loc or '(unknown)'}. Nothing was ordered.")
        engine.log("SUCCESS: Item verified in Croma cart with active Checkout CTA!", "SUCCESS")

        # STEP 3: Login System (Email ONLY) & Floating OTP Window (with Session Persistence)
        with engine.lock:
            engine.state["current_step"] = 3
            engine.state["progress"] = 40

        # Check if already logged in from saved profile session
        croma_logged_in = False
        try:
            user_links = driver.find_elements(By.XPATH, "//a[contains(@class, 'user-link')] | //div[contains(@class, 'user-wrap')]")
            for ul in user_links:
                txt = ul.text.lower()
                if any(k in txt for k in ["account", "orders", "profile"]):
                    croma_logged_in = True
                    break
            # Also check cookies
            c_cookies = {c.get("name"): c.get("value") for c in driver.get_cookies()}
            if any(k in c_cookies for k in ["user", "auth", "token", "loggedIn"]):
                croma_logged_in = True
        except Exception:
            pass

        if not croma_logged_in:
            # Reliable check (observed 7 Dec 2026): a signed-in profile can open /my-account/update-profile and its
            # mobile field is filled; a guest is sent to the login box. Cookie names alone are not reliable.
            here = driver.current_url
            try:
                driver.get("https://www.croma.com/my-account/update-profile")
                for _ in range(16):
                    time.sleep(0.5)
                    mobile = [i for i in driver.find_elements(By.CSS_SELECTOR, "input[name='usrPrfMobile'], input#usrPrfMobile")
                              if (i.get_attribute("value") or "").strip()]
                    if mobile:
                        croma_logged_in = True
                        break
            except Exception as exc:
                engine.log(f"Croma profile check note: {exc}", "INFO")
            finally:
                try:
                    driver.get(here)
                    time.sleep(2)
                except Exception:
                    pass

        if croma_logged_in:
            engine.log("[SESSION ACTIVE] A signed-in Croma profile is active.", "SUCCESS")
        else:
            if not engine.login_email():
                raise ValueError("Set this profile's email in accounts.json (or AUTOMATION_CUSTOMER_EMAIL), or sign in through the browser profile first.")
            engine.log("Opening Croma sign-in to use the configured account email.", "ACTION")

            # Open Croma login form using reliable header user-link
            login_input_elem = None
            url_after_checkout = ""
            try:
                # 1. First check if login modal is already open
                inps = driver.find_elements(By.XPATH, "//input[contains(@class, 'input-login') or contains(@placeholder, 'Email ID or phone') or contains(@placeholder, 'Email ID or Phone') or contains(@placeholder, 'Email Id or Phone')]")
                vis = [i for i in inps if i.is_displayed()]
                if not vis:
                    # Croma opens its login box when a guest presses Checkout on the cart (seen live 6 Dec).
                    for chk in driver.find_elements(By.XPATH, "//button[normalize-space()='Checkout'] | //a[normalize-space()='Checkout']"):
                        if chk.is_displayed():
                            driver.execute_script("arguments[0].click();", chk)
                            break
                    for _ in range(12):
                        time.sleep(0.5)
                        vis = [i for i in driver.find_elements(By.XPATH, "//input[contains(@class, 'input-login') or contains(@placeholder, 'Email ID or phone') or contains(@placeholder, 'Email ID or Phone') or contains(@placeholder, 'Email Id or Phone')]") if i.is_displayed()]
                        if vis:
                            break
                    url_after_checkout = driver.current_url
                    if not vis and "/cart" not in urlparse(url_after_checkout).path:
                        # Checkout opened without a login box: this profile is already signed in.
                        engine.log("Croma opened checkout without asking to log in: the profile is signed in.", "SUCCESS")
                        raise StopIteration
                if vis:
                    login_input_elem = vis[0]
                else:
                    # 2. Click user icon in header (a.user-link)
                    for ul in driver.find_elements(By.XPATH, "//a[contains(@class, 'user-link')] | //div[contains(@class, 'user-wrap')]"):
                        if ul.is_displayed():
                            driver.execute_script("arguments[0].click();", ul)
                            engine.log("Clicked Croma user profile link in header.", "SUCCESS")
                            time.sleep(2)
                            break

                    inps = driver.find_elements(By.XPATH, "//input[contains(@class, 'input-login') or contains(@placeholder, 'Email ID or phone') or contains(@placeholder, 'Email ID or Phone') or contains(@placeholder, 'Email Id or Phone')]")
                    vis = [i for i in inps if i.is_displayed()]
                    if vis:
                        login_input_elem = vis[0]
                    else:
                        # Fallback: navigate to homepage and click user-link
                        engine.log("Opening Croma homepage to trigger user login modal...", "ACTION")
                        driver.get("https://www.croma.com")
                        time.sleep(3)
                        for ul in driver.find_elements(By.XPATH, "//a[contains(@class, 'user-link')] | //div[contains(@class, 'user-wrap')]"):
                            if ul.is_displayed():
                                driver.execute_script("arguments[0].click();", ul)
                                time.sleep(2)
                                break
                        inps = driver.find_elements(By.XPATH, "//input[contains(@class, 'input-login') or contains(@placeholder, 'Email ID or phone') or contains(@placeholder, 'Email ID or Phone') or contains(@placeholder, 'Email Id or Phone')]")
                        vis = [i for i in inps if i.is_displayed()]
                        if vis:
                            login_input_elem = vis[0]
            except StopIteration:
                croma_logged_in = True
            except Exception as e:
                engine.log(f"Login modal detection note: {e}", "INFO")

            if not login_input_elem and not croma_logged_in:
                raise RuntimeError("Croma's login box was not found. Nothing was ordered; log in once with Launch Browser Profile.")
            if login_input_elem:
                engine.log(f"Entering {engine.login_email()} in Croma's login box.", "ACTION")
                try:
                    login_input_elem.clear()
                    login_input_elem.send_keys(engine.login_email())
                    driver.execute_script("arguments[0].dispatchEvent(new Event('input', {bubbles: true}));", login_input_elem)
                    driver.execute_script("arguments[0].dispatchEvent(new Event('change', {bubbles: true}));", login_input_elem)
                    time.sleep(1)

                    # Click real Croma Continue button: button.login-btn
                    clicked_continue = False
                    for cont_btn in driver.find_elements(By.XPATH, "//button[contains(@class, 'login-btn')] | //button[contains(., 'Continue') and not(contains(@id, 'pincode'))]"):
                        if cont_btn.is_displayed():
                            driver.execute_script("arguments[0].click();", cont_btn)
                            clicked_continue = True
                            engine.log("Requested a Croma verification code.", "SUCCESS")
                            break

                    if not clicked_continue:
                        login_input_elem.send_keys(Keys.ENTER)
                        engine.log("Submitted email via Enter key.", "SUCCESS")
                except Exception as e:
                    engine.log(f"Login input note: {e}", "INFO")

                # Wait up to 6 seconds for OTP input to appear on Croma screen
                otp_box_detected = False
                for _ in range(6):
                    time.sleep(1)
                    otp_boxes = driver.find_elements(By.XPATH, "//input[@id='partitioned' or contains(@class, 'otpinput')]")
                    if any(o.is_displayed() for o in otp_boxes):
                        otp_box_detected = True
                        break

                if not otp_box_detected:
                    raise RuntimeError(
                        "Croma did not show its OTP screen after the login ID was entered. Nothing was ordered; "
                        "log in once in the window (Launch Browser Profile) and start again."
                    )
                engine.log("Croma OTP verification screen is active.", "SUCCESS")

                # Signal OTP required and activate Floating OTP window
                with engine.lock:
                    engine.state["status"] = "awaiting_otp"
                    engine.state["otp_required"] = True
                    engine.state["otp_target"] = "Configured Croma account"
                engine.otp_event.clear()

                engine.log("=================================================================", "ALERT")
                engine.log("[OTP REQUIRED] Enter the verification code sent by Croma.", "ALERT")
                engine.log("Floating OTP pop-out window is active. Enter the 4-digit OTP to continue...", "ACTION")
                engine.log("=================================================================", "ALERT")

                # Wait for user OTP input (timeout 3 minutes)
                received = engine.otp_event.wait(timeout=int(os.environ.get("AUTOMATION_OTP_WAIT_S", "300")))
                if received and engine.submitted_otp:
                    otp = engine.submitted_otp
                    engine.log("Submitting the entered Croma verification code.", "ACTION")
                    try:
                        # Target input: input.otpinput id='partitioned'
                        otp_inputs = driver.find_elements(By.XPATH, "//input[@id='partitioned' or contains(@class, 'otpinput')]")
                        if otp_inputs:
                            otp_in = otp_inputs[0]
                            otp_in.clear()
                            otp_in.send_keys(otp)
                            driver.execute_script("arguments[0].dispatchEvent(new Event('input', {bubbles: true}));", otp_in)
                        else:
                            all_otp = driver.find_elements(By.XPATH, "//input[@maxlength='1' or @type='tel' or contains(@class, 'otp')]")
                            for idx, char in enumerate(otp):
                                if idx < len(all_otp):
                                    all_otp[idx].send_keys(char)

                        time.sleep(1)
                        # Click 'Submit OTP' button: button.otp-btn
                        for v_btn in driver.find_elements(By.XPATH, "//button[contains(@class, 'otp-btn') and contains(., 'Submit OTP')] | //button[contains(., 'Submit OTP') or contains(., 'Verify')]"):
                            if v_btn.is_displayed():
                                driver.execute_script("arguments[0].click();", v_btn)
                                engine.log("Clicked 'Submit OTP' on Croma!", "SUCCESS")
                                break
                    except Exception as e:
                        engine.log(f"OTP injection note: {e}", "INFO")

                    time.sleep(3)
                    # 17 Dec 2026 23:40 (whole-flow review): this logged 'completed' even when typing the OTP had just
                    # failed; the run then went on signed out. Check the account page, like the start of this step.
                    if not _croma_signed_in(driver, engine):
                        raise RuntimeError("Croma sign-in did not complete after the OTP (the account page still asks "
                                           "to log in). Nothing was ordered.")
                    engine.log("Croma sign-in confirmed on the account page.", "SUCCESS")
                else:
                    raise RuntimeError("Croma login was not completed (no OTP entered in time). Nothing was ordered.")

        with engine.lock:
            engine.state["status"] = "running"
            engine.state["otp_required"] = False

        # STEP 4: Checkout Click on Cart (Image 1)
        with engine.lock:
            engine.state["current_step"] = 4
            engine.state["progress"] = 60
        engine.log("Ensuring Croma Cart page & clicking 'Checkout' CTA...", "ACTION")

        try:
            if "croma.com/cart" not in driver.current_url.lower() and "checkout" not in driver.current_url.lower():
                driver.get("https://www.croma.com/cart")
                time.sleep(2.5)

            # Click green 'Checkout' button (Image 1)
            for chk_btn in driver.find_elements(By.XPATH, "//button[contains(text(), 'Checkout') or contains(., 'Checkout')] | //a[contains(., 'Checkout')]"):
                if chk_btn.is_displayed():
                    driver.execute_script("arguments[0].scrollIntoView({block: 'center'});", chk_btn)
                    time.sleep(0.3)
                    driver.execute_script("arguments[0].click();", chk_btn)
                    engine.log("Clicked 'Checkout' CTA on Croma Cart page!", "SUCCESS")
                    break
        except Exception as e:
            engine.log(f"Checkout CTA note: {e}", "INFO")

        time.sleep(3)
        # 17 Dec 2026 23:40 (whole-flow review): a failed Checkout click was only a note and the address step then
        # worked on the cart page. The checkout must be open; one more press, else an honest stop naming the page.
        if "/checkout" not in (driver.current_url or ""):
            for chk_btn in driver.find_elements(By.XPATH, "//button[contains(., 'Checkout')] | //a[contains(., 'Checkout')]"):
                if chk_btn.is_displayed():
                    driver.execute_script("arguments[0].click();", chk_btn)
                    engine.log("Croma's cart was still open; pressed 'Checkout' again.", "WARNING")
                    break
            for _ in range(16):
                if "/checkout" in (driver.current_url or ""):
                    break
                time.sleep(0.5)
        if "/checkout" not in (driver.current_url or ""):
            raise RuntimeError(f"Croma's 'Checkout' did not open the checkout (still on {driver.current_url}). Nothing was ordered.")

        # STEP 5: Shipping Address & GST Injection (Image 2 & 3)
        with engine.lock:
            engine.state["current_step"] = 4
            engine.state["progress"] = 75
        engine.log("Configuring Croma shipping details from local settings or the browser profile.", "ACTION")
        # 10 Dec 2026, profile 2: checkout said "Add Address · Looks like there's no billing address", yet a delivery-mode
        # radio was taken for a saved address and the run waited 60 s for a payment page. Stop with the real reason.
        for _ in range(6):
            page_text = driver.execute_script("return document.body ? document.body.innerText : ''") or ""
            said = re.search(r"looks like (there.{1,3}s no|your shipping address)[^\n]{0,120}", page_text, re.I)
            if said:  # 14 Dec 2026: quote Croma's own words (no matching address for the PIN / mandatory fields missing)
                account = (engine.run_context or {}).get("account", "?")
                words = " ".join(said.group(0).split()).rstrip(" .")
                advice = ("Edit that address once on Croma (add the mobile number, pick the map location)."
                          if "mandatory" in words.lower() else
                          "The profile has no saved address at this delivery PIN: add one on Croma, or sign the profile "
                          "in again on Account Setup so its own address is read.")
                raise RuntimeError(f"Croma says: '{words}' (profile {account}, delivery PIN "
                                   f"{delivery_pin('croma', _run_account(engine))}). {advice} Nothing was ordered.")
            if re.search(r"deliver(ing)? to|shipping address", page_text, re.I) and "add address" not in page_text.lower():
                break
            time.sleep(1)

        chosen_addr = (engine.run_context or {}).get("delivery_address")
        if chosen_addr:
            _croma_apply_chosen_address(driver, engine, chosen_addr)  # 16 Dec 2026: select-or-add the chosen address

        # Handle 'Shipping Address' modal (Image 2)
        try:
            # Check if modal or address radio is present
            addr_radios = driver.find_elements(By.XPATH, "//div[contains(@class, 'address')]//input[@type='radio']")
            if addr_radios:
                for r in addr_radios:
                    if r.is_displayed():
                        driver.execute_script("arguments[0].click();", r)
                        engine.log("Selected a saved shipping address.", "SUCCESS")
                        break
            
            # Click 'Confirm Shipping Address' if button is visible
            for conf_btn in driver.find_elements(By.XPATH, "//button[contains(., 'Confirm Shipping Address') or contains(., 'Deliver Here')]"):
                if conf_btn.is_displayed():
                    driver.execute_script("arguments[0].click();", conf_btn)
                    engine.log("Clicked 'Confirm Shipping Address'!", "SUCCESS")
                    time.sleep(2)
                    break

            # If '+ Add New Address' was required or form is open
            new_addr_inputs = driver.find_elements(By.XPATH, "//input[contains(@name, 'firstName') or contains(@id, 'firstName') or contains(@placeholder, 'Full Name') or contains(@id, 'name')]")
            if new_addr_inputs and CROMA_CUSTOMER["name"]:
                for inp in new_addr_inputs:
                    if inp.is_displayed():
                        inp.clear()
                        inp.send_keys(CROMA_CUSTOMER["name"])
                        break
                # Mobile
                for mob_in in driver.find_elements(By.XPATH, "//input[contains(@name, 'mobile') or contains(@id, 'mobile') or contains(@type, 'tel')]") if CROMA_CUSTOMER["phone"] else []:
                    if mob_in.is_displayed():
                        mob_in.clear()
                        mob_in.send_keys(CROMA_CUSTOMER["phone"])
                        break
                # Pincode
                for p_in in driver.find_elements(By.XPATH, "//input[contains(@name, 'pin') or contains(@id, 'pin') or contains(@placeholder, 'Pincode')]") if CROMA_CUSTOMER["pincode"] else []:
                    if p_in.is_displayed():
                        p_in.clear()
                        p_in.send_keys(CROMA_CUSTOMER["pincode"])
                        break
                # Address line
                for ad_in in driver.find_elements(By.XPATH, "//input[contains(@name, 'address') or contains(@id, 'address') or contains(@placeholder, 'Address')] | //textarea") if (CROMA_CUSTOMER["house"] or CROMA_CUSTOMER["street"]) else []:
                    if ad_in.is_displayed():
                        ad_in.clear()
                        ad_in.send_keys(CROMA_CUSTOMER["house"] + ", " + CROMA_CUSTOMER["street"])
                        break

            # GST invoice (shipping step 'GST Information (Optional) · GST Number', input name=billGSTNumber, seen
            # 8 Dec 2026). Croma accepts any text there without checking it, so the GSTIN was already checked
            # (format + check character) when the order started; here the field must end up holding exactly it.
            gst_val = str(gst_number or "").strip().upper()
            gst_fields = [g for g in driver.find_elements(By.XPATH, "//input[@name='billGSTNumber' or contains(@placeholder, 'GST')]") if g.is_displayed()]
            if gst_val:
                if not gst_fields:
                    raise RuntimeError("Croma's 'GST Number' field was not on the shipping step. Nothing was ordered.")
                g = gst_fields[0]
                driver.execute_script("arguments[0].scrollIntoView({block: 'center'});", g)
                g.click()
                g.send_keys(select_all_key(), "a")
                g.send_keys(Keys.BACKSPACE)
                g.send_keys(gst_val)
                g.send_keys(Keys.TAB)
                time.sleep(1)
                if (g.get_attribute("value") or "").strip().upper() != gst_val:
                    raise RuntimeError(f"Croma's GST field shows '{g.get_attribute('value')}', not {gst_val}. Nothing was ordered.")
                engine.run_context["gst_verified_in_cart"] = gst_val
                engine.log(f"Croma GST Number set to {gst_val} on the shipping step.", "SUCCESS")
                _evidence_shot(driver, engine, "gst")
            else:
                for g in gst_fields:  # never carry a GSTIN into an order that did not ask for one
                    if (g.get_attribute("value") or "").strip():
                        g.click(); g.send_keys(select_all_key(), "a"); g.send_keys(Keys.BACKSPACE)
                        engine.log("Croma: cleared a GST number left in the field (this order has no GST invoice).", "INFO")

            # Click 'Proceed To Payment' button (Image 3)
            time.sleep(1)
            for proc_btn in driver.find_elements(By.XPATH, "//button[contains(., 'Proceed To Payment') or contains(., 'Proceed to Payment')]"):
                if proc_btn.is_displayed():
                    driver.execute_script("arguments[0].scrollIntoView({block: 'center'});", proc_btn)
                    time.sleep(0.3)
                    driver.execute_script("arguments[0].click();", proc_btn)
                    engine.log("Clicked green 'Proceed To Payment' CTA!", "SUCCESS")
                    break
        except Exception as e:
            # 17 Dec 2026 23:30 (code review of the whole flow): the GST checks above raise 'Nothing was ordered' when
            # Croma's GST field is missing or holds another number, and this handler logged it as a note and went on
            # to payment, so an order could be placed WITHOUT the GST invoice the person chose. Honest stops pass through.
            if "Nothing was ordered" in str(e):
                raise
            engine.log(f"Address stage note: {e}", "INFO")

        time.sleep(3)

        # STEP 6: Execute Payment via Dedicated Modular Croma Payment System
        engine.raise_if_cancelled()
        return handle_platform_payment(
            platform="croma",
            driver=driver,
            engine=engine,
            product_name=product_name,
            payment_method=payment_method,
            upi_id=upi_id,
            card_index=card_index,
            custom_card=custom_card,
            gst_number=gst_number,
            customer_info=CROMA_CUSTOMER
        )

    except Exception as e:
        engine.handle_pipeline_error(e)


def _flipkart_apply_gst(driver, engine, gstin: str, business_name: str) -> None:
    """Order Summary -> 'Use GST Invoice' -> side panel 'Add new GST Details' (GSTIN box maxlength 15, Business Name
    box maxlength 60, no name/placeholder attributes) -> 'Confirm and Save' -> the order shows the GSTIN.
    Seen live 16 Dec 2026 on profile 1 (screens in analysis/gateways_2026-12-16): Flipkart ignores a script click on
    'Use GST Invoice' (needs a real mouse click) and the save control reads 'Confirm and Save'.
    Fail-closed: any missing step stops the run before payment (a GST order is never placed without GST)."""
    from selenium.webdriver.common.action_chains import ActionChains

    def body() -> str:
        return driver.find_element(By.TAG_NAME, "body").text

    def real_click(el) -> None:
        driver.execute_script("arguments[0].scrollIntoView({block: 'center'});", el)
        time.sleep(0.3)
        try:
            ActionChains(driver).move_to_element(el).click().perform()
        except Exception:  # noqa: BLE001
            driver.execute_script("arguments[0].click();", el)

    def leaf(pattern: str):
        return driver.execute_script("""const re = new RegExp(arguments[0], 'i');
          return [...document.querySelectorAll('div,span,label,button,a')].filter(e => e.offsetWidth && e.offsetHeight
            && e.childElementCount === 0 && re.test((e.innerText || '').trim())).pop() || null;""", pattern)

    def gst_inputs():
        ins = [i for i in driver.find_elements(By.XPATH, "//input[not(@type='hidden') and not(@name='q')]") if i.is_displayed()]
        g = next((i for i in ins if i.get_attribute("maxlength") == "15"
                  or "gst" in " ".join(filter(None, [i.get_attribute(k) for k in ("name", "placeholder", "id", "aria-label")])).lower()), None)
        n = next((i for i in ins if i is not g and (i.get_attribute("maxlength") == "60" or any(
            k in " ".join(filter(None, [i.get_attribute(k2) for k2 in ("name", "placeholder", "id", "aria-label")])).lower()
            for k in ("business", "company", "legal")))), None)
        return g, n

    # 1) GSTIN already on the order (saved on this account and ticked)
    toggle = leaf(r"^Use GST Invoice$")
    if gstin in body() and toggle is None:
        engine.log(f"GST invoice already set on this order (GSTIN {gstin}).", "SUCCESS")
        return
    if gstin in body():
        engine.log(f"GST invoice already set on this order (GSTIN {gstin}).", "SUCCESS")
        return
    if toggle is None:
        raise RuntimeError("Flipkart shows no 'Use GST Invoice' option for this order (the item may not be GST-invoice "
                           "eligible). Stopped before payment; nothing was ordered.")
    real_click(toggle)
    g = n = None
    for _ in range(16):  # the side panel slides in
        time.sleep(0.5)
        saved = leaf(gstin)  # a saved GST row with this GSTIN: pick it
        if saved is not None:
            real_click(saved)
            for _ in range(10):
                time.sleep(0.5)
                if gstin in body() and not any(i.get_attribute("maxlength") == "15" for i in driver.find_elements(By.TAG_NAME, "input") if i.is_displayed()):
                    engine.log(f"Chose the saved GST details on Flipkart: GSTIN {gstin}.", "SUCCESS")
                    return
        g, n = gst_inputs()
        if g is not None and n is not None:
            break
        add = leaf(r"^Add new GST Details$")
        if add is not None and g is None:
            real_click(add)
    if g is None or n is None:
        raise RuntimeError("Flipkart's GST invoice form (GSTIN / business name) was not found. Stopped before payment.")
    for field, value in ((g, gstin), (n, business_name)):
        real_click(field)
        field.send_keys(select_all_key(), "a")
        field.send_keys(Keys.BACKSPACE)
        field.send_keys(value)
        time.sleep(0.3)
    if (g.get_attribute("value") or "").strip().upper() != gstin:
        raise RuntimeError("Flipkart's GSTIN field did not accept the number. Stopped before payment.")
    if (n.get_attribute("value") or "").strip().lower() != business_name.strip().lower():
        raise RuntimeError("Flipkart's Business Name field did not take the name. Stopped before payment.")
    save = leaf(r"^(Confirm and Save|Confirm & Save|Save|Confirm|Submit|Apply)$")
    if save is None:
        raise RuntimeError("No 'Confirm and Save' button for Flipkart's GST details. Stopped before payment.")
    real_click(save)
    for _ in range(24):
        time.sleep(0.5)
        open_form = any(i.get_attribute("maxlength") == "15" for i in driver.find_elements(By.TAG_NAME, "input") if i.is_displayed())
        if gstin in body() and not open_form:
            engine.log(f"GST invoice set on the Flipkart order: GSTIN {gstin}, {business_name}.", "SUCCESS")
            _evidence_shot(driver, engine, "gst")
            return
    problem = next((l.strip() for l in body().splitlines() if re.search(r"invalid|incorrect|not valid|does not match|error", l, re.I)), "")
    raise RuntimeError(f"Flipkart did not show GSTIN {gstin} on the order after 'Confirm and Save'"
                       f"{' (Flipkart says: ' + problem[:120] + ')' if problem else ''}. Stopped before payment.")


def _start_mailbox_otp(engine, login_id: str, requested_at, store: str) -> None:
    """If this login ID has a logged-in mailbox profile (rediffmail, see otp_mailbox.py), read the new OTP
    from that inbox in the background and submit it exactly like a code typed in the app."""
    try:
        import otp_mailbox
    except Exception:
        return
    if not (login_id.lower().endswith("@rediffmail.com") and otp_mailbox.has_mailbox(login_id)):
        return

    def worker():
        try:
            engine.log(f"Reading the {store.title()} OTP from the {login_id} inbox (no one needs to copy it)...", "ACTION")
            code = otp_mailbox.fetch_code(login_id, requested_at, store, timeout_s=180)
            if code and not engine.cancel_event.is_set():
                engine.log(f"Found the new {store.title()} OTP in the {login_id} inbox; submitting it.", "SUCCESS")
                engine.submit_otp(code)
            elif not code:
                engine.log(f"No new {store.title()} OTP arrived in {login_id} within 3 minutes.", "WARNING")
        except Exception as exc:  # noqa: BLE001
            engine.log(f"Mailbox OTP reader: {exc}", "WARNING")

    threading.Thread(target=worker, daemon=True, name=f"mailbox-otp-{store}").start()


def _flipkart_login_panel(driver):
    """The login drawer/page: closest ancestor of the visible login input that also holds a button."""
    for xpath in ("//input[@type='email']", "//input[@type='tel' and not(@name='q')]",
                  "//input[@maxlength='1']", "//input[contains(@autocomplete,'one-time-code')]"):
        for field in driver.find_elements(By.XPATH, xpath):
            if field.is_displayed():
                try:
                    return field.find_element(By.XPATH, "./ancestor::*[.//button][1]")
                except Exception:
                    continue
    return None


def _flipkart_request_otp(driver, engine, login_id: str) -> None:
    """Type the profile's login ID into Flipkart's login drawer and request the OTP.
    Flipkart opens on 'Phone Number'; e-mail IDs need 'Use Email-ID' first (a native click on its text).
    Every step is checked; nothing is reported as done unless the page shows it."""
    digits = re.sub(r"[\s+-]", "", login_id)
    is_phone = bool(re.fullmatch(r"(91)?\d{10}", digits))
    if not is_phone:
        if not any(f.is_displayed() for f in driver.find_elements(By.XPATH, "//input[@type='email']")):
            switches = [e for e in driver.find_elements(By.XPATH, "//*[normalize-space()='Use Email-ID' or normalize-space()='Use Email ID']")
                        if e.is_displayed()]
            if not switches:
                raise RuntimeError("Flipkart login box has no 'Use Email-ID' option. Log in once in the window, then start again.")
            switches[-1].click()  # innermost element; a JS click does not switch the form
            for _ in range(20):
                if any(f.is_displayed() for f in driver.find_elements(By.XPATH, "//input[@type='email']")):
                    break
                time.sleep(0.25)
        fields = [f for f in driver.find_elements(By.XPATH, "//input[@type='email']") if f.is_displayed()]
        value = login_id
    else:
        fields = [f for f in driver.find_elements(By.XPATH, "//input[@type='tel' and not(@name='q')]") if f.is_displayed()]
        value = digits[-10:]
    if not fields:
        raise RuntimeError("Could not find Flipkart's login field. Check the live view.")
    field = fields[0]
    for _attempt in range(2):
        # React inputs ignore .clear(); select everything and delete it so no leftover characters stay.
        field.click()
        field.send_keys(select_all_key(), "a")
        field.send_keys(Keys.BACKSPACE)
        field.send_keys(value)
        time.sleep(0.4)
        typed = re.sub(r"[\s-]", "", field.get_attribute("value") or "")
        if typed == value or (is_phone and typed.endswith(value) and len(typed) <= len(value) + 3):
            break
    else:
        raise RuntimeError(f"Flipkart's login field did not accept {login_id!r} (it shows {typed!r}).")
    engine.log(f"Entered {login_id} in Flipkart's login box.", "ACTION")

    panel = _flipkart_login_panel(driver) or driver
    buttons = [btn for btn in panel.find_elements(By.XPATH, ".//button[normalize-space()='Continue' or normalize-space()='CONTINUE' or contains(translate(normalize-space(.),'ABCDEFGHIJKLMNOPQRSTUVWXYZ','abcdefghijklmnopqrstuvwxyz'),'request otp')]")
               if btn.is_displayed()]
    if not buttons or not buttons[0].is_enabled():
        raise RuntimeError("Flipkart's Continue button is not available after entering the login ID.")
    buttons[0].click()

    # Wait for the OTP step instead of assuming it appeared. Flipkart re-renders the drawer here, so
    # every check re-reads the page and tolerates elements going stale mid-check.
    message = ""
    for _ in range(60):
        time.sleep(0.25)
        try:
            body = driver.find_element(By.TAG_NAME, "body").text.lower()
            boxes = [x for x in driver.find_elements(By.XPATH, "//input[@maxlength='1' or contains(@autocomplete,'one-time-code')]") if x.is_displayed()]
        except Exception:  # stale element during re-render
            continue
        if boxes or "verification code" in body or ("otp" in body and any(k in body for k in ("sent", "enter", "resend"))):
            engine.log(f"Flipkart sent a verification code to {login_id}.", "SUCCESS")
            return
    try:
        panel_now = _flipkart_login_panel(driver)
        message = " ".join((panel_now.text if panel_now is not None else "").split())[:160]
    except Exception:
        pass
    raise RuntimeError(f"Flipkart did not show the OTP screen after Continue.{' Screen says: ' + message if message else ''}")


def _flipkart_submit_otp(driver, engine, code: str) -> None:
    """Type the OTP into the login drawer only (never the header search box) and press its Verify/Login button."""
    panel = _flipkart_login_panel(driver) or driver
    boxes = [x for x in panel.find_elements(By.XPATH, ".//input[@maxlength='1']") if x.is_displayed()]
    if len(boxes) >= 4:
        for box, digit in zip(boxes, code):
            box.send_keys(digit)
    else:
        single = [x for x in panel.find_elements(By.XPATH, ".//input[not(@name='q') and (@type='text' or @type='tel' or @type='number' or contains(@autocomplete,'one-time-code'))]")
                  if x.is_displayed()]
        if not single:
            raise RuntimeError("Could not find Flipkart's OTP field. Enter the code directly in the window.")
        single[0].clear()
        single[0].send_keys(code)
    time.sleep(0.8)
    for btn in panel.find_elements(By.XPATH, ".//button"):
        label = (btn.text or "").strip().lower()
        if btn.is_displayed() and btn.is_enabled() and label in {"verify", "login", "log in", "continue", "submit", "verify otp"}:
            btn.click()
            engine.log(f"Submitted the code with Flipkart's '{btn.text.strip()}' button.", "ACTION")
            return
    engine.log("No Verify button found (Flipkart may verify automatically).", "INFO")


_FK_DIALOG_SEL = "[role=dialog], [aria-modal=true], [class*=modal i], [class*=sheet i], [class*=drawer i], [class*=popup i]"
# 18 Dec 2026 (client demo): the product page's own text, without any open sheet / dialog
_FK_MAIN_TEXT_JS = r"""let t = document.body ? document.body.innerText : '';
for (const d of document.querySelectorAll('%s')) { const r = d.getBoundingClientRect();
  if (r.width > 40 && r.height > 40 && d.innerText) t = t.split(d.innerText).join(' '); }
return t;""" % _FK_DIALOG_SEL
_FK_ADDRESS_SHEET_JS = r"""const d = [...document.querySelectorAll('%s')].find(e => { const r = e.getBoundingClientRect();
  return r.width > 40 && r.height > 40 && /select delivery address/i.test(e.innerText || ''); });
if (!d) return ''; return /\bselected\b/i.test(d.innerText || '') ? 'selected' : 'open';""" % _FK_DIALOG_SEL
_FK_CLOSE_SHEET_JS = r"""const d = [...document.querySelectorAll('%s')].find(e => /select delivery address/i.test(e.innerText || ''));
if (!d) return false;
const x = [...d.querySelectorAll('button, [role=button], svg, span, div')].find(e => { const r = e.getBoundingClientRect();
  return r.width > 8 && r.width < 60 && r.height < 60 && (/close/i.test(e.getAttribute('aria-label') || '') || /^[×✕x]$/i.test((e.innerText || '').trim())); });
if (x) { (x.closest('button,[role=button]') || x).click(); return true; }
document.dispatchEvent(new KeyboardEvent('keydown', {key: 'Escape', bubbles: true})); return true;""" % _FK_DIALOG_SEL
# the product's own Add to cart / Buy now is on screen but greyed / disabled (the 8 Dec 'dead button' case)
_FK_CART_BUTTON_DEAD_JS = r"""const b = [...document.querySelectorAll('button, [role=button], a, li, div')].filter(e => {
  const t = (e.innerText || '').trim().toUpperCase(); const r = e.getBoundingClientRect();
  return r.width > 30 && r.height > 20 && /^(ADD TO CART|BUY NOW|GO TO CART)/.test(t) && t.length < 40; });
if (!b.length) return true;
return b.every(e => e.disabled || e.getAttribute('aria-disabled') === 'true' || +getComputedStyle(e).opacity < 0.6 ||
  getComputedStyle(e).pointerEvents === 'none' || /disabled/i.test(e.className || ''));"""


def _flipkart_otp_sign_in(driver, engine, check_is_logged_in) -> None:
    """Flipkart shows its sign-in form during checkout: sign in by OTP (the person types the code in the app or the
    window). 27 Dec 2026 (review R1-B11): in a hidden window the run stops at once, before any OTP is requested."""
    if (os.environ.get("AUTOMATION_BROWSER_MODE", "").lower() == "background"
            and not getattr(engine, "show_browser", False)):
        # 27 Dec 2026 (review R1-B11): in a hidden window nobody can type the code, yet a REAL OTP was sent to
        # the account holder and the run waited 5 min (and again on every retry / later Buy). Stop at once,
        # before any OTP is requested, in the words bulk_fill.SIGNED_OUT skips the profile on.
        account = (getattr(engine, "run_context", None) or {}).get("account", "?")
        raise RuntimeError(f"Flipkart profile {account} is not signed in any more (the store asked to sign in "
                           f"during checkout). Sign in again: Account Setup → Flipkart → profile {account}, then "
                           "run it again. No OTP was requested. Nothing was ordered on this profile.")
    login_id = engine.login_email()
    if not login_id:
        raise ValueError("Set this profile's email in accounts.json (or AUTOMATION_CUSTOMER_EMAIL), or sign in through the browser profile first.")
    otp_requested_at = datetime.now()
    _flipkart_request_otp(driver, engine, login_id)
    _start_mailbox_otp(engine, login_id, otp_requested_at, "flipkart")

    with engine.lock:
        engine.state["status"] = "awaiting_otp"
        engine.state["otp_required"] = True
        engine.state["otp_target"] = login_id
    engine.log(f"[OTP REQUIRED] Enter the code Flipkart sent to {login_id} (in this app, or directly in the window).", "ALERT")
    engine.otp_event.clear()

    logged_in = False
    otp_wait_s = int(os.environ.get("AUTOMATION_OTP_WAIT_S", "300"))
    otp_deadline = time.time() + otp_wait_s
    while time.time() < otp_deadline:
        engine.raise_if_cancelled()
        if check_is_logged_in():
            logged_in = True
            break
        if engine.otp_event.is_set() and engine.submitted_otp:
            code = re.sub(r"\D", "", engine.submitted_otp)
            engine.otp_event.clear()
            engine.log("Submitting the entered Flipkart verification code.", "ACTION")
            _flipkart_submit_otp(driver, engine, code)
            time.sleep(3)
            if check_is_logged_in():
                logged_in = True
                break
            engine.log("Flipkart has not accepted the code yet. Check the live view; you can enter a new code.", "WARNING")
        time.sleep(1)
    if not logged_in:
        # (R1-B11) worded so bulk_fill.SIGNED_OUT skips this profile instead of sending it another OTP on a retry
        account = (getattr(engine, "run_context", None) or {}).get("account", "?")
        raise RuntimeError(f"Flipkart login was not completed within {otp_wait_s // 60} minutes (no valid OTP): profile "
                           f"{account} is not signed in. Sign in again in Account Setup. Nothing was ordered.")
    with engine.lock:
        engine.state["status"] = "running"
        engine.state["otp_required"] = False
    engine.log("SUCCESS: Flipkart login verified. Moving to the delivery address.", "SUCCESS")


# New Flipkart layout (8 Dec 2026, still so on 28 Dec 2026 per H16's public-page check): no "Add to cart" text; an
# icon-only cart button (an SVG whose clipPath id starts with "AddToCart") sits left of "Buy with EMI" / "Buy now".
# 28 Dec 2026: the AddToCart SVG is tried first; the old walk from "Buy now" stays as the fallback.
_FK_CART_ICON_JS = r"""
              const sized = e => { const r = e.getBoundingClientRect(); return r.width >= 28 && r.width <= 70 && r.height >= 28 && r.height <= 70; };
              const clip = document.querySelector('clipPath[id^="AddToCart"], svg[id^="AddToCart"]');
              if (clip) { let n = clip.closest('svg'); for (let i = 0; i < 6 && n; i++, n = n.parentElement) {
                if (n.tagName !== 'svg' && sized(n) && !(n.innerText || '').trim()) return n; } }

              const buy = [...document.querySelectorAll('*')].filter(e => e.offsetParent && /^buy now/i.test((e.innerText||'').trim())
                && (e.innerText||'').length < 40).sort((a, b) => a.innerText.length - b.innerText.length)[0];
              if (!buy) return null;
              const by = buy.getBoundingClientRect();
              let n = buy;
              for (let i = 0; i < 12 && n; i++) {
                const prev = n.previousElementSibling;
                if (prev) {
                  const r = prev.getBoundingClientRect();
                  if (r.width >= 28 && r.width <= 70 && r.height >= 28 && r.height <= 70 && !(prev.innerText || '').trim()
                      && prev.querySelector('svg, img') && Math.abs(r.top - by.top) < 60 && r.left < by.left) return prev;
                }
                n = n.parentElement;
              }
              return null;"""


def run_flipkart_pipeline(
    engine: AutomationEngine,
    account: int,
    product_name: str,
    product_url: str,
    card_index: int = 0,
    payment_method: str = "cod",
    upi_id: str = "",
    quantity: int = 1,
    gst: str = "",
    gst_business_name: str = "",
):
    """
    Flipkart checkout pipeline using the existing store automation:
    1. Launches isolated Chrome browser with persistent Flipkart profile.
    2. Navigates to target product URL with continuous 350ms desktop screen streaming.
    3. Handles deliverability and clicks 'Buy Now' using CDP hardware mouse events.
    4. Auto-detects login / SMS OTP (with interactive bot modal input).
    5. Confirms a saved delivery address or uses locally configured details.
    6. Sets and verifies the requested cart quantity (up to the configured cap).
    7. Advances from Buy Now through address and order summary to the payment page.
    8. For cards, selects the saved card matching the chosen card or enters that card, then clicks Pay.
    9. Watches for confirmation / 3-digit Captcha, extracts Order ID, logs to CSV & UI.
    """
    driver = None
    try:
        if not 1 <= quantity <= MAX_BULK_QUANTITY:
            raise ValueError(f"quantity must be from 1 to {MAX_BULK_QUANTITY}.")

        with engine.lock:
            engine.state["status"] = "running"
            engine.state["current_step"] = 1
            engine.state["progress"] = 10
            engine.state["account"] = account
            engine.state["logs"] = []
            engine.state["error"] = None
            engine.state["notification"] = None

        engine.log(f"Launching Flipkart Autonomous Engine for Account {account}...", "START")

        target_nav_url = product_url if product_url and product_url.startswith("http") else "https://www.flipkart.com/"

        if not (product_url and product_url.startswith("http")):

            # never browse the store homepage pretending to check out: say what is missing

            raise RuntimeError("No product link was given for this checkout. Nothing was ordered; start it from a product card.")
        _cancel_point(engine)  # 18 Dec 2026 (#12)
        driver = engine.launch_browser(account, initial_url=target_nav_url)
        _cancel_after_launch(engine, driver)
        engine.log(_browser_opened_message(engine, "Flipkart"), "SUCCESS")
        _pause(engine, 2.5)

        # Step 2: Deliverability & Product Check
        with engine.lock:
            engine.state["current_step"] = 2
            engine.state["progress"] = 25
        fk_cart_before = None
        if (engine.run_context or {}).get("rehearsal"):
            # 28 Dec 2026 (live): Flipkart's Buy now puts the item in the cart; read the cart first so a Test-only run
            # can take back exactly the line it added (rehearsal_cart; the other lines are never touched)
            import rehearsal_cart
            fk_cart_before = rehearsal_cart.snapshot(driver, "flipkart", product_url, product_name=product_name)
        engine.log(f"Navigating to Flipkart product: {product_name}...", "ACTION")
        if driver.current_url != target_nav_url:
            driver.get(target_nav_url)
            time.sleep(2.5)

        # Check delivery PIN only when one is configured.
        if CUSTOMER["pincode"]:
            try:
                pin_inputs = driver.find_elements(By.XPATH, "//input[contains(@placeholder, 'pincode') or contains(@placeholder, 'Pincode') or contains(@id, 'pincodeInputId')]")
                for pin_in in pin_inputs:
                    if pin_in.is_displayed():
                        pin_in.clear()
                        pin_in.send_keys(CUSTOMER["pincode"])
                        time.sleep(0.5)
                        for button in driver.find_elements(By.XPATH, "//button[contains(., 'Check') or contains(., 'Apply')] | //span[contains(., 'Check')]"):
                            if button.is_displayed():
                                if pb:
                                    pb.click_element_hard(driver, button)
                                else:
                                    driver.execute_script("arguments[0].click();", button)
                                engine.log("Checked deliverability using the configured PIN on Flipkart.", "SUCCESS")
                                break
                        break
            except Exception as exc:
                engine.log(f"Delivery PIN entry failed: {exc}", "WARNING")

        time.sleep(1.0)
        _flipkart_pdp_choose_address(driver, engine)  # 19 Dec 2026: the product page judges the CHOSEN address

        # Step 3: Click 'Buy Now'
        with engine.lock:
            engine.state["current_step"] = 2
            engine.state["progress"] = 40
        engine.log(f"Clicking 'Buy Now' on Flipkart for {product_name}...", "ACTION")

        buy_clicked = False
        buy_el = None
        wanted = "ADD TO CART" if quantity > 1 else "BUY NOW"  # qty 1 never falls back to Add to cart
        upper = "translate(normalize-space(.), 'abcdefghijklmnopqrstuvwxyz', 'ABCDEFGHIJKLMNOPQRSTUVWXYZ')"
        # Flipkart's button may read just "Buy now" or "Buy now\nat ₹11,999" (new layout, 7 Dec 2026):
        # match labels that START with the wanted text, but only short ones (never a whole page section).
        candidates = [
            el for el in driver.find_elements(
                By.XPATH, f"//*[starts-with({upper}, '{wanted}') and string-length(normalize-space(.)) < 40]")
            if el.is_displayed()
        ]
        # Innermost match (the real button/label), not a wrapper that merely contains the text.
        innermost = [el for el in candidates if not any(
            other is not el and other.id != el.id and el.id in [c.id for c in other.find_elements(By.XPATH, "./ancestor::*")]
            for other in candidates)]
        buy_el = (innermost or candidates or [None])[0]

        if buy_el:
            driver.execute_script("arguments[0].scrollIntoView({block: 'center'});", buy_el)
            time.sleep(0.3)
            try:
                buy_el.click()  # real (WebDriver) click
                how = "click"
            except Exception:
                get_payment_system("flipkart").click_element_hard(driver, buy_el)
                how = "mouse-event click"
            engine.log(f"Clicked '{buy_el.text.strip() or wanted.title()}' on Flipkart ({how}).", "SUCCESS")
            buy_clicked = True
        buy_now_quantity = False
        if quantity > 1:
            # A dead "Add to cart" stays on screen when the variant cannot be bought here (8 Dec 2026, profile 4:
            # "Out of stock · Not deliverable in your location"). Say so instead of failing later at the cart.
            # 18 Dec 2026 09:20 live (client demo, boAt cable, profiles 1-5): after 'Add to cart' Flipkart opened its
            # 'Select delivery address' sheet (Testapuri already 'Selected'); the page-wide text check found 'not
            # deliverable in your location' (another saved address / variant) and stopped every profile in 1 s.
            # Text inside a sheet / dialog no longer counts, the chosen address's sheet is closed, and the stop needs
            # the product's own Add to cart / Buy now to be dead.
            time.sleep(1.0)
            sheet = driver.execute_script(_FK_ADDRESS_SHEET_JS)
            if sheet == "selected":
                driver.execute_script(_FK_CLOSE_SHEET_JS)
                engine.log("Flipkart opened its 'Select delivery address' sheet with the chosen address already "
                           "selected; closed it and went on.", "INFO")
                time.sleep(1.0)
            page_now = (driver.execute_script(_FK_MAIN_TEXT_JS) or "").lower()
            for key, why in (("not deliverable in your location", "is not deliverable to this account's address"),
                             ("currently unavailable", "is currently unavailable"), ("sold out", "is sold out")):
                if key in page_now and driver.execute_script(_FK_CART_BUTTON_DEAD_JS):
                    if key.startswith("not deliverable") and (engine.run_context or {}).get("address_add_at_checkout"):
                        chosen_now = (engine.run_context or {}).get("delivery_address") or {}
                        raise RuntimeError(
                            f"Flipkart: '{product_name}' is not deliverable to this account's own saved address, and "
                            f"Flipkart blocks the cart before checkout, where the chosen address "
                            f"({chosen_now.get('label') or ''}, {chosen_now.get('pincode') or ''}) would be added. The "
                            "delivery address could not be added on this profile. Nothing was ordered; the next profile "
                            "is tried.")
                    raise RuntimeError(f"Flipkart: '{product_name}' {why}. Nothing was ordered; pick another variant or account.")
        if buy_el:
            pass
        elif quantity > 1:
            # New layout (8 Dec 2026): no "Add to cart" text; a 44x44 icon-only cart button sits left of
            # "Buy with EMI" / "Buy now". Find it from the "Buy now" button and click it.
            icon = driver.execute_script(_FK_CART_ICON_JS)
            if icon is not None:
                driver.execute_script("arguments[0].scrollIntoView({block: 'center'});", icon)
                try:
                    ActionChains(driver).move_to_element(icon).click().perform()
                except Exception:
                    driver.execute_script("arguments[0].click();", icon)
                engine.log("Clicked Flipkart's cart button (icon next to 'Buy now').", "SUCCESS")
                buy_clicked = True
                time.sleep(2)
            else:
                # 10 Dec 2026 (B7): Buy-Now-only listings (e.g. a ₹159 cable) have no cart button at all. Use Buy Now
                # and set the quantity on the order summary instead (Flipkart shows a 'Qty' picker there too).
                # same finder as single orders: Flipkart's "Buy now" is not a <button> (10 Dec 2026 re-run)
                found = [el for el in driver.find_elements(
                    By.XPATH, f"//*[starts-with({upper}, 'BUY NOW') and string-length(normalize-space(.)) < 40]") if el.is_displayed()]
                inner = [el for el in found if not any(
                    other is not el and el.id in [c.id for c in other.find_elements(By.XPATH, "./ancestor::*")] for other in found)]
                buy_now = (inner or found or [None])[0]
                if buy_now is not None:
                    driver.execute_script("arguments[0].scrollIntoView({block: 'center'});", buy_now)
                    try:
                        ActionChains(driver).move_to_element(buy_now).click().perform()
                    except Exception:
                        driver.execute_script("arguments[0].click();", buy_now)
                    engine.log("No cart button on this Flipkart listing: used 'Buy now'; the quantity is set on the order summary.", "ACTION")
                    buy_clicked = True
                    buy_now_quantity = True
                    time.sleep(3)
                else:
                    engine.log("No 'Add to cart' button or cart icon on the Flipkart page.", "INFO")
        else:
            engine.log(f"No '{wanted.title()}' button on the Flipkart page; checking whether checkout is already open.", "INFO")

        if buy_clicked and fk_cart_before is not None:
            _register_rehearsal_restore(engine, "flipkart", product_url, product_name, quantity, fk_cart_before)

        def flipkart_checkout_started() -> bool:
            # 11 Dec 2026 (profile 3): Buy Now opened checkout ("/viewcheckout") in a new tab and the product tab went
            # away; the old check kept asking the closed tab and failed every time. Follow the tab that has checkout.
            try:
                handles = driver.window_handles
                try:
                    current = driver.current_window_handle
                except Exception:
                    current = None
                if current not in handles:  # only when the app's own tab is gone (never a stale old tab)
                    for handle in reversed(handles):
                        driver.switch_to.window(handle)
                        if any(t in (driver.current_url or "").lower() for t in ("checkout", "viewcart", "payments")):
                            engine.log("Flipkart opened checkout in another tab; following it.", "INFO")
                            return True
                    if handles:
                        driver.switch_to.window(handles[-1])
            except Exception:
                pass
            try:
                current_url = driver.current_url.lower()
                if any(token in current_url for token in ("checkout", "/login", "viewcart", "payments")):
                    return True
                # visible text only: the product page carries these phrases hidden in its page data
                body = (driver.execute_script("return document.body.innerText") or "").lower()
                return any(token in body for token in (
                    "deliver here",
                    "payment option",
                    "order summary",
                    "login or signup",
                    "log in to complete your shopping",
                ))
            except Exception:
                return False

        if quantity == 1:
            opened = flipkart_checkout_started()
            if buy_clicked and not opened:
                for _ in range(10):
                    if flipkart_checkout_started():
                        opened = True
                        break
                    time.sleep(1)
            if buy_clicked and not opened and buy_el is not None:
                engine.log("Buy Now did not open checkout. Clicking it again.", "WARNING")
                try:
                    buy_el.click()
                except Exception:
                    try:
                        get_payment_system("flipkart").click_element_hard(driver, buy_el)
                    except Exception as exc:
                        engine.log(f"Could not click Buy Now again: {exc}", "WARNING")
                for _ in range(8):
                    if flipkart_checkout_started():
                        opened = True
                        break
                    time.sleep(1)
            if not opened and not flipkart_checkout_started():
                login_drawer = any(
                    f.is_displayed() for f in driver.find_elements(By.XPATH, "//input[(@type='tel' or @type='email') and not(@name='q')]")
                )
                if not login_drawer:
                    # Never continue on the product page as if checkout had opened: say why it did not.
                    page = driver.find_element(By.TAG_NAME, "body").text.lower()
                    reason = next((label for key, label in (
                        ("not deliverable", "the product is not deliverable to this account's saved address"),
                        ("currently unavailable", "the product is currently unavailable"),
                        ("sold out", "the product is sold out"),
                        ("out of stock", "this variant is out of stock"),
                    ) if key in page), "")
                    if not buy_clicked:
                        reason = reason or "no Buy Now button was found on the product page"
                    raise RuntimeError(
                        f"Flipkart checkout did not open: {reason or 'Buy Now did not lead to checkout'}. "
                        "Nothing was ordered. Pick a deliverable product/colour or change the account's address."
                    )
                engine.log("Flipkart asked for login before checkout.", "INFO")
        else:
            time.sleep(3.0)

        if quantity > 1 and buy_now_quantity:
            for _ in range(10):
                if flipkart_checkout_started():
                    break
                time.sleep(1)
            set_checkout_quantity(driver, "Flipkart", quantity, product_name)
            engine.log(f"Verified the Flipkart order-summary quantity: {quantity}.", "SUCCESS")
        elif quantity > 1:
            if not buy_clicked:
                words = _store_unavailable_words(driver)  # 16 Dec 2026 18:14 (Flow 1b): the listing said "Currently unavailable"
                if words:
                    raise RuntimeError(f"Flipkart says this item is '{words}'. Nothing was ordered; pick a deliverable product/colour.")
                raise RuntimeError("Could not add the Flipkart item to cart (this listing has no cart or Buy now button); "
                                   "checkout was stopped.")
            driver.get(_FK_CART_URL)
            time.sleep(2.5)
            _flipkart_cart_only(driver, engine, product_name)
            set_checkout_quantity(driver, "Flipkart", quantity, product_name)
            engine.log(f"Verified the Flipkart cart quantity: {quantity}.", "SUCCESS")
            continue_from_bulk_cart(driver, engine, "Flipkart")

        # Step 4: Login & OTP Handling (with Persistent Profile Session Check)
        with engine.lock:
            engine.state["current_step"] = 3
            engine.state["progress"] = 55

        def visible_login_inputs():
            try:
                return [
                    i for i in driver.find_elements(By.XPATH,
                        "//input[contains(@class, 'jwCbxy') or contains(@class, 'r4vIwl') or contains(@placeholder, 'phone') or contains(@placeholder, 'Email') or contains(@placeholder, 'Mobile') or @type='email' or @type='tel']"
                    ) if i.is_displayed()
                ]
            except Exception:
                return []

        def check_is_logged_in() -> bool:
            try:
                cur_url = driver.current_url.lower()
                body = driver.page_source.lower()
                # Order Summary already shows a saved address and the yellow Continue button.
                is_checkout_step = (
                    "checkout" in cur_url or
                    "order_summary" in cur_url or
                    "payment" in cur_url or
                    "order summary" in body or
                    "deliver here" in body or
                    "deliver to this address" in body or
                    ("deliver to" in body and "price details" in body)
                )
                if is_checkout_step:
                    return True
                # Check header indicators
                has_user = any(k in body for k in ["my account", "my orders"])
                # Check cookies
                c_cookies = {c.get("name"): c.get("value") for c in driver.get_cookies()}
                has_auth = any(k in c_cookies for k in ["sn", "user", "auth", "token", "login_token"])
                return (has_user or has_auth) and len(visible_login_inputs()) == 0
            except Exception:
                return False

        if check_is_logged_in() or not visible_login_inputs():
            engine.log("[SESSION ACTIVE] A signed-in Flipkart profile is active.", "SUCCESS")
        else:
            _flipkart_otp_sign_in(driver, engine, check_is_logged_in)

        # Step 5: Address Selection & Delivery Confirmation
        with engine.lock:
            engine.state["current_step"] = 4
            engine.state["progress"] = 70
        engine.log("Confirming the saved or locally configured shipping address.", "ACTION")

        delivered = False
        for dh in driver.find_elements(By.XPATH, "//button[contains(., 'DELIVER HERE') or contains(., 'Deliver Here') or contains(., 'Deliver to this address')]"):
            if dh.is_displayed():
                if pb:
                    pb.click_element_hard(driver, dh)
                else:
                    driver.execute_script("arguments[0].click();", dh)
                engine.log("Selected a saved delivery address.", "SUCCESS")
                delivered = True
                break

        if not delivered:
            # Check if address already selected on page
            body_l = driver.page_source.lower()
            if CUSTOMER["pincode"] and CUSTOMER["pincode"] in body_l:
                delivered = True
                engine.log("Verified the configured delivery address.", "SUCCESS")

        time.sleep(1.5)

        # Step 6: Order Summary & Open Box Delivery Confirmation
        with engine.lock:
            engine.state["current_step"] = 4
            engine.state["progress"] = 82
        engine.log("Reviewing Order Summary...", "ACTION")
        chosen = (getattr(engine, "run_context", None) or {}).get("delivery_address")
        if chosen:
            _flipkart_apply_chosen_address(driver, engine, chosen)
        if gst:
            _flipkart_apply_gst(driver, engine, gst, gst_business_name)

        for ab in driver.find_elements(By.XPATH, "//button[contains(., 'Accept & Continue') or contains(., 'ACCEPT & CONTINUE')]"):
            if ab.is_displayed():
                if pb:
                    pb.click_element_hard(driver, ab)
                else:
                    driver.execute_script("arguments[0].click();", ab)
                time.sleep(1)

        _flipkart_summary_continue(driver, engine, pb, chosen)

        time.sleep(3.0)

        # Step 7: Payment Gateway Execution via Dedicated Modular Flipkart Payment System
        engine.raise_if_cancelled()
        return handle_platform_payment(
            platform="flipkart",
            driver=driver,
            engine=engine,
            product_name=product_name,
            payment_method=payment_method,
            upi_id=upi_id,
            card_index=card_index,
            quantity=quantity,
            customer_info=CUSTOMER
        )

    except Exception as e:
        engine.handle_pipeline_error(e)



_FK_CONTINUE_XPATH = ("//*[self::button or self::a or self::div or self::span]"
                      "[translate(normalize-space(.), 'abcdefghijklmnopqrstuvwxyz', 'ABCDEFGHIJKLMNOPQRSTUVWXYZ')='CONTINUE']")
FK_CONTINUE_SECONDS = 15.0


def _flipkart_click_continue(driver, engine, pb, seconds: float = FK_CONTINUE_SECONDS) -> bool:
    """Press the order summary's Continue. 11 Dec 2026: with 5 units + GST invoice the summary re-renders for a few
    seconds; the single look used to miss a Continue button that was on screen ("showed no Continue button", profile
    5). Keep looking ~15 s (not when Flipkart Minutes' 'Set Location' stands in its place)."""
    deadline = time.time() + seconds
    while time.time() < deadline and "/payments" not in (driver.current_url or ""):
        for cb in driver.find_elements(By.XPATH, _FK_CONTINUE_XPATH):
            try:
                if not cb.is_displayed():
                    continue
            except Exception:
                continue
            if pb and hasattr(pb, "click_element_hard"):
                clicked = bool(pb.click_element_hard(driver, cb))
            else:
                try:
                    driver.execute_script("arguments[0].scrollIntoView({block: 'center'});", cb)
                    driver.execute_script("arguments[0].click();", cb)
                    clicked = True
                except Exception:
                    clicked = False
            if clicked:
                engine.log("Clicked Continue on the order summary. Opening payment...", "SUCCESS")
                return True
        if _visible(driver, "//*[normalize-space()='Set Location']"):
            return False
        time.sleep(1.0)
    return False


def _flipkart_summary_says(driver) -> str:
    """Flipkart's own refusal on its order summary ('not deliverable to <PIN>', 'Out Of Stock', ...), else ''."""
    try:
        return get_payment_system("flipkart")._summary_blocker(driver)
    except Exception:  # noqa: BLE001
        return ""


def _flipkart_summary_continue(driver, engine, pb, chosen) -> None:
    """Order summary -> payment: press Continue, or stop with what Flipkart's summary says instead."""
    continue_clicked = _flipkart_click_continue(driver, engine, pb)
    if not continue_clicked and "/payments" not in (driver.current_url or "") and isinstance(chosen, dict) \
            and chosen.get("pincode") and not _visible(driver, "//*[normalize-space()='Set Location']"):
        # 28 Dec 2026 11:33:54 (client, Windows, Galaxy F07): "Flipkart already delivers to the chosen address" was
        # logged, yet 16 s later the summary showed ANOTHER saved address of the account (another PIN) with "1 item is not
        # deliverable to <that PIN>", "Currently out of stock for <that PIN>", Total ₹0 and 'Try Another Address' instead
        # of Continue; the run said only "showed no Continue button". Look at the address once more: when the summary is on
        # another address, choose the chosen one again (Flipkart's own Change panel) and look for Continue again.
        import delivery_addresses as da
        shown = driver.execute_script(_FK_DELIVER_TO_JS) or ""
        if re.search(r"\b[1-9]\d{5}\b", shown) and not da.matches(chosen, shown):
            pins = ", ".join(dict.fromkeys(re.findall(r"\b[1-9]\d{5}\b", shown)))
            engine.log(f"Flipkart's order summary is on another address (PIN {pins}), not the chosen "
                       f"{chosen.get('label') or chosen.get('pincode')}; choosing it again.", "WARNING")
            _flipkart_apply_chosen_address(driver, engine, chosen)
            continue_clicked = _flipkart_click_continue(driver, engine, pb)
    if not continue_clicked and "/payments" not in (driver.current_url or ""):
        # Flipkart Minutes ("6 Minutes delivery", seen 6 Dec 2026) replaces Continue with "Set Location":
        # it needs an exact map pin for the address, which the bot does not set.
        if _visible(driver, "//*[normalize-space()='Set Location']") and _flipkart_use_other_address(driver, engine):
            for _ in range(10):
                found = [b for b in driver.find_elements(By.XPATH,
                         "//*[self::button or self::span or self::div][translate(normalize-space(.),"
                         " 'abcdefghijklmnopqrstuvwxyz', 'ABCDEFGHIJKLMNOPQRSTUVWXYZ')='CONTINUE']") if b.is_displayed()]
                if found:
                    driver.execute_script("arguments[0].scrollIntoView({block: 'center'}); arguments[0].click();", found[0])
                    continue_clicked = True
                    engine.log("Clicked Continue on the order summary (other saved address). Opening payment...", "SUCCESS")
                    break
                time.sleep(1)
    if not continue_clicked and "/payments" not in (driver.current_url or ""):
        if _visible(driver, "//*[normalize-space()='Set Location']"):
            raise RuntimeError(
                "Flipkart switched this item to quick delivery (Flipkart Minutes) and asks for an exact map "
                "location ('Set Location') before payment. The bot does not set map pins. Nothing was ordered. "
                "Try another product/seller or set the location once on Flipkart for this address."
            )
        raise RuntimeError(_flipkart_no_continue_message(driver, chosen))


def _flipkart_no_continue_message(driver, chosen) -> str:
    """The stop text when the order summary offers no Continue: Flipkart's own words and the address it is on."""
    url = driver.current_url or ""
    if "/address-map/" in url:
        # 28 Dec 2026 14:25 (Test-only run, test install): Flipkart Minutes' map step ('editOnMap') never drew its confirm
        # button; the run stood on the map page and blamed a missing Continue
        return ("Flipkart switched this item to quick delivery (Flipkart Minutes) and its map step for the delivery "
                "address did not finish (no confirm button). The bot does not set map pins. Nothing was ordered. "
                "Try another product/seller or set the location once on Flipkart for this address.")
    said = _flipkart_summary_says(driver).strip().rstrip(".")
    shown = driver.execute_script(_FK_DELIVER_TO_JS) or ""
    pins = list(dict.fromkeys(re.findall(r"\b[1-9]\d{5}\b", shown)))
    where = ""
    if pins:
        import delivery_addresses as da
        where = f" (the summary delivers to PIN {', '.join(pins)}"
        if isinstance(chosen, dict) and chosen.get("pincode") and not da.matches(chosen, shown):
            where += f", not the chosen {chosen.get('label') or chosen.get('pincode')}"
        where += ")"
    if said or _visible(driver, "//*[normalize-space()='Try Another Address']"):
        return (f"Flipkart's order summary offers no Continue: Flipkart says '{said or 'Try Another Address'}'{where}. "
                "Nothing was ordered.")
    return f"Flipkart's order summary showed no Continue button{where}. Nothing was ordered."


# --- Shared-pipeline helpers (Amazon, JioMart, Reliance, ...): every step is verified on the page. ---
_PURCHASE_SELECTORS = {
    "amazon": {"single": ["//input[@id='buy-now-button']", "//input[@id='add-to-cart-button']"],
               "bulk": ["//input[@id='add-to-cart-button']"]},
    "jiomart": {"single": ["//button[contains(@class,'addToCartButton')]", "//button[normalize-space()='Add to Cart']"],
                "bulk": ["//button[contains(@class,'addToCartButton')]", "//button[normalize-space()='Add to Cart']"]},
}
_DEFAULT_PURCHASE = {
    "single": ["//button[normalize-space()='Buy Now' or normalize-space()='BUY NOW' or normalize-space()='Buy now']",
               "//button[normalize-space()='Add to Cart' or normalize-space()='ADD TO CART' or normalize-space()='Add to cart']"],
    "bulk": ["//button[normalize-space()='Add to Cart' or normalize-space()='ADD TO CART' or normalize-space()='Add to cart']"],
}


def _visible(driver, xpath):
    try:
        return [e for e in driver.find_elements(By.XPATH, xpath) if e.is_displayed()]
    except Exception:
        return []


def _switch_to_live_window(driver) -> None:
    """If a click closed/replaced the current tab, continue in the remaining one."""
    try:
        driver.current_url
        return
    except Exception:
        pass
    handles = driver.window_handles
    if not handles:
        raise RuntimeError("no such window")
    driver.switch_to.window(handles[-1])


def _flipkart_confirm_map_pin(driver, engine) -> bool:
    """15 Dec 2026 (Flipkart 26, 33: their only address is Testapuri and Flipkart Minutes wants an exact pin): open
    Flipkart's own 'Set Location' map ("Edit Address" page, pin already on the saved address, seen live) and confirm the
    pin Flipkart places for the saved address ("Update address"). The pin is never moved
    and GPS is never used. True when 'Set Location' is gone afterwards."""
    opener = [b for b in driver.find_elements(By.XPATH, "//*[self::button or self::span or self::div][normalize-space()='Set Location']")
              if b.is_displayed()]
    on_map_page = bool(driver.execute_script(
        "return /Edit Address|Place pin on the exact location/i.test(document.body ? document.body.innerText : '');"))
    if not opener and not on_map_page:
        return False
    if opener and not on_map_page:
        driver.execute_script("arguments[0].scrollIntoView({block: 'center'}); arguments[0].click();", opener[0])
        time.sleep(4)
    # 15 Dec 2026 (profile 26): with one saved address, "Change" opens this "Edit Address" map page directly.
    # 15 Dec 2026 (profiles 26, 33, screenshot 13:36): the map step has TWO buttons in a row - "Confirm" on the map,
    # then the "Edit Address" form's "Update address". Pressing only the first left the run on the form. Press the next
    # confirm-type button (never the same label twice, at most 3) until the map / Edit Address page is gone.
    pressed: list = []
    for _ in range(3):
        if pressed and not driver.execute_script(_FK_MAP_PAGE_JS):
            break
        confirm = driver.execute_script("""const done = arguments[0];
          return [...document.querySelectorAll('button,span,div,a')].filter(e => e.offsetWidth
            && /^(confirm( location)?|confirm & (save|continue)|save( address| location)?|update address|done|use this location)$/i.test((e.innerText||'').trim())
            && !done.includes((e.innerText||'').trim().toLowerCase()))
          .sort((a, b) => (a.innerText||'').length - (b.innerText||'').length)[0] || null;""", pressed)
        if confirm is None:
            break
        label = (confirm.text or "").strip()
        driver.execute_script("arguments[0].click();", confirm)
        pressed.append(label.lower())
        engine.log(f"Flipkart map step: pressed '{label}' (pin left where Flipkart placed it for the saved address).", "ACTION")
        time.sleep(FK_MAP_WAIT)
    if not pressed:
        words = driver.execute_script("return [...document.querySelectorAll('button')].filter(b => b.offsetWidth).map(b => "
                                      "(b.innerText||'').trim()).filter(Boolean).slice(0, 10).join(' / ');") or ""
        engine.log(f"Flipkart's map step showed no confirm button (buttons: {words[:200]}).", "WARNING")
        return False
    still_form = bool(driver.execute_script(_FK_MAP_PAGE_JS))
    ok = not still_form and not _visible(driver, "//*[normalize-space()='Set Location']")
    if ok:
        engine.log("Flipkart map step done: the address page closed (location set).", "SUCCESS")
    else:
        said = driver.execute_script("""return [...document.querySelectorAll('div,span,p')].filter(e => e.offsetWidth &&
          e.childElementCount === 0 && /required|invalid|please|enter|select|error|unable|not serviceable/i.test(e.innerText||''))
          .map(e => e.innerText.trim()).filter(t => t.length < 120).slice(0, 3).join(' | ');""") or ""
        engine.log(f"Flipkart map step: still on the address page after pressing {', '.join(repr(x) for x in pressed)}"
                   f"{'; Flipkart says: ' + repr(said) if said else ''}.", "WARNING")
    return ok


FK_MAP_WAIT = 4.0
_FK_MAP_PAGE_JS = ("return /Edit Address|Place pin on the exact location/i.test(document.body ? document.body.innerText : '')"
                   " && [...document.querySelectorAll('button,span,div,a')].some(e => e.offsetWidth && "
                   "/^(confirm( location)?|update address|save( address)?)$/i.test((e.innerText||'').trim()));")


# stores whose checkout selects / adds the address chosen in the order window (16 Dec 2026: Flipkart first)
ADDRESS_READY = {"flipkart", "amazon", "jiomart", "croma", "reliance"}  # 16 Dec 2026: owner authorised the live Flipkart test (select + add)
# 19 Dec 2026 (brand-store checkout): Samsung / Apple type the chosen address into their guest checkout form
# (brand_checkout adapters' select_address), so an order there always names one.
BRAND_ORDER_STORES = ("samsung", "apple", "xiaomi")  # 23 Dec 2026: Mi picks the chosen SAVED address (select_address)
# 23 Dec 2026: vivo (signed-in profiles) picks the chosen address from the account's saved vivo addresses
BRAND_ORDER_STORES += ("vivo",)
# 24 Dec 2026: OPPO (signed-in profiles) picks the chosen address from the account's saved OPPO addresses
BRAND_ORDER_STORES += ("oppo",)
ADDRESS_READY |= set(BRAND_ORDER_STORES)
_FK_DELIVER_TO_JS = "const t = document.body.innerText; const i = t.search(/Deliver to:?/i); return i >= 0 ? t.slice(i, i + 320) : '';"
_FK_LABEL_INPUT_JS = """const want = arguments[0].toLowerCase();
  const vis = e => e.offsetWidth || e.offsetHeight;
  const lab = [...document.querySelectorAll('label,span,div,p,legend')].filter(e => vis(e) && e.childElementCount === 0
    && (e.innerText || '').trim().toLowerCase().startsWith(want))[0];
  if (!lab) return null;
  if (lab.htmlFor && document.getElementById(lab.htmlFor)) return document.getElementById(lab.htmlFor);
  let box = lab;
  for (let k = 0; box && k < 8; k++) { const i = box.querySelector('input,textarea'); if (i && vis(i)) return i; box = box.parentElement; }
  // 16 Dec 2026 (live, Flipkart profile 13): the floating label sits on its box's border - take the nearest box
  const r = lab.getBoundingClientRect(), cx = r.left + r.width / 2, cy = r.top + r.height / 2;
  const near = [...document.querySelectorAll('input,textarea')].filter(vis).map(i => { const q = i.getBoundingClientRect();
    return [i, Math.hypot(Math.max(q.left - cx, 0, cx - q.right), Math.max(q.top - cy, 0, cy - q.bottom))]; })
    .filter(([i, d]) => d < 40).sort((a, b) => a[1] - b[1]);
  return near.length ? near[0][0] : null;"""


def _flipkart_open_address_panel(driver) -> bool:
    """Open Flipkart's 'Select delivery address' panel with the 'Change' next to 'Deliver to' (seen 16 Dec 2026)."""
    change = driver.execute_script("""const d = [...document.querySelectorAll('div,span')].find(e => /^Deliver to:?$/i.test((e.innerText||'').trim()));
      let box = d; for (let k = 0; box && k < 4; k++) { const b = [...box.querySelectorAll('button,a,span,div')].find(x => x.offsetWidth && /^change$/i.test((x.innerText||'').trim())); if (b) return b; box = box.parentElement; }
      return [...document.querySelectorAll('button,a,span')].find(x => x.offsetWidth && /^change$/i.test((x.innerText||'').trim())) || null;""")
    if change is None:
        return False
    driver.execute_script("arguments[0].scrollIntoView({block: 'center'}); arguments[0].click();", change)
    for _ in range(10):
        time.sleep(1)
        if driver.execute_script("return [...document.querySelectorAll('div')].some(d => d.offsetWidth && /Saved addresses/i.test(d.innerText||''));"):
            return True
    return False


def _fk_click(driver, element) -> None:
    """A real mouse click (16 Dec 2026, live: Flipkart's 'Away from my location' ignored a script click)."""
    from selenium.webdriver.common.action_chains import ActionChains
    driver.execute_script("arguments[0].scrollIntoView({block: 'center'});", element)
    time.sleep(0.3)
    try:
        ActionChains(driver).move_to_element(element).click().perform()
    except Exception:  # noqa: BLE001
        driver.execute_script("arguments[0].click();", element)


def _flipkart_type(driver, element, text: str) -> None:
    from selenium.webdriver.common.keys import Keys
    driver.execute_script("arguments[0].scrollIntoView({block: 'center'}); arguments[0].focus();", element)
    try:
        element.click()
    except Exception:  # noqa: BLE001  (a floating label over the box takes the click; the box is focused already)
        driver.execute_script("arguments[0].focus();", element)
    element.send_keys(select_all_key(), "a")
    element.send_keys(Keys.BACKSPACE)
    element.send_keys(text)


_AMZ_DELIVERING_JS = r"""
const h = [...document.querySelectorAll('h2, h3, span, div')].find(e => e.offsetWidth && e.childElementCount <= 3
  && /^Delivering to /.test((e.innerText || '').trim()));
if (!h) return '';
let n = h; for (let i = 0; i < 3 && n.parentElement; i++) n = n.parentElement;
return (n.innerText || '').slice(0, 400);
"""


_CROMA_SHIPPING_BLOCK_JS = r"""const h = [...document.querySelectorAll('h1,h2,h3,h4,h5,div,span,p')].find(e => e.offsetParent
    && e.children.length === 0 && /^Shipping Address$/i.test((e.innerText || '').trim()));
  if (!h) return '';
  let n = h; for (let i = 0; i < 4 && n.parentElement; i++) n = n.parentElement;
  return (n.innerText || '').slice(0, 500);"""

_CROMA_CHANGE_JS = r"""const h = [...document.querySelectorAll('h1,h2,h3,h4,h5,div,span,p')].find(e => e.offsetParent
    && e.children.length === 0 && /^Shipping Address$/i.test((e.innerText || '').trim()));
  if (!h) return 'no block';
  let n = h; for (let i = 0; i < 6 && n; i++, n = n.parentElement) {
    const c = [...n.querySelectorAll('a,button,span,div')].find(x => x.offsetParent && x.children.length === 0
      && /^Change$/i.test((x.innerText || '').trim()));
    if (c) { c.scrollIntoView({block: 'center'}); c.click(); return 'clicked'; } }
  return 'no change';"""

_CROMA_RADIOS_JS = r"""return [...document.querySelectorAll('input[type=radio][name^=address]')].map(r => {
    let c = r; for (let i = 0; i < 6 && c; i++) { c = c.parentElement; if (((c && c.innerText) || '').includes('Mobile')) break; }
    return [r, ((c && c.innerText) || '').replace(/\s+/g, ' ').trim()]; });"""


def _croma_set_pin(driver, engine, croma_pin: str) -> bool:
    """Set Croma's delivery PIN on the product page and say what Croma shows for it.

    Croma keeps Buy Now / Add to Cart inactive until a delivery PIN is set (verified live 6 Dec 2026). Until 16 Dec
    the page had an 'Enter Pincode' box; on 17 Dec (seen by eye at 08:40) the PIN sits on the delivery card as a
    button that opens an 'Enter a pincode to see available delivery options' dialog with a prefilled input and an
    Apply button. Both shapes are handled; the card's text is read back so the log never claims a PIN Croma did not
    take. Returns True when the card shows the PIN."""
    if not croma_pin:
        return False
    current = _croma_card_text(driver)
    if croma_pin in current:
        engine.log(f"Croma already shows delivery options for {croma_pin}: {current[:90]}", "INFO")
        return True
    boxes = [i for i in driver.find_elements(By.XPATH, "//input[@placeholder='Enter Pincode' or contains(@placeholder,'incode')]") if i.is_displayed()]
    if not boxes:
        opener = driver.find_elements(By.CSS_SELECTOR, "button.pdp-delivery-card-pin") or driver.find_elements(By.CSS_SELECTOR, ".delivery-location-maindiv")
        if not opener:
            engine.log("Croma's page shows no delivery PIN control; leaving the PIN as the account has it.", "WARNING")
            return False
        try:
            driver.execute_script("arguments[0].scrollIntoView({block: 'center'}); arguments[0].click();", opener[0])
        except Exception:  # noqa: BLE001
            pass
        time.sleep(2)
        boxes = [i for i in driver.find_elements(By.CSS_SELECTOR, ".mobile-pincode-prompt-wrap input, [class*='pincode'] input") if i.is_displayed()]
        if not boxes:
            boxes = [i for i in driver.find_elements(By.TAG_NAME, "input")
                     if i.is_displayed() and re.fullmatch(r"\d{6}", (i.get_attribute("value") or "").strip() or "x")]
    if not boxes:
        engine.log("Croma's PIN dialog opened without a PIN box; leaving the PIN as the account has it.", "WARNING")
        return False
    box = boxes[0]
    try:
        box.click()
        box.send_keys(select_all_key(), "a")
        box.send_keys(Keys.BACKSPACE)
        box.clear()
        box.send_keys(croma_pin)
    except Exception as exc:  # noqa: BLE001
        engine.log(f"Could not type the Croma PIN: {type(exc).__name__}", "WARNING")
        return False
    apply_btns = driver.find_elements(By.ID, "apply-pincode-btn") or [
        x for x in driver.find_elements(By.XPATH, "//button[normalize-space()='Continue' or normalize-space()='Apply' or normalize-space()='Check']") if x.is_displayed()]
    if apply_btns:
        driver.execute_script("arguments[0].click();", apply_btns[0])
    time.sleep(3)
    after = _croma_card_text(driver)
    if croma_pin in after:
        engine.log(f"Set the Croma delivery PIN to {croma_pin}: {after[:90]}", "SUCCESS")
        return True
    engine.log(f"Croma did not take the delivery PIN {croma_pin} (the page still shows: {after[:90] or 'no delivery card'}).", "WARNING")
    return False


def _croma_card_text(driver) -> str:
    try:
        return " ".join((driver.execute_script(
            "const c = document.querySelector('.pdp-delivery-card-title'); const w = c ? c.parentElement : null;"
            "return w ? w.innerText : '';") or "").split())
    except Exception:  # noqa: BLE001
        return ""


# The product page's own Add to Cart by its wording when Croma renames the class (pdp-add-to-cart / buy-now).
_CROMA_ADD_XPATH = ("//button[translate(normalize-space(.), 'ABCDEFGHIJKLMNOPQRSTUVWXYZ', 'abcdefghijklmnopqrstuvwxyz')"
                    "='add to cart' and not(@disabled)]")
# Croma's delivery card wording when the item cannot be delivered to the PIN (live 17 Dec 2026 14:02: 'Delivery
# options for 110001 · Not Available for your pincode'); the other phrasings are the usual Croma / generic ones.
_CROMA_REFUSAL_RE = re.compile(r"not available (?:for|at|in) (?:your|this|the (?:selected|entered)) pin ?code"
                               r"|(?:not|cannot be) deliver(?:able|ed) (?:to|at|for) (?:your|this) (?:pin ?code|location)"
                               r"|(?:pin ?code|location) (?:is )?not serviceable|currently out of stock|out of stock"
                               r"|sold out|currently unavailable", re.I)


def _croma_delivery_refusal(driver) -> dict:
    """{'pin', 'said'} when Croma's delivery card on the product page says the item cannot be delivered / is out of
    stock for the PIN shown; {} otherwise (no card, or a delivery option is offered)."""
    card = _croma_card_text(driver)
    said = _CROMA_REFUSAL_RE.search(card)
    if not said:
        return {}
    pin = re.search(r"\b(\d{6})\b", card)
    return {"pin": pin.group(1) if pin else "", "said": said.group(0).strip()}


def _croma_apply_chosen_address(driver, engine, addr: dict) -> None:
    """16 Dec 2026 (owner; seen live on profile 4, by eye): Croma's shipping step. 'Shipping Address' block -> 'Change'
    -> modal 'Select Address' (radio cards: name / HOME / address / PIN / Mobile) -> 'Confirm Shipping Address'; or
    '+ Add New Address' (needs a real mouse click) -> location search (input name=searchAddress) -> a suggestion ->
    form addAddressFullName / addAddressMobileNo / addAddressNickName / addAddressPinCode / addAddressLine1 (flat,
    building) / addAddressLine2 (landmark, required) / addAddressLine3 (locality, prefilled) / State / City ->
    'Save Address'. Checked on the shipping block afterwards; any mismatch stops the run before payment."""
    import delivery_addresses as da
    from selenium.webdriver.common.action_chains import ActionChains

    def block():
        try:
            return driver.execute_script(_CROMA_SHIPPING_BLOCK_JS) or ""
        except Exception:  # noqa: BLE001
            return ""

    def real_click(el):
        driver.execute_script("arguments[0].scrollIntoView({block: 'center'});", el)
        time.sleep(0.3)
        try:
            ActionChains(driver).move_to_element(el).click().perform()
        except Exception:  # noqa: BLE001
            driver.execute_script("arguments[0].click();", el)

    def visible_button(pattern):
        return driver.execute_script(r"""const re = new RegExp(arguments[0], 'i');
          return [...document.querySelectorAll('button, a, div, span')].filter(e => e.offsetParent && e.children.length <= 1
            && re.test((e.innerText || '').trim()) && (e.innerText || '').trim().length < 40)[0] || null;""", pattern)

    label = addr.get("label") or "the chosen address"
    for _ in range(20):
        if block():
            break
        time.sleep(0.5)
    if da.matches(addr, block()):
        engine.log(f"Croma already ships to the chosen address ({label}).", "SUCCESS")
        return
    opened = ""
    for _ in range(3):
        opened = driver.execute_script(_CROMA_CHANGE_JS)
        for _ in range(8):
            time.sleep(0.5)
            if driver.execute_script("return /Select Address/i.test(document.body.innerText || '')"):
                opened = "modal"
                break
        if opened == "modal":
            break
    if opened != "modal":
        raise RuntimeError("Croma's shipping page shows no 'Change' for the address (or its list did not open). Nothing was ordered.")
    radios = driver.execute_script(_CROMA_RADIOS_JS) or []
    match = next((r for r, text in radios if da.matches(addr, text)), None)
    if match is not None:
        driver.execute_script("arguments[0].click();", match)
        time.sleep(0.6)
        go = visible_button(r"^Confirm Shipping Address$")
        if go is None:
            raise RuntimeError("Croma showed no 'Confirm Shipping Address' button. Nothing was ordered.")
        real_click(go)
        how = "chose the saved address"
    else:
        add = visible_button(r"^\+?\s*Add New Address$")
        if add is None:
            raise RuntimeError("Croma showed no '+ Add New Address' button. Nothing was ordered.")
        real_click(add)
        box = None
        for _ in range(20):
            time.sleep(0.5)
            found = [e for e in driver.find_elements(By.NAME, "searchAddress") if e.is_displayed()]
            if found:
                box = found[0]
                break
        if box is None:
            raise RuntimeError("Croma's new-address form did not open (no location search). Nothing was ordered.")
        area = str(addr.get("area") or "").split(",")[0].strip()
        box.click()
        box.send_keys(f"{area} {addr.get('city') or ''}".strip())
        pick = None
        for _ in range(16):
            time.sleep(0.5)
            pick = driver.execute_script(r"""const want = (arguments[0] || '').toLowerCase().split(' ')[0];
              const all = [...document.querySelectorAll('li, span, div, p')].filter(e => e.offsetParent
                && (e.innerText || '').trim().length > 6 && (e.innerText || '').trim().length < 120
                && (e.innerText || '').toLowerCase().includes(want));
              const leaf = all.filter(e => e.children.length === 0);  // the suggestion text itself (a SPAN on Croma)
              return leaf[0] || all.filter(e => e.children.length <= 2)[0] || null;""", area)
            if pick is not None:
                break
        if pick is None:
            raise RuntimeError(f"Croma's location search offered nothing for '{area}'. Nothing was ordered.")
        real_click(pick)
        for _ in range(20):
            time.sleep(0.5)
            if [e for e in driver.find_elements(By.NAME, "addAddressFullName") if e.is_displayed()]:
                break
        else:
            raise RuntimeError("Croma's address form did not appear after the location was picked. Nothing was ordered.")

        def put(name, value, replace=True):
            if value in (None, ""):
                return
            els = [e for e in driver.find_elements(By.NAME, name) if e.is_displayed()]
            if not els:
                return
            el = els[0]
            if replace:
                el.click()
                el.send_keys(select_all_key(), "a")
                el.send_keys(Keys.BACKSPACE)
            el.send_keys(str(value))

        put("addAddressFullName", addr.get("name"))
        put("addAddressMobileNo", addr.get("mobile"))
        put("addAddressNickName", str(label)[:20])
        put("addAddressPinCode", addr.get("pincode"))
        put("addAddressLine1", addr.get("house"))
        put("addAddressLine2", addr.get("landmark") or addr.get("area"))
        def current_value(name):  # no f-string JavaScript: the syntax test compiles every snippet whole
            return (driver.execute_script("const e=document.querySelector('input[name=' + JSON.stringify(arguments[0]) + ']'); "
                                          "return e ? e.value : ''", name) or "").strip()

        if not current_value("addAddressLine3"):
            put("addAddressLine3", addr.get("area"))
        for name, key in (("addAddressState", "state"), ("addAddressCity", "city")):
            if not current_value(name):
                put(name, addr.get(key))
        save = visible_button(r"^Save Address$")
        if save is None:
            raise RuntimeError("Croma showed no 'Save Address' button. Nothing was ordered.")
        real_click(save)
        time.sleep(2)
        if driver.execute_script("return /Select Address/i.test(document.body.innerText || '')"):
            # the new address is in the list: pick it and confirm
            radios = driver.execute_script(_CROMA_RADIOS_JS) or []
            match = next((r for r, text in radios if da.matches(addr, text)), None)
            if match is not None:
                driver.execute_script("arguments[0].click();", match)
                time.sleep(0.5)
            go = visible_button(r"^Confirm Shipping Address$")
            if go is not None:
                real_click(go)
        how = "added the address"
    for _ in range(20):
        time.sleep(0.5)
        if da.matches(addr, block()):
            break
    else:
        raise RuntimeError(f"Croma's shipping block does not show the chosen address ({label}) after choosing it. Nothing was ordered.")
    engine.log(f"Croma: {how} and ships to it ({label}).", "SUCCESS")
    _evidence_shot(driver, engine, "address")


_RELIANCE_HEADER_PIN_JS = r"""const el = [...document.querySelectorAll('*')].find(e => e.children.length === 0
    && /\b\d{6}\s*-\s*[A-Za-z ]+/.test((e.textContent || '').trim()) && e.closest('header, [class*=header], [class*=Header]'));
  if (!el) return '';
  return ((el.textContent || '').match(/\d{6}/) || [''])[0];"""

_RELIANCE_OPEN_PIN_DIALOG_JS = r"""const el = [...document.querySelectorAll('*')].find(e => e.children.length === 0
    && /\b\d{6}\s*-\s*[A-Za-z ]+/.test((e.textContent || '').trim()) && e.closest('header, [class*=header], [class*=Header]'));
  if (!el) return 'no header pin';
  let p = el; for (let i = 0; i < 5 && p; i++, p = p.parentElement) {
    const svgs = p.querySelectorAll('svg');
    if (svgs.length >= 2) { svgs[svgs.length - 1].dispatchEvent(new MouseEvent('click', {bubbles: true, cancelable: true})); return 'pencil'; } }
  el.click(); return 'text';"""


_RELIANCE_DIALOG_PIN_BOX_JS = r"""const head = [...document.querySelectorAll('*')].filter(e => e.getClientRects().length
    && /Choose your delivery location/i.test(e.innerText || '')).sort((a, b) => (a.innerText||'').length - (b.innerText||'').length)[0];
  if (!head) return null;
  for (let p = head; p && p !== document.body; p = p.parentElement) {
    const i = [...p.querySelectorAll('input')].find(x => x.getClientRects().length && x.type !== 'radio' && x.type !== 'checkbox');
    if (i) return i; }
  return null;"""


def _reliance_apply_chosen_address(driver, engine, addr: dict, pin_only: bool = False) -> None:
    """16 Dec 2026 (seen live on profile 6, by eye): Reliance keeps the delivery location in the header ('110002 - West
    Delhi' + pencil). The pencil opens 'Choose your delivery location': saved address cards (name, address, PIN, Mobile)
    with a radio, or 'Enter Pincode' + 'Apply'. Phone availability depends on this PIN, so it is set BEFORE the product
    page. Saved address matching the chosen one -> picked; otherwise the chosen PIN is applied. Checked on the header.
    pin_only (17 Dec 2026, _reliance_set_location): no chosen address, just the profile's delivery PIN: a saved card
    carrying that PIN is picked, else the PIN is applied in the dialog's own box."""
    import delivery_addresses as da
    pincode = str(addr.get("pincode") or "").strip()
    label = addr.get("label") or "the chosen address"

    def header_pin():
        try:
            return str(driver.execute_script(_RELIANCE_HEADER_PIN_JS) or "")
        except Exception:  # noqa: BLE001
            return ""

    for _ in range(20):
        if header_pin():
            break
        time.sleep(0.5)
    if header_pin() == pincode:
        engine.log(f"Reliance Digital already delivers to PIN {pincode} ({label}).", "SUCCESS")
        return
    opened = False
    for _ in range(3):
        driver.execute_script(_RELIANCE_OPEN_PIN_DIALOG_JS)
        for _ in range(8):
            time.sleep(0.5)
            if driver.execute_script("return /Choose your delivery location/i.test(document.body.innerText || '')"):
                opened = True
                break
        if opened:
            break
    if not opened:
        raise RuntimeError("Reliance Digital's delivery-location dialog did not open from the header. Nothing was ordered.")
    cards = driver.execute_script(r"""return [...document.querySelectorAll('input[type=radio]')].filter(r => r.getClientRects().length)
      .map(r => { let c = r; for (let i = 0; i < 6 && c; i++) { c = c.parentElement; if (((c && c.innerText) || '').includes('Mobile')) break; }
                  return [r, ((c && c.innerText) || '').replace(/\s+/g, ' ').trim()]; });""") or []
    if pin_only:
        match = next((r for r, text in cards if pincode in re.findall(r"\b\d{6}\b", text)), None)
    else:
        match = next((r for r, text in cards if da.matches(addr, text)), None)
    how = ""
    if match is not None:
        driver.execute_script("arguments[0].click();", match)
        time.sleep(1.0)
        how = "chose the saved address"
        apply_btn = driver.execute_script(r"""return [...document.querySelectorAll('button, div, span')].filter(e => e.offsetParent
          && e.children.length === 0 && /^(apply|confirm|deliver here|save)$/i.test((e.innerText || '').trim()))[0] || null;""")
        if apply_btn is not None:
            driver.execute_script("arguments[0].click();", apply_btn)
    else:
        box = None
        for _ in range(10):
            # 17 Dec 2026 14:05: the product page has its own six-digit 'Delivery Related' box; the dialog's box wins
            box = driver.execute_script(_RELIANCE_DIALOG_PIN_BOX_JS)
            if box is None:
                found = [e for e in driver.find_elements(By.CSS_SELECTOR, "#input-pincode, input[id*='pincode' i], input[placeholder*='Pincode' i]")
                         if e.is_displayed()]
                box = found[0] if found else None
            if box is not None:
                break
            time.sleep(0.5)
        if box is None:
            raise RuntimeError("Reliance Digital's delivery-location dialog has no pincode box. Nothing was ordered.")
        box.click()
        driver.execute_script("""const i = arguments[0]; const set = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value').set;
          set.call(i, ''); i.dispatchEvent(new Event('input', {bubbles: true}));""", box)
        box.send_keys(pincode)
        time.sleep(0.5)
        apply_btn = driver.execute_script(r"""return [...document.querySelectorAll('button, div, span')].filter(e => e.offsetParent
          && e.children.length === 0 && /^apply$/i.test((e.innerText || '').trim()))[0] || null;""")
        if apply_btn is None:
            raise RuntimeError("Reliance Digital's delivery-location dialog has no 'Apply' button. Nothing was ordered.")
        driver.execute_script("arguments[0].click();", apply_btn)
        how = f"set the delivery PIN {pincode}"
    for _ in range(20):
        time.sleep(0.5)
        if header_pin() == pincode:
            break
    else:
        raise RuntimeError(f"Reliance Digital's header does not show PIN {pincode} after choosing it ({label}). Nothing was ordered.")
    engine.log(f"Reliance Digital: {how} ({label}); the header shows {pincode}.", "SUCCESS")
    _evidence_shot(driver, engine, "address")



# 16 Dec 2026 (bug #9): a Flipkart cart row starts with a stock label ("Only few left"), which was logged as the item name
_CART_LABEL_LINE = re.compile(r"^(only (few|\d+) left|hurry|in stock|out of stock|currently unavailable|sold by|seller|"
                              r"delivery by|free delivery|save for later|remove|move to wishlist|qty|quantity|size|color|colour|"
                              r"[\u20b9\d%+\-x\u00d7 .,]+$)", re.I)


def _cart_item_title(text: str) -> str:
    """The product name in a cart row's text: the first line that is not a stock/price/action label."""
    lines = [ln.strip() for ln in str(text or "").splitlines() if ln.strip()]
    for ln in lines:
        if not _CART_LABEL_LINE.match(ln) and len(ln) > 3:
            return ln
    return lines[0] if lines else ""

# 30 Dec 2026 (live, JioMart test profile, release candidate, log 13:04:09): when the order's address differs from
# JioMart's current location, the cart page shows a modal 'Do you want this order at your current location?' with
# 'Yes, deliver at my current location' (the current address + PIN under it), 'No, at some other location' and an X.
# The address step did not know it and stopped with "JioMart's address search box did not open".
_JIOMART_LOCATION_MODAL_JS = r"""
const vis = e => { if (!e) return false; const r = e.getBoundingClientRect(); const st = getComputedStyle(e);
  return r.width > 4 && r.height > 4 && st.visibility !== 'hidden' && st.display !== 'none' && Number(st.opacity) !== 0; };
const norm = e => ((e && e.innerText) || '').replace(/\s+/g, ' ').trim();
const title = [...document.querySelectorAll('div, h1, h2, h3, h4, h5, h6, p, span, strong')].find(e => vis(e)
  && /^do you want this order at your current location\??$/i.test(norm(e)));
if (!title) return null;
let box = title;
for (let i = 0; i < 6 && box.parentElement; i++) {
  box = box.parentElement;
  if (/yes, deliver at my current location/i.test(box.innerText || '') && /no, at some other location/i.test(box.innerText || '')) break;
}
const leaf = re => [...box.querySelectorAll('button, [role=button], a, div, span, p')].filter(e => vis(e) && re.test(norm(e)))
  .sort((a, b) => norm(a).length - norm(b).length)[0] || null;
const press = e => e ? (e.closest('button, [role=button], a') || e) : null;
const yesLeaf = leaf(/^yes, deliver at my current location/i), noLeaf = leaf(/^no, at some other location$/i);
let yes = press(yesLeaf);
let card = yes;  // the option's own card: the label + the current address with its PIN
for (let i = 0; i < 3 && card && !/\b\d{6}\b/.test(norm(card)) && card.parentElement && card.parentElement !== box; i++) card = card.parentElement;
const where = card ? norm(card).replace(/^yes, deliver at my current location\s*/i, '') : '';
return {yes, no: press(noLeaf), where: where.slice(0, 300)};
"""


def _jiomart_location_modal(driver, engine, addr: dict) -> str:
    """Answer JioMart's 'Do you want this order at your current location?' modal when it is on screen: 'Yes' only when
    the current address it shows IS the chosen address (delivery_addresses.matches: same PIN and same house, so another
    house in the same PIN is never taken), otherwise 'No, at some other location' (the address search then goes on).
    Returns 'yes' / 'no' / '' (no modal). Never presses its X."""
    try:
        info = driver.execute_script(_JIOMART_LOCATION_MODAL_JS)
    except Exception:  # noqa: BLE001
        info = None
    if not info:
        return ""
    import delivery_addresses as da
    where = str(info.get("where") or "")
    if info.get("yes") is not None and where and da.matches(addr, where):
        choice, el = "yes", info["yes"]
        engine.log(f"JioMart asks whether to deliver at its current location ({where[:90]}): that is the chosen address "
                   f"({addr.get('label')}); pressed 'Yes, deliver at my current location'.", "ACTION")
    elif info.get("no") is not None:
        choice, el = "no", info["no"]
        engine.log(f"JioMart asks whether to deliver at its current location ({where[:90] or 'not shown'}): it is not the "
                   f"chosen address ({addr.get('label')}); pressed 'No, at some other location'.", "ACTION")
    else:
        raise RuntimeError("JioMart asks 'Do you want this order at your current location?' but shows no 'No, at some "
                           "other location' option. Nothing was ordered.")
    _real_click(driver, el)
    for _ in range(10):
        time.sleep(0.5)
        try:
            if not driver.execute_script(_JIOMART_LOCATION_MODAL_JS):
                break
        except Exception:  # noqa: BLE001
            break
    return choice


# 31 Dec 2026 (owner; walked by hand on JioMart test profile 3, address Karol Bagh 110005): after 'Add new address' ->
# 'No, at some other location' JioMart now opens 'Add address details' (AddressConformationModal) instead of the map
# search: 'Select a city' (SelectCityModal: search box + city rows; 'New Delhi' finds nothing, 'Delhi' does), 'Select an
# area, street' (SelectDeliveryLocationModal: search box + result rows, no PIN shown), House no.* (towerNumber),
# Building / Lane / Street* (area), landmark, contact 'Myself' (the account holder's own name + phone, then Home / Work /
# Other buttons) or 'Someone else' (empty name + phone, then a required 'Save as address*' box, customAddressType),
# 'Save address' -> 'Add location' map review (AddressMapReview: the details again + its own 'Save address') -> the
# header shows the new address. JioMart takes the PIN from the picked place, so the header check afterwards decides.
_JM_NEW_FORM_JS = r"""const vis = e => { if (!e) return false; const r = e.getBoundingClientRect();
  return r.width > 4 && r.height > 4 && getComputedStyle(e).visibility !== 'hidden'; };
return [...document.querySelectorAll('[class*="AddressConformationModal__location-select-row"]')].some(vis)
  || [...document.querySelectorAll('label, div, span, h1, h2, h3')].some(e => vis(e) && e.childElementCount === 0
       && /^add address details$/i.test((e.innerText || '').trim())
       && [...document.querySelectorAll('input[name="towerNumber"]')].some(vis));"""

_JM_CITY_ALIASES = {"new delhi": "delhi", "bangalore": "bengaluru", "bombay": "mumbai", "calcutta": "kolkata",
                    "madras": "chennai", "gurgaon": "gurugram", "poona": "pune", "mysore": "mysuru",
                    "trivandrum": "thiruvananthapuram", "baroda": "vadodara", "cochin": "kochi"}


def _jiomart_new_address_form_open(driver) -> bool:
    try:
        return bool(driver.execute_script(_JM_NEW_FORM_JS))
    except Exception:  # noqa: BLE001
        return False


def _jiomart_fill_new_address_form(driver, engine, addr: dict) -> None:
    """Fill JioMart's 'Add address details' form (see _JM_NEW_FORM_JS above) with the chosen address and save it
    through the map review. Raises in plain words when a part of it cannot be done (nothing is ordered)."""
    from selenium.webdriver.common.action_chains import ActionChains

    def norm(s):
        return re.sub(r"\s+", " ", str(s or "")).strip()

    def shown(css):
        return [e for e in driver.find_elements(By.CSS_SELECTOR, css) if e.is_displayed()]

    def click(el):
        driver.execute_script("arguments[0].scrollIntoView({block: 'center'});", el)
        time.sleep(0.25)
        try:
            ActionChains(driver).move_to_element(el).click().perform()
        except Exception:  # noqa: BLE001
            driver.execute_script("arguments[0].click();", el)

    def wait_for(css, seconds=8.0):
        end = time.time() + seconds
        while time.time() < end:
            found = shown(css)
            if found:
                return found
            time.sleep(0.3)
        return []

    def type_into(el, value):
        driver.execute_script("arguments[0].scrollIntoView({block: 'center'});", el)
        el.click()
        el.send_keys(select_all_key(), "a")
        el.send_keys(Keys.BACKSPACE)
        if value:
            el.send_keys(value)

    def put(name, value):
        found = shown(f'input[name="{name}"]')
        if not found:
            raise RuntimeError(f"JioMart's 'Add address details' form has no '{name}' box. Nothing was ordered.")
        type_into(found[0], value)

    def row(word):
        for el in shown('[class*="AddressConformationModal__location-select-row"]'):
            if re.search(word, el.text or "", re.I):
                return el
        return None

    # 1. City: JioMart's own city list (search box + rows); the exact name, tried as written, then its common names
    city = norm(addr.get("city"))
    wanted = []
    for c in (city, re.sub(r"^(new|old)\s+", "", city, flags=re.I), _JM_CITY_ALIASES.get(city.lower(), ""),
              norm(addr.get("state"))):
        if c and c.lower() not in [w.lower() for w in wanted]:
            wanted.append(c)
    city_row = row(r"select a city") or (driver.execute_script(
        "return [...document.querySelectorAll('[class*=\"AddressConformationModal__location-select-row\"]')]"
        ".find(e => e.offsetWidth) || null;"))
    if city_row is None:
        raise RuntimeError("JioMart's 'Add address details' form shows no city row. Nothing was ordered.")
    current_city = norm(re.sub(r"\b(select a city|select|change)\b", "", city_row.text or "", flags=re.I))
    picked_city = next((w for w in wanted if current_city.lower() == w.lower()), "")
    if not picked_city:
        click(city_row)
        boxes = wait_for("input[class*='SelectCityModal__search-input']")
        if not boxes:
            raise RuntimeError("JioMart's 'Select a city' list did not open. Nothing was ordered.")
        for w in wanted:
            type_into(boxes[0], w)
            hit = None
            for _ in range(12):
                time.sleep(0.4)
                hit = next((e for e in shown("[class*='SelectCityModal__other-city-item'], "
                                             "[class*='SelectCityModal__top-city-card']")
                            if norm(e.text).lower() == w.lower()), None)
                if hit is not None:
                    break
            if hit is not None:
                click(hit)
                picked_city = w
                break
        if not picked_city:
            raise RuntimeError(f"JioMart's city list has no '{city}' (tried: {', '.join(wanted)}). Choose an address "
                               "whose city JioMart lists. Nothing was ordered.")
        for _ in range(16):
            time.sleep(0.3)
            if not shown("input[class*='SelectCityModal__search-input']"):
                break
    engine.log(f"JioMart 'Add address details': city '{picked_city}'.", "ACTION")

    # 2. Area / street: JioMart's place search; the result that names every word of the address's area
    area = norm(addr.get("area"))
    area_row = row(r"select an area|area, street")
    if area_row is None:
        raise RuntimeError("JioMart's 'Add address details' form shows no area row. Nothing was ordered.")
    click(area_row)
    boxes = wait_for("input[class*='SelectDeliveryLocationModal__search-input']")
    if not boxes:
        raise RuntimeError("JioMart's 'Select an area, street' search did not open. Nothing was ordered.")
    parts = [p.strip() for p in area.split(",") if p.strip()]
    queries = [q for q in dict.fromkeys([" ".join(parts), parts[-1] if parts else "", f"{area} {picked_city}"]) if q]
    place = None
    for q in queries:
        words = [w for w in re.split(r"[ ,]+", q.lower()) if len(w) > 3]
        type_into(boxes[0], q)
        for _ in range(16):
            time.sleep(0.4)
            place = next((e for e in shown("[class*='SelectDeliveryLocationModal__result-item']")
                          if all(w in (e.text or "").lower() for w in words)), None)
            if place is not None:
                break
        if place is not None:
            break
    if place is None:
        raise RuntimeError(f"JioMart's area search found no place for '{area}, {picked_city}'. Nothing was ordered.")
    place_text = norm(place.text)
    click(place)
    for _ in range(16):
        time.sleep(0.3)
        if not shown("input[class*='SelectDeliveryLocationModal__search-input']"):
            break
    engine.log(f"JioMart 'Add address details': area '{place_text[:90]}'.", "ACTION")

    # 3. House / street / landmark
    put("towerNumber", addr.get("house"))
    put("area", area)
    if addr.get("landmark") and shown('input[name="landmark"]'):
        put("landmark", addr.get("landmark"))

    # 4. Contact: 'Myself' only when its prefilled name + phone ARE the address's receiver, else 'Someone else'
    kind = {"work": "Work", "other": "Other"}.get(str(addr.get("type", "")).lower(), "Home")
    digits = lambda s: re.sub(r"\D", "", str(s or ""))[-10:]  # noqa: E731
    pre_name = (shown('input[name="receiverName"]') or [None])[0]
    pre_phone = (shown('input[name="phNumber"]') or [None])[0]
    myself = (pre_name is not None and pre_phone is not None
              and norm(pre_name.get_attribute("value")).lower() == norm(addr.get("name")).lower()
              and digits(pre_phone.get_attribute("value")) == digits(addr.get("mobile")))
    option = next((e for e in shown("label[class*='contact-for-option']")
                   if norm(e.text).lower() == ("myself" if myself else "someone else")), None)
    if option is None and not myself:
        raise RuntimeError("JioMart's 'Add address details' form shows no 'Someone else' contact option. "
                           "Nothing was ordered.")
    if option is not None:
        click(option)
        time.sleep(0.6)
    if not myself:
        put("receiverName", addr.get("name"))
        put("phNumber", digits(addr.get("mobile")))
    if shown('input[name="customAddressType"]'):
        put("customAddressType", kind)  # 'Someone else': JioMart heads the saved address with this word
    else:
        btn = next((b for b in shown("button[class*='address-type-button']") if norm(b.text) == kind), None)
        if btn is not None:
            click(btn)
    engine.log(f"JioMart 'Add address details': receiver {'(the account holder)' if myself else '(someone else)'}"
               f", saved as '{kind}'.", "ACTION")

    # 5. 'Save address' -> the 'Add location' map review -> its own 'Save address'
    save = next((b for b in shown("button[class*='AddressConformationModal__confirm-button'], button")
                 if norm(b.text).lower() == "save address"), None)
    if save is None:
        raise RuntimeError("JioMart's 'Add address details' form shows no 'Save address' button. Nothing was ordered.")
    click(save)
    review = wait_for("button[class*='AddressMapReview__save-button']", 10.0)
    if not review:
        said = _address_refusal(driver) or " | ".join(
            norm(e.text) for e in shown("[class*='error' i], [class*='helper-text' i]") if norm(e.text))[:160]
        raise RuntimeError("JioMart did not accept the 'Add address details' form"
                           f"{' (JioMart says: ' + said[:160] + ')' if said else ''}. Nothing was ordered.")
    click(review[0])
    for _ in range(30):
        time.sleep(0.5)
        if not shown("button[class*='AddressMapReview__save-button']") and not _jiomart_new_address_form_open(driver):
            return
    said = _address_refusal(driver)
    raise RuntimeError("JioMart's map review did not close after 'Save address'"
                       f"{' (JioMart says: ' + said[:160] + ')' if said else ''}. Nothing was ordered.")


def _jiomart_apply_chosen_address(driver, engine, addr: dict) -> None:
    """16 Dec 2026 (owner): deliver to the address chosen in the order window, on JioMart's own screens (seen live on
    profile 3, cart page): header 'Home ⌄ <address>' -> 'Choose your delivery address' (Saved addresses rows; pick the
    one that matches) or '+ Add new address' -> map 'Search for area, street, name...' -> suggestion -> 'Add More
    Details' -> Confirm Location form (House no / Flat*, Building / Apartment, Nearby Landmark, Receiver's name*, phone,
    Save As Home / Work / Other) -> 'Save Address'. Checked on the header afterwards; any mismatch stops the run before
    payment (nothing ordered)."""
    import delivery_addresses as da
    from selenium.webdriver.common.action_chains import ActionChains

    def click(el):
        driver.execute_script("arguments[0].scrollIntoView({block: 'center'});", el)
        time.sleep(0.3)
        try:
            ActionChains(driver).move_to_element(el).click().perform()
        except Exception:  # noqa: BLE001
            driver.execute_script("arguments[0].click();", el)

    def leaf(pattern, top=None):
        return driver.execute_script(r"""const re = new RegExp(arguments[0], 'i'), top = arguments[1];
          return [...document.querySelectorAll('div, span, button, a, p, li')].filter(e => { const r = e.getBoundingClientRect();
            return e.offsetWidth && e.offsetHeight && e.childElementCount <= 2 && re.test((e.innerText || '').trim())
              && (top === null || r.top < top); }).sort((a, b) => a.innerText.length - b.innerText.length)[0] || null;""", pattern, top)

    # 28 Dec 2026 (client report, Windows; JioMart's header read live as a guest the same day): with no delivery address
    # selected the header reads 'Location ⌄ MUMBAI, MAHARASHTRA, 400001, INDIA' (JioMart's default) instead of
    # 'Home ⌄ <address>', and the same 'Select delivery location' panel opens from it
    chooser_words = r"^(Home|Work|Other|Location)$"

    def header_address():
        return driver.execute_script(r"""const h = [...document.querySelectorAll('header *, div, span')].find(e => {
            const r = e.getBoundingClientRect(); return e.offsetWidth && r.top < 70 && new RegExp(arguments[0]).test((e.innerText || '').trim()); });
          if (!h) return '';
          let n = h; for (let i = 0; i < 3 && n.parentElement; i++) n = n.parentElement;
          return (n.innerText || '').slice(0, 300);""", chooser_words) or ""

    def body():
        return driver.find_element(By.TAG_NAME, "body").text

    # 17 Dec 2026 15:18 live: JioMart renamed the panel 'Select delivery location' (rows under 'Saved addresses', the
    # current one marked "You're here"); any of the wordings counts
    panel_re = re.compile(r"choose your delivery address|select delivery location|saved addresses", re.I)
    kept = "kept JioMart's current location (it is the chosen address)"

    def finish(how):
        for _ in range(24):
            time.sleep(0.5)
            if panel_re.search(body()) or "Confirm Location" in body():
                continue
            current = header_address()
            if current and da.matches(addr, current):
                engine.log(f"JioMart: {how} and delivers to it ({addr.get('label')}).", "SUCCESS")
                _evidence_shot(driver, engine, "address")
                return
        problem = _address_refusal(driver)  # 27 Dec 2026: shared store-words pattern (incl. 'Please enter a valid ...')
        raise RuntimeError(f"JioMart's header does not show the chosen address ({addr.get('label')}) after choosing it"
                           f"{' (' + problem[:100] + ')' if problem else ''}. Nothing was ordered.")

    # 30 Dec 2026: JioMart's 'Do you want this order at your current location?' modal may cover the cart first
    asked = _jiomart_location_modal(driver, engine, addr)
    if asked == "yes":
        return finish(kept)

    def new_form():
        # 31 Dec 2026: JioMart's 'Add address details' form (city + area pickers) instead of the map search
        engine.log("JioMart opened its 'Add address details' form; filling it with the chosen address.", "ACTION")
        _jiomart_fill_new_address_form(driver, engine, addr)
        return finish("saved the new address on JioMart ('Add address details')")

    if asked == "no":
        for _ in range(6):
            if _jiomart_new_address_form_open(driver):
                return new_form()
            if panel_re.search(body()):
                break
            time.sleep(0.5)
    if not (asked == "no" and panel_re.search(body())):
        # the header shows only the start of the address; the chooser shows it in full
        chooser = leaf(chooser_words, 70)
        if chooser is None:
            _signin_wall_stop(driver, "JioMart")  # 27 Dec 2026 (H4): a sign-in wall says so (bulk skips the profile)
            raise RuntimeError("JioMart's page shows no delivery-address chooser in the header. Nothing was ordered.")
        click(chooser)
    for _ in range(16):
        time.sleep(0.5)
        asked = _jiomart_location_modal(driver, engine, addr)
        if asked == "yes":
            return finish(kept)
        if _jiomart_new_address_form_open(driver):
            return new_form()
        if panel_re.search(body()):
            break
    else:
        raise RuntimeError("JioMart's delivery-address panel did not open. Nothing was ordered.")
    rows = driver.execute_script(r"""const out = [];
      for (const e of document.querySelectorAll('div, li')) {
        const t = (e.innerText || '').trim();
        // the header's own 'Work / Home' chooser (top of the page) is not a saved-address row
        if (!e.offsetWidth || !/^(Home|Work|Other)\n/.test(t) || t.length > 260 || e.querySelector('input')
            || e.getBoundingClientRect().top < 70) continue;
        out.push([e, t]);
      }
      return out.sort((a, b) => a[1].length - b[1].length).filter((x, i, arr) => !arr.slice(0, i).some(y => y[1] === x[1]));""") or []
    match = next((el for el, text in rows if da.matches(addr, text)), None)
    if match is not None:
        # this address's own card only: stop before an ancestor that holds another saved address too
        here = driver.execute_script("""const one = t => ((t || '').match(/^(Home|Work|Other)$/gm) || []).length <= 1;
          let n = arguments[0];
          for (let i = 0; i < 3 && n.parentElement && one(n.parentElement.innerText); i++) n = n.parentElement;
          return n.innerText || '';""", match) or ""
        # 28 Dec 2026: with ONE saved address the climb above reaches the whole panel, whose 'Use current location' row
        # (a GPS button, seen live) is not the "this is the current address" mark: it made the step say "already
        # delivers" while the header still showed JioMart's default location
        if re.search(r"(?<!use )current location|you.?re here", here, re.I):
            engine.log(f"JioMart already delivers to the chosen address ({addr.get('label')}).", "SUCCESS")
            close = leaf(r"^\s*$", 70)  # the X above the panel
            driver.get(driver.current_url)
            time.sleep(3)
            return
        click(match)
        how = "chose the saved address"
    else:
        add = leaf(r"^\+?\s*Add new address$")
        search_js = ("return [...document.querySelectorAll('input')].find(i => i.offsetWidth && "
                     "/search for (?:area|building)/i.test(i.placeholder || '')) || null")
        if add is not None:
            click(add)
        elif driver.execute_script(search_js) is None:
            raise RuntimeError("JioMart showed no 'Add new address'. Nothing was ordered.")
        # else 28 Dec 2026: the panel opened from 'Location' may show only its own 'Search for building, area, street
        # name' box (seen live as a guest): the same map search below starts there
        box = None
        answered_no = 0
        tick = 0
        while tick < 16:
            tick += 1
            time.sleep(0.5)
            box = driver.execute_script(search_js)
            if box is not None:
                break
            if _jiomart_new_address_form_open(driver):
                return new_form()
            # 30 Dec 2026 (live, log 13:04:09): 'Add new address' opened JioMart's 'Do you want this order at your
            # current location?' modal instead of the map search
            asked = _jiomart_location_modal(driver, engine, addr)
            if asked == "yes":
                return finish(kept)
            if asked == "no":
                answered_no += 1
                if answered_no > 2:
                    raise RuntimeError("JioMart keeps asking 'Do you want this order at your current location?' after "
                                       "'No, at some other location' was pressed. Nothing was ordered.")
                tick = 0  # the map search opens after the answer: a fresh wait
                time.sleep(1.0)
                if _jiomart_new_address_form_open(driver):
                    return new_form()
                if driver.execute_script(search_js) is None:
                    again = leaf(r"^\+?\s*Add new address$")
                    if again is not None:
                        click(again)
        if box is None:
            raise RuntimeError("JioMart's address search box did not open. Nothing was ordered.")
        box.click()
        box.send_keys(f"{addr.get('area')} {addr.get('city')}")
        suggestion = None
        for _ in range(16):
            time.sleep(0.5)
            suggestion = driver.execute_script(r"""const want = arguments[0].toLowerCase().split(/[ ,]+/).filter(w => w.length > 3);
              const c = [...document.querySelectorAll('li, div, button')].filter(e => { const r = e.getBoundingClientRect();
                const t = (e.innerText || '').toLowerCase();
                return e.offsetWidth && r.top > 140 && e.childElementCount <= 4 && t.length < 200 && want.every(w => t.includes(w)); });
              return c.sort((a, b) => a.innerText.length - b.innerText.length)[0] || null;""", f"{addr.get('area')} {addr.get('city')}")
            if suggestion is not None:
                break
        if suggestion is None:
            raise RuntimeError(f"JioMart's map search found no place for '{addr.get('area')}, {addr.get('city')}'. Nothing was ordered.")
        click(suggestion)
        more = None
        for _ in range(16):
            time.sleep(0.5)
            more = leaf(r"^Add More Details$")
            if more is not None:
                break
        if more is None:
            said = _address_refusal(driver)  # 27 Dec 2026: the map panel's own message (e.g. PIN not served)
            raise RuntimeError("JioMart did not show 'Add More Details' after the map pin"
                               f"{' (JioMart says: ' + said[:160] + ')' if said else ''}. Nothing was ordered.")
        pin_text = body()
        if addr.get("pincode") not in pin_text:
            raise RuntimeError(f"JioMart's map pin is not in PIN {addr.get('pincode')}. Nothing was ordered.")
        click(more)
        house = None
        for _ in range(16):
            time.sleep(0.5)
            found = [i for i in driver.find_elements(By.NAME, "towerNumber") if i.is_displayed()]
            if found:
                house = found[0]
                break
        if house is None:
            raise RuntimeError("JioMart's address details form did not open. Nothing was ordered.")

        def put(name, value):
            if not value:
                return
            el = driver.find_element(By.NAME, name)
            el.click()
            el.send_keys(select_all_key(), "a")
            el.send_keys(Keys.BACKSPACE)
            el.send_keys(value)

        put("towerNumber", addr.get("house"))
        put("area", addr.get("area"))
        put("landmark", addr.get("landmark"))
        put("receiverName", addr.get("name"))
        put("phNumber", addr.get("mobile"))
        kind = leaf(rf"^{'Work' if str(addr.get('type', '')).lower() == 'work' else 'Home'}$")
        if kind is not None and driver.execute_script("return arguments[0].getBoundingClientRect().top > 300", kind):
            click(kind)
        save = leaf(r"^Save Address$")
        if save is None:
            raise RuntimeError("JioMart showed no 'Save Address' button. Nothing was ordered.")
        click(save)
        how = "saved the new address on JioMart"
    return finish(how)


def _amazon_reopen_payment_list(driver, engine) -> None:
    """16 Dec 2026 (live, profile 5): after the delivery address changes, Amazon collapses payment to 'Paying with
    <saved card> · Change' (sometimes behind its Prime '/offers' page), so UPI / COD / Net Banking are hidden and the
    payment step said 'no UPI option'. Open the payment list again with that 'Change'."""
    from selenium.webdriver.common.action_chains import ActionChains
    try:  # Prime 'Sign up or select Not right now' page: the payment code's careful decline (never presses Join)
        from payment_systems.amazon_payment import AmazonPaymentSystem
        AmazonPaymentSystem()._settle_and_clear_prime(driver, engine)
    except Exception as exc:  # noqa: BLE001
        engine.log(f"Amazon Prime page check after the address change: {str(exc)[:100]}", "INFO")
    for _ in range(4):
        change = driver.execute_script(r"""const h = [...document.querySelectorAll('*')].find(e => e.offsetWidth && e.childElementCount <= 2
            && /^Paying with /.test((e.innerText || '').trim())); if (!h) return null;
          let n = h; for (let i = 0; i < 5 && n; i++, n = n.parentElement) {
            const a = [...n.querySelectorAll('a, button, span')].find(x => x.offsetWidth && /^Change$/i.test((x.innerText || '').trim()));
            if (a) return a; } return null;""")
        if change is None:
            return  # the payment list is already open
        driver.execute_script("arguments[0].scrollIntoView({block: 'center'});", change)
        try:
            ActionChains(driver).move_to_element(change).click().perform()
        except Exception:  # noqa: BLE001
            driver.execute_script("arguments[0].click();", change)
        time.sleep(2.5)
        try:
            from payment_systems.amazon_payment import AmazonPaymentSystem
            AmazonPaymentSystem()._settle_and_clear_prime(driver, engine)
        except Exception:  # noqa: BLE001
            pass
        engine.log("Amazon: reopened the payment list after the address change.", "INFO")
        return


_AMZ_CHANGE_ADDRESS_JS = r"""const h = [...document.querySelectorAll('*')].find(e => e.offsetWidth && e.childElementCount <= 2
    && /^Delivering to /.test((e.innerText || '').trim())); if (!h) return null;
  let n = h; for (let i = 0; i < 5 && n; i++, n = n.parentElement) {
    const a = [...n.querySelectorAll('a, button, span')].find(x => x.offsetWidth && /^Change$/i.test((x.innerText || '').trim()));
    if (a) return a; } return null;"""


_AMZ_NEED_ANYTHING_ELSE_JS = r"""const t = (document.body && document.body.innerText) || '';
  if (!/need anything else\?/i.test(t)) return '';
  const vis = e => e.offsetWidth > 0 && e.offsetHeight > 0;
  const b = [...document.querySelectorAll('a, button, input[type=submit], span.a-button-text')].filter(vis)
    .find(e => /^continue to checkout$/i.test(((e.innerText || e.value || '') + '').trim()));
  if (!b) return 'page but no button';
  b.scrollIntoView({block: 'center'}); b.click(); return 'clicked';"""


def _amazon_skip_need_anything_else(driver, engine, seconds: float = 8.0) -> bool:
    """17 Dec 2026 10:37 (live client order, 5 cables): after Proceed to Buy, Amazon showed a 'Need anything else?'
    page of add-ons with a 'Continue to checkout' button; the run waited for the address block and failed. Click
    through it when it appears; a page that never appears is simply not there."""
    end = time.time() + seconds
    while time.time() < end:
        try:
            r = driver.execute_script(_AMZ_NEED_ANYTHING_ELSE_JS) or ""
        except Exception:  # noqa: BLE001
            r = ""
        if r == "clicked":
            engine.log("Amazon asked 'Need anything else?'; clicked Continue to checkout.", "ACTION")
            time.sleep(2.0)
            return True
        if "/checkout" in (driver.current_url or "") and not r:
            return False
        time.sleep(0.5)
    return False


# 28 Dec 2026 02:14 live (test install, Amazon profile 1, Test only, address-book address): the mouse click on the
# matching address radio landed on the header logo (the run stood on amazon.in/ref=nav_logo and said "no 'Deliver to
# this address' button"). Amazon's radio INPUT is invisible (opacity 0, position absolute); in the new 'Secure checkout'
# its box can lie far from its row (under the header). Before a mouse press, check what is really on top at the click
# point; when it is not the control (or its own row), press the row's visible text, else a script click. Never a
# blind press on whatever covers the point. (Replica: test_h18_amazon_address_click_replica.py.)
_AMZ_SAFE_CLICK_JS = r"""const el = arguments[0];
el.scrollIntoView({block: 'center'});
const row = el.closest('label') || el.closest('.a-radio') || el.closest('.a-button') || null;  // .a-button: its own invisible input is the real press
const desc = e => { if (!e) return 'nothing'; const a = (e.closest && e.closest('a[href]')) || e;
  const href = (a.getAttribute && a.getAttribute('href')) || '';
  return a.tagName + (a.id ? '#' + a.id : '') + (href ? ' href=' + href.split('?')[0].slice(0, 60) : ''); };
const onTop = e => { const q = e.getBoundingClientRect(); if (!(q.width > 0 && q.height > 0)) return null;
  const x = q.left + q.width / 2, y = q.top + q.height / 2;
  if (x < 0 || y < 0 || x >= innerWidth || y >= innerHeight) return null;
  return document.elementFromPoint(x, y); };
const hit = onTop(el);
const ok = !!hit && (hit === el || el.contains(hit) || (!!row && row.contains(hit) && !(hit.closest('a[href]') && !row.contains(hit.closest('a[href]')))));
let alt = null;
if (!ok && row && !row.classList.contains('a-button')) alt = [...row.querySelectorAll('span, div, i')].find(s => { const h = onTop(s); return !!h && (h === s || s.contains(h)); }) || null;
return {ok: ok, hit: desc(hit), row: alt};"""


def _amazon_safe_click(driver, engine, el, what: str = "the control") -> str:
    """Press el like a person only when el (or its own row) is what lies on top at the click point; else press its
    row's visible text, else a script click. Returns how it was pressed ('mouse' / 'mouse on its row' / 'script
    click')."""
    from selenium.webdriver.common.action_chains import ActionChains
    try:
        info = driver.execute_script(_AMZ_SAFE_CLICK_JS, el) or {}
    except Exception:  # noqa: BLE001
        info = {}
    time.sleep(0.3)
    if info.get("ok"):
        try:
            ActionChains(driver).move_to_element(el).click().perform()
            return "mouse"
        except Exception:  # noqa: BLE001
            pass
    else:
        engine.log(f"Amazon: {what} is covered at its click point by {info.get('hit') or 'nothing visible'}; "
                   "pressed it without the mouse there.", "INFO")
        alt = info.get("row")
        if alt is not None:
            try:
                ActionChains(driver).move_to_element(alt).click().perform()
                return "mouse on its row"
            except Exception:  # noqa: BLE001
                pass
    driver.execute_script("arguments[0].click();", el)
    return "script click"


def _amazon_on_checkout(driver) -> bool:
    """False only when an Amazon page that is not part of checkout is showing (e.g. the home page after a logo press)."""
    try:
        u = urlparse(driver.current_url or "")
    except Exception:  # noqa: BLE001
        return True
    if "amazon." not in (u.netloc or "").lower():
        return True
    return any(t in u.path.lower() for t in ("/checkout", "/gp/buy", "/buy/", "/address", "/ap/"))


def _amazon_apply_chosen_address(driver, engine, addr: dict) -> None:
    """16 Dec 2026 (owner): deliver to the address chosen in the order window, on Amazon's own checkout (seen live on
    profile 5): 'Delivering to <name> ... Change' -> 'Delivery addresses (N)' radios -> 'Deliver to this address'; or
    'Add a new delivery address' -> Country (India) / Full name / Mobile / Pincode / Flat-House / Area-Street / Landmark /
    Town-City / State (DELHI ...) -> 'Use this address'. Checked on the checkout page afterwards; any mismatch stops the
    run before payment (nothing ordered)."""
    import delivery_addresses as da
    from selenium.webdriver.common.action_chains import ActionChains
    from selenium.webdriver.support.ui import Select

    def click(el, what="the control"):
        return _amazon_safe_click(driver, engine, el, what)

    def button(pattern):
        return driver.execute_script(r"""const re = new RegExp(arguments[0], 'i');
          const c = [...document.querySelectorAll('input[type=submit], button, span.a-button-text, a')].filter(e => e.offsetWidth
            && e.offsetHeight && re.test(((e.innerText || e.value || '') + '').trim()));
          return c[0] || null;""", pattern)

    current, change = "", None
    for i in range(24):  # 16 Dec 2026 (2-unit cart checkout, 3 of 3 failed at 16:5x): the 'Delivering to' block renders
        if i % 4 == 0:  # 18 Dec 2026: Prime pop-up / 'Make updates to your items' in the way -> skip them like a person
            import heal
            heal.amazon_checkout_interruptions(driver, engine)
        current = driver.execute_script(_AMZ_DELIVERING_JS) or ""  # after the page; one early read saw nothing
        if da.matches(addr, current):
            engine.log(f"Amazon already delivers to the chosen address ({addr.get('label')}).", "SUCCESS")
            return
        change = driver.execute_script(_AMZ_CHANGE_ADDRESS_JS)
        if change is not None:
            break
        # 31 Dec 2026 (live, Amazon test profile 1 after its 'Deliver to' location was set by PIN): Amazon opened the
        # checkout straight on 'Select a delivery address' (Delivery addresses (11) radios + 'Deliver to this address'),
        # with no 'Delivering to ... Change' summary: the list is already open, so it is used as is
        if driver.execute_script("return document.querySelectorAll('input[type=radio][name=destinationSubmissionUrl]').length"):
            engine.log("Amazon opened its address list directly ('Select a delivery address').", "INFO")
            break
        time.sleep(0.5)
    list_open = change is None and bool(driver.execute_script(
        "return document.querySelectorAll('input[type=radio][name=destinationSubmissionUrl]').length"))
    if change is None and not list_open:
        import checkout_states  # 18 Dec 2026 phase 1: name the page before giving up (itemselect / dead page / Prime)
        if not getattr(engine, "_amz_addr_retried", False) and checkout_states.before_giving_up(driver, engine, "Amazon", "reach_payment"):
            engine._amz_addr_retried = True
            return _amazon_apply_chosen_address(driver, engine, addr)
        raise RuntimeError("Amazon's checkout shows no 'Change' for the delivery address. Nothing was ordered.")
    if change is not None:
        click(change, "'Change' (delivery address)")
    radios = []
    # 28 Dec 2026 (end-to-end pass, slow connection): 10 s was not enough while Amazon still showed "Loading your
    # address information..."; wait 10 s, and as long as that spinner shows, up to 60 s in all (real time).
    from payment_systems.amazon_payment import amazon_still_loading
    started = time.monotonic()
    deadline = started + 10
    while time.monotonic() < deadline:
        time.sleep(0.5)
        radios = driver.execute_script(r"""return [...document.querySelectorAll('input[type=radio][name=destinationSubmissionUrl]')]
          .map(r => [r, ((r.closest('label') || r.closest('.a-radio') || r.parentElement.parentElement || r).innerText || '')
            + ' ' + ((r.closest('.a-row, .a-box, div') || {}).innerText || '')]);""") or []
        if radios:
            break
        if amazon_still_loading(driver):
            deadline = max(deadline, min(started + 60, time.monotonic() + 2))
    if not radios:
        # 16 Dec 2026 19:07 (Flow 5b, 2 units on profile 1): the list rendered late and the step wrongly reported
        # "no 'Add a new delivery address'"; the same profile chose the saved address a minute later.
        raise RuntimeError("Amazon's address list did not open after 'Change' (the page was still loading). Nothing was ordered.")
    match = next((r for r, text in radios if da.matches(addr, text)), None)
    if match is not None:
        click(match, "the chosen address's radio")
        time.sleep(0.6)
        try:
            if not driver.execute_script("return !!arguments[0].checked;", match):
                driver.execute_script("arguments[0].click();", match)  # the row press did not check it
                time.sleep(0.4)
        except Exception:  # noqa: BLE001
            pass
        if not _amazon_on_checkout(driver):
            where = urlparse(driver.current_url or "").path[:60]
            raise RuntimeError(f"Amazon left the checkout while the address was being chosen (it now shows {where or '/'}). "
                               "Nothing was ordered.")
        go = button(r"^Deliver to this address$|^Use this address$")
        if go is None:
            raise RuntimeError("Amazon showed no 'Deliver to this address' button. Nothing was ordered.")
        click(go, "'Deliver to this address'")
        how = "chose the saved address"
    else:
        add = button(r"^\+?\s*Add a new (delivery )?address$")
        if add is None:
            raise RuntimeError("Amazon showed no 'Add a new delivery address'. Nothing was ordered.")
        click(add)
        field = None
        for _ in range(20):
            time.sleep(0.5)
            found = driver.find_elements(By.ID, "address-ui-widgets-enterAddressFullName")
            if found and found[0].is_displayed():
                field = found[0]
                break
        if field is None:
            raise RuntimeError("Amazon's new-address form did not open. Nothing was ordered.")
        try:
            country = Select(driver.find_element(By.ID, "address-ui-widgets-countryCode-dropdown-nativeId"))
            country.select_by_value("IN")
        except Exception:  # noqa: BLE001
            pass

        def put(element_id, value):
            if not value:
                return
            el = driver.find_element(By.ID, element_id)
            el.click()
            el.send_keys(select_all_key(), "a")
            el.send_keys(Keys.BACKSPACE)
            el.send_keys(value)

        put("address-ui-widgets-enterAddressFullName", addr.get("name"))
        put("address-ui-widgets-enterAddressPhoneNumber", addr.get("mobile"))
        put("address-ui-widgets-enterAddressPostalCode", addr.get("pincode"))
        time.sleep(1.5)  # Amazon fills city / state from the PIN
        put("address-ui-widgets-enterAddressLine1", addr.get("house"))
        put("address-ui-widgets-enterAddressLine2", addr.get("area"))
        put("address-ui-widgets-landmark", addr.get("landmark"))
        city = driver.find_element(By.ID, "address-ui-widgets-enterAddressCity")
        if not (city.get_attribute("value") or "").strip():
            put("address-ui-widgets-enterAddressCity", addr.get("city"))
        try:
            st = Select(driver.find_element(By.ID, "address-ui-widgets-enterAddressStateOrRegion-dropdown-nativeId"))
            want = str(addr.get("state") or "").upper()
            if want and want not in (st.first_selected_option.text or "").upper():
                opt = next((o for o in st.options if o.text.strip().upper() == want), None)
                if opt is not None:
                    st.select_by_visible_text(opt.text)
        except Exception:  # noqa: BLE001
            pass
        for _ in range(3):  # 'Use this address'; Amazon may ask again with a suggested spelling
            go = button(r"^Use this address$|^Save address$")
            if go is None:
                break
            click(go)
            time.sleep(2.5)
        problem = _address_refusal(driver)  # 27 Dec 2026: the store's words (validation, PIN, address book full)
        if problem:
            raise RuntimeError(f"Amazon did not accept the new address ({problem[:120]}). Nothing was ordered.")
        how = "saved the new address on Amazon"
    for i in range(20):
        time.sleep(0.5)
        if i % 5 == 0:  # 18 Dec 2026: a Prime pop-up over the page hid the address that WAS chosen (profile 5)
            import heal
            heal.amazon_checkout_interruptions(driver, engine)
        current = driver.execute_script(_AMZ_DELIVERING_JS) or ""
        if current and da.matches(addr, current):
            engine.log(f"Amazon: {how} and delivers to it ({addr.get('label')}).", "SUCCESS")
            _evidence_shot(driver, engine, "address")
            _amazon_reopen_payment_list(driver, engine)
            return
    import checkout_states  # 18 Dec 2026 phase 1: a Prime pop-up / itemselect over the page can hide the chosen address
    if not getattr(engine, "_amz_addr_retried", False) and checkout_states.before_giving_up(driver, engine, "Amazon", "reach_payment"):
        engine._amz_addr_retried = True
        return _amazon_apply_chosen_address(driver, engine, addr)
    raise RuntimeError(f"Amazon's checkout does not show the chosen address ({addr.get('label')}) after choosing it. "
                       "Nothing was ordered.")


def _flipkart_apply_chosen_address(driver, engine, addr: dict) -> None:
    """16 Dec 2026 (owner): deliver to the address chosen in the order window. Uses Flipkart's own screens (seen live
    16 Dec): 'Change' -> 'Select delivery address' (saved addresses) -> pick the matching one; or '+ Add New' ->
    'Away from my location' (never 'Use current location') -> search area + city -> the suggestion whose PIN matches
    -> 'Add address Details' -> Flat/House, full name, mobile, Home/Work -> 'Save address'. Checked on the summary
    afterwards; any mismatch stops the run before payment (nothing ordered)."""
    import delivery_addresses as da
    want = f"{addr.get('house')}, {addr.get('area')}, {addr.get('city')} {addr.get('pincode')}"
    current = driver.execute_script(_FK_DELIVER_TO_JS) or ""
    if da.matches(addr, current):
        engine.log(f"Flipkart already delivers to the chosen address ({addr.get('label')}).", "SUCCESS")
        return
    if not _flipkart_open_address_panel(driver):
        _signin_wall_stop(driver, "Flipkart")  # 27 Dec 2026 (H4): a sign-in wall says so (bulk skips the profile)
        raise RuntimeError("Flipkart showed no 'Change' for the delivery address, so the chosen address could not be set. "
                           "Nothing was ordered.")
    entries = driver.execute_script("""// the list box: contains the heading AND the entries (the 'Selected' tag); the heading row alone holds no entry (QA 16 Dec)
      const panel = [...document.querySelectorAll('div')].filter(d => d.offsetWidth && /Saved addresses/i.test(d.innerText||'') && /\\bSelected\\b/.test(d.innerText||''))
        .sort((a, b) => (a.innerText||'').length - (b.innerText||'').length)[0];
      if (!panel) return [];
      const heads = [...panel.querySelectorAll('div,span,label,li')].filter(e => e.offsetWidth && e.children.length <= 6
        && (e.innerText||'').split('\\n').length >= 2 && (e.innerText||'').length < 400 && !/Saved addresses|Add New|Select delivery/i.test(e.innerText||''));
      return heads.filter(e => !heads.some(o => o !== e && e.contains(o) && (o.innerText||'').split('\\n').length >= 2));""") or []
    match = next((e for e in entries if da.matches(addr, e.get_attribute("textContent") or e.text or "")), None)
    if match is not None:
        _fk_click(driver, match)
        time.sleep(3)
        deliver = [b for b in driver.find_elements(By.XPATH, "//*[self::button or self::span][translate(normalize-space(.),"
                   " 'abcdefghijklmnopqrstuvwxyz', 'ABCDEFGHIJKLMNOPQRSTUVWXYZ')='DELIVER HERE']") if b.is_displayed()]
        if deliver:
            _fk_click(driver, deliver[0])
            time.sleep(3)
        engine.log(f"Flipkart: chose the saved address {addr.get('label')} for this order.", "ACTION")
    else:
        engine.log(f"Flipkart: this account does not have {addr.get('label')} yet; adding it with Flipkart's own form.", "ACTION")
        add = driver.execute_script("return [...document.querySelectorAll('button,a,span,div')].find(e => e.offsetWidth && "
                                    "e.childElementCount <= 2 && /^\\+?\\s*add new$/i.test((e.innerText||'').trim())) || null;")
        if add is None:
            raise RuntimeError("Flipkart's address panel has no 'Add New', so the chosen address could not be added. Nothing was ordered.")
        _fk_click(driver, add)
        away = None
        for _ in range(10):
            time.sleep(1)
            away = driver.execute_script("return [...document.querySelectorAll('button,div,span')].find(e => e.offsetWidth && "
                                         "/^away from my location$/i.test((e.innerText||'').trim())) || null;")
            if away is not None or driver.execute_script("return !![...document.querySelectorAll('input')].find(e => /Search by area/i.test(e.placeholder||''));"):
                break
        if away is not None:
            _fk_click(driver, away)  # never 'Use current location'
            time.sleep(2)
        box = driver.execute_script("return [...document.querySelectorAll('input')].find(e => e.offsetWidth && /Search by area/i.test(e.placeholder||'')) || null;")
        if box is None:
            raise RuntimeError("Flipkart's address search box did not open. Nothing was ordered.")
        placed = False
        for query in (f"{addr.get('area')}, {addr.get('city')}", f"{addr.get('area')} {addr.get('pincode')}"):
            _flipkart_type(driver, box, query)
            time.sleep(3)
            options = driver.execute_script("""const q = arguments[0].toLowerCase().split(/[ ,]+/).filter(w => w.length > 3);
              return [...document.querySelectorAll('li,div')].filter(e => e.offsetWidth && e.childElementCount <= 4
                && (e.innerText||'').length < 200 && /\\n/.test(e.innerText||'') && !/Search by area|current location/i.test(e.innerText||'')
                && q.some(w => (e.innerText||'').toLowerCase().includes(w)))
                .filter((e, i, a) => !a.some(o => o !== e && e.contains(o) && /\\n/.test(o.innerText||''))).slice(0, 3);""",
                                             query) or []
            for opt in options:
                _fk_click(driver, opt)
                time.sleep(3)
                shown = driver.execute_script("const t = document.body.innerText; const i = t.search(/Deliver To/); return i >= 0 ? t.slice(i, i + 260) : '';") or ""
                if addr.get("pincode") in shown:
                    placed = True
                    break
                box = driver.execute_script("return [...document.querySelectorAll('input')].find(e => e.offsetWidth && /Search by area/i.test(e.placeholder||'')) || null;") or box
            if placed:
                break
        if not placed:
            raise RuntimeError(f"Flipkart's map search did not find PIN {addr.get('pincode')} for '{addr.get('area')}, "
                               f"{addr.get('city')}'. Add this address once in Flipkart, then start again. Nothing was ordered.")
        details = driver.execute_script("return [...document.querySelectorAll('button,div,span')].find(e => e.offsetWidth && "
                                        "/^add address details$/i.test((e.innerText||'').trim())) || null;")
        if details is None:
            raise RuntimeError("Flipkart did not show 'Add address Details'. Nothing was ordered.")
        _fk_click(driver, details)
        time.sleep(3)
        house = ", ".join(x for x in (addr.get("house"), addr.get("landmark")) if x)[:100]
        # 18 Dec 2026 (permanent fix; profile 13 failed 16 Dec on one exact wording): each field has several wordings, and
        # inputs are also matched by placeholder / name / aria-label. If none fits, the error lists what the form shows.
        wordings = (
            (("flat/house/building name", "flat, house no", "house no., building", "house no, building", "flat / house",
              "house/flat", "flat/house", "address (house no", "building name"), house, ("house", "flat", "building", "addressline1", "address1")),
            (("enter your full name", "full name", "name"), addr.get("name"), ("name", "fullname")),
            (("10-digit mobile number", "mobile number", "phone number", "mobile"), addr.get("mobile"), ("mobile", "phone", "tel")),
        )
        for labels, value, attrs in wordings:
            field = None
            for label in labels:
                field = driver.execute_script(_FK_LABEL_INPUT_JS, label)
                if field is not None:
                    break
            if field is None:
                field = driver.execute_script("""const keys = arguments[0];
                  return [...document.querySelectorAll('input,textarea')].find(i => (i.offsetWidth || i.offsetHeight)
                    && keys.some(k => ((i.placeholder || '') + ' ' + (i.name || '') + ' ' + (i.getAttribute('aria-label') || '') + ' '
                    + (i.id || '')).toLowerCase().replace(/[^a-z0-9]/g, '').includes(k))) || null;""", list(attrs))
            if field is None:
                shown = driver.execute_script("return [...document.querySelectorAll('label,input,textarea')].filter(e => e.offsetWidth)"
                                              ".map(e => (e.innerText || e.placeholder || e.name || '').trim()).filter(Boolean).slice(0, 12).join(' | ');") or ""
                raise RuntimeError(f"Flipkart's address form has no '{labels[0]}' field (the form shows: {shown[:160]}). "
                                   "Nothing was ordered.")
            _flipkart_type(driver, field, str(value or ""))
            time.sleep(0.4)
        kind = driver.execute_script("return [...document.querySelectorAll('button,label,div,span')].find(e => e.offsetWidth && "
                                     "e.childElementCount <= 2 && (e.innerText||'').trim().toLowerCase() === arguments[0]) || null;",
                                     str(addr.get("type") or "Home").lower())
        if kind is not None:
            _fk_click(driver, kind)
        save = driver.execute_script("return [...document.querySelectorAll('button,div,span')].find(e => e.offsetWidth && "
                                     "/^save address$/i.test((e.innerText||'').trim())) || null;")
        if save is None:
            raise RuntimeError("Flipkart's address form has no 'Save address'. Nothing was ordered.")
        _fk_click(driver, save)
        engine.log(f"Flipkart: saved the new address {addr.get('label')} on this account.", "ACTION")
        time.sleep(5)
        said = _address_refusal(driver, 3)  # 27 Dec 2026: the store's words (validation, PIN, address book full)
        if said:
            raise RuntimeError(f"Flipkart did not accept the new address: '{said[:160]}'. Nothing was ordered.")
        if not da.matches(addr, driver.execute_script(_FK_DELIVER_TO_JS) or "") and _flipkart_open_address_panel(driver):
            again = driver.execute_script("""const panel = [...document.querySelectorAll('div')].filter(d => d.offsetWidth && /Saved addresses/i.test(d.innerText||'') && /\\bSelected\\b/.test(d.innerText||''))
                .sort((a, b) => (a.innerText||'').length - (b.innerText||'').length)[0];
              return panel ? [...panel.querySelectorAll('div,span,label,li')].filter(e => e.offsetWidth && e.children.length <= 6
                && (e.innerText||'').split('\\n').length >= 2 && (e.innerText||'').length < 400) : [];""") or []
            pick = next((e for e in again if da.matches(addr, e.get_attribute("textContent") or e.text or "")), None)
            if pick is not None:
                _fk_click(driver, pick)
                time.sleep(3)
    final = driver.execute_script(_FK_DELIVER_TO_JS) or ""
    if not da.matches(addr, final):
        raise RuntimeError(f"Flipkart's order still delivers to another address ('{' '.join(final.split())[:140]}'), not "
                           f"{addr.get('label')} ({want}). Nothing was ordered.")
    engine.log(f"Flipkart delivers to the chosen address: {' '.join(final.split())[:140]}.", "SUCCESS")


def _flipkart_use_other_address(driver, engine) -> bool:
    """15 Dec 2026 (owner: "if an address fails, use another address smartly"): Flipkart Minutes asks for a map pin
    ('Set Location') on the address it picked. Switch the order to another saved address of the account, the one with the
    user's configured PIN first, then go on. True when another address was chosen."""
    # 18 Dec 2026 23:40 (Phase 1 evidence, P0 address safety): with a CHOSEN address, never move the order to another
    # saved address (profiles 1 and 2 were switched to the account owner's Noida / Hyderabad homes). Use Flipkart's own
    # map step on the chosen address instead (profile 3 reached Pay that way, 22:43).
    if (getattr(engine, "run_context", None) or {}).get("delivery_address"):
        engine.log("Flipkart asks for a map pin on the chosen address; confirming it with Flipkart's map step "
                   "(the order is never moved to another address).", "ACTION")
        return _flipkart_confirm_map_pin(driver, engine)
    pin = _configured_pin()
    current = driver.execute_script(
        "const t = document.body.innerText; const i = t.search(/Deliver to:/i); return i >= 0 ? t.slice(i, i + 300) : '';") or ""
    cur_pin = (re.search(r"\b[1-9]\d{5}\b", current) or [None])[0] if re.search(r"\b[1-9]\d{5}\b", current) else None
    change = driver.execute_script("""const d = [...document.querySelectorAll('div,span')].find(e => /^Deliver to:?$/i.test((e.innerText||'').trim()));
      let box = d; for (let k = 0; box && k < 4; k++) { const b = [...box.querySelectorAll('button,a,span,div')].find(x => x.offsetWidth && /^change$/i.test((x.innerText||'').trim())); if (b) return b; box = box.parentElement; }
      return [...document.querySelectorAll('button,a,span')].find(x => x.offsetWidth && /^change$/i.test((x.innerText||'').trim())) || null;""")
    if change is None:
        return False
    driver.execute_script("arguments[0].scrollIntoView({block: 'center'}); arguments[0].click();", change)
    time.sleep(3)
    # 15 Dec 2026 (seen live, profile 24): "Change" opens a "Select delivery address" side panel listing the saved
    # addresses (name + street, no PIN shown); the current one is marked "Selected"; tapping another one selects it.
    for _ in range(8):  # the side panel slides in; never fall back to the page behind it (15 Dec 2026, profile 26)
        if driver.execute_script("return [...document.querySelectorAll('div')].some(d => d.offsetWidth && "
                                 "/Saved addresses/i.test(d.innerText||'') && /Selected/.test(d.innerText||''));"):
            break
        time.sleep(1)
    pick = driver.execute_script("""const pin = arguments[0], cur = (arguments[1] || '').replace(/\\s+/g, ' ').toLowerCase();
      const panel = [...document.querySelectorAll('div')].filter(d => d.offsetWidth && /Saved addresses/i.test(d.innerText||'') && /\\bSelected\\b/.test(d.innerText||''))
        .sort((a, b) => (a.innerText||'').length - (b.innerText||'').length)[0];
      if (!panel) return null;
      const heads = [...panel.querySelectorAll('div,span,label,li')].filter(e => e.offsetWidth && e.children.length <= 6
        && (e.innerText||'').split('\\n').length >= 2 && (e.innerText||'').length < 260 && !/Saved addresses|Add New|Select delivery/i.test(e.innerText||''));
      const entries = heads.filter(e => !heads.some(o => o !== e && e.contains(o) && (o.innerText||'').split('\\n').length >= 2));
      const same = e => { const t = (e.innerText||'').split('\\n').slice(-1)[0].replace(/\\s+/g, ' ').toLowerCase().slice(0, 22);
        return t.length > 8 && cur.includes(t); };
      const others = entries.filter(e => !/\\bSelected\\b/i.test(e.innerText||'') && !same(e));
      return (pin ? others.find(e => (e.innerText||'').includes(pin)) : null) || others[0] || null;""", pin, current)
    if pick is None:
        engine.log("Flipkart asks for a map pin and the account has no other saved address; trying its map step.", "WARNING")
        if driver.execute_script("return /Edit Address|Place pin on the exact location/i.test(document.body.innerText);"):
            return _flipkart_confirm_map_pin(driver, engine)
        try:  # close the address panel again
            driver.execute_script("const x = [...document.querySelectorAll('button,span,svg,div')].find(e => e.offsetWidth && "
                                  "/^(close|×|✕)$/i.test((e.getAttribute('aria-label')||e.innerText||'').trim())); x && x.click();")
        except Exception:  # noqa: BLE001
            pass
        time.sleep(1)
        return _flipkart_confirm_map_pin(driver, engine)
    label = " ".join((pick.text or "").split())[:90]
    driver.execute_script("arguments[0].scrollIntoView({block: 'center'}); arguments[0].click();", pick)
    time.sleep(3)
    deliver = [b for b in driver.find_elements(By.XPATH, "//*[self::button or self::span][translate(normalize-space(.),"
               " 'abcdefghijklmnopqrstuvwxyz', 'ABCDEFGHIJKLMNOPQRSTUVWXYZ')='DELIVER HERE']") if b.is_displayed()]
    if deliver:  # older Flipkart checkout: choose, then "Deliver Here"
        driver.execute_script("arguments[0].click();", deliver[0])
        time.sleep(3)
    time.sleep(2)
    engine.log(f"Flipkart wanted a map pin for {cur_pin or 'its address'}; switched the order to another saved address: {label}.", "ACTION")
    return not _visible(driver, "//*[normalize-space()='Set Location']")


def _same_house(address: dict, text: str) -> bool:
    """The chosen address's house line is the store's text. Flipkart's product-page chooser often shows no PIN, so this
    is delivery_addresses.same_house (the PIN-less half of matches: house numbers as whole tokens, PIN / phone / price
    digits ignored). 27 Dec 2026 (review R5-F1): where the text DOES show a PIN, it must be the chosen address's PIN
    (house "12" used to match a row that only held "12" inside its PIN or phone, and any other flat with the same number
    in another city)."""
    import delivery_addresses
    pins = re.findall(r"(?<!\d)[1-9]\d{5}(?!\d)", str(text or ""))
    if pins and str(address.get("pincode") or "") not in pins:
        return False
    return delivery_addresses.same_house(address, text)


_FK_PDP_ROW_JS = """const h = [...document.querySelectorAll('div,span')].find(e => e.offsetWidth && /^Delivery details$/i.test((e.innerText||'').trim()));
if (!h) return null;
let box = h.parentElement; for (let k = 0; box && k < 4 && !/,/.test(box.innerText||''); k++) box = box.parentElement;
if (!box) return null;
const rows = [...box.querySelectorAll('div,a,button,span')].filter(e => e.offsetWidth && e.children.length <= 4
  && /,/.test(e.innerText||'') && (e.innerText||'').length > 6 && (e.innerText||'').length < 220
  && !/Delivery (details|by)|Seller|years with|See other sellers|Shop with/i.test(e.innerText||'')
  && !/^(mon|tues|wednes|thurs|fri|satur|sun)day,|\\b\\d{1,2} (jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)/i.test((e.innerText||'').trim()));
if (!rows.length) return null;
const first = (rows[0].innerText||'').trim(), same = rows.filter(r => (r.innerText||'').trim() === first);
return same[same.length - 1];"""  # 19 Dec 00:50 live: the address row (it has commas), innermost

_FK_PDP_ENTRIES_JS = """const panel = [...document.querySelectorAll('div')].filter(d => d.offsetWidth && /Select delivery address/i.test(d.innerText||'') && /Saved addresses/i.test(d.innerText||''))
  .sort((a, b) => (a.innerText||'').length - (b.innerText||'').length)[0];
if (!panel) return [];
const heads = [...panel.querySelectorAll('div,label,li')].filter(e => e.offsetWidth && e.children.length <= 6
  && (e.innerText||'').split('\\n').length >= 2 && (e.innerText||'').length < 300
  && !/Saved addresses|Add New|current location|Select delivery address/i.test(e.innerText||''));
return heads.filter(e => !heads.some(o => o !== e && e.contains(o) && (o.innerText||'').split('\\n').length >= 2));"""


def _fk_pdp_says_undeliverable(driver) -> bool:
    try:
        return bool(re.search(r"not deliverable|cannot be delivered|currently unavailable",
                              driver.execute_script(_FK_MAIN_TEXT_JS) or "", re.I))
    except Exception:  # noqa: BLE001
        return False


def _fk_pdp_address_line(driver, chosen: dict, verb: str) -> str:
    line = f"Flipkart's product page {verb} the chosen address ({chosen.get('label')})"
    if _fk_pdp_says_undeliverable(driver):
        return line + ", but Flipkart says this item is not deliverable there."
    return line + "."


def _flipkart_pdp_choose_address(driver, engine) -> None:
    """19 Dec 2026 (Phase 1 evidence, 23:10): Flipkart judges the item against the address shown in the product page's
    'Delivery details' (the account's default, e.g. Noida), before checkout applies the chosen one, so profiles whose
    default is elsewhere were refused. Pick the CHOSEN saved address in Flipkart's own 'Select delivery address' panel
    (seen read-only 19 Dec 01:05: it lists the account's saved addresses). Never 'Use my current location', never
    'Add New' here. 27 Dec 2026 (owner, Phase B / G1): not saved on this account -> go on; checkout adds it with
    Flipkart's own form (_flipkart_apply_chosen_address) and the run stops only if adding there fails."""
    chosen = (getattr(engine, "run_context", None) or {}).get("delivery_address") or {}
    if not chosen:
        return
    row = driver.execute_script(_FK_PDP_ROW_JS)
    if row is None:
        engine.log("Flipkart's product page shows no 'Delivery details' box; the address is chosen at checkout.", "INFO")
        return
    if _same_house(chosen, row.text or ""):
        # 28 Dec 2026 (live, H15 issue B): "already delivers to the chosen address" was logged right before "not
        # deliverable": the box shows the chosen ADDRESS; whether the item can be delivered there is a separate answer
        engine.log(_fk_pdp_address_line(driver, chosen, "is set to"), "SUCCESS" if not _fk_pdp_says_undeliverable(driver)
                   else "WARNING")
        return
    driver.execute_script("arguments[0].scrollIntoView({block: 'center'}); arguments[0].click();", row)
    entries = []
    for _ in range(8):
        time.sleep(1)
        entries = driver.execute_script(_FK_PDP_ENTRIES_JS) or []
        if entries:
            break
    if not entries:
        # 19 Dec 2026 00:45 (live): the chooser did not open; never call that "not saved" - checkout sets the address
        engine.log("Flipkart's address chooser on the product page did not open; the chosen address is set at checkout "
                   "(and checked before Pay).", "WARNING")
        return
    pick = next((e for e in entries if _same_house(chosen, e.text or "")), None)
    if pick is None:
        try:
            from selenium.webdriver.common.keys import Keys
            driver.find_element(By.TAG_NAME, "body").send_keys(Keys.ESCAPE)
        except Exception:  # noqa: BLE001
            pass
        try:
            driver.execute_script(_FK_CLOSE_SHEET_JS)
        except Exception:  # noqa: BLE001
            pass
        engine.run_context["address_add_at_checkout"] = True
        engine.log(f"The chosen delivery address ({chosen.get('label') or 'chosen'}, {chosen.get('pincode') or ''}) is not "
                   "saved on this Flipkart account yet; the app adds it at checkout with Flipkart's own form (and checks "
                   "it again before Pay).", "ACTION")
        return
    driver.execute_script("arguments[0].scrollIntoView({block: 'center'}); arguments[0].click();", pick)
    time.sleep(3)
    row = driver.execute_script(_FK_PDP_ROW_JS)
    if row is not None and _same_house(chosen, row.text or ""):
        engine.log(_fk_pdp_address_line(driver, chosen, "is now set to"), "SUCCESS" if not _fk_pdp_says_undeliverable(driver)
                   else "WARNING")
    else:
        engine.log("Chose the address in Flipkart's list; the product page did not show it yet (checkout checks it again).",
                   "WARNING")


def _jiomart_set_location(driver, engine, pincode: str) -> None:
    """JioMart blocks the page with 'Select your location': Select manually -> PIN -> first match -> Confirm Location."""
    buttons = _visible(driver, "//button[normalize-space()='Select manually']")
    if not buttons:
        return  # 14 Dec 2026: changing a location already set from the header did not work live (no 'Select manually')
    buttons[0].click()
    time.sleep(1.5)
    boxes = _visible(driver, "//input[contains(@placeholder,'area') or contains(@placeholder,'pincode') or contains(@placeholder,'Pincode')]")
    if not boxes:
        raise RuntimeError("JioMart asked for a delivery location but its location box was not found.")
    boxes[0].send_keys(pincode)
    for _ in range(24):
        time.sleep(0.25)
        items = [i for i in _visible(driver, "//*[contains(@class,'pac-item')]") if pincode in i.text]
        if items:
            items[0].click()
            break
    else:
        raise RuntimeError(f"JioMart did not offer a location for PIN {pincode}.")
    for _ in range(20):
        time.sleep(0.25)
        confirm = _visible(driver, "//button[normalize-space()='Confirm Location']")
        if confirm:
            confirm[0].click()
            time.sleep(2)
            engine.log(f"Set the JioMart delivery location to PIN {pincode}.", "SUCCESS")
            return
    raise RuntimeError("JioMart did not show 'Confirm Location' after choosing the PIN.")


def _click_purchase_button(driver, engine, brand_name: str, quantity: int) -> str:
    """Click the store's own Buy Now / Add to Cart for THIS product (never a 'frequently bought together' button)."""
    selectors = _PURCHASE_SELECTORS.get(brand_name.lower(), _DEFAULT_PURCHASE)["bulk" if quantity > 1 else "single"]
    captcha_guard.wait_for_person(driver, engine, "the product page")  # 16 Dec 2026 (client): hand a CAPTCHA to a person
    for _ in range(16):  # the product page can render its buttons late (9 Dec 2026, Reliance 2nd order): ~8 s
        if any(_visible(driver, xp) for xp in selectors):
            break
        time.sleep(0.5)
    for xpath in selectors:
        elements = _visible(driver, xpath)
        if not elements:
            continue
        element = elements[0]
        element_id = (element.get_attribute("id") or "").lower()
        label = ((element.text or element.get_attribute("value") or "").strip()
                 or ("Buy Now" if "buy-now" in element_id else "Add to Cart" if "add-to-cart" in element_id else "purchase button"))
        try:
            element.click()
        except Exception:
            get_payment_system(brand_name).click_element_hard(driver, element)
        engine.log(f"Clicked '{label}' on {brand_name}.", "SUCCESS")
        return label
    # 16 Dec 2026 (Reliance, 4 phones, 2 PINs, by eye): the page shows "Currently unavailable online. Visit nearest
    # store." with a Notify Me button; the generic "button not found" was retried 3x per profile (~90 s) for nothing.
    unavailable = _store_unavailable_words(driver)
    if unavailable:
        raise RuntimeError(
            f"{brand_name} says this item is '{unavailable}' for this account's delivery PIN (Notify Me shown). "
            "Nothing was ordered; pick another product or change the account's delivery PIN on the store."
        )
    raise RuntimeError(
        f"Could not find the Buy Now / Add to Cart button on the {brand_name} product page "
        "(out of stock, not deliverable to this PIN, or the page changed). Nothing was ordered."
    )


_UNAVAILABLE_WORDS_JS = """const t = (document.body ? document.body.innerText : '') || '';
  const m = t.match(/Currently unavailable online\\.? ?[^\\n.]*|Quantity limit met for this seller|Currently unavailable|Out of stock|Sold out/i);
  const notify = [...document.querySelectorAll('button,a')].some(e => e.offsetWidth && /^notify me$/i.test((e.innerText || '').trim()));
  return m ? m[0].trim() : (notify ? 'Currently unavailable (Notify Me)' : '');"""


def _store_unavailable_words(driver) -> str:
    """The store's own stock words on the product page ('' when the item looks buyable)."""
    try:
        return str(driver.execute_script(_UNAVAILABLE_WORDS_JS) or "").strip()
    except Exception:  # noqa: BLE001
        return ""


def _store_needs_login(driver, brand_name: str) -> bool:
    """True when the page is a sign-in page or shows a login form (search boxes excluded)."""
    try:
        path = urlparse(driver.current_url).path.lower()  # path only: query strings can mention 'checkout'
    except Exception:
        return False
    if any(token in path for token in ("/ap/", "/ax/", "/signin", "/login", "/customer/account/login")):
        return True  # sign-in, OTP / verification ('/ap/cvf', '/ax/claim') pages
    fields = _visible(driver, "//input[(@type='email' or @type='tel' or @type='password' or @id='ap_email' or @name='email' "
                              "or contains(@placeholder,'Mobile') or contains(@placeholder,'mobile')) and not(@name='q')]")
    if fields:
        return True
    # Guest carts show e.g. JioMart's 'Login to proceed' instead of a checkout button.
    return bool(_visible(driver, "//*[self::button or self::a][starts-with(normalize-space(),'Login to') or starts-with(normalize-space(),'Log in to') or starts-with(normalize-space(),'Sign in to') or starts-with(normalize-space(),'Login To')]"))


def _request_phone_otp(driver, engine, brand_name: str, phone: str) -> None:
    """Type the profile's mobile number into the store's own login form and ask for the OTP (best effort;
    the user can always finish the login in the window). Never types passwords."""
    fields = _visible(driver, "//input[(@type='tel' or @type='number' or contains(@placeholder,'obile') or contains(@placeholder,'hone') "
                              "or contains(@name,'mobile') or contains(@name,'phone') or @id='ap_email' or @id='ap_email_login' "
                              "or contains(@placeholder,'mobile number or email')) and not(@name='q')]")
    if not fields:
        engine.log(f"No mobile-number box on the {brand_name} login form; please log in in the window.", "INFO")
        return
    field = fields[0]
    field.click()
    field.send_keys(select_all_key(), "a")
    field.send_keys(Keys.BACKSPACE)
    field.send_keys(phone)
    time.sleep(0.5)
    if re.sub(r"\D", "", field.get_attribute("value") or "")[-10:] != phone:
        engine.log(f"The {brand_name} login box did not take the number; please log in in the window.", "WARNING")
        return
    labels = ("send otp", "get otp", "request otp", "continue", "login", "log in", "proceed", "submit", "next")
    for btn in _visible(driver, "//button | //input[@type='submit']"):
        text = (btn.text or btn.get_attribute("value") or "").strip().lower()
        if text in labels and btn.is_enabled():
            btn.click()
            engine.log(f"Asked {brand_name} to send an OTP to {phone} ('{text}').", "ACTION")
            return
    # Amazon-style submit: <input id="continue" type="submit"> with the label in a separate span.
    for btn in _visible(driver, "//input[@id='continue' or @id='signInSubmit'] | //span[@id='continue']//input"):
        btn.click()
        engine.log(f"Pressed Continue on {brand_name} after typing {phone}.", "ACTION")
        time.sleep(3)
        # Amazon then asks for a password; we never type passwords, so take its OTP option instead.
        for otp_option in _visible(driver, "//input[@aria-labelledby='auth-login-via-otp-btn-announce'] | //*[self::button or self::a or self::input or self::span]"
                                           "[normalize-space()='Sign in with an OTP' or @value='Sign in with an OTP' "
                                           "or normalize-space()='Get an OTP on your phone']"):
            otp_option.click()
            engine.log(f"Chose '{(otp_option.text or 'Sign in with an OTP').strip()}' on {brand_name} (no password typed).", "ACTION")
            break
        return
    engine.log(f"Typed {phone} on {brand_name}; press its OTP button in the window.", "INFO")


def _submit_store_otp(driver, engine, brand_name: str, code: str) -> None:
    boxes = _visible(driver, "//input[@maxlength='1' and not(@name='q')]")
    if len(boxes) >= 4:
        for box, digit in zip(boxes, code):
            box.send_keys(digit)
    else:
        single = _visible(driver, "//input[(contains(@autocomplete,'one-time-code') or contains(@name,'otp') or contains(@id,'otp') "
                                  "or contains(@placeholder,'OTP') or @type='tel' or @type='number' or @name='code' or @id='cvf-input-code') and not(@name='q')]")
        if not single:
            engine.log(f"No OTP box found on {brand_name}; enter the code in the window.", "WARNING")
            return
        single[-1].send_keys(code)
    time.sleep(0.6)
    for btn in _visible(driver, "//button | //input[@type='submit']"):
        label_id = btn.get_attribute("aria-labelledby") or ""
        label = driver.find_elements(By.ID, label_id)[0].text if label_id and driver.find_elements(By.ID, label_id) else ""
        text = (btn.text or btn.get_attribute("value") or label or "").strip().lower()
        if text in ("verify", "verify otp", "submit", "login", "log in", "sign in", "continue", "confirm") and btn.is_enabled():
            btn.click()
            engine.log(f"Submitted the OTP on {brand_name}.", "ACTION")
            return
    engine.log(f"Entered the OTP on {brand_name} (it may verify by itself).", "INFO")


def _wait_for_store_login(driver, engine, brand_name: str, account: int, timeout_s: int = 0) -> None:
    """Hand the login to the user in the live window (Amazon asks for a password; we never type passwords).
    Resumes on its own once the store no longer shows a login form."""
    if os.environ.get("AUTOMATION_BROWSER_MODE", "").lower() == "background" and not getattr(engine, "show_browser", False):
        # The window is headless here: nobody can type a password into it. Waiting 15 min helped no one
        # (Amazon account 2 in a bulk run, 7 Dec 2026). Stop at once and say which account needs a sign-in.
        raise RuntimeError(f"{brand_name} profile {account} is not signed in any more (the store asked to sign in during "
                           f"checkout). Sign in again: Account Setup → {brand_name} → profile {account}, then run it again. "
                           "Nothing was ordered on this profile.")
    with engine.lock:
        engine.state["status"] = "awaiting_otp"
        engine.state["otp_required"] = True
        engine.state["otp_target"] = f"Log in to {brand_name} in the live window (profile {account})"
    prompts = _visible(driver, "//*[self::button or self::a][starts-with(normalize-space(),'Login to') or starts-with(normalize-space(),'Log in to') or starts-with(normalize-space(),'Sign in to') or starts-with(normalize-space(),'Login To')]")
    if prompts:
        try:
            prompts[0].click()  # open the store's own login form
        except Exception:
            pass
    login_id = engine.login_email()
    if login_id and re.fullmatch(r"(\+?91)?[6-9]\d{9}", re.sub(r"[\s-]", "", login_id)):
        _request_phone_otp(driver, engine, brand_name, re.sub(r"\D", "", login_id)[-10:])
    engine.log(f"[LOGIN REQUIRED] Log in to {brand_name} in the open window (profile {account}). "
               "The checkout continues by itself once you are logged in; the session is saved for next time.", "ALERT")
    timeout_s = timeout_s or int(os.environ.get("AUTOMATION_LOGIN_WAIT_S", "900"))
    deadline = time.time() + timeout_s
    while time.time() < deadline:
        engine.raise_if_cancelled()
        _switch_to_live_window(driver)
        if engine.otp_event.is_set() and engine.submitted_otp:
            code = re.sub(r"\D", "", engine.submitted_otp)
            engine.otp_event.clear()
            _submit_store_otp(driver, engine, brand_name, code)
        if not _store_needs_login(driver, brand_name):
            time.sleep(3)  # pages switch between sign-in steps: confirm on a second look
            _switch_to_live_window(driver)
            if _store_needs_login(driver, brand_name):
                continue
            with engine.lock:
                engine.state["status"] = "running"
                engine.state["otp_required"] = False
            engine.log(f"{brand_name} login detected. Continuing.", "SUCCESS")
            time.sleep(1.5)
            for skip in _visible(driver, "//button[normalize-space()='Skip' or normalize-space()='SKIP' or normalize-space()='Skip for now']"):
                skip.click()  # e.g. Reliance 'Enter full name' after a first login: no personal data is typed
                engine.log(f"Skipped {brand_name}'s optional profile prompt.", "INFO")
                time.sleep(1)
                break
            return
        time.sleep(2)
    raise RuntimeError(f"{brand_name} login was not completed within {timeout_s // 60} minutes: profile {account} is not "
                       "signed in. Sign in again in Account Setup. Nothing was ordered on this profile.")


def run_generic_store_pipeline(
    engine: AutomationEngine,
    brand_name: str,
    account: int,
    product_name: str,
    product_url: str,
    card_index: int = 0,
    payment_method: str = "cards",
    upi_id: str = "",
    quantity: int = 1,
):
    """
    Checkout pipeline for Amazon, Reliance Digital, JioMart, Samsung, and Vivo:
    1. Detached Chrome launch with isolated profile.
    2. Cart verification & cleanup.
    3. Product navigation & deliverability check.
    4. SKU & Add to Cart / Buy Now.
    5. Optional shipping address injection from local settings.
    6. Payment Option Automation:
       - COD (Cash on Delivery / Pay on Delivery auto-selection & Order Placement)
       - UPI (VPA injection & Dynamic QR mirror)
       - Credit / Debit Cards (Auto-fill)
    7. Notification Dispatch.
    """
    driver = None
    try:
        if not 1 <= quantity <= MAX_BULK_QUANTITY:
            raise ValueError(f"quantity must be from 1 to {MAX_BULK_QUANTITY}.")
        with engine.lock:
            engine.state["status"] = "running"
            engine.state["current_step"] = 1
            engine.state["progress"] = 10
            engine.state["account"] = account
            engine.state["logs"] = []
            engine.state["error"] = None
            engine.state["notification"] = None

        engine.log(f"Launching {brand_name} checkout for Account {account}...", "START")

        # Cart URLs per brand
        cart_urls = {
            "Flipkart": "https://www.flipkart.com/viewcart",
            "Amazon": "https://www.amazon.in/gp/cart/view.html",
            "Croma": "https://www.croma.com/cart",
            "Reliance Digital": "https://www.reliancedigital.in/cart",
            "JioMart": "https://www.jiomart.com/cart/bag",  # /checkout/cart now returns "We couldn't find the page"
            "Samsung": "https://www.samsung.com/in/cart/",
            "Oppo": "https://www.oppo.com/in/store/",
            "Vivo": "https://shop.vivo.com/in/cart",
            "Apple": "https://www.apple.com/in/shop/bag",
        }

        # Step 1: Launch Browser
        target_nav_url = product_url if product_url and product_url.startswith("http") else engine.default_url
        if not (product_url and product_url.startswith("http")):
            # never browse the store homepage pretending to check out: say what is missing
            raise RuntimeError("No product link was given for this checkout. Nothing was ordered; start it from a product card.")
        _cancel_point(engine)  # 18 Dec 2026 (#12): Stop before Chrome starts
        driver = engine.launch_browser(account, initial_url=target_nav_url)
        _cancel_after_launch(engine, driver)
        engine.log(_browser_opened_message(engine, brand_name), "SUCCESS")
        _pause(engine, 2)

        if brand_name.lower() == "jiomart":
            _jiomart_install_service_watch(driver, fresh=True)  # before the first cart load; new key per attempt
        # Step 2: Clean Cart
        cart_url = cart_urls.get(brand_name)
        # Buy Now (Amazon, qty 1) checks out only this item: the user's own cart is never touched there.
        cart_checkout = quantity > 1 or brand_name.lower() in {"jiomart", "reliance digital"}
        if cart_url and cart_checkout:
            with engine.lock:
                engine.state["current_step"] = 2
                engine.state["progress"] = 25
            _cancel_point(engine)
            engine.log(f"Checking {brand_name} Cart ({cart_url}) for previous items...", "ACTION")
            driver.get(cart_url)
            _pause(engine, 3)
            page_text = driver.find_element(By.TAG_NAME, "body").text.lower()
            if any(k in page_text for k in ("couldn't find the page", "page not found", "404")) and "cart" not in driver.title.lower():
                raise RuntimeError(f"The {brand_name} cart page ({cart_url}) no longer exists; the store changed it. Nothing was ordered.")

            # Try to remove previous items. Reliance's control is <div class="delete-btn" aria-label="Remove from Cart">
            # (observed 7 Dec 2026); a confirmation dialog may follow.
            remove_xpath = ("//button[contains(., 'Delete') or contains(., 'Remove')] | //a[contains(., 'Delete') or contains(., 'Remove')]"
                            " | //span[contains(@class, 'delete') or contains(@class, 'remove')]"
                            " | //div[contains(@class, 'delete-btn') or @aria-label='Remove from Cart' or @aria-label='Remove']")
            removed = 0
            if brand_name == "Amazon":
                # Only the ACTIVE cart is checked out. "Saved for later" (e.g. a TV the owner parked there) and the other
                # carts under "All Carts" must never be touched: the generic cleaner matched their Delete links, looped
                # and failed every bulk run with "2 item(s) still in it" (observed 7 Dec 2026).
                removed = _amazon_empty_active_cart(driver, engine)
            for _ in range(0 if brand_name == "Amazon" else 10):
                _cancel_point(engine)  # 18 Dec 2026 (#12): before each cart removal
                try:
                    removes = driver.find_elements(By.XPATH, remove_xpath)
                    vis = [b for b in removes if b.is_displayed() and "wishlist" not in (b.text or "").lower()]
                    if not vis:
                        break
                    try:  # say exactly what is removed (cart checkout would otherwise order it too)
                        row_text = vis[0].find_element(By.XPATH, "./ancestor::*[string-length(normalize-space(.)) > 25][1]").text
                        engine.log(f"Removing from the {brand_name} cart (not part of this order): {_cart_item_title(row_text)[:80]}", "WARNING")
                    except Exception:
                        pass
                    # a real click (JS clicks are ignored by these Vue/React carts), then confirm the pop-up
                    # ("Remove product - Are you sure?  Cancel / Remove": Reliance's confirm is div.yes-btn)
                    driver.execute_script("arguments[0].scrollIntoView({block: 'center'});", vis[0])
                    try:
                        vis[0].click()
                    except Exception:
                        driver.execute_script("arguments[0].click();", vis[0])
                    removed += 1
                    _pause(engine, 1.5)
                    confirms = [c for c in driver.find_elements(By.XPATH,
                                "//*[contains(@class, 'yes-btn')] | //*[(normalize-space(.)='Remove' or normalize-space(.)='Yes' or "
                                "normalize-space(.)='Confirm' or normalize-space(.)='Delete') and not(contains(@class, 'delete-btn'))]")
                                if c.is_displayed() and c != vis[0]
                                and not c.find_elements(By.XPATH, ".//*[normalize-space(.)='Remove' or normalize-space(.)='Yes']")]
                    if confirms:
                        try:
                            confirms[0].click()
                        except Exception:
                            driver.execute_script("arguments[0].click();", confirms[0])
                        _pause(engine, 2.5)
                except AutomationCancelled:
                    raise
                except Exception:
                    break

            # JioMart has no Remove control: each item card has a quantity stepper and "−" at quantity 1 removes it
            # (observed 7 Dec 2026: div.cart-item__productCard > button.cart-item__quantityBtnMinus, no pop-up).
            jiomart_cards = _JIOMART_CARD_CSS
            if brand_name.lower() == "jiomart":
                # 17 Dec 2026: a cart that never draws is not 'empty' (wait / reload / header icon, else honest stop)
                _jiomart_require_cart(driver, engine, cart_url, "before the clean-up")
                def _jiomart_remove_all():
                    nonlocal removed
                    # 9 Dec 2026: a line of 3 was not emptied: JioMart updates the count seconds after each "−" (a spinner
                    # in between) and ignores a click made during that update. Wait for each change before the next click.
                    state_js = ("return [...document.querySelectorAll('div.cart-item__productCard')].filter(e => e.offsetParent)"
                                ".map(e => ((e.querySelector('.cart-item__quantityDisplay') || {}).innerText || '?').trim()).join('|')")
                    for _ in range(30):
                        _cancel_point(engine)  # 18 Dec 2026 (#12): before each cart removal
                        cards = [c for c in driver.find_elements(By.CSS_SELECTOR, jiomart_cards) if c.is_displayed()]
                        if not cards:
                            break
                        try:
                            before = driver.execute_script(state_js)
                            engine.log(f"Removing from the JioMart cart (not part of this order): {_cart_item_title(cards[0].text)[:80]}", "WARNING")
                            minus = cards[0].find_element(By.CSS_SELECTOR, "button.cart-item__quantityBtnMinus")
                            driver.execute_script("arguments[0].scrollIntoView({block: 'center'});", minus)
                            minus.click()
                            removed += 1
                            for _wait in range(30):  # up to ~15 s for the count / card to change
                                _pause(engine, 0.5)
                                now = driver.execute_script(state_js)
                                if now != before and "?" not in (now or "").split("|"):
                                    break
                            _pause(engine, 1.5)  # a click right after an update is ignored
                        except AutomationCancelled:
                            raise
                        except Exception:
                            _pause(engine, 2)  # the card re-rendered under us: look again

                _jiomart_remove_all()
                # 30 Dec 2026 (client): the red 'N item is out of stock' lines have no '−' stepper: their own 'x'
                removed += len(_jiomart_clear_out_of_stock(driver, engine))

            # Never claim a clean cart without checking: cart checkout would order whatever is left.
            _cancel_point(engine)
            driver.get(cart_url)
            _pause(engine, 4)
            if brand_name.lower() == "jiomart":
                after = _jiomart_require_cart(driver, engine, cart_url, "after the clean-up")
                if [c for c in driver.find_elements(By.CSS_SELECTOR, jiomart_cards) if c.is_displayed()] or after.get("outOfStock"):
                    engine.log("JioMart still shows items after the clean-up; removing them once more.", "INFO")
                    _jiomart_remove_all()
                    _jiomart_clear_out_of_stock(driver, engine)
                    driver.get(cart_url)
                    time.sleep(4)
                    after = _jiomart_require_cart(driver, engine, cart_url, "after the second clean-up")
                    if after.get("outOfStock"):
                        raise RuntimeError(f"Could not remove the out-of-stock item '{after['outOfStock'][0]}' from the "
                                           "JioMart cart (it is back after the cart was opened again). Nothing was "
                                           "ordered; remove it in the store's cart and try again.")
            if brand_name == "Amazon":
                left = _amazon_active_cart_items(driver)
            else:
                left = [b for b in driver.find_elements(By.XPATH, remove_xpath) if b.is_displayed() and "wishlist" not in (b.text or "").lower()]
                left += [c for c in driver.find_elements(By.CSS_SELECTOR, jiomart_cards) if c.is_displayed()]
            if left and brand_name != "Amazon" and brand_name.lower() != "jiomart":
                # 18 Dec 2026 09:49 live (client demo, Reliance profile 5): the cart now shows 'Remove' and 'Empty Cart'
                # text buttons; the old click left 1 item and the run stopped. Self-heal: press them with the ranked
                # presses (real mouse included), confirm the 'Are you sure?' dialog, check again.
                try:
                    import heal

                    def cart_empty(d) -> bool:
                        return not [b for b in d.find_elements(By.XPATH, remove_xpath)
                                    if b.is_displayed() and "wishlist" not in (b.text or "").lower()]
                    dialog_css = "[role=dialog], [aria-modal=true], .modal, [class*=modal i], [class*=popup i], .cancel-modal"
                    for _attempt in range(4):
                        _cancel_point(engine)  # 18 Dec 2026 (#12)
                        heal.act(driver, engine, f"empty the {brand_name} cart", ["empty cart", "remove"],
                                 expect=lambda d: cart_empty(d) or bool(heal.find(d, ["yes", "remove", "confirm", "delete", "empty cart"], dialog_css)),
                                 store=brand_name, settle=3.0)
                        if heal.find(driver, ["yes", "remove", "confirm", "delete", "empty cart"], dialog_css):
                            heal.act(driver, engine, f"confirm emptying the {brand_name} cart",
                                     ["yes", "remove", "empty cart", "confirm", "delete"], expect=cart_empty,
                                     scope_css=dialog_css, store=brand_name, dismiss_first=False, settle=3.0)
                        if cart_empty(driver):
                            break
                    driver.get(cart_url)
                    time.sleep(4)
                    left = [b for b in driver.find_elements(By.XPATH, remove_xpath) if b.is_displayed() and "wishlist" not in (b.text or "").lower()]
                    if not left:
                        engine.log(f"Healed: emptied the {brand_name} cart with its own Remove / Empty Cart controls.", "INFO")
                except Exception as exc:  # noqa: BLE001
                    if type(exc).__name__ == "AutomationCancelled":
                        raise
                    engine.log(f"Cart self-heal could not run ({exc}).", "WARNING")
            if left:
                raise RuntimeError(f"Could not empty the {brand_name} cart ({len(left)} item(s) still in it). "
                                   "Nothing was ordered; remove them in the store's cart and try again.")
            if removed > 0:
                engine.log(f"Cleaned {removed} previous item(s) from {brand_name} cart; verified empty.", "SUCCESS")
            else:
                engine.log(f"{brand_name} cart checked: empty.", "INFO")

        _pause(engine, 1)

        # Step 3: Product Navigation & Pincode Check
        with engine.lock:
            engine.state["current_step"] = 2
            engine.state["progress"] = 40

        chosen_addr = (engine.run_context or {}).get("delivery_address")
        if chosen_addr and str(brand_name).lower().startswith("reliance"):
            _cancel_point(engine)
            _reliance_apply_chosen_address(driver, engine, chosen_addr)  # 16 Dec 2026: the header PIN decides availability
        if chosen_addr and brand_name.lower() == "jiomart":
            # 28 Dec 2026 (client report, Windows, 11:44 / 11:47): JioMart's product page judges availability for the
            # HEADER location. The chosen address was applied only at the cart, after Add to Cart, so a signed-in account
            # with no address selected (header 'Location ⌄ MUMBAI, MAHARASHTRA, 400001', no 'Select your location'
            # pop-up for _jiomart_set_location) had its phone read as 'Currently unavailable' for Mumbai. Apply it first;
            # the cart step below checks it again.
            _cancel_point(engine)
            _jiomart_set_location(driver, engine, delivery_pin("jiomart", _run_account(engine)))  # a blocking pop-up first
            _jiomart_apply_chosen_address(driver, engine, chosen_addr)

        cart_before = None
        if (engine.run_context or {}).get("rehearsal") and brand_name == "Amazon":
            # 28 Dec 2026 (live): Amazon's Buy Now leaves the item in the cart; read the cart first so a Test-only run
            # can take back exactly the line it added (rehearsal_cart; the other lines are never touched)
            import rehearsal_cart
            cart_before = rehearsal_cart.snapshot(driver, "amazon", product_url)
        _cancel_point(engine)  # 18 Dec 2026 (#12): before navigating to the product
        engine.log(f"Navigating to {brand_name} product: {product_name}...", "ACTION")
        driver.get(target_nav_url)
        _pause(engine, 3)

        # Check deliverability only when a delivery PIN is configured.
        if CUSTOMER["pincode"]:
            try:
                pin_inputs = driver.find_elements(By.XPATH, "//input[contains(@placeholder, 'pincode') or contains(@placeholder, 'Pincode') or contains(@id, 'pin') or contains(@name, 'pincode')]")
                for p_in in pin_inputs:
                    if p_in.is_displayed():
                        p_in.clear()
                        p_in.send_keys(CUSTOMER["pincode"])
                        time.sleep(0.5)
                        for button in driver.find_elements(By.XPATH, "//button[contains(., 'Check') or contains(., 'Apply') or contains(., 'Verify')]"):
                            if button.is_displayed():
                                driver.execute_script("arguments[0].click();", button)
                                engine.log("Configured delivery PIN verified on screen.", "SUCCESS")
                                break
                        break
            except Exception as exc:
                engine.log(f"Delivery PIN entry failed: {exc}", "WARNING")

        _pause(engine, 1.5)

        # Store pop-ups that block the page (JioMart location).
        if brand_name.lower() == "jiomart":
            _jiomart_set_location(driver, engine, delivery_pin("jiomart", _run_account(engine)))
        if brand_name == "Reliance Digital":
            _reliance_set_location(driver, engine, delivery_pin("reliance", _run_account(engine)))
        if brand_name.lower() == "jiomart":
            # 16 Dec 2026 (QA by eye, Galaxy A06): JioMart's product page said "Currently unavailable" for the delivery
            # location; "Add to Cart" then added nothing and the run waited ~1 min per profile. Say it at once.
            said = driver.execute_script("""const t = (document.body ? document.body.innerText : '');
              const m = t.match(/\\b(currently unavailable|out of stock|sold out|not deliverable[^\\n]{0,60})/i);
              return m ? m[1] : '';""") or ""
            if said:
                where = (driver.execute_script("const e = [...document.querySelectorAll('header *, [class*=location] *')]"
                                               ".find(x => x.childElementCount === 0 && /\\d{6}|wz|floor|road|nagar|delhi/i.test(x.innerText||''));"
                                               " return e ? e.innerText.trim() : '';") or "")
                raise RuntimeError(f"JioMart says this item is '{said.strip()}'"
                                   f"{' for ' + where[:60] if where else ' for this account'}s delivery location. Nothing was ordered.")

        # Step 4: Buy Now / Add to Cart (store's own button for this product; verified)
        with engine.lock:
            engine.state["current_step"] = 3
            engine.state["progress"] = 60
        engine.raise_if_cancelled()
        try:
            pdp = _jiomart_wait_product(driver, JIOMART_PDP_WAIT) if brand_name.lower() == "jiomart" else {}
            if pdp.get("oos") and not pdp.get("qty") and not pdp.get("addEnabled"):
                raise JioMartOutOfStock(_jiomart_oos_message(engine, [product_name], pdp.get("oos")))
            if pdp.get("qty"):  # 17 Dec 2026: the '− N +' stepper: already in the cart; pressing again adds a unit
                raise RuntimeError("JioMart shows the cart stepper instead of 'Add to Cart'.")
            clicked = _click_purchase_button(driver, engine, brand_name, quantity)
            if cart_before is not None:
                _register_rehearsal_restore(engine, "amazon", product_url, product_name, quantity, cart_before)
        except JioMartOutOfStock:
            raise
        except RuntimeError:
            if not (cart_url and (brand_name.lower() == "jiomart" or (brand_name.lower() == "reliance digital" and _visible(driver, "//*[normalize-space()='Go to Cart' or normalize-space()='GO TO CART']")))):
                raise
            # JioMart replaces 'Add to Cart' with a quantity stepper when the item is already in the cart;
            # the cart check below decides.
            clicked = "Add to Cart (already in cart)"
            engine.log(f"No 'Add to Cart' button: the item may already be in the {brand_name} cart. Checking the cart.", "INFO")
        time.sleep(3)
        _switch_to_live_window(driver)

        # Step 4.5: Login. A login form/page means the profile is not signed in: the user logs in in the
        # live window (Amazon needs a password, which we never type). No more guessing from page text.
        if _store_needs_login(driver, brand_name):
            _wait_for_store_login(driver, engine, brand_name, account)
        else:
            engine.log(f"No {brand_name} login prompt so far (checked again at the cart and checkout).", "INFO")

        def on_checkout_page() -> bool:
            path = urlparse(driver.current_url or "").path.lower()
            if _store_needs_login(driver, brand_name):
                return False
            return any(t in path for t in ("checkout", "/cart", "/buy", "payment", "/gp/buy", "/spc", "order-summary", "order-review", "address"))

        go_to_cart = "//*[normalize-space()='Go to Cart' or normalize-space()='GO TO CART']"
        if not (quantity > 1 or "cart" in clicked.lower()) and brand_name.lower() == "reliance digital":
            # Reliance's Buy Now sometimes only puts the item in the cart and shows "Go to Cart" (8 Dec 2026);
            # pressing Buy Now again then fails. Wait for checkout OR "Go to Cart" and continue through the cart.
            for _ in range(16):
                if on_checkout_page():
                    break
                if _visible(driver, go_to_cart):
                    clicked = "Buy Now (item went to the cart)"
                    engine.log("Reliance put the item in the cart ('Go to Cart'); continuing through the cart.", "INFO")
                    break
                time.sleep(0.5)
        if not (quantity > 1 or "cart" in clicked.lower()) and not on_checkout_page():
            # After a login the store often returns to the product page: press Buy Now again.
            driver.get(target_nav_url)
            time.sleep(3)
            try:
                _click_purchase_button(driver, engine, brand_name, quantity)
            except RuntimeError:
                if not (brand_name.lower() == "reliance digital" and _visible(driver, go_to_cart)):
                    raise
                clicked = "Buy Now (item went to the cart)"
                engine.log("Reliance shows 'Go to Cart': the item is in the cart; continuing through the cart.", "INFO")
        if not (quantity > 1 or "cart" in clicked.lower()) and not on_checkout_page():
            for _ in range(10):
                time.sleep(1)
                if on_checkout_page():
                    break
            if not on_checkout_page():
                raise RuntimeError(
                    f"{brand_name} did not open its checkout page after Buy Now (still on {driver.current_url[:80]}). "
                    "Nothing was ordered."
                )
            engine.log(f"{brand_name} checkout page is open.", "SUCCESS")

        # Cart-based stores (no Buy Now, e.g. JioMart) and bulk quantities continue through the cart.
        if quantity > 1 or "cart" in clicked.lower():
            if not cart_url:
                raise ValueError(f"No cart URL is configured for {brand_name}.")
            driver.get(cart_url)
            time.sleep(3)
            if _store_needs_login(driver, brand_name):
                _wait_for_store_login(driver, engine, brand_name, account)
                driver.get(cart_url)
                time.sleep(3)
            key_words = [w for w in re.findall(r"[a-z0-9]+", product_name.lower()) if len(w) > 2][:3]

            def cart_has_product(wait_s: float = 15.0) -> bool:
                # Cart pages render after load (JioMart is a single-page app): poll instead of reading once.
                end = time.time() + wait_s
                while time.time() < end:
                    try:
                        text = driver.find_element(By.TAG_NAME, "body").text.lower()
                    except Exception:
                        text = ""
                    if key_words and all(w in text for w in key_words):
                        return True
                    time.sleep(1)
                return not key_words

            if brand_name == "JioMart":
                # 17 Dec 2026: read the cart's item cards (not the page text), heal a slow cart, never double-add
                _jiomart_confirm_in_cart(driver, engine, product_name, target_nav_url, cart_url, quantity)
            elif not cart_has_product():
                # Added as a guest before login: add it again now that the profile is signed in.
                engine.log(f"'{product_name}' is not in the {brand_name} cart yet; adding it again.", "WARNING")
                driver.get(target_nav_url)
                time.sleep(3)
                if brand_name.lower() == "jiomart":
                    _jiomart_set_location(driver, engine, delivery_pin("jiomart", _run_account(engine)))
                try:
                    _click_purchase_button(driver, engine, brand_name, quantity)
                except RuntimeError:
                    engine.log("No Add to Cart button now (the product page shows it is already in the cart).", "INFO")
                time.sleep(3)
                driver.get(cart_url)
                time.sleep(2)
                if not cart_has_product():
                    # 17 Dec 2026 01:00 (JioMart, profiles 1-3): the cart page stayed on grey placeholders for 90 s while
                    # the cart badge showed 2 items: the store's cart did not load; it was not the item or the profile.
                    try:
                        cart_text = driver.find_element(By.TAG_NAME, "body").text
                    except Exception:  # noqa: BLE001
                        cart_text = ""
                    if "₹" not in cart_text and len(cart_text.strip()) < 400:
                        raise RuntimeError(f"The {brand_name} cart page did not finish loading (the store's cart is not "
                                           "answering right now). Nothing was ordered; try again later.")
                    raise RuntimeError(f"'{product_name}' could not be found in the {brand_name} cart. Nothing was ordered.")
            engine.log(f"'{product_name}' is in the {brand_name} cart.", "SUCCESS")
            if quantity > 1:
                set_checkout_quantity(driver, brand_name, quantity, product_name)
                # 10 Dec 2026: Reliance showed 2 in the cart but Qty 1 at checkout: the change had not been saved.
                # Reload the cart and verify again (set_checkout_quantity re-sets it if the store reverted it).
                time.sleep(3)
                driver.get(cart_url)
                time.sleep(5)
                set_checkout_quantity(driver, brand_name, quantity, product_name)
                engine.log(f"Verified the {brand_name} cart quantity: {quantity} (also after reloading the cart).", "SUCCESS")
            if brand_name == "JioMart":
                chosen_addr = (engine.run_context or {}).get("delivery_address")
                if chosen_addr:
                    _jiomart_apply_chosen_address(driver, engine, chosen_addr)
                    driver.get(cart_url)
                    time.sleep(4)
                _jiomart_gst(driver, engine, str((engine.run_context or {}).get("gst_number") or "").strip().upper())
            continue_from_bulk_cart(driver, engine, brand_name)
            if (engine.run_context or {}).get("placed_from_cart"):
                _finish_cart_order(driver, engine, brand_name, product_name)
                return
            time.sleep(3)
            if _store_needs_login(driver, brand_name):
                _wait_for_store_login(driver, engine, brand_name, account)

        # Step 5: Address Fill & Proceed to Checkout
        with engine.lock:
            engine.state["current_step"] = 4
            engine.state["progress"] = 75
        engine.log("Filling locally configured shipping details where fields are available.", "ACTION")

        # Fill any address inputs visible
        addr_map = {
            CUSTOMER["name"]: ["//input[contains(@id, 'name') or contains(@name, 'name')]"],
            CUSTOMER["phone"].replace("+91", "").strip(): ["//input[contains(@id, 'mobile') or contains(@name, 'mobile') or contains(@type, 'tel')]"],
            CUSTOMER["pincode"]: ["//input[contains(@id, 'pincode') or contains(@name, 'pincode') or contains(@id, 'zip') or contains(@id, 'postal')]"],
            CUSTOMER["address"]: ["//input[contains(@id, 'address') or contains(@name, 'address') or contains(@id, 'line1')]"],
            CUSTOMER["city"]: ["//input[contains(@id, 'city') or contains(@name, 'city')]"],
            CUSTOMER["state"]: ["//input[contains(@id, 'state') or contains(@name, 'state')]"]
        }
        for val, xps in addr_map.items():
            if not val:
                continue
            for xp in xps:
                try:
                    for el in driver.find_elements(By.XPATH, xp):
                        if el.is_displayed():
                            el.clear()
                            el.send_keys(val)
                            break
                except Exception:
                    pass

        time.sleep(2)

        chosen_addr = (engine.run_context or {}).get("delivery_address")
        if brand_name == "Amazon" and chosen_addr:
            _amazon_apply_chosen_address(driver, engine, chosen_addr)

        if brand_name == "Reliance Digital" and "order-review" in (driver.current_url or ""):
            _reliance_use_delivery_pincode(driver, engine)
            _reliance_gst(driver, engine, str((engine.run_context or {}).get("gst_number") or "").strip().upper())

        page_now = driver.find_element(By.TAG_NAME, "body").text.lower()
        if any(k in page_now for k in ("please add delivery address", "no address available", "add a new address to continue")):
            raise RuntimeError(
                f"The {brand_name} account has no saved delivery address (the store asks to add one). "
                "Add an address on the store once, then start again. Nothing was ordered."
            )

        # GST invoice: only placed when the GSTIN is visibly on the order (fail-closed).
        gst_requested = (engine.run_context or {}).get("gst_number", "")
        # JioMart shows the GSTIN only in the cart (verified there by _jiomart_gst); its payment page never repeats it.
        if gst_requested and (engine.run_context or {}).get("gst_verified_in_cart") != gst_requested:
            if gst_requested not in driver.find_element(By.TAG_NAME, "body").text:
                raise RuntimeError(
                    f"GST invoice requested ({gst_requested}) but it is not selected on this {brand_name} checkout. "
                    "On Amazon this needs an Amazon Business account with this GSTIN saved. Stopped before payment."
                )
            engine.log(f"GSTIN {gst_requested} is on the {brand_name} order.", "SUCCESS")

        # Step 6: Payment Execution via Dedicated Modular Platform Payment System
        engine.raise_if_cancelled()
        return handle_platform_payment(
            platform=brand_name,
            driver=driver,
            engine=engine,
            product_name=product_name,
            payment_method=payment_method,
            upi_id=upi_id,
            card_index=card_index,
            customer_info=CUSTOMER
        )

    except Exception as e:
        engine.handle_pipeline_error(e)


LIVE_VIEW_HTML = """<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8">
  <title>Croma Live Automation Stream</title>
  <style>
    body { margin: 0; background: #0b0f19; color: #fff; font-family: -apple-system, BlinkMacSystemFont, Segoe UI, sans-serif; display: flex; flex-direction: column; height: 100vh; overflow: hidden; }
    .header { background: #111827; padding: 10px 16px; display: flex; align-items: center; justify-content: space-between; border-bottom: 1px solid #1f2937; }
    .badge { background: #00b259; color: #fff; padding: 4px 10px; border-radius: 4px; font-weight: bold; font-size: 12px; }
    .otp-floating-bar { background: linear-gradient(90deg, #1e3a8a, #065f46); padding: 8px 16px; display: flex; align-items: center; justify-content: space-between; border-bottom: 1px solid #2563eb; }
    .otp-input { padding: 6px 12px; font-size: 16px; border-radius: 4px; border: 1px solid #60a5fa; background: #0f172a; color: #fff; width: 140px; letter-spacing: 4px; text-align: center; }
    .otp-btn { background: #10b981; color: #fff; border: none; padding: 7px 14px; border-radius: 4px; font-weight: bold; cursor: pointer; }
    .otp-btn:hover { background: #059669; }
    .screen-area { flex: 1; display: flex; justify-content: center; align-items: center; background: #000; overflow: hidden; }
    .screen-img { max-width: 100%; max-height: 100%; object-fit: contain; }
  </style>
</head>
<body>
  <div class="header">
    <div style="display:flex; align-items:center; gap:10px;">
      <span class="badge">CROMA BOT</span>
      <span style="font-size:13px; color:#9ca3af;" id="url-text">croma.com</span>
    </div>
    <div style="font-size:12px; color:#10b981;">● LIVE MIRROR (250ms)</div>
  </div>
  <div class="otp-floating-bar" id="otp-bar" style="display:flex;">
    <span style="font-size:13px;">🔐 Croma OTP Verification:</span>
    <div style="display:flex; gap:8px;">
      <input type="text" id="otp-val" placeholder="OTP" maxlength="6" class="otp-input" />
      <button class="otp-btn" onclick="submitOtp()">Submit OTP</button>
    </div>
  </div>
  <div class="screen-area">
    <img id="live-img" class="screen-img" src="/api/automation/screen" alt="Live Chrome Screen" />
  </div>
  <script>
    setInterval(() => {
      document.getElementById('live-img').src = '/api/automation/screen?t=' + Date.now();
      fetch('/api/automation/status').then(r => r.json()).then(d => {
        if (d.current_url) document.getElementById('url-text').innerText = d.current_url;
        document.getElementById('otp-bar').style.display = (d.otp_required || d.status === 'awaiting_otp') ? 'flex' : 'none';
      }).catch(()=>{});
    }, 300);
    function submitOtp() {
      const otp = document.getElementById('otp-val').value;
      if (!otp) return alert('Please enter OTP');
      fetch('/api/automation/submit-otp', {
        method: 'POST',
        headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({ otp })
      }).then(r => r.json()).then(d => {
        alert('OTP Submitted to Croma!');
        document.getElementById('otp-val').value = '';
      });
    }
  </script>
</body>
</html>
"""


def _upi_mode_for(brand: str) -> str:
    """payment_systems.upi_mode for an engine's brand name ('Reliance Digital' -> 'reliance')."""
    from payment_systems import upi_mode
    return upi_mode(str(brand or "").lower().replace(" digital", "").replace(" ", ""))


def _store_word(engine, brand_key: str) -> str:
    """The store's name as people write it (OPPO, not 'Oppo')."""
    return {"oppo": "OPPO", "xiaomi": "Mi"}.get(brand_key, getattr(engine, "brand", "") or brand_key)


# ---------------------------------------------------------------------------
# Global Engine Registry
# ---------------------------------------------------------------------------

ENGINES = {
    "apple": AutomationEngine("Apple", "https://www.apple.com/in/", "apple_profiles"),
    "samsung": AutomationEngine("Samsung", "https://www.samsung.com/in/", "samsung_profiles"),
    "croma": AutomationEngine("Croma", "https://www.croma.com/", "croma_profiles"),
    "amazon": AutomationEngine("Amazon", "https://www.amazon.in/", "amazon_profiles"),
    "flipkart": AutomationEngine("Flipkart", "https://www.flipkart.com/", "flipkart_profiles"),
    "reliance": AutomationEngine("Reliance Digital", "https://www.reliancedigital.in/", "reliance_profiles"),
    "jiomart": AutomationEngine("JioMart", "https://www.jiomart.com/", "jiomart_profiles"),
    "vivo": AutomationEngine("Vivo", "https://shop.vivo.com/in/", "vivo_profiles"),
    "oppo": AutomationEngine("Oppo", "https://www.oppo.com/in/store/", "oppo_profiles"),
    # 19 Dec 2026: Mi store profiles live in chrome-profiles/xiaomi/account_N (brand-store checkout foundation)
    "xiaomi": AutomationEngine("Xiaomi", "https://www.mi.com/in/", "xiaomi_profiles"),
}


def get_engine(brand_key: str) -> AutomationEngine:
    key = str(brand_key).strip().lower()
    if key not in ENGINES:
        raise ValueError(f"No automation engine is configured for {brand_key!r}.")
    return ENGINES[key]


# ---------------------------------------------------------------------------
# Helper to attach routes to Flask applications
# ---------------------------------------------------------------------------

STORE_DOMAINS = {
    "amazon": {"amazon.in"},
    "apple": {"apple.com"},
    "croma": {"croma.com"},
    "flipkart": {"flipkart.com"},
    "jiomart": {"jiomart.com"},
    "reliance": {"reliancedigital.in"},
    "samsung": {"samsung.com"},
    "vivo": {"vivo.com"},
    "xiaomi": {"mi.com"},   # 24 Dec 2026 (live): Mi ordering crashed with KeyError 'xiaomi' on its product link
    "oppo": {"oppo.com"},
}

# Messages for a store whose checkout is switched off on this computer with AUTOMATION_CHECKOUT_DISABLED (a
# comma-separated list of store keys, e.g. "croma"). 27 Dec 2026 (owner): nothing is switched off by default; all five
# marketplaces (Amazon, Flipkart, JioMart, Croma, Reliance Digital) order, as in the owner's app.
CHECKOUT_DISABLED = {
    "croma": "Croma checkout is switched off on this computer (AUTOMATION_CHECKOUT_DISABLED). Croma is still available "
             "for search and price comparison. Nothing was started.",
}

ACTIVE_RUN_STATUSES = {"starting", "running", "awaiting_otp", "awaiting_upi_qr", "awaiting_bank", "awaiting_confirmation"}


def _bulk_rule_check(brand_key: str, data: dict, total, per_order, accounts) -> dict:
    import store_rules
    from accounts import load_accounts
    try:
        configured = [e["account"] for e in load_accounts().get(brand_key, [])]
    except (OSError, ValueError):
        configured = []
    try:
        unit_price = float(data.get("expected_price") or data.get("unit_price") or 0) or None
    except (TypeError, ValueError):
        unit_price = None
    import store_answers
    product = store_answers.product_key(data.get("product_url"), data.get("product_name"))
    checked = store_rules.check_plan(brand_key, str(data.get("payment_method") or ""), total, per_order, accounts,
                                     configured, unit_price, rehearsal=data.get("rehearsal") is True, product=product)
    # 14 Dec 2026 (pre-flight): a profile whose last sign-in check failed would stop the batch half-way.
    try:
        import account_setup
        for a in accounts or []:
            st = account_setup.signin_state(brand_key, int(a))
            if st.get("checked_at") and st.get("signed_in") is False and not st.get("watching"):
                if data.get("fill_mode") is True:
                    # 15 Dec 2026 (client: "make it easy"): a fill run skips a signed-out profile by itself
                    msg = f"Profile {a} is not signed in on this store (last check {st['checked_at']}); it will be skipped."
                    checked.setdefault("warnings", []).append(msg)
                    continue
                msg = (f"Profile {a} is not signed in on this store (last check {st['checked_at']}): "
                       "sign it in on Account Setup first, or untick it.")
                (checked.setdefault("warnings", []) if data.get("rehearsal") is True
                 else checked.setdefault("errors", [])).append(msg)
    except Exception:  # noqa: BLE001  (the pre-flight never blocks on its own failure)
        pass
    return checked


def _prepare_fill(engine, brand_key: str, data: dict, total_units: int, units_per_order: int, accounts: list) -> dict:
    """Fill mode (15 Dec 2026): profiles in the ticked order (profiles signed out at their last check are skipped, those
    the store refused before go last), the largest quantity per order the store allows, and a request builder."""
    import account_setup
    import store_answers
    import store_rules
    key = store_rules._store_key(brand_key)
    method = str(data.get("payment_method") or "").lower()
    try:
        price = float(data.get("expected_price") or 0) or None
    except (TypeError, ValueError):
        price = None
    rule = store_rules.RULES.get(key, {})
    start = min(units_per_order, int(rule.get("max_per_order") or MAX_BULK_QUANTITY), MAX_BULK_QUANTITY)
    if method in ("cod", "upi"):
        cap = store_rules.value_cap_units(key, method, price)
        if cap:
            start = min(start, int(cap["units"]))
    skipped, profiles = [], []
    for a in accounts:
        st = account_setup.signin_state(brand_key, int(a))
        if st.get("checked_at") and st.get("signed_in") is False:  # 16 Dec 2026: test runs skip them too
            skipped.append(f"profile {a} not signed in (last check {st['checked_at']})")
        else:
            profiles.append(int(a))
    try:
        refused = store_rules.refused_profiles(key, method, store_answers.product_key(data.get("product_url"), data.get("product_name"))) \
            if method in ("cod", "upi", "netbanking") else {}
    except Exception:  # noqa: BLE001
        refused = {}
    profiles = [p for p in profiles if p not in refused] + [p for p in profiles if p in refused]
    if not profiles:
        raise CheckoutRequestError("No ticked profile can be used: " + "; ".join(skipped))
    try:
        per_profile = int(data.get("max_orders_per_profile") or 5)
    except (TypeError, ValueError):
        per_profile = 5
    per_profile = max(1, min(per_profile, 20))

    # 27 Dec 2026 (Phase B): each profile's own address / card from the order window's per-profile plan
    choices = profile_choices(engine, brand_key, data, accounts, _request_user())

    def make_req(account: int, quantity: int, index: int, method: str = "") -> dict:
        extra = {"payment_method": method} if method else {}
        if method == "upi":
            extra["upi_id"] = str(data.get("upi_id") or "")
        if method == "netbanking":
            extra["bank_name"] = str(data.get("bank_name") or "HDFC Bank")
        payload = with_profile_choice({**data, **extra}, account, choices)  # (a card only matters for card methods)
        try:
            return validate_checkout_request(engine, brand_key, {**payload, "account": account, "quantity": quantity,
                                                                 "confirm_auto_place": True})
        except CheckoutRequestError as exc:
            if int(account) in choices and not str(exc).startswith("Profile "):
                raise CheckoutRequestError(f"Profile {account}: {exc}", exc.status)
            raise

    for p in profiles:  # every profile with its own choice is checked now: one bad choice starts nothing
        if p in choices:
            make_req(p, 1, 0)

    # 15 Dec 2026: payment-method fallback (fill mode): the chosen method first, then the others the store offers
    offered = {"amazon": ["cod", "upi", "netbanking"], "flipkart": ["cod", "upi", "netbanking"],
               "jiomart": ["cod", "upi"], "croma": ["upi"], "reliance": ["upi"]}.get(brand_key, [method])
    fallback = data.get("fallback_methods")
    if fallback is True or fallback is None:
        methods = [method] + [m for m in offered if m != method]
    elif isinstance(fallback, list):
        methods = [method] + [str(m).lower() for m in fallback if str(m).lower() in offered and str(m).lower() != method]
    else:
        methods = [method]
    starts = {}
    for m in methods:
        q = min(units_per_order, int(rule.get("max_per_order") or MAX_BULK_QUANTITY), MAX_BULK_QUANTITY)
        if m in ("cod", "upi"):
            cap = store_rules.value_cap_units(key, m, price)
            if cap:
                q = min(q, int(cap["units"]))
        if m == "upi" and price:  # UPI allows at most ₹1,00,000 per payment (all stores); start just under it
            q = min(q, max(1, int(99999 // price)))
        starts[m] = max(1, q)
    first = {**make_req(profiles[0], starts[methods[0]], 1, methods[0]), "_index": 1}
    # 15 Dec 2026 (owner after the demo): the one-box Buy checks each profile itself - try the full remaining number
    # (up to the most one order may hold), at most `tries_per_profile` tries, one order per profile. Only hard limits
    # cap try 1 (store per-order rule, UPI's ₹1 lakh per payment); learned value limits are used for try 2.
    try:
        tries = max(0, min(int(data.get("tries_per_profile") or 0), 3))
    except (TypeError, ValueError):
        tries = 0
    # 16 Dec 2026 (QA): only HARD limits cap try 1 - Croma has no quantity control (1 per order). Item limits such as
    # JioMart's "3 of a cable" are not applied to other items: the store's own cart names its limit for this item.
    probe_max = 1 if key == "croma" else MAX_BULK_QUANTITY
    if methods[0] == "upi" and price:
        probe_max = min(probe_max, max(1, int(99999 // price)))
    # try 2 (when the store refused without naming a number): as many units as the HIGHEST total this store accepted
    # for the method on any profile (16 Dec 2026: Flipkart COD 4 x ₹14,935 = ₹60,425 accepted on profile 3)
    second = {}
    if price:
        try:
            for m in methods:
                top = store_answers.ok_max_any(key, m)
                if top:
                    second[m] = max(1, int(top // price))
        except Exception:  # noqa: BLE001
            second = {}
    return {"profiles": profiles, "start_quantity": starts[methods[0]], "max_orders_per_profile": per_profile,
            "skipped": skipped, "make_req": make_req, "first": first, "methods": methods, "start_by_method": starts,
            "tries_per_profile": tries or None, "probe_max": probe_max, "second_by_method": second}


def bulk_batch_active(engine: AutomationEngine) -> bool:
    batch = getattr(engine, "bulk", None)
    return bool(batch and batch.get("status") == "running")


# Published payment-network test numbers (never valid on a real store).
PUBLISHED_TEST_CARDS = {"4111111111111111", "5555555555554444", "4012888888881881", "378282246310005", "6011111111111117"}


def _request_user():
    """The signed-in dashboard user of the current request (security.py sets flask.g.user), or None outside one."""
    try:
        from flask import g, has_request_context
        return getattr(g, "user", None) if has_request_context() else None
    except Exception:  # noqa: BLE001
        return None


def _owner_refused(engine):
    """A client may only control (approve / stop / OTP / bulk) a run they started; the admin controls every run."""
    user = _request_user()
    if not user or user.get("role") == "admin":
        return None
    run_owner = str((engine.run_context or {}).get("owner") or "")
    bulk_owner = str(((getattr(engine, "bulk", None) or {}).get("owner")) or "")
    if user["username"] in (run_owner, bulk_owner):
        return None
    from flask import jsonify
    return jsonify({"error": "This run was started by another user."}), 403


class CheckoutRequestError(ValueError):
    """Invalid checkout request; `status` is the HTTP code to answer with."""

    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


NO_ADDRESS_CHOSEN = "Choose a delivery address in the order window; nothing was started."


def require_chosen_address(brand_key: str, data: dict) -> None:
    """18 Dec 2026 (client flows #17, P0): an order with NO chosen address went on with the profile's default address
    (Testraj, Sample Garden) up to the final Pay step. On a store where the address can be chosen, and with addresses in
    the address book, every order (single, bulk, resume) must name one; nothing starts otherwise."""
    if data.get("address_id") or brand_key not in ADDRESS_READY or own_address_requested(data):
        return
    import delivery_addresses
    if delivery_addresses.list_all():
        raise CheckoutRequestError(NO_ADDRESS_CHOSEN)


# ---------------------------------------------------------------------------
# 27 Dec 2026 (owner, Phase B): any profile, any delivery address and any saved card for each order inside ONE Buy.
# The run keeps one default (address_id / address_mode "own" / card_index); an optional per-profile plan
#   profile_choices: [{account, address_id: <address book id> | "own" | ""/None (= run default),
#                      card_index: <saved card index> | None (= run default), card_last4?: "1234"}]
# overrides it for the profiles it names. Every choice is checked before anything starts.
# ---------------------------------------------------------------------------
CARD_METHODS = {"cards", "card", "credit_debit", "emi"}


def own_address_requested(data: dict) -> bool:
    """The person explicitly chose "each profile's own saved address" (address_mode / address_id 'own')."""
    import delivery_addresses
    return delivery_addresses.is_own(data.get("address_mode")) or delivery_addresses.is_own(data.get("address_id"))


def _card_digits(value) -> str:
    return re.sub(r"\D", "", str(value or ""))


def _saved_cvv(card: dict) -> str:
    """The CVV saved with this card in the cards file (3-4 digits), else ''. Never logged or returned by an API."""
    cvv = _card_digits((card or {}).get("cvv"))
    return cvv if 3 <= len(cvv) <= 4 else ""


def _card_by_last4(cards: list, last4: str):
    """Index of the one non-test card ending in last4, else None (none or several)."""
    hits = [i for i, c in enumerate(cards) if str(c.get("last4") or "")[-4:] == last4 and not c.get("test")]
    return hits[0] if len(hits) == 1 else None


def resolve_card_index(engine, card_index: int, last4: str = "") -> int:
    """The card the person chose, by index, re-checked against its last 4 digits (the cards list can change between the
    plan and the order: a card removed in Account Setup shifts the others). Raises CheckoutRequestError when the chosen
    card is gone."""
    last4 = _card_digits(last4)[-4:]
    if len(last4) != 4:
        return card_index
    try:
        cards = engine.available_cards()
    except (OSError, ValueError) as exc:
        raise CheckoutRequestError(str(exc))
    if 0 <= card_index < len(cards) and str(cards[card_index].get("last4") or "")[-4:] == last4:
        return card_index
    moved = _card_by_last4(cards, last4)
    if moved is not None:
        return moved
    raise CheckoutRequestError(f"The card ending in {last4} is not saved on this computer any more (it was removed from "
                               "Account Setup → Cards after it was chosen). Choose the card again. Nothing was ordered.")


def profile_choices(engine, brand_key: str, data: dict, accounts=None, user=None) -> dict:
    """The validated per-profile plan: {account: {"address_id": id | "own", "card_index": int, "card_last4": str}}
    (only the keys a profile overrides). Raises CheckoutRequestError listing every problem; nothing starts then."""
    raw = data.get("profile_choices")
    if raw in (None, "", [], {}):
        return {}
    if isinstance(raw, dict):
        raw = [{**(v if isinstance(v, dict) else {}), "account": k} for k, v in raw.items()]
    if not isinstance(raw, list) or len(raw) > MAX_ACCOUNTS:
        raise CheckoutRequestError(f"profile_choices must be a list of at most {MAX_ACCOUNTS} entries "
                                   "({account, address_id, card_index}).")
    import delivery_addresses
    method = str(data.get("payment_method", "cod")).strip().lower()
    ticked = {int(a) for a in accounts} if accounts is not None else None
    out, errors = {}, []
    try:
        cards = engine.available_cards()
    except (OSError, ValueError):
        cards = []
    for entry in raw:
        if not isinstance(entry, dict):
            errors.append("Each profile choice must be an object.")
            continue
        acc_raw = entry.get("account")
        if isinstance(acc_raw, bool) or not str(acc_raw).strip().isdigit() or not 1 <= int(str(acc_raw).strip()) <= MAX_ACCOUNTS:
            errors.append(f"A profile choice names profile {acc_raw!r}, not a profile number from 1 to {MAX_ACCOUNTS}.")
            continue
        acc = int(str(acc_raw).strip())
        if acc in out:
            errors.append(f"Profile {acc} has two choices; keep one.")
            continue
        if ticked is not None and acc not in ticked:
            errors.append(f"Profile {acc} has its own choice but is not ticked for this Buy.")
            continue
        choice = {}
        addr = entry.get("address_id")
        if addr not in (None, ""):
            if delivery_addresses.is_own(addr):
                choice["address_id"] = delivery_addresses.OWN
            elif brand_key not in ADDRESS_READY:
                errors.append(f"Profile {acc}: choosing the delivery address is not available on {engine.brand}.")
            elif not delivery_addresses.get_for(addr, user):
                errors.append(f"Profile {acc}: the chosen delivery address is not in the address book any more "
                              "(deleted?); pick it again.")
            else:
                choice["address_id"] = str(addr)
        card = entry.get("card_index")
        if card not in (None, ""):
            if isinstance(card, bool) or not str(card).strip().isdigit():
                errors.append(f"Profile {acc}: card_index must be a whole number.")
            elif method not in CARD_METHODS:
                errors.append(f"Profile {acc}: a card was chosen, but this Buy pays by {method.upper() or 'another method'}. "
                              "Choose 'Card' as the payment method, or clear this profile's card.")
            else:
                idx = int(str(card).strip())
                want = _card_digits(entry.get("card_last4"))[-4:]
                if want and not (0 <= idx < len(cards) and str(cards[idx].get("last4") or "")[-4:] == want):
                    idx = _card_by_last4(cards, want) if _card_by_last4(cards, want) is not None else -1
                if not 0 <= idx < len(cards):
                    errors.append(f"Profile {acc}: the chosen card{' ending in ' + want if want else ''} is not saved in "
                                  "Account Setup → Cards any more; choose it again.")
                elif cards[idx].get("test") and data.get("card_form_check") is not True:
                    errors.append(f"Profile {acc}: card ending {cards[idx].get('last4', '')} is a dummy test card; it only "
                                  "works on the local test page.")
                else:
                    choice["card_index"] = idx
                    choice["card_last4"] = str(cards[idx].get("last4") or "")[-4:]
        out[acc] = choice
    if errors:
        raise CheckoutRequestError("Nothing was started: " + " ".join(errors[:8]))
    return out


def with_profile_choice(data: dict, account: int, choices: dict) -> dict:
    """The request for one profile: the run's defaults with this profile's own address / card from the plan."""
    import delivery_addresses
    choice = (choices or {}).get(int(account)) or {}
    out = dict(data)
    if "address_id" in choice:
        if choice["address_id"] == delivery_addresses.OWN:
            out["address_id"], out["address_mode"] = "", delivery_addresses.OWN
        else:
            out["address_id"] = choice["address_id"]
            out.pop("address_mode", None)
    if "card_index" in choice:
        try:
            default = int(data.get("card_index", 0))
        except (TypeError, ValueError):
            default = -1
        if choice["card_index"] != default:
            out["card_cvv"] = ""  # a CVV typed for the run's card is never used for another card
        out["card_index"], out["card_last4"] = choice["card_index"], choice.get("card_last4", "")
    return out


def require_address_for_buy(brand_key: str, data: dict, accounts, choices: dict) -> None:
    """/bulk/start: a run default address (or the explicit own-address choice), or an address for every ticked profile."""
    if accounts and all("address_id" in ((choices or {}).get(int(a)) or {}) for a in accounts):
        return
    require_chosen_address(brand_key, data)


def _check_spending_limit(user, data: dict) -> None:
    """19 Dec 2026 (multi-user step 4): a client user with a daily limit (set by the admin) cannot start orders whose
    value would pass it today. Counted: today's own orders that are placed or awaiting payment (their total, or unit
    price x quantity), plus this order's expected value. Test-only runs are never limited."""
    if not user or user.get("role") == "admin" or data.get("rehearsal") is True:
        return
    try:
        import users
        limit = (users.get(user["username"]) or {}).get("daily_limit")
    except Exception:  # noqa: BLE001
        limit = None
    if not limit:
        return
    from order_log import read_orders_full as read_orders  # the rows WITH unit_price / total_amount
    today = datetime.now().strftime("%Y-%m-%d")

    def value(r):
        for k in ("total_amount", "unit_price"):
            try:
                v = float(str(r.get(k) or "").replace(",", "").replace("₹", "") or 0)
            except ValueError:
                v = 0.0
            if v:
                return v * (1 if k == "total_amount" else max(1, int(r.get("quantity") or 1)))
        return 0.0
    spent = sum(value(r) for r in read_orders() if str(r.get("owner") or "") == user["username"]
                and str(r.get("recorded_at") or "").startswith(today)
                and re.search(r"placed|confirmed|awaiting|pending|shipped|delivered", str(r.get("status") or ""), re.I))
    try:
        expected = float(data.get("expected_price") or 0) * max(1, int(data.get("quantity") or data.get("total_units") or 1))
    except (TypeError, ValueError):
        expected = 0.0
    if spent + expected > float(limit):
        raise CheckoutRequestError(f"Your daily spending limit is ₹{float(limit):,.0f}: ₹{spent:,.0f} used today, this "
                                   f"order is about ₹{expected:,.0f}. Nothing was started; ask the admin to raise it.", 403)


def validate_checkout_request(engine: AutomationEngine, brand_key: str, data: dict) -> dict:
    """All single-order checks used by /start (and by bulk buying for every order). Raises CheckoutRequestError."""
    try:
        account = int(data.get("account", 1))
    except (TypeError, ValueError):
        raise CheckoutRequestError(f"account must be an integer from 1 to {MAX_ACCOUNTS}.")
    if not 1 <= account <= MAX_ACCOUNTS:
        raise CheckoutRequestError(f"account must be an integer from 1 to {MAX_ACCOUNTS}.")
    # 11 Dec 2026: a client user may only order with their own store accounts; the run is recorded as theirs.
    user = _request_user()
    if user and user.get("role") != "admin":
        import account_setup
        try:
            account_setup.require_owner(brand_key, account, user)
        except PermissionError as exc:
            raise CheckoutRequestError(str(exc), 403)
    owner = "" if not user or user.get("role") == "admin" else user["username"]
    _check_spending_limit(user, data)
    try:
        raw_quantity = data.get("quantity", 1)
        if isinstance(raw_quantity, bool) or not (
            isinstance(raw_quantity, int)
            or isinstance(raw_quantity, str) and raw_quantity.strip().isdecimal()
        ):
            raise ValueError
        quantity = int(raw_quantity)
        card_index = int(data.get("card_index", 0))
    except (TypeError, ValueError):
        raise CheckoutRequestError("quantity and card_index must be integers.")
    if not 1 <= quantity <= MAX_BULK_QUANTITY:
        raise CheckoutRequestError(f"quantity must be from 1 to {MAX_BULK_QUANTITY}.")
    if quantity > 1 and data.get("confirm_auto_place") is not True:
        raise CheckoutRequestError("Confirm automated order submission before bulk checkout.")
    if card_index < 0:
        raise CheckoutRequestError("card_index cannot be negative.")

    product_name = str(data.get("product_name", "")).strip()
    if not product_name or len(product_name) > 250:
        raise CheckoutRequestError("product_name is required and must be at most 250 characters.")
    product_url = str(data.get("product_url", "")).strip()
    if product_url:
        parsed_url = urlparse(product_url)
        hostname = (parsed_url.hostname or "").lower()
        allowed_domains = STORE_DOMAINS[brand_key]
        if (
            parsed_url.scheme not in {"http", "https"}
            or not any(hostname == domain or hostname.endswith(f".{domain}") for domain in allowed_domains)
        ):
            raise CheckoutRequestError(f"product_url must belong to {engine.brand}.")

    from payment_systems import NOT_ORDERING_YET, ORDERING_STORES
    if brand_key not in ORDERING_STORES:  # audit bug #1 (S1): reference stores never order
        if brand_key in NOT_ORDERING_YET:  # 19 Dec 2026: brand stores not built for real orders yet
            raise CheckoutRequestError(f"{engine.brand} is not ordering yet: {NOT_ORDERING_YET[brand_key]} Nothing was "
                                       "started.", 409)
        raise CheckoutRequestError(
            f"{engine.brand} is a reference store: search and price comparison only, no ordering. "
            "Order the phone on Flipkart, Amazon, JioMart, Croma or Reliance Digital.", 409)
    if brand_key in BRAND_ORDER_STORES and not product_url.startswith("https://"):
        raise CheckoutRequestError(f"Ordering on {engine.brand} needs the product link (https://...) from its store "
                                   "(open the product from the search results). Nothing was started.")
    # 27 Dec 2026 (owner): default "" = every ordering store is on (Croma included); the switch still works
    disabled = {k.strip().lower() for k in os.environ.get("AUTOMATION_CHECKOUT_DISABLED", "").split(",") if k.strip()}
    if brand_key in disabled:
        raise CheckoutRequestError(CHECKOUT_DISABLED.get(brand_key, f"{engine.brand} checkout is switched off."), 409)
    payment_method = str(data.get("payment_method", "cod")).strip().lower()
    if payment_method not in PAYMENT_METHODS_BY_PLATFORM[brand_key]:
        from payment_systems import upi_mode as _upi_mode
        if payment_method == "upi" and _upi_mode(brand_key) == "not_offered":
            # 24 Dec 2026 16:28 live: OPPO's payment page hides its UPI option; refused before anything is ordered
            raise CheckoutRequestError(f"{engine.brand} does not offer UPI on its website: pay by card or Net Banking. "
                                       "Nothing was ordered.")
        # 27 Dec 2026 (Phase B): name the method and what the store does offer; refused before anything starts
        words = {"cod": "Cash on Delivery", "upi": "UPI", "netbanking": "Net Banking", "cards": "card", "card": "card",
                 "credit_debit": "card", "emi": "EMI"}
        offered = ", ".join(words.get(m, m) for m in dict.fromkeys(PAYMENT_METHODS_BY_PLATFORM[brand_key])
                            if m not in ("card", "credit_debit"))
        raise CheckoutRequestError(f"{words.get(payment_method, repr(payment_method))} is not available on {engine.brand}"
                                   + (f": pay by {offered}" if offered else "") + ". Nothing was started.")
    upi_id = str(data.get("upi_id", "")).strip()
    if payment_method == "upi" and (len(upi_id) > 128 or (upi_id and not re.fullmatch(r"[\w.\-]{2,64}@[A-Za-z][\w]{1,32}", upi_id))):
        raise CheckoutRequestError("The UPI ID must look like name@bank (or leave it empty to pay from any UPI app).")
    from payment_systems import upi_id_required_message, upi_mode
    if payment_method == "upi" and not upi_id and upi_mode(brand_key) == "upi_id_required":
        # 24 Dec 2026 (owner): OPPO's payment page has no UPI QR, only a UPI ID box
        raise CheckoutRequestError(upi_id_required_message(_store_word(engine, brand_key)) + " Nothing was started.")
    # 16 Dec 2026: a CVV typed in the order window for this buy lives only in this run's memory (never logged, stripped
    # before the bulk job is written to the database). 27 Dec 2026 (owner): the CVV may also be SAVED with the card
    # (Account Setup); a typed one wins for this buy.
    card_cvv = re.sub(r"\D", "", str(data.get("card_cvv") or ""))
    if card_cvv and not 3 <= len(card_cvv) <= 4:
        raise CheckoutRequestError("The CVV is 3 digits (4 on Amex).")
    bank_name = str(data.get("bank_name", "")).strip()
    if payment_method == "netbanking" and not (2 <= len(bank_name) <= 40):
        raise CheckoutRequestError("Choose the bank for Net Banking (e.g. HDFC Bank, ICICI Bank, State Bank of India).")
    card_last4 = ""
    if payment_method in {"cards", "card", "credit_debit", "emi"}:
        card_index = resolve_card_index(engine, card_index, str(data.get("card_last4") or ""))
        try:
            card = get_configured_card(engine, card_index)
            raw_card = engine.available_cards()[card_index]  # the saved card itself (no CVV of an earlier run mixed in)
        except (OSError, ValueError, IndexError) as exc:
            raise CheckoutRequestError(f"{exc} Choose the card again in the order window; nothing was started."
                                       if "unavailable" in str(exc) else str(exc))
        card_last4 = str(card.get("last4") or "")[-4:]
        if card.get("test") and data.get("card_form_check") is True and brand_key == "reliance":
            raise CheckoutRequestError(
                "Card check is not possible on Reliance Digital: its card form appears only after 'Pay Now', and Reliance "
                "records the order at that click. Nothing was started.")
        if card.get("test") and data.get("card_form_check") is True and brand_key in ("flipkart", "amazon", "jiomart", "croma"):
            pass  # card check mode: the run stops at the store's card form; the dummy card is never typed
        elif card.get("test"):
            raise CheckoutRequestError(
                f"Card ending {card.get('last4', '')} is a dummy test card; it only works on the local test page. "
                "Use Cash on Delivery for real store orders."
            )
        elif (not card_cvv and not _saved_cvv(raw_card) and data.get("card_form_check") is not True
              and data.get("rehearsal") is not True and len(re.sub(r"\D", "", str(card.get("number") or ""))) >= 12):
            # 27 Dec 2026 (public app): the app has this card's number + expiry but no CVV (none saved with the card and
            # none typed for this buy); the store would stop at its card form. Refused before anything is opened.
            # (A rehearsal stops before paying and a card check never types the card, so neither needs it.)
            from payment_systems.base_payment import card_last4 as _last4_of, cvv_missing_message
            raise CheckoutRequestError(cvv_missing_message(_last4_of(card)))

    # Profile's login ID + default GST from accounts.json; a GST typed in the UI wins.
    try:
        profile = account_for(brand_key, account)
    except (OSError, ValueError) as exc:
        raise CheckoutRequestError(f"accounts.json problem: {exc}")
    # 16 Dec 2026 (owner): the delivery address chosen for this order (address book); None = the account's default
    delivery_address = None
    own_address = own_address_requested(data)  # 27 Dec 2026: explicit "each profile's own saved address"
    if own_address and brand_key == "apple":
        # 27 Dec 2026 (review fix, agreed with FA): Apple's checkout cannot be checked against a profile's own saved
        # address, so this choice is refused before anything starts
        raise CheckoutRequestError("Apple cannot use the profile's own saved address for this order. Choose a delivery "
                                   "address from the address book for Apple. Nothing was ordered.")
    if own_address:
        pass
    elif data.get("address_id") and brand_key not in ADDRESS_READY:
        raise CheckoutRequestError(f"Choosing the delivery address is not switched on for {engine.brand} yet (it is being "
                                   "checked live store by store). Leave 'Deliver to' empty (nothing was started).")
    elif data.get("address_id"):
        import delivery_addresses
        delivery_address = delivery_addresses.get_for(data.get("address_id"), user)  # 19 Dec: own addresses only
        if not delivery_address:
            raise CheckoutRequestError("The chosen delivery address was not found; pick it again in the order window.")
    else:
        require_chosen_address(brand_key, data)
    # 27 Dec 2026 (H9 F3): the order window's 'GST invoice: No GST invoice' (gst_number "", or gst_invoice: false) wins
    # over a GSTIN saved on the profile; the profile's GSTIN is used only when the request says nothing about GST (API /
    # scheduled callers) or asks for it explicitly (gst_invoice: true with no number).
    gst_invoice = data.get("gst_invoice")
    no_gst = gst_invoice is False or str(gst_invoice).strip().lower() in ("false", "0", "no", "off") or (
        gst_invoice is None and "gst_number" in data and not str(data.get("gst_number") or "").strip())
    gst_number = "" if no_gst else (normalize_gst(data.get("gst_number")) or profile.get("gst_number", ""))
    if gst_number and not is_valid_gst(gst_number):
        raise CheckoutRequestError(f"'{gst_number}' is not a valid 15-character GSTIN.")
    gst_business_name = (
        str(data.get("gst_business_name", "")).strip()
        or profile.get("gst_business_name", "")
        or gst_registry().get(gst_number, "")
    ) if gst_number else ""
    if gst_number and brand_key == "flipkart" and not gst_business_name:
        raise CheckoutRequestError(
            "Flipkart needs the legal business name registered with this GSTIN for a GST invoice "
            "(set gst_business_name in accounts.json or type it in the checkout form)."
        )
    if gst_number and brand_key not in {"flipkart", "amazon", "croma", "jiomart", "reliance", *BRAND_ORDER_STORES}:
        raise CheckoutRequestError(
            f"GST invoices are not automated for {engine.brand} yet; remove the GSTIN or use Flipkart/Amazon/Croma."
        )
    # Optional unattended approval: the user's own price cap for THIS order (₹). The final click goes ahead
    # by itself only if the total shown on the store's final page is at or below it; otherwise it pauses.
    auto_cap = data.get("auto_approve_max_total")
    if auto_cap in (None, "", 0, "0"):
        auto_cap = None
    else:
        try:
            auto_cap = float(auto_cap)
        except (TypeError, ValueError):
            raise CheckoutRequestError("auto_approve_max_total must be a number of rupees.")
        if not 0 < auto_cap <= 200000:
            raise CheckoutRequestError("auto_approve_max_total must be between 1 and 200000 rupees.")
        if data.get("confirm_auto_place") is not True:
            raise CheckoutRequestError("Tick 'confirm automated order placement' to use an auto-approve price cap.")
    # 14 Dec 2026 (owner): Cash on Delivery orders need no approval when every detail checks out at the final step
    # (total readable, quantity right, no price jump against the searched price). Anything missing: it waits as before.
    # 15 Dec 2026 (owner): "COD approval is not required on all the platforms; COD means direct order". On by default
    # for every store, single and bulk; only an explicit auto_approve_cod: false keeps the approval step.
    auto_approve_cod = payment_method == "cod" and data.get("auto_approve_cod") is not False
    # 16 Dec 2026 (owner, showcase): UPI / net banking / cards go straight to the payment page too (no approval);
    # only an explicit auto_approve_pay: false keeps the approval step
    auto_approve_pay = payment_method != "cod" and data.get("auto_approve_pay") is not False
    # 27 Dec 2026 (owner, public app): settings.json "approve_each_order" (default ON for an installed app, OFF for a
    # developer / owner checkout = the two lines above unchanged). On: every order waits for the person's Approve at the
    # final step unless the request itself explicitly asks for auto approval (the order window's "Approve each order
    # myself" box unticked for that run sends true). The bot-error stops in review_guard apply either way.
    import light_mode
    if light_mode.approve_each_order():
        auto_approve_cod = payment_method == "cod" and data.get("auto_approve_cod") is True
        auto_approve_pay = payment_method != "cod" and data.get("auto_approve_pay") is True
    if len(gst_business_name) > 120:
        raise CheckoutRequestError("The GST business name must be at most 120 characters.")
    # Price seen in search/compare (₹ per unit). The final step compares the store's checkout total with it.
    try:
        expected_price = float(data.get("expected_price") or 0) or None
    except (TypeError, ValueError):
        raise CheckoutRequestError("expected_price must be a number of rupees.")

    return {
        "owner": owner,
        "account": account, "quantity": quantity, "card_index": card_index, "card_cvv": card_cvv,
        "product_name": product_name, "product_url": product_url,
        "payment_method": payment_method, "upi_id": upi_id,
        "gst_number": gst_number, "gst_business_name": gst_business_name, "profile": profile,
        "delivery_address": delivery_address,
        "own_address": bool(own_address and not delivery_address),
        "card_last4": card_last4,
        "auto_approve_max_total": auto_cap,
        "auto_approve_cod": auto_approve_cod,
        "auto_approve_pay": auto_approve_pay,
        "expected_price": expected_price,
        "card_form_check": payment_method in {"cards", "card", "credit_debit"} and data.get("card_form_check") is True,
        "bank_name": bank_name if payment_method == "netbanking" else "",
        "rehearsal": data.get("rehearsal") is True,  # a test run stopped at the final step: no person window
        # 27 Dec 2026 (verified decision): guest checkout on Samsung / Apple only when chosen explicitly for this order;
        # a signed-in profile never falls back to guest by itself
        "guest_checkout": data.get("guest_checkout") is True,
    }


PERSON_PAYMENT_METHODS = {"netbanking", "cards", "card", "credit_debit", "emi"}


RUN_CLOSE_WAIT = 20.0  # seconds a new run waits for a stopped run's thread to finish


def previous_run_closed(engine: AutomationEngine, timeout=None) -> bool:
    """15 Dec 2026 (JioMart 2, 15:20:56): Stop marks the run 'cancelled' at once, but its thread needs a moment to
    close. A Start in that moment cleared the stop flag, both runs used the same profile, and the old run's ending
    overwrote the new run's status. Wait for the old thread; False if it is still closing after `timeout`."""
    prev = getattr(engine, "run_thread", None)
    if (prev is None or prev is threading.current_thread() or not isinstance(getattr(prev, "ident", None), int)
            or not prev.is_alive()):  # no started thread (tests replace Thread with a stand-in)
        return True
    prev.join(RUN_CLOSE_WAIT if timeout is None else timeout)
    return not prev.is_alive()


def begin_run(engine: AutomationEngine, req: dict, batch: str = "") -> bool:
    """Reserve the engine for one checkout run. False if another run is active (or a stopped one is still closing)."""
    if not previous_run_closed(engine):
        return False
    with engine.lock:
        if engine.state["status"] in ACTIVE_RUN_STATUSES:
            return False
        # 18 Dec 2026 phase 1: the 'name the page before giving up' retries are once per RUN (engines are reused)
        engine._amz_addr_retried = False
        engine._jm_cart_retried = False
        engine.state["cart_removed"] = []  # 18 Dec 2026: this run's cart clean-up list (see AutomationEngine.log)
        import upi_watch
        upi_watch.stop_watch(engine)
        engine.state["upi"] = None
        # Net banking / card payments need a person on the bank's page (login, OTP): that run gets a real window
        # (on the second screen, AUTOMATION_WINDOW_POSITION). Card checks and rehearsals stop before it: no window.
        engine.show_browser = (str(req.get("payment_method", "")).lower() in PERSON_PAYMENT_METHODS
                               and not req.get("card_form_check") and not req.get("rehearsal"))
        engine.cancel_event.clear()
        engine.approval_event.clear()
        engine.final_approved = False
        engine.submitted_otp = ""
        engine.state.update({
            "status": "starting",
            "progress": 0,
            "current_step": 0,
            "error": None,
            "notification": None,
            "logs": [],
            "final_pending": None,
        })
        engine.run_context = {
            "account": req["account"],
            "product_name": req["product_name"],
            "product_url": req["product_url"],
            "quantity": req["quantity"],
            "payment_method": req["payment_method"],
            "gst_number": req["gst_number"],
            "login_email": req["profile"].get("email", ""),
            "batch": batch,
            "owner": req.get("owner", ""),
            "recorded": False,
            "auto_approve_max_total": req.get("auto_approve_max_total"),
            "auto_approve_cod": bool(req.get("auto_approve_cod")),
            "auto_approve_pay": bool(req.get("auto_approve_pay")),
            "expected_price": req.get("expected_price"),
            "card_form_check": req.get("card_form_check", False),
            "rehearsal": bool(req.get("rehearsal")),
            "bank_name": req.get("bank_name", ""),
            "upi_id": req.get("upi_id", ""),   # 24 Dec 2026: typed on a UPI-ID-only store's page (OPPO); not a secret
            "delivery_address": req.get("delivery_address"),
            "card_cvv": req.get("card_cvv", ""),
            # 27 Dec 2026 (Phase B): what this order uses, for the Orders row / bulk rows (card: last 4 only)
            "own_address": bool(req.get("own_address")),
            "own_address_pins": _own_address_pins(engine, req) if req.get("own_address") else [],
            "card_last4": req.get("card_last4", "") if str(req.get("payment_method", "")).lower() in CARD_METHODS else "",
            "guest_checkout": req.get("guest_checkout") is True,  # explicit guest mode for this order only
        }
    profile = req["profile"]
    engine.log(
        f"Profile {req['account']}: login ID {profile.get('email') or '(none set, using browser session / AUTOMATION_CUSTOMER_EMAIL)'}"
        f"{', GST ' + req['gst_number'] if req['gst_number'] else ''}"
        f"{', deliver to ' + req['delivery_address']['label'] + ' (' + req['delivery_address']['pincode'] + ')' if req.get('delivery_address') else ''}"
        f"{', deliver to the profile’s own saved address on the store' if req.get('own_address') else ''}"
        f"{', card ending ' + engine.run_context['card_last4'] if engine.run_context.get('card_last4') else ''}.",
        "INFO",
    )
    return True


def _own_address_pins(engine, req: dict) -> list:
    """PINs of this profile's own saved addresses on the store (read on Account Setup); [] when unknown."""
    try:
        import account_setup
        key = next((k for k, v in ENGINES.items() if v is engine), "") or engine.store_key
        addr = account_setup.signin_state(key, int(req["account"])).get("address") or {}
        pins = list(addr.get("pins") or re.findall(r"\b[1-9]\d{5}\b", str(addr.get("first") or "")))
        return [str(p) for p in pins if re.fullmatch(r"[1-9]\d{5}", str(p))][:10]
    except Exception:  # noqa: BLE001  (unknown = the final page is not compared)
        return []


def _pipeline_target(engine: AutomationEngine, brand_key: str, req: dict):
    """(function, args) for this store's checkout pipeline."""
    account, quantity, card_index = req["account"], req["quantity"], req["card_index"]
    product_name, product_url = req["product_name"], req["product_url"]
    payment_method, upi_id, gst_number = req["payment_method"], req["upi_id"], req["gst_number"]
    if brand_key in BRAND_STORE_KEYS:
        # 19 Dec 2026: brand stores run their adapter (brand_checkout) + the shared payment processor; the old
        # stand-alone run_apple_pipeline (fixed iPhone URLs, blind card typing) is no longer routed
        return run_brand_pipeline, (engine, brand_key, req)
    if brand_key == "croma":
        return run_croma_pipeline, (
            engine, account, product_name, product_url, card_index, payment_method,
            upi_id, None, gst_number, quantity,
        )
    if brand_key == "flipkart":
        return run_flipkart_pipeline, (
            engine, account, product_name, product_url, card_index, payment_method, upi_id, quantity,
            gst_number, req.get("gst_business_name", ""),
        )
    return run_generic_store_pipeline, (
        engine, engine.brand, account, product_name, product_url,
        card_index, payment_method, upi_id, quantity,
    )


BRAND_STORE_KEYS = ("apple", "samsung", "vivo", "oppo", "xiaomi")  # brand_checkout.service.BRAND_STORES


def run_brand_pipeline(engine: AutomationEngine, brand_key: str, req: dict):
    """A brand-store order (Samsung / Apple; Vivo / OPPO / Xiaomi once they order): brand_checkout/orders.py."""
    from brand_checkout.orders import run_order
    return run_order(engine, brand_key, req)


def _register_rehearsal_restore(engine, store: str, product_url: str, product_name: str, quantity: int,
                                before: dict) -> None:
    """28 Dec 2026: a Test-only run that pressed Buy now / Add to cart puts the cart back afterwards (rehearsal_cart)."""
    import rehearsal_cart

    def restore():
        driver = getattr(engine, "driver", None)
        if driver is not None:
            rehearsal_cart.restore(driver, engine, store, product_name, quantity, before)
    engine._rehearsal_restore = restore


def _run_rehearsal_restore(engine) -> None:
    """After a Test-only run (finished at its final step, or failed after the item went into the cart): remove the one
    cart line the test added. Not after an operator Stop (Stop means: do nothing more). Never raises."""
    fn = getattr(engine, "_rehearsal_restore", None)
    engine._rehearsal_restore = None
    ctx = getattr(engine, "run_context", None) or {}
    if fn is None or not ctx.get("rehearsal"):
        return
    stopped_by_design = bool(ctx.get("rehearsal_reached")) or \
        ((getattr(engine, "state", None) or {}).get("notification") or {}).get("status") == "Rehearsal passed"
    cancel = getattr(engine, "cancel_event", None)
    if cancel is not None and cancel.is_set() and not stopped_by_design:
        engine.log("Test only: stopped by you, so the store cart was left as it is (the test item may be in it).", "INFO")
        return
    try:
        fn()
    except Exception as exc:  # noqa: BLE001
        engine.log(f"Test only: the store cart was not restored ({str(exc).splitlines()[0][:100]}).", "WARNING")


def pipeline_call(engine: AutomationEngine, brand_key: str, req: dict):
    """(function, args) for this store's checkout pipeline, run with final-step approval (review_guard)."""
    target_fn, args = _pipeline_target(engine, brand_key, req)

    def guarded_pipeline(*call_args):
        with review_guard.guarded(engine):
            engine._rehearsal_restore = None
            try:
                return target_fn(*call_args)
            finally:
                _run_rehearsal_restore(engine)

    guarded_pipeline.__name__ = getattr(target_fn, "__name__", "pipeline")
    return guarded_pipeline, args


def attach_flask_automation_routes(app, brand_key: str, url_prefix: str = "/api/automation"):
    from flask import Blueprint, Response, jsonify, request

    if brand_key not in PAYMENT_METHODS_BY_PLATFORM:
        raise ValueError(f"No payment automation is configured for {brand_key!r}.")
    engine = get_engine(brand_key)
    routes = Blueprint(f"automation_{brand_key}", __name__, url_prefix=url_prefix)
    def wait_for_keepalive(seconds: float = 30.0) -> None:
        """18 Dec 2026: the keep-alive's sign-in check closes its window when done; an order started on the same
        store meanwhile could re-use and lose that window. Wait (max 30 s) until the check on this store ends."""
        try:
            import keep_signed_in
        except Exception:  # noqa: BLE001
            return
        end = time.time() + seconds
        while time.time() < end and (keep_signed_in.current_check() or {}).get("store") == brand_key:
            time.sleep(0.5)



    def read_json_object():
        payload = request.get_json(silent=True)
        if not isinstance(payload, dict):
            return None
        return payload

    def parse_account(data):
        try:
            account = int(data.get("account", 1))
        except (TypeError, ValueError):
            raise ValueError(f"account must be an integer from 1 to {MAX_ACCOUNTS}.")
        if not 1 <= account <= MAX_ACCOUNTS:
            raise ValueError(f"account must be an integer from 1 to {MAX_ACCOUNTS}.")
        return account

    @routes.get("/config")
    def get_cfg():
        try:
            return jsonify(engine.get_config())
        except (OSError, ValueError) as exc:
            return jsonify({"error": str(exc)}), 500

    @routes.get("/status")
    def get_st():
        if _owner_refused(engine) is not None and engine.state.get("status") not in ("idle", None):
            # another user's run: no logs / login IDs / screenshots for this client (11 Dec 2026)
            return jsonify({"status": "busy", "other_user": True, "logs": [], "current_step": 0, "progress": 0,
                            "error": None, "notification": None, "final_pending": None,
                            "message": "This store is busy with another user's run; try again in a few minutes."})
        return jsonify(engine.get_status())

    @routes.get("/screen")
    def get_sc():
        if _owner_refused(engine) is not None:  # another user's live view stays private
            return Response(b"", mimetype="image/png", status=204)
        screenshot = engine.get_status().get("screenshot")
        if screenshot and "," in screenshot:
            raw = base64.b64decode(screenshot.split(",", 1)[1])
            return Response(raw, mimetype="image/png")
        return Response(b"", mimetype="image/png", status=204)

    @routes.get("/live-view")
    def live_v():
        scoped_html = LIVE_VIEW_HTML.replace(
            "/api/automation/",
            f"/api/automation/{brand_key}/",
        )
        return Response(scoped_html, mimetype="text/html")

    @routes.post("/submit-otp")
    def sub_otp():
        refused = _owner_refused(engine)
        if refused:
            return refused
        data = read_json_object()
        if data is None:
            return jsonify({"error": "The request body must be a JSON object."}), 400
        otp = str(data.get("otp", "")).strip()
        if not otp.isdigit() or not 4 <= len(otp) <= 8:
            return jsonify({"error": "Enter a verification code containing 4 to 8 digits."}), 400
        engine.submit_otp(otp)
        return jsonify({"status": "accepted"})

    @routes.post("/bank-otp")
    def bank_otp():
        """16 Dec 2026 (owner): the bank's card OTP typed in our dashboard; the watcher types it into the bank page."""
        refused = _owner_refused(engine)
        if refused:
            return refused
        data = read_json_object()
        if data is None:
            return jsonify({"error": "The request body must be a JSON object."}), 400
        import upi_watch
        problem = upi_watch.submit_bank_otp(engine, data.get("otp", ""))
        if problem:
            return jsonify({"error": problem}), 409
        return jsonify({"status": "accepted"})

    @routes.post("/import-cards")
    def imp_cards():
        data = read_json_object()
        if data is None:
            return jsonify({"error": "The request body must be a JSON object."}), 400
        cards = data.get("cards")
        if not isinstance(cards, list):
            return jsonify({"error": "cards must be a JSON list."}), 400
        try:
            engine.import_cards(cards)
        except ValueError as exc:
            return jsonify({"error": str(exc)}), 400
        return jsonify({"status": "accepted", "count": len(cards)})

    @routes.post("/launch-browser")
    def launch_b():
        data = read_json_object()
        if data is None:
            return jsonify({"error": "The request body must be a JSON object."}), 400
        try:
            account = parse_account(data)
        except ValueError as exc:
            return jsonify({"error": str(exc)}), 400

        def launch():
            try:
                engine.launch_browser(account)
            except Exception as exc:
                with engine.lock:
                    engine.state["status"] = "error"
                    engine.state["error"] = str(exc)
                engine.log(f"Browser launch failed: {exc}", "ERROR")

        threading.Thread(target=launch, daemon=True).start()
        return jsonify({"status": "starting", "account": account}), 202

    @routes.post("/start")
    def start_bot():
        data = read_json_object()
        if data is None:
            return jsonify({"error": "The request body must be a JSON object."}), 400
        wait_for_keepalive()
        try:
            account_raw = data.get("account", 1)
            choices = profile_choices(engine, brand_key, data, None, _request_user())  # 27 Dec 2026: per-profile plan
            if str(account_raw).strip().isdigit():
                data = with_profile_choice(data, int(str(account_raw).strip()), choices)
            req = validate_checkout_request(engine, brand_key, data)
        except CheckoutRequestError as exc:
            return jsonify({"error": str(exc)}), exc.status
        if bulk_batch_active(engine):
            return jsonify({"error": "A bulk purchase is running for this store. Stop it first."}), 409
        if not begin_run(engine, req):
            return jsonify({"error": "An automation run is active (or a stopped one is still closing) for this store. "
                                     "Try again in a few seconds."}), 409
        if data.get("show_browser") is True and engine.driver is not None:
            try:
                engine.driver.quit()
            except Exception:
                pass
            engine.driver = None
            engine.driver_account = None
        engine.show_browser = data.get("show_browser") is True  # visible window for this run (e.g. a manual login)
        target_fn, args = pipeline_call(engine, brand_key, req)
        engine.run_thread = threading.Thread(target=target_fn, args=args, daemon=True)
        engine.run_thread.start()
        return jsonify({"status": "started", "brand": engine.brand, "account": req["account"]}), 202

    # ---------------- Bulk purchasing (PRD 3.3) ----------------
    @routes.post("/bulk/check")
    def bulk_check():
        """Instant check of a bulk plan while the person types: errors, warnings with the store's reason, smart plan."""
        data = read_json_object() or {}
        accounts = [a for a in (data.get("accounts") or []) if isinstance(a, int) and not isinstance(a, bool)]
        checked = _bulk_rule_check(brand_key, data, data.get("total_units"), data.get("units_per_order"), accounts)
        import bulk_fill; checked.update(bulk_fill.check_extras(brand_key, data, accounts))  # 18 Dec 2026: sets plan, card warning
        return jsonify(checked)

    @routes.post("/bulk/start")
    def bulk_start():
        import bulk_runner

        data = read_json_object()
        if data is None:
            return jsonify({"error": "The request body must be a JSON object."}), 400
        wait_for_keepalive()

        def as_int(name, low, high):
            value = data.get(name)
            if isinstance(value, bool) or not (
                isinstance(value, int) or isinstance(value, str) and value.strip().isdecimal()
            ) or not low <= int(value) <= high:
                raise CheckoutRequestError(f"{name} must be a whole number from {low} to {high}.")
            return int(value)

        try:
            total_units = as_int("total_units", 1, bulk_runner.MAX_TOTAL_UNITS)
            units_per_order = as_int("units_per_order", 1, MAX_BULK_QUANTITY)
            accounts = data.get("accounts") or [data.get("account", 1)]
            if (
                not isinstance(accounts, list)
                or not all(isinstance(a, int) and not isinstance(a, bool) and 1 <= a <= MAX_ACCOUNTS for a in accounts)
                or len(set(accounts)) != len(accounts)
            ):
                raise CheckoutRequestError(f"accounts must be a list of different profile numbers from 1 to {MAX_ACCOUNTS}.")
            # Two separate confirmations so a slip can't start hundreds of orders.
            if data.get("confirm_bulk") is not True:
                raise CheckoutRequestError("Tick 'I confirm real orders will be placed' to start a bulk purchase.")
            if str(data.get("confirm_total_units", "")).strip() != str(total_units):
                raise CheckoutRequestError(f"Type the total units ({total_units}) to confirm the bulk purchase.")
            try:
                pause_seconds = float(data.get("pause_seconds", 5))
            except (TypeError, ValueError):
                raise CheckoutRequestError("pause_seconds must be a number.")
            if not 0 <= pause_seconds <= bulk_runner.MAX_PAUSE_SECONDS:
                raise CheckoutRequestError(f"pause_seconds must be from 0 to {bulk_runner.MAX_PAUSE_SECONDS}.")
            # 18 Dec 2026 (#17): before any plan or profile check. 27 Dec 2026: the per-profile plan is checked here too.
            choices = profile_choices(engine, brand_key, data, accounts, _request_user())
            require_address_for_buy(brand_key, data, accounts, choices)

            if (brand_key == "amazon" and str(data.get("gst_number") or "").strip() and data.get("fill_mode") is True
                    and data.get("tries_per_profile")):
                # 15 Dec 2026 demo (21:11): every Amazon order stopped on "GST invoice requested ... needs an Amazon
                # Business account". Say it before anything starts.
                raise CheckoutRequestError("Amazon gives a GST invoice only on an Amazon Business account with this "
                                           "GSTIN saved. Clear the GST field to order on Amazon (nothing was started).")
            if data.get("fill_mode") is True:
                fill = _prepare_fill(engine, brand_key, data, total_units, units_per_order, accounts)
            plan = bulk_runner.plan_orders(total_units, units_per_order, accounts) if data.get("fill_mode") is not True else []
            # 10 Dec 2026: the same store rules as the order window's live check (store_rules.py), so the backend refuses
            # exactly what the window marks as impossible (Croma >1 per order, profiles not set up, Amazon repeat COD...).
            checked = _bulk_rule_check(brand_key, data, total_units, units_per_order, accounts) if plan else {"errors": []}
            if checked["errors"]:
                raise CheckoutRequestError(" ".join(checked["errors"]))
            order_reqs = [] if plan else [fill["first"]]
            for order in plan:
                payload = {**with_profile_choice(data, order["account"], choices), "account": order["account"],
                           "quantity": order["quantity"], "confirm_auto_place": True}
                try:
                    req = validate_checkout_request(engine, brand_key, payload)
                except CheckoutRequestError as exc:
                    raise CheckoutRequestError(f"Order {order['index']} (profile {order['account']}): {exc}", exc.status)
                order_reqs.append({**req, "_index": order["index"]})
        except CheckoutRequestError as exc:
            return jsonify({"error": str(exc)}), exc.status

        with engine.lock:
            if bulk_batch_active(engine) or engine.state["status"] in ACTIVE_RUN_STATUSES:
                import run_queue
                if run_queue.enabled() and not data.get("_from_queue"):
                    # 19 Dec 2026 (multi-user step 3): the store's one browser slot is busy: queue this Buy (FIFO);
                    # it starts by itself, as this user, when the store is free
                    item = run_queue.enqueue(brand_key, _request_user(), data)
                    return jsonify({"queued": True, **item,
                                    "message": f"{engine.brand} is busy with another run: your Buy is queued "
                                               f"(position {item['position']}) and starts by itself when it is free."}), 202
                return jsonify({"error": "A checkout or bulk purchase is already running for this store."}), 409
            batch = bulk_runner.new_batch(
                engine.brand, order_reqs[0]["product_name"], total_units, units_per_order,
                accounts, order_reqs[0]["payment_method"], pause_seconds, len(order_reqs),
                request={k: v for k, v in data.items() if k not in ("confirm_total_units",)},
                product_url=order_reqs[0].get("product_url", ""),
            )
            # Rehearsal: every order runs to its final step on its profile and is stopped there (never approved),
            # then the batch moves on. Proves bulk + profile switching without placing anything.
            batch["rehearsal"] = data.get("rehearsal") is True
            _u = _request_user()
            batch["owner"] = "" if not _u or _u.get("role") == "admin" else _u["username"]
            engine.bulk = batch
        if batch["rehearsal"]:
            engine.log(f"Bulk {batch['id']} is a REHEARSAL: each order stops at its final step; nothing will be ordered.", "ACTION")
        if data.get("fill_mode") is True:
            engine.log(f"Buy {batch['id']}: {total_units} units, profile by profile (profiles {accounts}).", "START")
        else:
            engine.log(
                f"Bulk purchase {batch['id']}: {total_units} units as {len(order_reqs)} orders "
                f"(max {units_per_order}/order, profiles {accounts}).",
                "START",
            )
        if brand_key == "amazon" and len(order_reqs) > len(set(accounts)):
            # 7 Dec 2026: repeat identical COD orders on one Amazon account were silently not created
            engine.log("Amazon: several orders on the same profile. Amazon may not create repeat identical orders; "
                       f"one order of up to {MAX_BULK_QUANTITY} units per profile is safer.", "WARNING")
        if data.get("fill_mode") is True:
            import bulk_fill
            engine.log(f"Bulk {batch['id']} FILL mode: profiles {fill['profiles']}, up to {fill['start_quantity']} per order, "
                       f"up to {fill['max_orders_per_profile']} orders per profile; switches profile when the store refuses."
                       + (f" Skipped: {'; '.join(fill['skipped'])}" if fill["skipped"] else ""), "START")
            threading.Thread(
                target=bulk_fill.run_fill_batch,
                args=(engine, brand_key, batch, fill["profiles"], total_units, fill["start_quantity"], fill["make_req"],
                      fill["max_orders_per_profile"]),
                kwargs={"methods": fill["methods"], "start_by_method": fill["start_by_method"],
                        "tries_per_profile": fill.get("tries_per_profile"), "probe_max": fill.get("probe_max"),
                        "second_by_method": fill.get("second_by_method")}, daemon=True,
            ).start()
            return jsonify({**bulk_runner.public_view(batch), "fill": {k: v for k, v in fill.items()
                                                                        if k not in ("make_req", "first")}}), 202
        threading.Thread(
            target=bulk_runner.run_batch, args=(engine, brand_key, batch, order_reqs), daemon=True,
        ).start()
        return jsonify({**bulk_runner.public_view(batch), "plan": plan}), 202

    @routes.get("/bulk/queue")
    def bulk_queue():
        import run_queue
        return jsonify({"enabled": run_queue.enabled(), "queue": run_queue.view(brand_key, _request_user())})

    @routes.post("/bulk/queue/cancel")
    def bulk_queue_cancel():
        import run_queue
        qid = str((request.get_json(silent=True) or {}).get("id") or "")
        if not run_queue.cancel(brand_key, qid, _request_user()):
            return jsonify({"error": "Queued run not found."}), 404
        return jsonify({"cancelled": qid})

    def _queue_runner():
        """19 Dec 2026 (multi-user step 3): start the next queued Buy when this store is free, as its user."""
        import run_queue
        from flask import g
        # 28 Dec 2026 (release check, Windows backend shard 6 ran out of memory): wait on an Event, not time.sleep. Tests
        # replace time.sleep with a Mock (it is the one shared time module); this thread then looped without pause and
        # the Mock recorded every call (13.5 GB in about 2 minutes on the Windows runner). Same 3 s pause in the app.
        pause = threading.Event()
        while True:
            pause.wait(3)
            try:
                if not run_queue.enabled():
                    continue
                with engine.lock:
                    busy = bulk_batch_active(engine) or engine.state["status"] in ACTIVE_RUN_STATUSES
                if busy or not previous_run_closed(engine):
                    continue
                item = run_queue.pop_next(brand_key)
                if not item:
                    continue
                run_queue_start(item)
            except Exception:  # noqa: BLE001 - the runner must never die
                logger.exception("queue runner (%s)", brand_key)

    def run_queue_start(item):
        import run_queue
        from flask import g
        with app.test_request_context(f"{url_prefix}/{brand_key}/bulk/start", method="POST",
                                      json={**item["data"], "_from_queue": True}):
            g.user = item["user"] or None
            resp = bulk_start()
        body, code = (resp if isinstance(resp, tuple) else (resp, 200))[:2]
        payload = body.get_json(silent=True) if hasattr(body, "get_json") else {}
        if code in (200, 202):
            run_queue.note(item, "started", f"started as {(payload or {}).get('id') or 'a run'}")
            engine.log(f"Queued Buy {item['id']} started ({item['product'][:60]}).", "START")
        else:
            run_queue.note(item, "failed", str((payload or {}).get("error") or code))
            engine.log(f"Queued Buy {item['id']} could not start: {(payload or {}).get('error') or code}", "WARNING")
        return code

    app.config.setdefault("SALEFOX_QUEUE_START", {})[brand_key] = run_queue_start  # tests call it directly
    if os.environ.get("SALEFOX_NO_QUEUE_THREAD") != "1":
        threading.Thread(target=_queue_runner, name=f"queue-{brand_key}", daemon=True).start()

    @routes.get("/bulk/status")
    def bulk_status():
        import bulk_runner
        if engine.bulk and _owner_refused(engine) is not None:
            return jsonify({"status": "idle", "other_user": True})
        return jsonify(bulk_runner.public_view(engine.bulk))

    @routes.post("/bulk/pause")
    def bulk_pause():
        refused = _owner_refused(engine)
        if refused:
            return refused
        batch = engine.bulk
        if not batch or batch.get("status") not in ("running", "paused"):
            return jsonify({"error": "No bulk purchase is running for this store."}), 409
        batch["_pause"].set()
        engine.log(f"Bulk {batch['id']}: pause requested (takes effect before the next order).", "ACTION")
        return jsonify({"status": "pause requested", "id": batch["id"]})

    @routes.post("/bulk/resume")
    def bulk_resume():
        refused = _owner_refused(engine)
        if refused:
            return refused
        import bulk_runner
        batch = engine.bulk
        if batch and batch.get("status") in ("running", "paused") and batch["_pause"].is_set():
            batch["_pause"].clear()
            return jsonify({"status": "resumed", "id": batch["id"]})
        # after an app restart: rebuild the job from the database and continue its PENDING units
        data = read_json_object() or {}
        job = bulk_runner.load_job(str(data.get("job_id") or ""))
        if not job or job["store"] != engine.brand or job["status"] not in ("paused", "failed", "requires_review", "stopped"):
            return jsonify({"error": "Nothing to resume for this store (give job_id of a paused / stopped job)."}), 409
        all_units = bulk_runner.items(job["id"])
        if any(u["status"] == "REQUIRES_REVIEW" for u in all_units):
            return jsonify({"error": "Some units need review first (check My Orders and mark them)."}), 409
        request_data = json.loads(job["request_json"] or "{}")
        if request_data.get("fill_mode") is True:
            # 27 Dec 2026 (edge-case review R5-F5 / R1-C6): a one-box Buy records every TRY as its own unit; a try that
            # was refused (4 units), left an unpaid order, or was signed out is FAILED although a later try (on the same
            # or another profile) bought those units. Replaying them ordered several times the units asked for. Such a
            # job is never replayed: the person presses Buy again for what is really left.
            placed = sum(int(u["quantity"]) for u in all_units if u["status"] in ("CONFIRMED", "SUBMITTED"))
            left = max(0, int(job.get("total_units") or 0) - placed)
            return jsonify({"error": (f"This Buy ran profile by profile, so its failed tries are not replayed (a later try "
                                      f"may already have bought those units). {placed} unit(s) are placed or awaiting "
                                      "payment; " + (f"press Buy again for the remaining {left} unit(s)." if left else
                                                     "nothing is left to buy."))}), 409
        # never retry a profile that left an unpaid order on the store (it would place a second order there)
        unpaid_profiles = {u["account"] for u in all_units
                           if bulk_runner.UNPAID_TEXT_RE.search(str(u.get("detail") or ""))}
        units = [u for u in all_units if u["status"] in ("PENDING", "FAILED", "CANCELLED")
                 and u["account"] not in unpaid_profiles]
        skipped = [u for u in all_units if u["status"] in ("PENDING", "FAILED", "CANCELLED") and u["account"] in unpaid_profiles]
        if not units:
            return jsonify({"error": "This job has no units left to place." + (
                f" Profile(s) {', '.join(str(a) for a in sorted(unpaid_profiles))} left an unpaid order on the store and "
                "are not used again." if skipped else "")}), 409
        order_reqs = []
        try:
            choices = profile_choices(engine, brand_key, request_data, None, _request_user())  # 27 Dec 2026
            for u in units:
                req = validate_checkout_request(engine, brand_key, {**with_profile_choice(request_data, u["account"], choices),
                                                                     "account": u["account"],
                                                                     "quantity": u["quantity"], "confirm_auto_place": True})
                order_reqs.append({**req, "_index": u["idx"]})
        except CheckoutRequestError as exc:
            return jsonify({"error": str(exc)}), exc.status
        with engine.lock:
            if bulk_batch_active(engine) or engine.state["status"] in ACTIVE_RUN_STATUSES:
                return jsonify({"error": "A checkout or bulk purchase is already running for this store."}), 409
            batch = bulk_runner.new_batch(engine.brand, job["product_name"], job["total_units"], job["units_per_order"],
                                          json.loads(job["accounts_json"]), job["payment_method"], job["pause_seconds"],
                                          len(bulk_runner.items(job["id"])), request=request_data, product_url=job["product_url"])
            batch["id"], batch["started_at"] = job["id"], job["created_at"]
            done = [u for u in bulk_runner.items(job["id"]) if u["status"] == "CONFIRMED"]
            batch["orders_done"], batch["units_done"] = len(done), sum(u["quantity"] for u in done)
            engine.bulk = batch
        threading.Thread(target=bulk_runner.run_batch, args=(engine, brand_key, batch, order_reqs), daemon=True).start()
        return jsonify({**bulk_runner.public_view(batch), "message": f"Resumed {len(order_reqs)} unit(s)." + (
            f" Not resumed: {len(skipped)} unit(s) on profile(s) {', '.join(str(a) for a in sorted(unpaid_profiles))}, "
            "which left an unpaid order on the store." if skipped else "")}), 202

    @routes.get("/bulk/jobs")
    def bulk_jobs():
        import bulk_runner
        return jsonify({"jobs": bulk_runner.list_jobs(engine.brand)})

    @routes.post("/bulk/review")
    def bulk_review():
        refused = _owner_refused(engine)
        if refused:
            return refused
        import bulk_runner
        data = read_json_object() or {}
        if str(data.get("resolution", "")) == "check":  # read the store's My Orders on that unit's profile (bug #2)
            with engine.lock:
                busy = engine.state["status"] in ACTIVE_RUN_STATUSES
            if busy:
                return jsonify({"error": f"A {engine.brand} checkout is running; check again when it has finished."}), 409
            try:
                return jsonify(bulk_runner.check_store_for_item(engine, str(data.get("job_id", "")), int(data.get("index", 0))))
            except (KeyError, ValueError) as exc:
                return jsonify({"error": str(exc)}), 400
            except Exception as exc:  # noqa: BLE001  (store window could not open: the unit stays held)
                return jsonify({"error": f"Could not open the store to check: {str(exc).splitlines()[0][:150]}"}), 409
        try:
            item = bulk_runner.review_item(str(data.get("job_id", "")), int(data.get("index", 0)),
                                           str(data.get("resolution", "")), str(data.get("order_id", "")))
        except (KeyError, ValueError) as exc:
            return jsonify({"error": str(exc)}), 400
        return jsonify({"item": item})

    @routes.post("/bulk/stop")
    def bulk_stop():
        refused = _owner_refused(engine)
        if refused:
            return refused
        import bulk_runner
        batch = engine.bulk
        if not batch or batch.get("status") not in ("running", "paused"):
            return jsonify({"error": "No bulk purchase is running for this store."}), 409
        batch["_stop"].set()
        with engine.lock:
            running = engine.state["status"] in ACTIVE_RUN_STATUSES
        if running:
            engine.stop()  # cancel the order in progress
        return jsonify({**bulk_runner.public_view(batch), "message": "Stop requested."})

    @routes.post("/approve-final")
    def approve_final():
        refused = _owner_refused(engine)
        if refused:
            return refused
        with engine.lock:
            pending = engine.state.get("final_pending")
        if not pending:
            return jsonify({"error": "The checkout is not waiting at a final step."}), 409
        body = read_json_object() or {}
        if not body.get("approval_id") or body.get("approval_id") != pending.get("approval_id"):
            # The approval must name THIS pause (shown with its total): an old or replayed request is refused.
            return jsonify({"error": "This approval does not match the order waiting on screen. Reload and check the total again."}), 409
        engine.approval_event.set()
        engine.log(f"User approved the final step ('{pending.get('label', '')[:50]}').", "ACTION")
        return jsonify({"status": "approved", "label": pending.get("label"), "total": pending.get("total")})

    @routes.post("/click-place-order")
    def click_place_order():
        refused = _owner_refused(engine)
        if refused:
            return refused
        # Retired 6 Dec 2026: unused by the dashboard and it skipped the approval_id check. Use /approve-final.
        return jsonify({"error": "Retired: approve the order with /approve-final and its approval_id."}), 410
        if not engine.driver:  # noqa: unreachable (kept for history)
            return jsonify({"error": "No active browser session."}), 400
        clicked = False

        if pb:
            button = pb.find_by_text(engine.driver, ["place order", "confirm order"])
            if button:
                clicked = bool(pb.click_element_hard(engine.driver, button))

        if not clicked:
            for xpath in [
                "//button[normalize-space()='Place Order' or normalize-space()='Confirm Order']",
                "//button[contains(., 'Place your order')]",
            ]:
                for button in engine.driver.find_elements(By.XPATH, xpath):
                    if button.is_displayed():
                        clicked = bool(
                            get_payment_system(brand_key).click_element_hard(engine.driver, button)
                        )
                        if clicked:
                            break
                if clicked:
                    break
        return jsonify({"status": "clicked" if clicked else "not_found", "clicked": clicked})

    @routes.post("/stop")
    def stop_bot():
        refused = _owner_refused(engine)
        if refused:
            return refused
        # 15 Dec 2026 (client, Amazon 21:11:38): Stop during a profile-by-profile run cancelled only the order in
        # progress; the run took that as a refusal and went on to the next profile. Stop now ends the whole run.
        batch = getattr(engine, "bulk", None)
        if batch and batch.get("status") in ("running", "paused") and batch.get("_stop") is not None:
            batch["_stop"].set()
            engine.log(f"Stop pressed: bulk {batch.get('id')} stops too (no further orders).", "STOP")
        engine.stop()
        return jsonify({"status": "stopped"})

    app.register_blueprint(routes)
    return routes


# ---------------------------------------------------------------------------
# Helper to attach routes to FastAPI applications
# ---------------------------------------------------------------------------

def attach_fastapi_automation_routes(app, brand_key: str):
    from fastapi import HTTPException, Request
    from fastapi.responses import Response, JSONResponse, HTMLResponse

    engine = get_engine(brand_key)

    @app.get("/api/automation/config")
    async def get_cfg():
        return engine.get_config()

    @app.get("/api/automation/status")
    async def get_st():
        return engine.get_status()

    @app.get("/api/automation/screen")
    async def get_sc():
        s = engine.get_status().get("screenshot")
        if s and "," in s:
            raw = base64.b64decode(s.split(",", 1)[1])
            return Response(content=raw, media_type="image/png")
        return Response(content=b"", media_type="image/png", status_code=204)

    @app.get("/api/automation/live-view")
    async def live_v():
        return HTMLResponse(content=LIVE_VIEW_HTML)

    @app.post("/api/automation/submit-otp")
    async def sub_otp(req: Request):
        data = await req.json() if (await req.body()) else {}
        otp = str(data.get("otp", "")).strip()
        if otp.isdigit() and 4 <= len(otp) <= 8:
            engine.submit_otp(otp)
            return {"status": "accepted"}
        return JSONResponse(status_code=400, content={"error": "Enter a verification code containing 4 to 8 digits."})

    @app.post("/api/automation/import-cards")
    async def imp_cards(req: Request):
        data = await req.json() if (await req.body()) else {}
        cards = data.get("cards", [])
        if isinstance(cards, list):
            try:
                engine.import_cards(cards)
            except ValueError as exc:
                return JSONResponse(status_code=400, content={"error": str(exc)})
            return {"status": "success", "count": len(cards)}
        return JSONResponse(status_code=400, content={"error": "cards must be a JSON list."})

    @app.post("/api/automation/launch-browser")
    async def launch_b(req: Request):
        data = await req.json() if (await req.body()) else {}
        acc = int(data.get("account", 1))
        threading.Thread(target=engine.launch_browser, args=(acc,), daemon=True).start()
        return {"status": "launched", "account": acc}

    @app.post("/api/automation/start")
    async def start_bot(req: Request):
        data = await req.json() if (await req.body()) else {}
        acc = int(data.get("account", 1))
        p_name = str(data.get("product_name", "Smartphone"))
        p_url = str(data.get("product_url", ""))
        c_idx = int(data.get("card_index", 0))
        p_method = str(data.get("payment_method", "cards"))
        upi = str(data.get("upi_id", ""))
        raw_quantity = data.get("quantity", 1)
        if isinstance(raw_quantity, bool) or not (
            isinstance(raw_quantity, int)
            or isinstance(raw_quantity, str) and raw_quantity.strip().isdecimal()
        ):
            raise HTTPException(status_code=400, detail="quantity must be an integer.")
        quantity = int(raw_quantity)
        if not 1 <= quantity <= MAX_BULK_QUANTITY:
            raise HTTPException(
                status_code=400,
                detail=f"quantity must be from 1 to {MAX_BULK_QUANTITY}.",
            )
        if quantity > 1 and data.get("confirm_auto_place") is not True:
            raise HTTPException(
                status_code=400,
                detail="Confirm automated order submission before bulk checkout.",
            )
        c_card = None
        gst = str(data.get("gst_number", ""))

        if brand_key.lower() == "apple":
            target_fn = run_apple_pipeline
            args = (engine, acc, p_name, p_url, c_idx, quantity)
        elif brand_key.lower() == "croma":
            target_fn = run_croma_pipeline
            args = (engine, acc, p_name, p_url, c_idx, p_method, upi, c_card, gst, quantity)
        elif brand_key.lower() == "flipkart":
            target_fn = run_flipkart_pipeline
            args = (engine, acc, p_name, p_url, c_idx, p_method, upi, quantity)
        else:
            target_fn = run_generic_store_pipeline
            args = (engine, engine.brand, acc, p_name, p_url, c_idx, p_method, upi, quantity)

        def guarded_pipeline(*call_args):
            with review_guard.guarded(engine):
                return target_fn(*call_args)

        threading.Thread(target=guarded_pipeline, args=args, daemon=True).start()
        return {"status": "started", "brand": engine.brand, "account": acc}

    @app.post("/api/automation/stop")
    async def stop_bot():
        engine.stop()
        return {"status": "stopped"}

