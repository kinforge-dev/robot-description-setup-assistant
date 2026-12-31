"""Write the #310 format fixtures: tiny, owned, and the same bytes on every run.

    python rdsa/test/fixtures/formats/make_formats.py         # glTF, GLB and PLY (no dependency)
    python rdsa/test/fixtures/formats/make_formats.py --iges  # also the IGES files (needs OCP)

The box is 0.1 x 0.2 x 0.3 (x, y, z) from the origin, with outward triangles. In the glTF scene
(metres, +Y up) a root node turns its children 90 degrees about +Y; under it the box is placed
once at (1, 0, 0) and once mirrored in x (scale -1, 1, 1) at (-1, 0, 0). The expected corners in
rdsa/test/test_formats.py are worked out by hand from those numbers.
"""
from __future__ import annotations

import base64
import json
import math
import struct
import sys
from pathlib import Path

HERE = Path(__file__).parent
SIZE = (0.1, 0.2, 0.3)
CORNERS = [(x, y, z) for z in (0, SIZE[2]) for y in (0, SIZE[1]) for x in (0, SIZE[0])]
# Outward (counter-clockwise from outside) triangles of the box, corners indexed as above.
FACES = [(0, 2, 3), (0, 3, 1), (4, 5, 7), (4, 7, 6), (0, 1, 5), (0, 5, 4),
         (2, 6, 7), (2, 7, 3), (0, 4, 6), (0, 6, 2), (1, 3, 7), (1, 7, 5)]


def buffer() -> bytes:
    data = b"".join(struct.pack("<3f", *p) for p in CORNERS)
    data += b"".join(struct.pack("<3H", *t) for t in FACES)
    return data + b"\0" * (-len(data) % 4)


def document(uri: str | None, length: int) -> dict:
    half = math.sqrt(0.5)
    buf = {"byteLength": length} if uri is None else {"uri": uri, "byteLength": length}
    return {
        "asset": {"version": "2.0", "generator": "rdsa make_formats.py"},
        "scene": 0, "scenes": [{"nodes": [0]}],
        "nodes": [{"name": "turntable", "rotation": [0, half, 0, half], "children": [1, 2]},
                  {"name": "right", "mesh": 0, "translation": [1, 0, 0]},
                  {"name": "left_mirrored", "mesh": 0, "translation": [-1, 0, 0],
                   "scale": [-1, 1, 1]}],
        "meshes": [{"name": "box", "primitives": [{"attributes": {"POSITION": 0},
                                                   "indices": 1, "mode": 4}]}],
        "accessors": [
            {"bufferView": 0, "componentType": 5126, "count": 8, "type": "VEC3",
             "min": [0, 0, 0], "max": list(SIZE)},
            {"bufferView": 1, "componentType": 5123, "count": 36, "type": "SCALAR"}],
        "bufferViews": [{"buffer": 0, "byteOffset": 0, "byteLength": 96},
                        {"buffer": 0, "byteOffset": 96, "byteLength": 72}],
        "buffers": [buf]}


def glb(doc: dict, data: bytes) -> bytes:
    text = json.dumps(doc, separators=(",", ":")).encode()
    text += b" " * (-len(text) % 4)
    body = struct.pack("<II", len(text), 0x4E4F534A) + text
    body += struct.pack("<II", len(data), 0x004E4942) + data
    return struct.pack("<4sII", b"glTF", 2, 12 + len(body)) + body


def write(name: str, data: bytes | str) -> None:
    path = HERE / name
    path.write_bytes(data if isinstance(data, bytes) else data.encode())


def main() -> None:
    data = buffer()
    write("scene.bin", data)
    write("scene.gltf", json.dumps(document("scene.bin", len(data)), indent=1) + "\n")
    write("scene.glb", glb(document(None, len(data)), data))
    embedded = "data:application/octet-stream;base64," + base64.b64encode(data).decode()
    write("embedded.gltf", json.dumps(document(embedded, len(data)), indent=1) + "\n")
    write("unresolved.gltf", json.dumps(document("missing.bin", len(data)), indent=1) + "\n")
    write("remote.gltf", json.dumps(document("https://example.com/scene.bin", len(data)),
                                    indent=1) + "\n")
    draco = document("scene.bin", len(data))
    draco["extensionsUsed"] = draco["extensionsRequired"] = ["KHR_draco_mesh_compression"]
    write("draco.gltf", json.dumps(draco, indent=1) + "\n")
    # PLY: the same box in millimetres with faces (binary), and its corners alone (ASCII).
    mm = [(x * 1000, y * 1000, z * 1000) for x, y, z in CORNERS]
    head = (b"ply\nformat binary_little_endian 1.0\ncomment rdsa make_formats.py\n"
            b"element vertex 8\nproperty float x\nproperty float y\nproperty float z\n"
            b"element face 12\nproperty list uchar int vertex_indices\nend_header\n")
    body = b"".join(struct.pack("<3f", *p) for p in mm)
    body += b"".join(struct.pack("<B3i", 3, *t) for t in FACES)
    write("box_mm.ply", head + body)
    lines = ["ply", "format ascii 1.0", "comment rdsa make_formats.py: a scan, points only",
             "element vertex 8", "property float x", "property float y", "property float z",
             "property uchar red", "property uchar green", "property uchar blue", "end_header"]
    lines += [f"{x:g} {y:g} {z:g} 200 200 200" for x, y, z in mm]
    write("cloud_mm.ply", "\n".join(lines) + "\n")
    if "--iges" in sys.argv:
        iges()


def iges() -> None:
    from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeFace
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox
    from OCP.gp import gp_Dir, gp_Pln, gp_Pnt
    from OCP.IGESControl import IGESControl_Writer

    def save(shape, name: str) -> None:  # type: ignore[no-untyped-def]
        writer = IGESControl_Writer("MM", 1)
        writer.AddShape(shape)
        writer.ComputeModel()
        path = HERE / name
        writer.Write(str(path))
        text = path.read_text()
        # The date and time of writing, twice in the global section: fixed for stable bytes.
        import re
        text = re.sub(r"15H\d{8}\.\d{6}", "15H20261231.000000", text)
        path.write_text(text)

    save(BRepPrimAPI_MakeBox(gp_Pnt(5, 0, 0), 10.0, 20.0, 30.0).Shape(), "solid_mm.igs")
    save(BRepBuilderAPI_MakeFace(gp_Pln(gp_Pnt(0, 0, 0), gp_Dir(0, 0, 1)), 0.0, 40.0, 0.0,
                                 10.0).Face(), "sheet_mm.igs")


if __name__ == "__main__":
    main()
