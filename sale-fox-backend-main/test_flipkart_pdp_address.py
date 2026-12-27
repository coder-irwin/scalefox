"""19 Dec 2026: Flipkart's product page judges the item against its 'Delivery details' address; the run picks the CHOSEN
saved address in Flipkart's 'Select delivery address' panel before Buy Now (layout as seen read-only 19 Dec 01:05)."""
import sys, unittest
from pathlib import Path
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE)); sys.path.insert(0, str(HERE / "automation"))
import tests_support  # noqa: F401,E402
from selenium import webdriver  # noqa: E402

PAGE = """<html><body><h1>vivo T4 Lite</h1>
<div><div>Delivery details</div>
 <div id=row onclick="document.getElementById('panel').style.display='block'">House n.o 12 near Test cyber cafe, Sample Colony, Noida, Uttar Pradesh</div>
 <div>Delivery by Monday, 21 Dec</div></div>
<div id=panel style="display:none"><div>Select delivery address</div><div>Use my current location</div>
 <div>Saved addresses <span>Add New</span></div>
 <div class=e onclick="pick(this)"><div>Sample Testname</div><div>House n.o 12 near Test cyber cafe, Sample Colony, Noida</div></div>
 <div class=e onclick="pick(this)"><div>Sample Testname</div><div>SECOND FLOOR, AB-12C, VILLAGE SAMPLEPUR, Samplepur Road, Testapuri, New Delhi</div></div>
</div>
<button>Buy now</button>
<script>function pick(e){ document.getElementById('row').innerText = e.children[1].innerText; document.getElementById('panel').style.display='none'; }</script>
</body></html>"""
NO_TESTAPURI = PAGE.replace("SECOND FLOOR, AB-12C, VILLAGE SAMPLEPUR, Samplepur Road, Testapuri, New Delhi", "G123, Block G, Sector 23, Ghaziabad")
CHOSEN = {"label": "Testapuri office", "house": "Second Floor, AB-12C", "area": "Village Samplepur", "pincode": "110001"}


class FlipkartProductPageAddressTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        o = webdriver.ChromeOptions(); o.add_argument("--headless=new")
        cls.d = webdriver.Chrome(options=o)

    @classmethod
    def tearDownClass(cls):
        cls.d.quit()

    def engine(self):
        import unified_automation as ua
        e = ua.AutomationEngine("Flipkart", "https://www.flipkart.com/", "flipkart_profiles")
        e.run_context = {"delivery_address": CHOSEN}
        return e

    def load(self, html):
        import base64
        self.d.get("data:text/html;base64," + base64.b64encode(html.encode()).decode())

    def test_picks_the_chosen_saved_address(self):
        import unified_automation as ua
        self.load(PAGE)
        e = self.engine()
        ua._flipkart_pdp_choose_address(self.d, e)
        self.assertIn("AB-12C", self.d.find_element("id", "row").text)
        self.assertTrue(any("now set to the chosen address" in l for l in e.state["logs"]))  # 28 Dec 2026 wording (H18)

    def test_not_saved_on_the_account_goes_on_to_add_it_at_checkout(self):
        # 27 Dec 2026 (owner, Phase B / G1): no stop here any more; checkout adds the address with Flipkart's own form
        import unified_automation as ua
        self.load(NO_TESTAPURI)
        e = self.engine()
        ua._flipkart_pdp_choose_address(self.d, e)   # no exception
        self.assertTrue(e.run_context.get("address_add_at_checkout"))
        self.assertTrue(any("adds it at checkout" in l for l in e.state["logs"]))

    def test_already_the_chosen_address_does_nothing(self):
        import unified_automation as ua
        self.load(PAGE.replace("House n.o 12 near Test cyber cafe, Sample Colony, Noida, Uttar Pradesh", "Second Floor, AB-12C, Testapuri"))
        e = self.engine()
        ua._flipkart_pdp_choose_address(self.d, e)
        self.assertEqual(self.d.find_element("id", "panel").value_of_css_property("display"), "none")

    def test_no_chosen_address_is_a_no_op(self):
        import unified_automation as ua
        self.load(PAGE)
        e = self.engine(); e.run_context = {}
        ua._flipkart_pdp_choose_address(self.d, e)
        self.assertIn("Noida", self.d.find_element("id", "row").text)


    def test_chooser_that_does_not_open_is_not_called_not_saved(self):
        # 19 Dec 00:45 live: the click did not open the panel and the run said "not saved" (wrong); now: checkout decides
        import unified_automation as ua
        self.load(PAGE.replace('onclick="document.getElementById(\'panel\').style.display=\'block\'"', ""))
        e = self.engine()
        ua._flipkart_pdp_choose_address(self.d, e)   # no exception
        self.assertTrue(any("did not open" in l for l in e.state["logs"]))


if __name__ == "__main__":
    unittest.main()
