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
Continuous voice transcript events, real microphone PCM streaming, and an Agent Audio Interface to Muse.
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

Phoenix Vision uses four overlapping lanes: live visual stream, live audio stream, agent perception and reasoning, and computer actions. Visual frames and audio chunks keep flowing while actions run. Perception consumes the latest visual and audio state without waiting for a complete screenshot action cycle. Actions execute from their own queue while streaming continues.

Version 4.1.0 continuous sight and streamed voice

Continuous visual streaming. The agent no longer requests a screenshot for every step. A low resolution context stream flows continuously with sequence numbers, capture timestamps, frame age, change regions and temporal phase. Unchanged frames are deduplicated. Width, frame rate and quality adapt from measured encode cost, frame age and consumer lag. A bounded buffer drops stale frames under backpressure instead of queueing old sight. Reconnect resumes from the last sequence and reports any gap. Privacy zones and blocked windows are painted out before encoding. Hardware encoding through ffmpeg is probed where available, with honest software fallback, and every packet names the encoder that actually produced it.

High resolution crops on demand. General context stays small. When a small control needs precision, a full resolution crop is requested around the point of interest, and crop points map back to exact screen coordinates.

Temporal understanding. Marking an action records the before frame. Changing frames after the mark are transition. The first settled frame is result. The runtime can tell a button before a click from the change the click caused and from the settled interface.

Streamed audio. Real microphone PCM is captured with timestamps, chunked at 16 kHz mono, marked by voice activity, buffered with backpressure, and delivered incrementally through the Agent Audio Interface in a format the host agent supports: direct PCM stream, incremental transcripts, or a host declared audio token format through an adapter. Phoenix Vision is not an AI model. Muse understands speech, reasons, and decides. Handcrafted energy, pitch, and crossing values are acoustic features for voice activity and timing only, never learned speech tokens. Persistent capture supports device selection and recovery after disconnection. Streaming playback carries agent speech with echo cancellation against the playback reference and immediate flush on barge in. Partial transcripts feed incremental intent extraction from the stable prefix. Early plans form before the sentence ends, so open my browser can be ready while go to GitHub find my repository is still being spoken. Barge in stops spoken output. A direction change cancels and supersedes the forming plan immediately. Wake phrases and mute are enforced in the audio engine.

Safe gating by mode. Dry run and guide never execute. Background and drive execute reversible early steps only. Risky steps wait for final speech outside full takeover. Full takeover executes the voice command as given once Zenas arms it. Stop and cancel phrases always win.

New endpoints. Visual state, visual stream, visual crop, temporal mark, audio stream, intent feed and plan cancel sit beside the existing stream, voice, frame, browser and action endpoints. Playwright, PyAutoGUI, visible mouse, real typing, companion cursor and relay integration remain in place.

Proof. Run tests/proof_stream_audio.py for rehearsal numbers covering frame counts, deduplication, bytes saved, frame age, temporal phases, crop, acoustic features, partial intent, early plans, cancellation and barge in. No PC install or PC test runs until Zenas gives the go.

Version 4.2.0 concurrent model and execution

Phoenix Vision now runs a persistent asynchronous event driven runtime. Screen capture, audio capture, multimodal streaming, safety checking, action control and observation are separate workers. They communicate through bounded queues carrying timestamped events. Capture and hearing keep flowing while the model reasons and while desktop actions execute. The model consumes coalesced latest sight and speech instead of waiting for a complete screenshot action cycle.

Stale sight cannot accumulate. Visual and model queues keep latest state, discard obsolete intermediate frames, retain compact timing summaries for transitions, and report depth, discarded stale frames and frame age. Click, typing and other precise actions pass a frame age gate before execution. A slow model with fast capture therefore reacts to current sight, not sight from seconds ago.

Actions are scheduled by priority. Stop and correction work outrank user work, and user work outranks background work. A newer instruction can arrive while the current task is still running. Barge in and direction change cancel queued old generation work immediately. Safety checks every proposal for mode, generation, blocked terms, visible control and frame age. Dry run and guide never execute. Reversible early steps can start while speech continues. Risky steps wait for final speech outside full takeover. Full takeover executes the voice command as given once Zenas arms it.

The observer watches continuous screen change after each action. It records before, transition and result timing, verifies expected labels, detects forbidden or missing result state, queues correction actions, and queues the next recovery step after a correction succeeds. Executor failure also enters the correction loop with bounded retries.

Direct desktop interaction stays in place. Visible mouse movement, real typing, keyboard control, PyAutoGUI, native Windows fallback, Playwright browser control, companion cursor state and relay submission all feed the same guarded action path. Terminal interaction is not part of the control path.

New endpoints cover concurrent state, start, stop, instruction, action and interrupt. State reports worker health, queue depth, stale frames discarded, maximum frame age, action latency, safety decisions and verification results. Runtime state persists locally in compact form.

Proof. Run tests/proof_concurrent.py for the rehearsal scenario. It hears an instruction while speech continues, starts Photoshop before the sentence ends, observes loading and controls, moves and clicks, observes the result during operation, corrects a wrong tool mistake, accepts the next instruction while busy, cancels on barge in, and measures queue depth, stale discard, frame age, action latency and verification. No PC install or PC test runs until Zenas gives the go.

Version 4.3.1

Real backend only. The shipped Windows path contains no mock, demo, rehearsal, or fake backend. Auto mode tries the real PyAutoGui backend first, then the real native Windows backend. If neither can start, Phoenix Vision stops with the exact reason and simulates nothing. Test doubles live under tests only, are excluded from the install package, and can never be selected in the product.

Phoenix Vision is now a published interaction agent with direct desktop interaction, not terminal interaction. The normal path is the desktop shortcut, the Phoenix Vision window, the tray icon and the companion cursor. A double click launcher opens the product with no terminal window. Terminal use stays for developer diagnostics, repair and proof runs.

A lightweight persistent controller now sits inside the engine and works with the continuous visual stream, the streamed audio engine and the concurrent runtime. It keeps worker heartbeat, companion cursor state, mode, generation, last instruction, last result and responsive metrics in compact saved state. Settings and metrics persist across restart. Armed control and full takeover never survive restart, so Phoenix Vision always starts disarmed after a crash or reboot and Zenas arms it again.

Actions are scheduled by priority. Stop work comes first, correction work comes next, user work follows and background work runs last. Voice stop, barge in, direction change, tray emergency stop and the Phoenix Vision window emergency stop interrupt immediately. Queued work from an older generation is dropped, and an action that was already running is marked interrupted with no correction queued after it.

Direct desktop interaction runs through the same guarded action path as the bridge. Visible mouse movement, real clicking, dragging, scrolling, real keyboard typing, key presses, element targeting, window focus, application launch and Playwright browser control all pass the armed session check, the scope check, the stale sight check and the risk check. Guide mode and dry run hold desktop actions. Sight that is too old cannot drive a precise click, typing, key or drag action.

Verification uses continuous observation. Each scheduled action can name the expected visible label. After execution the controller checks the visible interface labels, records pass or fail, and queues a bounded correction when the expected state is missing. Metrics report action latency, frame age and interrupt time with average, median, ninety fifth percentile and maximum values, plus counters for scheduled, executed, dropped and refused work.

The tray icon now opens Phoenix Vision, gives full access, sends emergency stop, checks for updates and quits, beside the existing start, stop and folder actions. Its tooltip follows the companion cursor state from the controller. The Phoenix Vision window emergency stop and update check use the same controller endpoints. Update checking reads the published version file and reports whether a newer version exists. Installing an update always needs consent, and nothing updates silently while control is armed. Relay health reports latency and detail.

New endpoints cover controller state, tray state, instruction, action, interrupt, heartbeat, update check and relay health. Bridge status now includes the published controller snapshot beside the concurrent runtime state. Arming and disarming the bridge keeps the controller, the concurrent runtime and the tray in the same state.

Proof. Run tests/proof_published.py for the rehearsal scenario. It arms full takeover in rehearsal, hears an instruction, schedules launch, click and background work by priority, verifies visible labels, corrects a wrong result, interrupts queued work on barge in, saves a result, restarts disarmed with the last instruction kept, and measures latency, frame age, interrupt time, tray state, update check and relay health. Read USER_GUIDE.md for plain use and RELEASE_NOTES_4_3_0.md for the release summary. No computer install or computer test runs until Zenas gives the go.

Version 4.4.0

External agent integration is a formal interface, phoenix.agent/1. Muse opens an authenticated session, receives screen, audio and transcript observations, submits mouse, keyboard and clipboard actions, and receives acknowledgements, execution errors and verification results. Heartbeat, reconnect replay, backpressure, interrupt and supersede generations are built in. Muse owns intelligence, reasoning, planning and decision. Keyword intent and keyword planning were removed. Speech is an observation for Muse, and local matching is instant stop safety only.

Keyboard, clipboard and mouse are Phoenix own operating tools. Native Linux X11 is a major platform with XTest input, window discovery and focus, EWMH activation for XFCE and other window managers, X selection clipboard, capture with tile change detection, and display recovery. Wayland is detected and refused plainly as a separate backend path. Measured native XTest speed on the Linux virtual desktop: 1347.7 verified clicks a minute, keyboard 1515.5 characters a second exact, clipboard set about 3 milliseconds. Read RELEASE_NOTES_4_4_0.md and PROOF_4_4_0.json for numbers and limits.

Version 4.5.0

Real XShm and XDamage capture is the Linux live stream path. MIT SHM shared memory frames through XShmGetImage, exact XDamage change rectangles mapped to tiles, damage driven deduplication, adaptive crop capture at crop size, privacy painting before encode, capture method and frame age in every packet. Fallback to Xlib get_image with tile signatures names its exact reason. Wayland remains separate and refused plainly. Keyboard injection measured 18713 characters a second with end to end exact receipt at 5371 characters a second in the real world proof, mouse 120 of 120 verified clicks at 2510.2 a minute, live stream 11.4 frames a second end to end on the throttled Linux box with frame age mean 78.01 milliseconds. Read RELEASE_NOTES_4_5_0.md and PROOF_4_5_0.json for numbers and honest limits. No PC install or PC test until Zenas gives the go.
