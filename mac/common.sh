#!/bin/bash
# Scalefox: shared helpers for mac/setup.sh and mac/update.sh (sourced, never run on its own). bash 3.2 (macOS).

LOG_FILE=""
DEFAULT_PORT=5077

log_to() { LOG_FILE="$1"; mkdir -p "$(dirname "$LOG_FILE")" 2>/dev/null || LOG_FILE=""; }
log() { [ -n "$LOG_FILE" ] && printf '%s %s\n' "$(date '+%Y-%m-%d %H:%M:%S')" "$*" >> "$LOG_FILE" 2>/dev/null; return 0; }
step() { printf '\n\033[36m[%s/%s] %s\033[0m\n' "$1" "$2" "$3"; log "[$1/$2] $3"; }
info() { printf '      %s\n' "$*"; log "      $*"; }
warn() { printf '      \033[33mNOTE: %s\033[0m\n' "$*"; log "      NOTE: $*"; }
fail_msg() { printf '\n\033[31mPROBLEM: %s\033[0m\n' "$*"; log "PROBLEM: $*"; }

default_home() { printf '%s' "${SCALEFOX_HOME:-$HOME/Scalefox}"; }
default_data() { printf '%s' "${SCALEFOX_DATA_DIR:-$HOME/ScalefoxData}"; }
location_note() { printf '%s/install_path.txt' "${SCALEFOX_LOCATION_DIR:-$HOME/Library/Application Support/Scalefox}"; }

write_location_note() {  # install_path data_path
  local note; note="$(location_note)"
  mkdir -p "$(dirname "$note")" 2>/dev/null || return 1
  printf '%s\ndata=%s\n' "$1" "$2" > "$note.tmp.$$" && mv -f "$note.tmp.$$" "$note" && printf '%s' "$note"
}

plain_version() { local v; v="$(printf '%s' "$1" | tr -d '[:space:]')"; printf '%s' "${v#v}"; }
is_version() { printf '%s' "$1" | grep -Eq '^[0-9]+\.[0-9]+\.[0-9]+$'; }
folder_version() { [ -f "$1/VERSION" ] && plain_version "$(cat "$1/VERSION")"; }

# compare_versions A B -> prints -1, 0 or 1
compare_versions() {
  local a1 a2 a3 b1 b2 b3
  IFS=. read -r a1 a2 a3 <<< "$1"; IFS=. read -r b1 b2 b3 <<< "$2"
  for pair in "$a1 $b1" "$a2 $b2" "$a3 $b3"; do
    set -- $pair
    if [ "$1" -lt "$2" ]; then echo -1; return; fi
    if [ "$1" -gt "$2" ]; then echo 1; return; fi
  done
  echo 0
}

# '' when this folder is a good place to run from, else the reason with the fix. Args: folder, required files...
bad_location_reason() {
  local folder="$1"; shift
  case "$folder" in
    */AppTranslocation/*)
      echo "macOS opened this file from a protected copy ($folder). Move the whole unzipped Scalefox folder to your Documents or Downloads folder with Finder, then double-click the file there."; return ;;
  esac
  local t
  for t in "${TMPDIR:-/nonexistent}" /tmp /private/tmp /private/var/folders; do
    t="${t%/}"
    case "$folder/" in
      "$t"/*) echo "This folder is a temporary folder ($folder) that macOS deletes. Move the unzipped Scalefox folder to your Documents or Downloads folder and double-click the file there."; return ;;
    esac
  done
  local m
  for m in "$@"; do
    if [ ! -e "$folder/$m" ]; then
      echo "This folder is incomplete: $m is missing in $folder. Double-click the downloaded ZIP to unzip ALL of it and run the file from the unzipped folder."; return
    fi
  done
  echo ""
}

path_inside() {  # child parent
  case "${1%/}/" in "${2%/}"/*) return 0 ;; esac
  return 1
}

find_chrome() {
  local rel="Google Chrome.app/Contents/MacOS/Google Chrome"
  for p in "/Applications/$rel" "$HOME/Applications/$rel"; do [ -x "$p" ] && { printf '%s' "$p"; return 0; }; done
  return 1
}

py_ok() { "$1" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 9) else 1)' >/dev/null 2>&1; }

app_port() {  # data_path
  if [ -n "${SCALEFOX_PORT:-}" ]; then printf '%s' "$SCALEFOX_PORT"; return; fi
  local p=""
  [ -f "$1/settings.json" ] && p="$(/usr/bin/python3 -c 'import json,sys; print(json.load(open(sys.argv[1])).get("port") or "")' "$1/settings.json" 2>/dev/null \
    || sed -n 's/.*"port"[[:space:]]*:[[:space:]]*\([0-9][0-9]*\).*/\1/p' "$1/settings.json" | head -1)"
  printf '%s' "${p:-$DEFAULT_PORT}"
}

health_version() {  # port -> version or ''
  curl -s --noproxy '*' --max-time 5 "http://127.0.0.1:$1/health" 2>/dev/null \
    | sed -n 's/.*"version"[[:space:]]*:[[:space:]]*"\([^"]*\)".*/\1/p' | head -1
}

wait_health_version() {  # port want seconds
  local end=$(( $(date +%s) + $3 )) seen=""
  while [ "$(date +%s)" -lt "$end" ]; do
    seen="$(health_version "$1")"
    if [ -n "$seen" ] && [ "$(plain_version "$seen")" = "$(plain_version "$2")" ]; then printf '%s' "$seen"; return 0; fi
    sleep 2
  done
  printf '%s' "$seen"; return 1
}

is_install() {  # path
  [ -n "$1" ] && [ -d "$1/releases" ] && { [ -f "$1/install-state.json" ] || [ -e "$1/current" ]; }
}

installed_version() {  # install_path
  if [ -L "$1/current" ] || [ -d "$1/current" ]; then
    local t; t="$(basename "$(cd "$1/current" 2>/dev/null && pwd -P)")"
    if is_version "$(plain_version "$t")"; then plain_version "$t"; return; fi
  fi
  folder_version "$1"
}

plist_value() {  # plist key-path
  /usr/libexec/PlistBuddy -c "Print :$2" "$1" 2>/dev/null
}

# Where is Scalefox installed? Location note > desktop link > LaunchAgent > folder search. Prints 3 lines on stdout:
# install path, data path ('' = default), how it was found (notes go to stderr: callers capture stdout).
# Returns 1 when nothing was found.
find_install() {
  local note p d
  note="$(location_note)"
  if [ -f "$note" ]; then
    p="$(sed -n 1p "$note")"; d="$(sed -n 's/^data=//p' "$note" | head -1)"
    if is_install "$p"; then printf '%s\n%s\n%s\n' "$p" "$d" "location note $note"; return 0; fi
    [ -n "$p" ] && warn "the location note points to $p, which is not a Scalefox install" >&2
  fi
  # a desktop alias/symlink named Scalefox* that points into an install
  local f
  for f in "$HOME/Desktop"/Scalefox*; do
    [ -L "$f" ] || continue
    p="$(cd "$f" 2>/dev/null && pwd -P)"
    if is_install "$p"; then printf '%s\n%s\n%s\n' "$p" "" "desktop link $f"; return 0; fi
  done
  local plist="${SCALEFOX_LAUNCHAGENTS_DIR:-$HOME/Library/LaunchAgents}/in.scalefox.user.plist"
  if [ -f "$plist" ]; then
    p="$(plist_value "$plist" EnvironmentVariables:SCALEFOX_HOME)"; [ -n "$p" ] || p="$(plist_value "$plist" WorkingDirectory)"
    d="$(plist_value "$plist" EnvironmentVariables:SCALEFOX_DATA_DIR)"
    if is_install "$p"; then printf '%s\n%s\n%s\n' "$p" "$d" "start-at-login entry $plist"; return 0; fi
  fi
  for p in "$(default_home)" "$HOME/Scalefox"; do
    if is_install "$p"; then printf '%s\n%s\n%s\n' "$p" "" "usual folder $p"; return 0; fi
  done
  local hit
  hit="$(find "$HOME" -maxdepth 3 -name install-state.json -not -path '*/Library/*' 2>/dev/null | head -20)"
  while IFS= read -r f; do
    [ -n "$f" ] || continue
    p="$(dirname "$f")"
    if is_install "$p"; then printf '%s\n%s\n%s\n' "$p" "" "folder search"; return 0; fi
  done <<< "$hit"
  return 1
}
