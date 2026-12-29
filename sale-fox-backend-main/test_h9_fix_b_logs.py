"""H9 fix F11 (28 Dec 2026): the Send-logs bundle must pass the strict secret scan.

* GSTINs are masked in the activity log and in the bundle (state code + last 3 kept: 07********1Z3).
* A store order number that happens to pass the Luhn check (Mi: 16 digits) is kept as an order id when it is labelled
  as one (order number / order id / orderNo / Order # / order= / "order_id": ...), in the redactor AND in
  scripts/scan_secrets.py, while a real card number after "card" is still masked / still caught.
Temporary data roots only; all values are built at runtime (no card / GSTIN shaped literals in this file)."""
import contextlib
import importlib.util
import io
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

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE / "automation"))
import tests_support  # noqa: E402,F401
import activity_log as al  # noqa: E402
import log_bundle as lb  # noqa: E402

REPO = HERE.parent
DENYLIST = REPO.parent / "analysis" / "public_release" / "denylist_public.txt"


def _scanner():
    spec = importlib.util.spec_from_file_location("scan_secrets_h9b", REPO / "scripts" / "scan_secrets.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def luhn_complete(prefix: str) -> str:
    for d in "0123456789":
        if al._luhn(prefix + d):
            return prefix + d
    raise AssertionError("unreachable")


def gst_check_char(first14: str) -> str:
    chars = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ"
    total = 0
    for i, ch in enumerate(first14):
        v = chars.index(ch) * (2 if i % 2 else 1)
        total += v // 36 + v % 36
    return chars[(36 - total % 36) % 36]


# built at runtime: a Mi-style 16-digit order number that passes Luhn, a real-looking (non test) card, a GSTIN
ORDER_NO = luhn_complete("526122700100" + "000")
CARD = luhn_complete("45320151" + "1283036")
GSTIN = "07" + "AAACT" + "1234" + "A" + "1Z"
GSTIN += gst_check_char(GSTIN)


class Redactor(unittest.TestCase):
    def test_values_are_what_the_bug_needs(self):
        self.assertTrue(al._luhn(ORDER_NO) and al._luhn(CARD))
        self.assertEqual(len(GSTIN), 15)

    def test_gstin_masked(self):
        out = al.redact(f"Profile 1: login ID 90******01, GST {GSTIN}, deliver to Home Delhi (110001).")
        self.assertNotIn(GSTIN, out)
        self.assertIn("GST 07********" + GSTIN[-3:] + ",", out)
        self.assertEqual(al.redact(out), out)  # idempotent
        rec = al.redact_obj({"gst_number": GSTIN, "gstin": GSTIN.lower(), "msg": f"GSTIN: {GSTIN}"})
        self.assertNotIn(GSTIN, json.dumps(rec))
        self.assertNotIn(GSTIN.lower(), json.dumps(rec))

    def test_labelled_order_number_kept_card_masked(self):
        for text in (f"order number {ORDER_NO}", f"Order ID {ORDER_NO}", f"orderNo: {ORDER_NO}", f"Order # {ORDER_NO}",
                     f"https://acs.bank.example/otp.html?order={ORDER_NO}&last4=4242",
                     f'{{"order_id": "{ORDER_NO}"}}', f"orderId={ORDER_NO}"):
            self.assertIn(ORDER_NO, al.redact(text), text)
        for text in (f"card {CARD}", f"card number {CARD} for order"):
            out = al.redact(text)
            self.assertNotIn(CARD, out, text)
            self.assertIn("****" + CARD[-4:], out)

    def test_order_id_field_not_masked_as_card(self):
        rec = al.redact_obj({"event": "run_end", "order_id": ORDER_NO, "orderNo": int(ORDER_NO),
                             "detail": f"submitted (order number {ORDER_NO})"})
        self.assertEqual(rec["order_id"], ORDER_NO)
        self.assertEqual(rec["orderNo"], int(ORDER_NO))
        self.assertIn(ORDER_NO, rec["detail"])
        # a card number in an order field is still not an order id
        self.assertNotIn(CARD, json.dumps(al.redact_obj({"order_id": f"card {CARD}"})))


class ScannerRule(unittest.TestCase):
    def setUp(self):
        self.scan = _scanner()

    def rules(self, line):
        findings, _ = self.scan.scan_text("x.txt", line, [], True)
        return [f[2] for f in findings]

    def test_order_labels_not_cards(self):
        for line in (f"(order number {ORDER_NO})", f"Order ID {ORDER_NO}.", f"orderNo: {ORDER_NO}",
                     f"Order #{ORDER_NO}", f"otp.html?order={ORDER_NO}&last4=4242", f'"order_id": "{ORDER_NO}"',
                     f'"orderId":{ORDER_NO}', f"order no. {ORDER_NO}"):
            self.assertEqual(self.rules(line), [], line)

    def test_card_still_caught(self):
        for line in (f"card {CARD}", f"paid with card {CARD} for the order", f"{ORDER_NO}", f"ref {CARD}"):
            self.assertIn("card-number", self.rules(line), line)

    def test_gstin_still_caught_masked_not(self):
        self.assertEqual(self.rules(f"GST {GSTIN}"), ["gstin"])
        self.assertEqual(self.rules(al.redact(f"GST {GSTIN}")), [])


class BundleScansClean(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="h9b_bundle_"))
        self.data = self.root / "data"
        self.env = patch.dict(os.environ, {
            "SALEFOX_DATA_DIR": str(self.data), "SALEFOX_EVIDENCE_DIR": str(self.data / "evidence"),
            "SALEFOX_JOURNAL_DIR": str(self.data / "logs" / "journal"),
            "SCALEFOX_LOGS_SAVE_DIR": str(self.root / "Downloads"),
            "SALEFOX_SETTINGS_FILE": str(self.data / "settings.json"),
            "AUTOMATION_ACCOUNTS_FILE": str(self.data / "accounts.json")})
        self.env.start()
        for var in ("SALEFOX_ACTIVITY_DIR", "SCALEFOX_HOME"):
            os.environ.pop(var, None)
        al._state["disabled_until"] = 0.0

    def tearDown(self):
        self.env.stop()
        shutil.rmtree(self.root, ignore_errors=True)

    def test_bundle_with_gstin_and_luhn_order_number_scans_clean(self):
        msg = (f"Card ending in 4242 was submitted on Xiaomi's payment page (order number {ORDER_NO}). "
               "Type the bank OTP in the dashboard's Bank OTP box.")
        self.assertTrue(al.write("line", store="flipkart", profile=1, level="INFO",
                                 msg=f"Profile 1: login ID 9000000001, GST {GSTIN}, deliver to Home Delhi (110001)."))
        self.assertTrue(al.write("line", store="xiaomi", profile=1, level="ALERT", msg="TRANSACTION RESULT: " + msg))
        self.assertTrue(al.write("run_end", store="xiaomi", profile=1, result="awaiting_bank", detail=msg,
                                 order_id=ORDER_NO))
        self.assertTrue(al.write("line", store="xiaomi", profile=1, level="SUCCESS",
                                 msg=f"Payment received. Order placed · Order ID {ORDER_NO}."))
        # a journal written by the engine (not through activity_log.write) with the bank URL and a raw GSTIN
        j = self.data / "logs" / "journal" / time.strftime("%Y-%m-%d")
        j.mkdir(parents=True)
        (j / "xiaomi_133536_p1.jsonl").write_text(json.dumps({
            "level": "HANDOFF", "msg": "Waiting for the card payment", "gst": GSTIN,
            "seen_url": f"https://acs.bank.example/xiaomi/otp.html?order={ORDER_NO}&last4=4242"}) + "\n",
            encoding="utf-8")
        records = [json.loads(x) for x in (self.data / "logs" / "activity" / f"{time.strftime('%Y-%m-%d')}.jsonl")
                   .read_text(encoding="utf-8").splitlines()]
        run_end = [r for r in records if r["event"] == "run_end"][0]
        self.assertEqual(run_end["order_id"], ORDER_NO)  # was "****0001"
        built = lb.build_bundle(days=1, screenshots=False, out_dir=self.root / "out")
        unzipped = self.root / "unzipped"
        with zipfile.ZipFile(built["path"]) as z:
            z.extractall(unzipped)
        blob = "".join(p.read_text(encoding="utf-8") for p in unzipped.rglob("*") if p.is_file())
        self.assertNotIn(GSTIN, blob)
        self.assertNotIn(ORDER_NO, blob)               # 29 Dec 2026 (G10): the bundle keeps the last 4 only
        self.assertIn("…" + ORDER_NO[-4:], blob)

        scan = _scanner()
        argv = [str(unzipped), "--strict", "--quiet"]
        if DENYLIST.is_file():
            argv += ["--denylist", str(DENYLIST)]
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = scan.main(argv)
        self.assertEqual(code, 0, out.getvalue() + err.getvalue())
        self.assertIn("0 finding(s), 0 warning(s)", err.getvalue())

        # control: the same bundle plus a real card number after "card" fails the scan
        (unzipped / "activity" / "extra.txt").write_text(f"paid with card {CARD}\n", encoding="utf-8")
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = scan.main(argv)
        self.assertEqual(code, 1)
        self.assertIn("card-number", out.getvalue())
        self.assertNotIn(CARD, out.getvalue() + err.getvalue())


if __name__ == "__main__":
    unittest.main()
