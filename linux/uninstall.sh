#!/usr/bin/env bash
set -euo pipefail
ROOT="$HOME/PhoenixVision"
if [ "$ROOT" != "$HOME/PhoenixVision" ] || [ -z "$HOME" ]; then
  echo "Refusing to uninstall from an unexpected path: $ROOT" >&2
  exit 1
fi
if [ ! -d "$ROOT" ]; then
  echo "Phoenix Vision is not installed at $ROOT"
  exit 0
fi
if [ "${PHOENIX_REMOVE_DATA:-0}" = "1" ]; then
  rm -rf "$ROOT"
  echo "Phoenix Vision removed completely from $ROOT"
else
  find "$ROOT" -mindepth 1 -maxdepth 1 ! -name 'data' -exec rm -rf {} +
  echo "Phoenix Vision program files removed from $ROOT"
  echo "Your data stays in $ROOT/data. Set PHOENIX_REMOVE_DATA=1 to remove it too."
fi
