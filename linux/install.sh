#!/usr/bin/env bash
set -euo pipefail
ROOT="$HOME/PhoenixVision"
mkdir -p "$ROOT"
cp -R "$(dirname "$0")/../." "$ROOT/"
python3 -m pip install --user --upgrade pyautogui pillow playwright websockets || true
echo "Phoenix Vision Linux installed at $ROOT"
echo "Start: PHOENIX_NO_BROWSER=1 python3 $ROOT/phoenix_vision_app.py"
