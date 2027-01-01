"""Imported by tests: a fixed test token and a Flask test client that sends it (tests never touch the real data root)."""
import os
os.environ.setdefault("ORDER_TRACKING_AFTER_ORDER", "0")  # 17 Dec 2026: no store reads from tests

os.environ.setdefault("SALEFOX_API_TOKEN", "test-token-for-unit-tests")
os.environ.setdefault("SALEFOX_RATE_LIMIT", "0")
os.environ.setdefault("AUTOMATION_CHECKOUT_DISABLED", "")  # 16 Dec 2026 (#33): tests mirror the live app (Croma on)
os.environ.setdefault("PORT", "5077")
import tempfile  # noqa: E402
# 27 Dec 2026 (public app): every default data path (app_paths) lands in a throwaway data root, never the real one
os.environ.setdefault("SALEFOX_DATA_DIR", tempfile.mkdtemp(prefix="salefox_data_"))
# 28 Dec 2026 (secret_store): tests never use the real macOS login Keychain or ~/.config key: a throwaway key file
# (Windows keeps DPAPI for this user, which writes nothing to disk)
os.environ.setdefault("SALEFOX_SECRET_KEY_FILE", os.path.join(tempfile.mkdtemp(prefix="salefox_key_"), "secret.key"))
os.environ.setdefault("SALEFOX_PROFILE_BLOCKS_OFF", "1")  # bulk tests start clean; test_profile_blocks turns it on
os.environ.setdefault("SALEFOX_PROFILE_BLOCKS", os.path.join(tempfile.mkdtemp(prefix="salefox_blocks_"), "blocks.json"))
os.environ.setdefault("SALEFOX_DAILY_REPORT_AT", "off")  # tests never start the nightly report
# 31 Dec 2026: the plain-Chrome sign-in window (account_setup) starts a real Chrome; tests that mock the engine get the
# usual window, test_plain_signin_1231 turns it on itself
os.environ.setdefault("SCALEFOX_PLAIN_SIGNIN", "0")
os.environ.setdefault("SCALEFOX_SEARCH_PIN_CHECK", "0")  # 31 Dec 2026: the search PIN check contacts stores
# 28 Dec 2026 (v1.0.4 release run, Linux unit shard 1): every Flask app a test builds started one background queue
# runner per store; with SALEFOX_MULTI_USER=1 (test_multi_user_queue) those threads popped the test's queued Buy
# between its enqueue and its GET. Tests get no background queue / maintenance threads unless they ask for one
# (test_h18_background_loops_mocked_sleep removes this to start a real runner).
os.environ.setdefault("SALEFOX_NO_QUEUE_THREAD", "1")
os.environ.setdefault("SALEFOX_JOURNAL_DIR", tempfile.mkdtemp(prefix="salefox_journal_"))  # 18 Dec 2026: tests never write data/journal
os.environ.setdefault("SALEFOX_EVIDENCE_DIR", tempfile.mkdtemp(prefix="salefox_evidence_"))
os.environ.setdefault("SALEFOX_STORE_ANSWERS", os.path.join(tempfile.mkdtemp(prefix="salefox_answers_"), "answers.json"))
# 18 Dec 2026 (#17): an order with no chosen address is refused when the address book has entries; tests never read
# the real address book (data/delivery_addresses.json), so they start with an empty one
os.environ.setdefault("SALEFOX_ADDRESSES", os.path.join(tempfile.mkdtemp(prefix="salefox_addresses_"), "addresses.json"))

from flask.testing import FlaskClient  # noqa: E402
import socketserver  # noqa: E402


class ReplicaServer(socketserver.ThreadingTCPServer):
    """Local server for saved store pages opened in headless Chrome (27 Dec 2026, Windows CI): one thread per
    connection (a single-threaded server stalls on Chrome's idle preconnect socket: 'Timed out receiving message
    from renderer'), daemon threads (closing never waits on such a socket), and no reverse DNS lookup of 127.0.0.1
    at bind time (http.server.HTTPServer calls socket.getfqdn before it listens)."""
    daemon_threads = True
    allow_reuse_address = True


class AuthedClient(FlaskClient):
    def open(self, *args, **kwargs):
        headers = dict(kwargs.pop("headers", None) or {})
        headers.setdefault("X-SaleFox-Token", os.environ["SALEFOX_API_TOKEN"])
        kwargs["headers"] = headers
        kwargs.setdefault("base_url", "http://127.0.0.1:5077")
        return super().open(*args, **kwargs)


def use_authed_client(app):
    app.test_client_class = AuthedClient
    return app


def reset_order_store(csv_path) -> None:
    """Remove a test's order CSV AND the SQLite file derived from it (db.db_path), so each test starts empty."""
    from pathlib import Path
    import db
    csv_path = Path(csv_path)
    csv_path.unlink(missing_ok=True)
    base = csv_path.with_suffix(".sqlite3")
    for suffix in ("", "-wal", "-shm"):
        Path(str(base) + suffix).unlink(missing_ok=True)
    db._initialised.discard(str(base))


def without_local_origins(text: str) -> str:
    """28 Dec 2026 (release check run 7, macOS): 'the CVV 456 is never logged' failed because the replica server's
    random port was 49456 ('payment page opened (http://127.0.0.1:49456/...)'). Leak checks of short secrets run on
    the text with the tests' own local server addresses (127.0.0.1 / localhost + port) replaced; nothing else changes."""
    import re
    return re.sub(r"(?:https?://)?(?:127\.0\.0\.1|localhost|\[::1\]):\d+", "<local-test-server>", str(text))


# 1 Jan 2027 (v1.0.15 release run, Windows backend 4/6): a headless Chrome of test_store_refusal_at_pay did not START
# on the runner ("session not created from disconnected: unable to connect to renderer"); the same test passed in two
# trial runs and locally. Tests that start a real Chrome (about 90 files call webdriver.Chrome) get one that retries a
# failed START up to 3 times. Only start-up errors of Chrome itself are retried, never a test's own failure; the app
# is not affected (only tests import this module).
_CHROME_START_FLAKES = ("unable to connect to renderer", "chrome not reachable", "devtoolsactiveport",
                        "cannot connect to chrome", "chrome failed to start", "session not created from disconnected",
                        "session not created: chrome instance exited")


def _chrome_start_flake(exc: BaseException) -> bool:
    text = str(exc).lower()
    return any(s in text for s in _CHROME_START_FLAKES)


def _retrying_chrome() -> None:
    try:
        from selenium import webdriver
        from selenium.common.exceptions import WebDriverException
    except ImportError:
        return
    base = webdriver.Chrome
    if getattr(base, "_sfx_start_retry", False) or not isinstance(base, type):
        return
    import time as _time

    class Chrome(base):  # noqa: D401 - same class, start retried
        _sfx_start_retry = True

        def __init__(self, *args, **kwargs):
            for attempt in range(3):
                try:
                    super().__init__(*args, **kwargs)
                    return
                except WebDriverException as exc:  # selenium quits its half-started driver before raising
                    if attempt == 2 or not _chrome_start_flake(exc):
                        raise
                    _time.sleep(2 + 3 * attempt)

    Chrome.__name__ = Chrome.__qualname__ = base.__name__
    Chrome.__module__ = base.__module__
    webdriver.Chrome = Chrome


_retrying_chrome()
