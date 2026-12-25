"""Common behaviour of the command line tools."""

import os
import subprocess
import sys
from contextlib import contextmanager

from .errors import MonitorError

POWER_CYCLE = (
    "Now unplug the POWER CABLE of the monitor for 10 seconds (the power button is not enough)."
)
# programs that use the same channel to the monitor
DISTURBING_APPS = "BetterDisplay|OnScreen Control|MonitorControl"


def run(main, interrupted="STOPPED by you."):
    """Runs main(arguments) and turns expected problems into a message and an exit code."""
    try:
        sys.exit(main(sys.argv[1:]))
    except MonitorError as error:
        print("STOPPED:", error)
        sys.exit(1)
    except KeyboardInterrupt:
        print("\n" + interrupted)
        sys.exit(130)


def require_apps_closed():
    command = ["pgrep", "-lx", DISTURBING_APPS]
    running = subprocess.run(command, capture_output=True, text=True).stdout.strip()
    if running:
        raise MonitorError("close this first, it can disturb the connection: " + running)


@contextmanager
def keep_awake(options="-dims"):
    """The Mac does not go to sleep inside this block."""
    process = subprocess.Popen(["caffeinate", options, "-w", str(os.getpid())])
    try:
        yield
    finally:
        process.terminate()
