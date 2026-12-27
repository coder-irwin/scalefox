"""Apple official store payment step: routed through the shared brand processor (brand_payment.py, 19 Dec 2026).

The earlier stand-alone class pressed generic 'Place order' / 'Pay now' wording and typed cards into any visible box;
it is replaced by BrandPaymentSystem, which uses the store adapter (brand_checkout/apple.py) and the marketplaces'
approval gate, saved-card, bank-OTP and UPI-QR machinery. The class name stays for existing imports."""
from .brand_payment import BrandPaymentSystem


class ApplePaymentSystem(BrandPaymentSystem):
    store_key = "apple"

    def __init__(self):
        super().__init__("apple", "Apple")
