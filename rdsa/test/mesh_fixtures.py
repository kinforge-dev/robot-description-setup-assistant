"""Synthetic, redistributable meshes and a small arm for the glTF scene (#261) and collision
proxy (#268) tests. Every expected number in those tests is worked out by hand from these."""
from __future__ import annotations

import struct

CUBE_FACES = [(0, 1, 3), (0, 3, 2), (4, 6, 7), (4, 7, 5), (0, 4, 5), (0, 5, 1),
              (2, 3, 7), (2, 7, 6), (0, 2, 6), (0, 6, 4), (1, 5, 7), (1, 7, 3)]


def stl(points, faces, name: bytes = b"rdsa") -> bytes:
    out = [name.ljust(80, b" "), struct.pack("<I", len(faces))]
    for face in faces:
        out.append(struct.pack("<3f", 0, 0, 0))
        for i in face:
            out.append(struct.pack("<3f", *points[i]))
        out.append(b"\0\0")
    return b"".join(out)


def box_points(low, high):
    return [(x, y, z) for x in (low[0], high[0]) for y in (low[1], high[1])
            for z in (low[2], high[2])]


def cube_stl(size: float = 100.0, centre=(0.0, 0.0, 0.0)) -> bytes:
    """A cube of edge size in the file's units, centred at centre."""
    h = size / 2
    return stl(box_points([c - h for c in centre], [c + h for c in centre]), CUBE_FACES)


def boxes_stl(boxes) -> bytes:
    """Several axis-aligned boxes, each (low, high), in one file."""
    points, faces = [], []
    for low, high in boxes:
        base = len(points)
        points += box_points(low, high)
        faces += [(a + base, b + base, c + base) for a, b, c in CUBE_FACES]
    return stl(points, faces)


def channel_stl(width=60.0, depth=40.0, height=50.0, wall=2.0) -> bytes:
    """A thin-walled U channel in mm: two walls of 2 mm, 56 mm apart, on a 2 mm floor. Its
    convex hull fills the gap, so a point of the hull lies up to 28 mm from the part."""
    return boxes_stl([
        ((0.0, 0.0, 0.0), (width, depth, wall)),
        ((0.0, 0.0, wall), (wall, depth, height)),
        ((width - wall, 0.0, wall), (width, depth, height)),
    ])


def cube_dae(size=100.0, unit="0.001", up="Z_UP", color="0 0 1 1", texture: str | None = None):
    h = size / 2
    corners = [(x, y, z) for x in (-h, h) for y in (-h, h) for z in (-h, h)]
    points = " ".join(f"{v:g}" for c in corners for v in c)
    indices = " ".join(str(i) for f in CUBE_FACES for i in f)
    image = (f'<library_images><image id="skin"><init_from>{texture}</init_from></image>'
             "</library_images>") if texture else ""
    return f"""<?xml version="1.0" encoding="utf-8"?>
<COLLADA xmlns="http://www.collada.org/2005/11/COLLADASchema" version="1.4.1">
  <asset><unit name="unit" meter="{unit}"/><up_axis>{up}</up_axis></asset>{image}
  <library_effects><effect id="blue-fx"><profile_COMMON><technique sid="common"><phong>
    <diffuse><color>{color}</color></diffuse></phong></technique></profile_COMMON></effect>
  </library_effects>
  <library_materials><material id="blue" name="blue"><instance_effect url="#blue-fx"/></material>
  </library_materials>
  <library_geometries><geometry id="cube" name="cube"><mesh>
    <source id="cube-pos"><float_array id="cube-pos-array" count="24">{points}</float_array>
      <technique_common><accessor source="#cube-pos-array" count="8" stride="3">
        <param name="X" type="float"/><param name="Y" type="float"/><param name="Z" type="float"/>
      </accessor></technique_common></source>
    <vertices id="cube-vtx"><input semantic="POSITION" source="#cube-pos"/></vertices>
    <triangles material="blue" count="12"><input semantic="VERTEX" source="#cube-vtx" offset="0"/>
      <p>{indices}</p></triangles>
  </mesh></geometry></library_geometries>
  <library_visual_scenes><visual_scene id="scene"><node id="n" name="n">
    <instance_geometry url="#cube"><bind_material><technique_common>
      <instance_material symbol="blue" target="#blue"/></technique_common></bind_material>
    </instance_geometry></node></visual_scene></library_visual_scenes>
  <scene><instance_visual_scene url="#scene"/></scene>
</COLLADA>
"""


INERTIA = '<inertia ixx="0.001" ixy="0" ixz="0" iyy="0.001" iyz="0" izz="0.001"/>'
# An offset, turned pedestal (0.1 0 0.6, yaw 0.3), a shoulder about 0 -1 0, a wrist about Z
# with a turned origin, a mimic finger and a TCP off every axis. The arm's visual is a 100 mm
# DAE in millimetres; two links use different files that are both called part.stl.
ARM = f"""<?xml version="1.0"?>
<robot name="arm">
  <material name="red"><color rgba="1 0 0 1"/></material>
  <material name="green"><color rgba="0 1 0 1"/></material>
  <link name="world"/>
  <link name="pedestal">
    <inertial><origin xyz="0 0 0.3"/><mass value="20"/>{INERTIA}</inertial>
    <visual><origin xyz="0 0 0.3"/><geometry><cylinder radius="0.1" length="0.6"/></geometry>
      <material name="red"/></visual>
    <collision><origin xyz="0 0 0.3"/><geometry><box size="0.2 0.2 0.6"/></geometry></collision>
  </link>
  <joint name="pedestal_joint" type="fixed"><origin xyz="0.1 0 0.6" rpy="0 0 0.3"/>
    <parent link="world"/><child link="pedestal"/></joint>
  <link name="upper">
    <inertial><mass value="2"/>{INERTIA}</inertial>
    <visual><geometry><mesh filename="meshes/cube.dae"/></geometry></visual>
    <collision><geometry><mesh filename="meshes/a/part.stl" scale="0.001 0.001 0.001"/>
      </geometry></collision>
  </link>
  <joint name="shoulder" type="revolute"><origin xyz="0 0 0.6" rpy="0.2 0 0"/>
    <parent link="pedestal"/><child link="upper"/><axis xyz="0 -1 0"/>
    <limit lower="-2" upper="2" effort="10" velocity="1"/></joint>
  <link name="wrist">
    <inertial><mass value="1"/>{INERTIA}</inertial>
    <visual><origin xyz="0.05 0 0"/><geometry>
      <mesh filename="meshes/b/part.stl" scale="0.001 0.002 0.001"/></geometry>
      <material name="green"/></visual>
  </link>
  <joint name="wrist_joint" type="revolute"><origin xyz="0.4 0 0" rpy="0 1.5707963267948966 0"/>
    <parent link="upper"/><child link="wrist"/><axis xyz="0 0 1"/>
    <limit lower="-3" upper="3" effort="5" velocity="1"/></joint>
  <link name="finger_a"><inertial><mass value="0.05"/>{INERTIA}</inertial></link>
  <joint name="finger_a_joint" type="revolute"><origin xyz="0.05 0.02 0"/>
    <parent link="wrist"/><child link="finger_a"/><axis xyz="0 0 1"/>
    <limit lower="0" upper="0.8" effort="1" velocity="1"/></joint>
  <link name="finger_b"><inertial><mass value="0.05"/>{INERTIA}</inertial>
    <visual><geometry><sphere radius="0.01"/></geometry></visual></link>
  <joint name="finger_b_joint" type="revolute"><origin xyz="0.05 -0.02 0"/>
    <parent link="wrist"/><child link="finger_b"/><axis xyz="0 0 1"/>
    <limit lower="-0.8" upper="0" effort="1" velocity="1"/>
    <mimic joint="finger_a_joint" multiplier="-1" offset="0.1"/></joint>
  <link name="tcp"/>
  <joint name="tcp_joint" type="fixed"><origin xyz="0.12 0.01 -0.02"/>
    <parent link="wrist"/><child link="tcp"/></joint>
</robot>
"""


def arm_files() -> dict[str, bytes]:
    """The meshes of ARM by their path beside it."""
    return {"meshes/cube.dae": cube_dae().encode(),
            "meshes/a/part.stl": cube_stl(100.0),
            "meshes/b/part.stl": cube_stl(20.0)}
