"""29 Dec 2026 live finding: Croma's 'Applied Offers' pop-up appeared ~35 s after the payment page opened, covering the
Juspay frame; the old code looked for it only in the first 10 s and then failed 'Juspay did not load'."""
import os, sys, time, unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [HERE, os.path.join(HERE, "automation")]
import tests_support  # noqa: F401,E402
from payment_systems import croma_payment as cp  # noqa: E402

_REAL_SLEEP = time.sleep


class Eng:
    def __init__(self):
        self.logs = []
        self.run_context = {}

    def log(self, msg, level="INFO"):
        self.logs.append((level, msg))


class LatePopupPage:
    """Blank for `blank_s`, then the offers pop-up; the Juspay frame shows only after the pop-up is closed."""

    def __init__(self, blank_s):
        self.t0 = time.monotonic()
        self.blank_s = blank_s
        self.closed = False

    def popup(self):
        return time.monotonic() - self.t0 >= self.blank_s and not self.closed


class LateOffersTests(unittest.TestCase):
    def run_open(self, page, wait):
        sysm = cp.CromaPaymentSystem() if hasattr(cp, "CromaPaymentSystem") else None
        self.assertIsNotNone(sysm)
        eng = Eng()

        def close(driver):
            if page.popup():
                page.closed = True
                return True
            return False

        frame_obj = object()
        with mock.patch.object(cp, "CROMA_JUSPAY_WAIT", wait), \
                mock.patch.object(type(sysm), "_close_offers", lambda self, d: close(d)), \
                mock.patch.object(type(sysm), "_juspay_frame", staticmethod(lambda d: frame_obj if page.closed else None)), \
                mock.patch.object(type(sysm), "_payable_amount", lambda self, d: ""), \
                mock.patch.object(cp.time, "sleep", lambda s: _REAL_SLEEP(min(s, 0.05))):
            driver = mock.MagicMock()
            try:
                sysm._open_juspay(driver, eng)
                return True, eng
            except RuntimeError as e:
                return str(e), eng

    def test_popup_after_the_first_seconds_is_closed_and_frame_found(self):
        ok, eng = self.run_open(LatePopupPage(blank_s=0.6), wait=3.0)
        self.assertIs(ok, True, ok)
        self.assertTrue(any("Closed Croma's 'Additional Offers'" in m for _, m in eng.logs))

    def test_no_frame_still_fails_after_the_wait(self):
        page = LatePopupPage(blank_s=999)
        t = time.monotonic()
        ok, _ = self.run_open(page, wait=0.5)
        self.assertIn("Juspay) did not load", ok)
        self.assertLess(time.monotonic() - t, 5)


if __name__ == "__main__":
    unittest.main()
