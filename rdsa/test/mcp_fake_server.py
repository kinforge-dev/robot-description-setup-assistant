"""rdsa-mcp with two more tools, for test_mcp.py: one that is slow and prints to stdout, and one
that breaks. Not part of the server."""
from __future__ import annotations

import sys
from pathlib import Path

from rdsa.mcp.server import main
from rdsa.mcp.tools import Capabilities, Envelope, Model, Tool, register, stop_requested


class SlowInput(Model):
    seconds: float = 30
    marker: str | None = None  # a file the tool owns while it runs


def slow(_context, args: SlowInput) -> Envelope:
    print("STRAY OUTPUT OF A TOOL")  # must not reach the protocol stream
    marker = Path(args.marker) if args.marker else None
    if marker:
        marker.write_text("running")
    try:
        stopped = stop_requested().wait(args.seconds)
    finally:
        if marker:
            marker.unlink(missing_ok=True)
    return Envelope(status="ok", summary="stopped" if stopped else "slept")


def stubborn(_context, args: SlowInput) -> Envelope:
    import time

    if args.marker:
        Path(args.marker).write_text("started")
    time.sleep(60)  # ignores stop_requested()
    return Envelope(status="ok", summary="late")


def broken(_context, _args: Model) -> Envelope:
    raise RuntimeError("a bug")


register(Tool(name="test_slow", title="slow", description="sleeps", input=SlowInput,
              output=Capabilities, run=slow, slow=True))
register(Tool(name="test_stubborn", title="stubborn", description="ignores stop", input=SlowInput,
              output=Capabilities, run=stubborn, slow=True))
register(Tool(name="test_broken", title="broken", description="raises", input=Model,
              output=Capabilities, run=broken))

if __name__ == "__main__":
    sys.exit(main())
