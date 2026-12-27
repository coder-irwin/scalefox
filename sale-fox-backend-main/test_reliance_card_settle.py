"""Reliance Digital card step on JioOnePay (17 Dec 2026, live profile 6, card 1111: Pay Now -> payments.jio.com/JioOnePay
-> card typed -> 'Pay ₹1,099' -> jiopay.co.in authRedirect -> IndusInd ACS OTP page). Same ending as Flipkart/Amazon:
save-card prompt declined, settle_after_pay, honest bounce, 'awaiting_bank' for the dashboard OTP step; the
order-status return page (success=true / false) is read. Replica pages in headless Chrome, written inside logs/."""
import os, shutil, sys, tempfile, threading, time, unittest
from pathlib import Path
from unittest import mock
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE)); sys.path.insert(0, str(HERE / "automation"))
import tests_support  # noqa: F401,E402

_real_sleep = time.sleep

GATEWAY = """<!doctype html><meta charset=utf-8><title>JioOnePay</title><body>
<h3>Credit/Debit/ATM Card</h3>
<button style="width:200px;height:36px" onclick="document.getElementById('cardform').style.display='block'">Add new card</button>
<button style="width:200px;height:36px">Proceed</button>
<div id=cardform style="display:none">
 <input name=cardNumber placeholder="Card Number" style="width:220px;height:30px">
 <input name=expiry placeholder="MM/YY" style="width:120px;height:30px">
 <input name=cvv placeholder="CVV" style="width:80px;height:30px">
 <input name=cardName placeholder="Name on card" style="width:220px;height:30px">
 <button id=pay style="width:220px;height:40px" onclick="pay()">Pay ₹1,099</button>
</div>
<h3>Net Banking</h3><button style="width:120px;height:30px">Axis Bank</button><button style="width:150px;height:36px" onclick="window.nb=1">Pay ₹1,099</button>
<div id=msg></div>
<script>
const MODE = '%(mode)s';
window.pays = 0;
function pay() {
  window.pays += 1;
  window.card = document.querySelector('[name=cardNumber]').value;
  if (MODE === 'bank') location.href = 'acs.html';
  if (MODE === 'prompt') {
    if (!window.declined) { document.getElementById('msg').innerHTML = '<div style="width:400px;height:80px"><p>Save this card as per RBI guidelines?</p>'
      + '<button style="width:120px;height:30px" onclick="window.declined=1;this.parentElement.remove()">Not now</button>'
      + '<button style="width:120px;height:30px" onclick="window.saved=1">Save card</button></div>'; return; }
    location.href = 'acs.html';
  }
  if (MODE === 'lateprompt') {
    if (!window.declined) { setTimeout(() => { document.getElementById('msg').innerHTML = '<div style="width:400px;height:80px"><p>Secure your card as per RBI guidelines</p>'
      + '<button style="width:120px;height:30px" onclick="window.declined=1;this.parentElement.remove()">Maybe later</button>'
      + '<button style="width:160px;height:30px" onclick="window.saved=1">Yes, secure my card</button></div>'; }, 1500); return; }
    location.href = 'acs.html';
  }
  if (MODE === 'bounce') document.getElementById('msg').innerHTML = '<p>Payment failed. Your bank declined the transaction. Please try another payment method.</p>';
  if (MODE === 'paid') location.href = 'order-status.html?success=true&status=complete&order_id=FY6B18543401ECF970C8';
  if (MODE === 'failed') location.href = 'order-status.html?success=false&status=failed&order_id=FY6B18543401ECF970C8';
}
</script>"""
ACS = """<!doctype html><meta charset=utf-8><body><h1>ID Check</h1><p>Enter OTP sent to your registered mobile number</p>
<input id=authValue type=password placeholder="Enter OTP" maxlength=6 style="width:200px;height:30px">
<button style="width:200px;height:40px">Confirm &amp; Pay</button>"""
STATUS = """<!doctype html><meta charset=utf-8><body><p id=t></p><script>document.getElementById('t').innerText =
  /success=true/.test(location.search) ? 'Thank you! Your order is confirmed' : 'Oops! Payment failed';</script>"""

CARD = {"number": "5555555555554444", "expiry": "12/30", "cvv": "123", "name": "Test Holder"}


class _Engine:
    brand = "Reliance Digital"
    final_approved = True

    def __init__(self):
        self.logs, self.finished = [], None
        self.lock = threading.Lock()
        self.state = {}
        self.run_context = {"account": 6}

    def log(self, m, level="INFO"):
        self.logs.append((level, m))

    def raise_if_cancelled(self):
        pass

    def finish_flow(self, **kw):
        self.finished = kw


@unittest.skipIf(os.environ.get("SKIP_BROWSER_TESTS"), "browser tests disabled")
class RelianceCardSettleTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from selenium import webdriver
        o = webdriver.ChromeOptions(); o.add_argument("--headless=new"); o.add_argument("--window-size=1400,1000")
        cls.d = webdriver.Chrome(options=o)
        (HERE / "logs").mkdir(exist_ok=True)
        cls.dir = Path(tempfile.mkdtemp(prefix="reliance_card_", dir=HERE / "logs"))
        (cls.dir / "acs.html").write_text(ACS, encoding="utf-8")
        (cls.dir / "order-status.html").write_text(STATUS, encoding="utf-8")

    @classmethod
    def tearDownClass(cls):
        cls.d.quit()
        shutil.rmtree(cls.dir, ignore_errors=True)

    def _pay(self, mode):
        from payment_systems import reliance_payment as rp
        from payment_systems.jiomart_payment import JioMartPaymentSystem
        f = self.dir / f"jioonepay-{mode}.html"
        f.write_text(GATEWAY % {"mode": mode}, encoding="utf-8")
        self.d.get(f.as_uri())
        system, eng = rp.ReliancePaymentSystem(), _Engine()
        fast = lambda s: _real_sleep(min(s, 0.2))  # noqa: E731
        # file:// pages have no host: '' stands for JioOnePay (the page our Pay is pressed on)
        settle = lambda *a, **k: rp.ReliancePaymentSystem._settle_card(system, *a, rounds=4, step=2.0)  # noqa: E731
        with mock.patch.object(rp.ReliancePaymentSystem, "GATEWAY_HOST", ""), mock.patch.object(rp.time, "sleep", fast), \
                mock.patch.object(system, "_settle_card", settle):
            return system._pay_card(self.d, eng, "boAt Airdopes 148 Gen 2", 0, dict(CARD), JioMartPaymentSystem()), eng

    def test_card_reaches_bank_and_ends_awaiting_bank(self):
        ok, eng = self._pay("bank")
        self.assertTrue(ok)
        self.assertEqual(eng.finished["status"], "awaiting_bank")
        self.assertEqual(eng.finished["card_last4"], "4444")
        self.assertIn("acs.html", self.d.current_url)
        self.assertTrue(any("Submitted the card ending in 4444" in m for _, m in eng.logs))

    def test_save_card_prompt_is_declined_and_pay_pressed_once_more(self):
        ok, eng = self._pay("prompt")
        self.assertEqual(eng.finished["status"], "awaiting_bank")
        self.assertIn("acs.html", self.d.current_url)
        self.assertTrue(any("Declined JioOnePay's save-card prompt" in m for _, m in eng.logs), eng.logs)
        self.assertTrue(any("Pressed JioOnePay's Pay again" in m for _, m in eng.logs), eng.logs)

    def test_late_prompt_declined_by_settle_still_gets_one_more_pay(self):
        ok, eng = self._pay("lateprompt")
        self.assertEqual(eng.finished["status"], "awaiting_bank")
        self.assertIn("acs.html", self.d.current_url)
        # declined by settle_after_pay or by the card step's own check (17 Dec: Pay must get an answer first)
        self.assertTrue(any("Declined the 'save / secure your card' prompt" in m or "Declined JioOnePay's save-card prompt" in m
                            for _, m in eng.logs), eng.logs)
        self.assertTrue(any("Pressed JioOnePay's Pay again" in m for _, m in eng.logs), eng.logs)

    def test_bounce_on_jioonepay_is_reported_not_awaiting_bank(self):
        with self.assertRaises(RuntimeError) as ctx:
            self._pay("bounce")
        self.assertIn("did not open the bank page", str(ctx.exception))
        self.assertIn("Payment failed", str(ctx.exception))
        # the settle step never pressed a second 'Pay ₹…' (card again, or the net-banking row)
        self.assertEqual(self.d.execute_script("return window.pays"), 1)
        self.assertIsNone(self.d.execute_script("return window.nb || null"))

    def test_paid_return_page_confirms_with_order_id(self):
        ok, eng = self._pay("paid")
        self.assertIsNone(eng.finished["status"])
        self.assertTrue(eng.finished["success"])
        self.assertIn("FY6B18543401ECF970C8", eng.finished["reason"])

    def test_failed_return_page_is_not_paid(self):
        with self.assertRaises(RuntimeError) as ctx:
            self._pay("failed")
        self.assertIn("success=false", str(ctx.exception))


SAVED = """<!doctype html><meta charset=utf-8><title>JioOnePay</title><body>
<h3>Net Banking</h3><button style="width:120px;height:30px">Axis Bank</button>
<button style="width:150px;height:36px" onclick="window.nb=1">Pay ₹1,099</button>
<h3>Saved cards</h3><label style="display:block;width:300px;height:30px"><input type=radio name=c> Mastercard •••• 4444</label>
<input name=cvv placeholder="CVV" maxlength=3 style="width:80px;height:30px">
<button style="width:150px;height:36px" onclick="window.card=document.querySelector('[name=cvv]').value; location.href='acs.html'">Pay ₹1,099</button>"""


@unittest.skipIf(os.environ.get("SKIP_BROWSER_TESTS"), "browser tests disabled")
class RelianceSavedCardTests(RelianceCardSettleTests):
    """A card saved on JioOnePay: chosen by its last 4 digits, CVV typed, and the Pay AFTER it pressed (never the
    net-banking row's 'Pay ₹…' that comes first on the page)."""
    test_card_reaches_bank_and_ends_awaiting_bank = test_save_card_prompt_is_declined_and_pay_pressed_once_more = None
    test_bounce_on_jioonepay_is_reported_not_awaiting_bank = test_paid_return_page_confirms_with_order_id = None
    test_failed_return_page_is_not_paid = test_late_prompt_declined_by_settle_still_gets_one_more_pay = None

    def test_saved_card_pay_follows_the_card(self):
        from payment_systems import reliance_payment as rp
        from payment_systems.jiomart_payment import JioMartPaymentSystem
        f = self.dir / "jioonepay-saved.html"
        f.write_text(SAVED, encoding="utf-8")
        self.d.get(f.as_uri())
        system, eng = rp.ReliancePaymentSystem(), _Engine()
        fast = lambda s: _real_sleep(min(s, 0.2))  # noqa: E731
        settle = lambda *a, **k: rp.ReliancePaymentSystem._settle_card(system, *a, rounds=4, step=2.0)  # noqa: E731
        with mock.patch.object(rp.ReliancePaymentSystem, "GATEWAY_HOST", ""), mock.patch.object(rp.time, "sleep", fast), \
                mock.patch.object(system, "_settle_card", settle):
            system._pay_card(self.d, eng, "boAt", 0, {"last4": "4444", "cvv": "123"}, JioMartPaymentSystem())
        self.assertEqual(eng.finished["status"], "awaiting_bank")
        self.assertIn("acs.html", self.d.current_url)
        self.assertTrue(any("Chose the saved JioOnePay card ending in 4444" in m for _, m in eng.logs), eng.logs)


class OrderStatusUrlTests(unittest.TestCase):
    def test_parse(self):
        from payment_systems.reliance_payment import order_status_from_url as f
        self.assertEqual(f("https://www.reliancedigital.in/cart/order-status?success=true&status=complete&order_id=FY6B18543401ECF970C8"),
                         ("paid", "FY6B18543401ECF970C8"))
        self.assertEqual(f("https://www.reliancedigital.in/cart/order-status?status=failed&success=false&order_id=AB12345678"),
                         ("failed", "AB12345678"))
        self.assertEqual(f("https://www.reliancedigital.in/cart/order-review"), ("", ""))
        self.assertEqual(f("https://payments.jio.com/JioOnePay/?success=true"), ("", ""))  # not the return page


if __name__ == "__main__":
    unittest.main()
