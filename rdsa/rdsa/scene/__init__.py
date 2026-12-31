"""Compose a scene (#263): world transforms, the frame inventory, one URDF of the whole cell,
station duplicates and what each export target can hold.

The contract is rdsa.contracts.scene. Each robot's own URDF comes from the existing resolver,
unchanged; this module prefixes its names and hangs it under the scene's world. frontend/src/
scene.ts and cellUrdf.ts do the same in the browser, and sceneCases.json keeps them equal.
"""
from __future__ import annotations

import xml.etree.ElementTree as ET
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any

from rdsa.contracts.diagnostics import Diagnostic
from rdsa.contracts.scene import (
    ORIGIN,
    TOP,
    WORLD,
    Box,
    Entity,
    Fixture,
    Group,
    Mesh,
    Robot,
    Scene,
    Sensor,
    Target,
    structure,
)
from rdsa.contracts.spec import Transform
from rdsa.export.kinematics import IDENTITY, Matrix, Vector, quaternion, rpy_matrix

Pose = tuple[Matrix, Vector]  # rotation rows, translation in m
# Elements of a robot's URDF that belong to its own package: controllers, transmissions and
# simulator plugins. A cell URDF leaves them out and says so.
PER_ROBOT = ("transmission", "ros2_control", "gazebo")
# Plain colours by role, so that a conveyor and a fence are told apart. cellUrdf.ts has them too.
COLORS = {"conveyor": "0.25 0.27 0.3 1", "pallet": "0.72 0.55 0.33 1",
          "table": "0.62 0.64 0.67 1", "fence": "0.95 0.75 0.1 0.5",
          "pedestal": "0.4 0.42 0.45 1", "other": "0.55 0.6 0.65 1"}


def _mul(a: Matrix, b: Matrix) -> Matrix:
    return tuple(tuple(sum(a[i][k] * b[k][j] for k in range(3)) for j in range(3))
                 for i in range(3))  # type: ignore[return-value]


def _apply(m: Matrix, v: Vector) -> Vector:
    return tuple(sum(m[i][k] * v[k] for k in range(3)) for i in range(3))  # type: ignore


def compose(a: Pose, b: Pose) -> Pose:
    return _mul(a[0], b[0]), tuple(p + q for p, q in zip(a[1], _apply(a[0], b[1]),
                                                           strict=True))  # type: ignore


def pose_of(transform: Transform) -> Pose:
    return rpy_matrix(*transform.rpy()), tuple(transform.translation_m)  # type: ignore


def tf_name(entity: str, frame: str) -> str:
    """The TF frame of an entity's frame: its id for origin, id_frame for the others."""
    if entity == WORLD:
        return WORLD
    return entity if frame == ORIGIN else f"{entity}_{frame}"


def local_frames(entity: Entity) -> dict[str, Pose]:
    """An entity's frames other than origin, from its origin."""
    found: dict[str, Pose] = {}
    if isinstance(entity, Fixture):
        if entity.shape is not None:
            height = entity.shape.size_m[2] if isinstance(entity.shape, Box) \
                else entity.shape.height_m
            found[TOP] = (IDENTITY, (0.0, 0.0, height))
        for name in sorted(entity.frames):
            found[name] = pose_of(entity.frames[name])
    return found


@dataclass(frozen=True)
class FrameRecord:
    name: str  # in TF
    entity: str
    kind: str  # of the entity
    frame: str  # of the entity: origin, top, or one it names
    parent: str  # TF name
    source: str  # scene: written in the file; derived: from a fixture's size
    xyz: Vector
    quaternion_xyzw: tuple[float, float, float, float]

    def dump(self) -> dict[str, Any]:
        return {"name": self.name, "entity": self.entity, "kind": self.kind,
                "frame": self.frame, "parent": self.parent, "source": self.source,
                "xyz": list(self.xyz), "quaternion_xyzw": list(self.quaternion_xyzw)}


def order(scene: Scene) -> list[Entity]:
    """Parents before children; the file's order otherwise. The scene is valid."""
    placed: set[str] = {WORLD}
    left = list(scene.entities)
    out: list[Entity] = []
    while left:
        ready = [e for e in left if e.parent is None or e.parent.entity in placed]
        if not ready:
            raise ValueError("the scene's parents form a loop")
        for entity in ready:
            out.append(entity)
            placed.add(entity.id)
            left.remove(entity)
    return out


def world_poses(scene: Scene) -> dict[str, Pose]:
    """Every TF frame of the scene's entities in world, composed once from the root down."""
    poses: dict[str, Pose] = {WORLD: (IDENTITY, (0.0, 0.0, 0.0))}
    for entity in order(scene):
        parent = WORLD if entity.parent is None \
            else tf_name(entity.parent.entity, entity.parent.frame)
        origin = compose(poses[parent], pose_of(entity.transform))
        poses[entity.id] = origin
        for name, local in local_frames(entity).items():
            poses[tf_name(entity.id, name)] = compose(origin, local)
    return poses


def inventory(scene: Scene) -> list[FrameRecord]:
    """Every frame of the scene's entities with its parent and its pose in world."""
    poses = world_poses(scene)
    out = []
    for entity in order(scene):
        parent = WORLD if entity.parent is None \
            else tf_name(entity.parent.entity, entity.parent.frame)
        frames = [(ORIGIN, parent, "scene")] + [
            (name, entity.id, "derived" if name == TOP else "scene")
            for name in local_frames(entity)]
        for frame, above, source in frames:
            name = tf_name(entity.id, frame)
            rotation, xyz = poses[name]
            out.append(FrameRecord(name, entity.id, entity.kind, frame, above,  # type: ignore
                                   source, xyz, quaternion(rotation)))
    return out


# One URDF of the whole cell --------------------------------------------------------------------


@dataclass
class Cell:
    urdf: str
    # Per robot entity: its links and joints, old name -> name in the cell.
    names: dict[str, dict[str, dict[str, str]]] = field(default_factory=dict)
    diagnostics: list[Diagnostic] = field(default_factory=list)
    omitted: list[str] = field(default_factory=list)  # what the cell does not carry, by entity


def _f(value: float) -> str:
    return repr(float(round(value, 12)) + 0.0)


def _origin(parent: ET.Element, transform: Transform | None = None, z: float = 0.0) -> None:
    if transform is None:
        ET.SubElement(parent, "origin", xyz=f"0 0 {_f(z)}", rpy="0 0 0")
        return
    xyz = " ".join(_f(v) for v in transform.translation_m)
    ET.SubElement(parent, "origin", xyz=xyz, rpy=" ".join(_f(v) for v in transform.rpy()))


def _fixed(robot: ET.Element, name: str, parent: str, child: str,
           transform: Transform | None) -> None:
    joint = ET.SubElement(robot, "joint", name=name, type="fixed")
    ET.SubElement(joint, "parent", link=parent)
    ET.SubElement(joint, "child", link=child)
    _origin(joint, transform)


def _geometry(link: ET.Element, fixture: Fixture, mesh_uri: Callable[[Mesh], str]) -> None:
    for role in ("visual", "collision"):
        element = ET.SubElement(link, role)
        shape = fixture.shape
        if shape is not None:
            height = shape.size_m[2] if isinstance(shape, Box) else shape.height_m
            _origin(element, z=height / 2)
            geometry = ET.SubElement(element, "geometry")
            if isinstance(shape, Box):
                ET.SubElement(geometry, "box", size=" ".join(_f(v) for v in shape.size_m))
            else:
                ET.SubElement(geometry, "cylinder", radius=_f(shape.radius_m),
                              length=_f(shape.height_m))
        elif fixture.mesh is not None:
            _origin(element)
            geometry = ET.SubElement(element, "geometry")
            scale = _f(fixture.mesh.scale_to_m)
            ET.SubElement(geometry, "mesh", filename=mesh_uri(fixture.mesh),
                          scale=f"{scale} {scale} {scale}")
        if role == "visual":
            material = ET.SubElement(element, "material", name=f"rdsa_{fixture.role}")
            ET.SubElement(material, "color", rgba=COLORS[fixture.role])


def _prefixed(urdf: str, prefix: str) -> tuple[ET.Element, dict[str, dict[str, str]], str,
                                               list[str]]:
    """A robot's URDF with its names prefixed, the names, its root link and what was left out."""
    robot = ET.fromstring(urdf)
    links = {link.get("name", ""): prefix + link.get("name", "")
             for link in robot.findall("link")}
    joints = {joint.get("name", ""): prefix + joint.get("name", "")
              for joint in robot.findall("joint")}
    materials = {m.get("name", ""): prefix + m.get("name", "")
                 for m in robot.findall("material") if m.get("name")}
    left_out = sorted({e.tag for e in robot if e.tag in PER_ROBOT})
    for element in [e for e in robot if e.tag in PER_ROBOT]:
        robot.remove(element)
    for link in robot.findall("link"):
        link.set("name", links[link.get("name", "")])
        for material in link.iter("material"):
            name = material.get("name")
            if name in materials:
                material.set("name", materials[name])
            elif name:
                # Used, not defined at the top: a material of the robot all the same.
                material.set("name", prefix + name)
    for material in robot.findall("material"):
        material.set("name", materials[material.get("name", "")])
    for joint in robot.findall("joint"):
        joint.set("name", joints[joint.get("name", "")])
        for tag in ("parent", "child"):
            end = joint.find(tag)
            if end is not None and end.get("link") in links:
                end.set("link", links[end.get("link", "")])
        mimic = joint.find("mimic")
        if mimic is not None and mimic.get("joint") in joints:
            mimic.set("joint", joints[mimic.get("joint", "")])
    children = {j.find("child").get("link") for j in robot.findall("joint")  # type: ignore
                if j.find("child") is not None}
    roots = [name for name in links.values() if name not in children]
    if len(roots) != 1:
        raise ValueError(f"the robot has {len(roots)} root links")
    return robot, {"links": links, "joints": joints}, roots[0], left_out


def cell_urdf(scene: Scene, robots: Mapping[str, str],
              mesh_uri: Callable[[Mesh], str] | None = None) -> Cell:
    """One URDF with a link per entity frame and every robot's links under its own prefix.
    ``robots`` has the URDF of each robot entity, by entity id; a robot without one is a frame
    only, and a diagnostic says so."""
    mesh_uri = mesh_uri or (lambda mesh: f"package://rdsa_cell/meshes/{mesh.sha256[:12]}/"
                                         f"{mesh.file}")
    cell = Cell(urdf="")
    root = ET.Element("robot", name=scene.id)
    ET.SubElement(root, "link", name=WORLD)
    used: dict[str, str] = {WORLD: WORLD}

    def claim(name: str, owner: str) -> None:
        if name in used and used[name] != owner:
            cell.diagnostics.append(Diagnostic(
                code="SCENE_NAME_COLLISION", entity=owner, observed=name,
                message=f"{owner} and {used[name]} both make the TF frame {name}",
                next_action="Change an id or a prefix so that every name is its own."))
        used.setdefault(name, owner)

    for entity in order(scene):
        parent = WORLD if entity.parent is None \
            else tf_name(entity.parent.entity, entity.parent.frame)
        claim(entity.id, entity.id)
        link = ET.SubElement(root, "link", name=entity.id)
        if isinstance(entity, Fixture):
            _geometry(link, entity, mesh_uri)
            if entity.shape is not None:
                cell.omitted.append(f"{entity.id}: the {entity.role} is a "
                                    f"{entity.shape.type} envelope, not its real shape")
            if entity.role == "conveyor":
                cell.omitted.append(f"{entity.id}: no belt motion")
        if isinstance(entity, Sensor):
            cell.omitted.append(f"{entity.id}: a {entity.sensor} frame only, no sensor data")
        _fixed(root, f"{entity.id}_joint", parent, entity.id, entity.transform)
        for name, (rotation, xyz) in local_frames(entity).items():
            child = tf_name(entity.id, name)
            claim(child, entity.id)
            ET.SubElement(root, "link", name=child)
            joint = ET.SubElement(root, "joint", name=f"{child}_joint", type="fixed")
            ET.SubElement(joint, "parent", link=entity.id)
            ET.SubElement(joint, "child", link=child)
            roll, pitch, yaw = _rpy(rotation)
            ET.SubElement(joint, "origin", xyz=" ".join(_f(v) for v in xyz),
                          rpy=" ".join(_f(v) for v in (roll, pitch, yaw)))
        if isinstance(entity, Robot):
            urdf = robots.get(entity.id)
            if urdf is None:
                cell.diagnostics.append(Diagnostic(
                    code="SCENE_ROBOT_UNRESOLVED", severity="warning", entity=entity.id,
                    message=f"{entity.id}'s assembly was not resolved: it is a frame only",
                    next_action="Resolve its assembly, then compose the scene again."))
                continue
            try:
                robot, names, top, left_out = _prefixed(urdf, entity.prefix)
            except (ET.ParseError, ValueError) as error:
                cell.diagnostics.append(Diagnostic(
                    code="SCENE_ROBOT_INVALID", entity=entity.id, message=str(error),
                    next_action="Repair the robot's assembly, then compose again."))
                continue
            cell.names[entity.id] = names
            for name in [*names["links"].values(), *names["joints"].values()]:
                claim(name, entity.id)
            for element in robot:
                root.append(element)
            mount = f"{entity.id}_mount_joint"
            claim(mount, entity.id)
            _fixed(root, mount, entity.id, top, None)
            if left_out:
                cell.omitted.append(f"{entity.id}: its {', '.join(left_out)} elements stay "
                                    "in its own package")
    ET.indent(root)
    cell.urdf = '<?xml version="1.0"?>\n' + ET.tostring(root, encoding="unicode") + "\n"
    return cell


def _rpy(m: Matrix) -> Vector:
    from rdsa.contracts.spec import rpy

    return rpy(quaternion(m))


# Stations ------------------------------------------------------------------------------------


def descendants(scene: Scene, group: str) -> list[Entity]:
    """The group and everything under it, in the file's order."""
    inside = {group}
    changed = True
    while changed:
        changed = False
        for entity in scene.entities:
            if entity.parent is not None and entity.parent.entity in inside \
                    and entity.id not in inside:
                inside.add(entity.id)
                changed = True
    return [e for e in scene.entities if e.id in inside]


def renamed(name: str, old: str, new: str, sep: str = "_") -> str:
    """old_conveyor -> new_conveyor; conveyor -> new_conveyor."""
    if name == old:
        return new
    if name.startswith(old + sep):
        return new + name[len(old):]
    return new + sep + name


def duplicate(scene: Scene, group: str, new: str, transform: Transform) -> Scene:
    """A copy of the station ``group`` named ``new``, placed by ``transform`` in the same
    parent. Ids, prefixes and namespaces of the copies are renamed after ``new``; nothing of
    the original changes. The result is checked as any scene."""
    members = descendants(scene, group)
    if not any(e.id == group for e in members):
        raise KeyError(group)
    ids = {e.id: renamed(e.id, group, new) for e in members}
    copies = []
    for entity in members:
        data = entity.model_dump(mode="json", by_alias=True, exclude_none=True)
        data.setdefault("parent", None)
        data["id"] = ids[entity.id]
        if entity.parent is not None and entity.parent.entity in ids:
            data["parent"] = {**data["parent"], "entity": ids[entity.parent.entity]}
        if entity.id == group:
            data["transform"] = transform.model_dump(mode="json", exclude_none=True)
        if isinstance(entity, Robot):
            stem = entity.prefix.rstrip("_")
            data["prefix"] = renamed(stem, group, new) + "_" if stem else f"{new}_"
            data["namespace"] = renamed(entity.namespace, group, new, sep="/") \
                if not entity.namespace.startswith(group + "_") \
                else renamed(entity.namespace, group, new)
        copies.append(data)
    data = scene.dump()
    data["entities"] = [*data["entities"], *copies]
    return Scene.model_validate(data)


# Targets -------------------------------------------------------------------------------------

# Which export targets hold a whole cell, which take one robot at a time, and which none.
CAPABILITIES: tuple[dict[str, str], ...] = (
    {"target": "cell_urdf", "holds": "whole_cell",
     "note": "One URDF of every entity and robot under one world link (this module). Fixtures "
             "as envelopes or meshes, sensors as frames; controllers stay per robot."},
    {"target": "ros2_description", "holds": "per_robot",
     "note": "One package per robot entity, from its assembly. Launch them in the robots' "
             "namespaces and place them with the cell's TF."},
    {"target": "portable_urdf", "holds": "per_robot",
     "note": "One bundle per robot entity. The cell URDF can go beside them."},
    {"target": "mjcf", "holds": "per_robot",
     "note": "One MuJoCo model per robot entity (#253); a cell model is not written yet."},
    {"target": "usd", "holds": "per_robot",
     "note": "One OpenUSD stage per robot entity (#255); a cell stage is not written yet."},
    {"target": "sdf", "holds": "unsupported",
     "note": "No SDF exporter yet (#254). Use the cell URDF."},
)


def capabilities(scene: Scene) -> list[dict[str, Any]]:
    """Each target, what it holds of this scene and what it leaves out."""
    sensors = [e.id for e in scene.entities if isinstance(e, Sensor)]
    conveyors = [e.id for e in scene.entities
                 if isinstance(e, Fixture) and e.role == "conveyor"]
    meshes = [e.id for e in scene.entities if isinstance(e, Fixture) and e.mesh is not None]
    robots = [e.id for e in scene.entities if isinstance(e, Robot)]
    out = []
    for target in CAPABILITIES:
        omits = []
        if sensors:
            omits.append(f"sensor behaviour and plugins of {', '.join(sensors)}")
        if conveyors:
            omits.append(f"belt motion of {', '.join(conveyors)}")
        if target["holds"] == "per_robot":
            fixtures = [e.id for e in scene.entities if not isinstance(e, (Robot, Group))]
            if fixtures:
                omits.append(f"{len(fixtures)} fixtures, sensors and targets")
        if target["holds"] != "unsupported" and meshes:
            omits.append(f"the private meshes of {', '.join(meshes)} unless you add them")
        out.append({**target, "robots": robots if target["holds"] != "unsupported" else [],
                    "omits": omits})
    return out


def targets(scene: Scene) -> list[dict[str, Any]]:
    """The task poses in world, for a pick-and-place task or a study."""
    poses = world_poses(scene)
    out = []
    for entity in scene.entities:
        if isinstance(entity, Target):
            rotation, xyz = poses[entity.id]
            parent = entity.parent.entity if entity.parent else WORLD
            out.append({"id": entity.id, "parent": parent, "xyz": list(xyz),
                        "quaternion_xyzw": list(quaternion(rotation))})
    return out


def check(scene: Scene, available: set[str] | None = None) -> list[Diagnostic]:
    return structure(scene, available)

