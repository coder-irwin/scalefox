"""Activity log + redaction (27 Dec 2026, public app step 9). Every test uses its own temporary data root."""
import json
import logging
import os
import stat
import sys
import tempfile
import threading
import time
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent / "automation"))
import tests_support  # noqa: E402,F401  (throwaway data root before anything reads app_paths)
import activity_log as al  # noqa: E402

R = al.redact
SMOKE = True  # redaction is safety-critical: CI and the updater self-test run this module as a smoke test


class RedactSecrets(unittest.TestCase):
    def test_passwords(self):
        for text in ("password: hunter2", "password=hunter2", "Password = hunter2", "pwd: hunter2",
                     "smtp_app_password=abcd efgh", "the password is hunter2", "passcode: 99xx"):
            self.assertNotIn("hunter2", R(text), text)
            self.assertIn("[redacted]", R(text), text)
        self.assertEqual(R('{"password": "my pass word", "user": "bob"}'), '{"password": "[redacted]", "user": "bob"}')  # scan-secrets: allow (fake test value)
        self.assertEqual(R("password: 'a b c' next"), "password: '[redacted]' next")  # scan-secrets: allow (fake test value)

    def test_otp_phrases(self):
        cases = {
            "OTP is 482910": "OTP is [otp]",
            "Your OTP: 4829": "Your OTP: [redacted]",
            "otp=48291077": "otp=[redacted]",
            "Enter the one-time password 739201 to continue": "Enter the one-time password [otp] to continue",
            "verification code 123456": "verification code [otp]",
            "Security code: 5521": "Security code: [cvv]",
            "482910 is your OTP for Amazon": "[otp] is your OTP for Amazon",
            "739201 is the verification code": "[otp] is the verification code",
            "Use code 9182 to sign in": "Use code [otp] to sign in",
            "Your login code is 55123": "Your login code is [otp]",
            "OTP for ₹1,499 is 482910": "OTP for ₹1,499 is [otp]",
            "PIN 4821": "PIN [otp]",
            "OTP is 482910, then continue": "OTP is [otp], then continue",
            "OTP is 482910.": "OTP is [otp].",
            "Sent, 482910 is your OTP": "Sent, [otp] is your OTP",
            "OTP for 1,49,999 order": "OTP for 1,49,999 order",
            "code 12.5000 units": "code 12.5000 units",
            "OTP sent for the card ending 1234": "OTP sent for the card ending 1234",
            "OTP is [otp], card ****1111": "OTP is [otp], card ****1111",
        }
        for text, want in cases.items():
            self.assertEqual(R(text), want, text)

    def test_cvv_and_upi_pin(self):
        self.assertEqual(R("CVV 123"), "CVV [cvv]")
        self.assertEqual(R("cvv: 1234"), "cvv: [redacted]")
        self.assertEqual(R("card verification code 987"), "card verification code [cvv]")
        self.assertEqual(R("UPI PIN 1234"), "UPI PIN [pin]")
        self.assertEqual(R("upi pin: 123456"), "upi pin: [pin]")
        self.assertEqual(R("MPIN 4321"), "MPIN [pin]")
        self.assertEqual(R("ATM PIN 0000"), "ATM PIN [pin]")
        self.assertEqual(R('{"upi_pin": "4321", "card_cvv": "123"}'), '{"upi_pin": "[redacted]", "card_cvv": "[redacted]"}')

    def test_tokens_cookies_headers(self):
        self.assertEqual(R("Authorization: Bearer abc.def.ghi"), "Authorization: [redacted]")
        self.assertEqual(R("authorization=Basic dXNlcjpwYXNz"), "authorization=[redacted]")
        self.assertEqual(R("Cookie: session=abc; csrftoken=zz"), "Cookie: [redacted]")
        self.assertEqual(R("Set-Cookie: sid=XYZ123; Path=/"), "Set-Cookie: [redacted]")
        self.assertEqual(R("X-SaleFox-Token: 0123abcd"), "X-SaleFox-Token: [redacted]")
        self.assertEqual(R("headers={'Authorization': 'Bearer tok123'}"), "headers={'Authorization': '[redacted]'}")
        self.assertEqual(R("sent Bearer abcdefghijklmnop"), "sent Bearer [redacted]")
        jwt = "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTYifQ.SflKxwRJSMeKKF2QT4fwpMeJf36POk6yJV_adQssw5c"  # scan-secrets: allow (fake test value)
        self.assertEqual(R(f"jwt {jwt} end"), "jwt [redacted] end")
        self.assertEqual(R("key ghp_ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789"), "key [redacted]")  # scan-secrets: allow (fake test value)
        self.assertEqual(R("aws AKIAIOSFODNN7EXAMPLE"), "aws [redacted]")  # scan-secrets: allow (fake test value)
        self.assertEqual(R("token=abc123XYZ&x=1"), "token=[redacted]&x=1")
        self.assertEqual(R("api_key: sk-1234567890abcdef"), "api_key: [redacted]")
        self.assertEqual(R("https://x.com/cb?code=abcd1234&state=zz"), "https://x.com/cb?code=[redacted]&state=[redacted]")
        self.assertEqual(R("blob Ab3dEf6hIj9kLmN0pQrStUvWxYz12345678 end"), "blob [redacted] end")
        self.assertEqual(R('"api_token": "abcdef"'), '"api_token": "[redacted]"')  # scan-secrets: allow (fake test value)

    def test_prose_is_not_over_redacted(self):
        for text in ("Basic information about the product", "Token of appreciation", "Signed in; the session started",
                     "Cookie banner closed", "Password field filled by the person (value never read)",
                     "status code 5000", "Checking the OTP box", "Enter the 6-digit code", "Account 2 profile 3"):
            self.assertEqual(R(text), text, text)


class RedactCardsPhonesEmails(unittest.TestCase):
    def test_luhn_card_numbers_masked_keep_last4(self):
        self.assertEqual(R("card 4111 1111 1111 1111 exp"), "card ****1111 exp")
        self.assertEqual(R("card 4111-1111-1111-1111"), "card ****1111")
        self.assertEqual(R("pan 5555555555554444."), "pan ****4444.")
        self.assertEqual(R("amex 3782 822463 10005"), "amex ****0005")
        self.assertEqual(R("rupay 6011111111111117"), "rupay ****1117")
        self.assertEqual(R('{"number": "4000123412341234"}').count("****"), 0 if not al._luhn("4000123412341234") else 1)

    def test_non_luhn_and_last4_kept(self):
        self.assertEqual(R("Card ending 1234 chosen"), "Card ending 1234 chosen")
        self.assertEqual(R("card ••1111"), "card ••1111")
        self.assertEqual(R("ref 4111111111111112"), "ref 4111111111111112")  # fails Luhn
        self.assertEqual(R("****1111"), "****1111")

    def test_order_ids_never_masked(self):
        for text in ("Order ID OD432112345678901234 placed", "Amazon order 403-1234567-1234567", "Croma SOA122367184807",
                     "Order # EC265343195137", "JioMart Order ID 17679709101494874A", "order_id=JM6B18543401ECF970C8",
                     "Order ID 4111111111111111 confirmed", "Order No. 9876543210", "IMEI 490154203237518",  # scan-secrets: allow (fake test value)
                     "tracking AWB 1234567890123", "Order ID: 1234567890123456"):
            self.assertEqual(R(text), text, text)

    def test_amounts_never_masked(self):
        for text in ("Total ₹74,999 for 2 units", "₹1,23,456.50 payable", "Rs. 9876543210", "INR 4111111111111111",
                     "price ₹139900", "Rs 1499 OTP"):
            self.assertEqual(R(text), text, text)

    def test_phones_masked(self):
        self.assertEqual(R("call 9876543210"), "call 98******10")
        self.assertEqual(R("+91 98765 43210"), "+91 98******10")
        self.assertEqual(R("+91-9876543210"), "+91-98******10")
        self.assertEqual(R("Login ID 9876543210"), "Login ID 98******10")
        self.assertEqual(R('{"email": "9000000022"}'), '{"email": "90******22"}')
        self.assertEqual(R("OTP sent to 9876543210"), "OTP sent to 98******10")
        self.assertEqual(R("not a phone 5876543210"), "not a phone 5876543210")

    def test_emails_masked(self):
        self.assertEqual(R("mail ravi.kumar@gmail.com"), "mail ra***@gmail.com")  # scan-secrets: allow (fake test value)
        self.assertEqual(R("a@x.in"), "a***@x.in")
        self.assertEqual(R("ab@rediffmail.com sent"), "a***@rediffmail.com sent")  # scan-secrets: allow (fake test value)
        self.assertEqual(R("logs to ops+scalefox@example.co.in"), "logs to op***@example.co.in")  # scan-secrets: allow (fake test value)


class RedactAddresses(unittest.TestCase):
    def test_postal_pin_codes_kept(self):
        for text in ("delivery PIN 110001", "Set the Croma delivery PIN to 400001: ok", "PIN code 560001",
                     "pincode: 110001", "Reliance delivers to the 560001 address.", '{"pin": "110001"}',
                     "Reliance location 'Bengaluru 560001'"):
            self.assertEqual(R(text), text, text)

    def test_street_lines_masked_pin_kept(self):
        self.assertEqual(R("Delivering to the address Amazon shows: Ravi, Flat 4B, MG Road, Bengaluru 560001"),
                         "Delivering to the address Amazon shows: [street hidden] 560001")
        self.assertEqual(R("delivering to its own saved address: 'Flat 4B, Rose Apts, MG Road, Bengaluru 560001'."),
                         "delivering to its own saved address: '[street hidden] 560001'.")
        self.assertEqual(R("12, Sector 5, Near City Mall, Gurugram 122001 today"), "[street hidden] 122001 today")
        self.assertEqual(R("Address stage note: element not clickable"), "Address stage note: element not clickable")

    def test_redact_obj_keys(self):
        obj = {"address": "Flat 4B, MG Road, Bengaluru 560001", "line1": "12 Park St", "pincode": "560001",
               "password": "x", "cvv": "123", "pin": "4321", "label": "Home", "phone": "9876543210",
               "nested": [{"token": "abc", "msg": "OTP is 123456"}], "otp_required": True, "count": 3}
        out = al.redact_obj(obj)
        self.assertEqual(out["address"], "[street hidden] 560001")
        self.assertEqual(out["line1"], "[street hidden]")
        self.assertEqual(out["pincode"], "560001")
        self.assertEqual((out["password"], out["cvv"], out["pin"]), ("[redacted]",) * 3)
        self.assertEqual(out["label"], "Home")
        self.assertEqual(out["phone"], "98******10")
        self.assertEqual(out["nested"], [{"token": "[redacted]", "msg": "OTP is [otp]"}])
        self.assertIs(out["otp_required"], True)
        self.assertEqual(out["count"], 3)

    def test_secret_key_names(self):
        for key in ("password", "smtp_pass", "api_token", "apiKey", "X-SaleFox-Token", "cookie", "card_cvv", "upi_pin",
                    "cardPin", "pin", "otp", "session_id", "client_secret", "authorization", "card_number"):
            self.assertTrue(al.is_secret_key(key), key)
        for key in ("pincode", "pin_code", "PinCode", "label", "store", "shipping", "port",
                    "number_of_units", "status", "email"):
            self.assertFalse(al.is_secret_key(key), key)


class RedactHomeNamesLabels(unittest.TestCase):
    """28 Dec 2026 (step-15 fix): home folder -> '~' everywhere (also another account's / a faked HOME), folder paths
    are not taken for secrets, receiver names -> initials, address labels hidden like street lines (PIN kept)."""

    def test_any_home_folder_becomes_tilde(self):
        self.assertEqual(R("/Users/someone/e-comm automation/analysis/public_release/s15/ScalefoxData"),
                         "~/e-comm automation/analysis/public_release/s15/ScalefoxData")
        self.assertEqual(R("INFO uv venv --python 3.12 /Users/someone/Scalefox/venv-v0.1.1"),
                         "INFO uv venv --python 3.12 ~/Scalefox/venv-v0.1.1")
        self.assertEqual(R('  File "/home/someone/Scalefox/releases/v0.1.2/app.py", line 3'),
                         '  File "~/Scalefox/releases/v0.1.2/app.py", line 3')
        self.assertEqual(R(r"C:\Users\Asha Rao\AppData\Local\ScalefoxData\logs"), r"~\AppData\Local\ScalefoxData\logs")
        self.assertEqual(R("c:/Users/someone/AppData"), "~/AppData")
        for kept in ("/Users/Shared/Scalefox", "https://example.com/Users/abc", "~/ScalefoxData"):
            self.assertEqual(R(kept), kept)

    @unittest.skipIf(os.name == "nt", "POSIX home lookup (pwd); Windows variant below")
    def test_real_home_is_hidden_even_when_HOME_points_elsewhere(self):
        # SMOKE module: the updater self-test runs this on Windows too, so `pwd` is imported only on POSIX
        import pwd
        real = pwd.getpwuid(os.getuid()).pw_dir
        with patch.dict(os.environ, {"HOME": "/tmp/fakehome"}):
            self.assertEqual(R(f"{real}/ScalefoxData"), "~/ScalefoxData")

    @unittest.skipUnless(os.name == "nt", "Windows home lookup (USERPROFILE)")
    def test_windows_profile_is_hidden_even_when_HOME_points_elsewhere(self):
        real = os.environ.get("USERPROFILE") or os.path.expanduser("~")
        with patch.dict(os.environ, {"HOME": r"C:\fakehome"}):
            self.assertEqual(R(real + r"\AppData\Local\ScalefoxData"), r"~\AppData\Local\ScalefoxData")

    def test_paths_are_not_redacted_as_secrets(self):
        self.assertEqual(R("automation/analysis/public_release/s15/ScalefoxData"),
                         "automation/analysis/public_release/s15/ScalefoxData")
        self.assertEqual(R("releases/v0.1.2/sale-fox-backend-main/app.py"), "releases/v0.1.2/sale-fox-backend-main/app.py")
        self.assertEqual(R("aB3dE5fG7h/J9kL1mN3pQ5rS7tU9vW1xY3zA5bC"), "[redacted]")  # base64-like: still a secret
        self.assertEqual(R("x aB3dE5fG7hJ9kL1mN3pQ5rS7tU9vW1xY3zA5 y"), "x [redacted] y")

    def test_names_and_address_labels_in_records(self):
        out = al.redact_obj({"event": "setup", "action": "address_saved", "ok": True,
                             "label": "Testraj - Samplepur Road, Testapuri 110001", "pincode": "110001"})
        self.assertEqual(out["label"], "[street hidden] 110001")
        self.assertEqual(out["pincode"], "110001")
        out = al.redact_obj({"address": {"name": "Testraj Singh", "receiver_name": "Asha Rao", "line1": "Flat 4, MG Road",
                                         "label": "Home", "pincode": "411001"}, "store": "amazon"})
        self.assertEqual(out["address"]["name"], "T*** S***")
        self.assertEqual(out["address"]["receiver_name"], "A*** R***")
        self.assertEqual(out["address"]["label"], "Home")  # a generic label says nothing about the person
        self.assertEqual(out["address"]["pincode"], "411001")
        self.assertEqual(al.redact_obj(out), out)  # idempotent
        # a profile label is not an address record: kept
        self.assertEqual(al.redact_obj({"action": "profile_added", "label": "Samsung main"})["label"], "Samsung main")

    def test_inline_street_with_one_comma(self):
        self.assertEqual(R("Testraj - Samplepur Road, Testapuri 110001"), "[street hidden] 110001")
        self.assertEqual(R("Galaxy S25, 128 GB | 12 GB, Navy"), "Galaxy S25, 128 GB | 12 GB, Navy")
        self.assertEqual(R("Delivery to 110001: Priority Delivery"), "Delivery to 110001: Priority Delivery")


class RedactProperties(unittest.TestCase):
    def test_idempotent_and_safe(self):
        samples = ["OTP is 482910, card 4111 1111 1111 1111, call 9876543210, mail ravi@gmail.com, password: x",  # scan-secrets: allow (fake test value)
                   "Authorization: Bearer abc.def.ghi", "address: Flat 1, MG Road, Pune 411001", "₹1,499 order OD1234567890123456789"]
        for s in samples:
            once = R(s)
            self.assertEqual(R(once), once, s)
        self.assertIsNone(R(None))
        self.assertEqual(R(12345), 12345)
        self.assertEqual(R(""), "")

    def test_home_folder_hidden(self):
        home = os.path.expanduser("~")
        self.assertEqual(R(f"{home}/ScalefoxData/logs"), "~/ScalefoxData/logs")

    def test_long_line_is_fast(self):
        text = ("Flat 4B, MG Road, " * 200) + " 9876543210 " + ("x, " * 1500)
        t0 = time.time()
        out = R(text)
        self.assertLess(time.time() - t0, 2.0)
        self.assertNotIn("9876543210", out)

    def test_redaction_bug_never_leaks(self):
        with patch.object(al, "_redact", side_effect=RuntimeError("boom")):
            self.assertEqual(R("OTP 123456"), "[redaction failed; line dropped]")


class FakeEngine:
    def __init__(self, brand="Reliance Digital"):
        self.brand = brand
        self.state = {"account": 2}
        self.run_context = {"account": 2, "payment_method": "cod", "quantity": 3, "rehearsal": False, "batch": ""}


class TempRoot(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="s9_activity_"))
        self.env = patch.dict(os.environ, {"SALEFOX_DATA_DIR": str(self.root)})
        self.env.start()
        os.environ.pop("SALEFOX_ACTIVITY_DIR", None)
        al._state["disabled_until"] = 0.0
        self.folder = self.root / "logs" / "activity"

    def tearDown(self):
        for f in self.root.rglob("*"):
            try:
                os.chmod(f, 0o700 if f.is_dir() else 0o600)
            except OSError:
                pass
        os.chmod(self.root, 0o700)
        self.env.stop()
        al._state["disabled_until"] = 0.0

    def records(self):
        return al.read_records([time.strftime("%Y-%m-%d")])


class Writing(TempRoot):
    def test_write_redacts_before_disk(self):
        self.assertTrue(al.write("line", msg="OTP is 482910 for 9876543210, card 4111111111111111, password=hunter2"))
        raw = (self.folder / f"{time.strftime('%Y-%m-%d')}.jsonl").read_text(encoding="utf-8")
        for secret in ("482910", "9876543210", "4111111111111111", "hunter2"):
            self.assertNotIn(secret, raw)
        rec = json.loads(raw.splitlines()[0])
        self.assertEqual(rec["event"], "line")
        self.assertIn("ts", rec)

    def test_engine_run_lifecycle(self):
        e = FakeEngine()
        al.engine_line(e, "INFO", "a line before the run")
        al.engine_line(e, "START", "Launching Reliance Digital checkout for Account 2...")
        al.engine_line(e, "ACTION", "Typed the delivery PIN 560001")
        e2 = FakeEngine("Amazon")
        al.engine_line(e2, "START", "Launching Amazon checkout")
        try:
            raise ValueError("boom 9876543210")
        except ValueError:
            al.engine_line(e, "ERROR", "Automation failed: boom")
        al.run_end(e, "completed", "Order placed", "Order ID 403-1234567-1234567 confirmed")
        al.run_end(e, "completed", "again", "")  # once per run
        recs = self.records()
        events = [r["event"] for r in recs]
        self.assertEqual(events.count("run_start"), 2)
        self.assertEqual(events.count("run_end"), 1)
        start = next(r for r in recs if r["event"] == "run_start" and r["store"] == "reliance")
        self.assertEqual((start["profile"], start["method"], start["quantity"]), (2, "cod", 3))
        lines = [r for r in recs if r["event"] == "line" and r["store"] == "reliance"]
        self.assertEqual(lines[0]["run"][0], "x")                  # before any START
        self.assertEqual({r["run"] for r in lines[1:]}, {start["run"]})
        self.assertEqual(lines[2]["msg"], "Typed the delivery PIN 560001")
        err = next(r for r in recs if r.get("level") == "ERROR")
        self.assertIn("ValueError", err["traceback"])
        self.assertNotIn("9876543210", err["traceback"])
        end = next(r for r in recs if r["event"] == "run_end")
        self.assertEqual((end["result"], end["order_id"], end["run"]), ("completed", "403-1234567-1234567", start["run"]))
        self.assertIsInstance(end["duration_s"], float)
        other = [r for r in recs if r.get("store") == "amazon"]
        self.assertTrue(all(r["run"] != start["run"] for r in other))

    def test_app_setup_error_events(self):
        al.app_event("app_start", port="5077")
        al.setup_event("cards_saved", cards=[{"label": "Biz", "last4": "1234"}])
        try:
            raise KeyError("x")
        except KeyError as exc:
            al.error("route", "failed for ravi@gmail.com", exc)  # scan-secrets: allow (fake test value)
        recs = self.records()
        self.assertEqual([r["event"] for r in recs], ["app_start", "setup", "error"])
        self.assertIn("version", recs[0])
        self.assertEqual(recs[1]["cards"], [{"label": "Biz", "last4": "1234"}])
        self.assertIn("KeyError", recs[2]["traceback"])
        self.assertEqual(recs[2]["msg"], "failed for ra***@gmail.com")

    def test_logging_and_thread_hooks(self):
        al.install_error_hooks()
        al.install_error_hooks()  # idempotent
        root = logging.getLogger()
        self.assertEqual(sum(1 for h in root.handlers if getattr(h, "_scalefox_activity", False)), 1)
        try:
            raise RuntimeError("logged failure")
        except RuntimeError:
            logging.getLogger("some.module").exception("it failed for 9876543210")
        t = threading.Thread(target=lambda: 1 / 0, name="worker-x")
        with patch("sys.stderr"):
            t.start()
            t.join()
        recs = [r for r in self.records() if r["event"] == "error"]
        self.assertTrue(any(r["where"] == "some.module" and "RuntimeError" in r["traceback"] for r in recs))
        self.assertTrue(any(r["where"] == "thread worker-x" and "ZeroDivisionError" in r["traceback"] for r in recs))
        self.assertFalse(any("9876543210" in json.dumps(r) for r in recs))

    def test_day_cap(self):
        with patch.object(al, "MAX_DAY_BYTES", 600):
            for i in range(30):
                al.write("line", msg=f"line {i} " + "x" * 50)
        recs = self.records()
        self.assertEqual(recs[-1]["event"], "cap_reached")
        self.assertLess(len(recs), 30)

    def test_day_cap_counts_bytes_not_characters(self):
        """27 Dec 2026 (first real Windows CI run): the cap must hold in BYTES with multi-byte text, and lines are
        written with a bare LF on every OS, so the file never passes the cap without the cap_reached marker."""
        with patch.object(al, "MAX_DAY_BYTES", 700):
            for i in range(30):
                al.write("line", msg=f"line {i} " + "\u20b9" * 40)  # 3 bytes per character in UTF-8
        recs = self.records()
        self.assertEqual(recs[-1]["event"], "cap_reached")
        day_file = self.folder / f"{time.strftime('%Y-%m-%d')}.jsonl"
        data = day_file.read_bytes()
        self.assertNotIn(b"\r\n", data)
        last_line = data.rstrip(b"\n").rsplit(b"\n", 1)[-1]
        self.assertLess(len(data) - len(last_line) - 1, 700)  # everything before the marker stayed under the cap

    def test_signin_watch(self):
        path = self.root / "signin" / "signin_status.json"
        path.parent.mkdir(parents=True)
        al._state["signin"] = None
        path.write_text(json.dumps({"amazon:1": {"signed_in": False}, "croma:2": {"signed_in": True}}))
        al.watch_signin_once()  # baseline
        path.write_text(json.dumps({"amazon:1": {"signed_in": True}, "croma:2": {"signed_in": False}}))
        al.watch_signin_once()
        recs = [(r["action"], r["store"], r["profile"]) for r in self.records() if r["event"] == "setup"]
        self.assertEqual(recs, [("signin_detected", "amazon", "1"), ("signed_out_detected", "croma", "2")])


class EnginePrintRedacted(TempRoot):
    """AutomationEngine.log prints every line to stdout (the launcher writes it to data/logs/app.log): redacted too."""

    def engine(self):
        from unified_automation import AutomationEngine
        return AutomationEngine("Amazon", "https://www.amazon.in/", "amazon")

    def printed(self, engine, message, level="INFO"):
        import contextlib
        import io
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            engine.log(message, level)
        return out.getvalue()

    def test_print_is_redacted(self):
        e = self.engine()
        text = self.printed(e, "Card 4111 1111 1111 1111, OTP is 482910, mail ravi.kumar@gmail.com, call 9876543210, "  # scan-secrets: allow (fake test value)
                               "order 403-1234567-1234567 for ₹74,999", "ACTION")
        for secret in ("4111 1111 1111 1111", "482910", "ravi.kumar@gmail.com", "9876543210"):  # scan-secrets: allow (fake test value)
            self.assertNotIn(secret, text)
        for kept in ("[Amazon]", "[ACTION]", "****1111", "OTP is [otp]", "ra***@gmail.com", "98******10",
                     "403-1234567-1234567", "₹74,999"):
            self.assertIn(kept, text)
        # the dashboard's own in-memory list is unchanged (the person sees their own screen)
        self.assertIn("ravi.kumar@gmail.com", e.get_status()["logs"][-1])  # scan-secrets: allow (fake test value)

    def test_redaction_error_drops_the_line_and_logging_goes_on(self):
        e = self.engine()
        with patch.object(al, "redact", side_effect=RuntimeError("boom")):
            text = self.printed(e, "OTP is 482910")
        self.assertNotIn("482910", text)
        self.assertIn("[redaction failed; line dropped]", text)
        self.assertTrue(e.get_status()["logs"][-1].endswith("OTP is 482910"))
        with patch.object(al, "_redact", side_effect=RuntimeError("boom")):
            text = self.printed(e, "card 4111111111111111")
        self.assertNotIn("4111111111111111", text)
        self.assertIn("[redaction failed; line dropped]", text)

    def test_broken_stdout_never_breaks_a_run(self):
        e = self.engine()
        with patch("builtins.print", side_effect=OSError("stdout closed")):
            e.log("still running", "INFO")
        self.assertTrue(e.get_status()["logs"][-1].endswith("still running"))


@unittest.skipIf(os.name == "nt" or (hasattr(os, "geteuid") and os.geteuid() == 0), "POSIX permissions")
class ReadOnlyFolder(TempRoot):
    def test_read_only_folder_never_raises(self):
        self.folder.mkdir(parents=True)
        os.chmod(self.folder, stat.S_IRUSR | stat.S_IXUSR)
        e = FakeEngine()
        t0 = time.time()
        self.assertFalse(al.write("line", msg="x"))
        for _ in range(200):  # backoff: no retries on every line
            al.engine_line(e, "INFO", "still running")
        al.run_end(e, "completed", "ok", "")
        al.app_event("app_stop")
        self.assertLess(time.time() - t0, 2.0)
        self.assertGreater(al._state["dropped"], 0)
        self.assertEqual(list(self.folder.iterdir()), [])
        al._state["disabled_until"] = 0.0
        os.chmod(self.folder, 0o700)
        self.assertTrue(al.write("line", msg="works again"))

    def test_data_root_is_a_file(self):
        (self.root / "logs").write_text("not a folder")
        self.assertFalse(al.write("line", msg="x"))
        self.assertEqual(al.cleanup()["removed"], [])


class Retention(TempRoot):
    def make(self, day, size=10):
        self.folder.mkdir(parents=True, exist_ok=True)
        f = self.folder / f"{day}.jsonl"
        f.write_bytes(b"x" * size)
        return f

    def test_thirty_days(self):
        today = datetime(2026, 12, 27, 10)
        keep = [self.make((today - timedelta(days=d)).strftime("%Y-%m-%d")) for d in (0, 1, 29, 30)]
        old = [self.make((today - timedelta(days=d)).strftime("%Y-%m-%d")) for d in (31, 45, 400)]
        other = self.folder / "notes.txt"
        other.write_text("not ours")
        out = al.cleanup(today=today)
        self.assertEqual(sorted(out["removed"]), sorted(f.name for f in old))
        self.assertTrue(all(f.exists() for f in keep))
        self.assertTrue(other.exists())

    def test_size_cap_deletes_oldest_never_today(self):
        today = datetime(2026, 12, 27, 10)
        files = [self.make((today - timedelta(days=d)).strftime("%Y-%m-%d"), size=100) for d in (5, 4, 3, 2, 1, 0)]
        out = al.cleanup(max_total_bytes=250, today=today)
        self.assertEqual(out["removed"], [f.name for f in files[:4]])
        self.assertTrue(files[4].exists() and files[5].exists())
        al.cleanup(max_total_bytes=10, today=today)
        self.assertTrue(files[5].exists())  # today's file is kept even over the cap

    def test_missing_folder(self):
        self.assertEqual(al.cleanup()["removed"], [])

    def test_maintenance_starts_once(self):
        with patch.object(al, "_state", {**al._state, "maint_started": False}), \
                patch.object(al.threading, "Thread") as thread:
            self.assertTrue(al.start_maintenance())
            self.assertFalse(al.start_maintenance())
            self.assertEqual(thread.call_count, 1)


if __name__ == "__main__":
    unittest.main()
