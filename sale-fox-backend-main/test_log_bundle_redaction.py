"""'Send logs' bundle, privacy gaps found in the 28 Dec client bundles (Windows audit G10).

Shapes come from the real client files; every value here is made up. The bundle's second pass must hide:
* the Windows host name and the account's full name (icacls '/grant:r HOST\\First Last:F', task XML <UserId>, a SID,
  \\Device\\HarddiskVolumeN\\Users\\<name> paths from CodeIntegrity events);
* address labels ("chosen address (Name - sector - 24 locality 110085)", "Deliver to Name City 110058" page text,
  a profile label that is the person's name, the saved address book's own names / areas / labels);
* order ids (store prefix + last 4 kept) and card last-4 digits.
Temporary data roots only; no network.
"""
import json
import os
import shutil
import sys
import tempfile
import time
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent / "automation"))
import tests_support  # noqa: E402,F401
import activity_log as al  # noqa: E402
import log_bundle as lb  # noqa: E402

TODAY = time.strftime("%Y-%m-%d")
FIRST, LAST, HOST = "Testraj", "Samplekar", "LAPTOP-QX12RT7"
FULL = f"{FIRST} {LAST}"
LOCALITY = "samplepur"
ICACLS = (f"2026-12-28 09:56:06,424 DEBUG run: ['icacls', 'C:\\\\Users\\\\{FULL}\\\\AppData\\\\Local\\\\ScalefoxData"
          f"\\\\api_token', '/inheritance:r', '/grant:r', '{HOST}\\\\{FULL}:F']")
LABEL = f"{FIRST} - sector - 24 {LOCALITY} 110085"


def clean(text, kind="text"):
    out, _ = lb.redact_text(text, kind)
    return out


class Generic(unittest.TestCase):
    """Shape rules: they work even when this computer's names are not the ones in the line (an old log, the
    developer re-packing a client's files, a host renamed since)."""

    def setUp(self):
        p = patch.object(lb, "_private_terms", return_value=((), ()))
        p.start()
        self.addCleanup(p.stop)

    def assertGone(self, text, *words):
        for w in words:
            self.assertNotIn(w.lower(), text.lower(), f"{w!r} still in {text!r}")

    def test_icacls_host_and_full_name(self):
        out = clean(ICACLS)
        self.assertGone(out, FIRST, LAST, HOST)
        self.assertIn("/grant:r", out)
        self.assertIn(":F']", out)
        self.assertIn("~\\\\AppData\\\\Local\\\\ScalefoxData", out)

    def test_task_xml_user_and_sid(self):
        out = clean(f"DEBUG |       <UserId>{HOST}\\{FULL}</UserId>\n<Author>{HOST}\\{FULL}</Author>\n"
                    "<UserId>S-1-5-21-1111111111-2222222222-3333333333-1001</UserId>\n")
        self.assertGone(out, FIRST, LAST, HOST, "1111111111")
        self.assertIn("<UserId>", out)

    def test_desktop_host_names(self):
        self.assertGone(clean("Computer: DESKTOP-AB12CDE ready"), "DESKTOP-AB12CDE")

    def test_device_path_of_a_codeintegrity_event(self):
        out = clean(f"\\Device\\HarddiskVolume3\\Users\\{FULL}\\AppData\\Local\\Scalefox\\venv-v1.0.0\\Scripts\\python.exe")
        self.assertEqual(out, "~\\AppData\\Local\\Scalefox\\venv-v1.0.0\\Scripts\\python.exe")

    def test_address_label_in_activity_and_journal(self):
        for msg in (f"Flipkart already delivers to the chosen address ({LABEL}).",
                    f"Amazon: chose the saved address and delivers to it ({LABEL}).",
                    f"Reliance Digital: added the chosen address and order review delivers to it ({FIRST} - "
                    f"{LOCALITY} road, 110085).",
                    f"Croma already ships to the chosen address (Home {LOCALITY.title()}).",
                    f"profile 2 skipped: it failed with the address {LABEL} at 11:20 (refused)"):
            line = json.dumps({"ts": "t", "event": "line", "store": "flipkart", "msg": msg})
            out = clean(line, "jsonl")
            self.assertGone(out, FIRST, LOCALITY)
            self.assertTrue("[address hidden]" in out or "[street hidden]" in out, out)  # either pass may hide it
            if "110085" in msg:
                self.assertIn("110085", out)  # PIN codes stay (delivery checks), like every other PIN in the bundle

    def test_deliver_to_page_text(self):
        line = json.dumps({"level": "FAILURE", "page_text": [".in", f"Deliver to {FIRST} New Delhi 110058\u200c", "Go"]})
        out = clean(line, "jsonl")
        self.assertGone(out, FIRST)
        self.assertIn("Deliver to [address hidden] 110058", out)
        self.assertEqual(clean("Deliver to PIN 110058 only"), "Deliver to PIN 110058 only")

    def test_profile_label_is_a_name(self):
        line = json.dumps({"event": "setup", "action": "profile_added", "store": "jiomart", "profile": 2,
                           "label": f"{FIRST} singh"})
        rec = json.loads(clean(line, "jsonl"))
        self.assertEqual(rec["label"], "T*** s***")

    def test_order_ids_keep_store_prefix_and_last_4(self):
        out = clean("Flipkart order OD439512345678901234 placed; Amazon 403-1234567-7654321; Order ID: SAMPLE98765432")
        self.assertNotIn("OD439512345678901234", out)
        self.assertIn("OD…1234", out)
        self.assertNotIn("403-1234567-7654321", out)
        self.assertIn("…4321", out)
        self.assertNotIn("SAMPLE98765432", out)
        rec = json.loads(clean(json.dumps({"event": "run_end", "order_id": "403-1234567-7654321", "orderNo": 5261227001000000,
                                           "url": "https://x.example/otp?order=SOA123456789&x=1"}), "jsonl"))
        self.assertEqual(rec["order_id"], "…4321")
        self.assertEqual(rec["orderNo"], "…0000")
        self.assertNotIn("SOA123456789", rec["url"])

    def test_card_last_4(self):
        for text in ("selected card ending in 6325.", "Card ending 6325 was", "Flipkart card ends in 6325.",
                     "Pay with debit card **6325", "card ****6325", "Paying with Mastercard 6325",
                     "https://acs.example/otp.html?last4=6325&x=1"):
            out = clean(text)
            self.assertNotIn("6325", out, text)
            self.assertIn("XXXX", out)
        rec = json.loads(clean(json.dumps({"cards": [{"last4": "6325", "label": "HDFC"}]}), "jsonl"))
        self.assertEqual(rec["cards"][0]["last4"], "XXXX")

    def test_kept_as_they_are(self):
        for text in ("total ₹74,999 at 11:36:24, PIN 560001", "Step 3 - Pay now", "v1.0.3 -> v1.0.4",
                     "JioMart: Currently unavailable for MUMBAI 400001", "exit code 4551", "pid 26300 started",
                     "2026-12-28 10:16:28,391 DEBUG uv 0.11.26"):
            self.assertEqual(clean(text), text)

    def test_idempotent(self):
        once = clean("\n".join([ICACLS, f"delivers to it ({LABEL}).", "order OD439512345678901234 card ending 6325",
                                f"Deliver to {FIRST} New Delhi 110058"]))
        self.assertEqual(clean(once), once)


class ExactNames(unittest.TestCase):
    """On the person's own computer the bundle also knows the exact host / account names and their address book."""

    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="g10_names_"))
        self.addCleanup(shutil.rmtree, self.root, True)
        self.book = self.root / "addresses.json"
        self.book.write_text(json.dumps([{"id": "a1", "name": "Ravikant Exampleson", "area": "Fakewood Enclave",
                                          "house": "Plot 99 Fakewood", "label": "Ravikant - Fakewood Enclave 110085",
                                          "pincode": "110085", "city": "New Delhi"}]), encoding="utf-8")
        env = {"COMPUTERNAME": "OFFICE-PC7", "USERNAME": FULL, "USERDOMAIN": "OFFICE-PC7",
               "SALEFOX_ADDRESSES": str(self.book)}
        p = patch.dict(os.environ, env)
        p.start()
        self.addCleanup(p.stop)

    def test_host_and_account_anywhere(self):
        out = clean(f"signed in as OFFICE-PC7\\{FULL}; hello {FIRST}! owner {LAST.lower()} again")
        for w in ("OFFICE-PC7", FIRST, LAST):
            self.assertNotIn(w.lower(), out.lower())
        self.assertIn("[host]", out)

    def test_address_book_terms(self):
        out = clean("typed the house line 'Plot 99 Fakewood' for Ravikant Exampleson in Fakewood Enclave")
        for w in ("Fakewood", "Ravikant", "Exampleson"):
            self.assertNotIn(w, out)
        self.assertIn("New Delhi", clean("city New Delhi"))  # a city name alone stays

    def test_common_words_never_become_names(self):
        with patch.dict(os.environ, {"USERNAME": "Admin", "COMPUTERNAME": "HOME"}):
            self.assertEqual(clean("admin opened the Home page"), "admin opened the Home page")


class WholeBundle(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="g10_bundle_"))
        self.addCleanup(shutil.rmtree, self.root, True)
        self.data = self.root / "data"
        self.home = self.root / "Scalefox"
        (self.data / "logs" / "activity").mkdir(parents=True)
        self.home.mkdir()
        env = {"SALEFOX_DATA_DIR": str(self.data), "SALEFOX_EVIDENCE_DIR": str(self.data / "evidence"),
               "SALEFOX_JOURNAL_DIR": str(self.data / "logs" / "journal"), "SCALEFOX_HOME": str(self.home),
               "SALEFOX_SETTINGS_FILE": str(self.data / "settings.json"), "SCALEFOX_LOGS_SAVE_DIR": str(self.root / "dl")}
        p = patch.dict(os.environ, env)
        p.start()
        self.addCleanup(p.stop)
        os.environ.pop("SALEFOX_ACTIVITY_DIR", None)
        for name in ("_private_terms",):
            q = patch.object(lb, name, return_value=((), ()))
            q.start()
            self.addCleanup(q.stop)
        q = patch.object(lb, "environment_facts", return_value={"os_name": "test"})
        q.start()
        self.addCleanup(q.stop)

    def test_no_client_shapes_leave_the_machine(self):
        (self.home / "installer.log").write_text(ICACLS + "\n", encoding="utf-8")
        (self.data / "logs" / "activity" / f"{TODAY}.jsonl").write_text("\n".join(json.dumps(r) for r in (
            {"ts": "t", "event": "line", "msg": f"JioMart already delivers to the chosen address ({LABEL})."},
            {"ts": "t", "event": "setup", "action": "profile_added", "label": f"{FIRST} singh"},
            {"ts": "t", "event": "run_end", "order_id": "OD439512345678901234", "detail": "Card ending in 6325 was"},
        )) + "\n", encoding="utf-8")
        built = lb.build_bundle(days=1, screenshots=False)
        with zipfile.ZipFile(built["path"]) as z:
            blob = "\n".join(z.read(n).decode("utf-8") for n in z.namelist())
        for leak in (FIRST, LAST, HOST, LOCALITY, "OD439512345678901234", "6325"):
            self.assertNotIn(leak.lower(), blob.lower(), leak)
        self.assertIn("[address hidden] 110085", blob)


if __name__ == "__main__":
    unittest.main()
