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


if __name__ == "__main__":
    unittest.main()
