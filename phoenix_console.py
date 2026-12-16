#!/usr/bin/env python3
import argparse
import json
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HTML = r"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Phoenix Vision</title>
<style>
*{box-sizing:border-box}body{margin:0;background:#000;color:#fff;font-family:Inter,system-ui,sans-serif}
.shell{max-width:1180px;margin:18px auto;border:1px solid #333;border-radius:24px;overflow:hidden;display:grid;grid-template-columns:64px 1fr;min-height:calc(100vh - 36px);box-shadow:0 24px 80px #222}.side{background:#050505;border-right:1px solid #262626;padding:18px 12px;display:flex;flex-direction:column;align-items:center;gap:14px}
.logo{width:42px;height:42px;border-radius:13px;background:#fff;color:#000;display:grid;place-items:center;font-weight:900;font-size:20px}.nav{width:42px;height:42px;border:1px solid #333;border-radius:13px;display:grid;place-items:center}.nav.active{background:#fff;color:#000}
main{background:#0a0a0a}header{display:flex;justify-content:space-between;align-items:center;padding:20px 24px;border-bottom:1px solid #262626}h1{margin:0;font-size:28px;letter-spacing:-.04em}.sub{color:#999;font-size:13px;margin-top:4px}.pill{border:1px solid #444;border-radius:999px;padding:8px 12px;font-size:12px}.pill.white{background:#fff;color:#000;font-weight:900}
.grid{display:grid;grid-template-columns:minmax(0,1.7fr) minmax(320px,.85fr);gap:16px;padding:18px}.card{background:#050505;border:1px solid #2b2b2b;border-radius:20px;overflow:hidden}.bar{display:flex;justify-content:space-between;padding:13px 16px;border-bottom:1px solid #2b2b2b;color:#aaa;font-size:11px;letter-spacing:.13em}
#stream{width:100%;aspect-ratio:16/9;object-fit:contain;background:#111;display:block}.metrics{display:grid;grid-template-columns:repeat(4,1fr);gap:12px;margin-top:14px}.metric{background:#050505;border:1px solid #2b2b2b;border-radius:16px;padding:15px}.metric.white{background:#fff;color:#000}.label{font-size:10px;letter-spacing:.13em;color:#888}.metric.white .label{color:#666}.value{font-size:17px;font-weight:850;margin-top:7px}.note{font-size:12px;color:#888;margin-top:4px}
.stack{display:flex;flex-direction:column;gap:14px}.voice{background:#fff;color:#000;border-radius:20px;padding:20px}.voiceTop{display:flex;justify-content:space-between;align-items:center}.orb{width:64px;height:64px;border-radius:50%;background:#000;color:#fff;display:grid;place-items:center;font-size:27px;box-shadow:0 0 0 10px #eee}.voiceRow{display:flex;align-items:center;gap:16px;margin:20px 0}.wave{display:flex;align-items:end;gap:4px;height:48px}.wave span{width:5px;background:#000;border-radius:5px}.transcript{font-size:17px;line-height:1.5;font-weight:700}.small{font-size:12px;line-height:1.55;color:#666;margin-top:10px}
.proof{padding:18px}.proof h2{font-size:16px;margin:0 0 14px}.proof div{font-size:13px;line-height:2;color:#ddd}.actions{display:grid;grid-template-columns:1fr 1fr;gap:12px}.modes{display:grid;grid-template-columns:repeat(5,1fr);gap:8px;margin-top:14px}.modeBtn{background:#000;color:#fff;border:1px solid #444;padding:11px 4px;font-size:11px}.modeBtn.active{background:#fff;color:#000}.clocks{display:grid;grid-template-columns:repeat(3,1fr);gap:8px;margin-top:12px}.clock{border:1px solid #333;border-radius:12px;padding:10px}.clock b{display:block;font-size:15px;margin-top:4px}.command{display:flex;gap:8px;margin-top:12px}.command input{flex:1;background:#000;color:#fff;border:1px solid #444;border-radius:12px;padding:13px}.command button{background:#fff;color:#000;border:0;padding:13px 16px}.companion{display:flex;align-items:center;gap:12px;margin-top:12px}.cursorMark{width:34px;height:34px;border-radius:50%;background:#fff;color:#000;display:grid;place-items:center;font-weight:900;box-shadow:0 0 0 6px #222}button{border-radius:15px;padding:16px 10px;font-weight:900;cursor:pointer}.primary{background:#fff;color:#000;border:0}.danger{background:#000;color:#fff;border:1px solid #555}.settings{padding:18px}.setting{display:grid;grid-template-columns:1fr auto;gap:8px;align-items:center;margin:14px 0}.setting input[type=range]{grid-column:1/-1;width:100%;accent-color:#fff}.setting select{background:#000;color:#fff;border:1px solid #555;border-radius:9px;padding:8px}footer{display:flex;justify-content:space-between;flex-wrap:wrap;gap:12px;padding:14px 20px;border-top:1px solid #262626;color:#999;font-size:12px}
@media(max-width:900px){.shell{grid-template-columns:1fr}.side{display:none}.grid{grid-template-columns:1fr}.metrics{grid-template-columns:repeat(2,1fr)}}
</style></head><body>
<div class="shell"><aside class="side"><div class="logo">P</div><div class="nav active">◉</div><div class="nav">◎</div><div class="nav">⌁</div><div class="nav">▦</div></aside>
<main><header><div><h1>Phoenix Vision</h1><div class="sub">Live sight. Live voice. Full control.</div></div><div><span class="pill" id="connection">● Checking Phoenix</span> <span class="pill white" id="mode">DISARMED</span></div></header>
<section class="grid"><div><div class="card"><div class="bar"><span>LIVE DESKTOP</span><span id="frameAge">FRAME AGE CHECKING</span></div><img id="stream" alt="Live desktop stream"></div>
<div class="modes"><button class="modeBtn" onclick="setMode(this,'dry_run')">Dry run</button><button class="modeBtn" onclick="setMode(this,'background')">Background</button><button class="modeBtn" onclick="setMode(this,'drive')">Drive</button><button class="modeBtn" onclick="setMode(this,'guide')">Guide</button><button class="modeBtn active" onclick="setMode(this,'full_takeover')">Full takeover</button></div><div class="metrics"><div class="metric"><div class="label">MOUSE</div><div class="value">Visible live</div><div class="note">PyAutoGUI</div></div><div class="metric"><div class="label">KEYBOARD</div><div class="value">Real typing</div><div class="note">Human pace</div></div><div class="metric"><div class="label">BROWSER</div><div class="value">Playwright</div><div class="note">Entire computer</div></div><div class="metric white"><div class="label">ACCURACY</div><div class="value">Maximum</div><div class="note">Verified actions</div></div></div></div>
<div class="stack"><div class="voice"><div class="voiceTop"><b>Live voice</b><span id="voiceState">● READY</span></div><div class="voiceRow"><div class="orb">◉</div><div class="wave"><span style="height:13px"></span><span style="height:29px"></span><span style="height:45px"></span><span style="height:20px"></span><span style="height:37px"></span><span style="height:16px"></span><span style="height:32px"></span></div></div><div class="transcript" id="transcript">Speak to Phoenix from this PC.</div><div class="small">Partial speech prepares. Final speech executes. No repeated approval inside full takeover.</div></div>
<div class="card proof"><h2>Companion cursor</h2><div class="companion"><div class="cursorMark">P</div><div><b id="companionState">Idle</b><div class="note">Follows you. Flies to target. Lands and verifies.</div></div></div><div class="clocks"><div class="clock"><span class="label">OBSERVE</span><b id="clockObserve">0 ms</b></div><div class="clock"><span class="label">TRANSPORT</span><b id="clockTransport">0 ms</b></div><div class="clock"><span class="label">INFERENCE</span><b id="clockInference">0 ms</b></div><div class="clock"><span class="label">DISPATCH</span><b id="clockDispatch">0 ms</b></div><div class="clock"><span class="label">APP</span><b id="clockApp">0 ms</b></div><div class="clock"><span class="label">FEEDBACK</span><b id="clockFeedback">0 ms</b></div></div><div class="command"><input id="command" placeholder="Tell Phoenix what to do"><button onclick="sendCommand()">Send</button></div></div><div class="card proof"><h2>Action proof</h2><div id="proof">Checking desktop stream<br>Checking target verification<br>Checking cursor control<br>Checking voice path</div></div>
<div class="card settings"><h2 style="margin:0 0 6px;font-size:16px">Speed settings</h2><div class="note">Max everything. Phoenix verifies before acting.</div>
<div class="setting"><span>Action speed</span><b id="actionSpeedValue">Fastest</b><input type="range" min="1" max="3" value="3" oninput="saveSettings()"></div>
<div class="setting"><span>Mouse sensitivity</span><b id="mouseValue">Maximum</b><input id="mouseSpeed" type="range" min="1" max="100" value="100" oninput="saveSettings()"></div>
<div class="setting"><span>Keyboard speed</span><b id="keyboardValue">Maximum</b><input id="typingSpeed" type="range" min="1" max="100" value="100" oninput="saveSettings()"></div>
<div class="setting"><span>Stream speed</span><b id="streamValue">60 fps</b><input id="streamFps" type="range" min="5" max="60" value="60" oninput="saveSettings()"></div>
<div class="setting"><span>Accuracy</span><select id="accuracy" onchange="saveSettings()"><option value="maximum" selected>Maximum</option><option value="balanced">Balanced</option><option value="fast">Fast</option></select></div>
<button class="primary" style="width:100%" onclick="maxSettings()">Max speed and accuracy</button></div><div class="actions"><button class="primary" onclick="armFull()">Give full access</button><button class="danger" onclick="stopAll()">Emergency stop</button></div></div></section>
<footer><span>Automatic dependencies</span><span>Windows software</span><span>GitHub updates</span><span>No API key</span><span>No Tailscale</span><span>cursor.kilomene1960.workers.dev</span></footer></main></div>
<script>
async function post(path,body){const r=await fetch(path,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body||{})});return r.json()}
let currentMode='full_takeover';function setMode(el,mode){currentMode=mode;document.querySelectorAll('.modeBtn').forEach(b=>b.classList.remove('active'));el.classList.add('active');document.getElementById('companionState').textContent=mode.replace('_',' ')}async function sendCommand(){const text=document.getElementById('command').value.trim();if(!text)return;document.getElementById('transcript').textContent=text;document.getElementById('companionState').textContent='Working';await post('/api/voice_command',{text,mode:currentMode});document.getElementById('companionState').textContent='Done and verified';refresh()}async function saveSettings(){const mouse=+document.getElementById('mouseSpeed').value;const typing=+document.getElementById('typingSpeed').value;const fps=+document.getElementById('streamFps').value;document.getElementById('mouseValue').textContent=mouse===100?'Maximum':mouse;document.getElementById('keyboardValue').textContent=typing===100?'Maximum':typing;document.getElementById('streamValue').textContent=fps+' fps';await post('/api/settings',{action_speed:'fastest',mouse_speed:mouse/20,typing_speed:typing/20,stream_fps:fps,frame_pump_fps:fps,accuracy_mode:document.getElementById('accuracy').value})}async function maxSettings(){document.getElementById('mouseSpeed').value=100;document.getElementById('typingSpeed').value=100;document.getElementById('streamFps').value=60;document.getElementById('accuracy').value='maximum';await saveSettings()}async function armFull(){await post('/api/arm',{minutes:120,scope:'full',full_takeover:true,reason:'Zenas full access from Phoenix Vision'});refresh();listen()}
async function stopAll(){await post('/api/disarm',{reason:'Emergency stop from Phoenix Vision'});refresh()}
async function listen(){document.getElementById('voiceState').textContent='● LISTENING';try{const r=await fetch('/api/voice_stream?seconds=30&require_wake=0');const text=await r.text();const lines=text.trim().split('\n').filter(Boolean);for(const line of lines){try{const e=JSON.parse(line);if(e.transcript)document.getElementById('transcript').textContent=e.transcript}catch{}}}catch(e){}document.getElementById('voiceState').textContent='● READY'}
async function refresh(){try{const s=await (await fetch('/api/state')).json();document.getElementById('connection').textContent='● Phoenix connected';document.getElementById('mode').textContent=s.full_takeover?'FULL TAKEOVER':(s.armed?s.armed_scope.toUpperCase():'DISARMED');document.getElementById('frameAge').textContent='FRAME AGE '+(s.stream_stats?.last_frame_age_ms||0)+' MS';document.getElementById('proof').innerHTML='✓ Desktop '+s.screen.width+' by '+s.screen.height+'<br>✓ Cursor '+s.cursor.x+', '+s.cursor.y+'<br>✓ Backend '+s.backend+'<br>✓ Actions '+s.action_count+'<br>✓ Frames '+s.frame_count}catch(e){document.getElementById('connection').textContent='● Phoenix offline'}}
document.getElementById('stream').src='/api/stream?seconds=3600&fps=30&width=1366&quality=78';
refresh();setInterval(refresh,2000);
</script></body></html>"""


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8766)
    parser.add_argument("--bridge", default="http://127.0.0.1:8765")
    parser.add_argument("--token-file", required=True)
    args = parser.parse_args()
    token = Path(args.token_file).read_text(encoding="utf-8-sig").strip()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format, *values):
            pass

        def do_GET(self):
            if self.path == "/":
                body = HTML.encode()
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            self.proxy()

        def do_POST(self):
            self.proxy()

        def proxy(self):
            if not self.path.startswith("/api/"):
                self.send_error(404)
                return
            length = int(self.headers.get("Content-Length", "0"))
            data = self.rfile.read(length) if length else None
            request = urllib.request.Request(
                args.bridge + self.path[4:],
                data=data,
                method=self.command,
                headers={
                    "Authorization": "Bearer " + token,
                    "Content-Type": self.headers.get("Content-Type", "application/json"),
                },
            )
            try:
                with urllib.request.urlopen(request, timeout=3700) as response:
                    self.send_response(response.status)
                    for key, value in response.headers.items():
                        if key.lower() not in ("transfer-encoding", "connection"):
                            self.send_header(key, value)
                    self.end_headers()
                    while True:
                        chunk = response.read(65536)
                        if not chunk:
                            break
                        self.wfile.write(chunk)
            except Exception as exc:
                body = json.dumps({"ok": False, "error": str(exc)}).encode()
                self.send_response(502)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

    print(json.dumps({"ok": True, "console": f"http://{args.host}:{args.port}"}))
    ThreadingHTTPServer((args.host, args.port), Handler).serve_forever()


if __name__ == "__main__":
    main()
