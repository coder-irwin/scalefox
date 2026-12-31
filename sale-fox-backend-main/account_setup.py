"""Phase 0 - account setup from the dashboard (9 Dec 2026).

A new person sets up every store account in the app itself (Setup page), no files or commands:
  * profiles per store: label, login ID (email / mobile), GSTIN + business name, Amazon Business;
  * sign in: the store profile's window opens on this computer at the store's own sign-in page; the person types
    the password / OTP there (the app never types passwords). The app notices when the profile is signed in;
  * cards: name on card, number, expiry, label, network (the number stays in the local cards file, this user only, so the app
    can type the card at checkout; the dashboard only ever sees the last 4). The CVV is saved in the same file (owner
    decision 27 Dec 2026, Phase B) so the app fills number, expiry, name and CVV at the store's payment step; only the
    bank OTP is typed by the person. The dashboard is told "CVV saved" (never the value). 28 Dec 2026: the cards file
    is ENCRYPTED at rest (card_vault.py / secret_store.py: Windows DPAPI, macOS Keychain key, Linux key file); every
    read / write of it goes through card_vault, and an older plain file is encrypted on its first read;
  * payment defaults (net-banking bank, UPI ID) and email alerts (SMTP), with a test email;
  * first-run guided setup (27 Dec 2026): progress in <data root>/settings.json "setup_wizard" (additive, the file's
    schema_version is kept), plus field validation shared by the dashboard and the API (validate_field).

Written files are the ones the app already reads, all under the data root (app_paths): accounts.json,
cards/cards.local.json (0600), settings/mail.env (0600), settings.json.
Every write keeps a timestamped backup (settings.json: written atomically, no backup; cards: written atomically, 0600,
encrypted like the file itself, only the newest CARD_BACKUPS_KEPT backups kept because they hold CVVs too).
"""
from __future__ import annotations

import json
import logging
import os
import re
import shutil
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import app_paths
import card_vault
import oscompat
from accounts import EMAIL_RE, MAX_ACCOUNTS, PHONE_RE, accounts_file, is_valid_gst, normalize_gst

logger = logging.getLogger("account-setup")
BACKEND = Path(__file__).resolve().parent
CARDS_LOCAL = app_paths.cards_file()
TEST_CARDS = BACKEND / "dummy_cards.json"
SIGNIN_FILE = app_paths.signin_file()
_lock = threading.Lock()
_watchers: Dict[str, threading.Thread] = {}

CHECKOUT_STORES = ("amazon", "flipkart", "jiomart", "croma", "reliance")
# 19 Dec 2026: the 5 brand stores get profiles + sign-in like the marketplaces (checkout: automation/brand_checkout)
BRAND_STORES = ("apple", "samsung", "vivo", "oppo", "xiaomi")
STORES = CHECKOUT_STORES + BRAND_STORES
STORE_NAMES = {"amazon": "Amazon", "flipkart": "Flipkart", "jiomart": "JioMart", "croma": "Croma",
               "reliance": "Reliance Digital", "apple": "Apple", "samsung": "Samsung", "vivo": "vivo",
               "oppo": "OPPO", "xiaomi": "Mi (Xiaomi)"}

# What each store needs, as seen live 6-9 Dec 2026 (STORE_INTEGRATIONS.md / KNOWN_ISSUES.md).
GUIDES: Dict[str, Dict[str, Any]] = {
    "amazon": {
        "login": "Email or mobile number + Amazon password (sometimes an OTP). You type the password in the window; the app never does.",
        "login_id": "email or mobile",
        "gst": "GST invoices only on an Amazon Business account: tick 'Amazon Business' for such a profile.",
        "cards": "Save the card once in Your Account → Your Payments (or tick 'Save card' at the first card payment).",
        "cards_url": "https://www.amazon.in/cpe/yourpayments/wallet",
        "cod": "Cash on Delivery on many items (₹ fee). One COD order of the same item per account in a bulk.",
        "tips": ["Use one mobile number per Amazon account.",
                 "Keep your usual delivery address as the default address on the account."],
    },
    "flipkart": {
        "login": "Mobile number or email + OTP. The OTP arrives on that phone / mailbox; type it in the window (or in the app when asked).",
        "login_id": "mobile or email",
        "gst": "'Use GST invoice' at checkout with the GSTIN and the registered business name.",
        "cards": "Saved during the first card payment ('Save card'), then under Account → Saved Cards.",
        "cards_url": "https://www.flipkart.com/account/carddetails",
        "cod": "COD on most items; UPI is 'Unavailable' above about ₹1 lakh and COD is off for some phones.",
        "tips": [f"Up to {MAX_ACCOUNTS} profiles per store for bulk rotation.",
                 "Set the account's default address to your delivery PIN."],
    },
    "jiomart": {
        "login": "Mobile number + OTP.",
        "login_id": "mobile",
        "gst": "'Add GSTIN' in the cart; JioMart checks it against the GST register (business name, Active).",
        "cards": "Saved on JioOnePay at the first card payment ('Save card').",
        "cards_url": "",
        "cod": "COD on the cart; safest at 1 unit per order. Some items are limited per customer.",
        "tips": ["A GSTIN stays on the JioMart cart; the app removes it for orders without GST."],
    },
    "croma": {
        "login": "Mobile number + OTP.",
        "login_id": "mobile",
        "gst": "GST number at checkout.",
        "cards": "Saved in Croma's payment page (Juspay) at the first card payment ('Save card').",
        "cards_url": "",
        "cod": "No Cash on Delivery. 1 unit per order (the cart has no quantity control).",
        "tips": ["Stock is checked for the order's delivery PIN."],
    },
    "reliance": {
        "login": "Mobile number + OTP (Reliance limits OTPs per number per day: if blocked, try again tomorrow).",
        "login_id": "mobile",
        "gst": "Reliance's GST check failed for every GSTIN on 8-9 Dec; GST orders stop before payment until it works.",
        "cards": "The card form appears only after 'Pay Now'; tick 'Save card' at the first card payment.",
        "cards_url": "",
        "cod": "No COD on low-value items.",
        "tips": ["Each profile needs its own mobile number."],
    },
}

# 19 Dec 2026 brand stores: what each store's sign-in asks for (seen as a guest; docs/brand_stores/*.md). Checkout steps
# after sign-in (address, GST, payment) are confirmed with the first signed-in profile per store.
GUIDES.update({
    "apple": {"login": "Apple Account: email or phone + password, then Apple's two-factor code. You type them in the window; the app never does.",
              "login_id": "Apple Account email or phone",
              "gst": "Not seen yet (a business-invoice option is checked with the first signed-in profile).",
              "cards": "Card / UPI options are on Apple's payment page (read with the first signed-in profile).", "cards_url": "",
              "cod": "Not seen yet.", "tips": ["Apple allows at most 2 iPhone 16 per customer ('A maximum of 2 iPhone can be purchased per customer').",
                                               "Apple also offers 'Continue as Guest'; the app always uses a signed-in profile."]},
    "samsung": {"login": "Samsung account: phone number or email, then password / code. You type them in the window.",
                "login_id": "Samsung account phone or email",
                "gst": "The buy page advertises 'Save 18% with GST Invoice'; where the GSTIN goes is checked with the first signed-in profile.",
                "cards": "Card logos seen on the cart (Visa, Mastercard, Maestro, RuPay, Amex, Diners).", "cards_url": "",
                "cod": "Not seen yet for every PIN (COD was not offered at the first PIN checked, 19 Dec).",
                "tips": ["Refurbished 'Re-Newed' phones are never bought unless asked for.", "One cart line per unit (no quantity box)."]},
    "vivo": {"login": "vivo account: password sign-in (phone or email + password), Google, or an email verification code. No SMS OTP.",
             "login_id": "vivo account phone or email",
             "gst": "Not seen yet (checked with the first signed-in profile).", "cards": "Read from the payment page later.",
             "cards_url": "", "cod": "Not seen yet.",
             "tips": ["vivo's policy: at most one order per account per month.",
                      "vivo cancels 'bulk orders' from accounts that share an email or a delivery address."]},
    # 23 Dec 2026 (signed-in checkout, read only): one checkout page; payment is chosen only after 'Place order'
    "oppo": {"login": "OPPO ID: Google, email or phone (in OPPO's sign-in pop-up).", "login_id": "OPPO ID email or phone",
             "gst": "'GSTIN' box on the checkout page (15 characters); without it the invoice is retail.",
             "cards": "Not listed on the checkout: OPPO asks for the payment method after 'Place order' (not seen yet).",
             "cards_url": "", "cod": "Not seen yet (OPPO: no cash on delivery when a GSTIN is filled).",
             "tips": ["The cart stops at 20 pieces ('purchase limit').",
                      "The delivery address must be saved in the OPPO account's address book (My Address)."]},
    "xiaomi": {"login": "Xiaomi Account: email / phone / Xiaomi Account + password, phone-number sign-in or Google.",
               "login_id": "Xiaomi Account email or phone",
               "gst": "Not seen yet (checked with the first signed-in profile).",
               "cards": "Card logos seen on the cart (Visa, Mastercard, Amex); 'UPI & Cards Accepted'.", "cards_url": "",
               "cod": "Not seen yet.", "tips": ["Phones: max 1 per cart line.", "mi.com pages load slowly; runs wait up to 25 s."]},
})

# Pages that need a signed-in account; signed-out profiles are sent to a URL containing the hint (order tracking).
# 19 Dec 2026 brand stores (docs/brand_stores/<store>.md, "Sign-in detection", seen as a guest): the account / orders
# page each store redirects a signed-out visitor to its sign-in host from. Signed in = the page stays and shows
# orders / account text (to be confirmed with the first signed-in profile per store).
BRAND_ACCOUNT_PAGES = {"apple": "https://secure7.store.apple.com/in/shop/account/home",
                       "samsung": "https://www.samsung.com/in/mypage/",
                       "vivo": "https://shop.vivo.com/in/person/order/list",
                       "oppo": "https://id.oppo.com/v2/profile.html?language=en-IN",
                       "xiaomi": "https://www.mi.com/in/user/order/"}
ACCOUNT_PAGES = {"amazon": "https://www.amazon.in/gp/css/order-history",
                 "flipkart": "https://www.flipkart.com/account/orders",
                 "jiomart": "https://www.jiomart.com/profile/orders",
                 "croma": "https://www.croma.com/my-account/orders",
                 "reliance": "https://www.reliancedigital.in/c/order/tracking?orderTab=10&oldOrderTab=1"}
ACCOUNT_PAGES.update(BRAND_ACCOUNT_PAGES)
# 14 Dec 2026: OTP / verification / captcha steps count as "still signing in" too (Amazon's OTP page is /ax/claim;
# the watcher used to reload the account page over it every 3 s and the person's OTP screen vanished).
_IN_PROGRESS = ("otp", "verify", "verification", "claim", "/ax/", "/ap/", "cvf", "mfa", "challenge", "captcha", "auth")
SIGNED_OUT_HINTS = {"amazon": ("/ap/signin", "signin") + _IN_PROGRESS, "flipkart": ("login",) + _IN_PROGRESS,
                    "jiomart": ("login",) + _IN_PROGRESS, "croma": ("login",) + _IN_PROGRESS,
                    "reliance": ("login",) + _IN_PROGRESS,
                    # 19 Dec 2026 brand stores: their sign-in hosts / paths (guest redirects seen live)
                    "apple": ("/signin",) + _IN_PROGRESS, "samsung": ("account.samsung.com",) + _IN_PROGRESS,
                    "vivo": ("passport.vivo.com", "loginpre") + _IN_PROGRESS,
                    "oppo": ("/auth/login", "popper-redirect") + _IN_PROGRESS,
                    "xiaomi": ("account.xiaomi.com", "/login") + _IN_PROGRESS}
# 9 Dec 2026 live: Amazon "Your Orders", JioMart "My Account", Flipkart "ORDER STATUS" / "Search Orders", Croma "MY ORDERS"
# (also run together: "My AccountMy Orders") / "No order history available".
_SIGNED_IN_TEXT = re.compile(r"(your orders|my orders|order history|order status|search orders|orders placed|"
                             r"track (your )?order|my account)", re.I)
_LOGIN_FORM_JS = """
const vis = e => !!(e.offsetWidth || e.offsetHeight || e.getClientRects().length);
return [...document.querySelectorAll('input')].some(e => vis(e) &&
  (e.type === 'password' || /mobile|phone|otp|username/i.test([e.name, e.id, e.placeholder,
   e.getAttribute('aria-label'), e.autocomplete].join(' '))));  // not "email": Croma's footer newsletter box
"""


# Reliance keeps signed-out visitors on its orders page (with "My Account" in its menu); the header then shows
# "Login" where a signed-in profile shows "User" (9 Dec 2026, both seen live).
_LOGIN_LINK_JS = """
const vis = e => !!(e.offsetWidth || e.offsetHeight || e.getClientRects().length);
return [...document.querySelectorAll('a, button, span, div, p')].some(e => vis(e) && e.children.length === 0 &&
  /^(login|log in|sign in)$/i.test((e.innerText || '').trim()));
"""
LOGIN_LINK_STORES = {"reliance"}
# 18 Dec 2026 (research D, rec. 1): a profile name may be up to 80 characters (was 60: Flipkart labels were cut).
LABEL_MAX = 80
UPI_ID_RE = re.compile(r"[\w.\-]{2,64}@[A-Za-z][\w]{1,32}")


class SetupError(ValueError):
    pass


# ---------------------------------------------------------------- validation (shared with tools/apply_setup.py)
def validate_profiles(store: str, rows: List[Dict[str, Any]]) -> Tuple[List[Dict[str, Any]], List[str], List[str]]:
    """Clean profile rows for one store -> (rows, errors, warnings)."""
    errors, warnings, clean, seen = [], [], [], set()
    name = STORE_NAMES.get(store, store)
    if store not in STORES:
        return [], [f"Unknown store '{store}'."], []
    for i, e in enumerate(rows or []):
        if not isinstance(e, dict):
            errors.append(f"{name} row {i + 1} must be an object.")
            continue
        try:
            n = int(e.get("account", i + 1))
        except (TypeError, ValueError):
            errors.append(f"{name} row {i + 1}: profile must be a number 1-{MAX_ACCOUNTS}.")
            continue
        if not 1 <= n <= MAX_ACCOUNTS:
            errors.append(f"{name} row {i + 1}: profile must be 1-{MAX_ACCOUNTS}.")
            continue
        if n in seen:
            errors.append(f"{name}: profile {n} is listed twice.")
            continue
        seen.add(n)
        login = str(e.get("login") or e.get("email") or "").strip()
        if login and not (EMAIL_RE.match(login) or PHONE_RE.match(re.sub(r"[\s-]", "", login))):
            errors.append(f"{name} profile {n}: login '{login}' must be an email or a 10-digit mobile number "
                          "(starting 6-9).")
        elif login and "@" in login and store in MOBILE_ONLY_STORES:  # 27 Dec 2026: kept (older data), but said
            warnings.append(f"{name} profile {n}: {name} signs in with a mobile number + OTP; an email login may not work.")
        gst = normalize_gst(e.get("gstin") or e.get("gst_number"))
        business = str(e.get("business_name") or e.get("gst_business_name") or "").strip()[:120]
        if gst and not is_valid_gst(gst):
            errors.append(f"{name} profile {n}: GSTIN '{gst}' is not valid (format or check digit).")
        if gst and not business:
            warnings.append(f"{name} profile {n}: add the registered business name for the GSTIN.")
        amazon_business = bool(e.get("amazon_business")) and store == "amazon"
        if store == "amazon" and gst and not amazon_business:
            warnings.append(f"Amazon profile {n}: GST invoices need an Amazon Business account.")
        row = {"account": n, "label": str(e.get("label") or f"{name} ID {n}").strip()[:LABEL_MAX], "email": login,
               "gst_number": gst, "gst_business_name": business}
        if store == "amazon":
            row["amazon_business"] = amazon_business
        if "upi_id" in e:  # 28 Dec 2026 (import): the profile's own UPI ID; a row without the key keeps the saved one
            upi = str(e.get("upi_id") or "").strip()
            if upi and not UPI_ID_RE.fullmatch(upi):
                errors.append(f"{name} profile {n}: the UPI ID must look like name@bank.")
            row["upi_id"] = upi
        clean.append(row)
    return sorted(clean, key=lambda r: r["account"]), errors, warnings


def luhn_ok(number: str) -> bool:
    digits = [int(d) for d in number][::-1]
    total = sum(d if i % 2 == 0 else (d * 2 - 9 if d * 2 > 9 else d * 2) for i, d in enumerate(digits))
    return total % 10 == 0


def card_network(number: str) -> str:
    if re.match(r"4", number): return "Visa"
    if re.match(r"5[1-5]|2[2-7]", number): return "Mastercard"
    if re.match(r"3[47]", number): return "Amex"
    if re.match(r"36|38|30[0-5]", number): return "Diners"
    if re.match(r"60|65|81|82|508", number): return "RuPay"
    return "Card"


def _clean_expiry(text: Any) -> str:
    """'12/30', '12/2030', '1230' -> '12/30'; '' when not a real future month."""
    digits = re.sub(r"\D", "", str(text or ""))
    if len(digits) == 6:
        digits = digits[:2] + digits[4:]
    if len(digits) != 4:
        return ""
    month, year = int(digits[:2]), 2000 + int(digits[2:])
    if not 1 <= month <= 12:
        return ""
    now = datetime.now()
    if (year, month) < (now.year, now.month):
        return ""
    return f"{digits[:2]}/{digits[2:]}"


def expiry_problem(text: Any) -> str:
    """'' when the expiry is a real month that has not passed, else a message for the person."""
    digits = re.sub(r"\D", "", str(text or ""))
    if len(digits) == 6:
        digits = digits[:2] + digits[4:]
    if len(digits) != 4:
        return "enter the expiry as MM/YY (for example 08/29)."
    if not 1 <= int(digits[:2]) <= 12:
        return "the expiry month must be 01-12."
    if not _clean_expiry(digits):
        return "this card has expired (the expiry month has passed)."
    return ""


def card_number_problem(number: Any) -> str:
    """'' for a plausible card number (12-19 digits, Luhn check digit), else a message for the person."""
    digits = re.sub(r"\D", "", str(number or ""))
    if not 12 <= len(digits) <= 19:
        return "a card number has 12-19 digits (most have 16)."
    if not luhn_ok(digits):
        return "that card number is not valid (check the digits)."
    return ""


# 29 Dec 2026 (owner): two optional labels per card for the client's order sheet (client_sheet.py): MAIN CARDS (free
# text, typically the main card's 4 digits) and Fund (free text, e.g. ACME FUND). Not secret: shown in Account Setup ->
# Cards; stored with the card in the encrypted cards file like every other card field.
SHEET_LABEL_KEYS = ("main_card", "fund")
CARD_KIND_KEYS = ("kind", "card_type", "type")


def card_kind(value: Any) -> Optional[str]:
    """'credit' / 'debit' / '' (not said); None for anything else."""
    v = re.sub(r"[^a-z]", "", str(value or "").lower())
    if v in ("", "none", "unknown"):
        return ""
    if v in ("credit", "creditcard", "cc"):
        return "credit"
    if v in ("debit", "debitcard", "dc", "atm", "atmcard"):
        return "debit"
    return None
SHEET_LABEL_MAX = 40


def validate_cards(cards: List[Dict[str, Any]]) -> Tuple[List[Dict[str, Any]], List[str]]:
    """16 Dec 2026 (owner): a card is saved ONCE here (name on card, number, expiry) and chosen at Buy; it is used on
    every store profile (no per-profile ticks). The bot picks the store's own saved card with the same last 4 digits,
    else types this card into the store's card form. A card can still be given by its last 4 digits only (saved on the
    stores by hand).
    27 Dec 2026 (owner, Phase B): a CVV sent with a card is validated (digits only: 3, or 4 on Amex) and saved with it.
    No CVV sent = the CVV already saved for that card is kept (the dashboard never has it); "clear_cvv": true removes
    it. A card PIN / OTP / password is still refused."""
    errors, clean = [], []
    for i, c in enumerate(cards or []):
        if not isinstance(c, dict):
            errors.append(f"Card {i + 1} must be an object.")
            continue
        if any(str(c.get(k) or "").strip() for k in ("pin", "otp", "password")):
            errors.append(f"Card {i + 1}: a card PIN / OTP / password is never saved.")
            continue
        number = re.sub(r"\D", "", str(c.get("number") or c.get("card_number") or ""))
        row = {"label": "", "last4": "", "name": " ".join(str(c.get("name") or "").split())[:40].upper(),
               "bank": str(c.get("bank") or "").strip()[:40], "emi": bool(c.get("emi"))}
        cvv = card_cvv(c)
        if number:
            problem = card_number_problem(number)
            if problem:
                errors.append(f"Card {i + 1}: {problem}")
                continue
            expiry = _clean_expiry(c.get("expiry"))
            if not expiry:
                errors.append(f"Card {i + 1}: {expiry_problem(c.get('expiry')) or 'enter the expiry as MM/YY.'}")
                continue
            if len(row["name"]) < 2:
                errors.append(f"Card {i + 1}: enter the name as printed on the card.")
                continue
            row.update(number=number, expiry=expiry, last4=number[-4:], brand=card_network(number))
        else:
            last4 = re.sub(r"\D", "", str(c.get("last4", "")))
            if len(last4) != 4:
                errors.append(f"Card {i + 1}: enter the card number (or at least its last 4 digits).")
                continue
            row.update(last4=last4, brand=str(c.get("network") or c.get("brand") or "Card")[:20])
        if cvv:
            problem = cvv_problem(cvv, row["brand"])
            if problem:
                errors.append(f"Card {i + 1}: {problem}")
                continue
            row["cvv"] = cvv
        elif c.get("clear_cvv") is True:
            row["clear_cvv"] = True
        row["label"] = str(c.get("label") or f"{row['brand']} {row['last4']}").strip()[:60]
        # 31 Dec 2026 (PRD: Debit Card and Credit Card): the card's type, when given. Samsung and vivo pay in separate
        # 'Credit Card' / 'Debit Card' panels (Samsung answered "Please use the Debit Card Section" for a debit card in
        # its credit panel, 19 Dec): brand_payment reads card["kind"] to choose the panel. Not sent = keep the saved one.
        if any(k in c for k in CARD_KIND_KEYS):
            kind = card_kind(next((c.get(k) for k in CARD_KIND_KEYS if k in c), ""))
            if kind is None:
                errors.append(f"Card {i + 1}: the card type must be Credit or Debit (or left empty).")
                continue
            row["kind"] = kind
        for key in SHEET_LABEL_KEYS:  # 29 Dec 2026: only when sent (not sent = keep the saved value, save_cards)
            if key in c:
                row[key] = " ".join(str(c.get(key) or "").split())[:SHEET_LABEL_MAX]
        clean.append(row)
    if len({c["last4"] for c in clean}) != len(clean):
        errors.append("Two cards have the same last 4 digits; give each card once.")
    return clean, errors


# ---------------------------------------------------------------- CVV (owner decision 27 Dec 2026, Phase B)
# The CVV is saved with the card in the cards file (plain text, file restricted to this user, written atomically) and
# filled in by the app at the store's payment step. Older files may name it cvc / cvv2 / csc / security_code: read
# under any of these names, always written back as "cvv". It never leaves this file: the dashboard gets cvv_saved
# true/false, logs mask it (activity_log), the bulk job database never stores it (bulk_runner._safe_request).
CVV_KEYS = ("cvv", "cvc", "cvv2", "csc", "security_code")
CARD_BACKUPS_KEPT = 5  # older cards-file backups (they hold CVVs too) are deleted beyond this many


def card_cvv(card: Any) -> str:
    """The CVV given with a card under any of CVV_KEYS ('' when none). Surrounding spaces are ignored."""
    if not isinstance(card, dict):
        return ""
    for key in CVV_KEYS:
        value = card.get(key)
        if value is not None and not isinstance(value, bool) and str(value).strip():
            return str(value).strip()
    return ""


def cvv_problem(value: Any, network: str = "") -> str:
    """'' for a valid CVV, else a message for the person. 3 digits; 4 on Amex; either when the network is unknown
    (a card given by its last 4 digits only)."""
    text = str(value or "").strip()
    if not re.fullmatch(r"\d+", text):
        return "the CVV is digits only (3 digits on the back of the card; 4 on the front of an Amex card)."
    if network == "Amex":
        return "" if len(text) == 4 else "an Amex card's CVV has 4 digits (printed on the front of the card)."
    if network in ("Visa", "Mastercard", "RuPay", "Diners"):
        return "" if len(text) == 3 else f"a {network} card's CVV has 3 digits (on the back of the card)."
    return "" if len(text) in (3, 4) else "the CVV has 3 digits (4 on Amex)."


def _write_cards_file(path: Path, cards: List[Any]) -> None:
    """Encrypted (card_vault / secret_store), atomic write, 0600 from the first byte (Windows: this user's ACL)."""
    card_vault.write_cards(path, cards)


def _write_private(path: Path, data: bytes) -> None:
    """Atomic private write (card_vault.write_private: temp file 0600, rename, this user only)."""
    card_vault.write_private(path, data)


def _backup_cards(path: Path) -> None:
    """Timestamped copy of the cards file, private from its first byte and encrypted like the file (a plain older
    file is never copied as it is)."""
    card_vault.backup(path)


# ---------------------------------------------------------------- files
def _backup(path: Path) -> None:
    if path.exists():
        shutil.copy2(path, path.with_name(path.name + f".bak-{datetime.now():%Y%m%d-%H%M%S}"))


def _prune_card_backups(path: Path, keep: int = CARD_BACKUPS_KEPT) -> None:
    """Cards-file backups hold CVVs: keep the newest `keep` (restricted to this user), delete the rest."""
    backups = sorted(path.parent.glob(path.name + ".bak-*"), key=lambda f: f.name, reverse=True)
    for i, b in enumerate(backups):
        try:
            if i < keep:
                oscompat.restrict_to_current_user(b)
            else:
                b.unlink()
        except OSError:
            logger.warning("could not tidy the card backup %s", b.name)


def _read_accounts_raw() -> Dict[str, Any]:
    path = accounts_file()
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}


def _write_accounts_raw(data: Dict[str, Any]) -> None:
    path = accounts_file()
    path.parent.mkdir(parents=True, exist_ok=True)
    _backup(path)
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def owner_of(store: str, account: int) -> str:
    for entry in (_read_accounts_raw().get(store) or []):
        if isinstance(entry, dict) and int(entry.get("account", 0) or 0) == int(account):
            return str(entry.get("owner") or "admin").lower()
    return ""


def require_owner(store: str, account: int, user: Dict[str, Any] | None) -> None:
    """Clients may only use their own store accounts (the admin may use every account)."""
    if not user or user.get("role") == "admin":
        return
    if owner_of(store, account) != user.get("username"):
        raise PermissionError(f"{STORE_NAMES.get(store, store)} profile {account} belongs to another user.")


def save_profiles(store: str, rows: List[Dict[str, Any]], user: Dict[str, Any] | None = None) -> Dict[str, Any]:
    clean, errors, warnings = validate_profiles(store, rows)
    if errors:
        raise SetupError("; ".join(errors))
    is_admin = not user or user.get("role") == "admin"
    with _lock:
        data = _read_accounts_raw()
        existing = [e for e in (data.get(store) or []) if isinstance(e, dict)]
        owners = {int(e.get("account", 0) or 0): str(e.get("owner") or "admin").lower() for e in existing}
        upis = {int(e.get("account", 0) or 0): str(e.get("upi_id") or "") for e in existing if e.get("upi_id")}
        for r in clean:  # 28 Dec 2026: the dashboard does not send the profile's UPI ID (import / data file): keep it
            if "upi_id" not in r and upis.get(r["account"]):
                r["upi_id"] = upis[r["account"]]
            elif "upi_id" in r and not r["upi_id"]:
                del r["upi_id"]
        if is_admin:
            for r in clean:  # the admin keeps each account's owner (changed on the Admin page)
                r["owner"] = owners.get(r["account"], "admin")
        else:
            me = user["username"]
            others = [{**e, "owner": str(e.get("owner") or "admin").lower()} for e in existing
                      if str(e.get("owner") or "admin").lower() != me]
            taken = {int(e.get("account", 0) or 0) for e in others}
            clash = [r["account"] for r in clean if r["account"] in taken]
            if clash:
                raise SetupError(f"Profile {', '.join(map(str, clash))} is already used by another user; pick a free number (1-{MAX_ACCOUNTS}).")
            for r in clean:
                r["owner"] = me
            clean = sorted(others + clean, key=lambda r: int(r.get("account", 0) or 0))
        data[store] = clean
        registry = dict(data.get("_gst_registry") or {})
        for r in clean:  # other users' rows come straight from the file and may lack these keys
            if r.get("gst_number") and r.get("gst_business_name"):
                registry[r["gst_number"]] = r["gst_business_name"]
        if registry:
            data["_gst_registry"] = registry
        _write_accounts_raw(data)
    _forget_passwords(store, set(owners) - {int(r.get("account", 0) or 0) for r in clean})
    return {"saved": len(clean), "warnings": warnings}


def _forget_passwords(store: str, accounts: set) -> None:
    """28 Dec 2026: a removed profile's saved sign-in password is deleted with it."""
    if not accounts:
        return
    try:
        import credentials
        for account in sorted(accounts):
            credentials.delete_password(store, account)
    except Exception as exc:  # noqa: BLE001 - the profiles are saved; a stale encrypted entry is harmless
        logger.warning("could not remove the saved password of a removed %s profile (%s)", store, type(exc).__name__)


def cards_path() -> Path:
    return Path(os.environ.get("AUTOMATION_CARDS_FILE") or CARDS_LOCAL)


def list_cards() -> List[Dict[str, Any]]:
    """Cards for the dashboard: never the number (only the last 4), never the CVV (only cvv_saved true/false)."""
    out = []
    for c in card_vault.read_cards(cards_path()):
        if not isinstance(c, dict) or c.get("test"):
            continue
        number = re.sub(r"\D", "", str(c.get("number", "")))
        out.append({"label": c.get("label", ""), "last4": number[-4:] if number else str(c.get("last4", ""))[-4:],
                    "name": c.get("name", ""), "expiry": c.get("expiry", "") if number else "",
                    "bank": c.get("bank", ""), "network": c.get("brand", ""), "emi": bool(c.get("emi")),
                    "full_details": bool(number), "cvv_saved": bool(card_cvv(c)),
                    "test_only": bool(card_test_notice(c)), "test_notice": card_test_notice(c),
                    "main_card": str(c.get("main_card") or ""), "fund": str(c.get("fund") or ""),
                    "kind": str(c.get("kind") or ""),  # 31 Dec 2026: 'credit' / 'debit' / '' (not said)
                    # 28 Dec 2026: saved on another computer / Windows user: the encrypted card cannot be read here
                    "needs_reentry": bool(c.get(card_vault.UNREADABLE_KEY))})
    return out


def cards_reentry_notice(cards: List[Dict[str, Any]]) -> str:
    """'' unless a saved card cannot be decrypted on this computer / Windows user."""
    return " ".join(f"Card ending {c['last4']} {card_vault.REENTER_NOTICE}" for c in cards if c.get("needs_reentry"))


# 28 Dec 2026 (H9 F6): the card networks' published test numbers (and a card whose name says "test card" / "dummy" /
# "synthetic") are kept for test runs only: the order window never offers them (unified_automation._is_test_card, the
# same rule). Account Setup now says so instead of showing them like a real card ("filled in by the app").
NETWORK_TEST_NUMBERS = frozenset({"4111111111111111", "4012888888881881", "4222222222222", "5555555555554444",
                                  "5105105105105100", "378282246310005", "371449635398431", "6011111111111117",
                                  "3530111333300000"})
_TEST_LABEL_RX = re.compile(r"\b(synthetic|dummy|test (?:card|number|only))\b", re.I)
TEST_NUMBER_NOTICE = ("This is a published test card number: it is kept for test runs only and is not offered for "
                      "real orders.")
TEST_LABEL_NOTICE = ("This card's name marks it as a test card (\"test card\", \"dummy\" or \"synthetic\"): it is kept "
                     "for test runs only and is not offered for real orders. Rename it if it is a real card.")


def card_test_notice(card: Dict[str, Any]) -> str:
    """Why the order window will not offer this card ('' = it is offered)."""
    number = re.sub(r"\D", "", str(card.get("number") or ""))
    if number in NETWORK_TEST_NUMBERS:
        return TEST_NUMBER_NOTICE
    if _TEST_LABEL_RX.search(str(card.get("label") or "")):
        return TEST_LABEL_NOTICE
    return ""


def cards_test_notice(cards: List[Dict[str, Any]]) -> str:
    return " ".join(f"Card ending {c['last4']}: {c['test_notice']}" for c in cards if c.get("test_notice"))


def cvv_missing_notice(cards: List[Dict[str, Any]]) -> str:
    """A short note when a card the app can type has no CVV saved ('' when every such card has one)."""
    missing = [c["last4"] for c in cards if c.get("full_details") and not c.get("cvv_saved") and not c.get("test_only")]
    if not missing:
        return ""
    ends = ", ".join(missing)
    return (f"No CVV saved for the card ending {ends}: add it (Add CVV) so the app can fill it in at payment; "
            "otherwise the store's payment page waits for you to type it.")


def save_cards(cards: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Replace the card list. A card sent back from the dashboard without its number (the dashboard never has it) keeps
    the number / expiry already saved for those last 4 digits, and keeps its saved CVV unless a new CVV is sent or
    "clear_cvv" is true. A full number that differs from the saved one drops the old CVV. Test cards stay."""
    clean, errors = validate_cards(cards)
    if errors:
        raise SetupError("; ".join(errors))
    with _lock:
        source = cards_path() if cards_path().exists() else TEST_CARDS
        current = card_vault.read_cards(source, migrate=source != TEST_CARDS)
        current = [c for c in current if isinstance(c, dict)]
        keep = [c for c in current if c.get("test")]
        saved: Dict[str, Dict[str, Any]] = {}
        for c in current:
            if c.get("test"):
                continue
            number = re.sub(r"\D", "", str(c.get("number", "")))
            last4 = number[-4:] if number else re.sub(r"\D", "", str(c.get("last4", "")))[-4:]
            if last4 and (last4 not in saved or number):  # a full card wins over a last-4 entry
                saved[last4] = {**c, "number": number}
        for i, c in enumerate(clean):
            clear = c.pop("clear_cvv", False)
            old = saved.get(c["last4"])
            old_number = (old or {}).get("number", "")
            if not c.get("number") and old_number:
                c = {**c, "number": old_number, "expiry": old.get("expiry", ""),
                     "brand": old.get("brand") or c.get("brand"), "name": c.get("name") or old.get("name", "")}
            elif not c.get("number") and old and old.get(card_vault.LOCKED_KEY):
                # cannot be read on this computer: keep its encrypted copy as it is (the original computer can)
                c = {**c, card_vault.LOCKED_KEY: old[card_vault.LOCKED_KEY]}
            for key in SHEET_LABEL_KEYS + ("kind",):  # not sent (older dashboard / import without the column): keep the saved one
                if key not in c and old and old.get(key):
                    c[key] = old[key]
            same_card = bool(old) and (not c.get("number") or c["number"] == old_number)
            if not c.get("cvv") and not clear and same_card and card_cvv(old):
                c["cvv"] = card_cvv(old)
            if c.get("cvv"):
                problem = cvv_problem(c["cvv"], c.get("brand", ""))
                if problem:
                    raise SetupError(f"Card ending {c['last4']}: {problem}")
            keep.append({k: v for k, v in c.items() if k not in CVV_KEYS or (k == "cvv" and v)})
        _backup_cards(CARDS_LOCAL)
        _write_cards_file(CARDS_LOCAL, keep)
        _prune_card_backups(CARDS_LOCAL)
        os.environ["AUTOMATION_CARDS_FILE"] = str(CARDS_LOCAL)  # live now; load_saved_settings() sets it again on restart
    shown = list_cards()
    out: Dict[str, Any] = {"saved": len(clean), "cards": shown}
    notice = " ".join(n for n in (cards_test_notice(shown), cvv_missing_notice(shown), cards_reentry_notice(shown)) if n)
    if notice:
        out["notice"] = notice
    return out


def save_defaults(netbanking_bank: str = "", upi_id: str = "") -> Dict[str, str]:
    bank = " ".join(str(netbanking_bank or "").split())[:40]
    upi = str(upi_id or "").strip()
    if upi and not UPI_ID_RE.fullmatch(upi):
        raise SetupError("The UPI ID must look like name@bank (or leave it empty to pay by QR).")
    with _lock:
        data = _read_accounts_raw()
        data["_defaults"] = {**(data.get("_defaults") or {}), "netbanking_bank": bank, "upi_id": upi}
        _write_accounts_raw(data)
    return {"netbanking_bank": bank, "upi_id": upi}


def mail_env_path() -> Path:
    return app_paths.mail_env_file()


def load_saved_settings() -> Dict[str, Any]:
    """At app start: the settings the dashboard saved in the data root become live again (the saved card file and the
    alert email in settings/mail.env). Values already in the environment win (an explicit override stays)."""
    loaded: Dict[str, Any] = {"cards": False, "mail_keys": 0}
    if not os.environ.get("AUTOMATION_CARDS_FILE") and CARDS_LOCAL.is_file():
        os.environ["AUTOMATION_CARDS_FILE"] = str(CARDS_LOCAL)
        loaded["cards"] = True
    # 28 Dec 2026: an older plain cards file is encrypted now (at app start), not only when a card is first used
    for path in dict.fromkeys(p for p in (CARDS_LOCAL, cards_path()) if p and p.is_file()):
        try:
            card_vault.read_cards(path)
        except (OSError, ValueError) as exc:
            logger.warning("cards file %s could not be read (%s)", path.name, type(exc).__name__)
    path = mail_env_path()
    try:
        lines = path.read_text(encoding="utf-8").splitlines() if path.is_file() else []
    except OSError:
        lines = []
    for line in lines:
        key, sep, value = line.partition("=")
        key = key.strip()
        if sep and re.fullmatch(r"[A-Z][A-Z0-9_]*", key) and key not in os.environ:
            os.environ[key] = value.strip()
            loaded["mail_keys"] += 1
    return loaded


def save_email(notify_to: str, smtp_host: str, smtp_port: Any, smtp_user: str, smtp_app_password: str = "") -> Dict[str, Any]:
    to = str(notify_to or "").strip()
    if not EMAIL_RE.match(to):
        raise SetupError("Enter the email address that should receive the alerts.")
    host, user = str(smtp_host or "").strip(), str(smtp_user or "").strip()
    if not host or not user:
        raise SetupError("Enter the SMTP server and user (for Gmail: smtp.gmail.com and the Gmail address).")
    try:
        port = int(smtp_port or 587)
    except (TypeError, ValueError):
        raise SetupError("The SMTP port must be a number (587 for Gmail).")
    password = str(smtp_app_password or "").strip() or os.environ.get("SMTP_PASS", "")  # empty = keep the current one
    if not password:
        raise SetupError("Enter the app password (Gmail: Google Account → Security → App passwords).")
    values = {"AUTOMATION_NOTIFICATION_EMAIL": to, "SMTP_HOST": host, "SMTP_PORT": str(port), "SMTP_USER": user,
              "SMTP_PASS": password}
    with _lock:
        path = mail_env_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        _backup(path)
        path.write_text("".join(f"{k}={v}\n" for k, v in values.items()), encoding="utf-8")
        oscompat.restrict_to_current_user(path)
        os.environ.update(values)  # live now; load_saved_settings() reads mail.env on restart
    return {"configured": True}


# ---------------------------------------------------------------- field validation (27 Dec 2026, step 11)
# One rule set for the dashboard (same checks in SetupPage.jsx / FirstRunWizard.jsx) and the API (POST /api/setup/validate).
MOBILE_ONLY_STORES = ("jiomart", "croma", "reliance")  # they sign in with a mobile number + OTP (GUIDES login_id)


def phone_problem(value: Any) -> str:
    digits = re.sub(r"\D", "", str(value or ""))
    if len(digits) == 12 and digits.startswith("91"):
        digits = digits[2:]
    if len(digits) != 10:
        return "Enter a 10-digit mobile number (without +91 or 0 in front)."
    if digits[0] not in "6789":
        return "An Indian mobile number starts with 6, 7, 8 or 9."
    return ""


def email_problem(value: Any) -> str:
    return "" if EMAIL_RE.match(str(value or "").strip()) else "Enter an email address like name@example.com."


def login_problem(value: Any, store: str = "") -> str:
    """A store login: a 10-digit mobile number or an email ('' = fine). Mobile-only stores refuse an email."""
    text = str(value or "").strip()
    if not text:
        return "Enter the mobile number or email you sign in to the store with."
    if "@" in text:
        if store in MOBILE_ONLY_STORES:
            return f"{STORE_NAMES.get(store, store)} signs in with a mobile number + OTP: enter the 10-digit mobile number."
        return email_problem(text)
    return phone_problem(text)


def pin_problem(value: Any) -> str:
    digits = re.sub(r"\s", "", str(value or ""))
    return "" if re.fullmatch(r"[1-9]\d{5}", digits) else "Enter the 6-digit PIN code (it does not start with 0)."


def gstin_problem(value: Any) -> str:
    gst = normalize_gst(value)
    if len(gst) != 15:
        return "A GSTIN has 15 characters (for example 07ABCDE1234F1Z5)."
    if not is_valid_gst(gst):
        return "This GSTIN is not valid: check each character (the last one is a check character)."
    return ""


VALIDATORS = {
    "phone": phone_problem, "email": email_problem, "pin": pin_problem, "pincode": pin_problem, "gstin": gstin_problem,
    "expiry": lambda v: (expiry_problem(v)[:1].upper() + expiry_problem(v)[1:]) if expiry_problem(v) else "",
    "card_number": lambda v: (card_number_problem(v)[:1].upper() + card_number_problem(v)[1:]) if card_number_problem(v) else "",
}


def validate_field(kind: Any, value: Any, store: Any = "") -> Dict[str, Any]:
    """{ok, message} for one field. kind: phone | email | login (with store) | pin | gstin | expiry | card_number."""
    kind = str(kind or "").strip().lower()
    if kind == "login":
        message = login_problem(value, store_key(store) if store else "")
    elif kind in VALIDATORS:
        message = VALIDATORS[kind](value)
    else:
        raise SetupError(f"Unknown field '{kind}'. Use one of: login, {', '.join(sorted(VALIDATORS))}.")
    return {"kind": kind, "ok": not message, "message": message}


# ---------------------------------------------------------------- first-run guided setup (27 Dec 2026, step 11)
# <data root>/settings.json (written by the installer: schema_version, port, host, ...). This module adds only:
#   "setup_wizard": {"status": "not_started" | "in_progress" | "done" | "dismissed", "step": <WIZARD_STEPS>,
#                    "stores": [store keys picked], "skipped": [steps], "completed": [steps], "updated_at": "..."}
#   "show_advanced_setup": false   (owner / multi-user sections of Account Setup; off for a single local user)
# Other keys are kept as they are; schema_version stays (1 when missing).
SETTINGS_SCHEMA_VERSION = 1
WIZARD_STEPS = ("welcome", "stores", "profiles", "signin", "addresses", "cards", "gst", "done")
WIZARD_STATUSES = ("not_started", "in_progress", "done", "dismissed")


def settings_path() -> Path:
    return app_paths.env_path("SALEFOX_SETTINGS_FILE", "settings.json")


def read_settings() -> Dict[str, Any]:
    try:
        data = json.loads(settings_path().read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _write_settings(data: Dict[str, Any]) -> None:
    path = settings_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    data.setdefault("schema_version", SETTINGS_SCHEMA_VERSION)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data, indent=2, sort_keys=True), encoding="utf-8")
    oscompat.replace_file(tmp, path)


def _wizard(settings: Dict[str, Any]) -> Dict[str, Any]:
    raw = settings.get("setup_wizard") if isinstance(settings.get("setup_wizard"), dict) else {}
    status = raw.get("status") if raw.get("status") in WIZARD_STATUSES else "not_started"
    step = raw.get("step") if raw.get("step") in WIZARD_STEPS else "welcome"
    lists = {k: [x for x in (raw.get(k) or []) if isinstance(x, str)] for k in ("stores", "skipped", "completed")}
    return {"status": status, "step": step, "stores": [x for x in lists["stores"] if x in STORES],
            "skipped": [x for x in lists["skipped"] if x in WIZARD_STEPS],
            "completed": [x for x in lists["completed"] if x in WIZARD_STEPS], "updated_at": str(raw.get("updated_at") or "")}


def single_user_mode() -> bool:
    """True when nobody but the local admin uses this app (no client users)."""
    try:
        import users
        return not any(u.get("role") != "admin" and not u.get("disabled") for u in users.list_users())
    except Exception:  # noqa: BLE001 (no database yet = nobody else)
        return True


def show_advanced() -> bool:
    """Owner / multi-user sections of Account Setup: the settings toggle, or on by itself when client users exist."""
    value = read_settings().get("show_advanced_setup")
    return bool(value) if isinstance(value, bool) else not single_user_mode()


def first_run_state(user: Dict[str, Any] | None = None) -> Dict[str, Any]:
    """What the dashboard needs to decide whether to open the guided setup, and where to resume it."""
    from accounts import load_accounts
    try:
        accounts = load_accounts()
    except (OSError, ValueError):
        accounts = {}
    profiles = {s: len(accounts.get(s, [])) for s in STORES}
    settings = read_settings()
    wizard = _wizard(settings)
    has_profiles = any(profiles.values())
    admin = not user or user.get("role") == "admin"
    show = admin and (wizard["status"] == "in_progress" or (wizard["status"] == "not_started" and not has_profiles))
    signin = _signin_all()
    signed = sum(1 for s in STORES for r in accounts.get(s, [])
                 if (signin.get(f"{s}:{int(r['account'])}") or {}).get("signed_in"))
    try:
        import delivery_addresses
        address_count = len(delivery_addresses.list_for(user))
    except Exception:  # noqa: BLE001
        address_count = 0
    try:
        card_count = len(list_cards())
    except (OSError, ValueError):
        card_count = 0
    return {"first_run": not has_profiles and wizard["status"] == "not_started", "show_wizard": show,
            "has_profiles": has_profiles, "wizard": wizard, "steps": list(WIZARD_STEPS),
            "advanced": show_advanced(), "single_user": single_user_mode(),
            "counts": {"profiles": sum(profiles.values()), "signed_in": signed, "addresses": address_count,
                       "cards": card_count, "by_store": profiles},
            "stores": [{"key": s, "name": STORE_NAMES[s], "login_id": GUIDES[s]["login_id"],
                        "mobile_only": s in MOBILE_ONLY_STORES, "checkout": s in CHECKOUT_STORES} for s in STORES]}


def save_first_run(data: Dict[str, Any], user: Dict[str, Any] | None = None) -> Dict[str, Any]:
    """Save wizard progress and / or the advanced-sections toggle. Fields (all optional): status, step, stores, skipped,
    completed, advanced (bool), restart (bool: start the guided setup again from Welcome, nothing else is deleted)."""
    if not isinstance(data, dict):
        raise SetupError("Send the setup progress as a JSON object.")
    if user and user.get("role") != "admin":
        raise PermissionError("Only the admin can change the guided setup.")
    errors = []
    status = data.get("status")
    if status is not None and status not in WIZARD_STATUSES:
        errors.append(f"status must be one of {', '.join(WIZARD_STATUSES)}.")
    step = data.get("step")
    if step is not None and step not in WIZARD_STEPS:
        errors.append(f"step must be one of {', '.join(WIZARD_STEPS)}.")
    lists = {}
    for key, allowed in (("stores", STORES), ("skipped", WIZARD_STEPS), ("completed", WIZARD_STEPS)):
        if key in data:
            value = data[key]
            if not isinstance(value, list) or any(x not in allowed for x in value):
                errors.append(f"{key} must be a list of: {', '.join(allowed)}.")
            else:
                lists[key] = list(dict.fromkeys(value))
    if "advanced" in data and not isinstance(data["advanced"], bool):
        errors.append("advanced must be true or false.")
    if errors:
        raise SetupError(" ".join(errors))
    with _lock:
        settings = read_settings()
        wizard = _wizard(settings)
        if data.get("restart"):
            wizard.update(status="in_progress", step="welcome", skipped=[], completed=[])
        if status is not None:
            wizard["status"] = status
        if step is not None:
            wizard["step"] = step
            if wizard["status"] == "not_started":
                wizard["status"] = "in_progress"
        wizard.update(lists)
        wizard["updated_at"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        settings["setup_wizard"] = wizard
        if "advanced" in data:
            settings["show_advanced_setup"] = data["advanced"]
        _write_settings(settings)
    return first_run_state(user)


# ---------------------------------------------------------------- sign-in
def _signin_all() -> Dict[str, Dict[str, Any]]:
    try:
        return json.loads(SIGNIN_FILE.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}


def _set_signin(store: str, account: int, **fields) -> None:
    with _lock:
        data = _signin_all()
        key = f"{store}:{account}"
        data[key] = {**data.get(key, {}), **fields, "updated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S")}
        SIGNIN_FILE.parent.mkdir(parents=True, exist_ok=True)
        SIGNIN_FILE.write_text(json.dumps(data, indent=1), encoding="utf-8")


def signin_state(store: str, account: int) -> Dict[str, Any]:
    return _signin_all().get(f"{store}:{account}", {})


# 23 Dec 2026 (live): OPPO's signed-in account page (id.oppo.com/v3/user-center/...) shows "Account: 935*****10",
# "Account & security" and "Sign out" - none of the order words below - so a signed-in OPPO profile read as signed out.
_STORE_SIGNED_IN_TEXT = {"oppo": re.compile(r"(account\s*&\s*security|\bsign out\b|\baccount:\s*\S)", re.I)}


def page_signed_in(store: str, url: str, text: str, login_form: bool, login_link: bool = False) -> bool:
    """Signed in = the account page stayed (no sign-in redirect), shows account content and no login form."""
    low = (url or "").lower()
    if any(h in low for h in SIGNED_OUT_HINTS[store]):
        return False
    if store in LOGIN_LINK_STORES and login_link:
        return False
    extra = _STORE_SIGNED_IN_TEXT.get(store)
    return bool(_SIGNED_IN_TEXT.search(text or "") or (extra and extra.search(text or ""))) and not login_form


_MID_LOGIN_TEXT = re.compile(r"\b(otp|one time password|verification code|enter the code|verify|solve this puzzle)\b", re.I)
# The store's own words when a login step fails (14 Dec 2026: Reliance "OTP entered is incorrect", Amazon "You have
# requested too many OTPs today").
_LOGIN_ERROR_TEXT = re.compile(r"[^\n]{0,80}\b(otp entered is incorrect|incorrect otp|invalid otp|otp (has )?expired|"
                               r"too many (otps|attempts|requests)|try again later|something went wrong)\b[^\n]{0,80}", re.I)


# 14 Dec 2026: the saved delivery addresses of each profile, read right after sign-in (read only; nothing is changed).
ADDRESS_PAGES = {"amazon": "https://www.amazon.in/a/addresses", "flipkart": "https://www.flipkart.com/account/addresses",
                 "jiomart": "https://www.jiomart.com/profile/address", "croma": "https://www.croma.com/my-account/address-book"}
_PIN_LINE = re.compile(r"^.*\b[1-9]\d{5}\b.*$", re.M)


def address_summary(store: str, text: str) -> Dict[str, Any]:
    """{count, default, first} from the text of the store's address page (count None = unknown)."""
    text = text or ""
    # read only below the store's own address heading: the page header shows a delivery location (e.g. JioMart
    # "MUMBAI, MAHARASHTRA, 400001", Croma "Mumbai, 400049") that is not a saved address (14 Dec 2026)
    for heading in ("Your Addresses", "My Addresses", "Manage Addresses", "Delivery Address"):
        if heading in text:
            text = text[text.index(heading):]
            break
    m = re.search(r"(\d+)\s+saved address", text, re.I)
    if store == "jiomart":  # its address page shows only the count; which one is default is not shown there
        return {"count": int(m.group(1)) if m else 0, "default": None, "first": "",
                "read_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S")}
    lines = [" ".join(l.split()) for l in _PIN_LINE.findall(text)
             if not re.search(r"phone|mobile|\+91|pan card|gst", l, re.I)]
    count = int(m.group(1)) if m else len(lines)
    pins = [re.search(r"\b[1-9]\d{5}\b", l).group(0) for l in lines]
    marked = re.sub(r"set\s+as\s+default", "", text, flags=re.I)  # the button on other addresses is not a default
    return {"count": count, "default": bool(re.search(r"\bdefault\b", marked, re.I)) if count else False,
            "first": (lines[0][:90] if lines else ""), "pins": pins,
            "read_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S")}


def read_addresses(store: str, driver) -> Dict[str, Any]:
    """Open the profile's address page in its own window and summarise it ({} when the store has no page here)."""
    url = ADDRESS_PAGES.get(store)
    if not url:
        return {}
    try:
        driver.get(url)
        time.sleep(6)
        return address_summary(store, driver.execute_script("return document.body ? document.body.innerText : ''") or "")
    except Exception:  # noqa: BLE001
        return {}


def mid_login(store: str, url: str, text: str, login_form: bool) -> bool:
    """The person is still signing in (form / OTP / verification on screen): the watcher must not navigate away."""
    return bool(login_form or any(h in (url or "").lower() for h in SIGNED_OUT_HINTS[store])
                or _MID_LOGIN_TEXT.search(text or ""))


def login_error(text: str) -> str:
    """The store's own error line on a sign-in page, or ''."""
    m = _LOGIN_ERROR_TEXT.search(text or "")
    return " ".join(m.group(0).split())[:160] if m else ""


# 28 Dec 2026 (client, Croma): Croma answered "Something went wrong please try again after sometime" twice - its own
# LOGIN_SERVER_ERROR text, which its sign-in panel shows only when a sign-in request (send OTP / verify / token) fails.
# The person then pressed Sign in again (a new window), which does not help: say what to do instead.
_LOGIN_SERVER_ERROR = re.compile(r"something went wrong", re.I)


def login_error_hint(store: str, said: str) -> str:
    """A next step after the store's own sign-in error ('' when the store's words say enough)."""
    if _LOGIN_SERVER_ERROR.search(said or ""):
        return (f" - {STORE_NAMES[store]}'s sign-in request did not go through. Wait a minute, then try again in the same "
                "window (the app keeps watching it); if it keeps failing, try again later.")
    return ""


# 28 Dec 2026 (client, Croma): the sign-in watcher stopped for good, silently, on the first error reading the window.
# A slow store page makes chromedriver time out (Croma's signed-out orders page took 33 s to load in a probe; the
# page-load limit is 45 s), so one slow load (e.g. right after the sign-in) could end the watch: the sign-in is then
# never seen, and light mode treats the still-open window as idle (client: Croma window closed 13 min into its
# 15-min watch). Only a window that is really gone ends the watch now.
_WINDOW_GONE_TEXT = ("no such window", "target window already closed", "invalid session id", "chrome not reachable",
                     "disconnected", "web view not found", "session deleted", "connection refused", "actively refused",
                     "failed to establish a new connection", "max retries exceeded")


def window_gone(exc: BaseException) -> bool:
    """True when the window / Chrome / chromedriver is gone; False for a slow page or a hung command (it may recover)."""
    text = f"{type(exc).__name__} {exc}".lower()
    if "read timed out" in text:  # a hung command (60 s command timeout): the window is still there
        return False
    return "nosuchwindow" in text or "invalidsessionid" in text or any(k in text for k in _WINDOW_GONE_TEXT)


def _engine_free(store: str):
    from unified_automation import ACTIVE_RUN_STATUSES, bulk_batch_active, get_engine
    engine = get_engine(store)
    with engine.lock:
        if engine.state.get("status") in ACTIVE_RUN_STATUSES or bulk_batch_active(engine):
            raise RuntimeError(f"A {STORE_NAMES[store]} checkout is running; try again when it has finished.")
    return engine


def _live_tab(driver, wait_s: float = 10.0) -> bool:
    """31 Dec 2026 (v1.0.13 release check, Windows): Chrome may replace the tab chromedriver attached to while it opens
    the start page ("no such window: target window already closed / web view not found"). Follow the window's live tab
    (the last one). True when a live tab answers."""
    end = time.time() + wait_s
    while True:
        try:
            driver.execute_script("return 1")
            return True
        except Exception:  # noqa: BLE001
            try:
                handles = driver.window_handles
                if handles:
                    driver.switch_to.window(handles[-1])
                    driver.execute_script("return 1")
                    return True
            except Exception:  # noqa: BLE001
                pass
        if time.time() >= end:
            return False
        time.sleep(0.5)


def _read_page(driver) -> Tuple[str, str, bool, bool]:
    for attempt in (1, 2):
        try:
            url = driver.current_url or ""
            text = driver.execute_script("return document.body ? document.body.innerText.slice(0, 20000) : ''") or ""
            form = bool(driver.execute_script(_LOGIN_FORM_JS))
            link = bool(driver.execute_script(_LOGIN_LINK_JS))
            return url, text, form, link
        except Exception:  # noqa: BLE001
            if attempt == 1 and _live_tab(driver, wait_s=5):
                continue  # the tab was replaced: read the live one
            break
    try:
        url = driver.current_url or ""
    except Exception:  # noqa: BLE001
        url = ""
    return url, "", False, False


def check_signin(store: str, account: int) -> Dict[str, Any]:
    """Open the account page in the profile (hidden window, or the open one) and record signed in / out."""
    if store not in STORES:
        raise SetupError(f"Unknown store '{store}'.")
    engine = _engine_free(store)
    reuse = engine.driver is not None and engine.driver_account == account
    # 30 Dec 2026: a hidden check (keep_signed_in, "Check sign-in"): never shows or raises a store window
    try:
        driver = engine.driver if reuse else engine.launch_browser(account, background=True)
    except Exception as exc:  # noqa: BLE001
        # 31 Dec 2026 (live, Croma 2 / Reliance 2): the store's first page took longer than Chrome's 45 s page-load
        # limit inside launch_browser -> TimeoutException -> 'Internal error.' and the hidden Chrome left running. The
        # window is open (engine.driver): the check goes on with it; any other failure is said in plain words.
        if _slow_page(exc) and engine.driver is not None and engine.driver_account == account:
            driver = engine.driver
        else:
            if engine.driver is not None and engine.driver_account == account:  # this check's half-open window
                _drop_engine_driver(engine, engine.driver)
            raise SetupError(f"Could not open {STORE_NAMES[store]} profile {account} to check the sign-in "
                             f"({type(exc).__name__}). Press Check again in a minute.") from exc
    try:
        try:
            return _check_signin(store, account, driver)
        except SetupError:
            raise
        except Exception as exc:  # noqa: BLE001
            if _slow_page(exc) or window_gone(exc):
                raise SetupError(f"{STORE_NAMES[store]} did not load its account page in time, so the sign-in of "
                                 f"profile {account} could not be checked. Press Check again in a minute.") from exc
            raise
    finally:
        if not reuse:  # 14 Dec 2026: every check left a hidden Chrome running (133 Chrome processes by the evening)
            try:
                driver.quit()
            except Exception:  # noqa: BLE001
                pass
            with engine.lock:
                if engine.driver is driver:
                    engine.driver, engine.driver_account = None, None


def _slow_page(exc: BaseException) -> bool:
    """Chrome's page-load limit / 'Timed out receiving message from renderer' (a slow store page, not a crash)."""
    text = f"{type(exc).__name__} {exc}".lower()
    return "timeout" in text or "timed out" in text


def _drop_engine_driver(engine, driver) -> None:
    """Quit the engine's window (when `driver` is None: whatever it holds) and forget it. Never raises."""
    with engine.lock:
        d = engine.driver if driver is None else driver
        if engine.driver is d:
            engine.driver, engine.driver_account = None, None
    if d is not None:
        try:
            d.quit()
        except Exception:  # noqa: BLE001
            pass


def _load(driver, url: str) -> None:
    """driver.get, but a page slower than Chrome's page-load limit is stopped and read as far as it got."""
    try:
        driver.get(url)
    except Exception as exc:  # noqa: BLE001
        if not _slow_page(exc):
            raise
        try:
            driver.execute_script("window.stop();")
        except Exception:  # noqa: BLE001
            pass


def _check_signin(store: str, account: int, driver) -> Dict[str, Any]:
    _load(driver, ACCOUNT_PAGES[store])
    signed = False
    for _ in range(8):  # redirects and late rendering
        time.sleep(1)
        url, text, form, link = _read_page(driver)
        signed = page_signed_in(store, url, text, form, link)
        if signed or any(h in url.lower() for h in SIGNED_OUT_HINTS[store]):
            break
    if not signed:  # a check right after the sign-in window closed can read a half-loaded page (JioMart 7, 14 Dec)
        time.sleep(4)
        _load(driver, ACCOUNT_PAGES[store])
        for _ in range(8):
            time.sleep(1)
            url, text, form, link = _read_page(driver)
            signed = page_signed_in(store, url, text, form, link)
            if signed or any(h in url.lower() for h in SIGNED_OUT_HINTS[store]):
                break
    addresses = read_addresses(store, driver) if signed else {}
    if signed:  # 18 Dec 2026: a profile seen signed in leaves the order skip list at once
        try:
            import bulk_fill
            bulk_fill.clear_block("reliance" if store.startswith("reliance") else store, int(account))
        except Exception:  # noqa: BLE001
            pass
    _set_signin(store, account, signed_in=signed, checked_at=datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                **({"address": addresses} if addresses else {}))
    return {"store": store, "account": account, "signed_in": signed, **({"address": addresses} if addresses else {})}


def _say_watch_ended(engine, store: str, account: int, driver, ended: str, watch_minutes: int) -> None:
    """The sign-in watch stopped without a sign-in: tell the person (it used to stop silently) and let go of a window
    that is gone, so light mode neither counts it nor 'closes' it later."""
    name = f"{STORE_NAMES[store]} profile {account}"
    if ended == "gone":
        with engine.lock:
            if engine.driver is driver:
                engine.driver, engine.driver_account = None, None
        try:
            driver.quit()
        except Exception:  # noqa: BLE001
            pass
        engine.log(f"Setup: {name}: the sign-in window closed before the sign-in was seen, so it was not saved. "
                   "Press Sign in to open it again.", "WARNING")
    elif ended == "time":
        engine.log(f"Setup: {name}: the app stopped watching the sign-in window after {watch_minutes} minutes; the sign-in "
                   "was not seen. If you did sign in, press Check; otherwise press Sign in again.", "WARNING")
    else:
        engine.log(f"Setup: {name}: the app stopped watching the sign-in window (unexpected error); the sign-in was not "
                   "seen. Press Check, or Sign in again.", "WARNING")


# 31 Dec 2026 (client v1.0.9, Croma, 12:26 and 19:16 on 30 Dec; also 28 Dec): Croma's sign-in (Tata Digital SSO, an
# Akamai bot check on the page) answered "Something went wrong please try again after sometime" in the sign-in window
# the app opened. Seen live: that window was started BY chromedriver, so the page reads navigator.webdriver = true
# (an automated browser). The person signs in by hand, so the sign-in window is now a PLAIN Chrome on the same
# profile folder (chrome_session.launch_profile_cmd: same keychain flags, so the saved sign-in stays readable by the
# runs); the app only attaches to it to read the page (did the sign-in happen) - navigator.webdriver is false there,
# like a Chrome the person opened themselves. Nothing is hidden or faked: no automation runs in that window.
def plain_signin_on() -> bool:
    """SCALEFOX_PLAIN_SIGNIN=0 opens the usual (chromedriver) window instead; read at each sign-in."""
    return os.environ.get("SCALEFOX_PLAIN_SIGNIN", "1").strip().lower() not in ("0", "false", "no", "off")


def _open_plain_signin_window(engine, store: str, account: int, target: str):
    """Start a plain Chrome window on the profile (person signs in there) and attach a read-only session to it.
    Returns the attached driver; its quit() also closes the window (like a chromedriver-started one)."""
    import subprocess
    import chrome_session
    try:
        import light_mode
        light_mode.wait_for_window_slot(engine)
    except Exception:  # noqa: BLE001  (light mode off / not importable)
        pass
    brand_directory = engine.brand.lower().replace(" ", "-")
    profile = app_paths.profile_root() / brand_directory / f"account_{int(account)}"
    profile.mkdir(parents=True, exist_ok=True)
    pid = chrome_session.profile_owner_pid(profile)
    if pid:  # e.g. a background (headless) copy of this profile left open: ours, closed first (sign-in is kept)
        chrome_session.close_profile_window(pid, port=chrome_session.profile_devtools_port(profile))
        time.sleep(1.0)
    port = chrome_session.launch_port(chrome_session.debug_port(brand_directory, int(account)))
    extra = []
    position = os.environ.get("AUTOMATION_WINDOW_POSITION", "").strip()
    if position:
        position = chrome_session.onscreen_position(position)
        extra += [f"--window-position={position}", "--window-size=1400,1000"
                  if position != chrome_session.MAIN_SCREEN_POSITION else "--window-size=1050,820"]
    else:
        extra.append("--start-maximized")
    extra += ["--disable-features=CalculateNativeWinOcclusion", "--disable-backgrounding-occluded-windows",
              "--disable-renderer-backgrounding", "--hide-crash-restore-bubble", target]
    subprocess.Popen(chrome_session.launch_profile_cmd(profile, port, extra=extra), stdout=subprocess.DEVNULL,
                     stderr=subprocess.DEVNULL, **oscompat.detached_kwargs())
    end = time.time() + 30
    while time.time() < end:
        if chrome_session.profile_devtools_port(profile) == port and chrome_session.devtools_alive(port):
            break
        time.sleep(0.5)
    driver = chrome_session.attach_to_profile(profile, port)
    try:
        chrome_session.harden_driver(driver)
    except Exception:  # noqa: BLE001
        pass
    _live_tab(driver)  # Chrome may swap the first tab while it opens the sign-in page (seen on Windows)
    plain_quit = driver.quit

    def quit_and_close():
        owner = chrome_session.profile_owner_pid(profile)
        try:
            plain_quit()  # ends chromedriver only; the plain Chrome keeps running
        except Exception:  # noqa: BLE001
            chrome_session.stop_service(driver)
        if owner:
            chrome_session.close_profile_window(owner, port=port)

    driver.quit = quit_and_close
    driver.scalefox_plain_signin = True
    with engine.lock:
        engine.driver, engine.driver_account = driver, int(account)
    try:
        engine.start_screen_capture()
    except Exception:  # noqa: BLE001
        pass
    return driver


def open_signin(store: str, account: int, url: str = "", watch_minutes: int = 15) -> Dict[str, Any]:
    """Open the profile's Chrome window on this computer (where AUTOMATION_WINDOW_POSITION puts store windows, else the
    main screen) for the person to sign in; watch until signed in."""
    if store not in STORES:
        raise SetupError(f"Unknown store '{store}'.")
    if not 1 <= int(account) <= MAX_ACCOUNTS:
        raise SetupError(f"Profile must be 1-{MAX_ACCOUNTS}.")
    engine = _engine_free(store)
    if engine.driver is not None:  # reopen visibly
        try:
            engine.driver.quit()
        except Exception:  # noqa: BLE001
            pass
        engine.driver, engine.driver_account = None, None
    engine.show_browser = True
    target = url or ACCOUNT_PAGES[store]
    driver = None
    if plain_signin_on() and not (url and url != ACCOUNT_PAGES[store]):
        try:
            driver = _open_plain_signin_window(engine, store, int(account), target)
        except Exception as exc:  # noqa: BLE001  (never worse than before: the usual window)
            logger.warning("plain sign-in window for %s profile %s failed (%s); opening the usual window",
                           store, account, exc)
            driver = None
    if driver is None:
        driver = engine.launch_browser(int(account), initial_url=target)
    engine.log(f"Setup: {STORE_NAMES[store]} profile {account} is open in a Chrome window on this computer. Sign in there "
               "(password / OTP typed by you); the app notices when you are signed in.", "HANDOFF")
    _set_signin(store, int(account), watching=True, signed_in=False)
    key = f"{store}:{account}"

    def watch():
        end = time.time() + watch_minutes * 60
        last_said = ""
        ended = ""  # why the watch stopped without a sign-in: time | gone | replaced ('' = unexpected error)
        try:
            prefill_signin(engine, store, int(account), driver)
            while time.time() < end:
                time.sleep(3)
                if _watchers.get(key) is not threading.current_thread():
                    ended = "replaced"  # the person pressed Sign in again: a new window and watcher took over
                    break
                try:
                    url_now, text, form, link = _read_page(driver)
                except Exception as exc:  # noqa: BLE001
                    if window_gone(exc):
                        ended = "gone"
                        break
                    logger.info("sign-in watch %s: window not readable yet (%s); still watching", key, type(exc).__name__)
                    continue
                if page_signed_in(store, url_now, text, form, link):
                    addresses = read_addresses(store, driver)
                    _set_signin(store, int(account), signed_in=True, watching=False, address=addresses,
                                checked_at=datetime.now().strftime("%Y-%m-%d %H:%M:%S"))
                    if addresses:
                        engine.log(f"Setup: {STORE_NAMES[store]} profile {account}: {addresses['count']} saved address(es)"
                                   f"{', default set' if addresses['default'] else ', NO default address'}"
                                   f"{': ' + addresses['first'] if addresses['first'] else ''}.",
                                   "SUCCESS" if addresses["count"] and addresses["default"] else "WARNING")
                    try:  # 14 Dec 2026 (owner): close the window once the sign-in is saved
                        driver.quit()
                    except Exception:  # noqa: BLE001
                        pass
                    with engine.lock:
                        if engine.driver is driver:
                            engine.driver, engine.driver_account = None, None
                    engine.show_browser = False
                    engine.log(f"Setup: {STORE_NAMES[store]} profile {account} is signed in; the session is saved.", "SUCCESS")
                    return
                said = login_error(text)
                if said and said != last_said:  # tell the person what the store answered (wrong / expired OTP, limits)
                    last_said = said
                    engine.log(f"Setup: {STORE_NAMES[store]} profile {account}: {STORE_NAMES[store]} says: '{said}'"
                               f"{login_error_hint(store, said)}", "WARNING")
                if mid_login(store, url_now, text, form):  # never navigate away while the person is signing in
                    continue
                if "order" not in url_now.lower():
                    try:  # after the sign-in the store may land on its home page: look at the account page again
                        driver.get(ACCOUNT_PAGES[store])
                    except Exception as exc:  # noqa: BLE001  (a slow page is read again on the next round)
                        if window_gone(exc):
                            ended = "gone"
                            break
            else:
                ended = "time"
        finally:
            # 28 Dec 2026: only the CURRENT watcher of this profile cleans up. A replaced watcher (Sign in pressed again)
            # could unregister the new watch and clear its 'signing in' flag, and light mode then sees the window as idle.
            if _watchers.get(key) is threading.current_thread():
                try:
                    if signin_state(store, int(account)).get("watching"):
                        _set_signin(store, int(account), watching=False)
                        _say_watch_ended(engine, store, int(account), driver, ended, watch_minutes)
                finally:
                    _watchers.pop(key, None)  # last: the window counts as busy until the watch has cleaned up

    if not (url and url != ACCOUNT_PAGES[store]):  # a cards page is opened only to look; no sign-in watch
        t = threading.Thread(target=watch, daemon=True)
        _watchers[key] = t
        t.start()
    return {"status": "opened", "store": store, "account": int(account), "url": target}


# 23 Dec 2026 (owner): the sign-in window opens with everything filled in except the password - password login chosen,
# the profile's phone number typed (+91), the cursor in the password box. The person pastes the password (and solves
# any captcha / presses Samsung's Next). Never submits, never types a password or OTP. Modules: automation/signin_prefill_*.
PREFILL_STORES = ("samsung", "xiaomi", "vivo", "oppo", "apple")  # 24 Dec: Apple (idmsa iframe; arrow left to the person)
_STAY_SIGNED_IN_JS = r"""
const rx = /^(stay signed in|keep me signed in|remember me)/i;
for (const box of document.querySelectorAll('input[type=checkbox]')) {
  const lab = (box.closest('label') || box.parentElement || {}).innerText || '';
  const near = (box.parentElement && box.parentElement.parentElement || {}).innerText || '';
  if ((rx.test(lab.trim()) || rx.test(near.trim())) && !box.checked && near.length < 120) { box.click(); return lab.trim() || near.trim(); }
}
for (const el of document.querySelectorAll('[role=checkbox]')) {  // vivo: <div role=checkbox aria-label="Stay signed in…">
  const lab = (el.getAttribute('aria-label') || el.innerText || '').trim();
  if (rx.test(lab) && el.getAttribute('aria-checked') !== 'true') { el.click(); return lab; }
}
return '';"""


# 23 Dec 2026 (owner, explicit): "fill the number, check the stuff and click the Next as well, so that I can enter my
# password". Samsung: press Next (it only checks the ID - no OTP is sent, per Samsung's page code) and wait for the
# password page or Samsung's robot check (left to the person). Mi: tick its required sign-in agreement box. Never a
# password / OTP / captcha / Sign-in press.
_SAMSUNG_NEXT_JS = r"""
const b = [...document.querySelectorAll('button')].find(x => x.offsetParent && /^\s*next\s*$/i.test(x.innerText || '') && !x.disabled);
if (!b) return false; b.click(); return true;"""
_SAMSUNG_AFTER_JS = r"""
const pw = [...document.querySelectorAll('input[type=password]')].find(x => x.offsetParent);
if (pw) { pw.focus(); return 'password'; }
const cap = [...document.querySelectorAll('iframe[title*=reCAPTCHA i], iframe[src*=recaptcha]')].find(f => {
  const r = f.getBoundingClientRect(); return r.width > 200 && r.height > 60; });
return cap ? 'captcha' : '';"""
_MI_AGREE_JS = r"""
for (const box of document.querySelectorAll('input[type=checkbox]')) {
  const t = ((box.closest('label') || box.parentElement || {}).innerText || '') + ' ' +
            ((box.parentElement && box.parentElement.parentElement || {}).innerText || '');
  if (/agreed to the Xiaomi Account User Agreement/i.test(t)) {
    if (!box.checked) box.click();
    const pw = document.querySelector('input[name=password], input[type=password]'); if (pw) pw.focus();
    return box.checked ? 'ticked' : 'not ticked';
  }
}
return 'no box';"""


def _after_prefill(store: str, driver, res: Dict[str, Any]) -> Dict[str, Any]:
    res = dict(res or {})
    try:
        if store == "samsung" and res.get("step") == "needs_next":
            if driver.execute_script(_SAMSUNG_NEXT_JS):
                end = time.time() + 15
                seen = ""
                while time.time() < end and not seen:
                    time.sleep(0.7)
                    seen = driver.execute_script(_SAMSUNG_AFTER_JS) or ""
                if seen == "password":
                    res.update(step="password_ready", detail="Next pressed; Samsung's password page is open")
                elif seen == "captcha":
                    res.update(step="captcha", detail="Next pressed; tick Samsung's 'I'm not a robot', then paste the password")
                else:
                    res.update(detail="Next pressed; waiting for Samsung's next page")
        elif store == "xiaomi" and res.get("step") == "password_ready":
            res["agreement"] = driver.execute_script(_MI_AGREE_JS) or ""
    except Exception as exc:  # noqa: BLE001
        res["after_error"] = type(exc).__name__
    return res


def prefill_signin(engine, store: str, account: int, driver) -> Dict[str, Any]:
    """Fill the store's sign-in page for this profile (see PREFILL_STORES). Errors never stop the sign-in watch."""
    if store not in PREFILL_STORES:
        return {}
    try:
        import importlib
        from accounts import load_accounts
        row = next((r for r in load_accounts().get(store, []) if int(r["account"]) == int(account)), None)
        login = str((row or {}).get("email") or "").strip()
        if not login:
            return {}
        mod = importlib.import_module(f"signin_prefill_{store}")
        res = mod.prefill(driver, login) or {}
        res = _after_prefill(store, driver, res)
        kept = ""
        try:  # owner: accounts must stay signed in - tick the store's own 'stay signed in' option (a login option)
            kept = driver.execute_script(_STAY_SIGNED_IN_JS) or ""
        except Exception:  # noqa: BLE001
            pass
        step = str(res.get("step") or "")
        say = res.get("note") or {"password_ready": ("number filled in, agreement ticked; paste the password" if res.get("agreement") == "ticked"
                                  else "number filled in; paste the password"),
               "needs_next": "number filled in; press Next (tick the robot check if shown), then paste the password",
               "captcha": "number filled in; solve the robot check, then paste the password",
               "otp_only": "this store offers only a code here; use the code sent to the phone"}.get(step, res.get("detail") or step)
        _set_signin(store, int(account), prefill=step, prefill_note=str(say)[:200])
        engine.log(f"Setup: {STORE_NAMES[store]} profile {account}: pre-filled ({step}){'; ticked ' + repr(kept) if kept else ''}"
                   f" - {say}.", "HANDOFF")
        return res
    except Exception as exc:  # noqa: BLE001
        engine.log(f"Setup: {STORE_NAMES[store]} profile {account}: could not pre-fill ({type(exc).__name__}); "
                   "type the number yourself.", "WARNING")
        return {}


def signed_in_profiles(store: str) -> List[int]:
    """18 Dec 2026 (keep-alive, automation/keep_signed_in.py): the store's saved profiles whose last sign-in record says
    signed in, in profile order. Profiles never signed in, or recorded signed out, are never opened by the keep-alive."""
    from accounts import load_accounts
    data = _signin_all()
    return sorted(int(r["account"]) for r in load_accounts().get(store, [])
                  if (data.get(f"{store}:{int(r['account'])}") or {}).get("signed_in"))


def configured_profiles(store: str) -> List[int]:
    """28 Dec 2026 (H15 issue F): every saved profile of the store, in profile order, whatever its sign-in record says
    (copied / never-checked profiles included). Used by the manual "Check all sign-ins now"."""
    from accounts import load_accounts
    out = set()
    for r in load_accounts().get(store, []) or []:
        try:
            out.add(int(r["account"]))
        except (KeyError, TypeError, ValueError):
            continue
    return sorted(out)


# ---------------------------------------------------------------- overview
def mailbox_state(login: Any) -> Dict[str, Any]:
    """12 Dec 2026: Rediffmail login IDs have an inbox the app reads OTPs from; 'ready' = it was signed in once."""
    login = str(login or "").strip().lower()
    if not login.endswith("@rediffmail.com"):
        return {"needed": False}
    import otp_mailbox
    return {"needed": True, "ready": otp_mailbox.has_mailbox(login)}


def mailbox_login(store: str, account: int) -> str:
    """The saved profile's Rediffmail login ID (lower case). SetupError when the profile is not saved or its login is
    not a Rediffmail ID (only those have an inbox the app reads OTPs from)."""
    from accounts import load_accounts
    row = next((r for r in load_accounts().get(store, []) if int(r["account"]) == int(account)), None)
    if not row:
        raise SetupError("Save this profile first.")
    login = str(row.get("email", "")).strip().lower()
    if not login.endswith("@rediffmail.com"):
        raise SetupError("Only Rediffmail login IDs have an inbox to open here.")
    return login


def mailbox_profiles(user: Dict[str, Any] | None = None) -> List[Dict[str, Any]]:
    """19 Dec 2026 (remote inbox sign-in): every saved profile whose login is a Rediffmail ID, with ready = its inbox
    profile exists (otp_mailbox.has_mailbox). A client sees only their own profiles; the admin sees all."""
    from accounts import load_accounts
    import otp_mailbox
    accounts = load_accounts()
    items = []
    for s in STORES:
        for r in accounts.get(s, []):
            login = str(r.get("email", "")).strip().lower()
            if not login.endswith("@rediffmail.com"):
                continue
            if user and user.get("role") != "admin" and r.get("owner") != user.get("username"):
                continue
            items.append({"store": s, "store_name": STORE_NAMES.get(s, s), "account": int(r["account"]),
                          "label": r.get("label", ""), "login": login, "ready": otp_mailbox.has_mailbox(login)})
    return items


def open_mailbox(store: str, account: int) -> Dict[str, Any]:
    """Open the profile's Rediffmail inbox on this computer (its own saved browser profile). The person types the
    mailbox password once (at this Mac, or from anywhere through the dashboard's inbox live view, app
    /api/setup/mailbox/live); the session stays saved, and Flipkart OTPs are then read from it automatically."""
    import subprocess
    login = mailbox_login(store, account)
    import otp_mailbox
    profile = otp_mailbox.profile_dir(login)
    profile.mkdir(parents=True, exist_ok=True)
    import chrome_session  # automation/ (on sys.path when the app runs): Chrome's place on macOS / Windows / Linux
    chrome = chrome_session.find_chrome_binary()
    if not (chrome and (Path(chrome).is_file() or shutil.which(chrome))):
        raise SetupError("Google Chrome was not found on this computer.")
    # 18 Dec 2026: mailbox profiles stay PLAIN Chrome on purpose (no mock-keychain / basic password-store flags and never
    # chromedriver, unlike store profiles, see chrome_session.launch_profile_cmd): the Rediff login was saved by plain
    # Chrome, so mixing launch kinds would make it unreadable. test_keep_signed_in checks both.
    # 19 Dec 2026 (remote inbox sign-in): like the store windows, the inbox keeps rendering when it is behind other
    # windows (the live view's DevTools capture stays fresh) and opens where AUTOMATION_WINDOW_POSITION puts the store
    # windows. These only place / keep painting the window: still plain Chrome, same profile folder, same port.
    placement = []
    position = os.environ.get("AUTOMATION_WINDOW_POSITION", "").strip()
    if position:
        import chrome_session
        position = chrome_session.onscreen_position(position)
        placement = [f"--window-position={position}", "--window-size=1400,1000"
                     if position != chrome_session.MAIN_SCREEN_POSITION else "--window-size=1050,820"]
    # 28 Dec 2026 (step-15 fix): the mailbox's own port when free, else a free one (never a port another Chrome holds)
    port = otp_mailbox.open_port(login) or otp_mailbox.launch_port(login)
    subprocess.Popen([chrome, f"--user-data-dir={profile}", f"--remote-debugging-port={port}",
                      "--no-first-run", "--no-default-browser-check", *placement,
                      "--disable-features=CalculateNativeWinOcclusion", "--disable-backgrounding-occluded-windows",
                      "--disable-renderer-backgrounding", otp_mailbox.INBOX_URL],
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, **oscompat.detached_kwargs())
    return {"opened": True, "login": login,
            "message": f"The inbox for {login} is open on this computer: type its password once and Log In. "
                       "It stays signed in, and Flipkart OTPs for this ID are then read from it automatically."}


def _saved_passwords() -> set:
    """{(store, account)} with a saved sign-in password (credentials.py; no decryption)."""
    try:
        import credentials
        return {(e["store"], int(e["account"])) for e in credentials.list_saved()}
    except Exception:  # noqa: BLE001 - the overview must load even if that file is damaged
        return set()


def overview(user: Dict[str, Any] | None = None) -> Dict[str, Any]:
    from accounts import load_accounts, setup_defaults
    accounts = load_accounts()
    if user and user.get("role") != "admin":  # a client sees only their own store accounts
        accounts = {s: [r for r in rows if r.get("owner") == user.get("username")] for s, rows in accounts.items()}
    cards = list_cards()
    passwords = _saved_passwords()
    stores = {}
    index = profile_index()  # 18 Dec 2026: name, contact email and person of each profile
    for s in STORES:
        rows = accounts.get(s, [])
        signin = {r["account"]: signin_state(s, r["account"]) for r in rows}
        stores[s] = {
            "name": STORE_NAMES[s], "guide": GUIDES[s],
            "profiles": [{**r, "signin": signin.get(r["account"], {}), "mailbox": mailbox_state(r.get("email")),
                          # 28 Dec 2026: sign-in password saved (encrypted) yes / no - never the password
                          "password_saved": (s, int(r["account"])) in passwords,
                          **_profile_extra(index, s, r["account"], r.get("label", ""))} for r in rows],
            "cards": cards,  # 16 Dec 2026: a saved card is used on every profile of every store
        }
    to = os.environ.get("AUTOMATION_NOTIFICATION_EMAIL", "")
    email = {"configured": bool(to and os.environ.get("SMTP_HOST") and os.environ.get("SMTP_USER") and os.environ.get("SMTP_PASS")),
             "notify_to": to, "smtp_host": os.environ.get("SMTP_HOST", ""), "smtp_port": os.environ.get("SMTP_PORT", "587"),
             "smtp_user": os.environ.get("SMTP_USER", ""), "has_password": bool(os.environ.get("SMTP_PASS"))}
    steps = {
        "accounts": sum(1 for s in STORES if stores[s]["profiles"]),
        "signed_in": sum(1 for s in STORES for p in stores[s]["profiles"] if p["signin"].get("signed_in")),
        "profiles": sum(len(stores[s]["profiles"]) for s in STORES),
        "cards": len(cards),
        "defaults": bool(setup_defaults().get("netbanking_bank")),
        "email": email["configured"],
    }
    # On a server the store windows open on its virtual screen, seen through the remote view (11 Dec 2026, AWS)
    remote_view = os.environ.get("SALEFOX_REMOTE_VIEW_URL", "").strip()
    # 27 Dec 2026 (step 11): owner / multi-user sections (remote view, OTP inboxes, email alerts) are shown only with
    # the "Show advanced options" toggle (settings.json show_advanced_setup) or when client users exist.
    return {"stores": stores, "cards": cards, "defaults": setup_defaults(), "email": email, "progress": steps,
            "remote_view_url": remote_view, "role": (user or {}).get("role", "admin"),
            "ui": {"advanced": show_advanced(), "single_user": single_user_mode()}}


# ---------------------------------------------------------------- people, profile names, contact emails (18 Dec 2026)
# Research D (A4/A5) and PLAN_for_approval Phase 0/2: one PERSON record across stores (nickname, phone, contact email,
# {store: profile number}); the same phone is a different profile number on each store (e.g. Amazon 7 / Croma 7 /
# JioMart 7 / Reliance 6). Existing profile numbers and Chrome folders never change: a person only points at them.
#   data/people.json         {"people": [{id, name, phone, email, links: {store: account}, owner, created_at, updated_at}]}
#   data/contact_emails.json {"<store name>": {"<account>": "a@b"}} - the file unified_automation already reads for
#                            Reliance's add-address form (store name = the engine's brand, e.g. "Reliance Digital").
PERSON_NAME_MAX = 40
STALE_SIGNIN_HOURS = 24.0
_STORE_ALIASES = {"reliance digital": "reliance", "reliance-digital": "reliance", "reliancedigital": "reliance"}


def store_key(value: Any) -> str:
    """'Reliance Digital' / 'reliance-digital' / 'Amazon' -> 'reliance' / 'amazon'; '' for any other store."""
    key = " ".join(str(value or "").lower().split())
    key = _STORE_ALIASES.get(key, key)
    return key if key in STORES else ""


def people_path() -> Path:
    return app_paths.env_path("SALEFOX_PEOPLE_FILE", "accounts", "people.json")


def contact_emails_path() -> Path:
    return app_paths.contact_emails_file()


def _read_json(path: Path, default: Any) -> Any:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, type(default)) else default
    except (OSError, ValueError):
        return default


def _write_json(path: Path, data: Any) -> None:
    """Backup + write through a temp file, 0600 (phones and emails are personal data)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    _backup(path)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    oscompat.replace_file(tmp, path)
    oscompat.restrict_to_current_user(path)


def load_people() -> List[Dict[str, Any]]:
    raw = _read_json(people_path(), {})
    rows = raw.get("people") if isinstance(raw, dict) else None
    return [p for p in (rows or []) if isinstance(p, dict) and p.get("id")]


def _write_people(people: List[Dict[str, Any]]) -> None:
    _write_json(people_path(), {"people": people})


def _contact_table() -> Dict[str, Dict[str, str]]:
    table = _read_json(contact_emails_path(), {})
    return {str(k): v for k, v in table.items() if isinstance(v, dict)}


def _profile_contact(table: Dict[str, Dict[str, str]], store: str, account: Any) -> str:
    mail = str((table.get(STORE_NAMES.get(store, store)) or {}).get(str(account)) or "").strip()
    return mail if EMAIL_RE.match(mail) else ""


def _clean_phone(value: Any) -> str:
    digits = re.sub(r"\D", "", str(value or ""))
    if len(digits) == 12 and digits.startswith("91"):
        digits = digits[2:]
    return digits


def _login_key(login: Any) -> str:
    """Comparable login ID: 'p:<10 digits>' for a mobile, 'e:<lowercase>' for an email, '' otherwise."""
    login = str(login or "").strip()
    phone = _clean_phone(login)
    if re.fullmatch(r"[6-9]\d{9}", phone):
        return "p:" + phone
    return "e:" + login.lower() if EMAIL_RE.match(login) else ""


def _mask_phone(phone: str) -> str:
    return ("*" * (len(phone) - 4) + phone[-4:]) if len(phone) > 4 else phone


def _visible(item_owner: Any, user: Dict[str, Any] | None) -> bool:
    return not user or user.get("role") == "admin" or str(item_owner or "admin").lower() == user.get("username")


def _accounts_for(user: Dict[str, Any] | None) -> Dict[str, List[Dict[str, Any]]]:
    from accounts import load_accounts
    accounts = load_accounts()
    return {s: [r for r in accounts.get(s, []) if _visible(r.get("owner"), user)] for s in STORES}


def profile_index() -> Dict[Tuple[str, int], Dict[str, Any]]:
    """{(store, account): {label, contact_email, person_id, person, person_email}} for every saved profile: one read of
    accounts.json, people.json and contact_emails.json (the Orders page and the order window call it per request)."""
    from accounts import load_accounts
    try:
        accounts = load_accounts()
    except (OSError, ValueError):
        accounts = {}
    contacts = _contact_table()
    by_link: Dict[Tuple[str, int], Dict[str, Any]] = {}
    for p in load_people():
        for s, n in (p.get("links") or {}).items():
            try:
                by_link[(s, int(n))] = p
            except (TypeError, ValueError):
                continue
    out: Dict[Tuple[str, int], Dict[str, Any]] = {}
    for s in STORES:
        for r in accounts.get(s, []):
            n = int(r["account"])
            p = by_link.get((s, n)) or {}
            out[(s, n)] = {"label": r.get("label", ""), "login": r.get("email", ""),
                           "contact_email": _profile_contact(contacts, s, n),
                           "person_id": p.get("id", ""), "person": p.get("name", ""), "person_email": p.get("email", "")}
    return out


def _profile_extra(index: Dict[Tuple[str, int], Dict[str, Any]], store: str, account: Any, label: str = "") -> Dict[str, Any]:
    """Fields added to each profile object (Setup overview, order window config): name, contact_email, person."""
    try:
        item = index.get((store, int(account))) or {}
    except (TypeError, ValueError):
        item = {}
    return {"name": item.get("label") or label, "contact_email": item.get("contact_email", ""),
            "person": ({"id": item["person_id"], "name": item["person"]} if item.get("person_id") else None)}


def profile_extras(store: str) -> Dict[int, Dict[str, Any]]:
    """{account: {name, contact_email, person}} for one store (accounts.profiles_for adds these). Never raises."""
    try:
        index = profile_index()
        return {n: _profile_extra(index, s, n, item.get("label", "")) for (s, n), item in index.items() if s == store}
    except Exception:  # noqa: BLE001
        return {}


def contact_email(store: str, account: Any) -> str:
    """The email to give a store form that asks for one (Reliance's add-address form): the profile's own contact email,
    else the linked person's email, else ''. Never raises (the checkout falls back to the login ID / customer email)."""
    try:
        store = store_key(store)
        n = int(account)
        mail = _profile_contact(_contact_table(), store, n)
        if mail:
            return mail
        for p in load_people():
            links = p.get("links") or {}
            if str(links.get(store, "")) == str(n):
                mail = str(p.get("email") or "").strip()
                return mail if EMAIL_RE.match(mail) else ""
    except Exception:  # noqa: BLE001
        pass
    return ""


def save_profile(store: str, account: Any, name: Any = None, email: Any = None,
                 user: Dict[str, Any] | None = None) -> Dict[str, Any]:
    """Edit one profile's name (accounts.json label) and / or contact email (data/contact_emails.json). None = leave as
    is; an empty email removes the contact email. The login ID, GST and owner are not changed here."""
    store = store_key(store)
    if not store:
        raise SetupError("Unknown store.")
    try:
        n = int(account)
    except (TypeError, ValueError):
        raise SetupError("account must be a number.")
    require_owner(store, n, user)
    label = None if name is None else " ".join(str(name).split())[:LABEL_MAX]
    if label is not None and not label:
        raise SetupError("Enter a name for the profile (e.g. 'Profile 1 - My shop').")
    mail = None if email is None else str(email).strip()
    if mail and not EMAIL_RE.match(mail):
        raise SetupError(f"'{mail}' is not an email address.")
    with _lock:
        data = _read_accounts_raw()
        row = next((e for e in (data.get(store) or []) if isinstance(e, dict) and int(e.get("account", 0) or 0) == n), None)
        if row is None:
            raise SetupError(f"{STORE_NAMES[store]} profile {n} is not set up; add it on the Store accounts tab first.")
        if label is not None and label != row.get("label"):
            row["label"] = label
            _write_accounts_raw(data)
        if mail is not None:
            table = _contact_table()
            brand = STORE_NAMES[store]
            entry = dict(table.get(brand) or {})
            if mail:
                entry[str(n)] = mail
            else:
                entry.pop(str(n), None)
            if entry:
                table[brand] = entry
            else:
                table.pop(brand, None)
            _write_json(contact_emails_path(), table)
    item = profile_index().get((store, n)) or {}
    return {"store": store, "account": n, "name": item.get("label", ""), "contact_email": item.get("contact_email", ""),
            "person": ({"id": item["person_id"], "name": item["person"]} if item.get("person_id") else None)}


def _person_view(p: Dict[str, Any], index: Dict[Tuple[str, int], Dict[str, Any]], reveal: bool = False) -> Dict[str, Any]:
    phone = str(p.get("phone") or "")
    links = {s: int(n) for s, n in (p.get("links") or {}).items() if s in STORES}
    return {"id": p["id"], "name": p.get("name", ""), "phone": phone if reveal else _mask_phone(phone),
            "phone_last4": phone[-4:], "email": p.get("email", ""), "links": links,
            "profiles": [{"store": s, "store_name": STORE_NAMES[s], "account": n,
                          "label": (index.get((s, n)) or {}).get("label", ""), "missing": (s, n) not in index}
                         for s, n in sorted(links.items(), key=lambda kv: STORES.index(kv[0]))],
            "owner": p.get("owner", "admin"), "created_at": p.get("created_at", ""), "updated_at": p.get("updated_at", "")}


def list_people(user: Dict[str, Any] | None = None, reveal: bool = False) -> Dict[str, Any]:
    """People the user may see (admin: all; a client: their own) + suggested links from shared login IDs."""
    index = profile_index()
    people = [_person_view(p, index, reveal) for p in load_people() if _visible(p.get("owner"), user)]
    return {"people": people, "suggestions": suggest_people(user), "stores": list(STORES), "store_names": STORE_NAMES}


def suggest_people(user: Dict[str, Any] | None = None) -> List[Dict[str, Any]]:
    """Groups of saved profiles on 2+ stores that share one login phone / email and are not linked to a person yet.
    A store with the same login on two profiles suggests the lowest number and lists the others under 'duplicates'."""
    import hashlib
    from collections import Counter
    accounts = _accounts_for(user)
    linked = {(s, int(n)) for p in load_people() for s, n in (p.get("links") or {}).items()
              if str(n).lstrip("-").isdigit()}
    contacts = _contact_table()
    groups: Dict[str, List[Tuple[str, Dict[str, Any]]]] = {}
    for s in STORES:
        for r in accounts.get(s, []):
            key = _login_key(r.get("email"))
            if key and (s, int(r["account"])) not in linked:
                groups.setdefault(key, []).append((s, r))
    out = []
    for key, rows in groups.items():
        links: Dict[str, int] = {}
        duplicates = []
        for s, r in sorted(rows, key=lambda sr: (STORES.index(sr[0]), int(sr[1]["account"]))):
            if s in links:
                duplicates.append({"store": s, "account": int(r["account"])})
            else:
                links[s] = int(r["account"])
        if len(links) < 2:
            continue
        labels = Counter(str(r.get("label") or "").strip() for _, r in rows if str(r.get("label") or "").strip())
        name = (labels.most_common(1)[0][0] if labels else "")[:PERSON_NAME_MAX]
        email = key[2:] if key.startswith("e:") else next(
            (m for m in (_profile_contact(contacts, s, n) for s, n in links.items()) if m), "")
        out.append({"key": "S-" + hashlib.sha1(key.encode()).hexdigest()[:10], "name": name,
                    "phone_last4": key[-4:] if key.startswith("p:") else "", "login_kind": "phone" if key.startswith("p:") else "email",
                    "email": email, "links": links, "duplicates": duplicates,
                    "profiles": [{"store": s, "store_name": STORE_NAMES[s], "account": n,
                                  "label": next((str(r.get("label") or "") for s2, r in rows
                                                 if s2 == s and int(r["account"]) == n), "")} for s, n in links.items()],
                    "_login": key})
    out.sort(key=lambda g: (-len(g["links"]), g["name"].lower()))
    return [{k: v for k, v in g.items() if k != "_login"} for g in out]


def _suggestion_logins(user: Dict[str, Any] | None) -> Dict[str, str]:
    """{suggestion key: login key} (kept server-side: the phone is never sent with a suggestion)."""
    import hashlib
    out = {}
    for s in STORES:
        for r in _accounts_for(user).get(s, []):
            key = _login_key(r.get("email"))
            if key:
                out["S-" + hashlib.sha1(key.encode()).hexdigest()[:10]] = key
    return out


def _clean_person(data: Dict[str, Any], people: List[Dict[str, Any]], user: Dict[str, Any] | None,
                  current: Dict[str, Any] | None) -> Dict[str, Any]:
    from accounts import MAX_ACCOUNTS as _MAX
    errors: List[str] = []
    name = " ".join(str(data.get("name") or data.get("nickname") or "").split())[:PERSON_NAME_MAX]
    if not name:
        errors.append("Enter the person's name or nickname.")
    elif any(p.get("name", "").lower() == name.lower() and p.get("id") != (current or {}).get("id") for p in people):
        errors.append(f"'{name}' is already used for another person; pick a different nickname.")
    phone = _clean_phone(data.get("phone") if "phone" in data else (current or {}).get("phone"))
    if phone and not re.fullmatch(r"[6-9]\d{9}", phone):
        errors.append("The phone must be a 10-digit mobile number (starting 6-9).")
    email = str((data.get("email") if "email" in data else (current or {}).get("email")) or "").strip()
    if email and not EMAIL_RE.match(email):
        errors.append(f"'{email}' is not an email address.")
    raw_links = data.get("links") if "links" in data else (current or {}).get("links") or {}
    if not isinstance(raw_links, dict):
        raise SetupError("links must be an object like {\"amazon\": 7, \"croma\": 7}.")
    accounts = _accounts_for(None)
    taken = {(s, int(n)): p for p in people if p.get("id") != (current or {}).get("id")
             for s, n in (p.get("links") or {}).items() if str(n).lstrip("-").isdigit()}
    links: Dict[str, int] = {}
    for s_raw, n_raw in raw_links.items():
        s = store_key(s_raw)
        if not s:
            errors.append(f"Unknown store '{s_raw}'.")
            continue
        if n_raw in (None, "", 0, "0"):
            continue  # not on this store
        try:
            n = int(n_raw)
        except (TypeError, ValueError):
            errors.append(f"{STORE_NAMES[s]}: the profile must be a number 1-{_MAX}.")
            continue
        if not any(int(r["account"]) == n for r in accounts.get(s, [])):
            errors.append(f"{STORE_NAMES[s]} profile {n} is not set up.")
            continue
        require_owner(s, n, user)  # PermissionError -> 403
        other = taken.get((s, n))
        if other:
            errors.append(f"{STORE_NAMES[s]} profile {n} already belongs to '{other.get('name', '')}'.")
            continue
        links[s] = n
    if errors:
        raise SetupError(" ".join(errors))
    return {"name": name, "phone": phone, "email": email, "links": links}


def save_person(data: Dict[str, Any], user: Dict[str, Any] | None = None) -> Dict[str, Any]:
    """Create (no id) or update (id) one person; returns the person as list_people shows it."""
    import secrets
    if not isinstance(data, dict):
        raise SetupError("Send the person as a JSON object.")
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    with _lock:
        people = load_people()
        pid = str(data.get("id") or "")
        current = next((p for p in people if p["id"] == pid), None) if pid else None
        if pid and current is None:
            raise SetupError("That person no longer exists.")
        if current is not None and not _visible(current.get("owner"), user):
            raise PermissionError("This person belongs to another user.")
        clean = _clean_person(data, people, user, current)
        if current is not None:
            current.update(clean, updated_at=now)
            person = current
        else:
            person = {"id": "P-" + secrets.token_hex(4), **clean,
                      "owner": "admin" if not user or user.get("role") == "admin" else user["username"],
                      "created_at": now, "updated_at": now}
            people.append(person)
        _write_people(people)
    return {"person": _person_view(person, profile_index())}


def delete_person(pid: Any, user: Dict[str, Any] | None = None) -> Dict[str, Any]:
    """Remove a person record (the store profiles, sign-ins and orders are not touched)."""
    with _lock:
        people = load_people()
        person = next((p for p in people if p["id"] == str(pid or "")), None)
        if person is None:
            raise SetupError("That person no longer exists.")
        if not _visible(person.get("owner"), user):
            raise PermissionError("This person belongs to another user.")
        _write_people([p for p in people if p is not person])
    return {"deleted": person["id"]}


def accept_suggestions(keys: Any = "all", user: Dict[str, Any] | None = None) -> Dict[str, Any]:
    """Create one person per suggestion (all, or the listed keys). The name is the profiles' most common label (made
    unique with ' 2', ' 3' ...); the phone is the shared login when it is a mobile."""
    wanted = None if keys in (None, "all") else {str(k) for k in (keys if isinstance(keys, list) else [keys])}
    suggestions = [g for g in suggest_people(user) if wanted is None or g["key"] in wanted]
    logins = _suggestion_logins(user)
    created, errors = [], []
    for g in suggestions:
        login = logins.get(g["key"], "")
        base = g["name"] or (f"Phone ..{g['phone_last4']}" if g["phone_last4"] else "Person")
        names = {p.get("name", "").lower() for p in load_people()}
        name, i = base, 2
        while name.lower() in names:
            suffix = f" {i}"
            name, i = base[:PERSON_NAME_MAX - len(suffix)] + suffix, i + 1
        try:
            created.append(save_person({"name": name, "phone": login[2:] if login.startswith("p:") else "",
                                        "email": g["email"], "links": g["links"]}, user)["person"])
        except (SetupError, PermissionError) as exc:
            errors.append(f"{base}: {exc}")
    return {"created": created, "errors": errors, "suggestions_left": len(suggest_people(user))}


# ---------------------------------------------------------------- ready matrix (18 Dec 2026)
def _age_text(hours: float | None) -> str:
    if hours is None:
        return ""
    if hours < 1:
        return f"{max(0, int(hours * 60))} min ago"
    return f"{int(hours)} h ago" if hours < 48 else f"{int(hours // 24)} d ago"


def _signin_cell(rec: Dict[str, Any], now: datetime) -> Dict[str, Any]:
    """signin.status: signed_in | signed_out | stale (signed in, but checked > 24 h ago: 'unknown - check') |
    signing_in (window open now) | never_checked."""
    checked = str(rec.get("checked_at") or "")
    try:
        age = (now - datetime.strptime(checked, "%Y-%m-%d %H:%M:%S")).total_seconds() / 3600 if checked else None
    except ValueError:
        age = None
    if rec.get("watching"):
        status, text = "signing_in", "signing in now"
    elif "signed_in" not in rec:
        status, text = "never_checked", "never checked - check"
    elif not rec.get("signed_in"):
        status, text = "signed_out", "signed out" + (f" ({_age_text(age)})" if age is not None else "")
    elif age is None or age > STALE_SIGNIN_HOURS:
        status = "stale"
        text = "unknown — check" + (f" (signed in {_age_text(age)})" if age is not None else "")
    else:
        status, text = "signed_in", f"signed in ({_age_text(age)})"
    return {"status": status, "text": text, "signed_in": rec.get("signed_in") if "signed_in" in rec else None,
            "checked_at": checked, "age_hours": round(age, 1) if age is not None else None,
            "stale": status == "stale"}


def _address_cell(store: str, rec: Dict[str, Any], book: List[Dict[str, Any]]) -> Dict[str, Any]:
    """From the address summary read right after sign-in (signin_status.json): saved True / False / None (unknown)."""
    if store not in ADDRESS_PAGES:
        return {"saved": None, "count": None, "matches_book": None, "read_at": "",
                "note": f"{STORE_NAMES[store]} addresses are not read at sign-in; the chosen address is added at checkout."}
    a = rec.get("address") or {}
    if not a:
        return {"saved": None, "count": None, "matches_book": None, "read_at": "",
                "note": "Not read yet (read after the next sign-in or check)."}
    count = a.get("count")
    pins = [str(p) for p in (a.get("pins") or [])]
    match = None
    if book and pins:
        match = any(str(b.get("pincode") or "") in pins for b in book)
    return {"saved": bool(count) if count is not None else None, "count": count, "default": a.get("default"),
            "matches_book": match, "read_at": a.get("read_at", ""), "note": ""}


def _ready_cell(store: str, row: Dict[str, Any], item: Dict[str, Any], rec: Dict[str, Any], blocks: Dict[str, Any],
                book: List[Dict[str, Any]], can_type_card: bool, card_re, now: datetime) -> Dict[str, Any]:
    n = int(row["account"])
    signin = _signin_cell(rec, now)
    address = _address_cell(store, rec, book)
    login = str(row.get("email") or "")
    source = ("profile" if item.get("contact_email") else "person" if EMAIL_RE.match(str(item.get("person_email") or ""))
              else "login" if EMAIL_RE.match(login) else "")
    email = {"present": bool(source), "needed": store == "reliance", "source": source}
    b = blocks.get(f"{store}:{n}") or {}
    try:
        skipped = bool(b) and float(b.get("until", 0)) > now.timestamp()
    except (TypeError, ValueError):
        skipped = False
    reason = str(b.get("reason") or "") if skipped else ""
    card = {"saved_on_store": False if (reason and card_re is not None and card_re.search(reason)) else None,
            "can_type": can_type_card}
    problems = []
    if signin["status"] != "signed_in":
        problems.append(signin["text"])
    if address["saved"] is False:
        problems.append("no saved address on the store")
    if email["needed"] and not email["present"]:
        problems.append("needs a contact email")
    if skipped:
        problems.append(f"skipped: {reason}"[:160])
    return {"store": store, "account": n, "label": row.get("label", ""), "signin": signin, "address": address,
            "email": email, "card": card,
            "skip": {"skipped": skipped, "reason": reason,
                     "until": datetime.fromtimestamp(float(b["until"])).strftime("%H:%M") if skipped else ""},
            "ready": not problems, "problems": problems}


def ready_matrix(user: Dict[str, Any] | None = None, now: datetime | None = None) -> Dict[str, Any]:
    """Person x store readiness from records only (nothing is opened): sign-in with its age (> 24 h = 'unknown -
    check'), address saved on the store (last read), contact email (Reliance needs one), card path, skip list."""
    now = now or datetime.now()
    accounts = _accounts_for(user)
    index = profile_index()
    signin = _signin_all()
    try:
        import bulk_fill
        blocks = bulk_fill._load_blocks()
        card_re = getattr(bulk_fill, "CARD_NOT_SAVED", None)
    except Exception:  # noqa: BLE001
        blocks, card_re = {}, None
    try:
        import delivery_addresses
        book = delivery_addresses.list_for(user)  # 19 Dec 2026: the ready grid checks the user's own addresses
    except Exception:  # noqa: BLE001
        book = []
    try:
        can_type = any(c.get("full_details") for c in list_cards())
    except Exception:  # noqa: BLE001
        can_type = False
    cells: Dict[Tuple[str, int], Dict[str, Any]] = {}
    for s in STORES:
        for r in accounts.get(s, []):
            n = int(r["account"])
            cells[(s, n)] = _ready_cell(s, r, index.get((s, n)) or {}, signin.get(f"{s}:{n}") or {}, blocks, book,
                                        can_type, card_re, now)
    people_rows, linked = [], set()
    for p in load_people():
        if not _visible(p.get("owner"), user):
            continue
        stores = {}
        for s in STORES:
            n = (p.get("links") or {}).get(s)
            try:
                cell = cells.get((s, int(n))) if n not in (None, "") else None
            except (TypeError, ValueError):
                cell = None
            if cell is not None:
                linked.add((s, int(n)))
            stores[s] = cell
        filled = [c for c in stores.values() if c]
        people_rows.append({"person": {"id": p["id"], "name": p.get("name", ""),
                                       "phone_last4": str(p.get("phone") or "")[-4:]},
                            "stores": stores, "ready": sum(1 for c in filled if c["ready"]), "total": len(filled)})
    unlinked = [c for k, c in cells.items() if k not in linked]
    all_cells = list(cells.values())
    summary = {"profiles": len(all_cells), "ready": sum(1 for c in all_cells if c["ready"]),
               "signed_out": sum(1 for c in all_cells if c["signin"]["status"] == "signed_out"),
               "stale": sum(1 for c in all_cells if c["signin"]["status"] == "stale"),
               "never_checked": sum(1 for c in all_cells if c["signin"]["status"] == "never_checked"),
               "address_missing": sum(1 for c in all_cells if c["address"]["saved"] is False),
               "email_missing": sum(1 for c in all_cells if c["email"]["needed"] and not c["email"]["present"]),
               "skipped": sum(1 for c in all_cells if c["skip"]["skipped"])}
    return {"people": people_rows, "unlinked": unlinked, "summary": summary, "stores": list(STORES),
            "store_names": STORE_NAMES, "stale_after_hours": STALE_SIGNIN_HOURS,
            "generated_at": now.strftime("%Y-%m-%d %H:%M:%S")}
