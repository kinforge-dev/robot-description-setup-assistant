"""ResolvedModel: the robot that an AssemblySpec resolves to, at full precision (#235).

Exporters read this, never the URDF text again, so that they cannot each read xacro, axes, mesh
scales and missing masses their own way. Unlike rdsa.assembly.semantics, which rounds for
comparison, nothing here is rounded: a tiny positive inertia stays positive.

Every physical value says where it comes from (``provenance``) apart from how far it can be
trusted (``confidence``). A number in a versioned file is ``sourced``, but it may still be a
placeholder: the 120 kg of the large pedestal is sourced and ``nominal``. Nothing here is ever
``measured`` unless a person says so for a value they supplied.

Version 1.1 (#471) only adds optional keys, so every 1.0 document reads as it was:

- ``Inertial.unknown`` names the numbers the source did not give. They hold 0 as a placeholder,
  which a reader must not take as a measured zero.
- ``Joint.defaults`` names the fields the source left out that hold the format's own default,
  such as an axis of 1 0 0 when a URDF joint has no <axis>.
- ``Joint.dynamics`` keeps the damping and friction of a URDF <dynamics>, each None if not given.
- ``relations`` holds what the kinematic tree cannot hold on an edge. The one kind so far is a
  loop closure: the joint that gives a link a second parent. In 1.x that joint also stays in
  ``joints``, as 1.0 had it, so a 1.0 reader sees the same model; ``tree_joints()`` leaves it out.

``read_model`` reads a document of any 1.x, refuses another major version, and refuses a
relation that names an entity the model does not have, with the exact path. A reader that cannot
hold a feature says so through the target's preflight (``kinematic.closed_loop``), with the ids
of the relations, and never drops it silently. docs/resolved-model.md has the field ownership
table and the feature inventory.
"""
from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Literal

from pydantic import Field, ValidationError

from .diagnostics import Contract, Diagnostic, DiagnosticError

SCHEMA = "rdsa.resolved-model"
MAJOR = 1
VERSION = "1.1"

Provenance = Literal["sourced", "user", "derived", "estimated", "unknown"]
# nominal: the source itself says it is a placeholder. datasheet: a published specification.
# unqualified: in a source, which says nothing about how it was found. measured: a person says
# they measured it (only for a user value).
Confidence = Literal["nominal", "datasheet", "unqualified", "measured"]
Vector3 = tuple[float, float, float]


class Origin(Contract):
    xyz: Vector3 = (0.0, 0.0, 0.0)
    rpy: Vector3 = (0.0, 0.0, 0.0)  # fixed-axis X, Y, Z, radians, as URDF


class Trace(Contract):
    """Where a value comes from."""

    provenance: Provenance
    confidence: Confidence | None = None
    source: str | None = Field(default=None, description="package@commit:file, or the input")
    formula: str | None = Field(default=None, description="For a derived or estimated value")
    note: str | None = None


class Inertial(Contract):
    mass_kg: float
    origin: Origin  # the frame of the centre of mass and of the inertia tensor, in the link
    # ixx, ixy, ixz, iyy, iyz, izz in kg m^2, about the centre of mass, in the origin's axes.
    inertia: tuple[float, float, float, float, float, float]
    trace: Trace
    override: Inertial | None = Field(default=None, description="A user's value, kept apart")
    unknown: tuple[str, ...] = Field(
        default=(), description="1.1: the values the source does not give, such as mass_kg or "
        "inertia.ixx. Each holds 0 as a placeholder, never a measured zero")


class Geometry(Contract):
    role: Literal["visual", "collision"]
    name: str | None = None
    shape: Literal["mesh", "box", "cylinder", "sphere", "capsule", "none"]
    origin: Origin
    uri: str | None = None  # of a mesh, as written
    scale: Vector3 | None = None
    size: dict[str, tuple[float, ...]] = Field(default_factory=dict)  # of a primitive, metres
    material: str | None = None
    asset_sha256: str | None = Field(default=None, description="None if not looked at")


class Link(Contract):
    name: str
    instance: str | None = None  # the AssemblySpec instance it belongs to
    inertial: Inertial | None = None
    geometry: tuple[Geometry, ...] = ()


class Limit(Contract):
    lower: float | None = None  # rad or m; None: not given (a continuous joint has none)
    upper: float | None = None
    effort: float | None = None  # N m or N
    velocity: float | None = None  # rad/s or m/s


class Mimic(Contract):
    joint: str
    multiplier: float = 1.0
    offset: float = 0.0


class Dynamics(Contract):
    """1.1: URDF <dynamics>. None where the source does not give it, never 0."""

    damping: float | None = None  # N s/m or N m s/rad
    friction: float | None = None  # N or N m


class Joint(Contract):
    name: str
    type: Literal["fixed", "revolute", "continuous", "prismatic", "floating", "planar"]
    parent: str
    child: str
    origin: Origin
    axis: Vector3 | None = None  # unit vector in the child frame; None for fixed
    limit: Limit | None = None
    mimic: Mimic | None = None
    instance: str | None = None
    trace: Trace
    dynamics: Dynamics | None = Field(default=None, description="1.1: damping and friction")
    defaults: tuple[str, ...] = Field(
        default=(), description="1.1: the fields the source left out that hold the format's "
        "declared default, such as axis (URDF: 1 0 0) or mimic.multiplier (1)")


class Frame(Contract):
    """A named frame: world, or <instance>.mount, <instance>.flange, <instance>.tcp."""

    name: str
    instance: str | None
    link: str
    # The pose in world with every joint at zero: x, y, z, then the rotation matrix by rows.
    pose_at_zero: tuple[float, ...]
    trace: Trace


class Quantity(Contract):
    value: float | None
    unit: str
    trace: Trace


class InstanceRecord(Contract):
    id: str
    part: str | None
    kind: str | None  # arm, end_effector, base
    package: str | None
    repository: str | None
    commit: str | None
    license: str | None
    pinned: str | None = Field(default=None, description="The revision the spec asked for")
    specifications: dict[str, Quantity] = Field(default_factory=dict)
    # An authored component (#297): its RobotDefinition identity, and each resolved link, joint
    # and frame name to "link:<id>", "joint:<id>" or "frame:<id>" of the definition.
    component: str | None = None
    entities: dict[str, str] = Field(default_factory=dict)


class Extension(Contract):
    """An element the model keeps but does not interpret, such as <gazebo> or <transmission>."""

    tag: str
    name: str | None
    xml: str


class Identity(Contract):
    """Separate identities: the same request can give another model when a source changes."""

    model_revision: str | None = Field(
        description="rdsa.assembly.revision of the URDF and meshes; None where a mesh was "
                    "not looked at, as assembly.json has it")
    recipe_sha256: str | None = Field(description="Of the canonical AssemblySpec")
    urdf_sha256: str = Field(description="Of the URDF text the model was read from")
    assets_sha256: str | None = Field(description="Of every mesh address and its content; "
                                                  "None if one was not read")
    resolver: str


class Relation(Contract):
    """1.1: a constraint that is not an edge of the kinematic tree.

    loop_closure: ``joint`` gives ``child`` a second parent, ``parent``. The tree reaches
    ``child`` through ``tree_joint``. The closing joint is kept whole in ``joints``.
    """

    id: str = Field(description="Stable: <kind>:<joint>")
    kind: Literal["loop_closure"]
    joint: str
    parent: str
    child: str
    tree_joint: str | None = Field(default=None, description="The tree's own parent joint of "
                                                             "child")
    trace: Trace


class ResolvedModel(Contract):
    schema_: Literal["rdsa.resolved-model"] = Field(default="rdsa.resolved-model",
                                                    alias="schema")
    version: str = VERSION
    name: str
    root: str = "world"
    identity: Identity
    instances: tuple[InstanceRecord, ...] = ()
    links: tuple[Link, ...]
    joints: tuple[Joint, ...]
    frames: tuple[Frame, ...] = ()
    extensions: tuple[Extension, ...] = ()
    relations: tuple[Relation, ...] = ()  # 1.1: what is not an edge of the tree
    unsupported: tuple[Diagnostic, ...] = ()  # kept in the input, not converted
    unknowns: tuple[Diagnostic, ...] = ()  # facts the model does not have
    snapshot: dict[str, Any] = Field(default_factory=dict, description="Mesh address to sha256")

    def link(self, name: str) -> Link | None:
        return next((link for link in self.links if link.name == name), None)

    def joint(self, name: str) -> Joint | None:
        return next((joint for joint in self.joints if joint.name == name), None)

    def frame(self, name: str) -> Frame | None:
        return next((frame for frame in self.frames if frame.name == name), None)

    def tree_joints(self) -> tuple[Joint, ...]:
        """The joints of the tree: every joint but those that close a loop."""
        closing = {r.joint for r in self.relations if r.kind == "loop_closure"}
        return tuple(joint for joint in self.joints if joint.name not in closing)

    def relation_problems(self) -> list[Diagnostic]:
        """Each relation that names a link or joint the model does not have, or a joint that
        does not join the links it says, with the exact path."""
        links = {link.name for link in self.links}
        joints = {joint.name: joint for joint in self.joints}
        found, seen = [], set()
        for i, relation in enumerate(self.relations):
            where = f"relations[{i}]"
            if relation.id in seen:
                found.append(Diagnostic(code="MODEL_RELATION_DUPLICATE", path=f"{where}.id",
                                        entity=relation.id, category="input",
                                        message=f"{where}: the id {relation.id} is used twice"))
            seen.add(relation.id)
            for role, name, names in (("joint", relation.joint, joints),
                                      ("tree_joint", relation.tree_joint, joints),
                                      ("parent", relation.parent, links),
                                      ("child", relation.child, links)):
                if name is not None and name not in names:
                    found.append(Diagnostic(
                        code="MODEL_RELATION_ENTITY_MISSING", path=f"{where}.{role}",
                        entity=relation.id, observed=name, category="input",
                        expected="joint" if names is joints else "link",
                        message=f"{where}.{role}: the model has no "
                                f"{'joint' if names is joints else 'link'} {name}",
                        next_action="Name an entity of the model, or remove the relation."))
            closing = joints.get(relation.joint)
            if closing is not None and (closing.parent, closing.child) != (relation.parent,
                                                                          relation.child):
                found.append(Diagnostic(
                    code="MODEL_RELATION_MISMATCH", path=f"{where}.joint", entity=relation.id,
                    observed=[closing.parent, closing.child], category="input",
                    expected=[relation.parent, relation.child],
                    message=f"{where}: joint {relation.joint} joins {closing.parent} to "
                            f"{closing.child}, not {relation.parent} to {relation.child}"))
        return found


def read_model(document: Mapping[str, Any]) -> ResolvedModel:
    """A ResolvedModel document of any 1.x. A 1.0 document has no relations, unknowns or
    defaults and reads as it was written. Another major version, a broken document or a
    relation to nowhere is refused with paths; nothing is guessed."""
    if not isinstance(document, Mapping):
        raise DiagnosticError([Diagnostic(code="MODEL_MALFORMED", category="input",
                                          message="a resolved model is a JSON object")])
    version = document.get("version", "1.0")
    major = str(version).split(".")[0]
    if not major.isdigit() or int(major) != MAJOR:
        raise DiagnosticError([Diagnostic(
            code="MODEL_UNSUPPORTED_VERSION", path="version", category="input",
            expected=f"{MAJOR}.x", observed=version,
            message=f"this reader takes a resolved model of version {MAJOR}.x",
            next_action="Read it with an RDSA that takes this version.")])
    try:
        model = ResolvedModel.model_validate(dict(document))
    except ValidationError as error:
        raise DiagnosticError([Diagnostic(
            code="MODEL_MALFORMED", category="input",
            path=".".join(str(part) for part in item["loc"]), message=item["msg"])
            for item in error.errors()]) from error
    problems = model.relation_problems()
    if problems:
        raise DiagnosticError(problems)
    return model
