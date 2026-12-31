"""Timestamped joint trajectories for the Robot Designer's debugging playground (#305).

``TrajectoryFile`` is the file format, rdsa.trajectory 1.0 (schemas/trajectory-1.schema.json):
explicit joint ids, time and position units, interpolation policy and frame. ``read`` checks a
file against a RobotDefinition and gives the motion in SI units; a malformed timestamp, an
unknown joint or a missing unit refuses the file with every problem listed. ``analyse`` points
each problem to the exact sample: a joint outside its limits, a jump faster than its velocity
limit, a near singular pose of the selected task rows, and a recorded TCP that the model does
not follow, with the single reversed joint axis that would explain it.

The page does the same in frontend/src/trajectory.ts and kinematics.ts; a shared fixture
(frontend/src/__tests__/trajectoryCases.json, rewritten with RDSA_WRITE_CASES=1 by
rdsa/test/test_trajectory.py) keeps the two in step. This module uses the forward kinematics of
rdsa.authoring.frames and its own singular values, not the page's code.

Nothing here commands a robot: a trajectory is only read and checked.
"""
from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from rdsa.authoring.frames import Pose, frame_pose, link_poses, position
from rdsa.contracts.definition import RobotDefinition
from rdsa.contracts.diagnostics import Diagnostic, DiagnosticError

SCHEMA = "rdsa.trajectory"
VERSION = "1.0"
MAX_POINTS = 200_000
MAX_ANALYSED = 2_000
TCP_TOLERANCE_M = 0.001
NEAR_SINGULAR = 0.05
TASK_ROWS = ("vx", "vy", "vz", "wx", "wy", "wz")
TaskRow = Literal["vx", "vy", "vz", "wx", "wy", "wz"]
TIME = {"s": 1.0, "ms": 1e-3}
ANGLE = {"rad": 1.0, "deg": math.pi / 180}
LENGTH = {"m": 1.0, "mm": 1e-3}
_STEP = 1e-6


class _File(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)


class Units(_File):
    time: Literal["s", "ms"] = Field(description="Unit of t")
    angle: Literal["rad", "deg"] = Field(description="Unit of revolute and continuous joints")
    length: Literal["m", "mm"] = Field(description="Unit of prismatic joints and tcp.positions")


class Point(_File):
    t: float = Field(description="Time stamp; strictly increasing, never re-sorted")
    positions: list[float] = Field(description="One value per joint_names entry")


class RecordedTcp(_File):
    frame: str = Field(description="Frame or link id of the definition that was recorded")
    origin: Literal["independent_measurement", "controller_derived", "model_derived"] = Field(
        description="Where the positions come from")
    positions: list[tuple[float, float, float]] = Field(
        description="One x, y, z per point, in units.length, in the trajectory frame")


class TrajectoryFile(_File):
    """A timestamped joint trajectory, for playback and checks only: never a robot command."""

    schema_: Literal["rdsa.trajectory"] = Field(alias="schema")
    version: Literal["1.0"]
    name: str = "trajectory"
    robot: str | None = Field(default=None, description="Id of the definition it was made for")
    frame: str = Field(description="The definition's root link: the frame of the motion")
    joint_names: list[str] = Field(min_length=1, description="Joint ids, one per position")
    units: Units
    interpolation: Literal["linear", "hold"] = Field(
        description="Between samples: straight in joint space, or held at the sample before")
    points: list[Point] = Field(min_length=2, max_length=MAX_POINTS)
    tcp: RecordedTcp | None = None
    license: str | None = None


@dataclass
class Trajectory:
    """A trajectory read against a definition, in s, rad and m."""

    name: str
    joints: list[str]
    interpolation: str
    frame: str
    t: list[float]
    q: list[list[float]]
    recorded_frame: str | None = None
    recorded_origin: str | None = None
    recorded: list[tuple[float, float, float]] | None = None
    warnings: list[Diagnostic] = field(default_factory=list)


def movable(definition: RobotDefinition) -> list[str]:
    return [j.id for j in definition.joints
            if j.type in ("revolute", "continuous", "prismatic") and j.coupling is None]


def _problem(code: str, message: str, entity: str | None = None,
             sample: int | None = None) -> Diagnostic:
    return Diagnostic(code=code, message=message, entity=entity,
                      path=None if sample is None else f"points[{sample}]")


def _invalid(loc: tuple[int | str, ...], message: str) -> Diagnostic:
    """A schema error, named as the page names it where the page has a name for it."""
    if loc[:1] == ("points",) and len(loc) > 2 and isinstance(loc[1], int):
        code = {"t": "TRAJECTORY_TIMESTAMP", "positions": "TRAJECTORY_ROW"}.get(str(loc[2]))
        if code:
            return _problem(code, f"sample {loc[1]}: {message}", sample=loc[1])
    if loc[:1] == ("tcp",):
        return _problem("TRAJECTORY_TCP", message)
    return _problem("TRAJECTORY_INVALID", f"{'.'.join(map(str, loc))}: {message}")


def read(definition: RobotDefinition, data: Mapping[str, object]) -> Trajectory:
    """Check a trajectory file against a definition. Raises DiagnosticError listing every
    problem; warnings (a movable joint the file leaves out) are kept on the result."""
    if data.get("schema") != SCHEMA or data.get("version") != VERSION:
        raise DiagnosticError([_problem("TRAJECTORY_SCHEMA", f"not {SCHEMA} {VERSION}")])
    units = data.get("units")
    units = units if isinstance(units, Mapping) else {}
    early = [_problem("TRAJECTORY_UNITS", f"units.{key} must be one of {', '.join(table)}")
             for key, table in (("time", TIME), ("angle", ANGLE), ("length", LENGTH))
             if units.get(key) not in table]
    if data.get("interpolation") not in ("linear", "hold"):
        early.append(_problem("TRAJECTORY_INTERPOLATION", "interpolation is linear or hold"))
    if early:
        raise DiagnosticError(early)
    try:
        file = TrajectoryFile.model_validate(data)
    except ValidationError as error:
        raise DiagnosticError([_invalid(e["loc"], e["msg"]) for e in error.errors()]) from error
    problems: list[Diagnostic] = []
    if file.frame != definition.root:
        problems.append(_problem("TRAJECTORY_FRAME",
                                 f"frame {file.frame} is not the root link {definition.root}"))
    joints = {j.id: j for j in definition.joints}
    can_move = movable(definition)
    for column, name in enumerate(file.joint_names):
        if name not in joints:
            problems.append(_problem("TRAJECTORY_UNKNOWN_JOINT",
                                     f"column {column + 1}: {name} is not a joint", name))
        elif name not in can_move:
            problems.append(_problem("TRAJECTORY_NOT_MOVABLE", f"{name} cannot be driven", name))
        if file.joint_names.index(name) != column:
            problems.append(_problem("TRAJECTORY_JOINTS", f"{name} is listed twice", name))
    scale_t = TIME[file.units.time]
    t: list[float] = []
    q: list[list[float]] = []
    for i, point in enumerate(file.points):
        stamp = point.t * scale_t
        if not math.isfinite(stamp):
            problems.append(_problem("TRAJECTORY_TIMESTAMP", f"sample {i}: not finite",
                                     sample=i))
        elif t and stamp <= t[-1]:
            problems.append(_problem("TRAJECTORY_TIMESTAMP",
                                     f"sample {i}: not later than the sample before", sample=i))
        t.append(stamp)
        if len(point.positions) != len(file.joint_names):
            problems.append(_problem("TRAJECTORY_ROW", f"sample {i}: wrong number of values",
                                     sample=i))
            q.append([])
            continue
        if not all(math.isfinite(v) for v in point.positions):
            problems.append(_problem("TRAJECTORY_ROW", f"sample {i}: a value is not finite",
                                     sample=i))
        row = []
        for name, value in zip(file.joint_names, point.positions, strict=True):
            joint = joints.get(name)
            prismatic = joint is not None and joint.type == "prismatic"
            scale = LENGTH[file.units.length] if prismatic else ANGLE[file.units.angle]
            row.append(value * scale)
        q.append(row)
    recorded = None
    if file.tcp is not None:
        frames = {f.id for f in definition.frames} | {link.id for link in definition.links}
        if file.tcp.frame not in frames:
            problems.append(_problem("TRAJECTORY_TCP", f"{file.tcp.frame} is not a frame"))
        if len(file.tcp.positions) != len(file.points):
            problems.append(_problem("TRAJECTORY_TCP", "one recorded position per sample"))
        s = LENGTH[file.units.length]
        recorded = [(x * s, y * s, z * s) for x, y, z in file.tcp.positions]
    if problems:
        raise DiagnosticError(problems)
    warnings = [Diagnostic(code="TRAJECTORY_JOINT_HELD", severity="warning", entity=j,
                           message=f"{j} is not in the trajectory: drawn at 0")
                for j in can_move if j not in file.joint_names]
    return Trajectory(name=file.name, joints=list(file.joint_names),
                      interpolation=file.interpolation, frame=file.frame, t=t, q=q,
                      recorded_frame=file.tcp.frame if file.tcp else None,
                      recorded_origin=file.tcp.origin if file.tcp else None,
                      recorded=recorded, warnings=warnings)


# Kinematics ---------------------------------------------------------------------------------


def _pose(definition: RobotDefinition, target: str, values: Mapping[str, float]) -> Pose:
    return frame_pose(definition, target, poses=link_poses(definition, values))


def _rotation_vector(a: Pose, b: Pose) -> tuple[float, float, float]:
    """log(Ra Rb^T) as axis times angle."""
    r = [[sum(a[i][k] * b[j][k] for k in range(3)) for j in range(3)] for i in range(3)]
    cos = max(-1.0, min(1.0, (r[0][0] + r[1][1] + r[2][2] - 1) / 2))
    angle = math.acos(cos)
    v = (r[2][1] - r[1][2], r[0][2] - r[2][0], r[1][0] - r[0][1])
    if angle < 1e-12:
        return (v[0] / 2, v[1] / 2, v[2] / 2)
    s = angle / (2 * math.sin(angle))
    return (v[0] * s, v[1] * s, v[2] * s)


def jacobian(definition: RobotDefinition, target: str, values: Mapping[str, float]
             ) -> list[list[float]]:
    """6 x n geometric Jacobian of target, rows vx vy vz wx wy wz in the root frame, one
    column per movable joint, by central differences."""
    columns = []
    for joint in movable(definition):
        at = values.get(joint, 0.0)
        plus = _pose(definition, target, {**values, joint: at + _STEP})
        minus = _pose(definition, target, {**values, joint: at - _STEP})
        a, b = position(plus), position(minus)
        w = _rotation_vector(plus, minus)
        columns.append([(a[k] - b[k]) / (2 * _STEP) for k in range(3)]
                       + [w[k] / (2 * _STEP) for k in range(3)])
    return [[c[row] for c in columns] for row in range(6)]


def _eigenvalues(m: list[list[float]]) -> list[float]:
    """Of a small symmetric matrix, by cyclic Jacobi rotations; largest first."""
    a = [row[:] for row in m]
    n = len(a)
    for _ in range(100):
        off = sum(a[p][r] ** 2 for p in range(n) for r in range(p + 1, n))
        if off < 1e-30:
            break
        for p in range(n):
            for r in range(p + 1, n):
                if abs(a[p][r]) < 1e-300:
                    continue
                phi = 0.5 * math.atan2(2 * a[p][r], a[r][r] - a[p][p])
                c, s = math.cos(phi), math.sin(phi)
                for k in range(n):
                    akp, akr = a[k][p], a[k][r]
                    a[k][p], a[k][r] = c * akp - s * akr, s * akp + c * akr
                for k in range(n):
                    apk, ark = a[p][k], a[r][k]
                    a[p][k], a[r][k] = c * apk - s * ark, s * apk + c * ark
    return sorted((a[i][i] for i in range(n)), reverse=True)


def inverse_condition(j: list[list[float]], rows: Sequence[str], length_m: float) -> float:
    """sigma_min / sigma_max of the selected rows, angular rows times length_m."""
    picked = [[v * (length_m if TASK_ROWS.index(r) >= 3 else 1.0)
               for v in j[TASK_ROWS.index(r)]] for r in rows]
    m, n = len(picked), len(picked[0]) if picked else 0
    if not m or not n or m > n:
        return 0.0
    gram = [[sum(picked[a][k] * picked[b][k] for k in range(n)) for b in range(m)]
            for a in range(m)]
    sigma = [math.sqrt(max(0.0, e)) for e in _eigenvalues(gram)]
    if sigma[0] <= 1e-9 * max(1.0, sigma[0]):
        return 0.0
    return sigma[-1] / sigma[0]


# Checks -------------------------------------------------------------------------------------


@dataclass
class Finding:
    code: str
    sample: int
    span: int
    joint: str | None = None


@dataclass
class Analysis:
    samples: list[int]
    stride: int
    inverse_condition: list[float | None]
    tcp: list[tuple[float, float, float] | None]
    findings: list[Finding]


def analysed_samples(count: int, most: int = MAX_ANALYSED) -> tuple[list[int], int]:
    stride = max(1, math.ceil(count / most))
    samples = list(range(0, count, stride))
    if samples[-1] != count - 1:
        samples.append(count - 1)
    return samples, stride


def _runs(flags: Sequence[bool]) -> list[tuple[int, int]]:
    out, start = [], -1
    for i, flag in enumerate(flags):
        if flag and start < 0:
            start = i
        if not flag and start >= 0:
            out.append((start, i - 1))
            start = -1
    if start >= 0:
        out.append((start, len(flags) - 1))
    return out


def _flipped(definition: RobotDefinition, joint: str) -> RobotDefinition:
    return definition.model_copy(update={"joints": [
        j.model_copy(update={"axis": tuple(-a for a in j.axis)})
        if j.id == joint and j.axis is not None else j for j in definition.joints]})


def analyse(definition: RobotDefinition, trajectory: Trajectory, target: str,
            rows: Sequence[str], length_m: float, threshold: float = NEAR_SINGULAR) -> Analysis:
    tr = trajectory
    samples, stride = analysed_samples(len(tr.t))
    values = [dict(zip(tr.joints, row, strict=True)) for row in tr.q]
    conditions: list[float | None] = []
    tcp: list[tuple[float, float, float] | None] = []
    for i in samples:
        pose = _pose(definition, target, values[i])
        tcp.append(position(pose))
        conditions.append(inverse_condition(jacobian(definition, target, values[i]), rows,
                                            length_m))
    findings: list[Finding] = []
    joints = {j.id: j for j in definition.joints}
    for c, name in enumerate(tr.joints):
        limit = joints[name].limit
        lower = limit.lower if limit else None
        upper = limit.upper if limit else None
        out = [(lower is not None and row[c] < lower - 1e-12)
               or (upper is not None and row[c] > upper + 1e-12) for row in tr.q]
        for a, b in _runs(out):
            findings.append(Finding("TRAJECTORY_LIMIT", a, b - a + 1, name))
        if limit is not None and limit.velocity is not None:
            for i in range(1, len(tr.t)):
                speed = abs(tr.q[i][c] - tr.q[i - 1][c]) / (tr.t[i] - tr.t[i - 1])
                if speed > limit.velocity * (1 + 1e-9):
                    findings.append(Finding("TRAJECTORY_VELOCITY", i, 1, name))
                    break
    near = [c is not None and c < threshold for c in conditions]
    for a, b in _runs(near):
        worst = min(range(a, b + 1), key=lambda k: conditions[k] or 0.0)
        findings.append(Finding("TRAJECTORY_NEAR_SINGULAR", samples[worst],
                                samples[b] - samples[a] + 1))
    if tr.recorded is not None and tr.recorded_frame is not None:
        frame, recorded = tr.recorded_frame, tr.recorded

        def error(d: RobotDefinition, i: int) -> float:
            p = position(_pose(d, frame, values[i]))
            return math.dist(p, recorded[i])
        first = next((i for i in samples if error(definition, i) > TCP_TOLERANCE_M), None)
        if first is not None:
            explains = [j for j in movable(definition) if joints[j].axis is not None
                        and all(error(_flipped(definition, j), i) <= TCP_TOLERANCE_M
                                for i in samples)]
            findings.append(Finding("TRAJECTORY_TCP_MISMATCH", first, 1,
                                    explains[0] if len(explains) == 1 else None))
    findings.sort(key=lambda f: f.sample)
    return Analysis(samples, stride, conditions, tcp, findings)
