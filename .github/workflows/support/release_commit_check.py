#!/usr/bin/env python3
"""ci.yml first job: is this branch push the "Release vX.Y.Z" commit that release.yml already tests in full?

  python .github/workflows/support/release_commit_check.py      (reads GitHub's env, writes skip=... to GITHUB_OUTPUT)

29 Dec 2026 (pipeline audit G7): `git push --atomic origin main vX.Y.Z` started TWO full CI runs on the same commit -
ci.yml for the push to main and release.yml (which calls ci.yml) for the tag. The main run competed with the release
run for runners (v1.0.6: 49 of 68 minutes waiting) and was red all 7 times. The main run is skipped ONLY when all of
these hold, so CI is never skipped for a normal commit:
  - a push to a branch (pull requests, manual runs and release.yml's call never come here)
  - the head commit message is exactly "Release vX.Y.Z" (what scripts/release.py commits, nothing else in it)
  - the tag vX.Y.Z exists on GitHub and points at THIS commit (so release.yml runs the full matrix on it)
Anything else, or any error (network, no git), means: run CI (skip=false). The tag is looked for a few times
(a push of main followed by a separate push of the tag a moment later).
"""
from __future__ import annotations

import os
import re
import subprocess
import sys
import time

RELEASE_MESSAGE = re.compile(r"^Release (v\d+\.\d+\.\d+)$")


def release_tag(message: str) -> str:
    """'vX.Y.Z' when the commit message is exactly 'Release vX.Y.Z' (one line, surrounding blanks ignored), else ''."""
    m = RELEASE_MESSAGE.match((message or "").strip())
    return m.group(1) if m else ""


def peeled_sha(ls_remote: str, tag: str) -> str:
    """The commit a tag points at, from `git ls-remote <url> refs/tags/<tag> refs/tags/<tag>^{}` output (an annotated
    tag lists its tag object and the peeled commit; a lightweight tag only the commit)."""
    direct = peeled = ""
    for line in ls_remote.splitlines():
        parts = line.split()
        if len(parts) != 2:
            continue
        sha, ref = parts
        if ref == f"refs/tags/{tag}^{{}}":
            peeled = sha
        elif ref == f"refs/tags/{tag}":
            direct = sha
    return peeled or direct


def decide(event: str, ref: str, message: str, sha: str, lookup, tries: int = 4, wait: float = 15.0,
           sleep=time.sleep) -> tuple[bool, str]:
    """(skip, why). `lookup(tag)` returns ls-remote output or raises."""
    if event != "push" or not ref.startswith("refs/heads/"):
        return False, f"not a branch push ({event} {ref}): CI runs"
    tag = release_tag(message)
    if not tag:
        return False, "not a release commit: CI runs"
    last = ""
    for attempt in range(1, tries + 1):
        try:
            target = peeled_sha(lookup(tag), tag)
        except Exception as exc:  # noqa: BLE001 - any doubt: run CI
            return False, f"could not look up tag {tag} ({exc}): CI runs"
        if target and target == sha:
            return True, (f"'Release {tag}' commit {sha[:12]}: tag {tag} points here, so release.yml runs the full "
                          f"CI matrix on this commit - this duplicate run is skipped")
        last = f"tag {tag} points at {target[:12]}" if target else f"tag {tag} not on GitHub (yet)"
        if target:
            break  # the tag exists but is somewhere else: never skip
        if attempt < tries:
            sleep(wait)
    return False, f"{last}: CI runs"


def git_lookup(url: str):
    def lookup(tag: str) -> str:
        proc = subprocess.run(["git", "ls-remote", url, f"refs/tags/{tag}", f"refs/tags/{tag}^{{}}"],
                              capture_output=True, text=True, timeout=60)
        if proc.returncode:
            raise RuntimeError((proc.stderr or "").strip()[:200] or f"git ls-remote exit {proc.returncode}")
        return proc.stdout
    return lookup


def main() -> int:
    env = os.environ
    url = f"{env.get('GITHUB_SERVER_URL', 'https://github.com')}/{env.get('GITHUB_REPOSITORY', '')}.git"
    try:
        skip, why = decide(env.get("GITHUB_EVENT_NAME", ""), env.get("GITHUB_REF", ""),
                           env.get("HEAD_COMMIT_MESSAGE", ""), env.get("GITHUB_SHA", ""), git_lookup(url))
    except Exception as exc:  # noqa: BLE001
        skip, why = False, f"check failed ({exc}): CI runs"
    print(("::notice::" if skip else "") + why, flush=True)
    out = env.get("GITHUB_OUTPUT")
    if out:
        with open(out, "a", encoding="utf-8") as fh:
            fh.write(f"skip={'true' if skip else 'false'}\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
