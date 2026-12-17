Phoenix Vision 4.8.0 release notes

Linux completion pass before PC qualification. No PC install ran in this pass.

Live Muse decision benchmark at 100 cycles. Muse read ten randomised observation sheets and chose every action from the image. Exact state passed 100 of 100 cycles first attempt, zero corrections, zero wrong target events. Safe batch pipeline carried 190 actions in 10 decisions, 179 transport verified, 17.9 verified actions per decision. Successful cycles reached 36.359 a minute against the prior 6.51, improvement 5.585 times, with exact verification kept per cycle. Observation to decision per sheet stayed tool mediated at 7105.543 milliseconds mean, close to the prior 7576.285, so the gain is batching independent goals, not faster model receiving. Dependent goals still cost one decision each. Full record in PROOF_LIVE_CLAUDE_100.json.

Batch typing defect fixed. submit_actions listed type and key while the agent session accepts type_text and press_key, so batched typing returned execution_error and never reached the desktop. The batch path now accepts type_text, press_key, hotkey and paste, and normalises the type and key aliases. Regression test covers all four forms.

Production readiness proof passed 30 of 30 checks. Crash recovery restarts disarmed with takeover false and refuses actions. Auth, permission scopes, resource limits, install and uninstall in a temporary home all verified. Memory stayed flat across 3000 captured frames, RSS 49.14 MB at frame 250 and frame 3000, growth 0.0 MB. Record in PROOF_PRODUCTION.json.

Real application compatibility on this Linux box. Tk editor with real file dialog passed, typed line saved and verified in the file. Tk image viewer zoom passed. LibreOffice on this box is the nogui variant, so no GUI window mapped in 45 seconds and GUI interaction is recorded as failed honestly, while headless conversion produced a PDF in 4.69 seconds as document engine proof only. No GUI terminal, third party editor, browser, file manager or image viewer binary exists on this box, recorded absent and never simulated. Record in PROOF_REAL_APPS.json.

PC install kit prepared in PC_INSTALL_KIT.md. Windows scripts audited, shipped paths carry no mock, demo or fake backend. Duplicate engine refusal, logs, token file restriction, tray and watchdog launch, rollback on install and update failure, and uninstall keeping data are wired. Download only the one package file named in the kit to protect data.

Honest gates remaining. Physical microphone and speaker need audio hardware. Windows mouse, keyboard, overlay, tray, watchdog, Playwright with Chrome and relay need the real PC after approval. Photoshop, real browser and real file manager compatibility remain unproven on Linux.
