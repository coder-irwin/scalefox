"""Payment tests matrix (24 Dec 2026, owner spec Phase 5). Fixture rows only: temporary database / journal folder, no
store is contacted, nothing is run or paid."""
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent / "automation"))

import tests_support  # noqa: F401,E402  (API token, temp journal / evidence folders)
import payment_tests as pt  # noqa: E402

TMP = Path(tempfile.mkdtemp(prefix="salefox_paytests_"))
BASE = "http://127.0.0.1:5077"


def row(store="Samsung", method="upi", status="Rehearsed", title="", details="", **extra):
    r = {"recorded_at": extra.pop("recorded_at", "2026-12-24 10:00:00"), "store": store, "account": extra.pop("account", "1"),
         "payment_method": method, "status": status, "status_title": title or status, "details": details,
         "order_id": "", "error_code": "", "money_state": "", "store_words": "", "card_last4": "", "product_name": "Galaxy",
         "product_url": "https://www.samsung.com/in/p/x/", "row_id": extra.pop("row_id", 1)}
    r.update(extra)
    return r


def status_of(r, evidence=None, live_upi=None):
    return pt.classify_run(r, evidence, live_upi)["status"]


class ClassifyRunTests(unittest.TestCase):
    def test_rehearsed_upi_is_payment_page_reached_with_the_final_label(self):
        r = row(details="Rehearsal: reached 'Place Order (UPI QR) · ₹74,999' (₹74,999); stopped there, nothing was ordered.")
        got = pt.classify_run(r)
        self.assertEqual(got["status"], pt.PAYMENT_PAGE_REACHED)
        self.assertEqual(got["last_step"], "Place Order (UPI QR) · ₹74,999")

    def test_awaiting_upi_needs_a_recorded_qr(self):
        with_qr = row(status="Awaiting UPI payment", title="Samsung UPI QR shown - awaiting payment",
                      details="Samsung order placed with UPI: scan the QR to pay ₹74,999 with any UPI app. Nothing is "
                              "paid until it is scanned.")
        self.assertEqual(status_of(with_qr), pt.QR_DETECTED)
        # the title alone is no proof: it is written before the QR is found
        no_qr = row(status="Awaiting UPI payment", title="Samsung UPI QR shown - awaiting payment",
                    details="'Place Order' was pressed on Samsung but the QR was not found yet: look at the live view.")
        self.assertEqual(status_of(no_qr), pt.PAYMENT_PAGE_REACHED)
        # the watcher's live capture of this very run is proof
        self.assertEqual(status_of(no_qr, live_upi={"kind": "upi", "qr": True, "qr_at": 1.0}), pt.QR_DETECTED)
        # the journal line 'UPI QR is on screen' (JioMart hand-off) is proof
        self.assertEqual(status_of(no_qr, {"qr_on_screen": True}), pt.QR_DETECTED)

    def test_upi_row_that_ended_unpaid_keeps_its_qr_milestone(self):
        r = row(status="Not placed", title="UPI payment not completed", first_status="Awaiting UPI payment",
                details="Payment not completed within 10 min (the store's QR has expired). Nothing was paid. QR shown, not paid.")
        self.assertEqual(status_of(r), pt.QR_DETECTED)
        bare = row(status="Not placed", title="UPI payment not completed", first_status="Awaiting UPI payment",
                   details="Payment not completed within 10 min (the store's QR has expired). Nothing was paid.")
        self.assertEqual(status_of(bare), pt.PAYMENT_PAGE_REACHED)  # expiry text alone proves no QR

    def test_bank_login_and_user_authentication(self):
        nb = row(method="netbanking", status="Awaiting bank login", title="Awaiting your bank login",
                 details="Samsung: Net Banking with HDFC Bank approved; log in and confirm on the bank's page.")
        self.assertEqual(status_of(nb), pt.BANK_LOGIN_PAGE_REACHED)
        self.assertEqual(status_of(nb, live_upi={"kind": "bank", "otp_needed": True}), pt.USER_AUTH_REQUIRED)
        card = row(method="cards", status="Awaiting bank login", title="Awaiting card OTP",
                   details="Card ending in 4242 was submitted on Samsung. Type the bank OTP in the dashboard.")
        self.assertEqual(status_of(card), pt.USER_AUTH_REQUIRED)

    def test_card_details_accepted_only_with_journal_proof_and_no_error(self):
        r = row(method="cards", details="Rehearsal: reached 'Confirm order and pay · card ending 4242 · ₹74,999'; stopped "
                                        "there, nothing was ordered.")
        self.assertEqual(status_of(r), pt.PAYMENT_PAGE_REACHED)  # no proof the card was entered
        self.assertEqual(status_of(r, {"card_entered": True}), pt.CARD_DETAILS_ACCEPTED)
        self.assertEqual(status_of(r, {"card_entered": True, "card_error": True}), pt.PAYMENT_PAGE_REACHED)

    def test_card_form_error_is_card_form_reached_with_masked_words(self):
        r = row(method="cards", status="Failed",
                details="Samsung shows an error on its card form: 'Invalid card number 4111 1111 1111 1111' (card ending "
                        "1111). Nothing was pressed or ordered.", row_id=7)
        self.assertEqual(status_of(r), pt.CARD_FORM_REACHED)
        m = pt.derive_matrix([r], n=5)
        cell = next(p for p in m["platforms"] if p["key"] == "samsung")["cells"]["card"]
        self.assertEqual(cell["status"], pt.CARD_FORM_REACHED)
        self.assertNotIn("4111 1111", json.dumps(m, ensure_ascii=False))
        self.assertIn("•••• 1111", cell["words"])

    def test_card_check_passed(self):
        self.assertEqual(status_of(row(method="cards", status="Card check passed")), pt.CARD_FORM_REACHED)

    def test_blocked(self):
        needs = row(status="Failed", title="Needs a signed-in account (Test only)",
                    details="Test only, nothing was ordered: Test checkout (brand store) stopped at 'sign_in_check' with "
                            "NEEDS_ACCOUNT: store sign-in page. Store says: 'Sign in'.")
        self.assertEqual(status_of(needs), pt.BLOCKED)
        self.assertIn("sign_in_check", pt.classify_run(needs)["last_step"])
        refused = row(status="Failed", details="Samsung refused at 'add_to_cart': out of stock. Samsung says: 'Sold out'.")
        self.assertEqual(status_of(refused), pt.BLOCKED)
        insecure = row(store="Oppo", status="Failed", details="OPPO says: 'Device environment not secure'. Nothing was ordered.")
        self.assertEqual(status_of(insecure), pt.BLOCKED)
        coded = row(status="Failed", details="Profile 3 is not ready.", error_code="signed_out")
        self.assertEqual(status_of(coded), pt.BLOCKED)

    def test_failed_keeps_the_store_words(self):
        r = row(method="cards", status="Failed", error_code="insufficient_balance", store_words="Insufficient funds",
                details="The bank says: 'Insufficient funds'. Nothing was paid.")
        self.assertEqual(status_of(r), pt.FAILED)
        e = pt.derive_matrix([r])["platforms"][0]["cells"]["card"]
        self.assertEqual((e["status"], e["words"]), (pt.FAILED, "Insufficient funds"))

    def test_verified_only_with_a_store_order_id(self):
        self.assertEqual(status_of(row(store="Flipkart", status="Confirmed", order_id="OD123456789012345678")), pt.VERIFIED)
        self.assertNotEqual(status_of(row(store="Flipkart", status="Confirmed")), pt.VERIFIED)
        self.assertNotEqual(status_of(row(store="Flipkart", method="cod", status="Confirmed", order_id="OD1234567890123456")),
                            pt.VERIFIED)

    def test_stopped_uses_only_journal_proof(self):
        r = row(method="netbanking", status="Stopped", details="Automation stopped.")
        self.assertEqual(status_of(r), pt.NOT_TESTED)
        self.assertEqual(status_of(r, {"bank_chosen": True}), pt.BANK_SELECTION_REACHED)
        self.assertEqual(status_of(row(method="cards", status="Stopped"), {"card_entered": True}), pt.CARD_FORM_REACHED)
        self.assertEqual(status_of(r, {"checkout_reached": True}), pt.CHECKOUT_READY)

    def test_brand_test_checkout_rows(self):
        final = ("Test checkout (brand store) stopped at 'final_review' with FINAL_STEP: review page reached.")
        self.assertEqual(status_of(row(store="Xiaomi", method="", details=final)), pt.CHECKOUT_READY)
        self.assertEqual(status_of(row(store="Xiaomi", method="upi", details=final)), pt.PAYMENT_PAGE_REACHED)


class MatrixTests(unittest.TestCase):
    def test_shape_history_and_unrelated_rows(self):
        rows = [row(details=f"Rehearsal: reached 'Place Order (UPI QR)'; stopped there.", recorded_at=f"2026-12-24 10:0{i}:00",
                    row_id=i) for i in range(6)]
        rows.append(row(method="cod", status="Failed", details="COD not available", row_id=50))   # not a payment test
        rows.append(row(store="Myntra", status="Failed", row_id=51))                              # not a platform here
        rows.append(row(store="Xiaomi", method="", status="Failed", row_id=52,
                        details="Test checkout (brand store) stopped at 'sign_in_check' with NEEDS_ACCOUNT: sign-in."))
        m = pt.derive_matrix(rows, n=3, supported={"samsung": ["upi", "cards", "netbanking"], "xiaomi": ["cod", "upi"]})
        self.assertEqual([p["key"] for p in m["platforms"]][:5], ["samsung", "vivo", "xiaomi", "oppo", "apple"])
        self.assertEqual({s["status"] for s in m["statuses"]}, set(pt.STATUSES))
        sam = m["platforms"][0]
        upi = sam["cells"]["upi"]
        self.assertEqual(len(upi["runs"]), 3)
        self.assertEqual([r["recorded_at"] for r in upi["runs"]],
                         ["2026-12-24 10:05:00", "2026-12-24 10:04:00", "2026-12-24 10:03:00"])
        self.assertEqual((upi["status"], upi["profile"], upi["last_run_at"]), (pt.PAYMENT_PAGE_REACHED, "1", "2026-12-24 10:05:00"))
        self.assertEqual(upi["row"], {"store": "Samsung", "recorded_at": "2026-12-24 10:05:00", "row_id": 5})
        self.assertEqual(sam["cells"]["card"]["status"], pt.NOT_TESTED)
        self.assertEqual(sam["cells"]["card"]["runs"], [])
        self.assertTrue(sam["cells"]["card"]["offered"])
        self.assertEqual(sam["last_product"]["url"], "https://www.samsung.com/in/p/x/")
        mi = next(p for p in m["platforms"] if p["key"] == "xiaomi")
        self.assertFalse(mi["cells"]["card"]["offered"])
        self.assertEqual(mi["cells"]["none"]["status"], pt.BLOCKED)
        self.assertEqual(mi["cells"]["upi"]["status"], pt.NOT_TESTED)

    def test_best_status_over_history(self):
        rows = [row(status="Failed", details="Samsung's page changed at 'open_cart'.", recorded_at="2026-12-24 11:00:00", row_id=2),
                row(details="Rehearsal: reached 'Place Order (UPI QR)'.", recorded_at="2026-12-24 10:00:00", row_id=1)]
        cell = pt.derive_matrix(rows)["platforms"][0]["cells"]["upi"]
        self.assertEqual((cell["status"], cell["best_status"]), (pt.FAILED, pt.PAYMENT_PAGE_REACHED))

    def test_inspecting_and_live_qr(self):
        live = {"samsung": {"status": "running", "run_context": {"payment_method": "cards", "recorded": False, "account": 2,
                                                                 "rehearsal": True},
                            "logs": ["[10:00:01] [ACTION] Entered the saved card 4111111111111111"], "last_log": "x"}}
        m = pt.derive_matrix([], live=live)
        card = m["platforms"][0]["cells"]["card"]
        self.assertEqual((card["status"], card["profile"]), (pt.INSPECTING, "2"))
        self.assertEqual(card["best_status"], pt.NOT_TESTED)
        self.assertNotIn("4111111111111111", json.dumps(m))
        watching = row(status="Awaiting UPI payment", details="Placed; the QR was not found yet.",
                       recorded_at="2026-12-24 12:00:00")
        live = {"samsung": {"status": "awaiting_upi_qr", "run_context": {"payment_method": "upi", "recorded": True,
                                                                         "recorded_at": "2026-12-24 12:00:00"},
                            "upi": {"kind": "upi", "qr": True, "qr_at": 5.0}}}
        upi = pt.derive_matrix([watching], live=live)["platforms"][0]["cells"]["upi"]
        self.assertEqual(upi["status"], pt.QR_DETECTED)
        self.assertTrue(upi["runs"][0]["live"])


class MaskingTests(unittest.TestCase):
    def test_scrub(self):
        self.assertEqual(pt.scrub("card 4111111111111111 ok"), "card •••• 1111 ok")
        self.assertEqual(pt.scrub("card 4111 1111 1111 1111"), "card •••• 1111")
        self.assertEqual(pt.scrub("card 4111-1111-1111-1111"), "card •••• 1111")
        self.assertEqual(pt.scrub("19 digits 6011000990139424123"), "19 digits •••• 4123")
        self.assertEqual(pt.scrub("Order 407-1234567-1234567"), "Order 407-1234567-1234567")  # Amazon order ID
        self.assertEqual(pt.scrub("Order OD123456789012345678"), "Order OD123456789012345678")
        self.assertEqual(pt.scrub("OTP 123456 typed"), "OTP •••• typed")
        self.assertEqual(pt.scrub("your OTP is: 4821"), "your OTP is: ••••")
        self.assertEqual(pt.scrub("CVV 123"), "CVV ••••")
        self.assertEqual(pt.scrub("password: hunter2"), "password: ••••")
        self.assertEqual(pt.scrub("mobile 9876543210"), "mobile 98******10")
        self.assertEqual(pt.scrub("OTP sent to the bank"), "OTP sent to the bank")
        self.assertEqual(pt.scrub("PIN 110001, Delhi"), "PIN 110001, Delhi")
        self.assertEqual(pt.card_label("4242"), "•••• 4242")
        self.assertEqual(pt.card_label("NETBANKING"), "")

    def test_no_secret_reaches_the_matrix(self):
        r = row(method="cards", status="Failed", card_last4="4242",
                details="Typed 5555 5555 5555 4444 with CVV 321 and OTP 998877; password: s3cret | Stopped on the payment "
                        "page (samsung.com/in/checkout) after: Entered the saved card ending in 4444")
        m = pt.derive_matrix([r], evidence={1: {"log_tail": ["10:00:00 ACTION: card 5555555555554444"]}})
        text = json.dumps(m, ensure_ascii=False)
        for secret in ("5555 5555 5555 4444", "5555555555554444", "321", "998877", "s3cret"):
            self.assertNotIn(secret, text)
        run = m["platforms"][0]["cells"]["card"]["runs"][0]
        self.assertEqual(run["card"], "•••• 4242")
        self.assertIn("Stopped on the payment page", run["last_step"])


class JournalEvidenceTests(unittest.TestCase):
    def test_matches_the_run_by_store_profile_and_time(self):
        root = Path(tempfile.mkdtemp(prefix="salefox_pt_journal_"))
        day = root / "2026-12-24"
        day.mkdir()
        lines = [{"t": "10:00:00", "level": "START", "msg": "Initiating Samsung checkout"},
                 {"t": "10:01:00", "level": "SUCCESS", "msg": "Entered the saved card ending in 4242 on Samsung (number, expiry)."},
                 {"t": "10:02:00", "level": "FAILURE", "msg": "x", "screenshot": "100200_samsung_failure_p1.png"},
                 {"t": "10:30:00", "level": "SUCCESS", "msg": "later line (another run)"}]
        (day / "samsung_100000_p1.jsonl").write_text("\n".join(json.dumps(x) for x in lines))
        (day / "samsung_090000_p2.jsonl").write_text(json.dumps({"t": "09:00:00", "level": "ACTION",
                                                                "msg": "Net Banking: 'HDFC' chosen on Samsung."}))
        with patch.dict(os.environ, {"SALEFOX_JOURNAL_DIR": str(root)}):
            index = pt._journal_index(["2026-12-24"])
            ev = pt.journal_evidence(row(account="1", recorded_at="2026-12-24 10:05:00"), index)
            self.assertTrue(ev["card_entered"])
            self.assertFalse(ev["bank_chosen"])
            self.assertEqual(ev["screenshot"], "100200_samsung_failure_p1.png")
            self.assertFalse(any("another run" in x for x in ev["log_tail"]))
            self.assertEqual(pt.journal_evidence(row(account="3", recorded_at="2026-12-24 10:05:00"), index), {})
            # profile 2's journal began 65 min before: outside the 45-min window
            self.assertEqual(pt.journal_evidence(row(account="2", recorded_at="2026-12-24 10:05:00"), index), {})


class BrandTestRowMethodTests(unittest.TestCase):
    def test_test_checkout_row_carries_the_chosen_method(self):
        from brand_checkout import service, base
        seen = []

        class Engine:
            brand = "Samsung"
            run_context = None

            def record_order(self, status, title, detail):
                seen.append((status, dict(self.run_context)))

        result = {"state": base.FINAL_STEP, "stopped_at": "final_review", "detail": "review page"}
        service._record(Engine(), "samsung", 1, "https://www.samsung.com/in/x/", "Galaxy", 1, "", result,
                        payment_method="UPI")
        service._record(Engine(), "samsung", 1, "https://www.samsung.com/in/x/", "Galaxy", 1, "", result)
        self.assertEqual([(s, c["payment_method"], c["rehearsal"]) for s, c in seen],
                         [("rehearsed", "upi", True), ("rehearsed", "", True)])


class RouteTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.env = patch.dict(os.environ, {"SALEFOX_DB": str(TMP / "paytests.sqlite3"),
                                          "AUTOMATION_ACCOUNTS_FILE": str(TMP / "accounts.json"), "SALEFOX_RATE_LIMIT": "0"})
        cls.env.start()
        (TMP / "accounts.json").write_text(json.dumps({"samsung": [{"account": 1, "email": "a@example.com"}]}))
        import db
        with db.connection() as conn:
            db.migrate(conn)
        import users
        users.create("ptclient", "client-pass-1")
        from app import app
        app.config.update(TESTING=True)
        cls.app = app
        from order_log import append_order
        append_order({"store": "Samsung", "account": "1", "payment_method": "upi", "status": "Rehearsed",
                      "status_title": "Rehearsed (Test only)", "product_name": "Galaxy S25",
                      "details": "Rehearsal: reached 'Place Order (UPI QR) · ₹74,999'; stopped there, nothing was ordered.",
                      "recorded_at": "2026-12-24 09:00:00"})
        append_order({"store": "Samsung", "account": "1", "payment_method": "upi", "status": "Awaiting UPI payment",
                      "status_title": "Samsung UPI QR shown - awaiting payment", "recorded_at": "2026-12-24 09:30:00",
                      "details": "Samsung order placed with UPI: scan the QR to pay ₹74,999 with any UPI app."})
        append_order({"store": "Samsung", "account": "1", "payment_method": "cards", "status": "Failed",
                      "recorded_at": "2026-12-24 09:40:00",
                      "details": "Samsung shows an error on its card form: 'Card 4111111111111111 is invalid'."})

    @classmethod
    def tearDownClass(cls):
        cls.env.stop()

    def test_admin_gets_the_matrix(self):
        admin = tests_support.use_authed_client(self.app).test_client()
        res = admin.get("/api/payment-tests?n=5", base_url=BASE)
        self.assertEqual(res.status_code, 200)
        data = res.get_json()
        self.assertEqual(data["history_per_cell"], 5)
        sam = next(p for p in data["platforms"] if p["key"] == "samsung")
        self.assertEqual(sam["cells"]["upi"]["status"], pt.QR_DETECTED)
        self.assertEqual(sam["cells"]["upi"]["best_status"], pt.QR_DETECTED)
        self.assertEqual([r["status"] for r in sam["cells"]["upi"]["runs"]], [pt.QR_DETECTED, pt.PAYMENT_PAGE_REACHED])
        self.assertEqual(sam["cells"]["card"]["status"], pt.CARD_FORM_REACHED)
        self.assertEqual(sam["cells"]["netbanking"]["status"], pt.NOT_TESTED)
        self.assertIsNotNone(sam["cells"]["upi"]["row"]["row_id"])
        self.assertNotIn("4111111111111111", res.get_data(as_text=True))
        self.assertEqual(admin.get("/api/payment-tests?n=abc", base_url=BASE).status_code, 400)

    def test_client_and_anonymous_are_refused(self):
        from flask.testing import FlaskClient
        self.app.test_client_class = FlaskClient  # no API token
        anon = self.app.test_client()
        self.assertEqual(anon.get("/api/payment-tests", base_url=BASE).status_code, 401)
        c = self.app.test_client()
        r = c.post("/login", base_url=BASE, data={"username": "ptclient", "password": "client-pass-1"})
        self.assertEqual(r.status_code, 302)
        self.assertEqual(c.get("/api/payment-tests", base_url=BASE).status_code, 403)
        tests_support.use_authed_client(self.app)

    def test_rehearsal_evidence_name_is_served_by_the_evidence_route(self):
        admin = tests_support.use_authed_client(self.app).test_client()
        # a valid rehearsal name is accepted by the name check (404: no such file here), a path is refused
        self.assertEqual(admin.get("/api/evidence/101500_samsung_B-1a2b3c_order1_profile1", base_url=BASE).status_code, 404)
        self.assertEqual(admin.get("/api/evidence/101500_samsung_x.y", base_url=BASE).status_code, 400)


if __name__ == "__main__":
    unittest.main()
