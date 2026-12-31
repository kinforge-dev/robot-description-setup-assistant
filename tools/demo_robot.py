#!/usr/bin/env python3
"""Write the synthetic demo robot of #300 into a folder: no robot XML, only what an engineer
has before a URDF exists.

    python3 tools/demo_robot.py <folder>

It writes a DH table of a six-joint arm (arm/dh.csv), the parameters of a two-jaw gripper
(gripper/jaws.yaml), the mass properties of every piece (masses.yaml) and one box mesh per
piece. The meshes use all three formats: STL and OBJ in millimetres, COLLADA in metres (it says
so in its <unit>). Everything here is made up and dedicated to the public domain (CC0-1.0): it
copies no product. The mass properties are those of the boxes in uniform aluminium
(2700 kg/m^3), worked out below and written as data, so that a reviewer can check them.
"""
from __future__ import annotations

import struct
import sys
from pathlib import Path

DENSITY = 2700.0  # kg/m^3

DH = """\
# A synthetic six-joint arm for the RDSA demo (#300). CC0-1.0.
# convention: standard
# length_unit: mm
# angle_unit: deg
joint,type,a,alpha,d,theta,lower,upper,velocity,effort
j1,revolute,0,90,300,0,-170,170,180,150
j2,revolute,400,0,0,90,-120,120,180,150
j3,revolute,50,90,0,0,-150,150,180,80
j4,revolute,0,-90,350,0,-180,180,240,30
j5,revolute,0,90,0,0,-120,120,240,30
j6,revolute,0,0,100,0,-360,360,360,20
"""

JAWS = """\
# Two parallel jaws for the RDSA demo (#300). CC0-1.0. Lengths in m, effort in N.
closed_gap_m: 0.0
open_gap_m: 0.08
pad_height_m: 0.1
palm_to_tcp: {translation_m: [0.0, 0.0, 0.15], rpy_rad: [0.0, 0.0, 0.0]}
adapter: {translation_m: [0.0, 0.0, 0.02], rpy_rad: [0.0, 0.0, 0.0]}
effort_n: 100.0
velocity_m_s: 0.1
"""

# piece: (component, link, file, file unit, box size in m, box centre in the link frame, m)
PIECES = [
    ("demo_arm", "base_link", "arm/meshes/base.stl", "mm", (0.2, 0.2, 0.1), (0, 0, 0.05)),
    ("demo_arm", "link_1", "arm/meshes/link_1.stl", "mm", (0.12, 0.3, 0.12), (0, -0.15, 0)),
    ("demo_arm", "link_2", "arm/meshes/link_2.stl", "mm", (0.4, 0.1, 0.1), (-0.2, 0, 0)),
    ("demo_arm", "link_3", "arm/meshes/link_3.obj", "mm", (0.1, 0.1, 0.1), (0, 0, 0)),
    ("demo_arm", "link_4", "arm/meshes/link_4.obj", "mm", (0.08, 0.08, 0.35), (0, 0.175, 0)),
    ("demo_arm", "link_5", "arm/meshes/link_5.dae", "m", (0.07, 0.07, 0.07), (0, 0, 0)),
    ("demo_arm", "link_6", "arm/meshes/link_6.dae", "m", (0.06, 0.06, 0.02), (0, 0, -0.01)),
    ("demo_jaws", "palm", "gripper/meshes/palm.stl", "mm", (0.06, 0.12, 0.1), (0, 0, 0.05)),
    ("demo_jaws", "finger_left", "gripper/meshes/finger.obj", "mm", (0.02, 0.01, 0.06),
     (0, 0, 0.1)),
    ("demo_jaws", "finger_right", "gripper/meshes/finger.obj", "mm", (0.02, 0.01, 0.06),
     (0, 0, 0.1)),
]


def corners(size, centre):
    (sx, sy, sz), (cx, cy, cz) = size, centre
    return [(cx + x * sx / 2, cy + y * sy / 2, cz + z * sz / 2)
            for x in (-1, 1) for y in (-1, 1) for z in (-1, 1)]


# The 12 triangles of a box, by corner index (x, y, z bits), wound outwards.
FACES = [(0, 1, 3), (0, 3, 2), (4, 6, 7), (4, 7, 5), (0, 4, 5), (0, 5, 1),
         (2, 3, 7), (2, 7, 6), (0, 2, 6), (0, 6, 4), (1, 5, 7), (1, 7, 3)]


def stl(points, scale) -> bytes:
    out = bytearray(b"rdsa demo box, CC0-1.0".ljust(80, b" "))
    out += struct.pack("<I", len(FACES))
    for face in FACES:
        out += struct.pack("<3f", 0, 0, 0)
        for i in face:
            out += struct.pack("<3f", *(c * scale for c in points[i]))
        out += b"\0\0"
    return bytes(out)


def obj(points, scale) -> bytes:
    lines = ["# rdsa demo box, CC0-1.0, millimetres"]
    lines += [f"v {x * scale:.6f} {y * scale:.6f} {z * scale:.6f}" for x, y, z in points]
    lines += [f"f {a + 1} {b + 1} {c + 1}" for a, b, c in FACES]
    return ("\n".join(lines) + "\n").encode()


def dae(points) -> bytes:
    floats = " ".join(f"{c:.6f}" for p in points for c in p)
    indices = " ".join(str(i) for face in FACES for i in face)
    return f"""<?xml version="1.0" encoding="utf-8"?>
<COLLADA xmlns="http://www.collada.org/2005/11/COLLADASchema" version="1.4.1">
  <asset><contributor><comments>rdsa demo box, CC0-1.0</comments></contributor>
    <unit name="meter" meter="1"/><up_axis>Z_UP</up_axis></asset>
  <library_geometries><geometry id="box"><mesh>
    <source id="box-pos"><float_array id="box-arr" count="24">{floats}</float_array>
      <technique_common><accessor source="#box-arr" count="8" stride="3">
        <param name="X" type="float"/><param name="Y" type="float"/><param name="Z" type="float"/>
      </accessor></technique_common></source>
    <vertices id="box-vtx"><input semantic="POSITION" source="#box-pos"/></vertices>
    <triangles count="12"><input semantic="VERTEX" source="#box-vtx" offset="0"/>
      <p>{indices}</p></triangles>
  </mesh></geometry></library_geometries>
  <library_visual_scenes><visual_scene id="scene"><node id="box-node">
    <instance_geometry url="#box"/></node></visual_scene></library_visual_scenes>
  <scene><instance_visual_scene url="#scene"/></scene>
</COLLADA>
""".encode()


def box_inertial(size, centre) -> dict:
    sx, sy, sz = size
    mass = DENSITY * sx * sy * sz
    return {"mass_kg": round(mass, 6),
            "center_of_mass": {"translation_m": list(centre), "rpy_rad": [0, 0, 0]},
            "inertia": {"ixx": round(mass * (sy * sy + sz * sz) / 12, 9), "ixy": 0, "ixz": 0,
                        "iyy": round(mass * (sx * sx + sz * sz) / 12, 9), "iyz": 0,
                        "izz": round(mass * (sx * sx + sy * sy) / 12, 9)}}


def write(folder: Path) -> None:
    (folder / "arm" / "meshes").mkdir(parents=True, exist_ok=True)
    (folder / "gripper" / "meshes").mkdir(parents=True, exist_ok=True)
    (folder / "arm" / "dh.csv").write_text(DH)
    (folder / "gripper" / "jaws.yaml").write_text(JAWS)
    masses = ["# Uniform aluminium boxes (2700 kg/m^3), worked out by tools/demo_robot.py."]
    for component, link, path, unit, size, centre in PIECES:
        points = corners(size, centre)
        scale = 1000.0 if unit == "mm" else 1.0
        suffix = Path(path).suffix
        data = stl(points, scale) if suffix == ".stl" else obj(points, scale) \
            if suffix == ".obj" else dae(points)
        (folder / path).write_bytes(data)
        inertial = box_inertial(size, centre)
        masses.append(f"{component}/{link}: {inertial}".replace("'", '"'))
    (folder / "masses.yaml").write_text("\n".join(masses) + "\n")
    (folder / "LICENSE").write_text("CC0-1.0: the RDSA demo robot is dedicated to the public "
                                    "domain. https://creativecommons.org/publicdomain/zero/1.0/\n")


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    write(Path(sys.argv[1]))
