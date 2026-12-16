export class Relay {
  constructor(state, env) { this.state = state; this.env = env; this.agent = null; this.pending = new Map(); this.latestFrame = null; this.latestAudio = null; this.frameCount = 0; this.audioCount = 0; }
  async fetch(request) { try { return await this.handle(request); } catch (e) { return Response.json({ok:false,error:String(e && e.stack || e)},{status:500}); } }
  async handle(request) {
    const url = new URL(request.url);
    if (url.pathname === '/agent') {
      if (request.headers.get('upgrade') !== 'websocket') return new Response('websocket required', {status: 426});
      const pair = new WebSocketPair(); const client = pair[0]; const server = pair[1]; server.accept();
      this.agent = server;
      server.addEventListener('message', event => {
        try {
          const msg = JSON.parse(event.data);
          if (msg.type === 'frame') { this.latestFrame = msg; this.frameCount++; return; }
          if (msg.type === 'audio_tokens') { this.latestAudio = msg; this.audioCount++; return; }
          if (msg.id && this.pending.has(msg.id)) { this.pending.get(msg.id)(msg); this.pending.delete(msg.id); }
        } catch {}
      });
      server.addEventListener('close', () => { if (this.agent === server) this.agent = null; });
      return new Response(null, {status: 101, webSocket: client});
    }
    if (url.pathname === '/pair/create' && request.method === 'POST') {
      const code = String(Math.floor(100000 + Math.random() * 900000));
      await this.state.storage.put('pair:' + code, Date.now() + 600000);
      return Response.json({ok:true, code, expires_minutes:10});
    }
    if (url.pathname === '/pair/redeem' && request.method === 'POST') {
      const data = await request.json().catch(() => ({}));
      const expiry = await this.state.storage.get('pair:' + String(data.code || ''));
      if (!expiry || expiry < Date.now()) return Response.json({ok:false,error:'pairing code expired'},{status:401});
      await this.state.storage.delete('pair:' + String(data.code));
      return Response.json({ok:true, gate:this.env.PHOENIX_GATE});
    }
    if (url.pathname === '/health') return Response.json({ok: true, agent_connected: !!this.agent, latest_frame: !!this.latestFrame, latest_audio: !!this.latestAudio, frame_count: this.frameCount, audio_count: this.audioCount, lanes: ['live_visual_stream','live_audio_stream','agent_perception_reasoning','computer_actions'], overlap: true});
    if (url.pathname === '/latest-audio') { if (!this.latestAudio) return Response.json({ok:false,error:'no audio yet'},{status:404}); return Response.json(this.latestAudio); }
    if (url.pathname === '/perception') return Response.json({ok:true,agent_connected:!!this.agent,frame:this.latestFrame,audio:this.latestAudio,frame_count:this.frameCount,audio_count:this.audioCount,overlap:true});
    if (url.pathname === '/latest-frame') {
      if (!this.latestFrame) return Response.json({ok:false,error:'no frame yet'},{status:404});
      return Response.json(this.latestFrame);
    }
    if (!this.agent) return Response.json({ok:false,error:'Phoenix Vision PC agent is offline'},{status:503});
    const id = crypto.randomUUID();
    const body = request.method === 'GET' ? null : await request.text();
    const payload = {id, method: request.method, path: url.pathname + url.search, body, content_type: request.headers.get('content-type')};
    const result = await new Promise(resolve => {
      this.pending.set(id, resolve);
      this.agent.send(JSON.stringify(payload));
      setTimeout(() => { if (this.pending.has(id)) { this.pending.delete(id); resolve({status:504, body: JSON.stringify({ok:false,error:'agent timeout'}), content_type:'application/json'}); } }, 30000);
    });
    return new Response(result.body || '', {status: result.status || 200, headers: {'content-type': result.content_type || 'application/json'}});
  }
}
export default {
  async fetch(request, env) {
    const url = new URL(request.url);
    const auth = request.headers.get('authorization') || '';
    const token = url.searchParams.get('token') || '';
    if (url.pathname === '/pair/redeem') { const id = env.RELAY.idFromName('phoenix-vision'); return env.RELAY.get(id).fetch(request); }
    if (auth !== 'Bearer ' + env.PHOENIX_GATE && token !== env.PHOENIX_GATE) {
      return new Response('Phoenix Vision gated. Access denied.', {status: 401, headers: {'content-type':'text/plain'}});
    }
    const id = env.RELAY.idFromName('phoenix-vision');
    return env.RELAY.get(id).fetch(request);
  }
};
