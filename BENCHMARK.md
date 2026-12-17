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

Phoenix Vision extreme benchmark

Skydive public claims checked December 16 2026

Live entire desktop video. Voice as audio tokens. Starts before the sentence ends. Own cursor. Overlay text and drawings. Custom instructions. Model speed Default and Fastest. Action speed Deliberate, Balanced, and Fast. Response time claim 17 times Default and 26 times Fastest against prior computer use with the same model. OSWorld 2.1 claim about 2 minutes a task against 11 minutes at similar accuracy. No public frame rate, resolution, codec, bandwidth, frame age, or accuracy percentage. No independent benchmark yet.

Grok Bot public shape checked December 16 2026

Always on shared cloud Linux computer. Parallel bots. Plugins and MCP. Skills and routines. Teach a task. Auto Review approvals. Takeover for passkey and captcha. Optional local control. No public desktop latency or OSWorld benchmark found.

Muse public shape checked December 16 2026

Claude Duet has its own cloud computer and browser, proactive work, Mac computer use beta with per app approval, screenshots saved, and voice call. Claude API computer use has screenshot and zoom tools executed by the client harness. Public model accuracy is strong, but the loop is screenshot based, not live desktop video with voice tokens.

Phoenix Vision measurement rule

Measure frame age, capture time, encode time, transport time, decision time, action time, verification time, voice partial latency, voice final latency, barge in latency, click error, element targeting accuracy, task success, recovery time, stream bandwidth, and correct clicks a minute. Never claim speed from raw clicks alone.

Phoenix Vision targets

Reaction p50 under 150 milliseconds on local network.
Frame age p90 under 100 milliseconds.
Correct clicks above 350 a minute in microbench with at least 99 percent inside target.
Voice partial action under 300 milliseconds from keyword.
Task time at least 20 percent below Skydive at equal or better success when both can be tested on the same tasks.

Extreme features added

Hybrid accessibility, DOM, CDP, element, template, pixel, vision, and zoom routing.
Speculative parallel branches with undo journal rollback.
Multi session parallel control.
Full duplex voice with spoken replies, negation handling, and barge in redirect.
Independent verification and recovery.
Teach skill deterministic replay.
Provenance memory with forget control.
Ghost preview and confidence heatmap.
Risk scored actions.
Never retake pointer without explicit resume.
Live latency HUD and adaptive stream routing.
Open benchmark traces.
Windows first.
No API key.
No Tailscale.

Measured Linux speed proof December 17 2026

Virtual display 1920 by 1080, target grid logging landed clicks, only on target clicks counted. Baseline after Linux start fix only was 29.4 verified clicks a minute balanced and 39.8 fastest, root cause PyAutoGUI timed move step explosion. Final sustained 60 seconds fastest mouse speed 3 was 672.9 verified a minute at 100 percent on target. Fastest default mouse speed was 334.2 verified a minute at 100 percent. Scheduler path 708.2 verified a minute. Interrupt 2.632 milliseconds for 50 queued actions. Capture crop 320 by 180 averaged 1.04 milliseconds, crop 640 by 360 averaged 28.74 milliseconds, full frame averaged 1965.23 milliseconds under software rendering. Audio engine processed 163540.3 chunks a second. Executor numbers exclude model reasoning time. Full record in PROOF_LINUX_SPEED.json.

Published benchmark tables now live in README.md under Benchmark, with mouse, keyboard, clipboard, drag, scroll, scheduler, interrupt, screen capture, XShm, XDamage, live video frame age, audio stream, concurrent runtime, long loop memory and test counts. Latest version 4.5.0 proof is PROOF_4_5_0.json: mouse 2510.2 verified clicks a minute with 120 of 120 received, keyboard injection 18713 characters a second and received exact 5371 characters a second, live stream 11.4 frames a second with capture mean 7.746 milliseconds and frame age mean 78.01 milliseconds, quiet deduplication 20 of 20, audio pipeline 2938 chunks a second in proof file, long loop 1500 frames with resident memory flat, full suite 110 tests passed. Honest limits stay in README.md: executor speed excludes model reasoning, no audio hardware here, no Photoshop browser or file manager here, Windows PC unproven until Zenas gives the go.


Version 4.6.0 direct transport measured December 17 2026

Direct binary Muse session transport replaced HTTP polling and tool file exchange for the agent loop. Damage tiles encode only changed regions at native resolution. Context downscale uses integer stride sampling. Verification waits for loading settle. Live visual stream through the transport measured 24.28 frames a second with frame age mean 8.779 milliseconds, median 3.968, p95 18.705, 98.4 percent under 50 milliseconds, against 11.4 frames a second and 78.01 milliseconds mean in version 4.5.0 on the same throttled proof machine. Context frame loop measured 73.49 frames a second with frame age mean 9.454 milliseconds. Transport ping median about 0.06 milliseconds. Audio observation push to receive 1.106 milliseconds. OSWorld style tasks 10 of 10 steps verified in 2.761 seconds wall, loading settle waited 969.703 milliseconds then verified. Mouse through the full loop 1443.6 verified clicks a minute, 120 of 120 received. Keyboard through the full loop 1000 characters in 0.094 seconds exact suffix. Test suite 119 passed, 1 skipped. Decision function in the proof is deterministic and stands in for Muse reasoning to isolate transport and body speed. Model inference time is not measured in this box. Full record in PROOF_4_6_0.json.

Live Muse decision benchmark measured December 17 2026

Muse itself was the reasoning agent, choosing each action from the observation image, no deterministic stand in. Ten cycles on Linux Xvfb 1920 by 1080 through direct transport: select subject, remove background with loading settle, save after layout change, dialog confirm as one correction, editor focus, editor exact text, photo.png selected, terminal focus, browser Go page loaded. Nine of ten goals completed, terminal typing displaced by the correction cycle, ten of ten cycles verified by transport. Frame age capture to transport receive mean 9.858 milliseconds, median 4.231, p95 59.56, max 74.083. Observation ready to decision submitted, which includes tool delivery to Muse, image reading, model inference and decision submission together, mean 7576.285 milliseconds, median 7130.647, p95 11598.36, max 11598.36. Decision to submit mean 11.37 milliseconds. Submit to verified mean 290.903 milliseconds, median 150.421, p95 960.841 including loading settle waits. Executor elapsed mean 63.031 milliseconds. Complete cycle mean 9215.406 milliseconds, median 8764.354, p95 13099.291, which is 6.51 complete successful cycles a minute at the mean. PhoenixVision body is milliseconds, Muse receiving through tools is seconds, and that remaining lag is named plainly instead of hidden. Damage tile composite stale regions after layout move caused the correction and are recorded as a defect. Full record in PROOF_LIVE_CLAUDE_DECISION.json, harness in tests/proof_live_claude_decision.py.
