#!/usr/bin/env bash
set -uo pipefail
LINUX_DIR="$(cd "$(dirname "$0")" && pwd)"
# shellcheck source=common.sh
. "$LINUX_DIR/common.sh"
DATA="$(phoenix_data_dir)"

WAIT=0
case "${1:-}" in
  '') ;;
  --wait) WAIT=1 ;;
  *)
    echo "Unknown status option: $1" >&2
    echo 'Options: --wait' >&2
    exit 2
    ;;
esac

phoenix_component_health
ALL_OK=1
report() {
  # $1 name, $2 ok flag, $3 pid
  if [ "$2" -eq 1 ]; then
    if [ "$3" -gt 0 ]; then
      echo "$1 ok, pid $3 identity verified."
    else
      echo "$1 ok by health check, no verified pid record."
    fi
  else
    echo "$1 down."
    ALL_OK=0
  fi
}
report engine "$PHOENIX_OK_ENGINE" "$PHOENIX_PID_APP"
report console "$PHOENIX_OK_CONSOLE" "$PHOENIX_PID_APP"
report tray "$PHOENIX_OK_TRAY" "$PHOENIX_PID_TRAY"
report watchdog "$PHOENIX_OK_WATCHDOG" "$PHOENIX_PID_WATCHDOG"

GENERATION="$(phoenix_generation)"
if [ -e "$DATA/STOP" ]; then
  echo "Stop recorded at generation $GENERATION."
else
  echo "No stop recorded. Lifecycle generation $GENERATION."
fi

TOKEN="$(phoenix_token)"
if [ -z "$TOKEN" ]; then
  echo 'Phoenix Vision has not been started yet, so no token exists.'
elif [ "$PHOENIX_OK_ENGINE" -eq 1 ] && command -v curl >/dev/null 2>&1; then
  curl -fsS --max-time 5 'http://127.0.0.1:8765/state' \
    -H "Authorization: Bearer $TOKEN" 2>/dev/null || \
    echo 'Phoenix Vision engine state could not be read.'
  echo
fi

if [ "$WAIT" -eq 1 ]; then
  printf 'Press Enter to close '
  read -r _ || true
fi
if [ "$ALL_OK" -eq 1 ]; then exit 0; fi
exit 1
