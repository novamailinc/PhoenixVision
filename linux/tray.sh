#!/usr/bin/env bash
set -uo pipefail
LINUX_DIR="$(cd "$(dirname "$0")" && pwd)"
ROOT="$(cd "$LINUX_DIR/.." && pwd)"
# shellcheck source=common.sh
. "$LINUX_DIR/common.sh"
DATA="$(phoenix_data_dir)"
mkdir -p "$DATA"

# One tray only. A verified live tray pid that is not this process
# means the icon already exists.
EXISTING="$(phoenix_verified_pid tray.pid)"
if [ "$EXISTING" -gt 0 ] && [ "$EXISTING" -ne "$$" ]; then exit 0; fi
phoenix_save_pid tray.pid "$$" 'tray.sh'

# A real tray icon needs Gtk. Where Gtk or a display is missing, the
# fallback loop below keeps the same component health, tooltip text
# and state change notifications in a status file instead of
# pretending an icon exists.
if [ -n "${DISPLAY:-}" ] && python3 -c 'import gi; gi.require_version("Gtk", "3.0"); from gi.repository import Gtk' >/dev/null 2>&1; then
  exec python3 - "$LINUX_DIR/tray.sh" "$ROOT" "$DATA" <<'PYEOF'
import json
import os
import subprocess
import sys
import urllib.request

import gi
gi.require_version("Gtk", "3.0")
from gi.repository import GLib, Gtk

ROOT = sys.argv[2]
DATA = sys.argv[3]
LINUX_DIR = os.path.join(ROOT, "linux")


def limit_tooltip(text):
    clean = " ".join(str(text).split())
    if len(clean) <= 63:
        return clean
    return clean[:60].rstrip() + "..."


def token():
    try:
        with open(os.path.join(DATA, "token.txt"), encoding="ascii") as handle:
            return handle.read().strip()
    except OSError:
        return ""


def verified_pid(name, marker):
    try:
        with open(os.path.join(DATA, name), encoding="ascii") as handle:
            pid = int(handle.read().strip())
        with open("/proc/%d/cmdline" % pid, "rb") as handle:
            cmdline = handle.read().replace(b"\0", b" ").decode("utf-8", "replace")
        if marker not in cmdline:
            return 0
        identity_path = os.path.join(DATA, name + ".identity")
        if os.path.exists(identity_path):
            record = {}
            with open(identity_path, encoding="ascii") as handle:
                for line in handle:
                    if "=" in line:
                        key, value = line.rstrip("\n").split("=", 1)
                        record[key] = value
            if int(record.get("pid", "0")) != pid:
                return 0
            with open("/proc/%d/stat" % pid, encoding="ascii") as handle:
                rest = handle.read().rsplit(") ", 1)[1].split()
            if record.get("starttime") and record["starttime"] != rest[19]:
                return 0
        return pid
    except (OSError, ValueError, IndexError):
        return 0


def http_ok(url):
    try:
        with urllib.request.urlopen(url, timeout=2) as response:
            return response.status == 200
    except Exception:
        return False


def engine_tray():
    request = urllib.request.Request(
        "http://127.0.0.1:8765/controller/tray",
        headers={"Authorization": "Bearer " + token()},
    )
    try:
        with urllib.request.urlopen(request, timeout=2) as response:
            payload = json.loads(response.read().decode("utf-8"))
        return payload.get("tray", {})
    except Exception:
        return {}


def post(path, body):
    request = urllib.request.Request(
        "http://127.0.0.1:8765" + path,
        data=json.dumps(body).encode("utf-8"),
        headers={
            "Authorization": "Bearer " + token(),
            "Content-Type": "application/json",
        },
        method="POST",
    )
    with urllib.request.urlopen(request, timeout=15) as response:
        return json.loads(response.read().decode("utf-8") or "{}")


def run_script(name, *args):
    subprocess.Popen(
        ["bash", os.path.join(LINUX_DIR, name)] + list(args),
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )


icon = Gtk.StatusIcon()
icon.set_from_icon_name("applications-system")
icon.set_title("Phoenix Vision")
icon.set_tooltip_text(limit_tooltip("Phoenix Vision starting"))
icon.set_visible(True)

menu = Gtk.Menu()
status_item = Gtk.MenuItem(label="Status unknown")
status_item.set_sensitive(False)
menu.append(status_item)
items = {}
for label in (
    "Open Phoenix Vision",
    "Give full access",
    "Emergency stop",
    "Check for updates",
    "Start Phoenix Vision",
    "Stop Phoenix Vision",
    "Open Phoenix Vision folder",
    "Quit Phoenix Vision",
):
    item = Gtk.MenuItem(label=label)
    menu.append(item)
    items[label] = item
menu.show_all()


def notify(text):
    if subprocess.call(["which", "notify-send"], stdout=subprocess.DEVNULL,
                       stderr=subprocess.DEVNULL) == 0:
        subprocess.Popen(["notify-send", "Phoenix Vision", text])


def on_open(_item):
    if http_ok("http://127.0.0.1:8766/"):
        subprocess.Popen(["xdg-open", "http://127.0.0.1:8766"])
    else:
        notify("Phoenix Vision console is not running. Choose Start Phoenix Vision.")


def on_full_access(_item):
    try:
        post("/arm", {"minutes": 120, "scope": "full",
                      "full_takeover": True, "reason": "Tray full access"})
        notify("Phoenix Vision armed with full access.")
    except Exception:
        notify("Phoenix Vision could not arm. Open Phoenix Vision and try again.")


def on_emergency(_item):
    try:
        post("/controller/interrupt",
             {"reason": "Tray emergency stop", "disarm": True})
    except Exception:
        try:
            post("/disarm", {"reason": "Tray emergency stop"})
        except Exception:
            pass
    notify("Phoenix Vision stopped and disarmed.")


def on_update(_item):
    try:
        result = post("/controller/update_check", {})
        if result.get("update_available"):
            notify("Phoenix Vision %s is available. Installing needs your consent."
                   % result.get("latest"))
        elif result.get("ok"):
            notify("Phoenix Vision %s is current." % result.get("current"))
        else:
            notify("Phoenix Vision could not check for updates right now.")
    except Exception:
        notify("Phoenix Vision could not check for updates right now.")


def on_quit(_item):
    # Quit means the whole product quits, not just the icon. The stop
    # script spares this tray pid and this process exits itself.
    run_script("stop.sh", "--except-pid", str(os.getpid()))
    icon.set_visible(False)
    Gtk.main_quit()


items["Open Phoenix Vision"].connect("activate", on_open)
items["Give full access"].connect("activate", on_full_access)
items["Emergency stop"].connect("activate", on_emergency)
items["Check for updates"].connect("activate", on_update)
items["Start Phoenix Vision"].connect(
    "activate", lambda _item: run_script("start.sh"))
# Stop ends the app and watchdog but keeps this tray alive, so Start
# stays one click away. Quit above ends everything.
items["Stop Phoenix Vision"].connect(
    "activate", lambda _item: run_script("stop.sh", "--keep-tray"))
items["Open Phoenix Vision folder"].connect(
    "activate", lambda _item: subprocess.Popen(["xdg-open", ROOT]))
items["Quit Phoenix Vision"].connect("activate", on_quit)
icon.connect("activate", on_open)
icon.connect("popup-menu",
             lambda _icon, button, time: menu.popup(None, None, None, None, button, time))

last_signature = [""]


def refresh():
    tray = engine_tray()
    engine_state = str(tray.get("state", ""))
    engine_ok = bool(engine_state)
    console_ok = http_ok("http://127.0.0.1:8766/")
    watchdog_ok = verified_pid("watchdog.pid", "watchdog.sh") > 0
    parts = [
        "engine " + engine_state if engine_ok else "engine down",
        "console ok" if console_ok else "console down",
        "watchdog ok" if watchdog_ok else "watchdog down",
    ]
    text = "Phoenix Vision " + ", ".join(parts) + "."
    if engine_ok and console_ok and watchdog_ok and tray.get("tooltip"):
        text = str(tray["tooltip"])
    status_item.set_label(text)
    icon.set_tooltip_text(limit_tooltip(text))
    items["Open Phoenix Vision"].set_sensitive(console_ok)
    items["Give full access"].set_sensitive(engine_ok)
    items["Emergency stop"].set_sensitive(engine_ok)
    items["Check for updates"].set_sensitive(engine_ok)
    items["Start Phoenix Vision"].set_sensitive(
        not (engine_ok and console_ok and watchdog_ok))
    items["Stop Phoenix Vision"].set_sensitive(
        engine_ok or console_ok or watchdog_ok)
    signature = "%s|%s|%s" % (engine_state, console_ok, watchdog_ok)
    if last_signature[0] and signature != last_signature[0]:
        notify(text)
    last_signature[0] = signature
    return True


refresh()
GLib.timeout_add(2000, refresh)
Gtk.main()
if verified_pid("tray.pid", "tray.sh") == os.getpid():
    for suffix in ("tray.pid", "tray.pid.identity"):
        try:
            os.remove(os.path.join(DATA, suffix))
        except OSError:
            pass
PYEOF
fi

echo 'Phoenix Vision tray toolkit unavailable, so tray status runs in status file mode.' >> "$DATA/tray.log"
cleanup() {
  if [ "$(phoenix_verified_pid tray.pid)" -eq "$$" ]; then
    phoenix_remove_pid_files tray.pid
  fi
}
trap cleanup EXIT
trap 'exit 0' TERM INT

LAST_SIGNATURE=''
while true; do
  phoenix_component_health
  PARTS=''
  if [ "$PHOENIX_OK_ENGINE" -eq 1 ]; then PARTS='engine ok'; else PARTS='engine down'; fi
  if [ "$PHOENIX_OK_CONSOLE" -eq 1 ]; then PARTS="$PARTS, console ok"; else PARTS="$PARTS, console down"; fi
  if [ "$PHOENIX_OK_WATCHDOG" -eq 1 ]; then PARTS="$PARTS, watchdog ok"; else PARTS="$PARTS, watchdog down"; fi
  TEXT="Phoenix Vision $PARTS."
  {
    phoenix_limit_tooltip "$TEXT"
    printf '%s\n' "$TEXT"
  } > "$DATA/tray.status"
  SIGNATURE="$PHOENIX_OK_ENGINE|$PHOENIX_OK_CONSOLE|$PHOENIX_OK_WATCHDOG"
  if [ -n "$LAST_SIGNATURE" ] && [ "$SIGNATURE" != "$LAST_SIGNATURE" ]; then
    if command -v notify-send >/dev/null 2>&1; then
      notify-send 'Phoenix Vision' "$TEXT" >/dev/null 2>&1 || true
    fi
  fi
  LAST_SIGNATURE="$SIGNATURE"
  sleep 2
done
