#!/usr/bin/env python3
"""Write the expected frames into the cases, worked out without any URDF (#267).

    python3 benchmarks/mcp-agents/expected.py           # rewrite the frames of every set
    python3 benchmarks/mcp-agents/expected.py --check   # fail if a case.json differs

The numbers come from published data, by the code of the acceptance tests that already work
them out independently of rdsa:

- tests/acceptance/expectations.py: the UR10e from Universal Robots' DH table, on the 0.6 m
  pedestal, moved and turned (nominal-search), and alone (simulator-absent);
- tests/acceptance/authored_reference.py: the synthetic arm and jaws of #300 from their DH
  table (custom-arm-valid);
- the two-link package of broken-collision: its three joints, multiplied out here.

From v2 on, custom-arm-valid also has bodies: where each mesh and its piece's mass belong, at
the neutral pose, from that DH product, the frames its prompt names and the boxes of
tools/demo_robot.py (#507).

Then each set's MANIFEST.json is written again, so a change of an expectation is a change of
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
from agentbench import cases, urdf  # noqa: E402

sys.path.insert(0, str(ROOT / "tools"))
import demo_robot  # noqa: E402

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


def custom_bodies() -> dict:
    """At the neutral pose: the frame each mesh is drawn in (base: DH frame 0 at world; link_i:
    DH frame i; palm and fingers: the palm frame, jaws closed), and its piece's mass there."""
    frame = {"base_link": urdf.identity()}
    t = urdf.identity()
    for k, (a, alpha, d, theta) in enumerate(demo.DH, start=1):
        t = urdf.mul(t, demo._dh(a, alpha, d, theta))
        frame[f"link_{k}"] = t
    palm = urdf.mul(t, demo._tz(demo.ADAPTER_Z))
    frame.update(palm=palm, finger_left=palm, finger_right=palm)
    meshes: dict = {}
    for _component, link, path, unit, size, centre in demo_robot.PIECES:
        name = urdf.mesh_name(path)
        if name in meshes:
            meshes[name]["count"] += 1
            continue
        m = frame[link]
        box = demo_robot.box_inertial(size, centre)
        i = box["inertia"]
        tensor = [[i["ixx"], i["ixy"], i["ixz"]], [i["ixy"], i["iyy"], i["iyz"]],
                  [i["ixz"], i["iyz"], i["izz"]]]
        com = [sum(m[r][c] * centre[c] for c in range(3)) + m[r][3] for r in range(3)]
        meshes[name] = {
            "count": 1, "xyz": [round(m[r][3], 9) for r in range(3)],
            "quat": [round(v, 9) for v in urdf.quaternion(m)],
            "scale": [0.001] * 3 if unit == "mm" else [1.0] * 3,
            "mass_kg": box["mass_kg"], "center_of_mass": [round(v, 9) for v in com],
            "inertia": [[round(v, 12) for v in row] for row in urdf.turned(m, tensor)]}
    return {"relative_to": "world", "joints": dict.fromkeys(demo.JOINTS + demo.FINGERS, 0.0),
            "tolerance": {"position_m": 1e-4, "angle_rad": 1e-3, "relative": 1e-3},
            "meshes": meshes}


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


# What each set's cases hold, worked out: (key in case.json, function), by set and case.
WORKED = {1: {case: [("frames", work)] for case, work in FRAMES.items()},
          2: {**{case: [("frames", work)] for case, work in FRAMES.items()},
              "custom-arm-valid": [("frames", custom), ("bodies", custom_bodies)]}}


def main() -> int:
    check = "--check" in sys.argv[1:]
    stale = []
    for version, worked in WORKED.items():
        for case, keys in worked.items():
            path = cases.CASES / f"v{version}" / case / "case.json"
            data = json.loads(path.read_text(encoding="utf-8"))
            for key, work in keys:
                want = json.loads(json.dumps(work()))
                if data.get(key) != want:
                    stale.append(f"v{version}/{case} {key}")
                    data[key] = want
            if not check:
                path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
        target = cases.CASES / f"v{version}" / "MANIFEST.json"
        manifest = json.dumps(cases.manifest(version), indent=2) + "\n"
        if not target.is_file() or target.read_text(encoding="utf-8") != manifest:
            stale.append(f"v{version}/MANIFEST.json")
            if not check:
                target.write_text(manifest, encoding="utf-8")
    if check and stale:
        print(f"out of date: {', '.join(stale)}; run {Path(__file__).name}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
