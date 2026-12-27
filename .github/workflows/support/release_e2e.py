#!/usr/bin/env python3
"""Release gate run by .github/workflows/release.yml on windows-latest and macos-latest.

  python .github/workflows/support/release_e2e.py --tag v1.2.3 --work "$RUNNER_TEMP/sfx" --port 5199

Scenarios (each in its own SCALEFOX_HOME / SCALEFOX_DATA_DIR under --work, each on its own spare port):
  A  previous tag -> this tag   (only when an earlier vX.Y.Z tag that has installer/install.py exists)
     install the previous tag with ITS installer, start, seed data, update to this tag with ITS updater,
     assert: VERSION/current switched, app restarted and healthy, data intact
  B  clean install of this tag: installer/install.py --source <checkout> --no-autostart, start launcher,
     GET /health == 200, dashboard served from frontend-dist
  C  good update this tag -> synthetic next patch tag (made in a local mirror, never pushed), data intact
  D  three broken updates, each must be refused or rolled back with the app healthy on the old version and
     data intact:  D1 app fails at import   D2 a dependency cannot be installed
                   D3 passes the self-test but /health fails on the real port after the switch
Data intact = sentinel files (db/, cards/, chrome-profiles/, ci-sentinel/) byte-identical, api_token
unchanged, every file that existed before still exists.

Interfaces used (installer/README.md, updater/README.md; optional flags only when the tool's --help lists them):
  installer/install.py --source <checkout> --tag <tag> --no-autostart --no-shortcut --no-browser --port <p>
      installs, starts the launcher itself and waits for /health;  --uninstall removes code + autostart
  <home>/launcher.py --stop                                   stops launcher + app
  <home>/update.py --apply --repo <local git repo> --tag <t>  exit 0 ok, 1 failed + recovered, 2 refused,
                                                              3 failed and recovery incomplete
Autostart: the updater restarts the app through the LaunchAgent in.scalefox.user / scheduled task "Scalefox", so
the update scenarios need autostart. --autostart auto (default) turns it on ONLY on a GitHub-hosted runner
(GITHUB_ACTIONS=true, a throwaway VM) by re-running the installer without --no-autostart; anywhere else it stays
off and cannot be forced on (CONTRACT.md: never install a real LaunchAgent / task on a real computer).
Safety: refuses ports below 5199 and any path under the real ~/Scalefox, ~/ScalefoxData or ~/.sale-fox;
refuses to run outside CI unless --allow-local is given. This script never opens a browser (--no-browser).
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import signal
import sqlite3
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

WIN = os.name == "nt"
SEMVER_TAG = re.compile(r"^v(\d+)\.(\d+)\.(\d+)$")
HEALTH_TIMEOUT = int(os.environ.get("SCALEFOX_E2E_HEALTH_TIMEOUT", "240"))
UPDATE_TIMEOUT = int(os.environ.get("SCALEFOX_E2E_UPDATE_TIMEOUT", "1500"))
RESULTS: list[tuple[str, str, str]] = []  # (scenario, PASS/FAIL/SKIP, detail)


class Fail(Exception):
    pass


def log(msg: str) -> None:
    print(f"[e2e {time.strftime('%H:%M:%S')}] {msg}", flush=True)


def tag_tuple(tag: str) -> tuple[int, int, int]:
    m = SEMVER_TAG.match(tag)
    if not m:
        raise Fail(f"not a release tag vX.Y.Z: {tag}")
    return int(m.group(1)), int(m.group(2)), int(m.group(3))


def run(cmd: list, cwd: Path | None = None, env: dict | None = None, timeout: int = 900,
        check: bool = True, log_to: Path | None = None) -> subprocess.CompletedProcess:
    cmd = [str(c) for c in cmd]
    log("+ " + " ".join(cmd))
    proc = subprocess.run(cmd, cwd=cwd, env=env, timeout=timeout, text=True, encoding="utf-8",
                          errors="replace", stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    out = proc.stdout or ""
    if log_to:
        log_to.parent.mkdir(parents=True, exist_ok=True)
        with open(log_to, "a", encoding="utf-8") as fh:
            fh.write(f"\n$ {' '.join(cmd)}\n{out}\n[exit {proc.returncode}]\n")
    tail = "\n".join(out.splitlines()[-40:])
    if tail:
        print(tail, flush=True)
    if check and proc.returncode:
        raise Fail(f"exit {proc.returncode}: {' '.join(cmd)}")
    return proc


def git(repo: Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=repo, check=True, text=True, capture_output=True).stdout.strip()


# ------------------------------------------------------------------ HTTP
def http_get(port: int, path: str, timeout: float = 4.0) -> tuple[int, str]:
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}{path}", timeout=timeout) as r:
            return r.status, r.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        return e.code, ""
    except Exception:  # noqa: BLE001 - connection refused / timeout while starting
        return 0, ""


def wait_health(port: int, timeout: int = HEALTH_TIMEOUT, want: int = 200) -> None:
    deadline = time.time() + timeout
    last = 0
    while time.time() < deadline:
        last, _ = http_get(port, "/health")
        if last == want:
            return
        time.sleep(2)
    raise Fail(f"GET /health on port {port} did not return {want} within {timeout}s (last status {last or 'no answer'})")


def started_marker(port: int) -> str:
    code, body = http_get(port, "/api/build-info")
    if code != 200:
        return ""
    try:
        return str(json.loads(body).get("backend_started", ""))
    except ValueError:
        return ""


def wait_restarted(port: int, before: str, timeout: int = HEALTH_TIMEOUT) -> None:
    deadline = time.time() + timeout
    while time.time() < deadline:
        now = started_marker(port)
        if now and now != before and http_get(port, "/health")[0] == 200:
            return
        time.sleep(2)
    raise Fail(f"app on port {port} was not restarted after the update (backend_started still {before!r})")


# ------------------------------------------------------------------ install layout
class Install:
    def __init__(self, root: Path, port: int, name: str):
        self.name = name
        self.home = root / "Scalefox"
        self.data = root / "ScalefoxData"
        self.port = port
        self.logs = root / "ci-logs"
        self.launcher: subprocess.Popen | None = None
        self.installer: Path | None = None
        self.autostart = False

    agents_dir: Path | None = None  # set when autostart is off: the installer then never looks at ~/Library

    def env(self) -> dict:
        env = dict(os.environ)
        env.update({"SCALEFOX_HOME": str(self.home), "SCALEFOX_DATA_DIR": str(self.data),
                    "SCALEFOX_PORT": str(self.port), "PYTHONUNBUFFERED": "1"})
        if self.agents_dir:
            env["SCALEFOX_LAUNCHAGENTS_DIR"] = str(self.agents_dir)
        return env

    def python(self) -> Path:
        """Python for launcher.py / update.py: launcher-venv (stdlib only), else the running release's venv."""
        tag = self.current()
        cands = [self.home / "launcher-venv", self.home / f"venv-{tag}", self.home / "venv"]
        cands += sorted(self.home.glob("venv*"), key=lambda p: p.stat().st_mtime, reverse=True)
        for v in cands:
            exe = v / ("Scripts/python.exe" if WIN else "bin/python")
            if exe.exists():
                return exe
        raise Fail(f"no venv python under {self.home} (expected launcher-venv/ or venv-<tag>/)")

    def version(self) -> str:
        f = self.home / "VERSION"
        return f.read_text(encoding="utf-8").strip() if f.is_file() else ""

    def current(self) -> str:
        link, txt = self.home / "current", self.home / "current.txt"
        if txt.is_file():
            return txt.read_text(encoding="utf-8").strip()
        if link.is_symlink() or link.exists():
            return Path(os.path.realpath(link)).name
        return ""

    def assert_on(self, tag: str) -> None:
        v, c = self.version(), self.current()
        if v.lstrip("v") != tag.lstrip("v"):
            raise Fail(f"{self.home}/VERSION is {v!r}, expected {tag}")
        if c != tag:
            raise Fail(f"current points to {c!r}, expected {tag}")
        if not (self.home / "releases" / tag).is_dir():
            raise Fail(f"releases/{tag} missing")
        log(f"OK {self.name}: VERSION + current = {tag}")

    def _installer(self, source: Path, tag: str | None, autostart: bool) -> None:
        installer = source / "installer" / "install.py"
        if not installer.is_file():
            raise Fail(f"{installer} not found")
        self.installer = installer
        help_text = subprocess.run([sys.executable, str(installer), "--help"], cwd=source, env=self.env(),
                                   capture_output=True, text=True, timeout=120).stdout
        cmd: list = [sys.executable, installer, "--source", source]
        if tag and "--tag" in help_text:
            cmd += ["--tag", tag]
        if not autostart:
            cmd.append("--no-autostart")
        for flag in ("--no-shortcut", "--no-browser"):
            if flag in help_text:
                cmd.append(flag)
        if "--port" in help_text:
            cmd += ["--port", self.port]
        run(cmd, cwd=source, env=self.env(), timeout=2400, log_to=self.logs / "install.log")

    def install(self, source: Path, tag: str, autostart: bool = False) -> None:
        self._installer(source, tag, autostart)
        self.autostart = autostart
        for need in (self.home / "launcher.py", self.data / "api_token"):
            if not need.exists():
                raise Fail(f"installer finished but {need} is missing")
        wait_health(self.port)  # the installer starts the launcher itself (installer step 12)
        log(f"OK {self.name}: installed, /health 200 on port {self.port}"
            + (" (autostart on)" if autostart else " (--no-autostart)"))

    def enable_autostart(self, source: Path) -> None:
        """Repair run without --no-autostart (keeps the installed version) so the updater can restart the app."""
        self._installer(source, None, autostart=True)
        self.autostart = True
        wait_health(self.port)
        log(f"OK {self.name}: autostart registered (throwaway runner), /health 200")

    def start(self) -> None:
        """Only for installers that do not start the app themselves (the local fake used to test this script)."""
        if http_get(self.port, "/health")[0] == 200:
            return
        self.logs.mkdir(parents=True, exist_ok=True)
        out = open(self.logs / "launcher-stdout.log", "a", encoding="utf-8")
        kwargs: dict = {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP} if WIN else {"start_new_session": True}
        self.launcher = subprocess.Popen([str(self.python()), str(self.home / "launcher.py")], cwd=self.home,
                                         env=self.env(), stdout=out, stderr=subprocess.STDOUT, **kwargs)
        wait_health(self.port)

    def stop(self) -> None:
        try:
            if self.autostart and self.installer:
                run([sys.executable, self.installer, "--uninstall"], env=self.env(), timeout=600, check=False,
                    log_to=self.logs / "uninstall.log")  # removes code + autostart, keeps data
            elif (self.home / "launcher.py").is_file():
                run([self.python(), self.home / "launcher.py", "--stop"], env=self.env(), timeout=120,
                    check=False, log_to=self.logs / "stop.log")
        except Exception as exc:  # noqa: BLE001
            log(f"warn: clean stop failed: {exc}")
        if self.launcher and self.launcher.poll() is None:
            try:
                if WIN:
                    subprocess.run(["taskkill", "/T", "/F", "/PID", str(self.launcher.pid)], capture_output=True)
                else:
                    os.killpg(self.launcher.pid, signal.SIGTERM)
                self.launcher.wait(timeout=20)
            except Exception:  # noqa: BLE001
                pass
        kill_by_path(self.home)

    def collect_logs(self, dest: Path) -> None:
        dest.mkdir(parents=True, exist_ok=True)
        for src in [self.logs, self.data / "logs", self.home / "installer.log"]:
            if src.is_dir():
                shutil.copytree(src, dest / src.name, dirs_exist_ok=True)
            elif src.is_file():
                shutil.copy2(src, dest / src.name)


def kill_by_path(path: Path) -> None:
    """Stop every process whose command line mentions this scratch install (launcher, app, self-test app)."""
    needle, me = str(path), os.getpid()
    pids: list[int] = []
    try:
        if WIN:
            ps = ("Get-CimInstance Win32_Process | Select-Object ProcessId,CommandLine | ConvertTo-Json -Compress")
            raw = subprocess.run(["powershell", "-NoProfile", "-Command", ps], capture_output=True, text=True,
                                 timeout=60).stdout or "[]"
            rows = json.loads(raw)
            rows = rows if isinstance(rows, list) else [rows]
            pids = [r["ProcessId"] for r in rows if needle.lower() in (r.get("CommandLine") or "").lower()]
        else:
            raw = subprocess.run(["ps", "-axo", "pid=,command="], capture_output=True, text=True).stdout
            for line in raw.splitlines():
                pid, _, cmd = line.strip().partition(" ")
                if needle in cmd:
                    pids.append(int(pid))
    except Exception as exc:  # noqa: BLE001
        log(f"warn: could not list processes: {exc}")
    for pid in pids:
        if pid == me:
            continue
        try:
            if WIN:
                subprocess.run(["taskkill", "/T", "/F", "/PID", str(pid)], capture_output=True)
            else:
                os.kill(pid, signal.SIGKILL)
        except Exception:  # noqa: BLE001
            pass


# ------------------------------------------------------------------ data
SENTINELS = {
    "ci-sentinel/notes.txt": "release gate sentinel - must survive every update and rollback\n",
    "cards/ci-sentinel.json": json.dumps({"schema_version": 1, "note": "dummy, not a card"}) + "\n",
    "chrome-profiles/flipkart/account_1/ci-sentinel.txt": "profile folders are never touched by updates\n",
    "chrome-profiles/amazon/account_2/Default/Preferences": json.dumps({"ci": True}) + "\n",
}


def seed(inst: Install) -> None:
    for rel, text in SENTINELS.items():
        p = inst.data / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")
    db = inst.data / "db" / "ci_sentinel.sqlite3"
    db.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(db) as con:
        con.execute("CREATE TABLE IF NOT EXISTS orders (id INTEGER PRIMARY KEY, ref TEXT)")
        con.executemany("INSERT INTO orders (ref) VALUES (?)", [(f"CI-{i:04d}",) for i in range(250)])
    con.close()
    log(f"seeded {len(SENTINELS) + 1} sentinel files in {inst.data}")


def snapshot(inst: Install) -> dict:
    files = {}
    for p in inst.data.rglob("*"):
        rel = p.relative_to(inst.data).as_posix()
        if p.is_file() and not rel.startswith(("logs/", "backups/")):
            files[rel] = hashlib.sha256(p.read_bytes()).hexdigest()
    return files


def assert_data_intact(inst: Install, before: dict) -> None:
    after = snapshot(inst)
    must_equal = [k for k in before if k in SENTINELS or k == "db/ci_sentinel.sqlite3" or k == "api_token"]
    missing = sorted(k for k in before if k not in after)
    changed = sorted(k for k in must_equal if after.get(k) != before[k])
    if missing or changed:
        raise Fail(f"data NOT intact in {inst.data}: missing={missing} changed={changed}")
    with sqlite3.connect(inst.data / "db" / "ci_sentinel.sqlite3") as con:
        n = con.execute("SELECT COUNT(*) FROM orders").fetchone()[0]
    con.close()
    if n != 250:
        raise Fail(f"sentinel database has {n} rows, expected 250")
    app_changed = sorted(k for k in before if k not in must_equal and after.get(k) != before[k])
    log(f"OK {inst.name}: data intact ({len(must_equal)} sentinels identical, {len(before)} files present"
        + (f"; app-owned files rewritten by the app: {app_changed}" if app_changed else "") + ")")


def backup_names(inst: Install) -> set:
    b = inst.data / "backups"
    return {p.name for p in b.iterdir() if p.is_dir()} if b.is_dir() else set()


# ------------------------------------------------------------------ updates
def update_command(inst: Install, source: Path, tag: str) -> tuple[list, dict]:
    update_py = inst.home / "update.py"
    if not update_py.is_file():
        raise Fail(f"{update_py} missing (CONTRACT.md: install root holds update.py)")
    py = inst.python()
    help_text = subprocess.run([str(py), str(update_py), "--help"], cwd=inst.home, env=inst.env(),
                               capture_output=True, text=True, timeout=120).stdout
    cmd: list = [py, update_py]
    if "--apply" in help_text:
        cmd.append("--apply")
    if "--repo" in help_text:
        cmd += ["--repo", source]
    elif "--source" in help_text:
        cmd += ["--source", source]
    else:
        raise Fail("update.py --help lists neither --repo nor --source: it cannot update from a local mirror")
    if "--tag" in help_text:
        cmd += ["--tag", tag]
    return cmd, inst.env()


def do_update(inst: Install, source: Path, tag: str) -> int:
    cmd, env = update_command(inst, source, tag)
    return run(cmd, cwd=inst.home, env=env, timeout=UPDATE_TIMEOUT, check=False,
               log_to=inst.logs / f"update-{tag}.log").returncode


def expect_good_update(inst: Install, source: Path, tag: str) -> None:
    before_data, before_start, before_backups = snapshot(inst), started_marker(inst.port), backup_names(inst)
    code = do_update(inst, source, tag)
    if code:
        raise Fail(f"update to {tag} exited {code}")
    inst.assert_on(tag)
    wait_restarted(inst.port, before_start)
    assert_data_intact(inst, before_data)
    if not backup_names(inst) - before_backups:
        raise Fail("no new backups/<timestamp>/ folder after the update (CONTRACT.md: backup before switching)")
    releases = sorted(p.name for p in (inst.home / "releases").iterdir() if p.is_dir())
    if len(releases) > 2:
        log(f"warn: {len(releases)} release folders kept {releases} (CONTRACT.md says keep the last 2)")


def expect_rollback(inst: Install, source: Path, tag: str, good: str, kind: str) -> None:
    before_data = snapshot(inst)
    code = do_update(inst, source, tag)
    meaning = {0: "reported success", 2: "refused (something looked busy)", 3: "recovery INCOMPLETE"}
    if code != 1:  # 1 = failed and recovered (updater/README.md)
        raise Fail(f"{kind}: update to broken {tag} exited {code} ({meaning.get(code, 'unexpected')}), expected 1")
    inst.assert_on(good)
    try:
        wait_health(inst.port)
    except Fail:
        # the updater may have stopped the app and restarted the launcher as part of the rollback; give the
        # launcher's own crash-restart loop a second window before calling it a failure
        wait_health(inst.port)
    assert_data_intact(inst, before_data)
    log(f"OK {inst.name}: {kind} -> refused/rolled back to {good}, healthy, data intact")


HEALTH_BREAK = '''
# --- CI release gate only (never released): passes the updater self-test, fails on the real port ---
@app.before_request
def _ci_broken_after_switch():
    if request.path == "/health" and os.environ.get("PORT", "") == "{port}":
        return jsonify({{"status": "broken on purpose by the release gate"}}), 503
    return None


'''


def make_mirror(checkout: Path, dest: Path) -> Path:
    if dest.exists():
        shutil.rmtree(dest)
    run(["git", "clone", "--quiet", "--no-local", checkout, dest])
    run(["git", "-C", dest, "fetch", "--quiet", "--tags", checkout])
    for k, v in (("user.name", "Scalefox release gate"), ("user.email", "release-gate@localhost"),
                 ("commit.gpgsign", "false"), ("tag.gpgsign", "false")):
        git(dest, "config", k, v)
    return dest


def synth_tag(mirror: Path, base: str, new: str, mutate, message: str) -> None:
    """Commit on top of `base` in the local mirror and tag it `new` (exists only in this runner)."""
    git(mirror, "checkout", "--quiet", "--detach", base)
    (mirror / "VERSION").write_text(new.lstrip("v") + "\n", encoding="utf-8")
    mutate(mirror)
    git(mirror, "add", "-A")
    git(mirror, "commit", "--quiet", "-m", message)
    git(mirror, "tag", "-a", new, "-m", message)
    log(f"mirror: {new} = {base} + '{message}'")


def break_import(repo: Path) -> None:
    app = repo / "sale-fox-backend-main" / "app.py"
    app.write_text('raise SystemExit("release gate: deliberately broken release")\n' + app.read_text("utf-8"),
                   encoding="utf-8")


def break_dependency(repo: Path) -> None:
    lock = repo / "requirements.lock"
    if not lock.is_file():
        raise Fail("requirements.lock missing in the release (CONTRACT.md: pinned dependencies)")
    with open(lock, "a", encoding="utf-8") as fh:
        fh.write("scalefox-release-gate-missing-package==0.0.0\n")


def break_health_after_switch(port: int):
    def mutate(repo: Path) -> None:
        app = repo / "sale-fox-backend-main" / "app.py"
        text = app.read_text("utf-8")
        anchor = '\nif __name__ == "__main__":'
        if anchor not in text:
            raise Fail("app.py has no `if __name__ == \"__main__\":` block to insert the broken /health before")
        app.write_text(text.replace(anchor, "\n" + HEALTH_BREAK.format(port=port) + anchor.lstrip("\n"), 1),
                       encoding="utf-8")
    return mutate


def bump(tag: str, n: int) -> str:
    a, b, c = tag_tuple(tag)
    return f"v{a}.{b}.{c + n}"


def previous_tag(checkout: Path, tag: str) -> str | None:
    tags = [t for t in git(checkout, "tag", "--list", "v*").split() if SEMVER_TAG.match(t)]
    older = sorted((t for t in tags if tag_tuple(t) < tag_tuple(tag)), key=tag_tuple)
    return older[-1] if older else None


# ------------------------------------------------------------------ scenarios
def scenario(name: str, fn, inst: Install | None, artifacts: Path) -> bool:
    log(f"===== {name}")
    try:
        detail = fn() or ""
        RESULTS.append((name, "SKIP" if detail.startswith("SKIP") else "PASS", detail))
        return True
    except Exception as exc:  # noqa: BLE001
        log(f"FAIL {name}: {exc}")
        RESULTS.append((name, "FAIL", str(exc)))
        return False
    finally:
        if inst:
            inst.collect_logs(artifacts / inst.name)


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--repo", default=".", help="checkout of the tag being released")
    p.add_argument("--tag", required=True)
    p.add_argument("--work", required=True, help="scratch folder (RUNNER_TEMP)")
    p.add_argument("--port", type=int, default=5199)
    p.add_argument("--allow-local", action="store_true", help="run outside CI (scratch paths only)")
    p.add_argument("--scenarios", default="ABCD", help="subset to run, e.g. B (default ABCD)")
    p.add_argument("--autostart", choices=["auto", "off"], default="auto",
                   help="auto: register autostart for the update scenarios only on a GitHub-hosted runner")
    args = p.parse_args()
    on_github_runner = os.environ.get("GITHUB_ACTIONS") == "true" and os.environ.get("RUNNER_ENVIRONMENT") == "github-hosted"
    use_autostart = args.autostart == "auto" and on_github_runner and not args.allow_local
    log(f"autostart for update scenarios: {'ON (throwaway GitHub runner)' if use_autostart else 'off'}")
    if not use_autostart:
        Install.agents_dir = Path(args.work).resolve() / "LaunchAgents-unused"
    want = set(args.scenarios.upper())

    checkout = Path(args.repo).resolve()
    work = Path(args.work).resolve()
    tag_tuple(args.tag)
    if not os.environ.get("CI") and not args.allow_local:
        sys.exit("refusing to run outside CI without --allow-local")
    if args.port < 5199:
        sys.exit("refusing a port below 5199 (5077 belongs to a real install)")
    real = [Path.home() / n for n in ("Scalefox", "ScalefoxData", ".sale-fox")]
    if any(work == r or r in work.parents for r in real):
        sys.exit(f"refusing to use {work}: inside a real Scalefox folder")
    if (checkout / "VERSION").read_text(encoding="utf-8").strip() != args.tag.lstrip("v"):
        sys.exit(f"VERSION in {checkout} does not match {args.tag}")
    work.mkdir(parents=True, exist_ok=True)
    artifacts = work / "artifacts"
    mirror = make_mirror(checkout, work / "mirror.git-work")
    tag = args.tag
    ok = True

    # ---- A: previous tag -> this tag
    prev = previous_tag(checkout, tag)
    inst_a = Install(work / "a", args.port + 1, "A-previous-to-this")

    def scen_a():
        if not prev:
            return "SKIP: no earlier vX.Y.Z tag (first release)"
        src = work / f"src-{prev}"
        if src.exists():
            shutil.rmtree(src)
        run(["git", "clone", "--quiet", "--no-local", "--branch", prev, checkout, src])
        if not (src / "installer" / "install.py").is_file():
            return f"SKIP: {prev} has no installer/install.py (predates the installer)"
        inst_a.install(src, prev, autostart=use_autostart)
        inst_a.assert_on(prev)
        inst_a.start()  # no-op when the installer already started it
        seed(inst_a)
        expect_good_update(inst_a, mirror, tag)
        return f"{prev} -> {tag}"

    try:
        if "A" in want:
            ok &= scenario("A update previous tag -> this tag", scen_a, inst_a, artifacts)
    finally:
        inst_a.stop()

    # ---- B, C, D share one install of this tag
    inst = Install(work / "b", args.port, "B-clean-install")
    nxt = bump(tag, 1)

    def scen_b():
        inst.install(checkout, tag, autostart=False)  # the clean install itself: --no-autostart
        inst.assert_on(tag)
        inst.start()  # no-op when the installer already started it
        code, body = http_get(inst.port, "/api/build-info")
        bundle = json.loads(body).get("frontend", "") if code == 200 else ""
        index = (checkout / "frontend-dist" / "index.html").read_text("utf-8")
        if not bundle or bundle not in index:
            raise Fail(f"dashboard not served from frontend-dist (build-info frontend={bundle!r})")
        log(f"OK dashboard bundle {bundle} served")
        seed(inst)
        return f"installed {tag}, /health 200, dashboard {bundle}"

    def scen_c():
        if use_autostart:
            inst.enable_autostart(checkout)
            inst.assert_on(tag)
        synth_tag(mirror, tag, nxt, lambda r: (r / "ci-release-gate.txt").write_text("good update\n"),
                  "release gate: harmless next version")
        expect_good_update(inst, mirror, nxt)
        return f"{tag} -> {nxt} (synthetic)"

    broken = [
        ("D1 broken update: app fails at import", break_import),
        ("D2 broken update: dependency cannot install", break_dependency),
        ("D3 broken update: /health fails after switch", break_health_after_switch(args.port)),
    ]
    try:
        b_ok = scenario("B clean install of this tag", scen_b, inst, artifacts)
        c_ok = b_ok and "C" in want and scenario("C update this tag -> next (data present)", scen_c, inst, artifacts)
        ok &= b_ok and (c_ok or "C" not in want)
        base = nxt if c_ok else (inst.current() or tag)  # roll-back target = whatever is installed now
        for i, (name, mutate) in enumerate(broken, start=2):
            if "D" not in want:
                break
            if not b_ok:
                RESULTS.append((name, "FAIL", "not run: clean install failed"))
                ok = False
                continue
            bad = bump(tag, i)

            def scen_d(mutate=mutate, bad=bad, name=name):
                synth_tag(mirror, base, bad, mutate, f"release gate: {name}")
                expect_rollback(inst, mirror, bad, base, name.split(":")[1].strip())
                return f"{bad} refused, still on {base}"

            ok &= scenario(name, scen_d, inst, artifacts)
    finally:
        inst.stop()

    print("\n================ release gate summary " + ("(Windows)" if WIN else f"({sys.platform})"))
    for name, status, detail in RESULTS:
        print(f"{status:4}  {name}  -  {detail}")
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a", encoding="utf-8") as fh:
            fh.write(f"### Release gate {tag} on {'Windows' if WIN else sys.platform}\n\n| result | scenario | detail |\n|---|---|---|\n")
            for name, status, detail in RESULTS:
                fh.write(f"| {status} | {name} | {detail.replace('|', '/')} |\n")
    (artifacts).mkdir(parents=True, exist_ok=True)
    (artifacts / "results.json").write_text(json.dumps(RESULTS, indent=2), encoding="utf-8")
    return 0 if ok and all(s != "FAIL" for _, s, _ in RESULTS) else 1


if __name__ == "__main__":
    sys.exit(main())
