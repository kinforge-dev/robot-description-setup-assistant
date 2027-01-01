"""Transforms and forward kinematics of a RobotDefinition (#295).

A pose is a 4 x 4 homogeneous matrix as a tuple of four rows. ``link_poses`` places every link
of a definition in the frame of its root link for joint values ``q`` (rad or m). The pose of a
link is the product, from the root, of each joint's ``origin`` and then its motion:
a rotation by q about ``axis`` (revolute, continuous) or a translation q along it (prismatic),
both in the child frame, as URDF. A coupled joint takes multiplier * leader + offset.
"""
from __future__ import annotations

import math
from collections.abc import Iterable, Mapping
from dataclasses import dataclass

from rdsa.contracts.definition import Joint, RobotDefinition
from rdsa.contracts.diagnostics import Check, Diagnostic, DiagnosticError
from rdsa.contracts.spec import Transform, quaternion, rpy

Pose = tuple[tuple[float, float, float, float], ...]
IDENTITY: Pose = ((1.0, 0.0, 0.0, 0.0), (0.0, 1.0, 0.0, 0.0), (0.0, 0.0, 1.0, 0.0),
                  (0.0, 0.0, 0.0, 1.0))
POSITION_TOLERANCE_M = 1e-9
ANGLE_TOLERANCE_RAD = 1e-9


def times(a: Pose, b: Pose) -> Pose:
    return tuple(tuple(sum(a[i][k] * b[k][j] for k in range(4)) for j in range(4))  # type: ignore
                 for i in range(4))


def chain(*poses: Pose) -> Pose:
    out = IDENTITY
    for pose in poses:
        out = times(out, pose)
    return out


def inverse(p: Pose) -> Pose:
    r = [[p[j][i] for j in range(3)] for i in range(3)]  # transpose of the rotation
    t = [-sum(r[i][k] * p[k][3] for k in range(3)) for i in range(3)]
    return ((r[0][0], r[0][1], r[0][2], t[0]), (r[1][0], r[1][1], r[1][2], t[1]),
            (r[2][0], r[2][1], r[2][2], t[2]), (0.0, 0.0, 0.0, 1.0))


def translation(x: float, y: float, z: float) -> Pose:
    return ((1.0, 0.0, 0.0, x), (0.0, 1.0, 0.0, y), (0.0, 0.0, 1.0, z), (0.0, 0.0, 0.0, 1.0))


def rotation(axis: Iterable[float], angle: float) -> Pose:
    """About a unit axis through the origin (Rodrigues)."""
    x, y, z = axis
    c, s = math.cos(angle), math.sin(angle)
    v = 1 - c
    return ((c + x * x * v, x * y * v - z * s, x * z * v + y * s, 0.0),
            (y * x * v + z * s, c + y * y * v, y * z * v - x * s, 0.0),
            (z * x * v - y * s, z * y * v + x * s, c + z * z * v, 0.0),
            (0.0, 0.0, 0.0, 1.0))


def rot_x(angle: float) -> Pose:
    return rotation((1.0, 0.0, 0.0), angle)


def rot_z(angle: float) -> Pose:
    return rotation((0.0, 0.0, 1.0), angle)


def from_quaternion(q: Iterable[float], t: Iterable[float] = (0.0, 0.0, 0.0)) -> Pose:
    x, y, z, w = q
    tx, ty, tz = t
    return ((1 - 2 * (y * y + z * z), 2 * (x * y - z * w), 2 * (x * z + y * w), tx),
            (2 * (x * y + z * w), 1 - 2 * (x * x + z * z), 2 * (y * z - x * w), ty),
            (2 * (x * z - y * w), 2 * (y * z + x * w), 1 - 2 * (x * x + y * y), tz),
            (0.0, 0.0, 0.0, 1.0))


def from_transform(t: Transform) -> Pose:
    q = t.quaternion_xyzw if t.quaternion_xyzw is not None else quaternion(t.rpy())
    return from_quaternion(q, t.translation_m)


def to_quaternion(p: Pose) -> tuple[float, float, float, float]:
    """Unit x, y, z, w of the rotation of p, with w >= 0 (Shepperd's method)."""
    m00, m11, m22 = p[0][0], p[1][1], p[2][2]
    trace = m00 + m11 + m22
    if trace > 0:
        s = 2 * math.sqrt(1 + trace)
        q = ((p[2][1] - p[1][2]) / s, (p[0][2] - p[2][0]) / s, (p[1][0] - p[0][1]) / s, s / 4)
    elif m00 >= m11 and m00 >= m22:
        s = 2 * math.sqrt(1 + m00 - m11 - m22)
        q = (s / 4, (p[0][1] + p[1][0]) / s, (p[0][2] + p[2][0]) / s, (p[2][1] - p[1][2]) / s)
    elif m11 >= m22:
        s = 2 * math.sqrt(1 + m11 - m00 - m22)
        q = ((p[0][1] + p[1][0]) / s, s / 4, (p[1][2] + p[2][1]) / s, (p[0][2] - p[2][0]) / s)
    else:
        s = 2 * math.sqrt(1 + m22 - m00 - m11)
        q = ((p[0][2] + p[2][0]) / s, (p[1][2] + p[2][1]) / s, s / 4, (p[1][0] - p[0][1]) / s)
    norm = math.sqrt(sum(v * v for v in q))
    x, y, z, w = (v / norm for v in q)
    return (x, y, z, w) if w >= 0 else (-x, -y, -z, -w)


def to_transform(p: Pose, digits: int | None = 15) -> Transform:
    """The Transform of a pose, as translation and rpy_rad. ``digits`` drops float noise below
    1e-15 (a cos(pi/2) of 6e-17 becomes 0), far under every tolerance."""
    def clean(v: float) -> float:
        return 0.0 if digits is not None and abs(v) < 10 ** -digits else v
    return Transform(translation_m=(clean(p[0][3]), clean(p[1][3]), clean(p[2][3])),
                     rpy_rad=tuple(clean(v) for v in rpy(to_quaternion(p))))  # type: ignore


def position(p: Pose) -> tuple[float, float, float]:
    return (p[0][3], p[1][3], p[2][3])


def angle_between(a: Pose, b: Pose) -> float:
    """The rotation angle between the orientations of two poses, radians."""
    r = times(inverse(a), b)
    cos = (r[0][0] + r[1][1] + r[2][2] - 1) / 2
    sin = math.sqrt((r[2][1] - r[1][2]) ** 2 + (r[0][2] - r[2][0]) ** 2
                    + (r[1][0] - r[0][1]) ** 2) / 2
    return math.atan2(sin, cos)


# Forward kinematics ------------------------------------------------------------------------


def joint_values(definition: RobotDefinition, q: Mapping[str, float]) -> dict[str, float]:
    """The value of every moving joint: given ones, couplings computed, the rest at zero. A
    value given for a coupled joint is refused: it follows its leader."""
    values: dict[str, float] = {}
    by_id = {joint.id: joint for joint in definition.joints}
    unknown = sorted(set(q) - set(by_id))
    coupled = sorted(j for j in q if j in by_id and by_id[j].coupling is not None)
    if unknown or coupled:
        raise DiagnosticError([Diagnostic(
            code="ARGUMENT_INVALID_JOINT", path=f"q.{name}", entity=name,
            message=f"{name} is {'not a joint' if name in unknown else 'coupled to another'}",
            next_action="Give values of the independent joints only.")
            for name in unknown + coupled])

    def value(joint: Joint, depth: int = 0) -> float:
        if joint.id in values:
            return values[joint.id]
        if joint.coupling is not None and depth < len(by_id):
            lead = by_id[joint.coupling.joint]
            result = joint.coupling.multiplier * value(lead, depth + 1) + joint.coupling.offset
        else:
            result = float(q.get(joint.id, 0.0))
        values[joint.id] = result
        return result
    for joint in definition.joints:
        if joint.type != "fixed":
            value(joint)
    return values


def motion(joint: Joint, value: float) -> Pose:
    if joint.type == "fixed" or joint.axis is None:
        return IDENTITY
    if joint.type == "prismatic":
        return translation(*(a * value for a in joint.axis))
    return rotation(joint.axis, value)


def _needs(definition: RobotDefinition) -> None:
    from rdsa.contracts.definition import readiness
    ready = readiness(definition, "kinematic")
    blocking = [d for d in ready.questions if d.code != "DEFINITION_MISSING_FRAME"
                and d.code != "DEFINITION_MISSING_LIMIT"]
    if blocking:
        raise DiagnosticError(blocking)


def link_poses(definition: RobotDefinition, q: Mapping[str, float] | None = None
               ) -> dict[str, Pose]:
    """Every link in the root link's frame. Needs the tree, origins and axes; limits and named
    frames may still be missing. Raises DiagnosticError with the questions otherwise."""
    _needs(definition)
    values = joint_values(definition, q or {})
    by_child = {joint.child: joint for joint in definition.joints}
    poses: dict[str, Pose] = {}

    def pose(link: str) -> Pose:
        if link not in poses:
            joint = by_child.get(link)
            if joint is None:
                poses[link] = IDENTITY
            else:
                assert joint.origin is not None
                poses[link] = chain(pose(joint.parent), from_transform(joint.origin),
                                    motion(joint, values.get(joint.id, 0.0)))
        return poses[link]
    for link in definition.links:
        pose(link.id)
    return poses


def named_frame(definition: RobotDefinition, frame: str) -> tuple[str, Transform | None] | None:
    """The link a named frame is on and where it is there. ``dh_0`` of an arm made from a DH
    table is DH frame 0, where the table's base puts it on the root link (#530): derived from
    the stored table, not stored as a frame, so no existing definition or identity changes."""
    for item in definition.frames:
        if item.id == frame:
            return item.link, item.transform
    if frame == "dh_0" and definition.root is not None:
        table = definition.extensions.get("rdsa.dh_table")
        if isinstance(table, dict) and isinstance(table.get("base"), dict):
            return definition.root, Transform.model_validate(table["base"])
    return None


def frame_names(definition: RobotDefinition) -> list[str]:
    """Every name in_frame takes for this definition: its named frames, dh_0 and its links."""
    names = [item.id for item in definition.frames]
    if "dh_0" not in names and named_frame(definition, "dh_0") is not None:
        names.append("dh_0")
    return names + [link.id for link in definition.links]


def frame_pose(definition: RobotDefinition, frame: str, q: Mapping[str, float] | None = None,
               poses: Mapping[str, Pose] | None = None) -> Pose:
    """A named frame or a link, in the root link's frame."""
    poses = poses if poses is not None else link_poses(definition, q)
    found = named_frame(definition, frame)
    if found is not None:
        link, transform = found
        if transform is None:
            raise DiagnosticError([Diagnostic(
                code="DEFINITION_MISSING_TRANSFORM", entity=frame,
                message=f"where {frame} is on {link} is unknown",
                next_action="Give the frame in its link frame.")])
        return times(poses[link], from_transform(transform))
    if frame in poses:
        return poses[frame]
    raise DiagnosticError([Diagnostic(code="ARGUMENT_UNKNOWN_FRAME", entity=frame,
                                      message=f"no link or frame {frame}",
                                      next_action="Name a link or frame id.")])


def geometry_origin_from_assembly(definition: RobotDefinition, link: str,
                                  at_zero: Pose = IDENTITY) -> Transform:
    """The geometry origin of a mesh exported in assembly coordinates: ``at_zero`` is where the
    mesh's own frame is in the root link frame with every joint at zero (identity when the CAD
    file is in assembly coordinates). Then the mesh is where the CAD put it at zero and turns
    with its link. The caller says the file is in assembly coordinates: nothing guesses it."""
    poses = link_poses(definition)
    return to_transform(times(inverse(poses[link]), at_zero))


def in_link_frame(definition: RobotDefinition, link: str, frame: str,
                  transform: Transform, at_zero: bool = False) -> Transform:
    """A transform given in the named frame or link ``frame``, written in the frame of ``link``
    (#505). A frame on that link, or the link itself, gives a result that no joint value
    changes. A frame or link elsewhere in the definition is taken only with ``at_zero``: the
    caller says the data was drawn with every joint at zero (#530), as a CAD drawing of the
    closed jaws is, and it is then placed where it was drawn. Raises DiagnosticError otherwise."""
    if frame == link:
        return transform
    found = named_frame(definition, frame)
    if found is None and any(item.id == frame for item in definition.links):
        found = frame, to_transform(IDENTITY)
    if found is None:
        raise DiagnosticError([Diagnostic(
            code="ARGUMENT_UNKNOWN_FRAME", entity=frame, path="in_frame",
            expected=frame_names(definition),
            message=f"{definition.id} has no frame or link {frame}",
            next_action="Name one of the expected frames or links, such as one draft_generate "
            "listed.")])
    on, placed = found
    if placed is None:
        raise DiagnosticError([Diagnostic(
            code="DEFINITION_MISSING_TRANSFORM", entity=frame, path="in_frame",
            message=f"where {frame} is on {on} is unknown",
            next_action="Give the frame's transform first, or the origin in the link frame.")])
    if on != link and not at_zero:
        raise DiagnosticError([Diagnostic(
            code="FRAME_ON_OTHER_LINK", entity=frame, path="in_frame", expected=link,
            observed=on, message=f"{frame} is on {on}, not on {link}; where it is from here "
            "depends on the joints between them",
            next_action=f"Give the origin in a frame on {link}, or add at_zero: true if the "
            "data was drawn with every joint at zero (such as jaws drawn closed).")])
    given = times(from_transform(placed), from_transform(transform))
    if on != link:
        poses = link_poses(definition)
        given = times(inverse(poses[link]), times(poses[on], given))
    return to_transform(given)


# Reference poses ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Reference:
    """Where ``frame`` must be, in the root link frame, at joint values ``q``. ``rotation`` is
    a quaternion x, y, z, w, or None to check the position only."""

    q: Mapping[str, float]
    frame: str
    position: tuple[float, float, float]
    rotation: tuple[float, float, float, float] | None = None
    label: str = ""


def check_references(definition: RobotDefinition, references: Iterable[Reference],
                     position_m: float = POSITION_TOLERANCE_M,
                     angle_rad: float = ANGLE_TOLERANCE_RAD,
                     check_id: str = "kinematics.reference_poses") -> Check:
    """Pass when every frame is where an independent reference puts it. A wrong joint sign or
    transform order can agree at zero, so give nonzero configurations too."""
    found: list[Diagnostic] = []
    count = 0
    for i, ref in enumerate(references):
        count += 1
        try:
            actual = frame_pose(definition, ref.frame, ref.q)
        except DiagnosticError as error:
            return Check(id=check_id, status="unknown", summary="the chain is incomplete",
                         diagnostics=error.diagnostics)
        off = math.dist(position(actual), ref.position)
        where = ref.label or f"references[{i}]"
        if off > position_m:
            found.append(Diagnostic(
                code="KINEMATIC_POSE_MISMATCH", path=where, entity=ref.frame, role="position",
                expected=list(ref.position), observed=list(position(actual)), unit="m",
                message=f"{ref.frame} is {off:.3g} m from the reference at {dict(ref.q)}",
                next_action="Check the joint signs, axes and the order of the transforms."))
        if ref.rotation is not None:
            turned = angle_between(from_quaternion(ref.rotation), actual)
            if turned > angle_rad:
                found.append(Diagnostic(
                    code="KINEMATIC_POSE_MISMATCH", path=where, entity=ref.frame,
                    role="orientation", expected=list(ref.rotation),
                    observed=list(to_quaternion(actual)), unit="rad",
                    message=f"{ref.frame} is turned {turned:.3g} rad from the reference",
                    next_action="Check the joint signs, axes and the order of the transforms."))
    if count == 0:
        return Check(id=check_id, status="not_run", summary="no reference poses were given")
    return Check(id=check_id, status="fail" if found else "pass",
                 summary=f"{count} reference poses, {len(found)} differences",
                 diagnostics=tuple(found))
