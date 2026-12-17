import json, os, subprocess, sys, threading, time, io
ENGINE=os.path.expanduser("~/workspace/phoenixvision/software/engine")
sys.path.insert(0,ENGINE)
OUT="/tmp/pv_live"; os.makedirs(OUT,exist_ok=True)
for f in os.listdir(OUT): os.remove(os.path.join(OUT,f))
xvfb=subprocess.Popen(["Xvfb",":97","-screen","0","1920x1080x24"],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
time.sleep(1); os.environ["DISPLAY"]=":97"
import tkinter as tk
from PIL import Image
from phoenixvision import BridgeState
from phoenixx11 import X11Backend
from phoenixtransport import DirectTransportClient

status_changes=[]
cur={"status":"Image open","browser":"Browser ready"}
root=tk.Tk(); root.title("Image open"); root.geometry("1100x760+100+80")
status=tk.Label(root,text="Image open",font=("Sans",16)); status.pack(pady=8)
canvas=tk.Canvas(root,width=640,height=280,bg="#dddddd"); canvas.pack()
canvas.create_rectangle(120,60,520,260,fill="#87b5d6",outline="")
canvas.create_oval(260,80,380,240,fill="#d68787",outline="")
mover=canvas.create_rectangle(10,10,60,40,fill="#222222")
def set_status(t):
    cur["status"]=t; status.config(text=t); root.title(t); status_changes.append({"text":t,"epoch":time.time()})
buttons={}
def make(text,cmd):
    b=tk.Button(root,text=text,command=cmd,width=22); b.pack(side="left",padx=6,pady=6); buttons[text]=b; return b
make("Select subject",lambda:set_status("Subject selected"))
def do_remove():
    set_status("Loading remove background"); root.after(800,lambda:set_status("Transparent layer"))
make("Remove background",do_remove)
def do_save():
    d=tk.Toplevel(root); d.title("Save transparent image"); d.geometry("360x160+720+320")
    tk.Label(d,text="Save as PNG with transparency?").pack(pady=14)
    def confirm(): set_status("Saved transparent image"); d.destroy()
    b=tk.Button(d,text="Save",command=confirm,width=16); b.pack(); buttons["SaveConfirm"]=b
make("Save image",do_save)
editor=tk.Text(root,width=90,height=4); editor.pack(pady=6)
files=tk.Listbox(root,width=40,height=4)
for n in ("photo.png","notes.txt","report.pdf","song.wav"): files.insert("end",n)
files.pack()
term=tk.Entry(root,width=80); term.pack(pady=6)
# browser shape window
browser=tk.Toplevel(root); browser.title("Browser"); browser.geometry("520x220+1300+80")
tk.Label(browser,text="Browser address").pack(pady=6)
addr=tk.Entry(browser,width=50); addr.insert(0,"example.com"); addr.pack()
bstatus=tk.Label(browser,text="Browser ready",font=("Sans",13)); bstatus.pack(pady=8)
def go():
    cur["browser"]="Loading page"; bstatus.config(text="Loading page"); browser.title("Loading page")
    status_changes.append({"text":"Loading page","epoch":time.time()})
    def done():
        cur["browser"]="Page loaded example"; bstatus.config(text="Page loaded example"); browser.title("Page loaded example")
        status_changes.append({"text":"Page loaded example","epoch":time.time()})
    browser.after(600,done)
tk.Button(browser,text="Go",command=go,width=16).pack()
root.update(); time.sleep(.3); root.update()

backend=X11Backend(":97"); backend.configure({"action_speed":"fastest","mouse_speed":3})
state=BridgeState(backend=backend,token="proof-token"); state.arm(15,"live Muse decision benchmark",scope="full")
state.update_settings({"stream_fps":30,"context_width":960,"stream_quality":62,"action_speed":"fastest","mouse_speed":3,"typing_speed":4})
state.start_transport(port=0)
client=DirectTransportClient(port=state.transport_server.port,auth_token="proof-token")
client.connect()

composite=Image.new("RGB",(1920,1080),(30,30,30))
last_seq=0; frames_info=[]
def pump_frames(seconds=0.6):
    global last_seq,composite
    end=time.time()+seconds; got=[]
    while time.time()<end:
        f=client.wait_screen(after_sequence=last_seq,timeout=max(.05,end-time.time()))
        if f is None: break
        h=f["header"]; last_seq=int(h.get("sequence",last_seq))
        try:
            img=Image.open(io.BytesIO(f["payload"])).convert("RGB")
            crop=h.get("crop")
            if crop and h.get("phase")=="tile":
                composite.paste(img,(int(crop["left"]),int(crop["top"])))
            else:
                composite.paste(img.resize((1920,1080)),(0,0))
        except Exception as e:
            got.append({"error":str(e)}); continue
        got.append({"sequence":last_seq,"frame_age_ms":f["frame_age_ms"],"captured_epoch":h.get("captured_at_epoch"),"capture_ms":h.get("capture_ms"),"encode_ms":h.get("encode_ms"),"phase":h.get("phase"),"received_epoch":time.time()})
    return got

goals=[
 ("select_subject","Click the Select subject button."),
 ("remove_background","Click Remove background and wait for the transparent layer result."),
 ("save_after_layout","The window layout changed. Click Save image at its new position."),
 ("dialog_confirm","Confirm the save dialog by clicking its Save button."),
 ("editor_focus","Click inside the large text editor area to focus it."),
 ("editor_type","Type exactly: Phoenix live decision proof 0123456789"),
 ("file_select","Select photo.png in the file list."),
 ("terminal_focus","Click inside the terminal entry field near the bottom."),
 ("terminal_type","Type exactly: echo phoenix live"),
 ("browser_go","In the Browser window, click Go and wait for the page loaded result."),
]
cycles=[]; layout_moved=False; done_flag={"v":False}
def worker():
    global layout_moved
    packet=state.visual_context_packet(force=True)
    if packet is not None: state.transport_server.push_screen(packet.metadata(),packet.data)
    pump_frames(1.2)
    for i,(name,goal) in enumerate(goals,1):
        change_epoch=time.time()
        if name=="save_after_layout":
            # request layout move on main thread via flag file check in main loop
            open(os.path.join(OUT,"move_layout"),"w").write("1")
            time.sleep(.5); change_epoch=time.time()
        frames=pump_frames(.7)
        obs_epoch=time.time()
        imgpath=os.path.join(OUT,f"obs_{i}.jpg")
        composite.resize((1280,720)).save(imgpath,quality=80)
        obs={"cycle":i,"name":name,"goal":goal,"desktop_change_epoch":change_epoch,"observation_ready_epoch":obs_epoch,"image":imgpath,"image_size":[1280,720],"screen_size":[1920,1080],"frames":frames[-5:],"status":cur["status"],"browser_status":cur["browser"]}
        with open(os.path.join(OUT,f"obs_{i}.json"),"w") as fh: json.dump(obs,fh,indent=2)
        # wait decision
        dpath=os.path.join(OUT,f"decision_{i}.json")
        while not os.path.exists(dpath): time.sleep(.02)
        decision_mtime=os.path.getmtime(dpath)
        with open(dpath) as fh: dec=json.load(fh)
        action=dict(dec["action"])
        if "x_norm" in action:
            action["x"]=int(action.pop("x_norm")/1000*1920); action["y"]=int(action.pop("y_norm")/1000*1080)
        submit_epoch=time.time()
        outcome=client.submit_action(action,task_id=name,timeout=20)
        verified_epoch=time.time()
        payload=outcome["result"].get("payload",{}); ver=payload.get("verification",{})
        frames_after=pump_frames(.6)
        result_epoch=time.time()
        composite.resize((1280,720)).save(os.path.join(OUT,f"result_{i}.jpg"),quality=80)
        cycle={"cycle":i,"name":name,"goal":goal,"reasoning":dec.get("reasoning"),"action":action,
          "desktop_change_epoch":change_epoch,"observation_ready_epoch":obs_epoch,
          "decision_submitted_epoch":decision_mtime,"submit_epoch":submit_epoch,
          "verified_epoch":verified_epoch,"result_observed_epoch":result_epoch,
          "visual_change_to_observation_ready_ms":round((obs_epoch-change_epoch)*1000,3),
          "observation_to_decision_submitted_ms":round((decision_mtime-obs_epoch)*1000,3),
          "decision_to_submit_ms":round((submit_epoch-decision_mtime)*1000,3),
          "submit_to_verified_ms":round((verified_epoch-submit_epoch)*1000,3),
          "transport_round_trip_ms":outcome["round_trip_ms"],"executor_elapsed_ms":payload.get("elapsed_ms"),
          "verified":ver.get("verified"),"settle_waited_ms":ver.get("waited_ms"),
          "complete_cycle_ms":round((result_epoch-change_epoch)*1000,3),
          "frames_before":frames[-3:],"frames_after":frames_after[-3:],
          "status_after":cur["status"],"browser_status_after":cur["browser"]}
        cycles.append(cycle)
        with open(os.path.join(OUT,"cycles.json"),"w") as fh: json.dump(cycles,fh,indent=2)
    final={"cycles":cycles,"editor_text":"","terminal_text":"",
           "file_selected":None,
           "final_status":cur["status"],"browser_status":cur["browser"],"status_changes":status_changes}
    with open(os.path.join(OUT,"final.json"),"w") as fh: json.dump(final,fh,indent=2)
    done_flag["v"]=True

threading.Thread(target=worker,daemon=True).start()
start=time.time()
while not done_flag["v"] and time.time()-start<600:
    root.update()
    offset=int((time.time()*240)%560); canvas.coords(mover,10+offset,10,60+offset,40)
    if os.path.exists(os.path.join(OUT,"move_layout")) and not layout_moved:
        root.geometry("1000x720+260+140"); layout_moved=True; root.update()
    time.sleep(.004)
print("done",done_flag)
