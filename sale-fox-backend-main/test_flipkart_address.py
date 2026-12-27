"""Flipkart: deliver to the address chosen in the order window (16 Dec 2026). A local copy of Flipkart's screens as seen
live on 16 Dec (Change -> 'Select delivery address' -> '+ Add New' -> 'Away from my location' -> search -> suggestion ->
'Add address Details' -> Flat/House, full name, mobile, Home/Work -> 'Save address'). Nothing is contacted."""
import os, sys, unittest
from pathlib import Path
from unittest import mock
sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent / "automation"))
import tests_support  # noqa: F401,E402

PAGE = r"""<html><body>
<div id=summary><div><span>Deliver to:</span><b id=cur>Example Tradenet, Sample Garden, New Delhi, 110002</b>
 <button id=chg onclick="document.getElementById('panel').style.display='block'">Change</button></div><div>Place order</div></div>
<div id=panel style="display:none"><div>Select delivery address</div><div>Saved addresses <span id=addnew onclick="addNew()">+ Add New</span></div>
 <div id=list>%s</div></div>
<div id=step1 style="display:none"><button onclick="away()">Away from my location</button><button>Use current location</button></div>
<div id=step2 style="display:none"><input placeholder="Search by area, name, street." oninput="sugg(this.value)"><div id=sug></div>
 <div id=dt></div></div>
<div id=form style="display:none">
 <div><div><fieldset style="position:relative"><legend><span>Flat/House/building name *</span></legend></fieldset></div>
   <div><div><div><div><div><div><input id=f_house style="margin-top:-30px"></div></div></div></div></div></div></div>
 <div><label>Enter your full name *</label><input id=f_name value="Account Name"></div>
 <div><label>10-digit mobile number *</label><input id=f_mob value="9000000031"></div>
 <button id=home>Home</button><button id=work>Work</button><button onclick="save()">Save address</button></div>
<script>
function pick(t){ document.getElementById('cur').innerText = t; document.getElementById('panel').style.display='none'; }
function addNew(){ document.getElementById('panel').style.display='none'; document.getElementById('step1').style.display='block'; }
function away(){ document.getElementById('step1').style.display='none'; document.getElementById('step2').style.display='block'; }
function sugg(v){ const s=document.getElementById('sug'); s.innerHTML='';
  if (/samplepur/i.test(v)) s.innerHTML = '<li onclick="choose(this)">Samplepur Road\nBlock A3, Testapuri, Delhi, India</li>'.replace('\n','<br>'); }
function choose(e){ document.getElementById('dt').innerHTML = 'Deliver To<br>Samplepur Road, Samplepur Village, Testapuri, New Delhi, Delhi, 110001<br><button onclick="details()">Add address Details</button>'; }
function details(){ document.getElementById('step2').style.display='none'; document.getElementById('form').style.display='block'; }
function save(){ window.saved = {house: f_house.value, name: f_name.value, mob: f_mob.value};
  document.getElementById('form').style.display='none';
  pick(f_name.value + ', ' + f_house.value + ', Samplepur Road, Testapuri, New Delhi, Delhi, 110001'); }
</script></body></html>"""

ADDR = {"label": "Testraj - Testapuri 110001", "name": "Testraj Singh", "mobile": "9000000001",
        "house": "Second Floor, AB-12C", "area": "Samplepur Road, Testapuri", "landmark": "", "city": "New Delhi",
        "state": "Delhi", "pincode": "110001", "type": "Work"}


@unittest.skipIf(os.environ.get("SKIP_BROWSER_TESTS"), "browser tests disabled")
class FlipkartChosenAddressTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from selenium import webdriver
        o = webdriver.ChromeOptions(); o.add_argument("--headless=new"); o.add_argument("--window-size=1300,900")
        cls.d = webdriver.Chrome(options=o)

    @classmethod
    def tearDownClass(cls):
        cls.d.quit()

    def run_page(self, saved_list_html):
        import unified_automation as ua
        logs = []
        engine = mock.MagicMock()
        engine.log.side_effect = lambda m, lvl="INFO": logs.append(m)
        self.d.get("data:text/html;charset=utf-8," + (PAGE % saved_list_html).replace("#", "%23"))
        with mock.patch.object(ua.time, "sleep"):
            ua._flipkart_apply_chosen_address(self.d, engine, ADDR)
        return logs, self.d.execute_script("return document.getElementById('cur').innerText")

    def test_selects_saved_address(self):
        logs, cur = self.run_page(
            '<div onclick="pick(this.innerText)">Example Tradenet <span>Selected</span><br>Sample Garden, New Delhi, 110002</div>'
            '<div onclick="pick(this.innerText)">Testraj Singh<br>SECOND FLOOR, AB-12C, VILLAGE SAMPLEPUR, Testapuri, New Delhi, 110001</div>')
        self.assertIn("AB-12C", cur)
        self.assertTrue(any("chose the saved address" in m for m in logs), logs)
        self.assertIsNone(self.d.execute_script("return window.saved || null"))  # nothing added

    def test_adds_missing_address_with_flipkart_form(self):
        logs, cur = self.run_page(
            '<div onclick="pick(this.innerText)">Example Tradenet <span>Selected</span><br>Sample Garden, New Delhi, 110002</div>')
        saved = self.d.execute_script("return window.saved")
        self.assertEqual(saved, {"house": "Second Floor, AB-12C", "name": "Testraj Singh", "mob": "9000000001"})
        self.assertIn("110001", cur)
        self.assertTrue(any("saved the new address" in m for m in logs), logs)

    def test_stops_when_search_has_no_matching_pin(self):
        import unified_automation as ua
        engine = mock.MagicMock()
        self.d.get("data:text/html;charset=utf-8," + (PAGE % "").replace("#", "%23"))
        with mock.patch.object(ua.time, "sleep"), self.assertRaises(RuntimeError) as ctx:
            ua._flipkart_apply_chosen_address(self.d, engine, {**ADDR, "area": "Nowhere Lane", "pincode": "560001"})
        self.assertIn("Nothing was ordered", str(ctx.exception))


    def test_other_form_wordings_still_filled(self):
        # 18 Dec 2026 (permanent fix): profile 13's form had another wording; labels / placeholders now vary
        import unified_automation as ua
        page = (PAGE % '<div onclick="pick(this.innerText)">Example Tradenet <span>Selected</span><br>Sample Garden, New Delhi, 110002</div>')
        page = page.replace("Flat/House/building name *", "House No., Building Name *").replace("Enter your full name *", "Name *")
        page = page.replace("<label>10-digit mobile number *</label><input id=f_mob", "<label></label><input id=f_mob placeholder='Mobile number'")
        engine = mock.MagicMock()
        self.d.get("data:text/html;charset=utf-8," + page.replace("#", "%23"))
        with mock.patch.object(ua.time, "sleep"):
            ua._flipkart_apply_chosen_address(self.d, engine, ADDR)
        self.assertEqual(self.d.execute_script("return window.saved"),
                         {"house": "Second Floor, AB-12C", "name": "Testraj Singh", "mob": "9000000001"})

    def test_missing_field_names_what_the_form_shows(self):
        import unified_automation as ua
        page = (PAGE % '<div onclick="pick(this.innerText)">Example Tradenet <span>Selected</span><br>Sample Garden, New Delhi, 110002</div>')
        page = page.replace("Flat/House/building name *", "Landmark (optional)").replace('<input id=f_house style="margin-top:-30px">', "")
        self.d.get("data:text/html;charset=utf-8," + page.replace("#", "%23"))
        with mock.patch.object(ua.time, "sleep"), self.assertRaises(RuntimeError) as ctx:
            ua._flipkart_apply_chosen_address(self.d, mock.MagicMock(), ADDR)
        self.assertIn("the form shows:", str(ctx.exception))


if __name__ == "__main__":
    unittest.main()
