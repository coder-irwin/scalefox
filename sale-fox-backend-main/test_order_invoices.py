"""Invoice download (16 Dec 2026, PRD 20): a direct PDF link is fetched with the page's cookies; a 'Download Invoice'
button that starts a browser download is captured; no invoice control -> an honest message. Local replica pages
served over HTTP in headless Chrome; nothing is contacted."""
import http.server, os, socketserver, sys, tempfile, threading, unittest
from pathlib import Path
from unittest import mock
sys.path.insert(0, str(Path(__file__).resolve().parent)); sys.path.insert(0, str(Path(__file__).resolve().parent / "automation"))
import tests_support  # noqa: F401,E402

PDF = b"%PDF-1.4\n1 0 obj<<>>endobj\ntrailer<<>>\n%%EOF\n"
ROOT = Path(tempfile.mkdtemp(prefix="salefox_inv_test_"))
(ROOT / "inv.pdf").write_bytes(PDF)
(ROOT / "link.html").write_text("<h2>Order OD1</h2><a href='/inv.pdf'>Download Invoice</a>", encoding="utf-8")
(ROOT / "button.html").write_text("""<h2>Order OD2</h2><button onclick="const a=document.createElement('a');
 a.href=window.URL.createObjectURL(new Blob(['%PDF-1.4 fake'], {type:'application/pdf'})); a.download='invoice.pdf'; document.body.appendChild(a); a.click();">Download Invoice</button>""", encoding="utf-8")
# Amazon-style 'Invoice' popover: the summary link carries the order number, the real PDF link does not
(ROOT / "documents" / "download" / "abc").mkdir(parents=True, exist_ok=True)
(ROOT / "documents" / "download" / "abc" / "invoice.pdf").write_bytes(PDF)
(ROOT / "popover.html").write_text("""<div class="a-popover" style="display:block"><ul>
<li><a href="/print.html?orderID=407-1">Printable Order Summary</a></li>
<li><a href="/documents/download/abc/invoice.pdf">Invoice</a></li></ul></div>""", encoding="utf-8")
(ROOT / "print.html").write_text("<h1>Order Summary</h1>", encoding="utf-8")
# Amazon menu with three documents: fee invoice, packing slip, credit note (all PDFs, different bytes)
(ROOT / "documents" / "download" / "slip").mkdir(parents=True, exist_ok=True)
(ROOT / "documents" / "download" / "slip" / "invoice.pdf").write_bytes(PDF + b"% slip\n")
(ROOT / "documents" / "download" / "cn").mkdir(parents=True, exist_ok=True)
(ROOT / "documents" / "download" / "cn" / "invoice.pdf").write_bytes(PDF + b"% credit\n")
(ROOT / "menu3.html").write_text("""<div class="a-popover" style="display:block"><ul>
<li><a href="/print.html?orderID=405-9">Printable Order Summary</a></li>
<li><a href="/documents/download/abc/invoice.pdf">Invoice</a></li>
<li><a href="/documents/download/slip/invoice.pdf">Warranty / Pslip</a></li>
<li><a href="/documents/download/cn/invoice.pdf">Credit note</a></li></ul></div>""", encoding="utf-8")
(ROOT / "none.html").write_text("<h2>Order OD3</h2><p>Arriving tomorrow</p>", encoding="utf-8")
# a list page with two orders, each with its own invoice button (JioMart-style): only OD5's must be used
(ROOT / "list.html").write_text("""<div class=card><p>Order ID JM4</p><a href='/wrong.pdf'>Download invoice</a></div>
<div class=card><p>Order ID JM5</p><a href='/inv.pdf'>Download invoice</a></div>""", encoding="utf-8")


class H(http.server.SimpleHTTPRequestHandler):
    def __init__(self, *a, **k): super().__init__(*a, directory=str(ROOT), **k)
    def log_message(self, *a): pass


@unittest.skipIf(os.environ.get("SKIP_BROWSER_TESTS"), "browser tests disabled")
class InvoiceGrabTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.srv = tests_support.ReplicaServer(("127.0.0.1", 0), H); threading.Thread(target=cls.srv.serve_forever, daemon=True).start()
        cls.base = f"http://127.0.0.1:{cls.srv.server_address[1]}"
        from selenium import webdriver
        o = webdriver.ChromeOptions(); o.add_argument("--headless=new"); cls.d = webdriver.Chrome(options=o)

    @classmethod
    def tearDownClass(cls):
        cls.d.quit(); cls.srv.shutdown()

    def test_direct_link_is_fetched_with_cookies(self):
        import order_invoices as oi
        self.d.get(self.base + "/link.html")
        data = oi.grab(self.d, Path(tempfile.mkdtemp()))
        self.assertEqual(data, PDF)

    def test_button_download_is_captured(self):
        import order_invoices as oi
        self.d.get(self.base + "/button.html")
        data = oi.grab(self.d, Path(tempfile.mkdtemp()))
        self.assertTrue(data.startswith(b"%PDF"))

    def test_list_page_uses_only_this_orders_card(self):
        import order_invoices as oi
        self.d.get(self.base + "/list.html")
        self.assertEqual(oi.grab(self.d, Path(tempfile.mkdtemp()), "JM5"), PDF)
        with self.assertRaises(RuntimeError):  # the other card's link is a 404: never silently another order's invoice
            oi.grab(self.d, Path(tempfile.mkdtemp()), "JM4")

    def test_amazon_popover_pdf_link_wins_over_the_summary(self):
        import order_invoices as oi
        self.d.get(self.base + "/popover.html")
        self.assertEqual(oi.grab(self.d, Path(tempfile.mkdtemp()), "407-1"), PDF)

    def test_amazon_menu_keeps_every_document(self):
        import order_invoices as oi
        self.d.get(self.base + "/menu3.html")
        docs = oi.grab_all(self.d, Path(tempfile.mkdtemp()), "405-9")
        self.assertEqual([label for label, _ in docs], ["Invoice", "Warranty / Pslip", "Credit note"])
        self.assertEqual(docs[0][1], PDF)

    def test_presigned_file_host_is_read_directly(self):
        import order_invoices as oi
        with mock.patch.object(oi, "_direct_pdf", return_value=PDF) as direct:
            self.assertEqual(oi.fetch_pdf(self.d, "https://s3.amazonaws.com/generated_invoices_v2/x.pdf?X-Amz-Signature=1"), PDF)
        direct.assert_called_once()

    def test_no_invoice_control_is_an_honest_message(self):
        import order_invoices as oi
        self.d.get(self.base + "/none.html")
        with self.assertRaises(RuntimeError) as cm:
            oi.grab(self.d, Path(tempfile.mkdtemp()))
        self.assertIn("no invoice for this order yet", str(cm.exception))


class InvoiceRoutesTests(unittest.TestCase):
    def test_file_route_404_before_a_download_and_200_after(self):
        import order_invoices as oi
        from app import app
        c = tests_support.use_authed_client(app).test_client()
        with mock.patch.object(oi, "INVOICE_DIR", Path(tempfile.mkdtemp())):
            self.assertEqual(c.get("/api/orders/invoice/flipkart/OD123").status_code, 404)
            f = oi.INVOICE_DIR / "flipkart" / "OD123.pdf"; f.parent.mkdir(parents=True); f.write_bytes(PDF)
            r = c.get("/api/orders/invoice/flipkart/OD123")
            self.assertEqual(r.status_code, 200); self.assertTrue(r.data.startswith(b"%PDF"))

    def test_extra_documents_are_listed_and_served(self):
        import order_invoices as oi
        from app import app
        c = tests_support.use_authed_client(app).test_client()
        with mock.patch.object(oi, "INVOICE_DIR", Path(tempfile.mkdtemp())):
            folder = oi.INVOICE_DIR / "amazon"; folder.mkdir(parents=True)
            (folder / "405-9.pdf").write_bytes(PDF); (folder / "405-9__warranty-pslip.pdf").write_bytes(PDF)
            self.assertEqual(oi.extra_files("Amazon", "405-9"), [{"label": "Warranty Pslip", "part": "warranty-pslip"}])
            r = c.get("/api/orders/invoice/amazon/405-9/warranty-pslip")
            self.assertEqual(r.status_code, 200); self.assertTrue(r.data.startswith(b"%PDF"))
            self.assertEqual(c.get("/api/orders/invoice/amazon/405-9/nothing").status_code, 404)

    def test_start_refuses_rows_without_an_order_id(self):
        import order_invoices as oi
        with self.assertRaises(ValueError):
            oi.start({"store": "Flipkart", "order_id": ""})
        with self.assertRaises(ValueError):
            oi.start({"store": "Samsung", "order_id": "SM1"})


if __name__ == "__main__":
    unittest.main()
