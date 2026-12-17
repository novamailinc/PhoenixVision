#!/usr/bin/env python3
import argparse
import hmac
import json
import secrets
import threading
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HTML = r"""<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><meta name="csrf" content="__CSRF__"><title>Phoenix Vision</title><style>
*{box-sizing:border-box}body{margin:0;background:#111;color:#fff;font-family:system-ui,sans-serif;padding:18px}.card{max-width:760px;margin:auto;background:#000;border:1px solid #333;border-radius:20px;overflow:hidden}header{display:flex;justify-content:space-between;align-items:center;padding:15px 17px;border-bottom:1px solid #333}h1{font-size:23px;margin:0;letter-spacing:-.04em}.sub{color:#999;font-size:12px}.pill{background:#fff;color:#000;border-radius:999px;padding:7px 10px;font-size:10px;font-weight:900}main{padding:15px}.live{border:1px solid #333;border-radius:15px;overflow:hidden}.bar{display:flex;justify-content:space-between;padding:9px 12px;color:#aaa;font-size:10px;letter-spacing:.12em;border-bottom:1px solid #333}#stream{width:100%;aspect-ratio:16/9;object-fit:contain;background:#111;display:block}.modes{display:grid;grid-template-columns:repeat(5,1fr);gap:6px;margin-top:11px;text-align:center;font-size:10px}.mode{border:1px solid #444;border-radius:9px;padding:8px 2px;background:#000;color:#fff}.mode.active{background:#fff;color:#000;font-weight:900}.voice{background:#fff;color:#000;border-radius:15px;padding:15px;margin-top:11px}.voiceTop{display:flex;justify-content:space-between}.transcript{font-weight:800;line-height:1.45;margin-top:10px}.small{color:#666;font-size:11px;margin-top:7px}.panel{border:1px solid #333;border-radius:15px;padding:15px;margin-top:11px}.setting{margin-top:14px;font-size:12px}.setting b{float:right}.setting input{width:100%;accent-color:#fff}.actions{display:grid;grid-template-columns:1fr 1fr;gap:9px;margin-top:11px}button{border-radius:12px;padding:13px;font-weight:900;cursor:pointer}.primary{background:#fff;color:#000;border:0}.danger{background:#000;color:#fff;border:1px solid #555}footer{color:#999;font-size:11px;margin-top:13px;display:flex;justify-content:space-between;flex-wrap:wrap;gap:7px}.lanes{display:grid;grid-template-columns:repeat(2,1fr);gap:8px;margin-top:11px}.lane{border:1px solid #333;border-radius:11px;padding:11px;font-size:11px}.lane b{display:block;font-size:13px;margin-top:4px}
</style></head><body><div class="card"><header><div><h1>Phoenix Vision</h1><div class="sub">Entire computer. Live sight. Live voice.</div></div><span class="pill" id="mode">DISARMED</span></header><main>
<div class="live"><div class="bar"><span>LIVE ENTIRE DESKTOP</span><span id="frameAge">FRAME AGE CHECKING</span></div><img id="stream" alt="Live entire desktop"></div>
<div class="lanes"><div class="lane">Live visual stream<b id="visualState">Checking</b></div><div class="lane">Live audio stream<b id="audioState">Continuous</b></div><div class="lane">Agent perception and reasoning<b id="perceptionState">Checking</b></div><div class="lane">Computer actions<b id="actionState">Disarmed</b></div></div>
<div class="modes"><button class="mode" data-mode="dry" onclick="setMode(this)">Dry run</button><button class="mode" data-mode="background" onclick="setMode(this)">Background</button><button class="mode" data-mode="drive" onclick="setMode(this)">Drive</button><button class="mode" data-mode="guide" onclick="setMode(this)">Guide</button><button class="mode" data-mode="full" onclick="setMode(this)">Full takeover</button></div>
<div class="voice"><div class="voiceTop"><b>Live voice</b><span id="voiceState">CHECKING</span></div><div class="transcript" id="transcript">Waiting for live state.</div><div class="small">Partial speech prepares. Final speech executes. Audio tokens stream continuously.</div></div>
<div class="panel"><div style="display:flex;justify-content:space-between"><b>Speed settings</b><span class="pill">MAX</span></div>
<div class="setting">Action speed <b id="actionValue">Fastest</b><input id="actionSpeed" type="range" min="1" max="3" value="3" oninput="saveSettings()"></div>
<div class="setting">Mouse sensitivity <b id="mouseValue">Maximum</b><input id="mouseSpeed" type="range" min="1" max="100" value="100" oninput="saveSettings()"></div>
<div class="setting">Keyboard speed <b id="keyboardValue">Maximum</b><input id="typingSpeed" type="range" min="1" max="100" value="100" oninput="saveSettings()"></div>
<div class="setting">Stream speed <b id="streamValue">60 fps</b><input id="streamFps" type="range" min="5" max="60" value="60" oninput="saveSettings()"></div>
<div class="setting">Accuracy <b>Maximum</b></div><button class="primary" style="width:100%;margin-top:15px" onclick="maxSettings()">Max speed and accuracy</button></div>
<div class="actions"><button class="primary" onclick="armFull()">Give full access</button><button class="danger" onclick="stopAll()">Emergency stop</button><button class="danger" onclick="checkUpdates()">Check for updates</button></div>
<footer><span>Compact card UI</span><span>Automatic dependencies</span><span>No API key</span><span>cursor.kilomene1960.workers.dev</span></footer>
</main></div><script>
const csrf=document.querySelector('meta[name="csrf"]').content;
async function post(path,body){const r=await fetch(path,{method:'POST',headers:{'Content-Type':'application/json','X-Phoenix-CSRF':csrf},body:JSON.stringify(body||{})});const data=await r.json().catch(()=>({ok:false,error:'bad response'}));if(!r.ok||data.ok===false)throw new Error(data.error||('request failed '+r.status));return data}
let currentMode='guide';
async function setMode(el){const previous=currentMode;try{await post('/api/settings',{audio_mode:el.dataset.mode});currentMode=el.dataset.mode;document.querySelectorAll('.mode').forEach(b=>b.classList.toggle('active',b===el));transcript.textContent='Mode confirmed: '+el.textContent}catch(e){transcript.textContent='Mode change failed: '+e.message;document.querySelectorAll('.mode').forEach(b=>b.classList.toggle('active',b.dataset.mode===previous))}}
async function saveSettings(){const mouse=+mouseSpeed.value,typing=+typingSpeed.value,fps=+streamFps.value,action=+actionSpeed.value;const names={1:'deliberate',2:'balanced',3:'fastest'};actionValue.textContent=names[action];mouseValue.textContent=mouse===100?'Maximum':mouse;keyboardValue.textContent=typing===100?'Maximum':typing;streamValue.textContent=fps+' fps';try{await post('/api/settings',{action_speed:names[action],mouse_speed:mouse/20,typing_speed:typing/20,stream_fps:fps,frame_pump_fps:fps,accuracy_mode:'maximum'});startStream()}catch(e){transcript.textContent='Settings save failed: '+e.message;refresh()}}
async function maxSettings(){actionSpeed.value=3;mouseSpeed.value=100;typingSpeed.value=100;streamFps.value=60;await saveSettings()}
async function armFull(){try{await post('/api/arm',{minutes:120,scope:'full',full_takeover:true,reason:'Zenas full access'});transcript.textContent='Full access armed.'}catch(e){transcript.textContent='Arm failed: '+e.message}refresh()}
async function stopAll(){try{await post('/api/disarm',{reason:'Emergency stop'});transcript.textContent='Emergency stop confirmed. Disarmed.'}catch(e){transcript.textContent='Emergency stop failed: '+e.message}refresh()}
async function checkUpdates(){try{const r=await post('/api/controller/update_check',{});transcript.textContent=r.update_available?('Phoenix Vision '+r.latest+' is available. Installing needs your consent.'):('Phoenix Vision '+r.current+' is current.')}catch(e){transcript.textContent='Update check failed: '+e.message}}
async function refresh(){try{const r=await fetch('/api/state');if(!r.ok)throw new Error('state '+r.status);const s=await r.json();mode.textContent=s.full_takeover?'FULL TAKEOVER':(s.armed?s.armed_scope.toUpperCase():'DISARMED');frameAge.textContent='FRAME AGE '+(s.stream_stats?.last_frame_age_ms||0)+' MS · '+(s.published_controller?.health?.cursor?.label||'Ready')+' · '+(s.version||'');const mic=s.microphone||{};const received=s.audio_stream?.buffer?.received||0;const observed=s.settings?.observation_enabled;audioState.textContent=!observed?'Observation off':mic.running?('Listening · '+received+' chunks'):(s.microphone_error?('Unavailable · '+s.microphone_error):'Starting');voiceState.textContent=mic.running?'● LISTENING':'○ NOT LISTENING';visualState.textContent=observed?('Continuous · '+(s.stream_stats?.frames_sent||0)+' frames'):'Observation off';perceptionState.textContent=s.armed?'Armed':'Observation only';actionState.textContent=s.armed?'Overlapping':'Disarmed';currentMode=s.settings?.audio_mode||'guide';document.querySelectorAll('.mode').forEach(b=>b.classList.toggle('active',b.dataset.mode===currentMode))}catch(e){mode.textContent='UNAVAILABLE';frameAge.textContent='ENGINE UNAVAILABLE';visualState.textContent='Unavailable';audioState.textContent='Unavailable';voiceState.textContent='○ UNAVAILABLE';transcript.textContent='Phoenix Vision engine unavailable: '+e.message}}
function startStream(){const fps=+streamFps.value||30;stream.src='/api/stream?seconds=3600&fps='+fps+'&width=1366&quality=78&retry='+Date.now()}
stream.onerror=()=>{frameAge.textContent='PREVIEW RECONNECTING';setTimeout(startStream,1000)};
startStream();refresh();setInterval(refresh,2000);
</script></body></html>"""



ALLOWED_GET = {
    "/state", "/windows", "/elements", "/find", "/active",
    "/elements_diff", "/settings", "/context", "/tile_delta",
    "/frame_delta", "/stream", "/audio_tokens", "/voice_stream",
    "/agent/state", "/agent/outbound", "/microphone_state",
    "/visual_state", "/concurrent_state", "/controller_state",
    "/controller/tray", "/temporal", "/visual_stream",
    "/audio_stream", "/frame", "/health",
}
ALLOWED_POST = {
    "/arm", "/disarm", "/stop", "/action", "/batch", "/speak",
    "/listen", "/privacy", "/overlay", "/wait_change", "/settings",
    "/browser", "/assert", "/verify_target", "/calibration",
    "/frame_pump/start", "/frame_pump/stop", "/speak/interrupt",
    "/draw", "/point", "/visual_crop", "/temporal_mark", "/intent",
    "/plan_cancel", "/concurrent/start", "/concurrent/stop",
    "/concurrent/instruction", "/concurrent/action",
    "/concurrent/interrupt", "/controller/instruction",
    "/controller/action", "/controller/interrupt",
    "/controller/heartbeat", "/controller/update_check",
    "/controller/relay_health", "/agent/message",
    "/agent/observation", "/clear_overlay", "/microphone/start",
    "/microphone/stop", "/audio/interface", "/playback/enqueue",
    "/playback/flush", "/isolation/start", "/isolation/launch",
    "/isolation/windows", "/isolation/stop",
}
LOCAL_HOSTS = {"127.0.0.1", "localhost", "::1"}


def make_console_handler(bridge, token, csrf_token):
    semaphore = threading.BoundedSemaphore(32)

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format, *values):
            pass

        def _send_json(self, status, payload):
            body = json.dumps(payload).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def _local_host(self):
            host = self.headers.get("Host", "")
            name = host.rsplit(":", 1)[0].strip("[]").lower() \
                if host.count(":") <= 1 else host.strip("[]").lower()
            return name in LOCAL_HOSTS

        def _origin_ok(self):
            origin = self.headers.get("Origin")
            if not origin:
                return True
            parsed = urllib.parse.urlparse(origin)
            return parsed.hostname in LOCAL_HOSTS

        def do_GET(self):
            if not self._local_host():
                self._send_json(403, {"ok": False, "error": "bad host"})
                return
            if self.path == "/":
                body = HTML.replace("__CSRF__", csrf_token).encode()
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                self.send_header("X-Content-Type-Options", "nosniff")
                self.end_headers()
                self.wfile.write(body)
                return
            self.proxy()

        def do_POST(self):
            if not self._local_host() or not self._origin_ok():
                self._send_json(403, {"ok": False,
                                      "error": "cross origin refused"})
                return
            supplied = self.headers.get("X-Phoenix-CSRF", "")
            if not hmac.compare_digest(supplied, csrf_token):
                self._send_json(403, {"ok": False,
                                      "error": "csrf refused"})
                return
            if "application/json" not in \
                    self.headers.get("Content-Type", ""):
                self._send_json(415, {"ok": False,
                                      "error": "json required"})
                return
            self.proxy()

        def proxy(self):
            parsed = urllib.parse.urlparse(self.path)
            if not parsed.path.startswith("/api/"):
                self._send_json(404, {"ok": False, "error": "not found"})
                return
            route = parsed.path[4:]
            allowed = ALLOWED_GET if self.command == "GET" else ALLOWED_POST
            if route not in allowed:
                self._send_json(404, {"ok": False,
                                      "error": "route not allowed"})
                return
            if not semaphore.acquire(blocking=False):
                self._send_json(503, {"ok": False, "error": "busy"})
                return
            try:
                length = int(self.headers.get("Content-Length", "0"))
                if length < 0 or length > 2 * 1024 * 1024:
                    self._send_json(413, {"ok": False,
                                          "error": "body too large"})
                    return
                data = self.rfile.read(length) if length else None
                request = urllib.request.Request(
                    bridge + route + (
                        "?" + parsed.query if parsed.query else ""),
                    data=data,
                    method=self.command,
                    headers={
                        "Authorization": "Bearer " + token,
                        "Content-Type": "application/json",
                    },
                )
                timeout = 3700 if route in ("/stream", "/voice_stream",
                                            "/visual_stream",
                                            "/audio_stream") else 60
                try:
                    with urllib.request.urlopen(
                            request, timeout=timeout) as response:
                        self.send_response(response.status)
                        for key, value in response.headers.items():
                            if key.lower() in (
                                    "content-type", "cache-control",
                                    "x-phoenix-metadata"):
                                self.send_header(key, value)
                        self.end_headers()
                        while True:
                            chunk = response.read(65536)
                            if not chunk:
                                break
                            self.wfile.write(chunk)
                            self.wfile.flush()
                except urllib.error.HTTPError as exc:
                    body = exc.read()
                    self.send_response(exc.code)
                    self.send_header(
                        "Content-Type",
                        exc.headers.get("Content-Type",
                                        "application/json"))
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                except (BrokenPipeError, ConnectionResetError):
                    return
                except Exception as exc:
                    self._send_json(502, {"ok": False,
                                          "error": str(exc)})
            finally:
                semaphore.release()

    return Handler


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8766)
    parser.add_argument("--bridge", default="http://127.0.0.1:8765")
    parser.add_argument("--token-file", required=True)
    args = parser.parse_args()
    token = Path(args.token_file).read_text(encoding="utf-8-sig").strip()
    csrf_token = secrets.token_urlsafe(32)
    handler = make_console_handler(args.bridge, token, csrf_token)
    print(json.dumps({"ok": True,
                      "console": f"http://{args.host}:{args.port}"}))
    server = ThreadingHTTPServer((args.host, args.port), handler)
    server.daemon_threads = True
    server.serve_forever()


if __name__ == "__main__":
    main()
