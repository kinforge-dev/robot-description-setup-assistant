"""A MoveIt 2 configuration package on top of an approved description (#257).

The starter SRDF of #217 (rdsa.export.srdf) says only what the assembly already says. This module
makes a package that move_group loads: planning group, end effector, kinematics, planning
pipeline, joint limits, collision policy and launch files, all for one model and one ROS 2
distribution (Jazzy). It is written from the ResolvedModel, never from guesses:

- The arm group is the chain from the parent link of the first moving joint of the arm instance
  to its flange. Mimic joints are never part of a chain. The end effector is everything above
  the flange; its group holds those links, so that coupled fingers move as their URDF says.
- The TCP is a named frame (<instance>.tcp), rigidly attached to the flange: MoveIt solves IK
  for the flange and carries the fixed transform to the TCP. A TCP that moves with a finger is
  refused, because no pose goal of it is well defined.
- Every name is written as ``$(arg prefix)<name>``: the SRDF is a xacro file, and the launch
  files give the same prefix to the description and to the SRDF, and prefix the joint limits.
- The home state is checked against the limits of the URDF. A value outside them stops the
  export; a joint without a value starts at zero, or at its limit nearest to zero.
- Joint limits: positions come from the URDF; velocities from the URDF where it has one above
  zero. No acceleration, jerk or effort limit is made up. MoveIt 2.12 (Jazzy) times a plan only
  with an acceleration limit on every joint, so without them the pipeline has no time
  parameterization: plans are collision-checked paths without timing, and the manifest says
  so. Accelerations the user gives (acceleration_limits) switch it on, marked as theirs.
- Kinematics: KDL (kdl_kinematics_plugin/KDLKinematicsPlugin of moveit_kinematics), a numeric
  solver. It can miss solutions that exist; no analytic or complete solver is claimed.
- Collisions: pairs that share a joint (also through links without collision geometry) are
  disabled as Adjacent, as the MoveIt Setup Assistant does. Other pairs that may need it, such
  as two fingers that touch when closed, or bodies joined by fixed joints only, are only
  *proposed*, in config/collisions_proposed.yaml, with their reason; they are applied only when
  the caller accepts them by name.
- User edits: config/user.srdf.xacro is included by the generated SRDF and never rewritten.
  rdsa_moveit.json records the digest of every generated file, so that ``stage_update`` can
  write a new export beside the files a user has changed instead of over them.

Planning only by default: the package has no controllers (moveit_controllers.yaml lists none)
and move_group starts with trajectory execution switched off. A plan that succeeds says nothing
about whether a real robot can follow it; the manifest says so in ``readiness``.

Execution on mock hardware (#463), when ``files`` gets an ``execution`` layout: the
<robot>_control package of rdsa.export.control is written beside this one, moveit_controllers.yaml
lists its JointTrajectoryControllers, MoveIt loads the control xacro as its description (so a
single description, with its ros2_control tag, is published), and launch/execute.launch.py
starts the mock, move_group with execution on, and RViz. Only timed plans may be executed, so the
target refuses execution without an acceleration limit on every planned joint.
"""
from __future__ import annotations

import hashlib
import json
import math
import shutil
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from xml.sax.saxutils import quoteattr

from rdsa.contracts.diagnostics import Diagnostic, DiagnosticError
from rdsa.contracts.model import Joint, ResolvedModel

MOVING = ("revolute", "continuous", "prismatic")
SOLVER = "kdl_kinematics_plugin/KDLKinematicsPlugin"
PLANNER = "RRTConnectkConfigDefault"
DISTRO = "jazzy"
MANIFEST = "rdsa_moveit.json"
USER_SRDF = "config/user.srdf.xacro"
STAGED = ".rdsa-staged"
# Planning defaults, not properties of the robot: MoveIt scales every velocity and acceleration
# limit by these unless a request says otherwise.
VELOCITY_SCALING = 0.1
ACCELERATION_SCALING = 0.1


def _problem(code: str, message: str, category: str = "input", **more: Any) -> Diagnostic:
    return Diagnostic(code=code, message=message, category=category, **more)  # type: ignore


@dataclass(frozen=True)
class Exclusion:
    link1: str
    link2: str
    reason: str  # Adjacent, Coupled, Rigid or User
    why: str

    def key(self) -> str:
        return "|".join(sorted((self.link1, self.link2)))


@dataclass
class PlanningSetup:
    """What the package is written from: every value with where it comes from."""

    robot: str
    package: str
    description: str  # the description package
    xacro: str  # urdf/<file> in the description package
    base_link: str
    flange_link: str
    tcp_frame: str | None
    tcp_link: str
    arm_joints: list[str]
    gripper_links: list[str]
    gripper_joints: list[str]  # actuated, not mimic
    mimic_joints: list[str]
    home: dict[str, float]
    home_source: dict[str, str]
    limits: dict[str, dict[str, Any]]
    applied: list[Exclusion]
    proposed: list[Exclusion]
    warnings: list[Diagnostic] = field(default_factory=list)
    tip_link: str = ""  # of the arm chain: the TCP, or the flange (#584)
    gripper_states: dict[str, dict[str, float]] = field(default_factory=dict)  # open, closed
    gripper_home: dict[str, float] = field(default_factory=dict)

    def __post_init__(self) -> None:
        self.tip_link = self.tip_link or self.flange_link

    @property
    def timed(self) -> bool:
        return all(limit["acceleration"] is not None for limit in self.limits.values())


def _children(model: ResolvedModel) -> dict[str, list[Joint]]:
    found: dict[str, list[Joint]] = {}
    for joint in model.joints:
        found.setdefault(joint.parent, []).append(joint)
    return found


def _subtree(model: ResolvedModel, link: str) -> list[str]:
    """The links above link, in tree order, without link itself."""
    children, found, todo = _children(model), [], [link]
    while todo:
        for joint in children.get(todo.pop(0), []):
            found.append(joint.child)
            todo.append(joint.child)
    return found


def _path(model: ResolvedModel, link: str) -> list[Joint]:
    """The joints from the root up to link."""
    by_child = {joint.child: joint for joint in model.joints}
    path: list[Joint] = []
    while link in by_child:
        path.insert(0, by_child[link])
        link = by_child[link].parent
    return path


def _moving(joint: Joint) -> bool:
    return joint.type in MOVING and joint.mimic is None


def _home_of(joint: Joint) -> float:
    limit = joint.limit
    if joint.type == "continuous" or limit is None or limit.lower is None or limit.upper is None:
        return 0.0
    return min(max(0.0, limit.lower), limit.upper)


def _bodies(model: ResolvedModel) -> set[str]:
    return {link.name for link in model.links
            if any(g.role == "collision" and g.shape != "none" for g in link.geometry)}


def collision_policy(model: ResolvedModel) -> tuple[list[Exclusion], list[Exclusion]]:
    """(applied, proposed) exclusions between links with collision geometry."""
    bodies = _bodies(model)
    by_child = {joint.child: joint for joint in model.joints}
    applied: dict[str, Exclusion] = {}
    proposed: dict[str, Exclusion] = {}
    nearest: dict[str, tuple[str, int]] = {}  # body -> (nearest body below, moving joints)
    for body in sorted(bodies):
        link, moving = body, 0
        while link in by_child:
            joint = by_child[link]
            moving += joint.type != "fixed"
            link = joint.parent
            if link in bodies:
                nearest[body] = (link, moving)
                break
    for body, (below, moving) in sorted(nearest.items()):
        if moving <= 1:
            pair = Exclusion(below, body, "Adjacent",
                             "they share a joint" if moving else
                             "they are joined by fixed joints only, through links without "
                             "collision geometry")
            applied[pair.key()] = pair
    # Bodies that one actuated joint moves against each other through its mimic followers,
    # such as two fingers, or the links of a four-bar linkage that a URDF tree cannot close
    # (the inner knuckle and finger tip of a Robotiq 2F-85 touch in every pose).
    joints = {joint.name: joint for joint in model.joints}

    def leader(joint: Joint) -> str:
        seen = {joint.name}
        while joint.mimic is not None and joint.mimic.joint in joints \
                and joint.mimic.joint not in seen:
            joint = joints[joint.mimic.joint]
            seen.add(joint.name)
        return joint.name

    def chain(link: str) -> list[Joint]:
        found = []
        while link in by_child:
            found.append(by_child[link])
            link = by_child[link].parent
        return found

    chains = {body: chain(body) for body in bodies}
    ordered = sorted(bodies)
    for i, a in enumerate(ordered):
        for b in ordered[i + 1:]:
            on_a = {j.name for j in chains[a]}
            on_b = {j.name for j in chains[b]}
            between = [j for j in chains[a] + chains[b] if (j.name in on_a) != (j.name in on_b)
                       and j.type in MOVING]
            leaders = {leader(j) for j in between}
            followers = [j for j in between if j.mimic is not None]
            if len(between) < 2 or len(leaders) != 1 or not followers:
                continue
            pair = Exclusion(a, b, "Coupled",
                             f"{', '.join(sorted(j.name for j in between))} all follow "
                             f"{leaders.pop()} (mimic), so one degree of freedom moves the two "
                             "bodies against each other: fingers may touch when closed, and "
                             "links of a linkage that the URDF tree cannot close touch in every "
                             "pose; MoveIt then reports every state as in collision")
            if pair.key() not in applied:
                proposed[pair.key()] = pair
    # Bodies that are joined only by fixed joints but are not neighbours.
    rigid_groups: dict[str, list[str]] = {}
    for body in sorted(bodies):
        link = body
        while link in by_child and by_child[link].type == "fixed":
            link = by_child[link].parent
        rigid_groups.setdefault(link, []).append(body)
    for members in rigid_groups.values():
        for i, a in enumerate(members):
            for b in members[i + 1:]:
                pair = Exclusion(a, b, "Rigid", "only fixed joints join them, so their distance "
                                 "never changes: they collide always or never")
                if pair.key() not in applied:
                    proposed.setdefault(pair.key(), pair)
    return list(applied.values()), list(proposed.values())


def _outside(joint: Joint, value: float, path: str) -> list[Diagnostic]:
    limit = joint.limit
    if joint.type == "continuous" or limit is None or None in (limit.lower, limit.upper) or (
            limit.lower <= value <= limit.upper):  # type: ignore[operator]
        return []
    return [_problem("PLANNING_HOME_OUT_OF_LIMITS", f"home of {joint.name} is outside its limits",
                     path=path, entity=joint.name, expected=[limit.lower, limit.upper],
                     observed=value, unit="m" if joint.type == "prismatic" else "rad",
                     evidence="the limit of the joint in the URDF",
                     next_action="Give a value within the limits.")]


def plan_setup(model: ResolvedModel, *, description: str, xacro: str, urdf_links: set[str],
               tcp: str | None = None, home: dict[str, float] | None = None,
               accept: tuple[str, ...] = (),
               declared: tuple[tuple[str, str, str], ...] = (),
               accelerations: dict[str, float] | None = None, tip: str = "tcp",
               gripper_states: dict[str, dict[str, float]] | None = None) -> PlanningSetup:
    """Resolve groups, TCP, home, limits and collisions, or raise why not.

    urdf_links: the links of the URDF that the description package expands to. A frame of the
    model that the package folds into a joint origin, such as the turn of a tool, is no link
    there, so it is left out of the SRDF. declared: (link1, link2, why) pairs that the user
    disables, such as two bodies that overlap in every pose. tip: the arm chain ends at the
    TCP (when there is one, fixed to the flange) or at the flange (#584). gripper_states: named
    states of the gripper's joints, such as open and closed from its definition.
    """
    problems: list[Diagnostic] = []
    arms = [i for i in model.instances if i.kind == "arm"]
    if len(arms) != 1:
        raise DiagnosticError([_problem(
            "PLANNING_ARM_UNKNOWN", f"a MoveIt configuration needs exactly one arm instance; "
            f"this model has {len(arms)}", expected=1, observed=[i.id for i in arms],
            next_action="Resolve an assembly with one arm.")])
    arm = arms[0]
    flange = model.frame(f"{arm.id}.flange")
    if flange is None:
        raise DiagnosticError([_problem(
            "PLANNING_FLANGE_UNKNOWN", f"the arm {arm.id} has no flange frame",
            entity=f"{arm.id}.flange", next_action="Give the arm a flange frame.")])
    path = _path(model, flange.link)
    chain = [joint for joint in path if _moving(joint)]
    if not chain:
        raise DiagnosticError([_problem(
            "PLANNING_CHAIN_EMPTY", f"no moving joint lies between the root and {flange.link}",
            entity=flange.link, next_action="Check the joints of the arm.")])
    foreign = [j.name for j in chain if j.instance not in (None, arm.id)]
    if foreign:
        problems.append(_problem(
            "PLANNING_CHAIN_FOREIGN", "moving joints of another instance lie below the arm, "
            "such as a rail; they are planned as part of the arm group",
            severity="warning", observed=foreign))
    base = chain[0].parent
    needed = {base, flange.link, *(j.child for j in chain)}
    if needed - urdf_links:
        raise DiagnosticError([_problem(
            "PLANNING_LINK_UNKNOWN", "links of the arm chain are not in the URDF of the "
            "description package", category="internal", observed=sorted(needed - urdf_links),
            next_action="Report this: the description and the model disagree.")])
    above = [link for link in _subtree(model, flange.link) if link in urdf_links]
    joints = {joint.name: joint for joint in model.joints}
    gripper_joints = [j.name for j in model.joints if j.child in above and _moving(j)]
    mimic_joints = [j.name for j in model.joints if j.child in above and j.mimic is not None]
    # The TCP.
    tcps = [f for f in model.frames if f.name.endswith(".tcp")]
    chosen = model.frame(tcp) if tcp else None
    if tcp and chosen is None:
        raise DiagnosticError([_problem(
            "FRAME_UNKNOWN", f"{tcp} is not a named frame of this model", path="options.tcp",
            entity=tcp, expected=[f.name for f in model.frames],
            next_action="Use a name from expected, or leave tcp out.")])
    if chosen is None:
        mounted = [f for f in tcps if f.link in above]
        chosen = mounted[-1] if mounted else next(
            (f for f in tcps if f.instance == arm.id), None)
    tcp_link = chosen.link if chosen is not None else flange.link
    if tcp_link != flange.link:
        if tcp_link not in above:
            raise DiagnosticError([_problem(
                "PLANNING_TCP_NOT_ON_FLANGE", f"the TCP {chosen.name if chosen else tcp_link} is "
                f"not on the flange {flange.link}, so no arm motion moves it",
                entity=tcp_link, next_action="Choose a TCP of the tool on the flange.")])
        moving = [j.name for j in _path(model, tcp_link)[len(path):] if j.type != "fixed"]
        if moving:
            raise DiagnosticError([_problem(
                "PLANNING_TCP_NOT_RIGID", f"the TCP {chosen.name if chosen else tcp_link} "
                "moves relative to the flange, so a pose goal of it depends on the fingers",
                entity=tcp_link, observed=moving,
                next_action="Choose a TCP on the palm of the tool, fixed to the flange.")])
    # Home, against the limits of the URDF. A gripper joint's goes in the gripper's home.
    given = dict(home or {})
    values: dict[str, float] = {}
    source: dict[str, str] = {}
    gripper_home: dict[str, float] = {}
    for name in given:
        if name in gripper_joints:
            gripper_home[name] = float(given[name])
            problems += _outside(joints[name], gripper_home[name], f"options.home.{name}")
        elif name not in [j.name for j in chain]:
            problems.append(_problem(
                "PLANNING_HOME_JOINT_UNKNOWN", f"{name} is not a joint of the arm or the "
                "gripper group", path=f"options.home.{name}", entity=name,
                expected=[j.name for j in chain] + gripper_joints,
                next_action="Name a joint of the arm or of the gripper; a coupled finger "
                            "follows its leader."))
    states: dict[str, dict[str, float]] = {}
    for state, joint_values in (gripper_states or {}).items():
        kept = {n: float(v) for n, v in joint_values.items() if n in gripper_joints}
        if kept:
            states[state] = kept
    for joint in chain:
        if joint.name in given:
            value = float(given[joint.name])
            limit = joint.limit
            if joint.type != "continuous" and limit is not None and None not in (
                    limit.lower, limit.upper) and not (
                    limit.lower <= value <= limit.upper):  # type: ignore[operator]
                problems.append(_problem(
                    "PLANNING_HOME_OUT_OF_LIMITS", f"home of {joint.name} is outside its limits",
                    path=f"options.home.{joint.name}", entity=joint.name,
                    expected=[limit.lower, limit.upper], observed=value,
                    unit="m" if joint.type == "prismatic" else "rad",
                    evidence="the limit of the joint in the URDF",
                    next_action="Give a value within the limits."))
            values[joint.name], source[joint.name] = value, "user"
        else:
            values[joint.name] = _home_of(joint)
            source[joint.name] = "derived: zero, or the limit nearest to zero"
    errors = [p for p in problems if p.severity == "error"]
    if errors:
        raise DiagnosticError(errors)
    # Limits, as the URDF has them.
    limits: dict[str, dict[str, Any]] = {}
    warnings = [p for p in problems if p.severity != "error"]
    for name in [j.name for j in chain] + gripper_joints:
        joint = joints[name]
        limit = joint.limit
        velocity = limit.velocity if limit is not None and limit.velocity else None
        limits[name] = {
            "type": joint.type,
            "lower": None if limit is None or joint.type == "continuous" else limit.lower,
            "upper": None if limit is None or joint.type == "continuous" else limit.upper,
            "velocity": velocity,
            "acceleration": None,
            "acceleration_source": None,
            "source": joint.trace.source or joint.trace.provenance,
            "provenance": joint.trace.provenance,
        }
        if velocity is None:
            warnings.append(_problem(
                "PLANNING_VELOCITY_UNKNOWN", f"{name} has no velocity limit above zero",
                severity="warning", entity=name,
                next_action="Give the joint a velocity limit; until then MoveIt times its "
                            "trajectories with no limit of the robot."))
    given_accelerations = dict(accelerations or {})
    if given_accelerations:
        wrong = sorted(set(given_accelerations) - set(limits))
        absent = sorted(set(limits) - set(given_accelerations))
        bad = sorted(n for n, v in given_accelerations.items()
                     if not (math.isfinite(v) and v > 0))
        found = [_problem("PLANNING_ACCELERATION_UNKNOWN_JOINT", f"{n} is not a planned joint",
                          path=f"options.acceleration_limits.{n}", entity=n,
                          expected=sorted(limits)) for n in wrong]
        found += [_problem("PLANNING_ACCELERATION_INVALID", f"the acceleration of {n} must be "
                           "above zero", path=f"options.acceleration_limits.{n}", entity=n,
                           observed=given_accelerations[n]) for n in bad]
        if absent:
            found.append(_problem(
                "PLANNING_ACCELERATION_PARTIAL", "MoveIt times a plan only with an "
                "acceleration limit on every planned joint", path="options.acceleration_limits",
                observed=absent, next_action="Give every joint of observed one, or none."))
        if found:
            raise DiagnosticError(found)
        for name, value in given_accelerations.items():
            limits[name]["acceleration"] = float(value)
            limits[name]["acceleration_source"] = "user"
    applied, proposed = collision_policy(model)
    for link1, link2, why in declared:
        unknown_links = sorted({link1, link2} - urdf_links)
        if unknown_links or link1 == link2:
            raise DiagnosticError([_problem(
                "PLANNING_EXCLUSION_UNKNOWN", f"{link1}|{link2} is not a pair of two links "
                "of the URDF", path="options.disable_collisions", observed=unknown_links,
                next_action="Name two links of the description.")])
        if not why.strip():
            raise DiagnosticError([_problem(
                "PLANNING_EXCLUSION_UNEXPLAINED", f"say why {link1} and {link2} need no "
                "collision check", path="options.disable_collisions",
                next_action="Give the reason the pair is safe to ignore.")])
        pair = Exclusion(link1, link2, "User", why.strip())
        applied = [p for p in applied if p.key() != pair.key()] + [pair]
        proposed = [p for p in proposed if p.key() != pair.key()]
    keys = {p.key(): p for p in proposed}
    unknown = [key for key in accept if key not in keys and key not in ("Coupled", "Rigid")]
    if unknown:
        raise DiagnosticError([_problem(
            "PLANNING_EXCLUSION_UNKNOWN", f"{key} is not a proposed collision exclusion",
            path="options.accept_collision_exclusions", entity=key,
            expected=sorted(keys), next_action="Accept pairs from collisions_proposed.yaml.")
            for key in unknown])
    accepted = [p for p in proposed if p.key() in accept or p.reason in accept]
    applied += [Exclusion(p.link1, p.link2, p.reason, p.why + "; accepted by the user")
                for p in accepted]
    proposed = [p for p in proposed if p not in accepted]
    robot = model.name
    tip_link = tcp_link if tip == "tcp" and tcp_link in urdf_links else flange.link
    return PlanningSetup(
        tip_link=tip_link, gripper_states=states, gripper_home=gripper_home,
        robot=robot, package=f"{robot}_moveit_config", description=description, xacro=xacro,
        base_link=base, flange_link=flange.link, tcp_frame=chosen.name if chosen else None,
        tcp_link=tcp_link, arm_joints=[j.name for j in chain], gripper_links=above,
        gripper_joints=gripper_joints, mimic_joints=mimic_joints, home=values,
        home_source=source, limits=limits, applied=applied, proposed=proposed,
        warnings=warnings)


# The files -----------------------------------------------------------------------------------

P = "$(arg prefix)"


def srdf(setup: PlanningSetup) -> str:
    lines = [
        '<?xml version="1.0"?>',
        "<!-- Written by RDSA (#257). Edit config/user.srdf.xacro instead: a new export",
        "     replaces this file. Every name gets the prefix of the launch argument. -->",
        f'<robot xmlns:xacro="http://www.ros.org/wiki/xacro" name={quoteattr(setup.robot)}>',
        '  <xacro:arg name="prefix" default=""/>',
        '  <group name="arm">',
        f'    <chain base_link="{P}{setup.base_link}" tip_link="{P}{setup.tip_link}"/>',
        "  </group>",
    ]
    if setup.gripper_links:
        lines.append('  <group name="gripper">')
        lines += [f'    <link name="{P}{link}"/>' for link in setup.gripper_links]
        lines.append("  </group>")
    lines.append('  <group_state name="home" group="arm">')
    lines += [f'    <joint name="{P}{name}" value="{value!r}"/>'
              for name, value in setup.home.items()]
    lines.append("  </group_state>")
    gripper_states = {**({"home": setup.gripper_home} if setup.gripper_home else {}),
                      **setup.gripper_states}
    for state, values in gripper_states.items() if setup.gripper_links else ():
        lines.append(f'  <group_state name={quoteattr(state)} group="gripper">')
        lines += [f'    <joint name="{P}{name}" value="{value!r}"/>'
                  for name, value in values.items()]
        lines.append("  </group_state>")
    if setup.gripper_links:
        lines.append(f'  <end_effector name="gripper" parent_link="{P}{setup.flange_link}" '
                     'group="gripper" parent_group="arm"/>')
    for pair in sorted(setup.applied, key=Exclusion.key):
        lines.append(f'  <disable_collisions link1="{P}{pair.link1}" link2="{P}{pair.link2}" '
                     f'reason="{pair.reason}"/>')
    lines += [f'  <xacro:include filename="$(find {setup.package})/{USER_SRDF}"/>',
              "</robot>", ""]
    return "\n".join(lines)


USER = """<?xml version="1.0"?>
<!-- Yours: the SRDF of this package includes this file, and RDSA never writes it again.
     Add groups, states or <disable_collisions> here, with $(arg prefix) before each name. -->
<robot xmlns:xacro="http://www.ros.org/wiki/xacro">
</robot>
"""


def _yaml(value: Any, indent: int = 0) -> str:
    """Plain YAML of dicts, lists and scalars; JSON scalars are YAML."""
    pad = " " * indent
    if isinstance(value, dict):
        if not value:
            return pad + "{}\n"
        out = ""
        for key, item in value.items():
            if isinstance(item, (dict, list)) and item:
                out += f"{pad}{key}:\n{_yaml(item, indent + 2)}"
            else:
                out += f"{pad}{key}: {_scalar(item)}\n"
        return out
    if isinstance(value, list):
        if not value:
            return pad + "[]\n"
        out = ""
        for item in value:
            if isinstance(item, (dict, list)) and item:
                body = _yaml(item, indent + 2)
                out += f"{pad}- {body.lstrip()}"
            else:
                out += f"{pad}- {_scalar(item)}\n"
        return out
    return pad + _scalar(value) + "\n"


def _scalar(value: Any) -> str:
    if isinstance(value, dict):
        return "{}"
    if isinstance(value, list):
        return "[]"
    if isinstance(value, float):
        return repr(value)
    return json.dumps(value)


def kinematics(setup: PlanningSetup) -> str:
    return ("# Numeric IK of the arm chain (KDL). It may miss solutions that exist.\n"
            + _yaml({"arm": {"kinematics_solver": SOLVER,
                             "kinematics_solver_search_resolution": 0.005,
                             "kinematics_solver_timeout": 0.05}}))


def joint_limits(setup: PlanningSetup) -> str:
    limits = {}
    for name, limit in setup.limits.items():
        entry: dict[str, Any] = {"has_velocity_limits": limit["velocity"] is not None}
        if limit["velocity"] is not None:
            entry["max_velocity"] = float(limit["velocity"])
        entry["has_acceleration_limits"] = limit["acceleration"] is not None
        if limit["acceleration"] is not None:
            entry["max_acceleration"] = float(limit["acceleration"])  # given by the user
        limits[name] = entry
    head = ("# Velocities from the URDF; accelerations as the user gave them.\n" if setup.timed
            else "# Velocities from the URDF. No accelerations are known and none are made up,\n"
                 "# so plans are not timed (see ompl_planning.yaml).\n")
    return (head + "# The launch files put the prefix before each joint name.\n"
            + _yaml({"default_velocity_scaling_factor": VELOCITY_SCALING,
                     "default_acceleration_scaling_factor": ACCELERATION_SCALING,
                     "joint_limits": limits}))


# How finely OMPL checks a motion between two states, as a fraction of the state space: the
# MoveIt Setup Assistant's value. OMPL's own default, 0.01, stepped a finger through a wall 30 mm
# thick in the MoveIt benchmark pilot (#550), and ValidateSolution then refused every path.
SEGMENT_FRACTION = 0.005


def ompl(setup: PlanningSetup) -> str:
    group = {"planner_configs": [PLANNER], "default_planner_config": PLANNER,
             "longest_valid_segment_fraction": SEGMENT_FRACTION}
    groups = {"arm": dict(group)}
    if setup.gripper_joints:
        groups["gripper"] = dict(group)
    return _yaml({
        "planning_plugins": ["ompl_interface/OMPLPlanner"],
        "request_adapters": [
            "default_planning_request_adapters/ResolveConstraintFrames",
            "default_planning_request_adapters/ValidateWorkspaceBounds",
            "default_planning_request_adapters/CheckStartStateBounds",
            "default_planning_request_adapters/CheckStartStateCollision"],
        # Without an acceleration limit on every joint, TOTG refuses every plan in Jazzy.
        "response_adapters": [
            *(["default_planning_response_adapters/AddTimeOptimalParameterization"]
              if setup.timed else []),
            "default_planning_response_adapters/ValidateSolution",
            "default_planning_response_adapters/DisplayMotionPath"],
        "start_state_max_bounds_error": 0.1,
        "planner_configs": {PLANNER: {"type": "geometric::RRTConnect", "range": 0.0}},
        **groups})


# An empty list of controller names would be an empty parameter, which launch refuses.
CONTROLLERS = """\
# Planning only: no controllers. move_group starts with trajectory execution switched off.
moveit_controller_manager: moveit_simple_controller_manager/MoveItSimpleControllerManager
"""



def controllers_yaml(execution: dict) -> str:
    """The JointTrajectoryControllers of the control package, for MoveIt's simple manager.
    Joint names without prefix: moveit_common.configs puts it before them."""
    names = list(execution["controllers"])
    return ("# Trajectory execution on the mock controllers of " + execution["package"] + ".\n"
            "# Joint names get the launch argument prefix in launch/moveit_common.py.\n"
            + _yaml({
                "moveit_controller_manager":
                    "moveit_simple_controller_manager/MoveItSimpleControllerManager",
                "moveit_simple_controller_manager": {
                    "controller_names": names,
                    **{name: {"type": "FollowJointTrajectory",
                              "action_ns": "follow_joint_trajectory", "default": True,
                              "joints": list(joints)}
                       for name, joints in execution["controllers"].items()}}}))


SCHEMA = ('<?xml-model href="http://download.ros.org/schema/package_format3.xsd" '
          'schematypens="http://www.w3.org/2001/XMLSchema"?>')
PACKAGE_XML = """<?xml version="1.0"?>
{schema}
<package format="3">
  <name>{package}</name>
  <version>0.1.0</version>
  <description>MoveIt 2 planning configuration of {robot}, written by the Robot Description
    Setup Assistant. {mode}</description>
  <maintainer email="user@example.com">user</maintainer>
  <license>BSD-3-Clause</license>

  <buildtool_depend>ament_cmake</buildtool_depend>

  <exec_depend>{description}</exec_depend>{control_depend}
  <exec_depend>joint_state_publisher</exec_depend>
  <exec_depend>launch_ros</exec_depend>
  <exec_depend>moveit_configs_utils</exec_depend>
  <exec_depend>moveit_kinematics</exec_depend>
  <exec_depend>moveit_planners_ompl</exec_depend>
  <exec_depend>moveit_ros_move_group</exec_depend>
  <exec_depend>moveit_ros_visualization</exec_depend>
  <exec_depend>moveit_simple_controller_manager</exec_depend>
  <exec_depend>robot_state_publisher</exec_depend>
  <exec_depend>rviz2</exec_depend>
  <exec_depend>xacro</exec_depend>

  <export>
    <build_type>ament_cmake</build_type>
  </export>
</package>
"""

CMAKE = """cmake_minimum_required(VERSION 3.8)
project({package})

find_package(ament_cmake REQUIRED)

install(DIRECTORY config launch DESTINATION share/${{PROJECT_NAME}})
install(FILES {manifest} DESTINATION share/${{PROJECT_NAME}})

ament_package()
"""

COMMON = '''"""The MoveIt configuration of {robot}, for the launch files beside this one."""
import os

from ament_index_python.packages import get_package_share_directory
from moveit_configs_utils import MoveItConfigsBuilder

ROBOT = "{robot}"
PACKAGE = "{package}"
DESCRIPTION = "{description}"
XACRO = "{xacro}"


def configs(prefix):
    """MoveIt's parameters, with prefix before every link and joint name."""
    description = get_package_share_directory(DESCRIPTION)
    mappings = {{"prefix": prefix}}
    config = (
        MoveItConfigsBuilder(ROBOT, package_name=PACKAGE)
        .robot_description(file_path=os.path.join(description, "urdf", XACRO),
                           mappings=mappings)
        .robot_description_semantic(file_path="config/{robot}.srdf.xacro", mappings=mappings)
        .robot_description_kinematics(file_path="config/kinematics.yaml")
        .joint_limits(file_path="config/joint_limits.yaml")
        .planning_pipelines(pipelines=["ompl"], default_planning_pipeline="ompl")
        .trajectory_execution(file_path="config/moveit_controllers.yaml",
                              moveit_manage_controllers=False)
        .planning_scene_monitor(publish_robot_description=True,
                                publish_robot_description_semantic=True)
        .to_moveit_configs()
    )
    planning = config.joint_limits.setdefault("robot_description_planning", {{}})
    planning["joint_limits"] = {{
        prefix + name: value for name, value in (planning.get("joint_limits") or {{}}).items()}}
    manager = config.trajectory_execution.get("moveit_simple_controller_manager") or {{}}
    for name in manager.get("controller_names", []):
        manager[name]["joints"] = [prefix + joint for joint in manager[name]["joints"]]
    return config


# Planning only: no trajectory is sent anywhere.
PLANNING_ONLY = {{"allow_trajectory_execution": False}}
'''

MOVE_GROUP = '''"""move_group of {robot}, planning only. Arguments: prefix."""
import os
import sys

from launch import LaunchDescription
from launch.actions import DeclareLaunchArgument, OpaqueFunction
from launch.substitutions import LaunchConfiguration
from launch_ros.actions import Node

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from moveit_common import PLANNING_ONLY, configs  # noqa: E402


def nodes(context):
    config = configs(LaunchConfiguration("prefix").perform(context))
    return [Node(package="moveit_ros_move_group", executable="move_group", output="screen",
                 parameters=[config.to_dict(), PLANNING_ONLY])]


def generate_launch_description():
    return LaunchDescription([
        DeclareLaunchArgument("prefix", default_value="",
                              description="Put before every link and joint name"),
        OpaqueFunction(function=nodes),
    ])
'''

DEMO = '''"""{robot} in RViz with MoveIt's MotionPlanning panel, planning only.

Arguments: prefix, and rviz or use_rviz (true or false). The joints start at the home state
of the SRDF.
"""
import os
import sys

from launch import LaunchDescription
from launch.actions import DeclareLaunchArgument, OpaqueFunction
from launch.conditions import IfCondition
from launch.substitutions import LaunchConfiguration
from launch_ros.actions import Node

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from moveit_common import PACKAGE, PLANNING_ONLY, configs  # noqa: E402

from ament_index_python.packages import get_package_share_directory  # noqa: E402

HOME = {home}


def nodes(context):
    prefix = LaunchConfiguration("prefix").perform(context)
    config = configs(prefix)
    rviz = os.path.join(get_package_share_directory(PACKAGE), "config", "moveit.rviz")
    return [
        Node(package="robot_state_publisher", executable="robot_state_publisher",
             output="screen", parameters=[config.robot_description]),
        Node(package="joint_state_publisher", executable="joint_state_publisher",
             output="screen",
             parameters=[{{f"zeros.{{prefix}}{{name}}": value for name, value in HOME.items()}}]),
        Node(package="moveit_ros_move_group", executable="move_group", output="screen",
             parameters=[config.to_dict(), PLANNING_ONLY]),
        Node(package="rviz2", executable="rviz2", output="log", arguments=["-d", rviz],
             parameters=[config.robot_description, config.robot_description_semantic,
                         config.robot_description_kinematics, config.planning_pipelines,
                         config.joint_limits],
             condition=IfCondition(LaunchConfiguration("use_rviz"))),
    ]


def generate_launch_description():
    return LaunchDescription([
        DeclareLaunchArgument("prefix", default_value="",
                              description="Put before every link and joint name"),
        DeclareLaunchArgument("rviz", default_value="true", description="Open RViz"),
        DeclareLaunchArgument("use_rviz", default_value=LaunchConfiguration("rviz"),
                              description="The same as rviz, the name MoveIt's own launch "
                                          "files use"),
        OpaqueFunction(function=nodes),
    ])
'''

EXECUTE = '''"""{robot} on mock hardware, planned and moved by MoveIt (#463).

Starts mock.launch.py of {control} (robot_state_publisher with the control xacro, the controller
manager with mock_components/GenericSystem, the broadcaster and the trajectory controllers),
then move_group with trajectory execution on, then RViz with the MotionPlanning display.
Arguments: prefix, and rviz or use_rviz (true or false). Never connects to a robot.
"""
import importlib.util
import os
import sys

from ament_index_python.packages import get_package_share_directory
from launch import LaunchDescription
from launch.actions import DeclareLaunchArgument, OpaqueFunction, RegisterEventHandler
from launch.conditions import IfCondition
from launch.event_handlers import OnProcessExit
from launch.substitutions import LaunchConfiguration
from launch_ros.actions import Node

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from moveit_common import PACKAGE, configs  # noqa: E402

CONTROL = "{control}"
# robot_state_publisher of the mock publishes the description: move_group does not publish a
# second one.
EXECUTION = {{"allow_trajectory_execution": True, "publish_robot_description": False}}


def mock_nodes(context):
    """robot_state_publisher, ros2_control_node and the spawner of {control}'s mock.launch.py,
    with the same prefix argument."""
    path = os.path.join(get_package_share_directory(CONTROL), "launch", "mock.launch.py")
    spec = importlib.util.spec_from_file_location("rdsa_mock_launch", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.nodes(context)


def nodes(context):
    prefix = LaunchConfiguration("prefix").perform(context)
    config = configs(prefix)
    rviz = os.path.join(get_package_share_directory(PACKAGE), "config", "moveit.rviz")
    mock = mock_nodes(context)
    spawner = mock[-1]
    after = [
        Node(package="moveit_ros_move_group", executable="move_group", output="screen",
             parameters=[config.to_dict(), EXECUTION]),
        Node(package="rviz2", executable="rviz2", output="log", arguments=["-d", rviz],
             parameters=[config.robot_description, config.robot_description_semantic,
                         config.robot_description_kinematics, config.planning_pipelines,
                         config.joint_limits],
             condition=IfCondition(LaunchConfiguration("use_rviz"))),
    ]
    # move_group connects to the controllers' actions when it starts: start it once the
    # spawner has activated them, so that the first execution finds them.
    return [*mock, RegisterEventHandler(OnProcessExit(target_action=spawner, on_exit=after))]


def generate_launch_description():
    return LaunchDescription([
        DeclareLaunchArgument("prefix", default_value="",
                              description="Put before every link and joint name"),
        DeclareLaunchArgument("rviz", default_value="true", description="Open RViz"),
        DeclareLaunchArgument("use_rviz", default_value=LaunchConfiguration("rviz"),
                              description="The same as rviz, the name MoveIt's own launch "
                                          "files use"),
        OpaqueFunction(function=nodes),
    ])
'''

EXECUTE_README = """
## Plan and move on mock hardware

This package was exported with `execution: mock`. `{control}` beside it runs the robot on
`mock_components/GenericSystem`, and every plan is timed with your acceleration limits. Put all
three packages into `src`, build up to `{package}`, then:

```bash
ros2 launch {package} execute.launch.py
```

Plan in RViz's MotionPlanning display and press *Execute*: MoveIt sends the trajectory to
{controllers}. `demo.launch.py` and `move_group.launch.py` stay planning only. Mock hardware
follows every command exactly; nothing here says that a real robot or its driver can.
"""

RVIZ = """Panels:
  - Class: rviz_common/Displays
    Name: Displays
Visualization Manager:
  Class: ""
  Displays:
    - Class: rviz_default_plugins/Grid
      Name: Grid
      Value: true
    - Class: moveit_rviz_plugin/MotionPlanning
      Name: MotionPlanning
      Move Group Namespace: ""
      Planning Request:
        Planning Group: arm
      Robot Description: robot_description
      Value: true
  Global Options:
    Fixed Frame: world
  Value: true
"""

README = """# {robot}: MoveIt 2 planning configuration

Written by the [Robot Description Setup Assistant][rdsa] for ROS 2 Jazzy, on top of the
description package `{description}`. {scope}

| | |
|---|---|
| Planning group | `arm`: chain `{base}` to `{flange}` ({joints} joints) |
| End effector | {gripper} |
| TCP | `{tcp}` (frame {tcp_frame}), fixed to the flange |
| Kinematics | `{solver}`: numeric, may miss solutions that exist |
| Planner | OMPL `{planner}` |
| Joint limits | positions and velocities from the URDF; {accelerations} |
| Collisions | {applied} pairs disabled (see the SRDF), {proposed} proposed for review |

`rdsa_moveit.json` records all of this with the source of each value.

## Build and run

Put this folder and `{description}` into the folder `src` of a workspace. Then:

```bash
colcon build --packages-up-to {package} --parallel-workers 1
source install/setup.bash
ros2 launch {package} demo.launch.py
```

`prefix:=left_` puts a prefix before every link and joint name, in the description and in the
SRDF alike. `ros2 launch {package} move_group.launch.py` starts move_group alone.

## Your changes

Add groups, states and collision exclusions to `config/user.srdf.xacro`: the SRDF includes it,
and RDSA never writes it again. The other files are written by RDSA. Before you accept a pair of
`config/collisions_proposed.yaml`, check that the two links can really never collide, or that
they always touch; then copy its line into `config/user.srdf.xacro`.

{execute}
[rdsa]: https://github.com/tinfoilmoon/robot-description-setup-assistant
"""


def proposed_yaml(setup: PlanningSetup) -> str:
    head = ("# Collision exclusions that RDSA proposes but has not applied: review each one.\n"
            "# Accept one by its key (accept_collision_exclusions of the export), or copy it\n"
            "# into config/user.srdf.xacro with $(arg prefix) before each name.\n")
    if not setup.proposed:
        return head + "proposed: []\n"
    return head + _yaml({"proposed": [
        {"key": p.key(), "link1": p.link1, "link2": p.link2, "reason": p.reason, "why": p.why}
        for p in sorted(setup.proposed, key=Exclusion.key)]})


def digest(text: str | bytes) -> str:
    data = text.encode("utf-8") if isinstance(text, str) else text
    return "sha256:" + hashlib.sha256(data).hexdigest()


def manifest(setup: PlanningSetup, generated: dict[str, str],
             execution: dict | None = None) -> str:
    return json.dumps({
        "schema": "rdsa.moveit-config", "version": 1, "ros_distro": DISTRO,
        "robot": setup.robot, "package": setup.package, "description": setup.description,
        "groups": {
            "arm": {"chain": {"base_link": setup.base_link, "tip_link": setup.tip_link},
                    "joints": setup.arm_joints},
            **({"gripper": {"links": setup.gripper_links, "joints": setup.gripper_joints,
                            "mimic": setup.mimic_joints,
                            "states": {**({"home": setup.gripper_home} if setup.gripper_home
                                          else {}), **setup.gripper_states}}}
               if setup.gripper_links else {}),
        },
        "end_effector": {"name": "gripper", "parent_link": setup.flange_link}
        if setup.gripper_links else None,
        "tcp": {"frame": setup.tcp_frame, "link": setup.tcp_link,
                "rigid_to": setup.flange_link},
        "prefix": "the launch argument prefix, before every link and joint name",
        "home": {name: {"value": value, "source": setup.home_source[name]}
                 for name, value in setup.home.items()},
        "kinematics": {"group": "arm", "solver": SOLVER, "kind": "numeric",
                       "claims": "may miss solutions that exist; not analytic"},
        "planning": {"pipeline": "ompl", "planner": PLANNER,
                     "velocity_scaling": VELOCITY_SCALING,
                     "acceleration_scaling": ACCELERATION_SCALING},
        "limits": setup.limits,
        "time_parameterization": "AddTimeOptimalParameterization, with the accelerations "
                                 "the user gave" if setup.timed else
                                 "NOT_RUN: no acceleration limits are known, so plans are "
                                 "collision-checked paths without timing",
        "collisions": {
            "applied": [{"link1": p.link1, "link2": p.link2, "reason": p.reason, "why": p.why}
                        for p in sorted(setup.applied, key=Exclusion.key)],
            "proposed": [{"key": p.key(), "reason": p.reason, "why": p.why}
                         for p in sorted(setup.proposed, key=Exclusion.key)],
        },
        "execution": {"mode": "mock", "control_package": execution["package"],
                      "controllers": execution["controllers"],
                      "launch": "launch/execute.launch.py"} if execution else
                     {"mode": "off"},
        "readiness": {
            "planning": "NOT_RUN until a verification at the level planning passes",
            "execution": "NOT_RUN until a verification at the level execution passes, on "
                         "mock hardware" if execution else
                         "NOT_RUN: no controllers and no execution interface",
            "hardware": "NOT_RUN: a plan is not evidence that a robot can follow it",
        },
        "warnings": [w.model_dump(mode="json", exclude_none=True) for w in setup.warnings],
        "user_files": [USER_SRDF],
        "generated": {path: digest(text) for path, text in sorted(generated.items())},
    }, indent=2) + "\n"


def files(setup: PlanningSetup, execution: dict | None = None) -> dict[str, str]:
    """Path in the package -> content. execution: {"package": the control package, "xacro":
    its description, "controllers": {name: joints}}, from rdsa.export.control; it needs a
    timed setup."""
    if execution and not setup.timed:
        raise ValueError("execution needs an acceleration limit on every planned joint")
    values = {"robot": setup.robot, "package": setup.package,
              "description": setup.description, "xacro": setup.xacro}
    # With execution, MoveIt loads the control xacro: the description with its ros2_control
    # tag, the same one that robot_state_publisher of the mock publishes.
    loaded = {**values, "description": execution["package"], "xacro": execution["xacro"]} \
        if execution else values
    generated = {
        "package.xml": PACKAGE_XML.format(
            **values, schema=SCHEMA,
            mode="Plans and executes on mock hardware." if execution else "Planning only.",
            control_depend=f"\n  <exec_depend>{execution['package']}</exec_depend>"
            if execution else ""),
        "CMakeLists.txt": CMAKE.format(**values, manifest=MANIFEST),
        f"config/{setup.robot}.srdf.xacro": srdf(setup),
        "config/kinematics.yaml": kinematics(setup),
        "config/joint_limits.yaml": joint_limits(setup),
        "config/ompl_planning.yaml": ompl(setup),
        "config/moveit_controllers.yaml": controllers_yaml(execution) if execution
        else CONTROLLERS,
        "config/collisions_proposed.yaml": proposed_yaml(setup),
        "config/moveit.rviz": RVIZ,
        "launch/moveit_common.py": COMMON.format(**loaded),
        "launch/move_group.launch.py": MOVE_GROUP.format(**values),
        "launch/demo.launch.py": DEMO.format(**values, home=repr(setup.home)),
        "README.md": README.format(
            **values, base=setup.base_link, flange=setup.flange_link,
            joints=len(setup.arm_joints), tcp=setup.tcp_link, tcp_frame=setup.tcp_frame,
            scope="**Execution on mock hardware** with `execute.launch.py` (below); "
                  "`demo.launch.py` and `move_group.launch.py` are planning only." if execution
                  else "**Planning only**: there are no controllers, and move_group starts "
                       "with trajectory execution switched off. A plan that succeeds here says "
                       "nothing about whether a real robot can follow it.",
            execute=EXECUTE_README.format(
                **values, control=execution["package"],
                controllers=" and ".join(f"`{n}`" for n in execution["controllers"]))
            if execution else "",
            solver=SOLVER, planner=PLANNER, applied=len(setup.applied),
            proposed=len(setup.proposed),
            accelerations="accelerations given by the user, so plans are timed"
            if setup.timed else "no accelerations are known, so plans are paths without "
                                "timing",
            gripper=f"`gripper` on `{setup.flange_link}`: {len(setup.gripper_links)} links, "
                    f"{len(setup.gripper_joints)} actuated joints" if setup.gripper_links
                    else "none"),
    }
    if execution:
        generated["launch/execute.launch.py"] = EXECUTE.format(**values,
                                                               control=execution["package"])
    return {**generated, USER_SRDF: USER, MANIFEST: manifest(setup, generated, execution)}


def stage_update(existing: Path, fresh: Path) -> dict[str, list[str]]:
    """Bring a new export (fresh) into a package a user may have edited (existing).

    A generated file that the user has not changed is replaced. One they changed stays, and the
    new one goes to .rdsa-staged/<path> beside it for them to compare. Their own files
    (config/user.srdf.xacro) are never touched. Returns what happened to each path.
    """
    old = json.loads((existing / MANIFEST).read_text(encoding="utf-8"))
    new = json.loads((fresh / MANIFEST).read_text(encoding="utf-8"))
    done: dict[str, list[str]] = {"replaced": [], "staged": [], "kept": [], "added": []}
    for path in sorted(new["generated"]):
        target, source = existing / path, fresh / path
        if not target.exists():
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source, target)
            done["added"].append(path)
        elif digest(target.read_bytes()) == old["generated"].get(path):
            shutil.copyfile(source, target)
            done["replaced"].append(path)
        elif digest(target.read_bytes()) == new["generated"][path] or \
                new["generated"][path] == old["generated"].get(path):
            done["kept"].append(path)  # the same as the new one, or theirs and not regenerated
        else:
            staged = existing / STAGED / path
            staged.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source, staged)
            done["staged"].append(path)
    for path in old.get("user_files", []):
        if not (existing / path).exists() and (fresh / path).exists():
            shutil.copyfile(fresh / path, existing / path)
            done["added"].append(path)
        else:
            done["kept"].append(path)
    # The manifest says what is now generated in place; a staged file keeps the old digest.
    merged = dict(new["generated"])
    for path in done["staged"]:
        merged[path] = old["generated"].get(path, merged[path])
    (existing / MANIFEST).write_text(json.dumps({**new, "generated": merged}, indent=2) + "\n",
                                     encoding="utf-8")
    return done


def check_static(package: Path, urdf: str) -> list[Diagnostic]:
    """What can be checked without ROS: every name of the SRDF is in the URDF, the chain is one
    path of moving joints, home is within limits, the YAML files parse, the digests hold."""
    import yaml

    problems: list[Diagnostic] = []
    data = json.loads((package / MANIFEST).read_text(encoding="utf-8"))
    for path, expected in data["generated"].items():
        file = package / path
        if not file.is_file():
            problems.append(_problem("PACKAGE_FILE_MISSING", f"{path} is missing",
                                     category="artifact", entity=path))
        elif digest(file.read_bytes()) != expected:
            problems.append(_problem("PACKAGE_FILE_CHANGED", f"{path} is not as written",
                                     category="artifact", entity=path, severity="warning",
                                     expected=expected, observed=digest(file.read_bytes())))
    for path in package.rglob("*.yaml"):
        try:
            yaml.safe_load(path.read_text(encoding="utf-8"))
        except yaml.YAMLError as error:
            problems.append(_problem("PACKAGE_YAML_INVALID", f"{path.name}: {error}",
                                     category="artifact", entity=path.name))
    robot = ET.fromstring(urdf)
    links = {link.get("name") for link in robot.iter("link")}
    joints = {joint.get("name"): joint for joint in robot.iter("joint")}
    text = (package / "config" / f"{data['robot']}.srdf.xacro").read_text(encoding="utf-8")
    semantic = ET.fromstring(text.replace(P, ""))
    for element in semantic.iter():
        for key in ("base_link", "tip_link", "link1", "link2", "parent_link"):
            name = element.get(key)
            if name is not None and name not in links:
                problems.append(_problem("PLANNING_LINK_UNKNOWN", f"the SRDF names {name}, "
                                         "which is not a link of the URDF",
                                         category="artifact", entity=name))
        if element.tag in ("link",) and element.get("name") not in links:
            problems.append(_problem("PLANNING_LINK_UNKNOWN", f"the SRDF names "
                                     f"{element.get('name')}, which is not a link of the URDF",
                                     category="artifact", entity=element.get("name")))
    for state in semantic.iter("group_state"):
        for joint in state.iter("joint"):
            name, value = joint.get("name"), float(joint.get("value", "nan"))
            found = joints.get(name)
            if found is None:
                problems.append(_problem("PLANNING_JOINT_UNKNOWN", f"home names {name}, which "
                                         "is not a joint of the URDF", category="artifact",
                                         entity=name))
                continue
            limit = found.find("limit")
            if found.get("type") != "continuous" and limit is not None and not (
                    float(limit.get("lower", 0)) <= value <= float(limit.get("upper", 0))):
                problems.append(_problem("PLANNING_HOME_OUT_OF_LIMITS", f"home of {name} is "
                                         "outside its limits", category="artifact",
                                         entity=name, observed=value,
                                         expected=[float(limit.get("lower", 0)),
                                                   float(limit.get("upper", 0))]))
            if not math.isfinite(value):
                problems.append(_problem("PLANNING_HOME_OUT_OF_LIMITS", f"home of {name} is "
                                         "not a number", category="artifact", entity=name))
    chain = semantic.find("group[@name='arm']/chain")
    if chain is None:
        problems.append(_problem("PLANNING_CHAIN_EMPTY", "the SRDF has no arm chain",
                                 category="artifact"))
    else:
        by_child = {j.find("child").get("link"): j for j in joints.values()  # type: ignore
                    if j.find("child") is not None}
        link, seen = chain.get("tip_link"), 0
        while link != chain.get("base_link"):
            below = by_child.get(link)
            if below is None:
                problems.append(_problem("PLANNING_CHAIN_BROKEN", f"{chain.get('base_link')} "
                                         f"is not below {chain.get('tip_link')}",
                                         category="artifact"))
                break
            seen += below.get("type") in MOVING and below.find("mimic") is None
            link = below.find("parent").get("link")  # type: ignore[union-attr]
        if seen != len(data["groups"]["arm"]["joints"]):
            problems.append(_problem("PLANNING_CHAIN_BROKEN", "the chain does not hold the "
                                     "joints of the manifest", category="artifact",
                                     expected=len(data["groups"]["arm"]["joints"]),
                                     observed=seen))
    return problems
