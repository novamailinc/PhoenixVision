# Phoenix Vision 4.7.0

Stale damage tile composite defect closed with proof, not plausible sight.

## What was wrong

Tile packets carried no batch identity, the transport could drop individual tiles under backpressure, and damage drained before capture. A consumer could composite a mixture of old and new desktop states and Muse could make a reasonable decision from an incorrect observation.

## What changed

Producer shadow verification. The engine keeps a raw shadow of exactly what a correct consumer composite holds. A tile batch publishes only when the regions outside the tile union already match the captured frame byte for byte. Window movement, resizing, exposure of covered areas, disappearance, restoration, rapid layout changes, out of order damage rectangles and drain capture races surface as a mismatch and force a full native frame resync instead of stale tiles.

Batch identity and validity. Every full frame and tile batch carries frame kind, composite generation, composite sequence, base sequence, tile index and tile count. The consumer CompositeAssembler publishes only a full frame or a complete tile batch in composite sequence order on the matching generation and base. Partial batches, dropped tiles, missing predecessors and generation changes never publish. They mark the composite invalid and request resync.

Atomic transport. Tile batches enqueue and drop only as a whole. Dropping a composite batch marks resync required and the producer sends a fresh full frame. Consumer resync requests ride the direct transport.

Capture ordering. X11 capture drains damage, captures, drains again and unions, recapturing when new damage lands mid capture. Shadow verification remains the correctness gate if a race still slips through.

Observation handoff. The transport client assembles the composite on receipt, publishes it in one wait_composite call with metadata, decoded image and handoff stamps together, and records capture, transport receive and observation ready times. Host stages tool start, image injection, decision start and decision submit stamp through mark_handoff so delivery overhead and model inference are measured separately. Safe actions can pipeline through submit_actions with every action still verified individually.

## Proof

Live proof on Xvfb at 1920 by 1080, 120 cycles of window movement, resizing, disappearance, restoration, unexpected dialog, loading state, editor and list change and rapid layout change. Every cycle compared the reconstructed composite against a fresh full capture. 120 of 120 within tolerance, mean absolute channel difference mean 0.113, bad pixel fraction mean 0.002. Tile cycles 112, full resync cycles 12, dropped tile injections 4 with no partial publication. Observation ready mean 86.144 milliseconds in the live proof loop. Transport push to composite ready mean 10.288 milliseconds across 30 batches. Full suite 129 tests passed, 1 skipped. Record in PROOF_4_7_0.json, reproducible with tests/proof_composite_validity.py.

## Honest limits

Tk application suite on Xvfb. No Photoshop, browser or file manager on this Linux box. No sound device, microphone unproven. Windows PC unproven until qualification approval. Host tool delivery and model inference are outside this process. The prior live decision benchmark measured observation ready to decision submit mean 7576.285 milliseconds through tool mediated delivery, while body stages were milliseconds. That term is now separable through handoff stamps, and no model inference reduction is claimed from this box.
