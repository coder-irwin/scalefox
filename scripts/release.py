#!/usr/bin/env python3
"""Cut a Scalefox release: one command for the owner. It never pushes.

  python scripts/release.py patch            # 1.4.2 -> 1.4.3   (also: minor, major, or an exact 2.0.0)
  python scripts/release.py patch --dry-run  # every check and the tests, but no file change, commit or tag
  python scripts/release.py --check          # CI: VERSION valid, requirements.lock in sync (no changes)

What a release does, in order (it stops at the first problem and leaves the repo as it was):
  1. refuses unless: inside the git repo, on branch main (--allow-non-main: emergencies only, prints a warning),
     working tree clean (untracked files count), the new version is higher than VERSION, the tag vX.Y.Z does not
     exist (locally or on origin), installer/ + updater/ point at the real repo (no OWNER/... placeholder left), and
     CHANGELOG.md has a non-empty "## vX.Y.Z" section for the new version (release notes come from it).
     --name-unreleased: rename the "## Unreleased" heading to "## vX.Y.Z" in the release commit instead
  2. requirements.lock: regenerated with `uv pip compile --universal` when missing or when
     sale-fox-backend-main/requirements.txt changed since it was made (--refresh-lock forces newest versions)
  3. tests in a clean Python 3.12 venv built from that lock: secret scan (scripts/scan_secrets.py if present),
     all backend unit tests, installer/tests, updater/tests, frontend lint. Any failure = no release
  4. writes VERSION, rebuilds frontend-dist/ (scripts/build_frontend_dist.py), writes requirements.lock
     (and, with --name-unreleased, the renamed CHANGELOG.md heading), then the dashboard E2E (headless Chrome,
     mocked stores) against that frontend-dist
  5. commits "Release vX.Y.Z" and creates the annotated tag vX.Y.Z
  6. prints the push command. Pushing the tag starts .github/workflows/release.yml on GitHub.
  Before pushing: run `python scripts/preflight.py` right after committing (in parallel with this script). It runs
  the whole release workflow - every Windows job - on GitHub for the same code WITHOUT publishing, so a Windows-only
  failure is fixed before a version number is used. Push only when both are green.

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
CHANGELOG = REPO / "CHANGELOG.md"
# 29 Dec 2026 (pipeline audit G6): a release made on another branch (e.g. release/v1.0.7) is refused by release.yml
# verify-tag ("not on main"), and its tag cannot be reused - the version number is burnt. Releases come from main.
MAIN_BRANCH = "main"
UNRELEASED = re.compile(r"^##\s+unreleased\s*$", re.I)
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


def git_dir() -> Path:
    """The repo's .git folder; in a `git worktree` checkout .git is a file, so ask git."""
    plain = REPO / ".git"
    if plain.is_dir():
        return plain
    return Path(git("rev-parse", "--absolute-git-dir"))


def scratch_dir(prefix: str) -> Path:
    base = git_dir() / "scalefox-tmp"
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
    venv = git_dir() / "scalefox-release-venv"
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


def run_dashboard_e2e(python: Path) -> None:
    """1 Jan 2027: v1.0.12 failed on GitHub in the Dashboard E2E, which only ran there. It runs here too now, against
    the frontend-dist that is about to be committed (headless Chrome, mocked stores)."""
    say("\n== dashboard E2E (headless Chrome, mocked stores)")
    env = dict(os.environ, SALEFOX_E2E="1", FRONTEND_DIST_DIR=str(REPO / "frontend-dist"))
    if run([python, RUN_TESTS, "backend", "--module", "test_frontend_e2e", "--module", "test_admin_e2e"],
           env=env, check=False).returncode:
        raise Refuse("dashboard E2E failed - fix it, commit, and run the release again")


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


# ---------------------------------------------------------------- CHANGELOG
def _is_version_heading(line: str, version: str) -> bool:
    """'## vX.Y.Z' (optionally followed by text such as a date); never '## vX.Y.Z1' or '## vX.Y.Z.1'."""
    return re.match(r"^##\s+v" + re.escape(version) + r"(?![0-9]|\.[0-9])", line) is not None


def changelog_section(text: str, version: str) -> str | None:
    """Body of the '## vX.Y.Z' section (None when there is no such heading). Same rule as release.yml's notes."""
    lines = text.splitlines()
    for i, line in enumerate(lines):
        if _is_version_heading(line, version):
            body = []
            for nxt in lines[i + 1:]:
                if nxt.startswith("## "):
                    break
                body.append(nxt)
            return "\n".join(body).strip()
    return None


def changelog_problem(version: str, name_unreleased: bool = False) -> str:
    """'' when CHANGELOG.md is ready for v<version> (with name_unreleased: when '## Unreleased' can be renamed)."""
    if not CHANGELOG.is_file():
        return "CHANGELOG.md is missing - the release notes are made from its '## vX.Y.Z' section"
    text = CHANGELOG.read_text(encoding="utf-8")
    body = changelog_section(text, version)
    if body is not None:
        if not body:
            return f"CHANGELOG.md has '## v{version}' but nothing under it - write what changed for the client"
        return ""
    unreleased = [i for i, line in enumerate(text.splitlines()) if UNRELEASED.match(line)]
    if name_unreleased:
        if len(unreleased) != 1:
            return (f"--name-unreleased needs exactly one '## Unreleased' heading in CHANGELOG.md "
                    f"(found {len(unreleased)})")
        if not changelog_section(rename_unreleased(text, version), version):
            return "CHANGELOG.md '## Unreleased' is empty - write what changed for the client"
        return ""
    hint = (f" - rename '## Unreleased' to '## v{version}' (or run again with --name-unreleased to do it in the "
            f"release commit)" if unreleased else f" - add a '## v{version}' section at the top")
    return f"CHANGELOG.md has no '## v{version}' section, so the GitHub release would have no notes{hint}"


def rename_unreleased(text: str, version: str) -> str:
    """CHANGELOG text with the one '## Unreleased' heading renamed to '## v<version>' (line endings kept)."""
    out = []
    for line in text.splitlines(keepends=True):
        if UNRELEASED.match(line.rstrip("\r\n")):
            ending = line[len(line.rstrip("\r\n")):]
            line = f"## v{version}{ending}"
        out.append(line)
    return "".join(out)


# ---------------------------------------------------------------- git safety
def preflight(new: str, allow_non_main: bool = False, dry_run: bool = False) -> str:
    if not (REPO / ".git").exists():
        raise Refuse(f"{REPO} is not a git repository")
    branch = git("rev-parse", "--abbrev-ref", "HEAD")
    if branch == "HEAD":
        raise Refuse("detached HEAD - check out the release branch (main) first")
    if branch != MAIN_BRANCH:
        if dry_run and not allow_non_main:  # a dry run changes nothing: try a branch before merging it
            say(f"! on branch {branch!r}, not {MAIN_BRANCH!r}: this dry run goes on, a real release would be "
                f"refused here (merge into {MAIN_BRANCH} first)")
        elif not allow_non_main:
            raise Refuse(f"on branch {branch!r}, not {MAIN_BRANCH!r}: merge it into {MAIN_BRANCH} and release from "
                         f"there. A tag made here is refused by GitHub (release.yml: 'not on {MAIN_BRANCH}') and "
                         f"its version number cannot be used again. Emergencies only: --allow-non-main")
        else:
            say(f"\n!!! WARNING: releasing from branch {branch!r}, not {MAIN_BRANCH!r} (--allow-non-main).\n"
                f"!!! GitHub publishes ONLY if this commit is on {MAIN_BRANCH} when the tag is pushed: push it to "
                f"{MAIN_BRANCH} too (fast-forward), or the tag is refused and v{new} is used up.\n")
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


def restore_release_paths(paths: list[str] | None = None) -> None:
    """Put VERSION / requirements.lock / frontend-dist (/ CHANGELOG.md) back exactly as committed (the tree was
    clean)."""
    paths = paths or RELEASE_PATHS
    tracked = [p for p in paths if git("ls-files", "--", p)]
    if tracked:
        subprocess.call(["git", "checkout", "HEAD", "--", *tracked], cwd=REPO)
    subprocess.call(["git", "clean", "-fdq", "--", *paths], cwd=REPO)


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
    if tag is not None:  # release.yml verify-tag: the notes of this release come from CHANGELOG.md
        why = changelog_problem(tag.lstrip("v"))
        if why:
            problems.append(why)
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


def cmd_release(bump: str, dry_run: bool, skip_tests: bool, refresh_lock: bool, allow_non_main: bool = False,
                name_unreleased: bool = False) -> int:
    current = current_version()
    new = next_version(current, bump)
    tag = f"v{new}"
    say(f"Scalefox release: {current} -> {new} ({tag}){'  [DRY RUN]' if dry_run else ''}")
    branch = preflight(new, allow_non_main, dry_run)
    why = changelog_problem(new, name_unreleased)
    if why:
        raise Refuse(why)
    rename = name_unreleased and changelog_section(CHANGELOG.read_text(encoding="utf-8"), new) is None
    release_paths = RELEASE_PATHS + (["CHANGELOG.md"] if rename else [])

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
            test_python = build_test_venv(lock_for_tests)
            run_all_tests(test_python)

        if dry_run:
            say("\n== frontend-dist: fresh build vs committed")
            rc = run([sys.executable, REPO / "scripts" / "build_frontend_dist.py", "--check"], check=False).returncode
            if rc not in (0, 1):
                raise Refuse("the frontend build failed - see the npm output above")
            say("frontend-dist would " + ("stay the same" if rc == 0 else "be rebuilt and committed"))
            say(f"\nDRY RUN OK - a real run would write VERSION={new}"
                f"{', requirements.lock' if lock_for_tests != LOCK else ''}, frontend-dist/"
                f"{', CHANGELOG.md (## Unreleased -> ## ' + tag + ')' if rename else ''}, then:")
            say(f"  git commit -m 'Release {tag}'   and   git tag -a {tag}")
            say(f"Run without --dry-run to do it:  python scripts/release.py {bump}"
                f"{' --name-unreleased' if rename else ''}"
                + (f"   (from {MAIN_BRANCH}: this is branch {branch})" if branch != MAIN_BRANCH else ""))
            return 0

        modified = True
        VERSION_FILE.write_text(new + "\n", encoding="utf-8")
        if rename:
            raw = CHANGELOG.read_bytes().decode("utf-8")
            CHANGELOG.write_bytes(rename_unreleased(raw, new).encode("utf-8"))
            say(f"CHANGELOG.md: '## Unreleased' -> '## {tag}'")
        if lock_for_tests != LOCK:
            shutil.copyfile(lock_for_tests, LOCK)
        say("\n== frontend-dist")
        run([sys.executable, REPO / "scripts" / "build_frontend_dist.py"])
        if not skip_tests:
            run_dashboard_e2e(test_python)
        run(["git", "add", "-A", "--", *release_paths])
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
            restore_release_paths(release_paths)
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
    p.add_argument("--tag", help="with --check: the tag being released must equal v<VERSION> and CHANGELOG.md "
                                 "must have its '## vX.Y.Z' section")
    p.add_argument("--allow-non-main", action="store_true",
                   help="EMERGENCY ONLY: release from a branch other than main (prints a warning; GitHub still "
                        "publishes only a commit that is on main)")
    p.add_argument("--name-unreleased", action="store_true",
                   help="rename CHANGELOG.md's '## Unreleased' heading to '## vX.Y.Z' in the release commit")
    args = p.parse_args()
    try:
        if args.check:
            return cmd_check(args.strict, args.tag)
        if not args.bump:
            p.error("say which part to bump: patch, minor, major or X.Y.Z")
        if args.skip_tests and not args.dry_run:
            raise Refuse("--skip-tests is only allowed with --dry-run: a real release always runs the tests")
        return cmd_release(args.bump, args.dry_run, args.skip_tests, args.refresh_lock,
                           allow_non_main=args.allow_non_main, name_unreleased=args.name_unreleased)
    except Refuse as exc:
        say(f"\nREFUSED: {exc}")
        return 1


if __name__ == "__main__":
    sys.exit(main())
