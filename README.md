# Phoenix Vision

Phoenix Vision is our own computer use system for the Windows PC. Phoenix is the agent and the model that decides what to do. The program on the PC is the bridge. It gives Phoenix eyes, hands, ears, a voice, and a strict safety gate.

This is not a copy of Skydive code and it does not call the OpenAI API. The public computer use repository was studied for the basic loop of seeing, acting, and checking. The bridge and runtime here were written for Phoenix and for this PC.

## The five layers

1. Visual perception. The bridge captures screen frames, runs a continuous screen stream back to back, runs an adaptive frame pump, serves the latest frame, sends delta crops for changed regions, crops sharp regions, reports screen size, monitors, and cursor position, lists visible windows, reads Windows interface elements with names and rectangles, finds elements by name and control type, reports element changes, reports the active window, maps viewed image coordinates back to the real screen, and reports which screen regions changed. Privacy zones and blocked window terms are blacked out before the frame leaves the PC. Phoenix recognizes the interface from the frame and the element list.

2. Computer control. The real mouse moves along a visible curved path with easing, so Zenas can see Phoenix approach the target before clicking. The bridge can click, double click, drag, scroll, zoom, type with human paced cadence, press keys or key combinations, hold modifier keys, click a named interface element, focus a window, minimize, maximize, restore, close a window with high risk approval, use the clipboard with approval for reading, launch an app with approval, point with a guide cursor, draw circles, rectangles, lines, arrows, and labels, and clear the drawing. It can run a batch of actions, assert the result, and capture a fresh frame so Phoenix can verify what changed.

3. Browser control. Playwright gives Phoenix a visible browser using Edge or Chrome already on the PC, with a private browser profile. Phoenix can navigate, use tabs, read page elements and text, screenshot the page, move the browser mouse visibly, click by selector, text, role, label, placeholder, or coordinates, fill forms, type, press keys, scroll, drag, select options, check boxes, upload files with approval, wait for elements, and verify page state.

4. Agent runtime. Phoenix keeps the goal, custom instructions, preferences, speed settings, the session record, observations, action results, errors, benchmark timings, and recovery guidance. Phoenix decides each step. The runtime records what happened, verifies after action batches, flags screen text that tries to redirect the agent, and pauses when the human takes over.

5. Voice. The bridge listens through a continuous Windows speech event stream with partial transcripts, final transcripts, audio level events, wake phrases, rolling transcript, voice stop phrases, mute, barge in speech interrupt, spoken status, and spoken responses through the Windows voice on the PC. Phoenix receives transcript events back to back while Zenas speaks.

6. Safety and human control. The bridge starts disarmed. A session must be armed with a scope of view, voice, control, or full. View cannot control or listen. Voice cannot control. Control cannot listen. Full can do all three. Sensitive work needs explicit approval from Zenas before it runs. Moving the mouse by hand can trigger takeover protection and disarm the session. Ctrl plus Alt plus Shift plus Escape is the emergency stop. The tray icon shows armed, disarmed, or stopped state. The watchdog restarts the bridge if it dies while no stop file is present.

## How Phoenix connects

The bridge listens only on the PC itself. Phoenix reaches it through the private SSH route that already connects to the PC, using a local tunnel to the bridge port. The bridge also needs a private token stored on the PC. The token is not placed in chat and is not placed in the package.

SSH alone gives Phoenix terminal access. Phoenix Vision adds the visual layer. Phoenix can see the desktop, understand where controls are, use the mouse and keyboard, hear a short spoken instruction, speak back, and check the screen after acting.

## What is proven here

The bridge and runtime were tested in the Phoenix environment with a rehearsal desktop and a rehearsal Playwright browser. Twenty five tests passed. The tests covered authentication, scopes, frames, continuous screen stream, tile delta video, adaptive stream settings, resilient stream reconnect, frame pump, latest frame, delta crop, context pack, screen graph, crop, interface elements, element diff, element finding, element clicking, visible mouse path points, typing, keys, scrolling, dragging, batch actions, point guidance, drawing, assertions, clipboard, app launch, zoom, voice mute, voice wake, speech interrupt, PyAutoGUI desktop library path, Playwright navigation, browser events, browser elements, browser clicking, form filling, browser typing, browser screenshot, browser text, benchmark timings, privacy redaction, blocked windows, coordinate mapping, sensitive action approval, close window approval, takeover protection, the stop file, invalid coordinates, runtime observation, action verification, screen instruction detection, preferences, and audit redaction.

The Windows backend still needs its first live proof on the PC. That proof must check Python, screen capture, interface elements, mouse movement, typing, speech recognition, spoken response, emergency stop, and recovery after the PC sleeps or restarts.

## Install shape

The Windows installer copies the bridge into the user profile, creates a private token, privacy file, settings file, and browser profile folder, creates desktop shortcuts for start, stop, status, and tray, and adds startup shortcuts for the bridge, tray, and watchdog. It does not grant control by itself. Control still needs an armed session.

Python 3.10 or later is required on the PC. Playwright is required for browser control. The installer can install Playwright when Zenas approves that download. It uses Edge or Chrome already on the PC, so it does not need a second browser download. If Python is missing, the installer says so plainly and Phoenix will choose the smallest safe install route with Zenas approval.

## Limits stated plainly

Phoenix now receives a continuous screen frame stream and continuous voice transcript events from the bridge. The stream sends changed JPEG frames back to back, keeps a heartbeat frame when the screen is quiet, reports frame age, capture time, encode time, bytes, and frames per second, and can send delta crops for changed regions. The remaining limit is model side video token streaming inside Phoenix itself, so live PC measurement must prove the final speed.

The bridge must run inside the signed in desktop session. A locked screen, a sleeping PC, or a signed out user can block sight and control. The PC must be awake, signed in, and connected through Tailscale for Phoenix to reach it.

Exact transport and runtime. Screen video uses continuous multipart JPEG frames plus tile delta frames with sequence, frame age, capture time, encode time, changed regions, and heartbeat frames. Voice uses continuous NDJSON transcript events plus streaming audio tokens with sequence, time, energy, peak, zero crossings, frequency bands, dominant frequency, voice activity, and token identity. Control uses authenticated JSON actions with elapsed time, scopes, audit, takeover protection, and emergency stop. Browser control uses Playwright through Edge or Chrome. Desktop control uses PyAutoGUI when available, with native Windows control as fallback, Windows interface elements for targeting, and Windows speech for voice.

PyAutoGUI role. PyAutoGUI is the desktop hands and one capture source. It moves the real mouse, clicks, drags, scrolls, types, presses keys, reads pixels, locates template images, and captures full screen or region screenshots. Continuous desktop video is the transport built on top of those captures. The bridge captures back to back, encodes JPEG frames, sends changed frames and tile deltas, and reports frame age. PyAutoGUI alone is not the stream. Phoenix Vision turns PyAutoGUI captures into the stream.

Full takeover mode. When Zenas gives full approval and arms full scope with full takeover, Phoenix executes voice commands directly without repeated approval settings during that armed session. Emergency stop, voice stop, disarm, stop file, and user mouse takeover still stop control immediately.

Accuracy mode. Maximum accuracy verifies named targets, pixel color, calibration points, template location, element center, screen graph identity, and screen change after action before calling a step done.
