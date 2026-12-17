#!/usr/bin/env python3
import argparse
import json
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HTML = r"""<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>Phoenix Vision</title><style>
*{box-sizing:border-box}body{margin:0;background:#111;color:#fff;font-family:system-ui,sans-serif;padding:18px}.card{max-width:760px;margin:auto;background:#000;border:1px solid #333;border-radius:20px;overflow:hidden}header{display:flex;justify-content:space-between;align-items:center;padding:15px 17px;border-bottom:1px solid #333}h1{font-size:23px;margin:0;letter-spacing:-.04em}.sub{color:#999;font-size:12px}.pill{background:#fff;color:#000;border-radius:999px;padding:7px 10px;font-size:10px;font-weight:900}main{padding:15px}.live{border:1px solid #333;border-radius:15px;overflow:hidden}.bar{display:flex;justify-content:space-between;padding:9px 12px;color:#aaa;font-size:10px;letter-spacing:.12em;border-bottom:1px solid #333}#stream{width:100%;aspect-ratio:16/9;object-fit:contain;background:#111;display:block}.modes{display:grid;grid-template-columns:repeat(5,1fr);gap:6px;margin-top:11px;text-align:center;font-size:10px}.mode{border:1px solid #444;border-radius:9px;padding:8px 2px;background:#000;color:#fff}.mode.active{background:#fff;color:#000;font-weight:900}.voice{background:#fff;color:#000;border-radius:15px;padding:15px;margin-top:11px}.voiceTop{display:flex;justify-content:space-between}.transcript{font-weight:800;line-height:1.45;margin-top:10px}.small{color:#666;font-size:11px;margin-top:7px}.panel{border:1px solid #333;border-radius:15px;padding:15px;margin-top:11px}.setting{margin-top:14px;font-size:12px}.setting b{float:right}.setting input{width:100%;accent-color:#fff}.actions{display:grid;grid-template-columns:1fr 1fr;gap:9px;margin-top:11px}button{border-radius:12px;padding:13px;font-weight:900;cursor:pointer}.primary{background:#fff;color:#000;border:0}.danger{background:#000;color:#fff;border:1px solid #555}footer{color:#999;font-size:11px;margin-top:13px;display:flex;justify-content:space-between;flex-wrap:wrap;gap:7px}.lanes{display:grid;grid-template-columns:repeat(2,1fr);gap:8px;margin-top:11px}.lane{border:1px solid #333;border-radius:11px;padding:11px;font-size:11px}.lane b{display:block;font-size:13px;margin-top:4px}
</style></head><body><div class="card"><header><div><h1>Phoenix Vision</h1><div class="sub">Entire computer. Live sight. Live voice.</div></div><span class="pill" id="mode">FULL TAKEOVER</span></header><main>
<div class="live"><div class="bar"><span>LIVE ENTIRE DESKTOP</span><span id="frameAge">FRAME AGE CHECKING</span></div><img id="stream" alt="Live entire desktop"></div>
<div class="lanes"><div class="lane">Live visual stream<b>Continuous</b></div><div class="lane">Live audio stream<b id="audioState">Continuous</b></div><div class="lane">Agent perception and reasoning<b>Continuous</b></div><div class="lane">Computer actions<b>Overlapping</b></div></div>
<div class="modes"><button class="mode" onclick="setMode(this)">Dry run</button><button class="mode" onclick="setMode(this)">Background</button><button class="mode" onclick="setMode(this)">Drive</button><button class="mode" onclick="setMode(this)">Guide</button><button class="mode active" onclick="setMode(this)">Full takeover</button></div>
<div class="voice"><div class="voiceTop"><b>Live voice</b><span>● LISTENING</span></div><div class="transcript" id="transcript">Phoenix, take over the entire computer and continue.</div><div class="small">Partial speech prepares. Final speech executes. Audio tokens stream continuously.</div></div>
<div class="panel"><div style="display:flex;justify-content:space-between"><b>Speed settings</b><span class="pill">MAX</span></div>
<div class="setting">Action speed <b>Fastest</b><input type="range" min="1" max="3" value="3" oninput="saveSettings()"></div>
<div class="setting">Mouse sensitivity <b id="mouseValue">Maximum</b><input id="mouseSpeed" type="range" min="1" max="100" value="100" oninput="saveSettings()"></div>
<div class="setting">Keyboard speed <b id="keyboardValue">Maximum</b><input id="typingSpeed" type="range" min="1" max="100" value="100" oninput="saveSettings()"></div>
<div class="setting">Stream speed <b id="streamValue">60 fps</b><input id="streamFps" type="range" min="5" max="60" value="60" oninput="saveSettings()"></div>
<div class="setting">Accuracy <b>Maximum</b></div><button class="primary" style="width:100%;margin-top:15px" onclick="maxSettings()">Max speed and accuracy</button></div>
<div class="actions"><button class="primary" onclick="armFull()">Give full access</button><button class="danger" onclick="stopAll()">Emergency stop</button><button class="danger" onclick="checkUpdates()">Check for updates</button></div>
<footer><span>Compact card UI</span><span>Automatic dependencies</span><span>No API key</span><span>cursor.kilomene1960.workers.dev</span></footer>
</main></div><script>
async function post(path,body){const r=await fetch(path,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body||{})});return r.json()}
function setMode(el){document.querySelectorAll('.mode').forEach(b=>b.classList.remove('active'));el.classList.add('active')}
async function saveSettings(){const mouse=+mouseSpeed.value,typing=+typingSpeed.value,fps=+streamFps.value;mouseValue.textContent=mouse===100?'Maximum':mouse;keyboardValue.textContent=typing===100?'Maximum':typing;streamValue.textContent=fps+' fps';await post('/api/settings',{action_speed:'fastest',mouse_speed:mouse/20,typing_speed:typing/20,stream_fps:fps,frame_pump_fps:fps,accuracy_mode:'maximum'})}
async function maxSettings(){mouseSpeed.value=100;typingSpeed.value=100;streamFps.value=60;await saveSettings()}
async function armFull(){await post('/api/arm',{minutes:120,scope:'full',full_takeover:true,reason:'Zenas full access'});refresh()}
async function stopAll(){await post('/api/controller/interrupt',{reason:'Emergency stop',disarm:true});refresh()}
async function checkUpdates(){const r=await post('/api/controller/update_check',{});transcript.textContent=r.update_available?('Phoenix Vision '+r.latest+' is available. Installing needs your consent.'):(r.ok?('Phoenix Vision '+r.current+' is current.'):'Phoenix Vision could not check for updates right now.')}
async function refresh(){try{const s=await (await fetch('/api/state')).json();mode.textContent=s.full_takeover?'FULL TAKEOVER':(s.armed?s.armed_scope.toUpperCase():'DISARMED');frameAge.textContent='FRAME AGE '+(s.stream_stats?.last_frame_age_ms||0)+' MS · '+(s.published_controller?.health?.cursor?.label||'Ready')+' · '+(s.version||'');const mic=s.microphone||{};const received=s.audio_stream?.buffer?.received||0;audioState.textContent=mic.running?('Listening · '+received+' chunks'):(s.microphone_error?('Unavailable · '+s.microphone_error):'Continuous')}catch(e){}}
function startStream(){stream.src='/api/stream?seconds=3600&fps=30&width=1366&quality=78&retry='+Date.now()}
stream.onerror=()=>{frameAge.textContent='PREVIEW RECONNECTING';setTimeout(startStream,1000)};
startStream();refresh();setInterval(refresh,2000);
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
