"""JioMart chosen-address step against the panel seen live on 17 Dec 2026 15:18 (profile 1, cart page): the header
'Work ⌄' opens 'Select delivery location' (was 'Choose your delivery address') with 'Saved addresses' rows; the current
one is marked "You're here". Replica page in headless Chrome; nothing is contacted."""
import os, sys, tempfile, unittest
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent)); sys.path.insert(0, str(Path(__file__).resolve().parent / "automation"))
import tests_support  # noqa: F401,E402

ADDR = {"label": "Testapuri office", "name": "Testraj Singh", "mobile": "9999999999", "pincode": "110001",
        "house": "SECOND FLOOR, AB-12C", "area": "VILLAGE SAMPLEPUR, Testapuri", "landmark": "Samplepur Market",
        "city": "DELHI", "state": "DELHI"}
WORK = "SECOND FLOOR, AB-12C, VILLAGE SAMPLEPUR, Village Samplepur, Testapuri, Samplepur Market, DELHI, DELHI, India, 110001"
HOME = "118 B, Demo Chowk Temple Road, GREATER_NOIDA, UTTAR PRADESH, India, 201306"

PAGE = """<html><body style='margin:0'>
<header style='height:60px'><div id=hdr onclick="document.getElementById('panel').style.display='block'">
 <div><div id=lbl>%(cur_label)s</div><div id=cur>%(cur_text)s</div></div></div></header>
<h2>Cart</h2>
<div id=panel style="display:none"><h3>Select delivery location</h3><input placeholder="Search for building, area, street name">
 <div>Use current location</div><div>Add new address</div><h4>Saved addresses</h4>
 <div class=row><div class=icon>%(work_mark)s</div><div onclick="pick('Work', WORK)"><div>Work</div><div>%(work)s</div></div></div>
 <div class=row><div class=icon>%(home_mark)s</div><div onclick="pick('Home', HOME)"><div>Home</div><div>%(home)s</div></div></div></div>
<script>const WORK = %(work_js)r, HOME = %(home_js)r;
function pick(l, t) { document.getElementById('lbl').innerText = l; document.getElementById('cur').innerText = t;
  document.getElementById('panel').style.display = 'none'; }</script></body></html>"""


class _Engine:
    brand = "JioMart"
    def __init__(self): self.logs = []; self.run_context = {"account": 1}; self.state = {}
    def log(self, m, level="INFO"): self.logs.append(m)


@unittest.skipIf(os.environ.get("SKIP_BROWSER_TESTS"), "browser tests disabled")
class JioMartAddressPanelTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from selenium import webdriver
        o = webdriver.ChromeOptions(); o.add_argument("--headless=new"); o.add_argument("--window-size=1400,900")
        cls.d = webdriver.Chrome(options=o)

    @classmethod
    def tearDownClass(cls):
        cls.d.quit()

    def page(self, current):
        work_mark, home_mark = ("You’re here", "256 m") if current == "Work" else ("39 km", "You’re here")
        html = PAGE % {"cur_label": current, "cur_text": WORK if current == "Work" else HOME, "work": WORK, "home": HOME,
                       "work_mark": work_mark, "home_mark": home_mark, "work_js": WORK, "home_js": HOME}
        f = Path(tempfile.mkdtemp()) / "cart.html"; f.write_text(html, encoding="utf-8")
        self.d.get(f.as_uri())

    def test_new_panel_with_chosen_address_already_current(self):
        import unified_automation as ua
        self.page("Work")
        e = _Engine()
        ua._jiomart_apply_chosen_address(self.d, e, ADDR)
        self.assertTrue(any("already delivers" in m for m in e.logs), e.logs)

    def test_new_panel_picks_the_saved_address(self):
        import unified_automation as ua
        self.page("Home")
        e = _Engine()
        ua._jiomart_apply_chosen_address(self.d, e, ADDR)
        self.assertEqual(self.d.find_element("id", "lbl").text, "Work")
        self.assertIn("AB-12C", self.d.find_element("id", "cur").text)


class JioMartAddressBeforeProductTests(unittest.TestCase):
    """28 Dec 2026 (client report, Windows): JioMart's product page judges availability for the HEADER location. The
    chosen address was applied only at the cart (after Add to Cart), so the product page was read for JioMart's default
    'MUMBAI, MAHARASHTRA, 400001' and the run stopped with "Currently unavailable ... for MUMBAI" (11:44, 11:47).
    The chosen address must be on JioMart before the product page is opened. Fake engine / driver; nothing contacted."""
    URL = "https://www.jiomart.com/product/demo-phone-p1"

    def test_chosen_address_is_applied_before_the_product_page(self):
        import threading
        from unittest import mock
        from unittest.mock import MagicMock
        import unified_automation as ua
        engine = MagicMock()
        engine.brand = "JioMart"
        engine.lock = threading.Lock()
        engine.state = {}
        engine.run_context = {"account": 1, "delivery_address": dict(ADDR)}
        engine.cancel_event = threading.Event()
        engine.raise_if_cancelled = lambda: None
        d = MagicMock()
        d.title = "Cart | JioMart"
        d.find_element.return_value.text = "cart"
        d.find_elements.return_value = []
        d.execute_script.return_value = ""
        engine.launch_browser.return_value = d
        seen = {}

        def apply(driver, eng, addr):
            seen["pages_before"] = [c.args[0] for c in d.get.call_args_list]
            seen["addr"] = addr
            raise RuntimeError("stop here (test)")
        with mock.patch.object(ua.time, "sleep"), mock.patch.object(ua, "_jiomart_install_service_watch"), \
                mock.patch.object(ua, "_jiomart_require_cart", return_value={}), \
                mock.patch.object(ua, "_jiomart_set_location"), \
                mock.patch.object(ua, "delivery_pin", return_value=ADDR["pincode"]), \
                mock.patch.object(ua, "_jiomart_apply_chosen_address", side_effect=apply):
            ua.run_generic_store_pipeline(engine, "JioMart", 1, "Demo Phone", self.URL, payment_method="cards")
        self.assertIn("pages_before", seen, "the chosen address was never applied before the run ended")
        self.assertNotIn(self.URL, seen["pages_before"])  # applied BEFORE the product page was opened
        self.assertEqual(seen["addr"]["pincode"], ADDR["pincode"])


if __name__ == "__main__":
    unittest.main()
