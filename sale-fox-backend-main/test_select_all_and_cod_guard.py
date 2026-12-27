"""27 Dec 2026 (Windows fixes before v1.0.0):
1. Select-all is Command+A on macOS and Control+A on Windows / Linux everywhere a prefilled field is cleared (address,
   GST, PIN, login boxes, card fields). Command+A was hard-coded, so on Windows the old text stayed and the new text was
   typed after it; Control+A (Flipkart _type_into, Amazon card fields) does not select on macOS.
2. JioMart and 3. Reliance Digital Cash on Delivery are fail-closed: a COD row the store greys out stops with the store's
   own words, and Place Order / CONFIRM ORDER is pressed only after a COD control is really selected (before, a click on
   the greyed row "worked" and the pre-selected UPI was submitted).
Fake elements for the key choice; SYNTHETIC replica pages (made-up amounts, local server on 127.0.0.1, headless Chrome
started by this module) for the COD steps. No store is contacted, nothing is paid."""
import os
import re
import sys
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock
from urllib.parse import parse_qs, urlparse

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE / "automation"))
import tests_support  # noqa: F401,E402

from selenium.webdriver.common.keys import Keys  # noqa: E402

import payment_systems.base_payment as bp  # noqa: E402


class FakeElement:
    def __init__(self, value=""):
        self.keys = []
        self.value = value

    def click(self):
        pass

    def send_keys(self, *keys):
        self.keys.append(keys)

    def get_attribute(self, name):
        return self.value if name == "value" else None

    def clear(self):
        pass

    def is_displayed(self):
        return True


class FakeDriver:
    def execute_script(self, *_a, **_k):
        return None


class SelectAllKeyTests(unittest.TestCase):
    PLATFORMS = (("darwin", Keys.COMMAND), ("win32", Keys.CONTROL), ("linux", Keys.CONTROL))

    def test_modifier_per_platform(self):
        for plat, key in self.PLATFORMS:
            with self.subTest(plat=plat), mock.patch.object(sys, "platform", plat):
                self.assertEqual(bp.select_all_key(), key)

    def _first_select_all(self, element):
        return next(k for k in element.keys if len(k) == 2 and k[1] == "a")

    def test_flipkart_and_reliance_address_typing(self):
        import unified_automation as ua
        for plat, key in self.PLATFORMS:
            with self.subTest(plat=plat), mock.patch.object(sys, "platform", plat):
                el = FakeElement()
                ua._flipkart_type(FakeDriver(), el, "Samplepur Road")
                self.assertEqual(self._first_select_all(el), (key, "a"))
                self.assertEqual(el.keys[-1], ("Samplepur Road",))
                el = FakeElement()
                ua._reliance_type_field(FakeDriver(), el, "input", "AB-12C")
                self.assertEqual(self._first_select_all(el), (key, "a"))

    def test_flipkart_payment_type_into_and_amazon_card_fields(self):
        from payment_systems.amazon_payment import AmazonPaymentSystem
        from payment_systems.flipkart_payment import FlipkartPaymentSystem
        for plat, key in self.PLATFORMS:
            with self.subTest(plat=plat), mock.patch.object(sys, "platform", plat), \
                    mock.patch("payment_systems.amazon_payment.time.sleep"):
                fk = FlipkartPaymentSystem()
                el = FakeElement()
                with mock.patch.object(fk, "click_element_hard", return_value=True):
                    fk._type_into(FakeDriver(), el, "4111")
                self.assertEqual(self._first_select_all(el), (key, "a"))
                el = FakeElement()
                AmazonPaymentSystem()._type_cvv(el, "123")
                self.assertEqual(self._first_select_all(el), (key, "a"))

    def test_no_hard_coded_select_all_modifier_is_left(self):
        """Every `send_keys(<modifier>, "a")` in the app goes through select_all_key()."""
        bad = []
        pat = re.compile(r"Keys\.(COMMAND|CONTROL|META)\s*,\s*[\"']a[\"']")
        for path in list((HERE / "automation").rglob("*.py")) + list((HERE / "scrapers").rglob("*.py")) + \
                list(HERE.glob("*.py")):
            if path.name.startswith("test_"):
                continue
            for n, line in enumerate(path.read_text(encoding="utf-8", errors="replace").splitlines(), 1):
                if pat.search(line):
                    bad.append(f"{path.relative_to(HERE)}:{n}: {line.strip()}")
        self.assertEqual(bad, [])


# ---------------------------------------------------------------------------------------------------------------------
# SYNTHETIC payment pages. Every press of the order button is counted (sessionStorage 'pressed', and the method that
# was checked at that moment in 'method').
ROW = "padding:8px;border:1px solid #ccc;width:520px"
BTN = "style='width:220px;height:36px'"
PAGES = {
    # JioMart greys COD out: plain text row, no radio, the store's reason under it; UPI pre-selected
    ("jiomart", "off"): f"""<h3>JioOnePay</h3><div>Amount payable ₹9,999</div>
<div style='{ROW}'><label><input type=radio name=pm value=UPI checked> <span>UPI</span></label></div>
<div style='{ROW}'><label><input type=radio name=pm value=CARD> <span>Credit / Debit Card</span></label></div>
<div style='{ROW};color:#999'><div style='width:200px;height:20px'>Cash on Delivery</div>
<div>Cash on delivery is not available for orders above ₹5,000</div></div>
<button id=go {BTN}>Place Order</button>""",
    # greyed by style only (no words, no disabled attribute): the click lands, nothing gets selected
    ("jiomart", "silent"): f"""<h3>JioOnePay</h3><div>Amount payable ₹9,999</div>
<div style='{ROW}'><label><input type=radio name=pm value=UPI checked> <span>UPI</span></label></div>
<div style='{ROW};color:#999'><div style='width:200px;height:20px'>Cash on Delivery</div></div>
<button id=go {BTN}>Place Order</button>""",
    ("jiomart", "on"): f"""<h3>JioOnePay</h3><div>Amount payable ₹9,999</div>
<div style='{ROW}'><label><input type=radio name=pm value=UPI checked> <span>UPI</span></label></div>
<div style='{ROW}'><label style='display:block'><input type=radio name=pm value=COD>
<span style='display:inline-block;width:200px;height:20px'>Cash on Delivery</span></label></div>
<button id=go {BTN}>Place Order</button>""",
    # Reliance: a DISABLED COD radio + its label and the store's reason; UPI pre-selected
    ("reliance", "off"): f"""<h3>Order Review</h3><div>Total Amount ₹9,999</div>
<div style='{ROW}'><label><input type=radio name=pm value=UPI checked> <span>UPI</span></label></div>
<div style='{ROW};color:#999'><input type=radio name=pm id=cod-option value=COD disabled>
<label for=cod-option style='display:inline-block;width:200px;height:20px'>Cash on Delivery</label>
<div>COD is not available for this pincode</div></div>
<button id=go {BTN}>CONFIRM ORDER</button>""",
    # disabled radio, no words at all: the disabled control must be skipped, nothing pressed
    ("reliance", "silent"): f"""<h3>Order Review</h3><div>Total Amount ₹9,999</div>
<div style='{ROW}'><label><input type=radio name=pm value=UPI checked> <span>UPI</span></label></div>
<div style='{ROW}'><input type=radio name=pm id=cod-option value=COD disabled>
<label for=cod-option style='display:inline-block;width:200px;height:20px'>Cash on Delivery</label></div>
<button id=go {BTN}>CONFIRM ORDER</button>""",
    ("reliance", "on"): f"""<h3>Order Review</h3><div>Total Amount ₹9,999</div>
<div style='{ROW}'><label><input type=radio name=pm value=UPI checked> <span>UPI</span></label></div>
<div style='{ROW}'><input type=radio name=pm id=cod-option value=COD>
<label for=cod-option style='display:inline-block;width:200px;height:20px'>Cash on Delivery</label></div>
<button id=go {BTN}>CONFIRM ORDER</button>""",
}
COUNTER = """<script>
document.getElementById('go').addEventListener('click', () => {
  sessionStorage.setItem('pressed', String(+(sessionStorage.getItem('pressed') || 0) + 1));
  sessionStorage.setItem('method', (document.querySelector('input[name=pm]:checked') || {}).value || '');
});
</script>"""
TYPING = "<input id=box value='AB-40 old text' style='width:300px;height:30px'>"


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_GET(self):  # noqa: N802
        u = urlparse(self.path)
        q = parse_qs(u.query)
        if u.path == "/pay":
            html = PAGES.get((q.get("store", [""])[0], q.get("cod", [""])[0]))
            if html is None:
                self.send_response(404); self.end_headers(); return
            html += COUNTER
        elif u.path == "/typing":
            html = TYPING
        else:
            self.send_response(404); self.end_headers(); return
        data = ("<!doctype html><meta charset=utf-8><body style='font-family:sans-serif'>" + html).encode("utf-8")
        self.send_response(200); self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(data))); self.end_headers(); self.wfile.write(data)


class Eng:
    def __init__(self, brand):
        self.brand = brand
        self.logs, self.finished = [], []
        self.run_context = {"account": 1, "quantity": 1, "payment_method": "cod"}
        self.state = {}
        self.lock = threading.RLock()
        self.final_approved = True

    def log(self, m, level="INFO"):
        self.logs.append((level, m))

    def raise_if_cancelled(self):
        pass

    def finish_flow(self, **kw):
        self.finished.append(kw)


@unittest.skipIf(os.environ.get("SKIP_BROWSER_TESTS"), "browser tests disabled")
class CodGuardReplica(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from selenium import webdriver
        cls.srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()
        cls.base = f"http://127.0.0.1:{cls.srv.server_address[1]}"
        o = webdriver.ChromeOptions()
        o.add_argument("--headless=new"); o.add_argument("--window-size=1300,1000")
        cls.d = webdriver.Chrome(options=o)

    @classmethod
    def tearDownClass(cls):
        cls.d.quit(); cls.srv.shutdown(); cls.srv.server_close()

    def open(self, store, cod):
        self.d.get(f"{self.base}/pay?store={store}&cod={cod}")
        self.d.execute_script("sessionStorage.clear()")

    def flag(self, name):
        return self.d.execute_script(f"return sessionStorage.getItem('{name}')")

    def run_pay(self, store, cod):
        from payment_systems.jiomart_payment import JioMartPaymentSystem
        from payment_systems.reliance_payment import ReliancePaymentSystem
        self.open(store, cod)
        eng = Eng("JioMart" if store == "jiomart" else "Reliance Digital")
        system = JioMartPaymentSystem() if store == "jiomart" else ReliancePaymentSystem()
        mod = f"payment_systems.{store}_payment"
        with mock.patch.object(type(system), "watch_order_confirmation", return_value=(False, None)), \
                mock.patch("captcha_guard.wait_for_person", lambda *a, **k: None), \
                mock.patch("order_log.note_store_address", lambda *a, **k: None), \
                mock.patch(f"{mod}.time.sleep"):
            if store == "jiomart":
                result = system._pay_cod(self.d, eng, "Galaxy Example 5G")
            else:
                result = system.process_payment(self.d, eng, "Galaxy Example 5G", payment_method="cod")
        return eng, result

    # -- 2. JioMart
    def test_jiomart_greyed_cod_stops_with_the_store_words_and_presses_nothing(self):
        with self.assertRaises(RuntimeError) as ctx:
            self.run_pay("jiomart", "off")
        msg = str(ctx.exception)
        self.assertIn("Cash on Delivery not available", msg)
        self.assertIn("JioMart says:", msg)
        self.assertIn("Cash on delivery is not available for orders above", msg)
        self.assertIn("Nothing was ordered", msg)
        self.assertIsNone(self.flag("pressed"), "Place Order was pressed with method " + str(self.flag("method")))

    def test_jiomart_cod_that_does_not_become_selected_presses_nothing(self):
        with self.assertRaises(RuntimeError) as ctx:
            self.run_pay("jiomart", "silent")
        # v1.1.0 merge: Phase B's JioMart guard (_cod_selection: 'cod' / 'other' / 'unknown') words this stop
        self.assertIn("did not select Cash on Delivery", str(ctx.exception))
        self.assertIn("Place Order was not pressed", str(ctx.exception))
        self.assertIsNone(self.flag("pressed"), "Place Order was pressed with method " + str(self.flag("method")))

    def test_jiomart_available_cod_is_selected_then_place_order(self):
        eng, _ = self.run_pay("jiomart", "on")
        self.assertEqual(self.flag("pressed"), "1")
        self.assertEqual(self.flag("method"), "COD")
        self.assertEqual(len(eng.finished), 1)

    # -- 3. Reliance Digital
    def test_reliance_disabled_cod_stops_with_the_store_words_and_presses_nothing(self):
        with self.assertRaises(RuntimeError) as ctx:
            self.run_pay("reliance", "off")
        msg = str(ctx.exception)
        self.assertIn("Reliance Digital says:", msg)
        self.assertIn("COD is not available for this pincode", msg)
        self.assertIn("Nothing was ordered", msg)
        self.assertIsNone(self.flag("pressed"), "CONFIRM ORDER was pressed with method " + str(self.flag("method")))

    def test_reliance_disabled_cod_without_words_is_never_clicked_or_confirmed(self):
        with self.assertRaises(RuntimeError) as ctx:
            self.run_pay("reliance", "silent")
        msg = str(ctx.exception)
        self.assertTrue("Nothing was" in msg, msg)
        self.assertIsNone(self.flag("pressed"), "CONFIRM ORDER was pressed with method " + str(self.flag("method")))
        self.assertEqual(self.d.execute_script("return document.querySelector('input:checked').value"), "UPI")

    def test_reliance_available_cod_is_selected_then_confirm_order(self):
        eng, result = self.run_pay("reliance", "on")
        self.assertTrue(result)
        self.assertEqual(self.flag("pressed"), "1")
        self.assertEqual(self.flag("method"), "COD")
        self.assertEqual(eng.finished[-1].get("status"), "awaiting_confirmation")

    # -- 1. select-all in a real browser on THIS OS (Command on macOS, Control on Windows CI / Linux CI)
    def test_prefilled_field_is_replaced_not_appended_on_this_os(self):
        import unified_automation as ua
        from selenium.webdriver.common.by import By
        self.d.get(f"{self.base}/typing")
        box = self.d.find_element(By.ID, "box")
        ua._flipkart_type(self.d, box, "Second Floor")
        self.assertEqual(box.get_attribute("value"), "Second Floor")


if __name__ == "__main__":
    unittest.main()
