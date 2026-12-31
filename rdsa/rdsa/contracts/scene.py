"""Scene: robot instances, fixtures, sensor frames and task poses in one workcell (#263).

A scene places entities in a common world frame. Each entity has an id that is unique in the
scene, a parent (an entity and one of its frames, or the world) and a transform in that frame.
The transform is AssemblySpec's (rdsa.contracts.spec.Transform): metres and radians, rpy about
fixed X, Y, Z as URDF. docs/scene.md explains the format.

Entities, by ``kind``:

- ``group``: a station. Its children move with it; duplicating it copies them.
- ``robot``: an AssemblySpec (``assembly``) with the TF ``prefix`` and ROS ``namespace`` of this
  instance, and its home joint positions. Two instances of one catalog arm are two entities.
- ``fixture``: a conveyor, pallet, table, fence or pedestal: a parametric envelope (``shape``,
  its origin at the centre of its bottom face) or the user's mesh (``mesh``: a file name, its
  sha256 and its scale to metres). An envelope is an approximation and says so.
- ``sensor``: a named frame. Where its extrinsics come from is required. No sensor behaviour.
- ``target``: a task pose, such as a pick or a place, usually on a fixture.

Version 1.x: nothing is attached to a robot's moving links, and every number is finite. A reader
takes every 1.x and refuses another major version.
"""
from __future__ import annotations

from collections.abc import Mapping
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from .diagnostics import Diagnostic
from .spec import AssemblySpec, Transform, _from_pydantic

SCHEMA = "rdsa.scene"
VERSION = "1.0"
MAJOR = 1
ID_PATTERN = r"^[a-z][a-z0-9_]*$"
PREFIX_PATTERN = r"^([a-z][a-z0-9_]*_)?$"  # empty, or ends with "_": left_
NAMESPACE_PATTERN = r"^[a-z][a-z0-9_]*(/[a-z][a-z0-9_]*)*$"
FRAME_PATTERN = r"^[a-z][a-z0-9_]*$"
ORIGIN, TOP, WORLD = "origin", "top", "world"
LENGTH_UNITS, ANGLE_UNITS = ("m",), ("rad",)


class Model(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)


class Units(Model):
    length: str = Field(description="m: every length of the file")
    angle: str = Field(description="rad: every angle of the file")


class Parent(Model):
    entity: str = Field(description="Id of the parent entity, or world")
    frame: str = Field(description="Frame of the parent: origin, top or one it names")


class Box(Model):
    type: Literal["box"] = "box"
    size_m: tuple[float, float, float] = Field(description="x, y, z extent; origin at the "
                                               "centre of the bottom face")


class Cylinder(Model):
    type: Literal["cylinder"] = "cylinder"
    radius_m: float = Field(gt=0)
    height_m: float = Field(gt=0, description="Along z; origin at the centre of the bottom face")


class Mesh(Model):
    file: str = Field(min_length=1, max_length=255, description="The user's mesh, by file name")
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    scale_to_m: float = Field(gt=0, description="Metres per unit of the file, such as 0.001")


class Entity(Model):
    id: str = Field(pattern=ID_PATTERN, max_length=64)
    parent: Parent | None = Field(description="None: placed in world")
    transform: Transform
    label: str = Field(default="", max_length=120)


class Group(Entity):
    kind: Literal["group"] = "group"


class Robot(Entity):
    kind: Literal["robot"] = "robot"
    assembly: AssemblySpec
    prefix: str = Field(pattern=PREFIX_PATTERN, max_length=40,
                        description="Before every link and joint name of this instance: left_")
    namespace: str = Field(pattern=NAMESPACE_PATTERN, max_length=80,
                           description="ROS namespace of its topics and controllers")
    joints: dict[str, float] = Field(default_factory=dict,
                                     description="Home positions by joint name, rad or m")


class Fixture(Entity):
    kind: Literal["fixture"] = "fixture"
    role: Literal["conveyor", "pallet", "table", "fence", "pedestal", "other"]
    shape: Annotated[Box | Cylinder, Field(discriminator="type")] | None = None
    mesh: Mesh | None = None
    locked: bool = False
    frames: dict[str, Transform] = Field(default_factory=dict,
                                         description="Named frames from its origin, such as slot_1")


class Sensor(Entity):
    kind: Literal["sensor"] = "sensor"
    sensor: str = Field(min_length=1, max_length=40, description="camera, lidar, ...: a label")
    extrinsics: Literal["measured", "calibrated", "cad", "user_supplied", "unknown"]


class Target(Entity):
    kind: Literal["target"] = "target"


AnyEntity = Annotated[Group | Robot | Fixture | Sensor | Target, Field(discriminator="kind")]


class Scene(Model):
    schema_: Literal["rdsa.scene"] = Field(default="rdsa.scene", alias="schema")
    version: str = Field(default=VERSION, pattern=r"^1\.\d+$")
    id: str = Field(pattern=ID_PATTERN, max_length=64)
    units: Units
    entities: tuple[AnyEntity, ...] = ()

    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False,
                              populate_by_name=True)

    def dump(self) -> dict[str, Any]:
        """As JSON, without empty optional keys. parent stays, null for world: it is required."""
        data = self.model_dump(mode="json", by_alias=True, exclude_none=True)
        for entity in data["entities"]:
            entity.setdefault("parent", None)
        return data


# Validation --------------------------------------------------------------------------------


def frames_of(entity: Entity) -> list[str]:
    """The frames a child can be attached to."""
    if isinstance(entity, Fixture):
        top = [TOP] if entity.shape is not None else []
        return [ORIGIN, *top, *sorted(entity.frames)]
    return [ORIGIN]


def validate(data: Mapping[str, Any], available: set[str] | None = None
             ) -> tuple[Scene | None, list[Diagnostic]]:
    """The scene, or None and why not. ``available`` holds the sha256 of the meshes this
    computer has: a fixture whose mesh is not among them is missing. None: not checked."""
    if not isinstance(data, Mapping):
        return None, [Diagnostic(code="SCENE_INVALID_FIELD", message="a scene is a JSON object")]
    version = data.get("version")
    if isinstance(version, str) and version.split(".")[0].isdigit() \
            and int(version.split(".")[0]) != MAJOR:
        return None, [Diagnostic(
            code="SCENE_UNSUPPORTED_VERSION", path="version", expected=f"{MAJOR}.x",
            observed=version, message=f"this reader takes version {MAJOR}.x of a scene",
            next_action="Write the scene in a version this RDSA reads, or update RDSA.")]
    try:
        scene = Scene.model_validate(dict(data))
    except ValidationError as error:
        return None, [d.model_copy(update={"code": d.code.replace("SPEC_", "SCENE_", 1)})
                      for d in _from_pydantic(error)]
    found = structure(scene, available)
    return (None if any(d.severity == "error" for d in found) else scene), found


def structure(scene: Scene, available: set[str] | None = None) -> list[Diagnostic]:
    """Units, unique ids, one known parent and frame each, no cycles, unique prefixes and
    namespaces, one geometry per fixture."""
    found: list[Diagnostic] = []
    for key, allowed in (("length", LENGTH_UNITS), ("angle", ANGLE_UNITS)):
        unit = getattr(scene.units, key)
        if unit not in allowed:
            found.append(Diagnostic(
                code="SCENE_INVALID_UNIT", path=f"units.{key}", expected=list(allowed),
                observed=unit, message=f"a scene keeps every {key} in {allowed[0]}, not {unit}",
                next_action=f"Convert the values to {allowed[0]} and write {allowed[0]}."))
    index: dict[str, int] = {}
    for i, entity in enumerate(scene.entities):
        if entity.id == WORLD:
            found.append(Diagnostic(code="SCENE_RESERVED_ID", path=f"entities[{i}].id",
                                    entity=entity.id, message="world is the scene's root frame",
                                    next_action="Give the entity another id."))
        elif entity.id in index:
            found.append(Diagnostic(
                code="SCENE_DUPLICATE_ID", path=f"entities[{i}].id", entity=entity.id,
                message=f"entities[{index[entity.id]}] already has the id {entity.id}",
                next_action="Give each entity its own id."))
        else:
            index[entity.id] = i
    if any(d.code in ("SCENE_DUPLICATE_ID", "SCENE_RESERVED_ID") for d in found):
        return found  # with two entities of one id, parents are not clear
    for i, entity in enumerate(scene.entities):
        where = f"entities[{i}]"
        if isinstance(entity, Fixture) and (entity.shape is None) == (entity.mesh is None):
            found.append(Diagnostic(
                code="SCENE_FIXTURE_GEOMETRY", path=where, entity=entity.id,
                message=f"{entity.id} needs exactly one of shape and mesh",
                next_action="Give a parametric envelope or the file of its mesh."))
        if isinstance(entity, Fixture) and entity.mesh is not None and available is not None \
                and entity.mesh.sha256 not in available:
            found.append(Diagnostic(
                code="SCENE_FIXTURE_MISSING", path=f"{where}.mesh", entity=entity.id,
                observed=entity.mesh.sha256, message=f"the mesh of {entity.id} is not on this "
                "computer: it was kept private where the scene was made",
                next_action=f"Add the file {entity.mesh.file} again, or replace the fixture."))
        if isinstance(entity, Fixture):
            bad = sorted(name for name in entity.frames
                         if name in (ORIGIN, TOP) or not _is_frame(name))
            for name in bad:
                found.append(Diagnostic(
                    code="SCENE_INVALID_FRAME", path=f"{where}.frames.{name}", entity=entity.id,
                    observed=name, message=f"{name} is not a frame name a fixture can declare",
                    next_action="Use lower case letters, digits and _, not origin or top."))
        if isinstance(entity, Sensor) and entity.extrinsics == "unknown":
            found.append(Diagnostic(
                code="SCENE_EXTRINSICS_UNKNOWN", severity="warning", path=f"{where}.extrinsics",
                entity=entity.id, message=f"where {entity.id} is was not measured or given: its "
                "frame is a placeholder", next_action="Give its calibrated or measured pose."))
        if entity.parent is None or entity.parent.entity == WORLD:
            if entity.parent is not None and entity.parent.frame != ORIGIN:
                found.append(_missing_frame(where, WORLD, entity.parent.frame, [ORIGIN]))
            continue
        if entity.parent.entity not in index:
            found.append(Diagnostic(
                code="SCENE_UNKNOWN_PARENT", path=f"{where}.parent.entity",
                entity=entity.id, observed=entity.parent.entity,
                message=f"no entity has the id {entity.parent.entity}",
                next_action="Name an entity of this scene, or world."))
            continue
        parent = scene.entities[index[entity.parent.entity]]
        if isinstance(parent, Robot) and entity.parent.frame != ORIGIN:
            found.append(Diagnostic(
                code="SCENE_MOVING_PARENT", path=f"{where}.parent.frame", entity=entity.id,
                observed=entity.parent.frame, message=f"{entity.id} is attached to a moving "
                f"frame of {parent.id}; version 1 of a scene attaches only to fixed frames",
                next_action=f"Put it in {parent.id}'s assembly, or attach it to origin."))
        elif entity.parent.frame not in frames_of(parent):
            found.append(_missing_frame(where, parent.id, entity.parent.frame, frames_of(parent)))
    found += _cycles(scene, index)
    found += _instances(scene)
    return found


def _is_frame(name: str) -> bool:
    import re

    return re.fullmatch(FRAME_PATTERN, name) is not None


def _missing_frame(where: str, parent: str, frame: str, frames: list[str]) -> Diagnostic:
    return Diagnostic(
        code="SCENE_MISSING_FRAME", path=f"{where}.parent.frame", entity=parent,
        expected=frames, observed=frame, message=f"{parent} has no frame {frame}",
        next_action=f"Attach to one of {', '.join(frames)}.")


def _cycles(scene: Scene, index: dict[str, int]) -> list[Diagnostic]:
    found = []
    reported: set[str] = set()
    for entity in scene.entities:
        seen: list[str] = []
        here: Entity | None = entity
        while here is not None and here.parent is not None and here.id not in seen:
            seen.append(here.id)
            parent = here.parent.entity
            here = scene.entities[index[parent]] if parent in index else None
        if here is not None and here.id in seen and here.id not in reported:
            loop = seen[seen.index(here.id):]
            reported.update(loop)
            found.append(Diagnostic(
                code="SCENE_CYCLE", path=f"entities[{index[here.id]}].parent", entity=here.id,
                observed=[*loop, here.id],
                message="the parents form a loop: " + " -> ".join([*loop, here.id]),
                next_action="Give one entity of the loop another parent, or world."))
    return found


def _instances(scene: Scene) -> list[Diagnostic]:
    found = []
    robots = [(i, e) for i, e in enumerate(scene.entities) if isinstance(e, Robot)]
    for key, code in (("prefix", "SCENE_DUPLICATE_PREFIX"),
                      ("namespace", "SCENE_DUPLICATE_NAMESPACE")):
        first: dict[str, str] = {}
        for i, robot in robots:
            value = getattr(robot, key)
            if value in first:
                found.append(Diagnostic(
                    code=code, path=f"entities[{i}].{key}", entity=robot.id, observed=value,
                    message=f"{robot.id} and {first[value]} both have the {key} {value!r}",
                    next_action=f"Give each robot its own {key}, such as left_ and right_."))
            else:
                first[value] = robot.id
    if len(robots) > 1:
        prefixes = sorted((robot.prefix, robot.id) for _, robot in robots if robot.prefix)
        for (a, a_id), (b, b_id) in zip(prefixes, prefixes[1:], strict=False):
            if a != b and b.startswith(a):
                found.append(Diagnostic(
                    code="SCENE_PREFIX_OVERLAP", severity="warning", entity=b_id, observed=b,
                    message=f"{b_id}'s prefix {b} starts with {a_id}'s {a}: their link names "
                    "can meet", next_action="Choose prefixes that do not start one another."))
    return found


# What composing a scene gives -------------------------------------------------------------


class FrameOut(Model):
    name: str = Field(description="TF frame: the entity id for origin, id_frame otherwise")
    entity: str
    kind: str
    frame: str
    parent: str = Field(description="TF frame of the parent, world at the root")
    source: Literal["scene", "derived"] = Field(description="derived: from a fixture's size")
    xyz: tuple[float, float, float] = Field(description="In world, m")
    quaternion_xyzw: tuple[float, float, float, float] = Field(description="In world")


class TargetOut(Model):
    target: str
    holds: Literal["whole_cell", "per_robot", "unsupported"]
    note: str
    robots: list[str]
    omits: list[str]


class SceneReport(Model):
    schema_: Literal["rdsa.scene-report"] = Field(default="rdsa.scene-report", alias="schema")
    version: str = "1.0"
    scene: str
    frames: list[FrameOut]
    names: dict[str, dict[str, dict[str, str]]] = Field(
        description="Per robot entity: its links and joints, own name -> name in the cell")
    model_revisions: dict[str, str] = Field(description="Of each resolved robot assembly")
    targets: list[TargetOut]
    task_poses: list[dict[str, Any]] = Field(description="Target entities in world")
    omitted: list[str] = Field(description="What the cell URDF does not carry")
    diagnostics: list[Diagnostic]
    urdf: str | None = Field(default=None, description="The cell URDF, when asked for")

    model_config = ConfigDict(extra="forbid", frozen=True, populate_by_name=True)
