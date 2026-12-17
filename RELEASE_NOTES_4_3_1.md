Phoenix Vision 4.3.1 release notes

Linux desktop now starts for real. The PyAutoGUI backend no longer inherits the Windows constructor failure on Linux. It drives the real X11 desktop, captures real frames through Xlib when PyAutoGUI screenshot tooling is absent, and Windows only helpers report honestly instead of simulating.

Click speed rectified. Zeroing PyAutoGUI minimum duration and sleep made timed moves take up to one step per screen pixel, over one second per click. Phoenix now runs its own visible curved path with capped steps, exact final point, speed scaled settle and hold time, and fastest factor raised after accuracy proof.

Measured on Linux virtual display 1920 by 1080 against a target grid logging every landed click. Sustained 60 seconds at fastest with mouse speed 3 gave 674 verified clicks, 672.9 a minute, 100 percent on target, average travel 777.5 pixels. Fastest at default mouse speed gave 334.2 verified a minute, 100 percent on target. Scheduler path gave 708.2 verified a minute. Interrupt of 50 queued actions took 2.632 milliseconds. Full numbers in PROOF_LINUX_SPEED.json.

Honest limits. Executor measurement excludes model reasoning between decisions. Full frame capture under the virtual display is slow, low resolution crops are fast. Windows PC run and real microphone remain unproven until Zenas gives the go.
