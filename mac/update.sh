#!/bin/bash
# Scalefox for macOS: update an installed Scalefox from THIS newly downloaded and unzipped folder. Started by
# "Update (Mac).command". No internet needed. The update is done by Scalefox's own updater (updater/update.py, the
# one the in-app Update button uses): waits while an order runs, backs up the data, puts the new version next to
# the old one, installs its packages, tests it on a spare port, stops the app, switches, starts it, checks the
# version. ANY failure puts the old version back and starts it. Data is never replaced.
# Options: --wait-busy-minutes N (default 30)  --no-browser
set -u
HERE="$(cd "$(dirname "$0")/.." && pwd)"
. "$HERE/mac/common.sh"
TOTAL=7; WAIT_MIN=30; NO_BROWSER=""
while [ $# -gt 0 ]; do
  case "$1" in
    --wait-busy-minutes) WAIT_MIN="${2:-30}"; shift ;;
    --no-browser) NO_BROWSER=1 ;;
    *) echo "unknown option: $1"; exit 2 ;;
  esac
  shift
done
stop_update() { fail_msg "$1"; echo; [ -n "$LOG_FILE" ] && echo "The log is in $LOG_FILE"; exit 1; }

printf '\nScalefox update\n===============\n'
step 1 $TOTAL "Checking this new folder"
BAD="$(bad_location_reason "$HERE" VERSION updater/update.py installer/launcher.py mac/update.sh)"
[ -z "$BAD" ] || stop_update "$BAD"
NEW="$(folder_version "$HERE")"
is_version "$NEW" || stop_update "The VERSION file in $HERE does not hold a version like 1.2.3."
info "New version in this folder: $NEW"

step 2 $TOTAL "Finding your Scalefox install"
FOUND="$(find_install)" || stop_update "No Scalefox install was found on this Mac. To install Scalefox for the first time, double-click \"Install (Mac).command\" in this folder instead."
INSTALL_PATH="$(printf '%s\n' "$FOUND" | sed -n 1p)"
DATA_PATH="$(printf '%s\n' "$FOUND" | sed -n 2p)"; [ -n "$DATA_PATH" ] || DATA_PATH="$(default_data)"
HOW="$(printf '%s\n' "$FOUND" | sed -n 3p)"
log_to "$DATA_PATH/logs/update.log"
log "==== update script started from $HERE ===="
if path_inside "$HERE" "$INSTALL_PATH" || path_inside "$HERE" "$DATA_PATH"; then
  stop_update "This folder is inside the installed Scalefox. Move the NEW download elsewhere (e.g. Downloads) and run it there."
fi
OLD="$(installed_version "$INSTALL_PATH")"
info "Found by:       $HOW"
info "Program folder: $INSTALL_PATH"
info "Data folder:    $DATA_PATH"
info "Version:        $OLD  ->  $NEW"

step 3 $TOTAL "Comparing versions"
if is_version "$OLD"; then
  CMP="$(compare_versions "$NEW" "$OLD")"
  if [ "$CMP" = "0" ]; then info "Scalefox $OLD is already installed. Nothing to do."; log "already up to date"; exit 0; fi
  [ "$CMP" = "1" ] || stop_update "This folder holds an OLDER version ($NEW) than the installed one ($OLD). Download the newest Scalefox, or use the in-app Update button."
fi
info "Updating $OLD -> $NEW"

step 4 $TOTAL "Getting ready"
PY=""
for c in "$INSTALL_PATH/launcher-venv/bin/python" "$INSTALL_PATH/venv-v$OLD/bin/python" "$INSTALL_PATH/venv/bin/python"; do
  if [ -x "$c" ] && "$c" -c 'import sys' >/dev/null 2>&1; then PY="$c"; break; fi
done
if [ -z "$PY" ]; then
  for c in python3.13 python3.12 python3.11 python3.10 python3; do
    p="$(command -v "$c" 2>/dev/null || true)"; if [ -n "$p" ] && py_ok "$p"; then PY="$p"; break; fi
  done
fi
[ -n "$PY" ] || stop_update "The Python of the installed Scalefox does not start. Run \"Install (Mac).command\" from this folder instead: it repairs the install and keeps your data."
info "Python for the updater: $PY"
PORT="$(app_port "$DATA_PATH")"
RUNNING="$(health_version "$PORT")"
if [ -n "$RUNNING" ]; then info "Scalefox $RUNNING is running on port $PORT."; else info "Scalefox is not running now (port $PORT)."; fi

step 5 $TOTAL "Updating (waits for a running order, backs up, installs, tests; undoes itself on any problem)"
info "This takes 2-10 minutes. Do not close this window."
log "updater: $PY $HERE/updater/update.py --apply --from-folder $HERE --wait-busy $((WAIT_MIN * 60))"
SCALEFOX_HOME="$INSTALL_PATH" SCALEFOX_DATA_DIR="$DATA_PATH" "$PY" "$HERE/updater/update.py" --apply \
  --from-folder "$HERE" --wait-busy "$((WAIT_MIN * 60))"
RC=$?
log "updater exit $RC"
case "$RC" in
  0) ;;
  2) stop_update "The update did not start (reason above): nothing was changed and Scalefox $OLD keeps running. If an order is still running, run \"Update (Mac).command\" again when it is done." ;;
  1) stop_update "The update to $NEW failed and was undone automatically: Scalefox $OLD is running again with your data as before. The reason is above and in the log." ;;
  *) stop_update "The update failed and could not be fully undone (exit $RC). Run \"Install (Mac).command\" from this folder: it repairs the install and keeps your data. Then send the logs from the app." ;;
esac

step 6 $TOTAL "Checking the new version"
PORT="$(app_port "$DATA_PATH")"
SEEN="$(wait_health_version "$PORT" "$NEW" 180)" \
  || stop_update "The updater finished, but the app on port $PORT reports \"$SEEN\" instead of $NEW. Restart the Mac; if it stays like this, run \"Install (Mac).command\" from this folder."
info "Scalefox $SEEN answers on http://127.0.0.1:$PORT"

step 7 $TOTAL "Finishing"
NOTE="$(write_location_note "$INSTALL_PATH" "$DATA_PATH")" && info "Location note: $NOTE"
[ -n "$NO_BROWSER" ] || open "http://127.0.0.1:$PORT/" 2>/dev/null || true
printf '\n\033[32mDONE: Scalefox is updated %s -> %s and running. Your data is as before.\033[0m\n' "$OLD" "$NEW"
echo "You can delete this downloaded folder now."
log "==== update script finished OK: $OLD -> $NEW ===="
exit 0
