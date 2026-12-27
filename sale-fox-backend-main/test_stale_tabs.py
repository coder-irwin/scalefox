"""17 Dec 2026 22:24 live (Amazon profile 1): an old Buy Now checkout tab (another order) sat in the store window.
A new run closes OTHER cart / checkout / payment / bank tabs; search/home tabs and the run's own tab stay."""
import sys, unittest
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent)); sys.path.insert(0, str(Path(__file__).resolve().parent / "automation"))
import tests_support  # noqa: F401,E402


class FakeDriver:
    def __init__(self, tabs, current):
        self.tabs = dict(tabs); self.cur = current
    @property
    def window_handles(self): return list(self.tabs)
    @property
    def current_window_handle(self): return self.cur
    @property
    def current_url(self): return self.tabs[self.cur]
    class _S:
        def __init__(self, d): self.d = d
        def window(self, h):
            if h not in self.d.tabs: raise RuntimeError("no such window")
            self.d.cur = h
    @property
    def switch_to(self): return FakeDriver._S(self)
    def close(self): del self.tabs[self.cur]


class StaleTabTests(unittest.TestCase):
    def _engine(self):
        import unified_automation as ua
        e = ua.get_engine("amazon"); e.logs_seen = []
        e.log = lambda m, level="INFO": e.logs_seen.append(m)
        return e

    def test_old_checkout_and_cart_tabs_closed_others_kept(self):
        d = FakeDriver({"run": "https://www.amazon.in/", "old": "https://www.amazon.in/checkout/p/p-420-3644021/spc?isBuyNow=1",
                        "cart": "https://www.amazon.in/gp/cart/view.html", "search": "https://www.amazon.in/s?k=cable",
                        "orders": "https://www.amazon.in/gp/css/order-history"}, "run")
        e = self._engine(); e.close_stale_tabs(d)
        self.assertEqual(sorted(d.tabs), ["orders", "run", "search"])
        self.assertEqual(d.cur, "run")
        self.assertTrue(any("Closed 2" in m for m in e.logs_seen))

    def test_run_tab_on_checkout_is_never_closed(self):
        d = FakeDriver({"run": "https://www.amazon.in/checkout/p/x/pay"}, "run")
        self._engine().close_stale_tabs(d)
        self.assertEqual(list(d.tabs), ["run"])


if __name__ == "__main__":
    unittest.main()
