"""The client's order sheet (29 Dec 2026, owner): a second Excel download in the client's own format.

The client's sheet (client_format_1229/in/format.xlsx, Sheet1) has 24 columns in a fixed order; their example row is
1 | NOV | 14 | TESTRAJ | TESTRAJ | 9123456789 | OD200000000000000001 | 1111 | 1111 | ACME FUND | FLIPKART | IPHONE 17 256 |
GREEN | 88730 | | | 16 Nov 2026 | DELIVERED | FMPP1000000001 | 135790 | 9123456789 | DONE | | MEERA.
Made-up people, phones and order ids only (the example row's shape, not a real order); nothing is contacted.
"""
import io
import sys
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent / "automation"))
import tests_support  # noqa: F401,E402  (test token + throwaway data root)
import client_sheet  # noqa: E402

# typed from the client's format.xlsx (Sheet1, row 1), exactly as they wrote it
CLIENT_HEADER = ["SNO", "MONTH", "DATE", "SHIP TO", "BILL TO", "ACCOUNT ID", "ORDER ID", "Virtual Card", "MAIN CARDS",
                 "Fund", "CHANNEL", "MODEL", "COLOR", "NET LANDING", "DISCOUNT", "AFTER CASHBACK", "REC DATE", "STATUS",
                 "Tracking", "OTP", "PHONE", "BILL STATUS", "REMARK", "NAME"]
CLIENT_WIDTHS = {"D": 14.7, "E": 11.3, "F": 28.8, "G": 22.6, "J": 12.8, "K": 12.4, "L": 20.4, "R": 14.1, "S": 23.2,
                 "U": 11.0, "W": 10.8}

ADDRESS = str({"id": "a1", "label": "Home", "name": "Testraj", "mobile": "9123456789", "house": "Flat 1, Test Tower",
               "area": "Test Road", "city": "New Delhi", "state": "Delhi", "pincode": "110001", "type": "Home"})


def example_row(**extra):
    row = {"recorded_at": "2026-11-14 10:12:00", "store": "Flipkart", "account": "3", "login_email": "9123456789",
           "delivery_address": ADDRESS, "product_name": "Apple iPhone 17 (Green, 256 GB)",
           "order_id": "OD200000000000000001", "status": "Confirmed", "card_last4": "1111", "quantity": "1",
           "unit_price": 88730.0, "total_amount": 88730.0, "owner": ""}
    row.update(extra)
    return row


CARDS = [{"label": "Biz card", "last4": "1111", "main_card": "1111", "fund": "Acme Fund"},
         {"label": "Other", "last4": "2222", "main_card": "2222", "fund": "acme fund"}]
TRACKING = {"OD200000000000000001": {"store": "Flipkart", "account": 3, "stage": "Delivered", "detail": "Delivered on Nov 16",
                                     "tracking_number": "FMPP1000000001", "delivery_otp": "135790",
                                     "delivered_on": "2026-11-16"}}
PROFILES = {("flipkart", 3): {"label": "Testraj FK", "person": "Meera", "person_id": "p1"}}


def read_back(data: bytes):
    from openpyxl import load_workbook
    return load_workbook(io.BytesIO(data))


class ClientSheetLayoutTests(unittest.TestCase):
    def build(self, orders, **kw):
        kw.setdefault("cards", CARDS)
        kw.setdefault("tracking", TRACKING)
        kw.setdefault("profiles", PROFILES)
        return read_back(client_sheet.export_client_xlsx_bytes(orders, **kw))

    def test_header_row_is_exactly_the_clients(self):
        ws = self.build([example_row()]).worksheets[0]
        self.assertEqual([c.value for c in ws[1]], CLIENT_HEADER)
        self.assertEqual(ws.max_column, 24)
        self.assertTrue(all(c.font.b for c in ws[1]))

    def test_example_row_comes_out_like_the_clients(self):
        ws = self.build([example_row()]).worksheets[0]
        got = [c.value for c in ws[2]]
        self.assertEqual(got, [1, "NOV", 14, "TESTRAJ", "TESTRAJ", "9123456789", "OD200000000000000001", 1111, 1111,
                               "ACME FUND", "FLIPKART", "IPHONE 17 256", "GREEN", 88730, None, None,
                               datetime(2026, 11, 16), "DELIVERED", "FMPP1000000001", 135790, 9123456789, None, None,
                               "MEERA"])
        cells = {h: c for h, c in zip(CLIENT_HEADER, ws[2])}
        self.assertEqual(cells["ACCOUNT ID"].data_type, "s")   # text: Excel never turns it into 7.83E+09
        self.assertEqual(cells["ORDER ID"].data_type, "s")
        self.assertEqual(cells["NET LANDING"].data_type, "n")
        self.assertTrue(cells["REC DATE"].is_date)
        self.assertEqual(cells["REC DATE"].number_format, "d-mmm")  # as in the client's sheet

    def test_column_widths_copy_the_clients(self):
        ws = self.build([example_row()]).worksheets[0]
        for col, width in CLIENT_WIDTHS.items():
            self.assertAlmostEqual(ws.column_dimensions[col].width, width, delta=0.15, msg=col)

    def test_only_placed_orders_oldest_first(self):
        rows = [
            example_row(recorded_at="2026-11-20 09:00:00", order_id="OD100000000000000002", status="Cancelled"),
            example_row(recorded_at="2026-11-19 09:00:00", order_id="", status="Rehearsed"),
            example_row(recorded_at="2026-11-18 09:00:00", order_id="", status="Not placed"),
            example_row(recorded_at="2026-11-17 09:00:00", order_id="", status="Stopped"),
            example_row(recorded_at="2026-11-16 09:00:00", order_id="OD100000000000000009", status="Payment pending"),
            example_row(recorded_at="2026-11-16 08:00:00", order_id="", status="Card check passed"),
            example_row(recorded_at="2026-11-15 09:00:00", order_id="", status="Confirmed"),  # no order id: not placed
            example_row(recorded_at="2026-11-15 08:00:00", order_id="OD100000000000000003", status="Cancel not confirmed"),
            example_row(recorded_at="2026-11-14 10:12:00"),
        ]
        ws = self.build(rows).worksheets[0]
        body = [[c.value for c in r] for r in ws.iter_rows(min_row=2)]
        self.assertEqual([r[6] for r in body], ["OD200000000000000001", "OD100000000000000003", "OD100000000000000002"])
        self.assertEqual([r[0] for r in body], [1, 2, 3])
        # no tracking for these two: STATUS falls back to the order row's own status, in capitals
        self.assertEqual([r[17] for r in body], ["DELIVERED", "CANCEL NOT CONFIRMED", "CANCELLED"])
        self.assertEqual([r[16] for r in body][1:], [None, None])

    def test_placed_statuses_are_documented(self):
        self.assertEqual(set(client_sheet.PLACED_STATUSES),
                         {"Confirmed", "Cancelled", "Cancellation requested", "Cancel not confirmed", "Returned",
                          "Refunded"})


class ClientSheetValueTests(unittest.TestCase):
    def one(self, row, **kw):
        kw.setdefault("cards", CARDS)
        kw.setdefault("tracking", TRACKING)
        kw.setdefault("profiles", PROFILES)
        rows = client_sheet.client_rows([row], **kw)
        self.assertEqual(len(rows), 1)
        return dict(zip(CLIENT_HEADER, rows[0]))

    def test_two_saved_cards_with_the_same_last4_leave_main_card_and_fund_blank(self):
        twins = CARDS + [{"label": "Twin", "last4": "1111", "main_card": "9999", "fund": "Other"}]
        got = self.one(example_row(), cards=twins)
        self.assertEqual((got["Virtual Card"], got["MAIN CARDS"], got["Fund"]), (1111, None, None))

    def test_card_without_labels_and_no_card(self):
        got = self.one(example_row(card_last4="0123"), cards=[{"last4": "0123"}])
        self.assertEqual((got["Virtual Card"], got["MAIN CARDS"], got["Fund"]), ("0123", None, None))  # leading 0 kept
        got = self.one(example_row(card_last4="", payment_method="upi"))
        self.assertEqual((got["Virtual Card"], got["MAIN CARDS"], got["Fund"]), (None, None, None))

    def test_tracking_without_the_new_fields_is_blank_not_an_error(self):
        tracking = {"OD200000000000000001": {"stage": "Shipped", "detail": "Shipped"}}
        got = self.one(example_row(), tracking=tracking)
        self.assertEqual((got["STATUS"], got["Tracking"], got["OTP"], got["REC DATE"]), ("SHIPPED", None, None, None))
        got = self.one(example_row(), tracking={})
        self.assertEqual(got["STATUS"], "CONFIRMED")
        bad = {"OD200000000000000001": {"stage": "Delivered", "delivered_on": "not a date", "delivery_otp": "012345"}}
        got = self.one(example_row(), tracking=bad)
        self.assertEqual((got["REC DATE"], got["OTP"]), (None, "012345"))
        got = self.one(example_row(), tracking={"OD200000000000000001": {"stage": "Delivered",
                                                                         "delivered_on": "2026-11-16T14:05:00"}})
        self.assertEqual(got["REC DATE"], datetime(2026, 11, 16))

    def test_page_text_address_email_login_and_no_person(self):
        row = example_row(delivery_address="Sample Testname, SECOND FLOOR, AB-12C, Testapuri, Delhi - 110001 (as shown by Flipkart)",
                          login_email="buyer.one@example.com", account="9")
        got = self.one(row)
        self.assertEqual((got["SHIP TO"], got["BILL TO"]), ("SAMPLE TESTNAME", "SAMPLE TESTNAME"))
        self.assertEqual(got["ACCOUNT ID"], "buyer.one@example.com")  # the store login as used (not capitalised)
        self.assertIsNone(got["PHONE"])                                 # no mobile in the text, login is an email
        self.assertIsNone(got["NAME"])                                  # profile 9 has no person

    def test_phone_falls_back_to_a_phone_login_and_billing_name_wins(self):
        addr = str({"name": "Testraj Singh", "billing_name": "Test Traders", "pincode": "110001"})
        got = self.one(example_row(delivery_address=addr, login_email="+91 98765 43210"))
        self.assertEqual((got["SHIP TO"], got["BILL TO"], got["PHONE"]), ("TESTRAJ SINGH", "TEST TRADERS", 9876543210))
        got = self.one(example_row(delivery_address="", login_email="9876543210"))
        self.assertEqual((got["SHIP TO"], got["PHONE"]), (None, 9876543210))

    def test_net_landing_from_unit_price_times_quantity(self):
        got = self.one(example_row(total_amount=None, unit_price="18999", quantity="2"))
        self.assertEqual(got["NET LANDING"], 37998)
        got = self.one(example_row(total_amount=19207.5))
        self.assertEqual(got["NET LANDING"], 19207.5)
        got = self.one(example_row(total_amount=None, unit_price=None))
        self.assertIsNone(got["NET LANDING"])

    def test_channel_month_and_date(self):
        got = self.one(example_row(store="Reliance Digital", recorded_at="2026-12-03 23:59:59.1"))
        self.assertEqual((got["CHANNEL"], got["MONTH"], got["DATE"]), ("RELIANCE DIGITAL", "DEC", 3))

    def test_profile_name_comes_from_people_when_loaded_from_setup(self):
        with mock.patch("account_setup.profile_index", return_value={("flipkart", 3): {"person": "Meera"}}), \
                mock.patch("account_setup.list_cards", return_value=[]), \
                mock.patch("order_tracking.load", return_value={}):
            rows = client_sheet.client_rows([example_row()])
        self.assertEqual(dict(zip(CLIENT_HEADER, rows[0]))["NAME"], "MEERA")


# Real product names, as the stores wrote them (sources: the app's order log before SQLite
# backups/original/orders_before_sqlite.csv, the store title shapes recorded in product_identity.py on 7 Dec 2026, the
# brand-store orders in test_brand_orders / test_hardening, and the two names from the owner's 29 Dec brief).
MODEL_COLOR_CASES = [
    # store, product name, MODEL, COLOR
    ("Flipkart", "Apple iPhone 17 (Green, 256 GB)", "IPHONE 17 256", "GREEN"),
    ("Flipkart", "SAMSUNG Galaxy S25 Ultra 5G (Titanium Silverblue, 256 GB) (12 GB RAM)", "GALAXY S25 ULTRA 256",
     "TITANIUM SILVERBLUE"),
    ("Flipkart", "Vivo T4 Lite 5G (Prism Blue, 4GB 128GB)", "T4 LITE 128", "PRISM BLUE"),
    ("Flipkart", "Samsung Galaxy F07 (Green, 64 GB)", "GALAXY F07 64", "GREEN"),
    ("Flipkart", "Samsung Galaxy S25 5G Snapdragon (Navy, 128 GB)", "GALAXY S25 128", "NAVY"),
    ("Flipkart", "boAt Airdopes 141 Elite ANC", "AIRDOPES 141 ELITE ANC", ""),
    ("Amazon", "Samsung Galaxy F07 (Green, 64 GB) (4 GB RAM)", "GALAXY F07 64", "GREEN"),
    ("Amazon", "Samsung Galaxy S25 5G Smartphone with Galaxy AI (Navy, 12GB RAM, 256GB Storage), Snapdragon 8 Elite",
     "GALAXY S25 256", "NAVY"),
    ("Amazon", "Apple iPhone 17 256 GB: 6.3-inch Display with ProMotion ..., Lavender", "IPHONE 17 256", "LAVENDER"),
    ("Amazon", "Apple iPhone 15 Pro (128 GB) - Natural Titanium", "IPHONE 15 PRO 128", "NATURAL TITANIUM"),
    ("Amazon", "Apple iPhone Air (256GB)", "IPHONE AIR 256", ""),
    ("Amazon", "boAt Airdopes 141", "AIRDOPES 141", ""),
    ("JioMart", "Apple iPhone 13 128 GB, Blue", "IPHONE 13 128", "BLUE"),
    ("JioMart", "Samsung Galaxy S25 5G 128 GB, 12 GB RAM, Navy, Mobile Phone", "GALAXY S25 128", "NAVY"),
    ("JioMart", "boAt Airdopes Joy", "AIRDOPES JOY", ""),
    ("Croma", "SAMSUNG Galaxy S25 5G (12GB RAM, 256GB, Icyblue)", "GALAXY S25 256", "ICYBLUE"),
    ("Croma", "boAt Airdopes 181 Pro", "AIRDOPES 181 PRO", ""),
    ("Reliance Digital", "boAt Nirvana Ion Truly Wireless in-Ear Earbuds (Charcoal Black) [known", "NIRVANA ION",
     "CHARCOAL BLACK"),
    ("Reliance Digital", "boAt Nirvana Ion", "NIRVANA ION", ""),
    ("Samsung", "Samsung Galaxy S25 (Navy, 128 GB)", "GALAXY S25 128", "NAVY"),
    ("Samsung", "Galaxy A37 5G (8 GB Memory)", "GALAXY A37", ""),
    ("OPPO", "OPPO Reno16 5G Starry White 8+128GB", "RENO16 128", "STARRY WHITE"),
    ("OPPO", "OPPO A6x 5G Olive Green 6+128GB", "A6X 128", "OLIVE GREEN"),
    ("OPPO", "OPPO K14", "K14", ""),
    ("vivo", "vivo X300 FE 8GB+256GB Urban Olive", "X300 FE 256", "URBAN OLIVE"),
    ("vivo", "vivo T5 Lite", "T5 LITE", ""),
    ("Apple", "Apple iPhone 17 (Mist Blue, 256 GB)", "IPHONE 17 256", "MIST BLUE"),
    # a model name that is only digits after the brand keeps the brand (else MODEL would be just "13R" / "14")
    ("Amazon", "OnePlus 13R (Astral Trail, 12GB RAM, 256GB Storage)", "ONEPLUS 13R 256", ""),
    ("Flipkart", "", "", ""),
]


class ModelColorTests(unittest.TestCase):
    def test_product_names_from_every_store(self):
        for store, name, model, color in MODEL_COLOR_CASES:
            with self.subTest(store=store, name=name):
                self.assertEqual(client_sheet.model_and_color(name), (model, color))


class ClientExportRouteTests(unittest.TestCase):
    def test_route_downloads_the_client_workbook_and_keeps_the_old_one(self):
        from app import app
        client = tests_support.use_authed_client(app).test_client()
        r = client.get("/api/orders/export-client.xlsx")
        self.assertEqual(r.status_code, 200)
        self.assertIn("spreadsheetml", r.content_type)
        self.assertIn("orders-client-format.xlsx", r.headers.get("Content-Disposition", ""))
        ws = read_back(r.data).worksheets[0]
        self.assertEqual([c.value for c in ws[1]], CLIENT_HEADER)
        old = client.get("/api/orders/export.xlsx")
        self.assertEqual(old.status_code, 200)
        self.assertIn("Orders", read_back(old.data).sheetnames)

    def test_a_client_gets_only_their_own_orders(self):
        import app as appmod
        rows = [example_row(order_id="OD100000000000000001", owner="client1"),
                example_row(order_id="OD100000000000000002", owner="client2")]
        seen = {}
        with appmod.app.test_request_context("/api/orders/export-client.xlsx"):
            from flask import g
            g.user = {"username": "client1", "role": "client"}
            with mock.patch("order_log.read_orders_full", return_value=rows), \
                    mock.patch("client_sheet.export_client_xlsx_bytes",
                               side_effect=lambda r, **kw: seen.setdefault("rows", r) and b"x"):
                appmod.export_orders_client_xlsx()
        self.assertEqual([r["order_id"] for r in seen["rows"]], ["OD100000000000000001"])


class CurrentExcelTotalsTests(unittest.TestCase):
    """29 Dec 2026: /api/orders/export.xlsx read read_orders(), which has no unit_price / total_amount, so 'Unit price'
    and 'Order total' were blank for every order in the client's current Excel download."""

    def test_current_excel_has_the_order_total(self):
        from app import app
        client = tests_support.use_authed_client(app).test_client()
        row = {**example_row(order_id="OD100000000000000003"), "unit_price": 88730.0, "total_amount": 88730.0,
               "quantity": "1"}
        with mock.patch("order_log.read_orders_full", return_value=[row]):
            r = client.get("/api/orders/export.xlsx")
        self.assertEqual(r.status_code, 200)
        ws = read_back(r.data).worksheets[0]
        header = [c.value for c in ws[1]]
        values = dict(zip(header, [c.value for c in ws[2]]))
        self.assertEqual(values["Order ID"], "OD100000000000000003")
        self.assertEqual(values["Order total"], 88730)
        self.assertEqual(values["Unit price"], 88730)

if __name__ == "__main__":
    unittest.main()
