"""27 Dec 2026 (edge-case review fixes, fixer FB): payment pages, proven on SYNTHETIC replica pages in a headless Chrome.

1. R1-1: Amazon 'Pay with debit card **1111' still on screen after the press is never pressed again in that run.
   R2 #8: Reliance 'Pay Now' is pressed once; a slow page ends with "check My Orders", not a second press.
4. R1-5: Amazon / Flipkart Cash on Delivery must read back as selected before 'Place your order' / 'Place Order'
   (greyed COD in other words than 'Unavailable'; a gift-card 'Place Order' already on screen).
   R2 #14: JioMart's own COD wording ("pay via cash/UPI upon receiving") no longer makes every real COD refuse, and a
   'not-selected' class no longer reads as chosen.
5. R2-3: Reliance radios whose id / value merely contain 'code' / 'pincode' never count as COD.
6. R2-4: JioOnePay saved card: the row of the card ending in the chosen digits (never a bank account 'XXXX2222'), its
   own radio, its own CVV box, and that card's own Pay.
7. R2 #5: JioMart 'Deliver here' only on the chosen address's row; no bare 'Continue' past another address.
Pages are hand-written, all names / numbers / amounts made up, served on 127.0.0.1; Chrome resolves no other host and
takes its ports from this module's band (7100-7149). Every press of a final button is counted in sessionStorage."""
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

BAND = (7100, 7150)
ROW = "padding:8px;border:1px solid #ccc;width:560px;margin:4px 0"
BTN = "style='width:240px;height:36px'"
COUNT = """<script>
function press(name) {
  sessionStorage.setItem(name, String(+(sessionStorage.getItem(name) || 0) + 1));
  const c = document.querySelector('input[type=radio]:checked');
  sessionStorage.setItem(name + '_method', c ? (c.value || c.id) : '');
}
</script>"""

PAGES = {
    # 1. Amazon: the card's final button stays on screen after the press (Amazon still creating the order)
    "/amazon/paycard": f"""<h3>Review your order</h3><div>Order Total: ₹9,999</div>
<button id=pay {BTN} onclick="press('pay')">Pay with debit card **1111</button>""",
    # 1. Reliance order review: Pay Now with a loader that never finishes; the page never moves
    "/reliance/review": f"""<h3>Order Review</h3><div>Delivering to Testraj Singh, Second Floor, AB-12C, New Delhi 110001</div>
<div class=loader style='width:40px;height:40px'>...</div><div>Total Amount ₹9,999</div>
<button id=pay {BTN} onclick="press('pay')">Pay Now</button>""",
    # 4. Amazon payment methods: COD greyed with other words (no 'unavailable'), UPI pre-selected
    "/amazon/cod_off": f"""<h3>Select a payment method</h3>
<div style='{ROW}'><label><input type=radio name=ppw value='instrumentId=upi&paymentMethod=UPI' checked> <span>UPI</span></label></div>
<div style='{ROW};color:#999'><label><input type=radio name=ppw value='instrumentId=cod&paymentMethod=COD' disabled>
<span style='display:inline-block;width:300px;height:20px'>Cash on Delivery/Pay on Delivery</span></label>
<div>Not eligible for Pay on Delivery on this order</div></div>
<div>Order Total: ₹9,999</div>
<button {BTN}>Use this payment method</button>
<button id=place {BTN} onclick="press('place')">Place your order</button>""",
    "/amazon/cod_on": f"""<h3>Select a payment method</h3>
<div style='{ROW}'><label><input type=radio name=ppw value='instrumentId=upi&paymentMethod=UPI' checked> <span>UPI</span></label></div>
<div style='{ROW}'><label><input type=radio name=ppw value='instrumentId=cod&paymentMethod=COD'>
<span style='display:inline-block;width:300px;height:20px'>Cash on Delivery/Pay on Delivery</span></label></div>
<div>Order Total: ₹9,999</div>
<button {BTN}>Use this payment method</button>
<button id=place {BTN} onclick="press('place')">Place your order</button>""",
    # 4. Flipkart: SuperCoins cover the total, so a 'Place Order' is already on screen in the gift-card row; COD greyed
    #    silently (the click does nothing)
    "/payments/fk_off": f"""<h3>Complete Payment</h3><div>Payment options</div>
<div style='{ROW}'>UPI</div><div style='{ROW}'>Credit / Debit / ATM Card</div><div style='{ROW}'>Net Banking</div>
<div style='{ROW}'><div>Gift Card / SuperCoins</div><div>SuperCoins cover this order</div>
<button id=place style='width:200px;height:36px' onclick="press('place')">Place Order</button></div>
<div style='{ROW};color:#999'><div style='width:200px;height:20px'>Cash on Delivery</div></div>
<div>Total Amount ₹9,999</div>""",
    "/payments/fk_on": f"""<h3>Complete Payment</h3><div>Payment options</div>
<div style='{ROW}'>UPI</div><div style='{ROW}'>Credit / Debit / ATM Card</div><div style='{ROW}'>Net Banking</div>
<div id=codrow style='{ROW}'><div id=codlabel style='width:200px;height:20px'>Cash on Delivery</div><div id=codbody></div></div>
<div>Total Amount ₹9,999</div>
<script>document.getElementById('codlabel').addEventListener('click', () => {{
  document.getElementById('codbody').innerHTML = "<button id=place style='width:200px;height:36px'>Place Order</button>";
  document.getElementById('place').addEventListener('click', () => {{ press('place');
    document.body.innerHTML = '<h2>Thanks for shopping with us</h2>'; }}); }});</script>""",
    # 28 Dec 2026 (client, Windows): Flipkart's revamped desktop payment page. Left: the method list; right:
    # section#right-section with the chosen method. With the COD handling fee the panel has NO 'Cash on Delivery' title,
    # only the fee words and Flipkart's own <button id=cod-place-order>Place Order</button>.
    "/payments/fk_revamped": f"""<h3>Complete Payment</h3><section style='display:flex'>
<div data-testid=payment-options-list style='width:600px'><div style='{ROW}'>Recommended for You</div>
<div style='{ROW}'><div>UPI</div><div>Pay by any UPI app</div></div>
<div style='{ROW}'><div>Credit / Debit / ATM Card</div><div>Add and secure cards as per RBI guidelines</div></div>
<div id=codrow style='{ROW}'><div id=codlabel style='width:200px;height:20px'>Cash on Delivery</div></div>
<div style='{ROW}'>Have a Flipkart Gift Card?</div></div>
<section id=right-section style='width:420px'></section></section>
<div>Selling price (Incl. of all taxes) ₹9,999</div><div>Payment Handling Fee ₹82</div><div>Total Amount ₹10,081</div>
<script>document.getElementById('codlabel').addEventListener('click', () => {{
  document.getElementById('right-section').innerHTML = "<div><div>Due to handling costs, a nominal fee of ₹82 will be "
    + "charged for orders placed using this option. Avoid this fee by paying online now.</div>"
    + "<button data-testid=payButton id=cod-place-order style='width:300px;height:40px'>Place Order</button></div>";
  document.getElementById('cod-place-order').addEventListener('click', () => {{ press('place');
    document.body.innerHTML = '<h2>Thanks for shopping with us</h2>'; }}); }});</script>""",
    # the same page where the right panel holds another method's Place Order (no COD id): never taken for COD
    "/payments/fk_revamped_other": f"""<h3>Complete Payment</h3><section style='display:flex'>
<div data-testid=payment-options-list style='width:600px'><div style='{ROW}'><div>UPI</div><div>Pay by any UPI app</div></div>
<div id=codrow style='{ROW};color:#999'><div id=codlabel style='width:200px;height:20px'>Cash on Delivery</div></div>
<div style='{ROW}'>Have a Flipkart Gift Card?</div></div>
<section id=right-section style='width:420px'><div><div>Gift Card balance covers this order</div>
<button data-testid=payButton id=gc-place-order style='width:300px;height:40px' onclick="press('place')">Place Order</button></div></section></section>
<div>Total Amount ₹9,999</div>""",
    # 4. JioMart COD row with its own wording that names UPI; the row (not a label) selects the radio
    "/jio/cod_upi_words": f"""<h3>JioOnePay</h3><div>Amount payable ₹9,999</div>
<div style='{ROW}'><input type=radio name=pm value=UPI checked><span>UPI</span></div>
<div style='{ROW}'><input type=radio name=pm value=CARD><span>Credit / Debit Card</span></div>
<div id=cod style='{ROW}' onclick="document.getElementById('codr').checked = true"><input id=codr type=radio name=pm value=CASH>
<div style='width:200px;height:20px'>Cash on Delivery</div><div>Place order now and pay via cash/UPI upon receiving your order</div></div>
<button id=place {BTN} onclick="press('place')">Place Order</button>""",
    # 4. JioMart without radios: UPI marked selected, COD greyed with a 'not-selected' class
    "/jio/cod_not_selected": f"""<h3>JioOnePay</h3><div>Amount payable ₹9,999</div>
<div id=list><div class='pm-row selected' style='{ROW}'>UPI</div>
<div class='pm-row not-selected' style='{ROW};color:#999'><div style='width:200px;height:20px'>Cash on Delivery</div></div></div>
<button id=place {BTN} onclick="press('place')">Place Order</button>""",
    # 5. Reliance: COD shown only as plain greyed text (no control); an address radio and a coupon radio whose id /
    #    value merely contain c-o-d; UPI pre-selected
    "/reliance/cod_code_radios": f"""<h3>Order Review</h3><div>Total Amount ₹9,999</div>
<div style='{ROW}'><label><input type=radio name=pm value=UPI checked> <span>UPI</span></label></div>
<div style='{ROW}'><input type=radio name=addr id=pincode-110001 value=addr1 style='width:20px;height:20px'>
<span>Deliver to: Example Person, Flat 7, Demo Residency, New Delhi 110001</span></div>
<div style='{ROW}'><input type=radio name=coupon id=offer1 value=Code10 style='width:20px;height:20px'> <span>Apply coupon Code10</span></div>
<div style='{ROW};color:#999'><div style='width:200px;height:20px'>Cash on Delivery</div></div>
<button id=go {BTN} onclick="press('confirm')">CONFIRM ORDER</button>""",
    "/reliance/cod_ok": f"""<h3>Order Review</h3><div>Total Amount ₹9,999</div>
<div style='{ROW}'><label><input type=radio name=pm value=UPI checked> <span>UPI</span></label></div>
<div style='{ROW}'><input type=radio name=addr id=pincode-110001 value=addr1 style='width:20px;height:20px'>
<span>Deliver to: Testraj Singh, AB-12C, New Delhi 110001</span></div>
<div style='{ROW}'><input type=radio name=pm id=cod-option value=COD style='width:20px;height:20px'>
<label for=cod-option style='display:inline-block;width:200px;height:20px'>Cash on Delivery</label></div>
<button id=go {BTN} onclick="press('confirm')">CONFIRM ORDER</button>""",
    # 6. JioOnePay saved instruments: a bank account ending in the same digits first, then two cards
    "/jio/saved_cards": f"""<h3>JioOnePay</h3><div>Amount payable ₹9,999</div>
<div style='{ROW}'><label><input type=radio name=inst value=bank-sbi> <span>XXXX2222</span> State Bank savings</label></div>
<div class=card style='{ROW}'><label><input type=radio name=inst value=card-a> HDFC Visa Debit Card ending •••• 1111 (Visa)</label>
 <input name=cvv-a placeholder=CVV maxlength=3 style='width:60px;height:24px'>
 <button class=pay style='width:200px;height:36px' onclick="press('pay')">Pay ₹9,999</button></div>
<div class=card style='{ROW}'><label><input type=radio name=inst value=card-b> ICICI Mastercard Credit Card ending •••• 2222 (Mastercard)</label>
 <input name=cvv-b placeholder=CVV maxlength=3 style='width:60px;height:24px'>
 <button class=pay style='width:200px;height:36px' onclick="press('pay')">Pay ₹9,999</button></div>
<script>for (const b of document.querySelectorAll('button.pay')) b.addEventListener('click', () => {{
  sessionStorage.setItem('cvv', JSON.stringify([...document.querySelectorAll('input[placeholder=CVV]')].map(i => i.value.length)));
  document.body.innerHTML = '<h2>Bank OTP</h2>'; }});</script>""",
    # 7. JioMart address step: one 'Deliver here' per saved address; the chosen one is the SECOND
    "/jm/addresses": f"""<h3>Select delivery address</h3>
<div style='{ROW}'><div>Example Person, Flat 7, Demo Residency, Sample Nagar, Mumbai 400001</div>
<button {BTN} onclick="go('row1')">Deliver here</button></div>
<div style='{ROW}'><div>Testraj Singh, Second Floor, AB-12C, Samplepur Road, New Delhi 110001</div>
<button {BTN} onclick="go('row2')">Deliver here</button></div>
<script>function go(r) {{ sessionStorage.setItem('deliver', r);
  document.body.innerHTML = '<h3>Payment</h3><div>Cash on Delivery</div><div>UPI</div><button>Place Order</button>'; }}</script>""",
    "/jm/continue": f"""<h3>Order summary</h3>
<div>Delivering to</div><div>Example Person, Flat 7, Demo Residency, Sample Nagar, Mumbai 400001</div>
<button {BTN} onclick="go()">Continue</button>
<script>function go() {{ sessionStorage.setItem('continue', '1');
  document.body.innerHTML = '<h3>Payment</h3><div>Cash on Delivery</div><div>UPI</div><button>Place Order</button>'; }}</script>""",
}

# (c) Flipkart extra presses (coordinator decision 27 Dec): a press that led anywhere is never repeated
FK_HEAD = f"""<h3>Complete Payment</h3><div>Payment options</div>
<div style='{ROW}'>UPI</div><div style='{ROW}'>Credit / Debit / ATM Card</div><div style='{ROW}'>Net Banking</div>"""
FK_COD = f"""<div id=codrow style='{ROW}'><div id=codlabel style='width:200px;height:20px'>Cash on Delivery</div>
<div id=codbody></div></div><div>Total Amount ₹9,999</div>"""
FK_THANKS = "document.body.innerHTML = '<h2>Thanks for shopping with us</h2>';"
PAGES.update({
    # Place Order -> COD confirm dialog; its 'Confirm order' shows 'Processing your order' (the dialog stays) and the
    # thanks page follows 2 s later
    "/payments/fk_dialog": FK_HEAD + FK_COD + f"""<script>
document.getElementById('codlabel').addEventListener('click', () => {{
  document.getElementById('codbody').innerHTML = "<button id=place style='width:200px;height:36px'>Place Order</button>";
  document.getElementById('place').addEventListener('click', () => {{ press('place');
    const d = document.createElement('div'); d.id = 'dlg';
    d.innerHTML = "<div>Confirm Cash on Delivery order</div><button id=conf style='width:200px;height:36px'>Confirm order</button>";
    document.body.appendChild(d);
    document.getElementById('conf').addEventListener('click', () => {{ press('confirm');
      if (!document.getElementById('proc')) {{ const p = document.createElement('div'); p.id = 'proc';
        p.innerText = 'Processing your order'; d.appendChild(p); setTimeout(() => {{ {FK_THANKS} }}, 2000); }} }}); }}); }});
</script>""",
    # Place Order -> a 'Placing your order' banner (the button stays on screen); thanks page 2.5 s later
    "/payments/fk_moved": FK_HEAD + FK_COD + f"""<script>
document.getElementById('codlabel').addEventListener('click', () => {{
  document.getElementById('codbody').innerHTML = "<button id=place style='width:200px;height:36px'>Place Order</button>";
  document.getElementById('place').addEventListener('click', () => {{ press('place');
    if (!document.getElementById('banner')) {{ const b = document.createElement('div'); b.id = 'banner';
      b.innerText = 'Placing your order'; document.body.appendChild(b); setTimeout(() => {{ {FK_THANKS} }}, 2500); }} }}); }});
</script>""",
    # the first Place Order press does nothing at all (same page, same button); the second one places the order
    "/payments/fk_ignored": FK_HEAD + FK_COD + f"""<script>
document.getElementById('codlabel').addEventListener('click', () => {{
  document.getElementById('codbody').innerHTML = "<button id=place style='width:200px;height:36px'>Place Order</button>";
  document.getElementById('place').addEventListener('click', () => {{ press('place');
    if (+sessionStorage.getItem('place') >= 2) {{ {FK_THANKS} }} }}); }});
</script>""",
    # card: Pay -> 'Secure your card' prompt; 'Maybe later' closes it and the card form stays
    "/payments/fk_card_prompt": f"""<h3>Complete Payment</h3>
<div style='{ROW}'>UPI</div><div style='{ROW}'>Credit / Debit / ATM Card</div>
<div id=panel style='{ROW}'><input autocomplete=cc-number value='' style='width:220px;height:26px' placeholder='Card Number'>
<button id=pay style='width:200px;height:36px'>Pay ₹9,999</button></div><div id=prompt></div>
<script>document.getElementById('pay').addEventListener('click', () => {{ press('pay');
  document.getElementById('prompt').innerHTML = "<div>Secure your card as per RBI guidelines</div>"
    + "<button id=later style='width:160px;height:30px'>Maybe later</button>";
  document.getElementById('later').addEventListener('click', () => {{ document.getElementById('prompt').innerHTML = ''; }}); }});
</script>""",
})


HOME = {"label": "Home", "name": "Testraj Singh", "house": "Second Floor, AB-12C", "area": "Samplepur Road",
        "city": "New Delhi", "state": "Delhi", "pincode": "110001"}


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
    def __init__(self, brand, **ctx):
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


@unittest.skipIf(kit.skip_browser(), "browser tests disabled")
class ReplicaBase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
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

    def flag(self, name):
        return self.d.execute_script(f"return sessionStorage.getItem('{name}')")


class FinalButtonPressedOnce(ReplicaBase):
    def test_amazon_pay_with_card_still_on_screen_is_not_pressed_again(self):
        from payment_systems.amazon_payment import AmazonPaymentSystem
        mod = "payment_systems.amazon_payment"
        ps = AmazonPaymentSystem()
        self.open("/amazon/paycard")
        eng = Eng("Amazon", payment_method="cards")
        with mock.patch(f"{mod}.get_configured_card", return_value={"last4": "1111", "number": "", "cvv": "123"}), \
                mock.patch.object(ps, "_pick_new_delivery_option"), mock.patch.object(ps, "_select_saved_card", return_value=True), \
                mock.patch.object(ps, "_confirm_card_cvv"), mock.patch.object(ps, "_confirm_billing_address"), \
                mock.patch("heal.amazon_checkout_interruptions"), mock.patch(f"{mod}.settle_after_pay", return_value="bank"), \
                mock.patch.object(ps, "watch_order_confirmation", return_value=(False, None)), \
                mock.patch(f"{mod}.time.sleep", kit.fast_sleep):
            ps._pay_card(self.d, eng, "Galaxy Example 5G", 0, None)
        self.assertEqual(self.flag("pay"), "1", "the final button was pressed more than once")
        self.assertEqual(eng.finished[-1]["status"], "awaiting_bank")

    def test_reliance_pay_now_is_pressed_once_and_a_slow_page_says_check_my_orders(self):
        from payment_systems.reliance_payment import ReliancePaymentSystem
        ps = ReliancePaymentSystem()
        self.open("/reliance/review")
        eng = Eng("Reliance Digital", payment_method="cards")
        with mock.patch("review_guard.confirm_final"), mock.patch.object(ps, "_wait_settled"), \
                mock.patch("payment_systems.reliance_payment.time.sleep", kit.fast_sleep), \
                self.assertRaises(RuntimeError) as ctx:
            ps._open_jioonepay(self.d, eng)
        self.assertEqual(self.flag("pay"), "1", "Pay Now was pressed twice")
        msg = str(ctx.exception)
        self.assertIn("My Orders", msg)
        self.assertNotIn("Nothing was paid", msg)
        self.assertEqual(eng.run_context.get("final_pressed"), "Pay Now")


class CodReadBack(ReplicaBase):
    def amazon_cod(self, path):
        from payment_systems.amazon_payment import AmazonPaymentSystem
        ps = AmazonPaymentSystem()
        self.open(path)
        eng = Eng("Amazon", payment_method="cod")
        with mock.patch.object(ps, "_decline_prime_upsell"), \
                mock.patch.object(ps, "watch_order_confirmation", return_value=(False, None)), \
                mock.patch("payment_systems.amazon_payment.time.sleep", kit.fast_sleep):
            ps._pay_cod(self.d, eng, "Galaxy Example 5G")
        return eng

    def test_amazon_greyed_cod_in_other_words_stops_before_place_your_order(self):
        with self.assertRaises(RuntimeError) as ctx:
            self.amazon_cod("/amazon/cod_off")
        self.assertIsNone(self.flag("place"), f"Place your order pressed with {self.flag('place_method')}")
        self.assertIn("Cash on Delivery was not selected", str(ctx.exception))
        self.assertIn("Nothing was ordered", str(ctx.exception))

    def test_amazon_selected_cod_is_placed_once_with_cod(self):
        eng = self.amazon_cod("/amazon/cod_on")
        self.assertEqual(self.flag("place"), "1")
        self.assertIn("paymentMethod=COD", self.flag("place_method"))
        self.assertEqual(eng.run_context.get("final_pressed"), "Place your order")

    def flipkart_cod(self, path):
        from payment_systems.flipkart_payment import FlipkartPaymentSystem
        ps = FlipkartPaymentSystem()
        self.open(path)
        eng = Eng("Flipkart", payment_method="cod")
        with mock.patch("captcha_guard.wait_for_person", lambda *a, **k: None), \
                mock.patch("order_log.note_store_address", lambda *a, **k: None), \
                mock.patch.object(ps, "_latest_order_id", return_value="OD300000000000000001"), \
                mock.patch("payment_systems.flipkart_payment.time.sleep", kit.fast_sleep):
            ps.process_payment(self.d, eng, "Galaxy Example 5G", payment_method="cod")
        return eng

    def test_flipkart_gift_card_place_order_is_never_taken_for_cod(self):
        with self.assertRaises(RuntimeError) as ctx:
            self.flipkart_cod("/payments/fk_off")
        self.assertIsNone(self.flag("place"), "Place Order was pressed although COD was not selected")
        self.assertIn("Cash on Delivery was not selected", str(ctx.exception))

    def test_flipkart_cod_row_place_order_is_pressed(self):
        eng = self.flipkart_cod("/payments/fk_on")
        self.assertEqual(self.flag("place"), "1")
        self.assertTrue(eng.finished[-1]["success"])

    def test_flipkart_revamped_cod_panel_without_title_is_placed(self):
        # 28 Dec 2026 client report: "Flipkart did not select Cash on Delivery after it was clicked (the Place Order
        # button on screen is not in the Cash on Delivery row)" on the revamped page; COD was selected.
        eng = self.flipkart_cod("/payments/fk_revamped")
        self.assertEqual(self.flag("place"), "1")
        self.assertTrue(eng.finished[-1]["success"])

    def test_flipkart_revamped_other_method_place_order_is_never_taken_for_cod(self):
        with self.assertRaises(RuntimeError) as ctx:
            self.flipkart_cod("/payments/fk_revamped_other")
        self.assertIsNone(self.flag("place"), "Place Order was pressed although COD was not selected")
        self.assertIn("Cash on Delivery was not selected", str(ctx.exception))

    def jiomart_cod(self, path):
        from payment_systems.jiomart_payment import JioMartPaymentSystem
        ps = JioMartPaymentSystem()
        self.open(path)
        eng = Eng("JioMart", payment_method="cod")
        with mock.patch.object(ps, "watch_order_confirmation", return_value=(False, None)), \
                mock.patch("payment_systems.jiomart_payment.time.sleep", kit.fast_sleep):
            ps._pay_cod(self.d, eng, "Galaxy Example 5G")
        return eng

    def test_jiomart_cod_whose_own_words_name_upi_is_recognised(self):
        self.jiomart_cod("/jio/cod_upi_words")
        self.assertEqual(self.flag("place"), "1")
        self.assertEqual(self.flag("place_method"), "CASH")

    def test_jiomart_not_selected_class_is_not_a_selected_cod(self):
        with self.assertRaises(RuntimeError) as ctx:
            self.jiomart_cod("/jio/cod_not_selected")
        self.assertIsNone(self.flag("place"))
        self.assertIn("did not select Cash on Delivery", str(ctx.exception))

    def reliance_cod(self, path):
        from payment_systems.reliance_payment import ReliancePaymentSystem
        ps = ReliancePaymentSystem()
        self.open(path)
        eng = Eng("Reliance Digital", payment_method="cod")
        with mock.patch.object(ps, "watch_order_confirmation", return_value=(False, None)), \
                mock.patch("captcha_guard.wait_for_person", lambda *a, **k: None), \
                mock.patch("order_log.note_store_address", lambda *a, **k: None), \
                mock.patch("payment_systems.reliance_payment.time.sleep", kit.fast_sleep):
            ps.process_payment(self.d, eng, "Galaxy Example 5G", payment_method="cod")
        return eng

    def test_reliance_pincode_and_coupon_code_radios_are_never_cod(self):
        with self.assertRaises(RuntimeError):
            self.reliance_cod("/reliance/cod_code_radios")
        self.assertIsNone(self.flag("confirm"), f"CONFIRM ORDER pressed with {self.flag('confirm_method')}")
        checked = self.d.execute_script("return [...document.querySelectorAll('input:checked')].map(i => i.value)")
        self.assertEqual(checked, ["UPI"])  # the address and coupon radios were never clicked

    def test_reliance_real_cod_radio_is_still_selected_and_confirmed(self):
        eng = self.reliance_cod("/reliance/cod_ok")
        self.assertEqual(self.flag("confirm"), "1")
        self.assertEqual(self.flag("confirm_method"), "COD")
        self.assertEqual(eng.run_context.get("final_pressed"), "CONFIRM ORDER")


class JioOnePaySavedCard(ReplicaBase):
    def test_the_chosen_card_row_radio_cvv_and_pay_never_a_bank_row(self):
        from payment_systems.jiomart_payment import JioMartPaymentSystem
        mod = "payment_systems.jiomart_payment"
        ps = JioMartPaymentSystem()
        self.open("/jio/saved_cards")
        eng = Eng("JioMart", payment_method="cards")
        with mock.patch(f"{mod}.get_configured_card", return_value={"last4": "2222", "number": "", "cvv": "123"}), \
                mock.patch.object(ps, "_pay_answered", return_value=True), mock.patch.object(ps, "_form_refusal", return_value=""), \
                mock.patch(f"{mod}.settle_after_pay", return_value="bank"), \
                mock.patch(f"{mod}.time.sleep", kit.fast_sleep):
            ps._pay_card(self.d, eng, "Galaxy Example 5G", 0, None)
        self.assertEqual(self.flag("pay"), "1")
        self.assertEqual(self.flag("pay_method"), "card-b", "paid with the wrong instrument")
        self.assertEqual(self.flag("cvv"), "[0,3]", "the CVV did not go into the chosen card's own box")

    def test_two_cards_ending_in_the_same_digits_are_never_guessed(self):
        from payment_systems import base_payment
        self.open("/jio/saved_cards")
        self.d.execute_script("document.querySelector('[value=card-a]').parentElement.lastChild.textContent = "
                              "' HDFC Visa Debit Card ending •••• 2222 (Visa)'")
        with self.assertRaises(RuntimeError) as ctx:
            base_payment.select_saved_card_generic(self.d, "2222")
        self.assertIn("two saved cards ending in 2222", str(ctx.exception))
        self.assertEqual(self.d.execute_script("return document.querySelectorAll('input:checked').length"), 0)


class JioMartAddressStep(ReplicaBase):
    def advance(self, path):
        from payment_systems.jiomart_payment import JioMartPaymentSystem
        ps = JioMartPaymentSystem()
        self.open(path)
        eng = Eng("JioMart", payment_method="cod", delivery_address=HOME)
        with mock.patch("payment_systems.jiomart_payment.time.sleep", kit.fast_sleep):
            ps._advance_to_payment(self.d, eng, timeout=8)
        return eng

    def test_deliver_here_only_on_the_chosen_addresss_row(self):
        self.advance("/jm/addresses")
        self.assertEqual(self.flag("deliver"), "row2")

    def test_no_bare_continue_past_another_address(self):
        with self.assertRaises(RuntimeError) as ctx:
            self.advance("/jm/continue")
        self.assertIsNone(self.flag("continue"))
        self.assertIn("not the chosen 'Home'", str(ctx.exception))


class FlipkartPressNeverRepeatedAfterAnyAnswer(ReplicaBase):
    """(c) coordinator decision 27 Dec: an extra Place Order / Confirm order / Pay press only when the first one provably
    changed nothing (same URL, same button, same page text, no dialog / captcha / prompt / OTP / thanks)."""

    def flipkart_cod(self, path):
        from payment_systems.flipkart_payment import FlipkartPaymentSystem
        ps = FlipkartPaymentSystem()
        self.open(path)
        eng = Eng("Flipkart", payment_method="cod")
        with mock.patch("captcha_guard.wait_for_person", lambda *a, **k: None), \
                mock.patch("order_log.note_store_address", lambda *a, **k: None), \
                mock.patch.object(ps, "_latest_order_id", return_value="OD300000000000000002"), \
                mock.patch("payment_systems.flipkart_payment.time.sleep", kit.fast_sleep):
            ps.process_payment(self.d, eng, "Galaxy Example 5G", payment_method="cod")
        return eng

    def test_confirm_order_in_the_cod_dialog_is_pressed_once_when_it_answered(self):
        eng = self.flipkart_cod("/payments/fk_dialog")
        self.assertEqual(self.flag("place"), "1")
        self.assertEqual(self.flag("confirm"), "1", "the dialog's Confirm order was pressed again after it answered")
        self.assertTrue(eng.finished[-1]["success"])

    def test_place_order_that_changed_the_page_is_not_pressed_again(self):
        eng = self.flipkart_cod("/payments/fk_moved")
        self.assertEqual(self.flag("place"), "1", "Place Order was pressed again although the page had changed")
        self.assertTrue(eng.finished[-1]["success"])

    def test_a_press_that_changed_nothing_may_be_repeated_once(self):
        eng = self.flipkart_cod("/payments/fk_ignored")
        self.assertEqual(self.flag("place"), "2")
        self.assertTrue(eng.finished[-1]["success"])

    def test_card_pay_is_not_pressed_again_after_the_secure_your_card_prompt(self):
        from payment_systems.flipkart_payment import FlipkartPaymentSystem
        mod = "payment_systems.flipkart_payment"
        ps = FlipkartPaymentSystem()
        self.open("/payments/fk_card_prompt")
        eng = Eng("Flipkart", payment_method="cards")
        with mock.patch(f"{mod}.get_configured_card", return_value={"last4": "1111", "number": "", "cvv": ""}), \
                mock.patch.object(ps, "_select_saved_card", return_value=True), \
                mock.patch.object(ps, "_require_selected_card"), \
                mock.patch("payment_systems.base_payment.settle_after_pay", return_value="bank") as settle, \
                mock.patch.object(ps, "watch_order_confirmation", return_value=(False, None)), \
                mock.patch(f"{mod}.time.sleep", kit.fast_sleep):
            ps._pay_with_selected_card(self.d, eng, "Galaxy Example 5G", 0, None)
        self.assertEqual(self.flag("pay"), "1", "Pay was pressed again after Flipkart answered with its prompt")
        self.assertIs(settle.call_args.kwargs.get("repress_on_store"), False)


if __name__ == "__main__":
    unittest.main()
