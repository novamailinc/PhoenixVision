"""Real application compatibility proof on a private Xvfb display.

Drives real windows only through the Phoenix X11 backend: click, type,
key and capture. LibreOffice Writer is the third party application.
A Tk editor with a real file dialog and a Tk image viewer cover the
dialog and image paths because this Linux box has no GUI terminal,
no GUI text editor besides LibreOffice and no image viewer installed.
Those absences are recorded, never simulated as the missing apps.
Writes PROOF_REAL_APPS.json beside the software root.
"""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import zipfile

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.join(ROOT, "engine"))
USER_SITE = os.path.expanduser("~/.local/lib/python3.12/site-packages")
if os.path.isdir(USER_SITE) and USER_SITE not in sys.path:
    sys.path.insert(0, USER_SITE)

TK_APP = r'''
import json, os, sys
import tkinter as tk
from tkinter import filedialog
mode, work = sys.argv[1], sys.argv[2]
root = tk.Tk()
if mode == "editor":
    root.title("Phoenix Tk Editor Proof")
    root.geometry("900x600+100+80")
    text = tk.Text(root, font=("Sans", 14))
    text.place(x=20, y=80, width=860, height=480)
    def state(extra):
        data = {"content": text.get("1.0", "end").strip()}
        data.update(extra)
        with open(os.path.join(work, "editor_state.json"), "w") as fh:
            json.dump(data, fh)
    def open_file():
        path = filedialog.askopenfilename(
            title="Open", initialdir=work,
            filetypes=[("Text files", "*.txt"), ("All files", "*.*")])
        if path:
            with open(path) as fh:
                text.delete("1.0", "end")
                text.insert("1.0", fh.read())
            state({"opened": path})
    def save_file():
        path = os.path.join(work, "editor_saved.txt")
        with open(path, "w") as fh:
            fh.write(text.get("1.0", "end"))
        state({"saved": path})
    tk.Button(root, text="Open", command=open_file).place(
        x=20, y=20, width=140, height=40)
    tk.Button(root, text="Save", command=save_file).place(
        x=180, y=20, width=140, height=40)
    state({"ready": True})
else:
    root.title("Phoenix Tk Image Proof")
    root.geometry("900x650+100+80")
    image = tk.PhotoImage(file=os.path.join(work, "proof_image.png"))
    small = image.subsample(2, 2)
    label = tk.Label(root, image=small)
    label.place(x=20, y=80)
    label.image = small
    zoomed = {"on": False}
    def toggle():
        zoomed["on"] = not zoomed["on"]
        shown = image if zoomed["on"] else small
        label.configure(image=shown)
        label.image = shown
        with open(os.path.join(work, "image_state.json"), "w") as fh:
            json.dump({"zoomed": zoomed["on"],
                       "width": shown.width(),
                       "height": shown.height()}, fh)
    tk.Button(root, text="Zoom", command=toggle).place(
        x=20, y=20, width=140, height=40)
    with open(os.path.join(work, "image_state.json"), "w") as fh:
        json.dump({"zoomed": False, "width": small.width(),
                   "height": small.height()}, fh)
root.mainloop()
'''


def start_display():
    for number in range(93, 100):
        if os.path.exists("/tmp/.X11-unix/X%d" % number):
            continue
        proc = subprocess.Popen(
            ["Xvfb", ":%d" % number, "-screen", "0", "1920x1080x24"],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        time.sleep(1.0)
        if proc.poll() is None:
            os.environ["DISPLAY"] = ":%d" % number
            return ":%d" % number, proc
    raise RuntimeError("no free Xvfb display")


def wait_window(backend, needle, timeout):
    deadline = time.time() + timeout
    seen = []
    while time.time() < deadline:
        seen = backend.windows()
        for win in seen:
            if needle.lower() in win["title"].lower() and win["width"] > 200:
                return win, seen
        time.sleep(0.4)
    return None, seen


def diff_fraction(backend, before, region):
    _, after = backend.screenshot_region_rgba(*region)
    step = 64
    pairs = list(zip(before[::step], after[::step]))
    if not pairs:
        return 0.0
    changed = sum(1 for a, b in pairs if abs(a - b) > 12)
    return round(changed / len(pairs), 4)


def read_json(path):
    try:
        with open(path) as fh:
            return json.load(fh)
    except Exception:
        return {}


def main():
    display, xvfb = start_display()
    from phoenixx11 import X11Backend
    backend = X11Backend(display)
    backend.configure({"action_speed": "fastest", "mouse_speed": 3,
                       "typing_speed": 3})
    work = tempfile.mkdtemp(prefix="phoenix_real_apps_")
    env = dict(os.environ, DISPLAY=display)
    proof = {
        "version": "4.7.0",
        "display": display,
        "backend": backend.name,
        "extensions": backend.extensions,
        "screen": {"width": 1920, "height": 1080},
        "apps": {},
        "absent_on_this_box": {},
        "honest_limits": [
            "No GUI terminal emulator is installed on this Linux box, "
            "so terminal interaction is unproven here",
            "No GUI text editor besides LibreOffice and no image "
            "viewer are installed, so the Tk editor and Tk image "
            "viewer are reference applications, not third party apps",
            "Microphone and the Windows PC remain hardware gates",
        ],
    }
    for label, names in (
            ("terminal", ["xterm", "gnome-terminal", "konsole",
                          "alacritty", "kitty", "foot", "wezterm"]),
            ("gui_editor", ["gedit", "mousepad", "xed", "kate",
                            "featherpad", "gnome-text-editor"]),
            ("image_viewer", ["eog", "ristretto", "mirage", "feh",
                              "gimp", "shotwell", "gwenview"])):
        proof["absent_on_this_box"][label] = {
            "checked": names,
            "found": [n for n in names if shutil.which(n)],
        }
    procs = []
    try:
        app_path = os.path.join(work, "tk_app.py")
        with open(app_path, "w") as fh:
            fh.write(TK_APP)
        with open(os.path.join(work, "target.txt"), "w") as fh:
            fh.write("Phoenix file dialog opened this real file.")

        # Tk editor plus real file dialog.
        record = {"opened": False, "dialog_seen": False,
                  "file_loaded": False, "typed_and_saved": False}
        proc = subprocess.Popen([sys.executable, app_path, "editor", work],
                                env=env, stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL)
        procs.append(proc)
        win, _ = wait_window(backend, "Phoenix Tk Editor Proof", 20)
        record["opened"] = bool(win)
        record["window"] = win
        if win:
            backend.focus_window("Phoenix Tk Editor Proof")
            time.sleep(0.5)
            backend.click(190, 120, "left", 1)
            dialog, seen = wait_window(backend, "Open", 15)
            record["dialog_seen"] = bool(dialog)
            record["dialog_window"] = dialog
            record["windows_at_dialog"] = [w["title"] for w in seen]
            if dialog:
                time.sleep(0.5)
                backend.type_text("target.txt")
                time.sleep(0.3)
                backend.press_key("enter")
                time.sleep(1.0)
                state = read_json(os.path.join(work, "editor_state.json"))
                record["state_after_open"] = state
                record["file_loaded"] = (
                    "real file" in state.get("content", ""))
            region = (120, 160, 860, 480)
            _, before = backend.screenshot_region_rgba(*region)
            backend.click(300, 220, "left", 1)
            backend.press_key("ctrl+end")
            backend.type_text(" Phoenix typed this line.")
            time.sleep(0.5)
            record["screenshot_diff_fraction"] = diff_fraction(
                backend, before, region)
            backend.click(350, 120, "left", 1)
            time.sleep(0.8)
            saved_path = os.path.join(work, "editor_saved.txt")
            saved = ""
            if os.path.exists(saved_path):
                with open(saved_path) as fh:
                    saved = fh.read()
            record["saved_content"] = saved.strip()
            record["typed_and_saved"] = (
                "Phoenix typed this line." in saved)
        record["passed"] = all(record[key] for key in
                               ("opened", "dialog_seen", "file_loaded",
                                "typed_and_saved"))
        proof["apps"]["tk_editor_file_dialog"] = record
        proc.terminate()

        # Tk image viewer.
        from PIL import Image, ImageDraw
        image = Image.new("RGB", (800, 500), (20, 40, 90))
        draw = ImageDraw.Draw(image)
        draw.rectangle([80, 80, 720, 420], fill=(240, 180, 40))
        draw.ellipse([300, 150, 500, 350], fill=(200, 40, 60))
        image.save(os.path.join(work, "proof_image.png"))
        record = {"opened": False, "zoom_toggled": False}
        proc = subprocess.Popen([sys.executable, app_path, "image", work],
                                env=env, stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL)
        procs.append(proc)
        win, _ = wait_window(backend, "Phoenix Tk Image Proof", 20)
        record["opened"] = bool(win)
        record["window"] = win
        if win:
            backend.focus_window("Phoenix Tk Image Proof")
            time.sleep(0.5)
            region = (120, 160, 820, 520)
            _, before = backend.screenshot_region_rgba(*region)
            backend.click(190, 120, "left", 1)
            time.sleep(0.8)
            state = read_json(os.path.join(work, "image_state.json"))
            record["state_after_zoom"] = state
            record["screenshot_diff_fraction"] = diff_fraction(
                backend, before, region)
            record["zoom_toggled"] = bool(state.get("zoomed")) and (
                state.get("width") == 800)
        record["passed"] = bool(record["opened"] and
                                record["zoom_toggled"])
        proof["apps"]["tk_image_viewer"] = record
        proc.terminate()

        # LibreOffice Writer with a fresh proper profile.
        record = {"binary": shutil.which("soffice"),
                  "opened": False, "typed": False, "saved": False,
                  "saved_text_verified": False}
        if record["binary"]:
            profile = os.path.join(work, "lo_profile")
            home = os.path.join(work, "lo_home")
            os.makedirs(home, exist_ok=True)
            lo_env = dict(env, HOME=home)
            started = time.time()
            log_path = os.path.join(work, "libreoffice.log")
            log_fh = open(log_path, "wb")
            proc = subprocess.Popen(
                ["soffice", "-env:UserInstallation=file://" + profile,
                 "--nologo", "--norestore", "--writer"],
                env=lo_env, stdout=log_fh, stderr=log_fh)
            procs.append(proc)
            win, seen = wait_window(backend, "Writer", 45)
            if not win:
                win, seen = wait_window(backend, "LibreOffice", 10)
            record["open_seconds"] = round(time.time() - started, 2)
            record["opened"] = bool(win)
            record["window"] = win
            record["windows_seen"] = [w["title"] for w in seen]
            if win:
                time.sleep(2.0)
                try:
                    backend.focus_window(win["title"][:24])
                except Exception as exc:
                    record["focus_error"] = str(exc)
                cx = win["x"] + win["width"] // 2
                cy = win["y"] + min(win["height"] - 80,
                                    int(win["height"] * 0.45))
                region = (max(0, win["x"]), max(0, win["y"]),
                          min(1600, win["width"]), min(900, win["height"]))
                _, before = backend.screenshot_region_rgba(*region)
                backend.click(cx, cy, "left", 1)
                time.sleep(0.5)
                backend.type_text(
                    "Phoenix Vision typed this in LibreOffice Writer.")
                time.sleep(1.0)
                record["screenshot_diff_fraction"] = diff_fraction(
                    backend, before, region)
                record["typed"] = record["screenshot_diff_fraction"] > 0
                out_path = os.path.join(work, "phoenix_writer_proof.odt")
                backend.press_key("ctrl+s")
                dialog, seen = wait_window(backend, "Save", 20)
                record["save_dialog_seen"] = bool(dialog)
                record["windows_at_save"] = [w["title"] for w in seen]
                if dialog:
                    time.sleep(0.8)
                    backend.type_text(out_path)
                    time.sleep(0.4)
                    backend.press_key("enter")
                    time.sleep(2.0)
                    keep, _ = wait_window(backend, "Keep", 4)
                    record["format_dialog_seen"] = bool(keep)
                    if keep:
                        backend.press_key("enter")
                        time.sleep(1.5)
                record["saved"] = os.path.exists(out_path)
                if record["saved"]:
                    record["saved_bytes"] = os.path.getsize(out_path)
                    try:
                        with zipfile.ZipFile(out_path) as archive:
                            content = archive.read(
                                "content.xml").decode("utf-8", "replace")
                        record["saved_text_verified"] = (
                            "Phoenix Vision typed this" in content)
                    except Exception as exc:
                        record["saved_read_error"] = str(exc)
            if not win:
                record["failure"] = (
                    "LibreOffice process ran for the full timeout "
                    "but mapped no window on the X display")
                dpkg = subprocess.run(
                    ["dpkg", "-l"], capture_output=True, text=True)
                record["installed_packages"] = [
                    line.split()[1] for line in dpkg.stdout.splitlines()
                    if "libreoffice" in line and line.startswith("ii")]
                record["gui_variant"] = (
                    "nogui" if any("nogui" in name for name in
                                   record["installed_packages"])
                    else "gui")
                try:
                    log_fh.close()
                    with open(log_path, errors="replace") as fh:
                        record["log_tail"] = fh.read()[-500:]
                except Exception:
                    record["log_tail"] = ""
                proc.terminate()
                time.sleep(1.0)
                subprocess.run(["pkill", "-f", "[s]office.bin"],
                               stdout=subprocess.DEVNULL,
                               stderr=subprocess.DEVNULL)
                time.sleep(1.0)
                sample = os.path.join(work, "headless_sample.txt")
                with open(sample, "w") as fh:
                    fh.write("Phoenix headless sample.\n")
                started = time.time()
                convert = subprocess.run(
                    ["soffice",
                     "-env:UserInstallation=file://" + profile,
                     "--headless", "--convert-to", "pdf",
                     "--outdir", work, sample],
                    env=lo_env, capture_output=True, text=True,
                    timeout=90)
                record["headless_convert"] = {
                    "returncode": convert.returncode,
                    "seconds": round(time.time() - started, 2),
                    "pdf_bytes": (os.path.getsize(os.path.join(
                        work, "headless_sample.pdf"))
                        if os.path.exists(os.path.join(
                            work, "headless_sample.pdf")) else 0),
                    "note": "Headless conversion proves the document "
                            "engine only. It is not GUI interaction "
                            "and does not count as opened or typed.",
                }
            record["passed"] = all(record[key] for key in
                                   ("opened", "typed", "saved",
                                    "saved_text_verified"))
        else:
            record["passed"] = False
            record["failure"] = "soffice not installed"
        proof["apps"]["libreoffice_writer"] = record
    finally:
        for proc in procs:
            try:
                proc.terminate()
            except Exception:
                pass
        time.sleep(1.0)
        for proc in procs:
            try:
                proc.kill()
            except Exception:
                pass
        subprocess.run(["pkill", "-f", "soffice.bin"],
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        xvfb.terminate()
    proof["passed"] = all(app.get("passed")
                          for app in proof["apps"].values())
    out = os.path.join(ROOT, "PROOF_REAL_APPS.json")
    with open(out, "w") as fh:
        json.dump(proof, fh, indent=2)
    print(json.dumps({name: app.get("passed")
                      for name, app in proof["apps"].items()}, indent=2))
    print("passed", proof["passed"], "proof", out)
    return 0 if proof["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
