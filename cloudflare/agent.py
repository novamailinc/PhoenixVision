#!/usr/bin/env python3
import argparse, asyncio, base64, json, urllib.request
from pathlib import Path
import websockets

async def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--relay', required=True)
    parser.add_argument('--token-file', required=True)
    parser.add_argument('--local', default='http://127.0.0.1:8766')
    parser.add_argument('--engine-token-file', required=True)
    args = parser.parse_args()
    gate = Path(args.token_file).read_text(encoding='utf-8-sig').strip()
    engine_token = Path(args.engine_token_file).read_text(encoding='utf-8-sig').strip()
    headers = {'Authorization': 'Bearer ' + gate, 'User-Agent': 'Mozilla/5.0 PhoenixVision/1.0'}
    engine_headers = {'Authorization': 'Bearer ' + engine_token, 'User-Agent': 'Mozilla/5.0 PhoenixVision/1.0'}
    async with websockets.connect(args.relay.rstrip('/') + '/agent', additional_headers=headers, ping_interval=10, ping_timeout=20) as ws:
        async def frames():
            backoff = 1
            while True:
                try:
                    req = urllib.request.Request('http://127.0.0.1:8765/frame?format=jpeg&quality=72&max_width=1280', headers=engine_headers)
                    with urllib.request.urlopen(req, timeout=10) as response:
                        data = response.read()
                    await ws.send(json.dumps({'type':'frame','format':'jpeg','data':base64.b64encode(data).decode()}))
                    backoff = 1
                except Exception:
                    await asyncio.sleep(backoff)
                    backoff = min(15, backoff * 2)
                    continue
                await asyncio.sleep(0.05)
        async def audio_tokens():
            backoff = 1
            while True:
                try:
                    req = urllib.request.Request('http://127.0.0.1:8765/audio_tokens?seconds=2&require_wake=0', headers=engine_headers)
                    with urllib.request.urlopen(req, timeout=10) as response:
                        payload = json.loads(response.read())
                    tokens = payload.get('tokens') or []
                    if tokens:
                        await ws.send(json.dumps({
                            'type': 'audio_tokens',
                            'tokens': tokens,
                            'count': len(tokens),
                            'transport': payload.get('transport', 'pcm_stream'),
                            'microphone': payload.get('microphone'),
                            'acoustic_features_are_speech_tokens': False,
                        }))
                        backoff = 1
                    elif not payload.get('available'):
                        # Microphone missing or muted. Exact error rides
                        # in payload, back off instead of polling spam.
                        await asyncio.sleep(backoff)
                        backoff = min(30, backoff * 2)
                    else:
                        await asyncio.sleep(0.25)
                except Exception:
                    await asyncio.sleep(backoff)
                    backoff = min(30, backoff * 2)
        task = asyncio.create_task(frames())
        audio_task = asyncio.create_task(audio_tokens())
        try:
            async for raw in ws:
                msg = json.loads(raw)
                if not msg.get('id'):
                    continue
                try:
                    data = msg.get('body').encode() if msg.get('body') else None
                    req = urllib.request.Request(args.local + msg['path'], data=data, method=msg['method'], headers={'Content-Type': msg.get('content_type') or 'application/json'})
                    with urllib.request.urlopen(req, timeout=25) as response:
                        body = response.read().decode(errors='replace')
                        await ws.send(json.dumps({'id':msg['id'],'status':response.status,'body':body,'content_type':response.headers.get('content-type','application/json')}))
                except Exception as exc:
                    await ws.send(json.dumps({'id':msg['id'],'status':502,'body':json.dumps({'ok':False,'error':str(exc)}),'content_type':'application/json'}))
        finally:
            task.cancel(); audio_task.cancel()
if __name__ == '__main__':
    asyncio.run(main())
