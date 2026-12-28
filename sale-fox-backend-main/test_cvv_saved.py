"""The CVV is SAVED with the card (owner decision 27 Dec 2026, Phase B; replaces test_cvv_never_saved.py on purpose).

The rule now: the cards file keeps the CVV (plain text, file restricted to this user, written atomically); it is
validated when given (3 digits, 4 on Amex); load_cards returns it so the app fills number + expiry + name + CVV at the
store's payment step; the dashboard only ever sees "cvv_saved"; logs (activity, journal, app.log) and a Send-logs
bundle never show it; the bulk job database never stores it. Public test card numbers only; no store or browser."""
import contextlib
import io
import json
import logging
import os
import re
import stat
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent / "automation"))
import tests_support  # noqa: E402,F401
import account_setup as a  # noqa: E402
import card_vault  # noqa: E402
import activity_log as al  # noqa: E402
from payment_systems import base_payment as bp  # noqa: E402

VISA = "4242424242424242"   # public test numbers (scan_secrets TEST_CARDS); CVVs from its TEST_CVV set
AMEX = "378282246310005"
CVV = "999"
AMEX_CVV = "1234"
# The planted CVV as a token of its own: not a timestamp's .999 and not inside an id (28 Dec 2026: a random run id such as
# "xf04c999e6f" made the log test flaky). Every real leak form is still caught: cvv=999, 'cvc': '999', "999", typed 999.
CVV_TOKEN = re.compile(r"(?<![\w.])(?<!\d:)999(?!\w)")


class TempCards(unittest.TestCase):
    """account_setup writes CARDS_LOCAL; base_payment reads AUTOMATION_CARDS_FILE: both point at a temp file."""

    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="cvv_saved_"))
        self.cards = self.root / "cards" / "cards.local.json"
        self.cards.parent.mkdir(parents=True)
        self.old_local = a.CARDS_LOCAL
        a.CARDS_LOCAL = self.cards
        self.env = patch.dict(os.environ, {"AUTOMATION_CARDS_FILE": str(self.cards),
                                           "SALEFOX_DATA_DIR": str(self.root / "data")})
        self.env.start()

    def tearDown(self):
        a.CARDS_LOCAL = self.old_local
        self.env.stop()

    def write(self, cards):
        self.cards.write_text(json.dumps(cards), encoding="utf-8")

    def stored(self):
        # 28 Dec 2026: the file is encrypted at rest; card_vault decrypts it (the raw file never shows the CVV)
        self.assertNotIn(f'"{CVV}"', self.cards.read_text())
        return {c.get("last4") or c["number"][-4:]: c for c in card_vault.read_cards(self.cards, migrate=False)
                if not c.get("test")}

    def full(self, **extra):
        return {"label": "Biz Visa", "name": "test user", "number": VISA, "expiry": "12/30", **extra}


# ------------------------------------------------------------------------------------------------- cards file
class SaveCardsTests(TempCards):
    def test_cvv_is_saved_in_the_file_and_never_shown(self):
        out = a.save_cards([self.full(cvv=CVV)])
        self.assertEqual(self.stored()["4242"]["cvv"], CVV)
        shown = out["cards"][0]
        self.assertTrue(shown["cvv_saved"])
        self.assertNotIn("cvv", shown)
        self.assertNotIn(CVV, json.dumps(out))            # the API answer never carries the value
        self.assertNotIn(CVV, json.dumps(a.list_cards()))
        self.assertNotIn("notice", out)
        if sys.platform != "win32":                       # Windows: icacls instead of mode bits
            self.assertEqual(stat.S_IMODE(self.cards.stat().st_mode), 0o600)

    def test_resave_from_dashboard_keeps_change_and_clear(self):
        a.save_cards([self.full(cvv=CVV)])
        a.save_cards([{"label": "Renamed", "last4": "4242", "name": "TEST USER"}])   # dashboard sends no CVV back
        self.assertEqual((self.stored()["4242"]["cvv"], self.stored()["4242"]["label"]), (CVV, "Renamed"))
        a.save_cards([{"label": "Renamed", "last4": "4242", "name": "TEST USER", "cvv": "123"}])  # Change CVV
        self.assertEqual(self.stored()["4242"]["cvv"], "123")
        a.save_cards([{"label": "Renamed", "last4": "4242", "clear_cvv": True}])      # removed on purpose
        self.assertNotIn("cvv", self.stored()["4242"])
        self.assertEqual(self.stored()["4242"]["number"], VISA)                        # number stays
        self.assertFalse(a.list_cards()[0]["cvv_saved"])

    def test_same_number_again_keeps_the_cvv(self):
        a.save_cards([self.full(cvv=CVV)])
        a.save_cards([self.full(expiry="11/29")])           # same full number typed again (new expiry), no CVV sent
        self.assertEqual((self.stored()["4242"]["cvv"], self.stored()["4242"]["expiry"]), (CVV, "11/29"))

    def test_number_change_drops_cvv(self):
        # a last-4-only entry (with a CVV) replaced by a full card number: the old CVV is not carried over
        self.write([{"label": "Old", "last4": "8210", "cvv": CVV}, {"label": "Visa", "number": VISA, "expiry": "12/30"}])
        a.save_cards([{"label": "New MC", "name": "TEST USER", "number": "5200828282828210", "expiry": "12/30"},
                      {"label": "Visa", "last4": "4242", "name": "TEST USER"}])
        self.assertNotIn("cvv", self.stored()["8210"])
        out = a.save_cards([{"label": "New MC", "last4": "8210", "name": "TEST USER"},
                            {"label": "Visa", "last4": "4242", "name": "TEST USER"}])
        self.assertIn("No CVV saved for the card ending 8210, 4242", out["notice"])

    def test_validation(self):
        for value, words in {"12": "3 digits", "12a": "digits only", "0000": "Visa card's CVV has 3 digits"}.items():
            with self.assertRaises(a.SetupError) as ctx:
                a.save_cards([self.full(cvv=value)])
            self.assertIn(words, str(ctx.exception))
        self.assertFalse(self.cards.exists())                 # nothing written on a refusal
        self.assertEqual(a.save_cards([self.full(cvv=" ")])["saved"], 1)  # blank = no CVV given
        with self.assertRaises(a.SetupError) as ctx:          # Amex: 4 digits
            a.save_cards([{"label": "Amex", "name": "TEST USER", "number": AMEX, "expiry": "12/30", "cvv": "000"}])
        self.assertIn("Amex card's CVV has 4 digits", str(ctx.exception))
        a.save_cards([{"label": "Amex", "name": "TEST USER", "number": AMEX, "expiry": "12/30", "cvv": AMEX_CVV}])
        self.assertEqual(self.stored()["0005"]["cvv"], AMEX_CVV)
        a.save_cards([{"label": "Store card", "last4": "9424", "cvv": AMEX_CVV}])      # network unknown: 3 or 4
        self.assertEqual(self.stored()["9424"]["cvv"], AMEX_CVV)
        a.save_cards([self.full(cvv=CVV)])
        with self.assertRaises(a.SetupError) as ctx:          # sent from the list (last 4 only): checked against the
            a.save_cards([{"label": "V", "last4": "4242", "network": "Visa", "cvv": "0000"}])  # saved Visa number
        self.assertIn("3 digits", str(ctx.exception))
        self.assertEqual(self.stored()["4242"]["cvv"], CVV)
        with self.assertRaises(a.SetupError):                 # card PIN / OTP still refused
            a.save_cards([self.full(pin="1234")])
        self.assertEqual(a.cvv_problem("123", "Visa"), "")
        self.assertIn("4 digits", a.cvv_problem("123", "Amex"))

    def test_other_key_names_are_read_and_written_back_as_cvv(self):
        self.write([{"label": "Old", "number": VISA, "expiry": "12/30", "cvc": CVV},
                    {"label": "Dummy", "number": "4111111111111111", "expiry": "12/30", "cvv": "123", "test": True}])
        self.assertTrue(a.list_cards()[0]["cvv_saved"])
        # reading keeps the card as it was (28 Dec 2026: only encrypted - the old key name is still inside)
        self.assertIn("cvc", card_vault.read_cards(self.cards, migrate=False)[0])
        self.assertFalse(card_vault.is_plaintext_file(self.cards))
        a.save_cards([{"label": "Old", "last4": "4242"}])
        stored = self.stored()["4242"]
        self.assertEqual(stored.get("cvv"), CVV)
        self.assertNotIn("cvc", stored)
        dummy = [c for c in card_vault.read_cards(self.cards, migrate=False) if c.get("test")]
        self.assertEqual(dummy[0]["cvv"], "123")              # test cards stay as they were

    def test_app_start_leaves_the_cvv_alone(self):
        self.write([{"label": "Mine", "number": VISA, "expiry": "12/30", "cvv": CVV}])
        before = json.loads(self.cards.read_text())
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("AUTOMATION_CARDS_FILE")
            a.load_saved_settings()
        # 28 Dec 2026: app start encrypts an older plain file; the card (and its CVV) is exactly what it was
        self.assertFalse(card_vault.is_plaintext_file(self.cards))
        self.assertNotIn(VISA, self.cards.read_text())
        self.assertEqual(card_vault.read_cards(self.cards, migrate=False), before)
        self.assertFalse(hasattr(a, "migrate_cards_file"))
        self.assertFalse(hasattr(a, "strip_saved_cvv"))

    def test_file_written_atomically_restricted_and_backups_pruned(self):
        calls = []
        real = a.oscompat.restrict_to_current_user
        with patch.object(a.oscompat, "restrict_to_current_user", side_effect=lambda p: calls.append(Path(p)) or real(p)):
            for i in range(a.CARD_BACKUPS_KEPT + 3):
                self.write([{"label": "Mine", "number": VISA, "expiry": "12/30", "cvv": CVV}])
                bak = self.cards.with_name(self.cards.name + f".bak-20261201-0000{i:02d}")
                bak.write_text("[]", encoding="utf-8")
                a.save_cards([self.full(label=f"Mine {i}")])
        self.assertIn(self.cards, calls)
        self.assertFalse(list(self.cards.parent.glob("*.tmp")))
        backups = sorted(self.cards.parent.glob(self.cards.name + ".bak-*"))
        self.assertEqual(len(backups), a.CARD_BACKUPS_KEPT)
        if sys.platform != "win32":
            for b in backups:
                self.assertEqual(stat.S_IMODE(b.stat().st_mode), 0o600, b.name)
        self.assertEqual(self.stored()["4242"]["cvv"], CVV)
        with patch.object(a.oscompat, "replace_file", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                a.save_cards([self.full(cvv="123")])
        self.assertEqual(self.stored()["4242"]["cvv"], CVV)  # a failed write leaves the old file whole

    def test_setup_api_round_trip(self):
        from app import app
        app.config.update(TESTING=True)
        c = tests_support.use_authed_client(app).test_client()
        r = c.put("/api/setup/cards", json={"cards": [self.full(cvv=CVV)]})
        self.assertEqual(r.status_code, 200, r.get_json())
        self.assertNotIn(CVV, r.get_data(as_text=True))
        self.assertTrue(r.get_json()["cards"][0]["cvv_saved"])
        r = c.put("/api/setup/cards", json={"cards": [self.full(cvv="12")]})
        self.assertEqual(r.status_code, 400)
        self.assertIn("CVV", r.get_json()["error"])
        self.assertNotIn(CVV, c.get("/api/setup/overview").get_data(as_text=True))
        self.assertEqual(self.stored()["4242"]["cvv"], CVV)


# ------------------------------------------------------------------------------------------------- payment code
class LoadCardsTests(TempCards):
    def test_load_cards_returns_the_saved_cvv(self):
        self.write([{"label": "Mine", "number": VISA, "expiry": "12/30", "name": "TEST USER", "cvv": CVV},
                    {"label": "Old", "number": AMEX, "expiry": "12/30", "csc": AMEX_CVV},
                    {"label": "Bad", "last4": "1881", "cvv": "12x"}])
        cards = bp.load_cards()
        self.assertEqual([c["cvv"] for c in cards], [CVV, AMEX_CVV, ""])
        self.assertNotIn("csc", cards[1])
        self.assertTrue(bp.card_has_full_details(cards[0]))

        class E:
            run_context = {}
            imported_cards = []
        card = bp.get_configured_card(E(), 0)
        self.assertEqual((card["number"], card["expiry"], card["name"], card["cvv"]), (VISA, "12/30", "TEST USER", CVV))

        class Typed:
            run_context = {"card_cvv": "321"}
            imported_cards = []
        self.assertEqual(bp.get_configured_card(Typed(), 0)["cvv"], "321")  # one given for this buy still wins

    def test_messages_point_to_account_setup(self):
        self.write([{"label": "Mine", "number": VISA, "expiry": "12/30"}])
        msg = str(bp.card_not_saved_error("Flipkart", "4242", 2))
        self.assertEqual(msg, bp.cvv_missing_message("4242"))
        self.assertIn("No CVV is saved for the card ending 4242", msg)
        self.assertIn("Account Setup", msg)
        self.assertNotIn("never saved", msg)
        self.write([{"label": "Store saved", "last4": "4242"}])
        msg = str(bp.card_not_saved_error("Amazon", "4242", 2))
        self.assertIn("not saved on this Amazon account (profile 2)", msg)
        self.assertIn("number, expiry and CVV", msg)
        self.assertNotIn("never saved", bp.fill_cvv_anywhere.__doc__)


class StartCheckTests(TempCards):
    """/start (validate_checkout_request, owned by unified_automation.py) accepts a saved CVV."""
    BASE = {"product_name": "Phone", "payment_method": "cards", "card_index": 0, "account": 1, "quantity": 1}

    def setUp(self):
        super().setUp()
        import unified_automation as ua
        self.ua = ua
        self.engine = ua.ENGINES["flipkart"]
        self.engine.imported_cards = []
        self.patches = [patch.object(ua, "account_for", return_value={}),
                        patch.object(ua, "require_chosen_address", return_value=None)]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in self.patches:
            p.stop()
        super().tearDown()

    def check(self, **extra):
        return self.ua.validate_checkout_request(self.engine, "flipkart", {**self.BASE, **extra})

    def test_saved_cvv_means_no_cvv_in_the_request(self):
        self.write([{"label": "Mine", "number": VISA, "expiry": "12/30", "name": "TEST USER", "cvv": CVV}])
        req = self.check()
        self.assertNotIn(CVV, json.dumps(req, default=str))  # the request (stored with a bulk job) never holds it

    def test_no_saved_cvv_is_refused_up_front(self):
        self.write([{"label": "Mine", "number": VISA, "expiry": "12/30", "name": "TEST USER"}])
        with self.assertRaises(self.ua.CheckoutRequestError) as ctx:
            self.check()
        self.assertEqual(str(ctx.exception), bp.cvv_missing_message("4242"))

    def test_config_says_cvv_saved_without_the_value(self):
        self.write([{"label": "Mine", "number": VISA, "expiry": "12/30", "cvv": CVV},
                    {"label": "None", "number": AMEX, "expiry": "12/30"}])
        cfg = self.engine.get_config()
        self.assertEqual([c["cvv_saved"] for c in cfg["cards"]], [True, False])
        self.assertIsNone(CVV_TOKEN.search(json.dumps(cfg)))


class SetupStatusTests(TempCards):
    def test_status_says_cvv_saved_never_the_value(self):
        self.write([{"label": "Mine", "number": VISA, "expiry": "12/30", "cvv": CVV},
                    {"label": "No CVV", "number": AMEX, "expiry": "12/30"},
                    {"label": "Dummy", "number": "4111111111111111", "expiry": "12/30", "cvv": "123", "test": True}])
        from app import app
        app.config.update(TESTING=True)
        r = tests_support.use_authed_client(app).test_client().get("/api/setup/status")
        self.assertEqual(r.status_code, 200, r.get_json())
        cards = r.get_json()["stores"]["flipkart"]["cards"]
        self.assertEqual([(c["last4"], c["cvv_saved"]) for c in cards], [("4242", True), ("0005", False)])
        self.assertIsNone(CVV_TOKEN.search(r.get_data(as_text=True)))
        self.assertNotIn('"cvv"', r.get_data(as_text=True))


# ------------------------------------------------------------------------------------------------- screenshots
class _Driver:
    """A store window stand-in: save_screenshot writes a fake PNG (a real one could show the filled card form)."""

    def save_screenshot(self, path):
        Path(path).write_bytes(b"\x89PNG card form 4242 4242 4242 4242 cvv 999")  # scan-secrets: allow (public test card)
        return True


class _RunEngine:
    brand = "Flipkart"

    def __init__(self):
        self.state = {"account": 1, "current_step": 7}
        self.run_context = {}


class ScreenshotBundleTests(TempCards):
    """A failure screenshot of a payment / card / bank / OTP step is kept on the laptop but never packed in Send logs."""

    def setUp(self):
        super().setUp()
        self.data = self.root / "data"
        self.extra = patch.dict(os.environ, {"SALEFOX_EVIDENCE_DIR": str(self.data / "evidence"),
                                             "SALEFOX_JOURNAL_DIR": str(self.data / "logs" / "journal"),
                                             "SCALEFOX_LOGS_SAVE_DIR": str(self.root / "Downloads")})
        self.extra.start()
        os.environ.pop("SALEFOX_ACTIVITY_DIR", None)

    def tearDown(self):
        self.extra.stop()
        super().tearDown()

    def fail_on(self, page, url, steps, message):
        import page_model
        import run_journal
        engine = _RunEngine()
        for level, line in steps:
            run_journal.record(engine, level, line)
        with patch.object(page_model, "where_am_i", return_value={"page": page, "url": url, "buttons": []}):
            return run_journal.on_failure(engine, _Driver(), message)

    def test_bundle_after_a_card_fill_run_has_no_payment_screenshot(self):
        import log_bundle
        import time as _time
        card_run = self.fail_on("payment", "https://www.flipkart.com/payments?token=x",
                                [("START", "Launching Flipkart checkout for Account 1..."),
                                 ("ACTION", "Typed the saved card (ending 4242) into Flipkart's card form")],
                                "Flipkart did not open the bank page for the card ending 4242.")
        self.assertTrue(card_run["payment_step"])
        self.assertIn("failure-payment", card_run["screenshot"])
        _time.sleep(1.1)  # a second failure screenshot in another second (names carry HHMMSS)
        bank = self.fail_on("unknown", "https://acs.examplebank.test/3ds/otp", [("START", "Launching Flipkart checkout")],
                            "Timed out")
        self.assertTrue(bank["payment_step"])                  # judged by the address alone
        _time.sleep(1.1)
        cart = self.fail_on("product", "https://www.flipkart.com/phone/p/itm123",
                            [("START", "Launching Flipkart checkout for Account 1..."),
                             ("ACTION", "Opened the product page")], "Add to Cart did not respond.")
        self.assertFalse(cart["payment_step"])
        ev = self.data / "evidence"
        on_disk = sorted(f.name for f in ev.rglob("*.png"))
        self.assertEqual(len(on_disk), 3, on_disk)             # all three kept on this laptop
        legacy = ev / _time.strftime("%Y-%m-%d") / "090000_flipkart_failure_p2.png"
        legacy.write_bytes(b"\x89PNG older shot, no run record")
        res = log_bundle.build_bundle(days=1, screenshots=True, out_dir=self.root / "bundles")
        with zipfile.ZipFile(res["path"]) as zf:
            shots = [n for n in zf.namelist() if n.startswith("screenshots/")]
            manifest = json.loads(zf.read("MANIFEST.json"))
        self.assertEqual([Path(n).name for n in shots], [cart["screenshot"]])
        skipped = "\n".join(res["skipped"])
        self.assertIn(f"{card_run['screenshot']} (payment step", skipped)
        self.assertIn(f"{bank['screenshot']} (payment step", skipped)
        self.assertIn("090000_flipkart_failure_p2.png (step unknown", skipped)
        self.assertIn(card_run["screenshot"], json.dumps(manifest))  # the manifest says what was left out

    def test_payment_step_rule(self):
        import log_bundle
        import run_journal
        self.assertTrue(run_journal.payment_step("bank_otp"))
        self.assertTrue(run_journal.payment_step("unknown", "https://www.amazon.in/gp/buy/payselect/handlers/display.html"))
        self.assertTrue(run_journal.payment_step("unknown", "", "Typing the CVV"))
        self.assertFalse(run_journal.payment_step("cart", "https://www.croma.com/cart", "Cart did not load"))
        self.assertTrue(log_bundle.payment_screenshot("101010_amazon_add_card_popup.png", {"page": "cart"}))
        self.assertTrue(log_bundle.payment_screenshot("101010_amazon_failure_p1.png", {"page": "save_card_sheet"}))
        self.assertTrue(log_bundle.payment_screenshot("101010_amazon_failure_p1.png", {"page": "cart", "payment_step": True}))
        self.assertEqual(log_bundle.payment_screenshot("101010_amazon_failure_p1.png", {"page": "cart", "msg": "stuck"}), "")


# ------------------------------------------------------------------------------------------------- bulk database
class BulkDatabaseTests(TempCards):
    def test_bulk_job_row_never_holds_a_cvv(self):
        import bulk_runner
        import db
        dbfile = self.root / "bulk.sqlite3"
        with patch.dict(os.environ, {"SALEFOX_DB": str(dbfile)}):
            batch = {"id": "B-cvv", "store": "flipkart", "product_name": "Phone", "total_units": 1, "units_per_order": 1,
                     "accounts": [1], "payment_method": "cards", "pause_seconds": 0, "status": "running",
                     "started_at": "2026-12-27 10:00:00",
                     "_request": {"card_index": 0, "card_cvv": CVV, "cvv": CVV,
                                  "backup_cards": [{"card_index": 1, "card_cvv": AMEX_CVV}]}}
            bulk_runner._save_job(batch)
            with db.connection() as conn:
                row = dict(conn.execute("SELECT * FROM bulk_jobs WHERE id = 'B-cvv'").fetchone())
        stored = json.loads(row["request_json"])
        self.assertNotIn("card_cvv", stored)
        self.assertNotIn("cvv", stored)
        self.assertNotIn("card_cvv", stored["backup_cards"][0])
        self.assertIsNone(CVV_TOKEN.search(json.dumps(row, default=str)))
        self.assertNotIn(AMEX_CVV, row["request_json"])


# ------------------------------------------------------------------------------------------------- logs
class LogTests(TempCards):
    CARD = {"label": "Biz Visa", "name": "TEST USER", "number": VISA, "expiry": "12/30", "cvv": CVV}

    def setUp(self):
        super().setUp()
        self.data = self.root / "data"
        self.extra = patch.dict(os.environ, {"SALEFOX_EVIDENCE_DIR": str(self.data / "evidence"),
                                             "SALEFOX_JOURNAL_DIR": str(self.data / "logs" / "journal"),
                                             "SCALEFOX_LOGS_SAVE_DIR": str(self.root / "Downloads")})
        self.extra.start()
        os.environ.pop("SALEFOX_ACTIVITY_DIR", None)
        al._state["disabled_until"] = 0.0
        self.write([self.CARD])  # the saved CVV the bare-value rule knows about

    def tearDown(self):
        self.extra.stop()
        super().tearDown()

    def assertClean(self, text, where):
        self.assertNotIn(VISA, text, where)
        self.assertNotIn(VISA[:4] + " " + VISA[4:8], text, where)
        self.assertIsNone(CVV_TOKEN.search(text), f"{where}: {text[:400]}")
        self.assertNotIn(f'"cvv": "{CVV}"', text, where)

    def plants(self):
        card = self.CARD
        return [f"debug card={card}", f"card json {json.dumps(card)}", f"escaped {json.dumps(json.dumps(card))}",
                f"cvv={CVV} card_cvv={CVV} security_code: {CVV} CVV {CVV}",
                f"Card ending 4242: typed {CVV} into the box",            # away from the word cvv
                f"payment form {{'number': '{VISA}', 'expiry': '12/30', 'cvc': '{CVV}'}}"]

    def test_redaction_masks_every_form(self):
        for line in self.plants():
            self.assertClean(al.redact(line), line)
            self.assertClean(al.redact_card_text(line), line)
        obj = al.redact_obj({"card": self.CARD, "security_code": CVV, "csc": int(CVV), "cvv2": CVV})
        self.assertClean(json.dumps(obj), "redact_obj")
        self.assertEqual(al.redact("Price ₹999 for the phone"), "Price ₹999 for the phone")  # not a card line
        self.assertEqual(al.redact("order 999 shipped"), "order 999 shipped")

    def test_engine_log_activity_journal_app_log_and_bundle(self):
        import log_bundle
        import unified_automation as ua
        engine = ua.ENGINES["flipkart"]
        engine._journal_path = None
        engine._activity_run = None
        out = io.StringIO()
        # 28 Dec 2026: the run id is pinned to one that contains the CVV's digits ("xf04c999e6f" once made this test
        # flaky); an id is not a leak, so the check must pass with it every time
        import uuid
        pinned = uuid.UUID("f04c999e-6f00-4000-8000-000000000000")
        with contextlib.redirect_stdout(out), patch.object(al.uuid, "uuid4", return_value=pinned):
            for line in self.plants():
                engine.log(line, "ERROR")
        engine._journal_path = None
        app_log = out.getvalue()
        self.assertIn("[redacted]", app_log)
        self.assertClean(app_log, "app.log (engine lines)")
        activity = "".join(f.read_text() for f in (self.data / "logs" / "activity").glob("*.jsonl"))
        self.assertIn("Card ending 4242", activity)
        self.assertClean(activity, "activity log")
        (self.data / "logs").mkdir(parents=True, exist_ok=True)
        (self.data / "logs" / "app.log").write_text(app_log + f"raw line from an old build cvv={CVV} {self.CARD}\n",
                                                    encoding="utf-8")
        res = log_bundle.build_bundle(days=1, screenshots=False, out_dir=self.root / "bundles")
        with zipfile.ZipFile(res["path"]) as zf:
            names = zf.namelist()
            self.assertFalse([n for n in names if "card" in n.lower()], names)  # the cards file is never packed
            self.assertTrue(any(n.startswith("journal/") for n in names), names)
            for n in names:
                self.assertClean(zf.read(n).decode("utf-8", "replace"), f"bundle {n}")

    def test_journal_file_on_disk_has_no_card(self):  # run_journal.record redacts before writing (27 Dec 2026)
        import unified_automation as ua
        engine = ua.ENGINES["flipkart"]
        engine._journal_path = None
        with contextlib.redirect_stdout(io.StringIO()):
            for line in self.plants():
                engine.log(line, "ERROR")
        engine._journal_path = None
        journal = "".join(f.read_text() for f in (self.data / "logs" / "journal").rglob("*.jsonl"))
        self.assertIn("Card ending 4242", journal)
        self.assertClean(journal, "journal")

    def test_python_logging_to_app_log_is_masked(self):
        stream = io.StringIO()
        handler = logging.StreamHandler(stream)
        handler.setFormatter(logging.Formatter("%(levelname)s %(name)s %(message)s"))
        root = logging.getLogger()
        root.addHandler(handler)
        try:
            al.install_error_hooks()
            log = logging.getLogger("cvv-test")
            log.warning("card dict %s", self.CARD)
            log.warning("typed %s into the card form", CVV)
            try:
                raise ValueError(f"bad card {self.CARD}")
            except ValueError:
                log.exception("payment step failed for %r", self.CARD)
        finally:
            root.removeHandler(handler)
        text = stream.getvalue()
        self.assertIn("payment step failed", text)
        self.assertIn("Traceback", text)
        self.assertClean(text, "python logging")
        activity = "".join(f.read_text() for f in (self.data / "logs" / "activity").glob("*.jsonl"))
        self.assertIn("payment step failed", activity)       # the ERROR also became an activity 'error' event
        self.assertClean(activity, "activity error event")


if __name__ == "__main__":
    unittest.main()
