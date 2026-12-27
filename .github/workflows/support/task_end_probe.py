#!/usr/bin/env python3
"""Probe for the Windows audit's open question (P1-16): does `schtasks /End` kill the task's CHILD processes?

The in-app updater runs detached from the app, which the launcher started, which the scheduled task "Scalefox"
started; checkout Chrome windows are detached children of the app too. update.py stops the live app with
`schtasks /End /TN Scalefox`. If Task Scheduler ends the whole process tree / job, an in-app update would kill itself
and every open checkout window.

This registers a throwaway task (same XML shape as installer/install.py windows_task_xml, its own name), whose action
starts probe_parent (python), which starts:
  - an app-like child:    CREATE_NO_WINDOW | CREATE_NEW_PROCESS_GROUP   (as launcher.py starts the app)
  - a detached child:     DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP   (as the app starts the updater / Chrome)
  - a headless Chrome:    detached, when Chrome is installed            (like a checkout window)
then runs `schtasks /End` and reports which processes survived. It only REPORTS (exit 0 unless the probe itself
could not run); the release does not depend on it. Tries LogonType InteractiveToken first (what the installer
registers), then S4U if the interactive task cannot start on this runner.

  python .github/workflows/support/task_end_probe.py --work "%RUNNER_TEMP%\\task-probe"
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[2]
TASK = "ScalefoxCIProbe"  # never "Scalefox"

PARENT = r'''
import json, os, subprocess, sys, time
from pathlib import Path
work = Path(sys.argv[1])
kids = {"parent": os.getpid()}
sleeper = [sys.executable, "-c", "import time; time.sleep(900)"]
kids["app_like"] = subprocess.Popen(sleeper, creationflags=0x08000000 | 0x00000200).pid
kids["detached"] = subprocess.Popen(sleeper, creationflags=0x00000008 | 0x00000200, close_fds=True).pid
chrome = sys.argv[2] if len(sys.argv) > 2 else ""
if chrome and os.path.exists(chrome):
    kids["chrome"] = subprocess.Popen([chrome, "--headless=new", "--no-first-run", "--no-default-browser-check",
                                      "--user-data-dir=" + str(work / "chrome-profile"), "about:blank"],
                                     creationflags=0x00000008 | 0x00000200, close_fds=True).pid
(work / "pids.json").write_text(json.dumps(kids), encoding="utf-8")
time.sleep(900)
'''


def log(msg: str) -> None:
    print(f"[task-probe {time.strftime('%H:%M:%S')}] {msg}", flush=True)


def alive(pid: int) -> bool:
    import ctypes
    from ctypes import wintypes
    k = ctypes.windll.kernel32
    h = k.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not h:
        return False
    try:
        code = wintypes.DWORD()
        return bool(k.GetExitCodeProcess(h, ctypes.byref(code))) and code.value == 259  # STILL_ACTIVE
    finally:
        k.CloseHandle(h)


def schtasks(*args: str) -> subprocess.CompletedProcess:
    proc = subprocess.run(["schtasks", *args], capture_output=True, text=True, errors="replace", timeout=120)
    log(f"schtasks {' '.join(args[:3])} -> {proc.returncode} {(proc.stdout + proc.stderr).strip()[:200]}")
    return proc


def task_xml(logon_type: str, python: str, parent: Path, work: Path, chrome: str) -> str:
    sys.path.insert(0, str(REPO / "installer"))
    import install  # the installer's own XML, so the probe has the real task's settings (priority, restart ...)
    xml = install.windows_task_xml(python, str(parent), str(work), install.windows_user())
    xml = xml.replace(f"<URI>\\{install.WINDOWS_TASK_NAME}</URI>", f"<URI>\\{TASK}</URI>")
    xml = xml.replace(f'<Arguments>"{parent}" --wait-lock</Arguments>',
                      f'<Arguments>"{parent}" "{work}" "{chrome}"</Arguments>')
    return xml.replace("<LogonType>InteractiveToken</LogonType>", f"<LogonType>{logon_type}</LogonType>")


def find_chrome() -> str:
    for base in (os.environ.get("PROGRAMFILES", ""), os.environ.get("PROGRAMFILES(X86)", ""),
                 os.environ.get("LOCALAPPDATA", "")):
        cand = Path(base) / "Google" / "Chrome" / "Application" / "chrome.exe"
        if base and cand.is_file():
            return str(cand)
    return ""


def probe(work: Path, logon_type: str) -> dict:
    work.mkdir(parents=True, exist_ok=True)
    (work / "pids.json").unlink(missing_ok=True)
    parent = work / "probe_parent.py"
    parent.write_text(PARENT, encoding="utf-8")
    chrome = find_chrome()
    xml_path = work / f"task-{logon_type}.xml"
    xml_path.write_text(task_xml(logon_type, sys.executable, parent, work, chrome), encoding="utf-16")
    schtasks("/Delete", "/TN", TASK, "/F")
    created = schtasks("/Create", "/TN", TASK, "/XML", str(xml_path), "/F")
    if created.returncode:
        return {"logon_type": logon_type, "ran": False, "error": "create failed: " + created.stderr.strip()[:300]}
    started = schtasks("/Run", "/TN", TASK)
    end = time.time() + 60
    while time.time() < end and not (work / "pids.json").exists():
        time.sleep(1)
    if not (work / "pids.json").exists():
        q = schtasks("/Query", "/TN", TASK, "/V", "/FO", "LIST")
        schtasks("/Delete", "/TN", TASK, "/F")
        return {"logon_type": logon_type, "ran": False, "run_rc": started.returncode,
                "error": "the task did not start its action within 60 s", "query": q.stdout[-1500:]}
    time.sleep(3)
    pids = json.loads((work / "pids.json").read_text(encoding="utf-8"))
    before = {k: alive(v) for k, v in pids.items()}
    ended = schtasks("/End", "/TN", TASK)
    time.sleep(8)
    after = {k: alive(v) for k, v in pids.items()}
    for pid in pids.values():  # clean up whatever survived
        subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True)
    schtasks("/Delete", "/TN", TASK, "/F")
    return {"logon_type": logon_type, "ran": True, "end_rc": ended.returncode, "pids": pids,
            "alive_before_end": before, "alive_after_end": after, "chrome": bool(chrome)}


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--work", required=True)
    a = ap.parse_args()
    if os.name != "nt":
        print("Windows only")
        return 2
    if os.environ.get("GITHUB_ACTIONS") != "true":
        print("refusing to register a scheduled task outside GitHub Actions (throwaway runner only)")
        return 2
    work = Path(a.work)
    results = [probe(work / "interactive", "InteractiveToken")]
    if not results[0]["ran"]:
        results.append(probe(work / "s4u", "S4U"))
    (work / "task-end-probe.json").write_text(json.dumps(results, indent=1), encoding="utf-8")
    lines = ["## schtasks /End probe (Windows audit P1-16)", "",
             "| Logon type | Task ran | Process | Alive before /End | Alive after /End |", "|---|---|---|---|---|"]
    for r in results:
        if not r["ran"]:
            lines.append(f"| {r['logon_type']} | no ({r.get('error', '')}) | - | - | - |")
            continue
        for name in r["pids"]:
            lines.append(f"| {r['logon_type']} | yes | {name} | {r['alive_before_end'][name]} | "
                         f"{r['alive_after_end'][name]} |")
    ran = [r for r in results if r["ran"]]
    if ran:
        r = ran[-1]
        kept = [n for n in ("app_like", "detached", "chrome") if r["alive_after_end"].get(n)]
        lost = [n for n in ("app_like", "detached", "chrome") if n in r["pids"] and not r["alive_after_end"].get(n)]
        lines += ["", f"Answer: after /End the parent is {'ALIVE' if r['alive_after_end']['parent'] else 'gone'}; "
                      f"children that survived: {kept or 'none'}; children that were killed: {lost or 'none'}."]
    else:
        lines += ["", "Answer: unknown - no task could be started on this runner (see the error column)."]
    text = "\n".join(lines) + "\n"
    print(text)
    if os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as fh:
            fh.write(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
