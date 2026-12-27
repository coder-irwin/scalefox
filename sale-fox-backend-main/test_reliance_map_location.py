"""17 Dec 2026 17:50 live (owner's real Reliance order, profile 5): Reliance's add-address opens a 'Delivery Location'
map panel first ('Search for area, landmark' -> suggestion -> 'Your Location' -> 'Confirm Location'), then the details
form. Replica in headless Chrome; nothing is contacted."""
import os, sys, tempfile, unittest
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent)); sys.path.insert(0, str(Path(__file__).resolve().parent / "automation"))
import tests_support  # noqa: F401,E402

ADDR = {"label": "Testapuri office", "name": "Testraj Singh", "mobile": "9000000003", "pincode": "110001",
        "house": "Second Floor, AB-12C", "area": "Village Samplepur, Testapuri", "landmark": "Samplepur Market",
        "city": "Delhi", "state": "Delhi"}

PAGE = """<meta charset=utf-8><div id=panel><h3>Delivery Location</h3>
<input placeholder="Search for area, landmark" oninput="sug(this.value)"><ul id=s></ul>
<p>Your Location</p><p id=loc>1A/10, Pocket-A, Sample Colony, Tilak Nagar, Delhi, 110002, India</p>
<button id=c onclick="window.confirmed = document.getElementById('loc').innerText; document.getElementById('panel').style.display='none'; document.getElementById('form').style.display='block'">Confirm Location</button></div>
<div id=form style="display:none"><input name=pincode placeholder="Pincode"><input name=name placeholder="Full Name">
<input name=mobile placeholder="Mobile Number"><input name=house placeholder="House No., Building Name"><button>Save Address</button></div>
<script>function sug(v){ const u = document.getElementById('s'); u.innerHTML = '';
  if (/samplepur|testapuri|110001/i.test(v)) { const li = document.createElement('li');
    li.innerText = 'Samplepur Village, Testapuri, New Delhi, Delhi 110001';
    li.onclick = () => { document.getElementById('loc').innerText = li.innerText; u.innerHTML = ''; }; u.appendChild(li); } }</script>"""


class _Engine:
    brand = "Reliance Digital"
    def __init__(self): self.logs = []; self.run_context = {"account": 5}; self.state = {}
    def log(self, m, level="INFO"): self.logs.append(m)


@unittest.skipIf(os.environ.get("SKIP_BROWSER_TESTS"), "browser tests disabled")
class RelianceMapLocationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from selenium import webdriver
        o = webdriver.ChromeOptions(); o.add_argument("--headless=new"); o.add_argument("--window-size=1400,900")
        cls.d = webdriver.Chrome(options=o)

    @classmethod
    def tearDownClass(cls):
        cls.d.quit()

    def test_map_search_pick_and_confirm_then_details_form(self):
        import unified_automation as ua
        f = Path(tempfile.mkdtemp()) / "rd.html"; f.write_text(PAGE, encoding="utf-8"); self.d.get(f.as_uri())
        e = _Engine()
        ua._reliance_map_location(self.d, e, ADDR)
        self.assertIn("110001", self.d.execute_script("return window.confirmed || ''"))
        self.assertTrue(self.d.find_element("name", "pincode").is_displayed())
        self.assertTrue(any("Confirm Location" in m for m in e.logs), e.logs)

    def test_no_map_panel_does_nothing(self):
        import unified_automation as ua
        f = Path(tempfile.mkdtemp()) / "rd2.html"; f.write_text("<meta charset=utf-8><input name=pincode>", encoding="utf-8"); self.d.get(f.as_uri())
        ua._reliance_map_location(self.d, _Engine(), ADDR)  # returns without error

    def test_place_not_found_stops_honestly(self):
        import unified_automation as ua
        f = Path(tempfile.mkdtemp()) / "rd3.html"
        f.write_text(PAGE.replace("samplepur|testapuri|110001", "zzzz"), encoding="utf-8"); self.d.get(f.as_uri())
        with self.assertRaises(RuntimeError) as ctx:
            ua._reliance_map_location(self.d, _Engine(), ADDR)
        self.assertIn("Nothing was ordered", str(ctx.exception))
        self.assertIsNone(self.d.execute_script("return window.confirmed || null"))


if __name__ == "__main__":
    unittest.main()
