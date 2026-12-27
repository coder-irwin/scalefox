#!/usr/bin/env python3
"""Build the dashboard into frontend-dist/ (committed in every release, so user laptops never need Node).

  python scripts/build_frontend_dist.py           # npm ci + vite build -> frontend-dist/
  python scripts/build_frontend_dist.py --check   # fresh build in a scratch folder, compare with frontend-dist/
                                                  # exit 1 and list the differences if they do not match
Exit codes: 0 ok, 1 --check mismatch, 2 the build itself failed (npm missing, npm ci / vite error).

Options: --skip-install (reuse the existing node_modules), --frontend DIR, --out DIR.
The build is written to a scratch folder first and only then swapped in, so a failed build never leaves a
half-written frontend-dist/. Vite output is content-hashed and reproducible for the same package-lock.json
(checked: identical output from Node 22 and Node 25 on macOS).
"""
from __future__ import annotations

import argparse
import hashlib
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]


def scratch_dir(prefix: str) -> Path:
    git_dir = REPO / ".git"
    base = git_dir / "scalefox-tmp" if git_dir.is_dir() else Path(tempfile.gettempdir())
    base.mkdir(parents=True, exist_ok=True)
    return Path(tempfile.mkdtemp(prefix=prefix, dir=base))


def die(msg: str) -> None:
    """Build/setup problems exit 2 (a --check mismatch exits 1), so callers can tell them apart."""
    print(f"ERROR: {msg}", file=sys.stderr, flush=True)
    sys.exit(2)


def npm() -> str:
    exe = shutil.which("npm") or shutil.which("npm.cmd")
    if not exe:
        die("npm not found. Install Node.js 22 LTS or newer (https://nodejs.org) and try again.")
    return exe


def run(cmd: list[str], cwd: Path) -> None:
    print("+ " + " ".join(cmd), flush=True)
    code = subprocess.call(cmd, cwd=cwd)
    if code:
        die(f"command failed with exit code {code}: {' '.join(cmd)}")


def build(frontend: Path, out: Path, skip_install: bool) -> None:
    if not (frontend / "package.json").is_file():
        die(f"no package.json in {frontend}")
    if not skip_install or not (frontend / "node_modules").is_dir():
        run([npm(), "ci", "--no-audit", "--no-fund"], frontend)
    run([npm(), "run", "build", "--", "--outDir", str(out), "--emptyOutDir"], frontend)
    if not (out / "index.html").is_file():
        die(f"build finished but {out / 'index.html'} is missing")


def tree(root: Path) -> dict[str, str]:
    files = {}
    for p in sorted(root.rglob("*")):
        if p.is_file():
            files[p.relative_to(root).as_posix()] = hashlib.sha256(p.read_bytes()).hexdigest()
    return files


def compare(committed: Path, fresh: Path) -> list[str]:
    if not committed.is_dir():
        return [f"{committed.name}/ does not exist"]
    a, b = tree(committed), tree(fresh)
    problems = [f"only in committed {committed.name}/: {k}" for k in sorted(a.keys() - b.keys())]
    problems += [f"missing from committed {committed.name}/: {k}" for k in sorted(b.keys() - a.keys())]
    problems += [f"content differs: {k}" for k in sorted(a.keys() & b.keys()) if a[k] != b[k]]
    return problems


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--check", action="store_true", help="compare a fresh build with the committed folder")
    p.add_argument("--skip-install", action="store_true", help="do not run npm ci when node_modules exists")
    p.add_argument("--frontend", default="sale-fox-frontend-main")
    p.add_argument("--out", default="frontend-dist")
    args = p.parse_args()
    frontend, out = (REPO / args.frontend).resolve(), (REPO / args.out).resolve()

    scratch = scratch_dir("frontend-build-")
    fresh = scratch / "dist"
    try:
        build(frontend, fresh, args.skip_install)
        if args.check:
            problems = compare(out, fresh)
            if problems:
                print(f"\nFAIL: {args.out}/ does not match a fresh build of {args.frontend}/:")
                for line in problems[:50]:
                    print("  " + line)
                if len(problems) > 50:
                    print(f"  ... and {len(problems) - 50} more")
                print(f"\nFix: python scripts/build_frontend_dist.py   then commit {args.out}/")
                return 1
            print(f"OK: {args.out}/ matches a fresh build ({len(tree(fresh))} files)")
            return 0
        old = out.with_name(out.name + ".old")
        shutil.rmtree(old, ignore_errors=True)
        if out.exists():
            out.rename(old)
        shutil.move(str(fresh), str(out))
        shutil.rmtree(old, ignore_errors=True)
        files = tree(out)
        print(f"OK: built {args.out}/ ({len(files)} files, index.html sha256 {files['index.html'][:12]})")
        return 0
    finally:
        shutil.rmtree(scratch, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
