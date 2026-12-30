#!/bin/bash
# Scalefox installer for macOS. Double-click this file (first time: right-click > Open).
# Uses the Mac's own Python 3.9+ if present; otherwise downloads the pinned `uv` (checksum verified)
# and runs the installer with a private Python 3.12. Extra arguments are passed to install.py.
set -u
HERE="$(cd "$(dirname "$0")" && pwd)"
UV_VERSION="0.11.26"
SHA_ARM="8f7fbf1708399b921857bce71e1d60f0d3ccf52a30caebc1c1a2f175dce13ab6"
SHA_X86="922b460202707dd5f4ccacbadbe7f6a546cc46e82a99bf50ca99a7977a78eddd"

finish() {
  # SCALEFOX_NO_PAUSE=1: no final "Press any key" (mac/setup.sh, scripts), like the Windows installer
  if [ -z "${SCALEFOX_NO_PAUSE:-}" ]; then
    echo
    read -r -n 1 -p "Press any key to close this window..." _ || true
    echo
  fi
  exit "$1"
}

py_ok() { "$1" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 9) else 1)' >/dev/null 2>&1; }

PY=""
# /usr/bin/python3 is only real once the Command Line Tools are installed (otherwise it opens an install dialog).
if xcode-select -p >/dev/null 2>&1 && py_ok /usr/bin/python3; then
  PY=/usr/bin/python3
else
  for c in python3.13 python3.12 python3.11 python3.10 python3; do
    p="$(command -v "$c" 2>/dev/null || true)"
    if [ -n "$p" ] && [ "$p" != "/usr/bin/python3" ] && py_ok "$p"; then PY="$p"; break; fi
  done
fi

if [ -n "$PY" ]; then
  echo "Using $PY to run the installer."
  "$PY" "$HERE/install.py" "$@"
  finish $?
fi

echo "No usable Python found; downloading uv $UV_VERSION to run the installer."
ROOT="${SCALEFOX_HOME:-$HOME/Scalefox}"
if [ "$(uname -m)" = "arm64" ] || [ "$(sysctl -n hw.optional.arm64 2>/dev/null)" = "1" ]; then
  ASSET="uv-aarch64-apple-darwin"; SHA="$SHA_ARM"
else
  ASSET="uv-x86_64-apple-darwin"; SHA="$SHA_X86"
fi
mkdir -p "$ROOT/bin" "$ROOT/downloads" || finish 1
ARCHIVE="$ROOT/downloads/$ASSET.tar.gz"
if ! curl -fL --retry 3 -o "$ARCHIVE" "https://github.com/astral-sh/uv/releases/download/$UV_VERSION/$ASSET.tar.gz"; then
  echo "Download failed. Check the internet connection and try again."; finish 1
fi
GOT="$(shasum -a 256 "$ARCHIVE" | awk '{print $1}')"
if [ "$GOT" != "$SHA" ]; then
  rm -f "$ARCHIVE"; echo "Checksum mismatch for $ASSET (got $GOT). Not used."; finish 1
fi
EXTRACT="$ROOT/downloads/uv-extract"
rm -rf "$EXTRACT"; mkdir -p "$EXTRACT"
tar -xzf "$ARCHIVE" -C "$EXTRACT" "$ASSET/uv" || { echo "Could not unpack uv."; finish 1; }
mv -f "$EXTRACT/$ASSET/uv" "$ROOT/bin/uv" && chmod 755 "$ROOT/bin/uv"
rm -rf "$EXTRACT" "$ARCHIVE"
export UV_PYTHON_INSTALL_DIR="$ROOT/python" UV_CACHE_DIR="$ROOT/cache/uv" UV_NO_CONFIG=1 UV_MANAGED_PYTHON=1
unset VIRTUAL_ENV PYTHONPATH PYTHONHOME
"$ROOT/bin/uv" python install 3.12 --no-bin || { echo "Could not get Python 3.12."; finish 1; }
"$ROOT/bin/uv" run --no-project --python 3.12 "$HERE/install.py" --uv "$ROOT/bin/uv" "$@"
finish $?
