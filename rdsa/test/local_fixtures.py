"""Files of a user's own parts for the tests of #249 and #250: an arm package with STL and
COLLADA meshes, a tool as one STL in millimetres, and stand-ins for single catalog parts."""
from __future__ import annotations

import struct
from pathlib import Path

from rdsa.assembly import Assembly, AssemblyError


def stl(x: float, y: float, z: float) -> bytes:
    """A binary STL of two triangles whose box goes from 0 to x, y, z."""
    triangles = [(0, 0, 0, x, 0, 0, 0, y, 0), (0, 0, z, x, y, z, 0, y, z)]
    body = b"".join(struct.pack("<12fH", 0, 0, 1, *t, 0) for t in triangles)
    return b"\0" * 80 + struct.pack("<I", len(triangles)) + body


DAE_MM = """<?xml version="1.0" encoding="utf-8"?>
<COLLADA xmlns="http://www.collada.org/2005/11/COLLADASchema" version="1.4.1">
  <asset><unit name="millimeter" meter="0.001"/><up_axis>Z_UP</up_axis></asset>
  <library_geometries><geometry id="g"><mesh>
    <source id="p"><float_array id="a" count="9">0 0 0 100 0 0 0 100 0</float_array></source>
    <vertices id="v"><input semantic="POSITION" source="#p"/></vertices>
    <triangles count="1"><input semantic="VERTEX" source="#v" offset="0"/><p>0 1 2</p></triangles>
  </mesh></geometry></library_geometries>
</COLLADA>
"""

PACKAGE = ('<?xml version="1.0"?><package format="3"><name>{name}</name><version>1.0.0</version>'
           '<description>arm</description><maintainer email="a@b.c">a</maintainer>'
           '<license>BSD-3-Clause</license></package>')

INERTIAL = ('<inertial><origin xyz="0 0 0.05" rpy="0 0 0"/><mass value="{m}"/>'
            '<inertia ixx="0.01" ixy="0" ixz="0" iyy="0.01" iyz="0" izz="0.005"/></inertial>')


def _link(name: str, mesh: str, mass: float, visual_ext: str = "stl") -> str:
    return (f'<link name="{name}">'
            f'<visual><geometry><mesh filename="package://my_arm/meshes/visual/{mesh}.'
            f'{visual_ext}"/></geometry></visual>'
            f'<collision><geometry><mesh filename="package://my_arm/meshes/collision/{mesh}.stl"/>'
            f'</geometry></collision>{INERTIAL.format(m=mass)}</link>')


def _joint(name: str, parent: str, child: str, xyz: str, axis: str = "0 0 1",
           kind: str = "revolute", mimic: str = "") -> str:
    limit = '<limit lower="-3.14" upper="3.14" effort="50" velocity="2"/>' \
        if kind != "fixed" else ""
    axis_text = f'<axis xyz="{axis}"/>' if kind != "fixed" else ""
    return (f'<joint name="{name}" type="{kind}"><parent link="{parent}"/><child link="{child}"/>'
            f'<origin xyz="{xyz}" rpy="0 0 0"/>{axis_text}{limit}{mimic}</joint>')


ARM = ('<?xml version="1.0"?>\n<robot name="my_arm">'
       + _link("my_base", "base", 4.0)
       + _link("my_link_1", "link_1", 2.5, "dae")
       + _link("my_link_2", "link_2", 1.5)
       + '<link name="my_tool0"/>'
       + _joint("my_joint_1", "my_base", "my_link_1", "0 0 0.2")
       + _joint("my_joint_2", "my_link_1", "my_link_2", "0 0 0.4", axis="0 1 0")
       + _joint("my_tool0_joint", "my_link_2", "my_tool0", "0 0 0.3", kind="fixed")
       + '<gazebo reference="my_link_1"><material>Gazebo/Grey</material></gazebo>'
       + "</robot>\n")


def write(path: Path, data: str | bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(data, str):
        path.write_text(data)
    else:
        path.write_bytes(data)


def arm_package(folder: Path, urdf: str = ARM) -> None:
    write(folder / "package.xml", PACKAGE.format(name="my_arm"))
    write(folder / "urdf" / "my_arm.urdf", urdf)
    for part, size in (("base", (0.2, 0.2, 0.2)), ("link_1", (0.1, 0.1, 0.4)),
                       ("link_2", (0.08, 0.08, 0.3))):
        write(folder / "meshes" / "collision" / f"{part}.stl", stl(*size))
        if part != "link_1":
            write(folder / "meshes" / "visual" / f"{part}.stl", stl(*size))
    write(folder / "meshes" / "visual" / "link_1.dae", DAE_MM)


def tool_mesh(path: Path) -> None:
    """A suction tool of 60 x 40 x 120 mm, drawn in millimetres."""
    write(path, stl(60, 40, 120))


# The single-part URDFs that xacro gives for these catalog parts, written out for tests without
# ROS; rdsa/test/test_local_ros.py compares them with xacro's.
PEDESTAL_LARGE = """<?xml version="1.0"?>
<robot name="pedestal_large">
  <link name="world"/>
  <material name="pedestal_large_steel"><color rgba="0.55 0.57 0.6 1"/></material>
  <joint name="pedestal_large_joint" type="fixed">
    <origin xyz="0 0 0" rpy="0 0 0"/><parent link="world"/><child link="pedestal_large"/>
  </joint>
  <link name="pedestal_large">
    <inertial><origin xyz="0 0 0.3" rpy="0 0 0"/><mass value="120"/>
      <inertia ixx="4.8" ixy="0" ixz="0" iyy="4.8" iyz="0" izz="2.4"/></inertial>
    <visual><origin xyz="0 0 0.30" rpy="0 0 0"/>
      <geometry><cylinder radius="0.20" length="0.60"/></geometry>
      <material name="pedestal_large_steel"/></visual>
    <collision><origin xyz="0 0 0.30" rpy="0 0 0"/>
      <geometry><cylinder radius="0.20" length="0.60"/></geometry></collision>
  </link>
  <link name="mount_point"/>
  <joint name="mount_point_joint" type="fixed">
    <origin xyz="0 0 0.60" rpy="0 0 0"/><parent link="pedestal_large"/>
    <child link="mount_point"/>
  </joint>
</robot>
"""

SINGLE = {"pedestal_large": PEDESTAL_LARGE}


def single_expand(assembly: Assembly) -> str:
    """xacro of one catalog part alone, for the parts of SINGLE."""
    if len(assembly.parts) == 1 and assembly.parts[0].id in SINGLE:
        return SINGLE[assembly.parts[0].id]
    raise AssemblyError(f"{assembly.id} has no stand-in URDF here")
