#!/usr/bin/env python3
"""Windows release gate: the CLIENT's own install and update paths, end to end (release.yml windows-e2e legs
`setup` and `from-vX.Y.Z`; pipeline audit G4, 29 Dec 2026). Runs on windows-latest only.

  python windows_setup_e2e.py setup       --repo . --tag vX.Y.Z --assets <dir> --work <dir> [--port 5199]
  python windows_setup_e2e.py update-from --from-tag v1.0.3 --repo . --tag vX.Y.Z --assets <dir> --work <dir>

<assets> = the release assets of THIS run (release_assets.py: Scalefox-vX.Y.Z.zip / .tar.gz, Scalefox-Setup.bat,
SHA256SUMS) - the exact files `publish` uploads afterwards.

A Windows user whose name has a space: everything runs under C:\\Users\\First Last\\ (--profile; default
<work>\\Users\\First Last\\) - USERPROFILE, LOCALAPPDATA,
APPDATA, TEMP, TMP, Desktop, Downloads - so the install root (%LOCALAPPDATA%\\Scalefox), the data root
(%LOCALAPPDATA%\\ScalefoxData), Setup's %LOCALAPPDATA%\\ScalefoxSetup, INSTALL_WINDOWS.bat's %TEMP%\\scalefox-source
and the updater's self-test all get the client's kind of path, with the DEFAULT folders (no SCALEFOX_HOME /
SCALEFOX_DATA_DIR). Python is hidden from PATH (and the py launcher pointed at a missing version), so the installer
takes the client's no-Python path (bootstrap_windows.ps1: pinned uv + private Python); which path it really took is
reported. Why not a real second Windows account: the scheduled task the installer registers is an "at logon,
interactive" task of the user who installs; a second account made with `net user` has no logged-on session on the
runner, so its task could never start - it would test a setup no client has. The runner's own account with these
folders keeps the real task (started by schtasks, restarted by the updater) and the client's folder names.

setup leg (the code of this commit, through a local fake github.com / api.github.com that serves this run's assets):
  S1  the REAL Scalefox-Setup.bat (the published bytes) from <profile>\\Downloads: newest release -> checksum verified
      against SHA256SUMS -> INSTALL_WINDOWS.bat -> /health = the tag, current.txt, scheduled task "Scalefox" exists,
      runs and points to the install root, desktop link opens the app's address
  S2  a tampered download (SHA256SUMS does not match) -> Setup.bat stops, nothing installed or changed
  S3  Setup.bat v9.9.9 (not a published release) -> stops, nothing changed
  S4  Setup.bat <tag> --no-browser ... (the version pin): asks for that release only, repair keeps the data
  S5  INSTALL_WINDOWS.bat from the unzipped release ZIP (the manual download path): repair keeps the data
  S6  "Setup (Windows).bat" from the unzipped ZIP (windows\\setup.ps1, 30 Dec 2026): repair, steps [1/7]..[7/7],
      location note %LOCALAPPDATA%\\Scalefox\\install_path.txt, setup.log, data kept
  S7  "Update (Windows).bat" in a NEWER unzipped folder (the same code, VERSION = next patch): finds the install by
      the location note, updates offline (update.py --from-folder), /health = next, task still points to the install,
      data intact
  S8  the same "Update (Windows).bat" again: nothing to do, exit 0
  S9  "Update (Windows).bat" in a BROKEN newer folder (app.py fails at import): exit 1, rolled back automatically,
      /health = next again, data intact
  S10 run from inside the ZIP: the .bat alone in %TEMP%\\Temp1_*.zip (Explorer's way) and a whole folder in %TEMP%
      are refused with the "Extract All" fix, nothing changed
update-from leg (every published release older than the tag, one leg each):
  U1  the old release's source zip from REAL GitHub (archive/refs/tags/<old>.zip), installed with ITS OWN installer
      (INSTALL_WINDOWS.bat; v1.0.1 has only installer\\install_windows.bat) with the scheduled task on
  U2  data seeded; the candidate is published on the fake api.github.com (its tarball = this run's .tar.gz asset);
      THAT old version's installed update.py --apply (the code the Update button runs), while the scheduled task runs
      the app -> exit 0, /health = the tag (restarted through the task), current.txt, data intact, backup made, the
      task still points to the install
Safety: refuses to run outside GitHub Actions unless --allow-local (it registers the scheduled task "Scalefox");
ports below 5199 are refused. Nothing opens a browser (--no-browser) or a store.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path, PureWindowsPath

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from release_assets import SETUP_BAT, SUMS, asset_names, parse_sums, sums_text  # noqa: E402

WIN = os.name == "nt"
REPO_NAME = "coder-irwin/scalefox"   # Scalefox-Setup.bat / update.py REPO
SEMVER = re.compile(r"^v(\d+)\.(\d+)\.(\d+)$")
TASK = "Scalefox"
USER_NAME = "First Last"             # the client's Windows user name has a space (29 Dec 2026 logs)
HEALTH_TIMEOUT = 300
RESULTS: list[tuple[str, str, str]] = []
SENTINEL = ("ci-sentinel/notes.txt", "client-path gate sentinel - must survive repair and update\n")


class Fail(Exception):
    pass


def log(msg: str) -> None:
    print(f"[setup-e2e {time.strftime('%H:%M:%S')}] {msg}", flush=True)


def tag_tuple(tag: str) -> tuple:
    m = SEMVER.match(tag or "")
    if not m:
        raise Fail(f"not a release tag vX.Y.Z: {tag!r}")
    return tuple(int(x) for x in m.groups())


def run(cmd, env=None, cwd=None, timeout: int = 2400, log_to: Path | None = None) -> subprocess.CompletedProcess:
    """cmd: a list, or a ready Windows command line (cmd_line) passed to CreateProcess unchanged."""
    cmd = cmd if isinstance(cmd, str) else [str(c) for c in cmd]
    shown = cmd if isinstance(cmd, str) else " ".join(cmd)
    log("+ " + shown)
    proc = subprocess.run(cmd, env=env, cwd=cwd, timeout=timeout, text=True, encoding="utf-8", errors="replace",
                          stdout=subprocess.PIPE, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL)
    out = proc.stdout or ""
    if log_to:
        log_to.parent.mkdir(parents=True, exist_ok=True)
        with open(log_to, "a", encoding="utf-8") as fh:
            fh.write(f"\n$ {shown}\n{out}\n[exit {proc.returncode}]\n")
    print("\n".join(out.splitlines()[-50:]), flush=True)
    return proc


def cmd_line(bat, *args) -> str:
    """`cmd.exe /d /s /c ""<bat>" <args>"` - the form that keeps every quote: without /s and the outer pair, cmd strips
    the first and the last quote of the line as soon as more than one argument is quoted (a .bat path with a space
    plus --source "<folder with a space>")."""
    inner = subprocess.list2cmdline([str(bat), *[str(a) for a in args]])
    return f'cmd.exe /d /s /c "{inner}"'


# ------------------------------------------------------------------ a Windows user "First Last"
def without_python(path_value: str, sep: str = ";") -> str:
    """PATH without folders that hold python.exe / py.exe / python3.exe (C:\\Windows stays: py.exe there is defeated
    with PY_PYTHON*), and without WindowsApps (its python.exe is a Store alias)."""
    keep = []
    for part in path_value.split(sep):
        if not part:
            continue
        p = Path(part)
        if "windowsapps" in part.lower():
            continue
        is_windows_dir = p.name.lower() in ("windows", "system32")
        if not is_windows_dir and any((p / exe).is_file() for exe in ("python.exe", "python3.exe", "py.exe")):
            continue
        keep.append(part)
    return sep.join(keep)


class Profile:
    """<work>\\Users\\<name>: the folders a Windows user's environment points to."""

    def __init__(self, work: Path, name: str = USER_NAME, root: Path | None = None):
        self.root = root or work / "Users" / name
        self.local = self.root / "AppData" / "Local"
        self.roaming = self.root / "AppData" / "Roaming"
        self.temp = self.local / "Temp"
        self.desktop = self.root / "Desktop"
        self.downloads = self.root / "Downloads"
        self.home = self.local / "Scalefox"          # install.py / launcher.py defaults on Windows
        self.data = self.local / "ScalefoxData"

    def make(self) -> None:
        for d in (self.local, self.roaming, self.temp, self.desktop, self.downloads):
            d.mkdir(parents=True, exist_ok=True)

    def env(self, extra: dict | None = None) -> dict:
        drop = ("SCALEFOX_", "SALEFOX_")
        env = {k: v for k, v in os.environ.items()
               if not k.upper().startswith(drop)
               and k.upper() not in ("VIRTUAL_ENV", "PYTHONPATH", "PYTHONHOME", "PYTHONUTF8", "PYTHONIOENCODING")}
        drive, rest = os.path.splitdrive(str(self.root))
        env.update({"USERPROFILE": str(self.root), "HOMEDRIVE": drive or "C:", "HOMEPATH": rest or str(self.root),
                    "LOCALAPPDATA": str(self.local), "APPDATA": str(self.roaming),
                    "TEMP": str(self.temp), "TMP": str(self.temp),
                    "SCALEFOX_NO_PAUSE": "1", "PYTHONUNBUFFERED": "1",
                    # the client has no Python: the installer must take bootstrap_windows.ps1 (pinned uv)
                    "PY_PYTHON": "3.99", "PY_PYTHON3": "3.99",
                    "PATH": without_python(os.environ.get("PATH", ""), os.pathsep)})
        env.update(extra or {})
        return env


def expand_registry_path(value: str, env: dict) -> str:
    """%VAR% expansion as install.windows_desktop_dir does it ('' when a variable is unknown)."""
    lowered = {k.upper(): v for k, v in env.items()}
    out = re.sub(r"%([^%]+)%", lambda m: lowered.get(m.group(1).upper(), m.group(0)), value)
    return "" if "%" in out else out


def expected_desktop(profile: Profile, env: dict) -> Path:
    """Where install.py puts the desktop link for this environment: the User Shell Folders 'Desktop' value
    (OneDrive redirection) expanded with OUR environment, else <USERPROFILE>\\Desktop."""
    value = None
    if WIN:
        try:
            import winreg
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                                r"Software\Microsoft\Windows\CurrentVersion\Explorer\User Shell Folders") as k:
                value = winreg.QueryValueEx(k, "Desktop")[0]
        except OSError:
            value = None
    expanded = expand_registry_path(value, env) if value else ""
    return Path(expanded) if expanded else Path(str(PureWindowsPath(env["USERPROFILE"]) / "Desktop"))


# ------------------------------------------------------------------ fake github.com + api.github.com
class FakeGitHub:
    """What Scalefox-Setup.bat (SCALEFOX_SETUP_TEST_BASE) and update.py (SCALEFOX_GITHUB_API) ask GitHub for:
      /repos/<r>/releases/latest  /repos/<r>/releases/tags/<t>  /repos/<r>/tarball/<t>
      /<r>/releases/download/<t>/<asset>  /<r>/archive/refs/tags/<t>.zip
    Every request path is recorded."""

    def __init__(self):
        self.latest: str | None = None
        self.released: set[str] = set()
        self.assets: dict[str, dict[str, bytes]] = {}
        self.tarballs: dict[str, bytes] = {}
        self.zips: dict[str, bytes] = {}       # GitHub's own source zips (releases from before SHA256SUMS)
        self.requests: list[str] = []
        gh = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):  # noqa: N802
                gh.requests.append(self.path)
                api, web = f"/repos/{REPO_NAME}", f"/{REPO_NAME}"
                rel = lambda t: json.dumps({"tag_name": t, "name": t, "draft": False,  # noqa: E731
                                            "prerelease": False, "assets": gh.asset_list(t)}).encode()
                body, ctype = None, "application/octet-stream"
                p = self.path.split("?", 1)[0]
                if p == api + "/releases/latest" and gh.latest:
                    body, ctype = rel(gh.latest), "application/json"
                elif p.startswith(api + "/releases/tags/") and p.rsplit("/", 1)[1] in gh.released:
                    body, ctype = rel(p.rsplit("/", 1)[1]), "application/json"
                elif p.startswith(api + "/tarball/"):
                    body = gh.tarballs.get(p.rsplit("/", 1)[1])
                elif p.startswith(web + "/releases/download/"):
                    parts = p[len(web + "/releases/download/"):].split("/")
                    if len(parts) == 2:
                        body = gh.assets.get(parts[0], {}).get(parts[1])
                elif p.startswith(web + "/archive/refs/tags/") and p.endswith(".zip"):
                    body = gh.zips.get(p[len(web + "/archive/refs/tags/"):-len(".zip")])
                self.send_response(200 if body is not None else 404)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(body or b"")))
                self.end_headers()
                if body:
                    self.wfile.write(body)

            def log_message(self, *a):
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.base = f"http://127.0.0.1:{self.server.server_address[1]}"

    def asset_list(self, tag: str) -> list:
        """As GitHub's release JSON lists them: name, size, browser_download_url, digest ("sha256:<hex>")."""
        return [{"name": n, "size": len(b), "digest": "sha256:" + hashlib.sha256(b).hexdigest(),
                 "browser_download_url": f"{self.base}/{REPO_NAME}/releases/download/{tag}/{n}"}
                for n, b in sorted(self.assets.get(tag, {}).items())]

    def publish_assets(self, tag: str, folder: Path) -> None:
        names = asset_names(tag) + [SUMS]
        self.assets[tag] = {n: (folder / n).read_bytes() for n in names}
        self.tarballs[tag] = self.assets[tag][f"Scalefox-{tag}.tar.gz"]
        self.released.add(tag)
        self.latest = tag
        log(f"fake GitHub: {tag} published with {', '.join(names)}")

    def asked(self, since: int = 0) -> list[str]:
        return self.requests[since:]


# ------------------------------------------------------------------ the installed app
def http_json(port: int, path: str, timeout: float = 5.0) -> tuple[int, dict]:
    try:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(f"http://127.0.0.1:{port}{path}", timeout=timeout) as r:
            return r.status, json.loads(r.read().decode("utf-8") or "{}")
    except urllib.error.HTTPError as e:
        return e.code, {}
    except Exception:  # noqa: BLE001 - starting / restarting
        return 0, {}


def wait_health(port: int, version: str, timeout: int = HEALTH_TIMEOUT) -> None:
    end, last = time.time() + timeout, (0, {})
    while time.time() < end:
        last = http_json(port, "/health")
        if last[0] == 200 and str(last[1].get("version", "")).lstrip("v") == version.lstrip("v"):
            return
        time.sleep(2)
    raise Fail(f"/health on {port} did not report {version} within {timeout}s (last: {last})")


def current(profile: Profile) -> str:
    f = profile.home / "current.txt"
    return f.read_text(encoding="utf-8").strip() if f.is_file() else ""


def task_info() -> dict:
    """The scheduled task "Scalefox" as Windows has it: {exists, state, execute, arguments, workdir}."""
    ps = ("[Console]::OutputEncoding = [Text.Encoding]::UTF8; "
          f"$t = Get-ScheduledTask -TaskName '{TASK}' -ErrorAction SilentlyContinue; "
          "if (-not $t) { '{}' } else { $a = $t.Actions | Select-Object -First 1; "
          "[pscustomobject]@{ state = [string]$t.State; execute = [string]$a.Execute; "
          "arguments = [string]$a.Arguments; workdir = [string]$a.WorkingDirectory } | ConvertTo-Json -Compress }")
    raw = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", ps], capture_output=True,
                         text=True, encoding="utf-8", errors="replace", timeout=120).stdout.lstrip("\ufeff").strip()
    info = json.loads(raw or "{}")
    info["exists"] = bool(info)
    return info


def task_check(home: Path, timeout: int = 90) -> str:
    """task_problem of the live task; a task that is about to run (Ready / Queued right after a restart) gets up to
    `timeout` s to show Running."""
    end = time.time() + timeout
    while True:
        problem = task_problem(task_info(), home)
        if not problem or time.time() > end or "not Running" not in problem:
            return problem
        time.sleep(5)


def task_problem(info: dict, home: Path, want_running: bool = True) -> str:
    """'' when the task exists, points to THIS install root (program, launcher.py, --home) and runs."""
    if not info.get("exists"):
        return f"scheduled task {TASK!r} does not exist"
    norm = lambda s: str(s or "").lower().replace("/", "\\").rstrip("\\")  # noqa: E731
    root = norm(home)
    execute, args, workdir = norm(info.get("execute")).strip('"'), norm(info.get("arguments")), norm(info.get("workdir"))
    problems = []
    if not execute.startswith(root + "\\"):
        problems.append(f"program {info.get('execute')!r} is not under {home}")
    if norm(home / "launcher.py") not in args:
        problems.append(f"arguments {info.get('arguments')!r} do not start {home / 'launcher.py'}")
    if f'--home "{root}' not in args and workdir != root:
        problems.append(f"neither --home nor the working folder is {home} ({info.get('arguments')!r}, {workdir!r})")
    if want_running and str(info.get("state", "")).lower() != "running":
        problems.append(f"task state is {info.get('state')!r}, not Running")
    return "; ".join(problems)


def task_retry_problem() -> str:
    """'' when the live task starts the launcher again every 5 minutes while signed in (1 Jan 2027: at one sign-in the
    client's Smart App Control blocked Python and the task, which tried only once, left Scalefox down)."""
    proc = run(["schtasks", "/Query", "/TN", TASK, "/XML"], timeout=60)
    text = proc.stdout or ""
    if proc.returncode or "<Interval>PT5M</Interval>" not in text or "IgnoreNew" not in text:
        return f"scheduled task {TASK!r} does not retry every 5 minutes (PT5M + IgnoreNew): {text[-400:]!r}"
    return ""


def link_problem(desktop: Path, port: int) -> str:
    link = desktop / "Scalefox.url"
    if not link.is_file():
        return f"desktop link {link} missing"
    text = link.read_text(encoding="utf-8", errors="replace")
    if f"URL=http://127.0.0.1:{port}/" not in text:
        return f"desktop link {link} does not open http://127.0.0.1:{port}/: {text[:200]!r}"
    return ""


def seed(profile: Profile) -> dict:
    p = profile.data / SENTINEL[0]
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(SENTINEL[1], encoding="utf-8")
    return digest(profile)


def digest(profile: Profile) -> dict:
    out = {}
    for rel in (SENTINEL[0], "api_token"):
        f = profile.data / rel
        out[rel] = hashlib.sha256(f.read_bytes()).hexdigest() if f.is_file() else None
    return out


def installer_path_used(output: str) -> str:
    if "No usable Python found" in output:
        return "no-Python path (bootstrap_windows.ps1, pinned uv) - as on the client"
    m = re.search(r"Using (.+?) to run the installer", output)
    return f"a Python on this runner ({m.group(1)}) - NOT the client's no-Python path" if m else "unknown"


def step(name: str):
    def deco(fn):
        def wrapper(*a, **kw):
            log(f"=== {name}")
            try:
                out = fn(*a, **kw)
            except Exception as exc:  # noqa: BLE001
                RESULTS.append((name, "FAIL", str(exc)[:600]))
                log(f"FAIL {name}: {exc}")
                raise
            RESULTS.append((name, "PASS", out if isinstance(out, str) else ""))
            return out
        return wrapper
    return deco


def bump_patch(tag: str, n: int) -> str:
    """'v1.2.3', 2 -> '1.2.5'"""
    a, b, c = tag_tuple(tag)
    return f"{a}.{b}.{c + n}"


# ------------------------------------------------------------------ setup leg
class SetupLeg:
    def __init__(self, repo: Path, tag: str, assets: Path, work: Path, port: int, profile: Path | None = None):
        self.repo, self.tag, self.assets, self.work, self.port = repo, tag, assets, work, port
        self.profile = Profile(work, root=profile)
        self.logs = work / "artifacts"
        self.gh = FakeGitHub()
        self.bat = self.profile.downloads / SETUP_BAT

    def env(self) -> dict:
        return self.profile.env({"SCALEFOX_SETUP_TEST_BASE": self.gh.base, "GITHUB_ACTIONS": "true"})

    def setup_bat(self, *args: str, log_name: str) -> subprocess.CompletedProcess:
        return run(cmd_line(self.bat, *args), env=self.env(), cwd=self.profile.downloads, log_to=self.logs / log_name)

    def unchanged(self, before: dict, what: str) -> None:
        wait_health(self.port, self.tag, timeout=60)
        if current(self.profile) != self.tag:
            raise Fail(f"{what}: current.txt is {current(self.profile)!r}, expected {self.tag}")
        if digest(self.profile) != before:
            raise Fail(f"{what}: data changed: {before} -> {digest(self.profile)}")

    def check_install(self, out: str) -> str:
        wait_health(self.port, self.tag)
        if current(self.profile) != self.tag:
            raise Fail(f"current.txt is {current(self.profile)!r}, expected {self.tag}")
        problems = [p for p in (task_check(self.profile.home),
                                link_problem(expected_desktop(self.profile, self.env()), self.port)) if p]
        if problems:
            raise Fail("; ".join(problems))
        return f"{self.tag} healthy, task + desktop link ok; installer used {installer_path_used(out)}"

    @step("S1 Scalefox-Setup.bat (published bytes) from a user folder with a space: checksum, install, task, link")
    def s1_fresh(self) -> str:
        shutil.copy2(self.assets / SETUP_BAT, self.bat)
        n = len(self.gh.requests)
        proc = self.setup_bat("--no-browser", "--port", str(self.port), log_name="s1-setup.log")
        out = proc.stdout or ""
        if proc.returncode:
            raise Fail(f"Scalefox-Setup.bat exited {proc.returncode} (see s1-setup.log)")
        asked = self.gh.asked(n)
        zip_name = f"Scalefox-{self.tag}.zip"
        for want in (f"/repos/{REPO_NAME}/releases/latest", f"/releases/download/{self.tag}/{SUMS}",
                     f"/releases/download/{self.tag}/{zip_name}"):
            if not any(want in p for p in asked):
                raise Fail(f"Setup.bat never asked for {want}: {asked}")
        if "Checksum OK" not in out or "TEST MODE" not in out:
            raise Fail("Setup.bat did not report the checksum check / test mode (see s1-setup.log)")
        if not (self.profile.local / "ScalefoxSetup" / "scalefox" / "INSTALL_WINDOWS.bat").is_file():
            raise Fail(r"%LOCALAPPDATA%\ScalefoxSetup\scalefox\INSTALL_WINDOWS.bat missing after Setup.bat")
        detail = self.check_install(out)
        if "NOT the client's" in detail:
            print(f"::warning::{detail}", flush=True)
        return detail

    @step("S2 tampered download (SHA256SUMS mismatch): Setup.bat stops, nothing changed")
    def s2_tampered(self, before: dict) -> str:
        good = dict(self.gh.assets[self.tag])
        zip_name = f"Scalefox-{self.tag}.zip"
        sums = parse_sums(good[SUMS].decode("ascii"))
        sums[zip_name] = "0" * 64
        self.gh.assets[self.tag] = {**good, SUMS: sums_text(sums).encode("ascii")}
        try:
            proc = self.setup_bat("--no-browser", "--port", str(self.port), log_name="s2-tampered.log")
        finally:
            self.gh.assets[self.tag] = good
        if proc.returncode == 0:
            raise Fail("Setup.bat installed a download that does not match SHA256SUMS")
        if "checksum mismatch" not in (proc.stdout or ""):
            raise Fail("Setup.bat stopped, but not with the checksum message (see s2-tampered.log)")
        self.unchanged(before, "after the tampered download")
        return f"refused (exit {proc.returncode}), still {self.tag}, data intact"

    @step("S3 Setup.bat v9.9.9 (not a published release): stops, nothing changed")
    def s3_unpublished_pin(self, before: dict) -> str:
        n = len(self.gh.requests)
        proc = self.setup_bat("v9.9.9", "--no-browser", "--port", str(self.port), log_name="s3-unpublished.log")
        if proc.returncode == 0:
            raise Fail("Setup.bat v9.9.9 did not stop")
        if "not a published release" not in (proc.stdout or ""):
            raise Fail("Setup.bat v9.9.9 stopped without saying it is not a published release (s3-unpublished.log)")
        if any("/releases/latest" in p for p in self.gh.asked(n)):
            raise Fail("a pinned Setup.bat asked for releases/latest")
        self.unchanged(before, "after Setup.bat v9.9.9")
        return f"refused (exit {proc.returncode}), still {self.tag}"

    @step("S4 Setup.bat <tag> --no-browser --port P (version pin): only that release, repair keeps the data")
    def s4_pinned_repair(self, before: dict) -> str:
        n = len(self.gh.requests)
        proc = self.setup_bat(self.tag, "--no-browser", "--port", str(self.port), log_name="s4-pinned.log")
        if proc.returncode:
            raise Fail(f"Setup.bat {self.tag} exited {proc.returncode} (see s4-pinned.log)")
        asked = self.gh.asked(n)
        if not any(p.endswith(f"/releases/tags/{self.tag}") for p in asked) or any("/releases/latest" in p
                                                                                   for p in asked):
            raise Fail(f"a pinned Setup.bat must ask for releases/tags/{self.tag} only: {asked}")
        if f"Scalefox version chosen: {self.tag}" not in (proc.stdout or ""):
            raise Fail("Setup.bat did not say which version was chosen (s4-pinned.log)")
        detail = self.check_install(proc.stdout or "")
        if digest(self.profile) != before:
            raise Fail(f"data changed by the pinned repair: {before} -> {digest(self.profile)}")
        return detail

    @step("S5 INSTALL_WINDOWS.bat from the unzipped release ZIP (manual download): repair keeps the data")
    def s5_zip_layout(self, before: dict) -> str:
        dest = self.profile.downloads / f"Scalefox-{self.tag}"
        shutil.rmtree(dest, ignore_errors=True)
        with zipfile.ZipFile(self.assets / f"Scalefox-{self.tag}.zip") as zf:
            zf.extractall(dest)
        bats = sorted(dest.glob("*/INSTALL_WINDOWS.bat"))
        if len(bats) != 1:
            raise Fail(f"the release ZIP must hold one top folder with INSTALL_WINDOWS.bat: {bats}")
        proc = run(cmd_line(bats[0], "--no-browser", "--port", str(self.port)), env=self.profile.env(),
                   cwd=bats[0].parent, log_to=self.logs / "s5-zip-install.log")
        if proc.returncode:
            raise Fail(f"INSTALL_WINDOWS.bat exited {proc.returncode} (see s5-zip-install.log)")
        detail = self.check_install(proc.stdout or "")
        if digest(self.profile) != before:
            raise Fail(f"data changed by the ZIP repair: {before} -> {digest(self.profile)}")
        return detail

    # ---- the one-zip scripts (30 Dec 2026): Setup (Windows).bat / Update (Windows).bat
    def unzipped(self) -> Path:
        tops = sorted((self.profile.downloads / f"Scalefox-{self.tag}").glob("*/Setup (Windows).bat"))
        if len(tops) != 1:
            raise Fail(f"the release ZIP must hold one top folder with 'Setup (Windows).bat': {tops}")
        return tops[0].parent

    def newer_folder(self, version: str, broken: bool = False) -> Path:
        """A newer release as a user unzips it: this release's files, VERSION = `version` (+ an import that fails)."""
        dest = self.profile.downloads / f"Scalefox-v{version}" / f"scalefox-{version}"
        shutil.rmtree(dest.parent, ignore_errors=True)
        shutil.copytree(self.unzipped(), dest)
        (dest / "VERSION").write_bytes(f"{version}\n".encode("ascii"))
        if broken:
            app = dest / "sale-fox-backend-main" / "app.py"
            body = app.read_bytes()
            head = b"from __future__ import annotations\n"  # must stay the first statement
            assert body.startswith(head), "app.py must start with the __future__ import"
            app.write_bytes(head + b"import scalefox_gate_missing_module  # broken on purpose (release gate S9)\n"
                            + body[len(head):])
        return dest

    def note(self) -> list:
        f = self.profile.local / "Scalefox" / "install_path.txt"
        return f.read_text(encoding="utf-8").splitlines() if f.is_file() else []

    @step("S6 'Setup (Windows).bat' from the unzipped ZIP: repair with [n/7] steps, location note, data kept")
    def s6_setup_script(self, before: dict) -> str:
        src = self.unzipped()
        proc = run(cmd_line(src / "Setup (Windows).bat", "-NoBrowser", "-Port", str(self.port)), env=self.profile.env(),
                   cwd=src, log_to=self.logs / "s6-setup-script.log")
        out = proc.stdout or ""
        if proc.returncode:
            raise Fail(f"'Setup (Windows).bat' exited {proc.returncode} (see s6-setup-script.log)")
        missing = [n for n in range(1, 8) if f"[{n}/7]" not in out]
        if missing or "DONE: Scalefox" not in out:
            raise Fail(f"'Setup (Windows).bat' did not show steps {missing} / DONE (s6-setup-script.log)")
        detail = self.check_install(out)
        if self.note()[:1] != [str(self.profile.home)]:
            raise Fail(f"location note {self.note()} does not name {self.profile.home}")
        if not (self.profile.data / "logs" / "setup.log").is_file():
            raise Fail("ScalefoxData\\logs\\setup.log missing")
        if digest(self.profile) != before:
            raise Fail(f"data changed by 'Setup (Windows).bat': {before} -> {digest(self.profile)}")
        return detail + "; location note + setup.log written"

    @step("S7 'Update (Windows).bat' in a newer unzipped folder: offline update via the location note, data intact")
    def s7_update_script(self, before: dict) -> str:
        nxt = "v" + bump_patch(self.tag, 1)
        src = self.newer_folder(nxt[1:])
        proc = run(cmd_line(src / "Update (Windows).bat", "-NoBrowser"), env=self.profile.env(), cwd=src,
                   log_to=self.logs / "s7-update-script.log")
        out = proc.stdout or ""
        if proc.returncode:
            raise Fail(f"'Update (Windows).bat' exited {proc.returncode} (see s7-update-script.log)")
        if "Found by:       location note" not in out:
            raise Fail("'Update (Windows).bat' did not find the install by the location note (s7-update-script.log)")
        if f"{self.tag[1:]}  ->  {nxt[1:]}" not in out:
            raise Fail("'Update (Windows).bat' did not show old -> new version (s7-update-script.log)")
        wait_health(self.port, nxt)
        if current(self.profile) != nxt:
            raise Fail(f"current.txt is {current(self.profile)!r}, expected {nxt}")
        problem = task_check(self.profile.home)
        if problem:
            raise Fail(problem)
        if digest(self.profile) != before:
            raise Fail(f"data changed by the update: {before} -> {digest(self.profile)}")
        self.next_tag = nxt
        return f"{self.tag} -> {nxt} healthy, task ok, data intact"

    @step("S8 the same 'Update (Windows).bat' again: nothing to do")
    def s8_update_again(self, before: dict) -> str:
        src = self.profile.downloads / f"Scalefox-{self.next_tag}" / f"scalefox-{self.next_tag[1:]}"
        proc = run(cmd_line(src / "Update (Windows).bat", "-NoBrowser"), env=self.profile.env(), cwd=src,
                   log_to=self.logs / "s8-update-again.log")
        if proc.returncode or "already installed. Nothing to do." not in (proc.stdout or ""):
            raise Fail(f"second run exited {proc.returncode} without 'Nothing to do' (s8-update-again.log)")
        wait_health(self.port, self.next_tag, timeout=60)
        return f"exit 0, still {self.next_tag}"

    @step("S9 'Update (Windows).bat' in a BROKEN newer folder: rolled back automatically, data intact")
    def s9_broken_update(self, before: dict) -> str:
        bad = "v" + bump_patch(self.tag, 2)
        src = self.newer_folder(bad[1:], broken=True)
        proc = run(cmd_line(src / "Update (Windows).bat", "-NoBrowser"), env=self.profile.env(), cwd=src,
                   log_to=self.logs / "s9-broken-update.log")
        out = proc.stdout or ""
        if proc.returncode != 1 or "failed and was undone" not in out:
            raise Fail(f"broken update: exit {proc.returncode}, expected 1 with 'failed and was undone' (s9)")
        wait_health(self.port, self.next_tag, timeout=180)
        if current(self.profile) != self.next_tag:
            raise Fail(f"current.txt is {current(self.profile)!r} after the rollback, expected {self.next_tag}")
        if digest(self.profile) != before:
            raise Fail(f"data changed by the broken update: {before} -> {digest(self.profile)}")
        status = json.loads((self.profile.home / "update_status.json").read_text(encoding="utf-8"))
        if "scalefox_gate_missing_module" not in json.dumps(status):
            raise Fail(f"the rollback was not caused by the broken import: {status.get('result')}")
        return f"exit 1, back on {self.next_tag}, data intact, reason = the broken import"

    @step("S10 run from inside the ZIP / a temp folder: refused with the 'Extract All' fix, nothing changed")
    def s10_zip_and_temp(self, before: dict) -> str:
        lone = self.profile.temp / "Temp1_Scalefox.zip" / "scalefox"
        lone.mkdir(parents=True, exist_ok=True)
        shutil.copy2(self.unzipped() / "Setup (Windows).bat", lone / "Setup (Windows).bat")
        p1 = run(cmd_line(lone / "Setup (Windows).bat"), env=self.profile.env(), cwd=lone,
                 log_to=self.logs / "s10-inside-zip.log")
        whole = self.profile.temp / "scalefox-unzipped-here" / "scalefox"
        shutil.rmtree(whole.parent, ignore_errors=True)
        shutil.copytree(self.unzipped(), whole)
        p2 = run(cmd_line(whole / "Update (Windows).bat", "-NoBrowser"), env=self.profile.env(), cwd=whole,
                 log_to=self.logs / "s10-temp-folder.log")
        if p1.returncode == 0 or "Extract All" not in (p1.stdout or ""):
            raise Fail(f"the lone .bat from the ZIP was not refused with 'Extract All' (exit {p1.returncode})")
        if p2.returncode == 0 or "temporary folder" not in (p2.stdout or ""):
            raise Fail(f"a folder in %TEMP% was not refused as a temporary folder (exit {p2.returncode})")
        wait_health(self.port, self.next_tag, timeout=60)
        if digest(self.profile) != before:
            raise Fail("data changed")
        return "both refused with the fix printed, nothing changed"

    def run_all(self) -> int:
        self.profile.make()
        self.gh.publish_assets(self.tag, self.assets)
        try:
            self.s1_fresh()  # without an installed app nothing else can be judged
        except Exception:  # noqa: BLE001
            return 1
        before = seed(self.profile)
        code = 0
        for fn in (self.s2_tampered, self.s3_unpublished_pin, self.s4_pinned_repair, self.s5_zip_layout,
                   self.s6_setup_script):
            try:
                fn(before)
            except Exception:  # noqa: BLE001 - recorded by @step; the next case is still judged
                code = 1
        try:  # S8-S10 need the newer version S7 installs
            self.s7_update_script(before)
        except Exception:  # noqa: BLE001
            return 1
        for fn in (self.s8_update_again, self.s9_broken_update, self.s10_zip_and_temp):
            try:
                fn(before)
            except Exception:  # noqa: BLE001
                code = 1
        return code


# ------------------------------------------------------------------ update-from leg
def download(url: str, dest: Path, timeout: int = 300) -> None:
    req = urllib.request.Request(url, headers={"User-Agent": "Scalefox-release-gate"})
    for attempt in range(1, 4):
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r, open(dest, "wb") as fh:
                shutil.copyfileobj(r, fh)
            return
        except (urllib.error.URLError, OSError) as exc:
            if attempt == 3:
                raise Fail(f"download {url} failed: {exc}")
            time.sleep(10 * attempt)


def safe_extract(zip_path: Path, dest: Path) -> Path:
    """Extract a GitHub source zip into dest (no member may leave dest); return its one top folder."""
    dest.mkdir(parents=True, exist_ok=True)
    root = dest.resolve()
    with zipfile.ZipFile(zip_path) as zf:
        for name in zf.namelist():
            target = (dest / name).resolve()
            if target != root and root not in target.parents:
                raise Fail(f"{zip_path.name}: member {name!r} would leave {dest}")
        zf.extractall(dest)
    tops = [p for p in dest.iterdir() if p.is_dir()]
    if len(tops) != 1:
        raise Fail(f"{zip_path.name}: expected one top folder, found {[p.name for p in tops]}")
    return tops[0]


def old_installer_command(src: Path, old: str, port: int) -> str:
    """The old release's own one-click installer: INSTALL_WINDOWS.bat (v1.0.3+), else installer\\install_windows.bat
    with --source <this folder> --tag <old> (v1.0.1: what INSTALL_WINDOWS.bat later did for the user)."""
    opts = ["--no-browser", "--port", str(port)]
    if (src / "INSTALL_WINDOWS.bat").is_file():
        return cmd_line(src / "INSTALL_WINDOWS.bat", *opts)
    return cmd_line(src / "installer" / "install_windows.bat", "--source", src, "--tag", old, *opts)


def updater_python(profile: Profile) -> Path:
    tag = current(profile)
    for venv in (profile.home / "launcher-venv", profile.home / f"venv-{tag}", profile.home / "venv"):
        exe = venv / "Scripts" / "python.exe"
        if exe.is_file():
            return exe
    raise Fail(f"no launcher-venv / venv-{tag} python under {profile.home}")


class UpdateFromLeg:
    def __init__(self, repo: Path, tag: str, old: str, assets: Path, work: Path, port: int,
                 profile: Path | None = None):
        self.repo, self.tag, self.old, self.assets, self.work, self.port = repo, tag, old, assets, work, port
        self.profile = Profile(work, root=profile)
        self.logs = work / "artifacts"
        self.gh = FakeGitHub()

    @step("U1 old release from GitHub's source zip, installed with ITS OWN installer (scheduled task on)")
    def u1_install_old(self) -> str:
        zdir = self.work / "download-old"   # its own empty folder: downloaded data, never run from where it lands
        shutil.rmtree(zdir, ignore_errors=True)
        zdir.mkdir(parents=True)
        zip_path = zdir / f"{self.old}.zip"
        download(f"https://github.com/{REPO_NAME}/archive/refs/tags/{self.old}.zip", zip_path)
        src = safe_extract(zip_path, self.profile.downloads / f"scalefox-{self.old}")
        proc = run(old_installer_command(src, self.old, self.port), env=self.profile.env(), cwd=src,
                   log_to=self.logs / "u1-install-old.log")
        if proc.returncode:
            raise Fail(f"the {self.old} installer exited {proc.returncode} (see u1-install-old.log)")
        wait_health(self.port, self.old)
        if current(self.profile) != self.old:
            raise Fail(f"current.txt is {current(self.profile)!r}, expected {self.old}")
        problem = task_check(self.profile.home)
        if problem:
            raise Fail(f"after installing {self.old}: {problem}")
        return f"{self.old} healthy under the scheduled task; installer used {installer_path_used(proc.stdout or '')}"

    @step("U2 the OLD installed update.py --apply -> candidate (task running): health, version, data, task")
    def u2_update(self) -> str:
        before = seed(self.profile)
        backups = self.profile.data / "backups"
        before_backups = {p.name for p in backups.iterdir()} if backups.is_dir() else set()
        self.gh.publish_assets(self.tag, self.assets)
        update_py = self.profile.home / "update.py"
        py = updater_python(self.profile)
        env = self.profile.env({"SCALEFOX_GITHUB_API": self.gh.base, "SCALEFOX_GITHUB_REPO": REPO_NAME})
        help_text = run([py, update_py, "--help"], env=env, timeout=120).stdout or ""
        cmd = [py, update_py, "--apply"] + (["--port", str(self.port)] if "--port" in help_text else [])
        n = len(self.gh.requests)
        proc = run(cmd, env=env, cwd=self.profile.home, timeout=2400, log_to=self.logs / "u2-update.log")
        if proc.returncode:
            raise Fail(f"{self.old}'s update.py --apply exited {proc.returncode} (see u2-update.log)")
        # 31 Dec 2026 (v1.0.10 release run, leg from-v1.0.9): updaters up to v1.0.8 download GitHub's source tarball
        # (/tarball/<tag>); v1.0.9's updater downloads the release asset Scalefox-<tag>.tar.gz and checks it against
        # the release's SHA256SUMS (pipeline audit G5). Either way counts; the asset way only with its SHA256SUMS.
        asked = self.gh.asked(n)
        via_tarball = any(p.endswith(f"/tarball/{self.tag}") for p in asked)
        via_asset = (any(p.endswith(f"/releases/download/{self.tag}/Scalefox-{self.tag}.tar.gz") for p in asked)
                     and any(p.endswith(f"/releases/download/{self.tag}/{SUMS}") for p in asked))
        if not (via_tarball or via_asset):
            raise Fail(f"the old updater never downloaded {self.tag} from the (fake) GitHub: {asked}")
        wait_health(self.port, self.tag)
        if current(self.profile) != self.tag:
            raise Fail(f"current.txt is {current(self.profile)!r} after the update, expected {self.tag}")
        if digest(self.profile) != before:
            raise Fail(f"data changed by the update: {before} -> {digest(self.profile)}")
        after_backups = {p.name for p in backups.iterdir()} if backups.is_dir() else set()
        if not after_backups - before_backups:
            raise Fail("no new data backup folder after the update")
        problem = task_check(self.profile.home)
        if problem:
            raise Fail(f"after the update: {problem}")
        return f"{self.old} -> {self.tag} with {self.old}'s own updater: healthy, data intact, task ok"

    def run_all(self) -> int:
        self.profile.make()
        try:
            self.u1_install_old()
            self.u2_update()
        except Exception:  # noqa: BLE001 - recorded by @step
            return 1
        return 0


# ------------------------------------------------------------------ client-repro leg (manual runs only, report only)
CLIENT_OLD = "v1.0.3"                  # what the client runs (29 Dec 2026 logs)
CLIENT_ERROR = "127.0.0.1:15777"        # their self-test failure: "None != '127.0.0.1:15777'"
NEXT_MARKER = "# client-repro: launcher of the next version (proves the Update button refreshes launcher.py)"


def set_user_env(name: str, value: str) -> None:
    """HKCU\\Environment (setx): what a process started by the logon task gets, as on the client's laptop."""
    proc = run(["setx", name, value], timeout=60)
    if proc.returncode:
        raise Fail(f"setx {name} failed: {(proc.stdout or '')[-300:]}")


def stop_install_processes(home: Path) -> list:
    """Stop every process of THIS install (launcher + app; never other programs): the task is started again next."""
    ps = ("$h = $env:SF_HOME.ToLower(); Get-CimInstance Win32_Process | Where-Object { $_.CommandLine -and "
          "$_.CommandLine.ToLower().Contains($h) } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force "
          "-ErrorAction SilentlyContinue; $_.ProcessId }")
    out = run(["powershell", "-NoProfile", "-NonInteractive", "-Command", ps],
              env={**os.environ, "SF_HOME": str(home)}, timeout=120).stdout or ""
    return [x for x in out.split() if x.isdigit()]


class ClientReproLeg(UpdateFromLeg):
    """The client's laptop, step by step, as user 'First Last' (their user name has a space), pressing the REAL
    dashboard Update button (POST /api/update/apply on the app the logon task started):
      R1  v1.0.3 installed with its own installer; the account's TEMP is under C:\\Users\\First Last (setx) and the
          task is restarted so the app runs with it, exactly as on the client's laptop
      R2  Update -> the REAL published release on github.com: must succeed (1 Jan 2027: the 29 Dec self-test failure
          was fixed in v1.0.9; this step expected that failure until the v1.0.15 trial run showed the update to
          v1.0.14 now succeeds, which is the client's real path today)
      R3  Update -> this candidate (fake GitHub with its SHA256SUMS assets) FROM the version R2 reached (the newest
          published release, where the client is now; v1.0.3 when R2 failed): must succeed, data kept, task ok and
          retrying every 5 minutes (1 Jan 2027 fix, registered by the candidate's updater)
      R4  Update again from the candidate -> a test 'next version' (VERSION bumped, launcher.py marker): the NEW
          two-stage updater hands over, refreshes launcher.py and the task (what v1.0.7 must make work by button)
    Smart App Control cannot be turned on on a GitHub runner (the client has it on): the installer / updater SAC
    fallbacks are covered by unit tests only."""

    def __init__(self, repo: Path, tag: str, assets: Path, work: Path, port: int, profile: Path | None = None):
        super().__init__(repo, tag, CLIENT_OLD, assets, work, port, profile)

    def token(self) -> str:
        return (self.profile.data / "api_token").read_text(encoding="utf-8").strip()

    def api(self, method: str, path: str, body=None, timeout: float = 60.0) -> tuple[int, dict]:
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(f"http://127.0.0.1:{self.port}{path}", data=data, method=method,
                                     headers={"X-SaleFox-Token": self.token(), "Content-Type": "application/json"})
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        try:
            with opener.open(req, timeout=timeout) as r:
                return r.status, json.loads(r.read().decode("utf-8") or "{}")
        except urllib.error.HTTPError as e:
            try:
                return e.code, json.loads(e.read().decode("utf-8") or "{}")
            except ValueError:
                return e.code, {}

    def restart_task(self, version: str) -> str:
        stopped = stop_install_processes(self.profile.home)
        time.sleep(3)
        proc = run(["schtasks", "/Run", "/TN", TASK], timeout=60)
        if proc.returncode:
            raise Fail(f"schtasks /Run {TASK} failed: {(proc.stdout or '')[-300:]}")
        wait_health(self.port, version)
        return f"task restarted ({len(stopped)} process(es) of this install stopped first)"

    def press_update(self, what: str, timeout: int = 2400) -> dict:
        """The dashboard's Update button: status (refresh) then POST /api/update/apply; waits for update_status.json."""
        code, st = self.api("GET", "/api/update/status?refresh=1")
        if code != 200:
            raise Fail(f"{what}: GET /api/update/status -> {code} {st}")
        log(f"{what}: status says current {st.get('current')}, latest {st.get('latest')}, "
            f"update_available {st.get('update_available')}, check_error {st.get('check_error')!r}")
        status_file = self.profile.home / "update_status.json"
        before = status_file.stat().st_mtime_ns if status_file.exists() else 0
        code, body = self.api("POST", "/api/update/apply", {})
        if code != 202:
            raise Fail(f"{what}: POST /api/update/apply -> {code}: {body}")
        end, last, seen = time.time() + timeout, {}, ""
        while time.time() < end:
            try:
                if status_file.exists() and status_file.stat().st_mtime_ns != before:
                    last = json.loads(status_file.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                pass
            now = f"{last.get('state')} {last.get('step')} {last.get('message')}"
            if last and now != seen:
                log(f"{what}: {now[:300]}")
                seen = now
            if last.get("state") in ("ok", "failed", "refused"):
                self.logs.mkdir(parents=True, exist_ok=True)
                (self.logs / f"{what.split()[0]}-update_status.json").write_text(json.dumps(last, indent=1),
                                                                                  encoding="utf-8")
                return {"status": st, "final": last}
            time.sleep(3)
        raise Fail(f"{what}: the update did not finish in {timeout}s (last: {last})")

    @step("R1 v1.0.3 as on the client's laptop: own installer, TEMP under 'First Last' for the logon task")
    def r1_client_laptop(self) -> str:
        self.profile.temp.mkdir(parents=True, exist_ok=True)
        for name in ("TEMP", "TMP"):
            set_user_env(name, str(self.profile.temp))
        zdir = self.work / "download-old"   # its own empty folder: downloaded data, never run from where it lands
        shutil.rmtree(zdir, ignore_errors=True)
        zdir.mkdir(parents=True)
        zip_path = zdir / f"{self.old}.zip"
        download(f"https://github.com/{REPO_NAME}/archive/refs/tags/{self.old}.zip", zip_path)
        src = safe_extract(zip_path, self.profile.downloads / f"scalefox-{self.old}")
        proc = run(old_installer_command(src, self.old, self.port), env=self.profile.env(), cwd=src,
                   log_to=self.logs / "r1-install-old.log")
        if proc.returncode:
            raise Fail(f"the {self.old} installer exited {proc.returncode} (see r1-install-old.log)")
        wait_health(self.port, self.old)
        if current(self.profile) != self.old:
            raise Fail(f"current.txt is {current(self.profile)!r}, expected {self.old}")
        restarted = self.restart_task(self.old)
        problem = task_check(self.profile.home)
        if problem:
            raise Fail(f"after installing {self.old}: {problem}")
        return f"{self.old} healthy under the scheduled task; {restarted}; account TEMP = {self.profile.temp}"

    @step("R2 Update button -> the real published release (github.com): must succeed (the client's path today)")
    def r2_real_release(self) -> str:
        before = seed(self.profile)
        out = self.press_update("r2 real-release")
        final, st = out["final"], out["status"]
        latest = st.get("latest")
        if final.get("state") != "ok" or not (final.get("result") or {}).get("changed"):
            hint = " (the client's 29 Dec self-test failure)" if CLIENT_ERROR in json.dumps(final) else ""
            wait_health(self.port, CLIENT_OLD)
            raise Fail(f"Update {CLIENT_OLD} -> {latest} ended {final.get('state')}{hint}: {final.get('message')}")
        wait_health(self.port, latest)
        if current(self.profile) != latest:
            raise Fail(f"current.txt is {current(self.profile)!r}, expected {latest}")
        if digest(self.profile) != before:
            raise Fail("data changed by the update")
        self.r2_reached = latest
        return f"Update button {CLIENT_OLD} -> {latest} (real github.com release): ok, healthy, data intact"

    @step("R3 Update button -> this candidate (SHA256SUMS assets): must succeed, data kept, task ok")
    def r3_candidate(self) -> str:
        before = seed(self.profile)
        self.gh.publish_assets(self.tag, self.assets)
        for name, value in (("SCALEFOX_GITHUB_API", self.gh.base), ("SCALEFOX_GITHUB_REPO", REPO_NAME)):
            set_user_env(name, value)
        start = getattr(self, "r2_reached", None) or CLIENT_OLD
        self.restart_task(start)
        out = self.press_update("r3 candidate")
        final = out["final"]
        if out["status"].get("latest") != self.tag:
            raise Fail(f"the button saw latest {out['status'].get('latest')!r}, expected {self.tag}")
        if final.get("state") != "ok" or not (final.get("result") or {}).get("changed"):
            raise Fail(f"Update {start} -> {self.tag} ended {final.get('state')}: {final.get('message')}")
        wait_health(self.port, self.tag)
        if current(self.profile) != self.tag:
            raise Fail(f"current.txt is {current(self.profile)!r}, expected {self.tag}")
        if digest(self.profile) != before:
            raise Fail("data changed by the update")
        problem = task_check(self.profile.home) or task_retry_problem()
        if problem:
            raise Fail(f"after the update: {problem}")
        return f"Update button {start} -> {self.tag}: ok, healthy, data intact, task ok and retrying every 5 minutes"

    def build_next(self) -> tuple[str, Path]:
        """A test 'next version' of the candidate: VERSION +1 patch, a marker line in installer/launcher.py."""
        major, minor, patch = tag_tuple(self.tag)
        nxt = f"v{major}.{minor}.{patch + 1}"
        clone = self.work / "next-clone"
        shutil.rmtree(clone, ignore_errors=True)
        if run(["git", "clone", "--quiet", "--no-hardlinks", str(self.repo), str(clone)], timeout=600).returncode:
            raise Fail("git clone of the candidate failed")
        (clone / "VERSION").write_text(nxt.lstrip("v") + "\n", encoding="utf-8")
        launcher = clone / "installer" / "launcher.py"
        launcher.write_text(launcher.read_text(encoding="utf-8") + "\n" + NEXT_MARKER + "\n", encoding="utf-8")
        commit = ["git", "-c", "user.name=ci", "-c", "user.email=ci@localhost", "commit", "--quiet", "-am",
                  f"test next version {nxt}"]
        if run(commit, cwd=clone, timeout=120).returncode:
            raise Fail("could not commit the test next version")
        from release_assets import build
        out = self.work / f"assets-{nxt}"
        build(clone, "HEAD", nxt, out)
        return nxt, out

    @step("R4 Update button again -> a test next version: the NEW updater hands over, refreshes launcher.py + task")
    def r4_next(self) -> str:
        before = seed(self.profile)
        nxt, assets = self.build_next()
        self.gh.publish_assets(nxt, assets)
        n = len(self.gh.requests)
        out = self.press_update("r4 next-version")
        final = out["final"]
        if final.get("state") != "ok" or not (final.get("result") or {}).get("changed"):
            raise Fail(f"Update {self.tag} -> {nxt} ended {final.get('state')}: {final.get('message')}")
        wait_health(self.port, nxt)
        launcher = (self.profile.home / "launcher.py").read_text(encoding="utf-8", errors="replace")
        if NEXT_MARKER not in launcher:
            raise Fail("launcher.py in the install root was NOT refreshed by the Update button")
        log_text = ""
        for f in (self.profile.data / "logs" / "update.log", self.profile.home / "logs" / "update.log"):
            if f.is_file():
                log_text += f.read_text(encoding="utf-8", errors="replace")
        if "handing over" not in log_text:
            raise Fail("update.log shows no hand-over to the new version's updater")
        if not any(p.endswith(f"Scalefox-{nxt}.tar.gz") for p in self.gh.asked(n)):
            raise Fail(f"the new updater did not download the checksummed .tar.gz asset: {self.gh.asked(n)}")
        if digest(self.profile) != before:
            raise Fail("data changed by the update")
        problem = task_check(self.profile.home) or task_retry_problem()
        if problem:
            raise Fail(f"after the update: {problem}")
        return (f"Update button {self.tag} -> {nxt}: hand-over to {nxt}'s updater, launcher.py refreshed, "
                f"SHA256SUMS asset used, healthy, data intact, task ok")

    def run_all(self) -> int:
        self.profile.make()
        code = 0
        for fn in (self.r1_client_laptop, self.r2_real_release, self.r3_candidate, self.r4_next):
            try:
                fn()
            except Exception:  # noqa: BLE001 - recorded by @step; a failed R2 does not stop R3 / R4 (they start at v1.0.3)
                code = 1
                if fn in (self.r1_client_laptop, self.r3_candidate):
                    break
        return code


# ------------------------------------------------------------------ main
def published_older(tags: list[str], tag: str, limit: int = 6) -> list[str]:
    """The update-from versions: published releases older than `tag`, newest first, at most `limit`."""
    older = sorted({t for t in tags if SEMVER.match(t) and tag_tuple(t) < tag_tuple(tag)}, key=tag_tuple,
                   reverse=True)
    return older[:limit]


def windows_legs(tags: list[str], tag: str) -> list[str]:
    """release.yml windows-e2e matrix: the existing E2E, the Setup.bat leg, one leg per published older release."""
    return ["e2e", "setup"] + [f"from-{t}" for t in published_older(tags, tag)]


def collect(work: Path, profile: Profile, gh: FakeGitHub) -> None:
    dest = work / "artifacts"
    dest.mkdir(parents=True, exist_ok=True)
    for src in (profile.home / "installer.log", profile.home / "update_status.json", profile.data / "logs"):
        try:
            if src.is_dir():
                shutil.copytree(src, dest / "data-logs", dirs_exist_ok=True)
            elif src.is_file():
                shutil.copy2(src, dest / src.name)
        except OSError as exc:
            log(f"warn: could not copy {src}: {exc}")
    try:
        (dest / "task.json").write_text(json.dumps(task_info(), indent=1), encoding="utf-8")
    except Exception as exc:  # noqa: BLE001
        log(f"warn: task info: {exc}")
    (dest / "gh-requests.txt").write_text("\n".join(gh.requests), encoding="utf-8")


def cleanup(profile: Profile, work: Path) -> None:
    """Stop what this run started (the VM is thrown away afterwards; this only keeps the log upload clean)."""
    launcher = profile.home / "launcher.py"
    try:
        if launcher.is_file():
            py = updater_python(profile)
            run([py, launcher, "--stop"], env=profile.env(), timeout=180)
    except Exception as exc:  # noqa: BLE001
        log(f"warn: stop: {exc}")
    subprocess.run(["schtasks", "/Delete", "/TN", TASK, "/F"], capture_output=True)
    try:
        from release_e2e import kill_by_path
        kill_by_path(work)
        kill_by_path(profile.root)  # --profile may be outside the work folder (C:\\Users\\First Last)
    except Exception as exc:  # noqa: BLE001
        log(f"warn: kill: {exc}")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("leg", choices=["setup", "update-from", "client-repro", "legs"])
    ap.add_argument("--repo", default=".")
    ap.add_argument("--tag", required=True)
    ap.add_argument("--from-tag", help="update-from: the published release to start from")
    ap.add_argument("--published", default="", help="legs: published release tags (space separated)")
    ap.add_argument("--assets", help="this run's release assets (release_assets.py build)")
    ap.add_argument("--work", help="scratch folder")
    ap.add_argument("--port", type=int, default=5199)
    ap.add_argument("--profile", help=f"the user folder (default <work>\\Users\\{USER_NAME}); release.yml: "
                                      f"C:\\Users\\{USER_NAME}, the client's own path length")
    ap.add_argument("--allow-local", action="store_true")
    a = ap.parse_args()
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8", errors="replace")
    tag_tuple(a.tag)
    if a.leg == "legs":  # pure: the matrix for release.yml (any OS)
        print(json.dumps(windows_legs(a.published.split(), a.tag)))
        return 0
    if not WIN:
        print("windows_setup_e2e.py runs on Windows only")
        return 2
    if os.environ.get("GITHUB_ACTIONS") != "true" and not a.allow_local:
        print("refusing to run outside GitHub Actions (it registers the scheduled task Scalefox); "
              "pass --allow-local on a throwaway VM")
        return 2
    if a.port < 5199:
        print("ports below 5199 are refused")
        return 2
    if not a.assets or not a.work:
        print("--assets and --work are needed")
        return 2
    repo, assets, work = Path(a.repo).resolve(), Path(a.assets).resolve(), Path(a.work)
    missing = [n for n in asset_names(a.tag) + [SUMS] if not (assets / n).is_file()]
    if missing:
        print(f"release assets missing in {assets}: {missing}")
        return 2
    work.mkdir(parents=True, exist_ok=True)
    profile = Path(a.profile) if a.profile else None
    if profile and (profile.exists() and any(profile.iterdir())):
        print(f"--profile {profile} exists and is not empty: refusing to use a real user folder")
        return 2
    if a.leg == "client-repro":
        leg = ClientReproLeg(repo, a.tag, assets, work, a.port, profile)
        title = f"The client's laptop recreated: {CLIENT_OLD} as user '{USER_NAME}', dashboard Update button"
    elif a.leg == "setup":
        leg = SetupLeg(repo, a.tag, assets, work, a.port, profile)
        title = f"Windows client path: Scalefox-Setup.bat + ZIP install of {a.tag} (user '{USER_NAME}')"
    else:
        tag_tuple(a.from_tag or "")
        if tag_tuple(a.from_tag) >= tag_tuple(a.tag):
            print(f"--from-tag {a.from_tag} is not older than {a.tag}")
            return 2
        leg = UpdateFromLeg(repo, a.tag, a.from_tag, assets, work, a.port, profile)
        title = f"Windows update from published {a.from_tag} to {a.tag} with {a.from_tag}'s own updater"
    code = 1
    try:
        code = leg.run_all()
    finally:
        collect(work, leg.profile, leg.gh)
        cleanup(leg.profile, work)
        leg.gh.server.shutdown()
        lines = [f"## {title}", "", "| Step | Result | Detail |", "|---|---|---|"]
        lines += [f"| {n} | {r} | {d.replace('|', '/')} |" for n, r, d in RESULTS]
        text = "\n".join(lines) + "\n"
        print(text)
        if os.environ.get("GITHUB_STEP_SUMMARY"):
            with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as fh:
                fh.write(text)
    return 1 if code or any(r == "FAIL" for _, r, _ in RESULTS) else 0


if __name__ == "__main__":
    sys.exit(main())
