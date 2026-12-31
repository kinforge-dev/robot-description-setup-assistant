#!/usr/bin/env python3
"""Write the expected frames into the cases, worked out without any URDF (#267).

    python3 benchmarks/mcp-agents/expected.py           # rewrite the frames of cases/v1
    python3 benchmarks/mcp-agents/expected.py --check   # fail if a case.json differs

The numbers come from published data, by the code of the acceptance tests that already work
them out independently of rdsa:

- tests/acceptance/expectations.py: the UR10e from Universal Robots' DH table, on the 0.6 m
  pedestal, moved and turned (nominal-search), and alone (simulator-absent);
- tests/acceptance/authored_reference.py: the synthetic arm and jaws of #300 from their DH
  table (custom-arm-valid);
- the two-link package of broken-collision: its three joints, multiplied out here.

Then cases/v1/MANIFEST.json is written again, so a change of an expectation is a change of
the case set's digest.
"""
from __future__ import annotations

import json
import math
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path[:0] = [str(ROOT / "tests" / "acceptance"), str(HERE)]

import authored_reference as demo  # noqa: E402
import expectations as ur  # noqa: E402
from agentbench import cases  # noqa: E402

TOLERANCE = {"position_m": 1e-4, "angle_rad": 1e-3}


def ur10e_alone(joints: dict[str, float]) -> dict:
    chain = ur.rot_z(math.pi)  # base is base_link turned by pi about z
    out = {"base": ur.pose(chain)}
    for i, theta in enumerate(joints.values()):
        chain = ur.mul(chain, ur.dh(theta, ur.D[i], ur.A[i], ur.ALPHA[i]))
    out["tool0"] = ur.pose(chain)
    return out


def nominal() -> dict:
    keep = ("base_link", "base", "tool0", "robotiq_2f85_tcp")
    poses = {}
    for name, joints in (("zero", dict.fromkeys(ur.JOINTS, 0.0)), ("moved", ur.JOINTS)):
        world = ur.frames(joints)
        poses[name] = {"joints": joints, "frames": {k: world[k] for k in keep}}
    return {"relative_to": "pedestal_large", "tolerance": TOLERANCE, "poses": poses}


def simulator_absent() -> dict:
    poses = {name: {"joints": joints, "frames": ur10e_alone(joints)}
             for name, joints in (("zero", dict.fromkeys(ur.JOINTS, 0.0)),
                                  ("moved", ur.JOINTS))}
    return {"relative_to": "base_link", "tolerance": TOLERANCE, "poses": poses}


def custom() -> dict:
    poses = {}
    for name, (vector, opening) in demo.VECTORS.items():
        joints = dict(zip(demo.JOINTS, vector, strict=True))
        joints.update(dict.fromkeys(demo.FINGERS, opening))
        found = demo.poses(vector, opening)
        poses[name] = {"joints": joints, "frames": {
            demo.NAMES[key]: {"xyz": [round(v, 9) for v in xyz]} for key, xyz in found.items()}}
    return {"relative_to": "world", "tolerance": TOLERANCE, "poses": poses}


def two_link() -> dict:
    poses = {}
    for name, (q1, q2) in (("zero", (0.0, 0.0)), ("bent", (0.7, -0.4))):
        # link_1 at (0, 0, 0.2) turned q1 about z; link_2 0.3 m along its x, turned q2 about y;
        # tip 0.25 m along link_2's x.
        c1, s1, c2, s2 = math.cos(q1), math.sin(q1), math.cos(q2), math.sin(q2)
        link_1 = [0.0, 0.0, 0.2]
        link_2 = [0.3 * c1, 0.3 * s1, 0.2]
        # x of link_2 in base: Rz(q1) Ry(q2) (1, 0, 0) = (c1 c2, s1 c2, -s2)
        tip = [link_2[0] + 0.25 * c1 * c2, link_2[1] + 0.25 * s1 * c2, 0.2 - 0.25 * s2]
        poses[name] = {"joints": {"joint_1": q1, "joint_2": q2}, "frames": {
            k: {"xyz": [round(v, 9) for v in xyz]}
            for k, xyz in (("link_1", link_1), ("link_2", link_2), ("tip", tip))}}
    return {"relative_to": "base_link", "tolerance": TOLERANCE, "poses": poses}


FRAMES = {"nominal-search": nominal, "simulator-absent": simulator_absent,
          "custom-arm-valid": custom, "broken-collision": two_link}


def main() -> int:
    check = "--check" in sys.argv[1:]
    stale = []
    for case, work in FRAMES.items():
        path = cases.CASES / "v1" / case / "case.json"
        data = json.loads(path.read_text(encoding="utf-8"))
        want = json.loads(json.dumps(work()))
        if data.get("frames") != want:
            stale.append(case)
            data["frames"] = want
            if not check:
                path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    target = cases.CASES / "v1" / "MANIFEST.json"
    manifest = json.dumps(cases.manifest(1), indent=2) + "\n"
    if not target.is_file() or target.read_text(encoding="utf-8") != manifest:
        stale.append("MANIFEST.json")
        if not check:
            target.write_text(manifest, encoding="utf-8")
    if check and stale:
        print(f"out of date: {', '.join(stale)}; run {Path(__file__).name}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
