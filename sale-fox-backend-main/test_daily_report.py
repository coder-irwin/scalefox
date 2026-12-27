"""18 Dec 2026: daily_report.py (order log x payment method, journal failures + self-heals, store-health canaries).
Temp folders inside the backend (data/_test_daily_report); order log mocked; no network."""
import json
import os
import tempfile
import shutil
import sys
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
TEST_DATA = Path(tempfile.mkdtemp(prefix="salefox_daily_report_"))  # scratch outside the repo (TMPDIR); data/ is git-ignored and missing in a fresh checkout
sys.path.insert(0, str(HERE)); sys.path.insert(0, str(HERE / "automation"))
import tests_support  # noqa: F401,E402
import daily_report as dr  # noqa: E402

TMP = TEST_DATA / "_test_daily_report"
DAY = "2026-12-18"

ROWS = [
    {"recorded_at": f"{DAY} 09:00:01", "store": "Amazon", "payment_method": "cod", "status": "Confirmed", "order_id": "407-1234567-1234567", "details": "ok"},
    {"recorded_at": f"{DAY} 09:10:00", "store": "Amazon", "payment_method": "card", "status": "Failed", "order_id": "", "details": "Use this payment method stayed unavailable"},
    {"recorded_at": f"{DAY} 09:20:00", "store": "Amazon", "payment_method": "card", "status": "Failed", "order_id": "", "details": "this variant is out of stock"},
    {"recorded_at": f"{DAY} 09:30:00", "store": "Reliance Digital", "payment_method": "upi", "status": "Stopped", "order_id": "", "details": "Automation stopped."},
    {"recorded_at": f"{DAY} 09:40:00", "store": "Flipkart", "payment_method": "cod", "status": "COD not available", "order_id": "", "details": ""},
    {"recorded_at": f"{DAY} 09:50:00", "store": "Flipkart", "payment_method": "cod", "status": "Confirmed", "order_id": "", "details": "no id"},
    {"recorded_at": "2026-12-17 23:59:59", "store": "Amazon", "payment_method": "cod", "status": "Confirmed", "order_id": "407-1", "details": ""},
]


def _jsonl(path: Path, entries):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(e) + "\n" for e in entries), encoding="utf-8")


class DailyReportTests(unittest.TestCase):
    def setUp(self):
        shutil.rmtree(TMP, ignore_errors=True)
        self.journal = TMP / "journal"
        self.health = TMP / "store_health"
        self.env = mock.patch.dict(os.environ, {"SALEFOX_JOURNAL_DIR": str(self.journal), "STORE_HEALTH_DIR": str(self.health)})
        self.env.start()
        self.orders = mock.patch("order_log.read_orders", return_value=ROWS)
        self.orders.start()

    def tearDown(self):
        self.orders.stop()
        self.env.stop()
        shutil.rmtree(TMP, ignore_errors=True)

    def test_classify_matches_run_health_rules(self):
        self.assertEqual(dr.classify({"status": "Confirmed", "order_id": "OD1"}), "placed")
        self.assertEqual(dr.classify({"status": "Confirmed", "order_id": ""}), "app_failed")
        self.assertEqual(dr.classify({"status": "Awaiting bank login"}), "stopped")
        self.assertEqual(dr.classify({"status": "COD not available"}), "store_said_no")
        self.assertEqual(dr.classify({"status": "Failed", "details": "Quantity limit reached"}), "store_said_no")
        self.assertEqual(dr.classify({"status": "Failed", "details": "button not found"}), "app_failed")

    def test_orders_per_store_and_method_for_the_day_only(self):
        o = dr.build_report(DAY)["orders"]
        self.assertEqual(o["totals"], {"runs": 6, "placed": 1, "store_said_no": 2, "app_failed": 2, "stopped": 1})
        amazon = o["stores"]["amazon"]
        self.assertEqual(amazon["total"]["runs"], 3)  # the 17 Dec row is not counted
        self.assertEqual(amazon["methods"]["cod"], {"runs": 1, "placed": 1, "store_said_no": 0, "app_failed": 0, "stopped": 0})
        self.assertEqual(amazon["methods"]["card"], {"runs": 2, "placed": 0, "store_said_no": 1, "app_failed": 1, "stopped": 0})
        self.assertEqual(o["stores"]["reliance"]["methods"]["upi"]["stopped"], 1)
        self.assertEqual(o["stores"]["flipkart"]["methods"]["cod"]["store_said_no"], 1)
        self.assertEqual(len(o["not_placed"]), 5)

    def test_journal_failures_and_heals(self):
        day = self.journal / DAY
        _jsonl(day / "amazon_091000_p1.jsonl", [
            {"t": "09:10:00", "level": "ACTION", "msg": "Pressed Place order"},
            {"t": "09:10:05", "level": "ACTION", "msg": "Closed the store's 'Prime' pop-up (No thanks); nothing was accepted or saved."},
            {"t": "09:10:09", "level": "INFO", "msg": "Healed 'continue': pressed 'Continue' by js (tried: first try)."},
            {"t": "09:10:30", "level": "FAILURE", "msg": "Card step failed", "page": "payment", "url": "https://www.amazon.in/pay",
             "where": "Stopped on the payment page (amazon.in/pay) after: Pressed Place order", "screenshot": "091030_amazon_failure_p1.png"},
        ])
        (day / "flipkart_092000_p2.jsonl").write_text('not json\n{"t": "09:20:00", "level": "SUCCESS", "msg": "Healed: reloading the page fixed \'pay\'."}\n')
        _jsonl(self.journal / "2026-12-17" / "croma_100000_p1.jsonl", [{"t": "10:00:00", "level": "FAILURE", "msg": "old"}])
        j = dr.build_report(DAY)["journal"]
        self.assertEqual(j["run_files"], 2)
        self.assertEqual(len(j["failures"]), 1)
        f = j["failures"][0]
        self.assertEqual((f["store"], f["page"], f["screenshot"]), ("amazon", "payment", "091030_amazon_failure_p1.png"))
        self.assertIn("payment page", f["where"])
        self.assertEqual(len(j["heals"]), 3)
        self.assertEqual(j["heals_by_store"], {"amazon": 2, "flipkart": 1})

    def test_canaries_from_store_health_latest(self):
        self.health.mkdir(parents=True)
        (self.health / "latest.json").write_text(json.dumps({"checked_at": f"{DAY} 06:00:00", "stores": {
            "amazon": {"status": "degraded", "query": "vivo t4 lite", "products": 20, "with_price": 20,
                       "reasons": ["expected >= 10 results for 'wired earphones', got 4"],
                       "expectations": [{"query": "wired earphones", "min": 10, "got": 4, "ok": False}]}}}))
        (self.health / "alerts.json").write_text(json.dumps([
            {"store": "amazon", "from": "ok", "to": "degraded", "reasons": ["x"], "time": f"{DAY} 06:00:00"},
            {"store": "croma", "from": "ok", "to": "failing", "reasons": ["y"], "time": "2026-12-10 06:00:00"}]))
        report = dr.build_report(DAY)
        c = report["canaries"]
        self.assertTrue(c["checked_on_day"])
        self.assertEqual(c["stores"]["amazon"]["status"], "degraded")
        self.assertEqual([a["store"] for a in c["alerts_on_day"]], ["amazon"])
        md = dr.render_markdown(report)
        self.assertIn("'wired earphones' 4/10", md)
        self.assertIn("Alerts on 2026-12-18: 1.", md)

    def test_markdown_with_empty_sources(self):
        with mock.patch("order_log.read_orders", return_value=[]):
            md = dr.render_markdown(dr.build_report(DAY))
        self.assertIn("No checkout attempts recorded on 2026-12-18.", md)
        self.assertIn("No run journal for 2026-12-18", md)
        self.assertIn("No self-heal lines", md)
        self.assertIn("No store-health check has been recorded yet.", md)

    def test_markdown_tables_and_errors_do_not_hide_other_sections(self):
        with mock.patch("order_log.read_orders", side_effect=RuntimeError("db locked")):
            report = dr.build_report(DAY)
        self.assertIn("db locked", report["orders"]["error"])
        md = dr.render_markdown(report)
        self.assertIn("Order log could not be read: RuntimeError: db locked", md)
        self.assertIn("## 4. Store-health canaries", md)
        md = dr.render_markdown(dr.build_report(DAY))
        self.assertIn("| amazon | card | 2 | 0 | 1 | 1 | 0 |", md)
        self.assertIn("6 attempt(s): 1 placed, 2 store said no, 2 app-side failure(s), 1 stopped.", md)

    def test_bad_date_and_write(self):
        with self.assertRaises(ValueError):
            dr.build_report("18-12-2026")
        path = dr.write_report(dr.build_report(DAY), TMP / "docs")
        self.assertEqual(path.name, "DAILY_REPORT_2026-12-18.md")
        self.assertTrue(path.read_text().startswith("# Daily report 2026-12-18"))

    def test_reports_go_to_the_data_root(self):  # never a folder above the repository (public app, 27 Dec 2026)
        with mock.patch.dict(os.environ, {"SALEFOX_DATA_DIR": str(TMP / "root")}):
            os.environ.pop("SALEFOX_DAILY_REPORT_DIR", None)
            self.assertEqual(dr.reports_dir(), TMP / "root" / "logs" / "daily_reports")
            path = dr.write_report(dr.build_report(DAY))
        self.assertEqual(path, TMP / "root" / "logs" / "daily_reports" / "DAILY_REPORT_2026-12-18.md")

    def test_milestone_rules_on_the_engines_real_messages(self):
        """Messages copied from the engines' log calls (18 Dec 2026)."""
        def kind(level, msg):
            rule = dr.milestone_rule(level, msg)
            return rule[0] if rule else None
        self.assertEqual(kind("ACTION", "Arrived on Amazon Payment Stage. Selected Method: CARD"), "arrived_payment")
        self.assertEqual(kind("ACTION", "Arrived on Croma payment page (https://www.croma.com/checkout). Payment option: 'UPI'."),
                         "arrived_payment")
        self.assertEqual(kind("SUCCESS", "Advanced from the Flipkart cart to checkout (js)."), "advanced_checkout")
        self.assertEqual(kind("ACTION", "Clicked 'Buy Now' on Flipkart."), "buy_now")
        self.assertEqual(kind("SUCCESS", "Submitted the card ending in 1234 on JioOnePay. The bank's OTP page follows."),
                         "submitted_card")
        self.assertEqual(kind("HANDOFF", "The bank's OTP page is open: type the OTP in the app (Enter bank OTP)."),
                         "handoff_bank_otp")
        self.assertEqual(kind("HANDOFF", "UPI QR is on screen: scan it in the live view and pay in a UPI app."), "handoff_upi_qr")
        # no fixed expected page -> unmapped, never guessed
        self.assertIsNone(kind("ACTION", "Submitted the OTP on Amazon."))
        self.assertIsNone(kind("ACTION", "Submitted the code with Flipkart's 'Verify' button."))
        self.assertEqual(kind("HANDOFF", "FINAL STEP REACHED: 'Place order' · total ₹999. Nothing has been submitted."), "final_step")
        self.assertEqual(kind("HANDOFF", "Bulk B-e8d838: order 2 waits for payment. Press Resume after paying."), "bulk_waits_payment")
        self.assertIsNone(kind("HANDOFF", "Croma EMI on Cards opened: choose the bank and plan in the live view."))
        self.assertIsNone(kind("HANDOFF", "Bank OTP or UPI QR: finish it in the live view."))  # two rules: ambiguous
        self.assertIsNone(kind("ACTION", "UPI QR is on screen"))  # the hand-off rules need level HANDOFF
        self.assertFalse(dr.is_milestone("ACTION", "Pressed Place order"))

    def _milestone_journal(self):
        day = self.journal / DAY
        _jsonl(day / "amazon_100000_p1.jsonl", [
            {"t": "10:00:01", "level": "ACTION", "msg": "Pressed Place order"},  # not a milestone
            {"t": "10:00:02", "level": "ACTION", "msg": "Arrived on Amazon Payment Stage. Selected Method: CARD",
             "seen_page": "payment", "seen_url": "https://www.amazon.in/gp/buy/payselect/handlers/display.html"},
            {"t": "10:00:03", "level": "SUCCESS", "msg": "Submitted the selected card ending in 4321. Complete any bank verification in the browser.",
             "seen_page": "bank_otp", "seen_url": "https://acs.hdfcbank.com/otp"},
            {"t": "10:00:04", "level": "HANDOFF", "msg": "The bank's OTP page is open: type the OTP in the app (Enter bank OTP).",
             "seen_page": "save_card_sheet", "seen_url": "https://www.amazon.in/cpe/yourpayments"},
            {"t": "10:00:05", "level": "HANDOFF", "msg": "Croma EMI on Cards opened: choose the bank and plan in the live view.",
             "seen_page": "payment", "seen_url": "https://www.amazon.in/checkout"},
            {"t": "10:00:06", "level": "ACTION", "msg": "Submitted the OTP on Amazon."},
        ])
        _jsonl(day / "flipkart_110000_p2.jsonl", [
            {"t": "11:00:01", "level": "ACTION", "msg": "Clicked 'Buy Now' on Flipkart."},  # older line: no seen_page
            {"t": "11:00:02", "level": "SUCCESS", "msg": "Advanced from the Flipkart cart to checkout.",
             "seen_page": "unknown", "seen_url": "https://www.flipkart.com/viewcheckout?x=1"},
            {"t": "11:00:03", "level": "ACTION", "msg": "Arrived on Flipkart Payment Stage. Selected Option: UPI",
             "seen_page": None, "seen_url": ""},
            {"t": "11:00:04", "level": "HANDOFF", "msg": "UPI QR is on screen: scan it in the live view and pay in a UPI app.",
             "seen_page": "upi_qr", "seen_url": "https://www.flipkart.com/payments"},
        ])
        _jsonl(self.journal / "2026-12-17" / "croma_090000_p1.jsonl", [
            {"t": "09:00:00", "level": "ACTION", "msg": "Arrived on Croma payment page (x).", "seen_page": "cart"}])

    def test_expected_vs_seen_counts_mismatches_not_recorded_unmapped(self):
        self._milestone_journal()
        m = dr.build_report(DAY)["milestones"]
        self.assertEqual(m["totals"], {"milestones": 9, "match": 3, "mismatch": 2, "not_recorded": 2, "unmapped": 2})
        amazon, flipkart = m["stores"]["amazon"], m["stores"]["flipkart"]
        self.assertEqual((amazon["match"], amazon["mismatch"], amazon["not_recorded"], amazon["unmapped"]), (2, 1, 0, 2))
        self.assertEqual((flipkart["match"], flipkart["mismatch"], flipkart["not_recorded"], flipkart["unmapped"]), (1, 1, 2, 0))
        self.assertEqual(amazon["kinds"]["handoff_bank_otp"]["mismatch"], 1)
        self.assertEqual(flipkart["kinds"]["buy_now"]["not_recorded"], 1)
        self.assertEqual(flipkart["kinds"]["arrived_payment"]["not_recorded"], 1)
        self.assertNotIn("croma", m["stores"])  # 17 Dec is another day
        self.assertEqual([(r["time"], r["store"], r["seen_page"], r["host"]) for r in m["mismatches"]],
                         [("10:00:04", "amazon", "save_card_sheet", "amazon.in"),
                          ("11:00:02", "flipkart", "unknown", "flipkart.com")])
        self.assertEqual(m["mismatches"][0]["run"], "amazon_100000_p1.jsonl")
        self.assertEqual(m["mismatches"][0]["expected"], ["bank_otp", "off_store"])
        self.assertEqual([u["message"][:20] for u in m["unmapped"]], ["Croma EMI on Cards o", "Submitted the OTP on"])

    def test_expected_vs_seen_markdown(self):
        self._milestone_journal()
        md = dr.render_markdown(dr.build_report(DAY))
        self.assertIn("## 5. Expected vs seen at checkout milestones (run journal)", md)
        self.assertIn("9 milestone line(s): 3 seen page as expected, 2 not as expected, 2 seen page not recorded, "
                      "2 unmapped", md)
        self.assertIn("| amazon | Hand-off: bank OTP | bank_otp, off_store | 0 | 1 | 0 | - |", md)
        self.assertIn("| **flipkart total** | - | - | 1 | 1 | 2 | 0 |", md)
        self.assertIn("| 10:00:04 | amazon | amazon_100000_p1.jsonl | The bank's OTP page is open: type the OTP in the app "
                      "(Enter bank OTP). | bank_otp, off_store | save_card_sheet | amazon.in |", md)
        self.assertIn("Unmapped milestone lines (not compared):", md)
        self.assertIn("## 4. Store-health canaries", md)

    def test_expected_vs_seen_without_journal(self):
        md = dr.render_markdown(dr.build_report(DAY))
        self.assertIn("## 5. Expected vs seen at checkout milestones", md)
        self.assertIn(f"No run journal for {DAY}", md.split("## 5.")[1])


if __name__ == "__main__":
    unittest.main()


class DailySchedulerTests(unittest.TestCase):
    """18 Dec 2026: the report writes itself nightly; off in tests and when SALEFOX_DAILY_REPORT_AT=off."""
    def test_off_switch(self):
        import daily_report
        with mock.patch.dict(os.environ, {"SALEFOX_DAILY_REPORT_AT": "off"}):
            self.assertIsNone(daily_report.start_scheduler())

    def test_bad_time_is_ignored(self):
        import daily_report
        with mock.patch.dict(os.environ, {"SALEFOX_DAILY_REPORT_AT": "25:99x"}):
            self.assertIsNone(daily_report.start_scheduler())
