#!/usr/bin/env python3
"""Run Scalefox tests the same way in CI and in scripts/release.py.

  python .github/workflows/support/run_tests.py backend [--shard 2/4] [--smoke]
  python .github/workflows/support/run_tests.py dir installer/tests [--required]
  ... [-v] [--timeout SECONDS]   (a hung run prints every thread's stack, then stops with exit 1)

backend   unittest modules test_*.py in sale-fox-backend-main/ (one process per call).
          --module NAME  only this module (repeatable)
          --shard I/N  deterministic split, files balanced by size (I is 1-based)
          --smoke      only smoke tests: modules containing `mark.smoke` (the updater self-test marker) or a
                       line `SMOKE = True`; if no module is marked, the fallback list SMOKE_FALLBACK is used
dir       tests in another folder (installer/tests, updater/tests): `unittest discover -s <folder>` run from
          the folder's parent; if that finds no tests and pytest is installed, pytest. A missing folder (or no
          tests) is skipped with a notice unless --required is given.

Every run is isolated: HOME / USERPROFILE / SCALEFOX_* / SALEFOX_* paths point into a fresh scratch folder, so
tests can never read or write a real ~/.sale-fox, ~/Scalefox or ~/ScalefoxData. Exit code = test exit code.
RUN_TESTS_ARTIFACTS=<folder>: when the run fails, its scratch folder (app logs, evidence, screenshots) is copied
there before it is deleted, so CI can upload it.
"""
from __future__ import annotations

import argparse
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
BACKEND = REPO / "sale-fox-backend-main"
# same marker the updater's self-test looks for (`mark.smoke`, i.e. @pytest.mark.smoke), or a plain module line
SMOKE_MARK = re.compile(r"mark\.smoke\b|^SMOKE\s*=\s*True\b", re.M)
SMOKE_FALLBACK = ["test_app", "test_security", "test_build_info", "test_js_syntax"]


def scratch_root() -> Path:
    """Scratch space: inside .git when there is one (never tracked, never shows in git status)."""
    git_dir = REPO / ".git"
    base = git_dir / "scalefox-tmp" if git_dir.is_dir() else Path(tempfile.gettempdir())
    base.mkdir(parents=True, exist_ok=True)
    return Path(tempfile.mkdtemp(prefix="tests-", dir=base))


IS_WINDOWS = os.name == "nt"
# --timeout: unittest under faulthandler.dump_traceback_later, so a hung test prints the stack of every thread and the
# run ends (exit 1) instead of silently using up the CI job (macOS installer tests, CI run 52064406830: 40 min, no output)
TIMEOUT_WRAPPER = r"""
import faulthandler, os, runpy, sys, threading, traceback
limit = float(sys.argv[1])
sys.argv = ["python -m unittest", *sys.argv[2:]]
faulthandler.dump_traceback_later(limit, exit=True)
code = 0
try:
    runpy.run_module("unittest", run_name="__main__", alter_sys=True)
except SystemExit as exc:
    code = exc.code if isinstance(exc.code, int) else (0 if exc.code is None else 1)
faulthandler.cancel_dump_traceback_later()
# a thread a test started and never stopped keeps the interpreter alive after the results (Windows CI run
# 52089774278: 'Ran 303 tests ... FAILED', then the step timed out after 40 min): name it, then exit anyway
left = [t for t in threading.enumerate() if t is not threading.main_thread() and t.is_alive() and not t.daemon]
if left:
    frames = sys._current_frames()
    sys.stderr.write("[run_tests] %d non-daemon thread(s) still running after the tests (a test did not stop "
                     "them):\n" % len(left))
    for t in left:
        sys.stderr.write("--- %s\n%s" % (t.name, "".join(traceback.format_stack(frames.get(t.ident)))))
sys.stdout.flush()
sys.stderr.flush()
os._exit(code)
"""


def unittest_cmd(args_list: list, timeout) -> list:
    """`python -m unittest <args>`, or the same under the faulthandler wrapper when a timeout (seconds) is given."""
    if timeout:
        return [sys.executable, "-c", TIMEOUT_WRAPPER, str(float(timeout)), *args_list]
    return [sys.executable, "-m", "unittest", *args_list]
WIN_PROFILE_FOLDERS = ("AppData/Local", "AppData/Local/Temp", "AppData/Roaming", "AppData/LocalLow", "Documents",
                       "Desktop", "Downloads")


def win_profile_folders(home: Path) -> None:
    """Windows: the per-user shell folders under the fake USERPROFILE. The registry defines them as
    %USERPROFILE%\\AppData\\Local etc., expanded with this process's USERPROFILE, so with USERPROFILE moved to the
    scratch home they must exist there. (CI run 52064406830: every headless Chrome of the backend shards started
    but never opened DevTools - chromedriver 'DevToolsActivePort file doesn't exist', test_chrome_ownership_real
    devtools_alive False - with USERPROFILE on an empty scratch folder.) LOCALAPPDATA / APPDATA stay as they are."""
    for sub in WIN_PROFILE_FOLDERS:
        (home / sub).mkdir(parents=True, exist_ok=True)


def isolated_env(scratch: Path) -> dict[str, str]:
    env = dict(os.environ)
    home = scratch / "home"
    for sub in ("home", "Scalefox", "ScalefoxData", "home/.sale-fox"):
        (scratch / sub).mkdir(parents=True, exist_ok=True)
    env.update({
        "HOME": str(home), "USERPROFILE": str(home),
        "SCALEFOX_HOME": str(scratch / "Scalefox"), "SCALEFOX_DATA_DIR": str(scratch / "ScalefoxData"),
        "SALEFOX_DATA_DIR": str(scratch / "ScalefoxData"),
        "SALEFOX_TOKEN_FILE": str(home / ".sale-fox" / "api_token"),
        "SCALEFOX_PORT": env.get("SCALEFOX_PORT", "5199"),
        "PYTHONDONTWRITEBYTECODE": "1", "PYTHONUNBUFFERED": "1",
    })
    if IS_WINDOWS:
        win_profile_folders(home)
    env.setdefault("AUTOMATION_CHECKOUT_DISABLED", "")
    # uv / npm caches keep working with a fake HOME
    real_home = Path.home()
    env.setdefault("UV_CACHE_DIR", str(real_home / ".cache" / "uv"))
    env.setdefault("SE_CACHE_PATH", str(real_home / ".cache" / "selenium"))  # chromedriver cache only
    return env


def keep_on_failure(scratch: Path, code: int, label: str) -> None:
    """Copy the scratch folder to $RUN_TESTS_ARTIFACTS/<label> when the run failed (CI uploads that folder)."""
    dest_root = os.environ.get("RUN_TESTS_ARTIFACTS")
    if not code or not dest_root:
        return
    dest = Path(dest_root) / re.sub(r"[^\w.-]+", "_", label)
    try:
        shutil.copytree(scratch, dest, dirs_exist_ok=True, symlinks=True,
                        ignore=shutil.ignore_patterns("SingletonLock", "SingletonSocket", "SingletonCookie"))
        print(f"[run_tests] failed: scratch kept in {dest}")
    except (OSError, shutil.Error) as exc:  # a locked Chrome file must not hide the test result
        print(f"[run_tests] could not keep the scratch folder: {exc}")


def backend_modules(shard: str | None, smoke: bool, only: list[str] | None = None) -> list[str]:
    files = sorted(BACKEND.glob("test_*.py"))
    if only:
        missing = [m for m in only if not (BACKEND / f"{m}.py").is_file()]
        if missing:
            sys.exit(f"[run_tests] no such test module(s): {missing}")
        files = [BACKEND / f"{m}.py" for m in only]
    if smoke:
        marked = [f for f in files if SMOKE_MARK.search(f.read_text(encoding="utf-8", errors="replace"))]
        if marked:
            files = marked
        else:
            print(f"[run_tests] no module is marked smoke; using fallback smoke list {SMOKE_FALLBACK}")
            files = [f for f in files if f.stem in SMOKE_FALLBACK]
    if shard:
        m = re.fullmatch(r"(\d+)/(\d+)", shard)
        if not m or not 1 <= int(m.group(1)) <= int(m.group(2)):
            sys.exit(f"[run_tests] bad --shard {shard!r} (expected I/N, 1 <= I <= N)")
        index, total = int(m.group(1)) - 1, int(m.group(2))
        bins: list[list[Path]] = [[] for _ in range(total)]
        sizes = [0] * total
        # greedy by file size (a fair proxy for test count); ties broken by name, so the split is stable
        for f in sorted(files, key=lambda p: (-p.stat().st_size, p.name)):
            i = min(range(total), key=lambda k: (sizes[k], k))
            bins[i].append(f)
            sizes[i] += f.stat().st_size
        files = sorted(bins[index])
    return [f.stem for f in files]


def run_backend(args) -> int:
    if not BACKEND.is_dir():
        print(f"[run_tests] backend folder not found: {BACKEND}")
        return 2
    modules = backend_modules(args.shard, args.smoke, args.module)
    if not modules:
        print("[run_tests] no test modules selected")
        return 2
    print(f"[run_tests] {len(modules)} module(s): {' '.join(modules)}")
    if args.list:
        return 0
    scratch = scratch_root()
    try:
        cmd = unittest_cmd([*(["-v"] if args.verbose else []), *modules], args.timeout)
        code = subprocess.call(cmd, cwd=BACKEND, env=isolated_env(scratch))
        keep_on_failure(scratch, code, "backend-" + (args.shard or "all").replace("/", "of"))
        return code
    finally:
        shutil.rmtree(scratch, ignore_errors=True)


def run_dir(args) -> int:
    folder = (REPO / args.path).resolve()
    if not folder.is_dir():
        msg = f"[run_tests] {args.path} does not exist"
        if args.required:
            print(msg + " (required)")
            return 2
        print(msg + " - skipped")
        return 0
    if args.list:
        print("\n".join(str(p.relative_to(REPO)) for p in sorted(folder.rglob("test_*.py"))))
        return 0
    scratch = scratch_root()
    try:
        env = isolated_env(scratch)
        env["PYTHONPATH"] = os.pathsep.join(filter(None, [str(REPO), env.get("PYTHONPATH", "")]))
        # the folder's own convention first (updater/README.md: `python -m unittest discover -s tests`)
        cmd = unittest_cmd(["discover", "-s", folder.name, "-p", "test_*.py", *(["-v"] if args.verbose else [])],
                           args.timeout)
        print("[run_tests] " + " ".join(cmd) + f"   (in {folder.parent})")
        code = subprocess.call(cmd, cwd=folder.parent, env=env)
        if code == 5:  # unittest: no tests ran -> maybe plain pytest functions
            try:
                import pytest  # noqa: F401
            except ImportError:
                print(f"[run_tests] no unittest tests in {args.path} and pytest is not installed")
                return 2 if args.required else 0
            cmd = [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", str(folder)]
            print("[run_tests] " + " ".join(cmd))
            code = subprocess.call(cmd, cwd=REPO, env=env)
            if code == 5:
                print(f"[run_tests] no tests collected in {args.path}")
                return 2 if args.required else 0
        keep_on_failure(scratch, code, args.path)
        return code
    finally:
        shutil.rmtree(scratch, ignore_errors=True)


def main() -> int:
    sys.stdout.reconfigure(line_buffering=True)  # keep our lines in order with the test output
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="what", required=True)
    b = sub.add_parser("backend")
    b.add_argument("--shard")
    b.add_argument("--smoke", action="store_true")
    b.add_argument("--module", action="append", help="run only this module (repeatable), e.g. test_frontend_e2e")
    b.add_argument("--list", action="store_true", help="print the selected modules and exit")
    b.add_argument("-v", "--verbose", action="store_true")
    b.add_argument("--timeout", type=float, help="seconds; then print every thread's stack and stop (exit 1)")
    d = sub.add_parser("dir")
    d.add_argument("path")
    d.add_argument("--required", action="store_true")
    d.add_argument("--list", action="store_true")
    d.add_argument("-v", "--verbose", action="store_true")
    d.add_argument("--timeout", type=float, help="seconds; then print every thread's stack and stop (exit 1)")
    args = p.parse_args()
    return run_backend(args) if args.what == "backend" else run_dir(args)


if __name__ == "__main__":
    sys.exit(main())
