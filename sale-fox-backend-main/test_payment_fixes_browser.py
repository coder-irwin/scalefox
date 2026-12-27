"""Phase B H6 (27 Dec 2026): marketplace payment fixes on small SYNTHETIC pages in a headless Chrome.

Pages are written to a temp folder at run time (made-up wordings and values only) and served on 127.0.0.1; Chrome maps
'*.localhost' to 127.0.0.1 and resolves no other host, so nothing is contacted. Ports from H6's band 6500-6549.
Covers: base_payment.untick_save_card_boxes (page + frame + ARIA box unticked, purchase T&C box left ticked, a box that
ticks itself again stops the run); JioMart / Reliance Cash on Delivery pressed only once COD is really selected;
Flipkart / JioMart expiry 12/2030 typed as 12/30; JioOnePay's own error line under the card form stops the run with
its words and Pay is pressed once."""
import json
import os
import shutil
import sys
import tempfile
import time as _real_time
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE)); sys.path.insert(0, str(HERE / "automation"))
sys.path.insert(0, str(HERE / "tests_data" / "marketplace_flows"))
import tests_support  # noqa: F401,E402
import replica_kit as kit  # noqa: E402

BAND = (6500, 6550)

RECORD_JS = """<script>function record(event, data) { const x = new XMLHttpRequest(); x.open('POST', '/record', false);
x.setRequestHeader('Content-Type', 'application/json'); x.send(JSON.stringify(Object.assign({event: event}, data || {}))); }
</script>"""

PAGES = {
    "boxes.html": """<!doctype html><meta charset=utf-8><body style="font-family:sans-serif">
<h3>Card details</h3>
<label style="display:block;width:420px;height:24px"><input type=checkbox id=save checked> Save this card for faster checkout</label>
<label style="display:block;width:420px;height:24px"><input type=checkbox id=terms checked> I agree to the Terms and Conditions</label>
<div id=aria role=checkbox aria-checked=true tabindex=0 style="width:300px;height:24px"
  onclick="this.setAttribute('aria-checked', this.getAttribute('aria-checked') === 'true' ? 'false' : 'true')">Remember this card</div>
<iframe id=f style="width:520px;height:90px" srcdoc="<input type=checkbox id=inner checked style='position:absolute;opacity:0;width:1px;height:1px'>
  <label for=inner style='display:block;width:400px;height:24px'>Securely save this card for future payments</label>"></iframe>
</body>""",
    "sticky.html": """<!doctype html><meta charset=utf-8><body>
<label style="display:block;width:420px;height:24px"><input type=checkbox id=save checked
  onchange="setTimeout(() => { this.checked = true; }, 0)"> Save this card for faster checkout</label></body>""",
    "jm_cod.html": RECORD_JS + """<!doctype html><meta charset=utf-8><body style="font-family:sans-serif">
<h3>Payment options</h3><div>Amount payable ₹1,499</div>
<div style="width:520px"><label style="display:block;height:24px"><input type=radio name=pm value=UPI checked> UPI</label></div>
<div style="width:520px"><label style="display:block;height:24px"><input type=radio name=pm value=CARD> Credit / Debit Card</label></div>
<div id=codrow style="width:520px"></div>
<button id=go style="width:220px;height:36px">Place Order</button>
<script>
const Q = new URLSearchParams(location.search);
document.getElementById('codrow').innerHTML = Q.get('dead') ?
  '<div style="width:200px;height:24px">Cash on Delivery</div>' :
  '<label style="display:block;height:24px"><input type=radio name=pm value=COD> <span>Cash on Delivery</span></label>';
document.getElementById('go').onclick = () => record('place', {method: (document.querySelector('input[name=pm]:checked') || {}).value});
</script></body>""",
    "rel_cod.html": RECORD_JS + """<!doctype html><meta charset=utf-8><body style="font-family:sans-serif">
<h3>Order Review</h3><div>Total Amount ₹1,499</div>
<div style="width:520px"><label style="display:block;height:24px"><input type=radio name=pm value=UPI checked> UPI</label></div>
<div style="width:520px"><input type=radio name=pm id=cod-option value=COD>
 <label for=cod-option style="display:inline-block;width:200px;height:20px">Cash on Delivery</label></div>
<button id=go style="width:220px;height:36px">CONFIRM ORDER</button>
<script>document.getElementById('go').onclick = () => record('place', {method: (document.querySelector('input[name=pm]:checked') || {}).value});</script>
</body>""",
    "fk_expiry.html": """<!doctype html><meta charset=utf-8><body>
<label>Valid Thru</label><input autocomplete=cc-exp maxlength=7 placeholder="MM / YY" style="width:100px;height:26px"
 oninput="let d=this.value.replace(/[^0-9]/g,'').slice(0,4); this.value=d.length>2?d.slice(0,2)+' / '+d.slice(2):d"></body>""",
    "jop.html": RECORD_JS + """<!doctype html><meta charset=utf-8><body style="font-family:sans-serif">
<h2>Pay securely</h2><p>Amount payable ₹1,499</p><h3>Credit/Debit/ATM Card</h3>
<button style="display:block;width:220px;height:36px" onclick="document.getElementById('proc').style.display='block'">Add new card</button>
<button id=proc style="display:none;width:220px;height:36px" onclick="document.getElementById('form').style.display='block'">Proceed</button>
<div id=form style="display:none;padding:8px;width:560px">
 <input name=cardNumber autocomplete=cc-number placeholder="Card Number" style="width:220px;height:28px">
 <input name=expiry autocomplete=cc-exp placeholder="MM/YY" style="width:90px;height:28px">
 <input name=cvv autocomplete=cc-csc placeholder="CVV" type=password style="width:70px;height:28px">
 <input name=cardName autocomplete=cc-name placeholder="Name on card" style="width:220px;height:28px">
 <div class=field-error style="color:#b00"></div>
 <button id=cardpay style="display:block;width:220px;height:40px">Pay ₹1,499</button>
</div>
<script>
document.getElementById('cardpay').onclick = () => {
  record('pay', {expiry: document.querySelector('[name=expiry]').value});
  document.querySelector('.field-error').innerText = 'We could not use this card for this payment. Please use another card.';
};
</script></body>""",
}


class Recorder(kit._Quiet):  # noqa: SLF001
    events = []

    def do_POST(self):  # noqa: N802
        size = int(self.headers.get("Content-Length") or 0)
        try:
            Recorder.events.append(json.loads(self.rfile.read(size) or b"{}"))
        except ValueError:
            pass
        self.send_response(204)
        self.end_headers()


class Clock:
    """Virtual time for the app modules (their 8-35 s waits cost milliseconds)."""

    def __init__(self):
        self.offset = 0.0

    def time(self):
        return _real_time.time() + self.offset

    def monotonic(self):
        return _real_time.monotonic() + self.offset

    def sleep(self, seconds):
        self.offset += float(seconds or 0)
        _real_time.sleep(min(float(seconds or 0), 0.03))

    def __getattr__(self, name):
        return getattr(_real_time, name)


class Eng(kit.Engine):
    def __init__(self, brand):
        import threading
        super().__init__(brand=brand, account=1)
        self.lock = threading.Lock()
        self.finished = []

    def raise_if_cancelled(self):
        pass

    def finish_flow(self, **kw):
        self.finished.append(kw)


def chrome():
    from selenium import webdriver
    from selenium.webdriver.chrome.service import Service
    last = None
    for _ in range(5):
        devtools = kit.free_port(BAND)
        o = webdriver.ChromeOptions()
        for a in ("--headless=new", "--window-size=1300,1000", "--no-first-run", "--disable-extensions",
                  "--host-resolver-rules=MAP *.localhost 127.0.0.1 , MAP * ~NOTFOUND , EXCLUDE 127.0.0.1",
                  f"--remote-debugging-port={devtools}"):
            o.add_argument(a)
        try:
            return webdriver.Chrome(options=o, service=Service(port=kit.free_port(BAND, exclude=(devtools,))))
        except Exception as exc:  # noqa: BLE001
            last = exc
    raise last


@unittest.skipIf(kit.skip_browser(), "browser tests disabled")
class PaymentFixesInBrowser(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.folder = Path(tempfile.mkdtemp(prefix="h6_payment_pages_"))
        for name, html in PAGES.items():
            (cls.folder / name).write_text(html, encoding="utf-8")
        cls.srv, base = kit.start_server(cls.folder, handler=Recorder, band=BAND)
        cls.port = base.rsplit(":", 1)[1]
        cls.d = chrome()

    @classmethod
    def tearDownClass(cls):
        cls.d.quit()
        cls.srv.shutdown()
        cls.srv.server_close()
        shutil.rmtree(cls.folder, ignore_errors=True)

    def setUp(self):
        Recorder.events = []

    def open(self, page, host="127.0.0.1"):
        self.d.get("about:blank")
        self.d.get(f"http://{host}:{self.port}/{page}")

    def js(self, script):
        return self.d.execute_script(script)

    def virtual_time(self):
        from payment_systems import base_payment, jiomart_payment, reliance_payment
        clock = Clock()
        for m in (base_payment, jiomart_payment, reliance_payment):
            p = mock.patch.object(m, "time", clock)
            p.start()
            self.addCleanup(p.stop)

    # ---- E: the store's 'save card' box -----------------------------------------------------------------------
    def test_save_card_boxes_unticked_in_page_frame_and_aria_terms_box_left_ticked(self):
        from payment_systems.base_payment import untick_save_card_boxes
        self.open("boxes.html")
        engine = Eng("Flipkart")
        self.assertEqual(untick_save_card_boxes(self.d, "Flipkart", engine), 3)
        self.assertFalse(self.js("return document.getElementById('save').checked"))
        self.assertTrue(self.js("return document.getElementById('terms').checked"))     # purchase T&C: never touched
        self.assertEqual(self.js("return document.getElementById('aria').getAttribute('aria-checked')"), "false")
        self.assertFalse(self.js("return document.getElementById('f').contentDocument.getElementById('inner').checked"))
        self.assertTrue(engine.said("Unticked Flipkart's 'save card' box"))
        self.assertEqual(untick_save_card_boxes(self.d, "Flipkart"), 0)                  # nothing left: a no-op

    def test_a_box_that_stays_ticked_stops_before_pay(self):
        from payment_systems.base_payment import untick_save_card_boxes
        self.open("sticky.html")
        with self.assertRaises(RuntimeError) as ctx:
            untick_save_card_boxes(self.d, "JioMart")
        self.assertIn("JioMart could not untick 'save card'", str(ctx.exception))
        self.assertIn("Nothing was paid", str(ctx.exception))

    # ---- A / B: Cash on Delivery only when it is really selected ------------------------------------------------
    def _jiomart_cod(self, page):
        from payment_systems.jiomart_payment import JioMartPaymentSystem
        self.open(page)
        jm = JioMartPaymentSystem()
        engine = Eng("JioMart")
        with mock.patch.object(JioMartPaymentSystem, "watch_order_confirmation", return_value=(False, None)), \
                mock.patch("payment_systems.jiomart_payment.time.sleep", kit.fast_sleep):
            try:
                jm._pay_cod(self.d, engine, "Synthetic item")
                return engine, None
            except RuntimeError as exc:
                return engine, exc

    def test_jiomart_cod_selected_then_place_order_goes_with_cod(self):
        engine, exc = self._jiomart_cod("jm_cod.html")
        self.assertIsNone(exc)
        self.assertEqual([e.get("method") for e in Recorder.events if e["event"] == "place"], ["COD"])
        self.assertEqual(engine.finished[-1]["status"], "awaiting_confirmation")

    def test_jiomart_cod_row_that_does_not_select_presses_nothing(self):
        engine, exc = self._jiomart_cod("jm_cod.html?dead=1")
        self.assertIn("did not select Cash on Delivery", str(exc))
        self.assertIn("another payment method is still selected", str(exc))
        self.assertEqual([e for e in Recorder.events if e["event"] == "place"], [])

    def test_reliance_cod_selected_then_confirm_goes_with_cod(self):
        from payment_systems.reliance_payment import ReliancePaymentSystem
        self.open("rel_cod.html")
        system = ReliancePaymentSystem()
        with mock.patch.object(ReliancePaymentSystem, "watch_order_confirmation", return_value=(False, None)), \
                mock.patch("payment_systems.reliance_payment.time.sleep", kit.fast_sleep), \
                mock.patch("order_log.note_store_address", lambda *a, **k: None):
            self.assertTrue(system.process_payment(self.d, Eng("Reliance Digital"), "Synthetic item", payment_method="cod"))
        self.assertEqual([e.get("method") for e in Recorder.events if e["event"] == "place"], ["COD"])

    # ---- G: expiry by month / year ------------------------------------------------------------------------------
    def test_flipkart_expiry_2030_is_typed_as_12_30(self):
        from payment_systems.flipkart_payment import FlipkartPaymentSystem
        self.open("fk_expiry.html")
        fk = FlipkartPaymentSystem()
        self.assertTrue(fk._fill_expiry(self.d, "12/2030"))
        self.assertEqual(self.js("return document.querySelector('input').value"), "12 / 30")

    def test_jiomart_expiry_2030_is_typed_as_12_30_and_a_form_error_stops_with_its_words(self):
        from payment_systems.jiomart_payment import JioMartPaymentSystem
        self.virtual_time()
        self.open("jop.html", host="payments.jio.com.localhost")
        card = {"label": "Synthetic", "name": "TEST HOLDER", "number": "4111 1111 1111 1111", "expiry": "12/2030",
                "cvv": "123", "test": True}
        with self.assertRaises(RuntimeError) as ctx:
            JioMartPaymentSystem()._pay_card(self.d, Eng("JioMart"), "Synthetic item", 0, card)
        pays = [e for e in Recorder.events if e["event"] == "pay"]
        self.assertEqual([p["expiry"] for p in pays], ["12/30"])                         # pressed once, 12/30
        msg = str(ctx.exception)
        self.assertIn("We could not use this card for this payment", msg)
        self.assertIn("Nothing was paid", msg)


if __name__ == "__main__":
    unittest.main()
