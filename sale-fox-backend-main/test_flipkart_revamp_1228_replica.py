"""28 Dec 2026 (client report, Windows, v1.0.0): Flipkart's revamped desktop checkout. Proven on SYNTHETIC replica pages
in a headless Chrome (all names, addresses, numbers and amounts made up; served on 127.0.0.1, Chrome resolves no other
host; ports from this module's band 7400-7449).

1. Cart order (2+ units): "The Flipkart cart must hold only this product before a cart order (0 other item(s) left, 0 of
   this product)". The cart button had not put the item in the cart, yet the run moved the owner's other line to Save
   for later first; the cart page also stays BLANK for 1-11 s after it opens (measured on the test install), so a read
   in that spell found no rows. Every phone row starts with a picture badge 'Zoom' (logged as the item's name).
2. Order summary with no Continue: the summary was on another saved address of the account ("1 item is not deliverable
   to <PIN>", 'Try Another Address'); the run said only "showed no Continue button".
3. Net Banking: the revamped page lists 8 banks as radios (first one CHECKED, 'Pay' in its row) and 'Show all banks';
   'Punjab National Bank' is not on the page until that link is opened. Seen read-only in a Test-only run on the test
   install (14:26). What 'Show all banks' opens was NOT seen (it was never clicked by hand): both an inline list and a
   pop-up list are replicated. A bank click that does not take must never lead to Pay with the pre-checked bank."""
import os
import sys
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock
from urllib.parse import urlparse

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE / "automation"))
sys.path.insert(0, str(HERE / "tests_data" / "marketplace_flows"))
import tests_support  # noqa: F401,E402
import replica_kit as kit  # noqa: E402

BAND = (7400, 7450)
COUNT = """<script>
function press(name) {
  sessionStorage.setItem(name, String(+(sessionStorage.getItem(name) || 0) + 1));
  const c = document.querySelector('input[type=radio]:checked');
  sessionStorage.setItem(name + '_method', c ? (c.getAttribute('aria-label') || c.id) : '');
}
</script>"""

TARGET = "Galaxy Example M9 (Black, 64 GB)"


def cart_row(title, qty=1, badge="Zoom", rid="t"):
    return (f"<div class=row data-id={rid} style='width:700px;border:1px solid #ccc;margin:6px;padding:6px'>"
            f"<div>{badge}</div><div>Qty: {qty}</div><div>{title}</div><div>4 GB RAM</div><div>₹9,999</div>"
            f"<div>Delivery by Jan 5, Tue</div><div><span class=sfl style='padding:4px'>Save for later</span> "
            f"<span>Remove</span></div></div>")


# the cart's lines live in sessionStorage, so a reload after 'Save for later' shows the cart without that line
CART_JS = """<div>Account More Cart</div><div id=cart></div><script>
const KEY = 'cart_' + location.pathname;
const INIT = %s;
const lines = JSON.parse(sessionStorage.getItem(KEY) || 'null') || INIT;
function draw() {
  const c = document.getElementById('cart');
  if (!lines.length) { c.innerHTML = '<h2>Your cart is empty!</h2>'; return; }
  c.innerHTML = '<div>Deliver to: Testraj Singh, Second Floor, AB-12C, New Delhi 110001</div>' + lines.map(l => l.html).join('');
  for (const s of c.querySelectorAll('.sfl')) s.addEventListener('click', e => {
    const id = e.target.closest('.row').dataset.id;
    press('sfl');
    sessionStorage.setItem(KEY, JSON.stringify(lines.filter(l => l.id !== id)));
    e.target.closest('.row').remove();
  });
}
setTimeout(draw, %d);
</script>"""


def cart_page(lines, delay_ms=0):
    import json
    init = json.dumps([{"id": rid, "html": cart_row(title, badge=badge, rid=rid)} for rid, title, badge in lines])
    return CART_JS % (init, delay_ms)


SUMMARY_PANEL = """
<div id=panel style='display:none;width:600px;border:1px solid #999;padding:8px'>
  <div>Select delivery address</div><div>Saved addresses</div>
  <div class=entry id=e1 style='padding:6px;margin:4px;border:1px solid #ddd'>
    <div>Example Person HOME</div><div>Flat 7, Demo Residency, Sample Nagar, Bengaluru 560034</div><div>Selected</div></div>
  <div class=entry id=e2 style='padding:6px;margin:4px;border:1px solid #ddd' onclick="useChosen()">
    <div>Testraj Singh WORK</div><div>Second Floor, AB-12C, Samplepur Road, Testapuri, New Delhi 110001</div></div>
</div>"""

PAGES = {
    # 1. the cart page draws its rows 2.5 s after it opens (blank before); only this order's item in it
    "/cart/slow": cart_page([("t", TARGET, "Zoom")], delay_ms=2500),
    # 1. the cart button did not take: only the owner's other phone is in the cart
    "/cart/other_only": cart_page([("o", "Galaxy Example F9 (Green, 64 GB)", "Zoom")]),
    # 1. this order's item and the owner's other phone (both rows start with the 'Zoom' picture badge)
    "/cart/mixed": cart_page([("o", "Galaxy Example F9 (Green, 64 GB)", "Zoom"), ("t", TARGET, "GRWM GRWM Deal")]),
    # 2. order summary on ANOTHER saved address: not deliverable there, 'Try Another Address' instead of Continue;
    #    choosing the chosen address in Flipkart's own Change panel brings Continue back
    "/viewcheckout/other_address": """<div>Address</div><div>Order Summary</div><div>Payment</div>
<div id=banner>1 item is not deliverable to 560034. Please try changing the address.</div>
<div><div><span>Deliver to:</span></div><button id=chg style='width:90px;height:30px'
  onclick="document.getElementById('panel').style.display='block'">Change</button>
  <div id=addr>Example Person HOME<br>Flat 7, Demo Residency, Sample Nagar, Bengaluru 560034<br>9000000099</div></div>
<div>Galaxy Example F9 (Green, 64 GB)</div><div>Qty: 1</div><div id=stock>Currently out of stock for 560034</div>
<div>Price Details</div><div id=total>Total Amount ₹0</div>
<div id=act style='display:inline-block'><button style='width:220px;height:36px'>Try Another Address</button></div>""" + SUMMARY_PANEL + """
<script>function useChosen() {
  document.getElementById('panel').style.display = 'none';
  document.getElementById('banner').remove(); document.getElementById('stock').remove();
  document.getElementById('addr').innerHTML = 'Testraj Singh WORK<br>Second Floor, AB-12C, Samplepur Road, Testapuri, New Delhi 110001<br>9000000001';
  document.getElementById('total').innerText = 'Total Amount ₹9,999';
  document.getElementById('act').innerHTML = "<div id=cont style='width:220px;height:36px' onclick=\\"press('continue')\\">Continue</div>";
}</script>""",
    # 2. the chosen address is shown, but Flipkart has the item out of stock there: no Continue at all
    "/viewcheckout/blocked": """<div>Order Summary</div>
<div><div><span>Deliver to:</span></div><button style='width:90px;height:30px'>Change</button>
  <div>Testraj Singh WORK<br>Second Floor, AB-12C, Samplepur Road, Testapuri, New Delhi 110001<br>9000000001</div></div>
<div>Galaxy Example F9 (Green, 64 GB)</div><div>Qty: 1</div><div>Currently out of stock for 110001</div>
<div>Price Details</div><div>Total Amount ₹0</div><button style='width:220px;height:36px'>Try Another Address</button>""",
    # 3. revamped payment page; Net Banking panel built by the script below (?all=inline|modal&inert=<bank>)
    "/payments/nb": """<h3>Complete Payment</h3>
<div data-testid=payment-options-list style='width:300px;float:left'>
  <div style='padding:8px'>Recommended for You</div><div style='padding:8px'>UPI</div>
  <div style='padding:8px'>Credit / Debit / ATM Card</div><div style='padding:8px'>EMI</div>
  <div id=l_nb style='padding:8px'>Net Banking</div><div style='padding:8px'>Cash on Delivery</div></div>
<section id=right-section style='width:600px;float:left'><div>Cash on Delivery</div>
  <div>Pay ₹500 online as advance now, and the rest ₹9,499 on delivery.</div>
  <button style='width:200px;height:36px'>Pay ₹500 advance</button></section>
<script>
const q = new URLSearchParams(location.search), mode = q.get('all') || 'inline', inert = q.get('inert') || '';
const TOP = ['State Bank of India', 'HDFC Bank', 'ICICI Bank', 'Kotak Mahindra Bank', 'Axis Bank', 'Federal Bank',
             'Indian Overseas Bank', 'Indian Bank'];
const REST = ['Bank of Baroda - Retail Banking', 'Canara Bank', 'Punjab National Bank - Corporate Banking',
              'Punjab National Bank - Retail Banking', 'Union Bank of India', 'Yes Bank'];
let list = TOP.slice(), checked = 0, all = false;
const rs = document.getElementById('right-section');
function row(b, i) {
  const on = i === checked;
  return `<div class=bank data-i=${i} style='padding:6px;width:560px'><label><input type=radio name=nb id="netbank_${b}_${i}"
    aria-label="netbank_${b}_${i}" aria-checked="${on}" ${on ? 'checked' : ''}><div class=nm style='display:inline-block;width:300px'>${b}</div></label>
    ${on ? "<button id=pay style='width:200px;height:36px' onclick=\\"press('pay')\\">Pay ₹9,999</button>" : ''}</div>`;
}
function choose(name) {
  if (name === inert) return;  // a bank whose click does not take
  if (!list.includes(name)) list.push(name);
  checked = list.indexOf(name); const m = document.getElementById('modal'); if (m) m.remove(); render();
}
function render() {
  rs.innerHTML = list.map(row).join('') + (all && mode === 'inline' ? '' :
    "<span id=more style='display:inline-block;padding:6px'>Show all banks</span>");
  for (const r of rs.querySelectorAll('.bank')) r.addEventListener('click', e => {
    if (e.target.id === 'pay') return; e.preventDefault(); choose(list[+r.dataset.i]); });
  const more = document.getElementById('more');
  if (more) more.addEventListener('click', () => {
    if (mode === 'inline') { all = true; list = TOP.concat(REST); render(); return; }
    const m = document.createElement('div'); m.id = 'modal';
    m.style = 'position:fixed;top:40px;left:200px;width:500px;background:#fff;border:1px solid #333;padding:8px';
    m.innerHTML = '<div>All banks</div>' + TOP.concat(REST).map(b => `<div class=opt style='padding:4px'>${b}</div>`).join('');
    document.body.appendChild(m);
    for (const o of m.querySelectorAll('.opt')) o.addEventListener('click', () => choose(o.innerText.trim()));
  });
}
document.getElementById('l_nb').addEventListener('click', render);
</script>""",
}


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_GET(self):  # noqa: N802
        html = PAGES.get(urlparse(self.path).path)
        if html is None:
            self.send_response(404); self.end_headers(); return
        data = ("<!doctype html><meta charset=utf-8><body style='font-family:sans-serif'>" + COUNT + html).encode()
        self.send_response(200); self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(data))); self.end_headers(); self.wfile.write(data)


class Eng:
    def __init__(self, brand="Flipkart", **ctx):
        self.brand = brand
        self.logs, self.finished = [], []
        self.run_context = {"account": 1, "quantity": 1, **ctx}
        self.state = {}
        self.lock = threading.RLock()
        self.final_approved = True
        self.show_browser = False
        self.imported_cards = []

    def log(self, m, level="INFO"):
        self.logs.append((level, str(m)))

    def raise_if_cancelled(self):
        pass

    def finish_flow(self, **kw):
        self.finished.append(kw)

    def said(self, words):
        return any(words in m for _, m in self.logs)


CHOSEN = {"label": "Testraj office", "name": "Testraj Singh", "mobile": "9000000001", "house": "Second Floor, AB-12C",
          "area": "Samplepur Road, Testapuri", "landmark": "", "city": "New Delhi", "state": "Delhi",
          "pincode": "110001", "type": "Work"}


@unittest.skipIf(kit.skip_browser(), "browser tests disabled")
class ReplicaBase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.srv = None
        for port in range(*BAND):
            try:
                cls.srv = ThreadingHTTPServer(("127.0.0.1", port), Handler)
                break
            except OSError:
                continue
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()
        cls.base = f"http://127.0.0.1:{cls.srv.server_address[1]}"
        cls.d = kit.chrome(band=BAND)

    @classmethod
    def tearDownClass(cls):
        cls.d.quit(); cls.srv.shutdown(); cls.srv.server_close()

    def open(self, path):
        self.d.get(self.base + path)
        self.d.execute_script("sessionStorage.clear()")
        self.d.get(self.base + path)

    def flag(self, name):
        return self.d.execute_script(f"return sessionStorage.getItem('{name}')")


class FlipkartCartOnly(ReplicaBase):
    def cart_only(self, path):
        import unified_automation as ua
        eng = Eng()
        self.open(path)
        with mock.patch.object(ua, "_FK_CART_URL", self.base + path, create=True), \
                mock.patch("unified_automation.time.sleep", kit.fast_sleep):
            ua._flipkart_cart_only(self.d, eng, TARGET)
        return eng

    def test_cart_drawn_late_is_waited_for(self):
        eng = self.cart_only("/cart/slow")  # old code: "(0 other item(s) left, 0 of this product)"
        self.assertFalse(eng.said("Save for later"))

    def test_item_not_in_cart_touches_nothing_and_says_so(self):
        with self.assertRaises(RuntimeError) as ctx:
            self.cart_only("/cart/other_only")
        self.assertIsNone(self.flag("sfl"), "the owner's other line was moved although this order's item was not in the cart")
        msg = str(ctx.exception)
        self.assertIn("did not take", msg)
        self.assertIn("Nothing was ordered", msg)
        import bulk_runner
        self.assertTrue(bulk_runner.RECOVERABLE.search(msg), "the bulk run no longer retries the cart once")

    def test_other_phone_is_named_by_its_title_not_its_picture_badge(self):
        eng = self.cart_only("/cart/mixed")
        self.assertEqual(self.flag("sfl"), "1")
        moved = [m for _, m in eng.logs if "to Save for later" in m]
        self.assertTrue(moved and "Galaxy Example F9 (Green, 64 GB)" in moved[0], moved)
        self.assertNotIn("'Zoom'", moved[0])


class FlipkartSummaryNoContinue(ReplicaBase):
    def summary(self, path):
        import unified_automation as ua
        eng = Eng(delivery_address=dict(CHOSEN))
        self.open(path)
        with mock.patch("unified_automation.time.sleep", kit.fast_sleep), \
                mock.patch.object(ua, "FK_CONTINUE_SECONDS", 2.0, create=True):
            ua._flipkart_summary_continue(self.d, eng, ua.get_payment_system("flipkart"), dict(CHOSEN))
        return eng

    def test_summary_on_another_address_chooses_the_chosen_one_again(self):
        eng = self.summary("/viewcheckout/other_address")
        self.assertTrue(eng.said("on another address (PIN 560034)"), eng.logs)
        self.assertTrue(eng.said("Flipkart delivers to the chosen address"), eng.logs)
        self.assertEqual(self.flag("continue"), "1")

    def test_store_refusal_is_said_in_flipkarts_words(self):
        with self.assertRaises(RuntimeError) as ctx:
            self.summary("/viewcheckout/blocked")
        msg = str(ctx.exception)
        self.assertIn("Flipkart says 'out of stock'", msg)
        self.assertIn("PIN 110001", msg)
        self.assertIn("Nothing was ordered", msg)
        import bulk_fill
        self.assertTrue(bulk_fill.UNAVAILABLE.search(msg))  # next profile, never fewer units


class FlipkartNetBanking(ReplicaBase):
    def pay(self, query, bank):
        from payment_systems.flipkart_payment import FlipkartPaymentSystem
        ps = FlipkartPaymentSystem()
        self.open("/payments/nb" + query)
        eng = Eng(payment_method="netbanking", bank_name=bank)
        with mock.patch("captcha_guard.wait_for_person", lambda *a, **k: None), \
                mock.patch("order_log.note_store_address", lambda *a, **k: None), \
                mock.patch("payment_systems.flipkart_payment.time.sleep", kit.fast_sleep):
            ps.process_payment(self.d, eng, "Galaxy Example 5G", payment_method="netbanking")
        return eng

    def test_bank_behind_show_all_banks_inline(self):
        eng = self.pay("?all=inline", "Punjab National Bank")
        self.assertEqual(self.flag("pay"), "1")
        self.assertIn("Punjab National Bank - Retail Banking", self.flag("pay_method"))
        self.assertTrue(eng.finished)

    def test_bank_behind_show_all_banks_popup(self):
        self.pay("?all=modal", "Punjab National Bank")
        self.assertEqual(self.flag("pay"), "1")
        self.assertIn("Punjab National Bank - Retail Banking", self.flag("pay_method"))

    def test_bank_among_the_first_ones(self):
        self.pay("", "HDFC Bank")
        self.assertEqual(self.flag("pay"), "1")
        self.assertIn("HDFC Bank", self.flag("pay_method"))

    def test_bank_click_that_does_not_take_never_pays_with_the_prechecked_bank(self):
        with self.assertRaises(RuntimeError) as ctx:
            self.pay("?inert=HDFC%20Bank", "HDFC Bank")
        self.assertIsNone(self.flag("pay"), f"Pay pressed with {self.flag('pay_method')}")
        self.assertIn("State Bank of India", str(ctx.exception))
        self.assertIn("Nothing was paid", str(ctx.exception))

    def test_bank_only_contained_in_another_name_is_never_paid_with_that_other_bank(self):
        # 28 Dec 2026 review: 'Bank of India' is inside 'State Bank of India' (the pre-checked first bank) and is not on
        # this page at all: the run must stop, never pay with State Bank of India
        with self.assertRaises(RuntimeError) as ctx:
            self.pay("?all=inline", "Bank of India")
        self.assertIsNone(self.flag("pay"), f"Pay pressed with {self.flag('pay_method')}")
        self.assertIn("Nothing was paid", str(ctx.exception))


if __name__ == "__main__":
    unittest.main()
