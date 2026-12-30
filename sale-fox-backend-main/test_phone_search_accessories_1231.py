"""31 Dec 2026 (live, test app): the phone search 'iphone 13' listed accessories as EXACT matches - a 'Silicone Back
Cover Case' (JioMart), an 'Adapter Charger & Cable' and a 'Magsafe Powerbank' (Amazon). On a phone search a listing
that names an accessory and no storage size is an accessory (product_query.is_accessory_listing); the registry keeps it
out of the exact matches. Titles below are the ones seen live (public product names, no personal data)."""
import sys, unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent
sys.path[:0] = [str(ROOT), str(ROOT / "automation")]
import tests_support  # noqa: F401,E402
import product_query as q  # noqa: E402
import scraper_registry  # noqa: E402

ACCESSORIES = [
    "Yellowcult Apple iPhone 13 New Pink Silicone Back Cover Case (6.1inch)",
    "20W SuperFast Adapter Charger & Cable (Apple-MFi Certified) Compatible with iPhone 14/14Plus/14Pro/14Promax 13/13Pro",
    "boAt EnergyShroom PB331 (Magsafe) 10000mAh Magnetic Wireless Powerbank, 15W Wireless & 22.5W Wired Charging for "
    "(iPhone 16, 15, 14, 13 & 12)",
    "iPhone 13 Case Orange, Slim Fit Shockproof Back Cover with Camera Guard",
]
PHONES = [
    "Apple iPhone 13 128 GB, Midnight (Black)",
    "Apple iPhone 13 (128GB) - Midnight",
    "vivo T4 Lite 5G (Prism Blue, 4GB RAM, 128GB Storage) | Charger in the box",
    "Apple iPhone 16 (White)",
]


class AccessoryListing(unittest.TestCase):
    def test_accessories_on_a_phone_search(self):
        for t in ACCESSORIES:
            with self.subTest(t=t[:40]):
                self.assertTrue(q.is_accessory_listing("iphone 13", t))

    def test_phones_are_kept(self):
        for t in PHONES:
            with self.subTest(t=t[:40]):
                self.assertFalse(q.is_accessory_listing("iphone 13", t))

    def test_power_bank_is_never_a_related_pick(self):
        self.assertTrue(q.is_add_on_listing("iphone 13", ACCESSORIES[2]))
        self.assertFalse(q.is_add_on_listing("iphone 13", PHONES[0]))

    def test_accessory_searches_keep_accessories(self):
        self.assertFalse(q.is_accessory_listing("iphone 13 case", ACCESSORIES[3]))
        self.assertFalse(q.is_accessory_listing("power bank", "Xiaomi Power Bank 4i 10000mAh 22.5W Fast Charge"))
        self.assertFalse(q.is_accessory_listing("usb cable", "Portronics USB Type C Cable 3 A 1 m Konnect B"))


class RegistryGate(unittest.TestCase):
    def test_accessories_are_not_exact_matches_for_a_phone_search(self):
        listings = [{"title": t, "price": "₹299", "price_num": 299, "url": f"https://www.jiomart.com/product/a{i}"}
                    for i, t in enumerate(ACCESSORIES)]
        listings.append({"title": PHONES[0], "price": "₹39,990", "price_num": 39990,
                         "url": "https://www.jiomart.com/product/phone", "brand": "Apple"})

        class FakeJioMart:
            def __init__(self, pincode=None):
                pass

            def scrape_catalog(self, **_kw):
                return [dict(x) for x in listings]

        payload = {"query": "iphone 13", "pages": 1, "pincode": "110001", "min_price": None, "max_price": None}
        with mock.patch.object(scraper_registry, "_load_class", return_value=FakeJioMart):
            out = scraper_registry.run_scraper("jiomart", payload, lambda *a: None)
        exact = [p["title"] for p in out if p.get("_match") == "exact"]
        self.assertEqual(exact, [PHONES[0]])
        self.assertFalse([p for p in out if p["title"] in ACCESSORIES and p.get("_match") == "exact"])


if __name__ == "__main__":
    unittest.main()
