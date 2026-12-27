#!/usr/bin/env python3
"""Report only: does a headless Chrome open DevTools under the test environment? (CI run 52064406830, Windows.)

Every Selenium Chrome of the Windows backend shards failed with "DevToolsActivePort file doesn't exist", and a
Chrome started directly by test_chrome_ownership_real was running but never answered on its DevTools port.
run_tests.py moves USERPROFILE / HOME to a scratch folder; Windows expands the per-user shell folders
(%USERPROFILE%\\AppData\\Local ...) with that value. This probe starts a headless Chrome on a temp profile:

  runner       the job's own environment
  empty-home   USERPROFILE / HOME on an empty folder (run_tests.py before win_profile_folders)
  run_tests    run_tests.isolated_env() as the tests get it now

each once directly (DevTools /json/version within 25 s) and once through Selenium (webdriver.Chrome), and prints a
table (also to the job summary). Exit code 0 unless the probe itself cannot run; the tests decide the job.

  python .github/workflows/support/chrome_start_probe.py --work "$RUNNER_TEMP/chrome-probe"
"""
from __future__ import annotations

import argparse
import os
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[2]
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(REPO / "sale-fox-backend-main" / "automation"))
sys.path.insert(0, str(REPO / "sale-fox-backend-main"))

SELENIUM_CHILD = r'''
import sys
from selenium import webdriver
o = webdriver.ChromeOptions(); o.add_argument("--headless=new")
try:
    d = webdriver.Chrome(options=o)
    d.get("data:text/html,<p id=x>ok</p>")
    print("OK", d.find_element("id", "x").text, d.capabilities.get("browserVersion"))
    d.quit()
except Exception as exc:
    print("FAIL", type(exc).__name__, str(exc).splitlines()[0][:200])
'''


def free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def alive(port: int) -> bool:
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/json/version", timeout=1.5) as r:
            return r.status == 200
    except Exception:  # noqa: BLE001
        return False


def stop(proc: subprocess.Popen) -> None:
    if proc.poll() is not None:
        return
    if os.name == "nt":
        subprocess.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"], capture_output=True)
    else:
        proc.kill()
    try:
        proc.wait(10)
    except subprocess.TimeoutExpired:
        pass


def direct(chrome: str, env: dict, work: Path, label: str) -> str:
    profile = Path(tempfile.mkdtemp(prefix=f"profile-{label}-", dir=work))
    log = work / f"chrome-{label}.log"
    port = free_port()
    cmd = [chrome, f"--user-data-dir={profile}", f"--remote-debugging-port={port}", "--headless=new", "--no-first-run",
           "--no-default-browser-check", "--enable-logging=stderr", "--v=0", "about:blank"]
    start = time.time()
    with open(log, "wb") as out:
        proc = subprocess.Popen(cmd, env=env, stdout=out, stderr=subprocess.STDOUT)
        ok = False
        while time.time() - start < 25 and proc.poll() is None:
            if alive(port):
                ok = True
                break
            time.sleep(0.3)
        took = time.time() - start
        code = proc.poll()
        stop(proc)
    if ok:
        return f"OK in {took:.1f}s"
    tail = log.read_text(encoding="utf-8", errors="replace").strip().splitlines()[-3:]
    return f"NO DEVTOOLS after {took:.0f}s (exit {code}); log: {' | '.join(t[:160] for t in tail)}"


def via_selenium(env: dict) -> str:
    try:
        res = subprocess.run([sys.executable, "-c", SELENIUM_CHILD], env=env, capture_output=True, text=True, timeout=120)
    except subprocess.TimeoutExpired:
        return "TIMEOUT (120 s)"
    lines = (res.stdout or res.stderr or "").strip().splitlines()
    return lines[-1][:240] if lines else f"no output (exit {res.returncode})"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--work", required=True)
    args = ap.parse_args()
    work = Path(args.work)
    work.mkdir(parents=True, exist_ok=True)
    import chrome_session
    import run_tests
    chrome = chrome_session.find_chrome_binary()
    empty = Path(tempfile.mkdtemp(prefix="empty-home-", dir=work))
    scratch = Path(tempfile.mkdtemp(prefix="run-tests-", dir=work))
    variants = {
        "runner": dict(os.environ),
        "empty-home": {**os.environ, "HOME": str(empty), "USERPROFILE": str(empty)},
        "run_tests": run_tests.isolated_env(scratch),
    }
    rows = [f"Chrome: {chrome} (exists: {Path(chrome).is_file()})", "",
            "| environment | direct launch (DevTools) | Selenium webdriver.Chrome |", "|---|---|---|"]
    for label, env in variants.items():
        rows.append(f"| {label} | {direct(chrome, env, work, label)} | {via_selenium(env)} |")
    text = "\n".join(rows)
    print(text)
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a", encoding="utf-8") as fh:
            fh.write("### Chrome start probe (report only)\n\n" + text + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
