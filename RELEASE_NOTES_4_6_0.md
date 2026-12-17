Phoenix Vision 4.6.0 direct session transport and frame age under 50 milliseconds

What changed

Direct Muse session transport. One persistent binary streaming connection now carries screen observations, audio observations, transcript observations, action submissions, acknowledgements, execution errors, verification results, interrupt and supersede. No HTTP polling for the agent loop. No tool file exchange. No base64 image turns. Screen frames travel as raw JPEG bytes behind a compact binary header. Audio travels as raw PCM bytes. Control messages travel in the same stream and are never dropped. Screen and audio queues keep latest sight only and drop stale frames with a counter, so slow reasoning never builds seconds of old sight. The transport listens on port 8767 by default beside the HTTP bridge, with the same token authentication. Wrong tokens are refused. Stale generation actions are refused. Interrupt drops queued stale sight at once.

Damage tile streaming. A small screen change now encodes only the damaged tiles at native resolution instead of a full context frame. A button hover, a typed character and a spinner each cost one tile encode. Large damage still sends one context frame from the same capture. Quiet screens send nothing. Privacy zones paint out before encoding on both paths.

Fast context downscale. Integer factor stride sampling replaced the resampling resize on the context path after measurement showed about ten times lower cost on the proof machine. The context stream carries general understanding only. Precision sight comes from native resolution crops and damage tiles, never from the downscale. Adaptive ladder widths now favour integer stride factors, and pressure starts at the 50 millisecond frame age target instead of hundreds of milliseconds past it.

Settle aware verification. Verification waits while a loading label is present or visible state keeps changing, then judges the settled state. A slow application is measured with waited time and poll count, not misjudged as a failed action. The concurrent observer also expires verification deadlines while frames keep flowing, which fixes corrections starving on a busy screen, and it never verifies during loading.

Thread safe X11 backend. Capture producer, executor and verifier run concurrently by design and share one Xlib connection. Every connection use now serialises on a reentrant lock. Concurrent use previously corrupted requests and hung verification.

Update check compares versions properly. An older manifest no longer counts as an update.

Measured proof, Linux Xvfb 1920 by 1080, throttled shared CPU, proof file PROOF_4_6_0.json

Live visual stream through the direct transport, animated damage: 122 frames in 5.025 seconds, 24.28 frames a second, frame age mean 8.779 milliseconds, median 3.968, p95 18.705, 98.4 percent of frames under 50 milliseconds. Capture mean 2.363 milliseconds, encode mean 2.342 milliseconds. One throttling spike reached 368.699 milliseconds and is recorded, not hidden.

Context frame loop, large damage path, 960 wide: 73.49 frames a second, frame age mean 9.454 milliseconds, median 2.54, encode mean 1.123 milliseconds.

Transport ping round trip median about 0.06 milliseconds on loopback. Audio observation push to receive 1.106 milliseconds for 16000 PCM bytes. Transcript observation received through the same connection.

OSWorld style tasks through the full loop: 10 steps, 10 verified, wall time 2.761 seconds. Photoshop shape select, remove background with loading settle waited 969.703 milliseconds across 38 polls and then verified, save after unexpected layout change, dialog confirm, editor focus and exact typing, file list selection of photo.png, terminal entry exact, supersede task completion, stale generation refused.

Mouse through the full integrated loop: 120 attempted, 120 received, 1443.6 verified clicks a minute at fastest action speed. Keyboard through the full loop: 1000 characters submitted in 0.094 seconds with exact suffix receipt verified in the editor.

Test suite: 119 tests passed, 1 skipped, including 9 new direct transport, tile damage, fast downscale and settle tests.

Honest limits

The decision function in the proof is deterministic and stands in for Muse reasoning to isolate transport and body speed. Model inference time is not measured in this box and is never claimed. What changed is that model decision is now the only remaining term in the loop instead of tool file delay measured in seconds in the previous integrated test.

No sound device on this Linux box. Audio observation push is measured with PCM chunks through the transport. Microphone and speaker hardware remain unproven here.

No Photoshop, browser or file manager installed here. The Tk suite is the Photoshop shape scenario, named as such.

Windows PC install and test remain unproven until Zenas gives the go. No final file is presented. Corrections continue.
