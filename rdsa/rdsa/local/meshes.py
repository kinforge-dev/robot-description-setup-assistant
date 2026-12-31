"""What a mesh file says about its size and unit, read without any 3D library.

STL and OBJ have no unit: the user names it. A COLLADA file says its own unit (``<unit
meter="0.001"/>``), which RViz and the browser apply, so its scale in a URDF stays 1. Only the box
around the points is read, to offer candidate frames and to estimate an inertia that is marked
as estimated; a file whose points cannot be read gives no box, never a guessed one.
"""
from __future__ import annotations

import math
import re
import struct
from pathlib import Path

# Metres per unit. Only these are accepted; another unit needs a conversion by the user.
UNITS = {"m": 1.0, "mm": 0.001, "cm": 0.01, "in": 0.0254}
FORMATS = (".stl", ".obj", ".dae")
UNIT = re.compile(rb'<unit\b[^>]*\bmeter\s*=\s*"([^"]+)"')
TEXTURE = re.compile(rb"<init_from>\s*([^<\s]+)\s*</init_from>")

Box = tuple[tuple[float, float, float], tuple[float, float, float]]


def dae_unit(data: bytes) -> float | None:
    """Metres per unit of a COLLADA file; None if it names none (the format then means 1 m)."""
    found = UNIT.search(data)
    if not found:
        return None
    try:
        value = float(found[1])
    except ValueError:
        return None
    return value if math.isfinite(value) and value > 0 else None


def _box(points: list[tuple[float, float, float]]) -> Box | None:
    if not points or not all(math.isfinite(v) for p in points for v in p):
        return None
    return (tuple(min(p[i] for p in points) for i in range(3)),  # type: ignore[return-value]
            tuple(max(p[i] for p in points) for i in range(3)))


def stl_points(data: bytes) -> list[tuple[float, float, float]]:
    points: list[tuple[float, float, float]] = []
    if len(data) >= 84:
        count = struct.unpack_from("<I", data, 80)[0]
        if 84 + 50 * count == len(data):
            for index in range(count):
                values = struct.unpack_from("<9f", data, 84 + 50 * index + 12)
                points += [values[0:3], values[3:6], values[6:9]]  # type: ignore[list-item]
            return points
    if data.lstrip().startswith(b"solid"):
        for match in re.finditer(rb"vertex\s+(\S+)\s+(\S+)\s+(\S+)", data):
            try:
                points.append(tuple(float(v) for v in match.groups()))  # type: ignore[arg-type]
            except ValueError:
                return []
    return points


def obj_points(data: bytes) -> list[tuple[float, float, float]]:
    points: list[tuple[float, float, float]] = []
    for line in data.splitlines():
        words = line.split()
        if len(words) >= 4 and words[0] == b"v":
            try:
                points.append((float(words[1]), float(words[2]), float(words[3])))
            except ValueError:
                return []
    return points


def raw_box(path: Path) -> Box | None:
    """The box around the points as the file writes them, before any unit or scale. A COLLADA
    file's points are not read: its nodes can move them, so its box is not known here."""
    suffix = path.suffix.lower()
    data = path.read_bytes()
    if suffix == ".stl":
        return _box(stl_points(data))
    if suffix == ".obj":
        return _box(obj_points(data))
    return None


def rotate(rpy: tuple[float, float, float], v: tuple[float, float, float]
           ) -> tuple[float, float, float]:
    r, p, y = rpy
    cr, sr, cp, sp, cy, sy = (math.cos(r), math.sin(r), math.cos(p), math.sin(p), math.cos(y),
                              math.sin(y))
    m = ((cy * cp, cy * sp * sr - sy * cr, cy * sp * cr + sy * sr),
         (sy * cp, sy * sp * sr + cy * cr, sy * sp * cr - cy * sr),
         (-sp, cp * sr, cp * cr))
    return tuple(sum(m[i][k] * v[k] for k in range(3)) for i in range(3))  # type: ignore


def placed_box(box: Box, scale: float, xyz: tuple[float, float, float],
               rpy: tuple[float, float, float]) -> Box:
    """The box in the link of a mesh scaled, turned and moved as its <visual> says."""
    (x0, y0, z0), (x1, y1, z1) = box
    corners = [rotate(rpy, (x * scale, y * scale, z * scale))
               for x in (x0, x1) for y in (y0, y1) for z in (z0, z1)]
    moved = [(c[0] + xyz[0], c[1] + xyz[1], c[2] + xyz[2]) for c in corners]
    found = _box(moved)
    assert found is not None
    return found
