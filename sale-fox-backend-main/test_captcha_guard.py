"""CAPTCHA hand-off: detected from the store's own widgets/wording, paused for a person, never solved. Headless replica pages."""
import os, sys, threading, unittest
from pathlib import Path
from unittest import mock
sys.path.insert(0, str(Path(__file__).resolve().parent)); sys.path.insert(0, str(Path(__file__).resolve().parent / "automation"))
import tests_support  # noqa: F401,E402
import captcha_guard  # noqa: E402


class _Engine:
    brand = "Amazon"
    def __init__(self): self.lock = threading.Lock(); self.state = {}; self.logs = []
    def log(self, m, level="INFO"): self.logs.append((level, m))
    def raise_if_cancelled(self): pass


@unittest.skipIf(os.environ.get("SKIP_BROWSER_TESTS"), "browser tests disabled")
class CaptchaGuardTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from selenium import webdriver
        o = webdriver.ChromeOptions(); o.add_argument("--headless=new"); cls.d = webdriver.Chrome(options=o)

    @classmethod
    def tearDownClass(cls):
        cls.d.quit()

    def test_detects_store_captcha_pages_and_not_normal_pages(self):
        self.d.get("data:text/html,<h4>Enter the characters you see below</h4><form action='/errors/validateCaptcha'><input id=captchacharacters></form>")
        self.assertTrue(captcha_guard.captcha_visible(self.d))
        self.d.get("data:text/html,<div><iframe src='https://www.google.com/recaptcha/api2/bframe?x' style='width:400px;height:580px'></iframe></div>")
        self.assertTrue(captcha_guard.captcha_visible(self.d))  # the visible challenge popup
        # 16 Dec 2026 21:00 (Croma payment page): the passive badge is NOT a challenge
        self.d.get("data:text/html,<div class=grecaptcha-badge style='width:256px;height:60px'><iframe title='reCAPTCHA' src='https://www.google.com/recaptcha/api2/anchor?x' style='width:256px;height:60px'></iframe></div><button>Generate QR Code</button>")
        self.assertEqual(captcha_guard.captcha_visible(self.d), "")
        self.d.get("data:text/html,<h1>Vivo T4 Lite</h1><button>Buy now</button>")
        self.assertEqual(captcha_guard.captcha_visible(self.d), "")

    def test_a_mock_driver_is_never_a_captcha(self):
        from unittest.mock import MagicMock
        self.assertEqual(captcha_guard.captcha_visible(MagicMock()), "")  # 16 Dec 2026: a MagicMock result hung the suite 5 min per hook
        self.assertTrue(captcha_guard.wait_for_person(MagicMock(), _Engine(), "x", minutes=0.01))
        echo = MagicMock(); echo.execute_script.return_value = "Cash on Delivery\nPay ₹250 as advance and balance as Cash on delivery"
        self.assertEqual(captcha_guard.captcha_visible(echo), "")  # test_store_answers' fake driver echoes page text

    def test_pauses_then_continues_when_solved_and_fails_honestly_otherwise(self):
        self.d.get("data:text/html,<h4 id=c>Enter the characters you see below</h4>")
        eng = _Engine()
        with mock.patch.object(captcha_guard, "POLL_SECONDS", 0.2):
            # solved after a moment: the page loses the challenge
            threading.Timer(0.5, lambda: self.d.execute_script("document.getElementById('c').remove()")).start()
            self.assertTrue(captcha_guard.wait_for_person(self.d, eng, "the product page", minutes=0.05))
        self.assertTrue(any("CAPTCHA" in m for _, m in eng.logs)); self.assertIsNone(eng.state.get("captcha"))
        self.d.get("data:text/html,<h4>Enter the characters you see below</h4>")
        with mock.patch.object(captcha_guard, "POLL_SECONDS", 0.2), self.assertRaises(RuntimeError) as cm:
            captcha_guard.wait_for_person(self.d, _Engine(), "checkout", minutes=0.01)
        self.assertIn("nobody solved it", str(cm.exception)); self.assertIn("Nothing was ordered", str(cm.exception))


if __name__ == "__main__":
    unittest.main()
