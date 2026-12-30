"""29 Dec 2026 live finding (JioMart profile 3): the cart drew only '1 item is out of stock' (div.cart__outOfStockItem,
To pay Rs 0). The cart reader waited for item cards, reloaded for 90+ s and stopped the run 'cart did not finish
loading'. An out-of-stock-only cart is a drawn cart with nothing to order."""
import os, sys, time, unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [HERE, os.path.join(HERE, "automation")]
import tests_support  # noqa: F401,E402
import unified_automation as ua  # noqa: E402


class Eng:
    def __init__(self):
        self.logs = []

    def log(self, m, level="INFO"):
        self.logs.append(m)


class OosCartTests(unittest.TestCase):
    def wait(self, page_state, seconds=0.4):
        drv = mock.MagicMock()
        drv.execute_script.return_value = dict(page_state)
        eng = Eng()
        t = time.monotonic()
        st = ua._jiomart_wait_cart(drv, eng, seconds)
        return st, eng, time.monotonic() - t

    def test_out_of_stock_only_cart_counts_as_drawn(self):
        st, eng, took = self.wait({"items": [], "outOfStock": ["Apple iPhone 13 128 GB, Blue"], "empty": False,
                                   "skeleton": False, "loader": False})
        self.assertEqual(st["status"], "empty")
        self.assertTrue(st.get("out_of_stock_only"))
        self.assertLess(took, ua.JIOMART_OOS_SETTLE + 0.5)  # 30 Dec 2026: one second look, then believed
        self.assertTrue(any("out-of-stock" in m and "iPhone 13" in m for m in eng.logs))

    def test_grey_placeholders_still_loading(self):
        st, _, _ = self.wait({"items": [], "outOfStock": [], "empty": False, "skeleton": True, "loader": False})
        self.assertEqual(st["status"], "loading")

    def test_item_cards_win_over_out_of_stock_block(self):
        st, _, _ = self.wait({"items": [{"text": "Tech4GSM Battery", "qty": 1}], "outOfStock": ["iPhone 13"],
                              "empty": False, "skeleton": False, "loader": False})
        self.assertEqual(st["status"], "items")

    def test_page_script_reads_the_out_of_stock_block(self):
        self.assertIn("div.cart__outOfStockItem", ua._JIOMART_CART_STATE_JS)


if __name__ == "__main__":
    unittest.main()
