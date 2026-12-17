"""Live Muse decision benchmark, 100 cycles in 10 observation sheets.

Muse is the reasoning agent. Each sheet is one real desktop state on
Xvfb with six application windows in a randomised layout: image
editor, browser shape, file list, text editor, terminal and a dialog.
Ten goals per sheet cover dialog handling, image tools with a loading
settle, save dialog or grid toggle, browser address edit and page
load with a loading settle, file selection, exact editor text, exact
terminal entry and a named tool button. Muse reads the sheet image,
writes one decision with coordinates per cycle, and the harness
pipelines every action of the sheet through submit_actions. Every
action returns its own transport verification, and exact widget state
is checked per cycle from the application event log and final texts.
Failed cycles get a correction sheet and a fresh Muse decision.
No deterministic stand in and no keyword planner choose any action.
Coordinates are never written into the observation files.
"""

import json
import os
import queue
import random
import statistics
import subprocess
import sys
import threading
import time

ENGINE = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "engine"))
ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, ENGINE)
OUT = os.environ.get("PV_LIVE100_OUT", "/tmp/pv_live100")
ROUNDS = int(os.environ.get("PV_LIVE100_ROUNDS", "10"))
os.makedirs(OUT, exist_ok=True)


def stats(values):
    clean = [float(v) for v in values if v is not None]
    if not clean:
        return {"count": 0}
    ordered = sorted(clean)
    return {
        "count": len(clean),
        "mean_ms": round(statistics.mean(clean), 3),
        "median_ms": round(statistics.median(clean), 3),
        "p95_ms": round(ordered[min(len(ordered) - 1,
                                     int(len(ordered) * 0.95))], 3),
        "max_ms": round(max(clean), 3),
    }


def ensure_display():
    if os.environ.get("DISPLAY"):
        return os.environ["DISPLAY"], None
    proc = subprocess.Popen(
        ["Xvfb", ":95", "-screen", "0", "1920x1080x24"],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    time.sleep(1.0)
    os.environ["DISPLAY"] = ":95"
    return ":95", proc


DISPLAY, XVFB = ensure_display()
import tkinter as tk  # noqa: E402
from phoenixvision import BridgeState  # noqa: E402
from phoenixx11 import X11Backend  # noqa: E402
from phoenixtransport import DirectTransportClient  # noqa: E402

WORDS = ["amber", "harbor", "velvet", "cobalt", "meadow",
         "quartz", "saffron", "tundra", "willow", "zephyr"]
FILES = ["photo.png", "notes.txt", "report.pdf", "song.wav",
         "budget.csv", "design.fig", "archive.zip"]
AFFIRM = ["Confirm", "Allow", "Continue", "Proceed", "Accept"]
TOOLS = ["Crop", "Rotate", "Export", "Flip"]

root = tk.Tk()
root.withdraw()
commands = queue.Queue()
state = {"events": [], "windows": [], "widgets": {}, "spec": None}


def event(name, value=""):
    state["events"].append(
        {"name": name, "value": value, "epoch": time.time()})


def make_window(title, cell, rng, shrink=False):
    cx, cy = cell
    if shrink:
        w = rng.randint(430, 500)
        h = rng.randint(250, 320)
        x = cx + rng.randint(20, max(21, 600 - w - 20))
        y = cy + rng.randint(40, max(41, 500 - h - 40))
    else:
        w = rng.randint(555, 600)
        h = rng.randint(455, 500)
        x = cx + rng.randint(0, 12)
        y = cy + rng.randint(0, 12)
    win = tk.Toplevel(root)
    win.title(title)
    win.geometry("%dx%d+%d+%d" % (w, h, x, y))
    state["windows"].append(win)
    return win, x, y, w, h


def apply_round(n):
    for win in state["windows"]:
        try:
            win.destroy()
        except Exception:
            pass
    state["windows"] = []
    state["widgets"] = {}
    state["events"] = []
    rng = random.Random(4700 + n * 131)
    cells = [(25, 25), (660, 25), (1295, 25),
             (25, 555), (660, 555), (1295, 555)]
    kinds = ["image", "browser", "files", "editor", "terminal", "dialog"]
    order = kinds[:]
    rng.shuffle(order)
    cell_of = {kind: cells[i] for i, kind in enumerate(order)}
    token = WORDS[(n - 1) % len(WORDS)]
    target_file = rng.choice(FILES)
    tool = rng.choice(TOOLS)
    affirm = rng.choice(AFFIRM)
    save_round = (n % 2 == 0)
    remove_ms = rng.randint(450, 1150)
    page_ms = rng.randint(450, 1150)
    spec = {
        "round": n, "token": token, "target_file": target_file,
        "tool": tool, "affirm": affirm, "save_round": save_round,
        "address": "phoenix%d.example" % n,
        "editor_text": "Phoenix round %d editor proof %s" % (n, token),
        "terminal_text": "echo phoenix round %d" % n,
        "remove_ms": remove_ms, "page_ms": page_ms,
    }
    state["spec"] = spec

    # Image editor window.
    win, ix, iy, iw, ih = make_window("Image editor", cell_of["image"], rng)
    status = tk.Label(win, text="Image open round %d" % n, font=("Sans", 15))
    status.pack(pady=6)
    canvas = tk.Canvas(win, width=500, height=190, bg="#dfe6ec")
    canvas.pack()
    canvas.create_rectangle(60, 30, 440, 165,
                            fill=rng.choice(["#87b5d6", "#a8d68f", "#d6c287"]),
                            outline="")
    canvas.create_oval(190, 40, 320, 155,
                       fill=rng.choice(["#d68787", "#8f7fd6", "#d68fb8"]),
                       outline="")
    canvas.create_text(250, 178, text="subject %s" % token,
                       font=("Sans", 12))

    def set_image(title, text):
        win.title(title)
        status.config(text=text)

    def do_select():
        event("subject_selected")
        set_image("Round %d subject selected" % n, "Subject selected")

    def do_remove():
        event("remove_started")
        set_image("Loading remove background", "Removing background")

        def done():
            event("transparent_layer")
            set_image("Round %d transparent layer" % n, "Transparent layer")
        win.after(remove_ms, done)

    def do_save():
        event("save_dialog_opened")
        dlg = tk.Toplevel(root)
        state["windows"].append(dlg)
        dlg.title("Save image round %d" % n)
        dlg.geometry("420x210+%d+%d" % (ix + 60, iy + 40))
        tk.Label(dlg, text="Save as PNG with transparency?",
                 font=("Sans", 14)).pack(pady=16)

        def confirm():
            event("saved_image")
            dlg.title("Round %d saved image" % n)
        tk.Button(dlg, text="Save", width=14, font=("Sans", 13),
                  command=confirm).pack(side="left", padx=30, pady=10)
        tk.Button(dlg, text="Cancel", width=14, font=("Sans", 13),
                  command=lambda: event("save_cancelled")).pack(
                      side="right", padx=30, pady=10)

    def tool_command(name):
        def run():
            if name == tool:
                event("tool_done", name)
                set_image("Round %d tool %s done" % (n, name),
                          "%s done" % name)
            else:
                event("wrong_tool", name)
                set_image("Round %d tool %s done" % (n, name),
                          "%s done" % name)
        return run

    buttons = [("Select subject", do_select),
               ("Remove background", do_remove),
               ("Save image", do_save)]
    buttons += [(name, tool_command(name)) for name in TOOLS[:3]]
    if tool == "Flip":
        buttons[5] = ("Flip", tool_command("Flip"))
    rng.shuffle(buttons)
    grid = tk.Frame(win)
    grid.pack(pady=8)
    for i, (label, cmd) in enumerate(buttons):
        tk.Button(grid, text=label, width=17, height=2,
                  font=("Sans", 12), command=cmd).grid(
                      row=i // 3, column=i % 3, padx=5, pady=5)
    grid_var = tk.IntVar(value=0)

    def do_grid():
        if grid_var.get():
            event("grid_on")
            set_image("Round %d grid on" % n, "Grid on")
        else:
            event("grid_off")
            set_image("Round %d grid off" % n, "Grid off")
    tk.Checkbutton(win, text="Enable grid", variable=grid_var,
                   font=("Sans", 13), command=do_grid).pack(pady=4)

    # Browser shape window.
    bwin, bx, by, bw, bh = make_window("Browser", cell_of["browser"], rng)
    tk.Label(bwin, text="Browser address", font=("Sans", 14)).pack(pady=8)
    addr = tk.Entry(bwin, width=34, font=("Sans", 15))
    addr.insert(0, "old%d.example" % n)
    addr.pack(pady=4)
    bstatus = tk.Label(bwin, text="Browser ready", font=("Sans", 15))
    bstatus.pack(pady=10)
    page = tk.Canvas(bwin, width=480, height=210, bg="#ffffff")
    page.pack()
    for i in range(5):
        page.create_rectangle(40, 30 + i * 34, rng.randint(260, 440),
                              48 + i * 34, fill="#c9d4de", outline="")

    def do_go():
        event("page_load_started")
        bwin.title("Loading page")
        bstatus.config(text="Loading page")

        def done():
            event("page_loaded", addr.get())
            bwin.title("Round %d page loaded" % n)
            bstatus.config(text="Page loaded %s" % addr.get())
        bwin.after(page_ms, done)
    go = tk.Button(bwin, text="Go", width=16, height=2,
                   font=("Sans", 13), command=do_go)
    if rng.random() < 0.5:
        go.pack(side="left", padx=40, pady=8)
    else:
        go.pack(side="right", padx=40, pady=8)
    addr.bind("<Button-1>", lambda _e: addr.focus_force())
    state["widgets"]["address"] = addr

    # File list window.
    fwin, fx, fy, fw, fh = make_window("Files", cell_of["files"], rng)
    tk.Label(fwin, text="Files round %d" % n, font=("Sans", 15)).pack(pady=8)
    listing = tk.Listbox(fwin, width=34, height=8, font=("Sans", 16))
    names = FILES[:]
    rng.shuffle(names)
    for name in names:
        listing.insert("end", name)
    listing.pack(pady=6)
    fstatus = tk.Label(fwin, text="No file selected", font=("Sans", 14))
    fstatus.pack(pady=8)

    def on_select(_evt=None):
        sel = listing.curselection()
        if not sel:
            return
        name = listing.get(sel[0])
        event("file_selected", name)
        fwin.title("Round %d file %s" % (n, name))
        fstatus.config(text="Selected %s" % name)
    listing.bind("<<ListboxSelect>>", on_select)
    state["widgets"]["files"] = listing

    # Text editor window.
    ewin, ex, ey, ew, eh = make_window("Text editor", cell_of["editor"], rng)
    tk.Label(ewin, text="Text editor round %d" % n,
             font=("Sans", 15)).pack(pady=8)
    editor = tk.Text(ewin, width=52, height=13, font=("Sans", 14))
    editor.pack(padx=10, pady=6)
    editor.bind("<Button-1>", lambda _e: editor.focus_force())
    state["widgets"]["editor"] = editor

    # Terminal window.
    twin, tx, ty, tw, th = make_window("Terminal", cell_of["terminal"], rng)
    tk.Label(twin, text="Terminal round %d" % n, font=("Sans", 15)).pack(pady=8)
    term = tk.Entry(twin, width=40, font=("Sans", 15))
    term.pack(pady=8)
    tstatus = tk.Label(twin, text="Terminal ready", font=("Sans", 14))
    tstatus.pack(pady=10)

    def do_run():
        event("terminal_run", term.get())
        twin.title("Round %d terminal done" % n)
        tstatus.config(text="Ran: %s" % term.get())
    tk.Button(twin, text="Run", width=16, height=2, font=("Sans", 13),
              command=do_run).pack(pady=8)
    term.bind("<Button-1>", lambda _e: term.focus_force())
    state["widgets"]["terminal"] = term

    # Dialog window, unexpected confirm or save dialog by round parity.
    if save_round:
        dwin, dx, dy, dw, dh = make_window("Save image", cell_of["dialog"],
                                           rng, shrink=True)
        tk.Label(dwin, text="Save the edited image as PNG?",
                 font=("Sans", 15), wraplength=400).pack(pady=20)

        def confirm_save():
            event("saved_image")
            dwin.title("Round %d saved image" % n)
        pair = [("Save", confirm_save),
                ("Cancel", lambda: event("dialog_cancelled"))]
    else:
        dwin, dx, dy, dw, dh = make_window("Unexpected dialog",
                                           cell_of["dialog"], rng,
                                           shrink=True)
        tk.Label(dwin, text="Allow this application to continue?",
                 font=("Sans", 15), wraplength=400).pack(pady=20)

        def confirm_dialog():
            event("dialog_confirmed")
            dwin.title("Round %d dialog confirmed" % n)
        pair = [(affirm, confirm_dialog),
                ("Cancel", lambda: event("dialog_cancelled"))]
    if rng.random() < 0.5:
        pair.reverse()
    row = tk.Frame(dwin)
    row.pack(pady=14)
    for label, cmd in pair:
        tk.Button(row, text=label, width=15, height=2, font=("Sans", 13),
                  command=cmd).pack(side="left", padx=14)

    root.update_idletasks()
    root.update()
    if save_round:
        goal1 = ("In the Save image dialog, click Save. "
                 "Expect title Round %d saved image." % n)
        expect1 = "Round %d saved image" % n
        goal4 = ("In the image editor, turn on the Enable grid checkbox. "
                 "Expect title Round %d grid on." % n)
        expect4 = "Round %d grid on" % n
    else:
        goal1 = ("An unexpected dialog asks to allow the application. "
                 "Click %s, not Cancel. "
                 "Expect title Round %d dialog confirmed." % (affirm, n))
        expect1 = "Round %d dialog confirmed" % n
        goal4 = ("In the image editor, click Save image to open the save "
                 "dialog. Expect title Save image round %d." % n)
        expect4 = "Save image round %d" % n
    goals = [
        {"cycle": (n - 1) * 10 + 1, "name": "dialog", "goal": goal1,
         "expect_label": expect1},
        {"cycle": (n - 1) * 10 + 2, "name": "select_subject",
         "goal": "In the image editor, click Select subject. "
                 "Expect title Round %d subject selected." % n,
         "expect_label": "Round %d subject selected" % n},
        {"cycle": (n - 1) * 10 + 3, "name": "remove_background",
         "goal": "In the image editor, click Remove background and let "
                 "the loading settle. Expect title Round %d transparent "
                 "layer." % n,
         "expect_label": "Round %d transparent layer" % n},
        {"cycle": (n - 1) * 10 + 4, "name": "save_or_grid", "goal": goal4,
         "expect_label": expect4},
        {"cycle": (n - 1) * 10 + 5, "name": "browser_address",
         "goal": "In the browser, click the address field, select all, "
                 "and type exactly: %s" % spec["address"]},
        {"cycle": (n - 1) * 10 + 6, "name": "browser_go",
         "goal": "In the browser, click Go and let the page load settle. "
                 "Expect title Round %d page loaded." % n,
         "expect_label": "Round %d page loaded" % n},
        {"cycle": (n - 1) * 10 + 7, "name": "file_select",
         "goal": "In the file list, select %s. Expect title Round %d "
                 "file %s." % (target_file, n, target_file),
         "expect_label": "Round %d file %s" % (n, target_file)},
        {"cycle": (n - 1) * 10 + 8, "name": "editor_type",
         "goal": "Click inside the text editor and type exactly: %s"
                 % spec["editor_text"]},
        {"cycle": (n - 1) * 10 + 9, "name": "terminal_entry",
         "goal": "Click inside the terminal entry, type exactly: %s "
                 "then click Run. Expect title Round %d terminal done."
                 % (spec["terminal_text"], n),
         "expect_label": "Round %d terminal done" % n},
        {"cycle": (n - 1) * 10 + 10, "name": "tool_button",
         "goal": "In the image editor, click the %s tool button. "
                 "Expect title Round %d tool %s done." % (tool, n, tool),
         "expect_label": "Round %d tool %s done" % (n, tool)},
    ]
    spec["goals"] = goals
    return spec


def snapshot():
    w = state["widgets"]
    sel = w["files"].curselection()
    return {
        "events": list(state["events"]),
        "address": w["address"].get(),
        "editor": w["editor"].get("1.0", "end").strip(),
        "terminal": w["terminal"].get(),
        "file_selected": w["files"].get(sel[0]) if sel else None,
    }


def exact_checks(spec, snap, since_epoch=0.0):
    events = [e for e in snap["events"] if e["epoch"] >= since_epoch]
    names = [e["name"] for e in events]

    def has(name, value=None):
        return any(e["name"] == name and
                   (value is None or e["value"] == value) for e in events)

    checks = {}
    checks[1] = has("saved_image") if spec["save_round"] \
        else has("dialog_confirmed")
    checks[2] = has("subject_selected")
    checks[3] = has("transparent_layer")
    checks[4] = has("grid_on") if spec["save_round"] \
        else has("save_dialog_opened")
    checks[5] = snap["address"] == spec["address"]
    checks[6] = has("page_loaded")
    checks[7] = snap["file_selected"] == spec["target_file"]
    checks[8] = snap["editor"] == spec["editor_text"]
    checks[9] = (snap["terminal"] == spec["terminal_text"] and
                 has("terminal_run", spec["terminal_text"]))
    checks[10] = has("tool_done", spec["tool"])
    wrong = [e for e in events if e["name"] in
             ("dialog_cancelled", "save_cancelled", "wrong_tool",
              "grid_off") or
             (e["name"] == "file_selected" and
              e["value"] != spec["target_file"]) or
             (e["name"] == "terminal_run" and
              e["value"] != spec["terminal_text"])]
    return checks, wrong, names


def call_main(kind, arg=None):
    reply = queue.Queue()
    commands.put((kind, arg, reply))
    return reply.get(timeout=30)


backend = X11Backend(DISPLAY)
backend.configure({"action_speed": "fastest", "mouse_speed": 3})
bridge = BridgeState(backend=backend, token="proof-token")
bridge.arm(30, "live Muse 100 cycle benchmark", scope="full")
bridge.update_settings({"stream_fps": 30, "context_width": 1920,
                        "stream_quality": 85, "composite_quality": 85,
                        "action_speed": "fastest", "mouse_speed": 3,
                        "typing_speed": 4})
bridge.start_transport(port=0)
client = DirectTransportClient(port=bridge.transport_server.port,
                               auth_token="proof-token")
client.connect()

result = {"sheets": [], "cycles": [], "corrections": []}
done_flag = {"v": False}


def read_stamp(name):
    path = os.path.join(OUT, name)
    if not os.path.exists(path):
        return None
    try:
        return float(open(path).read().strip())
    except Exception:
        return None


def wait_decision(path, timeout=1200):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if os.path.exists(path):
            try:
                with open(path) as fh:
                    return json.load(fh), os.path.getmtime(path)
            except Exception:
                time.sleep(0.05)
                continue
        time.sleep(0.02)
    raise TimeoutError(path)


def flatten(decision, wanted_cycles):
    actions = []
    owners = []
    by_cycle = {int(c["cycle"]): c for c in decision.get("cycles", [])}
    for cyc in wanted_cycles:
        entry = by_cycle.get(cyc)
        if entry is None:
            continue
        for raw in entry.get("actions", []):
            action = dict(raw)
            if "x_norm" in action:
                action["x"] = int(round(action.pop("x_norm") / 1000 * 1920))
                action["y"] = int(round(action.pop("y_norm") / 1000 * 1080))
            actions.append(action)
            owners.append(cyc)
    return actions, owners


BATCHABLE = {"move", "click", "double_click", "scroll", "drag",
             "clipboard_set", "wait"}


def execute_batch(actions, owners, task_id):
    """Pipeline consecutive batchable actions, submit the rest singly.

    Version 4.7.0 submit_actions accepts action names type and key
    in its safe set, while the agent session accepts type_text and
    press_key. Typing therefore cannot ride submit_actions at all.
    One Muse decision still covers the whole sheet: click and wait
    groups pipeline through submit_actions, typing and key actions
    go through submit_action in order, and every action returns its
    own verification either way.
    """
    submit_epoch = time.time()
    records = []
    index = 0
    while index < len(actions):
        if actions[index].get("type") in BATCHABLE:
            end = index
            while end < len(actions) and \
                    actions[end].get("type") in BATCHABLE:
                end += 1
            outcomes = client.submit_actions(
                actions[index:end], task_id=task_id, timeout=30)
            group = list(zip(actions[index:end], owners[index:end],
                             outcomes))
            index = end
        else:
            outcome = client.submit_action(
                actions[index], task_id=task_id, timeout=30)
            group = [(actions[index], owners[index], outcome)]
            index += 1
        for action, owner, outcome in group:
            payload = outcome["result"].get("payload", {})
            ver = payload.get("verification", {})
            records.append({
                "cycle_in_sheet": owner,
                "action": action,
                "result_type": outcome["result"].get("type"),
                "transport_verified": ver.get("verified"),
                "executor_elapsed_ms": payload.get("elapsed_ms"),
                "settle_waited_ms": ver.get("waited_ms"),
                "settle_polls": ver.get("polls"),
            })
    verified_epoch = time.time()
    return submit_epoch, verified_epoch, records


def fresh_composite(after_seq, after_epoch=0.0, timeout=10.0,
                    require_content=False):
    deadline = time.time() + timeout
    seq = after_seq
    candidate = None
    while time.time() < deadline:
        comp = client.wait_composite(
            after_composite_sequence=seq,
            timeout=min(0.35, max(0.1, deadline - time.time())))
        if comp is None:
            # Quiet screen. If a content candidate has stood for
            # 300 milliseconds with no newer composite, painting
            # has settled and the latest composite is the state.
            if candidate is not None and \
                    time.time() - candidate[2] >= 0.3 and \
                    client.latest_composite is not None:
                return client.latest_composite, seq
            continue
        seq = int(comp["metadata"].get("composite_sequence", seq))
        captured = float(comp["metadata"].get("captured_at_epoch", 0))
        if captured < after_epoch:
            continue
        if require_content:
            # The first composite after a layout teardown can capture
            # the desktop mid change, windows destroyed and replacements
            # not yet mapped or text not yet painted. An observation
            # is ready only when content is present and a later
            # composite at least 250 milliseconds on is near identical,
            # which proves painting has settled.
            thumb = comp["image"].convert("L").resize((64, 36))
            if sum(thumb.getdata()) / (64 * 36) < 80:
                continue
            if candidate is None:
                candidate = (captured, list(thumb.getdata()), time.time())
                continue
            if captured - candidate[0] < 0.25:
                continue
            diff = sum(abs(a - b) for a, b in
                       zip(thumb.getdata(), candidate[1])) / (64 * 36)
            if diff > 1.0:
                candidate = (captured, list(thumb.getdata()), time.time())
                continue
        return comp, seq
    # Quiet screen publishes nothing new. The latest valid composite
    # is the current desktop state, which is what a correction sheet
    # needs when nothing changed since the result observation.
    if client.latest_composite is not None:
        return client.latest_composite, seq
    return None, seq


def worker():
    comp, seq = fresh_composite(0, timeout=15)
    experiment_start = None
    for n in range(1, ROUNDS + 1):
        change_epoch = time.time()
        if experiment_start is None:
            experiment_start = change_epoch
        spec = call_main("apply", n)
        comp, seq = fresh_composite(seq, after_epoch=change_epoch + 0.45,
                                    require_content=True)
        obs_ready_epoch = time.time()
        image_path = os.path.join(OUT, "sheet_%d.jpg" % n)
        comp["image"].convert("RGB").save(image_path, quality=85)
        meta = comp["metadata"]
        frame_age_ms = round(
            (comp["ready_monotonic_ns"] -
             int(meta.get("captured_monotonic_ns", 0))) / 1e6, 3)
        obs = {
            "sheet": n, "image": image_path, "screen_size": [1920, 1080],
            "coordinate_space": "x_norm and y_norm each 0 to 1000",
            "visual_change_epoch": change_epoch,
            "observation_ready_epoch": obs_ready_epoch,
            "composite_sequence": seq, "frame_age_ms": frame_age_ms,
            "goals": spec["goals"],
            "decision_file": os.path.join(OUT, "decision_%d.json" % n),
            "instruction": "Write one decision JSON with cycles 1 to 10, "
                           "each with an actions list. Click actions use "
                           "x_norm, y_norm and expect_label where the goal "
                           "names one. Type actions use type type_text "
                           "and text. Key actions use type press_key and "
                           "a keys string such as ctrl+a. Wait actions "
                           "use type wait and seconds.",
        }
        with open(os.path.join(OUT, "obs_%d.json" % n), "w") as fh:
            json.dump(obs, fh, indent=2)
        decision, decision_epoch = wait_decision(obs["decision_file"])
        actions, owners = flatten(decision, list(range(1, 11)))
        submit_epoch, verified_epoch, records = execute_batch(
            actions, owners, "sheet%d" % n)
        comp2, seq = fresh_composite(seq, after_epoch=submit_epoch)
        result_epoch = time.time()
        comp2["image"].convert("RGB").save(
            os.path.join(OUT, "result_%d.jpg" % n), quality=85)
        snap = call_main("snapshot")
        checks, wrong, event_names = exact_checks(spec, snap)
        tool_start = read_stamp("tool_start_%d.txt" % n)
        image_read = read_stamp("image_read_%d.txt" % n)
        sheet = {
            "sheet": n,
            "reasoning": decision.get("reasoning"),
            "visual_change_epoch": change_epoch,
            "observation_ready_epoch": obs_ready_epoch,
            "tool_start_epoch": tool_start,
            "image_read_returned_epoch": image_read,
            "decision_submitted_epoch": decision_epoch,
            "submit_epoch": submit_epoch,
            "verified_epoch": verified_epoch,
            "result_observed_epoch": result_epoch,
            "visual_change_to_observation_ready_ms":
                round((obs_ready_epoch - change_epoch) * 1000, 3),
            "frame_age_ms": frame_age_ms,
            "observation_ready_to_tool_start_ms":
                round((tool_start - obs_ready_epoch) * 1000, 3)
                if tool_start else None,
            "tool_start_to_image_read_returned_ms":
                round((image_read - tool_start) * 1000, 3)
                if tool_start and image_read else None,
            "image_read_returned_to_decision_submitted_ms":
                round((decision_epoch - image_read) * 1000, 3)
                if image_read else None,
            "observation_ready_to_decision_submitted_ms":
                round((decision_epoch - obs_ready_epoch) * 1000, 3),
            "decision_to_submit_ms":
                round((submit_epoch - decision_epoch) * 1000, 3),
            "submit_to_all_verified_ms":
                round((verified_epoch - submit_epoch) * 1000, 3),
            "complete_sheet_ms":
                round((result_epoch - change_epoch) * 1000, 3),
            "actions_submitted": len(actions),
            "actions_transport_verified":
                sum(1 for r in records if r["transport_verified"]),
            "exact_checks_first_attempt": checks,
            "wrong_target_events": wrong,
            "event_names": event_names,
            "action_records": records,
            "snapshot": {k: snap[k] for k in
                         ("address", "editor", "terminal", "file_selected")},
        }
        result["sheets"].append(sheet)
        for goal in spec["goals"]:
            local = goal["cycle"] - (n - 1) * 10
            result["cycles"].append({
                "cycle": goal["cycle"], "sheet": n, "name": goal["name"],
                "goal": goal["goal"],
                "actions": [r for r in records
                            if r["cycle_in_sheet"] == local],
                "exact_first_attempt": checks[local],
                "exact_final": checks[local],
            })
        # Correction rounds for any failed cycle, fresh sheet each time.
        for attempt in range(1, 3):
            failed = [c for c in range(1, 11) if not checks[c]]
            if not failed:
                break
            corr_change = time.time()
            comp3, seq = fresh_composite(seq, after_epoch=corr_change,
                                         timeout=2.0)
            corr_obs_epoch = time.time()
            corr_image = os.path.join(
                OUT, "correction_%d_%d.jpg" % (n, attempt))
            comp3["image"].convert("RGB").save(corr_image, quality=85)
            corr_obs = {
                "sheet": n, "attempt": attempt, "image": corr_image,
                "failed_cycles": failed,
                "goals": [g for g in spec["goals"]
                          if g["cycle"] - (n - 1) * 10 in failed],
                "note": "Correction sheet. Decide only the failed cycles, "
                        "numbered 1 to 10 within the sheet. For text "
                        "fields select all before retyping exact text.",
                "decision_file": os.path.join(
                    OUT, "decision_correction_%d_%d.json" % (n, attempt)),
            }
            with open(os.path.join(
                    OUT, "obs_correction_%d_%d.json" % (n, attempt)),
                    "w") as fh:
                json.dump(corr_obs, fh, indent=2)
            corr_decision, corr_decision_epoch = wait_decision(
                corr_obs["decision_file"])
            corr_actions, corr_owners = flatten(corr_decision, failed)
            corr_submit, corr_verified, corr_records = execute_batch(
                corr_actions, corr_owners, "correction%d_%d" % (n, attempt))
            comp4, seq = fresh_composite(seq, after_epoch=corr_submit)
            corr_result_epoch = time.time()
            snap = call_main("snapshot")
            new_checks, corr_wrong, corr_events = exact_checks(
                spec, snap, since_epoch=corr_change)
            # Text and selection checks read final state, event checks
            # read only events since the correction sheet.
            for c in failed:
                if new_checks[c]:
                    checks[c] = True
            result["corrections"].append({
                "sheet": n, "attempt": attempt, "failed_cycles": failed,
                "reasoning": corr_decision.get("reasoning"),
                "observation_ready_to_decision_submitted_ms": round(
                    (corr_decision_epoch - corr_obs_epoch) * 1000, 3),
                "submit_to_all_verified_ms": round(
                    (corr_verified - corr_submit) * 1000, 3),
                "complete_correction_ms": round(
                    (corr_result_epoch - corr_change) * 1000, 3),
                "actions_submitted": len(corr_actions),
                "actions_transport_verified": sum(
                    1 for r in corr_records if r["transport_verified"]),
                "action_records": corr_records,
                "wrong_target_events": corr_wrong,
                "exact_checks_after": {str(c): checks[c] for c in failed},
            })
            for cyc in result["cycles"]:
                if cyc["sheet"] == n:
                    local = cyc["cycle"] - (n - 1) * 10
                    cyc["exact_final"] = checks[local]
        sheet["exact_checks_final"] = checks
        with open(os.path.join(OUT, "progress.json"), "w") as fh:
            json.dump(result, fh, indent=2)
    experiment_end = time.time()
    result["experiment_wall_ms"] = round(
        (experiment_end - experiment_start) * 1000, 3)
    with open(os.path.join(OUT, "final.json"), "w") as fh:
        json.dump(result, fh, indent=2)
    done_flag["v"] = True


threading.Thread(target=worker, daemon=True).start()
start = time.time()
while not done_flag["v"] and time.time() - start < 2400:
    try:
        kind, arg, reply = commands.get_nowait()
        if kind == "apply":
            reply.put(apply_round(arg))
        elif kind == "snapshot":
            reply.put(snapshot())
    except queue.Empty:
        pass
    root.update()
    time.sleep(0.004)

sheets = result["sheets"]
cycles = result["cycles"]
all_records = [r for s in sheets for r in s["action_records"]] + \
              [r for c in result["corrections"] for r in c["action_records"]]
decisions = len(sheets) + len(result["corrections"])
verified_actions = sum(1 for r in all_records if r["transport_verified"])
first_ok = sum(1 for c in cycles if c["exact_first_attempt"])
final_ok = sum(1 for c in cycles if c["exact_final"])
wall_ms = result.get("experiment_wall_ms", 0)
proof = {
    "experiment": "Live Muse decision benchmark 100 cycles",
    "version": "4.7.0",
    "date": "2026-12-17",
    "environment": "Linux Xvfb 1920 by 1080, Tk application suite with "
                   "image editor, browser shape, file list, text editor, "
                   "terminal and dialog windows, direct binary transport, "
                   "Muse subagent as the reasoning agent",
    "method": "Ten observation sheets. Each sheet is one randomised "
              "desktop layout with ten goals. Muse read the sheet image "
              "and wrote one decision with coordinates per cycle. The "
              "harness pipelined all actions of a sheet through "
              "submit_actions, every action returned its own transport "
              "verification, and exact widget state was checked per "
              "cycle from the event log and final texts. Failed cycles "
              "received a correction sheet and a fresh decision. "
              "Coordinates were never written into observation files. "
              "No deterministic stand in and no keyword planner.",
    "baseline_10_cycle": {
        "observation_to_decision_mean_ms": 7576.285,
        "complete_cycles_per_minute": 6.51,
        "actions_per_decision": 1,
    },
    "totals": {
        "sheets": len(sheets),
        "cycles": len(cycles),
        "decisions": decisions,
        "correction_decisions": len(result["corrections"]),
        "actions_submitted": len(all_records),
        "actions_transport_verified": verified_actions,
        "verified_actions_per_decision":
            round(verified_actions / decisions, 3) if decisions else None,
        "exact_first_attempt": "%d/%d" % (first_ok, len(cycles)),
        "exact_final": "%d/%d" % (final_ok, len(cycles)),
        "wrong_target_events": sum(len(s["wrong_target_events"])
                                   for s in sheets) +
                               sum(len(c["wrong_target_events"])
                                   for c in result["corrections"]),
        "experiment_wall_ms": wall_ms,
        "successful_cycles_per_minute_wall":
            round(final_ok / (wall_ms / 60000), 3) if wall_ms else None,
        "improvement_vs_baseline_cycles_per_minute":
            round((final_ok / (wall_ms / 60000)) / 6.51, 3)
            if wall_ms else None,
    },
    "stage_stats_ms": {
        "visual_change_to_observation_ready_per_sheet":
            stats([s["visual_change_to_observation_ready_ms"]
                   for s in sheets]),
        "frame_age_capture_to_composite_ready_per_sheet":
            stats([s["frame_age_ms"] for s in sheets]),
        "observation_ready_to_tool_start_per_sheet":
            stats([s["observation_ready_to_tool_start_ms"] for s in sheets]),
        "tool_start_to_image_read_returned_per_sheet":
            stats([s["tool_start_to_image_read_returned_ms"]
                   for s in sheets]),
        "image_read_returned_to_decision_submitted_per_sheet":
            stats([s["image_read_returned_to_decision_submitted_ms"]
                   for s in sheets]),
        "observation_ready_to_decision_submitted_per_sheet":
            stats([s["observation_ready_to_decision_submitted_ms"]
                   for s in sheets]),
        "observation_ready_to_decision_submitted_amortised_per_cycle":
            stats([s["observation_ready_to_decision_submitted_ms"] / 10
                   for s in sheets]),
        "decision_to_submit_per_sheet":
            stats([s["decision_to_submit_ms"] for s in sheets]),
        "submit_to_all_verified_per_sheet":
            stats([s["submit_to_all_verified_ms"] for s in sheets]),
        "executor_elapsed_per_action":
            stats([r["executor_elapsed_ms"] for r in all_records]),
        "settle_waited_per_action":
            stats([r["settle_waited_ms"] for r in all_records]),
        "complete_sheet":
            stats([s["complete_sheet_ms"] for s in sheets]),
        "complete_cycle_amortised":
            stats([s["complete_sheet_ms"] / 10 for s in sheets]),
    },
    "sheets": sheets,
    "cycles": cycles,
    "corrections": result["corrections"],
    "honest_limits": [
        "Muse receiving is tool mediated in this environment. The "
        "observation to decision stage includes host tool delivery, "
        "image reading, model inference and decision file writing "
        "together. Tool start and image read returned stamps split "
        "delivery from the remaining inference and writing term, but "
        "inference inside the model cannot be stamped from here, and "
        "the image read stamp is taken by the first tool call after "
        "the image returns, so it is an upper bound on delivery and "
        "the inference term is a lower bound.",
        "Observation ready requires a composite with actual "
        "content. The first composite after a layout teardown can "
        "capture the desktop mid change and publish a black frame, "
        "which the harness waits past instead of deciding from it.",
        "Batching is the measured improvement. One decision covers "
        "ten cycles and about fifteen actions, so tool mediated "
        "inference is amortised across independent goals whose "
        "targets are all visible in one observation. Dependent goals "
        "that need a fresh observation still cost one decision each.",
        "Xvfb has no window manager, so text inputs take X keyboard "
        "focus on click inside the suite, which is what a window "
        "manager would grant on a real desktop. Window titles are "
        "not rendered without a window manager, status labels carry "
        "the visible state.",
        "Tk application suite, not Photoshop, a real browser or a "
        "real file manager. No browser or file manager binary exists "
        "on this Linux box. No sound device, microphone unproven. "
        "Windows PC unproven until qualification approval.",
        "Defect found in 4.7.0: submit_actions lists action names "
        "type and key as batchable, while the agent session accepts "
        "type_text and press_key, so typing submitted through "
        "submit_actions returns execution_error and never reaches "
        "the desktop. The harness pipelines click and wait groups "
        "through submit_actions and submits typing and key actions "
        "singly through submit_action inside the same decision, "
        "each still verified on its own. Transport verification for "
        "typing only reports execution ok, exact text state is what "
        "caught the failure.",
        "Exact state verification reads the application event log and "
        "final widget texts inside the harness, which is stronger "
        "than title verification alone and is available because the "
        "suite is instrumented. Transport verification per action is "
        "the same expect label settle check used in production paths.",
    ],
}
with open(os.path.join(ROOT, "PROOF_LIVE_CLAUDE_100.json"), "w") as fh:
    json.dump(proof, fh, indent=2)
print(json.dumps(proof["totals"], indent=2))
print(json.dumps(proof["stage_stats_ms"], indent=2))
client.close()
if XVFB:
    XVFB.terminate()
