"""'Send logs to developer' (27 Dec 2026, public app step 10): bundle contents, second-pass redaction, senders, routes
(admin only) and the app keeping working when the log folder is read-only. Temporary data roots only; no network."""
import io
import json
import os
import stat
import sys
import tempfile
import time
import unittest
import zipfile
from datetime import datetime, timedelta
from pathlib import Path, PurePosixPath, PureWindowsPath
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent / "automation"))
import tests_support  # noqa: E402
import activity_log as al  # noqa: E402
import log_bundle as lb  # noqa: E402

TODAY = time.strftime("%Y-%m-%d")
OLD = (datetime.now() - timedelta(days=10)).strftime("%Y-%m-%d")
SECRETS = ("482910", "9876543210", "4111111111111111", "hunter2", "ravi.kumar@gmail.com", "sk-abcdef1234567890",  # scan-secrets: allow (fake test value)
           "Flat 4B", "tok-SECRET-1")
CLIENT = {"username": "clientone", "role": "client"}


class TempRoot(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="s10_bundle_"))
        self.data = self.root / "data"
        self.save = self.root / "Downloads"
        self.env = patch.dict(os.environ, {
            "SALEFOX_DATA_DIR": str(self.data), "SALEFOX_EVIDENCE_DIR": str(self.data / "evidence"),
            "SALEFOX_JOURNAL_DIR": str(self.data / "logs" / "journal"), "SCALEFOX_LOGS_SAVE_DIR": str(self.save),
            "SALEFOX_SETTINGS_FILE": str(self.data / "settings.json"),
            "AUTOMATION_ACCOUNTS_FILE": str(self.data / "accounts.json")})
        self.env.start()
        # 29 Dec 2026: environment.json probes (PowerShell / launchctl ...) are tested in test_log_bundle_env
        self.facts = patch.object(lb, "environment_facts", return_value={"os_name": "test"})
        self.facts.start()
        self.addCleanup(self.facts.stop)
        for var in ("SALEFOX_ACTIVITY_DIR", "SCALEFOX_HOME"):
            os.environ.pop(var, None)
        al._state["disabled_until"] = 0.0
        self.logs = self.data / "logs"
        (self.logs / "activity").mkdir(parents=True)

    def tearDown(self):
        for f in [self.root, *self.root.rglob("*")]:
            try:
                os.chmod(f, 0o700 if f.is_dir() else 0o600)
            except OSError:
                pass
        self.env.stop()
        al._state["disabled_until"] = 0.0

    def plant(self):
        """Files as an older version / another program might have left them: NOT redacted on disk."""
        raw = ('{"ts": "t", "event": "line", "msg": "OTP is 482910 for 9876543210 card 4111111111111111 '
               'order OD432112345678901234 total ₹74,999 PIN 560001"}\n')
        (self.logs / "activity" / f"{TODAY}.jsonl").write_text(raw + "not json password=hunter2\n", encoding="utf-8")
        (self.logs / "activity" / f"{OLD}.jsonl").write_text('{"event": "line", "msg": "old day"}\n', encoding="utf-8")
        (self.logs / "update.log").write_text("checking release\nAuthorization: Bearer tok-SECRET-1\n", encoding="utf-8")
        (self.logs / "update.log.1").write_text("older update for ravi.kumar@gmail.com\n", encoding="utf-8")  # scan-secrets: allow (fake test value)
        (self.logs / "launcher.log").write_text("started app; api_key=sk-abcdef1234567890\n", encoding="utf-8")
        (self.logs / "app.log").write_text("x" * (lb.APP_LOG_TAIL + 5000) + "\n[Amazon] delivering to address: "
                                           "'Flat 4B, MG Road, Bengaluru 560001'\n", encoding="utf-8")
        j = self.logs / "journal" / TODAY
        j.mkdir(parents=True)
        (j / "amazon_101010_p1.jsonl").write_text(
            '{"level": "ERROR", "msg": "cvv 123 typed"}\n'
            # 27 Dec 2026: a failure screenshot is packed only when its journal FAILURE record says "not a payment step"
            '{"level": "FAILURE", "msg": "Add to Cart did not respond", "page": "product", '
            '"url": "https://www.amazon.in/dp/B0TEST", "screenshot": "101010_amazon_failure_p1.png"}\n', encoding="utf-8")
        ev = self.data / "evidence"
        for day in (TODAY, OLD):
            (ev / day).mkdir(parents=True)
            (ev / day / f"101010_amazon_failure_p1.png").write_bytes(b"\x89PNG fake " + day.encode())
        (ev / TODAY / "101010_amazon_cart.png").write_bytes(b"\x89PNG not a failure")
        (self.data / "settings.json").write_text(json.dumps({
            "schema_version": 1, "port": 5077, "api_token": "tok-SECRET-1", "smtp": {"password": "hunter2", "host": "smtp.x"},
            "log_destination": {"url": "", "token": "tok-SECRET-1"}, "setup_wizard": {"step": "cards"}}), encoding="utf-8")

    def open_zip(self, path):
        z = zipfile.ZipFile(path)
        return z, {n: z.read(n) for n in z.namelist()}


class Bundle(TempRoot):
    def test_contents_and_second_pass_redaction(self):
        self.plant()
        built = lb.build_bundle(days=7)
        z, files = self.open_zip(built["path"])
        names = set(files)
        for want in ("system.json", "settings.json", "MANIFEST.json", f"activity/{TODAY}.jsonl",
                     f"journal/{TODAY}/amazon_101010_p1.jsonl", "logs/update.log", "logs/update.log.1",
                     "logs/launcher.log", "logs/app.log", f"screenshots/{TODAY}/101010_amazon_failure_p1.png"):
            self.assertIn(want, names)
        self.assertNotIn(f"activity/{OLD}.jsonl", names)                    # older than the chosen days
        self.assertNotIn(f"screenshots/{OLD}/101010_amazon_failure_p1.png", names)
        self.assertFalse(any("cart.png" in n for n in names))                # failure screenshots only
        everything = b"\n".join(v for k, v in files.items() if not k.endswith(".png")).decode("utf-8")
        for secret in SECRETS:
            self.assertNotIn(secret, everything, secret)
        act = files[f"activity/{TODAY}.jsonl"].decode()
        self.assertNotIn("OD432112345678901234", act)   # 29 Dec 2026 (G10): order id -> store prefix + last 4
        self.assertIn("OD…1234", act)
        self.assertIn("₹74,999", act)                     # amount kept
        self.assertIn("PIN 560001", act)                  # postal PIN kept
        self.assertIn("98******10", act)
        self.assertIn("****XXXX", act)                    # 29 Dec 2026 (G10): not even the last 4 digits
        self.assertIn("[street hidden] 560001", files["logs/app.log"].decode())
        self.assertLessEqual(len(files["logs/app.log"]), lb.APP_LOG_TAIL)
        manifest = json.loads(files["MANIFEST.json"])
        self.assertGreaterEqual(manifest["redacted_lines_second_pass"], 5)
        self.assertEqual(len(manifest["days"]), 7)
        system = json.loads(files["system.json"])
        self.assertEqual(system["app_version"], "dev" if not (Path(lb.app_paths.REPO_DIR) / "VERSION").exists()
                         else lb.app_paths.version())
        for key in ("os", "python", "chrome", "days"):
            self.assertIn(key, system)
        settings = json.loads(files["settings.json"])
        self.assertNotIn("api_token", settings)
        self.assertNotIn("password", settings["smtp"])
        self.assertNotIn("token", settings["log_destination"])
        self.assertEqual(settings["setup_wizard"], {"step": "cards"})
        self.assertTrue(Path(built["path"]).parent == self.logs / "bundles")

    def test_home_folder_and_names_hidden_everywhere(self):
        # 28 Dec 2026 (step-15 fix): data_root / install_root / log lines showed the account name, a folder path was
        # turned into 'e-comm [redacted]', and an address label carried the receiver's name and street
        home_like = "/Users/someone/e-comm automation/analysis/s15"
        (self.logs / "update.log").write_text(f"INFO uv venv --python 3.12 {home_like}/Scalefox/venv-v0.1.1\n",
                                              encoding="utf-8")
        (self.logs / "activity" / f"{TODAY}.jsonl").write_text(json.dumps({
            "event": "setup", "action": "address_saved", "label": "Testraj - Samplepur Road, Testapuri 110001",
            "pincode": "110001"}) + "\n", encoding="utf-8")
        j = self.logs / "journal" / TODAY
        j.mkdir(parents=True)
        (j / "samsung_1_p1.jsonl").write_text(json.dumps({"msg": "typed", "name": "Testraj Singh"}) + "\n",
                                              encoding="utf-8")
        (self.data / "settings.json").write_text(json.dumps({"install_root": f"{home_like}/Scalefox"}), encoding="utf-8")
        # PurePosixPath: the same POSIX path on a Windows host too (Path would give '\\Users\\someone\\...')
        with patch.object(lb.app_paths, "data_root", return_value=PurePosixPath(f"{home_like}/ScalefoxData")):
            system = lb.system_info([TODAY])
        real_system_info = lb.system_info
        with patch.object(lb, "system_info", side_effect=lambda days: system):
            built = lb.build_bundle(days=1, screenshots=False)
        self.assertIs(real_system_info, lb.system_info)
        z, files = self.open_zip(built["path"])
        everything = b"\n".join(files.values()).decode("utf-8")
        self.assertNotIn("/Users/someone", everything)
        self.assertNotIn("Testraj", everything)
        self.assertNotIn("Samplepur", everything)
        self.assertNotIn("[redacted]", json.loads(files["system.json"])["data_root"])
        self.assertEqual(json.loads(files["system.json"])["data_root"], "~/e-comm automation/analysis/s15/ScalefoxData")
        self.assertEqual(json.loads(files["settings.json"])["install_root"], "~/e-comm automation/analysis/s15/Scalefox")
        self.assertIn("~/e-comm automation/analysis/s15/Scalefox/venv-v0.1.1", files["logs/update.log"].decode())
        self.assertIn("110001", files[f"activity/{TODAY}.jsonl"].decode())  # PIN code kept
        self.assertIn("T*** S***", files[f"journal/{TODAY}/samsung_1_p1.jsonl"].decode())

    def test_windows_home_hidden_on_any_host(self):
        # 27 Dec 2026 (Windows CI): a Windows data root keeps its shape and loses the account name (space included)
        win_root = PureWindowsPath(r"C:\Users\Asha Rao\AppData\Local\ScalefoxData")
        (self.data / "settings.json").write_text(json.dumps({"install_root": r"C:\Users\Asha Rao\AppData\Local\Scalefox"}),
                                                 encoding="utf-8")
        with patch.object(lb.app_paths, "data_root", return_value=win_root):
            system = lb.system_info([TODAY])
        with patch.object(lb, "system_info", side_effect=lambda days: system):
            built = lb.build_bundle(days=1, screenshots=False)
        z, files = self.open_zip(built["path"])
        self.assertNotIn("Asha", b"\n".join(files.values()).decode("utf-8"))
        self.assertEqual(json.loads(files["system.json"])["data_root"], r"~\AppData\Local\ScalefoxData")
        self.assertEqual(json.loads(files["settings.json"])["install_root"], r"~\AppData\Local\Scalefox")

    def test_same_version_as_health(self):
        import app as appmod
        c = tests_support.use_authed_client(appmod.app).test_client()
        self.assertEqual(c.get("/health").get_json()["version"], lb.system_info([TODAY])["app_version"])

    def test_without_screenshots_and_day_range(self):
        self.plant()
        _, files = self.open_zip(lb.build_bundle(days=30, screenshots=False)["path"])
        self.assertFalse(any(n.startswith("screenshots/") for n in files))
        self.assertIn(f"activity/{OLD}.jsonl", files)
        self.assertEqual(lb.chosen_days(0), [TODAY])
        self.assertEqual(len(lb.chosen_days(99)), lb.MAX_DAYS)

    def test_screenshot_cap(self):
        ev = self.data / "evidence" / TODAY
        ev.mkdir(parents=True)
        j = self.logs / "journal" / TODAY
        j.mkdir(parents=True)
        for i in range(5):
            (ev / f"10101{i}_croma_failure_p1.png").write_bytes(b"x" * 400)
            with open(j / "croma_101010_p1.jsonl", "a", encoding="utf-8") as fh:
                fh.write(json.dumps({"level": "FAILURE", "msg": "stuck", "page": "cart", "url": "https://www.croma.com/cart",
                                     "screenshot": f"10101{i}_croma_failure_p1.png"}) + "\n")
        with patch.object(lb, "SCREENSHOT_MAX_TOTAL", 1000):
            built = lb.build_bundle(days=1)
        _, files = self.open_zip(built["path"])
        self.assertEqual(sum(1 for n in files if n.startswith("screenshots/")), 2)
        self.assertEqual(sum(1 for s in built["skipped"] if "screenshot" in s), 3)

    def test_summary_lists_groups_and_destination(self):
        self.plant()
        s = lb.summary(7)
        groups = {g["id"]: g for g in s["groups"]}
        self.assertEqual(groups["activity"]["files"], 1)
        self.assertEqual(groups["screenshots"]["files"], 1)
        self.assertIn("update", groups)
        self.assertEqual(s["destination"]["method"], "save")
        self.assertTrue(any("CVV" in r for r in s["removed"]))

    def test_prunes_old_bundles(self):
        for _ in range(5):
            lb.build_bundle(days=1)
        self.assertEqual(len(list((self.logs / "bundles").glob("*.zip"))), lb.KEEP_BUNDLES)
        self.assertEqual(list((self.logs / "bundles").glob("*.part")), [])

    def test_redact_text_jsonl_keeps_clean_lines(self):
        text = '{"a": 1, "msg": "fine"}\n{"msg": "OTP 482910"}\n'
        out, changed = lb.redact_text(text, "jsonl")
        self.assertEqual(changed, 1)
        self.assertEqual(out.splitlines()[0], '{"a": 1, "msg": "fine"}')
        self.assertNotIn("482910", out)


class Senders(TempRoot):
    def make_zip(self):
        p = self.root / "scalefox-logs-test.zip"
        with zipfile.ZipFile(p, "w") as z:
            z.writestr("a.txt", "hello")
        return p

    def test_interface(self):
        for cls in (lb.SaveToDownloadsSender, lb.UploadSender):
            self.assertTrue(issubclass(cls, lb.Sender))
            self.assertTrue(callable(getattr(cls, "send")))
        with self.assertRaises(NotImplementedError):
            lb.Sender().send(Path("x"))

    def test_save_to_downloads(self):
        p = self.make_zip()
        r1 = lb.SaveToDownloadsSender().send(p)
        r2 = lb.SaveToDownloadsSender().send(p)
        self.assertTrue(r1["ok"] and r2["ok"])
        self.assertEqual(Path(r1["path"]).parent, self.save)
        self.assertNotEqual(r1["path"], r2["path"])  # never overwrites
        self.assertEqual(zipfile.ZipFile(r1["path"]).read("a.txt"), b"hello")

    def test_downloads_folder_choice(self):
        os.environ.pop("SCALEFOX_LOGS_SAVE_DIR")
        home = self.root / "home"
        (home / "Desktop").mkdir(parents=True)
        with patch.dict(os.environ, {"HOME": str(home), "USERPROFILE": str(home)}):
            self.assertEqual(lb.downloads_dir(), home / "Desktop")
            (home / "Downloads").mkdir()
            self.assertEqual(lb.downloads_dir(), home / "Downloads")

    def test_save_failure_is_reported(self):
        blocker = self.root / "file"
        blocker.write_text("x")
        r = lb.SaveToDownloadsSender(blocker / "sub").send(self.make_zip())
        self.assertFalse(r["ok"])
        self.assertIn("Could not save", r["error"])

    def test_upload_disabled_without_https_url(self):
        for url in ("", "http://example.com/upload", "ftp://x", None):
            s = lb.UploadSender(url)
            self.assertFalse(s.enabled)
            with patch("urllib.request.urlopen") as op:
                r = s.send(self.make_zip())
                op.assert_not_called()
            self.assertFalse(r["ok"])
        self.assertIsInstance(lb.get_sender({}), lb.SaveToDownloadsSender)
        self.assertIsInstance(lb.get_sender({"log_destination": "http://x"}), lb.SaveToDownloadsSender)
        self.assertIsInstance(lb.get_sender({"log_destination": "https://logs.example.com/u"}), lb.UploadSender)
        self.assertIsInstance(lb.get_sender({"log_destination": {"url": "https://x/u", "token": "t"}}), lb.UploadSender)

    def test_upload_multipart_post(self):
        seen = {}

        class Resp(io.BytesIO):
            status = 201

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

        def fake_urlopen(req, timeout):
            seen.update(url=req.full_url, method=req.get_method(), headers=dict(req.header_items()), body=req.data,
                        timeout=timeout)
            return Resp(b'{"id": "abc"}')
        p = self.make_zip()
        with patch("urllib.request.urlopen", fake_urlopen):
            r = lb.UploadSender("https://logs.example.com/upload", token="tkn").send(p)
        self.assertTrue(r["ok"])
        self.assertEqual((seen["url"], seen["method"]), ("https://logs.example.com/upload", "POST"))
        self.assertIn("multipart/form-data; boundary=", seen["headers"]["Content-type"])
        self.assertEqual(seen["headers"]["Authorization"], "Bearer tkn")
        self.assertIn(b'name="file"; filename="scalefox-logs-test.zip"', seen["body"])
        self.assertIn(p.read_bytes(), seen["body"])

    def test_upload_failure_falls_back_to_save(self):
        import urllib.error
        (self.data / "settings.json").write_text(json.dumps({"log_destination": "https://logs.example.com/u"}))
        with patch("urllib.request.urlopen", side_effect=urllib.error.URLError("offline")):
            out = lb.send_bundle(days=1)
        self.assertFalse(out["result"]["ok"])
        self.assertIn("offline", out["result"]["error"])
        self.assertTrue(out["result"]["fallback"]["ok"])
        self.assertTrue(Path(out["result"]["fallback"]["path"]).is_file())
        self.assertNotIn("path", out["bundle"])

    def test_custom_sender(self):
        class Memory(lb.Sender):
            name = "memory"
            got = []

            def send(self, zip_path):
                self.got.append(Path(zip_path).name)
                return {"ok": True, "method": self.name}
        out = lb.send_bundle(days=2, sender=Memory())
        self.assertEqual(out["result"], {"ok": True, "method": "memory"})
        self.assertEqual(Memory.got, [out["bundle"]["name"]])


class Routes(TempRoot):
    def client(self):
        import app as appmod
        appmod.app.config.update(TESTING=True)
        return appmod, tests_support.use_authed_client(appmod.app).test_client()

    def test_admin_only(self):
        appmod, c = self.client()
        with patch.object(appmod, "_user", return_value=CLIENT):
            self.assertEqual(c.get("/api/logs/summary").status_code, 403)
            self.assertEqual(c.get("/api/logs/bundle").status_code, 403)
            self.assertEqual(c.post("/api/logs/send", json={}).status_code, 403)
        self.assertEqual(list(self.save.glob("*")) if self.save.exists() else [], [])
        import flask.testing
        anon = flask.testing.FlaskClient(appmod.app)
        self.assertEqual(anon.get("/api/logs/bundle", base_url="http://127.0.0.1:5077").status_code, 401)

    def test_bundle_send_summary(self):
        self.plant()
        _, c = self.client()
        r = c.get("/api/logs/summary?days=3&screenshots=0")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(len(r.get_json()["days"]), 3)
        self.assertFalse(r.get_json()["screenshots"])
        r = c.get("/api/logs/bundle?days=2")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.mimetype, "application/zip")
        self.assertIn("attachment", r.headers["Content-Disposition"])
        z = zipfile.ZipFile(io.BytesIO(r.data))
        r.close()
        self.assertIn(f"activity/{TODAY}.jsonl", z.namelist())
        body = b"".join(z.read(n) for n in z.namelist() if not n.endswith(".png")).decode()
        self.assertFalse([s for s in SECRETS if s in body])
        r = c.post("/api/logs/send", json={"days": 1, "screenshots": False})
        self.assertEqual(r.status_code, 200, r.get_json())
        out = r.get_json()
        self.assertTrue(out["result"]["ok"])
        saved = Path(out["result"]["path"])
        self.assertEqual(saved.parent, self.save)
        self.assertFalse(any(n.startswith("screenshots/") for n in zipfile.ZipFile(saved).namelist()))
        events = [e["event"] for e in al.read_records([TODAY])]
        self.assertIn("logs_sent", events)

    def test_setup_actions_logged_names_only(self):
        from accounts import gst_check_char
        gstin = "07ABCDE1234F1Z"
        gstin += gst_check_char(gstin)
        appmod, c = self.client()
        import account_setup
        with patch.object(account_setup, "single_user_mode", return_value=True):
            r = c.put("/api/setup/profiles/amazon", json={"profiles": [
                {"account": 1, "label": "Main", "login": "9876543210"},
                {"account": 2, "label": "Biz", "login": "ravi.kumar@gmail.com", "gst_number": gstin,  # scan-secrets: allow (fake test value)
                 "business_name": "Biz Pvt Ltd"}]})
            self.assertEqual(r.status_code, 200, r.get_json())
            r = c.put("/api/setup/profiles/amazon", json={"profiles": [{"account": 2, "label": "Biz", "gst_number": gstin,
                                                                         "business_name": "Biz Pvt Ltd"}]})
            self.assertEqual(r.status_code, 200, r.get_json())
            c.put("/api/setup/profiles/amazon", json={"profiles": [{"account": 1, "login": "bad login"}]})
        recs = [e for e in al.read_records([TODAY]) if e["event"] == "setup"]
        acts = [(e["action"], e.get("profile")) for e in recs]
        self.assertIn(("profile_added", 1), acts)
        self.assertIn(("profile_added", 2), acts)
        self.assertIn(("gst_saved", 2), acts)
        self.assertIn(("profile_removed", 1), acts)
        self.assertEqual(acts.count(("gst_saved", 2)), 1)  # unchanged GST is not logged again
        failed = [e for e in recs if e.get("ok") is False]
        self.assertEqual(failed[-1]["status"], 400)
        raw = (self.logs / "activity" / f"{TODAY}.jsonl").read_text()
        for value in ("9876543210", "ravi.kumar@gmail.com", gstin):  # scan-secrets: allow (fake test value)
            self.assertNotIn(value, raw)


@unittest.skipIf(os.name == "nt" or (hasattr(os, "geteuid") and os.geteuid() == 0), "POSIX permissions")
class ReadOnlyLogFolder(TempRoot):
    def test_app_keeps_working(self):
        appmod, c = Routes.client(self)
        from unified_automation import ENGINES
        os.chmod(self.logs / "activity", stat.S_IRUSR | stat.S_IXUSR)
        t0 = time.time()
        self.assertEqual(c.get("/health").status_code, 200)
        engine = next(iter(ENGINES.values()))
        for _ in range(50):
            engine.log("still working with a read-only log folder", "INFO")
        self.assertTrue(engine.get_status()["logs"][-1].endswith("still working with a read-only log folder"))
        self.assertEqual(c.get("/api/setup/first-run").status_code, 200)
        self.assertEqual(c.post("/api/setup/addresses", json={}).status_code, 400)
        self.assertEqual(c.get("/api/logs/summary").status_code, 200)
        self.assertLess(time.time() - t0, 10)
        self.assertEqual(list((self.logs / "activity").iterdir()), [])

    def test_whole_logs_folder_read_only(self):
        appmod, c = Routes.client(self)
        os.chmod(self.logs / "activity", 0o500)
        os.chmod(self.logs, 0o500)
        self.assertEqual(c.get("/health").status_code, 200)
        r = c.post("/api/logs/send", json={"days": 1})
        self.assertEqual(r.status_code, 500)               # a clear error, not a crash
        self.assertIn("Could not build", r.get_json()["error"])
        self.assertEqual(c.get("/health").status_code, 200)


if __name__ == "__main__":
    unittest.main()
