"""Check a written URDF against the DH table it was made from (#523, benchmark #437).

The URDF side is rdsa.export.kinematics, which reads only the URDF text. The table side is the
DH product written out here from the table's rows, so the check does not go through the
RobotDefinition that both came from: a wrong joint sign, a lost offset or a swapped order in
generation, assembly or export shows up as a difference.

DH frame 0 is where the arm's base places it: ``<prefix>base_link`` moved by the table's base
transform. Each DH frame k (the ``<prefix>dh_k`` link) and the flange are compared with DH
frame 0 times the rows 1 to k, at all joints zero and at seeded random values inside the
table's limits.
"""
from __future__ import annotations

import math
import random
from collections.abc import Sequence

from rdsa.authoring.dh import LENGTH, Table
from rdsa.authoring.frames import (
    Pose,
    chain,
    from_transform,
    rot_x,
    rot_z,
    translation,
)
from rdsa.contracts.diagnostics import Check, Diagnostic
from rdsa.export.kinematics import (
    ANGLE_RAD,
    POSITION_M,
    KinematicsError,
    Quaternion,
    Vector,
    angle_between,
    distance,
    joints_of,
    link_pose,
    quaternion,
)

CHECK = "kinematics.dh_table"
POSES = 50


def _length(value: float, unit: str) -> float:
    multiply, divide = LENGTH[unit]
    return value * multiply / divide


def _angle(value: float, unit: str) -> float:
    return math.radians(value) if unit == "deg" else value


def _row(table: Table, i: int, q: float) -> Pose:
    """The transform of row i at joint value q (rad or m), as the table defines it."""
    row, lu, au = table.rows[i], table.length_unit or "m", table.angle_unit or "rad"
    a, d = _length(row.a, lu), _length(row.d, lu)
    alpha, theta = _angle(row.alpha, au), _angle(row.theta, au)
    if row.type == "revolute":
        theta += row.sign * q
    else:
        d += row.sign * q
    if table.convention == "modified":
        return chain(rot_x(alpha), translation(a, 0, 0), rot_z(theta), translation(0, 0, d))
    return chain(rot_z(theta), translation(0, 0, d), translation(a, 0, 0), rot_x(alpha))


def _limits(table: Table, i: int) -> tuple[float, float]:
    row = table.rows[i]
    scale = (lambda v: _angle(v, table.angle_unit or "rad")) if row.type == "revolute" \
        else (lambda v: _length(v, table.length_unit or "m"))
    low = scale(row.lower) if row.lower is not None else (-math.pi if row.type == "revolute"
                                                           else 0.0)
    high = scale(row.upper) if row.upper is not None else (math.pi if row.type == "revolute"
                                                            else 0.1)
    return low, high


def joint_values(table: Table, count: int = POSES, seed: int = 0) -> list[list[float]]:
    """All joints at zero, then ``count`` vectors drawn inside the limits, the same each run."""
    pick = random.Random(seed)
    spans = [_limits(table, i) for i in range(len(table.rows))]
    return [[0.0] * len(spans), *([pick.uniform(lo, hi) for lo, hi in spans]
                                  for _ in range(count))]


def _split(p: Pose) -> tuple[Vector, Quaternion]:
    rows = tuple(tuple(p[i][:3]) for i in range(3))
    return (p[0][3], p[1][3], p[2][3]), quaternion(rows)  # type: ignore[arg-type]


def check(urdf: str, table: Table, prefix: str, file: str,
          vectors: Sequence[Sequence[float]] | None = None) -> Check:
    """Pass when every DH frame and the flange of the URDF are where the table puts them."""
    if table.base is None or table.convention is None:
        return Check(id=CHECK, status="not_run", summary=f"{file} has no base or convention")
    try:
        joints = joints_of(urdf)
        named = {j.name for j in joints.values()}
        names = [f"{prefix}{row.joint}" for row in table.rows]
        missing = [n for n in names if n not in named]
        if missing:
            return Check(id=CHECK, status="fail", summary=f"the URDF has no joint "
                         f"{', '.join(missing)} of {file}", diagnostics=(Diagnostic(
                             code="KINEMATIC_ENTITY_MISMATCH", entity=missing[0],
                             message=f"the URDF has no joint {missing[0]}",
                             next_action="Check the joint names of the table."),))
        base = link_pose(joints, f"{prefix}base_link")
        origin = chain(_pose(base.xyz, base.quat), from_transform(table.base))
        vectors = vectors if vectors is not None else joint_values(table)
        found: list[Diagnostic] = []
        differences = 0
        worst_m = worst_rad = 0.0
        n = len(table.rows)
        for values in vectors:
            q = dict(zip(names, values, strict=True))
            at = origin
            for k in range(n):
                at = chain(at, _row(table, k, values[k]))
                links = [f"{prefix}dh_{k + 1}"] + ([f"{prefix}flange"] if k == n - 1 else [])
                for link in links:
                    if link not in joints:
                        continue
                    got = link_pose(joints, link, q)
                    xyz, quat = _split(chain(at, from_transform(table.flange))
                                       if link.endswith("flange") and table.flange else at)
                    off, turn = distance(got.xyz, xyz), angle_between(got.quat, quat)
                    worst_m, worst_rad = max(worst_m, off), max(worst_rad, turn)
                    if off > POSITION_M or turn > ANGLE_RAD:
                        differences += 1
                    if (off > POSITION_M or turn > ANGLE_RAD) and len(found) < 10:
                        found.append(Diagnostic(
                            code="KINEMATIC_POSE_MISMATCH", entity=link, unit="m",
                            expected=list(xyz), observed=list(got.xyz),
                            message=f"{link} is {off:.3g} m and {turn:.3g} rad from DH frame "
                            f"{k + 1} of {file} at {[round(v, 4) for v in values]}",
                            next_action="Check the joint signs, offsets and the order of the "
                                        "transforms."))
    except KinematicsError as error:
        return Check(id=CHECK, status="unknown", summary=f"the URDF cannot be read: {error}")
    zero = link_pose(joints, f"{prefix}base_link")
    frame0 = chain(_pose(zero.xyz, zero.quat), from_transform(table.base))
    where = ", ".join(f"{v:.4g}" for v in (frame0[0][3], frame0[1][3], frame0[2][3]))
    summary = (f"DH frames 1-{len(table.rows)} and the flange of {prefix.rstrip('_')} against "
               f"{file} at {len(vectors)} joint vectors: {differences} differences, worst "
               f"{worst_m:.1e} m, {worst_rad:.1e} rad; DH frame 0 at ({where}) m in the root")
    return Check(id=CHECK, status="fail" if found else "pass", summary=summary,
                 diagnostics=tuple(found))


def _pose(xyz: Sequence[float], quat: Sequence[float]) -> Pose:
    x, y, z, w = quat
    r = ((1 - 2 * (y * y + z * z), 2 * (x * y - z * w), 2 * (x * z + y * w)),
         (2 * (x * y + z * w), 1 - 2 * (x * x + z * z), 2 * (y * z - x * w)),
         (2 * (x * z - y * w), 2 * (y * z + x * w), 1 - 2 * (x * x + y * y)))
    return tuple((*r[i], float(xyz[i])) for i in range(3)) + ((0.0, 0.0, 0.0, 1.0),)  # type: ignore[return-value]
