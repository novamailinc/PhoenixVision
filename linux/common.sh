#!/usr/bin/env bash
# Shared helpers for the Phoenix Vision Linux scripts.
#
# Component model: the app process hosts engine and console threads,
# while tray and watchdog are separate processes. A pid file alone
# never proves identity because Linux reuses pids. Every saved pid
# carries a sidecar identity record with the process start time, the
# boot id and a command line marker, and a pid is only trusted or
# stopped after those checks pass.
#
# Lifecycle model: a generation counter plus a STOP file guard the
# start and stop race. Stop raises the generation and writes STOP
# under a short file lock. A watchdog repair start carries the
# generation it observed, so a stop that lands after the watchdog
# decision makes that start abort instead of resurrecting the product.

phoenix_linux_dir() {
  cd "$(dirname "${BASH_SOURCE[0]}")" && pwd
}

phoenix_root_dir() {
  cd "$(phoenix_linux_dir)/.." && pwd
}

# Matches phoenix_vision_app.py: PHOENIX_HOME wins, otherwise the data
# folder lives under the XDG data home.
phoenix_data_dir() {
  if [ -n "${PHOENIX_HOME:-}" ]; then
    printf '%s/data\n' "$PHOENIX_HOME"
  else
    printf '%s/phoenix-vision/data\n' "${XDG_DATA_HOME:-$HOME/.local/share}"
  fi
}

phoenix_pid_marker() {
  case "$1" in
    app.pid|engine.pid|console.pid|phoenixvision.pid) printf 'phoenix_vision_app.py\n' ;;
    tray.pid) printf 'tray.sh\n' ;;
    watchdog.pid) printf 'watchdog.sh\n' ;;
    *) printf '\n' ;;
  esac
}

phoenix_proc_starttime() {
  local stat rest
  stat="$(cat "/proc/$1/stat" 2>/dev/null)" || return 1
  rest="${stat##*) }"
  # Field 22 of the full record is field 20 after the comm field.
  printf '%s\n' "$rest" | awk '{print $20}'
}

phoenix_boot_id() {
  cat /proc/sys/kernel/random/boot_id 2>/dev/null || printf 'unknown\n'
}

phoenix_save_pid() {
  local name="$1" pid="$2" marker="${3:-}" data
  data="$(phoenix_data_dir)"
  mkdir -p "$data"
  if [ -z "$marker" ]; then marker="$(phoenix_pid_marker "$name")"; fi
  printf '%s\n' "$pid" > "$data/$name"
  {
    printf 'pid=%s\n' "$pid"
    printf 'marker=%s\n' "$marker"
    printf 'starttime=%s\n' "$(phoenix_proc_starttime "$pid" 2>/dev/null || printf '')"
    printf 'boot_id=%s\n' "$(phoenix_boot_id)"
  } > "$data/$name.identity"
}

phoenix_remove_pid_files() {
  local data
  data="$(phoenix_data_dir)"
  rm -f "$data/$1" "$data/$1.identity"
}

phoenix_identity_value() {
  local file="$1" key="$2"
  [ -f "$file" ] || return 0
  grep "^$key=" "$file" 2>/dev/null | head -n 1 | cut -d= -f2-
}

# Prints the pid when identity verifies, otherwise prints 0.
phoenix_verified_pid() {
  local name="$1" data pid marker cmdline identity saved_pid saved_marker
  local saved_start saved_boot live_start
  data="$(phoenix_data_dir)"
  [ -f "$data/$name" ] || { printf '0\n'; return 0; }
  pid="$(tr -dc '0-9' < "$data/$name")"
  if [ -z "$pid" ] || [ "$pid" -le 0 ] 2>/dev/null; then printf '0\n'; return 0; fi
  [ -d "/proc/$pid" ] || { printf '0\n'; return 0; }
  marker="$(phoenix_pid_marker "$name")"
  identity="$data/$name.identity"
  if [ -f "$identity" ]; then
    saved_pid="$(phoenix_identity_value "$identity" pid)"
    saved_marker="$(phoenix_identity_value "$identity" marker)"
    saved_start="$(phoenix_identity_value "$identity" starttime)"
    saved_boot="$(phoenix_identity_value "$identity" boot_id)"
    if [ "$saved_pid" != "$pid" ]; then printf '0\n'; return 0; fi
    if [ -n "$saved_marker" ]; then marker="$saved_marker"; fi
    if [ -n "$saved_boot" ] && [ "$saved_boot" != "$(phoenix_boot_id)" ]; then
      printf '0\n'; return 0
    fi
    if [ -n "$saved_start" ]; then
      live_start="$(phoenix_proc_starttime "$pid" 2>/dev/null || printf '')"
      if [ "$live_start" != "$saved_start" ]; then printf '0\n'; return 0; fi
    fi
  fi
  if [ -n "$marker" ]; then
    cmdline="$(tr '\0' ' ' < "/proc/$pid/cmdline" 2>/dev/null || printf '')"
    case "$cmdline" in
      *"$marker"*) ;;
      *) printf '0\n'; return 0 ;;
    esac
  fi
  printf '%s\n' "$pid"
}

phoenix_pid_alive() {
  [ "$(phoenix_verified_pid "$1")" -gt 0 ]
}

phoenix_http_ok() {
  local url="$1" needle="${2:-}"
  if command -v curl >/dev/null 2>&1; then
    if [ -n "$needle" ]; then
      curl -fsS --max-time 2 "$url" 2>/dev/null | grep -Eq "$needle"
    else
      curl -fsS --max-time 2 -o /dev/null "$url" 2>/dev/null
    fi
  else
    PHOENIX_URL="$url" PHOENIX_NEEDLE="$needle" python3 - <<'PYEOF'
import os, re, sys, urllib.request
try:
    with urllib.request.urlopen(os.environ["PHOENIX_URL"], timeout=2) as response:
        body = response.read().decode("utf-8", "replace")
        if response.status != 200:
            sys.exit(1)
    needle = os.environ.get("PHOENIX_NEEDLE", "")
    if needle and not re.search(needle, body):
        sys.exit(1)
except Exception:
    sys.exit(1)
PYEOF
  fi
}

phoenix_engine_health() {
  phoenix_http_ok 'http://127.0.0.1:8765/health' '"ok"[[:space:]]*:[[:space:]]*true'
}

phoenix_console_health() {
  phoenix_http_ok 'http://127.0.0.1:8766/'
}

# Sets PHOENIX_OK_ENGINE, PHOENIX_OK_CONSOLE, PHOENIX_OK_TRAY,
# PHOENIX_OK_WATCHDOG and the matching PHOENIX_PID values.
phoenix_component_health() {
  PHOENIX_PID_APP="$(phoenix_verified_pid app.pid)"
  if [ "$PHOENIX_PID_APP" -le 0 ]; then
    PHOENIX_PID_APP="$(phoenix_verified_pid phoenixvision.pid)"
  fi
  PHOENIX_PID_TRAY="$(phoenix_verified_pid tray.pid)"
  PHOENIX_PID_WATCHDOG="$(phoenix_verified_pid watchdog.pid)"
  if phoenix_engine_health; then PHOENIX_OK_ENGINE=1; else PHOENIX_OK_ENGINE=0; fi
  if phoenix_console_health; then PHOENIX_OK_CONSOLE=1; else PHOENIX_OK_CONSOLE=0; fi
  if [ "$PHOENIX_PID_TRAY" -gt 0 ]; then PHOENIX_OK_TRAY=1; else PHOENIX_OK_TRAY=0; fi
  if [ "$PHOENIX_PID_WATCHDOG" -gt 0 ]; then PHOENIX_OK_WATCHDOG=1; else PHOENIX_OK_WATCHDOG=0; fi
}

phoenix_generation() {
  local data value
  data="$(phoenix_data_dir)"
  if [ -f "$data/generation.txt" ]; then
    value="$(tr -dc '0-9' < "$data/generation.txt")"
    printf '%s\n' "${value:-0}"
  else
    printf '0\n'
  fi
}

# Claims a start and prints the claimed generation. Prints a negative
# value when an expected generation no longer matches, which means a
# stop or another start landed after the caller decided to start.
phoenix_claim_start() {
  local expected="${1:--1}" data current claimed
  data="$(phoenix_data_dir)"
  mkdir -p "$data"
  (
    flock -w 30 9 || exit 1
    current="$(phoenix_generation)"
    if [ "$expected" -ge 0 ] && [ "$current" -ne "$expected" ]; then
      printf '%s\n' '-1'
      exit 0
    fi
    claimed=$((current + 1))
    printf '%s\n' "$claimed" > "$data/generation.txt"
    rm -f "$data/STOP"
    printf '%s\n' "$claimed"
  ) 9>"$data/lifecycle.lock"
}

# Records a stop and prints its generation. The STOP file carries the
# generation so every watcher can tell a fresh stop from an old one.
phoenix_write_stop() {
  local data generation
  data="$(phoenix_data_dir)"
  mkdir -p "$data"
  (
    flock -w 30 9 || exit 1
    generation=$(( $(phoenix_generation) + 1 ))
    printf '%s\n' "$generation" > "$data/generation.txt"
    {
      printf 'generation=%s\n' "$generation"
      printf 'utc=%s\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)"
    } > "$data/STOP"
    printf '%s\n' "$generation"
  ) 9>"$data/lifecycle.lock"
}

phoenix_generation_current() {
  local data
  data="$(phoenix_data_dir)"
  [ ! -e "$data/STOP" ] && [ "$(phoenix_generation)" -eq "$1" ]
}

# Tray tooltips cap at 63 characters on the Windows side, and the same
# cap keeps Linux tray text and status text consistent.
phoenix_limit_tooltip() {
  local clean
  clean="$(printf '%s' "$1" | tr '\n\t' '  ' | sed 's/  */ /g; s/^ //; s/ $//')"
  if [ "${#clean}" -le 63 ]; then
    printf '%s\n' "$clean"
  else
    printf '%s...\n' "$(printf '%s' "$clean" | cut -c1-60 | sed 's/ $//')"
  fi
}

phoenix_token() {
  local data
  data="$(phoenix_data_dir)"
  if [ -f "$data/token.txt" ]; then
    tr -d '[:space:]' < "$data/token.txt"
  fi
}

# Prints one missing relative path per line and returns nonzero when
# the tree is incomplete.
phoenix_install_ready() {
  local dir="$1" missing=0 relative
  for relative in \
    engine/phoenixvision.py phoenix_console.py phoenix_vision_app.py \
    version.json windows/common.ps1 windows/start.ps1 windows/stop.ps1 \
    windows/status.ps1 windows/tray.ps1 windows/watchdog.ps1 \
    windows/repair.ps1 windows/install.ps1 windows/uninstall.ps1 \
    linux/common.sh linux/start.sh linux/stop.sh linux/status.sh \
    linux/tray.sh linux/watchdog.sh linux/repair.sh linux/install.sh \
    linux/uninstall.sh; do
    if [ ! -f "$dir/$relative" ]; then
      printf '%s\n' "$relative"
      missing=1
    fi
  done
  if [ "$missing" -eq 0 ]; then
    if ! grep -Eq '"version"[[:space:]]*:[[:space:]]*"[^"]+"' "$dir/version.json"; then
      printf '%s\n' 'version.json version field'
      missing=1
    fi
  fi
  return "$missing"
}

# Deletes one tree without ever following a link. A link itself is
# unlinked only, and rm never follows links found inside a tree.
phoenix_remove_tree_safely() {
  local path="$1"
  if [ -z "$path" ] || [ "$path" = '/' ] || [ "$path" = "$HOME" ]; then
    echo "Refusing to remove unsafe path: $path" >&2
    return 1
  fi
  if [ -L "$path" ]; then
    rm -f "$path"
  elif [ -e "$path" ]; then
    rm -rf "$path"
  fi
}

# Swaps a verified staged tree into place. The old tree becomes the
# backup, a data folder inside the install moves across untouched,
# and files the new version dropped cannot linger because the whole
# tree is replaced.
phoenix_switch_staged_install() {
  local staging="$1" install_dir="$2" backup="$3" had_install=0
  if [ -L "$install_dir" ]; then
    echo "Refusing to replace a linked install folder: $install_dir" >&2
    return 1
  fi
  if [ -e "$backup" ]; then
    echo "Backup folder already exists: $backup" >&2
    return 1
  fi
  if [ -e "$install_dir" ]; then
    had_install=1
    mv "$install_dir" "$backup"
  fi
  if ! mv "$staging" "$install_dir"; then
    if [ "$had_install" -eq 1 ] && [ ! -e "$install_dir" ]; then
      mv "$backup" "$install_dir"
    fi
    return 1
  fi
  if [ "$had_install" -eq 1 ] && [ -e "$backup/data" ] && [ ! -e "$install_dir/data" ]; then
    mv "$backup/data" "$install_dir/data"
  fi
}

# Restores the backup tree after a failed install or update. The data
# folder from the failed tree wins because it is the newest user data.
phoenix_restore_backup() {
  local backup="$1" install_dir="$2" failed="$3"
  if [ ! -e "$backup" ]; then
    echo "Backup folder missing: $backup" >&2
    return 1
  fi
  if [ -e "$failed" ]; then
    echo "Failed tree folder already exists: $failed" >&2
    return 1
  fi
  if [ -e "$install_dir" ]; then
    mv "$install_dir" "$failed"
  fi
  if ! mv "$backup" "$install_dir"; then
    if [ ! -e "$install_dir" ] && [ -e "$failed" ]; then
      mv "$failed" "$install_dir"
    fi
    return 1
  fi
  if [ -e "$failed/data" ]; then
    if [ -e "$install_dir/data" ]; then
      phoenix_remove_tree_safely "$install_dir/data"
    fi
    mv "$failed/data" "$install_dir/data"
  fi
  if [ -e "$failed" ]; then
    phoenix_remove_tree_safely "$failed"
  fi
}
