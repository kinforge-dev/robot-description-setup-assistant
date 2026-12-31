"""Read the vertices and faces of a PLY file (ASCII or binary), bounded.

A PLY file may hold faces, or only points, such as a scan. Faces become triangles (a polygon is
split into a fan). A file with vertices and no faces is a point cloud: its points are kept, it
has no triangles, and nothing turns it into a surface or a solid. PLY says no unit and no up
axis. Colours, normals and other properties are not read; their names are returned as dropped.
"""
from __future__ import annotations

import struct
from typing import Any

from rdsa.workspace.errors import WorkspaceError

TYPES = {"char": "b", "int8": "b", "uchar": "B", "uint8": "B", "short": "h", "int16": "h",
         "ushort": "H", "uint16": "H", "int": "i", "int32": "i", "uint": "I", "uint32": "I",
         "float": "f", "float32": "f", "double": "d", "float64": "d"}


def _bad(entity: str, message: str, evidence: str | None = None) -> WorkspaceError:
    return WorkspaceError("MESH_MALFORMED", message, entity=entity, evidence=evidence,
                          next_action="Export the PLY again, or check that this is the file "
                                      "you meant.")


def _header(data: bytes, entity: str) -> tuple[str, list[dict[str, Any]], int]:
    end = data.find(b"end_header")
    if not data.startswith(b"ply") or end < 0:
        raise _bad(entity, "not a PLY file", evidence="no ply ... end_header")
    body = data.index(b"\n", end) + 1
    lines = data[:end].decode("ascii", errors="replace").splitlines()
    fmt = ""
    elements: list[dict[str, Any]] = []
    for line in lines[1:]:
        words = line.split()
        if not words or words[0] in ("comment", "obj_info"):
            continue
        if words[0] == "format" and len(words) >= 2:
            fmt = words[1]
        elif words[0] == "element" and len(words) == 3:
            elements.append({"name": words[1], "count": int(words[2]), "properties": []})
        elif words[0] == "property" and elements:
            if words[1] == "list" and len(words) == 5:
                elements[-1]["properties"].append((words[4], TYPES.get(words[2]),
                                                   TYPES.get(words[3])))
            elif len(words) == 3:
                elements[-1]["properties"].append((words[2], TYPES.get(words[1]), None))
            else:
                raise _bad(entity, "a PLY property cannot be read", evidence=line)
            if any(t is None for t in elements[-1]["properties"][-1][1:2]):
                raise _bad(entity, "a PLY property has an unknown type", evidence=line)
    if fmt not in ("ascii", "binary_little_endian", "binary_big_endian"):
        raise _bad(entity, "the PLY format is not ascii or binary", evidence=fmt)
    return fmt, elements, body


def read(data: bytes, entity: str, max_triangles: int, check_stop
         ) -> dict[str, Any]:  # type: ignore[no-untyped-def]
    fmt, elements, offset = _header(data, entity)
    points: list[tuple[float, float, float]] = []
    triangles: list[tuple[int, int, int]] = []
    dropped: set[str] = set()
    faces = 0
    if fmt == "ascii":
        words = data[offset:].split()
        pos = 0

        def take(kind: str) -> float | int:
            nonlocal pos
            if pos >= len(words):
                raise _bad(entity, "the PLY file ends early")
            word = words[pos]
            pos += 1
            return float(word) if kind in "fd" else int(word)
    else:
        order = "<" if fmt == "binary_little_endian" else ">"
        cursor = offset

        def take(kind: str) -> float | int:
            nonlocal cursor
            size = struct.calcsize(kind)
            if cursor + size > len(data):
                raise _bad(entity, "the PLY file ends early")
            (value,) = struct.unpack_from(order + kind, data, cursor)
            cursor += size
            return value  # type: ignore[no-any-return]

    for element in elements:
        props = element["properties"]
        names = [p[0] for p in props]
        if element["name"] == "vertex":
            if not {"x", "y", "z"} <= set(names):
                raise _bad(entity, "the PLY vertices have no x, y and z")
            dropped.update(n for n in names if n not in ("x", "y", "z"))
        elif element["name"] == "face":
            dropped.update(n for n in names if n not in ("vertex_indices", "vertex_index"))
        else:
            dropped.add(f"element {element['name']}")
        for n in range(element["count"]):
            row: dict[str, Any] = {}
            for name, kind, item in props:
                if item is not None:  # a list: its length, then its items
                    length = int(take(kind))
                    row[name] = [take(item) for _ in range(length)]
                else:
                    row[name] = take(kind)
            if element["name"] == "vertex":
                points.append((float(row["x"]), float(row["y"]), float(row["z"])))
            elif element["name"] == "face":
                faces += 1
                ring = row.get("vertex_indices", row.get("vertex_index"))
                if ring is None:
                    raise _bad(entity, "the PLY faces have no vertex_indices")
                for k in range(1, len(ring) - 1):
                    triangles.append((int(ring[0]), int(ring[k]), int(ring[k + 1])))
                    check_stop(len(triangles), entity)
                if len(triangles) > max_triangles:
                    raise WorkspaceError("MESH_TOO_LARGE", "the mesh has more triangles than "
                                         "allowed", entity=entity, expected=max_triangles,
                                         observed=len(triangles),
                                         next_action="Simplify the mesh first.")
            elif n and n % 4096 == 0:
                check_stop(1, entity)
    if any(i < 0 or i >= len(points) for t in triangles for i in t):
        raise _bad(entity, "a PLY face names a vertex the file does not have")
    return {"points": points, "triangles": triangles, "faces": faces,
            "dropped": sorted(dropped)}
