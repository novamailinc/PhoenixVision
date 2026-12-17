#!/usr/bin/env bash
set -uo pipefail
LINUX_DIR="$(cd "$(dirname "$0")" && pwd)"
# shellcheck source=common.sh
. "$LINUX_DIR/common.sh"
DATA="$(phoenix_data_dir)"
mkdir -p "$DATA"

KEEP_TRAY=0
EXCEPT_PID=0
while [ "$#" -gt 0 ]; do
  case "$1" in
    --keep-tray) KEEP_TRAY=1 ;;
    --except-pid)
      shift
      EXCEPT_PID="${1:-0}"
      ;;
    --except-pid=*) EXCEPT_PID="${1#*=}" ;;
    *)
      echo "Unknown stop option: $1" >&2
      echo 'Options: --keep-tray --except-pid PID' >&2
      exit 2
      ;;
  esac
  shift
done

# Record the stop first and raise the generation under the lifecycle
# lock. A watchdog repair start that was decided before this moment
# carries the old generation and aborts instead of undoing the stop.
GENERATION="$(phoenix_write_stop)"
echo "Phoenix Vision stop recorded at generation $GENERATION."

TOKEN="$(phoenix_token)"
if [ -n "$TOKEN" ] && command -v curl >/dev/null 2>&1; then
  curl -fsS --max-time 5 -X POST 'http://127.0.0.1:8765/stop' \
    -H "Authorization: Bearer $TOKEN" \
    -H 'Content-Type: application/json' \
    -d '{"reason":"stop script used"}' >/dev/null 2>&1 || true
fi

stop_verified() {
  # $1 is the pid file name. Only a pid whose identity record and
  # command line both verify is signalled. An unverified pid may be
  # an unrelated program after pid reuse, so its stale pid file is
  # removed and the process is left alone.
  local name="$1" pid recorded
  [ -f "$DATA/$name" ] || return 0
  pid="$(phoenix_verified_pid "$name")"
  if [ "$pid" -gt 0 ] && [ "$pid" -eq "$EXCEPT_PID" ]; then
    phoenix_remove_pid_files "$name"
    return 0
  fi
  if [ "$pid" -gt 0 ]; then
    kill "$pid" 2>/dev/null || true
    for _ in $(seq 1 20); do
      [ -d "/proc/$pid" ] || break
      sleep 0.25
    done
    if [ -d "/proc/$pid" ] && [ "$(phoenix_verified_pid "$name")" -eq "$pid" ]; then
      kill -9 "$pid" 2>/dev/null || true
      sleep 0.5
    fi
    if [ -d "/proc/$pid" ]; then
      # Keep the pid record so status and uninstall can see that this
      # verified component is still alive instead of assuming success.
      echo "Phoenix Vision component from $name is still running as pid $pid after the stop attempt."
      return 0
    fi
  else
    recorded="$(tr -dc '0-9' < "$DATA/$name")"
    if [ -n "$recorded" ] && [ -d "/proc/$recorded" ]; then
      echo "Pid file $name named process $recorded without a verified Phoenix Vision identity, so that process was left alone."
    fi
  fi
  phoenix_remove_pid_files "$name"
}

# Watchdog goes first so it cannot repair anything mid stop.
stop_verified watchdog.pid
stop_verified app.pid
stop_verified phoenixvision.pid
if [ "$KEEP_TRAY" -eq 0 ]; then
  stop_verified tray.pid
fi

if [ "$KEEP_TRAY" -eq 1 ]; then
  echo 'Phoenix Vision stopped and disarmed. The tray icon stays so you can start it again.'
else
  echo 'Phoenix Vision stopped and disarmed.'
fi
