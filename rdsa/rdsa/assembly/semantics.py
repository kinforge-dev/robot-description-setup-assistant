"""What a URDF means, without how it is written (#168).

Two URDFs that give the same answer here are the same robot: the same links and joints, each
link at the same place from "world" with every joint at zero, the same axes, limits, mimic
joints, meshes and inertias. The order of elements, comments, white space and the way numbers
are written do not count. frontend/src/semantics.ts does the same for the browser, and
frontend/src/__tests__/semanticsCases.json keeps the two in step (docs/assembly-spec.md).
"""
from __future__ import annotations

import math
import xml.etree.ElementTree as ET
from typing import Any

ROOT = "world"
DIGITS = 9  # numbers are rounded to this many places, so that the cases are stable
TOLERANCE = 1e-6  # in metres, radians, kilograms, kg m^2: what still counts as the same

Matrix = list[list[float]]


def _numbers(text: str | None, default: str) -> list[float]:
    return [float(x) for x in (text or default).split()]


def _round(values: list[float]) -> list[float]:
    return [round(v, DIGITS) + 0.0 for v in values]  # + 0.0: no -0.0


def _pose(origin: ET.Element | None) -> Matrix:
    xyz = _numbers(origin.get("xyz") if origin is not None else None, "0 0 0")
    r, p, y = _numbers(origin.get("rpy") if origin is not None else None, "0 0 0")
    cr, sr, cp, sp, cy, sy = math.cos(r), math.sin(r), math.cos(p), math.sin(p), math.cos(y), \
        math.sin(y)
    return [[cy * cp, cy * sp * sr - sy * cr, cy * sp * cr + sy * sr, xyz[0]],
            [sy * cp, sy * sp * sr + cy * cr, sy * sp * cr - cy * sr, xyz[1]],
            [-sp, cp * sr, cp * cr, xyz[2]], [0.0, 0.0, 0.0, 1.0]]


def _times(a: Matrix, b: Matrix) -> Matrix:
    return [[sum(a[i][k] * b[k][j] for k in range(4)) for j in range(4)] for i in range(4)]


def _frame(m: Matrix) -> list[float]:
    """x, y, z, then the rotation matrix row by row."""
    return _round([m[0][3], m[1][3], m[2][3], *m[0][:3], *m[1][:3], *m[2][:3]])


def _origin(node: ET.Element) -> list[float]:
    origin = node.find("origin")
    get = origin.get if origin is not None else (lambda _key: None)
    return _round(_numbers(get("xyz"), "0 0 0") + _numbers(get("rpy"), "0 0 0"))


def _attr(node: ET.Element, tag: str, key: str) -> str | None:
    child = node.find(tag)
    return child.get(key) if child is not None else None


def _geometry(node: ET.Element) -> dict[str, Any]:
    geometry = node.find("geometry")
    shape = geometry[0] if geometry is not None and len(geometry) else None
    if shape is None:
        return {"use": node.tag, "shape": None, "origin": _origin(node)}
    if shape.tag == "mesh":
        return {"use": node.tag, "shape": "mesh", "file": shape.get("filename"),
                "scale": _round(_numbers(shape.get("scale"), "1 1 1")), "origin": _origin(node)}
    sizes = {key: _round(_numbers(value, "0")) for key, value in sorted(shape.attrib.items())}
    return {"use": node.tag, "shape": shape.tag, "size": sizes, "origin": _origin(node)}


def _inertial(link: ET.Element) -> dict[str, Any] | None:
    node = link.find("inertial")
    if node is None:
        return None
    keys = ("ixx", "ixy", "ixz", "iyy", "iyz", "izz")
    # Not rounded: a small inertia is not none (#164).
    return {"mass": float(_attr(node, "mass", "value") or 0), "origin": _origin(node),
            "inertia": [float(_attr(node, "inertia", k) or 0) for k in keys]}


def _joint(joint: ET.Element) -> dict[str, Any]:
    kind = joint.get("type", "")
    moves = kind not in ("fixed", "floating", "planar")
    limit, mimic = joint.find("limit"), joint.find("mimic")
    return {
        "type": kind,
        "parent": _attr(joint, "parent", "link"),
        "child": _attr(joint, "child", "link"),
        "axis": _round(_numbers(_attr(joint, "axis", "xyz"), "1 0 0")) if moves else None,
        "limit": ({key: round(float(limit.get(key, "0")), DIGITS)
                   for key in ("lower", "upper", "effort", "velocity")}
                  if limit is not None and kind in ("revolute", "prismatic") else None),
        "mimic": ({"joint": mimic.get("joint"),
                   "multiplier": round(float(mimic.get("multiplier", "1")), DIGITS),
                   "offset": round(float(mimic.get("offset", "0")), DIGITS)}
                  if mimic is not None else None),
    }


def semantics(urdf: str) -> dict[str, Any]:
    """Links and joints by name. A link that "world" does not reach has the frame None."""
    robot = ET.fromstring(urdf)
    joints = {joint.get("name", ""): _joint(joint) for joint in robot.findall("joint")}
    below: dict[str, list[tuple[str, ET.Element]]] = {}
    for joint in robot.findall("joint"):
        parent, child = joint.find("parent"), joint.find("child")
        if parent is not None and child is not None:
            below.setdefault(parent.get("link", ""), []).append((child.get("link", ""), joint))
    where: dict[str, Matrix] = {ROOT: _pose(None)}
    todo = [ROOT]
    while todo:
        top = todo.pop()
        for name, joint in below.get(top, []):
            if name not in where:  # a cycle is for tree.py to report
                where[name] = _times(where[top], _pose(joint.find("origin")))
                todo.append(name)
    links = {}
    for node in robot.findall("link"):
        name = node.get("name", "")
        shapes = [_geometry(part) for part in node if part.tag in ("visual", "collision")]
        links[name] = {
            "frame": _frame(where[name]) if name in where else None,
            "inertial": _inertial(node),
            # Collision, then visual, by shape, file and origin: as semantics.ts sorts them.
            "geometry": sorted(shapes, key=lambda s: (s["use"], s["shape"] or "", s.get("file")
                                                      or "", s["origin"])),
        }
    return {"links": dict(sorted(links.items())), "joints": dict(sorted(joints.items()))}


def _compare(path: str, a: Any, b: Any, tolerance: float, found: list[str]) -> None:
    if isinstance(a, dict) and isinstance(b, dict):
        for key in sorted(a.keys() | b.keys(), key=str):
            if key not in a or key not in b:
                found.append(f"{path}{key}: only in the {'first' if key in a else 'second'}")
            else:
                _compare(f"{path}{key} ", a[key], b[key], tolerance, found)
    elif isinstance(a, list) and isinstance(b, list) and len(a) == len(b):
        for i, (x, y) in enumerate(zip(a, b, strict=True)):
            _compare(f"{path}{i} ", x, y, tolerance, found)
    elif (isinstance(a, (int, float)) and isinstance(b, (int, float))
          and not isinstance(a, bool) and not isinstance(b, bool)):
        # A mass or inertia of zero is not a small one (#164).
        if abs(a - b) > tolerance or ("inertial" in path and (a == 0) != (b == 0)):
            found.append(f"{path.strip()}: {a} != {b}")
    elif a != b:
        found.append(f"{path.strip()}: {a!r} != {b!r}")


def differences(a: dict[str, Any], b: dict[str, Any], tolerance: float = TOLERANCE) -> list[str]:
    """What differs between two answers of semantics(), such as "joints j1 axis 2: 1.0 != 0.0".
    Numbers count as the same within the tolerance; a mass or an inertia also only if both or
    neither are zero."""
    found: list[str] = []
    _compare("", a, b, tolerance, found)
    return found
