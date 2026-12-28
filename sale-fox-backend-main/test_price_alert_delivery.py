"""Price-drop alert delivery (28 Dec 2026 spec audit): e-mail through a FAKE local SMTP server (no real mail is sent),
no duplicates across checks and restarts, retries of failed e-mails, the password never logged, thresholds, honest
prices and the background scheduler. Fake scrapers only: no store is contacted."""
import tests_support  # noqa: F401  (API token for the Flask test client)
import base64
import email
import importlib
import logging
import os
import shutil
import socketserver
import tempfile
import threading
import unittest
import uuid
from datetime import datetime, timedelta
from email.header import decode_header, make_header
from pathlib import Path
from unittest.mock import MagicMock, patch

TEST_DIR = Path(tempfile.mkdtemp(prefix="salefox_price_alert_delivery_")) / "_price_watch"
os.environ["PRICE_WATCH_DIR"] = str(TEST_DIR)

from app import app  # noqa: E402
import price_watch  # noqa: E402
import smtp_mail  # noqa: E402

URL = "https://www.flipkart.com/vivo-t4-lite/p/itm1?pid=MOBH1"
URL2 = "https://www.flipkart.com/vivo-t4-lite/p/itm2?pid=MOBH2"
TITLE = "Vivo T4 Lite 5G (Prism Blue, 128 GB)"
PASSWORD = "fake-smtp-" + uuid.uuid4().hex[:10]  # made up per run; only the fake server below knows it


class FakeSMTP(socketserver.ThreadingTCPServer):
    """A tiny SMTP server on 127.0.0.1 (EHLO, AUTH PLAIN, MAIL, RCPT, DATA, QUIT). No STARTTLS: smtp_mail allows a
    plain login only to a server on this computer. A refused login is answered with the password it got, like a badly
    written server, so a log line that copies the server's reply would leak it."""
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, password=PASSWORD):
        super().__init__(("127.0.0.1", 0), _SMTPHandler)
        self.password = password
        self.messages, self.logins, self.commands = [], [], []
        self.thread = threading.Thread(target=self.serve_forever, daemon=True)
        self.thread.start()

    @property
    def port(self):
        return self.server_address[1]

    def close(self):
        self.shutdown()
        self.server_close()


class _SMTPHandler(socketserver.StreamRequestHandler):
    def handle(self):
        srv = self.server

        def reply(text):
            self.wfile.write((text + "\r\n").encode())
            self.wfile.flush()

        reply("220 fake-smtp ready")
        while True:
            raw = self.rfile.readline()
            if not raw:
                return
            line = raw.decode("utf-8", "replace").rstrip("\r\n")
            verb = line.split(" ", 1)[0].upper()
            srv.commands.append(verb)
            if verb == "EHLO":
                reply("250-fake-smtp")
                reply("250 AUTH PLAIN")
            elif verb == "AUTH":
                parts = line.split(" ")
                token = parts[2] if len(parts) > 2 else ""
                if not token:
                    reply("334 ")
                    token = self.rfile.readline().decode().strip()
                _zid, user, password = base64.b64decode(token).decode("utf-8").split("\0")
                srv.logins.append(user)
                reply("235 2.7.0 Authentication successful" if password == srv.password
                      else f"535 5.7.8 rejected login {user} / {password}")
            elif verb == "DATA":
                reply("354 End data with <CR><LF>.<CR><LF>")
                chunks = []
                while True:
                    data = self.rfile.readline()
                    if data in (b".\r\n", b".\n", b""):
                        break
                    chunks.append(data[1:] if data.startswith(b"..") else data)
                srv.messages.append(email.message_from_bytes(b"".join(chunks)))
                reply("250 OK queued")
            elif verb == "QUIT":
                reply("221 Bye")
                return
            else:  # HELO, MAIL, RCPT, RSET, NOOP
                reply("250 OK")


def mail_env(port, **extra):
    return {"AUTOMATION_NOTIFICATION_EMAIL": "owner@example.com", "SMTP_HOST": "127.0.0.1", "SMTP_PORT": str(port),
            "SMTP_USER": "alerts@example.com", "SMTP_PASS": PASSWORD, **extra}


NO_MAIL = {"AUTOMATION_NOTIFICATION_EMAIL": "", "SMTP_HOST": "", "SMTP_USER": "", "SMTP_PASS": ""}


def scraper(price, url=URL, **listing):
    def run(store, payload, progress):
        return [{"url": url, "title": TITLE, "price_num": price, "in_stock": True, **listing}]
    return run


def body_of(msg):
    return msg.get_payload(decode=True).decode(msg.get_content_charset() or "utf-8")


def subject_of(msg):
    return str(make_header(decode_header(msg["Subject"])))


class _Base(unittest.TestCase):
    def setUp(self):
        os.environ["PRICE_WATCH_DIR"] = str(TEST_DIR)
        shutil.rmtree(TEST_DIR, ignore_errors=True)
        getattr(price_watch, "_attempted", {}).clear()
        self.smtp = FakeSMTP()
        self.env = patch.dict(os.environ, mail_env(self.smtp.port))
        self.env.start()

    def tearDown(self):
        self.env.stop()
        self.smtp.close()
        shutil.rmtree(TEST_DIR, ignore_errors=True)

    def watch(self, price=18999, url=URL, **kw):
        return price_watch.add_watch("flipkart", url, TITLE, price, **kw)


class EmailDeliveryTests(_Base):
    def test_drop_is_emailed_once_with_name_prices_and_percent_saved(self):
        self.watch(18999)
        self.assertEqual(price_watch.check_all(scraper(17499))["alerts"], 1)
        self.assertEqual(len(self.smtp.messages), 1)
        msg = self.smtp.messages[0]
        body, subject = body_of(msg), subject_of(msg)
        self.assertEqual(msg["To"], "owner@example.com")
        self.assertIn(TITLE, body)
        self.assertIn("Previous price: ₹18,999", body)
        self.assertIn("Current price: ₹17,499", body)
        self.assertIn("You save: ₹1,500 (7.9%)", body)
        self.assertIn(URL, body)
        self.assertIn("7.9%", subject)
        self.assertIn("₹17,499", subject)
        self.assertEqual(price_watch.list_alerts()[0]["notified"], "email sent")
        # the same price on the next checks: no new alert, no new e-mail
        price_watch.check_all(scraper(17499))
        price_watch.check_all(scraper(17499))
        self.assertEqual((len(price_watch.list_alerts()), len(self.smtp.messages)), (1, 1))

    def test_same_drop_is_not_emailed_again_after_a_restart(self):
        self.watch(18999)
        price_watch.check_all(scraper(17499))
        importlib.reload(price_watch)  # app restart: every in-memory state is gone, the database stays
        try:
            price_watch.check_all(scraper(18999))  # bounces back ...
            price_watch.check_all(scraper(17499))  # ... and drops to the same price again the same day
        finally:
            getattr(price_watch, "_attempted", {}).clear()
        self.assertEqual(len(price_watch.list_alerts()), 1)
        self.assertEqual(len(self.smtp.messages), 1)

    def test_failed_email_is_retried_on_the_next_check_and_sent_once(self):
        self.watch(18999)
        with patch.dict(os.environ, {"SMTP_PASS": "wrong-password"}):
            price_watch.check_all(scraper(17499))
        self.assertEqual(price_watch.list_alerts()[0]["notified"], "email failed")
        self.assertEqual(self.smtp.messages, [])
        price_watch.check_all(scraper(17499))  # no new drop; the waiting e-mail goes out now
        price_watch.check_all(scraper(17499))
        self.assertEqual(len(self.smtp.messages), 1)
        self.assertIn("Current price: ₹17,499", body_of(self.smtp.messages[0]))
        self.assertEqual(price_watch.list_alerts()[0]["notified"], "email sent")

    def test_failing_email_stops_after_three_attempts(self):
        self.watch(18999)
        with patch.dict(os.environ, {"SMTP_PASS": "wrong-password"}):
            for _ in range(6):
                price_watch.check_all(scraper(17499))
        self.assertEqual(len(self.smtp.logins), price_watch.EMAIL_MAX_ATTEMPTS)
        self.assertEqual(price_watch.list_alerts()[0]["notified"], "email failed")

    def test_alert_left_unsent_by_a_crash_is_sent_at_the_next_check(self):
        self.watch(18999)
        with patch.object(price_watch, "_deliver", return_value=""):  # the app stopped right after saving the alert
            price_watch.check_all(scraper(17499))
        self.assertEqual(self.smtp.messages, [])
        price_watch.check_all(scraper(17499))
        self.assertEqual(len(self.smtp.messages), 1)

    def test_smtp_password_is_never_logged_or_stored(self):
        secret = "Wrong-" + uuid.uuid4().hex[:10]
        records = []

        class Grab(logging.Handler):
            def emit(self, record):
                records.append(logging.Formatter("%(message)s").format(record))  # includes any traceback

        handler, root = Grab(level=logging.DEBUG), logging.getLogger()
        old_level = root.level
        root.addHandler(handler)
        root.setLevel(logging.DEBUG)
        try:
            self.watch(18999)
            with patch.dict(os.environ, {"SMTP_PASS": secret}):
                price_watch.check_all(scraper(17499))
        finally:
            root.removeHandler(handler)
            root.setLevel(old_level)
        self.assertEqual(self.smtp.logins, ["alerts@example.com"])  # the login really reached the server and failed
        logged = "\n".join(records)
        self.assertIn("email failed", logged.lower())
        self.assertNotIn(secret, logged)
        with price_watch._db().connection(price_watch._dbpath()) as conn:
            stored = " ".join(str(v) for row in conn.execute("SELECT * FROM notifications").fetchall() for v in tuple(row))
        self.assertNotIn(secret, stored)

    def test_password_is_not_sent_to_a_remote_server_without_encryption(self):
        self.watch(18999)
        with patch.object(smtp_mail, "is_local_host", return_value=False):
            price_watch.check_all(scraper(17499))
        self.assertNotIn("AUTH", self.smtp.commands)
        self.assertEqual(self.smtp.messages, [])
        self.assertEqual(price_watch.list_alerts()[0]["notified"], "email failed")

    def test_port_465_uses_ssl_and_verifies_the_certificate(self):
        server = MagicMock()
        server.__enter__.return_value = server
        with patch.dict(os.environ, {"SMTP_HOST": "smtp.example.com", "SMTP_PORT": "465"}), \
                patch("smtp_mail.smtplib.SMTP_SSL", return_value=server) as ssl_cls, \
                patch("smtp_mail.smtplib.SMTP") as plain_cls:
            smtp_mail.send(email.message_from_string("Subject: x\n\nhello"))
        plain_cls.assert_not_called()
        args, kwargs = ssl_cls.call_args
        self.assertEqual(args[:2], ("smtp.example.com", 465))
        self.assertTrue(kwargs["context"].check_hostname)
        server.login.assert_called_once_with("alerts@example.com", PASSWORD)
        server.send_message.assert_called_once()
        server.starttls.assert_not_called()

    def test_dashboard_test_email_uses_the_same_sender(self):
        client = tests_support.use_authed_client(app).test_client()
        r = client.post("/api/notifications/test")
        self.assertEqual((r.status_code, r.get_json()["sent"]), (200, True))
        self.assertEqual(len(self.smtp.messages), 1)
        self.assertEqual(self.smtp.messages[0]["To"], "owner@example.com")

    def test_without_email_settings_the_dashboard_still_gets_the_alert(self):
        client = tests_support.use_authed_client(app).test_client()
        app.config.update(TESTING=True)
        self.watch(18999)
        with patch.dict(os.environ, NO_MAIL):
            price_watch.check_all(scraper(17499))
            listed = client.get("/api/price-watch").get_json()
        self.assertEqual(self.smtp.commands, [])
        self.assertEqual(listed["email"], {"configured": False, "to": ""})
        alerts = client.get("/api/price-alerts").get_json()
        self.assertEqual(alerts["unread"], 1)
        alert = alerts["alerts"][0]
        self.assertEqual((alert["title"], alert["old_price"], alert["new_price"], alert["drop_percent"]),
                         (TITLE, 18999, 17499, 7.9))
        self.assertEqual(alert["notified"], "email not configured")
        self.assertEqual(client.get("/api/price-watch").get_json()["email"], {"configured": True, "to": "ow***@example.com"})


class ThresholdAndPriceTests(_Base):
    def test_target_only_watch_alerts_only_at_or_below_the_target(self):
        self.watch(18999, target_price=17000)
        price_watch.check_all(scraper(17500))  # dropped, but still above the target
        self.assertEqual(price_watch.list_alerts(), [])
        price_watch.check_all(scraper(16999))
        alerts = price_watch.list_alerts()
        self.assertEqual([(a["new_price"], a["target_reached"]) for a in alerts], [(16999, True)])
        self.assertEqual(len(self.smtp.messages), 1)
        self.assertIn("Target price reached", body_of(self.smtp.messages[0]))

    def test_price_text_with_the_mrp_next_to_it_is_not_glued_into_one_number(self):
        self.assertEqual(price_watch._price({"price": "₹18,999₹24,999"}), 18999.0)
        self.assertEqual(price_watch._price({"price": "₹17,499.50 M.R.P. ₹21,999"}), 17499.5)
        self.assertIsNone(price_watch._price({"price": "Currently unavailable"}))
        self.assertIsNone(price_watch._price({"price_num": True}))
        self.watch(18999)
        price_watch.check_all(lambda s, p, cb: [{"url": URL, "title": TITLE, "price": "₹17,499₹21,999"}])
        self.assertEqual(price_watch.list_watches()[0]["last_price"], 17499)

    def test_one_broken_watch_does_not_stop_the_others(self):
        broken = self.watch(18999)
        self.watch(18999, url=URL2)
        real_store = price_watch._store_check

        def store(watch, alert, seen):
            if watch["id"] == broken["id"]:
                raise RuntimeError("database is locked")
            return real_store(watch, alert, seen)

        with patch.object(price_watch, "_store_check", side_effect=store):
            result = price_watch.check_all(lambda s, p, cb: [{"url": URL, "price_num": 17000},
                                                               {"url": URL2, "price_num": 17000}])
        self.assertEqual((result["checked"], result["alerts"], result["errors"]), (2, 1, 1))
        self.assertEqual(len(self.smtp.messages), 1)
        self.assertFalse(price_watch.is_checking())


class SchedulerTests(_Base):
    def _set(self, watch_id, **cols):
        with price_watch._db().transaction(price_watch._dbpath()) as conn:
            for col, value in cols.items():
                conn.execute(f"UPDATE price_watches SET {col} = ? WHERE id = ?", (value, watch_id))

    def test_due_watches_follow_the_interval_and_survive_a_restart(self):
        w = self.watch(18999)
        now = datetime.now()
        self.assertEqual(price_watch.due_watch_ids(30, now), [])  # just added
        self.assertEqual(price_watch.due_watch_ids(30, now + timedelta(minutes=31)), [w["id"]])
        self._set(w["id"], last_checked=(now - timedelta(minutes=10)).strftime("%Y-%m-%d %H:%M:%S"))
        self.assertEqual(price_watch.due_watch_ids(30, now), [])
        self._set(w["id"], last_checked=(now - timedelta(hours=5)).strftime("%Y-%m-%d %H:%M:%S"))
        self.assertEqual(price_watch.due_watch_ids(30, now), [w["id"]])  # checked long ago (app was closed): due now

    def test_a_watch_whose_check_crashed_is_not_retried_every_minute(self):
        w = self.watch(18999)
        self._set(w["id"], created_at="2026-01-01 00:00:00")
        with patch.object(price_watch, "_store_check", side_effect=RuntimeError("disk full")):
            price_watch.check_all(scraper(17000), only_ids=[w["id"]])
        self.assertEqual(price_watch.due_watch_ids(30), [])

    def test_scheduler_survives_errors_and_checks_only_due_watches(self):
        calls, stop, done = [], threading.Event(), threading.Event()

        def fake_check_all(*args, **kwargs):
            calls.append(kwargs.get("only_ids"))
            if len(calls) == 1:
                raise RuntimeError("boom")
            if len(calls) >= 3:
                done.set()
            return {"status": "done"}

        with patch.object(price_watch, "check_all", side_effect=fake_check_all), \
                patch.object(price_watch, "due_watch_ids", return_value=["w1"]):
            thread = price_watch.start_scheduler(30, first_delay_s=0, tick_s=0.01, stop=stop)
            self.assertTrue(done.wait(5))
            stop.set()
            thread.join(5)
        self.assertFalse(thread.is_alive())
        self.assertEqual(calls[:3], [["w1"]] * 3)

    def test_scheduler_does_nothing_when_no_watch_is_due(self):
        stop, ticks = threading.Event(), []

        def due(*_a, **_k):
            ticks.append(1)
            if len(ticks) >= 5:
                stop.set()
            return []

        with patch.object(price_watch, "check_all") as check_all, patch.object(price_watch, "due_watch_ids", side_effect=due):
            thread = price_watch.start_scheduler(30, first_delay_s=0, tick_s=0.01, stop=stop)
            thread.join(5)
        check_all.assert_not_called()
        self.assertGreaterEqual(len(ticks), 5)

    def test_first_check_after_start_does_not_wait_a_whole_interval(self):
        self.assertLessEqual(price_watch.SCHEDULER_FIRST_DELAY_S, 5 * 60)
        self.assertLessEqual(price_watch.SCHEDULER_TICK_S, 60)


if __name__ == "__main__":
    unittest.main()
