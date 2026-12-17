"""Double click launcher for Phoenix Vision.

Windows opens this file with pythonw, so no terminal window appears.
The normal user path is the desktop shortcut, the tray icon and the
Phoenix Vision window. Terminal use stays for developer diagnostics.
"""

import os
import runpy
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parent
if str(BASE) not in sys.path:
    sys.path.insert(0, str(BASE))
os.environ.setdefault("PHOENIX_LAUNCH", "desktop")

if __name__ == "__main__":
    runpy.run_path(str(BASE / "phoenix_vision_app.py"), run_name="__main__")
