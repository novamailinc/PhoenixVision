Phoenix Vision

Phoenix Vision is Windows computer use software built from the OpenAI computer use repository structure, stripped of the parts that cause lag and weak accuracy, then advanced with Phoenix as the agent and model.

What was stripped

Responses API model loop. It caused network round trips, API key dependence, and slow screenshot turns.
Practice labs. They do not help real desktop control.
Disk screenshot artifacts. They slow the loop and do not help live sight.
Base64 PNG screenshot turns. They are heavy and slow.
Scenario runtime. It exists for sample labs, not real work.
Sample runner storage. It exists for sample runs, not live control.

What replaced it

Continuous desktop video back to back.
Tile delta frames for changed screen regions.
Latest frame delivery with frame age proof.
PyAutoGUI visible mouse, keyboard, pixel checks, region capture, and template location.
Native Windows fallback control.
Windows interface element targeting with foreground window scan.
Playwright browser control through Chrome.
Continuous voice transcript events and streaming audio tokens.
Partial speech preparation and final speech execution.
Full takeover mode after Zenas gives full access.
Maximum accuracy target verification and calibration.
Black and white live console.
Automatic dependency setup.
GitHub deployment.
No API key.
No Tailscale.

Run

Open windows install script. It copies Phoenix Vision into the user profile, creates desktop and startup shortcuts, installs missing dependencies automatically, starts the engine, starts the black and white console, and opens the console.

Console

http://127.0.0.1:8766

Engine

http://127.0.0.1:8765

License

Upstream sample code kept in this repository remains under its MIT license in LICENSE. Phoenix Vision additions are built for Zenas.

Continuous architecture

Phoenix Vision uses four overlapping lanes: live visual stream, live audio stream, agent perception and reasoning, and computer actions. Visual frames and audio tokens keep flowing while actions run. Perception consumes the latest visual and audio state without waiting for a complete screenshot action cycle. Actions execute from their own queue while streaming continues.

Version 4.1.0 continuous sight and streamed voice

Continuous visual streaming. The agent no longer requests a screenshot for every step. A low resolution context stream flows continuously with sequence numbers, capture timestamps, frame age, change regions and temporal phase. Unchanged frames are deduplicated. Width, frame rate and quality adapt from measured encode cost, frame age and consumer lag. A bounded buffer drops stale frames under backpressure instead of queueing old sight. Reconnect resumes from the last sequence and reports any gap. Privacy zones and blocked windows are painted out before encoding. Hardware encoding through ffmpeg is probed where available, with honest software fallback, and every packet names the encoder that actually produced it.

High resolution crops on demand. General context stays small. When a small control needs precision, a full resolution crop is requested around the point of interest, and crop points map back to exact screen coordinates.

Temporal understanding. Marking an action records the before frame. Changing frames after the mark are transition. The first settled frame is result. The runtime can tell a button before a click from the change the click caused and from the settled interface.

Streamed audio. Microphone chunks become audio tokens with voice activity marks while speech is still arriving. Partial transcripts feed incremental intent extraction from the stable prefix. Early plans form before the sentence ends, so open my browser can be ready while go to GitHub find my repository is still being spoken. Barge in stops spoken output. A direction change cancels and supersedes the forming plan immediately. Wake phrases and mute are enforced in the audio engine.

Safe gating by mode. Dry run and guide never execute. Background and drive execute reversible early steps only. Risky steps wait for final speech outside full takeover. Full takeover executes the voice command as given once Zenas arms it. Stop and cancel phrases always win.

New endpoints. Visual state, visual stream, visual crop, temporal mark, audio stream, intent feed and plan cancel sit beside the existing stream, voice, frame, browser and action endpoints. Playwright, PyAutoGUI, visible mouse, real typing, companion cursor and relay integration remain in place.

Proof. Run proof_stream_audio.py for rehearsal numbers covering frame counts, deduplication, bytes saved, frame age, temporal phases, crop, audio tokens, partial intent, early plans, cancellation and barge in. No PC install or PC test runs until Zenas gives the go.

Version 4.2.0 concurrent model and execution

Phoenix Vision now runs a persistent asynchronous event driven runtime. Screen capture, audio capture, multimodal streaming, safety checking, action control and observation are separate workers. They communicate through bounded queues carrying timestamped events. Capture and hearing keep flowing while the model reasons and while desktop actions execute. The model consumes coalesced latest sight and speech instead of waiting for a complete screenshot action cycle.

Stale sight cannot accumulate. Visual and model queues keep latest state, discard obsolete intermediate frames, retain compact timing summaries for transitions, and report depth, discarded stale frames and frame age. Click, typing and other precise actions pass a frame age gate before execution. A slow model with fast capture therefore reacts to current sight, not sight from seconds ago.

Actions are scheduled by priority. Stop and correction work outrank user work, and user work outranks background work. A newer instruction can arrive while the current task is still running. Barge in and direction change cancel queued old generation work immediately. Safety checks every proposal for mode, generation, blocked terms, visible control and frame age. Dry run and guide never execute. Reversible early steps can start while speech continues. Risky steps wait for final speech outside full takeover. Full takeover executes the voice command as given once Zenas arms it.

The observer watches continuous screen change after each action. It records before, transition and result timing, verifies expected labels, detects forbidden or missing result state, queues correction actions, and queues the next recovery step after a correction succeeds. Executor failure also enters the correction loop with bounded retries.

Direct desktop interaction stays in place. Visible mouse movement, real typing, keyboard control, PyAutoGUI, native Windows fallback, Playwright browser control, companion cursor state and relay submission all feed the same guarded action path. Terminal interaction is not part of the control path.

New endpoints cover concurrent state, start, stop, instruction, action and interrupt. State reports worker health, queue depth, stale frames discarded, maximum frame age, action latency, safety decisions and verification results. Runtime state persists locally in compact form.

Proof. Run proof_concurrent.py for the rehearsal scenario. It hears an instruction while speech continues, starts Photoshop before the sentence ends, observes loading and controls, moves and clicks, observes the result during operation, corrects a wrong tool mistake, accepts the next instruction while busy, cancels on barge in, and measures queue depth, stale discard, frame age, action latency and verification. No PC install or PC test runs until Zenas gives the go.
