#!/usr/bin/env python3
import json, os, secrets, subprocess, sys, time, urllib.request, webbrowser
from pathlib import Path

ROOT = Path(os.environ.get('LOCALAPPDATA', Path.home())) / 'PhoenixVision'
DATA = ROOT / 'data'
RELAY = 'https://cursor.kilomene1960.workers.dev'

def ensure_files():
    DATA.mkdir(parents=True, exist_ok=True)
    token = DATA / 'token.txt'
    if not token.exists(): token.write_text(secrets.token_urlsafe(32), encoding='ascii')
    privacy = DATA / 'privacy.json'
    if not privacy.exists(): privacy.write_text('{"zones":[],"blocked_window_terms":[]}', encoding='ascii')
    settings = DATA / 'settings.json'
    if not settings.exists(): settings.write_text(json.dumps({'action_speed':'fastest','mouse_speed':5,'typing_speed':5,'voice_muted':False,'custom_instructions':'','frame_pump_fps':60,'stream_fps':60,'stream_width':1366,'stream_quality':78,'stream_delta':True,'voice_chunk_seconds':1.5,'full_takeover':False,'accuracy_mode':'maximum'}), encoding='ascii')
    gate = DATA / 'cloudflare_gate.txt'
    if not gate.exists():
        print('Phoenix Vision pairing')
        code = input('Enter the one time pairing code from Phoenix: ').strip()
        req = urllib.request.Request(RELAY + '/pair/redeem', data=json.dumps({'code':code}).encode(), headers={'Content-Type':'application/json','User-Agent':'Mozilla/5.0 PhoenixVision/1.0'})
        with urllib.request.urlopen(req, timeout=30) as response:
            result = json.loads(response.read())
        gate.write_text(result['gate'], encoding='ascii')
    return token, gate

def run_mode(mode):
    if mode == 'engine':
        sys.path.insert(0, str(Path(__file__).parent / 'engine'))
        import phoenixvision
        return phoenixvision.main(['serve','--backend','auto','--host','127.0.0.1','--port','8765','--token-file',str(DATA/'token.txt'),'--audit',str(DATA/'audit.jsonl'),'--stop-file',str(DATA/'STOP'),'--privacy-file',str(DATA/'privacy.json'),'--settings-file',str(DATA/'settings.json'),'--browser-profile',str(DATA/'browser-profile'),'--pid-file',str(DATA/'phoenixvision.pid')])
    if mode == 'console':
        import phoenix_console
        sys.argv = [sys.argv[0],'--host','127.0.0.1','--port','8766','--bridge','http://127.0.0.1:8765','--token-file',str(DATA/'token.txt')]
        return phoenix_console.main()
    if mode == 'agent':
        sys.path.insert(0, str(Path(__file__).parent / 'cloudflare'))
        import agent
        sys.argv = [sys.argv[0],'--relay','wss://cursor.kilomene1960.workers.dev','--token-file',str(DATA/'cloudflare_gate.txt'),'--engine-token-file',str(DATA/'token.txt')]
        return agent.main()

def main():
    if len(sys.argv) > 1 and sys.argv[1] in ('engine','console','agent'):
        DATA.mkdir(parents=True, exist_ok=True)
        return run_mode(sys.argv[1])
    ensure_files()
    stop = DATA / 'STOP'
    if stop.exists(): stop.unlink()
    exe = sys.executable
    flags = subprocess.CREATE_NO_WINDOW if os.name == 'nt' else 0
    processes = [subprocess.Popen([exe, mode], creationflags=flags) for mode in ('engine','console','agent')]
    time.sleep(3)
    webbrowser.open('http://127.0.0.1:8766')
    print('Phoenix Vision is running. Entire Windows computer. Gated relay connected.')
    print('Keep this window open. Press Ctrl C to stop.')
    try:
        while all(p.poll() is None for p in processes): time.sleep(2)
    except KeyboardInterrupt:
        pass
    finally:
        for p in processes:
            if p.poll() is None: p.terminate()
if __name__ == '__main__':
    main()
