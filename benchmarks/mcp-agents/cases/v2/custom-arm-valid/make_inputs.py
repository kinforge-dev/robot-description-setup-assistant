#!/usr/bin/env python3
"""Write the inputs of custom-arm-valid v2 into a folder (#507).

    python3 make_inputs.py <folder>

The robot and its files are those of tools/demo_robot.py (CC0-1.0). Only the first line of
masses.yaml differs: in v1 it named the program that wrote the files, which the agent does not
have and went looking for. Which frame each mesh and mass is drawn in is said in the prompt,
as a user would say it.
"""
from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[5]


def write(folder: Path) -> None:
    spec = importlib.util.spec_from_file_location("demo_robot", REPO / "tools" / "demo_robot.py")
    assert spec and spec.loader
    demo = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(demo)
    demo.write(folder)
    masses = folder / "masses.yaml"
    lines = masses.read_text().splitlines()
    lines[0] = "# Uniform aluminium boxes (2700 kg/m^3). Centres of mass and inertias are in " \
               "the frame each piece's mesh is drawn in."
    masses.write_text("\n".join(lines) + "\n")


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    write(Path(sys.argv[1]))
