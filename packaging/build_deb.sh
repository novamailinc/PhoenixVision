#!/usr/bin/env bash
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
VERSION="$(python3 -c "import json;print(json.load(open('$ROOT/version.json'))['version'])")"
ENGINE_VERSION="$(python3 -c "import re,pathlib;print(re.search(r'^VERSION = \"([^\"]+)\"',pathlib.Path('$ROOT/engine/phoenixvision.py').read_text(),re.M).group(1))")"
if [ "$VERSION" != "$ENGINE_VERSION" ]; then
  echo "Version mismatch: version.json is $VERSION but engine VERSION is $ENGINE_VERSION" >&2
  exit 1
fi
python3 - "$ROOT" "$VERSION" <<'PYEOF'
import pathlib
import re
import sys

root = pathlib.Path(sys.argv[1])
expected = sys.argv[2]
controller = re.search(
    r'^VERSION = "([^"]+)"',
    (root / "engine/phoenixcontroller.py").read_text(), re.M).group(1)
concurrent = re.findall(
    r'"version": "([0-9]+\.[0-9]+\.[0-9]+)"',
    (root / "engine/phoenixconcurrent.py").read_text())
smoke = re.search(
    r'--expected-version", default="([^"]+)"',
    (root / "packaging/smoke_installed.py").read_text())
smoke_version = smoke.group(1) if smoke else None
if controller != expected or not concurrent or any(
        value != expected for value in concurrent) \
        or smoke_version != expected:
    raise SystemExit(
        "Version mismatch: version.json is %s, controller is %s, "
        "concurrent is %r, smoke is %s"
        % (expected, controller, concurrent, smoke_version))
PYEOF
if [ -n "${PHOENIX_EXPECTED_VERSION:-}" ] && [ "$VERSION" != "$PHOENIX_EXPECTED_VERSION" ]; then
  echo "Version mismatch: expected $PHOENIX_EXPECTED_VERSION but source is $VERSION" >&2
  exit 1
fi
OUT="${1:-$ROOT/dist}"
STAGE="$(mktemp -d "$ROOT/.deb-stage.XXXXXX")"
trap 'rm -rf "$STAGE"' EXIT
APP="$STAGE/usr/lib/phoenix-vision"
mkdir -p "$APP" "$STAGE/DEBIAN" "$STAGE/usr/bin" \
  "$STAGE/usr/share/applications" \
  "$STAGE/usr/share/icons/hicolor/256x256/apps" \
  "$STAGE/usr/lib/systemd/user" "$OUT"
# Explicit product manifest. Sample sections, tests, proofs and
# build output never ship.
for item in phoenix_vision_app.py phoenix_console.py PhoenixVision.pyw \
    version.json README.md BENCHMARK.md CLOUDFLARE.md LICENSE \
    PC_INSTALL_KIT.md USER_GUIDE.md engine cloudflare linux windows; do
  cp -r "$ROOT/$item" "$APP/"
done
cp "$ROOT"/RELEASE_NOTES_*.md "$APP/" 2>/dev/null || true
find "$APP" -type d -name '__pycache__' -prune -exec rm -rf {} + 2>/dev/null || true
# Reuse an already downloaded vendor tree and browser when the
# caller names them. Rebuilding for a small change must not burn
# data downloading the same hundreds of megabytes again.
if [ -n "${PHOENIX_VENDOR_DIR:-}" ]; then
  test -d "$PHOENIX_VENDOR_DIR/playwright"
  cp -r "$PHOENIX_VENDOR_DIR" "$APP/vendor"
else
  python3 -m pip install --quiet --target "$APP/vendor" \
    'pillow>=10' 'numpy>=1.26,<2.3' websockets sounddevice python-xlib pyautogui playwright
fi
find "$APP/vendor" -type d -name '__pycache__' -prune -exec rm -rf {} + 2>/dev/null || true
mkdir -p "$APP/browsers"
if [ -n "${PHOENIX_BROWSERS_DIR:-}" ]; then
  test -n "$(find "$PHOENIX_BROWSERS_DIR" -maxdepth 2 -name 'chrome*' -o -maxdepth 2 -name 'headless_shell' | head -1)"
  cp -r "$PHOENIX_BROWSERS_DIR"/. "$APP/browsers"/
else
  PYTHONPATH="$APP/vendor" PLAYWRIGHT_BROWSERS_PATH="$APP/browsers" \
    python3 -m playwright install chromium
fi
cat > "$STAGE/usr/bin/phoenix-vision" <<'EOF'
#!/bin/sh
export PLAYWRIGHT_BROWSERS_PATH=/usr/lib/phoenix-vision/browsers
exec python3 /usr/lib/phoenix-vision/phoenix_vision_app.py "$@"
EOF
chmod 755 "$STAGE/usr/bin/phoenix-vision"
cat > "$STAGE/usr/bin/phoenix-session" <<'EOF'
#!/bin/sh
exec python3 /usr/lib/phoenix-vision/engine/phoenixsession.py "$@"
EOF
chmod 755 "$STAGE/usr/bin/phoenix-session"
cp "$ROOT/packaging/phoenix-vision.png" \
  "$STAGE/usr/share/icons/hicolor/256x256/apps/phoenix-vision.png"
cat > "$STAGE/usr/share/applications/phoenix-vision.desktop" <<'EOF'
[Desktop Entry]
Type=Application
Name=Phoenix Vision
Comment=Entire computer. Live sight. Live voice.
Exec=phoenix-vision
Icon=phoenix-vision
Terminal=false
Categories=Utility;Accessibility;
StartupNotify=true
EOF
cat > "$STAGE/usr/lib/systemd/user/phoenix-vision.service" <<'EOF'
[Unit]
Description=Phoenix Vision
After=graphical-session.target

[Service]
Type=simple
ExecStart=/usr/bin/phoenix-vision
Restart=on-failure
RestartSec=3
Environment=PHOENIX_NO_BROWSER=1

[Install]
WantedBy=default.target
EOF
cat > "$STAGE/DEBIAN/control" <<EOF
Package: phoenix-vision
Version: $VERSION
Section: utils
Priority: optional
Architecture: amd64
Depends: python3 (>= 3.10), libportaudio2, libx11-6, libxtst6, libxext6, libxdamage1, libxfixes3, libnss3, libnspr4, libdbus-1-3, libatk1.0-0t64 | libatk1.0-0, libatk-bridge2.0-0t64 | libatk-bridge2.0-0, libcups2t64 | libcups2, libxkbcommon0, libasound2t64 | libasound2, libgbm1, libpango-1.0-0, libcairo2
Maintainer: Phoenix Vision
Description: Phoenix Vision computer use system
 Live desktop sight, live voice, virtual cursor, mouse and keyboard
 control, browser control and gated relay. Starts disarmed.
EOF
cat > "$STAGE/DEBIAN/postinst" <<'EOF'
#!/bin/sh
set -e
chmod 755 /usr/bin/phoenix-vision
if command -v update-desktop-database >/dev/null 2>&1; then
  update-desktop-database -q /usr/share/applications || true
fi
echo "Phoenix Vision installed. Start with phoenix-vision or the desktop icon."
echo "It starts disarmed. Pairing can be completed after launch."
EOF
chmod 755 "$STAGE/DEBIAN/postinst"
chmod 755 "$STAGE" "$STAGE/DEBIAN"
# Fresh release output only. A stale DEB from an older version in
# the output folder must never ride along into an artifact or a
# release beside the new one.
rm -f "$OUT"/phoenix-vision_*_amd64.deb
DEB="$OUT/phoenix-vision_${VERSION}_amd64.deb"
dpkg-deb --build --root-owner-group "$STAGE" "$DEB"
ls -lh "$DEB"
sha256sum "$DEB"
