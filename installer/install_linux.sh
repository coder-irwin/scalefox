#!/bin/sh
# Scalefox installer for Linux. In a terminal, in this folder:   sh install_linux.sh
# Uses the computer's own Python 3.9+ if present; otherwise downloads the pinned `uv` (checksum verified)
# and runs the installer with a private Python 3.12. Extra arguments are passed to install.py
# (e.g. sh install_linux.sh --uninstall). Never needs sudo: everything goes into your home folder.
set -u
HERE="$(cd "$(dirname "$0")" && pwd)"
UV_VERSION="0.11.26"
SHA_X86="6426a73c3837e6e2483ee344cbc00f36394d179afcba6183cb77437e67db4af0"
SHA_ARM="befa1a59c91e96eb601b0fd9a97c03dd666f17baba644b2b4db9c59a767e387e"

if [ "$(id -u)" = "0" ]; then
  echo "Run this as your normal user, not as root (no sudo): Scalefox installs into your home folder."
  exit 1
fi

py_ok() { "$1" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 9) else 1)' >/dev/null 2>&1; }

PY=""
for c in python3.13 python3.12 python3.11 python3.10 python3.9 python3; do
  p="$(command -v "$c" 2>/dev/null || true)"
  if [ -n "$p" ] && py_ok "$p"; then PY="$p"; break; fi
done

if [ -n "$PY" ]; then
  echo "Using $PY to run the installer."
  exec "$PY" "$HERE/install.py" "$@"
fi

echo "No Python 3.9+ found; downloading uv $UV_VERSION to run the installer."
case "$(uname -m)" in
  x86_64|amd64) ASSET="uv-x86_64-unknown-linux-gnu"; SHA="$SHA_X86" ;;
  aarch64|arm64) ASSET="uv-aarch64-unknown-linux-gnu"; SHA="$SHA_ARM" ;;
  *) echo "This computer ($(uname -m)) is not supported: Scalefox needs Linux on x86_64 or arm64."; exit 1 ;;
esac
ROOT="${SCALEFOX_HOME:-$HOME/Scalefox}"
mkdir -p "$ROOT/bin" "$ROOT/downloads" || exit 1
ARCHIVE="$ROOT/downloads/$ASSET.tar.gz"
URL="https://github.com/astral-sh/uv/releases/download/$UV_VERSION/$ASSET.tar.gz"
if command -v curl >/dev/null 2>&1; then
  curl -fL --retry 3 -o "$ARCHIVE" "$URL" || { echo "Download failed. Check the internet connection and try again."; exit 1; }
elif command -v wget >/dev/null 2>&1; then
  wget -O "$ARCHIVE" "$URL" || { echo "Download failed. Check the internet connection and try again."; exit 1; }
else
  echo "Neither curl nor wget is installed. Install python3 (or curl) with your package manager and try again."
  exit 1
fi
if command -v sha256sum >/dev/null 2>&1; then
  GOT="$(sha256sum "$ARCHIVE" | awk '{print $1}')"
else
  GOT="$(shasum -a 256 "$ARCHIVE" | awk '{print $1}')"
fi
if [ "$GOT" != "$SHA" ]; then
  rm -f "$ARCHIVE"; echo "Checksum mismatch for $ASSET (got $GOT). Not used."; exit 1
fi
EXTRACT="$ROOT/downloads/uv-extract"
rm -rf "$EXTRACT"; mkdir -p "$EXTRACT"
tar -xzf "$ARCHIVE" -C "$EXTRACT" "$ASSET/uv" || { echo "Could not unpack uv."; exit 1; }
mv -f "$EXTRACT/$ASSET/uv" "$ROOT/bin/uv" && chmod 755 "$ROOT/bin/uv"
rm -rf "$EXTRACT" "$ARCHIVE"
export UV_PYTHON_INSTALL_DIR="$ROOT/python" UV_CACHE_DIR="$ROOT/cache/uv" UV_NO_CONFIG=1 UV_MANAGED_PYTHON=1
unset VIRTUAL_ENV PYTHONPATH PYTHONHOME
"$ROOT/bin/uv" python install 3.12 --no-bin || { echo "Could not get Python 3.12."; exit 1; }
exec "$ROOT/bin/uv" run --no-project --python 3.12 "$HERE/install.py" --uv "$ROOT/bin/uv" "$@"
