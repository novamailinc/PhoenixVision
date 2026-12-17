#!/usr/bin/env bash
set -euo pipefail
SOURCE="$(cd "$(dirname "$0")/.." && pwd)"
ROOT="$HOME/PhoenixVision"
mkdir -p "$ROOT"
# Copy the shipped product only. Tests, caches, proofs, build output
# and any existing data folder never travel into an install.
tar -cf - -C "$SOURCE" \
  --exclude='./tests' \
  --exclude='./data' \
  --exclude='./dist' \
  --exclude='./.github' \
  --exclude='./.pytest_cache' \
  --exclude='*/__pycache__' \
  --exclude='./PROOF_*.json' \
  . | tar -xf - -C "$ROOT"
find "$ROOT" -type d -name '__pycache__' -prune -exec rm -rf {} + 2>/dev/null || true
if [ "${PHOENIX_SKIP_DEPS:-0}" != "1" ]; then
  if ! python3 -c "import PIL, Xlib, websockets" >/dev/null 2>&1; then
    python3 -m pip install --user --upgrade \
      pillow python-xlib websockets pyautogui playwright sounddevice
  fi
  python3 -c "import PIL, Xlib, websockets; print('Phoenix Vision dependencies ready')"
fi
chmod +x "$ROOT/linux/start.sh" "$ROOT/linux/uninstall.sh" 2>/dev/null || true
echo "Phoenix Vision Linux installed at $ROOT"
echo "Start: $ROOT/linux/start.sh"
echo "Uninstall: $ROOT/linux/uninstall.sh"
