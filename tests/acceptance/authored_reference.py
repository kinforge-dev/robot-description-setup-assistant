"""Reference poses of the #300 demo robot, worked out here from the fixture's own numbers
(tools/demo_robot.py), independently of rdsa: the standard DH product
T_i = Rz(theta_i + q_i) Tz(d_i) Tx(a_i) Rx(alpha_i), then the jaws' adapter, palm and pads.

Each pose is the position in metres of a link in world, with the arm on world at the origin and
the jaws on its flange."""
from __future__ import annotations

import math

# (a m, alpha rad, d m, theta rad) of dh.csv, converted by hand from mm and deg.
DH = [(0.0, math.pi / 2, 0.3, 0.0), (0.4, 0.0, 0.0, math.pi / 2),
      (0.05, math.pi / 2, 0.0, 0.0), (0.0, -math.pi / 2, 0.35, 0.0),
      (0.0, math.pi / 2, 0.0, 0.0), (0.0, 0.0, 0.1, 0.0)]
ADAPTER_Z, TCP_Z, PAD_Z = 0.02, 0.15, 0.1  # jaws.yaml
VECTORS = {
    "neutral": ([0.0] * 6, 0.0),
    "reach": ([0.5, -0.4, 0.3, 1.0, -0.6, 0.2], 0.02),
    "fold": ([-1.2, 0.8, -1.0, -0.5, 1.1, -2.0], 0.04),
}
TOLERANCE_M = 1e-6  # TF is float64 end to end; the URDF writes repr(), so this is generous


def _mul(a, b):
    return [[sum(a[i][k] * b[k][j] for k in range(4)) for j in range(4)] for i in range(4)]


def _dh(a, alpha, d, theta):
    ct, st, ca, sa = math.cos(theta), math.sin(theta), math.cos(alpha), math.sin(alpha)
    return [[ct, -st * ca, st * sa, a * ct], [st, ct * ca, -ct * sa, a * st],
            [0, sa, ca, d], [0, 0, 0, 1]]


def _tz(z):
    return [[1, 0, 0, 0], [0, 1, 0, 0], [0, 0, 1, z], [0, 0, 0, 1]]


def _t(x, y, z):
    return [[1, 0, 0, x], [0, 1, 0, y], [0, 0, 1, z], [0, 0, 0, 1]]


def poses(q, opening):
    """Positions of the flange, the tool point and both pads. ``opening`` is each jaw's travel
    from closed, in metres, so the pads are 2 * opening apart."""
    t = _t(0, 0, 0)
    for (a, alpha, d, theta), qi in zip(DH, q, strict=True):
        t = _mul(t, _dh(a, alpha, d, theta + qi))
    palm = _mul(t, _tz(ADAPTER_Z))
    out = {"flange": t, "tcp": _mul(palm, _tz(TCP_Z)),
           "pad_left": _mul(palm, _t(0, opening, PAD_Z)),
           "pad_right": _mul(palm, _t(0, -opening, PAD_Z))}
    return {k: [v[0][3], v[1][3], v[2][3]] for k, v in out.items()}


# Link names in the package for each reference pose.
NAMES = {"flange": "demo_arm_flange", "tcp": "demo_jaws_tcp", "pad_left": "demo_jaws_pad_left",
         "pad_right": "demo_jaws_pad_right"}
JOINTS = [f"demo_arm_j{i}" for i in range(1, 7)]
FINGERS = ["demo_jaws_finger_left_joint", "demo_jaws_finger_right_joint"]
