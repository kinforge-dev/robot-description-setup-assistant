#!/usr/bin/env python3
"""Where the frames of the acceptance assembly must be, worked out without its URDF (#266).

    cd tests/acceptance && python3 expectations.py > ur10e_robotiq_2f85_pedestal_large.json

The assembly: a UR10e on the Pedestal (Large), moved 0.1 m along x of the pedestal's top and
turned +90 degrees about z, with a Robotiq 2F-85 on its flange. The numbers come from:

- the pedestal: 0.6 m high (rdsa_parts/urdf/pedestal_large_macro.xacro, the top is mount_point);
- the UR10e: the Denavit-Hartenberg table that Universal Robots publishes for the e-Series
  (https://www.universal-robots.com/articles/ur/application-installation/dh-parameters-for-calculations-of-kinematics-and-dynamics/):
  d1 = 0.1807, a2 = -0.6127, a3 = -0.57155, d4 = 0.17415, d5 = 0.11985, d6 = 0.11655 m,
  alpha1 = pi/2, alpha4 = pi/2, alpha5 = -pi/2. Its base frame is "base", which is base_link
  turned by pi about z, and frame 6 is the tool flange, tool0;
- the 2F-85: its tool point 0.149 m along z of the flange (rdsa_parts/catalog.yaml).

Only this file's own matrices are used: not rdsa, not xacro, not the URDF. So a wrong fixed
joint in an export cannot also be in the expectation.
"""
from __future__ import annotations

import json
import math
import sys

D = (0.1807, 0, 0, 0.17415, 0.11985, 0.11655)
A = (0, -0.6127, -0.57155, 0, 0, 0)
ALPHA = (math.pi / 2, 0, 0, math.pi / 2, -math.pi / 2, 0)
PEDESTAL_M = 0.6
MOUNT_XYZ = (0.1, 0.0, 0.0)
MOUNT_YAW = math.pi / 2
TCP_M = 0.149
# Away from zero in every joint, well within the limits of +-2 pi (+-pi for the elbow).
JOINTS = {"shoulder_pan_joint": 0.3, "shoulder_lift_joint": -1.2, "elbow_joint": 1.0,
          "wrist_1_joint": -0.6, "wrist_2_joint": 0.8, "wrist_3_joint": 0.5}


def mul(a, b):
    return [[sum(a[i][k] * b[k][j] for k in range(4)) for j in range(4)] for i in range(4)]


def dh(theta, d, a, alpha):
    ct, st, ca, sa = math.cos(theta), math.sin(theta), math.cos(alpha), math.sin(alpha)
    return [[ct, -st * ca, st * sa, a * ct], [st, ct * ca, -ct * sa, a * st],
            [0, sa, ca, d], [0, 0, 0, 1]]


def rot_z(angle, xyz=(0, 0, 0)):
    c, s = math.cos(angle), math.sin(angle)
    return [[c, -s, 0, xyz[0]], [s, c, 0, xyz[1]], [0, 0, 1, xyz[2]], [0, 0, 0, 1]]


def move(xyz):
    return rot_z(0, xyz)


def pose(m):
    """xyz and quaternion x y z w, w >= 0."""
    trace = m[0][0] + m[1][1] + m[2][2]
    if trace > 0:
        s = 2 * math.sqrt(trace + 1)
        q = [(m[2][1] - m[1][2]) / s, (m[0][2] - m[2][0]) / s, (m[1][0] - m[0][1]) / s, s / 4]
    else:
        i = max(range(3), key=lambda k: m[k][k])
        j, k = (i + 1) % 3, (i + 2) % 3
        s = 2 * math.sqrt(1 + m[i][i] - m[j][j] - m[k][k])
        q = [0.0] * 4
        q[i], q[j], q[k], q[3] = s / 4, (m[j][i] + m[i][j]) / s, (m[k][i] + m[i][k]) / s, \
            (m[k][j] - m[j][k]) / s
    if q[3] < 0:
        q = [-v for v in q]
    return {"xyz": [round(m[r][3], 9) for r in range(3)], "quat": [round(v, 9) for v in q]}


def frames(joints):
    world = {}
    top = move((0, 0, PEDESTAL_M))
    world["pedestal_large"] = pose(move((0, 0, 0)))
    world["mount_point"] = pose(top)
    turn = mul(top, rot_z(MOUNT_YAW, MOUNT_XYZ))
    world["ur10e_turn"] = pose(turn)
    world["base_link"] = pose(turn)
    chain = mul(turn, rot_z(math.pi))
    world["base"] = pose(chain)
    for i, theta in enumerate(joints.values()):
        chain = mul(chain, dh(theta, D[i], A[i], ALPHA[i]))
    world["tool0"] = pose(chain)
    world["robotiq_2f85_tcp"] = pose(mul(chain, move((0, 0, TCP_M))))
    return world


def main() -> int:
    zero = dict.fromkeys(JOINTS, 0.0)
    json.dump({
        "about": __doc__.strip().splitlines()[0],
        "package": "ur10e_robotiq_2f85_pedestal_large_bringup",
        "assembly": {"arm": "ur10e", "end_effector": "robotiq_2f85", "base": "pedestal_large",
                     "offsets": {"ur10e": [100, 0, 0, 0, 0]}, "turns": {"ur10e": 90}},
        # The sliders of joint_state_publisher_gui round each joint to 1/10000 of its range,
        # up to 0.0013 rad for 4 pi, which moves the tool point of a 1.3 m arm by about 5 mm.
        "tolerance": {"position_m": 0.008, "angle_rad": 0.008},
        "cases": {"zero": {"joints": zero, "frames": frames(zero)},
                  "moved": {"joints": JOINTS, "frames": frames(JOINTS)}},
    }, sys.stdout, indent=2)
    print()
    return 0


if __name__ == "__main__":
    sys.exit(main())
