"""17 Dec 2026 10:57-11:08 (live client order, Flipkart card, IndusInd 'ID Check'): the dashboard's OTP was handed to the
watcher, ONE character appeared in the bank's box, then every Selenium command hung; otp_state stayed 'sending' for
7+ min and the live view froze. Covered here:
  - the typing runs under a hard deadline: a hung type step is reported as otp_state 'error' with what to do, the
    watcher stays alive and a second OTP from the dashboard is typed;
  - digits are typed one at a time with a fresh element lookup between them: a page that re-renders its input on
    each keystroke (the old single send_keys left exactly one character) and a page that swallows the first keystroke
    both end with the full OTP in the box and the submit pressed;
  - the live-view capture skips its frame while the typing lock is held (no interleaved commands).
Local replica pages in headless Chrome; no bank or store is contacted and nothing real is typed."""
import os, sys, tempfile, threading, time, unittest
from pathlib import Path
from unittest import mock
sys.path.insert(0, str(Path(__file__).resolve().parent)); sys.path.insert(0, str(Path(__file__).resolve().parent / "automation"))
import tests_support  # noqa: F401,E402
import upi_watch  # noqa: E402


class _Engine:
    def __init__(self):
        self.state = {"upi": {"kind": "bank", "state": "waiting"}, "status": "awaiting_bank"}
        self.lock = threading.Lock()
        self.pending_bank_otp = ""
        self.logs = []
        self.cancel_event = threading.Event()
        self.brand = "Flipkart"
        self.run_context = {}
        self.driver = None

    def log(self, message, level="INFO"):
        self.logs.append((level, message))


def _wait_for(predicate, seconds=5.0):
    end = time.time() + seconds
    while time.time() < end:
        if predicate():
            return True
        time.sleep(0.05)
    return predicate()


class WatchdogTests(unittest.TestCase):
    """No browser: the type step is a function under test control."""

    def test_typing_that_hangs_is_reported_within_the_deadline_and_its_late_end_is_logged(self):
        e = _Engine()
        release = threading.Event()

        def hung(driver, otp):
            release.wait(10)
            return ""

        started = time.time()
        problem, worker = upi_watch.type_bank_otp_guarded(e, object(), "482913", seconds=0.5, type_fn=hung)
        self.assertLess(time.time() - started, 2.0)
        self.assertIn("did not accept the typing within 0.5 s", problem)
        self.assertIn("click the OTP field in the live view", problem)
        self.assertIn("Resend OTP", problem)
        self.assertIsNotNone(worker)
        self.assertTrue(worker.is_alive())
        release.set()
        worker.join(3)
        self.assertFalse(worker.is_alive())
        # the worker finished after the deadline: the run is told how it really ended
        self.assertEqual(e.state["upi"]["otp_state"], "sent")
        self.assertTrue(any(level == "SUCCESS" and "after all" in msg for level, msg in e.logs), e.logs)

    def test_quick_typing_returns_its_own_result(self):
        e = _Engine()
        self.assertEqual(upi_watch.type_bank_otp_guarded(e, object(), "1234", seconds=5, type_fn=lambda d, o: ""), ("", None))
        problem, worker = upi_watch.type_bank_otp_guarded(
            e, object(), "1234", seconds=5, type_fn=lambda d, o: "the bank's OTP box is no longer on the page")
        self.assertEqual((problem, worker), ("the bank's OTP box is no longer on the page", None))

        def boom(driver, otp):
            raise RuntimeError("stale element reference")
        problem, worker = upi_watch.type_bank_otp_guarded(e, object(), "1234", seconds=5, type_fn=boom)
        self.assertIn("could not type it (stale element reference)", problem)
        self.assertIsNone(worker)
        self.assertNotIn("otp_state", e.state["upi"])  # the caller decides the state, not the worker

    def test_only_the_dashboard_otp_is_typed_and_under_the_typing_lock(self):
        e = _Engine()
        seen = {}

        def record(driver, otp):
            seen["otp"] = otp
            seen["locked"] = upi_watch.typing_lock(e).locked()
            return ""
        upi_watch.type_bank_otp_guarded(e, object(), "907531", seconds=5, type_fn=record)
        self.assertEqual(seen, {"otp": "907531", "locked": True})
        self.assertFalse(upi_watch.typing_lock(e).locked())

    def test_watcher_reports_the_timeout_keeps_running_and_types_a_second_otp(self):
        e = _Engine()
        driver = mock.MagicMock()
        driver.window_handles = ["w"]
        driver.current_window_handle = "w"
        driver.current_url = "http://127.0.0.1:1/acs"  # a replica address: My Orders is never read
        e.driver = driver
        first_release = threading.Event()
        typed = []

        def fake_type(d, otp):
            typed.append(otp)
            if otp == "111111":
                first_release.wait(10)  # the live hang
                return "could not type it (hung command timed out)"
            return ""

        with mock.patch.object(upi_watch, "type_bank_otp", fake_type), \
                mock.patch.object(upi_watch, "OTP_TYPE_SECONDS", 0.6), \
                mock.patch.object(upi_watch, "POLL_SECONDS", 0.1), \
                mock.patch.object(upi_watch, "page_text", lambda d: "Enter OTP sent to your registered mobile number"), \
                mock.patch.object(upi_watch, "find_otp_box", lambda d: None):
            thread = upi_watch.start_watch(e, seconds=30, kind="bank")
            self.assertIsNotNone(thread)
            try:
                self.assertEqual(upi_watch.submit_bank_otp(e, "111111"), "")
                sent_at = time.time()
                self.assertEqual(e.state["upi"]["otp_state"], "sending")
                self.assertTrue(_wait_for(lambda: e.state["upi"].get("otp_state") == "error", 5))
                self.assertLess(time.time() - sent_at, 0.6 + 0.1 + 1.5, "'sending' must not outlive the deadline")
                self.assertIn("did not accept the typing within 0.6 s", e.state["upi"]["detail"])
                self.assertTrue(any(level == "WARNING" and msg.startswith("Bank OTP not sent:") for level, msg in e.logs), e.logs)
                self.assertTrue(thread.is_alive())  # the watcher loop goes on
                self.assertEqual(e.state["upi"]["state"], "waiting")
                # the hung command raises at last (command timeout): the late end is logged, the state stays 'error'
                first_release.set()
                self.assertTrue(_wait_for(lambda: any("late bank OTP typing ended" in msg for _, msg in e.logs), 5))
                self.assertEqual(e.state["upi"]["otp_state"], "error")
                # a second OTP from the dashboard is typed
                self.assertEqual(upi_watch.submit_bank_otp(e, "222222"), "")
                self.assertTrue(_wait_for(lambda: e.state["upi"].get("otp_state") == "sent", 5))
                self.assertEqual(typed, ["111111", "222222"])
                self.assertTrue(any(msg == "Typed the bank OTP from the dashboard and submitted it." for _, msg in e.logs))
            finally:
                upi_watch.stop_watch(e)
                thread.join(3)

    def test_watcher_never_reselects_the_tab_while_the_otp_is_asked_for(self):
        """17 Dec 2026 11:30 (owner, by eye): switch_to.window on every poll brought the store window to the front and
        stole the keyboard from the person typing the OTP. A second tab that was there all along is never selected; a
        NEW tab is, except while the bank asks for the OTP (then only an invalid current handle may switch)."""
        e = _Engine()
        driver = mock.MagicMock()
        driver.window_handles = ["store", "gateway"]
        driver.current_window_handle = "store"
        driver.current_url = "http://127.0.0.1:1/acs"
        e.driver = driver
        with mock.patch.object(upi_watch, "POLL_SECONDS", 0.05), \
                mock.patch.object(upi_watch, "page_text", lambda d: "Enter OTP"), \
                mock.patch.object(upi_watch, "find_otp_box", lambda d: object()):
            thread = upi_watch.start_watch(e, seconds=30, kind="bank")
            try:
                self.assertTrue(_wait_for(lambda: e.state["upi"].get("otp_needed") is True, 5))
                time.sleep(0.4)  # several polls with two tabs open
                driver.switch_to.window.assert_not_called()
                driver.window_handles = ["store", "gateway", "bank-popup"]  # a new tab while the OTP is asked for
                time.sleep(0.4)
                driver.switch_to.window.assert_not_called()
                driver.current_window_handle = "gone"  # our tab closed: switching is the only way on
                self.assertTrue(_wait_for(lambda: driver.switch_to.window.called, 5))
                driver.switch_to.window.assert_called_with("bank-popup")
            finally:
                upi_watch.stop_watch(e)
                thread.join(3)
        # outside the OTP step a new tab IS followed, an old second tab is not
        e = _Engine()
        driver = mock.MagicMock()
        driver.window_handles = ["store", "gateway"]
        driver.current_window_handle = "store"
        driver.current_url = "http://127.0.0.1:1/pay"
        e.driver = driver
        with mock.patch.object(upi_watch, "POLL_SECONDS", 0.05), \
                mock.patch.object(upi_watch, "page_text", lambda d: "Waiting"), \
                mock.patch.object(upi_watch, "find_otp_box", lambda d: None):
            thread = upi_watch.start_watch(e, seconds=30, kind="bank")
            try:
                time.sleep(0.4)
                driver.switch_to.window.assert_not_called()
                driver.window_handles = ["store", "gateway", "acs"]
                self.assertTrue(_wait_for(lambda: driver.switch_to.window.called, 5))
                driver.switch_to.window.assert_called_once_with("acs")
            finally:
                upi_watch.stop_watch(e)
                thread.join(3)


class NoTabDuringBankWaitTests(unittest.TestCase):
    """17 Dec 2026 11:33 (owner, live measurement): the My Orders read at watch start opens a second tab, which brings
    the store window to the front twice in 30 s and steals the keyboard from the person typing the OTP. On a bank wait
    the order is read only once the watch has ended; the UPI wait keeps its early read."""

    def _engine(self, url):
        e = _Engine()
        e.driver = mock.MagicMock()
        e.driver.window_handles = ["store"]
        e.driver.current_window_handle = "store"
        e.driver.current_url = url  # a real store address: the read would normally run
        return e

    def test_bank_wait_opens_no_tab_until_the_result_then_reads_the_order(self):
        e = self._engine("https://www.flipkart.com/checkout/payment")
        text = {"now": "Enter OTP sent to your registered mobile"}
        read = mock.MagicMock(return_value="OD439999999999999100")
        with mock.patch.object(upi_watch, "_order_before_payment", read), \
                mock.patch.object(upi_watch, "POLL_SECONDS", 0.05), \
                mock.patch.object(upi_watch, "page_text", lambda d: text["now"]), \
                mock.patch.object(upi_watch, "find_otp_box", lambda d: object()), \
                mock.patch("order_log.update_order"):
            thread = upi_watch.start_watch(e, seconds=30, kind="bank")
            try:
                self.assertTrue(_wait_for(lambda: e.state["upi"].get("otp_needed") is True, 5))
                time.sleep(0.4)
                read.assert_not_called()
                e.driver.switch_to.new_window.assert_not_called()
                text["now"] = "Payment failed. Please try again."  # the bank step ends
                self.assertTrue(_wait_for(lambda: e.state["upi"].get("state") == "failed", 5))
            finally:
                upi_watch.stop_watch(e)
                thread.join(3)
        read.assert_called_once()
        self.assertEqual(e.state["upi"]["order_id"], "OD439999999999999100")

    def test_upi_wait_still_reads_the_order_first_thing(self):
        e = self._engine("https://www.flipkart.com/checkout/payment")
        read = mock.MagicMock(return_value="")
        with mock.patch.object(upi_watch, "_order_before_payment", read), \
                mock.patch.object(upi_watch, "POLL_SECONDS", 0.05), \
                mock.patch.object(upi_watch, "page_text", lambda d: "Scan the QR"), \
                mock.patch.object(upi_watch, "capture_qr", lambda d: None):
            thread = upi_watch.start_watch(e, seconds=30, kind="upi")
            try:
                self.assertTrue(_wait_for(lambda: read.called, 5))
            finally:
                upi_watch.stop_watch(e)
                thread.join(3)


# A bank page whose script replaces the input node on every keystroke (a keyed re-render): the old single send_keys
# left exactly one character in the box, as seen live.
RERENDER = ("<p>Enter OTP sent to your registered mobile number XXXXXXXX0001</p>"
            "<div id='wrap'><input id='otp' type='text' placeholder='Enter OTP' maxlength='6'></div>"
            "<button type='button' onclick='window.resent=1'>Resend OTP</button>"
            "<button type='button' onclick='window.clicked=this.innerText'>Confirm &amp; Pay</button>"
            "<script>function arm(el){ el.addEventListener('input', function(){ const n = document.createElement('input');"
            " n.type='text'; n.placeholder='Enter OTP'; n.maxLength=6; n.id='otp'; n.value = el.value;"
            " window.renders = (window.renders || 0) + 1; el.replaceWith(n); arm(n); }); }"
            " arm(document.getElementById('otp'));</script>")

# A bank page that drops the first keystroke (its focus handler clears the box once).
SWALLOW_FIRST = ("<p>Enter OTP sent to your registered mobile number</p>"
                 "<input id='otp' type='tel' placeholder='Enter OTP' maxlength='6' "
                 "oninput=\"if (!window.ate) { window.ate = 1; this.value = ''; }\">"
                 "<button type='button' onclick='window.clicked=this.innerText'>Submit</button>")

# A page that drops a keystroke twice in a row (the retry limit is three per digit).
SWALLOW_TWICE = SWALLOW_FIRST.replace("if (!window.ate) { window.ate = 1; this.value = ''; }",
                                      "window.ate = (window.ate || 0) + 1; if (window.ate <= 2) this.value = '';")

# A page that eats every keystroke: the OTP cannot be typed and the run must say so (never a silent 'sent').
SWALLOW_ALL = SWALLOW_FIRST.replace("if (!window.ate) { window.ate = 1; this.value = ''; }", "this.value = '';")


@unittest.skipIf(os.environ.get("SKIP_BROWSER_TESTS"), "browser tests disabled")
class PerDigitTypingTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from selenium import webdriver
        o = webdriver.ChromeOptions(); o.add_argument("--headless=new"); cls.d = webdriver.Chrome(options=o)

    @classmethod
    def tearDownClass(cls):
        cls.d.quit()

    def page(self, html):
        f = Path(tempfile.mkdtemp()) / "p.html"; f.write_text(f"<meta charset=utf-8><body>{html}</body>", encoding="utf-8")
        self.d.get(f.as_uri())

    def js(self, script):
        self.d.switch_to.default_content()
        return self.d.execute_script(script)

    def test_rerendering_input_gets_every_digit_and_confirm_and_pay(self):
        self.page(RERENDER)
        self.assertEqual(upi_watch.type_bank_otp(self.d, "482913"), "")
        self.assertEqual(self.js("return document.getElementById('otp').value"), "482913")
        self.assertGreaterEqual(self.js("return window.renders || 0"), 6)  # the node really was swapped per keystroke
        self.assertEqual(self.js("return window.clicked || null"), "Confirm & Pay")
        self.assertFalse(self.js("return !!window.resent"))

    def test_swallowed_first_keystroke_is_typed_again(self):
        self.page(SWALLOW_FIRST)
        self.assertEqual(upi_watch.type_bank_otp(self.d, "482913"), "")
        self.assertEqual(self.js("return document.getElementById('otp').value"), "482913")
        self.assertTrue(self.js("return !!window.ate"))
        self.assertEqual(self.js("return window.clicked || null"), "Submit")

    def test_two_swallowed_keystrokes_are_within_the_retry_limit(self):
        self.page(SWALLOW_TWICE)
        self.assertEqual(upi_watch.type_bank_otp(self.d, "7351"), "")
        self.assertEqual(self.js("return document.getElementById('otp').value"), "7351")

    def test_a_box_that_eats_everything_is_reported_not_submitted(self):
        self.page(SWALLOW_ALL)
        self.assertIn("did not take the number", upi_watch.type_bank_otp(self.d, "7351"))
        self.assertIsNone(self.js("return window.clicked || null"))

    def test_rerendering_input_inside_an_acs_iframe(self):
        inner = RERENDER.replace("'", "&#39;").replace('"', "&quot;")
        self.page(f"<h1>Store</h1><iframe id='acs' style='width:600px;height:400px' srcdoc=\"{inner}\"></iframe>")
        self.assertEqual(upi_watch.type_bank_otp(self.d, "246810"), "")
        self.d.switch_to.default_content(); self.d.switch_to.frame("acs")
        self.assertEqual(self.d.execute_script("return document.getElementById('otp').value"), "246810")
        self.assertEqual(self.d.execute_script("return window.clicked || null"), "Confirm & Pay")

    def test_page_that_navigates_to_a_dead_host_on_input_is_reported_within_the_deadline(self):
        """17 Dec 2026 11:26 (Amazon card, IndusInd ACS): the session blocked the moment digits went into the box. A page
        that starts a navigation to a host that never answers on the first keystroke: chromedriver waits for that load
        on every command, so the typing hangs. The guarded typing must still report within its deadline and set the
        state; the worker ends on its own once the (shortened) page-load timeout raises."""
        import socket
        from selenium import webdriver
        srv = socket.socket(); srv.bind(("127.0.0.1", 0)); srv.listen(5); port = srv.getsockname()[1]
        held = []
        def hold():
            while True:
                try:
                    held.append(srv.accept())
                except OSError:
                    return
        threading.Thread(target=hold, daemon=True).start()
        o = webdriver.ChromeOptions(); o.add_argument("--headless=new")
        d = webdriver.Chrome(options=o)
        try:
            d.set_page_load_timeout(45)
            f = Path(tempfile.mkdtemp()) / "acs.html"
            f.write_text("<meta charset=utf-8><body><p>Enter OTP sent to your registered mobile number</p>"
                         "<input id='otp' placeholder='Enter OTP' maxlength='6' "
                         f"oninput=\"location.assign('http://127.0.0.1:{port}/never')\">"
                         "<button type='button' onclick='window.clicked=this.innerText'>Confirm &amp; Pay</button></body>",
                         encoding="utf-8")
            d.get(f.as_uri())
            e = _Engine()
            with mock.patch.object(upi_watch, "OTP_PAGE_LOAD_S", 2.0):
                started = time.time()
                problem, worker = upi_watch.type_bank_otp_guarded(e, d, "482913", seconds=1.5)
                took = time.time() - started
            self.assertLess(took, 3.0, f"the watcher got its answer in {took:.1f} s")
            self.assertIn("did not accept the typing within 1.5 s", problem)
            self.assertIsNotNone(worker)
            worker.join(12)  # the shortened page-load timeout makes the stuck command raise
            self.assertFalse(worker.is_alive(), "the typing worker is freed by the page-load timeout")
            self.assertTrue(any(level == "WARNING" and "late bank OTP typing ended" in msg for level, msg in e.logs), e.logs)
            self.assertNotEqual(e.state["upi"].get("otp_state"), "sent")
            self.assertEqual(d.timeouts.page_load, 45.0)  # the usual timeout is back
        finally:
            d.quit()
            srv.close()

    def test_typing_lock_makes_the_live_view_skip_frames_while_held(self):
        from unified_automation import AutomationEngine
        self.page("<h1>Store</h1><p>live view</p>")
        engine = AutomationEngine("Test Store", "about:blank", "test-store")
        frames = {"n": 0}
        real = self.d.execute_cdp_cmd  # 17 Dec 13:05: the live view captures through DevTools (no window activation)

        def counting(cmd, args):
            if cmd == "Page.captureScreenshot":
                frames["n"] += 1
            return real(cmd, args)
        self.d.execute_cdp_cmd = counting
        engine.driver = self.d
        engine.start_screen_capture()
        try:
            self.assertTrue(_wait_for(lambda: frames["n"] >= 2, 5), "the live view captures frames")
            self.assertTrue(engine.typing_lock.acquire(timeout=2))
            try:
                time.sleep(0.5)  # let a frame in flight finish
                before = frames["n"]
                time.sleep(1.2)   # ~3 frame periods
                self.assertEqual(frames["n"], before, "no screenshot command while the OTP is being typed")
            finally:
                engine.typing_lock.release()
            self.assertTrue(_wait_for(lambda: frames["n"] > before, 5), "frames resume after the typing")
            self.assertTrue(engine.get_status()["screenshot"].startswith("data:image/png;base64,"))
        finally:
            engine.stop_capture.set()
            engine.capture_thread.join(3)
            del self.d.execute_cdp_cmd


if __name__ == "__main__":
    unittest.main()


class RefusedOtpNotResubmittedTests(unittest.TestCase):
    """17 Dec 2026 16:42 live (JioMart): after the bank refused the OTP the app pressed 'Verify OTP' again with the SAME
    digits still in the box. A refused code is submitted once; only a different code is submitted again."""
    def test_same_refused_digits_are_not_pressed_twice(self):
        e = _Engine(); e.brand = "JioMart"
        driver = mock.MagicMock(); driver.window_handles = ["jop"]; driver.current_window_handle = "jop"
        driver.current_url = "http://127.0.0.1:1/JioOnePay/"; e.driver = driver
        presses = []
        digits = {"v": "802061"}
        def press(d):
            presses.append(digits["v"]); return True
        def text(d):
            return ("OTP Verification A One Time Password (OTP) has been sent to your registered mobile number"
                    + (" Something went wrong! Please try again." if presses else ""))
        with mock.patch.object(upi_watch, "POLL_SECONDS", 0.05), \
                mock.patch.object(upi_watch, "page_text", text), \
                mock.patch.object(upi_watch, "find_otp_box", lambda d: object()), \
                mock.patch.object(upi_watch, "_otp_box_digits", lambda d: digits["v"]), \
                mock.patch.object(upi_watch, "_press_otp_submit", press):
            thread = upi_watch.start_watch(e, seconds=30, kind="bank")
            try:
                self.assertTrue(_wait_for(lambda: e.state["upi"].get("otp_rejected"), 5))
                time.sleep(0.5)  # several more polls with the refused digits still in the box
                self.assertEqual(presses, ["802061"])
                digits["v"] = "135790"  # the person types the right code
                self.assertTrue(_wait_for(lambda: len(presses) == 2, 5))
                self.assertEqual(presses[-1], "135790")
            finally:
                upi_watch.stop_watch(e)
                thread.join(3)


class PassingFailureLineTests(unittest.TestCase):
    """17 Dec 2026 17:30 live (owner's JioMart order): a passing 'session has timed out' line ended the run while
    JioOnePay's OTP screen was live. A line seen once never ends it; one that stays does."""
    def _run(self, texts):
        e = _Engine(); e.brand = "JioMart"
        d = mock.MagicMock(); d.window_handles = ["jop"]; d.current_window_handle = "jop"
        d.current_url = "http://127.0.0.1:1/JioOnePay/"; e.driver = d
        seq = list(texts)
        def text(_):
            return seq.pop(0) if len(seq) > 1 else seq[0]
        with mock.patch.object(upi_watch, "POLL_SECONDS", 0.05), \
                mock.patch.object(upi_watch, "page_text", text), \
                mock.patch.object(upi_watch, "find_otp_box", lambda _: object()), \
                mock.patch.object(upi_watch, "_known_or_read_order", lambda *a: ""):
            thread = upi_watch.start_watch(e, seconds=30, kind="bank")
            try:
                time.sleep(1.2)
                return e.state["upi"].get("state")
            finally:
                upi_watch.stop_watch(e); thread.join(3)

    def test_one_passing_line_does_not_end_the_payment(self):
        otp = "OTP Verification A One Time Password (OTP) has been sent to your registered mobile number"
        self.assertNotEqual(self._run([otp, otp + " Your session has timed out", otp]), "failed")

    def test_a_failure_that_stays_ends_it(self):
        self.assertEqual(self._run(["Enter OTP", "Payment failed. Please try again."]), "failed")


class NoSecondOtpRequestAfterSendTests(unittest.TestCase):
    """17 Dec 2026 21:56 live (client's Flipkart order): the OTP box flickered away and back while the bank redirected
    after the OTP was submitted, and the app asked for the OTP a second time."""
    def test_box_flicker_after_send_is_not_a_new_request(self):
        e = _Engine()
        d = mock.MagicMock(); d.window_handles = ["bank"]; d.current_window_handle = "bank"
        d.current_url = "https://secureacs.example/otp"; e.driver = d
        box = {"on": True}
        def press(_):
            return True
        with mock.patch.object(upi_watch, "POLL_SECONDS", 0.05), \
                mock.patch.object(upi_watch, "page_text", lambda _: "Enter the OTP sent to your mobile"), \
                mock.patch.object(upi_watch, "find_otp_box", lambda _: object() if box["on"] else None), \
                mock.patch.object(upi_watch, "_otp_box_digits", lambda _: "482913"), \
                mock.patch.object(upi_watch, "_press_otp_submit", press):
            thread = upi_watch.start_watch(e, seconds=30, kind="bank")
            try:
                self.assertTrue(_wait_for(lambda: e.state["upi"].get("otp_state") == "sent", 5))
                box["on"] = False
                self.assertTrue(_wait_for(lambda: not e.state["upi"].get("otp_needed"), 5))
                box["on"] = True
                self.assertTrue(_wait_for(lambda: e.state["upi"].get("otp_needed"), 5))
                time.sleep(0.3)
                handoffs = [m for lvl, m in e.logs if lvl == "HANDOFF" and "type the OTP" in m]
                self.assertEqual(len(handoffs), 1, e.logs)
                self.assertIn("waiting for the bank", e.state["upi"].get("detail", ""))
            finally:
                upi_watch.stop_watch(e)
                thread.join(3)
