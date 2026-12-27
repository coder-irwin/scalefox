"""Reliance order review / delivery address (17 Dec 2026 14:05, profile 5, by eye: recon_shots/reliance_140542 and
reliance_140544). The run stopped with 'no saved delivery address' while order review was still a loading spinner; once
loaded it showed the account's own address ('Delivering to Testraj samplewal ... 110002'), Pay Now, and a toast 'No
address available for pincode 110001. Please add a new address.' because the header location had stayed 110001: the
location step had typed into the product page's own 'Delivery Related' box. Replica pages in headless Chrome; nothing is
contacted. Pages are written inside this project (logs/), never /tmp."""
import os, shutil, sys, tempfile, time, unittest
from pathlib import Path
from unittest import mock
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE)); sys.path.insert(0, str(HERE / "automation"))
import tests_support  # noqa: F401,E402

_real_sleep = time.sleep
FAST = lambda s: _real_sleep(min(s, 0.1))  # noqa: E731

ADDRESS = ('<div class=addr><div><span>Delivering to</span> <b>Testraj samplewal</b> <i>other</i> <a>Change</a></div>'
           '<p>Ab-123/456 Gali No. 8, First Wali Gali, Sample Garden, West Delhi, Delhi, 110002</p><p>Mobile: 9000000007</p></div>'
           '<div>My Bag (1 Item)</div><button style="width:200px;height:40px">Pay Now</button>')
TOAST_CLOSE = ('<div id=toast style="width:420px;height:50px"><span class=x style="display:inline-block;width:20px;height:20px"'
               ' onclick="document.getElementById(\'toast\').remove()">×</span>'
               '<span>No address available for pincode 110001. Please add a new address.</span></div>')
TOAST_STUCK = ('<div id=toast style="width:420px;height:50px"><span>No address available for pincode 110001. '
               'Please add a new address.</span></div>')
NO_ADDRESS = ('<p>Please add delivery address</p><button id=add style="width:160px;height:36px" onclick="openForm()">Add Address</button>'
              '<button style="width:200px;height:40px" disabled>Pay Now</button>')
FORM = """<form id=f onsubmit="return false">
 <label for=n>Full Name</label><input id=n name=fullName style="width:200px;height:30px">
 <label>Mobile Number <input name=mobile type=tel style="width:200px;height:30px"></label>
 <input name=pincode placeholder="Pincode" maxlength=6 style="width:200px;height:30px" oninput="if(this.value.length===6&&!document.querySelector('[name=city]').value)document.querySelector('[name=city]').value='West Delhi'">
 <input name=house placeholder="House No., Building Name" style="width:200px;height:30px">
 <input name=area placeholder="Road name, Area, Colony" style="width:200px;height:30px">
 <input name=landmark placeholder="Landmark (optional)" style="width:200px;height:30px">
 <input name=city placeholder="City" style="width:200px;height:30px">
 <select name=state style="width:200px;height:30px"><option value="">State</option><option value=MH>Maharashtra</option><option value=DL>Delhi</option></select>
 <p>Address type</p><label><input type=radio name=t value=home> Home</label><label><input type=radio name=t value=work> Work</label>
 <button type=button style="width:160px;height:36px" onclick="save()">Save Address</button></form>"""

PAGE = """<!doctype html><meta charset=utf-8><body><header>Reliance digital</header>
<div id=root><div class=loader style="width:60px;height:60px">o</div></div>
<script>
window.name = String((+window.name || 0) + 1);
const MODE = '%(mode)s';
function v(n) { return document.querySelector('[name=' + n + ']').value; }
function openForm() { document.getElementById('root').innerHTML = %(form)s; }
function save() {
  if (!/^\\d{10}$/.test(v('mobile'))) { document.getElementById('root').insertAdjacentHTML('beforeend', '<p>Please enter a valid mobile number</p>'); return; }
  window.saved = {name: v('fullName'), mobile: v('mobile'), pincode: v('pincode'), house: v('house'), area: v('area'),
                  landmark: v('landmark'), city: v('city'), state: document.querySelector('[name=state]').selectedOptions[0].text,
                  type: (document.querySelector('[name=t]:checked') || {}).value || ''};
  const s = window.saved;
  document.getElementById('root').innerHTML = '<div class=addr><div><span>Delivering to</span> <b>' + s.name + '</b> home <a>Change</a></div><p>'
    + [s.house, s.area, s.landmark, s.city, s.state, s.pincode].filter(Boolean).join(', ') + '</p><p>Mobile: ' + s.mobile + '</p></div>'
    + '<button style="width:200px;height:40px">Pay Now</button>';
}
function render() {
  const r = document.getElementById('root');
  if (MODE === 'forever') return;
  if (MODE === 'address') r.innerHTML = %(address)s + %(toast)s;
  if (MODE === 'none' || MODE === 'add') r.innerHTML = %(none)s;
}
setTimeout(render, 600);
</script>"""

CHOSEN = {"label": "Testapuri office", "name": "Sample Testname", "mobile": "+91 90000 00001", "pincode": "110001",
          "house": "AB-12C Second floor", "area": "Samplepur Village, Testapuri", "landmark": "Near Metro", "city": "New Delhi",
          "state": "DELHI"}


class _Engine:
    brand = "Reliance Digital"

    def __init__(self, chosen=None):
        self.logs = []
        self.run_context = {"account": 5}
        if chosen:
            self.run_context["delivery_address"] = chosen
        self.state = {}

    def log(self, m, level="INFO"):
        self.logs.append((level, m))


def _js(s):
    import json
    return json.dumps(s)


@unittest.skipIf(os.environ.get("SKIP_BROWSER_TESTS"), "browser tests disabled")
class RelianceReviewTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from selenium import webdriver
        o = webdriver.ChromeOptions(); o.add_argument("--headless=new"); o.add_argument("--window-size=1400,1000")
        cls.d = webdriver.Chrome(options=o)
        (HERE / "logs").mkdir(exist_ok=True)
        cls.dir = Path(tempfile.mkdtemp(prefix="reliance_review_", dir=HERE / "logs"))

    @classmethod
    def tearDownClass(cls):
        cls.d.quit()
        shutil.rmtree(cls.dir, ignore_errors=True)

    def _open(self, mode, toast=TOAST_CLOSE):
        f = self.dir / f"order-review-{mode}.html"
        f.write_text(PAGE % {"mode": mode, "form": _js(FORM), "address": _js(ADDRESS), "toast": _js(toast), "none": _js(NO_ADDRESS)},
                     encoding="utf-8")
        self.d.get("about:blank")
        self.d.execute_script("window.name = ''")
        self.d.get(f.as_uri())

    def _run(self, engine, pin="110002"):
        import unified_automation as ua
        with mock.patch.object(ua.time, "sleep", FAST), mock.patch.object(ua, "delivery_pin", return_value=pin), \
                mock.patch.object(ua, "_evidence_shot", lambda *a, **k: None):
            ua._reliance_use_delivery_pincode(self.d, engine)

    @staticmethod
    def _shared_check(text):
        """The pipeline's own wording check that follows (unified_automation: 'has no saved delivery address')."""
        return any(k in text.lower() for k in ("please add delivery address", "no address available", "add a new address to continue"))

    def test_loading_page_with_header_pin_toast_is_not_no_address(self):
        self._open("address")
        self.assertIn("loader", self.d.page_source)  # the 14:05:42 state: spinner only
        eng = _Engine()
        self._run(eng)
        body = self.d.execute_script("return document.body.innerText")
        self.assertIn("110002", body)
        self.assertFalse(self._shared_check(body), body)
        self.assertTrue(any("Reliance delivers to the 110002 address" in m for _, m in eng.logs), eng.logs)
        self.assertTrue(any("header location" in m for _, m in eng.logs), eng.logs)
        self.assertEqual(self.d.execute_script("return window.name"), "1")  # no reload was needed

    def test_toast_without_close_control_is_hidden_beside_a_real_address(self):
        self._open("address", toast=TOAST_STUCK)
        eng = _Engine()
        self._run(eng)
        self.assertFalse(self._shared_check(self.d.execute_script("return document.body.innerText")))
        self.assertTrue(any("hid it" in m for _, m in eng.logs), eng.logs)

    def test_no_address_and_nothing_chosen_stops_after_one_reload(self):
        self._open("none")
        eng = _Engine()
        with self.assertRaises(RuntimeError) as ctx:
            self._run(eng)
        self.assertIn("no saved delivery address", str(ctx.exception))
        self.assertIn("after a reload", str(ctx.exception))
        self.assertEqual(self.d.execute_script("return window.name"), "2")  # loaded, then reloaded once

    def test_page_that_never_loads_is_said_so_not_no_address(self):
        self._open("forever")
        with self.assertRaises(RuntimeError) as ctx:
            self._run(_Engine())
        self.assertIn("did not finish loading", str(ctx.exception))
        self.assertNotIn("no saved delivery address", str(ctx.exception))
        self.assertEqual(self.d.execute_script("return window.name"), "2")

    def test_chosen_address_is_added_on_reliance_form(self):
        self._open("add")
        eng = _Engine(CHOSEN)
        self._run(eng, pin="110001")
        saved = self.d.execute_script("return window.saved")
        self.assertEqual(saved["name"], "Sample Testname")
        self.assertEqual(saved["mobile"], "9000000001")
        self.assertEqual(saved["pincode"], "110001")
        self.assertEqual(saved["house"], "AB-12C Second floor")
        self.assertEqual(saved["area"], "Samplepur Village, Testapuri")
        self.assertEqual(saved["landmark"], "Near Metro")
        self.assertEqual(saved["city"], "West Delhi")  # filled by the store from the pincode: kept
        self.assertEqual(saved["state"], "Delhi")
        self.assertEqual(saved["type"], "home")
        self.assertTrue(any("added the chosen address" in m for _, m in eng.logs), eng.logs)
        self.assertTrue(any("Reliance delivers to the 110001 address" in m for _, m in eng.logs), eng.logs)

    def test_add_form_refusal_is_reported_with_the_store_words(self):
        self._open("add")
        bad = dict(CHOSEN, mobile="12345")
        with self.assertRaises(RuntimeError) as ctx:
            self._run(_Engine(bad), pin="110001")
        self.assertIn("valid mobile", str(ctx.exception))
        self.assertIn("Nothing was ordered", str(ctx.exception))


PRODUCT = """<!doctype html><meta charset=utf-8><body>
<header><div class=loc><svg width=16 height=16></svg><span id=pin>110001 - West Delhi</span>
<svg id=pencil width=14 height=14 onclick="document.getElementById('dlg').style.display='block'"></svg></div></header>
<section><h3>Delivery Related</h3><input id=prodpin value="110001" style="width:200px;height:30px"> <a>Change</a></section>
<div id=dlg style="display:none"><h3>Choose your delivery location</h3>%(cards)s
 <label>Enter Pincode</label><input id="input-pincode" placeholder="Enter Pincode" value="110001" style="width:200px;height:30px">
 <div id=apply style="width:80px;height:30px" onclick="document.getElementById('pin').innerText=document.getElementById('input-pincode').value+' - West Delhi';document.getElementById('dlg').style.display='none'">Apply</div>
</div></body>"""
OWN_CARD = ("<label><input type=radio name=saved onclick=\"document.getElementById('pin').innerText='110002 - West Delhi';"
            "document.getElementById('dlg').style.display='none'\"> Testraj samplewal other<br>Ab-123/456 Gali No. 8, Vishnu "
            "Garden, West Delhi, Delhi, 110002<br>Mobile: 9000000007</label>")


@unittest.skipIf(os.environ.get("SKIP_BROWSER_TESTS"), "browser tests disabled")
class RelianceHeaderLocationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from selenium import webdriver
        o = webdriver.ChromeOptions(); o.add_argument("--headless=new"); o.add_argument("--window-size=1400,1000")
        cls.d = webdriver.Chrome(options=o)
        (HERE / "logs").mkdir(exist_ok=True)
        cls.dir = Path(tempfile.mkdtemp(prefix="reliance_location_", dir=HERE / "logs"))

    @classmethod
    def tearDownClass(cls):
        cls.d.quit()
        shutil.rmtree(cls.dir, ignore_errors=True)

    def _set(self, cards):
        import unified_automation as ua
        f = self.dir / "product.html"
        f.write_text(PRODUCT % {"cards": cards}, encoding="utf-8")
        self.d.get(f.as_uri())
        eng = _Engine()
        with mock.patch.object(ua.time, "sleep", FAST), mock.patch.object(ua, "_evidence_shot", lambda *a, **k: None):
            ua._reliance_set_location(self.d, eng, "110002")
        return eng

    def test_saved_card_with_the_pin_is_chosen(self):
        eng = self._set(OWN_CARD)
        self.assertEqual(self.d.execute_script("return document.getElementById('pin').innerText"), "110002 - West Delhi")
        self.assertTrue(any("-> '110002 - West Delhi'" in m and lvl == "SUCCESS" for lvl, m in eng.logs), eng.logs)

    def test_dialog_box_is_typed_not_the_product_pages_box(self):
        eng = self._set("")
        self.assertEqual(self.d.execute_script("return document.getElementById('pin').innerText"), "110002 - West Delhi")
        self.assertEqual(self.d.execute_script("return document.getElementById('prodpin').value"), "110001")
        self.assertTrue(any("set the delivery PIN 110002" in m for _, m in eng.logs), eng.logs)


if __name__ == "__main__":
    unittest.main()
