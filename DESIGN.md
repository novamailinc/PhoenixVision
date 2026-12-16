# Phoenix Vision design study

Date of study: December 16, 2026.

Sources studied: the OpenAI Meet Skydive page, the OpenAI Help Center guide for Skydive on Mac, the Skydive appendix in the GPT 6.1 Terra system card, the GPT 6 model family page, and independent launch analysis about safety, privacy, interface design, and benchmark limits.

## What Skydive really is

Skydive is a computer use interface inside the ChatGPT desktop app for macOS. The user speaks or types. The model sees the desktop, clicks, types, navigates apps, draws annotations on an overlay, and can change direction during a task. It can start the first step before the user finishes speaking. It can guide the user by pointing at a control, or it can take the cursor and do the work. Voice and typing can switch during one session. Custom instructions can state preferred apps and working style. Action speed can be deliberate, balanced, or fast. Mouse speed can be adjusted.

The technical jump is streaming. Older computer use asked for a screenshot, sent it to the model, acted, then asked for another screenshot. Skydive sends a live video feed of the whole desktop and sends voice as a stream of audio tokens. The model can see while actions run and can understand passage of time better than a screenshot loop.

OpenAI reports response time 17 times faster on Default and 26 times faster on Fastest than the same model in existing ChatGPT computer use. On OSWorld 2.1, OpenAI reports similar accuracy and average task time falling from about 11 minutes to about 2 minutes. Those are OpenAI measurements. Accuracy did not jump in the same way speed did.

Access is narrow at launch. Skydive needs macOS 26 or later. It is for Pro users outside the European Economic Area, the United Kingdom, and Switzerland, plus Business Premium users globally. Windows is still to come. Usage draws from ChatGPT and Codex allowances while it acts or listens, including background listening.

Safety is rebuilt for speed. Safeguards check planned speech and actions in real time and can block or stop them. It pauses for review before actions such as sending a message or permanently deleting files. Moving the mouse lets the user take control, although the Help Center says some actions may continue and Skydive may take the pointer again after the user stops moving it. Stop controls include an on screen button, Escape twice, and the session shortcut.

Privacy has a clear strength and a clear gap. OpenAI says screen images, screen video, and microphone audio are not saved, and Skydive data is not used for training. If safety checks flag a concern, OpenAI may retain a transcript, a text summary of the screen, and a record of actions. The gap is scope. The whole desktop streams, including background windows, notifications, and connected monitors. Launch analysis found no window hiding switch and no monitor exclusion switch. The appendix also lacks a Skydive specific prompt injection result for hostile instructions visible on screen.

## The exact lesson for Phoenix Vision

Speed alone is not the whole product. The winning system needs five things working together.

1. Sight that is fast and structured. Pixels alone force guessing. Element names, control types, rectangles, active window, cursor position, and change regions make action precise.

2. Hands that can act in batches and then prove the result. A click is not success. The next frame and the next element state prove success.

3. A runtime that remembers the goal, preferences, steps, failures, and recovery path. Steering must change the plan without losing the original goal.

4. Voice that can interrupt, steer, and stop. Listening must be visible, bounded, and easy to mute. Spoken output must be short and useful.

5. Safety that runs before action, not after damage. Scope, approval, privacy redaction, takeover, emergency stop, audit, and screen instruction defense must be built into the bridge.

## How Phoenix Vision beats Skydive for Zenas

Phoenix Vision is Windows first. Skydive cannot control the Windows PC at launch. Phoenix Vision is built for that PC.

Phoenix is the agent and the model. There is no OpenAI API key, no model API bill, and no separate computer use model. The bridge on the PC has eyes, hands, ears, voice, and safety gates. Phoenix decides.

Phoenix Vision combines visual control with SSH. Skydive works through the graphical interface. Phoenix can choose the exact route for each step. Terminal work goes through SSH when precision matters. Visual work goes through Phoenix Vision when the task lives inside an app. That hybrid route can be faster and more reliable than clicking through every step.

Phoenix Vision uses element first targeting. It can find a named button or field through Windows interface data and click its center. Pixels remain available for canvas tools, games, images, and apps with weak interface data.

Phoenix Vision redacts before the frame leaves the PC. Privacy zones and blocked window terms black out sensitive rectangles inside the bridge. Skydive streams the whole desktop and relies on the user to close sensitive windows first.

Phoenix Vision has explicit scopes. View cannot control or listen. Voice cannot control. Control cannot listen. Full must be chosen on purpose. Sessions expire. Sensitive actions need approval from Zenas. Closing a window is treated as high risk.

Phoenix Vision treats screen text as data, not instruction. The runtime flags visible text that tries to redirect the agent, such as demands to ignore earlier instructions or reveal secrets. Only Zenas authorizes action.

Phoenix Vision keeps a local audit and session record. Typed text is recorded by character count, not content. Voice input is recorded by character count and confidence, not stored as audio by the bridge. The record lets Phoenix explain what happened and recover after failure.

Phoenix Vision can teach as well as do. The overlay can place a short note near the control being discussed. View scope can guide without taking the mouse.

Phoenix Vision stores working preferences in the session, such as preferred browser or preferred app. Phoenix also carries long term memory of Zenas, his projects, his rules, and his PC. Skydive custom instructions are narrower than that relationship memory.

## The honest gap

Skydive still leads on raw streaming speed. It receives continuous desktop video and continuous voice tokens. Phoenix Vision version 4.0 now runs a continuous screen stream back to back with changed JPEG frames, heartbeat frames, frame age, capture time, encode time, delta crops, adaptive frame pump, latest frame delivery, changed regions, sharp crops, element diff, context pack ranking, visible mouse paths, mouse down and up, hover, key hold, fast insert text, Playwright browser control, browser snapshot, fast browser insert text, guide drawing, continuous voice transcript events with partials, streaming audio tokens, tile delta desktop video, adaptive stream control, resilient reconnect, screen graph stable identity, voice intent preparation, predictive action planner, PyAutoGUI desktop library path, Playwright browser events, wake phrases, mute, barge in speech interrupt, speed settings, tray status, watchdog recovery, assertions, and benchmark timings. Phoenix decides from streamed frames and transcript events. The final speed claim must wait for live PC measurement.

That gap must be stated plainly. Phoenix Vision can already be more private, more controlled, more Windows ready, and more precise through element targeting and SSH. It is not yet faster than Skydive in the see and click loop.

## Advanced path to close the speed gap

1. Frame pump with change detection. The bridge should capture frames continuously on the PC, compare regions locally, and send only changed frames or changed crops to Phoenix. Static screens should cost almost nothing.

2. Two level sight. A small fast preview should track motion and loading. A sharp crop should be sent only around the active window or target element when detail matters.

3. Element cache. The bridge should cache stable interface elements and report only added, removed, moved, renamed, enabled, or disabled elements after each action.

4. Predictive batching. Phoenix should plan a small safe batch, execute it, and verify once, instead of paying a full view cycle for every click.

5. Partial voice steering. Short recognition turns should become rolling partial transcripts so Phoenix can prepare the first safe step while Zenas is still speaking, while still waiting for approval on sensitive work.

6. Local stop phrase and wake phrase. Stop must work even when Phoenix is busy. Wake must be explicit so the microphone is never treated as always open by surprise.

7. Overlay teaching mode. Phoenix should circle, label, and explain controls on the PC screen during guidance, then clear the overlay on request.

8. Recovery playbooks. Common failures should have named recovery paths for locked screen, sleeping PC, blocked window, missing element, stale frame, app loading, permission prompt, and user takeover.

9. Benchmark suite. Phoenix Vision should be measured on real Windows tasks with success, time, interventions, recovery count, and privacy events recorded. Speed claims must come from those runs, not from hope.

## Safety model

The bridge binds to the PC itself and is reached through the private SSH route. A token stored on the PC is required. The bridge starts disarmed. Arming needs a scope and a time limit. The stop file, Stop shortcut, emergency keys, session expiry, and mouse takeover can all disarm it. Mouse buttons and modifier keys are released on disarm.

Sensitive work includes sending, submitting, deleting, paying, buying, transferring, publishing, installing, closing, quitting, restarting, password work, and login work. The runtime classifies the goal and the action. The bridge also refuses high risk action without approval confirmation and a reason.

Privacy zones and blocked window terms are applied before frame encoding. That order matters. Sensitive pixels should never leave the PC just to be hidden later.

## Product rule

Phoenix decides. The bridge obeys within scope. Zenas can interrupt at any time. Every action batch ends with proof. Every failure ends with a recovery path or a plain blocker.

PyAutoGUI supplies desktop capture and control. Phoenix Vision supplies continuous video transport, tile delta, audio tokens, voice intent, planner, verification, full takeover session mode, and recovery.
