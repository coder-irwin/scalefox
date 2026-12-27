"""17 Dec 2026 13:35 (first paid card order): after the bank approved, Flipkart's 'order placed' page had no order
number and a 'desktop updates ... Deny / Allow' modal on top; the row was Confirmed without an ID."""
import os, sys, tempfile, unittest
from pathlib import Path
from unittest import mock
sys.path.insert(0, str(Path(__file__).resolve().parent)); sys.path.insert(0, str(Path(__file__).resolve().parent / "automation"))
import tests_support  # noqa: F401,E402


class Eng:
    brand = "Flipkart"; run_context = {"product_name": "Portronics USB Type C Cable"}; state = {}
    def __init__(self): self.logs = []
    def log(self, m, level="INFO"): self.logs.append((level, m))


@unittest.skipIf(os.environ.get("SKIP_BROWSER_TESTS"), "browser tests disabled")
class PaidOrderId(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from selenium import webdriver
        o = webdriver.ChromeOptions(); o.add_argument("--headless=new"); cls.d = webdriver.Chrome(options=o)

    @classmethod
    def tearDownClass(cls):
        cls.d.quit()

    def _open(self, html):
        f = Path(tempfile.mkdtemp()) / "p.html"; f.write_text("<meta charset=utf-8><body>" + html, encoding="utf-8"); self.d.get(f.as_uri())

    def test_modal_is_denied_never_allowed_and_id_read_from_page(self):
        import upi_watch
        self._open("<div id=m><p>Get quick desktop updates about My Orders and Recommendations by Flipkart</p>"
                   "<button style='width:100px;height:40px' onclick=\"document.getElementById('m').remove();document.body.insertAdjacentHTML('beforeend','<p>Order ID OD339434997336328100</p>')\">Deny</button>"
                   "<button style='width:100px;height:40px' onclick='window.allowed=1'>Allow</button></div><p>Delivery by Fri, Dec 18th</p>")
        e = Eng()
        self.assertEqual(upi_watch._paid_order_id(e, self.d), "OD339434997336328100")
        self.assertIsNone(self.d.execute_script("return window.allowed || null"))

    def test_falls_back_to_my_orders(self):
        import upi_watch
        self._open("<p>Delivery by Fri, Dec 18th '26</p><button>Continue Shopping</button>")
        with mock.patch.object(upi_watch, "_order_before_payment", return_value="OD339434997336328100") as rd:
            self.assertEqual(upi_watch._paid_order_id(Eng(), self.d), "OD339434997336328100")
            rd.assert_called_once()

    # ---- 17 Dec 2026 (owner): the same post-payment steps on JioMart / Croma / Reliance ---------------------------------
    def test_order_id_from_the_return_page_address(self):
        import upi_watch
        d = Path(tempfile.mkdtemp()); f = d / "order-status"
        f.write_text("<meta charset=utf-8><h2>Thank you! Your order is confirmed</h2>", encoding="utf-8")
        self.d.get(f.as_uri() + "?success=true&status=complete&order_id=JM6B18543401ECF970C8")
        e = Eng(); e.brand = "JioMart"
        with mock.patch.object(upi_watch, "_latest_from_my_orders", return_value="") as mo:
            self.assertEqual(upi_watch._paid_order_id(e, self.d), "JM6B18543401ECF970C8")
            mo.assert_not_called()

    def _my_orders(self, cards, rows=()):
        import upi_watch, order_tracking, order_log
        self._open("<p>Thank you for shopping</p>")
        e = Eng(); e.brand = "Croma"; e.run_context = {"product_name": "Croma Type C to Type C 4.9 Feet Cable", "recorded_at": "now"}
        mo = Path(tempfile.mkdtemp()) / "orders.html"; mo.write_text("<p>My Orders</p>", encoding="utf-8")
        with mock.patch.object(upi_watch, "_local_host", return_value=False), \
             mock.patch.dict(order_tracking.MY_ORDERS, {"Croma": mo.as_uri()}), \
             mock.patch.object(order_tracking, "read_cards", return_value=dict(cards)), \
             mock.patch.object(order_log, "read_orders", return_value=list(rows)):
            found = upi_watch._paid_order_id(e, self.d)
        self.assertEqual(len(self.d.window_handles), 1)  # the My Orders tab was closed
        return found

    def test_croma_id_from_my_orders_newest_matching_card(self):
        found = self._my_orders([("SOA123456789012", "Croma Type C to Type C Cable 1.5m (4.9 Feet) Order Placed"),
                                 ("SOA111111111111", "Boat Airdopes Delivered")])
        self.assertEqual(found, "SOA123456789012")

    def test_my_orders_never_takes_an_older_or_other_rows_order(self):
        # newest card is another product: no ID (an older order is never taken)
        self.assertEqual(self._my_orders([("SOA999999999999", "Samsung charger Delivered"),
                                          ("SOA123456789012", "Croma Type C to Type C Cable")]), "")
        # newest matching order already belongs to another row
        self.assertEqual(self._my_orders([("SOA123456789012", "Croma Type C to Type C Cable")],
                                         rows=[{"order_id": "SOA123456789012", "recorded_at": "earlier"}]), "")

    def test_tracking_scheduled_for_paid_id(self):
        import upi_watch, order_tracking
        with mock.patch.object(order_tracking, "check_later") as cl:
            upi_watch._track_soon("OD339434997336328100"); upi_watch._track_soon("")
        cl.assert_called_once_with(["OD339434997336328100"])


if __name__ == "__main__":
    unittest.main()
