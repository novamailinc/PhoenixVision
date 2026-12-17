Phoenix Vision 5.0.5 relay control repair

Root cause from Zenas PC full test. Relay observation worked, but every forwarded control POST returned 403 csrf refused. The relay agent forwarded requests to the local console without the console CSRF header, so arm never executed, action count stayed 0, and the mouse could not move.

Fix. The relay agent performs the local console handshake on the PC, caches the current CSRF token locally, adds X Phoenix CSRF to forwarded POST requests, and refreshes once when the console restarts and rotates the token. The token never leaves the PC. Regression tests cover token injection and rotation retry.

Proof is recorded after full tests, installed Linux DEB smoke, GitHub Actions Windows EXE and Linux DEB green, fresh release and signed out asset verification. Physical PC mouse movement remains final proof after Zenas installs 5.0.5.
