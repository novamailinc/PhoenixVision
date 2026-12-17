Phoenix Vision 4.9.0 release notes

Virtual cursor, exact style Zenas chose. Bold black arrow pointer, thick white outline with rounded joins, soft shadow, hotspot at the tip. One shared sprite painter in engine/phoenixcursor.py, so every platform shows the identical arrow. State reads from a tail badge plus motion, the arrow itself never changes: idle dot, listening green breathing ring, thinking amber orbiting dots, working blue ring, paused bars, error red cross, done green check.

Separate agent cursor contexts. Each agent thread owns its own arrow bound to its target window, background mode leaves the user system cursor untouched, takeover mode is explicit and reported. Visible curved movement path with ease in and out ending exact, click pulse ring with press squash, fading drag trail, guide point ring at the target.

Linux X11 overlay proven live on Xvfb 1280 by 800. Shaped override redirect windows through the XShape extension, click through by shape, never taking focus. Two application windows, three contexts in working, thinking and listening at once, then done, error and paused, curved move frames, click pulse, guide ring and drag trail captured in proof_cursor screenshots. User cursor position identical before and after, proven in PROOF_4_9_0.json. Reproduce with python3 tests/proof_virtual_cursor.py on an X11 display.

Windows overlay code shipped. Layered click through windows with UpdateLayeredWindow per pixel alpha, topmost, toolwindow, no activation, same sprite painter, premultiplied BGRA conversion unit tested. PC run remains unproven until Zenas gives the go, no PC install ran in this pass.

Controller wiring. CompanionCursor now carries the virtual cursor manager, snapshot reports mode, user cursor untouched flag and every context. Full suite 140 tests passed, 10 new cursor tests covering sprite colours, state badges, pulse, hotspot, curved path, contexts, background isolation and controller wiring.

Honest limits. Background targeting shows separate arrows per window and never moves the user cursor. Real input injection still uses the system pointer in takeover mode, background input routing into unfocused windows is platform limited and not claimed. Windows overlay, microphone and real application compatibility still need the PC.
