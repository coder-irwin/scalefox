"""18 Dec 2026 (client: 'orders in sets', CLIENT_FLOWS #3/#7/#21/#5): split at the FIRST quantity refusal when the store
names its per-order limit, step down as before when it does not, honour the chosen units per order (sets / one by one),
the plan line shown before Buy, and the card-balance warning. Fake store only; nothing is opened."""
import json, os, sys, tempfile, threading, unittest
from pathlib import Path
from unittest import mock
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE / "automation"))
sys.path.insert(0, str(HERE))
import tests_support  # noqa: F401,E402
import bulk_fill  # noqa: E402
import bulk_runner  # noqa: E402
import store_answers  # noqa: E402

AMAZON_LIMIT = ("Amazon's 'Make updates to your items' page says: 'Sorry, you've reached the purchase limit for this item. "
                "We have changed the quantity to the maximum allowable'. Amazon allows at most {n} per order. Nothing was ordered.")
FLIPKART_UNSET = "Flipkart did not expose a quantity control that could be set and verified at {q}. Checkout was stopped before payment."


class LocalTmp:
    """Temp folders inside the project's data/ (never /tmp)."""
    def setUp(self):
        (HERE / "data").mkdir(exist_ok=True)  # data/ is git-ignored: missing in a fresh checkout (CI)
        self.tmp = tempfile.TemporaryDirectory(dir=HERE / "data", prefix="_test_sets_")
        self.env = mock.patch.dict(os.environ, {"SALEFOX_STORE_ANSWERS": os.path.join(self.tmp.name, "answers.json"),
                                                "SALEFOX_PROFILE_BLOCKS": os.path.join(self.tmp.name, "blocks.json")})
        self.env.start()

    def tearDown(self):
        self.env.stop()
        self.tmp.cleanup()


class Store:
    """Each profile accepts up to `limit` units per order; above it the store says `words` (format with n=limit, q=asked)."""
    def __init__(self, limit, words):
        self.limit, self.words, self.attempts, self.orders, self.items = limit, words, [], [], {}

    def run_batch(self, engine, brand_key, batch, reqs):
        r = reqs[0]
        a, q, i = r["account"], r["quantity"], r["_index"]
        self.attempts.append((a, q))
        if q > self.limit:
            state, detail = "FAILED", self.words.format(n=self.limit, q=q)
        else:
            state, detail = "CONFIRMED", "ok"
            self.orders.append((a, q))
        batch["results"].append({"index": i, "account": a, "quantity": q, "state": state, "detail": detail})
        self.items[i] = {"status": state, "detail": detail}
        return batch


def run_probe(store, profiles, total, units_per_order=None, brand="amazon"):
    batch = {"id": "B-sets", "_stop": threading.Event(), "results": [], "orders_done": 0, "units_done": 0,
             "product_url": "https://www.amazon.in/dp/B0SETS0001", "product_name": "iPhone 17 512 GB"}
    if units_per_order:
        batch["units_per_order"] = units_per_order
    with mock.patch.object(bulk_runner, "_item", side_effect=lambda j, i: store.items.get(i)), \
            mock.patch.object(bulk_runner, "_save_job"):
        out = bulk_fill.run_fill_batch(mock.MagicMock(), brand, batch, profiles, total, 10,
                                       lambda a, q, i, method="": {"account": a, "quantity": q}, 1, store.run_batch,
                                       methods=["cards"], start_by_method={}, second_by_method={},
                                       tries_per_profile=2, probe_max=10)
    return out


class NamedLimitParsingTests(unittest.TestCase):
    def test_named_limits(self):
        self.assertEqual(bulk_fill.named_item_limit(AMAZON_LIMIT.format(n=1), 2), 1)
        self.assertEqual(bulk_fill.named_item_limit("Flipkart kept the quantity at 2, not 3 (store limit for this item?).", 3), 2)
        self.assertEqual(bulk_fill.named_item_limit("Maximum 2 units per order", 5), 2)
        self.assertEqual(bulk_fill.named_item_limit("JioMart allows only 3 of this item per order", 5), 3)

    def test_not_a_named_limit(self):
        self.assertIsNone(bulk_fill.named_item_limit(FLIPKART_UNSET.format(q=3), 3))  # no number named: step down
        self.assertIsNone(bulk_fill.named_item_limit("Only 3 left in stock", 5))  # stock, not a per-order limit
        self.assertIsNone(bulk_fill.named_item_limit("Amazon allows at most 5 per order", 5))  # not below the ask
        self.assertIsNone(bulk_fill.named_item_limit("COD not available for 3 units in one order", 3))

    def test_split(self):
        self.assertEqual(bulk_fill.split_units(5, 2), [2, 2, 1])
        self.assertEqual(bulk_fill.split_units(20, 5), [5, 5, 5, 5])
        self.assertEqual(bulk_fill.describe_split(5, 2), "3 orders (2+2+1)")
        self.assertEqual(bulk_fill.describe_split(2, 5), "1 order of 2")
        self.assertEqual(bulk_fill.describe_split(19, 2), "10 orders (9 x 2 + 1 x 1)")


class SplitAtFirstRefusalTests(LocalTmp, unittest.TestCase):
    def test_named_limit_splits_at_once_and_is_learned(self):
        """Amazon 18 Dec 12:35 (2 x iPhone 17 -> 'purchase limit'): 5 asked, store allows 2 -> 2+2+1, one refusal only."""
        store = Store(2, AMAZON_LIMIT)
        out = run_probe(store, [1, 2, 3], 5, units_per_order=5)
        self.assertEqual(out["status"], "completed", out["message"])
        self.assertEqual(store.attempts, [(1, 5), (1, 2), (2, 2), (3, 1)])  # was (2, 5) again before this build
        self.assertEqual(store.orders, [(1, 2), (2, 2), (3, 1)])
        self.assertTrue(any("3 orders (2+2+1)" in line for line in out["fill"]["log"]), out["fill"]["log"])
        self.assertEqual(store_answers.item_limit("amazon", "https://www.amazon.in/dp/B0SETS0001", ""), 2)

    def test_learned_limit_starts_the_next_buy_at_it(self):
        run_probe(Store(2, AMAZON_LIMIT), [1], 2 + 3, units_per_order=5)
        store = Store(2, AMAZON_LIMIT)
        run_probe(store, [4, 5], 4, units_per_order=5)
        self.assertEqual(store.attempts, [(4, 2), (5, 2)])  # no refusal at all on the next Buy

    def test_unnamed_refusal_steps_down_as_before(self):
        """Flipkart 18 Dec 12:25-12:31 ('not settable at 3', then at 2): no number named -> 3, 2, then 1 per order."""
        store = Store(1, FLIPKART_UNSET)
        out = run_probe(store, [1, 2, 3, 4], 3, units_per_order=10, brand="flipkart")
        self.assertEqual(store.attempts, [(1, 3), (1, 2), (2, 1), (3, 1), (4, 1)])
        self.assertEqual(out["status"], "completed", out["message"])

    def test_unnamed_amazon_limit_learned_after_two_profiles(self):
        """18 Dec 22:50 Phase 1 (Amazon, Vivo T4 Lite): 'maximum allowable' names no number; 5 and 2 refused on profile 1
        and again on profile 2 -> from profile 3 on, 1 per order (this run only, never saved)."""
        words = ("Amazon's 'Make updates to your items' page says: 'Sorry, you've reached the purchase limit for this item. "
                 "We have changed the quantity to the maximum allowable.'. Nothing was ordered.")
        store = Store(1, words)
        out = run_probe(store, [1, 2, 3, 4, 5], 5, units_per_order=5)
        self.assertEqual(store.attempts[:4], [(1, 5), (1, 2), (2, 5), (2, 2)])  # each profile still probed from 5 (owner rule)
        later = [q for p, q in store.attempts if p >= 3]
        self.assertTrue(later and all(q == 1 for q in later), store.attempts)
        self.assertTrue(any("orders at most 1 per order" in line for line in out["fill"]["log"]), out["fill"]["log"])
        self.assertIsNone(store_answers.item_limit("amazon", "https://www.amazon.in/dp/B0SETS0001", ""))

    def test_classic_fill_caps_at_the_named_limit(self):
        store = Store(2, AMAZON_LIMIT)
        batch = {"id": "B-fill", "_stop": threading.Event(), "results": [], "orders_done": 0, "units_done": 0,
                 "product_url": "https://www.amazon.in/dp/B0SETS0002", "product_name": "x"}
        with mock.patch.object(bulk_runner, "_item", side_effect=lambda j, i: store.items.get(i)), \
                mock.patch.object(bulk_runner, "_save_job"):
            out = bulk_fill.run_fill_batch(mock.MagicMock(), "amazon", batch, [1, 2], 5, 5,
                                           lambda a, q, i: {"account": a, "quantity": q}, 1, store.run_batch)
        self.assertEqual(store.attempts, [(1, 5), (1, 2), (2, 2)])  # profile 2 starts at the named 2, not 5
        self.assertEqual(out["fill"]["remaining"], 1)
        self.assertTrue(any("3 orders (2+2+1)" in line for line in out["fill"]["log"]), out["fill"]["log"])
        self.assertEqual(store_answers.item_limit("amazon", "https://www.amazon.in/dp/B0SETS0002", ""), 2)


class SetSizeTests(LocalTmp, unittest.TestCase):
    def test_sets_of_five_rotate_profiles(self):
        store = Store(10, "")
        out = run_probe(store, [1, 2, 3, 4], 20, units_per_order=5, brand="flipkart")
        self.assertEqual(store.orders, [(1, 5), (2, 5), (3, 5), (4, 5)])
        self.assertEqual(out["status"], "completed", out["message"])

    def test_one_by_one(self):
        store = Store(10, "")
        run_probe(store, [1, 2, 3], 3, units_per_order=1, brand="flipkart")
        self.assertEqual(store.orders, [(1, 1), (2, 1), (3, 1)])


class PlanTextTests(LocalTmp, unittest.TestCase):
    def test_sets_plan(self):
        p = bulk_fill.sets_plan("flipkart", 20, 5, [1, 2, 3, 4])
        self.assertEqual(p["text"], "20 units = 4 orders x 5 on profiles 1-4")
        self.assertEqual((p["order_count"], p["shortfall"], p["limit_text"]), (4, 0, ""))
        self.assertEqual(bulk_fill.sets_plan("flipkart", 22, 5, [1, 2, 3, 4, 5])["text"],
                         "22 units = 5 orders (4 x 5 + 1 x 2) on profiles 1-5")
        self.assertEqual(bulk_fill.sets_plan("flipkart", 3, 10, [1, 2])["text"], "3 units = 1 order x 3 on profile 1")
        self.assertEqual(bulk_fill.sets_plan("flipkart", 3, 1, [1, 3, 5])["text"], "3 units = 3 orders x 1 on profiles 1, 3, 5")
        self.assertEqual(bulk_fill.sets_plan("croma", 2, 10, [1, 2])["text"],
                         "2 units = 2 orders x 1 on profiles 1, 2 (Croma takes 1 per order)")

    def test_plan_uses_the_learned_limit(self):
        url = "https://www.flipkart.com/x/p/itm1?pid=MOBSETS01"
        store_answers.save_item_limit("flipkart", url, "", 2, "Flipkart kept the quantity at 2, not 5")
        p = bulk_fill.sets_plan("flipkart", 5, 5, [1, 2, 3], url)
        self.assertEqual(p["text"], "5 units = 3 orders (2 x 2 + 1 x 1) on profiles 1-3 (store limit 2 per order)")
        self.assertTrue(p["limit_text"].startswith("Store limit: 2 per order for this item"), p["limit_text"])

    def test_shortfall(self):
        p = bulk_fill.sets_plan("amazon", 20, 5, [1, 2])
        self.assertEqual(p["shortfall"], 10)
        self.assertIn("10 of 20 fit and 10 would be left", p["text"])

    def test_not_a_plan(self):
        self.assertEqual(bulk_fill.sets_plan("amazon", None, 5, [1]), {})
        self.assertEqual(bulk_fill.sets_plan("amazon", 0, 5, [1]), {})


class CardWarningTests(LocalTmp, unittest.TestCase):
    BOUNCE = ("Payment not completed: the bank did not approve it; Flipkart's payment page is back saying 'You have "
              "insufficient balance to complete this payment'. No order was placed.")

    def test_from_orders_rows(self):
        rows = [{"recorded_at": "2026-12-18 12:31:22", "card_last4": "1111", "status_title": "Bank payment not completed",
                 "details": self.BOUNCE},
                {"recorded_at": "2026-12-18 12:48:20", "card_last4": "1111", "details": "Payment not completed: the store says payment failed"},
                {"recorded_at": "2026-12-17 20:00:00", "card_last4": "1111", "details": self.BOUNCE}]
        self.assertEqual(bulk_fill.card_balance_warning("1111", orders=rows, journal_root=self.tmp.name, today="2026-12-18"),
                         "Card ••1111 was refused for insufficient balance at 12:31 today")
        self.assertEqual(bulk_fill.card_balance_warning("2222", orders=rows, journal_root=self.tmp.name, today="2026-12-18"), "")
        self.assertEqual(bulk_fill.card_balance_warning("1111", orders=rows, journal_root=self.tmp.name, today="2026-12-19"), "")
        self.assertEqual(bulk_fill.card_balance_warning("", orders=rows, journal_root=self.tmp.name, today="2026-12-18"), "")

    def test_from_the_journal_latest_time(self):
        day = Path(self.tmp.name) / "2026-12-18"
        day.mkdir()
        (day / "flipkart_123122_p1.jsonl").write_text("\n".join(json.dumps(e) for e in [
            {"t": "12:31:40", "level": "ACTION", "msg": "Card ending in 1111 is not saved on this profile; typing it."},
            {"t": "12:33:01", "level": "WARNING", "msg": self.BOUNCE}]), encoding="utf-8")
        (day / "flipkart_140000_p2.jsonl").write_text(json.dumps(
            {"t": "14:00:00", "level": "WARNING", "msg": self.BOUNCE + " (card 2222)"}), encoding="utf-8")
        rows = [{"recorded_at": "2026-12-18 12:31:22", "card_last4": "1111", "details": self.BOUNCE}]
        self.assertEqual(bulk_fill.card_balance_warning("1111", orders=rows, journal_root=self.tmp.name, today="2026-12-18"),
                         "Card ••1111 was refused for insufficient balance at 12:33 today")
        self.assertEqual(bulk_fill.card_balance_warning("2222", orders=[], journal_root=self.tmp.name, today="2026-12-18"),
                         "Card ••2222 was refused for insufficient balance at 14:00 today")

    def test_real_orders_store_uses_the_update_time(self):
        import order_log
        with mock.patch.dict(os.environ, {"SALEFOX_DB": os.path.join(self.tmp.name, "orders.sqlite3")}):
            today = __import__("time").strftime("%Y-%m-%d")
            row = order_log.append_order({"store": "Flipkart", "account": 1, "card_last4": "1111", "status": "Payment pending",
                                          "recorded_at": f"{today} 00:00:01", "payment_method": "cards"})
            order_log.update_order(row["recorded_at"], "Flipkart", {"status": "Not placed", "details": self.BOUNCE})
            warning = bulk_fill.card_balance_warning("1111", journal_root=self.tmp.name)
        self.assertTrue(warning.startswith("Card ••1111 was refused for insufficient balance at "), warning)
        self.assertNotIn("at 00:00 today", warning)  # the refusal time (the row's update), not the start time

    def test_check_extras(self):
        with mock.patch.object(bulk_fill, "card_balance_warning", return_value="Card ••1111 was refused for insufficient balance at 12:33 today"):
            out = bulk_fill.check_extras("flipkart", {"total_units": 20, "units_per_order": 5, "card_last4": "1111"}, [1, 2, 3, 4])
        self.assertEqual(out["sets_plan"]["text"], "20 units = 4 orders x 5 on profiles 1-4")
        self.assertEqual(out["card_warning"], "Card ••1111 was refused for insufficient balance at 12:33 today")
        with mock.patch.object(bulk_fill, "sets_plan", side_effect=RuntimeError("boom")):
            self.assertNotIn("sets_plan", bulk_fill.check_extras("flipkart", {"total_units": 2}, [1]))  # never raises


if __name__ == "__main__":
    unittest.main()
