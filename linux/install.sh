#!/usr/bin/env bash
set -euo pipefail
LINUX_DIR="$(cd "$(dirname "$0")" && pwd)"
SOURCE="$(cd "$LINUX_DIR/.." && pwd)"
# shellcheck source=common.sh
. "$LINUX_DIR/common.sh"

if [ -z "${HOME:-}" ]; then
  echo 'HOME is not set, so the install folder cannot be resolved.' >&2
  exit 1
fi
ROOT="$HOME/PhoenixVision"
STAMP="$(date +%Y%m%d%H%M%S).$$"
STAGING="$HOME/PhoenixVision.staging.$STAMP"
BACKUP="$HOME/PhoenixVision.backup.$STAMP"
FAILED="$HOME/PhoenixVision.failed.$STAMP"
SWAPPED=0

cleanup_staging() {
  if [ -e "$STAGING" ] || [ -L "$STAGING" ]; then
    phoenix_remove_tree_safely "$STAGING" || true
  fi
}

rollback() {
  echo "Install failed. Restoring the previous install from $BACKUP" >&2
  if [ -f "$ROOT/linux/stop.sh" ] && [ ! -L "$ROOT/linux/stop.sh" ]; then
    bash "$ROOT/linux/stop.sh" >/dev/null 2>&1 || true
  fi
  phoenix_restore_backup "$BACKUP" "$ROOT" "$FAILED"
  echo 'Previous install restored. Your data folder was carried across both ways.' >&2
}

# Link guard. Installing over a linked folder would write the product
# into whatever tree the link points at.
if [ -L "$ROOT" ]; then
  echo "Refusing to install over a linked folder: $ROOT" >&2
  exit 1
fi

install_dependencies() {
  if [ "${PHOENIX_SKIP_DEPS:-0}" = '1' ]; then return 0; fi
  if ! python3 -c 'import PIL, Xlib, websockets' >/dev/null 2>&1; then
    python3 -m pip install --user --upgrade \
      pillow python-xlib websockets pyautogui playwright sounddevice
  fi
  python3 -c 'import PIL, Xlib, websockets; print("Phoenix Vision dependencies ready")'
}

if [ "$SOURCE" = "$ROOT" ]; then
  if ! MISSING="$(phoenix_install_ready "$ROOT")"; then
    echo "Installed tree is incomplete. Missing:" >&2
    printf '%s\n' "$MISSING" >&2
    exit 1
  fi
  install_dependencies
  chmod +x "$ROOT"/linux/*.sh 2>/dev/null || true
  echo 'Phoenix Vision is already installed in this folder. Tree verified complete.'
  echo "Start: $ROOT/linux/start.sh"
  exit 0
fi

# Dependencies settle before the live tree is touched, so a failed
# dependency step leaves the previous install exactly as it was.
install_dependencies

# Stage the whole product beside the install and verify the staged
# tree first. The swap then replaces the tree in one move, so files
# dropped by this version cannot linger as stale leftovers the way an
# in place copy left them. Tests, caches, proofs, build output and
# any existing data folder never travel into the staged tree.
cleanup_staging
mkdir -p "$STAGING"
tar -cf - -C "$SOURCE" \
  --exclude='./tests' \
  --exclude='./data' \
  --exclude='./dist' \
  --exclude='./.github' \
  --exclude='./.pytest_cache' \
  --exclude='*/__pycache__' \
  --exclude='./PROOF_*.json' \
  . | tar -xf - -C "$STAGING"
find "$STAGING" -type d -name '__pycache__' -prune -exec rm -rf {} + 2>/dev/null || true
# The shipped product contains no links. A link in the staged tree
# would point outside the install, so the install refuses it whole.
if [ -n "$(find "$STAGING" -type l -print -quit)" ]; then
  echo 'Staged install contains a link, so nothing was changed.' >&2
  find "$STAGING" -type l >&2
  cleanup_staging
  exit 1
fi
chmod +x "$STAGING"/linux/*.sh 2>/dev/null || true
if ! MISSING="$(phoenix_install_ready "$STAGING")"; then
  echo 'Staged install is incomplete, so nothing was changed. Missing:' >&2
  printf '%s\n' "$MISSING" >&2
  cleanup_staging
  exit 1
fi
echo 'Staged install verified complete.'

if [ -f "$ROOT/linux/stop.sh" ] && [ ! -L "$ROOT/linux/stop.sh" ]; then
  bash "$ROOT/linux/stop.sh" || true
fi
if ! phoenix_switch_staged_install "$STAGING" "$ROOT" "$BACKUP"; then
  cleanup_staging
  echo 'Install swap failed, so the previous install was left in place.' >&2
  exit 1
fi
SWAPPED=1
if [ -e "$BACKUP" ]; then
  echo "Previous install kept at $BACKUP"
fi
if ! MISSING="$(phoenix_install_ready "$ROOT")"; then
  echo 'Installed tree failed verification. Missing:' >&2
  printf '%s\n' "$MISSING" >&2
  if [ -e "$BACKUP" ]; then rollback; fi
  exit 1
fi

if [ "${PHOENIX_START:-0}" = '1' ]; then
  if ! bash "$ROOT/linux/start.sh" --no-browser; then
    echo 'Phoenix Vision installed but did not become healthy.' >&2
    if [ "$SWAPPED" -eq 1 ] && [ -e "$BACKUP" ]; then rollback; fi
    exit 1
  fi
  bash "$ROOT/linux/status.sh" || true
fi

echo "Phoenix Vision Linux installed at $ROOT"
echo "Start: $ROOT/linux/start.sh"
echo "Status: $ROOT/linux/status.sh"
echo "Stop: $ROOT/linux/stop.sh"
echo "Repair: $ROOT/linux/repair.sh"
echo "Uninstall: $ROOT/linux/uninstall.sh"
