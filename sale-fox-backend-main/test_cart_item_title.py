"""Cart row text -> product name (bug #9: Flipkart logged 'Only few left' as the item)."""
import sys, unittest
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent)); sys.path.insert(0, str(Path(__file__).resolve().parent / "automation"))
import tests_support  # noqa: F401,E402
import unified_automation as ua  # noqa: E402


class CartItemTitle(unittest.TestCase):
    def test_flipkart_stock_label_is_skipped(self):
        text = "Only few left\nAi+ Pulse 2 (Black, 128 GB)\n6 GB RAM\n₹11,197\n₹14,999\n25% Off\nSave for later\nRemove"
        self.assertEqual(ua._cart_item_title(text), "Ai+ Pulse 2 (Black, 128 GB)")

    def test_other_labels_and_prices(self):
        self.assertEqual(ua._cart_item_title("Only 2 left\n₹199\nUrbn 60 W Pro Cord"), "Urbn 60 W Pro Cord")
        self.assertEqual(ua._cart_item_title("Sold by: Test Seller\nTest USB Cable"), "Test USB Cable")

    def test_plain_name_unchanged(self):
        self.assertEqual(ua._cart_item_title("Vivo T4 Lite 5G (Titanium Gold, 128 GB)\nQty: 1"), "Vivo T4 Lite 5G (Titanium Gold, 128 GB)")


if __name__ == "__main__":
    unittest.main()
