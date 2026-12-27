import unittest
"""Bulk fill mode (15 Dec 2026): max per profile, then switch profile by itself. Fake store; nothing is opened."""
import os, sys, tempfile, threading, unittest
from pathlib import Path
from unittest import mock
sys.path.insert(0, str(Path(__file__).resolve().parent / "automation"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import tests_support  # noqa: F401,E402  (17 Dec 22:45: run alone, this file wrote the real data/profile_blocks.json)
import bulk_fill  # noqa: E402
import bulk_runner  # noqa: E402


class NextQuantityTests(unittest.TestCase):
    def test_store_named_quantity_and_halving(self):
        self.assertEqual(bulk_fill.next_quantity("JioMart kept the quantity at 3", 10), 3)
        self.assertEqual(bulk_fill.next_quantity("UPI cannot be used for payments over ₹1,00,000", 10), 5)
        self.assertEqual(bulk_fill.next_quantity("COD not available for 3 units in one order", 3), 2)
        self.assertEqual(bulk_fill.next_quantity("Reliance Digital stopped the quantity at 1, not 10.", 10), 1)
        self.assertEqual(bulk_fill.next_quantity("UPI not offered: Amazon shows no UPI option for this order", 10), 5)
        self.assertIsNone(bulk_fill.next_quantity("COD not available: Amazon says: 'Unavailable for this payment.'", 1))
        self.assertIsNone(bulk_fill.next_quantity("Profile 4 is not signed in", 10))


class FakeStore:
    """Profile 1: max 3 units/order, 2 orders; profile 2: refuses (COD off); profile 3: accepts anything."""
    def __init__(self):
        self.orders = []
    def run_batch(self, engine, brand_key, batch, reqs):
        req = reqs[0]; a, q, i = req["account"], req["quantity"], req["_index"]
        placed_here = [o for o in self.orders if o[0] == a]
        if a == 1 and q > 3:
            state, detail = "FAILED", "Flipkart kept the quantity at 3."
        elif a == 1 and len(placed_here) >= 2:
            state, detail = "FAILED", "COD not available on this account any more."
        elif a == 2:
            state, detail = "FAILED", "Cash on Delivery not available (profile 2). Flipkart says: 'COD unavailable'."
        else:
            state, detail = "CONFIRMED", "ok"
            self.orders.append((a, q))
        batch["results"].append({"index": i, "account": a, "quantity": q, "state": state, "detail": detail})
        self.items[i] = {"status": state, "detail": detail}
        return batch


class FillRunTests(unittest.TestCase):
    def test_fills_profile_then_switches_until_done(self):
        store = FakeStore(); store.items = {}
        batch = {"id": "B-test", "_stop": threading.Event(), "results": [], "orders_done": 0, "units_done": 0}
        engine = mock.MagicMock()
        with mock.patch.object(bulk_runner, "_item", side_effect=lambda j, i: store.items.get(i)), \
                mock.patch.object(bulk_runner, "_save_job"):
            out = bulk_fill.run_fill_batch(engine, "flipkart", batch, [1, 2, 3], 14, 10,
                                           lambda a, q, i: {"account": a, "quantity": q}, 5, store.run_batch)
        self.assertEqual(out["status"], "completed")
        # profile 1: the store kept the ITEM at 3 per order -> later profiles start at 3; 2 refused; 3 took the rest
        self.assertEqual(store.orders, [(1, 3), (1, 3), (3, 3), (3, 3), (3, 2)])
        self.assertEqual(out["fill"]["remaining"], 0)

    def test_shortfall_reported_when_profiles_run_out(self):
        store = FakeStore(); store.items = {}
        batch = {"id": "B-test2", "_stop": threading.Event(), "results": [], "orders_done": 0, "units_done": 0}
        with mock.patch.object(bulk_runner, "_item", side_effect=lambda j, i: store.items.get(i)), \
                mock.patch.object(bulk_runner, "_save_job"):
            out = bulk_fill.run_fill_batch(mock.MagicMock(), "flipkart", batch, [1, 2], 10, 10,
                                           lambda a, q, i: {"account": a, "quantity": q}, 5, store.run_batch)
        self.assertEqual(out["status"], "failed")
        self.assertEqual(out["fill"]["remaining"], 4)
        self.assertIn("4 left", out["message"])

    def test_review_stops_everything(self):
        calls = []
        def rb(engine, k, batch, reqs):
            calls.append(reqs[0]["account"]); batch["results"].append({"state": "REQUIRES_REVIEW", "detail": "?"})
            batch["status"] = "requires_review"; return batch
        batch = {"id": "B-t3", "_stop": threading.Event(), "results": []}
        with mock.patch.object(bulk_runner, "_item", return_value={"status": "REQUIRES_REVIEW"}), mock.patch.object(bulk_runner, "_save_job"):
            out = bulk_fill.run_fill_batch(mock.MagicMock(), "amazon", batch, [1, 2, 3], 5, 5,
                                           lambda a, q, i: {"account": a, "quantity": q}, 5, rb)
        self.assertEqual(calls, [1]); self.assertEqual(out["status"], "requires_review")


class TryOneUnitTests(unittest.TestCase):
    def test_profile_tried_at_one_unit_before_switching(self):
        tried = []
        def rb(engine, k, batch, reqs):
            r = reqs[0]; tried.append((r["account"], r["quantity"]))
            ok = r["quantity"] == 1
            items[r["_index"]] = {"status": "REHEARSED" if ok else "FAILED",
                                  "detail": "ok" if ok else "The Reliance Digital account has no saved delivery address"}
            batch["results"].append({"state": items[r["_index"]]["status"], "detail": items[r["_index"]]["detail"]}); return batch
        items = {}
        batch = {"id": "B-t4", "_stop": threading.Event(), "results": [], "rehearsal": True}
        with mock.patch.object(bulk_runner, "_item", side_effect=lambda j, i: items.get(i)), mock.patch.object(bulk_runner, "_save_job"):
            out = bulk_fill.run_fill_batch(mock.MagicMock(), "reliance", batch, [5, 6, 7], 3, 10,
                                           lambda a, q, i: {"account": a, "quantity": q}, 1, rb)
        self.assertEqual(tried, [(5, 3), (5, 1), (6, 2), (6, 1), (7, 1)])  # never more than what is left
        self.assertEqual(out["status"], "rehearsed")


class StartAtWhatWorkedTests(unittest.TestCase):
    def test_next_profile_starts_at_accepted_quantity(self):
        tried, items = [], {}
        def rb(engine, k, batch, reqs):
            r = reqs[0]; tried.append((r["account"], r["quantity"])); ok = r["quantity"] == 1
            items[r["_index"]] = {"status": "REHEARSED" if ok else "FAILED",
                                  "detail": "ok" if ok else f"COD not available for {r['quantity']} units in one order"}
            batch["results"].append({"account": r["account"], "state": items[r["_index"]]["status"]}); return batch
        batch = {"id": "B-t5", "_stop": threading.Event(), "results": [], "rehearsal": True}
        with mock.patch.object(bulk_runner, "_item", side_effect=lambda j, i: items.get(i)), mock.patch.object(bulk_runner, "_save_job"):
            bulk_fill.run_fill_batch(mock.MagicMock(), "jiomart", batch, [3, 4, 5], 6, 3,
                                     lambda a, q, i: {"account": a, "quantity": q}, 2, rb)
        self.assertEqual(tried, [(3, 3), (3, 2), (3, 1), (3, 1), (4, 1), (4, 1), (5, 1), (5, 1)])


class GlitchRetryTests(unittest.TestCase):
    def test_same_profile_retried_once_after_page_redraw(self):
        tried, items, n = [], {}, [0]
        def rb(engine, k, batch, reqs):
            r = reqs[0]; tried.append(r["account"]); n[0] += 1
            ok = n[0] > 1
            items[r["_index"]] = {"status": "REHEARSED" if ok else "FAILED",
                                  "detail": "ok" if ok else "The Amazon page changed while the bot was clicking (the page redrew)."}
            batch["results"].append({"account": r["account"], "state": items[r["_index"]]["status"]}); return batch
        batch = {"id": "B-t6", "_stop": threading.Event(), "results": [], "rehearsal": True}
        with mock.patch.object(bulk_runner, "_item", side_effect=lambda j, i: items.get(i)), mock.patch.object(bulk_runner, "_save_job"):
            out = bulk_fill.run_fill_batch(mock.MagicMock(), "amazon", batch, [7, 8], 1, 1,
                                           lambda a, q, i: {"account": a, "quantity": q}, 1, rb)
        self.assertEqual(tried, [7, 7]); self.assertEqual(out["status"], "rehearsed")


class MethodFallbackTests(unittest.TestCase):
    """15 Dec 2026: Amazon 1-3 said 'Cash on Delivery Unavailable for this payment'; the same profile then tries UPI."""
    def test_profile_tries_next_method_before_switching(self):
        tried, items = [], {}
        def rb(engine, k, batch, reqs):
            r = reqs[0]; tried.append((r["account"], r["method"], r["quantity"]))
            ok = not (r["method"] == "cod" and r["account"] in (1, 2))
            items[r["_index"]] = {"status": "REHEARSED" if ok else "FAILED",
                                  "detail": "ok" if ok else "Cash on Delivery not available (1 unit). Amazon says: 'Unavailable for this payment.'"}
            batch["results"].append({"account": r["account"], "state": items[r["_index"]]["status"]}); return batch
        batch = {"id": "B-t7", "_stop": threading.Event(), "results": [], "rehearsal": True}
        with mock.patch.object(bulk_runner, "_item", side_effect=lambda j, i: items.get(i)), mock.patch.object(bulk_runner, "_save_job"):
            out = bulk_fill.run_fill_batch(mock.MagicMock(), "amazon", batch, [1, 5], 9, 1,
                                           lambda a, q, i, method="": {"account": a, "quantity": q, "method": method}, 1, rb,
                                           methods=["cod", "upi"], start_by_method={"cod": 1, "upi": 8})
        self.assertEqual(tried, [(1, "cod", 1), (1, "upi", 8), (5, "cod", 1)])
        self.assertEqual(out["status"], "rehearsed")


class FillStatusTests(unittest.TestCase):
    def test_status_stays_running_between_orders(self):
        seen, items = [], {}
        def rb(engine, k, batch, reqs):
            batch["status"] = "rehearsed"  # what the inner one-order run leaves behind
            seen.append(bulk_runner.public_view(batch)["status"])  # what the order window would read now
            items[reqs[0]["_index"]] = {"status": "REHEARSED", "detail": "ok"}
            batch["results"].append({"account": reqs[0]["account"], "state": "REHEARSED"}); return batch
        batch = {"id": "B-t8", "_stop": threading.Event(), "results": [], "rehearsal": True}
        with mock.patch.object(bulk_runner, "_item", side_effect=lambda j, i: items.get(i)), \
                mock.patch.object(bulk_runner, "_save_job"), mock.patch.object(bulk_runner, "items", return_value=[]):
            out = bulk_fill.run_fill_batch(mock.MagicMock(), "flipkart", batch, [1, 2], 2, 1,
                                           lambda a, q, i: {"account": a, "quantity": q}, 1, rb)
            self.assertEqual(seen, ["running", "running"])
            self.assertEqual(bulk_runner.public_view(out)["status"], "rehearsed")  # the real status once the fill ends


class StopEndsWholeRunTests(unittest.TestCase):
    """15 Dec 2026: the order window's Stop (/stop) during a fill run must stop the run, not only the current order."""
    def test_stop_sets_batch_stop(self):
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        import tests_support  # noqa: F401  (test token / data dirs)
        from app import app
        import unified_automation as ua
        engine = ua.ENGINES["amazon"]
        ev = threading.Event()
        engine.bulk = {"id": "B-test", "status": "running", "_stop": ev}
        try:
            r = app.test_client().post("/api/automation/amazon/stop",
                                       headers={"X-SaleFox-Token": os.environ["SALEFOX_API_TOKEN"]})
            self.assertEqual(r.status_code, 200, r.get_json())
            self.assertTrue(ev.is_set())  # the whole run stops, not only the current order
        finally:
            engine.bulk = None
            with engine.lock:
                engine.state["status"] = "idle"



class ProbeStore:
    """Per-profile maximum per order; 'named' = the store says the number (JioMart / Flipkart cart style)."""
    def __init__(self, maxes, named=True, cancel_on=None, refuse_profile=()):
        self.maxes, self.named, self.cancel_on, self.refuse_profile = maxes, named, cancel_on, refuse_profile
        self.attempts, self.orders, self.items = [], [], {}
    def run_batch(self, engine, brand_key, batch, reqs):
        req = reqs[0]; a, q, i = req["account"], req["quantity"], req["_index"]
        self.attempts.append((a, q))
        if self.cancel_on == a:
            state, detail = "CANCELLED", ""
        elif a in self.refuse_profile:
            state, detail = "FAILED", "Profile is not signed in."
        elif q > self.maxes.get(a, 10):
            state = "FAILED"
            detail = (f"Flipkart kept the quantity at {self.maxes[a]}, not {q}." if self.named
                      else f"Cash on Delivery not available for {q} units in one order.")
        else:
            state, detail = "CONFIRMED", "ok"
            self.orders.append((a, q))
        batch["results"].append({"index": i, "account": a, "quantity": q, "state": state, "detail": detail})
        self.items[i] = {"status": state, "detail": detail}
        return batch


def run_probe(store, profiles, total, starts=None, probe_max=10):
    batch = {"id": "B-probe", "_stop": threading.Event(), "results": [], "orders_done": 0, "units_done": 0}
    with mock.patch.object(bulk_runner, "_item", side_effect=lambda j, i: store.items.get(i)), \
            mock.patch.object(bulk_runner, "_save_job"):
        return bulk_fill.run_fill_batch(mock.MagicMock(), "flipkart", batch, profiles, total, 3,
                                        lambda a, q, i, method="": {"account": a, "quantity": q}, 1, store.run_batch,
                                        methods=["cod"], start_by_method={"cod": 3}, second_by_method=starts or {},
                                        tries_per_profile=2, probe_max=probe_max)


class OneBoxBuyTests(unittest.TestCase):
    """15 Dec 2026 (owner after the demo): check each profile's maximum (at most 2 tries), one order per profile."""
    def test_owner_example_5_then_2_then_rest(self):
        store = ProbeStore({1: 5, 2: 2, 3: 10})
        out = run_probe(store, [1, 2, 3], 10)
        self.assertEqual(out["status"], "completed", out["message"])
        self.assertEqual(store.orders, [(1, 5), (2, 2), (3, 3)])
        self.assertEqual(store.attempts, [(1, 10), (1, 5), (2, 5), (2, 2), (3, 3)])

    def test_at_most_two_tries_then_next_profile(self):
        store = ProbeStore({1: 1, 2: 10}, named=False)
        out = run_probe(store, [1, 2], 6, starts={"cod": 4})
        self.assertEqual([x for x in store.attempts if x[0] == 1], [(1, 6), (1, 4)])  # 2 tries, then profile 2
        self.assertEqual(store.orders, [(2, 6)])
        self.assertEqual(out["status"], "completed")

    def test_one_order_per_profile_even_with_units_left(self):
        store = ProbeStore({1: 3, 2: 3})
        out = run_probe(store, [1, 2], 10)
        self.assertEqual(store.orders, [(1, 3), (2, 3)])  # never a second order on the same profile
        self.assertEqual(out["status"], "failed")
        self.assertIn("4 left", out["message"])

    def test_learned_limit_used_for_second_try(self):
        """try 2 = units fitting the highest total the store ACCEPTED (16 Dec: Flipkart COD 4 x ₹14,935 accepted)."""
        store = ProbeStore({1: 3}, named=False)  # Flipkart COD: refuses 10 without naming a number
        run_probe(store, [1], 3 + 7, starts={"cod": 3})
        self.assertEqual(store.attempts[:2], [(1, 10), (1, 3)])
        self.assertEqual(store.orders, [(1, 3)])

    def test_no_approval_ends_the_run(self):
        store = ProbeStore({1: 10, 2: 10}, cancel_on=1)
        out = run_probe(store, [1, 2], 5)
        self.assertEqual(out["status"], "stopped")
        self.assertIn("not approved", out["message"])
        self.assertEqual({a for a, _ in store.attempts}, {1})  # profile 2 never tried

    def test_profile_refusal_gets_one_unit_try_then_next(self):
        store = ProbeStore({2: 10}, refuse_profile=(1,))
        out = run_probe(store, [1, 2], 2)
        # 19 Dec 2026: a signed-out profile goes straight to the next one (fewer units cannot fix a sign-in)
        self.assertEqual([x for x in store.attempts if x[0] == 1], [(1, 2)])
        self.assertEqual(store.orders, [(2, 2)])
        self.assertEqual(out["status"], "completed")



@unittest.skipIf(os.environ.get("SKIP_BROWSER_TESTS"), "browser tests disabled")
class AmazonCartLimitTests(unittest.TestCase):
    """15 Dec 2026 demo: Amazon's '+' stops at the item's limit; the error must name that number (try 2 orders it)."""
    PAGE = ("<div id=sc-active-cart><div data-asin=B0TEST><span data-a-selector=value id=v>1</span>"
            "<button aria-label='Increase quantity by one' id=p onclick=\"const v=document.getElementById('v');"
            "const n=parseInt(v.innerText)+1; v.innerText=n; if(n>=3) this.disabled=true;\">+</button></div></div>")

    def test_limit_named(self):
        from selenium import webdriver
        import bulk_quantity
        o = webdriver.ChromeOptions(); o.add_argument("--headless=new"); d = webdriver.Chrome(options=o)
        try:
            d.get("data:text/html," + self.PAGE)
            with mock.patch.object(bulk_quantity.time, "sleep"):
                with self.assertRaises(bulk_quantity.BulkQuantityError) as ctx:
                    bulk_quantity._amazon_cart_quantity(d, 5)
            self.assertIn("kept the quantity at 3", str(ctx.exception))
            self.assertEqual(bulk_fill.next_quantity(str(ctx.exception), 5), 3)
            d.get("data:text/html," + self.PAGE)
            with mock.patch.object(bulk_quantity.time, "sleep"):
                self.assertEqual(bulk_quantity._amazon_cart_quantity(d, 3), 3)  # within the limit: set and verified
        finally:
            d.quit()



class OkMaxAnyTests(unittest.TestCase):
    """16 Dec 2026: try 2 uses the HIGHEST total a store accepted on any profile (not the lowest refusal)."""
    def test_highest_accepted_total(self):
        import store_answers
        with tempfile.TemporaryDirectory() as d, mock.patch.object(store_answers, "_path", lambda: Path(d) / "a.json"):
            store_answers.record("flipkart", 2, "cod", 3, 48661, True)
            store_answers.record("flipkart", 4, "cod", 4, 53140, False)
            store_answers.record("flipkart", 3, "cod", 4, 60425, True)
            store_answers.record("flipkart", 3, "upi", 8, 97024, True)
            self.assertEqual(store_answers.ok_max_any("flipkart", "cod"), 60425)
            self.assertIsNone(store_answers.ok_max_any("amazon", "cod"))
            self.assertEqual(int(60425 // 14935), 4)  # -> try 2 orders 4 phones



class GstSkipTests(unittest.TestCase):
    """16 Dec 2026 (owner): a profile that cannot take the chosen GSTIN is skipped - no second try, no order without GST."""
    def test_gst_refusal_skips_profile(self):
        store = ProbeStore({2: 10})
        orig = store.run_batch
        def rb(engine, k, batch, reqs):
            if reqs[0]["account"] == 1:
                i = reqs[0]["_index"]
                d = "Flipkart's GST invoice form (GSTIN / business name) was not found. Stopped before payment."
                store.attempts.append((1, reqs[0]["quantity"]))
                batch["results"].append({"index": i, "account": 1, "quantity": reqs[0]["quantity"], "state": "FAILED", "detail": d})
                store.items[i] = {"status": "FAILED", "detail": d}
                return batch
            return orig(engine, k, batch, reqs)
        store.run_batch = rb
        out = run_probe(store, [1, 2], 4)
        self.assertEqual([x for x in store.attempts if x[0] == 1], [(1, 4)])  # one try only on profile 1
        self.assertEqual(store.orders, [(2, 4)])
        self.assertIn("Skipped for the GST invoice: profile(s) 1", out["message"])

    def test_gst_messages_of_all_stores_match(self):
        for msg in ("JioMart shows no 'Add GSTIN' option on this cart. Nothing was ordered.",
                    "Reliance Digital offers no GST invoice for this product (no 'Get GST Invoice' option at checkout).",
                    "GST invoice requested (07AAACT0000A1ZH) but it is not selected on this Amazon checkout.",
                    "Flipkart did not show GSTIN 07AAACT0000A1ZH on the order after saving."):
            self.assertTrue(bulk_fill.GST_REFUSAL.search(msg), msg)
        self.assertFalse(bulk_fill.GST_REFUSAL.search("Cash on Delivery not available (profile 3, 9 units)"))

    def test_cart_add_glitch_retried_once(self):
        self.assertTrue(bulk_runner.RECOVERABLE.search(
            "The Flipkart cart must hold only this product before a cart order (0 other item(s) left, 0 of this product). "
            "Nothing was ordered."))



class UnavailableSkipsTests(unittest.TestCase):
    """16 Dec 2026 (QA, JioMart A06 'Currently unavailable', Croma 'out of stock for the delivery location')."""
    def test_unavailable_goes_to_next_profile_without_second_try(self):
        store = ProbeStore({2: 10})
        orig = store.run_batch
        def rb(engine, k, batch, reqs):
            if reqs[0]["account"] == 1:
                i = reqs[0]["_index"]; d = "JioMart says this item is 'Currently unavailable' for this account's delivery location."
                store.attempts.append((1, reqs[0]["quantity"]))
                batch["results"].append({"index": i, "account": 1, "quantity": reqs[0]["quantity"], "state": "FAILED", "detail": d})
                store.items[i] = {"status": "FAILED", "detail": d}
                return batch
            return orig(engine, k, batch, reqs)
        store.run_batch = rb
        out = run_probe(store, [1, 2], 3)
        self.assertEqual([x for x in store.attempts if x[0] == 1], [(1, 3)])  # one try only
        self.assertEqual(store.orders, [(2, 3)])
        self.assertEqual(out["status"], "completed")



class ItemLimitTests(unittest.TestCase):
    """16 Dec 2026 (owner): 'if the store allows only 2, why try 5?' The item's limit named by the store caps the next
    profiles and the next Buy (remembered 24 h); one stricter profile never lowers the others."""
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.env = mock.patch.dict(os.environ, {"SALEFOX_STORE_ANSWERS": os.path.join(self.tmp.name, "answers.json")})
        self.env.start()

    def tearDown(self):
        self.env.stop(); self.tmp.cleanup()

    def run_item(self, store, profiles, total):
        batch = {"id": "B-item", "_stop": threading.Event(), "results": [], "orders_done": 0, "units_done": 0,
                 "product_url": "https://www.flipkart.com/x/p/itm1?pid=ACCTEST1", "product_name": "Cable"}
        with mock.patch.object(bulk_runner, "_item", side_effect=lambda j, i: store.items.get(i)), \
                mock.patch.object(bulk_runner, "_save_job"):
            return bulk_fill.run_fill_batch(mock.MagicMock(), "flipkart", batch, profiles, total, 3,
                                            lambda a, q, i, method="": {"account": a, "quantity": q}, 1, store.run_batch,
                                            methods=["cod"], start_by_method={}, second_by_method={},
                                            tries_per_profile=2, probe_max=10)

    def test_second_profile_starts_at_the_item_limit(self):
        store = ProbeStore({1: 2, 2: 2, 3: 2})
        out = self.run_item(store, [1, 2, 3], 5)
        self.assertEqual(store.attempts, [(1, 5), (1, 2), (2, 2), (3, 1)])  # never 5 again after the store said 2
        self.assertEqual(out["status"], "completed", out["message"])

    def test_next_buy_starts_at_the_remembered_limit(self):
        self.run_item(ProbeStore({1: 2}), [1], 2 + 3)
        store = ProbeStore({4: 2, 5: 2})
        self.run_item(store, [4, 5], 4)
        self.assertEqual(store.attempts, [(4, 2), (5, 2)])  # first try already at 2

    def test_not_settable_means_fewer_than_that(self):
        class S(ProbeStore):
            def run_batch(self, engine, brand_key, batch, reqs):
                req = reqs[0]
                if req["quantity"] > 3:
                    a, q, i = req["account"], req["quantity"], req["_index"]
                    self.attempts.append((a, q))
                    d = f"Flipkart did not expose a quantity control that could be set and verified at {q}."
                    batch["results"].append({"index": i, "account": a, "quantity": q, "state": "FAILED", "detail": d})
                    self.items[i] = {"status": "FAILED", "detail": d}
                    return batch
                return super().run_batch(engine, brand_key, batch, reqs)
        store = S({1: 3, 2: 3})
        self.run_item(store, [1, 2], 6)
        self.assertEqual(store.attempts[0], (1, 6))
        self.assertEqual(store.attempts[1], (1, 5))  # 'not settable at 6' -> at most 5
        self.assertNotIn((2, 6), store.attempts)

    def test_stricter_profile_does_not_lower_others(self):
        store = ProbeStore({1: 3, 2: 2, 3: 3})
        self.run_item(store, [1, 2, 3], 8)
        self.assertIn((3, 3), store.attempts)  # profile 2's limit of 2 did not cap profile 3


class CardNotSavedSkipsTests(unittest.TestCase):
    """16 Dec 2026 (live, client): 'card ending in 1111 is not saved' is not a quantity problem: no second try."""
    def test_no_second_try_on_card_refusal(self):
        class S(ProbeStore):
            def run_batch(self, engine, brand_key, batch, reqs):
                req = reqs[0]; a, q, i = req["account"], req["quantity"], req["_index"]
                self.attempts.append((a, q))
                d = f"The card ending in 1111 is not saved on this Flipkart account (profile {a}), and the app cannot type it in."
                batch["results"].append({"index": i, "account": a, "quantity": q, "state": "FAILED", "detail": d})
                self.items[i] = {"status": "FAILED", "detail": d}
                return batch
        store = S({})
        run_probe(store, [1, 2], 3)
        self.assertEqual(store.attempts, [(1, 3), (2, 3)])


class OutOfStockEndsRunTests(unittest.TestCase):
    """16 Dec 2026 (live): 'this variant is out of stock' on 2 profiles in a row ends the run (not 35 profiles)."""
    def test_two_in_a_row(self):
        class S(ProbeStore):
            def run_batch(self, engine, brand_key, batch, reqs):
                req = reqs[0]; a, q, i = req["account"], req["quantity"], req["_index"]
                self.attempts.append((a, q))
                dt = "Flipkart checkout did not open: this variant is out of stock. Nothing was ordered."
                batch["results"].append({"index": i, "account": a, "quantity": q, "state": "FAILED", "detail": dt})
                self.items[i] = {"status": "FAILED", "detail": dt}
                return batch
        store = S({})
        out = run_probe(store, [1, 2, 3, 4, 5], 3)
        self.assertEqual([a for a, _ in store.attempts], [1, 2])
        self.assertIn("2 profiles in a row", out["message"])




class NotDeliverableEndsRunTests(unittest.TestCase):
    """19 Dec 2026 (live, Flipkart T4 Lite): 'not deliverable' on 3 profiles in a row ends the run (it had tried ~170)."""
    def test_three_in_a_row(self):
        class S(ProbeStore):
            def run_batch(self, engine, brand_key, batch, reqs):
                req = reqs[0]; a, q, i = req["account"], req["quantity"], req["_index"]
                self.attempts.append((a, q))
                dt = ("Flipkart checkout did not open: the product is not deliverable to this account's saved address. "
                      "Nothing was ordered.")
                batch["results"].append({"index": i, "account": a, "quantity": q, "state": "FAILED", "detail": dt})
                self.items[i] = {"status": "FAILED", "detail": dt}
                return batch
        store = S({})
        out = run_probe(store, [1, 2, 3, 4, 5, 6], 1)
        self.assertEqual([a for a, _ in store.attempts], [1, 2, 3])
        self.assertIn("3 profiles in a row", out["message"])


class ProfilesCountedInSummaryTests(unittest.TestCase):
    """Bug #59 (17 Dec 2026 04:27): profile 1 refused, profile 2 ordered -> the summary must say 1 profile, not 2."""
    def test_only_ordering_profiles_are_counted(self):
        class S(ProbeStore):
            def run_batch(self, engine, brand_key, batch, reqs):
                req = reqs[0]; a, q, i = req["account"], req["quantity"], req["_index"]
                self.attempts.append((a, q))
                if a == 1:
                    dt = "Cash on Delivery needs an online advance on this profile (profile 1). Nothing was ordered."
                    batch["results"].append({"index": i, "account": a, "quantity": q, "state": "FAILED", "detail": dt})
                    self.items[i] = {"status": "FAILED", "detail": dt}
                else:
                    batch["results"].append({"index": i, "account": a, "quantity": q, "state": "CONFIRMED", "detail": "Order ID: OD1", "order_id": "OD1"})
                    self.items[i] = {"status": "CONFIRMED", "detail": "Order ID: OD1", "order_id": "OD1"}
                return batch
        store = S({})
        out = run_probe(store, [1, 2], 1)
        self.assertEqual(out["status"], "completed")
        self.assertIn("on 1 profile(s)", out["message"])


class CardRefusedTwiceEndsRunTests(unittest.TestCase):
    """17 Dec 2026 05:11: 'Amazon did not add the card' on profiles 1 and 2 → the run must stop, not try profile 3."""
    def test_two_in_a_row(self):
        class S(ProbeStore):
            def run_batch(self, engine, brand_key, batch, reqs):
                req = reqs[0]; a, q, i = req["account"], req["quantity"], req["_index"]
                self.attempts.append((a, q))
                dt = "Amazon did not add the card ending in 1111: the add-card popup stayed open after Continue. Nothing was ordered."
                batch["results"].append({"index": i, "account": a, "quantity": q, "state": "FAILED", "detail": dt})
                self.items[i] = {"status": "FAILED", "detail": dt}
                return batch
        store = S({})
        out = run_probe(store, [1, 2, 3, 4], 1)
        self.assertEqual([a for a, _ in store.attempts], [1, 2])
        self.assertIn("2 profiles in a row", out["message"])


class RelianceMissingAddressTests(unittest.TestCase):
    """17 Dec 2026 05:29: the chosen address missing on a Reliance profile is an address-step failure → next profile."""
    def test_message_is_an_address_step_failure(self):
        import bulk_fill
        msg = ("Reliance Digital's order review does not show the chosen address 'Testapuri office' (110001) on this profile: "
               "it is delivering to 'Testraj samplewal other Ab-123/456'. Nothing was ordered; add the address to this Reliance account or choose another profile.")
        self.assertTrue(bulk_fill.ADDRESS_STEP.search(msg))

class StoreNotAnsweringEndsRunTests(unittest.TestCase):
    """17 Dec 2026 01:00 (JioMart): the cart page never loaded on profiles 1-3; the run must stop after 2, with the
    store named as the cause, not 'could not be found in the cart' on every profile."""
    def test_two_in_a_row(self):
        class S(ProbeStore):
            def run_batch(self, engine, brand_key, batch, reqs):
                req = reqs[0]; a, q, i = req["account"], req["quantity"], req["_index"]
                self.attempts.append((a, q))
                dt = ("The JioMart cart page did not finish loading (the store's cart is not answering right now). "
                      "Nothing was ordered; try again later.")
                batch["results"].append({"index": i, "account": a, "quantity": q, "state": "FAILED", "detail": dt})
                self.items[i] = {"status": "FAILED", "detail": dt}
                return batch
        store = S({})
        out = run_probe(store, [1, 2, 3, 4, 5], 1)
        self.assertEqual([a for a, _ in store.attempts], [1, 2])
        self.assertIn("2 profiles in a row", out["message"])
        self.assertIn("cart page did not finish loading", out["message"])

class MethodRefusalCarriesOverTests(unittest.TestCase):
    """16 Dec 2026 18:44 (Flow 5, Amazon): no COD at 1 unit on profiles 5 and 1 in a row -> the run ends with a clear
    message instead of probing every remaining profile (each profile is still probed from the full number first)."""
    def test_cap_carries_and_two_refusals_at_one_end_the_run(self):
        class S(ProbeStore):
            def run_batch(self, engine, brand_key, batch, reqs):
                req = reqs[0]; a, q, i = req["account"], req["quantity"], req["_index"]
                self.attempts.append((a, q))
                dt = ("COD not available: Amazon did not offer Cash on Delivery on this checkout (2 units in one order; "
                      "try fewer units per order). Nothing was ordered." if q > 1 else
                      "Cash on Delivery not available (profile %d, 1 unit). Amazon says: “Unavailable for this payment.” "
                      "Nothing was ordered; try another profile." % a)
                batch["results"].append({"index": i, "account": a, "quantity": q, "state": "FAILED", "detail": dt})
                self.items[i] = {"status": "FAILED", "detail": dt}
                return batch
        store = S({})
        out = run_probe(store, [5, 1, 2, 7], 2)
        self.assertEqual(store.attempts, [(5, 2), (5, 1), (1, 2), (1, 1)])  # each profile probed from 2 (owner rule); run ends after 2 refusals at 1
        self.assertEqual(out["status"], "failed")
        self.assertIn("refused at 1 unit on 2 profiles", out["message"])


class AddressStepSkipsProfileTests(unittest.TestCase):
    """16 Dec 2026 19:07 (Flow 5b, Amazon profile 1): an address-step failure at 2 units was treated as a quantity refusal
    and retried with 1 unit on the same profile. It is not about quantity: skip to the next profile."""
    def test_address_failure_goes_to_next_profile_without_dropping_quantity(self):
        class S(ProbeStore):
            def run_batch(self, engine, brand_key, batch, reqs):
                req = reqs[0]; a, q, i = req["account"], req["quantity"], req["_index"]
                self.attempts.append((a, q))
                if a == 1:
                    dt = "Amazon showed no 'Add a new delivery address'. Nothing was ordered."
                    batch["results"].append({"index": i, "account": a, "quantity": q, "state": "FAILED", "detail": dt})
                    self.items[i] = {"status": "FAILED", "detail": dt}
                else:
                    batch["results"].append({"index": i, "account": a, "quantity": q, "state": "CONFIRMED", "detail": "ok"})
                    self.items[i] = {"status": "CONFIRMED", "detail": "ok"}
                return batch
        store = S({})
        out = run_probe(store, [1, 2], 2)
        self.assertEqual(store.attempts, [(1, 2), (2, 2)])  # no "trying 1" on profile 1
        self.assertEqual(out["status"], "completed")


class CardPageStepNextProfileTests(unittest.TestCase):
    """17 Dec 2026 22:11-22:27 live (client, Amazon card): 'Use this payment method stayed unavailable' / 'add-card popup
    did not open' made the run retry the same profile with 1 unit instead of 3. A page step is not a quantity problem."""
    def _store(self, fail_profiles, detail):
        class S(ProbeStore):
            def run_batch(self, engine, brand_key, batch, reqs):
                req = reqs[0]; a = req["account"]
                if a in fail_profiles:
                    q, i = req["quantity"], req["_index"]
                    self.attempts.append((a, q))
                    batch["results"].append({"index": i, "account": a, "quantity": q, "state": "FAILED", "detail": detail})
                    self.items[i] = {"status": "FAILED", "detail": detail}
                    return batch
                return super().run_batch(engine, brand_key, batch, reqs)
        return S({1: 3, 2: 3, 3: 3, 4: 3})

    def test_next_profile_with_the_same_units(self):
        store = self._store({1}, "Use this payment method stayed unavailable for the saved card.")
        run_probe(store, [1, 2], 3)
        self.assertEqual(store.attempts[0], (1, 3))
        self.assertNotIn((1, 1), store.attempts)   # no 1-unit split on the same profile
        self.assertEqual(store.attempts[1], (2, 3))

    def test_three_profiles_in_a_row_stop_the_run(self):
        store = self._store({1, 2, 3, 4}, "The add-card popup did not open (pressed 'Add a new credit or debit card' 3 times). Nothing was paid.")
        out = run_probe(store, [1, 2, 3, 4], 3)
        # 'did not open ... Nothing was paid' = a page glitch: one free retry with the SAME units, then the next profile
        self.assertEqual(store.attempts, [(1, 3), (1, 3), (2, 3), (2, 3), (3, 3), (3, 3)])
        self.assertEqual(out["status"], "failed")
        self.assertIn("card step failed on 3 profiles", out["message"])


class CromaPincodeRefusalTests(unittest.TestCase):
    def test_not_available_for_delivery_is_unavailable_not_a_payment_refusal(self):
        # 18 Dec 2026 22:44 Phase 1: Croma's pincode refusal was reported as "CARDS was refused"
        import bulk_fill
        m = ("Croma says 'vivo T4 Lite 5G (4GB RAM, 64GB, Prism Blue)' is not available for delivery to PIN 110001: "
             "'Not Available for your pincode'. Nothing was ordered and nothing was added to the cart.")
        self.assertTrue(bulk_fill.UNAVAILABLE.search(m))

    def test_pincode_refusal_on_2_profiles_stops_with_address_advice(self):
        import bulk_fill
        m = ("Croma says 'vivo T4 Lite 5G' is not available for delivery to PIN 110001: 'Not Available for your pincode'. "
             "Nothing was ordered and nothing was added to the cart.")
        self.assertTrue(bulk_fill.NOT_AT_PIN.search(m))
        self.assertFalse(bulk_fill.OUT_OF_STOCK.search(m))

    def test_flipkart_account_address_refusal_does_not_stop_the_run(self):
        # 23:11 live: Flipkart judges the item against each ACCOUNT's default address (differs per profile)
        import bulk_fill
        m = ("Flipkart checkout did not open: the product is not deliverable to this account's saved address. Nothing was "
             "ordered. Pick a deliverable product/colour or change the account's address.")
        self.assertTrue(bulk_fill.UNAVAILABLE.search(m))   # next profile
        self.assertFalse(bulk_fill.NOT_AT_PIN.search(m))   # but never 'stop the run'


class SignedOutIsNotACardRefusalTests(unittest.TestCase):
    def test_croma_signed_out_message_is_signed_out(self):
        import bulk_fill
        m = ("Croma did not show its OTP screen after the login ID was entered. Nothing was ordered; log in once in the "
             "window (Launch), then start again.")
        self.assertTrue(bulk_fill.SIGNED_OUT.search(m))
        src = Path(bulk_fill.__file__).read_text()
        self.assertLess(src.index("if SIGNED_OUT.search(detail):"), src.index("if METHOD_REFUSAL.search(detail) and not GST_REFUSAL"))


if __name__ == "__main__":
    unittest.main()
