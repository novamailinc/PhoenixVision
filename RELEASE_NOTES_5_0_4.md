Phoenix Vision 5.0.4 relay frame and transcript repair

Root cause. The relay agent stamped each frame before the local capture request started. A slow capture made the returned frame look stale to Cloudflare, so relay frame count stayed stuck while separate audio advanced. One shared send lock also let a slow frame block later messages. PC browser PCM had speech energy but no browser speech recognition transcript path.

Fixes. Frames and audio are stamped when local capture completes. Local frame and audio requests have bounded timeouts and exact response validation. Websocket sends have a bounded timeout and a priority worker: control first, audio second, frames last. Only the newest unsent frame or audio batch is retained, obsolete batches are counted and dropped, and a stalled send raises so the agent reconnects cleanly. Relay counters expose captured, sent, rejected, dropped obsolete, send stalls and reconnects. The worker counts stale, future, sequence and invalid stream rejections and exposes counters in health and perception.

PC voice. The console starts browser SpeechRecognition beside getUserMedia PCM, sends partial and final results distinctly to the engine transcript route, displays live words, restarts recognition after normal end while the microphone runs, and reports exact unavailable or error state without inventing words. Real PCM streaming continues in every recognition state. Relay audio carries transcript state with PCM.

Proof and release details are recorded after full tests, installed Linux DEB smoke, GitHub Actions Windows EXE and Linux DEB builds, fresh release publication and signed out asset verification.
