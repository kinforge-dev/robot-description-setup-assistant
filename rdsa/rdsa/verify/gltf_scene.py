"""Check a gltf_scene export (#261) from its own files, wherever it was moved to.

Levels:

- ``generated``: ``gltf_structure`` reads the container with the standard library: a GLB must
  need no other file, a .gltf folder must resolve every buffer inside itself, the scene must say
  it is visualization only, and every material the sidecar requires must be there with its
  colour. ``gltf_frames`` works out each node's pose from the file's own transforms, turns the
  +Y-up root back to the +Z-up model, and compares link and frame poses and the bounds of each
  geometry with the sidecar.
- ``reload``: ``gltf_reload`` reopens the scene with trimesh, a loader RDSA did not write, and
  compares link poses, mesh and node counts, bounds and colours with the sidecar. Without
  trimesh it is not_run, never a pass.

The sidecar is ``<name>.frames.json``; a GLB copied alone carries the same in
``asset.extras.rdsa``.
"""
from __future__ import annotations

import json
import math
import struct
from pathlib import Path, PurePosixPath
from typing import Any
from urllib.parse import unquote

from rdsa.contracts.diagnostics import Check, Diagnostic
from rdsa.contracts.evidence import Runtime

LEVELS = {"generated": ("gltf_structure", "gltf_frames"), "reload": ("gltf_reload",)}
POSITION_M = 1e-6
ROTATION = 1e-6
PHYSICS = ("KHR_physics_rigid_bodies", "KHR_implicit_shapes", "OMI_physics_body",
           "OMI_physics_joint", "MSFT_physics")
Matrix4 = list[list[float]]


class Problem(Exception):
    def __init__(self, diagnostic: Diagnostic) -> None:
        super().__init__(diagnostic.message)
        self.diagnostic = diagnostic


def _problem(code: str, message: str, entity: str | None = None, **more: Any) -> Diagnostic:
    return Diagnostic(code=code, message=message, entity=entity, category="artifact", **more)


def runtime() -> tuple[Runtime, ...]:
    try:
        import trimesh
    except ImportError:
        return (Runtime(name="trimesh", version=None,
                        detail="pip install -r rdsa/requirements-sim.txt"),)
    return (Runtime(name="trimesh", version=trimesh.__version__),)


def locate(path: Path) -> Path:
    """The .glb or .gltf of an export: the file, its folder, or the folder above it."""
    if path.is_file():
        return path
    for folder in (path, *(sorted(c for c in path.iterdir() if c.is_dir())
                           if path.is_dir() else [])):
        found = sorted(folder.glob("*.glb")) + sorted(folder.glob("*.gltf"))
        if found:
            return found[0]
    raise Problem(_problem("ARTIFACT_NOT_FOUND", "no .glb or .gltf here", path.name,
                           next_action="Give the folder of the export or its scene file."))


def read(entry: Path) -> tuple[dict, list[bytes], list[str]]:
    """The document, its buffers, and the files it needed besides itself."""
    data = entry.read_bytes()
    needed: list[str] = []
    binary = None
    if entry.suffix.lower() == ".glb":
        if data[:4] != b"glTF" or len(data) < 20:
            raise Problem(_problem("GLTF_MALFORMED", "not a GLB container", entry.name))
        version, total = struct.unpack("<II", data[4:12])
        if version != 2 or total != len(data):
            raise Problem(_problem("GLTF_MALFORMED", "the GLB header does not match the file",
                                   entry.name, observed=[version, total], expected=[2, len(data)]))
        offset, chunks = 12, []
        while offset < len(data):
            length, kind = struct.unpack("<II", data[offset:offset + 8])
            chunks.append((kind, data[offset + 8:offset + 8 + length]))
            offset += 8 + length
        document = json.loads(chunks[0][1].decode("utf-8"))
        binary = chunks[1][1] if len(chunks) > 1 else None
    else:
        document = json.loads(data.decode("utf-8"))
    buffers = []
    for index, buffer in enumerate(document.get("buffers", [])):
        uri = buffer.get("uri")
        if uri is None:
            if binary is None:
                raise Problem(_problem("GLTF_MALFORMED", f"buffer {index} has no data",
                                       entry.name))
            content = binary
        elif uri.startswith("data:"):
            import base64

            content = base64.b64decode(uri.split(",", 1)[1])
        else:
            if entry.suffix.lower() == ".glb":
                raise Problem(_problem(
                    "GLTF_EXTERNAL_FILE", f"the GLB needs another file, {uri}", entry.name,
                    next_action="A GLB of gltf_scene holds all its data; export it again."))
            relative = PurePosixPath(unquote(uri))
            if ":" in uri.split("/", 1)[0] or relative.is_absolute() or ".." in relative.parts:
                raise Problem(_problem(
                    "GLTF_REFERENCE_OUTSIDE", f"{uri} is not a file beside the scene",
                    entry.name, next_action="Keep every buffer in the folder of the .gltf."))
            file = entry.parent / relative
            if not file.is_file():
                raise Problem(_problem(
                    "GLTF_REFERENCE_MISSING", f"{uri} does not resolve beside {entry.name}",
                    uri, next_action="Move the whole folder of the export, not one file."))
            content = file.read_bytes()
            needed.append(relative.as_posix())
        if len(content) < buffer.get("byteLength", 0):
            raise Problem(_problem("GLTF_MALFORMED", f"buffer {index} is shorter than declared",
                                   entry.name, observed=len(content),
                                   expected=buffer.get("byteLength")))
        buffers.append(content)
    for image in document.get("images", []):
        if "uri" in image:
            needed.append(image["uri"])
    return document, buffers, needed


def sidecar(entry: Path, document: dict) -> dict:
    file = entry.parent / f"{entry.stem}.frames.json"
    if file.is_file():
        return json.loads(file.read_text(encoding="utf-8"))
    embedded = document.get("asset", {}).get("extras", {}).get("rdsa")
    if not isinstance(embedded, dict) or "links" not in embedded:
        raise Problem(_problem("GLTF_SIDECAR_MISSING", "neither a sidecar nor asset.extras.rdsa "
                               "maps links to nodes", entry.name))
    return embedded


# Transforms ----------------------------------------------------------------------------------


def _mul(a: Matrix4, b: Matrix4) -> Matrix4:
    return [[sum(a[i][k] * b[k][j] for k in range(4)) for j in range(4)] for i in range(4)]


def node_matrix(node: dict) -> Matrix4:
    if "matrix" in node:
        m = node["matrix"]  # column-major
        return [[m[c * 4 + r] for c in range(4)] for r in range(4)]
    x, y, z, w = node.get("rotation", [0.0, 0.0, 0.0, 1.0])
    sx, sy, sz = node.get("scale", [1.0, 1.0, 1.0])
    tx, ty, tz = node.get("translation", [0.0, 0.0, 0.0])
    r = [[1 - 2 * (y * y + z * z), 2 * (x * y - z * w), 2 * (x * z + y * w)],
         [2 * (x * y + z * w), 1 - 2 * (x * x + z * z), 2 * (y * z - x * w)],
         [2 * (x * z - y * w), 2 * (y * z + x * w), 1 - 2 * (x * x + y * y)]]
    return [[r[0][0] * sx, r[0][1] * sy, r[0][2] * sz, tx],
            [r[1][0] * sx, r[1][1] * sy, r[1][2] * sz, ty],
            [r[2][0] * sx, r[2][1] * sy, r[2][2] * sz, tz], [0.0, 0.0, 0.0, 1.0]]


# glTF +Y up back to the model's +Z up: +90 degrees about X.
DOWN: Matrix4 = [[1.0, 0.0, 0.0, 0.0], [0.0, 0.0, -1.0, 0.0], [0.0, 1.0, 0.0, 0.0],
                 [0.0, 0.0, 0.0, 1.0]]


def world_matrices(document: dict) -> dict[int, Matrix4]:
    """Every node of the scene in the model's frame (+Z up)."""
    nodes = document.get("nodes", [])
    found: dict[int, Matrix4] = {}
    scene = document.get("scenes", [{}])[document.get("scene", 0)]
    todo = [(index, DOWN) for index in scene.get("nodes", [])]
    while todo:
        index, parent = todo.pop()
        if index in found:
            raise Problem(_problem("GLTF_MALFORMED", f"node {index} is placed twice"))
        found[index] = _mul(parent, node_matrix(nodes[index]))
        todo.extend((child, found[index]) for child in nodes[index].get("children", []))
    return found


def as_pose(m: Matrix4) -> list[float]:
    """x, y, z, then the rotation by rows (scale removed by normalising the columns)."""
    columns = [math.sqrt(sum(m[r][c] ** 2 for r in range(3))) or 1.0 for c in range(3)]
    return [m[0][3], m[1][3], m[2][3],
            *(m[r][c] / columns[c] for r in range(3) for c in range(3))]


def pose_error(a: list[float], b: list[float]) -> tuple[float, float]:
    position = math.sqrt(sum((a[i] - b[i]) ** 2 for i in range(3)))
    rotation = max(abs(a[i] - b[i]) for i in range(3, 12))
    return position, rotation


def positions(document: dict, buffers: list[bytes], mesh: int) -> list[tuple[float, ...]]:
    out = []
    for primitive in document["meshes"][mesh]["primitives"]:
        accessor = document["accessors"][primitive["attributes"]["POSITION"]]
        view = document["bufferViews"][accessor["bufferView"]]
        start = view.get("byteOffset", 0) + accessor.get("byteOffset", 0)
        stride = view.get("byteStride", 12)
        data = buffers[view["buffer"]]
        out += [struct.unpack_from("<3f", data, start + i * stride)
                for i in range(accessor["count"])]
    return out


def bounds_of(points) -> list[list[float]]:
    return [[min(p[i] for p in points) for i in range(3)],
            [max(p[i] for p in points) for i in range(3)]]


def bounds_error(a, b) -> float:
    if a is None or b is None:
        return 0.0 if a == b else math.inf
    return max(abs(a[k][i] - b[k][i]) for k in range(2) for i in range(3))


def bounds_tolerance(b) -> float:
    size = max((abs(v) for corner in (b or [[0.0] * 3]) for v in corner), default=0.0)
    return POSITION_M + 1e-6 * size


# The checks ----------------------------------------------------------------------------------


def structure(entry: Path, document: dict, needed: list[str], frames: dict) -> Check:
    problems = []
    if entry.suffix.lower() == ".glb" and needed:
        problems.append(_problem("GLTF_EXTERNAL_FILE", "the GLB needs other files", entry.name,
                                 observed=needed))
    scope = document.get("asset", {}).get("extras", {}).get("rdsa", {}).get("scope")
    if scope != "visualization":
        problems.append(_problem("GLTF_SCOPE_MISSING", "the scene does not say it is "
                                 "visualization only", entry.name, observed=scope,
                                 expected="visualization"))
    physics = sorted(set(document.get("extensionsUsed", [])) & set(PHYSICS))
    if physics:
        problems.append(_problem("GLTF_PHYSICS_PRESENT", "a visual scene must not carry a "
                                 "physics model", entry.name, observed=physics))
    materials = document.get("materials", [])
    nodes = document.get("nodes", [])
    for item in frames.get("geometry", []):
        index = item["node_index"]
        node = nodes[index] if index < len(nodes) else {}
        if node.get("name") != item["node"] or "mesh" not in node:
            problems.append(_problem("GLTF_NODE_MISSING", f"{item['node']} is not node {index}",
                                     item["node"]))
            continue
        material = materials[document["meshes"][node["mesh"]]["primitives"][0]["material"]]
        rgba = material.get("pbrMetallicRoughness", {}).get("baseColorFactor", [1, 1, 1, 1])
        if material.get("name") != item["material"] or max(
                abs(a - b) for a, b in zip(rgba, item["rgba"], strict=True)) > 1e-6:
            problems.append(_problem("GLTF_MATERIAL_MISMATCH",
                                     f"{item['node']} has {material.get('name')} {rgba}",
                                     item["node"], expected=[item["material"], item["rgba"]]))
    counts = frames.get("counts", {})
    for key, observed in (("meshes", len(document.get("meshes", []))),
                          ("nodes", len(nodes)), ("materials", len(materials))):
        if counts.get(key) != observed:
            problems.append(_problem("GLTF_COUNT_MISMATCH", f"{observed} {key}, the sidecar "
                                     f"says {counts.get(key)}", key, observed=observed,
                                     expected=counts.get(key)))
    return Check(id="gltf_structure", status="fail" if problems else "pass",
                 diagnostics=tuple(problems),
                 summary=f"{entry.name}: {len(nodes)} nodes, {len(document.get('meshes', []))}"
                         f" meshes, {len(materials)} materials"
                         + (f", needs {', '.join(needed)}" if needed else ", no other file"))


def poses(document: dict, buffers: list[bytes], frames: dict) -> Check:
    problems = []
    worlds = world_matrices(document)
    nodes = document["nodes"]
    worst = (0.0, 0.0, 0.0)
    for kind in ("links", "frames"):
        for name, item in frames.get(kind, {}).items():
            index = item["node_index"]
            if index not in worlds or nodes[index].get("name") != item["node"]:
                problems.append(_problem("GLTF_NODE_MISSING", f"{name} has no node {index}",
                                         name))
                continue
            position, rotation = pose_error(as_pose(worlds[index]), item["pose_m"])
            worst = (max(worst[0], position), max(worst[1], rotation), worst[2])
            if position > POSITION_M or rotation > ROTATION:
                problems.append(_problem(
                    "GLTF_POSE_MISMATCH", f"{name} is {position:.3g} m and {rotation:.3g} "
                    "away from its pose", name, observed=as_pose(worlds[index]),
                    expected=item["pose_m"], unit="m"))
    for item in frames.get("geometry", []):
        index = item["node_index"]
        if index not in worlds:
            continue
        m = worlds[index]
        moved = [tuple(sum(m[r][c] * p[c] for c in range(3)) + m[r][3] for r in range(3))
                 for p in positions(document, buffers, nodes[index]["mesh"])]
        error = bounds_error(bounds_of(moved), item["bounds_m"])
        worst = (worst[0], worst[1], max(worst[2], error))
        if error > bounds_tolerance(item["bounds_m"]):
            problems.append(_problem(
                "GLTF_BOUNDS_MISMATCH", f"{item['node']} is {error:.3g} m off its bounds",
                item["node"], observed=bounds_of(moved), expected=item["bounds_m"], unit="m"))
    return Check(id="gltf_frames", status="fail" if problems else "pass",
                 diagnostics=tuple(problems[:20]),
                 summary=f"{len(frames.get('links', {}))} links, {len(frames.get('frames', {}))}"
                         f" frames, {len(frames.get('geometry', []))} geometry nodes; largest "
                         f"differences {worst[0]:.2g} m, {worst[1]:.2g} in rotation, "
                         f"{worst[2]:.2g} m in bounds")


def verify(path: Path, level: str = "generated") -> list[Check]:
    if level not in LEVELS:
        raise ValueError(f"a glTF scene has the levels {', '.join(LEVELS)}")
    try:
        entry = locate(path)
        document, buffers, needed = read(entry)
        frames = sidecar(entry, document)
    except Problem as problem:
        return [Check(id=LEVELS[level][0], status="fail", diagnostics=(problem.diagnostic,))] \
            + [Check(id=c, status="not_run", summary="the scene could not be read")
               for c in LEVELS[level][1:]]
    except (ValueError, KeyError, IndexError, struct.error) as error:
        return [Check(id=LEVELS[level][0], status="fail", diagnostics=(_problem(
            "GLTF_MALFORMED", f"{type(error).__name__}: {error}", path.name),))]
    if level == "generated":
        return [structure(entry, document, needed, frames), poses(document, buffers, frames)]
    from . import gltf_reload

    return [gltf_reload.check(entry, frames)]
