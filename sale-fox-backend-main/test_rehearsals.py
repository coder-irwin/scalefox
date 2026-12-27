"""Nightly rehearsals (automation/rehearsals.py). Everything is mocked: no store, no browser, no real run."""
import json
import os
import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import MagicMock, patch

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE / "automation"))

import rehearsals  # noqa: E402

PRODUCT = {"product_name": "Portronics Type C Cable 1 m", "product_url": "https://www.flipkart.com/p/itm1",
           "expected_price": 159.0, "saved_at": "2026-12-18T10:00:00"}


def _tmpdir():
    # inside the project folder (never /tmp); removed after each test
    return tempfile.TemporaryDirectory(dir=str(HERE), prefix="_test_rehearsals_")


class FakeStores:
    """start / batch / busy / stop stand-ins that record every call in order."""

    def __init__(self, busy=(), finish_after=1, final_status="rehearsed", start_body=None):
        self.busy = set(busy)
        self.events = []
        self.payloads = {}
        self.finish_after = finish_after
        self.final_status = final_status
        self.start_body = start_body
        self.polls = {}
        self.active = set()
        self.max_active = 0
        self.stopped = []

    def busy_fn(self, store):
        return (store in self.busy, "a checkout is running" if store in self.busy else "")

    def start_fn(self, store, payload):
        self.events.append(("start", store))
        self.payloads[store] = dict(payload)
        self.active.add(store)
        self.max_active = max(self.max_active, len(self.active))
        body = {"id": f"B-{store}", "status": "running", "rehearsal": payload.get("rehearsal") is True}
        if self.start_body is not None:
            body = self.start_body
        return 202, body

    def batch_fn(self, store):
        self.polls[store] = self.polls.get(store, 0) + 1
        if self.finish_after is not None and self.polls[store] >= self.finish_after:
            self.active.discard(store)
            self.events.append(("finished", store))
            return {"id": f"B-{store}", "status": self.final_status, "orders_done": 0,
                    "results": [{"state": "REHEARSED", "status": "cancelled",
                                 "detail": f"Rehearsal: profile 2 reached 'Pay ₹159' (₹159); stopped there, nothing was ordered."}]}
        return {"id": f"B-{store}", "status": "running", "results": []}

    def stop_fn(self, store, batch_id):
        self.stopped.append((store, batch_id))

    def deps(self, **extra):
        d = {"start_fn": self.start_fn, "busy_fn": self.busy_fn, "batch_fn": self.batch_fn, "stop_fn": self.stop_fn,
             "product_fn": lambda store, query: dict(PRODUCT), "profile_fn": lambda store: 2,
             "sleep": lambda s: None, "poll": 0}
        d.update(extra)
        return d


class PayloadTests(unittest.TestCase):
    def test_payload_always_rehearsal_and_no_auto_approval(self):
        fake = FakeStores()
        for store in rehearsals.PLAN:
            res = rehearsals.run_rehearsal(store, **fake.deps())
            self.assertEqual(res["status"], "rehearsed", res)
            p = fake.payloads[store]
            self.assertIs(p["rehearsal"], True)
            self.assertIs(p["auto_approve_pay"], False)
            self.assertIs(p["auto_approve_cod"], False)
            self.assertEqual(p["payment_method"], "cards")
            self.assertEqual((p["total_units"], p["units_per_order"], p["accounts"]), (1, 1, [2]))
            self.assertIs(p["confirm_bulk"], True)
            self.assertEqual(p["confirm_total_units"], "1")
            self.assertIsNot(p.get("fill_mode"), True)
            self.assertNotIn("auto_approve_max_total", p)

    def test_result_shape_and_final_step(self):
        res = rehearsals.run_rehearsal("flipkart", **FakeStores().deps())
        for key in ("store", "status", "reached_final", "final_label", "total", "where_stopped", "seconds"):
            self.assertIn(key, res)
        self.assertTrue(res["reached_final"])
        self.assertEqual((res["final_label"], res["total"]), ("Pay ₹159", "₹159"))
        self.assertIn("not approved", res["where_stopped"])

    def test_refuses_when_rehearsal_missing(self):
        fake = FakeStores()
        original = rehearsals.build_payload
        bad = lambda store, product, account: {k: v for k, v in original(store, product, account).items()
                                               if k != "rehearsal"}
        with patch.object(rehearsals, "build_payload", bad):
            res = rehearsals.run_rehearsal("amazon", **fake.deps())
        self.assertEqual(res["status"], "refused")
        self.assertIn("rehearsal is not True", res["where_stopped"])
        self.assertEqual(fake.events, [])  # the start function was never called

    def test_check_payload_refuses_every_unsafe_variant(self):
        good = rehearsals.build_payload("amazon", PRODUCT, 1)
        rehearsals.check_payload(good)
        for change in ({"rehearsal": False}, {"rehearsal": "true"}, {"rehearsal": 1}, {"auto_approve_pay": True},
                       {"auto_approve_cod": None}, {"fill_mode": True}, {"auto_approve_max_total": 500},
                       {"total_units": 2}, {"accounts": [1, 2]}):
            with self.subTest(change=change), self.assertRaises(rehearsals.RehearsalRefused):
                rehearsals.check_payload({**good, **change})

    def test_started_batch_not_marked_rehearsal_is_stopped(self):
        fake = FakeStores(start_body={"id": "B-x", "status": "running"})
        res = rehearsals.run_rehearsal("jiomart", **fake.deps())
        self.assertEqual(res["status"], "refused")
        self.assertEqual(fake.stopped, [("jiomart", "B-x")])

    def test_store_refusal_is_recorded_not_started(self):
        fake = FakeStores()
        fake.start_fn = lambda store, payload: (409, {"error": "Croma checkout is switched off"})
        res = rehearsals.run_rehearsal("croma", **fake.deps(start_fn=fake.start_fn))
        self.assertEqual(res["status"], "not_started")
        self.assertIn("switched off", res["where_stopped"])

    def test_timeout_stops_the_batch(self):
        fake = FakeStores(finish_after=None)
        clock = iter(range(0, 10_000, 30))
        res = rehearsals.run_rehearsal("reliance", timeout=60, clock=lambda: next(clock), **fake.deps())
        self.assertEqual(res["status"], "timeout")
        self.assertEqual(fake.stopped, [("reliance", "B-reliance")])

    def test_order_reported_in_rehearsal_raises_alert(self):
        fake = FakeStores()
        fake.batch_fn = lambda store: {"id": f"B-{store}", "status": "completed", "orders_done": 1,
                                       "results": [{"state": "CONFIRMED", "detail": ""}]}
        res = rehearsals.run_rehearsal("flipkart", **fake.deps(batch_fn=fake.batch_fn))
        self.assertEqual(res["status"], "ALERT_order_reported")
        self.assertIn("alert", res)

    def test_no_product_or_profile_skips_without_start(self):
        fake = FakeStores()
        res = rehearsals.run_rehearsal("amazon", **fake.deps(product_fn=lambda s, q: None))
        self.assertEqual(res["status"], "skipped")
        res = rehearsals.run_rehearsal("amazon", **fake.deps(profile_fn=lambda s: None))
        self.assertEqual(res["status"], "skipped")
        self.assertEqual(fake.events, [])


class StartFunctionGuardTests(unittest.TestCase):
    def test_real_code_still_has_the_rehearsal_lines(self):
        source = (HERE / "automation" / "unified_automation.py").read_text(encoding="utf-8")
        for mark in rehearsals.START_MARKS:
            self.assertIn(mark, source)
        self.assertTrue(rehearsals.runner_honours_rehearsal())

    def test_view_that_ignores_rehearsal_is_refused(self):
        called = []

        def bulk_start():  # no rehearsal handling in here
            called.append(1)

        app = MagicMock()
        app.view_functions = {"automation_amazon.bulk_start": bulk_start}
        start = rehearsals.app_start_fn(app)
        with self.assertRaises(rehearsals.RehearsalRefused):
            start("amazon", rehearsals.build_payload("amazon", PRODUCT, 1))
        self.assertEqual(called, [])
        app.test_request_context.assert_not_called()

    def test_calls_the_view_in_a_request_context(self):
        from flask import Flask, jsonify, request
        app = Flask("rehearsal_test")
        seen = {}

        def bulk_start():
            data = request.get_json()
            batch = {"id": "B-1", "status": "running"}
            batch["rehearsal"] = data.get("rehearsal") is True
            seen.update(data)
            return jsonify(batch), 202

        app.add_url_rule("/api/automation/amazon/bulk/start", "automation_amazon.bulk_start", bulk_start,
                         methods=["POST"])
        code, body = rehearsals.app_start_fn(app)("amazon", rehearsals.build_payload("amazon", PRODUCT, 3))
        self.assertEqual((code, body["id"], body["rehearsal"]), (202, "B-1", True))
        self.assertIs(seen["rehearsal"], True)


class RunAllTests(unittest.TestCase):
    def setUp(self):
        self.tmp = _tmpdir()
        self.env = patch.dict(os.environ, {"SALEFOX_REHEARSALS_DIR": self.tmp.name})
        self.env.start()

    def tearDown(self):
        self.env.stop()
        self.tmp.cleanup()

    def test_one_store_at_a_time(self):
        fake = FakeStores(finish_after=3)
        out = rehearsals.run_all(**fake.deps())
        self.assertEqual([r["store"] for r in out], list(rehearsals.PLAN))
        self.assertEqual(fake.max_active, 1)
        expected = []
        for store in rehearsals.PLAN:
            expected += [("start", store), ("finished", store)]
        self.assertEqual(fake.events, expected)

    def test_skips_busy_stores(self):
        fake = FakeStores(busy={"amazon", "croma"})
        out = {r["store"]: r for r in rehearsals.run_all(**fake.deps())}
        self.assertEqual(out["amazon"]["status"], "skipped")
        self.assertIn("busy", out["amazon"]["where_stopped"])
        self.assertEqual(out["croma"]["status"], "skipped")
        self.assertEqual(out["flipkart"]["status"], "rehearsed")
        self.assertNotIn(("start", "amazon"), fake.events)
        self.assertNotIn(("start", "croma"), fake.events)

    def test_second_pass_refused_while_one_runs(self):
        fake = FakeStores()
        with rehearsals._RUN_LOCK:
            out = rehearsals.run_all(**fake.deps())
        self.assertEqual(out[0]["status"], "skipped")
        self.assertEqual(fake.events, [])

    def test_results_file_written_to_env_dir(self):
        rehearsals.run_all(["flipkart", "amazon"], **FakeStores().deps())
        path = Path(self.tmp.name) / f"{datetime.now().strftime('%Y-%m-%d')}.json"
        rows = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual([r["store"] for r in rows], ["flipkart", "amazon"])
        self.assertTrue(all(r["status"] == "rehearsed" for r in rows))
        rehearsals.run_all(["jiomart"], **FakeStores().deps())  # appended, not overwritten
        self.assertEqual(len(rehearsals.read_results()), 3)


class SchedulerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = _tmpdir()
        rehearsals._scheduler_started = False

    def tearDown(self):
        rehearsals._scheduler_started = False
        self.tmp.cleanup()

    def test_off_by_default(self):
        env = {k: v for k, v in os.environ.items() if k != "SALEFOX_REHEARSALS_AT"}
        with patch.dict(os.environ, env, clear=True), patch.object(rehearsals.threading, "Thread") as thread:
            self.assertIsNone(rehearsals.start_scheduler(app=object()))
            self.assertIsNone(rehearsals.start_scheduler("02:30", app=object()))  # `at` alone does not switch it on
            thread.assert_not_called()

    def test_invalid_time_stays_off(self):
        for value in ("", "off", "25:00", "2:61", "abc"):
            with self.subTest(value=value), patch.dict(os.environ, {"SALEFOX_REHEARSALS_AT": value}), \
                    patch.object(rehearsals.threading, "Thread") as thread:
                self.assertIsNone(rehearsals.start_scheduler(app=object()))
                thread.assert_not_called()

    def test_starts_only_when_env_set(self):
        with patch.dict(os.environ, {"SALEFOX_REHEARSALS_AT": "02:30"}), \
                patch.object(rehearsals.threading, "Thread") as thread:
            self.assertIsNotNone(rehearsals.start_scheduler(app=object()))
            thread.assert_called_once()
            thread.return_value.start.assert_called_once()

    def test_night_skipped_when_any_store_busy(self):
        run_all_fn = MagicMock()
        with patch.dict(os.environ, {"SALEFOX_REHEARSALS_DIR": self.tmp.name}):
            out = rehearsals.scheduled_tick(busy_fn=lambda s: (s == "jiomart", "bulk B-1 is running"),
                                            run_all_fn=run_all_fn)
            rows = rehearsals.read_results()
        run_all_fn.assert_not_called()
        self.assertEqual(out[0]["status"], "skipped")
        self.assertIn("jiomart: bulk B-1 is running", rows[0]["where_stopped"])

    def test_night_runs_when_all_idle(self):
        run_all_fn = MagicMock(return_value=[])
        rehearsals.scheduled_tick(busy_fn=lambda s: (False, ""), run_all_fn=run_all_fn, start_fn="S")
        run_all_fn.assert_called_once()
        self.assertEqual(run_all_fn.call_args.kwargs["start_fn"], "S")


class ProductPickTests(unittest.TestCase):
    def test_cheapest_in_stock_exact_match_from_saved_search(self):
        with _tmpdir() as tmp, patch.object(rehearsals, "DATA_DIR", Path(tmp)):
            rows = [
                {"title": "Cheap but related", "price_num": 49, "url": "https://www.amazon.in/dp/A", "in_stock": True, "_match": "related"},
                {"title": "Cheap but out of stock", "price_num": 59, "url": "https://www.amazon.in/dp/B", "in_stock": False, "_match": "exact"},
                {"title": "Wrong site", "price_num": 69, "url": "https://example.com/dp/C", "in_stock": True, "_match": "exact"},
                {"title": "Exact 199", "price": "₹199", "url": "https://www.amazon.in/dp/D", "in_stock": True, "_match": "exact"},
                {"title": "Exact 127", "price_num": 127.0, "url": "https://www.amazon.in/dp/E", "in_stock": True, "_match": "exact"},
            ]
            qf = rehearsals._query_file("amazon", "USB  Type C cable")
            qf.parent.mkdir(parents=True)
            qf.write_text(json.dumps(rows), encoding="utf-8")
            got = rehearsals.pick_product("amazon")
            self.assertEqual((got["product_name"], got["expected_price"]), ("Exact 127", 127.0))
            self.assertIsNone(rehearsals.pick_product("flipkart"))

    def test_latest_file_used_only_for_the_same_query(self):
        with _tmpdir() as tmp, patch.object(rehearsals, "DATA_DIR", Path(tmp)):
            folder = Path(tmp) / "jiomart"
            folder.mkdir()
            row = {"title": "Phone", "price_num": 9999, "url": "https://www.jiomart.com/p/1", "in_stock": True,
                   "_match": "exact", "_match_query": "samsung galaxy m06"}
            (folder / "jiomart_products.json").write_text(json.dumps([row]), encoding="utf-8")
            self.assertIsNone(rehearsals.pick_product("jiomart"))
            row["_match_query"] = "usb type c cable"
            (folder / "jiomart_products.json").write_text(json.dumps([row]), encoding="utf-8")
            self.assertEqual(rehearsals.pick_product("jiomart")["product_url"], "https://www.jiomart.com/p/1")


if __name__ == "__main__":
    unittest.main()
