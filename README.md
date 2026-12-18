## Version 5.0.11 stale frame gate and focus hang fix

Frame sight adapts to measured capture cadence, persisted low gate values migrate to a 750 millisecond floor, and an action arriving between frames waits or captures fresh sight instead of refusing at once. A frozen capture still refuses after a bounded wait. Window titles and enumeration are time bounded, hung windows are skipped, focus runs as one timed operation, and actions serialize away from the state lock so frame, state and stop remain responsive. Windows capture uses native BitBlt with fast channel conversion. Detail in [RELEASE_NOTES_5_0_11.md](RELEASE_NOTES_5_0_11.md).

## Version 5.0.10 WhatsApp tasks, mouse guard fix

Zenas gives tasks to Phoenix on WhatsApp. Phoenix works the PC screen, mouse, keyboard and swarm through the relay and replies on WhatsApp. PC voice and the voice link are optional only and never required. The mouse guard now syncs to the real cursor before the first Phoenix action, so setup mouse movement after startup full takeover cannot disarm the session. External movement after Phoenix has acted still disarms. Detail in [RELEASE_NOTES_5_0_10.md](RELEASE_NOTES_5_0_10.md).

## Version 5.0.9 real Phoenix host, swarm agents, full takeover default

Phoenix reasoning now sits inside the persistent session through the host decision provider. Each wake observation is published with the freshest frame, Phoenix writes the decision naming that observation, and only validated actions return to the action lane. Live phone voice returns through the relay bridge into the same session, and wake works anywhere in the sentence, so Hello Phoenix acts the same as Phoenix at the start. Partial speech opens the awake window at once.

Seven swarm agents stand in reserve under main Phoenix. Atlas blue, Beacon red, Comet orange, Delta indigo, Ember green, Flare violet and Glint gold each keep the exact Phoenix arrow shape with thick white outline, reserved colour and tail badge. Each agent works a different program in its own isolated environment with separate display, home, focus, clipboard and observation, proven in the VM across Browser, Notepad, Document, Spreadsheet, Terminal, Files and Media in parallel. Cursor overlay presentation runs at 60 frames a second with continuous glide movement. Emergency stop disarms and stops the whole swarm.

Phoenix Vision starts in full access full takeover by default. Emergency stop, voice stop, disarm and mouse takeover end control for the live session, a stop file blocks startup arming until removed on the computer, and choosing a non full mode locally turns the startup default off. Detail in [RELEASE_NOTES_5_0_9.md](RELEASE_NOTES_5_0_9.md).

## Version 5.0.8 direct persistent Phoenix streaming session

Phoenix holds one direct connection and every lane stays live on it. Frame, audio, transcript, decision, action, verification and heartbeat run as separate lanes over the binary transport, so a spoken wake command reaches decision and action with no chat turn in between. The engine producer now pushes real PCM chunks and partial plus final transcript events on the same held connection beside screen frames. The session reconnects with bounded backoff, resumes with session id and acknowledgement cursor, falls back to a fresh hello when the engine restarted, heartbeats with measured round trips, and journals every stage. Wake gating and stop are safety only. Phoenix supplies the decision provider and owns reasoning. No keyword planning ships. Detail in [RELEASE_NOTES_5_0_8.md](RELEASE_NOTES_5_0_8.md). Proof in [PROOF_5_0_8.json](PROOF_5_0_8.json).

## Version 5.0.7 safety blockers fixed

Arm and mode authority stay on the computer. The relay can disarm and stop, and it can act only inside a session Zenas armed locally in a mode Zenas chose locally. Relay arm and relay settings requests are refused in the worker and in the relay agent. Guide and dry run hold every mutating path, including direct actions, published controller actions, concurrent proposals and browser actions. Local full access aligns the visible mode to full takeover, and choosing guide or dry run locally ends full takeover at once.

Precise direct and published actions need measured fresh sight from the capture path. A caller supplied frame age can never create sight evidence, so a direct published click with a claimed fresh age and no captured frame is refused as stale. Duplicate commands execute at most once. The published controller, the direct action path, the browser path and the relay request path keep executed records, and a replay returns the stored record instead of running again. Transcript queue sequence belongs to the relay, engine source sequence is kept separately, phone events cannot collide with engine events, and acknowledgement advances only in event order by event id. The workflow and DEB version both derive from version.json, with every version source checked before build.

## Version 5.0.6 persistent transcript queue and decision handoff

Partial and final speech recognition results now enter a persistent ordered queue on the machine, survive restart, relay as individual acknowledged events, and hand to the concurrent decision loop with one utterance id from first partial to final. The console voice section shows queue depth, relay waiting count, decision handoff count and recent partial and final rows. Detail in [RELEASE_NOTES_5_0_6.md](RELEASE_NOTES_5_0_6.md).

## Version 5.0.4 relay frame and transcript repair

Relay frames now carry capture completion time, bounded local and websocket operations, latest only frame replacement, control and audio priority, reconnect after send stalls, and exact counters. PC browser speech recognition sends partial and final transcripts beside real PCM, with exact unavailable state. Detail in [RELEASE_NOTES_5_0_4.md](RELEASE_NOTES_5_0_4.md).

Phoenix Vision

Phoenix Vision is Windows computer use software built from the OpenAI computer use repository structure, stripped of the parts that cause lag and weak accuracy, then advanced with Phoenix as the agent and model.

## Version 5.0.3 voice permission alignment

Browser microphone permission already allowed by Zenas is now the primary voice path. Console getUserMedia enumerates devices, exact device selection, live level and waveform bars, 16 kHz PCM to engine and relay, sounddevice fallback only. Windows cursor HCURSOR defect fixed with pointer safe handle types. Frame consumers share a 50 millisecond cache and preview plus relay rates are lowered for latency. Detail in [RELEASE_NOTES_5_0_3.md](RELEASE_NOTES_5_0_3.md).

## Version 5.0.1 PC defect fixes

Live PC logs exposed three wiring defects, all fixed. The relay agent polled an audio route the engine never implemented, returning repeated 404 with relay audio count 0. The engine now serves that route, starts real microphone capture, and streams real PCM chunks to the relay, with missing microphone returning an exact unavailable reason and backoff instead of log spam. The live desktop preview required an armed session, so it stayed dark blank while disarmed. Preview observation now renders while disarmed, control stays armed gated. Routine successful polls no longer flood the console log. Detail in [RELEASE_NOTES_5_0_1.md](RELEASE_NOTES_5_0_1.md).

## Isolated execution environment, version 5.0.1

Isolation is the whole environment, not merely the cursor. On Windows, the primary platform, every agent gets its own host process bound to a dedicated window station and desktop object, applications launched with lpDesktop naming that desktop, per agent profile, home, browser profile and clipboard, job object resource limits, permission scopes, window message and UI Automation routing to agent desktop handles, PrintWindow observation, and crash recovery that restarts disarmed. SwitchDesktop is never called, so the user desktop stays untouched. Actions windows runner smoke creates real desktop objects and launches applications on them. PC qualification on Zenas machine remains pending approval, and background input limits are named in RELEASE_NOTES_5_0_0.md.

Linux proof is secondary and live: three parallel agents on separate X servers with separate auth cookies, sessions, homes, clipboards and input, sandboxed applications with network deny, other agent home denied, scope refusals named, crash recovery disarmed, user cursor untouched at 321, 234 before and after. Proof in PROOF_5_0_0.json and proof_isolation screenshots.

## Virtual cursor

The agent own visible hand: a bold black arrow pointer with thick white outline and soft shadow, exact style chosen by Zenas. Each agent thread owns a separate cursor context bound to its target window, so parallel agents each show their own arrow in their own window while the user cursor stays untouched in background mode. States idle, listening, thinking, working, paused, error and done read from a tail badge plus motion. Visible curved movement, click pulse, drag trail and guide point ring included. Linux X11 shaped overlay proven live with screenshots in proof_cursor and numbers in PROOF_4_9_0.json. Windows layered click through overlay ships the same sprite, PC run pending approval.

## Benchmark

Phoenix Vision speed is measured in public with proof files in this repository. The numbers below come from the Linux proof runs recorded in [PROOF_4_5_0.json](PROOF_4_5_0.json), [PROOF_4_4_0.json](PROOF_4_4_0.json), [PROOF_LINUX_SPEED.json](PROOF_LINUX_SPEED.json), [PROOF_4_2_0.json](PROOF_4_2_0.json) and [PROOF_4_1_0.json](PROOF_4_1_0.json). [BENCHMARK.md](BENCHMARK.md) keeps the wider benchmark notes and targets.

### Latest measured results, version 5.0.7

Safety, control, transcript and frame proof on the Linux VM with an installed DEB. Proof files [PROOF_5_0_7.json](PROOF_5_0_7.json) and [PROOF_5_0_7_TRANSCRIPT.json](PROOF_5_0_7_TRANSCRIPT.json). Release notes [RELEASE_NOTES_5_0_7.md](RELEASE_NOTES_5_0_7.md).

| Area | Measured result | Proof detail |
| --- | ---: | --- |
| Relay arm authority | Relay arm and relay settings refused 400 | Arm and mode stay local. Relay disarm returned 200 with armed false |
| Guide hold | Relay click refused 403 in guide mode | Guide and dry run hold every mutating path |
| Measured fresh sight | Stale click refused at 1296.2 milliseconds | Limit 750.0 milliseconds. Caller supplied age creates no sight evidence |
| Duplicate command | Replay returned executed record, no extra click | Target clicks stayed 2 after the second distinct command and its replay |
| Mouse move | 15.65 milliseconds to target centre 250, 202 | Companion cursor on target, click and keyboard verified in the target window |
| Transcript queue | 4 saved, 2 waiting relay, 4 handed to decision | Partial and final order kept across restart, acknowledgement in event order |
| Frame stream | Worker frame age 8 milliseconds, perception age 27 milliseconds | 12 relay frames, sequences 1 to 12, zero worker rejections |
| Console preview | Continuous 69 frames, frame age label 229.32 milliseconds | Throttled VM capture and encode included. Encode mean 309.808 milliseconds in the sampled stream |
| Targeted tests | 43 Python tests OK plus worker node PASS | Relay agent, relay worker and controller. Full suite runs in Actions on Windows and Linux |

Physical PC microphone, physical PC control and Photoshop remain unproven until Zenas runs the approved build on his PC. Executor speed is not integrated decision speed. The live decision benchmark measured observation to decision at 7576.285 milliseconds mean through tool delivery, about 6.51 complete successful cycles a minute before batching gains, while capture, transport and execution stayed in milliseconds.

### Latest measured results, version 4.8.0

Linux completion pass before PC qualification. Proof files [PROOF_4_8_0.json](PROOF_4_8_0.json), [PROOF_LIVE_CLAUDE_100.json](PROOF_LIVE_CLAUDE_100.json), [PROOF_PRODUCTION.json](PROOF_PRODUCTION.json) and [PROOF_REAL_APPS.json](PROOF_REAL_APPS.json). Release notes [RELEASE_NOTES_4_8_0.md](RELEASE_NOTES_4_8_0.md). PC install kit [PC_INSTALL_KIT.md](PC_INSTALL_KIT.md).

| Area | Measured result | Proof detail |
| --- | ---: | --- |
| Live Muse decision cycles | 100 of 100 exact state, zero corrections | Ten randomised sheets, image editor, browser shape, file list, editor, terminal, dialogs, loading, layout change |
| Successful cycles a minute | 36.359 against prior 6.51 | Improvement 5.585 times through safe batch pipeline, exact verification kept |
| Verified actions per decision | 17.9 against prior 1 | 190 actions in 10 decisions, 179 transport verified |
| Observation to decision per sheet | 7105.543 milliseconds mean | Tool mediated receiving unchanged, gain is batching independent goals |
| Production readiness | 30 of 30 checks passed | Crash recovery disarmed, auth, scopes, limits, install and uninstall |
| Memory long session | RSS 49.14 MB flat over 3000 frames | Growth 0.0 MB, peak 49.2 MB, 289.0 frames a second capture |
| Real applications | Tk editor dialog and image viewer passed | LibreOffice GUI failed honestly, nogui variant on this box |

Batch typing defect fixed in this version. Batched type_text and press_key now reach the desktop, with type and key aliases normalised. Physical microphone, Windows PC qualification and Photoshop, real browser and real file manager compatibility remain named gates.

### Latest measured results, version 4.7.0

Stale damage tile composite defect closed with proof. Producer shadow verification is pixel exact before encode, tile batches carry generation and sequence identity, transport drops batches only as a whole and marks resync, and the consumer assembler never publishes a partial composite. Proof file [PROOF_4_7_0.json](PROOF_4_7_0.json), release notes [RELEASE_NOTES_4_7_0.md](RELEASE_NOTES_4_7_0.md), harness [tests/proof_composite_validity.py](tests/proof_composite_validity.py).

| Area | Measured result | Proof detail |
| --- | ---: | --- |
| Composite validity live cycles | 120 of 120 within tolerance | Window move, resize, hide, restore, dialog, loading, editor, rapid layout, fresh capture compared every cycle |
| Composite accuracy | Mean absolute difference 0.113, bad pixel fraction 0.002 | Tolerance mean at most 3.0 and bad fraction at most 0.02, raw shadow exact before encode |
| Tile and resync cycles | 112 tile, 12 full resync | Dropped tile injections 4, no partial publication |
| Observation ready live loop | 86.144 milliseconds mean, 86.969 median | Capture, ingest, assemble and publish on throttled shared CPU |
| Transport push to composite ready | 10.288 milliseconds mean, 3.087 median | 30 batches, capture to receive 5.328, receive to ready 1.978 in the sampled handoff |
| Test suite | 129 tests passed, 1 skipped | Includes composite validity, dropped tile, out of order batch and atomic transport tests |

Handoff stages are now stamped separately: capture, transport receive, observation ready, tool start, image injected, decision start and decision submit. The prior 7576.285 millisecond observation to decision term is host tool delivery plus model inference, while body stages measured milliseconds. No model inference reduction is claimed from this box.

### Latest measured results, version 4.6.0

Direct binary Muse session transport, damage tile streaming, fast stride context downscale and settle aware verification. Proof file [PROOF_4_6_0.json](PROOF_4_6_0.json), release notes [RELEASE_NOTES_4_6_0.md](RELEASE_NOTES_4_6_0.md).

| Area | Measured result | Proof detail |
| --- | ---: | --- |
| Live visual stream frame age | 8.779 milliseconds mean, 3.968 median, 18.705 p95 | 122 frames through direct transport, 98.4 percent under 50 milliseconds, one throttling spike 368.699 recorded |
| Live visual stream rate | 24.28 frames a second | Animated damage, tile packets only, capture mean 2.363 milliseconds, encode mean 2.342 milliseconds |
| Context frame loop | 73.49 frames a second | 960 wide large damage path, frame age mean 9.454 milliseconds, encode mean 1.123 milliseconds |
| Transport ping round trip | About 0.06 milliseconds median | Loopback binary framing, no HTTP polling, no base64 image turns |
| Audio observation push | 1.106 milliseconds | 16000 PCM bytes push to receive through the same connection |
| OSWorld style tasks | 10 of 10 steps verified, 2.761 seconds wall | Photoshop shape, loading settle, layout change, dialog, editor, file list, terminal, supersede, stale generation refused |
| Loading settle verification | Waited 969.703 milliseconds, 38 polls, then verified | Loading state waited out instead of misjudged as failure |
| Mouse through full loop | 1443.6 verified clicks a minute | 120 attempted, 120 received, fastest action speed, transport and verification included |
| Keyboard through full loop | 1000 characters in 0.094 seconds | Exact suffix receipt verified in the editor |
| Test suite | 119 tests passed, 1 skipped | Includes direct transport, tile damage, fast downscale and settle tests |


### Live Muse decision benchmark

Muse itself chose every action from the observation image. No deterministic stand in. Ten cycles, nine of ten goals completed, ten of ten cycles verified, one correction after layout move. Proof file [PROOF_LIVE_CLAUDE_DECISION.json](PROOF_LIVE_CLAUDE_DECISION.json), harness [tests/proof_live_claude_decision.py](tests/proof_live_claude_decision.py).

| Stage | Mean | Median | p95 | Max |
| --- | ---: | ---: | ---: | ---: |
| Frame age, capture to transport receive | 9.858 ms | 4.231 ms | 59.56 ms | 74.083 ms |
| Observation ready to decision submitted, Muse receiving plus inference plus submission through tools | 7576.285 ms | 7130.647 ms | 11598.36 ms | 11598.36 ms |
| Decision to submit | 11.37 ms | 11.704 ms | 22.982 ms | 22.982 ms |
| Submit to verified, loading settle included | 290.903 ms | 150.421 ms | 960.841 ms | 960.841 ms |
| Executor elapsed | 63.031 ms | 62.389 ms | 95.271 ms | 95.271 ms |
| Complete cycle | 9215.406 ms | 8764.354 ms | 13099.291 ms | 13099.291 ms |

Complete successful cycles at the mean: 6.51 a minute. PhoenixVision capture, transport and execution are milliseconds. Muse receiving in this environment is tool mediated and takes seconds, so integrated decision speed does not yet match a direct streaming model session. That gap is the next correction lane, named plainly.

Version 4.5.0 results below remain for comparison. Live stream was 11.4 frames a second with frame age mean 78.01 milliseconds. Version 4.6.0 live stream is 24.28 frames a second with frame age mean 8.779 milliseconds on the same throttled proof machine.

| Area | Measured result | Proof detail |
| --- | ---: | --- |
| Mouse verified clicks | 2510.2 clicks a minute | 120 attempted, 120 received, mean 23.9 milliseconds a click |
| Keyboard injection | 18713 characters a second | 1000 characters into a real text editor |
| Keyboard received exact | 5371 characters a second | End to end receipt matched the sent text exactly |
| Live video stream | 11.4 frames a second | 90 frames and 90 packets in 7.919 seconds, resize and JPEG encode included |
| XShm capture | 7.746 milliseconds mean | Maximum 59.566 milliseconds in the live stream loop |
| Frame age | 78.01 milliseconds mean | Maximum 182.33 milliseconds in the live stream loop |
| Quiet screen deduplication | 20 of 20 | Empty XDamage meant no encode for quiet frames |
| Long capture loop | 1500 frames | Resident memory flat, two cached shared segments |
| Test suite | 110 tests passed | Includes XShm and XDamage tests |

### Mouse, drag, scroll, scheduler and interrupt

| Run | Verified result | Detail |
| --- | ---: | --- |
| Version 4.5.0 native X11 grid | 2510.2 clicks a minute | 120 of 120 received, mean 23.9 milliseconds |
| Version 4.4.0 XTest grid | 1347.7 clicks a minute | 337 attempted, 337 landed, 100 percent on target, mean 44.5 milliseconds |
| Version 4.4.0 agent protocol clicks | 30 of 30 landed | Mean round trip 90.04 milliseconds through the formal Muse session interface |
| Version 4.3.1 sustained grid, mouse speed 3 | 672.9 clicks a minute | 674 verified clicks in 60.1 seconds, 100 percent on target, mean latency 89.15 milliseconds, p95 latency 161.52 milliseconds, average travel 777.5 pixels |
| Version 4.3.1 fastest grid, default mouse speed 1 | 334.2 clicks a minute | 100 percent on target, mean latency 179.54 milliseconds, average travel 806.5 pixels |
| Version 4.3.1 burst grid | 661.5 clicks a minute | 15 second burst, 100 percent on target |
| Version 4.3.1 same target burst | 2205.8 clicks a minute | 10 second burst, 100 percent on target |
| Version 4.3.1 fast grid, mouse speed 1 | 184.7 clicks a minute | 100 percent on target |
| Version 4.3.1 balanced grid, mouse speed 1 | 90.1 clicks a minute | Human pace setting, 100 percent on target |
| Scheduler through persistent controller | 708.2 verified clicks a minute | 120 scheduled, 120 executed, 120 verified, mean action latency 83.264 milliseconds, p95 action latency 142.285 milliseconds |
| Interrupt queued work | 2.632 milliseconds | 50 queued actions interrupted and all 50 dropped |
| Drag | 279.7 drags a minute | 20 drags, 456 motion events received |
| Scroll burst | 7845.1 scroll actions a minute | 20 actions, 60 wheel events received. This was a short burst, not a sustained minute |

### Keyboard and clipboard

| Run | Measured result | Detail |
| --- | ---: | --- |
| Version 4.5.0 keyboard injection | 18713 characters a second | 1000 characters |
| Version 4.5.0 keyboard received exact | 5371 characters a second | Received text matched exactly |
| Version 4.4.0 native XTest keyboard | 1515.5 characters a second | 53 characters, 58 key events, received exact |
| Version 4.4.0 agent protocol keyboard | 1483.2 characters a second | 90674 key events a minute, received exact |
| Version 4.3.1 typing | 178.6 characters a second | 57 characters, 59 key events received |
| Clipboard set | 3.061 milliseconds mean | X selection clipboard, read back exact |
| Native paste | 0.19 milliseconds | Paste verified by copy back |
| Agent protocol paste | 85.66 milliseconds | Paste verified by copy back through the session interface |

### Screen capture and live stream

| Run | Measured result | Detail |
| --- | ---: | --- |
| Version 4.5.0 XShm full capture in stream loop | 7.746 milliseconds mean | MIT SHM shared memory through XShmGetImage, XDamage exact change rectangles |
| Version 4.5.0 live stream frame age | 78.01 milliseconds mean, 182.33 milliseconds maximum | 90 frames, 90 packets, 11.4 frames a second end to end |
| Version 4.5.0 crop 480 by 320 | 0.426 milliseconds mean in proof file | Release run recorded 1.363 milliseconds |
| Version 4.4.0 crop 320 by 180 | 6.63 milliseconds mean | Xlib capture path before real XShm capture |
| Version 4.4.0 crop 640 by 360 | 12.21 milliseconds mean | Xlib capture path before real XShm capture |
| Version 4.3.1 crop 320 by 180 | 1.04 milliseconds mean | Low resolution crop path |
| Version 4.3.1 crop 640 by 360 | 28.74 milliseconds mean | Low resolution crop path |
| Version 4.3.1 full frame 1920 by 1080 | 1965.23 milliseconds mean | Old Xlib full frame path under software rendering, kept here to show the lag that XShm capture replaced |
| Version 4.1.0 visual stream rehearsal | 60 frames offered, 38 sent, 23 deduplicated | Average frame age 19.52 milliseconds, maximum 90.41 milliseconds, 318000 bytes sent, 33985400 bytes saved |

### Concurrent runtime and audio stream

| Run | Measured result | Detail |
| --- | ---: | --- |
| Early action before sentence end | 77.12 milliseconds early action delay | Version 4.2.0 concurrent scenario |
| Average action latency | 78.063 milliseconds | Maximum 352.931 milliseconds |
| Maximum frame age at action | 295.325 milliseconds | Stale frames discarded 362, overlap events 352 |
| Verification | 7 verified, 1 failed, 1 correction | Wrong tool mistake detected and corrected |
| Audio stream rehearsal | 30 audio tokens, 3 partial transcripts, 3 early plans | 1 cancellation and 1 barge in |
| Audio engine chunk processing, version 4.3.1 | 163540.3 chunks a second | Realtime factor 3270.8 on PCM chunk processing |
| Audio pipeline, version 4.5.0 | 2938 chunks a second in proof file | 5000 chunks with buffering and backpressure. Release run recorded 3137 chunks a second |

### Method and counting rule

Environment for the Linux numbers was a Linux virtual machine with Xvfb virtual display at 1920 by 1080 and throttled shared CPU. The target grid application logged every landed click with cell identity. Only clicks received on the intended cell counted as verified. Attempted, landed and verified counts were tracked separately. Keyboard speed counted injection and end to end exact receipt separately, because injection alone can hide application lag. Live stream speed included capture, resize and JPEG encode. Frame age came from capture timestamps in stream packets. XDamage rectangles proved which screen regions changed. Quiet screens deduplicated when damage was empty.

### Reproduce the proof runs

Run from the repository root on a Linux X11 session or virtual display for the native Linux proof. Windows proof still needs a Windows PC run with Zenas approval.

```text
python3 tests/proof_direct_transport.py
python3 tests/proof_xshm_xdamage.py
python3 tests/proof_stream_audio.py
python3 tests/proof_concurrent.py
python3 tests/proof_published.py
python3 -m unittest discover tests
```

### Honest limits

Executor speed excludes model reasoning time between decisions, so these numbers are not a full task speed claim. This Linux box has no sound device, so persistent microphone capture, speaker playback and room echo remain unproven here even though the audio pipeline numbers above are measured. No Photoshop, browser or file manager is installed on this Linux box, so those exact applications remain unproven here. LibreOffice Writer opened no window within 60 seconds on this throttled box and was terminated, so real LibreOffice interaction is unproven here. No XFCE session is installed here. Windows PC install and test remain unproven until Zenas gives the go. Wayland is a separate backend and is refused plainly by the X11 path.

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

A lightweight persistent controller now sits inside the engine and works with the continuous visual stream, the streamed audio engine and the concurrent runtime. It keeps worker heartbeat, companion cursor state, mode, generation, last instruction, last result and responsive metrics in compact saved state. Settings and metrics persist across restart. Phoenix Vision starts in full access full takeover by owner default. Emergency stop and disarm end control for the live session, and a stop file blocks startup arming until removed on the computer.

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
