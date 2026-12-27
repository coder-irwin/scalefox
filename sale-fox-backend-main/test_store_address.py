"""17 Dec 2026 13:48 (owner): Orders rows were blank under 'Delivery address' when nobody chose one."""
import sys, unittest
from pathlib import Path
from unittest import mock
sys.path.insert(0, str(Path(__file__).resolve().parent)); sys.path.insert(0, str(Path(__file__).resolve().parent / "automation"))
import tests_support  # noqa: F401,E402

FK = """Sample Testname\nChange\nSECOND FLOOR, AB-12C, VILLAGE SAMPLEPUR, Samplepur Road, Testapuri\nNew Delhi\nDelhi - 110001\nPhone number: 9000000002"""
AMZ = "Delivering to Testraj Singh\nSECOND FLOOR, AB-12C, VILLAGE SAMPLEPUR, Samplepur Road, Testapuri,\nNEW DELHI, DELHI, 110001, India"


class StoreAddress(unittest.TestCase):
    def test_reads_flipkart_and_amazon_blocks(self):
        from order_log import address_from_page_text as f
        self.assertIn("110001", f(FK)); self.assertIn("AB-12C", f(FK))
        self.assertIn("Testraj Singh", f(AMZ)); self.assertIn("110001", f(AMZ))

    def test_prices_and_ids_are_not_addresses(self):
        from order_log import address_from_page_text as f
        self.assertEqual(f("Order Total: ₹795.00\nItems: ₹790"), "")
        self.assertEqual(f("Order ID 110058123456"), "")

    def test_note_only_when_nothing_chosen(self):
        from order_log import note_store_address
        eng = mock.Mock(brand="Flipkart", run_context={}); drv = mock.Mock(); drv.execute_script.return_value = FK
        self.assertIn("110001", note_store_address(eng, drv))
        self.assertIn("(as shown by Flipkart)", eng.run_context["delivery_address"])
        eng2 = mock.Mock(brand="Flipkart", run_context={"delivery_address": {"label": "Testapuri office"}})
        self.assertEqual(note_store_address(eng2, drv), "")
        self.assertEqual(eng2.run_context["delivery_address"], {"label": "Testapuri office"})


if __name__ == "__main__":
    unittest.main()
