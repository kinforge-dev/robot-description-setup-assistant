"""Triangles of the mesh files a URDF names: STL (binary and ASCII), OBJ and COLLADA (.dae).

Only what a preview needs is read: positions, faces and, from COLLADA, the diffuse colour of
each material and the transforms of the scene's nodes. Textures, normals and animations are
not. Nothing is fetched: the caller passes the bytes of a file it has already found.

A mesh is (triangles, colours): float arrays of shape (n, 3, 3) in the file's own units after
its unit and up axis, and (n, 3) in 0..1, or None where the file gives no colour.
"""
from __future__ import annotations

import re
import struct
import xml.etree.ElementTree as ET
from typing import Any

import numpy as np

Mesh = tuple[Any, Any]  # (np.ndarray (n,3,3), np.ndarray (n,3) | None)


class MeshError(ValueError):
    """A file that cannot be read as a mesh."""


def read(data: bytes, name: str) -> Mesh:
    """The triangles of a mesh file, by its extension."""
    suffix = name.rsplit(".", 1)[-1].lower()
    try:
        if suffix == "stl":
            return _stl(data), None
        if suffix == "obj":
            return _obj(data.decode("utf-8", "replace")), None
        if suffix == "dae":
            return _dae(data)
    except MeshError:
        raise
    except (ValueError, IndexError, KeyError, struct.error, ET.ParseError) as error:
        raise MeshError(f"{name}: {type(error).__name__}: {error}") from error
    raise MeshError(f"{name}: .{suffix} meshes are not read by the preview")


# STL ----------------------------------------------------------------------------------------

def _stl(data: bytes) -> Any:
    if len(data) >= 84:
        count = struct.unpack_from("<I", data, 80)[0]
        if 84 + 50 * count == len(data):
            records = np.frombuffer(data, dtype=np.dtype([
                ("normal", "<f4", 3), ("v", "<f4", (3, 3)), ("attr", "<u2")]),
                count=count, offset=84)
            return records["v"].astype(np.float64)
    text = data.decode("ascii", "replace")
    if not text.lstrip().lower().startswith("solid"):
        raise MeshError("neither a binary nor an ASCII STL")
    numbers = re.findall(r"vertex\s+(\S+)\s+(\S+)\s+(\S+)", text)
    if len(numbers) % 3:
        raise MeshError("an ASCII STL with an incomplete facet")
    return np.array(numbers, dtype=np.float64).reshape(-1, 3, 3)


# OBJ ----------------------------------------------------------------------------------------

def _obj(text: str) -> Any:
    vertices: list[list[float]] = []
    faces: list[list[int]] = []
    for line in text.splitlines():
        words = line.split()
        if not words:
            continue
        if words[0] == "v":
            vertices.append([float(w) for w in words[1:4]])
        elif words[0] == "f":
            ids = [int(w.split("/")[0]) for w in words[1:]]
            ids = [i - 1 if i > 0 else len(vertices) + i for i in ids]
            faces += [[ids[0], ids[k], ids[k + 1]] for k in range(1, len(ids) - 1)]
    if not faces:
        return np.zeros((0, 3, 3))
    return np.asarray(vertices, dtype=np.float64)[np.asarray(faces)]


# COLLADA ------------------------------------------------------------------------------------

def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _children(node: ET.Element, name: str) -> list[ET.Element]:
    return [c for c in node if _local(c.tag) == name]


def _child(node: ET.Element, name: str) -> ET.Element | None:
    return next((c for c in node if _local(c.tag) == name), None)


def _floats(node: ET.Element | None) -> Any:
    return np.array((node.text or "").split() if node is not None else [], dtype=np.float64)


def _node_matrix(node: ET.Element) -> Any:
    """The product of a node's transform elements, in order."""
    m = np.eye(4)
    for element in node:
        kind = _local(element.tag)
        values = _floats(element)
        step = np.eye(4)
        if kind == "matrix":
            step = values.reshape(4, 4)
        elif kind == "translate":
            step[:3, 3] = values[:3]
        elif kind == "scale":
            step[:3, :3] = np.diag(values[:3])
        elif kind == "rotate":
            x, y, z, degrees = values[:4]
            axis = np.array([x, y, z]) / (np.linalg.norm([x, y, z]) or 1.0)
            a = np.radians(degrees)
            k = np.array([[0, -axis[2], axis[1]], [axis[2], 0, -axis[0]],
                          [-axis[1], axis[0], 0]])
            step[:3, :3] = np.eye(3) + np.sin(a) * k + (1 - np.cos(a)) * k @ k
        else:
            continue
        m = m @ step
    return m


def _dae(data: bytes) -> Mesh:
    root = ET.fromstring(data)
    asset = _child(root, "asset")
    unit, up = 1.0, "Y_UP"
    if asset is not None:
        found = _child(asset, "unit")
        if found is not None:
            unit = float(found.get("meter", "1"))
        axis = _child(asset, "up_axis")
        if axis is not None and axis.text:
            up = axis.text.strip()
    ids = {e.get("id"): e for e in root.iter() if e.get("id")}

    def colour_of(material_id: str | None) -> Any:
        material = ids.get((material_id or "").lstrip("#"))
        effect_ref = next((e for e in material.iter() if _local(e.tag) == "instance_effect"),
                          None) if material is not None else None
        effect = ids.get((effect_ref.get("url") or "").lstrip("#")) if effect_ref is not None \
            else None
        if effect is None:
            return None
        diffuse = next((e for e in effect.iter() if _local(e.tag) == "diffuse"), None)
        colour = _child(diffuse, "color") if diffuse is not None else None
        return _floats(colour)[:3] if colour is not None else None

    def triangles_of(geometry: ET.Element, bound: dict[str, str]) -> tuple[list[Any], list[Any]]:
        mesh = _child(geometry, "mesh")
        if mesh is None:
            return [], []
        sources = {s.get("id"): s for s in _children(mesh, "source")}
        vertices = {v.get("id"): v for v in _children(mesh, "vertices")}
        out: list[Any] = []
        colours: list[Any] = []
        for primitive in mesh:
            kind = _local(primitive.tag)
            if kind not in ("triangles", "polylist", "polygons"):
                continue
            inputs = _children(primitive, "input")
            stride = max(int(i.get("offset", "0")) for i in inputs) + 1 if inputs else 1
            position = None
            for i in inputs:
                if i.get("semantic") == "VERTEX":
                    v = vertices.get((i.get("source") or "").lstrip("#"))
                    pos = next(x for x in _children(v, "input")  # type: ignore[arg-type]
                               if x.get("semantic") == "POSITION")
                    position = (sources[(pos.get("source") or "").lstrip("#")],
                                int(i.get("offset", "0")))
            if position is None:
                continue
            source, offset = position
            points = _floats(_child(source, "float_array"))
            accessor = next(e for e in source.iter() if _local(e.tag) == "accessor")
            points = points.reshape(-1, int(accessor.get("stride", "3")))[:, :3]
            polygons: list[Any] = []
            if kind == "polygons":
                for p in _children(primitive, "p"):
                    index = _floats(p).astype(np.int64).reshape(-1, stride)[:, offset]
                    polygons.append(index)
            else:
                index = np.concatenate([_floats(p) for p in _children(primitive, "p")] or
                                       [np.zeros(0)]).astype(np.int64)
                index = index.reshape(-1, stride)[:, offset]
                if kind == "triangles":
                    out.append(points[index.reshape(-1, 3)])
                else:
                    counts = _floats(_child(primitive, "vcount")).astype(np.int64)
                    if counts.size and np.all(counts == 3):
                        out.append(points[index.reshape(-1, 3)])
                    else:
                        start = 0
                        for n in counts:
                            polygons.append(index[start:start + n])
                            start += n
            for polygon in polygons:
                fan = [[polygon[0], polygon[k], polygon[k + 1]] for k in range(1, len(polygon) - 1)]
                if fan:
                    out.append(points[np.asarray(fan)])
            colour = colour_of(bound.get(primitive.get("material") or "", None))
            colours += [colour] * (len(out) - len(colours))
        return out, colours

    pieces: list[Any] = []
    tints: list[Any] = []

    def walk(node: ET.Element, parent: Any) -> None:
        here = parent @ _node_matrix(node)
        for instance in node:
            kind = _local(instance.tag)
            if kind == "instance_geometry":
                geometry = ids.get((instance.get("url") or "").lstrip("#"))
                if geometry is None:
                    continue
                bound = {m.get("symbol") or "": m.get("target") or ""
                         for m in instance.iter() if _local(m.tag) == "instance_material"}
                found, colours = triangles_of(geometry, bound)
                for tris, colour in zip(found, colours, strict=True):
                    flat = tris.reshape(-1, 3)
                    moved = flat @ here[:3, :3].T + here[:3, 3]
                    pieces.append(moved.reshape(-1, 3, 3))
                    tints.append(colour)
            elif kind == "instance_node":
                target = ids.get((instance.get("url") or "").lstrip("#"))
                if target is not None:
                    walk(target, here)
            elif kind == "node":
                walk(instance, here)

    scenes = [e for e in root.iter() if _local(e.tag) == "visual_scene"]
    if scenes:
        for node in _children(scenes[0], "node"):
            walk(node, np.eye(4))
    else:  # no scene: every geometry as it is
        for geometry in (e for e in root.iter() if _local(e.tag) == "geometry"):
            loose, loose_tints = triangles_of(geometry, {})
            pieces += loose
            tints += loose_tints
    if not pieces:
        return np.zeros((0, 3, 3)), None
    triangles = np.concatenate(pieces) * unit
    if up == "Y_UP":  # ROS is Z up: turn +Y into +Z
        triangles = triangles @ np.array([[1, 0, 0], [0, 0, -1], [0, 1, 0]]).T
    elif up == "X_UP":
        triangles = triangles @ np.array([[0, 0, -1], [0, 1, 0], [1, 0, 0]]).T
    rgb = None
    if any(t is not None for t in tints):
        rgb = np.concatenate([
            np.tile(t if t is not None else [0.7, 0.7, 0.7], (len(p), 1))
            for p, t in zip(pieces, tints, strict=True)])
    return triangles, rgb
