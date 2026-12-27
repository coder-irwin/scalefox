"""18 Dec 2026 09:38-09:41 live (client demo, JioMart): the cart page stayed on grey placeholders and the error said
'no quantity control', so the bulk run retried with fewer units. A cart that did not load is reported as such."""
import sys, unittest
from pathlib import Path
from unittest import mock
sys.path.insert(0, str(Path(__file__).resolve().parent)); sys.path.insert(0, str(Path(__file__).resolve().parent / "automation"))
import tests_support  # noqa: F401,E402
import bulk_fill  # noqa: E402


class CartNotLoadedTests(unittest.TestCase):
    def test_store_down_message_is_not_a_quantity_problem(self):
        msg = ("JioMart's cart page did not finish loading (only grey placeholders on screen), so the order could not go on. "
               "Nothing was ordered; JioMart is not answering right now - try again in a few minutes.")
        self.assertTrue(bulk_fill.STORE_NOT_ANSWERING.search(msg))
        self.assertIsNone(bulk_fill.ITEM_NOT_SETTABLE.search(msg))
        self.assertIsNone(bulk_fill.next_quantity(msg, 5))

    def test_quantity_setter_reports_the_unloaded_cart(self):
        import bulk_quantity
        src = Path(bulk_quantity.__file__).read_text()
        self.assertIn("cart page did not finish loading", src)


if __name__ == "__main__":
    unittest.main()
