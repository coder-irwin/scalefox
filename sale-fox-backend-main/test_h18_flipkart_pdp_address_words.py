"""28 Dec 2026 live (H15 issue B): the log said "Flipkart's product page already delivers to the chosen address
(<address-book entry>)" and, a second later, "not deliverable". The box shows the chosen ADDRESS; the item's deliverability
is Flipkart's separate answer, and the line now says both. Fakes only; nothing is contacted."""
import sys, unittest
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent)); sys.path.insert(0, str(Path(__file__).resolve().parent / "automation"))
import tests_support  # noqa: F401,E402
import unified_automation as ua  # noqa: E402

CHOSEN = {"label": "Testapuri office", "pincode": "110001", "house": "AB-12C", "area": "Testapuri Road"}


class _Row:
    text = "Deliver to: Sample Testname, AB-12C, Testapuri Road, New Delhi 110001"


class _Driver:
    def __init__(self, page):
        self.page = page

    def execute_script(self, js, *a):
        if js is ua._FK_PDP_ROW_JS:
            return _Row()
        if js is ua._FK_MAIN_TEXT_JS:
            return self.page
        return None


class _Engine:
    def __init__(self):
        self.logs, self.run_context = [], {"delivery_address": CHOSEN}

    def log(self, m, level="INFO"):
        self.logs.append((level, m))


class PdpAddressWordsTests(unittest.TestCase):
    def test_undeliverable_item_is_not_called_delivered(self):
        eng = _Engine()
        ua._flipkart_pdp_choose_address(_Driver("Delivery details ... Not deliverable in your location 1 left"), eng)
        level, msg = eng.logs[-1]
        self.assertNotIn("already delivers", msg)
        self.assertIn("is set to the chosen address (Testapuri office)", msg)
        self.assertIn("not deliverable there", msg)
        self.assertEqual(level, "WARNING")

    def test_deliverable_item(self):
        eng = _Engine()
        ua._flipkart_pdp_choose_address(_Driver("Delivery by Thu 31 Dec"), eng)
        self.assertEqual(eng.logs[-1], ("SUCCESS", "Flipkart's product page is set to the chosen address (Testapuri office)."))


if __name__ == "__main__":
    unittest.main()
