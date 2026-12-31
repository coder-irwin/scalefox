"""31 Dec 2026 (owner; walked by hand on a JioMart test profile, then a live Test-only run reached 'Generate QR code'):
after 'Add new address' -> 'No, at some other location' JioMart opens 'Add address details' (city picker, area picker,
house / street / landmark, Myself or Someone else, Home/Work/Other or 'Save as address', then a map review with its
own 'Save address'). The app used to wait for the old map search and stop ("address search box did not open"). The
real form code runs here in headless Chrome against a replica of the live markup
(tests_data/checkout_states/jm_add_address_details_live.html; made-up names and numbers). No store is contacted."""
import http.server, json, os, sys, tempfile, threading, time, unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path[:0] = [str(ROOT), str(ROOT / "automation")]
import tests_support  # noqa: F401,E402
import unified_automation as ua  # noqa: E402

PAGE = ROOT / "tests_data" / "checkout_states" / "jm_add_address_details_live.html"
ADDR = {"label": "Sample (test)", "name": "Sample Receiver", "mobile": "9000000002", "house": "House 21, Sample Block",
        "area": "Sample Garden", "landmark": "Near Sample Park", "city": "New Delhi", "state": "Delhi",
        "pincode": "110027", "type": "Home"}


class _Handler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):  # noqa: N802
        body = PAGE.read_bytes() if self.path.startswith("/cart/bag") else b"<html><body>blank</body></html>"
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *a, **k):
        pass


class Eng:
    def __init__(self):
        self.logs = []

    def log(self, m, level="INFO"):
        self.logs.append((level, m))


@unittest.skipIf(os.environ.get("SKIP_BROWSER_TESTS"), "browser tests disabled")
class JioMartAddAddressDetails(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from selenium import webdriver
        cls.srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()
        cls.base = f"http://127.0.0.1:{cls.srv.server_address[1]}"
        o = webdriver.ChromeOptions()
        o.add_argument("--headless=new"); o.add_argument("--window-size=1300,1000")
        o.add_argument(f"--user-data-dir={tempfile.mkdtemp(prefix='jm_addform_profile_')}")
        cls.d = webdriver.Chrome(options=o)

    @classmethod
    def tearDownClass(cls):
        cls.d.quit(); cls.srv.shutdown(); cls.srv.server_close()

    def open(self, query=""):
        self.d.get(self.base + "/cart/bag" + (("?" + query) if query else ""))
        self.d.execute_script("sessionStorage.clear()")
        self.d.get(self.base + "/cart/bag" + (("?" + query) if query else ""))
        time.sleep(0.2)
        self.eng = Eng()

    def form(self):
        return json.loads(self.d.execute_script("return sessionStorage.getItem('jmForm') || '{}'"))

    def saved(self):
        return self.d.execute_script("return sessionStorage.getItem('jmSaved')") == "1"

    def test_form_is_recognised_and_a_plain_page_is_not(self):
        self.open()
        self.assertTrue(ua._jiomart_new_address_form_open(self.d))
        self.d.get(self.base + "/other")
        self.assertFalse(ua._jiomart_new_address_form_open(self.d))

    def test_someone_else_fills_every_field_and_saves_through_the_map_review(self):
        self.open()
        ua._jiomart_fill_new_address_form(self.d, self.eng, dict(ADDR))
        f = self.form()
        self.assertEqual(f["city"], "Delhi")  # JioMart lists 'Delhi', not 'New Delhi'
        self.assertEqual(f["place"], "Sample Garden, Delhi, India")
        self.assertEqual(f["contact"], "someone else")
        self.assertEqual((f["towerNumber"], f["area"], f["landmark"]), (ADDR["house"], ADDR["area"], ADDR["landmark"]))
        self.assertEqual((f["receiverName"], f["phNumber"]), (ADDR["name"], ADDR["mobile"]))
        self.assertEqual(f["customAddressType"], "Home")  # saved rows are headed Home / Work / Other
        self.assertTrue(self.saved())
        self.assertFalse(ua._jiomart_new_address_form_open(self.d))

    def test_myself_is_kept_when_it_is_the_receiver(self):
        self.open("myself=1")
        ua._jiomart_fill_new_address_form(self.d, self.eng, dict(ADDR, type="Work"))
        f = self.form()
        self.assertNotEqual(f.get("contact"), "someone else")
        self.assertEqual(f["typeButton"], "Work")
        self.assertEqual(f["customAddressType"], "")
        self.assertTrue(self.saved())

    def test_city_jiomart_does_not_list_stops_in_plain_words(self):
        self.open()
        with self.assertRaises(RuntimeError) as cm:
            ua._jiomart_fill_new_address_form(self.d, self.eng, dict(ADDR, city="Sampletown", state="Nowhere"))
        self.assertIn("JioMart's city list has no 'Sampletown'", str(cm.exception))
        self.assertIn("Nothing was ordered", str(cm.exception))
        self.assertFalse(self.saved())

    def test_area_with_no_place_stops_in_plain_words(self):
        self.open()
        with self.assertRaises(RuntimeError) as cm:
            ua._jiomart_fill_new_address_form(self.d, self.eng, dict(ADDR, area="Zzqx Unknownplace"))
        self.assertIn("JioMart's area search found no place", str(cm.exception))
        self.assertFalse(self.saved())

    def test_other_cities_go_by_their_jiomart_names(self):
        self.open()
        ua._jiomart_fill_new_address_form(self.d, self.eng, dict(ADDR, city="Bangalore", state="Karnataka"))
        self.assertEqual(self.form()["city"], "Bengaluru")


if __name__ == "__main__":
    unittest.main()
