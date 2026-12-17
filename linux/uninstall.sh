#!/usr/bin/env bash
set -uo pipefail

if [ -z "${HOME:-}" ]; then
  echo 'HOME is not set, so the uninstall folder cannot be resolved.' >&2
  exit 1
fi
ROOT="$HOME/PhoenixVision"
if [ "$(basename "$ROOT")" != 'PhoenixVision' ]; then
  echo "Refusing to uninstall from an unexpected path: $ROOT" >&2
  exit 1
fi
# Link guard. If the install folder itself is a symlink, recursive
# removal would delete the target tree somewhere else on disk. Refuse
# before running or deleting anything inside it.
if [ -L "$ROOT" ]; then
  echo "Refusing to uninstall through a linked folder: $ROOT" >&2
  echo 'Remove the link itself by hand if that is what you want.' >&2
  exit 1
fi
if [ ! -d "$ROOT" ]; then
  echo "Phoenix Vision is not installed at $ROOT"
  exit 0
fi
for script in common.sh stop.sh; do
  if [ -L "$ROOT/linux/$script" ]; then
    echo "Refusing to run a linked script during uninstall: $ROOT/linux/$script" >&2
    exit 1
  fi
done

# Stop first, through the installed stop script, and wait until every
# identity verified component is gone so no running process holds
# files or recreates them mid removal.
if [ -f "$ROOT/linux/stop.sh" ] && [ -f "$ROOT/linux/common.sh" ]; then
  bash "$ROOT/linux/stop.sh" || true
  # shellcheck source=common.sh
  . "$ROOT/linux/common.sh"
  for name in watchdog.pid tray.pid app.pid phoenixvision.pid; do
    pid="$(phoenix_verified_pid "$name")"
    if [ "$pid" -gt 0 ]; then
      echo "Phoenix Vision component from $name is still running as pid $pid, so removal stopped." >&2
      echo 'Stop Phoenix Vision and run uninstall again.' >&2
      exit 1
    fi
  done
fi

remove_child() {
  # A linked child is unlinked only. Its target outside the install
  # folder is never followed or deleted.
  if [ -L "$1" ]; then
    rm -f "$1"
  elif [ -e "$1" ]; then
    rm -rf "$1"
  fi
}

if [ "${PHOENIX_REMOVE_DATA:-0}" = '1' ]; then
  # Linux data normally lives under the XDG data home rather than the
  # install folder. Complete removal clears that folder too, after
  # the same link and shape guards.
  if command -v phoenix_data_dir >/dev/null 2>&1; then
    DATA_DIR="$(phoenix_data_dir)"
    case "$DATA_DIR" in
      */phoenix-vision/data)
        if [ -L "$DATA_DIR" ]; then
          rm -f "$DATA_DIR"
        elif [ -d "$DATA_DIR" ]; then
          rm -rf "$DATA_DIR"
        fi
        ;;
      "$ROOT/data") ;;
      *)
        if [ -n "${PHOENIX_HOME:-}" ] && [ "$DATA_DIR" = "$PHOENIX_HOME/data" ]; then
          if [ -L "$DATA_DIR" ]; then rm -f "$DATA_DIR"; elif [ -d "$DATA_DIR" ]; then rm -rf "$DATA_DIR"; fi
        else
          echo "Data folder left in place because its path was unexpected: $DATA_DIR" >&2
        fi
        ;;
    esac
  fi
  for child in "$ROOT"/* "$ROOT"/.[!.]*; do
    [ -e "$child" ] || [ -L "$child" ] || continue
    remove_child "$child"
  done
  rmdir "$ROOT" 2>/dev/null || true
  if [ -e "$ROOT" ]; then
    echo "Phoenix Vision files removed, but $ROOT could not be removed because it is not empty." >&2
    exit 1
  fi
  echo "Phoenix Vision removed completely from $ROOT"
else
  for child in "$ROOT"/* "$ROOT"/.[!.]*; do
    [ -e "$child" ] || [ -L "$child" ] || continue
    if [ "$(basename "$child")" = 'data' ]; then continue; fi
    remove_child "$child"
  done
  echo "Phoenix Vision program files removed from $ROOT"
  if [ -e "$ROOT/data" ] || [ -L "$ROOT/data" ]; then
    echo "Your data stays in $ROOT/data. Set PHOENIX_REMOVE_DATA=1 to remove it too."
  fi
fi
