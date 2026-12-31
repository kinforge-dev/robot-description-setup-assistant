"""glTF 2.0 scenes of a ResolvedModel for viewers: one GLB, or a .gltf with its buffer (#261).

Visualization only. A scene shows the robot at one pose; it holds no joint, no mass and no
collision model, and says so in ``asset.extras.rdsa.scope``. What a viewer cannot take from the
picture (joint axes, limits, masses) is written as data in the sidecar, never as physics.

Layout, in a folder of its own that can be moved anywhere:

    <name>.glb                 container "glb": everything in one file, no external reference
    <name>.gltf, <name>.bin    container "gltf": the JSON and its one buffer, referenced relatively
    <name>.frames.json         sidecar "rdsa.gltf-frames/1": link -> node, poses, bounds, materials
    licenses/                  the licenses of the meshes, from the URDF bundle

Units and axes: glTF is metres, right-handed and +Y up. The model is metres and +Z up, so the
root node ``<name>`` turns it by -90 degrees about X: model +Z is glTF +Y, model +Y is glTF -Z,
model +X stays +X. Every node below the root is in model axes. A DAE is scaled by its own
``<unit meter>``; a mesh scale of the URDF stays on its node.

Nodes: the root, then one node per link, nested as the kinematic tree, named as the link. A
link node's transform is its joint origin times the joint's motion at the chosen pose (mimic
joints follow their leader). Below a link: ``<link>/visual/<i>`` per visual geometry, named
frames as ``frame:<name>``, and with ``collision`` the collision geometry as
``<link>/collision/<i>``, in a translucent material of its own and marked
``extras.rdsa.role = "collision"``: an overlay, kept apart from the visual geometry.

Nothing is fetched: meshes are read from the bundle with rdsa.geometry.decode, so a file the
bundle does not carry (one whose license does not allow it) cannot enter the scene, whatever an
optimized copy elsewhere holds. Textures are not carried; a loss says so.
"""
from __future__ import annotations

import hashlib
import json
import math
import struct
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

from rdsa.contracts.diagnostics import Diagnostic, DiagnosticError
from rdsa.contracts.model import Geometry, ResolvedModel

from .kinematics import quaternion
from .simtree import MOVING, Transform, inverse, mul, of_origin, tree

FORMAT = "rdsa.gltf-frames/1"
VERSION = "rdsa.gltf/1"
Container = Literal["glb", "gltf"]
# Model +Z up -> glTF +Y up: -90 degrees about X, as x, y, z, w.
UP = (-math.sqrt(0.5), 0.0, 0.0, math.sqrt(0.5))
UP_MATRIX = ((1.0, 0.0, 0.0), (0.0, 0.0, 1.0), (0.0, -1.0, 0.0))
SEGMENTS = 48  # of a cylinder or sphere; a multiple of 4, so its bounds are exact
DEFAULT_RGBA = (0.7, 0.7, 0.7, 1.0)
COLLISION_RGBA = (1.0, 0.45, 0.0, 0.35)
FLOAT, UINT32 = 5126, 5125
ARRAY_BUFFER, ELEMENT_ARRAY_BUFFER = 34962, 34963
JSON_CHUNK, BIN_CHUNK = 0x4E4F534A, 0x004E4942


@dataclass
class Result:
    files: list[str] = field(default_factory=list)
    losses: list[dict] = field(default_factory=list)
    assumptions: list[str] = field(default_factory=list)
    frames: dict = field(default_factory=dict)


@dataclass
class _Mesh:
    name: str
    points: list[tuple[float, float, float]]
    triangles: list[tuple[int, int, int]]
    colors: list[tuple[float, float, float, float]] | None = None  # per point, linear RGBA


@dataclass
class Builder:
    """A glTF document under construction: nodes, meshes, materials and one buffer."""

    nodes: list[dict] = field(default_factory=list)
    meshes: list[dict] = field(default_factory=list)
    materials: list[dict] = field(default_factory=list)
    accessors: list[dict] = field(default_factory=list)
    views: list[dict] = field(default_factory=list)
    data: bytearray = field(default_factory=bytearray)
    names: set[str] = field(default_factory=set)
    _material: dict[tuple, int] = field(default_factory=dict)

    def unique(self, name: str) -> str:
        found, n = name, 1
        while found in self.names:
            n += 1
            found = f"{name}~{n}"
        self.names.add(found)
        return found

    def node(self, name: str, transform: Transform | None = None, *, mesh: int | None = None,
             scale: tuple[float, float, float] | None = None, extras: dict | None = None,
             parent: int | None = None) -> int:
        node: dict[str, Any] = {"name": self.unique(name)}
        if transform is not None:
            rotation, position = transform
            if any(abs(v) > 0 for v in position):
                node["translation"] = [float(v) for v in position]
            q = quaternion(rotation)
            if (q[0], q[1], q[2]) != (0.0, 0.0, 0.0):
                node["rotation"] = [float(v) for v in q]
        if scale is not None and tuple(scale) != (1.0, 1.0, 1.0):
            node["scale"] = [float(v) for v in scale]
        if mesh is not None:
            node["mesh"] = mesh
        if extras:
            node["extras"] = extras
        self.nodes.append(node)
        index = len(self.nodes) - 1
        if parent is not None:
            self.nodes[parent].setdefault("children", []).append(index)
        return index

    def material(self, name: str, rgba: tuple[float, ...]) -> int:
        key = (name, tuple(round(v, 9) for v in rgba))
        if key not in self._material:
            material: dict[str, Any] = {"name": name, "pbrMetallicRoughness": {
                "baseColorFactor": [float(v) for v in rgba], "metallicFactor": 0.0,
                "roughnessFactor": 0.8}, "doubleSided": True}
            if rgba[3] < 1.0:
                material["alphaMode"] = "BLEND"
            self.materials.append(material)
            self._material[key] = len(self.materials) - 1
        return self._material[key]

    def _view(self, payload: bytes, target: int) -> int:
        while len(self.data) % 4:
            self.data.append(0)
        self.views.append({"buffer": 0, "byteOffset": len(self.data),
                           "byteLength": len(payload), "target": target})
        self.data.extend(payload)
        return len(self.views) - 1

    def mesh(self, mesh: _Mesh, material: int) -> int:
        points, triangles = mesh.points, mesh.triangles
        positions = struct.pack(f"<{3 * len(points)}f", *(v for p in points for v in p))
        # The accessor bounds are those of the float32 values, as a validator reads them back.
        stored = [struct.unpack("<3f", positions[12 * i:12 * i + 12])
                  for i in range(len(points))]
        low = [min(p[i] for p in stored) for i in range(3)]
        high = [max(p[i] for p in stored) for i in range(3)]
        self.accessors.append({"bufferView": self._view(positions, ARRAY_BUFFER),
                               "componentType": FLOAT, "count": len(points), "type": "VEC3",
                               "min": low, "max": high})
        attributes = {"POSITION": len(self.accessors) - 1}
        if mesh.colors is not None:
            colors = struct.pack(f"<{4 * len(points)}f", *(v for c in mesh.colors for v in c))
            self.accessors.append({"bufferView": self._view(colors, ARRAY_BUFFER),
                                   "componentType": FLOAT, "count": len(points),
                                   "type": "VEC4"})
            attributes["COLOR_0"] = len(self.accessors) - 1
        indices = struct.pack(f"<{3 * len(triangles)}I", *(i for t in triangles for i in t))
        self.accessors.append({"bufferView": self._view(indices, ELEMENT_ARRAY_BUFFER),
                               "componentType": UINT32, "count": 3 * len(triangles),
                               "type": "SCALAR"})
        self.meshes.append({"name": mesh.name, "primitives": [{
            "attributes": attributes, "indices": len(self.accessors) - 1, "mode": 4,
            "material": material}]})
        return len(self.meshes) - 1

    def document(self, scene_name: str, roots: list[int], asset: dict,
                 uri: str | None) -> dict:
        buffer: dict[str, Any] = {"byteLength": len(self.data)}
        if uri is not None:
            buffer["uri"] = uri
        document: dict[str, Any] = {
            "asset": asset, "scene": 0, "scenes": [{"name": scene_name, "nodes": roots}],
            "nodes": self.nodes, "meshes": self.meshes, "materials": self.materials,
            "accessors": self.accessors, "bufferViews": self.views, "buffers": [buffer]}
        return document


def glb(document: dict, data: bytes) -> bytes:
    """A GLB container: the JSON chunk padded with spaces, the binary chunk with zeros."""
    text = json.dumps(document, separators=(",", ":"), sort_keys=True).encode("utf-8")
    text += b" " * (-len(text) % 4)
    binary = bytes(data) + b"\0" * (-len(data) % 4)
    total = 12 + 8 + len(text) + 8 + len(binary)
    return b"".join([b"glTF", struct.pack("<II", 2, total),
                     struct.pack("<II", len(text), JSON_CHUNK), text,
                     struct.pack("<II", len(binary), BIN_CHUNK), binary])


# Shapes --------------------------------------------------------------------------------------


def box(size: tuple[float, ...]) -> tuple[list, list]:
    hx, hy, hz = (v / 2 for v in size)
    points = [(x, y, z) for x in (-hx, hx) for y in (-hy, hy) for z in (-hz, hz)]
    triangles = [(0, 1, 3), (0, 3, 2), (4, 6, 7), (4, 7, 5), (0, 4, 5), (0, 5, 1),
                 (2, 3, 7), (2, 7, 6), (0, 2, 6), (0, 6, 4), (1, 5, 7), (1, 7, 3)]
    return points, triangles


def cylinder(radius: float, length: float, n: int = SEGMENTS) -> tuple[list, list]:
    """About Z, centred, as URDF. Its corners are on the circle, so its bounds are exact."""
    h = length / 2
    ring = [(radius * math.cos(2 * math.pi * i / n), radius * math.sin(2 * math.pi * i / n))
            for i in range(n)]
    points = [(x, y, -h) for x, y in ring] + [(x, y, h) for x, y in ring]
    points += [(0.0, 0.0, -h), (0.0, 0.0, h)]
    bottom, top = 2 * n, 2 * n + 1
    triangles = []
    for i in range(n):
        j = (i + 1) % n
        triangles += [(i, j, n + j), (i, n + j, n + i), (bottom, j, i), (top, n + i, n + j)]
    return points, triangles


def sphere(radius: float, n: int = SEGMENTS) -> tuple[list, list]:
    rings = n // 2
    points: list[tuple[float, float, float]] = [(0.0, 0.0, radius)]
    for r in range(1, rings):
        theta = math.pi * r / rings
        for s in range(n):
            phi = 2 * math.pi * s / n
            points.append((radius * math.sin(theta) * math.cos(phi),
                           radius * math.sin(theta) * math.sin(phi), radius * math.cos(theta)))
    points.append((0.0, 0.0, -radius))
    triangles = []
    last = len(points) - 1
    for s in range(n):
        triangles.append((0, 1 + s, 1 + (s + 1) % n))
    for r in range(rings - 2):
        a, b = 1 + r * n, 1 + (r + 1) * n
        for s in range(n):
            t = (s + 1) % n
            triangles += [(a + s, b + s, b + t), (a + s, b + t, a + t)]
    base = 1 + (rings - 2) * n
    for s in range(n):
        triangles.append((last, base + (s + 1) % n, base + s))
    return points, triangles


# Reading meshes ------------------------------------------------------------------------------


def read_mesh(bundle: Path, relative: str) -> tuple[_Mesh, dict]:
    """The mesh at bundle/relative in metres, and what was read of it."""
    from rdsa.geometry.decode import decode
    from rdsa.workspace.errors import WorkspaceError

    file = bundle / relative
    if not file.is_file():
        raise DiagnosticError([Diagnostic(
            code="MESH_MISSING", entity=relative, category="artifact",
            message=f"the mesh {relative} is not in the bundle",
            next_action="Export the bundle again, or supply the file.")])
    try:
        decoded = decode(file, relative, root=bundle)
    except WorkspaceError as error:
        raise DiagnosticError(list(error.diagnostics)) from error
    if decoded.up_axis not in (None, "Z_UP"):
        raise DiagnosticError([Diagnostic(
            code="MESH_UP_AXIS_UNSUPPORTED", entity=relative, category="artifact",
            observed=decoded.up_axis, expected="Z_UP",
            message=f"{relative} is {decoded.up_axis}; viewers differ in how they turn it, so "
                    "it is not converted",
            next_action="Re-export the mesh with Z up.")])
    if decoded.primitive != "triangles" or not decoded.triangles:
        raise DiagnosticError([Diagnostic(
            code="MESH_EMPTY", entity=relative, category="artifact",
            message=f"{relative} has no triangles",
            next_action="Give a mesh with faces.")])
    unit = decoded.metres_per_unit or 1.0
    rgba = dae_colour(file.read_bytes()) if file.suffix.lower() == ".dae" else None
    points = [(x * unit, y * unit, z * unit) for x, y, z in decoded.points]
    data = file.read_bytes()
    info = {"unit_m": unit, "triangles": len(decoded.triangles),
            "sha256": hashlib.sha256(data).hexdigest(),
            "textures": [r.target for r in decoded.references if r.kind == "texture"],
            "rgba": list(rgba) if rgba else None}
    return _Mesh(relative, points, list(decoded.triangles)), info


def dae_colour(data: bytes) -> tuple[float, float, float, float] | None:
    """The diffuse colour of a DAE whose effects all have the same one, else None."""
    from rdsa.workspace.errors import WorkspaceError
    from rdsa.workspace.safe_xml import parse_xml

    try:
        root = parse_xml(data)
    except WorkspaceError:
        return None
    found = set()
    for element in root.iter():
        if element.tag.rsplit("}", 1)[-1] != "diffuse":
            continue
        for child in element:
            if child.tag.rsplit("}", 1)[-1] == "color" and child.text:
                values = [float(v) for v in child.text.split()[:4]]
                found.add(tuple(values + [1.0] * (4 - len(values))))
            elif child.tag.rsplit("}", 1)[-1] == "texture":
                return None
    return found.pop() if len(found) == 1 else None  # type: ignore[return-value]


# The scene -----------------------------------------------------------------------------------


def check_pose(model: ResolvedModel, pose: dict[str, float]) -> dict[str, float]:
    """The pose, refused if it names a joint that cannot take it or leaves a joint's limits."""
    problems = []
    joints = {joint.name: joint for joint in model.joints}
    for name, value in sorted(pose.items()):
        joint = joints.get(name)
        if joint is None or joint.type not in MOVING:
            problems.append(Diagnostic(
                code="GLTF_POSE_JOINT_UNKNOWN", entity=name, path=f"options.pose.{name}",
                expected=sorted(j.name for j in model.joints if j.type in MOVING
                                and j.mimic is None)[:20],
                message=f"{name} is not a moving joint of the model",
                next_action="Name a revolute, continuous or prismatic joint."))
            continue
        if joint.mimic is not None:
            problems.append(Diagnostic(
                code="GLTF_POSE_JOINT_MIMIC", entity=name, path=f"options.pose.{name}",
                message=f"{name} follows {joint.mimic.joint}; set that joint instead",
                next_action=f"Give a value for {joint.mimic.joint}."))
            continue
        limit = joint.limit
        low = limit.lower if limit is not None and joint.type != "continuous" else None
        high = limit.upper if limit is not None and joint.type != "continuous" else None
        if (low is not None and value < low - 1e-12) or (high is not None
                                                         and value > high + 1e-12):
            problems.append(Diagnostic(
                code="GLTF_POSE_OUT_OF_LIMITS", entity=name, path=f"options.pose.{name}",
                observed=value, expected=[low, high],
                unit="m" if joint.type == "prismatic" else "rad",
                message=f"{name} = {value} is outside its limits [{low}, {high}]",
                next_action="Give a value within the joint's limits."))
    if problems:
        raise DiagnosticError(problems)
    return dict(sorted(pose.items()))


def _matrix(transform: Transform) -> list[float]:
    """x, y, z, then the rotation by rows, as rdsa.contracts.model.Frame.pose_at_zero."""
    rotation, position = transform
    return [*map(float, position), *(float(v) for row in rotation for v in row)]


def _apply(transform: Transform, point) -> tuple[float, float, float]:
    r, p = transform
    return tuple(sum(r[i][k] * point[k] for k in range(3)) + p[i]  # type: ignore[return-value]
                 for i in range(3))


def _union(a, b):
    if a is None:
        return b
    if b is None:
        return a
    return ([min(a[0][i], b[0][i]) for i in range(3)], [max(a[1][i], b[1][i]) for i in range(3)])


def _bounds_of(points) -> list[list[float]] | None:
    if not points:
        return None
    return [[min(p[i] for p in points) for i in range(3)],
            [max(p[i] for p in points) for i in range(3)]]


def write(model: ResolvedModel, bundle: Path, out: Path, name: str, *,
          colors: dict[str, tuple[float, ...]], container: Container = "glb",
          pose: dict[str, float] | None = None, collision: bool = False,
          revision: str | None = None, licenses: list[str] | None = None,
          missing_textures: list[str] | None = None) -> Result:
    """Write the scene of model, whose mesh paths are relative to bundle, into out."""
    pose = check_pose(model, pose or {})
    links = tree(model)
    world = links.world_at(pose)
    zero = links.world_at({})
    builder = Builder()
    result = Result()
    root = builder.node(name, (UP_MATRIX, (0.0, 0.0, 0.0)),  # type: ignore[arg-type]
                        extras={"rdsa": {"role": "axes", "from": "z_up", "to": "y_up"}})
    meshes: dict[tuple[str, int], tuple[int, dict, list]] = {}
    shapes: dict[tuple, int] = {}
    frames: dict[str, Any] = {}
    sidecar_links: dict[str, Any] = {}
    sidecar_geometry: list[dict] = []
    total = None
    uncoloured = 0
    material_lost: set[str] = set()
    textures: dict[str, list[str]] = {}

    def geometry_mesh(geometry: Geometry, link: str) -> tuple[int, list, str] | None:
        nonlocal uncoloured
        rgba = colors.get(geometry.material or "") if geometry.role == "visual" else None
        if geometry.role == "collision":
            material = builder.material("rdsa_collision", COLLISION_RGBA)
            material_name = "rdsa_collision"
        else:
            relative = (geometry.uri or "").removeprefix("file://")
            own = None
            if rgba is None and geometry.shape == "mesh" and relative.lower().endswith(".dae") \
                    and (bundle / relative).is_file():
                own = dae_colour((bundle / relative).read_bytes())
            if rgba is None and own is None:
                uncoloured += 1
            material_name = (geometry.material or "rdsa_default") if rgba is not None \
                else ("dae:" + relative if own is not None else "rdsa_default")
            material = builder.material(material_name, rgba or own or DEFAULT_RGBA)
        if geometry.shape == "mesh":
            relative = (geometry.uri or "").removeprefix("file://")
            if "://" in relative or relative.startswith("/") or not relative:
                raise DiagnosticError([Diagnostic(
                    code="MESH_OUTSIDE_BUNDLE", entity=link, observed=geometry.uri,
                    category="artifact", message=f"{geometry.uri} is not a file of the bundle",
                    next_action="Export from the URDF bundle of the model.")])
            key = (relative, material)
            if key not in meshes:
                mesh, info = read_mesh(bundle, relative)
                meshes[key] = (builder.mesh(mesh, material), info, mesh.points)
                if info["textures"]:
                    textures.setdefault(relative, []).extend(info["textures"])
                if relative.lower().endswith(".dae") and geometry.role == "visual" \
                        and info["rgba"] is None:
                    material_lost.add(relative)
            index, _info, points = meshes[key]
            return index, points, material_name or "rdsa_default"
        if geometry.shape in ("box", "cylinder", "sphere"):
            size = geometry.size
            if geometry.shape == "box":
                points, triangles = box(size["size"])
            elif geometry.shape == "cylinder":
                points, triangles = cylinder(size["radius"][0], size["length"][0])
            else:
                points, triangles = sphere(size["radius"][0])
            key2 = (geometry.shape, tuple(sorted((k, tuple(v)) for k, v in size.items())),
                    material)
            if key2 not in shapes:
                shapes[key2] = builder.mesh(_Mesh(f"{geometry.shape}:{link}", points,
                                                  triangles), material)
            return shapes[key2], points, material_name or "rdsa_default"
        result.losses.append({"kind": "unsupported", "feature": f"geometry.{geometry.shape}",
                              "source_entity": link,
                              "detail": f"a {geometry.shape} is not drawn"})
        return None

    nodes: dict[str, int] = {}
    for link_name in links.order():
        joint = links.parent_joint.get(link_name)
        if joint is None:
            local: Transform = world[link_name]
            parent = root
        else:
            local = mul(inverse(world[joint.parent]), world[link_name])
            parent = nodes[joint.parent]
        index = builder.node(link_name, local, parent=parent,
                             extras={"rdsa": {"link": link_name}})
        nodes[link_name] = index
        link = links.links[link_name]
        link_bounds = None
        counts = {"visual": 0, "collision": 0}
        for geometry in link.geometry:
            if geometry.shape == "none":
                continue
            if geometry.role == "collision" and not collision:
                continue
            found = geometry_mesh(geometry, link_name)
            if found is None:
                continue
            mesh_index, points, material_name = found
            i = counts[geometry.role]
            counts[geometry.role] += 1
            label = geometry.name or str(i)
            placement = of_origin(geometry.origin)
            scale = tuple(geometry.scale) if geometry.scale else (1.0, 1.0, 1.0)
            node_index = builder.node(
                f"{link_name}/{geometry.role}/{label}", placement, mesh=mesh_index,
                scale=scale, parent=index,  # type: ignore[arg-type]
                extras={"rdsa": {"role": geometry.role, "link": link_name,
                                 **({"source": geometry.uri} if geometry.uri else {})}})
            node_name = builder.nodes[node_index]["name"]
            placed = mul(world[link_name], placement)
            moved = [_apply(placed, (p[0] * scale[0], p[1] * scale[1], p[2] * scale[2]))
                     for p in points]
            bounds = _bounds_of(moved)
            sidecar_geometry.append({
                "node": node_name, "node_index": node_index, "link": link_name,
                "role": geometry.role, "shape": geometry.shape,
                "source": geometry.uri, "material": material_name,
                "rgba": builder.materials[builder.meshes[mesh_index]["primitives"][0]
                                          ["material"]]["pbrMetallicRoughness"]
                ["baseColorFactor"],
                "scale": list(scale), "bounds_m": bounds})
            if geometry.role == "visual":
                link_bounds = _union(link_bounds, bounds)
        total = _union(total, link_bounds)
        sidecar_links[link_name] = {
            "node": builder.nodes[index]["name"], "node_index": index,
            "joint": joint.name if joint is not None else None,
            "pose_m": _matrix(world[link_name]),
            "visual_bounds_m": link_bounds,
            **({"inertial": {"mass_kg": link.inertial.mass_kg,
                             "com_xyz_m": list(link.inertial.origin.xyz),
                             "provenance": link.inertial.trace.provenance}}
               if link.inertial is not None else {})}
    for frame in model.frames:
        if frame.link not in nodes:
            continue
        p = frame.pose_at_zero
        frame_zero: Transform = (tuple(tuple(p[3 + 3 * r + c] for c in range(3))  # type: ignore
                                       for r in range(3)), tuple(p[:3]))
        local = mul(inverse(zero[frame.link]), frame_zero)
        index = builder.node(f"frame:{frame.name}", local, parent=nodes[frame.link],
                             extras={"rdsa": {"frame": frame.name, "link": frame.link}})
        frames[frame.name] = {"node": builder.nodes[index]["name"], "node_index": index,
                              "link": frame.link, "pose_m": _matrix(mul(world[frame.link],
                                                                        local))}
    joints = {joint.name: {
        "type": joint.type, "parent": joint.parent, "child": joint.child,
        "axis": list(joint.axis) if joint.axis else None,
        "limit": joint.limit.model_dump(mode="json") if joint.limit else None,
        "mimic": joint.mimic.model_dump(mode="json") if joint.mimic else None,
        "value": (pose.get(joint.name, 0.0) if joint.mimic is None else
                  pose.get(joint.mimic.joint, 0.0) * joint.mimic.multiplier
                  + joint.mimic.offset) if joint.type in MOVING else None}
        for joint in model.joints}
    for relative, pictures in sorted(textures.items()):
        result.losses.append({"kind": "unsupported", "feature": "material.texture",
                              "source_entity": relative,
                              "detail": "textures are not carried: " + ", ".join(
                                  sorted(set(pictures))[:5])})
    for picture in sorted(missing_textures or ()):
        result.losses.append({"kind": "unsupported", "feature": "material.texture",
                              "source_entity": picture,
                              "detail": "the texture is not available, so it is not drawn"})
    for relative in sorted(material_lost):
        result.losses.append({"kind": "approximated", "feature": "material.mesh_color",
                              "source_entity": relative,
                              "detail": "the DAE has several colours or a texture; the "
                                        "link's URDF material, or grey, is used"})
    if uncoloured:
        result.assumptions.append(f"{uncoloured} visual geometries have no material in the "
                                  "URDF and are drawn grey (rdsa_default).")
    scope = {"scope": "visualization", "format": FORMAT, "exporter": VERSION,
             "model": model.name, "revision": revision,
             "pose": "reference" if not pose else "given", "joint_values": pose,
             "axes": {"model_up": "+Z", "gltf_up": "+Y", "root_node": name,
                      "root_rotation_xyzw": list(UP)},
             "collision_overlay": collision, "licenses": sorted(licenses or [])}
    result.frames = {
        **scope,
        "not": ["joints", "dynamics", "collision model", "simulation readiness"],
        "links": sidecar_links, "frames": frames, "joints": joints,
        "geometry": sidecar_geometry, "visual_bounds_m": total,
        "meshes": {key[0]: info for key, (_i, info, _p) in sorted(meshes.items())},
        "counts": {"nodes": len(builder.nodes), "meshes": len(builder.meshes),
                   "geometry_nodes": len(sidecar_geometry),
                   "materials": len(builder.materials)}}
    entry = f"{name}.glb" if container == "glb" else f"{name}.gltf"
    result.frames["container"] = container
    result.frames["entry"] = entry
    # The whole sidecar is in the file too, so that a GLB copied alone still maps its nodes.
    asset = {"version": "2.0", "generator": f"Robot Description Setup Assistant {VERSION}",
             "copyright": "; ".join(sorted(licenses or [])) or "see licenses/",
             "extras": {"rdsa": {**result.frames, "sidecar": f"{name}.frames.json"}}}
    out.mkdir(parents=True, exist_ok=True)
    if container == "glb":
        document = builder.document(name, [root], asset, None)
        (out / f"{name}.glb").write_bytes(glb(document, bytes(builder.data)))
        result.files.append(f"{name}.glb")
    else:
        document = builder.document(name, [root], asset, f"{name}.bin")
        (out / f"{name}.bin").write_bytes(bytes(builder.data))
        (out / f"{name}.gltf").write_text(json.dumps(document, indent=1, sort_keys=True),
                                          encoding="utf-8")
        result.files += [f"{name}.gltf", f"{name}.bin"]
    (out / f"{name}.frames.json").write_text(json.dumps(result.frames, indent=2,
                                                        sort_keys=True), encoding="utf-8")
    result.files.append(f"{name}.frames.json")
    result.assumptions.append(
        "Visualization only: no joint, mass or collision model is written into the scene; the "
        "sidecar records joints and inertials as data.")
    result.assumptions.append(
        "glTF is +Y up: the root node turns the +Z-up model by -90 degrees about X.")
    return result
