# Phoenix Vision PC install kit

Version 4.8.0. This kit is ready for the Windows PC qualification run. It has not been installed on the PC yet, and nothing in this document claims that it has.

## Download only this one file

Download only PhoenixVision.zip. Nothing else.

Package size: 212405 bytes.
Package SHA256: sent by Phoenix with the download, because a file cannot contain its own hash. The update script verifies it when you pass the ExpectedSha256 switch.

Your data is protected in three ways. The package excludes tests, caches and proof files, so it stays small. The update script never downloads a whole repository archive on its own, and it changes nothing until you give it the one zip file Phoenix sent. Dependencies install only when a check shows they are missing.

## What is inside

The real engine, the real Windows backend, the console window, the tray icon, the watchdog, the gated relay agent, and the Windows and Linux scripts. There is no mock, demo or fake backend in the shipped product. The engine refuses to start when no real desktop backend can start, and it says the exact reason.

Dependencies, installed automatically only when missing: Python 3.12 through winget when no Python exists, then pyautogui, pillow, playwright, websockets and sounddevice through pip. Playwright drives the Edge or Chrome already on the PC, so no browser download is needed. Microphone access needs the sounddevice package plus a real microphone, and that stays unproven until the PC run.

## Install, one command

1. Extract PhoenixVision.zip.
2. Open the extracted PhoenixVision folder.
3. Right click windows\install.ps1 and choose Run with PowerShell. Or run this in PowerShell from that folder: powershell -ExecutionPolicy Bypass -File windows\install.ps1

Install copies the product to your user profile PhoenixVision folder, backs up any previous install first, creates the desktop shortcut, the startup shortcut and an uninstall shortcut, then starts Phoenix Vision. It starts disarmed. Nothing can control the computer until you arm it from the window or the tray icon.

## Start, tray, stop, status

Start: double click the Phoenix Vision desktop shortcut, or run windows\start.ps1. Starting again while it already runs only opens the window. It never spawns a second engine.

Tray: the tray icon appears with the start. Its menu opens the window, gives full access, emergency stops, checks for updates, starts, stops and quits.

Stop: tray menu Stop Phoenix Vision, or run windows\stop.ps1. Stop disarms first, then closes the watchdog, tray, console and engine.

Status: run windows\status.ps1. It prints the live state as JSON and returns on its own.

Repair: run windows\repair.ps1 when dependencies break. It reinstalls the full dependency set and starts again.

## Update, one command

Download only the new PhoenixVision.zip Phoenix sends. Then run: powershell -ExecutionPolicy Bypass -File windows\update.ps1 -ZipPath C:\path\to\PhoenixVision.zip

Add the ExpectedSha256 switch with the hash Phoenix sent and the script refuses a file that does not match. Update backs up the current install, stops, copies the new product without touching your data folder, starts, and checks health. When health fails it rolls back on its own and starts the previous install.

## Uninstall

Run the Uninstall Phoenix Vision shortcut in the install folder, or windows\uninstall.ps1. That stops everything and removes shortcuts. Program files and data stay until you choose otherwise. Add the RemoveFiles switch to remove program files while keeping data. Add both RemoveFiles and RemoveData to remove everything.

## Stop conditions

Stop and send proof back instead of pushing on when any of these happen.

1. The engine window or console does not appear within two minutes of install.
2. The console shows a version other than 4.8.0.
3. Phoenix Vision appears armed before you arm it. That must never happen.
4. The mouse moves or keys type before you give full access.
5. Emergency stop does not stop motion at once.
6. Any error names a missing module after repair has run once.

## Rollback

Install and update both keep a backup folder beside the install, named PhoenixVision.backup with a time stamp. Update rolls back on its own when the new build fails its health check. For a manual rollback, run windows\stop.ps1, copy the backup folder contents over the PhoenixVision folder, then run windows\start.ps1. Your data folder is never part of a backup copy, so settings, token and audit records survive every rollback.

## Proof to send back

Send these, in this order, after the first PC run.

1. A photo of the Phoenix Vision window showing the version and the disarmed state.
2. A photo after you give full access, showing the armed state.
3. One short voice command result, or the exact error when voice fails. Microphone proof needs this step.
4. The file data\engine.err.log when anything failed, plus data\watchdog.log when restarts happened.
5. The output of windows\status.ps1.

Never send the token file, the pairing code or any password. Phoenix never needs them.

## Audit fixes in this kit

The Windows scripts were audited line by line for this kit. Fixed: the plain python.exe path no longer receives the launcher only version flag, repair now installs the full dependency set including websockets and sounddevice, start refuses duplicate engines and writes real log files, the token file is restricted to your user, tray and watchdog actually launch with the start, watchdog restart backs off and never reopens the browser, stop closes every part, status no longer blocks waiting for Enter, install and update back up first and roll back on failure, update no longer downloads a repository archive, and uninstall can remove program files while keeping data.

## Honest limits

Windows PC behaviour, mouse, keyboard, speech, overlay, tray, watchdog, Playwright with Chrome, microphone and speaker are unproven until this kit runs on the PC with your approval. Linux proof covers the engine, scopes, crash recovery, limits, memory and install logic. LibreOffice GUI interaction is unproven because this Linux box carries the nogui LibreOffice variant, and no GUI terminal, editor or image viewer exists here. Those limits are recorded in the proof files, not hidden.
