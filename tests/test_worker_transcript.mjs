import assert from 'node:assert/strict';
import {Relay} from '../cloudflare/worker.js';

const store = new Map();
const state = {
  storage: {
    async get(key) { return store.get(key); },
    async put(key, value) { store.set(key, value); },
    async delete(key) { store.delete(key); },
  },
};

const relay = new Relay(state, {});
const sent = [];
const socket = {send(text) { sent.push(JSON.parse(text)); }};
relay.agent = socket;

await relay.acceptTranscriptMessage(socket, {
  type: 'transcript_event',
  event: {
    event_id: 'event one', sequence: 1, kind: 'partial',
    text: 'open the', source: 'browser_speech_recognition',
    utterance_id: 'transcript utterance 1',
    decision: {status: 'handed', partial: true},
  },
});
await relay.acceptTranscriptMessage(socket, {
  type: 'transcript_event',
  event: {
    event_id: 'event two', sequence: 2, kind: 'final',
    text: 'open the browser', source: 'browser_speech_recognition',
    utterance_id: 'transcript utterance 1',
    decision: {status: 'handed', partial: false},
  },
});
// Resend of the same event id is deduplicated but acknowledged again,
// so an agent that missed the first acknowledgement can advance.
await relay.acceptTranscriptMessage(socket, {
  type: 'transcript_event',
  event: {
    event_id: 'event two', sequence: 2, kind: 'final',
    text: 'open the browser', source: 'browser_speech_recognition',
  },
});

assert.equal(sent.length, 3);
assert.deepEqual(sent.map(item => item.type),
  ['transcript_ack', 'transcript_ack', 'transcript_ack']);
assert.deepEqual(sent.map(item => item.sequence), [1, 2, 2]);
assert.deepEqual(sent.map(item => item.relay_sequence), [1, 2, 2]);
assert.deepEqual(sent.map(item => item.event_id),
  ['event one', 'event two', 'event two']);

const response = await relay.handle(
  new Request('https://relay.example/transcript-events'));
assert.equal(response.status, 200);
const payload = await response.json();
assert.equal(payload.transcript.depth, 2);
assert.equal(payload.transcript.partial_count, 1);
assert.equal(payload.transcript.final_count, 1);
assert.equal(payload.transcript.final_text, 'open the browser');
assert.deepEqual(payload.events.map(item => item.kind),
  ['partial', 'final']);

// A fresh relay over the same storage restores the persistent queue.
const restored = new Relay(state, {});
const queue = await restored.loadTranscriptQueue();
assert.equal(queue.length, 2);
assert.equal(queue[1].decision.status, 'handed');
assert.deepEqual(queue.map(item => item.sequence), [1, 2]);
assert.deepEqual(queue.map(item => item.source_sequence), [1, 2]);

// A phone event with no engine identity and an engine event whose
// source sequence equals the phone relay sequence cannot collide.
const collisionStore = new Map();
const collisionState = {storage: {
  async get(key) { return collisionStore.get(key); },
  async put(key, value) { collisionStore.set(key, value); },
  async delete(key) { collisionStore.delete(key); },
}};
const collisionRelay = new Relay(collisionState, {});
const collisionSent = [];
const collisionSocket = {
  send(text) { collisionSent.push(JSON.parse(text)); }};
collisionRelay.agent = collisionSocket;
await collisionRelay.acceptTranscriptMessage(collisionSocket, {
  type: 'transcript_event',
  event: {kind: 'final', text: 'phone words',
          source: 'phone_browser_speech'},
});
await collisionRelay.acceptTranscriptMessage(collisionSocket, {
  type: 'transcript_event',
  event: {event_id: 'engine one', sequence: 1, kind: 'final',
          text: 'engine words', source: 'browser_speech_recognition'},
});
const collisionQueue = await collisionRelay.loadTranscriptQueue();
assert.deepEqual(collisionQueue.map(item => item.sequence), [1, 2]);
assert.deepEqual(
  collisionQueue.map(item => item.source_sequence), [null, 1]);
assert.equal(collisionSent.length, 1);
assert.equal(collisionSent[0].sequence, 1);
assert.equal(collisionSent[0].relay_sequence, 2);
assert.equal(collisionSent[0].event_id, 'engine one');

// Legacy colliding queues are repaired on load, order preserved,
// relay sequences moved above every old value.
const legacyStore = new Map([['transcript:queue', [
  {event_id: 'phone old', sequence: 1, kind: 'final',
   text: 'phone old', source: 'phone_browser_speech'},
  {event_id: 'engine old', sequence: 1, kind: 'final',
   text: 'engine old', source: 'browser_speech_recognition'},
]]]);
const legacyState = {storage: {
  async get(key) { return legacyStore.get(key); },
  async put(key, value) { legacyStore.set(key, value); },
  async delete(key) { legacyStore.delete(key); },
}};
const legacyRelay = new Relay(legacyState, {});
const legacyQueue = await legacyRelay.loadTranscriptQueue();
assert.deepEqual(legacyQueue.map(item => item.sequence), [2, 3]);
assert.deepEqual(
  legacyQueue.map(item => item.source_sequence), [null, 1]);

// Arm and settings authority stay local in the worker allowlist.
for (const path of ['/api/arm', '/api/settings']) {
  const refused = await relay.handle(new Request(
    'https://relay.example' + path,
    {method: 'POST', body: '{}',
     headers: {'content-type': 'application/json'}}));
  assert.ok([404, 405].includes(refused.status));
}

console.log('PASS worker transcript queue persistence dedupe ack events');
