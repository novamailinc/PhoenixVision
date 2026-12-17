Phoenix Vision 4.3.0 release notes

Published interaction agent

Phoenix Vision is now hardened as a published interaction agent with direct desktop interaction, not terminal interaction. The normal path is the desktop shortcut, the tray icon, the companion cursor and the Phoenix Vision window.

What is new

1. Lightweight persistent controller with worker heartbeat and compact saved state.
2. Live perception from continuous visual and audio streams.
3. Visible mouse movement and real keyboard typing through the guarded action path.
4. Action scheduler with stop and correction first, user work next and background work last.
5. Immediate interruption from voice stop, barge in, direction change, emergency stop and tray stop.
6. Action verification from continuous observation, with correction queued when expected state is missing.
7. Persistence across restart for settings, metrics, generation and last instruction.
8. Armed control and full takeover never survive restart.
9. Responsive metrics for action latency, frame age and interrupt time, with counters for dropped stale work.
10. Tray payload with companion cursor state, open, full access, emergency stop, update check and quit actions.
11. Update check against the published version file, with consent required before install.
12. Relay health check with latency reporting.
13. Double click launcher with no terminal window in the normal user path.
14. Real backend only in the shipped Windows path. No mock, demo, rehearsal, or fake backend exists in the product, auto mode tries real PyAutoGui then real native Windows, and failure stops with the exact reason.
15. Honest audio engineering. Real microphone PCM capture with timestamps, chunking, voice activity, bounded buffering with backpressure, device selection and recovery after disconnection, streaming playback with echo cancellation and barge in flush, and an Agent Audio Interface that transports PCM, incremental transcripts, or a host declared audio token format through an adapter. Handcrafted acoustic features are named honestly and are never speech tokens. Phoenix Vision is not an AI model, Muse is the agent.
16. Plain user guide covering start, modes, stop, cursor states, restart, updates, uninstall, privacy and developer diagnostics.

Proof

Rehearsal proof covers instruction intake, priority scheduling, verification, correction after a wrong result, barge in interruption, restart recovery disarmed, tray state, update check, relay health and latency metrics.

Honest limits

Real computer capture, real microphone, real mouse and keyboard, overlay, browser control on the computer and live relay control remain unproven until Zenas gives the go for computer testing. No computer install or computer test ran for this release.
