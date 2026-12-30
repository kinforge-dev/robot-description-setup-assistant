#!/usr/bin/env python3
"""The README check of rdsa/rdsa/verify/readme_commands.py, loaded by its path (#239, #246)."""
import importlib.util
import sys
from pathlib import Path

_spec = importlib.util.spec_from_file_location(
    "readme_commands_of_rdsa",
    Path(__file__).resolve().parents[1] / "rdsa/rdsa/verify/readme_commands.py")
_module = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_module)
UNPACK, allowed, commands, first_block, main = (
    _module.UNPACK, _module.allowed, _module.commands, _module.first_block, _module.main)

if __name__ == "__main__":
    sys.exit(main())
