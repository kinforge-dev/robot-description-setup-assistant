"""Mesh files as the judge reads them: vertices and triangles in metres of the file's own unit
handling, and a point-in-mesh test. numpy only.

STL (binary and ASCII), OBJ and COLLADA (its <unit> and the matrices of the nodes that
instance a geometry) are read. Any other format is reported as unreadable, which fails the
check that needs it: ROS 2 loads these three.
"""
from __future__ import annotations

import re
import struct
import xml.etree.ElementTree as ET
from pathlib import Path

import numpy as np


class MeshError(ValueError):
    pass


def read(path: Path) -> np.ndarray:
    """Triangles, shape (n, 3, 3), in the file's coordinates times the COLLADA unit (metres
    for COLLADA; STL and OBJ have no unit and are returned as written)."""
    path = Path(path)
    suffix = path.suffix.lower()
    data = path.read_bytes()
    if suffix == ".stl":
        return _stl(data)
    if suffix == ".obj":
        return _obj(data.decode(errors="replace"))
    if suffix == ".dae":
        return _dae(data)
    raise MeshError(f"{path.name}: format {suffix} is not read")


def _stl(data: bytes) -> np.ndarray:
    if len(data) >= 84:
        n = struct.unpack("<I", data[80:84])[0]
        if 84 + 50 * n == len(data):
            a = np.frombuffer(data, dtype=np.uint8, offset=84).reshape(n, 50)
            f = a[:, 12:48].copy().view("<f4").reshape(n, 3, 3)
            return f.astype(float)
    text = data.decode(errors="replace")
    v = [[float(x) for x in m.groups()] for m in
         re.finditer(r"vertex\s+(\S+)\s+(\S+)\s+(\S+)", text)]
    if not v or len(v) % 3:
        raise MeshError("not an STL")
    return np.array(v).reshape(-1, 3, 3)


def _obj(text: str) -> np.ndarray:
    verts, tris = [], []
    for line in text.splitlines():
        parts = line.split()
        if not parts:
            continue
        if parts[0] == "v":
            verts.append([float(x) for x in parts[1:4]])
        elif parts[0] == "f":
            idx = [int(p.split("/")[0]) for p in parts[1:]]
            idx = [i - 1 if i > 0 else len(verts) + i for i in idx]
            for k in range(1, len(idx) - 1):
                tris.append([idx[0], idx[k], idx[k + 1]])
    if not tris:
        raise MeshError("OBJ without faces")
    v = np.array(verts)
    return v[np.array(tris)]


def _strip(root: ET.Element) -> None:
    for e in root.iter():
        if isinstance(e.tag, str) and "}" in e.tag:
            e.tag = e.tag.split("}", 1)[1]


def _dae(data: bytes) -> np.ndarray:
    root = ET.fromstring(data)
    _strip(root)
    unit = root.find("asset/unit")
    scale = float(unit.get("meter", "1")) if unit is not None else 1.0
    geoms: dict[str, np.ndarray] = {}
    for geom in root.iter("geometry"):
        mesh = geom.find("mesh")
        if mesh is None:
            continue
        sources = {s.get("id"): np.array(s.find("float_array").text.split(), dtype=float)
                   for s in mesh.findall("source") if s.find("float_array") is not None}
        verts = mesh.find("vertices")
        pos_id = verts.find("input[@semantic='POSITION']").get("source").lstrip("#")
        pos = sources[pos_id].reshape(-1, 3)
        out = []
        for prim in list(mesh.findall("triangles")) + list(mesh.findall("polylist")):
            inputs = prim.findall("input")
            stride = max(int(i.get("offset", "0")) for i in inputs) + 1
            voff = int(next(i for i in inputs if i.get("semantic") == "VERTEX").get("offset"))
            p = np.array(prim.find("p").text.split(), dtype=int)
            idx = p[voff::stride]
            if prim.tag == "polylist":
                counts = np.array(prim.find("vcount").text.split(), dtype=int)
                k = 0
                for c in counts:
                    poly = idx[k:k + c]
                    out += [[poly[0], poly[j], poly[j + 1]] for j in range(1, c - 1)]
                    k += c
            else:
                out += idx.reshape(-1, 3).tolist()
        if out:
            geoms[geom.get("id")] = pos[np.array(out)]
    tris = []
    instanced = False
    for node in root.iter("node"):
        for inst in node.findall("instance_geometry"):
            gid = inst.get("url", "").lstrip("#")
            if gid in geoms:
                instanced = True
                m = _node_matrix(root, node)
                t = geoms[gid]
                tris.append((m[:3, :3] @ t.reshape(-1, 3).T).T.reshape(-1, 3, 3) + m[:3, 3])
    if not instanced:
        tris = list(geoms.values())
    if not tris:
        raise MeshError("COLLADA without triangles")
    return np.concatenate(tris) * scale


def _node_matrix(root: ET.Element, node: ET.Element) -> np.ndarray:
    parents = {c: p for p in root.iter() for c in p}
    chain = []
    e = node
    while e is not None and e.tag == "node":
        chain.append(e)
        e = parents.get(e)
    m = np.eye(4)
    for n in reversed(chain):
        mat = n.find("matrix")
        if mat is not None:
            m = m @ np.array(mat.text.split(), dtype=float).reshape(4, 4)
        tr = n.find("translate")
        if tr is not None:
            t = np.eye(4)
            t[:3, 3] = np.array(tr.text.split(), dtype=float)
            m = m @ t
    return m


def inside(tris: np.ndarray, points: np.ndarray) -> np.ndarray:
    """Whether each point is inside the closed triangle mesh: generalized winding number
    (the sum of the solid angles of the triangles, over 4 pi), > 0.5 inside."""
    a = tris[:, 0][None] - points[:, None]
    b = tris[:, 1][None] - points[:, None]
    c = tris[:, 2][None] - points[:, None]
    la, lb, lc = (np.linalg.norm(x, axis=2) for x in (a, b, c))
    det = np.einsum("ijk,ijk->ij", a, np.cross(b, c))
    den = la * lb * lc + np.einsum("ijk,ijk->ij", a, b) * lc + \
        np.einsum("ijk,ijk->ij", b, c) * la + np.einsum("ijk,ijk->ij", c, a) * lb
    w = np.sum(2 * np.arctan2(det, den), axis=1) / (4 * np.pi)
    return np.abs(w) > 0.5
