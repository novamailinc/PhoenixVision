#!/usr/bin/env bash
set -uo pipefail
LINUX_DIR="$(cd "$(dirname "$0")" && pwd)"
ROOT="$(cd "$LINUX_DIR/.." && pwd)"
# shellcheck source=common.sh
. "$LINUX_DIR/common.sh"
DATA="$(phoenix_data_dir)"
mkdir -p "$DATA"

NO_BROWSER=0
NO_TRAY=0
NO_WATCHDOG=0
FOREGROUND=0
EXPECTED_GENERATION=-1
if [ "${PHOENIX_NO_BROWSER:-0}" = '1' ]; then NO_BROWSER=1; fi
while [ "$#" -gt 0 ]; do
  case "$1" in
    --no-browser) NO_BROWSER=1 ;;
    --no-tray) NO_TRAY=1 ;;
    --no-watchdog) NO_WATCHDOG=1 ;;
    --foreground) FOREGROUND=1 ;;
    --expected-generation)
      shift
      EXPECTED_GENERATION="${1:--1}"
      ;;
    --expected-generation=*) EXPECTED_GENERATION="${1#*=}" ;;
    *)
      echo "Unknown start option: $1" >&2
      echo 'Options: --no-browser --no-tray --no-watchdog --foreground' >&2
      exit 2
      ;;
  esac
  shift
done

# Claim this start under the lifecycle lock. A watchdog repair carries
# the generation it observed, so a stop that landed after that
# observation aborts this start instead of being undone by it.
GENERATION="$(phoenix_claim_start "$EXPECTED_GENERATION")"
if [ "$GENERATION" -lt 0 ]; then
  echo 'Phoenix Vision start skipped because a newer stop or start already landed.'
  exit 0
fi

start_still_wanted() {
  phoenix_generation_current "$GENERATION"
}

ensure_helper() {
  # $1 is the pid file name, $2 is the script name, $3 is the marker.
  if phoenix_pid_alive "$1"; then return 0; fi
  nohup bash "$LINUX_DIR/$2" >> "$DATA/${2%.sh}.log" 2>&1 &
  phoenix_save_pid "$1" "$!" "$3"
}

phoenix_component_health
if [ "$PHOENIX_OK_ENGINE" -eq 1 ] && [ "$PHOENIX_OK_CONSOLE" -eq 1 ] &&
   { [ "$NO_TRAY" -eq 1 ] || [ "$PHOENIX_OK_TRAY" -eq 1 ]; } &&
   { [ "$NO_WATCHDOG" -eq 1 ] || [ "$PHOENIX_OK_WATCHDOG" -eq 1 ]; }; then
  echo 'Phoenix Vision is already running with every component healthy.'
  if [ "$NO_BROWSER" -eq 0 ] && command -v xdg-open >/dev/null 2>&1; then
    xdg-open 'http://127.0.0.1:8766' >/dev/null 2>&1 || true
  fi
  exit 0
fi

if [ "$FOREGROUND" -eq 1 ]; then
  # Foreground mode keeps the old terminal behavior. The pid record is
  # saved before exec because exec keeps the same process identity.
  phoenix_save_pid app.pid "$$" 'phoenix_vision_app.py'
  if [ "$NO_BROWSER" -eq 1 ]; then export PHOENIX_NO_BROWSER=1; fi
  exec python3 "$ROOT/phoenix_vision_app.py"
fi

if [ "$PHOENIX_OK_ENGINE" -eq 0 ] || [ "$PHOENIX_OK_CONSOLE" -eq 0 ]; then
  APP_PID="$(phoenix_verified_pid app.pid)"
  if [ "$APP_PID" -gt 0 ]; then
    # A verified app that is still warming up gets a short grace
    # period before it is treated as wedged and replaced.
    for _ in $(seq 1 20); do
      if phoenix_engine_health && phoenix_console_health; then break; fi
      sleep 0.5
    done
  fi
  if ! phoenix_engine_health || ! phoenix_console_health; then
    if ! start_still_wanted; then
      echo 'Phoenix Vision start cancelled because a stop landed before the app started.'
      exit 0
    fi
    if [ "$APP_PID" -gt 0 ] && [ "$(phoenix_verified_pid app.pid)" -eq "$APP_PID" ]; then
      kill "$APP_PID" 2>/dev/null || true
      for _ in $(seq 1 10); do
        [ -d "/proc/$APP_PID" ] || break
        sleep 0.5
      done
      if [ -d "/proc/$APP_PID" ] && [ "$(phoenix_verified_pid app.pid)" -eq "$APP_PID" ]; then
        kill -9 "$APP_PID" 2>/dev/null || true
      fi
      phoenix_remove_pid_files app.pid
    fi
    # The app would open the console itself. This script owns that
    # step so the console opens exactly once per start.
    export PHOENIX_NO_BROWSER=1
    nohup python3 "$ROOT/phoenix_vision_app.py" >> "$DATA/app.log" 2>&1 &
    APP_PID="$!"
    phoenix_save_pid app.pid "$APP_PID" 'phoenix_vision_app.py'
    READY=0
    for _ in $(seq 1 120); do
      if phoenix_engine_health && phoenix_console_health; then READY=1; break; fi
      [ -d "/proc/$APP_PID" ] || break
      if ! start_still_wanted; then break; fi
      sleep 0.5
    done
    if ! start_still_wanted; then
      if [ "$(phoenix_verified_pid app.pid)" -eq "$APP_PID" ]; then
        kill "$APP_PID" 2>/dev/null || true
      fi
      phoenix_remove_pid_files app.pid
      echo 'Phoenix Vision start cancelled because a stop landed while the app started.'
      exit 0
    fi
    if [ "$READY" -ne 1 ]; then
      echo "Phoenix Vision app did not become healthy. Read $DATA/app.log and $DATA/phoenixvision.log." >&2
      exit 1
    fi
  fi
fi

if ! start_still_wanted; then
  echo 'Phoenix Vision start cancelled because a stop landed before the tray and watchdog started.'
  exit 0
fi
if [ "$NO_TRAY" -eq 0 ]; then ensure_helper tray.pid tray.sh 'tray.sh'; fi
if [ "$NO_WATCHDOG" -eq 0 ]; then ensure_helper watchdog.pid watchdog.sh 'watchdog.sh'; fi

if [ "$NO_BROWSER" -eq 0 ] && command -v xdg-open >/dev/null 2>&1; then
  xdg-open 'http://127.0.0.1:8766' >/dev/null 2>&1 || true
fi
echo 'Phoenix Vision is running and disarmed. Arm it from the window or the tray icon.'
echo 'Console: http://127.0.0.1:8766'
