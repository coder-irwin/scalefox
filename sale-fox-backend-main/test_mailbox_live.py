"""Remote inbox sign-in (19 Dec 2026): the dashboard shows a Rediffmail inbox window and replays clicks / typing into it
(mailbox_live.py, app /api/setup/mailbox/live*, /api/setup/mailboxes). No Chrome is started and nothing is contacted:
the attach helper is monkeypatched with a fake driver, and Popen fails the test if it is ever called."""
import json
import logging
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE / "automation"))
import tests_support  # noqa: F401,E402
import account_setup  # noqa: E402
import mailbox_live  # noqa: E402
import otp_mailbox  # noqa: E402

PASSWORD = "S3cret-Pass!word"
ADMIN_ID = "inboxadmin@rediffmail.com"
CLIENT_ID = "inboxclient@rediffmail.com"


class FakeDriver:
    """Enough of a Selenium driver for live_control (metrics script, target script, W3C actions) and the frame."""

    def __init__(self, url="https://mail.rediff.com/cgi-bin/login.cgi", cookie=None):
        self.current_url = url
        self.title = "Rediffmail"
        self.cookie = cookie
        self.executed = []  # (command, params) of every W3C command
        self.cdp = []
        self.service = mock.Mock()
        self.service.process.poll.return_value = None

    def execute_script(self, script, *args):
        if "innerWidth" in script:
            return [1200, 800, 2]
        return "input#passwd"

    def execute(self, command, params=None):
        self.executed.append((command, params))
        return {"value": None}

    def execute_cdp_cmd(self, cmd, params):
        self.cdp.append(cmd)
        if cmd == "Page.captureScreenshot":
            return {"data": "iVBORFAKE"}
        if cmd == "Network.getCookies":
            return {"cookies": [{"name": "Rl", "value": self.cookie}] if self.cookie else []}
        return {}

    def get_cookies(self):
        return []

    def get_screenshot_as_base64(self):  # Selenium's own capture activates the window: must not be used
        raise AssertionError("the frame must come from the DevTools capture")

    def typed_text(self):
        """The characters sent as keyDown actions."""
        out = []
        for _command, params in self.executed:
            for device in (params or {}).get("actions", []):
                out += [a["value"] for a in device.get("actions", []) if a.get("type") == "keyDown"]
        return "".join(out)


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="salefox_mailbox_live_"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        (self.tmp / "accounts.json").write_text(json.dumps({"flipkart": [
            {"account": 1, "email": ADMIN_ID},
            {"account": 2, "email": "9876543210"},
            {"account": 3, "email": CLIENT_ID, "owner": "client1"}],
            "amazon": [{"account": 4, "email": "Someone@Example.com"}]}))
        for p in (mock.patch.dict(os.environ, {"AUTOMATION_ACCOUNTS_FILE": str(self.tmp / "accounts.json")}),
                  mock.patch.object(otp_mailbox, "PORTS_FILE", self.tmp / "ports.json"),
                  mock.patch.object(otp_mailbox, "profile_dir", side_effect=lambda m: self.tmp / "mb" / m),
                  mock.patch("subprocess.Popen", side_effect=AssertionError("no Chrome may be started"))):
            p.start()
            self.addCleanup(p.stop)
        mailbox_live._drivers.clear()
        self.addCleanup(mailbox_live._drivers.clear)


# ---------------------------------------------------------------- otp_mailbox.attach: attach only, never launch
class AttachTests(Base):
    def test_nothing_on_the_port_means_none_and_no_launch(self):
        with mock.patch.object(otp_mailbox, "open_port", return_value=None), \
                mock.patch.object(otp_mailbox, "_attach_port") as attach_port:
            self.assertIsNone(otp_mailbox.attach(ADMIN_ID))
        attach_port.assert_not_called()

    def test_window_closed_means_none(self):
        with mock.patch.object(otp_mailbox, "open_port", return_value=otp_mailbox.port(ADMIN_ID)), \
                mock.patch.object(otp_mailbox, "page_targets", return_value=[]), \
                mock.patch.object(otp_mailbox, "_attach_port") as attach_port:
            self.assertIsNone(otp_mailbox.attach(ADMIN_ID))
        attach_port.assert_not_called()

    def test_focuses_the_rediff_tab(self):
        driver = mock.Mock()
        driver.window_handles = ["AAA", "BBB", "CCC"]
        pages = [{"id": "AAA", "url": "chrome://newtab/", "type": "page"},
                 {"id": "BBB", "url": "https://mail.rediff.com/cgi-bin/login.cgi", "type": "page"}]
        with mock.patch.object(otp_mailbox, "open_port", return_value=otp_mailbox.port(ADMIN_ID)), \
                mock.patch.object(otp_mailbox, "page_targets", return_value=pages), \
                mock.patch.object(otp_mailbox, "_attach_port", return_value=driver) as attach_port:
            self.assertIs(otp_mailbox.attach(ADMIN_ID), driver)
        attach_port.assert_called_once_with(otp_mailbox.port(ADMIN_ID), ADMIN_ID)
        driver.switch_to.window.assert_called_once_with("BBB")
        driver.switch_to.new_window.assert_not_called()


# ---------------------------------------------------------------- mailbox_live: cache, state, signed-in detection
class LiveModuleTests(Base):
    def test_driver_is_cached_and_a_dead_one_is_dropped_without_quit(self):
        first, second = FakeDriver(), FakeDriver()
        with mock.patch.object(otp_mailbox, "attach", side_effect=[first, second]) as attach, \
                mock.patch.object(otp_mailbox, "open_port", return_value=otp_mailbox.port(ADMIN_ID)):
            self.assertIs(mailbox_live.driver_for(ADMIN_ID), first)
            self.assertIs(mailbox_live.driver_for(ADMIN_ID.upper()), first)  # same inbox, one attach
            self.assertEqual(attach.call_count, 1)
            with mock.patch.object(otp_mailbox, "open_port", return_value=None):
                self.assertIs(mailbox_live.driver_for(ADMIN_ID), second)  # Chrome gone: re-attach
        first.service.process.terminate.assert_called_once()  # only its chromedriver stops

    def test_not_open(self):
        with mock.patch.object(otp_mailbox, "attach", return_value=None):
            with self.assertRaises(mailbox_live.NotOpen):
                mailbox_live.state(ADMIN_ID)

    def test_signed_in_needs_the_right_cookie_and_not_the_login_page(self):
        cases = [("https://mail.rediff.com/cgi-bin/login.cgi", None, False, None),
                 ("https://f5mail.rediff.com/ajaxprism/view?x=1", "inboxadmin%40rediffmail.com", True, ADMIN_ID),
                 ("https://mail.rediff.com/cgi-bin/login.cgi", "inboxadmin%40rediffmail.com", False, ADMIN_ID),
                 ("https://f5mail.rediff.com/ajaxprism/view?x=1", "other%40rediffmail.com", False, "other@rediffmail.com")]
        for url, cookie, signed_in, who in cases:
            mailbox_live._drivers.clear()
            with mock.patch.object(otp_mailbox, "attach", return_value=FakeDriver(url, cookie)):
                st = mailbox_live.state(ADMIN_ID)
            self.assertEqual((st["signed_in"], st["signed_in_as"]), (signed_in, who), url)
            self.assertTrue(st["screenshot"].startswith("data:image/png;base64,iVBORFAKE"))
            if who and who != ADMIN_ID:
                self.assertIn("other@rediffmail.com", st["message"])


# ---------------------------------------------------------------- routes
class RouteTests(Base):
    @classmethod
    def setUpClass(cls):
        import app as appmod
        cls.client = tests_support.use_authed_client(appmod.app).test_client()

    def setUp(self):
        super().setUp()
        self.driver = FakeDriver()
        for p in (mock.patch.object(otp_mailbox, "attach", side_effect=lambda login: self.driver),
                  mock.patch.object(otp_mailbox, "open_port", return_value=otp_mailbox.port(ADMIN_ID))):
            p.start()
            self.addCleanup(p.stop)

    def as_client(self, name="client1"):
        import security
        return mock.patch.object(security, "current_user", return_value={"username": name, "role": "client"})

    def test_frame(self):
        r = self.client.get("/api/setup/mailbox/live?store=flipkart&account=1")
        self.assertEqual(r.status_code, 200, r.get_json())
        body = r.get_json()
        self.assertEqual(body["login"], ADMIN_ID)
        self.assertTrue(body["open"])
        self.assertFalse(body["signed_in"])
        self.assertEqual(body["url"], "https://mail.rediff.com/cgi-bin/login.cgi")
        self.assertEqual(body["screenshot"], "data:image/png;base64,iVBORFAKE")
        self.assertIn("Page.captureScreenshot", self.driver.cdp)
        # once Rediff has signed in, the same poll says so (the window stays open: nothing closes it)
        self.driver.current_url, self.driver.cookie = "https://f5mail.rediff.com/ajaxprism/inbox", "inboxadmin%40rediffmail.com"
        body = self.client.get("/api/setup/mailbox/live?store=flipkart&account=1").get_json()
        self.assertTrue(body["signed_in"])
        self.assertEqual(body["signed_in_as"], ADMIN_ID)

    def test_window_not_open_is_409(self):
        with mock.patch.object(otp_mailbox, "attach", return_value=None):
            r = self.client.get("/api/setup/mailbox/live?store=flipkart&account=1")
            self.assertEqual(r.status_code, 409)
            self.assertIn("Press Open inbox first", r.get_json()["error"])
            self.assertFalse(r.get_json()["open"])
            r = self.client.post("/api/setup/mailbox/live/type", json={"store": "flipkart", "account": 1, "text": "x"})
            self.assertEqual(r.status_code, 409)
            r = self.client.post("/api/setup/mailbox/live/click", json={"store": "flipkart", "account": 1,
                                                                        "x": 1, "y": 1, "w": 10, "h": 10})
            self.assertEqual(r.status_code, 409)

    def test_click_reaches_the_driver(self):
        r = self.client.post("/api/setup/mailbox/live/click",
                             json={"store": "flipkart", "account": 1, "x": 150, "y": 100, "w": 600, "h": 400})
        self.assertEqual(r.status_code, 200, r.get_json())
        body = r.get_json()
        self.assertEqual((body["status"], body["css_x"], body["css_y"], body["target"]), ("clicked", 300, 200, "input#passwd"))
        self.assertTrue(any("actions" in (params or {}) for _c, params in self.driver.executed))
        r = self.client.post("/api/setup/mailbox/live/click", json={"store": "flipkart", "account": 1, "x": "a"})
        self.assertEqual(r.status_code, 400)
        r = self.client.post("/api/setup/mailbox/live/click", data="nope", content_type="text/plain")
        self.assertEqual(r.status_code, 400)

    def test_type_reaches_the_driver_and_is_never_logged(self):
        with self.assertLogs(level=logging.DEBUG) as logs:
            logging.getLogger("mailbox-live").info("start")
            r = self.client.post("/api/setup/mailbox/live/type",
                                 json={"store": "flipkart", "account": 1, "text": PASSWORD, "enter": True})
        self.assertEqual(r.status_code, 200, r.get_json())
        self.assertEqual(r.get_json(), {"status": "typed", "typed": len(PASSWORD), "enter": True})
        self.assertEqual(self.driver.typed_text(), PASSWORD + "")  # the text, then Enter
        joined = "\n".join(logs.output)
        self.assertIn(f"typed {len(PASSWORD)} character(s) into the {ADMIN_ID} inbox and pressed Enter", joined)
        self.assertNotIn(PASSWORD, joined)
        self.assertNotIn(PASSWORD, r.get_data(as_text=True))
        r = self.client.post("/api/setup/mailbox/live/type", json={"store": "flipkart", "account": 1, "text": ""})
        self.assertEqual(r.status_code, 400)

    def test_type_failure_does_not_echo_the_text(self):
        with mock.patch("live_control.type_text", side_effect=RuntimeError(f"boom {PASSWORD}")):
            r = self.client.post("/api/setup/mailbox/live/type", json={"store": "flipkart", "account": 1, "text": PASSWORD})
        self.assertEqual(r.status_code, 409)
        self.assertNotIn(PASSWORD, r.get_data(as_text=True))

    def test_owner_check(self):
        with self.as_client("client2"):
            for r in (self.client.get("/api/setup/mailbox/live?store=flipkart&account=3"),
                      self.client.post("/api/setup/mailbox/live/type", json={"store": "flipkart", "account": 3, "text": "x"}),
                      self.client.post("/api/setup/mailbox/live/click",
                                       json={"store": "flipkart", "account": 3, "x": 1, "y": 1, "w": 10, "h": 10})):
                self.assertEqual(r.status_code, 403)
        self.assertEqual(self.driver.executed, [])
        with self.as_client("client1"):
            self.assertEqual(self.client.get("/api/setup/mailbox/live?store=flipkart&account=3").status_code, 200)
            self.assertEqual(self.client.get("/api/setup/mailbox/live?store=flipkart&account=1").status_code, 403)

    def test_non_rediff_and_unsaved_are_400(self):
        for q in ("store=flipkart&account=2", "store=amazon&account=4", "store=flipkart&account=9", "store=flipkart&account=x"):
            r = self.client.get(f"/api/setup/mailbox/live?{q}")
            self.assertEqual(r.status_code, 400, q)
        r = self.client.post("/api/setup/mailbox/live/type", json={"store": "flipkart", "account": 2, "text": "x"})
        self.assertEqual(r.status_code, 400)
        self.assertIn("Only Rediffmail", r.get_json()["error"])

    def test_requires_auth(self):
        from flask.testing import FlaskClient
        import app as appmod
        plain = FlaskClient(appmod.app)
        r = plain.get("/api/setup/mailbox/live?store=flipkart&account=1", base_url="http://127.0.0.1:5077")
        self.assertEqual(r.status_code, 401)

    def test_mailboxes_list(self):
        (self.tmp / "mb" / ADMIN_ID / "Default").mkdir(parents=True)
        r = self.client.get("/api/setup/mailboxes")
        self.assertEqual(r.status_code, 200)
        items = r.get_json()["mailboxes"]
        self.assertEqual([(i["store"], i["account"], i["login"], i["ready"]) for i in items],
                         [("flipkart", 1, ADMIN_ID, True), ("flipkart", 3, CLIENT_ID, False)])
        with self.as_client("client1"):
            items = self.client.get("/api/setup/mailboxes").get_json()["mailboxes"]
        self.assertEqual([(i["store"], i["account"]) for i in items], [("flipkart", 3)])


# ---------------------------------------------------------------- the inbox window launch stays plain Chrome
class OpenMailboxLaunchTests(Base):
    def test_plain_chrome_with_background_flags_and_store_window_position(self):
        import chrome_session
        with mock.patch("subprocess.Popen") as popen, mock.patch.object(account_setup.Path, "exists", return_value=True), \
                mock.patch.dict(os.environ, {"AUTOMATION_WINDOW_POSITION": "-2520,-244"}), \
                mock.patch.object(chrome_session, "onscreen_position", return_value="-2520,-244"):
            account_setup.open_mailbox("flipkart", 1)
        cmd = popen.call_args[0][0]
        for flag in ("--use-mock-keychain", "--password-store=basic", "--headless=new"):
            self.assertNotIn(flag, cmd)
        for flag in ("--disable-backgrounding-occluded-windows", "--disable-renderer-backgrounding",
                     "--window-position=-2520,-244", "--window-size=1400,1000", "--no-first-run"):
            self.assertIn(flag, cmd)
        self.assertIn(f"--remote-debugging-port={otp_mailbox.port(ADMIN_ID)}", cmd)
        self.assertEqual(cmd[-1], otp_mailbox.INBOX_URL)
        with mock.patch("subprocess.Popen") as popen, mock.patch.object(account_setup.Path, "exists", return_value=True), \
                mock.patch.dict(os.environ, {"AUTOMATION_WINDOW_POSITION": ""}):
            account_setup.open_mailbox("flipkart", 1)
        self.assertFalse(any(a.startswith("--window-position") for a in popen.call_args[0][0]))


if __name__ == "__main__":
    unittest.main()
