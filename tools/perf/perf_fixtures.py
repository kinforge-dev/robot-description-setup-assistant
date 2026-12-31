#!/usr/bin/env python3
"""Deterministic projects for the performance harness of #333: the #300 demo robot with its
box meshes subdivided to a chosen size, plus repeated, unique, textured and interrupted files.

    python3 tools/perf/perf_fixtures.py LEVEL OUT

LEVEL is small, medium or stress (LEVELS below). OUT must not exist. The same LEVEL always
writes the same bytes, and OUT/manifest.json lists every file with its SHA-256 and the
triangle counts. Nothing here is committed: CI and the tests generate it.

What a level holds:

- `arm/`, `gripper/`, `masses.yaml`: the robot of tools/demo_robot.py. Its STL boxes keep their
  size and place, and each face is split into `subdivide`² squares, so the authoring flow, the
  masses and every check stay what they are, only heavier.
- `extra/repeated/`: `repeat` byte-identical copies of the largest mesh (content to share).
- `extra/unique/`: `unique` meshes of the same size that differ in one vertex each.
- `extra/textured/`: one OBJ with an MTL file and a PNG texture.
- `interrupted/base.stl`: the base mesh cut in half, as an import that stopped part way.

Everything is synthetic and CC0-1.0, like the demo robot.
"""
from __future__ import annotations

import hashlib
import json
import struct
import sys
import zlib
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import demo_robot

LEVELS = {
    # subdivide: squares per box edge; repeat and unique: extra meshes of the largest size.
    "small": {"subdivide": 1, "repeat": 2, "unique": 2},
    "medium": {"subdivide": 20, "repeat": 8, "unique": 4},
    "stress": {"subdivide": 70, "repeat": 16, "unique": 8},
}

# The six faces of a box: the axis held fixed, its side, and the two axes that span the face,
# ordered so that the normal points outwards.
FACES = [(0, -1, 2, 1), (0, 1, 1, 2), (1, -1, 0, 2), (1, 1, 2, 0), (2, -1, 1, 0), (2, 1, 0, 1)]


def box_triangles(size: tuple[float, float, float], centre: tuple[float, float, float],
                  n: int, scale: float) -> list[tuple[tuple[float, ...], ...]]:
    """The 12·n² triangles of a box whose faces are split into n × n squares."""
    triangles = []
    for fixed, side, u, v in FACES:
        for i in range(n):
            for j in range(n):
                quad = []
                for di, dj in ((0, 0), (1, 0), (1, 1), (0, 1)):
                    point = [0.0, 0.0, 0.0]
                    point[fixed] = centre[fixed] + side * size[fixed] / 2
                    point[u] = centre[u] - size[u] / 2 + size[u] * (i + di) / n
                    point[v] = centre[v] - size[v] / 2 + size[v] * (j + dj) / n
                    quad.append(tuple(c * scale for c in point))
                triangles += [(quad[0], quad[1], quad[2]), (quad[0], quad[2], quad[3])]
    return triangles


def stl(triangles: list[tuple[tuple[float, ...], ...]], label: str) -> bytes:
    out = bytearray(f"rdsa perf fixture {label}, CC0-1.0".encode().ljust(80, b" "))
    out += struct.pack("<I", len(triangles))
    for triangle in triangles:
        out += struct.pack("<3f", 0, 0, 0)
        for point in triangle:
            out += struct.pack("<3f", *point)
        out += b"\0\0"
    return bytes(out)


def png(width: int = 4, height: int = 4) -> bytes:
    """A small grey PNG, written by hand so that the fixture needs no image library."""
    def chunk(kind: bytes, data: bytes) -> bytes:
        return (struct.pack(">I", len(data)) + kind + data
                + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF))
    rows = b"".join(b"\0" + b"\x80\x80\x80" * width for _ in range(height))
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2,
                                                               0, 0, 0))
            + chunk(b"IDAT", zlib.compress(rows, 9)) + chunk(b"IEND", b""))


def write(level: str, out: Path) -> dict:
    if level not in LEVELS:
        raise SystemExit(f"unknown level {level}: one of {', '.join(LEVELS)}")
    if out.exists():
        raise SystemExit(f"{out} exists")
    params = LEVELS[level]
    n = params["subdivide"]
    demo_robot.write(out)
    triangles: dict[str, int] = {}
    largest: tuple[int, bytes] = (0, b"")
    for _component, _link, path, unit, size, centre in demo_robot.PIECES:
        if not path.endswith(".stl"):
            triangles[path] = 12  # OBJ and COLLADA boxes stay as the demo writes them
            continue
        mesh = box_triangles(size, centre, n, 1000.0 if unit == "mm" else 1.0)
        data = stl(mesh, f"{level} {path}")
        (out / path).write_bytes(data)
        triangles[path] = len(mesh)
        if len(mesh) > largest[0] or (len(mesh) == largest[0] and data > largest[1]):
            largest = (len(mesh), data)
    extra = out / "extra"
    for k in range(params["repeat"]):
        path = extra / "repeated" / f"copy_{k:02d}.stl"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(largest[1])
        triangles[path.relative_to(out).as_posix()] = largest[0]
    for k in range(params["unique"]):
        mesh = box_triangles((0.2, 0.2, 0.1), (0.0, 0.0, 0.05 + k * 1e-3), n, 1000.0)
        path = extra / "unique" / f"unique_{k:02d}.stl"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(stl(mesh, f"{level} unique {k}"))
        triangles[path.relative_to(out).as_posix()] = len(mesh)
    textured = extra / "textured"
    textured.mkdir(parents=True)
    (textured / "panel.obj").write_text(
        "# rdsa perf fixture, CC0-1.0, millimetres\nmtllib panel.mtl\n"
        "v 0 0 0\nv 100 0 0\nv 100 100 0\nv 0 100 0\nvt 0 0\nvt 1 0\nvt 1 1\nvt 0 1\n"
        "usemtl grey\nf 1/1 2/2 3/3\nf 1/1 3/3 4/4\n")
    (textured / "panel.mtl").write_text("newmtl grey\nmap_Kd panel.png\n")
    (textured / "panel.png").write_bytes(png())
    triangles["extra/textured/panel.obj"] = 2
    base = (out / "arm" / "meshes" / "base.stl").read_bytes()
    (out / "interrupted").mkdir()
    (out / "interrupted" / "base.stl").write_bytes(base[: len(base) // 2])
    manifest = {
        "schema_version": "rdsa.perf-fixture/1", "level": level, "params": params,
        "triangles": dict(sorted(triangles.items())),
        "total_triangles": sum(triangles.values()),
        "files": {p.relative_to(out).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
                  for p in sorted(out.rglob("*")) if p.is_file()}}
    (out / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n")
    return manifest


if __name__ == "__main__":
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    found = write(sys.argv[1], Path(sys.argv[2]))
    print(json.dumps({"level": found["level"], "files": len(found["files"]),
                      "total_triangles": found["total_triangles"]}))
