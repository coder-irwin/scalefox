"""27 Dec 2026 (owner, Phase B / G1): Flipkart, chosen address NOT saved on the profile's account. The product page no
longer stops ("not saved on this Flipkart account"); the run goes on and checkout adds the address with Flipkart's own
form. The run stops only when adding fails, with a clear message. One replica sequence (synthetic pages, headless
Chrome, nothing contacted): product page chooser without the address -> checkout panel -> + Add New -> form -> saved."""
import base64
import os
import sys
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE / "automation"))
import tests_support  # noqa: F401,E402
import test_flipkart_address as checkout_pages  # noqa: E402  (the existing checkout add-address replica)

ADDR = dict(checkout_pages.ADDR)
PDP = """<html><body><h1>Test Phone 5G</h1>
<div><div>Delivery details</div>
 <div id=row onclick="document.getElementById('panel').style.display='block'">House 12, Sample Colony, Noida, Uttar Pradesh</div>
 <div>Delivery by Monday, 29 Dec</div></div>
<div id=panel role=dialog style="display:none"><div>Select delivery address</div><div>Use my current location</div>
 <div>Saved addresses <span>Add New</span></div>
 <div class=e onclick="pick(this)"><div>Account Name</div><div>House 12, Sample Colony, Noida</div></div>
 <div class=e onclick="pick(this)"><div>Account Name</div><div>G123, Block G, Sector 23, Ghaziabad</div></div>
 <button aria-label="Close" onclick="document.getElementById('panel').style.display='none'">x</button>
</div>
<button>Buy now</button>
<script>function pick(e){ document.getElementById('row').innerText = e.children[1].innerText; document.getElementById('panel').style.display='none'; }</script>
</body></html>"""
OTHER_ONLY = ('<div onclick="pick(this.innerText)">Example Tradenet <span>Selected</span><br>'
              'Sample Garden, New Delhi, 110002</div>')


@unittest.skipIf(os.environ.get("SKIP_BROWSER_TESTS"), "browser tests disabled")
class FlipkartAddAtCheckoutTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from selenium import webdriver
        o = webdriver.ChromeOptions()
        o.add_argument("--headless=new")
        o.add_argument("--window-size=1300,900")
        cls.d = webdriver.Chrome(options=o)

    @classmethod
    def tearDownClass(cls):
        cls.d.quit()

    def engine(self):
        import unified_automation as ua
        e = ua.AutomationEngine("Flipkart", "https://www.flipkart.com/", "flipkart_profiles")
        e.run_context = {"delivery_address": ADDR, "account": 4}
        return e

    def load(self, html):
        self.d.get("data:text/html;base64," + base64.b64encode(html.encode()).decode())

    def test_product_page_goes_on_and_checkout_adds_the_address(self):
        import unified_automation as ua
        e = self.engine()
        self.load(PDP)
        with mock.patch.object(ua.time, "sleep"):
            ua._flipkart_pdp_choose_address(self.d, e)           # no stop on the product page
        self.assertTrue(e.run_context["address_add_at_checkout"])
        self.assertEqual(self.d.find_element("id", "panel").value_of_css_property("display"), "none")  # chooser closed
        self.assertIn("Noida", self.d.find_element("id", "row").text)  # never moved to another saved address
        self.d.get("data:text/html;charset=utf-8," + (checkout_pages.PAGE % OTHER_ONLY).replace("#", "%23"))
        with mock.patch.object(ua.time, "sleep"):
            ua._flipkart_apply_chosen_address(self.d, e, ADDR)  # checkout: + Add New -> form -> Save address
        self.assertEqual(self.d.execute_script("return window.saved"),
                         {"house": "Second Floor, AB-12C", "name": ADDR["name"], "mob": ADDR["mobile"]})
        self.assertIn("110001", self.d.execute_script("return document.getElementById('cur').innerText"))
        logs = "\n".join(map(str, e.state["logs"]))
        self.assertIn("adds it at checkout", logs)
        self.assertIn("saved the new address", logs)

    def test_adding_fails_stops_with_a_clear_message(self):
        import unified_automation as ua
        e = self.engine()
        self.load(PDP)
        with mock.patch.object(ua.time, "sleep"):
            ua._flipkart_pdp_choose_address(self.d, e)
        bad = {**ADDR, "area": "Nowhere Lane", "pincode": "560001"}
        self.d.get("data:text/html;charset=utf-8," + (checkout_pages.PAGE % OTHER_ONLY).replace("#", "%23"))
        with mock.patch.object(ua.time, "sleep"), self.assertRaises(RuntimeError) as ctx:
            ua._flipkart_apply_chosen_address(self.d, e, bad)
        self.assertIn("did not find PIN 560001", str(ctx.exception))
        self.assertIn("Nothing was ordered", str(ctx.exception))
        self.assertIsNone(self.d.execute_script("return window.saved || null"))  # nothing half-saved

    def test_saved_address_is_still_picked_on_the_product_page(self):
        import unified_automation as ua
        e = self.engine()
        self.load(PDP.replace("G123, Block G, Sector 23, Ghaziabad", "SECOND FLOOR, AB-12C, Samplepur Road, Testapuri"))
        with mock.patch.object(ua.time, "sleep"):
            ua._flipkart_pdp_choose_address(self.d, e)
        self.assertIn("AB-12C", self.d.find_element("id", "row").text)
        self.assertFalse(e.run_context.get("address_add_at_checkout"))


if __name__ == "__main__":
    unittest.main()
