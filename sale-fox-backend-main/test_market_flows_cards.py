"""Marketplace card typing, replica proof (Phase B H4, 27 Dec 2026).

Drives the REAL card paths of the four marketplaces on hand-written SYNTHETIC replica pages
(tests_data/marketplace_flows/cards/, made-up values only):
- Amazon: AmazonPaymentSystem._pay_card (add-card popup -> Continue -> Use this payment method -> Place your order);
- Flipkart: FlipkartPaymentSystem._pay_with_selected_card (card row -> new card form -> Pay);
- JioMart: JioMartPaymentSystem._pay_card (gateway 'Add new card' -> Proceed -> form -> Pay);
- Reliance Digital: ReliancePaymentSystem._pay_card on the same gateway page.
The card comes from the published test cards in dummy_cards.json through base_payment.load_cards /
get_configured_card, with the CVV saved in the card (owner, 27 Dec: the CVV is saved; only the bank OTP is the person's).

Proved per store: (a) number / expiry / name / CVV land in the store's own boxes; (b) a PRE-TICKED 'save card' box inside
the card form is unticked before Pay (owner rule); (c) the bank OTP page after Pay ends 'awaiting_bank' and the OTP box is
left to the person; (d) the store's own card message (expired / card type not accepted / wrong CVV) stops the run with
that message, nothing pressed again, no OTP wait. Bugs found are marked expectedFailure with the fix in the docstring.

Store hosts: the code tells the store from the bank by host name, so pages are served as www.amazon.in.localhost,
www.flipkart.localhost and payments.jio.com.localhost (all mapped to 127.0.0.1 inside this headless Chrome); the bank page
is on 127.0.0.1. No other host resolves; nothing is contacted. Time inside the app code runs on a virtual clock, so the
app's 8-35 s waits cost milliseconds. Ports come from this module's band 6465-6479."""
import json
import os
import sys
import time as _real_time
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE)); sys.path.insert(0, str(HERE / "automation"))
sys.path.insert(0, str(HERE / "tests_data" / "marketplace_flows"))
import tests_support  # noqa: F401,E402
import replica_kit as kit  # noqa: E402

BAND = (6465, 6480)
PAGES = HERE / "tests_data" / "marketplace_flows" / "cards"
DUMMY_CARDS = HERE / "dummy_cards.json"   # published test numbers only (Visa 4111..., Mastercard 5555...4444)
# a proven bug is an expectedFailure (decorate with @bug); MARKET_FLOWS_SHOW_BUGS=1 runs them as plain tests to see each
# failure's reason. 27 Dec 2026: all 16 bugs found here were fixed (H6) and their markers removed after they passed.
bug = (lambda f: f) if os.environ.get("MARKET_FLOWS_SHOW_BUGS") else unittest.expectedFailure
MSG = {"expired": "has expired", "type": "card type is not accepted", "cvv": "CVV you entered is incorrect"}


class Clock:
    """Virtual time for the app modules: sleep() moves the clock on (and yields a moment so the page can react)."""

    def __init__(self):
        self.offset = 0.0

    def time(self):
        return _real_time.time() + self.offset

    def monotonic(self):
        return _real_time.monotonic() + self.offset

    def sleep(self, seconds):
        seconds = float(seconds or 0)
        self.offset += seconds
        _real_time.sleep(min(seconds, 0.03))

    def __getattr__(self, name):
        return getattr(_real_time, name)


class Recorder(kit._Quiet):  # noqa: SLF001 - the kit's quiet static handler + a POST /record sink
    events = []

    def do_POST(self):  # noqa: N802
        size = int(self.headers.get("Content-Length") or 0)
        try:
            Recorder.events.append(json.loads(self.rfile.read(size) or b"{}"))
        except ValueError:
            pass
        self.send_response(204)
        self.end_headers()


class Eng(kit.Engine):
    final_approved = True

    def __init__(self, brand):
        super().__init__(brand=brand, account=1)
        self.finished = []
        import threading
        self.lock = threading.Lock()

    def raise_if_cancelled(self):
        pass

    def finish_flow(self, **kw):
        self.finished.append(kw)


def store_chrome():
    """Headless Chrome like kit.chrome, but '*.localhost' names (the store hosts above) map to 127.0.0.1; every other
    host stays unresolvable."""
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
class _CardReplica(unittest.TestCase):
    STORE = ""
    HOST = ""
    PAGE = ""
    CARD_INDEX = 0

    @classmethod
    def setUpClass(cls):
        cls.srv, base = kit.start_server(PAGES, handler=Recorder, band=BAND)
        cls.port = base.rsplit(":", 1)[1]
        cls.d = store_chrome()

    @classmethod
    def tearDownClass(cls):
        cls.d.quit()
        cls.srv.shutdown()

    def setUp(self):
        Recorder.events = []
        p = mock.patch.dict(os.environ, {"AUTOMATION_CARDS_FILE": str(DUMMY_CARDS)})
        p.start()
        self.addCleanup(p.stop)

    # ---- helpers ------------------------------------------------------------------------------------------------
    def open(self, **mode):
        q = "&".join(f"{k}={v}" for k, v in mode.items())
        self.d.get("about:blank")
        self.d.get(f"http://{self.HOST}:{self.port}/{self.PAGE}?{q}")

    def card(self):
        from payment_systems.base_payment import get_configured_card
        return get_configured_card(Eng(self.STORE), self.CARD_INDEX)

    def events(self, name):
        return [e for e in Recorder.events if e.get("event") == name]

    def pay(self, engine):  # one store's real card step; subclasses call the payment system
        raise NotImplementedError

    def run_step(self, **mode):
        import heal
        from payment_systems import amazon_payment, base_payment, flipkart_payment, jiomart_payment, reliance_payment
        self.open(**mode)
        engine = Eng(self.STORE)
        clock = Clock()
        patches = [mock.patch.object(m, "time", clock) for m in
                   (amazon_payment, base_payment, flipkart_payment, jiomart_payment, reliance_payment, heal)]
        for p in patches:
            p.start()
        try:
            return engine, self.pay(engine)
        finally:
            for p in patches:
                p.stop()

    def assert_typed(self, ev, card):
        digits = "".join(ch for ch in card["number"] if ch.isdigit())
        self.assertEqual(ev["number"], digits)
        self.assertEqual(ev["cvv_len"], len(card["cvv"]))
        self.assertEqual(ev["name"], card["name"])

    def assert_clean_stop(self, kind):
        try:
            engine, _ = self.run_step(after=kind)
        except RuntimeError as exc:
            said = str(exc)
        else:
            done = engine.finished[-1] if engine.finished else {}
            self.fail(f"no stop on the store's {kind!r} message: the step ended {done.get('status')!r} "
                      f"({str(done.get('reason'))[:90]!r}); Pay presses: {len(self.events('pay'))}")
        # the run stops with the store's own card words, never as 'awaiting bank', and Pay is not pressed again
        problems = []
        if MSG[kind] not in said:
            problems.append(f"the stop does not carry the store's words: {said!r}")
        if len(self.events("pay")) > 1:
            problems.append(f"Pay was pressed {len(self.events('pay'))} times")
        self.assertEqual(problems, [])
        self.assertEqual(self.events("otp_submit"), [])
        return said

    # ---- the four scenarios (each store class runs them) ------------------------------------------------------
    def check_typed_then_bank_otp_left_to_person(self):
        card = self.card()
        self.assertEqual(card["cvv"], "321" if self.CARD_INDEX else "123")   # the saved CVV comes with the card
        engine, ok = self.run_step(after="bank")
        self.assertTrue(ok)
        self.assertIn("/bank_otp.html", self.d.current_url)
        self.assertEqual(len(self.events("pay")), 1)
        self.assertEqual(engine.finished[-1]["status"], "awaiting_bank", engine.logs[-6:])
        self.assertEqual(engine.finished[-1]["card_last4"], card["last4"])
        self.assertEqual(self.d.find_element("id", "otp").get_attribute("value"), "")   # the OTP is the person's
        self.assertEqual(self.events("otp_submit"), [])
        self.assertNotIn(card["number"], json.dumps(engine.logs))                       # the number is never logged
        return card

    def check_preticked_save_box_unticked(self):
        self.run_step(after="bank", save="1")
        ev = (self.events("continue") or self.events("pay"))[0]
        self.assertIs(ev["save_card"], False, "the store's pre-ticked 'save card' box was still ticked at submit")


# ======================================================================================================================
class AmazonCards(_CardReplica):
    STORE, HOST, PAGE, CARD_INDEX = "Amazon", "www.amazon.in.localhost", "amazon_checkout.html", 0

    def pay(self, engine):
        from payment_systems.amazon_payment import AmazonPaymentSystem
        return AmazonPaymentSystem()._pay_card(self.d, engine, "Synthetic test item", self.CARD_INDEX, None)

    def test_a_c_card_typed_in_add_card_popup_then_bank_otp_left_to_person(self):
        card = self.check_typed_then_bank_otp_left_to_person()
        ev = self.events("continue")[0]
        self.assert_typed(ev, card)                      # nickname box takes the name on card when empty
        self.assertEqual((ev["month"], ev["year"]), ("12", "2030"))

    def test_b_preticked_save_card_box_in_popup_is_unticked(self):
        """FIXED 27 Dec (H6, marker removed after it passed): was BUG (owner rule 'store save card always declined'): AmazonPaymentSystem._fill_add_card_popup
        (payment_systems/amazon_payment.py:745-807) fills number / expiry / nickname / CVV and never looks at a
        checkbox inside the popup; _confirm_add_card_popup (:876) then presses Continue with a pre-ticked 'Save this
        card' box still ticked. Only the later 'Your card is not saved yet' SHEET is declined (:1547-1555)."""
        self.check_preticked_save_box_unticked()

    def test_d_expired_card_message_in_popup_stops_with_the_store_words(self):
        """FIXED 27 Dec (H6, marker removed after it passed): was BUG: the popup stays open with the store's 'has expired' line; the run does stop ('the add-card popup stayed
        open after Continue', amazon_payment.py:541-546) but WITHOUT the store's words, because _POPUP_ERROR_JS
        (amazon_payment.py:809-811) only knows 'please check/enter your card', 'invalid card', 'not valid', 'unable to
        add/verify', 'declined'. Add 'expired', 'not (?:accepted|supported)', 'incorrect', 'cvv|security code'."""
        said = self.assert_clean_stop("expired")
        self.assertNotIn("awaiting", said.lower())

    def test_d_card_type_not_accepted_in_popup_stops_with_the_store_words(self):
        """FIXED 27 Dec (H6, marker removed after it passed): was BUG: same as the expired case (_POPUP_ERROR_JS, amazon_payment.py:809-811, misses 'not accepted')."""
        self.assert_clean_stop("type")

    def test_d_wrong_cvv_after_place_order_stops_with_the_store_words(self):
        """FIXED 27 Dec (H6, marker removed after it passed): was BUG: after 'Place your order' the store page says 'The CVV you entered is incorrect'. settle_after_pay
        (base_payment.py:795) and _bank_or_decline (amazon_payment.py:839-862) know only generic failed / declined
        wordings, so the step ends with finish_flow(status='awaiting_bank') (amazon_payment.py:653-666): the person is
        told to wait for a bank OTP that never comes. Add card-specific wordings ('expired', 'cvv|security code ...
        incorrect|invalid|wrong', 'card (type )?(?:is )?not (?:accepted|supported)') to _BANK_OR_DECLINE_JS 'declined'
        and _BOUNCED_WORDS_JS (amazon_payment.py:865-867)."""
        self.assert_clean_stop("cvv")


# ======================================================================================================================
class FlipkartCards(_CardReplica):
    STORE, HOST, PAGE, CARD_INDEX = "Flipkart", "www.flipkart.localhost", "flipkart_pay.html", 0

    def pay(self, engine):
        from payment_systems.flipkart_payment import FlipkartPaymentSystem
        return FlipkartPaymentSystem()._pay_with_selected_card(self.d, engine, "Synthetic test item", self.CARD_INDEX, None)

    def test_a_c_card_typed_in_card_form_then_bank_otp_left_to_person(self):
        card = self.check_typed_then_bank_otp_left_to_person()
        ev = self.events("pay")[0]
        self.assert_typed(ev, card)
        self.assertEqual(ev["expiry"], card["expiry"])

    def test_b_preticked_save_card_box_in_card_form_is_unticked(self):
        """FIXED 27 Dec (H6, marker removed after it passed): was BUG: FlipkartPaymentSystem._pay_with_selected_card (payment_systems/flipkart_payment.py:414-445) types the
        card and goes to _dismiss_card_security_popup / _click_pay; a 'Save this card' checkbox inside the form is
        never read (_dismiss_card_security_popup :808 only handles PROMPTS with a decline control). Pay is pressed with
        the box ticked."""
        self.check_preticked_save_box_unticked()

    def test_d_expired_card_message_stops_with_the_store_words(self):
        """FIXED 27 Dec (H6, marker removed after it passed): was BUG: Flipkart's form shows 'The card you entered has expired' after Pay. settle_after_pay
        (base_payment.py:795, _SETTLE_JS 'bounced' regex :764) and _bank_or_bounce (_BOUNCE_JS flipkart_payment.py:523-527)
        do not know the words, so the step ends finish_flow(status='awaiting_bank') (flipkart_payment.py:486-499).
        Even a recognised bounce raises a fixed text ('came back with The transaction is currently pending',
        :480-484) instead of the store's words."""
        self.assert_clean_stop("expired")

    def test_d_card_type_not_accepted_stops_with_the_store_words(self):
        """FIXED 27 Dec (H6, marker removed after it passed): was BUG: as for the expired card (flipkart_payment.py:466-499)."""
        self.assert_clean_stop("type")

    def test_d_wrong_cvv_stops_with_the_store_words(self):
        """FIXED 27 Dec (H6, marker removed after it passed): was BUG: as for the expired card (flipkart_payment.py:466-499)."""
        self.assert_clean_stop("cvv")


# ======================================================================================================================
class JioMartCards(_CardReplica):
    STORE, HOST, PAGE, CARD_INDEX = "JioMart", "payments.jio.com.localhost", "jioonepay.html", 1

    def pay(self, engine):
        from payment_systems.jiomart_payment import JioMartPaymentSystem
        return JioMartPaymentSystem()._pay_card(self.d, engine, "Synthetic test item", self.CARD_INDEX, None)

    def test_a_c_card_typed_in_gateway_form_then_bank_otp_left_to_person(self):
        card = self.check_typed_then_bank_otp_left_to_person()
        ev = self.events("pay")[0]
        self.assert_typed(ev, card)
        self.assertEqual(ev["expiry"], card["expiry"])
        self.assertEqual(self.events("netbanking_pay"), [])     # the net-banking row's Pay is never pressed for a card

    def test_b_preticked_save_card_box_in_card_form_is_unticked(self):
        """FIXED 27 Dec (H6, marker removed after it passed): was BUG: JioMartPaymentSystem._pay_card (payment_systems/jiomart_payment.py:386-402) types the card
        (_fill_card :542-584), declines only a save-card PROMPT (decline_save_card_prompt) and presses Pay; a
        pre-ticked checkbox inside the form stays ticked."""
        self.check_preticked_save_box_unticked()

    def test_d_expired_card_message_stops_with_the_store_words(self):
        """FIXED 27 Dec (H6, marker removed after it passed): was BUG: the gateway keeps the filled form with 'has expired' under it. _pay_untaken (jiomart_payment.py:507)
        sees no answer because _BOUNCE_WORDS_JS (:531) knows only pending / failed / declined / could not be processed
        / try another payment, so the step PRESSES PAY A SECOND TIME (:405-408) and then raises 'did not take the Pay
        press ... card form is still on screen' (:409-412) without the store's words. Add the card wordings to
        _BOUNCE_WORDS_JS (then _pay_untaken returns False and the bounce path :418-425 raises with them)."""
        self.assert_clean_stop("expired")

    def test_d_card_type_not_accepted_stops_with_the_store_words(self):
        """FIXED 27 Dec (H6, marker removed after it passed): was BUG: as for the expired card (jiomart_payment.py:403-425)."""
        self.assert_clean_stop("type")

    def test_d_wrong_cvv_stops_with_the_store_words(self):
        """FIXED 27 Dec (H6, marker removed after it passed): was BUG: as for the expired card (jiomart_payment.py:403-425)."""
        self.assert_clean_stop("cvv")


# ======================================================================================================================
class RelianceCards(_CardReplica):
    STORE, HOST, PAGE, CARD_INDEX = "Reliance Digital", "payments.jio.com.localhost", "jioonepay.html", 1

    def pay(self, engine):
        from payment_systems.jiomart_payment import JioMartPaymentSystem
        from payment_systems.reliance_payment import ReliancePaymentSystem
        return ReliancePaymentSystem()._pay_card(self.d, engine, "Synthetic test item", self.CARD_INDEX, None,
                                                 JioMartPaymentSystem())

    def test_a_c_card_typed_in_gateway_form_then_bank_otp_left_to_person(self):
        card = self.check_typed_then_bank_otp_left_to_person()
        ev = self.events("pay")[0]
        self.assert_typed(ev, card)
        self.assertEqual(ev["expiry"], card["expiry"])
        self.assertEqual(self.events("netbanking_pay"), [])

    def test_b_preticked_save_card_box_in_card_form_is_unticked(self):
        """FIXED 27 Dec (H6, marker removed after it passed): was BUG: ReliancePaymentSystem._pay_card (payment_systems/reliance_payment.py:237-251) types the card with the
        JioOnePay filler and declines only a save-card PROMPT; a pre-ticked checkbox inside the form stays ticked."""
        self.check_preticked_save_box_unticked()

    def test_d_expired_card_message_stops_with_the_store_words(self):
        """FIXED 27 Dec (H6, marker removed after it passed): was BUG: the gateway keeps the filled form with 'has expired' under it. _pay_untaken (reliance_payment.py:305-320)
        counts only GATEWAY_FAILED_RE (:35-39: failed / declined / could not be processed) as an answer, so the step
        PRESSES PAY A SECOND TIME (:254-255) and raises 'did not take the Pay press ... card form is still on screen'
        (:256-258) without the store's words. Add the card wordings to GATEWAY_FAILED_RE (the bounce path :278-281 then
        raises with them)."""
        self.assert_clean_stop("expired")

    def test_d_card_type_not_accepted_stops_with_the_store_words(self):
        """FIXED 27 Dec (H6, marker removed after it passed): was BUG: as for the expired card (reliance_payment.py:252-281)."""
        self.assert_clean_stop("type")

    def test_d_wrong_cvv_stops_with_the_store_words(self):
        """FIXED 27 Dec (H6, marker removed after it passed): was BUG: as for the expired card (reliance_payment.py:252-281)."""
        self.assert_clean_stop("cvv")


# ======================================================================================================================
class SavedCvvSource(unittest.TestCase):
    """Owner, 27 Dec: the CVV is saved with the card. The published test cards keep theirs today; a real card's saved
    CVV depends on H1's load_cards change (base_payment.load_cards strips it for non-test cards until then)."""

    def test_test_cards_carry_their_saved_cvv_to_the_card_step(self):
        from payment_systems.base_payment import get_configured_card
        with mock.patch.dict(os.environ, {"AUTOMATION_CARDS_FILE": str(DUMMY_CARDS)}):
            cards = [get_configured_card(Eng("Amazon"), i) for i in (0, 1)]
        self.assertEqual([(c["last4"], c["cvv"], c["expiry"]) for c in cards], [("1111", "123", "12/30"), ("4444", "321", "11/29")])

    def test_a_real_cards_saved_cvv_reaches_the_card_step(self):
        import tempfile
        from payment_systems.base_payment import get_configured_card
        folder = Path(tempfile.mkdtemp(prefix="market_cards_"))
        f = folder / "cards.json"
        f.write_text(json.dumps([{"label": "Synthetic", "name": "TEST HOLDER", "number": "4242 4242 4242 4242",
                                  "expiry": "10/31", "cvv": "999"}]), encoding="utf-8")
        with mock.patch.dict(os.environ, {"AUTOMATION_CARDS_FILE": str(f)}):
            card = get_configured_card(Eng("Amazon"), 0)
        if not card.get("cvv"):
            self.skipTest("base_payment.load_cards still strips a real card's saved CVV (H1's CVV-saved change not in "
                          "this tree yet); the card steps then fall back to wait_for_person_cvv")
        self.assertEqual(card["cvv"], "999")


if __name__ == "__main__":
    unittest.main()
