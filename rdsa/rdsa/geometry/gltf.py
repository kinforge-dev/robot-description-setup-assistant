"""Read the triangles and points of a glTF 2.0 file (.gltf with its buffers, or .glb), bounded.

glTF is metres, right-handed and +Y up by its specification, so the decoder reports
``metres_per_unit=1`` and ``up_axis="Y_UP"`` and leaves turning it to ingest.normalize, as for
COLLADA. Node transforms (a column-major matrix, or translation, rotation and scale) are applied
as every viewer applies them. A mesh placed by several nodes gives its triangles once per node:
each placement is an instance. A placement whose 3x3 part has a negative determinant mirrors the
mesh; its triangles are written in the reverse order, so that their normals still point out, and
the mirror is counted in ``mirrored``.

Buffers are read only from the file itself (GLB's binary chunk, or a ``data:`` URI) or from a
file beside it under ``root``. A URL is refused (MESH_EXTERNAL_REFERENCE): nothing is fetched.
A buffer that is not there gives MESH_REFERENCE_MISSING. Images are only recorded as references.
Compressed geometry (Draco, meshopt), sparse accessors, morph targets, skins and GPU instancing
are not read; a file that requires them is refused with MESH_FEATURE_UNSUPPORTED, and the
optional ones are named in ``dropped``.
"""
from __future__ import annotations

import base64
import json
import math
import struct
from pathlib import Path, PurePosixPath
from typing import Any
from urllib.parse import unquote

from rdsa.workspace.errors import WorkspaceError

GLB_MAGIC = b"glTF"
COMPONENTS = {5120: ("b", 1), 5121: ("B", 1), 5122: ("h", 2), 5123: ("H", 2), 5125: ("I", 4),
              5126: ("f", 4)}
WIDTH = {"SCALAR": 1, "VEC2": 2, "VEC3": 3, "VEC4": 4, "MAT4": 16}
# Extensions that change what the geometry is: without them the triangles would be wrong.
UNREADABLE = {"KHR_draco_mesh_compression": "Draco-compressed geometry",
              "EXT_meshopt_compression": "meshopt-compressed geometry",
              "KHR_mesh_quantization": "quantized positions",
              "EXT_mesh_gpu_instancing": "GPU instancing"}
IDENTITY = ((1.0, 0.0, 0.0, 0.0), (0.0, 1.0, 0.0, 0.0), (0.0, 0.0, 1.0, 0.0),
            (0.0, 0.0, 0.0, 1.0))


def _bad(entity: str, message: str, evidence: str | None = None) -> WorkspaceError:
    return WorkspaceError("MESH_MALFORMED", message, entity=entity, evidence=evidence,
                          next_action="Export the glTF again, or check it with the Khronos "
                                      "glTF validator.")


def _unsupported(entity: str, what: str, evidence: str) -> WorkspaceError:
    return WorkspaceError("MESH_FEATURE_UNSUPPORTED", f"the file needs {what}, which RDSA does "
                          "not read", entity=entity, evidence=evidence,
                          next_action="Export the glTF without compression or instancing "
                                      "extensions, or export STL, OBJ or DAE.")


def split_glb(data: bytes, entity: str) -> tuple[dict[str, Any], bytes | None]:
    if len(data) < 20:
        raise _bad(entity, "the GLB file is shorter than its header")
    magic, version, length = struct.unpack_from("<4sII", data, 0)
    if magic != GLB_MAGIC or version != 2:
        raise _bad(entity, "not a glTF 2.0 binary file", evidence=f"version {version}")
    if length > len(data):
        raise _bad(entity, "the GLB file is cut short", evidence=f"{len(data)} of {length} bytes")
    offset, document, binary = 12, None, None
    while offset + 8 <= length:
        size, kind = struct.unpack_from("<II", data, offset)
        chunk = data[offset + 8:offset + 8 + size]
        if len(chunk) != size:
            raise _bad(entity, "a GLB chunk is cut short")
        if kind == 0x4E4F534A:  # JSON
            document = chunk
        elif kind == 0x004E4942 and binary is None:  # BIN
            binary = chunk
        offset += 8 + size + (-size % 4)
    if document is None:
        raise _bad(entity, "the GLB file has no JSON chunk")
    return _json(document, entity), binary


def _json(data: bytes, entity: str) -> dict[str, Any]:
    try:
        found = json.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as error:
        raise _bad(entity, "the glTF JSON cannot be read", evidence=str(error)) from None
    if not isinstance(found, dict) or not str(found.get("asset", {}).get("version", "")
                                              ).startswith("2"):
        raise _bad(entity, "only glTF 2.0 is read", evidence="asset.version")
    return found


def buffer_uris(document: dict[str, Any]) -> list[str]:
    """The external files a glTF names: buffers and images, as written (data: URIs left out)."""
    found = []
    for group in ("buffers", "images"):
        for item in document.get(group, []) or []:
            uri = item.get("uri") if isinstance(item, dict) else None
            if isinstance(uri, str) and not uri.startswith("data:"):
                found.append(uri)
    return found


def _local_file(uri: str, base: Path, root: Path, entity: str) -> Path:
    if "://" in uri or uri.startswith("//"):
        raise WorkspaceError("MESH_EXTERNAL_REFERENCE", "the glTF reads a buffer from the "
                             "network, which RDSA never fetches", entity=entity, observed=uri,
                             next_action="Put the buffer beside the glTF, or export a GLB.")
    name = unquote(uri)
    if PurePosixPath(name).is_absolute() or Path(name).is_absolute():
        raise WorkspaceError("WORKSPACE_LINK_ESCAPES", "the glTF names a buffer by an absolute "
                             "path", entity=entity, observed=uri,
                             next_action="Use a path relative to the glTF.")
    target = (base / name).resolve()
    if not target.is_relative_to(root.resolve()):
        raise WorkspaceError("WORKSPACE_LINK_ESCAPES", "the glTF names a buffer outside the "
                             "input folder", entity=entity, observed=uri,
                             next_action="Copy the buffer into the input folder.")
    if not target.is_file():
        raise WorkspaceError("MESH_REFERENCE_MISSING", "a buffer the glTF needs is not there",
                             entity=entity, observed=uri,
                             next_action="Add the buffer file beside the glTF, or export a GLB.")
    return target


def _buffers(document: dict[str, Any], binary: bytes | None, path: Path, root: Path,
             entity: str, max_bytes: int) -> list[bytes]:
    found = []
    for n, item in enumerate(document.get("buffers", []) or []):
        uri = item.get("uri")
        if uri is None:
            if n != 0 or binary is None:
                raise _bad(entity, f"buffer {n} has no uri and no GLB binary chunk")
            data = binary
        elif uri.startswith("data:"):
            head, _, body = uri.partition(",")
            if not head.endswith(";base64"):
                raise _bad(entity, f"buffer {n} is a data URI that is not base64")
            data = base64.b64decode(body, validate=False)
        else:
            file = _local_file(uri, path.parent, root, entity)
            if file.stat().st_size > max_bytes:
                raise WorkspaceError("MESH_TOO_LARGE", "a glTF buffer is larger than allowed",
                                     entity=entity, observed=file.stat().st_size,
                                     expected=max_bytes, unit="byte")
            data = file.read_bytes()
        if len(data) < int(item.get("byteLength", 0)):
            raise _bad(entity, f"buffer {n} is shorter than its byteLength")
        found.append(data)
    return found


def _accessor(document: dict[str, Any], buffers: list[bytes], index: int, entity: str
              ) -> list[tuple[float, ...]]:
    try:
        acc = document["accessors"][index]
    except (KeyError, IndexError, TypeError):
        raise _bad(entity, f"accessor {index} does not exist") from None
    if "sparse" in acc:
        raise _unsupported(entity, "a sparse accessor", f"accessors[{index}].sparse")
    fmt, size = COMPONENTS.get(acc.get("componentType"), (None, 0))
    width = WIDTH.get(acc.get("type", ""))
    count = int(acc.get("count", 0))
    if fmt is None or width is None:
        raise _bad(entity, f"accessor {index} has an unknown type")
    if "bufferView" not in acc:
        return [(0.0,) * width] * count  # all zeros by the specification
    try:
        view = document["bufferViews"][acc["bufferView"]]
        data = buffers[view["buffer"]]
    except (KeyError, IndexError, TypeError):
        raise _bad(entity, f"accessor {index} points at a buffer that does not exist") from None
    start = int(view.get("byteOffset", 0)) + int(acc.get("byteOffset", 0))
    stride = int(view.get("byteStride", 0)) or size * width
    end = start + stride * (count - 1) + size * width if count else start
    if end > int(view.get("byteOffset", 0)) + int(view.get("byteLength", 0)) or end > len(data):
        raise _bad(entity, f"accessor {index} reads past its buffer")
    item = struct.Struct("<" + fmt * width)
    values = [item.unpack_from(data, start + n * stride) for n in range(count)]
    if acc.get("normalized") and fmt != "f":
        scale = {"b": 127, "B": 255, "h": 32767, "H": 65535}.get(fmt, 1)
        values = [tuple(max(v / scale, -1.0) for v in row) for row in values]
    return values


def _quat(q: list[float]) -> tuple[tuple[float, ...], ...]:
    x, y, z, w = q
    n = math.sqrt(x * x + y * y + z * z + w * w) or 1.0
    x, y, z, w = x / n, y / n, z / n, w / n
    return ((1 - 2 * (y * y + z * z), 2 * (x * y - z * w), 2 * (x * z + y * w)),
            (2 * (x * y + z * w), 1 - 2 * (x * x + z * z), 2 * (y * z - x * w)),
            (2 * (x * z - y * w), 2 * (y * z + x * w), 1 - 2 * (x * x + y * y)))


def node_matrix(node: dict[str, Any]) -> tuple[tuple[float, ...], ...]:
    """A node's local matrix, rows of a 4x4 (glTF stores it column-major)."""
    if "matrix" in node:
        m = [float(v) for v in node["matrix"]]
        return tuple(tuple(m[c * 4 + r] for c in range(4)) for r in range(4))
    t = [float(v) for v in node.get("translation", (0, 0, 0))]
    r = _quat([float(v) for v in node.get("rotation", (0, 0, 0, 1))])
    s = [float(v) for v in node.get("scale", (1, 1, 1))]
    return tuple(tuple(r[i][j] * s[j] for j in range(3)) + (t[i],) for i in range(3)) + (
        (0.0, 0.0, 0.0, 1.0),)


def _mul(a: tuple[tuple[float, ...], ...], b: tuple[tuple[float, ...], ...]
         ) -> tuple[tuple[float, ...], ...]:
    return tuple(tuple(sum(a[i][k] * b[k][j] for k in range(4)) for j in range(4))
                 for i in range(4))


def determinant3(m: tuple[tuple[float, ...], ...]) -> float:
    return (m[0][0] * (m[1][1] * m[2][2] - m[1][2] * m[2][1])
            - m[0][1] * (m[1][0] * m[2][2] - m[1][2] * m[2][0])
            + m[0][2] * (m[1][0] * m[2][1] - m[1][1] * m[2][0]))


def read(data: bytes, entity: str, path: Path, root: Path | None, max_triangles: int,
         max_bytes: int, check_stop) -> dict[str, Any]:  # type: ignore[no-untyped-def]
    """Points, triangles, references and what was dropped, as plain data for decode.Decoded."""
    if data[:4] == GLB_MAGIC:
        document, binary = split_glb(data, entity)
    else:
        document, binary = _json(data, entity), None
    required = set(document.get("extensionsRequired", []) or [])
    for name, what in UNREADABLE.items():
        if name in required:
            raise _unsupported(entity, what, f"extensionsRequired: {name}")
    dropped = sorted({UNREADABLE.get(n, n) for n in document.get("extensionsUsed", []) or []}
                     - {UNREADABLE[n] for n in required if n in UNREADABLE})
    for key, what in (("skins", "skins"), ("animations", "animations")):
        if document.get(key):
            dropped.append(what)
    buffers = _buffers(document, binary, path, root or path.parent, entity, max_bytes)
    meshes = document.get("meshes", []) or []
    nodes = document.get("nodes", []) or []
    scenes = document.get("scenes", []) or []
    scene = scenes[document.get("scene", 0)] if scenes else {"nodes": [
        n for n in range(len(nodes)) if not any(n in (o.get("children") or []) for o in nodes)]}
    points: list[tuple[float, float, float]] = []
    triangles: list[tuple[int, int, int]] = []
    loose: list[tuple[float, float, float]] = []  # point primitives, kept apart from faces
    cache: dict[int, list[tuple[list[tuple[float, ...]], list[tuple[int, int, int]], int]]] = {}
    placed: dict[int, int] = {}
    mirrored = 0
    authored = False
    lines = False

    def primitives(index: int):  # type: ignore[no-untyped-def]
        nonlocal lines
        if index in cache:
            return cache[index]
        found = []
        try:
            mesh = meshes[index]
        except (IndexError, TypeError):
            raise _bad(entity, f"mesh {index} does not exist") from None
        for prim in mesh.get("primitives", []):
            if prim.get("targets"):
                dropped.append("morph targets")
            mode = prim.get("mode", 4)
            if "POSITION" not in prim.get("attributes", {}):
                continue
            pos = _accessor(document, buffers, prim["attributes"]["POSITION"], entity)
            if "indices" in prim:
                idx = [int(v[0]) for v in _accessor(document, buffers, prim["indices"], entity)]
            else:
                idx = list(range(len(pos)))
            if any(i >= len(pos) for i in idx):
                raise _bad(entity, f"mesh {index} indexes a point it does not have")
            if mode == 4:
                tris = [(idx[i], idx[i + 1], idx[i + 2]) for i in range(0, len(idx) - 2, 3)]
            elif mode == 5:
                tris = [(idx[i], idx[i + 1], idx[i + 2]) if i % 2 == 0 else
                        (idx[i + 1], idx[i], idx[i + 2]) for i in range(len(idx) - 2)]
            elif mode == 6:
                tris = [(idx[0], idx[i], idx[i + 1]) for i in range(1, len(idx) - 1)]
            elif mode == 0:
                tris = []
            else:
                lines = True
                continue
            found.append((pos, tris, mode))
        cache[index] = found
        return found

    def walk(n: int, parent, depth: int) -> None:  # type: ignore[no-untyped-def]
        nonlocal mirrored, authored
        if depth > 64:
            raise _bad(entity, "the node tree is deeper than 64 or has a cycle")
        try:
            node = nodes[n]
        except (IndexError, TypeError):
            raise _bad(entity, f"node {n} does not exist") from None
        local = node_matrix(node)
        if local != IDENTITY:
            authored = True
        m = _mul(parent, local)
        if "mesh" in node:
            placed[node["mesh"]] = placed.get(node["mesh"], 0) + 1
            flip = determinant3(m) < 0
            mirrored += flip
            for pos, tris, mode in primitives(node["mesh"]):
                world = [tuple(sum(m[i][k] * p[k] for k in range(3)) + m[i][3]
                               for i in range(3)) for p in pos]
                if mode == 0:
                    loose.extend(world)  # type: ignore[arg-type]
                    continue
                base = len(points)
                points.extend(world)  # type: ignore[arg-type]
                for a, b, c in tris:
                    triangles.append((base + a, base + c, base + b) if flip else
                                     (base + a, base + b, base + c))
                    check_stop(len(triangles), entity)
                if len(triangles) > max_triangles:
                    raise WorkspaceError("MESH_TOO_LARGE", "the mesh has more triangles than "
                                         "allowed", entity=entity, expected=max_triangles,
                                         observed=len(triangles),
                                         next_action="Simplify the mesh first.")
        for child in node.get("children", []) or []:
            walk(child, m, depth + 1)

    for root_node in scene.get("nodes", []) or []:
        walk(root_node, IDENTITY, 0)
    if lines:
        dropped.append("line primitives")
    return {"points": points, "triangles": triangles, "loose": loose,
            "instances": sum(n - 1 for n in placed.values() if n > 1),
            "mirrored": mirrored, "authored": authored,
            "references": [u for u in buffer_uris(document)],
            "images": [i.get("uri") for i in document.get("images", []) or []
                       if isinstance(i.get("uri"), str) and not i["uri"].startswith("data:")],
            "dropped": sorted(set(dropped))}
