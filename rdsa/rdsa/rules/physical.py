"""What a target needs of a robot's physics, link by link (#251).

A structurally valid robot can lack what dynamics needs. Which values are needed depends on what
a link is and on the target:

- a **frame** has no shape and no mass, such as a tool point or a flange: it needs nothing;
- a **fixed** link is held by the world through fixed joints only, such as a pedestal on the
  floor: no simulator moves it, so its mass never decides anything;
- a **dynamic** link moves. Links joined by fixed joints move as one rigid **group**, which every
  physics target merges, so a massless frame on a moving link is fine but the group as a whole
  needs a positive mass and an inertia that is positive in every direction.

Whether the root is held by the world (a fixed base) or free (a floating base) is a choice the
model must state: it changes which links are dynamic. Visualization (``ros_visual``) needs none of
the dynamics, and passing it certifies none: its dynamics check is always ``not_run``.

Values are never rounded here: a 10 g, 10 mm cube keeps 1.6667e-7 kg m^2. A value is kept with
where it comes from (rdsa.contracts.model.Trace): a source's own value, a user's override, or an
estimate a user asked for by name. An estimate needs the mass or a justified density, the
dimensions with their unit, and the assumptions; damping, friction, motor gains and drive limits
are never estimated.
"""
from __future__ import annotations

import math
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any, Literal

from rdsa.contracts.diagnostics import Check, CheckStatus, Contract, Diagnostic, DiagnosticError
from rdsa.contracts.model import (
    Confidence,
    Inertial,
    Joint,
    Link,
    Origin,
    Provenance,
    ResolvedModel,
    Trace,
)

Profile = Literal["ros_visual", "sdf", "mjcf", "isaac"]
Base = Literal["fixed", "floating"]
Role = Literal["world", "frame", "fixed", "dynamic"]
Need = Literal["required", "merged", "not_needed"]
State = Literal["valid", "missing", "invalid", "zero"]
Vector = tuple[float, float, float]
Matrix = tuple[Vector, Vector, Vector]

# Relative tolerance of the triangle inequality and of a negative principal moment: rounding in a
# source that writes 6 digits must not fail a valid tensor.
RELATIVE = 1e-6
# A link heavier than this is most likely in grams. And the density of the solid cube with the
# same mass and largest moment (m / (a^3), a = sqrt(6 I / m)) is denser than any metal when the
# mass is in grams, and thinner than air when the inertia is in kg mm^2. Only warnings: a 10 g,
# 10 mm cube is 10 000 kg/m^3, a 1 m rod of 1 kg about 3 kg/m^3.
MASS_SUSPECT_KG = 5000.0
DENSITY_KG_M3 = (1e-2, 1e5)
MOVING = ("revolute", "continuous", "prismatic", "floating", "planar")


@dataclass(frozen=True)
class Rule:
    id: Profile
    title: str
    dynamics: bool  # whether the target simulates the bodies
    missing: str  # what the runtime does with a moving body that has no mass
    required: tuple[str, ...]  # checks a verification of this profile needs


_STRUCTURE = ("root", "joints", "mimic", "geometry")
_DYNAMICS = ("units", "inertia", "bodies", "provenance")
PROFILES: dict[str, Rule] = {rule.id: rule for rule in (
    Rule("ros_visual", "ROS visualization (robot_state_publisher, RViz)", False,
         "nothing: it draws frames and shapes, and never uses a mass", _STRUCTURE),
    Rule("sdf", "SDF (Gazebo)", True,
         "the URDF to SDF conversion leaves a moving link without mass out, with what hangs "
         "below it", _STRUCTURE + _DYNAMICS),
    Rule("mjcf", "MJCF (MuJoCo)", True,
         "MuJoCo refuses to compile a moving body whose mass or inertia is not positive",
         _STRUCTURE + _DYNAMICS),
    Rule("isaac", "USD (Isaac Sim, PhysX)", True,
         "PhysX needs a positive mass and inertia on every articulation link; an importer's "
         "default density is not taken as a value", _STRUCTURE + _DYNAMICS),
)}


class BodyClass(Contract):
    """One link: what it is, what this profile needs of it, and what it has."""

    link: str
    role: Role
    group: str  # the link of the rigid group it moves with (itself if it is held by a joint)
    moves: bool  # below a moving joint, or the root of a floating base
    need: Need
    state: State  # of its own effective inertial
    provenance: Provenance | None = None  # of the effective inertial; None if it has none
    confidence: Confidence | None = None
    overridden: bool = False  # a user's or an estimated value stands in for the source's
    shapes: int = 0  # visual and collision geometry


class GroupMass(Contract):
    """The rigid group a moving joint carries, merged as a physics target merges it."""

    anchor: str
    links: tuple[str, ...]
    mass_kg: float
    principal_kg_m2: Vector  # about the group's centre of mass, smallest first
    centre_m: Vector  # in the anchor link's frame


class Audit(Contract):
    profile: Profile
    base: Base | None  # None: the model does not say, and the caller did not
    bodies: tuple[BodyClass, ...]
    groups: tuple[GroupMass, ...]
    checks: tuple[Check, ...]
    required: tuple[str, ...]

    @property
    def status(self) -> CheckStatus:
        from rdsa.contracts.diagnostics import overall

        return overall([c.model_copy(update={"required": c.id in self.required})
                        for c in self.checks])

    def body(self, link: str) -> BodyClass | None:
        return next((b for b in self.bodies if b.link == link), None)


# Small linear algebra, in plain Python ---------------------------------------------------------


def _mul(a: Matrix, b: Matrix) -> Matrix:
    return tuple(tuple(sum(a[i][k] * b[k][j] for k in range(3)) for j in range(3))
                 for i in range(3))  # type: ignore[return-value]


def _apply(m: Matrix, v: Vector) -> Vector:
    return tuple(sum(m[i][k] * v[k] for k in range(3)) for i in range(3))  # type: ignore


def _transpose(m: Matrix) -> Matrix:
    return tuple(tuple(m[j][i] for j in range(3)) for i in range(3))  # type: ignore


def rpy_matrix(rpy: Vector) -> Matrix:
    from rdsa.export.kinematics import rpy_matrix as rpy3

    return rpy3(*rpy)


def tensor(inertia: tuple[float, ...]) -> Matrix:
    ixx, ixy, ixz, iyy, iyz, izz = inertia
    return ((ixx, ixy, ixz), (ixy, iyy, iyz), (ixz, iyz, izz))


def rotate(inertia: Matrix, rotation: Matrix) -> Matrix:
    """The tensor in the outer frame: R I R^T."""
    return _mul(_mul(rotation, inertia), _transpose(rotation))


def principal(m: Matrix) -> Vector:
    """Eigenvalues of a symmetric 3x3 matrix, smallest first: cyclic Jacobi rotations, which
    stay exact to rounding where two moments are equal (the closed form loses 8 digits there)."""
    a = [list(row) for row in m]
    scale = max(abs(v) for row in a for v in row) or 1.0
    for _sweep in range(50):
        off = a[0][1] ** 2 + a[0][2] ** 2 + a[1][2] ** 2
        if off <= (1e-17 * scale) ** 2:
            break
        for p, q in ((0, 1), (0, 2), (1, 2)):
            if a[p][q] == 0:
                continue
            theta = (a[q][q] - a[p][p]) / (2 * a[p][q])
            t = math.copysign(1.0, theta) / (abs(theta) + math.sqrt(theta * theta + 1))
            c = 1 / math.sqrt(t * t + 1)
            s = t * c
            for k in range(3):  # columns p and q
                akp, akq = a[k][p], a[k][q]
                a[k][p], a[k][q] = c * akp - s * akq, s * akp + c * akq
            for k in range(3):  # rows p and q
                apk, aqk = a[p][k], a[q][k]
                a[p][k], a[q][k] = c * apk - s * aqk, s * apk + c * aqk
    return tuple(sorted((a[0][0], a[1][1], a[2][2])))  # type: ignore[return-value]


def box_inertia(mass_kg: float, x: float, y: float, z: float) -> tuple[float, ...]:
    """Of a solid box about its centre, its edges along the axes, in m."""
    return (mass_kg * (y * y + z * z) / 12, 0.0, 0.0, mass_kg * (x * x + z * z) / 12, 0.0,
            mass_kg * (x * x + y * y) / 12)


def cylinder_inertia(mass_kg: float, radius: float, length: float) -> tuple[float, ...]:
    """Of a solid cylinder about its centre, its axis along z, in m."""
    side = mass_kg * (3 * radius * radius + length * length) / 12
    return (side, 0.0, 0.0, side, 0.0, mass_kg * radius * radius / 2)


# The value that counts ----------------------------------------------------------------------


def effective(link: Link) -> Inertial | None:
    """A user's or an estimated value where there is one, else the source's; None where neither
    has one (a placeholder of an unknown source is not a value)."""
    inertial = link.inertial
    if inertial is None:
        return None
    if inertial.override is not None:
        return inertial.override
    return None if inertial.trace.provenance == "unknown" else inertial


def record(model: ResolvedModel) -> dict[str, Any]:
    """Per link, the source's value and the value that counts, each with its trace: what an
    exporter writes beside its output, so that an unknown and an estimate stay told apart
    after the numbers have gone into a format that cannot say where they come from."""
    links = {}
    for link in model.links:
        inertial = link.inertial
        source = None
        if inertial is not None and inertial.trace.provenance != "unknown":
            source = inertial.model_dump(mode="json", exclude={"override"})
        used = effective(link)
        links[link.name] = {
            "source": source,
            "effective": None if used is None else used.model_dump(mode="json",
                                                                   exclude={"override"}),
            "provenance": "unknown" if used is None else used.trace.provenance,
        }
    return {"schema": "rdsa.physical-record", "version": "1.0", "model": model.name,
            "links": links}


# What each link is -------------------------------------------------------------------------


def _children(model: ResolvedModel) -> dict[str, list[Joint]]:
    below: dict[str, list[Joint]] = {}
    for joint in model.joints:
        below.setdefault(joint.parent, []).append(joint)
    return below


def stated_base(model: ResolvedModel) -> Base | None:
    """What the model says about its root: a world link held by fixed joints is a fixed base; a
    floating joint from it is a floating base. A model without a world link does not say."""
    if model.root != "world":
        return None
    kinds = {j.type for j in model.joints if j.parent == "world"}
    if kinds == {"fixed"}:
        return "fixed"
    if "floating" in kinds:
        return "floating"
    return "fixed" if kinds else None


def _groups(model: ResolvedModel, base: Base | None) -> tuple[dict[str, str], dict[str, Role]]:
    """For each link, the link its rigid group hangs from, and its role (frame decided later).
    The root is a group of its own: held by the world, or dynamic with a floating base."""
    below = _children(model)
    anchor = {model.root: model.root}
    moving = {model.root: base == "floating" and model.root != "world"}
    todo = [model.root]
    while todo:
        top = todo.pop()
        for joint in below.get(top, []):
            if joint.child in anchor:
                continue
            if joint.type == "fixed":
                anchor[joint.child] = anchor[top]
                moving[joint.child] = moving[top]
            else:
                anchor[joint.child] = joint.child
                moving[joint.child] = True
            todo.append(joint.child)
    roles: dict[str, Role] = {}
    for name in anchor:
        if name == "world":
            roles[name] = "world"
        else:
            roles[name] = "dynamic" if moving[name] else "fixed"
    return anchor, roles


def _state(link: Link) -> State:
    used = effective(link)
    if used is None:
        return "missing"
    if _problems(link.name, used):
        return "invalid"
    if used.mass_kg == 0 and not any(used.inertia):
        return "zero"
    return "valid"


def _problems(name: str, inertial: Inertial) -> list[Diagnostic]:
    """What is wrong with one inertial, whatever the profile and the link's role."""
    found = []
    where: dict[str, Any] = dict(entity=name, role="inertial", evidence=inertial.trace.source)
    values = (inertial.mass_kg, *inertial.inertia, *inertial.origin.xyz, *inertial.origin.rpy)
    if not all(map(math.isfinite, values)):
        return [Diagnostic(code="INERTIAL_NOT_FINITE", observed=list(values), **where,
                           message=f"link {name} has a mass, centre of mass or inertia that "
                                   "is not a finite number",
                           next_action="Correct the source or give an override.")]
    if inertial.mass_kg < 0:
        found.append(Diagnostic(code="INERTIAL_MASS_NEGATIVE", observed=inertial.mass_kg,
                                unit="kg", message=f"link {name} has a negative mass", **where,
                                next_action="Correct the source or give an override."))
    moments = principal(tensor(inertial.inertia))
    scale = max(abs(m) for m in moments) or 1.0
    if inertial.mass_kg > 0 and max(abs(v) for v in inertial.inertia) == 0:
        found.append(Diagnostic(
            code="INERTIAL_TENSOR_ZERO", observed=list(inertial.inertia), unit="kg m^2",
            message=f"link {name} has {inertial.mass_kg} kg but an inertia of zero", **where,
            next_action="Give its inertia, or ask for an estimate from its shape by name."))
        return found
    if inertial.mass_kg == 0 and any(inertial.inertia):
        found.append(Diagnostic(code="INERTIAL_MASSLESS_TENSOR", unit="kg",
                                observed=list(inertial.inertia), **where,
                                message=f"link {name} has an inertia but no mass",
                                next_action="Give its mass or remove the inertia."))
    if moments[0] < -RELATIVE * scale:
        found.append(Diagnostic(
            code="INERTIAL_NOT_POSITIVE", observed=list(moments), unit="kg m^2", **where,
            message=f"link {name} has a negative principal moment {moments[0]:.6g} kg m^2",
            next_action="Correct the signs of the products of inertia, or the source."))
    elif moments[2] > moments[0] + moments[1] + RELATIVE * scale:
        found.append(Diagnostic(
            code="INERTIAL_TRIANGLE_INEQUALITY", observed=list(moments), unit="kg m^2", **where,
            expected=f"the largest principal moment <= the sum of the other two "
                     f"({moments[0] + moments[1]:.6g})",
            message=f"link {name} has principal moments {', '.join(f'{m:.6g}' for m in moments)}"
                    " kg m^2: no rigid body has them",
            next_action="Correct the source, or give a measured override."))
    return found


def _units(name: str, inertial: Inertial) -> list[Diagnostic]:
    """Values that are probably in the wrong unit: warnings, never changed."""
    found = []
    where: dict[str, Any] = dict(entity=name, role="inertial", severity="warning",
                                 evidence=inertial.trace.source)
    if inertial.mass_kg > MASS_SUSPECT_KG:
        found.append(Diagnostic(code="INERTIAL_UNIT_SUSPECT", observed=inertial.mass_kg,
                                unit="kg", message=f"link {name} weighs {inertial.mass_kg} kg: "
                                "is the source in grams?", **where,  # type: ignore[arg-type]
                                next_action="Check the unit of the source; URDF is in kg."))
    if inertial.mass_kg > 0:
        largest = max(principal(tensor(inertial.inertia)))
        if largest > 0:
            side = math.sqrt(6 * largest / inertial.mass_kg)
            density = inertial.mass_kg / side ** 3
            if not DENSITY_KG_M3[0] <= density <= DENSITY_KG_M3[1]:
                found.append(Diagnostic(
                    code="INERTIAL_UNIT_SUSPECT", observed=density, unit="kg/m^3",
                    expected=list(DENSITY_KG_M3), **where,  # type: ignore[arg-type]
                    message=f"link {name}: {inertial.mass_kg} kg with a largest moment of "
                            f"{largest:.3g} kg m^2 is a solid {side:.3g} m cube of "
                            f"{density:.3g} kg/m^3: is the mass in grams or the inertia in "
                            "kg mm^2?",
                    next_action="Check the units of the source; URDF is in kg and kg m^2."))
    return found


def merge(model: ResolvedModel, links: Iterable[str], anchor: str) -> GroupMass:
    """Mass, centre and principal moments of links joined by fixed joints, in anchor's frame."""
    parent = {j.child: j for j in model.joints}
    members = list(links)
    total, weighted, parts = 0.0, [0.0, 0.0, 0.0], []
    for name in members:
        link = model.link(name)
        used = effective(link) if link is not None else None
        if used is None or used.mass_kg <= 0:
            continue
        rotation, position = ((1.0, 0.0, 0.0), (0.0, 1.0, 0.0), (0.0, 0.0, 1.0)), (0.0, 0.0, 0.0)
        current = name
        while current != anchor:  # the fixed joints up to the anchor, innermost last
            joint = parent[current]
            local = rpy_matrix(joint.origin.rpy)
            position = tuple(a + b for a, b in zip(joint.origin.xyz, _apply(local, position),
                                                   strict=True))  # type: ignore[assignment]
            rotation = _mul(local, rotation)
            current = joint.parent
        centre = tuple(a + b for a, b in zip(position, _apply(rotation, used.origin.xyz),
                                             strict=True))
        turn = _mul(rotation, rpy_matrix(used.origin.rpy))
        parts.append((used.mass_kg, centre, rotate(tensor(used.inertia), turn)))
        total += used.mass_kg
        weighted = [w + used.mass_kg * c for w, c in zip(weighted, centre, strict=True)]
    if total <= 0:
        return GroupMass(anchor=anchor, links=tuple(members), mass_kg=0.0,
                         principal_kg_m2=(0.0, 0.0, 0.0), centre_m=(0.0, 0.0, 0.0))
    com = tuple(w / total for w in weighted)
    summed = [[0.0] * 3 for _ in range(3)]
    for mass, centre, inertia in parts:
        d = [c - g for c, g in zip(centre, com, strict=True)]
        dd = sum(v * v for v in d)
        for i in range(3):
            for j in range(3):
                summed[i][j] += inertia[i][j] + mass * ((dd if i == j else 0.0) - d[i] * d[j])
    return GroupMass(anchor=anchor, links=tuple(members), mass_kg=total,
                     principal_kg_m2=principal(tuple(map(tuple, summed))),  # type: ignore
                     centre_m=com)  # type: ignore[arg-type]


# The checks ---------------------------------------------------------------------------------


def _check(check_id: str, diagnostics: list[Diagnostic], summary: str,
           status: CheckStatus | None = None) -> Check:
    if status is None:
        status = "fail" if any(d.severity == "error" for d in diagnostics) else "pass"
    return Check(id=check_id, status=status, summary=summary, diagnostics=tuple(diagnostics))


def _root_check(model: ResolvedModel, rule: Rule, base: Base | None,
                given: Base | None) -> Check:
    stated = stated_base(model)
    found = []
    if given is not None and stated is not None and given != stated:
        found.append(Diagnostic(
            code="KINEMATIC_ROOT_CONFLICT", entity=model.root, expected=stated, observed=given,
            message=f"the model holds its root as a {stated} base, the request asks for "
                    f"a {given} one", next_action="Change the joint from world, or the request."))
    if base is None:
        found.append(Diagnostic(
            code="KINEMATIC_ROOT_UNSTATED", entity=model.root,
            severity="error" if rule.dynamics else "info",
            message=f"the root {model.root} is not held by a world link and the request does not "
                    "say whether it is fixed or floating",
            next_action="Say base='fixed' or base='floating', or mount it on world."))
    summary = f"base {base or 'unstated'}: " + (
        "the root's group is held by the world; only links below a moving joint need mass"
        if base == "fixed" else "the root moves and needs mass like any moving link"
        if base == "floating" else "which links move is not known")
    return _check("root", found, summary)


def _joint_check(model: ResolvedModel) -> Check:
    found = []
    for joint in model.joints:
        where: dict[str, Any] = dict(entity=joint.name, evidence=joint.trace.source)
        if joint.axis is not None and joint.type in MOVING and not any(joint.axis):
            found.append(Diagnostic(code="JOINT_AXIS_ZERO", observed=list(joint.axis), **where,
                                    message=f"joint {joint.name} has an axis of length zero"))
        limit = joint.limit
        if joint.type in ("revolute", "prismatic"):
            if limit is None or limit.lower is None or limit.upper is None:
                found.append(Diagnostic(code="JOINT_LIMIT_MISSING", **where,
                                        message=f"{joint.type} joint {joint.name} has no lower "
                                                "and upper limit",
                                        next_action="Give its range, or make it continuous."))
            elif limit.lower > limit.upper:
                found.append(Diagnostic(code="JOINT_LIMIT_INVERTED", **where,
                                        expected="lower <= upper",
                                        observed=[limit.lower, limit.upper],
                                        unit="rad" if joint.type == "revolute" else "m",
                                        message=f"joint {joint.name} has lower > upper"))
        if limit is not None:
            for key in ("effort", "velocity"):
                value = getattr(limit, key)
                if value is not None and value < 0:
                    found.append(Diagnostic(code="JOINT_LIMIT_NEGATIVE", observed=value,
                                            path=f"limit.{key}", **where,
                                            message=f"joint {joint.name} has a negative {key}"))
    moving = sum(j.type in MOVING for j in model.joints)
    return _check("joints", found, f"{len(model.joints)} joints, {moving} moving")


def _mimic_check(model: ResolvedModel) -> Check:
    found = []
    joints = {j.name: j for j in model.joints}
    mimics = [j for j in model.joints if j.mimic is not None]
    for joint in mimics:
        mimic = joint.mimic
        assert mimic is not None
        where: dict[str, Any] = dict(entity=joint.name, evidence=joint.trace.source)
        source = joints.get(mimic.joint)
        if source is None:
            found.append(Diagnostic(code="JOINT_MIMIC_UNKNOWN", observed=mimic.joint, **where,
                                    message=f"joint {joint.name} mimics {mimic.joint}, which "
                                            "is not a joint of the model"))
            continue
        if source.type not in MOVING:
            found.append(Diagnostic(code="JOINT_MIMIC_FIXED", observed=source.type, **where,
                                    message=f"joint {joint.name} mimics the fixed joint "
                                            f"{source.name}"))
        if source.mimic is not None:
            found.append(Diagnostic(code="JOINT_MIMIC_CHAIN", severity="warning",
                                    observed=source.mimic.joint, **where,
                                    message=f"joint {joint.name} mimics {source.name}, which "
                                            "mimics another joint: not every runtime follows "
                                            "a chain", next_action="Mimic the driving joint."))
        if not math.isfinite(mimic.multiplier) or mimic.multiplier == 0:
            found.append(Diagnostic(code="JOINT_MIMIC_MULTIPLIER", observed=mimic.multiplier,
                                    **where, message=f"joint {joint.name} has a multiplier of "
                                                     f"{mimic.multiplier}"))
            continue
        a, b = source.limit, joint.limit
        if (a is not None and b is not None and a.lower is not None and a.upper is not None
                and b.lower is not None and b.upper is not None
                and source.type != "continuous"):
            ends = sorted(v * mimic.multiplier + mimic.offset for v in (a.lower, a.upper))
            slack = 1e-6 * max(1.0, *map(abs, ends))
            if ends[0] < b.lower - slack or ends[1] > b.upper + slack:
                found.append(Diagnostic(
                    code="JOINT_MIMIC_RANGE", severity="warning", **where,
                    expected=[b.lower, b.upper], observed=ends,
                    message=f"{source.name} over its range drives {joint.name} to "
                            f"{ends[0]:.6g}..{ends[1]:.6g}, beyond its own limits",
                    next_action="A runtime that enforces both limits stops the coupling "
                                "short; check the multiplier and both ranges."))
    return _check("mimic", found, f"{len(mimics)} mimic joints")


def _geometry_check(model: ResolvedModel) -> Check:
    found = []
    count = 0
    for link in model.links:
        for geometry in link.geometry:
            count += 1
            where: dict[str, Any] = dict(entity=link.name, role=f"{geometry.role} {geometry.shape}")
            if geometry.scale is not None and not all(
                    math.isfinite(s) and s > 0 for s in geometry.scale):
                found.append(Diagnostic(code="MESH_SCALE_INVALID", observed=list(geometry.scale),
                                        **where, message=f"link {link.name} has a mesh scale "
                                                         "that is not positive",
                                        next_action="Mirrored or flat meshes are not "
                                                    "supported; correct the scale."))
            for key, values in geometry.size.items():
                if not all(math.isfinite(v) and v > 0 for v in values):
                    found.append(Diagnostic(code="URDF_SHAPE_SIZE_INVALID", observed=list(values),
                                            path=key, unit="m", **where,
                                            message=f"link {link.name} has a {geometry.shape} "
                                                    f"whose {key} is not positive"))
    return _check("geometry", found, f"{count} shapes")


def audit(model: ResolvedModel, profile: str, *, base: Base | None = None,
          actuated: bool = False) -> Audit:
    """What profile needs of each link and whether the model has it.

    base: fixed or floating, where the model has no world link to say it. actuated: the caller
    wants the joints driven; then each driven joint needs its effort and velocity limits, and
    the gains, damping and friction are reported unknown, never made up.
    """
    rule = PROFILES.get(profile)
    if rule is None:
        raise DiagnosticError([Diagnostic(code="TARGET_PROFILE_UNKNOWN", observed=profile,
                                          expected=sorted(PROFILES),
                                          message=f"there is no physics profile {profile}")])
    used_base = stated_base(model) or base
    anchors, roles = _groups(model, used_base)
    bodies = []
    for link in model.links:
        role = roles.get(link.name, "dynamic")  # a link not reached is reported by the tree
        moves = role == "dynamic"
        has = effective(link)
        if role != "world" and not link.geometry and has is None:
            role = "frame"
        need: Need = "not_needed"
        if rule.dynamics and moves:
            need = "required" if link.geometry else "merged"
        bodies.append(BodyClass(
            link=link.name, role=role, group=anchors.get(link.name, link.name), moves=moves,
            need=need,
            state=_state(link), provenance=has.trace.provenance if has else None,
            confidence=has.trace.confidence if has else None,
            overridden=bool(link.inertial and link.inertial.override is not None),
            shapes=len(link.geometry)))

    checks = [_root_check(model, rule, used_base, base), _joint_check(model),
              _mimic_check(model), _geometry_check(model)]
    groups: list[GroupMass] = []
    if not rule.dynamics:
        invalid = [d.model_copy(update={"severity": "warning"})
                   for link in model.links if (has := effective(link)) is not None
                   for d in _problems(link.name, has)]
        checks.append(Check(id="dynamics", status="not_run", summary=(
            f"{rule.title} does not use masses: this profile certifies no dynamics"),
            diagnostics=(Diagnostic(code="INERTIAL_NOT_CERTIFIED", severity="info",
                                    message="a visualization pass says nothing about mass, "
                                            "inertia or actuators",
                                    next_action="Audit for sdf, mjcf or isaac to check "
                                                "dynamics."), *invalid)))
    else:
        checks += _dynamics(model, rule, bodies, anchors, groups)
    checks.append(_actuators(model, actuated, rule))
    required = rule.required + (("actuators",) if actuated else ())
    return Audit(profile=rule.id, base=used_base, bodies=tuple(bodies), groups=tuple(groups),
                 checks=tuple(checks), required=required)


def _dynamics(model: ResolvedModel, rule: Rule, bodies: list[BodyClass],
              anchors: dict[str, str], groups: list[GroupMass]) -> list[Check]:
    units, inertia, merged, provenance = [], [], [], []
    by_link = {b.link: b for b in bodies}
    for link in model.links:
        has = effective(link)
        body = by_link[link.name]
        if has is None:
            if body.moves and link.geometry:
                merged.append(Diagnostic(
                    code="INERTIAL_MISSING", severity="warning", entity=link.name,
                    role="inertial", message=f"moving link {link.name} has shapes but no mass: "
                                             "its group is lighter than the robot",
                    next_action="Give its mass and inertia, or ask for an estimate by name."))
            continue
        moving = body.moves
        for d in _problems(link.name, has):
            inertia.append(d if moving else d.model_copy(update={"severity": "warning"}))
        units += _units(link.name, has)
        trace = has.trace
        if trace.provenance == "estimated":
            provenance.append(Diagnostic(
                code="INERTIAL_ESTIMATED", severity="warning", entity=link.name, role="inertial",
                evidence=trace.formula, message=f"link {link.name} has an estimate: {trace.note}",
                next_action="Replace it with a measured or published value when there is one."))
        elif trace.confidence == "nominal" and moving:
            provenance.append(Diagnostic(
                code="INERTIAL_NOMINAL", severity="warning", entity=link.name, role="inertial",
                evidence=trace.source, message=f"link {link.name} has a placeholder value "
                                               f"({trace.note or 'nominal'})",
                next_action="Give the real value as an override."))
    members: dict[str, list[str]] = {}
    for body in bodies:
        if body.moves:
            members.setdefault(anchors.get(body.link, body.link), []).append(body.link)
    for anchor, links in sorted(members.items()):
        group = merge(model, links, anchor)
        groups.append(group)
        smallest = group.principal_kg_m2[0]
        if group.mass_kg <= 0 or smallest <= 0:
            missing = [n for n in links if effective(model.link(n)) is None]  # type: ignore
            merged.append(Diagnostic(
                code="INERTIAL_REQUIRED", entity=anchor, role="inertial",
                observed={"mass_kg": group.mass_kg, "principal_kg_m2": list(
                    group.principal_kg_m2)}, expected="a positive mass and principal moments",
                path=",".join(links),
                message=f"the moving group of {anchor} ({len(links)} links) has "
                        + ("no mass" if group.mass_kg <= 0 else
                           f"a principal moment of {smallest:.3g} kg m^2")
                        + f"; {rule.missing}",
                next_action=("Give the mass and inertia of " + ", ".join(missing[:5])
                             if missing else "Correct the inertia of " + anchor)
                            + ", or ask for an estimate from a shape by name."))
    dynamic = sum(b.moves for b in bodies)
    return [
        _check("units", units, "values that look like grams or millimetres are warned about"),
        _check("inertia", inertia, f"{sum(effective(x) is not None for x in model.links)} "
                                   "inertials checked: finite, positive, triangle inequality"),
        _check("bodies", merged, f"{len(groups)} moving groups of {dynamic} links, merged over "
                                 "fixed joints as the target merges them"),
        _check("provenance", provenance, "estimates and placeholders are named"),
    ]


def _actuators(model: ResolvedModel, actuated: bool, rule: Rule) -> Check:
    driven = [j for j in model.joints if j.type in MOVING and j.mimic is None]
    if not actuated:
        return Check(id="actuators", status="not_run", required=False,
                     summary="no actuation was asked for; nothing about drives is claimed")
    found = []
    for joint in driven:
        limit = joint.limit
        for key in ("effort", "velocity"):
            value = getattr(limit, key) if limit is not None else None
            if not value or value <= 0:
                found.append(Diagnostic(
                    code="JOINT_DRIVE_LIMIT_MISSING", entity=joint.name, path=f"limit.{key}",
                    message=f"joint {joint.name} has no positive {key} limit to drive it with",
                    next_action="Give the value from the data sheet; RDSA does not make one up."))
    if found:
        return _check("actuators", found, f"{len(driven)} driven joints")
    return Check(id="actuators", status="unknown", summary=(
        f"{len(driven)} driven joints have effort and velocity limits; gains, damping and "
        "friction are not in the sources and are not made up"),
        diagnostics=(Diagnostic(code="JOINT_DRIVE_GAINS_UNKNOWN", severity="warning",
                                message="the sources give no gains, damping or friction",
                                next_action=f"Give them for {rule.title}, or accept that the "
                                            "drives are not checked."),))


def check_model(model: ResolvedModel, profile: str, *, base: Base | None = None,
                actuated: bool = False) -> list[Check]:
    """The checks of audit(), each marked required as the profile needs it."""
    found = audit(model, profile, base=base, actuated=actuated)
    return [c.model_copy(update={"required": c.id in found.required}) for c in found.checks]


# Estimates a user asks for ---------------------------------------------------------------------

UNITS = {"m": 1.0, "cm": 0.01, "mm": 0.001}


def estimate_inertial(model: ResolvedModel, link: str, *, shape: Literal["box", "cylinder"],
                      dimensions: dict[str, float], unit: str = "m",
                      mass_kg: float | None = None, density_kg_m3: float | None = None,
                      justification: str | None = None, assumptions: str,
                      opt_in: bool = False, origin: Origin | None = None) -> ResolvedModel:
    """A box (x, y, z) or cylinder (radius, length along z) estimate for one link, kept as an
    override beside the source's value. Only when asked for by name (opt_in), with the mass or
    a density and why it holds, and the assumptions: never a default."""

    def refuse(code: str, message: str, **more: Any) -> DiagnosticError:
        return DiagnosticError([Diagnostic(code=code, entity=link, role="inertial",
                                           category="input", message=message, **more)])

    if not opt_in:
        raise refuse("INERTIAL_ESTIMATE_NOT_ALLOWED", "an estimate is made only when asked for",
                     next_action="Pass opt_in=True to accept a shape estimate for this link.")
    found = model.link(link)
    if found is None:
        raise refuse("LINK_NOT_FOUND", f"the model has no link {link}")
    if unit not in UNITS:
        raise refuse("INERTIAL_ESTIMATE_UNIT", f"the unit {unit} is not one of m, cm, mm",
                     expected=sorted(UNITS), observed=unit)
    if not assumptions.strip():
        raise refuse("INERTIAL_ESTIMATE_ASSUMPTIONS", "an estimate states its assumptions")
    keys = ("x", "y", "z") if shape == "box" else ("radius", "length")
    if sorted(dimensions) != sorted(keys):
        raise refuse("INERTIAL_ESTIMATE_DIMENSIONS", f"a {shape} needs {', '.join(keys)}",
                     expected=list(keys), observed=sorted(dimensions))
    metres = {k: dimensions[k] * UNITS[unit] for k in keys}
    if not all(math.isfinite(v) and v > 0 for v in metres.values()):
        raise refuse("INERTIAL_ESTIMATE_DIMENSIONS", "dimensions are positive finite numbers",
                     observed=dimensions)
    volume = (metres["x"] * metres["y"] * metres["z"] if shape == "box"
              else math.pi * metres["radius"] ** 2 * metres["length"])
    if (mass_kg is None) == (density_kg_m3 is None):
        raise refuse("INERTIAL_ESTIMATE_MASS", "give the mass or a density, one of them")
    if density_kg_m3 is not None:
        if not (justification and justification.strip()):
            raise refuse("INERTIAL_ESTIMATE_DENSITY", "a density needs a reason it holds",
                         next_action="Say what the part is made of and how full it is.")
        if not (math.isfinite(density_kg_m3) and density_kg_m3 > 0):
            raise refuse("INERTIAL_ESTIMATE_DENSITY", "a density is positive", unit="kg/m^3",
                         observed=density_kg_m3)
        mass = density_kg_m3 * volume
        basis = f"mass {mass:.6g} kg = density {density_kg_m3} kg/m^3 ({justification}) x " \
                f"volume {volume:.6g} m^3"
    else:
        assert mass_kg is not None
        if not (math.isfinite(mass_kg) and mass_kg > 0):
            raise refuse("INERTIAL_ESTIMATE_MASS", "a mass is positive", unit="kg",
                         observed=mass_kg)
        mass = float(mass_kg)
        basis = f"mass {mass} kg given"
    if shape == "box":
        inertia = box_inertia(mass, metres["x"], metres["y"], metres["z"])
        formula = "solid box: ixx = m(y^2+z^2)/12, iyy = m(x^2+z^2)/12, izz = m(x^2+y^2)/12"
    else:
        inertia = cylinder_inertia(mass, metres["radius"], metres["length"])
        formula = "solid cylinder along z: ixx = iyy = m(3r^2+l^2)/12, izz = m r^2/2"
    given = ", ".join(f"{k} {dimensions[k]} {unit}" for k in keys)
    value = Inertial(mass_kg=mass, inertia=inertia,  # type: ignore[arg-type]
                     origin=origin or (found.inertial.origin if found.inertial else Origin()),
                     trace=Trace(provenance="estimated", formula=formula,
                                 source=f"{basis}; {given}", note=assumptions.strip()))
    if found.inertial is None:
        new = found.model_copy(update={"inertial": Inertial(
            mass_kg=0.0, inertia=(0.0,) * 6, origin=Origin(),  # type: ignore[arg-type]
            trace=Trace(provenance="unknown", note="the source has none"), override=value)})
    else:
        new = found.model_copy(update={"inertial": found.inertial.model_copy(
            update={"override": value})})
    return model.model_copy(update={"links": tuple(new if x.name == link else x
                                                   for x in model.links)})
