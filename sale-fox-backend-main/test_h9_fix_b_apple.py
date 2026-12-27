"""H9 fix F14 (28 Dec 2026): Apple's bag total was captured with the sentence's full stop ("₹79,900.00.") and compared
with the review-page total as a string, so equal totals counted as a mismatch (and max_total crashed on "79900.00.").
The totals are now parsed to numbers and compared numerically. No browser: a fake driver returns the page text."""
import sys
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE)); sys.path.insert(0, str(HERE / "automation"))
import tests_support  # noqa: F401,E402
from brand_checkout import apple  # noqa: E402
from brand_checkout.apple import AppleAdapter  # noqa: E402
from brand_checkout.base import OK  # noqa: E402


class FakeDriver:
    def __init__(self, text):
        self.text = text

    def get(self, url):
        pass

    def execute_script(self, script, *args):
        return self.text


def adapter(text="", **state):
    a = AppleAdapter(FakeDriver(text), lambda m, lvl="INFO": None, {"quantity": 1})
    a._title, a._ship_pin = "Test Phone X 128GB White", "110001"
    for k, v in state.items():
        setattr(a, k, v)
    return a


def review(total):
    return {"items": [{"title": "Test Phone X 128GB White", "quantity": 1, "price": total}], "total": total,
            "gstin": "", "business_name": "", "pay_with": "UPI", "ship_to": "Somewhere 110001"}


class AppleTotals(unittest.TestCase):
    def test_amount_parser(self):
        for text, want in (("₹79,900.00.", 79900.0), ("₹79,900.00", 79900.0), ("₹ 1,29,900", 129900.0),
                           ("₹12999.00", 12999.0), ("Rs. 499.", 499.0), ("", None), ("?", None), (None, None)):
            self.assertEqual(apple._amount(text), want, text)

    def test_open_cart_drops_the_full_stop(self):
        a = adapter("Review your bag.\nTest Phone X 128GB White\nYour bag total is ₹79,900.00.\nCheck Out")
        a.lines = lambda: [{"title": "Test Phone X 128GB White", "quantity": 1}]
        a.bag_alert = lambda: ""
        a._bot = lambda step: None
        r = a.open_cart()
        self.assertEqual(r.state, OK)
        self.assertEqual(a._bag_total, "₹79,900.00")
        self.assertEqual(r.data["total"], "₹79,900.00")

    def test_equal_totals_are_not_a_mismatch(self):
        for bag, page in (("₹79,900.00.", "₹79,900.00"), ("₹79,900.00", "₹79900.00"), ("₹79,900", "₹79,900.00")):
            bad = adapter(_bag_total=bag)._review_checks(review(page), check_payment=False)
            self.assertFalse([b for b in bad if b.startswith("total")], (bag, page, bad))

    def test_different_totals_still_refused(self):
        bad = adapter(_bag_total="₹79,900.00")._review_checks(review("₹89,900.00"), check_payment=False)
        self.assertTrue([b for b in bad if b.startswith("total:")], bad)

    def test_max_total_with_trailing_full_stop(self):
        a = adapter(_bag_total="", req={"quantity": 1, "max_total": 80000})
        self.assertFalse([b for b in a._review_checks(review("₹79,900.00."), check_payment=False) if "allowed" in b])
        a = adapter(_bag_total="", req={"quantity": 1, "max_total": 70000})
        self.assertTrue([b for b in a._review_checks(review("₹79,900.00."), check_payment=False) if "allowed" in b])


if __name__ == "__main__":
    unittest.main()
