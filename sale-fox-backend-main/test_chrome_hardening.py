"""17 Dec 2026 (live client order, bank OTP page): every Selenium command hung for 7+ min (selenium 4.54 waits 120 s
per request and urllib3 retried GETs three times). chrome_session.harden_options / harden_driver give every checkout
Chrome: unhandled prompts dismissed, a command timeout with no read retries, page-load and script timeouts.
Headless Chrome against local pages and a local socket that never answers; no store is contacted."""
import os, socket, sys, threading, time, unittest
from pathlib import Path
from unittest import mock
sys.path.insert(0, str(Path(__file__).resolve().parent)); sys.path.insert(0, str(Path(__file__).resolve().parent / "automation"))
import tests_support  # noqa: F401,E402
import chrome_session  # noqa: E402


class OptionsTests(unittest.TestCase):
    def test_options_dismiss_unhandled_prompts(self):
        from selenium import webdriver
        o = chrome_session.harden_options(webdriver.ChromeOptions())
        self.assertEqual(o.unhandled_prompt_behavior, "dismiss")
        self.assertEqual(o.to_capabilities().get("unhandledPromptBehavior"), "dismiss")
        self.assertEqual(o.to_capabilities().get("pageLoadStrategy"), "normal")  # unchanged unless the owner opts in

    def test_owner_can_opt_into_eager_page_loads(self):
        from selenium import webdriver
        with mock.patch.object(chrome_session, "PAGE_LOAD_STRATEGY", "eager"):
            self.assertEqual(chrome_session.harden_options(webdriver.ChromeOptions()).to_capabilities()["pageLoadStrategy"], "eager")
        with mock.patch.object(chrome_session, "PAGE_LOAD_STRATEGY", "bogus"):
            self.assertEqual(chrome_session.harden_options(webdriver.ChromeOptions()).to_capabilities()["pageLoadStrategy"], "normal")

    def test_defaults(self):
        self.assertEqual(chrome_session.COMMAND_TIMEOUT_S, 60.0)
        self.assertEqual(chrome_session.PAGE_LOAD_TIMEOUT_S, 45.0)
        self.assertEqual(chrome_session.SCRIPT_TIMEOUT_S, 30.0)
        self.assertGreater(chrome_session.COMMAND_TIMEOUT_S, chrome_session.PAGE_LOAD_TIMEOUT_S,
                           "a page load must time out on chromedriver's side before the HTTP read does")

    def test_harden_driver_never_raises_on_a_strange_driver(self):
        class Odd:
            command_executor = None
        applied = chrome_session.harden_driver(Odd())
        self.assertEqual(applied, {"command_timeout": None, "retries": False, "page_load": None, "script": None})


def _silent_server():
    """A socket that accepts connections and never answers (a hung chromedriver)."""
    srv = socket.socket(); srv.bind(("127.0.0.1", 0)); srv.listen(5)
    held = []

    def serve():
        while True:
            try:
                conn, _ = srv.accept()
            except OSError:
                return
            held.append(conn)
    threading.Thread(target=serve, daemon=True).start()
    return srv, srv.getsockname()[1]


@unittest.skipIf(os.environ.get("SKIP_BROWSER_TESTS"), "browser tests disabled")
class DriverTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from selenium import webdriver
        o = chrome_session.harden_options(webdriver.ChromeOptions()); o.add_argument("--headless=new")
        cls.d = webdriver.Chrome(options=o)
        cls.applied = chrome_session.harden_driver(cls.d)

    @classmethod
    def tearDownClass(cls):
        cls.d.quit()

    def test_timeouts_are_applied(self):
        self.assertEqual(self.applied, {"command_timeout": 60.0, "retries": True, "page_load": 45.0, "script": 30.0})
        self.assertEqual(self.d.command_executor._client_config.timeout, 60.0)
        self.assertEqual(self.d.timeouts.page_load, 45.0)
        self.assertEqual(self.d.timeouts.script, 30.0)
        self.assertEqual(self.d.capabilities.get("unhandledPromptBehavior"), "dismiss")

    def test_an_alert_does_not_block_the_next_command(self):
        self.d.get("data:text/html,<title>page</title><p>x</p>")
        self.d.execute_script("setTimeout(function () { alert('bank says hi'); }, 0);")
        time.sleep(0.4)
        self.assertEqual(self.d.title, "page")  # dismissed, no UnexpectedAlertPresentException
        self.assertEqual(self.d.execute_script("return 1 + 1"), 2)

    def test_a_hung_command_raises_within_the_command_timeout_without_retries(self):
        srv, port = _silent_server()
        executor = self.d.command_executor
        real_addr = executor._client_config.remote_server_addr
        try:
            chrome_session.harden_driver(self.d, command_s=1.5)
            executor._client_config.remote_server_addr = f"http://127.0.0.1:{port}"
            started = time.time()
            with self.assertRaises(Exception):
                _ = self.d.title  # a GET: urllib3 would retry it three times by default (4 x the timeout)
            took = time.time() - started
            self.assertGreaterEqual(took, 1.2)
            self.assertLess(took, 1.5 * 2, f"one try only, not {took:.1f} s")
        finally:
            executor._client_config.remote_server_addr = real_addr
            chrome_session.harden_driver(self.d)
            srv.close()
        self.d.get("data:text/html,<title>back</title>")
        self.assertEqual(self.d.title, "back")  # the session itself is fine afterwards


if __name__ == "__main__":
    unittest.main()
