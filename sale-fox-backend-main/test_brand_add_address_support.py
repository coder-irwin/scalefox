"""27 Dec 2026 (Phase B): shared helpers for the test_brand_add_address_* modules (no tests here).

Headless Chrome and the local replica server run on ports picked from 6400-6449 (this build's test range; never
9400-9899 / 12001-14600 or the app's 5077). Every outside address is blocked in Chrome (host-resolver-rules), so the
synthetic pages under tests_data/brand/ are all that is ever loaded: no store is contacted, nothing is paid."""
import functools
import http.server
import socket
import threading

PORTS = range(6400, 6450)
_used = set()
_lock = threading.Lock()


def free_port() -> int:
    """A port in 6400-6449 that nothing listens on now (and that this process has not handed out)."""
    with _lock:
        for p in PORTS:
            if p in _used:
                continue
            s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            try:
                s.bind(("127.0.0.1", p))
            except OSError:
                continue
            finally:
                s.close()
            _used.add(p)
            return p
    raise RuntimeError("no free port in 6400-6449 for the replica tests")


def release(*ports) -> None:
    with _lock:
        for p in ports:
            _used.discard(p)


def serve(handler_cls, directory):
    """The replica pages from `directory` on 127.0.0.1:<port in 6400-6449>. Returns (server, base_url, port)."""
    handler = functools.partial(handler_cls, directory=str(directory))
    port = free_port()
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", port), handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, f"http://127.0.0.1:{port}", port


class QuietHandler(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *a):
        pass


def chrome():
    """Headless Chrome; chromedriver and Chrome's DevTools both on ports from 6400-6449. Returns (driver, ports)."""
    from selenium import webdriver
    from selenium.webdriver.chrome.service import Service
    driver_port, devtools_port = free_port(), free_port()
    o = webdriver.ChromeOptions()
    for a in ("--headless=new", "--window-size=1400,1000", f"--remote-debugging-port={devtools_port}",
              "--host-resolver-rules=MAP * ~NOTFOUND , EXCLUDE 127.0.0.1"):
        o.add_argument(a)
    d = webdriver.Chrome(options=o, service=Service(port=driver_port))
    d.set_page_load_timeout(30)
    return d, (driver_port, devtools_port)
