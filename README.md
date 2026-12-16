Phoenix Vision

Phoenix Vision is Windows computer use software built from the OpenAI computer use repository structure, stripped of the parts that cause lag and weak accuracy, then advanced with Phoenix as the agent and model.

What was stripped

Responses API model loop. It caused network round trips, API key dependence, and slow screenshot turns.
Practice labs. They do not help real desktop control.
Disk screenshot artifacts. They slow the loop and do not help live sight.
Base64 PNG screenshot turns. They are heavy and slow.
Scenario runtime. It exists for sample labs, not real work.
Sample runner storage. It exists for sample runs, not live control.

What replaced it

Continuous desktop video back to back.
Tile delta frames for changed screen regions.
Latest frame delivery with frame age proof.
PyAutoGUI visible mouse, keyboard, pixel checks, region capture, and template location.
Native Windows fallback control.
Windows interface element targeting with foreground window scan.
Playwright browser control through Chrome.
Continuous voice transcript events and streaming audio tokens.
Partial speech preparation and final speech execution.
Full takeover mode after Zenas gives full access.
Maximum accuracy target verification and calibration.
Black and white live console.
Automatic dependency setup.
GitHub deployment.
No API key.
No Tailscale.

Run

Open windows install script. It copies Phoenix Vision into the user profile, creates desktop and startup shortcuts, installs missing dependencies automatically, starts the engine, starts the black and white console, and opens the console.

Console

http://127.0.0.1:8766

Engine

http://127.0.0.1:8765

License

Upstream sample code kept in this repository remains under its MIT license in LICENSE. Phoenix Vision additions are built for Zenas.

Continuous architecture

Phoenix Vision uses four overlapping lanes: live visual stream, live audio stream, agent perception and reasoning, and computer actions. Visual frames and audio tokens keep flowing while actions run. Perception consumes the latest visual and audio state without waiting for a complete screenshot action cycle. Actions execute from their own queue while streaming continues.
