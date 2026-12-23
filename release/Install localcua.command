#!/bin/bash
# Double-click to install localcua from this disk image. It opens in Terminal.
# If macOS says it can't be opened, right-click it, choose Open, then Open again.
cd "$(dirname "$0")" || exit 1
WHEEL="$(ls localcua-*.whl 2>/dev/null | head -1)"
if [[ -z "$WHEEL" ]]; then
  echo "The localcua package is missing from this folder."
else
  LOCALCUA_WHEEL="$PWD/$WHEEL" bash ./install.sh "$@"
fi
if [[ -t 0 ]]; then
  echo
  read -n 1 -s -r -p "Press any key to close this window."
  echo
fi
