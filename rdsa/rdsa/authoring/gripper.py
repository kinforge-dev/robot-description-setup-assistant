"""Grippers and tools as RobotDefinitions (#296).

Templates write ordinary definitions: a rigid tool (suction cup, welding torch), opposed
prismatic jaws and angular jaws. A multi-finger tool is a custom joint tree with
``end_effector.type = "custom"``.

Conventions of the jaw templates, in the palm frame: z points away from the mount along the
approach, the jaws close along y. Each finger's link frame sits on its pad face, and the joint
value of a finger is its travel from closed (m for jaws, rad for angular fingers), never the
aperture. The command is the aperture (the gap between the pads, m) or the finger angle (rad):
the leader finger takes ``per_finger * (command - closed)``; the other follows by a coupling.

Two axis conventions give the same motion, and the tests check both:

- ``mirrored``: each finger's axis points away from the other; the follower has multiplier +1.
- ``shared``: both axes point along +y (or +x); the follower has multiplier -1.

Nothing here is a statement about force: ``end_effector.specifications`` holds payload, grasp
force, stroke and actuator only where a source gives them.
"""
from __future__ import annotations

import fnmatch
import math
from collections.abc import Mapping
from typing import Any, Literal

from rdsa.contracts import definition as D
from rdsa.contracts.diagnostics import Diagnostic, DiagnosticError
from rdsa.contracts.spec import Transform

from .frames import Pose, frame_pose, position

AxisConvention = Literal["mirrored", "shared"]
IDENT = {"translation_m": [0.0, 0.0, 0.0], "rpy_rad": [0.0, 0.0, 0.0]}


def _t(transform: Transform | Mapping[str, Any]) -> dict[str, Any]:
    if isinstance(transform, Transform):
        return transform.model_dump(exclude_none=True)
    return dict(transform)


def _limit(lower: float, upper: float, effort: float | None, velocity: float | None) -> dict:
    limit: dict[str, float] = {"lower": lower, "upper": upper}
    if effort is not None:
        limit["effort"] = effort
    if velocity is not None:
        limit["velocity"] = velocity
    return limit


def _mount(document: dict[str, Any], palm: str, adapter: Transform | None) -> str:
    """The root link: an adapter link when there is a spacer, else the palm."""
    if adapter is None:
        return palm
    document["links"].insert(0, {"id": "adapter", "name": "Adapter"})
    document["joints"].insert(0, {"id": "adapter_joint", "type": "fixed", "parent": "adapter",
                                  "child": palm, "origin": _t(adapter)})
    return "adapter"


def _base(id: str, name: str, kind: Literal["end_effector", "tool"]) -> dict[str, Any]:
    return {"schema": D.SCHEMA, "version": D.VERSION, "id": id, "name": name, "kind": kind,
            "links": [], "joints": [], "frames": []}


def _finish(document: dict[str, Any], root: str, tcp: Transform, tcp_link: str,
            tool: dict[str, Any]) -> tuple[D.RobotDefinition | None, list[Diagnostic]]:
    document["root"] = root
    document["frames"][:0] = [
        {"id": "mount", "role": "mount", "link": root, "transform": IDENT},
        {"id": "tcp", "role": "tcp", "link": tcp_link, "transform": _t(tcp)}]
    document["end_effector"] = tool
    definition, found = D.validate(document)
    if definition is not None:
        found += check(definition)
    return (definition if not [d for d in found if d.severity == "error"] else None), found


def rigid_tool(id: str, *, mount_to_tcp: Transform, name: str = "",
               adapter: Transform | None = None,
               specifications: Mapping[str, Any] | None = None,
               kind: Literal["end_effector", "tool"] = "tool"
               ) -> tuple[D.RobotDefinition | None, list[Diagnostic]]:
    """One rigid body, such as a suction cup: no joint that moves. ``mount_to_tcp`` places the
    TCP in the body frame, which is the mount frame unless there is an adapter."""
    document = _base(id, name, kind)
    document["links"].append({"id": "body", "name": name or "Tool"})
    root = _mount(document, "body", adapter)
    return _finish(document, root, mount_to_tcp, "body",
                   {"type": "rigid", "specifications": dict(specifications or {})})


def parallel_jaws(id: str, *, closed_gap_m: float, open_gap_m: float, pad_height_m: float,
                  palm_to_tcp: Transform, name: str = "", adapter: Transform | None = None,
                  axis_convention: AxisConvention = "mirrored", effort_n: float | None = None,
                  velocity_m_s: float | None = None,
                  specifications: Mapping[str, Any] | None = None
                  ) -> tuple[D.RobotDefinition | None, list[Diagnostic]]:
    """Two opposed prismatic jaws. At closed, the pads are ``closed_gap_m`` apart, centred on
    the palm's z axis, ``pad_height_m`` up from the palm frame. Each jaw travels
    (open - closed) / 2."""
    if not open_gap_m >= closed_gap_m >= 0:
        return None, [Diagnostic(
            code="GRIPPER_INCONSISTENT_TRAVEL", path="open_gap_m", entity=id,
            expected=f">= {closed_gap_m} m", observed=open_gap_m, unit="m",
            message="the open gap is smaller than the closed gap",
            next_action="Give the gap between the pads when closed and when fully open.")]
    stroke = (open_gap_m - closed_gap_m) / 2
    document = _base(id, name, "end_effector")
    document["links"] = [{"id": "palm", "name": "Palm"},
                         {"id": "finger_left", "name": "Left finger"},
                         {"id": "finger_right", "name": "Right finger"}]
    right_axis, multiplier = ([0.0, -1.0, 0.0], 1.0) if axis_convention == "mirrored" \
        else ([0.0, 1.0, 0.0], -1.0)
    limit = _limit(0.0, stroke, effort_n, velocity_m_s)
    right_limit = limit if axis_convention == "mirrored" else _limit(-stroke, 0.0, effort_n,
                                                                     velocity_m_s)
    half = closed_gap_m / 2
    document["joints"] = [
        {"id": "finger_left_joint", "type": "prismatic", "parent": "palm",
         "child": "finger_left", "axis": [0.0, 1.0, 0.0], "limit": limit,
         "origin": {"translation_m": [0.0, half, pad_height_m], "rpy_rad": [0.0, 0.0, 0.0]}},
        {"id": "finger_right_joint", "type": "prismatic", "parent": "palm",
         "child": "finger_right", "axis": right_axis, "limit": right_limit,
         "coupling": {"joint": "finger_left_joint", "multiplier": multiplier, "offset": 0.0},
         "origin": {"translation_m": [0.0, -half, pad_height_m],
                    "rpy_rad": [0.0, 0.0, 0.0]}}]
    # The pads face each other: the right pad is turned half a turn about z.
    document["frames"] = [
        {"id": "pad_left", "role": "contact", "link": "finger_left", "transform": IDENT},
        {"id": "pad_right", "role": "contact", "link": "finger_right",
         "transform": {"translation_m": [0.0, 0.0, 0.0], "rpy_rad": [0.0, 0.0, math.pi]}}]
    root = _mount(document, "palm", adapter)
    tool = {"type": "parallel", "contacts": ["pad_left", "pad_right"],
            "command": {"kind": "aperture", "joint": "finger_left_joint",
                        "closed": closed_gap_m, "open": open_gap_m, "per_finger": 0.5},
            "states": {"closed": {"finger_left_joint": 0.0},
                       "open": {"finger_left_joint": stroke}},
            "reference_state": "closed",
            "specifications": {"stroke_m": stroke, **dict(specifications or {})}}
    return _finish(document, root, palm_to_tcp, "palm", tool)


def angular_jaws(id: str, *, pivot_offset_m: float, pivot_height_m: float,
                 finger_length_m: float, closed_angle_rad: float, open_angle_rad: float,
                 palm_to_tcp: Transform, name: str = "", adapter: Transform | None = None,
                 axis_convention: AxisConvention = "mirrored", effort_nm: float | None = None,
                 velocity_rad_s: float | None = None,
                 specifications: Mapping[str, Any] | None = None
                 ) -> tuple[D.RobotDefinition | None, list[Diagnostic]]:
    """Two fingers on pivots at y = +-``pivot_offset_m``, ``pivot_height_m`` up, each
    ``finger_length_m`` long along z with its pad at the tip. A finger's angle is measured from
    z, outward; the pads are 2 (offset + length sin angle) apart."""
    if not open_angle_rad >= closed_angle_rad:
        return None, [Diagnostic(
            code="GRIPPER_INCONSISTENT_TRAVEL", path="open_angle_rad", entity=id,
            expected=f">= {closed_angle_rad} rad", observed=open_angle_rad, unit="rad",
            message="the open angle is smaller than the closed angle",
            next_action="Give the finger angle when closed and when fully open.")]
    travel = open_angle_rad - closed_angle_rad
    document = _base(id, name, "end_effector")
    document["links"] = [{"id": "palm", "name": "Palm"},
                         {"id": "finger_left", "name": "Left finger"},
                         {"id": "finger_right", "name": "Right finger"}]
    # Rx(-a) turns +z toward +y: the left finger opens about -x, the right one about +x.
    right_axis, multiplier = ([1.0, 0.0, 0.0], 1.0) if axis_convention == "mirrored" \
        else ([-1.0, 0.0, 0.0], -1.0)
    limit = _limit(0.0, travel, effort_nm, velocity_rad_s)
    right_limit = limit if axis_convention == "mirrored" else _limit(-travel, 0.0, effort_nm,
                                                                     velocity_rad_s)
    document["joints"] = [
        {"id": "finger_left_joint", "type": "revolute", "parent": "palm",
         "child": "finger_left", "axis": [-1.0, 0.0, 0.0], "limit": limit,
         "origin": {"translation_m": [0.0, pivot_offset_m, pivot_height_m],
                    "rpy_rad": [-closed_angle_rad, 0.0, 0.0]}},
        {"id": "finger_right_joint", "type": "revolute", "parent": "palm",
         "child": "finger_right", "axis": right_axis, "limit": right_limit,
         "coupling": {"joint": "finger_left_joint", "multiplier": multiplier, "offset": 0.0},
         "origin": {"translation_m": [0.0, -pivot_offset_m, pivot_height_m],
                    "rpy_rad": [closed_angle_rad, 0.0, 0.0]}}]
    tip = {"translation_m": [0.0, 0.0, finger_length_m], "rpy_rad": [0.0, 0.0, 0.0]}
    document["frames"] = [
        {"id": "pad_left", "role": "contact", "link": "finger_left", "transform": tip},
        {"id": "pad_right", "role": "contact", "link": "finger_right", "transform": tip}]
    root = _mount(document, "palm", adapter)
    tool = {"type": "angular", "contacts": ["pad_left", "pad_right"],
            "command": {"kind": "angle", "joint": "finger_left_joint",
                        "closed": closed_angle_rad, "open": open_angle_rad, "per_finger": 1.0},
            "states": {"closed": {"finger_left_joint": 0.0},
                       "open": {"finger_left_joint": travel}},
            "reference_state": "closed", "specifications": dict(specifications or {})}
    return _finish(document, root, palm_to_tcp, "palm", tool)


# Commands, gaps and checks -----------------------------------------------------------------


def command_values(definition: D.RobotDefinition, command: float) -> dict[str, float]:
    """The leader joint's value for a command. Raises DiagnosticError naming the joint when the
    command is outside closed..open, or when the tool has no complete command."""
    tool = definition.end_effector
    spec = tool.command if tool is not None else None
    if spec is None or spec.closed is None or spec.open is None or spec.per_finger is None:
        raise DiagnosticError([Diagnostic(
            code="GRIPPER_NO_COMMAND", path="end_effector.command", entity=definition.id,
            message=f"{definition.id} has no complete command (closed, open, per_finger)",
            next_action="Give the command's closed and open values and the leader's share.")])
    low, high = sorted((spec.closed, spec.open))
    if not (low <= command <= high) or not math.isfinite(command):
        raise DiagnosticError([Diagnostic(
            code="GRIPPER_COMMAND_OUT_OF_RANGE", path="command", entity=spec.joint,
            expected=[low, high], observed=command,
            unit="m" if spec.kind == "aperture" else "rad",
            message=f"{command} is outside {low}..{high} for {spec.joint}",
            next_action="Command a value between closed and fully open.")])
    return {spec.joint: spec.per_finger * (command - spec.closed)}


def pad_gap(definition: D.RobotDefinition, q: Mapping[str, float]) -> float:
    """The distance between the first two contact frames, m."""
    tool = definition.end_effector
    if tool is None or len(tool.contacts) < 2:
        raise DiagnosticError([Diagnostic(
            code="GRIPPER_NO_CONTACTS", path="end_effector.contacts", entity=definition.id,
            message="the tool has fewer than two contact frames",
            next_action="Name the contact pad frames.")])
    a, b = (position(frame_pose(definition, c, q)) for c in tool.contacts[:2])
    return math.dist(a, b)


def _joint_path(definition: D.RobotDefinition, joint_id: str, field: str) -> str:
    index = next(i for i, j in enumerate(definition.joints) if j.id == joint_id)
    return f"joints[{index}].{field}"


def check(definition: D.RobotDefinition) -> list[Diagnostic]:
    """Travel and couplings that cannot both hold: the leader's limits against the command's
    stroke, each follower's limits against what its leader drives it to, and named states inside
    the limits. Cycles of couplings are refused by definition.validate already."""
    tool = definition.end_effector
    found: list[Diagnostic] = []
    joints = {j.id: j for j in definition.joints}
    spec = tool.command if tool is not None else None
    if spec is not None and spec.joint in joints and None not in (spec.closed, spec.open,
                                                                  spec.per_finger):
        lead = joints[spec.joint]
        travel = sorted((0.0, spec.per_finger * (spec.open - spec.closed)))  # type: ignore
        if lead.limit is not None and lead.limit.lower is not None \
                and lead.limit.upper is not None \
                and not (math.isclose(lead.limit.lower, travel[0], abs_tol=1e-12)
                         and math.isclose(lead.limit.upper, travel[1], abs_tol=1e-12)):
            found.append(Diagnostic(
                code="GRIPPER_INCONSISTENT_TRAVEL", path=_joint_path(definition, lead.id, "limit"),
                entity=lead.id, expected=travel, observed=[lead.limit.lower, lead.limit.upper],
                message=f"the limits of {lead.id} are not the travel of the command",
                next_action="Make the joint limits per_finger x (open - closed), or correct the "
                            "command."))
    for follower in definition.joints:
        coupling = follower.coupling
        leader = joints.get(coupling.joint) if coupling is not None else None
        if coupling is None or leader is None or leader.limit is None or follower.limit is None:
            continue
        lo, hi = leader.limit.lower, leader.limit.upper
        own_lo, own_hi = follower.limit.lower, follower.limit.upper
        if lo is None or hi is None or own_lo is None or own_hi is None:
            continue
        driven = sorted(coupling.multiplier * v + coupling.offset for v in (lo, hi))
        if driven[0] < own_lo - 1e-12 or driven[1] > own_hi + 1e-12:
            found.append(Diagnostic(
                code="GRIPPER_COUPLING_LIMITS", entity=follower.id, expected=driven,
                path=_joint_path(definition, follower.id, "limit"), observed=[own_lo, own_hi],
                message=f"{leader.id} drives {follower.id} outside its limits",
                next_action="Give the follower limits that cover multiplier x leader + offset."))
    for name, values in (tool.states.items() if tool is not None else ()):
        for joint_id, value in values.items():
            state_joint = joints.get(joint_id)
            if state_joint is None or state_joint.limit is None:
                continue
            low, high = state_joint.limit.lower, state_joint.limit.upper
            if (low is not None and value < low - 1e-12) or \
                    (high is not None and value > high + 1e-12):
                found.append(Diagnostic(
                    code="GRIPPER_STATE_OUT_OF_RANGE", entity=joint_id,
                    path=f"end_effector.states.{name}.{joint_id}", observed=value,
                    expected=[low, high], message=f"the state {name} puts {joint_id} outside "
                    "its limits", next_action="Correct the state or the limits."))
    return found


def constraints(definition: D.RobotDefinition) -> list[dict[str, Any]]:
    """The constraints of the tool by capability key, for a target's support table: each
    coupling (``joint.mimic``) and each retained closed chain (``kinematic.closed_loop``)."""
    found: list[dict[str, Any]] = [
        {"key": "joint.mimic", "joint": j.id, "leader": j.coupling.joint,
         "multiplier": j.coupling.multiplier, "offset": j.coupling.offset}
        for j in definition.joints if j.coupling is not None]
    for joint in definition.extensions.get(D.CLOSED_CHAIN) or []:
        found.append({"key": "kinematic.closed_loop", "joint": joint.get("id")})
    return found


def unsupported(definition: D.RobotDefinition, support: Mapping[str, str], target: str
                ) -> list[Diagnostic]:
    """The constraints a target cannot reproduce. ``support`` is a target's table (key or
    pattern to preserved, approximated or unsupported); a key it does not name is unsupported."""
    found = []
    for item in constraints(definition):
        level = next((v for k, v in support.items() if k == item["key"]), None) or \
            next((v for k, v in support.items() if fnmatch.fnmatch(item["key"], k)), None) or \
            "unsupported"
        if level != "preserved":
            found.append(Diagnostic(
                code="TARGET_CONSTRAINT_" + level.upper(), severity="error"
                if level == "unsupported" else "warning", entity=item["joint"], role=item["key"],
                message=f"{target} {'cannot keep' if level == 'unsupported' else 'approximates'} "
                        f"the {item['key']} of {item['joint']}",
                next_action="Choose another target, or accept the approximation explicitly."))
    return found


def tcp_from_mount(definition: D.RobotDefinition, q: Mapping[str, float] | None = None) -> Pose:
    """The TCP in the mount frame (the mount is the root link frame)."""
    return frame_pose(definition, "tcp", q)
