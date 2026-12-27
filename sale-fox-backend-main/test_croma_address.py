"""Croma chosen-address step (16 Dec 2026, modelled on the live shipping page of profile 4, by eye): 'Shipping Address'
block -> Change -> 'Select Address' radio cards -> Confirm; or '+ Add New Address' -> location search -> suggestion ->
form -> Save Address. Replica pages in headless Chrome; nothing is contacted."""
import os, sys, tempfile, unittest
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent)); sys.path.insert(0, str(Path(__file__).resolve().parent / "automation"))
import tests_support  # noqa: F401,E402

ADDR = {"label": "Testapuri office", "name": "Sample Testname", "mobile": "9999999999", "pincode": "110001",
        "house": "AB-12C Second floor", "area": "Samplepur Village, Testapuri", "landmark": "near metro", "city": "New Delhi", "state": "DELHI"}

PAGE = """<html><body>
<div id=ship><h3>Shipping Address</h3><div id=shipText>TESTRAJ<br>AB-123/26 GALI NO 1, TESTALA, DELHI - 110002<br>Mobile: 9000000006</div>
 <a href="#" onclick="document.getElementById('modal').style.display='block';return false;">Change</a></div>
<div id=modal style="display:none"><h3>Select Address</h3>
 <div class=card><label><input type=radio name=address0 value=0> TESTRAJ HOME<br>AB-123/26 GALI NO 1, TESTALA, DELHI 110002<br>Mobile: 9000000006</label></div>
 %(extra)s
 <button onclick="var r=document.querySelector('input[name^=address]:checked'); if(r){document.getElementById('shipText').innerText=r.parentElement.innerText;} document.getElementById('modal').style.display='none';">Confirm Shipping Address</button>
 <button id=addBtn onclick="document.getElementById('form').style.display='block'">+ Add New Address</button>
 <div id=form style="display:none">
  <input name=searchAddress placeholder="Search for building name, landmark, street, area ..." oninput="document.getElementById('sug').style.display='block'">
  <ul id=sug style="display:none"><li><span onclick="document.getElementById('details').style.display='block'">Samplepur Village, Testapuri</span></li></ul>
  <div id=details style="display:none">
   <input name=addAddressFullName placeholder="Enter Full name"><input name=addAddressMobileNo placeholder="Enter your mobile number">
   <input name=addAddressNickName><input name=addAddressPinCode value="110001"><input name=addAddressLine1><input name=addAddressLine2>
   <input name=addAddressLine3 value="Samplepur Village, Testapuri"><input name=addAddressState value="DELHI"><input name=addAddressCity value="DELHI">
   <button onclick="var f=document.getElementById('details'); var card=document.createElement('div'); card.innerHTML='<label><input type=radio name=address1 value=1> '+f.querySelector('[name=addAddressFullName]').value+' HOME<br>'+f.querySelector('[name=addAddressLine1]').value+', '+f.querySelector('[name=addAddressLine3]').value+' '+f.querySelector('[name=addAddressPinCode]').value+'<br>Mobile: '+f.querySelector('[name=addAddressMobileNo]').value+'</label>'; document.getElementById('modal').insertBefore(card, document.getElementById('addBtn')); document.getElementById('form').style.display='none';">Save Address</button>
  </div></div></div></body></html>"""


class _Engine:
    brand = "Croma"
    def __init__(self): self.logs = []; self.run_context = {"account": 4}; self.state = {}
    def log(self, m, level="INFO"): self.logs.append(m)


@unittest.skipIf(os.environ.get("SKIP_BROWSER_TESTS"), "browser tests disabled")
class CromaAddressTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from selenium import webdriver
        o = webdriver.ChromeOptions(); o.add_argument("--headless=new"); cls.d = webdriver.Chrome(options=o)

    @classmethod
    def tearDownClass(cls):
        cls.d.quit()

    def _open(self, extra=""):
        f = Path(tempfile.mkdtemp()) / "croma.html"; f.write_text(PAGE % {"extra": extra}, encoding="utf-8"); self.d.get(f.as_uri())

    def test_selects_the_matching_saved_address(self):
        import unified_automation as ua
        from unittest import mock
        self._open('<div class=card><label><input type=radio name=address1 value=1> SAMPLE OFFICE<br>AB-12C Second floor, Samplepur Village, Testapuri 110001<br>Mobile: 9999999999</label></div>')
        eng = _Engine()
        with mock.patch.object(ua, "_evidence_shot", lambda *a, **k: None), mock.patch.object(ua.time, "sleep"):
            ua._croma_apply_chosen_address(self.d, eng, ADDR)
        self.assertIn("110001", self.d.execute_script("return document.getElementById('shipText').innerText"))
        self.assertTrue(any("chose the saved address" in m for m in eng.logs))

    def test_adds_the_address_when_none_matches(self):
        import unified_automation as ua
        from unittest import mock
        self._open()
        eng = _Engine()
        with mock.patch.object(ua, "_evidence_shot", lambda *a, **k: None), mock.patch.object(ua.time, "sleep"):
            ua._croma_apply_chosen_address(self.d, eng, ADDR)
        self.assertIn("AB-12C", self.d.execute_script("return document.getElementById('shipText').innerText"))
        self.assertEqual(self.d.execute_script("return document.querySelector('[name=addAddressMobileNo]').value"), "9999999999")
        self.assertTrue(any("added the address" in m for m in eng.logs))


if __name__ == "__main__":
    unittest.main()
