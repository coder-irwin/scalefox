"""Bug #76 (17 Dec 2026, by eye 08:40): Croma's product page moved the delivery PIN into a dialog opened from the
delivery card. Replicas of both shapes; headless Chrome; nothing is contacted."""
import os, sys, tempfile, unittest
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent)); sys.path.insert(0, str(Path(__file__).resolve().parent / "automation"))
import tests_support  # noqa: F401,E402

DIALOG_PAGE = """<meta charset=utf-8><body>
<div class="pdp-delivery-card"><div class="pdp-delivery-card-title">Delivery options for <button class="pdp-delivery-card-pin">110001</button></div>
<div id="msg">Not Available for your pincode</div></div>
<div class="mobile-pincode-prompt-wrap" id="dlg" style="display:none"><input id="pin" value="110001"><button id="apply-pincode-btn">Apply</button></div>
<script>
document.querySelector('.pdp-delivery-card-pin').onclick = () => { document.getElementById('dlg').style.display = 'block'; };
document.getElementById('apply-pincode-btn').onclick = () => { const v = document.getElementById('pin').value;
  if (/^\\d{6}$/.test(v)) { document.querySelector('.pdp-delivery-card-pin').textContent = v;
    document.getElementById('msg').textContent = v === '201301' ? 'Standard Delivery by Tomorrow' : 'Not Available for your pincode'; }
  document.getElementById('dlg').style.display = 'none'; };
</script>"""
BOX_PAGE = """<meta charset=utf-8><body>
<div class="pdp-delivery-card"><div class="pdp-delivery-card-title">Delivery options for <span id="shown">110001</span></div></div>
<input placeholder="Enter Pincode" id="pin"><button id="apply-pincode-btn">Apply</button>
<script>document.getElementById('apply-pincode-btn').onclick = () => { document.getElementById('shown').textContent = document.getElementById('pin').value; };</script>"""


class Eng:
    def __init__(self): self.logs = []
    def log(self, m, level="INFO"): self.logs.append((level, m))


@unittest.skipIf(os.environ.get("SKIP_BROWSER_TESTS"), "browser tests disabled")
class CromaPin(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from selenium import webdriver
        o = webdriver.ChromeOptions(); o.add_argument("--headless=new"); cls.d = webdriver.Chrome(options=o)

    @classmethod
    def tearDownClass(cls):
        cls.d.quit()

    def _open(self, html):
        f = Path(tempfile.mkdtemp()) / "p.html"; f.write_text(html, encoding="utf-8"); self.d.get(f.as_uri())

    def test_dialog_shape_sets_the_pin_and_reads_the_card(self):
        import unified_automation as ua
        self._open(DIALOG_PAGE); e = Eng()
        self.assertTrue(ua._croma_set_pin(self.d, e, "201301"))
        self.assertEqual(self.d.find_element("css selector", ".pdp-delivery-card-pin").text, "201301")
        self.assertIn("Standard Delivery", e.logs[-1][1]); self.assertEqual(e.logs[-1][0], "SUCCESS")

    def test_old_box_shape_still_works(self):
        import unified_automation as ua
        self._open(BOX_PAGE); e = Eng()
        self.assertTrue(ua._croma_set_pin(self.d, e, "201309"))
        self.assertEqual(self.d.find_element("id", "shown").text, "201309")

    def test_already_set_is_not_retyped(self):
        import unified_automation as ua
        self._open(DIALOG_PAGE); e = Eng()
        self.assertTrue(ua._croma_set_pin(self.d, e, "110001"))
        self.assertIn("already shows", e.logs[-1][1])

    def test_no_control_is_a_warning_not_a_claim(self):
        import unified_automation as ua
        self._open("<meta charset=utf-8><body><h1>Product</h1>"); e = Eng()
        self.assertFalse(ua._croma_set_pin(self.d, e, "201301"))
        self.assertEqual(e.logs[-1][0], "WARNING")


if __name__ == "__main__":
    unittest.main()
