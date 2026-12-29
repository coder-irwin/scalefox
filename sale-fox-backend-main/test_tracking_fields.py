"""v1.0.7 (29 Dec 2026, client order sheet): courier tracking number, delivery OTP and delivered date read from the
store's own order pages (order_tracking.parse_extras) and kept in tracking.json.

Fixtures (tests_data/tracking/) are the real page texts read 29 Dec 2026 from copied, signed-in store profiles
(headless, read only) with personal data replaced by fakes; flipkart_detail_delivered_screenshot.txt was typed by eye
from a 16 Dec 2026 screenshot. No store has been seen showing a delivery OTP yet (Flipkart said "See code here when the
order is out for delivery"), so the OTP-shown cases below use the label shapes only and are marked SHAPE (not seen live).
"""
import json
import logging
import os
import shutil
import sys
import tempfile
import types
import unittest
from datetime import datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
FIX = HERE / "tests_data" / "tracking"
TMP = Path(tempfile.mkdtemp(prefix="salefox_tracking_fields_"))
os.environ["ORDER_TRACKING_AFTER_ORDER"] = "0"


class OwnTrackingFile(unittest.TestCase):
    """Each test reads / writes its own scratch tracking.json (other test modules set ORDER_TRACKING_FILE too)."""

    def setUp(self):
        self._env = os.environ.get("ORDER_TRACKING_FILE")
        os.environ["ORDER_TRACKING_FILE"] = str(TMP / "tracking.json")
        shutil.rmtree(TMP, ignore_errors=True)

    def tearDown(self):
        shutil.rmtree(TMP, ignore_errors=True)
        if self._env is None:
            os.environ.pop("ORDER_TRACKING_FILE", None)
        else:
            os.environ["ORDER_TRACKING_FILE"] = self._env
import order_tracking as ot  # noqa: E402


def fixture(name: str) -> str:
    """Fixture text without its '# ...' header lines; CRLF-safe (a Windows checkout may convert line endings)."""
    text = (FIX / name).read_bytes().decode("utf-8").replace("\r\n", "\n")
    return "\n".join(line for line in text.split("\n") if not line.startswith("# "))


def props(name: str) -> dict:
    return json.loads((FIX / name).read_bytes().decode("utf-8"))


def amazon_card(text: str) -> str:
    """What read_cards keeps for an Amazon order: the block after 'ORDER # <id>'."""
    return text.split("ORDER # 405-1111111-2222222", 1)[1]


MAILS = []  # order e-mails the refresh would send (a fake unified_automation: the real one drives Chrome)
_SAVED_UA = None


def setUpModule():
    global _SAVED_UA
    _SAVED_UA = sys.modules.get("unified_automation")
    fake = types.ModuleType("unified_automation")
    fake.dispatch_order_email = lambda *args: MAILS.append(args)
    sys.modules["unified_automation"] = fake


def tearDownModule():
    if _SAVED_UA is not None:
        sys.modules["unified_automation"] = _SAVED_UA
    else:
        sys.modules.pop("unified_automation", None)


DEC29 = datetime(2026, 12, 29, 10, 0)
DEC16 = datetime(2026, 12, 16, 21, 0)


class ParseExtrasFromStorePages(unittest.TestCase):
    """Table-driven: store, card text, detail page text, page data (props), expected stage, expected fields."""

    CASES = [
        # name, store, card, detail, props, now, stage, expected
        ("flipkart shipped, OTP not shown yet, tracking id from the page's own data",
         "Flipkart", fixture("flipkart_card_shipped.txt"), fixture("flipkart_detail_shipped.txt"),
         props("flipkart_detail_shipped_props.json"), DEC29, "Shipped", {"tracking_number": "FMPP1234567890"}),
        ("flipkart shipped, page text only: the id is behind 'See All Updates' -> blank, never a guess",
         "Flipkart", fixture("flipkart_card_shipped.txt"), fixture("flipkart_detail_shipped.txt"),
         None, DEC29, "Shipped", {}),
        ("flipkart delivered: 'Delivered, Oct 20'; 'Order can be tracked by <phone>' is NOT a tracking number",
         "Flipkart", fixture("flipkart_detail_delivered_screenshot.txt"), "", None, DEC16, "Delivered",
         {"delivered_on": "2026-10-20"}),
        ("flipkart delivered, date from the page data (actualDeliveredDate, epoch ms)",
         "Flipkart", "Delivered, Oct 20", "", {"tracking": ["FMPP1234567890"],
                                              "delivered": [int(datetime(2026, 10, 20, 14, 5).timestamp() * 1000)]},
         DEC29, "Delivered", {"tracking_number": "FMPP1234567890", "delivered_on": "2026-10-20"}),
        ("flipkart not shipped yet", "Flipkart", "boAt Airdopes\n₹1,653\nDelivery expected by Thu Dec 10\n"
         "Your Order has been placed.", "", None, DEC29, "Placed", {}),
        ("amazon delivered: list block + Track package page (Tracking ID)",
         "Amazon", amazon_card(fixture("amazon_card_delivered.txt")), fixture("amazon_tracker_delivered_1.txt"),
         None, DEC29, "Delivered", {"tracking_number": "360000000001", "delivered_on": "2026-12-15"}),
        ("amazon delivered (2nd order, 'Shipped with Amazon')",
         "Amazon", "Delivered 3 December\nPackage was handed to resident", fixture("amazon_tracker_delivered_2.txt"),
         None, DEC29, "Delivered", {"tracking_number": "360000000002", "delivered_on": "2026-12-03"}),
        ("amazon delivered, Track package page not read: date only",
         "Amazon", amazon_card(fixture("amazon_card_delivered.txt")), "", None, DEC29, "Delivered",
         {"delivered_on": "2026-12-15"}),
        ("jiomart delivered card 'Delivered, Nov 10'", "JioMart", fixture("jiomart_card_delivered.txt"), "", None,
         DEC29, "Delivered", {"delivered_on": "2026-11-10"}),
        ("jiomart shipment page 'Delivered On Oct 14' (Shipment ID is JioMart's own id, not a courier number)",
         "JioMart", fixture("jiomart_detail_delivered_2.txt"), "", None, DEC29, "Delivered",
         {"delivered_on": "2026-10-14"}),
        ("jiomart 'Delivered on Jan 23' read in December -> January of this year (order dated 23 Jan, 2026)",
         "JioMart", fixture("jiomart_detail_delivered_3.txt"), "", None, DEC29, "Delivered",
         {"delivered_on": "2026-01-23"}),
        ("jiomart delivered page 1", "JioMart", fixture("jiomart_detail_delivered_1.txt"), "", None, DEC29,
         "Delivered", {"delivered_on": "2026-11-10"}),
        ("reliance: 'AWB No.' label with '-' (cancelled) -> no tracking number",
         "Reliance Digital", "Cancelled", fixture("reliance_detail_cancelled.txt"), None, DEC29, "Cancelled", {}),
    ]

    def test_cases(self):
        for name, store, card, detail, page_props, now, stage, expected in self.CASES:
            with self.subTest(name):
                self.assertEqual(ot.parse_card(card)["stage"], stage)
                got = ot.parse_extras(store, card, detail, page_props, stage=stage, order_id="OD111122223333444100",
                                      now=now)
                self.assertEqual(got, expected)


class LabelShapes(unittest.TestCase):
    """Tight labelled patterns; a wrong number is worse than a blank."""

    def extras(self, text, stage="Out for delivery", now=DEC29, order_id=""):
        return ot.parse_extras("Flipkart", text, "", None, stage=stage, order_id=order_id, now=now)

    def test_otp_label_shapes(self):  # SHAPE: these labels have not been seen live on a store yet
        for text in ("Delivery OTP: 482913", "Share OTP 482913 with the delivery agent", "OTP\n482913",
                     "Delivery code 482913", "OTP for delivery is 482913"):
            with self.subTest(text):
                self.assertEqual(self.extras(text).get("delivery_otp"), "482913")

    def test_not_an_otp(self):
        for text in ("Delivery Requires OTP\nSee code here when the order is out for delivery.",
                     "Please call 1800-5-726-7864 for OTP 1800-5-726-7864 help", "Enter OTP",
                     "Order can be tracked by 9000000002.", "Delivery PIN 110001", "OTP 12345678",
                     "Payment OTP 482913"):
            with self.subTest(text):
                self.assertNotIn("delivery_otp", self.extras(text))

    def test_tracking_label_shapes(self):
        cases = {"Tracking ID: 360000000003": "360000000003", "AWB No.\n77712345678": "77712345678",
                 "Tracking Number : DL1234567890IN": "DL1234567890IN",
                 "Shipped\nEkart Logistics - FMPP9876543210": "FMPP9876543210"}
        for text, want in cases.items():
            with self.subTest(text):
                self.assertEqual(self.extras(text, stage="Shipped").get("tracking_number"), want)

    def test_not_a_tracking_number(self):
        for text in ("Tracking ID\nSee all updates", "Tracking number unavailable", "AWB No.\n-\nCN No.\n-",
                     "Order can be tracked by 9000000002.", "Shipment ID\nJM6AA000000000AA0001-01",
                     "Tracking ID: OD111122223333444100"):  # the order id itself is not a courier number
            with self.subTest(text):
                self.assertNotIn("tracking_number", self.extras(text, stage="Shipped", order_id="OD111122223333444100"))

    def test_delivered_date_shapes_and_year(self):
        cases = [("Delivered on Aug 17", DEC29, "2026-08-17"), ("Delivered, Jan 09", DEC29, "2026-01-09"),
                 ("Delivered 15 December", DEC29, "2026-12-15"), ("Delivered on 3rd Dec 2025", DEC29, "2025-12-03"),
                 ("Delivered, Dec 30", datetime(2027, 1, 2), "2026-12-30"),  # read after New Year
                 ("Delivered Today", DEC29, "2026-12-29"), ("Delivered, Yesterday", DEC29, "2026-12-28"),
                 ("Delivered\nWed, 14 Oct, 02.18 PM", DEC29, "2026-10-14")]
        for text, now, want in cases:
            with self.subTest(text):
                self.assertEqual(self.extras(text, stage="Delivered", now=now).get("delivered_on"), want)

    def test_no_delivered_date_unless_delivered(self):
        for text, stage in (("Delivery, Wed Dec 30 By 11 PM", "Shipped"),
                            ("Your order will now be delivered on Tomorrow, Dec 30", "Shipped"),
                            ("Delivered on Aug 17", "Shipped"),  # a stray line on a page that is not delivered
                            ("Delivered to TESTNAME at other", "Delivered"),
                            ("Item yet to be delivered.", "Delivered")):
            with self.subTest(text):
                self.assertNotIn("delivered_on", self.extras(text, stage=stage))


class StoredFields(OwnTrackingFile):
    ROW = {"order_id": "OD111122223333444100", "store": "Flipkart", "account": "1", "product": "Instax Mini 13",
           "status": "Confirmed", "recorded_at": "2026-12-24 10:00:00"}

    def test_fields_written_and_blank_read_never_erases(self):
        shipped = {"card": fixture("flipkart_card_shipped.txt"), "detail": fixture("flipkart_detail_shipped.txt"),
                   "props": props("flipkart_detail_shipped_props.json")}
        ot.refresh(read_cards=lambda s, a: {"OD111122223333444100": shipped}, orders=[dict(self.ROW)])
        entry = ot.load()["OD111122223333444100"]
        self.assertEqual(entry["stage"], "Shipped")
        self.assertEqual(entry["tracking_number"], "FMPP1234567890")
        self.assertNotIn("delivery_otp", entry)  # OTP not shown yet: not written
        self.assertNotIn("delivered_on", entry)
        ofd = {"card": "Out for delivery\nYour item is out for delivery", "detail": "Delivery OTP: 482913"}  # SHAPE
        ot.refresh(read_cards=lambda s, a: {"OD111122223333444100": ofd}, orders=[dict(self.ROW)])
        entry = ot.load()["OD111122223333444100"]
        self.assertEqual((entry["tracking_number"], entry["delivery_otp"]), ("FMPP1234567890", "482913"))
        # a later read with nothing (plain card text, no detail page) keeps every known value
        ot.refresh(read_cards=lambda s, a: {"OD111122223333444100": "Out for delivery"}, orders=[dict(self.ROW)])
        entry = ot.load()["OD111122223333444100"]
        self.assertEqual((entry["tracking_number"], entry["delivery_otp"]), ("FMPP1234567890", "482913"))
        # not on My Orders this time: still kept
        ot.refresh(read_cards=lambda s, a: {}, orders=[dict(self.ROW)])
        entry = ot.load()["OD111122223333444100"]
        self.assertEqual((entry["tracking_number"], entry["delivery_otp"]), ("FMPP1234567890", "482913"))
        ot.refresh(read_cards=lambda s, a: {"OD111122223333444100": "Delivered Today\nYour item has been delivered"},
                   orders=[dict(self.ROW)])
        entry = ot.load()["OD111122223333444100"]
        self.assertEqual(entry["stage"], "Delivered")
        self.assertEqual(entry["delivered_on"], datetime.now().strftime("%Y-%m-%d"))
        self.assertEqual((entry["tracking_number"], entry["delivery_otp"]), ("FMPP1234567890", "482913"))

    def test_plain_string_cards_still_work(self):  # the old read_cards contract (str values) is unchanged
        ot.refresh(read_cards=lambda s, a: {"OD111122223333444100": "Delivered on Aug 17\nYour item has been delivered"},
                   orders=[dict(self.ROW)])
        entry = ot.load()["OD111122223333444100"]
        self.assertEqual(entry["stage"], "Delivered")
        self.assertRegex(entry["delivered_on"], r"^\d{4}-08-17$")


class OtpPrivacy(OwnTrackingFile):
    """The delivery OTP lives only in tracking.json: never in detail / history / e-mail / order log / app log."""

    def setUp(self):
        super().setUp()
        MAILS.clear()
        self.records = []
        handler = logging.Handler()
        handler.emit = lambda record: self.records.append(record.getMessage())
        self.handler = handler
        logging.getLogger().addHandler(handler)

    def tearDown(self):
        logging.getLogger().removeHandler(self.handler)
        super().tearDown()

    def test_parse_card_detail_masks_an_otp(self):
        parsed = ot.parse_card("Out for delivery\nOut for delivery today, share OTP 482913 with the agent")
        self.assertEqual(parsed["stage"], "Out for delivery")
        self.assertNotIn("482913", parsed["detail"])

    def test_otp_not_in_email_history_or_logs(self):
        row = dict(StoredFields.ROW)
        ot.refresh(read_cards=lambda s, a: {row["order_id"]: "Shipped\nYour item has been shipped."}, orders=[dict(row)])
        card = {"card": "Out for delivery\nOut for delivery today. Share OTP 482913 with the delivery agent",
                "detail": "Delivery OTP: 482913"}
        ot.refresh(read_cards=lambda s, a: {row["order_id"]: card}, orders=[dict(row)])
        entry = ot.load()[row["order_id"]]
        self.assertEqual(entry["delivery_otp"], "482913")  # stored for the client sheet only
        self.assertTrue(MAILS, "the stage change should send the usual order e-mail")
        self.assertNotIn("482913", json.dumps(MAILS))
        self.assertNotIn("482913", entry["detail"])
        self.assertNotIn("482913", json.dumps(entry["history"]))
        self.assertNotIn("482913", "\n".join(self.records))


class FakeDriver:
    """Records every page opened; execute_script answers the link list, the page text and the page data."""

    def __init__(self, hrefs, pages, login_after=None):
        self.hrefs, self.pages, self.opened, self.current_url, self.login_after = hrefs, pages, [], "", login_after

    def execute_script(self, script, *args):
        if "querySelectorAll(arguments[0])" in script:
            return list(self.hrefs)
        if "innerText" in script:
            return self.pages.get(self.current_url, "")
        return {"tracking": ["FMPP1234567890"], "delivered": []}

    def get(self, url):
        self.opened.append(url)
        self.current_url = url
        if self.login_after is not None and len(self.opened) > self.login_after:
            self.current_url = "https://www.flipkart.com/account/login?ret=/order_details"


class DetailPages(unittest.TestCase):
    """Only the order's own detail / Track package link is ever opened (navigation; nothing clicked or typed)."""

    def setUp(self):
        self._sleep = ot.time.sleep
        ot.time.sleep = lambda s: None

    def tearDown(self):
        ot.time.sleep = self._sleep

    def test_only_safe_links_of_the_store_are_kept(self):
        hrefs = ["https://www.flipkart.com/order_details?order_id=OD111122223333444100&item_id=1&unit_id=2",
                 "https://www.flipkart.com/order_details?order_id=OD111122223333444100&item_id=1&unit_id=2",
                 "https://www.flipkart.com/rv/order_details/cancel?order_id=OD222233334444555100",
                 "https://evil.example/order_details?order_id=OD333344445555666100",
                 "https://www.flipkart.com/order_details?order_id=OD444455556666777100"]
        links = ot.detail_links("Flipkart", FakeDriver(hrefs, {}))
        self.assertEqual(sorted(links), ["OD111122223333444100", "OD444455556666777100"])
        amazon = ["https://www.amazon.in/progress-tracker/package?orderId=405-1111111-2222222&shipmentId=FAKEShip1",
                  "https://www.amazon.in/your-orders/order-details?orderID=403-3333333-4444444"]
        self.assertEqual(list(ot.detail_links("Amazon", FakeDriver(amazon, {}))), ["405-1111111-2222222"])
        self.assertEqual(ot.detail_links("JioMart", FakeDriver(hrefs, {})), {})  # no courier number on JioMart pages

    def test_read_details_reads_text_and_page_data_and_stops_on_sign_in(self):
        url1 = "https://www.flipkart.com/order_details?order_id=OD111122223333444100"
        url2 = "https://www.flipkart.com/order_details?order_id=OD444455556666777100"
        pages = {url1: fixture("flipkart_detail_shipped.txt"), url2: "OD444455556666777100 Shipped"}
        driver = FakeDriver([], pages)
        got = ot.read_details("Flipkart", driver, {"OD111122223333444100": url1, "OD444455556666777100": url2})
        self.assertEqual(driver.opened, [url1, url2])
        self.assertEqual(got["OD111122223333444100"]["props"]["tracking"], ["FMPP1234567890"])
        self.assertIn("Delivery Requires OTP", got["OD111122223333444100"]["detail"])
        driver = FakeDriver([], pages, login_after=0)
        self.assertEqual(ot.read_details("Flipkart", driver, {"OD111122223333444100": url1,
                                                              "OD444455556666777100": url2}), {})
        self.assertEqual(driver.opened, [url1])  # signed out: stopped, nothing typed

    def test_detail_page_opened_only_while_something_is_missing(self):
        shipped = fixture("flipkart_card_shipped.txt")
        self.assertTrue(ot._needs_detail(shipped, {}))
        self.assertTrue(ot._needs_detail(shipped, {"tracking_number": "FMPP1234567890"}))  # OTP not seen yet
        self.assertFalse(ot._needs_detail(shipped, {"tracking_number": "FMPP1234567890", "delivery_otp": "482913"}))
        self.assertFalse(ot._needs_detail("Delivery expected by Thu Dec 10", {}))  # not shipped yet
        self.assertFalse(ot._needs_detail("Cancelled", {}))
        self.assertFalse(ot._needs_detail("Delivered on Aug 17", {"tracking_number": "X1234567", "delivered_on": "2026-08-17"}))


if __name__ == "__main__":
    unittest.main()
