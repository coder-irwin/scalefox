"""28 Dec 2026 (release check run 7, macOS backend 1/4): 'the CVV 456 is never logged' failed on the replica server's
random port 49456. tests_support.without_local_origins removes only the tests' own local server addresses, so a real
leak of the short secret is still caught."""
import sys, unittest
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
import tests_support  # noqa: E402


class LocalOriginsTests(unittest.TestCase):
    def test_port_alone_is_not_a_leak(self):
        line = "Vivo: payment page opened (http://127.0.0.1:49456/global/cashier.html?orderNo=V261223000123)."
        self.assertNotIn("456", tests_support.without_local_origins(line))
        self.assertNotIn("987", tests_support.without_local_origins("http://localhost:59870/pay and [::1]:39870"))

    def test_real_leak_is_still_found(self):
        for leak in ("CVV 456 typed", "code: 456", "card 4000 1234 1234 1234 / 456", "456"):
            text = f"opened http://127.0.0.1:49456/x; {leak}"
            self.assertIn("456", tests_support.without_local_origins(text), leak)

    def test_other_text_unchanged(self):
        text = '["[01:56:27] [ACTION] Rs 1,299.00 for 1 unit(s)", {"card_last4": "1234"}]'
        self.assertEqual(tests_support.without_local_origins(text), text)


if __name__ == "__main__":
    unittest.main()
