"""AssemblySpec: what a user asks for, before any model exists (#234).

``assembly.json`` version 1 describes a result: the parts from the floor up, offsets in mm and
degrees and a separate turn. An AssemblySpec describes the request: instances with stable ids,
each placed in a named attachment frame of its parent by a transform in metres and radians.
docs/assembly-spec.md explains both and how one becomes the other.

Conventions of version 1.x of the spec:

- ``transform`` is the pose of the child's mount frame in the parent's attachment frame (in
  ``world`` for an instance without a parent). Translation in metres.
- ``rpy_rad`` is roll, pitch and yaw in radians about the fixed X, then Y, then Z axes of the
  parent frame, as URDF ``<origin rpy>``: R = Rz(yaw) Ry(pitch) Rx(roll).
- ``quaternion_xyzw`` is the same rotation as x, y, z, w (Hamilton, unit length). Give either or
  both; both must be the same rotation.
- Every number is finite. Nothing has a default that places a part: an instance needs its
  transform written out, even when it is zero.

Version policy: a reader takes every 1.x and refuses another major version. A minor version only
adds optional keys; it never changes the meaning of one.
"""
from __future__ import annotations

import math
from collections.abc import Iterable, Mapping
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from .diagnostics import Diagnostic

SCHEMA = "rdsa.assembly-spec"
VERSION = "1.0"
MAJOR = 1
# A rotation given two ways agrees to this angle, in radians, and a quaternion is of unit length
# to this.
ANGLE_TOLERANCE = 1e-9
UNIT_TOLERANCE = 1e-6
# Round trips through assembly.json v1 keep metres and radians to these.
TRANSLATION_TOLERANCE_M = 1e-12
ROTATION_TOLERANCE_RAD = 1e-12
ID_PATTERN = r"^[a-z][a-z0-9_]*$"
# The frames every catalog part has, by kind. A part names more in "frames".
MOUNT, FLANGE, TCP = "mount", "flange", "tcp"
# What a placement looks like, for diagnostics about one that is missing or has no rotation.
TRANSFORM_SHAPE = {"translation_m": "[x, y, z] in metres",
                   "rpy_rad": "[roll, pitch, yaw] in radians, or quaternion_xyzw [x, y, z, w]"}
TRANSFORM_ACTION = ("Write the transform out, even when it is zero: translation_m in metres and "
                    "the rotation as rpy_rad or quaternion_xyzw.")


class Spec(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)


class Transform(Spec):
    translation_m: tuple[float, float, float]
    rpy_rad: tuple[float, float, float] | None = None
    quaternion_xyzw: tuple[float, float, float, float] | None = None

    @model_validator(mode="after")
    def _rotation(self) -> Transform:
        if self.rpy_rad is None and self.quaternion_xyzw is None:
            raise ValueError("give the rotation as rpy_rad or quaternion_xyzw")
        if self.quaternion_xyzw is not None:
            norm = math.sqrt(sum(v * v for v in self.quaternion_xyzw))
            if abs(norm - 1) > UNIT_TOLERANCE:
                raise ValueError(f"quaternion_xyzw has length {norm:.9g}, not 1")
        if self.rpy_rad is not None and self.quaternion_xyzw is not None:
            angle = rotation_angle(quaternion(self.rpy_rad), self.quaternion_xyzw)
            if angle > ANGLE_TOLERANCE:
                raise ValueError(f"rpy_rad and quaternion_xyzw differ by {angle:.9g} rad")
        return self

    def rpy(self) -> tuple[float, float, float]:
        if self.rpy_rad is not None:
            return self.rpy_rad
        assert self.quaternion_xyzw is not None
        return rpy(self.quaternion_xyzw)


class CatalogSource(Spec):
    kind: Literal["catalog"] = "catalog"
    part: str = Field(description="Catalog id, such as ur10e")
    revision: str | None = Field(default=None, description="Commit of the part's package")


class LocalSource(Spec):
    kind: Literal["local"] = "local"
    handle: str = Field(description="A local asset handle from an import (#249)")
    revision: str | None = None


class Attachment(Spec):
    instance: str
    frame: str = Field(description="Named frame of the parent, such as flange")


class Frame(Spec):
    """A named frame of an instance, from its mount frame."""

    link: str | None = Field(default=None, description="Link that carries it, if known")
    transform: Transform


class Instance(Spec):
    id: str = Field(pattern=ID_PATTERN)
    source: CatalogSource | LocalSource = Field(discriminator="kind")
    parent: Attachment | None = Field(default=None, description="None: placed in world")
    transform: Transform
    frames: dict[str, Frame] = Field(default_factory=dict)
    prefix: str | None = Field(default=None, pattern=r"^[a-z0-9_]*$", max_length=64,
                               description=(
        "An authored component's names (#581): every link, joint and frame is <prefix><id>, "
        "such as j1 and link_1 with the prefix empty. None: <component id>_. Its mount link "
        "and joints keep <component id>_ after the prefix, so that two components never share "
        "them. A catalog or imported part keeps its own names"))


class Task(Spec):
    """What the assembly has to do. Not mechanical structure: it never moves a part."""

    min_rated_payload_kg: float | None = Field(default=None, ge=0)
    min_reach_mm: float | None = Field(default=None, ge=0)
    workpiece_mass_kg: float | None = Field(default=None, ge=0)
    notes: str = ""


class Output(Spec):
    profile: str = Field(description="Exporter id, such as ros2_description")
    options: dict[str, Any] = Field(default_factory=dict)


class AssemblySpec(Spec):
    schema_: Literal["rdsa.assembly-spec"] = Field(default="rdsa.assembly-spec", alias="schema")
    version: str = Field(default=VERSION, pattern=r"^1\.\d+$")
    id: str | None = Field(default=None, pattern=ID_PATTERN)
    instances: tuple[Instance, ...] = Field(min_length=1)
    task: Task | None = None
    outputs: tuple[Output, ...] = ()

    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False,
                              populate_by_name=True)

    def dump(self) -> dict[str, Any]:
        return self.model_dump(mode="json", by_alias=True, exclude_none=True)


# Rotations ---------------------------------------------------------------------------------


def quaternion(rpy_rad: Iterable[float]) -> tuple[float, float, float, float]:
    """x, y, z, w of a fixed-axis roll, pitch, yaw."""
    roll, pitch, yaw = rpy_rad
    cr, sr = math.cos(roll / 2), math.sin(roll / 2)
    cp, sp = math.cos(pitch / 2), math.sin(pitch / 2)
    cy, sy = math.cos(yaw / 2), math.sin(yaw / 2)
    return (sr * cp * cy - cr * sp * sy, cr * sp * cy + sr * cp * sy,
            cr * cp * sy - sr * sp * cy, cr * cp * cy + sr * sp * sy)


def rpy(q: Iterable[float]) -> tuple[float, float, float]:
    """Fixed-axis roll, pitch, yaw of a unit quaternion x, y, z, w."""
    x, y, z, w = q
    sp = max(-1.0, min(1.0, 2 * (w * y - z * x)))
    if abs(sp) >= 1 - 1e-12:
        # Pitch of +-pi/2: roll and yaw turn about one axis, and the formula below would give
        # atan2(0, 0) for both and lose that turn. Put all of it in yaw.
        return (0.0, math.copysign(math.pi / 2, sp),
                math.atan2(-2 * (x * y - w * z), 1 - 2 * (x * x + z * z)))
    return (math.atan2(2 * (w * x + y * z), 1 - 2 * (x * x + y * y)), math.asin(sp),
            math.atan2(2 * (w * z + x * y), 1 - 2 * (y * y + z * z)))


def rotation_angle(a: Iterable[float], b: Iterable[float]) -> float:
    """The angle between two rotations, in radians. q and -q are the same rotation."""
    a, b = tuple(a), tuple(b)
    if sum(x * y for x, y in zip(a, b, strict=True)) < 0:
        b = tuple(-y for y in b)
    # Not acos of the dot product, which loses half the digits near zero.
    apart = math.sqrt(sum((x - y) ** 2 for x, y in zip(a, b, strict=True)))
    together = math.sqrt(sum((x + y) ** 2 for x, y in zip(a, b, strict=True)))
    return 2 * math.atan2(apart, together)


# Validation --------------------------------------------------------------------------------


def _path(location: tuple[Any, ...]) -> str:
    text = ""
    for key in location:
        if isinstance(key, int):
            text += f"[{key}]"
        elif key in ("CatalogSource", "LocalSource", "catalog", "local"):
            continue  # pydantic names the branch of a union; the user wrote no such key
        else:
            text += f".{key}" if text else str(key)
    return text.replace("schema_", "schema")


def _from_pydantic(error: ValidationError) -> list[Diagnostic]:
    found = []
    items = error.errors()
    for item in items:
        path = _path(tuple(item["loc"]))
        if item["type"] == "too_short" and any(
                len(other["loc"]) > len(item["loc"])
                and tuple(other["loc"][:len(item["loc"])]) == tuple(item["loc"])
                for other in items):
            continue  # an item was left out because it was wrong: that error says enough
        kind = item["type"]
        expected = None
        if kind == "finite_number":
            code, action = "SPEC_NOT_FINITE", "Give a finite number."
        elif kind == "extra_forbidden":
            code, action = "SPEC_UNKNOWN_FIELD", "Remove the field or check its spelling."
        elif kind == "missing" and path.endswith("transform"):
            code, action, expected = "SPEC_MISSING_FIELD", TRANSFORM_ACTION, TRANSFORM_SHAPE
        elif kind == "missing":
            code, action = "SPEC_MISSING_FIELD", "Write the value out: nothing is assumed."
        elif "rpy_rad and quaternion_xyzw differ" in str(item.get("msg")):
            code, action = "SPEC_CONFLICTING_ROTATION", "Give one rotation, or two that agree."
        elif "give the rotation as" in str(item.get("msg")):
            code, action, expected = "SPEC_INVALID_FIELD", TRANSFORM_ACTION, TRANSFORM_SHAPE
        else:
            code, action = "SPEC_INVALID_FIELD", "Correct the value."
        found.append(Diagnostic(code=code, message=item["msg"], path=path or None,
                                expected=expected,
                                observed=_jsonable(item.get("input")), next_action=action))
    return found


def _jsonable(value: Any) -> Any:
    if isinstance(value, float) and not math.isfinite(value):
        return str(value)
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    return None  # a whole object would repeat the input


# What an agent reads about each part of a spec in a tool's input schema, where it cannot open
# schemas/assembly-spec-1.schema.json (#497).
INPUT_HINTS = {
    "Instance": "One part. transform is required, even when it is zero.",
    "Transform": "translation_m in metres and the rotation as rpy_rad (roll, pitch, yaw in "
                 "radians, as URDF origin rpy) or quaternion_xyzw. The pose of the part's "
                 "mount frame in its parent's frame, or in world without a parent.",
    "Attachment": "The parent instance and its named frame, such as flange.",
    "LocalSource": "A part of the user's own: handle from finalize_draft or import_part.",
    "CatalogSource": "A catalog part by id, from search_parts.",
}


def input_schema() -> dict[str, Any]:
    """The JSON schema of an AssemblySpec with every $ref written out, for a tool's input."""
    schema = AssemblySpec.model_json_schema()
    defs = schema.pop("$defs", {})

    def inline(node: Any) -> Any:
        if isinstance(node, dict):
            ref = node.get("$ref")
            if isinstance(ref, str) and ref.startswith("#/$defs/"):
                name = ref.rsplit("/", 1)[1]
                found = inline(defs[name])
                if name in INPUT_HINTS:
                    found["description"] = INPUT_HINTS[name]
                return found
            # pydantic's titles repeat the names; its discriminator mapping points at $defs
            return {k: inline(v) for k, v in node.items()
                    if not (k == "title" and isinstance(v, str)) and k != "discriminator"}
        if isinstance(node, list):
            return [inline(v) for v in node]
        return node

    return inline(schema)


def known_frames(instance: Instance, part: Any | None = None) -> set[str]:
    """The frames another instance can be attached to. ``part`` is the catalog Part, if known:
    then "flange" only where the part has one and "tcp" only where it has a tool point."""
    names = {MOUNT, *instance.frames}
    if part is None:
        return names | {FLANGE, TCP}
    if getattr(part, "flange", ""):
        names.add(FLANGE)
    if getattr(part, "tcp", ""):
        names.add(TCP)
    return names


def validate(data: Mapping[str, Any], catalog: Any | None = None
             ) -> tuple[AssemblySpec | None, list[Diagnostic]]:
    """The spec, or None and why not. ``catalog`` (an rdsa.catalog.Catalog, or anything with
    ``get(part_id)``) also checks that catalog parts and their frames exist."""
    if not isinstance(data, Mapping):
        return None, [Diagnostic(code="SPEC_INVALID_FIELD", message="a spec is a JSON object")]
    version = data.get("version")
    if isinstance(version, str) and "." in version and version.split(".")[0].isdigit() \
            and int(version.split(".")[0]) != MAJOR:
        return None, [Diagnostic(
            code="SPEC_UNSUPPORTED_VERSION", path="version", expected=f"{MAJOR}.x",
            observed=version, message=f"this reader takes version {MAJOR}.x of the spec",
            next_action="Write the spec in a version this RDSA reads, or update RDSA.")]
    try:
        spec = AssemblySpec.model_validate(dict(data))
    except ValidationError as error:
        return None, _from_pydantic(error)
    found = structure(spec, catalog)
    return (None if found else spec), found


def structure(spec: AssemblySpec, catalog: Any | None = None) -> list[Diagnostic]:
    """Unique ids, known parents and frames, no cycles."""
    found: list[Diagnostic] = []
    index: dict[str, int] = {}
    for i, instance in enumerate(spec.instances):
        if instance.id in index:
            found.append(Diagnostic(
                code="SPEC_DUPLICATE_INSTANCE", path=f"instances[{i}].id", entity=instance.id,
                message=f"instances[{index[instance.id]}] already has the id {instance.id}",
                next_action="Give each instance its own id."))
        else:
            index[instance.id] = i
    if found:
        return found  # with two instances of one id, parents and frames are not clear
    parts: dict[str, Any] = {}
    for i, instance in enumerate(spec.instances):
        if catalog is not None and isinstance(instance.source, CatalogSource):
            part = catalog.get(instance.source.part)
            if part is None:
                found.append(Diagnostic(
                    code="PART_NOT_FOUND", path=f"instances[{i}].source.part",
                    entity=instance.source.part,
                    message=f"the catalog has no part {instance.source.part}",
                    next_action="Search the catalog for a part, or import your own (#249)."))
            else:
                parts[instance.id] = part
    for i, instance in enumerate(spec.instances):
        if instance.parent is None:
            continue
        where = f"instances[{i}].parent"
        if instance.parent.instance not in index:
            found.append(Diagnostic(
                code="SPEC_UNKNOWN_PARENT", path=f"{where}.instance",
                entity=instance.parent.instance,
                message=f"no instance has the id {instance.parent.instance}",
                next_action="Name the id of an instance of this spec."))
            continue
        parent = spec.instances[index[instance.parent.instance]]
        frames = known_frames(parent, parts.get(parent.id))
        if instance.parent.frame not in frames:
            found.append(Diagnostic(
                code="SPEC_MISSING_FRAME", path=f"{where}.frame", entity=parent.id,
                expected=sorted(frames), observed=instance.parent.frame,
                message=f"{parent.id} has no frame {instance.parent.frame}",
                next_action=f"Attach to one of {', '.join(sorted(frames))}, or declare the "
                            f"frame in {parent.id}.frames."))
    found += _cycles(spec, index)
    return found


def _cycles(spec: AssemblySpec, index: dict[str, int]) -> list[Diagnostic]:
    found = []
    reported: set[str] = set()
    for instance in spec.instances:
        seen: list[str] = []
        here: Instance | None = instance
        while here is not None and here.parent is not None and here.id not in seen:
            seen.append(here.id)
            parent = here.parent.instance
            here = spec.instances[index[parent]] if parent in index else None
        if here is not None and here.id in seen and here.id not in reported:
            loop = seen[seen.index(here.id):]
            reported.update(loop)
            found.append(Diagnostic(
                code="SPEC_CYCLE", path=f"instances[{index[here.id]}].parent", entity=here.id,
                observed=[*loop, here.id], message="the parents form a loop: "
                + " -> ".join([*loop, here.id]),
                next_action="Give one instance of the loop no parent, or another parent."))
    return found
