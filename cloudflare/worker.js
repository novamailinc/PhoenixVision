const PAIR_TTL_MS = 10 * 60 * 1000;
const RATE_WINDOW_MS = 10 * 60 * 1000;
const FRAME_STALE_MS = 5000;
const AUDIO_STALE_MS = 10000;
const PENDING_TIMEOUT_MS = 30000;
const MAX_BODY_BYTES = 1024 * 1024;
const MAX_FRAME_CHARS = 8 * 1024 * 1024;
const MAX_AUDIO_TOKENS = 1000;
const VOICE_TTL_MS = 12 * 60 * 60 * 1000;
const VAULT_SETUP_TTL_MS = 15 * 60 * 1000;
const VAULT_PBKDF2_ITERATIONS = 50000;
const VAULT_LOCKOUT_MS = 15 * 60 * 1000;
const MAX_VOICE_PCM_CHARS = 200000;
const MAX_TRANSCRIPT_EVENTS = 200;
const MAX_TRANSCRIPT_TEXT_CHARS = 4000;

const GET_ENGINE_ROUTES = [
  '/health', '/state', '/windows', '/elements', '/find', '/active',
  '/elements_diff', '/settings', '/context', '/tile_delta', '/frame_delta',
  '/audio_tokens', '/agent/state', '/agent/outbound', '/microphone_state',
  '/visual_state', '/concurrent_state', '/controller_state', '/controller/tray',
  '/transcript_events',
  '/temporal', '/frame',
];

// Arm and settings stay local. The relay can disarm and stop, and
// it can act only inside a session Zenas armed on the computer in
// a mode Zenas chose there. It can never arm itself or leave
// guide or dry run by changing settings through the relay.
const POST_ENGINE_ROUTES = [
  '/disarm', '/stop', '/action', '/batch', '/speak', '/listen',
  '/privacy', '/overlay', '/wait_change', '/browser', '/assert',
  '/verify_target', '/calibration', '/frame_pump/start', '/frame_pump/stop',
  '/speak/interrupt', '/draw', '/point', '/visual_crop', '/temporal_mark',
  '/intent', '/plan_cancel', '/concurrent/start', '/concurrent/stop',
  '/concurrent/instruction', '/concurrent/action', '/concurrent/interrupt',
  '/controller/instruction', '/controller/action', '/controller/interrupt',
  '/controller/heartbeat', '/controller/update_check',
  '/controller/relay_health', '/agent/message', '/agent/observation',
  '/transcript_ack', '/clear_overlay',
];

const FORWARDED_ROUTES = new Map();
function addForwardedRoute(method, path) {
  if (!FORWARDED_ROUTES.has(path)) FORWARDED_ROUTES.set(path, new Set());
  FORWARDED_ROUTES.get(path).add(method);
}
addForwardedRoute('GET', '/');
for (const route of GET_ENGINE_ROUTES) addForwardedRoute('GET', '/api' + route);
for (const route of POST_ENGINE_ROUTES) addForwardedRoute('POST', '/api' + route);

const OWN_ROUTES = new Map([
  ['/agent', new Set(['GET'])],
  ['/pair/create', new Set(['POST'])],
  ['/pair/redeem', new Set(['POST'])],
  ['/health', new Set(['GET'])],
  ['/latest-frame', new Set(['GET'])],
  ['/latest-audio', new Set(['GET'])],
  ['/transcript-events', new Set(['GET'])],
  ['/perception', new Set(['GET'])],
  ['/voice', new Set(['GET'])],
  ['/voice/setup/begin', new Set(['POST'])],
  ['/voice/setup/complete', new Set(['POST'])],
  ['/voice/setup/reset', new Set(['POST'])],
  ['/voice/login', new Set(['POST'])],
  ['/voice/logout', new Set(['POST'])],
  ['/voice/vault-state', new Set(['GET'])],
  ['/voice/audio', new Set(['POST'])],
  ['/voice/state', new Set(['GET'])],
]);

const QUERY_CREDENTIAL_KEYS = [
  'token', 'access_token', 'gate', 'authorization', 'api_key', 'password',
];

function jsonResponse(payload, status = 200, extraHeaders = {}) {
  return Response.json(payload, {
    status,
    headers: {'cache-control': 'no-store', ...extraHeaders},
  });
}

function base64Url(bytes) {
  let binary = '';
  for (const byte of bytes) binary += String.fromCharCode(byte);
  return btoa(binary).replaceAll('+', '-').replaceAll('/', '_').replaceAll('=', '');
}

async function sha256Hex(text) {
  const digest = await crypto.subtle.digest(
    'SHA-256', new TextEncoder().encode(text));
  return [...new Uint8Array(digest)]
    .map(byte => byte.toString(16).padStart(2, '0')).join('');
}

async function timingSafeEqualText(left, right) {
  const encoder = new TextEncoder();
  const [leftDigest, rightDigest] = await Promise.all([
    crypto.subtle.digest('SHA-256', encoder.encode(String(left))),
    crypto.subtle.digest('SHA-256', encoder.encode(String(right))),
  ]);
  const leftBytes = new Uint8Array(leftDigest);
  const rightBytes = new Uint8Array(rightDigest);
  let difference = leftBytes.length ^ rightBytes.length;
  for (let index = 0; index < leftBytes.length; index++) {
    difference |= leftBytes[index] ^ rightBytes[index];
  }
  return difference === 0;
}


function bytesToHex(bytes){return [...bytes].map(b=>b.toString(16).padStart(2,'0')).join('')}
function hexToBytes(hex){const out=new Uint8Array(hex.length/2);for(let i=0;i<out.length;i++)out[i]=parseInt(hex.slice(i*2,i*2+2),16);return out}
async function passwordVerifier(password,saltHex,iterations){
  const key=await crypto.subtle.importKey('raw',new TextEncoder().encode(password),'PBKDF2',false,['deriveBits']);
  const bits=await crypto.subtle.deriveBits({name:'PBKDF2',hash:'SHA-256',salt:hexToBytes(saltHex),iterations},key,256);
  return bytesToHex(new Uint8Array(bits));
}
function hasQueryCredential(url) {
  return QUERY_CREDENTIAL_KEYS.some(key => url.searchParams.has(key));
}

function clientIdentity(request) {
  const direct = request.headers.get('cf-connecting-ip');
  if (direct) return direct;
  const forwarded = request.headers.get('x-forwarded-for');
  if (forwarded) return forwarded.split(',')[0].trim();
  return 'unknown';
}

function relayError(status, message) {
  const error = new Error(message);
  error.status = status;
  return error;
}

export class Relay {
  constructor(state, env) {
    this.state = state;
    this.env = env;
    this.agent = null;
    this.pending = new Map();
    this.latestFrame = null;
    this.latestAudio = null;
    this.frameCount = 0;
    this.audioCount = 0;
    this.lastFrameSequence = 0;
    this.lastAudioSequence = 0;
    this.pairQueue = Promise.resolve();
    this.latestPhoneAudio = null;
    this.phoneAudioCount = 0;
    this.phoneSpeechChunks = 0;
    this.relayStats = {};
    this.transcriptQueue = null;
    this.transcriptWriteQueue = Promise.resolve();
    this.streamRejections = {frame_stale:0,frame_future:0,frame_sequence:0,frame_invalid:0,audio_stale:0,audio_future:0,audio_sequence:0,audio_invalid:0};
  }

  async fetch(request) {
    try {
      return await this.handle(request);
    } catch (error) {
      const status = Number(error && error.status) || 500;
      const message = status === 500
        ? 'relay request failed'
        : String(error && error.message || error);
      return jsonResponse({ok: false, error: message}, status);
    }
  }

  withPairLock(work) {
    const run = this.pairQueue.then(work, work);
    this.pairQueue = run.catch(() => {});
    return run;
  }

  async checkRate(scope, identity, limit) {
    const now = Date.now();
    const key = 'rate:' + scope + ':' + await sha256Hex(identity);
    const stored = await this.state.storage.get(key);
    const attempts = (Array.isArray(stored) ? stored : [])
      .filter(at => Number.isFinite(at) && now - at < RATE_WINDOW_MS);
    if (attempts.length >= limit) {
      const retryAfter = Math.max(
        1, Math.ceil((RATE_WINDOW_MS - (now - attempts[0])) / 1000));
      await this.state.storage.put(key, attempts);
      return retryAfter;
    }
    attempts.push(now);
    await this.state.storage.put(key, attempts);
    return 0;
  }

  rejectPending(agent, message) {
    for (const [id, entry] of this.pending) {
      if (entry.agent !== agent) continue;
      this.pending.delete(id);
      clearTimeout(entry.timer);
      entry.reject(relayError(503, message));
    }
  }

  clearLatest() {
    this.latestFrame = null;
    this.latestAudio = null;
    this.lastFrameSequence = 0;
    this.lastAudioSequence = 0;
  }

  relayCounters() {
    return {
      ...this.relayStats,
      stream_rejections: {...this.streamRejections},
      frame_count: this.frameCount,
      audio_count: this.audioCount,
      last_frame_sequence: this.lastFrameSequence,
      last_audio_sequence: this.lastAudioSequence,
    };
  }

  acceptStreamMessage(server, msg) {
    const isFrame = msg.type === 'frame';
    const staleLimit = isFrame ? FRAME_STALE_MS : AUDIO_STALE_MS;
    const receivedAt = Date.now();
    let capturedAt = Number(msg.captured_at_ms);
    if (!Number.isFinite(capturedAt)) capturedAt = receivedAt;
    if (msg.relay_stats && typeof msg.relay_stats === 'object') this.relayStats = {...msg.relay_stats};
    // Freshness is judged on the relay clock, never by comparing the
    // PC clock against the worker clock. A PC clock even a few
    // seconds behind made every arriving frame look stale, so the
    // persistent stream was rejected forever while frames arrived
    // on time, and a smaller offset inflated every reported age.
    // The agent keeps only the newest unsent frame and bounds each
    // send, so receipt time is the stream freshness. A capture that
    // itself took longer than the stale limit is still refused, and
    // the raw capture stamp plus clock offset stay on the record.
    const captureDuration = Number(msg.capture_duration_ms);
    if (Number.isFinite(captureDuration) && captureDuration > staleLimit) {
      this.streamRejections[(isFrame?'frame':'audio')+'_stale']++;
      return;
    }

    const sequence = Number(msg.sequence);
    const hasSequence = Number.isSafeInteger(sequence) && sequence > 0;
    if (isFrame) {
      if (typeof msg.data !== 'string' || !msg.data ||
          msg.data.length > MAX_FRAME_CHARS) { this.streamRejections.frame_invalid++; return; }
      if (hasSequence && sequence <= this.lastFrameSequence) { this.streamRejections.frame_sequence++; return; }
      if (hasSequence) this.lastFrameSequence = sequence;
      this.latestFrame = {
        ...msg,
        captured_at_ms: capturedAt,
        received_at_ms: receivedAt,
        clock_offset_ms: receivedAt - capturedAt,
      };
      this.frameCount++;
      return;
    }
    if (!Array.isArray(msg.tokens) || msg.tokens.length > MAX_AUDIO_TOKENS) {
      this.streamRejections.audio_invalid++;
      return;
    }
    if (hasSequence && sequence <= this.lastAudioSequence) { this.streamRejections.audio_sequence++; return; }
    if (hasSequence) this.lastAudioSequence = sequence;
    this.latestAudio = {
      ...msg,
      captured_at_ms: capturedAt,
      received_at_ms: receivedAt,
      clock_offset_ms: receivedAt - capturedAt,
    };
    this.audioCount++;
  }

  freshLatest(kind) {
    const latest = kind === 'frame' ? this.latestFrame : this.latestAudio;
    if (!latest || !this.agent) return {value: null, ageMs: null, stale: true};
    // Age is time since the relay received this frame or batch, on
    // one clock. capture_age_ms keeps the raw cross clock figure for
    // diagnosis without letting PC clock skew poison freshness.
    const now = Date.now();
    const receivedAt = Number(latest.received_at_ms);
    const ageMs = Math.max(0, now - (Number.isFinite(receivedAt)
      ? receivedAt : latest.captured_at_ms));
    const captureAgeMs = Math.max(0, now - latest.captured_at_ms);
    const staleLimit = kind === 'frame' ? FRAME_STALE_MS : AUDIO_STALE_MS;
    if (ageMs > staleLimit) return {value: null, ageMs, stale: true};
    return {
      value: {...latest, age_ms: ageMs, capture_age_ms: captureAgeMs},
      ageMs,
      stale: false,
    };
  }

  async loadTranscriptQueue() {
    if (Array.isArray(this.transcriptQueue)) return this.transcriptQueue;
    const stored = await this.state.storage.get('transcript:queue');
    const queue = Array.isArray(stored) ? stored : [];
    // Repair queues written before relay sequence ownership.
    // Phone events and engine events once shared one sequence
    // space, so different events could carry the same sequence
    // and an acknowledgement could advance the wrong cursor.
    // Repaired events keep their order and source sequence, and
    // receive unique relay sequences above every old value.
    let previous = 0;
    let needsRepair = false;
    for (const event of queue) {
      const sequence = Number(event && event.sequence);
      if (!Number.isSafeInteger(sequence) || sequence <= previous ||
          !Number.isSafeInteger(Number(event.relay_sequence)) ||
          Number(event.relay_sequence) !== sequence ||
          !('source_sequence' in event)) {
        needsRepair = true;
        break;
      }
      previous = sequence;
    }
    if (needsRepair && queue.length) {
      let next = Math.max(
        0, ...queue.map(event => Number(event.sequence) || 0)) + 1;
      for (const event of queue) {
        const oldSequence = Number(event.sequence);
        const isPhone = String(event.source || '')
          .startsWith('phone');
        event.source_sequence = !isPhone &&
          Number.isSafeInteger(oldSequence) && oldSequence > 0
          ? oldSequence : null;
        event.sequence = next;
        event.relay_sequence = next;
        next++;
      }
      await this.state.storage.put('transcript:queue', queue);
    }
    this.transcriptQueue = queue;
    return this.transcriptQueue;
  }

  transcriptSummary(queue) {
    const events = Array.isArray(queue) ? queue : [];
    const partials = events.filter(event => event.kind === 'partial');
    const finals = events.filter(event => event.kind === 'final');
    return {
      persistent: true,
      depth: events.length,
      partial_count: partials.length,
      final_count: finals.length,
      last_sequence: events.length
        ? Math.max(...events.map(event => Number(event.sequence || 0)))
        : 0,
      last_relay_sequence: events.length
        ? Math.max(...events.map(
            event => Number(event.relay_sequence || event.sequence || 0)))
        : 0,
      partial_text: events.length && events[events.length - 1].kind === 'partial'
        ? events[events.length - 1].text : '',
      final_text: finals.length ? finals[finals.length - 1].text : '',
      recent: events.slice(-12),
    };
  }

  async appendTranscriptEvent(raw) {
    // Serialized writes keep order when partial and final arrive
    // close together, and storage makes the queue survive a relay
    // restart. Deduplication by event id makes agent resends safe.
    const work = async () => {
      if (!raw || typeof raw !== 'object') return null;
      const kind = raw.kind === 'final' ? 'final'
        : raw.kind === 'partial' ? 'partial' : '';
      const text = String(raw.text || '').replace(/\s+/g, ' ').trim()
        .slice(0, MAX_TRANSCRIPT_TEXT_CHARS);
      if (!kind || !text) return null;
      const queue = await this.loadTranscriptQueue();
      const eventId = String(raw.event_id || '').slice(0, 80);
      if (eventId && queue.some(event => event.event_id === eventId)) {
        return queue.find(event => event.event_id === eventId);
      }
      const last = queue[queue.length - 1];
      // Text repeat dedup applies only to phone events with no
      // event identity. An engine event always keeps its own
      // record, even when its words repeat the previous event.
      if (!eventId && last && last.kind === kind &&
          last.text === text &&
          String(last.source || '') === String(raw.source || '')) {
        return last;
      }
      // The relay owns queue sequence. Engine sequence is kept
      // separately as source sequence for acknowledgement, and
      // phone events have no source sequence. The two spaces can
      // never collide in the queue or in an acknowledgement.
      const sequence = queue.length
        ? Math.max(...queue.map(
            item => Number(item.relay_sequence || item.sequence || 0))) + 1
        : 1;
      const sourceSequence = eventId &&
        Number.isSafeInteger(Number(raw.sequence)) &&
        Number(raw.sequence) > 0
        ? Number(raw.sequence) : null;
      const event = {
        event_id: eventId || ('relay ' + Date.now() + ' ' + sequence),
        sequence,
        relay_sequence: sequence,
        source_sequence: sourceSequence,
        kind,
        partial: kind === 'partial',
        text,
        epoch: Number(raw.epoch) || Date.now() / 1000,
        received_at_ms: Date.now(),
        source: String(raw.source || 'browser_speech_recognition')
          .slice(0, 80),
        device_label: String(raw.device_label || '').slice(0, 300),
        utterance_id: String(raw.utterance_id || '').slice(0, 120),
        decision: raw.decision && typeof raw.decision === 'object'
          ? raw.decision : {status: 'queued'},
      };
      queue.push(event);
      while (queue.length > MAX_TRANSCRIPT_EVENTS) queue.shift();
      this.transcriptQueue = queue;
      await this.state.storage.put('transcript:queue', queue);
      return event;
    };
    const run = this.transcriptWriteQueue.then(work, work);
    this.transcriptWriteQueue = run.catch(() => {});
    return run;
  }

  async acceptTranscriptMessage(server, msg) {
    if (msg.relay_stats && typeof msg.relay_stats === 'object') {
      this.relayStats = {...msg.relay_stats};
    }
    const event = await this.appendTranscriptEvent(msg.event);
    if (event && event.source_sequence && this.agent === server) {
      try {
        server.send(JSON.stringify({
          type: 'transcript_ack',
          sequence: event.source_sequence,
          relay_sequence: event.relay_sequence,
          event_id: event.event_id,
        }));
      } catch {}
    }
  }

  connectAgent(request) {
    if ((request.headers.get('upgrade') || '').toLowerCase() !== 'websocket') {
      return jsonResponse({ok: false, error: 'websocket required'}, 426);
    }
    const pair = new WebSocketPair();
    const client = pair[0];
    const server = pair[1];
    server.accept();

    // Duplicate policy. The newest authenticated agent replaces the older
    // socket. Pending work from the older socket is rejected at once.
    const previous = this.agent;
    this.agent = server;
    this.clearLatest();
    if (previous && previous !== server) {
      this.rejectPending(previous, 'agent was replaced');
      try {
        previous.close(4001, 'replaced by a newer agent');
      } catch {}
    }

    server.addEventListener('message', event => {
      if (this.agent !== server) return;
      try {
        const msg = JSON.parse(event.data);
        if (!msg || typeof msg !== 'object') return;
        if (msg.type === 'frame' || msg.type === 'audio_tokens') {
          this.acceptStreamMessage(server, msg);
          return;
        }
        if (msg.type === 'transcript_event') {
          this.acceptTranscriptMessage(server, msg).catch(() => {});
          return;
        }
        if (msg.id && this.pending.has(msg.id)) {
          const entry = this.pending.get(msg.id);
          if (entry.agent !== server) return;
          this.pending.delete(msg.id);
          clearTimeout(entry.timer);
          entry.resolve(msg);
        }
      } catch {}
    });
    const disconnected = () => {
      this.rejectPending(server, 'agent disconnected');
      if (this.agent === server) {
        this.agent = null;
        this.clearLatest();
      }
    };
    server.addEventListener('close', disconnected);
    server.addEventListener('error', disconnected);
    return new Response(null, {status: 101, webSocket: client});
  }


  async vaultState(){
    const vault=await this.state.storage.get('vault:master');
    const setup=await this.state.storage.get('vault:setup');
    return {ok:true,configured:!!vault,setup_open:!!setup&&setup.expires_at_ms>Date.now(),setup_expires_at_ms:setup?.expires_at_ms||null,login:'master_password',one_time_codes:false};
  }
  async beginVaultSetup(request){
    return this.withPairLock(async()=>{
      const retryAfter=await this.checkRate('vault_setup_begin',clientIdentity(request),5);
      if(retryAfter)return jsonResponse({ok:false,error:'too many setup attempts'},429,{'retry-after':String(retryAfter)});
      const expires=Date.now()+VAULT_SETUP_TTL_MS;
      await this.state.storage.put('vault:setup',{expires_at_ms:expires,recovery:!!(await this.state.storage.get('vault:master'))});
      return jsonResponse({ok:true,setup_open:true,expires_minutes:15,page:'/voice',instruction:'Open the voice page and create the master password there. Never send it in chat.'});
    });
  }
  async resetVaultSetup(request){
    return this.withPairLock(async()=>{
      await this.state.storage.delete('vault:master');
      await this.state.storage.delete('voice:sessions');
      await this.state.storage.delete('vault:lockout');
      const expires=Date.now()+VAULT_SETUP_TTL_MS;
      await this.state.storage.put('vault:setup',{expires_at_ms:expires,recovery:false});
      return jsonResponse({ok:true,configured:false,setup_open:true,expires_minutes:15,page:'/voice'});
    });
  }
  async completeVaultSetup(request){
    const data=await request.json().catch(()=>({}));
    const password=typeof data.password==='string'?data.password:'';
    const confirm=typeof data.confirm_password==='string'?data.confirm_password:'';
    return this.withPairLock(async()=>{
      const retryAfter=await this.checkRate('vault_setup_complete',clientIdentity(request),10);
      if(retryAfter)return jsonResponse({ok:false,error:'too many setup attempts'},429,{'retry-after':String(retryAfter)});
      const setup=await this.state.storage.get('vault:setup');
      if(!setup||setup.expires_at_ms<=Date.now())return jsonResponse({ok:false,error:'setup window is closed. Ask Phoenix to open vault setup again.'},403);
      if(password.length<12||password.length>256)return jsonResponse({ok:false,error:'master password must be 12 to 256 characters'},400);
      if(password!==confirm)return jsonResponse({ok:false,error:'passwords do not match'},400);
      const salt=new Uint8Array(32);crypto.getRandomValues(salt);
      const saltHex=bytesToHex(salt);
      const verifier=await passwordVerifier(password,saltHex,VAULT_PBKDF2_ITERATIONS);
      await this.state.storage.put('vault:master',{algorithm:'PBKDF2-SHA256',iterations:VAULT_PBKDF2_ITERATIONS,salt:saltHex,verifier,created_at_ms:Date.now()});
      await this.state.storage.delete('vault:setup');
      await this.state.storage.delete('voice:sessions');
      await this.state.storage.delete('vault:lockout');
      return jsonResponse({ok:true,configured:true,login:'master_password',message:'Master password vault created. Log in with it anytime.'});
    });
  }
  async loginVoice(request){
    const data=await request.json().catch(()=>({}));
    const password=typeof data.password==='string'?data.password:'';
    return this.withPairLock(async()=>{
      const identity=clientIdentity(request);
      const lockKey='vault:lockout';
      const lock=await this.state.storage.get(lockKey)||{failures:0,locked_until_ms:0};
      if(lock.locked_until_ms>Date.now())return jsonResponse({ok:false,error:'vault locked after failed attempts',retry_after_seconds:Math.ceil((lock.locked_until_ms-Date.now())/1000)},429);
      const retryAfter=await this.checkRate('vault_login',identity,20);
      if(retryAfter)return jsonResponse({ok:false,error:'too many login attempts'},429,{'retry-after':String(retryAfter)});
      const vault=await this.state.storage.get('vault:master');
      if(!vault)return jsonResponse({ok:false,error:'master password vault is not set up yet'},409);
      const candidate=await passwordVerifier(password,vault.salt,vault.iterations);
      const matches=await timingSafeEqualText(candidate,vault.verifier);
      if(!matches){
        lock.failures=(lock.failures||0)+1;
        if(lock.failures>=5){lock.locked_until_ms=Date.now()+VAULT_LOCKOUT_MS;lock.failures=0;}
        await this.state.storage.put(lockKey,lock);
        return jsonResponse({ok:false,error:'master password is incorrect'},401);
      }
      await this.state.storage.delete(lockKey);
      const bytes=new Uint8Array(32);crypto.getRandomValues(bytes);
      const session=base64Url(bytes);
      const sessions=await this.state.storage.get('voice:sessions')||{};
      const now=Date.now();
      for(const [hash,record] of Object.entries(sessions))if(!record||record.expires_at_ms<=now)delete sessions[hash];
      sessions[await sha256Hex(session)]={expires_at_ms:now+VOICE_TTL_MS,created_at_ms:now};
      await this.state.storage.put('voice:sessions',sessions);
      return jsonResponse({ok:true,session,expires_hours:12,scope:'phone_voice_only',login:'master_password'});
    });
  }
  async logoutVoice(request){
    const auth=request.headers.get('authorization')||'';
    const session=auth.startsWith('Bearer ')?auth.slice(7):'';
    const sessions=await this.state.storage.get('voice:sessions')||{};
    delete sessions[await sha256Hex(session)];
    await this.state.storage.put('voice:sessions',sessions);
    return jsonResponse({ok:true,logged_out:true});
  }
  async voiceAuthorized(request){
    const auth=request.headers.get('authorization')||'';
    const session=auth.startsWith('Bearer ')?auth.slice(7):'';
    if(!session)return false;
    const sessions=await this.state.storage.get('voice:sessions')||{};
    const record=sessions[await sha256Hex(session)];
    return !!record&&record.expires_at_ms>Date.now();
  }
  async acceptPhoneAudio(request){
    if(!(await this.voiceAuthorized(request)))return jsonResponse({ok:false,error:'voice session denied'},401);
    const data=await request.json().catch(()=>null);
    if(!data||typeof data.pcm_base64!=='string'||!data.pcm_base64||data.pcm_base64.length>MAX_VOICE_PCM_CHARS)return jsonResponse({ok:false,error:'real PCM chunk required'},400);
    let binary;try{binary=atob(data.pcm_base64)}catch{return jsonResponse({ok:false,error:'PCM encoding invalid'},400)}
    if(binary.length<320||binary.length%2)return jsonResponse({ok:false,error:'PCM chunk size invalid'},400);
    let sum=0,peak=0;const samples=binary.length/2;
    for(let i=0;i<binary.length;i+=2){let v=binary.charCodeAt(i)|(binary.charCodeAt(i+1)<<8);if(v>=32768)v-=65536;const n=v/32768;sum+=n*n;peak=Math.max(peak,Math.abs(n));}
    const rms=Math.sqrt(sum/samples);const speech=rms>0.01&&peak>0.03;
    this.phoneAudioCount++;if(speech)this.phoneSpeechChunks++;
    this.latestPhoneAudio={source:'phone_real_microphone',device_label:String(data.device_label||'Phone microphone').slice(0,120),sample_rate:16000,channels:1,format:'pcm_s16le',pcm_base64:data.pcm_base64,rms,peak,speech,transcript:String(data.transcript||data.final_text||data.partial_text||'').slice(0,1000),partial_text:String(data.partial_text||'').slice(0,1000),final_text:String(data.final_text||'').slice(0,1000),sequence:this.phoneAudioCount,captured_at_ms:Date.now()};
    for (const [kind, text] of [['partial', data.partial_text], ['final', data.final_text]]) {
      if (typeof text === 'string' && text.trim()) {
        await this.appendTranscriptEvent({kind, text, source:'phone_speech_recognition', device_label:String(data.device_label||'Phone microphone').slice(0,120)});
      }
    }
    return jsonResponse({ok:true,count:this.phoneAudioCount,speech_chunks:this.phoneSpeechChunks,rms,peak,speech});
  }
  voiceState(){
    const a=this.latestPhoneAudio;const age=a?Date.now()-a.captured_at_ms:null;
    return {ok:true,source:'phone_real_microphone',connected:!!a&&age<=AUDIO_STALE_MS,audio_count:this.phoneAudioCount,speech_chunks:this.phoneSpeechChunks,age_ms:age,latest:a?{...a,pcm_base64:undefined}:null};
  }
  voicePage(){
    const html=`<!doctype html><html><head><meta name=viewport content="width=device-width,initial-scale=1"><title>Phoenix Voice</title><style>body{font-family:system-ui;background:#07111f;color:white;margin:0;padding:24px}main{max-width:560px;margin:auto}button,input{width:100%;padding:16px;border-radius:14px;border:0;font-size:18px;margin:10px 0}button{background:#22c55e;color:#04120a;font-weight:800}#wave{display:flex;gap:3px;align-items:center;height:90px;margin:24px 0}.bar{flex:1;background:#38bdf8;border-radius:9px;min-height:4px;transition:height .08s}.meta{opacity:.85;line-height:1.5}</style></head><body><main><h1>Phoenix Voice</h1><p>Real phone microphone only. No fake input.</p><div id=setup style="display:none"><p>Create your master password vault. This page is the secure entry. Never send the password in chat.</p><input id=newpass type=password placeholder="Create master password, 12 plus characters" autocomplete=new-password><input id=confirmpass type=password placeholder="Confirm master password" autocomplete=new-password><button id=create>Create master password vault</button></div><div id=login><input id=password type=password placeholder="Master password" autocomplete=current-password><button id=start>Log in and connect microphone</button><button id=logout style="display:none;background:#334155;color:white">Log out</button></div><div id=wave></div><div class=meta id=state>Checking vault.</div><div class=meta id=device></div><div class=meta id=transcript></div></main><script>
const wave=document.getElementById('wave');for(let i=0;i<48;i++){let d=document.createElement('div');d.className='bar';d.style.height='4px';wave.appendChild(d)}
let session='',seq=0,transcript='',partialText='',pendingFinal='';
async function post(path,body,auth){let r=await fetch(path,{method:'POST',headers:{'content-type':'application/json',...(auth?{authorization:'Bearer '+session}:{})},body:JSON.stringify(body)});let j=await r.json();if(!r.ok)throw new Error(j.error||r.status);return j}
function downsample(input,rate){let ratio=rate/16000,out=new Int16Array(Math.floor(input.length/ratio));for(let i=0;i<out.length;i++){let v=Math.max(-1,Math.min(1,input[Math.floor(i*ratio)]));out[i]=v<0?v*32768:v*32767}return out}
function b64(bytes){let s='';for(let i=0;i<bytes.length;i+=8192)s+=String.fromCharCode(...bytes.subarray(i,i+8192));return btoa(s)}
async function refreshVault(){try{let r=await fetch('/voice/vault-state');let j=await r.json();document.getElementById('setup').style.display=j.setup_open?'block':'none';document.getElementById('login').style.display=j.configured&&!j.setup_open?'block':'none';document.getElementById('state').textContent=j.setup_open?'Vault setup open. Create master password now.':j.configured?'Vault ready. Log in anytime with master password.':'Vault not set up. Ask Phoenix to open secure setup.'}catch(e){document.getElementById('state').textContent='Vault check failed.'}}
refreshVault();
document.getElementById('create').onclick=async()=>{try{await post('/voice/setup/complete',{password:document.getElementById('newpass').value,confirm_password:document.getElementById('confirmpass').value});document.getElementById('newpass').value='';document.getElementById('confirmpass').value='';await refreshVault();document.getElementById('state').textContent='Vault created. Log in with master password.'}catch(e){document.getElementById('state').textContent=e.message}};
document.getElementById('logout').onclick=async()=>{try{await post('/voice/logout',{},true)}catch{}session='';sessionStorage.removeItem('phoenixVoiceSession');location.reload()};
document.getElementById('start').onclick=async()=>{try{
let login=await post('/voice/login',{password:document.getElementById('password').value});session=login.session;sessionStorage.setItem('phoenixVoiceSession',session);document.getElementById('password').value='';document.getElementById('logout').style.display='block';
let stream=await navigator.mediaDevices.getUserMedia({audio:{channelCount:1,echoCancellation:true,noiseSuppression:true,autoGainControl:true},video:false});
let track=stream.getAudioTracks()[0];document.getElementById('device').textContent='Device: '+(track.label||'Real phone microphone');
const SR=window.SpeechRecognition||window.webkitSpeechRecognition;if(SR){let rec=new SR();rec.continuous=true;rec.interimResults=true;rec.onresult=e=>{let partial='',final='';for(let i=e.resultIndex;i<e.results.length;i++){const r=e.results[i];if(r.isFinal)final+=r[0].transcript;else partial+=r[0].transcript}partialText=partial.trim();if(final.trim())pendingFinal=final.trim();transcript=pendingFinal||partialText;document.getElementById('transcript').textContent=(pendingFinal?'FINAL ':'PARTIAL ')+transcript};try{rec.start()}catch{}}
let ctx=new AudioContext();await ctx.resume();let src=ctx.createMediaStreamSource(stream);let node=ctx.createScriptProcessor(4096,1,1);src.connect(node);node.connect(ctx.destination);
node.onaudioprocess=async e=>{let input=e.inputBuffer.getChannelData(0);let sum=0,peak=0;for(let v of input){sum+=v*v;peak=Math.max(peak,Math.abs(v))}let rms=Math.sqrt(sum/input.length);let bars=wave.children;for(let i=0;i<bars.length;i++)bars[i].style.height=Math.max(4,Math.min(90,4+rms*500*(0.5+Math.random())))+'px';
document.getElementById('state').textContent=(rms>0.01?'Listening · speech':'Listening · silence')+' · RMS '+rms.toFixed(4)+' · peak '+peak.toFixed(3);
let pcm=downsample(input,ctx.sampleRate);const sentFinal=pendingFinal;await post('/voice/audio',{pcm_base64:b64(new Uint8Array(pcm.buffer)),device_label:track.label||'Real phone microphone',transcript,partial_text:partialText,final_text:sentFinal},true).then(()=>{if(pendingFinal===sentFinal)pendingFinal=''}).catch(err=>document.getElementById('state').textContent=err.message)};
}catch(e){document.getElementById('state').textContent='Microphone failed: '+e.name+' '+e.message}};
</script></body></html>`;
    return new Response(html,{headers:{'content-type':'text/html; charset=utf-8','cache-control':'no-store','content-security-policy':"default-src 'self'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; connect-src 'self'; media-src 'self' blob:"}});
  }

  async createPair(request) {
    return this.withPairLock(async () => {
      const retryAfter = await this.checkRate(
        'pair_create', clientIdentity(request), 5);
      if (retryAfter) {
        return jsonResponse(
          {ok: false, error: 'too many pairing attempts'}, 429,
          {'retry-after': String(retryAfter)});
      }
      const bytes = new Uint8Array(32);
      crypto.getRandomValues(bytes);
      const code = base64Url(bytes);
      const record = {
        code_hash: await sha256Hex(code),
        expires_at_ms: Date.now() + PAIR_TTL_MS,
      };
      await this.state.storage.put('pair:active', record);
      return jsonResponse({
        ok: true,
        code,
        expires_minutes: 10,
        entropy_bits: 256,
      });
    });
  }

  async redeemPair(request) {
    const data = await request.json().catch(() => ({}));
    const code = typeof data.code === 'string' ? data.code : '';
    return this.withPairLock(async () => {
      const identity = clientIdentity(request);
      let retryAfter = await this.checkRate('pair_redeem', identity, 10);
      if (!retryAfter) {
        retryAfter = await this.checkRate('pair_redeem_global', 'all', 120);
      }
      if (retryAfter) {
        return jsonResponse(
          {ok: false, error: 'too many pairing attempts'}, 429,
          {'retry-after': String(retryAfter)});
      }
      const record = await this.state.storage.get('pair:active');
      const suppliedHash = await sha256Hex(code);
      const expectedHash = record && typeof record.code_hash === 'string'
        ? record.code_hash
        : '0'.repeat(64);
      const matches = await timingSafeEqualText(suppliedHash, expectedHash);
      const expired = !record || !Number.isFinite(record.expires_at_ms) ||
        record.expires_at_ms <= Date.now();
      if (expired && record) await this.state.storage.delete('pair:active');
      if (!matches || expired || code.length !== 43) {
        return jsonResponse(
          {ok: false, error: 'pairing code is invalid or expired'}, 401);
      }
      await this.state.storage.delete('pair:active');
      return jsonResponse({ok: true, gate: this.env.PHOENIX_GATE});
    });
  }

  async forward(request, url) {
    const agent = this.agent;
    if (!agent) {
      return jsonResponse(
        {ok: false, error: 'Phoenix Vision PC agent is offline'}, 503);
    }
    let body = null;
    if (request.method === 'POST') {
      const declared = Number(request.headers.get('content-length') || 0);
      if (declared > MAX_BODY_BYTES) {
        return jsonResponse({ok: false, error: 'request body is too large'}, 413);
      }
      body = await request.text();
      if (new TextEncoder().encode(body).length > MAX_BODY_BYTES) {
        return jsonResponse({ok: false, error: 'request body is too large'}, 413);
      }
    }
    if (this.agent !== agent) {
      return jsonResponse(
        {ok: false, error: 'agent disconnected'}, 503);
    }
    const suppliedId = request.headers.get('idempotency-key') ||
      request.headers.get('x-phoenix-command-id') || '';
    if (suppliedId &&
        !/^[A-Za-z0-9._:-]{1,200}$/.test(suppliedId)) {
      return jsonResponse(
        {ok: false, error: 'command id is invalid'}, 400);
    }
    const id = suppliedId || crypto.randomUUID();
    if (this.pending.has(id)) {
      return jsonResponse(
        {ok: false, error: 'duplicate command is already in progress',
         duplicate: true}, 409);
    }
    const payload = {
      id,
      method: request.method,
      path: url.pathname + url.search,
      body,
      content_type: request.headers.get('content-type'),
    };
    let result;
    try {
      result = await new Promise((resolve, reject) => {
        const timer = setTimeout(() => {
          if (!this.pending.delete(id)) return;
          reject(relayError(504, 'agent timeout'));
        }, PENDING_TIMEOUT_MS);
        this.pending.set(id, {resolve, reject, timer, agent});
        try {
          agent.send(JSON.stringify(payload));
        } catch {
          this.pending.delete(id);
          clearTimeout(timer);
          reject(relayError(503, 'agent disconnected'));
        }
      });
    } catch (error) {
      const status = Number(error && error.status) || 503;
      return jsonResponse(
        {ok: false, error: String(error && error.message || error)}, status);
    }
    const status = Number(result.status);
    const safeStatus = status >= 100 && status <= 599 ? status : 502;
    let contentType = String(result.content_type || 'application/json');
    if (/[\r\n]/.test(contentType)) contentType = 'application/json';
    let responseBody = result.body || '';
    if (result.body_encoding === 'base64') {
      try {
        const binary = atob(String(responseBody));
        responseBody = Uint8Array.from(binary, char => char.charCodeAt(0));
      } catch {
        return jsonResponse({ok: false, error: 'agent response is invalid'}, 502);
      }
    }
    return new Response(responseBody, {
      status: safeStatus,
      headers: {'content-type': contentType, 'cache-control': 'no-store'},
    });
  }

  async handle(request) {
    const url = new URL(request.url);
    if (hasQueryCredential(url)) {
      return jsonResponse(
        {ok: false, error: 'query credentials are not accepted'}, 400);
    }
    const ownMethods = OWN_ROUTES.get(url.pathname);
    if (ownMethods) {
      if (!ownMethods.has(request.method)) {
        return jsonResponse({ok: false, error: 'method is not allowed'}, 405);
      }
      if (url.pathname === '/agent') return this.connectAgent(request);
      if (url.pathname === '/voice') return this.voicePage();
      if (url.pathname === '/voice/setup/begin') return this.beginVaultSetup(request);
      if (url.pathname === '/voice/setup/complete') return this.completeVaultSetup(request);
      if (url.pathname === '/voice/setup/reset') return this.resetVaultSetup(request);
      if (url.pathname === '/voice/login') return this.loginVoice(request);
      if (url.pathname === '/voice/logout') return this.logoutVoice(request);
      if (url.pathname === '/voice/vault-state') return jsonResponse(await this.vaultState());
      if (url.pathname === '/voice/audio') return this.acceptPhoneAudio(request);
      if (url.pathname === '/voice/state') return jsonResponse(this.voiceState());
      if (url.pathname === '/transcript-events') {
        const queue = await this.loadTranscriptQueue();
        const after = Number(url.searchParams.get('after') || 0);
        const events = Number.isFinite(after) && after > 0
          ? queue.filter(event => Number(event.sequence || 0) > after)
          : queue;
        return jsonResponse({ok: true, events: events.slice(-200),
          transcript: this.transcriptSummary(queue)});
      }
      if (url.pathname === '/pair/create') return this.createPair(request);
      if (url.pathname === '/pair/redeem') return this.redeemPair(request);
      if (url.pathname === '/health') {
        const frame = this.freshLatest('frame');
        const audio = this.freshLatest('audio');
        return jsonResponse({
          ok: true,
          agent_connected: !!this.agent,
          latest_frame: !!frame.value,
          latest_audio: !!audio.value,
          frame_age_ms: frame.ageMs,
          audio_age_ms: audio.ageMs,
          frame_stale: frame.stale,
          audio_stale: audio.stale,
          frame_count: this.frameCount,
          audio_count: this.audioCount,
          relay_counters: this.relayCounters(),
          pending_count: this.pending.size,
          phone_voice: this.voiceState(),
          transcript: this.transcriptSummary(await this.loadTranscriptQueue()),
          lanes: [
            'live_visual_stream', 'live_audio_stream',
            'agent_perception_reasoning', 'computer_actions',
          ],
          overlap: true,
        });
      }
      if (url.pathname === '/latest-frame' ||
          url.pathname === '/latest-audio') {
        const kind = url.pathname === '/latest-frame' ? 'frame' : 'audio';
        const latest = kind==='audio' && this.latestPhoneAudio && Date.now()-this.latestPhoneAudio.captured_at_ms<=AUDIO_STALE_MS ? {value:{...this.latestPhoneAudio,tokens:[],age_ms:Date.now()-this.latestPhoneAudio.captured_at_ms},ageMs:Date.now()-this.latestPhoneAudio.captured_at_ms,stale:false} : this.freshLatest(kind);
        if (!latest.value) {
          return jsonResponse({
            ok: false,
            error: latest.ageMs === null ? 'no data yet' : 'latest data is stale',
            stale: true,
            age_ms: latest.ageMs,
          }, latest.ageMs === null ? 404 : 410);
        }
        return jsonResponse(latest.value);
      }
      if (url.pathname === '/perception') {
        const frame = this.freshLatest('frame');
        const audio = this.freshLatest('audio');
        return jsonResponse({
          ok: true,
          agent_connected: !!this.agent,
          frame: frame.value,
          audio: audio.value,
          frame_age_ms: frame.ageMs,
          audio_age_ms: audio.ageMs,
          frame_stale: frame.stale,
          audio_stale: audio.stale,
          frame_count: this.frameCount,
          audio_count: this.audioCount,
          relay_counters: this.relayCounters(),
          phone_voice: this.voiceState(),
          transcript: this.transcriptSummary(await this.loadTranscriptQueue()),
          transcript_events: (await this.loadTranscriptQueue()).slice(-50),
          overlap: true,
        });
      }
    }
    const forwardedMethods = FORWARDED_ROUTES.get(url.pathname);
    if (!forwardedMethods) {
      return jsonResponse({ok: false, error: 'route is not allowed'}, 404);
    }
    if (!forwardedMethods.has(request.method)) {
      return jsonResponse({ok: false, error: 'method is not allowed'}, 405);
    }
    return this.forward(request, url);
  }
}

export class RelayVoice extends Relay {}

export default {
  async fetch(request, env) {
    const url = new URL(request.url);
    if (hasQueryCredential(url)) {
      return jsonResponse(
        {ok: false, error: 'query credentials are not accepted'}, 400);
    }
    if (!env.PHOENIX_GATE || typeof env.PHOENIX_GATE !== 'string') {
      return jsonResponse({ok: false, error: 'relay gate is not configured'}, 503);
    }
    const isRedeem = (url.pathname === '/pair/redeem' && request.method === 'POST') || url.pathname === '/voice' || url.pathname === '/voice/setup/complete' || url.pathname === '/voice/login' || url.pathname === '/voice/logout' || url.pathname === '/voice/vault-state' || url.pathname === '/voice/audio';
    if (!isRedeem) {
      const authorization = request.headers.get('authorization') || '';
      const authorized = await timingSafeEqualText(
        authorization, 'Bearer ' + env.PHOENIX_GATE);
      if (!authorized) {
        return jsonResponse(
          {ok: false, error: 'Phoenix Vision gated. Access denied.'}, 401);
      }
    }
    const id = env.RELAY.idFromName('phoenix-vision');
    return env.RELAY.get(id).fetch(request);
  },
};
