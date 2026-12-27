"""For H18 (needs the proposed product_details.patch / product_identity.patch applied). Synthetic text only.
Issue D: Croma details read through croma_details; issue E: Flipkart 'Colour: Black Suitable For' and the cable
titled 'iPhone'."""
import sys, unittest
from pathlib import Path
from unittest import mock
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import tests_support  # noqa: F401,E402
from app import app  # noqa: E402
import product_details as pd  # noqa: E402
import product_identity as pi  # noqa: E402

FK_SPECS = ("<html><body><div>Specifications</div><div>General</div><div>Sales Package</div><div>1 cable</div>"
            "<div>Number of Contents in Sales Package</div><div>1</div>"
            "<div>Type</div><div>USB</div><div>Color</div><div>Black</div><div>Suitable For</div><div>Mobile, Tablet</div>"
            "<div>Cable Length</div><div>1 m</div></body></html>")
STATE = {"pdpReducer": {"pdpData": {"code": "900001", "name": "Zentra Volt", "keyFeature1": "Length: 1.5 m",
                                    "variantInfo": [{"name": "Brand Color", "value": "Graphite"}]}},
         "pdpPriceReducer": {"pdpPriceData": {"sellingPrice": {"value": "349.00"}, "mrp": {"value": "899.00"}}}}


class ProposedHookupTests(unittest.TestCase):
    def setUp(self):
        pd._cache.clear()

    def test_flipkart_colour_stops_at_next_label(self):
        f = pd.extract_flipkart(FK_SPECS)
        self.assertEqual(f["colour"], "Black")
        self.assertIn("Sales Package: 1 cable", f["specs"])
        self.assertIn("Suitable For: Mobile, Tablet", f["specs"])

    def test_croma_details_filled(self):
        with mock.patch.object(pd, "_fetch_croma_state", return_value=STATE):
            r = pd.get_details("croma", "https://www.croma.com/x/p/900001")
        self.assertIsNone(r["error"])
        self.assertEqual((r["fields"]["price"], r["fields"]["colour"]), ("₹349", "Graphite"))
        self.assertIn("delivery", r["missing"])
        self.assertIn("JavaScript", r["note"])

    def test_croma_without_open_window_is_an_error_with_the_note(self):
        r = pd.get_details("croma", "https://www.croma.com/x/p/900002")  # no Croma profile in the test data root
        self.assertIn("Croma browser window is not open", r["error"])
        self.assertIn("JavaScript", r["note"])

    def test_cable_for_iphone_is_not_an_iphone(self):
        ident = pi.parse("Acme USB Type C Cable 1 m Fast PD Charging for iPhone", "flipkart")
        self.assertNotEqual(ident["model"], "iphone")
        self.assertNotEqual(pi.display_name(ident), "iPhone")
        self.assertEqual(pi.parse("Apple iPhone 15 (Black, 128 GB)", "flipkart")["model"], "iphone 15")
        self.assertEqual(pi.parse("Samsung Galaxy S25 5G Smartphone with Galaxy AI (Navy, 12GB RAM, 256GB Storage)")["brand"],
                         "samsung")


if __name__ == "__main__":
    unittest.main()
