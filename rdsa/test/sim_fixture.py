"""The analytic fixture of the simulator exports (#253, #254, #255): a URDF with known
transforms and its meshes, with no simulator imported, so that tests of the writers run where
no simulator is installed."""
from __future__ import annotations

import struct

# Known transforms: a 600 mm spacer, a turned fixed joint, an axis of 0 -1 0, a prismatic
# joint, a mimic finger with an offset and an off-axis TCP. A 100 mm box and a cube of 100 mm
# drawn in millimetres with scale 0.001.
INERTIA = '<inertia ixx="0.001" ixy="0" ixz="0" iyy="0.001" iyz="0" izz="0.001"/>'
URDF = f"""<?xml version="1.0"?>
<robot name="fixture">
  <material name="red"><color rgba="1 0 0 1"/></material>
  <link name="world"/>
  <link name="pedestal">
    <inertial><origin xyz="0 0 0.3"/><mass value="20"/>{INERTIA}</inertial>
    <visual><origin xyz="0 0 0.05"/><geometry><box size="0.1 0.1 0.1"/></geometry>
      <material name="red"/></visual>
    <collision><origin xyz="0 0 0.3"/><geometry><cylinder radius="0.1" length="0.6"/>
      </geometry></collision>
  </link>
  <joint name="pedestal_joint" type="fixed"><parent link="world"/><child link="pedestal"/>
  </joint>
  <link name="spacer"/>
  <joint name="spacer_joint" type="fixed"><origin xyz="0.1 0 0.6" rpy="0 0 0.3"/>
    <parent link="pedestal"/><child link="spacer"/></joint>
  <link name="arm">
    <inertial><origin xyz="0.2 0 0" rpy="0.1 0.2 0.3"/><mass value="2"/>
      <inertia ixx="0.01" ixy="0.001" ixz="0" iyy="0.02" iyz="0" izz="0.025"/></inertial>
    <visual><geometry><mesh filename="meshes/cube_mm.stl" scale="0.001 0.001 0.001"/>
      </geometry></visual>
    <collision><geometry><mesh filename="meshes/cube_mm.stl" scale="0.001 0.001 0.001"/>
      </geometry></collision>
  </link>
  <joint name="shoulder" type="revolute"><origin xyz="0 0 0.05" rpy="0.2 0 0"/>
    <parent link="spacer"/><child link="arm"/><axis xyz="0 -1 0"/>
    <limit lower="-2" upper="2" effort="10" velocity="1"/></joint>
  <link name="slider"><inertial><mass value="0.5"/>{INERTIA}</inertial></link>
  <joint name="slide" type="prismatic"><origin xyz="0.4 0 0"/>
    <parent link="arm"/><child link="slider"/><axis xyz="1 0 0"/>
    <limit lower="0" upper="0.1" effort="10" velocity="1"/></joint>
  <link name="finger_a"><inertial><mass value="0.05"/>{INERTIA}</inertial></link>
  <joint name="finger_a_joint" type="revolute"><origin xyz="0.05 0.02 0"/>
    <parent link="slider"/><child link="finger_a"/><axis xyz="0 0 1"/>
    <limit lower="0" upper="0.8" effort="1" velocity="1"/></joint>
  <link name="finger_b"><inertial><mass value="0.05"/>{INERTIA}</inertial></link>
  <joint name="finger_b_joint" type="revolute"><origin xyz="0.05 -0.02 0"/>
    <parent link="slider"/><child link="finger_b"/><axis xyz="0 0 1"/>
    <limit lower="-0.8" upper="0" effort="1" velocity="1"/>
    <mimic joint="finger_a_joint" multiplier="-1" offset="0.1"/></joint>
  <link name="tcp"/>
  <joint name="tcp_joint" type="fixed"><origin xyz="0.12 0.01 -0.02" rpy="0 1.5708 0"/>
    <parent link="slider"/><child link="tcp"/></joint>
</robot>
"""


def cube_stl(size_mm: float = 100.0) -> bytes:
    h = size_mm / 2
    corners = [(x, y, z) for x in (-h, h) for y in (-h, h) for z in (-h, h)]
    faces = [(0, 1, 3), (0, 3, 2), (4, 6, 7), (4, 7, 5), (0, 4, 5), (0, 5, 1),
             (2, 3, 7), (2, 7, 6), (0, 2, 6), (0, 6, 4), (1, 5, 7), (1, 7, 3)]
    out = [b"cube".ljust(80, b" "), struct.pack("<I", len(faces))]
    for face in faces:
        out.append(struct.pack("<3f", 0, 0, 0))
        for i in face:
            out.append(struct.pack("<3f", *corners[i]))
        out.append(b"\0\0")
    return b"".join(out)


def cube_dae(size=100.0, unit="0.001", up="Z_UP", color="0 0 1 1"):
    h = size / 2
    corners = [(x, y, z) for x in (-h, h) for y in (-h, h) for z in (-h, h)]
    faces = [(0, 1, 3), (0, 3, 2), (4, 6, 7), (4, 7, 5), (0, 4, 5), (0, 5, 1),
             (2, 3, 7), (2, 7, 6), (0, 2, 6), (0, 6, 4), (1, 5, 7), (1, 7, 3)]
    points = " ".join(f"{v:g}" for c in corners for v in c)
    indices = " ".join(str(i) for f in faces for i in f)
    return f"""<?xml version="1.0" encoding="utf-8"?>
<COLLADA xmlns="http://www.collada.org/2005/11/COLLADASchema" version="1.4.1">
  <asset><unit name="unit" meter="{unit}"/><up_axis>{up}</up_axis></asset>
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
