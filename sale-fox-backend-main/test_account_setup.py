"""Phase 0 account setup (account_setup.py + /api/setup/*), 9 Dec 2026. Files are temporary; no store is opened."""
import json
import os
import stat
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parent / "automation"))

import account_setup as a  # noqa: E402
import card_vault  # noqa: E402
from accounts import gst_check_char  # noqa: E402

GSTIN = "07ABCDE1234F1Z"
GSTIN += gst_check_char(GSTIN)


class TempFiles(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        (self.tmp / "accounts.json").write_text(json.dumps({"_comment": "x", "croma": [{"account": 1, "email": "9876543210"}]}))
        (self.tmp / "dummy.json").write_text(json.dumps([{"label": "Dummy", "number": "4111111111111111", "expiry": "12/30",
                                                          "cvv": "123", "test": True}]))
        self.env = patch.dict(os.environ, {"AUTOMATION_ACCOUNTS_FILE": str(self.tmp / "accounts.json"),
                                           "AUTOMATION_CARDS_FILE": str(self.tmp / "dummy.json"),
                                           "SALEFOX_MAIL_ENV": str(self.tmp / "mail.env"),
                                           "AUTOMATION_NOTIFICATION_EMAIL": "", "SMTP_HOST": "", "SMTP_USER": "", "SMTP_PASS": ""})
        self.env.start()
        self.p = [patch.object(a, "CARDS_LOCAL", self.tmp / "cards.local.json"), patch.object(a, "TEST_CARDS", self.tmp / "dummy.json"),
                  patch.object(a, "SIGNIN_FILE", self.tmp / "signin.json")]
        for p in self.p:
            p.start()

    def tearDown(self):
        for p in self.p:
            p.stop()
        self.env.stop()

    def accounts(self):
        return json.loads((self.tmp / "accounts.json").read_text())


class ValidationTests(unittest.TestCase):
    def test_profiles(self):
        rows, errors, warnings = a.validate_profiles("amazon", [
            {"account": 2, "login": "a@example.com", "gstin": GSTIN, "business_name": "Co", "amazon_business": True},
            {"account": 1, "login": "98765 43210"}])
        self.assertEqual(errors, [])
        self.assertEqual([r["account"] for r in rows], [1, 2])
        self.assertTrue(rows[1]["amazon_business"])
        for bad in ([{"account": 1, "login": "nope"}], [{"account": 41}], [{"account": 1}, {"account": 1}],
                    [{"account": 1, "gstin": GSTIN[:-1] + ("A" if GSTIN[-1] != "A" else "B")}]):
            self.assertTrue(a.validate_profiles("flipkart", bad)[1], bad)
        _, _, warnings = a.validate_profiles("amazon", [{"account": 1, "gstin": GSTIN}])
        self.assertTrue(any("Amazon Business" in w for w in warnings) and any("business name" in w for w in warnings))
        self.assertTrue(a.validate_profiles("myntra", [])[1])

    def test_cards_never_keep_secrets(self):
        for bad in ({"last4": "1234", "number": "4111111111111111"}, {"last4": "1234", "otp": "123456"}, {"last4": "12"},
                    {"last4": "1234", "pin": "0000"}):
            self.assertTrue(a.validate_cards([bad])[1], bad)
        self.assertTrue(a.validate_cards([{"last4": "1234"}, {"last4": "1234"}])[1])
        clean, errors = a.validate_cards([{"label": "HDFC", "last4": "12 34"}])
        self.assertEqual((errors, clean[0]["last4"]), ([], "1234"))
        # 16 Dec 2026 (owner): a full card = name + number + expiry (checked), still never a CVV
        clean, errors = a.validate_cards([{"name": "Test User", "number": "4111 1111 1111 1111", "expiry": "12/2030"}])
        self.assertEqual(errors, [])
        self.assertEqual((clean[0]["last4"], clean[0]["expiry"], clean[0]["brand"], "cvv" in clean[0]), ("1111", "12/30", "Visa", False))
        self.assertTrue(a.validate_cards([{"name": "T U", "number": "4111111111111112", "expiry": "12/30"}])[1])  # Luhn
        self.assertTrue(a.validate_cards([{"name": "T U", "number": "4111111111111111", "expiry": "01/20"}])[1])  # expired

    def test_signed_in_rules_from_the_live_pages(self):
        # 9 Dec 2026 live: signed in
        self.assertTrue(a.page_signed_in("amazon", "https://www.amazon.in/gp/css/order-history", "Your Orders", False))
        self.assertTrue(a.page_signed_in("flipkart", "https://www.flipkart.com/account/orders", "My Account\nORDER STATUS", False))
        self.assertTrue(a.page_signed_in("croma", "https://www.croma.com/my-account/orders", "My AccountMy Orders\nNo order", False))
        self.assertTrue(a.page_signed_in("reliance", "https://www.reliancedigital.in/c/order/tracking", "User\nMy Account", False, False))
        # signed out
        self.assertFalse(a.page_signed_in("amazon", "https://www.amazon.in/ap/signin?x", "Sign in", True))
        self.assertFalse(a.page_signed_in("flipkart", "https://www.flipkart.com/login?ret=%2Faccount%2Forders", "your orders", False))
        self.assertFalse(a.page_signed_in("jiomart", "https://www.jiomart.com/auth/login?redirectUrl=/profile/orders", "", True))
        self.assertFalse(a.page_signed_in("croma", "https://www.croma.com/my-account/orders", "My Account", True))
        self.assertFalse(a.page_signed_in("reliance", "https://www.reliancedigital.in/c/order/tracking", "Login\nMy Account", False, True))


class SaveTests(TempFiles):
    def test_profiles_keep_other_stores_and_registry(self):
        res = a.save_profiles("flipkart", [{"account": 1, "login": "9876543210", "gstin": GSTIN, "business_name": "Client Co"}])
        self.assertEqual(res["saved"], 1)
        acc = self.accounts()
        self.assertEqual(acc["croma"][0]["email"], "9876543210")
        self.assertEqual(acc["flipkart"][0]["gst_business_name"], "Client Co")
        self.assertEqual(acc["_gst_registry"][GSTIN], "Client Co")
        self.assertTrue(list(self.tmp.glob("accounts.json.bak-*")))
        with self.assertRaises(a.SetupError):
            a.save_profiles("flipkart", [{"account": 1, "login": "bad login"}])

    def test_cards_written_last4_only_and_live(self):
        a.save_cards([{"label": "HDFC", "last4": "4321", "saved_on": {"flipkart": [1, 2]}}])
        cards = card_vault.read_cards(self.tmp / "cards.local.json", migrate=False)  # 28 Dec 2026: encrypted file
        self.assertFalse(card_vault.is_plaintext_file(self.tmp / "cards.local.json"))
        self.assertTrue(any(c.get("test") for c in cards))
        client = [c for c in cards if c.get("last4") == "4321"][0]
        self.assertNotIn("number", client)
        if sys.platform != "win32":  # Windows: icacls instead of mode bits (test_private_files)
            self.assertEqual(stat.S_IMODE((self.tmp / "cards.local.json").stat().st_mode), 0o600)
        self.assertEqual(os.environ["AUTOMATION_CARDS_FILE"], str(self.tmp / "cards.local.json"))
        self.assertNotIn("number", a.list_cards()[0])  # the dashboard never gets a card number
        from payment_systems.base_payment import load_cards
        self.assertTrue(any(c["last4"] == "4321" and c["store_saved_only"] for c in load_cards()))

    def test_owner_full_card_is_kept(self):
        (self.tmp / "cards.local.json").write_text(json.dumps([{"label": "Owner", "number": "5555555555554321", "expiry": "11/29"}]))
        os.environ["AUTOMATION_CARDS_FILE"] = str(self.tmp / "cards.local.json")
        a.save_cards([{"label": "Renamed", "last4": "4321", "saved_on": {"amazon": [1]}}])
        cards = card_vault.read_cards(self.tmp / "cards.local.json", migrate=False)  # 28 Dec 2026: encrypted file
        self.assertNotIn("5555555555554321", (self.tmp / "cards.local.json").read_text())
        self.assertEqual(len(cards), 1)
        self.assertEqual((cards[0]["number"], cards[0]["label"]), ("5555555555554321", "Renamed"))

    def test_defaults_and_email(self):
        self.assertEqual(a.save_defaults("HDFC  Bank", "")["netbanking_bank"], "HDFC Bank")
        self.assertEqual(self.accounts()["_defaults"]["netbanking_bank"], "HDFC Bank")
        with self.assertRaises(a.SetupError):
            a.save_defaults("", "bad-upi")
        with self.assertRaises(a.SetupError):
            a.save_email("ops@example.com", "smtp.gmail.com", 587, "u@gmail.com", "")  # no password yet
        a.save_email("ops@example.com", "smtp.gmail.com", "587", "u@gmail.com", "abcd efgh")
        env = (self.tmp / "mail.env").read_text()
        self.assertIn("SMTP_PASS=abcd efgh", env)
        if sys.platform != "win32":  # Windows: icacls instead of mode bits (test_private_files)
            self.assertEqual(stat.S_IMODE((self.tmp / "mail.env").stat().st_mode), 0o600)
        self.assertEqual(os.environ["SMTP_HOST"], "smtp.gmail.com")
        a.save_email("ops2@example.com", "smtp.gmail.com", "587", "u@gmail.com", "")  # empty keeps the saved password
        self.assertIn("SMTP_PASS=abcd efgh", (self.tmp / "mail.env").read_text())

    def test_overview(self):
        a.save_profiles("croma", [{"account": 1, "login": "9876543210"}, {"account": 2, "login": "9876543211"}])
        a._set_signin("croma", 1, signed_in=True, checked_at="now")
        o = a.overview()
        self.assertEqual(o["progress"]["profiles"], 2)
        self.assertEqual(o["progress"]["signed_in"], 1)
        self.assertEqual(o["stores"]["croma"]["profiles"][0]["signin"]["signed_in"], True)
        self.assertIn("OTP", o["stores"]["croma"]["guide"]["login"])


class SigninTests(TempFiles):
    def engine(self, status="idle"):
        e = MagicMock()
        e.state = {"status": status}
        e.driver = None
        e.bulk = None
        return e

    def test_check_records_the_result(self):
        engine = self.engine()
        driver = engine.launch_browser.return_value
        driver.current_url = "https://www.flipkart.com/account/orders"
        driver.execute_script.side_effect = lambda js, *x: "My Account ORDER STATUS" if "innerText" in js else False
        with patch("unified_automation.get_engine", return_value=engine), patch.object(a.time, "sleep"):
            self.assertTrue(a.check_signin("flipkart", 2)["signed_in"])
        self.assertTrue(a.signin_state("flipkart", 2)["signed_in"])
        driver.current_url = "https://www.flipkart.com/login?ret=x"
        with patch("unified_automation.get_engine", return_value=engine), patch.object(a.time, "sleep"):
            self.assertFalse(a.check_signin("flipkart", 2)["signed_in"])
        # 14 Dec 2026: a browser the check opened itself is closed afterwards (no hidden Chrome left behind)
        self.assertEqual(driver.quit.call_count, 2)

    def test_check_keeps_a_window_that_was_already_open(self):
        engine = self.engine()
        engine.driver, engine.driver_account = MagicMock(), 2
        engine.driver.current_url = "https://www.flipkart.com/account/orders"
        engine.driver.execute_script.side_effect = lambda js, *x: "My Account ORDER STATUS" if "innerText" in js else False
        with patch("unified_automation.get_engine", return_value=engine), patch.object(a.time, "sleep"):
            self.assertTrue(a.check_signin("flipkart", 2)["signed_in"])
        engine.driver.quit.assert_not_called()
        engine.launch_browser.assert_not_called()

    def test_busy_store_refused(self):
        with patch("unified_automation.get_engine", return_value=self.engine("running")):
            with self.assertRaises(RuntimeError):
                a.check_signin("amazon", 1)
            with self.assertRaises(RuntimeError):
                a.open_signin("amazon", 1)

    def test_open_signin_watches_until_signed_in(self):
        engine = self.engine()
        driver = engine.launch_browser.return_value
        pages = iter([("https://www.amazon.in/ap/signin", "", True, False), ("https://www.amazon.in/gp/css/order-history", "Your Orders", False, False)])
        with patch("unified_automation.get_engine", return_value=engine), patch.object(a.time, "sleep"), \
                patch.object(a, "_read_page", side_effect=lambda d: next(pages)):
            res = a.open_signin("amazon", 1)
            a._watchers.get("amazon:1") and a._watchers["amazon:1"].join(5)
        self.assertEqual(res["status"], "opened")
        # 14 Dec 2026 (owner): once signed in, the window closes by itself (session saved in the profile)
        driver.quit.assert_called()
        self.assertFalse(engine.show_browser)
        engine.launch_browser.assert_called_once_with(1, initial_url=a.ACCOUNT_PAGES["amazon"])
        state = a.signin_state("amazon", 1)
        self.assertTrue(state["signed_in"])
        self.assertFalse(state["watching"])


class ApiTests(TempFiles):
    def client(self):
        import tests_support
        from app import app
        app.config.update(TESTING=True)
        return tests_support.use_authed_client(app).test_client()

    def test_routes(self):
        c = self.client()
        self.assertEqual(c.get("/api/setup/overview").status_code, 200)
        r = c.put("/api/setup/profiles/flipkart", json={"profiles": [{"account": 1, "login": "9876543210"}]})
        self.assertEqual(r.status_code, 200, r.get_json())
        self.assertEqual(c.put("/api/setup/profiles/flipkart", json={"profiles": [{"account": 1, "login": "x"}]}).status_code, 400)
        # 27 Dec 2026 (owner, Phase B): the CVV is saved with the card and validated (a 1-digit CVV is a 400)
        r = c.put("/api/setup/cards", json={"cards": [{"last4": "1234", "cvv": "1"}]})
        self.assertEqual(r.status_code, 400, r.get_json())
        self.assertIn("CVV", r.get_json()["error"])
        r = c.put("/api/setup/cards", json={"cards": [{"last4": "1234", "cvv": "123"}]})
        self.assertEqual(r.status_code, 200, r.get_json())
        self.assertTrue(r.get_json()["cards"][0]["cvv_saved"])
        # 28 Dec 2026: saved encrypted - the CVV is in the decrypted card, not readable in the file
        self.assertIn("123", [c.get("cvv") for c in card_vault.read_cards(a.CARDS_LOCAL, migrate=False)])
        self.assertNotIn('"cvv"', a.CARDS_LOCAL.read_text())
        self.assertEqual(c.put("/api/setup/cards", json={"cards": [{"last4": "1234"}]}).status_code, 200)
        self.assertEqual(c.put("/api/setup/defaults", json={"netbanking_bank": "ICICI Bank"}).status_code, 200)
        self.assertEqual(c.put("/api/setup/email", json={"notify_to": "x"}).status_code, 400)
        with patch.object(a, "open_signin", return_value={"status": "opened"}) as op:
            self.assertEqual(c.post("/api/setup/signin", json={"store": "amazon", "account": 1, "page": "cards"}).status_code, 200)
            op.assert_called_once_with("amazon", 1, a.GUIDES["amazon"]["cards_url"])
        with patch.object(a, "check_signin", side_effect=RuntimeError("busy")):
            self.assertEqual(c.post("/api/setup/signin/check", json={"store": "amazon", "account": 1}).status_code, 409)
        o = c.get("/api/setup/overview").get_json()
        self.assertEqual(o["stores"]["flipkart"]["profiles"][0]["email"], "9876543210")
        self.assertEqual(o["defaults"]["netbanking_bank"], "ICICI Bank")


if __name__ == "__main__":
    unittest.main()


class TenProfilesTests(TempFiles):
    """11 Dec 2026: up to 10 profiles per store (the client brings more numbers; Flipkart had all 5 in use)."""

    def test_profiles_6_to_10_are_saved_and_listed_41_refused(self):
        rows = [{"account": n, "login": f"98765432{n:02d}"} for n in range(1, 11)]
        a.save_profiles("flipkart", rows)
        self.assertEqual([e["account"] for e in self.accounts()["flipkart"]], list(range(1, 11)))
        from accounts import profiles_for
        self.assertEqual(len([p for p in profiles_for("flipkart") if p.get("email") or p.get("login")]), 10)
        with self.assertRaises(a.SetupError):
            a.save_profiles("flipkart", rows + [{"account": 41, "login": "9876543211"}])

    def test_orders_accept_profile_10_and_refuse_41(self):
        import unified_automation as ua
        a.save_profiles("flipkart", [{"account": 10, "login": "9876543210"}])
        engine = ua.ENGINES["flipkart"]
        req = ua.validate_checkout_request(engine, "flipkart", {"product_name": "x", "payment_method": "upi", "account": 10, "quantity": 1})
        self.assertEqual(req["account"], 10)
        with self.assertRaises(ua.CheckoutRequestError):
            ua.validate_checkout_request(engine, "flipkart", {"product_name": "x", "payment_method": "upi", "account": 41, "quantity": 1})


class InboxButtonTests(TempFiles):
    """12 Dec 2026: Account Setup 'Open inbox' for Rediffmail profiles (Chrome is not really started)."""

    def test_state_and_open(self):
        a.save_profiles("flipkart", [{"account": 1, "login": "9876543210"}, {"account": 2, "login": "demo1@rediffmail.com"}])
        rows = a.overview()["stores"]["flipkart"]["profiles"]
        self.assertEqual(rows[0]["mailbox"], {"needed": False})
        self.assertTrue(rows[1]["mailbox"]["needed"])
        import otp_mailbox
        with patch.object(otp_mailbox, "profile_dir", return_value=self.tmp / "mb"), \
                patch("subprocess.Popen") as popen, patch.object(a.Path, "exists", return_value=True):
            res = a.open_mailbox("flipkart", 2)
        self.assertTrue(res["opened"])
        self.assertIn(otp_mailbox.INBOX_URL, popen.call_args[0][0])
        with self.assertRaises(a.SetupError):
            a.open_mailbox("flipkart", 1)  # a phone number has no inbox
        with self.assertRaises(a.SetupError):
            a.open_mailbox("flipkart", 9)  # not saved


class FullCardTests(unittest.TestCase):
    """16 Dec 2026 (owner): save the card once (name, number, expiry); the dashboard sees only the last 4; the number is
    kept when the dashboard saves the list again. 27 Dec 2026 (owner, Phase B): the CVV is saved with it too (more in
    test_cvv_saved.py)."""
    def setUp(self):
        import tempfile
        self.tmp = Path(tempfile.mkdtemp())
        self.old = (a.CARDS_LOCAL, os.environ.get("AUTOMATION_CARDS_FILE"))
        a.CARDS_LOCAL = self.tmp / "cards.local.json"
        os.environ["AUTOMATION_CARDS_FILE"] = str(a.CARDS_LOCAL)

    def tearDown(self):
        a.CARDS_LOCAL = self.old[0]
        if self.old[1] is None:
            os.environ.pop("AUTOMATION_CARDS_FILE", None)
        else:
            os.environ["AUTOMATION_CARDS_FILE"] = self.old[1]

    def test_save_mask_resave_and_saved_cvv(self):
        out = a.save_cards([{"label": "Test card", "name": "test user", "number": "4111 1111 1111 1111", "expiry": "12/30"}])
        shown = out["cards"][0]
        self.assertEqual((shown["last4"], shown["name"], shown["full_details"]), ("1111", "TEST USER", True))
        self.assertNotIn("number", shown)
        a.save_cards([{"label": "Renamed", "last4": "1111", "name": "TEST USER"}])  # dashboard sends it back masked
        stored = [c for c in card_vault.read_cards(a.CARDS_LOCAL, migrate=False) if not c.get("test")][0]
        self.assertEqual((stored["number"], stored["expiry"], stored["label"]), ("4111111111111111", "12/30", "Renamed"))
        self.assertNotIn("cvv", stored)
        # 27 Dec 2026 (owner, Phase B): a CVV sent with a full card is saved; the dashboard only learns cvv_saved
        out = a.save_cards([{"label": "Renamed", "name": "TEST USER", "number": "4111111111111111", "expiry": "12/30", "cvv": "321"}])
        self.assertNotIn("No CVV saved", out.get("notice", ""))  # 28 Dec 2026 (H9 F6): 4111 now carries the test-number notice
        shown = a.list_cards()[0]
        self.assertTrue(shown["cvv_saved"]); self.assertNotIn("cvv", shown)
        a.save_cards([{"label": "Again", "last4": "1111", "name": "TEST USER"}])  # resaved from the list: CVV kept
        raw = a.CARDS_LOCAL.read_text()
        # 28 Dec 2026: encrypted at rest. The encrypted text itself is random letters and digits and contains "321"
        # about once in 300 runs (macOS CI, 1 Jan 2027), so the CVV is looked for outside the encrypted values only.
        doc = json.loads(raw)
        self.assertTrue(all(str(c.get("secret", "")).startswith(("keyfile:", "dpapi:", "keychain:"))
                            for c in doc["cards"] if not c.get("test")), raw)
        for c in doc["cards"]:
            c.pop("secret", None)
        self.assertNotIn("321", json.dumps(doc))
        self.assertNotIn("cvv", json.dumps(doc).lower())
        self.assertNotIn("4111111111111111", raw)
        self.assertEqual([c.get("cvv") for c in card_vault.read_cards(a.CARDS_LOCAL, migrate=False)
                          if not c.get("test")], ["321"])
        for b in a.CARDS_LOCAL.parent.glob(a.CARDS_LOCAL.name + ".bak-*"):  # backups are encrypted too
            self.assertFalse(card_vault.is_plaintext_file(b), b.name)
            self.assertNotIn("4111111111111111", b.read_text())
        if sys.platform != "win32":  # Windows: icacls instead of mode bits (test_private_files)
            self.assertEqual(stat.S_IMODE(a.CARDS_LOCAL.stat().st_mode), 0o600)
            for b in a.CARDS_LOCAL.parent.glob(a.CARDS_LOCAL.name + ".bak-*"):  # backups are private too
                self.assertEqual(stat.S_IMODE(b.stat().st_mode), 0o600)
        from payment_systems.base_payment import get_configured_card, load_cards, card_has_full_details
        idx = next(i for i, c in enumerate(load_cards()) if c["last4"] == "1111" and not c.get("test"))
        class E: run_context = {"card_cvv": "123"}; imported_cards = []
        card = get_configured_card(E(), idx)
        self.assertTrue(card_has_full_details(card))
        self.assertEqual(card["cvv"], "123")  # a CVV given for this buy wins (memory only)
        class E2: run_context = {}; imported_cards = []
        self.assertEqual(get_configured_card(E2(), idx)["cvv"], "321")  # nothing typed: the saved CVV is filled in
        self.assertTrue(card_has_full_details(get_configured_card(E2(), idx)))
