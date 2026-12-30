"""Forward kinematics of a URDF, in plain Python: no ROS, no numpy, no pydantic but for checks.

The checks of an exported robot compare where its frames are, not only what they are called: a
wrong fixed transform keeps every name (#266). This module reads the joints of a URDF and gives
the pose of any link at a joint vector, so that TF of a launched package, the URDF in a moved
bundle and an independently worked out expectation can be compared with stated tolerances.

A pose is (xyz in m, quaternion x y z w). Rotations follow URDF: rpy is roll about x, then
pitch about y, then yaw about z, all about fixed axes, so R = Rz(yaw) Ry(pitch) Rx(roll).
"""
from __future__ import annotations

import math
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from rdsa.contracts.diagnostics import Check

Vector = tuple[float, float, float]
Quaternion = tuple[float, float, float, float]  # x, y, z, w
Matrix = tuple[Vector, Vector, Vector]  # rows

# Declared tolerances of a pose comparison: 0.1 mm and 0.1 mrad. Those of a check of TF against
# sliders, which round each joint to a step, are given by the caller.
POSITION_M = 1e-4
ANGLE_RAD = 1e-4


@dataclass(frozen=True)
class Joint:
    name: str
    type: str
    parent: str
    child: str
    xyz: Vector
    rpy: Vector
    axis: Vector
    mimic: tuple[str, float, float] | None  # joint, multiplier, offset


@dataclass(frozen=True)
class Pose:
    xyz: Vector
    quat: Quaternion

    def as_dict(self) -> dict[str, list[float]]:
        return {"xyz": [round(v, 9) for v in self.xyz], "quat": [round(v, 9) for v in self.quat]}


class KinematicsError(ValueError):
    """A URDF whose joints do not form a tree, or a link that is not in it."""


def _floats(text: str | None, default: Vector) -> Vector:
    if not text:
        return default
    values = tuple(float(word) for word in text.split())
    if len(values) != 3 or not all(map(math.isfinite, values)):
        raise KinematicsError(f"not three finite numbers: {text!r}")
    return values  # type: ignore[return-value]


def joints_of(urdf: str) -> dict[str, Joint]:
    """The joints by the name of their child link."""
    robot = ET.fromstring(urdf)
    found: dict[str, Joint] = {}
    for node in robot.findall("joint"):
        origin, axis, mimic = node.find("origin"), node.find("axis"), node.find("mimic")
        parent, child = node.find("parent"), node.find("child")
        if parent is None or child is None:
            raise KinematicsError(f"joint {node.get('name')} has no parent or child")
        joint = Joint(
            name=node.get("name") or "",
            type=node.get("type") or "",
            parent=parent.get("link") or "",
            child=child.get("link") or "",
            xyz=_floats(origin.get("xyz") if origin is not None else None, (0.0, 0.0, 0.0)),
            rpy=_floats(origin.get("rpy") if origin is not None else None, (0.0, 0.0, 0.0)),
            axis=_floats(axis.get("xyz") if axis is not None else None, (1.0, 0.0, 0.0)),
            mimic=(mimic.get("joint") or "", float(mimic.get("multiplier", 1)),
                   float(mimic.get("offset", 0))) if mimic is not None else None,
        )
        if joint.child in found:
            raise KinematicsError(f"link {joint.child} has two parents")
        found[joint.child] = joint
    return found


def _mul(a: Matrix, b: Matrix) -> Matrix:
    return tuple(tuple(sum(a[i][k] * b[k][j] for k in range(3)) for j in range(3))
                 for i in range(3))  # type: ignore[return-value]


def _apply(m: Matrix, v: Vector) -> Vector:
    return tuple(sum(m[i][k] * v[k] for k in range(3)) for i in range(3))  # type: ignore


def rpy_matrix(roll: float, pitch: float, yaw: float) -> Matrix:
    cr, sr, cp, sp = math.cos(roll), math.sin(roll), math.cos(pitch), math.sin(pitch)
    cy, sy = math.cos(yaw), math.sin(yaw)
    return ((cy * cp, cy * sp * sr - sy * cr, cy * sp * cr + sy * sr),
            (sy * cp, sy * sp * sr + cy * cr, sy * sp * cr - cy * sr),
            (-sp, cp * sr, cp * cr))


def axis_matrix(axis: Vector, angle: float) -> Matrix:
    """Rodrigues: a turn by angle about the unit vector of axis."""
    norm = math.sqrt(sum(v * v for v in axis))
    if norm == 0:
        raise KinematicsError("a joint axis of length zero")
    x, y, z = (v / norm for v in axis)
    c, s = math.cos(angle), math.sin(angle)
    t = 1 - c
    return ((t * x * x + c, t * x * y - s * z, t * x * z + s * y),
            (t * x * y + s * z, t * y * y + c, t * y * z - s * x),
            (t * x * z - s * y, t * y * z + s * x, t * z * z + c))


IDENTITY: Matrix = ((1.0, 0.0, 0.0), (0.0, 1.0, 0.0), (0.0, 0.0, 1.0))


def quaternion(m: Matrix) -> Quaternion:
    """Of a rotation matrix, with w >= 0."""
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
    return q if q[3] >= 0 else tuple(-v for v in q)  # type: ignore[return-value]


def _position(joint: Joint, values: dict[str, float]) -> float:
    if joint.mimic:
        source, multiplier, offset = joint.mimic
        return values.get(source, 0.0) * multiplier + offset
    return values.get(joint.name, 0.0)


def link_pose(urdf: str | dict[str, Joint], link: str, values: dict[str, float] | None = None,
              base: str | None = None) -> Pose:
    """Where link is in base (the root of the tree if None), at these joint positions in rad
    or m. Joints that are not given are at zero; a mimic joint follows its joint."""
    joints = joints_of(urdf) if isinstance(urdf, str) else urdf
    values = values or {}
    if link not in joints and link not in {joint.parent for joint in joints.values()}:
        raise KinematicsError(f"{link} is not a link of the tree")
    rotation, position = IDENTITY, (0.0, 0.0, 0.0)
    chain: list[Joint] = []
    seen = {link}
    current = link
    while current in joints and current != base:
        chain.append(joints[current])
        current = joints[current].parent
        if current in seen:
            raise KinematicsError(f"the joints go round in a circle at {current}")
        seen.add(current)
    if base is not None and current != base:
        raise KinematicsError(f"{link} is not below {base}")
    for joint in reversed(chain):
        local = rpy_matrix(*joint.rpy)
        offset = joint.xyz
        q = _position(joint, values)
        if joint.type in ("revolute", "continuous"):
            local = _mul(local, axis_matrix(joint.axis, q))
        elif joint.type == "prismatic":
            norm = math.sqrt(sum(v * v for v in joint.axis))
            moved = _apply(local, tuple(v / norm * q for v in joint.axis))  # type: ignore
            offset = tuple(a + b for a, b in zip(offset, moved, strict=True))  # type: ignore
        elif joint.type not in ("fixed",):
            raise KinematicsError(f"joint {joint.name} of type {joint.type} is not supported")
        position = tuple(p + d for p, d in zip(position, _apply(rotation, offset),
                                               strict=True))  # type: ignore[assignment]
        rotation = _mul(rotation, local)
    return Pose(position, quaternion(rotation))


def angle_between(a: Quaternion, b: Quaternion) -> float:
    """The smallest turn from a to b in rad. q and -q are the same rotation.

    From the turn between them, conj(a) b, whose vector part is sin(angle / 2): acos of a dot
    product near 1 would make 1e-9 of rounding look like 4e-5 rad.
    """
    na = math.sqrt(sum(v * v for v in a))
    nb = math.sqrt(sum(v * v for v in b))
    ax, ay, az, aw = (v / na for v in a)
    bx, by, bz, bw = (v / nb for v in b)
    w = aw * bw + ax * bx + ay * by + az * bz
    x = aw * bx - bw * ax - (ay * bz - az * by)
    y = aw * by - bw * ay - (az * bx - ax * bz)
    z = aw * bz - bw * az - (ax * by - ay * bx)
    return 2 * math.atan2(math.sqrt(x * x + y * y + z * z), abs(w))


def distance(a: Vector, b: Vector) -> float:
    return math.sqrt(sum((x - y) ** 2 for x, y in zip(a, b, strict=True)))


def compare_poses(expected: dict[str, Pose], observed: dict[str, Pose | None], *,
                  check_id: str, evidence: str, position_m: float = POSITION_M,
                  angle_rad: float = ANGLE_RAD) -> Check:
    """One check over named frames: each must be there and within both tolerances."""
    # Here, so that tests/check_package.py can use the rest with the Python of ROS alone.
    from rdsa.contracts.diagnostics import Check, Diagnostic

    diagnostics = []
    worst = (0.0, 0.0)
    for frame, want in expected.items():
        got = observed.get(frame)
        if got is None:
            diagnostics.append(Diagnostic(
                code="FRAME_MISSING", message=f"{frame} is not in {evidence}", entity=frame,
                evidence=evidence, next_action="Check the prefix and the link names"))
            continue
        off, turn = distance(want.xyz, got.xyz), angle_between(want.quat, got.quat)
        worst = (max(worst[0], off), max(worst[1], turn))
        if off > position_m:
            diagnostics.append(Diagnostic(
                code="FRAME_POSITION_MISMATCH", entity=frame, unit="m", evidence=evidence,
                message=f"{frame} is {off:.6f} m from where it should be "
                        f"(tolerance {position_m} m)",
                expected=list(want.xyz), observed=list(got.xyz),
                next_action="Compare the fixed joints and mounting offsets on the way to it"))
        if turn > angle_rad:
            diagnostics.append(Diagnostic(
                code="FRAME_ORIENTATION_MISMATCH", entity=frame, unit="rad", evidence=evidence,
                message=f"{frame} is turned {turn:.6f} rad from how it should be "
                        f"(tolerance {angle_rad} rad)",
                expected=list(want.quat), observed=list(got.quat),
                next_action="Compare the rpy of the joints on the way to it"))
    summary = (f"{len(expected)} frames, largest error {worst[0]:.2e} m and {worst[1]:.2e} rad, "
               f"tolerance {position_m} m and {angle_rad} rad")
    return Check(id=check_id, status="fail" if diagnostics else "pass", summary=summary,
                 diagnostics=tuple(diagnostics))
