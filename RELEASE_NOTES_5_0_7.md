Phoenix Vision 5.0.7 safety blockers fixed

Stale frame direct published click bypass fixed. Direct actions and published controller actions now need measured fresh sight from the capture path. A caller supplied frame age can never create sight evidence, and the published controller is wired to the same measured capture stamp as the direct path.

Duplicate command idempotency executed record fixed. The published controller claims and persists an executed record before execution, the direct and browser paths keep a persistent executed command record, and the relay request path returns the stored acknowledgement for a replayed request id. A command id reused for a different command is refused.

Relay arm authority and guide alignment fixed. Arm and settings routes stay local in both the worker and the relay agent. Disarm and stop remain available through the relay. Guide and dry run hold direct, published, concurrent and browser mutating work. Local full access aligns the visible mode, and a local guide or dry run choice ends full takeover at once. A concurrent start request carries no mode authority.

Transcript sequence collision and acknowledgement ordering fixed. The relay owns queue sequence, engine source sequence is stored separately, phone events have no source sequence, old colliding queues are repaired on load, and acknowledgement names the event id and advances only in event order. A future acknowledgement waits as pending instead of skipping an earlier event.

Version workflow and DEB mismatch fixed. version.json is the single release version source. The workflow reads it in preflight, checks the engine, controller, concurrent runtime and smoke default against it, and passes that one version to the Windows build, Linux DEB build, artifact names, release tag and release files. The DEB builder checks the same sources before packaging.

Proof is recorded in PROOF_5_0_7.json and PROOF_5_0_7_TRANSCRIPT.json after worker transcript tests, a clean installed DEB in the VM, the installed control proof through the relay path with local arm, and screenshots. Windows EXE and Linux DEB release assets build fresh in Actions and smoke test there before publishing.
