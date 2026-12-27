#!/usr/bin/env python3
"""Cut a Scalefox release: one command for the owner. It never pushes.

  python scripts/release.py patch            # 1.4.2 -> 1.4.3   (also: minor, major, or an exact 2.0.0)
  python scripts/release.py patch --dry-run  # every check and the tests, but no file change, commit or tag
  python scripts/release.py --check          # CI: VERSION valid, requirements.lock in sync (no changes)

What a release does, in order (it stops at the first problem and leaves the repo as it was):
  1. refuses unless: inside the git repo, on a branch, working tree clean (untracked files count), the new
     version is higher than VERSION, the tag vX.Y.Z does not exist (locally or on origin), and installer/ +
     updater/ point at the real repo (no OWNER/... placeholder left)
  2. requirements.lock: regenerated with `uv pip compile --universal` when missing or when
     sale-fox-backend-main/requirements.txt changed since it was made (--refresh-lock forces newest versions)
  3. tests in a clean Python 3.12 venv built from that lock: secret scan (scripts/scan_secrets.py if present),
     all backend unit tests, installer/tests, updater/tests, frontend lint. Any failure = no release
  4. writes VERSION, rebuilds frontend-dist/ (scripts/build_frontend_dist.py), writes requirements.lock
  5. commits "Release vX.Y.Z" and creates the annotated tag vX.Y.Z
  6. prints the push command. Pushing the tag starts .github/workflows/release.yml on GitHub.

Needs: git, uv (https://docs.astral.sh/uv/), Node.js + npm. Scratch files live in .git/scalefox-tmp/.
"""
from __future__ import annotations

import argparse
import hashlib
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
VERSION_FILE = REPO / "VERSION"
LOCK = REPO / "requirements.lock"
REQUIREMENTS = REPO / "sale-fox-backend-main" / "requirements.txt"
FRONTEND = REPO / "sale-fox-frontend-main"
RUN_TESTS = REPO / ".github" / "workflows" / "support" / "run_tests.py"
SCAN_SECRETS = REPO / "scripts" / "scan_secrets.py"
LOCK_HASH_PREFIX = "# requirements.txt sha256: "
PYTHON_VERSION = "3.12"
SEMVER = re.compile(r"^(\d+)\.(\d+)\.(\d+)$")
RELEASE_PATHS = ["VERSION", "requirements.lock", "frontend-dist"]
# installer/updater must point at the real public repo before anything is released (one-time owner edit)
REPO_SETTINGS = {"installer/install.py": ("REPO_URL", "GITHUB_REPO"), "updater/update.py": ("REPO",)}
PLACEHOLDER = re.compile(r"OWNER/")


class Refuse(Exception):
    """A precondition failed; nothing was changed."""


def say(msg: str) -> None:
    print(msg, flush=True)


def run(cmd: list[str], cwd: Path = REPO, check: bool = True, capture: bool = False,
        env: dict | None = None) -> subprocess.CompletedProcess:
    if not capture:
        say("+ " + " ".join(str(c) for c in cmd))
    proc = subprocess.run([str(c) for c in cmd], cwd=cwd, env=env, text=True,
                          stdout=subprocess.PIPE if capture else None,
                          stderr=subprocess.PIPE if capture else None)
    if check and proc.returncode:
        detail = (proc.stderr or proc.stdout or "").strip() if capture else ""
        raise Refuse(f"command failed ({proc.returncode}): {' '.join(str(c) for c in cmd)}"
                     + (f"\n{detail}" if detail else ""))
    return proc


def git(*args: str, check: bool = True) -> str:
    return run(["git", *args], capture=True, check=check).stdout.strip()


def scratch_dir(prefix: str) -> Path:
    base = REPO / ".git" / "scalefox-tmp"
    base.mkdir(parents=True, exist_ok=True)
    return Path(tempfile.mkdtemp(prefix=prefix, dir=base))


# ---------------------------------------------------------------- version
def parse(v: str) -> tuple[int, int, int]:
    m = SEMVER.match(v.strip())
    if not m:
        raise Refuse(f"not a version X.Y.Z: {v!r}")
    return int(m.group(1)), int(m.group(2)), int(m.group(3))


def current_version() -> str:
    return VERSION_FILE.read_text(encoding="utf-8").strip() if VERSION_FILE.is_file() else "0.0.0"


def next_version(current: str, bump: str) -> str:
    major, minor, patch = parse(current)
    if bump == "patch":
        return f"{major}.{minor}.{patch + 1}"
    if bump == "minor":
        return f"{major}.{minor + 1}.0"
    if bump == "major":
        return f"{major + 1}.0.0"
    if parse(bump) <= (major, minor, patch):
        raise Refuse(f"{bump} is not higher than the current version {current}")
    return bump


# ---------------------------------------------------------------- lock
def requirements_hash() -> str:
    return hashlib.sha256(REQUIREMENTS.read_bytes()).hexdigest()


def lock_state() -> str:
    """'ok', 'missing' or 'stale'."""
    if not LOCK.is_file():
        return "missing"
    first = LOCK.read_text(encoding="utf-8").splitlines()[:5]
    want = LOCK_HASH_PREFIX + requirements_hash()
    return "ok" if want in first else "stale"


def uv() -> str:
    exe = shutil.which("uv")
    if not exe:
        raise Refuse("uv not found. Install it: https://docs.astral.sh/uv/getting-started/installation/")
    return exe


def compile_lock(dest: Path) -> None:
    raw = dest.with_suffix(".raw")
    run([uv(), "pip", "compile", REQUIREMENTS, "--universal", "--python-version", PYTHON_VERSION,
         "--custom-compile-command", "python scripts/release.py", "-o", raw, "--quiet"])
    dest.write_text(
        "# Exact dependency versions for Scalefox (installer, updater and CI install only these).\n"
        "# Made by scripts/release.py from sale-fox-backend-main/requirements.txt - do not edit by hand.\n"
        f"{LOCK_HASH_PREFIX}{requirements_hash()}\n" + raw.read_text(encoding="utf-8"),
        encoding="utf-8")
    raw.unlink()


# ---------------------------------------------------------------- tests
def venv_python(venv: Path) -> Path:
    return venv / ("Scripts/python.exe" if os.name == "nt" else "bin/python")


def build_test_venv(lock: Path) -> Path:
    venv = REPO / ".git" / "scalefox-release-venv"
    if not venv_python(venv).exists():
        run([uv(), "venv", "--quiet", "--python", PYTHON_VERSION, venv])
    env = dict(os.environ, VIRTUAL_ENV=str(venv))
    run([uv(), "pip", "sync", "--quiet", lock], env=env)
    run([uv(), "pip", "install", "--quiet", "pytest"], env=env)
    return venv_python(venv)


def run_all_tests(python: Path) -> None:
    steps: list[tuple[str, list]] = []
    if SCAN_SECRETS.is_file():
        steps.append(("secret scan", [python, SCAN_SECRETS]))
    else:
        say("! scripts/scan_secrets.py not present yet - secret scan skipped locally (CI notes it too)")
    steps += [
        ("backend unit tests", [python, RUN_TESTS, "backend"]),
        ("installer tests", [python, RUN_TESTS, "dir", "installer/tests"]),
        ("updater tests", [python, RUN_TESTS, "dir", "updater/tests"]),
    ]
    for name, cmd in steps:
        say(f"\n== {name}")
        if run(cmd, check=False).returncode:
            raise Refuse(f"{name} failed - fix it, commit, and run the release again")
    if (FRONTEND / "package.json").is_file() and '"lint"' in (FRONTEND / "package.json").read_text("utf-8"):
        say("\n== frontend lint")
        npm = shutil.which("npm") or shutil.which("npm.cmd")
        if not npm:
            raise Refuse("npm not found. Install Node.js 22 LTS or newer: https://nodejs.org")
        if not (FRONTEND / "node_modules").is_dir():
            run([npm, "ci", "--no-audit", "--no-fund"], cwd=FRONTEND)
        if run([npm, "run", "lint"], cwd=FRONTEND, check=False).returncode:
            raise Refuse("frontend lint failed")


def placeholder_problems() -> list[str]:
    problems = []
    for rel, names in REPO_SETTINGS.items():
        f = REPO / rel
        if not f.is_file():
            continue
        for line in f.read_text(encoding="utf-8").splitlines():
            m = re.match(r"^(\w+)\s*=\s*['\"]([^'\"]*)['\"]", line)
            if m and m.group(1) in names and PLACEHOLDER.search(m.group(2)):
                problems.append(f"{rel}: {m.group(1)} is still the placeholder {m.group(2)!r} - set the public repo")
    return problems


# ---------------------------------------------------------------- git safety
def preflight(new: str) -> str:
    if not (REPO / ".git").exists():
        raise Refuse(f"{REPO} is not a git repository")
    branch = git("rev-parse", "--abbrev-ref", "HEAD")
    if branch == "HEAD":
        raise Refuse("detached HEAD - check out the release branch (main) first")
    dirty = git("status", "--porcelain", "--untracked-files=all")
    if dirty:
        raise Refuse("working tree is not clean - commit or stash these first:\n" + dirty)
    placeholders = placeholder_problems()
    if placeholders:
        raise Refuse("\n".join(placeholders))
    tag = f"v{new}"
    if git("tag", "--list", tag):
        raise Refuse(f"tag {tag} already exists locally")
    if git("remote", check=False).splitlines().count("origin"):
        proc = subprocess.run(["git", "ls-remote", "--tags", "origin", f"refs/tags/{tag}"], cwd=REPO,
                              capture_output=True, text=True, timeout=60)
        if proc.returncode == 0 and proc.stdout.strip():
            raise Refuse(f"tag {tag} already exists on origin")
        if proc.returncode:
            say(f"! could not reach origin to check for {tag} (continuing): {proc.stderr.strip()[:200]}")
    return branch


def restore_release_paths() -> None:
    """Put VERSION / requirements.lock / frontend-dist back exactly as committed (the tree was clean)."""
    tracked = [p for p in RELEASE_PATHS if git("ls-files", "--", p)]
    if tracked:
        subprocess.call(["git", "checkout", "HEAD", "--", *tracked], cwd=REPO)
    subprocess.call(["git", "clean", "-fdq", "--", *RELEASE_PATHS], cwd=REPO)


# ---------------------------------------------------------------- commands
def cmd_check(strict: bool, tag: str | None) -> int:
    problems, notes = [], []
    if VERSION_FILE.is_file():
        try:
            parse(current_version())
        except Refuse as exc:
            problems.append(f"VERSION: {exc}")
    else:
        (problems if strict else notes).append("VERSION file missing")
    if tag is not None and f"v{current_version()}" != tag:
        problems.append(f"tag {tag} does not match VERSION {current_version()}")
    state = lock_state() if REQUIREMENTS.is_file() else "no requirements.txt"
    if state != "ok":
        msg = f"requirements.lock is {state} (run: python scripts/release.py patch, or --refresh-lock)"
        (problems if strict or state == "stale" else notes).append(msg)
    (problems if strict else notes).extend(placeholder_problems())
    if strict and not (REPO / "frontend-dist" / "index.html").is_file():
        problems.append("frontend-dist/index.html missing (run: python scripts/build_frontend_dist.py)")
    for n in notes:
        say(f"NOTE: {n}")
    for p in problems:
        say(f"FAIL: {p}")
    if not problems:
        say(f"OK: VERSION {current_version()}, requirements.lock {state}")
    return 1 if problems else 0


def cmd_release(bump: str, dry_run: bool, skip_tests: bool, refresh_lock: bool) -> int:
    current = current_version()
    new = next_version(current, bump)
    tag = f"v{new}"
    say(f"Scalefox release: {current} -> {new} ({tag}){'  [DRY RUN]' if dry_run else ''}")
    branch = preflight(new)

    scratch = scratch_dir("release-")
    modified = False
    try:
        state = lock_state()
        lock_for_tests = LOCK
        if state != "ok" or refresh_lock:
            say(f"\n== requirements.lock is {'being refreshed' if refresh_lock else state}: compiling")
            lock_for_tests = scratch / "requirements.lock"
            compile_lock(lock_for_tests)
        else:
            say("\n== requirements.lock is up to date")

        if skip_tests:
            say("\n! tests skipped (--skip-tests, dry run only)")
        else:
            run_all_tests(build_test_venv(lock_for_tests))

        if dry_run:
            say("\n== frontend-dist: fresh build vs committed")
            rc = run([sys.executable, REPO / "scripts" / "build_frontend_dist.py", "--check"], check=False).returncode
            if rc not in (0, 1):
                raise Refuse("the frontend build failed - see the npm output above")
            say("frontend-dist would " + ("stay the same" if rc == 0 else "be rebuilt and committed"))
            say(f"\nDRY RUN OK - a real run would write VERSION={new}"
                f"{', requirements.lock' if lock_for_tests != LOCK else ''}, frontend-dist/, then:")
            say(f"  git commit -m 'Release {tag}'   and   git tag -a {tag}")
            say(f"Run without --dry-run to do it:  python scripts/release.py {bump}")
            return 0

        modified = True
        VERSION_FILE.write_text(new + "\n", encoding="utf-8")
        if lock_for_tests != LOCK:
            shutil.copyfile(lock_for_tests, LOCK)
        say("\n== frontend-dist")
        run([sys.executable, REPO / "scripts" / "build_frontend_dist.py"])
        run(["git", "add", "-A", "--", *RELEASE_PATHS])
        run(["git", "commit", "--quiet", "-m", f"Release {tag}"])
        modified = False  # committed: nothing to roll back any more
        run(["git", "tag", "-a", tag, "-m", f"Scalefox {tag}"])
        leftover = git("status", "--porcelain", "--untracked-files=all")
        if leftover:
            say("! the release commit is made, but these files changed during the build (not included):\n"
                + leftover)
        say(f"\nDONE: committed and tagged {tag} on {branch} (nothing was pushed).")
        say("Push it when ready - GitHub then proves install / update / rollback on Windows + macOS:")
        say(f"  git push --atomic origin {branch} {tag}")
        say(f"Undo before pushing:  git tag -d {tag} && git reset --hard HEAD~1")
        return 0
    except BaseException:
        if modified:
            say("\n! release stopped - putting VERSION, requirements.lock and frontend-dist back")
            restore_release_paths()
        raise
    finally:
        shutil.rmtree(scratch, ignore_errors=True)


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("bump", nargs="?", help="patch | minor | major | X.Y.Z")
    p.add_argument("--dry-run", action="store_true", help="checks and tests only; change nothing")
    p.add_argument("--skip-tests", action="store_true", help="only with --dry-run (to try the flow quickly)")
    p.add_argument("--refresh-lock", action="store_true", help="re-resolve requirements.lock to newest versions")
    p.add_argument("--check", action="store_true", help="CI check: VERSION + requirements.lock, no changes")
    p.add_argument("--strict", action="store_true", help="with --check: missing VERSION/lock/dist is an error")
    p.add_argument("--tag", help="with --check: the tag being released must equal v<VERSION>")
    args = p.parse_args()
    try:
        if args.check:
            return cmd_check(args.strict, args.tag)
        if not args.bump:
            p.error("say which part to bump: patch, minor, major or X.Y.Z")
        if args.skip_tests and not args.dry_run:
            raise Refuse("--skip-tests is only allowed with --dry-run: a real release always runs the tests")
        return cmd_release(args.bump, args.dry_run, args.skip_tests, args.refresh_lock)
    except Refuse as exc:
        say(f"\nREFUSED: {exc}")
        return 1


if __name__ == "__main__":
    sys.exit(main())
