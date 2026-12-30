#!/bin/bash
# Scalefox for macOS: double-click (first time: right-click > Open > Open). Runs mac/update.sh in this folder.
# SCALEFOX_NO_PAUSE=1 skips the final "Press any key".
HERE="$(cd "$(dirname "$0")" && pwd)"
bash "$HERE/mac/update.sh" "$@"
RC=$?
if [ -z "${SCALEFOX_NO_PAUSE:-}" ]; then echo; read -r -n 1 -p "Press any key to close this window..." _ || true; echo; fi
exit $RC
