#!/usr/bin/env python3
"""Windows end-to-end release job (release.yml `windows-e2e`, windows-latest; Windows audit 27 Dec, option 1).

  python .github/workflows/support/windows_e2e.py --repo . --tag v1.2.3 --work "%RUNNER_TEMP%\\Rāj Kumar Tëst"

What it proves, on a real Windows runner, with the code of the tag being released:
  1  install through the PUBLISHED-release path: installer\\bootstrap_windows.ps1 (no-Python path: pinned uv, private
     Python 3.12) installs the newest published release from a local fake api.github.com into a folder whose path
     has spaces and non-ASCII letters (SCALEFOX_HOME / SCALEFOX_DATA_DIR under --work)
  2  the app starts and answers /health; the dashboard and its JS are served (text/javascript, also when the
     registry says .js = text/plain); api_token is restricted with icacls
  3  people, store profiles, an address and a dummy card are saved through the API (token header)
  4  the replica checkout tests run with the INSTALLED interpreter and the INSTALLED code (venv-<tag>, releases\\<tag>)
  5  in-app update previous -> tag (POST /api/update/apply, the detached updater; only when a previous release exists
     whose updater honours SCALEFOX_GITHUB_API) - data intact
  6  two broken releases through the in-app update: one fails the self-test (refused), one fails /health after the
     switch (rolled back) - app healthy on the old version, data intact
  7  install_windows.bat repair run, then install_windows.bat --uninstall: code removed, data kept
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
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from release_e2e import HEALTH_BREAK, break_import  # noqa: E402  (same broken releases as the install gate)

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


def tarball_of_tag(repo: Path, tag: str) -> bytes:
    sha = git(repo, "rev-parse", "--short", f"{tag}^{{commit}}")
    return git(repo, "archive", "--format=tar.gz", f"--prefix={FAKE_REPO.replace('/', '-')}-{sha}/", tag, binary=True)


def mutated_tarball(base: bytes, version: str, mutate) -> bytes:
    """A GitHub-style tarball: `base` with VERSION = version and `mutate(tree)` applied (never a real tag)."""
    scratch = Path(os.environ.get("RUNNER_TEMP") or Path.cwd()) / f"mutate-{version}-{time.time_ns()}"
    with tarfile.open(fileobj=io.BytesIO(base), mode="r:gz") as tf:
        tf.extractall(scratch, filter="data") if hasattr(tarfile, "data_filter") else tf.extractall(scratch)
    top = next(p for p in scratch.iterdir() if p.is_dir())
    (top / "VERSION").write_text(version.lstrip("v") + "\n", encoding="utf-8")
    mutate(top)
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as out:
        out.add(str(top), arcname=top.name)
    shutil.rmtree(scratch, ignore_errors=True)
    return buf.getvalue()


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
        self.api = f"http://127.0.0.1:{port}"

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
        f = self.home / "current.txt"
        return f.read_text(encoding="utf-8").strip() if f.is_file() else ""

    def python(self, tag: str, windowed: bool = False) -> Path:
        return self.home / f"venv-{tag}" / "Scripts" / ("pythonw.exe" if windowed else "python.exe")

    def launcher_python(self, windowed: bool = False) -> Path:
        return self.home / "launcher-venv" / "Scripts" / ("pythonw.exe" if windowed else "python.exe")

    def stop(self) -> None:
        run([self.launcher_python(), self.home / "launcher.py", "--stop"], env=self.env(), timeout=180, check=False,
            log_to=self.logs / "launcher-stop.log")

    def start_launcher(self) -> None:
        flags = 0x00000008 | 0x00000200  # DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP, as the installer starts it
        subprocess.Popen([str(self.launcher_python(windowed=True)), str(self.home / "launcher.py")], cwd=self.home,
                         env=self.env(), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL, close_fds=True, creationflags=flags)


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
        app.start_launcher()
        app.wait_health()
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
    return json.dumps(state)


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
    for sub in ("home", "data", "tmp"):
        (scratch / sub).mkdir(parents=True, exist_ok=True)
    env = {k: v for k, v in os.environ.items() if not k.startswith(("SCALEFOX_", "SALEFOX_"))}
    env.update({"HOME": str(scratch / "home"), "USERPROFILE": str(scratch / "home"), "TEMP": str(scratch / "tmp"),
                "TMP": str(scratch / "tmp"), "SALEFOX_DATA_DIR": str(scratch / "data"),
                "SALEFOX_EVIDENCE_DIR": str(scratch / "data" / "evidence"), "AUTOMATION_BROWSER_MODE": "background",
                "SALEFOX_NO_QUEUE_THREAD": "1", "PYTHONUTF8": "1", "PYTHONDONTWRITEBYTECODE": "1",
                "STORE_HEALTH_INTERVAL_HOURS": "0", "PRICE_WATCH_INTERVAL_MIN": "0",
                "ORDER_TRACKING_INTERVAL_HOURS": "0", "ORDER_TRACKING_AFTER_ORDER": "0",
                "SALEFOX_DAILY_REPORT_AT": "off",
                "SE_CACHE_PATH": str(Path(os.environ.get("USERPROFILE", str(Path.home()))) / ".cache" / "selenium")})
    proc = run([app.python(tag), "-m", "unittest", "-v", *modules], cwd=release, env=env, timeout=2400, check=False,
               log_to=app.logs / "replica-tests.log")
    if proc.returncode:
        raise Fail(f"replica tests failed with the installed interpreter (see replica-tests.log): {modules}")
    ran = re.findall(r"Ran (\d+) tests?", proc.stdout or "")
    return f"{ran[-1] if ran else '?'} tests in {', '.join(modules)} passed with {app.python(tag)}"


def in_app_update(app: App, expect_state: tuple, what: str) -> dict:
    status_file = app.home / "update_status.json"
    before = status_file.stat().st_mtime_ns if status_file.exists() else 0
    code, _h, body = app.request("POST", "/api/update/apply", {})
    if code != 202:
        raise Fail(f"{what}: POST /api/update/apply -> {code}: {body[:300]!r}")
    end = time.time() + UPDATE_TIMEOUT
    while time.time() < end:
        if status_file.exists() and status_file.stat().st_mtime_ns != before:
            try:
                st = json.loads(status_file.read_text(encoding="utf-8"))
            except ValueError:
                st = {}
            if st.get("state") in ("ok", "failed", "refused"):
                if st["state"] not in expect_state:
                    raise Fail(f"{what}: update ended {st['state']!r} ({st.get('message')}), expected {expect_state}")
                return st
        time.sleep(3)
    raise Fail(f"{what}: the in-app update did not finish within {UPDATE_TIMEOUT}s")


def leftover_selftest_processes(app: App) -> list:
    ps = "Get-CimInstance Win32_Process | Select-Object ProcessId,CommandLine | ConvertTo-Json -Compress"
    raw = subprocess.run(["powershell", "-NoProfile", "-Command", ps], capture_output=True, text=True,
                         encoding="utf-8", errors="replace", timeout=120).stdout.lstrip("﻿") or "[]"
    rows = json.loads(raw)
    rows = rows if isinstance(rows, list) else [rows]
    needle = str(app.home / "selftest").lower()
    return [r for r in rows if needle in (r.get("CommandLine") or "").lower()]


@step("5 in-app update previous -> tag (detached updater), data intact")
def update_to_tag(app: App, tag: str, tarball: bytes) -> str:
    before = data_digest(app)
    app.gh.publish(tag, tarball)
    st = in_app_update(app, ("ok",), f"update to {tag}")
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


@step("6 broken releases through the in-app update: refused / rolled back, data intact")
def broken_updates(app: App, tag: str, tarball: bytes) -> str:
    major, minor, patch = tag_tuple(tag)
    notes = []
    for n, (kind, mutate, states) in enumerate((
            ("fails the self-test (import error)", break_import, ("failed", "refused")),
            ("fails /health after the switch", lambda t: _break_health(t, app.port), ("failed",))), start=1):
        bad = f"v{major}.{minor}.{patch + n}"
        before = data_digest(app)
        app.gh.publish(bad, mutated_tarball(tarball, bad, mutate))
        st = in_app_update(app, states, f"broken {bad} ({kind})")
        app.wait_health(tag)
        if app.current() != tag:
            raise Fail(f"after broken {bad}: current.txt is {app.current()!r}, expected {tag}")
        after = data_digest(app)
        if after != before:
            raise Fail(f"after broken {bad}: data changed: before={before} after={after}")
        result = st.get("result") or {}
        notes.append(f"{bad} {kind}: {st['state']}, rolled_back={result.get('rolled_back')}")
    app.gh.latest = tag  # leave the app up to date
    return "; ".join(notes)


def _break_health(tree: Path, port: int) -> None:
    app_py = tree / "sale-fox-backend-main" / "app.py"
    text = app_py.read_text("utf-8")
    anchor = '\nif __name__ == "__main__":'
    if anchor not in text:
        raise Fail("app.py has no __main__ block to insert the broken /health before")
    app_py.write_text(text.replace(anchor, "\n" + HEALTH_BREAK.format(port=port) + anchor.lstrip("\n"), 1),
                      encoding="utf-8")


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
                                          "Get-CimInstance Win32_Process | Select-Object ProcessId,ParentProcessId,"
                                          "Name,CommandLine | ConvertTo-Json -Compress"])):
        try:
            out = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace",
                                 timeout=120).stdout
            (dest / name).write_text(out, encoding="utf-8")
        except (OSError, subprocess.SubprocessError) as exc:
            log(f"warn: {name}: {exc}")
    (dest / "gh-requests.txt").write_text("\n".join(app.gh.requests), encoding="utf-8")


def summary() -> str:
    lines = ["## Windows E2E", "", "| Step | Result | Detail |", "|---|---|---|"]
    lines += [f"| {n} | {r} | {d.replace('|', '/')} |" for n, r, d in RESULTS]
    return "\n".join(lines) + "\n"


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--repo", default=".")
    ap.add_argument("--tag", required=True)
    ap.add_argument("--work", required=True, help="scratch folder; use a path with spaces and non-ASCII letters")
    ap.add_argument("--port", type=int, default=5199)
    ap.add_argument("--allow-local", action="store_true")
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
    work.mkdir(parents=True, exist_ok=True)
    gh = FakeGitHub(a.port + 100)
    app = App(work, a.port, gh)
    code = 0
    try:
        this = tarball_of_tag(repo, a.tag)
        prev = previous_release(repo, a.tag)
        prev_ok = bool(prev) and "SCALEFOX_GITHUB_API" in git(repo, "show", f"{prev}:updater/update.py")
        if prev and not prev_ok:
            log(f"previous release {prev} has an updater without SCALEFOX_GITHUB_API: in-app update step skipped")
        first = prev if prev_ok else a.tag
        gh.publish(first, tarball_of_tag(repo, first) if first != a.tag else this)
        install(app, repo, first)
        check_served(app)
        seed(app)
        if prev_ok:
            update_to_tag(app, a.tag, this)
        else:
            RESULTS.append(("5 in-app update previous -> tag", "SKIP",
                            f"no previous release with a fake-GitHub-aware updater (previous: {prev or 'none'})"))
        replica_tests(app, a.tag)
        broken_updates(app, a.tag, this)
        repair_and_uninstall(app, repo, a.tag)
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
    return code


if __name__ == "__main__":
    sys.exit(main())
