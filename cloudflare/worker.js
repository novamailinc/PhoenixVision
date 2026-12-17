const PAIR_TTL_MS = 10 * 60 * 1000;
const RATE_WINDOW_MS = 10 * 60 * 1000;
const FRAME_STALE_MS = 5000;
const AUDIO_STALE_MS = 10000;
const CLOCK_SKEW_MS = 5000;
const PENDING_TIMEOUT_MS = 30000;
const MAX_BODY_BYTES = 1024 * 1024;
const MAX_FRAME_CHARS = 8 * 1024 * 1024;
const MAX_AUDIO_TOKENS = 1000;

const GET_ENGINE_ROUTES = [
  '/health', '/state', '/windows', '/elements', '/find', '/active',
  '/elements_diff', '/settings', '/context', '/tile_delta', '/frame_delta',
  '/audio_tokens', '/agent/state', '/agent/outbound', '/microphone_state',
  '/visual_state', '/concurrent_state', '/controller_state', '/controller/tray',
  '/temporal', '/frame',
];

const POST_ENGINE_ROUTES = [
  '/arm', '/disarm', '/stop', '/action', '/batch', '/speak', '/listen',
  '/privacy', '/overlay', '/wait_change', '/settings', '/browser', '/assert',
  '/verify_target', '/calibration', '/frame_pump/start', '/frame_pump/stop',
  '/speak/interrupt', '/draw', '/point', '/visual_crop', '/temporal_mark',
  '/intent', '/plan_cancel', '/concurrent/start', '/concurrent/stop',
  '/concurrent/instruction', '/concurrent/action', '/concurrent/interrupt',
  '/controller/instruction', '/controller/action', '/controller/interrupt',
  '/controller/heartbeat', '/controller/update_check',
  '/controller/relay_health', '/agent/message', '/agent/observation',
  '/clear_overlay',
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
  ['/perception', new Set(['GET'])],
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

  acceptStreamMessage(server, msg) {
    const isFrame = msg.type === 'frame';
    const staleLimit = isFrame ? FRAME_STALE_MS : AUDIO_STALE_MS;
    const receivedAt = Date.now();
    let capturedAt = Number(msg.captured_at_ms);
    if (!Number.isFinite(capturedAt)) capturedAt = receivedAt;
    if (capturedAt > receivedAt + CLOCK_SKEW_MS) return;
    if (receivedAt - capturedAt > staleLimit) return;

    const sequence = Number(msg.sequence);
    const hasSequence = Number.isSafeInteger(sequence) && sequence > 0;
    if (isFrame) {
      if (typeof msg.data !== 'string' || !msg.data ||
          msg.data.length > MAX_FRAME_CHARS) return;
      if (hasSequence && sequence <= this.lastFrameSequence) return;
      if (hasSequence) this.lastFrameSequence = sequence;
      this.latestFrame = {
        ...msg,
        captured_at_ms: capturedAt,
        received_at_ms: receivedAt,
      };
      this.frameCount++;
      return;
    }
    if (!Array.isArray(msg.tokens) || msg.tokens.length > MAX_AUDIO_TOKENS) {
      return;
    }
    if (hasSequence && sequence <= this.lastAudioSequence) return;
    if (hasSequence) this.lastAudioSequence = sequence;
    this.latestAudio = {
      ...msg,
      captured_at_ms: capturedAt,
      received_at_ms: receivedAt,
    };
    this.audioCount++;
  }

  freshLatest(kind) {
    const latest = kind === 'frame' ? this.latestFrame : this.latestAudio;
    if (!latest || !this.agent) return {value: null, ageMs: null, stale: true};
    const ageMs = Math.max(0, Date.now() - latest.captured_at_ms);
    const staleLimit = kind === 'frame' ? FRAME_STALE_MS : AUDIO_STALE_MS;
    if (ageMs > staleLimit) return {value: null, ageMs, stale: true};
    return {value: {...latest, age_ms: ageMs}, ageMs, stale: false};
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
    const id = crypto.randomUUID();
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
          pending_count: this.pending.size,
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
        const latest = this.freshLatest(kind);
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
    const isRedeem = url.pathname === '/pair/redeem' && request.method === 'POST';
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
