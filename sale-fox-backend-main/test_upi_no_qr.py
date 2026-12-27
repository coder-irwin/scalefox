"""17 Dec 2026 (whole-flow review): after a UPI hand-off with no QR on the store's page, the dashboard said 'scan the
QR' forever. 20 s without a QR (and no 'approve in your UPI app' text) is said plainly, once."""
import sys, threading, time, unittest
from pathlib import Path
from unittest import mock
sys.path.insert(0, str(Path(__file__).resolve().parent)); sys.path.insert(0, str(Path(__file__).resolve().parent / "automation"))
import tests_support  # noqa: F401,E402
import upi_watch  # noqa: E402


class _Engine:
    def __init__(self):
        self.state = {"upi": {"kind": "upi", "state": "waiting"}, "status": "awaiting_upi_qr"}
        self.lock = threading.Lock(); self.logs = []; self.cancel_event = threading.Event()
        self.brand = "Flipkart"; self.run_context = {}; self.driver = None; self.pending_bank_otp = ""
    def log(self, m, level="INFO"): self.logs.append((level, m))


def _run(text, png=None, secs=1.0):
    e = _Engine(); d = mock.MagicMock(); d.window_handles = ["w"]; d.current_window_handle = "w"
    d.current_url = "https://www.flipkart.com/payments?x=1"; e.driver = d
    with mock.patch.object(upi_watch, "POLL_SECONDS", 0.05), mock.patch.object(upi_watch, "NO_QR_WARN_SECONDS", 0.2), \
            mock.patch.object(upi_watch, "page_text", lambda _: text), mock.patch.object(upi_watch, "capture_qr", lambda _: png), \
            mock.patch.object(upi_watch, "_note_order_at_qr", lambda *a, **k: None):
        t = upi_watch.start_watch(e, seconds=30, kind="upi")
        try:
            time.sleep(secs)
        finally:
            upi_watch.stop_watch(e); t.join(3)
    return e


class NoQrTests(unittest.TestCase):
    def test_no_qr_is_said_once(self):
        e = _run("Pay with UPI Select an app")
        warns = [m for lvl, m in e.logs if "No UPI QR" in m]
        self.assertEqual(len(warns), 1)
        self.assertIn("No QR on the store's page", e.state["upi"].get("detail", ""))

    def test_collect_request_is_not_a_missing_qr(self):
        e = _run("A payment request has been sent. Open your UPI app to approve the request")
        self.assertFalse([m for lvl, m in e.logs if "No UPI QR" in m])

    def test_qr_present_no_warning(self):
        e = _run("Scan the QR", png=b"\\x89PNGfake")
        self.assertFalse([m for lvl, m in e.logs if "No UPI QR" in m])


if __name__ == "__main__":
    unittest.main()
