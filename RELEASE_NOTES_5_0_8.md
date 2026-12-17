Phoenix Vision 5.0.8 direct persistent Phoenix streaming session

Phoenix holds one direct connection continuously. Frame, audio, transcript, decision, action, verification and heartbeat lanes run separately on that connection, so speech reaches decision and action without a WhatsApp turn or any chat turn in between.

The engine transport producer pushes screen frames, real PCM audio chunks and partial plus final transcript events on the held connection. The session consumer blocks on frame, audio and transcript conditions instead of polling, gates final speech on the Phoenix wake phrase with an awake window, hands the transcript plus freshest frame and audio bundle to the Phoenix decision provider, submits returned actions, and verifies each action against its result and a fresh frame. Stop speech interrupts and disarms at once.

Reconnect uses a fresh client per connection, bounded exponential backoff, resume session id and acknowledgement cursor, stale sight sound and words cleared before hello, and a fresh hello fallback when the engine restarted and forgot the session. Heartbeat ping round trips are measured and a failed heartbeat tears the connection down for reconnect. Every stage journals with monotonic timing and lane state is exposed in session state.

Phoenix owns intelligence. Wake gating and stop are safety only and no keyword planning ships. The decision provider is supplied by the host agent embedding PersistentPhoenixSession. The phoenix-session command holds the connection and journals wake observations for a host that has not embedded a provider yet.

Proof is recorded in PROOF_5_0_8.json after the installed DEB VM wake command run with screenshot, full test suite, and Actions Windows EXE plus Linux DEB smoke before release.
