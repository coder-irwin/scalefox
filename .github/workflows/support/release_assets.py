#!/usr/bin/env python3
"""Release assets: built ONCE per release run (release.yml verify-tag), tested on Windows (windows-e2e), then
uploaded unchanged by publish - so the bytes a client downloads are the bytes the gate installed.

  python .github/workflows/support/release_assets.py build  --repo . --ref <commit> --tag vX.Y.Z --out <dir>
  python .github/workflows/support/release_assets.py verify --dir <dir> --tag vX.Y.Z

Assets (29 Dec 2026, pipeline audit G5):
  Scalefox-vX.Y.Z.zip     the app code (`git archive` of the tag commit; top folder scalefox-X.Y.Z/, the same layout
                          and line endings as GitHub's own archive/refs/tags/vX.Y.Z.zip). Scalefox-Setup.bat installs it.
  Scalefox-vX.Y.Z.tar.gz  the same code as a tarball (top folder scalefox-X.Y.Z/), for the in-app updater
  Scalefox-Setup.bat      the one-file Windows setup (CRLF, as in a checkout)
  SHA256SUMS              "<sha256>  <file name>" per line for the three files above (sha256sum -c format)
GitHub's automatic source archives are made on request and are not promised to stay byte-identical, so their
hashes cannot be published; these assets are fixed files with fixed hashes.

The zip is ONE package for Windows and Mac (30 Dec 2026): "Setup (Windows).bat" / "Update (Windows).bat" (windows/),
"Install (Mac).command" / "Update (Mac).command" (mac/), README-WINDOWS.txt / README-MAC.txt and the program files.
verify also audits its contents (audit_zip): those files present, Windows files ASCII + CRLF, Mac files LF and
executable, and no user data, secrets, logs, Chrome profiles, caches or local environments inside.
"""
from __future__ import annotations

import argparse
import hashlib
import re
import subprocess
import sys
import tarfile
import io
import zipfile
from pathlib import PurePosixPath
from pathlib import Path

SEMVER_TAG = re.compile(r"^v(\d+)\.(\d+)\.(\d+)$")
SETUP_BAT = "Scalefox-Setup.bat"
SUMS = "SHA256SUMS"
SUMS_LINE = re.compile(r"^([0-9a-f]{64}) [ *](\S.*)$")


def asset_names(tag: str) -> list[str]:
    return [f"Scalefox-{tag}.zip", f"Scalefox-{tag}.tar.gz", SETUP_BAT]


def top_folder(tag: str) -> str:
    return f"scalefox-{tag.lstrip('v')}"


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for block in iter(lambda: fh.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def sums_text(hashes: dict[str, str]) -> str:
    return "".join(f"{hashes[name]}  {name}\n" for name in sorted(hashes))


def parse_sums(text: str) -> dict[str, str]:
    """{file name: sha256} from SHA256SUMS text; a malformed line is an error (never silently skipped)."""
    out: dict[str, str] = {}
    for n, line in enumerate(text.splitlines(), start=1):
        line = line.strip()
        if not line:
            continue
        m = SUMS_LINE.match(line)
        if not m:
            raise ValueError(f"{SUMS} line {n} is not '<sha256>  <name>': {line[:80]!r}")
        out[m.group(2).strip()] = m.group(1)
    return out


def _git(repo: Path, *args: str) -> bytes:
    return subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True).stdout


def build(repo: Path, ref: str, tag: str, out: Path) -> dict[str, str]:
    if not SEMVER_TAG.match(tag):
        raise SystemExit(f"not a release tag vX.Y.Z: {tag}")
    version = _git(repo, "show", f"{ref}:VERSION").decode("utf-8").strip()
    if f"v{version}" != tag:
        raise SystemExit(f"VERSION at {ref} is {version}, not {tag}")
    out.mkdir(parents=True, exist_ok=True)
    zip_name, tgz_name, _ = asset_names(tag)
    prefix = f"--prefix={top_folder(tag)}/"
    _git(repo, "archive", "--format=zip", prefix, "-o", str(out / zip_name), ref)
    _git(repo, "archive", "--format=tar.gz", prefix, "-o", str(out / tgz_name), ref)
    # the .bat through `git archive` too: .gitattributes (*.bat eol=crlf) applies, exactly as in a checkout
    with tarfile.open(fileobj=io.BytesIO(_git(repo, "archive", "--format=tar", ref, SETUP_BAT))) as tf:
        member = tf.extractfile(SETUP_BAT)
        if member is None:
            raise SystemExit(f"{SETUP_BAT} missing at {ref}")
        (out / SETUP_BAT).write_bytes(member.read())
    hashes = {name: sha256_file(out / name) for name in asset_names(tag)}
    (out / SUMS).write_text(sums_text(hashes), encoding="ascii", newline="\n")
    return hashes


PACKAGE_FILES = ("VERSION", "README-WINDOWS.txt", "README-MAC.txt", "Setup (Windows).bat", "Update (Windows).bat",
                 "Install (Mac).command", "Update (Mac).command", "windows/setup.ps1", "windows/update.ps1",
                 "windows/common.ps1", "mac/setup.sh", "mac/update.sh", "mac/common.sh", "installer/install.py",
                 "installer/launcher.py", "updater/update.py", "requirements.lock", "frontend-dist/index.html",
                 "Scalefox-Setup.bat", "INSTALL_WINDOWS.bat")
# never in a release: user data, secrets, logs, browser profiles, local environments and caches
FORBIDDEN_PARTS = {".git", "node_modules", "__pycache__", ".venv", "venv", ".local-data", "logs", "backups",
                   "chrome-profiles", ".pytest_cache", "evidence", "screenshots", ".sale-fox", "analysis"}
FORBIDDEN_NAME = re.compile(r"(^\.env$|^\.env\.(?!example$)|^api_token$|^accounts\.json|^cards.*\.json$|.*cards.*\.csv$|"
                            r".*\.log$|.*\.sqlite3?$|.*\.db$|.*\.pyc$|^\.DS_Store$|.*\.pem$|.*\.key$|^mail\.env$|"
                            r"^contact_emails\.json$|.*denylist.*\.txt$)", re.I)
WINDOWS_TEXT = re.compile(r"(\.bat|\.cmd|\.ps1|^README-WINDOWS\.txt)$", re.I)
MAC_SCRIPT = re.compile(r"(\.command|\.sh)$")


def audit_zip(zip_path: Path, tag: str) -> list[str]:
    """Problems with the package's CONTENTS ([] = fine)."""
    problems: list[str] = []
    top = top_folder(tag)
    with zipfile.ZipFile(zip_path) as zf:
        infos = {i.filename: i for i in zf.infolist()}
        rel = {name[len(top) + 1:]: info for name, info in infos.items()
               if name.startswith(top + "/") and not name.endswith("/")}
        for need in PACKAGE_FILES:
            if need not in rel:
                problems.append(f"{zip_path.name}: {need} missing")
        if rel.get("VERSION") and zf.read(rel["VERSION"]).decode("ascii", "replace").strip() != tag.lstrip("v"):
            problems.append(f"{zip_path.name}: VERSION is not {tag.lstrip('v')}")
        for name, info in sorted(rel.items()):
            parts = PurePosixPath(name).parts
            hit = FORBIDDEN_PARTS.intersection(parts[:-1])
            if hit or FORBIDDEN_NAME.match(parts[-1]) or any(p.endswith("_profiles") for p in parts[:-1]):
                problems.append(f"{zip_path.name}: must not contain {name}")
                continue
            if WINDOWS_TEXT.search(parts[-1]) and not name.startswith(("sale-fox-frontend-main/", "frontend-dist/")):
                raw = zf.read(info)
                if any(b > 126 or (b < 32 and b not in (9, 10, 13)) for b in raw):
                    problems.append(f"{zip_path.name}: {name} has non-ASCII bytes")
                if raw.count(b"\r\n") != raw.count(b"\n"):
                    problems.append(f"{zip_path.name}: {name} is not CRLF")
            if MAC_SCRIPT.search(parts[-1]):
                raw = zf.read(info)
                if b"\r" in raw:
                    problems.append(f"{zip_path.name}: {name} has CR line endings (bash refuses them)")
                if not (info.external_attr >> 16) & 0o111:
                    problems.append(f"{zip_path.name}: {name} is not executable")
    return problems


def verify(folder: Path, tag: str) -> list[str]:
    """Problems ([] = fine): every asset present, listed once in SHA256SUMS and matching it; nothing else listed."""
    problems = []
    sums_file = folder / SUMS
    if not sums_file.is_file():
        return [f"{SUMS} missing in {folder}"]
    try:
        listed = parse_sums(sums_file.read_text(encoding="ascii"))
    except (ValueError, UnicodeDecodeError) as exc:
        return [str(exc)]
    want = asset_names(tag)
    for name in want:
        path = folder / name
        if not path.is_file():
            problems.append(f"{name} missing")
        elif name not in listed:
            problems.append(f"{name} not listed in {SUMS}")
        elif sha256_file(path) != listed[name]:
            problems.append(f"{name}: sha256 {sha256_file(path)} != {SUMS} {listed[name]}")
    extra = sorted(set(listed) - set(want))
    if extra:
        problems.append(f"{SUMS} lists unexpected files: {extra}")
    with tarfile.open(folder / want[1]) as tf:  # the updater strips ONE top folder
        tops = {m.name.split("/", 1)[0] for m in tf.getmembers() if m.name not in ("", ".", "pax_global_header")}
    if tops != {top_folder(tag)}:
        problems.append(f"{want[1]} must hold exactly one top folder {top_folder(tag)}/, has {sorted(tops)[:5]}")
    if (folder / want[0]).is_file():
        try:
            problems += audit_zip(folder / want[0], tag)
        except (zipfile.BadZipFile, OSError) as exc:
            problems.append(f"{want[0]} cannot be read as a zip: {exc}")
    return problems


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("build")
    b.add_argument("--repo", default=".")
    b.add_argument("--ref", default="HEAD")
    b.add_argument("--tag", required=True)
    b.add_argument("--out", required=True)
    v = sub.add_parser("verify")
    v.add_argument("--dir", required=True)
    v.add_argument("--tag", required=True)
    a = ap.parse_args()
    if a.cmd == "build":
        hashes = build(Path(a.repo).resolve(), a.ref, a.tag, Path(a.out))
        print(sums_text(hashes), end="")
        problems = verify(Path(a.out), a.tag)
    else:
        problems = verify(Path(a.dir), a.tag)
    for p in problems:
        print(f"::error::{p}")
    if not problems:
        print(f"OK: {', '.join(asset_names(a.tag))} match {SUMS}")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
