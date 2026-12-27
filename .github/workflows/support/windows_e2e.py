#!/usr/bin/env python3
"""Windows end-to-end release job (release.yml `windows-e2e`, windows-latest; Windows audit 27 Dec, option 1).

  python .github/workflows/support/windows_e2e.py --repo . --tag v1.2.3 --work "%RUNNER_TEMP%\\Rāj Kumar Tëst"
      [--prev-tag v1.2.2 | --prev-tag none]

--prev-tag: the release step 5 updates FROM (it is installed first). Pass the previous PUBLISHED release: a git tag
whose release run never published (e.g. v1.0.0) is not a version any user has installed. 'none' skips step 5 (the
tag itself is installed first). Default: the newest older vX.Y.Z git tag that has installer/install.py.

What it proves, on a real Windows runner, with the code of the tag being released:
  1  install through the PUBLISHED-release path: installer\\bootstrap_windows.ps1 (no-Python path: pinned uv, private
     Python 3.12) installs the newest published release from a local fake api.github.com into a folder whose path
     has spaces and non-ASCII letters (SCALEFOX_HOME / SCALEFOX_DATA_DIR under --work)
  2  the app starts and answers /health; the dashboard and its JS are served (text/javascript, also when the
     registry says .js = text/plain); api_token is restricted with icacls
  3  people, store profiles, an address and a dummy card are saved through the API (token header)
  4  the replica checkout tests run with the INSTALLED interpreter and the INSTALLED code (venv-<tag>, releases\\<tag>)
     in ci.yml's own test environment (run_tests.isolated_env); 0 tests run / all skipped is a failure
  5  in-app update previous -> tag (POST /api/update/apply, the detached updater; only when a previous release exists
     whose updater honours SCALEFOX_GITHUB_API) - data intact
  6  two broken releases through the in-app update: one fails the self-test (refused), one fails /health after the
     switch (rolled back) - app healthy on the old version, data intact; each must fail the INTENDED way
     (update_status.json: state failed, result.step selftest / health, rolled_back, reason text)
  7  install_windows.bat repair run, then install_windows.bat --uninstall: code removed, data kept
Report only (never fails the run): startup time to /health, RAM / CPU of launcher, app and the app's Chrome at idle
and right after step 4, install + data folder sizes -> job summary + artifacts/resources.json.
Autostart (the scheduled task) stays off here (--no-autostart): the in-app update must see the fake-GitHub variables,
which a scheduled task would not pass on. The scheduled-task path is the install-gate job (release_e2e.py) and the
task probe (task_end_probe.py). Nothing opens a store: the replica tests use local pages and headless Chrome.
Safety: refuses to run outside GitHub Actions unless --allow-local; ports below 5199 are refused.
"""
from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from release_e2e import (BROKEN_IMPORT_MESSAGE, break_health_after_switch, break_import,  # noqa: E402
                         kill_by_path, resolve_prev_tag)  # same broken releases / skip rules as the gate
from run_tests import isolated_env  # noqa: E402  (step 4 runs the tests in CI's own test environment)

WIN = os.name == "nt"
SEMVER = re.compile(r"^v(\d+)\.(\d+)\.(\d+)$")
FAKE_REPO = "coder-irwin/scalefox"
REPLICA_MODULES = ("test_checkout_states_replica", "test_amazon_sheet_press_replica", "test_card_fill",
                   "test_card_fill_amazon_croma", "test_select_all_and_cod_guard")
HEALTH_TIMEOUT = 240
UPDATE_TIMEOUT = 1800
RESULTS: list[tuple[str, str, str]] = []


class Fail(Exception):
    pass


def log(msg: str) -> None:
    print(f"[win-e2e {time.strftime('%H:%M:%S')}] {msg}", flush=True)


def run(cmd: list, cwd=None, env=None, timeout: int = 1800, check: bool = True, log_to: Path | None = None,
        stdin=subprocess.DEVNULL) -> subprocess.CompletedProcess:
    cmd = [str(c) for c in cmd]
    log("+ " + " ".join(cmd))
    proc = subprocess.run(cmd, cwd=cwd, env=env, timeout=timeout, text=True, encoding="utf-8", errors="replace",
                          stdout=subprocess.PIPE, stderr=subprocess.STDOUT, stdin=stdin)
    out = proc.stdout or ""
    if log_to:
        log_to.parent.mkdir(parents=True, exist_ok=True)
        with open(log_to, "a", encoding="utf-8") as fh:
            fh.write(f"\n$ {' '.join(cmd)}\n{out}\n[exit {proc.returncode}]\n")
    print("\n".join(out.splitlines()[-60:]), flush=True)
    if check and proc.returncode:
        raise Fail(f"exit {proc.returncode}: {' '.join(cmd[:4])}")
    return proc


def git(repo: Path, *args: str, binary: bool = False):
    out = subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True)
    return out.stdout if binary else out.stdout.decode("utf-8", "replace").strip()


# ------------------------------------------------------------------ releases served by a fake api.github.com
def tag_tuple(tag: str) -> tuple:
    m = SEMVER.match(tag)
    if not m:
        raise Fail(f"not a release tag vX.Y.Z: {tag}")
    return tuple(int(x) for x in m.groups())


def previous_release(repo: Path, tag: str) -> str | None:
    tags = [t for t in git(repo, "tag", "--list", "v*.*.*").splitlines() if SEMVER.match(t)]
    older = sorted((t for t in tags if tag_tuple(t) < tag_tuple(tag)), key=tag_tuple, reverse=True)
    for t in older:
        if subprocess.run(["git", "cat-file", "-e", f"{t}:installer/install.py"], cwd=repo).returncode == 0:
            return t
    return None


def resolve_prev(repo: Path, tag: str, wanted: str) -> tuple[str | None, str]:
    """--prev-tag -> (release to install first and update FROM, '' | why step 5 is skipped). Same rules and words
    as the install gate's scenario A (release_e2e.resolve_prev_tag): '' = previous_release(), 'none' = skip,
    a release not older than `tag` = skip. A named release that is not a git tag with an installer fails the run
    instead of silently skipping the update test."""
    prev, skip = resolve_prev_tag(wanted, tag, lambda: previous_release(repo, tag))
    if prev and (wanted or "").strip() and subprocess.run(
            ["git", "cat-file", "-e", f"{prev}:installer/install.py"], cwd=repo, stderr=subprocess.DEVNULL).returncode:
        raise Fail(f"--prev-tag {prev}: no such git tag with installer/install.py (checkout needs fetch-depth: 0)")
    return prev, skip


def updater_honours_fake_github(repo: Path, tag: str) -> bool:
    out = subprocess.run(["git", "show", f"{tag}:updater/update.py"], cwd=repo, capture_output=True)
    return out.returncode == 0 and b"SCALEFOX_GITHUB_API" in out.stdout


def tarball_of_tag(repo: Path, tag: str) -> bytes:
    sha = git(repo, "rev-parse", "--short", f"{tag}^{{commit}}")
    return git(repo, "archive", "--format=tar.gz", f"--prefix={FAKE_REPO.replace('/', '-')}-{sha}/", tag, binary=True)


def mutated_tarball(base: bytes, version: str, mutate) -> bytes:
    """A GitHub-style tarball: `base` with VERSION = version and `mutate(tree)` applied (never a real tag)."""
    scratch = Path(tempfile.mkdtemp(prefix=f"mutate-{version}-", dir=os.environ.get("RUNNER_TEMP") or None))
    try:
        with tarfile.open(fileobj=io.BytesIO(base), mode="r:gz") as tf:
            tf.extractall(scratch, filter="data") if hasattr(tarfile, "data_filter") else tf.extractall(scratch)
        top = next(p for p in scratch.iterdir() if p.is_dir())
        (top / "VERSION").write_text(version.lstrip("v") + "\n", encoding="utf-8")
        mutate(top)
        buf = io.BytesIO()
        with tarfile.open(fileobj=buf, mode="w:gz") as out:
            out.add(str(top), arcname=top.name)
        return buf.getvalue()
    finally:
        shutil.rmtree(scratch, ignore_errors=True)


class FakeGitHub:
    """/repos/<repo>/releases/latest, /releases/tags/<tag>, /tarball/<tag> on 127.0.0.1 (records every path)."""

    def __init__(self, port: int):
        self.latest: str | None = None
        self.tarballs: dict[str, bytes] = {}
        self.requests: list[str] = []
        gh = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):  # noqa: N802
                gh.requests.append(self.path)
                base = f"/repos/{FAKE_REPO}"
                body, ctype = None, "application/json"
                rel = lambda t: json.dumps({"tag_name": t, "name": t, "draft": False, "prerelease": False}).encode()  # noqa: E731
                if self.path == base + "/releases/latest" and gh.latest:
                    body = rel(gh.latest)
                elif self.path.startswith(base + "/releases/tags/"):
                    t = self.path.rsplit("/", 1)[1]
                    body = rel(t) if t in gh.tarballs else None
                elif self.path.startswith(base + "/tarball/"):
                    body, ctype = gh.tarballs.get(self.path.rsplit("/", 1)[1]), "application/gzip"
                self.send_response(200 if body is not None else 404)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(body or b"")))
                self.end_headers()
                if body:
                    self.wfile.write(body)

            def log_message(self, *a):
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.api = f"http://127.0.0.1:{self.server.server_address[1]}"

    def publish(self, tag: str, body: bytes) -> None:
        self.tarballs[tag] = body
        self.latest = tag
        log(f"fake GitHub: {tag} is now the newest published release")


# ------------------------------------------------------------------ the installed app
class App:
    def __init__(self, work: Path, port: int, gh: FakeGitHub):
        self.work, self.port, self.gh = work, port, gh
        self.home, self.data = work / "Scalefox", work / "ScalefoxData"
        self.logs = work / "artifacts"

    def env(self) -> dict:
        env = {k: v for k, v in os.environ.items() if k not in ("VIRTUAL_ENV", "PYTHONPATH", "PYTHONHOME")}
        env.update({"SCALEFOX_HOME": str(self.home), "SCALEFOX_DATA_DIR": str(self.data),
                    "SCALEFOX_PORT": str(self.port), "SCALEFOX_GITHUB_API": self.gh.api,
                    "SCALEFOX_GITHUB_REPO": FAKE_REPO, "SCALEFOX_DESKTOP_DIR": str(self.work / "Desktop"),
                    "PYTHONUNBUFFERED": "1"})
        env.pop("PYTHONUTF8", None)  # the installer scripts must set UTF-8 mode themselves
        return env

    def url(self, path: str) -> str:
        return f"http://127.0.0.1:{self.port}{path}"

    def token(self) -> str:
        return (self.data / "api_token").read_text(encoding="utf-8").strip()

    def request(self, method: str, path: str, body=None, timeout: float = 20.0):
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(self.url(path), data=data, method=method,
                                     headers={"X-SaleFox-Token": self.token(), "Content-Type": "application/json"})
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        try:
            with opener.open(req, timeout=timeout) as r:
                return r.status, r.headers, r.read()
        except urllib.error.HTTPError as e:
            return e.code, e.headers, e.read()

    def get_json(self, path: str) -> dict:
        code, _h, body = self.request("GET", path)
        if code != 200:
            raise Fail(f"GET {path} -> {code}: {body[:300]!r}")
        return json.loads(body.decode("utf-8"))

    def health(self) -> tuple[int, dict]:
        try:
            with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(self.url("/health"), timeout=4) as r:
                return r.status, json.loads(r.read().decode("utf-8") or "{}")
        except Exception:  # noqa: BLE001 - starting / restarting
            return 0, {}

    def wait_health(self, version: str | None = None, timeout: int = HEALTH_TIMEOUT) -> None:
        end, last = time.time() + timeout, (0, {})
        while time.time() < end:
            last = self.health()
            if last[0] == 200 and (version is None or str(last[1].get("version", "")).lstrip("v") == version.lstrip("v")):
                return
            time.sleep(2)
        raise Fail(f"/health on {self.port} not 200{' with ' + version if version else ''} in {timeout}s: {last}")

    def current(self) -> str:
        """As launcher.py current_release: the `current` symlink (macOS / Linux local runs), else current.txt (Windows)."""
        link, txt = self.home / "current", self.home / "current.txt"
        if link.is_symlink():
            return Path(os.path.realpath(link)).name
        return txt.read_text(encoding="utf-8").strip() if txt.is_file() else ""

    @staticmethod
    def _venv_python(venv: Path, windowed: bool) -> Path:
        if WIN:
            return venv / "Scripts" / ("pythonw.exe" if windowed else "python.exe")
        return venv / "bin" / "python"  # local runs of single steps on macOS / Linux (tests)

    def python(self, tag: str, windowed: bool = False) -> Path:
        return self._venv_python(self.home / f"venv-{tag}", windowed)

    def launcher_python(self, windowed: bool = False) -> Path:
        return self._venv_python(self.home / "launcher-venv", windowed)

    def stop(self) -> None:
        run([self.launcher_python(), self.home / "launcher.py", "--stop"], env=self.env(), timeout=180, check=False,
            log_to=self.logs / "launcher-stop.log")

    def start_launcher(self) -> None:
        # Windows: DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP, as the installer starts it
        kwargs: dict = {"creationflags": 0x00000008 | 0x00000200} if WIN else {"start_new_session": True}
        subprocess.Popen([str(self.launcher_python(windowed=True)), str(self.home / "launcher.py")], cwd=self.home,
                         env=self.env(), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL, close_fds=True, **kwargs)


def step(name: str):
    def deco(fn):
        def wrapper(*a, **kw):
            log(f"=== {name}")
            try:
                out = fn(*a, **kw)
            except Exception as exc:  # noqa: BLE001
                RESULTS.append((name, "FAIL", str(exc)[:500]))
                log(f"FAIL {name}: {exc}")
                raise
            RESULTS.append((name, "PASS", out if isinstance(out, str) else ""))
            return out
        return wrapper
    return deco


# ------------------------------------------------------------------ steps
@step("1 install the published release with bootstrap_windows.ps1 (path with spaces + non-ASCII)")
def install(app: App, repo: Path, expect: str) -> str:
    run(["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File",
         repo / "installer" / "bootstrap_windows.ps1", "--no-autostart", "--no-browser", "--port", app.port],
        cwd=repo, env=app.env(), timeout=2400, log_to=app.logs / "install.log")
    if app.current() != expect:
        raise Fail(f"current.txt is {app.current()!r}, expected {expect}")
    app.wait_health(expect)
    if not any(p.endswith(f"/tarball/{expect}") for p in app.gh.requests):
        raise Fail(f"the installer did not download {expect} from the (fake) published releases: {app.gh.requests}")
    return f"{expect} installed under {app.home}"


@step("2 dashboard, JS content type (also with a text/plain registry entry), token ACL")
def check_served(app: App) -> str:
    code, headers, body = app.request("GET", "/")
    if code != 200 or b"<script" not in body:
        raise Fail(f"GET / -> {code}")
    scripts = re.findall(rb'src="(/[^"]+\.js)"', body)
    if not scripts:
        raise Fail("index.html names no .js file")
    js = scripts[0].decode()

    def js_type() -> str:
        c, h, _b = app.request("GET", js)
        if c != 200:
            raise Fail(f"GET {js} -> {c}")
        return (h.get("Content-Type") or "").split(";")[0].strip()

    first = js_type()
    if first != "text/javascript":
        raise Fail(f"{js} served as {first!r}")
    # the registry overrides Python's mimetypes on Windows: force the bad value, restart the app, check again
    key = r"HKCU\Software\Classes\.js"
    run(["reg", "add", key, "/v", "Content Type", "/d", "text/plain", "/f"], log_to=app.logs / "registry.log")
    try:
        app.stop()
        t0 = time.monotonic()
        app.start_launcher()
        app.wait_health()
        RESOURCES["startup_to_health_s"] = round(time.monotonic() - t0, 1)  # launcher start -> /health 200
        forced = js_type()
    finally:
        run(["reg", "delete", key, "/v", "Content Type", "/f"], check=False, log_to=app.logs / "registry.log")
    if forced != "text/javascript":
        raise Fail(f"with .js = text/plain in the registry the dashboard JS is served as {forced!r} (blank dashboard)")
    acl = run(["icacls", app.data / "api_token"], check=False, log_to=app.logs / "icacls.log").stdout or ""
    for broad in ("Everyone", "BUILTIN\\Users", "Authenticated Users"):
        if broad in acl:
            raise Fail(f"api_token is readable by {broad}: {acl}")
    return f"{js}: text/javascript (also with the registry forced to text/plain); api_token ACL restricted"


SEED_ADDRESS = {"name": "Rāj Kumar Tëst", "mobile": "+91 90000 00001", "house": "Flat 1, Test Tower",
                "area": "Samplepur Road", "landmark": "near the test market", "city": "New Delhi", "state": "delhi",
                "pincode": "110001", "type": "home"}
SENTINELS = {"ci-sentinel/notes.txt": "windows e2e sentinel - must survive every update and rollback\n",
             "chrome-profiles/flipkart/account_1/ci-sentinel.txt": "profile folders are never touched by updates\n"}


@step("3 seed people, profiles, address and a dummy card through the API")
def seed(app: App) -> str:
    calls = [("PUT", "/api/setup/profiles/flipkart", {"profiles": [{"account": 1, "login": "9876543210",
                                                                    "label": "Rāj"}]}),
             ("PUT", "/api/setup/profiles/amazon", {"profiles": [{"account": 1, "login": "9876543210"}]}),
             ("POST", "/api/setup/addresses", SEED_ADDRESS),
             ("PUT", "/api/setup/cards", {"cards": [{"name": "Test User", "number": "4111111111111111",
                                                     "expiry": "12/35"}]}),
             ("POST", "/api/setup/people", {"name": "Rāj Kumar", "phone": "9876543210",
                                            "email": "raj.kumar@example.com", "links": {"flipkart": 1}})]
    for method, path, body in calls:
        code, _h, out = app.request(method, path, body)
        if code != 200:
            raise Fail(f"{method} {path} -> {code}: {out[:300]!r}")
    for rel, text in SENTINELS.items():
        p = app.data / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")
    state = records(app)
    if state["profiles"] < 2 or state["cards"] < 1 or not state["addresses"] or not state["people"]:
        raise Fail(f"seeded data not visible in the API: {state}")
    # 4111 1111 1111 1111 is a published test number: the app keeps it for test runs only (account_setup
    # list_cards test_only / unified_automation._is_test_card) - releases before that flag do not send the key
    cards = app.get_json("/api/setup/overview").get("cards") or []
    seeded = [c for c in cards if c.get("last4") == "1111"]
    if not seeded:
        raise Fail(f"the seeded card (last 4 = 1111) is not listed: {cards}")
    if "test_only" in seeded[0] and seeded[0]["test_only"] is not True:
        raise Fail(f"the published test card number is offered like a real card: {seeded[0]}")
    return json.dumps({**state, "card_test_only": seeded[0].get("test_only", "not reported by this release")})


def records(app: App) -> dict:
    ov = app.get_json("/api/setup/overview")
    addresses = app.get_json("/api/setup/addresses").get("addresses") or []
    people = app.get_json("/api/setup/people").get("people") or []
    return {"profiles": int((ov.get("progress") or ov.get("steps") or {}).get("profiles") or 0),
            "cards": int((ov.get("progress") or ov.get("steps") or {}).get("cards") or 0),
            "addresses": sorted(a.get("id", "") for a in addresses),
            "people": sorted(p.get("id", "") for p in people)}


def data_digest(app: App) -> dict:
    out = {}
    for rel in SENTINELS:
        out[rel] = hashlib.sha256((app.data / rel).read_bytes()).hexdigest()
    out["api_token"] = hashlib.sha256((app.data / "api_token").read_bytes()).hexdigest()
    out["records"] = records(app)
    return out


@step("4 replica checkout tests with the INSTALLED interpreter and code")
def replica_tests(app: App, tag: str) -> str:
    release = app.home / "releases" / tag / "sale-fox-backend-main"
    modules = [m for m in REPLICA_MODULES if (release / f"{m}.py").is_file()]
    if not modules:
        raise Fail(f"no replica test modules in {release}")
    scratch = app.work / "replica-run"
    shutil.rmtree(scratch, ignore_errors=True)
    # exactly the environment the backend shards of ci.yml run these modules in (run_tests.isolated_env: scratch
    # HOME / USERPROFILE with the Windows shell folders Chrome needs, scratch SCALEFOX_* / SALEFOX_* paths - never
    # the installed app's data - and AUTOMATION_CHECKOUT_DISABLED='' like the app's default), plus UTF-8 mode as in
    # ci.yml. Removed: anything that would make the INSTALLED interpreter load other code (VIRTUAL_ENV,
    # PYTHONPATH, PYTHONHOME) and SKIP_BROWSER_TESTS, which would turn every replica test off.
    env = isolated_env(scratch)
    for k in ("SKIP_BROWSER_TESTS", "VIRTUAL_ENV", "PYTHONPATH", "PYTHONHOME", "SCALEFOX_GITHUB_API",
              "SCALEFOX_GITHUB_REPO"):
        env.pop(k, None)
    env.update({"PYTHONUTF8": "1", "TEMP": str(scratch / "tmp"), "TMP": str(scratch / "tmp"),
                "TMPDIR": str(scratch / "tmp"), "SCALEFOX_PORT": str(app.port + 50)})  # never the installed app's port
    (scratch / "tmp").mkdir(parents=True, exist_ok=True)
    proc = run([app.python(tag), "-m", "unittest", "-v", *modules], cwd=release, env=env, timeout=2400, check=False,
               log_to=app.logs / "replica-tests.log")
    if proc.returncode:
        raise Fail(f"replica tests failed with the installed interpreter (see replica-tests.log): {modules}")
    out = proc.stdout or ""
    ran = int((re.findall(r"Ran (\d+) tests?", out) or ["0"])[-1])
    skipped = int((re.findall(r"skipped=(\d+)", out) or ["0"])[-1])
    if ran == 0 or skipped >= ran:
        raise Fail(f"replica tests did not really run ({ran} ran, {skipped} skipped; see replica-tests.log)")
    return f"{ran} tests ({skipped} skipped) in {', '.join(modules)} passed with {app.python(tag)}"


def read_shared(path: Path) -> str:
    """Read a file without blocking the updater's os.replace() of it. Python's open() on Windows does not grant
    FILE_SHARE_DELETE, so a replace that lands while we hold the file fails - and update.py _write_status swallows
    that OSError, i.e. the final 'ok' / 'failed' status could be lost and this script would wait for nothing."""
    if not WIN:
        return path.read_text(encoding="utf-8")
    import ctypes
    import msvcrt
    from ctypes import wintypes
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.CreateFileW.restype = wintypes.HANDLE
    k32.CreateFileW.argtypes = (wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID, wintypes.DWORD,
                                wintypes.DWORD, wintypes.HANDLE)
    handle = k32.CreateFileW(str(path), 0x80000000, 0x1 | 0x2 | 0x4, None, 3, 0x80, None)  # GENERIC_READ, share all
    if handle in (None, ctypes.c_void_p(-1).value):
        raise OSError(ctypes.get_last_error(), "CreateFileW failed", str(path))
    with open(msvcrt.open_osfhandle(handle, os.O_RDONLY), "r", encoding="utf-8") as fh:
        return fh.read()


def in_app_update(app: App, expect_state: tuple, what: str) -> dict:
    """POST /api/update/apply (202 {started, pid, message}), then wait for <install root>/update_status.json
    (update.py Layout.status_file) to reach a final state: _finish writes 'ok' | 'refused' (busy etc.) | 'failed'
    (self-test failure, and a failed switch / health that was rolled back: result.rolled_back = true)."""
    status_file = app.home / "update_status.json"
    before = status_file.stat().st_mtime_ns if status_file.exists() else 0
    code, _h, body = app.request("POST", "/api/update/apply", {})
    if code != 202:
        raise Fail(f"{what}: POST /api/update/apply -> {code}: {body[:300]!r}")
    log(f"{what}: update started {body[:200]!r}")
    end, st, seen = time.time() + UPDATE_TIMEOUT, {}, ""
    while time.time() < end:
        try:
            changed = status_file.exists() and status_file.stat().st_mtime_ns != before
            st = json.loads(read_shared(status_file)) if changed else st
        except (OSError, ValueError):  # mid-replace / half-written: read again next round
            changed = False
        if changed and isinstance(st, dict):
            now = f"{st.get('state')} {st.get('step')} {st.get('percent')}% {st.get('message')}"
            if now != seen:
                log(f"{what}: {now}")
                seen = now
            if st.get("state") in ("ok", "failed", "refused"):
                if st["state"] not in expect_state:
                    raise Fail(f"{what}: update ended {st['state']!r} ({st.get('message')}), expected {expect_state}")
                return st
        time.sleep(3)
    raise Fail(f"{what}: the in-app update did not finish within {UPDATE_TIMEOUT}s (last status: {st})")


def process_rows() -> list:
    """[{ProcessId, CommandLine}] of every process (Windows: CIM; elsewhere: ps, for local runs and tests)."""
    if not WIN:
        raw = subprocess.run(["ps", "-axww", "-o", "pid=,command="], capture_output=True, text=True,
                             errors="replace", timeout=60).stdout
        rows = []
        for line in raw.splitlines():
            pid, _, cmd = line.strip().partition(" ")
            if pid.isdigit():
                rows.append({"ProcessId": int(pid), "CommandLine": cmd})
        return rows
    # UTF-8 out: the install root has non-ASCII letters (cp1252 / OEM console output would turn them into "?")
    ps = ("[Console]::OutputEncoding = [Text.Encoding]::UTF8; "
          "Get-CimInstance Win32_Process | Select-Object ProcessId,CommandLine | ConvertTo-Json -Compress")
    raw = subprocess.run(["powershell", "-NoProfile", "-Command", ps], capture_output=True, text=True,
                         encoding="utf-8", errors="replace", timeout=120).stdout.lstrip("\ufeff") or "[]"
    rows = json.loads(raw)
    return rows if isinstance(rows, list) else [rows]


def leftover_selftest_processes(app: App) -> list:
    rows = process_rows()
    # update.py starts the self-test server as `<home>\venv-<tag>\Scripts\python.exe -c SERVE_SNIPPET` with cwd =
    # the release (the sandbox <home>\selftest\<tag> is only its data folder, never on the command line); the live
    # app is `python ... app.py`. So: a process under the install root running SERVE_SNIPPET ('import app as _m').
    home = str(app.home).lower()
    return [r for r in rows if home in (r.get("CommandLine") or "").lower()
            and "import app" in (r.get("CommandLine") or "")]


@step("5 in-app update previous -> tag (detached updater), data intact")
def update_to_tag(app: App, tag: str, tarball: bytes) -> str:
    before = data_digest(app)
    app.gh.publish(tag, tarball)
    st = in_app_update(app, ("ok",), f"update to {tag}")
    result = st.get("result") or {}
    if not result.get("changed") or result.get("to") != tag:  # 'ok' is also "Already up to date"
        raise Fail(f"the update ended ok without switching to {tag}: {st.get('message')}")
    app.wait_health(tag)
    if app.current() != tag:
        raise Fail(f"current.txt is {app.current()!r} after the update, expected {tag}")
    after = data_digest(app)
    if after != before:
        raise Fail(f"data changed by the update: before={before} after={after}")
    left = leftover_selftest_processes(app)
    if left:
        raise Fail(f"self-test processes left running: {left}")
    return f"{st.get('message', '')}"


# (kind, builder, expected update_status.json result: step, rolled_back, text in reason) - update.py _apply_locked:
# a self-test failure is 'failed' at step selftest, nothing switched; a bad /health after the switch is 'failed' at
# step health with rolled_back true. Anything else (e.g. 'refused' because something looked busy, or a SyntaxError
# from a bad builder) means the broken release was NOT tested and fails this step.
def broken_cases(port: int) -> list:
    return [("fails the self-test (import error)", break_import, ("selftest", False, BROKEN_IMPORT_MESSAGE)),
            ("fails /health after the switch", break_health_after_switch(port), ("health", True, "503"))]


def broken_problem(st: dict, expect: tuple) -> str:
    """'' when the final update status is the intended failure, else what is wrong."""
    step_, rolled_back, reason = expect
    result = st.get("result") or {}
    if st.get("state") != "failed":
        return f"update ended {st.get('state')!r} ({st.get('message')}), expected 'failed'"
    if (result.get("step"), bool(result.get("rolled_back"))) != (step_, rolled_back):
        return (f"failed at step {result.get('step')!r} rolled_back={result.get('rolled_back')}, expected step "
                f"{step_!r} rolled_back={rolled_back}: {str(result.get('reason'))[:400]!r}")
    if reason not in str(result.get("reason") or ""):
        return f"failed at {step_} for another reason (expected {reason!r}): {str(result.get('reason'))[:400]!r}"
    return ""


@step("6 broken releases through the in-app update: refused / rolled back, data intact")
def broken_updates(app: App, tag: str, tarball: bytes) -> str:
    major, minor, patch = tag_tuple(tag)
    notes = []
    for n, (kind, mutate, expect) in enumerate(broken_cases(app.port), start=1):
        bad = f"v{major}.{minor}.{patch + n}"
        before = data_digest(app)
        app.gh.publish(bad, mutated_tarball(tarball, bad, mutate))
        st = in_app_update(app, ("failed", "refused", "ok"), f"broken {bad} ({kind})")
        problem = broken_problem(st, expect)
        if problem:
            raise Fail(f"broken {bad} ({kind}) was not refused the intended way: {problem}")
        app.wait_health(tag)
        if app.current() != tag:
            raise Fail(f"after broken {bad}: current.txt is {app.current()!r}, expected {tag}")
        after = data_digest(app)
        if after != before:
            raise Fail(f"after broken {bad}: data changed: before={before} after={after}")
        left = leftover_selftest_processes(app)
        if left:
            raise Fail(f"after broken {bad}: self-test processes left running: {left}")
        notes.append(f"{bad} {kind}: failed at {expect[0]}, rolled_back={expect[1]}")
    app.gh.latest = tag  # leave the app up to date
    return "; ".join(notes)


@step("7 install_windows.bat repair, then --uninstall keeps the data")
def repair_and_uninstall(app: App, repo: Path, tag: str) -> str:
    bat = repo / "installer" / "install_windows.bat"
    with open(os.devnull, "rb") as nul:  # the .bat ends with `pause`
        run(["cmd.exe", "/c", bat, "--no-autostart", "--no-browser", "--port", str(app.port)], cwd=repo,
            env=app.env(), timeout=1800, log_to=app.logs / "repair.log", stdin=nul)
    app.wait_health(tag)
    before = {rel: (app.data / rel).read_bytes() for rel in SENTINELS}
    token = (app.data / "api_token").read_bytes()
    with open(os.devnull, "rb") as nul:
        run(["cmd.exe", "/c", bat, "--uninstall"], cwd=repo, env=app.env(), timeout=600,
            log_to=app.logs / "uninstall.log", stdin=nul)
    if app.health()[0] == 200:
        raise Fail("the app still answers after --uninstall")
    leftovers = sorted(str(p.relative_to(app.home)) for p in app.home.rglob("*")) if app.home.exists() else []
    if any(not p.startswith(("python", "bin")) for p in leftovers):  # audit P2-6: the running python\ may stay
        raise Fail(f"install root not removed: {leftovers[:20]}")
    if (app.data / "api_token").read_bytes() != token or any((app.data / r).read_bytes() != b
                                                              for r, b in before.items()):
        raise Fail("data root changed by --uninstall")
    return f"code removed (leftovers: {len(leftovers)} files under python\\ or bin\\), data kept"


# ------------------------------------------------------------------ resource measurement (report only)
# Owner priority 28 Dec: end users have 16 GB RAM / 512 GB disk Windows laptops. Measured, never judged: any error
# here is logged and the run goes on.
RESOURCES: dict = {}
PS_PROCESSES = ("[Console]::OutputEncoding = [Text.Encoding]::UTF8; $cpu = @{}; "
                "Get-Process | ForEach-Object { $cpu[$_.Id] = $_.TotalProcessorTime.TotalSeconds }; "
                "Get-CimInstance Win32_Process | ForEach-Object { [pscustomobject]@{ pid = $_.ProcessId; "
                "ppid = $_.ParentProcessId; name = $_.Name; cmd = $_.CommandLine; ws = $_.WorkingSetSize; "
                "cpu = $cpu[[int]$_.ProcessId] } } | ConvertTo-Json -Compress")


def _cpu_seconds(text: str) -> float:
    """ps TIME ([dd-]hh:mm:ss, mm:ss.ss) -> seconds."""
    days, _, rest = text.rpartition("-")
    total = 0.0
    for part in rest.split(":"):
        total = total * 60 + float(part or 0)
    return total + (int(days) * 86400 if days else 0)


def process_table() -> list:
    """[{pid, ppid, name, cmd, ws (bytes), cpu (seconds)}] of every process."""
    if WIN:
        raw = subprocess.run(["powershell", "-NoProfile", "-Command", PS_PROCESSES], capture_output=True, text=True,
                             encoding="utf-8", errors="replace", timeout=120).stdout.lstrip("\ufeff") or "[]"
        rows = json.loads(raw)
        return [{**r, "ws": int(r.get("ws") or 0), "cpu": float(r.get("cpu") or 0.0)}
                for r in (rows if isinstance(rows, list) else [rows])]
    raw = subprocess.run(["ps", "-axww", "-o", "pid=,ppid=,rss=,time=,command="], capture_output=True, text=True,
                         errors="replace", timeout=60).stdout
    rows = []
    for line in raw.splitlines():
        parts = line.split(None, 4)
        if len(parts) == 5 and parts[0].isdigit():
            rows.append({"pid": int(parts[0]), "ppid": int(parts[1]), "ws": int(parts[2]) * 1024,
                         "cpu": _cpu_seconds(parts[3]), "cmd": parts[4], "name": Path(parts[4].split()[0]).name})
    return rows


def app_processes(rows: list, roots: tuple) -> dict:
    """pid -> row for every process started from the install / data root (launcher, app, updater, the app's Chrome
    with its profile under the data root) and all their descendants, labelled launcher / chrome / app."""
    needles = tuple(str(r).lower() for r in roots)
    chosen = {r["pid"]: r for r in rows if any(n in (r.get("cmd") or "").lower() for n in needles)}
    grew = True
    while grew:
        grew = False
        for r in rows:
            if r["pid"] not in chosen and r.get("ppid") in chosen:
                chosen[r["pid"]] = r
                grew = True
    for r in chosen.values():
        text = f"{r.get('name') or ''} {r.get('cmd') or ''}".lower()
        r["role"] = "chrome" if "chrome" in text else ("launcher" if "launcher.py" in text else "app")
    return chosen


def tree_size(root: Path) -> int:
    total = 0
    for dirpath, _dirs, files in os.walk(root):
        for f in files:
            try:
                total += os.lstat(os.path.join(dirpath, f)).st_size
            except OSError:
                pass
    return total


def measure_resources(app: App, label: str, window: float = 10.0) -> None:
    """RAM (working set) and CPU % (over `window` seconds, % of one core) per role, plus folder sizes; stored in
    RESOURCES[label]. Report only."""
    try:
        first = app_processes(process_table(), (app.home, app.data))
        time.sleep(window)
        second = app_processes(process_table(), (app.home, app.data))
        roles: dict = {}
        for pid, r in second.items():
            g = roles.setdefault(r["role"], {"processes": 0, "working_set_mb": 0.0, "cpu_percent": 0.0})
            g["processes"] += 1
            g["working_set_mb"] = round(g["working_set_mb"] + r["ws"] / 2**20, 1)
            if pid in first:
                g["cpu_percent"] = round(g["cpu_percent"] + 100 * max(0.0, r["cpu"] - first[pid]["cpu"]) / window, 1)
        RESOURCES[label] = {"roles": roles,
                            "total_working_set_mb": round(sum(r["ws"] for r in second.values()) / 2**20, 1),
                            "install_root_mb": round(tree_size(app.home) / 2**20, 1),
                            "data_root_mb": round(tree_size(app.data) / 2**20, 1)}
        log(f"resources {label}: {json.dumps(RESOURCES[label])}")
    except Exception as exc:  # noqa: BLE001 - report only
        RESOURCES[label] = {"error": str(exc)[:300]}
        log(f"warn: resource measurement {label} failed: {exc}")


def resources_markdown() -> str:
    if not RESOURCES:
        return ""
    lines = ["", "### Resources (report only; 16 GB / 512 GB target laptops)", "",
             "| when | role | processes | RAM (working set) MB | CPU % of one core |", "|---|---|---|---|---|"]
    for label, m in RESOURCES.items():
        if not isinstance(m, dict) or "roles" not in m:
            lines.append(f"| {label} | {m if not isinstance(m, dict) else m.get('error', m)} | | | |")
            continue
        for role, g in sorted(m["roles"].items()):
            lines.append(f"| {label} | {role} | {g['processes']} | {g['working_set_mb']} | {g['cpu_percent']} |")
        lines.append(f"| {label} | disk | | install root {m['install_root_mb']} MB, data root {m['data_root_mb']} MB | |")
    return "\n".join(lines) + "\n"


def collect(app: App) -> None:
    dest = app.logs
    dest.mkdir(parents=True, exist_ok=True)
    for src in (app.home / "installer.log", app.home / "update_status.json", app.data / "logs"):
        try:
            if src.is_dir():
                shutil.copytree(src, dest / "data-logs", dirs_exist_ok=True)
            elif src.is_file():
                shutil.copy2(src, dest / src.name)
        except OSError as exc:
            log(f"warn: could not copy {src}: {exc}")
    for name, cmd in (("excludedportrange.txt", ["netsh", "interface", "ipv4", "show", "excludedportrange",
                                                  "protocol=tcp"]),
                      ("powercfg-requests.txt", ["powercfg", "/requests"]),
                      ("processes.json", ["powershell", "-NoProfile", "-Command",
                                          "[Console]::OutputEncoding = [Text.Encoding]::UTF8; "
                                          "Get-CimInstance Win32_Process | Select-Object ProcessId,ParentProcessId,"
                                          "Name,CommandLine | ConvertTo-Json -Compress"])):
        try:
            out = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace",
                                 timeout=120).stdout
            (dest / name).write_text(out, encoding="utf-8")
        except (OSError, subprocess.SubprocessError) as exc:
            log(f"warn: {name}: {exc}")
    (dest / "gh-requests.txt").write_text("\n".join(app.gh.requests), encoding="utf-8")
    (dest / "resources.json").write_text(json.dumps(RESOURCES, indent=1), encoding="utf-8")


def summary() -> str:
    lines = ["## Windows E2E", "", "| Step | Result | Detail |", "|---|---|---|"]
    lines += [f"| {n} | {r} | {d.replace('|', '/')} |" for n, r, d in RESULTS]
    return "\n".join(lines) + "\n" + resources_markdown()


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--repo", default=".")
    ap.add_argument("--tag", required=True)
    ap.add_argument("--work", required=True, help="scratch folder; use a path with spaces and non-ASCII letters")
    ap.add_argument("--port", type=int, default=5199)
    ap.add_argument("--allow-local", action="store_true")
    ap.add_argument("--prev-tag", default="",
                    help="release to install first and update FROM in step 5 (the previous PUBLISHED release); "
                         "'none' skips step 5; default: the newest older git tag with installer/install.py")
    a = ap.parse_args()
    for stream in (sys.stdout, sys.stderr):  # the work path has non-ASCII letters; the runner console is cp1252
        stream.reconfigure(encoding="utf-8", errors="replace")
    if not WIN:
        print("windows_e2e.py runs on Windows only")
        return 2
    if os.environ.get("GITHUB_ACTIONS") != "true" and not a.allow_local:
        print("refusing to run outside GitHub Actions (it installs an app); pass --allow-local on a throwaway VM")
        return 2
    if a.port < 5199:
        print("ports below 5199 are refused")
        return 2
    repo, work = Path(a.repo).resolve(), Path(a.work)
    tag_tuple(a.tag)
    if (repo / "VERSION").read_text(encoding="utf-8").strip() != a.tag.lstrip("v"):
        print(f"VERSION in {repo} does not match {a.tag}")
        return 2
    work.mkdir(parents=True, exist_ok=True)
    # port 0 = any free port: <port>+100 is the updater's first self-test port (update.py SELFTEST_PORT_OFFSET)
    gh = FakeGitHub(0)
    app = App(work, a.port, gh)
    code = 0
    try:
        this = tarball_of_tag(repo, a.tag)
        prev, prev_skip = resolve_prev(repo, a.tag, a.prev_tag)
        prev_ok = bool(prev) and updater_honours_fake_github(repo, prev)
        if prev and not prev_ok:
            prev_skip = f"SKIP: the previous release {prev} has no updater that honours SCALEFOX_GITHUB_API"
        log(f"release under test {a.tag}; update-from-previous: {prev if prev_ok else prev_skip}")
        first = prev if prev_ok else a.tag
        gh.publish(first, tarball_of_tag(repo, first) if first != a.tag else this)
        install(app, repo, first)  # 1 and 2 are prerequisites: without an installed, served app nothing else runs
        check_served(app)

        def ensure_up():
            # an earlier step may have left the app down; that step is already a FAIL - start it again so the
            # next step is still judged on its own (one Windows round shows every broken step, not only the first)
            if app.health()[0] != 200:
                log("note: app not answering; starting the launcher again before the next step")
                app.start_launcher()
                app.wait_health()

        later = [lambda: seed(app),
                 lambda: measure_resources(app, "idle after install + seed"),
                 (lambda: update_to_tag(app, a.tag, this)) if prev_ok else
                 (lambda: RESULTS.append(("5 in-app update previous -> tag", "SKIP", prev_skip))),
                 lambda: replica_tests(app, a.tag),
                 lambda: measure_resources(app, "right after the replica checkout tests"),
                 lambda: broken_updates(app, a.tag, this),
                 lambda: repair_and_uninstall(app, repo, a.tag)]
        for fn in later:
            try:
                ensure_up()
            except Exception as exc:  # noqa: BLE001
                RESULTS.append(("app could not be started again before the next step", "FAIL", str(exc)[:500]))
                code = 1
                break
            try:
                fn()
            except Exception as exc:  # noqa: BLE001 - recorded by @step; go on with the next step
                log(f"FAILED (continuing with the next step): {exc}")
                code = 1
    except Exception as exc:  # noqa: BLE001 - every failure is reported in the summary
        log(f"FAILED: {exc}")
        code = 1
    finally:
        collect(app)
        text = summary()
        print(text)
        if os.environ.get("GITHUB_STEP_SUMMARY"):
            with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as fh:
                fh.write(text)
        if app.home.exists() and (app.home / "launcher.py").exists():
            app.stop()
        kill_by_path(work)  # anything still running from the scratch install (app, updater, self-test, Chrome)
        gh.server.shutdown()
    return code


if __name__ == "__main__":
    sys.exit(main())
