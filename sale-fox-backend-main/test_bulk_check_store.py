"""Bug #2 (16 Dec 2026): a held unit (REQUIRES_REVIEW after a crash / unclear final click) is settled from the store's
My Orders on that unit's own profile. Unreadable store -> nothing changes (never bought twice). Nothing is contacted."""
import sys, threading, unittest
from unittest import mock
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent)); sys.path.insert(0, str(Path(__file__).resolve().parent / "automation"))
import tests_support  # noqa: F401,E402
import bulk_runner  # noqa: E402

JOB = {"id": "B-chk", "product_name": "Vivo T4 Lite 5G"}


class _Engine:
    brand = "Flipkart"
    def __init__(self): self.lock = threading.Lock(); self.state = {"status": "idle"}; self.opened = []
    def launch_browser(self, account): self.opened.append(account)
    def log(self, *a, **k): pass


class CheckStoreTests(unittest.TestCase):
    def setUp(self):
        self.item = {"idx": 1, "account": 4, "status": "REQUIRES_REVIEW", "order_id": ""}
        self.sets = []
        p = [mock.patch.object(bulk_runner, "_item", side_effect=lambda j, i: dict(self.item)),
             mock.patch.object(bulk_runner, "load_job", return_value=JOB),
             mock.patch.object(bulk_runner, "_set_item", side_effect=lambda j, i, **kw: (self.sets.append(kw), self.item.update(kw))),
             mock.patch.object(bulk_runner, "_db")]
        for x in p:
            x.start(); self.addCleanup(x.stop)

    def test_new_order_counts_as_placed_on_the_units_own_profile(self):
        e = _Engine()
        with mock.patch.object(bulk_runner, "verify_unconfirmed", return_value=("confirmed", "OD1")):
            out = bulk_runner.check_store_for_item(e, "B-chk", 1)
        self.assertEqual(e.opened, [4])
        self.assertEqual((out["verdict"], self.item["status"], self.item["order_id"]), ("confirmed", "CONFIRMED", "OD1"))

    def test_no_new_order_returns_the_unit_to_the_queue(self):
        with mock.patch.object(bulk_runner, "verify_unconfirmed", return_value=("not_placed", "")):
            out = bulk_runner.check_store_for_item(_Engine(), "B-chk", 1)
        self.assertEqual((out["verdict"], self.item["status"]), ("not_placed", "PENDING"))

    def test_unreadable_store_changes_nothing(self):
        with mock.patch.object(bulk_runner, "verify_unconfirmed", return_value=("unknown", "")):
            out = bulk_runner.check_store_for_item(_Engine(), "B-chk", 1)
        self.assertEqual((out["verdict"], self.item["status"], self.sets), ("unknown", "REQUIRES_REVIEW", []))

    def test_only_held_units_can_be_checked(self):
        self.item["status"] = "CONFIRMED"
        with self.assertRaises(ValueError):
            bulk_runner.check_store_for_item(_Engine(), "B-chk", 1)


if __name__ == "__main__":
    unittest.main()
