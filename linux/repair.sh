#!/usr/bin/env bash
set -uo pipefail
LINUX_DIR="$(cd "$(dirname "$0")" && pwd)"
# shellcheck source=common.sh
. "$LINUX_DIR/common.sh"

NO_START=0
case "${1:-}" in
  '') ;;
  --no-start) NO_START=1 ;;
  *)
    echo "Unknown repair option: $1" >&2
    echo 'Options: --no-start' >&2
    exit 2
    ;;
esac

if [ "${PHOENIX_SKIP_DEPS:-0}" != '1' ]; then
  if ! python3 -c 'import PIL, Xlib, websockets' >/dev/null 2>&1; then
    echo 'Installing Phoenix Vision dependencies automatically.'
    python3 -m pip install --user --upgrade \
      pillow python-xlib websockets pyautogui playwright sounddevice || {
      echo 'Dependency installation did not complete.' >&2
      exit 1
    }
  fi
  python3 -c 'import PIL, Xlib, websockets; print("Phoenix Vision dependencies ready")' || {
    echo 'Dependency installation did not complete.' >&2
    exit 1
  }
fi

if [ "$NO_START" -eq 1 ]; then
  echo 'Phoenix Vision dependencies repaired. Start was skipped by request.'
  exit 0
fi

# Start repairs each missing component on its own, so repair covers a
# dead console, tray or watchdog even while the engine stays healthy.
bash "$LINUX_DIR/start.sh" --no-browser || exit 1
phoenix_component_health
FAILED=''
check() {
  if [ "$2" -eq 1 ]; then
    echo "$1 ok."
  else
    echo "$1 still down."
    FAILED="$FAILED $1"
  fi
}
check engine "$PHOENIX_OK_ENGINE"
check console "$PHOENIX_OK_CONSOLE"
check tray "$PHOENIX_OK_TRAY"
check watchdog "$PHOENIX_OK_WATCHDOG"
if [ -n "$FAILED" ]; then
  echo "Phoenix Vision repair finished with components still down:$FAILED." >&2
  exit 1
fi
echo 'Phoenix Vision repaired. Every component is healthy.'
