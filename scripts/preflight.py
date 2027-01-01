#!/usr/bin/env python3
"""Trial run of the next release on GitHub BEFORE it is tagged (1 Jan 2027).

Why: v1.0.7, v1.0.8, v1.0.12 and v1.0.13 each failed in a Windows job of the release run. Those jobs never ran before
the tag was pushed (the CI run of a "Release vX.Y.Z" commit is skipped because the release run tests it), so every
such failure cost a version number and an hour. The release workflow already has a manual mode that runs every
release job - including the Windows client-laptop recreation with the Update button - WITHOUT publishing. This script
starts that mode for exactly the code that will be released:

  1. makes a commit (never checked out; the working tree and index are not touched) = HEAD with VERSION set to the
     next version and CHANGELOG.md's "## Unreleased" named after it, like scripts/release.py --name-unreleased;
  2. pushes it to the branch preflight/vX.Y.Z (force: the branch is only for trial runs) - never main, never a tag;
  3. starts the Release workflow on that branch (gh workflow run release.yml -f tag=vX.Y.Z) and prints the run link.

Run it right after committing, in parallel with `python scripts/release.py patch --name-unreleased` (local checks).
Push the real release (`git push --atomic origin main vX.Y.Z`) only when BOTH are green.

  python scripts/preflight.py            # next patch version
  python scripts/preflight.py minor      # next minor version
Needs git and the GitHub CLI (gh) signed in.
"""
from __future__ import annotations

import os
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
GH_REPO = "coder-irwin/scalefox"


def git(*args: str, env=None, input_text=None) -> str:
    return subprocess.run(["git", *args], cwd=REPO, check=True, capture_output=True, text=True, env=env,
                          input=input_text).stdout.strip()


def next_version(current: str, bump: str) -> str:
    major, minor, patch = (int(x) for x in current.split("."))
    return {"major": f"{major + 1}.0.0", "minor": f"{major}.{minor + 1}.0"}.get(bump, f"{major}.{minor}.{patch + 1}")


def main(argv) -> int:
    bump = argv[0] if argv else "patch"
    if bump not in ("patch", "minor", "major"):
        print(__doc__)
        return 2
    if git("status", "--porcelain", "--untracked-files=no"):
        print("Commit your changes first: the trial run tests the committed HEAD.")
        return 1
    head = git("rev-parse", "HEAD")
    current = git("show", f"{head}:VERSION").strip()
    new = next_version(current, bump)
    tag = f"v{new}"
    changelog = git("show", f"{head}:CHANGELOG.md") + "\n"
    if "\n## Unreleased\n" not in changelog:
        print("CHANGELOG.md has no '## Unreleased' section to name after the new version.")
        return 1
    changelog = changelog.replace("\n## Unreleased\n", f"\n## {tag}\n", 1)
    version_blob = git("hash-object", "-w", "--stdin", input_text=new + "\n")
    changelog_blob = git("hash-object", "-w", "--stdin", input_text=changelog)
    with tempfile.TemporaryDirectory(dir=str(REPO / ".git")) as tmp:  # a private index: the real one is not touched
        env = dict(os.environ, GIT_INDEX_FILE=str(Path(tmp) / "index"))
        git("read-tree", head, env=env)
        git("update-index", "--cacheinfo", f"100644,{version_blob},VERSION",
            "--cacheinfo", f"100644,{changelog_blob},CHANGELOG.md", env=env)
        tree = git("write-tree", env=env)
    commit = git("commit-tree", tree, "-p", head, "-m", f"Preflight {tag} (trial run only, not a release)")
    branch = f"preflight/{tag}"
    subprocess.run(["git", "push", "-q", "-f", "origin", f"{commit}:refs/heads/{branch}"], cwd=REPO, check=True)
    print(f"pushed {commit[:10]} ({current} -> {new}) to {branch}")
    subprocess.run(["gh", "workflow", "run", "release.yml", "--repo", GH_REPO, "--ref", branch, "-f", f"tag={tag}"],
                   cwd=REPO, check=True)
    time.sleep(10)
    runs = subprocess.run(["gh", "run", "list", "--repo", GH_REPO, "--branch", branch, "--limit", "5", "--json",
                           "databaseId,workflowName,event,headSha,url", "-q",
                           f'.[]|select(.workflowName=="Release" and .headSha=="{commit}")|.url'],
                          cwd=REPO, capture_output=True, text=True).stdout.split()
    print("trial run:", runs[0] if runs else f"see https://github.com/{GH_REPO}/actions (branch {branch})")
    # the plain CI run of this push repeats part of the trial run: cancel it to keep Windows runners free
    ci = subprocess.run(["gh", "run", "list", "--repo", GH_REPO, "--branch", branch, "--limit", "5", "--json",
                         "databaseId,workflowName,headSha", "-q",
                         f'.[]|select(.workflowName=="CI" and .headSha=="{commit}")|.databaseId'],
                        cwd=REPO, capture_output=True, text=True).stdout.split()
    for run_id in ci:
        subprocess.run(["gh", "run", "cancel", run_id, "--repo", GH_REPO], cwd=REPO, capture_output=True)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
