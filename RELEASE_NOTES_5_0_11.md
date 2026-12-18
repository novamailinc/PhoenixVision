Phoenix Vision 5.0.11 stale frame gate and focus hang fix

The PC navigation test exposed two exact defects. Frame capture plus encode took about 266 milliseconds and relay frames arrived about every 286 milliseconds, while a persisted 200 millisecond frame age gate refused mouse, click and key actions at measured ages of 203, 234, 375 and 453 milliseconds. A focus window call then blocked on window title enumeration, held the engine lock, froze frames, and made state, stop and later actions time out.

Frame sight now adapts to measured capture cadence. Persisted gate values below 750 milliseconds migrate to the floor. The effective limit rises to two and a half measured cadences plus headroom, capped at two seconds, and status reports the effective limit and measured cadence. An action that arrives between frames waits for the next published frame and captures fresh sight itself if nothing advances promptly. A frozen capture still refuses after a bounded wait. Frames carry capture completion time, and Windows capture uses native BitBlt with fast channel conversion even while PyAutoGUI owns visible mouse and keyboard work.

Window focus can no longer wedge the engine. Window titles use stored caption reading or a timed message with abort if hung, hung windows are skipped, enumeration has a hard time bound, and focus plus window actions run as one timed operation. Actions serialize on their own lock, never the state lock, so frame capture, state and stop stay responsive while a hung window thread is outstanding. Later window work fails fast instead of piling up blocked threads.

Regression tests cover the exact PC action ages, persisted gate migration, stale action recovery through fresh capture, frozen capture refusal, and hung focus with state, frame and mouse still working.

Honest limit: physical PC mouse movement remains final proof on Zenas PC after installing 5.0.11. No Windows settings change is expected.
