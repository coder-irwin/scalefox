"""17 Dec 2026 18:05 live (owner's real Reliance order, profile 6): Reliance's address-details form, as captured from
the page: Full Name (max 30), Mobile (tel, 10), Email (required, empty), House/Flat No (max 8), Building/Apartment
(max 40, prefilled 'AB-40' by the map), Street/Locality (max 40, prefilled), Landmark, Pincode (prefilled 110001),
City / State (read-only). Replica in headless Chrome; nothing is contacted."""
import os, sys, tempfile, unittest
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent)); sys.path.insert(0, str(Path(__file__).resolve().parent / "automation"))
import tests_support  # noqa: F401,E402

ADDR = {"label": "Testapuri office", "name": "Testraj Singh", "mobile": "9000000003", "pincode": "110001",
        "house": "Second Floor, AB-12C", "area": "Village Samplepur, Testapuri", "landmark": "Samplepur Market",
        "city": "Delhi", "state": "Delhi"}

FIELD = lambda i, lab, mx, val="", ro="": (f'<div><label for={i}>{lab}</label><input id={i} type={"tel" if i == "phone" else "text"} '
                                           f'maxlength={mx} value="{val}" {ro} style="width:220px;height:30px"></div>')
FORM = ("<div id=form>" + FIELD("name", "Full Name *", 30) + FIELD("phone", "Mobile Number *", 10) + FIELD("email", "Email *", 100)
        + FIELD("address", "House/Flat No *", 8) + FIELD("building_name", "Building/Apartment *", 40, "AB-40")
        + FIELD("area", "Street/Locality *", 40, "Samplepur Village, Testapuri, Patel Naga") + FIELD("landmark", "Landmark", 40)
        + FIELD("pincode", "Pincode *", 6, "110001") + FIELD("city", "City *", 100, "West Delhi", "readonly")
        + FIELD("state", "State *", 100, "Delhi", "readonly")
        + "<button style='width:160px;height:36px' onclick='save()'>Save Address</button></div>")
PAGE = """<!doctype html><meta charset=utf-8><div id=root><p>Please add delivery address</p>
<button id=add style="width:160px;height:36px" onclick="document.getElementById('root').innerHTML = FORM">Add Address</button></div>
<script>const FORM = %r;
document.addEventListener('input', e => { if (e.target.id === 'building_name' && e.target.value.includes(',')) e.target.value = e.target.value.replace(/,/g, ''); }, true);
document.addEventListener('input', e => { const i = e.target; if (i.id === 'building_name' && i.value === '' && !i.dataset.cleared) { i.dataset.cleared = 1; i.value = 'AB-40'; } }, true);
const v = id => document.getElementById(id).value;
function save() { if (!v('email')) { document.getElementById('root').insertAdjacentHTML('beforeend', '<p>Please enter email</p>'); return; }
  window.saved = {name: v('name'), phone: v('phone'), email: v('email'), house: v('address'), building: v('building_name'), area: v('area'), landmark: v('landmark')};
  const s = window.saved;
  document.getElementById('root').innerHTML = '<div class=addr><div><span>Delivering to</span> <b>' + s.name + '</b> home <a>Change</a></div><p>'
    + [s.house, s.building, s.area, s.landmark, 'West Delhi', 'Delhi', '110001'].filter(Boolean).join(', ') + '</p></div><button style="width:200px;height:40px">Pay Now</button>'; }
</script>"""


class _Engine:
    brand = "Reliance Digital"
    login_email = "buyer01@example.com"
    def __init__(self): self.logs = []; self.run_context = {"account": 6}; self.state = {}
    def log(self, m, level="INFO"): self.logs.append(m)


@unittest.skipIf(os.environ.get("SKIP_BROWSER_TESTS"), "browser tests disabled")
class RelianceLiveFormTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from selenium import webdriver
        o = webdriver.ChromeOptions(); o.add_argument("--headless=new"); o.add_argument("--window-size=1400,900")
        cls.d = webdriver.Chrome(options=o)

    @classmethod
    def tearDownClass(cls):
        cls.d.quit()

    def test_house_split_by_the_8_character_limit_and_email_filled(self):
        import unified_automation as ua
        f = Path(tempfile.mkdtemp()) / "form.html"; f.write_text(PAGE % FORM, encoding="utf-8"); self.d.get(f.as_uri())
        e = _Engine(); e.run_context = {"account": 99}  # no contact email on file: the account's login email is used
        ua._reliance_add_address(self.d, e, ADDR)
        s = self.d.execute_script("return window.saved")
        self.assertEqual(s["house"], "AB-12C")
        self.assertEqual(s["building"], "Second Floor")  # the live form drops commas as they are typed
        self.assertEqual(s["email"], "buyer01@example.com")
        self.assertEqual(s["phone"], "9000000003")
        self.assertEqual(s["name"], "Testraj Singh")
        self.assertEqual(s["area"], "Village Samplepur, Testapuri")
        self.assertTrue(any("added the chosen address" in m for m in e.logs), e.logs)


class ContactEmailTests(unittest.TestCase):
    def test_profile_contact_email_from_the_data_file(self):
        import json, tempfile, unified_automation as ua
        from unittest import mock
        d = Path(tempfile.mkdtemp())
        (d / "contact_emails.json").write_text(json.dumps({"Reliance Digital": {"6": "x@rediffmail.com"}}))
        e = _Engine(); e.run_context = {"account": 6}
        with mock.patch.dict(os.environ, {"SALEFOX_CONTACT_EMAILS": str(d / "contact_emails.json")}):
            self.assertEqual(ua._profile_contact_email(e), "x@rediffmail.com")
            e.run_context = {"account": 5}
            self.assertEqual(ua._profile_contact_email(e), "")


if __name__ == "__main__":
    unittest.main()
