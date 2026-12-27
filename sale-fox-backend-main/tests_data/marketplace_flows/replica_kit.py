"""Shared kit for the marketplace replica-proof tests (test_market_flows_*.py, 27 Dec 2026).

Every page under tests_data/marketplace_flows/ is HAND-WRITTEN and SYNTHETIC: it copies only the element ids, names,
labels and button wordings the app's code looks for; all names, numbers and addresses are made up. Pages are served by
a local server bound to 127.0.0.1 and opened in a headless Chrome that resolves no other host, so no store is contacted.
Ports (server, chromedriver, Chrome's devtools) are taken from this helper's own band, 6450-6499; each test module
passes its own sub-band so modules can run side by side: address 6450-6457, edges 6458-6464, cards 6465-6479,
Samsung 6480-6499."""
import functools
import http.server
import os
import socket
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent
PORT_BAND = (6450, 6500)
_real_sleep = time.sleep


def fast_sleep(seconds):
    """Stand-in for time.sleep inside the app code: real waits are capped so a replica test stays quick."""
    _real_sleep(min(float(seconds or 0), 0.05))


def free_port(band=PORT_BAND, exclude=()):
    for port in range(*band):
        if port in exclude:
            continue
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            s.bind(("127.0.0.1", port))
            return port
        except OSError:
            continue
        finally:
            s.close()
    raise RuntimeError(f"no free port in {band}")


class _Quiet(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *a):  # noqa: D401 - keep test output clean
        pass

    def end_headers(self):
        self.send_header("Cache-Control", "no-store")
        super().end_headers()


def start_server(directory, handler=_Quiet, band=PORT_BAND):
    """Serve `directory` on 127.0.0.1 at a free port of the band; returns (server, base_url)."""
    for _ in range(10):
        port = free_port(band)
        try:
            srv = http.server.ThreadingHTTPServer(("127.0.0.1", port), functools.partial(handler, directory=str(directory)))
            break
        except OSError:
            continue
    else:
        raise RuntimeError("could not bind the replica server")
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, f"http://127.0.0.1:{port}"


def chrome(width=1400, height=1000, band=PORT_BAND):
    """Headless Chrome; chromedriver and the devtools port both from the band; every host except 127.0.0.1 unresolvable."""
    from selenium import webdriver
    from selenium.webdriver.chrome.service import Service
    last = None
    for _ in range(5):
        devtools = free_port(band)
        o = webdriver.ChromeOptions()
        for a in ("--headless=new", f"--window-size={width},{height}", "--no-first-run", "--disable-extensions",
                  "--host-resolver-rules=MAP * ~NOTFOUND , EXCLUDE 127.0.0.1", f"--remote-debugging-port={devtools}"):
            o.add_argument(a)
        try:
            return webdriver.Chrome(options=o, service=Service(port=free_port(band, exclude=(devtools,))))
        except Exception as exc:  # noqa: BLE001  (a port taken between the check and the start: try the next one)
            last = exc
    raise last


class Engine:
    """The few engine attributes the address / payment helpers read (logs collected as (level, message))."""

    def __init__(self, brand="Amazon", account=1, chosen=None, **ctx):
        self.brand = brand
        self.logs = []
        self.run_context = {"account": account, **ctx}
        if chosen is not None:
            self.run_context["delivery_address"] = chosen
        self.state = {"logs": []}
        self.imported_cards = []

    def log(self, message, level="INFO"):
        self.logs.append((level, str(message)))
        self.state["logs"].append(str(message))

    def said(self, words):
        return any(words in m for _, m in self.logs)


def skip_browser():
    return bool(os.environ.get("SKIP_BROWSER_TESTS"))
