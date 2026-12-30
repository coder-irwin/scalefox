#!/bin/bash
# Scalefox for macOS: install or repair from THIS unzipped folder. Started by "Install (Mac).command".
# Installs only what is missing (Google Chrome: Homebrew when present, else Google's own disk image into
# ~/Applications after checking Google's signature; Python: the Mac's Python 3.9+ or a private Python 3.12 via the
# checksum-pinned uv), builds the app's Python environment, checks it, sets up start at login (launchd) and a
# desktop link, opens the app. Running it again repairs. Data in ~/ScalefoxData is never touched. No admin rights.
# Options: --no-startup  --no-browser  --port N ; anything else goes to installer/install.py.
set -u
HERE="$(cd "$(dirname "$0")/.." && pwd)"
. "$HERE/mac/common.sh"
TOTAL=7
NO_STARTUP=""; NO_BROWSER=""; PORT_ARG=""; REST=()
while [ $# -gt 0 ]; do
  case "$1" in
    --no-startup) NO_STARTUP=1 ;;
    --no-browser) NO_BROWSER=1 ;;
    --port) PORT_ARG="${2:-}"; shift ;;
    *) REST+=("$1") ;;
  esac
  shift
done
INSTALL_PATH="$(default_home)"; DATA_PATH="$(default_data)"
log_to "$DATA_PATH/logs/setup.log"
log "==== Scalefox setup started from $HERE ===="
stop_setup() { fail_msg "$1"; echo; echo "Nothing you saved was changed. The log is in $LOG_FILE"; exit 1; }

printf '\nScalefox setup\n==============\n'
step 1 $TOTAL "Checking this folder"
BAD="$(bad_location_reason "$HERE" VERSION installer/install.py updater/update.py mac/setup.sh)"
[ -z "$BAD" ] || stop_setup "$BAD"
VERSION="$(folder_version "$HERE")"
is_version "$VERSION" || stop_setup "The VERSION file in $HERE does not hold a version like 1.2.3."
if path_inside "$HERE" "$INSTALL_PATH" || path_inside "$HERE" "$DATA_PATH"; then
  stop_setup "This folder is inside the Scalefox program or data folder. Move the unzipped download elsewhere (e.g. Downloads) and run it there."
fi
info "Scalefox version in this folder: $VERSION"
info "Program folder: $INSTALL_PATH"
info "Data folder:    $DATA_PATH  (kept on every repair and update)"

step 2 $TOTAL "Checking macOS"
[ "$(id -u)" != "0" ] || stop_setup "Run this as your normal user, not as root (no sudo)."
info "macOS $(sw_vers -productVersion 2>/dev/null), $(uname -m)"
FREE_KB="$(df -Pk "$HOME" | awk 'NR==2 {print $4}')"
if [ -n "$FREE_KB" ] && [ "$FREE_KB" -lt 2097152 ]; then
  stop_setup "Only $((FREE_KB / 1048576)) GB is free: Scalefox needs about 2 GB. Free some space and run setup again."
fi
info "Free space: $((FREE_KB / 1048576)) GB"

step 3 $TOTAL "Checking Google Chrome"
CHROME="$(find_chrome || true)"
if [ -n "$CHROME" ]; then
  info "Found: $CHROME"
else
  if command -v brew >/dev/null 2>&1; then
    info "Google Chrome is missing: installing it with Homebrew ..."
    brew install --cask google-chrome || warn "Homebrew could not install Google Chrome."
    CHROME="$(find_chrome || true)"
  fi
  if [ -z "$CHROME" ]; then
    info "Downloading Google Chrome from Google (dl.google.com) into ~/Applications (no admin rights needed) ..."
    DMG="$INSTALL_PATH/downloads/googlechrome.dmg"; MNT="$INSTALL_PATH/downloads/chrome-mount"
    mkdir -p "$INSTALL_PATH/downloads" "$HOME/Applications"
    if curl -fL --retry 3 -o "$DMG" "https://dl.google.com/chrome/mac/universal/stable/GGRO/googlechrome.dmg" \
       && hdiutil attach -nobrowse -readonly -mountpoint "$MNT" "$DMG" >/dev/null; then
      APP="$MNT/Google Chrome.app"
      if codesign --verify --deep --strict "$APP" 2>/dev/null \
         && codesign -dv --verbose=2 "$APP" 2>&1 | grep -q 'TeamIdentifier=EQHXZ8M8AV'; then
        ditto "$APP" "$HOME/Applications/Google Chrome.app"
      else
        warn "The downloaded Chrome is not validly signed by Google, so it was not installed."
      fi
      hdiutil detach "$MNT" >/dev/null 2>&1 || true
    else
      warn "The Chrome download did not work."
    fi
    rm -f "$DMG"
    CHROME="$(find_chrome || true)"
  fi
  if [ -n "$CHROME" ]; then info "Installed: $CHROME"; else warn "Install Google Chrome from https://www.google.com/chrome/ , then run this again."; fi
fi

step 4 $TOTAL "Checking Python"
PY=""
if xcode-select -p >/dev/null 2>&1 && py_ok /usr/bin/python3; then PY=/usr/bin/python3; fi
if [ -z "$PY" ]; then
  for c in python3.13 python3.12 python3.11 python3.10 python3; do
    p="$(command -v "$c" 2>/dev/null || true)"
    if [ -n "$p" ] && [ "$p" != "/usr/bin/python3" ] && py_ok "$p"; then PY="$p"; break; fi
  done
fi
if [ -n "$PY" ]; then info "Using the Mac's Python: $PY"; else info "No Python 3.9+ here: the installer gets its own private Python 3.12."; fi

step 5 $TOTAL "Installing Scalefox (program files, Python packages, desktop link, start at login)"
SOURCE="$HERE"
if [ -e "$HERE/.git" ]; then
  SOURCE="$INSTALL_PATH/../ScalefoxSetup-source"; mkdir -p "$SOURCE"; SOURCE="$(cd "$SOURCE" && pwd)"
  info "Copying the code (without .git) to $SOURCE"
  rsync -a --delete --exclude .git --exclude node_modules --exclude __pycache__ --exclude .venv --exclude venv "$HERE/" "$SOURCE/" \
    || stop_setup "Could not copy the code to $SOURCE."
fi
ARGS=(--source "$SOURCE" --tag "v$VERSION" --no-browser)
[ -n "$NO_STARTUP" ] && ARGS+=(--no-autostart)
[ -n "$PORT_ARG" ] && ARGS+=(--port "$PORT_ARG")
[ ${#REST[@]} -gt 0 ] && ARGS+=("${REST[@]}")
log "install.py ${ARGS[*]}"
SCALEFOX_NO_PAUSE=1 bash "$HERE/installer/install_mac.command" "${ARGS[@]}" </dev/null
RC=$?
[ "$RC" = "0" ] || stop_setup "The installer stopped (exit $RC). The reason is printed above and in $INSTALL_PATH/installer.log. Fix it and run \"Install (Mac).command\" again: it repairs."

step 6 $TOTAL "Checking that Scalefox works"
VPY="$INSTALL_PATH/venv-v$VERSION/bin/python"; [ -x "$VPY" ] || VPY="$INSTALL_PATH/venv/bin/python"
if [ -x "$VPY" ]; then
  "$VPY" -c 'import flask, waitress, selenium, openpyxl, pandas, requests' >/dev/null 2>&1 \
    || stop_setup "The Python packages of Scalefox do not load ($VPY). Run \"Install (Mac).command\" again."
  info "Python packages load: OK"
else
  warn "No app Python found at $VPY; relying on the health check."
fi
PORT="$(app_port "$DATA_PATH")"
SEEN="$(wait_health_version "$PORT" "$VERSION" 120)"
if [ "$(plain_version "$SEEN")" != "$VERSION" ]; then
  [ -n "$SEEN" ] && stop_setup "Scalefox answers on port $PORT but reports version $SEEN, not $VERSION."
  stop_setup "Scalefox does not answer on http://127.0.0.1:$PORT . See $DATA_PATH/logs."
fi
info "Scalefox $SEEN answers on http://127.0.0.1:$PORT"

step 7 $TOTAL "Finishing"
NOTE="$(write_location_note "$INSTALL_PATH" "$DATA_PATH")" && info "Location note: $NOTE" || warn "Could not write the location note."
[ -n "$NO_BROWSER" ] || open "http://127.0.0.1:$PORT/" 2>/dev/null || true
printf '\n\033[32mDONE: Scalefox %s is installed and running: http://127.0.0.1:%s\033[0m\n' "$VERSION" "$PORT"
echo "Use the \"Scalefox\" link on the desktop to open it. It starts by itself when you log in."
echo "Sign in to your store accounts yourself in Account Setup; Scalefox never asks for passwords here."
log "==== setup finished OK: $VERSION on port $PORT ===="
exit 0
