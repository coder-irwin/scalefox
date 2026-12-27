"""Public app steps 6 + 7 (27 Dec 2026): one data root, nothing written outside it, /health reports the version, Chrome
is found on macOS / Windows / Linux, and no built-in person / locality decides a PIN or a GSTIN.
Temp folders only; no Chrome, store or real data folder is touched."""
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE / "automation"))
import tests_support  # noqa: F401,E402
import app_paths  # noqa: E402

ROOT_VARS = ("SALEFOX_DATA_DIR", "SCALEFOX_DATA_DIR")
FILE_VARS = ("AUTOMATION_ACCOUNTS_FILE", "AUTOMATION_PROFILE_ROOT", "AUTOMATION_ORDERS_LOG", "SALEFOX_TOKEN_FILE",
             "SALEFOX_EVIDENCE_DIR", "SALEFOX_SIGNIN_FILE", "SALEFOX_MAIL_ENV", "SALEFOX_MAILBOX_PROFILES",
             "SALEFOX_CONTACT_EMAILS", "SALEFOX_GUEST_CONTACT", "SALEFOX_CATALOG_DIR", "SALEFOX_DAILY_REPORT_DIR")


def clean_env(**extra):
    env = {k: v for k, v in os.environ.items() if k not in ROOT_VARS + FILE_VARS}
    env.update(extra)
    return mock.patch.dict(os.environ, env, clear=True)


class DataRootTests(unittest.TestCase):
    def test_order_of_the_root(self):
        with clean_env():
            self.assertEqual(app_paths.data_root(), HERE.parent / ".local-data")  # developer run: inside the repo
        with clean_env(SCALEFOX_DATA_DIR="/x/scale"):
            self.assertEqual(app_paths.data_root(), Path("/x/scale"))
        with clean_env(SCALEFOX_DATA_DIR="/x/scale", SALEFOX_DATA_DIR="/x/sale"):
            self.assertEqual(app_paths.data_root(), Path("/x/sale"))

    def test_every_default_is_under_the_root(self):
        with tempfile.TemporaryDirectory() as root, clean_env(SALEFOX_DATA_DIR=root):
            r = Path(root)
            expected = {
                app_paths.token_file(): r / "api_token",
                app_paths.accounts_file(): r / "accounts.json",
                app_paths.cards_file(): r / "cards" / "cards.local.json",
                app_paths.store_profile("reliance-digital", 1): r / "chrome-profiles" / "reliance-digital" / "account_1",
                app_paths.mailbox_profile_root(): r / "chrome-profiles" / "mailbox",
                app_paths.evidence_root(): r / "evidence",
                app_paths.orders_file(): r / "orders" / "orders.csv",
                app_paths.db_file(): r / "db" / "salefox.sqlite3",
                app_paths.signin_file(): r / "signin" / "signin_status.json",
                app_paths.mail_env_file(): r / "settings" / "mail.env",
                app_paths.contact_emails_file(): r / "accounts" / "contact_emails.json",
                app_paths.guest_contact_file(): r / "accounts" / "guest_contact.json",
                app_paths.catalog_dir(): r / "catalog",
                app_paths.daily_reports_dir(): r / "logs" / "daily_reports",
            }
            for got, want in expected.items():
                self.assertEqual(got, want)
            self.assertEqual(app_paths.evidence_day_dir().parent, r / "evidence")
            self.assertFalse(any(r.iterdir()), "reading a path never creates it")
            self.assertTrue(app_paths.data_dir("logs", create=True).is_dir())

    def test_explicit_overrides_still_win(self):
        with tempfile.TemporaryDirectory() as root, clean_env(SALEFOX_DATA_DIR=root, AUTOMATION_ACCOUNTS_FILE="/o/a.json",
                                                              SALEFOX_TOKEN_FILE="/o/t", AUTOMATION_PROFILE_ROOT="/o/p",
                                                              AUTOMATION_ORDERS_LOG="/o/o.csv", SALEFOX_EVIDENCE_DIR="/o/e"):
            self.assertEqual(app_paths.accounts_file(), Path("/o/a.json"))
            self.assertEqual(app_paths.token_file(), Path("/o/t"))
            self.assertEqual(app_paths.store_profile("amazon", 3), Path("/o/p/amazon/account_3"))
            self.assertEqual(app_paths.orders_file(), Path("/o/o.csv"))
            self.assertEqual(app_paths.evidence_root(), Path("/o/e"))

    def test_modules_follow_the_root(self):
        import accounts
        import order_log
        import run_journal
        import otp_mailbox
        import delivery_addresses
        import store_answers
        with tempfile.TemporaryDirectory() as root, clean_env(SALEFOX_DATA_DIR=root):
            for var in ("SALEFOX_JOURNAL_DIR", "SALEFOX_ADDRESSES", "SALEFOX_STORE_ANSWERS"):
                os.environ.pop(var, None)
            r = Path(root)
            self.assertEqual(accounts.accounts_file(), r / "accounts.json")
            self.assertEqual(order_log.orders_file(), r / "orders" / "orders.csv")
            self.assertEqual(run_journal._root(), r / "logs" / "journal")
            self.assertEqual(run_journal._evidence_dir().parent, r / "evidence")
            self.assertEqual(otp_mailbox.profile_dir("a@b.in"), r / "chrome-profiles" / "mailbox" / "a_at_b.in")
            self.assertEqual(delivery_addresses.path(), r / "accounts" / "delivery_addresses.json")
            self.assertEqual(store_answers._path(), r / "accounts" / "store_answers.json")

    def test_no_product_code_climbs_out_of_the_repo(self):
        """Scan: no parents[2+] from the backend folder, no home-folder data paths, no fixed drive letters."""
        import re
        bad = []
        pattern = re.compile(r"parents\[[2-9]\]|Path\.home\(\)|['\"]\.sale-fox['\"]|/Users/|(?<![A-Za-z])[A-Z]:\\{1,2}[A-Z][a-z]")
        for path in HERE.rglob("*.py"):
            rel = path.relative_to(HERE)
            if rel.parts[0] in (".venv", "venv", "__pycache__") or path.name.startswith(("test_", "tests_")):
                continue
            for n, line in enumerate(path.read_text(encoding="utf-8", errors="replace").splitlines(), 1):
                code = line.split("#", 1)[0]
                if pattern.search(code) and "chrome" not in code.lower():
                    bad.append(f"{rel}:{n}: {line.strip()[:100]}")
        self.assertEqual(bad, [])


class VersionAndHealthTests(unittest.TestCase):
    def test_version_from_the_version_file(self):
        with tempfile.TemporaryDirectory() as repo:
            with mock.patch.object(app_paths, "REPO_DIR", Path(repo)):
                self.assertEqual(app_paths.version(), "dev")
                (Path(repo) / "VERSION").write_text("1.4.2\n")
                self.assertEqual(app_paths.version(), "v1.4.2")  # the tag the updater expects
                (Path(repo) / "VERSION").write_text("v2.0.0")
                self.assertEqual(app_paths.version(), "v2.0.0")

    def test_health_is_public_and_reports_the_version(self):
        import app as appmod
        with mock.patch.object(app_paths, "version", return_value="v9.9.9"):
            r = appmod.app.test_client().get("/health", base_url="http://127.0.0.1:5077")  # no token
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.get_json()["status"], "ok")
        self.assertEqual(r.get_json()["version"], "v9.9.9")


class ChromeDiscoveryTests(unittest.TestCase):
    def setUp(self):
        import chrome_session
        self.cs = chrome_session

    def test_override_wins(self):
        self.assertEqual(self.cs.find_chrome_binary("Darwin", {"AUTOMATION_CHROME_BINARY": "/x/chrome"}), "/x/chrome")

    def test_macos(self):
        mac = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
        user = "/h/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
        self.assertEqual(self.cs.chrome_candidates("Darwin", {"HOME": "/h"}), [mac, user])
        self.assertEqual(self.cs.find_chrome_binary("Darwin", {"HOME": "/h"}, exists=lambda c: c == user), user)
        self.assertEqual(self.cs.find_chrome_binary("Darwin", {"HOME": "/h"}, exists=lambda c: False), mac)

    def test_windows(self):
        env = {"PROGRAMFILES": r"C:\Program Files", "PROGRAMFILES(X86)": r"C:\Program Files (x86)",
               "LOCALAPPDATA": r"C:\Users\u\AppData\Local"}
        cands = self.cs.chrome_candidates("Windows", env)
        self.assertEqual(cands[0], r"C:\Program Files\Google\Chrome\Application\chrome.exe")
        self.assertIn(r"C:\Users\u\AppData\Local\Google\Chrome\Application\chrome.exe", cands)
        self.assertEqual(len(cands), len(set(cands)))
        local = r"C:\Users\u\AppData\Local\Google\Chrome\Application\chrome.exe"
        self.assertEqual(self.cs.find_chrome_binary("Windows", env, exists=lambda c: c == local), local)

    def test_linux(self):
        if os.name == "nt":  # shutil.which on Windows only finds names with a PATHEXT extension (.exe ...)
            self.assertIn("/usr/bin/google-chrome", self.cs.chrome_candidates("Linux", {"PATH": ""}))
            self.skipTest("PATH lookup of an extension-less Linux binary is POSIX-only")
        with tempfile.TemporaryDirectory() as d:
            exe = Path(d) / "google-chrome-stable"
            exe.write_text("#!/bin/sh\n")
            exe.chmod(0o755)
            cands = self.cs.chrome_candidates("Linux", {"PATH": d})
            self.assertEqual(cands[0], str(exe))
            self.assertIn("/usr/bin/google-chrome", cands)
            self.assertEqual(self.cs.find_chrome_binary("Linux", {"PATH": d}), str(exe))


class NoBuiltInPersonTests(unittest.TestCase):
    def test_pin_comes_from_the_users_own_data(self):
        import delivery_addresses as da
        with tempfile.TemporaryDirectory() as d, clean_env(SALEFOX_ADDRESSES=str(Path(d) / "a.json")):
            os.environ.pop("AUTOMATION_DEFAULT_PINCODE", None)
            self.assertEqual(da.default_pincode(), "")                       # nothing saved: no built-in locality
            self.assertEqual(da.search_pincode("560001"), "560001")          # the request's own PIN
            self.assertEqual(da.search_pincode(), da.PRICE_CHECK_FALLBACK_PIN)  # price read only
            (Path(d) / "a.json").write_text(json.dumps([{"id": "1", "pincode": "400001"}]))
            self.assertEqual(da.default_pincode(), "400001")
            self.assertEqual(da.search_pincode(), "400001")
            os.environ["AUTOMATION_DEFAULT_PINCODE"] = "700001"
            self.assertEqual(da.default_pincode(), "700001")

    def test_delivery_pin_has_no_built_in_default(self):
        import unified_automation as ua
        with tempfile.TemporaryDirectory() as d, clean_env(SALEFOX_ADDRESSES=str(Path(d) / "a.json"),
                                                           SALEFOX_SIGNIN_FILE=str(Path(d) / "s.json")):
            os.environ.pop("AUTOMATION_DEFAULT_PINCODE", None)
            with mock.patch.dict(ua.CUSTOMER, {"pincode": ""}):
                self.assertEqual(ua._configured_pin(), "")
                (Path(d) / "a.json").write_text(json.dumps([{"id": "1", "pincode": "400001"}]))
                self.assertEqual(ua._configured_pin(), "400001")

    def test_flipkart_address_pick_has_no_locality_words(self):
        src = (HERE / "automation" / "unified_automation.py").read_text(encoding="utf-8").lower()
        for word in ("samplepur", "testapuri"):
            self.assertNotIn(f"|{word}", src)

    def test_gst_check_needs_a_saved_gstin(self):
        import price_breakdown
        from accounts import gst_check_char
        gstin = "27ABCDE1234F1Z"
        gstin += gst_check_char(gstin)
        with tempfile.TemporaryDirectory() as d, clean_env(AUTOMATION_ACCOUNTS_FILE=str(Path(d) / "accounts.json")):
            with self.assertRaises(RuntimeError):
                price_breakdown.gst_profile()
            (Path(d) / "accounts.json").write_text(json.dumps({"flipkart": [
                {"account": 1, "email": "9000000001"}, {"account": 3, "email": "9000000003", "gst_number": gstin}]}))
            self.assertEqual(price_breakdown.gst_profile(), (3, gstin))
            self.assertEqual(price_breakdown.gst_profile(3), (3, gstin))
            with self.assertRaises(RuntimeError):
                price_breakdown.gst_profile(1)
        import inspect
        self.assertIsNone(inspect.signature(price_breakdown.start_gst_check).parameters["gstin"].default)


class SavedSettingsTests(unittest.TestCase):
    def test_mail_env_and_cards_are_live_after_a_restart(self):
        import account_setup
        with tempfile.TemporaryDirectory() as d, clean_env(SALEFOX_MAIL_ENV=str(Path(d) / "mail.env")):
            for k in ("AUTOMATION_CARDS_FILE", "SMTP_HOST", "SMTP_USER"):
                os.environ.pop(k, None)
            (Path(d) / "mail.env").write_text("SMTP_HOST=smtp.example.com\nSMTP_USER=me@example.com\nbad line\n")
            cards = Path(d) / "cards.local.json"
            cards.write_text("[]")
            os.environ["SMTP_USER"] = "kept@example.com"  # an explicit value wins
            with mock.patch.object(account_setup, "CARDS_LOCAL", cards):
                got = account_setup.load_saved_settings()
            self.assertEqual(got, {"cards": True, "mail_keys": 1})
            self.assertEqual(os.environ["SMTP_HOST"], "smtp.example.com")
            self.assertEqual(os.environ["SMTP_USER"], "kept@example.com")
            self.assertEqual(os.environ["AUTOMATION_CARDS_FILE"], str(cards))


if __name__ == "__main__":
    unittest.main()
