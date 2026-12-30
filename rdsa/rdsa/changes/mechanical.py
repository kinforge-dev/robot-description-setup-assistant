"""What changed between two revisions of a robot, by mechanics rather than by text (#312).

``compare_models(before, after)`` takes two ResolvedModels (``compare_urdf`` reads URDF text into
them first, without ROS or xacro) and gives a ModelDiff: every difference in topology, joint
origins, signed axes, limits and coupling, masses, centres of mass and inertia tensors, visual and
collision geometry, mesh content and the source of each value, and what the difference does to
named frames at named joint configurations.

Rules that keep a reviewer from being misled:

- Links, joints and frames are matched by their full name, which carries the instance prefix, or
  by an explicit rename map. A link is never paired with another because their names end alike.
  An unmatched pair that looks like a rename is shown as a suggestion and is not compared: the
  diff is then incomplete, never equal.
- Values are compared at full precision with dimensioned tolerances. A rotation is compared as a
  rotation, so rpy (pi, 0, 0) and (-pi, 0, 0), or q and -q, are the same; an inertia tensor is
  compared in the link frame, whatever axes it was written in. A mass or a principal inertia that
  becomes zero is a change even when the difference is below the tolerance.
- A mesh whose content was not read on either side is ``unknown``, never unchanged, and two
  meshes are the same only when their bytes are: the file name and the time do not count.
- Each change has a category (formatting, representation, physical, visual, provenance or
  unknown) and the aspects it affects (kinematics, limits, dynamics, collision, visual, assets,
  provenance, runtime, specification). #314 plans which evidence goes stale from the aspects.
"""
from __future__ import annotations

import math
import xml.etree.ElementTree as ET
from collections.abc import Callable, Iterable, Mapping
from typing import Any, Literal

from pydantic import Field

from rdsa.contracts.diagnostics import Contract, Diagnostic
from rdsa.contracts.evidence import digest_of
from rdsa.contracts.model import (
    Frame,
    Geometry,
    Identity,
    Inertial,
    Joint,
    Link,
    Origin,
    ResolvedModel,
    Trace,
)
from rdsa.export import kinematics as fk

SCHEMA = "rdsa.model-diff"
VERSION = "1.0"

Category = Literal["formatting", "representation", "physical", "visual", "provenance", "unknown"]
Aspect = Literal["kinematics", "limits", "dynamics", "collision", "visual", "assets",
                 "provenance", "runtime", "specification", "text"]
Kind = Literal["model", "link", "joint", "geometry", "inertial", "frame", "extension", "instance"]
Status = Literal["equivalent", "changed", "unknown"]
Vector3 = tuple[float, float, float]
Quaternion = tuple[float, float, float, float]

# What counts as a mechanical change. Every category but these leaves a model equivalent.
MECHANICAL: tuple[Category, ...] = ("physical", "visual")
ORDER: dict[str, int] = {"model": 0, "instance": 1, "link": 2, "joint": 3, "frame": 4,
                         "inertial": 5, "geometry": 6, "extension": 7}


class Tolerances(Contract):
    """Differences up to these count as none. Each is in the unit of its name."""

    position_m: float = Field(default=1e-6, ge=0)
    angle_rad: float = Field(default=1e-6, ge=0)
    mass_kg: float = Field(default=1e-6, ge=0)
    inertia_kg_m2: float = Field(default=1e-9, ge=0)
    limit: float = Field(default=1e-6, ge=0, description="rad or m, rad/s or m/s, N m or N")
    scale: float = Field(default=1e-9, ge=0, description="Of a mesh scale, no unit")
    ratio: float = Field(default=1e-9, ge=0, description="Of a mimic multiplier, no unit")


class Change(Contract):
    code: str = Field(description="Stable, such as JOINT_AXIS_REVERSED")
    category: Category
    affects: tuple[Aspect, ...]
    kind: Kind
    entity: str = Field(description="The name in the baseline; in the candidate if added")
    renamed_to: str | None = Field(default=None, description="The candidate's name if other")
    role: str | None = Field(default=None, description="Such as collision mesh 0")
    field: str | None = Field(default=None, description="Such as origin.xyz or limit.upper")
    before: Any = None
    after: Any = None
    delta: Any = Field(default=None, description="after - before, or the angle between them")
    unit: str | None = None
    message: str


class Match(Contract):
    """A pairing that is not by an identical name."""

    kind: Literal["link", "joint", "frame"]
    before: str
    after: str
    by: Literal["rename", "entity", "suggested"] = Field(
        description="rename: the rename map. entity: the same authoring id of the same instance "
                    "(InstanceRecord.entities, #297). suggested: same place, not compared")
    certain: bool = Field(description="False: a suggestion, not compared; pass it in rename to "
                                      "compare them")


class Attribution(Contract):
    """The first transform on the way from the root to a frame that differs."""

    joint: str
    code: str
    field: str | None


class PoseImpact(Contract):
    configuration: str
    joints: dict[str, float] = Field(description="Baseline joint names, rad or m; others at 0")
    frame: str
    status: Literal["unchanged", "changed", "unknown"]
    before_xyz_m: Vector3 | None = None
    after_xyz_m: Vector3 | None = None
    before_quat: Quaternion | None = Field(default=None, description="x, y, z, w, in the root")
    after_quat: Quaternion | None = None
    delta_xyz_m: Vector3 | None = Field(default=None, description="In the root frame")
    distance_m: float | None = None
    angle_rad: float | None = None
    relative_to: str | None = None
    relative_delta_xyz_m: Vector3 | None = Field(
        default=None, description="Of the frame's pose in relative_to, in relative_to's axes")
    relative_distance_m: float | None = None
    relative_angle_rad: float | None = None
    attributed_to: Attribution | None = None
    diagnostics: tuple[Diagnostic, ...] = ()


class ModelDiff(Contract):
    schema_: Literal["rdsa.model-diff"] = Field(default="rdsa.model-diff", alias="schema")
    version: str = VERSION
    before: Identity
    after: Identity
    tolerances: Tolerances
    status: Status = Field(description="equivalent: no physical or visual change and nothing "
                           "unknown. changed: at least one. unknown: none found, but not "
                           "everything could be compared")
    complete: bool = Field(description="False if a mapping, a mesh or a pose could not be "
                                       "compared")
    counts: dict[str, int] = Field(description="Changes by category")
    matches: tuple[Match, ...] = ()
    changes: tuple[Change, ...] = ()
    poses: tuple[PoseImpact, ...] = ()
    diagnostics: tuple[Diagnostic, ...] = ()
    digest: str = Field(description="Of everything above: the same inputs give the same digest")

    def by_code(self, code: str) -> list[Change]:
        return [c for c in self.changes if c.code == code]

    def mechanical(self) -> list[Change]:
        return [c for c in self.changes if c.category in MECHANICAL]


# Geometry helpers --------------------------------------------------------------------------


def _matrix(origin: Origin) -> fk.Matrix:
    return fk.rpy_matrix(*origin.rpy)


def _transpose(m: fk.Matrix) -> fk.Matrix:
    return tuple(tuple(m[j][i] for j in range(3)) for i in range(3))  # type: ignore[return-value]


def _sub(a: Iterable[float], b: Iterable[float]) -> Vector3:
    return tuple(x - y for x, y in zip(a, b, strict=True))  # type: ignore[return-value]


def _norm(v: Iterable[float]) -> float:
    return math.sqrt(sum(x * x for x in v))


def _rotation_angle(a: fk.Matrix, b: fk.Matrix) -> float:
    return fk.angle_between(fk.quaternion(a), fk.quaternion(b))


def _quat_matrix(q: Quaternion) -> fk.Matrix:
    x, y, z, w = q
    n = math.sqrt(x * x + y * y + z * z + w * w)
    x, y, z, w = x / n, y / n, z / n, w / n
    return ((1 - 2 * (y * y + z * z), 2 * (x * y - z * w), 2 * (x * z + y * w)),
            (2 * (x * y + z * w), 1 - 2 * (x * x + z * z), 2 * (y * z - x * w)),
            (2 * (x * z - y * w), 2 * (y * z + x * w), 1 - 2 * (x * x + y * y)))


def _tensor(inertia: tuple[float, ...]) -> fk.Matrix:
    ixx, ixy, ixz, iyy, iyz, izz = inertia
    return ((ixx, ixy, ixz), (ixy, iyy, iyz), (ixz, iyz, izz))


def _in_link(inertial: Inertial) -> fk.Matrix:
    """The tensor about the centre of mass in the axes of the link: R I R^T."""
    r = _matrix(inertial.origin)
    return fk._mul(fk._mul(r, _tensor(inertial.inertia)), _transpose(r))


def _principal(m: fk.Matrix) -> tuple[float, float, float]:
    """Eigenvalues of a symmetric 3x3 matrix, smallest first (Smith's closed form)."""
    p1 = m[0][1] ** 2 + m[0][2] ** 2 + m[1][2] ** 2
    q = (m[0][0] + m[1][1] + m[2][2]) / 3
    if p1 == 0:
        return tuple(sorted((m[0][0], m[1][1], m[2][2])))  # type: ignore[return-value]
    p2 = sum((m[i][i] - q) ** 2 for i in range(3)) + 2 * p1
    p = math.sqrt(p2 / 6)
    b = tuple(tuple((m[i][j] - (q if i == j else 0)) / p for j in range(3)) for i in range(3))
    det = (b[0][0] * (b[1][1] * b[2][2] - b[1][2] * b[2][1])
           - b[0][1] * (b[1][0] * b[2][2] - b[1][2] * b[2][0])
           + b[0][2] * (b[1][0] * b[2][1] - b[1][1] * b[2][0]))
    phi = math.acos(max(-1.0, min(1.0, det / 2))) / 3
    big = q + 2 * p * math.cos(phi)
    small = q + 2 * p * math.cos(phi + 2 * math.pi / 3)
    return tuple(sorted((small, 3 * q - big - small, big)))  # type: ignore[return-value]


def _zero(value: float, scale: float) -> bool:
    """Zero, allowing for the rounding of a rotation of the tensor."""
    return abs(value) <= 1e-12 * scale


# The comparison --------------------------------------------------------------------------


class _Diff:
    def __init__(self, before: ResolvedModel, after: ResolvedModel, tol: Tolerances,
                 rename: Mapping[str, str]) -> None:
        self.a, self.b, self.tol = before, after, tol
        self.rename = dict(rename)
        self.changes: list[Change] = []
        self.matches: list[Match] = []
        self.diagnostics: list[Diagnostic] = []
        self.links: dict[str, str] = {}  # before name -> after name
        self.joints: dict[str, str] = {}
        self.frames: dict[str, str] = {}

    def add(self, code: str, category: Category, affects: Iterable[Aspect], kind: Kind,
            entity: str, message: str, **rest: Any) -> None:
        self.changes.append(Change(code=code, category=category, affects=tuple(affects),
                                   kind=kind, entity=entity, message=message, **rest))

    # Matching -------------------------------------------------------------------------------

    def match(self) -> None:
        names = {"link": ({x.name for x in self.a.links}, {x.name for x in self.b.links}),
                 "joint": ({x.name for x in self.a.joints}, {x.name for x in self.b.joints}),
                 "frame": ({x.name for x in self.a.frames}, {x.name for x in self.b.frames})}
        for old, new in sorted(self.rename.items()):
            used = [kind for kind, (a, b) in names.items() if old in a and new in b]
            if not used:
                self.diagnostics.append(Diagnostic(
                    code="ARGUMENT_RENAME_UNKNOWN", path=f"rename.{old}", entity=old,
                    observed=new, message=f"the rename {old} -> {new} names no link, joint or "
                    "frame of the baseline and the candidate together",
                    next_action="Give a baseline name and the candidate's name for it."))
        maps = {"link": self.links, "joint": self.joints, "frame": self.frames}
        authored = self._authored()
        for kind, (a, b) in names.items():
            taken = set()
            for name in sorted(a):
                target = authored.get((kind, name))
                if target is not None and name not in self.rename and target in b \
                        and target not in taken and target != name:
                    maps[kind][name] = target
                    taken.add(target)
                    self.matches.append(Match(kind=kind, before=name, after=target,  # type: ignore[arg-type]
                                              by="entity", certain=True))
            for name in sorted(a):
                target = self.rename.get(name)
                if target is not None and target in b and target not in taken:
                    maps[kind][name] = target
                    taken.add(target)
                    if target != name:
                        self.matches.append(Match(kind=kind, before=name, after=target,  # type: ignore[arg-type]
                                                  by="rename", certain=True))
            for name in sorted(a):
                if name not in maps[kind] and name in b and name not in taken \
                        and self.rename.get(name, name) == name:
                    maps[kind][name] = name
                    taken.add(name)
        self._suggest()

    def _authored(self) -> dict[tuple[str, str], str]:
        """(kind, baseline name) -> candidate name, where an instance of the same id names both
        with the same authoring id (InstanceRecord.entities of #297, such as joint:j1)."""
        def ids(model: ResolvedModel) -> dict[tuple[str, str], str]:
            found = {}
            for record in model.instances:
                for name, entity in (getattr(record, "entities", None) or {}).items():
                    found[(record.id, str(entity))] = name
            return found

        before, after = ids(self.a), ids(self.b)
        found = {}
        for key, name in before.items():
            kind = key[1].partition(":")[0]
            if key in after and kind in ("link", "joint"):
                found[(kind, name)] = after[key]
        return found

    def _suggest(self) -> None:
        """An unmatched baseline link whose parent joint leaves the same (or a suggested) link
        at the same place as exactly one unmatched candidate link: a rename, perhaps. Shown, not
        compared."""
        parent_a = {j.child: j for j in self.a.joints}
        parent_b = {j.child: j for j in self.b.joints}
        tentative = dict(self.links)
        reported: set[str] = set()
        while True:
            gone = [x.name for x in self.a.links if x.name not in tentative]
            new = sorted({x.name for x in self.b.links} - set(tentative.values()))
            added = False
            for link in gone:
                ja = parent_a.get(link)
                if ja is None or ja.parent not in tentative:
                    continue
                candidates = [name for name in new if (jb := parent_b.get(name)) is not None
                              and tentative[ja.parent] == jb.parent and ja.type == jb.type
                              and self._same_origin(ja.origin, jb.origin)]
                if not candidates or link in reported:
                    continue
                reported.add(link)
                self.diagnostics.append(Diagnostic(
                    code="LINK_MATCH_UNCERTAIN", category="input", severity="warning",
                    entity=link, observed=candidates,
                    message=f"link {link} is not in the candidate; "
                            f"{' or '.join(candidates)} is where it was",
                    next_action="If it was renamed, pass rename {\"" + link + "\": \"" +
                                candidates[0] + "\"} to compare them; otherwise it was "
                                "removed and the other added."))
                if len(candidates) == 1:
                    tentative[link] = candidates[0]
                    added = True
                    self.matches.append(Match(kind="link", before=link, after=candidates[0],
                                              by="suggested", certain=False))
                    jb = parent_b[candidates[0]]
                    if ja.name not in self.joints and jb.name not in self.joints.values():
                        self.matches.append(Match(kind="joint", before=ja.name, after=jb.name,
                                                  by="suggested", certain=False))
            if not added:
                return

    def _same_origin(self, a: Origin, b: Origin) -> bool:
        return fk.distance(a.xyz, b.xyz) <= self.tol.position_m and \
            _rotation_angle(_matrix(a), _matrix(b)) <= self.tol.angle_rad

    # Values ---------------------------------------------------------------------------------

    def origin(self, kind: Kind, entity: str, renamed: str | None, a: Origin, b: Origin,
               field: str, affects: tuple[Aspect, ...], category: Category = "physical",
               role: str | None = None) -> bool:
        """True if the transforms differ."""
        moved = fk.distance(a.xyz, b.xyz)
        turned = _rotation_angle(_matrix(a), _matrix(b))
        rest = {"renamed_to": renamed, "role": role}
        changed = False
        if moved > self.tol.position_m:
            changed = True
            self.add(f"{kind.upper()}_ORIGIN_MOVED", category, affects, kind, entity,
                     f"the {field} of {role or kind} {entity} moved {moved * 1000:.6g} mm",
                     field=f"{field}.xyz", before=list(a.xyz), after=list(b.xyz),
                     delta=list(_sub(b.xyz, a.xyz)), unit="m", **rest)
        if turned > self.tol.angle_rad:
            changed = True
            self.add(f"{kind.upper()}_ORIGIN_TURNED", category, affects, kind, entity,
                     f"the {field} of {role or kind} {entity} turned {math.degrees(turned):.6g} "
                     "degrees", field=f"{field}.rpy", before=list(a.rpy), after=list(b.rpy),
                     delta=turned, unit="rad", **rest)
        elif max(abs(x - y) for x, y in zip(a.rpy, b.rpy, strict=True)) > self.tol.angle_rad:
            self.add("ROTATION_REWRITTEN", "representation", ("text",), kind, entity,
                     f"the rpy of the {field} of {role or kind} {entity} is written otherwise "
                     "for the same rotation", field=f"{field}.rpy", before=list(a.rpy),
                     after=list(b.rpy), delta=turned, unit="rad", **rest)
        return changed

    def number(self, kind: Kind, entity: str, renamed: str | None, field: str,
               a: float | None, b: float | None, tolerance: float, unit: str | None,
               affects: tuple[Aspect, ...], code: str, zero_counts: bool = False,
               category: Category = "physical") -> None:
        if a is None and b is None:
            return
        rest = {"renamed_to": renamed, "field": field, "before": a, "after": b, "unit": unit}
        if a is None or b is None:
            self.add(code, category, affects, kind, entity,
                     f"{field} of {kind} {entity} is {'no longer' if b is None else 'now'} "
                     "given", **rest)
            return
        if not (math.isfinite(a) and math.isfinite(b)):
            if a != b:
                self.add(code, category, affects, kind, entity,
                         f"{field} of {kind} {entity} changed from {a} to {b}", **rest)
            return
        if abs(b - a) > tolerance or (zero_counts and (a == 0) != (b == 0)):
            self.add(code, category, affects, kind, entity,
                     f"{field} of {kind} {entity} changed from {a!r} to {b!r}"
                     + (f" {unit}" if unit else ""), delta=b - a, **rest)

    def trace(self, kind: Kind, entity: str, renamed: str | None, field: str,
              a: Trace | None, b: Trace | None) -> None:
        if a == b or a is None or b is None:
            return
        for key in ("provenance", "confidence", "source", "formula"):
            if getattr(a, key) != getattr(b, key):
                self.add("SOURCE_CHANGED", "provenance", ("provenance",), kind, entity,
                         f"the {key} of the {field} of {kind} {entity} changed from "
                         f"{getattr(a, key)!r} to {getattr(b, key)!r}", renamed_to=renamed,
                         field=f"{field}.trace.{key}", before=getattr(a, key),
                         after=getattr(b, key))

    # Links, joints, frames -------------------------------------------------------------------

    def topology(self) -> None:
        suggested = {m.before for m in self.matches if m.kind == "link" and not m.certain}
        suggested_after = {m.after for m in self.matches if m.kind == "link" and not m.certain}
        for link in self.a.links:
            if link.name not in self.links:
                self.add("LINK_REMOVED", "unknown" if link.name in suggested else "physical",
                         ("kinematics", "dynamics", "collision", "visual"), "link", link.name,
                         f"link {link.name} is not in the candidate" +
                         (" (perhaps renamed; not compared)" if link.name in suggested else ""))
        after = set(self.links.values())
        for link in self.b.links:
            if link.name not in after:
                self.add("LINK_ADDED", "unknown" if link.name in suggested_after else "physical",
                         ("kinematics", "dynamics", "collision", "visual"), "link", link.name,
                         f"link {link.name} is new in the candidate" +
                         (" (perhaps a rename; not compared)" if link.name in suggested_after
                          else ""))
        joints_after = set(self.joints.values())
        maybe = {m.before for m in self.matches if m.kind == "joint" and not m.certain}
        maybe_after = {m.after for m in self.matches if m.kind == "joint" and not m.certain}
        for joint in self.a.joints:
            if joint.name not in self.joints:
                self.add("JOINT_REMOVED", "unknown" if joint.name in maybe else "physical",
                         ("kinematics", "limits"), "joint",
                         joint.name, f"joint {joint.name} ({joint.type}, {joint.parent} -> "
                         f"{joint.child}) is not in the candidate" +
                         (" (perhaps renamed; not compared)" if joint.name in maybe else ""))
        for joint in self.b.joints:
            if joint.name not in joints_after:
                self.add("JOINT_ADDED", "unknown" if joint.name in maybe_after else "physical",
                         ("kinematics", "limits"), "joint",
                         joint.name, f"joint {joint.name} ({joint.type}, {joint.parent} -> "
                         f"{joint.child}) is new in the candidate" +
                         (" (perhaps a rename; not compared)" if joint.name in maybe_after
                          else ""))
        if self.a.root != self.b.root and self.links.get(self.a.root) != self.b.root:
            self.add("ROOT_CHANGED", "physical", ("kinematics",), "model", self.a.root,
                     f"the root changed from {self.a.root} to {self.b.root}",
                     before=self.a.root, after=self.b.root)

    def joint(self, a: Joint, b: Joint) -> None:
        renamed = b.name if b.name != a.name else None
        e = a.name
        if a.type != b.type:
            self.add("JOINT_TYPE_CHANGED", "physical", ("kinematics", "limits"), "joint", e,
                     f"joint {e} changed from {a.type} to {b.type}", renamed_to=renamed,
                     field="type", before=a.type, after=b.type)
        for end in ("parent", "child"):
            was, now = getattr(a, end), getattr(b, end)
            if self.links.get(was) != now:
                self.add("JOINT_RECONNECTED", "physical", ("kinematics",), "joint", e,
                         f"the {end} of joint {e} changed from {was} to {now}",
                         renamed_to=renamed, field=end, before=was, after=now)
        self.origin("joint", e, renamed, a.origin, b.origin, "origin", ("kinematics",))
        self.axis(a, b, renamed)
        unit = {"prismatic": ("m", "m/s", "N")}.get(a.type, ("rad", "rad/s", "N m"))
        la, lb = a.limit, b.limit
        for key, u in (("lower", unit[0]), ("upper", unit[0]), ("effort", unit[2]),
                       ("velocity", unit[1])):
            self.number("joint", e, renamed, f"limit.{key}", getattr(la, key) if la else None,
                        getattr(lb, key) if lb else None, self.tol.limit, u, ("limits",),
                        "JOINT_LIMIT_CHANGED")
        ma, mb = a.mimic, b.mimic
        if (ma is None) != (mb is None) or (ma and mb and self.joints.get(ma.joint) != mb.joint):
            self.add("JOINT_COUPLING_CHANGED", "physical", ("kinematics",), "joint", e,
                     f"the mimic of joint {e} changed", renamed_to=renamed, field="mimic",
                     before=ma.model_dump() if ma else None, after=mb.model_dump() if mb else None)
        elif ma and mb:
            self.number("joint", e, renamed, "mimic.multiplier", ma.multiplier, mb.multiplier,
                        self.tol.ratio, None, ("kinematics",), "JOINT_COUPLING_CHANGED")
            self.number("joint", e, renamed, "mimic.offset", ma.offset, mb.offset,
                        self.tol.limit, unit[0], ("kinematics",), "JOINT_COUPLING_CHANGED")
        self.trace("joint", e, renamed, "joint", a.trace, b.trace)

    def axis(self, a: Joint, b: Joint, renamed: str | None) -> None:
        if a.type == "fixed" or b.type == "fixed" or a.axis is None or b.axis is None:
            return
        na, nb = _norm(a.axis), _norm(b.axis)
        rest = {"renamed_to": renamed, "field": "axis", "before": list(a.axis),
                "after": list(b.axis)}
        if na == 0 or nb == 0:
            self.add("JOINT_AXIS_UNKNOWN", "unknown", ("kinematics",), "joint", a.name,
                     f"joint {a.name} has an axis of length zero", **rest)
            return
        cos = sum(x * y for x, y in zip(a.axis, b.axis, strict=True)) / (na * nb)
        angle = math.acos(max(-1.0, min(1.0, cos)))
        if angle >= math.pi - self.tol.angle_rad:
            self.add("JOINT_AXIS_REVERSED", "physical", ("kinematics",), "joint", a.name,
                     f"joint {a.name} turns the other way: its axis is reversed",
                     delta=angle, unit="rad", **rest)
        elif angle > self.tol.angle_rad:
            self.add("JOINT_AXIS_CHANGED", "physical", ("kinematics",), "joint", a.name,
                     f"the axis of joint {a.name} turned {math.degrees(angle):.6g} degrees",
                     delta=angle, unit="rad", **rest)
        elif max(abs(x - y) for x, y in zip(a.axis, b.axis, strict=True)) > self.tol.scale:
            self.add("JOINT_AXIS_REWRITTEN", "representation", ("text",), "joint", a.name,
                     f"the axis of joint {a.name} is written with another length for the same "
                     "direction", **rest)

    def link(self, a: Link, b: Link) -> None:
        renamed = b.name if b.name != a.name else None
        self.inertial(a.name, renamed, a.inertial, b.inertial, "inertial")
        if a.inertial and b.inertial:
            self.inertial(a.name, renamed, a.inertial.override, b.inertial.override,
                          "inertial.override")
        for role in ("collision", "visual"):
            self.geometries(a.name, renamed, role, [g for g in a.geometry if g.role == role],
                            [g for g in b.geometry if g.role == role])

    def inertial(self, e: str, renamed: str | None, a: Inertial | None, b: Inertial | None,
                 field: str) -> None:
        if a is None and b is None:
            return
        if a is None or b is None:
            self.add("INERTIAL_ADDED" if a is None else "INERTIAL_REMOVED", "physical",
                     ("dynamics",), "inertial", e,
                     f"link {e} {'now has' if a is None else 'no longer has'} a {field}",
                     renamed_to=renamed, field=field,
                     before=a.mass_kg if a else None, after=b.mass_kg if b else None, unit="kg")
            return
        self.number("inertial", e, renamed, f"{field}.mass", a.mass_kg, b.mass_kg,
                    self.tol.mass_kg, "kg", ("dynamics",), "INERTIAL_MASS_CHANGED",
                    zero_counts=True)
        moved = fk.distance(a.origin.xyz, b.origin.xyz)
        if moved > self.tol.position_m:
            self.add("INERTIAL_COM_MOVED", "physical", ("dynamics",), "inertial", e,
                     f"the centre of mass of link {e} moved {moved * 1000:.6g} mm",
                     renamed_to=renamed, field=f"{field}.origin.xyz", before=list(a.origin.xyz),
                     after=list(b.origin.xyz), delta=list(_sub(b.origin.xyz, a.origin.xyz)),
                     unit="m")
        ta, tb = _in_link(a), _in_link(b)
        scale = max(1e-300, *(abs(v) for row in (*ta, *tb) for v in row))
        names = ("ixx", "ixy", "ixz", "iyy", "iyz", "izz")
        flat_a = (ta[0][0], ta[0][1], ta[0][2], ta[1][1], ta[1][2], ta[2][2])
        flat_b = (tb[0][0], tb[0][1], tb[0][2], tb[1][1], tb[1][2], tb[2][2])
        worst = max(abs(x - y) for x, y in zip(flat_a, flat_b, strict=True))
        pa, pb = _principal(ta), _principal(tb)
        degenerate = [i for i in range(3) if _zero(pa[i], scale) != _zero(pb[i], scale)]
        if worst > self.tol.inertia_kg_m2 or degenerate:
            self.add("INERTIAL_TENSOR_CHANGED", "physical", ("dynamics",), "inertial", e,
                     f"the inertia of link {e} about its centre of mass, in the link's axes, "
                     f"changed by up to {worst:.6g} kg m^2" +
                     ("; a principal moment became zero or stopped being zero"
                      if degenerate else ""),
                     renamed_to=renamed, field=f"{field}.inertia",
                     before=dict(zip(names, flat_a, strict=True)),
                     after=dict(zip(names, flat_b, strict=True)),
                     delta={"largest": worst, "principal_before": list(pa),
                            "principal_after": list(pb)}, unit="kg m^2")
        elif a.inertia != b.inertia or a.origin.rpy != b.origin.rpy:
            if max(abs(x - y) for x, y in zip(a.inertia, b.inertia, strict=True)) > \
                    self.tol.inertia_kg_m2 or \
                    max(abs(x - y) for x, y in zip(a.origin.rpy, b.origin.rpy, strict=True)) > \
                    self.tol.angle_rad:
                self.add("INERTIAL_AXES_REWRITTEN", "representation", ("text",), "inertial", e,
                         f"the inertia of link {e} is written in other axes; in the link's "
                         "axes it is the same", renamed_to=renamed, field=f"{field}.origin.rpy",
                         before=list(a.origin.rpy), after=list(b.origin.rpy))
        self.trace("inertial", e, renamed, field, a.trace, b.trace)

    def geometries(self, e: str, renamed: str | None, role: str, a: list[Geometry],
                   b: list[Geometry]) -> None:
        """Pairs by shape and address, then by shape and content, then by shape in order."""
        pairs: list[tuple[int, Geometry, Geometry]] = []
        left, right = list(enumerate(a)), list(enumerate(b))
        for key in (lambda g: (g.shape, g.uri),
                    lambda g: (g.shape, g.asset_sha256) if g.asset_sha256 else None,
                    lambda g: (g.shape,)):
            for i, ga in list(left):
                ka = key(ga)
                if ka is None:
                    continue
                found = next(((j, gb) for j, gb in right if key(gb) == ka), None)
                if found is not None:
                    pairs.append((i, ga, found[1]))
                    left.remove((i, ga))
                    right.remove(found)
        category: Category = "physical" if role == "collision" else "visual"
        aspects: tuple[Aspect, ...] = (role,)  # type: ignore[assignment]
        for i, g in left:
            self.add("GEOMETRY_REMOVED", category, (*aspects, "assets"), "geometry", e,
                     f"link {e} no longer has its {role} {g.shape} {g.uri or ''}".rstrip(),
                     renamed_to=renamed, role=f"{role} {i}", before=g.uri or g.shape)
        for j, g in right:
            self.add("GEOMETRY_ADDED", category, (*aspects, "assets"), "geometry", e,
                     f"link {e} has a new {role} {g.shape} {g.uri or ''}".rstrip(),
                     renamed_to=renamed, role=f"{role} {j}", after=g.uri or g.shape)
        for i, ga, gb in sorted(pairs, key=lambda p: p[0]):
            self.geometry(e, renamed, f"{role} {i}", ga, gb, category, aspects)

    def geometry(self, e: str, renamed: str | None, role: str, a: Geometry, b: Geometry,
                 category: Category, aspects: tuple[Aspect, ...]) -> None:
        rest = {"renamed_to": renamed, "role": f"{role} {a.shape}"}
        if a.shape != b.shape:
            self.add("GEOMETRY_SHAPE_CHANGED", category, aspects, "geometry", e,
                     f"the {role} of link {e} changed from a {a.shape} to a {b.shape}",
                     field="shape", before=a.shape, after=b.shape, **rest)
        self.origin("geometry", e, renamed, a.origin, b.origin, "origin", aspects, category,
                    role=f"{role} {a.shape}")
        if a.shape == "mesh" and b.shape == "mesh":
            sa, sb = a.scale or (1.0, 1.0, 1.0), b.scale or (1.0, 1.0, 1.0)
            if max(abs(x - y) for x, y in zip(sa, sb, strict=True)) > self.tol.scale:
                self.add("GEOMETRY_SCALE_CHANGED", category, aspects, "geometry", e,
                         f"the scale of the {role} mesh of link {e} changed", field="scale",
                         before=list(sa), after=list(sb), **rest)
            if a.asset_sha256 is None or b.asset_sha256 is None:
                self.add("MESH_UNREAD", "unknown", (*aspects, "assets"), "geometry", e,
                         f"the content of the {role} mesh of link {e} was not read "
                         f"{'in the baseline' if a.asset_sha256 is None else 'in the candidate'}"
                         ": it cannot be called unchanged", field="asset_sha256",
                         before=a.asset_sha256, after=b.asset_sha256, **rest)
            elif a.asset_sha256 != b.asset_sha256:
                self.add("MESH_CONTENT_CHANGED", category, (*aspects, "assets"), "geometry", e,
                         f"the bytes of the {role} mesh {b.uri} of link {e} changed",
                         field="asset_sha256", before=a.asset_sha256, after=b.asset_sha256,
                         **rest)
            if a.uri != b.uri:
                same = a.asset_sha256 is not None and a.asset_sha256 == b.asset_sha256
                self.add("MESH_ADDRESS_CHANGED", "representation" if same else category,
                         ("text",) if same else (*aspects, "assets"), "geometry", e,
                         f"the {role} mesh of link {e} is now {b.uri}" +
                         (", with the same bytes" if same else ""), field="uri",
                         before=a.uri, after=b.uri, **rest)
        elif a.shape == b.shape:
            for key in sorted(a.size.keys() | b.size.keys()):
                va, vb = a.size.get(key), b.size.get(key)
                if va is None or vb is None or len(va) != len(vb) or \
                        max(abs(x - y) for x, y in zip(va, vb, strict=True)) > \
                        self.tol.position_m:
                    self.add("GEOMETRY_SIZE_CHANGED", category, aspects, "geometry", e,
                             f"the {key} of the {role} {a.shape} of link {e} changed",
                             field=f"size.{key}", before=list(va) if va else None,
                             after=list(vb) if vb else None, unit="m", **rest)
        if a.material != b.material and "visual" in role:
            self.add("MATERIAL_CHANGED", "visual", ("visual",), "geometry", e,
                     f"the material of the {role} of link {e} changed", field="material",
                     before=a.material, after=b.material, **rest)

    def frame(self, a: Frame, b: Frame) -> None:
        renamed = b.name if b.name != a.name else None
        if self.links.get(a.link) != b.link:
            self.add("FRAME_LINK_CHANGED", "physical", ("kinematics",), "frame", a.name,
                     f"frame {a.name} is now on link {b.link}, not {a.link}", renamed_to=renamed,
                     field="link", before=a.link, after=b.link)
        moved = fk.distance(a.pose_at_zero[:3], b.pose_at_zero[:3])  # type: ignore[arg-type]
        ra = tuple(tuple(a.pose_at_zero[3 + 3 * i: 6 + 3 * i]) for i in range(3))
        rb = tuple(tuple(b.pose_at_zero[3 + 3 * i: 6 + 3 * i]) for i in range(3))
        turned = _rotation_angle(ra, rb)  # type: ignore[arg-type]
        if moved > self.tol.position_m:
            self.add("FRAME_MOVED", "physical", ("kinematics",), "frame", a.name,
                     f"frame {a.name} moved {moved * 1000:.6g} mm with every joint at zero",
                     renamed_to=renamed, field="pose_at_zero.xyz",
                     before=list(a.pose_at_zero[:3]), after=list(b.pose_at_zero[:3]),
                     delta=list(_sub(b.pose_at_zero[:3], a.pose_at_zero[:3])), unit="m")
        if turned > self.tol.angle_rad:
            self.add("FRAME_TURNED", "physical", ("kinematics",), "frame", a.name,
                     f"frame {a.name} turned {math.degrees(turned):.6g} degrees with every "
                     "joint at zero", renamed_to=renamed, field="pose_at_zero.rotation",
                     delta=turned, unit="rad")
        self.trace("frame", a.name, renamed, "frame", a.trace, b.trace)

    def frames_removed(self) -> None:
        after = set(self.frames.values())
        for f in self.a.frames:
            if f.name not in self.frames:
                self.add("FRAME_REMOVED", "physical", ("kinematics",), "frame", f.name,
                         f"frame {f.name} is not in the candidate")
        for f in self.b.frames:
            if f.name not in after:
                self.add("FRAME_ADDED", "physical", ("kinematics",), "frame", f.name,
                         f"frame {f.name} is new in the candidate")

    def extensions(self) -> None:
        def keyed(model: ResolvedModel) -> dict[tuple[str, str], list[str]]:
            found: dict[tuple[str, str], list[str]] = {}
            for x in model.extensions:
                try:
                    text = ET.canonicalize(x.xml, strip_text=True)
                except ET.ParseError:
                    text = x.xml
                found.setdefault((x.tag, x.name or ""), []).append(text)
            return {k: sorted(v) for k, v in found.items()}

        ka, kb = keyed(self.a), keyed(self.b)
        for key in sorted(ka.keys() | kb.keys()):
            if ka.get(key) != kb.get(key):
                tag, name = key
                self.add("EXTENSION_CHANGED", "unknown", ("runtime",), "extension",
                         f"{tag}:{name}" if name else tag,
                         f"the <{tag}> {name} is kept but not interpreted by RDSA, and it "
                         "differs: review it by hand", field="xml",
                         before=len(ka.get(key, [])), after=len(kb.get(key, [])))

    def instances(self) -> None:
        ia = {r.id: r for r in self.a.instances}
        ib = {r.id: r for r in self.b.instances}
        for name in sorted(ia.keys() | ib.keys()):
            ra, rb = ia.get(name), ib.get(name)
            if ra is None or rb is None:
                self.add("INSTANCE_ADDED" if ra is None else "INSTANCE_REMOVED", "physical",
                         ("kinematics", "dynamics", "collision", "visual"), "instance", name,
                         f"instance {name} is {'new' if ra is None else 'gone'}")
                continue
            for key in ("part", "kind", "package", "repository", "commit", "license",
                        "pinned"):
                if getattr(ra, key) != getattr(rb, key):
                    self.add("INSTANCE_SOURCE_CHANGED", "provenance", ("provenance",),
                             "instance", name, f"the {key} of instance {name} changed",
                             field=key, before=getattr(ra, key), after=getattr(rb, key))
            for spec in sorted(ra.specifications.keys() | rb.specifications.keys()):
                qa, qb = ra.specifications.get(spec), rb.specifications.get(spec)
                if qa is None or qb is None or qa.unit != qb.unit or qa.value != qb.value:
                    self.add("SPECIFICATION_CHANGED", "physical", ("specification",),
                             "instance", name, f"the {spec} of instance {name} changed",
                             field=f"specifications.{spec}",
                             before=qa.value if qa else None, after=qb.value if qb else None,
                             unit=(qb or qa).unit if (qa or qb) else None)  # type: ignore[union-attr]
                elif qa.trace != qb.trace:
                    self.trace("instance", name, None, f"specifications.{spec}", qa.trace,
                               qb.trace)

    def run(self) -> None:
        self.match()
        self.topology()
        for old, new in self.joints.items():
            self.joint(self.a.joint(old), self.b.joint(new))  # type: ignore[arg-type]
        for old, new in self.links.items():
            self.link(self.a.link(old), self.b.link(new))  # type: ignore[arg-type]
        for old, new in self.frames.items():
            self.frame(self.a.frame(old), self.b.frame(new))  # type: ignore[arg-type]
        self.frames_removed()
        self.extensions()
        self.instances()
        ua = {(d.code, d.entity, d.role) for d in self.a.unknowns}
        for d in self.b.unknowns:
            if (d.code, d.entity, d.role) not in ua:
                self.diagnostics.append(d)
        ma = {(d.code, d.entity) for d in (*self.a.unknowns, *self.a.unsupported)}
        for d in self.b.unsupported:
            if (d.code, d.entity) not in ma:
                self.diagnostics.append(d)


# Poses -----------------------------------------------------------------------------------


def _chain(model: ResolvedModel, link: str) -> list[Joint]:
    """The joints from the root down to link."""
    parent = {j.child: j for j in model.joints}
    chain, seen = [], {link}
    while link in parent:
        joint = parent[link]
        chain.append(joint)
        link = joint.parent
        if link in seen:
            break
        seen.add(link)
    return list(reversed(chain))


def _fk_joints(model: ResolvedModel) -> dict[str, fk.Joint]:
    return {j.child: fk.Joint(name=j.name, type=j.type, parent=j.parent, child=j.child,
                              xyz=j.origin.xyz, rpy=j.origin.rpy, axis=j.axis or (1.0, 0.0, 0.0),
                              mimic=(j.mimic.joint, j.mimic.multiplier, j.mimic.offset)
                              if j.mimic else None)
            for j in model.joints}


def _link_of(model: ResolvedModel, name: str) -> str | None:
    frame = model.frame(name)
    if frame is not None:
        return frame.link
    return name if model.link(name) is not None else None


def _relative(base: fk.Pose, pose: fk.Pose) -> tuple[Vector3, fk.Matrix]:
    rb = _quat_matrix(base.quat)
    rt = _transpose(rb)
    p = fk._apply(rt, _sub(pose.xyz, base.xyz))
    return p, fk._mul(rt, _quat_matrix(pose.quat))


def _attribute(diff: _Diff, link_after: str) -> Attribution | None:
    kinematic = {"JOINT_ORIGIN_MOVED", "JOINT_ORIGIN_TURNED", "JOINT_AXIS_REVERSED",
                 "JOINT_AXIS_CHANGED", "JOINT_TYPE_CHANGED", "JOINT_RECONNECTED",
                 "JOINT_COUPLING_CHANGED"}
    by_joint: dict[str, Change] = {}
    for c in diff.changes:
        if c.kind == "joint" and c.code in kinematic and c.entity not in by_joint:
            by_joint[c.entity] = c
    back = {new: old for old, new in diff.joints.items()}
    for joint in _chain(diff.b, link_after):
        old = back.get(joint.name)
        if old is None:
            return Attribution(joint=joint.name, code="JOINT_ADDED", field=None)
        if old in by_joint:
            return Attribution(joint=old, code=by_joint[old].code, field=by_joint[old].field)
        if joint.mimic and joint.mimic.joint in back.values():
            source = next(o for o, n in diff.joints.items() if n == joint.mimic.joint)
            if source in by_joint:
                return Attribution(joint=source, code=by_joint[source].code,
                                   field=by_joint[source].field)
    return None


def _poses(diff: _Diff, configurations: Mapping[str, Mapping[str, float]],
           frames: Iterable[str], relative_to: str | None) -> list[PoseImpact]:
    a, b, tol = diff.a, diff.b, diff.tol
    ja, jb = _fk_joints(a), _fk_joints(b)
    loops = [m.name for m in (a, b) if len(m.joints) != len({j.child for j in m.joints})]
    found = []
    for config, values in configurations.items():
        values = dict(values)
        unknown_joints = sorted(k for k in values if a.joint(k) is None)
        mapped = {diff.joints[k]: v for k, v in values.items() if k in diff.joints}
        for name in frames:
            out: dict[str, Any] = {"configuration": config, "joints": values, "frame": name,
                                   "relative_to": relative_to}
            problems = []
            if unknown_joints:
                problems.append(Diagnostic(
                    code="ARGUMENT_JOINT_UNKNOWN", entity=", ".join(unknown_joints),
                    path=f"configurations.{config}",
                    message=f"the baseline has no joint {', '.join(unknown_joints)}"))
            unmapped = sorted(k for k in values if a.joint(k) is not None and
                              k not in diff.joints)
            if unmapped:
                problems.append(Diagnostic(
                    code="LINK_MATCH_UNCERTAIN", category="input", entity=", ".join(unmapped),
                    message=f"the joint {', '.join(unmapped)} has no counterpart in the "
                            "candidate", next_action="Pass a rename for it."))
            la = _link_of(a, name)
            # A named frame is compared only with its counterpart, never through its link.
            if a.frame(name) is not None:
                frame_b = diff.frames.get(name)
                lb = _link_of(b, frame_b) if frame_b else None
            else:
                lb = diff.links.get(la) if la is not None else None
            base_a = base_b = None
            if relative_to is not None:
                base_a = _link_of(a, relative_to)
                if a.frame(relative_to) is not None:
                    rb_name = diff.frames.get(relative_to)
                    base_b = _link_of(b, rb_name) if rb_name else None
                else:
                    base_b = diff.links.get(base_a) if base_a else None
            if la is None or lb is None or (relative_to and (base_a is None or base_b is None)):
                problems.append(Diagnostic(
                    code="FRAME_NOT_COMPARABLE", category="input", entity=name,
                    message=f"{name}{' or ' + relative_to if relative_to else ''} is not in "
                            "both models", next_action="Name a frame or link of the baseline "
                            "that the candidate has, or pass a rename."))
            if problems and (la is None or lb is None or unknown_joints or unmapped or
                             (relative_to and (base_a is None or base_b is None))):
                found.append(PoseImpact(status="unknown", diagnostics=tuple(problems), **out))
                continue
            if loops:
                found.append(PoseImpact(status="unknown", diagnostics=(Diagnostic(
                    code="KINEMATIC_LOOP_UNSUPPORTED", entity=", ".join(loops),
                    message="a link has two parents, so its pose has no single answer"),),
                    **out))
                continue
            try:
                pa, pb = fk.link_pose(ja, la, values), fk.link_pose(jb, lb, mapped)  # type: ignore[arg-type]
                if relative_to is not None:
                    fa = fk.link_pose(ja, base_a, values)  # type: ignore[arg-type]
                    fb = fk.link_pose(jb, base_b, mapped)  # type: ignore[arg-type]
            except fk.KinematicsError as error:
                found.append(PoseImpact(status="unknown", diagnostics=(Diagnostic(
                    code="KINEMATIC_POSE_UNKNOWN", entity=name, message=str(error)),), **out))
                continue
            delta = _sub(pb.xyz, pa.xyz)
            out.update(before_xyz_m=pa.xyz, after_xyz_m=pb.xyz, before_quat=pa.quat,
                       after_quat=pb.quat, delta_xyz_m=delta, distance_m=_norm(delta),
                       angle_rad=fk.angle_between(pa.quat, pb.quat))
            changed = out["distance_m"] > tol.position_m or out["angle_rad"] > tol.angle_rad
            if relative_to is not None:
                rel_pa, rel_ra = _relative(fa, pa)
                rel_pb, rel_rb = _relative(fb, pb)
                rel = _sub(rel_pb, rel_pa)
                out.update(relative_delta_xyz_m=rel, relative_distance_m=_norm(rel),
                           relative_angle_rad=_rotation_angle(rel_ra, rel_rb))
            attribution = _attribute(diff, lb) if changed and lb else None
            found.append(PoseImpact(status="changed" if changed else "unchanged",
                                    attributed_to=attribution, **out))
    return found


def _default_frames(model: ResolvedModel) -> list[str]:
    """The named frames, or else the links that have no child."""
    if model.frames:
        return [f.name for f in model.frames]
    parents = {j.parent for j in model.joints}
    return sorted(link.name for link in model.links if link.name not in parents)


def compare_models(before: ResolvedModel, after: ResolvedModel, *,
                   rename: Mapping[str, str] | None = None,
                   configurations: Mapping[str, Mapping[str, float]] | None = None,
                   frames: Iterable[str] | None = None, relative_to: str | None = None,
                   tolerances: Tolerances | None = None) -> ModelDiff:
    """The mechanical difference from before to after.

    rename maps baseline link, joint or frame names to the candidate's. configurations are
    named joint vectors (baseline names, rad or m; a joint not given is at zero) at which the
    poses of frames (named frames or links of the baseline; by default its named frames, or its
    leaf links) are compared, also relative to the frame relative_to if given.
    """
    tol = tolerances or Tolerances()
    diff = _Diff(before, after, tol, rename or {})
    diff.run()
    configurations = configurations if configurations is not None else {"zero": {}}
    poses = _poses(diff, configurations, list(frames) if frames is not None
                   else _default_frames(before), relative_to)
    changes = sorted(diff.changes, key=lambda c: (ORDER[c.kind], c.entity, c.role or "",
                                                  c.field or "", c.code))
    if before.identity.urdf_sha256 != after.identity.urdf_sha256 and not any(
            c.category in ("physical", "visual", "unknown", "representation") for c in changes):
        changes.insert(0, Change(code="TEXT_ONLY_CHANGED", category="formatting",
                                 affects=("text",), kind="model", entity=before.name,
                                 field="identity.urdf_sha256",
                                 before=before.identity.urdf_sha256,
                                 after=after.identity.urdf_sha256,
                                 message="the URDF text differs, but not what it describes"))
    counts: dict[str, int] = {}
    for c in changes:
        counts[c.category] = counts.get(c.category, 0) + 1
    unknown = any(c.category == "unknown" for c in changes) or any(
        p.status == "unknown" for p in poses) or any(
        d.code in ("ARGUMENT_RENAME_UNKNOWN", "LINK_MATCH_UNCERTAIN") for d in diff.diagnostics)
    mechanical = any(c.category in MECHANICAL for c in changes) or any(
        p.status == "changed" for p in poses)
    status: Status = "changed" if mechanical else "unknown" if unknown else "equivalent"
    body = {"before": before.identity, "after": after.identity, "tolerances": tol,
            "status": status, "complete": not unknown, "counts": dict(sorted(counts.items())),
            "matches": tuple(sorted(diff.matches, key=lambda m: (m.kind, m.before))),
            "changes": tuple(changes), "poses": tuple(poses),
            "diagnostics": tuple(diff.diagnostics)}
    draft = ModelDiff(digest="", **body)  # type: ignore[arg-type]
    return draft.model_copy(update={"digest": digest_of(
        draft.model_dump(mode="json", by_alias=True, exclude={"digest"}))})


def compare_urdf(before: str, after: str, *, before_digests: dict[str, str | None] | None = None,
                 after_digests: dict[str, str | None] | None = None,
                 digests: Callable[[str], dict[str, str | None]] | None = None,
                 **options: Any) -> ModelDiff:
    """compare_models of two URDF texts, read without ROS. A mesh without a digest is unread."""
    from rdsa.resolve import read_urdf

    da = before_digests if before_digests is not None else (digests(before) if digests else {})
    db = after_digests if after_digests is not None else (digests(after) if digests else {})
    return compare_models(read_urdf(before, digests=da), read_urdf(after, digests=db), **options)
