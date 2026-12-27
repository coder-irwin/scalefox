"""16 Dec 2026 18:27 (Flow 1, Flipkart profile 4): the final step was reached but not confirmed; the batch stopped and
the engine stayed 'awaiting_confirmation' (a later cancel was refused). The app must read My Orders itself: a NEW order
-> confirmed; anything else (newest order already known, nothing listed, unreadable store) -> a person (27 Dec 2026,
review fix R1-4: never 'not placed' by itself). Nothing is contacted."""
import sys, threading, unittest
from unittest import mock
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent)); sys.path.insert(0, str(Path(__file__).resolve().parent / "automation"))
import tests_support  # noqa: F401,E402
import bulk_runner  # noqa: E402


class _Switch:
    def __init__(self, d): self.d = d
    def new_window(self, kind): self.d.tabs.append(kind)
    def window(self, h): self.d.back.append(h)


class _Driver:
    current_window_handle = "main"
    def __init__(self): self.tabs, self.back, self.closed = [], [], 0; self.switch_to = _Switch(self)
    def close(self): self.closed += 1


class _Engine:
    def __init__(self, driver, status="awaiting_confirmation"):
        self.brand = "Flipkart"; self.driver = driver; self.lock = threading.Lock(); self.logs = []
        self.state = {"status": status}; self.run_context = {"recorded_at": "2026-12-16 18:26:00"}
    def log(self, m, level="INFO"): self.logs.append(m)


class _Sys:
    def __init__(self, oid): self.oid = oid
    def _latest_order_id(self, driver, product): return self.oid


KNOWN = [{"order_id": "OD339428097118344100"}, {"order_id": ""}]
REQ = {"product_name": "Vivo T4 Lite 5G (Titanium Gold 2026)", "account": 4, "quantity": 1}


class VerifyUnconfirmedTests(unittest.TestCase):
    def test_new_order_on_my_orders_is_confirmed(self):
        d = _Driver()
        with mock.patch("payment_systems.get_payment_system", return_value=_Sys("OD339428999999999900")), \
                mock.patch("order_log.read_orders", return_value=KNOWN):
            self.assertEqual(bulk_runner.verify_unconfirmed(_Engine(d), REQ), ("confirmed", "OD339428999999999900"))
        self.assertEqual((d.tabs, d.closed, d.back), (["tab"], 1, ["main"]))  # read in a second tab, QR/checkout tab kept

    def test_an_already_known_or_missing_order_is_held_not_called_not_placed(self):
        # 27 Dec 2026 (review fix R1-4, fixer FB): this used to assert ('not_placed', ''), and fill mode then ordered
        # AGAIN. A known newest order may be the previous order of the same item, and None also means "not listed yet"
        # or "the page could not be read" (the readers swallow their errors): neither proves nothing was placed.
        with mock.patch("payment_systems.get_payment_system", return_value=_Sys("OD339428097118344100")), \
                mock.patch("order_log.read_orders", return_value=KNOWN):
            self.assertEqual(bulk_runner.verify_unconfirmed(_Engine(_Driver()), REQ), ("unknown", ""))
        with mock.patch("payment_systems.get_payment_system", return_value=_Sys(None)), \
                mock.patch("order_log.read_orders", return_value=KNOWN):
            self.assertEqual(bulk_runner.verify_unconfirmed(_Engine(_Driver()), REQ), ("unknown", ""))

    def test_unreadable_store_still_asks_a_person(self):
        self.assertEqual(bulk_runner.verify_unconfirmed(_Engine(None), REQ), ("unknown", ""))

        class Broken(_Sys):
            def _latest_order_id(self, driver, product): raise RuntimeError("HTTPConnectionPool: Max retries exceeded")
        with mock.patch("payment_systems.get_payment_system", return_value=Broken("x")), \
                mock.patch("order_log.read_orders", return_value=KNOWN):
            self.assertEqual(bulk_runner.verify_unconfirmed(_Engine(_Driver()), REQ), ("unknown", ""))

    def test_engine_is_released_after_review(self):
        e = _Engine(_Driver())
        bulk_runner._release_engine(e, "error")
        self.assertEqual(e.state["status"], "error")
        e2 = _Engine(_Driver(), status="completed")
        bulk_runner._release_engine(e2, "error")
        self.assertEqual(e2.state["status"], "completed")  # only an 'awaiting_confirmation' leftover is cleared


if __name__ == "__main__":
    unittest.main()


class FillNeverStaysRunningTests(unittest.TestCase):
    def test_app_error_inside_the_fill_loop_ends_the_batch_as_failed(self):
        import bulk_fill
        batch = {"id": "B-test", "status": "running", "results": [], "fill": {}}
        eng = _Engine(_Driver())

        def boom(**kw):
            raise RuntimeError("item_limits.json is not writable")

        with mock.patch.object(bulk_fill.bulk_runner, "_save_job", lambda b: None):
            out = bulk_fill.run_fill_batch(eng, "flipkart", batch, [1, 2], 2, 2, boom, tries_per_profile=2, probe_max=2)
        self.assertEqual(out["status"], "failed")
        self.assertIn("stopped on an app error", out["message"])
        self.assertFalse(out["_fill_active"])
        self.assertTrue(any("Bulk fill error" in m for m in eng.logs))
