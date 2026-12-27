"""16 Dec 2026 (client, 18:44): after ordering, the orders must download as an Excel sheet. The workbook is built from
the order log with the PRD columns; numbers stay numbers. Nothing is contacted."""
import io, sys, unittest
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent)); sys.path.insert(0, str(Path(__file__).resolve().parent / "automation"))
import tests_support  # noqa: F401,E402
from unittest import mock
import order_log  # noqa: E402


class ReadableCellsTests(unittest.TestCase):
    """17 Dec 2026 05:21 (export by eye): the address column showed "{'label': 'Testapuri office'…" and empty cells 'None'."""
    def test_address_and_none(self):
        from order_log import readable_address
        self.assertEqual(readable_address({"label": "Testapuri office", "name": "Testraj Singh", "house": "AB-12C", "area": "Testapuri",
                                           "city": "New Delhi", "state": "Delhi", "pincode": "110001"}),
                         "Testapuri office — Testraj Singh, AB-12C, Testapuri, New Delhi, Delhi 110001")
        self.assertEqual(readable_address("{'label': 'Testapuri office', 'pincode': '110001'}"), "Testapuri office — 110001")
        self.assertEqual(readable_address(None), ""); self.assertEqual(readable_address("plain text"), "plain text")


class OrdersXlsxTests(unittest.TestCase):
    def test_workbook_has_prd_columns_and_numbers(self):
        from openpyxl import load_workbook
        rows = [{"recorded_at": "2026-12-16 18:38:28", "store": "Flipkart", "order_id": "OD339428180353634100", "account": "2",
                 "login_email": "9000000002", "gst_number": "07AAACT0000A1ZH", "delivery_address": "AB-12C Testapuri 110001",
                 "product_name": "Vivo T4 Lite 5G", "quantity": "1", "payment_method": "cod", "unit_price": 18999, "total_amount": 19207.0,
                 "status": "Cancelled", "status_title": "Cancelled by the seller", "card_last4": "", "batch": "B-df2b32", "product_url": "https://www.flipkart.com/x"}]
        with mock.patch.object(order_log, "read_orders", return_value=rows):
            wb = load_workbook(io.BytesIO(order_log.export_xlsx_bytes()))
        ws = wb["Orders"]
        header = [c.value for c in ws[1]]
        for wanted in ("Store / platform", "Order ID", "Email / phone used", "GST number", "Delivery address", "Quantity", "Payment method", "Order total", "Status"):
            self.assertIn(wanted, header)
        row = {c.value: v.value for c, v in zip(ws[1], ws[2])}
        self.assertEqual(row["Order ID"], "OD339428180353634100")
        self.assertEqual(row["Quantity"], 1)
        self.assertEqual(row["Order total"], 19207.0)
        self.assertEqual(row["Status"], "Cancelled")

    def test_route_downloads_a_workbook(self):
        from app import app
        client = tests_support.use_authed_client(app).test_client()
        r = client.get("/api/orders/export.xlsx")
        self.assertEqual(r.status_code, 200)
        self.assertIn("spreadsheetml", r.content_type)
        self.assertTrue(r.data.startswith(b"PK"))  # a zip = xlsx


if __name__ == "__main__":
    unittest.main()
