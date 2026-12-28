"""Cards encrypted at rest (28 Dec 2026, owner decision): card_vault is the one reader / writer of the cards file.

Saved file never shows number / expiry / name / CVV; the dashboard keeps getting masked data; payment code gets the
plain card in memory; an older plain file (and its plain backups) is encrypted on the first read; a file restored on
another computer / user says "re-enter the card" and never crashes. Public test card numbers only."""
import json
import logging
import os
import shutil
import stat
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent / "automation"))
import tests_support  # noqa: E402
import account_setup as a  # noqa: E402
import activity_log as al  # noqa: E402
import card_vault  # noqa: E402
import secret_store as ss  # noqa: E402
from payment_systems import base_payment as bp  # noqa: E402

VISA = "4242424242424242"
MC = "5200828282828210"
CVV = "999"
NAME = "MADEUP HOLDER"
EXPIRY = "11/31"
PLAIN_CARDS = [{"label": "Biz Visa", "name": NAME, "number": VISA, "expiry": EXPIRY, "cvv": CVV, "brand": "Visa"},
               {"label": "Store MC", "last4": "8210", "saved_on": {"amazon": [1]}}]


class VaultBase(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="card_vault_"))
        self.cards = self.root / "data" / "cards" / "cards.local.json"
        self.cards.parent.mkdir(parents=True)
        self.key = self.root / "key" / "secret.key"
        self.env = patch.dict(os.environ, {"AUTOMATION_CARDS_FILE": str(self.cards),
                                           "SALEFOX_DATA_DIR": str(self.root / "data"),
                                           ss.KEY_FILE_ENV: str(self.key), ss.BACKEND_ENV: "keyfile"})
        self.env.start()
        ss.reset_cache()
        self.p = [patch.object(a, "CARDS_LOCAL", self.cards), patch.object(a, "TEST_CARDS", self.root / "none.json")]
        for x in self.p:
            x.start()

    def tearDown(self):
        for x in self.p:
            x.stop()
        self.env.stop()
        ss.reset_cache()
        shutil.rmtree(self.root, ignore_errors=True)

    def assert_no_card_data(self, path: Path):
        raw = path.read_text(encoding="utf-8")
        for value in (VISA, MC, f'"{CVV}"', NAME, EXPIRY, '"cvv"', '"number"', '"expiry"'):
            self.assertNotIn(value, raw, f"{value!r} readable in {path.name}")

    def use_other_key(self):
        """As if the data folder was restored on another computer / Windows user."""
        os.environ[ss.KEY_FILE_ENV] = str(self.root / "other-computer" / "secret.key")
        ss.reset_cache()


class SaveAndReadTests(VaultBase):
    def test_saved_file_is_encrypted_dashboard_masked_payment_plain(self):
        out = a.save_cards([{"label": "Biz Visa", "name": NAME, "number": VISA, "expiry": EXPIRY, "cvv": CVV}])
        self.assert_no_card_data(self.cards)
        self.assertFalse(card_vault.is_plaintext_file(self.cards))
        doc = json.loads(self.cards.read_text())
        self.assertEqual(doc["format"], card_vault.FORMAT)
        self.assertEqual(doc["cards"][0]["last4"], "4242")
        self.assertTrue(ss.is_protected(doc["cards"][0]["secret"]))
        # the dashboard: last 4 + cvv_saved only
        shown = json.dumps(out) + json.dumps(a.list_cards())
        for value in (VISA, CVV):
            self.assertNotIn(value, shown)
        self.assertTrue(a.list_cards()[0]["cvv_saved"])
        # the payment code: the whole card, in memory
        card = bp.load_cards()[0]
        self.assertEqual((card["number"], card["expiry"], card["cvv"], card["name"]), (VISA, EXPIRY, CVV, NAME))
        self.assertNotIn(VISA, repr(card))      # a stray log line / traceback shows the last 4 only
        self.assertNotIn(CVV, str(card))
        self.assertIn("4242", repr(card))

        class E:
            run_context = {}
            imported_cards = []
        chosen = bp.get_configured_card(E(), 0)
        self.assertEqual(chosen["cvv"], CVV)
        self.assertNotIn(VISA, repr(chosen))
        if os.name != "nt":
            self.assertEqual(stat.S_IMODE(self.cards.stat().st_mode), 0o600)

    def test_backups_are_encrypted_and_pruned(self):
        for i in range(a.CARD_BACKUPS_KEPT + 2):
            a.save_cards([{"label": f"Visa {i}", "name": NAME, "number": VISA, "expiry": EXPIRY, "cvv": CVV}])
        backups = list(self.cards.parent.glob(self.cards.name + ".bak-*"))
        self.assertTrue(backups)
        self.assertLessEqual(len(backups), a.CARD_BACKUPS_KEPT)
        for b in backups:
            self.assert_no_card_data(b)
        self.assertFalse(list(self.cards.parent.glob("*.tmp")))

    def test_round_trip_keeps_every_field(self):
        card_vault.write_cards(self.cards, PLAIN_CARDS)
        self.assertEqual(card_vault.read_cards(self.cards), PLAIN_CARDS)
        self.assert_no_card_data(self.cards)


class MigrationTests(VaultBase):
    def plant_plain(self):
        self.cards.write_text(json.dumps(PLAIN_CARDS), encoding="utf-8")
        old = self.cards.with_name(self.cards.name + ".bak-20261201-000000")
        old.write_text(json.dumps(PLAIN_CARDS), encoding="utf-8")
        tmp = self.cards.with_name(self.cards.name + ".tmp")
        tmp.write_text(json.dumps(PLAIN_CARDS), encoding="utf-8")
        return old, tmp

    def test_plain_file_and_backups_encrypted_on_first_read(self):
        old, tmp = self.plant_plain()
        cards = bp.load_cards()  # the payment code's first read
        self.assertEqual(cards[0]["number"], VISA)
        self.assertEqual(cards[0]["cvv"], CVV)
        self.assertTrue(cards[1]["store_saved_only"])
        self.assert_no_card_data(self.cards)
        self.assert_no_card_data(old)
        self.assertFalse(tmp.exists())
        self.assertEqual(card_vault.read_cards(old, migrate=False), PLAIN_CARDS)  # the backup still restores
        self.assertEqual(card_vault.read_cards(self.cards, migrate=False), PLAIN_CARDS)
        if os.name != "nt":
            for f in (self.cards, old):
                self.assertEqual(stat.S_IMODE(f.stat().st_mode), 0o600)

    def test_app_start_encrypts(self):
        self.plant_plain()
        with patch.dict(os.environ, {}):
            os.environ.pop("AUTOMATION_CARDS_FILE")
            a.load_saved_settings()
        self.assert_no_card_data(self.cards)

    def test_failed_encryption_keeps_the_old_file_working(self):
        self.cards.write_text(json.dumps(PLAIN_CARDS), encoding="utf-8")
        before = self.cards.read_bytes()
        with patch.object(ss, "protect", side_effect=ss.SecretStoreError("no key")):
            self.assertEqual(card_vault.read_cards(self.cards), PLAIN_CARDS)
        self.assertEqual(self.cards.read_bytes(), before)
        card_vault.read_cards(self.cards)  # next read: encrypted
        self.assert_no_card_data(self.cards)

    def test_bundled_test_cards_file_is_never_rewritten(self):
        bundled = card_vault.BUNDLED_TEST_CARDS
        if not bundled.is_file():
            self.skipTest("no dummy_cards.json")
        before = bundled.read_bytes()
        try:
            card_vault.read_cards(bundled)
            self.assertEqual(bundled.read_bytes(), before)
        finally:
            if bundled.read_bytes() != before:
                bundled.write_bytes(before)

    def test_backup_of_a_plain_file_is_never_plain(self):
        self.cards.write_text(json.dumps(PLAIN_CARDS), encoding="utf-8")
        dest = card_vault.backup(self.cards)
        self.assert_no_card_data(dest)


class OtherComputerTests(VaultBase):
    """A data folder restored for another user / computer: the cards cannot be decrypted -> re-enter, never a crash."""

    def test_reenter_notice_payment_fallback_and_token_kept(self):
        a.save_cards([{"label": "Biz Visa", "name": NAME, "number": VISA, "expiry": EXPIRY, "cvv": CVV}])
        original = json.loads(self.cards.read_text())["cards"][0]["secret"]
        self.use_other_key()
        shown = a.list_cards()
        self.assertEqual(shown[0]["last4"], "4242")
        self.assertTrue(shown[0]["needs_reentry"])
        self.assertFalse(shown[0]["full_details"])
        self.assertIn("re-enter", a.cards_reentry_notice(shown))
        cards = bp.load_cards()  # never raises
        self.assertEqual((cards[0]["number"], cards[0]["last4"], cards[0]["store_saved_only"]), ("", "4242", True))
        self.assertNotIn(card_vault.LOCKED_KEY, cards[0])
        out = a.save_cards([{"label": "Renamed", "last4": "4242"}])   # re-saved from the list on this computer
        self.assertIn("re-enter", out.get("notice", ""))
        self.assertEqual(json.loads(self.cards.read_text())["cards"][0]["secret"], original)  # kept as it was
        # back on the original computer the card is whole again
        os.environ[ss.KEY_FILE_ENV] = str(self.key)
        ss.reset_cache()
        self.assertEqual(bp.load_cards()[0]["number"], VISA)

    def test_reentering_on_the_new_computer_replaces_it(self):
        a.save_cards([{"label": "Biz Visa", "name": NAME, "number": VISA, "expiry": EXPIRY, "cvv": CVV}])
        self.use_other_key()
        a.save_cards([{"label": "Biz Visa", "name": NAME, "number": VISA, "expiry": EXPIRY, "cvv": "123"}])
        self.assertEqual(bp.load_cards()[0]["cvv"], "123")
        self.assertFalse(a.list_cards()[0]["needs_reentry"])

    def test_updater_style_backup_and_restore(self):
        """updater/update.py copies the data root byte for byte; the encrypted file survives (same user)."""
        a.save_cards([{"label": "Biz Visa", "name": NAME, "number": VISA, "expiry": EXPIRY, "cvv": CVV}])
        backup = self.root / "backup-copy"
        shutil.copytree(self.root / "data", backup)
        self.cards.unlink()
        shutil.copy2(backup / "cards" / "cards.local.json", self.cards)
        self.assertEqual(bp.load_cards()[0]["cvv"], CVV)
        self.use_other_key()
        self.assertTrue(a.list_cards()[0]["needs_reentry"])

    def test_setup_api_says_reenter(self):
        a.save_cards([{"label": "Biz Visa", "name": NAME, "number": VISA, "expiry": EXPIRY, "cvv": CVV}])
        self.use_other_key()
        from app import app
        app.config.update(TESTING=True)
        c = tests_support.use_authed_client(app).test_client()
        r = c.get("/api/setup/overview")
        self.assertEqual(r.status_code, 200)
        self.assertTrue(r.get_json()["cards"][0]["needs_reentry"])
        r = c.get("/api/setup/status")
        self.assertEqual(r.status_code, 200, r.get_json())


class LogMaskingTests(VaultBase):
    def test_saved_cvv_still_masked_from_the_encrypted_file(self):
        a.save_cards([{"label": "Biz Visa", "name": NAME, "number": VISA, "expiry": EXPIRY, "cvv": "321"}])
        al._saved_cvv_cache.update(key=None)
        self.assertIn("321", al.saved_cvvs())
        self.assertNotIn("321", al.redact("card payment: typed 321 in the box"))

    def test_logging_while_reading_cards_does_not_deadlock(self):
        al.install_error_hooks()
        a.save_cards([{"label": "Biz Visa", "name": NAME, "number": VISA, "expiry": EXPIRY, "cvv": CVV}])
        al._saved_cvv_cache.update(key=None)
        logging.getLogger("card-vault").warning("card payment step %s", "x")  # goes through the card filter
        self.assertEqual(bp.load_cards()[0]["cvv"], CVV)


@unittest.skipUnless(os.name == "nt", "Windows DPAPI (runs on the Windows CI)")
class DpapiCardsTests(VaultBase):
    def setUp(self):
        super().setUp()
        os.environ[ss.BACKEND_ENV] = ""  # the real Windows scheme

    def test_cards_saved_with_dpapi(self):
        a.save_cards([{"label": "Biz Visa", "name": NAME, "number": VISA, "expiry": EXPIRY, "cvv": CVV}])
        self.assertTrue(json.loads(self.cards.read_text())["cards"][0]["secret"].startswith(ss.DPAPI_PREFIX))
        self.assert_no_card_data(self.cards)
        self.assertEqual(bp.load_cards()[0]["cvv"], CVV)

    def test_dpapi_blob_from_another_user_says_reenter(self):
        a.save_cards([{"label": "Biz Visa", "name": NAME, "number": VISA, "expiry": EXPIRY, "cvv": CVV}])
        with patch.object(ss, "_dpapi_unprotect", side_effect=ss.SecretUnavailable("another Windows user")):
            self.assertTrue(a.list_cards()[0]["needs_reentry"])
            self.assertTrue(bp.load_cards()[0]["store_saved_only"])


if __name__ == "__main__":
    unittest.main()
