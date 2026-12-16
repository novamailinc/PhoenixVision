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
