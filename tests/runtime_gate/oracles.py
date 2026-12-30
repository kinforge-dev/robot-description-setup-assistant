#!/usr/bin/env python3
"""Independent reference poses for the paired-runtime gate (#316), frozen before any adapter.

    python3 tests/runtime_gate/oracles.py [--check]

Writes tests/runtime_gate/oracles/<fixture>.json for the two fixtures, or with --check fails if
a committed file differs from what this script works out by more than 1e-12 in any number.
Nothing here imports rdsa or reads an export: every pose comes from the fixture's own numbers,
by hand.

- ``demo_cell``: the six-joint arm and two-jaw gripper of #300 (tools/demo_robot.py). Its DH
  table is the standard product T_i = Rz(theta_i + q_i) Tz(d_i) Tx(a_i) Rx(alpha_i) with the
  values of arm/dh.csv converted from mm and degrees by hand; the jaws add the 20 mm adapter,
  the palm-to-TCP offset of 0.15 m and the pads 0.1 m above the palm, each pad moving along
  +y and -y by the jaw's travel.
- ``analytic_arm``: a three-joint elbow arm with a closed form that uses no matrix chain:
  r = a2 cos q2 + a3 cos(q2 + q3), z = d1 + a2 sin q2 + a3 sin(q2 + q3), x = r cos q1,
  y = r sin q1, and the flange turned Rz(q1) Rx(90 deg) Rz(q2 + q3).

Frames compared by pose carry an orientation; the pads only a position, because jaws.yaml gives
where a pad is and not how its contact frame is turned.
"""
from __future__ import annotations

import hashlib
import json
import math
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
TOLERANCE = {  # float64 end to end in both runtimes; the URDF writes repr()
    "tf": {"position_m": 1e-6, "angle_rad": 1e-6},
    "mujoco": {"position_m": 1e-6, "angle_rad": 1e-6},
    "default": {"position_m": 1e-6, "angle_rad": 1e-6},
}
JAW_M = 1e-6  # measured jaw opening against 2 x travel


# 4x4 algebra, by hand -------------------------------------------------------------------------


def mul(a, b):
    return [[sum(a[i][k] * b[k][j] for k in range(4)) for j in range(4)] for i in range(4)]


def dh(a, alpha, d, theta):
    ct, st, ca, sa = math.cos(theta), math.sin(theta), math.cos(alpha), math.sin(alpha)
    return [[ct, -st * ca, st * sa, a * ct], [st, ct * ca, -ct * sa, a * st],
            [0, sa, ca, d], [0, 0, 0, 1]]


def t(x, y, z):
    return [[1, 0, 0, x], [0, 1, 0, y], [0, 0, 1, z], [0, 0, 0, 1]]


def eye():
    return t(0, 0, 0)


def quaternion(m):
    """(x, y, z, w) of a rotation matrix, w >= 0 (Shepperd's method)."""
    trace = m[0][0] + m[1][1] + m[2][2]
    if trace > 0:
        s = 2 * math.sqrt(trace + 1)
        q = ((m[2][1] - m[1][2]) / s, (m[0][2] - m[2][0]) / s, (m[1][0] - m[0][1]) / s, s / 4)
    elif m[0][0] > m[1][1] and m[0][0] > m[2][2]:
        s = 2 * math.sqrt(1 + m[0][0] - m[1][1] - m[2][2])
        q = (s / 4, (m[0][1] + m[1][0]) / s, (m[0][2] + m[2][0]) / s, (m[2][1] - m[1][2]) / s)
    elif m[1][1] > m[2][2]:
        s = 2 * math.sqrt(1 + m[1][1] - m[0][0] - m[2][2])
        q = ((m[0][1] + m[1][0]) / s, s / 4, (m[1][2] + m[2][1]) / s, (m[0][2] - m[2][0]) / s)
    else:
        s = 2 * math.sqrt(1 + m[2][2] - m[0][0] - m[1][1])
        q = ((m[0][2] + m[2][0]) / s, (m[1][2] + m[2][1]) / s, s / 4, (m[1][0] - m[0][1]) / s)
    if q[3] < 0:
        q = tuple(-v for v in q)
    return [round(v, 15) + 0.0 for v in q]


def pose(m, orientation=True):
    out = {"xyz_m": [round(m[i][3], 15) + 0.0 for i in range(3)]}
    if orientation:
        out["quat_xyzw"] = quaternion(m)
    return out


# Joint vectors ---------------------------------------------------------------------------------


def vectors(joints, combined):
    """neutral; each independent joint alone, + and - (so a reversed axis is named); combined.
    A joint whose neutral is a limit, such as a closed jaw, moves a full and a half step.

    joints: [(name, lower, upper)]. A joint alone moves 0.4 of the way to its nearer limit, so
    + and - stay inside the range and the two values differ."""
    neutral = {}
    for name, lower, upper in joints:
        neutral[name] = 0.0 if lower <= 0.0 <= upper else (lower + upper) / 2
    out = [("neutral", dict(neutral))]
    for name, lower, upper in joints:
        zero = neutral[name]
        step = 0.4 * min(upper - zero, zero - lower) if lower < zero < upper else \
            0.4 * (upper - lower)
        if zero == lower:  # a jaw closed at 0 opens only one way: a full and a half step
            out.append((f"only {name} +", {**neutral, name: zero + step}))
            out.append((f"only {name} half", {**neutral, name: zero + step / 2}))
            continue
        out.append((f"only {name} +", {**neutral, name: zero + step}))
        out.append((f"only {name} -", {**neutral, name: zero - step}))
    for label, values in combined:
        out.append((label, {**neutral, **values}))
    return out


# demo_cell ------------------------------------------------------------------------------------

DEMO_DH = [(0.0, math.pi / 2, 0.3, 0.0), (0.4, 0.0, 0.0, math.pi / 2),
           (0.05, math.pi / 2, 0.0, 0.0), (0.0, -math.pi / 2, 0.35, 0.0),
           (0.0, math.pi / 2, 0.0, 0.0), (0.0, 0.0, 0.1, 0.0)]  # (a m, alpha, d m, theta)
DEMO_LIMITS_DEG = [(-170, 170), (-120, 120), (-150, 150), (-180, 180), (-120, 120), (-360, 360)]
ADAPTER_Z, TCP_Z, PAD_Z, TRAVEL = 0.02, 0.15, 0.1, 0.04  # jaws.yaml: gap 0..80 mm, 2 jaws


def demo_frames(q, travel):
    m = eye()
    out = {"base_link": pose(m)}
    for k, ((a, alpha, d, theta), qi) in enumerate(zip(DEMO_DH, q, strict=True), start=1):
        m = mul(m, dh(a, alpha, d, theta + qi))
        out[f"dh_{k}"] = pose(m)
    out["flange"] = pose(m)
    palm = mul(m, t(0, 0, ADAPTER_Z))
    out["palm"] = pose(palm)
    out["tcp"] = pose(mul(palm, t(0, 0, TCP_Z)))
    out["pad_left"] = pose(mul(palm, t(0, travel, PAD_Z)), orientation=False)
    out["pad_right"] = pose(mul(palm, t(0, -travel, PAD_Z)), orientation=False)
    return out


def demo_cell():
    arm = [f"demo_arm_j{i}" for i in range(1, 7)]
    finger = "demo_jaws_finger_left_joint"
    joints = [(name, math.radians(lo), math.radians(hi))
              for name, (lo, hi) in zip(arm, DEMO_LIMITS_DEG, strict=True)]
    joints.append((finger, 0.0, TRAVEL))
    combined = [("combined reach", {**dict(zip(arm, [0.5, -0.4, 0.3, 1.0, -0.6, 0.2],
                                               strict=True)), finger: 0.02}),
                ("combined fold", {**dict(zip(arm, [-1.2, 0.8, -1.0, -0.5, 1.1, -2.0],
                                              strict=True)), finger: 0.035})]
    cases = []
    for label, values in vectors(joints, combined):
        q = [values[name] for name in arm]
        cases.append({"label": label, "joints": values,
                      "frames": demo_frames(q, values[finger]),
                      "jaw_opening_m": round(2 * values[finger], 15)})
    names = {"base_link": "demo_arm_base_link",
             **{f"dh_{k}": f"demo_arm_dh_{k}" for k in range(1, 7)},
             "flange": "demo_arm_flange", "palm": "demo_jaws_palm", "tcp": "demo_jaws_tcp",
             "pad_left": "demo_jaws_pad_left", "pad_right": "demo_jaws_pad_right"}
    return {
        "fixture": "demo_cell",
        "source": "tools/demo_robot.py: arm/dh.csv and gripper/jaws.yaml",
        "root_frame": "world", "root": "base_link",
        "frames": {key: {"tf": name, "mujoco": name} for key, name in names.items()},
        "order": list(names),  # from the root out: the first wrong frame is named
        "joints": {name: {"type": "revolute", "lower": round(lo, 12), "upper": round(hi, 12)}
                   for name, lo, hi in joints[:-1]} | {
            finger: {"type": "prismatic", "lower": 0.0, "upper": TRAVEL},
            "demo_jaws_finger_right_joint": {"type": "prismatic", "lower": 0.0,
                                             "upper": TRAVEL, "mimic": finger}},
        "jaw": {"pads": ["pad_left", "pad_right"], "tolerance_m": JAW_M},
        "cases": cases,
    }


# analytic_arm ---------------------------------------------------------------------------------

D1, A2, A3 = 0.25, 0.3, 0.2
ANALYTIC_LIMITS_DEG = [(-160, 160), (-100, 100), (-140, 140)]
ANALYTIC_DH = """\
# A three-joint elbow arm for the paired-runtime gate (#316). CC0-1.0.
# convention: standard
# length_unit: mm
# angle_unit: deg
joint,type,a,alpha,d,theta,lower,upper,velocity,effort
j1,revolute,0,90,250,0,-160,160,180,100
j2,revolute,300,0,0,0,-100,100,180,100
j3,revolute,200,0,0,0,-140,140,180,50
"""


def analytic_frames(q1, q2, q3):
    """Closed form: no matrix chain."""
    r = A2 * math.cos(q2) + A3 * math.cos(q2 + q3)
    z = D1 + A2 * math.sin(q2) + A3 * math.sin(q2 + q3)
    flange = [r * math.cos(q1), r * math.sin(q1), z]
    # Rz(q1) Rx(90 deg) Rz(q2 + q3) as a quaternion: product of three half-angle quaternions.
    h1, h2 = q1 / 2, (q2 + q3) / 2
    c1, s1, c2, s2, cx = math.cos(h1), math.sin(h1), math.cos(h2), math.sin(h2), \
        math.cos(math.pi / 4)
    # (0,0,s1,c1) * (cx,0,0,cx) = (c1 cx, s1 cx, s1 cx, c1 cx); then * (0,0,s2,c2)
    a = (c1 * cx, s1 * cx, s1 * cx, c1 * cx)
    b = (0.0, 0.0, s2, c2)
    q = (a[3] * b[0] + a[0] * b[3] + a[1] * b[2] - a[2] * b[1],
         a[3] * b[1] - a[0] * b[2] + a[1] * b[3] + a[2] * b[0],
         a[3] * b[2] + a[0] * b[1] - a[1] * b[0] + a[2] * b[3],
         a[3] * b[3] - a[0] * b[0] - a[1] * b[1] - a[2] * b[2])
    if q[3] < 0:
        q = tuple(-v for v in q)
    elbow = [A2 * math.cos(q2) * math.cos(q1), A2 * math.cos(q2) * math.sin(q1),
             D1 + A2 * math.sin(q2)]
    return {"base_link": {"xyz_m": [0.0, 0.0, 0.0], "quat_xyzw": [0.0, 0.0, 0.0, 1.0]},
            "dh_2": {"xyz_m": [round(v, 15) + 0.0 for v in elbow]},
            "flange": {"xyz_m": [round(v, 15) + 0.0 for v in flange],
                       "quat_xyzw": [round(v, 15) + 0.0 for v in q]}}


def analytic_arm():
    names = ["analytic_arm_j1", "analytic_arm_j2", "analytic_arm_j3"]
    joints = [(n, math.radians(lo), math.radians(hi))
              for n, (lo, hi) in zip(names, ANALYTIC_LIMITS_DEG, strict=True)]
    combined = [("combined", dict(zip(names, [0.7, 0.5, -0.9], strict=True)))]
    cases = [{"label": label, "joints": values,
              "frames": analytic_frames(*(values[n] for n in names))}
             for label, values in vectors(joints, combined)]
    return {
        "fixture": "analytic_arm",
        "source": "tests/runtime_gate/fixtures.py: analytic/arm/dh.csv",
        "root_frame": "world", "root": "base_link",
        "frames": {key: {"tf": f"analytic_arm_{key}", "mujoco": f"analytic_arm_{key}"}
                   for key in ("base_link", "dh_2", "flange")},
        "order": ["base_link", "dh_2", "flange"],
        "joints": {n: {"type": "revolute", "lower": round(lo, 12), "upper": round(hi, 12)}
                   for n, lo, hi in joints},
        "cases": cases,
    }


def frozen(oracle: dict) -> str:
    """The file: the oracle, its tolerances and its own digest, canonical JSON."""
    body = {"schema": "rdsa.runtime-oracle", "version": "1.0", **oracle,
            "tolerance": TOLERANCE,
            "scope": "frame poses, joint limits and jaw opening; no dynamics, contact or "
                     "hardware"}
    text = json.dumps(body, sort_keys=True, separators=(",", ":"))
    body["digest"] = "sha256:" + hashlib.sha256(text.encode()).hexdigest()
    return json.dumps(body, sort_keys=True, indent=1) + "\n"


ORACLES = {"demo_cell": demo_cell, "analytic_arm": analytic_arm}
AGREE = 1e-12  # libm differs between Pythons in the last digit; the committed file is the oracle


def same(committed, worked_out) -> bool:
    """The committed oracle is what this script works out, number by number within AGREE. The
    digest is left out: it is of the committed bytes, which load_oracle checks."""
    if isinstance(committed, dict) and isinstance(worked_out, dict):
        keys = set(committed) - {"digest"}
        return keys == set(worked_out) - {"digest"} and all(
            same(committed[k], worked_out[k]) for k in keys)
    if isinstance(committed, list) and isinstance(worked_out, list):
        return len(committed) == len(worked_out) and all(
            same(a, b) for a, b in zip(committed, worked_out, strict=True))
    if isinstance(committed, (int, float)) and isinstance(worked_out, (int, float)) \
            and not isinstance(committed, bool):
        return abs(committed - worked_out) <= AGREE
    return committed == worked_out


def main(argv: list[str]) -> int:
    check = "--check" in argv
    stale = []
    for name, make in ORACLES.items():
        path = HERE / "oracles" / f"{name}.json"
        text = frozen(make())
        if check:
            if not path.is_file() or not same(json.loads(path.read_text()), json.loads(text)):
                stale.append(path.name)
        else:
            path.write_text(text)
    if stale:
        print(f"out of date: {', '.join(stale)}; run python3 tests/runtime_gate/oracles.py",
              file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
