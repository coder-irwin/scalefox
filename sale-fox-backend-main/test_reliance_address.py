"""Reliance delivery-location step (16 Dec 2026, modelled on the live header dialog of profile 6, by eye): header
'110002 - West Delhi' + pencil -> 'Choose your delivery location' -> saved address radio cards or 'Enter Pincode' + Apply.
Replica page in headless Chrome; nothing is contacted."""
import os, sys, tempfile, unittest
from pathlib import Path
from unittest import mock
sys.path.insert(0, str(Path(__file__).resolve().parent)); sys.path.insert(0, str(Path(__file__).resolve().parent / "automation"))
import tests_support  # noqa: F401,E402

ADDR = {"label": "Testapuri office", "name": "Sample Testname", "mobile": "9000000001", "pincode": "110001",
        "house": "AB-12C Second floor", "area": "Samplepur Village, Testapuri", "landmark": "", "city": "New Delhi", "state": "DELHI"}

PAGE = """<html><body><header><div class="left"><div class="icon"><svg width=16 height=16></svg></div><span id=pin>110002 - West Delhi</span>
<svg id=pencil width=14 height=14 onclick="document.getElementById('dlg').style.display='block'"></svg></div></header>
<div id=dlg style="display:none"><h3>Choose your delivery location</h3><div>Saved address</div>
 %(cards)s
 <div>or</div><label>Enter Pincode</label><input id="input-pincode" value="110002">
 <div id=apply onclick="document.getElementById('pin').innerText=document.getElementById('input-pincode').value+' - West Delhi';document.getElementById('dlg').style.display='none'">Apply</div>
</div></body></html>"""
CARD = ("<label><input type=radio name=saved value=1 onclick=\"document.getElementById('pin').innerText='110001 - West Delhi';"
        "document.getElementById('dlg').style.display='none'\"> Sample Testname home<br>AB-12C Second floor, Samplepur Village, "
        "Testapuri, West Delhi, Delhi, 110001<br>Mobile: 9000000001</label>")


class _Engine:
    brand = "Reliance Digital"
    def __init__(self): self.logs = []; self.run_context = {"account": 6}; self.state = {}
    def log(self, m, level="INFO"): self.logs.append(m)


@unittest.skipIf(os.environ.get("SKIP_BROWSER_TESTS"), "browser tests disabled")
class RelianceAddressTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from selenium import webdriver
        o = webdriver.ChromeOptions(); o.add_argument("--headless=new"); cls.d = webdriver.Chrome(options=o)

    @classmethod
    def tearDownClass(cls):
        cls.d.quit()

    def _open(self, cards):
        f = Path(tempfile.mkdtemp()) / "rd.html"; f.write_text(PAGE % {"cards": cards}, encoding="utf-8"); self.d.get(f.as_uri())

    def test_saved_address_is_picked(self):
        import unified_automation as ua
        self._open(CARD); eng = _Engine()
        with mock.patch.object(ua, "_evidence_shot", lambda *a, **k: None), mock.patch.object(ua.time, "sleep"):
            ua._reliance_apply_chosen_address(self.d, eng, ADDR)
        self.assertIn("110001", self.d.execute_script("return document.getElementById('pin').innerText"))
        self.assertTrue(any("chose the saved address" in m for m in eng.logs))

    def test_pin_is_applied_when_no_saved_address_matches(self):
        import unified_automation as ua
        self._open(""); eng = _Engine()
        with mock.patch.object(ua, "_evidence_shot", lambda *a, **k: None), mock.patch.object(ua.time, "sleep"):
            ua._reliance_apply_chosen_address(self.d, eng, ADDR)
        self.assertIn("110001", self.d.execute_script("return document.getElementById('pin').innerText"))
        self.assertTrue(any("set the delivery PIN 110001" in m for m in eng.logs))

    def test_already_on_the_pin_does_nothing(self):
        import unified_automation as ua
        self._open(""); self.d.execute_script("document.getElementById('pin').innerText='110001 - West Delhi'")
        eng = _Engine()
        with mock.patch.object(ua.time, "sleep"):
            ua._reliance_apply_chosen_address(self.d, eng, ADDR)
        self.assertTrue(any("already delivers" in m for m in eng.logs))


if __name__ == "__main__":
    unittest.main()
