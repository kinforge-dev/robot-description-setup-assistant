"""Read the points and triangles of an STL, OBJ, COLLADA, glTF or PLY file, bounded and offline.

Nothing here changes a file, follows a link out of the workspace or fetches a URL: a reference to
another file (an OBJ's material library, a COLLADA image) is recorded and checked by the
inventory, never opened by the decoder. A file that cannot be read raises a MESH_ diagnostic; a
guessed shape is never returned.

Points stay in the file's own numbers. A COLLADA file's node transforms (matrix, translate,
rotate, scale) are applied, as every viewer applies them, and recorded as ``authored``; its
``<unit meter>`` and ``<up_axis>`` are only read here. Applying them is ingest.normalize's job,
exactly once. glTF (gltf.py) and PLY (ply.py) follow the same rules; a glTF buffer beside the
file is the one reference a decoder opens, because the triangles are in it.
"""
from __future__ import annotations

import math
import re
import struct
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

from rdsa.cancel import stop_requested
from rdsa.workspace.errors import WorkspaceError
from rdsa.workspace.limits import Limits
from rdsa.workspace.safe_xml import parse_xml

Point = tuple[float, float, float]
Triangle = tuple[int, int, int]
Matrix4 = tuple[tuple[float, ...], ...]
FORMATS = {".stl": "model/stl", ".obj": "model/obj", ".dae": "model/vnd.collada+xml",
           ".gltf": "model/gltf+json", ".glb": "model/gltf-binary", ".ply": "application/x-ply"}
MAX_TRIANGLES = 1_000_000  # about 1.6 GB of peak memory, see docs/geometry-ingestion.md
_POLL = 4096  # triangles between looks at the stop event


@dataclass(frozen=True)
class Reference:
    """Another file a mesh needs: an OBJ material library or texture, or a COLLADA image."""

    kind: Literal["material", "texture", "geometry"]
    target: str  # as the file writes it
    line: int | None = None


@dataclass
class Decoded:
    format: Literal["stl", "obj", "dae", "gltf", "glb", "ply"]
    points: list[Point] = field(default_factory=list)
    triangles: list[Triangle] = field(default_factory=list)
    references: list[Reference] = field(default_factory=list)
    metres_per_unit: float | None = None  # what the file says (COLLADA only)
    up_axis: str | None = None  # what the file says (COLLADA only), such as Z_UP
    authored: bool = False  # node transforms other than the identity were applied
    welded: bool = False  # points are shared between triangles, as OBJ and COLLADA index them
    primitive: Literal["triangles", "points"] = "triangles"  # points: a cloud, no faces (PLY)
    instances: int = 0  # extra placements of a mesh already placed once (glTF, COLLADA nodes)
    mirrored: int = 0  # placements with a mirroring transform; their winding was reversed
    dropped: list[str] = field(default_factory=list)  # what the file has and was not read


def _malformed(entity: str, message: str, evidence: str | None = None) -> WorkspaceError:
    return WorkspaceError("MESH_MALFORMED", message, entity=entity, evidence=evidence,
                          next_action="Export the mesh again from its CAD tool, or check that "
                                      "this is the file you meant.")


def _check_stop(count: int, entity: str) -> None:
    if count % _POLL == 1 and stop_requested().is_set():
        raise WorkspaceError("JOB_CANCELLED", "reading the mesh was cancelled", entity=entity,
                             next_action="Start the inspection again when you are ready.")


def _too_many(entity: str, count: int, limit: int) -> WorkspaceError:
    return WorkspaceError("MESH_TOO_LARGE", "the mesh has more triangles than allowed",
                          entity=entity, expected=limit, observed=count,
                          next_action="Simplify the mesh first, or raise the triangle limit.")


def decode(path: Path, entity: str, limits: Limits | None = None,
           max_triangles: int = MAX_TRIANGLES, root: Path | None = None) -> Decoded:
    """Points and triangles of one mesh file; entity is its path as the caller wrote it.

    root bounds where a glTF may read a buffer from (the input root); by default the file's
    own folder."""
    limits = limits or Limits()
    suffix = path.suffix.lower()
    if suffix not in FORMATS:
        raise WorkspaceError("MESH_FORMAT_UNSUPPORTED", "only STL, OBJ, DAE, glTF, GLB and PLY "
                             "files are read as meshes", entity=entity, observed=suffix,
                             expected=sorted(FORMATS),
                             next_action="Convert the mesh to one of them; see "
                                         "rdsa.geometry.formats.readers() for CAD files.")
    size = path.stat().st_size
    if size > limits.max_file_bytes:
        raise WorkspaceError("MESH_TOO_LARGE", "the mesh file is larger than allowed",
                             entity=entity, expected=limits.max_file_bytes, observed=size,
                             unit="byte", next_action="Simplify the mesh first.")
    data = path.read_bytes()
    if suffix in (".gltf", ".glb"):
        return _gltf(data, entity, path, root, limits, max_triangles)
    if suffix == ".ply":
        return _ply(data, entity, max_triangles)
    reader: Callable[[bytes, str, Limits, int], Decoded] = {
        ".stl": _stl, ".obj": _obj, ".dae": _dae}[suffix]
    return reader(data, entity, limits, max_triangles)


def _gltf(data: bytes, entity: str, path: Path, root: Path | None, limits: Limits,
          max_triangles: int) -> Decoded:
    from rdsa.geometry import gltf

    try:
        found = gltf.read(data, entity, path, root, max_triangles, limits.max_file_bytes,
                          _check_stop)
    except (struct.error, ValueError, TypeError, KeyError, IndexError) as error:
        if isinstance(error, WorkspaceError):
            raise
        raise _malformed(entity, "the glTF file cannot be read", str(error)) from None
    points, triangles, dropped = found["points"], found["triangles"], found["dropped"]
    primitive: Literal["triangles", "points"] = "triangles"
    if not triangles and found["loose"]:
        points, primitive = found["loose"], "points"
    elif found["loose"]:
        dropped = sorted({*dropped, "point primitives beside triangles"})
    refs = [Reference(kind="geometry", target=u) for u in found["references"]
            if u not in found["images"]] + [Reference(kind="texture", target=u)
                                            for u in found["images"]]
    return Decoded(format="glb" if data[:4] == b"glTF" else "gltf", points=points,
                   triangles=triangles, references=refs, metres_per_unit=1.0, up_axis="Y_UP",
                   authored=found["authored"], welded=True, primitive=primitive,
                   instances=found["instances"], mirrored=found["mirrored"], dropped=dropped)


def _ply(data: bytes, entity: str, max_triangles: int) -> Decoded:
    from rdsa.geometry import ply

    try:
        found = ply.read(data, entity, max_triangles, _check_stop)
    except (struct.error, ValueError, KeyError, IndexError) as error:
        if isinstance(error, WorkspaceError):
            raise
        raise _malformed(entity, "the PLY file cannot be read", str(error)) from None
    return Decoded(format="ply", points=found["points"], triangles=found["triangles"],
                   welded=True, primitive="triangles" if found["faces"] else "points",
                   dropped=found["dropped"])


# STL -----------------------------------------------------------------------------------------


def _stl(data: bytes, entity: str, _limits: Limits, max_triangles: int) -> Decoded:
    out = Decoded("stl")
    if len(data) >= 84:
        count = struct.unpack_from("<I", data, 80)[0]
        if 84 + 50 * count == len(data):
            if count > max_triangles:
                raise _too_many(entity, count, max_triangles)
            for index in range(count):
                _check_stop(index, entity)
                v = struct.unpack_from("<9f", data, 84 + 50 * index + 12)
                base = len(out.points)
                out.points += [(v[0], v[1], v[2]), (v[3], v[4], v[5]), (v[6], v[7], v[8])]
                out.triangles.append((base, base + 1, base + 2))
            if not out.triangles:
                raise _malformed(entity, "the STL file has no triangles")
            return out
    text = data.lstrip()
    if not text.startswith(b"solid"):
        raise _malformed(entity, "not an STL file: neither binary nor ASCII STL",
                         evidence=f"{len(data)} bytes")
    corners: list[Point] = []
    for number, line in enumerate(text.splitlines(), start=1):
        _check_stop(number, entity)
        words = line.split()
        if not words or words[0] != b"vertex":
            continue
        if len(words) != 4:
            raise _malformed(entity, "an STL vertex needs three numbers", f"line {number}")
        try:
            corners.append((float(words[1]), float(words[2]), float(words[3])))
        except ValueError:
            raise _malformed(entity, "an STL vertex is not a number", f"line {number}") from None
    if not corners or len(corners) % 3:
        raise _malformed(entity, "the STL file's vertices do not form whole triangles",
                         evidence=f"{len(corners)} vertices")
    if len(corners) // 3 > max_triangles:
        raise _too_many(entity, len(corners) // 3, max_triangles)
    out.points = corners
    out.triangles = [(i, i + 1, i + 2) for i in range(0, len(corners), 3)]
    return out


# OBJ -----------------------------------------------------------------------------------------


def _obj(data: bytes, entity: str, _limits: Limits, max_triangles: int) -> Decoded:
    out = Decoded("obj", welded=True)
    for number, raw in enumerate(data.splitlines(), start=1):
        line = raw.split(b"#", 1)[0].strip()
        if not line:
            continue
        words = line.split()
        key = words[0]
        try:
            if key == b"v":
                if len(words) < 4:
                    raise ValueError
                out.points.append((float(words[1]), float(words[2]), float(words[3])))
            elif key == b"f":
                if len(words) < 4:
                    raise ValueError
                corners = []
                for word in words[1:]:
                    index = int(word.split(b"/", 1)[0])
                    index = index - 1 if index > 0 else len(out.points) + index
                    if not 0 <= index < len(out.points):
                        raise _malformed(entity, "an OBJ face names a vertex that does not exist",
                                         f"line {number}")
                    corners.append(index)
                for k in range(1, len(corners) - 1):  # a fan, as the OBJ readers do
                    _check_stop(len(out.triangles) + 1, entity)
                    out.triangles.append((corners[0], corners[k], corners[k + 1]))
                if len(out.triangles) > max_triangles:
                    raise _too_many(entity, len(out.triangles), max_triangles)
            elif key == b"mtllib":
                for name in line[len(b"mtllib"):].strip().decode("utf-8", "replace").split():
                    out.references.append(Reference("material", name, number))
        except WorkspaceError:
            raise  # a DiagnosticError is a ValueError too
        except ValueError:
            raise _malformed(entity, f"an OBJ {key.decode('ascii', 'replace')} line is not "
                             "numbers", f"line {number}") from None
    if not out.triangles:
        raise _malformed(entity, "the OBJ file has no faces")
    return out


MAP = re.compile(rb"^\s*(map_\w+|bump|disp|decal|refl)\s+(.+?)\s*$", re.M)


def mtl_textures(data: bytes) -> list[Reference]:
    """The image files an MTL file names. Options such as ``-s 1 1 1`` before the name are
    dropped; the name is the last word, as the OBJ readers take it."""
    found = []
    for match in MAP.finditer(data):
        line = data[:match.start()].count(b"\n") + 1
        words = match[2].decode("utf-8", "replace").split()
        if words:
            found.append(Reference("texture", words[-1], line))
    return found


# COLLADA -------------------------------------------------------------------------------------


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _children(element, name: str):  # type: ignore[no-untyped-def]
    return [child for child in element if _local(child.tag) == name]


def _child(element, name: str):  # type: ignore[no-untyped-def]
    found = _children(element, name)
    return found[0] if found else None


def _floats(text: str | None, entity: str, what: str) -> list[float]:
    try:
        return [float(word) for word in (text or "").split()]
    except ValueError:
        raise _malformed(entity, f"a COLLADA {what} is not numbers") from None


def _mul(a: Matrix4, b: Matrix4) -> Matrix4:
    return tuple(tuple(sum(a[i][k] * b[k][j] for k in range(4)) for j in range(4))
                 for i in range(4))


IDENTITY4: Matrix4 = tuple(tuple(1.0 if i == j else 0.0 for j in range(4)) for i in range(4))


def _node_matrix(node, entity: str) -> Matrix4:  # type: ignore[no-untyped-def]
    m = IDENTITY4
    for step in node:
        name = _local(step.tag)
        values = _floats(step.text, entity, name) if name in (
            "matrix", "translate", "rotate", "scale") else None
        if name == "matrix":
            if len(values) != 16:  # type: ignore[arg-type]
                raise _malformed(entity, "a COLLADA matrix needs 16 numbers")
            t = tuple(tuple(values[4 * i:4 * i + 4]) for i in range(4))  # type: ignore[index]
        elif name == "translate":
            x, y, z = (values or [0, 0, 0])[:3]
            t = ((1, 0, 0, x), (0, 1, 0, y), (0, 0, 1, z), (0, 0, 0, 1))
        elif name == "scale":
            x, y, z = (values or [1, 1, 1])[:3]
            t = ((x, 0, 0, 0), (0, y, 0, 0), (0, 0, z, 0), (0, 0, 0, 1))
        elif name == "rotate":
            if len(values) != 4:  # type: ignore[arg-type]
                raise _malformed(entity, "a COLLADA rotate needs an axis and an angle")
            ax, ay, az, degrees = values  # type: ignore[misc]
            norm = math.sqrt(ax * ax + ay * ay + az * az)
            if norm == 0:
                raise _malformed(entity, "a COLLADA rotate has an axis of length zero")
            ax, ay, az = ax / norm, ay / norm, az / norm
            c, s = math.cos(math.radians(degrees)), math.sin(math.radians(degrees))
            k = 1 - c
            t = ((k * ax * ax + c, k * ax * ay - s * az, k * ax * az + s * ay, 0),
                 (k * ax * ay + s * az, k * ay * ay + c, k * ay * az - s * ax, 0),
                 (k * ax * az - s * ay, k * ay * az + s * ax, k * az * az + c, 0),
                 (0, 0, 0, 1))
        else:
            continue
        m = _mul(m, tuple(tuple(float(v) for v in row) for row in t))
    return m


def _geometry(geometry, entity: str, budget: list[int]  # type: ignore[no-untyped-def]
              ) -> tuple[list[Point], list[Triangle]]:
    mesh = _child(geometry, "mesh")
    if mesh is None:
        return [], []  # a spline or a convex hull of another geometry: not a triangle mesh
    sources: dict[str, tuple[list[float], int]] = {}
    for source in _children(mesh, "source"):
        array = _child(source, "float_array")
        accessor = None
        technique = _child(source, "technique_common")
        if technique is not None:
            accessor = _child(technique, "accessor")
        stride = int(accessor.get("stride", "1")) if accessor is not None else 3
        sources[source.get("id", "")] = (_floats(array.text if array is not None else "",
                                                 entity, "float_array"), max(stride, 1))
    positions: list[float] = []
    stride = 3
    vertices = _child(mesh, "vertices")
    if vertices is not None:
        for put in _children(vertices, "input"):
            if put.get("semantic") == "POSITION":
                positions, stride = sources.get(put.get("source", "").lstrip("#"), ([], 3))
    if stride < 3:
        raise _malformed(entity, "COLLADA positions need three numbers each")
    points = [(positions[i], positions[i + 1], positions[i + 2])
              for i in range(0, len(positions) - stride + 1, stride)]
    triangles: list[Triangle] = []
    for primitive in mesh:
        kind = _local(primitive.tag)
        if kind not in ("triangles", "polylist", "polygons"):
            continue  # lines and line strips have no surface
        inputs = _children(primitive, "input")
        width = max((int(i.get("offset", "0")) for i in inputs), default=0) + 1
        offset = next((int(i.get("offset", "0")) for i in inputs
                       if i.get("semantic") == "VERTEX"), 0)
        blocks = [_child(primitive, "p")] if kind != "polygons" else _children(primitive, "p")
        counts: list[int] | None = None
        if kind == "polylist":
            counts = [int(v) for v in _floats(_child(primitive, "vcount").text
                                              if _child(primitive, "vcount") is not None
                                              else "", entity, "vcount")]
        for block in blocks:
            if block is None:
                continue
            numbers = [int(v) for v in _floats(block.text, entity, "p")]
            corners = numbers[offset::width]
            if any(not 0 <= c < len(points) for c in corners):
                raise _malformed(entity, "a COLLADA triangle names a point that does not exist")
            sizes = counts if counts is not None else (
                [len(corners)] if kind == "polygons" else [3] * (len(corners) // 3))
            if sum(sizes) != len(corners):
                raise _malformed(entity, "COLLADA vertex counts do not match the indices")
            before = len(triangles)
            at = 0
            for n in sizes:
                for k in range(1, n - 1):
                    triangles.append((corners[at], corners[at + k], corners[at + k + 1]))
                at += n
            budget[0] += len(triangles) - before
            _check_stop(1, entity)  # once per primitive
            if budget[0] > budget[1]:
                raise _too_many(entity, budget[0], budget[1])
    return points, triangles


def _dae_unit(root, entity: str) -> float | None:  # type: ignore[no-untyped-def]
    asset = _child(root, "asset")
    unit = _child(asset, "unit") if asset is not None else None
    if unit is None or unit.get("meter") is None:
        return None
    try:
        meter = float(unit.get("meter", ""))
    except ValueError:
        meter = math.nan
    if not math.isfinite(meter) or meter <= 0:
        raise _malformed(entity, "the COLLADA <unit meter> is not a positive number",
                         evidence=unit.get("meter"))
    return meter


def dae_unit(data: bytes, entity: str, limits: Limits | None = None) -> float | None:
    """What a COLLADA file's <asset><unit meter> says, or None if it says nothing."""
    root = parse_xml(data, limits or Limits(), entity)
    if _local(root.tag) != "COLLADA":
        raise _malformed(entity, "not a COLLADA file: its root element is not <COLLADA>")
    return _dae_unit(root, entity)


def _dae(data: bytes, entity: str, limits: Limits, max_triangles: int) -> Decoded:
    root = parse_xml(data, limits, entity)
    if _local(root.tag) != "COLLADA":
        raise _malformed(entity, "not a COLLADA file: its root element is not <COLLADA>")
    out = Decoded("dae", welded=True)
    out.metres_per_unit = _dae_unit(root, entity)
    asset = _child(root, "asset")
    if asset is not None:
        axis = _child(asset, "up_axis")
        if axis is not None and axis.text:
            out.up_axis = axis.text.strip()
    for library in _children(root, "library_images"):
        for image in _children(library, "image"):
            source = _child(image, "init_from")
            if source is not None and _child(source, "ref") is not None:  # COLLADA 1.5
                source = _child(source, "ref")
            if source is not None and source.text and source.text.strip():
                out.references.append(Reference("texture", source.text.strip()))
    geometries = {g.get("id", ""): g for library in _children(root, "library_geometries")
                  for g in _children(library, "geometry")}
    nodes = {n.get("id", ""): n for library in _children(root, "library_nodes")
             for n in _children(library, "node")}
    scenes = {s.get("id", ""): s for library in _children(root, "library_visual_scenes")
              for s in _children(library, "visual_scene")}
    scene = None
    chosen = _child(root, "scene")
    if chosen is not None and _child(chosen, "instance_visual_scene") is not None:
        url = _child(chosen, "instance_visual_scene").get("url", "")
        if not url.startswith("#"):
            out.references.append(Reference("geometry", url))
        scene = scenes.get(url.lstrip("#"))
    if scene is None and scenes:
        scene = next(iter(scenes.values()))
    budget = [0, max_triangles]
    cache: dict[str, tuple[list[Point], list[Triangle]]] = {}

    def place(geometry_id: str, m: Matrix4) -> None:
        if geometry_id not in cache:
            cache[geometry_id] = _geometry(geometries[geometry_id], entity, budget)
        points, triangles = cache[geometry_id]
        base = len(out.points)
        for x, y, z in points:
            out.points.append(tuple(m[i][0] * x + m[i][1] * y + m[i][2] * z + m[i][3]
                                    for i in range(3)))  # type: ignore[arg-type]
        out.triangles += [(a + base, b + base, c + base) for a, b, c in triangles]
        if len(out.triangles) > max_triangles:  # one geometry placed by many nodes
            raise _too_many(entity, len(out.triangles), max_triangles)

    def walk(node, m: Matrix4, depth: int) -> None:  # type: ignore[no-untyped-def]
        if depth > 64:
            raise _malformed(entity, "COLLADA nodes nest too deep or instance themselves")
        m = _mul(m, _node_matrix(node, entity))
        if m != IDENTITY4:
            out.authored = True
        for child in node:
            name = _local(child.tag)
            url = child.get("url", "")
            if name in ("instance_geometry", "instance_node") and not url.startswith("#"):
                out.references.append(Reference("geometry", url))
                continue
            if name == "instance_geometry":
                if url[1:] not in geometries:
                    raise _malformed(entity, f"the COLLADA scene names a geometry {url} that "
                                     "the file does not have")
                place(url[1:], m)
            elif name == "instance_node":
                if url[1:] not in nodes:
                    raise _malformed(entity, f"the COLLADA scene names a node {url} that the "
                                     "file does not have")
                walk(nodes[url[1:]], m, depth + 1)
            elif name == "node":
                walk(child, m, depth + 1)

    if scene is not None:
        for node in _children(scene, "node"):
            walk(node, IDENTITY4, 0)
    else:  # no scene: the geometries as they are, which is what a loader without one shows
        for geometry_id in geometries:
            place(geometry_id, IDENTITY4)
    if not out.triangles and not any(r.kind == "geometry" for r in out.references):
        raise _malformed(entity, "the COLLADA file has no triangles in its scene")
    return out
