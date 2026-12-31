"""A pick-and-place task, and the catalog screen it implies (#326).

The task names its frames, so that a surface height is never taken for a tool point:

- ``world``: the cell, z up. Every pose of the task is in it.
- ``base``: the mount frame of an arm, where it sits on its pedestal. Each candidate base pose
  is the pose of that frame in world, the pedestal and any spacer included.
- ``flange``: the arm's tool flange, z out of the flange.
- ``tcp``: the tool point. ``tool.tcp`` is its pose in the flange frame: the complete tool
  transform, adapters included.
- ``workpiece``: a frame on the workpiece. ``workpiece.grasp`` is the pose of the TCP in it
  while the gripper holds the workpiece.

A waypoint gives either the TCP or the workpiece frame in world. A surface (a conveyor at
850 mm, a pallet) is context with its own height; it is not a target and is never turned into
one.

Lengths are in the task's unit (m or mm) and angles in its unit (rad or deg); masses are kg.
``normalize`` writes the task in metres and radians, so the same task in mm and m gives the same
transforms and the same digest. Rotations are fixed-axis roll, pitch and yaw, as in URDF.

The screen reuses the payload rules of #242 for every arm and checks the gripper once, on its
own. Nominal reach is a screen and nothing more: a pass means "worth a pose study", never
"reachable". Moments at the flange, the wrist load and the poses themselves are not decided
here; they are listed as what remains, so an unknown is never read as zero or as a pass.
"""
from __future__ import annotations

import hashlib
import json
import math
from collections.abc import Sequence
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from rdsa.contracts.diagnostics import Check, CheckStatus, Diagnostic
from rdsa.rules import payload

SCHEMA = "rdsa.pick-place-task"
VERSION = "1.0"
SCREEN_SCHEMA = "rdsa.pick-place-screen"
SCREEN_VERSION = "1.0"
ID = r"^[A-Za-z][A-Za-z0-9_.-]*$"
EPSILON_M = 1e-9  # equal to the nominal reach passes; a nanometre over does not
Vector3 = tuple[float, float, float]
# x, y, z, then the rotation matrix by rows, as rdsa.contracts.model.Frame.pose_at_zero
Pose12 = tuple[float, ...]

RULES = {
    "payload": "rdsa.rules.payload (#242)",
    "gripper": "rdsa.rules.payload gripper_payload (#242)",
    "filter": "rdsa.applications.pick_place filter (#326)",
    "reach": "rdsa.applications.pick_place nominal reach screen 1 (#326)",
    "wrist": "rdsa.applications.pick_place wrist load 1 (#326)",
}
REMAINING = (
    "a pose study of every waypoint with the complete tool transform (#327)",
    "moments and inertia at the flange against the manufacturer's wrist load diagram",
    "the gripper's grip on the workpiece: force, friction, centre of mass",
    "collisions with the pedestal, the conveyor, the pallet and the stack",
    "cycle time, speed and acceleration",
    "the manufacturer's review and commissioning; this screen is advisory",
)


class Task(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False,
                              populate_by_name=True)


class Units(Task):
    length: Literal["m", "mm"] = "m"
    angle: Literal["rad", "deg"] = "rad"


class Pose(Task):
    xyz: Vector3
    rpy: Vector3 | None = Field(default=None, description="None: the orientation is not given")


class Tolerance(Task):
    position: float | None = Field(default=None, ge=0, description="Length unit of the task")
    orientation: float | None = Field(default=None, ge=0, description="Angle unit of the task")


class BaseCandidate(Task):
    id: str = Field(pattern=ID)
    pose: Pose = Field(description="Of the arm's mount frame in world, pedestal included")
    note: str = ""

    @model_validator(mode="after")
    def _oriented(self) -> BaseCandidate:
        if self.pose.rpy is None:  # a tilted base changes every distance: never assumed level
            raise ValueError(f"base {self.id}: give pose.rpy, such as [0, 0, 0] for an "
                             "upright base")
        return self


class Tool(Task):
    gripper: str | None = Field(default=None, description="Catalog id of the gripper, if any")
    mass_kg: float | None = Field(default=None, ge=0, description="None: the catalog's, or "
                                  "unknown")
    rated_payload_kg: float | None = Field(default=None, ge=0, description="Of the gripper. "
                                           "None: the catalog's, or unknown")
    tcp: Pose | None = Field(default=None, description="Of the TCP in the flange frame, "
                             "adapters included. None: not known")


class Adapter(Task):
    id: str = Field(pattern=ID)
    mass_kg: float | None = Field(default=None, ge=0, description="None: not known")


class Workpiece(Task):
    mass_kg: float | None = Field(default=None, ge=0, description="None: not known")
    grasp: Pose | None = Field(default=None, description="Of the TCP in the workpiece frame "
                               "while held. None: not known")
    size: Vector3 | None = Field(default=None, description="Length, width, height; context")


class Surface(Task):
    id: str = Field(pattern=ID)
    top_z: float = Field(description="Height of the top in world; context, not a target")
    note: str = ""


class Waypoint(Task):
    id: str = Field(pattern=ID)
    kind: Literal["approach", "pick", "retreat", "place"]
    frame: Literal["tcp", "workpiece"] = Field(description="Which frame pose places in world")
    pose: Pose
    tolerance: Tolerance | None = None
    surface: str | None = Field(default=None, description="Surface it is on or above")
    stack_level: int | None = Field(default=None, ge=0)


class ArmConstraints(Task):
    axes: int | None = Field(default=None, ge=1, le=12)
    collaborative: bool | None = Field(default=None, description="true: only collaborative")
    brands: tuple[str, ...] = Field(default=(), description="Empty: any brand")


class PickPlaceTask(Task):
    schema_: Literal["rdsa.pick-place-task"] = Field(default="rdsa.pick-place-task", alias="schema")
    version: str = Field(default=VERSION, pattern=r"^1\.\d+$")
    id: str | None = Field(default=None, pattern=ID)
    units: Units = Units()
    workpiece: Workpiece = Workpiece()
    tool: Tool = Tool()
    adapters: tuple[Adapter, ...] = Field(default=(), description="Between flange and tool")
    bases: tuple[BaseCandidate, ...] = Field(default=(), description="Alternatives")
    surfaces: tuple[Surface, ...] = ()
    waypoints: tuple[Waypoint, ...] = ()
    arm: ArmConstraints = ArmConstraints()
    notes: str = ""

    @model_validator(mode="after")
    def _unique(self) -> PickPlaceTask:
        for name in ("adapters", "bases", "surfaces", "waypoints"):
            ids = [item.id for item in getattr(self, name)]
            twice = sorted({i for i in ids if ids.count(i) > 1})
            if twice:
                raise ValueError(f"{name}: the ids {', '.join(twice)} are used twice")
        names = {s.id for s in self.surfaces}
        for waypoint in self.waypoints:
            if waypoint.surface is not None and waypoint.surface not in names:
                raise ValueError(f"waypoint {waypoint.id} names the surface {waypoint.surface}, "
                                 "which the task does not define")
        return self

    def dump(self) -> dict[str, Any]:
        return self.model_dump(mode="json", by_alias=True, exclude_none=True)


# Normalizing ------------------------------------------------------------------------------

Matrix = tuple[Vector3, Vector3, Vector3]


def _rpy(roll: float, pitch: float, yaw: float) -> Matrix:
    cr, sr, cp, sp = math.cos(roll), math.sin(roll), math.cos(pitch), math.sin(pitch)
    cy, sy = math.cos(yaw), math.sin(yaw)
    return ((cy * cp, cy * sp * sr - sy * cr, cy * sp * cr + sy * sr),
            (sy * cp, sy * sp * sr + cy * cr, sy * sp * cr - cy * sr),
            (-sp, cp * sr, cp * cr))


def _pose12(xyz: Vector3, r: Matrix) -> Pose12:
    return (*xyz, *r[0], *r[1], *r[2])


def _split(p: Pose12) -> tuple[Vector3, Matrix]:
    return ((p[0], p[1], p[2]), ((p[3], p[4], p[5]), (p[6], p[7], p[8]), (p[9], p[10], p[11])))


def compose(a: Pose12, b: Pose12) -> Pose12:
    """a then b: b expressed in a's frame, as a pose in a's parent."""
    (ta, ra), (tb, rb) = _split(a), _split(b)
    r = tuple(tuple(sum(ra[i][k] * rb[k][j] for k in range(3)) for j in range(3))
              for i in range(3))
    t = tuple(ta[i] + sum(ra[i][k] * tb[k] for k in range(3)) for i in range(3))
    return _pose12(t, r)  # type: ignore[arg-type]


def inverse(a: Pose12) -> Pose12:
    t, r = _split(a)
    rt = tuple(tuple(r[j][i] for j in range(3)) for i in range(3))
    return _pose12(tuple(-sum(rt[i][k] * t[k] for k in range(3)) for i in range(3)),  # type: ignore[arg-type]
                   rt)  # type: ignore[arg-type]


class Normalized(Task):
    """The task in metres and radians, with every TCP and flange target that the given
    transforms determine. None where an input is missing; ``missing`` says which."""

    schema_: Literal["rdsa.pick-place-task.normalized"] = Field(
        default="rdsa.pick-place-task.normalized", alias="schema")
    version: str = VERSION
    task: dict[str, Any] = Field(description="The task with units m and rad")
    tcp_in_world: dict[str, Pose12 | None] = Field(description="By waypoint")
    flange_in_world: dict[str, Pose12 | None] = Field(description="By waypoint")
    missing: dict[str, tuple[str, ...]] = Field(
        description="By waypoint: the task fields its flange target needs and lacks")
    sha256: str = Field(description="Of task, tcp_in_world and flange_in_world")


def _length(value: float, unit: str) -> float:
    return value / 1000 if unit == "mm" else value  # correctly rounded: 850 / 1000 == 0.85


def _angle(value: float, unit: str) -> float:
    return math.radians(value) if unit == "deg" else value


def _si_pose(pose: Pose, units: Units) -> Pose:
    xyz = tuple(_length(v, units.length) for v in pose.xyz)
    rpy = None if pose.rpy is None else tuple(_angle(v, units.angle) for v in pose.rpy)
    return Pose(xyz=xyz, rpy=rpy)  # type: ignore[arg-type]


def to_si(task: PickPlaceTask) -> PickPlaceTask:
    """The same task in metres and radians."""
    u = task.units

    def tol(t: Tolerance | None) -> Tolerance | None:
        if t is None:
            return None
        return Tolerance(position=None if t.position is None else _length(t.position, u.length),
                         orientation=None if t.orientation is None
                         else _angle(t.orientation, u.angle))

    return task.model_copy(update={
        "units": Units(),
        "workpiece": task.workpiece.model_copy(update={
            "grasp": task.workpiece.grasp and _si_pose(task.workpiece.grasp, u),
            "size": task.workpiece.size and tuple(_length(v, u.length)
                                                  for v in task.workpiece.size)}),
        "tool": task.tool.model_copy(update={"tcp": task.tool.tcp and _si_pose(task.tool.tcp,
                                                                                u)}),
        "bases": tuple(b.model_copy(update={"pose": _si_pose(b.pose, u)}) for b in task.bases),
        "surfaces": tuple(s.model_copy(update={"top_z": _length(s.top_z, u.length)})
                          for s in task.surfaces),
        "waypoints": tuple(w.model_copy(update={"pose": _si_pose(w.pose, u),
                                                "tolerance": tol(w.tolerance)})
                           for w in task.waypoints),
    })


def _full(pose: Pose) -> Pose12 | None:
    return None if pose.rpy is None else _pose12(pose.xyz, _rpy(*pose.rpy))


def normalize(task: PickPlaceTask) -> Normalized:
    si = to_si(task)
    tool = si.tool.tcp and _full(si.tool.tcp)
    grasp = si.workpiece.grasp and _full(si.workpiece.grasp)
    tcp: dict[str, Pose12 | None] = {}
    flange: dict[str, Pose12 | None] = {}
    missing: dict[str, tuple[str, ...]] = {}
    for i, w in enumerate(si.waypoints):
        lacks: list[str] = []
        at = _full(w.pose)
        if at is None:
            lacks.append(f"waypoints[{i}].pose.rpy")
        if w.frame == "workpiece" and grasp is None:
            lacks.append("workpiece.grasp" if si.workpiece.grasp is None
                         else "workpiece.grasp.rpy")
        tcp[w.id] = None if lacks else (at if w.frame == "tcp" else compose(at, grasp))  # type: ignore[arg-type]
        if tool is None:
            lacks.append("tool.tcp" if si.tool.tcp is None else "tool.tcp.rpy")
        flange[w.id] = None if lacks else compose(tcp[w.id], inverse(tool))  # type: ignore[arg-type]
        missing[w.id] = tuple(lacks)
    body = si.dump()
    body.pop("units")
    digest = hashlib.sha256(json.dumps([body, tcp, flange], sort_keys=True,
                                       separators=(",", ":")).encode()).hexdigest()
    return Normalized(task=body, tcp_in_world=tcp, flange_in_world=flange, missing=missing,
                      sha256="sha256:" + digest)


# Screening --------------------------------------------------------------------------------

class TraceRow(Task):
    """One constraint applied to one candidate: what was compared, by which rule."""

    check: str
    rule: str
    status: CheckStatus
    observed: Any = None
    required: Any = None
    unit: str | None = None
    source: str = Field(description="Catalog field and package, or the task field")


class BaseResult(Task):
    base: str
    status: CheckStatus
    worst_waypoint: str | None = None
    radial_m: float | None = Field(default=None, description="Of the flange from the base "
                                   "z axis at the worst waypoint; a lower bound if "
                                   "the orientation is not known")
    nominal_reach_m: float | None = None
    unknown: tuple[str, ...] = Field(default=(), description="Waypoints it could not screen")


class Candidate(Task):
    id: str
    name: str
    brand: str
    package: str
    status: Literal["candidate", "incomplete", "excluded"] = Field(
        description="candidate: no screen failed and every required one passed; worth a pose "
        "study, not a selection. incomplete: no screen failed, some could not be decided. "
        "excluded: a screen failed")
    rated_payload_kg: float | None
    reach_mm: float | None
    checks: tuple[Check, ...]
    bases: tuple[BaseResult, ...] = ()
    trace: tuple[TraceRow, ...]
    unknowns: tuple[str, ...] = Field(description="What it could not be screened for")


class Clarification(Task):
    field: str = Field(description="Path in the task, such as tool.tcp")
    question: str
    unit: str | None = None
    needed_for: str
    blocks: tuple[str, ...] = Field(default=(), description="Candidates it leaves incomplete")


class Screen(Task):
    schema_: Literal["rdsa.pick-place-screen"] = Field(default="rdsa.pick-place-screen",
                                                       alias="schema")
    version: str = SCREEN_VERSION
    task_sha256: str
    catalog_revision: str
    rules: dict[str, str]
    carried_lower_bound_kg: float = Field(description="Known masses the arm carries, added up")
    missing_terms: tuple[str, ...]
    gripper: Check
    candidates: tuple[Candidate, ...] = Field(description="Status candidate, then incomplete")
    excluded: tuple[Candidate, ...]
    question: Clarification | None = Field(description="The one field worth asking for next")
    clarifications: tuple[Clarification, ...]
    diagnostics: tuple[Diagnostic, ...] = ()
    remaining: tuple[str, ...] = Field(description="What this screen does not decide")
    normalized: Normalized


def _known(value: float) -> float | None:
    return value or None  # the catalog writes zero for "not known"


def _tool_terms(task: PickPlaceTask, parts: dict[str, Any]) -> tuple[
        str | None, float | None, float | None, list[TraceRow], list[Diagnostic]]:
    """The gripper's id, mass and rating, from the task first and then the catalog."""
    rows: list[TraceRow] = []
    notes: list[Diagnostic] = []
    tool = task.tool
    part = parts.get(tool.gripper or "")
    if tool.gripper and part is None:
        notes.append(Diagnostic(
            code="TASK_GRIPPER_NOT_IN_CATALOG", severity="warning", entity=tool.gripper,
            path="tool.gripper", message=f"{tool.gripper} is not in this catalog, so only the "
            "task's own values for it are used", next_action="Give tool.mass_kg and "
            "tool.rated_payload_kg from its data sheet, or search the catalog for its id."))
    elif part is not None and part.type != "end_effector":
        notes.append(Diagnostic(
            code="TASK_GRIPPER_NOT_A_GRIPPER", entity=tool.gripper, path="tool.gripper",
            message=f"{tool.gripper} is a {part.type}, not a gripper or tool",
            next_action="Name an end_effector of the catalog."))
        part = None
    mass, rating = tool.mass_kg, tool.rated_payload_kg
    for name, value, read in (("tool mass", mass, "weight_kg"),
                              ("gripper rated payload", rating, "payload_kg")):
        if value is not None:
            rows.append(TraceRow(check="tool", rule=RULES["payload"], status="pass",
                                 observed=value, unit="kg", source=f"task: {name}"))
        elif part is not None and _known(getattr(part.specifications, read)):
            rows.append(TraceRow(check="tool", rule=RULES["payload"], status="pass",
                                 observed=getattr(part.specifications, read), unit="kg",
                                 source=f"catalog.yaml of {part.package}: {part.id}.{read}"))
    if mass is None and part is not None:
        mass = _known(part.specifications.weight_kg)
    if rating is None and part is not None:
        rating = _known(part.specifications.payload_kg)
    label = tool.gripper or ("the tool" if tool.mass_kg is not None or tool.tcp else None)
    return label, mass, rating, rows, notes


def _filters(task: PickPlaceTask, part: Any) -> list[tuple[Check, TraceRow]]:
    s, source = part.specifications, f"catalog.yaml of {part.package}"
    out = []
    want = task.arm
    if want.axes is not None:
        status: CheckStatus = "unknown" if not s.axes else "pass" if s.axes == want.axes \
            else "fail"
        out.append((Check(id="filter:axes", status=status, summary=(
            f"{s.axes or 'unknown'} axes, the task asks for {want.axes}"), diagnostics=(
                Diagnostic(code="TASK_ARM_AXES", entity=part.id, role="arm", path="arm.axes",
                           message=f"{part.id} has {s.axes} axes, not {want.axes}",
                           observed=s.axes, expected=want.axes),) if status == "fail" else ()),
                    TraceRow(check="filter:axes", rule=RULES["filter"], status=status,
                             observed=s.axes or None, required=want.axes,
                             source=f"{source}: {part.id}.axes")))
    if want.collaborative:
        status = "pass" if s.collaborative else "fail"
        out.append((Check(id="filter:collaborative", status=status, summary=(
            "collaborative" if s.collaborative else "not listed as collaborative"),
            diagnostics=(Diagnostic(code="TASK_ARM_NOT_COLLABORATIVE", entity=part.id,
                                    role="arm", path="arm.collaborative", message=(
                                        f"{part.id} is not listed as collaborative")),)
            if status == "fail" else ()),
            TraceRow(check="filter:collaborative", rule=RULES["filter"], status=status,
                     observed=s.collaborative, required=True,
                     source=f"{source}: {part.id}.collaborative")))
    if want.brands:
        status = "pass" if part.brand in want.brands else "fail"
        out.append((Check(id="filter:brand", status=status, summary=f"brand {part.brand}",
                          diagnostics=(Diagnostic(code="TASK_ARM_BRAND", entity=part.id,
                                                  role="arm", path="arm.brands", message=(
                                                      f"{part.id} is a {part.brand}, not one "
                                                      f"of {', '.join(want.brands)}")),)
                          if status == "fail" else ()),
                    TraceRow(check="filter:brand", rule=RULES["filter"], status=status,
                             observed=part.brand, required=list(want.brands),
                             source=f"{source}: {part.id}.brand")))
    return out


def _reach(task: PickPlaceTask, norm: Normalized, part: Any
           ) -> tuple[Check, tuple[BaseResult, ...], list[TraceRow]]:
    """Each base pose is an alternative: the arm fails the screen only if every one fails."""
    reach = _known(part.specifications.reach_mm)
    source = f"catalog.yaml of {part.package}: {part.id}.reach_mm"
    if not task.waypoints:
        return (Check(id="reach_screen", status="not_run", summary="the task has no waypoints",
                      diagnostics=(Diagnostic(
                          code="TASK_WAYPOINTS_MISSING", severity="warning", path="waypoints",
                          entity=part.id, message="no waypoints, so reach is not screened",
                          next_action="Add the approach, pick, retreat and place poses."),)),
                (), [])
    if not task.bases:
        return (Check(id="reach_screen", status="not_run", summary="no base pose is given",
                      diagnostics=(Diagnostic(
                          code="TASK_BASE_MISSING", severity="warning", path="bases",
                          entity=part.id, message="no candidate base pose, so reach is not "
                          "screened", next_action="Give at least one base pose in world."),)),
                (), [])
    if reach is None:
        return (Check(id="reach_screen", status="unknown", summary="the reach is not known",
                      diagnostics=(Diagnostic(
                          code="TASK_ARM_REACH_UNKNOWN", severity="warning", entity=part.id,
                          role="arm", message=f"{part.id} has no reach in the catalog",
                          next_action="Give its reach from the data sheet."),)),
                (), [TraceRow(check="reach_screen", rule=RULES["reach"], status="unknown",
                              source=source)])
    nominal = reach / 1000
    si = to_si(task)
    tool = si.tool.tcp
    offset = None if tool is None else math.sqrt(sum(v * v for v in tool.xyz))
    results: list[BaseResult] = []
    rows: list[TraceRow] = []
    for b in si.bases:
        base = _full(b.pose)
        to_base = inverse(base)  # type: ignore[arg-type]
        worst: tuple[float, str] | None = None
        failed: tuple[float, str] | None = None
        unknown: list[str] = []
        for w in si.waypoints:
            flange = norm.flange_in_world[w.id]
            tcp = norm.tcp_in_world[w.id]
            if flange is not None:
                p = compose(to_base, flange)
                radial, exact = math.hypot(p[0], p[1]), True
            elif offset is not None and (tcp is not None or w.frame == "tcp"):
                # The orientation is not known: the flange is within the tool's length of the
                # TCP, so the TCP's distance less that length is a lower bound.
                point = tcp if tcp is not None else _pose12(w.pose.xyz, _rpy(0.0, 0.0, 0.0))
                p = compose(to_base, point)
                radial, exact = max(0.0, math.hypot(p[0], p[1]) - offset), False
            else:
                unknown.append(w.id)
                continue
            if radial > nominal + EPSILON_M:
                if failed is None or radial > failed[0]:
                    failed = (radial, w.id)
            elif exact:
                if worst is None or radial > worst[0]:
                    worst = (radial, w.id)
            else:
                unknown.append(w.id)
        if failed:
            status: CheckStatus = "fail"
            at = failed
        elif unknown:
            status, at = "unknown", worst  # type: ignore[assignment]
        else:
            status, at = "pass", worst  # type: ignore[assignment]
        results.append(BaseResult(base=b.id, status=status, worst_waypoint=at and at[1],
                                  radial_m=at and at[0], nominal_reach_m=nominal,
                                  unknown=tuple(unknown)))
        rows.append(TraceRow(check=f"reach_screen:{b.id}", rule=RULES["reach"], status=status,
                             observed=at and round(at[0], 9), required=f"<= {nominal:g}",
                             unit="m", source=source))
    statuses = [r.status for r in results]
    best = "pass" if "pass" in statuses else "unknown" if "unknown" in statuses else "fail"
    diagnostics: list[Diagnostic] = []
    if best == "fail":
        for r in results:
            diagnostics.append(Diagnostic(
                code="TASK_REACH_EXCEEDED", entity=part.id, role="arm", path=f"bases[{r.base}]",
                message=f"from base {r.base}, the flange at {r.worst_waypoint} is "
                        f"{r.radial_m:.3f} m from the base axis, beyond the nominal reach of "
                        f"{nominal:g} m", observed=round(r.radial_m or 0, 9),
                expected=f"<= {nominal:g}", unit="m", evidence=source,
                next_action="Move the base closer, or choose an arm with a longer reach."))
    elif best == "unknown":
        lacking = sorted({f for r in results for w in r.unknown for f in norm.missing[w]})
        diagnostics.append(Diagnostic(
            code="TASK_POSE_INPUT_MISSING", severity="warning", entity=part.id, role="arm",
            message="the flange targets are not determined, so reach is screened only where a "
                    "bound decides it", observed=", ".join(lacking) or None,
            next_action="Give " + (", ".join(lacking) or "the missing poses") + "."))
    summary = {"pass": f"every waypoint within the nominal {nominal:g} m from a base; a screen, "
                       "not reachability",
               "fail": f"beyond the nominal {nominal:g} m from every base",
               "unknown": "not decided without the complete tool and target poses"}[best]
    return (Check(id="reach_screen", status=best, summary=summary,  # type: ignore[arg-type]
                  diagnostics=tuple(diagnostics)), tuple(results), rows)


WRIST = Check(id="wrist_load", status="unknown", required=False, summary=(
    "moments at the flange are not checked: the catalog has no wrist load diagram"),
    diagnostics=(Diagnostic(
        code="TASK_WRIST_LOAD_UNKNOWN", severity="info", role="arm",
        message="the rated payload holds at the flange for a stated centre of mass; the "
                "load's offset and inertia are not compared with it here",
        next_action="Compare the tool and workpiece centre of mass and inertia with the "
                    "manufacturer's wrist load diagram."),))
POSE = Check(id="pose_study", status="not_run", required=False, summary=(
    "inverse kinematics, joint limits and collisions are not run by this screen (#327)"))

QUESTIONS: dict[str, tuple[str, str | None, str]] = {
    # field: question, unit, needed for. In the order asked when nothing else decides.
    "workpiece.mass_kg": ("What is the mass of the workpiece?", "kg", "every payload check"),
    "tool.mass_kg": ("What is the mass of the tool, as mounted?", "kg", "the arm payload check"),
    "tool.tcp": ("Where is the TCP in the flange frame, adapters included: x, y, z and roll, "
                 "pitch, yaw?", "length, angle", "the flange targets, the reach screen and "
                 "pose analysis"),
    "workpiece.grasp": ("Where is the TCP in the workpiece frame while it is held: x, y, z and "
                        "roll, pitch, yaw?", "length, angle", "the TCP targets of workpiece "
                        "waypoints and pose analysis"),
    "bases": ("Where can the arm's base be, in world: x, y, z and yaw?", "length, angle",
              "the reach screen and pose analysis"),
    "waypoints": ("Which poses must the TCP take: approach, pick, retreat and place?",
                  "length, angle", "the reach screen and pose analysis"),
}


def _questions(task: PickPlaceTask, norm: Normalized, candidates: list[Candidate],
               missing_terms: Sequence[str], gripper: str | None) -> list[Clarification]:
    blocks: dict[str, set[str]] = {}

    def need(field: str, who: str | None = None) -> None:
        blocks.setdefault(field, set())
        if who:
            blocks[field].add(who)

    for c in candidates:
        for check in c.checks:
            if check.status not in ("unknown", "not_run") or not check.required:
                continue
            if check.id == "arm_payload":
                for term in missing_terms:
                    need(_term_field(task, term, gripper), c.id)
            if check.id == "reach_screen":
                if not task.waypoints:
                    need("waypoints", c.id)
                elif not task.bases:
                    need("bases", c.id)
                for r in c.bases:
                    for w in r.unknown:
                        for f in norm.missing[w]:
                            need(f, c.id)
    # Asked even when no candidate waits for it: pose analysis needs every one.
    for waypoint in task.waypoints:
        for f in norm.missing[waypoint.id]:
            need(f)
    if task.workpiece.mass_kg is None:
        need("workpiece.mass_kg")
    order = list(QUESTIONS)

    def rank(field: str) -> tuple[int, int, str]:
        """Most candidates decided first; then masses, tool, grasp, bases, waypoints."""
        root = field[: -len(".rpy")] if field.endswith(".rpy") else field
        root = "tool.mass_kg" if root.startswith("adapters[") else \
            "waypoints" if root.startswith("waypoints[") else root
        return (-len(blocks[field]), order.index(root) if root in order else len(order), field)

    out = []
    for field in sorted(blocks, key=rank):
        out.append(_clarification(task, field, tuple(sorted(blocks[field]))))
    return out


def _term_field(task: PickPlaceTask, term: str, gripper: str | None) -> str:
    if term == "mass of the workpiece":
        return "workpiece.mass_kg"
    for i, adapter in enumerate(task.adapters):
        if term == f"mass of {adapter.id}":
            return f"adapters[{i}].mass_kg"
    return "tool.mass_kg"


def _clarification(task: PickPlaceTask, field: str, blocks: tuple[str, ...]) -> Clarification:
    units = f"{task.units.length} and {task.units.angle}"
    if field in QUESTIONS:
        q, unit, why = QUESTIONS[field]
        return Clarification(field=field, question=q, unit=unit.replace("length, angle", units)
                             if unit else None, needed_for=why, blocks=blocks)
    if field.startswith("adapters["):
        index = int(field.split("[")[1].split("]")[0])
        return Clarification(field=field, question=(
            f"What is the mass of the adapter {task.adapters[index].id}?"), unit="kg",
            needed_for="the arm payload check: it is carried by the arm", blocks=blocks)
    if field.endswith(".rpy") and field.startswith("waypoints["):
        index = int(field.split("[")[1].split("]")[0])
        w = task.waypoints[index]
        return Clarification(field=field, question=(
            f"Which orientation must the {w.frame} have at {w.id} ({w.kind}): roll, pitch, "
            "yaw, and how far may it differ?"), unit=task.units.angle,
            needed_for="the flange target of this waypoint and pose analysis", blocks=blocks)
    if field.endswith(".rpy"):
        base = _clarification(task, field[: -len(".rpy")], blocks)
        return base.model_copy(update={"field": field, "question": base.question.replace(
            "x, y, z and roll, pitch, yaw", "roll, pitch and yaw"), "unit": task.units.angle})
    return Clarification(field=field, question=f"What is {field}?", needed_for="the screen",
                         blocks=blocks)


def screen(task: PickPlaceTask, parts: Sequence[Any], catalog_revision: str) -> Screen:
    """Every arm of the catalog against the task: candidates, exclusions and their reasons."""
    by_id = {p.id: p for p in parts}
    norm = normalize(task)
    gripper, mass, rating, tool_rows, notes = _tool_terms(task, by_id)
    adapters = tuple(payload.Adapter(id=a.id, mass_kg=a.mass_kg) for a in task.adapters)
    if gripper is None and (task.adapters or task.workpiece.mass_kg is not None):
        notes.append(Diagnostic(
            code="TASK_TOOL_MISSING", severity="warning", path="tool",
            message="the task names no tool, so its mass is a missing term",
            next_action="Give tool.gripper, or tool.mass_kg for a tool not in the catalog."))
    tool_name = gripper or "the tool"
    held = payload.check(payload.Terms(
        gripper=tool_name, gripper_rated_payload_kg=rating, tool_mass_kg=mass,
        adapters=adapters, workpiece_mass_kg=task.workpiece.mass_kg))
    grip = next(c for c in held.checks if c.id == "gripper_payload")
    for i, w in enumerate(task.waypoints):
        surface = next((s for s in task.surfaces if s.id == w.surface), None)
        if surface and w.frame == "workpiece" and w.pose.xyz[2] < surface.top_z:
            notes.append(Diagnostic(
                code="TASK_POSE_BELOW_SURFACE", severity="warning",
                path=f"waypoints[{i}].pose.xyz", entity=w.id,
                message=f"the workpiece frame at {w.id} is below the top of {surface.id}",
                observed=w.pose.xyz[2], expected=f">= {surface.top_z:g}",
                unit=task.units.length, next_action="Check the waypoint height; a surface "
                "height is not a target."))

    found: list[Candidate] = []
    for part in parts:
        if part.type != "arm":
            continue
        checks: list[Check] = []
        rows: list[TraceRow] = list(tool_rows)
        for check, row in _filters(task, part):
            checks.append(check)
            rows.append(row)
        arm_rating = _known(part.specifications.payload_kg)
        result = payload.check(payload.Terms(
            arm=part.id, arm_rated_payload_kg=arm_rating, gripper=tool_name, tool_mass_kg=mass,
            adapters=adapters, workpiece_mass_kg=task.workpiece.mass_kg))
        arm_check = next(c for c in result.checks if c.id == "arm_payload")
        checks.append(arm_check)
        rows.append(TraceRow(check="arm_payload", rule=RULES["payload"],
                             status=arm_check.status, observed=result.carried_lower_bound_kg,
                             required=f"<= {arm_rating:g}" if arm_rating else None, unit="kg",
                             source=f"catalog.yaml of {part.package}: {part.id}.payload_kg"))
        reach_check, bases, reach_rows = _reach(task, norm, part)
        checks.append(reach_check)
        rows += reach_rows
        checks += [WRIST.model_copy(update={"diagnostics": tuple(
            d.model_copy(update={"entity": part.id}) for d in WRIST.diagnostics)}), POSE]
        rows.append(TraceRow(check="wrist_load", rule=RULES["wrist"], status="unknown",
                             source="not in the catalog"))
        required = [c for c in checks if c.required]
        status: Literal["candidate", "incomplete", "excluded"] = \
            "excluded" if any(c.status == "fail" for c in checks) else \
            "incomplete" if any(c.status != "pass" for c in required) else "candidate"
        unknowns = tuple(f"{c.id}: {c.summary}" for c in checks if c.status in
                         ("unknown", "not_run"))
        found.append(Candidate(
            id=part.id, name=part.name, brand=part.brand, package=part.package,
            status=status, rated_payload_kg=arm_rating,
            reach_mm=_known(part.specifications.reach_mm), checks=tuple(checks), bases=bases,
            trace=tuple(rows), unknowns=unknowns))
    order = {"candidate": 0, "incomplete": 1}
    kept = sorted((c for c in found if c.status != "excluded"), key=lambda c: order[c.status])
    excluded = tuple(c for c in found if c.status == "excluded")
    asks = _questions(task, norm, kept, held.missing_terms, gripper)
    return Screen(
        task_sha256=norm.sha256, catalog_revision=catalog_revision, rules=RULES,
        carried_lower_bound_kg=held.carried_lower_bound_kg, missing_terms=held.missing_terms,
        gripper=grip, candidates=tuple(kept), excluded=excluded,
        question=asks[0] if asks else None, clarifications=tuple(asks),
        diagnostics=tuple(notes), remaining=(*payload.UNCHECKED, *REMAINING),
        normalized=norm)
