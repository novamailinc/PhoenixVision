#!/usr/bin/env bash
set -uo pipefail
LINUX_DIR="$(cd "$(dirname "$0")" && pwd)"
# shellcheck source=common.sh
. "$LINUX_DIR/common.sh"
DATA="$(phoenix_data_dir)"
mkdir -p "$DATA"
LOG_PATH="$DATA/watchdog.log"
STOP_PATH="$DATA/STOP"

# One watchdog only. A verified live watchdog pid that is not this
# process means another instance already owns the job.
EXISTING="$(phoenix_verified_pid watchdog.pid)"
if [ "$EXISTING" -gt 0 ] && [ "$EXISTING" -ne "$$" ]; then exit 0; fi
phoenix_save_pid watchdog.pid "$$" 'watchdog.sh'

cleanup() {
  if [ "$(phoenix_verified_pid watchdog.pid)" -eq "$$" ]; then
    phoenix_remove_pid_files watchdog.pid
  fi
}
trap cleanup EXIT
trap 'exit 0' TERM INT

if [ -f "$LOG_PATH" ]; then
  LOG_SIZE="$(stat -c%s "$LOG_PATH" 2>/dev/null || printf '0')"
  if [ "$LOG_SIZE" -gt 1048576 ]; then
    tail -n 500 "$LOG_PATH" > "$LOG_PATH.tmp" && mv "$LOG_PATH.tmp" "$LOG_PATH"
  fi
fi

wait_interval() {
  local seconds="$1" step
  for step in $(seq 1 "$seconds"); do
    [ -e "$STOP_PATH" ] && return 1
    sleep 1
  done
  [ ! -e "$STOP_PATH" ]
}

BACKOFF=5
while true; do
  [ -e "$STOP_PATH" ] && break
  GENERATION="$(phoenix_generation)"
  phoenix_component_health
  DOWN=''
  [ "$PHOENIX_OK_ENGINE" -eq 0 ] && DOWN="$DOWN engine"
  [ "$PHOENIX_OK_CONSOLE" -eq 0 ] && DOWN="$DOWN console"
  [ "$PHOENIX_OK_TRAY" -eq 0 ] && DOWN="$DOWN tray"
  if [ -z "$DOWN" ]; then
    BACKOFF=5
    wait_interval 5 || break
    continue
  fi
  STAMP="$(date -u +%Y-%m-%dT%H:%M:%SZ)"
  echo "$STAMP Phoenix Vision component down:$DOWN. Repair requested at generation $GENERATION. Next check in $BACKOFF seconds." >> "$LOG_PATH"
  # The expected generation pins this repair to the state just
  # observed. A stop after this point raises the generation and the
  # repair start aborts rather than resurrecting the product.
  bash "$LINUX_DIR/start.sh" --no-browser --no-watchdog \
    --expected-generation "$GENERATION" >> "$LOG_PATH" 2>&1 || true
  wait_interval "$BACKOFF" || break
  phoenix_component_health
  if [ "$PHOENIX_OK_ENGINE" -eq 1 ] && [ "$PHOENIX_OK_CONSOLE" -eq 1 ] &&
     [ "$PHOENIX_OK_TRAY" -eq 1 ]; then
    BACKOFF=5
  else
    BACKOFF=$((BACKOFF * 2))
    [ "$BACKOFF" -gt 60 ] && BACKOFF=60
  fi
done
