"""Store-specific payment processors used by the unified automation API."""

from typing import Any, Dict, Optional

from .base_payment import BasePaymentSystem, DEFAULT_CARDS, get_configured_card, load_cards
from .flipkart_payment import FlipkartPaymentSystem
from .croma_payment import CromaPaymentSystem
from .amazon_payment import AmazonPaymentSystem
from .reliance_payment import ReliancePaymentSystem
from .jiomart_payment import JioMartPaymentSystem
from .vivo_payment import VivoPaymentSystem
from .apple_payment import ApplePaymentSystem
from .samsung_payment import SamsungPaymentSystem
from .brand_payment import BrandPaymentSystem, NOT_ORDERING_YET, READY_METHODS
from .brand_pay_pages import UPI_MODE_WORDS, UPI_MODES, upi_id_required_message, upi_mode


PAYMENT_SYSTEMS: Dict[str, BasePaymentSystem] = {
    "flipkart": FlipkartPaymentSystem(),
    "croma": CromaPaymentSystem(),
    "amazon": AmazonPaymentSystem(),
    "reliance": ReliancePaymentSystem(),
    "jiomart": JioMartPaymentSystem(),
    "vivo": VivoPaymentSystem(),
    "apple": ApplePaymentSystem(),
    "samsung": SamsungPaymentSystem(),
    "xiaomi": BrandPaymentSystem("xiaomi", "Xiaomi"),   # 23 Dec 2026: signed-in Mi checkout (brand_payment)
    "oppo": BrandPaymentSystem("oppo", "OPPO"),         # 24 Dec 2026: OPPO's payment page (brand_pay_pages)
}

# Requirement (PRD / owner 16 Dec 2026): the stores the app may order from (audit bug #1: no other store is reachable
# for ordering). 19 Dec 2026 (Phase 2, brand-store checkout): Samsung and Apple order through the same machinery
# (brand_checkout/orders.py + payment_systems/brand_payment.py); Vivo, OPPO and Xiaomi are not ordering yet
# (NOT_ORDERING_YET says why; they keep search, compare and the Test-only checkout).
# 23 Dec 2026: vivo orders too (signed-in profiles; 'Place order' behind the approval gate, the method is then picked
# on vivo's own payment page - brand_payment._VivoHooks).
# 23 Dec 2026 (Mi helper): Xiaomi too, on its signed-in profiles (checkout radios 'Online payment' / 'Cash On Delivery',
# final button 'Pay now'; brand_payment._XiaomiHooks).
# 24 Dec 2026 (owner-approved build #1): OPPO too - 'Place order' then UPI (UPI ID only) / Net Banking on its payment page.
ORDERING_STORES = ("amazon", "flipkart", "jiomart", "croma", "reliance", "samsung", "apple", "vivo", "xiaomi", "oppo")

PAYMENT_METHODS_BY_PLATFORM: Dict[str, list[str]] = {
    "amazon": ["cod", "upi", "cards", "netbanking"],
    "apple": list(READY_METHODS["apple"]),      # cards, netbanking (UPI: Apple's QR step not seen yet)
    "croma": ["cards", "emi", "upi", "netbanking"],  # no COD on Croma's payment page (observed 7 Dec 2026)
    "flipkart": ["cod", "upi", "cards", "netbanking"],
    "jiomart": ["cod", "upi", "cards", "netbanking"],  # JioOnePay net banking (observed 8 Dec 2026)
    "reliance": ["cod", "upi", "cards", "netbanking"],  # same JioOnePay gateway, after Reliance's Pay Now
    "samsung": list(READY_METHODS["samsung"]),  # upi, cards, netbanking (no COD on Samsung's payment step, 19 Dec)
    # 23 Dec 2026 (signed in): confirm page = 'Online payments' only (no COD); vivo's payment FAQ lists UPI / cards /
    # Net Banking / EMI, picked on vivo's page after 'Place order' (that page not seen yet; EMI not offered here)
    "vivo": list(READY_METHODS["vivo"]),
    "xiaomi": list(READY_METHODS["xiaomi"]),    # cod, upi, cards, netbanking (mi.com/in/checkout, 23 Dec 2026)
    "oppo": list(READY_METHODS["oppo"]),        # upi (UPI ID only, no QR), netbanking (payment.oppo.com, 24 Dec 2026)
}

# 24 Dec 2026 (owner): how each store's UPI step works - 'qr' (the store shows a UPI QR; the UPI ID stays optional),
# 'upi_id_required' (OPPO: no QR, the UPI ID is required and the store sends the request to that UPI app), 'not_seen'
# (Apple). Mi: 'qr' (Juspay's 'Generate QR Code', seen 24 Dec 2026).
UPI_MODE_BY_PLATFORM: Dict[str, str] = {k: upi_mode(k) for k in PAYMENT_METHODS_BY_PLATFORM}


def get_payment_system(brand_name: str) -> BasePaymentSystem:
    """Return the dedicated processor or fail for an unsupported platform."""
    brand_key = str(brand_name).strip().lower()
    aliases = {"reliance digital": "reliance", "jio mart": "jiomart"}
    key = aliases.get(brand_key, brand_key)
    if key not in PAYMENT_SYSTEMS:
        raise ValueError(f"No payment automation is configured for {brand_name!r}.")
    return PAYMENT_SYSTEMS[key]


def handle_platform_payment(
    platform: str,
    driver,
    engine,
    product_name: str,
    payment_method: str = "cards",
    upi_id: str = "",
    card_index: int = 0,
    custom_card: Optional[Dict[str, Any]] = None,
    quantity: int = 1,
    gst_number: str = "",
    customer_info: Optional[Dict[str, Any]] = None,
) -> bool:
    """Validate the selected store/method and delegate to its processor."""
    platform_key = str(platform).strip().lower()
    aliases = {"reliance digital": "reliance", "jio mart": "jiomart"}
    platform_key = aliases.get(platform_key, platform_key)
    payment_method = str(payment_method).strip().lower()
    supported_methods = PAYMENT_METHODS_BY_PLATFORM.get(platform_key)
    if supported_methods is None:
        raise ValueError(f"No payment automation is configured for {platform!r}.")
    if payment_method not in supported_methods:
        if payment_method == "upi" and upi_mode(platform_key) == "not_offered":
            raise ValueError(f"{get_payment_system(platform_key).brand_name} does not offer UPI on its website: pay by "
                             "card or Net Banking. Nothing was ordered.")
        raise ValueError(
            f"{payment_method!r} payment is not supported for {platform_key}."
        )
    # UPI ID is optional (pay from any UPI app) on QR stores; its format is checked in validate_checkout_request.
    # 24 Dec 2026: a store that takes only a UPI ID (OPPO) refuses UPI without one, before anything is pressed.
    if payment_method == "upi" and upi_mode(platform_key) == "upi_id_required" and not str(upi_id or "").strip():
        raise ValueError(upi_id_required_message(get_payment_system(platform_key).brand_name) + " Nothing was ordered.")
    if payment_method in {"cards", "card", "credit_debit", "emi"}:
        get_configured_card(engine, card_index, custom_card)

    processor = get_payment_system(platform_key)
    common: Dict[str, Any] = {
        "driver": driver,
        "engine": engine,
        "product_name": product_name,
        "payment_method": payment_method,
        "upi_id": upi_id,
        "card_index": card_index,
        "custom_card": custom_card,
        "customer_info": customer_info,
    }
    if platform_key == "flipkart":
        common["quantity"] = quantity
    elif platform_key == "croma":
        common["gst_number"] = gst_number
    if not processor.process_payment(**common):
        raise RuntimeError(f"The {platform_key} payment flow did not complete successfully.")
    return True


__all__ = [
    "BasePaymentSystem",
    "load_cards",
    "get_configured_card",
    "DEFAULT_CARDS",
    "FlipkartPaymentSystem",
    "CromaPaymentSystem",
    "AmazonPaymentSystem",
    "ReliancePaymentSystem",
    "JioMartPaymentSystem",
    "VivoPaymentSystem",
    "ApplePaymentSystem",
    "SamsungPaymentSystem",
    "BrandPaymentSystem",
    "NOT_ORDERING_YET",
    "UPI_MODE_BY_PLATFORM",
    "UPI_MODE_WORDS",
    "UPI_MODES",
    "upi_id_required_message",
    "upi_mode",
    "ORDERING_STORES",
    "PAYMENT_SYSTEMS",
    "PAYMENT_METHODS_BY_PLATFORM",
    "get_payment_system",
    "handle_platform_payment",
]
