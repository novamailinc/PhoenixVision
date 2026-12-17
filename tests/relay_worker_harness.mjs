import assert from 'node:assert/strict';
import {Relay} from '../cloudflare/worker.js';

const state = {
  storage: {
    get: async () => null,
    put: async () => {},
    delete: async () => {},
  },
};
const relay = new Relay(state, {PHOENIX_GATE: 'harness'});
relay.agent = {};

// A PC clock one minute behind the worker must not reject frames
// that are arriving right now, and the reported age must stay on
// the relay clock instead of inheriting the skew.
relay.acceptStreamMessage(relay.agent, {
  type: 'frame',
  data: 'AAAA',
  sequence: 1,
  captured_at_ms: Date.now() - 60000,
  capture_duration_ms: 40,
  relay_stats: {frame_sent: 1},
});
assert.equal(relay.frameCount, 1);
assert.equal(relay.streamRejections.frame_stale, 0);
let fresh = relay.freshLatest('frame');
assert.equal(fresh.stale, false);
assert.ok(fresh.ageMs < 1000, 'age inherited clock skew: ' + fresh.ageMs);
assert.ok(fresh.value.capture_age_ms >= 59000);
assert.ok(fresh.value.clock_offset_ms >= 59000);

// A PC clock ahead of the worker is accepted the same way.
relay.acceptStreamMessage(relay.agent, {
  type: 'frame',
  data: 'BBBB',
  sequence: 2,
  captured_at_ms: Date.now() + 60000,
  capture_duration_ms: 40,
});
assert.equal(relay.frameCount, 2);
assert.equal(relay.streamRejections.frame_future, 0);
fresh = relay.freshLatest('frame');
assert.equal(fresh.stale, false);
assert.ok(fresh.ageMs < 1000);

// A capture that itself ran past the stale limit is still refused.
relay.acceptStreamMessage(relay.agent, {
  type: 'frame',
  data: 'CCCC',
  sequence: 3,
  captured_at_ms: Date.now(),
  capture_duration_ms: 6000,
});
assert.equal(relay.frameCount, 2);
assert.equal(relay.streamRejections.frame_stale, 1);

// Replayed or reordered sequences never replace the newest frame.
relay.acceptStreamMessage(relay.agent, {
  type: 'frame',
  data: 'DDDD',
  sequence: 2,
  captured_at_ms: Date.now(),
  capture_duration_ms: 10,
});
assert.equal(relay.frameCount, 2);
assert.equal(relay.streamRejections.frame_sequence, 1);

// Health and perception report counters instead of failing.
const health = await relay.handle(new Request('http://relay/health'));
assert.equal(health.status, 200);
const healthBody = await health.json();
assert.equal(healthBody.latest_frame, true);
assert.equal(healthBody.frame_stale, false);
assert.ok(healthBody.frame_age_ms < 1000);
assert.equal(healthBody.relay_counters.frame_sent, 1);
assert.equal(healthBody.relay_counters.last_frame_sequence, 2);
assert.equal(
  healthBody.relay_counters.stream_rejections.frame_stale, 1);

const perception = await relay.handle(
  new Request('http://relay/perception'));
assert.equal(perception.status, 200);
const perceptionBody = await perception.json();
assert.equal(perceptionBody.frame.sequence, 2);
assert.ok(perceptionBody.frame.age_ms < 1000);
assert.equal(perceptionBody.relay_counters.frame_count, 2);

const latest = await relay.handle(
  new Request('http://relay/latest-frame'));
assert.equal(latest.status, 200);
const latestBody = await latest.json();
assert.equal(latestBody.sequence, 2);

// Once receipts stop, the frame goes stale on the relay clock.
relay.latestFrame.received_at_ms = Date.now() - 6000;
fresh = relay.freshLatest('frame');
assert.equal(fresh.stale, true);
assert.equal(fresh.value, null);
const staleLatest = await relay.handle(
  new Request('http://relay/latest-frame'));
assert.equal(staleLatest.status, 410);

console.log(JSON.stringify({
  ok: true,
  frame_count: relay.frameCount,
  rejections: relay.streamRejections,
}));
