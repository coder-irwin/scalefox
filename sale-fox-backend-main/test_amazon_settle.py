"""18 Dec 2026: Amazon's card step after 'Place your order' uses the shared after-Pay classifier (settle_after_pay, as
Flipkart / JioMart / Croma / Reliance) with presses=0 - never press 'Place your order' twice on Amazon (a second press
can create a second order). 'bank' -> bank log + awaiting_bank; 'bounced' -> honest 'Nothing was paid' error with the
store's words; 'unknown' -> Amazon's own _bank_or_decline check. All mocked: nothing is contacted, no browser."""
import inspect, re, sys, unittest
from pathlib import Path
from unittest import mock
sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent / "automation"))
import tests_support  # noqa: F401,E402

CARD = {"number": "4111111111111111", "expiry": "12/30", "cvv": "123", "name": "Test Holder"}


class _Engine:
    def __init__(self):
        self.logs = []; self.finished = None; self.state = {}; self.run_context = {}

    def log(self, msg, level="INFO"):
        self.logs.append((level, msg))

    def raise_if_cancelled(self):
        pass

    def finish_flow(self, **kw):
        self.finished = kw


class AmazonCardSettleTests(unittest.TestCase):
    def run_card(self, settled, fallback=("unknown", ""), page_words="", confirmed=(False, None)):
        from payment_systems.amazon_payment import AmazonPaymentSystem
        mod = sys.modules[AmazonPaymentSystem.__module__]
        ps = AmazonPaymentSystem()
        engine = _Engine()
        driver = mock.MagicMock()
        driver.execute_script.return_value = page_words
        self.settle = mock.MagicMock(return_value=settled)
        self.fallback = mock.MagicMock(return_value=fallback)
        self.watch = mock.MagicMock(return_value=confirmed)
        self.click = mock.MagicMock(return_value=True)
        with mock.patch.object(mod, "get_configured_card", return_value=dict(CARD)), \
                mock.patch.object(mod, "settle_after_pay", self.settle), \
                mock.patch.object(mod.time, "sleep"), \
                mock.patch.object(ps, "_pick_new_delivery_option"), \
                mock.patch.object(ps, "_select_saved_card", return_value=True), \
                mock.patch.object(ps, "_confirm_card_cvv"), \
                mock.patch.object(ps, "_confirm_billing_address"), \
                mock.patch.object(ps, "_label_visible", return_value=False), \
                mock.patch.object(ps, "_click_label", self.click), \
                mock.patch.object(ps, "_pending_order_page", return_value=False), \
                mock.patch.object(ps, "_bank_or_decline", self.fallback), \
                mock.patch.object(ps, "watch_order_confirmation", self.watch):
            self.engine = engine
            return ps._pay_card(driver, engine, "Test product", 0, None)

    def assert_presses_zero(self):
        self.settle.assert_called_once()
        args, kwargs = self.settle.call_args
        self.assertEqual(args[2], "amazon.in")
        self.assertEqual(kwargs.get("presses"), 0)
        self.assertGreater(kwargs.get("seconds"), 0)

    def place_presses(self):
        return [c for c in self.click.call_args_list if c.args[1:] == ("place your order",)]

    def test_bank_logs_the_bank_step_and_awaits_bank(self):
        self.assertTrue(self.run_card("bank"))
        self.assert_presses_zero()
        self.fallback.assert_not_called()
        self.assertTrue(any("bank's verification page is open" in m for _, m in self.engine.logs))
        self.assertEqual(self.watch.call_args.kwargs.get("timeout"), 2)
        self.assertEqual(self.engine.finished["status"], "awaiting_bank")
        self.assertFalse(self.engine.finished["success"])
        self.assertEqual(len(self.place_presses()), 1)  # 'Place your order' pressed once only

    def test_bounced_raises_nothing_was_paid_with_the_stores_words(self):
        with self.assertRaises(RuntimeError) as ctx:
            self.run_card("bounced", page_words="Payment failed")
        self.assert_presses_zero()
        self.fallback.assert_not_called()
        self.watch.assert_not_called()
        msg = str(ctx.exception)
        self.assertIn("Nothing was paid", msg)
        self.assertIn("its page says 'Payment failed'", msg)
        self.assertIn("1111", msg)
        self.assertIsNone(self.engine.finished)
        self.assertEqual(len(self.place_presses()), 1)

    def test_bounced_without_readable_words_still_says_nothing_was_paid(self):
        with self.assertRaises(RuntimeError) as ctx:
            self.run_card("bounced", page_words="")
        self.assert_presses_zero()
        msg = str(ctx.exception)
        self.assertIn("Nothing was paid", msg)
        self.assertNotIn("''", msg)
        self.assertIn("failed / pending note", msg)

    def test_unknown_falls_back_to_amazons_decline_check(self):
        with self.assertRaises(RuntimeError) as ctx:
            self.run_card("unknown", fallback=("declined", "There was a problem with your payment"))
        self.assert_presses_zero()
        self.fallback.assert_called_once()
        self.assertEqual(self.fallback.call_args.kwargs.get("seconds"), 8)
        self.assertIn("its page says 'There was a problem with your payment'", str(ctx.exception))
        self.assertIn("Nothing was paid", str(ctx.exception))
        self.watch.assert_not_called()

    def test_unknown_then_bank_is_the_bank_step(self):
        self.assertTrue(self.run_card("unknown", fallback=("bank", "")))
        self.assert_presses_zero()
        self.fallback.assert_called_once()
        self.assertTrue(any("bank's verification page is open" in m for _, m in self.engine.logs))
        self.assertEqual(self.watch.call_args.kwargs.get("timeout"), 2)
        self.assertEqual(self.engine.finished["status"], "awaiting_bank")

    def test_unknown_twice_leaves_it_to_the_watcher(self):
        self.assertTrue(self.run_card("unknown", fallback=("unknown", "")))
        self.assert_presses_zero()
        self.assertFalse(any("bank's verification page is open" in m for _, m in self.engine.logs))
        self.assertEqual(self.watch.call_args.kwargs.get("timeout"), 12)
        self.assertEqual(self.engine.finished["status"], "awaiting_bank")

    def test_confirmed_order_is_success(self):
        self.assertTrue(self.run_card("unknown", confirmed=(True, "404-0000000-0000001")))
        self.assertTrue(self.engine.finished["success"])
        self.assertIsNone(self.engine.finished["status"])

    def test_every_settle_after_pay_call_in_amazon_uses_presses_zero(self):
        from payment_systems import amazon_payment
        src = inspect.getsource(amazon_payment)
        calls = re.findall(r"settle_after_pay\(([^)]*)\)", src)
        self.assertTrue(calls)
        for args in calls:
            self.assertIn("presses=0", args)


if __name__ == "__main__":
    unittest.main()
