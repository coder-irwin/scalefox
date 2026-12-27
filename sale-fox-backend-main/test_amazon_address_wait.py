"""16 Dec 2026: the chosen-address step on Amazon read the checkout page once; on the cart checkout (2 units) the
'Delivering to' block had not rendered yet and 3 of 3 runs stopped with "shows no 'Change'". It must wait for the block.
Nothing is contacted."""
import sys, unittest
from unittest import mock
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent / "automation"))
import tests_support  # noqa: F401,E402
import unified_automation as ua  # noqa: E402


class _Engine:
    def __init__(self): self.logs = []
    def log(self, m, level="INFO"): self.logs.append(m)


class _LateDriver:
    """The header text appears only on the 4th read (the page is still drawing)."""
    def __init__(self): self.reads = 0
    def execute_script(self, js, *a):
        if js is ua._AMZ_DELIVERING_JS:
            self.reads += 1
            return "" if self.reads < 4 else "Delivering to Sample Testname\nSECOND FLOOR, AB-12C, Testapuri, NEW DELHI, DELHI, 110001, India"
        return None


class AmazonAddressWaitTests(unittest.TestCase):
    def test_waits_for_the_delivering_block_before_judging(self):
        addr = {"label": "Testapuri office", "pincode": "110001", "line1": "AB-12C SECOND FLOOR", "city": "New Delhi"}
        eng, drv = _Engine(), _LateDriver()
        with mock.patch.object(ua.time, "sleep"), mock.patch("delivery_addresses.matches", side_effect=lambda a, t: "110001" in t):
            ua._amazon_apply_chosen_address(drv, eng, addr)
        self.assertEqual(drv.reads, 4)
        self.assertTrue(any("already delivers" in m for m in eng.logs))

    def test_still_fails_honestly_when_nothing_ever_renders(self):
        class Never:
            def execute_script(self, js, *a): return "" if js is ua._AMZ_DELIVERING_JS else None
        with mock.patch.object(ua.time, "sleep"), self.assertRaises(RuntimeError) as cm:
            ua._amazon_apply_chosen_address(Never(), _Engine(), {"label": "x"})
        self.assertIn("no 'Change'", str(cm.exception))


if __name__ == "__main__":
    unittest.main()
