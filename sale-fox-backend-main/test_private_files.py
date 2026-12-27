"""Private files go through oscompat (27 Dec 2026, step 8 follow-up wired in step 12-14): cards file + its backups,
mail.env, people.json, the address book and the API token are restricted with oscompat.restrict_to_current_user
(icacls on Windows, chmod 0600 elsewhere) AFTER the final write; atomic writes use oscompat.replace_file; the mailbox
window is started with oscompat.detached_kwargs(). Windows is simulated (oscompat.system patched, icacls captured)."""
import json
import os
import stat
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parent / "automation"))
import tests_support  # noqa: E402,F401
import oscompat  # noqa: E402
import account_setup as a  # noqa: E402


class PretendWindows(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="private_"))
        self.icacls = []

        def run(cmd, **kw):
            self.icacls.append(cmd)
            return MagicMock(returncode=0, stdout="processed 1 file", stderr="")
        self.patches = [patch.object(oscompat, "system", return_value="Windows"),
                        patch.object(oscompat.subprocess, "run", side_effect=run),
                        patch.dict(os.environ, {"USERNAME": "asha", "USERDOMAIN": "LAPTOP"})]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in self.patches:
            p.stop()

    def restricted(self):
        return [Path(c[1]).name for c in self.icacls]

    def assert_icacls(self, name):
        cmd = next(c for c in self.icacls if Path(c[1]).name == name)
        self.assertEqual(cmd[0], "icacls")
        self.assertEqual(cmd[2:], ["/inheritance:r", "/grant:r", "LAPTOP\\asha:F"])


class WindowsAclTests(PretendWindows):
    def test_cards_file_and_backups(self):
        cards = self.root / "cards.local.json"
        with patch.object(a, "CARDS_LOCAL", cards), patch.object(a, "TEST_CARDS", self.root / "none.json"), \
                patch.dict(os.environ, {"AUTOMATION_CARDS_FILE": str(cards)}):
            a.save_cards([{"label": "One", "last4": "4321", "name": "TEST USER"}])
            a.save_cards([{"label": "Two", "last4": "4321", "name": "TEST USER"}])  # second save makes a .bak first
        names = self.restricted()
        self.assert_icacls("cards.local.json")
        self.assertTrue(any(n.startswith("cards.local.json.bak-") for n in names), names)
        self.assertFalse((self.root / "cards.local.json.tmp").exists())

    def test_mail_env_people_and_addresses(self):
        with patch.dict(os.environ, {"SALEFOX_MAIL_ENV": str(self.root / "mail.env"),
                                     "SALEFOX_PEOPLE_FILE": str(self.root / "people.json"),
                                     "SALEFOX_ADDRESSES": str(self.root / "addresses.json"),
                                     "SMTP_HOST": "", "SMTP_USER": "", "SMTP_PASS": ""}):
            a.save_email("ops@example.com", "smtp.gmail.com", "587", "u@gmail.com", "abcd efgh")
            a._write_json(self.root / "people.json", {"people": []})
            import delivery_addresses
            delivery_addresses._write([{"id": "a1", "name": "Test"}])
        for name in ("mail.env", "people.json", "addresses.json"):
            self.assert_icacls(name)
        self.assertEqual(json.loads((self.root / "addresses.json").read_text())[0]["id"], "a1")

    def test_api_token(self):
        import security
        old = security.TOKEN_FILE
        security.TOKEN_FILE = self.root / "api_token"
        try:
            security.rotate_token()
        finally:
            security.TOKEN_FILE = old
            security._token_cache.clear()
        self.assert_icacls("api_token")

    def test_mailbox_window_is_detached_the_windows_way(self):
        import chrome_session
        import otp_mailbox
        with patch.object(a, "mailbox_login", return_value="someone@rediffmail.com"), \
                patch.object(otp_mailbox, "profile_dir", return_value=self.root / "mbox"), \
                patch.object(chrome_session, "find_chrome_binary", return_value=sys.executable), \
                patch("subprocess.Popen") as popen:
            a.open_mailbox("flipkart", 1)
        kw = popen.call_args[1]
        self.assertNotIn("start_new_session", kw)
        self.assertEqual(kw["creationflags"], oscompat.DETACHED_PROCESS | oscompat.CREATE_NEW_PROCESS_GROUP)


@unittest.skipIf(sys.platform == "win32", "POSIX mode bits")
class PosixModeTests(unittest.TestCase):
    def test_same_files_are_0600_here(self):
        root = Path(tempfile.mkdtemp(prefix="private_posix_"))
        with patch.dict(os.environ, {"SALEFOX_ADDRESSES": str(root / "addresses.json")}):
            import delivery_addresses
            delivery_addresses._write([])
        a._write_json(root / "people.json", {})
        for name in ("addresses.json", "people.json"):
            self.assertEqual(stat.S_IMODE((root / name).stat().st_mode), 0o600, name)


class AtomicWriteTests(unittest.TestCase):
    """The atomic writes named in the review go through oscompat.replace_file (retried on Windows)."""

    def test_writers_use_replace_file(self):
        root = Path(tempfile.mkdtemp(prefix="atomic_"))
        seen = []
        real = oscompat.replace_file

        def spy(src, dst, *args, **kw):
            seen.append(Path(dst).name)
            return real(src, dst, *args, **kw)
        with patch.object(oscompat, "replace_file", side_effect=spy), \
                patch.dict(os.environ, {"SALEFOX_SETTINGS_FILE": str(root / "settings.json"),
                                        "SALEFOX_ADDRESSES": str(root / "addresses.json"),
                                        "SALEFOX_STORE_ANSWERS": str(root / "answers.json")}):
            a._write_settings({"port": 5077})
            import delivery_addresses
            delivery_addresses._write([])
            import store_answers
            store_answers.record("flipkart", 1, "cod", 1, 1000, True, [], False, "p")
            with patch.object(store_answers, "_limits_path", return_value=root / "limits.json"):
                store_answers.save_item_limit("flipkart", "https://www.flipkart.com/x/p/itm1", "Phone", 2)
            import app as appmod
            with patch.object(appmod, "DATA_DIR", root / "catalog"):
                appmod._save_products("flipkart", [{"title": "Phone", "price": 1}], query="phone")
        for name in ("settings.json", "addresses.json", "answers.json", "limits.json", "flipkart_products.json",
                     "flipkart_products.csv"):
            self.assertIn(name, seen)
        self.assertTrue(any(n.startswith("flipkart_q_") for n in seen), seen)


if __name__ == "__main__":
    unittest.main()
