"""One verification of the Isaac targets on a GPU machine, as JSON on stdout (#256, #259).

    python tools/isaac_gpu_check.py isaac|lab fixed|floating

Exports the test arm with a mimic gripper (rdsa/test/usd_fixture.py) through usd_stage and
isaac_sim_usd (or isaac_lab_cfg), then verifies at level runtime. The exported folder is kept
beside the evidence so that the bytes can be checked again.
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parents[1] / "rdsa"
sys.path[:0] = [str(HERE), str(HERE / "test")]

import usd_fixture  # noqa: E402
from rdsa.resolve import read_urdf  # noqa: E402
from rdsa.targets import ExportJob, isaac, isaac_lab  # noqa: E402
from rdsa.targets.builtin import default_registry  # noqa: E402

DRIVES = {
    "arm": {"joints": ["shoulder", "elbow"], "mode": "position", "stiffness": 1000.0,
            "damping": 50.0},
    "hand": {"joints": ["finger_a_joint"], "mode": "position", "stiffness": 200.0,
             "damping": 5.0, "max_force": 40.0},
}
ACTUATORS = {
    "arm": {"joints": ["shoulder", "elbow"], "policy": "actuated", "stiffness": 800.0,
            "damping": 40.0},
    "gripper": {"joints": ["finger_a_joint"], "policy": "passive"},
}


def main(kind: str, root: str) -> None:
    registry = default_registry()
    model = read_urdf(usd_fixture.ARM, name="arm")
    keep = Path(os.environ.get("RDSA_ISAAC_EVIDENCE") or tempfile.mkdtemp())
    out = keep / "artifact"
    out.mkdir(parents=True, exist_ok=True)
    isaac_options = {"drives": DRIVES, "root": root}
    if kind == "isaac":
        target, given = "isaac_sim_usd", isaac_options
    else:
        target, given = "isaac_lab_cfg", {"isaac": isaac_options, "actuators": ACTUATORS}
    options = registry.options(target, given)
    output = registry.get(target).export(ExportJob(
        model=model, options=options, destination=out, source=usd_fixture.source()))
    verify = isaac.isaac_verify if kind == "isaac" else isaac_lab.lab_verify
    checks = verify(out, "runtime", options)
    print(json.dumps({"target": target, "root": root, "entry": output.entry,
                      "checks": [c.model_dump(mode="json") for c in checks]}, indent=1))


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2])
