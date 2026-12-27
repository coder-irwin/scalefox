"""16 Dec 2026 (Amazon profile 5, Galaxy M06): after Cash on Delivery was chosen, Amazon redrew the checkout and the
'Place your order' button went stale on 2 of 3 attempts ("page changed while the bot was clicking"). The click loop
must look for the button again instead of failing the order. Nothing is contacted."""
import sys, unittest
from pathlib import Path
from threading import Lock
from unittest import mock
sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent / "automation"))
import tests_support  # noqa: F401,E402


class _Body:
    text = "Order placed, thank you"


class _Driver:
    current_url = "https://www.amazon.in/gp/buy/thankyou/handlers/display.html"

    def execute_script(self, js, *a):
        return False

    def find_element(self, *a):
        return _Body()

    def find_elements(self, *a):
        return []


class _Engine:
    def __init__(self):
        self.lock = Lock(); self.state = {}; self.logs = []; self.finished = None

    def log(self, msg, level="INFO"):
        self.logs.append((level, msg))

    def finish_flow(self, **kw):
        self.finished = kw


class StaleRetryTests(unittest.TestCase):
    def test_place_your_order_is_looked_for_again_after_a_stale_click(self):
        from selenium.common.exceptions import StaleElementReferenceException
        from payment_systems.amazon_payment import AmazonPaymentSystem
        ps = AmazonPaymentSystem()
        calls = {"place": 0}

        def click_label(driver, label):
            if label in ("place your order", "place order"):
                calls["place"] += 1
                if calls["place"] == 1:
                    raise StaleElementReferenceException("stale element reference: stale element not found in the current frame")
                return True
            return True  # choosing COD / use this payment method

        engine = _Engine()
        # 27 Dec 2026 (review fix R1-5, fixer FB): Place your order now needs Cash on Delivery to read back as the
        # selected option; this fake page has no DOM, so its read-back says COD is selected (as on the live page)
        with mock.patch.object(ps, "_click_label", side_effect=click_label), \
                mock.patch.object(ps, "_cod_state", return_value="cod"), \
                mock.patch.object(ps, "_decline_prime_upsell", return_value=None), \
                mock.patch.object(ps, "watch_order_confirmation", return_value=(True, None)), \
                mock.patch.object(ps, "_latest_order_id", return_value="404-0000000-0000001"), \
                mock.patch("payment_systems.amazon_payment.time.sleep"):
            self.assertTrue(ps._pay_cod(_Driver(), engine, "Samsung Galaxy M06 5G"))
        self.assertGreaterEqual(calls["place"], 2)
        self.assertTrue(engine.finished["success"])
        self.assertIn("404-0000000-0000001", engine.finished["reason"])
        self.assertTrue(any("redrew" in m for _, m in engine.logs))


if __name__ == "__main__":
    unittest.main()
