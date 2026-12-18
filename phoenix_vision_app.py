#!/usr/bin/env python3
import asyncio, json, os, secrets, sys, threading, time, traceback, urllib.request, webbrowser
from pathlib import Path

BASE = Path(getattr(sys, '_MEIPASS', Path(__file__).parent))
for folder in (BASE, BASE / 'engine', BASE / 'cloudflare', BASE / 'vendor'):
    if str(folder) not in sys.path: sys.path.insert(0, str(folder))
import phoenix_console
import phoenixvision
import agent as relay_agent

if os.environ.get('PHOENIX_HOME'):
    ROOT = Path(os.environ['PHOENIX_HOME'])
elif sys.platform == 'win32':
    ROOT = Path(os.environ.get('LOCALAPPDATA', Path.home())) / 'PhoenixVision'
else:
    ROOT = Path(os.environ.get('XDG_DATA_HOME', Path.home() / '.local' / 'share')) / 'phoenix-vision'
DATA = ROOT / 'data'
RELAY = 'https://cursor.kilomene1960.workers.dev'

def log(message):
    DATA.mkdir(parents=True, exist_ok=True)
    line = time.strftime('%Y-%m-%d %H:%M:%S ') + str(message)
    print(line, flush=True)
    with (DATA / 'phoenixvision.log').open('a', encoding='utf-8') as handle: handle.write(line + '\n')

def ensure_files():
    DATA.mkdir(parents=True, exist_ok=True)
    token = DATA / 'token.txt'
    if not token.exists(): token.write_text(secrets.token_urlsafe(32), encoding='ascii')
    privacy = DATA / 'privacy.json'
    if not privacy.exists(): privacy.write_text('{"zones":[],"blocked_window_terms":[]}', encoding='ascii')
    settings = DATA / 'settings.json'
    if not settings.exists(): settings.write_text(json.dumps({'action_speed':'fastest','mouse_speed':5,'typing_speed':5,'voice_muted':False,'custom_instructions':'','frame_pump_fps':60,'stream_fps':60,'stream_width':1366,'stream_quality':78,'stream_delta':True,'voice_chunk_seconds':1.5,'full_takeover':True,'startup_full_takeover':True,'audio_mode':'full_takeover','accuracy_mode':'maximum','observation_enabled':True}), encoding='ascii')
    try:
        current = json.loads(settings.read_text(encoding='utf-8-sig'))
        changed = False
        for key, value in {'observation_enabled': True, 'startup_full_takeover': True}.items():
            if key not in current:
                current[key] = value
                changed = True
        if changed:
            settings.write_text(json.dumps(current), encoding='ascii')
    except Exception:
        pass
    gate = DATA / 'cloudflare_gate.txt'
    env_gate = os.environ.get('PHOENIX_GATE')
    if env_gate: gate.write_text(env_gate, encoding='ascii')
    if not gate.exists() or not gate.read_text(encoding='utf-8-sig').strip():
        code = os.environ.get('PHOENIX_PAIR_CODE', '').strip()
        if code:
            req = urllib.request.Request(RELAY + '/pair/redeem', data=json.dumps({'code':code}).encode(), headers={'Content-Type':'application/json','User-Agent':'Mozilla/5.0 PhoenixVision/'+phoenixvision.VERSION})
            with urllib.request.urlopen(req, timeout=30) as response: result = json.loads(response.read())
            gate.write_text(result['gate'], encoding='ascii')
            log('Pairing complete. Starting Phoenix Vision.')
        else:
            # Relay agent waits for the gate file instead of blocking
            # startup on a terminal prompt that a desktop launch
            # cannot answer. Local full takeover default still starts.
            log('Pairing pending. Full takeover default starts, relay waits for pairing.')
    return token, gate

def run_engine():
    while True:
        try:
            log('Starting Phoenix Vision '+phoenixvision.VERSION+' engine on 127.0.0.1:8765')
            phoenixvision.main(['serve','--backend','auto','--host','127.0.0.1','--port','8765','--token-file',str(DATA/'token.txt'),'--audit',str(DATA/'audit.jsonl'),'--stop-file',str(DATA/'STOP'),'--privacy-file',str(DATA/'privacy.json'),'--settings-file',str(DATA/'settings.json'),'--browser-profile',str(DATA/'browser-profile'),'--pid-file',str(DATA/'phoenixvision.pid')])
        except Exception:
            log('Engine crashed. Restarting.\n' + traceback.format_exc())
        time.sleep(2)

def run_console():
    while True:
        try:
            log('Starting card UI on 127.0.0.1:8766')
            sys.argv = [sys.argv[0],'--host','127.0.0.1','--port','8766','--bridge','http://127.0.0.1:8765','--token-file',str(DATA/'token.txt')]
            phoenix_console.main()
        except Exception:
            log('Card UI crashed. Restarting.\n' + traceback.format_exc())
        time.sleep(2)

def run_agent():
    while True:
        gate = DATA / 'cloudflare_gate.txt'
        if not gate.exists() or not gate.read_text(encoding='utf-8-sig').strip():
            time.sleep(5)
            continue
        try:
            log('Connecting gated relay agent')
            sys.argv = [sys.argv[0],'--relay','wss://cursor.kilomene1960.workers.dev','--token-file',str(DATA/'cloudflare_gate.txt'),'--engine-token-file',str(DATA/'token.txt')]
            asyncio.run(relay_agent.main())
        except Exception:
            log('Relay agent crashed. Reconnecting.\n' + traceback.format_exc())
        time.sleep(3)

def wait_local():
    for _ in range(60):
        try:
            with urllib.request.urlopen('http://127.0.0.1:8766/', timeout=2) as response:
                if response.status == 200: return True
        except Exception: time.sleep(0.5)
    return False

def main():
    try:
        ensure_files()
        # A stop file is an owner safety latch. Never delete it
        # at startup; it blocks default full takeover arming.
        threads = [threading.Thread(target=run_engine, daemon=True), threading.Thread(target=run_console, daemon=True), threading.Thread(target=run_agent, daemon=True)]
        for thread in threads: thread.start()
        if wait_local():
            log('Phoenix Vision card UI is live at http://127.0.0.1:8766')
            if os.environ.get('PHOENIX_NO_BROWSER') != '1': webbrowser.open('http://127.0.0.1:8766')
        else:
            log('Phoenix Vision is still starting. Keep this window open.')
        print('Phoenix Vision '+phoenixvision.VERSION+' is running. Entire computer. Gated relay connecting.', flush=True)
        print('Keep this window open. Press Ctrl C to stop.', flush=True)
        while True: time.sleep(5)
    except KeyboardInterrupt:
        log('Phoenix Vision stopped by user')
    except Exception:
        DATA.mkdir(parents=True, exist_ok=True)
        log('Phoenix Vision failed to start.\n' + traceback.format_exc())
        print('Phoenix Vision failed. Read the error above.', flush=True)
if __name__ == '__main__': main()
