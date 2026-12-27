"""17 Dec 2026 22:52 live: JioMart JM6B23D11901F1D48FE4 was recorded 'Cancelled (verified on JioMart)' at 18:25 but
JioMart kept it active ('Arriving by Dec 21', 'Cancel Order'); tracking read 'Placed' 4 times and nobody was told.
Cancel checks now read only THIS order, and every dashboard cancel is re-read on the store 2 and 30 minutes later."""
import os, sys, tempfile, unittest
from pathlib import Path
from unittest import mock
sys.path.insert(0, str(Path(__file__).resolve().parent)); sys.path.insert(0, str(Path(__file__).resolve().parent / "automation"))
import tests_support  # noqa: F401,E402
import order_cancel, order_tracking  # noqa: E402

# lines read from JioMart's live shipment page at 22:52 (the order still active)
ACTIVE_PAGE = "\n".join(["Delivery in", "14 mins", "Work", "Home", "Account", "My Order", "Order Tracking", "Help",
                         "Arriving by Dec 21", "Ordered", "Thu, 17 Dec, 05.41 PM", "Under Process", "Shipped",
                         "Out For Delivery", "Delivered", "Items in this order (1)", "Order details", "Order ID",
                         "JM6B23D11901F1D48FE4", "Total", "₹149", "Cancel Order"])
CANCELLED_PAGE = "\n".join(["Home", "Help", "Cancelled", "Refund of ₹149 has been initiated", "Items in this order (1)",
                            "Order ID", "JM6B23D11901F1D48FE4", "Total", "₹149"])


class JioMartShipmentStateTests(unittest.TestCase):
    def test_live_active_page_is_active(self):
        self.assertEqual(order_cancel.jiomart_shipment_state(ACTIVE_PAGE), "active")

    def test_cancelled_page_is_cancelled(self):
        self.assertEqual(order_cancel.jiomart_shipment_state(CANCELLED_PAGE), "cancelled")

    def test_cancelled_word_elsewhere_does_not_count(self):
        page = ACTIVE_PAGE.replace("Cancel Order", "") + "\nYou may also like\nCancelled\nOrder again"
        self.assertEqual(order_cancel.jiomart_shipment_state(page), "active")

    def test_still_offering_cancel_is_never_cancelled(self):
        self.assertEqual(order_cancel.jiomart_shipment_state(CANCELLED_PAGE + "\nCancel Order"), "active")


class OneOrderCardTests(unittest.TestCase):
    def test_croma_next_card_cancelled_not_read(self):
        page = ("Order ID: EC262841759744 Order Date 17 Dec 2026 Portronics cable ₹218 Order Placed Track Order\n"
                "Order ID: EC261232199680 Order Date 17 Dec 2026 cable Cancelled on 17 Dec Refund Initiated")
        card = order_cancel.order_card(page, "EC262841759744", order_cancel.CROMA_ID)
        self.assertIn("Order Placed", card); self.assertNotIn("Cancelled", card)

    def test_reliance_next_card_cancelled_not_read(self):
        page = ("RD6B23E09A0ED4C27F05 cable ₹199 Order Placed View Details\nRD6B23EC950EB8F946E6 cable Cancelled")
        card = order_cancel.order_card(page, "RD6B23E09A0ED4C27F05", order_cancel.RELIANCE_ID)
        self.assertNotIn("Cancelled", card)


class CancelReReadTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.env = mock.patch.dict(os.environ, {"ORDER_TRACKING_FILE": os.path.join(self.tmp.name, "t.json")}); self.env.start()

    def tearDown(self):
        self.env.stop(); self.tmp.cleanup()

    ROW = {"order_id": "JM6B23D11901F1D48FE4", "store": "JioMart", "account": "1", "status": "Cancelled",
           "recorded_at": "2026-12-17 17:40:59", "details": "Cancelled from the dashboard (verified on JioMart)."}

    def _refresh(self, card):
        updates = []
        with mock.patch("order_log.update_order", side_effect=lambda ra, st, ch: updates.append(ch)):
            out = order_tracking.refresh(read_cards=lambda s, a: {"JM6B23D11901F1D48FE4": card}, orders=[dict(self.ROW)])
        return out, updates

    def test_dashboard_cancel_is_read_again_and_flagged_when_still_active(self):
        order_tracking.note_stage("JM6B23D11901F1D48FE4", "JioMart", 1, "Cancelled", "dashboard cancel", verify=True)
        out, updates = self._refresh("Arriving by, Dec 21\nOrdered")
        self.assertEqual(out["checked"], 1)            # not skipped although the stage was final
        self.assertEqual(updates[-1]["status"], "Cancel not confirmed")
        self.assertIn("cancel it again", updates[-1]["details"])

    def test_confirmed_cancel_stays_cancelled_and_stops_rereading(self):
        order_tracking.note_stage("JM6B23D11901F1D48FE4", "JioMart", 1, "Cancelled", "dashboard cancel", verify=True)
        out, updates = self._refresh("Cancelled\nRefund of ₹149 has been initiated")
        self.assertFalse(any(u.get("status") == "Cancel not confirmed" for u in updates))
        self.assertFalse(order_tracking.load()["JM6B23D11901F1D48FE4"].get("verify"))
        out2, _ = self._refresh("Cancelled")
        self.assertEqual(out2["checked"], 0)           # final and confirmed: not read again

    def test_old_cancel_without_verify_is_not_reread(self):
        order_tracking.note_stage("JM6B23D11901F1D48FE4", "JioMart", 1, "Cancelled", "old")
        out, _ = self._refresh("Arriving by, Dec 21")
        self.assertEqual(out["checked"], 0)


class ReCancelAllowedTests(unittest.TestCase):
    def test_cancel_not_confirmed_can_be_cancelled_again(self):
        with mock.patch.object(order_cancel.threading, "Thread"):
            out = order_cancel.start({"store": "JioMart", "order_id": "JM6B23D11901F1D48FE4", "status": "Cancel not confirmed"})
        self.assertEqual(out["status"], "started")
        with self.assertRaises(ValueError):
            order_cancel.start({"store": "JioMart", "order_id": "JMX", "status": "Cancelled"})


class RefundTrackerTests(unittest.TestCase):
    """18 Dec 2026: a cancelled PAID order keeps being read until the store shows the refund; its words are kept."""
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.env = mock.patch.dict(os.environ, {"ORDER_TRACKING_FILE": os.path.join(self.tmp.name, "t.json")}); self.env.start()

    def tearDown(self):
        self.env.stop(); self.tmp.cleanup()

    def test_refund_words_and_watch(self):
        row = {"order_id": "JM1", "store": "JioMart", "account": "1", "status": "Cancelled", "payment_method": "cards",
               "recorded_at": "2026-12-18 09:00:00", "details": ""}
        with mock.patch("order_log.update_order"):
            order_tracking.refresh(read_cards=lambda s, a: {"JM1": "Cancelled\nRefund of ₹149 has been initiated"}, orders=[dict(row)])
            e = order_tracking.load()["JM1"]
            self.assertIn("Refund of ₹149 has been initiated", e["refund"]); self.assertTrue(e.get("refund_watch"))
            out = order_tracking.refresh(read_cards=lambda s, a: {"JM1": "Cancelled\nRefund of ₹149 completed on 18 Dec"}, orders=[dict(row)])
            self.assertEqual(out["checked"], 1)          # still read: the refund was only initiated
            self.assertIn("completed", order_tracking.load()["JM1"]["refund"])
            out = order_tracking.refresh(read_cards=lambda s, a: {"JM1": "Cancelled"}, orders=[dict(row)])
            self.assertEqual(out["checked"], 0)          # refund done: no more reads

    def test_cod_is_not_watched(self):
        row = {"order_id": "OD1", "store": "Flipkart", "account": "1", "status": "Cancelled", "payment_method": "cod",
               "recorded_at": "2026-12-18 09:00:00", "details": ""}
        with mock.patch("order_log.update_order"):
            order_tracking.refresh(read_cards=lambda s, a: {"OD1": "Cancelled"}, orders=[dict(row)])
        self.assertFalse(order_tracking.load()["OD1"].get("refund_watch"))


if __name__ == "__main__":
    unittest.main()
