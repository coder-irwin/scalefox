"""Saved store sign-in passwords (28 Dec 2026, owner decision): encrypted at rest (credentials.py), API says saved
yes / no only, never in logs / journals / a Send-logs bundle / an API answer / an exception. Made-up passwords only."""
import io
import json
import logging
import os
import shutil
import stat
import sys
import tempfile
import time
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent / "automation"))
import tests_support  # noqa: E402
import activity_log as al  # noqa: E402
import credentials as cr  # noqa: E402
import secret_store as ss  # noqa: E402

PW = "Zq7-made-up-Pw!42"            # scan-secrets: allow (fake test value)
PW2 = "another made-up phrase 9#"   # scan-secrets: allow (fake test value)
CLIENT = {"username": "clientone", "role": "client"}


class CredBase(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="credentials_"))
        self.data = self.root / "data"
        self.data.mkdir()
        self.env = patch.dict(os.environ, {
            "SALEFOX_DATA_DIR": str(self.data), "SALEFOX_CREDENTIALS_FILE": "",
            "AUTOMATION_ACCOUNTS_FILE": str(self.data / "accounts.json"),
            "SALEFOX_ACTIVITY_DIR": str(self.data / "logs" / "activity"),
            "SALEFOX_JOURNAL_DIR": str(self.data / "logs" / "journal"),
            "SALEFOX_EVIDENCE_DIR": str(self.data / "evidence"),
            "SALEFOX_SETTINGS_FILE": str(self.data / "settings.json"),
            "SCALEFOX_LOGS_SAVE_DIR": str(self.root / "Downloads"),
            ss.KEY_FILE_ENV: str(self.root / "key" / "secret.key"), ss.BACKEND_ENV: "keyfile"})
        self.env.start()
        ss.reset_cache()
        al._state["disabled_until"] = 0.0
        cr._redaction_cache.update(key=None)

    def tearDown(self):
        self.env.stop()
        ss.reset_cache()
        cr._redaction_cache.update(key=None)
        shutil.rmtree(self.root, ignore_errors=True)

    def file(self) -> Path:
        return cr.credentials_file()

    def all_text_under(self, folder: Path) -> str:
        out = []
        for f in folder.rglob("*"):
            if f.is_file():
                if f.suffix == ".zip":
                    with zipfile.ZipFile(f) as z:
                        out += [z.read(n).decode("utf-8", "replace") for n in z.namelist()]
                else:
                    out.append(f.read_bytes().decode("utf-8", "replace"))
        return "\n".join(out)


class StoreTests(CredBase):
    def test_set_has_get_delete_list(self):
        self.assertFalse(cr.has_password("amazon", 1))
        self.assertEqual(cr.list_saved(), [])
        self.assertEqual(cr.set_password("amazon", 1, PW), {"store": "amazon", "account": 1, "saved": True})
        cr.set_password("Reliance Digital", "3", PW2)
        self.assertTrue(cr.has_password("amazon", 1))
        self.assertTrue(cr.has_password("reliance", 3))
        self.assertEqual(cr.get_password("amazon", 1), PW)
        self.assertEqual(cr.get_password("reliance", 3), PW2)
        self.assertEqual(cr.list_saved(), [{"store": "amazon", "account": 1, "saved": True},
                                           {"store": "reliance", "account": 3, "saved": True}])
        cr.set_password("amazon", 1, PW2)  # replaced
        self.assertEqual(cr.get_password("amazon", 1), PW2)
        self.assertTrue(cr.delete_password("amazon", 1))
        self.assertFalse(cr.delete_password("amazon", 1))
        self.assertFalse(cr.has_password("amazon", 1))
        with self.assertRaises(cr.PasswordNotSaved):
            cr.get_password("amazon", 1)

    def test_file_is_encrypted_and_private(self):
        cr.set_password("flipkart", 2, PW)
        raw = self.file().read_text(encoding="utf-8")
        self.assertNotIn(PW, raw)
        self.assertNotIn("made-up", raw)
        doc = json.loads(raw)
        self.assertEqual(doc["format"], cr.FORMAT)
        self.assertTrue(ss.is_protected(doc["passwords"]["flipkart:2"]["secret"]))
        self.assertEqual(self.file().parent, self.data / "accounts")
        self.assertFalse(list(self.file().parent.glob("*.tmp")))
        if os.name != "nt":
            self.assertEqual(stat.S_IMODE(self.file().stat().st_mode), 0o600)

    def test_bad_input_never_echoes_the_password(self):
        for store, account, value in (("amazon", 1, ""), ("amazon", 1, "   "), ("amazon", 0, PW), ("amazon", "x", PW),
                                      ("", 1, PW), ("amazon", 1, PW + "\n"), ("amazon", 1, "y" * 300)):
            with self.assertRaises(cr.CredentialError) as ctx:
                cr.set_password(store, account, value)
            self.assertNotIn(PW, str(ctx.exception))
        self.assertFalse(self.file().exists())

    def test_damaged_file_does_not_block_saving(self):
        self.file().parent.mkdir(parents=True, exist_ok=True)
        self.file().write_text("{not json", encoding="utf-8")
        self.assertFalse(cr.has_password("amazon", 1))
        self.assertEqual(cr.list_saved(), [])
        cr.set_password("amazon", 1, PW)
        self.assertEqual(cr.get_password("amazon", 1), PW)
        self.assertTrue(list(self.file().parent.glob(self.file().name + ".damaged-*")))

    def test_password_repr_is_masked(self):
        cr.set_password("amazon", 1, PW)
        value = cr.get_password("amazon", 1)
        self.assertIsInstance(value, str)
        self.assertEqual(str(value), PW)          # usable as the plain string (the filler types it)
        self.assertNotIn(PW, repr(value))
        self.assertNotIn(PW, repr({"pw": value}))

    def test_other_computer_says_reenter(self):
        cr.set_password("amazon", 1, PW)
        os.environ[ss.KEY_FILE_ENV] = str(self.root / "other" / "secret.key")
        ss.reset_cache()
        self.assertTrue(cr.has_password("amazon", 1))           # still listed as saved
        with self.assertRaises(cr.PasswordUnavailable) as ctx:
            cr.get_password("amazon", 1)
        self.assertIn("re-enter", str(ctx.exception))
        self.assertEqual(cr.unreadable(), [{"store": "amazon", "account": 1}])
        cr.set_password("amazon", 1, PW2)                       # re-entered on this computer
        self.assertEqual(cr.get_password("amazon", 1), PW2)


class ApiTests(CredBase):
    def setUp(self):
        super().setUp()
        (self.data / "accounts.json").write_text(json.dumps({
            "amazon": [{"account": 1, "email": "one@example.com", "owner": "admin"},
                       {"account": 2, "email": "two@example.com", "owner": "clientone"}]}), encoding="utf-8")
        import app as appmod
        self.appmod = appmod
        appmod.app.config.update(TESTING=True)
        self.c = tests_support.use_authed_client(appmod.app).test_client()

    def test_save_list_delete_routes_never_return_the_password(self):
        r = self.c.put("/api/setup/passwords/amazon/1", json={"password": PW})
        self.assertEqual(r.status_code, 200, r.get_json())
        self.assertEqual(r.get_json(), {"store": "amazon", "account": 1, "saved": True})
        bodies = [r.get_data(as_text=True)]
        r = self.c.get("/api/setup/passwords")
        self.assertEqual(r.get_json()["passwords"], [{"store": "amazon", "account": 1, "saved": True}])
        bodies.append(r.get_data(as_text=True))
        r = self.c.get("/api/setup/overview")
        bodies.append(r.get_data(as_text=True))
        profiles = {p["account"]: p for p in r.get_json()["stores"]["amazon"]["profiles"]}
        self.assertTrue(profiles[1]["password_saved"])
        self.assertFalse(profiles[2]["password_saved"])
        for bad in ({"password": ""}, {"password": 5}, {}, {"password": PW + "\n"}):
            r = self.c.put("/api/setup/passwords/amazon/1", json=bad)
            self.assertEqual(r.status_code, 400)
            bodies.append(r.get_data(as_text=True))
        self.assertEqual(self.c.put("/api/setup/passwords/nostore/1", json={"password": PW}).status_code, 400)
        r = self.c.put("/api/setup/passwords/amazon/7", json={"password": PW})  # no such profile
        self.assertEqual(r.status_code, 400)
        self.assertIn("Save this profile first", r.get_json()["error"])
        r = self.c.delete("/api/setup/passwords/amazon/1")
        self.assertEqual(r.get_json()["saved"], False)
        bodies.append(r.get_data(as_text=True))
        self.assertFalse(cr.has_password("amazon", 1))
        for body in bodies:
            self.assertNotIn(PW, body)

    def test_client_only_own_profiles(self):
        cr.set_password("amazon", 1, PW)
        with patch.object(self.appmod, "_user", return_value=CLIENT):
            self.assertEqual(self.c.put("/api/setup/passwords/amazon/1", json={"password": PW2}).status_code, 403)
            self.assertEqual(self.c.delete("/api/setup/passwords/amazon/1").status_code, 403)
            self.assertEqual(self.c.put("/api/setup/passwords/amazon/2", json={"password": PW2}).status_code, 200)
            rows = self.c.get("/api/setup/passwords").get_json()["passwords"]
        self.assertEqual(rows, [{"store": "amazon", "account": 2, "saved": True}])
        self.assertEqual(cr.get_password("amazon", 1), PW)

    def test_removed_profile_forgets_its_password(self):
        import account_setup
        cr.set_password("amazon", 2, PW)
        account_setup.save_profiles("amazon", [{"account": 1, "login": "one@example.com"}])
        self.assertFalse(cr.has_password("amazon", 2))

    def test_password_never_in_logs_journal_or_bundle(self):
        """Run the save through the API, then log the password every way a bug could, then grep every file."""
        import log_bundle as lb
        stream = io.StringIO()
        handler = logging.StreamHandler(stream)
        root = logging.getLogger()
        root.addHandler(handler)
        try:
            al.install_error_hooks()  # card / password filter on every root handler (app.log)
            self.assertEqual(self.c.put("/api/setup/passwords/amazon/1", json={"password": PW}).status_code, 200)
            log = logging.getLogger("signin-test")
            log.error("sign-in failed for amazon 1 with %s", PW)
            log.error("form data: %s", json.dumps({"login": "one@example.com", "secret_value": PW}))
            try:
                raise RuntimeError(f"typed {PW} into the box")
            except RuntimeError as exc:
                log.exception("filler crashed")
                al.error("signin filler", exc=exc)
            al.write("line", msg=f"profile 1 password {PW} typed", store="amazon")
            al.write("line", msg="url https://example.com/login?u=x&p=" + __import__("urllib.parse").parse.quote(PW))
            al.setup_event("password_saved", store="amazon", profile=1, note=PW)
            import run_journal

            class Engine:
                brand = "Amazon"
                state = {"account": 1}
                run_context = {}
            engine = Engine()
            run_journal.record(engine, "START", "run started")
            run_journal.record(engine, "ERROR", f"sign-in failed, typed {PW}")
            self.assertTrue(Path(engine._journal_path).is_file())
            (self.data / "logs" / "update.log").write_text(f"old line {PW}\n", encoding="utf-8")  # unredacted on disk
            out = lb.build_bundle(days=1, screenshots=False, out_dir=self.root / "bundles")
            self.assertTrue(Path(out["path"]).is_file())
        finally:
            root.removeHandler(handler)
        self.assertNotIn(PW, stream.getvalue())
        self.assertIn("[redacted]", stream.getvalue())
        activity = self.all_text_under(self.data / "logs" / "activity")
        self.assertTrue(activity)
        self.assertNotIn(PW, activity)
        self.assertNotIn(__import__("urllib.parse").parse.quote(PW, safe=""), activity)
        self.assertIn("password_saved", activity)
        journal = self.all_text_under(self.data / "logs" / "journal")
        self.assertIn("sign-in failed", journal)
        self.assertNotIn(PW, journal)
        bundle = self.all_text_under(self.root / "bundles")
        self.assertTrue(bundle)
        self.assertNotIn(PW, bundle)
        self.assertNotIn(PW, self.file().read_text())


if __name__ == "__main__":
    unittest.main()
