"""ResolvedModel: the robot that an AssemblySpec resolves to, at full precision (#235).

Exporters read this, never the URDF text again, so that they cannot each read xacro, axes, mesh
scales and missing masses their own way. Unlike rdsa.assembly.semantics, which rounds for
comparison, nothing here is rounded: a tiny positive inertia stays positive.

Every physical value says where it comes from (``provenance``) apart from how far it can be
trusted (``confidence``). A number in a versioned file is ``sourced``, but it may still be a
placeholder: the 120 kg of the large pedestal is sourced and ``nominal``. Nothing here is ever
``measured`` unless a person says so for a value they supplied.
"""
from __future__ import annotations

from typing import Any, Literal

from pydantic import Field

from .diagnostics import Contract, Diagnostic

SCHEMA = "rdsa.resolved-model"
VERSION = "1.0"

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
    unsupported: tuple[Diagnostic, ...] = ()  # kept in the input, not converted
    unknowns: tuple[Diagnostic, ...] = ()  # facts the model does not have
    snapshot: dict[str, Any] = Field(default_factory=dict, description="Mesh address to sha256")

    def link(self, name: str) -> Link | None:
        return next((link for link in self.links if link.name == name), None)

    def joint(self, name: str) -> Joint | None:
        return next((joint for joint in self.joints if joint.name == name), None)

    def frame(self, name: str) -> Frame | None:
        return next((frame for frame in self.frames if frame.name == name), None)
